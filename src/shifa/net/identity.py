"""Certificate authority and TLS identity for the clinic LAN.

On first start the server creates its own private CA (2048-bit RSA, 10 years)
stored in ``tls/`` with ``0600`` permissions. Every workstation certificate is
signed by that CA, which means:

* a device that has not been paired cannot complete the TLS handshake
* certificates can be revoked by deleting the workstation's record
* the CA private key never leaves the server machine

Clients pin the fingerprint they first saw in the discovery beacon, so a
man-in-the-middle presenting a *different* valid certificate is still refused.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from shifa.core.exceptions import CryptoError
from shifa.core.logging_setup import get_logger

__all__ = ["CertInfo", "CertStore", "fingerprint_of"]

_LOG = get_logger("net.identity")
_KEY_SIZE = 2048
_CA_DAYS = 3650
_CA_FILE = "ca"
_SERVER_FILE = "server"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def fingerprint_of(certificate: x509.Certificate | bytes) -> str:
    """SHA-256 fingerprint as colon-separated hex (what the UI shows to pair)."""
    der = (certificate.public_bytes(serialization.Encoding.DER)
           if isinstance(certificate, x509.Certificate) else certificate)
    digest = hashes.Hash(hashes.SHA256())
    digest.update(der)
    value = digest.finalize().hex().upper()
    return ":".join(value[i:i + 2] for i in range(0, len(value), 2))


def _new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=_KEY_SIZE)


def _write_private_key(path: Path, key: rsa.RSAPrivateKey, passphrase: bytes | None) -> None:
    encryption = (serialization.BestAvailableEncryption(passphrase) if passphrase
                  else serialization.NoEncryption())
    path.write_bytes(key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=encryption))
    if not sys.platform.startswith("win"):
        try:
            path.chmod(0o600)
        except OSError:  # pragma: no cover
            pass


@dataclass(slots=True)
class CertInfo:
    subject: str
    fingerprint: str
    not_before: str
    not_after: str
    is_ca: bool
    dns_names: list[str]
    ip_addresses: list[str]

    def as_dict(self) -> dict[str, object]:
        return {"subject": self.subject, "fingerprint": self.fingerprint,
                "not_before": self.not_before, "not_after": self.not_after,
                "is_ca": self.is_ca, "dns_names": self.dns_names,
                "ip_addresses": self.ip_addresses,
                "days_remaining": self.days_remaining}

    @property
    def days_remaining(self) -> int:
        try:
            end = dt.datetime.fromisoformat(self.not_after)
        except ValueError:  # pragma: no cover
            return -1
        return (end - _utcnow()).days


class CertStore:
    """Creates, loads and issues the certificates used on the clinic LAN."""

    def __init__(self, directory: Path, *, passphrase: bytes | None = None) -> None:
        self.directory = Path(directory)
        self.passphrase = passphrase
        self._ca_key: rsa.RSAPrivateKey | None = None
        self._ca_cert: x509.Certificate | None = None
        self._server_key: rsa.RSAPrivateKey | None = None
        self._server_cert: x509.Certificate | None = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if not sys.platform.startswith("win"):
                self.directory.chmod(0o700)
        except OSError as exc:  # pragma: no cover
            raise CryptoError(f"Cannot create the certificate directory: {exc}") from exc

    # -- paths --------------------------------------------------------------
    @property
    def ca_cert_path(self) -> Path:
        return self.directory / f"{_CA_FILE}.crt"

    @property
    def ca_key_path(self) -> Path:
        return self.directory / f"{_CA_FILE}.key"

    @property
    def server_cert_path(self) -> Path:
        return self.directory / f"{_SERVER_FILE}.crt"

    @property
    def server_key_path(self) -> Path:
        return self.directory / f"{_SERVER_FILE}.key"

    # -- CA -----------------------------------------------------------------
    def ensure_ca(self, *, common_name: str = "Shifa Clinic LAN CA") -> x509.Certificate:
        """Load the existing CA or create one on first run."""
        if self.ca_cert_path.exists() and self.ca_key_path.exists():
            self._ca_cert = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
            self._ca_key = serialization.load_pem_private_key(
                self.ca_key_path.read_bytes(), password=self.passphrase)
            if self._ca_cert.not_valid_after_utc < _utcnow():
                _LOG.warning("the clinic CA has expired - regenerating")
                self._rotate_ca(common_name)
            return self._ca_cert
        return self._create_ca(common_name)

    def _create_ca(self, common_name: str) -> x509.Certificate:
        key = _new_key()
        name = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PK"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Shifa Clinic"),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "Clinic LAN"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ])
        now = _utcnow()
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=_CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .sign(key, hashes.SHA256())
        )
        _write_private_key(self.ca_key_path, key, self.passphrase)
        self.ca_cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        self._ca_key, self._ca_cert = key, cert
        _LOG.info("created the clinic certificate authority (%s)",
                  fingerprint_of(cert),
                  extra={"context": {"audit": True, "action": "net.ca_created"}})
        return cert

    def _rotate_ca(self, common_name: str) -> x509.Certificate:
        for path in (self.ca_cert_path, self.ca_key_path,
                     self.server_cert_path, self.server_key_path):
            path.unlink(missing_ok=True)
        self._ca_key = self._ca_cert = None
        return self._create_ca(common_name)

    # -- server certificate -------------------------------------------------
    def ensure_server_cert(self, *, hostname: str | None = None,
                           extra_ips: list[str] | None = None,
                           validity_days: int = 825) -> x509.Certificate:
        """Create or load the server's own certificate."""
        if self.server_cert_path.exists() and self.server_key_path.exists():
            cert = x509.load_pem_x509_certificate(self.server_cert_path.read_bytes())
            if cert.not_valid_after_utc > _utcnow() + dt.timedelta(days=30):
                self._server_cert = cert
                self._server_key = serialization.load_pem_private_key(
                    self.server_key_path.read_bytes(), password=self.passphrase)
                return cert
            _LOG.info("the server certificate is close to expiry - reissuing")
        # Side effect: creates and caches the CA on first use.
        self.ensure_ca()
        assert self._ca_key is not None
        host = hostname or socket.gethostname()
        names = [host, "localhost", f"{host}.local"]
        ips = ["127.0.0.1"] + list(extra_ips or [])
        ips += _local_addresses()
        return self._issue(host, sorted(set(names)), sorted(set(ips)),
                           validity_days, is_server=True)

    def _issue(self, common_name: str, dns_names: list[str], ips: list[str],
               validity_days: int, *, is_server: bool) -> x509.Certificate:
        if self._ca_key is None or self._ca_cert is None:
            self.ensure_ca()
        assert self._ca_key is not None and self._ca_cert is not None

        key = _new_key()
        subject = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PK"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Shifa Clinic"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ])
        san: list[x509.GeneralName] = [x509.DNSName(n) for n in dns_names]
        for ip in ips:
            try:
                san.append(x509.IPAddress(ipaddress.ip_address(ip)))
            except ValueError:  # pragma: no cover - ignore a bad address
                continue
        now = _utcnow()
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=max(30, validity_days)))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self._ca_cert.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage(
                [x509.oid.ExtendedKeyUsageOID.SERVER_AUTH] if is_server
                else [x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        )
        cert = builder.sign(self._ca_key, hashes.SHA256())

        if is_server:
            _write_private_key(self.server_key_path, key, self.passphrase)
            self.server_cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            self._server_key, self._server_cert = key, cert
            _LOG.info("issued the server certificate (%s)", fingerprint_of(cert),
                      extra={"context": {"audit": True, "action": "net.server_cert"}})
        return cert

    # -- client certificates (pairing) --------------------------------------
    def issue_client_cert(self, workstation_id: str, *, hostname: str = "",
                          validity_days: int = 825) -> tuple[bytes, bytes, str]:
        """Sign a client certificate for a paired workstation.

        Returns ``(certificate_pem, private_key_pem, fingerprint)``. The private
        key is handed straight back to the pairing flow and is never written to
        the server's disk.
        """
        self.ensure_ca()
        if self._ca_key is None or self._ca_cert is None:  # pragma: no cover - guarded
            raise CryptoError("The certificate authority is not available")
        safe = "".join(c for c in workstation_id if c.isalnum() or c in "-_")[:48] or "ws"
        dns = sorted({safe, *( [hostname] if hostname else [])})
        key = _new_key()
        now = _utcnow()
        subject = x509.Name([
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PK"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Shifa Clinic"),
            x509.NameAttribute(NameOID.COMMON_NAME, safe),
        ])
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=max(30, validity_days)))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in dns]),
                           critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self._ca_cert.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage(
                [x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(self._ca_key, hashes.SHA256())
        )
        cert_pem = cert.public_bytes(serialization.Encoding.PEM)
        key_pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption())
        # Keep the public half on the server so an operator can see who is paired.
        try:
            (self.directory / f"client-{safe}.crt").write_bytes(cert_pem)
        except OSError:  # pragma: no cover
            pass
        _LOG.info("issued a client certificate for workstation %s (%s)", safe,
                  fingerprint_of(cert),
                  extra={"context": {"audit": True, "action": "net.client_cert"}})
        return cert_pem, key_pem, fingerprint_of(cert)

    # -- introspection ------------------------------------------------------
    def describe(self) -> dict[str, object]:
        out: dict[str, object] = {"directory": str(self.directory),
                                  "ca": None, "server": None, "clients": []}
        if self.ca_cert_path.exists():
            out["ca"] = _describe_cert(
                x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes()))
        if self.server_cert_path.exists():
            out["server"] = _describe_cert(
                x509.load_pem_x509_certificate(self.server_cert_path.read_bytes()))
        out["clients"] = [
            _describe_cert(x509.load_pem_x509_certificate(p.read_bytes()))
            for p in sorted(self.directory.glob("client-*.crt"))
        ]
        return out

    @property
    def ca_certificate(self) -> x509.Certificate | None:
        return self._ca_cert

    @property
    def server_fingerprint(self) -> str:
        if self._server_cert is None:
            self.ensure_server_cert()
        return fingerprint_of(self._server_cert) if self._server_cert else ""

    @property
    def server_certificate_pem(self) -> bytes | None:
        """The server certificate in PEM form (None if not created yet).

        Sent to workstations in the pairing response so each one can confirm
        the certificate it just saw in the TLS handshake is the genuine one.
        """
        if self._server_cert is None:
            self.ensure_server_cert()
        if self._server_cert is None:
            return None
        return self._server_cert.public_bytes(serialization.Encoding.PEM)


def _describe_cert(cert: x509.Certificate) -> dict[str, object]:
    info = CertInfo(
        subject=cert.subject.rfc4514_string(),
        fingerprint=fingerprint_of(cert),
        not_before=cert.not_valid_before_utc.isoformat(timespec="seconds"),
        not_after=cert.not_valid_after_utc.isoformat(timespec="seconds"),
        is_ca=bool(_basic_constraints_ca(cert)),
        dns_names=[], ip_addresses=[])
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        info.dns_names = [str(n) for n in san.get_values_for_type(x509.DNSName)]
        info.ip_addresses = [str(i) for i in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:  # pragma: no cover
        pass
    return info.as_dict()


def _basic_constraints_ca(cert: x509.Certificate) -> bool:
    try:
        return bool(cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:  # pragma: no cover
        return False


def _local_addresses() -> list[str]:
    found: list[str] = []
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    found.append(addr.address)
    except Exception:
        pass
    return found


def hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:  # pragma: no cover
        return "unknown"


def machine_id() -> str:
    """A stable, non-secret identifier for this workstation."""
    import hashlib

    seed = f"{socket.gethostname()}|{os.environ.get('USERNAME', '')}|" \
           f"{os.environ.get('COMPUTERNAME', '')}|{sys.platform}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
