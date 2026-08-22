"""In-memory tracking for long-running work (image imports, deployments).

Downloading an image takes minutes and a deployment takes seconds, but neither
should block an HTTP request. Each runs on a worker thread and reports progress
here; the UI polls /api/jobs.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

MAX_LOG_LINES = 200
KEEP_FINISHED = 40


@dataclass
class Job:
    id: str
    kind: str
    title: str
    status: str = "queued"          # queued | running | success | error | cancelled
    percent: float = 0.0
    step: str = ""
    detail: str = ""
    result: Any = None
    created_at: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc))
    finished_at: dt.datetime | None = None
    log: list[str] = field(default_factory=list)
    _cancel: threading.Event = field(default_factory=threading.Event)

    # ------------------------------------------------------- worker-side API

    def set(self, percent: float | None = None, step: str = "") -> None:
        if percent is not None:
            self.percent = max(0.0, min(100.0, float(percent)))
        if step and step != self.step:
            self.step = step
            self.write(step)

    def write(self, line: str) -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.log.append("%s  %s" % (stamp, line))
        del self.log[:-MAX_LOG_LINES]
        log.info("[job %s] %s", self.id[:8], line)

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise JobCancelled()

    # ------------------------------------------------------ reader-side API

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "status": self.status,
            "percent": round(self.percent, 1),
            "step": self.step,
            "detail": self.detail,
            "result": self.result,
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "elapsed": self.elapsed,
            "log": self.log[-40:],
        }

    @property
    def elapsed(self) -> float:
        end = self.finished_at or dt.datetime.now(dt.timezone.utc)
        return round((end - self.created_at).total_seconds(), 1)


class JobCancelled(Exception):
    """Raised inside a worker when the user asks it to stop."""


class JobRegistry:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.RLock()

    def submit(self, kind: str, title: str, fn: Callable[[Job], Any]) -> Job:
        job = Job(id=uuid.uuid4().hex, kind=kind, title=title)
        with self._lock:
            self._jobs[job.id] = job
            self._prune()

        def runner() -> None:
            job.status = "running"
            job.write("started")
            try:
                job.result = fn(job)
                job.status = "success"
                job.percent = 100.0
                job.write("finished")
            except JobCancelled:
                job.status = "cancelled"
                job.write("cancelled by the user")
            except Exception as exc:
                job.status = "error"
                job.detail = str(exc)
                job.write("failed: %s" % exc)
                log.debug("job %s failed\n%s", job.id, traceback.format_exc())
            finally:
                job.finished_at = dt.datetime.now(dt.timezone.utc)

        threading.Thread(target=runner, name="job-%s" % kind, daemon=True).start()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job and job.status in ("queued", "running"):
            job._cancel.set()  # noqa: SLF001 - same package
            return True
        return False

    def list(self, kind: str = "") -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        if kind:
            jobs = [j for j in jobs if j.kind == kind]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)

    def active(self, kind: str = "") -> list[Job]:
        return [j for j in self.list(kind) if j.status in ("queued", "running")]

    def _prune(self) -> None:
        """Drop the oldest finished jobs so the registry cannot grow forever."""
        finished = [
            j for j in self._jobs.values()
            if j.status in ("success", "error", "cancelled")
        ]
        finished.sort(key=lambda j: j.finished_at or j.created_at)
        for job in finished[:-KEEP_FINISHED] if len(finished) > KEEP_FINISHED else []:
            self._jobs.pop(job.id, None)


registry = JobRegistry()
