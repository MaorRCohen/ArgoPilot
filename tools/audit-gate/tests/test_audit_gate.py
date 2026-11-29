"""Runs the gate as a subprocess on every fixture. Offline: fixture mode never touches the network."""

import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL))
import audit_gate  # noqa: E402
GATE = TOOL / "audit_gate.py"
FIXTURES = TOOL / "fixtures"
NPM_CRITICAL = FIXTURES / "npm-critical" / "report.json"
NPM_HIGH = FIXTURES / "npm-high" / "report.json"


def run_gate(*args, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k not in ("GITHUB_STEP_SUMMARY", "GITHUB_TOKEN")}
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(GATE), *args], capture_output=True, text=True, timeout=60, env=env
    )


def uv_args(name, exit_code=1):
    folder = FIXTURES / name
    return ["uv", str(folder / "report.json"), "--uv-exit-code", str(exit_code), "--osv-dir", str(folder)]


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
    result = run_gate(*uv_args(name))
    assert result.returncode == expected_exit, result.stdout + result.stderr


def test_uv_critical_is_decided_by_label():
    line = table_row(run_gate(*uv_args("uv-critical")).stdout, "GHSA-synt-crit-0001")
    assert "CRITICAL" in line
    assert line.endswith("label")


def test_uv_unreachable_names_the_reason():
    result = run_gate(*uv_args("uv-unreachable"))
    assert "severity unknown: sources unreachable" in result.stdout


def test_uv_no_severity_emits_the_warning_in_fixture_mode():
    stdout = run_gate(*uv_args("uv-no-severity")).stdout
    assert any(line.startswith("warning:") and "PYSEC-2099-0001" in line for line in stdout.splitlines())


def test_uv_cvss_critical_overrides_a_high_label():
    line = table_row(run_gate(*uv_args("uv-cvss-critical")).stdout, "GHSA-synt-cvss-0001")
    assert "HIGH" in line
    assert line.endswith("cvss")


def test_uv_alias_github_fallback_is_decided_by_alias_label():
    line = table_row(run_gate(*uv_args("uv-alias-github")).stdout, "PYSEC-2099-0002")
    assert "CRITICAL" in line
    assert line.endswith("alias/label")


def write_uv_report(folder, adv_id):
    report = folder / "report.json"
    entry = {"dependency": {"name": "synth", "version": "1.0.0"}, "id": adv_id}
    report.write_text(json.dumps({"schema": {"version": "preview"}, "vulnerabilities": [entry]}))
    return report


@pytest.mark.parametrize("adv_id", ["../../etc/passwd", "GHSA-aaaa/bbbb-cccc", "GHSA-aaaa\\bbbb-cccc"])
def test_advisory_id_outside_the_allow_list_is_rejected(tmp_path, adv_id):
    report = write_uv_report(tmp_path, adv_id)
    result = run_gate("uv", str(report), "--uv-exit-code", "1", "--osv-dir", str(tmp_path))
    assert result.returncode == 1
    assert "invalid advisory id" in result.stdout


def test_record_that_resolves_outside_osv_dir_is_rejected(tmp_path):
    osv_dir = tmp_path / "osv-dir"
    (osv_dir / "osv").mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"database_specific": {"severity": "HIGH"}}')
    (osv_dir / "osv" / "GHSA-aaaa-bbbb-cccc.json").symlink_to(outside)
    report = write_uv_report(tmp_path, "GHSA-aaaa-bbbb-cccc")
    result = run_gate("uv", str(report), "--uv-exit-code", "1", "--osv-dir", str(osv_dir))
    assert result.returncode == 1
    assert "leaves --osv-dir" in result.stdout


def test_bit_alias_is_looked_up_and_decides_the_severity():
    line = table_row(run_gate(*uv_args("uv-alias-bit")).stdout, "PYSEC-2099-0003")
    assert "CRITICAL" in line
    assert line.endswith("alias/label")


def test_advisory_url_is_percent_encoded(monkeypatch):
    requested = []

    def fake_urlopen(request, timeout):
        requested.append(request.full_url)
        raise urllib.error.HTTPError(request.full_url, 404, "not found", None, None)

    monkeypatch.setattr(audit_gate.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(audit_gate.time, "sleep", lambda seconds: None)
    assert audit_gate._online(audit_gate.OSV_URL, {})("RHSA-2024:1234") is None
    assert requested == ["https://api.osv.dev/v1/vulns/RHSA-2024%3A1234"]


@pytest.mark.parametrize("report, expected_exit", [(NPM_CRITICAL, 1), (NPM_HIGH, 0)])
def test_npm_fixture_exit_code(report, expected_exit):
    result = run_gate("npm", str(report))
    assert result.returncode == expected_exit, result.stdout + result.stderr


def test_empty_uv_report_fails(tmp_path):
    report = tmp_path / "report.json"
    report.write_text("")
    assert run_gate("uv", str(report), "--uv-exit-code", "1").returncode == 1


def test_uv_crash_exit_code_fails_even_with_a_valid_report():
    assert run_gate(*uv_args("uv-high", exit_code=2)).returncode == 1


def test_unknown_uv_schema_fails(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"schema": {"version": "v9"}, "vulnerabilities": []}')
    assert run_gate("uv", str(report), "--uv-exit-code", "0").returncode == 1


def test_npm_exit_code_that_disagrees_with_the_count_fails():
    assert run_gate("npm", str(NPM_HIGH), "--npm-exit-code", "1").returncode == 1


def test_npm_error_report_fails(tmp_path):
    report = tmp_path / "report.json"
    report.write_text('{"error": {"code": "ENOTFOUND", "summary": "registry unreachable"}}')
    assert run_gate("npm", str(report)).returncode == 1


def test_npm_real_mode_writes_the_step_summary(tmp_path):
    summary = tmp_path / "summary.md"
    result = run_gate("npm", str(NPM_HIGH), "--npm-exit-code", "0", env_extra={"GITHUB_STEP_SUMMARY": str(summary)})
    assert result.returncode == 0
    assert "GHSA-synt-npmh-0001" in summary.read_text()


def test_fixture_mode_writes_no_step_summary(tmp_path):
    summary = tmp_path / "summary.md"
    run_gate("npm", str(NPM_HIGH), env_extra={"GITHUB_STEP_SUMMARY": str(summary)})
    assert not summary.exists()
