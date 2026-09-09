"""pip-audit adapter - Python dependency CVE checking.

Audits every top-level ``requirements*.txt`` against PyPI's vulnerability
database (OSV). Severity is a documented heuristic because pip-audit does not
assign one: unfixed vulnerabilities are HIGH, fixable ones MEDIUM.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from warden.facts import RepoFacts
from warden.models import Finding, Severity
from warden.scanners.base import Scanner


class PipAuditScanner(Scanner):
    name = "pip-audit"
    display_name = "pip-audit (Python deps)"
    install_hint = "pip install pip-audit"
    default_timeout = 600

    def binary(self) -> str | None:
        return "pip-audit"

    def applies(self, facts: RepoFacts) -> bool:
        return "python-requirements" in facts.manifests

    def run(self, root: Path, workdir: Path) -> list[Finding]:  # noqa: ARG002
        reqs = sorted(root.glob("requirements*.txt"))[:5]
        if not reqs:
            return []
        all_findings: list[Finding] = []
        for req in reqs:
            argv = ["pip-audit", "-r", str(req), "--format", "json"]
            # exit 1 = vulnerabilities found
            _rc, out, _err = self.cmd(argv, cwd=root, ok_codes=(0, 1))
            all_findings.extend(self.parse(self.read_json(out, "pip-audit"), root, req.name))
        return all_findings

    @staticmethod
    def parse(data: Any, root: Path, req_name: str = "requirements.txt") -> list[Finding]:
        out: list[Finding] = []
        for dep in (data or {}).get("dependencies", []):
            name = dep.get("name", "?")
            version = dep.get("version", "unpinned")
            for vuln in dep.get("vulns", []):
                vid = str(vuln.get("id", "?"))
                cves = [a for a in vuln.get("aliases", []) if str(a).startswith("CVE")]
                fix = vuln.get("fix_version")
                sev = Severity.HIGH if not fix else Severity.MEDIUM
                title = f"{vid} in {name}=={version}"
                desc = str(vuln.get("description", ""))[:1500] or (
                    f"Known vulnerability {vid} affects {name} {version}."
                )
                out.append(
                    Finding(
                        scanner="pip-audit",
                        rule_id=vid,
                        severity=sev,
                        title=title[:200],
                        description=desc,
                        file=req_name,
                        package=name,
                        version=version,
                        cve=vid if vid.upper().startswith("CVE") else (cves[0] if cves else vid),
                        fix_hint=(f"Upgrade to >={fix}" if fix else
                                  "No fixed version yet - pin a safe alternative or "
                                  "compensate (sandbox, network isolation, WAF rule)."),
                        extra={"severity_basis": "heuristic (pip-audit reports no severity)"},
                    )
                )
        return out
