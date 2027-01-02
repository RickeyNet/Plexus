"""Job schedules: a saved job or a workflow run once or on a calendar, as
its creator.

Endpoints (feature ``jobs``; ``GET`` needs ``jobs``, the rest ``jobs.write``):

    POST   /api/job-schedules/preview      the next starts of a rule; stores nothing
    GET    /api/job-schedules/notification-channels   the channels a schedule may name
    GET    /api/job-schedules              the caller's schedules (an admin: everyone's), each with its last run
    GET    /api/job-schedules/{id}         one, with its next starts and its last run
    GET    /api/job-schedules/{id}/runs    its history: each due start and what became of it
    POST   /api/job-schedules              create, for a saved job the caller may launch or a workflow they may start
    PUT    /api/job-schedules/{id}         edit (its creator only)
    POST   /api/job-schedules/{id}/pause   pause (its creator or an admin)
    POST   /api/job-schedules/{id}/resume  resume after review (its creator only)
    DELETE /api/job-schedules/{id}         archive (its creator or an admin)

A schedule belongs to the signed-in person who made it and runs as them:
the server API token cannot make one. Sharing a saved job shares none of
its schedules. Anyone but the creator or an admin gets the unknown-id 404,
and so does an admin limited to inventory groups the saved job's targets
are outside of. Only the creator edits or resumes; an admin may read, pause
and archive. The credential is shown to the creator alone.

Saving and resuming run every launch check for the creator, with the
credential they chose (``plan_launch``), and refuse a saved job that asks
for anything at launch or holds addresses outside the inventory: nobody is
there to answer when a schedule runs.

A workflow's schedule (``target_kind`` ``workflow``) follows the same
rules. Saving and resuming run every check of a start by hand for the
creator (``workflow_runs.check_start``) with their credential for every
step, and refuse a workflow that asks for an input at its start. A due
start makes one workflow run; the schedule waits for the whole run, and its
history and notice say how the run ended, not how each step did.

The times come from ``netcontrol.job_schedule_calendar``, counted from the
database clock. Deleting is archiving: the row stays and never runs again.
This module stores and shows schedules; the due starts are decided, and
their jobs made, by ``netcontrol.job_schedule_dispatch``, which a saved
change wakes.

A schedule may name notification channels (``notify_channel_ids``) that
hear when a run fails, ends partly done, is cancelled or cannot start, and
with ``notify_on_success`` when it succeeds
(``netcontrol.job_schedule_notices``). Only its creator chooses them, from
the configured channels, of which a caller is given the id, name and type
and never a destination or a secret.
"""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

import netcontrol.routes.state as state
from netcontrol import job_inputs
from netcontrol.job_schedule_calendar import (
    CRON_MAX_LENGTH,
    CompiledRule,
    ScheduleRuleError,
    compile_rule,
    next_occurrences,
    once_refusal,
)
from netcontrol.object_scope import request_scope, scope_exempt, scoped
from netcontrol.organization import OrganizationValueError, clean_time_zone
from netcontrol.routes.jobs import LaunchPlan, announce_schedule_cancellation, job_visible, plan_launch
from netcontrol.routes.saved_jobs import (
    _Caller,
    _caller,
    _host_ids,
    _problems,
    _require_saved_job,
    _require_version,
    _stored_launch,
)
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    credential_session,
    require_credential_access,
    unattended_refusal,
)
from netcontrol.schedule_wake import ScheduleWake

router = APIRouter(prefix="/api/job-schedules")

# Set when a schedule is saved or resumed, so the pass that decides due
# starts looks at once instead of at its next turn.
DISPATCH_WAKE = ScheduleWake()

_NOT_FOUND = "Schedule not found"
_CREATOR_ONLY = "Only the person who made a schedule can change or resume it"
_ARCHIVED = "This schedule was deleted and cannot be changed"
_INVALID = "The schedule is not valid."
# How many starts a preview shows (a one-time schedule has one).
PREVIEW_RUNS = 5
# How many notification channels a schedule may name.
MAX_NOTIFY_CHANNELS = 20


# ── Request bodies ───────────────────────────────────────────────────────────


class ScheduleRule(BaseModel):
    """A rule of ``netcontrol.job_schedule_calendar``: ``kind`` and the keys
    that kind takes. The calendar module checks the values."""

    kind: str = Field(max_length=20)
    date: str | None = Field(default=None, max_length=10)
    time: str | None = Field(default=None, max_length=5)
    minute: int | None = None
    weekdays: list[int] | None = Field(default=None, max_length=7)
    day: int | None = None
    expression: str | None = Field(default=None, max_length=CRON_MAX_LENGTH)

    model_config = ConfigDict(extra="forbid")


class SchedulePreview(BaseModel):
    time_zone: str = Field(max_length=64)
    rule: ScheduleRule

    model_config = ConfigDict(extra="forbid")


class _ScheduleFields(SchedulePreview):
    name: str = Field(default="", max_length=80)
    # The version the creator was shown: of the saved job, or of the
    # workflow for a workflow's schedule.
    saved_job_version: int | None = None
    workflow_version: int | None = None
    # One of the creator's own credentials.
    credential_id: int
    # Needed when the saved job commits changes: schedule and commit.
    confirm_commit: bool = False
    # The notification channels that hear when a run fails, ends partly
    # done, is cancelled or cannot start; with notify_on_success also when
    # it succeeds. Left out of an edit: kept as they are.
    notify_channel_ids: list[str] | None = Field(default=None, max_length=MAX_NOTIFY_CHANNELS)
    notify_on_success: bool | None = None


class ScheduleCreate(_ScheduleFields):
    # Exactly one of the two: what the schedule starts.
    saved_job_id: int | None = None
    workflow_id: int | None = None


class ScheduleUpdate(_ScheduleFields):
    # The revision the edit was made from.
    revision: int


class ScheduleResume(BaseModel):
    revision: int
    saved_job_version: int | None = None
    workflow_version: int | None = None
    confirm_commit: bool = False

    model_config = ConfigDict(extra="forbid")


# ── Errors ───────────────────────────────────────────────────────────────────


def _fields_error(fields: dict[str, str]) -> HTTPException:
    """422 with one message per field (the wire contract of the job inputs)."""
    return HTTPException(status_code=422, detail={"message": _INVALID, "fields": fields})


# ── Time ─────────────────────────────────────────────────────────────────────


def _zone(name: str | None) -> zoneinfo.ZoneInfo:
    """The IANA zone ``name``; 422 naming ``time_zone`` otherwise. Never the
    server's own zone and never a silent UTC."""
    try:
        clean = clean_time_zone(name)
    except OrganizationValueError as exc:
        raise _fields_error({"time_zone": exc.message}) from None
    if not clean:
        raise _fields_error({"time_zone": "Choose a time zone, such as America/New_York or UTC."})
    try:
        return zoneinfo.ZoneInfo(clean)
    except zoneinfo.ZoneInfoNotFoundError, ValueError, OSError:
        raise _fields_error({"time_zone": f"The time zone '{clean}' is not available on this server."}) from None


def _timing(time_zone: str | None, rule: dict, after: datetime) -> tuple[zoneinfo.ZoneInfo, CompiledRule]:
    """The zone and the checked rule; 422 with a message per field for a bad
    zone or rule, a rule that could never run, or a one-time rule that is
    not in the future or names a time the clock skips."""
    zone = _zone(time_zone)
    try:
        compiled = compile_rule(rule)
    except ScheduleRuleError as exc:
        raise _fields_error(exc.fields) from None
    refusal = once_refusal(compiled, zone, after)
    if refusal:
        raise _fields_error(refusal)
    return zone, compiled


def _runs(compiled: CompiledRule, zone: zoneinfo.ZoneInfo, after: datetime) -> dict:
    """``next_runs`` (local time, offset and UTC of each) and ``skipped``
    (local times before the last of them that the clock jumps over)."""
    skipped: list[dict] = []
    count = 1 if compiled.once is not None else PREVIEW_RUNS
    runs = next_occurrences(compiled, zone, after, count, skipped=skipped)
    return {"next_runs": [run.as_dict() for run in runs], "skipped": skipped}


def _first_due(compiled: CompiledRule, zone: zoneinfo.ZoneInfo, after: datetime) -> str:
    """The first start strictly after ``after``, as stored; 422 when there is none."""
    runs = next_occurrences(compiled, zone, after, 1)
    if not runs:
        raise _fields_error({"kind": "This schedule would never run."})
    return runs[0].utc.isoformat()


def _instant(text: object) -> datetime | None:
    """A stored UTC instant, or None."""
    if not isinstance(text, str) or not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _count_from(row: dict | None = None) -> datetime:
    """The instant a schedule's next start must come after: the database
    clock, or the last start already used up when that is later, so a clock
    set back never runs a start twice."""
    now = await db.database_utc_now()
    consumed = _instant((row or {}).get("last_consumed_utc"))
    return max(now, consumed) if consumed is not None else now


# ── Who is asking ────────────────────────────────────────────────────────────


def _is_creator(row: dict, caller: _Caller) -> bool:
    return caller.user_id is not None and row.get("creator_id") == caller.user_id


async def _run_as(request: Request) -> _Caller:
    """The signed-in caller a schedule would run as; 403 for the server API
    token and for an account that may run nothing unattended."""
    caller = await _caller(request)
    if caller.user_id is None:
        raise HTTPException(403, "A schedule runs as the person who made it. Sign in as a user to schedule a job.")
    user = await db.get_user_by_id(caller.user_id)
    refusal = unattended_refusal(user)
    if refusal:
        raise HTTPException(403, f"A schedule runs without you signed in, and your account {refusal}.")
    if (user or {}).get("must_change_password"):
        raise HTTPException(403, "Change your password before you schedule a job.")
    return caller


async def _require_schedule(request: Request, schedule_id: int, *, creator_only: bool = False) -> tuple[dict, _Caller]:
    """The schedule and the caller. 404 when unknown, someone else's (for a
    caller who is not an admin) or, for an admin who did not make it, when
    its saved job is out of their object scope (a workflow's schedule: when
    the admin is limited to some inventory groups at all). 403 on ``creator_only`` for
    an admin who did not make it."""
    caller = await _caller(request)
    row = await db.get_job_schedule(schedule_id)
    if not row:
        raise HTTPException(404, _NOT_FOUND)
    mine = _is_creator(row, caller)
    if not mine:
        if not caller.admin:
            raise HTTPException(404, _NOT_FOUND)
        if row.get("target_kind") == "workflow" or row.get("saved_job_id") is None:
            # A workflow's schedule has no targets of its own, and neither has one whose saved job is gone.
            # Nothing is left to check a limited caller against.
            if not (await request_scope(request)).unrestricted:
                raise HTTPException(404, _NOT_FOUND)
        else:
            try:
                await _require_saved_job(request, int(row["saved_job_id"]))
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                raise HTTPException(404, _NOT_FOUND) from None
        if creator_only:
            raise HTTPException(403, _CREATOR_ONLY)
    return row, caller


# ── What the creator reviewed ────────────────────────────────────────────────

_COPY_HINT = "Copy it to a saved job of your own that fixes this, then schedule the copy."


async def _reviewed(
    request: Request,
    caller: _Caller,
    saved_job_id: int,
    saved_job_version: int,
    credential_id: int | None,
    confirm_commit: bool,
) -> dict:
    """The reference columns of a schedule, after every check of ``review``."""
    fields, _plan, _row = await review(request, caller, saved_job_id, saved_job_version, credential_id, confirm_commit)
    return fields


async def review(
    request: Request,
    caller: _Caller,
    saved_job_id: int,
    saved_job_version: int,
    credential_id: int | None,
    confirm_commit: bool,
) -> tuple[dict, LaunchPlan, dict]:
    """Every check that the caller could launch the saved job as it is
    stored, unattended, with ``credential_id``: it is shared with them and
    in their scope, it is the version they were shown, it asks for nothing
    at launch, every target is an inventory host or group, nothing it needs
    was deleted, the credential is their own, and the launch checks pass
    (task run and commit rules, write access to every target, inputs,
    secrets). Raises the refusal; else the reference columns of a schedule,
    the checked launch and the saved job's row.

    Saving and resuming a schedule ask it for the signed-in creator; each
    due start asks it again for the creator as they are then
    (``netcontrol.job_schedule_dispatch``)."""
    row, _ = await _require_saved_job(request, saved_job_id)
    await _require_version(row, caller, saved_job_version, "schedule it")
    if row.get("run_from", "central") != "central":
        raise _fields_error({"saved_job_id": "Choose a Central saved job. Poller destinations need a signed-in review."})

    prompt = row.get("prompt") or {}
    refused: dict[str, str] = {}
    asks = "This saved job asks for {what} at launch, and nobody is there when a schedule runs. " + _COPY_HINT
    if prompt.get("targets"):
        refused["targets"] = asks.format(what="its targets")
    if prompt.get("template"):
        refused["template_id"] = asks.format(what="its instruction set")
    if prompt.get("priority"):
        refused["priority"] = asks.format(what="its priority")
    for name in prompt.get("inputs") or []:
        refused[str(name)] = asks.format(what="this input")
    if row.get("ad_hoc_ips"):
        refused["targets"] = (
            "This saved job runs on addresses outside the inventory. A schedule needs inventory hosts or a group. "
            + _COPY_HINT
        )
    playbook = await db.get_playbook(row["playbook_id"]) if row.get("playbook_id") is not None else None
    host_ids = _host_ids(row)
    known_hosts = {int(h["id"]) for h in await db.get_hosts_by_ids(host_ids)} if host_ids else set()
    for problem in _problems(row, playbook, known_hosts):
        refused.setdefault(problem["field"], problem["message"])
    if refused:
        raise HTTPException(
            status_code=422,
            detail={"message": "This saved job cannot be scheduled as it is.", "fields": refused},
        )
    if playbook is None:
        raise _fields_error({"playbook_id": "Its task was deleted"})

    if row.get("commit") and not confirm_commit:
        raise _fields_error(
            {"confirm_commit": "This saved job commits changes to devices. Confirm that the schedule may commit."}
        )
    if credential_id is None:
        raise _fields_error({"credential_id": "Its credential was deleted. Choose one of your credentials."})
    # The caller's own personal credential: never a service one, never another user's.
    await require_credential_access(credential_id, session=credential_session(request))

    plan = await plan_launch(_stored_launch(row, credential_id=credential_id), request)
    fields = {
        "saved_job_id": int(row["id"]),
        "saved_job_name": row.get("name") or "",
        "saved_job_version": int(row["version"]),
        "playbook_id": int(row["playbook_id"]),
        "template_sha256": await db.get_template_digest(row.get("template_id")),
        "credential_id": int(credential_id),
    }
    return fields, plan, row


async def review_workflow(
    request: Request,
    workflow_id: int,
    workflow_version: int | None,
    credential_id: int | None,
    confirm_commit: bool,
):
    """``review`` for a workflow: every check of a start by hand for the
    caller (``workflow_runs.check_start``), with ``credential_id`` (their
    own) for every step and nothing asked at the start. Raises the
    refusal; else the reference columns of a schedule and the checked
    start."""
    # Imported here: workflow_runs reaches this module again through the notices.
    from netcontrol.routes.workflow_runs import WorkflowStart, check_start
    from netcontrol.routes.workflows import _require_workflow

    # Unknown, or not shared with the caller, before anything else is said about it.
    await _require_workflow(request, workflow_id)
    if workflow_version is None or workflow_version < 1:
        raise _fields_error({"workflow_version": "Send the version of the workflow you reviewed."})
    if credential_id is None:
        raise _fields_error({"credential_id": "Its credential was deleted. Choose one of your credentials."})
    # The caller's own personal credential: never a service one, never another user's.
    await require_credential_access(credential_id, session=credential_session(request))
    try:
        checked = await check_start(
            request,
            workflow_id,
            WorkflowStart(version=workflow_version, commit_confirmed=confirm_commit, credential_id=credential_id),
        )
    except HTTPException as exc:
        detail: dict = exc.detail if isinstance(exc.detail, dict) else {}
        if exc.status_code == 422 and detail.get("commit_steps"):
            raise _fields_error(
                {"confirm_commit": "This workflow commits changes to devices. Confirm that the schedule may commit."}
            ) from None
        if exc.status_code == 422 and any(str(k).startswith("inputs") for k in detail.get("fields") or {}):
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "This workflow cannot be scheduled as it is.",
                    "fields": {
                        "workflow_id": (
                            "This workflow asks for an input at its start, and nobody is there when a schedule "
                            "runs. Give every input a default value, then schedule it."
                        )
                    },
                },
            ) from None
        raise
    if any(s.get("spec", {}).get("destinations") for s in checked.steps):
        raise _fields_error({"workflow_id": "Choose Central for scheduled steps. Poller destinations need review."})
    fields = {
        "target_kind": "workflow",
        "workflow_id": int(checked.workflow["id"]),
        "workflow_name": checked.workflow.get("name") or "",
        "workflow_version": int(checked.workflow["version"]),
        "workflow_commits": bool(checked.committing),
        "credential_id": int(credential_id),
    }
    return fields, checked


async def _reviewed_target(
    request: Request,
    caller: _Caller,
    row: dict,
    saved_job_version: int | None,
    workflow_version: int | None,
    credential_id: int | None,
    confirm_commit: bool,
) -> dict:
    """The reference columns of schedule ``row`` after the review of what
    it starts; 409 when that was deleted."""
    if row.get("target_kind") == "workflow":
        if row.get("workflow_deleted"):
            raise HTTPException(409, "Its workflow was deleted. Delete this schedule and schedule another workflow.")
        fields, _checked = await review_workflow(
            request, int(row["workflow_id"]), workflow_version, credential_id, confirm_commit
        )
        return fields
    if row.get("saved_job_id") is None:
        raise HTTPException(409, "Its saved job was deleted. Delete this schedule and schedule another saved job.")
    if saved_job_version is None:
        raise _fields_error({"saved_job_version": "Send the version of the saved job you reviewed."})
    return await _reviewed(request, caller, int(row["saved_job_id"]), saved_job_version, credential_id, confirm_commit)


def _name(raw: str) -> str:
    name = raw.strip()
    if not job_inputs.JOB_NAME_RE.match(name):
        raise _fields_error({"name": job_inputs.JOB_NAME_RULE})
    return name


# ── Notification channels ────────────────────────────────────────────────────


def _channels() -> list[dict]:
    """The configured notification channels as a schedule's creator may see
    them: id, name, type and whether it is on. Never where one sends to."""
    return [
        {"id": str(c.id), "name": str(c.name), "type": str(c.type), "enabled": bool(c.enabled)}
        for c in state.NOTIFICATION_CHANNELS
    ]


def _notify_fields(body: _ScheduleFields, row: dict | None = None) -> dict:
    """The notice columns a create or an edit stores. A field the request
    leaves out keeps what ``row`` (the schedule edited) has; a new schedule
    names no channel. 422 when a channel named now is not a configured one
    (a channel the schedule already had and that was removed since may
    stay: it gets nothing)."""
    kept = [str(c) for c in (row or {}).get("notify_channel_ids") or []]
    fields: dict = {}
    if body.notify_channel_ids is not None or row is None:
        ids = list(dict.fromkeys(str(c).strip() for c in body.notify_channel_ids or [] if str(c).strip()))
        known = {c["id"] for c in _channels()}
        if any(c not in known and c not in kept for c in ids):
            raise _fields_error({"notify_channel_ids": "Choose notification channels from the list"})
        fields["notify_channel_ids"] = ids
    if body.notify_on_success is not None or row is None:
        fields["notify_on_success"] = bool(body.notify_on_success)
    return fields


# ── What the API answers ─────────────────────────────────────────────────────


def _describe(row: dict, caller: _Caller, now: datetime) -> dict:
    """A schedule as the API answers it. ``next_runs`` only while it is
    enabled; ``credential`` only for its creator; ``problems`` says what
    needs the creator's attention."""
    mine = _is_creator(row, caller)
    item = {
        key: row.get(key)
        for key in (
            "id",
            "name",
            "creator_name",
            "saved_job_id",
            "saved_job_name",
            "saved_job_version",
            "target_kind",
            "workflow_name",
            "workflow_version",
            "time_zone",
            "rule",
            "state",
            "reason",
            "revision",
            "next_due_utc",
            "last_consumed_utc",
            "created_at",
            "updated_at",
            "updated_by",
        )
    }
    workflow = row.get("target_kind") == "workflow"
    item["workflow_id"] = row.get("workflow_id") if workflow and not row.get("workflow_deleted") else None
    item["commit"] = bool(row.get("workflow_commits") if workflow else row.get("saved_job_commit"))
    chosen = [str(c) for c in row.get("notify_channel_ids") or []]
    item["notify_channel_ids"] = chosen
    item["notify_on_success"] = bool(row.get("notify_on_success"))
    item["can_edit"] = mine and row.get("state") != "archived"
    item["credential"] = (
        {"id": row["credential_id"], "name": row.get("credential_name") or ""}
        if mine and row.get("credential_id") is not None
        else None
    )
    problems: list[dict] = []
    current = row.get("workflow_current_version" if workflow else "saved_job_current_version")
    reviewed = row.get("workflow_version" if workflow else "saved_job_version")
    item["needs_review"] = current is not None and int(current) != int(reviewed or 0)
    if row.get("state") != "archived":
        if workflow:
            if row.get("workflow_deleted"):
                problems.append({"field": "workflow_id", "message": "Its workflow was deleted"})
            elif item["needs_review"]:
                problems.append(
                    {"field": "workflow_version", "message": "Its workflow was changed after the schedule was reviewed"}
                )
        elif row.get("saved_job_id") is None:
            problems.append({"field": "saved_job_id", "message": "Its saved job was deleted"})
        elif item["needs_review"]:
            problems.append(
                {"field": "saved_job_version", "message": "Its saved job was changed after the schedule was reviewed"}
            )
        if row.get("credential_id") is None:
            problems.append({"field": "credential_id", "message": "Its credential was deleted"})
        usable = {c["id"] for c in _channels() if c["enabled"]}
        if any(c not in usable for c in chosen):
            problems.append(
                {
                    "field": "notify_channel_ids",
                    "message": "A notification channel it names was removed or turned off and gets no notice",
                }
            )
    item["next_runs"], item["skipped"] = [], []
    if row.get("state") == "enabled":
        consumed = _instant(row.get("last_consumed_utc"))
        after = max(now, consumed) if consumed is not None else now
        try:
            item.update(_runs(compile_rule(row.get("rule")), zoneinfo.ZoneInfo(str(row.get("time_zone") or "")), after))
        except ScheduleRuleError:
            problems.append({"field": "kind", "message": "Its repeat rule can no longer be read"})
        except zoneinfo.ZoneInfoNotFoundError, ValueError, OSError:
            problems.append(
                {"field": "time_zone", "message": f"The time zone '{row.get('time_zone')}' is not available"}
            )
    item["problems"] = problems
    return item


def _last_run(run: dict | None) -> dict | None:
    """The latest start of a schedule as its list shows it: when it was due
    and what became of it (``job_status``: of its job or, for a workflow's
    schedule, of the whole workflow run). Never the job's number: whether the caller may
    see that job is checked where the history is read."""
    if not run:
        return None
    reason = run.get("reason") or ""
    return {
        "due_utc": run["due_utc"],
        "local": run.get("local_time") or "",
        "offset": run.get("utc_offset") or "",
        "outcome": run["outcome"],
        "reason": reason,
        "message": RUN_REASONS.get(reason, ""),
        "job_status": run.get("run_state") or run.get("live_status") or run.get("job_status") or "",
    }


def _stale(row: dict, caller: _Caller, now: datetime, action: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "message": (
                f"This schedule was changed by {row.get('updated_by') or 'someone'} at {row.get('updated_at')}. "
                f"Review it and {action} again."
            ),
            "schedule": _describe(row, caller, now),
        },
    )


async def _current(request: Request, schedule_id: int) -> tuple[dict, _Caller]:
    """The schedule as it is now, for the answer after a change."""
    return await _require_schedule(request, schedule_id)


# ── Routes ───────────────────────────────────────────────────────────────────


@router.post("/preview")
@scope_exempt("works out dates from the request alone; reads and changes no host or inventory group data")
async def preview_job_schedule(body: SchedulePreview, request: Request):
    """The next starts of a rule in a time zone. Writes nothing."""
    now = await db.database_utc_now()
    zone, compiled = _timing(body.time_zone, body.rule.model_dump(), now)
    return {"time_zone": zone.key, "rule": compiled.rule, **_runs(compiled, zone, now)}


@router.get("/notification-channels")
@scope_exempt("lists the notification channels by id, name and type; reads no host or inventory group data")
async def list_job_schedule_notification_channels(request: Request):
    """The notification channels a schedule may name, by name: id, name,
    type and whether it is on. No destination, address or secret."""
    return sorted(_channels(), key=lambda c: (c["name"].lower(), c["id"]))


@router.get("")
@scoped("list")
async def list_job_schedules(request: Request):
    """The caller's own schedules; for an admin, everyone's within scope."""
    caller = await _caller(request)
    scope = await request_scope(request)
    rows = await db.list_job_schedules(
        creator_id=None if caller.admin else caller.user_id,
        group_ids=None if scope.unrestricted or not caller.admin else scope.read_groups,
        viewer_id=caller.user_id,
    )
    now = await db.database_utc_now()
    latest = await db.latest_job_schedule_runs(int(row["id"]) for row in rows)
    return [{**_describe(row, caller, now), "last_run": _last_run(latest.get(int(row["id"])))} for row in rows]


@router.get("/{schedule_id}")
@scoped("job_schedule")
async def get_job_schedule(schedule_id: int, request: Request):
    """One schedule with its next starts."""
    row, caller = await _require_schedule(request, schedule_id)
    latest = await db.latest_job_schedule_runs([schedule_id])
    return {**_describe(row, caller, await db.database_utc_now()), "last_run": _last_run(latest.get(int(schedule_id)))}


# What each reason code of a run says (``job_schedule_runs.reason``).
RUN_REASONS = {
    "seen_too_late": "Missed: Plexus saw this start more than five minutes late",
    "previous_run_active": "Skipped: the run before it had not ended",
    "maintenance_window": "Skipped: a maintenance window blocks changes to its targets",
    "no_targets": "Skipped: its group had no hosts",
    "start_deadline_passed": "Start deadline passed: the job did not start within one hour",
    "schedule_changed": "Job cancelled before it started because its schedule changed",
    "owner_deleted": "The account it runs as no longer exists",
    "owner_disabled": "The account it runs as is disabled",
    "owner_sign_in_unused": "The account it runs as belongs to a sign-in that is not in use",
    "owner_password_change": "The account it runs as must change its password",
    "right_lost": "The account it runs as may no longer launch this job",
    "saved_job_deleted": "Its saved job was deleted",
    "saved_job_unavailable": "Its saved job is no longer shared with the account it runs as",
    "saved_job_changed": "Its saved job was changed after the schedule was reviewed",
    "task_changed": "The task of its saved job was changed after the schedule was reviewed",
    "instructions_changed": "Its instruction text was changed after the schedule was reviewed",
    "credential_deleted": "Its credential was deleted",
    "credential_unavailable": "Its credential can no longer be used by the account it runs as",
    "launch_check_failed": "The saved job no longer passes the launch checks",
    "time_zone_unavailable": "Its time zone is not available on this server",
    "rule_unreadable": "Its repeat rule can no longer be read",
    "workflow_run_active": "Skipped: a run of its workflow had not ended, and it allows one run at a time",
    "workflow_run_limit": "Skipped: too many workflow runs had not ended",
    "workflow_deleted": "Its workflow was deleted",
    "workflow_unavailable": "Its workflow is no longer shared with the account it runs as",
    "workflow_changed": "Its workflow was changed after the schedule was reviewed",
    "workflow_check_failed": "The workflow no longer passes the checks of a start",
}


@router.get("/{schedule_id}/runs")
@scoped("job_schedule")
async def list_job_schedule_runs(schedule_id: int, request: Request, limit: int = Query(100, ge=1, le=500)):
    """The history of a schedule, latest start first: each start that came
    due, when it was decided and what became of it: a job (``job_id`` only
    when the caller may see that job), for a workflow's schedule a workflow
    run (``workflow_run_id``, likewise; ``job_status`` is then how the whole
    run ended), or the reason there is none."""
    from netcontrol.routes.workflow_runs import _may_see

    await _require_schedule(request, schedule_id)
    scope = await request_scope(request)
    caller = await _caller(request)
    runs = []
    workflows: dict[int, dict | None] = {}
    for run in await db.list_job_schedule_runs(schedule_id, limit=limit):
        job = await db.get_job(int(run["job_id"])) if run.get("job_id") is not None else None
        visible = job is not None and await job_visible(scope, job, caller.username)
        workflow_run = (
            await db.get_workflow_run(int(run["workflow_run_id"])) if run.get("workflow_run_id") is not None else None
        )
        run_visible = workflow_run is not None and await _may_see(request, workflow_run, caller, workflows)
        runs.append(
            {
                "id": run["id"],
                "due_utc": run["due_utc"],
                "local": run.get("local_time") or "",
                "offset": run.get("utc_offset") or "",
                "decided_at": run["decided_at"],
                "missed_from_utc": run.get("missed_from_utc"),
                "missed_to_utc": run.get("missed_to_utc"),
                "deadline_utc": run.get("deadline_utc"),
                "outcome": run["outcome"],
                "reason": run.get("reason") or "",
                "message": RUN_REASONS.get(run.get("reason") or "", ""),
                "job_id": run["job_id"] if visible else None,
                "workflow_run_id": run["workflow_run_id"] if run_visible else None,
                "job_status": run.get("run_state") or run.get("live_status") or run.get("job_status") or "",
                "closed_at": run.get("closed_at"),
            }
        )
    return runs


@router.post("", status_code=201)
@scoped("saved_job")
async def create_job_schedule(body: ScheduleCreate, request: Request):
    """Schedule a saved job or a workflow. It runs as the caller, with their credential."""
    caller = await _run_as(request)
    name = _name(body.name)
    after = await _count_from()
    zone, compiled = _timing(body.time_zone, body.rule.model_dump(), after)
    if (body.saved_job_id is None) == (body.workflow_id is None):
        raise _fields_error({"saved_job_id": "Choose either a saved job or a workflow."})
    reviewed = await _reviewed_target(
        request,
        caller,
        {"target_kind": "workflow", "workflow_id": body.workflow_id}
        if body.workflow_id is not None
        else {"saved_job_id": body.saved_job_id},
        body.saved_job_version,
        body.workflow_version,
        body.credential_id,
        body.confirm_commit,
    )
    target = (
        f"workflow={reviewed['workflow_id']} version={reviewed['workflow_version']}"
        if body.workflow_id is not None
        else f"saved_job={reviewed['saved_job_id']} version={reviewed['saved_job_version']}"
    )
    next_due = _first_due(compiled, zone, after)
    schedule_id = await db.create_job_schedule(
        {
            **reviewed,
            **_notify_fields(body),
            "name": name,
            "time_zone": zone.key,
            "rule_json": compiled.rule,
            "state": "enabled",
            "reason": "",
            "next_due_utc": next_due,
        },
        creator_id=int(caller.user_id or 0),
        creator_name=caller.username,
    )
    if schedule_id is None:
        raise HTTPException(403, "Your account is no longer available to schedule jobs.")
    await _audit(
        "jobs",
        "job_schedule.create",
        user=caller.username,
        detail=(f"created schedule {schedule_id} '{name}' {target} revision=1 next_due={next_due}"),
        correlation_id=_corr_id(request),
    )
    DISPATCH_WAKE.wake()
    row, caller = await _current(request, schedule_id)
    return _describe(row, caller, after)


async def _change_schedule(schedule_id: int, fields: dict, **options) -> bool:
    """Publish a cancellation only after the change and the job have committed."""
    changed, cancelled = await db.update_job_schedule(schedule_id, fields, **options)
    if cancelled is not None:
        await announce_schedule_cancellation(cancelled, RUN_REASONS["schedule_changed"])
    return changed


@router.put("/{schedule_id}")
@scoped("job_schedule")
async def update_job_schedule(schedule_id: int, body: ScheduleUpdate, request: Request):
    """Edit a schedule (its creator). A paused schedule stays paused. The
    saved job, the creator and the starts already used up are kept."""
    row, caller = await _require_schedule(request, schedule_id, creator_only=True)
    await _run_as(request)
    if row.get("state") == "archived":
        raise HTTPException(409, _ARCHIVED)
    after = await _count_from(row)
    if int(row["revision"]) != int(body.revision):
        raise _stale(row, caller, after, "save")
    name = _name(body.name)
    notify = _notify_fields(body, row)
    zone, compiled = _timing(body.time_zone, body.rule.model_dump(), after)
    reviewed = await _reviewed_target(
        request, caller, row, body.saved_job_version, body.workflow_version, body.credential_id, body.confirm_commit
    )
    enabled = row.get("state") == "enabled"
    # Checked for a paused schedule too, so a rule that could never run is not stored.
    next_due = _first_due(compiled, zone, after)
    saved = await _change_schedule(
        schedule_id,
        {
            **reviewed,
            **notify,
            "name": name,
            "time_zone": zone.key,
            "rule_json": compiled.rule,
            "next_due_utc": next_due if enabled else None,
        },
        updated_by=caller.username,
        expected_revision=body.revision,
        from_states=(str(row["state"]),),
    )
    if not saved:
        # Changed, paused or deleted by someone else since it was read above.
        row, caller = await _require_schedule(request, schedule_id, creator_only=True)
        raise _stale(row, caller, after, "save")
    await _audit(
        "jobs",
        "job_schedule.update",
        user=caller.username,
        detail=(
            f"updated schedule {schedule_id} '{name}' revision={body.revision + 1} "
            f"next_due={next_due if enabled else 'none'}"
        ),
        correlation_id=_corr_id(request),
    )
    DISPATCH_WAKE.wake()
    row, caller = await _current(request, schedule_id)
    return _describe(row, caller, after)


@router.post("/{schedule_id}/pause")
@scoped("job_schedule")
async def pause_job_schedule(schedule_id: int, request: Request):
    """Pause a schedule (its creator or an admin). It has no next start
    until its creator resumes it; the time it is paused is not made up."""
    row, caller = await _require_schedule(request, schedule_id)
    if row.get("state") == "archived":
        raise HTTPException(409, _ARCHIVED)
    if row.get("state") == "enabled" or (row.get("reason") == "once_done" and row.get("active_run_id") is not None):
        reason = "paused_by_creator" if _is_creator(row, caller) else "paused_by_admin"
        paused = await _change_schedule(
            schedule_id,
            {"state": "paused", "reason": reason, "next_due_utc": None},
            updated_by=caller.username,
        )
        if paused:
            await _audit(
                "jobs",
                "job_schedule.pause",
                user=caller.username,
                detail=f"paused schedule {schedule_id} '{row['name']}' reason={reason}",
                correlation_id=_corr_id(request),
            )
        row, caller = await _current(request, schedule_id)
    return _describe(row, caller, await db.database_utc_now())


@router.post("/{schedule_id}/resume")
@scoped("job_schedule")
async def resume_job_schedule(schedule_id: int, body: ScheduleResume, request: Request):
    """Resume a paused schedule (its creator), after the same checks as
    saving it. Its next start is the first one after now: nothing missed
    while it was paused runs."""
    row, caller = await _require_schedule(request, schedule_id, creator_only=True)
    await _run_as(request)
    if row.get("state") == "archived":
        raise HTTPException(409, _ARCHIVED)
    after = await _count_from(row)
    if int(row["revision"]) != int(body.revision):
        raise _stale(row, caller, after, "resume")
    if row.get("state") != "paused":
        raise HTTPException(409, "This schedule is not paused")
    zone, compiled = _timing(row.get("time_zone"), row.get("rule") or {}, after)
    reviewed = await _reviewed_target(
        request,
        caller,
        row,
        body.saved_job_version,
        body.workflow_version,
        row.get("credential_id"),
        body.confirm_commit,
    )
    next_due = _first_due(compiled, zone, after)
    resumed = await _change_schedule(
        schedule_id,
        {**reviewed, "state": "enabled", "reason": "", "next_due_utc": next_due},
        updated_by=caller.username,
        expected_revision=body.revision,
        from_states=("paused",),
    )
    if not resumed:
        row, caller = await _require_schedule(request, schedule_id, creator_only=True)
        raise _stale(row, caller, after, "resume")
    await _audit(
        "jobs",
        "job_schedule.resume",
        user=caller.username,
        detail=f"resumed schedule {schedule_id} '{row['name']}' revision={body.revision + 1} next_due={next_due}",
        correlation_id=_corr_id(request),
    )
    DISPATCH_WAKE.wake()
    row, caller = await _current(request, schedule_id)
    return _describe(row, caller, after)


@router.delete("/{schedule_id}")
@scoped("job_schedule")
async def delete_job_schedule(schedule_id: int, request: Request):
    """Delete a schedule (its creator or an admin): it is archived, never
    runs again and leaves the list. Jobs it already started are untouched."""
    row, caller = await _require_schedule(request, schedule_id)
    if row.get("state") != "archived":
        reason = "deleted_by_creator" if _is_creator(row, caller) else "deleted_by_admin"
        archived = await _change_schedule(
            schedule_id,
            {"state": "archived", "reason": reason, "next_due_utc": None},
            updated_by=caller.username,
            from_states=("enabled", "paused"),
        )
        if archived:
            await _audit(
                "jobs",
                "job_schedule.delete",
                user=caller.username,
                detail=f"deleted schedule {schedule_id} '{row['name']}' reason={reason}",
                correlation_id=_corr_id(request),
            )
    return {"ok": True}
