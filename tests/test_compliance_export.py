"""The host compliance export (netcontrol.compliance_report and
``GET /api/compliance/export``): the latest result per host and profile as
a workbook (Summary, By profile, By host, Remediation plan, one findings tab
per profile) or a CSV. Every name and address here is invented.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import datetime

import pytest
import routes.database as db_module
from netcontrol.compliance_report import (
    FINDING_COLUMNS,
    HOST_COLUMNS,
    PLAN_COLUMNS,
    RESULT_FAIL,
    RESULT_PASS,
    build_report,
    export_filename,
    grouped_csv,
    percent,
    report_csv,
)

import xlsx_reader
from mcp_helpers import admin_client, user_client

EXPORT = "/api/compliance/export"
FIRST_TABS = ["Summary", "By profile", "By host", "Remediation plan"]

BASELINE_RULES = [
    {
        "name": "HTTP off",
        "type": "must_contain",
        "pattern": "no ip http server",
        "remediation": ["no ip http server"],
        "remediation_description": "Turns off the HTTP server.",
        "remediation_impact": "The web UI over HTTP stops.",
        "remediation_risk": "medium",
    },
    {"name": "NTP", "type": "must_contain", "pattern": "ntp server", "remediation": ["ntp server 192.0.2.50"]},
    {"name": "=Banner", "type": "regex_match", "pattern": "^banner motd"},
]
HARDENING_RULES = [
    {"name": "No telnet", "type": "must_not_contain", "pattern": "transport input telnet", "remediation_risk": "high"},
]


def _findings(rules: list[dict], failing: set[str]) -> str:
    return json.dumps(
        [
            {
                "name": r["name"],
                "type": r["type"],
                "pattern": r["pattern"],
                "passed": r["name"] not in failing,
                "detail": f"Missing: {r['pattern']}" if r["name"] in failing else "Pattern found",
                "remediation": r.get("remediation"),
            }
            for r in rules
        ]
    )


async def _scan(profile_id: int, host_id: int, rules: list[dict], failing: set[str]) -> int:
    return await db_module.create_compliance_scan_result(
        assignment_id=None,
        profile_id=profile_id,
        host_id=host_id,
        status="non-compliant" if failing else "compliant",
        total_rules=len(rules),
        passed_rules=len(rules) - len(failing),
        failed_rules=len(failing),
        findings=_findings(rules, failing),
    )


async def _seed() -> dict:
    group_a = await db_module.create_group("export-group-a")
    group_b = await db_module.create_group("export-group-b")
    a1 = await db_module.add_host(group_a, "export-a1", "192.0.2.31")
    a2 = await db_module.add_host(group_a, "export-a2", "192.0.2.32")
    b1 = await db_module.add_host(group_b, "export-b1", "198.51.100.31")
    baseline = await db_module.create_compliance_profile(
        "Export Baseline", rules=json.dumps(BASELINE_RULES), severity="high"
    )
    hardening = await db_module.create_compliance_profile("Export Hardening", rules=json.dumps(HARDENING_RULES))
    await _scan(baseline, a1, BASELINE_RULES, {"HTTP off", "NTP", "=Banner"})
    await _scan(baseline, a2, BASELINE_RULES, {"HTTP off"})
    await _scan(baseline, b1, BASELINE_RULES, set())
    await _scan(hardening, a1, HARDENING_RULES, set())
    await db_module.create_compliance_scan_result(
        assignment_id=None,
        profile_id=hardening,
        host_id=b1,
        status="error",
        findings=json.dumps([{"name": "config_capture", "passed": False, "detail": "Authentication failed"}]),
    )
    return {
        "groups": {"a": group_a, "b": group_b},
        "profiles": {"baseline": baseline, "hardening": hardening},
    }


@pytest.fixture
def env(monkeypatch, request) -> dict:
    api = admin_client(monkeypatch, request)
    ctx = asyncio.run(_seed())
    ctx["api"] = api
    return ctx


def _summary(sheets: dict) -> dict[str, str]:
    return {row[0]: row[1] for row in sheets["Summary"][1:]}


def _by_column(header: list[str], rows: list[list[str]], column: str) -> list[str]:
    index = header.index(column)
    return [row[index] if index < len(row) else "" for row in rows]


# ── Shared pieces ────────────────────────────────────────────────────────────


def test_shared_helpers():
    assert percent(3, 1) == 75.0 and percent(1, 2) == 33.3 and percent(0, 0) is None
    assert (
        export_filename(["compliance", "Core / DC"], datetime(2026, 1, 2, 3, 4), "csv")
        == "compliance-Core_DC-20260102-0304.csv"
    )
    rows = list(csv.reader(io.StringIO(grouped_csv(("Group", "A", "B"), {"g": [["=1+1", 2]]}).decode())))
    assert rows == [["Group", "A", "B"], ["g", "'=1+1", "2"]]


def test_report_counts_profiles_hosts_and_the_plan():
    results = [
        {
            "host_id": 1,
            "hostname": "lab-r1",
            "ip_address": "192.0.2.1",
            "group_name": "lab",
            "profile_id": 10,
            "profile_name": "Lab Baseline",
            "status": "non-compliant",
            "scanned_at": "2026-01-01 00:00:00",
            "findings": _findings(BASELINE_RULES, {"HTTP off", "NTP"}),
        },
        {
            "host_id": 2,
            "hostname": "lab-r2",
            "ip_address": "192.0.2.2",
            "group_name": "lab",
            "profile_id": 10,
            "profile_name": "Lab Baseline",
            "status": "non-compliant",
            "scanned_at": "2026-01-02 00:00:00",
            "findings": _findings(BASELINE_RULES, {"HTTP off"}),
        },
        {
            "host_id": 3,
            "hostname": "lab-r3",
            "ip_address": "192.0.2.3",
            "group_name": "lab",
            "profile_id": 10,
            "profile_name": "Lab Baseline",
            "status": "error",
            "error": "Timed out",
            "scanned_at": "2026-01-03 00:00:00",
            "findings": json.dumps([{"name": "config_capture", "passed": False, "detail": "Timed out"}]),
        },
    ]
    profiles = [{"id": 10, "name": "Lab Baseline", "severity": "high", "rules": json.dumps(BASELINE_RULES)}]
    report = build_report(results, profiles, generated_at="2026-01-04 00:00:00")
    summary = dict((row[0], row[1]) for row in report.summary)
    assert summary["Hosts scanned (host x profile)"] == 3
    assert summary["Hosts compliant"] == 0 and summary["Hosts non-compliant"] == 2
    assert summary["Hosts whose scan failed"] == 1
    assert summary["Rules evaluated"] == 6 and summary["Rules failed"] == 3 and summary["Rules passed"] == 3
    assert summary["Compliance % (passed of evaluated rules)"] == 50.0
    assert summary["Configuration changes needed (rule x host)"] == 3
    assert summary["Changes with no fix commands (manual)"] == 0
    assert summary["Oldest scan in this report"] == "2026-01-01 00:00:00"

    assert report.profiles == [["Lab Baseline", "high", 3, 0, 2, 1, 6, 3, 3, 50.0, 2, 2]]
    error_row = report.hosts[2]
    assert error_row[HOST_COLUMNS.index("Status")] == "error"
    assert error_row[HOST_COLUMNS.index("Scan error")] == "Timed out"

    # The most widespread failing rule first, with its fix guidance.
    first = dict(zip(PLAN_COLUMNS, report.plan[0], strict=True))
    assert first["Rule"] == "HTTP off" and first["Hosts failing"] == 2
    assert first["Affected hosts"] == "lab-r1 (192.0.2.1)\nlab-r2 (192.0.2.2)"
    assert first["Fix commands"] == "no ip http server" and first["Risk"] == "medium"
    assert first["What the fix changes"] == "Turns off the HTTP server."
    assert first["Requirement"] == "Must contain: no ip http server"
    assert first["Edit before pushing"] is False and first["Profile severity"] == "high"
    ntp = next(dict(zip(PLAN_COLUMNS, row, strict=True)) for row in report.plan if row[1] == "NTP")
    assert ntp["Hosts failing"] == 1 and ntp["Edit before pushing"] is True

    rows = report.findings["Lab Baseline"]
    assert len(rows) == 3 and {row[FINDING_COLUMNS.index("Result")] for row in rows} == {RESULT_FAIL}
    with_passed = build_report(results, profiles, generated_at="x", include_passed=True)
    results_listed = [row[FINDING_COLUMNS.index("Result")] for row in with_passed.findings["Lab Baseline"]]
    assert len(results_listed) == 6 and results_listed.count(RESULT_PASS) == 3

    csv_rows = list(csv.reader(io.StringIO(report_csv(report).decode())))
    assert csv_rows[0][:3] == ["Profile", "Host", "IP address"]
    assert all(row[0] == "Lab Baseline" for row in csv_rows[1:])


# ── API ──────────────────────────────────────────────────────────────────────


def test_api_workbook(env):
    resp = env["api"].get(EXPORT)
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/vnd.openxmlformats")
    disposition = resp.headers["content-disposition"]
    assert 'filename="compliance-' in disposition and disposition.endswith('.xlsx"')
    sheets = xlsx_reader.sheets(resp.content)
    assert list(sheets) == [*FIRST_TABS, "Export Baseline", "Export Hardening"]
    summary = _summary(sheets)
    assert summary["Hosts scanned (host x profile)"] == "5"
    assert summary["Hosts whose scan failed"] == "1"
    assert summary["Group"] == "All groups"

    hosts = sheets["By host"]
    assert hosts[0] == list(HOST_COLUMNS)
    errors = [row for row in hosts[1:] if row[HOST_COLUMNS.index("Status")] == "error"]
    assert len(errors) == 1 and errors[0][HOST_COLUMNS.index("Scan error")] == "Authentication failed"
    assert set(_by_column(hosts[0], hosts[1:], "Group")) == {"export-group-a", "export-group-b"}

    baseline = sheets["Export Baseline"]
    assert baseline[0] == list(FINDING_COLUMNS)
    assert sorted(_by_column(baseline[0], baseline[1:], "Host")) == ["export-a1"] * 3 + ["export-a2"]
    assert sheets["Export Hardening"][1:] == []
    plan = sheets["Remediation plan"]
    assert plan[1][:4] == ["Export Baseline", "HTTP off", "Must contain: no ip http server", "2"]


def test_api_csv_include_passed_and_filters(env):
    resp = env["api"].get(EXPORT, params={"format": "csv", "include_passed": "true"})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/csv")
    assert resp.headers["content-disposition"].endswith('.csv"')
    rows = list(csv.reader(io.StringIO(resp.text)))
    assert rows[0] == ["Profile", *FINDING_COLUMNS]
    # 3 baseline hosts x 3 rules, and export-a1's one hardening rule.
    assert len(rows) - 1 == 10
    assert "'=Banner" in {row[1 + FINDING_COLUMNS.index("Rule")] for row in rows[1:]}

    only = env["api"].get(EXPORT, params={"profile_id": env["profiles"]["hardening"]})
    sheets = xlsx_reader.sheets(only.content)
    assert list(sheets) == [*FIRST_TABS, "Export Hardening"]
    assert "Export_Hardening" in only.headers["content-disposition"]

    group_b = env["api"].get(EXPORT, params={"group_id": env["groups"]["b"]})
    sheets = xlsx_reader.sheets(group_b.content)
    assert {row[0] for row in sheets["By host"][1:]} == {"export-b1"}
    assert _summary(sheets)["Group"] == "export-group-b"
    assert "export-group-b" in group_b.headers["content-disposition"]

    assert env["api"].get(EXPORT, params={"format": "pdf"}).status_code == 422
    empty = xlsx_reader.sheets(env["api"].get(EXPORT, params={"profile_id": 999999}).content)
    assert list(empty) == FIRST_TABS


def test_scoped_caller_sees_only_its_groups(env):
    user = user_client(env["api"], "export-scoped", features=["compliance"], read_groups=[env["groups"]["a"]])
    resp = user.get(EXPORT)
    assert resp.status_code == 200, resp.text
    sheets = xlsx_reader.sheets(resp.content)
    assert {row[0] for row in sheets["By host"][1:]} == {"export-a1", "export-a2"}
    assert _summary(sheets)["Hosts whose scan failed"] == "0"
    # Asking for a group it cannot read gives an empty export, not its hosts.
    other = xlsx_reader.sheets(user.get(EXPORT, params={"group_id": env["groups"]["b"]}).content)
    assert other["By host"][1:] == []
    assert "export-group-b" not in json.dumps(other)


def test_export_needs_the_compliance_feature(env):
    user = user_client(env["api"], "export-no-feature", features=["inventory"])
    assert user.get(EXPORT).status_code == 403


def test_report_says_which_sections_a_rule_checks():
    rule = {
        "name": "Guard",
        "type": "section_match",
        "section": "^interface",
        "pattern": "guard",
        "section_if": "trunk",
    }
    for extra, also in (
        ({}, ""),
        (
            {"default_if": "^guard all", "default_unless": "guard none"},
            "; or globally ^guard all; unless one has guard none",
        ),
        ({"default_unless": "guard none"}, ""),  # overrides nothing
    ):
        result = {"host_id": 1, "hostname": "lab-r1", "profile_id": 10, "profile_name": "P", "status": "non-compliant"}
        result["findings"] = json.dumps([{**rule, **extra, "passed": False}])
        report = build_report([result], [], generated_at="x")
        wanted = f"Every section must match regex (^interface; with trunk{also}): guard"
        assert report.findings["P"][0][FINDING_COLUMNS.index("Requirement")] == wanted


def test_report_lists_but_does_not_count_rules_that_do_not_apply():
    findings = [
        {"name": "HTTP off", "passed": True},
        {"name": "NTP", "passed": True, "not_applicable": True, "detail": "Not applicable: only checked when X"},
    ]
    result = {"host_id": 1, "hostname": "lab-r1", "profile_id": 10, "profile_name": "P", "status": "compliant"}
    result["findings"] = json.dumps(findings)
    report = build_report([result], [], generated_at="x", include_passed=True)
    assert dict((r[0], r[1]) for r in report.summary)["Rules evaluated"] == 1
    listed = [row[FINDING_COLUMNS.index("Result")] for row in report.findings["P"]]
    assert listed == [RESULT_PASS, "Not applicable"]
    assert report.plan == []
    assert build_report([result], [], generated_at="x").findings["P"] == []
