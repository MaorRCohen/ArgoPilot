# audit-gate

Fails a dependency audit only when a finding is **critical**. CI runs it in the `audit` job of `.github/workflows/ci.yaml`, once per lockfile.

| Result | Exit code |
|---|---|
| critical finding (label CRITICAL, or CVSS base score >= 9.0) | 1 |
| severity unknown because the sources were unreachable | 1 |
| high or lower, or severity unknown in every source (warning) | 0 |

## Run locally

Use uv 0.13.6, the version CI pins. Network is needed only when the report has findings.

```bash
REPORT="${TMPDIR:-/tmp}/uv-report.json"

cd services/registry-service
code=0
uv audit --locked --preview-features audit-command,json-output --output-format json > "$REPORT" || code=$?
cd ../../tools/audit-gate
uv run python audit_gate.py uv "$REPORT" --uv-exit-code "$code"
```

Frontend (npm):

```bash
REPORT="${TMPDIR:-/tmp}/npm-report.json"

cd services/frontend
code=0
npm audit --json --package-lock-only --audit-level=critical > "$REPORT" || code=$?
cd ../../tools/audit-gate
uv run python audit_gate.py npm "$REPORT" --npm-exit-code "$code"
```

## Tests (offline)

```bash
cd tools/audit-gate
uv run pytest
```

The tests run the gate on the fixtures in `fixtures/`. The fixtures are reports and local advisory records with synthetic ids, not packages. `--osv-dir <folder>` reads `<folder>/osv/<id>.json` and `<folder>/github/<id>.json`. A `<id>.unreachable` file simulates an outage for that source.

## Rules

- uv reports have no severity. The gate looks each id up in OSV, follows aliases when the id has no severity (the report's aliases first, then OSV's), and asks GitHub for GHSA ids when OSV is down or has no severity.
- uv exit code 0 or 1 means the report is valid. Any other code fails the gate: uv crashed or could not reach its advisory data.
- npm: the critical count comes from `metadata.vulnerabilities.critical`. In real mode, the npm exit code must agree with it.
- A severity that no source can give passes with a warning. Sources that are unreachable fail the gate.

## Backlog

- Dependabot for GitHub Actions, to bump the pinned action SHAs. Pinning stops automatic security updates, so the SHAs need a bot to move them.
