"""SQLite access layer.

One connection per thread (SQLite connections must not be shared across
threads), all opened with a hardened, performance-tuned pragma set:

===========================  ============================================
``journal_mode=WAL``         readers never block the single writer, which
                             is what makes several workstations usable
``synchronous=NORMAL``       durable across process crashes, fast
``foreign_keys=ON``          referential integrity enforced by the engine
``busy_timeout``             waits instead of failing on a lock
``cache_size``               sized from the machine's RAM
``temp_store=MEMORY``        no scratch files on disk
===========================  ============================================

Every write goes through :meth:`Database.transaction`, which supports nesting
via savepoints so a service can be composed without knowing whether the caller
already started a transaction.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from shifa.core.exceptions import ConcurrencyError, DatabaseError, IntegrityError, NotFoundError
from shifa.core.logging_setup import get_logger
from shifa.core.timeutil import now, to_iso

__all__ = ["Database", "build_dsn", "row_to_dict"]

_LOG = get_logger("db")

# SQLite is linked into CPython; these are the versions we actually rely on.
MIN_SQLITE_VERSION = (3, 31, 0)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return None if row is None else {key: row[key] for key in row.keys()}


def build_dsn(path: Path | str) -> str:
    return str(path)


class _ThreadConnections:
    """Registry of per-thread connections so they can all be closed cleanly."""

    def __init__(self) -> None:
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.RLock()

    def get(self) -> sqlite3.Connection | None:
        return getattr(self._local, "conn", None)

    def register(self, conn: sqlite3.Connection) -> None:
        self._local.conn = conn
        with self._lock:
            self._all.append(conn)

    def forget(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            if conn in self._all:
                self._all.remove(conn)

    def every(self) -> list[sqlite3.Connection]:
        with self._lock:
            return list(self._all)


class Database:
    """Thread-safe facade over a SQLite database file."""

    def __init__(
        self,
        path: Path | str,
        *,
        busy_timeout_ms: int = 5_000,
        cache_size_kb: int = 8_000,
        read_only: bool = False,
        memory: bool = False,
    ) -> None:
        self.path = Path(path) if not memory else Path(":memory:")
        self.memory = memory
        self.read_only = read_only
        self.busy_timeout_ms = busy_timeout_ms
        self.cache_size_kb = cache_size_kb
        self._conns = _ThreadConnections()
        self._write_lock = threading.RLock()
        self._depth: threading.local = threading.local()
        self._closed = False
        self._stats = {"queries": 0, "writes": 0, "transactions": 0,
                       "errors": 0, "slow_queries": 0, "slow_ms": 150}
        self._stats_lock = threading.Lock()
        self._opened_at = time.monotonic()

        if not memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # connections
    # ------------------------------------------------------------------
    @property
    def connection(self) -> sqlite3.Connection:
        conn = self._conns.get()
        if conn is None:
            conn = self._open()
        return conn

    def _open(self) -> sqlite3.Connection:
        version = sqlite3.sqlite_version_info
        if version < MIN_SQLITE_VERSION:  # pragma: no cover - very old platforms
            _LOG.warning("SQLite %s is older than the tested %s",
                         sqlite3.sqlite_version, ".".join(map(str, MIN_SQLITE_VERSION)))
        uri = f"file:{self.path}"
        if self.read_only:
            uri += "?mode=ro"
        try:
            conn = sqlite3.connect(
                ":memory:" if self.memory else uri,
                uri=not self.memory,
                timeout=self.busy_timeout_ms / 1000,
                isolation_level=None,          # we manage transactions explicitly
                check_same_thread=False,
                detect_types=0,
            )
        except sqlite3.Error as exc:
            raise DatabaseError(
                f"Could not open database at {self.path}",
                details={"path": str(self.path)},
                cause=exc,
            ) from exc

        conn.row_factory = sqlite3.Row
        self._apply_pragmas(conn)
        self._conns.register(conn)
        return conn

    def _apply_pragmas(self, conn: sqlite3.Connection) -> None:
        pragmas = [
            ("foreign_keys", "ON"),
            ("busy_timeout", str(self.busy_timeout_ms)),
            ("cache_size", str(-abs(int(self.cache_size_kb)))),
            ("temp_store", "MEMORY"),
            ("mmap_size", str(128 * 1024 * 1024)),
        ]
        if not self.memory:
            pragmas.insert(0, ("journal_mode", "WAL"))
            pragmas.append(("synchronous", "NORMAL"))
        if self.read_only:
            pragmas.append(("query_only", "ON"))
        for name, value in pragmas:
            try:
                conn.execute(f"PRAGMA {name}={value}")
            except sqlite3.Error as exc:  # pragma: no cover - platform dependent
                _LOG.debug("PRAGMA %s=%s failed: %s", name, value, exc)

    # ------------------------------------------------------------------
    # query helpers
    # ------------------------------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Cursor:
        """Run a single statement outside an explicit transaction."""
        started = time.perf_counter()
        try:
            cursor = self.connection.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            self._record_error(exc)
            raise IntegrityError(str(exc), cause=exc) from exc
        except sqlite3.OperationalError as exc:
            self._record_error(exc)
            raise self._operational(exc) from exc
        except sqlite3.Error as exc:
            self._record_error(exc)
            raise DatabaseError(str(exc), cause=exc) from exc
        self._record(sql, started, write=not sql.lstrip().upper().startswith(("SELECT", "WITH")))
        return cursor

    def execute_many(self, sql: str, seq: Iterable[Sequence[Any]]) -> int:
        rows = list(seq)
        if not rows:
            return 0
        try:
            self.connection.executemany(sql, rows)
        except sqlite3.IntegrityError as exc:
            raise IntegrityError(str(exc), cause=exc) from exc
        except sqlite3.Error as exc:
            raise DatabaseError(str(exc), cause=exc) from exc
        with self._stats_lock:
            self._stats["writes"] += len(rows)
        return len(rows)

    def query(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[dict[str, Any]]:
        return [row_to_dict(r) for r in self.execute(sql, params).fetchall()]  # type: ignore[misc]

    def query_one(self, sql: str,
                  params: Sequence[Any] | dict[str, Any] = ()) -> dict[str, Any] | None:
        return row_to_dict(self.execute(sql, params).fetchone())

    def scalar(self, sql: str, params: Sequence[Any] | dict[str, Any] = (),
               default: Any = None) -> Any:
        row = self.execute(sql, params).fetchone()
        if row is None or row[0] is None:
            return default
        return row[0]

    def iterate(self, sql: str, params: Sequence[Any] | dict[str, Any] = (),
                *, chunk: int = 250) -> Iterator[dict[str, Any]]:
        """Stream rows without loading the whole result set into memory."""
        cursor = self.execute(sql, params)
        while True:
            rows = cursor.fetchmany(chunk)
            if not rows:
                break
            for row in rows:
                yield row_to_dict(row)  # type: ignore[misc]

    # ------------------------------------------------------------------
    # transactions
    # ------------------------------------------------------------------
    @contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Context manager for a transaction, nestable via savepoints.

        ``immediate`` takes the write lock up front, which avoids the
        ``SQLITE_BUSY`` upgrade deadlock when two workstations write at once.
        """
        conn = self.connection
        depth = getattr(self._depth, "value", 0)
        if depth > 0:
            savepoint = f"sp_{depth}"
            conn.execute(f"SAVEPOINT {savepoint}")
            self._depth.value = depth + 1
            try:
                yield conn
                conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            except BaseException:
                conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            finally:
                self._depth.value = depth
            return

        with self._write_lock:
            try:
                conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            except sqlite3.OperationalError as exc:
                raise DatabaseError(
                    "The database is locked by another workstation",
                    user_message="Another computer is writing to the database. "
                                 "Please retry in a moment.",
                    cause=exc,
                ) from exc
            self._depth.value = 1
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:  # pragma: no cover
                    pass
                raise
            finally:
                self._depth.value = 0
                with self._stats_lock:
                    self._stats["transactions"] += 1

    def commit(self) -> None:
        try:
            self.connection.commit()
        except sqlite3.Error as exc:  # pragma: no cover
            raise DatabaseError(str(exc), cause=exc) from exc

    # ------------------------------------------------------------------
    # CRUD conveniences
    # ------------------------------------------------------------------
    def insert(self, table: str, data: dict[str, Any], *, now_fields: bool = True) -> int:
        """Insert one row.

        ``created_at``/``updated_at`` are stamped only when the target table
        actually has those columns - the ledger and several junction tables
        deliberately do not - and any key that is not a real column is
        rejected rather than silently dropped, so a typo fails loudly.
        """
        available = self.columns(table)
        if not available:
            raise DatabaseError(f"Table {table} does not exist")
        payload = dict(data)
        unknown = set(payload) - set(available)
        if unknown:
            raise DatabaseError(
                f"Table {table} has no column(s): {', '.join(sorted(unknown))}")
        if now_fields:
            stamp = to_iso(now())
            if "created_at" in available:
                payload.setdefault("created_at", stamp)
            if "updated_at" in available:
                payload.setdefault("updated_at", stamp)
        columns = list(payload)
        if not columns:
            raise DatabaseError(f"Nothing to insert into {table}")
        sql = (f"INSERT INTO {_ident(table)} ({', '.join(_ident(c) for c in columns)}) "
               f"VALUES ({', '.join('?' * len(columns))})")
        cursor = self.execute(sql, [payload[c] for c in columns])
        return int(cursor.lastrowid or 0)

    def update(self, table: str, row_id: int, data: dict[str, Any], *,
               expect_version: int | None = None, touch: bool = True) -> int:
        """Update one row. With ``expect_version`` this is an optimistic lock."""
        payload = dict(data)
        if touch and "updated_at" in self.columns(table):
            payload["updated_at"] = to_iso(now())
        if expect_version is not None:
            if "row_version" in self.columns(table):
                payload["row_version"] = expect_version + 1
        if not payload:
            return 0
        assignments = ", ".join(f"{_ident(k)} = ?" for k in payload)
        sql = f"UPDATE {_ident(table)} SET {assignments} WHERE id = ?"
        params: list[Any] = list(payload.values()) + [row_id]
        if expect_version is not None and "row_version" in self.columns(table):
            sql += " AND row_version = ?"
            params.append(expect_version)
        cursor = self.execute(sql, params)
        if expect_version is not None and cursor.rowcount == 0:
            raise ConcurrencyError(
                f"{table} #{row_id} was modified concurrently",
                details={"table": table, "id": row_id, "expected_version": expect_version},
            )
        return int(cursor.rowcount)

    def delete(self, table: str, row_id: int) -> int:
        cursor = self.execute(f"DELETE FROM {_ident(table)} WHERE id = ?", (row_id,))
        if cursor.rowcount == 0:
            raise NotFoundError(f"{table} #{row_id} does not exist",
                                details={"table": table, "id": row_id})
        return int(cursor.rowcount)

    def get(self, table: str, row_id: int) -> dict[str, Any]:
        row = self.query_one(f"SELECT * FROM {_ident(table)} WHERE id = ?", (row_id,))
        if row is None:
            raise NotFoundError(f"{table} #{row_id} does not exist",
                                details={"table": table, "id": row_id})
        return row

    def exists(self, table: str, where: str = "1=1",
               params: Sequence[Any] = ()) -> bool:
        return bool(self.scalar(
            f"SELECT 1 FROM {_ident(table)} WHERE {where} LIMIT 1", params))

    def count(self, table: str, where: str = "1=1", params: Sequence[Any] = ()) -> int:
        return int(self.scalar(
            f"SELECT COUNT(*) FROM {_ident(table)} WHERE {where}", params, 0))

    def table_exists(self, table: str) -> bool:
        return bool(self.scalar(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    def columns(self, table: str) -> set[str]:
        try:
            return {row["name"] for row in self.query(f"PRAGMA table_info({_ident(table)})")}
        except DatabaseError:  # pragma: no cover
            return set()

    def tables(self) -> list[str]:
        return [str(r) for r in
                self.query("SELECT name FROM sqlite_master WHERE type='table' "
                           "AND name NOT LIKE 'sqlite_%' ORDER BY name")]

    # ------------------------------------------------------------------
    # next sequence value
    # ------------------------------------------------------------------
    def next_sequence(self, name: str, *, prefix: str = "", padding: int = 5) -> str:
        """Monotonic human-facing numbers such as ``MR-00042`` or ``INV-2026-0007``."""
        with self.transaction():
            row = self.query_one("SELECT last_value, prefix, padding FROM sequences WHERE name=?",
                                 (name,))
            if row is None:
                self.execute(
                    "INSERT INTO sequences(name, prefix, last_value, padding) VALUES (?,?,0,?)",
                    (name, prefix, padding))
                effective_prefix, effective_padding = prefix, padding
            else:
                effective_prefix = row["prefix"] or prefix
                effective_padding = row["padding"] or padding
            self.execute("UPDATE sequences SET last_value = last_value + 1 WHERE name=?", (name,))
            value = int(self.scalar("SELECT last_value FROM sequences WHERE name=?", (name,)))
        return f"{effective_prefix}{value:0{effective_padding}d}"

    # ------------------------------------------------------------------
    # housekeeping
    # ------------------------------------------------------------------
    def vacuum(self) -> None:
        """Reclaim space. Only run outside a transaction (e.g. after a restore)."""
        try:
            self.connection.execute("VACUUM")
        except sqlite3.Error as exc:  # pragma: no cover
            raise DatabaseError("VACUUM failed", cause=exc) from exc

    def analyze(self) -> None:
        try:
            self.connection.execute("ANALYZE")
        except sqlite3.Error:  # pragma: no cover
            pass

    def integrity_check(self) -> str:
        return str(self.scalar("PRAGMA integrity_check", default="unknown"))

    def checkpoint(self) -> None:
        """Force the WAL into the main database file (used before a backup)."""
        try:
            self.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:  # pragma: no cover
            pass

    def stats(self) -> dict[str, Any]:
        with self._stats_lock:
            data = dict(self._stats)
        data["uptime_sec"] = round(time.monotonic() - self._opened_at, 1)
        data["thread_connections"] = len(self._conns.every())
        data["sqlite_version"] = sqlite3.sqlite_version
        data["path"] = str(self.path)
        data["size_bytes"] = self.path.stat().st_size if self.path.exists() else 0
        return data

    def close(self) -> None:
        """Close every per-thread connection. Idempotent."""
        for conn in self._conns.every():
            try:
                conn.commit()
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:  # pragma: no cover
                pass
        self._conns = _ThreadConnections()
        self._closed = True

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _operational(self, exc: sqlite3.OperationalError) -> DatabaseError:
        text = str(exc).lower()
        if "locked" in text or "busy" in text:
            return DatabaseError(
                "The database is busy", cause=exc,
                user_message="Another workstation is using the database. Please retry.")
        if "no such table" in text or "no such column" in text:
            return DatabaseError(
                "Database schema mismatch", cause=exc,
                user_message="The database needs upgrading. Please restart the application.")
        if "disk" in text or "readonly" in text:
            return DatabaseError(
                "Cannot write to the database file", cause=exc,
                user_message="The disk may be full or write-protected.")
        return DatabaseError(str(exc), cause=exc)

    def _record_error(self, exc: sqlite3.Error) -> None:
        with self._stats_lock:
            self._stats["errors"] += 1
        _LOG.error("database error: %s", exc)

    def _record(self, sql: str, started: float, *, write: bool) -> None:
        elapsed_ms = (time.perf_counter() - started) * 1000
        with self._stats_lock:
            self._stats["queries"] += 1
            if write:
                self._stats["writes"] += 1
            if elapsed_ms > self._stats["slow_ms"]:
                self._stats["slow_queries"] += 1
                _LOG.warning("slow query (%.0f ms): %s", elapsed_ms, sql[:200])


_IDENT_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def _ident(name: str) -> str:
    """Quote an identifier, rejecting anything that is not a plain name."""
    if not name or not set(name) <= _IDENT_OK:
        raise DatabaseError(f"Refusing to build SQL for identifier {name!r}")
    return f'"{name}"'


def database_size(path: Path) -> int:  # pragma: no cover - convenience
    try:
        return path.stat().st_size
    except OSError:
        return 0


def is_on_network_share(path: Path) -> bool:  # pragma: no cover - platform specific
    text = str(path).lower()
    return text.startswith("\\\\") or text.startswith("//") or bool(
        os.environ.get("SHIFA_FORCE_NET_SHARE"))
