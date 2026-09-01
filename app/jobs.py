"""Реестр задач скачивания: состояние в памяти + пул потоков."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields
from typing import Any

from . import config

# queued -> downloading -> merging -> uploading -> done | error | cancelled
@dataclass
class Job:
    id: str
    url: str
    title: str = ""
    folder: str = ""
    quality: str = ""
    key: str = ""
    status: str = "queued"
    stage_text: str = "В очереди"
    progress: float = 0.0        # 0..100 по текущему этапу
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed: float | None = None   # байт/с
    eta: int | None = None       # секунд
    uploaded_bytes: int = 0
    size: int = 0
    error: str = ""
    created_at: str = ""
    cancel_requested: bool = False
    _lock: Any = field(default_factory=threading.Lock, repr=False)

    def update(self, **kwargs) -> None:
        with self._lock:
            for k, v in kwargs.items():
                setattr(self, k, v)

    def as_dict(self) -> dict:
        # asdict() делает deepcopy всех полей и спотыкается о threading.Lock,
        # поэтому собираем словарь сами, пропуская служебное поле.
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name != "_lock"}


class JobRegistry:
    def __init__(self, max_workers: int) -> None:
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="yt2s3")

    def create(self, **kwargs) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], **kwargs)
        with self._lock:
            self._jobs[job.id] = job
            # держим историю в разумных пределах
            while len(self._jobs) > 100:
                self._jobs.popitem(last=False)
        return job

    def submit(self, job: Job, fn) -> None:
        self._pool.submit(fn, job)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def all(self) -> list[Job]:
        with self._lock:
            return list(reversed(self._jobs.values()))


registry = JobRegistry(config.MAX_WORKERS)
