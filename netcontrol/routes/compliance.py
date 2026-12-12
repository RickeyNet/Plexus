"""
compliance.py -- Compliance profile CRUD, assignment management, scan execution,
admin scheduling, and background compliance check loop. Fixing failed rules
on devices (remediation) lives in ``netcontrol.routes.compliance_remediation``.

Object scope: profiles are a shared catalogue (read by everyone, changed by
unrestricted callers only); an assignment follows its inventory group and a
scan result, status row or scan its hosts, so an account limited to
selected inventory groups sees and runs them for its own groups and hosts
(writable ones to change or scan).
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from routes.user_regex import UserRegex, compile_user_regex

import netcontrol.routes.state as state
from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.compliance_checks import CHECKS, RULE_TYPE as _CHECK_TYPE, config_blocks
from netcontrol.compliance_guidance import (
    commands_for_every_vty,
    every_vty_settings,
    parse_rules,
    rule_condition,
    rules_with_guidance,
    validate_remediation_fields,
)
from netcontrol.compliance_report import (
    build_report as build_compliance_report,
    export_filename,
    export_media_type,
    report_csv as compliance_report_csv,
    report_workbook as compliance_report_workbook,
)
from netcontrol.integrations.meraki.compliance import is_meraki_rule
from netcontrol.object_scope import (
    group_filter,
    request_scope,
    require_group,
    require_host,
    require_host_ids,
    require_model_write,
    require_object_host,
    scope_exempt,
    scoped,
)
from netcontrol.routes import background_jobs
from netcontrol.routes.config_visibility import mask_config_text, mask_lines
from netcontrol.routes.device_config import ON_DEMAND_MAX_AGE_SECONDS, get_device_config
from netcontrol.routes.meraki_compliance import (
    run_due_assignments as _run_due_meraki_assignments,
    validate_meraki_rules,
)
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    credential_session,
    require_credential_access,
    supervise_task,
)
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.compliance")

# background_jobs kind of the multi-host scans (distinct from the Meraki one).
_SCAN_JOB_KIND = "compliance-scan"
# assignment_id -> job_id of its running scan-now or grouped scan (overlap guard).
_running_assignment_scans: dict[int, str] = {}
_ASSIGNMENT_SCAN_RUNNING = "A compliance scan is already running for this assignment"
# Assignments a grouped scan runs at once; their device operations share
# the global device semaphore on top of this.
_BULK_ASSIGNMENT_CONCURRENCY = 4

# ── Models ────────────────────────────────────────────────────────────────────


class ComplianceProfileCreate(BaseModel):
    name: str
    description: str = ""
    rules: list[dict] = []
    severity: str = "medium"


class ComplianceProfileUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    rules: list[dict] | None = None
    severity: str | None = None


class ComplianceAssignmentCreate(BaseModel):
    profile_id: int
    group_id: int
    credential_id: int
    interval_seconds: int = 86400


class ComplianceBulkAssignmentCreate(BaseModel):
    profile_ids: list[int] = Field(min_length=1, max_length=50)
    group_ids: list[int] = Field(min_length=1, max_length=200)
    credential_id: int
    interval_seconds: int = 86400


class ComplianceAssignmentUpdate(BaseModel):
    enabled: bool | None = None
    credential_id: int | None = None
    interval_seconds: int | None = None


class ComplianceScanRequest(BaseModel):
    host_id: int
    profile_id: int
    credential_id: int


class ComplianceBulkScanRequest(BaseModel):
    profile_id: int
    credential_id: int
    host_ids: list[int] = []  # empty = scan all hosts


class ComplianceAssignmentScanBulkRequest(BaseModel):
    # Empty = every enabled assignment (a scoped caller: every one it may change).
    assignment_ids: list[int] = Field(default=[], max_length=1000)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _config_has_directive(config_text: str, pattern: str) -> bool:
    """Whether a line of the config holds a directive (``_directive_sections``)."""
    return any(True for _ in _directive_sections(config_text, pattern))


def _directive_sections(config_text: str, pattern: str) -> Iterator[str]:
    """Line-anchored presence test for a config directive: for each line
    that holds it, the header of the section the line is in ("" when it is
    in none).

    A naive substring check is wrong because a disabled feature still contains
    the bare directive text: ``"service password-encryption" in
    "no service password-encryption"`` is True, which would report a device
    that has the feature *turned off* as compliant. Here a line whose stripped
    form begins with ``no `` counts as an explicit negation and does NOT satisfy
    an affirmative pattern. If the pattern itself is a ``no ...`` directive, a
    matching ``no ...`` line does satisfy it (the operator wants it present).
    """
    pat = pattern.strip().lower()
    if not pat:
        return
    pat_is_negation = pat.startswith("no ")
    header = ""
    for raw in config_text.splitlines():
        line = raw.strip().lower()
        if not line:
            continue
        nested = raw[0] in " \t"
        if not nested and not line.startswith("!"):
            header = raw.strip()
        if pat not in line:
            continue
        if line.startswith("no ") and not pat_is_negation:
            # Feature explicitly disabled — the "no ..." line contains the bare
            # directive but must not count as present.
            continue
        yield header if nested else ""


# How many failing sections a finding names, and how much of each header.
_NAMED_SECTIONS = 5
_SECTION_NAME_CHARS = 80


def _in_sections(headers: Iterable[str]) -> str:
    """Where a rule fails, for its finding: `` in line vty 0 4, line vty 5
    15``, the first few of many, secrets masked; "" without a header."""
    names: list[str] = []
    more = ""
    for header in headers:
        if not header or header in names:
            continue
        if len(names) == _NAMED_SECTIONS:
            more = " and more"
            break
        names.append(header)
    return f" in {', '.join(line[:_SECTION_NAME_CHARS] for line in mask_lines(names))}{more}" if names else ""


# The first character of a line that starts no section: indented, blank or a comment.
_NO_HEADER = " \t\r\n!"


def _section_start(text: str, pos: int) -> int:
    """Where the section of the line at ``pos`` starts in a config."""
    start = text.rfind("\n", 0, pos) + 1
    while start and text[start : start + 1] in _NO_HEADER:
        start = text.rfind("\n", 0, start - 1) + 1
    return start


def _matched_sections(compiled: UserRegex, text: str) -> Iterator[str]:
    """The header of each section of a config that a regex matches in, in
    order. A match that runs through several sections counts for the one
    whose nested lines it ends in, else for the one it starts in."""
    pos = 0
    # Each search starts at the start of a line, so ^ means what it did.
    while pos < len(text) and (match := compiled.search(text[pos:])) is not None:
        last = pos + max(match.start(), match.end() - 1)
        start = _section_start(text, last)
        if start == text.rfind("\n", 0, last) + 1:
            start = _section_start(text, pos + match.start())
        end = text.find("\n", start)
        yield (text[start:] if end < 0 else text[start:end]).strip()
        pos = len(text) if end < 0 else end + 1
        while pos < len(text) and text[pos] in _NO_HEADER:
            pos = text.find("\n", pos) + 1 or len(text)


@functools.lru_cache(maxsize=512)
def _compile_rule_regex(pattern: str) -> UserRegex:
    """Compile (and cache) a compliance regex. A bulk scan evaluates the same
    rule against every host, so caching avoids recompiling the pattern per host.
    Rules are user-written, so this is RE2 (linear-time matching, no
    lookarounds or backreferences). Raises ValueError for invalid patterns
    (not cached); callers handle it."""
    return compile_user_regex(pattern, multiline=True)


# The rule types whose pattern is a regular expression.
_REGEX_TYPES = ("regex_match", "regex_not_match")
# The type whose pattern each section its ``section`` names must match.
_SECTION_TYPE = "section_match"
# Its regular expressions besides the pattern: the sections it is about, what
# else their text must match, and what in their text exempts one; then a line
# outside any section that does for all of them what the pattern asks, and
# what in the text of a section overrides that line.
_SECTION_FIELDS = ("section", "section_if", "section_unless", "default_if", "default_unless")


def validate_regex_rules(rules: object) -> str | None:
    """The first rule whose regex (the pattern of a regex type, a section
    field, an ``applies_if``) does not compile, or that lacks its
    ``section`` or ``check``, as an error message for the API; None when every one is valid."""
    if not isinstance(rules, list):
        return None
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        fields = ["applies_if"]
        if rule.get("type") in _REGEX_TYPES:
            fields = ["pattern", *fields]
        elif rule.get("type") == _SECTION_TYPE:
            fields = [*_SECTION_FIELDS, "pattern", *fields]
            if not rule.get("section"):
                return f"Rule {rule.get('name') or '(unnamed)'}: a {_SECTION_TYPE} rule needs a section"
        elif rule.get("type") == _CHECK_TYPE and str(rule.get("check") or "") not in CHECKS:
            return f"Rule {rule.get('name') or '(unnamed)'}: check must be one of {', '.join(CHECKS)}"
        for field in fields:
            pattern = rule.get(field) or ""
            if not isinstance(pattern, str):
                return f"Rule {rule.get('name') or '(unnamed)'}: {field} must be text"
            try:
                _compile_rule_regex(pattern)
            except ValueError as exc:
                return (
                    f"Rule {rule.get('name') or pattern[:60]}: invalid regex ({exc}). "
                    "Lookarounds and backreferences are not supported."
                )
    return None


# The most of a config a rule regex searches. RE2 is linear-time; the cap
# still bounds the work per rule. 2MB comfortably covers large chassis configs.
_MAX_SEARCH = 2_000_000


def rule_applies(rule: dict, config_text: str) -> bool:
    """Whether ``rule`` concerns a device with this configuration: False only
    when its condition (``rule_condition``) is readable and the whole config
    does not match it, so any doubt keeps a failure a failure."""
    applies_if, _ = rule_condition(rule)
    if not applies_if or not config_text.strip() or len(config_text) > _MAX_SEARCH:
        return True
    try:
        return _compile_rule_regex(applies_if).search(config_text) is not None
    except ValueError:
        return True


def not_applicable_detail(rule: dict) -> str:
    """Why a rule with a condition does not apply to a device."""
    applies_if, applies_when = rule_condition(rule)
    return f"Not applicable: only checked when {applies_when or f'the configuration matches {applies_if}'}"


def _evaluate_rule(rule: dict, config_text: str) -> dict:
    """Evaluate a compliance rule against a running config. A rule that fails
    but does not apply to the device (``rule_applies``) is no failure: its
    result has ``passed`` and ``not_applicable`` true and the reason as detail."""
    result = _evaluate_rule_pattern(rule, config_text)
    if not result["passed"] and not rule_applies(rule, config_text):
        result.update(passed=True, not_applicable=True, detail=not_applicable_detail(rule))
    return result


def _evaluate_check(rule: dict, config_text: str) -> dict:
    """The outcome of a ``config_check`` rule, as fields of its result: do
    all the items (neighbors, interfaces...) that its check finds pass? No
    pass without one, with a check that does not exist, or when the config
    is too long to read; not applicable when the check leaves all out."""
    check = CHECKS.get(str(rule.get("check") or ""))
    if check is None:
        return {"detail": f"Unknown check: {rule.get('check')}"}
    if len(config_text) > _MAX_SEARCH:
        return {"detail": f"The config is too long to check (over {_MAX_SEARCH // 1000}KB)"}
    items = check.evaluate(config_blocks(config_text))
    checked = [(name, passed) for name, passed in items if passed is not None]
    failing = [name for name, passed in checked if not passed]
    if failing:
        return {"detail": f"Fails{_in_sections(failing)} ({len(failing)} of {len(checked)} checked)"}
    if not items:
        return {"detail": f"Found no {check.item} to check"}
    if not checked:
        detail = f"Not applicable: every {check.item} is exempt ({len(items)})"
        return {"passed": True, "not_applicable": True, "detail": detail}
    return {"passed": True, "detail": f"Every {check.item} checked passes ({len(checked)})"}


def _evaluate_sections(rule: dict, pattern: str, config_text: str) -> dict:
    """The outcome of a ``section_match`` rule, as fields of its result: does
    every section the rule is about match ``pattern``? Those are the sections
    whose header matches ``section`` and whose text matches ``section_if``,
    but for those whose text matches ``section_unless``. Where a top-level
    line matches ``default_if`` (a global command), a section passes too
    unless its text matches ``default_unless``, and no section need exist.
    Otherwise no pass without a section; none when the config is too long to
    read whole; not applicable when all of them are exempt. ``ValueError``
    when a regex does not compile."""
    section, only_if, unless, default_if, default_unless = (str(rule.get(field) or "") for field in _SECTION_FIELDS)
    header, wanted = _compile_rule_regex(section), _compile_rule_regex(pattern)
    needed, exempt = _compile_rule_regex(only_if), _compile_rule_regex(unless)
    default, override = _compile_rule_regex(default_if), _compile_rule_regex(default_unless)
    sections = [(block.header, block.text()) for block in config_blocks(config_text[:_MAX_SEARCH])]
    by_default = bool(default_if) and any(default.search(name) is not None for name, _ in sections)
    found = [
        (name, text)
        for name, text in sections
        if section and header.search(name) is not None and needed.search(text) is not None
    ]
    checked = [(name, text) for name, text in found if not unless or exempt.search(text) is None]
    failing = [
        name
        for name, text in checked
        if wanted.search(text) is None and not (by_default and (not default_unless or override.search(text) is None))
    ]
    if failing:
        return {"passed": False, "detail": f"Fails{_in_sections(failing)}"}
    if len(config_text) > _MAX_SEARCH:
        return {
            "passed": False,
            "detail": f"Only the first {_MAX_SEARCH // 1000}KB of the config was searched: {pattern}",
        }
    if by_default:
        return {"passed": True, "detail": "Set by default, and no section overrides it"}
    if not found:
        more = "..." if len(only_if) > _SECTION_NAME_CHARS else ""
        also = f" and holds: {only_if[:_SECTION_NAME_CHARS]}{more}" if only_if else ""
        return {"passed": False, "detail": f"No section of the config matches: {section}{also}"}
    if not checked:
        detail = f"Not applicable: every section the rule is about ({len(found)}) is exempt"
        return {"passed": True, "not_applicable": True, "detail": detail}
    return {"passed": True, "detail": f"Regex matched in every section ({len(checked)})"}


def _evaluate_rule_pattern(rule: dict, config_text: str) -> dict:
    """Evaluate the pattern of a single compliance rule against running config.

    Rule types:
      - must_contain: config must contain the pattern (substring or regex)
      - must_not_contain: config must NOT contain the pattern
      - regex_match: config must match the regex pattern
      - regex_not_match: config must NOT match the regex pattern; one match
        anywhere fails
      - section_match: every section the rule's ``section``,
        ``section_if`` and ``section_unless`` regexes select must match
        the regex pattern, unless a global command (``default_if``) sets it
      - config_check: the check it names must pass for every item it finds
        (netcontrol.compliance_checks)
      - meraki: not a config rule - evaluated by a Meraki compliance scan
        (see netcontrol.routes.meraki_compliance); filtered out before this
        function is reached by host scans.
    """
    rule_type = rule.get("type", "must_contain")
    pattern = rule.get("pattern", "")
    name = rule.get("name", pattern[:60])
    remediation = rule.get("remediation")  # list of IOS commands or None
    result = {
        "name": name,
        "type": rule_type,
        "pattern": pattern,
        "passed": False,
        "detail": "",
        "remediation": remediation,
    }

    if rule_type == _CHECK_TYPE:
        result["check"] = str(rule.get("check") or "")
        result.update(_evaluate_check(rule, config_text))
        return result

    if not pattern:
        result["passed"] = True
        result["detail"] = "Empty pattern - auto-pass"
        return result

    if rule_type == "must_contain":
        found = _config_has_directive(config_text, pattern)
        result["passed"] = found
        result["detail"] = "Pattern found" if found else f"Missing: {pattern}"
    elif rule_type == "must_not_contain":
        sections = list(_directive_sections(config_text, pattern))
        result["passed"] = not sections
        result["detail"] = (
            f"Prohibited pattern found{_in_sections(sections)}: {pattern}" if sections else "Pattern absent (good)"
        )
    elif rule_type in _REGEX_TYPES:
        try:
            compiled = _compile_rule_regex(pattern)
            search_text = config_text[:_MAX_SEARCH]
            truncated = len(config_text) > _MAX_SEARCH
            match = compiled.search(search_text)
            result["passed"] = match is not None
            if rule_type == "regex_not_match":
                # A match past the search limit is not ruled out: no pass.
                result["passed"] = match is None and not truncated
                if match:
                    result["detail"] = (
                        f"Prohibited regex matched{_in_sections(_matched_sections(compiled, search_text))}"
                    )
                elif truncated:
                    result["detail"] = f"Only the first {_MAX_SEARCH // 1000}KB of the config was searched: {pattern}"
                else:
                    result["detail"] = "Regex absent (good)"
            elif match:
                result["detail"] = "Regex matched"
            elif truncated:
                # Distinguish a genuine miss from a truncation artifact so a
                # large config isn't silently reported non-compliant.
                result["detail"] = (
                    f"Regex not matched in first {_MAX_SEARCH // 1000}KB (config truncated for search): {pattern}"
                )
            else:
                result["detail"] = f"Regex not matched: {pattern}"
        except ValueError as e:
            result["passed"] = False
            result["detail"] = f"Invalid regex: {e} (lookarounds and backreferences are not supported)"
    elif rule_type == _SECTION_TYPE:
        result.update({field: str(rule[field]) for field in _SECTION_FIELDS if rule.get(field)})
        try:
            result.update(_evaluate_sections(rule, pattern, config_text))
        except ValueError as e:
            result["detail"] = f"Invalid regex: {e} (lookarounds and backreferences are not supported)"
    else:
        result["passed"] = False
        result["detail"] = f"Unknown rule type: {rule_type}"

    return result


# Maximum seconds to wait for a config capture before giving up. A capture
# reads the plain config and the one with defaults (Config Backups search
# reads that), so a chassis can take a few minutes.
_SCAN_TIMEOUT_SECONDS = 300

# Name of the one finding an ``error`` result carries: why no config was read.
_CAPTURE_FINDING = "config_capture"
_NO_ERROR_REASON = "No reason was recorded; see the server log"


def _exception_text(exc: BaseException) -> str:
    """An exception as a reason to show: its message, or its class when it has none."""
    return (str(exc).strip() or type(exc).__name__)[:500]


def _capture_error_result(detail: str) -> dict:
    """The result of a scan that could not read the host's configuration."""
    return {
        "status": "error",
        "total_rules": 0,
        "passed_rules": 0,
        "failed_rules": 0,
        "findings": json.dumps([{"name": _CAPTURE_FINDING, "passed": False, "detail": detail}]),
        "config_snippet": "",
    }


def scan_error_reason(result: dict) -> str | None:
    """Why a scan result has status ``error`` (the detail of its capture
    finding); None for any other status."""
    if result.get("status") != "error":
        return None
    findings = result.get("findings")
    if isinstance(findings, str):
        try:
            findings = json.loads(findings)
        except ValueError:
            findings = None
    if isinstance(findings, list):
        for finding in findings:
            if isinstance(finding, dict) and not finding.get("passed") and finding.get("detail"):
                return str(finding["detail"])
    return _NO_ERROR_REASON


def _with_error(result: dict) -> dict:
    """A scan result with ``error``: the reason of an ``error`` status, else None."""
    result["error"] = scan_error_reason(result)
    return result


def _profile_rule_list(profile: dict) -> list[dict]:
    """A profile's rules as a list (``rules``, or ``profile_rules`` on an
    assignment join row; stored as JSON text); [] when unreadable."""
    return parse_rules(profile.get("rules") or profile.get("profile_rules"))


def _has_only_meraki_rules(profile: dict) -> bool:
    """True when every rule of ``profile`` is a Meraki check (and it has one):
    a host scan would evaluate nothing."""
    rules = _profile_rule_list(profile)
    return bool(rules) and all(is_meraki_rule(r) for r in rules)


async def _evaluate_host_compliance(
    host: dict,
    profile: dict,
    credentials: dict,
    *,
    max_age_seconds: int = ON_DEMAND_MAX_AGE_SECONDS,
    deferred: bool = False,
) -> dict:
    """Evaluate a host against a compliance profile's rules.

    The config is a Config Backups record the device confirmed within
    ``max_age_seconds`` when there is one, else read from the device
    (``0``: always read - the scheduled scan, the re-scan after a fix).
    ``deferred``: a run for the assignment's stored assigner, not their own
    request (``device_config.get_device_config``); a host refused under it
    gets an error result with the reason.

    Returns {status, total_rules, passed_rules, failed_rules, findings, config_snippet}.
    """
    import asyncio as _aio

    try:
        stored = await _aio.wait_for(
            get_device_config(
                host, credentials, capture_method="compliance", max_age_seconds=max_age_seconds, deferred=deferred
            ),
            timeout=_SCAN_TIMEOUT_SECONDS,
        )
        config_text = stored.config_text
    except TimeoutError:
        return _capture_error_result(
            f"Timed out after {_SCAN_TIMEOUT_SECONDS}s connecting to {host.get('ip_address', '?')}"
        )
    except Exception as exc:
        return _capture_error_result(_exception_text(exc))

    # Rules of type "meraki" are evaluated by a Meraki compliance scan of an
    # organization (netcontrol.routes.meraki_compliance), never against a
    # host's running config; a mixed profile simply skips them here.
    rules = [r for r in _profile_rule_list(profile) if not is_meraki_rule(r)]

    findings = []
    passed = 0
    failed = 0
    for rule in rules:
        result = _evaluate_rule(rule, config_text)
        findings.append(result)
        if result.get("not_applicable"):
            continue
        if result["passed"]:
            passed += 1
        else:
            failed += 1

    # Rules that do not apply to the host are listed, not scored.
    total = passed + failed
    status = "compliant" if failed == 0 else "non-compliant"
    # The head of the config, stored with its secrets masked: the result is
    # read by every compliance user, who may hold no configuration right.
    snippet = mask_config_text(config_text[:2000])

    return {
        "status": status,
        "total_rules": total,
        "passed_rules": passed,
        "failed_rules": failed,
        "findings": json.dumps(findings),
        "config_snippet": snippet,
    }


# ── Background loops ─────────────────────────────────────────────────────────


async def _run_compliance_check_once(*, force: bool = False) -> dict:
    """Run compliance scans for all due assignments.

    Args:
        force: If True, bypass the 'enabled' check (used for manual admin triggers).
    """
    import asyncio

    if not force and not state.COMPLIANCE_CHECK_CONFIG.get("enabled"):
        return {
            "enabled": False,
            "assignments_run": 0,
            "hosts_scanned": 0,
            "violations": 0,
            "errors": 0,
            "meraki_assignments_run": 0,
            "meraki_targets_scanned": 0,
            "meraki_violations": 0,
            "meraki_errors": 0,
        }

    due_assignments = await db.get_compliance_assignments_due()
    assignments_run = 0
    hosts_scanned = 0
    violations = 0
    errors = 0

    sem = state.device_op_semaphore()

    for assignment in due_assignments:
        try:
            hosts = await db.get_hosts_for_group(assignment["group_id"])
            try:
                # Re-validate the stored credential against whoever assigned it
                # so the scan can't keep running with a credential the assigner
                # no longer owns (or after the assigner account is removed).
                cred = await require_credential_access(
                    assignment["credential_id"],
                    submitter_username=assignment.get("assigned_by") or None,
                    allow_service=True,
                )
            except HTTPException as exc:
                LOGGER.warning(
                    "compliance: credential %s rejected for assignment %s (assigned_by=%r): %s",
                    assignment["credential_id"],
                    assignment["id"],
                    assignment.get("assigned_by"),
                    exc.detail,
                )
                errors += 1
                continue

            profile = await db.get_compliance_profile(assignment["profile_id"])
            if not profile:
                errors += 1
                continue

            async def _scan_host(h, prof, cred_data, asgn_id, prof_id):
                async with sem:
                    try:
                        result = await _evaluate_host_compliance(h, prof, cred_data, max_age_seconds=0, deferred=True)
                        await db.create_compliance_scan_result(
                            assignment_id=asgn_id,
                            profile_id=prof_id,
                            host_id=h["id"],
                            **result,
                        )
                        return result["status"]
                    except Exception as exc:
                        LOGGER.warning("compliance: scan failed host_id=%s: %s", h["id"], exc)
                        return "error"

            tasks = [_scan_host(h, profile, cred, assignment["id"], assignment["profile_id"]) for h in hosts]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for r in results:
                if isinstance(r, str):
                    hosts_scanned += 1
                    if r == "non-compliant":
                        violations += 1
                    elif r == "error":
                        errors += 1
                else:
                    errors += 1

            await db.update_compliance_assignment_last_scan(assignment["id"])
            assignments_run += 1

        except Exception as exc:
            errors += 1
            LOGGER.warning("compliance: assignment %s failed: %s", assignment["id"], exc)

    # Meraki organizations: assignments of profiles with "meraki" rules.
    meraki = await _run_due_meraki_assignments()

    # Retention cleanup
    retention_days = int(
        state.COMPLIANCE_CHECK_CONFIG.get("retention_days", state.COMPLIANCE_CHECK_DEFAULTS["retention_days"])
    )
    try:
        await db.delete_old_compliance_scan_results(retention_days)
        await db.delete_old_meraki_compliance_results(retention_days)
    except Exception as exc:
        LOGGER.warning("compliance: retention cleanup failed: %s", exc)

    if assignments_run > 0 or meraki["assignments_run"] > 0:
        LOGGER.info(
            "compliance: ran %d assignments, scanned %d hosts, %d violations, %d errors; "
            "meraki: %d assignments, %d targets, %d violations, %d errors",
            assignments_run,
            hosts_scanned,
            violations,
            errors,
            meraki["assignments_run"],
            meraki["targets_scanned"],
            meraki["violations"],
            meraki["errors"],
        )
        increment_metric("compliance.check.scheduled.success")

    return {
        "enabled": True,
        "assignments_run": assignments_run,
        "hosts_scanned": hosts_scanned,
        "violations": violations,
        "errors": errors,
        "meraki_assignments_run": meraki["assignments_run"],
        "meraki_targets_scanned": meraki["targets_scanned"],
        "meraki_violations": meraki["violations"],
        "meraki_errors": meraki["errors"],
    }


async def _compliance_check_loop() -> None:
    """Infinite loop that checks for due compliance scans."""
    import asyncio

    while True:
        try:
            await asyncio.sleep(
                int(
                    state.COMPLIANCE_CHECK_CONFIG.get(
                        "interval_seconds", state.COMPLIANCE_CHECK_DEFAULTS["interval_seconds"]
                    )
                )
            )
            await _run_compliance_check_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("compliance check loop failure: %s", redact_value(str(exc)))
            increment_metric("compliance.check.scheduled.failed")
            await asyncio.sleep(state.COMPLIANCE_CHECK_DEFAULTS["interval_seconds"])


# ── Compliance Profile CRUD ──────────────────────────────────────────────────


@router.get("/api/compliance/profiles")
@scope_exempt("shared compliance profile catalogue: no host or inventory group data")
async def list_compliance_profiles():
    return await db.get_compliance_profiles()


@router.post("/api/compliance/profiles", status_code=201)
@scoped("catalog")
async def create_compliance_profile(body: ComplianceProfileCreate, request: Request):
    await require_model_write(request)
    if body.severity not in ("low", "medium", "high", "critical"):
        raise HTTPException(status_code=400, detail="Severity must be low, medium, high, or critical")
    rule_error = (
        validate_meraki_rules(body.rules) or validate_regex_rules(body.rules) or validate_remediation_fields(body.rules)
    )
    if rule_error:
        raise HTTPException(status_code=400, detail=rule_error)
    session = _get_session(request)
    profile_id = await db.create_compliance_profile(
        name=body.name,
        description=body.description,
        rules=json.dumps(body.rules),
        severity=body.severity,
        created_by=session["user"] if session else "",
    )
    await _audit(
        "compliance",
        "profile.created",
        user=session["user"] if session else "",
        detail=f"profile_id={profile_id} name={body.name} rules={len(body.rules)}",
        correlation_id=_corr_id(request),
    )
    return {"id": profile_id}


@router.get("/api/compliance/profiles/{profile_id}")
@scope_exempt("shared compliance profile catalogue: no host or inventory group data")
async def get_compliance_profile(profile_id: int):
    """A profile; a stored copy of a built-in rule that lacks fix guidance
    (description, impact, risk) gets it from the built-in catalogue."""
    profile = await db.get_compliance_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    if parse_rules(profile.get("rules")):
        profile["rules"] = json.dumps(rules_with_guidance(profile["rules"], profile.get("name") or "", computed=False))
    return profile


@router.put("/api/compliance/profiles/{profile_id}")
@scoped("catalog")
async def update_compliance_profile(profile_id: int, body: ComplianceProfileUpdate, request: Request):
    profile = await db.get_compliance_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    await require_model_write(request)
    updates = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.description is not None:
        updates["description"] = body.description
    if body.rules is not None:
        rule_error = (
            validate_meraki_rules(body.rules)
            or validate_regex_rules(body.rules)
            or validate_remediation_fields(body.rules)
        )
        if rule_error:
            raise HTTPException(status_code=400, detail=rule_error)
        updates["rules"] = json.dumps(body.rules)
    if body.severity is not None:
        if body.severity not in ("low", "medium", "high", "critical"):
            raise HTTPException(status_code=400, detail="Severity must be low, medium, high, or critical")
        updates["severity"] = body.severity
    await db.update_compliance_profile(profile_id, **updates)
    session = _get_session(request)
    await _audit(
        "compliance",
        "profile.updated",
        user=session["user"] if session else "",
        detail=f"profile_id={profile_id} fields={list(updates.keys())}",
        correlation_id=_corr_id(request),
    )
    return await db.get_compliance_profile(profile_id)


@router.delete("/api/compliance/profiles/{profile_id}")
@scoped("catalog")
async def delete_compliance_profile(profile_id: int, request: Request):
    profile = await db.get_compliance_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    await require_model_write(request)
    await db.delete_compliance_profile(profile_id)
    session = _get_session(request)
    await _audit(
        "compliance",
        "profile.deleted",
        user=session["user"] if session else "",
        detail=f"profile_id={profile_id} name={profile['name']}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Compliance Assignments ──────────────────────────────────────────────────

_ASSIGNMENT_NOT_FOUND = "Assignment not found"


async def _require_assignment(request: Request, assignment_id: int, *, write: bool = False) -> dict:
    """The assignment; 404 when unknown or (scoped caller) its inventory
    group is not readable, 403 on ``write`` when it is not writable."""
    assignment = await db.get_compliance_assignment(assignment_id)
    if not assignment:
        raise HTTPException(status_code=404, detail=_ASSIGNMENT_NOT_FOUND)
    if (await request_scope(request)).restricted:
        await require_group(request, assignment["group_id"], write=write, not_found=_ASSIGNMENT_NOT_FOUND)
    return assignment


@router.get("/api/compliance/assignments")
@scoped("list")
async def list_compliance_assignments(
    request: Request,
    profile_id: int | None = Query(default=None),
    group_id: int | None = Query(default=None),
):
    rows = await db.get_compliance_assignments(profile_id=profile_id, group_id=group_id)
    return (await request_scope(request)).filter_hosts(rows, key="group_id")


@router.post("/api/compliance/assignments", status_code=201)
@scoped("create")
async def create_compliance_assignment(body: ComplianceAssignmentCreate, request: Request):
    profile = await db.get_compliance_profile(body.profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    await require_group(request, body.group_id, write=True, not_found="Inventory group not found")
    await require_credential_access(
        body.credential_id,
        session=credential_session(request),
        allow_service=True,
    )
    # Prevent duplicate (profile_id, group_id) - DB has UNIQUE constraint but give a clean error
    existing = await db.get_compliance_assignments(profile_id=body.profile_id, group_id=body.group_id)
    if existing:
        raise HTTPException(status_code=409, detail="This profile is already assigned to that group")
    interval = max(
        state.COMPLIANCE_ASSIGNMENT_MIN_INTERVAL, min(state.COMPLIANCE_ASSIGNMENT_MAX_INTERVAL, body.interval_seconds)
    )
    session = _get_session(request)
    assignment_id = await db.create_compliance_assignment(
        profile_id=body.profile_id,
        group_id=body.group_id,
        credential_id=body.credential_id,
        interval_seconds=interval,
        # The scheduled scan checks the credential against this name.
        assigned_by=session["user"] if session else API_TOKEN_USER,
    )
    await _audit(
        "compliance",
        "assignment.created",
        user=session["user"] if session else "",
        detail=f"assignment_id={assignment_id} profile={body.profile_id} group={body.group_id}",
        correlation_id=_corr_id(request),
    )
    return {"id": assignment_id}


@router.post("/api/compliance/assignments/bulk", status_code=201)
@scoped("create")
async def bulk_create_compliance_assignments(body: ComplianceBulkAssignmentCreate, request: Request):
    """Assign every listed profile to every listed inventory group.

    Everything is validated before anything is created; a pair that is
    already assigned is skipped, not refused.
    """
    profile_ids = list(dict.fromkeys(body.profile_ids))
    group_ids = list(dict.fromkeys(body.group_ids))
    for profile_id in profile_ids:
        if not await db.get_compliance_profile(profile_id):
            raise HTTPException(status_code=404, detail="Compliance profile not found")
    for group_id in group_ids:
        await require_group(request, group_id, write=True, not_found="Inventory group not found")
    session = _get_session(request)
    await require_credential_access(body.credential_id, session=credential_session(request), allow_service=True)
    interval = max(
        state.COMPLIANCE_ASSIGNMENT_MIN_INTERVAL, min(state.COMPLIANCE_ASSIGNMENT_MAX_INTERVAL, body.interval_seconds)
    )
    user = session["user"] if session else ""
    created: list[dict] = []
    skipped: list[dict] = []
    for profile_id in profile_ids:
        assigned = {row["group_id"] for row in await db.get_compliance_assignments(profile_id=profile_id)}
        for group_id in group_ids:
            if group_id in assigned:
                skipped.append({"profile_id": profile_id, "group_id": group_id})
                continue
            assignment_id = await db.create_compliance_assignment(
                profile_id=profile_id,
                group_id=group_id,
                credential_id=body.credential_id,
                interval_seconds=interval,
                assigned_by=user or API_TOKEN_USER,
            )
            created.append({"id": assignment_id, "profile_id": profile_id, "group_id": group_id})
    await _audit(
        "compliance",
        "assignment.bulk_created",
        user=user,
        detail=(
            f"created={len(created)} skipped={len(skipped)} "
            f"profiles={','.join(map(str, profile_ids))} groups={','.join(map(str, group_ids))}"
        ),
        correlation_id=_corr_id(request),
    )
    return {"created": created, "skipped": skipped, "created_count": len(created), "skipped_count": len(skipped)}


@router.put("/api/compliance/assignments/{assignment_id}")
@scoped("assignment")
async def update_compliance_assignment(assignment_id: int, body: ComplianceAssignmentUpdate, request: Request):
    await _require_assignment(request, assignment_id, write=True)
    updates = {}
    if body.enabled is not None:
        updates["enabled"] = 1 if body.enabled else 0
    if body.credential_id is not None:
        await require_credential_access(
            body.credential_id,
            session=credential_session(request),
            allow_service=True,
        )
        updates["credential_id"] = body.credential_id
    if body.interval_seconds is not None:
        updates["interval_seconds"] = max(
            state.COMPLIANCE_ASSIGNMENT_MIN_INTERVAL,
            min(state.COMPLIANCE_ASSIGNMENT_MAX_INTERVAL, body.interval_seconds),
        )
    await db.update_compliance_assignment(assignment_id, **updates)
    session = _get_session(request)
    await _audit(
        "compliance",
        "assignment.updated",
        user=session["user"] if session else "",
        detail=f"assignment_id={assignment_id} fields={list(updates.keys())}",
        correlation_id=_corr_id(request),
    )
    return await db.get_compliance_assignment(assignment_id)


@router.delete("/api/compliance/assignments/{assignment_id}")
@scoped("assignment")
async def delete_compliance_assignment(assignment_id: int, request: Request):
    await _require_assignment(request, assignment_id, write=True)
    await db.delete_compliance_assignment(assignment_id)
    session = _get_session(request)
    await _audit(
        "compliance",
        "assignment.deleted",
        user=session["user"] if session else "",
        detail=f"assignment_id={assignment_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Compliance Scan Results ──────────────────────────────────────────────────


@router.get("/api/compliance/results")
@scoped("list")
async def list_compliance_scan_results(
    request: Request,
    host_id: int | None = Query(default=None),
    profile_id: int | None = Query(default=None),
    assignment_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[dict]:
    rows = await db.get_compliance_scan_results(
        host_id=host_id,
        profile_id=profile_id,
        assignment_id=assignment_id,
        status=status,
        limit=limit,
        **await group_filter(request),
    )
    return [_with_error(_masked_snippet(row)) for row in rows]


def _masked_snippet(result: dict) -> dict:
    """A scan result with its ``config_snippet`` masked for every reader
    (rows stored before the snippet was masked at scan time included)."""
    if isinstance(result.get("config_snippet"), str):
        result["config_snippet"] = mask_config_text(result["config_snippet"])
    return result


_RESULT_NOT_FOUND = "Scan result not found"


async def _require_scan_result(request: Request, result_id: int, *, write: bool = False) -> dict:
    """The scan result; 404 when unknown or (scoped caller) its host is not
    readable, 403 on ``write`` when it is not writable."""
    result = await db.get_compliance_scan_result(result_id)
    if not result:
        raise HTTPException(status_code=404, detail=_RESULT_NOT_FOUND)
    await require_object_host(request, result.get("host_id"), not_found=_RESULT_NOT_FOUND, write=write)
    return result


@router.get("/api/compliance/results/{result_id}")
@scoped("host_record")
async def get_compliance_scan_result(result_id: int, request: Request):
    """One scan result, with ``host_commands`` (``_host_commands``)."""
    result = _with_error(_masked_snippet(await _require_scan_result(request, result_id)))
    result["host_commands"] = await _host_commands(result)
    return result


async def _host_commands(result: dict) -> dict[str, list[str] | None]:
    """For each rule of a scan result's profile whose fix is fitted to the
    host it goes to (``commands_for_every_vty``): the commands of the host's
    latest config backup; None when the host has no backup."""
    fixes: dict[str, list[str]] = {}
    for rule in _profile_rule_list(await db.get_compliance_profile(result["profile_id"]) or {}):
        commands = [str(command) for command in rule.get("remediation") or []]
        if every_vty_settings(commands):
            fixes.setdefault(str(rule.get("name") or ""), commands)
    if not fixes:
        return {}
    host_id = result["host_id"]
    backup = (await db.get_latest_config_texts_for_hosts([host_id])).get(host_id)
    return {
        name: commands_for_every_vty(commands, str(backup.get("config_text") or "")) if backup else None
        for name, commands in fixes.items()
    }


@router.delete("/api/compliance/results/{result_id}")
@scoped("host_record")
async def delete_compliance_scan_result(result_id: int, request: Request):
    await _require_scan_result(request, result_id, write=True)
    await db.delete_compliance_scan_result(result_id)
    session = _get_session(request)
    await _audit(
        "compliance",
        "result.deleted",
        user=session["user"] if session else "",
        detail=f"result_id={result_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Compliance Host Status & Summary ─────────────────────────────────────────


@router.get("/api/compliance/status")
@scoped("list")
async def get_compliance_host_status(request: Request, profile_id: int | None = Query(default=None)) -> list[dict]:
    """Get latest compliance status per host (``error``: why an ``error`` status)."""
    rows = await db.get_compliance_host_status(profile_id=profile_id, **await group_filter(request))
    for row in rows:
        _with_error(row)
        # Read only for the reason above (the query returns it for error rows).
        row.pop("findings", None)
    return rows


@router.get("/api/compliance/summary")
@scoped("list")
async def get_compliance_summary(request: Request):
    """Return compliance summary stats (a scoped caller: over its groups)."""
    return await db.get_compliance_summary(**await group_filter(request))


@router.get("/api/compliance/export")
@scoped("list")
async def export_compliance_api(
    request: Request,
    format: str = Query(default="xlsx", pattern="^(xlsx|csv)$"),
    profile_id: int | None = Query(default=None),
    group_id: int | None = Query(default=None),
    include_passed: bool = Query(default=False),
) -> Response:
    """The latest result per host and profile with its findings, as a
    workbook (Summary, By profile, By host, Remediation plan, one tab of
    findings per profile) or, for ``format=csv``, the findings as one CSV.
    ``profile_id`` and ``group_id`` (an inventory group) narrow it;
    ``include_passed`` lists passing rules as well as the ones to fix. A
    scoped caller gets the hosts of its readable groups only."""
    scope = await group_filter(request)
    if group_id is not None:
        allowed = scope.get("group_ids")
        scope = {"group_ids": frozenset({group_id}) if allowed is None else frozenset({group_id}) & allowed}
    results = await db.get_compliance_host_findings(profile_id, **scope)
    for row in results:
        _with_error(row)
    group_name = None
    if group_id is not None:
        group_name = next((r.get("group_name") for r in results if r.get("group_name")), None) or f"group-{group_id}"
    now = datetime.now(UTC)
    report = build_compliance_report(
        results,
        await db.get_compliance_profiles(),
        generated_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        include_passed=include_passed,
        group_label=group_name or "",
    )
    parts = ["compliance"]
    if profile_id is not None:
        profile_name = next((r.get("profile_name") for r in results if r.get("profile_name")), None)
        parts.append(str(profile_name or f"profile-{profile_id}"))
    if group_name:
        parts.append(group_name)
    payload = compliance_report_csv(report) if format == "csv" else compliance_report_workbook(report)
    return Response(
        content=payload,
        media_type=export_media_type(format),
        headers={"Content-Disposition": f'attachment; filename="{export_filename(parts, now, format)}"'},
    )


# ── On-demand Compliance Scan ────────────────────────────────────────────────


def _host_scan_row(
    host: dict, result: dict | None = None, result_id: int | None = None, *, error: str | None = None
) -> dict:
    """One host's entry in a multi-host scan result. ``result`` None: the scan
    failed with no result stored, for the reason ``error``."""
    return {
        "host_id": host["id"],
        "hostname": host.get("hostname", "?"),
        "status": result["status"] if result else "error",
        "passed_rules": result["passed_rules"] if result else 0,
        "failed_rules": result["failed_rules"] if result else 0,
        "total_rules": result["total_rules"] if result else 0,
        "result_id": result_id,
        "error": scan_error_reason(result) if result else error or _NO_ERROR_REASON,
    }


async def _scan_hosts(
    hosts: list[dict],
    profile: dict,
    cred: dict,
    *,
    assignment_id: int | None,
    log_action: str,
    on_row: Callable[[dict], None],
) -> list[dict]:
    """Scan ``hosts`` against ``profile`` (device operations bounded by the
    shared device semaphore), store a result per host and return their
    ``_host_scan_row`` rows; ``on_row`` sees each row as it lands. A host
    that fails becomes an ``error`` row. An assignment's last scan time is
    updated once all are done."""
    sem = state.device_op_semaphore()

    async def _scan_host(h: dict) -> dict:
        async with sem:
            try:
                result = await _evaluate_host_compliance(h, profile, cred)
                result_id = await db.create_compliance_scan_result(
                    assignment_id=assignment_id,
                    profile_id=profile["id"],
                    host_id=h["id"],
                    **result,
                )
                row = _host_scan_row(h, result, result_id)
            except Exception as exc:
                LOGGER.warning("compliance: %s failed host_id=%s: %s", log_action, h["id"], exc)
                row = _host_scan_row(h, error=_exception_text(exc))
        on_row(row)
        return row

    rows = list(await asyncio.gather(*[_scan_host(h) for h in hosts]))
    if assignment_id is not None:
        await db.update_compliance_assignment_last_scan(assignment_id)
    return rows


async def _run_host_scan_job(
    job_id: str,
    *,
    hosts: list[dict],
    profile: dict,
    cred: dict,
    assignment_id: int | None,
    audit_action: str,
    audit_scope: str,
    user: str,
    correlation_id: str,
) -> None:
    """Scan ``hosts`` against ``profile`` as background job ``job_id``.

    Shared by the bulk scan and an assignment's scan-now. Everything the
    request must validate (profile, credential ownership, hosts) is done
    before this runs. A host that fails is counted in ``errors``; the job
    only fails if the runner itself crashes.
    """
    counts = {"hosts_done": 0, "violations": 0, "errors": 0}

    def _on_row(row: dict) -> None:
        counts["hosts_done"] += 1
        if row["status"] == "non-compliant":
            counts["violations"] += 1
        elif row["status"] == "error":
            counts["errors"] += 1
        background_jobs.update_progress(job_id, **counts)

    try:
        host_results = await _scan_hosts(
            hosts, profile, cred, assignment_id=assignment_id, log_action=audit_action, on_row=_on_row
        )
        summary = {
            "hosts_scanned": len(host_results),
            "violations": counts["violations"],
            "errors": counts["errors"],
        }
        await _audit(
            "compliance",
            audit_action,
            user=user,
            detail=(
                f"{audit_scope} hosts_scanned={summary['hosts_scanned']} "
                f"violations={summary['violations']} errors={summary['errors']}"
            ),
            correlation_id=correlation_id,
        )
        result: dict = {**summary, "results": list(host_results)}
        if assignment_id is not None:
            result["assignment_id"] = assignment_id
        background_jobs.finish_job(job_id, "completed", result=result)
    except Exception as exc:  # noqa: BLE001 - job must always reach a terminal state
        LOGGER.exception("compliance: %s job %s crashed: %s", audit_action, job_id, type(exc).__name__)
        background_jobs.finish_job(job_id, "failed", error="Compliance scan failed; see the server log for details")
    finally:
        if assignment_id is not None:
            _running_assignment_scans.pop(assignment_id, None)


def _start_host_scan(
    request: Request,
    *,
    hosts: list[dict],
    profile: dict,
    cred: dict,
    assignment_id: int | None,
    audit_action: str,
    audit_scope: str,
) -> dict:
    """Register a host scan job and launch it; the caller has validated everything."""
    # Check-then-set with no await in between: atomic under asyncio.
    if assignment_id is not None and assignment_id in _running_assignment_scans:
        raise HTTPException(status_code=409, detail=_ASSIGNMENT_SCAN_RUNNING)
    job = background_jobs.create_job(
        _SCAN_JOB_KIND,
        {
            "hosts_total": len(hosts),
            "hosts_done": 0,
            "violations": 0,
            "errors": 0,
            "profile_id": profile["id"],
            "profile_name": profile.get("name", ""),
            "assignment_id": assignment_id,
        },
    )
    if assignment_id is not None:
        _running_assignment_scans[assignment_id] = job["job_id"]
    # Object scope: the scan's results are visible to callers who may read
    # every host it scans (``get_compliance_scan_job``).
    job["group_ids"] = host_job_group_ids(hosts)
    session = _get_session(request)
    supervise_task(
        asyncio.create_task(
            _run_host_scan_job(
                job["job_id"],
                hosts=hosts,
                profile=profile,
                cred=cred,
                assignment_id=assignment_id,
                audit_action=audit_action,
                audit_scope=audit_scope,
                user=session["user"] if session else "",
                correlation_id=_corr_id(request),
            )
        ),
        "compliance-scan",
    )
    return {"job_id": job["job_id"], "status": "running"}


@router.get("/api/compliance/scans/{job_id}")
@scoped("job")
async def get_compliance_scan_job(job_id: str, request: Request):
    """Poll a bulk or scan-now host compliance scan job (not found for a
    scoped caller who may not read every host it scans)."""
    return await require_readable_host_job(request, job_id, _SCAN_JOB_KIND, "Scan job not found (it may have expired)")


def host_job_group_ids(hosts: list[dict]) -> list:
    """The inventory groups of a host job's hosts (``job["group_ids"]``), the
    groups a caller must read to see the job (``require_readable_host_job``)."""
    return sorted({h.get("group_id") for h in hosts}, key=lambda g: (g is None, g or 0))


async def require_readable_host_job(request: Request, job_id: str, kind: str, not_found: str) -> dict:
    """The background job ``job_id`` of ``kind``; 404 ``not_found`` when it is
    gone or (scoped caller) it touches a group the caller may not read."""
    job = background_jobs.get_job(job_id, kind=kind)
    scope = await request_scope(request)
    if (
        job is not None
        and scope.restricted
        and not all(scope.can_read_group(g) for g in job.get("group_ids") or [None])
    ):
        job = None
    if job is None:
        raise HTTPException(status_code=404, detail=not_found)
    return job


async def _assignment_scan_inputs(
    request: Request, assignment: dict, *, host_rules_only: bool = False
) -> tuple[dict, dict, list[dict]]:
    """The profile, credential and hosts an assignment's scan runs with.

    Raises HTTPException when one is unusable: the profile is gone (or, with
    ``host_rules_only``, holds only Meraki rules), the caller may not use the
    stored credential, or the group has no hosts. Shared by scan-now and the
    grouped assignment scan.
    """
    profile = await db.get_compliance_profile(assignment["profile_id"])
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    if host_rules_only and _has_only_meraki_rules(profile):
        raise HTTPException(status_code=400, detail="The profile has only Meraki rules; scan it from the Meraki tab")

    cred = await require_credential_access(
        assignment["credential_id"],
        session=credential_session(request),
        allow_service=True,
    )

    hosts = await db.get_hosts_for_group(assignment["group_id"])
    if not hosts:
        raise HTTPException(status_code=400, detail="No hosts in the assigned group")
    return profile, cred, hosts


@router.post("/api/compliance/assignments/{assignment_id}/scan-now", status_code=202)
@scoped("assignment")
async def scan_assignment_now(assignment_id: int, request: Request):
    """Start a compliance scan of every host in an assignment's group.

    Returns ``{job_id, status}``; poll ``/api/compliance/scans/{job_id}``.
    """
    assignment = await _require_assignment(request, assignment_id, write=True)
    profile, cred, hosts = await _assignment_scan_inputs(request, assignment)
    return _start_host_scan(
        request,
        hosts=hosts,
        profile=profile,
        cred=cred,
        assignment_id=assignment_id,
        audit_action="assignment.scan_now",
        audit_scope=f"assignment_id={assignment_id}",
    )


# ── Grouped assignment scan ──────────────────────────────────────────────────


def _assignment_scan_label(assignment: dict, profile: dict | None = None) -> dict:
    """The identifying fields shared by a grouped scan's skip and result rows."""
    return {
        "assignment_id": assignment["id"],
        "profile_id": assignment["profile_id"],
        "profile_name": (profile or {}).get("name") or assignment.get("profile_name") or "",
        "group_id": assignment["group_id"],
        "group_name": assignment.get("group_name") or "",
    }


async def _run_assignment_scan_bulk_job(
    job_id: str,
    items: list[tuple[dict, dict, dict, list[dict]]],
    skipped: list[dict],
    *,
    audit_scope: str,
    user: str,
    correlation_id: str,
) -> None:
    """Scan each (assignment, profile, credential, hosts) of ``items`` as
    background job ``job_id``, up to ``_BULK_ASSIGNMENT_CONCURRENCY``
    assignments at a time. Each assignment's overlap guard is released as
    soon as it is done; any left are released when the job ends."""
    progress = {"assignments_done": 0, "hosts_done": 0, "non_compliant": 0, "errors": 0, "failed": 0}
    running: dict[int, str] = {}
    gate = asyncio.Semaphore(_BULK_ASSIGNMENT_CONCURRENCY)

    def _publish() -> None:
        background_jobs.update_progress(job_id, **progress, running_assignments=list(running.values()))

    async def _scan_one(assignment: dict, profile: dict, cred: dict, hosts: list[dict]) -> dict:
        row = _assignment_scan_label(assignment, profile)
        counts = {"hosts_scanned": 0, "non_compliant": 0, "errors": 0}

        def _on_row(host_row: dict) -> None:
            counts["hosts_scanned"] += 1
            progress["hosts_done"] += 1
            if host_row["status"] == "non-compliant":
                counts["non_compliant"] += 1
                progress["non_compliant"] += 1
            elif host_row["status"] == "error":
                counts["errors"] += 1
                progress["errors"] += 1
            _publish()

        async with gate:
            running[assignment["id"]] = f"{row['profile_name'] or '?'} → {row['group_name'] or '?'}"
            _publish()
            try:
                host_rows = await _scan_hosts(
                    hosts,
                    profile,
                    cred,
                    assignment_id=assignment["id"],
                    log_action="assignment.scan_bulk",
                    on_row=_on_row,
                )
                status = "non-compliant" if counts["non_compliant"] else "error" if counts["errors"] else "compliant"
                row.update(status=status, **counts, error=None, results=host_rows)
            except Exception as exc:  # noqa: BLE001 - one assignment must not end the others
                LOGGER.exception(
                    "compliance: grouped scan of assignment %s crashed: %s", assignment["id"], type(exc).__name__
                )
                progress["failed"] += 1
                row.update(
                    status="failed",
                    **counts,
                    error="The scan of this assignment failed; see the server log for details",
                    results=[],
                )
            finally:
                running.pop(assignment["id"], None)
                _running_assignment_scans.pop(assignment["id"], None)
                progress["assignments_done"] += 1
                _publish()
        return row

    try:
        rows = list(await asyncio.gather(*[_scan_one(*item) for item in items]))
        failed = progress["failed"]
        result = {
            "bulk": True,
            "assignments_total": len(items),
            "assignments_scanned": len(items) - failed,
            "assignments_failed": failed,
            "hosts_scanned": progress["hosts_done"],
            "non_compliant": progress["non_compliant"],
            "errors": progress["errors"],
            "results": rows,
            "skipped": skipped,
        }
        await _audit(
            "compliance",
            "assignment.scan_bulk",
            user=user,
            detail=(
                f"{audit_scope} assignments={len(items)} skipped={len(skipped)} failed={failed} "
                f"hosts_scanned={result['hosts_scanned']} violations={result['non_compliant']} "
                f"errors={result['errors']}"
            ),
            correlation_id=correlation_id,
        )
        if failed and failed == len(items):
            background_jobs.finish_job(
                job_id, "failed", result=result, error="Every assignment scan failed; see the server log for details"
            )
        elif failed:
            background_jobs.finish_job(
                job_id, "partial", result=result, error=f"{failed} assignment scan(s) failed; see the server log"
            )
        else:
            background_jobs.finish_job(job_id, "completed", result=result)
    except Exception as exc:  # noqa: BLE001 - job must always reach a terminal state
        LOGGER.exception("compliance: grouped assignment scan job %s crashed: %s", job_id, type(exc).__name__)
        background_jobs.finish_job(job_id, "failed", error="Compliance scan failed; see the server log for details")
    finally:
        for item in items:
            if _running_assignment_scans.get(item[0]["id"]) == job_id:
                _running_assignment_scans.pop(item[0]["id"], None)


@router.post("/api/compliance/assignments/scan-bulk", status_code=202)
@scoped("assignments")
async def scan_assignments_bulk(body: ComplianceAssignmentScanBulkRequest, request: Request):
    """Scan several host compliance assignments (empty list: every enabled
    one) as one background job; each scans its group's hosts with its own
    profile and stored credential, as its Scan Now does.

    Named assignments must each be writable by the caller (else 404/403 for
    the whole request); with an empty list a scoped caller gets the enabled
    assignments of the groups it may change. An assignment that cannot run
    now is reported in ``skipped`` with its reason (disabled, already being
    scanned, profile gone or Meraki-only, credential unusable, no hosts).
    Returns ``{job_id, status, assignments_total, skipped}``; poll
    ``/api/compliance/scans/{job_id}``.
    """
    if body.assignment_ids:
        candidates = [
            await _require_assignment(request, assignment_id, write=True)
            for assignment_id in dict.fromkeys(body.assignment_ids)
        ]
    else:
        scope = await request_scope(request)
        candidates = [
            a
            for a in await db.get_compliance_assignments()
            if a.get("enabled") and scope.can_write_group(a.get("group_id"))
        ]
    if not candidates:
        raise HTTPException(status_code=400, detail="No compliance assignments to scan")

    skipped: list[dict] = []
    ready: list[tuple[dict, dict, dict, list[dict]]] = []
    for assignment in candidates:
        label = _assignment_scan_label(assignment)
        if not assignment.get("enabled"):
            skipped.append({**label, "reason": "The assignment is disabled"})
            continue
        if assignment["id"] in _running_assignment_scans:
            skipped.append({**label, "reason": _ASSIGNMENT_SCAN_RUNNING})
            continue
        try:
            profile, cred, hosts = await _assignment_scan_inputs(request, assignment, host_rules_only=True)
        except HTTPException as exc:
            skipped.append({**label, "reason": str(exc.detail)})
            continue
        ready.append((assignment, profile, cred, hosts))

    # From here to the reservation there is no await: check-then-set is
    # atomic under asyncio (a scan-now may have started during the lookups).
    items: list[tuple[dict, dict, dict, list[dict]]] = []
    for item in ready:
        if item[0]["id"] in _running_assignment_scans:
            skipped.append({**_assignment_scan_label(item[0], item[1]), "reason": _ASSIGNMENT_SCAN_RUNNING})
        else:
            items.append(item)
    if not items:
        status_code = 409 if all(s["reason"] == _ASSIGNMENT_SCAN_RUNNING for s in skipped) else 400
        raise HTTPException(status_code=status_code, detail=skipped[0]["reason"])

    job = background_jobs.create_job(
        _SCAN_JOB_KIND,
        {
            "bulk": True,
            "assignments_total": len(items),
            "assignments_done": 0,
            "hosts_total": sum(len(hosts) for *_rest, hosts in items),
            "hosts_done": 0,
            "non_compliant": 0,
            "errors": 0,
            "failed": 0,
            "running_assignments": [],
        },
    )
    for item in items:
        _running_assignment_scans[item[0]["id"]] = job["job_id"]
    # Object scope: visible to callers who may read every host it scans.
    job["group_ids"] = host_job_group_ids([h for *_rest, hosts in items for h in hosts])
    session = _get_session(request)
    supervise_task(
        asyncio.create_task(
            _run_assignment_scan_bulk_job(
                job["job_id"],
                items,
                skipped,
                audit_scope=f"scope={'selected' if body.assignment_ids else 'all'}",
                user=session["user"] if session else "",
                correlation_id=_corr_id(request),
            )
        ),
        "compliance-assignment-bulk-scan",
    )
    return {"job_id": job["job_id"], "status": "running", "assignments_total": len(items), "skipped": skipped}


@router.post("/api/compliance/scan")
@scoped("host")
async def run_compliance_scan(body: ComplianceScanRequest, request: Request):
    """Run an on-demand compliance scan for a single host against a profile."""
    host = await require_host(request, body.host_id, write=True)
    profile = await db.get_compliance_profile(body.profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    cred = await require_credential_access(body.credential_id, session=credential_session(request))

    result = await _evaluate_host_compliance(host, profile, cred)
    result_id = await db.create_compliance_scan_result(
        assignment_id=None,
        profile_id=body.profile_id,
        host_id=body.host_id,
        **result,
    )
    session = _get_session(request)
    await _audit(
        "compliance",
        "scan.manual",
        user=session["user"] if session else "",
        detail=f"host_id={body.host_id} profile_id={body.profile_id} status={result['status']}",
        correlation_id=_corr_id(request),
    )
    return {"id": result_id, **_with_error(result)}


# ── Bulk / All-Hosts Scan ─────────────────────────────────────────────────


@router.post("/api/compliance/scan-bulk", status_code=202)
@scoped("hosts")
async def run_compliance_scan_bulk(body: ComplianceBulkScanRequest, request: Request):
    """Start a compliance scan of multiple (or all) hosts.

    If host_ids is empty, every host in the inventory is scanned (a scoped
    caller: every host it may change; named hosts must be writable). Returns
    ``{job_id, status}``; poll ``/api/compliance/scans/{job_id}`` for the
    aggregate stats and per-host result list.
    """
    profile = await db.get_compliance_profile(body.profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
    cred = await require_credential_access(body.credential_id, session=credential_session(request))

    scope = await request_scope(request)
    if body.host_ids:
        await require_host_ids(request, body.host_ids, write=True)
        hosts = await db.get_hosts_by_ids(body.host_ids)
    else:
        hosts = await db.get_all_hosts()
        if scope.restricted:
            hosts = [h for h in hosts if scope.can_write_group(h.get("group_id"))]

    if not hosts:
        raise HTTPException(status_code=400, detail="No hosts found to scan")

    return _start_host_scan(
        request,
        hosts=hosts,
        profile=profile,
        cred=cred,
        assignment_id=None,
        audit_action="scan.bulk",
        audit_scope=f"profile_id={body.profile_id} scope={'selected' if body.host_ids else 'all'}",
    )


# ── Load Built-in Compliance Profiles ────────────────────────────────────────


@router.post("/api/compliance/profiles/load-builtin")
@scoped("catalog")
async def load_builtin_compliance_profiles(request: Request):
    """Load all built-in compliance profiles, creating new ones and updating existing ones.

    An existing profile of a built-in name gets the built-in rules whole, so
    their fix guidance (description, impact, risk, needs-edit) is refreshed
    too; until then the API supplies it at read time
    (``netcontrol.compliance_guidance``)."""
    await require_model_write(request)
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    session = _get_session(request)
    loaded = 0
    updated = 0
    existing = await db.get_compliance_profiles()
    existing_by_name = {p["name"]: p for p in existing}

    for name, description, severity, rules in BUILTIN_PROFILES:
        rules_json = json.dumps(rules)
        if name in existing_by_name:
            await db.update_compliance_profile(
                existing_by_name[name]["id"],
                description=description,
                rules=rules_json,
                severity=severity,
            )
            updated += 1
        else:
            await db.create_compliance_profile(
                name=name,
                description=description,
                rules=rules_json,
                severity=severity,
                created_by=session["user"] if session else "system",
            )
            loaded += 1

    await _audit(
        "compliance",
        "profiles.builtin_loaded",
        user=session["user"] if session else "",
        detail=f"loaded={loaded} updated={updated} total_available={len(BUILTIN_PROFILES)}",
        correlation_id=_corr_id(request),
    )
    return {"loaded": loaded, "updated": updated, "total_available": len(BUILTIN_PROFILES)}


# ── Admin Compliance Schedule ────────────────────────────────────────────────


@admin_router.get("/api/admin/compliance")
async def admin_get_compliance_config():
    return state.COMPLIANCE_CHECK_CONFIG


@admin_router.put("/api/admin/compliance")
async def admin_update_compliance_config(body: dict, request: Request):
    state.COMPLIANCE_CHECK_CONFIG = state._sanitize_compliance_check_config(body)
    await db.set_auth_setting("compliance_check", state.COMPLIANCE_CHECK_CONFIG)
    session = _get_session(request)
    await _audit(
        "compliance",
        "config.updated",
        user=session["user"] if session else "",
        detail=f"enabled={state.COMPLIANCE_CHECK_CONFIG['enabled']} interval={state.COMPLIANCE_CHECK_CONFIG['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return state.COMPLIANCE_CHECK_CONFIG


@admin_router.post("/api/admin/compliance/run-now")
async def admin_run_compliance_check_now(request: Request):
    result = await _run_compliance_check_once(force=True)
    session = _get_session(request)
    await _audit(
        "compliance",
        "check.manual",
        user=session["user"] if session else "",
        detail=f"assignments_run={result.get('assignments_run', 0)} hosts_scanned={result.get('hosts_scanned', 0)}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "result": result}
