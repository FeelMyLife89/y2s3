"""Работа с S3-совместимым хранилищем (AWS S3 или MinIO)."""

from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from typing import Callable

import boto3
from botocore.config import Config
from boto3.s3.transfer import TransferConfig

from . import config

VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".mp3", ".m4a", ".opus"}

_transfer = TransferConfig(
    multipart_threshold=16 * 1024 * 1024,
    multipart_chunksize=16 * 1024 * 1024,
    max_concurrency=4,
    use_threads=True,
)


def client():
    return boto3.client(
        "s3",
        endpoint_url=config.S3_ENDPOINT_URL,
        region_name=config.S3_REGION,
        aws_access_key_id=config.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=config.AWS_SECRET_ACCESS_KEY,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": config.S3_ADDRESSING_STYLE},
            retries={"max_attempts": 5, "mode": "standard"},
        ),
    )


@dataclass
class S3Object:
    key: str
    name: str
    size: int
    last_modified: str

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "size": self.size,
            "last_modified": self.last_modified,
        }


def normalize_prefix(prefix: str | None) -> str:
    """`videos/go` -> `videos/go/`, пустая строка -> корень бакета."""
    prefix = (prefix or "").strip().strip("/")
    return f"{prefix}/" if prefix else ""


def list_prefix(prefix: str | None = None) -> dict:
    """Содержимое одной «папки»: вложенные папки + файлы."""
    prefix = normalize_prefix(prefix)
    s3 = client()
    folders: list[str] = []
    files: list[dict] = []

    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=config.S3_BUCKET, Prefix=prefix, Delimiter="/"):
        for cp in page.get("CommonPrefixes", []):
            folders.append(cp["Prefix"])
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key == prefix:  # сам маркер папки
                continue
            files.append(
                S3Object(
                    key=key,
                    name=key[len(prefix):],
                    size=obj["Size"],
                    last_modified=obj["LastModified"].isoformat(),
                ).as_dict()
            )

    return {"prefix": prefix, "folders": sorted(folders), "files": sorted(files, key=lambda f: f["name"])}


def list_all_folders() -> list[str]:
    """Все папки бакета на любой глубине — для выпадающего списка."""
    s3 = client()
    seen: set[str] = set()
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=config.S3_BUCKET):
        for obj in page.get("Contents", []):
            parts = obj["Key"].split("/")[:-1]
            for i in range(1, len(parts) + 1):
                seen.add("/".join(parts[:i]) + "/")
    return sorted(seen)


def library(prefix: str | None = None) -> dict:
    """Папки и видео в них — для ручки /api/library."""
    data = list_prefix(prefix)
    videos = [f for f in data["files"] if any(f["name"].lower().endswith(e) for e in VIDEO_EXT)]
    others = [f for f in data["files"] if f not in videos]
    return {
        "bucket": config.S3_BUCKET,
        "prefix": data["prefix"],
        "folders": data["folders"],
        "videos": videos,
        "other_files": others,
    }


def create_folder(prefix: str) -> str:
    prefix = normalize_prefix(prefix)
    if prefix:
        client().put_object(Bucket=config.S3_BUCKET, Key=prefix, Body=b"")
    return prefix


def upload(path, key: str, progress: Callable[[int], None] | None = None) -> str:
    content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
    client().upload_file(
        str(path),
        config.S3_BUCKET,
        key,
        ExtraArgs={"ContentType": content_type},
        Config=_transfer,
        Callback=progress,
    )
    return key


def presigned_url(key: str, expires: int = 3600) -> str:
    return client().generate_presigned_url(
        "get_object",
        Params={"Bucket": config.S3_BUCKET, "Key": key},
        ExpiresIn=expires,
    )


def key_exists(key: str) -> bool:
    from botocore.exceptions import ClientError

    try:
        client().head_object(Bucket=config.S3_BUCKET, Key=key)
        return True
    except ClientError:
        return False


def check_connection() -> dict:
    """Пингуем бакет — чтобы интерфейс сразу показал проблемы с доступом."""
    if not config.S3_BUCKET:
        return {"ok": False, "error": "S3_BUCKET не задан в .env"}
    try:
        client().head_bucket(Bucket=config.S3_BUCKET)
        return {"ok": True, "bucket": config.S3_BUCKET, "endpoint": config.S3_ENDPOINT_URL or "AWS S3"}
    except Exception as exc:  # noqa: BLE001 — показываем причину пользователю
        return {"ok": False, "error": str(exc), "bucket": config.S3_BUCKET}
