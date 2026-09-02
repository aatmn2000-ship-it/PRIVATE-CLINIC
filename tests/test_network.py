"""Networking: wire protocol, discovery, certificate identity, pairing."""

from __future__ import annotations

import json

import pytest

from shifa.constants import (
    DEFAULT_DISCOVERY_PORT,
    DEFAULT_NET_PORT,
    DISCOVERY_MAGIC,
    DISCOVERY_MULTICAST_GROUP,
)
from shifa.core.exceptions import DiscoveryError, NetworkError
from shifa.net.discovery import (
    DiscoveryBroadcaster,
    DiscoveryBrowser,
    ServerAdvertisement,
    local_addresses,
    self_advertisement,
)
from shifa.net.identity import CertInfo, CertStore, fingerprint_of, hostname, machine_id
from shifa.net.protocol import (
    ALLOWED_ACTIONS,
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    Request,
    decode,
    encode,
    error_response,
    ok_response,
    validate_action,
)

# ---------------------------------------------------------------------------
# protocol
# ---------------------------------------------------------------------------


def test_request_round_trips_through_the_wire():
    request = Request(action="ping", payload={"probe": True}, request_id="r1")
    decoded = decode(encode(request))
    assert decoded.action == "ping"
    assert decoded.payload == {"probe": True}
    assert decoded.request_id == "r1"
    assert decoded.protocol == PROTOCOL_VERSION


def test_ok_and_error_responses():
    ok = ok_response({"rows": [1, 2]}, request_id="r1")
    assert ok.ok is True
    assert ok.request_id == "r1"
    assert ok.data == {"rows": [1, 2]}
    assert ok.error == ""

    failure = error_response("bad input", code="E_VALIDATION", request_id="r2")
    assert failure.ok is False
    assert failure.code == "E_VALIDATION"
    assert failure.error == "bad input"


def test_response_round_trips_through_the_wire():
    decoded = decode(encode(ok_response({"mr_number": "MR-00001"}, request_id="r9")))
    assert decoded.request_id == "r9"
    assert decoded.data == {"mr_number": "MR-00001"}


def test_decode_rejects_oversized_messages():
    with pytest.raises((NetworkError, ValueError, Exception)):
        decode(b"x" * (MAX_MESSAGE_BYTES + 1))


def test_decode_rejects_garbage():
    for payload in (b"", b"not json", b"\x00\x01\x02"):
        with pytest.raises((NetworkError, ValueError, Exception)):
            decode(payload)


def test_validate_action_gates_dispatch():
    assert validate_action("ping") is True
    assert validate_action("search_patients") is True
    for bad in ("patients.drop_table", "", "nonsense", "*", "PING"):
        assert validate_action(bad) is False


def test_allowed_actions_is_a_closed_set():
    assert len(ALLOWED_ACTIONS) >= 15
    assert "ping" in ALLOWED_ACTIONS
    assert "heartbeat" in ALLOWED_ACTIONS
    assert all(isinstance(a, str) and a for a in ALLOWED_ACTIONS)


# ---------------------------------------------------------------------------
# identity
# ---------------------------------------------------------------------------


def test_machine_id_is_stable():
    first = machine_id()
    assert first
    assert machine_id() == first


def test_hostname_is_not_empty():
    assert hostname()


def test_fingerprint_is_stable_hex():
    digest = fingerprint_of(b"certificate bytes")
    parts = digest.split(":")
    assert len(parts) == 32                      # SHA-256, colon separated
    assert all(len(part) == 2 for part in parts)
    assert all(ch in "0123456789ABCDEF" for part in parts for ch in part)
    assert fingerprint_of(b"certificate bytes") == digest
    assert fingerprint_of(b"other") != digest


def test_cert_store_builds_a_ca_and_server_certificate(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert()
    assert store.server_fingerprint
    assert store.ca_cert_path.exists()
    assert store.server_cert_path.exists()
    assert store.server_key_path.exists()
    described = store.describe()
    assert described["ca"]["is_ca"] is True
    assert described["server"]["is_ca"] is False
    assert described["ca"]["days_remaining"] > 3000     # 10-year CA
    assert described["server"]["days_remaining"] < 900  # short-lived leaf


def test_the_server_certificate_is_reused_not_reissued(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert()
    first = store.server_fingerprint
    store.ensure_server_cert()
    assert store.server_fingerprint == first


def test_key_material_is_not_world_readable(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert()
    keys = [store.server_key_path, store.ca_key_path]
    for path in keys:
        if path.exists():
            assert path.stat().st_mode & 0o077 == 0, f"{path.name} is world readable"


def test_client_certificates_are_returned_to_the_caller(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert()
    before = {p.name for p in (tmp_path / "tls").rglob("*") if p.is_file()}
    cert_pem, key_pem, fingerprint = store.issue_client_cert("workstation-1")
    assert b"BEGIN CERTIFICATE" in cert_pem
    assert b"PRIVATE KEY" in key_pem
    assert fingerprint
    # The server keeps the certificate so it can verify the client later, but
    # the private key is handed to the caller and never written to its disk.
    after = {p.name for p in (tmp_path / "tls").rglob("*") if p.is_file()}
    assert after - before == {"client-workstation-1.crt"}
    assert not [n for n in after if n.endswith(".key") and "client" in n]


def test_two_client_certificates_differ(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert()
    assert store.issue_client_cert("ws-1")[2] != store.issue_client_cert("ws-2")[2]


def test_server_certificate_carries_the_host_identity(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert(hostname="clinic-server")
    server = store.describe()["server"]
    assert "clinic-server" in server["dns_names"]
    assert "localhost" in server["dns_names"]
    assert "127.0.0.1" in server["ip_addresses"]
    assert server["is_ca"] is False


def test_cert_info_reports_its_remaining_life(tmp_path):
    store = CertStore(tmp_path / "tls")
    store.ensure_server_cert()
    described = store.describe()["server"]
    info = CertInfo(subject=described["subject"], fingerprint=described["fingerprint"],
                    not_before=described["not_before"], not_after=described["not_after"],
                    is_ca=described["is_ca"], dns_names=described["dns_names"],
                    ip_addresses=described["ip_addresses"])
    assert info.days_remaining > 0
    assert info.as_dict()["fingerprint"] == info.fingerprint


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------


def test_local_addresses_reports_routable_interfaces():
    addresses = local_addresses()
    assert isinstance(addresses, list)
    # The loopback is deliberately excluded: advertising 127.0.0.1 would make
    # every workstation on the LAN unreachable from the others.
    assert "127.0.0.1" not in addresses
    assert all(isinstance(a, str) and "." in a for a in addresses)


def test_self_advertisement_describes_this_machine():
    advert = self_advertisement(port=DEFAULT_NET_PORT, clinic="Shifa Clinic")
    assert advert.clinic == "Shifa Clinic"
    assert advert.port == DEFAULT_NET_PORT
    assert advert.machine_id
    assert advert.hostname
    assert advert.label


def test_advertisement_serialises_with_the_magic_prefix():
    advert = self_advertisement(clinic="Shifa Clinic", port=DEFAULT_NET_PORT)
    payload = advert.to_dict()
    datagram = DISCOVERY_MAGIC + json.dumps(payload).encode("utf-8")
    assert datagram.startswith(DISCOVERY_MAGIC)

    body = json.loads(datagram[len(DISCOVERY_MAGIC):].decode("utf-8"))
    rebuilt = ServerAdvertisement.from_payload(body, "10.0.0.5")
    assert rebuilt.machine_id == advert.machine_id
    assert rebuilt.address == "10.0.0.5"


def test_a_stale_advertisement_is_reported():
    advert = self_advertisement(clinic="Shifa Clinic")
    assert advert.is_stale is False
    assert advert.age_sec >= 0


def test_discovery_constants_are_sane():
    assert DEFAULT_DISCOVERY_PORT > 1024
    assert DEFAULT_NET_PORT > 1024
    assert DISCOVERY_MULTICAST_GROUP.startswith("239.")


def test_browser_reports_an_empty_network(tmp_path):
    browser = DiscoveryBrowser(port=0, enabled=False)
    browser.start()
    try:
        assert browser.servers() == []
        assert browser.pick() is None
        stats = browser.stats()
        assert stats["received"] == 0
        assert stats["servers"] == 0
    finally:
        browser.stop()


def test_broadcaster_starts_and_stops():
    broadcaster = DiscoveryBroadcaster(self_advertisement(clinic="Shifa Clinic"),
                                       port=0, enabled=False)
    broadcaster.start()
    assert broadcaster.stats()["beacons"] >= 0
    broadcaster.update()
    broadcaster.stop()
    assert broadcaster.stats()["running"] is False


def test_discovery_failure_is_a_domain_error():
    with pytest.raises(DiscoveryError) as info:
        raise DiscoveryError("no clinic server found",
                             user_message="No clinic server was found on the network.")
    assert info.value.code == "E_DISCOVERY"
    assert info.value.user_message


# ---------------------------------------------------------------------------
# pairing and dispatch over a real server
# ---------------------------------------------------------------------------


@pytest.fixture
def server(tmp_path, clinic):
    from shifa.net.server import ClinicServer

    store = CertStore(tmp_path / "tls")
    instance = ClinicServer(clinic.context, store, host="127.0.0.1", port=0,
                            clinic_name="Shifa Clinic", require_client_cert=False)
    if not instance.start(advertise=False):
        pytest.skip("could not bind a loopback port in this environment")
    yield instance
    instance.stop()


def test_server_starts_on_an_ephemeral_port(server):
    assert server.running is True
    assert server.port > 0          # port 0 must be replaced by the bound port
    assert server.fingerprint
    assert server.describe()["running"] is True
    assert server.describe()["port"] == server.port


def test_dispatch_refuses_an_unknown_action(server):
    response = server.dispatch(Request(action="drop_everything", request_id="r1"))
    assert response.ok is False
    assert response.code


@pytest.fixture
def strict_server(tmp_path, clinic):
    """A server that requires a paired client certificate (the LAN default)."""
    from shifa.net.server import ClinicServer

    store = CertStore(tmp_path / "tls-strict")
    instance = ClinicServer(clinic.context, store, host="127.0.0.1", port=0,
                            clinic_name="Shifa Clinic", require_client_cert=True)
    if not instance.start(advertise=False):
        pytest.skip("could not bind a loopback port in this environment")
    yield instance
    instance.stop()


def test_an_unpaired_address_is_refused_before_dispatch(strict_server):
    """Authorisation happens in the HTTP handler, ahead of any dispatch."""
    assert strict_server.allow_client("203.0.113.9") is False
    assert strict_server.allow_client("127.0.0.1") is True
    assert strict_server.allow_client("::1") is True
    strict_server.trust("203.0.113.9")
    assert strict_server.allow_client("203.0.113.9") is True


def test_a_server_requiring_no_client_cert_is_open(tmp_path, clinic):
    """``require_client_cert=False`` is the standalone/single-PC mode."""
    from shifa.net.server import ClinicServer

    store = CertStore(tmp_path / "tls-open")
    instance = ClinicServer(clinic.context, store, host="127.0.0.1", port=0,
                            require_client_cert=False)
    if not instance.start(advertise=False):
        pytest.skip("could not bind a loopback port")
    try:
        assert instance.allow_client("203.0.113.9") is True
    finally:
        instance.stop()


def test_pairing_tickets_are_single_use(server):
    ticket = server.create_pairing_ticket(machine_id="ws-1", hostname="desk-1")
    assert len(ticket.code) == 6
    assert ticket.used is False

    cert_pem, key_pem, fingerprint = server.redeem_pairing(
        ticket.code, machine_id="ws-1", hostname="desk-1", client_ip="127.0.0.1")
    assert b"BEGIN CERTIFICATE" in cert_pem
    assert fingerprint
    from shifa.core.exceptions import PairingError

    with pytest.raises(PairingError):
        server.redeem_pairing(ticket.code, machine_id="ws-1")


def test_a_wrong_pairing_code_is_refused(server):
    from shifa.core.exceptions import PairingError

    with pytest.raises(PairingError):
        server.redeem_pairing("000000", machine_id="ws-9")


def test_a_paired_workstation_can_call_the_service_layer(server):
    ticket = server.create_pairing_ticket(machine_id="ws-2", hostname="desk-2")
    server.redeem_pairing(ticket.code, machine_id="ws-2", hostname="desk-2",
                          client_ip="127.0.0.1")
    response = server.dispatch(Request(action="ping", request_id="r3"),
                               client_ip="127.0.0.1")
    assert response.ok is True


def test_revoking_a_workstation_blocks_it(server, clinic):
    ticket = server.create_pairing_ticket(machine_id="ws-3", hostname="desk-3")
    server.redeem_pairing(ticket.code, machine_id="ws-3", client_ip="127.0.0.1")
    assert server.revoke("ws-3") is True
    paired = {entry["id"] for entry in server.paired_workstations()}
    assert "ws-3" in paired
    row = clinic.db.query_one("SELECT is_trusted FROM workstations WHERE id = 'ws-3'")
    assert row["is_trusted"] == 0


def test_loopback_is_always_allowed(strict_server):
    assert strict_server.allow_client("127.0.0.1") is True
    assert strict_server.allow_client("::1") is True


def test_a_flood_from_one_address_is_throttled(server):
    blocked = [server.check_rate("203.0.113.55") for _ in range(500)]
    assert False in blocked, "the per-address rate limit never engaged"


def test_server_stops_cleanly(server):
    server.stop()
    assert server.running is False
