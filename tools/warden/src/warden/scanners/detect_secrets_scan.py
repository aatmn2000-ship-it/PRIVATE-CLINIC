"""detect-secrets adapter - entropy + pattern based credential detection.

Meta's detect-secrets is pure Python (pip installable) and needs no binary
download, which makes it the primary secrets scanner; gitleaks remains as an
alternative adapter when its binary is present.

CLI notes (v1.5+): ``scan`` requires the ``--baseline`` file to exist BEFORE
the run (it validates the path), the baseline must carry a ``version`` key,
and ``--force-use-all-plugins`` selects the full built-in plugin set. The
modern baseline stores only a *hash* of each secret (``hashed_secret``), so
the raw value never needs to be handled by Warden.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from warden.facts import RepoFacts  # noqa: F401
from warden.models import Finding, Severity, mask_secret
from warden.scanners.base import Scanner, ScannerError

# Modern baseline (>=1.4): plugin display type -> base severity.
_TYPE_SEVERITY = {
    "Private Key": Severity.CRITICAL,
    "AWS Access Key": Severity.HIGH,
    "AWS Chainable Temporary Key": Severity.HIGH,
    "Access Key": Severity.HIGH,
    "GitHub Token": Severity.HIGH,
    "Slack Token": Severity.HIGH,
    "Slack Webhook": Severity.HIGH,
    "JWT Token": Severity.HIGH,
    "Artifactory Token": Severity.HIGH,
    "Stripe API Key": Severity.HIGH,
    "Square OAuth": Severity.HIGH,
    "Mailchimp API Key": Severity.HIGH,
    "Twilio API Key": Severity.HIGH,
    "Heroku API Key": Severity.HIGH,
    "NPM Token": Severity.HIGH,
    "IBM Cloud IAM": Severity.HIGH,
    "IBM Cloud API Key": Severity.HIGH,
    "Basic Auth": Severity.HIGH,
    "Alchemy API Key": Severity.HIGH,
    "Hex High Entropy String": Severity.MEDIUM,
    "Base64 High Entropy String": Severity.MEDIUM,
}

# Legacy baselines (file -> plugin-class-name -> entries) still work.
_LEGACY_PLUGIN_SEVERITY = {
    "PrivateKeyDetector": Severity.CRITICAL,
    "AwsSecretKeyDetector": Severity.HIGH,
    "GithubTokenDetector": Severity.HIGH,
    "SlackDetector": Severity.HIGH,
    "SlackWebhookDetector": Severity.HIGH,
    "JwtTokenDetector": Severity.HIGH,
    "ArtifactCredentialDetector": Severity.HIGH,
    "HexHighEntropyString": Severity.MEDIUM,
    "Base64HighEntropyString": Severity.MEDIUM,
}


class DetectSecretsScanner(Scanner):
    name = "detect-secrets"
    display_name = "detect-secrets (secrets)"
    install_hint = "pip install detect-secrets"
    default_timeout = 300

    def binary(self) -> str | None:
        return "detect-secrets"

    def run(self, root: Path, workdir: Path) -> list[Finding]:
        baseline = workdir / "ds-baseline.json"
        # 1.5.0+ validates that the baseline path exists AND is parseable.
        version = self._detect_version()
        baseline.write_text(json.dumps({"version": version, "results": {}}),
                            encoding="utf-8")
        self.cmd(
            ["detect-secrets", "scan", "--force-use-all-plugins",
             "--baseline", str(baseline)],
            cwd=root,
            ok_codes=(0, 1),  # 1 = findings reported
        )
        try:
            data = json.loads(baseline.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ScannerError(f"detect-secrets: could not read baseline ({exc})") from exc
        return self.parse(data, root)

    def _detect_version(self) -> str:
        try:
            out = self.cmd(["detect-secrets", "--version"], cwd=Path.cwd())[1]
        except ScannerError:
            return "1.0.0"
        m = re.search(r"(\d+\.\d+\.\d+)", out or "")
        return m.group(1) if m else "1.0.0"

    @staticmethod
    def _severity_for(type_name: str, plugin_name: str) -> Severity:
        return (_TYPE_SEVERITY.get(type_name)
                or _LEGACY_PLUGIN_SEVERITY.get(plugin_name)
                or Severity.LOW)

    @staticmethod
    def parse(data: Any, root: Path) -> list[Finding]:  # noqa: ARG004
        out: list[Finding] = []
        # Modern format: {"results": {file: [ {type, line_number, ...} ]}}
        # Legacy format: {file: {plugin: [ {secret, lineno, ...} ]}}
        results = data.get("results", data) if isinstance(data, dict) else {}
        for rel_file, value in (results or {}).items():
            if isinstance(value, list):
                for e in value:
                    if not isinstance(e, dict):
                        continue
                    type_name = str(e.get("type", "Unknown"))
                    sev = DetectSecretsScanner._severity_for(type_name, type_name)
                    verified = bool(e.get("is_verified"))
                    lineno = e.get("line_number") or e.get("lineno")
                    out.append(_secret_finding("detect-secrets", type_name, sev,
                                               rel_file, lineno, verified,
                                               e.get("secret")))
            elif isinstance(value, dict):
                for plugin, entries in value.items():
                    for e in entries or []:
                        if not isinstance(e, dict):
                            continue
                        sev = DetectSecretsScanner._severity_for(
                            str(e.get("type", "")), str(plugin))
                        verified = bool(e.get("is_verified"))
                        out.append(_secret_finding("detect-secrets", str(plugin), sev,
                                                   rel_file, e.get("lineno"),
                                                   verified, e.get("secret")))
        return out


def _secret_finding(scanner: str, label: str, sev: Severity, rel_file: str,
                    lineno: Any, verified: bool, secret_value: Any) -> Finding:
    desc = (f"{label} detected a credential-shaped string in "
            f"{rel_file}:{lineno}. "
            + ("It passed live-verification." if verified else
               "It was not live-verified - may be a false positive.")
            + " Treat as compromised: rotate the credential and remove it from "
              "history.")
    return Finding(
        scanner=scanner,
        rule_id=label,
        severity=sev,
        title=f"Potential secret: {label}",
        description=desc,
        file=rel_file,
        line=int(lineno) if isinstance(lineno, (int, float)) else None,
        fix_hint="Move the value to an environment variable or secret store; "
                 "rotate it; scrub git history.",
        confidence=10 if verified else 5,
        extra={"sample": mask_secret(str(secret_value))} if secret_value else {},
    )
