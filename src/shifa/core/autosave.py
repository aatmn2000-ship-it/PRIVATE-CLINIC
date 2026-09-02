"""Continuous autosave and crash recovery.

Every open, unsaved record is written to a journal every few seconds so a power
cut, a crash or someone unplugging the machine never costs more than a handful
of keystrokes.

Two layers:

1. **Journal** - ``autosave/<entity>-<id>.json`` written atomically (temp file +
   ``os.replace``), newest-generation kept, older ones pruned.
2. **Database mirror** - the same payload is stored in ``autosave_journal`` so
   recovery is possible even if the autosave directory is on a different volume
   or is deleted.

On start-up, :meth:`AutoSaveManager.pending_recovery` lists anything left behind
by an unclean shutdown and the UI offers to restore it.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shifa.core.exceptions import AutosaveError
from shifa.core.logging_setup import get_logger
from shifa.core.timeutil import from_iso, now, to_iso

__all__ = ["AutoSaveManager", "AutosaveRecord", "AutosaveStats"]

_LOG = get_logger("autosave")


@dataclass(slots=True)
class AutosaveRecord:
    entity: str
    entity_id: str
    payload: dict[str, Any]
    saved_at: str
    source: str = "file"
    session_id: str = ""

    @property
    def age_seconds(self) -> float:
        stamp = from_iso(self.saved_at)
        return (now() - stamp).total_seconds() if stamp else 0.0

    def key(self) -> str:
        return f"{self.entity}-{self.entity_id or 'new'}"


@dataclass(slots=True)
class AutosaveStats:
    flushes: int = 0
    failures: int = 0
    recovered: int = 0
    discarded: int = 0
    last_flush_at: str = ""
    dirty: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"flushes": self.flushes, "failures": self.failures,
                "recovered": self.recovered, "discarded": self.discarded,
                "last_flush_at": self.last_flush_at, "pending": len(self.dirty)}


class AutoSaveManager:
    """Periodically flushes dirty records to durable storage."""

    def __init__(
        self,
        directory: Path,
        *,
        interval_sec: int = 5,
        keep_generations: int = 20,
        db=None,
        session_id: str = "",
        on_flush: Callable[[AutosaveRecord], None] | None = None,
        enabled: bool = True,
    ) -> None:
        self.directory = Path(directory)
        self.interval_sec = max(1, int(interval_sec))
        self.keep_generations = max(1, int(keep_generations))
        self.db = db
        self.session_id = session_id
        self.on_flush = on_flush
        self.enabled = enabled
        self._dirty: dict[str, tuple[str, str, dict[str, Any]]] = {}
        self._lock = threading.RLock()
        self._stats = AutosaveStats()
        self._timer: threading.Timer | None = None
        self._stopped = threading.Event()
        self._last_error: str = ""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - unwritable data dir
            _LOG.warning("autosave directory unavailable: %s", exc)
            self.enabled = False

    # ------------------------------------------------------------------
    # marking changes
    # ------------------------------------------------------------------
    def mark_dirty(self, entity: str, entity_id: Any, payload: dict[str, Any]) -> None:
        """Register an in-flight edit. Cheap; no I/O happens here."""
        if not self.enabled:
            return
        key = f"{entity}-{entity_id or 'new'}"
        with self._lock:
            self._dirty[key] = (entity, str(entity_id or ""), dict(payload))
            self._stats.dirty[key] = time.monotonic()

    def clear(self, entity: str, entity_id: Any) -> None:
        """Called after a successful save - removes the journal entry."""
        key = f"{entity}-{entity_id or 'new'}"
        with self._lock:
            self._dirty.pop(key, None)
            self._stats.dirty.pop(key, None)
        self._remove_file(entity, str(entity_id or ""))
        if self.db is not None:
            try:
                self.db.execute(
                    "DELETE FROM autosave_journal WHERE entity = ? AND entity_id = ? "
                    "AND recovered = 0", (entity, str(entity_id or "")))
            except Exception as exc:
                _LOG.debug("could not clear journal row: %s", exc)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._dirty)

    # ------------------------------------------------------------------
    # flushing
    # ------------------------------------------------------------------
    def flush(self) -> int:
        """Write every dirty record now. Returns how many were written."""
        with self._lock:
            snapshot = list(self._dirty.items())
        written = 0
        for key, (entity, entity_id, payload) in snapshot:
            record = AutosaveRecord(entity=entity, entity_id=entity_id, payload=payload,
                                    saved_at=to_iso(now()), session_id=self.session_id)
            try:
                self._write(record)
                written += 1
            except Exception as exc:
                with self._lock:
                    self._stats.failures += 1
                    self._last_error = f"{key}: {exc}"
                _LOG.warning("autosave failed for %s: %s", key, exc)
        if written:
            with self._lock:
                self._stats.flushes += 1
                self._stats.last_flush_at = to_iso(now())
            if self.on_flush:
                try:
                    self.on_flush(AutosaveRecord(entity="", entity_id="", payload={},
                                                 saved_at=to_iso(now())))
                except Exception:
                    _LOG.debug("on_flush callback failed", exc_info=True)
        return written

    def _write(self, record: AutosaveRecord) -> None:
        target = self._path(record.entity, record.entity_id)
        payload = {
            "entity": record.entity,
            "entity_id": record.entity_id,
            "saved_at": record.saved_at,
            "session_id": record.session_id,
            "hostname": os.environ.get("COMPUTERNAME") or "",
            "payload": record.payload,
        }
        text = json.dumps(payload, ensure_ascii=False, default=str, indent=None)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            os.fsync(os.open(tmp, os.O_RDONLY))
        except OSError:  # pragma: no cover - not all filesystems support fsync on read
            pass
        os.replace(tmp, target)
        self._prune(record.entity, record.entity_id)
        if self.db is not None:
            self._mirror(record, text)

    def _mirror(self, record: AutosaveRecord, text: str) -> None:
        try:
            self.db.execute(
                "INSERT INTO autosave_journal(entity, entity_id, session_id, payload, "
                "saved_at, hostname) VALUES (?,?,?,?,?,?)",
                (record.entity, record.entity_id, record.session_id, text,
                 record.saved_at, os.environ.get("COMPUTERNAME") or ""))
            self.db.execute(
                "DELETE FROM autosave_journal WHERE id NOT IN ("
                "  SELECT id FROM autosave_journal WHERE entity = ? AND entity_id = ? "
                "  ORDER BY id DESC LIMIT ?)",
                (record.entity, record.entity_id, self.keep_generations))
        except Exception as exc:
            _LOG.debug("journal mirror failed: %s", exc)

    def _path(self, entity: str, entity_id: str) -> Path:
        from shifa.core.validation import safe_filename

        return self.directory / safe_filename(f"{entity}-{entity_id or 'new'}.json",
                                              fallback="autosave")

    def _remove_file(self, entity: str, entity_id: str) -> None:
        target = self._path(entity, entity_id)
        try:
            target.unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass

    def _prune(self, entity: str, entity_id: str) -> None:
        """Keep only the newest ``keep_generations`` files for one record."""
        if self.keep_generations >= 20:
            return
        stem = f"{entity}-{entity_id or 'new'}"
        try:
            siblings = sorted(self.directory.glob(f"{stem}.*.json"),
                              key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:  # pragma: no cover
            return
        for stale in siblings[self.keep_generations:]:
            try:
                stale.unlink()
                with self._lock:
                    self._stats.discarded += 1
            except OSError:  # pragma: no cover
                pass

    # ------------------------------------------------------------------
    # recovery
    # ------------------------------------------------------------------
    def pending_recovery(self) -> list[AutosaveRecord]:
        """Records left behind by an unclean shutdown."""
        found: list[AutosaveRecord] = []
        try:
            paths = sorted(self.directory.glob("*.json"))
        except OSError:  # pragma: no cover
            return found
        for path in paths:
            record = self._read(path)
            if record:
                found.append(record)
        if self.db is not None:
            try:
                for row in self.db.query(
                        "SELECT * FROM autosave_journal WHERE recovered = 0 "
                        "ORDER BY saved_at DESC LIMIT 500"):
                    record = self._parse(row["payload"], source="database")
                    if record and not any(r.key() == record.key() for r in found):
                        found.append(record)
            except Exception:
                pass
        return found

    def _read(self, path: Path) -> AutosaveRecord | None:
        try:
            return self._parse(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            _LOG.warning("unreadable autosave file %s: %s", path.name, exc)
            return None

    @staticmethod
    def _parse(text: str, *, source: str = "file") -> AutosaveRecord | None:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict) or "entity" not in data:
            return None
        return AutosaveRecord(
            entity=str(data.get("entity") or "unknown"),
            entity_id=str(data.get("entity_id") or ""),
            payload=data.get("payload") or {},
            saved_at=str(data.get("saved_at") or ""),
            source=source,
            session_id=str(data.get("session_id") or ""),
        )

    def restore(self, record: AutosaveRecord) -> dict[str, Any]:
        """Hand a record back to the caller and mark it recovered."""
        with self._lock:
            self._stats.recovered += 1
        self._remove_file(record.entity, record.entity_id)
        if self.db is not None:
            try:
                self.db.execute(
                    "UPDATE autosave_journal SET recovered = 1 WHERE entity = ? "
                    "AND entity_id = ?", (record.entity, record.entity_id))
            except Exception:
                pass
        _LOG.info("restored autosave for %s %s", record.entity, record.entity_id,
                  extra={"context": {"audit": True, "action": "autosave.restored"}})
        return record.payload

    def discard(self, record: AutosaveRecord) -> None:
        with self._lock:
            self._stats.discarded += 1
        self._remove_file(record.entity, record.entity_id)
        if self.db is not None:
            try:
                self.db.execute(
                    "DELETE FROM autosave_journal WHERE entity = ? AND entity_id = ?",
                    (record.entity, record.entity_id))
            except Exception:
                pass

    def purge_recovered(self, older_than_days: int = 30) -> int:
        if self.db is None:
            return 0
        from datetime import timedelta

        cutoff = to_iso(now() - timedelta(days=max(1, older_than_days)))
        try:
            cursor = self.db.execute(
                "DELETE FROM autosave_journal WHERE recovered = 1 AND saved_at < ?",
                (cutoff,))
            return int(cursor.rowcount)
        except Exception:
            return 0

    # ------------------------------------------------------------------
    # scheduling
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Begin periodic flushing on a daemon thread (no Qt dependency)."""
        if not self.enabled or self._timer is not None:
            return
        self._stopped.clear()
        self._schedule()
        _LOG.info("autosave started (every %ds, %d generation(s) kept)",
                  self.interval_sec, self.keep_generations)

    def _schedule(self) -> None:
        if self._stopped.is_set():
            return
        self._timer = threading.Timer(self.interval_sec, self._tick)
        self._timer.daemon = True
        self._timer.start()

    def _tick(self) -> None:
        try:
            if self._dirty:
                self.flush()
        except Exception:
            _LOG.exception("autosave tick failed")
        finally:
            self._timer = None
            self._schedule()

    def stop(self, *, final_flush: bool = True) -> int:
        self._stopped.set()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        return self.flush() if final_flush else 0

    def stats(self) -> AutosaveStats:
        """A snapshot of the counters (``AutosaveStats`` is a slotted dataclass)."""
        with self._lock:
            live = self._stats
            return AutosaveStats(flushes=live.flushes, failures=live.failures,
                                 recovered=live.recovered, discarded=live.discarded,
                                 last_flush_at=live.last_flush_at,
                                 dirty=dict(live.dirty))

    @property
    def last_error(self) -> str:
        return self._last_error

    def describe(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "interval_sec": self.interval_sec,
                "keep_generations": self.keep_generations,
                "directory": str(self.directory), **self.stats().as_dict()}

    def raise_if_unhealthy(self) -> None:
        """Surface a persistent failure to the user rather than failing silently."""
        stats = self.stats()
        if stats.failures > 10 and stats.flushes == 0:
            raise AutosaveError(
                f"Autosave has failed {stats.failures} times",
                details={"last_error": self._last_error, "directory": str(self.directory)},
                user_message="Autosave is not working. Save your work manually and "
                             "check the data folder.")
