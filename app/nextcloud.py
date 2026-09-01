"""Хранилище поверх Nextcloud (WebDAV). Интерфейс совместим с app/s3.py."""

from __future__ import annotations

import mimetypes
import posixpath
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Callable
from urllib.parse import quote, unquote

import requests

from . import config

VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".mp3", ".m4a", ".opus"}

_DAV_NS = {"d": "DAV:"}
_CHUNK = 8 * 1024 * 1024


def _auth() -> tuple[str, str]:
    return (config.NC_USER, config.NC_PASSWORD)


def _dav_root() -> str:
    """Базовый URL WebDAV пользователя без завершающего слэша."""
    return f"{config.NC_URL.rstrip('/')}/remote.php/dav/files/{quote(config.NC_USER)}"


def _abs(key: str) -> str:
    """Ключ вида `videos/clip.mp4` -> полный URL на WebDAV."""
    base = posixpath.join(config.NC_ROOT.strip("/"), key.strip("/")) if config.NC_ROOT else key.strip("/")
    return f"{_dav_root()}/{quote(base)}"


def _rel(href: str) -> str:
    """Href из ответа PROPFIND -> ключ относительно NC_ROOT."""
    path = unquote(href)
    marker = f"/remote.php/dav/files/{config.NC_USER}/"
    if marker in path:
        path = path.split(marker, 1)[1]
    path = path.strip("/")
    root = config.NC_ROOT.strip("/")
    if root and path.startswith(root):
        path = path[len(root):].strip("/")
    return path


@dataclass
class RemoteObject:
    key: str
    name: str
    size: int
    last_modified: str

    def as_dict(self) -> dict:
        return {"key": self.key, "name": self.name, "size": self.size, "last_modified": self.last_modified}


def normalize_prefix(prefix: str | None) -> str:
    """`videos/go` -> `videos/go/`, пустая строка -> корень."""
    prefix = (prefix or "").strip().strip("/")
    return f"{prefix}/" if prefix else ""


def _propfind(key: str, depth: str = "1") -> list[dict]:
    body = (
        '<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop>'
        "<d:displayname/><d:getcontentlength/><d:getlastmodified/><d:resourcetype/>"
        "</d:prop></d:propfind>"
    )
    resp = requests.request(
        "PROPFIND",
        _abs(key) + "/" if key and not key.endswith("/") else _abs(key),
        auth=_auth(),
        headers={"Depth": depth, "Content-Type": "application/xml"},
        data=body,
        timeout=30,
    )
    if resp.status_code == 404:
        return []
    resp.raise_for_status()

    items: list[dict] = []
    for r in ET.fromstring(resp.content).findall("d:response", _DAV_NS):
        href = r.findtext("d:href", "", _DAV_NS)
        props = r.find("d:propstat/d:prop", _DAV_NS)
        if props is None:
            continue
        is_dir = props.find("d:resourcetype/d:collection", _DAV_NS) is not None
        items.append(
            {
                "key": _rel(href),
                "is_dir": is_dir,
                "size": int(props.findtext("d:getcontentlength", "0", _DAV_NS) or 0),
                "modified": props.findtext("d:getlastmodified", "", _DAV_NS),
            }
        )
    return items


def list_prefix(prefix: str | None = None) -> dict:
    """Содержимое одной папки: вложенные папки + файлы."""
    prefix = normalize_prefix(prefix)
    folders: list[str] = []
    files: list[dict] = []

    for item in _propfind(prefix):
        key = item["key"]
        if not key or key.rstrip("/") == prefix.rstrip("/"):
            continue  # сама папка
        if item["is_dir"]:
            folders.append(key.rstrip("/") + "/")
        else:
            files.append(
                RemoteObject(
                    key=key,
                    name=posixpath.basename(key),
                    size=item["size"],
                    last_modified=item["modified"],
                ).as_dict()
            )

    return {"prefix": prefix, "folders": sorted(folders), "files": sorted(files, key=lambda f: f["name"])}


def list_all_folders(prefix: str = "", _depth: int = 0) -> list[str]:
    """Все папки на любой глубине — для выпадающего списка."""
    if _depth > 6:
        return []
    found: list[str] = []
    for folder in list_prefix(prefix)["folders"]:
        found.append(folder)
        found.extend(list_all_folders(folder, _depth + 1))
    return sorted(set(found))


def library(prefix: str | None = None) -> dict:
    data = list_prefix(prefix)
    videos = [f for f in data["files"] if any(f["name"].lower().endswith(e) for e in VIDEO_EXT)]
    others = [f for f in data["files"] if f not in videos]
    return {
        "bucket": config.NC_ROOT or "/",
        "prefix": data["prefix"],
        "folders": data["folders"],
        "videos": videos,
        "other_files": others,
    }


def create_folder(prefix: str) -> str:
    """MKCOL по всей цепочке — Nextcloud не создаёт вложенные папки сам."""
    prefix = normalize_prefix(prefix)
    parts = [p for p in prefix.strip("/").split("/") if p]
    path = ""
    for part in parts:
        path = f"{path}{part}/"
        resp = requests.request("MKCOL", _abs(path), auth=_auth(), timeout=30)
        if resp.status_code not in (201, 405):  # 405 — уже существует
            resp.raise_for_status()
    return prefix


def _ensure_root() -> None:
    """MKCOL по цепочке NC_ROOT. Путь строится от корня WebDAV, а не через _abs()."""
    parts = [p for p in config.NC_ROOT.strip("/").split("/") if p]
    path = ""
    for part in parts:
        path = f"{path}/{quote(part)}" if path else f"/{quote(part)}"
        resp = requests.request("MKCOL", f"{_dav_root()}{path}", auth=_auth(), timeout=30)
        if resp.status_code not in (201, 405):
            resp.raise_for_status()


def _reader(path, progress: Callable[[int], None] | None):
    with open(path, "rb") as fh:
        while chunk := fh.read(_CHUNK):
            if progress:
                progress(len(chunk))
            yield chunk


def upload(path, key: str, progress: Callable[[int], None] | None = None) -> str:
    parent = posixpath.dirname(key)
    if parent:
        create_folder(parent)

    content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
    resp = requests.put(
        _abs(key),
        auth=_auth(),
        data=_reader(path, progress),
        headers={"Content-Type": content_type},
        timeout=(30, 1800),
    )
    resp.raise_for_status()
    return key


def presigned_url(key: str, expires: int = 3600) -> str:
    """Публичная ссылка через OCS Share API. expires игнорируется (Nextcloud задаёт срок сам)."""
    path = posixpath.join(config.NC_ROOT.strip("/"), key.strip("/")) if config.NC_ROOT else key.strip("/")
    resp = requests.post(
        f"{config.NC_URL.rstrip('/')}/ocs/v2.php/apps/files_sharing/api/v1/shares",
        auth=_auth(),
        headers={"OCS-APIRequest": "true", "Accept": "application/json"},
        data={"path": f"/{path}", "shareType": 3},
        timeout=30,
    )
    if resp.ok:
        try:
            return resp.json()["ocs"]["data"]["url"]
        except (KeyError, ValueError):
            pass
    # если поделиться не вышло — отдаём прямую ссылку, она откроется после входа
    return _abs(key)


def key_exists(key: str) -> bool:
    resp = requests.head(_abs(key), auth=_auth(), timeout=15)
    return resp.status_code < 400


def check_connection() -> dict:
    if not config.NC_URL or not config.NC_USER:
        return {"ok": False, "error": "NC_URL или NC_USER не заданы в .env"}
    try:
        resp = requests.request("PROPFIND", _dav_root(), auth=_auth(), headers={"Depth": "0"}, timeout=15)
        if resp.status_code == 401:
            return {"ok": False, "error": "Неверный логин или пароль Nextcloud", "bucket": config.NC_ROOT}
        resp.raise_for_status()
        if config.NC_ROOT:
            _ensure_root()
        return {"ok": True, "bucket": config.NC_ROOT or "/", "endpoint": config.NC_URL}
    except Exception as exc:  # noqa: BLE001 — показываем причину пользователю
        return {"ok": False, "error": str(exc), "bucket": config.NC_ROOT}
