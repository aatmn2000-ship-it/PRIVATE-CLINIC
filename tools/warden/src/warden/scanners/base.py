"""Scanner adapter base class and shared helpers.

A *scanner* wraps one external security tool. Adapters keep a thin, uniform
contract so the orchestrator does not care which tool is underneath:

* ``available()`` - is the binary installed? (graceful skip with a hint)
* ``applies(facts)`` - is this tool relevant to this repo?
* ``run(root, workdir)`` - execute the tool and return normalized ``Finding``s.

Parsing lives in a separate ``parse(...)`` static method per scanner so it can
be unit-tested with fixture JSON without invoking the real tool.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, ClassVar, Optional

from warden.facts import RepoFacts  # noqa: F401  (re-exported for adapters)
from warden.models import Finding  # noqa: F401


class ScannerError(Exception):
    """A scanner ran but produced unusable output (or failed)."""


class Scanner(ABC):
    name: ClassVar[str] = "base"
    display_name: ClassVar[str] = "Base scanner"
    install_hint: ClassVar[str] = ""
    default_timeout: ClassVar[int] = 300

    def __init__(self, timeout: Optional[int] = None):
        self.timeout = timeout or self.default_timeout

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def binary(self) -> Optional[str]:
        """Executable required by this scanner, or None for pure-python ones."""
        return None

    def available(self) -> tuple[bool, str]:
        """(ok, reason). The reason doubles as the user-facing install hint."""
        b = self.binary()
        if b is None:
            return True, "ok"
        path = shutil.which(b)
        if path:
            return True, "ok"
        return False, f"binary '{b}' not found - install with: {self.install_hint}"

    def applies(self, facts: "RepoFacts") -> bool:  # noqa: ARG002
        """Whether this scanner is relevant for the given repository facts."""
        return True

    @abstractmethod
    def run(self, root: Path, workdir: Path) -> list[Finding]:
        """Run the tool on ``root`` and return normalized findings."""

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def cmd(
        self,
        argv: list[str],
        cwd: Path,
        timeout: Optional[int] = None,
        ok_codes: tuple[int, ...] = (0,),
    ) -> tuple[int, str, str]:
        """Run a subprocess; raise ScannerError on hard failure/timeout."""
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ScannerError(
                f"{self.display_name} timed out after {timeout or self.timeout}s"
            ) from exc
        except OSError as exc:
            raise ScannerError(f"{self.display_name} could not start: {exc}") from exc
        if proc.returncode not in ok_codes:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            detail = tail[-1] if tail else f"exit code {proc.returncode}"
            raise ScannerError(f"{self.display_name} failed: {detail}")
        return proc.returncode, proc.stdout, proc.stderr

    def read_json(self, text: str, what: str) -> Any:
        text = (text or "").strip()
        if not text:
            raise ScannerError(f"{what}: empty output")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ScannerError(f"{what}: invalid JSON ({exc})") from exc

    def rel(self, root: Path, path: str) -> str:
        """Make a path relative to root when possible."""
        try:
            p = Path(path)
            if p.is_absolute():
                return p.relative_to(root).as_posix()
            return p.as_posix()
        except (ValueError, OSError):
            return str(path)

    def snippet(self, root: Path, rel_path: Optional[str], line: Optional[int],
                context: int = 1) -> Optional[str]:
        """Read a small snippet around a finding's line (None if unavailable)."""
        if not rel_path or line is None:
            return None
        try:
            p = root / rel_path
            if not p.is_file():
                return None
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
            lo = max(0, line - 1 - context)
            hi = min(len(lines), line + context)
            return "\n".join(lines[lo:hi])
        except OSError:
            return None


def parse_json_file(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScannerError(f"{what}: could not read {path} ({exc})") from exc
