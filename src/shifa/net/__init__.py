"""LAN networking: automatic discovery and encrypted server/client links.

The clinic runs one **server** PC (usually the one holding the database) and any
number of **workstation** clients.

Discovery
    The server broadcasts a signed UDP beacon on the local subnet every few
    seconds (``239.255.77.88:8771``). Clients listen, and also probe by
    broadcast, so a workstation finds the server with no configuration at all.
    Each beacon carries the server's hostname, port, TLS certificate
    fingerprint and clinic name, so the user can recognise the right one.

Transport
    Plain HTTP over TLS 1.2+ with **mutual** certificate authentication. The
    server issues a client certificate when a workstation is paired, so an
    unknown machine on the same Wi-Fi cannot even complete the handshake.

Pairing
    The server displays a short numeric code. The operator types it on the
    workstation; the server then issues a client certificate bound to that
    workstation and the client pins the server certificate fingerprint it saw
    in the beacon. Nothing is trusted implicitly.
"""

from __future__ import annotations

__all__ = [
    "client",
    "discovery",
    "identity",
    "protocol",
    "server",
]
