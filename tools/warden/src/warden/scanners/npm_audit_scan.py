"""npm audit adapter - Node.js dependency CVE checking."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from warden.facts import RepoFacts
from warden.models import Finding, Severity
from warden.scanners.base import Scanner


class NpmAuditScanner(Scanner):
    name = "npm-audit"
    display_name = "npm audit (JS deps)"
    install_hint = "requires Node.js/npm (https://nodejs.org)"
    default_timeout = 300

    def binary(self) -> str | None:
        return "npm"

    def applies(self, facts: RepoFacts) -> bool:
        return "node-package" in facts.manifests

    def run(self, root: Path, workdir: Path) -> list[Finding]:  # noqa: ARG002
        if not (root / "package.json").exists():
            return []
        argv = ["npm", "audit", "--json", "--audit-level", "none"]
        # npm exit codes: 0 clean, 1 vulns found, 2 hard error
        _rc, out, _err = self.cmd(argv, cwd=root, ok_codes=(0, 1))
        return self.parse(self.read_json(out, "npm audit"), root)

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:  # noqa: ARG004
        out: list[Finding] = []
        vulns = (data or {}).get("metadata", {}).get("vulnerabilities")
        if vulns is None:
            vulns = (data or {}).get("vulnerabilities", {})
        for name, info in (vulns or {}).items():
            sev = Severity.from_any(info.get("severity", "LOW"))
            rng = info.get("range", "")
            url = None
            title = f"{name} {rng} has known vulnerabilities"
            for via in info.get("via", []) or []:
                if isinstance(via, dict):
                    if via.get("title"):
                        title = f"{name}: {via['title']}"[:200]
                    if via.get("url"):
                        url = str(via["url"])
            fix = info.get("fixAvailable")
            fix_hint = None
            if isinstance(fix, bool) and fix:
                fix_hint = "Run: npm audit fix"
            elif isinstance(fix, dict) and fix.get("name"):
                fix_hint = f"Upgrade to {fix.get('name')}@{fix.get('version')}"
            elif fix is False:
                fix_hint = "No fix available - check for a maintained fork or " \
                           "compensating controls."
            out.append(
                Finding(
                    scanner="npm-audit",
                    rule_id=name,
                    severity=sev,
                    title=title[:200],
                    description=f"npm audit: {name} (range: {rng}) is affected by "
                                f"one or more advisories." + (f" See {url}." if url else ""),
                    file="package.json",
                    package=name,
                    version=rng,
                    fix_hint=fix_hint,
                    extra={"url": url} if url else {},
                )
            )
        return out
