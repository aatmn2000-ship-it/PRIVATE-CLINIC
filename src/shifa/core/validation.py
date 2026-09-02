"""Input validation.

A tiny declarative validator used by every service. The aim is that *no*
user-supplied string ever reaches SQL, the filesystem or the network without
passing through here first.

Validators raise :class:`~shifa.core.exceptions.ValidationError` carrying the
offending field name so the UI can highlight exactly one control.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from shifa.constants import (
    CNIC_REGEX,
    LANDLINE_REGEX,
    MAX_NAME_LEN,
    MAX_NOTE_LEN,
    MAX_TEXT_LEN,
    NTN_REGEX,
    PAISA_PER_UNIT,
    PHONE_REGEX,
)
from shifa.core.exceptions import ValidationError
from shifa.core.timeutil import age_from_dob, from_db_date, from_iso

__all__ = [
    "Field",
    "Validator",
    "clean_name",
    "clean_text",
    "format_money",
    "from_paisa",
    "normalise_ws",
    "require_str",
    "safe_filename",
    "to_paisa",
    "validate_bmi_inputs",
    "validate_choice",
    "validate_cnic",
    "validate_date",
    "validate_dob",
    "validate_email",
    "validate_id",
    "validate_ntn",
    "validate_percent",
    "validate_phone",
    "validate_positive",
    "validate_range",
]

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_UNSAFE_FILENAME = re.compile(r"[^\w\-. ]+", re.UNICODE)
_TRAILING_DOTS = re.compile(r"[. ]+$")


def normalise_ws(text: str) -> str:
    """Collapse internal whitespace runs and strip the ends."""
    return " ".join(str(text).split())


def clean_text(value: Any, *, field: str = "value", max_len: int = MAX_TEXT_LEN,
               allow_empty: bool = False, strip_controls: bool = True) -> str:
    """Sanitise free text: strip, drop control characters, enforce length."""
    if value is None:
        text = ""
    else:
        text = str(value)
    if strip_controls:
        text = _CONTROL_CHARS.sub("", text)
    text = normalise_ws(text)
    # Neutralise the most dangerous bidirectional overrides (RLO/LRO) which can
    # be used to disguise a filename or a URL in a clinical note.
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf" or ch in "\u200c\u200d")
    if not text and not allow_empty:
        raise ValidationError(f"{field} is required", field=field,
                              user_message=f"{field.replace('_', ' ').title()} is required.")
    if len(text) > max_len:
        raise ValidationError(
            f"{field} exceeds {max_len} characters", field=field,
            user_message=f"{field.replace('_', ' ').title()} is too long "
                         f"(maximum {max_len} characters).")
    return text


def clean_name(value: Any, *, field: str = "name", allow_empty: bool = False) -> str:
    """Sanitise a person/place name. Urdu text passes through untouched."""
    text = clean_text(value, field=field, max_len=MAX_NAME_LEN, allow_empty=allow_empty)
    if not text:
        return text
    # Reject digits-only "names" and obvious control sequences.
    if text.isdigit():
        raise ValidationError(f"{field} must not be only digits", field=field)
    return text


def require_str(value: Any, *, field: str, max_len: int = MAX_TEXT_LEN) -> str:
    return clean_text(value, field=field, max_len=max_len, allow_empty=False)


def optional_str(value: Any, *, field: str = "value", max_len: int = MAX_TEXT_LEN) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    return clean_text(value, field=field, max_len=max_len, allow_empty=True)


def cnic_last4(value: object) -> str | None:
    """The last four digits of a CNIC, for the plaintext search index.

    ``"17301-1234567-1"`` yields ``"5671"`` - the trailing checksum digit is
    part of the four, and the separator is dropped so the value a receptionist
    types at the counter matches what is indexed.
    """
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return digits[-4:] if digits else None


def validate_cnic(value: Any, *, field: str = "cnic", allow_empty: bool = True) -> str | None:
    """Validate a Pakistani CNIC / NICOP and normalise it to ``xxxxx-xxxxxxx-x``."""
    if value is None or str(value).strip() == "":
        if allow_empty:
            return None
        raise ValidationError("CNIC is required", field=field)
    digits = re.sub(r"\D", "", str(value))
    if len(digits) != 13 or not re.match(CNIC_REGEX, digits):
        raise ValidationError(
            f"Invalid CNIC {value!r}", field=field,
            user_message="CNIC must be 13 digits, e.g. 17301-1234567-1.")
    return f"{digits[:5]}-{digits[5:12]}-{digits[12]}"


def validate_phone(value: Any, *, field: str = "phone", allow_empty: bool = True,
                   landline_ok: bool = True) -> str | None:
    if value is None or str(value).strip() == "":
        if allow_empty:
            return None
        raise ValidationError("Phone number is required", field=field)
    text = normalise_ws(str(value)).replace(" ", "").replace("-", "")
    if re.match(PHONE_REGEX, text) or (landline_ok and re.match(LANDLINE_REGEX, text)):
        return text
    raise ValidationError(
        f"Invalid phone number {value!r}", field=field,
        user_message="Enter a valid Pakistani number, e.g. 0300-1234567 or +92 300 1234567.")


def validate_ntn(value: Any, *, field: str = "ntn", allow_empty: bool = True) -> str | None:
    if value is None or str(value).strip() == "":
        return None if allow_empty else None
    digits = re.sub(r"\D", "", str(value))
    if not re.match(NTN_REGEX, digits):
        raise ValidationError(f"Invalid NTN {value!r}", field=field,
                              user_message="NTN must be 7 digits plus a check digit.")
    return f"{digits[:7]}-{digits[7]}"


def validate_email(value: Any, *, field: str = "email", allow_empty: bool = True) -> str | None:
    if value is None or str(value).strip() == "":
        if allow_empty:
            return None
        raise ValidationError("Email is required", field=field)
    text = str(value).strip().lower()
    if not _EMAIL_RE.match(text) or len(text) > 254:
        raise ValidationError(f"Invalid email {value!r}", field=field,
                              user_message="Enter a valid email address.")
    return text


def validate_id(value: Any, *, field: str = "id") -> int:
    try:
        ident = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field} must be a number", field=field) from exc
    if ident <= 0:
        raise ValidationError(f"{field} must be positive", field=field)
    return ident


def validate_positive(value: Any, *, field: str = "value",
                      maximum: float | None = None) -> int:
    number = validate_range(value, field=field, minimum=0, maximum=maximum)
    return int(number)


def validate_range(value: Any, *, field: str = "value", minimum: float | None = None,
                   maximum: float | None = None, allow_empty: bool = False) -> Decimal | None:
    """Validate a number, returning a ``Decimal`` (never a float) for money paths."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_empty:
            return None
        raise ValidationError(f"{field} is required", field=field)
    try:
        number = Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{field} must be a number", field=field) from exc
    if not number.is_finite():
        raise ValidationError(f"{field} must be a finite number", field=field)
    if minimum is not None and number < Decimal(str(minimum)):
        raise ValidationError(f"{field} must be at least {minimum}", field=field)
    if maximum is not None and number > Decimal(str(maximum)):
        raise ValidationError(f"{field} must be at most {maximum}", field=field)
    return number


def validate_percent(value: Any, *, field: str = "percent") -> Decimal:
    number = validate_range(value, field=field, minimum=0, maximum=100)
    return number if number is not None else Decimal("0")


def validate_choice(value: Any, allowed: Sequence[str], *, field: str = "value",
                    allow_empty: bool = False) -> str | None:
    if value is None or str(value).strip() == "":
        if allow_empty:
            return None
        raise ValidationError(f"{field} is required", field=field)
    text = str(value).strip()
    if text not in allowed:
        raise ValidationError(
            f"{field}={text!r} not in {list(allowed)}", field=field,
            user_message=f"Please choose one of: {', '.join(allowed)}.")
    return text


def validate_date(value: Any, *, field: str = "date", allow_empty: bool = False,
                  minimum: date | None = None, maximum: date | None = None) -> date | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_empty:
            return None
        raise ValidationError(f"{field} is required", field=field)
    if isinstance(value, datetime):
        result = value.date()
    elif isinstance(value, date):
        result = value
    else:
        result = from_db_date(str(value))
        if result is None:
            raise ValidationError(f"{field} is not a valid date", field=field)
    if minimum and result < minimum:
        raise ValidationError(f"{field} must be on or after {minimum.isoformat()}", field=field)
    if maximum and result > maximum:
        raise ValidationError(f"{field} must be on or before {maximum.isoformat()}", field=field)
    return result


def validate_datetime(value: Any, *, field: str = "datetime",
                      allow_empty: bool = False) -> datetime | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if allow_empty:
            return None
        raise ValidationError(f"{field} is required", field=field)
    if isinstance(value, datetime):
        return value
    try:
        parsed = from_iso(str(value))
    except ValueError as exc:
        raise ValidationError(f"{field} is not a valid date/time", field=field) from exc
    if parsed is None:
        raise ValidationError(f"{field} is not a valid date/time", field=field)
    return parsed


def validate_dob(value: Any, *, field: str = "dob", allow_empty: bool = True) -> date | None:
    """Date of birth: not in the future, not implausibly old."""
    result = validate_date(value, field=field, allow_empty=allow_empty)
    if result is None:
        return None
    from shifa.core.timeutil import today

    if result > today():
        raise ValidationError("Date of birth cannot be in the future", field=field)
    age = age_from_dob(result)
    if age is not None and age > 130:
        raise ValidationError("Date of birth is implausible", field=field)
    return result


# ---------------------------------------------------------------------------
# Money - integer paisa only
# ---------------------------------------------------------------------------
def to_paisa(value: Any, *, field: str = "amount") -> int:
    """Convert a PKR amount to integer paisa, rounding half up."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    number = validate_range(value, field=field, allow_empty=True)
    if number is None:
        return 0
    return int((number * PAISA_PER_UNIT).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))


def from_paisa(paisa: int | float | None) -> Decimal:
    if paisa is None:
        return Decimal("0.00")
    return (Decimal(int(paisa)) / PAISA_PER_UNIT).quantize(Decimal("0.01"))


def format_money(paisa: int | float | None, *, symbol: str = "Rs",
                 with_symbol: bool = True) -> str:
    """``1234567`` -> ``Rs 12,345.67`` (Pakistan grouping)."""
    amount = from_paisa(paisa)
    negative = amount < 0
    amount = abs(amount)
    text = f"{amount:,.2f}"
    prefix = f"{symbol} " if with_symbol else ""
    return f"{'-' if negative else ''}{prefix}{text}"


def validate_bmi_inputs(weight_kg: Any, height_cm: Any) -> Decimal | None:
    """BMI to 1 decimal, or ``None`` when inputs are missing/implausible."""
    weight = validate_range(weight_kg, field="weight_kg", minimum=0.2, maximum=500,
                            allow_empty=True)
    height = validate_range(height_cm, field="height_cm", minimum=20, maximum=280,
                            allow_empty=True)
    if weight is None or height is None or height == 0:
        return None
    metres = height / Decimal("100")
    return (weight / (metres * metres)).quantize(Decimal("0.1"))


def safe_filename(name: str, *, max_len: int = 120, fallback: str = "file") -> str:
    """Reduce ``name`` to something safe to place on disk.

    Blocks path traversal, reserved Windows names and control characters.
    """
    text = normalise_ws(str(name or ""))
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\x00", "").replace("/", "_").replace("\\", "_")
    text = _UNSAFE_FILENAME.sub("_", text)
    text = _TRAILING_DOTS.sub("", text).strip()
    stem, dot, ext = text.rpartition(".")
    reserved = {"CON", "PRN", "AUX", "NUL",
                *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    if not stem or stem.upper() in reserved:
        stem = fallback
    if len(stem) > max_len:
        stem = stem[:max_len]
    ext = ext[:12]
    return f"{stem}{dot}{ext}" if ext else stem


class Field:
    """Declarative description of one input, used to build forms and validators."""

    __slots__ = (
        "choices",
        "default",
        "kind",
        "label",
        "max_len",
        "maximum",
        "minimum",
        "multiline",
        "name",
        "placeholder",
        "required",
        "sensitive",
        "width",
    )

    def __init__(
        self,
        name: str,
        label: str | None = None,
        kind: str = "text",
        *,
        required: bool = False,
        max_len: int = MAX_TEXT_LEN,
        minimum: float | None = None,
        maximum: float | None = None,
        choices: Iterable[str] | None = None,
        default: Any = None,
        placeholder: str = "",
        multiline: bool = False,
        sensitive: bool = False,
        width: int = 1,
    ) -> None:
        self.name = name
        self.label = label or name.replace("_", " ").title()
        self.kind = kind
        self.required = required
        self.max_len = max_len
        self.minimum = minimum
        self.maximum = maximum
        self.choices = list(choices) if choices else None
        self.default = default
        self.placeholder = placeholder
        self.multiline = multiline
        self.sensitive = sensitive
        self.width = width

    def validate(self, value: Any) -> Any:
        """Validate one value according to this field's kind."""
        handler: Callable[..., Any] = {
            "text": self._v_text,
            "name": self._v_name,
            "multiline": self._v_multiline,
            "money": self._v_money,
            "number": self._v_number,
            "percent": self._v_percent,
            "integer": self._v_integer,
            "date": self._v_date,
            "dob": self._v_dob,
            "datetime": self._v_datetime,
            "phone": self._v_phone,
            "cnic": self._v_cnic,
            "email": self._v_email,
            "ntn": self._v_ntn,
            "choice": self._v_choice,
            "bool": self._v_bool,
            "password": self._v_password,
        }.get(self.kind, self._v_text)
        return handler(value)

    # -- per-kind validators ------------------------------------------------
    def _v_text(self, v: Any) -> str | None:
        return clean_text(v, field=self.name, max_len=self.max_len,
                          allow_empty=not self.required)

    def _v_multiline(self, v: Any) -> str | None:
        return clean_text(v, field=self.name, max_len=MAX_NOTE_LEN,
                          allow_empty=not self.required)

    def _v_name(self, v: Any) -> str | None:
        return clean_name(v, field=self.name, allow_empty=not self.required)

    def _v_money(self, v: Any) -> int:
        return to_paisa(v, field=self.name)

    def _v_number(self, v: Any) -> Decimal | None:
        return validate_range(v, field=self.name, minimum=self.minimum,
                              maximum=self.maximum, allow_empty=not self.required)

    def _v_percent(self, v: Any) -> Decimal:
        return validate_percent(v, field=self.name)

    def _v_integer(self, v: Any) -> int | None:
        number = validate_range(v, field=self.name, minimum=self.minimum,
                                maximum=self.maximum, allow_empty=not self.required)
        return None if number is None else int(number)

    def _v_date(self, v: Any) -> date | None:
        return validate_date(v, field=self.name, allow_empty=not self.required)

    def _v_dob(self, v: Any) -> date | None:
        return validate_dob(v, field=self.name, allow_empty=not self.required)

    def _v_datetime(self, v: Any) -> datetime | None:
        return validate_datetime(v, field=self.name, allow_empty=not self.required)

    def _v_phone(self, v: Any) -> str | None:
        return validate_phone(v, field=self.name, allow_empty=not self.required)

    def _v_cnic(self, v: Any) -> str | None:
        return validate_cnic(v, field=self.name, allow_empty=not self.required)

    def _v_email(self, v: Any) -> str | None:
        return validate_email(v, field=self.name, allow_empty=not self.required)

    def _v_ntn(self, v: Any) -> str | None:
        return validate_ntn(v, field=self.name, allow_empty=not self.required)

    def _v_choice(self, v: Any) -> str | None:
        return validate_choice(v, self.choices or [], field=self.name,
                               allow_empty=not self.required)

    def _v_bool(self, v: Any) -> bool:
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in {"1", "true", "yes", "on", "y"}

    def _v_password(self, v: Any) -> str:
        from shifa.security.passwords import check_password_strength

        return check_password_strength(v, field=self.name)


class Validator:
    """Validates a whole record against a list of :class:`Field`."""

    def __init__(self, fields: Iterable[Field]) -> None:
        self.fields = {f.name: f for f in fields}

    def validate(self, data: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
        """Return a new dict containing only validated, coerced values."""
        result: dict[str, Any] = {}
        for name, field_def in self.fields.items():
            if name not in data:
                if partial:
                    continue
                if field_def.default is not None:
                    result[name] = field_def.default
                elif field_def.required:
                    raise ValidationError(f"{name} is required", field=name)
                continue
            result[name] = field_def.validate(data[name])
        return result

    def errors(self, data: dict[str, Any], *, partial: bool = False) -> dict[str, str]:
        """All field errors at once - lets a form highlight every problem."""
        problems: dict[str, str] = {}
        for name, field_def in self.fields.items():
            if name not in data and partial:
                continue
            try:
                field_def.validate(data.get(name))
            except ValidationError as exc:
                problems[name] = exc.user_message
        return problems
