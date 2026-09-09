"""Scanner registry.

Warden ships eight scanner adapters. The orchestrator only runs the ones that
are (a) installed on the machine and (b) relevant to the repo. Anything else
is reported as *skipped* with a reason - a scan with one available scanner is
still a useful scan.
"""

from __future__ import annotations

from warden.scanners.bandit_scan import BanditScanner
from warden.scanners.base import Scanner, ScannerError  # noqa: F401
from warden.scanners.checkov_scan import CheckovScanner
from warden.scanners.detect_secrets_scan import DetectSecretsScanner
from warden.scanners.gitleaks_scan import GitleaksScanner
from warden.scanners.npm_audit_scan import NpmAuditScanner
from warden.scanners.pip_audit_scan import PipAuditScanner
from warden.scanners.semgrep_scan import SemgrepScanner
from warden.scanners.trivy_scan import TrivyScanner

ALL_SCANNERS: list[type[Scanner]] = [
    DetectSecretsScanner,
    GitleaksScanner,
    BanditScanner,
    SemgrepScanner,
    PipAuditScanner,
    NpmAuditScanner,
    TrivyScanner,
    CheckovScanner,
]

REGISTRY: dict[str, type[Scanner]] = {cls.name: cls for cls in ALL_SCANNERS}


def get_scanner_class(name: str) -> type[Scanner]:
    try:
        return REGISTRY[name]
    except KeyError as exc:
        known = ", ".join(sorted(REGISTRY))
        raise KeyError(f"unknown scanner '{name}' (known: {known})") from exc


def instantiate(names: list[str] | None, timeout: int | None = None) -> list[Scanner]:
    """Build scanner instances for the requested names (or all known ones)."""
    if names:
        return [get_scanner_class(n)(timeout=timeout) for n in names]
    return [cls(timeout=timeout) for cls in ALL_SCANNERS]


__all__ = [
    "ALL_SCANNERS",
    "REGISTRY",
    "Scanner",
    "ScannerError",
    "get_scanner_class",
    "instantiate",
]
