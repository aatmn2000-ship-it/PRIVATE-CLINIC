"""Bandit adapter - Python static security analysis."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from warden.facts import RepoFacts
from warden.models import Finding, Severity
from warden.scanners.base import Scanner, ScannerError


#: bandit reports confidence as the strings LOW/MEDIUM/HIGH.
_BANDIT_CONFIDENCE = {"LOW": 3, "MEDIUM": 6, "HIGH": 9}


class BanditScanner(Scanner):
    name = "bandit"
    display_name = "Bandit (Python SAST)"
    install_hint = "pip install bandit"
    default_timeout = 300

    # Bandit matches --exclude globs against the scanned path, so directory
    # names must be expressed as globs (*/tests/*); a bare "tests" does not
    # match. The post-filter in run() re-applies the same list as a safety
    # net regardless of bandit version behavior.
    EXCLUDE_DIRS = (
        "tests", "test", "venv", ".venv", "env", "build", "dist",
        "node_modules", "__pycache__", ".tox", "docs", "packaging",
    )

    def binary(self) -> str | None:
        return "bandit"

    def applies(self, facts: RepoFacts) -> bool:
        return facts.languages.get("Python", 0) > 0

    def run(self, root: Path, workdir: Path) -> list[Finding]:  # noqa: ARG002
        argv = [
            "bandit", "-r", str(root), "-f", "json", "-q",
            "--exclude",
            ",".join(f"*/{d}/*" for d in self.EXCLUDE_DIRS),
        ]
        config = self.find_config(root)
        if config:
            argv += ["-c", config]
        _rc, out, _err = self.cmd(argv, cwd=root, ok_codes=(0, 1))
        data = self.read_json(out, "bandit")
        findings = self.parse(data, root)
        return [f for f in findings if not self._is_excluded(f.file)]

    @staticmethod
    def find_config(root: Path) -> Optional[str]:
        """Project bandit config (bandit does not auto-discover it)."""
        for name in ("bandit.yaml", "bandit.yml", "bandit.toml"):
            p = root / name
            if p.is_file():
                return str(p)
        return None

    def _is_excluded(self, rel_path: Optional[str]) -> bool:
        if not rel_path:
            return False
        parts = Path(rel_path).parts
        return any(p in self.EXCLUDE_DIRS for p in parts[:-1])

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:
        out: list[Finding] = []
        for r in (data or {}).get("results", []):
            file_rel = None
            raw_file = r.get("filename") or r.get("issue_filename") or ""
            try:
                file_rel = Path(raw_file).resolve().relative_to(root.resolve()).as_posix()
            except (ValueError, OSError):
                file_rel = str(raw_file) if raw_file else None
            cwe = (r.get("issue_cwe") or {}).get("id")
            confidence = _BANDIT_CONFIDENCE.get(
                str(r.get("issue_confidence", "")).upper())
            out.append(
                Finding(
                    scanner="bandit",
                    rule_id=str(r.get("test_id", "")),
                    severity=Severity.from_any(r.get("issue_severity", "LOW")),
                    title=f"{r.get('test_id', '?')} {r.get('test_name', '')}".strip(),
                    description=str(r.get("issue_text", "")),
                    file=file_rel,
                    line=r.get("line_number"),
                    fix_hint=(r.get("more_info") or None),
                    confidence=confidence,
                    extra={"cwe": cwe} if cwe else {},
                )
            )
        return out
