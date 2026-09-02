"""Shifa Clinic Suite.

A standalone, modular, enterprise-grade clinic management desktop application
for private clinics in Pakistan.

Design pillars
--------------
* **Modular & lazy** - only the module the user is actively working in is
  imported and resident in memory. See :mod:`shifa.core.lazy`.
* **Resilient** - continuous autosave, crash guards, verified backups and a
  recovery path for every destructive operation.
* **Secure** - encrypted sensitive fields, strong password hashing, role based
  access control and an immutable audit trail.
* **Environmentally aware** - the application inspects the machine it runs on
  (OS, RAM, CPU, disk, locale, timezone, network) and tunes itself.
"""

from __future__ import annotations

from shifa.constants import CLINIC_NAME, CLINIC_OWNER
from shifa.version import __build__, __version__

__all__ = ["CLINIC_NAME", "CLINIC_OWNER", "__build__", "__version__"]
