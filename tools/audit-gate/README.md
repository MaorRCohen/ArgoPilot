# audit-gate

Fails a dependency audit only when a finding is **critical**. CI runs it in the `audit` job of `.github/workflows/ci.yaml`, once per lockfile.

| Result | Exit code |
|---|---|
| critical finding (label CRITICAL, or CVSS base score >= 9.0) | 1 |
| severity unknown because the sources were unreachable | 1 |
| high or lower, or severity unknown in every source (warning) | 0 |

## How it is called

The report comes on stdin. The gate takes no paths.

```bash
audit_gate.py --format uv --tool-exit-code CODE [--offline-set NAME] < report.json
audit_gate.py --format npm [--tool-exit-code CODE] < report.json
```

- `--tool-exit-code`: the exit code of `uv audit` or `npm audit`. For uv, 0 or 1 is a valid report; any other code fails the gate.
- `--offline-set NAME` (uv only): read the records from `fixtures/NAME` instead of the network. Without it, the gate asks OSV and GitHub.
- Empty stdin, or stdin larger than 20 MB, fails the gate.

## Run locally

Use uv 0.13.6, the version CI pins. Network is needed only when the uv report has findings.

```bash
cd services/registry-service
code=0
uv audit --locked --preview-features audit-command,json-output --output-format json > "${TMPDIR:-/tmp}/uv-report.json" || code=$?
cd ../../tools/audit-gate
uv run python audit_gate.py --format uv --tool-exit-code "$code" < "${TMPDIR:-/tmp}/uv-report.json"
```

Frontend (npm):

```bash
cd services/frontend
code=0
npm audit --json --package-lock-only --audit-level=critical > "${TMPDIR:-/tmp}/npm-report.json" || code=$?
cd ../../tools/audit-gate
uv run python audit_gate.py --format npm --tool-exit-code "$code" < "${TMPDIR:-/tmp}/npm-report.json"
```

The shell records each tool's exit code with `|| code=$?`, not with a pipe. A pipe would give the exit code of the last command, and a bare `; code=$?` stops under `bash -e` before it runs.

## Tests (offline)

```bash
cd tools/audit-gate
uv run pytest
```

Each test feeds a fixture report on stdin and selects the records with `--offline-set <folder name>`. Under `fixtures/NAME/`, `osv/<id>.json` and `github/<id>.json` are advisory records with synthetic ids, and `<id>.unreachable` simulates an outage for that source. The npm reports in `fixtures/` need no records. An unknown set name fails and lists the available sets.

## Rules

- uv reports have no severity. The gate looks each id up in OSV, follows aliases when the id has no severity (the report's aliases first, then OSV's), and asks GitHub for GHSA ids when OSV is down or has no severity.
- Advisory ids use only letters, digits, `.`, `_`, `:` and `-` (3 to 100 characters, no `..`, no leading `.`). Ids are percent-encoded in URLs.
- npm: the critical count comes from `metadata.vulnerabilities.critical`. In real mode, the npm exit code must agree with it.
- A severity that no source can give passes with a warning. Sources that are unreachable fail the gate.

## Backlog

- Dependabot for GitHub Actions, to bump the pinned action SHAs. Pinning stops automatic security updates, so the SHAs need a bot to move them.
