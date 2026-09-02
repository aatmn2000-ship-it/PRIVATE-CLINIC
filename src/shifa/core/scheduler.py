"""Background scheduler.

Runs the housekeeping jobs that must happen whether or not anyone is looking at
the screen: periodic backups, stock expiry sweeps, stale-session cleanup,
autosave journal pruning and log rotation checks.

Jobs run on a single daemon thread with a fixed tick, each guarded so one
failing job can never stop the others or the application.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from shifa.core.logging_setup import get_logger

__all__ = ["Job", "JobResult", "Scheduler"]

_LOG = get_logger("scheduler")


@dataclass(slots=True)
class JobResult:
    name: str
    ok: bool
    at: float
    duration_ms: float
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Job:
    name: str
    interval_sec: int
    fn: Callable[[], Any]
    run_on_start: bool = False
    enabled: bool = True
    last_run: float = 0.0
    added_at: float = field(default_factory=time.monotonic)
    runs: int = 0
    failures: int = 0
    last_message: str = ""
    last_ok: bool = True

    def due(self, now_mono: float) -> bool:
        if not self.enabled:
            return False
        if self.last_run == 0.0:
            # Never run. run_on_start means "on the very first tick"; otherwise
            # the first run is due one interval after registration.
            #
            # Returning run_on_start alone makes the job permanently
            # unreachable: last_run is only assigned in _run(), which only
            # executes for jobs already considered due, so the flag never
            # clears and due() keeps returning False forever.
            return self.run_on_start or (now_mono - self.added_at) >= self.interval_sec
        return (now_mono - self.last_run) >= self.interval_sec


class Scheduler:
    """Tiny, dependency-free periodic job runner."""

    def __init__(self, *, tick_sec: int = 5, name: str = "shifa-scheduler") -> None:
        self.tick_sec = max(1, tick_sec)
        self._jobs: dict[str, Job] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._results: list[JobResult] = []
        self._lock = threading.RLock()
        self._name = name
        self._paused = False

    # ------------------------------------------------------------------
    def add(self, name: str, fn: Callable[[], Any], *, interval_sec: int,
            run_on_start: bool = False, enabled: bool = True) -> Job:
        job = Job(name=name, interval_sec=max(1, interval_sec), fn=fn,
                  run_on_start=run_on_start, enabled=enabled)
        with self._lock:
            self._jobs[name] = job
        return job

    def remove(self, name: str) -> bool:
        with self._lock:
            return self._jobs.pop(name, None) is not None

    def enable(self, name: str, enabled: bool = True) -> None:
        with self._lock:
            job = self._jobs.get(name)
            if job:
                job.enabled = enabled

    def pause(self, paused: bool = True) -> None:
        self._paused = paused

    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self._name, daemon=True)
        self._thread.start()
        _LOG.info("scheduler started (%d job(s), %ds tick)", len(self._jobs), self.tick_sec)

    def stop(self, *, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        _LOG.info("scheduler stopped")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self._paused:
                try:
                    self.run_due()
                except Exception:
                    _LOG.exception("scheduler tick failed")
            self._stop.wait(self.tick_sec)

    def run_due(self) -> list[JobResult]:
        """Run every job whose interval has elapsed. Also usable from a test."""
        now_mono = time.monotonic()
        with self._lock:
            due = [job for job in self._jobs.values() if job.due(now_mono)]
        return [self._run(job) for job in due]

    def run_now(self, name: str) -> JobResult:
        with self._lock:
            job = self._jobs.get(name)
        if job is None:
            return JobResult(name=name, ok=False, at=time.time(), duration_ms=0.0,
                             message="unknown job")
        return self._run(job)

    def _run(self, job: Job) -> JobResult:
        started = time.perf_counter()
        try:
            detail = job.fn()
            elapsed = (time.perf_counter() - started) * 1000
            job.last_ok = True
            job.last_message = "ok"
            job.runs += 1
            result = JobResult(name=job.name, ok=True, at=time.time(),
                               duration_ms=round(elapsed, 1),
                               detail=detail if isinstance(detail, dict) else {})
            _LOG.debug("job %s completed in %.0f ms", job.name, elapsed)
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000
            job.last_ok = False
            job.failures += 1
            job.last_message = f"{type(exc).__name__}: {exc}"
            result = JobResult(name=job.name, ok=False, at=time.time(),
                               duration_ms=round(elapsed, 1), message=job.last_message)
            _LOG.error("job %s failed after %.0f ms: %s", job.name, elapsed, exc,
                       exc_info=exc)
        finally:
            job.last_run = time.monotonic()
        with self._lock:
            self._results.append(result)
            del self._results[:-500]
        return result

    # ------------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "tick_sec": self.tick_sec,
                "paused": self._paused,
                "jobs": {
                    job.name: {"interval_sec": job.interval_sec, "enabled": job.enabled,
                               "runs": job.runs, "failures": job.failures,
                               "last_ok": job.last_ok, "last_message": job.last_message,
                               "last_run_age_sec": (round(time.monotonic() - job.last_run, 1)
                                                    if job.last_run else None)}
                    for job in self._jobs.values()
                },
                "recent_results": [
                    {"name": r.name, "ok": r.ok, "duration_ms": r.duration_ms,
                     "message": r.message} for r in self._results[-10:]
                ],
            }
