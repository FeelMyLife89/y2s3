"""Конфигурация приложения: читается из переменных окружения и .env."""

import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _clean(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


S3_ENDPOINT_URL = _clean("S3_ENDPOINT_URL") or None
S3_BUCKET = _clean("S3_BUCKET")
S3_REGION = _clean("S3_REGION", "us-east-1")
S3_ADDRESSING_STYLE = _clean("S3_ADDRESSING_STYLE", "path" if S3_ENDPOINT_URL else "auto")
AWS_ACCESS_KEY_ID = _clean("AWS_ACCESS_KEY_ID") or None
AWS_SECRET_ACCESS_KEY = _clean("AWS_SECRET_ACCESS_KEY") or None

# --- Хранилище: nextcloud | s3 ---
STORAGE_BACKEND = _clean("STORAGE_BACKEND", "s3").lower()

# --- Nextcloud (WebDAV) ---
NC_URL = _clean("NC_URL")
NC_USER = _clean("NC_USER")
NC_PASSWORD = _clean("NC_PASSWORD")
# Папка внутри Nextcloud, куда складывать видео. Пусто — корень.
NC_ROOT = _clean("NC_ROOT").strip("/")

HOST = _clean("HOST", "127.0.0.1")
PORT = int(_clean("PORT", "8000"))
MAX_WORKERS = int(_clean("MAX_WORKERS", "2"))
COOKIES_FROM_BROWSER = _clean("COOKIES_FROM_BROWSER") or None

TMP_DIR = Path(_clean("TMP_DIR") or (Path(tempfile.gettempdir()) / "yt2s3"))
TMP_DIR.mkdir(parents=True, exist_ok=True)

# Видеоформаты, которые предлагаем в интерфейсе, кроме «только звук»
AUDIO_ONLY = "audio"
