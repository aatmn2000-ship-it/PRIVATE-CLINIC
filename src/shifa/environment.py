"""Environmental awareness.

The application inspects the machine it is running on and derives both
*behaviour* (thread counts, cache sizes, autosave cadence, feature switches)
and *diagnostics* (the environment snapshot attached to every crash report).

Probing is deliberately cheap, cached, and fully defensive: on a locked-down
or exotic machine every probe degrades to a sane default instead of raising.
"""

from __future__ import annotations

import locale
import os
import platform
import socket
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Final

from shifa.core import timeutil
from shifa.version import __version__

__all__ = ["EnvironmentInfo", "NetworkInterface", "cached_env", "probe_environment"]


def _safe(fn, default=None):
    """Run ``fn`` and swallow anything it raises - probing must never break start-up."""
    try:
        return fn()
    except Exception:
        return default


@dataclass(slots=True)
class NetworkInterface:
    """A local network endpoint the clinic LAN could be reached on."""

    name: str
    address: str
    netmask: str = ""
    is_loopback: bool = False
    family: str = "IPv4"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EnvironmentInfo:
    """Everything the application knows about the machine it runs on."""

    # --- platform ---
    app_version: str = __version__
    os_name: str = ""
    os_release: str = ""
    os_version: str = ""
    platform: str = ""
    machine: str = ""
    python_version: str = ""
    python_implementation: str = ""
    is_windows: bool = False
    is_macos: bool = False
    is_linux: bool = False
    is_frozen: bool = False            # running as a PyInstaller bundle
    is_virtualenv: bool = False
    hostname: str = ""
    username: str = ""
    cwd: str = ""

    # --- hardware ---
    cpu_count: int = 1
    physical_cpu_count: int = 0
    total_ram_bytes: int = 0
    available_ram_bytes: int = 0
    ram_percent_used: float = 0.0
    disk_free_bytes: int = 0
    disk_total_bytes: int = 0
    disk_percent_used: float = 0.0
    data_dir_is_network_share: bool = False
    on_battery: bool = False
    battery_percent: float = -1.0
    cpu_load_percent: float = 0.0

    # --- locale / region ---
    locale_name: str = ""
    locale_encoding: str = ""
    system_language: str = ""
    timezone_name: str = ""
    utc_offset_hours: float = 0.0
    suggests_urdu: bool = False
    suggests_dark_theme: bool = False

    # --- display ---
    dpi_scale: float = 1.0
    screen_count: int = 0
    screen_geometry: str = ""

    # --- network ---
    interfaces: list[NetworkInterface] = field(default_factory=list)
    primary_ip: str = ""
    has_internet: bool = False

    # --- derived tuning ---
    recommended_thread_pool: int = 4
    recommended_cache_items: int = 2048
    recommended_autosave_interval_sec: int = 5
    recommended_page_size: int = 50
    performance_tier: str = "balanced"
    warnings: list[str] = field(default_factory=list)

    probed_at: str = ""

    # -- presentation -------------------------------------------------------
    @property
    def total_ram_gb(self) -> float:
        return round(self.total_ram_bytes / (1024**3), 2)

    @property
    def free_disk_gb(self) -> float:
        return round(self.disk_free_bytes / (1024**3), 2)

    def to_dict(self, *, redact: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if redact:
            # Never leak identity into a shared crash report.
            data["username"] = "<redacted>"
            data["hostname"] = "<redacted>"
            data["cwd"] = "<redacted>"
            data["interfaces"] = []
            data["primary_ip"] = ""
        return data

    def summary_lines(self) -> list[str]:
        return [
            f"OS          : {self.os_name} {self.os_release} ({self.machine})",
            f"Python      : {self.python_implementation} {self.python_version}",
            f"Host        : {self.hostname} / user {self.username}",
            f"CPU         : {self.cpu_count} logical / {self.physical_cpu_count} physical",
            f"Memory      : {self.total_ram_gb} GB total, "
            f"{round(self.available_ram_bytes / (1024**3), 2)} GB free",
            f"Disk        : {self.free_disk_gb} GB free ({self.disk_percent_used:.0f}% used)",
            f"Locale      : {self.locale_name} / {self.timezone_name} "
            f"(UTC{self.utc_offset_hours:+.1f})",
            f"Network     : {self.primary_ip or 'offline'} "
            f"across {len(self.interfaces)} interface(s)",
            f"Tier        : {self.performance_tier} -> pool="
            f"{self.recommended_thread_pool}, cache={self.recommended_cache_items}",
        ] + ([f"WARNING     : {w}" for w in self.warnings] if self.warnings else [])

    def __str__(self) -> str:  # pragma: no cover - trivial
        return "\n".join(self.summary_lines())


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _is_virtualenv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix) or bool(
        os.environ.get("VIRTUAL_ENV"))


def _probe_interfaces() -> tuple[list[NetworkInterface], str]:
    """Enumerate local IPv4 addresses; best effort, never fatal."""
    found: list[NetworkInterface] = []
    primary = ""
    try:
        import psutil

        for name, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET:
                    is_lo = name.lower() in {"lo", "loopback"} or addr.address.startswith("127.")
                    found.append(NetworkInterface(
                        name=name,
                        address=addr.address,
                        netmask=addr.netmask or "",
                        is_loopback=is_lo,
                    ))
    except Exception:
        try:
            host_ip = socket.gethostbyname(socket.gethostname())
            found.append(NetworkInterface(name="default", address=host_ip))
        except OSError:
            return [], ""

    # "primary" = the address used for outbound traffic, else first non-loopback.
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 53))
            primary = probe.getsockname()[0]
        finally:
            probe.close()
    except OSError:
        pass
    if not primary:
        for iface in found:
            if not iface.is_loopback:
                primary = iface.address
                break
    return found, primary


def _has_internet(timeout: float = 1.2) -> bool:
    """Quick reachability check. Failure is a fact, not an error."""
    try:
        probe = socket.create_connection(("1.1.1.1", 53), timeout=timeout)
    except OSError:
        return False
    probe.close()
    return True


def _looks_like_network_share(path: str) -> bool:
    p = path.lower()
    if p.startswith("\\\\") or p.startswith("//"):
        return True
    # Windows drive letters mapped to a UNC share
    if len(p) >= 2 and p[1] == ":" and sys.platform.startswith("win"):
        try:
            import ctypes

            drive = f"{p[0].upper()}\\"
            # GetDriveTypeW: 4 == DRIVE_REMOTE
            return ctypes.windll.kernel32.GetDriveTypeW(drive) == 4  # type: ignore[attr-defined]
        except Exception:
            return False
    return False


def _dark_theme_hint() -> bool:
    """Best-effort OS dark-mode detection."""
    if sys.platform.startswith("win"):
        try:
            import winreg

            key = winreg.OpenKey(  # type: ignore[attr-defined]
                winreg.HKEY_CURRENT_USER,  # type: ignore[attr-defined]
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            )
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")  # type: ignore[attr-defined]
            winreg.CloseKey(key)  # type: ignore[attr-defined]
            return int(value) == 0
        except Exception:
            return False
    if sys.platform == "darwin":
        return "dark" in str(_safe(lambda: os.popen(  # noqa: S605
            "defaults read -g AppleInterfaceStyle 2>/dev/null").read(), "")).lower()
    return any(k in os.environ for k in ("GTK_THEME",)) and "dark" in os.environ.get(
        "GTK_THEME", "").lower()


def _performance_tier(cpu: int, ram_bytes: int) -> str:
    ram_gb = ram_bytes / (1024**3)
    if cpu >= 8 and ram_gb >= 12:
        return "high"
    if cpu >= 4 and ram_gb >= 6:
        return "balanced"
    if cpu >= 2 and ram_gb >= 3:
        return "modest"
    return "low"


def probe_environment(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    check_internet: bool = False,
    probe_display: bool = False,
) -> EnvironmentInfo:
    """Inspect the current machine and return a populated :class:`EnvironmentInfo`."""
    import psutil

    info = EnvironmentInfo()
    now_dt = timeutil.now()

    # --- platform ---
    info.os_name = platform.system()
    info.os_release = platform.release()
    info.os_version = platform.version()
    info.platform = platform.platform()
    info.machine = platform.machine()
    info.python_version = platform.python_version()
    info.python_implementation = platform.python_implementation()
    info.is_windows = sys.platform.startswith("win")
    info.is_macos = sys.platform == "darwin"
    info.is_linux = sys.platform.startswith("linux")
    info.is_frozen = _is_frozen()
    info.is_virtualenv = _is_virtualenv()
    info.hostname = _safe(socket.gethostname, "unknown")
    info.username = _safe(lambda: os.getlogin(), "") or os.environ.get("USERNAME", "") \
        or os.environ.get("USER", "") or "unknown"
    info.cwd = os.getcwd()
    info.probed_at = now_dt.isoformat(timespec="seconds")

    # --- hardware ---
    info.cpu_count = _safe(lambda: os.cpu_count() or 1, 1)
    info.physical_cpu_count = _safe(lambda: psutil.cpu_count(logical=False) or 0, 0)
    info.total_ram_bytes = _safe(lambda: psutil.virtual_memory().total, 0)
    info.available_ram_bytes = _safe(lambda: psutil.virtual_memory().available, 0)
    info.ram_percent_used = _safe(lambda: psutil.virtual_memory().percent, 0.0)
    info.cpu_load_percent = _safe(lambda: psutil.cpu_percent(interval=None), 0.0)

    probe_dir = str(data_dir or os.getcwd())
    disk = _safe(lambda: psutil.disk_usage(probe_dir))
    if disk is not None:
        info.disk_free_bytes = disk.free
        info.disk_total_bytes = disk.total
        info.disk_percent_used = disk.percent
    info.data_dir_is_network_share = _looks_like_network_share(probe_dir)

    battery = _safe(lambda: psutil.sensors_battery())
    if battery is not None:
        info.on_battery = not battery.power_plugged
        info.battery_percent = float(battery.percent)

    # --- locale / region ---
    info.locale_name = _safe(lambda: ".".join(locale.getlocale()), "C") or "C"
    info.locale_encoding = _safe(lambda: locale.getpreferredencoding(False), "utf-8")
    info.system_language = os.environ.get("LANG", "") or _safe(
        lambda: locale.getdefaultlocale()[0] or "", "")
    info.timezone_name = str(timeutil.clinic_tz())
    info.utc_offset_hours = round(now_dt.utcoffset().total_seconds() / 3600, 2) \
        if now_dt.utcoffset() else 0.0
    haystack = f"{info.system_language} {info.locale_name} {os.environ.get('LC_ALL', '')}".lower()
    info.suggests_urdu = any(tag in haystack for tag in ("ur", "pk", "urdu"))
    info.suggests_dark_theme = _dark_theme_hint()

    # --- display ---
    if probe_display:
        try:
            from PySide6.QtGui import QGuiApplication

            app = QGuiApplication.instance()
            if app is not None:
                screens = app.screens()
                info.screen_count = len(screens)
                if screens:
                    geo = screens[0].geometry()
                    info.screen_geometry = (
                        f"{geo.width()}x{geo.height()}@{int(screens[0].logicalDotsPerX())}dpi"
                    )
                    info.dpi_scale = round(screens[0].logicalDotsPerX() / 96.0, 2)
        except Exception:
            pass

    # --- network ---
    info.interfaces, info.primary_ip = _probe_interfaces()
    if check_internet:
        info.has_internet = _has_internet()

    # --- derived tuning ---
    tier = _performance_tier(info.cpu_count, info.total_ram_bytes)
    info.performance_tier = tier
    tuning: Final[dict[str, tuple[int, int, int, int]]] = {
        # tier: (thread_pool, cache_items, autosave_sec, page_size)
        "high": (16, 8192, 5, 100),
        "balanced": (8, 4096, 5, 50),
        "modest": (4, 1024, 8, 30),
        "low": (2, 256, 10, 20),
    }
    pool, cache, autosave, page = tuning[tier]
    info.recommended_thread_pool = max(2, min(pool, (info.cpu_count or 2) * 2))
    info.recommended_cache_items = cache
    info.recommended_autosave_interval_sec = autosave
    info.recommended_page_size = page

    # --- warnings the user should see ---
    if info.disk_free_bytes and info.disk_free_bytes < 500 * 1024 * 1024:
        info.warnings.append(
            f"Only {info.free_disk_gb} GB free on the data volume - "
            "backups may start failing soon.")
    if info.total_ram_bytes and info.total_ram_bytes < 2 * 1024**3:
        info.warnings.append("Less than 2 GB of RAM detected; module unloading is enabled.")
    if info.data_dir_is_network_share:
        info.warnings.append(
            "The data folder is on a network share. Run in server/client mode instead "
            "of opening the database directly from a share.")
    if info.on_battery and info.battery_percent >= 0 and info.battery_percent < 20:
        info.warnings.append("Low battery - autosave and backup intervals are tightened.")
    if info.locale_encoding.lower().replace("-", "") not in {"utf8", "utf8mb4"}:
        info.warnings.append(
            f"System text encoding is {info.locale_encoding}; UTF-8 is recommended.")

    return info


_cached: EnvironmentInfo | None = None


def cached_env(**kwargs: Any) -> EnvironmentInfo:
    """Process-wide :func:`probe_environment` result."""
    global _cached
    if _cached is None:
        _cached = probe_environment(**kwargs)
    return _cached


def reset_cached_env() -> None:
    global _cached
    _cached = None


def _env_probe_once() -> EnvironmentInfo:  # pragma: no cover - convenience
    return cached_env()


# Convenience alias used by the crash reporter.
snapshot = cached_env


def describe_for_crash_report() -> dict[str, Any]:
    """Environment snapshot with identifying details removed."""
    return cached_env().to_dict(redact=True)


def uptime_note() -> str:  # pragma: no cover - diagnostic sugar
    try:
        import psutil

        from shifa.core.timeutil import humanize_delta

        return humanize_delta(datetime.now() - datetime.fromtimestamp(psutil.boot_time()))
    except Exception:
        return "unknown"
