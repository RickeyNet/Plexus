"""Match committed alert occurrences and findings to offline, one-host plans."""

from __future__ import annotations

import asyncio

import routes.database as db
from fastapi import HTTPException

from netcontrol import fix_operations, job_schedule_guard, poll_schedule
from netcontrol.routes import fix_rules, jobs, state
from netcontrol.routes.shared import MappedUserRequest, caller_features
from netcontrol.schedule_wake import FIX_MATCH_WAKE
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.fix_matcher")


def _matches(rule: dict, event: dict) -> bool:
    source = event["evidence"]
    definition = rule["definition"]
    trigger = definition["trigger"]
    if source["device_type"] not in definition["device_types"]:
        return False
    if event["run_id"]:
        return trigger["kind"] == "diagnosis" and all(
            trigger[key] == source[key] for key in ("runbook_id", "runbook_version", "finding_code")
        )
    ranks = state.ALERT_SEVERITY_RANK
    return (
        trigger["kind"] == "alert"
        and trigger["alert_type"] == source["alert_type"]
        and trigger["metric"] == source["metric"]
        and trigger.get("alert_rule_id") in (None, source["rule_id"])
        and ranks.get(source["severity"], -1) >= ranks[trigger.get("minimum_severity") or "info"]
    )


async def _prepare(event: dict, rule: dict, *, credential_check: bool = True) -> tuple[dict, int | None] | None:
    reason, user = await job_schedule_guard.owner_refusal(rule["owner_id"])
    if reason or not user:
        return None
    request = MappedUserRequest(user)
    features = await caller_features(request)
    required = {"jobs", "jobs.write"}
    if event["alert_id"]:
        required.add("monitoring")
    if features is not None and not required.issubset(features):
        return None
    source = event["evidence"]
    body = fix_rules.FixRule.model_validate(rule["definition"])
    port_age = None
    name = None
    if "interface_index" in body.input_bindings.values():
        name = source.get("if_name")
        if not name or not fix_operations.canonical_port(name) or not source.get("interface_index"):
            return None
        cfg = state.MONITORING_CONFIG
        interval, _ = poll_schedule.effective_interval(
            event["poll_interval_seconds"], event["group_seconds"],
            poll_schedule.global_interval(cfg, state.MONITORING_DEFAULTS["interval_seconds"]),
            poll_schedule.floor_of(cfg),
        )
        port_age = 2 * interval
    credential, task, resolved = await fix_rules._validate(
        request, body, target_id=event["host_id"], interface_index=source.get("interface_index"),
        credential=credential_check, target_device_type=source["device_type"],
    )
    if credential != rule["credential_id"] or task != rule["playbook_id"]:
        return None
    # Same action from a second source can add evidence, never change the
    # requester, target, approval policy, verification or resolved inputs.
    return {
        **resolved,
        "owner_id": rule["owner_id"],
        "credential_id": credential,
        "saved_job_id": body.saved_job_id,
        "saved_job_version": body.saved_job_version,
        "playbook_id": task,
        "host_id": event["host_id"],
        "device_type": source["device_type"],
        "ip_address": source["ip_address"],
        "serial_number": source.get("serial_number"),
        "switch_generation": source.get("switch_generation"),
        "ssh_port": 22,
        "host_keys": fix_operations.trusted_keys(source["ip_address"]),
        "if_name": name,
        "approver_group_ids": sorted(body.approver_group_ids),
        "verification": body.verification.model_dump(),
        "require_change_window": body.require_change_window,
    }, port_age


async def _match(event: dict) -> str:
    control = await db.fix_control()
    if not control["enabled"] or event["evidence"].get("switch_generation") != control["generation"]:
        return await db.settle_fix_event(event, "stopped")
    if event["expired"]:
        return await db.settle_fix_event(event, "expired")
    matches = []
    for rule in event["rules"]:
        if not _matches(rule, event):
            continue
        try:
            prepared = await _prepare(event, rule)
        except (HTTPException, ValueError):
            continue
        if prepared:
            matches.append((rule, *prepared))
    if len(matches) != 1:
        return await db.settle_fix_event(event, "conflict" if matches else "no_match")
    rule, plan, age = matches[0]
    return await db.settle_fix_event(event, "matched", rule=rule, plan=plan, port_age=age)


async def match_pass() -> int:
    """Resume after a restart; competing servers settle each event once."""
    await db.reconcile_fixes()
    await db.withdraw_old_fixes()
    count = 0
    for event in await db.fix_event_batch():
        try:
            if await _match(event) == "proposed":
                count += 1
        except Exception as exc:
            LOGGER.warning("Fix event %s deferred: %s", event["id"], type(exc).__name__)
    return count


async def fix_match_loop() -> None:
    # Keep slow read-only polls off the proposal/queue path. Both loops
    # belong to the same lifespan and stop together on shutdown.
    async with asyncio.TaskGroup() as group:
        group.create_task(_recovery_loop())
        await _match_loop()


async def verification_pass() -> None:
    from netcontrol.fix_execution import verify_fix

    claims = await db.claim_fix_checks()
    for result in await asyncio.gather(*(verify_fix(c) for c in claims), return_exceptions=True):
        if isinstance(result, Exception):
            LOGGER.warning("Fix verification deferred: %s", type(result).__name__)


async def _recovery_loop() -> None:
    while True:
        try:
            await verification_pass()
        except Exception as exc:
            LOGGER.warning("Fix checks deferred: %s", type(exc).__name__)
        await asyncio.sleep(10)


async def _match_loop() -> None:
    wake = FIX_MATCH_WAKE.new()
    while True:
        wake.clear()
        try:
            await match_pass()
            # Recover a lost kick, including a slot released by inspection
            # or by a runner on another server.
            if await db.has_queued_fix():
                await jobs.kick_job_queue()
        except Exception as exc:
            LOGGER.warning("Fix matching deferred: %s", type(exc).__name__)
        try:
            await asyncio.wait_for(wake.wait(), timeout=10)
        except TimeoutError:
            pass
