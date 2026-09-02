"""Schema migrations.

Migrations are plain ``.sql`` files named ``NNNN_description.sql`` inside
:mod:`shifa.core.migrations`. They are applied in filename order, each inside a
single transaction, and recorded in ``schema_migrations`` together with a
SHA-256 of the file.

Safety rules enforced here:

* A file that has already been applied must not change - its checksum is
  verified and a :class:`MigrationError` is raised if it differs.
* The whole upgrade runs against a copy-on-write intent: a backup is taken by
  the caller (``BackupManager.pre_upgrade``) before :func:`migrate` is invoked.
* If any step fails the transaction is rolled back, so the database is left
  exactly as it was.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from shifa.core.exceptions import MigrationError
from shifa.core.logging_setup import get_logger
from shifa.core.timeutil import now, to_iso
from shifa.version import __schema_version__, __version__

__all__ = ["Migration", "MigrationResult", "current_version", "discover_migrations", "migrate"]

_LOG = get_logger("migrations")
_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")


@dataclass(slots=True, frozen=True)
class Migration:
    version: int
    name: str
    filename: str
    checksum: str
    sql: str

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


@dataclass(slots=True)
class MigrationResult:
    applied: list[int]
    from_version: int
    to_version: int
    skipped: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.applied)

    def as_dict(self) -> dict[str, object]:
        return {"applied": self.applied, "from": self.from_version,
                "to": self.to_version, "skipped": self.skipped}


def _migrations_dir() -> Path:
    return Path(__file__).parent / "migrations"


def _resource_sql(filename: str) -> str:
    """Read a migration file, working both from source and from a frozen bundle."""
    path = _migrations_dir() / filename
    if path.exists():
        return path.read_text(encoding="utf-8")
    try:  # pragma: no cover - PyInstaller path
        return resources.files("shifa.core.migrations").joinpath(filename).read_text("utf-8")
    except (FileNotFoundError, ModuleNotFoundError, AttributeError) as exc:
        raise MigrationError(f"Migration file {filename} is missing from the bundle") from exc


def discover_migrations() -> list[Migration]:
    """Return every available migration, ordered by version."""
    found: list[Migration] = []
    candidates: list[str] = []
    directory = _migrations_dir()
    if directory.exists():
        candidates = [p.name for p in directory.iterdir() if p.is_file()]
    else:  # pragma: no cover - frozen bundle
        try:
            candidates = [p.name for p in resources.files("shifa.core.migrations").iterdir()]
        except (FileNotFoundError, ModuleNotFoundError):
            candidates = []

    for filename in sorted(candidates):
        match = _MIGRATION_FILE_RE.match(filename)
        if not match:
            continue
        sql = _resource_sql(filename)
        found.append(Migration(
            version=int(match.group(1)),
            name=match.group(2),
            filename=filename,
            checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            sql=sql,
        ))
    versions = [m.version for m in found]
    duplicates = {v for v in versions if versions.count(v) > 1}
    if duplicates:
        raise MigrationError(f"Duplicate migration versions: {sorted(duplicates)}")
    return sorted(found, key=lambda m: m.version)


def _ensure_bookkeeping(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     INTEGER PRIMARY KEY,
            name        TEXT NOT NULL,
            checksum    TEXT NOT NULL,
            applied_at  TEXT NOT NULL,
            app_version TEXT,
            duration_ms INTEGER
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_meta (
            key        TEXT PRIMARY KEY,
            value      TEXT NOT NULL,
            updated_at TEXT
        )
    """)


def current_version(conn: sqlite3.Connection) -> int:
    """Highest applied migration version (0 for a brand new database)."""
    try:
        row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row else 0


def _applied_checksums(conn: sqlite3.Connection) -> dict[int, str]:
    try:
        rows = conn.execute("SELECT version, checksum FROM schema_migrations").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {int(v): str(c) for v, c in rows}


def migrate(conn: sqlite3.Connection, *, target: int | None = None) -> MigrationResult:
    """Bring ``conn`` up to the latest (or ``target``) schema version.

    Each migration runs in its own transaction; the caller's data is never left
    half-migrated.
    """
    import time

    _ensure_bookkeeping(conn)
    conn.commit()

    start_version = current_version(conn)
    known = _applied_checksums(conn)
    available = discover_migrations()
    ceiling = target if target is not None else (available[-1].version if available else 0)

    result = MigrationResult(applied=[], from_version=start_version, to_version=start_version)

    for migration in available:
        if migration.version > ceiling:
            break
        if migration.version in known:
            if known[migration.version] != migration.checksum:
                raise MigrationError(
                    f"Migration {migration.label} has changed after being applied",
                    details={"expected": known[migration.version],
                             "actual": migration.checksum},
                    user_message="A database upgrade file was modified after it had already "
                                 "been applied. Restore from backup or reinstall.",
                )
            result.skipped += 1
            continue

        _LOG.info("applying migration %s", migration.label,
                  extra={"context": {"audit": True, "migration": migration.label}})
        started = time.perf_counter()
        try:
            # SQLite DDL is transactional; isolating here gives us all-or-nothing.
            # NB: sqlite3.executescript() issues an implicit COMMIT, which would
            # silently break this transaction, so statements are run one by one.
            conn.execute("BEGIN")
            for statement in _split_statements(_strip_pragmas(migration.sql)):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations(version, name, checksum, applied_at, "
                "app_version, duration_ms) VALUES (?, ?, ?, ?, ?, ?)",
                (migration.version, migration.name, migration.checksum, to_iso(now()),
                 __version__, int((time.perf_counter() - started) * 1000)),
            )
            conn.execute(
                "INSERT INTO app_meta(key, value, updated_at) VALUES ('schema_version', ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at",
                (str(migration.version), to_iso(now())),
            )
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:  # pragma: no cover - rollback itself failed
                pass
            raise MigrationError(
                f"Migration {migration.label} failed: {exc}",
                details={"migration": migration.label, "sqlite": str(exc)},
                cause=exc,
            ) from exc

        result.applied.append(migration.version)
        result.to_version = migration.version

    conn.commit()
    if result.applied:
        _LOG.info("schema migrated %d -> %d (%d step(s))",
                  result.from_version, result.to_version, len(result.applied))
    return result


def _strip_pragmas(sql: str) -> str:
    """``executescript`` cannot run inside an explicit transaction with some
    pragmas; they are connection level concerns handled by :mod:`shifa.core.database`.
    """
    return "\n".join(
        line for line in sql.splitlines() if not line.strip().lower().startswith("pragma ")
    )


def _split_statements(sql: str) -> list[str]:
    """Split a migration script into individual statements.

    Uses :func:`sqlite3.complete_statement` so that semicolons *inside* a
    trigger body (``BEGIN ... END;``) are not mistaken for statement ends.
    Comments are stripped first because they can confuse the completeness test.
    """
    cleaned: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        cleaned.append(_strip_trailing_comment(line))
    text = "\n".join(cleaned)

    statements: list[str] = []
    buffer: list[str] = []
    for char in text:
        buffer.append(char)
        if char == ";" and sqlite3.complete_statement("".join(buffer)):
            statement = "".join(buffer).strip()
            if statement and statement != ";":
                statements.append(statement)
            buffer = []
    tail = "".join(buffer).strip()
    if tail and tail != ";":
        statements.append(tail)
    return statements


def _strip_trailing_comment(line: str) -> str:
    """Remove an end-of-line ``--`` comment that is not inside a string literal."""
    in_single = in_double = False
    index = 0
    while index < len(line):
        char = line[index]
        if char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif char == "-" and not in_single and not in_double and line[index:index + 2] == "--":
            return line[:index]
        index += 1
    return line


def verify_schema(conn: sqlite3.Connection) -> dict[str, object]:
    """Post-migration sanity check used by the startup audit and the CLI."""
    version = current_version(conn)
    expected_tables = {
        "users", "roles", "permissions", "patients", "encounters", "appointments",
        "invoices", "payments", "products", "stock_batches", "lab_tests",
        "expenses", "staff", "audit_log", "backups", "settings",
    }
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    present = {r[0] for r in rows}
    missing = sorted(expected_tables - present)

    fk_violations: list[str] = []
    try:
        for row in conn.execute("PRAGMA foreign_key_check"):
            fk_violations.append(f"{row[0]}:{row[1]} -> {row[2]}")
    except sqlite3.Error:  # pragma: no cover
        pass

    integrity = "ok"
    try:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    except sqlite3.Error:  # pragma: no cover
        integrity = "unknown"

    return {
        "schema_version": version,
        "target_version": __schema_version__ if not discover_migrations()
        else discover_migrations()[-1].version,
        "table_count": len(present),
        "missing_tables": missing,
        "foreign_key_violations": fk_violations[:20],
        "integrity_check": integrity,
        "up_to_date": version >= (discover_migrations()[-1].version if discover_migrations() else 0),
    }
