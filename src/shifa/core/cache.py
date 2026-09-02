"""Small, fast, thread-safe caches.

Two flavours:

* :class:`TTLCache`  - bounded LRU with optional per-entry expiry.
* :func:`cached_call` - memoisation helper with a lock per key, so a cache
  miss under concurrency runs the loader once, not once per waiting thread.

Both are used to keep the UI responsive (repeat searches, lookup tables) while
guaranteeing memory stays bounded on a modest machine.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from functools import wraps
from typing import Any, Generic, TypeVar

__all__ = ["CacheStats", "TTLCache", "cached_call", "clear_all_caches"]

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")

_REGISTRIES: list[TTLCache] = []
_REGISTRY_LOCK = threading.RLock()


@dataclass(slots=True)
class CacheStats:
    hits: int = 0
    misses: int = 0
    evictions: int = 0
    expirations: int = 0

    @property
    def ratio(self) -> float:
        total = self.hits + self.misses
        return round(self.hits / total, 4) if total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"hits": self.hits, "misses": self.misses, "evictions": self.evictions,
                "expirations": self.expirations, "hit_ratio": self.ratio}


class TTLCache(Generic[K, V]):
    """Bounded LRU cache with optional TTL, safe across threads."""

    def __init__(self, maxsize: int = 1024, ttl: float | None = None,
                 name: str = "cache") -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        self._data: OrderedDict[K, tuple[V, float]] = OrderedDict()
        self._maxsize = maxsize
        self._ttl = ttl
        self._lock = threading.RLock()
        self._stats = CacheStats()
        self.name = name
        with _REGISTRY_LOCK:
            _REGISTRIES.append(self)

    # -- core API -----------------------------------------------------------
    def get(self, key: K, default: V | None = None) -> V | Any:
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self._stats.misses += 1
                return default
            value, expires = item
            if expires and now >= expires:
                del self._data[key]
                self._stats.expirations += 1
                self._stats.misses += 1
                return default
            self._data.move_to_end(key)
            self._stats.hits += 1
            return value

    def set(self, key: K, value: V, *, ttl: float | None = None) -> None:
        effective = self._ttl if ttl is None else ttl
        expires = time.monotonic() + effective if effective else 0.0
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
            self._data[key] = (value, expires)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)
                self._stats.evictions += 1

    def pop(self, key: K, default: V | None = None) -> V | Any:
        with self._lock:
            item = self._data.pop(key, None)
            return default if item is None else item[0]

    def invalidate(self, key: K) -> bool:
        with self._lock:
            return self._data.pop(key, None) is not None

    def invalidate_prefix(self, prefix: str) -> int:
        """Drop every key starting with ``prefix`` (e.g. ``patient:``)."""
        with self._lock:
            doomed = [k for k in self._data if isinstance(k, str) and k.startswith(prefix)]
            for key in doomed:
                del self._data[key]
            return len(doomed)

    def clear(self) -> int:
        with self._lock:
            count = len(self._data)
            self._data.clear()
            return count

    def keys(self) -> list[K]:
        with self._lock:
            return list(self._data)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __contains__(self, key: K) -> bool:
        sentinel = object()
        return self.get(key, sentinel) is not sentinel  # type: ignore[arg-type]

    @property
    def maxsize(self) -> int:
        return self._maxsize

    def resize(self, maxsize: int) -> None:
        """Shrink or grow the bound, evicting immediately when shrinking."""
        if maxsize < 1:
            raise ValueError("maxsize must be >= 1")
        with self._lock:
            self._maxsize = maxsize
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)
                self._stats.evictions += 1

    def stats(self) -> CacheStats:
        """A snapshot of the counters.

        ``CacheStats`` is a slotted dataclass, so the counters are copied field
        by field - ``dataclasses.replace`` is avoided because it would need the
        lock held across construction.
        """
        with self._lock:
            live = self._stats
            return CacheStats(hits=live.hits, misses=live.misses,
                              evictions=live.evictions,
                              expirations=live.expirations)

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"TTLCache(name={self.name!r}, size={len(self)}/{self._maxsize}, ttl={self._ttl})"


def cached_call(
    cache: TTLCache,
    key: str,
    loader: Callable[[], V],
    *,
    ttl: float | None = None,
) -> V:
    """Return ``cache[key]``, computing it with ``loader`` at most once.

    A per-key lock prevents a thundering herd of duplicate loads when several
    threads miss on the same key simultaneously.
    """
    sentinel: Any = object()
    value = cache.get(key, sentinel)
    if value is not sentinel:
        return value  # type: ignore[no-any-return]

    lock = _key_lock(key)
    with lock:
        value = cache.get(key, sentinel)
        if value is not sentinel:
            return value  # type: ignore[no-any-return]
        result = loader()
        cache.set(key, result, ttl=ttl)
        return result


_KEY_LOCKS: dict[str, threading.Lock] = {}
_KEY_LOCKS_GUARD = threading.Lock()


def _key_lock(key: str) -> threading.Lock:
    with _KEY_LOCKS_GUARD:
        if len(_KEY_LOCKS) > 4096:      # bounded; avoids unbounded growth
            _KEY_LOCKS.clear()
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[key] = lock
        return lock


def memoize(cache: TTLCache, key_fn: Callable[..., str] | None = None):
    """Decorator version of :func:`cached_call`."""

    def decorator(fn: Callable[..., V]) -> Callable[..., V]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> V:
            if key_fn is not None:
                key = key_fn(*args, **kwargs)
            else:
                key = f"{fn.__qualname__}:{args!r}:{sorted(kwargs.items())!r}"
            return cached_call(cache, key, lambda: fn(*args, **kwargs))

        wrapper.cache = cache  # type: ignore[attr-defined]
        return wrapper

    return decorator


def clear_all_caches() -> int:
    """Empty every registered cache. Used on logout and in tests."""
    total = 0
    with _REGISTRY_LOCK:
        for cache in list(_REGISTRIES):
            total += cache.clear()
    with _KEY_LOCKS_GUARD:
        _KEY_LOCKS.clear()
    return total


def cache_report() -> dict[str, dict[str, Any]]:
    """Per-cache diagnostics for the Settings > Performance panel."""
    with _REGISTRY_LOCK:
        return {
            c.name: {**c.stats().as_dict(), "size": len(c), "maxsize": c.maxsize}
            for c in _REGISTRIES
        }
