"""Symmetric encryption for data at rest.

Every sensitive column (``*_enc``) is stored as a single self-describing token::

    v1$<base64 nonce>$<base64 ciphertext+tag>

* AES-256-GCM: authenticated, so tampering is detected rather than decrypted.
* A fresh random 96-bit nonce per value - never reused with the same key.
* ``v1$`` prefix lets the format evolve without breaking existing rows.
* Optional associated data binds a value to its owner (row id), so a valid
  ciphertext copied into another patient's record fails to decrypt.

The key never lives in the database; it comes from :mod:`shifa.security.keyvault`.
"""

from __future__ import annotations

import base64
import os
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from shifa.constants import AES_NONCE_BYTES, KDF_ITERATIONS
from shifa.core.exceptions import CryptoError

__all__ = [
    "KEY_BYTES",
    "FieldCipher",
    "constant_time_equals",
    "derive_key",
    "generate_key",
    "is_encrypted",
    "sha256_hex",
]

KEY_BYTES: Final = 32
_PREFIX: Final = "v1$"
_SEP: Final = "$"


def generate_key() -> bytes:
    """A fresh 256-bit key from the OS CSPRNG."""
    return AESGCM.generate_key(bit_length=256)


def derive_key(passphrase: str, salt: bytes, *, iterations: int = KDF_ITERATIONS) -> bytes:
    """PBKDF2-HMAC-SHA256 key derivation from a human passphrase."""
    if not passphrase:
        raise CryptoError("Cannot derive a key from an empty passphrase")
    if len(salt) < 16:
        raise CryptoError("Key derivation salt must be at least 16 bytes")
    kdf = PBKDF2HMAC(algorithm=SHA256(), length=KEY_BYTES, salt=salt, iterations=iterations)
    return kdf.derive(passphrase.encode("utf-8"))


def sha256_hex(data: bytes | str) -> str:
    import hashlib

    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def constant_time_equals(left: str | bytes, right: str | bytes) -> bool:
    import hmac

    if isinstance(left, str):
        left = left.encode("utf-8")
    if isinstance(right, str):
        right = right.encode("utf-8")
    return hmac.compare_digest(left, right)


def is_encrypted(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_PREFIX)


class FieldCipher:
    """Encrypts and decrypts individual database column values."""

    __slots__ = ("_aes", "_key")

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_BYTES:
            raise CryptoError(f"Key must be {KEY_BYTES} bytes, got {len(key)}")
        self._key = bytes(key)
        self._aes = AESGCM(self._key)

    # -- public API ---------------------------------------------------------
    def encrypt(self, plaintext: str | None, *, associated: str | int | None = None) -> str | None:
        """Encrypt a string. ``None`` and empty strings pass through unchanged."""
        if plaintext is None:
            return None
        text = str(plaintext)
        if text == "":
            return ""
        nonce = os.urandom(AES_NONCE_BYTES)
        aad = self._aad(associated)
        try:
            sealed = self._aes.encrypt(nonce, text.encode("utf-8"), aad)
        except Exception as exc:
            raise CryptoError("Encryption failed", cause=exc) from exc
        return (_PREFIX
                + base64.urlsafe_b64encode(nonce).decode("ascii")
                + _SEP
                + base64.urlsafe_b64encode(sealed).decode("ascii"))

    def decrypt(self, token: str | None, *, associated: str | int | None = None) -> str | None:
        """Decrypt a token produced by :meth:`encrypt`.

        Values that are not tokens are returned untouched so the system keeps
        working on a database that predates encryption being switched on.
        """
        if token is None or token == "":
            return None
        if not token.startswith(_PREFIX):
            return token
        try:
            _, nonce_b64, sealed_b64 = token.split(_SEP, 2)
            nonce = base64.urlsafe_b64decode(nonce_b64.encode("ascii"))
            sealed = base64.urlsafe_b64decode(sealed_b64.encode("ascii"))
        except (ValueError, base64.binascii.Error) as exc:
            raise CryptoError("Stored value is not a valid encrypted token", cause=exc) from exc
        if len(nonce) != AES_NONCE_BYTES:
            raise CryptoError("Encrypted value has a malformed nonce")
        try:
            plaintext = self._aes.decrypt(nonce, sealed, self._aad(associated))
        except InvalidTag as exc:
            raise CryptoError(
                "Encrypted value failed its integrity check",
                user_message="A record could not be decrypted (it may have been altered "
                             "outside the application). See the log for details.",
                cause=exc,
            ) from exc
        return plaintext.decode("utf-8")

    def encrypt_many(self, values: dict[str, str | None], *,
                     associated: str | int | None = None) -> dict[str, str | None]:
        return {k: self.encrypt(v, associated=associated) for k, v in values.items()}

    def decrypt_many(self, values: dict[str, str | None], *,
                     associated: str | int | None = None) -> dict[str, str | None]:
        return {k: self.decrypt(v, associated=associated) for k, v in values.items()}

    # -- introspection ------------------------------------------------------
    @property
    def fingerprint(self) -> str:
        """Short, non-reversible identifier for the active key (for logs/UI)."""
        return sha256_hex(self._key)[:12]

    @staticmethod
    def _aad(associated: str | int | None) -> bytes | None:
        if associated is None:
            return None
        return f"shifa:v1:{associated}".encode()

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"FieldCipher(key={self.fingerprint})"
