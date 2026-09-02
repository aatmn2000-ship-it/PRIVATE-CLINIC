"""Discovery round-trip: does a workstation actually find the server?

`test_network.py` covers the advertisement encoding and the browser's parsing in
isolation. This drives the two halves together over real multicast, because
"auto-detection of other computers on the network" is a headline requirement and
a contract mismatch between broadcaster and browser would otherwise pass every
existing test while leaving the feature dead.

Multicast is not available everywhere (CI containers, some sandboxes), so every
socket test skips cleanly rather than failing.
"""

from __future__ import annotations

import time

import pytest

from shifa.net.discovery import (
    DiscoveryBroadcaster,
    DiscoveryBrowser,
    ServerAdvertisement,
    self_advertisement,
)

# A non-default port keeps these off the real 8771 and avoids colliding with
# another test (or a real clinic server) running on the same machine.
PORT = 8799


def _advert(machine_id: str = "srv-1", port: int = 8770) -> ServerAdvertisement:
    return ServerAdvertisement(
        hostname="clinic-server", port=port, fingerprint="AA:BB:CC:DD",
        clinic="Shifa Clinic", machine_id=machine_id, version="1.0.0",
        schema_version=1, address="127.0.0.1")


@pytest.fixture
def pair():
    """A broadcaster and a browser on the same multicast port."""
    browser = DiscoveryBrowser(port=PORT)
    broadcaster = DiscoveryBroadcaster(_advert(), port=PORT, interval_sec=0.3)
    if not browser.start():
        pytest.skip("multicast is not available in this environment")
    if not broadcaster.start():
        browser.stop()
        pytest.skip("could not start the discovery broadcaster")
    yield broadcaster, browser
    broadcaster.stop()
    browser.stop()


# ---------------------------------------------------------------------------
# the real round-trip
# ---------------------------------------------------------------------------


def test_a_browser_finds_a_broadcaster(pair):
    broadcaster, browser = pair
    time.sleep(0.8)                     # let at least one beacon land

    found = browser.servers()

    assert [s.machine_id for s in found] == ["srv-1"]
    assert found[0].clinic == "Shifa Clinic"
    assert found[0].port == 8770
    assert broadcaster.stats()["beacons"] >= 1
    assert browser.stats()["received"] >= 1


def test_a_probe_is_answered_immediately(pair):
    """probe() asks and waits, so it must not depend on the beacon interval."""
    _broadcaster, browser = pair

    found = browser.probe(timeout=3.0)

    assert [s.machine_id for s in found] == ["srv-1"]
    assert browser.stats()["probes"] >= 1


def test_the_on_found_callback_fires(pair):
    seen: list[ServerAdvertisement] = []
    broadcaster, browser = pair
    browser.on_found = seen.append

    browser.probe(timeout=3.0)
    time.sleep(0.6)

    assert seen, "on_found was never called"
    assert seen[0].machine_id == "srv-1"


def test_pick_returns_the_paired_server_when_preferred():
    browser = DiscoveryBrowser(port=PORT, enabled=False)
    browser._found = {
        "srv-a": _advert("srv-a"),
        "srv-b": _advert("srv-b"),
    }
    chosen = browser.pick(prefer_machine_id="srv-b")
    assert chosen is not None and chosen.machine_id == "srv-b"

    # With no preference it still returns something usable.
    any_server = browser.pick()
    assert any_server is not None


def test_forget_drops_a_server():
    browser = DiscoveryBrowser(port=PORT, enabled=False)
    browser._found = {"srv-a": _advert("srv-a")}
    assert len(browser.servers()) == 1

    browser.forget("srv-a")
    assert browser.servers() == []


def test_stale_servers_are_hidden_by_default():
    browser = DiscoveryBrowser(port=PORT, enabled=False)
    stale = _advert("srv-old")
    stale.seen_at = time.monotonic() - 3600      # an hour ago
    browser._found = {"srv-old": stale}

    assert stale.is_stale is True
    assert browser.servers() == [], "a stale server must not be offered"
    assert len(browser.servers(include_stale=True)) == 1


# ---------------------------------------------------------------------------
# advertisement integrity across the wire
# ---------------------------------------------------------------------------


def test_self_advertisement_describes_this_machine():
    advert = self_advertisement(port=8770, fingerprint="AA:BB", clinic="Shifa Clinic",
                                version="1.0.0", schema_version=1)
    assert advert.port == 8770
    assert advert.fingerprint == "AA:BB"
    assert advert.machine_id, "a machine id is required to be recognisable"
    # Loopback is excluded by design - advertising it would be useless to peers.
    assert advert.address != "127.0.0.1"


def test_a_broadcaster_can_update_its_advertisement(pair):
    broadcaster, browser = pair
    broadcaster.update(clinic="Renamed Clinic", port=8775)

    found = browser.probe(timeout=3.0)

    assert found, "no answer after the update"
    assert found[0].clinic == "Renamed Clinic"
    assert found[0].port == 8775


def test_a_disabled_browser_never_starts_a_socket():
    browser = DiscoveryBrowser(port=PORT, enabled=False)
    assert browser.start() is False
    assert browser.stats()["running"] is False
    browser.stop()


def test_a_disabled_broadcaster_never_beacons():
    broadcaster = DiscoveryBroadcaster(_advert(), port=PORT, enabled=False)
    assert broadcaster.start() is False
    assert broadcaster.stats()["running"] is False
    assert broadcaster.stats()["beacons"] == 0
    broadcaster.stop()


def test_garbage_on_the_wire_is_counted_and_ignored(pair):
    """A malformed beacon must not take the browser down."""
    _broadcaster, browser = pair

    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(b"not a shifa beacon at all", ("239.255.77.88", PORT))
    except OSError:
        pytest.skip("cannot send to the multicast group here")
    finally:
        sock.close()

    found = browser.probe(timeout=3.0)
    assert [s.machine_id for s in found] == ["srv-1"]
    assert browser.stats()["dropped"] >= 1
