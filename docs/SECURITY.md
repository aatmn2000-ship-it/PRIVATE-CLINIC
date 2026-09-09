# Security scanning (Warden)

This repository is scanned automatically by **Warden**, an AI-powered security
scanner that orchestrates open-source tools (detect-secrets, Gitleaks, Bandit,
Semgrep, pip-audit, npm audit, Trivy, Checkov), normalizes their findings, and
uses an LLM — or an offline heuristic engine — to explain and prioritize them.

## What runs here

Configured in **[warden.toml](../warden.toml)** (read automatically by Warden):

| Scanner        | Checks this repo for                                   |
| -------------- | ------------------------------------------------------ |
| detect-secrets | committed credentials (patterns + high-entropy strings) |
| gitleaks       | 1,000+ secret patterns (runs when the binary is present) |
| Bandit         | Python security defects (tuned by [bandit.yaml](../bandit.yaml)) |
| Semgrep        | injection/deserialization/weak-crypto patterns (Warden's bundled offline rule pack) |
| pip-audit      | CVEs in pinned Python dependencies                     |

npm audit / Trivy / Checkov exist in Warden but are not relevant to this
stack (no JS, no containers, no IaC).

CI (`.github/workflows/warden.yml`) runs the scan on every push to `main` and
on every PR, **fails on HIGH or above**, and uploads the SARIF report to
GitHub Code Scanning.

Warden itself is **vendored in [`tools/warden/`](../tools/warden/)** (source
commit `d204763`, MIT) — the scanner and everything it inspects stay private
in one repository, and CI never depends on an external source. Upgrading it
is a deliberate, documented re-vendor (see the vendored README).

## Running it locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install "./tools/warden[scanners]"     # Warden (vendored) + Python-side scanners
warden doctor                              # which scanners are found
warden scan .                              # uses warden.toml automatically
# reports: warden-report/warden-report.{md,json,sarif}
```

Optional — LLM explanations and architecture review (any OpenAI-compatible
endpoint):

```bash
export WARDEN_API_KEY=sk-...
export WARDEN_BASE_URL=https://api.openai.com/v1   # or Groq / Ollama / LM Studio
export WARDEN_MODEL=gpt-4o-mini
warden scan . --llm llm
```

## Suppression policy

**Scope first, suppression second.** Paths that should never be scanned
(vendored third-party code — currently `tools/warden`, the scanner itself)
are listed in `[scan] exclude` in `warden.toml`; they are out of scope, not
suppressed. Everything else that is knowingly acceptable is suppressed
below. Suppressions live in `warden.toml`, **not** by deleting scanner
output or editing tool internals. Rules:

1. **Every suppression must carry a note** explaining why. The report renders
   the full suppression list, so a reviewer always sees what is being ignored.
2. A suppression is a **trust decision**: it excludes a finding from the CI
   verdict. Keep the note accurate; if the referenced code changes, re-verify
   the suppression in the same PR (line numbers drift — the note is what lets
   a future reviewer re-justify it quickly).
3. **Secrets are never "suppressed as false positive" silently.** If a
   credential-shaped value in real source is dismissed, say so in the note and
   confirm the value is not a live credential. If it ever was: rotate first,
   suppress second.

Current suppressions (see `warden.toml` for the authoritative list):

| Where | Why |
| ----- | --- |
| `environment.py:250` (os.popen) | macOS dark-mode probe, compile-time constant command |
| `security/passwords.py` (entropy) | password-generator character alphabets |
| `net/server.py` (entropy) | pairing-code alphabet |
| `tests/*` (secret keyword) | deliberate test fixtures |
| `ui/i18n.py:84` (secret keyword) | UI translation key string |

Bandit skips (`B101` asserts, `B104` LAN bind, `B608` parameterized SQL) live
in [bandit.yaml](../bandit.yaml) with their justifications, and apply equally
to `scripts/audit.py` so the project audit and Warden never disagree.

## What Warden is NOT

It is automated triage, not a verdict. Every HIGH/CRITICAL should be read by a
human before acting; every suppressed finding should be re-checked when the
code around it changes. The point of the tool is to make "which of the
thousands of findings do I read first?" a non-question.
