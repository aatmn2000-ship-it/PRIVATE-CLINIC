"""Filesystem locations.

Resolves where the application keeps its data on each platform, following OS
conventions, and guarantees the directories exist with permissions that stop
other local users reading patient data.

Layout (Windows example)::

    C:\\ProgramData\\ShifaClinic\\
        shifa.sqlite          the database
        shifa.sqlite-wal
        vault\\               key vault (DPAPI wrapped on Windows)
        logs\\
        backups\\
        autosave\\
        tls\\                 server/client certificates
        temp\\

On Linux/macOS the equivalent lives under ``~/.local/share/ShifaClinic``
(``~/Library/Application Support/ShifaClinic`` on macOS) so that a
non-privileged install still works.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

from shifa.constants import APP_DISPLAY_NAME, ORG_NAME

__all__ = ["AppPaths", "get_paths", "reset_paths"]

_IS_WINDOWS = sys.platform.startswith("win")
_IS_MACOS = sys.platform == "darwin"


def _default_root() -> Path:
    """OS-conventional writable root for application data."""
    override = os.environ.get("SHIFA_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if _IS_WINDOWS:
        base = os.environ.get("PROGRAMDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / ORG_NAME
    if _IS_MACOS:
        return Path.home() / "Library" / "Application Support" / ORG_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / ORG_NAME


def _secure_dir(path: Path) -> Path:
    """Create ``path`` and, on POSIX, restrict it to the owning user."""
    path.mkdir(parents=True, exist_ok=True)
    if not _IS_WINDOWS:
        try:
            path.chmod(stat.S_IRWXU)  # 0700
        except OSError:  # pragma: no cover - depends on filesystem
            pass
    return path


def _secure_file(path: Path) -> None:
    if not _IS_WINDOWS and path.exists():
        try:
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600
        except OSError:  # pragma: no cover
            pass


class AppPaths:
    """All directories and well-known files the application uses."""

    __slots__ = (
        "attachments",
        "autosave",
        "backups",
        "config_dir",
        "crash_reports",
        "data",
        "database",
        "env_file",
        "exports",
        "instance_file",
        "lock_file",
        "logs",
        "root",
        "settings_file",
        "temp",
        "tls",
        "vault",
    )

    def __init__(self, root: Path | None = None) -> None:
        self.root: Path = Path(root) if root else _default_root()
        self.data = self.root
        self.config_dir = self.root / "config"
        self.logs = _env_dir("SHIFA_LOG_DIR", self.root / "logs")
        self.backups = _env_dir("SHIFA_BACKUP_DIR", self.root / "backups")
        self.autosave = _env_dir("SHIFA_AUTOSAVE_DIR", self.root / "autosave")
        self.vault = self.root / "vault"
        self.tls = self.root / "tls"
        self.temp = self.root / "temp"
        self.exports = self.root / "exports"
        self.crash_reports = self.root / "crash_reports"
        self.attachments = self.root / "attachments"

        self.database = Path(os.environ["SHIFA_DB_PATH"]).expanduser() if os.environ.get(
            "SHIFA_DB_PATH") else self.data / "shifa.sqlite"
        self.settings_file = self.config_dir / "settings.json"
        self.env_file = self.config_dir / ".env"
        self.lock_file = self.root / "shifa.lock"
        self.instance_file = self.root / "instance.json"

    def ensure(self) -> AppPaths:
        """Create every directory the application needs. Idempotent."""
        for directory in (
            self.root, self.config_dir, self.logs, self.backups, self.autosave,
            self.vault, self.tls, self.temp, self.exports, self.crash_reports,
            self.attachments,
        ):
            _secure_dir(directory)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        return self

    def secure_file(self, path: Path) -> Path:
        _secure_file(path)
        return path

    def writable(self) -> bool:
        """Can we actually write to the data root? (network shares say no.)"""
        probe = self.root / ".write_probe"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return True
        except OSError:
            return False

    def free_bytes(self) -> int:
        """Free space on the volume holding the database."""
        try:
            usage = os.statvfs(self.database.parent)  # type: ignore[attr-defined]
            return int(usage.f_bavail * usage.f_frsize)
        except (OSError, AttributeError):  # pragma: no cover - Windows
            try:
                import shutil

                return shutil.disk_usage(self.database.parent).free
            except OSError:
                return 0

    def as_dict(self) -> dict[str, str]:
        return {name: str(getattr(self, name)) for name in self.__slots__
                if isinstance(getattr(self, name), Path)}

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"AppPaths(root={self.root!r})"


def _env_dir(var: str, fallback: Path) -> Path:
    value = os.environ.get(var, "").strip()
    return Path(value).expanduser() if value else fallback


_paths: AppPaths | None = None


def get_paths(root: Path | str | None = None, *, force: bool = False) -> AppPaths:
    """Return the process-wide :class:`AppPaths`, creating it on first use."""
    global _paths
    if _paths is None or force:
        _paths = AppPaths(Path(root) if root else None)
    return _paths


def reset_paths() -> None:
    """Forget the cached instance (tests)."""
    global _paths
    _paths = None


def app_label() -> str:  # pragma: no cover - trivial helper
    return APP_DISPLAY_NAME
