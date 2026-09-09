"""Offline analysis engine.

No network, no API key: rule-based explanations, a transparent scoring model
for prioritization, and a facts-driven architecture review. This is the
default fallback - and the ground truth the LLM output is compared against.

Scoring model (0..100):

* base by severity: CRITICAL 88, HIGH 72, MEDIUM 48, LOW 28, INFO 10
* +8   secrets scanner, verified/high confidence
* +6   file in a sensitive area (auth, crypto, payment, network, admin, ...)
* +6   CWE in the "highly exploitable" set (injection, deserialization, ...)
* -4   a concrete fix is known (upgrade target, patch, ...)
* -3   only in tests/docs/examples
* -2   very common rule (>10 hits repo-wide - signal-to-noise discount)

The model is deliberately simple and inspectable: every bump is visible in the
rationale string attached to each finding.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from warden.facts import RepoFacts
from warden.models import AnalysisResult, Finding, Severity

_BASE_SCORE = {
    Severity.CRITICAL: 88,
    Severity.HIGH: 72,
    Severity.MEDIUM: 48,
    Severity.LOW: 28,
    Severity.INFO: 10,
}

# CWEs that typically mean "attacker-controlled input reaches a dangerous sink".
_HOT_CWE = {
    78, 89, 94, 95, 22, 59, 200, 201, 352, 502, 611, 79, 319, 918, 863, 287, 294,
}

_SENSITIVE_PATH_RE = re.compile(
    r"(auth|login|passwd|password|credential|security|crypto|crypt|token|secret"
    r"|api|admin|pay|billing|invoice|network|/net|socket|tls|ssl|/key|vault)",
    re.IGNORECASE,
)
_TEST_PATH_RE = re.compile(
    r"(^tests?/|/tests?/|_test\.|_tests\.|^docs/|/docs/|^examples?/|/examples?/|conftest)",
    re.IGNORECASE,
)

# rule_key -> (impact sentence, fix sentence). Covers the common bandit tests,
# a few CWEs and secret detectors; anything else gets a generic template.
_KB: dict[str, tuple[str, str]] = {
    "B101": ("assert used in library code.",
             "Replace assert with an explicit raise ValueError/PermissionError; "
             "asserts are stripped under `python -O`."),
    "B102": ("exec() runs arbitrary code from a string.",
             "Remove exec(); if dynamic execution is unavoidable, isolate it in "
             "a sandboxed interpreter or process."),
    "B103": ("Untrusted input may reach a file operation.",
             "Validate/normalize the path and restrict it to an expected base "
             "directory before open()."),
    "B104": ("A socket is bound to all interfaces (0.0.0.0).",
             "Bind to 127.0.0.1 unless the service must be reachable from the "
             "network; if it must, put it behind auth/TLS."),
    "B105": ("A hardcoded password string was found.",
             "Move the credential to an environment variable or secret store; "
             "rotate the exposed value."),
    "B106": ("A hardcoded default password was found.",
             "Never ship a default credential; require one to be set at first "
             "run and generate keys fresh."),
    "B107": ("A hardcoded password file location was found.",
             "Keep secret paths out of source; derive them from config at runtime."),
    "B108": ("A hardcoded temporary directory was used.",
             "Use tempfile.mkdtemp() (private, 0700) instead of a fixed /tmp path."),
    "B109": ("confstr() can be influenced by environment in some builds.",
             "Prefer platform-independent paths from os.path/tempfile APIs."),
    "B110": ("try/except: pass silently swallows errors.",
             "At minimum log the exception; silent swallowing hides outages and "
             "security events."),
    "B112": ("try/except: continue hides failures in loops.",
             "Log and count skipped iterations instead of silently continuing."),
    "B201": ("Flask debug mode is enabled in code.",
             "Disable debug in production (env-driven); the Werkzeug debugger "
             "allows arbitrary code execution."),
    "B301": ("pickle deserializes untrusted data and can execute code.",
             "Switch to JSON/MessagePack/protobuf for untrusted input; never "
             "pickle data that crosses a trust boundary."),
    "B303": ("A weak MAC/cipher mode may be in use.",
             "Use HMAC-SHA256 (or SHA-512) for integrity; avoid MD5/SHA1-based "
             "MACs."),
    "B304": ("An insecure or weak cipher/mode may be used.",
             "Use AES-GCM or ChaCha20-Poly1305 with unique nonces; drop CBC/ECB "
             "and RC4."),
    "B307": ("input() executes data from the user.",
             "Do not pass user input to eval/exec; parse it as structured data."),
    "B311": ("random is not cryptographically secure.",
             "Use the `secrets` module (or `secrets.token_bytes`) for tokens, "
             "nonces and anything an attacker could predict."),
    "B404": ("Importing the pickle module.",
             "Just importing pickle is a flag - make sure unpickling never "
             "touches untrusted data."),
    "B501": ("An outgoing request does not enforce TLS.",
             "Use https:// and verify certificates."),
    "B503": ("SSH connection without host key verification.",
             "Enable host key checking (known_hosts / paramiko AutoAddPolicy "
             "only for first-time setup)."),
    "B504": ("HTTPS request with certificate verification disabled.",
             "Remove verify=False; fix the CA bundle instead."),
    "B505": ("Requests call without an explicit timeout.",
             "Always set timeout= on requests to avoid hangs and resource "
             "exhaustion."),
    "B506": ("urllib.urlopen follows redirects into untrusted URLs.",
             "Use a session with limited redirects and verify=True; validate "
             "the final URL scheme/host."),
    "B602": ("subprocess with shell=True on a fixed command.",
             "Pass the argument list directly (shell=False); it is only safe "
             "if no part of the command is attacker-influenced."),
    "B603": ("subprocess call - verify no untrusted input reaches the command.",
             "Use shell=False with an argv list; validate any dynamic parts "
             "against an allowlist."),
    "B604": ("subprocess with input= and shell=True.",
             "Use shell=False; the stdin data can still be dangerous with a "
             "shell in front."),
    "B605": ("subprocess with check=True (informational for exceptions).",
             "Handle CalledProcessError explicitly so failures are not "
             "silently ignored."),
    "B606": ("subprocess with shell=True and a dynamic command.",
             "Command injection risk: never interpolate user input into a "
             "shell string; use an argv list."),
    "B607": ("partial-path subprocess call (relative binary).",
             "Use the absolute path or rely on PATH resolution deliberately; "
             "partial paths can be hijacked via CWD."),
    "B608": ("SQL statement built with string formatting.",
             "Use parameterized queries (placeholders) instead of % or f-string "
             "interpolation."),
    "B701": ("jinja2 autoescape disabled / unsafe template render.",
             "Keep autoescape on; never render user-controlled templates."),
    "B702": ("An unvalidated URL may be fetched (SSRF risk).",
             "Validate scheme/host against an allowlist before fetching."),
    "B703": ("yaml.load without a SafeLoader can construct objects.",
             "Use yaml.safe_load for untrusted content."),
    "B706": ("use of md5 hash for security purposes.",
             "Use SHA-256+ or a KDF (bcrypt/scrypt/argon2) depending on the use "
             "case."),
    "B911": ("A function with a default mutable/unsafe argument pattern.",
             "Follow the flagged rule; typically pass None and build defaults "
             "inside the function."),
    "78": ("OS command injection: user input can shape a shell command.",
           "Never build shell strings from input; use argv lists and allowlists."),
    "89": ("SQL injection: user input can alter the query.",
           "Use parameterized queries or an ORM; never concatenate input into "
           "SQL."),
    "94": ("Code injection: input reaches eval/exec-like sinks.",
           "Remove dynamic code execution; parse structured data instead."),
    "22": ("Path traversal: input can escape the intended directory.",
           "Canonicalize and prefix-check paths against a base directory."),
    "502": ("Insecure deserialization can lead to code execution.",
           "Use data formats without code (JSON) and validate schemas."),
    "352": ("Missing anti-CSRF protection on state-changing requests.",
           "Add CSRF tokens and SameSite cookies."),
    "319": ("Cleartext transmission of sensitive data.",
           "Enforce TLS for any traffic carrying credentials or patient/PII data."),
    "918": ("Server-side request forgery: the server fetches user-supplied URLs.",
           "Allowlist the hosts/schemes the server may contact."),
    # Warden's own bundled semgrep rules.
    "warden-py-os-system": ("A command is executed through the system shell.",
                            "If the command is a fully static string this is low "
                            "risk - still prefer subprocess with an argv list, and "
                            "never interpolate user input."),
    "warden-py-command-injection": ("A subprocess call runs a shell with shell=True.",
                                    "Pass the argv list directly (shell=False); "
                                    "validate any dynamic parts against an allowlist."),
    "warden-py-sql-injection": ("SQL is built by string interpolation.",
                                "Use parameterized queries with placeholders."),
    "warden-py-eval-exec": ("Dynamic code execution via eval()/exec().",
                            "Remove it or feed it only from code, never from input."),
    "warden-py-unsafe-deserialization": ("Untrusted data may be deserialized with a "
                                         "format that can execute code.",
                                         "Use JSON or yaml.safe_load."),
    "warden-py-flask-debug": ("Web debug mode is enabled in code.",
                              "Disable debug outside local development; the debugger "
                              "allows code execution."),
    "warden-py-tls-verify-disabled": ("TLS certificate verification is turned off.",
                                      "Keep verify=True; fix the CA bundle instead."),
    "warden-py-bind-all-interfaces": ("A socket/service is bound to 0.0.0.0.",
                                      "Confirm the service has authentication before "
                                      "exposing it; bind to localhost when possible."),
    "warden-py-hardcoded-credential": ("A credential-shaped value is hardcoded.",
                                       "Move it to environment/config and rotate it."),
    "warden-py-weak-hash": ("MD5/SHA-1 used for a security-relevant purpose.",
                            "Use SHA-256+ or a KDF (bcrypt/scrypt/argon2)."),
    "warden-py-nondeterministic-random": ("Non-cryptographic randomness may be used "
                                          "for a security value.",
                                          "Use the `secrets` module for tokens/nonces."),
    "warden-py-hardcoded-tmp-path": ("A predictable world-writable /tmp path is used.",
                                     "Use tempfile.mkdtemp() (private, 0700)."),
    "warden-js-eval": ("JavaScript eval() executes dynamic code.",
                       "Remove it; parse structured data instead."),
    "warden-js-shell-exec": ("A shell command is built with template-literal "
                             "interpolation.",
                             "Use execFile/spawn with an argv array."),
}

_SECRET_SCANNERS = {"detect-secrets", "gitleaks"}


class HeuristicAnalyzer:
    name = "heuristic (offline)"

    def analyze(self, findings: list[Finding], facts: RepoFacts) -> AnalysisResult:
        rule_counts = Counter(f.rule_id for f in findings)
        result = AnalysisResult(provider=self.name)
        for f in findings:
            fp = f.fingerprint()
            result.explanations[fp] = self._explain(f)
            score, rationale = self._score(f, rule_counts)
            result.priorities[fp] = (score, rationale)
        result.architecture_review = self._architecture_review(facts, findings)
        return result

    # ------------------------------------------------------------------ #
    # Prioritization
    # ------------------------------------------------------------------ #
    def _score(self, f: Finding, rule_counts: Counter) -> tuple[int, str]:
        score = _BASE_SCORE[f.severity]
        why = [f"base {score} ({f.severity.value})"]

        if f.scanner in _SECRET_SCANNERS:
            score += 8
            why.append("+8 secret credential")
        cwe = self._cwe(f)
        if cwe in _HOT_CWE:
            score += 6
            why.append(f"+6 high-risk CWE-{cwe}")
        if f.file and _SENSITIVE_PATH_RE.search(f.file):
            score += 6
            why.append("+6 sensitive area")
        if f.fix_hint or f.package:
            score -= 4
            why.append("-4 concrete fix available")
        if f.file and _TEST_PATH_RE.search(f.file):
            score -= 3
            why.append("-3 tests/docs only")
        if rule_counts.get(f.rule_id, 0) > 10:
            score -= 2
            why.append(f"-2 common rule ({rule_counts[f.rule_id]} hits)")

        score = max(5, min(99, score))
        return score, "; ".join(why)

    @staticmethod
    def _cwe(f: Finding) -> int | None:
        cwe = f.extra.get("cwe")
        if isinstance(cwe, int):
            return cwe
        if isinstance(cwe, str):
            m = re.search(r"(\d+)", cwe)
            if m:
                return int(m.group(1))
        m = re.search(r"CWE-(\d+)", f.rule_id or "")
        return int(m.group(1)) if m else None

    # ------------------------------------------------------------------ #
    # Explanations
    # ------------------------------------------------------------------ #
    def _explain(self, f: Finding) -> str:
        kb = _KB.get(f.rule_id)
        if kb is None:
            # Semgrep rule ids look like "python.lang.security.audit.b104_bind..."
            # - walk the dotted parts to find a KB entry.
            for part in reversed(str(f.rule_id).split(".")):
                if part in _KB:
                    kb = _KB[part]
                    break
        if kb:
            impact, fix = kb
        else:
            impact = self._generic_impact(f)
            fix = f.fix_hint or "Review the flagged code and apply the scanner's " \
                               "recommended remediation."
        where = f" ({f.file}:{f.line})" if f.file and f.line is not None else (
            f" ({f.file})" if f.file else "")
        parts = [f"[{f.scanner}/{f.rule_id}] {f.title} - {impact}"]
        if f.description and f.description not in impact:
            parts.append(f.description[:400])
        parts.append(f"Location{where}. Recommended fix: {fix}")
        return " ".join(parts)

    @staticmethod
    def _generic_impact(f: Finding) -> str:
        if f.scanner in _SECRET_SCANNERS:
            return ("A credential-shaped value was found in the repository. If real, "
                    "it can be used against the associated account or service.")
        if f.package:
            return (f"A known vulnerability in dependency {f.package}"
                    + (f"=={f.version}" if f.version else "") + ".")
        return f"Automated analysis flagged a potential {f.severity.value.lower()} issue."

    # ------------------------------------------------------------------ #
    # Architecture review
    # ------------------------------------------------------------------ #
    def _architecture_review(self, facts: RepoFacts, findings: list[Finding]) -> str:
        lines: list[str] = []
        counts: Counter = Counter(f.scanner for f in findings)
        sev_counts: Counter = Counter(f.severity.value for f in findings)

        lines.append(f"**Stack.** {facts.brief()}")

        # Dependency posture.
        n_manifests = len(facts.manifests)
        if n_manifests:
            pinned = []
            for kind, rel in facts.manifests.items():
                if kind == "python-requirements":
                    try:
                        text = (Path(facts.root) / rel).read_text(encoding="utf-8",
                                                                  errors="ignore")
                        reqs = [ln.strip() for ln in text.splitlines()
                                if ln.strip() and not ln.strip().startswith("#")]
                        unpinned = [r for r in reqs if not re.search(r"(==|===|~>)", r)]
                        pinned.append(
                            f"{rel}: {len(reqs)} requirements, {len(unpinned)} unpinned"
                        )
                    except OSError:
                        pass
            manifest_names = ", ".join(sorted(facts.manifests))
            if pinned:
                dep_detail = " ; ".join(pinned) + (
                    ". Unpinned ranges drift over time - pin exact versions for "
                    "reproducible, auditable builds."
                )
            else:
                dep_detail = "Pin exact versions for reproducible, auditable builds."
            lines.append(
                f"**Dependencies.** {n_manifests} manifest(s) ({manifest_names}). {dep_detail}"
            )
        else:
            lines.append("**Dependencies.** No dependency manifests detected.")

        # CI / release hygiene.
        if facts.ci:
            lines.append(f"**CI/CD.** {', '.join(facts.ci)} detected - good: security "
                         "checks can be enforced there. Make sure Warden (or equivalent) "
                         "runs on every PR.")
        else:
            lines.append("**CI/CD.** No CI configuration detected. For a repo that "
                         "ships software, add a pipeline that runs tests + security "
                         "scanning on every push/PR.")

        # Secrets posture.
        n_secret_findings = counts.get("detect-secrets", 0) + counts.get("gitleaks", 0)
        if facts.secret_like_files:
            lines.append(
                f"**Secrets posture.** {n_secret_findings} secret finding(s); "
                f"{len(facts.secret_like_files)} file(s) with secret-shaped names "
                f"({', '.join(facts.secret_like_files[:3])}...). Ensure those are "
                "git-ignored templates, never committed real values, and that any "
                "historically committed credential has been rotated."
            )
        elif n_secret_findings:
            lines.append(f"**Secrets posture.** {n_secret_findings} secret finding(s) "
                         "reported by scanners - verify and rotate.")
        else:
            lines.append("**Secrets posture.** No secret-shaped files or findings. "
                         "Keep it that way: .env templates only, real keys in the "
                         "OS keyring/vault.")

        # Crypto.
        if facts.uses_cryptography:
            suspicious = []
            if facts.crypto_usage.get("hashlib.md5/sha1"):
                suspicious.append("MD5/SHA-1 usage (hashlib.md5/sha1)")
            if facts.crypto_usage.get("non-crypto-random"):
                suspicious.append("math.random-style randomness (non-crypto `random` module)")
            if suspicious:
                lines.append(
                    f"**Crypto.** Cryptographic libraries in use ({facts.crypto_usage}). "
                    f"Watch items: {', '.join(suspicious)}. Use `secrets` for tokens and "
                    "SHA-256+ for any hash that protects security properties."
                )
            else:
                lines.append(f"**Crypto.** Cryptographic libraries in use "
                             f"({facts.crypto_usage}) with no obviously weak primitives "
                             "detected - still review nonce/key handling for AES-GCM.")
        else:
            lines.append("**Crypto.** No cryptographic library usage detected.")

        # Attack surface notes.
        notes: list[str] = []
        if facts.containers:
            notes.append(f"containerized ({', '.join(facts.containers[:2])})")
        if facts.iac:
            notes.append(f"IaC present ({', '.join(facts.iac[:2])})")
        if not (facts.containers or facts.iac):
            notes.append("no container or IaC definitions - the app runs on a host "
                         "directly, so host hardening is part of the security story")
        if counts:
            top_scanner = counts.most_common(1)[0]
            notes.append(f"most findings from {top_scanner[0]} ({top_scanner[1]})")
        lines.append("**Attack surface.** " + "; ".join(notes) + ".")

        # Verdict line.
        if not findings:
            lines.append("\n**Verdict.** No findings across the scanners that ran. "
                         "Re-run after significant changes and keep the pipeline "
                         "wired into CI.")
        else:
            lines.append(
                f"\n**Verdict.** {len(findings)} finding(s) "
                f"({sev_counts.get('CRITICAL', 0)} critical, "
                f"{sev_counts.get('HIGH', 0)} high, "
                f"{sev_counts.get('MEDIUM', 0)} medium, "
                f"{sev_counts.get('LOW', 0)} low). Prioritize the secret and "
                "high-severity items first, then the dependency upgrades."
            )
        return "\n\n".join(lines)
