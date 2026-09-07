"""Small CLI helpers (kept separate to keep cli.py focused)."""

from __future__ import annotations

from warden.scanners import REGISTRY


def parse_comma_list(text: str) -> list[str]:
    return [item.strip() for item in (text or "").split(",") if item.strip()]


def validate_scanner_names(names: list[str]) -> list[str]:
    unknown = [n for n in names if n not in REGISTRY]
    if unknown:
        raise ValueError(
            f"unknown scanner(s): {', '.join(unknown)} "
            f"(known: {', '.join(sorted(REGISTRY))})"
        )
    return names


def validate_formats(fmts: list[str]) -> list[str]:
    allowed = {"markdown", "json", "sarif"}
    bad = [f for f in fmts if f not in allowed]
    if bad:
        raise ValueError(f"unknown format(s): {', '.join(bad)} "
                         f"(allowed: {', '.join(sorted(allowed))})")
    return fmts
