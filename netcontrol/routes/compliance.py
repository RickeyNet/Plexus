"""
compliance.py -- Compliance profile CRUD, assignment management, scan execution,
admin scheduling, and background compliance check loop.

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

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from routes.user_regex import UserRegex, compile_user_regex

import netcontrol.routes.state as state
from netcontrol.account_rules import API_TOKEN_USER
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
from netcontrol.routes.config_visibility import mask_config_text
from netcontrol.routes.device_config import ON_DEMAND_MAX_AGE_SECONDS, get_device_config
from netcontrol.routes.meraki_compliance import (
    run_due_assignments as _run_due_meraki_assignments,
    validate_meraki_rules,
)
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    _push_config_to_device,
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
# assignment_id -> job_id of its running scan-now (overlap guard).
_running_assignment_scans: dict[int, str] = {}

# ── Late-binding auth dependencies (injected by app.py) ──────────────────────

_require_auth = None
_require_feature = None
_require_admin = None


def init_compliance(require_auth, require_feature, require_admin):
    global _require_auth, _require_feature, _require_admin
    _require_auth = require_auth
    _require_feature = require_feature
    _require_admin = require_admin


def _compliance_deps():
    return [Depends(_require_auth), Depends(_require_feature("compliance"))]


def _admin_deps():
    return [Depends(_require_admin)]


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


class ComplianceRemediateRequest(BaseModel):
    result_id: int
    rule_name: str
    credential_id: int
    dry_run: bool = True


# ── Helpers ───────────────────────────────────────────────────────────────────


def _config_has_directive(config_text: str, pattern: str) -> bool:
    """Line-anchored presence test for a config directive.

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
        return False
    pat_is_negation = pat.startswith("no ")
    for raw in config_text.splitlines():
        line = raw.strip().lower()
        if not line or pat not in line:
            continue
        if pat_is_negation:
            return True
        if line.startswith("no "):
            # Feature explicitly disabled — the "no ..." line contains the bare
            # directive but must not count as present.
            continue
        return True
    return False


@functools.lru_cache(maxsize=512)
def _compile_rule_regex(pattern: str) -> UserRegex:
    """Compile (and cache) a compliance regex. A bulk scan evaluates the same
    rule against every host, so caching avoids recompiling the pattern per host.
    Rules are user-written, so this is RE2 (linear-time matching, no
    lookarounds or backreferences). Raises ValueError for invalid patterns
    (not cached); callers handle it."""
    return compile_user_regex(pattern, multiline=True)


def validate_regex_rules(rules: object) -> str | None:
    """The first ``regex_match`` rule whose pattern does not compile, as an
    error message for the API, or None when every pattern is valid."""
    if not isinstance(rules, list):
        return None
    for rule in rules:
        if not isinstance(rule, dict) or rule.get("type") != "regex_match":
            continue
        pattern = rule.get("pattern") or ""
        if not isinstance(pattern, str):
            return f"Rule {rule.get('name') or '(unnamed)'}: pattern must be text"
        try:
            _compile_rule_regex(pattern)
        except ValueError as exc:
            return (
                f"Rule {rule.get('name') or pattern[:60]}: invalid regex ({exc}). "
                "Lookarounds and backreferences are not supported."
            )
    return None


def _evaluate_rule(rule: dict, config_text: str) -> dict:
    """Evaluate a single compliance rule against running config.

    Rule types:
      - must_contain: config must contain the pattern (substring or regex)
      - must_not_contain: config must NOT contain the pattern
      - regex_match: config must match the regex pattern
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

    if not pattern:
        result["passed"] = True
        result["detail"] = "Empty pattern - auto-pass"
        return result

    if rule_type == "must_contain":
        found = _config_has_directive(config_text, pattern)
        result["passed"] = found
        result["detail"] = "Pattern found" if found else f"Missing: {pattern}"
    elif rule_type == "must_not_contain":
        found = _config_has_directive(config_text, pattern)
        result["passed"] = not found
        result["detail"] = "Pattern absent (good)" if not found else f"Prohibited pattern found: {pattern}"
    elif rule_type == "regex_match":
        try:
            compiled = _compile_rule_regex(pattern)
            # RE2 is linear-time; the cap still bounds the work per rule.
            # 2MB comfortably covers large chassis configs.
            _MAX_SEARCH = 2_000_000
            search_text = config_text[:_MAX_SEARCH]
            truncated = len(config_text) > _MAX_SEARCH
            match = compiled.search(search_text)
            result["passed"] = match is not None
            if match:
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

    rules_json = profile.get("rules") or profile.get("profile_rules") or "[]"
    if isinstance(rules_json, str):
        try:
            rules = json.loads(rules_json)
        except json.JSONDecodeError:
            rules = []
    else:
        rules = rules_json

    # Rules of type "meraki" are evaluated by a Meraki compliance scan of an
    # organization (netcontrol.routes.meraki_compliance), never against a
    # host's running config; a mixed profile simply skips them here.
    rules = [r for r in rules if not is_meraki_rule(r)]

    findings = []
    passed = 0
    failed = 0
    for rule in rules:
        result = _evaluate_rule(rule, config_text)
        findings.append(result)
        if result["passed"]:
            passed += 1
        else:
            failed += 1

    total = len(rules)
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
                        result = await _evaluate_host_compliance(
                            h, prof, cred_data, max_age_seconds=0, deferred=True
                        )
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
    rule_error = validate_meraki_rules(body.rules) or validate_regex_rules(body.rules)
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
    profile = await db.get_compliance_profile(profile_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")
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
        rule_error = validate_meraki_rules(body.rules) or validate_regex_rules(body.rules)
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
    return _with_error(_masked_snippet(await _require_scan_result(request, result_id)))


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
    sem = state.device_op_semaphore()
    counts = {"hosts_done": 0, "violations": 0, "errors": 0}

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
                LOGGER.warning("compliance: %s failed host_id=%s: %s", audit_action, h["id"], exc)
                row = _host_scan_row(h, error=_exception_text(exc))
        counts["hosts_done"] += 1
        if row["status"] == "non-compliant":
            counts["violations"] += 1
        elif row["status"] == "error":
            counts["errors"] += 1
        background_jobs.update_progress(job_id, **counts)
        return row

    try:
        host_results = await asyncio.gather(*[_scan_host(h) for h in hosts])
        if assignment_id is not None:
            await db.update_compliance_assignment_last_scan(assignment_id)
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
        raise HTTPException(status_code=409, detail="A compliance scan is already running for this assignment")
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
    job["group_ids"] = sorted({h.get("group_id") for h in hosts}, key=lambda g: (g is None, g or 0))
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
    job = background_jobs.get_job(job_id, kind=_SCAN_JOB_KIND)
    scope = await request_scope(request)
    if (
        job is not None
        and scope.restricted
        and not all(scope.can_read_group(g) for g in job.get("group_ids") or [None])
    ):
        job = None
    if job is None:
        raise HTTPException(status_code=404, detail="Scan job not found (it may have expired)")
    return job


@router.post("/api/compliance/assignments/{assignment_id}/scan-now", status_code=202)
@scoped("assignment")
async def scan_assignment_now(assignment_id: int, request: Request):
    """Start a compliance scan of every host in an assignment's group.

    Returns ``{job_id, status}``; poll ``/api/compliance/scans/{job_id}``.
    """
    assignment = await _require_assignment(request, assignment_id, write=True)

    profile = await db.get_compliance_profile(assignment["profile_id"])
    if not profile:
        raise HTTPException(status_code=404, detail="Compliance profile not found")

    cred = await require_credential_access(
        assignment["credential_id"],
        session=credential_session(request),
        allow_service=True,
    )

    hosts = await db.get_hosts_for_group(assignment["group_id"])
    if not hosts:
        raise HTTPException(status_code=400, detail="No hosts in the assigned group")

    return _start_host_scan(
        request,
        hosts=hosts,
        profile=profile,
        cred=cred,
        assignment_id=assignment_id,
        audit_action="assignment.scan_now",
        audit_scope=f"assignment_id={assignment_id}",
    )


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


# ── Compliance Remediation ─────────────────────────────────────────────────


@router.post("/api/compliance/remediate")
@scoped("host_record")
async def remediate_compliance_finding(body: ComplianceRemediateRequest, request: Request):
    """Push remediation config for a specific failed compliance rule.

    Looks up the scan result, finds the matching failed rule and its
    remediation commands, then SSHes into the device and applies them.
    Supports dry-run mode to preview commands before pushing.
    After a live push, automatically re-scans the host against the same
    profile and returns updated results.
    """
    # Load scan result (a scoped caller: its host readable; writable to push)
    scan_result = await _require_scan_result(request, body.result_id, write=not body.dry_run)

    # Find the host
    host = await db.get_host(scan_result["host_id"])
    if not host:
        raise HTTPException(404, "Host not found")

    # Find the profile and its rules
    profile = await db.get_compliance_profile(scan_result["profile_id"])
    if not profile:
        raise HTTPException(404, "Compliance profile not found")

    rules_json = profile.get("rules") or "[]"
    if isinstance(rules_json, str):
        try:
            rules = json.loads(rules_json)
        except json.JSONDecodeError:
            rules = []
    else:
        rules = rules_json

    # Find the specific rule by name
    target_rule = None
    for rule in rules:
        if rule.get("name") == body.rule_name:
            target_rule = rule
            break

    if not target_rule:
        raise HTTPException(404, f"Rule '{body.rule_name}' not found in profile")

    remediation_cmds = target_rule.get("remediation")
    if not remediation_cmds:
        raise HTTPException(
            400,
            f"Rule '{body.rule_name}' has no remediation commands defined - this issue requires manual intervention",
        )

    # Verify the rule actually failed in this scan
    findings = []
    try:
        findings = json.loads(scan_result.get("findings", "[]"))
    except json.JSONDecodeError as exc:
        LOGGER.warning(
            "compliance: failed to parse findings for scan %s (host %s): %s", body.result_id, host["id"], exc
        )

    rule_finding = None
    for f in findings:
        if f.get("name") == body.rule_name:
            rule_finding = f
            break

    if rule_finding and rule_finding.get("passed"):
        raise HTTPException(400, f"Rule '{body.rule_name}' already passes - no remediation needed")

    # Load credential - ownership enforced so a user cannot remediate with
    # another user's credential (this was the last unvalidated IDOR path).
    session = _get_session(request)
    cred = await require_credential_access(body.credential_id, session=credential_session(request))

    if body.dry_run:
        # Dry-run: just return what would be pushed
        await _audit(
            "compliance",
            "remediate.dryrun",
            user=session["user"] if session else "",
            detail=f"host_id={host['id']} rule={body.rule_name} commands={len(remediation_cmds)}",
            correlation_id=_corr_id(request),
        )
        return {
            "dry_run": True,
            "host": host["hostname"],
            "ip_address": host["ip_address"],
            "rule": body.rule_name,
            "commands": remediation_cmds,
            "message": f"Would push {len(remediation_cmds)} command(s) to {host['hostname']}",
        }

    # Live push (with timeout to prevent indefinite hangs)
    import asyncio as _aio

    try:
        output = await _aio.wait_for(
            _push_config_to_device(host, cred, remediation_cmds),
            timeout=_SCAN_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        await _audit(
            "compliance",
            "remediate.failed",
            user=session["user"] if session else "",
            detail=f"host_id={host['id']} rule={body.rule_name} error=timeout after {_SCAN_TIMEOUT_SECONDS}s",
            correlation_id=_corr_id(request),
        )
        LOGGER.error("Remediation timed out for host %s rule %s", host["ip_address"], body.rule_name)
        raise HTTPException(
            500, f"Remediation timed out after {_SCAN_TIMEOUT_SECONDS}s - the device may not have responded"
        )
    except Exception as exc:
        await _audit(
            "compliance",
            "remediate.failed",
            user=session["user"] if session else "",
            detail=f"host_id={host['id']} rule={body.rule_name} error={str(exc)[:200]}",
            correlation_id=_corr_id(request),
        )
        LOGGER.error("Remediation failed for host %s rule %s: %s", host["ip_address"], body.rule_name, exc)
        raise HTTPException(500, "Remediation failed - see server logs for details")

    await _audit(
        "compliance",
        "remediate.applied",
        user=session["user"] if session else "",
        detail=f"host_id={host['id']} rule={body.rule_name} commands={len(remediation_cmds)}",
        correlation_id=_corr_id(request),
    )

    # Re-scan the host to check if the fix worked
    rescan = await _evaluate_host_compliance(host, profile, cred, max_age_seconds=0)
    rescan_id = await db.create_compliance_scan_result(
        assignment_id=None,
        profile_id=scan_result["profile_id"],
        host_id=host["id"],
        **rescan,
    )

    # Find the specific rule in the new findings
    new_findings = []
    try:
        new_findings = json.loads(rescan.get("findings", "[]"))
    except json.JSONDecodeError as exc:
        LOGGER.warning(
            "compliance: failed to parse rescan findings for scan %s (host %s): %s", rescan_id, host["id"], exc
        )
    rule_now_passes = False
    for f in new_findings:
        if f.get("name") == body.rule_name and f.get("passed"):
            rule_now_passes = True
            break

    return {
        "dry_run": False,
        "host": host["hostname"],
        "ip_address": host["ip_address"],
        "rule": body.rule_name,
        "commands": remediation_cmds,
        "output": output,
        "rule_now_passes": rule_now_passes,
        "rescan_id": rescan_id,
        "rescan_status": rescan["status"],
        "rescan_passed": rescan["passed_rules"],
        "rescan_total": rescan["total_rules"],
        "message": f"Remediation applied to {host['hostname']}. "
        f"{'Rule now PASSES.' if rule_now_passes else 'Rule still failing - review output.'} "
        f"New score: {rescan['passed_rules']}/{rescan['total_rules']}",
    }


# ── Load Built-in Compliance Profiles ────────────────────────────────────────


@router.post("/api/compliance/profiles/load-builtin")
@scoped("catalog")
async def load_builtin_compliance_profiles(request: Request):
    """Load all built-in compliance profiles, creating new ones and updating existing ones."""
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
