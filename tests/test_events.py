"""EventBus coverage.

The bus is how modules talk to each other without importing one another - which
is what makes lazy loading possible. It had no direct tests, so a regression in
dispatch order, cancellation or error isolation would have gone unnoticed.
"""

from __future__ import annotations

import threading

import pytest

from shifa.core.events import Event, EventBus, get_event_bus, reset_event_bus


@pytest.fixture
def bus():
    b = EventBus()
    yield b
    b.shutdown()


# ---------------------------------------------------------------------------
# basic dispatch
# ---------------------------------------------------------------------------


def test_publish_reaches_a_subscriber(bus):
    seen = []
    bus.subscribe("patient.created", seen.append)

    delivered = bus.publish("patient.created", {"id": 7})

    assert delivered == 1
    assert len(seen) == 1
    event = seen[0]
    assert isinstance(event, Event)
    assert event.name == "patient.created"
    assert event.get("id") == 7
    assert event.get("missing", "fallback") == "fallback"


def test_publish_with_no_subscribers_returns_zero(bus):
    assert bus.publish("nobody.listens") == 0


def test_higher_priority_handlers_run_first(bus):
    order = []
    bus.subscribe("x", lambda e: order.append("low"), priority=0)
    bus.subscribe("x", lambda e: order.append("high"), priority=10)
    bus.subscribe("x", lambda e: order.append("mid"), priority=5)

    bus.publish("x")
    assert order == ["high", "mid", "low"]


def test_one_failing_handler_does_not_stop_the_others(bus):
    reached = []

    def explode(_event):
        raise RuntimeError("handler blew up")

    bus.subscribe("x", explode, priority=10)
    bus.subscribe("x", lambda e: reached.append("second"), priority=0)

    # A broken subscriber must not take the whole publish down with it.
    bus.publish("x")
    assert reached == ["second"]


def test_unsubscribe_and_cancel_both_stop_delivery(bus):
    first, second = [], []
    sub_a = bus.subscribe("x", first.append)
    sub_b = bus.subscribe("x", second.append)
    assert bus.subscriber_count("x") == 2

    sub_a.cancel()
    bus.publish("x")
    assert first == [], "a cancelled subscriber must not be called"
    assert len(second) == 1

    bus.unsubscribe("x", sub_b.token)
    bus.publish("x")
    assert len(second) == 1
    assert bus.subscriber_count("x") == 0


def test_cancelling_twice_is_harmless(bus):
    sub = bus.subscribe("x", lambda e: None)
    sub.cancel()
    sub.cancel()
    assert bus.subscriber_count("x") == 0


def test_clear_targets_one_topic_or_everything(bus):
    bus.subscribe("a", lambda e: None)
    bus.subscribe("b", lambda e: None)

    bus.clear("a")
    assert bus.subscriber_count("a") == 0
    assert bus.subscriber_count("b") == 1

    bus.clear()
    assert bus.subscriber_count() == 0


# ---------------------------------------------------------------------------
# isolation and lifecycle
# ---------------------------------------------------------------------------


def test_the_shared_bus_is_a_singleton_but_can_be_reset():
    reset_event_bus()
    first = get_event_bus()
    assert get_event_bus() is first

    reset_event_bus()
    assert get_event_bus() is not first
    reset_event_bus()


def test_wildcard_subscriber_sees_a_whole_topic_family(bus):
    seen = []
    bus.subscribe("patient.*", seen.append)

    bus.publish("patient.created")
    bus.publish("patient.updated")
    bus.publish("invoice.paid")          # outside the family

    assert [e.name for e in seen] == ["patient.created", "patient.updated"]


def test_a_wildcard_handler_runs_after_an_exact_one(bus):
    order = []
    bus.subscribe("patient.created", lambda e: order.append("exact"))
    bus.subscribe("patient.*", lambda e: order.append("wildcard"), priority=-1)

    bus.publish("patient.created")
    assert order == ["exact", "wildcard"]


def test_stats_counts_publications_per_topic(bus):
    bus.subscribe("x", lambda e: None)
    bus.publish("x")
    bus.publish("x")
    bus.publish("y")

    stats = bus.stats()
    assert stats["x"] == 2
    assert stats["y"] == 1
    # subscriber counts come from subscriber_count(), not stats()
    assert bus.subscriber_count("x") == 1
    assert bus.subscriber_count() == 1


def test_shutdown_stops_the_worker_and_is_idempotent(bus):
    bus.subscribe("x", lambda e: None)
    bus.shutdown()
    bus.shutdown()          # must not raise


def test_publish_async_completes_on_a_worker_thread(bus):
    done = threading.Event()
    seen = []

    def handler(event):
        seen.append(event.get("n"))
        done.set()

    bus.subscribe("async.topic", handler)
    future = bus.publish_async("async.topic", {"n": 42})

    assert done.wait(timeout=5.0), "async handler never ran"
    future.result(timeout=5.0)
    assert seen == [42]


def test_source_is_recorded_on_the_event(bus):
    seen = []
    bus.subscribe("x", seen.append)
    bus.publish("x", source="billing")
    assert seen[0].source == "billing"
