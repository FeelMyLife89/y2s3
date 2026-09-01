"""Выбор хранилища: Nextcloud (WebDAV) или S3. Оба модуля дают одинаковый интерфейс."""

from . import config

if config.STORAGE_BACKEND == "nextcloud":
    from . import nextcloud as backend
else:
    from . import s3 as backend

__all__ = ["backend"]
