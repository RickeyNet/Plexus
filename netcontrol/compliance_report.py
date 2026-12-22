"""The compliance exports: what a set of scanned devices needs changed to
pass their profiles, as a workbook or a CSV.

The first part is shared by every compliance export (this host one and the
Meraki one in ``netcontrol.integrations.meraki.compliance_report``): the
result words, the pass rate, the tally of rule outcomes, the findings
parser, the CSV writer and the download file name, so both read the same.

The host (on-prem, CLI config) export is built from the latest result per
host and profile (the Host Status view) with its findings. ``build_report``
turns those results into plain rows; ``report_workbook`` lays them out as
tabs and ``report_csv`` as one flat file:

* **Summary**: the overall numbers (hosts by status, rules passed and
  failed, the compliance score, the changes needed).
* **By profile**: the same counts per compliance profile.
* **By host**: one row per scanned host and profile with its counts, and
  why the scan failed for an ``error`` row.
* **Remediation plan**: one row per failing rule with how many hosts fail
  it and which, its fix commands and what they change, their impact and risk.
* One tab per profile listing each finding to fix: the host, the rule,
  what was found, the requirement and the fix commands. Passing rules are
  listed too when asked for.

The CSV holds the finding rows of every profile, with a Profile column first.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from netcontrol import xlsx
from netcontrol.compliance_checks import CHECKS, RULE_TYPE as CONFIG_CHECK
from netcontrol.compliance_guidance import rules_with_guidance
from netcontrol.csv_cells import csv_text_cell

# ── Shared by every compliance export ───────────────────────────────────────

RESULT_FAIL = "Fail"
RESULT_UNREADABLE = "Could not read"
RESULT_PASS = "Pass"
RESULT_NOT_APPLICABLE = "Not applicable"

SUMMARY_COLUMNS = ("Metric", "Value")

# Affected targets (hosts, organizations...) named in one Remediation plan
# cell; the count says the rest.
MAX_TARGETS_LISTED = 25


def percent(passed: int, failed: int) -> float | None:
    """The share of readable checks that passed, rounded to 0.1; ``None``
    when no check could be read."""
    readable = passed + failed
    return round(100.0 * passed / readable, 1) if readable else None


def parse_findings(raw: object) -> list[dict[str, Any]]:
    """A result's findings (stored as JSON text or a list) as a list of dicts."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError:
            return []
    return [f for f in raw if isinstance(f, dict)] if isinstance(raw, list) else []


@dataclass
class Tally:
    """Counts of rule outcomes, and the targets and rules that fail."""

    evaluated: int = 0
    passed: int = 0
    failed: int = 0
    unreadable: int = 0
    targets: set[Any] = field(default_factory=set)
    checks: set[str] = field(default_factory=set)

    def add(self, outcome: str, target: Any, check: str) -> None:
        self.evaluated += 1
        if outcome == RESULT_PASS:
            self.passed += 1
        elif outcome == RESULT_UNREADABLE:
            self.unreadable += 1
        else:
            self.failed += 1
            self.targets.add(target)
            self.checks.add(check)


def grouped_csv(columns: Sequence[str], groups: Mapping[str, Iterable[Sequence[Any]]]) -> bytes:
    """The rows of every group as one CSV, the group's name first (``columns``
    names it too); text cells are guarded so a spreadsheet does not run them
    as formulas."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(columns)
    for name, rows in groups.items():
        for row in rows:
            writer.writerow([csv_text_cell(v) if isinstance(v, str) else v for v in (name, *row)])
    return output.getvalue().encode("utf-8")


def export_filename(parts: Iterable[str], now: datetime, fmt: str) -> str:
    """The download name of an export: ``parts`` and the time joined by
    ``-``, anything but letters, digits, ``.``, ``_`` and ``-`` made ``_``."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", "-".join([*parts, now.strftime("%Y%m%d-%H%M")])).strip("_")
    return f"{stem}.{fmt}"


def export_media_type(fmt: str) -> str:
    return "text/csv; charset=utf-8" if fmt == "csv" else xlsx.XLSX_MEDIA_TYPE


# ── The host compliance export ──────────────────────────────────────────────

STATUS_COMPLIANT = "compliant"
STATUS_NON_COMPLIANT = "non-compliant"
STATUS_ERROR = "error"

RULE_TYPE_LABELS = {
    "must_contain": "Must contain",
    "must_not_contain": "Must not contain",
    "regex_match": "Must match regex",
    "regex_not_match": "Must not match regex",
    "section_match": "Every section must match regex",
    CONFIG_CHECK: "Config check",
}

PROFILE_COLUMNS = (
    "Profile",
    "Severity",
    "Hosts scanned",
    "Compliant",
    "Non-compliant",
    "Scan errors",
    "Rules evaluated",
    "Passed",
    "Failed",
    "Compliance %",
    "Hosts needing changes",
    "Distinct rules failing",
)
HOST_COLUMNS = (
    "Host",
    "IP address",
    "Group",
    "Profile",
    "Status",
    "Rules",
    "Passed",
    "Failed",
    "Compliance %",
    "Scanned at",
    "Scan error",
)
PLAN_COLUMNS = (
    "Profile",
    "Rule",
    "Requirement",
    "Hosts failing",
    "Groups",
    "Affected hosts",
    "Example finding",
    "Fix commands",
    "What the fix changes",
    "Impact",
    "Risk",
    "Edit before pushing",
    "Profile severity",
)
FINDING_COLUMNS = (
    "Host",
    "IP address",
    "Group",
    "Profile severity",
    "Rule",
    "Result",
    "Finding",
    "Requirement",
    "Fix commands",
    "Risk",
    "Scanned at",
)
CSV_COLUMNS = ("Profile", *FINDING_COLUMNS)


def requirement(rule: dict[str, Any]) -> str:
    """What a rule asks of the config: ``Must contain: ntp server``; of some
    sections, where it names them; in words, where it names a check."""
    rule_type = str(rule.get("type") or "must_contain")
    asked = str(rule.get("pattern") or "")
    if rule_type == CONFIG_CHECK:
        check = CHECKS.get(str(rule.get("check") or ""))
        asked = check.description if check else f"unknown check {rule.get('check')}"
    if not asked:
        return ""
    label, section = RULE_TYPE_LABELS.get(rule_type, rule_type), _sections_checked(rule)
    return f"{label} ({section}): {asked}" if section else f"{label}: {asked}"


def _sections_checked(rule: dict[str, Any]) -> str:
    """The sections a ``section_match`` rule is about, and the global command
    that sets them all; "" for another rule."""
    section = str(rule.get("section") or "")
    default_if = rule.get("default_if")
    parts = [
        ("with", rule.get("section_if")),
        ("without", rule.get("section_unless")),
        ("or globally", default_if),
        ("unless one has", rule.get("default_unless") if default_if else None),
    ]
    return "; ".join([section, *(f"{word} {regex}" for word, regex in parts if regex)]) if section else ""


def _host_label(result: dict[str, Any]) -> str:
    name = str(result.get("hostname") or "")
    ip = str(result.get("ip_address") or "")
    return f"{name} ({ip})" if name and ip else name or ip


@dataclass
class _PlanItem:
    profile: str
    name: str
    requirement: str
    guidance: dict[str, Any]
    severity: str
    example: str = ""
    hosts: dict[Any, str] = field(default_factory=dict)
    groups: set[str] = field(default_factory=set)


@dataclass
class Report:
    """The rows of every tab of an export."""

    summary: list[list[Any]]
    profiles: list[list[Any]]
    hosts: list[list[Any]]
    plan: list[list[Any]]
    # Profile name -> finding rows (FINDING_COLUMNS), in profile name order.
    findings: dict[str, list[list[Any]]]


def _guidance_by_profile(profiles: Iterable[dict[str, Any]]) -> dict[Any, dict[str, dict[str, Any]]]:
    """Profile id -> rule name -> the rule with its fix guidance."""
    out: dict[Any, dict[str, dict[str, Any]]] = {}
    for profile in profiles:
        rules = rules_with_guidance(profile.get("rules"), str(profile.get("name") or ""))
        out[profile.get("id")] = {str(r.get("name") or ""): r for r in rules}
    return out


def build_report(
    results: Iterable[dict[str, Any]],
    profiles: Iterable[dict[str, Any]],
    *,
    generated_at: str,
    include_passed: bool = False,
    group_label: str = "",
) -> Report:
    """The export of ``results`` (latest result per host and profile, each
    with its ``findings``, ``group_name`` and, on an ``error`` row, the
    reason in ``error``). ``profiles`` are the compliance profiles (their
    rules give each finding its fix guidance and severity). ``include_passed``
    lists passing rules on the profile tabs too (the counts always include
    them), and rules that do not apply to a host (never counted); ``group_label`` names the group filter in the summary."""
    profile_list = list(profiles)
    guidance = _guidance_by_profile(profile_list)
    severities = {p.get("id"): str(p.get("severity") or "") for p in profile_list}

    overall = Tally()
    by_profile: dict[str, Tally] = {}
    profile_hosts: dict[str, dict[str, int]] = {}
    profile_severity: dict[str, str] = {}
    plan: dict[tuple[str, str], _PlanItem] = {}
    finding_rows: dict[str, list[list[Any]]] = {}
    host_rows: list[list[Any]] = []
    status_counts = {STATUS_COMPLIANT: 0, STATUS_NON_COMPLIANT: 0, STATUS_ERROR: 0}
    scanned: list[str] = []

    ordered = sorted(
        results,
        key=lambda r: (
            str(r.get("hostname") or "").lower(),
            str(r.get("profile_name") or "").lower(),
        ),
    )
    for result in ordered:
        profile_id = result.get("profile_id")
        profile = str(result.get("profile_name") or "")
        severity = severities.get(profile_id, "")
        rules = guidance.get(profile_id, {})
        host_key = result.get("host_id")
        hostname = str(result.get("hostname") or "")
        ip = str(result.get("ip_address") or "")
        group = str(result.get("group_name") or "")
        scanned_at = str(result.get("scanned_at") or "")
        is_error = result.get("status") == STATUS_ERROR
        profile_severity[profile] = severity
        if scanned_at:
            scanned.append(scanned_at)

        tally = by_profile.setdefault(profile, Tally())
        host_tally = Tally()
        counts = profile_hosts.setdefault(profile, {STATUS_COMPLIANT: 0, STATUS_NON_COMPLIANT: 0, STATUS_ERROR: 0})
        for finding in [] if is_error else parse_findings(result.get("findings")):
            name = str(finding.get("name") or "")
            outcome = RESULT_PASS if finding.get("passed") is True else RESULT_FAIL
            if finding.get("not_applicable"):
                # Listed with the passing rules, never counted.
                outcome = RESULT_NOT_APPLICABLE
            else:
                host_tally.add(outcome, host_key, name)
                tally.add(outcome, host_key, name)
                overall.add(outcome, host_key, name)
            rule = rules.get(name) or {}
            commands = [str(c) for c in rule.get("remediation") or finding.get("remediation") or []]
            rule_requirement = requirement(rule or finding)
            detail = str(finding.get("detail") or "")
            if outcome == RESULT_FAIL:
                item = plan.setdefault(
                    (profile, name),
                    _PlanItem(
                        profile=profile,
                        name=name,
                        requirement=rule_requirement,
                        guidance={**rule, "remediation": commands},
                        severity=severity,
                        example=detail,
                    ),
                )
                item.hosts.setdefault(host_key, _host_label(result))
                if group:
                    item.groups.add(group)
            if outcome != RESULT_FAIL and not include_passed:
                continue
            finding_rows.setdefault(profile, []).append(
                [
                    hostname,
                    ip,
                    group,
                    severity,
                    name,
                    outcome,
                    detail,
                    rule_requirement,
                    "\n".join(commands),
                    str(rule.get("remediation_risk") or "") if commands else "",
                    scanned_at,
                ]
            )

        status = STATUS_ERROR if is_error else STATUS_NON_COMPLIANT if host_tally.failed else STATUS_COMPLIANT
        status_counts[status] += 1
        counts[status] += 1
        host_rows.append(
            [
                hostname,
                ip,
                group,
                profile,
                status,
                host_tally.evaluated,
                host_tally.passed,
                host_tally.failed,
                percent(host_tally.passed, host_tally.failed),
                scanned_at,
                str(result.get("error") or "") if is_error else "",
            ]
        )

    names = sorted(by_profile, key=lambda n: (n.lower(), n))
    profile_rows = [
        [
            name,
            profile_severity.get(name, ""),
            sum(profile_hosts[name].values()),
            profile_hosts[name][STATUS_COMPLIANT],
            profile_hosts[name][STATUS_NON_COMPLIANT],
            profile_hosts[name][STATUS_ERROR],
            t.evaluated,
            t.passed,
            t.failed,
            percent(t.passed, t.failed),
            len(t.targets),
            len(t.checks),
        ]
        for name, t in ((name, by_profile[name]) for name in names)
    ]
    plan_rows = []
    for item in sorted(plan.values(), key=lambda i: (-len(i.hosts), i.profile.lower(), i.name.lower())):
        hosts = sorted(item.hosts.values(), key=str.lower)
        commands = item.guidance.get("remediation") or []
        plan_rows.append(
            [
                item.profile,
                item.name,
                item.requirement,
                len(hosts),
                ", ".join(sorted(item.groups)),
                "\n".join(xlsx.capped(hosts, MAX_TARGETS_LISTED)),
                item.example,
                "\n".join(commands),
                str(item.guidance.get("remediation_description") or ""),
                str(item.guidance.get("remediation_impact") or ""),
                str(item.guidance.get("remediation_risk") or "") if commands else "",
                bool(item.guidance.get("remediation_needs_edit")) if commands else None,
                item.severity,
            ]
        )

    changes = sum(len(item.hosts) for item in plan.values())
    manual = sum(len(item.hosts) for item in plan.values() if not item.guidance.get("remediation"))
    summary: list[list[Any]] = [
        ["Generated (UTC)", generated_at],
        ["Profiles", ", ".join(n for n in names if n) or "None"],
        ["Group", group_label or "All groups"],
        ["Oldest scan in this report", min(scanned) if scanned else ""],
        ["Newest scan in this report", max(scanned) if scanned else ""],
        ["Hosts scanned (host x profile)", len(host_rows)],
        ["Hosts compliant", status_counts[STATUS_COMPLIANT]],
        ["Hosts non-compliant", status_counts[STATUS_NON_COMPLIANT]],
        ["Hosts whose scan failed", status_counts[STATUS_ERROR]],
        ["Rules evaluated", overall.evaluated],
        ["Rules passed", overall.passed],
        ["Rules failed", overall.failed],
        ["Compliance % (passed of evaluated rules)", percent(overall.passed, overall.failed)],
        ["Distinct rules failing", len(overall.checks)],
        ["Hosts needing configuration changes", len(overall.targets)],
        ["Configuration changes needed (rule x host)", changes],
        ["Changes with no fix commands (manual)", manual],
    ]
    return Report(
        summary=summary,
        profiles=profile_rows,
        hosts=host_rows,
        plan=plan_rows,
        findings={name: finding_rows.get(name, []) for name in names},
    )


def report_workbook(report: Report) -> bytes:
    """The export as an ``.xlsx`` file: Summary, By profile, By host,
    Remediation plan, then one tab of findings per profile."""
    sheets = [
        xlsx.Sheet("Summary", SUMMARY_COLUMNS, report.summary),
        xlsx.Sheet("By profile", PROFILE_COLUMNS, report.profiles),
        xlsx.Sheet("By host", HOST_COLUMNS, report.hosts),
        xlsx.Sheet("Remediation plan", PLAN_COLUMNS, report.plan),
    ]
    sheets.extend(xlsx.Sheet(title, FINDING_COLUMNS, rows) for title, rows in report.findings.items())
    return xlsx.workbook_of(sheets)


def report_csv(report: Report) -> bytes:
    """The finding rows of every profile as one CSV, the profile first."""
    return grouped_csv(CSV_COLUMNS, report.findings)
