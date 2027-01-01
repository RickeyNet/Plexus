"""The engine that moves a workflow run from step to step.

Design: ``docs/superpowers/specs/2026-12-30-workflows-design.md`` ("The
engine", "From a job's end to a step's result", "A held run",
"Cancelling", "The time limit", "A server restart in the middle", "Two
servers").

Every server runs ``workflow_loop``: a pass at start and every
``PASS_SECONDS``, sooner when a job ends or a person acts on a run on this
server. Nothing in memory says what a run should do next; the database
does. For one run, ``advance_run``:

* **Reads and prepares, outside any transaction.** It reads the run, its
  ``state_rev``, its steps and their jobs and works out everything the
  decision will store (``_decide``): the steps whose job has ended, the
  approval steps past their deadline, the steps
  ``workflow_graph.evaluate`` skips and the ones it starts. Each job step
  about to start is checked as the run's starter is **now** (``_prepare``:
  the account, its rights, the credential stored with the run, the stored
  hosts, the inputs, the instruction text, the maintenance windows). This
  stores nothing and sends nothing to a device, so two servers may both do
  it.
* **Decides, in one transaction** (``db.apply_workflow_run_plan``) on the
  run's locked row. A locked row or another ``state_rev`` stores nothing:
  another server, or a person, has the run, and a later pass looks again. A
  step's job is inserted in that transaction and its id stored on the step,
  so a step never has two jobs and a job is never made for a decision that
  was not kept.
* **After the commit** announces the new jobs, cancels the jobs a cancel or
  the time limit ends, and kicks the job queue.

A server that stops before the commit has stored nothing; one that stops
after it leaves a queued job that the next pass on any server finds. A step
that ended is never judged again: ``evaluate`` reads results, and a result
is stored once.

A step whose launch check refuses it is ``blocked``; one whose job a server
restart ended, or whose job row is gone, is ``interrupted``. Neither fires
a link: the run is ``held`` and starts nothing until a person chooses
(``db.resolve_workflow_step``) or cancels. A cancelled or denied job
cancels the whole run. After a cancel or the run's deadline no link fires.

A job step's stored outputs are what later steps may read: the built-in
ones, the values its task declared (``jobs.outputs_json``, never a secret:
``netcontrol.routes.jobs.job_outputs``) and the ids of the devices it
finished and failed on. A value fills one task input and is checked as a
typed input is (``plan_launch``). A device list only narrows a later step
to the devices of its own that are in the list (``_step_hosts``); a step
left with none is skipped, and one whose list is not known is ``blocked``.

An approval step waits in ``awaiting_approval`` with a stored deadline. A
person's answer (``db.decide_workflow_approval``, from
``netcontrol.routes.workflow_runs``) ends it ``success`` or ``failed``
under the run's lock; a pass ends one nobody answered as ``failed``
(``timed_out``). Either ``failed`` fires its ``failure`` links: a "no" is
part of the graph, unlike a denied job. Each pass also queues the notice
that a step waits (``netcontrol.workflow_notices``).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import routes.database as db
from fastapi import HTTPException

from netcontrol import job_schedule_guard, workflow_notices
from netcontrol.job_schedule_guard import _instant
from netcontrol.routes import jobs
from netcontrol.routes.shared import (
    MappedUserRequest,
    _audit,
    caller_features,
    credential_session,
    require_credential_access,
)
from netcontrol.schedule_wake import WORKFLOW_ENGINE_WAKE
from netcontrol.telemetry import configure_logging, increment_metric
from netcontrol.workflow_graph import (
    DEFAULT_TIMEOUT_MINUTES,
    DEVICE_LISTS,
    FORMAT,
    JOB_STEP_OUTPUTS,
    RESULTS,
    evaluate,
)

LOGGER = configure_logging("plexus.workflows")

__all__ = [
    "BLOCK_REASONS",
    "PASS_SECONDS",
    "advance_run",
    "step_spec",
    "workflow_loop",
    "workflow_pass",
]

# How often each server looks at the runs that have not ended.
PASS_SECONDS = 15.0
# How many runs one pass looks at; the rest wait for the next.
BATCH = 50
_WRITE_FEATURE = "jobs.write"
_SYSTEM = "Plexus"

# Why a step is held (``workflow_run_steps.reason``), in words for a person.
BLOCK_REASONS = {
    "owner_deleted": "The account that started this run no longer exists.",
    "owner_disabled": "The account that started this run is disabled.",
    "owner_sign_in_unused": "The account that started this run belongs to a sign-in that is not in use.",
    "owner_password_change": "The account that started this run must change its password first.",
    "right_lost": "The person who started this run may no longer launch this job.",
    "spec_missing": "The run holds no copy of what this step launches.",
    "hosts_missing": "A host this step was started for no longer exists.",
    "credential_deleted": "The credential chosen for this step was deleted.",
    "credential_unavailable": "The credential chosen for this step can no longer be used by the person who started the run.",
    "input_invalid": "A value passed to this step does not fit the input it is for, or a required input has no value.",
    "instructions_changed": "The instruction set of this step was changed after the run started.",
    "maintenance_window": "A maintenance window blocks changes to this step's devices now.",
    "devices_unknown": (
        "This step runs only on devices an earlier step finished or failed on, "
        "and that step's job did not say which devices those were."
    ),
    "no_devices": "None of this step's devices is in the list it takes from an earlier step, so it did not run.",
    "launch_check_failed": "The launch check refused this step.",
    "not_started": "The job queue refused to start this step's job. The job's log says why.",
    "server_restart": "A server restart ended this step's job. Check the devices before you choose.",
    "job_gone": "The job of this step no longer exists, so how it ended is not known.",
}

_HELD = db.WORKFLOW_STEP_HELD_STATES
_JOB_NOT_STARTED = (db.JOB_PENDING_APPROVAL, "queued")


def step_spec(saved_job: dict, *, dry_run: bool, priority: int, template_sha256: str | None) -> dict:
    """What a run keeps of a job step's saved job when it starts
    (``workflow_run_steps.spec_json``), so an edit or a delete of the saved
    job changes no run that exists. The hosts and the credential are kept
    beside it, in columns of their own."""
    return {
        "saved_job_id": int(saved_job["id"]),
        "saved_job_name": str(saved_job.get("name") or ""),
        "playbook_id": int(saved_job["playbook_id"]),
        "ansible_environment_id": saved_job.get("ansible_environment_id"),
        "commit": not dry_run,
        "template_id": saved_job.get("template_id"),
        "template_sha256": template_sha256,
        "parameters": saved_job.get("parameters") or {},
        "priority": int(priority),
        "inventory_group_id": saved_job.get("inventory_group_id"),
        "dynamic_group_id": saved_job.get("dynamic_group_id"),
    }


def _iso(instant: datetime) -> str:
    return instant.isoformat()


def _job_outputs(job: dict) -> dict:
    """What the job handed on (``jobs.outputs_json``) as step outputs: the
    task's declared values, never under a built-in name, and the device
    lists when the job named its devices. Empty for a job that stored none
    (it ended before the column existed, or no runner reported its end)."""
    raw = job.get("outputs_json")
    try:
        stored = json.loads(raw) if isinstance(raw, str) and raw else {}
    except ValueError:
        stored = {}
    if not isinstance(stored, dict):
        return {}
    reserved = set(JOB_STEP_OUTPUTS) | set(DEVICE_LISTS.values())
    values = stored.get("values")
    if not isinstance(values, dict):
        values = {}
    out: dict = {
        str(name): value
        for name, value in values.items()
        if name not in reserved and isinstance(value, (str, int, bool))
    }
    for name in DEVICE_LISTS.values():
        ids = stored.get(name)
        if isinstance(ids, list) and all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            out[name] = ids
    return out


def _closing(graph_step: dict, job: dict | None, now: str) -> dict | None:
    """What a step that waits for ``job`` becomes now that the job has
    ended or is gone (``None``): the columns to set. ``None`` while the job
    has not ended. The table "From a job's end to a step's result"."""
    if job is None:
        return {"state": "interrupted", "reason": "job_gone"}
    status = str(job.get("status") or "")
    if status not in db.JOB_FINISHED_STATUSES:
        return None
    ended = True
    if status == "success":
        state, reason = "success", ""
    elif status == "partial":
        state, reason = ("success" if graph_step.get("partial_ok") else "failed"), "partial"
    elif status == "failed":
        end_reason = str(job.get("end_reason") or "")
        if end_reason == db.JOB_END_NOT_STARTED:
            state, reason, ended = "blocked", "not_started", False
        elif end_reason == db.JOB_END_INTERRUPTED:
            state, reason, ended = "interrupted", "server_restart", False
        else:
            state, reason = "failed", ""
    else:
        # Cancelled or denied: a person said stop.
        state, reason = "cancelled", f"job_{status}"
    counts = {name: int(job.get(name) or 0) for name in ("hosts_ok", "hosts_failed", "hosts_skipped")}
    change = {
        "state": state,
        "reason": reason,
        "job_status": status,
        **counts,
        "outputs_json": json.dumps({**_job_outputs(job), "status": status, "job_id": int(job["id"]), **counts}),
    }
    if ended:
        change["finished_at"] = str(job.get("finished_at") or now)
    return change


@dataclass
class _Decision:
    """What one pass will store for a run, worked out from what was read."""

    # Step key -> {"expect": the state read, "set": columns, "job": job fields or None}.
    changes: dict[str, dict] = field(default_factory=dict)
    # Every step's state and outputs as they will be after ``changes``.
    states: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, dict] = field(default_factory=dict)
    # The job steps to check and launch.
    launch: list[str] = field(default_factory=list)
    # Why nothing more starts: ``cancelled`` (a person cancelled the run),
    # ``job_cancelled`` (a person cancelled or denied one of its jobs),
    # ``time_limit``, or ``""``.
    stop: str = ""
    cancelled_by: str = ""
    # The jobs to cancel after the commit.
    cancel_jobs: list[int] = field(default_factory=list)

    def change(self, key: str, expect: str, **columns) -> None:
        self.changes[key] = {"expect": expect, "set": columns, "job": None}
        self.states[key] = columns["state"]


def _decide(run: dict, steps: list[dict], step_jobs: dict[int, dict], now: datetime) -> _Decision:
    """Everything a pass will store for ``run`` but the launches, which
    ``advance_run`` checks first. Pure: it reads only its arguments, so two
    servers that read the same rows reach the same answer."""
    graph = run.get("graph") or {}
    graph_steps = {step["key"]: step for step in graph.get("steps") or []}
    rows = {row["step_key"]: row for row in steps if row["step_key"] in graph_steps}
    stamp = _iso(now)
    decision = _Decision(
        states={key: row["state"] for key, row in rows.items()},
        outputs={key: row.get("outputs") or {} for key, row in rows.items()},
        stop=str(run.get("reason") or "cancelled") if run.get("state") == "cancelling" else "",
    )
    live: dict[str, dict] = {}
    for key, row in rows.items():
        if row["state"] == "queued":
            job = step_jobs.get(int(row["job_id"])) if row.get("job_id") is not None else None
            closing = _closing(graph_steps[key], job, stamp)
            if closing is None:
                live[key] = job or {}
                continue
            decision.change(key, "queued", **closing)
            decision.outputs[key] = json.loads(closing["outputs_json"]) if "outputs_json" in closing else {}
            if closing["state"] == "cancelled" and not decision.stop:
                decision.stop = "job_cancelled"
                decision.cancelled_by = str((job or {}).get("cancelled_by") or (job or {}).get("approved_by") or "")
        elif row["state"] == "awaiting_approval":
            deadline = _instant(row.get("deadline_utc"))
            if deadline is not None and now >= deadline:
                decision.change(
                    key,
                    "awaiting_approval",
                    state="failed",
                    reason="timed_out",
                    outputs_json=json.dumps({"status": "timed_out"}),
                    finished_at=stamp,
                )
                decision.outputs[key] = {"status": "timed_out"}

    run_deadline = _instant(run.get("deadline_utc"))
    if not decision.stop and run_deadline is not None and now >= run_deadline:
        decision.stop = "time_limit"
    if decision.stop:
        # No link fires after a cancel or the deadline: what has not started never does.
        for key, row in rows.items():
            if decision.states[key] in ("waiting", "awaiting_approval"):
                decision.change(key, row["state"], state="cancelled", reason=decision.stop, finished_at=stamp)
        for job in live.values():
            # Past the time limit a job that already runs goes on to its end.
            if job.get("id") is not None and (decision.stop != "time_limit" or job.get("status") in _JOB_NOT_STARTED):
                decision.cancel_jobs.append(int(job["id"]))
        return decision

    verdict = evaluate(graph, {key: state for key, state in decision.states.items() if state in RESULTS})
    for key in verdict["skip"]:
        if decision.states.get(key) == "waiting":
            decision.change(key, "waiting", state="skipped", finished_at=stamp)
    if any(state in _HELD for state in decision.states.values()):
        # A held run starts nothing until a person chooses.
        return decision
    for key in verdict["start"]:
        if decision.states.get(key) != "waiting":
            continue
        if rows[key].get("kind") == "approval":
            minutes = int(graph_steps[key].get("timeout_minutes") or DEFAULT_TIMEOUT_MINUTES)
            decision.change(
                key,
                "waiting",
                state="awaiting_approval",
                deadline_utc=_iso(now + timedelta(minutes=minutes)),
                started_at=stamp,
            )
        else:
            decision.launch.append(key)
    return decision


def _run_target(decision: _Decision) -> dict:
    """The run's state and reason once ``decision`` is stored."""
    states = decision.states.values()
    if decision.stop:
        if any(state == "queued" for state in states):
            target = {"state": "cancelling", "reason": decision.stop}
        else:
            target = {"state": "failed" if decision.stop == "time_limit" else "cancelled", "reason": decision.stop}
        if decision.cancelled_by:
            target["cancelled_by"] = decision.cancelled_by
        return target
    if any(state in _HELD for state in states):
        return {"state": "held", "reason": ""}
    if all(state in RESULTS for state in states):
        return {"state": "failed" if "failed" in states else "success", "reason": ""}
    return {"state": "running", "reason": ""}


def _bound_values(graph_step: dict, run_inputs: dict, decision: _Decision) -> dict:
    """The values the step's bindings give its job: one value into one
    input, unchanged. A binding whose source has no value (an input left
    out, a step that was skipped) gives nothing, and the saved job's stored
    value is used."""
    values: dict = {}
    for name, binding in (graph_step.get("inputs") or {}).items():
        if not isinstance(binding, dict):
            continue
        if binding.get("from") == "input":
            if binding.get("name") in run_inputs:
                values[name] = run_inputs[binding["name"]]
        elif binding.get("from") == "step" and decision.states.get(str(binding.get("step"))) in ("success", "failed"):
            source = decision.outputs.get(str(binding.get("step"))) or {}
            # A list of devices is never a value.
            if binding.get("output") in source and binding.get("output") not in DEVICE_LISTS.values():
                values[name] = source[binding["output"]]
    return values


def _step_hosts(graph_step: dict, row: dict, decision: _Decision) -> tuple[str, list[int]]:
    """The hosts a job step runs on now: ``("", ids)``, else a reason code.

    Without ``devices`` these are the hosts stored for the step at the
    start. With it, those of them the named step finished (``ok``) or failed
    (``failed``) on: the list only narrows, it never adds a host. A step
    that was skipped ran on no device, so its lists are empty. ``no_devices``:
    nothing is left to run on. ``devices_unknown``: the named step's job did
    not say which devices they were; running on every device instead would
    reach the ones the list was meant to leave out."""
    stored = [int(h) for h in row.get("host_ids") or []]
    devices = graph_step.get("devices")
    if not isinstance(devices, dict):
        return "", stored
    source = str(devices.get("step"))
    if decision.states.get(source) == "skipped":
        return "no_devices", []
    listed = (decision.outputs.get(source) or {}).get(DEVICE_LISTS.get(str(devices.get("list")), ""))
    if decision.states.get(source) not in ("success", "failed") or not isinstance(listed, list):
        return "devices_unknown", []
    wanted = {int(h) for h in listed}
    hosts = [h for h in stored if h in wanted]
    return ("", hosts) if hosts else ("no_devices", [])


async def _prepare(run: dict, row: dict, values: dict, now: datetime) -> tuple[str, dict | None]:
    """Check the launch of a job step from the run's own copy, as the run's
    starter is now: ``("", job)`` with the keywords of
    ``db.insert_job_row``, else a fixed reason code of ``BLOCK_REASONS``.
    Stores nothing and sends nothing to a device."""
    code, user = await job_schedule_guard.owner_refusal(run.get("started_by_id"))
    if code or user is None:
        return code or "owner_deleted", None
    # The starter by id, as an in-process identity: never "no session",
    # which the launch checks read as the server API token.
    request = MappedUserRequest(user)
    features = await caller_features(request)
    if features is not None and _WRITE_FEATURE not in features:
        return "right_lost", None
    spec = row.get("spec") or {}
    if not spec.get("playbook_id"):
        return "spec_missing", None
    host_ids = [int(h) for h in row.get("host_ids") or []]
    # Never a run on fewer hosts than were stored at the start.
    if not host_ids or len(await db.get_hosts_by_ids(host_ids)) != len(set(host_ids)):
        return "hosts_missing", None
    credential_id = row.get("credential_id")
    if credential_id is None:
        return "credential_deleted", None
    try:
        await require_credential_access(int(credential_id), session=credential_session(request))
    except HTTPException:
        return "credential_unavailable", None
    try:
        launch = jobs.JobLaunch(
            playbook_id=int(spec["playbook_id"]),
            ansible_environment_id=spec.get("ansible_environment_id"),
            host_ids=host_ids,
            credential_id=int(credential_id),
            template_id=spec.get("template_id"),
            priority=int(spec.get("priority") or 0),
            inputs={**(spec.get("parameters") or {}), **values},
            commit=bool(spec.get("commit")),
        )
        plan = await jobs.plan_launch(launch, request)
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise
        if exc.status_code == 403:
            return "right_lost", None
        return ("input_invalid" if exc.status_code == 422 else "launch_check_failed"), None
    except ValueError:
        return "launch_check_failed", None
    if set(plan.target_host_ids) != set(host_ids):
        return "hosts_missing", None
    if await db.get_template_digest(spec.get("template_id")) != spec.get("template_sha256"):
        return "instructions_changed", None
    if not plan.dry_run and await job_schedule_guard.window_block(plan.target_group_ids, now):
        return "maintenance_window", None
    saved_job_id = spec.get("saved_job_id")
    if saved_job_id is not None and await db.get_saved_job(int(saved_job_id)) is None:
        # Deleted since the start: the job runs from the run's copy and names none.
        saved_job_id = None
    destinations = spec.get("destinations")
    if destinations and not destinations.get("central_only"):
        # Keep the reviewed sites, environment and keys. The queue verifies
        # the reduced plan again before admission and on every release.
        selected = set(host_ids)
        targets = [h for h in destinations["targets"] if h["id"] in selected]
        if {h["id"] for h in targets} != selected:
            return "hosts_missing", None
        job = {**destinations["job"], "host_ids": sorted(selected), "parameters": plan.parameters}
        if (job["credential_id"] != credential_id or job["launched_by"] != user["username"]
                or job["template_sha256"] != spec.get("template_sha256")):
            return "launch_check_failed", None
        return "", {**job, "saved_job_id": saved_job_id,
                    "remote_plan": {**destinations, "targets": targets, "job": job}}
    return "", {
        "playbook_id": int(spec["playbook_id"]),
        "ansible_environment_id": plan.ansible_environment_id,
        "inventory_group_id": plan.inventory_group_id,
        "credential_id": int(credential_id),
        "template_id": spec.get("template_id"),
        "dry_run": plan.dry_run,
        "launched_by": str(user["username"]),
        "priority": plan.priority,
        "host_ids": list(plan.target_host_ids),
        "parameters": plan.parameters,
        "approval_required": jobs.playbook_requires_approval(plan.playbook),
        "saved_job_id": saved_job_id,
        # The text as it was when the run started: the queue refuses a job
        # whose instruction set changed after that.
        "template_sha256": spec.get("template_sha256"),
    }


async def _after_commit(run: dict, graph_steps: dict[str, dict], decision: _Decision, result: dict) -> None:
    """Announce the jobs the decision made, cancel the ones it ends and
    record a run that closed. Only after the commit: nothing is announced
    for a job that may not exist. A failure here is logged; the jobs and
    the run are stored, and the next pass cancels and kicks again."""
    run_id = int(run["id"])
    for key, job_id in (result.get("jobs") or {}).items():
        try:
            await db.announce_job_created(int(job_id))
            await db.add_job_event(
                int(job_id),
                "info",
                f"Step '{graph_steps.get(key, {}).get('name') or key}' of run {run_id} "
                f"of workflow '{run.get('workflow_name')}'",
            )
            saved_job_id = (decision.changes[key].get("job") or {}).get("saved_job_id")
            if saved_job_id is not None:
                await db.mark_saved_job_launched(int(saved_job_id))
        except Exception as exc:
            LOGGER.warning("workflow run %s: job %s was made but not announced: %s", run_id, job_id, type(exc).__name__)
    who = decision.cancelled_by or str(run.get("cancelled_by") or "") or _SYSTEM
    for job_id in decision.cancel_jobs:
        try:
            if await jobs._cancel_job(job_id, who):
                await db.add_job_event(
                    job_id,
                    "warning",
                    "Cancelled with its workflow run: "
                    + ("the run's time limit passed." if decision.stop == "time_limit" else "the run was cancelled."),
                )
        except Exception as exc:
            LOGGER.warning("workflow run %s: job %s could not be cancelled: %s", run_id, job_id, type(exc).__name__)
    if result.get("jobs"):
        await jobs.kick_job_queue()
    if result.get("state") not in db.WORKFLOW_RUN_OPEN_STATES:
        increment_metric(f"jobs.workflow_run.{result['state']}")
        await _audit(
            "jobs",
            "workflow_run.end",
            user=str(run.get("started_by") or ""),
            detail=(
                f"run {run_id} of workflow {run.get('workflow_id')} ended {result['state']}"
                + (f" reason={result['reason']}" if result.get("reason") else "")
            ),
        )


async def advance_run(run_id: int) -> dict | None:
    """Move one run on as far as it can go now. The stored decision
    (``db.apply_workflow_run_plan``'s answer), or ``None`` when there was
    nothing to look at: the run has ended, was started by a newer Plexus
    (a ``format`` this server does not know is left untouched), is held by
    another server or a person's action, or moved on while this pass
    prepared."""
    run = await db.get_workflow_run(run_id)
    if run is None or run.get("state") not in db.WORKFLOW_RUN_OPEN_STATES:
        return None
    graph = run.get("graph") or {}
    if graph.get("format") != FORMAT:
        return None
    steps = await db.get_workflow_run_steps(run_id)
    step_jobs = await db.get_workflow_step_jobs(run_id)
    now = await db.database_utc_now()
    decision = _decide(run, steps, step_jobs, now)
    graph_steps = {step["key"]: step for step in graph.get("steps") or []}
    rows = {row["step_key"]: row for row in steps}
    for key in decision.launch:
        refusal, hosts = _step_hosts(graph_steps[key], rows[key], decision)
        if refusal == "no_devices":
            # Nothing to run on is not a failure and not a person's to resolve.
            decision.change(key, "waiting", state="skipped", reason=refusal, finished_at=_iso(now))
            continue
        if refusal:
            decision.change(key, "waiting", state="blocked", reason=refusal)
            continue
        values = _bound_values(graph_steps[key], run.get("inputs") or {}, decision)
        code, job = await _prepare(run, {**rows[key], "host_ids": hosts}, values, now)
        if job is None:
            decision.change(key, "waiting", state="blocked", reason=code)
        else:
            decision.change(key, "waiting", state="queued", reason="", started_at=_iso(now))
            decision.changes[key]["job"] = job
    plan = {"steps": decision.changes, "run": _run_target(decision)}
    result = await db.apply_workflow_run_plan(run_id, int(run["state_rev"]), plan)
    if result.get("result") != "applied":
        LOGGER.debug("workflow run %s: %s; left for a later pass", run_id, result.get("result"))
        return None
    await _after_commit(run, graph_steps, decision, result)
    return result


async def workflow_pass() -> list[dict]:
    """One pass: move on every run that has not ended (at most ``BATCH``,
    longest untouched first) and kick the job queue while a job of a run is
    queued. Returns what was stored for the runs that changed. A run that
    fails is logged and left for the next pass; the others still move."""
    advanced: list[dict] = []
    for run_id in await db.list_open_workflow_run_ids(BATCH):
        if jobs.queue_is_draining():
            break
        try:
            result = await advance_run(run_id)
        except Exception:
            LOGGER.exception("workflow run %s could not be moved on; trying again next pass", run_id)
            increment_metric("jobs.workflow_run.pass_failed")
            continue
        if result is not None and result.get("changed"):
            advanced.append({"run_id": run_id, **result})
    # Not only after a new job: one that is queued because its kick was lost
    # with a server, or that was approved on another, is found here.
    if not jobs.queue_is_draining() and await db.has_queued_scheduled_job():
        await jobs.kick_job_queue()
    if not jobs.queue_is_draining():
        try:
            await workflow_notices.approval_notice_pass()
        except Exception:
            LOGGER.exception("workflows: the approval notices could not be queued; trying again next pass")
        try:
            await workflow_notices.run_notice_pass()
        except Exception:
            # The runs stay unsettled: the next pass queues their notices.
            LOGGER.exception("workflows: the notices of ended runs could not be queued; trying again next pass")
    return advanced


async def workflow_loop() -> None:
    """Run ``workflow_pass`` at start and every ``PASS_SECONDS``, sooner
    when a job ends or a person acts on a run on this server
    (``schedule_wake.WORKFLOW_ENGINE_WAKE``)."""
    wake = WORKFLOW_ENGINE_WAKE.new()
    while True:
        try:
            await workflow_pass()
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("workflows: the pass failed; trying again")
        try:
            await asyncio.wait_for(wake.wait(), timeout=PASS_SECONDS)
        except TimeoutError:
            pass
        wake.clear()
