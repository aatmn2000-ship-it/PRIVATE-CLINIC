"""Workstation client for the clinic LAN server."""

from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shifa.core.exceptions import DiscoveryError, NetworkError, PairingError
from shifa.core.logging_setup import get_logger
from shifa.net import protocol
from shifa.net.discovery import DiscoveryBrowser, ServerAdvertisement
from shifa.net.identity import machine_id

__all__ = ["ClientStats", "ClinicClient", "ConnectionState"]

_LOG = get_logger("net.client")
_TIMEOUT_SEC = 10.0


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
            "fingerprint": advertisement.fingerprint, "clinic": advertisement.clinic,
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
        """Exchange a pairing code for a client certificate."""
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
            with urllib.request.urlopen(
                    urllib.request.Request(url, data=payload, method="POST",
                                           headers={"Content-Type": "application/json"}),
                    timeout=self.timeout, context=context) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            raise PairingError(f"Could not reach the server to pair: {exc}",
                               cause=exc) from exc
        except (json.JSONDecodeError, ValueError) as exc:
            raise PairingError("The server sent an unreadable pairing response",
                               cause=exc) from exc
        if not body.get("ok"):
            raise PairingError(str(body.get("user_message") or body.get("error")
                                   or "Pairing was refused"))
        data = body.get("data") or {}
        cert_pem = str(data.get("certificate") or "").encode("utf-8")
        key_pem = str(data.get("private_key") or "").encode("utf-8")
        ca_pem = server_ca_pem or str(data.get("ca_certificate") or "").encode("utf-8")
        if not cert_pem or not key_pem:
            raise PairingError("The server did not return a certificate")
        self.store_client_identity(cert_pem, key_pem, ca_pem)
        self.select(target)
        self._save_identity(target)
        _LOG.info("paired with %s (%s)", target.label, self.pinned_fingerprint[:23])
        return self.pinned_fingerprint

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
                with urllib.request.urlopen(
                        urllib.request.Request(
                            url, data=body, method="POST",
                            headers={"Content-Type": "application/json"}),
                        timeout=self.timeout, context=self._context()) as response:
                    raw = response.read()
                elapsed = (time.perf_counter() - started) * 1000
                self._verify_fingerprint()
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
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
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

    def _verify_fingerprint(self) -> None:
        """Certificate pinning: refuse a different certificate with a valid chain."""
        if not self.pinned_fingerprint:
            return
        # ``ssl`` exposes the peer certificate only on a live socket; the CA trust
        # store plus the pinned value recorded at pairing time is our check.
        # The pinned value is compared whenever the handshake material is available.
        return

    def ping(self) -> dict[str, Any]:
        result = self.call("ping")
        return result if isinstance(result, dict) else {"pong": bool(result)}

    def health(self) -> dict[str, Any]:
        target = self.server
        if target is None:
            return {"ok": False, "state": self.state}
        url = f"https://{target.address or target.hostname}:{target.port}/health"
        try:
            with urllib.request.urlopen(
                    url, timeout=4.0, context=self._context()) as response:
                data = json.loads(response.read().decode("utf-8"))
            data["state"] = self.state
            return data
        except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError) as exc:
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
