"""Workflows: saved jobs kept as steps, with links that say what follows a
success, a failure or either.

Endpoints (feature ``jobs``; ``GET`` needs ``jobs``, the rest ``jobs.write``):

    GET    /api/workflows            the workflows the caller may see
    GET    /api/workflows/{id}       one, with what the caller may see of each step's saved job
    POST   /api/workflows/validate   check steps and links without saving
    POST   /api/workflows            create (from fields, or a copy of a workflow)
    PUT    /api/workflows/{id}       edit (owner or admin)
    DELETE /api/workflows/{id}       delete (owner or admin)

Who may see one: its owner, admins (and the server API token), the members
of the access groups it is shared with, or everyone: the saved job rule.
Anything else answers the unknown-id 404. Only the owner or an admin edits
or deletes. A workflow has no targets of its own: a step whose saved job the
caller may not use (not shared with them, or a target outside their object
scope) is shown without that saved job's name, task or targets.

A save is refused whole, with the step named, when the steps and links fail
a check of ``netcontrol.workflow_graph`` (a loop, a step no path leads to,
too many steps) or when, for the person saving, a step's saved job does not
exist, is not theirs to use or cannot be launched as stored. Nothing here
starts a run: a run copies the workflow when it is created
(``routes.db.workflows.create_workflow_run``), so an edit or a delete
changes no run that exists.
"""

from __future__ import annotations

from typing import Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from routes.runner import declared_outputs, get_playbook_class

from netcontrol import job_inputs, workflow_graph
from netcontrol.device_model import MAX_ID
from netcontrol.object_scope import ObjectScope, request_scope, scoped
from netcontrol.routes.job_schedules import MAX_NOTIFY_CHANNELS, _channels
from netcontrol.routes.jobs import LaunchPlan, plan_launch
from netcontrol.routes.playbooks import effective_input_schema
from netcontrol.routes.saved_jobs import (
    _Caller,
    _caller,
    _field_error,
    _host_ids,
    _may_edit,
    _may_use,
    _missing_references,
    _stored_launch,
    _targets_readable,
)
from netcontrol.routes.shared import _audit, _corr_id, caller_features, request_session

router = APIRouter(prefix="/api/workflows")

_NOT_FOUND = "Workflow not found"
_EDIT_REFUSED = "Only the owner of a workflow or an admin can change it"
_INVALID = "The workflow is not valid."
_NAME_TAKEN = "You already have a workflow with this name."
_COPY_SUFFIX = " copy"


# ── Request bodies ───────────────────────────────────────────────────────────


class WorkflowCheck(BaseModel):
    """The steps and links, and the inputs asked for at a start."""

    graph: dict | None = None
    inputs_schema: list | None = Field(default=None, max_length=job_inputs.MAX_FIELDS)

    model_config = ConfigDict(extra="forbid")


class _WorkflowFields(WorkflowCheck):
    name: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=500)
    # One run at a time.
    exclusive: bool = True
    max_run_minutes: int = Field(default=1440, ge=5, le=10080)
    notify_channel_ids: list[str] | None = Field(default=None, max_length=MAX_NOTIFY_CHANNELS)
    visibility: Literal["private", "groups", "everyone"] = "private"
    access_group_ids: list[int] = Field(default_factory=list, max_length=200)


class WorkflowCreate(_WorkflowFields):
    # A workflow to copy: every field the request does not send is that
    # workflow's, except its name (which gets " copy") and its sharing.
    from_workflow_id: int | None = None


class WorkflowUpdate(_WorkflowFields):
    # The version the edit was made from.
    version: int
    # A new owner (admins only); ``null`` leaves it without one.
    owner_id: int | None = None


# ── Who may see it ───────────────────────────────────────────────────────────


async def _require_workflow(request: Request, workflow_id: int, *, edit: bool = False) -> tuple[dict, _Caller]:
    """The workflow and the caller; 404 when unknown or not shared with the
    caller; 403 on ``edit`` for anyone but its owner or an admin."""
    caller = await _caller(request)
    row = await db.get_workflow(workflow_id) if 1 <= workflow_id <= MAX_ID else None
    # The sharing columns are a saved job's, so its rule is used as it is.
    if not row or not _may_use(row, caller):
        raise HTTPException(404, _NOT_FOUND)
    if edit and not _may_edit(row, caller):
        raise HTTPException(403, _EDIT_REFUSED)
    return row, caller


# ── What each step refers to ─────────────────────────────────────────────────


def _saved_job_id(step: dict) -> int | None:
    value = step.get("saved_job_id")
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ID:
        return None
    return value


class _Lookups:
    """Reuse lookups and credential-free launch checks within one request."""

    def __init__(self, request: Request, caller: _Caller, scope: ObjectScope, can_write: bool):
        self.request = request
        self.caller = caller
        self.scope = scope
        self.can_write = can_write
        token = (request_session(request) or {}).get("auth_mode") == "token"
        self.can_start = can_write and caller.user_id is not None and not token
        self._saved_jobs: dict[int, dict | None] = {}
        self._plans: dict[tuple[int, frozenset[str]], LaunchPlan | None] = {}
        self._hosts: dict[int, bool] = {}
        self._unknown_groups: dict[int, bool] = {}

    async def saved_job(self, saved_job_id: int) -> dict | None:
        """The saved job when the caller may use it, else ``None`` (unknown
        and not theirs are one answer)."""
        if saved_job_id not in self._saved_jobs:
            row = await db.get_saved_job(saved_job_id, viewer_id=self.caller.user_id, resolve_playbook=True)
            if row is not None and not (_may_use(row, self.caller) and await _targets_readable(self.scope, row)):
                row = None
            self._saved_jobs[saved_job_id] = row
        return self._saved_jobs[saved_job_id]

    async def task_outputs(self, graph: object) -> dict[str, dict[str, str]]:
        """By step key, the outputs (name to type) the task of each job
        step declares, for the saved jobs the caller may use. Read from the
        graph as it was sent: ``check_graph`` needs it before it answers."""
        out: dict[str, dict[str, str]] = {}
        steps = graph.get("steps") if isinstance(graph, dict) else None
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict) or not isinstance(step.get("key"), str):
                continue
            saved_job_id = _saved_job_id(step)
            if saved_job_id is None:
                continue
            row = await self.saved_job(saved_job_id)
            if row is not None:
                out[step["key"]] = declared_outputs(get_playbook_class(str(row.get("playbook_filename") or "")))
        return out

    async def plan(self, row: dict, bound: frozenset[str]) -> LaunchPlan | None:
        key = (int(row["id"]), bound)
        if key not in self._plans:
            try:
                self._plans[key] = await plan_launch(
                    _stored_launch(row), self.request, credential=False, deferred_inputs=bound
                )
            except HTTPException as exc:
                if exc.status_code >= 500:
                    raise
                # A workflow reader need not see the saved inputs, secrets
                # or out-of-scope objects behind a launch refusal.
                self._plans[key] = None
        return self._plans[key]

    async def known_hosts(self, host_ids: list[int]) -> set[int]:
        missing = [h for h in host_ids if h not in self._hosts]
        if missing:
            found = {int(h["id"]) for h in await db.get_hosts_by_ids(missing)}
            for host_id in missing:
                self._hosts[host_id] = host_id in found
        return {h for h in host_ids if self._hosts[h]}

    async def unknown_access_groups(self, group_ids: list[int]) -> list[int]:
        missing = [g for g in group_ids if g not in self._unknown_groups]
        if missing:
            unknown = set(await job_inputs.unknown_access_groups(set(missing)))
            for group_id in missing:
                self._unknown_groups[group_id] = group_id in unknown
        return [g for g in group_ids if self._unknown_groups[g]]


def _step_error(step: str, code: str, message: str) -> dict:
    return {"step": step, "code": code, "message": message}


async def _inspect(graph: dict, lookups: _Lookups) -> tuple[list[dict], dict[str, dict]]:
    """What stops the caller from starting ``graph`` as it is, one entry per
    finding with its step named, and the saved job of each job step the
    caller may use (by step key). A saved job that is gone and one the
    caller may not use are one finding: its existence is not given away."""
    errors: list[dict] = []
    usable: dict[str, dict] = {}
    for step in graph.get("steps") or []:
        key = step["key"]
        if step.get("kind") == "approval":
            for group_id in await lookups.unknown_access_groups(list(step.get("access_group_ids") or [])):
                errors.append(
                    _step_error(key, "access_group_missing", f"Step '{key}': access group {group_id} does not exist.")
                )
            continue
        saved_job_id = step.get("saved_job_id")
        if step.get("kind") != "job" or saved_job_id is None:
            continue
        row = await lookups.saved_job(int(saved_job_id))
        if row is None:
            errors.append(
                _step_error(
                    key, "saved_job_missing", f"Step '{key}': its saved job does not exist or is not shared with you."
                )
            )
            continue
        usable[key] = row
        bound = frozenset(step.get("inputs") or {})
        known = await lookups.known_hosts(_host_ids(row))
        missing = _missing_references(row, known, task_missing=row.get("playbook_id") is None)
        for problem in missing:
            errors.append(
                _step_error(
                    key,
                    "saved_job_problem",
                    f"Step '{key}': its saved job '{row['name']}' cannot be launched. {problem['message']}",
                )
            )
        if row.get("ad_hoc_ips"):
            errors.append(
                _step_error(
                    key,
                    "ad_hoc",
                    f"Step '{key}': its saved job '{row['name']}' runs on addresses that are not in the inventory.",
                )
            )
        if missing or row.get("ad_hoc_ips"):
            continue
        plan = await lookups.plan(row, bound)
        if plan is None:
            errors.append(
                _step_error(key, "saved_job_problem", f"Step '{key}': you cannot launch its saved job as stored.")
            )
            continue
        if not plan.dynamic_group_id:
            # A static group is stored without host ids. Reuse the launch
            # check's membership for conflicts with explicit host lists.
            usable[key] = {**row, "host_ids": plan.target_host_ids}
        types = {field["name"]: field["type"] for field in effective_input_schema(plan.playbook)[0]}
        declared = set(types)
        open_inputs = set((row.get("prompt") or {}).get("inputs") or []) & declared
        for name in sorted(bound & open_inputs):
            if types[name] == "secret":
                # A value would choose which secret the job reads.
                errors.append(
                    _step_error(
                        key,
                        "binding_secret",
                        f"Step '{key}': '{name}' is a secret. A secret is not passed between steps; "
                        "keep it on the saved job.",
                    )
                )
        for name in sorted(bound - open_inputs):
            errors.append(
                _step_error(
                    key,
                    "binding_locked",
                    f"Step '{key}': its saved job '{row['name']}' does not let '{name}' be changed at launch.",
                )
            )
    return errors, usable


def _warnings(graph: dict, usable: dict[str, dict]) -> list[dict]:
    """Two steps that can run at the same time and both commit to the same
    inventory group or to a shared host. Dynamic groups are not compared:
    their hosts are not known until a run starts."""
    commits = [key for key, row in usable.items() if row.get("commit") and not row.get("dynamic_group_id")]
    hosts = {key: set(usable[key]["host_ids"]) for key in commits}
    out: list[dict] = []
    try:
        pairs = workflow_graph.unordered_pairs(graph, commits)
    except workflow_graph.ConditionsTooComplex:
        return [
            {
                "step": None,
                "code": "too_complex",
                "message": "Link conditions are too complex to check whether steps can change the same devices at once.",
            }
        ]
    for first, second in pairs:
        a, b = usable[first], usable[second]
        same_group = a.get("inventory_group_id") is not None and a.get("inventory_group_id") == b.get(
            "inventory_group_id"
        )
        if same_group or not hosts[first].isdisjoint(hosts[second]):
            out.append(
                {
                    "step": second,
                    "code": "parallel_commit",
                    "message": (
                        f"Steps '{first}' and '{second}' can run at the same time and both change the same devices."
                    ),
                }
            )
    return out


def _input_schema(raw: list | None) -> tuple[list[dict], dict[str, str]]:
    """The workflow's own inputs in canonical form, and what is wrong with
    them by field. No secret type: a secret stays a reference on the saved
    job that uses it."""
    try:
        schema = job_inputs.normalize_schema(raw or [])
    except job_inputs.JobInputError as exc:
        if exc.fields:
            return [], {f"inputs_schema.{name}": message for name, message in sorted(exc.fields.items())}
        return [], {"inputs_schema": exc.message}
    errors = {
        f"inputs_schema.{index}.type": "A workflow input cannot be a secret. Keep the secret on the saved job."
        for index, field in enumerate(schema)
        if field.get("type") == "secret"
    }
    return schema, errors


async def _check(body: WorkflowCheck, lookups: _Lookups) -> dict:
    """Everything a save checks about the steps, links and inputs:
    ``graph`` and ``inputs_schema`` in canonical form, ``fields`` (errors of
    the inputs), ``errors`` (per step) and ``warnings``."""
    schema, fields = _input_schema(body.inputs_schema)
    graph, errors = workflow_graph.check_graph(
        body.graph,
        input_names={field["name"] for field in schema},
        task_outputs=await lookups.task_outputs(body.graph),
    )
    found, usable = await _inspect(graph, lookups)
    errors += found
    warnings = _warnings(graph, usable) if not errors else []
    return {"graph": graph, "inputs_schema": schema, "fields": fields, "errors": errors, "warnings": warnings}


def _refusal(fields: dict[str, str], errors: list[dict]) -> HTTPException:
    """422 with one message per field and one entry per step finding."""
    message = errors[0]["message"] if errors else _INVALID
    return HTTPException(status_code=422, detail={"message": message, "fields": fields, "steps": errors})


async def _checked_fields(body: _WorkflowFields, lookups: _Lookups, row: dict | None = None) -> tuple[dict, list[int]]:
    """The columns of a save and the access groups it is shared with, after
    every check passed for the person saving. ``row``: the workflow edited
    (a notification channel it already names may stay when it was removed
    from the configuration since, as on a schedule)."""
    name = body.name.strip()
    if not job_inputs.JOB_NAME_RE.match(name):
        raise _field_error("name", job_inputs.JOB_NAME_RULE, summary=_INVALID)
    checked = await _check(body, lookups)
    if checked["fields"] or checked["errors"]:
        raise _refusal(checked["fields"], checked["errors"])

    visibility = body.visibility
    groups = body.access_group_ids
    if row is not None:
        if "visibility" not in body.model_fields_set:
            visibility = row["visibility"]
        if "access_group_ids" not in body.model_fields_set:
            groups = row["access_group_ids"]
    access_group_ids: list[int] = []
    if visibility == "groups":
        access_group_ids = sorted(set(groups))
        unknown = await lookups.unknown_access_groups(access_group_ids)
        if unknown:
            raise _field_error("access_group_ids", f"Access group {unknown[0]} does not exist.", summary=_INVALID)

    kept = [str(c) for c in (row or {}).get("notify_channel_ids") or []]
    channels = kept
    if body.notify_channel_ids is not None or row is None:
        channels = list(dict.fromkeys(str(c).strip() for c in body.notify_channel_ids or [] if str(c).strip()))
        known = {c["id"] for c in _channels()}
        if any(c not in known and c not in kept for c in channels):
            raise _field_error("notify_channel_ids", "Choose notification channels from the list", summary=_INVALID)

    return {
        "name": name,
        "description": body.description.strip(),
        "visibility": visibility,
        "graph": checked["graph"],
        "inputs_schema": checked["inputs_schema"],
        "exclusive": body.exclusive,
        "max_run_minutes": body.max_run_minutes,
        "notify_channel_ids": channels,
    }, access_group_ids


# ── What a reader is given ───────────────────────────────────────────────────


def _visible_graph(graph: dict, visible_ids: set[int] | frozenset[int]) -> dict:
    """Keep steps and links, but name only saved jobs the viewer can use."""
    return {
        **graph,
        "steps": [
            {**step, "saved_job_id": None}
            if "saved_job_id" in step and _saved_job_id(step) not in visible_ids
            else step
            for step in graph.get("steps") or []
        ],
    }


async def _describe(rows: list[dict], lookups: _Lookups) -> list[dict]:
    """``rows`` as the API answers them: the stored fields, ``can_edit``,
    ``problems`` (what stops the caller from starting it, per step),
    ``can_start`` and, per job step, ``saved_jobs``: what the caller may see
    of its saved job, or ``None`` for one they cannot use.
    ``access_group_ids`` only for someone who may edit."""
    out = []
    for row in rows:
        graph = row.get("graph") or {}
        # A stored graph passed its checks; read it again so a row this
        # version cannot read is reported, not served as it is.
        outputs = await lookups.task_outputs(graph)
        graph, shape = workflow_graph.check_graph(
            graph,
            input_names={str(f.get("name")) for f in row.get("inputs_schema") or [] if isinstance(f, dict)},
            task_outputs=outputs,
        )
        problems, usable = await _inspect(graph, lookups)
        problems = shape + problems
        item = {
            key: row.get(key)
            for key in (
                "id",
                "name",
                "description",
                "owner_name",
                "visibility",
                "inputs_schema",
                "exclusive",
                "max_run_minutes",
                "notify_channel_ids",
                "version",
                "created_at",
                "updated_at",
                "updated_by",
                "last_started_at",
            )
        }
        item["graph"] = _visible_graph(row.get("graph") or {}, {job["id"] for job in usable.values()})
        can_edit = lookups.can_write and _may_edit(row, lookups.caller)
        item["can_edit"] = can_edit
        item["problems"] = problems
        item["can_start"] = lookups.can_start and not problems
        item["saved_jobs"] = {
            step["key"]: (
                {
                    "id": usable[step["key"]]["id"],
                    "name": usable[step["key"]]["name"],
                    "playbook_name": usable[step["key"]].get("playbook_name") or "",
                    "target_name": usable[step["key"]].get("target_name") or "",
                    "commit": bool(usable[step["key"]].get("commit")),
                    "run_from": usable[step["key"]].get("run_from", "central"),
                    "version": usable[step["key"]].get("version"),
                    # The values its task hands to later steps, name to type.
                    "outputs": outputs.get(step["key"]) or {},
                    # The caller's own remembered credential, never another user's.
                    "my_credential": (
                        {
                            "id": usable[step["key"]]["my_credential_id"],
                            "name": usable[step["key"]].get("my_credential_name") or "",
                        }
                        if usable[step["key"]].get("my_credential_id") is not None
                        else None
                    ),
                }
                if step["key"] in usable
                else None
            )
            for step in graph.get("steps") or []
            if step.get("kind") == "job"
        }
        if can_edit:
            item["access_group_ids"] = row.get("access_group_ids") or []
        out.append(item)
    return out


async def _lookups(request: Request, caller: _Caller) -> _Lookups:
    features = await caller_features(request)
    return _Lookups(request, caller, await request_scope(request), features is None or "jobs.write" in features)


# ── Routes ───────────────────────────────────────────────────────────────────


@router.get("")
@scoped("list")
async def list_workflows(request: Request):
    """The workflows the caller may see."""
    caller = await _caller(request)
    rows = await db.list_workflows(
        user_id=None if caller.admin else caller.user_id, access_group_ids=caller.access_groups
    )
    return await _describe(rows, await _lookups(request, caller))


@router.post("/validate")
@scoped("saved_jobs")
async def validate_workflow(body: WorkflowCheck, request: Request):
    """Check steps and links for the caller without saving. Stores nothing."""
    caller = await _caller(request)
    checked = await _check(body, await _lookups(request, caller))
    return {
        "valid": not checked["fields"] and not checked["errors"],
        "fields": checked["fields"],
        "errors": checked["errors"],
        "warnings": checked["warnings"],
    }


@router.get("/{workflow_id}")
@scoped("workflow")
async def get_workflow(workflow_id: int, request: Request):
    """One workflow."""
    row, caller = await _require_workflow(request, workflow_id)
    return (await _describe([row], await _lookups(request, caller)))[0]


def _copy_name(name: str) -> str:
    return name[: 80 - len(_COPY_SUFFIX)].rstrip() + _COPY_SUFFIX


async def _from_workflow(request: Request, body: WorkflowCreate) -> WorkflowCreate:
    """``body`` with every field it does not send taken from workflow
    ``from_workflow_id``, which the caller must be able to see. The copy is
    the caller's and private unless the request says otherwise; its steps
    are checked for the caller like any new workflow's."""
    source, _caller_row = await _require_workflow(request, int(body.from_workflow_id or 0))
    sent = body.model_fields_set
    updates: dict = {}
    if "name" not in sent:
        updates["name"] = _copy_name(str(source.get("name") or ""))
    for key in ("description", "graph", "inputs_schema", "exclusive", "max_run_minutes"):
        if key not in sent:
            updates[key] = source.get(key)
    if "notify_channel_ids" not in sent:
        known = {c["id"] for c in _channels()}
        updates["notify_channel_ids"] = [str(c) for c in source.get("notify_channel_ids") or [] if str(c) in known]
    return body.model_copy(update=updates)


@router.post("", status_code=201)
@scoped("saved_jobs")
async def create_workflow(body: WorkflowCreate, request: Request):
    """Create a workflow owned by the caller (by no one for the API token),
    from the fields sent or as a copy of ``from_workflow_id``."""
    caller = await _caller(request)
    if body.from_workflow_id is not None:
        body = await _from_workflow(request, body)
    fields, access_group_ids = await _checked_fields(body, await _lookups(request, caller))
    if caller.user_id is None and await db.count_ownerless_workflows_named(fields["name"]):
        raise _field_error("name", _NAME_TAKEN, summary=_INVALID)
    try:
        workflow_id = await db.create_workflow(
            fields,
            owner_id=caller.user_id,
            owner_name=caller.username,
            updated_by=caller.username,
            access_group_ids=access_group_ids,
        )
    except ValueError:
        raise _field_error("name", _NAME_TAKEN, summary=_INVALID) from None
    await _audit(
        "jobs",
        "workflow.create",
        user=caller.username,
        detail=(
            f"created workflow {workflow_id} steps={len(fields['graph']['steps'])} visibility={fields['visibility']}"
            + (f" copy_of={body.from_workflow_id}" if body.from_workflow_id is not None else "")
        ),
        correlation_id=_corr_id(request),
    )
    return {"id": workflow_id, "version": 1}


async def _stale(request: Request, row: dict, caller: _Caller) -> HTTPException:
    described = (await _describe([row], await _lookups(request, caller)))[0]
    return HTTPException(
        status_code=409,
        detail={
            "message": (
                f"This workflow was changed by {row.get('updated_by') or 'someone'} at {row.get('updated_at')}. "
                "Review it and save again."
            ),
            "workflow": described,
        },
    )


@router.put("/{workflow_id}")
@scoped("workflow")
async def update_workflow(workflow_id: int, body: WorkflowUpdate, request: Request):
    """Edit a workflow (its owner or an admin). Its id, owner, sharing rows
    and every run are kept; a run that exists goes on from its own copy. A
    change that fails a check is refused whole and the stored one stays."""
    row, caller = await _require_workflow(request, workflow_id, edit=True)
    if int(row["version"]) != int(body.version):
        raise await _stale(request, row, caller)
    owner: tuple[int | None, str] | None = None
    if "owner_id" in body.model_fields_set and body.owner_id != row.get("owner_id"):
        if not caller.admin:
            raise HTTPException(403, "Only an admin can give a workflow a new owner")
        if body.owner_id is None:
            owner = (None, "")
        else:
            user = await db.get_user_by_id(body.owner_id) if 1 <= body.owner_id <= MAX_ID else None
            if not user:
                raise _field_error("owner_id", f"User {body.owner_id} does not exist.", summary=_INVALID)
            owner = (int(user["id"]), str(user["username"]))
    fields, access_group_ids = await _checked_fields(body, await _lookups(request, caller), row)
    owner_id = owner[0] if owner is not None else row.get("owner_id")
    if owner_id is None and await db.count_ownerless_workflows_named(fields["name"], exclude_id=workflow_id):
        raise _field_error("name", _NAME_TAKEN, summary=_INVALID)
    try:
        saved = await db.update_workflow(
            workflow_id,
            fields,
            expected_version=body.version,
            updated_by=caller.username,
            access_group_ids=access_group_ids if access_group_ids != row["access_group_ids"] else None,
            owner=owner,
        )
    except ValueError:
        raise _field_error("name", "The owner already has a workflow with this name.", summary=_INVALID) from None
    if not saved:
        # Changed or deleted by someone else since it was read above.
        row, caller = await _require_workflow(request, workflow_id, edit=True)
        raise await _stale(request, row, caller)
    await _audit(
        "jobs",
        "workflow.update",
        user=caller.username,
        detail=(
            f"updated workflow {workflow_id} version={body.version + 1} steps={len(fields['graph']['steps'])} "
            f"visibility={fields['visibility']}" + (f" owner_id={owner[0]}" if owner is not None else "")
        ),
        correlation_id=_corr_id(request),
    )
    return {"id": workflow_id, "version": body.version + 1}


@router.delete("/{workflow_id}")
@scoped("workflow")
async def delete_workflow(workflow_id: int, request: Request):
    """Delete a workflow (its owner or an admin). Its runs stay and go on."""
    row, caller = await _require_workflow(request, workflow_id, edit=True)
    if not await db.delete_workflow(workflow_id, expected_version=row["version"]):
        row, caller = await _require_workflow(request, workflow_id, edit=True)
        raise await _stale(request, row, caller)
    await _audit(
        "jobs",
        "workflow.delete",
        user=caller.username,
        detail=f"deleted workflow {workflow_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}
