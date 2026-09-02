"""Presentation layer: shell, i18n, theme, widgets and the lazy UI modules.

This file must exist. Without it ``shifa.ui`` is an *implicit namespace package*,
which :func:`setuptools.find_packages` does not discover - so a wheel built from
this tree would install with no user interface at all, and PyInstaller would miss
the whole directory too. Every sibling package (``core``, ``net``, ``security``,
``services``) is a regular package for the same reason.

Nothing is imported here on purpose: pulling in PySide6 at package import time
would charge every start-up - including the headless CLI and the test suite -
for a Qt load it may not need. Submodules are imported by the callers that need
them, and the UI modules themselves are loaded lazily by
:mod:`shifa.core.lazy`.
"""

from __future__ import annotations

__all__: list[str] = []
