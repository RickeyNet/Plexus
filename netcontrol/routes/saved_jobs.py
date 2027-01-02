"""Saved jobs: a job launch kept under a name and launched again in one step.

Endpoints (feature ``jobs``; sharing choices and writes also need ``jobs.write``):

    GET    /api/saved-jobs                  the saved jobs the caller may see
    GET    /api/saved-jobs/sharing-groups   access group ids and names for sharing
    GET    /api/saved-jobs/{id}             one, with its task's input schema
    POST   /api/saved-jobs                  create (from fields, or a copy of a job)
    PUT    /api/saved-jobs/{id}             edit (owner or admin)
    DELETE /api/saved-jobs/{id}             delete (owner or admin)
    POST   /api/saved-jobs/{id}/launch      launch it as the caller
    PUT    /api/saved-jobs/{id}/credential  the caller's own remembered credential

Who may see and use one: its owner, admins (and the server API token), the
members of the access groups it is shared with, or everyone, and for a
caller limited to some inventory groups only when every stored target is
readable (a dynamic group passes: it is resolved within the launcher's own
scope). Anything else answers the unknown-id 404. Only the owner or an admin
edits or deletes.

A saved job holds no credential. A launch builds a ``JobLaunch`` from the
stored fields plus the changes its ``prompt`` allows and hands it to
``netcontrol.routes.jobs.launch_from_request``, so every launch check runs
there, once, for the person launching. Saving runs the same checks without
the credential, for the person saving.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from routes.secret_resolver import extract_secret_names

import netcontrol.routes.state as state
from netcontrol import job_inputs, remote_jobs
from netcontrol.account_rules import API_TOKEN_USER
from netcontrol.db_errors import REFERENCE, client_error_for
from netcontrol.object_scope import ObjectScope, request_scope, scope_exempt, scoped
from netcontrol.routes.jobs import (
    JobLaunch,
    _require_job,
    job_clone_spec,
    launch_from_request,
    plan_launch,
    targets_visible,
)
from netcontrol.routes.playbooks import effective_input_schema
from netcontrol.routes.shared import (
    MappedUserRequest,
    _audit,
    _corr_id,
    _get_session,
    caller_is_admin,
    credential_session,
    require_any_feature,
    require_credential_access,
    require_owner_or_admin,
)

router = APIRouter(prefix="/api/saved-jobs")

_NOT_FOUND = "Saved job not found"
_EDIT_REFUSED = "Only the owner of a saved job or an admin can change it"
_TARGET_KEYS = ("inventory_group_id", "host_ids", "dynamic_group_id")


# ── Request bodies ───────────────────────────────────────────────────────────


class SavedJobPrompt(BaseModel):
    """The fields a launcher may change. Everything is off by default."""

    targets: bool = False
    template: bool = False
    priority: bool = False
    inputs: list[str] = Field(default_factory=list, max_length=200)

    model_config = ConfigDict(extra="forbid")


class SavedJobTargets(BaseModel):
    inventory_group_id: int | None = None
    host_ids: list[int] | None = Field(default=None, max_length=5000)
    dynamic_group_id: int | None = None
    ad_hoc_ips: list[str] | None = Field(default=None, max_length=500)

    model_config = ConfigDict(extra="forbid")


class _SavedJobFields(SavedJobTargets):
    run_from: remote_jobs.RunFrom = "central"
    name: str = Field(default="", max_length=80)
    description: str = Field(default="", max_length=500)
    playbook_id: int | None = None
    ansible_environment_id: int | None = Field(default=None, ge=0, le=2147483647, strict=True)
    template_id: int | None = None
    inputs: dict | None = None
    priority: int = Field(default=2, ge=0, le=4)
    commit: bool = False
    prompt: SavedJobPrompt = Field(default_factory=SavedJobPrompt)
    visibility: Literal["private", "groups", "everyone"] = "private"
    access_group_ids: list[int] = Field(default_factory=list, max_length=200)


class SavedJobCreate(_SavedJobFields):
    # A job to copy: every field the request does not send is the job's.
    from_job_id: int | None = None
    # The creator's own credential for it, remembered for their launches.
    credential_id: int | None = None


class SavedJobUpdate(_SavedJobFields):
    # The version the edit was made from.
    version: int
    # A new owner (admins only); ``null`` leaves it without one.
    owner_id: int | None = None


class SavedJobLaunch(BaseModel):
    # The version the launcher was shown.
    version: int
    run_from: remote_jobs.RunFrom | None = None
    confirmation: str | None = Field(default=None, min_length=1, max_length=1024)
    inspected: bool = Field(default=False, strict=True)
    commit: bool | None = None
    credential_id: int | None = None
    remember_credential: bool = True
    targets: SavedJobTargets | None = None
    template_id: int | None = None
    priority: int | None = Field(default=None, ge=0, le=4)
    inputs: dict | None = None

    model_config = ConfigDict(extra="forbid")


class SavedJobCredential(BaseModel):
    credential_id: int | None = None

    model_config = ConfigDict(extra="forbid")


# ── Who is asking ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Caller:
    # None: the server API token, which has no user row.
    user_id: int | None
    username: str
    admin: bool
    access_groups: frozenset[int]


async def _caller(request: Request) -> _Caller:
    session = _get_session(request)
    _role, groups = await job_inputs.user_permissions(session)
    return _Caller(
        user_id=int(session["user_id"]) if session else None,
        username=session["user"] if session else API_TOKEN_USER,
        admin=await caller_is_admin(request),
        access_groups=frozenset(groups),
    )


def _may_use(row: dict, caller: _Caller) -> bool:
    """See and use are one right (the Python form of
    ``routes.db.saved_jobs.saved_job_access_condition``)."""
    if caller.admin:
        return True
    if caller.user_id is not None and row.get("owner_id") == caller.user_id:
        return True
    if row.get("visibility") == "everyone":
        return True
    return row.get("visibility") == "groups" and bool(caller.access_groups & set(row.get("access_group_ids") or []))


def _may_edit(row: dict, caller: _Caller) -> bool:
    return caller.admin or (caller.user_id is not None and row.get("owner_id") == caller.user_id)


async def _targets_readable(scope: ObjectScope, row: dict) -> bool:
    return await targets_visible(scope, row, dynamic=True)


async def _require_saved_job(request: Request, saved_job_id: int, *, edit: bool = False) -> tuple[dict, _Caller]:
    """The saved job and the caller; 404 when unknown, not shared with the
    caller or (scoped caller) a stored target is not readable; 403 on
    ``edit`` for anyone but its owner or an admin."""
    caller = await _caller(request)
    row = await db.get_saved_job(saved_job_id, viewer_id=caller.user_id)
    if not row or not _may_use(row, caller):
        raise HTTPException(404, _NOT_FOUND)
    if not await _targets_readable(await request_scope(request), row):
        raise HTTPException(404, _NOT_FOUND)
    if edit and not _may_edit(row, caller):
        raise HTTPException(403, _EDIT_REFUSED)
    await db.relink_saved_job_playbooks([row])
    return row, caller


# ── What is missing ──────────────────────────────────────────────────────────


def _host_ids(row: dict) -> list[int]:
    out: list[int] = []
    for value in row.get("host_ids") or []:
        try:
            out.append(int(value))
        except TypeError, ValueError:
            continue
    return list(dict.fromkeys(out))


def _missing_references(row: dict, known_hosts: set[int], *, task_missing: bool) -> list[dict]:
    """Deleted objects, distinct from task inputs even when the names coincide."""
    problems: list[dict] = []
    if task_missing:
        problems.append({"field": "playbook_id", "message": f"Its task '{row.get('playbook_name') or ''}' was deleted"})
    if row.get("environment_missing"):
        problems.append({"field": "ansible_environment_id", "message": "Its Ansible environment was deleted"})
    if row.get("template_id") is None and row.get("template_name"):
        problems.append(
            {"field": "template_id", "message": f"Its instruction set '{row['template_name']}' was deleted"}
        )
    host_ids = _host_ids(row)
    missing = [h for h in host_ids if h not in known_hosts]
    if missing:
        problems.append({"field": "targets", "message": f"{len(missing)} of its hosts no longer exist"})
    elif (
        not host_ids
        and row.get("inventory_group_id") is None
        and row.get("dynamic_group_id") is None
        and row.get("target_name")
    ):
        problems.append({"field": "targets", "message": f"Its target group '{row['target_name']}' was deleted"})
    return problems


def _problems(row: dict, playbook: dict | None, known_hosts: set[int]) -> list[dict]:
    """What stops the saved job from being launched as stored: ``field``
    (``playbook_id``, ``template_id``, ``targets`` or an input name) and a
    ``message``. Nothing here is stored; an edit clears it."""
    problems = _missing_references(row, known_hosts, task_missing=playbook is None)
    if playbook is not None:
        try:
            schema = job_inputs.normalize_schema(effective_input_schema(playbook)[0])
            job_inputs.validate_inputs(schema, row.get("parameters") or {})
        except job_inputs.JobInputError as exc:
            problems += [{"field": name, "message": message} for name, message in sorted(exc.fields.items())]
    return problems


async def _describe(rows: list[dict], caller: _Caller, *, with_schema: bool = False) -> list[dict]:
    """``rows`` as the API answers them: the stored fields, ``can_edit``,
    ``problems`` and ``my_credential`` (the caller's own, never another
    user's). ``access_group_ids`` only for someone who may edit."""
    all_hosts = sorted({h for row in rows for h in _host_ids(row)})
    known_hosts = {int(h["id"]) for h in await db.get_hosts_by_ids(all_hosts)} if all_hosts else set()
    playbooks: dict[int, dict | None] = {}
    out = []
    for row in rows:
        playbook_id = row.get("playbook_id")
        if playbook_id is not None and playbook_id not in playbooks:
            playbooks[playbook_id] = await db.get_playbook(playbook_id)
        playbook = playbooks.get(playbook_id) if playbook_id is not None else None
        can_edit = _may_edit(row, caller)
        item = {
            key: row.get(key)
            for key in (
                "id",
                "name",
                "description",
                "owner_name",
                "visibility",
                "playbook_id",
                "playbook_name",
                "run_from",
                "inventory_group_id",
                "dynamic_group_id",
                "target_name",
                "host_ids",
                "ad_hoc_ips",
                "template_id",
                "template_name",
                "parameters",
                "priority",
                "commit",
                "prompt",
                "version",
                "created_at",
                "updated_at",
                "updated_by",
                "last_launched_at",
            )
        }
        item["can_edit"] = can_edit
        item["supports_sites"] = bool(playbook and remote_jobs.supports_sites(playbook))
        if caller.admin:
            item["ansible_environment_id"] = row.get("ansible_environment_id")
        item["problems"] = _problems(row, playbook, known_hosts)
        item["my_credential"] = (
            {"id": row["my_credential_id"], "name": row.get("my_credential_name") or ""}
            if row.get("my_credential_id") is not None
            else None
        )
        if can_edit:
            item["access_group_ids"] = row.get("access_group_ids") or []
        if with_schema:
            item["input_schema"] = effective_input_schema(playbook)[0] if playbook else []
        out.append(item)
    return out


# ── Saving ───────────────────────────────────────────────────────────────────


def _field_error(field: str, message: str, *, summary: str = "The saved job is not valid.") -> HTTPException:
    """422 with one message per field (the wire contract of the job inputs)."""
    return HTTPException(status_code=422, detail={"message": summary, "fields": {field: message}})


def _one_target(targets: SavedJobTargets) -> None:
    """422 unless ``targets`` names one of an inventory group, a host list
    or a dynamic group, or only ad-hoc addresses."""
    given = [key for key in _TARGET_KEYS if getattr(targets, key)]
    if len(given) > 1:
        raise _field_error("targets", "Choose one of an inventory group, a list of hosts or a dynamic group.")
    if not given and not any((ip or "").strip() for ip in targets.ad_hoc_ips or []):
        raise _field_error("targets", "Choose the hosts to run on.")


def _launch_request(
    playbook_id: int,
    targets: SavedJobTargets,
    *,
    template_id: int | None,
    ansible_environment_id: int | None,
    priority: int,
    inputs: dict,
    commit: bool,
    credential_id: int | None = None,
) -> JobLaunch:
    return JobLaunch(
        playbook_id=playbook_id,
        ansible_environment_id=ansible_environment_id,
        inventory_group_id=targets.inventory_group_id or None,
        host_ids=targets.host_ids or None,
        dynamic_group_id=targets.dynamic_group_id or None,
        ad_hoc_ips=targets.ad_hoc_ips or None,
        credential_id=credential_id,
        template_id=template_id,
        priority=priority,
        inputs=inputs,
        commit=commit,
    )


def _stored_launch(row: dict, *, credential_id: int | None = None) -> JobLaunch:
    """A schedule or workflow's request, with no launch-time overrides."""
    return _launch_request(
        int(row["playbook_id"]),
        SavedJobTargets(
            inventory_group_id=row.get("inventory_group_id"),
            host_ids=_host_ids(row) or None,
            dynamic_group_id=row.get("dynamic_group_id"),
            ad_hoc_ips=row.get("ad_hoc_ips"),
        ),
        template_id=row.get("template_id"),
        ansible_environment_id=row.get("ansible_environment_id"),
        priority=int(row.get("priority") or 0),
        inputs=row.get("parameters") or {},
        commit=bool(row.get("commit")),
        credential_id=credential_id,
    )


async def _checked_fields(request: Request, body: _SavedJobFields) -> dict:
    """The columns of a save, after the launch checks that need no
    credential passed for the person saving: the task's run rule (and its
    commit rule when commit is the saved mode), write access to every
    target, the inputs, host and group inputs in scope and every secret
    reference. A saved job its own author could not launch is refused."""
    name = body.name.strip()
    if not job_inputs.JOB_NAME_RE.match(name):
        raise _field_error("name", job_inputs.JOB_NAME_RULE)
    if body.playbook_id is None:
        raise _field_error("playbook_id", "Choose a task.")
    _one_target(body)
    template = None
    if body.template_id:
        template = await db.get_template(body.template_id)
        if not template:
            raise HTTPException(404, "Template not found")

    plan = await plan_launch(
        _launch_request(
            body.playbook_id,
            body,
            template_id=body.template_id or None,
            ansible_environment_id=body.ansible_environment_id,
            priority=body.priority,
            inputs=body.inputs or {},
            commit=body.commit,
        ),
        request,
        credential=False,
    )

    if body.run_from != "central" and not remote_jobs.supports_sites(plan.playbook):
        raise _field_error("run_from", "This task runs on Central only.")
    schema = job_inputs.normalize_schema(effective_input_schema(plan.playbook)[0])
    declared = {field["name"] for field in schema}
    prompt_inputs = list(dict.fromkeys(body.prompt.inputs))
    unknown = [n for n in prompt_inputs if n not in declared]
    if unknown:
        raise _field_error("prompt", f"The task has no input named '{unknown[0]}'.")

    access_group_ids: list[int] = []
    if body.visibility == "groups":
        access_group_ids = sorted(set(body.access_group_ids))
        unknown_groups = await job_inputs.unknown_access_groups(access_group_ids)
        if unknown_groups:
            raise _field_error("access_group_ids", f"Access group {unknown_groups[0]} does not exist.")

    target_name = ""
    inventory_group_id = None
    if body.host_ids:
        pass
    elif body.inventory_group_id:
        inventory_group_id = body.inventory_group_id
        target_name = str((await db.get_group(inventory_group_id) or {}).get("name") or "")
    elif plan.dynamic_group_id:
        target_name = str((await db.get_dynamic_group(plan.dynamic_group_id) or {}).get("name") or "")

    return {
        "name": name,
        "description": body.description.strip(),
        "visibility": body.visibility,
        "playbook_id": body.playbook_id,
        "ansible_environment_id": body.ansible_environment_id,
        "run_from": body.run_from,
        "playbook_name": plan.playbook.get("name") or "",
        "playbook_filename": plan.playbook.get("filename") or "",
        "inventory_group_id": inventory_group_id,
        "dynamic_group_id": plan.dynamic_group_id,
        "target_name": target_name,
        # A group is stored as the group: each launch runs on its hosts as they are then.
        "host_ids": plan.host_ids if body.host_ids else None,
        "ad_hoc_ips": plan.ad_hoc_ips,
        "template_id": body.template_id or None,
        "template_name": (template or {}).get("name") or "",
        # Before host, group and secret inputs are resolved: every launch
        # checks them again. A secret input is its name, never a value.
        "parameters": plan.inputs,
        "priority": plan.priority,
        "commit_mode": body.commit,
        "prompt_json": {
            "targets": body.prompt.targets,
            "template": body.prompt.template,
            "priority": body.prompt.priority,
            "inputs": prompt_inputs,
        },
        "access_group_ids": access_group_ids,
    }


_NAME_TAKEN = "You already have a saved job with this name."


def _unresolved_inputs(schema: list[dict], stored: dict) -> dict:
    """A job's stored inputs as a launch request sends them: a host or group
    as its id, a secret as its name."""
    out = dict(stored)
    for field in schema:
        value = out.get(field["name"])
        if field["type"] in ("host", "group") and isinstance(value, dict):
            out[field["name"]] = value.get("id")
        elif field["type"] == "secret" and isinstance(value, str):
            names = sorted(extract_secret_names([value]))
            if names:
                out[field["name"]] = names[0]
    return out


async def _from_job(request: Request, body: SavedJobCreate, caller: _Caller) -> SavedJobCreate:
    """``body`` with every field it does not send taken from job
    ``from_job_id``, for the job's launcher or an admin (the rule of Retry).
    The job's credential comes along only when it is the caller's own."""
    job = await _require_job(request, int(body.from_job_id or 0), write=True)
    await require_owner_or_admin(request, job.get("launched_by"))
    spec = job_clone_spec(job)
    sent = body.model_fields_set
    updates: dict = {}
    if "run_from" not in sent and job.get("remote_plan") and body.playbook_id in (None, spec["playbook_id"]):
        updates["run_from"] = json.loads(job["remote_plan"]).get("run_from", "assigned")
    if "playbook_id" not in sent:
        updates["playbook_id"] = spec["playbook_id"]
    if "ansible_environment_id" not in sent and body.playbook_id in (None, spec["playbook_id"]):
        updates["ansible_environment_id"] = spec.get("ansible_environment_id")
    if not sent & {*_TARGET_KEYS, "ad_hoc_ips"}:
        updates["ad_hoc_ips"] = spec["ad_hoc_ips"]
        if spec["host_ids"]:
            updates["host_ids"] = spec["host_ids"]
        elif spec["dynamic_group_id"]:
            updates["dynamic_group_id"] = spec["dynamic_group_id"]
        else:
            updates["inventory_group_id"] = spec["inventory_group_id"]
    if "template_id" not in sent:
        updates["template_id"] = spec["template_id"]
    if "priority" not in sent and spec.get("priority") is not None:
        updates["priority"] = max(0, min(4, int(spec["priority"])))
    if "inputs" not in sent:
        playbook = await db.get_playbook(int(updates.get("playbook_id") or body.playbook_id or 0))
        schema = job_inputs.normalize_schema(effective_input_schema(playbook)[0]) if playbook else []
        updates["inputs"] = _unresolved_inputs(schema, spec["parameters"] or {})
    if "credential_id" not in sent and spec["credential_id"] and caller.user_id is not None:
        cred = await db.get_credential_raw(spec["credential_id"], resolve_external=False)
        if cred and not cred.get("is_service") and cred.get("owner_id") == caller.user_id:
            updates["credential_id"] = spec["credential_id"]
    return body.model_copy(update=updates)


# ── Routes ───────────────────────────────────────────────────────────────────


async def _visible_saved_jobs(request: Request, caller: _Caller, saved_job_ids: set[int] | None = None) -> list[dict]:
    scope = await request_scope(request)
    return await db.list_saved_jobs(
        viewer_id=caller.user_id,
        user_id=None if caller.admin else caller.user_id,
        access_group_ids=caller.access_groups,
        group_ids=None if scope.unrestricted else scope.read_groups,
        saved_job_ids=saved_job_ids,
    )


@router.get("")
@scoped("list")
async def list_saved_jobs(request: Request):
    """The saved jobs the caller may see and use."""
    caller = await _caller(request)
    rows = await _visible_saved_jobs(request, caller)
    await db.relink_saved_job_playbooks(rows)
    return await _describe(rows, caller)


@router.get("/sharing-groups")
@scope_exempt("access group names for saved job editors; no inventory data")
async def saved_job_sharing_groups(request: Request):
    """Any existing access group can receive a share, as in _checked_fields."""
    await require_any_feature(request, "jobs.write")
    return await db.get_access_group_names()


@router.get("/{saved_job_id}")
@scoped("saved_job")
async def get_saved_job(saved_job_id: int, request: Request):
    """One saved job, with its task's input schema for a launch dialog."""
    row, caller = await _require_saved_job(request, saved_job_id)
    return (await _describe([row], caller, with_schema=True))[0]


@router.post("", status_code=201)
@scoped("hosts")
async def create_saved_job(body: SavedJobCreate, request: Request):
    """Create a saved job owned by the caller (by no one for the API token)."""
    caller = await _caller(request)
    if body.from_job_id is not None:
        body = await _from_job(request, body, caller)
    fields = await _checked_fields(request, body)
    access_group_ids = fields.pop("access_group_ids")
    credential_id = None
    if body.credential_id is not None and caller.user_id is not None:
        await require_credential_access(body.credential_id, session=credential_session(request))
        credential_id = body.credential_id
    if caller.user_id is None and await db.count_ownerless_saved_jobs_named(fields["name"]):
        raise _field_error("name", _NAME_TAKEN)
    try:
        saved_job_id = await db.create_saved_job(
            fields,
            owner_id=caller.user_id,
            owner_name=caller.username,
            updated_by=caller.username,
            access_group_ids=access_group_ids,
            credential_id=credential_id,
        )
    except ValueError:
        raise _field_error("name", _NAME_TAKEN) from None
    await _audit(
        "jobs",
        "saved_job.create",
        user=caller.username,
        detail=f"created saved job {saved_job_id} '{fields['name']}' visibility={fields['visibility']}",
        correlation_id=_corr_id(request),
    )
    return {"id": saved_job_id, "version": 1}


def _stale(row: dict, described: dict, action: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "message": (
                f"This saved job was changed by {row.get('updated_by') or 'someone'} at {row.get('updated_at')}. "
                f"Review it and {action} again."
            ),
            "saved_job": described,
        },
    )


async def _require_version(row: dict, caller: _Caller, version: int, action: str) -> None:
    if int(row["version"]) != int(version):
        raise _stale(row, (await _describe([row], caller, with_schema=True))[0], action)


@router.put("/{saved_job_id}")
@scoped("saved_job")
async def update_saved_job(saved_job_id: int, body: SavedJobUpdate, request: Request):
    """Edit a saved job (its owner or an admin). Its id, owner, every user's
    remembered credential and the link from earlier jobs are kept."""
    row, caller = await _require_saved_job(request, saved_job_id, edit=True)
    await _require_version(row, caller, body.version, "save")
    if "ansible_environment_id" not in body.model_fields_set and body.playbook_id == row.get("playbook_id"):
        body.ansible_environment_id = row.get("ansible_environment_id")
    if "run_from" not in body.model_fields_set and body.playbook_id == row.get("playbook_id"):
        body.run_from = row.get("run_from", "central")
    owner: tuple[int | None, str] | None = None
    if "owner_id" in body.model_fields_set and body.owner_id != row.get("owner_id"):
        if not caller.admin:
            raise HTTPException(403, "Only an admin can give a saved job a new owner")
        if body.owner_id is None:
            owner = (None, "")
        else:
            user = await db.get_user_by_id(body.owner_id)
            if not user:
                raise _field_error("owner_id", f"User {body.owner_id} does not exist.")
            owner = (int(user["id"]), str(user["username"]))
    fields = await _checked_fields(request, body)
    access_group_ids = fields.pop("access_group_ids")
    owner_id = owner[0] if owner is not None else row.get("owner_id")
    if owner_id is None and await db.count_ownerless_saved_jobs_named(fields["name"], exclude_id=saved_job_id):
        raise _field_error("name", _NAME_TAKEN)
    try:
        saved = await db.update_saved_job(
            saved_job_id,
            fields,
            expected_version=body.version,
            updated_by=caller.username,
            access_group_ids=access_group_ids,
            owner=owner,
        )
    except ValueError:
        raise _field_error("name", "The owner already has a saved job with this name.") from None
    if not saved:
        # Changed or deleted by someone else since it was read above.
        row, caller = await _require_saved_job(request, saved_job_id, edit=True)
        raise _stale(row, (await _describe([row], caller, with_schema=True))[0], "save")
    await _audit(
        "jobs",
        "saved_job.update",
        user=caller.username,
        detail=(
            f"updated saved job {saved_job_id} '{fields['name']}' version={body.version + 1} "
            f"visibility={fields['visibility']}" + (f" owner='{owner[1]}'" if owner is not None else "")
        ),
        correlation_id=_corr_id(request),
    )
    return {"id": saved_job_id, "version": body.version + 1}


@router.delete("/{saved_job_id}")
@scoped("saved_job")
async def delete_saved_job(saved_job_id: int, request: Request):
    """Delete a saved job (its owner or an admin). Jobs launched from it
    keep running and lose the link."""
    row, caller = await _require_saved_job(request, saved_job_id, edit=True)
    if not await db.delete_saved_job(saved_job_id):
        raise HTTPException(404, _NOT_FOUND)
    await _audit(
        "jobs",
        "saved_job.delete",
        user=caller.username,
        detail=f"deleted saved job {saved_job_id} '{row['name']}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


def _refuse_locked(row: dict, body: SavedJobLaunch) -> None:
    """422 naming every field the request sends a value for that is not open
    at launch. Never silently ignored."""
    prompt = row.get("prompt") or {}
    sent = body.model_fields_set
    refused: dict[str, str] = {}
    locked = "This saved job does not let it be changed at launch."
    if body.targets is not None and not prompt.get("targets"):
        refused["targets"] = locked
    if "template_id" in sent and not prompt.get("template"):
        refused["template_id"] = locked
    if body.priority is not None and not prompt.get("priority"):
        refused["priority"] = locked
    open_inputs = set(prompt.get("inputs") or [])
    for name in sorted(body.inputs or {}):
        if name not in open_inputs:
            refused[str(name)] = locked
    if refused:
        raise HTTPException(
            status_code=422,
            detail={"message": "The request changes a field this saved job keeps fixed.", "fields": refused},
        )


async def _launch_credential(request: Request, row: dict, body: SavedJobLaunch) -> int | None:
    """The credential of a launch: the one the request names (the launch
    checks it is the caller's own), else the one the caller remembered for
    this saved job, else the default credential when the caller owns it
    (``None``: the launch takes the default, as any launch does). 422
    naming ``credential_id`` when there is none."""
    if body.credential_id is not None:
        return body.credential_id
    if row.get("my_credential_id") is not None:
        return int(row["my_credential_id"])
    default_id = state.AUTH_CONFIG.get("default_credential_id")
    if default_id and isinstance(default_id, (int, str)):
        session = _get_session(request)
        cred = await db.get_credential_raw(int(default_id), resolve_external=False)
        if cred and not cred.get("is_service") and (session is None or cred.get("owner_id") == session.get("user_id")):
            return None
    raise _field_error(
        "credential_id",
        "Choose one of your credentials for this saved job",
        summary="This saved job needs a credential of yours.",
    )


@router.post("/{saved_job_id}/preview")
@scoped("saved_job")
async def preview_saved_job(saved_job_id: int, body: SavedJobLaunch, request: Request):
    return await launch_saved_job_from_request(saved_job_id, body, request, preview=True)


@router.post("/{saved_job_id}/launch", status_code=201)
@scoped("saved_job")
async def launch_saved_job(saved_job_id: int, body: SavedJobLaunch, request: Request):
    """Launch the saved job as the caller: an ordinary job, launched by
    them, with their own credential, after every check a launch makes."""
    return await launch_saved_job_from_request(saved_job_id, body, request)


async def launch_saved_job_from_request(
    saved_job_id: int, body: SavedJobLaunch, request: Request, *, chat_context: str = "", preview: bool = False
) -> dict:
    """Chat uses the same checks, but needs an explicit remembered choice:
    never silently substitute a default credential for a chat user."""
    row, caller = await _require_saved_job(request, saved_job_id)
    await _require_version(row, caller, body.version, "launch")
    _refuse_locked(row, body)
    if isinstance(request, MappedUserRequest) and row.get("my_credential_id") is None:
        raise _field_error("credential_id", "Choose a credential for this saved job in Plexus first.")

    # What is gone and was not replaced by the request stops the launch. A
    # missing or unfit input is refused per field by the launch itself.
    replaced = {"targets"} if body.targets is not None else set()
    if "template_id" in body.model_fields_set:
        replaced.add("template_id")
    playbook = await db.get_playbook(row["playbook_id"]) if row.get("playbook_id") is not None else None
    known_hosts = {int(h["id"]) for h in await db.get_hosts_by_ids(_host_ids(row))} if _host_ids(row) else set()
    for problem in _missing_references(row, known_hosts, task_missing=playbook is None):
        if problem["field"] not in replaced:
            raise HTTPException(status_code=409, detail={"message": problem["message"], "field": problem["field"]})

    targets = body.targets
    if targets is None:
        targets = SavedJobTargets(
            inventory_group_id=row.get("inventory_group_id"),
            host_ids=_host_ids(row) or None,
            dynamic_group_id=row.get("dynamic_group_id"),
            ad_hoc_ips=row.get("ad_hoc_ips"),
        )
    _one_target(targets)
    launch = _launch_request(
        int(row["playbook_id"]),
        targets,
        template_id=body.template_id if "template_id" in body.model_fields_set else row.get("template_id"),
        ansible_environment_id=row.get("ansible_environment_id"),
        priority=body.priority if body.priority is not None else int(row.get("priority") or 0),
        inputs={**(row.get("parameters") or {}), **(body.inputs or {})},
        commit=body.commit if body.commit is not None else bool(row.get("commit")),
        credential_id=await _launch_credential(request, row, body),
    )
    launch.run_from = body.run_from or row.get("run_from", "central")
    saved_job = {"id": saved_job_id, "name": row["name"], "version": row["version"]}
    try:
        if preview:
            return await remote_jobs.launch(launch, request, saved_job=saved_job)
        if body.confirmation:
            result = await remote_jobs.launch(launch, request, body.confirmation, body.inspected, saved_job=saved_job)
        else:
            result = await launch_from_request(launch, request, saved_job=saved_job, audit_context=chat_context)
    except HTTPException:
        raise
    except Exception as exc:
        # Deleted while this launch was being checked: the job row could not
        # name it. Nothing was queued.
        if client_error_for(exc) is not REFERENCE or await db.get_saved_job(saved_job_id) is not None:
            raise
        raise HTTPException(404, _NOT_FOUND) from exc

    # After the job is stored: a restart in between leaves a queued job and,
    # at worst, a credential that is asked for once more.
    if body.remember_credential and body.credential_id is not None and caller.user_id is not None:
        await db.set_saved_job_credential(saved_job_id, caller.user_id, body.credential_id)
    await db.mark_saved_job_launched(saved_job_id)
    return {**result, "saved_job_id": saved_job_id}


@router.put("/{saved_job_id}/credential")
@scoped("saved_job")
async def set_saved_job_credential(saved_job_id: int, body: SavedJobCredential, request: Request):
    """Remember (``null``: forget) the caller's own credential for the saved job."""
    _row, caller = await _require_saved_job(request, saved_job_id)
    if caller.user_id is None:
        raise HTTPException(400, "The API token has no remembered credential; send credential_id with the launch")
    name = ""
    if body.credential_id is not None:
        cred = await require_credential_access(body.credential_id, session=credential_session(request))
        name = str(cred.get("name") or "")
    if not await db.set_saved_job_credential(saved_job_id, caller.user_id, body.credential_id):
        raise HTTPException(404, _NOT_FOUND)
    return {"my_credential": {"id": body.credential_id, "name": name} if body.credential_id is not None else None}
