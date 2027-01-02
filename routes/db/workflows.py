"""Workflows (``workflows``, ``workflow_access_groups``, ``workflow_runs``):
saved jobs run as steps, with links between them
(``netcontrol/routes/workflows.py``).

``version`` goes up by one with every saved change; an update names the
version it was made from and changes nothing when the row has moved on. Who
may see a row (owner, shared access groups, everyone) is filtered in SQL
with the saved job rule (``routes.db.saved_jobs.saved_job_access_condition``).

A run copies the steps, links and version of its workflow in the statement
that creates it, so a later edit or delete of the workflow changes no run
that exists. The same transaction stores one ``workflow_run_steps`` row per
step. After that a run changes only under its row lock: the engine's
decision (``apply_workflow_run_plan``, which skips a locked row and stores
nothing when ``state_rev`` has moved on), a cancel and a hold choice. Every
such change adds one to ``state_rev``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
import routes.db.jobs as _jobs
from routes.database import _is_unique_violation, row_to_dict, rows_to_list
from routes.db.notification_outbox import insert_notification_outbox_rows
from routes.db.saved_jobs import saved_job_access_condition

__all__ = [
    "MAX_OPEN_RUNS",
    "MAX_OPEN_RUNS_PER_WORKFLOW",
    "WORKFLOW_RUN_OPEN_STATES",
    "WORKFLOW_RUN_STARTED_VIA",
    "WORKFLOW_STEP_HELD_STATES",
    "WorkflowRunLimit",
    "apply_workflow_run_plan",
    "cancel_workflow_run",
    "count_ownerless_workflows_named",
    "create_workflow",
    "create_workflow_run",
    "decide_workflow_approval",
    "delete_expired_workflow_runs",
    "delete_workflow",
    "get_workflow",
    "get_workflow_run",
    "get_workflow_run_for_job",
    "get_workflow_run_steps",
    "get_workflow_step_jobs",
    "insert_workflow_run",
    "list_open_workflow_run_ids",
    "list_waiting_workflow_approvals",
    "list_workflow_runs",
    "list_workflow_runs_to_notify",
    "list_workflows",
    "rerun_workflow_run_from_step",
    "resolve_workflow_step",
    "settle_workflow_approval_notice",
    "settle_workflow_run_notice",
    "update_workflow",
]

# A run in one of these has not ended.
WORKFLOW_RUN_OPEN_STATES = ("running", "held", "cancelling")
# A step in one of these waits for a person's choice; its run is held.
WORKFLOW_STEP_HELD_STATES = ("blocked", "interrupted")
# Runs that have not ended: of one workflow that allows several, and in all.
MAX_OPEN_RUNS_PER_WORKFLOW = 5
MAX_OPEN_RUNS = 50
_RUN_LIMIT_LOCK_KEY = 0x574652554E  # WFRUN
_OPEN_SQL = "('running', 'held', 'cancelling')"
# How a run was started, beside ``""`` (a person, by hand).
WORKFLOW_RUN_STARTED_VIA = ("schedule", "chat")
# A run that ended longer ago than this owes no notice any more: a server
# that was down for days does not send old news.
_NOTICE_MAX_AGE = timedelta(hours=24)


class WorkflowRunLimit(ValueError):
    """A start refused because runs that have not ended are in the way.
    ``code``: ``exclusive`` (the workflow allows one run at a time),
    ``workflow_limit`` or ``total_limit``."""

    def __init__(self, code: str):
        super().__init__("a run has not ended")
        self.code = code


class _Stale(Exception):
    """A step was not in the state the decision was made from."""


# The columns a save writes, in the order of ``_values``.
_FIELDS = (
    "name",
    "description",
    "visibility",
    "graph_json",
    "inputs_schema_json",
    "exclusive",
    "max_run_minutes",
    "notify_channel_ids",
)
# Stored column, key on a decoded row, value when the text cannot be read.
_JSON = (
    ("graph_json", "graph", dict),
    ("inputs_schema_json", "inputs_schema", list),
    ("notify_channel_ids", "notify_channel_ids", list),
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _values(fields: dict) -> tuple:
    """``fields`` (keyed as a decoded row) as column values in ``_FIELDS`` order."""
    from netcontrol.workflow_graph import encode_graph

    return (
        fields["name"],
        fields.get("description") or "",
        fields.get("visibility") or "private",
        encode_graph(fields.get("graph") or {}),
        json.dumps(fields.get("inputs_schema") or []),
        1 if fields.get("exclusive", True) else 0,
        int(fields.get("max_run_minutes") or 1440),
        json.dumps(fields.get("notify_channel_ids") or []),
    )


def _decode(row: dict | None) -> dict | None:
    if row is None:
        return None
    for column, key, kind in _JSON:
        try:
            value = json.loads(row.get(column) or "null")
        except TypeError, ValueError:
            value = None
        row.pop(column, None)
        row[key] = value if isinstance(value, kind) else kind()
    row["exclusive"] = bool(row.get("exclusive"))
    return row


def _access(user_id: int | None, access_group_ids: Iterable[int]) -> tuple[str, tuple]:
    return saved_job_access_condition(
        user_id, access_group_ids, "w", link_table="workflow_access_groups", link_column="workflow_id"
    )


async def _attach_access_groups(db, rows: list[dict]) -> None:
    """``access_group_ids`` on each row, from one query."""
    for row in rows:
        row["access_group_ids"] = []
    if not rows:
        return
    by_id = {row["id"]: row for row in rows}
    marks = ",".join("?" * len(by_id))
    cursor = await db.execute(
        f"SELECT workflow_id, group_id FROM workflow_access_groups WHERE workflow_id IN ({marks}) "  # nosec B608 - fixed marks, values bound
        "ORDER BY group_id",
        tuple(by_id),
    )
    for link in rows_to_list(await cursor.fetchall()):
        by_id[link["workflow_id"]]["access_group_ids"].append(link["group_id"])


async def get_workflow(workflow_id: int) -> dict | None:
    """One workflow with ``graph``, ``inputs_schema`` and
    ``access_group_ids``; ``None`` when unknown. Access is the caller's to
    check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT w.* FROM workflows w WHERE w.id = ?", (int(workflow_id),))
        row = _decode(row_to_dict(await cursor.fetchone()))
        if row is not None:
            await _attach_access_groups(db, [row])
        return row
    finally:
        await db.close()


async def list_workflows(*, user_id: int | None = None, access_group_ids: Iterable[int] = ()) -> list[dict]:
    """The workflows a caller may see, by name: their own, those shared with
    everyone or with one of ``access_group_ids`` (``user_id`` ``None``:
    all, for an admin or the server API token)."""
    access_sql, params = _access(user_id, access_group_ids)
    where = f" WHERE {access_sql}" if access_sql else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT w.* FROM workflows w{where} ORDER BY LOWER(w.name), w.id",  # nosec B608 - fixed clauses, values bound
            params,
        )
        rows = [row for row in (_decode(r) for r in rows_to_list(await cursor.fetchall())) if row is not None]
        await _attach_access_groups(db, rows)
        return rows
    finally:
        await db.close()


async def count_ownerless_workflows_named(name: str, *, exclude_id: int | None = None) -> int:
    """How many workflows without an owner have ``name`` (ignoring case). The
    unique index covers owned workflows only."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT COUNT(*) AS n FROM workflows WHERE owner_id IS NULL AND LOWER(name) = LOWER(?) AND id <> ?",
            (name, int(exclude_id or 0)),
        )
        row = row_to_dict(await cursor.fetchone())
        return int((row or {}).get("n") or 0)
    finally:
        await db.close()


async def _replace_access_groups(db, workflow_id: int, access_group_ids: Iterable[int]) -> None:
    await db.execute("DELETE FROM workflow_access_groups WHERE workflow_id = ?", (workflow_id,))
    for group_id in sorted({int(g) for g in access_group_ids}):
        await db.execute(
            "INSERT INTO workflow_access_groups (workflow_id, group_id) VALUES (?, ?)", (workflow_id, group_id)
        )


async def create_workflow(
    fields: dict,
    *,
    owner_id: int | None,
    owner_name: str,
    updated_by: str,
    access_group_ids: Iterable[int] = (),
) -> int:
    """Store a workflow and the access groups it is shared with, in one
    transaction. ``fields``: ``name``, ``description``, ``visibility``,
    ``graph``, ``inputs_schema``, ``exclusive``, ``max_run_minutes``,
    ``notify_channel_ids``. Raises ``ValueError`` when the owner already has
    a workflow of that name (ignoring case)."""
    now = _now()
    columns = (*_FIELDS, "owner_id", "owner_name", "updated_by", "created_at", "updated_at")
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO workflows ({', '.join(columns)}) "  # nosec B608 - fixed column names
            f"VALUES ({','.join('?' * len(columns))}) RETURNING id",
            (*_values(fields), owner_id, owner_name, updated_by, now, now),
        )
        workflow_id = int(cursor.lastrowid)
        await _replace_access_groups(db, workflow_id, access_group_ids)
        await db.commit()
        return workflow_id
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("name taken") from exc
        raise
    finally:
        await db.close()


async def update_workflow(
    workflow_id: int,
    fields: dict,
    *,
    expected_version: int,
    updated_by: str,
    access_group_ids: Iterable[int] | None,
    owner: tuple[int | None, str] | None = None,
) -> bool:
    """Save a change made from version ``expected_version``: the fields, the
    access groups (``None`` keeps them) and, with ``owner`` (id, name), a new owner. The version
    goes up by one. False, and nothing changed, when the workflow is gone or
    has another version. The id and every run (with its own copy of the
    steps) are kept. Raises ``ValueError`` when the owner already has
    another workflow of that name."""
    assignments = [f"{column} = ?" for column in _FIELDS]
    params: list = list(_values(fields))
    if owner is not None:
        assignments += ["owner_id = ?", "owner_name = ?"]
        params += [owner[0], owner[1]]
    assignments += ["updated_by = ?", "updated_at = ?", "version = version + 1"]
    params += [updated_by, _now(), int(workflow_id), int(expected_version)]
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE workflows SET {', '.join(assignments)} WHERE id = ? AND version = ?",  # nosec B608 - fixed column names
            tuple(params),
        )
        if not cursor.rowcount:
            await db.rollback()
            return False
        if access_group_ids is not None:
            await _replace_access_groups(db, int(workflow_id), access_group_ids)
        await db.commit()
        return True
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("name taken") from exc
        raise
    finally:
        await db.close()


async def delete_workflow(workflow_id: int, *, expected_version: int) -> bool:
    """Delete only the version the caller was authorized to delete. Its runs stay, also those that
    have not ended: each keeps the workflow's name and its own copy of the
    steps, and loses the link."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM workflows WHERE id = ? AND version = ?", (int(workflow_id), int(expected_version))
        )
        await db.commit()
        return bool(cursor.rowcount)
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def _check_run_limits(db, workflow_id: int | None, *, exclusive: bool = False) -> None:
    # The workflow row alone cannot protect the last slot across different
    # workflows. Starts and reruns hold this lock until commit; count in a
    # separate statement so a waiter sees the preceding commit.
    await db.execute("SELECT pg_advisory_xact_lock(?)", (_RUN_LIMIT_LOCK_KEY,))
    cursor = await db.execute(
        f"SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN workflow_id = ? THEN 1 ELSE 0 END), 0) AS mine, "  # nosec B608 - constant
        f"COALESCE(SUM(CASE WHEN workflow_id = ? AND exclusive = 1 THEN 1 ELSE 0 END), 0) AS held "
        f"FROM workflow_runs WHERE state IN {_OPEN_SQL}",
        (workflow_id, workflow_id),
    )
    counts = row_to_dict(await cursor.fetchone()) or {}
    # Refuse before the unique index does: a failed insert would abort
    # the schedule's transaction before it could record the skipped start.
    if exclusive and int(counts.get("held") or 0):
        raise WorkflowRunLimit("exclusive")
    if int(counts.get("mine") or 0) >= MAX_OPEN_RUNS_PER_WORKFLOW:
        raise WorkflowRunLimit("workflow_limit")
    if int(counts.get("total") or 0) >= MAX_OPEN_RUNS:
        raise WorkflowRunLimit("total_limit")


async def insert_workflow_run(
    db,
    workflow_id: int,
    *,
    started_by_id: int | None,
    started_by: str,
    inputs: dict | None = None,
    expected_version: int | None = None,
    steps: list[dict] | None = None,
    started_via: str = "",
) -> int | None:
    """``create_workflow_run`` on the caller's connection and inside its
    transaction (a schedule stores the run with its own decision,
    ``routes.db.job_schedules``). Commits and rolls back nothing. A limit
    is found, and ``WorkflowRunLimit`` raised, before anything is written,
    so the caller's transaction can go on."""
    now = await _dbcore.database_utc_now()
    # Locked, so two starts of one workflow count its runs one after the other.
    cursor = await db.execute(
        "SELECT version, max_run_minutes, graph_json, exclusive FROM workflows WHERE id = ? FOR UPDATE",
        (int(workflow_id),),
    )
    found = row_to_dict(await cursor.fetchone())
    if not found or (expected_version is not None and int(found["version"]) != int(expected_version)):
        return None
    await _check_run_limits(db, int(workflow_id), exclusive=bool(found.get("exclusive")))
    if steps is None:
        try:
            graph = json.loads(found.get("graph_json") or "{}")
        except TypeError, ValueError:
            graph = {}
        steps = [
            {"step_key": step["key"], "kind": step.get("kind") or "job"}
            for step in (graph.get("steps") if isinstance(graph, dict) else None) or []
        ]
    run_hosts = sorted({int(h) for step in steps for h in step.get("host_ids") or []})
    deadline = now + timedelta(minutes=int(found["max_run_minutes"] or 1440))
    # The version read above is part of the condition: an edit that lands
    # between the two statements leaves no row to copy.
    cursor = await db.execute(
        """INSERT INTO workflow_runs
               (workflow_id, workflow_name, workflow_version, max_run_minutes, exclusive, graph_json, inputs_json,
                host_ids, started_by_id, started_by, started_via, state, started_at, deadline_utc, advanced_at)
           SELECT w.id, w.name, w.version, w.max_run_minutes, w.exclusive, w.graph_json, ?, ?, ?, ?, ?, 'running', ?, ?, ?
           FROM workflows w WHERE w.id = ? AND w.version = ?
           RETURNING id""",
        (
            json.dumps(inputs or {}),
            json.dumps(run_hosts) if run_hosts else None,
            started_by_id,
            started_by,
            started_via if started_via in WORKFLOW_RUN_STARTED_VIA else "",
            now.isoformat(),
            deadline.isoformat(),
            now.isoformat(),
            int(workflow_id),
            int(found["version"]),
        ),
    )
    if cursor.lastrowid is None:
        return None
    run_id = int(cursor.lastrowid)
    for step in steps:
        hosts = [int(h) for h in step.get("host_ids") or []]
        await db.execute(
            """INSERT INTO workflow_run_steps (run_id, step_key, kind, spec_json, host_ids, credential_id)
               VALUES (?,?,?,?,?,?)""",
            (
                run_id,
                str(step["step_key"]),
                str(step.get("kind") or "job"),
                json.dumps(step.get("spec") or {}),
                json.dumps(hosts) if hosts else None,
                step.get("credential_id"),
            ),
        )
    await db.execute("UPDATE workflows SET last_started_at = ? WHERE id = ?", (now.isoformat(), int(workflow_id)))
    return run_id


async def create_workflow_run(
    workflow_id: int,
    *,
    started_by_id: int | None,
    started_by: str,
    inputs: dict | None = None,
    expected_version: int | None = None,
    steps: list[dict] | None = None,
    started_via: str = "",
    destination_nonce: str | None = None,
) -> int | None:
    """Store a run of the workflow as it is now: one statement copies its
    name, version, steps and links, so the run never reads them from the
    workflow again. Its deadline is now (the database clock) plus the
    workflow's time limit. The same transaction stores one row per step,
    all ``waiting``: ``steps`` gives each its ``step_key``, ``kind``,
    ``spec`` (the run's own copy of what it launches), ``host_ids`` and
    ``credential_id``; without ``steps`` the rows hold the keys and kinds
    only. Nothing is launched here. ``started_via``: ``""`` (a person, by
    hand), ``schedule`` or ``chat``.

    ``None`` when the workflow is gone or (with ``expected_version``) has
    another version. Raises ``WorkflowRunLimit`` (a ``ValueError``) when
    the workflow allows one run at a time and one has not ended, when it
    has ``MAX_OPEN_RUNS_PER_WORKFLOW`` unfinished runs, or when
    ``MAX_OPEN_RUNS`` runs of all workflows have not ended."""
    db = await _dbcore.get_db()
    try:
        # SELECTs do not open an implicit transaction. Start one before
        # taking either lock and keep it through the confirmation and commit.
        async with db.atomic():
            run_id = await insert_workflow_run(
                db,
                workflow_id,
                started_by_id=started_by_id,
                started_by=started_by,
                inputs=inputs,
                expected_version=expected_version,
                steps=steps,
                started_via=started_via,
            )
        if run_id is None:
            await db.rollback()
            return None
        if destination_nonce:
            # The unique index makes two concurrent confirmations one start.
            try:
                await db.execute("UPDATE workflow_runs SET destination_nonce=? WHERE id=?", (destination_nonce, run_id))
            except Exception as exc:
                if _is_unique_violation(exc):
                    raise WorkflowRunLimit("review_used") from exc
                raise
        await db.commit()
        return run_id
    except WorkflowRunLimit:
        await db.rollback()
        raise
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise WorkflowRunLimit("exclusive") from exc
        raise
    finally:
        await db.close()


async def get_workflow_run(run_id: int) -> dict | None:
    """One run with ``graph`` (its own copy) and ``inputs``; ``None`` when
    unknown. Access is the caller's to check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM workflow_runs WHERE id = ?", (int(run_id),))
        return _decode_run(row_to_dict(await cursor.fetchone()))
    finally:
        await db.close()


def _json(text: object, kind: type):
    try:
        value = json.loads(text) if isinstance(text, str) and text else None
    except ValueError:
        value = None
    return value if isinstance(value, kind) else kind()


def _decode_run(row: dict | None) -> dict | None:
    if row is None:
        return None
    row.pop("notified_channel_ids", None)
    row["graph"] = _json(row.pop("graph_json", None), dict)
    row["inputs"] = _json(row.pop("inputs_json", None), dict)
    row["host_ids"] = _json(row.get("host_ids"), list)
    row["exclusive"] = bool(row.get("exclusive"))
    return row


def _decode_step(row: dict) -> dict:
    row["spec"] = _json(row.pop("spec_json", None), dict)
    row["outputs"] = _json(row.pop("outputs_json", None), dict)
    row["host_ids"] = _json(row.get("host_ids"), list)
    return row


async def list_workflow_runs(
    *,
    workflow_id: int | None = None,
    limit: int = 200,
    user_id: int | None = None,
    access_group_ids: Iterable[int] = (),
    group_ids: Iterable[int] | None = None,
) -> list[dict]:
    """Newest visible runs first. Apply the run detail rule (``_may_see``)
    before the limit: starter or workflow access, and every host readable.
    ``user_id`` None skips sharing checks; ``group_ids`` None skips host checks."""
    conditions = []
    params: list[int] = []
    if workflow_id is not None:
        conditions.append("r.workflow_id = ?")
        params.append(int(workflow_id))
    if user_id is not None:
        access_sql, access_params = _access(user_id, access_group_ids)
        conditions.append(
            "(r.started_by_id = ? OR EXISTS (SELECT 1 FROM workflows w "  # nosec B608 - fixed access clauses
            f"WHERE w.id = r.workflow_id AND {access_sql}))"
        )
        params.extend((user_id, *access_params))
    host_sql, host_params = _jobs.host_ids_json_condition("r.host_ids", group_ids)
    if host_sql:
        # Even a caller with no readable groups can see a run with no hosts.
        conditions.append(f"(COALESCE(r.host_ids, '') IN ('', '[]', 'null') OR {host_sql})")
        params.extend(host_params)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT r.* FROM workflow_runs r{where} ORDER BY r.id DESC LIMIT ?",  # nosec B608 - fixed clauses, values bound
            (*params, max(1, int(limit))),
        )
        return [run for run in (_decode_run(r) for r in rows_to_list(await cursor.fetchall())) if run]
    finally:
        await db.close()


async def get_workflow_run_steps(run_id: int) -> list[dict]:
    """The step rows of a run, with ``spec``, ``outputs`` and ``host_ids`` decoded."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM workflow_run_steps WHERE run_id = ? ORDER BY step_key", (int(run_id),))
        return [_decode_step(row) for row in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_workflow_step_jobs(run_id: int) -> dict[int, dict]:
    """The job of every step of the run that has one and whose row still
    exists, by job id: its status, ``end_reason``, host counts, what it
    hands on (``outputs_json``) and who cancelled or denied it."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT j.id, j.status, j.end_reason, j.hosts_ok, j.hosts_failed, j.hosts_skipped,
                      j.cancelled_by, j.approved_by, j.finished_at, j.outputs_json
               FROM workflow_run_steps s JOIN jobs j ON j.id = s.job_id WHERE s.run_id = ?""",
            (int(run_id),),
        )
        return {int(row["id"]): row for row in rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def list_open_workflow_run_ids(limit: int = 50) -> list[int]:
    """The runs that have not ended, longest untouched first, at most ``limit``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT id FROM workflow_runs WHERE state IN {_OPEN_SQL} "  # nosec B608 - constant
            "ORDER BY advanced_at NULLS FIRST, id LIMIT ?",
            (max(1, int(limit)),),
        )
        return [int(row["id"]) for row in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_workflow_run_for_job(job_id: int) -> dict | None:
    """The run job ``job_id`` was made for: its ``run_id``, ``state``,
    ``started_by_id`` and ``step_job_id``, the job its step points at now
    (another one after a **Try again**). ``None`` for a job no run made."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT r.id AS run_id, r.state, r.started_by_id, s.job_id AS step_job_id
               FROM jobs j JOIN workflow_runs r ON r.id = j.workflow_run_id
               LEFT JOIN workflow_run_steps s ON s.run_id = r.id AND s.step_key = j.workflow_step
               WHERE j.id = ?""",
            (int(job_id),),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


# The columns of a step the engine's decision may set.
_STEP_COLUMNS = frozenset(
    {
        "state",
        "reason",
        "job_status",
        "hosts_ok",
        "hosts_failed",
        "hosts_skipped",
        "outputs_json",
        "deadline_utc",
        "started_at",
        "finished_at",
    }
)


async def _apply(db, run_id: int, state_rev: int, plan: dict) -> dict:
    cursor = await db.execute(
        "SELECT state, reason, state_rev FROM workflow_runs WHERE id = ? FOR UPDATE SKIP LOCKED", (run_id,)
    )
    run = row_to_dict(await cursor.fetchone())
    if run is None:
        return {"result": "locked"}
    if int(run["state_rev"]) != int(state_rev) or run["state"] not in WORKFLOW_RUN_OPEN_STATES:
        return {"result": "stale"}
    now = (await _dbcore.database_utc_now()).isoformat()
    jobs: dict[str, int] = {}
    for key, change in (plan.get("steps") or {}).items():
        values = {column: value for column, value in (change.get("set") or {}).items() if column in _STEP_COLUMNS}
        if change.get("job") is not None:
            # In this transaction: the step and its job are stored together or not at all.
            jobs[key] = await _jobs.insert_job_row(db, **change["job"], workflow_run_id=run_id, workflow_step=key)
            values["job_id"] = jobs[key]
        assignments = ", ".join(f"{column} = ?" for column in values)
        cursor = await db.execute(
            f"UPDATE workflow_run_steps SET {assignments} WHERE run_id = ? AND step_key = ? AND state = ?",  # nosec B608 - fixed column names
            (*values.values(), run_id, key, change["expect"]),
        )
        if cursor.rowcount != 1:
            raise _Stale
    target = plan.get("run") or {}
    state = str(target.get("state") or run["state"])
    reason = str(target.get("reason") if target.get("reason") is not None else run["reason"])
    changed = bool(plan.get("steps")) or state != run["state"] or reason != run["reason"]
    await db.execute(
        """UPDATE workflow_runs SET state = ?, reason = ?, advanced_at = ?, state_rev = state_rev + ?,
               cancelled_by = CASE WHEN ? <> '' THEN ? ELSE cancelled_by END,
               finished_at = CASE WHEN ? = 1 THEN ? ELSE finished_at END
           WHERE id = ?""",
        (
            state,
            reason,
            now,
            1 if changed else 0,
            str(target.get("cancelled_by") or ""),
            str(target.get("cancelled_by") or ""),
            0 if state in WORKFLOW_RUN_OPEN_STATES else 1,
            now,
            run_id,
        ),
    )
    return {"result": "applied", "changed": changed, "state": state, "reason": reason, "jobs": jobs}


async def apply_workflow_run_plan(run_id: int, state_rev: int, plan: dict) -> dict:
    """Store the engine's decision for one run, in one transaction on its
    locked row. Either all of it is stored or none.

    ``plan`` was prepared outside the transaction from the run as read at
    ``state_rev``: ``steps`` maps a step key to ``{"expect": the state it
    was read in, "set": {column: value}, "job": the keywords of
    insert_job_row or None}``; ``run`` holds the run's ``state``, ``reason``
    and, when a person ended it, ``cancelled_by``.

    The answer's ``result``: ``locked`` (another server, or a person's
    action, holds the row; nothing is stored), ``stale`` (the run moved on
    since it was read; nothing is stored and a later pass looks again) or
    ``applied``, with ``changed``, the run's ``state`` and ``reason`` and
    ``jobs``, the id of each job made by step key. ``state_rev`` goes up by
    one when anything but ``advanced_at`` changed."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            result = await _apply(db, int(run_id), int(state_rev), plan)
        await db.commit()
        return result
    except _Stale:
        await db.rollback()
        return {"result": "stale"}
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def _lock_run(db, run_id: int, state_rev: int | None, states: tuple[str, ...]) -> dict | None:
    """The run's row, locked (waiting for another holder), when it is in
    one of ``states`` and at ``state_rev`` (``None``: any); else ``None``."""
    cursor = await db.execute("SELECT state, state_rev FROM workflow_runs WHERE id = ? FOR UPDATE", (run_id,))
    run = row_to_dict(await cursor.fetchone())
    if run is None or run["state"] not in states:
        return None
    if state_rev is not None and int(run["state_rev"]) != int(state_rev):
        return None
    return run


async def cancel_workflow_run(run_id: int, *, cancelled_by: str, state_rev: int | None = None) -> bool:
    """Cancel a run that is ``running`` or ``held``, under its row lock: it
    becomes ``cancelling``, every step that waits (for its turn or for an
    approval) becomes ``cancelled`` and ``state_rev`` goes up. Its jobs are
    the engine's to cancel after this commit; the run ends when they have.
    False, and nothing changed, when the run has ended, is being cancelled
    already or is no longer at ``state_rev``."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            if await _lock_run(db, int(run_id), state_rev, ("running", "held")) is None:
                return False
            now = (await _dbcore.database_utc_now()).isoformat()
            await db.execute(
                "UPDATE workflow_run_steps SET state = 'cancelled', finished_at = ? "
                "WHERE run_id = ? AND state IN ('waiting', 'awaiting_approval')",
                (now, int(run_id)),
            )
            await db.execute(
                "UPDATE workflow_runs SET state = 'cancelling', reason = 'cancelled', cancelled_by = ?, "
                "advanced_at = ?, state_rev = state_rev + 1 WHERE id = ?",
                (cancelled_by, now, int(run_id)),
            )
        await db.commit()
        return True
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


# The choice on a held step: the step states it is offered for, and what
# the step becomes.
_RESOLVE = {
    "retry": (("blocked",), "waiting"),
    "failed": (("blocked", "interrupted"), "failed"),
    "succeeded": (("interrupted",), "success"),
}


async def resolve_workflow_step(
    run_id: int, step_key: str, choice: str, *, decided_by_id: int | None, decided_by: str, state_rev: int | None = None
) -> bool:
    """A person's choice on a held step of a held run, under the run's row
    lock. ``retry`` (a ``blocked`` step): back to ``waiting`` with
    ``attempt`` raised and no job, so the next pass checks and launches it
    again; its earlier job stays in the job list. ``failed`` (``blocked``
    or ``interrupted``): the step ends ``failed``. ``succeeded``
    (``interrupted``): it ends ``success``. The run is ``running`` again
    when no other step is held. False, and nothing changed, when the run or
    the step is not in that state any more or the run left ``state_rev``."""
    states, target = _RESOLVE[choice]
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            if await _lock_run(db, int(run_id), state_rev, ("held",)) is None:
                return False
            now = (await _dbcore.database_utc_now()).isoformat()
            marks = ",".join("?" * len(states))
            if choice == "retry":
                sql = (
                    "UPDATE workflow_run_steps SET state = 'waiting', reason = '', attempt = attempt + 1, "
                    "job_id = NULL, job_status = '', started_at = NULL, decided_by_id = ?, decided_by = ?, "
                    "decided_at = ?"
                )
                params: tuple = (decided_by_id, decided_by, now)
            else:
                sql = (
                    "UPDATE workflow_run_steps SET state = ?, reason = 'resolved', decided_by_id = ?, "
                    "decided_by = ?, decided_at = ?, finished_at = ?"
                )
                params = (target, decided_by_id, decided_by, now, now)
            cursor = await db.execute(
                f"{sql} WHERE run_id = ? AND step_key = ? AND state IN ({marks})",  # nosec B608 - placeholders only
                (*params, int(run_id), step_key, *states),
            )
            if cursor.rowcount != 1:
                raise _Stale
            cursor = await db.execute(
                "SELECT 1 FROM workflow_run_steps WHERE run_id = ? AND state IN ('blocked', 'interrupted') LIMIT 1",
                (int(run_id),),
            )
            held = await cursor.fetchone() is not None
            await db.execute(
                "UPDATE workflow_runs SET state = ?, advanced_at = ?, state_rev = state_rev + 1 WHERE id = ?",
                ("held" if held else "running", now, int(run_id)),
            )
        await db.commit()
        return True
    except _Stale:
        await db.rollback()
        return False
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def decide_workflow_approval(
    run_id: int,
    step_key: str,
    *,
    approve: bool,
    decided_by_id: int | None,
    decided_by: str,
    comment: str = "",
    state_rev: int | None = None,
) -> bool:
    """A person's answer on an approval step that waits, under the run's
    row lock: the step ends ``success`` (reason ``approved``) or ``failed``
    (reason ``denied``) and keeps who decided, when and their comment, and
    ``state_rev`` goes up. The engine's next pass fires its links. False,
    and nothing changed, when the run has ended or is being cancelled, left
    ``state_rev``, the step no longer waits, or its deadline has passed by
    the database clock: a late answer never revives a step that timed out,
    also when no pass has closed it yet."""
    answer = "approved" if approve else "denied"
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            if await _lock_run(db, int(run_id), state_rev, ("running", "held")) is None:
                return False
            cursor = await db.execute(
                "SELECT deadline_utc FROM workflow_run_steps "
                "WHERE run_id = ? AND step_key = ? AND kind = 'approval' AND state = 'awaiting_approval'",
                (int(run_id), step_key),
            )
            step = row_to_dict(await cursor.fetchone())
            if step is None:
                return False
            now = await _dbcore.database_utc_now()
            try:
                deadline = datetime.fromisoformat(str(step["deadline_utc"])) if step.get("deadline_utc") else None
            except ValueError:
                deadline = None
            if deadline is not None and deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            if deadline is not None and now >= deadline:
                return False
            cursor = await db.execute(
                "UPDATE workflow_run_steps SET state = ?, reason = ?, outputs_json = ?, decided_by_id = ?, "
                "decided_by = ?, decided_at = ?, comment = ?, finished_at = ? "
                "WHERE run_id = ? AND step_key = ? AND state = 'awaiting_approval'",
                (
                    "success" if approve else "failed",
                    answer,
                    json.dumps({"status": answer}),
                    decided_by_id,
                    decided_by,
                    now.isoformat(),
                    comment,
                    now.isoformat(),
                    int(run_id),
                    step_key,
                ),
            )
            if cursor.rowcount != 1:
                raise _Stale
            await db.execute(
                "UPDATE workflow_runs SET advanced_at = ?, state_rev = state_rev + 1 WHERE id = ?",
                (now.isoformat(), int(run_id)),
            )
        await db.commit()
        return True
    except _Stale:
        await db.rollback()
        return False
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_waiting_workflow_approvals(limit: int = 200, *, to_notify: bool = False) -> list[dict]:
    """The approval steps that wait for an answer in runs that go on,
    nearest deadline first, at most ``limit``: ``run_id``, ``step_key``,
    ``deadline_utc``, ``started_at`` and, of the run, ``workflow_id``,
    ``workflow_name``, ``graph``, ``host_ids``, ``started_by_id``,
    ``started_by`` and ``state_rev``; ``notify_channel_ids`` of the
    workflow as it is now (none when it was deleted). ``to_notify``: only
    the steps whose notice is not settled yet. Who may decide a step is the
    caller's to check."""
    condition = "AND s.notified_at IS NULL" if to_notify else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT s.run_id, s.step_key, s.deadline_utc, s.started_at,
                       r.workflow_id, r.workflow_name, r.graph_json, r.host_ids, r.started_by_id,
                       r.started_by, r.state_rev, w.notify_channel_ids
                FROM workflow_run_steps s
                JOIN workflow_runs r ON r.id = s.run_id
                LEFT JOIN workflows w ON w.id = r.workflow_id
                WHERE s.kind = 'approval' AND s.state = 'awaiting_approval'
                  AND r.state IN ('running', 'held') {condition}
                ORDER BY s.deadline_utc NULLS LAST, s.run_id, s.step_key LIMIT ?""",  # nosec B608 - fixed condition
            (max(1, int(limit)),),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    for row in rows:
        row["graph"] = _json(row.pop("graph_json", None), dict)
        row["host_ids"] = _json(row.get("host_ids"), list)
        row["notify_channel_ids"] = _json(row.get("notify_channel_ids"), list)
    return rows


async def settle_workflow_approval_notice(
    run_id: int, step_key: str, entries: Iterable[tuple[str, int, int]] = (), payload: str = ""
) -> list[dict] | None:
    """Settle the notice that an approval step waits, in one transaction:
    mark the step (``notified_at``) and store ``payload`` in the
    notification outbox for each ``(channel_id, severity_rank,
    queue_size)`` of ``entries`` (none: the step owes no notice). Either
    both are stored or neither, so a server that stops in between leaves
    the step for the next pass. ``None``, and nothing stored, when the step
    was settled before (another server had it, or an earlier pass) or no
    longer waits; else the outbox rows a full channel dropped."""
    entries = list(entries)
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            # The second of two servers waits here for the first one's
            # commit, then matches no row.
            cursor = await db.execute(
                "UPDATE workflow_run_steps SET notified_at = ? "
                "WHERE run_id = ? AND step_key = ? AND state = 'awaiting_approval' AND notified_at IS NULL",
                (datetime.now(UTC).isoformat(), int(run_id), step_key),
            )
            dropped: list[dict] | None = None
            if cursor.rowcount:
                dropped = await insert_notification_outbox_rows(db, entries, payload) if entries else []
        await db.commit()
        return dropped
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_workflow_runs_to_notify(limit: int = 50) -> list[dict]:
    """The runs that ended and whose notice is not settled, oldest first,
    at most ``limit``: each as ``get_workflow_run`` answers it, with
    ``notify_channel_ids`` of its workflow as it is now (none when it was
    deleted), ``failed_steps`` (how many of its steps ended ``failed``) and
    ``stale`` (it ended too long ago to be news: settle it without a
    notice)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT r.*, w.notify_channel_ids,
                       (SELECT COUNT(*) FROM workflow_run_steps s
                         WHERE s.run_id = r.id AND s.state = 'failed') AS failed_steps
                FROM workflow_runs r LEFT JOIN workflows w ON w.id = r.workflow_id
                WHERE r.notified_at IS NULL AND r.state NOT IN {_OPEN_SQL}
                ORDER BY r.id LIMIT ?""",  # nosec B608 - constant
            (max(1, int(limit)),),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    now = await _dbcore.database_utc_now()
    runs: list[dict] = []
    for row in rows:
        channels = _json(row.pop("notify_channel_ids", None), list)
        run = _decode_run(row)
        if run is None:
            continue
        run["notify_channel_ids"] = [str(c) for c in channels]
        try:
            ended = datetime.fromisoformat(str(run.get("finished_at") or ""))
        except ValueError:
            ended = None
        if ended is not None and ended.tzinfo is None:
            ended = ended.replace(tzinfo=UTC)
        run["stale"] = ended is None or now - ended > _NOTICE_MAX_AGE
        runs.append(run)
    return runs


async def claim_notice_channels(db, run, entries: list[tuple[str, int, int]]) -> None:
    """Both notice passes hold the workflow run lock until their outbox commit.

    Keep only channels not queued by the other pass, in place so queue_chosen
    counts and wakes just those senders. The outbox itself can already have
    been drained, and either channel selection may have changed meanwhile.
    """
    queued = set(_json(run["notified_channel_ids"], list))
    entries[:] = [entry for entry in entries if entry[0] not in queued]
    if entries:
        queued.update(cid for cid, _, _ in entries)
        await db.execute(
            "UPDATE workflow_runs SET notified_channel_ids = ? WHERE id = ?", (json.dumps(sorted(queued)), run["id"])
        )


async def settle_workflow_run_notice(
    run_id: int, entries: list[tuple[str, int, int]] | None = None, payload: str = "", *, state_rev: int | None = None
) -> list[dict] | None:
    """Settle the notice of how run ``run_id`` ended, in one transaction:
    mark the run (``notified_at``) and store ``payload`` in the
    notification outbox for each ``(channel_id, severity_rank,
    queue_size)`` of ``entries`` (none: the run owes no notice). Either
    both are stored or neither. ``None``, and nothing stored, when the run
    was settled before (another server had it, or an earlier pass) or has
    not ended (it was run again from a step meanwhile); else the outbox
    rows a full channel dropped."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            cursor = await db.execute(
                f"UPDATE workflow_runs SET notified_at = ? "  # nosec B608 - constant
                f"WHERE id = ? AND notified_at IS NULL AND state NOT IN {_OPEN_SQL} "
                "AND state_rev = COALESCE(?, state_rev) RETURNING id, started_via, notified_channel_ids",
                (datetime.now(UTC).isoformat(), int(run_id), state_rev),
            )
            dropped: list[dict] | None = None
            row = await cursor.fetchone()
            if row is not None:
                if entries and row["started_via"] == "schedule":
                    await claim_notice_channels(db, row, entries)
                dropped = await insert_notification_outbox_rows(db, entries, payload) if entries else []
        await db.commit()
        return dropped
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


def _legacy_run_minutes(started_at: object, deadline_utc: object) -> int:
    """Best estimate for an older run whose original workflow version is gone.
    A previous rerun may have moved the deadline beyond the seven-day limit."""
    try:
        span = datetime.fromisoformat(str(deadline_utc)) - datetime.fromisoformat(str(started_at))
    except TypeError, ValueError:
        return 1440
    return min(10080, max(1, int(span.total_seconds() // 60)))


def _steps_behind(graph: dict, step_key: str) -> set[str]:
    """``step_key`` and every step a link leads to from it, directly or not."""
    after: dict[str, list[str]] = {}
    for link in graph.get("links") or []:
        after.setdefault(str(link.get("from")), []).append(str(link.get("to")))
    found = {step_key}
    todo = [step_key]
    while todo:
        for key in after.get(todo.pop(), []):
            if key not in found:
                found.add(key)
                todo.append(key)
    return found


async def rerun_workflow_run_from_step(run_id: int, step_key: str, *, state_rev: int | None = None) -> bool:
    """Run a run that ended ``failed`` on its own again from its ``failed``
    step ``step_key``, under the run's row lock. That step and every step
    behind it go back to ``waiting`` with no job, result, outputs or
    decision; ``attempt`` goes up on those that had started. Every other
    step keeps its result, job and outputs, and the jobs of the steps that
    run again stay in the job list. The run is ``running`` again with a new
    deadline, as long after now as its first one was after its start, so
    the engine's next pass launches the step from the run's stored copy.

    False, and nothing changed, when the run is not ``failed``, was ended
    by its time limit, left ``state_rev``, or the step is not ``failed``.
    Raises ``WorkflowRunLimit`` as a start does: the run counts as one
    that has not ended again."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            cursor = await db.execute("SELECT workflow_id FROM workflow_runs WHERE id = ?", (int(run_id),))
            found = row_to_dict(await cursor.fetchone())
            if found is None:
                return False
            workflow_id = found.get("workflow_id")
            if workflow_id is not None:
                # As a start does, so the two count the unfinished runs one after the other.
                await db.execute("SELECT id FROM workflows WHERE id = ? FOR UPDATE", (int(workflow_id),))
            if await _lock_run(db, int(run_id), state_rev, ("failed",)) is None:
                return False
            # Older runs have no saved limit. Only the exact workflow version
            # can recover it if a previous rerun already moved the deadline.
            cursor = await db.execute(
                """SELECT r.reason, r.graph_json, r.started_at, r.deadline_utc,
                          COALESCE(r.max_run_minutes, w.max_run_minutes) AS max_run_minutes
                   FROM workflow_runs r LEFT JOIN workflows w
                     ON w.id = r.workflow_id AND w.version = r.workflow_version
                   WHERE r.id = ?""",
                (int(run_id),),
            )
            run = row_to_dict(await cursor.fetchone()) or {}
            if run.get("reason"):
                return False
            await _check_run_limits(db, workflow_id)
            cursor = await db.execute(
                "SELECT 1 FROM workflow_run_steps WHERE run_id = ? AND step_key = ? AND state = 'failed'",
                (int(run_id), step_key),
            )
            if await cursor.fetchone() is None:
                return False
            keys = sorted(_steps_behind(_json(run.get("graph_json"), dict), step_key))
            marks = ",".join("?" * len(keys))
            await db.execute(
                f"""UPDATE workflow_run_steps
                    SET attempt = attempt + CASE WHEN step_key = ? OR started_at IS NOT NULL THEN 1 ELSE 0 END,
                        state = 'waiting', reason = '', job_id = NULL, job_status = '',
                        hosts_ok = 0, hosts_failed = 0, hosts_skipped = 0, outputs_json = '{{}}',
                        deadline_utc = NULL, decided_by_id = NULL, decided_by = '', decided_at = NULL,
                        comment = '', started_at = NULL, finished_at = NULL, notified_at = NULL
                    WHERE run_id = ? AND step_key IN ({marks})""",  # nosec B608 - placeholders only
                (step_key, int(run_id), *keys),
            )
            now = await _dbcore.database_utc_now()
            minutes = run["max_run_minutes"] or _legacy_run_minutes(run["started_at"], run["deadline_utc"])
            deadline = now + timedelta(minutes=minutes)
            await db.execute(
                "UPDATE workflow_runs SET state = 'running', reason = '', finished_at = NULL, notified_at = NULL, "
                "notified_channel_ids = NULL, max_run_minutes = ?, deadline_utc = ?, advanced_at = ?, "
                "state_rev = state_rev + 1 WHERE id = ?",
                (minutes, deadline.isoformat(), now.isoformat(), int(run_id)),
            )
        await db.commit()
        return True
    except WorkflowRunLimit:
        await db.rollback()
        raise
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise WorkflowRunLimit("exclusive") from exc
        raise
    finally:
        await db.close()


async def delete_expired_workflow_runs(retention_days: int) -> int:
    """Delete the runs that ended more than ``retention_days`` ago, with
    their steps. A run that has not ended is never deleted."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""DELETE FROM workflow_runs
                WHERE state NOT IN {_OPEN_SQL} AND finished_at IS NOT NULL
                  AND finished_at::timestamptz <= (NOW() - (?::int * INTERVAL '1 day'))""",  # nosec B608 - constant
            (max(1, int(retention_days)),),
        )
        await db.commit()
        return cursor.rowcount or 0
    finally:
        await db.close()
