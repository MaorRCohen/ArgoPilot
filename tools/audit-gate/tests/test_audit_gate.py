"""Runs the gate as a subprocess. Offline: the report comes on stdin and fixtures are picked with --offline-set."""

import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import NamedTuple

import pytest

TOOL = Path(__file__).resolve().parents[1]
GATE = TOOL / "audit_gate.py"
FIXTURES = TOOL / "fixtures"
NPM_CRITICAL = FIXTURES / "npm-critical" / "report.json"
NPM_HIGH = FIXTURES / "npm-high" / "report.json"
TWENTY_MB = 20 * 1024 * 1024

sys.path.insert(0, str(TOOL))
import audit_gate  # noqa: E402


class Run(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


def run_gate(*args, stdin=b"", env_extra=None):
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_STEP_SUMMARY", "GITHUB_TOKEN")}
    env.update(env_extra or {})
    done = subprocess.run(
        [sys.executable, str(GATE), *args], input=stdin, capture_output=True, timeout=60, env=env
    )
    return Run(done.returncode, done.stdout.decode(), done.stderr.decode())


def uv_args(name, exit_code=1):
    return ["--format", "uv", "--tool-exit-code", str(exit_code), "--offline-set", name]


def fixture_report(name):
    return (FIXTURES / name / "report.json").read_bytes()


def gate_uv(name, exit_code=1):
    return run_gate(*uv_args(name, exit_code), stdin=fixture_report(name))


def uv_report(adv_id, aliases=()):
    entry = {"dependency": {"name": "synth", "version": "1.0.0"}, "id": adv_id, "aliases": list(aliases)}
    return json.dumps({"schema": {"version": "preview"}, "vulnerabilities": [entry]}).encode()


def table_row(stdout, adv_id):
    return next(line for line in stdout.splitlines() if line.startswith(adv_id))


@pytest.mark.parametrize(
    "name, expected_exit",
    [
        ("uv-critical", 1),
        ("uv-high", 0),
        ("uv-unreachable", 1),
        ("uv-no-severity", 0),
        ("uv-cvss-critical", 1),
        ("uv-alias-github", 1),
        ("uv-alias-bit", 1),
    ],
)
def test_uv_fixture_exit_code(name, expected_exit):
    result = gate_uv(name)
    assert result.returncode == expected_exit, result.stdout + result.stderr


def test_uv_critical_is_decided_by_label():
    line = table_row(gate_uv("uv-critical").stdout, "GHSA-synt-crit-0001")
    assert "CRITICAL" in line
    assert line.endswith("label")


def test_uv_unreachable_names_the_reason():
    assert "severity unknown: sources unreachable" in gate_uv("uv-unreachable").stdout


def test_uv_no_severity_emits_the_warning_in_fixture_mode():
    stdout = gate_uv("uv-no-severity").stdout
    assert any(line.startswith("warning:") and "PYSEC-2099-0001" in line for line in stdout.splitlines())


def test_uv_cvss_critical_overrides_a_high_label():
    line = table_row(gate_uv("uv-cvss-critical").stdout, "GHSA-synt-cvss-0001")
    assert "HIGH" in line
    assert line.endswith("cvss")


def test_uv_alias_github_fallback_is_decided_by_alias_label():
    line = table_row(gate_uv("uv-alias-github").stdout, "PYSEC-2099-0002")
    assert "CRITICAL" in line
    assert line.endswith("alias/label")


def test_bit_alias_is_looked_up_and_decides_the_severity():
    line = table_row(gate_uv("uv-alias-bit").stdout, "PYSEC-2099-0003")
    assert "CRITICAL" in line
    assert line.endswith("alias/label")


@pytest.mark.parametrize("report, expected_exit", [(NPM_CRITICAL, 1), (NPM_HIGH, 0)])
def test_npm_fixture_exit_code(report, expected_exit):
    result = run_gate("--format", "npm", stdin=report.read_bytes())
    assert result.returncode == expected_exit, result.stdout + result.stderr


def test_unknown_offline_set_fails_and_lists_the_sets():
    result = run_gate(*uv_args("no-such-set"), stdin=fixture_report("uv-high"))
    assert result.returncode == 1
    assert "unknown --offline-set 'no-such-set'" in result.stdout
    assert "uv-critical" in result.stdout


def test_empty_stdin_fails():
    result = run_gate(*uv_args("uv-high"), stdin=b"")
    assert result.returncode == 1
    assert "no report on stdin" in result.stdout


def test_stdin_larger_than_20_mb_fails():
    result = run_gate(*uv_args("uv-high"), stdin=b" " * (TWENTY_MB + 1))
    assert result.returncode == 1
    assert "larger than 20 MB" in result.stdout


@pytest.mark.parametrize("adv_id", ["../../etc/passwd", "GHSA-aaaa/bbbb-cccc", "GHSA-aaaa\\bbbb-cccc"])
def test_advisory_id_with_unsafe_characters_is_rejected(adv_id):
    result = run_gate(*uv_args("uv-high"), stdin=uv_report(adv_id))
    assert result.returncode == 1
    assert "invalid advisory id" in result.stdout


def test_advisory_url_is_percent_encoded(monkeypatch):
    requested = []

    def fake_urlopen(request, timeout):
        requested.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 404, "not found", None, None)

    monkeypatch.setattr(audit_gate.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(audit_gate.time, "sleep", lambda seconds: None)
    assert audit_gate._online(audit_gate.OSV_URL, {})("RHSA-2024:1234") is None
    assert requested == ["https://api.osv.dev/v1/vulns/RHSA-2024%3A1234"]


def test_uv_crash_exit_code_fails_even_with_a_valid_report():
    assert gate_uv("uv-high", exit_code=2).returncode == 1


def test_unknown_uv_schema_fails():
    result = run_gate(*uv_args("uv-high", 0), stdin=b'{"schema": {"version": "v9"}, "vulnerabilities": []}')
    assert result.returncode == 1


def test_npm_exit_code_that_disagrees_with_the_count_fails():
    result = run_gate("--format", "npm", "--tool-exit-code", "1", stdin=NPM_HIGH.read_bytes())
    assert result.returncode == 1


def test_npm_error_report_fails():
    report = b'{"error": {"code": "ENOTFOUND", "summary": "registry unreachable"}}'
    assert run_gate("--format", "npm", stdin=report).returncode == 1


def test_npm_real_mode_writes_the_step_summary(tmp_path):
    summary = tmp_path / "summary.md"
    result = run_gate(
        "--format", "npm", "--tool-exit-code", "0",
        stdin=NPM_HIGH.read_bytes(), env_extra={"GITHUB_STEP_SUMMARY": str(summary)},
    )
    assert result.returncode == 0
    assert "GHSA-synt-npmh-0001" in summary.read_text()


def test_fixture_mode_writes_no_step_summary(tmp_path):
    summary = tmp_path / "summary.md"
    run_gate("--format", "npm", stdin=NPM_HIGH.read_bytes(), env_extra={"GITHUB_STEP_SUMMARY": str(summary)})
    assert not summary.exists()
