# Warden (vendored)

Vendored copy of **Warden**, the AI-powered security scanner used to scan
this repository. It orchestrates Bandit, Semgrep, Gitleaks/detect-secrets,
pip-audit (plus npm audit / Trivy / Checkov when present and relevant),
normalizes their findings, scores and explains them (LLM or the fully
offline heuristic engine), and writes Markdown / JSON / **SARIF** reports.

- **Version:** 0.1.0, vendored 2026-09-07 from the Warden development
  checkout at commit `8d838af` (tests and build artifacts are not
  included). The vendored copy includes the `[scan] exclude` option,
  which keeps directory names (e.g. this vendored scanner itself) out of
  the scan, and emits SARIF with the exact `2.1.0` version string that
  GitHub Code Scanning requires.
- **License:** MIT — see [`LICENSE`](LICENSE).
- **Why vendored:** Warden has no public home yet, and the scan config
  (`warden.toml`) plus this codebase are private. Keeping the scanner in
  this repository means CI always has a source to install from — no extra
  hosting or credentials.

## Install and run

```bash
pip install "./tools/warden[scanners]"   # Warden + bandit/semgrep/pip-audit/detect-secrets
warden doctor                            # which scanners were found
warden scan .                            # reads warden.toml automatically
# reports: warden-report/warden-report.{md,json,sarif}
```

## Upgrading

Re-copy `src/` and `pyproject.toml` from the Warden development checkout at
the new commit, update the version and source note in `pyproject.toml`, then
re-run `warden scan .` to confirm the baseline still holds (and refresh
`docs/SECURITY.md` if the finding counts change).
