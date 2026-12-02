"""The Meraki compliance export: what a set of scanned organizations needs
changed to pass their profiles, as a workbook or a CSV.

Built from the latest result per target and profile (the Target Status
view) with its findings. ``build_report`` turns those results into plain
rows; ``report_workbook`` lays them out as tabs and ``report_csv`` as one
flat file:

* **Summary**: the overall numbers (targets by status, checks passed,
  failed and unreadable, the compliance score, the changes needed).
* **By topic**: the same counts per topic (switching, security appliance,
  wireless, network services, dashboard and organization).
* **By target**: one row per scanned organization, network, switch or SSID
  and profile with its counts.
* **Remediation plan**: one row per failing check with its requirement,
  how many targets fail it and which.
* One tab per topic listing each finding to fix: the target, the check,
  what was found and what to set, the evidence (ports, admins, rules...)
  and the IOS equivalent. Passing checks are listed too when asked for.

The CSV holds the finding rows of every topic, with a Topic column first.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from netcontrol import xlsx
from netcontrol.csv_cells import csv_text_cell
from netcontrol.integrations.meraki.compliance import CATEGORIES, CHECKS

# Affected targets named in one Remediation plan cell; the count says the rest.
_MAX_TARGETS_LISTED = 25
# Evidence lines (ports, admins, rules...) in one finding cell.
_MAX_EVIDENCE_LINES = 50

TARGET_KIND_LABELS = {"org": "Organization", "network": "Network", "device": "Device", "ssid": "SSID"}

RESULT_FAIL = "Fail"
RESULT_UNREADABLE = "Could not read"
RESULT_PASS = "Pass"

SUMMARY_COLUMNS = ("Metric", "Value")
TOPIC_COLUMNS = (
    "Topic",
    "Checks evaluated",
    "Passed",
    "Failed",
    "Could not read",
    "Compliance %",
    "Targets needing changes",
    "Distinct checks failing",
)
TARGET_COLUMNS = (
    "Organization",
    "Network",
    "Target",
    "Target type",
    "Model",
    "Serial",
    "Profile",
    "Status",
    "Checks",
    "Passed",
    "Failed",
    "Could not read",
    "Compliance %",
    "Scanned at",
)
PLAN_COLUMNS = (
    "Topic",
    "Check",
    "Requirement",
    "Targets failing",
    "Organizations",
    "Affected targets",
    "Example finding",
    "IOS equivalent",
    "Profile severity",
    "Check id",
)
FINDING_COLUMNS = (
    "Organization",
    "Network",
    "Target",
    "Target type",
    "Model",
    "Serial",
    "Profile",
    "Profile severity",
    "Check",
    "Result",
    "Finding and required change",
    "Evidence",
    "Requirement",
    "IOS equivalent",
    "Check id",
    "Scanned at",
)
CSV_COLUMNS = ("Topic", *FINDING_COLUMNS)


def topic_label(category: str) -> str:
    return CATEGORIES.get(category, category or "Other")


def _percent(passed: int, failed: int) -> float | None:
    """The share of readable checks that passed, rounded to 0.1; ``None``
    when no check could be read."""
    readable = passed + failed
    return round(100.0 * passed / readable, 1) if readable else None


def _findings(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw = result.get("findings")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError:
            return []
    return [f for f in raw or [] if isinstance(f, dict)]


def _outcome(finding: dict[str, Any]) -> str:
    if finding.get("unreadable"):
        return RESULT_UNREADABLE
    return RESULT_PASS if finding.get("passed") is True else RESULT_FAIL


def _target_label(result: dict[str, Any]) -> str:
    name = str(result.get("target_name") or result.get("target_id") or "")
    network = str(result.get("network_name") or "")
    if result.get("target_kind") in ("device", "ssid") and network:
        return f"{network} / {name}"
    return name


@dataclass
class _Tally:
    evaluated: int = 0
    passed: int = 0
    failed: int = 0
    unreadable: int = 0
    targets: set[tuple[Any, ...]] = field(default_factory=set)
    checks: set[str] = field(default_factory=set)

    def add(self, outcome: str, target: tuple[Any, ...], check: str) -> None:
        self.evaluated += 1
        if outcome == RESULT_PASS:
            self.passed += 1
        elif outcome == RESULT_UNREADABLE:
            self.unreadable += 1
        else:
            self.failed += 1
            self.targets.add(target)
            self.checks.add(check)


@dataclass
class _PlanItem:
    category: str
    name: str
    ios_equivalent: str
    example: str = ""
    targets: dict[tuple[Any, ...], str] = field(default_factory=dict)
    orgs: set[str] = field(default_factory=set)
    severities: set[str] = field(default_factory=set)


@dataclass
class Report:
    """The rows of every tab of an export."""

    summary: list[list[Any]]
    topics: list[list[Any]]
    targets: list[list[Any]]
    plan: list[list[Any]]
    # Topic label -> finding rows (FINDING_COLUMNS), in topic order.
    findings: dict[str, list[list[Any]]]


def build_report(
    results: Iterable[dict[str, Any]],
    *,
    generated_at: str,
    include_passed: bool = False,
    category: str | None = None,
) -> Report:
    """The export of ``results`` (latest result per target and profile, each
    with its ``findings``). ``category`` keeps the findings of one topic;
    ``include_passed`` lists passing checks on the topic tabs too (the counts
    always include them)."""
    overall = _Tally()
    by_topic: dict[str, _Tally] = {}
    plan: dict[str, _PlanItem] = {}
    finding_rows: dict[str, list[list[Any]]] = {}
    target_rows: list[list[Any]] = []
    status_counts = {"compliant": 0, "non-compliant": 0, "error": 0}
    orgs: set[str] = set()
    profiles: set[str] = set()
    scanned: list[str] = []

    for result in results:
        findings = _findings(result)
        if category:
            findings = [f for f in findings if f.get("category") == category]
            if not findings:
                continue
        org = str(result.get("org_name") or "")
        profile = str(result.get("profile_name") or "")
        severity = str(result.get("profile_severity") or "")
        target_key = (result.get("org_ref"), result.get("target_kind"), result.get("target_id"))
        target = _target_label(result)
        kind = TARGET_KIND_LABELS.get(str(result.get("target_kind") or ""), str(result.get("target_kind") or ""))
        scanned_at = str(result.get("scanned_at") or "")
        orgs.add(org)
        profiles.add(profile)
        if scanned_at:
            scanned.append(scanned_at)

        tally = _Tally()
        for finding in findings:
            outcome = _outcome(finding)
            check_id = str(finding.get("check") or "")
            topic = str(finding.get("category") or "")
            tally.add(outcome, target_key, check_id)
            overall.add(outcome, target_key, check_id)
            by_topic.setdefault(topic, _Tally()).add(outcome, target_key, check_id)
            check = CHECKS.get(check_id)
            detail = str(finding.get("detail") or "")
            if outcome == RESULT_FAIL:
                item = plan.setdefault(
                    check_id,
                    _PlanItem(
                        category=topic,
                        name=str(finding.get("name") or (check.name if check else check_id)),
                        ios_equivalent=str(finding.get("ios_equivalent") or ""),
                        example=detail,
                    ),
                )
                item.targets.setdefault(target_key, f"{org}: {target}" if org else target)
                item.orgs.add(org)
                if severity:
                    item.severities.add(severity)
            if outcome == RESULT_PASS and not include_passed:
                continue
            evidence = [str(e) for e in finding.get("evidence") or []]
            if len(evidence) > _MAX_EVIDENCE_LINES:
                evidence = [*evidence[:_MAX_EVIDENCE_LINES], f"... and {len(evidence) - _MAX_EVIDENCE_LINES} more"]
            finding_rows.setdefault(topic, []).append(
                [
                    org,
                    str(result.get("network_name") or ""),
                    str(result.get("target_name") or ""),
                    kind,
                    str(result.get("model") or ""),
                    str(result.get("serial") or ""),
                    profile,
                    severity,
                    str(finding.get("name") or check_id),
                    outcome,
                    detail,
                    "\n".join(evidence),
                    check.description if check else "",
                    str(finding.get("ios_equivalent") or ""),
                    check_id,
                    scanned_at,
                ]
            )

        status = "non-compliant" if tally.failed else "error" if tally.unreadable else "compliant"
        status_counts[status] += 1
        target_rows.append(
            [
                org,
                str(result.get("network_name") or ""),
                str(result.get("target_name") or ""),
                kind,
                str(result.get("model") or ""),
                str(result.get("serial") or ""),
                profile,
                status,
                tally.evaluated,
                tally.passed,
                tally.failed,
                tally.unreadable,
                _percent(tally.passed, tally.failed),
                scanned_at,
            ]
        )

    order = {key: index for index, key in enumerate(CATEGORIES)}

    def topic_order(key: str) -> tuple[int, str]:
        return order.get(key, len(order)), key

    topics = sorted(by_topic, key=topic_order)
    topic_rows = [
        [
            topic_label(key),
            t.evaluated,
            t.passed,
            t.failed,
            t.unreadable,
            _percent(t.passed, t.failed),
            len(t.targets),
            len(t.checks),
        ]
        for key, t in ((key, by_topic[key]) for key in topics)
    ]
    plan_rows = []
    for check_id, item in sorted(
        plan.items(), key=lambda pair: (-len(pair[1].targets), topic_order(pair[1].category), pair[1].name)
    ):
        names = sorted(item.targets.values())
        listed = names[:_MAX_TARGETS_LISTED]
        if len(names) > len(listed):
            listed.append(f"... and {len(names) - len(listed)} more")
        check = CHECKS.get(check_id)
        plan_rows.append(
            [
                topic_label(item.category),
                item.name,
                check.description if check else "",
                len(names),
                ", ".join(sorted(o for o in item.orgs if o)),
                "\n".join(listed),
                item.example,
                item.ios_equivalent,
                ", ".join(sorted(item.severities)),
                check_id,
            ]
        )

    summary: list[list[Any]] = [
        ["Generated (UTC)", generated_at],
        ["Organizations", ", ".join(sorted(o for o in orgs if o)) or "None"],
        ["Profiles", ", ".join(sorted(p for p in profiles if p)) or "None"],
        ["Topic", topic_label(category) if category else "All topics"],
        ["Oldest scan in this report", min(scanned) if scanned else ""],
        ["Newest scan in this report", max(scanned) if scanned else ""],
        ["Targets scanned (target x profile)", len(target_rows)],
        ["Targets compliant", status_counts["compliant"]],
        ["Targets non-compliant", status_counts["non-compliant"]],
        ["Targets that could not be fully read", status_counts["error"]],
        ["Checks evaluated", overall.evaluated],
        ["Checks passed", overall.passed],
        ["Checks failed", overall.failed],
        ["Checks that could not be read", overall.unreadable],
        ["Compliance % (passed of readable checks)", _percent(overall.passed, overall.failed)],
        ["Distinct checks failing", len(overall.checks)],
        ["Targets needing configuration changes", len(overall.targets)],
        ["Configuration changes needed (check x target)", sum(len(item.targets) for item in plan.values())],
    ]
    return Report(
        summary=summary,
        topics=topic_rows,
        targets=target_rows,
        plan=plan_rows,
        findings={topic_label(key): finding_rows.get(key, []) for key in topics},
    )


def report_workbook(report: Report) -> bytes:
    """The export as an ``.xlsx`` file: Summary, By topic, By target,
    Remediation plan, then one tab of findings per topic."""
    sheets = [
        xlsx.Sheet("Summary", SUMMARY_COLUMNS, report.summary),
        xlsx.Sheet("By topic", TOPIC_COLUMNS, report.topics),
        xlsx.Sheet("By target", TARGET_COLUMNS, report.targets),
        xlsx.Sheet("Remediation plan", PLAN_COLUMNS, report.plan),
    ]
    sheets.extend(xlsx.Sheet(title, FINDING_COLUMNS, rows) for title, rows in report.findings.items())
    return xlsx.workbook_of(sheets)


def report_csv(report: Report) -> bytes:
    """The finding rows of every topic as one CSV, the topic first; text
    cells are guarded so a spreadsheet does not run them as formulas."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(CSV_COLUMNS)
    for topic, rows in report.findings.items():
        for row in rows:
            writer.writerow([csv_text_cell(v) if isinstance(v, str) else v for v in (topic, *row)])
    return output.getvalue().encode("utf-8")
