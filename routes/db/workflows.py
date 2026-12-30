"""Workflows (``workflows``, ``workflow_access_groups``, ``workflow_runs``):
saved jobs run as steps, with links between them
(``netcontrol/routes/workflows.py``).

``version`` goes up by one with every saved change; an update names the
version it was made from and changes nothing when the row has moved on. Who
may see a row (owner, shared access groups, everyone) is filtered in SQL
with the saved job rule (``routes.db.saved_jobs.saved_job_access_condition``).

A run copies the steps, links and version of its workflow in the statement
that creates it, so a later edit or delete of the workflow changes no run
that exists.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import _is_unique_violation, row_to_dict, rows_to_list
from routes.db.saved_jobs import saved_job_access_condition

__all__ = [
    "WORKFLOW_RUN_OPEN_STATES",
    "count_ownerless_workflows_named",
    "create_workflow",
    "create_workflow_run",
    "delete_workflow",
    "get_workflow",
    "get_workflow_run",
    "list_workflows",
    "update_workflow",
]

# A run in one of these has not ended.
WORKFLOW_RUN_OPEN_STATES = ("running", "held", "cancelling")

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


async def create_workflow_run(
    workflow_id: int,
    *,
    started_by_id: int | None,
    started_by: str,
    inputs: dict | None = None,
    expected_version: int | None = None,
) -> int | None:
    """Store a run of the workflow as it is now: one statement copies its
    name, version, steps and links, so the run never reads them from the
    workflow again. Its deadline is now plus the workflow's time limit.
    ``None`` when the workflow is gone or (with ``expected_version``) has
    another version. Raises ``ValueError`` when the workflow allows one run
    at a time and one has not ended."""
    now = datetime.now(UTC)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT version, max_run_minutes FROM workflows WHERE id = ?", (int(workflow_id),))
        found = row_to_dict(await cursor.fetchone())
        if not found or (expected_version is not None and int(found["version"]) != int(expected_version)):
            await db.rollback()
            return None
        deadline = now + timedelta(minutes=int(found["max_run_minutes"] or 1440))
        # The version read above is part of the condition: an edit that lands
        # between the two statements leaves no row to copy.
        cursor = await db.execute(
            """INSERT INTO workflow_runs
                   (workflow_id, workflow_name, workflow_version, exclusive, graph_json, inputs_json,
                    started_by_id, started_by, state, started_at, deadline_utc, advanced_at)
               SELECT w.id, w.name, w.version, w.exclusive, w.graph_json, ?, ?, ?, 'running', ?, ?, ?
               FROM workflows w WHERE w.id = ? AND w.version = ?
               RETURNING id""",
            (
                json.dumps(inputs or {}),
                started_by_id,
                started_by,
                now.isoformat(),
                deadline.isoformat(),
                now.isoformat(),
                int(workflow_id),
                int(found["version"]),
            ),
        )
        if cursor.lastrowid is None:
            await db.rollback()
            return None
        run_id = int(cursor.lastrowid)
        await db.execute("UPDATE workflows SET last_started_at = ? WHERE id = ?", (now.isoformat(), int(workflow_id)))
        await db.commit()
        return run_id
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("a run has not ended") from exc
        raise
    finally:
        await db.close()


async def get_workflow_run(run_id: int) -> dict | None:
    """One run with ``graph`` (its own copy) and ``inputs``; ``None`` when
    unknown. Access is the caller's to check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM workflow_runs WHERE id = ?", (int(run_id),))
        row = row_to_dict(await cursor.fetchone())
        if row is None:
            return None
        for column, key in (("graph_json", "graph"), ("inputs_json", "inputs")):
            try:
                value = json.loads(row.get(column) or "{}")
            except TypeError, ValueError:
                value = {}
            row.pop(column, None)
            row[key] = value if isinstance(value, dict) else {}
        row["exclusive"] = bool(row.get("exclusive"))
        return row
    finally:
        await db.close()
