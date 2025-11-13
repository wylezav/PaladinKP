import asyncio
import traceback
from telethon import TelegramClient
import config as cfg

async def main():
    client = TelegramClient(cfg.SESSION_NAME, int(cfg.API_ID), cfg.API_HASH)
    await client.connect()
    try:
        print("\n=== All channels only (skip users/LS) ===")
        dialogs = await client.get_dialogs()
        count = 0
        for d in dialogs:
            ent = getattr(d, 'entity', None)
            if ent is None:
                continue

            # оставляем только каналы
            if getattr(d, 'is_channel', False) != True:
                continue

            # id обязательно
            ent_id = getattr(ent, 'id', None)
            if ent_id is None:
                continue

            title = getattr(ent, 'title', None) or getattr(ent, 'username', None) or str(ent_id)
            folder = getattr(d, 'folder_id', None)
            print(f'  folder_id={folder!r} | id={ent_id!r} | title="{title}" | raw_entity={type(ent).__name__}')
            count += 1

        print(f"\nTotal channels found: {count}")
        print("\n=== Done ===\n")
    except Exception:
        print("Exception during debug run:\n", traceback.format_exc())
    finally:
        await client.disconnect()

if __name__ == '__main__':
    asyncio.run(main())
