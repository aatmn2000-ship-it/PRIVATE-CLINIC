"""Service layer.

Services own all business rules. They are plain Python objects with no Qt
imports, so every rule is testable headless and reusable from the LAN API.
"""

from __future__ import annotations

__all__ = [
    "accounts",
    "app_context",
    "appointments",
    "base",
    "billing",
    "clinical",
    "lab",
    "patients",
    "pharmacy",
    "reports",
    "staff",
    "users",
]
