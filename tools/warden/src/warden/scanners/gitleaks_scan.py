"""Gitleaks adapter - git-history + working-tree secret scanning.

Used automatically when the gitleaks binary is on PATH. Gitleaks' rule set
(1,000+ patterns, incl. live-verification options) complements
detect-secrets' entropy approach.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from warden.facts import RepoFacts
from warden.models import Finding, Severity, mask_secret
from warden.scanners.base import Scanner, parse_json_file

_CRITICAL_RULES = ("private-key", "private_key")
_HIGH_HINTS = (
    "aws", "token", "secret", "key", "password", "credential", "pat",
    "github", "slack", "jwt", "npm", "heroku", "stripe",
)


class GitleaksScanner(Scanner):
    name = "gitleaks"
    display_name = "Gitleaks (secrets)"
    install_hint = ("download from https://github.com/gitleaks/gitleaks/releases "
                    "or: brew install gitleaks")
    default_timeout = 300

    def binary(self) -> str | None:
        return "gitleaks"

    def run(self, root: Path, workdir: Path) -> list[Finding]:
        report = workdir / "gitleaks-report.json"
        argv = [
            "gitleaks", "detect",
            "--source", str(root),
            "--no-git",
            "--report-format", "json",
            "--report-path", str(report),
            "--no-banner",
            "--exit-code", "0",
        ]
        _rc, _out, _err = self.cmd(argv, cwd=root, ok_codes=(0, 1))
        data = parse_json_file(report, "gitleaks report")
        return self.parse(data, root)

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:  # noqa: ARG004
        out: list[Finding] = []
        for f in data or []:
            rule = str(f.get("RuleID", "unknown"))
            if rule in _CRITICAL_RULES:
                sev = Severity.CRITICAL
            elif any(h in rule.lower() for h in _HIGH_HINTS):
                sev = Severity.HIGH
            else:
                sev = Severity.MEDIUM
            start_line = f.get("StartLine")
            file = f.get("File") or ""
            try:
                file = Path(file).resolve().relative_to(root.resolve()).as_posix()
            except (ValueError, OSError):
                pass
            out.append(
                Finding(
                    scanner="gitleaks",
                    rule_id=rule,
                    severity=sev,
                    title=f"Secret detected: {rule}",
                    description=str(f.get("Description", ""))[:500],
                    file=file or None,
                    line=start_line,
                    fix_hint="Rotate the credential, remove it from the repo and "
                             "git history (git filter-repo / BFG).",
                    confidence=8,
                    extra={"sample": mask_secret(f.get("Secret", ""))},
                )
            )
        return out
