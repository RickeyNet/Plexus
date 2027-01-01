"""Saved jobs (``saved_jobs``, ``saved_job_access_groups``,
``saved_job_credentials``): a job launch kept under a name
(``netcontrol/routes/saved_jobs.py``).

A saved job holds no credential. Each user's own choice for it is a row of
``saved_job_credentials``, and a reader is only ever given their own
(``viewer_id``). ``version`` goes up by one with every saved change; an
update names the version it was made from and changes nothing when the row
has moved on. Who may see a row (owner, shared access groups, everyone) and
the object scope of its targets are filtered in SQL
(``saved_job_access_condition``, ``routes.db.jobs.target_scope_condition``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime

import routes.database as _dbcore
from routes.database import _is_foreign_key_violation, _is_unique_violation, row_to_dict, rows_to_list
from routes.db.jobs import target_scope_condition

__all__ = [
    "SAVED_JOB_VISIBILITIES",
    "count_ownerless_saved_jobs_named",
    "create_saved_job",
    "delete_saved_job",
    "get_saved_job",
    "list_saved_jobs",
    "mark_saved_job_launched",
    "relink_saved_job_playbooks",
    "saved_job_access_condition",
    "set_saved_job_credential",
    "update_saved_job",
]

SAVED_JOB_VISIBILITIES = ("private", "groups", "everyone")

# The columns a save writes, in the order of ``_values``.
_FIELDS = (
    "name",
    "description",
    "visibility",
    "playbook_id",
    "playbook_name",
    "playbook_filename",
    "ansible_environment_id",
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
    "commit_mode",
    "prompt_json",
)
_JSON_LISTS = ("host_ids", "ad_hoc_ips")

# One row with the reader's own remembered credential (never another user's).
_SELECT = (
    "SELECT s.*, mc.credential_id AS my_credential_id, c.name AS my_credential_name, "
    "(s.ansible_environment_id IS NOT NULL AND NOT EXISTS "
    "(SELECT 1 FROM ansible_environments e WHERE e.id=s.ansible_environment_id)) AS environment_missing "
    "FROM saved_jobs s "
    "LEFT JOIN saved_job_credentials mc ON mc.saved_job_id = s.id AND mc.user_id = ? "
    "LEFT JOIN credentials c ON c.id = mc.credential_id"
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _values(fields: dict) -> tuple:
    """``fields`` as column values in ``_FIELDS`` order (lists and dicts as JSON text)."""
    out = []
    for key in _FIELDS:
        value = fields.get(key)
        if key in _JSON_LISTS:
            value = json.dumps(value) if value else None
        elif key == "parameters":
            value = json.dumps(value or {})
        elif key == "prompt_json":
            value = json.dumps(value or {})
        elif key == "commit_mode":
            value = 1 if value else 0
        elif key == "run_from":
            value = value or "central"
        out.append(value)
    return tuple(out)


def _decode(row: dict | None) -> dict | None:
    if row is None:
        return None
    for key in _JSON_LISTS:
        try:
            value = json.loads(row[key]) if row.get(key) else None
        except TypeError, ValueError:
            value = None
        row[key] = value if isinstance(value, list) and value else None
    for key, column in (("parameters", "parameters"), ("prompt", "prompt_json")):
        try:
            value = json.loads(row.get(column) or "{}")
        except TypeError, ValueError:
            value = {}
        row[key] = value if isinstance(value, dict) else {}
    row.pop("prompt_json", None)
    row["commit"] = bool(row.pop("commit_mode", 0))
    return row


def saved_job_access_condition(
    user_id: int | None,
    access_group_ids: Iterable[int],
    alias: str = "s",
    *,
    link_table: str = "saved_job_access_groups",
    link_column: str = "saved_job_id",
) -> tuple[str, tuple]:
    """A SQL condition (and its parameters) keeping the saved jobs user
    ``user_id`` may see and use: their own, those shared with everyone, and
    those shared with one of ``access_group_ids`` (the access groups they
    are in). A ``groups`` saved job with no rows left is its owner's alone.
    ``user_id`` ``None``: no condition (an admin or the server API token).
    ``alias`` is a fixed identifier. ``link_table`` and ``link_column``
    (fixed identifiers too) name the sharing rows of another table that
    follows the same rule (a workflow, ``routes.db.workflows``)."""
    if user_id is None:
        return "", ()
    a = alias
    parts = [f"{a}.owner_id = ?", f"{a}.visibility = 'everyone'"]
    params: list = [int(user_id)]
    ids = tuple(sorted({int(g) for g in access_group_ids}))
    if ids:
        parts.append(
            f"({a}.visibility = 'groups' AND EXISTS (SELECT 1 FROM {link_table} ag "
            f"WHERE ag.{link_column} = {a}.id AND ag.group_id IN ({','.join('?' * len(ids))})))"
        )
        params.extend(ids)
    return "(" + " OR ".join(parts) + ")", tuple(params)


async def _attach_access_groups(db, rows: list[dict]) -> None:
    """``access_group_ids`` on each row, from one query."""
    for row in rows:
        row["access_group_ids"] = []
    if not rows:
        return
    by_id = {row["id"]: row for row in rows}
    marks = ",".join("?" * len(by_id))
    cursor = await db.execute(
        f"SELECT saved_job_id, group_id FROM saved_job_access_groups WHERE saved_job_id IN ({marks}) "  # nosec B608 - fixed marks, values bound
        "ORDER BY group_id",
        tuple(by_id),
    )
    for link in rows_to_list(await cursor.fetchall()):
        by_id[link["saved_job_id"]]["access_group_ids"].append(link["group_id"])


async def relink_saved_job_playbooks(rows: list[dict], *, persist: bool = True) -> None:
    """Resolve missing tasks in the caller's rows, optionally saving the links.
    Several tasks can use the same file with different rules, so both the
    unique name and filename must match. Never overwrite a concurrent edit."""
    missing = [
        row for row in rows if row["playbook_id"] is None and row["playbook_name"] and row["playbook_filename"]
    ]
    if not missing:
        return
    db = await _dbcore.get_db(read_only=not persist)
    try:
        cursor = await db.execute(
            "SELECT id, name, filename FROM playbooks WHERE name = ANY(CAST(? AS text[]))",
            (list({row["playbook_name"] for row in missing}),),
        )
        tasks = {(p["name"], p["filename"]): p["id"] for p in await cursor.fetchall()}
        restored = []
        for row in missing:
            task_id = tasks.get((row["playbook_name"], row["playbook_filename"]))
            if task_id is not None:
                row["playbook_id"] = task_id
                restored.append(row)
        if not persist or not restored:
            return
        await db.execute(
            """UPDATE saved_jobs AS s SET playbook_id = p.id
               FROM unnest(CAST(? AS integer[]), CAST(? AS integer[]), CAST(? AS integer[]))
                    AS link(job_id, version, task_id)
               JOIN playbooks p ON p.id = link.task_id
               WHERE s.id = link.job_id AND s.version = link.version AND s.playbook_id IS NULL
                 AND p.name = s.playbook_name AND p.filename = s.playbook_filename""",
            tuple([row[key] for row in restored] for key in ("id", "version", "playbook_id")),
        )
        await db.commit()
    finally:
        await db.close()


async def get_saved_job(
    saved_job_id: int, *, viewer_id: int | None = None, resolve_playbook: bool = False
) -> dict | None:
    """One saved job with ``access_group_ids`` and, for user ``viewer_id``,
    ``my_credential_id`` / ``my_credential_name``; ``None`` when unknown.
    ``resolve_playbook`` applies the name and filename match of
    ``relink_saved_job_playbooks`` to this result only, without writing.
    Access is the caller's to check."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SELECT} WHERE s.id = ?", (int(viewer_id or 0), int(saved_job_id)))  # nosec B608 - fixed text
        row = _decode(row_to_dict(await cursor.fetchone()))
        if row is not None:
            if resolve_playbook:
                await relink_saved_job_playbooks([row], persist=False)
            await _attach_access_groups(db, [row])
        return row
    finally:
        await db.close()


async def list_saved_jobs(
    *,
    viewer_id: int | None = None,
    user_id: int | None = None,
    access_group_ids: Iterable[int] = (),
    group_ids: Iterable[int] | None = None,
    saved_job_ids: set[int] | None = None,
) -> list[dict]:
    """The saved jobs a caller may see, by name. ``user_id`` and
    ``access_group_ids``: ``saved_job_access_condition`` (``None``: all).
    ``group_ids``: the caller's readable inventory groups (object-level
    permissions; ``None``: unrestricted). Every stored target must be in
    them, as for a job, except that a saved job on a dynamic group passes:
    the group is resolved within the launcher's own scope at launch.
    ``viewer_id``: whose remembered credential each row carries.
    ``saved_job_ids``: restrict the result to these jobs, e.g. for a workflow run."""
    conditions: list[str] = []
    params: list = [int(viewer_id or 0)]
    if saved_job_ids is not None:
        if not saved_job_ids:
            return []
        conditions.append(f"s.id IN ({','.join('?' * len(saved_job_ids))})")
        params.extend(sorted(saved_job_ids))
    access_sql, access_params = saved_job_access_condition(user_id, access_group_ids)
    if access_sql:
        conditions.append(access_sql)
        params.extend(access_params)
    if group_ids is not None:
        ids = tuple(group_ids)
        if not ids:
            return []
        scope_sql, scope_params = target_scope_condition(ids, "1 = 1", (), "s")
        conditions.append(scope_sql)
        params.extend(scope_params)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_SELECT}{where} ORDER BY LOWER(s.name), s.id",  # nosec B608 - fixed clauses, values bound
            tuple(params),
        )
        rows = [row for row in (_decode(r) for r in rows_to_list(await cursor.fetchall())) if row is not None]
        await _attach_access_groups(db, rows)
        return rows
    finally:
        await db.close()


async def count_ownerless_saved_jobs_named(name: str, *, exclude_id: int | None = None) -> int:
    """How many saved jobs without an owner have ``name`` (ignoring case).
    The unique index covers owned saved jobs only."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT COUNT(*) AS n FROM saved_jobs WHERE owner_id IS NULL AND LOWER(name) = LOWER(?) AND id <> ?",
            (name, int(exclude_id or 0)),
        )
        row = row_to_dict(await cursor.fetchone())
        return int((row or {}).get("n") or 0)
    finally:
        await db.close()


async def _replace_access_groups(db, saved_job_id: int, access_group_ids: Iterable[int]) -> None:
    await db.execute("DELETE FROM saved_job_access_groups WHERE saved_job_id = ?", (saved_job_id,))
    for group_id in sorted({int(g) for g in access_group_ids}):
        await db.execute(
            "INSERT INTO saved_job_access_groups (saved_job_id, group_id) VALUES (?, ?)", (saved_job_id, group_id)
        )


async def _set_credential(db, saved_job_id: int, user_id: int, credential_id: int | None) -> None:
    await db.execute(
        "DELETE FROM saved_job_credentials WHERE saved_job_id = ? AND user_id = ?", (saved_job_id, user_id)
    )
    if credential_id is not None:
        await db.execute(
            "INSERT INTO saved_job_credentials (saved_job_id, user_id, credential_id, updated_at) VALUES (?,?,?,?)",
            (saved_job_id, user_id, int(credential_id), _now()),
        )


async def create_saved_job(
    fields: dict,
    *,
    owner_id: int | None,
    owner_name: str,
    updated_by: str,
    access_group_ids: Iterable[int] = (),
    credential_id: int | None = None,
) -> int:
    """Store a saved job, the access groups it is shared with and, when
    ``credential_id`` is given, its owner's own credential choice, in one
    transaction. Raises ``ValueError`` when the owner already has a saved
    job of that name (ignoring case)."""
    now = _now()
    columns = (*_FIELDS, "owner_id", "owner_name", "updated_by", "created_at", "updated_at")
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO saved_jobs ({', '.join(columns)}) "  # nosec B608 - fixed column names
            f"VALUES ({','.join('?' * len(columns))}) RETURNING id",
            (*_values(fields), owner_id, owner_name, updated_by, now, now),
        )
        saved_job_id = int(cursor.lastrowid)
        await _replace_access_groups(db, saved_job_id, access_group_ids)
        if credential_id is not None and owner_id is not None:
            await _set_credential(db, saved_job_id, int(owner_id), credential_id)
        await db.commit()
        return saved_job_id
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("name taken") from exc
        raise
    finally:
        await db.close()


async def update_saved_job(
    saved_job_id: int,
    fields: dict,
    *,
    expected_version: int,
    updated_by: str,
    access_group_ids: Iterable[int],
    owner: tuple[int | None, str] | None = None,
) -> bool:
    """Save a change made from version ``expected_version``: the fields, the
    access groups and, with ``owner`` (id, name), a new owner. The version
    goes up by one. False, and nothing changed, when the saved job is gone
    or has another version. The id, every user's remembered credential and
    the link from earlier jobs are kept. Raises ``ValueError`` when the
    owner already has another saved job of that name."""
    assignments = [f"{column} = ?" for column in _FIELDS]
    params: list = list(_values(fields))
    if owner is not None:
        assignments += ["owner_id = ?", "owner_name = ?"]
        params += [owner[0], owner[1]]
    assignments += ["updated_by = ?", "updated_at = ?", "version = version + 1"]
    params += [updated_by, _now(), int(saved_job_id), int(expected_version)]
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE saved_jobs SET {', '.join(assignments)} WHERE id = ? AND version = ?",  # nosec B608 - fixed column names
            tuple(params),
        )
        if not cursor.rowcount:
            await db.rollback()
            return False
        await _replace_access_groups(db, int(saved_job_id), access_group_ids)
        await db.commit()
        return True
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("name taken") from exc
        raise
    finally:
        await db.close()


async def delete_saved_job(saved_job_id: int) -> bool:
    """Delete a saved job with its sharing and remembered credentials. Jobs
    launched from it stay and lose the link. Its schedules are archived in
    the same transaction: they keep their row and never run again."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE job_schedules SET state = 'archived', reason = 'saved_job_deleted', next_due_utc = NULL, "
            "revision = revision + 1, updated_at = ? WHERE saved_job_id = ? AND state <> 'archived'",
            (_now(), int(saved_job_id)),
        )
        cursor = await db.execute("DELETE FROM saved_jobs WHERE id = ?", (int(saved_job_id),))
        await db.commit()
        return bool(cursor.rowcount)
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_saved_job_credential(saved_job_id: int, user_id: int, credential_id: int | None) -> bool:
    """Remember (``None``: forget) the credential user ``user_id`` launches
    the saved job with. The caller has checked the user owns it. False when
    the saved job, the user or the credential is gone."""
    db = await _dbcore.get_db()
    try:
        await _set_credential(db, int(saved_job_id), int(user_id), credential_id)
        await db.commit()
        return True
    except Exception as exc:
        await db.rollback()
        if _is_foreign_key_violation(exc):
            return False
        raise
    finally:
        await db.close()


async def mark_saved_job_launched(saved_job_id: int) -> None:
    """Record that a job was just launched from the saved job (no version change)."""
    db = await _dbcore.get_db()
    try:
        await db.execute("UPDATE saved_jobs SET last_launched_at = ? WHERE id = ?", (_now(), int(saved_job_id)))
        await db.commit()
    finally:
        await db.close()
