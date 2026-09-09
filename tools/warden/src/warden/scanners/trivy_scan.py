"""Trivy adapter - container/IaC misconfigurations + dependency CVEs (optional)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from warden.facts import RepoFacts
from warden.models import Finding, Severity
from warden.scanners.base import Scanner


class TrivyScanner(Scanner):
    name = "trivy"
    display_name = "Trivy (containers/IaC/deps)"
    install_hint = "curl -sfL https://raw.githubusercontent.com/aquasecurity/trivy/" \
                   "main/contrib/install.sh | sh -s -- -b /usr/local/bin"
    default_timeout = 600

    def binary(self) -> str | None:
        return "trivy"

    def applies(self, facts: RepoFacts) -> bool:
        return bool(facts.containers) or bool(facts.iac) or bool(facts.manifests)

    def run(self, root: Path, workdir: Path) -> list[Finding]:  # noqa: ARG002
        argv = ["trivy", "fs", "--format", "json", "--quiet", str(root)]
        _rc, out, _err = self.cmd(argv, cwd=root, ok_codes=(0, 1))
        return self.parse(self.read_json(out, "trivy"), root)

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:
        out: list[Finding] = []
        for res in (data or {}).get("Results", []):
            target = res.get("Target")
            try:
                file_rel = Path(target).resolve().relative_to(root.resolve()).as_posix() \
                    if target else None
            except (ValueError, OSError):
                file_rel = target
            for v in res.get("Vulnerabilities", []):
                out.append(
                    Finding(
                        scanner="trivy",
                        rule_id=str(v.get("VulnerabilityID", "?")),
                        severity=Severity.from_any(v.get("Severity", "LOW")),
                        title=str(v.get("Title", "?"))[:200],
                        description=str(v.get("Description", ""))[:1500],
                        file=file_rel,
                        package=f"{v.get('PkgName', '?')}@{v.get('InstalledVersion', '?')}",
                        cve=str(v.get("VulnerabilityID")) if str(v.get("VulnerabilityID", ""))
                            .startswith("CVE") else None,
                        fix_hint=(f"Upgrade to >= {v['FixedVersion']}"
                                  if v.get("FixedVersion") else None),
                    )
                )
            for m in res.get("Misconfigurations", []):
                out.append(
                    Finding(
                        scanner="trivy",
                        rule_id=str(m.get("ID", "?")),
                        severity=Severity.from_any(m.get("Severity", "LOW")),
                        title=str(m.get("Title", "?"))[:200],
                        description=str(m.get("Description", ""))[:1500],
                        file=m.get("File") or file_rel,
                        line=m.get("CauseStartLine"),
                        fix_hint=m.get("Resolution"),
                    )
                )
        return out
