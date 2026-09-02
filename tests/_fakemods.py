"""Fake modules used by the lazy-loading tests."""

from __future__ import annotations


class _Base:
    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.widget = object()

    def activate(self) -> None: ...

    def deactivate(self) -> None: ...

    def shutdown(self) -> None: ...


class Alpha(_Base): ...
class Beta(_Base): ...
class Gamma(_Base): ...
