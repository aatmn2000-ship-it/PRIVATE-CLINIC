"""Project configuration: ``warden.toml`` at the repository root.

A scanned repository can tune Warden by dropping a ``warden.toml`` (or
``.warden.toml``) in its root:

    [scan]
    scanners = ["detect-secrets", "bandit", "semgrep", "pip-audit"]
    fail_on = "high"            # exit-1 threshold for CI
    max_details = 100           # findings rendered in detail in Markdown
    timeout = 600               # per-scanner timeout (seconds)
    # Path(s) to keep out of the scan - a directory name matched at any
    # depth, or a relative directory prefix (e.g. vendored third-party code).
    exclude = ["vendor", "tools/warden"]

    # Suppressions: known false positives / by-design patterns. Every entry
    # SHOULD carry a note - the report renders the whole suppression list,
    # because suppressing security findings without visible justification is
    # how scanners get turned into decoration.
    [[suppress]]
    scanner = "semgrep"
    rule = "warden-py-os-system"
    file = "src/shifa/environment.py"     # optional; glob supported (fnmatch)
    line = 250                            # optional exact line
    # line_range = [250, 260]             # optional range (alternative to line)
    note = "Static macOS dark-mode probe; compile-time constant command."

Precedence: explicit CLI flags > project config > Warden defaults.
Uses stdlib ``tomllib`` (Python 3.11+).
"""

from __future__ import annotations

import fnmatch
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

CONFIG_FILENAMES = ("warden.toml", ".warden.toml")


class ConfigError(Exception):
    pass


@dataclass
class Suppression:
    scanner: str
    rule: str
    file: Optional[str] = None            # exact path or glob
    line: Optional[int] = None
    line_range: Optional[tuple[int, int]] = None
    note: str = ""

    def matches(self, scanner: str, rule_id: str, file: Optional[str],
                line: Optional[int]) -> bool:
        if scanner != self.scanner:
            return False
        if self.rule != rule_id:
            return False
        if self.file is not None:
            if file is None:
                return False
            if not (fnmatch.fnmatch(file, self.file) or
                    fnmatch.fnmatch(file, self.file + "/*")):
                return False
        if self.line is not None:
            return line == self.line
        if self.line_range is not None:
            lo, hi = self.line_range
            return line is not None and lo <= line <= hi
        return True

    def describe(self) -> str:
        where = self.file or "(any file)"
        if self.line is not None:
            where += f":{self.line}"
        elif self.line_range is not None:
            where += f":{self.line_range[0]}-{self.line_range[1]}"
        return f"{self.scanner}/{self.rule} @ {where}"


@dataclass
class ProjectConfig:
    scanners: Optional[list[str]] = None
    fail_on: Optional[str] = None
    max_details: Optional[int] = None
    timeout: Optional[int] = None
    # Paths kept out of the scan (scope control, e.g. vendored third-party
    # code). Each entry is either a directory name (matched at any depth,
    # never the file name) or a relative directory prefix.
    exclude: list[str] = field(default_factory=list)
    suppressions: list[Suppression] = field(default_factory=list)
    source: Optional[str] = None  # path the config was loaded from, if any

    @classmethod
    def from_dict(cls, data: dict[str, Any], source: Optional[str] = None
                  ) -> "ProjectConfig":
        scan = data.get("scan", {}) or {}
        if not isinstance(scan, dict):
            raise ConfigError("[scan] must be a table")
        suppressions: list[Suppression] = []
        for i, s in enumerate(data.get("suppress", []) or []):
            if not isinstance(s, dict):
                raise ConfigError(f"[[suppress]] #{i} must be a table")
            missing = [k for k in ("scanner", "rule") if not s.get(k)]
            if missing:
                raise ConfigError(
                    f"[[suppress]] #{i} requires {', '.join(missing)}")
            lr = s.get("line_range")
            if lr is not None and (not isinstance(lr, (list, tuple))
                                   or len(lr) != 2):
                raise ConfigError(
                    f"[[suppress]] #{i} line_range must be [start, end]")
            suppressions.append(
                Suppression(
                    scanner=str(s["scanner"]),
                    rule=str(s["rule"]),
                    file=s.get("file"),
                    line=s.get("line"),
                    line_range=(int(lr[0]), int(lr[1])) if lr else None,
                    note=str(s.get("note", "")).strip(),
                )
            )
        unknown = set(data) - {"scan", "suppress"}
        if unknown:
            raise ConfigError(f"unknown top-level key(s): {', '.join(sorted(unknown))}")
        unknown_scan = set(scan) - {"scanners", "fail_on", "max_details", "timeout",
                                    "exclude"}
        if unknown_scan:
            raise ConfigError(
                f"unknown [scan] key(s): {', '.join(sorted(unknown_scan))}")
        exclude_raw = scan.get("exclude") or []
        if not isinstance(exclude_raw, list) or not all(
                isinstance(e, str) and e.strip() for e in exclude_raw):
            raise ConfigError("[scan] exclude must be a list of directory names")
        return cls(
            scanners=scan.get("scanners"),
            fail_on=scan.get("fail_on"),
            max_details=scan.get("max_details"),
            timeout=scan.get("timeout"),
            exclude=[e.strip() for e in exclude_raw],
            suppressions=suppressions,
            source=source,
        )


def find_config(root: Path) -> Optional[Path]:
    for name in CONFIG_FILENAMES:
        p = root / name
        if p.is_file():
            return p
    return None


def load_config(path: Optional[Path] = None, root: Optional[Path] = None
                ) -> ProjectConfig:
    """Load a config from an explicit path, or auto-discover at ``root``."""
    if path is None and root is not None:
        path = find_config(root)
    if path is None:
        return ProjectConfig()
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    return ProjectConfig.from_dict(data, source=str(path))


def apply_suppressions(
    findings: list,
    suppressions: list[Suppression],
) -> tuple[list, list[tuple[Any, str]]]:
    """Split findings into (kept, suppressed) where suppressed = [(finding, note)]."""
    if not suppressions:
        return list(findings), []
    kept: list = []
    suppressed: list[tuple[Any, str]] = []
    for f in findings:
        hit = next((s for s in suppressions
                    if s.matches(f.scanner, f.rule_id, f.file, f.line)), None)
        if hit is not None:
            suppressed.append((f, hit.note or "suppressed by project config"))
        else:
            kept.append(f)
    return kept, suppressed


def in_excluded_path(rel_path: Optional[str], exclude: list[str]) -> bool:
    """True if ``rel_path`` is inside any excluded path.

    Two entry forms are supported:
    - a single directory NAME (``"vendor"``) - matches at any depth, so
      ``vendor/x.py`` and ``src/generated/vendor/x.py`` are both dropped,
      but a file merely called ``vendor.py`` is not;
    - a relative directory PREFIX (``"tools/warden"``) - matches the
      leading path components, so ``tools/warden/src/x.py`` is dropped
      but ``src/tools/warden/x.py`` is not.
    """
    if not rel_path or not exclude:
        return False
    parts = Path(rel_path).parts
    for pattern in exclude:
        pparts = Path(pattern).parts
        if len(pparts) == 1:
            if pparts[0] in parts[:-1]:
                return True
        elif parts[: len(pparts)] == pparts:
            return True
    return False


__all__ = [
    "CONFIG_FILENAMES",
    "ConfigError",
    "ProjectConfig",
    "Suppression",
    "apply_suppressions",
    "in_excluded_path",
    "find_config",
    "load_config",
]
