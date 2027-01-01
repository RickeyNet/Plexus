"""The pass that starts the saved job, or the workflow, of every job
schedule that is due.

Design: ``docs/superpowers/specs/2026-12-29-job-schedules-design.md``
("Due, late and busy", "One decision across two servers").

Every server runs ``job_schedule_loop``: a pass at start and every
``PASS_SECONDS``, sooner when a schedule is saved. Nothing in memory says
what is due or who owns a start; the database does:

* A pass reads the due schedules by the **database clock** and, for each,
  takes the **latest** start that is due. Older ones that passed unseen
  (the server was down) are given up with it as one missed range.
* A start seen more than ``LATE_AFTER`` late is recorded as missed and
  makes no job. Exactly that late still runs.
* Otherwise the launch is checked as the schedule's creator is **now**
  (``job_schedules.review``: the account, its rights, the saved job as
  reviewed, the creator's own credential, every target) and, for a live
  run, against the maintenance windows. This happens outside any
  transaction and stores nothing, so two servers may both do it.
* ``db.decide_job_schedule_run`` then stores the decision in one
  transaction on the schedule's locked row: the run, its job when there is
  one, and the schedule's next start. The second server finds the row
  locked or already moved on and does nothing. A server that stops before
  the commit has stored nothing: the start is still due and the next pass
  (on either server) decides it under the same lateness rule. After the
  commit the job exists and is found in the queue like any other.

What a start becomes is kept in the schedule's history
(``job_schedule_runs``) whether or not there is a job: ``started``,
``missed``, ``skipped`` (the run before it had not ended, a maintenance
window blocks changes, the group is empty) or ``refused``. A refusal means
the creator must look: the account is disabled or gone, a right or the
saved job or the credential was lost or changed. It pauses the schedule
until its creator reviews and resumes it. Nothing is retried on its own and
no start is put off to a later time.

A job a schedule made is an ordinary job (approval, queue, output, cancel).
While it awaits approval, is queued or runs, the schedule makes no other.
It must start within ``job_schedule_guard.START_DEADLINE`` of its scheduled
time: each pass cancels the ones that did not, and frees the schedules
whose job has ended.

A workflow's schedule is decided the same way (``_prepare_workflow``): the
start is checked as the creator is now with every check of a start by hand
(``workflow_runs.check_start``), and the workflow run is stored in the
schedule's transaction (``db.insert_workflow_run``), so one due start makes
one run. No job is made here: the workflow engine launches the steps, each
as the creator. The schedule makes no other start until the whole run has
ended, and a start is skipped while another run of the workflow (started by
hand or from chat) is in the way.

Each pass ends by telling the notification channels a schedule names how
its runs ended (``netcontrol.job_schedule_notices.notify_pass``): the runs
closed in this pass and any an earlier pass, or a server that stopped,
left unsettled.
"""

from __future__ import annotations

import asyncio
import zoneinfo
from datetime import UTC, datetime, timedelta

import routes.database as db
from fastapi import HTTPException

from netcontrol import job_schedule_guard, job_schedule_notices, workflow_engine
from netcontrol.job_schedule_calendar import (
    Occurrence,
    ScheduleRuleError,
    compile_rule,
    latest_occurrence,
    next_occurrences,
)
from netcontrol.routes import job_schedules, jobs
from netcontrol.routes.saved_jobs import _caller, _require_saved_job
from netcontrol.routes.shared import (
    MappedUserRequest,
    _audit,
    caller_features,
    credential_session,
    require_credential_access,
)
from netcontrol.schedule_wake import WORKFLOW_ENGINE_WAKE
from netcontrol.telemetry import configure_logging, increment_metric

LOGGER = configure_logging("plexus.job_schedules")

__all__ = ["LATE_AFTER", "PASS_SECONDS", "dispatch_pass", "job_schedule_loop"]

# How often each server looks for due schedules.
PASS_SECONDS = 15.0
# A start seen later than this is missed. Exactly this late still runs.
LATE_AFTER = timedelta(minutes=5)
# How many due schedules one pass decides; the rest wait for the next.
BATCH = 50
_WRITE_FEATURE = "jobs.write"


def _iso(instant: datetime) -> str:
    return instant.astimezone(UTC).isoformat()


async def _prepare(row: dict, now: datetime) -> tuple[str, str, dict | None]:
    """Check the launch of ``row``'s saved job as its creator is now:
    ``(outcome, reason, job)``. ``launch`` with the keywords of
    ``db.insert_job_row``; else ``refused`` or ``skipped`` with a fixed
    reason code. Stores nothing and sends nothing to a device."""
    code, user = await job_schedule_guard.owner_refusal(row.get("creator_id"))
    if code or user is None:
        return "refused", code or "owner_deleted", None
    # The creator by id, as an in-process identity: never "no session",
    # which the launch checks read as the server API token.
    request = MappedUserRequest(user)
    features = await caller_features(request)
    if features is not None and _WRITE_FEATURE not in features:
        return "refused", "right_lost", None
    if row.get("target_kind") == "workflow":
        return await _prepare_workflow(row, request, now)
    if row.get("saved_job_id") is None:
        return "refused", "saved_job_deleted", None
    if row.get("credential_id") is None:
        return "refused", "credential_deleted", None
    try:
        await _require_saved_job(request, int(row["saved_job_id"]))
    except HTTPException:
        return "refused", "saved_job_unavailable", None
    try:
        await require_credential_access(int(row["credential_id"]), session=credential_session(request))
    except HTTPException:
        return "refused", "credential_unavailable", None
    try:
        fields, plan, saved = await job_schedules.review(
            request,
            await _caller(request),
            int(row["saved_job_id"]),
            int(row.get("saved_job_version") or 0),
            int(row["credential_id"]),
            True,
        )
    except HTTPException as exc:
        if exc.detail in (jobs.NO_GROUP_HOSTS, jobs.NO_DYNAMIC_GROUP_HOSTS):
            return "skipped", "no_targets", None
        if exc.status_code == 409:
            return "refused", "saved_job_changed", None
        if exc.status_code == 403:
            return "refused", "right_lost", None
        return "refused", "launch_check_failed", None
    # A saved job can be linked to another task by file name without a new version.
    if fields["playbook_id"] != row.get("playbook_id"):
        return "refused", "task_changed", None
    if fields["template_sha256"] != row.get("template_sha256"):
        return "refused", "instructions_changed", None
    if not plan.dry_run and await job_schedule_guard.window_block(plan.target_group_ids, now):
        return "skipped", "maintenance_window", None
    job = {
        "playbook_id": int(fields["playbook_id"]),
        "ansible_environment_id": plan.ansible_environment_id,
        "inventory_group_id": plan.inventory_group_id,
        "credential_id": int(row["credential_id"]),
        "template_id": saved.get("template_id"),
        "dry_run": plan.dry_run,
        "launched_by": str(user["username"]),
        "priority": plan.priority,
        # The hosts as resolved for this start: the ones an approver sees
        # are the ones it runs on.
        "host_ids": list(plan.target_host_ids),
        "parameters": plan.parameters,
        "dynamic_group_id": plan.dynamic_group_id,
        "approval_required": jobs.playbook_requires_approval(plan.playbook),
        "saved_job_id": int(row["saved_job_id"]),
        "template_sha256": fields["template_sha256"],
    }
    return "launch", "", job


async def _prepare_workflow(row: dict, request: MappedUserRequest, now: datetime) -> tuple[str, str, dict | None]:
    """``_prepare`` for a workflow's schedule, with the creator as
    ``request``: ``launch`` with the keywords of ``db.insert_workflow_run``
    under ``workflow_run``."""
    if row.get("workflow_deleted") or row.get("workflow_id") is None:
        return "refused", "workflow_deleted", None
    if row.get("credential_id") is None:
        return "refused", "credential_deleted", None
    try:
        await require_credential_access(int(row["credential_id"]), session=credential_session(request))
    except HTTPException:
        return "refused", "credential_unavailable", None
    try:
        _fields, checked = await job_schedules.review_workflow(
            request,
            int(row["workflow_id"]),
            int(row.get("workflow_version") or 0),
            int(row["credential_id"]),
            # What the creator confirmed when they reviewed it; a step that
            # commits only since then is refused below.
            bool(row.get("workflow_commits")),
        )
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise
        if exc.status_code == 404:
            return "refused", "workflow_unavailable", None
        if exc.status_code == 409:
            return "refused", "workflow_changed", None
        if exc.status_code == 403:
            return "refused", "right_lost", None
        return "refused", "workflow_check_failed", None
    for step in checked.steps:
        if step.get("window_group_ids") and await job_schedule_guard.window_block(step["window_group_ids"], now):
            return "skipped", "maintenance_window", None
    run = {
        "started_by_id": int(row["creator_id"]),
        "started_by": checked.caller.username,
        "inputs": checked.inputs,
        "steps": checked.steps,
    }
    return "launch", "", {"workflow_run": run}


async def _decision(row: dict, now: datetime) -> dict | None:
    """What to store for the due schedule ``row`` at ``now`` (the keys of
    ``db.decide_job_schedule_run``); ``None`` when it is not due."""
    cursor = job_schedules._instant(row.get("next_due_utc"))
    if row.get("state") != "enabled" or cursor is None or cursor > now:
        return None
    decision: dict = {
        "revision": int(row["revision"]),
        "cursor": row["next_due_utc"],
        "saved_job_id": row.get("saved_job_id"),
        "credential_id": row.get("credential_id"),
        "workflow_id": row.get("workflow_id"),
        "due_utc": _iso(cursor),
        "next_due_utc": None,
    }
    try:
        zone = zoneinfo.ZoneInfo(str(row.get("time_zone") or ""))
    except zoneinfo.ZoneInfoNotFoundError, ValueError, OSError:
        # Never the server's zone and never a silent UTC: the creator must look.
        return {**decision, "outcome": "refused", "reason": "time_zone_unavailable"}
    try:
        compiled = compile_rule(row.get("rule"))
    except ScheduleRuleError:
        return {**decision, "outcome": "refused", "reason": "rule_unreadable"}

    # The latest start that is due. Everything due before it is given up.
    candidate: Occurrence | None = latest_occurrence(compiled, zone, now, cursor)
    # The first start after now. Once it has come, this decision is stale.
    upcoming = next_occurrences(compiled, zone, now, 1)
    if upcoming:
        decision["next_due_utc"] = decision["stale_at"] = _iso(upcoming[0].utc)
    if candidate is None:
        # The rule no longer names the stored instant (the zone's rules
        # changed under it): nothing runs for it.
        return {**decision, "outcome": "missed", "reason": "seen_too_late"}
    decision.update(due_utc=_iso(candidate.utc), local_time=candidate.local.strftime("%Y-%m-%dT%H:%M"))
    decision["utc_offset"] = candidate.offset
    if candidate.utc > cursor:
        older = latest_occurrence(compiled, zone, candidate.utc - timedelta(microseconds=1), cursor)
        if older is not None:
            decision.update(missed_from_utc=_iso(cursor), missed_to_utc=_iso(older.utc))
    decision["late_after"] = _iso(candidate.utc + LATE_AFTER)
    decision["deadline_utc"] = _iso(candidate.utc + job_schedule_guard.START_DEADLINE)
    if now - candidate.utc > LATE_AFTER:
        return {**decision, "outcome": "missed", "reason": "seen_too_late"}
    outcome, reason, job = await _prepare(row, now)
    if job is not None and "workflow_run" in job:
        return {**decision, "outcome": outcome, "reason": reason, "workflow_run": job["workflow_run"]}
    return {**decision, "outcome": outcome, "reason": reason, "job": job}


async def _dispatch_one(schedule_id: int) -> dict | None:
    """Decide the due start of one schedule; the stored decision, or
    ``None`` when there was nothing to decide or another server has it."""
    row = await db.get_job_schedule(schedule_id)
    if not row:
        return None
    decision = await _decision(row, await db.database_utc_now())
    if decision is None:
        return None
    result = await db.decide_job_schedule_run(schedule_id, decision)
    if result.get("result") != "decided":
        LOGGER.debug("job schedule %s: %s; left for a later pass", schedule_id, result.get("result"))
        return None
    # Only after the commit: nothing is announced for a job that may not exist.
    job_id = result.get("job_id")
    if job_id is not None:
        try:
            await db.announce_job_created(int(job_id))
            await db.mark_saved_job_launched(int(row["saved_job_id"]))
            await db.add_job_event(
                int(job_id),
                "info",
                f"Started by schedule '{row.get('name')}' for {decision.get('local_time')} "
                f"({row.get('time_zone')}, UTC{decision.get('utc_offset')})",
            )
        except Exception as exc:
            LOGGER.warning(
                "job schedule %s: job %s was made but not announced: %s", schedule_id, job_id, type(exc).__name__
            )
    run_id = result.get("workflow_run_id")
    if run_id is not None:
        await _audit(
            "jobs",
            "workflow_run.start",
            user=str(row.get("creator_name") or ""),
            detail=(
                f"started run {run_id} of workflow {row.get('workflow_id')} version {row.get('workflow_version')} "
                f"via=schedule:{schedule_id}"
            ),
        )
        try:
            # The first steps now; a failure leaves them to the engine's next pass.
            await workflow_engine.advance_run(int(run_id))
        except Exception as exc:
            LOGGER.warning(
                "job schedule %s: workflow run %s was made but not moved on: %s",
                schedule_id,
                run_id,
                type(exc).__name__,
            )
        WORKFLOW_ENGINE_WAKE.wake()
    if result.get("outcome"):
        increment_metric(f"jobs.schedule.{result['outcome']}")
        await _audit(
            "jobs",
            "job_schedule.run",
            user=str(row.get("creator_name") or ""),
            detail=(
                f"schedule {schedule_id} '{row.get('name')}' revision={row.get('revision')} "
                f"due={decision.get('due_utc')} decision={result['outcome']}"
                + (f" reason={result['reason']}" if result.get("reason") else "")
                + (f" job={job_id}" if job_id is not None else "")
                + (f" workflow_run={run_id}" if run_id is not None else "")
                + (f" paused={result['paused']}" if result.get("paused") else "")
            ),
        )
    return result


async def dispatch_pass() -> list[dict]:
    """One pass: cancel the scheduled jobs that did not start in time, free
    the schedules whose job has ended, decide every due start (at most
    ``BATCH``), kick the job queue while a scheduled job is queued and queue
    the notices of the runs that are over. Returns the decisions stored. A
    schedule that fails is logged and left for the next pass; the others
    are still decided."""
    await jobs.cancel_late_scheduled_jobs()
    await db.release_finished_job_schedule_runs()
    decided: list[dict] = []
    for schedule_id in await db.list_due_job_schedule_ids(await db.database_utc_now(), BATCH):
        if jobs.queue_is_draining():
            break
        try:
            result = await _dispatch_one(schedule_id)
        except Exception:
            LOGGER.exception("job schedule %s: its due start could not be decided; trying again next pass", schedule_id)
            increment_metric("jobs.schedule.failed")
            continue
        if result is not None:
            decided.append(result)
    # Not only after a new job: a scheduled job that is queued because its
    # kick was lost with a server, or that was approved on another, is found
    # here.
    if await db.has_queued_scheduled_job():
        await jobs.kick_job_queue()
    try:
        await job_schedule_notices.notify_pass()
    except Exception:
        # The runs stay unsettled: the next pass queues their notices.
        LOGGER.exception("job schedules: the notices could not be queued; trying again next pass")
    return decided


async def job_schedule_loop() -> None:
    """Run ``dispatch_pass`` at start and every ``PASS_SECONDS``, sooner
    when a schedule is saved (``job_schedules.DISPATCH_WAKE``)."""
    wake = job_schedules.DISPATCH_WAKE.new()
    while True:
        try:
            await dispatch_pass()
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("job schedules: the pass failed; trying again")
        try:
            await asyncio.wait_for(wake.wait(), timeout=PASS_SECONDS)
        except TimeoutError:
            pass
        wake.clear()
