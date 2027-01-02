"""Human fix decisions and mandatory queue and device write guards."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import suppress
from dataclasses import dataclass

import routes.database as db
from fastapi import HTTPException, Request
from routes.runner import BasePlaybook, get_playbook_class
from templates.playbooks import _common
from templates.playbooks.netflow_enable import NetflowEnabler

from netcontrol import authz_cache, fix_matcher, fix_operations, job_schedule_guard
from netcontrol.approvals import require_different_approver
from netcontrol.drivers import get_driver
from netcontrol.object_scope import require_host, require_row
from netcontrol.routes import jobs, maintenance_windows, monitoring, saved_jobs
from netcontrol.routes.shared import (
    MappedUserRequest,
    _corr_id,
    _session_user_id,
    admin_session,
    caller_features,
    device_login,
    require_credential_access,
    supervise_task,
)

_MISSING = "Fix proposal not found"
_STALE = "This fix has ended or changed. Refresh the proposals."


async def window_review(proposal_id: int, revision: int, group_id: int, required: bool) -> dict:
    """Only a digest of this exact warning can be acknowledged, never a blanket yes."""
    try:
        now = await db.database_utc_now()
        gate = await maintenance_windows.evaluate_change_gate([group_id], now=now)
        if gate["allowed"] is not True:
            return {"block": gate["reason"] or "Changes are blocked."}
        if gate["policy"] and gate["policy"] not in db.VALID_WINDOW_POLICY:
            return {"block": "Unknown maintenance policy."}
        if gate["policy"] is None or (gate["policy"] == "warn_outside_window" and not gate["warning"]):
            return {"block": "The maintenance window could not be checked."}
        if required and not any(
            maintenance_windows.window_is_active(w, now) for w in await db.get_windows_for_groups([group_id])
        ):
            return {"block": "An active maintenance window is required."}
        if gate["warning"]:
            return {"warning": gate["warning"], "ack": fix_operations.digest([proposal_id, revision, gate])}
        return {}
    except Exception:
        return {"block": "The maintenance window could not be checked."}


def require_reviewer(caller, groups: list[int], starters: list) -> None:
    if groups and not caller.access_groups.intersection(groups):
        raise HTTPException(403, "You are not in a reviewer group for this fix.")
    for user_id, name in starters:
        if caller.user_id == user_id:
            raise HTTPException(403, "You cannot decide your own fix.")
        require_different_approver(caller.username, name)


@authz_cache.fresh_permissions()
async def _access(request: Request, p: dict | None, action: str):
    """Check visibility even for a repeat decision before revealing a conflict."""
    if not p:
        raise HTTPException(404, _MISSING)
    reason, user = await job_schedule_guard.owner_refusal(_session_user_id(request))
    if reason or not user:
        raise HTTPException(403, "Sign in with an active account.")
    request = MappedUserRequest(user)
    if action == "inspected":
        await admin_session(request)
        return await saved_jobs._caller(request)
    plan = p["plan"]
    features = await caller_features(request)
    if features is not None and ("jobs" not in features or (p["alert_id"] and "monitoring" not in features)):
        raise HTTPException(404, _MISSING)
    try:
        _, caller = await saved_jobs._require_saved_job(request, plan["saved_job_id"], relink=False)
        await require_host(request, p["host_id"])
        if p["alert_id"]:
            alert = await db.get_monitoring_alert(p["alert_id"])
            if not alert or alert["host_id"] != p["host_id"]:
                raise HTTPException(404)
            await monitoring._require_alert_row(request, alert)
        trigger = p["rule"]["definition"].get("trigger", {})
        rule_id = trigger.get("alert_rule_id") or p["evidence"].get("rule_id")
        if rule_id:
            await require_row(request, monitoring.MONITORING_RULE.name, await db.get_alert_rule(rule_id))
        if any(r["host_id"] != p["host_id"] or r["alert_id"] != p["alert_id"] for r in p["runs"]):
            raise HTTPException(404)
    except HTTPException:
        raise HTTPException(404, _MISSING) from None
    if not caller.user_id:
        raise HTTPException(403, "Sign in as a named operator.")
    if action == "read":
        return caller
    await require_host(request, p["host_id"], write=True)
    if action == "cancel":
        if not caller.admin and caller.user_id != plan["owner_id"]:
            raise HTTPException(403, "You cannot stop this fix.")
    else:
        await jobs._require_approver(request)
        starters = [(r["started_by_id"], r["started_by"]) for r in p["runs"]]
        starters.append((plan["owner_id"], p["requester"]))
        require_reviewer(caller, plan["approver_group_ids"], starters)
    return caller


@authz_cache.fresh_permissions()
async def _prepare(p: dict, *, credential: bool) -> tuple[bool, int | None]:
    if not p["owner_id"] or not fix_matcher._matches(p["rule"], p):
        return False, None
    try:
        result = await fix_matcher._prepare(p, p["rule"], credential_check=credential)
    except (HTTPException, ValueError):
        return False, None
    if not result or fix_operations.digest(result[0]) != fix_operations.digest(p["plan"]):
        return False, None
    return True, result[1]


async def _check(conn, p: dict) -> dict:
    if not fix_operations.recovery_available(p["plan"]["verification"]):
        return {"block": fix_operations.RECOVERY_UNAVAILABLE}
    # Full credential resolution is done outside the lock. Rebuild the rest
    # against locked rows, including the exact personal credential reference.
    valid, age = await _prepare(p, credential=False)
    if not valid or await db.fix_source_refusal(conn, p, age):
        return {"stale": True}
    if not p["plan"]["host_keys"]:
        return {"block": "The server has no trusted SSH key for this device."}
    return await window_review(p["id"], p["revision"], p["evidence"]["group_id"], p["plan"]["require_change_window"])


async def decide(request: Request, proposal_id: int, body) -> dict:
    action = body.decision
    prepared = True
    inspection = action == "inspected"
    if inspection:
        # Authorize before looking up even the existence of a reservation.
        await admin_session(request)
    else:
        initial = await db.fix_context(proposal_id)
        await _access(request, initial, action)
        if (
            action == "approve" and initial and initial["state"] == "pending"
            and not initial["expired"] and initial["revision"] == body.revision
        ):
            if not fix_operations.recovery_available(initial["plan"]["verification"]):
                raise HTTPException(409, fix_operations.RECOVERY_UNAVAILABLE)
            prepared, _ = await _prepare(initial, credential=True)
    job_id = None
    conflict = ""
    async with db.locked_fix(proposal_id, inspection=inspection) as (conn, p):
        caller = await _access(request, p, action)
        if p["revision"] != body.revision:
            raise HTTPException(409, _STALE)
        actor = caller.username
        comment = "[masked]" if body.comment.strip() else ""
        if action == "inspected" and p["state"] == "running" and p["interrupted"]:
            await db.release_interrupted_fix(conn, p, actor)
        elif action == "cancel" and p["state"] in ("pending", "approved", "running"):
            await db.end_fix(conn, p, "cancelled", "cancel_requested", actor, caller.user_id)
        elif action not in ("approve", "deny") or p["state"] != "pending":
            raise HTTPException(409, _STALE)
        elif p["expired"]:
            await db.end_fix(conn, p, "expired", "deadline")
            conflict = _STALE
        elif action == "deny":
            await db.end_fix(conn, p, "denied", "denied", actor, caller.user_id)
        else:
            gate = await _check(conn, p) if prepared else {"stale": True}
            if gate.get("stale"):
                await db.end_fix(conn, p, "stale", "plan_changed")
                conflict = _STALE
            elif gate.get("block"):
                raise HTTPException(409, gate["block"])
            elif gate.get("ack", "") != body.warning_ack:
                raise HTTPException(409, "Review and acknowledge the current maintenance warning.")
            elif await db.fix_cooling_down(conn, p["host_id"]):
                raise HTTPException(409, "The fix start limit has been reached. Try again after the cooldown.")
            else:
                job_id = await db.approve_fix_job(conn, p, caller.user_id, actor, body.warning_ack, comment)
        p["audit"] = {
            "action": "fix.stale" if conflict else f"fix.{action}", "user": actor,
            "detail": f"proposal={proposal_id} host={p['host_id']} alert={p['alert_id']} job={job_id or p['job_id']} comment={comment}",
            "correlation_id": _corr_id(request),
        }
    if conflict:
        raise HTTPException(409, conflict)
    if job_id:
        await db.announce_job_created(job_id)
        supervise_task(asyncio.create_task(jobs.kick_job_queue()), "approved fix queue")
    return {"id": proposal_id, "decision": action, "job_id": job_id}


def _job_matches(p: dict, job: dict) -> bool:
    plan = p["plan"]
    try:
        params = json.loads(job["parameters"])
    except (ValueError, TypeError):
        return False
    return (
        job["id"] == p["job_id"] and job["fix_proposal_id"] == p["id"]
        and job["approval_status"] == "approved" and job["approved_by"] == p["decided_by"]
        and job["launched_by"] == p["requester"] and job["dry_run"] == 0
        and job["inventory_group_id"] == p["evidence"]["group_id"]
        and all(job[k] == plan[k] for k in ("playbook_id", "saved_job_id", "credential_id", "priority"))
        and not any(job.get(k) for k in ("template_id", "ad_hoc_ips", "dynamic_group_id", "workflow_run_id", "workflow_step"))
        and job["depends_on"] == "[]"
        and job["host_ids"] == json.dumps([p["host_id"]])
        and fix_operations.digest(params) == fix_operations.digest(plan["inputs"])
    )


async def _permitted(conn, p: dict, job: dict) -> bool:
    reason, user = await job_schedule_guard.owner_refusal(p["decided_by_id"])
    if reason or not user or user["username"] != p["decided_by"] or not _job_matches(p, job):
        return False
    try:
        await _access(MappedUserRequest(user), p, "approve")
    except HTTPException:
        return False
    gate = await _check(conn, p)
    return not gate.get("stale") and not gate.get("block") and ("ack" not in gate or gate["ack"] == p["warning_ack"])


async def _confirm_fault(p: dict, runner: type, hosts: list[dict], credentials: dict) -> bool:
    """Standalone findings need a positive, read-only fault observation.
    A port operation also needs a registered device identity probe."""
    plan = p["plan"]
    if plan["if_name"]:
        # No shipped runner has a reviewed device-side index/name probe.
        return False
    if p["alert_id"]:
        return True
    if runner is not NetflowEnabler:
        return False
    status, _ = await _read_exporter(plan, hosts[0], credentials)
    return status == "disabled"


def _export_block(output: str, header: str) -> str | None:
    lines = "\n".join(line.strip() for line in output.splitlines())
    blocks = re.split(r"(?im)(?=^Flow export(?:er)?\b)", lines)
    matches = [b for b in blocks if re.match(header + r"(?:\n|$)", b, re.I)]
    if len(matches) != 1 or re.search(r"(?im)^%|\b(?:disabled|inactive|not configured)\b", matches[0]):
        return None
    return matches[0]


def _export_status(
    output: str, inputs: dict, device_type: str, previous: str | None, statistics: str | None = None,
) -> tuple[str, str | None]:
    """Compare consecutive post-job samples of one destination. Never keep
    a device reply, or use a count from another cache or an earlier job."""
    text = output.strip()
    ios = device_type == "cisco_ios"
    if not ios and device_type != "cisco_xe":
        return "unread", None
    missing = r"Flow export is (?:disabled|not configured)" if ios else r"% Flow exporter PLEXUS-EXPORT not found"
    if re.fullmatch(missing + r"\.?", text, re.I):
        return "disabled", None
    ip = re.escape(inputs["collector_ip"])
    port = int(inputs["collector_port"])
    header = r"Flow export v9 is enabled for main cache" if ios else r"Flow Exporter PLEXUS-EXPORT:"
    block = _export_block(text, header)
    if not block:
        return "unread", None
    if ios:
        # IOS totals belong to a cache, not to individual destinations.
        destinations = re.findall(r"(?im)^Exporting flows to (.*)$", block)
        counts = re.findall(r"(?im)^([0-9]{1,20}) flows? exported in ([0-9]{1,20}) UDP datagrams?\b", block)
        if (
            len(destinations) != 1 or not re.fullmatch(rf"{ip}\s+\({port}\)", destinations[0].strip())
            or len(counts) != 1 or len(re.findall(r"\([0-9]+\)", block)) != 1
        ):
            return "unread", None
        key, values = "ios", counts[0]
    else:
        address = r"(?im)^Destination IP address:[ \t]*(.*)$"
        destination_port = r"(?im)^Destination Port:[ \t]*(.*)$"
        counter = r"(?im)^(Successfully sent|Packets sent):[ \t]*([0-9]{1,20})\b"
        if re.findall(address, block) != [inputs["collector_ip"]] or re.findall(destination_port, block) != [str(port)]:
            return "unread", None
        sent = re.findall(counter, block)
        if not sent:
            # Some XE releases put only the destination in the first view.
            # Require the same named exporter in the second, never a global total.
            if statistics is None:
                return "needs_statistics", None
            stats = _export_block(statistics, r"Flow Exporter PLEXUS-EXPORT(?: statistics)?:")
            if (
                not stats or re.findall(address, stats) not in ([], [inputs["collector_ip"]])
                or re.findall(destination_port, stats) not in ([], [str(port)])
            ):
                return "unread", None
            sent = re.findall(counter, stats)
        if len(sent) != 1:
            return "unread", None
        key, values = ("xe" if sent[0][0].lower() == "successfully sent" else "packets"), (sent[0][1],)
    sample = ":".join((key, *values))
    prior = (previous or "").split(":")
    if prior[0] == key and len(prior) == len(values) + 1 and all(
        int(value) > int(old) for value, old in zip(values, prior[1:], strict=True)
    ):
        return "exporting", sample
    return "unconfirmed", sample


async def _read_exporter(
    plan: dict, host: dict, credentials: dict, previous: str | None = None,
) -> tuple[str, str | None]:
    driver = get_driver(host["device_type"])
    command = driver.netflow_verify_command()
    async with _common.connect_device(
        NetflowEnabler(), host["ip_address"], host["hostname"], host["device_type"], credentials,
        trusted_keys=plan["host_keys"],
    ) as (conn, _):
        if not conn:
            return "unread", None
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=_common.COMMAND_READ_TIMEOUT)
        result = _export_status(output, plan["inputs"], host["device_type"], previous)
        if result[0] != "needs_statistics":
            return result
        stats = await asyncio.to_thread(
            conn.send_command, driver.netflow_statistics_command(), read_timeout=_common.COMMAND_READ_TIMEOUT,
        )
        return _export_status(output, plan["inputs"], host["device_type"], previous, stats)


async def _recovery_read(p: dict) -> tuple[str, str | None]:
    plan = p["plan"]
    host = await db.get_host(p["host_id"])
    identity = ("ip_address", "device_type", "serial_number")
    if (
        not host or host["group_id"] != p["evidence"]["group_id"]
        or any(host.get(k) != plan[k] for k in identity)
    ):
        return "unread", None
    # The normal poll owns alert resolution, including for remote pollers.
    summary = await monitoring.poll_host_now(p["host_id"])
    current = await db.fix_context(p["id"])
    if (
        not current or current["state"] != "verifying" or current["check_attempts"] != p["check_attempts"]
        or not fix_operations.recovery_available(plan["verification"])
        or plan["verification"] != {"check": "netflow_export", "success": "exporting"}
        or get_playbook_class(plan["filename"]) is not NetflowEnabler
        or not plan["host_keys"] or not (await _prepare(current, credential=False))[0]
    ):
        return "unread", None
    cred = await require_credential_access(plan["credential_id"], submitter_username=p["requester"])
    latest = await db.get_host(p["host_id"])
    if (
        cred.get("owner_id") != plan["owner_id"] or not latest
        or any(latest.get(k) != host.get(k) for k in (*identity, "group_id"))
    ):
        return "unread", None
    result, sample = await _read_exporter(plan, latest, device_login(cred), p["check_counter"])
    if p["alert_id"] and summary.get("remote") and result != "unread":
        # A remote re-poll is a request, not a completed read. Give the
        # remote poller time to report inside this attempt's timeout.
        for _ in range(12):
            current = await db.fix_context(p["id"])
            if not current or current["check_read_at"] != p["check_read_at"]:
                break
            await asyncio.sleep(5)
    return result, sample


async def verify_fix(claim: dict) -> None:
    p = await db.fix_context(claim["id"])
    if not p or p["state"] != "verifying" or p["check_attempts"] != claim["check_attempts"]:
        return
    try:
        async with asyncio.timeout(85):
            result, sample = await _recovery_read(p)
    except Exception:
        result, sample = "unread", None
    await db.finish_fix_check(p, claim["check_attempts"], result, sample)


@dataclass
class FixRunner:
    proposal_id: int
    job_id: int
    token: str
    host_keys: list[str]

    async def before_write(self) -> None:
        async with db.locked_fix(self.proposal_id) as (conn, p):
            job = await db.get_job(self.job_id)
            if (
                not p or p["state"] != "running" or p["runner_token"] != self.token or p["interrupted"]
                or not job or job["status"] != "running" or not await _permitted(conn, p, job)
                or not await db.fix_deadline_open(self.proposal_id)
            ):
                raise RuntimeError("Fix stopped. Inspect the device for partial changes.")

    async def _pulse(self) -> None:
        while True:
            await asyncio.sleep(15)
            if not await db.heartbeat_fix(self.proposal_id, self.token):
                return

    async def run(self, *args) -> None:
        pulse = asyncio.create_task(self._pulse())
        binding = _common.fix_runner.set(self)
        try:
            await jobs._run_job(*args)
        finally:
            _common.fix_runner.reset(binding)
            pulse.cancel()
            try:
                with suppress(asyncio.CancelledError):
                    await pulse
            finally:
                await db.reconcile_fixes()


async def start(job: dict, runner: type[BasePlaybook], hosts: list[dict], credentials: dict, inputs: dict) -> FixRunner | None:
    """Prepare off-lock, then atomically consume the approval and both budgets."""
    proposal_id = job["fix_proposal_id"]
    initial = await db.fix_context(proposal_id)
    if not initial or initial["job_id"] != job["id"]:
        await jobs._fail_queued_job(job["id"], "Missing fix approval.")
        return None
    if initial["state"] != "approved":
        return None
    plan = initial["plan"]
    valid = (
        fix_operations.recovery_available(plan["verification"])
        and not initial["expired"] and _job_matches(initial, job)
        and len(hosts) == 1 and hosts[0]["id"] == initial["host_id"]
        and all(hosts[0].get(k) == plan[k] for k in ("device_type", "ip_address", "serial_number"))
        and hosts[0]["group_id"] == initial["evidence"]["group_id"]
        and fix_operations.digest(inputs) == fix_operations.digest(plan["inputs"])
        and runner in fix_operations.OPERATIONS and get_playbook_class(plan["filename"]) is runner
        and plan["host_keys"] and (await _prepare(initial, credential=True))[0]
    )
    if valid and (not initial["alert_id"] or plan["if_name"]):
        # No device session until both identities, the source and window pass.
        async with db.locked_fix(proposal_id) as (conn, p):
            valid = p and p["state"] == "approved" and await _permitted(conn, p, job)
        if valid:
            valid = await _confirm_fault(initial, runner, hosts, credentials)
    async with db.locked_fix(proposal_id) as (conn, p):
        if not p or p["state"] != "approved":
            return None
        current = await db.get_job(job["id"])
        if (
            not valid or not current or current["status"] != "queued" or not await _permitted(conn, p, current)
            or await db.fix_cooling_down(conn, p["host_id"])
        ):
            await db.end_fix(conn, p, "stale", "start_refused")
            return None
        if await db.fix_capacity_full(jobs._MAX_CONCURRENT_JOBS):
            return None
        token = await db.claim_fix_job(conn, p)
        if not token:
            await db.end_fix(conn, p, "expired", "deadline")
            return None
        return FixRunner(proposal_id, job["id"], token, plan["host_keys"])
