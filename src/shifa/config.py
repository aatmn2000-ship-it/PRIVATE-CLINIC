"""Layered configuration.

Resolution order (highest priority first):

1. Process environment variables (``SHIFA_*``)
2. ``.env`` file in the config directory
3. ``.env`` file next to the executable / repository root
4. Values persisted by the Settings screen (``config/settings.json``)
5. Built-in defaults, themselves tuned by :mod:`shifa.environment`

The result is a small, typed, immutable-at-runtime object. Modules read
settings through it rather than touching ``os.environ`` so that behaviour is
reproducible in tests.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, TypeVar

from shifa.core.exceptions import ConfigError
from shifa.core.paths import AppPaths, get_paths
from shifa.environment import EnvironmentInfo, probe_environment

__all__ = ["Settings", "get_settings", "load_settings", "parse_bool", "reset_settings"]

T = TypeVar("T")
ENV_PREFIX = "SHIFA_"


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on", "enable", "enabled"}:
        return True
    if text in {"0", "false", "no", "n", "off", "disable", "disabled"}:
        return False
    return default


def _coerce(raw: str | None, caster: Callable[[str], T], default: T, key: str) -> T:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return caster(str(raw))
    except (TypeError, ValueError) as exc:
        raise ConfigError(
            f"Setting {key}={raw!r} is not a valid {caster.__name__}",
            details={"key": key, "value": raw},
            cause=exc,
        ) from exc


def _read_dotenv(path: Path) -> dict[str, str]:
    """Minimal, dependency-free ``.env`` parser (KEY=VALUE, # comments, quotes)."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.lower().startswith("export "):
            stripped = stripped[7:].lstrip()
        if "=" not in stripped:
            continue
        key, _, raw = stripped.partition("=")
        key = key.strip()
        raw = raw.strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
            raw = raw[1:-1]
        else:
            raw = raw.split(" #", 1)[0].strip()
        if not key:
            continue
        values[key] = raw
    return values


@dataclass(slots=True)
class SecuritySettings:
    idle_lock_minutes: int = 10
    max_login_attempts: int = 5
    lockout_minutes: int = 15
    encrypt_database_fields: bool = True
    encrypt_backups: bool = True
    session_timeout_warn_sec: int = 60
    require_password_for_delete: bool = True
    mask_cnic_in_lists: bool = True


@dataclass(slots=True)
class AutosaveSettings:
    interval_sec: int = 5
    keep_generations: int = 20
    enabled: bool = True
    flush_on_switch: bool = True


@dataclass(slots=True)
class BackupSettings:
    interval_min: int = 60
    keep_daily: int = 7
    keep_weekly: int = 4
    keep_monthly: int = 12
    encrypt: bool = True
    secondary_path: str = ""
    verify_after_create: bool = True
    run_on_startup: bool = False


@dataclass(slots=True)
class NetworkSettings:
    enabled: bool = True
    role: str = "auto"                 # auto | server | client
    port: int = 8770
    discovery_port: int = 8771
    interface: str = ""
    cert_validity_days: int = 825
    server_display_name: str = ""
    auto_start_server: bool = True
    auto_connect_client: bool = True
    pairing_timeout_sec: int = 120


@dataclass(slots=True)
class PerformanceSettings:
    thread_pool_size: int = 8
    cache_max_items: int = 4096
    module_keep_warm: int = 2
    lazy_load_modules: bool = True
    page_size: int = 50
    unload_idle_modules: bool = True


@dataclass(slots=True)
class LocaleSettings:
    language: str = "auto"             # auto | en | ur
    timezone: str = "Asia/Karachi"
    currency: str = "PKR"
    date_format: str = "%d/%m/%Y"
    theme: str = "auto"                # auto | light | dark
    font_scale: float = 1.0
    week_starts_monday: bool = True


@dataclass(slots=True)
class LogSettings:
    level: str = "INFO"
    max_mb: int = 10
    backups: int = 10
    json_logs: bool = True
    faulthandler: bool = True
    console: bool = False


@dataclass(slots=True)
class ClinicSettings:
    name: str = "Shifa Clinic"
    owner: str = "Dr. Noor Faraz Afridi"
    address: str = ""
    city: str = ""
    phone: str = ""
    email: str = ""
    ntn: str = ""
    pmdc_registration: str = ""
    logo_path: str = ""
    invoice_footer: str = "Thank you for choosing Shifa Clinic. Get well soon."
    opd_start: str = "09:00"
    opd_end: str = "21:00"


@dataclass(slots=True)
class Settings:
    """Complete, validated runtime configuration."""

    paths: AppPaths
    clinic: ClinicSettings = field(default_factory=ClinicSettings)
    security: SecuritySettings = field(default_factory=SecuritySettings)
    autosave: AutosaveSettings = field(default_factory=AutosaveSettings)
    backup: BackupSettings = field(default_factory=BackupSettings)
    network: NetworkSettings = field(default_factory=NetworkSettings)
    performance: PerformanceSettings = field(default_factory=PerformanceSettings)
    locale: LocaleSettings = field(default_factory=LocaleSettings)
    log: LogSettings = field(default_factory=LogSettings)
    environment: EnvironmentInfo | None = None
    safe_mode: bool = False
    first_run: bool = True
    _source: dict[str, str] = field(default_factory=dict, repr=False)

    # -- lookup helpers -----------------------------------------------------
    def env(self, key: str, default: str = "") -> str:
        """Raw resolved string for ``SHIFA_<KEY>`` (already includes .env)."""
        return self._source.get(ENV_PREFIX + key.upper(), default)

    def env_int(self, key: str, default: int) -> int:
        return _coerce(self._source.get(ENV_PREFIX + key.upper()), int, default, key)

    def env_bool(self, key: str, default: bool) -> bool:
        return parse_bool(self._source.get(ENV_PREFIX + key.upper()), default)

    def env_float(self, key: str, default: float) -> float:
        return _coerce(self._source.get(ENV_PREFIX + key.upper()), float, default, key)

    def to_dict(self, *, include_env: bool = False) -> dict[str, Any]:
        data = {
            "clinic": asdict(self.clinic),
            "security": asdict(self.security),
            "autosave": asdict(self.autosave),
            "backup": asdict(self.backup),
            "network": asdict(self.network),
            "performance": asdict(self.performance),
            "locale": asdict(self.locale),
            "log": asdict(self.log),
            "safe_mode": self.safe_mode,
            "first_run": self.first_run,
            "paths": self.paths.as_dict(),
        }
        if include_env:
            data["environment"] = self.environment.to_dict(redact=True) \
                if self.environment else None
        return data

    def resolved_language(self) -> str:
        lang = (self.locale.language or "auto").lower()
        if lang in {"en", "ur"}:
            return lang
        return "ur" if (self.environment and self.environment.suggests_urdu) else "en"

    def resolved_theme(self) -> str:
        theme = (self.locale.theme or "auto").lower()
        if theme in {"light", "dark"}:
            return theme
        return "dark" if (self.environment and self.environment.suggests_dark_theme) else "light"

    def with_updates(self, **changes: Any) -> Settings:
        """Return a copy with top-level attributes replaced (used by the UI)."""
        return replace(self, **changes)

    # -- persistence --------------------------------------------------------
    def save_persisted(self) -> Path:
        """Persist the user-editable groups to ``config/settings.json``."""
        payload = {
            "clinic": asdict(self.clinic),
            "security": asdict(self.security),
            "autosave": asdict(self.autosave),
            "backup": asdict(self.backup),
            "network": asdict(self.network),
            "performance": asdict(self.performance),
            "locale": asdict(self.locale),
            "log": asdict(self.log),
        }
        target = self.paths.settings_file
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)          # atomic on the same filesystem
        self.paths.secure_file(target)
        return target


def _load_persisted(paths: AppPaths) -> dict[str, Any]:
    try:
        return json.loads(paths.settings_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _apply_group(dataclass_obj: Any, values: dict[str, Any]) -> None:
    for key, value in (values or {}).items():
        if hasattr(dataclass_obj, key) and value is not None:
            setattr(dataclass_obj, key, value)


def _collect_env(paths: AppPaths) -> dict[str, str]:
    """Merge .env files with the real process environment."""
    merged: dict[str, str] = {}
    candidates = [
        Path.cwd() / ".env",
        Path(__file__).resolve().parents[3] / ".env",
        paths.env_file,
    ]
    for candidate in candidates:
        merged.update(_read_dotenv(candidate))
    # Real environment always wins.
    for key, value in os.environ.items():
        if key.startswith(ENV_PREFIX):
            merged[key] = value
    return merged


def load_settings(
    root: Path | str | None = None,
    *,
    env: EnvironmentInfo | None = None,
    safe_mode: bool = False,
) -> Settings:
    """Build the effective :class:`Settings` for this machine."""
    paths = get_paths(root, force=root is not None).ensure()
    source = _collect_env(paths)
    environment = env or probe_environment(data_dir=paths.database.parent)

    settings = Settings(paths=paths, environment=environment, safe_mode=safe_mode)
    settings._source = source

    # Start from anything the user saved in a previous session.
    persisted = _load_persisted(paths)
    _apply_group(settings.clinic, persisted.get("clinic", {}))
    _apply_group(settings.security, persisted.get("security", {}))
    _apply_group(settings.autosave, persisted.get("autosave", {}))
    _apply_group(settings.backup, persisted.get("backup", {}))
    _apply_group(settings.network, persisted.get("network", {}))
    _apply_group(settings.performance, persisted.get("performance", {}))
    _apply_group(settings.locale, persisted.get("locale", {}))
    _apply_group(settings.log, persisted.get("log", {}))
    settings.first_run = not persisted

    # Environment-derived defaults, applied only where nothing is saved yet.
    if settings.first_run:
        settings.performance.thread_pool_size = environment.recommended_thread_pool
        settings.performance.cache_max_items = environment.recommended_cache_items
        settings.performance.page_size = environment.recommended_page_size
        settings.autosave.interval_sec = environment.recommended_autosave_interval_sec
        if environment.total_ram_bytes and environment.total_ram_bytes < 4 * 1024**3:
            settings.performance.module_keep_warm = 1
            settings.performance.unload_idle_modules = True
        if environment.suggests_urdu:
            settings.locale.language = "auto"
        if environment.suggests_dark_theme:
            settings.locale.theme = "auto"

    # Environment variables always win over both.
    g = lambda key: ENV_PREFIX + key  # noqa: E731 - local alias
    if g("LOG_LEVEL") in source:
        settings.log.level = source[g("LOG_LEVEL")].upper()
    settings.log.max_mb = _coerce(source.get(g("LOG_MAX_MB")), int, settings.log.max_mb, "LOG_MAX_MB")
    settings.log.backups = _coerce(source.get(g("LOG_BACKUPS")), int, settings.log.backups,
                                   "LOG_BACKUPS")
    settings.log.faulthandler = parse_bool(source.get(g("FAULTHANDLER")),
                                           settings.log.faulthandler)
    settings.log.console = parse_bool(source.get(g("LOG_CONSOLE")), settings.log.console)

    settings.autosave.interval_sec = max(
        1, _coerce(source.get(g("AUTOSAVE_INTERVAL_SEC")), int,
                   settings.autosave.interval_sec, "AUTOSAVE_INTERVAL_SEC"))
    settings.autosave.keep_generations = _coerce(
        source.get(g("AUTOSAVE_KEEP")), int, settings.autosave.keep_generations, "AUTOSAVE_KEEP")

    settings.backup.interval_min = _coerce(source.get(g("BACKUP_INTERVAL_MIN")), int,
                                           settings.backup.interval_min, "BACKUP_INTERVAL_MIN")
    settings.backup.keep_daily = _coerce(source.get(g("BACKUP_KEEP_DAILY")), int,
                                         settings.backup.keep_daily, "BACKUP_KEEP_DAILY")
    settings.backup.keep_weekly = _coerce(source.get(g("BACKUP_KEEP_WEEKLY")), int,
                                          settings.backup.keep_weekly, "BACKUP_KEEP_WEEKLY")
    settings.backup.keep_monthly = _coerce(source.get(g("BACKUP_KEEP_MONTHLY")), int,
                                           settings.backup.keep_monthly, "BACKUP_KEEP_MONTHLY")
    settings.backup.encrypt = parse_bool(source.get(g("BACKUP_ENCRYPT")),
                                         settings.backup.encrypt)
    if source.get(g("BACKUP_SECONDARY_PATH")):
        settings.backup.secondary_path = source[g("BACKUP_SECONDARY_PATH")]

    settings.security.idle_lock_minutes = _coerce(
        source.get(g("IDLE_LOCK_MINUTES")), int, settings.security.idle_lock_minutes,
        "IDLE_LOCK_MINUTES")
    settings.security.max_login_attempts = max(
        1, _coerce(source.get(g("MAX_LOGIN_ATTEMPTS")), int,
                   settings.security.max_login_attempts, "MAX_LOGIN_ATTEMPTS"))

    settings.network.enabled = parse_bool(source.get(g("NET_ENABLED")),
                                          settings.network.enabled)
    if source.get(g("ROLE")):
        settings.network.role = source[g("ROLE")].lower()
    settings.network.port = _coerce(source.get(g("NET_PORT")), int,
                                    settings.network.port, "NET_PORT")
    settings.network.discovery_port = _coerce(source.get(g("DISCOVERY_PORT")), int,
                                              settings.network.discovery_port, "DISCOVERY_PORT")
    if source.get(g("NET_INTERFACE")):
        settings.network.interface = source[g("NET_INTERFACE")]
    settings.network.cert_validity_days = _coerce(
        source.get(g("CERT_VALIDITY_DAYS")), int, settings.network.cert_validity_days,
        "CERT_VALIDITY_DAYS")

    settings.performance.thread_pool_size = max(
        1, _coerce(source.get(g("THREAD_POOL_SIZE")), int,
                   settings.performance.thread_pool_size, "THREAD_POOL_SIZE"))
    settings.performance.cache_max_items = _coerce(
        source.get(g("CACHE_MAX_ITEMS")), int, settings.performance.cache_max_items,
        "CACHE_MAX_ITEMS")
    settings.performance.module_keep_warm = _coerce(
        source.get(g("MODULE_KEEP_WARM")), int, settings.performance.module_keep_warm,
        "MODULE_KEEP_WARM")
    settings.performance.lazy_load_modules = parse_bool(
        source.get(g("LAZY_LOAD_MODULES")), settings.performance.lazy_load_modules)

    if source.get(g("LANGUAGE")):
        settings.locale.language = source[g("LANGUAGE")].lower()
    if source.get(g("TIMEZONE")):
        settings.locale.timezone = source[g("TIMEZONE")]
    if source.get(g("CURRENCY")):
        settings.locale.currency = source[g("CURRENCY")].upper()
    if source.get(g("THEME")):
        settings.locale.theme = source[g("THEME")].lower()

    _validate(settings)
    return settings


def _validate(settings: Settings) -> None:
    """Reject configurations that would silently corrupt or expose data."""
    if settings.autosave.interval_sec < 1:
        raise ConfigError("Autosave interval must be at least 1 second")
    if settings.autosave.interval_sec > 300:
        raise ConfigError("Autosave interval above 300s defeats the purpose")
    if not (1024 <= settings.network.port <= 65535):
        raise ConfigError(f"Network port {settings.network.port} is out of range")
    if not (1024 <= settings.network.discovery_port <= 65535):
        raise ConfigError(f"Discovery port {settings.network.discovery_port} is out of range")
    if settings.network.role not in {"auto", "server", "client"}:
        raise ConfigError(f"Unknown role {settings.network.role!r}")
    if settings.security.max_login_attempts < 3:
        raise ConfigError("Allowing fewer than 3 login attempts locks users out constantly")
    if settings.log.level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError(f"Unknown log level {settings.log.level!r}")
    if settings.backup.keep_daily < 1:
        raise ConfigError("Keeping zero daily backups is not allowed")
    if settings.locale.language not in {"auto", "en", "ur"}:
        raise ConfigError(f"Unsupported language {settings.locale.language!r}")
    if settings.performance.cache_max_items < 16:
        raise ConfigError("Cache size below 16 entries is not useful")


_settings: Settings | None = None
_lock = threading.RLock()


def get_settings() -> Settings:
    """Process-wide settings, built on first use."""
    global _settings
    with _lock:
        if _settings is None:
            _settings = load_settings()
        return _settings


def set_settings(settings: Settings) -> None:
    global _settings
    with _lock:
        _settings = settings


def reset_settings() -> None:
    """Forget cached settings (tests)."""
    global _settings
    with _lock:
        _settings = None
