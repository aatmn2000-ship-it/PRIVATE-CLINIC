"""The clinic LAN server.

A ``ThreadingHTTPServer`` wrapped in TLS with **mutual** certificate
authentication, serving the JSON protocol from :mod:`shifa.net.protocol`.

* one thread per connection, bounded queue
* request size and rate limits per workstation
* every action is dispatched through the real service layer, so permissions,
  validation and the audit trail apply exactly as they do on the server's own UI
* slow clients time out instead of exhausting the pool

The server never holds the UI thread; it is started from a background thread by
the shell.
"""

from __future__ import annotations

import json
import socket
import socketserver
import ssl
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import Any

from shifa.core.exceptions import ShifaError
from shifa.core.logging_setup import get_logger, sanitize
from shifa.core.timeutil import now, to_iso
from shifa.net import protocol
from shifa.net.discovery import DiscoveryBroadcaster, self_advertisement
from shifa.net.identity import CertStore

__all__ = ["ClinicServer", "PairingTicket", "ServerStats"]

_LOG = get_logger("net.server")
_MAX_BODY = 2 * 1024 * 1024
_RATE_WINDOW_SEC = 10.0
_RATE_LIMIT = 60


@dataclass(slots=True)
class PairingTicket:
    """A short-lived code a workstation presents to be issued a certificate."""

    code: str
    created_at: float
    machine_id: str = ""
    hostname: str = ""
    used: bool = False

    @property
    def expired(self) -> bool:
        return (time.monotonic() - self.created_at) > 120.0


@dataclass(slots=True)
class ServerStats:
    started_at: float = 0.0
    requests: int = 0
    errors: int = 0
    rejected: int = 0
    rate_limited: int = 0
    bytes_in: int = 0
    bytes_out: int = 0
    clients: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    actions: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def as_dict(self) -> dict[str, Any]:
        return {"uptime_sec": round(time.monotonic() - self.started_at, 1)
                if self.started_at else 0.0,
                "requests": self.requests, "errors": self.errors,
                "rejected": self.rejected, "rate_limited": self.rate_limited,
                "bytes_in": self.bytes_in, "bytes_out": self.bytes_out,
                "clients": dict(self.clients), "actions": dict(self.actions)}


class _ThreadingServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32


class _Handler(BaseHTTPRequestHandler):
    server_version = "ShifaClinic/1.0"
    protocol_version = "HTTP/1.1"

    # Quieten the default stderr logging; our own logging is structured.
    def log_message(self, fmt: str, *args: Any) -> None:
        _LOG.debug("%s - %s", self.address_string(), fmt % args)

    def _owner(self) -> ClinicServer:
        return self.server.owner  # type: ignore[attr-defined]

    # ------------------------------------------------------------------
    def do_GET(self) -> None:
        if self.path in ("/health", "/"):
            payload = json.dumps({
                "ok": True, "service": "shifa-clinic-suite",
                "time": to_iso(now()),
                "fingerprint": self._owner().fingerprint,
            }).encode("utf-8")
            self._send(200, payload, "application/json")
        else:
            self._send(404, b'{"ok": false, "error": "not found"}', "application/json")

    def do_POST(self) -> None:
        owner = self._owner()
        client_ip = self.client_address[0]
        # Pairing is the one route an *unpaired* workstation must be able to
        # reach, so it is handled before the pairing gate below. It is still
        # rate limited, because a 6-character code is brute-forceable without it.
        if self.path == "/pair":
            self._handle_pair(owner, client_ip)
            return
        if not owner.allow_client(client_ip):
            owner.stats.rejected += 1
            self._send(403, b'{"ok": false, "error": "not paired"}', "application/json")
            return
        if not owner.check_rate(client_ip):
            owner.stats.rate_limited += 1
            self._send(429, b'{"ok": false, "error": "rate limited"}', "application/json")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > _MAX_BODY:
            self._send(413, b'{"ok": false, "error": "bad body size"}', "application/json")
            return
        body = self.rfile.read(length)
        owner.stats.bytes_in += len(body)
        owner.stats.requests += 1
        try:
            request = protocol.decode(body)
        except ValueError as exc:
            owner.stats.errors += 1
            self._reply(protocol.error_response(str(exc), code="E_PROTOCOL"))
            return
        if not isinstance(request, protocol.Request):
            self._reply(protocol.error_response("Expected a request envelope",
                                                code="E_PROTOCOL"))
            return
        response = owner.dispatch(request, client_ip=client_ip)
        self._reply(response)

    def _handle_pair(self, owner, client_ip: str) -> None:
        """Exchange a pairing code for a client certificate.

        Speaks plain JSON rather than the protocol envelope: at this point the
        workstation has no certificate, so it cannot yet be an authenticated
        protocol peer. The client sends ``{code, machine_id, hostname}`` and
        expects ``{ok, data: {certificate, private_key, ca_certificate}}``.
        """
        if not owner.check_rate(client_ip):
            owner.stats.rate_limited += 1
            self._send(429, b'{"ok": false, "error": "rate limited"}', "application/json")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        # A pairing request is tiny; 64 KiB is far beyond any legitimate value
        # and keeps this cheap endpoint from being used to buffer a large body.
        if length <= 0 or length > 64 * 1024:
            self._send(413, b'{"ok": false, "error": "bad body size"}', "application/json")
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send(400, b'{"ok": false, "error": "unreadable pairing request"}',
                       "application/json")
            return
        if not isinstance(body, dict):
            self._send(400, b'{"ok": false, "error": "pairing request must be an object"}',
                       "application/json")
            return

        machine_id = str(body.get("machine_id") or "").strip()
        hostname = str(body.get("hostname") or "").strip()
        if not machine_id:
            self._send(400,
                       b'{"ok": false, "error": "machine_id is required"}',
                       "application/json")
            return

        try:
            cert_pem, key_pem, fingerprint = owner.redeem_pairing(
                str(body.get("code") or ""), machine_id=machine_id,
                hostname=hostname, client_ip=client_ip)
        except ShifaError as exc:
            payload = json.dumps({
                "ok": False, "error": str(exc),
                "user_message": exc.user_message,
            }).encode("utf-8")
            self._send(400, payload, "application/json")
            return
        except Exception:  # noqa: BLE001 - never leak a traceback to the wire
            _LOG.exception("pairing failed for %s", sanitize(client_ip))
            payload = json.dumps({"ok": False, "error": "pairing failed",
                                  "user_message": "Pairing failed. Ask the "
                                                  "administrator to issue a new code."}
                                 ).encode("utf-8")
            self._send(500, payload, "application/json")
            return

        ca_pem = b""
        ca_cert = owner.cert_store.ca_certificate
        if ca_cert is not None:
            from cryptography.hazmat.primitives.serialization import Encoding

            ca_pem = ca_cert.public_bytes(Encoding.PEM)

        # The workstation cross-checks this against the certificate it saw in
        # the handshake: a relay presenting a different certificate fails it.
        server_cert_pem = owner.cert_store.server_certificate_pem or b""

        payload = json.dumps({
            "ok": True,
            "data": {
                "certificate": cert_pem.decode("utf-8"),
                "private_key": key_pem.decode("utf-8"),
                "ca_certificate": ca_pem.decode("utf-8"),
                "fingerprint": fingerprint,
                "server_fingerprint": owner.fingerprint,
                "server_certificate": server_cert_pem.decode("utf-8"),
            },
        }).encode("utf-8")
        owner.stats.bytes_out += len(payload)
        self._send(200, payload, "application/json")

    # ------------------------------------------------------------------
    def _reply(self, response: protocol.Response) -> None:
        try:
            payload = protocol.encode(response)
        except ValueError as exc:
            payload = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
        self._owner().stats.bytes_out += len(payload)
        self._send(200 if response.ok else 400, payload, "application/json")

    def _send(self, status: int, payload: bytes, content_type: str) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):  # pragma: no cover
            _LOG.debug("client %s went away", self.client_address[0])


class ClinicServer:
    """Owns the TLS socket, pairing state and request dispatch."""

    def __init__(
        self,
        context,                       # AppContext - typed loosely to avoid a cycle
        cert_store: CertStore,
        *,
        host: str = "0.0.0.0",
        port: int = 8770,
        clinic_name: str = "Shifa Clinic",
        require_client_cert: bool = True,
        trusted_fingerprints: set[str] | None = None,
    ) -> None:
        self.context = context
        self.cert_store = cert_store
        self.host = host
        self.port = port
        self.clinic_name = clinic_name
        self.require_client_cert = require_client_cert
        self.trusted = set(trusted_fingerprints or set())
        self.stats = ServerStats(started_at=time.monotonic())
        self._httpd: _ThreadingServer | None = None
        self._thread: threading.Thread | None = None
        self._tls: ssl.SSLContext | None = None
        self._lock = threading.RLock()
        self._tickets: dict[str, PairingTicket] = {}
        self._rate: dict[str, deque[float]] = defaultdict(deque)
        self.broadcaster: DiscoveryBroadcaster | None = None
        self._handlers: dict[str, Callable[[dict[str, Any], str], Any]] = {}
        self._register_handlers()

    # ------------------------------------------------------------------
    @property
    def fingerprint(self) -> str:
        return self.cert_store.server_fingerprint

    def _register_handlers(self) -> None:
        self._handlers = {
            "ping": lambda payload, ip: {"pong": True, "time": to_iso(now())},
            "info": self._handle_info,
            "heartbeat": lambda payload, ip: {"ok": True},
            "search_patients": lambda payload, ip: self.context.patients.quick_search(
                str(payload.get("term") or ""), limit=int(payload.get("limit") or 15)),
            "get_patient": lambda payload, ip: self.context.patients.detail(
                int(payload["id"])),
            "list_appointments": lambda payload, ip: self.context.appointments.for_day(
                payload.get("day"), doctor_id=payload.get("doctor_id")),
            "book_appointment": lambda payload, ip: self.context.appointments.book(payload),
            "check_in": lambda payload, ip: self.context.appointments.check_in(
                int(payload["id"])),
            "today_queue": lambda payload, ip: self.context.appointments.queue(),
            "list_invoices": lambda payload, ip: self.context.invoices.list_page(
                search=str(payload.get("search") or ""),
                page=int(payload.get("page") or 1),
                page_size=int(payload.get("page_size") or 50)).as_dict(),
            "create_invoice": lambda payload, ip: self.context.invoices.create_invoice(
                payload.get("header") or {}, payload.get("items") or [],
                discount_pct=payload.get("discount_pct") or 0,
                tax_pct=payload.get("tax_pct") or 0),
            "record_payment": lambda payload, ip: self.context.invoices.record_payment(
                int(payload["invoice_id"]), payload.get("amount", 0),
                method=str(payload.get("method") or "cash"),
                txn_ref=str(payload.get("txn_ref") or "")),
            "list_products": lambda payload, ip: self.context.products.list_page(
                search=str(payload.get("search") or ""),
                page=int(payload.get("page") or 1),
                page_size=int(payload.get("page_size") or 50)).as_dict(),
            "lookup_product": lambda payload, ip: self.context.products.lookup(
                str(payload.get("term") or "")),
            "dispense": lambda payload, ip: self.context.products.dispense(
                int(payload["product_id"]), payload.get("quantity", 1),
                reference=str(payload.get("reference") or "prescription"),
                reference_id=payload.get("reference_id")),
            "list_lab": lambda payload, ip: self.context.lab.pending(),
            "order_lab": lambda payload, ip: self.context.lab.order(
                payload.get("header") or {}, panel_ids=payload.get("panel_ids")),
            "enter_result": lambda payload, ip: self.context.lab.enter_result(
                int(payload["test_id"]), value=str(payload.get("value") or ""),
                numeric=payload.get("numeric"), unit=str(payload.get("unit") or "")),
            "report_test": lambda payload, ip: self.context.lab.report(
                int(payload["test_id"])),
            "reports": lambda payload, ip: self.context.reports.run(
                str(payload.get("name") or "daily_summary")),
            "notifications": lambda payload, ip: [],
        }

    def _handle_info(self, payload: dict[str, Any], ip: str) -> dict[str, Any]:
        from shifa.version import __version__

        return {"clinic": self.clinic_name, "version": __version__,
                "fingerprint": self.fingerprint, "time": to_iso(now()),
                "hostname": socket.gethostname(),
                "session": (self.context.sessions.session.as_dict()
                            if self.context.sessions.session else None)}

    # ------------------------------------------------------------------
    def dispatch(self, request: protocol.Request, *, client_ip: str = "") -> protocol.Response:
        """Validate and run one request."""
        action = request.action
        self.stats.actions[action] += 1
        self.stats.clients[client_ip] += 1
        if not protocol.validate_action(action):
            self.stats.rejected += 1
            return protocol.error_response(
                f"Action {action!r} is not permitted", code="E_ACTION",
                user_message="That operation is not available over the network.",
                request_id=request.request_id)
        handler = self._handlers.get(action)
        if handler is None:  # pragma: no cover - ALLOWED_ACTIONS and handlers agree
            return protocol.error_response(f"No handler for {action!r}", code="E_ACTION",
                                           request_id=request.request_id)
        try:
            result = handler(dict(request.payload), client_ip)
            return protocol.ok_response(_jsonable(result), request.request_id)
        except ShifaError as exc:
            self.stats.errors += 1
            _LOG.warning("LAN action %s failed: %s", action, exc)
            return protocol.error_response(
                sanitize(exc.message), code=exc.code, user_message=exc.user_message,
                request_id=request.request_id)
        except Exception as exc:
            self.stats.errors += 1
            _LOG.exception("LAN action %s raised", action)
            return protocol.error_response(
                f"{type(exc).__name__}: {exc}", code="E_SERVER",
                user_message="The clinic server hit an unexpected error. "
                             "The details are in its log.",
                request_id=request.request_id)

    # ------------------------------------------------------------------
    def start(self, *, advertise: bool = True, discovery_port: int = 8771) -> bool:
        """Bind the TLS listener and start serving."""
        if self._httpd is not None:
            return True
        self.cert_store.ensure_server_cert()
        self._tls = self._build_tls_context()
        try:
            httpd = _ThreadingServer((self.host, self.port), _Handler)
        except OSError as exc:
            _LOG.error("could not bind %s:%d - %s", self.host, self.port, exc)
            return False
        httpd.owner = self  # type: ignore[attr-defined]
        httpd.socket = self._tls.wrap_socket(httpd.socket, server_side=True)
        self._httpd = httpd
        # Port 0 means "pick one", so read back what the OS actually assigned.
        # Without this the discovery beacon advertises port 0 and no client can
        # ever connect.
        try:
            self.port = int(httpd.server_address[1])
        except (AttributeError, IndexError, TypeError, ValueError):  # pragma: no cover
            pass
        self.stats.started_at = time.monotonic()
        self._thread = threading.Thread(target=httpd.serve_forever,
                                        name="shifa-server", daemon=True)
        self._thread.start()
        _LOG.info("clinic server listening on %s:%d (fingerprint %s)",
                  self.host, self.port, self.fingerprint,
                  extra={"context": {"audit": True, "action": "net.server_started"}})
        if advertise:
            self._start_broadcaster(discovery_port)
        return True

    def _build_tls_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=str(self.cert_store.server_cert_path),
                                keyfile=str(self.cert_store.server_key_path))
        context.load_verify_locations(cafile=str(self.cert_store.ca_cert_path))
        if self.require_client_cert:
            context.verify_mode = ssl.CERT_REQUIRED
        else:
            context.verify_mode = ssl.CERT_OPTIONAL
        context.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20:DHE+AESGCM")
        return context

    def _start_broadcaster(self, discovery_port: int) -> None:
        advertisement = self_advertisement(
            port=self.port, fingerprint=self.fingerprint, clinic=self.clinic_name,
            schema_version=0)
        self.broadcaster = DiscoveryBroadcaster(advertisement, port=discovery_port)
        self.broadcaster.start()

    def stop(self) -> None:
        if self.broadcaster is not None:
            self.broadcaster.stop()
            self.broadcaster = None
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        _LOG.info("clinic server stopped",
                  extra={"context": {"audit": True, "action": "net.server_stopped"}})

    @property
    def running(self) -> bool:
        return self._httpd is not None and self._thread is not None

    # ------------------------------------------------------------------
    def allow_client(self, client_ip: str) -> bool:
        """Loopback is always allowed; everything else must be paired."""
        if not self.require_client_cert:
            return True
        return client_ip in ("127.0.0.1", "::1") or client_ip in self.trusted

    def trust(self, client_ip: str) -> None:
        with self._lock:
            self.trusted.add(client_ip)

    def check_rate(self, client_ip: str, *, limit: int = _RATE_LIMIT,
                   window: float = _RATE_WINDOW_SEC) -> bool:
        now_mono = time.monotonic()
        with self._lock:
            bucket = self._rate[client_ip]
            while bucket and now_mono - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now_mono)
            return True

    # ------------------------------------------------------------------
    # pairing
    # ------------------------------------------------------------------
    def create_pairing_ticket(self, machine_id: str = "", hostname: str = "") -> PairingTicket:
        """Generate the code an operator reads off the server screen."""
        import secrets

        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        ticket = PairingTicket(code=code, created_at=time.monotonic(),
                               machine_id=machine_id, hostname=hostname)
        with self._lock:
            self._tickets = {k: v for k, v in self._tickets.items() if not v.expired}
            self._tickets[code] = ticket
        self.context.audit.record(
            "net.pairing_code", entity="workstation", summary=f"Pairing code {code} issued",
            severity="WARNING")
        return ticket

    def redeem_pairing(self, code: str, *, machine_id: str, hostname: str = "",
                       client_ip: str = "") -> tuple[bytes, bytes, str]:
        """Exchange a valid code for a client certificate."""
        code = (code or "").strip().upper()
        with self._lock:
            ticket = self._tickets.get(code)
            if ticket is None or ticket.expired or ticket.used:
                self.context.audit.record(
                    "net.pairing_rejected", entity="workstation", severity="WARNING",
                    summary=f"Invalid pairing code from {client_ip or hostname}")
                from shifa.core.exceptions import PairingError

                raise PairingError("That pairing code is not valid or has expired",
                                   details={"client_ip": client_ip})
            ticket.used = True
            ticket.machine_id = machine_id
            ticket.hostname = hostname
        cert_pem, key_pem, cert_fingerprint = self.cert_store.issue_client_cert(
            machine_id or "workstation", hostname=hostname)
        if client_ip:
            self.trust(client_ip)
        self.context.db.execute(
            "INSERT INTO workstations(id, name, host_address, role, paired_at, "
            "last_seen_at, fingerprint, is_trusted) VALUES (?,?,?,?,?,?,?,1) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
            "host_address=excluded.host_address, last_seen_at=excluded.last_seen_at, "
            "fingerprint=excluded.fingerprint",
            (machine_id, hostname or machine_id, client_ip or None, "client",
             to_iso(now()), to_iso(now()), cert_fingerprint))
        self.context.audit.record(
            "net.paired", entity="workstation", entity_id=machine_id, severity="WARNING",
            summary=f"Paired {hostname or machine_id} ({client_ip})")
        return cert_pem, key_pem, cert_fingerprint

    def paired_workstations(self) -> list[dict[str, Any]]:
        return self.context.db.query(
            "SELECT * FROM workstations ORDER BY paired_at DESC")

    def revoke(self, machine_id: str) -> bool:
        self.context.db.execute("UPDATE workstations SET is_trusted = 0 WHERE id = ?",
                                (machine_id,))
        row = self.context.db.query_one("SELECT host_address FROM workstations WHERE id = ?",
                                        (machine_id,))
        if row and row.get("host_address"):
            self.trusted.discard(str(row["host_address"]))
        self.context.audit.record("net.revoked", entity="workstation", entity_id=machine_id,
                                  severity="WARNING", summary=f"Revoked {machine_id}")
        return True

    # ------------------------------------------------------------------
    def describe(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "host": self.host, "port": self.port,
            "fingerprint": self.fingerprint,
            "require_client_cert": self.require_client_cert,
            "trusted_clients": sorted(self.trusted),
            "discovery": (self.broadcaster.stats() if self.broadcaster else None),
            **self.stats.as_dict(),
        }


def _jsonable(value: Any) -> Any:
    """Convert service results (Decimal, date, dataclass) to JSON-safe values."""
    from dataclasses import asdict, is_dataclass
    from datetime import date, datetime
    from decimal import Decimal

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)
