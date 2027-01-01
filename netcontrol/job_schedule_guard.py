"""The checks a job schedule's run must pass both when it is decided and
again when its job starts: the creator's launch rights, the start deadline
and the maintenance windows.

Shared by the pass that decides due starts
(``netcontrol.job_schedule_dispatch``) and by the job queue
(``netcontrol.routes.jobs``), which asks ``scheduled_start_refusal`` just
before a queued job starts. Design: ``docs/superpowers/specs/2026-12-29-job-schedules-design.md``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import routes.database as db
from fastapi import HTTPException

import netcontrol.routes.state as state
from netcontrol import authz_cache
from netcontrol.routes.maintenance_windows import evaluate_change_gate
from netcontrol.routes.shared import MappedUserRequest, caller_features

__all__ = [
    "START_DEADLINE",
    "START_DEADLINE_LINE",
    "launch_request",
    "owner_refusal",
    "scheduled_start_refusal",
    "window_block",
]

# A scheduled job must start within this long of its scheduled time, however
# long an approval or the queue takes.
START_DEADLINE = timedelta(hours=1)
START_DEADLINE_LINE = "Start deadline passed: a scheduled job must start within one hour of its scheduled time."

# Reason codes of ``owner_refusal`` and what each says in a job's log.
_OWNER_LINES = {
    "owner_deleted": "the account this schedule runs as no longer exists",
    "owner_disabled": "the account this schedule runs as is disabled",
    "owner_sign_in_unused": "the account this schedule runs as belongs to a sign-in that is not in use",
    "owner_password_change": "the account this schedule runs as must change its password first",
}


def _instant(text: object) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def owner_refusal(creator_id: int | None) -> tuple[str, dict | None]:
    """Why nothing may run as the user a schedule belongs to (a fixed reason
    code), or ``""`` with the user's row. Read by id: an account deleted and
    made again under the same name inherits no schedule. The rules are
    those of ``shared.unattended_refusal`` plus a pending password change."""
    user = await db.get_user_by_id(int(creator_id)) if creator_id is not None else None
    if not user:
        return "owner_deleted", None
    if user.get("disabled"):
        return "owner_disabled", user
    if not state.sign_in_in_use(str(user.get("auth_provider") or ""), state.AUTH_CONFIG):
        return "owner_sign_in_unused", user
    if user.get("must_change_password"):
        return "owner_password_change", user
    return "", user


async def launch_request(user: dict) -> MappedUserRequest | None:
    """Check launch rights as the creator by id, never as the server token."""
    request = MappedUserRequest(user)
    features = await caller_features(request)
    if features is not None and not {"jobs", "jobs.write"}.issubset(features):
        return None
    return request


async def _launch_refusal(run: dict, job: dict, hosts: list[dict], user: dict) -> str:
    """Repeat dispatch's review without replacing the targets the queue picked."""
    # The routes import this guard at module load.
    from netcontrol.routes.job_schedules import review
    from netcontrol.routes.jobs import _stored_list
    from netcontrol.routes.saved_jobs import _caller

    request = await launch_request(user)
    if request is None:
        return "Not started: the schedule's creator no longer has permission to launch jobs."
    if run["saved_job_id"] is None or run["saved_job_id"] != job.get("saved_job_id"):
        return "Not started: the scheduled saved job is no longer available."
    try:
        fields, plan, _ = await review(
            request,
            await _caller(request),
            run["saved_job_id"],
            run["saved_job_version"],
            job.get("credential_id"),
            confirm_commit=not job.get("dry_run"),
        )
    except HTTPException:
        return "Not started: the schedule's creator can no longer launch this saved job on its targets."
    if fields["playbook_id"] != job["playbook_id"] or fields["template_sha256"] != job.get("template_sha256"):
        return "Not started: the scheduled task or its instructions changed."
    frozen = set(_stored_list(job, "host_ids") or [])
    if not frozen or frozen != set(plan.target_host_ids) or frozen != {h["id"] for h in hosts}:
        return "Not started: the scheduled targets changed or are no longer accessible."
    return ""


async def window_block(group_ids: Iterable[int | None], now: datetime) -> str:
    """Why a live change to hosts of the inventory groups ``group_ids`` is
    blocked at ``now`` by a maintenance window, or ``""``. Each group is
    judged on its own at the same instant (``None``, a host in no group:
    the windows without a scope only), so a window that allows changes in
    one group lifts no block on another. A warning blocks nothing."""
    for group_id in sorted({g for g in group_ids}, key=lambda g: (g is None, g or 0)):
        verdict = await evaluate_change_gate([] if group_id is None else [int(group_id)], now=now)
        if not verdict.get("allowed"):
            return str(verdict.get("reason") or "Blocked by a maintenance window")
    return ""


async def scheduled_start_refusal(job: dict, hosts: list[dict]) -> str:
    """Why a queued job that a schedule made may not start now, or ``""``
    (also for a job no schedule made). ``hosts``: the inventory hosts it is
    about to run on.

    It starts only for the active run of the current schedule, before its
    deadline, while the creator is still the account the job is stored
    under and may still launch the saved job on every reviewed target,
    and, for a live run, while no maintenance window blocks any of its
    groups now. A start refused here is never put off to a later time.

    A job a workflow run made (``workflow_run_id``) is asked
    ``_workflow_start_refusal`` instead."""
    if job.get("workflow_run_id") is not None:
        return await _workflow_start_refusal(job, hosts)
    run = await db.get_job_schedule_run_for_job(int(job["id"]))
    if run is None:
        return ""
    now = await db.database_utc_now()
    deadline = _instant(run.get("deadline_utc"))
    if deadline is not None and now >= deadline:
        return f"Not started. {START_DEADLINE_LINE}"
    code, user = await owner_refusal(run.get("creator_id"))
    if code:
        return f"Not started: {_OWNER_LINES[code]}."
    if not user or user.get("username") != job.get("launched_by"):
        return "Not started: the account this schedule runs as is not the one this job is stored under."
    # Dispatch pauses a one-time schedule and advances its revision in the
    # very transaction that makes its job. Only that single advance is valid.
    once_done = run["schedule_state"] == "paused" and run["schedule_reason"] == "once_done"
    if (
        run["active_run_id"] != run["id"]
        or run["closed_at"] is not None
        or (run["schedule_state"] != "enabled" and not once_done)
        or run["schedule_revision"] != run["revision"] + int(once_done)
    ):
        return "Not started: the schedule changed or no longer waits for this job."
    # Another server may have revoked access since dispatch populated this
    # server's feature and object-scope caches.
    with authz_cache.uncached():
        refusal = await _launch_refusal(run, job, hosts, user)
    if refusal:
        return refusal
    if not job.get("dry_run"):
        block = await window_block({h.get("group_id") for h in hosts if h.get("id") is not None}, now)
        if block:
            return f"Not started: {block}."
    return ""


_STARTER_LINES = {
    "owner_deleted": "the account that started this workflow run no longer exists",
    "owner_disabled": "the account that started this workflow run is disabled",
    "owner_sign_in_unused": "the account that started this workflow run belongs to a sign-in that is not in use",
    "owner_password_change": "the account that started this workflow run must change its password first",
}


async def _workflow_start_refusal(job: dict, hosts: list[dict]) -> str:
    """Why a queued job that a workflow run made may not start now, or
    ``""``. It starts only while its run goes on (not ended, not being
    cancelled, so a job made just before a cancel cannot start after it),
    while its step still points at this job, while the person who started
    the run may still run unattended work and is the account the job is
    stored under, and, for a live run, while no maintenance window blocks
    any of its groups now."""
    run = await db.get_workflow_run_for_job(int(job["id"]))
    if run is None:
        return ""
    if run.get("state") not in ("running", "held"):
        return "Not started: its workflow run was cancelled or has ended."
    if run.get("step_job_id") != job.get("id"):
        return "Not started: its workflow step no longer waits for this job."
    code, user = await owner_refusal(run.get("started_by_id"))
    if code:
        return f"Not started: {_STARTER_LINES[code]}."
    if (user or {}).get("username") != job.get("launched_by"):
        return "Not started: the account that started this workflow run is not the one this job is stored under."
    if not job.get("dry_run"):
        block = await window_block(
            {h.get("group_id") for h in hosts if h.get("id") is not None}, await db.database_utc_now()
        )
        if block:
            return f"Not started: {block}."
    return ""
