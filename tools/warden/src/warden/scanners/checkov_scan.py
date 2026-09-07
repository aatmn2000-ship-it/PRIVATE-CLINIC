"""Checkov adapter - IaC policy checks (Terraform, K8s, CloudFormation, ...) (optional)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from warden.facts import RepoFacts
from warden.models import Finding, Severity
from warden.scanners.base import Scanner


class CheckovScanner(Scanner):
    name = "checkov"
    display_name = "Checkov (IaC)"
    install_hint = "pip install checkov"
    default_timeout = 600

    def binary(self) -> str | None:
        return "checkov"

    def applies(self, facts: RepoFacts) -> bool:
        return bool(facts.iac) or bool(facts.containers)

    def run(self, root: Path, workdir: Path) -> list[Finding]:  # noqa: ARG002
        argv = ["checkov", "-d", str(root), "-o", "jsonquiet"]
        _rc, out, _err = self.cmd(argv, cwd=root, ok_codes=(0, 1, 2))
        # checkov exit 2 = failures found (still parseable)
        return self.parse(self.read_json(out, "checkov"), root)

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:
        out: list[Finding] = []
        for r in (data or {}).get("results", []):
            if r.get("check_result", {}).get("failed") == "passed":
                continue
            line_range = r.get("file_line_range") or []
            line = line_range[0] if line_range else None
            file = r.get("file_path") or ""
            try:
                file = Path(file).resolve().relative_to(root.resolve()).as_posix()
            except (ValueError, OSError):
                file = str(file) if file else None
            out.append(
                Finding(
                    scanner="checkov",
                    rule_id=str(r.get("check_id", "?")),
                    severity=Severity.from_any(r.get("severity", "LOW")),
                    title=str(r.get("check_name", "?"))[:200],
                    description=str(r.get("guideline", {}).get("Summary", "") or "")[:1500],
                    file=file,
                    line=line,
                    fix_hint=(r.get("guideline", {}) or {}).get("Fix"),
                    extra={"impact": (r.get("guideline", {}) or {}).get("Impact")},
                )
            )
        return out
