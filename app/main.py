"""FastAPI-приложение: веб-интерфейс и API для скачивания YouTube -> S3."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, downloader
from .storage import backend as s3
from .jobs import registry

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="yt2s3", description="Скачивание видео с YouTube прямо в S3-бакет")


class InfoRequest(BaseModel):
    url: str = Field(min_length=5)


class DownloadRequest(BaseModel):
    url: str = Field(min_length=5)
    quality: str = Field(default="1080", description="Высота кадра (1080) или 'audio'")
    folder: str = Field(default="", description="Папка в бакете, например courses/golang")
    title: str = ""


class FolderRequest(BaseModel):
    folder: str = Field(min_length=1)


def _require_s3() -> None:
    """Понятная ошибка вместо сырого исключения boto3, если S3 не настроен."""
    check = s3.check_connection()
    if not check["ok"]:
        raise HTTPException(status_code=502, detail=f"S3 недоступен: {check['error']}")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "s3": s3.check_connection()}


@app.post("/api/info")
def video_info(req: InfoRequest) -> dict:
    """Метаданные видео и доступные разрешения."""
    try:
        return downloader.fetch_info(req.url.strip())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/folders")
def folders() -> dict:
    """Плоский список всех папок бакета — для выбора места сохранения."""
    _require_s3()
    try:
        return {"bucket": config.S3_BUCKET, "folders": s3.list_all_folders()}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/folders")
def add_folder(req: FolderRequest) -> dict:
    _require_s3()
    try:
        return {"folder": s3.create_folder(req.folder)}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/library")
def library(prefix: str = Query("", description="Папка внутри бакета")) -> dict:
    """Что лежит в бакете: вложенные папки и видео в текущей папке."""
    _require_s3()
    try:
        return s3.library(prefix)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/link")
def link(key: str = Query(..., min_length=1), expires: int = Query(3600, ge=60, le=604800)) -> dict:
    """Временная ссылка на файл в бакете — для просмотра или скачивания."""
    _require_s3()
    if not s3.key_exists(key):
        raise HTTPException(status_code=404, detail="Объект не найден")
    return {"key": key, "url": s3.presigned_url(key, expires), "expires_in": expires}


@app.post("/api/download")
def start_download(req: DownloadRequest) -> dict:
    """Ставит задачу в очередь: скачать выбранное качество и залить в S3."""
    _require_s3()

    job = registry.create(
        url=req.url.strip(),
        title=req.title,
        folder=s3.normalize_prefix(req.folder),
        quality=req.quality,
    )
    registry.submit(job, downloader.run_job)
    return job.as_dict()


@app.get("/api/jobs")
def jobs() -> dict:
    return {"jobs": [j.as_dict() for j in registry.all()]}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict:
    job = registry.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    return job.as_dict()


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    job = registry.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    if job.status in {"done", "error", "cancelled"}:
        return job.as_dict()
    job.update(cancel_requested=True, stage_text="Отменяю…")
    return job.as_dict()


@app.exception_handler(ValueError)
def value_error_handler(_, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
