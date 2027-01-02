"""Fix rule CRUD, offline preview and scoped review (/api/fix-rules).

Read scope follows the source, inventory group and saved job. Only the
requester can author a rule; an admin can also stop it.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal, NamedTuple

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from netcontrol import (
    alert_rule_conditions,
    diagnosis_runbooks,
    diagnosis_runner,
    fix_operations,
    interface_rules,
    job_inputs,
    monitoring_mode,
)
from netcontrol.approvals import APPROVAL_COMMENT_MAX
from netcontrol.maintenance_schedule import suppression_matches
from netcontrol.managed_targets import may_send_credential
from netcontrol.object_scope import request_scope, require_group, require_row, scope_exempt, scoped, sql_condition
from netcontrol.routes import monitoring, saved_jobs
from netcontrol.routes.jobs import JOB_APPROVE_FEATURE, plan_launch
from netcontrol.routes.playbooks import effective_input_schema
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _session_user_id,
    admin_session,
    caller_features,
    request_session,
    require_any_feature,
)
from netcontrol.routes.state import ALERT_SEVERITY_RANK

Id = Annotated[int, Field(strict=True, gt=0, lt=2**31)]
RuleId = Annotated[int, Path(gt=0, lt=2**31)]
Code = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
_STALE = "The fix or its saved job changed. Review it again."


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AlertTrigger(_Body):
    kind: Literal["alert"]
    alert_type: Code
    metric: Code
    alert_rule_id: Id | None = None
    minimum_severity: Literal["info", "warning", "critical"] | None = None

    @property
    def needs_interfaces(self) -> bool:
        return self.metric in (
            interface_rules.CRITICAL_DOWN_METRIC,
            interface_rules.FLAPPING_METRIC,
            *interface_rules.INTERFACE_METRICS,
        )


class DiagnosisTrigger(_Body):
    kind: Literal["diagnosis"]
    runbook_id: Id
    runbook_version: Id
    finding_code: Code


class Verification(_Body):
    check: Code
    success: Code


class FixRule(_Body):
    name: str = Field(min_length=1, max_length=80)
    trigger: AlertTrigger | DiagnosisTrigger = Field(discriminator="kind")
    inventory_group_id: Id
    device_types: list[Code] = Field(min_length=1, max_length=100)
    saved_job_id: Id
    saved_job_version: Id
    input_bindings: dict[Code, Literal["host_id", "interface_index"]] = Field(max_length=32)
    approver_group_ids: list[Id] = Field(default_factory=list, max_length=100)
    verification: Verification
    require_change_window: bool = False

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not job_inputs.JOB_NAME_RE.fullmatch(value):
            raise ValueError(job_inputs.JOB_NAME_RULE)
        return value.strip()

    @field_validator("device_types", "approver_group_ids")
    @classmethod
    def distinct(cls, values: list) -> list:
        if len(set(values)) != len(values):
            raise ValueError("Choose each entry only once.")
        return values


class EditRule(FixRule):
    revision: Id


class SwitchRule(_Body):
    revision: Id
    enabled: bool


class FixDecision(_Body):
    revision: Id
    decision: Literal["approve", "deny", "cancel", "inspected"]
    warning_ack: str = Field(default="", max_length=64)
    comment: str = Field(default="", max_length=APPROVAL_COMMENT_MAX)


class FixControl(_Body):
    enabled: bool


async def _record(request: Request, action: str, rule_id: int | None, revision: int | None = None) -> None:
    await _audit(
        "jobs",
        f"fix_rule.{action}",
        user=(request_session(request) or {}).get("user", ""),
        detail=f"{request.method} fix rule {rule_id} revision={revision}",
        correlation_id=_corr_id(request),
    )


async def _operator(request: Request):
    try:
        if (request_session(request) or {}).get("auth_mode") == "token":
            raise HTTPException(403, "Sign in as a named operator to manage fixes.")
        yield
    except (HTTPException, RequestValidationError) as exc:
        if request.method != "GET":
            await _record(request, "refused", request.path_params.get("rule_id"))
        if isinstance(exc, RequestValidationError):
            # The global validation response is intentionally generic. Identify
            # only known fields, never echo a supplied key, value or expression.
            first = exc.errors()[0]
            fields = {*EditRule.model_fields, "enabled", "rule_id"}
            field = next((key for key in first["loc"] if key in fields), "request")
            reason = {
                "name": job_inputs.JOB_NAME_RULE,
                "trigger": "Choose one exact alert type and metric with an optional severity, or one diagnosis finding.",
                "input_bindings": "Map declared input names to host_id or interface_index only.",
                "verification": "Choose a registered read-only check and success condition.",
                "device_types": "Choose one or more distinct device types.",
                "approver_group_ids": "Choose distinct positive access group IDs.",
            }.get(field, "Unexpected field or invalid value." if field == "request" else f"Invalid or missing {field}.")
            raise _invalid(field, reason) from None
        raise


router = APIRouter(prefix="/api/fix-rules", dependencies=[Depends(_operator)])
approvals_router = APIRouter(prefix="/api/fix-rules/proposals", dependencies=[Depends(_operator)])


def _invalid(field: str, reason: str) -> HTTPException:
    return HTTPException(422, {"message": reason, "fields": {field: reason}})


def _reachable(book: dict, code: str, device_type: str, *, allow_poll: bool = True) -> bool:
    """Walk forward on one device type; never combine different drivers' paths."""
    positions = {1}
    for position, step in enumerate(book["steps"], start=1):
        if position not in positions or (step["kind"] == "poll" and not allow_poll):
            continue
        for outcome in diagnosis_runner.conclusive_outcomes(step, device_type):
            target = diagnosis_runbooks.follow(book, position, outcome)
            if target == code:
                return True
            if isinstance(target, int):
                positions.add(target)
    return False


class _Source(NamedTuple):
    alert_rule: dict | None = None
    poll_required_for: frozenset[str] = frozenset()


async def _source(request: Request, body: FixRule) -> _Source:
    """Check source access before returning any incompatibility about it."""
    trigger = body.trigger
    if isinstance(trigger, DiagnosisTrigger):
        book = await db.get_diagnosis_runbook(trigger.runbook_id)
        if not book:
            raise HTTPException(404, "Runbook not found")
        if book["version"] != trigger.runbook_version:
            raise HTTPException(409, "The diagnosis runbook changed. Review it again.")
        if not set(body.device_types) <= set(book["device_types"]):
            raise _invalid("device_types", "The runbook does not cover every selected device type.")
        code = trigger.finding_code
        if (
            code in (*diagnosis_runbooks.RESERVED_FINDINGS, diagnosis_runbooks.DEFAULT_FINDING, "not_read")
            or code not in book["findings"]
            or not all(_reachable(book, code, device_type) for device_type in body.device_types)
        ):
            raise _invalid(
                "finding_code", "Choose a finding reachable by completed checks on every selected device type."
            )
        # A poll is unread with monitoring off. Check for an independent
        # path once per device type, rather than walking the book per host.
        return _Source(
            poll_required_for=frozenset(
                device_type
                for device_type in body.device_types
                if not _reachable(book, code, device_type, allow_poll=False)
            )
        )
    await require_any_feature(request, "monitoring")
    if trigger.alert_rule_id is None:
        return _Source()
    rule = await require_row(
        request,
        monitoring.MONITORING_RULE.name,
        await db.get_alert_rule(trigger.alert_rule_id),
        not_found="Rule not found",
    )
    if (
        not rule["enabled"]
        or rule["metric"] != trigger.metric
        or alert_rule_conditions.rule_type(rule) != trigger.alert_type
    ):
        raise _invalid("alert_rule_id", "Choose an enabled alert rule with the same type and metric.")
    # Only a raise or reopen creates a fix event. A later timed escalation
    # changes the same occurrence, and interface polls use one severity.
    levels = [rule["severity"]]
    if not interface_rules.is_interface_metric(trigger.metric) and rule.get("critical_value") is not None:
        levels.append("critical")
    if not any(
        ALERT_SEVERITY_RANK.get(level, -1) >= ALERT_SEVERITY_RANK[trigger.minimum_severity or "info"]
        for level in levels
    ):
        raise _invalid("minimum_severity", "This rule cannot raise an alert at the selected severity.")
    rule["scope_host_ids"] = await db.alert_rule_scope_hosts(
        rule.get("site_id"), rule.get("tag_id"), rule.get("device_type")
    )
    return _Source(alert_rule=rule)


async def _target(body: FixRule, job: dict, source: _Source, group: dict, host_id: int | None) -> int:
    if job.get("ad_hoc_ips"):
        raise _invalid("saved_job_id", "A fix cannot target ad hoc addresses.")
    fixed = not job["prompt"].get("targets")
    ids = job.get("host_ids") or []
    if fixed and (len(ids) != 1 or job.get("inventory_group_id") or job.get("dynamic_group_id")):
        raise _invalid("saved_job_id", "Allow target selection or save exactly one fixed inventory device.")
    credential = await db.get_credential_raw(job["my_credential_id"], resolve_external=False)
    rule = source.alert_rule
    needs_interfaces = isinstance(body.trigger, AlertTrigger) and body.trigger.needs_interfaces
    not_polled = False
    blocked = False
    for host in await db.get_hosts_for_group(body.inventory_group_id, host_id=host_id):
        if host["device_type"] not in body.device_types or (fixed and host["id"] != ids[0]):
            continue
        if rule and not monitoring._rule_covers_host(rule, host["id"], body.inventory_group_id):
            continue
        if needs_interfaces or host["device_type"] in source.poll_required_for:
            mode, _ = monitoring_mode.effective_mode(
                host.get("monitoring_mode"), group.get("monitoring_mode"), host.get("kind_off")
            )
            if mode == monitoring_mode.MODE_OFF or (needs_interfaces and mode != monitoring_mode.MODE_FULL):
                not_polled = True
                continue
        if not host.get("ip_address") or not may_send_credential(host, credential, deferred=True):
            blocked = True
            continue
        return int(host["id"])
    if blocked:
        raise _invalid("inventory_group_id", "No matching device has an address eligible for this credential.")
    if not_polled:
        if not needs_interfaces:
            raise _invalid("inventory_group_id", "This finding requires a matching device with monitoring turned on.")
        raise _invalid("inventory_group_id", "Interface alerts require a matching device with full monitoring.")
    raise _invalid("inventory_group_id", "No device matches the group, device types, trigger and saved job target.")


async def _validate(
    request: Request, body: FixRule, *, target_id: int | None = None, interface_index: int | None = None,
    credential: bool = True, target_device_type: str | None = None,
) -> tuple[int, int, dict]:
    """Check a one-device live plan as its requester, without launching it."""
    group = await require_group(request, body.inventory_group_id, write=True)
    source = await _source(request, body)
    job, _ = await saved_jobs._require_saved_job(request, body.saved_job_id, relink=False)
    if job["version"] != body.saved_job_version:
        raise HTTPException(409, _STALE)
    if not job["commit"] or job.get("template_id") or job.get("template_name"):
        raise _invalid("saved_job_id", "Choose a live saved job without a command template.")
    credential_id = job.get("my_credential_id")
    if not credential_id:
        raise _invalid("saved_job_id", "First remember your own credential for this saved job.")
    if await db.missing_fix_groups(body.approver_group_ids):
        raise _invalid("approver_group_ids", "An approver access group does not exist.")
    playbook = await db.get_playbook(job["playbook_id"]) if job.get("playbook_id") else None
    if not playbook:
        raise _invalid("saved_job_id", "The saved job's task was deleted.")
    schema = effective_input_schema(playbook)[0]
    try:
        operation = fix_operations.reviewed_operation(playbook, schema, body.device_types)
    except fix_operations.InvalidOperation as exc:
        raise _invalid("saved_job_id", exc.reason) from None
    if body.input_bindings != operation.bindings:
        raise _invalid("input_bindings", "Bind exactly the reviewed inputs to their required sources.")
    prompt = job["prompt"]
    if prompt.get("priority") or prompt.get("template") or set(prompt.get("inputs") or []) - operation.bindings.keys():
        raise _invalid("saved_job_id", "Keep priority, command templates and all unbound job inputs fixed.")
    if (body.verification.check, body.verification.success) != (operation.check, operation.success):
        raise _invalid("verification", "The read-only check and success condition must match the operation.")
    port = "interface_index" in operation.bindings.values()
    if isinstance(body.trigger, AlertTrigger):
        if (body.trigger.alert_type, body.trigger.metric) not in operation.alerts:
            raise _invalid("trigger", "This alert type and metric are not supported by the operation.")
        if port and not body.trigger.needs_interfaces:
            raise _invalid("trigger", "This alert does not identify one interface.")
    elif port:
        raise _invalid("trigger", "A diagnosis has no structured interface reference.")
    host_id = await _target(body, job, source, group, target_id)
    # The example index is only for offline preview. A proposal needs evidence.
    inputs = fix_operations.bind_inputs(
        operation, host_id=host_id, interface_index=1 if port and target_id is None else interface_index
    )
    targets = saved_jobs.SavedJobTargets(host_ids=[host_id]) if job["prompt"].get("targets") else None
    launch = await saved_jobs.prepare_saved_launch(
        request,
        job,
        saved_jobs.SavedJobLaunch(
            version=body.saved_job_version,
            credential_id=credential_id,
            targets=targets,
            inputs=inputs,
        ),
    )
    plan = await plan_launch(launch, request, credential=credential)
    if (
        plan.playbook != playbook
        or plan.dry_run
        or plan.host_ids != [host_id]
        or plan.inventory_group_id != body.inventory_group_id
    ):
        raise HTTPException(409, "The task or inventory target changed. Review it again.")
    if any(plan.inputs.get(key) != value for key, value in inputs.items()):
        raise _invalid("input_bindings", "The job must accept each resolved input without substitution.")
    fixed = {key: value for key, value in plan.inputs.items() if key not in inputs}
    if fixed != {key: value for key, value in job["parameters"].items() if key not in inputs}:
        raise _invalid("saved_job_id", "Review and save the job's fixed inputs again.")
    try:
        operation.validate_fixed(fixed)
    except fix_operations.InvalidOperation as exc:
        raise _invalid("saved_job_id", exc.reason) from None
    if target_id is not None:
        # Only reviewed structured values. No credential contents, device
        # output, prompt text or secret fields enter a review snapshot.
        if any(field["type"] == "secret" for field in schema):
            raise _invalid("saved_job_id", "A fix cannot include secret inputs.")
        if plan.parameters != plan.inputs or target_device_type not in body.device_types:
            raise _invalid("input_bindings", "A fix cannot substitute stored inputs.")
        return credential_id, playbook["id"], {
            "inputs": plan.inputs, "priority": plan.priority, "filename": playbook["filename"],
            "task_identity": fix_operations.task_identity(playbook, schema, target_device_type),
        }
    preview = {key: None if operation.bindings[key] == "interface_index" else value for key, value in inputs.items()}
    return (
        credential_id,
        playbook["id"],
        {
            "example_host_id": host_id,
            "trigger": body.trigger.model_dump(),
            "inputs": {**dict.fromkeys(fixed, "••••••••"), **preview},
            "input_bindings": body.input_bindings,
            "verification": body.verification.model_dump(),
        },
    )


async def _visible(request: Request, rule_id: int | None = None) -> list[dict]:
    caller = await saved_jobs._caller(request)
    scope = await request_scope(request)
    features = await caller_features(request)
    return await db.list_fix_rules(
        viewer_id=int(caller.user_id or 0),
        admin=caller.admin,
        access_group_ids=caller.access_groups,
        group_ids=None if scope.unrestricted else scope.read_groups,
        monitoring=features is None or "monitoring" in features,
        rule_scope=await sql_condition(monitoring.MONITORING_RULE.name, scope, alias="a"),
        rule_id=rule_id,
    )


async def _one(request: Request, rule_id: int, revision: int | None = None, *, stop: bool = False) -> dict:
    rows = await _visible(request, rule_id)
    if not rows:
        raise HTTPException(404, "Fix rule not found")
    row = rows[0]
    if revision is not None:
        caller = await saved_jobs._caller(request)
        if caller.user_id != row["owner_id"] and not (stop and caller.admin):
            raise HTTPException(403, "Only the requester can change this fix. An admin can also disable it.")
        await require_group(request, row["inventory_group_id"], write=True)
        if row["revision"] != revision:
            raise HTTPException(409, _STALE)
    return row


def _describe(row: dict) -> dict:
    return {
        **row["definition"],
        **{
            k: row[k]
            for k in (
                "id",
                "owner_id",
                "owner_name",
                "revision",
                "enabled",
                "stored_enabled",
                "problem",
                "created_at",
                "updated_at",
            )
        },
    }


@router.get("")
@scoped("list")
async def list_fixes(request: Request):
    return [_describe(row) for row in await _visible(request)]


async def _proposal_rows(
    request: Request, *, alert_id: int | None = None, run_id: int | None = None, history_offset: int | None = None
) -> tuple[list[dict], saved_jobs._Caller]:
    inbox = alert_id is None and run_id is None and history_offset is None
    features = await caller_features(request)
    caller = await saved_jobs._caller(request)
    if features is not None and ("jobs" not in features or (inbox and JOB_APPROVE_FEATURE not in features)):
        return [], caller
    if not caller.user_id or (request_session(request) or {}).get("auth_mode") == "token":
        return [], caller
    scope = await request_scope(request)
    monitoring_access = features is None or "monitoring" in features
    rows = await db.list_fix_proposals(
        viewer_id=None if caller.admin else caller.user_id,
        access_group_ids=caller.access_groups,
        group_ids=None if scope.unrestricted else scope.read_groups,
        host_groups=None if scope.unrestricted else (scope.write_groups if inbox else scope.read_groups),
        rule_scope=await sql_condition(monitoring.MONITORING_RULE.name, scope, alias="ar") if monitoring_access else ("", ()),
        monitoring=monitoring_access,
        alert_id=alert_id,
        run_id=run_id,
        history_offset=history_offset,
    )
    return rows, caller


@router.get("/proposals/history")
@scoped("list")
async def fix_history(request: Request, offset: Annotated[int, Query(ge=0, lt=2**31)] = 0):
    rows, _ = await _proposal_rows(request, history_offset=offset)
    return {"items": rows[:50], "has_more": len(rows) > 50}


async def pending_fixes(request: Request, *, alert_id: int | None = None, run_id: int | None = None) -> list[dict]:
    """Source pages show readable plans. The inbox is narrower: only the
    signed-in people who can review them, checked again on every refresh."""
    from netcontrol.fix_execution import require_reviewer, window_review

    inbox = alert_id is None and run_id is None
    rows, caller = await _proposal_rows(request, alert_id=alert_id, run_id=run_id)
    silences = await db.get_active_alert_suppressions() if rows else []
    result = []
    for row in rows:
        if suppression_matches(silences, row["host_id"], row["metric"], row["group_id"]):
            continue
        plan = json.loads(row.pop("plan_json"))
        starters = json.loads(row.pop("starters") or "[]")
        owner_id = row.pop("owner_id")
        group_id = row.pop("group_id")
        if inbox:
            starters.append([owner_id, row["requester"]])
            try:
                require_reviewer(caller, plan["approver_group_ids"], starters)
            except HTTPException:
                continue
        gate = await window_review(row["id"], row["revision"], group_id, plan["require_change_window"])
        if not plan.get("host_keys"):
            gate["block"] = "The server has no trusted SSH key for this device."
        if not fix_operations.recovery_available(plan["verification"]):
            gate["block"] = fix_operations.RECOVERY_UNAVAILABLE
        try:
            commands = fix_operations.dry_run_commands(plan)
        except (KeyError, TypeError, ValueError, NotImplementedError):
            commands = None
            gate["block"] = "The dry run could not be generated. Review the saved job."
        result.append({
            **row,
            "gate": gate,
            "dry_run": commands,
            "inputs": plan["inputs"],
            "saved_job_id": plan["saved_job_id"],
            "verification": plan["verification"],
            "if_name": plan["if_name"],
            "require_change_window": plan["require_change_window"],
        })
    return result


@router.get("/proposals/pending")
@scoped("list")
async def review_inbox(request: Request):
    await require_any_feature(request, JOB_APPROVE_FEATURE)
    return await pending_fixes(request)


ProposalId = Annotated[int, Path(gt=0, lt=2**63)]


@approvals_router.post("/{proposal_id}/decision")
@scoped("fix_proposal")
async def decide_fix(proposal_id: ProposalId, body: FixDecision, request: Request):
    from netcontrol.fix_execution import decide

    try:
        return await decide(request, proposal_id, body)
    except TimeoutError:
        raise HTTPException(409, "The proposal could not be approved in time.") from None


async def fix_outcomes(request: Request, *, alert_id: int | None = None) -> list[dict]:
    """An alert shows its own outcome. Personal notices go only to the
    requester and the actual reviewer, while they can still read the plan."""
    session = request_session(request) or {}
    user_id = session.get("user_id")
    features = await caller_features(request)
    if not user_id or (features is not None and "jobs" not in features) or session.get("auth_mode") == "token":
        return []
    scope = await request_scope(request)
    groups = None if scope.unrestricted else list(scope.read_groups)
    results = []
    for proposal_id in await db.fix_results(alert_id=alert_id, recipient=user_id, group_ids=groups):
        try:
            results.append(await fix_status(proposal_id, request))
        except HTTPException:
            continue
    return results


@router.get("/notices")
@scoped("list")
async def fix_notices(request: Request):
    return await fix_outcomes(request)


@approvals_router.get("/{proposal_id}")
@scoped("fix_proposal")
async def fix_status(proposal_id: ProposalId, request: Request):
    from netcontrol.fix_execution import _access

    p = await db.fix_context(proposal_id)
    await _access(request, p, "read")
    if not p:
        raise HTTPException(404, "Fix proposal not found")
    return {k: p[k] for k in (
        "id", "revision", "alert_id", "run_id", "host_id", "state", "job_id", "decided_by",
        "decided_at", "started_at", "stop_requested", "interrupted", "reason", "ended_at",
        "check_attempts", "check_read_at", "check_poll_id", "check_result", "rule_disabled", "rule_id",
    )}


@router.get("/control")
@scope_exempt("Installation-wide admin stop switch")
async def read_control(request: Request):
    await admin_session(request)
    return {
        **await db.fix_control(),
        "recovery_available": fix_operations.recovery_available(),
        "interrupted": await db.interrupted_fixes(),
    }


@router.put("/control")
@scope_exempt("Installation-wide admin stop switch")
async def switch_control(body: FixControl, request: Request):
    session = await admin_session(request)
    if body.enabled and not fix_operations.recovery_available():
        raise HTTPException(409, fix_operations.RECOVERY_UNAVAILABLE)
    return await db.set_fix_control(body.enabled, session["user"], _corr_id(request))


@router.get("/{rule_id}")
@scoped("fix_rule")
async def get_fix(rule_id: RuleId, request: Request):
    return _describe(await _one(request, rule_id))


@router.post("/preview")
@scoped("group")
async def preview_fix(body: FixRule, request: Request):
    """Show an example. A port index remains unresolved until an actual event."""
    _, _, preview = await _validate(request, body)
    return preview


async def _save(request: Request, body: FixRule, row: dict | None = None, *, enable: bool = False) -> dict:
    credential_id, playbook_id, _ = await _validate(request, body)
    if enable and row and row["playbook_id"] != playbook_id:
        raise HTTPException(409, "The saved job task changed. Save the rule again first.")
    if enable and row and row["credential_id"] != credential_id:
        raise HTTPException(409, "The saved job credential changed. Save the rule again first.")
    revision = row["revision"] if row else 0
    rule_id = await db.save_fix_rule(
        body.model_dump(exclude={"revision"}),
        owner_id=_session_user_id(request),
        credential_id=credential_id,
        playbook_id=playbook_id,
        rule_id=row["id"] if row else None,
        revision=revision,
        enable=enable,
    )
    if rule_id is None:
        raise HTTPException(409, _STALE)
    await _record(request, "enable" if enable else "update" if row else "create", rule_id, revision + 1)
    return {"id": rule_id, "revision": revision + 1, "enabled": enable}


@router.post("", status_code=201)
@scoped("group")
async def create_fix(body: FixRule, request: Request):
    return await _save(request, body)


@router.put("/{rule_id}")
@scoped("fix_rule")
async def edit_fix(rule_id: RuleId, body: EditRule, request: Request):
    """A replacement requires a fresh enable, even if the earlier rule was on."""
    return await _save(request, body, await _one(request, rule_id, body.revision))


@router.patch("/{rule_id}")
@scoped("fix_rule")
async def switch_fix(rule_id: RuleId, body: SwitchRule, request: Request):
    row = await _one(request, rule_id, body.revision, stop=not body.enabled)
    if body.enabled:
        if row["problem"]:
            raise HTTPException(409, row["problem"])
        return await _save(request, FixRule.model_validate(row["definition"]), row, enable=True)
    if not await db.stop_fix_rule(rule_id, body.revision):
        raise HTTPException(409, _STALE)
    await _record(request, "disable", rule_id, body.revision + 1)
    return {"id": rule_id, "revision": body.revision + 1, "enabled": False}


@router.delete("/{rule_id}")
@scoped("fix_rule")
async def delete_fix(rule_id: RuleId, request: Request, revision: Annotated[int, Query(gt=0, lt=2**31)]):
    await _one(request, rule_id, revision)
    if not await db.stop_fix_rule(rule_id, revision, delete=True):
        raise HTTPException(409, _STALE)
    await _record(request, "delete", rule_id, revision)
    return {"ok": True}
