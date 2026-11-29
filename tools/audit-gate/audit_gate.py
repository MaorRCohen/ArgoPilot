"""Fail a dependency audit only when a finding is critical. See README.md.

    uv:  audit_gate.py uv REPORT --uv-exit-code CODE [--osv-dir DIR]
    npm: audit_gate.py npm REPORT [--npm-exit-code CODE]

Real mode (uv without --osv-dir, npm with --npm-exit-code) looks ids up online, prints ::warning:: lines and,
when GITHUB_STEP_SUMMARY is set, writes the table there. Fixture mode reads local files only.
"""

import argparse
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import cvss
from cvss import CVSS2, CVSS3, CVSS4

OSV_URL = "https://api.osv.dev/v1/vulns/{}"
GITHUB_URL = "https://api.github.com/advisories/{}"
ATTEMPTS = 4  # one try and 3 retries
TIMEOUT_S = 10
UV_OK_EXIT_CODES = {0, 1}  # 1 = uv found advisories; any other code means uv itself failed
UV_SCHEMA = "preview"
NPM_REPORT_VERSION = 2
CRITICAL_CVSS = 9.0
CVSS_CLASSES = {"CVSS_V2": CVSS2, "CVSS_V3": CVSS3, "CVSS_V4": CVSS4}
ID_PATTERN = re.compile(r"[A-Za-z0-9._-]+")


class GateError(Exception):
    """The gate cannot give a verdict. The run fails."""


class Unreachable(Exception):
    """A source gave no usable answer: network error, timeout, 429, 5xx."""


@dataclass
class Sev:
    label: str | None  # upper-case GHSA label
    cvss: float | None  # highest base score across the vectors


@dataclass
class Row:
    id: str
    package: str
    version: str
    severity: str
    decided_by: str
    verdict: str  # critical | unreachable | unknown | ok


@dataclass
class Result:
    rows: list
    failures: list
    warnings: list


def _sev(label, score):
    return Sev(label, score) if label or score is not None else None


def cvss_score(kind, vector):
    try:
        return float(CVSS_CLASSES[kind](vector).base_score)  # the library returns Decimal for some vectors
    except cvss.CVSSError as e:
        raise GateError(f"malformed {kind} vector") from e


def osv_severity(rec):
    label = (rec.get("database_specific") or {}).get("severity") or None
    scores = [cvss_score(e["type"], e["score"]) for e in rec.get("severity") or [] if e.get("type") in CVSS_CLASSES]
    return _sev(label.upper() if label else None, max(scores) if scores else None)


def github_severity(rec):
    label = rec.get("severity") or None
    score = (rec.get("cvss") or {}).get("score")
    return _sev(label.upper() if label else None, float(score) if score is not None else None)


def is_critical(sev):
    return sev.label == "CRITICAL" or (sev.cvss is not None and sev.cvss >= CRITICAL_CVSS)


def rule_used(sev):
    if sev.label == "CRITICAL":
        return "label"
    if sev.cvss is not None and sev.cvss >= CRITICAL_CVSS:
        return "cvss"
    return "label" if sev.label else "cvss"


def _github_headers():
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "audit-gate"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _online(url_template, headers):
    def fetch(adv_id):
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(2 ** (attempt - 1))
            try:
                request = urllib.request.Request(url_template.format(adv_id), headers=headers)
                with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                    return json.load(response)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
            except (OSError, ValueError):  # URLError and timeouts are OSError; ValueError is bad JSON
                pass
        raise Unreachable(adv_id)

    return fetch


def _offline(folder):
    def fetch(adv_id):
        if (folder / f"{adv_id}.unreachable").exists():
            raise Unreachable(adv_id)
        path = folder / f"{adv_id}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    return fetch


class Lookup:
    """Severity of one advisory id: OSV first, then GitHub for GHSA ids when OSV has no severity. Cached per id."""

    def __init__(self, osv, github):
        self.osv = osv
        self.github = github
        self.cache = {}

    def __call__(self, adv_id):
        """Returns (severity or None, unreachable, aliases listed by OSV)."""
        if adv_id not in self.cache:
            self.cache[adv_id] = self._query(adv_id)
        return self.cache[adv_id]

    def _query(self, adv_id):
        if not ID_PATTERN.fullmatch(adv_id):
            raise GateError(f"unexpected advisory id: {adv_id!r}")
        unreachable, aliases = False, []
        try:
            osv_rec = self.osv(adv_id)
        except Unreachable:
            osv_rec, unreachable = None, True
        if osv_rec:
            aliases = osv_rec.get("aliases") or []
            sev = osv_severity(osv_rec)
            if sev:
                return sev, False, aliases
        if adv_id.startswith("GHSA-"):
            gh_rec = None
            try:
                gh_rec = self.github(adv_id)
            except Unreachable:
                unreachable = True
            if gh_rec:
                sev = github_severity(gh_rec)
                if sev:
                    return sev, False, aliases
        return None, unreachable, aliases

    def decide(self, adv_id, report_aliases):
        """Returns (severity or None, unreachable, via_alias). Aliases: the report's list, else OSV's."""
        sev, unreachable, osv_aliases = self(adv_id)
        if sev:
            return sev, False, False
        for alias in sorted(report_aliases or osv_aliases, key=lambda a: not a.startswith("GHSA-")):
            alias_sev, alias_unreachable, _ = self(alias)
            unreachable = unreachable or alias_unreachable
            if alias_sev:
                return alias_sev, False, True
        return None, unreachable, False


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise GateError(f"cannot read {path.name} as JSON") from e


def check_uv(report, exit_code, osv_dir):
    if exit_code not in UV_OK_EXIT_CODES:
        raise GateError(f"uv exited with code {exit_code}; the report cannot be trusted")
    data = read_json(report)
    if not isinstance(data, dict) or (data.get("schema") or {}).get("version") != UV_SCHEMA:
        raise GateError("unknown uv report schema")
    entries = data.get("vulnerabilities")
    if not isinstance(entries, list):
        raise GateError("uv report has no vulnerabilities list")

    if osv_dir:
        lookup = Lookup(_offline(osv_dir / "osv"), _offline(osv_dir / "github"))
    else:
        lookup = Lookup(_online(OSV_URL, {"User-Agent": "audit-gate"}), _online(GITHUB_URL, _github_headers()))

    result = Result(rows=[], failures=[], warnings=[])
    for entry in entries:
        try:
            adv_id = entry["id"]
            package, version = entry["dependency"]["name"], entry["dependency"]["version"]
            aliases = entry.get("aliases") or []
        except (KeyError, TypeError) as e:
            raise GateError("unexpected entry in the uv report") from e
        sev, unreachable, via_alias = lookup.decide(adv_id, aliases)
        if sev is None:
            verdict = "unreachable" if unreachable else "unknown"
            row = Row(adv_id, package, version, "UNKNOWN", "unknown", verdict)
        else:
            verdict = "critical" if is_critical(sev) else "ok"
            decided = ("alias/" if via_alias else "") + rule_used(sev)
            row = Row(adv_id, package, version, sev.label or f"CVSS {sev.cvss}", decided, verdict)
        result.rows.append(row)
        where = f"{row.id} ({package} {version})"
        if verdict == "critical":
            result.failures.append(f"critical: {where}")
        elif verdict == "unreachable":
            result.failures.append(f"severity unknown: sources unreachable for {where}")
        elif verdict == "unknown":
            result.warnings.append(f"{where}: severity unknown, no source has it; passed")
    return result


def check_npm(report, exit_code):
    data = read_json(report)
    if not isinstance(data, dict):
        raise GateError("npm report is not a JSON object")
    if "error" in data:
        error = data["error"] if isinstance(data["error"], dict) else {}
        raise GateError(f"npm audit failed: {error.get('code')} {error.get('summary')}")
    if data.get("auditReportVersion") != NPM_REPORT_VERSION:
        raise GateError("unknown npm report version")
    counts = (data.get("metadata") or {}).get("vulnerabilities")
    if not isinstance(counts, dict) or not isinstance(counts.get("critical"), int):
        raise GateError("npm report has no critical count")
    critical = counts["critical"]
    if exit_code is not None and (exit_code != 0) != (critical > 0):
        raise GateError(f"npm exit code {exit_code} disagrees with {critical} critical in the report")

    result = Result(rows=[], failures=[], warnings=[])
    for name, vuln in (data.get("vulnerabilities") or {}).items():
        for via in vuln.get("via") or []:
            if not isinstance(via, dict):
                continue  # a string names another package; its advisories are listed under that package
            adv_id = via["url"].rsplit("/", 1)[-1] if via.get("url") else str(via.get("source"))
            severity = (via.get("severity") or "").upper() or "UNKNOWN"
            verdict = "unknown" if severity == "UNKNOWN" else ("critical" if severity == "CRITICAL" else "ok")
            decided = "unknown" if severity == "UNKNOWN" else "label"
            result.rows.append(Row(adv_id, name, vuln.get("range", "?"), severity, decided, verdict))
            if verdict == "unknown":
                result.warnings.append(f"{adv_id} ({name}): severity unknown, passed")
    if critical:
        result.failures.append(f"npm reports {critical} critical package(s)")
    return result


def table(rows):
    if not rows:
        return "No findings."
    head = ("ID", "PACKAGE", "VERSION", "SEVERITY", "DECIDED BY")
    body = [(r.id, r.package, r.version, r.severity, r.decided_by) for r in rows]
    widths = [max(len(cell) for cell in column) for column in zip(head, *body)]
    fmt = lambda cells: "  ".join(c.ljust(w) for c, w in zip(cells, widths)).rstrip()
    return "\n".join([fmt(head), *[fmt(b) for b in body]])


def write_step_summary(path, title, result):
    lines = [f"## {title}", "", "| ID | Package | Version | Severity | Decided by |", "|---|---|---|---|---|"]
    lines += [f"| {r.id} | {r.package} | {r.version} | {r.severity} | {r.decided_by} |" for r in result.rows]
    lines += [""] + [f"- FAIL: {f}" for f in result.failures] + ([] if result.failures else ["- PASS"])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Fail a dependency audit only on critical findings.")
    tools = parser.add_subparsers(dest="tool", required=True)
    uv = tools.add_parser("uv")
    uv.add_argument("report", type=Path)
    uv.add_argument("--uv-exit-code", type=int, required=True)
    uv.add_argument("--osv-dir", type=Path, help="offline: read OSV/GitHub records from this folder")
    npm = tools.add_parser("npm")
    npm.add_argument("report", type=Path)
    npm.add_argument("--npm-exit-code", type=int, help="real mode: must agree with the critical count")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    real = args.osv_dir is None if args.tool == "uv" else args.npm_exit_code is not None
    try:
        if args.tool == "uv":
            result = check_uv(args.report, args.uv_exit_code, args.osv_dir)
        else:
            result = check_npm(args.report, args.npm_exit_code)
    except GateError as e:
        print(f"FAIL: {e}")
        return 1

    print(table(result.rows))
    warning_prefix = "::warning::" if real else "warning: "
    for warning in result.warnings:
        print(f"{warning_prefix}{warning}")
    for failure in result.failures:
        print(f"FAIL: {failure}")
    print("FAIL" if result.failures else "PASS")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if real and summary_path:
        write_step_summary(summary_path, f"Dependency audit ({args.tool})", result)
    return 1 if result.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
