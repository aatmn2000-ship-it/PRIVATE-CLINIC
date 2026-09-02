"""Password hashing and strength policy.

Hashing uses **scrypt** from the standard library - memory-hard, so a stolen
database cannot be cracked on a GPU farm, and it needs no third-party wheel.

Storage format::

    scrypt$N$r$p$<b64 salt>$<b64 hash>

The parameters are stored with the hash so they can be strengthened later
without invalidating existing credentials; :func:`needs_rehash` reports when a
hash predates the current settings.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from dataclasses import dataclass

from shifa.constants import PASSWORD_MIN_LENGTH, SALT_BYTES, SCRYPT_N, SCRYPT_P, SCRYPT_R
from shifa.core.exceptions import ValidationError
from shifa.core.validation import clean_text

__all__ = [
    "PasswordStrength",
    "check_password_strength",
    "generate_temporary_password",
    "hash_password",
    "needs_rehash",
    "random_token",
    "verify_password",
]

_ALGORITHM = "scrypt"
_MAX_PASSWORD_BYTES = 128 * 1024          # DoS guard
_SEPARATORS = 5

#: Words that must never be the whole password in a clinic deployment.
_WEAK_WORDS = frozenset({
    "password", "passw0rd", "password1", "admin", "administrator", "shifa",
    "shifaclinic", "clinic", "qwerty", "123456", "12345678", "123456789",
    "1234567890", "letmein", "welcome", "iloveyou", "abc123", "111111",
    "000000", "noor", "faraz", "afridi", "dr", "doctor", "pakistan",
})


@dataclass(slots=True)
class PasswordStrength:
    score: int            # 0..5
    label: str
    problems: list[str]

    @property
    def ok(self) -> bool:
        return self.score >= 3 and not self.problems


def random_token(nbytes: int = 32) -> str:
    return base64.urlsafe_b64encode(os.urandom(nbytes)).decode("ascii").rstrip("=")


def generate_temporary_password(length: int = 12) -> str:
    """A pronounceable-enough temporary password that satisfies the policy."""
    import secrets

    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    specials = "!@#$%*+-"
    body = "".join(secrets.choice(alphabet) for _ in range(max(4, length - 2)))
    return (secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ") + body
            + secrets.choice("23456789") + secrets.choice(specials))


def hash_password(password: str, *, salt: bytes | None = None,
                  n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    """Return a self-describing scrypt hash string."""
    if not password:
        raise ValidationError("Password is required", field="password")
    raw = password.encode("utf-8")
    if len(raw) > _MAX_PASSWORD_BYTES:
        raise ValidationError("Password is too long", field="password")
    if salt is None:
        salt = os.urandom(SALT_BYTES)
    if len(salt) < 16:
        raise ValidationError("Password salt is too short", field="password")
    derived = hashlib.scrypt(raw, salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)
    return "{alg}${n}${r}${p}${salt}${digest}".format(
        alg=_ALGORITHM, n=n, r=r, p=p,
        salt=base64.urlsafe_b64encode(salt).decode("ascii"),
        digest=base64.urlsafe_b64encode(derived).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification. Never raises on malformed input."""
    if not password or not stored:
        return False
    if len(password.encode("utf-8")) > _MAX_PASSWORD_BYTES:
        return False
    parts = stored.split("$")
    if len(parts) != _SEPARATORS + 1 or parts[0] != _ALGORITHM:
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.urlsafe_b64decode(parts[4].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[5].encode("ascii"))
    except (ValueError, base64.binascii.Error):
        return False
    if n <= 0 or r <= 0 or p <= 0 or n & (n - 1) != 0:
        return False
    try:
        derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                                 dklen=len(expected), maxmem=64 * 1024 * 1024)
    except (ValueError, OSError):  # pragma: no cover - bad params in stored hash
        return False
    return hmac.compare_digest(derived, expected)


def needs_rehash(stored: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R,
                 p: int = SCRYPT_P) -> bool:
    """True when a stored hash uses weaker parameters than the current policy."""
    parts = stored.split("$")
    if len(parts) != _SEPARATORS + 1 or parts[0] != _ALGORITHM:
        return True
    try:
        return (int(parts[1]), int(parts[2]), int(parts[3])) != (n, r, p)
    except ValueError:
        return True


def check_password_strength(password: object, *, field: str = "password",
                            minimum_score: int = 3,
                            context: list[str] | None = None) -> str:
    """Validate a new password and return it unchanged if it passes."""
    text = clean_text(password, field=field, max_len=200, allow_empty=False)
    strength = score_password(text, context=context)
    if strength.score < minimum_score or strength.problems:
        raise ValidationError(
            f"Weak password: {'; '.join(strength.problems) or 'score too low'}",
            field=field,
            user_message="Password too weak. " + " ".join(strength.problems),
        )
    return text


def score_password(password: str, *, context: list[str] | None = None) -> PasswordStrength:
    """Heuristic strength score 0-5 plus human readable problems."""
    problems: list[str] = []
    text = password or ""
    lowered = text.lower()

    if len(text) < PASSWORD_MIN_LENGTH:
        problems.append(f"Use at least {PASSWORD_MIN_LENGTH} characters.")
    if len(text) > 200:
        problems.append("Passwords cannot exceed 200 characters.")
    if lowered in _WEAK_WORDS or re.sub(r"[^a-z0-9]", "", lowered) in _WEAK_WORDS:
        problems.append("That password is too common.")
    if context:
        for word in context:
            token = re.sub(r"\W", "", str(word).lower())
            if len(token) >= 4 and token in lowered:
                problems.append("Do not include your name, username or the clinic name.")
                break
    if text and re.fullmatch(r"(.)\1+", text):
        problems.append("Do not repeat a single character.")
    if text and _is_sequence(text):
        problems.append("Do not use a keyboard or number sequence.")

    score = 0
    if len(text) >= PASSWORD_MIN_LENGTH:
        score += 1
    if len(text) >= 12:
        score += 1
    classes = sum([
        bool(re.search(r"[a-z]", text)),
        bool(re.search(r"[A-Z]", text)),
        bool(re.search(r"\d", text)),
        bool(re.search(r"[^A-Za-z0-9]", text)),
    ])
    score += max(0, classes - 1)
    if len(text) >= 16 and classes >= 3:
        score += 1
    score = max(0, min(5, score))
    if problems:
        score = min(score, 2)

    labels = ["empty", "very weak", "weak", "fair", "strong", "excellent"]
    return PasswordStrength(score=score, label=labels[score], problems=problems)


_SEQUENCES = ("abcdefghijklmnopqrstuvwxyz", "0123456789", "qwertyuiop", "asdfghjkl", "zxcvbnm")


def _is_sequence(text: str) -> bool:
    lowered = text.lower()
    if len(lowered) < 4:
        return False
    for sequence in _SEQUENCES:
        for needle in (sequence, sequence[::-1]):
            if lowered in needle or (len(lowered) <= len(needle) and lowered in needle):
                return True
    return False
