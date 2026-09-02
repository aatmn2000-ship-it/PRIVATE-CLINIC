"""LAN auto-discovery.

Two mechanisms, both on one UDP port, so a workstation finds the server without
any configuration:

1. **Multicast beacon** - the server periodically sends a signed announcement
   to ``239.255.77.88``. Clients that join the group hear it immediately.
2. **Broadcast probe** - a client that has heard nothing can shout
   ``SHIFADSC1?WHO`` at the subnet broadcast address; a server answers
   directly. This covers routers and VLANs where multicast is filtered.

Every datagram starts with the magic prefix and carries a small JSON document.
Anything that does not parse is dropped silently - discovery must never become
a way to crash the application from the network.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from shifa.constants import (
    DEFAULT_DISCOVERY_PORT,
    DEFAULT_NET_PORT,
    DISCOVERY_BEACON_INTERVAL_SEC,
    DISCOVERY_MAGIC,
    DISCOVERY_MULTICAST_GROUP,
)
from shifa.core.logging_setup import get_logger
from shifa.net.identity import machine_id

__all__ = [
    "ANSWER",
    "PROBE",
    "DiscoveryBroadcaster",
    "DiscoveryBrowser",
    "ServerAdvertisement",
]

_LOG = get_logger("net.discovery")
PROBE = b"?WHO"
ANSWER = b"!HERE"
_MAX_DATAGRAM = 2048
_STALE_AFTER_SEC = 30.0


@dataclass(slots=True)
class ServerAdvertisement:
    """What a server tells the LAN about itself."""

    hostname: str
    port: int
    fingerprint: str
    clinic: str = "Shifa Clinic"
    machine_id: str = ""
    version: str = ""
    schema_version: int = 0
    paired: bool = False
    seen_at: float = field(default_factory=time.monotonic)
    address: str = ""

    @property
    def age_sec(self) -> float:
        return time.monotonic() - self.seen_at

    @property
    def is_stale(self) -> bool:
        return self.age_sec > _STALE_AFTER_SEC

    @property
    def label(self) -> str:
        return f"{self.clinic} @ {self.hostname} ({self.address}:{self.port})"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_payload(cls, payload: dict[str, Any], address: str) -> ServerAdvertisement:
        return cls(
            hostname=str(payload.get("hostname") or "unknown"),
            port=int(payload.get("port") or DEFAULT_NET_PORT),
            fingerprint=str(payload.get("fingerprint") or ""),
            clinic=str(payload.get("clinic") or "Shifa Clinic"),
            machine_id=str(payload.get("machine_id") or ""),
            version=str(payload.get("version") or ""),
            schema_version=int(payload.get("schema_version") or 0),
            paired=bool(payload.get("paired")),
            address=address,
        )


def _pack(payload: dict[str, Any]) -> bytes:
    return DISCOVERY_MAGIC + json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _unpack(data: bytes) -> dict[str, Any] | None:
    if not data.startswith(DISCOVERY_MAGIC):
        return None
    try:
        payload = json.loads(data[len(DISCOVERY_MAGIC):].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def local_addresses() -> list[str]:
    """Every non-loopback IPv4 address on this machine."""
    found: list[str] = []
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                    found.append(addr.address)
    except Exception:
        pass
    if not found:
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(("8.8.8.8", 53))
                found.append(probe.getsockname()[0])
            finally:
                probe.close()
        except OSError:
            pass
    return found


class DiscoveryBroadcaster:
    """Server side: announce presence on the LAN."""

    def __init__(
        self,
        advertisement: ServerAdvertisement,
        *,
        port: int = DEFAULT_DISCOVERY_PORT,
        interface: str = "",
        interval_sec: float = DISCOVERY_BEACON_INTERVAL_SEC,
        enabled: bool = True,
    ) -> None:
        self.advertisement = advertisement
        self.port = port
        self.interface = interface
        self.interval_sec = max(1.0, interval_sec)
        self.enabled = enabled
        self._socket: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._stats = {"beacons": 0, "answers": 0, "errors": 0}

    # ------------------------------------------------------------------
    def start(self) -> bool:
        if not self.enabled or self._thread is not None:
            return False
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            if self.interface:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                socket.inet_aton(self.interface))
            sock.bind(("", self.port))
            sock.settimeout(1.0)
        except OSError as exc:
            _LOG.warning("discovery could not bind UDP port %d: %s", self.port, exc)
            self._stats["errors"] += 1
            return False
        self._socket = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="shifa-discovery",
                                        daemon=True)
        self._thread.start()
        _LOG.info("discovery broadcaster started on port %d (group %s)",
                  self.port, DISCOVERY_MULTICAST_GROUP)
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:  # pragma: no cover
                pass
            self._socket = None
        _LOG.info("discovery broadcaster stopped")

    def update(self, **changes: Any) -> None:
        for key, value in changes.items():
            if hasattr(self.advertisement, key):
                setattr(self.advertisement, key, value)

    def _loop(self) -> None:
        assert self._socket is not None
        last_beacon = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_beacon >= self.interval_sec:
                self._beacon()
                last_beacon = now
            try:
                data, addr = self._socket.recvfrom(_MAX_DATAGRAM)
            except TimeoutError:
                continue
            except OSError as exc:
                if self._stop.is_set():
                    break
                _LOG.debug("discovery recv failed: %s", exc)
                self._stats["errors"] += 1
                continue
            if data[:len(DISCOVERY_MAGIC)] != DISCOVERY_MAGIC:
                continue
            if data[len(DISCOVERY_MAGIC):len(DISCOVERY_MAGIC) + len(PROBE)] == PROBE:
                self._reply(addr)

    def _beacon(self) -> None:
        payload = _pack(self.advertisement.to_dict())
        targets = [(DISCOVERY_MULTICAST_GROUP, self.port)]
        for address in local_addresses():
            parts = address.split(".")
            if len(parts) == 4:
                targets.append((".".join([*parts[:3], "255"]), self.port))
        for target in targets:
            try:
                assert self._socket is not None
                self._socket.sendto(payload, target)
                self._stats["beacons"] += 1
            except OSError:
                # A missing multicast route on one interface is not an error.
                continue

    def _reply(self, addr: tuple[str, int]) -> None:
        try:
            assert self._socket is not None
            self._socket.sendto(_pack(self.advertisement.to_dict()), addr)
            self._stats["answers"] += 1
            _LOG.debug("answered a discovery probe from %s", addr[0])
        except OSError as exc:
            _LOG.debug("could not answer %s: %s", addr[0], exc)

    def stats(self) -> dict[str, Any]:
        return {**self._stats, "running": self._thread is not None,
                "port": self.port, "interval_sec": self.interval_sec}


class DiscoveryBrowser:
    """Client side: listen for servers and probe for them."""

    def __init__(
        self,
        *,
        port: int = DEFAULT_DISCOVERY_PORT,
        on_found: Callable[[ServerAdvertisement], None] | None = None,
        enabled: bool = True,
    ) -> None:
        self.port = port
        self.on_found = on_found
        self.enabled = enabled
        self._socket: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._found: dict[str, ServerAdvertisement] = {}
        self._stats = {"received": 0, "dropped": 0, "probes": 0, "errors": 0}

    # ------------------------------------------------------------------
    def start(self) -> bool:
        if not self.enabled or self._thread is not None:
            return False
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", self.port))
            try:
                membership = (socket.inet_aton(DISCOVERY_MULTICAST_GROUP)
                              + socket.inet_aton("0.0.0.0"))
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
            except OSError as exc:
                _LOG.debug("could not join the multicast group: %s", exc)
            sock.settimeout(1.0)
        except OSError as exc:
            _LOG.warning("discovery browser could not bind UDP %d: %s", self.port, exc)
            self._stats["errors"] += 1
            return False
        self._socket = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="shifa-browse", daemon=True)
        self._thread.start()
        _LOG.info("discovery browser started on UDP %d", self.port)
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:  # pragma: no cover
                pass
            self._socket = None

    def _loop(self) -> None:
        assert self._socket is not None
        while not self._stop.is_set():
            try:
                data, addr = self._socket.recvfrom(_MAX_DATAGRAM)
            except TimeoutError:
                continue
            except OSError as exc:
                if self._stop.is_set():
                    break
                self._stats["errors"] += 1
                _LOG.debug("browser recv failed: %s", exc)
                continue
            payload = _unpack(data)
            if payload is None or "port" not in payload:
                if data.startswith(DISCOVERY_MAGIC):
                    self._stats["dropped"] += 1
                continue
            self._register(ServerAdvertisement.from_payload(payload, addr[0]))

    def _register(self, advertisement: ServerAdvertisement) -> None:
        key = advertisement.machine_id or f"{advertisement.address}:{advertisement.port}"
        with self._lock:
            previous = self._found.get(key)
            advertisement.seen_at = time.monotonic()
            if previous:
                advertisement.paired = advertisement.paired or previous.paired
            self._found[key] = advertisement
            self._stats["received"] += 1
        if self.on_found:
            try:
                self.on_found(advertisement)
            except Exception:
                _LOG.exception("discovery callback failed")

    # ------------------------------------------------------------------
    def probe(self, *, timeout: float = 2.0) -> list[ServerAdvertisement]:
        """Actively ask the subnet for servers, then wait briefly for answers."""
        if self._socket is None and not self.start():
            return []
        payload = DISCOVERY_MAGIC + PROBE
        targets = []
        for address in local_addresses():
            parts = address.split(".")
            if len(parts) == 4:
                targets.append((".".join([*parts[:3], "255"]), self.port))
        targets.append((DISCOVERY_MULTICAST_GROUP, self.port))
        for target in targets:
            try:
                assert self._socket is not None
                self._socket.sendto(payload, target)
                self._stats["probes"] += 1
            except OSError:
                continue
        deadline = time.monotonic() + max(0.1, timeout)
        while time.monotonic() < deadline:
            time.sleep(0.1)
        return self.servers()

    def servers(self, *, include_stale: bool = False) -> list[ServerAdvertisement]:
        with self._lock:
            entries = list(self._found.values())
        if not include_stale:
            entries = [e for e in entries if not e.is_stale]
        return sorted(entries, key=lambda e: (e.is_stale, e.hostname))

    def pick(self, *, prefer_machine_id: str = "") -> ServerAdvertisement | None:
        """Choose the best server: a previously paired one, else the freshest."""
        entries = self.servers()
        if not entries:
            return None
        if prefer_machine_id:
            for entry in entries:
                if entry.machine_id == prefer_machine_id:
                    return entry
        return min(entries, key=lambda e: e.age_sec)

    def forget(self, machine_id: str) -> None:
        with self._lock:
            self._found.pop(machine_id, None)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {**self._stats, "running": self._thread is not None,
                    "servers": len(self._found), "port": self.port}


def self_advertisement(*, port: int = DEFAULT_NET_PORT, fingerprint: str = "",
                       clinic: str = "Shifa Clinic", version: str = "",
                       schema_version: int = 0) -> ServerAdvertisement:
    """Build this machine's advertisement."""
    import socket as _socket

    from shifa.version import __version__

    return ServerAdvertisement(
        hostname=_socket.gethostname(), port=port, fingerprint=fingerprint,
        clinic=clinic, machine_id=machine_id(), version=version or __version__,
        schema_version=schema_version)
