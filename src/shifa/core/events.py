"""In-process event bus.

Modules must not import each other. When billing needs to know that a patient
was registered, it subscribes to ``patient.created`` instead of importing the
patients module. This keeps the lazy-loading promise: an unloaded module
simply has no subscribers.

The bus is synchronous by default (predictable, easy to test) with an optional
background dispatch for work that must not block the UI thread.
"""

from __future__ import annotations

import threading
import weakref
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from shifa.core.logging_setup import get_logger

__all__ = ["Event", "EventBus", "Subscription", "get_event_bus", "reset_event_bus"]

_LOG = get_logger("events")

EventHandler = Callable[["Event"], None]


@dataclass(slots=True)
class Event:
    """A named notification with an arbitrary payload."""

    name: str
    data: dict[str, Any] = field(default_factory=dict)
    source: str = ""

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


@dataclass(slots=True)
class Subscription:
    """Handle returned by :meth:`EventBus.subscribe`; call it to unsubscribe."""

    bus: EventBus
    name: str
    token: int
    _alive: bool = True

    def cancel(self) -> None:
        if self._alive:
            self.bus.unsubscribe(self.name, self.token)
            self._alive = False

    __call__ = cancel


class EventBus:
    """Publish/subscribe hub with weak and strong handlers."""

    def __init__(self, *, max_workers: int = 4) -> None:
        self._handlers: dict[str, dict[int, EventHandler]] = defaultdict(dict)
        self._weak: dict[int, tuple[str, weakref.ref]] = {}
        self._lock = threading.RLock()
        self._token = 0
        self._executor: ThreadPoolExecutor | None = None
        self._max_workers = max_workers
        self._counts: dict[str, int] = defaultdict(int)
        # token -> (priority, insertion order). The priority argument used to be
        # sorted by reading `handler.priority`, which nothing ever set, so it was
        # silently discarded and every handler ran at priority 0.
        self._priorities: dict[int, tuple[int, int]] = {}

    # -- subscription -------------------------------------------------------
    def subscribe(
        self,
        name: str,
        handler: EventHandler,
        *,
        weak: bool = False,
        priority: int = 0,
    ) -> Subscription:
        """Register ``handler`` for ``name``.

        ``name`` may end with ``.*`` to receive a whole family of events.
        """
        with self._lock:
            self._token += 1
            token = self._token
            if weak:
                try:
                    ref = weakref.WeakMethod(handler)  # type: ignore[arg-type]
                except TypeError:
                    ref = weakref.ref(handler)  # type: ignore[arg-type]
                self._handlers[name][token] = handler  # placeholder replaced below
                self._weak[token] = (name, ref)
                self._handlers[name][token] = _make_weak_proxy(ref)  # type: ignore[arg-type]
            else:
                self._handlers[name][token] = handler
            self._priorities[token] = (int(priority), token)
            return Subscription(self, name, token)

    def unsubscribe(self, name: str, token: int) -> None:
        with self._lock:
            self._handlers.get(name, {}).pop(token, None)
            self._weak.pop(token, None)
            self._priorities.pop(token, None)

    def clear(self, name: str | None = None) -> None:
        with self._lock:
            if name is None:
                self._handlers.clear()
                self._weak.clear()
                self._priorities.clear()
            else:
                removed = self._handlers.pop(name, None) or {}
                for token in removed:
                    self._priorities.pop(token, None)
                for token, (owner, _ref) in list(self._weak.items()):
                    if owner == name:
                        self._weak.pop(token, None)
                        self._priorities.pop(token, None)

    def subscriber_count(self, name: str | None = None) -> int:
        with self._lock:
            if name is None:
                return sum(len(v) for v in self._handlers.values())
            return len(self._handlers.get(name, {}))

    # -- publishing ---------------------------------------------------------
    def publish(self, name: str, data: dict[str, Any] | None = None,
                *, source: str = "") -> int:
        """Dispatch synchronously. Returns how many handlers ran."""
        event = Event(name=name, data=dict(data or {}), source=source)
        ran = 0
        for handler in self._matching(name):
            try:
                handler(event)
                ran += 1
            except Exception:
                _LOG.exception("Event handler failed for %s", name,
                               extra={"context": {"event": name, "audit": True}})
        self._counts[name] += 1
        return ran

    def publish_async(self, name: str, data: dict[str, Any] | None = None,
                      *, source: str = "") -> Future:
        """Dispatch on the background pool; never blocks the caller."""
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers, thread_name_prefix="shifa-events")
        return self._executor.submit(self.publish, name, data, source=source)

    def _matching(self, name: str) -> list[EventHandler]:
        with self._lock:
            found: list[tuple[int, EventHandler]] = [
                (token, handler) for token, handler in self._handlers.get(name, {}).items()]
            # wildcard subscriptions: "patient.*" receives "patient.created"
            for pattern, handlers in self._handlers.items():
                if pattern != name and pattern.endswith(".*") and name.startswith(pattern[:-1]):
                    found.extend(handlers.items())
            # drop dead weak refs
            alive: list[tuple[int, EventHandler]] = []
            for token, handler in found:
                dead = getattr(handler, "__shifa_dead__", None)
                if dead is not None and dead():
                    continue
                alive.append((token, handler))
            # Higher priority first; ties keep subscription order.
            alive.sort(key=lambda pair: (-self._priorities.get(pair[0], (0, pair[0]))[0],
                                         self._priorities.get(pair[0], (0, pair[0]))[1]))
            return [handler for _token, handler in alive]

    # -- introspection ------------------------------------------------------
    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)

    def shutdown(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None
        self.clear()


def _make_weak_proxy(ref: weakref.ref) -> EventHandler:
    """Wrap a weak reference so a collected handler is skipped, not crashed on."""

    def proxy(event: Event) -> None:
        target = ref()
        if target is None:
            proxy.__shifa_dead__ = lambda: True  # type: ignore[attr-defined]
            return
        target(event)

    proxy.__shifa_dead__ = lambda: ref() is None  # type: ignore[attr-defined]
    return proxy


_bus: EventBus | None = None
_bus_lock = threading.RLock()


def get_event_bus() -> EventBus:
    global _bus
    with _bus_lock:
        if _bus is None:
            _bus = EventBus()
        return _bus


def reset_event_bus() -> None:
    global _bus
    with _bus_lock:
        if _bus is not None:
            _bus.shutdown()
        _bus = None
