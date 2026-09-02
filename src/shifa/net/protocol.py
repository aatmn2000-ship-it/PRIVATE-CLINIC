"""Wire protocol for the LAN API.

A deliberately tiny request/response envelope over JSON. Every message carries
the protocol version so a new server can still talk to an older workstation
instead of failing with a confusing parse error.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from shifa.version import __version__

__all__ = [
    "MAX_MESSAGE_BYTES",
    "PROTOCOL_VERSION",
    "Envelope",
    "Request",
    "Response",
    "decode",
    "encode",
]

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 8 * 1024 * 1024      # 8 MB - generous for exports
MAX_IDS_PER_CALL = 500


@dataclass(slots=True)
class Request:
    action: str
    payload: dict[str, Any] = field(default_factory=dict)
    request_id: str = ""
    protocol: int = PROTOCOL_VERSION
    client: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Response:
    ok: bool
    data: Any = None
    error: str = ""
    code: str = ""
    user_message: str = ""
    request_id: str = ""
    protocol: int = PROTOCOL_VERSION
    server_version: str = __version__

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


#: Union type kept for readability in signatures.
Envelope = Request | Response


def encode(message: Envelope) -> bytes:
    """Serialise a message. Raises ``ValueError`` when it is too large."""
    text = json.dumps(message.to_dict(), ensure_ascii=False, default=str,
                      separators=(",", ":"))
    data = text.encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError(f"Message of {len(data)} bytes exceeds the "
                         f"{MAX_MESSAGE_BYTES} byte limit")
    return data


def decode(data: bytes) -> Envelope:
    """Parse a message, tolerating an unknown newer protocol version."""
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("Message exceeds the size limit")
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed message: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Message must be a JSON object")
    if "action" in raw:
        payload = raw.get("payload")
        return Request(
            action=str(raw.get("action") or ""),
            payload=payload if isinstance(payload, dict) else {},
            request_id=str(raw.get("request_id") or ""),
            protocol=int(raw.get("protocol") or PROTOCOL_VERSION),
            client=str(raw.get("client") or ""),
        )
    return Response(
        ok=bool(raw.get("ok")),
        data=raw.get("data"),
        error=str(raw.get("error") or ""),
        code=str(raw.get("code") or ""),
        user_message=str(raw.get("user_message") or ""),
        request_id=str(raw.get("request_id") or ""),
        protocol=int(raw.get("protocol") or PROTOCOL_VERSION),
        server_version=str(raw.get("server_version") or ""),
    )


def ok_response(data: Any = None, request_id: str = "") -> Response:
    return Response(ok=True, data=data, request_id=request_id)


def error_response(error: str, *, code: str = "E_SERVER", user_message: str = "",
                   request_id: str = "") -> Response:
    return Response(ok=False, error=error, code=code,
                    user_message=user_message or error, request_id=request_id)


#: Actions a client may invoke. Anything else is refused before it is dispatched.
ALLOWED_ACTIONS: frozenset[str] = frozenset({
    "ping", "info", "search_patients", "get_patient", "list_appointments",
    "book_appointment", "check_in", "today_queue", "list_invoices", "create_invoice",
    "record_payment", "list_products", "lookup_product", "dispense",
    "list_lab", "order_lab", "enter_result", "report_test", "reports",
    "notifications", "heartbeat",
})


def validate_action(action: str) -> bool:
    return action in ALLOWED_ACTIONS
