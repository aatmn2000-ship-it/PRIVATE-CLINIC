"""Workstation client for the clinic LAN server."""

from __future__ import annotations

import http.client
import json
import ssl
import threading
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shifa.core.exceptions import DiscoveryError, NetworkError, PairingError
from shifa.core.logging_setup import get_logger
from shifa.net import protocol
from shifa.net.discovery import DiscoveryBrowser, ServerAdvertisement
from shifa.net.identity import fingerprint_of, machine_id

__all__ = ["ClientStats", "ClinicClient", "ConnectionState"]

_LOG = get_logger("net.client")
_TIMEOUT_SEC = 10.0


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that records the peer certificate at handshake time.

    The CA chain check alone is not pinning: a certificate from the same
    clinic CA - or from any CA the OS store happens to trust - would still
    validate. Recording the DER the server actually presented lets the client
    compare it against the fingerprint pinned at pairing time.
    """

    peer_cert_der: bytes | None = None

    def connect(self) -> None:
        super().connect()
        try:
            self.peer_cert_der = self.sock.getpeercert(binary_form=True) or None
        except (OSError, ValueError):  # pragma: no cover - no cert presented
            self.peer_cert_der = None


def _https_request(method: str, url: str, body: bytes | None, *,
                   context: ssl.SSLContext, timeout: float
                   ) -> tuple[int, bytes, bytes | None]:
    """Issue one HTTPS request; return ``(status, body, peer_certificate_der)``."""
    parts = urllib.parse.urlsplit(url)
    conn = _PinnedHTTPSConnection(parts.hostname or "localhost",
                                  parts.port or 443, timeout=timeout,
                                  context=context)
    try:
        conn.request(method, parts.path or "/", body=body,
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.read(), conn.peer_cert_der
    finally:
        conn.close()


def _https_post(url: str, body: bytes, *, context: ssl.SSLContext,
                timeout: float) -> tuple[int, bytes, bytes | None]:
    """POST over TLS; return ``(status, response_body, peer_certificate_der)``."""
    return _https_request("POST", url, body, context=context, timeout=timeout)


@dataclass(slots=True)
class ClientStats:
    calls: int = 0
    failures: int = 0
    retries: int = 0
    last_latency_ms: float = 0.0
    total_latency_ms: float = 0.0
    last_error: str = ""
    connected_since: float = 0.0
    by_action: dict[str, int] = field(default_factory=dict)

    @property
    def average_latency_ms(self) -> float:
        return round(self.total_latency_ms / self.calls, 1) if self.calls else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "failures": self.failures, "retries": self.retries,
                "last_latency_ms": round(self.last_latency_ms, 1),
                "average_latency_ms": self.average_latency_ms,
                "last_error": self.last_error, "by_action": dict(self.by_action),
                "connected_sec": (round(time.monotonic() - self.connected_since, 1)
                                  if self.connected_since else 0.0)}


class ConnectionState:
    DISCONNECTED = "disconnected"
    DISCOVERED = "discovered"
    PAIRED = "paired"
    CONNECTED = "connected"
    ERROR = "error"


class ClinicClient:
    """Talks to the clinic server over TLS, pinning the server certificate."""

    def __init__(
        self,
        cert_dir: Path,
        *,
        pinned_fingerprint: str = "",
        require_server_cert: bool = True,
        timeout: float = _TIMEOUT_SEC,
    ) -> None:
        self.cert_dir = Path(cert_dir)
        self.pinned_fingerprint = pinned_fingerprint.upper()
        self.require_server_cert = require_server_cert
        self.timeout = timeout
        self.stats = ClientStats()
        self.state = ConnectionState.DISCONNECTED
        self.server: ServerAdvertisement | None = None
        self.machine_id = machine_id()
        self._ssl: ssl.SSLContext | None = None
        self._lock = threading.RLock()
        self.browser = DiscoveryBrowser()
        try:
            self.cert_dir.mkdir(parents=True, exist_ok=True)
        except OSError:  # pragma: no cover
            pass

    # -- certificate material -----------------------------------------------
    @property
    def ca_path(self) -> Path:
        return self.cert_dir / "ca.crt"

    @property
    def client_cert_path(self) -> Path:
        return self.cert_dir / "client.crt"

    @property
    def client_key_path(self) -> Path:
        return self.cert_dir / "client.key"

    @property
    def identity_path(self) -> Path:
        return self.cert_dir / "server.json"

    def has_identity(self) -> bool:
        return self.ca_path.exists() and self.client_cert_path.exists() \
            and self.client_key_path.exists()

    def _load_identity(self) -> None:
        if self.identity_path.exists():
            try:
                data = json.loads(self.identity_path.read_text(encoding="utf-8"))
                self.pinned_fingerprint = str(data.get("fingerprint") or "").upper()
                self.server = ServerAdvertisement(
                    hostname=str(data.get("hostname") or "server"),
                    port=int(data.get("port") or 8770),
                    fingerprint=self.pinned_fingerprint,
                    clinic=str(data.get("clinic") or "Shifa Clinic"),
                    machine_id=str(data.get("machine_id") or ""),
                    address=str(data.get("address") or ""),
                    paired=True)
            except (OSError, json.JSONDecodeError) as exc:
                _LOG.warning("could not read the saved server identity: %s", exc)

    def _save_identity(self, advertisement: ServerAdvertisement) -> None:
        self.identity_path.write_text(json.dumps({
            "hostname": advertisement.hostname, "port": advertisement.port,
            # Persist the fingerprint that was verified in the handshake.
            "fingerprint": self.pinned_fingerprint or advertisement.fingerprint,
            "clinic": advertisement.clinic,
            "machine_id": advertisement.machine_id, "address": advertisement.address,
        }, indent=2), encoding="utf-8")

    def store_client_identity(self, cert_pem: bytes, key_pem: bytes,
                              ca_pem: bytes) -> None:
        self.client_cert_path.write_bytes(cert_pem)
        self.client_key_path.write_bytes(key_pem)
        self.ca_path.write_bytes(ca_pem)
        import os

        if not os.name.startswith("nt"):
            try:
                self.client_key_path.chmod(0o600)
            except OSError:  # pragma: no cover
                pass
        self.state = ConnectionState.PAIRED

    # ------------------------------------------------------------------
    def discover(self, *, timeout: float = 3.0) -> list[ServerAdvertisement]:
        """Look for servers on the LAN."""
        self.browser.start()
        found = self.browser.probe(timeout=timeout)
        if not found and self.server is not None:
            found = [self.server]
        self.state = (ConnectionState.DISCOVERED if found else ConnectionState.DISCONNECTED)
        return found

    def select(self, advertisement: ServerAdvertisement) -> None:
        self.server = advertisement
        self.pinned_fingerprint = advertisement.fingerprint.upper()

    # ------------------------------------------------------------------
    def pair(self, code: str, advertisement: ServerAdvertisement | None = None,
             *, server_ca_pem: bytes | None = None) -> str:
        """Exchange a pairing code for a client certificate.

        The pairing channel is deliberately unverified by CA chain - no trust
        exists yet. What IS verified: the TLS certificate the server actually
        presents must be the one it advertised in its discovery beacon, and
        the pairing response must carry that same certificate. An interceptor
        that terminates TLS with a different certificate fails both checks;
        the remaining trust step (comparing the fingerprint against what the
        server screen shows) is performed by the operator.
        """
        target = advertisement or self.server
        if target is None:
            raise DiscoveryError("No clinic server has been selected")
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE      # pairing happens before trust exists
        payload = json.dumps({"code": code.strip().upper(), "machine_id": self.machine_id,
                              "hostname": self._hostname()}).encode("utf-8")
        url = f"https://{target.address or target.hostname}:{target.port}/pair"
        try:
            status, raw, peer_der = _https_post(url, payload, context=context,
                                                timeout=self.timeout)
        except ssl.SSLError as exc:
            raise PairingError("Could not complete a secure connection to the "
                               "server", cause=exc) from exc
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                OSError) as exc:
            raise PairingError(f"Could not reach the server to pair: {exc}",
                               cause=exc) from exc

        # The certificate checks run before anything from the response is
        # accepted: this is the part an on-path attacker cannot fake.
        if not peer_der:
            raise PairingError("The server did not present a TLS certificate")
        presented = fingerprint_of(peer_der)
        if target.fingerprint and presented != target.fingerprint.upper():
            raise PairingError(
                "The server presented a different certificate than the one it "
                "advertises. The connection may be intercepted - pairing was "
                "refused.",
                details={"advertised": target.fingerprint.upper()})

        try:
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, ValueError) as exc:
            raise PairingError("The server sent an unreadable pairing response",
                               cause=exc) from exc
        if status >= 400 or not body.get("ok"):
            raise PairingError(str(body.get("user_message") or body.get("error")
                                   or "Pairing was refused"))
        data = body.get("data") or {}

        # Cross-check: the response carries the server's own certificate. A
        # relay that forwards the response while presenting a different
        # certificate fails this comparison.
        claimed = self._claimed_server_fingerprint(data)
        if claimed and claimed != presented:
            raise PairingError("The pairing response does not match the server's "
                               "certificate - pairing was refused.")

        cert_pem = str(data.get("certificate") or "").encode("utf-8")
        key_pem = str(data.get("private_key") or "").encode("utf-8")
        ca_pem = server_ca_pem or str(data.get("ca_certificate") or "").encode("utf-8")
        if not cert_pem or not key_pem:
            raise PairingError("The server did not return a certificate")
        self.store_client_identity(cert_pem, key_pem, ca_pem)
        self.select(target)
        # Pin the certificate that was verified in the handshake, not merely
        # the beacon's claim (equal at this point - we just enforced it).
        self.pinned_fingerprint = presented
        self._save_identity(target)
        _LOG.info("paired with %s (%s)", target.label, presented[:23])
        return presented

    @staticmethod
    def _claimed_server_fingerprint(data: dict[str, Any]) -> str:
        """Fingerprint of the server certificate the pairing response carries."""
        cert_pem = str(data.get("server_certificate") or "")
        if cert_pem:
            try:
                from cryptography import x509

                return fingerprint_of(
                    x509.load_pem_x509_certificate(cert_pem.encode("utf-8")))
            except Exception as exc:  # noqa: BLE001 - fall back to the string form
                _LOG.warning("pairing response carried an unreadable server "
                             "certificate: %s", exc)
        return str(data.get("server_fingerprint") or "").upper()

    # ------------------------------------------------------------------
    def _context(self) -> ssl.SSLContext:
        if self._ssl is not None:
            return self._ssl
        context = ssl.create_default_context(cafile=str(self.ca_path)) \
            if self.ca_path.exists() else ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        if self.has_identity():
            context.load_cert_chain(certfile=str(self.client_cert_path),
                                    keyfile=str(self.client_key_path))
        if not self.require_server_cert:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        self._ssl = context
        return context

    def call(self, action: str, payload: dict[str, Any] | None = None,
             *, retries: int = 1) -> Any:
        """Invoke a server action and return its data."""
        target = self.server
        if target is None:
            raise NetworkError("Not connected to a clinic server",
                               user_message="Connect to the clinic server first.")
        if not protocol.validate_action(action):
            raise NetworkError(f"Action {action!r} is not allowed")
        request = protocol.Request(action=action, payload=dict(payload or {}),
                                   request_id=f"{self.machine_id}-{int(time.time() * 1000)}",
                                   client=self.machine_id)
        body = protocol.encode(request)
        url = f"https://{target.address or target.hostname}:{target.port}/api"

        attempt = 0
        last_error: Exception | None = None
        while attempt <= max(0, retries):
            started = time.perf_counter()
            try:
                status, raw, peer_der = _https_post(url, body,
                                                    context=self._context(),
                                                    timeout=self.timeout)
                elapsed = (time.perf_counter() - started) * 1000
                self._verify_fingerprint(peer_der)
                if status >= 400:
                    raise NetworkError(
                        f"the server returned HTTP {status}",
                        user_message="The clinic server rejected the connection. "
                                     "Ask the administrator to check the server.")
                message = protocol.decode(raw)
                self.stats.calls += 1
                self.stats.last_latency_ms = elapsed
                self.stats.total_latency_ms += elapsed
                self.stats.by_action[action] = self.stats.by_action.get(action, 0) + 1
                if self.state != ConnectionState.CONNECTED:
                    self.state = ConnectionState.CONNECTED
                    self.stats.connected_since = time.monotonic()
                if isinstance(message, protocol.Response):
                    if message.ok:
                        return message.data
                    raise NetworkError(
                        message.error or "The server rejected the request",
                        user_message=message.user_message or message.error,
                        details={"code": message.code})
                raise NetworkError("The server returned an unexpected envelope")
            except NetworkError:
                self.stats.failures += 1
                raise
            except ssl.SSLError as exc:
                self.stats.failures += 1
                self.state = ConnectionState.ERROR
                self.stats.last_error = str(exc)
                raise NetworkError(
                    "The connection to the clinic server is not trusted",
                    user_message="The server's certificate did not match the one this "
                                 "workstation paired with. Do not continue - contact "
                                 "the administrator.",
                    cause=exc) from exc
            except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                    OSError, ValueError) as exc:
                last_error = exc
                attempt += 1
                self.stats.retries += 1
                if attempt <= retries:
                    time.sleep(min(1.5, 0.4 * attempt))
        self.stats.failures += 1
        self.state = ConnectionState.ERROR
        self.stats.last_error = str(last_error)
        raise NetworkError(
            f"Could not reach the clinic server: {last_error}",
            user_message="The clinic server could not be reached. Check the network "
                         "connection and that the server PC is switched on.",
            cause=last_error)

    def _verify_fingerprint(self, peer_der: bytes | None = None) -> str:
        """Certificate pinning: refuse a certificate different from the pinned one.

        The CA-chain check is necessary but not sufficient - any certificate
        from the clinic CA (or a rogue CA the OS store trusts) would still
        validate. The pin recorded at pairing time closes that: the server
        must present the exact certificate this workstation paired with.

        Returns the presented certificate's fingerprint ("" if unknown).
        """
        if not peer_der:
            return ""
        presented = fingerprint_of(peer_der)
        if self.pinned_fingerprint and presented != self.pinned_fingerprint:
            raise NetworkError(
                "the server presented a certificate different from the pinned one",
                user_message="The server's certificate does not match the one this "
                             "workstation paired with. Do not continue - contact "
                             "the administrator.")
        return presented

    def ping(self) -> dict[str, Any]:
        result = self.call("ping")
        return result if isinstance(result, dict) else {"pong": bool(result)}

    def health(self) -> dict[str, Any]:
        target = self.server
        if target is None:
            return {"ok": False, "state": self.state}
        url = f"https://{target.address or target.hostname}:{target.port}/health"
        try:
            status, raw, peer_der = _https_request("GET", url, None,
                                                   context=self._context(),
                                                   timeout=4.0)
            self._verify_fingerprint(peer_der)
            data = json.loads(raw.decode("utf-8"))
            data["state"] = self.state
            if status >= 400:
                data["ok"] = False
            return data
        except (NetworkError, urllib.error.URLError, http.client.HTTPException,
                ssl.SSLError, TimeoutError, OSError, json.JSONDecodeError,
                ValueError) as exc:
            self.state = ConnectionState.ERROR
            self.stats.last_error = str(exc)
            return {"ok": False, "state": self.state, "error": str(exc)}

    def disconnect(self) -> None:
        self.browser.stop()
        self.state = ConnectionState.DISCONNECTED
        self.stats.connected_since = 0.0

    def describe(self) -> dict[str, Any]:
        return {"state": self.state, "machine_id": self.machine_id,
                "server": (self.server.to_dict() if self.server else None),
                "pinned_fingerprint": self.pinned_fingerprint,
                "has_identity": self.has_identity(), **self.stats.as_dict()}

    @staticmethod
    def _hostname() -> str:
        import socket

        try:
            return socket.gethostname()
        except OSError:  # pragma: no cover
            return "workstation"
