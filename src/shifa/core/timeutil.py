"""Time handling.

Every timestamp in the system is a timezone-aware ``datetime`` in the clinic
timezone (``Asia/Karachi`` unless overridden). Values are persisted as
ISO-8601 strings *including* their UTC offset, so a database file moved to a
machine in another timezone still reads back correctly.

SQLite has no native datetime type; storing ISO-8601 text keeps values both
sortable and human readable in any DB browser.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shifa.constants import DEFAULT_TIMEZONE, UTC_OFFSET_HOURS

__all__ = [
    "age_from_dob",
    "clinic_tz",
    "end_of_day",
    "from_db_date",
    "from_hhmm",
    "from_iso",
    "humanize_delta",
    "month_key",
    "now",
    "parse_flexible_date",
    "set_clinic_timezone",
    "start_of_day",
    "start_of_month",
    "to_db_date",
    "to_hhmm",
    "to_iso",
    "today",
    "utcnow",
]

_FALLBACK_TZ: Final = timezone(timedelta(hours=UTC_OFFSET_HOURS), "PKT")
_tz: ZoneInfo | timezone = _FALLBACK_TZ


def _resolve_tz(name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):  # pragma: no cover - OS dependent
        return _FALLBACK_TZ


# Resolve the default eagerly so a machine without tzdata still works.
_tz = _resolve_tz(DEFAULT_TIMEZONE)


def clinic_tz() -> ZoneInfo | timezone:
    """The timezone all clinic timestamps are expressed in."""
    return _tz


def set_clinic_timezone(name: str) -> None:
    """Override the clinic timezone (used by settings and tests)."""
    global _tz
    _tz = _resolve_tz(name)


def now() -> datetime:
    """Current clinic-local, timezone-aware timestamp."""
    return datetime.now(_tz)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def today() -> date:
    return now().date()


def to_iso(value: datetime | date | None) -> str | None:
    """ISO-8601 with UTC offset. Naive datetimes are assumed clinic-local."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=_tz)
        return value.astimezone(_tz).isoformat(timespec="seconds")
    return value.isoformat()


_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")


def from_iso(value: str | datetime | None) -> datetime | None:
    """Inverse of :func:`to_iso`. Tolerant of naive and 'Z'-suffixed input."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=_tz)
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        # Fall back to date-only values such as '2026-08-31'
        try:
            parsed = datetime.combine(date.fromisoformat(text), time.min)
        except ValueError as exc:
            raise ValueError(f"Unrecognised timestamp: {value!r}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_tz)


def to_db_date(value: date | datetime | str | None) -> str | None:
    """Normalise a date to the ``YYYY-MM-DD`` text the schema stores.

    Accepts an ISO string as well as ``date``/``datetime``: form and network
    payloads arrive as text, and callers such as ``receive_stock`` and
    ``patients.create`` advertise ``date | str | None``. Passing a string used to
    raise ``AttributeError`` because ``str`` has no ``.isoformat()``.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    # Tolerate a full timestamp or a padded value by taking the date part.
    return date.fromisoformat(str(value)[:10]).isoformat()


def from_db_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value)[:10])


def to_hhmm(value: time | None) -> str | None:
    return None if value is None else value.strftime("%H:%M")


def from_hhmm(value: str | time | None) -> time | None:
    if value is None or value == "":
        return None
    if isinstance(value, time):
        return value
    parts = str(value).strip().split(":")
    if len(parts) < 2:
        raise ValueError(f"Expected HH:MM, got {value!r}")
    return time(hour=int(parts[0]), minute=int(parts[1]))


def start_of_day(day: date | None = None) -> datetime:
    d = day or today()
    return datetime.combine(d, time.min, tzinfo=_tz)


def end_of_day(day: date | None = None) -> datetime:
    d = day or today()
    return datetime.combine(d, time.max, tzinfo=_tz)


def start_of_month(day: date | None = None) -> date:
    d = day or today()
    return d.replace(day=1)


def month_key(day: date | None = None) -> str:
    d = day or today()
    return f"{d.year:04d}-{d.month:02d}"


@lru_cache(maxsize=1)
def _today_cached() -> date:  # pragma: no cover - helper
    return today()


def age_from_dob(dob: date | str | None, on: date | None = None) -> int | None:
    """Whole years of age. Returns ``None`` when the DOB is unknown/invalid."""
    d = from_db_date(dob) if isinstance(dob, str) else dob
    if d is None:
        return None
    ref = on or today()
    if d > ref:
        return None
    years = ref.year - d.year - ((ref.month, ref.day) < (d.month, d.day))
    return years if years >= 0 else None


def humanize_delta(delta: timedelta) -> str:
    """Compact duration, e.g. ``2h 05m`` or ``3d 4h``."""
    total = int(delta.total_seconds())
    sign = "-" if total < 0 else ""
    total = abs(total)
    days, rem = divmod(total, 86_400)
    hours, rem = divmod(rem, 3_600)
    minutes = rem // 60
    if days:
        return f"{sign}{days}d {hours}h"
    if hours:
        return f"{sign}{hours}h {minutes:02d}m"
    return f"{sign}{minutes}m"


_DATE_PATTERNS: Final[tuple[str, ...]] = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
)


def parse_flexible_date(text: str) -> date | None:
    """Parse the date formats commonly typed at a Pakistani front desk.

    Day-first is assumed (``05/08/2026`` is 5 August), which is the local
    convention. Returns ``None`` rather than raising so that form validation
    can report the problem inline.
    """
    if not text:
        return None
    cleaned = " ".join(str(text).strip().split())
    for pattern in _DATE_PATTERNS:
        try:
            return datetime.strptime(cleaned, pattern).date()
        except ValueError:
            continue
    return None
