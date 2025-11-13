from typing import List, Optional, Any
from telethon import TelegramClient
from telethon import types as tl_types  # added to help classify entities

async def fetch_dialog_filters(client: TelegramClient) -> Optional[Any]:
    # Попытка 1: helper (новые версии Telethon)
    try:
        if hasattr(client, 'get_dialog_filters'):
            return await client.get_dialog_filters()
    except Exception:
        pass

    # Попытка 2: RPC request
    try:
        from telethon.tl.functions.messages import GetDialogFiltersRequest
        return await client(GetDialogFiltersRequest())
    except Exception:
        pass

    return None

async def _normalize_filters(raw) -> List[Any]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    if hasattr(raw, 'filters'):
        return list(getattr(raw, 'filters') or [])
    if hasattr(raw, 'dialog_filters'):
        return list(getattr(raw, 'dialog_filters') or [])
    try:
        return list(raw)
    except Exception:
        return [raw]

async def find_folder_id(client: TelegramClient, wanted_name: Optional[str], configured_id: Optional[int]=None) -> Optional[int]:
    raw = await fetch_dialog_filters(client)
    items = await _normalize_filters(raw)
    if not items:
        return configured_id

    # Вывод для отладки
    print('Available dialog folders (filters):')
    for f in items:
        title_obj = getattr(f, 'title', None)
        title = getattr(title_obj, 'text', title_obj) if title_obj is not None else None
        if not isinstance(title, str) and title is not None:
            try:
                title = str(title)
            except Exception:
                title = None
        fid = getattr(f, 'id', None) or getattr(f, 'folder_id', None)
        print(f'  title="{title}" id={fid} raw={f!r}')

    if wanted_name:
        lname = wanted_name.lower()
        for f in items:
            title_obj = getattr(f, 'title', None)
            title = getattr(title_obj, 'text', title_obj) if title_obj is not None else None
            fid = getattr(f, 'id', None) or getattr(f, 'folder_id', None)
            if isinstance(title, str) and title.lower() == lname:
                print(f'Found folder by exact match: "{title}" -> id={fid}')
                return fid
        for f in items:
            title_obj = getattr(f, 'title', None)
            title = getattr(title_obj, 'text', title_obj) if title_obj is not None else None
            fid = getattr(f, 'id', None) or getattr(f, 'folder_id', None)
            if isinstance(title, str) and lname in title.lower():
                print(f'Found folder by substring match: "{title}" -> id={fid}')
                return fid

    return configured_id

# ------------------ Modified get_targets ------------------
async def get_targets(client: TelegramClient, channels: List[Any], folder_id: Optional[int], folder_name: Optional[str]) -> List[Any]:
    """
    Если channels переданы — возвращаем их через get_entity.
    Иначе возвращаем все диалоги, у которых dialog.folder_id == folder_id.
    Убираем строгий фильтр is_channel=True — включаем каналы, супергруппы и чаты.
    Печатаем отладочный вывод: количество найденных целей и их типы.
    """
    targets = []
    # Если заданы конкретные каналы — используем их
    if channels:
        for ch in channels:
            try:
                ent = await client.get_entity(ch)
                targets.append(ent)
            except Exception as e:
                print(f'Failed to get {ch}: {e}')
        print(f'Found {len(targets)} targets from explicit channels.')
        return targets

    # Иначе ищем папку по имени/ID и возвращаем диалоги из неё
    fid = folder_id
    if fid is None and folder_name:
        fid = await find_folder_id(client, folder_name, configured_id=None)

    if fid is None:
        print('No folder id resolved (no CHANNELS, folder_name or folder_id).')
        return []

    dialogs = await client.get_dialogs()
    found = []
    summary = []
    for d in dialogs:
        if getattr(d, 'folder_id', None) == fid:
            ent = getattr(d, 'entity', None)
            if ent is None:
                continue
            # Определим тип сущности для отладочного вывода
            ent_type = 'unknown'
            try:
                # Telethon Channel objects: tl_types.Channel
                if isinstance(ent, tl_types.Channel):
                    # различаем каналы и супергруппы
                    if getattr(ent, 'broadcast', False):
                        ent_type = 'channel'
                    elif getattr(ent, 'megagroup', False):
                        ent_type = 'group'
                    else:
                        ent_type = 'channel'
                elif isinstance(ent, tl_types.Chat):
                    ent_type = 'chat'
                else:
                    # fallback по наличию полей
                    if getattr(ent, 'megagroup', False):
                        ent_type = 'group'
                    elif getattr(ent, 'broadcast', False):
                        ent_type = 'channel'
                    elif getattr(ent, 'username', None):
                        ent_type = 'channel'
                    else:
                        # возможно пользователь или другой тип — пометим как chat/user
                        cname = type(ent).__name__.lower()
                        if 'user' in cname:
                            ent_type = 'user'
                        elif 'chat' in cname:
                            ent_type = 'chat'
                        else:
                            ent_type = cname
            except Exception:
                ent_type = 'unknown'

            found.append(ent)
            name = getattr(ent, 'title', None) or getattr(ent, 'username', None) or str(getattr(ent, 'id', None))
            summary.append(f'{name}:{ent_type}')

    print(f'Found {len(found)} targets in folder id={fid}: {summary}')
    return found