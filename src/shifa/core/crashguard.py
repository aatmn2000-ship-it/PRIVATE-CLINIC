"""Crash guard, safe mode and orderly shutdown.

Installs handlers for every way a Python process can die:

* uncaught exception in the main thread (``sys.excepthook``)
* uncaught exception in any worker thread (``threading.excepthook``)
* Qt C++ layer messages (``qInstallMessageHandler``)
* native segfault (``faulthandler`` writing to a file)

A crash report is written to ``crash_reports/`` containing the traceback, a
*redacted* environment snapshot and the last log lines - never patient data.

Repeated crashes trigger **safe mode**: the next start skips optional modules
and the LAN server so the operator can reach the backup screen and recover.
"""

from __future__ import annotations

import atexit
import faulthandler
import json
import os
import platform
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shifa.core.logging_setup import get_logger, sanitize
from shifa.core.timeutil import now, to_iso
from shifa.version import __version__

__all__ = [
    "CrashGuard",
    "clear_crash_marker",
    "install_crash_guard",
    "is_safe_mode_recommended",
    "shutdown_guard",
]

_LOG = get_logger("crash")
_CRASH_WINDOW_SEC = 300
_MAX_REPORTS = 50


@dataclass(slots=True)
class CrashReport:
    path: Path
    reason: str
    at: str
    count: int

    def as_dict(self) -> dict[str, Any]:
        return {"path": str(self.path), "reason": self.reason,
                "at": self.at, "count": self.count}


class CrashGuard:
    """Global fault handling with crash counting and safe-mode detection."""

    def __init__(
        self,
        report_dir: Path,
        *,
        marker_file: Path | None = None,
        env_snapshot: Callable[[], dict[str, Any]] | None = None,
        log_dir: Path | None = None,
        on_crash: Callable[[dict[str, Any]], None] | None = None,
        enable_faulthandler: bool = True,
        safe_mode: bool = False,
    ) -> None:
        self.report_dir = Path(report_dir)
        self.marker_file = Path(marker_file) if marker_file else self.report_dir / ".crash_state"
        self.env_snapshot = env_snapshot
        self.log_dir = Path(log_dir) if log_dir else None
        self.on_crash = on_crash
        self.safe_mode = safe_mode
        self._installed = False
        self._previous_excepthook = sys.excepthook
        self._lock = threading.RLock()
        self._fault_file = None
        self._crashes = 0
        try:
            self.report_dir.mkdir(parents=True, exist_ok=True)
        except OSError:  # pragma: no cover
            pass
        if enable_faulthandler:
            self._enable_faulthandler()

    # ------------------------------------------------------------------
    def install(self) -> CrashGuard:
        if self._installed:
            return self
        sys.excepthook = self._handle_exception
        threading.excepthook = self._handle_thread_exception
        self._install_qt_handler()
        atexit.register(self._on_exit)
        self._installed = True
        _LOG.info("crash guard installed (reports in %s, safe_mode=%s)",
                  self.report_dir, self.safe_mode)
        return self

    def _enable_faulthandler(self) -> None:
        try:
            self._fault_file = open(self.report_dir / "faulthandler.log", "a",  # noqa: SIM115
                                    encoding="utf-8")
            faulthandler.enable(file=self._fault_file, all_threads=True)
        except OSError as exc:  # pragma: no cover
            _LOG.debug("faulthandler unavailable: %s", exc)

    def _install_qt_handler(self) -> None:
        try:
            from PySide6.QtCore import qInstallMessageHandler
        except ImportError:  # pragma: no cover - Qt optional in headless tests
            return

        def handler(mode, context, message: str) -> None:
            level = {"0": "debug", "1": "info", "2": "warning"}.get(str(int(mode)), "error")
            text = sanitize(message)
            getattr(_LOG, "warning" if level in ("warning", "error") else "debug")(
                "qt[%s] %s (%s:%s)", level, text,
                context.file or "?", context.line or 0)

        self._qt_handler = handler  # keep a reference alive
        qInstallMessageHandler(handler)

    # ------------------------------------------------------------------
    def _handle_exception(self, exc_type, exc_value, exc_tb) -> None:
        try:
            self.record("uncaught exception", exc_type, exc_value, exc_tb)
        finally:
            if self._previous_excepthook not in (None, sys.__excepthook__):
                self._previous_excepthook(exc_type, exc_value, exc_tb)
            else:
                sys.__excepthook__(exc_type, exc_value, exc_tb)

    def _handle_thread_exception(self, args) -> None:
        try:
            self.record(f"thread {getattr(args, 'thread', None)}",
                        args.exc_type, args.exc_value, args.exc_traceback)
        except Exception:
            pass

    def record(self, reason: str, exc_type=None, exc_value=None, exc_tb=None) -> CrashReport:
        """Write a crash report and update the crash counter."""
        with self._lock:
            self._crashes += 1
            count = self._crashes
            stamp = now()
            trace = ("".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                     if exc_type else reason)
            environment: dict[str, Any] = {}
            if self.env_snapshot:
                try:
                    # Always scrub, even if the caller already redacted: a crash
                    # report is a plain file on disk that leaves the machine in
                    # a support bundle, so it must never carry a secret.
                    environment = sanitize(self.env_snapshot())
                except Exception:
                    environment = {"error": "environment probe failed"}
            report = {
                "schema": 1,
                "app_version": __version__,
                "at": to_iso(stamp),
                "reason": reason,
                "exception": {
                    "type": getattr(exc_type, "__name__", None),
                    "message": sanitize(str(exc_value)) if exc_value else None,
                    "traceback": sanitize(trace),
                },
                "python": sys.version,
                "platform": platform.platform(),
                "machine": platform.machine(),
                "pid": os.getpid(),
                "thread": threading.current_thread().name,
                "argv": [sanitize(a) for a in sys.argv],
                "environment": environment,
                "recent_log": self._tail_log(),
            }
            base = f"crash-{stamp.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
            # A second failure inside the same second must not overwrite the
            # first report - the earlier one is often the more useful. The
            # sequence is zero-padded so the names still sort chronologically.
            sequence = 0
            path = self.report_dir / f"{base}-{sequence:03d}.json"
            while path.exists():
                sequence += 1
                path = self.report_dir / f"{base}-{sequence:03d}.json"
            try:
                path.write_text(json.dumps(report, indent=2, ensure_ascii=False,
                                           default=str), encoding="utf-8")
            except OSError as exc:  # pragma: no cover
                _LOG.error("could not write the crash report: %s", exc)
            self._prune()
            self._update_marker(stamp)
            _LOG.critical("crash report written: %s", path)
            if self.on_crash:
                try:
                    self.on_crash(report)
                except Exception:
                    pass
            return CrashReport(path=path, reason=reason, at=report["at"], count=count)

    def _tail_log(self, lines: int = 60) -> list[str]:
        if self.log_dir is None:
            return []
        candidate = self.log_dir / "shifa.log"
        try:
            with candidate.open("r", encoding="utf-8", errors="replace") as handle:
                return [sanitize(line.rstrip()) for line in handle.readlines()[-lines:]]
        except OSError:
            return []

    # ------------------------------------------------------------------
    def _update_marker(self, stamp) -> None:
        try:
            state = {"crashes": self._crashes, "last_at": to_iso(stamp),
                     "epoch": stamp.timestamp()}
            self.marker_file.write_text(json.dumps(state), encoding="utf-8")
        except OSError:  # pragma: no cover
            pass

    def _prune(self) -> None:
        try:
            reports = sorted(self.report_dir.glob("crash-*.json"))
        except OSError:  # pragma: no cover
            return
        for stale in reports[:-_MAX_REPORTS]:
            try:
                stale.unlink()
            except OSError:  # pragma: no cover
                pass

    def crash_state(self) -> dict[str, Any]:
        try:
            state = json.loads(self.marker_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"crashes": 0, "last_at": None, "epoch": 0.0}
        return state if isinstance(state, dict) else {"crashes": 0, "last_at": None,
                                                     "epoch": 0.0}

    def recent_reports(self, *, limit: int = 10) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            # Names embed a zero-padded timestamp and sequence, so a plain
            # reverse name sort is exact even for same-second reports where
            # the modification times tie.
            paths = sorted(self.report_dir.glob("crash-*.json"), reverse=True)[:limit]
        except OSError:  # pragma: no cover
            return out
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                out.append({"path": str(path), "at": data.get("at"),
                            "reason": data.get("reason"),
                            "exception": (data.get("exception") or {}).get("type"),
                            "message": (data.get("exception") or {}).get("message")})
            except (OSError, json.JSONDecodeError):  # pragma: no cover
                continue
        return out

    def _on_exit(self) -> None:
        try:
            if self._fault_file is not None:
                faulthandler.disable()
                self._fault_file.close()
        except Exception:
            pass

    def uninstall(self) -> None:  # pragma: no cover - symmetry
        if self._installed:
            sys.excepthook = self._previous_excepthook
            self._installed = False


def is_safe_mode_recommended(guard: CrashGuard, *, window_sec: int = _CRASH_WINDOW_SEC,
                             threshold: int = 3) -> bool:
    """True when the app crashed repeatedly within the recent window."""
    state = guard.crash_state()
    crashes = int(state.get("crashes") or 0)
    epoch = float(state.get("epoch") or 0.0)
    if crashes < threshold or not epoch:
        return False
    return (now().timestamp() - epoch) < window_sec


def clear_crash_marker(guard: CrashGuard) -> None:
    """Called after a clean start-up so the counter does not accumulate forever."""
    try:
        guard.marker_file.unlink(missing_ok=True)
    except OSError:  # pragma: no cover
        pass


_guard: CrashGuard | None = None


def install_crash_guard(guard: CrashGuard) -> CrashGuard:
    global _guard
    _guard = guard.install()
    return _guard


def shutdown_guard() -> None:
    global _guard
    if _guard is not None:
        _guard.uninstall()
        _guard = None
