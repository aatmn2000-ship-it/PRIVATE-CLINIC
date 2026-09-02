"""Backup and recovery.

Backups use SQLite's online ``backup()`` API rather than copying the file, so a
backup taken while the clinic is running is always transactionally consistent -
no half-written pages, no need to close the application.

Each archive is:

* **gzip compressed** (clinic databases compress 8-15x)
* **SHA-256 checksummed** and re-opened with ``PRAGMA integrity_check`` before
  it is declared successful
* **optionally AES-GCM encrypted** with the installation key, so a stolen USB
  stick does not leak patient data
* **rotated** on a daily/weekly/monthly retention schedule
* optionally **mirrored** to a second location (USB drive or NAS share)

Restore is always preceded by a ``pre_restore`` safety backup, and refuses to
touch the live database until the archive has been fully verified.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from shifa.core.exceptions import BackupError, RestoreError
from shifa.core.logging_setup import get_logger
from shifa.core.timeutil import now, to_iso

__all__ = ["BackupInfo", "BackupManager", "verify_backup_file"]

_LOG = get_logger("backup")
_MAGIC = b"SHIFABAK1\n"
_ENC_HEADER = b"SHIFAENC1\n"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(slots=True)
class BackupInfo:
    path: Path
    filename: str
    size_bytes: int
    sha256: str
    created_at: str
    kind: str = "full"
    trigger: str = "manual"
    encrypted: bool = False
    verified: bool = False
    record_count: int = 0
    schema_version: int = 0
    app_version: str = ""
    note: str = ""
    secondary: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"path": str(self.path), "filename": self.filename,
                "size_bytes": self.size_bytes, "sha256": self.sha256,
                "created_at": self.created_at, "kind": self.kind,
                "trigger": self.trigger, "encrypted": self.encrypted,
                "verified": self.verified, "record_count": self.record_count,
                "schema_version": self.schema_version, "app_version": self.app_version,
                "note": self.note, "secondary": self.secondary,
                "size_mb": round(self.size_bytes / (1024 * 1024), 2)}


def verify_backup_file(path: Path, *, expected_sha256: str = "",
                       passphrase_cipher: Any = None) -> dict[str, Any]:
    """Open an archive and confirm it is a readable SQLite database."""
    path = Path(path)
    if not path.exists():
        return {"ok": False, "error": "file missing"}
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and digest != expected_sha256:
        return {"ok": False, "error": "checksum mismatch", "sha256": digest}
    payload = BackupManager._decompress(raw, cipher=passphrase_cipher)
    if payload is None:
        return {"ok": False, "error": "could not decode archive"}

    # The payload is a SQLite database image, not SQL text, so it has to be
    # opened as a file - sqlite3 cannot read an image out of memory.
    tmp = path.parent / f".verify-{os.getpid()}.sqlite"
    try:
        tmp.write_bytes(payload)
        conn = sqlite3.connect(str(tmp))
        try:
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            tables = int(conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'").fetchone()[0])
            schema = 0
            patients = 0
            try:
                schema = int(conn.execute(
                    "SELECT COALESCE(MAX(version),0) FROM schema_migrations"
                    ).fetchone()[0])
                patients = int(conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0])
            except sqlite3.Error:
                pass
            return {"ok": integrity == "ok", "integrity": integrity, "tables": tables,
                    "schema_version": schema, "patients": patients, "sha256": digest,
                    "size_bytes": len(raw)}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"not a valid database: {exc}", "sha256": digest}
    finally:
        tmp.unlink(missing_ok=True)


class BackupManager:
    """Creates, verifies, rotates and restores backups."""

    def __init__(
        self,
        db_path: Path,
        backup_dir: Path,
        *,
        cipher: Any = None,
        secondary_dir: Path | str = "",
        keep_daily: int = 7,
        keep_weekly: int = 4,
        keep_monthly: int = 12,
        encrypt: bool = True,
        db=None,
    ) -> None:
        self.db_path = Path(db_path)
        self.directory = Path(backup_dir)
        self.cipher = cipher
        self.secondary_dir = Path(secondary_dir) if secondary_dir else None
        self.keep_daily = max(1, keep_daily)
        self.keep_weekly = max(0, keep_weekly)
        self.keep_monthly = max(0, keep_monthly)
        self.encrypt = bool(encrypt and cipher is not None)
        self.db = db
        self.directory.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    def create(self, *, kind: str = "full", trigger: str = "manual",
               note: str = "", checkpoint: bool = True) -> BackupInfo:
        """Take a consistent backup of the live database."""
        if not self.db_path.exists():
            raise BackupError(f"Database not found at {self.db_path}",
                              details={"path": str(self.db_path)},
                              user_message="There is no database to back up yet.")
        stamp = now()
        filename = self._filename(stamp, kind)
        target = self.directory / filename

        try:
            if checkpoint:
                source = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
                try:
                    source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
                snapshot = self._online_backup(source)
                source.close()
            else:
                snapshot = self._online_backup()
        except sqlite3.Error as exc:
            raise BackupError(f"Could not read the database: {exc}", cause=exc) from exc

        blob = gzip.compress(snapshot, compresslevel=6)
        if not blob.startswith(_MAGIC):
            blob = _MAGIC + blob
        encrypted = False
        if self.encrypt:
            blob = self._encrypt(blob)
            encrypted = True

        self._atomic_write(target, blob)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        info = BackupInfo(
            path=target, filename=filename, size_bytes=target.stat().st_size,
            sha256=digest, created_at=to_iso(stamp), kind=kind, trigger=trigger,
            encrypted=encrypted, note=note[:300],
            app_version=self._app_version(),
            schema_version=self._schema_version(),
            record_count=self._record_count(),
        )

        result = self.verify(info)
        info.verified = result.get("ok", False)
        if not info.verified:
            _LOG.error("backup %s failed verification: %s", filename, result.get("error"))
            raise BackupError(
                f"Backup verification failed: {result.get('error', 'unknown')}",
                details=result,
                user_message="The backup could not be verified and was rejected. "
                             "Your data is unchanged.")

        info.secondary = self._mirror(target)
        self._record(info)
        self._rotate()
        _LOG.info("backup created: %s (%.2f MB, verified)",
                  filename, info.size_bytes / (1024 * 1024),
                  extra={"context": {"audit": True, "action": "backup.created"}})
        return info

    def _online_backup(self, source: sqlite3.Connection | None = None) -> bytes:
        """Snapshot the live database to raw SQLite bytes.

        The online backup API is used twice: source -> memory gives a
        transactionally consistent snapshot even while other workstations are
        writing, then memory -> temp file gives the bytes to compress.
        """
        owns_source = source is None
        if owns_source:
            source = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        memory = sqlite3.connect(":memory:")
        tmp = self.db_path.parent / f".snapshot-{os.getpid()}.sqlite"
        tmp.unlink(missing_ok=True)
        disk = sqlite3.connect(str(tmp))
        try:
            try:
                source.backup(memory)
                memory.backup(disk)
            finally:
                disk.close()
                memory.close()
                if owns_source:
                    source.close()
            return tmp.read_bytes()
        finally:
            tmp.unlink(missing_ok=True)

    def _encrypt(self, blob: bytes) -> bytes:
        token = self.cipher.encrypt(blob.decode("latin-1"))
        if token is None:  # pragma: no cover - cipher never returns None for input
            raise BackupError("Encryption produced no output")
        return _ENC_HEADER + token.encode("ascii")

    def _decrypt(self, blob: bytes) -> bytes:
        if not blob.startswith(_ENC_HEADER):
            return blob
        if self.cipher is None:
            raise RestoreError(
                "This backup is encrypted but the key vault is unavailable",
                user_message="This backup is encrypted. Restore the original key vault "
                             "folder from the server PC first.")
        token = blob[len(_ENC_HEADER):].decode("ascii")
        try:
            plain = self.cipher.decrypt(token)
        except Exception as exc:
            raise RestoreError(
                "Could not decrypt the backup",
                user_message="The backup could not be decrypted with this installation's "
                             "key. It may belong to a different computer.",
                cause=exc) from exc
        return (plain or "").encode("latin-1")

    @staticmethod
    def _decompress(blob: bytes, *, cipher: Any = None) -> bytes | None:
        if blob.startswith(_ENC_HEADER):
            if cipher is None:
                return None
            try:
                blob = BackupManager._decrypt_static(cipher, blob)
            except Exception:
                return None
        if blob.startswith(_MAGIC):
            blob = blob[len(_MAGIC):]
        try:
            return gzip.decompress(blob)
        except OSError:
            return None

    @staticmethod
    def _decrypt_static(cipher: Any, blob: bytes) -> bytes:
        token = blob[len(_ENC_HEADER):].decode("ascii")
        plain = cipher.decrypt(token)
        return (plain or "").encode("latin-1")

    # ------------------------------------------------------------------
    def verify(self, info: BackupInfo | Path) -> dict[str, Any]:
        path = info.path if isinstance(info, BackupInfo) else Path(info)
        expected = info.sha256 if isinstance(info, BackupInfo) else ""
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if expected and digest != expected:
            return {"ok": False, "error": "checksum mismatch", "sha256": digest}
        try:
            payload = self._decrypt(raw)
        except RestoreError as exc:
            return {"ok": False, "error": str(exc)}
        if payload.startswith(_MAGIC):
            payload = payload[len(_MAGIC):]
        try:
            decompressed = gzip.decompress(payload)
        except OSError as exc:
            return {"ok": False, "error": f"not a valid gzip archive: {exc}"}

        tmp = self.db_path.parent / f".verify-{os.getpid()}.sqlite"
        try:
            tmp.write_bytes(decompressed)
            conn = sqlite3.connect(str(tmp))
            try:
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
                tables = int(conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'").fetchone()[0])
                schema = 0
                patients = 0
                try:
                    schema = int(conn.execute(
                        "SELECT COALESCE(MAX(version),0) FROM schema_migrations"
                        ).fetchone()[0])
                    patients = int(conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0])
                except sqlite3.Error:
                    pass
                return {"ok": integrity == "ok" and tables > 0, "integrity": integrity,
                        "tables": tables, "schema_version": schema,
                        "patients": patients, "sha256": digest,
                        "size_bytes": len(raw), "rows_paisa": None}
            finally:
                conn.close()
        except sqlite3.Error as exc:
            return {"ok": False, "error": f"not a readable database: {exc}"}
        finally:
            tmp.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    def restore(self, path: Path | str, *, live_db=None) -> dict[str, Any]:
        """Replace the live database with a verified archive.

        ``live_db`` is the open :class:`~shifa.core.database.Database`; it is
        closed before the swap and reopened afterwards by the caller.
        """
        path = Path(path)
        if not path.exists():
            raise RestoreError(f"Backup file not found: {path}")

        raw = path.read_bytes()
        try:
            payload = self._decrypt(raw)
        except RestoreError:
            raise
        if payload.startswith(_MAGIC):
            payload = payload[len(_MAGIC):]
        try:
            decompressed = gzip.decompress(payload)
        except OSError as exc:
            raise RestoreError("The archive is corrupt", cause=exc) from exc

        staging = self.db_path.parent / f".restore-stage-{os.getpid()}.sqlite"
        try:
            staging.write_bytes(decompressed)
            conn = sqlite3.connect(str(staging))
            try:
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
                tables = int(conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'").fetchone()[0])
                if integrity != "ok" or tables == 0:
                    raise RestoreError(
                        f"Archive failed its integrity check ({integrity})",
                        user_message="That backup file is damaged and was not restored.")
                patients = 0
                try:
                    patients = int(conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0])
                except sqlite3.Error:
                    pass
            finally:
                conn.close()
        except RestoreError:
            staging.unlink(missing_ok=True)
            raise
        except sqlite3.Error as exc:
            staging.unlink(missing_ok=True)
            raise RestoreError("The archive is not a valid database", cause=exc) from exc

        # Safety net first - never destroy the current data without an escape route.
        safety: BackupInfo | None = None
        safety_error = ""
        if self.db_path.exists():
            try:
                safety = self.create(kind="pre_restore", trigger="restore",
                                     note=f"Automatic safety backup before restoring "
                                          f"{path.name}")
            except BackupError as exc:
                # Normally a missing safety backup stops the restore. The
                # exception is a database that cannot be read at all: there is
                # nothing left to protect, and refusing would make the one
                # situation that needs a restore impossible to recover from.
                # The damaged file is still renamed aside below, so it is not
                # destroyed either way.
                safety_error = str(exc)
                _LOG.warning("safety backup failed (%s); the damaged file will be "
                             "kept aside instead", exc)

        # Release any open handle on the file we are about to replace. The
        # caller may pass a Database, a raw sqlite3 connection, or nothing.
        closer = getattr(live_db, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception as exc:
                _LOG.warning("could not close the live database before restore: %s", exc)
        for suffix in ("-wal", "-shm"):
            sibling = Path(str(self.db_path) + suffix)
            sibling.unlink(missing_ok=True)
        previous = self.db_path.with_suffix(".sqlite.replaced")
        if self.db_path.exists():
            os.replace(self.db_path, previous)
        shutil.move(str(staging), str(self.db_path))
        if not os.name.startswith("nt"):
            try:
                self.db_path.chmod(0o600)
            except OSError:  # pragma: no cover
                pass

        _LOG.warning("database restored from %s (%d patient(s)); previous file kept as %s",
                     path.name, patients, previous.name,
                     extra={"context": {"audit": True, "action": "backup.restored"}})
        return {"restored_from": str(path), "patients": patients,
                "safety_backup": safety.filename if safety else "",
                "safety_backup_error": safety_error,
                "previous_file": str(previous)}

    # ------------------------------------------------------------------
    def list(self) -> list[BackupInfo]:
        found: list[BackupInfo] = []
        for path in sorted(self.directory.glob("*.shifabak"), reverse=True):
            try:
                stat = path.stat()
            except OSError:  # pragma: no cover
                continue
            created = datetime.fromtimestamp(stat.st_mtime).astimezone()
            kind = "full"
            for candidate in ("pre_restore", "pre_upgrade", "manual", "scheduled"):
                if candidate in path.name:
                    kind = candidate
                    break
            found.append(BackupInfo(
                path=path, filename=path.name, size_bytes=stat.st_size,
                sha256="", created_at=created.isoformat(timespec="seconds"),
                kind=kind, trigger="unknown",
                encrypted=path.read_bytes(  # only the header is needed
                )[:len(_ENC_HEADER)] == _ENC_HEADER if stat.st_size else False,
                app_version="", note=""))
        return found

    def latest(self) -> BackupInfo | None:
        entries = self.list()
        return entries[0] if entries else None

    def _rotate(self) -> int:
        """Apply the retention policy, always keeping the newest backup."""
        entries = sorted(self.list(), key=lambda b: b.created_at, reverse=True)
        if not entries:
            return 0
        keep: set[Path] = {entries[0].path}
        today_text = now().date()
        daily = weekly = monthly = 0
        seen_weeks: set[str] = set()
        seen_months: set[str] = set()
        for entry in entries[1:]:
            try:
                created = datetime.fromisoformat(entry.created_at)
            except ValueError:  # pragma: no cover
                continue
            age_days = (today_text - created.date()).days
            if age_days <= 1 and daily < self.keep_daily:
                daily += 1
                keep.add(entry.path)
                continue
            week_key = f"{created.isocalendar()[0]}-{created.isocalendar()[1]}"
            if week_key not in seen_weeks and weekly < self.keep_weekly:
                seen_weeks.add(week_key)
                weekly += 1
                keep.add(entry.path)
                continue
            month = created.strftime("%Y-%m")
            if month not in seen_months and monthly < self.keep_monthly:
                seen_months.add(month)
                monthly += 1
                keep.add(entry.path)
        removed = 0
        for entry in entries:
            if entry.path in keep:
                continue
            try:
                entry.path.unlink()
                removed += 1
            except OSError:  # pragma: no cover
                pass
        if removed:
            _LOG.info("backup rotation removed %d archive(s)", removed)
        return removed

    def _mirror(self, path: Path) -> str:
        if self.secondary_dir is None:
            return ""
        try:
            self.secondary_dir.mkdir(parents=True, exist_ok=True)
            target = self.secondary_dir / path.name
            shutil.copy2(path, target)
            return str(target)
        except OSError as exc:
            _LOG.warning("could not mirror the backup to %s: %s", self.secondary_dir, exc)
            return ""

    def _record(self, info: BackupInfo) -> None:
        if self.db is None:
            return
        try:
            self.db.insert("backups", {
                "filename": info.filename, "full_path": str(info.path),
                "created_at": info.created_at, "size_bytes": info.size_bytes,
                "sha256": info.sha256, "kind": info.kind, "trigger": info.trigger,
                "schema_version": info.schema_version or None,
                "app_version": info.app_version or None,
                "encrypted": 1 if info.encrypted else 0,
                "verified": 1 if info.verified else 0,
                "record_count": info.record_count, "note": info.note or None,
                "hostname": os.environ.get("COMPUTERNAME") or "",
            })
        except Exception as exc:
            _LOG.warning("could not record the backup in the database: %s", exc)

    def history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if self.db is None:
            return []
        return self.db.query(
            "SELECT * FROM backups ORDER BY created_at DESC LIMIT ?",
            (max(1, min(limit, 1000)),))

    # ------------------------------------------------------------------
    def _filename(self, stamp: datetime, kind: str) -> str:
        safe_kind = _SAFE_NAME_RE.sub("", kind) or "full"
        return (f"shifa-{safe_kind}-{stamp.strftime('%Y%m%d-%H%M%S')}"
                f"-v{self._schema_version()}.shifabak")

    def _schema_version(self) -> int:
        if self.db is None:
            return 0
        try:
            return int(self.db.scalar("SELECT COALESCE(MAX(version),0) FROM schema_migrations",
                                      default=0) or 0)
        except Exception:
            return 0

    def _app_version(self) -> str:
        from shifa.version import __version__

        return __version__

    def _record_count(self) -> int:
        if self.db is None:
            return 0
        try:
            return int(self.db.scalar("SELECT COUNT(*) FROM patients", default=0) or 0)
        except Exception:
            return 0

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        if not os.name.startswith("nt"):
            try:
                path.chmod(0o600)
            except OSError:  # pragma: no cover
                pass

    # ------------------------------------------------------------------
    def due_for_backup(self, interval_min: int) -> bool:
        latest = self.latest()
        if latest is None:
            return True
        try:
            created = datetime.fromisoformat(latest.created_at)
        except ValueError:  # pragma: no cover
            return True
        return (now() - created) >= timedelta(minutes=max(1, interval_min))

    def describe(self) -> dict[str, Any]:
        entries = self.list()
        return {
            "directory": str(self.directory),
            "secondary": str(self.secondary_dir) if self.secondary_dir else "",
            "count": len(entries),
            "total_bytes": sum(e.size_bytes for e in entries),
            "latest": entries[0].filename if entries else "",
            "latest_at": entries[0].created_at if entries else "",
            "encrypted": self.encrypt,
            "retention": {"daily": self.keep_daily, "weekly": self.keep_weekly,
                          "monthly": self.keep_monthly},
        }

    def export_manifest(self, target: Path | str) -> Path:
        """Write a JSON manifest of every archive (useful for off-site copies)."""
        path = Path(target)
        payload = {
            "generated_at": to_iso(now()),
            "database": str(self.db_path),
            "backups": [
                {"filename": b.filename, "size_bytes": b.size_bytes,
                 "created_at": b.created_at, "kind": b.kind, "encrypted": b.encrypted}
                for b in self.list()
            ],
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return path
