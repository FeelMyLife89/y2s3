"""Получение информации о видео и скачивание с последующей заливкой в S3."""

from __future__ import annotations

import re
import shutil
import unicodedata
from pathlib import Path

from yt_dlp import YoutubeDL

from . import config
from .storage import backend as s3
from .jobs import Job


class CancelledError(Exception):
    """Пользователь отменил задачу."""


def _base_opts() -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "retries": 10,
        "fragment_retries": 10,
        "concurrent_fragment_downloads": 5,
    }
    if config.COOKIES_FROM_BROWSER:
        opts["cookiesfrombrowser"] = (config.COOKIES_FROM_BROWSER,)
    return opts


def safe_name(title: str, limit: int = 120) -> str:
    """Имя файла без слэшей и служебных символов, пригодное для ключа S3."""
    title = unicodedata.normalize("NFC", title)
    title = re.sub(r"[\\/\x00-\x1f]", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .")
    return (title[:limit].strip() or "video")


def fetch_info(url: str) -> dict:
    """Метаданные видео и список доступных разрешений."""
    with YoutubeDL({**_base_opts(), "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)

    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries", []) if e]
        if not entries:
            raise ValueError("По ссылке не найдено видео")
        info = entries[0]

    by_height: dict[int, dict] = {}
    audio_sizes: list[int] = []

    for f in info.get("formats", []):
        size = f.get("filesize") or f.get("filesize_approx") or 0
        if f.get("vcodec") == "none" and f.get("acodec") != "none":
            if size:
                audio_sizes.append(size)
            continue
        height = f.get("height")
        if not height or f.get("vcodec") == "none":
            continue
        current = by_height.get(height)
        # для оценки размера берём самый «тяжёлый» вариант этой высоты
        if not current or size > current["video_size"]:
            by_height[height] = {
                "height": height,
                "fps": f.get("fps"),
                "video_size": size,
                "codecs": {f.get("vcodec", "").split(".")[0]},
            }
        else:
            current["codecs"].add(f.get("vcodec", "").split(".")[0])

    audio_size = min(audio_sizes) if audio_sizes else 0
    qualities = []
    for height in sorted(by_height, reverse=True):
        item = by_height[height]
        total = item["video_size"] + audio_size if item["video_size"] else 0
        qualities.append({
            "id": str(height),
            "label": f"{height}p" + (f" {int(item['fps'])}fps" if item.get("fps") and item["fps"] >= 50 else ""),
            "height": height,
            "fps": item.get("fps"),
            "codecs": sorted(c for c in item["codecs"] if c),
            "approx_size": total,
        })

    qualities.append({
        "id": config.AUDIO_ONLY,
        "label": "Только звук (mp3)",
        "height": 0,
        "fps": None,
        "codecs": ["mp3"],
        "approx_size": audio_size,
    })

    return {
        "id": info.get("id"),
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or "",
        "duration": info.get("duration") or 0,
        "thumbnail": info.get("thumbnail"),
        "webpage_url": info.get("webpage_url") or url,
        "qualities": qualities,
    }


def _format_for(quality: str) -> str:
    if quality == config.AUDIO_ONLY:
        return "bestaudio/best"
    height = int(quality)
    return (
        f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height}]+bestaudio/"
        f"best[height<={height}]/best"
    )


def run_job(job: Job) -> None:
    """Полный цикл: скачать во временную папку -> залить в S3 -> убрать за собой."""
    workdir = config.TMP_DIR / job.id
    workdir.mkdir(parents=True, exist_ok=True)

    try:
        job.update(status="downloading", stage_text="Читаю данные видео", progress=0.0)

        def hook(d: dict) -> None:
            if job.cancel_requested:
                raise CancelledError()
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes") or 0
                job.update(
                    status="downloading",
                    stage_text="Скачиваю с YouTube",
                    downloaded_bytes=done,
                    total_bytes=total,
                    speed=d.get("speed"),
                    eta=d.get("eta"),
                    progress=round(done / total * 100, 1) if total else 0.0,
                )
            elif d["status"] == "finished":
                job.update(stage_text="Собираю файл (ffmpeg)", status="merging", progress=100.0)

        opts = {
            **_base_opts(),
            "format": _format_for(job.quality),
            "outtmpl": str(workdir / "%(title).120B [%(id)s].%(ext)s"),
            "progress_hooks": [hook],
            "postprocessors": [],
        }
        if job.quality == config.AUDIO_ONLY:
            opts["postprocessors"].append(
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
            )
        else:
            opts["merge_output_format"] = "mp4"
            opts["postprocessors"].append({"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"})

        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(job.url, download=True)

        job.update(title=info.get("title") or job.title)

        files = [p for p in workdir.iterdir() if p.is_file() and not p.name.endswith(".part")]
        if not files:
            raise RuntimeError("yt-dlp не оставил файла после скачивания")
        local = max(files, key=lambda p: p.stat().st_size)

        size = local.stat().st_size
        key = f"{s3.normalize_prefix(job.folder)}{safe_name(local.stem)}{local.suffix}"
        job.update(
            status="uploading",
            stage_text="Заливаю в S3",
            progress=0.0,
            size=size,
            key=key,
            uploaded_bytes=0,
        )

        def on_upload(chunk: int) -> None:
            if job.cancel_requested:
                raise CancelledError()
            done = job.uploaded_bytes + chunk
            job.update(
                uploaded_bytes=done,
                progress=round(done / size * 100, 1) if size else 0.0,
            )

        s3.upload(local, key, progress=on_upload)
        job.update(status="done", stage_text="Готово", progress=100.0, eta=0, speed=None)

    except CancelledError:
        job.update(status="cancelled", stage_text="Отменено", error="")
    except Exception as exc:  # noqa: BLE001 — текст ошибки уходит в интерфейс
        job.update(status="error", stage_text="Ошибка", error=str(exc))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
