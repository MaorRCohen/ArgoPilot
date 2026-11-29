"""Fail a dependency audit only when a finding is critical. See README.md.

    uv:  audit_gate.py --format uv --tool-exit-code CODE [--offline-set NAME] < report.json
    npm: audit_gate.py --format npm [--tool-exit-code CODE] < report.json

The report comes on stdin only. The gate never opens a path from the command line, and it never builds a path
from report content: --offline-set picks a folder under fixtures/ by name, and its records come from listings.
Real mode (uv without --offline-set, npm with --tool-exit-code) prints ::warning:: lines and, when
GITHUB_STEP_SUMMARY is set, writes the table there. Offline mode reads one fixtures set and prints plain warnings.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import cvss
from cvss import CVSS2, CVSS3, CVSS4

OSV_URL = "https://api.osv.dev/v1/vulns/{}"
GITHUB_URL = "https://api.github.com/advisories/{}"
ATTEMPTS = 4  # one try and 3 retries
TIMEOUT_S = 10
MAX_REPORT_BYTES = 20 * 1024 * 1024
FIXTURES = Path(__file__).resolve().parent / "fixtures"  # constant base for --offline-set
SOURCES = ("osv", "github")
UV_OK_EXIT_CODES = {0, 1}  # 1 = uv found advisories; any other code means uv itself failed
UV_SCHEMA = "preview"
NPM_REPORT_VERSION = 2
CRITICAL_CVSS = 9.0
CVSS_CLASSES = {"CVSS_V2": CVSS2, "CVSS_V3": CVSS3, "CVSS_V4": CVSS4}
# Advisory ids go into URLs and file names. Only these characters pass, so "/" and "\" never do.
SAFE_ID = re.compile(r"[A-Za-z0-9._:-]{3,100}")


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


@dataclass
class Source:
    """One source folder of an offline set, indexed from a directory listing."""

    records: dict = field(default_factory=dict)  # advisory id -> Path of its .json record
    unreachable: set = field(default_factory=set)  # advisory ids with a .unreachable marker


def checked_id(adv_id):
    """Reject an advisory id with unsafe characters before it reaches a URL or a lookup."""
    if not isinstance(adv_id, str) or not SAFE_ID.fullmatch(adv_id) or ".." in adv_id or adv_id.startswith("."):
        raise GateError(f"invalid advisory id: {adv_id!r}")
    return adv_id


def _is_ghsa(adv_id):
    return isinstance(adv_id, str) and adv_id.startswith("GHSA-")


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


def _request_json(url, headers):
    """One attempt. Returns the JSON, or None for a 404. Network and HTTP errors are OSError; bad JSON is ValueError."""
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _online(url_template, headers):
    def fetch(adv_id):
        for attempt in range(ATTEMPTS):
            if attempt:
                time.sleep(2 ** (attempt - 1))
            try:
                return _request_json(url_template.format(quote(checked_id(adv_id), safe="")), headers)
            except (OSError, ValueError):  # retry
                continue
        raise Unreachable(adv_id)

    return fetch


def _offline(source):
    def fetch(adv_id):
        if adv_id in source.unreachable:
            raise Unreachable(adv_id)
        path = source.records.get(adv_id)
        return json.loads(path.read_text(encoding="utf-8")) if path else None

    return fetch


def _fetch_or_none(fetch, adv_id):
    """Returns (record or None, unreachable)."""
    try:
        return fetch(adv_id), False
    except Unreachable:
        return None, True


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
        checked_id(adv_id)
        osv_rec, unreachable = _fetch_or_none(self.osv, adv_id)
        aliases = (osv_rec or {}).get("aliases") or []
        sev = osv_severity(osv_rec) if osv_rec else None
        if sev is None and _is_ghsa(adv_id):
            gh_rec, gh_unreachable = _fetch_or_none(self.github, adv_id)
            unreachable = unreachable or gh_unreachable
            sev = github_severity(gh_rec) if gh_rec else None
        return sev, unreachable, aliases

    def decide(self, adv_id, report_aliases):
        """Returns (severity or None, unreachable, via_alias). Aliases: the report's list, else OSV's."""
        sev, unreachable, osv_aliases = self(adv_id)
        if sev:
            return sev, False, False
        for alias in sorted(report_aliases or osv_aliases, key=lambda a: not _is_ghsa(a)):
            alias_sev, alias_unreachable, _ = self(alias)
            unreachable = unreachable or alias_unreachable
            if alias_sev:
                return alias_sev, False, True
        return None, unreachable, False


def read_report():
    """The whole report from stdin, capped at MAX_REPORT_BYTES."""
    data = sys.stdin.buffer.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        raise GateError("report on stdin is larger than 20 MB")
    if not data.strip():
        raise GateError("no report on stdin")
    try:
        return json.loads(data)
    except ValueError as e:
        raise GateError("report on stdin is not valid JSON") from e


def _index_source(folder):
    source = Source()
    for path in folder.iterdir():
        if path.suffix == ".json":
            source.records[path.stem] = path
        elif path.suffix == ".unreachable":
            source.unreachable.add(path.stem)
    return source


def load_offline_set(name):
    """Pick fixtures/NAME by comparing folder names. No path is built from NAME or from an advisory id."""
    sets = {folder.name: folder for folder in FIXTURES.iterdir() if folder.is_dir()}
    if name not in sets:
        raise GateError(f"unknown --offline-set {name!r}; available: {', '.join(sorted(sets))}")
    listed = {folder.name: folder for folder in sets[name].iterdir() if folder.is_dir()}
    return {source: _index_source(listed[source]) if source in listed else Source() for source in SOURCES}


def _uv_entries(data):
    if not isinstance(data, dict) or (data.get("schema") or {}).get("version") != UV_SCHEMA:
        raise GateError("unknown uv report schema")
    entries = data.get("vulnerabilities")
    if not isinstance(entries, list):
        raise GateError("uv report has no vulnerabilities list")
    return entries


def _uv_fields(entry):
    """(id, package, version, aliases) of one uv report entry."""
    try:
        adv_id = entry["id"]
        package, version = entry["dependency"]["name"], entry["dependency"]["version"]
        aliases = entry.get("aliases") or []
    except (KeyError, TypeError) as e:
        raise GateError("unexpected entry in the uv report") from e
    if not isinstance(aliases, list):
        raise GateError("unexpected aliases in the uv report")
    return adv_id, package, version, aliases


def _fetchers(offline):
    if offline is None:
        return _online(OSV_URL, {"User-Agent": "audit-gate"}), _online(GITHUB_URL, _github_headers())
    return _offline(offline["osv"]), _offline(offline["github"])


def _uv_row(adv_id, package, version, sev, unreachable, via_alias):
    if sev is None:
        verdict = "unreachable" if unreachable else "unknown"
        return Row(adv_id, package, version, "UNKNOWN", "unknown", verdict)
    verdict = "critical" if is_critical(sev) else "ok"
    decided = ("alias/" if via_alias else "") + rule_used(sev)
    return Row(adv_id, package, version, sev.label or f"CVSS {sev.cvss}", decided, verdict)


def _record_uv(result, row):
    result.rows.append(row)
    where = f"{row.id} ({row.package} {row.version})"
    if row.verdict == "critical":
        result.failures.append(f"critical: {where}")
    elif row.verdict == "unreachable":
        result.failures.append(f"severity unknown: sources unreachable for {where}")
    elif row.verdict == "unknown":
        result.warnings.append(f"{where}: severity unknown, no source has it; passed")


def check_uv(data, exit_code, offline):
    if exit_code not in UV_OK_EXIT_CODES:
        raise GateError(f"uv exited with code {exit_code}; the report cannot be trusted")
    entries = _uv_entries(data)
    lookup = Lookup(*_fetchers(offline))
    result = Result(rows=[], failures=[], warnings=[])
    for entry in entries:
        adv_id, package, version, aliases = _uv_fields(entry)
        sev, unreachable, via_alias = lookup.decide(adv_id, aliases)
        _record_uv(result, _uv_row(adv_id, package, version, sev, unreachable, via_alias))
    return result


def _check_npm_header(data):
    if "error" in data:
        error = data["error"] if isinstance(data["error"], dict) else {}
        raise GateError(f"npm audit failed: {error.get('code')} {error.get('summary')}")
    if data.get("auditReportVersion") != NPM_REPORT_VERSION:
        raise GateError("unknown npm report version")


def _npm_critical_count(data):
    counts = (data.get("metadata") or {}).get("vulnerabilities")
    if not isinstance(counts, dict) or not isinstance(counts.get("critical"), int):
        raise GateError("npm report has no critical count")
    return counts["critical"]


def _npm_row(name, vuln, via):
    adv_id = via["url"].rsplit("/", 1)[-1] if via.get("url") else str(via.get("source"))
    severity = (via.get("severity") or "").upper() or "UNKNOWN"
    if severity == "CRITICAL":
        verdict = "critical"
    elif severity == "UNKNOWN":
        verdict = "unknown"
    else:
        verdict = "ok"
    decided = "unknown" if severity == "UNKNOWN" else "label"
    return Row(adv_id, name, vuln.get("range", "?"), severity, decided, verdict)


def _npm_rows(data):
    return [
        _npm_row(name, vuln, via)
        for name, vuln in (data.get("vulnerabilities") or {}).items()
        for via in vuln.get("via") or []
        if isinstance(via, dict)  # a string names another package; its advisories are listed under that one
    ]


def check_npm(data, exit_code):
    if not isinstance(data, dict):
        raise GateError("npm report is not a JSON object")
    _check_npm_header(data)
    critical = _npm_critical_count(data)
    if exit_code is not None and (exit_code != 0) != (critical > 0):
        raise GateError(f"npm exit code {exit_code} disagrees with {critical} critical in the report")
    rows = _npm_rows(data)
    return Result(
        rows=rows,
        failures=[f"npm reports {critical} critical package(s)"] if critical else [],
        warnings=[f"{r.id} ({r.package}): severity unknown, passed" for r in rows if r.verdict == "unknown"],
    )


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
    parser = argparse.ArgumentParser(description="Fail a dependency audit only on critical findings. Report on stdin.")
    parser.add_argument("--format", choices=["uv", "npm"], required=True)
    parser.add_argument("--tool-exit-code", type=int, help="exit code of uv audit or npm audit")
    parser.add_argument("--offline-set", metavar="NAME", help="uv only: read records from fixtures/NAME")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    real = args.offline_set is None if args.format == "uv" else args.tool_exit_code is not None
    try:
        data = read_report()
        if args.format == "uv":
            offline = load_offline_set(args.offline_set) if args.offline_set else None
            result = check_uv(data, args.tool_exit_code, offline)
        else:
            result = check_npm(data, args.tool_exit_code)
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
        write_step_summary(summary_path, f"Dependency audit ({args.format})", result)
    return 1 if result.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
