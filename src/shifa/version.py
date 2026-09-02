"""Single source of truth for the application version."""

from __future__ import annotations

__version__ = "1.0.0"
__build__ = "2026.08.31"
__schema_version__ = 1
__codename__ = "Chinar"

VERSION_TUPLE: tuple[int, int, int] = tuple(  # type: ignore[assignment]
    int(p) for p in __version__.split(".")
)


def version_string() -> str:
    """Human readable version, e.g. ``1.0.0 (2026.08.31)``."""
    return f"{__version__} ({__build__})"
