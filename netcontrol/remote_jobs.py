"""Plan interactive Template Configurator jobs and dispatch a single device at a time."""

import asyncio
import hashlib
import ipaddress
import json
import logging
import secrets
from copy import copy

import routes.database as db
from fastapi import HTTPException, Request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from routes.secret_resolver import LineScrubber, extract_secret_names, resolve_secret_bodies

from netcontrol import authz_cache, job_inputs, job_schedule_guard, job_worker
from netcontrol.job_channel import supervise
from netcontrol.managed_targets import address_confirmed
from netcontrol.remote_pollers import split_remote_targets
from netcontrol.routes.auth import _get_user_features
from netcontrol.routes.shared import (
    MappedUserRequest,
    _audit,
    _corr_id,
    device_login,
    request_session,
    require_credential_access,
)

LOGGER = logging.getLogger(__name__)
_preview = URLSafeTimedSerializer(secrets.token_bytes(32), salt="assigned-pollers")
_local = {"id": 0, "job_generation": 0}
_epoch = 0


class _Output:
    """Keep the released values, never re-fetch them for a retry after rotation."""

    def __init__(self, jid: int):
        from netcontrol.routes.jobs import _JobOutputScrubber

        self.lock = asyncio.Lock()
        self.values: set[str] = set()
        self.parent = _JobOutputScrubber(jid, None)
        self.streams: dict[str, LineScrubber] = {}


_outputs: dict[int, _Output] = {}


async def takeover() -> None:
    global _epoch
    _epoch = await db.take_job_dispatcher()
    _outputs.clear()


def _digest(plan: dict) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


async def _plan(body, user_id: int, *, ready: bool, release: int | None = None, job_id: int = 0) -> tuple[dict, dict]:
    from netcontrol.routes import jobs

    refusal, user = await job_schedule_guard.owner_refusal(user_id)
    if refusal or not user or not {"jobs", "jobs.write"}.issubset(await _get_user_features(user)):
        raise HTTPException(403, "Job access required")
    if (not body.credential_id or not body.template_id or body.ad_hoc_ips or body.ansible_environment_id is not None
            or sum(map(bool, (body.host_ids, body.inventory_group_id, body.dynamic_group_id))) != 1):
        raise HTTPException(422, "Select inventory devices, a template and your own credential.")
    request = MappedUserRequest(user)
    # Read-only checks while the release transaction holds policy locks.
    # require_credential_access also commits a use audit and can contact a
    # vault, so run it only during preflight and payload preparation.
    checked = await jobs.plan_launch(body, request, credential=ready)
    task = checked.playbook
    if (task["filename"] != "template_configurator.py" or task.get("type", "python") != "python"
            or checked.parameters.get("session_log")
            or any(k not in ("session_log", "relaxed_matching") or not isinstance(v, bool)
                   for k, v in checked.parameters.items())):
        raise HTTPException(422, "Only Template Configurator without session recording supports assigned pollers.")
    ids = sorted(set(checked.target_host_ids))
    if not ids or (body.host_ids and ids != sorted(set(body.host_ids))):
        raise HTTPException(404, "Host not found")
    if len(ids) > 256:
        raise HTTPException(422, "Select up to 256 devices per assigned-poller job.")
    hosts = {h["id"]: h for h in await db.get_hosts_by_ids(ids)}
    if sorted(hosts) != ids:
        raise HTTPException(404, "Host not found")
    if release is None:
        cred = await db.get_credential_raw(body.credential_id, resolve_external=False)
    else:
        cred = await require_credential_access(body.credential_id, session=request.state.auth_session)
    if not cred or cred.get("is_service") or cred.get("owner_id") != user_id:
        raise HTTPException(403, "Select a personal credential you own.")
    tpl = await db.get_template(body.template_id)
    if not tpl:
        raise HTTPException(404, "Template not found")
    variants = await db.get_template_variants(tpl["name"])
    groups, overrides, _ = await db.get_poller_assignment_rows()
    pins = await db.job_pins(ids)
    uncertain = await db.uncertain_attempts(ids, job_id)
    role, memberships = await job_inputs.user_permissions(request.state.auth_session)
    targets: list[dict] = []
    pollers: dict[int, dict] = {}
    payload: dict = {}
    endpoints = set()
    identities = set()
    local_checked = False
    for hid in ids:
        host, pin = hosts[hid], pins.get(hid)
        if not address_confirmed(host) or not pin or pin["address"] != host["ip_address"] or not pin["fingerprint"]:
            raise HTTPException(409, f"Device #{hid} needs a confirmed address and verified SSH key.")
        try:
            address = str(ipaddress.ip_address(pin["address"]))
        except ValueError:
            raise HTTPException(422, "A numeric SSH address is required.") from None
        if address != pin["address"] or host["device_type"] not in job_worker.DRIVERS:
            raise HTTPException(422, "Use a canonical IP address and a supported IOS device type.")
        pid = overrides.get(hid, groups.get(host["group_id"])) or 0
        endpoint = (pid, address, pin["port"])
        if endpoint in endpoints or pin["fingerprint"] in identities:
            raise HTTPException(409, "The same device was selected under two inventory records.")
        endpoints.add(endpoint)
        identities.add(pin["fingerprint"])
        variant = db.resolve_variant_in_memory(tpl, variants, host["device_type"])
        lines = jobs._template_lines(variant["content"])
        if not lines or len(lines) > 1000 or len(variant["content"].encode()) > 65536:
            raise HTTPException(422, "Select a nonempty template up to 1,000 lines and 64 KiB.")
        names = extract_secret_names(lines)
        variables = await db.get_secret_variables_by_names(names)
        refs = sorted(v["id"] for v in variables.values())
        if len(refs) != len(names):
            raise HTTPException(403, jobs.SECRET_UNAVAILABLE)
        generation, site = 0, "Central"
        if pid:
            if pid not in pollers:
                p = await db.get_remote_poller(pid)
                if not p or not p["enabled"] or not p["job_peer"]:
                    raise HTTPException(409, f"Jobs disabled on assigned poller #{pid}.")
                if role != "admin" and not set(memberships).intersection(json.loads(p["job_groups"])):
                    raise HTTPException(403, "You may not use an assigned poller for jobs.")
                if ready and (not job_worker.CONTRACT or not p["job_fresh"] or p["job_contract"] != job_worker.CONTRACT):
                    raise HTTPException(409, f"Jobs unavailable on {p['name']}. Check pairing and upgrade the poller.")
                pollers[pid] = p
            p = pollers[pid]
            if not set(refs).issubset(json.loads(p["job_secrets"])):
                raise HTTPException(403, jobs.SECRET_UNAVAILABLE)
            generation, site = p["job_generation"], p["name"]
        elif ready and not local_checked:
            if not await job_worker.available():
                raise HTTPException(409, "Central lacks the isolated job worker required for this selection.")
            local_checked = True
        target = {"id": hid, "hostname": host["hostname"], "ip_address": address, "port": pin["port"],
                  "device_type": host["device_type"], "fingerprint": pin["fingerprint"]}
        targets.append({**target, "group": host["group_id"], "poller": pid, "generation": generation,
                        "site": site, "secrets": refs,
                        "unknown_job": uncertain.get(hid)})
        if release == hid:
            commands, values = await resolve_secret_bodies([lines], user=(role, memberships), allowed_ids=set(refs))
            login = device_login(cred)
            if len(json.dumps(commands).encode()) > 262144:
                raise HTTPException(422, "The expanded template is too large.")
            payload = {"target": target, "commands": commands[0], "login": login, "mask": sorted(values),
                       "dry_run": checked.dry_run,
                       "relaxed_matching": checked.parameters.get("relaxed_matching", False),
                       "contract": job_worker.CONTRACT}
            if not login["username"] or not login["password"]:
                raise HTTPException(422, "The job needs a username and password.")
            try:
                job_worker.masking_values(payload)
            except ValueError:
                raise HTTPException(422, "The job needs sign-in and secret values of at least four characters.") from None
    # Freeze the host IDs. Group membership is checked per target, but deleting
    # any one group must not erase the other devices' attempts and leases.
    job = {"playbook_id": task["id"], "inventory_group_id": None,
           "credential_id": body.credential_id, "template_id": body.template_id, "dry_run": checked.dry_run,
           "launched_by": user["username"], "priority": checked.priority, "depends_on": body.depends_on,
           "host_ids": ids, "parameters": checked.parameters, "approval_required": jobs.playbook_requires_approval(task),
           "template_sha256": db.template_text_digest(tpl, variants)}
    return {"user_id": user_id, "contract": job_worker.CONTRACT, "task": task["name"], "template": tpl["name"],
            "credential": cred["name"], "targets": targets, "job": job}, payload


def review_plan(plan: dict) -> dict:
    """Only the destinations and labels the operator is asked to confirm."""
    return {"task": plan["task"], "template": plan["template"], "credential": plan["credential"],
            "targets": [{k: h[k] for k in ("id", "hostname", "ip_address", "port", "site", "unknown_job")}
                        for h in plan["targets"]]}


async def launch(body, request: Request, confirmation: str | None = None, inspected: bool = False) -> dict:
    from netcontrol.routes import jobs

    session = request_session(request)
    if not session or session.get("auth_mode") == "token" or isinstance(request, MappedUserRequest):
        raise HTTPException(403, "Sign in to launch an assigned-poller job.")
    plan, _ = await _plan(body, session["user_id"], ready=True)
    if confirmation is None:
        ticket = _preview.dumps([_digest(plan), secrets.token_hex(24)])
        return {"confirmation": ticket, "plan": review_plan(plan)}
    try:
        digest, nonce = _preview.loads(confirmation, max_age=120)
    except BadSignature:
        raise HTTPException(409, "Preview expired. Review the plan again.") from None
    if digest != _digest(plan):
        raise HTTPException(409, "The plan changed. Review it again.")
    if not inspected and any(h["unknown_job"] for h in plan["targets"]):
        raise HTTPException(409, "Check the devices with an unknown outcome before retrying.")
    job_id = await db.create_remote_job(plan, nonce)
    if not job_id:
        raise HTTPException(409, "This preview has already been used.")
    await _audit("jobs", "job.launch", user=session["user"], detail=f"assigned pollers job {job_id}",
                 correlation_id=_corr_id(request))
    if not plan["job"]["approval_required"]:
        jobs.supervise_task(asyncio.ensure_future(jobs.kick_job_queue()), "assigned job queue")
    return {"job_id": job_id, "status": jobs.launch_status(plan["job"]["approval_required"])}


async def revalidate(parent: dict, release: int | None = None) -> dict:
    from netcontrol.routes.jobs import JobLaunch

    plan = json.loads(parent["remote_plan"])
    job = plan["job"]
    body = JobLaunch(**{k: job[k] for k in ("playbook_id", "host_ids", "credential_id", "template_id",
                                           "priority", "depends_on", "dry_run", "parameters")})
    current, payload = await _plan(body, plan["user_id"], ready=parent["status"] != "running",
                                   release=release, job_id=parent["id"])
    if current != plan or parent["launched_by"] != job["launched_by"]:
        raise HTTPException(409, "The approved plan changed. Review the job again.")
    return payload


async def exchange(peer: dict, action: str, attempt: str, *, free: bool = False, local_job: int = 0,
                   sequence: int = 0, codes=()) -> dict:
    from netcontrol.routes.jobs import _JobOutputScrubber, queue_is_draining

    if action == "pull":
        offer = await db.remote_job_offer(peer, _epoch, job_worker.CONTRACT, free and not queue_is_draining(),
                                          local_job=local_job)
        return {"attempt": offer}
    epoch = _epoch
    row = await db.remote_job_attempt(peer, attempt, epoch)
    if not row:
        raise LookupError
    jid = row["job_id"]
    parent = None
    versions = None
    payload: dict = {}
    if action in ("claim", "renew"):
        parent = await db.get_job(jid)
        expected = "offered" if action == "claim" else "issued"
        if (not parent or parent["status"] != "running" or parent["cancelled_at"] or row["state"] != expected
                or (action == "claim" and queue_is_draining())):
            return {"lease": 0}
        try:
            if action == "claim":
                plan = json.loads(parent["remote_plan"])
                target = next(h for h in plan["targets"] if h["id"] == row["host_id"])
                versions = await db.job_input_versions(plan, target)
                if any(not h["poller"] for h in plan["targets"]) and not await job_worker.available():
                    raise ValueError("Central worker unavailable")
            payload = await revalidate(parent, row["host_id"] if action == "claim" else None)
        except Exception:
            await db.settle_remote_job(jid, epoch, fence=True)
            return {"lease": 0}
    async def validate(locked: dict) -> bool:
        # No external secret resolution here. Nested db reads reuse the
        # transaction holding the policy, host, parent and attempt locks.
        if not parent or parent["remote_plan"] != locked["remote_plan"] or queue_is_draining():
            return False
        try:
            with authz_cache.uncached():
                await revalidate(locked)
            return True
        except HTTPException:
            return False

    if epoch != _epoch:
        raise LookupError
    if action == "claim" and jid not in _outputs:
        _outputs[jid] = _Output(jid)
    output = _outputs.get(jid)
    if action == "renew":
        if not output or attempt not in output.streams:
            return {"lease": 0}
        lease = await db.remote_job_transition(peer, attempt, epoch, jid, action)
    elif output is None:
        # Only a duplicate receipt can outlive the in-memory dispatcher.
        if row["receipt"] != action:
            raise LookupError
        lease = await db.remote_job_transition(peer, attempt, epoch, jid, action, sequence=sequence)
    else:
        # Serialize the checkpoint with the DB commit, not the network send.
        # A failed insert leaves both the sequence and the held prefix unchanged.
        async with output.lock:
            stream = copy(output.streams.get(attempt))
            if action == "claim":
                values = job_worker.masking_values(payload)
                stream = LineScrubber(values)
                combined = output.values | values
                parent_mask = (_JobOutputScrubber(jid, combined) if combined != output.values else output.parent)
            elif stream is None and action == "progress":
                raise LookupError

            def mask(frame):
                if stream is None:
                    raise LookupError
                if isinstance(frame, dict):
                    lines = stream.line(frame["level"], frame["message"])
                elif frame in job_worker.PROGRESS:
                    lines = stream.stage(frame)
                else:
                    lines = stream.finish(complete=frame == "success", gap=frame == "gap")
                return [line if isinstance(line, str) else (line[0], output.parent.scrub_complete(line[1]))
                        for line in lines]

            lease = await db.remote_job_transition(peer, attempt, epoch, jid, action, validate=validate,
                                                   versions=versions, sequence=sequence, codes=codes, mask=mask)
            if lease is not None:
                if action == "claim":
                    output.values, output.parent = combined, parent_mask
                if action in ("claim", "progress") and stream is not None:
                    output.streams[attempt] = stream
                elif lease == 0:
                    output.streams.pop(attempt, None)
    if lease is None:
        if action == "renew":
            return {"lease": 0}
        raise LookupError
    if action == "claim" and parent is not None:
        return {"payload": payload}
    if action == "progress":
        if lease < 0:
            return {"stop": True, "ack": -lease - 1, "next": -lease}
        return {"ack": lease, "next": lease + 1}
    if lease < 0:
        return {"stop": True}
    return {"lease": lease}


async def cancel(job_id: int, user: str) -> str | None:
    return await db.settle_remote_job(job_id, _epoch, cancel=user)


async def fence(job_id: int) -> None:
    await db.settle_remote_job(job_id, _epoch, fence=True)


async def start(parent: dict) -> bool:
    from netcontrol.routes import jobs

    jid = parent["id"]
    try:
        await revalidate(parent)
    except Exception:
        await db.settle_remote_job(jid, _epoch, fence=True)
        await jobs._complete_job_stream(jid, "failed")
        return True
    try:
        admitted = await db.admit_remote_job(jid, _epoch)
    except ValueError:
        await fence(jid)
        await jobs._complete_job_stream(jid, "failed")
        return True
    if not await jobs._announce_job_start(jid, admitted):
        return False
    task = asyncio.create_task(_watch(parent, _epoch))
    return await jobs.track_job(jid, task)


async def _watch(parent: dict, epoch: int) -> None:
    """The parent owns one queue slot. Sweep even if the agent never calls again."""
    from netcontrol.routes import jobs

    jid = parent["id"]
    local = any(not h["poller"] for h in json.loads(parent["remote_plan"])["targets"])
    worker: asyncio.Task | None = None

    async def send(action: str, attempt: str, **updates) -> dict:
        return await exchange(_local, action, attempt, local_job=jid, free=True, **updates)

    try:
        while True:
            try:
                status = await db.settle_remote_job(jid, epoch)
                if not status:
                    return
                if status not in ("running", "cancelling"):
                    break
                if local and status == "running" and (not worker or worker.done()):
                    if worker:
                        await asyncio.gather(worker, return_exceptions=True)
                        worker = None
                    offer = await send("pull", "")
                    if offer["attempt"]:
                        worker = asyncio.create_task(supervise(offer["attempt"], send))
            except Exception:
                LOGGER.warning("Job %d: could not synchronize attempts; retrying", jid)
            await asyncio.sleep(1)
        await jobs._complete_job_stream(jid, status)
        if not parent["dry_run"]:
            ids = [r["host_id"] for r in await db.remote_job_results(jid) if r["state"] == "success"]
            hosts = await db.get_hosts_by_ids(ids)
            central, _ = await split_remote_targets([(h, None, {}) for h in hosts], queue_poll_now=True)
            if central:
                jobs.supervise_task(asyncio.create_task(jobs._reprobe_hosts_after_job(
                    [h for h, _, _ in central], {}, False)), "job SNMP re-probe")
    finally:
        if epoch == _epoch:
            _outputs.pop(jid, None)
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
