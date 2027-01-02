"""Jobs persistence helpers.

Split out of routes/database.py; star re-exported there so the
``routes.database`` facade keeps its full public surface.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
from collections.abc import Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    row_to_dict,
    rows_to_list,
)
from routes.db.change_events import emit_object_change, fetch_object_snapshot, tracks_changes, wants_object_type
from routes.db.playbooks import get_template_digest
from routes.db.scalars import fetch_scalar

__all__ = [
    "host_ids_json_condition",
    "insert_job_row",
    "announce_job_created",
    "job_scope_condition",
    "target_scope_condition",
    "get_all_jobs",
    "get_job",
    "create_job",
    "finish_job",
    "add_job_event",
    "add_job_events",
    "get_job_events",
    "get_job_failed_hosts",
    "delete_expired_jobs",
    "start_job",
    "start_ansible_job",
    "cancel_job",
    "update_job_priority",
    "JOB_PENDING_APPROVAL",
    "JOB_DENIED",
    "JOB_FINISHED_STATUSES",
    "JOB_END_INTERRUPTED",
    "JOB_END_NOT_STARTED",
    "job_finished_condition",
    "decide_job_approval",
    "get_jobs_pending_approval",
    "get_job_queue",
    "get_queued_jobs",
    "get_next_queued_job",
    "get_unmet_job_dependencies",
    "check_job_dependencies_met",
    "get_running_job_count",
    "renew_job_runner",
    "reap_orphaned_running_jobs",
    "get_dashboard_stats",
]

# ═════════════════════════════════════════════════════════════════════════════
# Jobs
# ═════════════════════════════════════════════════════════════════════════════

# A job whose playbook needs approval waits here; the queue never starts it.
JOB_PENDING_APPROVAL = "pending_approval"
# A job whose approval was denied (terminal).
JOB_DENIED = "denied"
# The statuses of a job that is over: it never runs (again). Retention
# cleanup deletes these; a credential delete clears their credential.
JOB_FINISHED_STATUSES: tuple[str, ...] = ("success", "partial", "failed", "cancelled", JOB_DENIED)
# ``jobs.end_reason`` of a failed job that did not run to its end: refused
# before it started, or ended by a server restart. ``''``: it ran and failed.
JOB_END_NOT_STARTED = "not_started"
JOB_END_INTERRUPTED = "interrupted"

# A workflow schedule links to the whole run rather than to each step's job.
_OPEN_JOB_SCHEDULE = """EXISTS (
    SELECT 1 FROM job_schedule_runs r WHERE r.closed_at IS NULL
      AND (r.job_id = jobs.id OR r.workflow_run_id = jobs.workflow_run_id))"""


def job_finished_condition(column: str = "status", *, finished: bool = True) -> tuple[str, tuple[str, ...]]:
    """A SQL condition (and its parameters) keeping the jobs whose ``column``
    is a finished status (``finished=False``: any other status, i.e. a job
    awaiting approval, queued or running). ``column`` is a fixed identifier."""
    marks = ",".join("?" * len(JOB_FINISHED_STATUSES))
    return f"{column} {'IN' if finished else 'NOT IN'} ({marks})", JOB_FINISHED_STATUSES


def host_ids_json_condition(column: str, group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """A SQL condition (and its parameters) keeping rows whose ``column`` (a
    JSON list of host ids stored as text, e.g. ``jobs.host_ids``) names only
    hosts in ``group_ids`` (object-level permissions): an unknown host or one
    in no group fails; an empty or NULL list passes. ``None``: no condition.
    ``column`` is a fixed identifier."""
    if group_ids is None:
        return "", ()
    ids = tuple(sorted({int(g) for g in group_ids}))
    if not ids:
        return "1 = 0", ()
    marks = ",".join("?" * len(ids))
    return (
        "NOT EXISTS (SELECT 1 FROM jsonb_array_elements_text("
        f"(CASE WHEN COALESCE({column}, '') IN ('', 'null') THEN '[]' ELSE {column} END)::jsonb) AS scope_t(v)"
        " LEFT JOIN hosts scope_h ON scope_h.id = scope_t.v::bigint"
        f" WHERE scope_h.group_id IS NULL OR scope_h.group_id NOT IN ({marks}))",
        ids,
    )


def job_scope_condition(
    group_ids: Iterable[int] | None, launched_by: str | None = None, alias: str = "j"
) -> tuple[str, tuple]:
    """A SQL condition (and its parameters) keeping the jobs whose every
    target is in ``group_ids`` (object-level permissions, see
    ``netcontrol.routes.jobs.job_visible``): no ad-hoc addresses; the stored
    host selection all in those groups (an unknown host fails), else a
    dynamic group job launched by ``launched_by`` (resolved within that
    user's own scope), else the job's inventory group in those groups.
    ``None``: no condition. ``alias`` is a fixed identifier."""
    if group_ids is None:
        return "", ()
    ids = tuple(sorted({int(g) for g in group_ids}))
    if not ids:
        return "1 = 0", ()
    return target_scope_condition(ids, f"{alias}.launched_by = ?", (launched_by or "",), alias)


def target_scope_condition(
    group_ids: Iterable[int], dynamic_sql: str, dynamic_params: tuple, alias: str
) -> tuple[str, tuple]:
    """The target rule of ``job_scope_condition`` for any table with a job's
    target columns (``ad_hoc_ips``, ``host_ids``, ``dynamic_group_id``,
    ``inventory_group_id``): ``jobs`` and ``saved_jobs``. ``dynamic_sql``
    (with ``dynamic_params``) decides a row on a dynamic group. ``group_ids``
    is not empty; ``dynamic_sql`` and ``alias`` are fixed text."""
    ids = tuple(sorted({int(g) for g in group_ids}))
    a = alias
    hosts_sql, hosts_params = host_ids_json_condition(f"{a}.host_ids", ids)
    sql = (
        f"(COALESCE({a}.ad_hoc_ips, '') IN ('', '[]', 'null') AND CASE"
        f" WHEN COALESCE({a}.host_ids, '') NOT IN ('', '[]', 'null') THEN {hosts_sql}"
        f" WHEN {a}.dynamic_group_id IS NOT NULL THEN {dynamic_sql}"
        f" ELSE {a}.inventory_group_id IN ({','.join('?' * len(ids))}) END)"
    )
    return sql, (*hosts_params, *dynamic_params, *ids)


def launched_by_condition(cond: str, params: tuple, username: str | None, alias: str = "j") -> tuple[str, tuple]:
    """``cond`` (and its parameters) narrowed to the jobs ``username``
    launched; unchanged for ``None``. ``alias`` is a fixed identifier."""
    if username is None:
        return cond, params
    own = f"{alias}.launched_by = ?"
    return (f"({cond}) AND {own}" if cond else own), (*params, username)


def _list_rows(rows) -> list[dict]:
    jobs = rows_to_list(rows)
    for job in jobs:
        job.pop("remote_nonce", None)
        job["assigned_pollers"] = bool(job.pop("remote_plan", None))
        if job["assigned_pollers"]:
            job.pop("credential_id", None)
    return jobs


async def get_all_jobs(
    limit: int = 50,
    *,
    group_ids: Iterable[int] | None = None,
    launched_by: str | None = None,
    only_launched_by: str | None = None,
) -> list[dict]:
    """The newest jobs. ``group_ids`` (object scope): only jobs whose every
    target is in those inventory groups (``job_scope_condition``).
    ``only_launched_by``: only the jobs that user launched."""
    cond, cond_params = launched_by_condition(*job_scope_condition(group_ids, launched_by), only_launched_by)
    where = f"WHERE {cond}" if cond else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""
            SELECT j.*, p.name AS playbook_name, g.name AS group_name, dg.name AS dynamic_group_name
            FROM jobs j
            JOIN playbooks p ON p.id = j.playbook_id
            LEFT JOIN inventory_groups g ON g.id = j.inventory_group_id
            LEFT JOIN dynamic_groups dg ON dg.id = j.dynamic_group_id
            {where}
            ORDER BY j.id DESC LIMIT ?
        """,  # nosec B608
            (*cond_params, limit),
        )
        return _list_rows(await cursor.fetchall())
    finally:
        await db.close()


async def get_job(job_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """
            SELECT j.*, p.name AS playbook_name, g.name AS group_name, dg.name AS dynamic_group_name
            FROM jobs j
            JOIN playbooks p ON p.id = j.playbook_id
            LEFT JOIN inventory_groups g ON g.id = j.inventory_group_id
            LEFT JOIN dynamic_groups dg ON dg.id = j.dynamic_group_id
            WHERE j.id = ?
        """,
            (job_id,),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


@tracks_changes("job", "create")
async def create_job(
    playbook_id: int,
    inventory_group_id: int | None,
    credential_id: int | None = None,
    template_id: int | None = None,
    dry_run: bool = True,
    launched_by: str = "",
    priority: int = 2,
    depends_on: list[int] | None = None,
    host_ids: list[int] | None = None,
    ad_hoc_ips: list[str] | None = None,
    parameters: dict | None = None,
    dynamic_group_id: int | None = None,
    approval_required: bool = False,
    saved_job_id: int | None = None,
    ansible_environment_id: int | None = None,
) -> int:
    """Store a new job. ``approval_required``: it waits in
    ``pending_approval`` (never started by the queue) instead of ``queued``.
    ``saved_job_id``: the saved job it was launched from (only to say so;
    the job is tied to it in no other way).
    ``launched_by``: the launcher's username, or the API token's reserved
    name. A job stored without one belongs to nobody and the queue gives it
    no rights; it is never stored under a name an account could hold.

    A job with a template stores ``template_sha256``, the digest of the
    template text as it is now (``get_template_digest``): the queue runs the
    job only while the template still holds that text."""
    template_sha256 = await get_template_digest(template_id)
    db = await _dbcore.get_db()
    try:
        job_id = await insert_job_row(
            db,
            playbook_id=playbook_id,
            inventory_group_id=inventory_group_id,
            credential_id=credential_id,
            template_id=template_id,
            dry_run=dry_run,
            launched_by=launched_by,
            priority=priority,
            depends_on=depends_on,
            host_ids=host_ids,
            ad_hoc_ips=ad_hoc_ips,
            parameters=parameters,
            dynamic_group_id=dynamic_group_id,
            approval_required=approval_required,
            saved_job_id=saved_job_id,
            template_sha256=template_sha256,
            ansible_environment_id=ansible_environment_id,
        )
        await db.commit()
        return job_id
    finally:
        await db.close()


async def announce_job_created(job_id: int) -> None:
    """Tell the object-change subscribers of a job stored with
    ``insert_job_row``, once its transaction is committed (``create_job``
    does this itself)."""
    if not wants_object_type("job"):
        return
    after = await fetch_object_snapshot("job", int(job_id))
    if after is not None:
        await emit_object_change("job", "create", int(job_id), after=after)


async def insert_job_row(
    db,
    *,
    playbook_id: int,
    inventory_group_id: int | None,
    credential_id: int | None,
    template_id: int | None,
    dry_run: bool,
    launched_by: str,
    priority: int = 2,
    depends_on: list[int] | None = None,
    host_ids: list[int] | None = None,
    ad_hoc_ips: list[str] | None = None,
    parameters: dict | None = None,
    dynamic_group_id: int | None = None,
    approval_required: bool = False,
    saved_job_id: int | None = None,
    template_sha256: str | None = None,
    workflow_run_id: int | None = None,
    workflow_step: str | None = None,
    ansible_environment_id: int | None = None,
    remote_plan: dict | None = None,
    remote_nonce: str | None = None,
) -> int:
    """Insert a job on the caller's connection and return its id. Nothing
    is committed: the caller's transaction decides, so a job and what
    records it (a schedule's run, a step of a workflow run) are stored
    together or not at all. ``template_sha256``: the caller's
    ``get_template_digest`` of the template, read before its transaction.
    ``workflow_run_id`` and ``workflow_step``: the run and step the job is
    made for. The other fields are ``create_job``'s."""
    cursor = await db.execute(
        """INSERT INTO jobs
           (playbook_id, inventory_group_id, credential_id, template_id,
            dry_run, status, priority, depends_on, queued_at, launched_by,
            host_ids, ad_hoc_ips, parameters, dynamic_group_id, approval_status,
            template_sha256, saved_job_id, workflow_run_id, workflow_step, ansible_environment_id,
            remote_plan, remote_nonce)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            playbook_id,
            inventory_group_id,
            credential_id,
            template_id,
            1 if dry_run else 0,
            JOB_PENDING_APPROVAL if approval_required else "queued",
            priority,
            json.dumps(depends_on or []),
            datetime.now(UTC).isoformat(),
            launched_by,
            json.dumps(host_ids) if host_ids else None,
            json.dumps(ad_hoc_ips) if ad_hoc_ips else None,
            json.dumps(parameters) if parameters else None,
            dynamic_group_id,
            "pending" if approval_required else "not_required",
            template_sha256,
            saved_job_id,
            workflow_run_id,
            workflow_step,
            ansible_environment_id,
            json.dumps(remote_plan) if remote_plan else None,
            remote_nonce,
        ),
    )
    job_id = int(cursor.lastrowid)
    if remote_plan:
        from routes.db.remote_jobs import insert_attempts

        await insert_attempts(db, job_id, remote_plan)
    return job_id


@tracks_changes("job", "update", id_arg="job_id")
async def finish_job(
    job_id: int,
    status: str,
    hosts_ok: int = 0,
    hosts_failed: int = 0,
    hosts_skipped: int = 0,
    *,
    only_from: Iterable[str] | None = None,
    before_its_run: bool = False,
    outputs: dict | None = None,
    end_reason: str | None = None,
) -> bool:
    """End a job in ``status``. ``outputs``: what the job hands to a
    workflow (``jobs.outputs_json``: the task's declared values and the
    devices that finished and failed), stored with the status in one
    statement so nobody reads one without the other. ``only_from``: only while the job is in one
    of these statuses, so that a job cancelled meanwhile keeps its status.
    ``before_its_run``: the queue ends it and no runner reported; its
    ``end_reason`` becomes ``not_started`` when it was still queued (nothing
    was sent to a device), else ``interrupted`` (it was marked running, and
    how far it got is not known). ``end_reason``: the runner itself says the
    run was not started or was cut short (an isolated Ansible run that was
    refused, or stopped by a limit or a dead runner). Returns whether the
    job was changed."""
    params: list = [
        status,
        datetime.now(UTC).isoformat(),
        hosts_ok,
        hosts_failed,
        hosts_skipped,
        json.dumps(outputs) if outputs is not None else None,
    ]
    reason = (
        f", end_reason = CASE WHEN status = 'queued' THEN '{JOB_END_NOT_STARTED}' ELSE '{JOB_END_INTERRUPTED}' END"
        if before_its_run
        else ""
    )
    if not before_its_run and end_reason in (JOB_END_NOT_STARTED, JOB_END_INTERRUPTED):
        reason = ", end_reason = ?"
        params.append(end_reason)
    params.append(job_id)
    # Once recovery has recorded an interruption, even a late result must
    # agree with the failed run and its notice.
    condition = " AND end_reason <> ?"
    params.append(JOB_END_INTERRUPTED)
    if only_from is not None:
        current = tuple(only_from)
        condition += f" AND status IN ({','.join('?' * len(current))})"
        params.extend(current)
    if before_its_run:
        # Another dispatcher may have won while this one was preparing.
        # If the winner itself died before launch, its heartbeat will expire.
        condition += f" AND NOT (status = 'running' AND {_OPEN_JOB_SCHEDULE})"
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE jobs SET status=?, finished_at=?, hosts_ok=?,
               hosts_failed=?, hosts_skipped=?, outputs_json=?{reason} WHERE id=?{condition}""",  # nosec B608 - placeholders and constants only
            tuple(params),
        )
        await db.commit()
        return cursor.rowcount == 1
    finally:
        await db.close()


async def add_job_event(job_id: int, level: str, message: str, host: str = ""):
    await add_job_events(job_id, [(level, message, host)])


async def add_job_events(job_id: int, events: list[tuple[str, str, str]]) -> None:
    """Persist multiple ordered job events in one transaction."""
    if not events:
        return
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            "INSERT INTO job_events (job_id, level, host, message) VALUES (?,?,?,?)",
            [(job_id, level, host, message) for level, message, host in events],
        )
        await db.commit()
    finally:
        await db.close()


async def get_job_events(job_id: int, limit: int = 10000, *, after_id: int | None = None) -> list[dict]:
    """Return job events in chronological order, capped to the most recent
    ``limit``. A verbose multi-host job can emit tens of thousands of lines;
    both the REST endpoint and the WebSocket history replay bound the payload
    so a reconnect can't stream the whole unbounded log. A live cursor reads
    the *next* page instead, even if a large batch arrived while sending.
    """
    db = await _dbcore.get_db(read_only=True)
    try:
        safe_limit = max(1, int(limit))
        if after_id is None:
            cursor = await db.execute(
                "SELECT * FROM (SELECT * FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (job_id, safe_limit),
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM job_events WHERE job_id=? AND id>? ORDER BY id LIMIT ?",
                (job_id, after_id, safe_limit),
            )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_job_failed_hosts(job_id: int, limit: int = 20) -> list[str]:
    """The devices of a job that failed, by name, at most ``limit``: the
    hosts an ``error`` event names, which is how a run counts a failed
    device (``routes.runner.HostOutcomes``). Names only: the text of an
    event is device output and is not returned."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT DISTINCT host FROM job_events WHERE job_id = ? AND level = 'error' AND host <> '' "
            "ORDER BY host LIMIT ?",
            (int(job_id), max(1, int(limit))),
        )
        return [str(row["host"]) for row in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def delete_expired_jobs(retention_days: int) -> int:
    """Delete completed jobs older than retention_days and return deleted row count.
    A job that a step of an unfinished workflow run points at is kept."""
    db = await _dbcore.get_db()
    try:
        safe_days = max(1, int(retention_days))
        finished_sql, finished_params = job_finished_condition()
        cursor = await db.execute(
            f"""
            DELETE FROM jobs
            WHERE {finished_sql}
              AND COALESCE(finished_at, started_at, queued_at) IS NOT NULL
              AND COALESCE(finished_at, started_at, queued_at)::timestamp <= (NOW() - (?::int * INTERVAL '1 day'))
              AND NOT EXISTS (
                  SELECT 1 FROM workflow_run_steps s JOIN workflow_runs r ON r.id = s.run_id
                  WHERE s.job_id = jobs.id AND r.state IN ('running', 'held', 'cancelling'))
            """,  # nosec B608 - fixed condition, values bound
            (*finished_params, safe_days),
        )
        await db.commit()
        return cursor.rowcount or 0
    finally:
        await db.close()


@asynccontextmanager
async def _job_start_transaction(job_id: int):
    """Take the same locks as a schedule change: schedule first, then job.
    If the change won, the queued-only update sees its cancellation."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            await db.execute(
                "SELECT js.id FROM job_schedule_runs r JOIN job_schedules js ON js.id = r.schedule_id "
                "WHERE r.job_id = ? FOR UPDATE OF js",
                (job_id,),
            )
            yield db
        await db.commit()
    finally:
        await db.close()


@tracks_changes("job", "update", id_arg="job_id")
async def start_ansible_job(job_id: int) -> dict | None:
    """Claim the job and snapshot the current version in the same statement.

    A pre-upgrade queue entry has no selection and belongs to Built-in.
    A deleted selection must never fall back to the task or Built-in.
    """
    async with _job_start_transaction(job_id) as db:
        cursor = await db.execute(
            """UPDATE jobs AS j SET status='running', started_at=?, runner_heartbeat_at=clock_timestamp(),
                      ansible_environment_id=e.id, ansible_environment_name=e.name,
                      ansible_environment_version=e.version
               FROM ansible_environments e JOIN ansible_environment_versions v
                 ON v.environment_id=e.id AND v.version=e.version
               WHERE j.id=? AND j.status='queued' AND e.id=COALESCE(j.ansible_environment_id, 0)
               RETURNING e.id, e.name, e.version, v.pins, v.check_result""",
            (datetime.now(UTC).isoformat(), job_id),
        )
        row = row_to_dict(await cursor.fetchone())
        if row is None:
            cursor = await db.execute("SELECT 1 FROM jobs WHERE id=? AND status='queued'", (job_id,))
            if await cursor.fetchone():
                raise LookupError("Ansible environment unavailable")
            return None
        row["pins"] = json.loads(row["pins"])
        row["check_result"] = json.loads(row["check_result"] or "{}")
        return row


@tracks_changes("job", "update", id_arg="job_id")
async def start_job(job_id: int) -> bool:
    """Transition a queued job to running with started_at timestamp.

    Returns True only when this call won the queued→running transition; a
    False return means another path (a concurrent queue kick, a cancel)
    already moved the job, and the caller must NOT launch the runner."""
    async with _job_start_transaction(job_id) as db:
        cursor = await db.execute(
            "UPDATE jobs SET status = 'running', started_at = ?, runner_heartbeat_at = clock_timestamp() "
            "WHERE id = ? AND status = 'queued'",
            (datetime.now(UTC).isoformat(), job_id),
        )
        return cursor.rowcount == 1


@tracks_changes("job", "update", id_arg="job_id")
async def cancel_job(job_id: int, cancelled_by: str = "") -> bool:
    """Cancel a job awaiting approval, queued or running. Returns True if
    the job was updated."""
    db = await _dbcore.get_db()
    try:
        now = datetime.now(UTC).isoformat()
        cursor = await db.execute(
            """UPDATE jobs SET status = 'cancelled', cancelled_at = ?, cancelled_by = ?,
               finished_at = COALESCE(finished_at, ?)
               WHERE id = ? AND status IN ('pending_approval', 'queued', 'running')""",
            (now, cancelled_by, now, job_id),
        )
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


async def update_job_priority(job_id: int, priority: int) -> bool:
    """Update the priority of a queued job."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE jobs SET priority = ? WHERE id = ? AND status = 'queued'",
            (max(0, min(4, priority)), job_id),
        )
        await db.commit()
        return (cursor.rowcount or 0) > 0
    finally:
        await db.close()


@tracks_changes("job", "update", id_arg="job_id")
async def decide_job_approval(job_id: int, *, approve: bool, decided_by: str, comment: str = "") -> bool:
    """Record an approval decision on a job awaiting approval: approved moves
    it to ``queued`` (the queue picks it up as usual), denied to ``denied``
    (terminal). Returns False when the job was no longer awaiting approval
    (another decision or a cancel won)."""
    now = datetime.now(UTC).isoformat()
    if approve:
        sql = (
            "UPDATE jobs SET status = 'queued', approval_status = 'approved', approved_by = ?,"
            " approved_at = ?, approval_comment = ? WHERE id = ? AND status = ?"
        )
        params: tuple = (decided_by, now, comment, job_id, JOB_PENDING_APPROVAL)
    else:
        sql = (
            "UPDATE jobs SET status = ?, approval_status = 'denied', approved_by = ?,"
            " approved_at = ?, approval_comment = ?, finished_at = ? WHERE id = ? AND status = ?"
        )
        params = (JOB_DENIED, decided_by, now, comment, now, job_id, JOB_PENDING_APPROVAL)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(sql, params)
        if not approve and cursor.rowcount == 1:
            await db.execute(
                "UPDATE job_attempts SET state='not_started' WHERE job_id=? AND state='waiting'", (job_id,)
            )
        await db.commit()
        return (cursor.rowcount or 0) == 1
    finally:
        await db.close()


async def get_jobs_pending_approval(
    *,
    group_ids: Iterable[int] | None = None,
    launched_by: str | None = None,
    exclude_launched_by: str | None = None,
    limit: int = 200,
) -> list[dict]:
    """Jobs awaiting approval, oldest first. ``group_ids`` (object scope):
    only jobs whose every target is in those inventory groups
    (``job_scope_condition``); ``exclude_launched_by``: leave out the jobs
    this user launched (they cannot approve their own)."""
    cond, cond_params = job_scope_condition(group_ids, launched_by)
    extra = f" AND {cond}" if cond else ""
    params: list = [JOB_PENDING_APPROVAL, *cond_params]
    if exclude_launched_by:
        extra += " AND COALESCE(j.launched_by, '') <> ?"
        params.append(exclude_launched_by)
    params.append(max(1, int(limit)))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT j.*, p.name AS playbook_name, g.name AS group_name, dg.name AS dynamic_group_name
               FROM jobs j
               JOIN playbooks p ON p.id = j.playbook_id
               LEFT JOIN inventory_groups g ON g.id = j.inventory_group_id
               LEFT JOIN dynamic_groups dg ON dg.id = j.dynamic_group_id
               WHERE j.status = ?{extra}
               ORDER BY j.queued_at ASC, j.id ASC LIMIT ?""",  # nosec B608 - fixed clauses, values bound
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_job_queue(*, group_ids: Iterable[int] | None = None, launched_by: str | None = None) -> list[dict]:
    """Get all queued and running jobs ordered by priority (desc) then
    queued_at (asc). ``group_ids`` (object scope): only jobs whose every
    target is in those inventory groups (``job_scope_condition``)."""
    cond, cond_params = job_scope_condition(group_ids, launched_by)
    extra = f" AND {cond}" if cond else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT j.*, p.name AS playbook_name, g.name AS group_name
               FROM jobs j
               JOIN playbooks p ON p.id = j.playbook_id
               LEFT JOIN inventory_groups g ON g.id = j.inventory_group_id
               WHERE j.status IN ('queued', 'running'){extra}
               ORDER BY j.status = 'running' DESC, j.priority DESC, j.queued_at ASC""",  # nosec B608
            cond_params,
        )
        return _list_rows(await cursor.fetchall())
    finally:
        await db.close()


async def get_queued_jobs(limit: int | None = None) -> list[dict]:
    """The queued jobs in the order they start: highest priority first, then
    earliest queued. ``limit``: only the first that many."""
    sql = """SELECT j.* FROM jobs j
             WHERE j.status = 'queued'
             ORDER BY j.priority DESC, j.queued_at ASC"""
    params: tuple[int, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (int(limit),)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_next_queued_job() -> dict | None:
    """Get the next job to run: highest priority first, then earliest queued."""
    queued = await get_queued_jobs(limit=1)
    return queued[0] if queued else None


async def get_unmet_job_dependencies(job_id: int) -> dict[int, str]:
    """The jobs ``job_id`` depends on that have not ended in ``success``, with
    the status each is in. Empty: the job may start. A dependency that no
    longer exists holds nothing back."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT depends_on FROM jobs WHERE id = ?", (job_id,))
        row = await cursor.fetchone()
        if not row:
            return {}
        deps = json.loads(row[0] or "[]")
        if not deps:
            return {}
        placeholders = ",".join("?" for _ in deps)
        cursor = await db.execute(
            f"""SELECT id, status FROM jobs
                WHERE id IN ({placeholders}) AND status != 'success'""",  # nosec B608 - placeholders only
            tuple(deps),
        )
        return {int(dep[0]): str(dep[1]) for dep in await cursor.fetchall()}
    finally:
        await db.close()


async def check_job_dependencies_met(job_id: int) -> bool:
    """Check if all dependency jobs have completed successfully."""
    return not await get_unmet_job_dependencies(job_id)


async def get_running_job_count() -> int:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'running'")
        return await fetch_scalar(cursor, 0)
    finally:
        await db.close()


async def renew_job_runner(job_id: int) -> bool | None:
    """Renew the local runner's claim, returning whether it needs heartbeats.

    None means the claim is gone: never launch in that case. The job id
    identifies one attempt: only the queued -> running winner calls this,
    and a retry always gets a new id. The UPDATE races recovery on the same
    row, so either the heartbeat wins or the job is no longer running.
    """
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE jobs SET runner_heartbeat_at = clock_timestamp()
                WHERE id = ? AND status = 'running' AND remote_plan IS NULL
                RETURNING {_OPEN_JOB_SCHEDULE} AS scheduled""",  # nosec B608 - fixed predicate
            (job_id,),
        )
        row = await cursor.fetchone()
        await db.commit()
        return bool(row[0]) if row is not None else None
    finally:
        await db.close()


async def reap_orphaned_running_jobs(*, scheduled_only: bool = False) -> list[int]:
    """Fail local jobs whose runner stopped reporting. Outside open schedules
    retain the startup-only cleanup. Remote jobs have their own leases.

    Check expiry in the UPDATE itself so a concurrent renewal or completion
    that wins the row lock is respected. Use the same database clock as start.

    Re-queuing is deliberately avoided: an interrupted config/
    firmware push must not silently re-execute - the operator re-runs it.
    ``end_reason`` says ``interrupted``, so a workflow run holds at that step
    instead of following its failure link.

    Returns the affected job ids so the caller can emit job events.
    """
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE jobs SET status = 'failed', finished_at = clock_timestamp()::text, end_reason = ?
                WHERE status = 'running' AND remote_plan IS NULL
                  AND CASE WHEN {_OPEN_JOB_SCHEDULE}
                           THEN runner_heartbeat_at IS NULL
                             OR runner_heartbeat_at <= clock_timestamp() - INTERVAL '90 seconds'
                           ELSE ? END
                RETURNING id""",  # nosec B608 - fixed predicate
            (JOB_END_INTERRUPTED, not scheduled_only),
        )
        ids = [row[0] for row in await cursor.fetchall()]
        await db.commit()
        return ids
    finally:
        await db.close()


# ═════════════════════════════════════════════════════════════════════════════
# Dashboard Stats
# ═════════════════════════════════════════════════════════════════════════════


async def get_dashboard_stats() -> dict:
    # One round-trip, one pass over jobs (was seven separate COUNT scans,
    # four of them over jobs), on a read-pool connection.
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT
                   (SELECT COUNT(*) FROM hosts),
                   (SELECT COUNT(*) FROM inventory_groups),
                   (SELECT COUNT(*) FROM playbooks),
                   COUNT(*),
                   COALESCE(SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(CASE WHEN status IN ('success', 'partial', 'failed') THEN 1 ELSE 0 END), 0)
               FROM jobs"""
        )
        row = await cursor.fetchone()
        total_hosts, total_groups, total_playbooks, total_jobs, running_jobs, successful_jobs, completed_jobs = row
        success_rate = round(successful_jobs / completed_jobs * 100) if completed_jobs > 0 else 0

        return {
            "total_hosts": total_hosts,
            "total_groups": total_groups,
            "total_playbooks": total_playbooks,
            "total_jobs": total_jobs,
            "running_jobs": running_jobs,
            "success_rate": success_rate,
        }
    finally:
        await db.close()
