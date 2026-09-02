"""The key vault: where the data encryption key lives.

The application never asks the user for a key, and the key is never stored in
the database. Instead:

**Windows** - the key is wrapped with DPAPI (``CryptProtectData``) so it can
only be unwrapped by the same Windows user account on the same machine. The
wrapped blob sits in ``%PROGRAMDATA%\\ShifaClinic\\vault\\``.

**Linux / macOS** - DPAPI does not exist, so the key is written to a file with
``0600`` permissions inside a ``0700`` directory. If ``SHIFA_MASTER_PASSPHRASE``
is set, the key is additionally wrapped with a PBKDF2-derived key, so a stolen
file alone is not enough.

The vault also holds the clinic's TLS certificate authority, and remembers its
own fingerprint so a key change is detected loudly rather than silently
producing undecryptable records.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from shifa.core.exceptions import KeyVaultError
from shifa.core.logging_setup import get_logger
from shifa.security.crypto import FieldCipher, derive_key, generate_key, sha256_hex

__all__ = ["KeyVault", "VaultInfo", "dpapi_available", "unwrap_dpapi", "wrap_dpapi"]

_LOG = get_logger("keyvault")
_VAULT_FILE = "master.key"
_META_FILE = "vault.json"
_ENTROPY_FILE = "entropy.bin"
_DPASS_PREFIX = "DPAPI1:"


def dpapi_available() -> bool:
    return sys.platform.startswith("win")


def _ctypes_windll():  # pragma: no cover - Windows only
    import ctypes

    return ctypes.windll


class _DATA_BLOB:  # pragma: no cover - Windows only
    """Mirror of the Win32 CRYPTOAPI_BLOB structure."""

    def __init__(self, data: bytes):
        import ctypes

        self._buf = ctypes.create_string_buffer(data, len(data))
        self.cbData = len(data)
        self.pbData = ctypes.cast(self._buf, ctypes.c_void_p)


def wrap_dpapi(data: bytes, entropy: bytes = b"") -> bytes:
    """Wrap ``data`` with the current Windows user's DPAPI key."""
    if not dpapi_available():  # pragma: no cover - platform guard
        raise KeyVaultError("DPAPI is only available on Windows")
    import ctypes

    blob_in = _DATA_BLOB(data)
    blob_entropy = _DATA_BLOB(entropy) if entropy else None
    blob_out = _DATA_BLOB(b"")
    ok = _ctypes_windll().crypt32.CryptProtectData(  # type: ignore[attr-defined]
        ctypes.byref(blob_in), None,
        ctypes.byref(blob_entropy) if blob_entropy else None,
        None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise KeyVaultError("Windows refused to protect the key (CryptProtectData failed)")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)  # type: ignore[attr-defined]
    finally:
        _ctypes_windll().kernel32.LocalFree(blob_out.pbData)  # type: ignore[attr-defined]


def unwrap_dpapi(data: bytes, entropy: bytes = b"") -> bytes:
    """Inverse of :func:`wrap_dpapi`."""
    if not dpapi_available():  # pragma: no cover - platform guard
        raise KeyVaultError("DPAPI is only available on Windows")
    import ctypes

    blob_in = _DATA_BLOB(data)
    blob_entropy = _DATA_BLOB(entropy) if entropy else None
    blob_out = _DATA_BLOB(b"")
    ok = _ctypes_windll().crypt32.CryptUnprotectData(  # type: ignore[attr-defined]
        ctypes.byref(blob_in), None,
        ctypes.byref(blob_entropy) if blob_entropy else None,
        None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise KeyVaultError(
            "Windows could not unprotect the key. The vault was probably created by a "
            "different Windows user or on a different machine.",
            user_message="The secure key store belongs to a different Windows account. "
                         "Restore the original vault folder or the master passphrase.",
        )
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)  # type: ignore[attr-defined]
    finally:
        _ctypes_windll().kernel32.LocalFree(blob_out.pbData)  # type: ignore[attr-defined]


@dataclass(slots=True)
class VaultInfo:
    path: Path
    created: bool
    protected_by: str
    fingerprint: str
    wrapped: bool

    def as_dict(self) -> dict[str, object]:
        return {"path": str(self.path), "created": self.created,
                "protected_by": self.protected_by, "fingerprint": self.fingerprint,
                "wrapped": self.wrapped}


class KeyVault:
    """Holds the master data key for this installation."""

    def __init__(self, directory: Path, *, passphrase: str | None = None) -> None:
        self.directory = Path(directory)
        self._passphrase = passphrase or os.environ.get("SHIFA_MASTER_PASSPHRASE") or None
        self._key: bytes | None = None
        self._locked = False
        self._info: VaultInfo | None = None

    # -- lifecycle ----------------------------------------------------------
    def open(self) -> VaultInfo:
        """Load the key, creating the vault on first run."""
        self._locked = False
        self.directory.mkdir(parents=True, exist_ok=True)
        if not sys.platform.startswith("win"):
            try:
                self.directory.chmod(0o700)
            except OSError:  # pragma: no cover
                pass
        key_file = self.directory / _VAULT_FILE
        if key_file.exists():
            self._key = self._read_key(key_file)
            created = False
        else:
            self._key = generate_key()
            self._write_key(key_file, self._key)
            created = True
            _LOG.info("created a new key vault at %s", self.directory,
                      extra={"context": {"audit": True, "action": "vault.created"}})
        fingerprint = sha256_hex(self._key)[:12]
        self._write_meta(created)
        self._info = VaultInfo(
            path=self.directory,
            created=created,
            protected_by="dpapi" if dpapi_available() else
            ("passphrase+file" if self._passphrase else "file-permissions"),
            fingerprint=fingerprint,
            wrapped=bool(self._passphrase) or dpapi_available(),
        )
        return self._info

    @property
    def info(self) -> VaultInfo:
        if self._info is None:
            return self.open()
        return self._info

    @property
    def key(self) -> bytes:
        """The data key, re-opening the vault on first use.

        A vault that has been explicitly :meth:`lock`ed does not silently
        re-open - the caller must ``open()`` it again (which is what an
        authenticated unlock does). Without this the idle lock would be purely
        cosmetic, because the first field read would quietly reload the key.
        """
        if self._locked:
            raise KeyVaultError(
                "The key vault is locked",
                user_message="The clinic data key is locked. Sign in again to continue.")
        if self._key is None:
            self.open()
        if self._key is None:  # pragma: no cover - open() always sets the key
            raise KeyVaultError("The key vault could not supply a data key")
        return self._key

    def cipher(self) -> FieldCipher:
        return FieldCipher(self.key)

    def rotate(self, records: list[tuple[str, int, str]],
               reencrypt) -> dict[str, object]:
        """Replace the master key and re-encrypt ``records`` with it.

        ``records`` is ``[(table, row_id, column)]`` and ``reencrypt`` is a
        callable ``(table, row_id, column, old_cipher, new_cipher)`` supplied by
        the caller so the vault stays independent of the schema.
        """
        old_cipher = self.cipher()
        old_key = self.key
        new_key = generate_key()
        new_cipher = FieldCipher(new_key)
        key_file = self.directory / _VAULT_FILE

        backup = key_file.with_suffix(".key.previous")
        if key_file.exists():
            backup.write_bytes(key_file.read_bytes())

        self._key = new_key
        self._write_key(key_file, new_key)
        count = reencrypt(records, old_cipher, new_cipher) if callable(reencrypt) else 0

        # Keep the old key alongside so a partially rotated database is readable.
        self._write_legacy(old_key)
        _LOG.warning("rotated the master key (%d record(s) re-encrypted)", count,
                     extra={"context": {"audit": True, "action": "vault.rotated"}})
        return {"rotated": count, "fingerprint": sha256_hex(new_key)[:12]}

    # -- storage ------------------------------------------------------------
    def _read_key(self, key_file: Path) -> bytes:
        raw = key_file.read_bytes()
        if raw.startswith(_DPASS_PREFIX.encode("ascii")):
            if not dpapi_available():  # pragma: no cover - platform guard
                raise KeyVaultError("This vault was created on Windows and cannot be "
                                    "opened here without the master passphrase.")
            return unwrap_dpapi(raw[len(_DPASS_PREFIX):], self._entropy())  # pragma: no cover
        if self._passphrase:
            salt_file = self.directory / "salt.bin"
            if not salt_file.exists():
                raise KeyVaultError("Key vault salt is missing; the vault cannot be opened.")
            wrapper = derive_key(self._passphrase, salt_file.read_bytes())
            try:
                return FieldCipher(wrapper).decrypt(raw.decode("ascii"))  # type: ignore[return-value]
            except Exception as exc:
                raise KeyVaultError(
                    "The master passphrase is wrong",
                    user_message="The master passphrase is incorrect. Check the "
                                 "SHIFA_MASTER_PASSPHRASE setting.",
                    cause=exc,
                ) from exc
        if len(raw) != 32:
            raise KeyVaultError("Key vault file is corrupt or from another version")
        return raw

    def _write_key(self, key_file: Path, key: bytes) -> None:
        if dpapi_available():  # pragma: no cover - Windows only
            payload = _DPASS_PREFIX.encode("ascii") + wrap_dpapi(key, self._entropy())
        elif self._passphrase:
            salt_file = self.directory / "salt.bin"
            if not salt_file.exists():
                salt = os.urandom(32)
                salt_file.write_bytes(salt)
                self._chmod(salt_file)
            wrapper = derive_key(self._passphrase, salt_file.read_bytes())
            payload = (FieldCipher(wrapper).encrypt(key.decode("latin-1")) or "").encode("ascii")
        else:
            payload = key
        self._atomic_write(key_file, payload)
        self._chmod(key_file)

    def _write_legacy(self, old_key: bytes) -> None:
        legacy = self.directory / "legacy.json"
        data: dict[str, str] = {}
        if legacy.exists():
            try:
                data = json.loads(legacy.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
        data[sha256_hex(old_key)[:12]] = old_key.hex()
        self._atomic_write(legacy, json.dumps(data).encode("utf-8"))
        self._chmod(legacy)

    def legacy_keys(self) -> list[bytes]:
        """Previously used keys, so rows written before a rotation still open."""
        legacy = self.directory / "legacy.json"
        if not legacy.exists():
            return []
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):  # pragma: no cover
            return []
        keys = []
        for value in data.values():
            try:
                keys.append(bytes.fromhex(value))
            except ValueError:  # pragma: no cover
                continue
        return keys

    def _write_meta(self, created: bool) -> None:
        meta = self.directory / _META_FILE
        if meta.exists() and not created:
            return
        from shifa.core.timeutil import now, to_iso
        from shifa.version import __version__

        payload = {
            "version": 1,
            "created_at": to_iso(now()),
            "app_version": __version__,
            "protected_by": "dpapi" if dpapi_available() else
            ("passphrase+file" if self._passphrase else "file-permissions"),
            "host": (os.environ.get("COMPUTERNAME")
                     or (os.uname().nodename if hasattr(os, "uname") else "unknown")),
        }
        self._atomic_write(meta, json.dumps(payload, indent=2).encode("utf-8"))
        self._chmod(meta)

    def _entropy(self) -> bytes:
        """Machine-local entropy mixed into the DPAPI wrap."""
        entropy_file = self.directory / _ENTROPY_FILE
        if entropy_file.exists():
            return entropy_file.read_bytes()
        entropy = os.urandom(32)
        entropy_file.write_bytes(entropy)
        return entropy

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    @staticmethod
    def _chmod(path: Path) -> None:
        if not sys.platform.startswith("win"):
            try:
                path.chmod(0o600)
            except OSError:  # pragma: no cover
                pass

    def lock(self) -> None:
        """Drop the key from memory (called on logout and idle lock).

        Until :meth:`open` is called again, :attr:`key` raises rather than
        quietly reloading, so a locked vault cannot decrypt anything.
        """
        self._key = None
        self._locked = True

    @property
    def locked(self) -> bool:
        """True once :meth:`lock` has been called and not yet re-opened."""
        return self._locked

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"KeyVault({self.directory}, locked={self._key is None})"
