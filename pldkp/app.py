from pathlib import Path
from datetime import datetime
import os
import asyncio
import traceback
import json
import base64
import io

from flask import Flask, render_template, request

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError, PhoneNumberUnoccupiedError
from telethon.tl.functions.messages import GetDialogFiltersRequest
from telethon import types as tl_types

# локальные модули
from main import parse_channels
from finder import find_folder_id, get_targets
import config as cfg
from db import query_signals, stats_summary, export_csv, backup_dump, ensure_indexes, enrich_signals_for_cards, spam_stats

# шаблоны в корне проекта/templates
TEMPLATES_DIR = Path(__file__).resolve().parent / 'templates'
app = Flask(__name__, template_folder=str(TEMPLATES_DIR))

# временное хранилище phone_code_hash между запросами
CODE_HASHES = {}

# простое серверное хранилище отладочных логов (в памяти)
DEBUG_LOG = []
DEBUG_MAX = 200

def add_debug(entry: str):
    ts = datetime.now().isoformat(sep=' ', timespec='seconds')
    DEBUG_LOG.append(f"[{ts}] {entry}")
    if len(DEBUG_LOG) > DEBUG_MAX:
        del DEBUG_LOG[: len(DEBUG_LOG) - DEBUG_MAX]

def get_debug_text():
    return "\n\n".join(DEBUG_LOG)

def clear_debug():
    DEBUG_LOG.clear()

def session_file_paths():
    root = Path(__file__).resolve().parent
    return [
        root / f"{cfg.SESSION_NAME}.session",
        root / f"{cfg.SESSION_NAME}.session-journal",
    ]

def session_file_exists() -> bool:
    """
    Проверяет наличие файла сессии SESSION_NAME в корне проекта и в папке app.
    """
    root = Path(__file__).resolve().parent
    candidates = [
        root / f"{cfg.SESSION_NAME}.session",
        root / f"{cfg.SESSION_NAME}.session-journal",
    ]
    return any(p.exists() for p in session_file_paths())

# путь для хранения метаданных сессии (какие API ID/Hash использовались)
META_FILE = Path(__file__).resolve().parent / f"{cfg.SESSION_NAME}_meta.json"

def write_session_meta(api_id, api_hash):
    try:
        META_FILE.write_text(json.dumps({"api_id": int(api_id), "api_hash": str(api_hash)}), encoding='utf-8')
        add_debug(f"Session meta written: api_id={api_id}")
    except Exception as e:
        add_debug(f"Failed to write session meta: {e}")

def read_session_meta():
    try:
        if META_FILE.exists():
            data = json.loads(META_FILE.read_text(encoding='utf-8'))
            return data.get('api_id'), data.get('api_hash')
    except Exception as e:
        add_debug(f"Failed to read session meta: {e}")
    return None, None

def get_session_api():
    api_id, api_hash = read_session_meta()
    if api_id and api_hash:
        return api_id, api_hash
    return cfg.API_ID, cfg.API_HASH

async def _check_session_authorized_async(api_id, api_hash):
    client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
    try:
        await client.connect()
        ok = await client.is_user_authorized()
        await client.disconnect()
        return bool(ok)
    except Exception as e:
        add_debug(f"_check_session_authorized_async error: {e}")
        try:
            await client.disconnect()
        except Exception:
            pass
        return False

def is_session_authorized():
    if not session_file_exists():
        return False
    try:
        # используем API из meta (если есть), иначе — из конфига
        api_id, api_hash = get_session_api()
        return asyncio.run(_check_session_authorized_async(api_id, api_hash))
    except Exception as e:
        add_debug(f"is_session_authorized error: {e}")
        return False


@app.route('/debug/clear', methods=['POST'])
def debug_clear_route():
    clear_debug()
    # не делаем редирект — просто возвращаем рендер главной
    return index()


@app.route('/', methods=['GET'])
def index():
    session_exists = session_file_exists()
    authorized = is_session_authorized() if session_exists else False
    step = 'parser' if authorized else 'start'
    return render_template('index.html',
                           message=None,
                           step=step,
                           authorized=authorized,
                           session_exists=session_exists,
                           api_id=cfg.API_ID,
                           api_hash=cfg.API_HASH,
                           phone=cfg.PHONE,
                           channels=",".join([str(x) for x in (cfg.CHANNELS or [])]),
                           folder_name=cfg.FOLDER_NAME or '',
                           folder_id=cfg.FOLDER_ID or '',
                           messages_limit=cfg.MESSAGES_LIMIT,
                           save_folder=cfg.SAVE_FOLDER,
                           debug_logs=get_debug_text())


@app.route('/start', methods=['POST'])
def start_parsing():
    form = request.form
    api_id = form.get('api_id') or cfg.API_ID
    api_hash = form.get('api_hash') or cfg.API_HASH
    phone = form.get('phone') or cfg.PHONE

    # parser settings from form
    channels_raw = form.get('channels', '')
    folder_name = form.get('folder_name') or None
    folder_id_raw = form.get('folder_id') or ''
    folder_id = int(folder_id_raw) if folder_id_raw.strip().lstrip('-').isdigit() else None
    messages_limit = int(form.get('messages_limit') or cfg.MESSAGES_LIMIT)
    save_folder = form.get('save_folder') or cfg.SAVE_FOLDER

    # parse channels input
    channels = None
    if channels_raw:
        parts = [p.strip() for p in channels_raw.replace('\n', ',').split(',') if p.strip()]
        out = []
        for p in parts:
            if p.lstrip('-').isdigit():
                try:
                    out.append(int(p)); continue
                except Exception:
                    pass
            out.append(p)
        channels = out

    code = form.get('code')
    password = form.get('password')

    # Если сессия реально авторизована — запускаем парсер используя её
    if is_session_authorized():
        try:
            result = asyncio.run(_parse_with_existing_session(api_id, api_hash, channels, folder_id, folder_name, messages_limit, save_folder))
            session_exists = session_file_exists()
            authorized = is_session_authorized()
            return render_template('index.html',
                                   message=result.get('message'),
                                   step=result.get('step', 'parser'),
                                   authorized=authorized,
                                   session_exists=session_exists,
                                   api_id=api_id,
                                   api_hash=api_hash,
                                   phone=phone,
                                   channels=channels_raw,
                                   folder_name=folder_name or '',
                                   folder_id=folder_id_raw,
                                   messages_limit=messages_limit,
                                   save_folder=save_folder,
                                   debug_logs=get_debug_text())
        except Exception as e:
            tb = traceback.format_exc()
            add_debug(tb)
            session_exists = session_file_exists()
            authorized = is_session_authorized()
            return render_template('index.html',
                                   message=f'Ошибка при запуске сессии: {e}\n\n{tb}',
                                   step='parser',
                                   authorized=authorized,
                                   session_exists=session_exists,
                                   api_id=api_id,
                                   api_hash=api_hash,
                                   phone=phone,
                                   channels=channels_raw,
                                   folder_name=folder_name or '',
                                   folder_id=folder_id_raw,
                                   messages_limit=messages_limit,
                                   save_folder=save_folder,
                                   debug_logs=get_debug_text())

    # Иначе выполняем стандартный поток авторизации/парсинга:
    # важно: если кода нет — отправляем код и показываем форму ввода кода (шаг enter_code)
    try:
        result = asyncio.run(_auth_and_parse(api_id, api_hash, phone, code, password,
                                            channels=channels, folder_id=folder_id, folder_name=folder_name,
                                            messages_limit=messages_limit, save_folder=save_folder))
        # логируем ошибку если есть
        if result.get('status') == 'error':
            add_debug(result.get('message') or 'Unknown error')
        session_exists = session_file_exists()
        authorized = is_session_authorized() if session_exists else False
        # возвращаем ту же страницу, backend управляет step (start/enter_code/enter_password/done)
        return render_template('index.html',
                               message=result.get('message'),
                               step=result.get('step', 'start'),
                               authorized=authorized,
                               session_exists=session_exists,
                               api_id=api_id,
                               api_hash=api_hash,
                               phone=phone,
                               channels=channels_raw,
                               folder_name=folder_name or '',
                               folder_id=folder_id_raw,
                               messages_limit=messages_limit,
                               save_folder=save_folder,
                               debug_logs=get_debug_text())
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        session_exists = session_file_exists()
        authorized = is_session_authorized() if session_exists else False
        return render_template('index.html',
                               message=f'Ошибка: {e}\n\n{tb}',
                               step='start',
                               authorized=authorized,
                               session_exists=session_exists,
                               api_id=api_id,
                               api_hash=api_hash,
                               phone=phone,
                               channels=channels_raw,
                               folder_name=folder_name or '',
                               folder_id=folder_id_raw,
                               messages_limit=messages_limit,
                               save_folder=save_folder,
                               debug_logs=get_debug_text())


# Внутри async функций также добавляем add_debug при ошибках
async def _parse_with_existing_session(api_id, api_hash, channels, folder_id, folder_name, messages_limit, save_folder):
    client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            await client.disconnect()
            add_debug('Session file exists but client is not authorized.')
            return {'status': 'error', 'message': 'Сессия найдена, но не авторизована. Удалите старую сессию и повторите.', 'step': 'start'}
        fid = await find_folder_id(client, None)
        add_debug(f"Resolved FOLDER_ID = {fid}")
        await parse_channels(client,
                             channels=(channels if channels is not None else (load_settings().get('selected_channels') or None)),
                             folder_id=folder_id,
                             folder_name=folder_name,
                             messages_limit=messages_limit,
                             save_folder=save_folder,
                             channel_filters=(load_settings().get('channel_filters') or {}),
                             spam_filters=(load_settings().get('spam_filters') or {}))
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        await client.disconnect()
        return {'status': 'error', 'message': f'Ошибка парсинга с существующей сессией: {e}', 'step': 'parser'}
    await client.disconnect()
    return {'status': 'ok', 'message': 'Парсинг завершён (сессия).', 'step': 'done'}


async def _auth_and_parse(api_id, api_hash, phone, code, password, *,
                          channels=None, folder_id=None, folder_name=None, messages_limit=None, save_folder=None):
    # Если кода нет — но передан пароль и уже был запрос кода, попробуем завершить вход паролем
    if not code and password:
        phone_code_hash = CODE_HASHES.get(phone)
        if phone_code_hash:
            client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
            await client.connect()
            try:
                # Попытка войти паролем (после того как раньше был вызов sign_in и получено требование пароля)
                await client.sign_in(password=password)
            except Exception as e:
                tb = traceback.format_exc()
                add_debug(f"sign_in with password failed: {tb}")
                try:
                    await client.disconnect()
                except Exception:
                    pass
                return {'status': 'error', 'message': f'Не удалось войти с паролем: {e}', 'step': 'enter_password'}
            # проверим авторизацию
            try:
                is_auth = await client.is_user_authorized()
                add_debug(f"is_user_authorized after password sign_in: {is_auth}")
                if not is_auth:
                    await client.disconnect()
                    return {'status': 'error', 'message': 'Вход с паролем прошёл, но сессия не авторизована.', 'step': 'enter_password'}
            except Exception as e:
                tb = traceback.format_exc()
                add_debug(f"Error checking auth after password sign_in: {tb}")
                try:
                    await client.disconnect()
                except Exception:
                    pass
                return {'status': 'error', 'message': f'Ошибка проверки авторизации: {e}', 'step': 'enter_password'}

            # записать meta и продолжить парсинг (если требуется)
            try:
                write_session_meta(api_id, api_hash)
            except Exception as e:
                add_debug(f"write_session_meta error: {e}")

            CODE_HASHES.pop(phone, None)
            add_debug('Successfully signed in with password for phone ' + str(phone))

            try:
                s = load_settings()
                await parse_channels(client,
                                     channels=(channels if channels is not None else (s.get('selected_channels') or None)),
                                     folder_id=folder_id,
                                     folder_name=folder_name,
                                     messages_limit=messages_limit,
                                     save_folder=save_folder,
                                     channel_filters=(s.get('channel_filters') or {}))
            except Exception as e:
                tb = traceback.format_exc()
                add_debug(tb)
                await client.disconnect()
                return {'status': 'error', 'message': f'Ошибка парсинга: {e}', 'step': 'start'}

            await client.disconnect()
            add_debug('Parsing finished successfully (after password sign_in)')
            return {'status': 'ok', 'message': 'Парсинг завершён!', 'step': 'done'}

    # Если кода нет — отправляем и сохраняем phone_code_hash
    if not code:
        # если уже был отправлен код — не шлём повторно, просто показываем шаг ввода кода
        if CODE_HASHES.get(phone):
            add_debug(f"Code already requested for {phone}, reuse phone_code_hash")
            return {'status': 'code_sent', 'message': 'Код уже отправлен. Введите полученный код.', 'step': 'enter_code'}
        client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
        await client.connect()
        try:
            sent = await client.send_code_request(phone)
            phone_code_hash = getattr(sent, 'phone_code_hash', None)
            if phone_code_hash:
                CODE_HASHES[phone] = phone_code_hash
            await client.disconnect()
            add_debug(f"Sent code request to {phone}, phone_code_hash={'set' if phone_code_hash else 'none'}")
            return {'status': 'code_sent', 'message': 'Код отправлен на номер. Введите полученный код в форме.', 'step': 'enter_code'}
        except Exception as e:
            tb = traceback.format_exc()
            add_debug(tb)
            await client.disconnect()
            return {'status': 'error', 'message': f'Не удалось отправить код: {e}', 'step': 'start'}

    phone_code_hash = CODE_HASHES.get(phone)
    if not phone_code_hash:
        add_debug('phone_code_hash not found for phone ' + str(phone))
        return {'status': 'error', 'message': 'phone_code_hash не найден. Сначала запросите код (отправьте форму без кода).', 'step': 'start'}

    client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
    await client.connect()

    fid = await find_folder_id(client, None)
    add_debug(f"Resolved FOLDER_ID = {fid}")

    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
    except SessionPasswordNeededError:
        if not password:
            await client.disconnect()
            add_debug('SessionPasswordNeededError: password required')
            return {'status': 'need_password', 'message': 'Требуется двухэтапный пароль. Введите пароль в форме.', 'step': 'enter_password'}
        try:
            await client.sign_in(password=password)
        except Exception as e:
            tb = traceback.format_exc()
            add_debug(tb)
            await client.disconnect()
            return {'status': 'error', 'message': f'Не удалось войти с паролем: {e}', 'step': 'enter_password'}
    except PhoneNumberUnoccupiedError:
        # если номер не зарегистрирован — создаём аккаунт с дефолтным именем "User"
        try:
            await client.sign_up(code=code, first_name='User', last_name=None)
            add_debug(f"Signed up new account for {phone} with default name")
        except Exception as e:
            tb = traceback.format_exc()
            add_debug(tb)
            await client.disconnect()
            return {'status': 'error', 'message': f'Ошибка при регистрации: {e}', 'step': 'start'}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        await client.disconnect()
        return {'status': 'error', 'message': f'Ошибка входа: {e}', 'step': 'start'}

    # --- NEW: явная проверка авторизации после sign_in ---
    try:
        is_auth = await client.is_user_authorized()
        add_debug(f"is_user_authorized after sign_in: {is_auth}")
        if not is_auth:
            # попытка сохранить сессию и перепроверить
            try:
                await client.disconnect()
            except Exception:
                pass
            add_debug("Sign-in finished but session is not authorized.")
            return {'status': 'error', 'message': 'Вход выполнен, но сессия не помечена как авторизованная. Проверьте код/пароль и повторите.', 'step': 'start'}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(f"Error checking authorization after sign_in: {tb}")
        try:
            await client.disconnect()
        except Exception:
            pass
        return {'status': 'error', 'message': f'Ошибка проверки авторизации: {e}', 'step': 'start'}
    # --- END NEW ---

    # запись meta здесь — после успешного входа/регистрации и проверки авторизации
    try:
        write_session_meta(api_id, api_hash)
    except Exception as e:
        add_debug(f"write_session_meta error: {e}")

    CODE_HASHES.pop(phone, None)
    add_debug('Successfully signed in for phone ' + str(phone))

    try:
        s = load_settings()
        await parse_channels(client,
                             channels=(channels if channels is not None else (s.get('selected_channels') or None)),
                             folder_id=folder_id,
                             folder_name=folder_name,
                             messages_limit=messages_limit,
                             save_folder=save_folder,
                             channel_filters=(s.get('channel_filters') or {}),
                             spam_filters=(s.get('spam_filters') or {}))
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        await client.disconnect()
        return {'status': 'error', 'message': f'Ошибка парсинга: {e}', 'step': 'start'}

    await client.disconnect()
    add_debug('Parsing finished successfully')
    return {'status': 'ok', 'message': 'Парсинг завершён!', 'step': 'done'}


@app.route('/session/delete', methods=['POST'])
def session_delete():
    deleted = []
    for p in session_file_paths():
        try:
            if p.exists():
                p.unlink()
                deleted.append(str(p.name))
        except Exception as e:
            add_debug(f"Failed to delete {p}: {e}")
    add_debug(f"Deleted session files: {deleted}" if deleted else "No session files to delete")
    # вернуть главную страницу сразу
    return index()


SETTINGS_FILE = Path(__file__).resolve().parent / "settings.json"

def load_settings():
    try:
        if SETTINGS_FILE.exists():
            return json.loads(SETTINGS_FILE.read_text(encoding='utf-8'))
    except Exception as e:
        add_debug(f"load_settings error: {e}")
    return {}

def save_settings(data: dict):
    try:
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        add_debug("Settings saved")
        return True
    except Exception as e:
        add_debug(f"save_settings error: {e}")
        return False

# API: получить список каналов с опциональным поиском по имени/username
@app.route('/api/channels', methods=['GET'])
def api_channels():
    if not is_session_authorized():
        return {"error": "not_authorized"}, 401
    q = (request.args.get('q') or '').strip().lower()
    folder_id_raw = request.args.get('folder_id')
    if folder_id_raw in (None, '', 'None'):
        folder_id = None
    else:
        try:
            folder_id = int(folder_id_raw)
        except Exception:
            folder_id = folder_id_raw

    try:
        api_id, api_hash = get_session_api()

        async def _get():
            client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
            await client.connect()
            try:
                out = []
                try:
                    targets = await get_targets(client, None, folder_id, None)
                except Exception as e:
                    add_debug(f"get_targets raised: {e}")
                    targets = []

                if targets:
                    for ent in targets:
                        title = getattr(ent, 'title', getattr(ent, 'username', str(getattr(ent, 'id', 'unknown'))))
                        safe = (getattr(ent, 'username', None) or str(getattr(ent, 'id', 'unknown'))).strip('@')
                        item = {"id": getattr(ent, 'id', None), "title": title, "username": getattr(ent, 'username', None) or safe}
                        if q:
                            t = (item["title"] or "").lower()
                            u = (item["username"] or "").lower()
                            if q not in t and q not in u:
                                continue
                        out.append(item)
                    add_debug(f"Found {len(out)} channels via get_targets for folder id={folder_id} (q='{q}').")
                    return out

                dialogs = await client.get_dialogs()
                for d in dialogs:
                    d_folder = getattr(d, 'folder_id', None)
                    if folder_id is not None and d_folder != folder_id:
                        continue
                    ent = d.entity
                    title = getattr(ent, 'title', getattr(ent, 'username', str(getattr(ent, 'id', 'unknown'))))
                    safe = (getattr(ent, 'username', None) or str(getattr(ent, 'id', 'unknown'))).strip('@')
                    item = {"id": getattr(ent, 'id', None), "title": title, "username": getattr(ent, 'username', None) or safe}
                    if q:
                        t = (item["title"] or "").lower()
                        u = (item["username"] or "").lower()
                        if q not in t and q not in u:
                            continue
                    out.append(item)
                add_debug(f"Found {len(out)} channels in dialogs for folder id={folder_id} (q='{q}').")
                return out
            finally:
                await client.disconnect()

        channels = asyncio.run(_get())
        return {"channels": channels}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

@app.route('/api/channel_photo', methods=['GET'])
def api_channel_photo():
    if not is_session_authorized():
        return {"error": "not_authorized"}, 401
    id_raw = request.args.get('id')
    if not id_raw:
        return {"data_url": None}
    try:
        ch_id = int(id_raw)
    except Exception:
        ch_id = id_raw

    try:
        api_id, api_hash = get_session_api()

        async def _get():
            client = TelegramClient(cfg.SESSION_NAME, int(api_id), api_hash)
            await client.connect()
            try:
                ent = await client.get_entity(ch_id)
                bio = io.BytesIO()
                try:
                    await client.download_profile_photo(ent, file=bio)
                except Exception as e:
                    add_debug(f"download_profile_photo error: {e}")
                    return None
                data = bio.getvalue()
                if not data:
                    return None
                b64 = base64.b64encode(data).decode('ascii')
                return "data:image/jpeg;base64," + b64
            finally:
                await client.disconnect()

        data_url = asyncio.run(_get())
        return {"data_url": data_url}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

# API: загрузить/вернуть сохранённые настройки
@app.route('/api/load_settings', methods=['GET'])
def api_load_settings():
    return {"settings": load_settings()}

# API: сохранить настройки (selected folder, channels, filters)
@app.route('/api/save_settings', methods=['POST'])
def api_save_settings():
    try:
        data = request.get_json(force=True)
        ok = save_settings(data)
        return {"ok": ok}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

# Analytics API
@app.route('/api/analytics/signals', methods=['GET'])
def api_analytics_signals():
    try:
        ensure_indexes()
        page = int(request.args.get('page') or 1)
        size = int(request.args.get('page_size') or 25)
        q = {
            'q': request.args.get('q') or None,
            'type': request.args.get('type') or None,
            'symbol': request.args.get('symbol') or None,
            'source': request.args.get('source') or None,
            'date_from': request.args.get('date_from') or None,
            'date_to': request.args.get('date_to') or None,
        }
        res = query_signals(q, page=page, page_size=size, sort=[('date', -1)])
        res['items'] = enrich_signals_for_cards(res.get('items') or [])
        return res
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

@app.route('/api/analytics/stats', methods=['GET'])
def api_analytics_stats():
    try:
        ensure_indexes()
        return stats_summary()
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

@app.route('/api/analytics/export', methods=['GET'])
def api_analytics_export():
    try:
        ensure_indexes()
        filters = {
            'q': request.args.get('q') or None,
            'type': request.args.get('type') or None,
            'symbol': request.args.get('symbol') or None,
            'source': request.args.get('source') or None,
            'date_from': request.args.get('date_from') or None,
            'date_to': request.args.get('date_to') or None,
        }
        csv = export_csv(filters)
        return csv, 200, {'Content-Type': 'text/csv; charset=utf-8'}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

@app.route('/api/analytics/backup', methods=['POST'])
def api_analytics_backup():
    try:
        p = backup_dump()
        return {"path": p}
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500

# Spam API
@app.route('/api/spam/stats', methods=['GET'])
def api_spam_stats():
    try:
        return spam_stats()
    except Exception as e:
        tb = traceback.format_exc()
        add_debug(tb)
        return {"error": str(e)}, 500


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5000, debug=False)
