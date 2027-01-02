"""Job schedules (``job_schedules``): a saved job or a workflow run once or
on a calendar as the person who made the schedule
(``netcontrol/routes/job_schedules.py``). ``target_kind`` says which; a
workflow's schedule has no saved job, and its runs name a workflow run
(``workflow_run_id``) where a saved job's name a job.

``revision`` goes up by one with every saved change; a change names the
revision it was made from and does nothing when the row has moved on.
``next_due_utc`` is set only while ``state`` is ``enabled``. Deleting is
archiving: the row stays, never runs again and is left out of lists. A
schedule belongs to its creator; nobody else's is listed for a user who is
not an admin, and an admin limited to some inventory groups is given only
those whose saved job has every target readable (filtered in SQL).

``job_schedule_runs`` is the history: one row per schedule and start that
came due, with the job it made or why there is none. A start is decided in
one transaction on the schedule's locked row (``decide_job_schedule_run``):
the run, its job and the schedule's next start are stored together, so two
servers on one database, or one server restarted in the middle, make one
job for a start. ``active_run_id`` holds the run whose job has not ended.

A run that is over owes a notice to the notification channels its schedule
names (``notify_channel_ids``, ``notify_on_success``;
``netcontrol/job_schedule_notices.py``). ``notified_at`` is set in the
transaction that stores the notice in the notification outbox
(``settle_job_schedule_run_notice``), so it is stored once.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime

import routes.database as _dbcore
from routes.database import row_to_dict, rows_to_list
from routes.db import jobs as _jobs, workflows as _workflows
from routes.db.jobs import JOB_FINISHED_STATUSES, target_scope_condition
from routes.db.notification_outbox import insert_notification_outbox_rows

__all__ = [
    "JOB_SCHEDULE_RUN_OUTCOMES",
    "JOB_SCHEDULE_STATES",
    "create_job_schedule",
    "database_utc_now",
    "decide_job_schedule_run",
    "delete_expired_job_schedule_runs",
    "expire_job_schedule_runs",
    "get_job_schedule",
    "get_job_schedule_run_for_job",
    "has_queued_scheduled_job",
    "latest_job_schedule_runs",
    "list_due_job_schedule_ids",
    "list_job_schedule_runs",
    "list_job_schedule_runs_to_notify",
    "list_job_schedules",
    "release_finished_job_schedule_runs",
    "settle_job_schedule_run_notice",
    "update_job_schedule",
]

JOB_SCHEDULE_STATES = ("enabled", "paused", "archived")
# What a schedule decided for a start: a job was made; the start was seen
# too late; it was passed over (the run before it had not ended, a
# maintenance window blocks changes, no host matched); or it could not be
# made as the creator any more, which also pauses the schedule.
JOB_SCHEDULE_RUN_OUTCOMES = ("started", "missed", "skipped", "refused")
# The statuses of a job that has not started.
_UNSTARTED = (_jobs.JOB_PENDING_APPROVAL, "queued")

# The columns a create or a change may write.
_COLUMNS = (
    "name",
    "saved_job_id",
    "saved_job_name",
    "saved_job_version",
    "playbook_id",
    "template_sha256",
    "credential_id",
    "time_zone",
    "rule_json",
    "state",
    "reason",
    "next_due_utc",
    "notify_channel_ids",
    "notify_on_success",
    "target_kind",
    "workflow_id",
    "workflow_name",
    "workflow_version",
    "workflow_commits",
)

# A schedule with its credential's name and what its saved job or workflow is now.
_SELECT = (
    "SELECT js.*, c.name AS credential_name, s.version AS saved_job_current_version, "
    "s.commit_mode AS saved_job_commit_mode, w.id AS workflow_live_id, w.version AS workflow_current_version "
    "FROM job_schedules js "
    "LEFT JOIN credentials c ON c.id = js.credential_id "
    "LEFT JOIN saved_jobs s ON s.id = js.saved_job_id "
    "LEFT JOIN workflows w ON w.id = js.workflow_id"
)
# A run with what its job or its workflow run is now.
_RUN_JOINS = "LEFT JOIN jobs j ON j.id = r.job_id LEFT JOIN workflow_runs wr ON wr.id = r.workflow_run_id"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _value(column: str, value):
    if column == "rule_json":
        return json.dumps(value or {}, sort_keys=True)
    if column == "notify_channel_ids":
        return json.dumps([str(c) for c in value or []])
    if column in ("notify_on_success", "workflow_commits"):
        return 1 if value else 0
    return value


def _channel_ids(stored: object) -> list[str]:
    """The stored ``notify_channel_ids`` as a list of ids."""
    try:
        ids = json.loads(stored) if isinstance(stored, str) else stored
    except ValueError:
        return []
    return [str(c) for c in ids] if isinstance(ids, list) else []


def _decode(row: dict | None) -> dict | None:
    if row is None:
        return None
    try:
        rule = json.loads(row.pop("rule_json", None) or "{}")
    except TypeError, ValueError:
        rule = {}
    row["rule"] = rule if isinstance(rule, dict) else {}
    row["saved_job_commit"] = bool(row.pop("saved_job_commit_mode", 0))
    row["workflow_commits"] = bool(row.get("workflow_commits"))
    # The id is kept without a reference: a deleted workflow is one it no longer finds.
    row["workflow_deleted"] = row.get("target_kind") == "workflow" and row.pop("workflow_live_id", None) is None
    row.pop("workflow_live_id", None)
    row["notify_channel_ids"] = _channel_ids(row.get("notify_channel_ids"))
    row["notify_on_success"] = bool(row.get("notify_on_success"))
    return row


async def database_utc_now() -> datetime:
    """The database server's clock, in UTC. Schedules count from this one
    clock so that two app servers agree on what is due."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT EXTRACT(EPOCH FROM clock_timestamp()) AS epoch")
        row = row_to_dict(await cursor.fetchone()) or {}
        return datetime.fromtimestamp(float(row["epoch"]), UTC)
    finally:
        await db.close()


async def get_job_schedule(schedule_id: int) -> dict | None:
    """One schedule (archived ones too) with ``rule`` decoded,
    ``credential_name``, ``saved_job_current_version`` and
    ``saved_job_commit``; for a workflow's schedule ``workflow_deleted``
    and ``workflow_current_version``; ``None`` when unknown. Access is the caller's to
    check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SELECT} WHERE js.id = ?", (int(schedule_id),))  # nosec B608 - fixed text
        return _decode(row_to_dict(await cursor.fetchone()))
    finally:
        await db.close()


async def list_job_schedules(
    *,
    creator_id: int | None = None,
    group_ids: Iterable[int] | None = None,
    viewer_id: int | None = None,
) -> list[dict]:
    """The schedules that are not archived, by name. ``creator_id``: only
    that user's (``None``: everyone's, for an admin). ``group_ids``: the
    caller's readable inventory groups (object-level permissions; ``None``:
    unrestricted): every stored target of the saved job must be in them, as
    for the saved job itself. A workflow's schedule has no targets of its
    own to compare, so a caller limited to some groups is given only those
    ``viewer_id`` made."""
    conditions = ["js.state <> 'archived'"]
    params: list = []
    if creator_id is not None:
        conditions.append("js.creator_id = ?")
        params.append(int(creator_id))
    if group_ids is not None:
        ids = tuple(group_ids)
        if not ids:
            return []
        scope_sql, scope_params = target_scope_condition(ids, "1 = 1", (), "s")
        conditions.append(
            f"((js.target_kind <> 'workflow' AND {scope_sql}) OR (js.target_kind = 'workflow' AND js.creator_id = ?))"
        )
        params.extend([*scope_params, int(viewer_id or 0)])
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_SELECT} WHERE {' AND '.join(conditions)} ORDER BY LOWER(js.name), js.id",  # nosec B608 - fixed clauses, values bound
            tuple(params),
        )
        return [row for row in (_decode(r) for r in rows_to_list(await cursor.fetchall())) if row is not None]
    finally:
        await db.close()


async def create_job_schedule(fields: dict, *, creator_id: int, creator_name: str) -> int | None:
    """Store a schedule (``fields``: the columns a change may write) owned
    by user ``creator_id``. Returns its id, or None if the account became
    unavailable during review."""
    now = _now()
    columns = [c for c in _COLUMNS if c in fields]
    names = (*columns, "creator_name", "updated_by", "created_at", "updated_at")
    db = await _dbcore.get_db()
    try:
        # Hold the creator through commit. A concurrent disable or delete
        # either sees this schedule or prevents the insert altogether.
        cursor = await db.execute(
            f"INSERT INTO job_schedules (creator_id, {', '.join(names)}) "  # nosec B608 - fixed column names
            f"SELECT id, {','.join('?' * len(names))} FROM users WHERE id = ? AND disabled = 0 FOR SHARE RETURNING id",
            (*(_value(c, fields[c]) for c in columns), creator_name, creator_name, now, now, int(creator_id)),
        )
        schedule_id = int(cursor.lastrowid) if cursor.rowcount else None
        await db.commit()
        return schedule_id
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def update_job_schedule(
    schedule_id: int,
    fields: dict,
    *,
    updated_by: str,
    expected_revision: int | None = None,
    from_states: Iterable[str] = (),
) -> tuple[bool, int | None]:
    """Write ``fields`` and raise the revision by one. With
    ``expected_revision`` only when the row still has that revision; with
    ``from_states`` only while it is in one of them. Return whether the
    change took effect and the id of any unstarted job it cancelled."""
    columns = [c for c in _COLUMNS if c in fields]
    assignments = [f"{c} = ?" for c in columns] + ["updated_by = ?", "updated_at = ?", "revision = revision + 1"]
    params: list = [*(_value(c, fields[c]) for c in columns), updated_by, _now(), int(schedule_id)]
    where = "id = ?"
    if fields.get("state") == "enabled":
        # A disable need not change the revision of an already paused row.
        where += " AND EXISTS (SELECT 1 FROM users WHERE id = job_schedules.creator_id AND disabled = 0 FOR SHARE)"
    elif fields.get("state") == "paused":
        # A final dispatch may have auto-paused while the user was pressing
        # Pause. An explicit pause still withdraws that last waiting job.
        where += " AND (state = 'enabled' OR (state = 'paused' AND reason = 'once_done' AND active_run_id IS NOT NULL))"
    if expected_revision is not None:
        where += " AND revision = ?"
        params.append(int(expected_revision))
    states = [s for s in from_states if s in JOB_SCHEDULE_STATES]
    if states:
        where += f" AND state IN ({','.join('?' * len(states))})"
        params.extend(states)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE job_schedules SET {', '.join(assignments)} WHERE {where} RETURNING id, active_run_id",  # nosec B608 - fixed column names
            tuple(params),
        )
        # Use the hold under the schedule lock, not the one the handler saw:
        # dispatch may have made a job in between without changing the revision.
        row = row_to_dict(await cursor.fetchone())
        cancelled = None
        if row and row["active_run_id"] is not None:
            now = await _dbcore.database_utc_now()
            cancelled = await _cancel_unstarted_run(
                db, row["active_run_id"], now.isoformat(), updated_by, "schedule_changed"
            )
            if cancelled is not None:
                await _release(db, row, now)
        await db.commit()
        return row is not None, cancelled
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


# ── Runs: what each due start became ─────────────────────────────────────────


def _instant(text: object) -> datetime | None:
    """A stored UTC instant, or None."""
    if not isinstance(text, str) or not text:
        return None
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def list_due_job_schedule_ids(now: datetime, limit: int = 50) -> list[int]:
    """The enabled schedules whose next start is at or before ``now``,
    longest due first, at most ``limit``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id FROM job_schedules WHERE state = 'enabled' AND next_due_utc IS NOT NULL "
            "AND next_due_utc <= ? ORDER BY next_due_utc, id LIMIT ?",
            (now.astimezone(UTC).isoformat(), max(1, int(limit))),
        )
        return [int(row["id"]) for row in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def _lock_schedule(db, schedule_id: int) -> dict | None:
    """The schedule's row, locked until the transaction ends. ``None`` when
    another transaction holds it (another server is deciding, or an edit is
    being saved) or it does not exist: the caller leaves it for later."""
    cursor = await db.execute("SELECT * FROM job_schedules WHERE id = ? FOR UPDATE SKIP LOCKED", (int(schedule_id),))
    return row_to_dict(await cursor.fetchone())


async def _release(db, row: dict, now: datetime) -> bool:
    """Free the locked schedule ``row`` when the job (for a workflow's
    schedule, the workflow run) of its active run has ended: the run keeps how the job ended, the schedule keeps when
    (``last_release_utc``). ``row`` is updated. True when it was freed."""
    run_id = row.get("active_run_id")
    if run_id is None:
        return False
    cursor = await db.execute(
        "SELECT r.id, r.job_id, r.workflow_run_id, r.job_status, j.status AS live_status, j.finished_at, "
        "wr.state AS run_state, wr.finished_at AS run_finished_at "
        f"FROM job_schedule_runs r {_RUN_JOINS} WHERE r.id = ?",  # nosec B608 - fixed text
        (int(run_id),),
    )
    run = row_to_dict(await cursor.fetchone())
    released = now.astimezone(UTC)
    if run is not None:
        if run.get("workflow_run_id") is not None:
            # A workflow's schedule waits for the whole run, not for a step's job.
            status = run.get("run_state")
            if status in _workflows.WORKFLOW_RUN_OPEN_STATES:
                return False
            ended = _instant(run.get("run_finished_at"))
        else:
            status = run.get("live_status")
            if status is not None and status not in JOB_FINISHED_STATUSES:
                return False
            ended = _instant(run.get("finished_at"))
        # A job or run that retention removed had ended; how is no longer known here.
        released = min(released, ended) if ended is not None else released
        await db.execute(
            "UPDATE job_schedule_runs SET job_status = ?, closed_at = ? WHERE id = ?",
            (status or run.get("job_status") or "removed", released.isoformat(), int(run_id)),
        )
    await db.execute(
        "UPDATE job_schedules SET active_run_id = NULL, last_release_utc = ? WHERE id = ?",
        (released.isoformat(), int(row["id"])),
    )
    row["active_run_id"], row["last_release_utc"] = None, released.isoformat()
    return True


async def _decide(db, schedule_id: int, decision: dict) -> dict:
    row = await _lock_schedule(db, schedule_id)
    if row is None:
        return {"result": "locked"}
    now = await _dbcore.database_utc_now()
    await _release(db, row, now)
    due = _instant(decision.get("due_utc"))
    stale = {"result": "stale"}
    if (
        due is None
        or row.get("state") != "enabled"
        or int(row.get("revision") or 0) != int(decision.get("revision") or 0)
        or row.get("next_due_utc") != decision.get("cursor")
        or row.get("saved_job_id") != decision.get("saved_job_id")
        or row.get("credential_id") != decision.get("credential_id")
        or row.get("workflow_id") != decision.get("workflow_id")
    ):
        return stale
    outcome, reason = str(decision.get("outcome") or ""), str(decision.get("reason") or "")
    # A later start has come due since this one was looked at: it is the
    # one to decide, and this one joins the starts missed before it.
    stale_at = _instant(decision.get("stale_at"))
    if stale_at is not None and now >= stale_at:
        return stale
    # Too late by now for anything but "missed": the next pass records that.
    late_after = _instant(decision.get("late_after"))
    if outcome != "missed" and late_after is not None and now > late_after:
        return stale
    workflow_run = decision.get("workflow_run") if row.get("target_kind") == "workflow" else None
    if outcome == "launch" and row.get("target_kind") == "workflow":
        if not workflow_run:
            return stale
    elif outcome == "launch":
        cursor = await db.execute("SELECT version FROM saved_jobs WHERE id = ?", (row.get("saved_job_id"),))
        saved = row_to_dict(await cursor.fetchone())
        if saved is None or int(saved["version"]) != int(row.get("saved_job_version") or 0):
            return stale

    next_due = decision.get("next_due_utc")
    consumed = _instant(row.get("last_consumed_utc"))
    cursor = await db.execute(
        "SELECT id FROM job_schedule_runs WHERE schedule_id = ? AND due_utc = ?", (int(schedule_id), due.isoformat())
    )
    if (consumed is not None and consumed >= due) or await cursor.fetchone() is not None:
        # Already decided (the clock was set back, or an edit named a used start): only move on.
        outcome, reason, pause = "", "", "" if next_due else "once_done"
    else:
        released = _instant(row.get("last_release_utc"))
        busy = row.get("active_run_id") is not None or (released is not None and released > due)
        if outcome in ("launch", "skipped") and busy:
            outcome, reason = "skipped", "previous_run_active"
        pause = reason if outcome == "refused" else ("" if next_due else "once_done")

    job_id = None
    job_status = ""
    run_id = None
    workflow_run_id = None
    stamp = now.astimezone(UTC).isoformat()
    if outcome:
        if outcome == "launch" and workflow_run:
            try:
                workflow_run_id = await _workflows.insert_workflow_run(
                    db,
                    int(row["workflow_id"]),
                    expected_version=int(row.get("workflow_version") or 0),
                    started_via="schedule",
                    **workflow_run,
                )
            except _workflows.WorkflowRunLimit as exc:
                # A run of it that has not ended (started by hand, from chat
                # or by another schedule) is in the way: this start is passed over.
                outcome = "skipped"
                reason = "workflow_run_active" if exc.code == "exclusive" else "workflow_run_limit"
            else:
                if workflow_run_id is None:
                    # Edited or deleted since the preparation; nothing was written for it.
                    return stale
                outcome = "started"
        elif outcome == "launch":
            job = dict(decision["job"])
            job_id = await _jobs.insert_job_row(db, **job)
            job_status = _jobs.JOB_PENDING_APPROVAL if job.get("approval_required") else "queued"
            outcome = "started"
        cursor = await db.execute(
            """INSERT INTO job_schedule_runs
               (schedule_id, due_utc, local_time, utc_offset, revision, decided_at, missed_from_utc,
                missed_to_utc, deadline_utc, outcome, reason, job_id, closed_at, workflow_run_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
            (
                int(schedule_id),
                due.isoformat(),
                str(decision.get("local_time") or ""),
                str(decision.get("utc_offset") or ""),
                int(row.get("revision") or 0),
                stamp,
                decision.get("missed_from_utc"),
                decision.get("missed_to_utc"),
                decision.get("deadline_utc") if job_id is not None else None,
                outcome,
                reason,
                job_id,
                None if job_id is not None or workflow_run_id is not None else stamp,
                workflow_run_id,
            ),
        )
        run_id = int(cursor.lastrowid)
    last_consumed = max(consumed, due) if consumed is not None else due
    assignments = "last_consumed_utc = ?, next_due_utc = ?, updated_at = ?"
    params: list = [last_consumed.isoformat(), None if pause else next_due, stamp]
    if job_id is not None or workflow_run_id is not None:
        # A skip or a miss leaves the hold of the run before it alone.
        assignments += ", active_run_id = ?"
        params.append(run_id)
    if pause:
        assignments += ", state = 'paused', reason = ?, revision = revision + 1, updated_by = ?"
        params.extend([pause, "Plexus"])
    await db.execute(f"UPDATE job_schedules SET {assignments} WHERE id = ?", (*params, int(schedule_id)))  # nosec B608 - fixed column names
    return {
        "result": "decided",
        "outcome": outcome,
        "reason": reason,
        "run_id": run_id,
        "job_id": job_id,
        "job_status": job_status,
        "workflow_run_id": workflow_run_id,
        "paused": pause,
    }


async def decide_job_schedule_run(schedule_id: int, decision: dict) -> dict:
    """Decide one due start of a schedule, in one transaction on its locked
    row: store the run (and its job, when ``decision["outcome"]`` is
    ``launch``) and move the schedule to its next start. Either all of it
    is stored or none.

    ``decision`` is what the caller prepared outside the transaction:
    ``revision``, ``cursor`` (the ``next_due_utc`` it read), ``saved_job_id``
    and ``credential_id`` as read; ``due_utc`` (the start decided, the
    latest one due) with ``local_time`` and ``utc_offset``;
    ``missed_from_utc``/``missed_to_utc`` (earlier starts given up with it);
    ``outcome`` (``launch``, ``missed``, ``skipped`` or ``refused``) and
    ``reason`` (a fixed code); ``next_due_utc`` (``None``: there is no later
    start); ``stale_at`` (the start after ``due_utc``) and ``late_after``
    (when ``due_utc`` is too late to start); ``deadline_utc``; and ``job``,
    the keywords of ``insert_job_row``. For a workflow's schedule:
    ``workflow_id`` as read and, instead of ``job``, ``workflow_run`` (the
    starter, inputs and steps of ``insert_workflow_run``); the answer then
    has ``workflow_run_id``, and a start is skipped (``workflow_run_active``,
    ``workflow_run_limit``) while runs of the workflow that have not ended
    are in the way.

    The answer's ``result``: ``locked`` (another server or an edit holds
    the row), ``stale`` (the schedule or the clock moved on since the
    preparation; nothing is stored and a later pass looks again) or
    ``decided``, with ``outcome`` (``started``, ``missed``, ``skipped``,
    ``refused``, or ``""`` when the start had been decided before),
    ``reason``, ``run_id``, ``job_id``, ``job_status`` and ``paused`` (the
    reason the schedule was paused with, else ``""``).

    A start that would launch is skipped (``previous_run_active``) while
    the job of the run before it has not ended, or ended after this start
    (the hold ends when the job does, and that instant is not part of it).
    A missed start stays missed and a refused one refused. A refused start
    pauses the schedule for its creator to review; a schedule with no later
    start is paused as ``once_done``."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            result = await _decide(db, int(schedule_id), decision)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def release_finished_job_schedule_runs(limit: int = 200) -> int:
    """Free the schedules whose active run's job or workflow run has ended (or is gone), so
    their history shows how it ended and their next start is not held up.
    Returns how many were freed."""
    finished = ",".join("?" * len(JOB_FINISHED_STATUSES))
    still_open = ",".join("?" * len(_workflows.WORKFLOW_RUN_OPEN_STATES))
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""SELECT js.id FROM job_schedules js
                LEFT JOIN job_schedule_runs r ON r.id = js.active_run_id
                {_RUN_JOINS}
                WHERE js.active_run_id IS NOT NULL AND (
                    (r.workflow_run_id IS NULL AND (j.id IS NULL OR j.status IN ({finished})))
                    OR (r.workflow_run_id IS NOT NULL AND (wr.id IS NULL OR wr.state NOT IN ({still_open}))))
                ORDER BY js.id LIMIT ?""",  # nosec B608 - placeholders and fixed text only
            (*JOB_FINISHED_STATUSES, *_workflows.WORKFLOW_RUN_OPEN_STATES, max(1, int(limit))),
        )
        ids = [int(row["id"]) for row in rows_to_list(await cursor.fetchall())]
        freed = 0
        for schedule_id in ids:
            async with db.atomic():
                row = await _lock_schedule(db, schedule_id)
                if row is not None and await _release(db, row, await _dbcore.database_utc_now()):
                    freed += 1
            await db.commit()
        return freed
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def _cancel_unstarted_run(db, run_id: int, stamp: str, actor: str, reason: str) -> int | None:
    """Only the job of this open run, and only if start has not won.
    A workflow run has no direct job and continues under its own controls."""
    unstarted = ",".join("?" * len(_UNSTARTED))
    cursor = await db.execute(
        f"""UPDATE jobs SET status = 'cancelled', cancelled_at = ?, cancelled_by = ?,
            finished_at = COALESCE(finished_at, ?)
            WHERE id = (SELECT job_id FROM job_schedule_runs WHERE id = ? AND closed_at IS NULL)
            AND status IN ({unstarted}) RETURNING id""",  # nosec B608 - placeholders only
        (stamp, actor, stamp, int(run_id), *_UNSTARTED),
    )
    job = row_to_dict(await cursor.fetchone())
    if job is None:
        return None
    await db.execute("UPDATE job_schedule_runs SET reason = ? WHERE id = ?", (reason, int(run_id)))
    return int(job["id"])


async def expire_job_schedule_runs(now: datetime, *, job_id: int | None = None) -> list[int]:
    """Cancel the scheduled jobs that did not start before their deadline
    (``deadline_utc``) and are still awaiting approval or queued; their run
    gets the reason ``start_deadline_passed``. ``job_id``: only that job.
    Returns the ids of the jobs cancelled. A job that started meanwhile is
    left to finish."""
    conditions = "r.closed_at IS NULL AND r.deadline_utc IS NOT NULL AND r.deadline_utc <= ?"
    params: list = [now.astimezone(UTC).isoformat()]
    if job_id is not None:
        conditions += " AND r.job_id = ?"
        params.append(int(job_id))
    unstarted = ",".join("?" * len(_UNSTARTED))
    # The database clock, like every instant a schedule is judged by.
    stamp = now.astimezone(UTC).isoformat()
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""SELECT r.id FROM job_schedule_runs r JOIN jobs j ON j.id = r.job_id
                WHERE {conditions} AND j.status IN ({unstarted}) ORDER BY r.id LIMIT 200""",  # nosec B608 - fixed clauses, values bound
            (*params, *_UNSTARTED),
        )
        cancelled: list[int] = []
        for run in rows_to_list(await cursor.fetchall()):
            ended = await _cancel_unstarted_run(db, run["id"], stamp, "schedule", "start_deadline_passed")
            if ended is not None:
                cancelled.append(ended)
            await db.commit()
        return cancelled
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def has_queued_scheduled_job() -> bool:
    """Whether a job that a schedule or a workflow run made is queued now
    (one query for both: the pass of each kicks the queue on it)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT 1 FROM jobs j WHERE j.status = 'queued' AND (j.workflow_run_id IS NOT NULL OR EXISTS "
            "(SELECT 1 FROM job_schedule_runs r WHERE r.job_id = j.id AND r.closed_at IS NULL)) LIMIT 1"
        )
        return await cursor.fetchone() is not None
    finally:
        await db.close()


async def get_job_schedule_run_for_job(job_id: int) -> dict | None:
    """The run that made job ``job_id`` with its schedule's ``creator_id``,
    name, active run, state, reason, current revision and reviewed saved
    job reference; ``None`` for a job no schedule made."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT r.*, js.creator_id, js.name AS schedule_name, js.active_run_id, "
            "js.saved_job_id, js.saved_job_version, "
            "js.state AS schedule_state, js.reason AS schedule_reason, js.revision AS schedule_revision "
            "FROM job_schedule_runs r JOIN job_schedules js ON js.id = r.schedule_id WHERE r.job_id = ?",
            (int(job_id),),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def list_job_schedule_runs(schedule_id: int, limit: int = 100) -> list[dict]:
    """The history of a schedule, latest start first: each run with
    ``live_status``, the status its job has now (``None``: no job, or
    retention removed it), ``run_state``, the state its workflow run has
    now (``None`` likewise) and the job's ``launched_by`` and targets for the
    caller's visibility check. Access to the schedule is the caller's to
    check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT r.*, j.status AS live_status, wr.state AS run_state FROM job_schedule_runs r {_RUN_JOINS} "  # nosec B608 - fixed text
            "WHERE r.schedule_id = ? ORDER BY r.due_utc DESC, r.id DESC LIMIT ?",
            (int(schedule_id), max(1, min(500, int(limit)))),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def latest_job_schedule_runs(schedule_ids: Iterable[int]) -> dict[int, dict]:
    """The latest run of each of ``schedule_ids`` that has one, by schedule
    id, with ``live_status`` as in ``list_job_schedule_runs``. One query for
    a whole list of schedules. Access to them is the caller's to check."""
    ids = sorted({int(i) for i in schedule_ids})
    if not ids:
        return {}
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT DISTINCT ON (r.schedule_id) r.*, j.status AS live_status, wr.state AS run_state "
            f"FROM job_schedule_runs r {_RUN_JOINS} "
            f"WHERE r.schedule_id IN ({','.join('?' * len(ids))}) "  # nosec B608 - placeholders only
            "ORDER BY r.schedule_id, r.due_utc DESC, r.id DESC",
            tuple(ids),
        )
        return {int(row["schedule_id"]): row for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def list_job_schedule_runs_to_notify(limit: int = 50, *, after_id: int = 0) -> list[dict]:
    """The runs after ``after_id`` that are over and whose notice is not
    settled, oldest first, at most ``limit``. Each includes the highest run
    id at query time (``sweep_end_id``) and its schedule's ``schedule_name``,
    ``saved_job_name``, ``time_zone``, ``notify_channel_ids`` (a list) and
    ``notify_on_success``, and its job's ``live_status`` (``None``: no job,
    or retention removed it), ``job_started_at`` and ``hosts_failed``. For
    a workflow's schedule (``target_kind``): ``workflow_name`` and its
    workflow run's ``run_state``, ``run_reason`` and ``run_state_rev`` (``None``: no run, or
    retention removed it)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT r.*, js.name AS schedule_name, js.saved_job_name, js.time_zone,
                      js.notify_channel_ids, js.notify_on_success, js.target_kind, js.workflow_name,
                      j.status AS live_status, j.started_at AS job_started_at, j.hosts_failed,
                      wr.state AS run_state, wr.reason AS run_reason, wr.state_rev AS run_state_rev,
                      (SELECT MAX(id) FROM job_schedule_runs) AS sweep_end_id
               FROM job_schedule_runs r
               JOIN job_schedules js ON js.id = r.schedule_id
               {_RUN_JOINS}
               WHERE r.notified_at IS NULL AND r.closed_at IS NOT NULL AND r.id > ?
               ORDER BY r.id LIMIT ?""",  # nosec B608 - fixed text
            (int(after_id), max(1, int(limit))),
        )
        runs = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for run in runs:
        run["notify_channel_ids"] = _channel_ids(run.get("notify_channel_ids"))
        run["notify_on_success"] = bool(run.get("notify_on_success"))
    return runs


async def settle_job_schedule_run_notice(
    run_id: int, entries: list[tuple[str, int, int]] | None = None, payload: str = "", run_state_rev: int | None = None
) -> list[dict] | None:
    """Settle the notice of run ``run_id`` in one transaction: mark the run
    (``notified_at``) and store ``payload`` in the notification outbox for
    each ``(channel_id, severity_rank, queue_size)`` of ``entries`` (none:
    the run owes no notice). Either both are stored or neither, so a server
    that stops in between leaves the run for the next pass. ``None``, and
    nothing stored, when the run was settled before or the workflow run
    left ``run_state_rev``; else the outbox rows a full channel dropped
    (``add_notification_outbox``)."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            workflow_run = None
            if run_state_rev is not None:
                # Serialize with the workflow notice, even on another server.
                # A rerun since the read needs a fresh decision next pass.
                cursor = await db.execute(
                    "SELECT id, state_rev, notified_channel_ids FROM workflow_runs "
                    "WHERE id = (SELECT workflow_run_id FROM job_schedule_runs WHERE id = ?) FOR UPDATE",
                    (int(run_id),),
                )
                workflow_run = await cursor.fetchone()
            dropped: list[dict] | None = None
            if run_state_rev is None or (workflow_run is not None and workflow_run["state_rev"] == run_state_rev):
                cursor = await db.execute(
                    "UPDATE job_schedule_runs SET notified_at = ? WHERE id = ? AND notified_at IS NULL",
                    (_now(), int(run_id)),
                )
                if cursor.rowcount:
                    if entries and workflow_run is not None:
                        await _workflows.claim_notice_channels(db, workflow_run, entries)
                    dropped = await insert_notification_outbox_rows(db, entries, payload) if entries else []
        await db.commit()
        return dropped
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_expired_job_schedule_runs(retention_days: int) -> int:
    """Delete the runs that are over and older than ``retention_days`` (the
    job retention). A run whose job has not ended is kept, and so is what
    each schedule used up (``last_consumed_utc`` is on the schedule)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """DELETE FROM job_schedule_runs
               WHERE closed_at IS NOT NULL
                 AND decided_at::timestamptz <= (NOW() - (?::int * INTERVAL '1 day'))
                 AND id NOT IN (SELECT active_run_id FROM job_schedules WHERE active_run_id IS NOT NULL)""",
            (max(1, int(retention_days)),),
        )
        await db.commit()
        return cursor.rowcount or 0
    finally:
        await db.close()
