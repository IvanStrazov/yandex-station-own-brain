"""Конфигурация сервиса из переменных окружения (.env)."""
import os
from dotenv import load_dotenv

load_dotenv()


def _parse_clients(raw: str) -> dict:
    """CLIENT_KEYS="key1:имя1,key2:имя2" -> {key: name}."""
    out = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            key, name = part.split(":", 1)
        else:
            key, name = part, "client"
        key = key.strip()
        if key:
            out[key] = name.strip() or "client"
    return out


# --- LLM (любой OpenAI-совместимый эндпоинт) ---
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-flash")
REASONING_EFFORT = os.getenv("REASONING_EFFORT", "minimal")  # пусто = не слать
MAX_OUTPUT_TOKENS = int(os.getenv("MAX_OUTPUT_TOKENS", "1024"))

# --- Yandex Search API ---
YANDEX_SEARCH_KEY = os.getenv("YANDEX_SEARCH_KEY", "")
YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID", "")
YANDEX_SEARCH_TYPE = os.getenv("YANDEX_SEARCH_TYPE", "SEARCH_TYPE_RU")
YANDEX_SEARCH_URL = os.getenv(
    "YANDEX_SEARCH_URL", "https://searchapi.api.cloud.yandex.net/v2/web/search"
)
YANDEX_RPS = float(os.getenv("YANDEX_RPS", "1"))  # лимит запросов/сек (общий)

# --- клиенты (станции/друзья) ---
CLIENT_KEYS = _parse_clients(os.getenv("CLIENT_KEYS", ""))

# --- Fish Audio TTS (свой голос вместо Алисы) ---
# Тарификация по размеру ВХОДНОГО текста (UTF-8 байты). Для разработки берём
# бесплатный быстрый s2.1-pro-free; на платный s3-pro переключаемся сменой
# FISH_MODEL (API общий). Ключ — в .env (секрет).
FISH_API_KEY = os.getenv("FISH_API_KEY", "")
FISH_TTS_URL = os.getenv("FISH_TTS_URL", "https://api.fish.audio/v1/tts")
FISH_MODEL = os.getenv("FISH_MODEL", "s2.1-pro-free")
FISH_VOICE = os.getenv("FISH_VOICE", "")  # reference_id голоса из библиотеки; пусто = дефолтный
FISH_SAMPLE_RATE = int(os.getenv("FISH_SAMPLE_RATE", "48000"))  # 48к моно — совпадает с OpusHead колонки
FISH_LATENCY = os.getenv("FISH_LATENCY", "balanced")  # low недоступен на free; balanced
FISH_LANGUAGE = os.getenv("FISH_LANGUAGE", "ru")  # только для нормализации текста
FISH_TIMEOUT = float(os.getenv("FISH_TIMEOUT", "30"))
FISH_ENABLED = os.getenv("FISH_ENABLED", "1") != "0"

# --- тайминги для голоса ---
SEARCH_TIMEOUT = float(os.getenv("SEARCH_TIMEOUT", "6"))
OVERALL_DEADLINE = float(os.getenv("OVERALL_DEADLINE", "18"))
MAX_SEARCH_ROUNDS = int(os.getenv("MAX_SEARCH_ROUNDS", "1"))
SEARCH_RESULTS = int(os.getenv("SEARCH_RESULTS", "6"))
# подгрузка содержимого верхних страниц выдачи (а не только сниппеты)
FETCH_PAGES = int(os.getenv("FETCH_PAGES", "2"))
FETCH_TIMEOUT = float(os.getenv("FETCH_TIMEOUT", "4"))
FETCH_MAX_CHARS = int(os.getenv("FETCH_MAX_CHARS", "1800"))

# --- leisure-bot (афиша событий) как инструмент ---
LEISURE_API_URL = os.getenv("LEISURE_API_URL", "http://127.0.0.1:8090").rstrip("/")
LEISURE_TIMEOUT = float(os.getenv("LEISURE_TIMEOUT", "12"))
LEISURE_ENABLED = os.getenv("LEISURE_ENABLED", "1") != "0"

# --- поведение агента ---
DEFAULT_CITY = os.getenv("DEFAULT_CITY", "")  # город по умолчанию, если не указан; пусто = не предполагать

# --- память агента (SQLite + FTS5, по клиентам) ---
MEMORY_ENABLED = os.getenv("MEMORY_ENABLED", "1") != "0"
MEMORY_DB = os.getenv("MEMORY_DB", "memory.db")
MEMORY_PROFILE_LIMIT = int(os.getenv("MEMORY_PROFILE_LIMIT", "15"))  # сколько profile-фактов всегда
MEMORY_NOTE_LIMIT = int(os.getenv("MEMORY_NOTE_LIMIT", "6"))  # сколько эпизодических по индексу
MEMORY_MAX_CHARS = int(os.getenv("MEMORY_MAX_CHARS", "1000"))  # потолок на блок памяти в промпте
# писать ли память прямо во время запроса (инструменты remember/forget у агента).
# По умолчанию ВЫКЛ: портрет ведётся фоново, не на горячем пути голосового ответа.
MEMORY_INLINE_WRITE = os.getenv("MEMORY_INLINE_WRITE", "0") != "0"

# --- портрет пользователя (фоновое ведение, НЕ во время активных запросов) ---
# Горячий путь только логирует реплики в transcript; отдельный процесс
# (app.portrait_update, запускается по systemd-таймеру) разбирает их и обновляет портрет.
PORTRAIT_ENABLED = os.getenv("PORTRAIT_ENABLED", "1") != "0"
PORTRAIT_TRANSCRIPT_CAP = int(os.getenv("PORTRAIT_TRANSCRIPT_CAP", "80"))  # хранить последние N реплик/клиент
PORTRAIT_MIN_TURNS = int(os.getenv("PORTRAIT_MIN_TURNS", "1"))  # обновлять, если накопилось >= N новых реплик
PORTRAIT_MAX_CHARS = int(os.getenv("PORTRAIT_MAX_CHARS", "900"))  # потолок на весь портрет в промпте
PORTRAIT_MODEL = os.getenv("PORTRAIT_MODEL", LLM_MODEL)  # модель для фоновой консолидации
PORTRAIT_MAX_TOKENS = int(os.getenv("PORTRAIT_MAX_TOKENS", "500"))
PORTRAIT_TIMEOUT = float(os.getenv("PORTRAIT_TIMEOUT", "60"))  # фон, можно не спешить
# глубина памяти: full — подробно, light — только поверхностное (имя, вкусы, увлечения), off — не запоминать
# владелец — хозяин колонки (тот, чей это портрет); гости — все остальные люди из разговоров
PORTRAIT_OWNER_DEPTH = os.getenv("PORTRAIT_OWNER_DEPTH", "full").strip().lower()
PORTRAIT_GUESTS_DEPTH = os.getenv("PORTRAIT_GUESTS_DEPTH", "light").strip().lower()
PORTRAIT_OWNER_NAME = os.getenv("PORTRAIT_OWNER_NAME", "").strip()  # подсказка модели, кто хозяин (необязательно)

# --- сервер ---
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8080"))
USAGE_LOG = os.getenv("USAGE_LOG", "usage.jsonl")
