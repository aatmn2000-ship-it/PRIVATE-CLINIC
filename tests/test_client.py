"""ClinicClient coverage: the workstation side of the LAN topology.

`test_network.py` covers the server, discovery and pairing in isolation. This
file drives the two halves together over real loopback TLS, because the client
is what a reception desk actually runs - and until now nothing exercised
`pair()` → `call()` against a live server, so a broken client would ship and
only fail on the workstation.

Every test that needs a socket skips cleanly if the sandbox cannot bind
loopback, so the suite stays green in restricted environments.
"""

from __future__ import annotations

import pytest

from shifa.core.exceptions import NetworkError
from shifa.net.client import ClinicClient, ConnectionState
from shifa.net.discovery import ServerAdvertisement
from shifa.net.identity import CertStore
from shifa.net.server import ClinicServer


@pytest.fixture
def tls_server(tmp_path, clinic):
    """A real server on loopback that does not demand a client certificate.

    `require_client_cert=False` so an unpaired client can still call it - that
    is what lets these tests exercise `call()` without a full pairing round-trip
    in every case.
    """
    store = CertStore(tmp_path / "tls")
    instance = ClinicServer(clinic.context, store, host="127.0.0.1", port=0,
                            clinic_name="Shifa Clinic", require_client_cert=False)
    if not instance.start(advertise=False):
        pytest.skip("could not bind a loopback port in this environment")
    yield instance
    instance.stop()


def _advert_for(server) -> ServerAdvertisement:
    """An advertisement pointing at a server already bound to an ephemeral port."""
    return ServerAdvertisement(
        hostname="127.0.0.1", port=server.port, fingerprint=server.fingerprint,
        clinic="Shifa Clinic", address="127.0.0.1")


# ---------------------------------------------------------------------------
# identity handling (no network needed)
# ---------------------------------------------------------------------------


def test_a_fresh_client_has_no_identity(tmp_path):
    client = ClinicClient(tmp_path / "certs")
    assert client.has_identity() is False
    assert client.state is not ConnectionState.PAIRED
    assert not client.client_cert_path.exists()


def test_storing_an_identity_writes_the_files_and_chmod_the_key(tmp_path):
    client = ClinicClient(tmp_path / "certs")
    client.store_client_identity(b"CERT", b"KEY", b"CA")

    assert client.has_identity() is True
    assert client.state is ConnectionState.PAIRED
    assert client.client_cert_path.read_bytes() == b"CERT"
    assert client.ca_path.read_bytes() == b"CA"
    # the private key must not be world-readable
    assert (client.client_key_path.stat().st_mode & 0o077) == 0


def test_calling_without_selecting_a_server_is_refused(tmp_path):
    client = ClinicClient(tmp_path / "certs")
    with pytest.raises(NetworkError):
        client.call("ping")


def test_an_unknown_action_is_refused_before_it_hits_the_wire(tmp_path, tls_server):
    client = ClinicClient(tmp_path / "certs")
    client.select(_advert_for(tls_server))
    with pytest.raises(NetworkError):
        client.call("drop_all_tables")
    assert client.stats.calls == 0, "a rejected action must not be sent"


def test_pairing_without_a_selected_server_is_refused(tmp_path):
    from shifa.core.exceptions import DiscoveryError

    client = ClinicClient(tmp_path / "certs")
    with pytest.raises(DiscoveryError):
        client.pair("ABC123")


def test_describe_reports_the_client_state(tmp_path):
    client = ClinicClient(tmp_path / "certs")
    described = client.describe()
    assert isinstance(described, dict)
    assert "state" in described


# ---------------------------------------------------------------------------
# a real round-trip over loopback TLS
# ---------------------------------------------------------------------------


def test_ping_reaches_the_live_server(tmp_path, tls_server):
    client = ClinicClient(tmp_path / "certs", require_server_cert=False)
    client.select(_advert_for(tls_server))

    result = client.ping()

    assert isinstance(result, dict)
    assert client.state is ConnectionState.CONNECTED
    assert client.stats.calls == 1
    assert client.stats.failures == 0
    assert client.stats.last_latency_ms >= 0


def test_a_real_action_returns_server_data(tmp_path, tls_server, clinic):
    """Search for a patient the client never created, over the wire."""
    clinic.context.patients.register({
        "first_name": "Hina", "last_name": "Afridi", "gender": "female",
        "dob": "1993-08-21", "cnic": "17301-2468135-7", "phone": "03002468135",
    })

    client = ClinicClient(tmp_path / "certs", require_server_cert=False)
    client.select(_advert_for(tls_server))

    data = client.call("search_patients", {"term": "Hina"})

    assert data is not None
    assert client.stats.by_action.get("search_patients") == 1
    client.disconnect()


def test_stats_accumulate_across_calls(tmp_path, tls_server):
    client = ClinicClient(tmp_path / "certs", require_server_cert=False)
    client.select(_advert_for(tls_server))

    client.ping()
    client.ping()

    assert client.stats.calls == 2
    assert client.stats.by_action.get("ping") == 2
    assert client.stats.total_latency_ms >= client.stats.last_latency_ms
    client.disconnect()


def test_health_reports_the_server(tmp_path, tls_server):
    client = ClinicClient(tmp_path / "certs", require_server_cert=False)
    client.select(_advert_for(tls_server))

    health = client.health()

    assert isinstance(health, dict)
    client.disconnect()


def test_pairing_exchanges_a_code_for_a_certificate(tmp_path, tls_server):
    """The full workstation onboarding path: ticket -> pair -> usable identity."""
    ticket = tls_server.create_pairing_ticket(machine_id="ws-audit",
                                              hostname="front-desk")

    client = ClinicClient(tmp_path / "certs", require_server_cert=False)
    fingerprint = client.pair(ticket.code, _advert_for(tls_server))

    assert client.has_identity() is True
    assert client.state is ConnectionState.PAIRED
    assert fingerprint, "pairing must return the pinned fingerprint"
    assert client.client_cert_path.read_bytes().startswith(b"-----BEGIN CERTIFICATE-----")
    # the server must now list this workstation as paired
    paired = {str(row["id"]) for row in tls_server.paired_workstations()}
    assert client.machine_id in paired
    client.disconnect()


def test_a_wrong_pairing_code_is_refused(tmp_path, tls_server):
    from shifa.core.exceptions import PairingError

    client = ClinicClient(tmp_path / "certs", require_server_cert=False)
    with pytest.raises(PairingError):
        client.pair("000000", _advert_for(tls_server))
    assert client.has_identity() is False, "a failed pairing must leave no identity"


def test_a_pairing_code_cannot_be_reused(tmp_path, tls_server):
    from shifa.core.exceptions import PairingError

    ticket = tls_server.create_pairing_ticket(machine_id="ws-reuse",
                                              hostname="desk-2")

    first = ClinicClient(tmp_path / "cert-1", require_server_cert=False)
    first.pair(ticket.code, _advert_for(tls_server))
    assert first.has_identity() is True

    second = ClinicClient(tmp_path / "cert-2", require_server_cert=False)
    with pytest.raises(PairingError):
        second.pair(ticket.code, _advert_for(tls_server))
    assert second.has_identity() is False


def test_an_unreachable_server_raises_a_network_error_not_a_crash(tmp_path):
    """A dead server must surface as a NetworkError the UI can render."""
    client = ClinicClient(tmp_path / "certs", require_server_cert=False, timeout=1.0)
    # Port 1 on loopback is not listening.
    client.select(ServerAdvertisement(hostname="127.0.0.1", port=1,
                                      fingerprint="AA", address="127.0.0.1"))
    with pytest.raises(NetworkError):
        client.ping()
    assert client.stats.failures >= 1
