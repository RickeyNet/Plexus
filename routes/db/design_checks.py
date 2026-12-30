"""Design checks (migration 0270): what is compared between which devices,
the newest result per subject, and the exceptions that accept a failure
until a date (``netcontrol/routes/design_checks.py``).

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

A check row decodes to ``params``, ``selection`` and ``second_selection``
(dicts; the last is None for a kind with one selection). Every change of a
check is made from the ``revision`` it was read at and counts it up, so two
users never overwrite each other and a run of the check as it was stores
nothing.

An exception *holds* while ``ended_at`` is empty and ``ends_at`` is ahead.
One that passed its end date is closed (``ended_at = ends_at``) the next
time its check is written to, so the one-open-exception index never blocks a
new exception for a failure whose old exception ran out.

Readers for a user take ``group_ids`` (the caller's readable inventory
groups; ``None``: no limit) and return an exception only when a stored
result of its subject names devices that are all in those groups.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.inventory import group_ids_condition

__all__ = [
    "count_design_checks",
    "count_holding_design_check_exceptions",
    "create_design_check",
    "create_design_check_exception",
    "delete_design_check",
    "end_design_check_exception",
    "get_design_check",
    "get_design_check_exception",
    "holding_design_check_exception",
    "list_design_check_exceptions",
    "list_design_check_results",
    "list_design_checks",
    "prune_design_check_exceptions",
    "store_design_check_results",
    "update_design_check",
    "update_design_check_exception",
]

_FIELDS = (
    "name",
    "description",
    "enabled",
    "kind",
    "params",
    "selection",
    "max_age_hours",
    "severity",
    "interval_minutes",
)
_COLUMNS = {"params": "params_json", "selection": "selection_json"}
_COLUMN_LIST = ", ".join(_COLUMNS.get(f, f) for f in _FIELDS)

# What a change of a check does to what is stored about it.
RESET_NONE = ""
RESET_DUE = "due"  # the selection or the oldest reading: run again at once
RESET_RESULTS = "results"  # switched on or off: the results go
RESET_QUESTION = "question"  # the kind or its settings: results go, exceptions end
_RESETS = (RESET_NONE, RESET_DUE, RESET_RESULTS, RESET_QUESTION)


def _decode(row: dict) -> dict:
    row["params"] = json.loads(row.pop("params_json") or "{}")
    stored = json.loads(row.pop("selection_json") or "{}")
    row["selection"] = stored.get("selection") or {}
    row["second_selection"] = stored.get("second_selection")
    row["enabled"] = bool(row["enabled"])
    return row


def _values(fields: dict[str, Any]) -> tuple:
    values: list[Any] = []
    for name in _FIELDS:
        if name == "selection":
            both = {"selection": fields["selection"], "second_selection": fields.get("second_selection")}
            values.append(json.dumps(both))
        elif name == "params":
            values.append(json.dumps(fields["params"]))
        elif name == "enabled":
            values.append(int(bool(fields["enabled"])))
        else:
            values.append(fields[name])
    return tuple(values)


async def _read(sql: str, params: tuple = ()) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def _write(sql: str, params: tuple) -> list[dict]:
    """Run one ``... RETURNING`` statement and commit it."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(sql, params)
        rows = rows_to_list(await cursor.fetchall())
        await db.commit()
        return rows
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


# ── Checks ───────────────────────────────────────────────────────────────────


async def list_design_checks() -> list[dict]:
    """Every check, by name."""
    return [_decode(row) for row in await _read("SELECT * FROM design_checks ORDER BY LOWER(name), id")]


async def get_design_check(check_id: int) -> dict | None:
    rows = await _read("SELECT * FROM design_checks WHERE id = ?", (int(check_id),))
    return _decode(rows[0]) if rows else None


async def count_design_checks() -> int:
    return int((await _read("SELECT COUNT(*) AS n FROM design_checks"))[0]["n"])


async def create_design_check(fields: dict[str, Any], created_by: str) -> int:
    marks = ", ".join("?" for _ in _FIELDS)
    rows = await _write(
        f"INSERT INTO design_checks ({_COLUMN_LIST}, created_by, updated_by) VALUES ({marks}, ?, ?) RETURNING id",  # nosec B608 - fixed columns
        (*_values(fields), created_by, created_by),
    )
    return int(rows[0]["id"])


async def _close_ended(db: Any, check_id: int, now: datetime) -> None:
    """Close the check's exceptions whose end date has passed."""
    await db.execute(
        """UPDATE design_check_exceptions SET ended_at = ends_at
            WHERE check_id = ? AND ended_at IS NULL AND ends_at <= ?""",
        (int(check_id), now),
    )


async def update_design_check(
    check_id: int, fields: dict[str, Any], *, revision: int, reset: str, user: str, now: datetime
) -> dict | None:
    """Store a check's fields, if it is still at ``revision``; None, storing
    nothing, when it was changed or deleted since. ``reset`` says what the
    change does: ``RESET_DUE`` makes it due at once, ``RESET_RESULTS`` also
    drops its results, ``RESET_QUESTION`` also ends its exceptions as
    ``user``. One transaction. Returns ``{"exceptions_ended": n}``."""
    if reset not in _RESETS:
        raise ValueError("unknown reset")
    sets = ", ".join(f"{_COLUMNS.get(f, f)} = ?" for f in _FIELDS)
    if reset:
        sets += ", last_run_at = NULL"
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""UPDATE design_checks
                   SET {sets}, revision = revision + 1, updated_by = ?, updated_at = CURRENT_TIMESTAMP
                 WHERE id = ? AND revision = ? RETURNING id""",  # nosec B608 - fixed columns
            (*_values(fields), user, int(check_id), int(revision)),
        )
        if not await cursor.fetchall():
            await db.rollback()
            return None
        ended = 0
        if reset in (RESET_RESULTS, RESET_QUESTION):
            await db.execute("DELETE FROM design_check_results WHERE check_id = ?", (int(check_id),))
        if reset == RESET_QUESTION:
            await _close_ended(db, check_id, now)
            cursor = await db.execute(
                """UPDATE design_check_exceptions SET ended_at = ?, ended_by = ?
                    WHERE check_id = ? AND ended_at IS NULL RETURNING id""",
                (now, user, int(check_id)),
            )
            ended = len(await cursor.fetchall())
        await db.commit()
        return {"exceptions_ended": ended}
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_design_check(check_id: int) -> bool:
    """Delete a check with its results and exceptions; whether it existed."""
    return bool(await _write("DELETE FROM design_checks WHERE id = ? RETURNING id", (int(check_id),)))


# ── Results ──────────────────────────────────────────────────────────────────

_RESULT_ORDER = "CASE r.result WHEN 'fail' THEN 0 WHEN 'not_read' THEN 1 WHEN 'excepted' THEN 2 ELSE 3 END"


async def store_design_check_results(
    check_id: int, results: list[dict], *, revision: int, now: datetime
) -> dict[str, int] | None:
    """Replace a check's results with those of one evaluation, in one
    transaction: all of them are stored or none. None, storing nothing, when
    the check is no longer at ``revision`` (changed or deleted since the
    evaluation read it) or is switched off.

    Each result has ``subject_key``, ``subject_kind``, ``host_ids``,
    ``result``, ``summary``, ``values`` and ``difference`` (the key of what
    differs, stored inside the values). A failure whose difference an
    exception that holds accepts is stored as ``excepted``. A subject keeps
    its ``status_since`` while its result stays the same. Returns how many
    subjects have each result."""
    db = await _dbcore.get_db()
    try:
        # Also the row lock that makes two evaluations of one check write in turn.
        cursor = await db.execute(
            "UPDATE design_checks SET last_run_at = ? WHERE id = ? AND revision = ? AND enabled = 1 RETURNING id",
            (now, int(check_id), int(revision)),
        )
        if not await cursor.fetchall():
            await db.rollback()
            return None
        cursor = await db.execute(
            """SELECT subject_key, difference_key FROM design_check_exceptions
                WHERE check_id = ? AND ended_at IS NULL AND ends_at > ?""",
            (int(check_id), now),
        )
        accepted = {(row["subject_key"], row["difference_key"]) for row in rows_to_list(await cursor.fetchall())}
        counts: dict[str, int] = {}
        rows = []
        for result in results:
            key, verdict = str(result["subject_key"]), str(result["result"])
            difference = str(result.get("difference") or "")
            if verdict == "fail" and (key, difference) in accepted:
                verdict = "excepted"
            counts[verdict] = counts.get(verdict, 0) + 1
            rows.append(
                (
                    int(check_id),
                    key,
                    str(result.get("subject_kind") or ""),
                    json.dumps([int(host_id) for host_id in result.get("host_ids") or []]),
                    verdict,
                    json.dumps({**(result.get("values") or {}), "difference": difference}),
                    str(result.get("summary") or ""),
                    now,
                    now,
                )
            )
        if rows:
            await db.executemany(
                """INSERT INTO design_check_results
                       (check_id, subject_key, subject_kind, host_ids_json, result, values_json, summary,
                        checked_at, status_since)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (check_id, subject_key) DO UPDATE SET
                       subject_kind = excluded.subject_kind,
                       host_ids_json = excluded.host_ids_json,
                       values_json = excluded.values_json,
                       summary = excluded.summary,
                       checked_at = excluded.checked_at,
                       status_since = CASE WHEN design_check_results.result = excluded.result
                                           THEN design_check_results.status_since
                                           ELSE excluded.status_since END,
                       result = excluded.result""",
                rows,
            )
        # A subject this evaluation did not find is dropped.
        await db.execute(
            "DELETE FROM design_check_results WHERE check_id = ? AND checked_at <> ?", (int(check_id), now)
        )
        await db.commit()
        return counts
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_design_check_results(check_id: int, *, group_ids: Iterable[int] | None = None) -> list[dict]:
    """A check's stored results, failures first; ``host_ids`` and ``values``
    decoded. With ``group_ids``, only the results whose devices are all
    still in the inventory and in those groups."""
    readable, params = group_ids_condition("h.group_id", group_ids)
    hidden = ""
    if readable:
        hidden = f""" AND r.host_ids_json <> '[]'
                      AND NOT EXISTS (
                          SELECT 1 FROM jsonb_array_elements_text(CAST(r.host_ids_json AS jsonb)) AS d(host_id)
                            LEFT JOIN hosts h ON h.id = CAST(d.host_id AS INTEGER)
                           WHERE h.id IS NULL OR h.group_id IS NULL OR NOT ({readable}))"""
    rows = await _read(
        f"""SELECT r.* FROM design_check_results r
             WHERE r.check_id = ?{hidden}
             ORDER BY {_RESULT_ORDER}, r.subject_key""",  # nosec B608 - fixed fragments and placeholders
        (int(check_id), *params),
    )
    for row in rows:
        row["host_ids"] = json.loads(row.pop("host_ids_json") or "[]")
        row["values"] = json.loads(row.pop("values_json") or "{}")
    return rows


# ── Exceptions ───────────────────────────────────────────────────────────────


def _readable_subject(group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """A condition on ``e`` (an exception) keeping those whose subject has a
    stored result with at least one device, all of them still in the
    inventory and in ``group_ids``. ``None``: no condition."""
    readable, params = group_ids_condition("h.group_id", group_ids)
    if not readable:
        return "", ()
    return (
        f""" AND EXISTS (
                SELECT 1 FROM design_check_results r
                 WHERE r.check_id = e.check_id AND r.subject_key = e.subject_key
                   AND r.host_ids_json <> '[]'
                   AND NOT EXISTS (
                       SELECT 1 FROM jsonb_array_elements_text(CAST(r.host_ids_json AS jsonb)) AS d(host_id)
                         LEFT JOIN hosts h ON h.id = CAST(d.host_id AS INTEGER)
                        WHERE h.id IS NULL OR h.group_id IS NULL OR NOT ({readable})))""",
        params,
    )


async def list_design_check_exceptions(check_id: int, *, group_ids: Iterable[int] | None = None) -> list[dict]:
    """A check's exceptions, open ones first by end date, then the ended
    ones, newest first."""
    readable, params = _readable_subject(group_ids)
    return await _read(
        f"""SELECT e.* FROM design_check_exceptions e
             WHERE e.check_id = ?{readable}
             ORDER BY CASE WHEN e.ended_at IS NULL THEN 0 ELSE 1 END, e.ends_at, e.id""",  # nosec B608 - fixed fragments, values bound
        (int(check_id), *params),
    )


async def get_design_check_exception(check_id: int, exception_id: int) -> dict | None:
    rows = await _read(
        "SELECT * FROM design_check_exceptions WHERE id = ? AND check_id = ?", (int(exception_id), int(check_id))
    )
    return rows[0] if rows else None


async def count_holding_design_check_exceptions(check_id: int, now: datetime) -> int:
    """How many of a check's exceptions hold at ``now``."""
    rows = await _read(
        "SELECT COUNT(*) AS n FROM design_check_exceptions WHERE check_id = ? AND ended_at IS NULL AND ends_at > ?",
        (int(check_id), now),
    )
    return int(rows[0]["n"])


async def holding_design_check_exception(
    check_id: int, subject_key: str, difference_key: str, now: datetime
) -> dict | None:
    """The exception that holds at ``now`` for this subject and difference."""
    rows = await _read(
        """SELECT * FROM design_check_exceptions
            WHERE check_id = ? AND subject_key = ? AND difference_key = ?
              AND ended_at IS NULL AND ends_at > ?""",
        (int(check_id), subject_key, difference_key, now),
    )
    return rows[0] if rows else None


async def create_design_check_exception(
    check_id: int, *, subject_key: str, difference_key: str, reason: str, ends_at: datetime, user: str, now: datetime
) -> dict | None:
    """Grant an exception. None, storing nothing, when the check is gone or
    one already holds for this subject and difference (the open-exception
    index decides, so two grants at once give one exception)."""
    db = await _dbcore.get_db()
    try:
        await _close_ended(db, check_id, now)
        cursor = await db.execute(
            """INSERT INTO design_check_exceptions
                   (check_id, subject_key, difference_key, reason, ends_at, granted_by, granted_at)
               SELECT c.id, CAST(? AS TEXT), CAST(? AS TEXT), CAST(? AS TEXT), CAST(? AS TIMESTAMPTZ),
                      CAST(? AS TEXT), CAST(? AS TIMESTAMPTZ)
                 FROM design_checks c WHERE c.id = ?
               ON CONFLICT DO NOTHING
               RETURNING *""",
            (subject_key, difference_key, reason, ends_at, user, now, int(check_id)),
        )
        rows = rows_to_list(await cursor.fetchall())
        await db.commit()
        return rows[0] if rows else None
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def update_design_check_exception(
    check_id: int, exception_id: int, *, reason: str, ends_at: datetime, now: datetime
) -> dict | None:
    """Change the reason and end date of an exception that holds at ``now``;
    None when it does not (ended, run out or gone)."""
    rows = await _write(
        """UPDATE design_check_exceptions SET reason = ?, ends_at = ?
            WHERE id = ? AND check_id = ? AND ended_at IS NULL AND ends_at > ? RETURNING *""",
        (reason, ends_at, int(exception_id), int(check_id), now),
    )
    return rows[0] if rows else None


async def end_design_check_exception(check_id: int, exception_id: int, *, user: str, now: datetime) -> dict | None:
    """End an exception that holds at ``now`` early; None when it does not.
    The row is kept as the record of who accepted what."""
    rows = await _write(
        """UPDATE design_check_exceptions SET ended_at = ?, ended_by = ?
            WHERE id = ? AND check_id = ? AND ended_at IS NULL AND ends_at > ? RETURNING *""",
        (now, user, int(exception_id), int(check_id), now),
    )
    return rows[0] if rows else None


async def prune_design_check_exceptions(before: datetime) -> int:
    """Delete the exceptions that ended, early or at their end date, before
    ``before``; how many."""
    rows = await _write(
        """DELETE FROM design_check_exceptions
            WHERE COALESCE(ended_at, ends_at) < ? RETURNING id""",
        (before,),
    )
    return len(rows)
