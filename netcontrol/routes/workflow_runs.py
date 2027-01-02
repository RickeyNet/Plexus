"""Runs of a workflow: start one, read it, cancel it, choose on a held step
and approve or deny an approval step.

Endpoints (feature ``jobs``; ``GET`` needs ``jobs``, the rest ``jobs.write``):

    POST /api/workflows/{id}/start                     start a run of the workflow
    GET  /api/workflow-runs                            the runs the caller may see
    GET  /api/workflow-runs/{id}                       one, with its steps
    POST /api/workflow-runs/{id}/cancel                cancel it (its starter or an admin)
    POST /api/workflow-runs/{id}/steps/{key}/resolve   choose on a held step (its starter or an admin)
    POST /api/workflow-runs/{id}/steps/{key}/rerun     run a failed run again from a failed step (the same)
    GET  /api/workflow-runs/approvals                  the approval steps the caller may decide

``approvals_router`` (feature ``jobs`` to reach it, ``jobs.approve`` checked
in the handler, as for a job's approval):

    POST /api/workflow-runs/{id}/steps/{key}/approve   approve an approval step that waits
    POST /api/workflow-runs/{id}/steps/{key}/deny      deny it

A start is checked whole for the caller before anything is stored: the
version they were shown, the inputs, every step's saved job as a launch of
theirs, a credential of their own for every step and, when a step commits,
their confirmation. The run then keeps its own copy of everything it will
use (``netcontrol.workflow_engine.step_spec``, the hosts each step resolves
to now, the credential ids), stored with the run in one transaction. Nothing
is launched in that transaction: the engine's first pass, called right
after it, launches the first steps, and a server that stops in between
leaves a run the next pass on any server picks up. The server API token
starts no run: it has no user row to run the later steps as.

A run is seen by its starter, by admins and by those who see its workflow,
and only when every host stored with it is in the viewer's scope; anything
else answers the unknown-id 404. Cancel and the hold choices send the
``state_rev`` the page showed and answer 409 with the run as it is when it
has moved on.

A run is also started by a schedule (``netcontrol.job_schedule_dispatch``,
as the schedule's creator) and from chat (``netcontrol.chatops.commands``,
as the Plexus user the chat account is linked to). Both go through
``check_start``, the checks of a start by hand, and the run says which
(``started_via``).

A run that ended ``failed`` on its own can be run again from one of its
failed steps (``db.rerun_workflow_run_from_step``): that step and the steps
behind it wait again, the others keep their results, and the same run goes
on as its starter with the copy it has stored. It is not offered for a run
its time limit or a cancel ended, where steps never got their turn.

An approval step is decided by a second person (``_approval_refusal``): a
signed-in user with ``jobs.approve`` who did not start the run, is in one
of the step's access groups when it names any, and may write to every host
stored with the run. Admins are held to all of it, and the server API token
decides nothing. Someone who may decide a waiting step may read its run.
The answer is stored with who gave it, when and their comment
(``db.decide_workflow_approval``); one that arrives after the step's
deadline, a cancel or another answer gets the 409.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

import netcontrol.routes.state as state
from netcontrol import job_inputs, remote_jobs, workflow_engine, workflow_graph
from netcontrol.approvals import APPROVAL_COMMENT_MAX
from netcontrol.device_model import MAX_ID
from netcontrol.object_scope import ObjectScope, request_scope, scoped
from netcontrol.routes.jobs import JOB_APPROVE_FEATURE, plan_launch
from netcontrol.routes.saved_jobs import (
    SavedJobLaunch,
    _Caller,
    _caller,
    _launch_credential,
    _may_use,
    _stored_launch,
    _visible_saved_jobs,
)
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    caller_features,
    credential_session,
    request_session,
    require_credential_access,
)
from netcontrol.routes.workflows import (
    _describe,
    _inspect,
    _Lookups,
    _lookups,
    _refusal,
    _require_workflow,
    _saved_job_id,
    _step_error,
    _visible_graph,
)
from netcontrol.schedule_wake import WORKFLOW_ENGINE_WAKE
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.workflows")

router = APIRouter()
# Approve and deny: gated by jobs.approve in the handler, which a person may
# hold without jobs.write.
approvals_router = APIRouter()

_RUN_NOT_FOUND = "Workflow run not found"
_ACT_REFUSED = "Only the person who started a workflow run or an admin can do this"
_LIMITS = {
    "review_used": "This destination review has already been used. Review the workflow again.",
    "exclusive": "A run of this workflow has not ended, and it allows one run at a time.",
    "workflow_limit": f"{db.MAX_OPEN_RUNS_PER_WORKFLOW} runs of this workflow have not ended. Wait for one to end.",
    "total_limit": f"{db.MAX_OPEN_RUNS} workflow runs have not ended. Wait for one to end.",
}
# The choices on a held step, by the state the step is held in.
_CHOICES = {"blocked": ["retry", "failed"], "interrupted": ["failed", "succeeded"]}


class WorkflowStart(BaseModel):
    version: int = Field(ge=1)
    confirmation: str | None = Field(default=None, min_length=1, max_length=1024)
    inputs: dict = Field(default_factory=dict)
    # Required when a step commits changes to devices.
    commit_confirmed: bool = False
    # The credential of every job step that names none of its own.
    credential_id: int | None = Field(default=None, ge=1, le=MAX_ID)
    step_credentials: dict[str, int] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid")


class RunAction(BaseModel):
    state_rev: int = Field(ge=0)

    model_config = ConfigDict(extra="forbid")


class StepChoice(RunAction):
    choice: Literal["retry", "failed", "succeeded"]


class StepDecision(RunAction):
    """Approve or deny an approval step, with an optional comment."""

    comment: str = Field(default="", max_length=APPROVAL_COMMENT_MAX)


# ── Who may see a run ────────────────────────────────────────────────────────


def _may_act(run: dict, caller: _Caller) -> bool:
    return caller.admin or (caller.user_id is not None and run.get("started_by_id") == caller.user_id)


async def _may_see(request: Request, run: dict, caller: _Caller, workflows: dict[int, dict | None]) -> bool:
    """Its starter, an admin or someone who sees its workflow, and only
    with every stored host of the run in their read scope."""
    if not _may_act(run, caller):
        workflow_id = run.get("workflow_id")
        if workflow_id is None:
            return False
        if workflow_id not in workflows:
            workflows[workflow_id] = await db.get_workflow(int(workflow_id))
        row = workflows[workflow_id]
        if not row or not _may_use(row, caller):
            return False
    scope = await request_scope(request)
    host_ids = [int(h) for h in run.get("host_ids") or []]
    if scope.unrestricted or not host_ids:
        return True
    hosts = await db.get_hosts_by_ids(host_ids)
    return len(hosts) == len(set(host_ids)) and all(scope.can_read_group(h.get("group_id")) for h in hosts)


# ── Who may decide an approval step ──────────────────────────────────────────


@dataclass(frozen=True)
class _Approver:
    """The caller as someone asked to decide: read once per request."""

    caller: _Caller
    token: bool
    feature: bool
    scope: ObjectScope


async def _approver(request: Request, caller: _Caller) -> _Approver:
    features = await caller_features(request)
    return _Approver(
        caller=caller,
        token=caller.user_id is None or (request_session(request) or {}).get("auth_mode") == "token",
        feature=features is None or JOB_APPROVE_FEATURE in features,
        scope=await request_scope(request),
    )


async def _run_hosts(approver: _Approver, runs: list[dict]) -> dict[int, dict]:
    """The stored hosts of ``runs`` that still exist, by id, in one query.
    Empty for a caller whose scope is not limited: nothing is compared."""
    if approver.scope.unrestricted:
        return {}
    host_ids = sorted({int(h) for run in runs for h in run.get("host_ids") or []})
    return {int(h["id"]): h for h in await db.get_hosts_by_ids(host_ids)} if host_ids else {}


def _approval_refusal(approver: _Approver, run: dict, graph_step: dict, hosts: dict[int, dict]) -> str:
    """Why this caller may not decide the approval step ``graph_step`` of
    ``run``; ``""`` when they may. ``hosts``: ``_run_hosts`` of the run."""
    caller = approver.caller
    if approver.token:
        return "The server API token cannot decide an approval step: it takes a second person."
    if not approver.feature:
        return f"Access denied for feature '{JOB_APPROVE_FEATURE}'"
    # Four-eyes, admins included: by user id, and by name as a job's approval is.
    same_name = caller.username.strip().casefold() == str(run.get("started_by") or "").strip().casefold()
    if run.get("started_by_id") == caller.user_id or same_name:
        return "Approver must be different from the person who started the run (four-eyes)"
    groups = {int(g) for g in graph_step.get("access_group_ids") or []}
    if groups and not groups & caller.access_groups:
        return "This step can be decided only by members of the access groups it names."
    if not approver.scope.unrestricted:
        # The rule an approver of a job is held to: every target writable.
        for host_id in {int(h) for h in run.get("host_ids") or []}:
            host = hosts.get(host_id)
            if host is None or not approver.scope.can_write_group(host.get("group_id")):
                return "You need write access to every device this run was started for."
    return ""


def _approval_step(run: dict, step_key: str) -> dict | None:
    """The approval step ``step_key`` of the run's own copy of the graph."""
    for step in (run.get("graph") or {}).get("steps") or []:
        if step.get("key") == step_key:
            return step if step.get("kind") == "approval" else None
    return None


async def _decidable(request: Request, run: dict, caller: _Caller, steps: list[dict] | None = None) -> set[str]:
    """The keys of the run's approval steps that wait and that the caller
    may decide now."""
    if run.get("state") not in ("running", "held"):
        return set()
    rows = steps if steps is not None else await db.get_workflow_run_steps(int(run["id"]))
    waiting = [row["step_key"] for row in rows if row.get("state") == "awaiting_approval"]
    if not waiting:
        return set()
    approver = await _approver(request, caller)
    hosts = await _run_hosts(approver, [run])
    keys: set[str] = set()
    for key in waiting:
        graph_step = _approval_step(run, key)
        if graph_step is not None and not _approval_refusal(approver, run, graph_step, hosts):
            keys.add(key)
    return keys


async def _require_run(request: Request, run_id: int, *, act: bool = False) -> tuple[dict, _Caller]:
    """The run and the caller; 404 when unknown or not theirs to see; 403
    on ``act`` for anyone but its starter or an admin. Someone who may
    decide an approval step of the run that waits may read it."""
    caller = await _caller(request)
    run = await db.get_workflow_run(run_id) if 1 <= run_id <= MAX_ID else None
    if not run or not (await _may_see(request, run, caller, {}) or await _decidable(request, run, caller)):
        raise HTTPException(404, _RUN_NOT_FOUND)
    if act and not _may_act(run, caller):
        raise HTTPException(403, _ACT_REFUSED)
    return run, caller


def _may_rerun(run: dict) -> bool:
    """A run that ended ``failed`` on its own, in a format this server
    knows: one that can be run again from a failed step."""
    return (
        run.get("state") == "failed"
        and not run.get("reason")
        and (run.get("graph") or {}).get("format") == workflow_graph.FORMAT
    )


def _describe_run(
    run: dict,
    caller: _Caller,
    steps: list[dict] | None = None,
    decidable: set[str] | frozenset[str] = frozenset(),
    visible_ids: set[int] | frozenset[int] = frozenset(),
) -> dict:
    """A run as the API answers it; with ``steps``, each step's state, job,
    host counts, outputs, the choices the caller has on it and whether
    they may run the run again from it.
    ``decidable``: the approval steps the caller may approve or deny now."""
    actor = _may_act(run, caller)
    rerun = actor and _may_rerun(run)
    item = {
        key: run.get(key)
        for key in (
            "id",
            "workflow_id",
            "workflow_name",
            "workflow_version",
            "exclusive",
            "state",
            "reason",
            "state_rev",
            "started_by",
            "started_via",
            "started_at",
            "deadline_utc",
            "finished_at",
            "cancelled_by",
        )
    }
    item["can_cancel"] = actor and run.get("state") in ("running", "held")
    if steps is None:
        return item
    item["inputs"] = run.get("inputs") or {}
    graph = _visible_graph(run.get("graph") or {}, visible_ids)
    item["graph"] = graph
    rows = {row["step_key"]: row for row in steps}
    described: list[dict] = []
    item["steps"] = described
    for step in graph["steps"]:
        row = rows.get(step.get("key"))
        if row is None:
            continue
        spec = row.get("spec") or {}
        saved_job_id = step.get("saved_job_id")
        show_saved_job = saved_job_id is not None and saved_job_id == spec.get("saved_job_id")
        described.append(
            {
                "key": row["step_key"],
                "name": step.get("name") or row["step_key"],
                "kind": row.get("kind"),
                "state": row.get("state"),
                "reason": row.get("reason") or "",
                "reason_text": workflow_engine.BLOCK_REASONS.get(str(row.get("reason") or ""), ""),
                "attempt": row.get("attempt"),
                "saved_job_name": (spec.get("saved_job_name") or "") if show_saved_job else "",
                "commit": bool(spec.get("commit")),
                "job_id": row.get("job_id"),
                "job_status": row.get("job_status") or "",
                "hosts_ok": row.get("hosts_ok") or 0,
                "hosts_failed": row.get("hosts_failed") or 0,
                "hosts_skipped": row.get("hosts_skipped") or 0,
                "host_count": len(row.get("host_ids") or []),
                "outputs": row.get("outputs") or {},
                "deadline_utc": row.get("deadline_utc"),
                "started_at": row.get("started_at"),
                "finished_at": row.get("finished_at"),
                "decided_by": row.get("decided_by") or "",
                "decided_at": row.get("decided_at"),
                "comment": row.get("comment") or "",
                "note": step.get("note") or "",
                "can_decide": row["step_key"] in decidable,
                "choices": _CHOICES.get(str(row.get("state")), []) if actor and run.get("state") == "held" else [],
                "can_rerun": rerun and row.get("state") == "failed",
            }
        )
    return item


async def _view(request: Request, run_id: int, caller: _Caller) -> dict:
    run = await db.get_workflow_run(run_id)
    if run is None:
        raise HTTPException(404, _RUN_NOT_FOUND)
    steps = await db.get_workflow_run_steps(run_id)
    # The name is frozen at start, but sharing and target scope can change
    # between page refreshes. Check all referenced jobs together.
    graph_steps = (run.get("graph") or {}).get("steps") or []
    saved_job_ids = {job_id for step in graph_steps if (job_id := _saved_job_id(step)) is not None}
    visible_ids = {job["id"] for job in await _visible_saved_jobs(request, caller, saved_job_ids)}
    return _describe_run(run, caller, steps, await _decidable(request, run, caller, steps), visible_ids)


async def _moved_on(request: Request, run_id: int, caller: _Caller) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "message": "This run has moved on. Look at it as it is now.",
            "run": await _view(request, run_id, caller),
        },
    )


async def _advance(run_id: int, passes: int = 1) -> None:
    """Move the run on now. A failure is logged: the loop's next pass, on
    any server, does the same from what is stored."""
    try:
        for _ in range(passes):
            await workflow_engine.advance_run(run_id)
    except Exception:
        LOGGER.exception("workflow run %s could not be moved on at once; the next pass does it", run_id)
    WORKFLOW_ENGINE_WAKE.wake()


# ── Starting ─────────────────────────────────────────────────────────────────


def _default_credential_id() -> int | None:
    value = state.AUTH_CONFIG.get("default_credential_id")
    return int(value) if value and isinstance(value, (int, str)) else None


async def _step_rows(
    request: Request, body: WorkflowStart, graph: dict, inputs: dict, lookups: _Lookups
) -> tuple[list[dict], list[dict], list[str]]:
    """The run's own copy of every step, for the caller as they are now:
    ``(rows, errors, committing)``. ``rows`` are ``create_workflow_run``'s
    ``steps``; ``errors`` name the step each is about; ``committing`` the
    keys of the steps that commit."""
    rows: list[dict] = []
    errors: list[dict] = []
    committing: list[str] = []
    for step in graph.get("steps") or []:
        key = step["key"]
        if step.get("kind") != "job":
            # An approval step launches nothing: its time limit, access
            # groups and note are in the run's copy of the graph.
            rows.append({"step_key": key, "kind": step.get("kind")})
            continue
        saved = await lookups.saved_job(int(step["saved_job_id"]))
        if saved is None:
            continue  # ``_inspect`` named it.
        bindings = step.get("inputs") or {}
        given = {
            name: inputs[binding["name"]]
            for name, binding in bindings.items()
            if binding.get("from") == "input" and binding.get("name") in inputs
        }
        launch = _stored_launch(saved)
        launch.inputs = {**(launch.inputs or {}), **given}
        try:
            # What an earlier step will supply is checked when this step is launched.
            plan = await plan_launch(
                launch, request, credential=False, deferred_inputs=frozenset(set(bindings) - set(given))
            )
        except HTTPException as exc:
            if exc.status_code >= 500:
                raise
            code = "input_invalid" if exc.status_code == 422 else "saved_job_problem"
            errors.append(
                _step_error(key, code, f"Step '{key}': its saved job cannot be launched with what this start gives it.")
            )
            continue
        chosen = body.step_credentials.get(key) or body.credential_id
        try:
            credential_id = await _launch_credential(
                request, saved, SavedJobLaunch(version=int(saved["version"]), credential_id=chosen)
            )
            credential_id = credential_id if credential_id is not None else _default_credential_id()
            if credential_id is None:
                raise HTTPException(422, "no credential")
            # The caller's own personal credential: never a service one, never another user's.
            credential = await require_credential_access(int(credential_id), session=credential_session(request))
        except HTTPException as exc:
            if exc.status_code >= 500:
                raise
            errors.append(
                _step_error(key, "credential", f"Step '{key}': choose one of your credentials for this step.")
            )
            continue
        mode = step.get("run_from", saved.get("run_from", "central"))
        destinations = None
        if mode != "central":
            launch.run_from = mode
            launch.credential_id = chosen or saved.get("my_credential_id")
            # Resolve the same hosts that passed the start checks. A binding
            # may subsequently narrow this set, never add a new destination.
            launch.host_ids = list(plan.target_host_ids)
            launch.inventory_group_id = launch.dynamic_group_id = None
            destinations = await remote_jobs.prepare(launch, request)
            if any(h["unknown_job"] for h in destinations["targets"]):
                raise HTTPException(409, f"Step '{key}': inspect and resolve the previous unknown device outcome first.")
        if not plan.dry_run:
            committing.append(key)
        rows.append(
            {
                "step_key": key,
                "kind": "job",
                "spec": workflow_engine.step_spec(
                    saved,
                    dry_run=plan.dry_run,
                    priority=plan.priority,
                    template_sha256=await db.get_template_digest(saved.get("template_id")),
                ),
                # The hosts as resolved now, inside the caller's scope: a later
                # step runs on the hosts an earlier one ran on.
                "host_ids": list(plan.target_host_ids),
                "credential_id": int(credential_id),
                # Not stored: the groups a schedule compares with the
                # maintenance windows before it starts a run that commits.
                "window_group_ids": [] if plan.dry_run else list(plan.target_group_ids),
            }
        )
        if destinations:
            rows[-1]["spec"]["destinations"] = destinations
        else:
            # Display labels only, outside the stored step spec. Central steps
            # need no site grant and can still be started by a schedule.
            rows[-1]["central_labels"] = {
                "task": plan.playbook["name"], "template": saved.get("template_name"),
                "credential": credential["name"], "commit": not plan.dry_run, "run_from": "central",
            }
    return rows, errors, committing


@dataclass(frozen=True)
class CheckedStart:
    """A start that passed every check for its caller: what ``db.create_workflow_run`` stores."""

    workflow: dict
    caller: _Caller
    inputs: dict
    steps: list[dict]
    # The keys of the steps that commit.
    committing: list[str]


async def check_start(request: Request, workflow_id: int, body: WorkflowStart) -> CheckedStart:
    """Every check of a start for the caller as they are now, storing
    nothing: the workflow is shared with them, it is the version they were
    shown, the inputs are valid, every step's saved job passes as a launch
    of theirs with a credential of their own, and a workflow that commits
    is confirmed. Raises the refusal.

    A start by hand asks it for the signed-in caller. A schedule asks it
    when it is saved and resumed, and again at each due start for its
    creator as they are then; a chat command asks it for the Plexus user
    the chat account is linked to (``MappedUserRequest``)."""
    row, caller = await _require_workflow(request, workflow_id)
    lookups = await _lookups(request, caller)
    if not lookups.can_start:
        raise HTTPException(403, "The server API token cannot start a workflow run: its steps run as a user.")
    if body.version != row["version"]:
        raise HTTPException(
            status_code=409,
            detail={
                "message": (
                    f"This workflow was changed by {row.get('updated_by') or 'someone'} at {row.get('updated_at')}. "
                    "Review it and start again."
                ),
                "workflow": (await _describe([row], lookups))[0],
            },
        )
    names = {str(f.get("name")) for f in row.get("inputs_schema") or [] if isinstance(f, dict)}
    graph, errors = workflow_graph.check_graph(
        row.get("graph") or {},
        input_names=names,
        task_outputs=await lookups.task_outputs(row.get("graph") or {}),
    )
    errors += (await _inspect(graph, lookups))[0]
    if errors:
        raise _refusal({}, errors)
    unknown = {str(k) for k in body.step_credentials} - {s["key"] for s in graph.get("steps") or []}
    fields = {f"step_credentials.{key}": "This workflow has no such step." for key in sorted(unknown)}
    try:
        inputs = job_inputs.validate_inputs(row.get("inputs_schema") or [], body.inputs)
    except job_inputs.JobInputError as exc:
        inputs = {}
        fields.update({f"inputs.{name}": message for name, message in exc.fields.items()} or {"inputs": exc.message})
    if fields:
        raise _refusal(fields, [])
    steps, errors, committing = await _step_rows(request, body, graph, inputs, lookups)
    if errors:
        raise _refusal({}, errors)
    if committing and not body.commit_confirmed:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "This workflow commits changes to devices. Confirm that this run may commit.",
                "fields": {"commit_confirmed": "Confirm Start and commit."},
                "steps": [],
                "commit_steps": committing,
            },
        )
    return CheckedStart(row, caller, inputs, steps, committing)


async def _destination_review(checked: CheckedStart) -> dict:
    # Use the already checked IDs, including steps with deferred inputs.
    # Bind Central addresses to the same confirmation as the poller plans.
    ids = sorted({hid for step in checked.steps if "central_labels" in step for hid in step["host_ids"]})
    hosts = {h["id"]: h for h in await db.get_hosts_by_ids(ids)} if ids else {}
    if sorted(hosts) != ids:
        raise HTTPException(409, "The workflow devices changed. Review them again.")
    uncertain = await db.uncertain_attempts(ids) if ids else {}
    plans = {}
    for step in checked.steps:
        if "central_labels" in step:
            plans[step["step_key"]] = {
                **step["central_labels"], "targets": remote_jobs.central_targets(step["host_ids"], hosts, uncertain),
            }
        elif plan := step.get("spec", {}).get("destinations"):
            plans[step["step_key"]] = remote_jobs.review_plan(plan)
    return {"workflow": checked.workflow["id"], "version": checked.workflow["version"],
            "starter": checked.caller.user_id, "inputs": checked.inputs, "steps": checked.steps, "plans": plans}


@router.post("/api/workflows/{workflow_id}/preview")
@scoped("workflow")
async def preview_workflow(workflow_id: int, body: WorkflowStart, request: Request):
    checked = await check_start(request, workflow_id, body)
    review = await _destination_review(checked)
    return {"plans": review["plans"], "confirmation": remote_jobs.preview_ticket(review)}


async def start_workflow_from_request(
    workflow_id: int, body: WorkflowStart, request: Request, *, via: str = "", context: str = ""
) -> dict:
    """Start a run of the workflow as the request's caller and answer it as
    the API does. ``via``: ``""`` for a start by hand, ``chat`` for one a
    chat command made. ``context`` is added to the audit line (the chat
    preset and platform); it holds no input value."""
    checked = await check_start(request, workflow_id, body)
    row, caller = checked.workflow, checked.caller
    nonce = None
    if body.confirmation or any(s.get("spec", {}).get("destinations") for s in checked.steps):
        if not body.confirmation:
            raise HTTPException(409, "Review the workflow's device destinations before starting.")
        nonce = remote_jobs.confirm_ticket(await _destination_review(checked), body.confirmation)
    try:
        run_id = await db.create_workflow_run(
            workflow_id,
            started_by_id=caller.user_id,
            started_by=caller.username,
            inputs=checked.inputs,
            expected_version=int(row["version"]),
            steps=checked.steps,
            started_via=via,
            destination_nonce=nonce,
        )
    except db.WorkflowRunLimit as exc:
        raise HTTPException(409, _LIMITS[exc.code]) from exc
    if run_id is None:
        # Edited or deleted while this start was being checked: nothing was stored.
        await _require_workflow(request, workflow_id)
        raise HTTPException(409, "This workflow was changed while it was being started. Review it and start again.")
    await _audit(
        "jobs",
        "workflow_run.start",
        user=caller.username,
        detail=f"started run {run_id} of workflow {workflow_id} version {row['version']}"
        + (f" {context}" if context else ""),
        correlation_id=_corr_id(request),
    )
    await _advance(run_id)
    return await _view(request, run_id, caller)


@router.post("/api/workflows/{workflow_id}/start", status_code=201)
@scoped("workflow")
async def start_workflow(workflow_id: int, body: WorkflowStart, request: Request):
    """Start a run of the workflow as the caller. Every job step will run
    as them, with their own credential."""
    return await start_workflow_from_request(workflow_id, body, request)


# ── Reading ──────────────────────────────────────────────────────────────────


@router.get("/api/workflow-runs")
@scoped("list")
async def list_workflow_runs(
    request: Request,
    workflow_id: int | None = Query(default=None, ge=1, le=MAX_ID),
    limit: int = Query(default=100, ge=1, le=500),
):
    """The runs the caller may see, newest first."""
    caller = await _caller(request)
    scope = await request_scope(request)
    runs = await db.list_workflow_runs(
        workflow_id=workflow_id,
        limit=limit,
        user_id=None if caller.admin else caller.user_id,
        access_group_ids=caller.access_groups,
        group_ids=None if scope.unrestricted else scope.read_groups,
    )
    return [_describe_run(run, caller) for run in runs]


@router.get("/api/workflow-runs/approvals")
@scoped("list")
async def list_workflow_approvals(request: Request, limit: int = Query(default=200, ge=1, le=500)):
    """The approval steps that wait and that the caller may decide, nearest
    deadline first: not of a run they started, within the step's access
    groups and with every host of the run writable."""
    caller = await _caller(request)
    approver = await _approver(request, caller)
    if approver.token:
        raise HTTPException(403, "The server API token cannot decide an approval step: it takes a second person.")
    if not approver.feature:
        raise HTTPException(403, f"Access denied for feature '{JOB_APPROVE_FEATURE}'")
    waiting = await db.list_waiting_workflow_approvals(limit)
    hosts = await _run_hosts(approver, waiting)
    items: list[dict] = []
    for row in waiting:
        graph = row.get("graph") or {}
        names = {step.get("key"): step.get("name") or step.get("key") for step in graph.get("steps") or []}
        graph_step = _approval_step(row, row["step_key"])
        if graph_step is None or _approval_refusal(approver, row, graph_step, hosts):
            continue
        items.append(
            {
                "run_id": row["run_id"],
                "state_rev": row["state_rev"],
                "workflow_id": row.get("workflow_id"),
                "workflow_name": row.get("workflow_name") or "",
                "started_by": row.get("started_by") or "",
                "step": row["step_key"],
                "step_name": graph_step.get("name") or row["step_key"],
                "note": graph_step.get("note") or "",
                "waiting_since": row.get("started_at"),
                "deadline_utc": row.get("deadline_utc"),
                "host_count": len(row.get("host_ids") or []),
                # What each answer leads to: the steps behind this one.
                "follows": [
                    {"step": link["to"], "name": names.get(link["to"]) or link["to"], "on": link.get("on")}
                    for link in graph.get("links") or []
                    if link.get("from") == row["step_key"]
                ],
            }
        )
    return items


@router.get("/api/workflow-runs/{run_id}")
@scoped("workflow_run")
async def get_workflow_run(run_id: int, request: Request):
    """One run with its steps."""
    _run, caller = await _require_run(request, run_id)
    return await _view(request, run_id, caller)


# ── Acting on a run ──────────────────────────────────────────────────────────


@router.post("/api/workflow-runs/{run_id}/cancel")
@scoped("workflow_run")
async def cancel_workflow_run(run_id: int, body: RunAction, request: Request):
    """Cancel a run that has not ended (its starter or an admin). Steps
    that have not started never do, and no link fires; its jobs that await
    approval, are queued or run are cancelled."""
    _run, caller = await _require_run(request, run_id, act=True)
    if not await db.cancel_workflow_run(run_id, cancelled_by=caller.username, state_rev=body.state_rev):
        raise await _moved_on(request, run_id, caller)
    await _audit(
        "jobs",
        "workflow_run.cancel",
        user=caller.username,
        detail=f"cancelled run {run_id}",
        correlation_id=_corr_id(request),
    )
    # One pass cancels its jobs, the next closes the run when they have ended.
    await _advance(run_id, passes=2)
    return await _view(request, run_id, caller)


@router.post("/api/workflow-runs/{run_id}/steps/{step_key}/resolve")
@scoped("workflow_run")
async def resolve_workflow_step(run_id: int, step_key: str, body: StepChoice, request: Request):
    """Choose on a held step (the run's starter or an admin): ``retry`` a
    blocked step, or go on with it as ``failed`` or, for an interrupted
    one, as ``succeeded``."""
    _run, caller = await _require_run(request, run_id, act=True)
    if not await db.resolve_workflow_step(
        run_id,
        step_key,
        body.choice,
        decided_by_id=caller.user_id,
        decided_by=caller.username,
        state_rev=body.state_rev,
    ):
        raise await _moved_on(request, run_id, caller)
    await _audit(
        "jobs",
        "workflow_run.resolve",
        user=caller.username,
        detail=f"run {run_id} step {step_key} choice={body.choice}",
        correlation_id=_corr_id(request),
    )
    await _advance(run_id)
    return await _view(request, run_id, caller)


@router.post("/api/workflow-runs/{run_id}/steps/{step_key}/rerun")
@scoped("workflow_run")
async def rerun_workflow_step(run_id: int, step_key: str, body: RunAction, request: Request):
    """Run a run that ended ``failed`` again from one of its failed steps
    (the run's starter or an admin). That step and the steps behind it
    wait again; every other step keeps its result."""
    run, caller = await _require_run(request, run_id, act=True)
    if (run.get("graph") or {}).get("format") != workflow_graph.FORMAT:
        raise HTTPException(409, "This run was started by a newer Plexus and cannot be run again here.")
    try:
        moved = await db.rerun_workflow_run_from_step(run_id, step_key, state_rev=body.state_rev)
    except db.WorkflowRunLimit as exc:
        raise HTTPException(409, _LIMITS[exc.code]) from exc
    if not moved:
        raise await _moved_on(request, run_id, caller)
    await _audit(
        "jobs",
        "workflow_run.rerun",
        user=caller.username,
        detail=f"run {run_id} again from step {step_key}",
        correlation_id=_corr_id(request),
    )
    await _advance(run_id)
    return await _view(request, run_id, caller)


# ── Approval steps ───────────────────────────────────────────────────────────


async def _decide_step(run_id: int, step_key: str, body: StepDecision, request: Request, *, approve: bool) -> dict:
    """Approve or deny an approval step that waits. 404 for a run or a step
    the caller can neither see nor decide, 403 with the reason for one they
    see and may not decide, 409 with the run as it is when the step no
    longer waits, its deadline passed or the run left ``state_rev``.

    Someone who does not see the run reads it only through a step of it
    that waits and that they may decide. So for them a step that does not
    wait (decided, timed out, cancelled, not reached yet, or of a run that
    ended) is the unknown-id 404, never a 409 that carries the run."""
    caller = await _caller(request)
    run = await db.get_workflow_run(run_id) if 1 <= run_id <= MAX_ID else None
    if not run:
        raise HTTPException(404, _RUN_NOT_FOUND)
    graph_step = _approval_step(run, step_key)
    refusal = ""
    if graph_step is not None:
        approver = await _approver(request, caller)
        refusal = _approval_refusal(approver, run, graph_step, await _run_hosts(approver, [run]))
    may_see = await _may_see(request, run, caller, {})
    if (graph_step is None or refusal) and not may_see:
        raise HTTPException(404, _RUN_NOT_FOUND)
    if not may_see and step_key not in await _decidable(request, run, caller):
        raise HTTPException(404, _RUN_NOT_FOUND)
    if graph_step is None:
        raise HTTPException(404, "This run has no such approval step")
    if refusal:
        raise HTTPException(403, refusal)
    if not await db.decide_workflow_approval(
        run_id,
        step_key,
        approve=approve,
        decided_by_id=caller.user_id,
        decided_by=caller.username,
        comment=body.comment.strip(),
        state_rev=body.state_rev,
    ):
        # A deadline that passed is the engine's to close, now.
        await _advance(run_id)
        if not may_see:
            # Their only way to read the run was a step that waits: look again.
            current = await db.get_workflow_run(run_id)
            if current is None or not await _decidable(request, current, caller):
                raise HTTPException(404, _RUN_NOT_FOUND)
        raise await _moved_on(request, run_id, caller)
    await _audit(
        "jobs",
        "workflow_run.approve" if approve else "workflow_run.deny",
        user=caller.username,
        detail=f"run {run_id} step {step_key}",
        correlation_id=_corr_id(request),
    )
    await _advance(run_id)
    return await _view(request, run_id, caller)


@approvals_router.post("/api/workflow-runs/{run_id}/steps/{step_key}/approve")
@scoped("workflow_run")
async def approve_workflow_step(run_id: int, step_key: str, body: StepDecision, request: Request):
    """Approve an approval step that waits: its ``success`` links fire."""
    return await _decide_step(run_id, step_key, body, request, approve=True)


@approvals_router.post("/api/workflow-runs/{run_id}/steps/{step_key}/deny")
@scoped("workflow_run")
async def deny_workflow_step(run_id: int, step_key: str, body: StepDecision, request: Request):
    """Deny an approval step that waits: it ends ``failed`` and its
    ``failure`` links fire."""
    return await _decide_step(run_id, step_key, body, request, approve=False)
