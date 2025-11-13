import os

# Заполните здесь или поставьте значения в переменные окружения TG_API_ID, TG_API_HASH, TG_PHONE
API_ID = int(os.getenv('TG_API_ID') or 21893478)             # замените на ваш API ID
API_HASH = os.getenv('TG_API_HASH') or '7ca294f4dd09e8cec58f6b805f3ef472'    # замените на ваш API Hash
PHONE = os.getenv('TG_PHONE') or '+436889267835'           # ваш номер в формате +7...

SESSION_NAME = os.getenv('SESSION_NAME') or 'session'     # имя сессионного файла

# Список каналов для парсинга: username, ссылка или числовой id (можно оставить пустым)
CHANNELS = [
    # '@example_channel',
    # 'https://t.me/example_channel',
    # -1001234567890,
]

# Если хотите парсить все каналы из определённой папки, укажите её ID или имя.
# CHANNELS имеет приоритет над папкой.
FOLDER_ID = 7           # например 1, 2 или None
FOLDER_NAME = 'SignalHubTST'  # имя папки, из которой нужно парсить (или None)

# Парсер
MESSAGES_LIMIT = 100   # сколько сообщений брать из каждого канала
SAVE_FOLDER = os.getenv('SAVE_FOLDER') or 'data'  # папка для сохранения JSON файлов

EXCEL_PATH = os.getenv('EXCEL_PATH') or 'data/signals.xlsx'
SPAM_LOG_PATH = os.getenv('SPAM_LOG_PATH') or 'data/spam_logs.xlsx'
BACKUP_DIR = os.getenv('BACKUP_DIR') or 'data/backups'
