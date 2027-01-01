"""Design checks (migration 0273): what is compared between which devices,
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

Runs (migration 0283): an evaluation holds the check's ``run_claim`` while it
goes on and renews ``run_claimed_at``; a claim not renewed since
``stale_before`` (its server stopped) is anyone's to take. The claim and the
due time are decided in one statement, so two servers on one database run a
check once per interval. ``last_run_at`` moves only when results are stored,
so an evaluation that was interrupted leaves the check due.

History: ``design_check_history`` holds one row per stretch of time a subject
held one result with one difference, written in the transaction that stores
the results. ``differing_since`` of a result says since when its subject
differs (``fail`` or ``excepted``); it is kept while the subject is not read,
so a device that stops answering does not move it, and cleared by a pass.

Suggestions (migration 0285): ``design_check_suggestions`` holds one row per
suggestion someone decided on, by its key (``netcontrol/design_suggestions.py``):
rejected, so that it is not offered again, or accepted, with the check it
became. The key is the primary key, so two users accepting one suggestion
create one check; the row of an accepted one goes with its check, and the
suggestion may then be offered again.

Around a change (migration 0286): ``change_design_checks`` holds, for one
deployment or one upgrade campaign device, what the checks that cover its
devices said before the change (``before_json``) and what the change made of
each subject (``result_json``; ``netcontrol/design_change.py``). A new run
before a change replaces the row, so a comparison is never made against the
run of an earlier try. The row goes with its deployment or device.

Readers for a user take ``group_ids`` (the caller's readable inventory
groups; ``None``: no limit) and return an exception only when a stored
result of its subject names devices that are all in those groups.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.inventory import group_ids_condition

__all__ = [
    "accept_design_check_suggestions",
    "claim_design_check",
    "claim_due_design_checks",
    "count_design_check_results",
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
    "list_design_check_history",
    "list_design_check_results",
    "list_design_check_suggestions",
    "offer_design_check_suggestion",
    "reject_design_check_suggestions",
    "list_design_check_alert_rows",
    "ABSENT_SUMMARY",
    "get_change_design_checks",
    "store_change_design_before",
    "store_change_design_result",
    "ACCEPTED",
    "REJECTED",
    "list_design_checks",
    "prune_design_check_exceptions",
    "prune_design_check_history",
    "release_design_check_claim",
    "renew_design_check_claim",
    "skip_design_check_run",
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
    "alert_not_read",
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
    row["alert_not_read"] = bool(row.get("alert_not_read"))
    return row


def _values(fields: dict[str, Any]) -> tuple:
    values: list[Any] = []
    for name in _FIELDS:
        if name == "selection":
            both = {"selection": fields["selection"], "second_selection": fields.get("second_selection")}
            values.append(json.dumps(both))
        elif name == "params":
            values.append(json.dumps(fields["params"]))
        elif name in ("enabled", "alert_not_read"):
            values.append(int(bool(fields.get(name))))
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
            await db.execute(
                "UPDATE design_check_history SET ended_at = ? WHERE check_id = ? AND ended_at IS NULL",
                (now, int(check_id)),
            )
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


# ── Runs ─────────────────────────────────────────────────────────────────────

_FREE = "(run_claim = '' OR run_claimed_at IS NULL OR run_claimed_at <= ?)"


async def claim_due_design_checks(
    now: datetime,
    *,
    claim: str,
    stale_before: datetime,
    kinds: Iterable[str],
    exclude_ids: Iterable[int] = (),
    limit: int = 1,
) -> list[dict]:
    """The enabled checks of ``kinds`` whose interval has passed and that no
    evaluation holds, claimed as ``claim``: one statement, so two servers
    never claim the same run. At most ``limit``, the longest due first.
    ``exclude_ids``: checks to leave for now."""
    names = sorted({str(kind) for kind in kinds})
    if not names:
        return []
    skip = sorted({int(i) for i in exclude_ids})
    skip_sql = f" AND id NOT IN ({', '.join('?' for _ in skip)})" if skip else ""
    rows = await _write(
        f"""UPDATE design_checks SET run_claim = ?, run_claimed_at = ?
             WHERE id IN (SELECT id FROM design_checks
                           WHERE enabled = 1 AND interval_minutes > 0
                             AND kind IN ({", ".join("?" for _ in names)})
                             AND (last_run_at IS NULL
                                  OR last_run_at + make_interval(mins => interval_minutes) <= ?)
                             AND {_FREE}{skip_sql}
                           ORDER BY last_run_at NULLS FIRST, id
                           LIMIT ?
                           FOR UPDATE SKIP LOCKED)
            RETURNING *""",  # nosec B608 - fixed fragments and placeholders
        (claim, now, *names, now, stale_before, *skip, max(1, int(limit))),
    )
    return [_decode(row) for row in rows]


async def claim_design_check(check_id: int, *, claim: str, now: datetime, stale_before: datetime) -> bool:
    """Claim one check for an evaluation; False when another holds it."""
    rows = await _write(
        f"UPDATE design_checks SET run_claim = ?, run_claimed_at = ? WHERE id = ? AND {_FREE} RETURNING id",  # nosec B608 - fixed fragment
        (claim, now, int(check_id), stale_before),
    )
    return bool(rows)


async def renew_design_check_claim(check_id: int, claim: str, now: datetime) -> bool:
    """Say that the evaluation holding ``claim`` still goes on; False when
    the claim is no longer this one's."""
    rows = await _write(
        "UPDATE design_checks SET run_claimed_at = ? WHERE id = ? AND run_claim = ? RETURNING id",
        (now, int(check_id), claim),
    )
    return bool(rows)


async def release_design_check_claim(check_id: int, claim: str) -> None:
    """Give up ``claim``; a claim another evaluation took since is left."""
    await _write(
        "UPDATE design_checks SET run_claim = '', run_claimed_at = NULL WHERE id = ? AND run_claim = ? RETURNING id",
        (int(check_id), claim),
    )


async def skip_design_check_run(check_id: int, *, revision: int, now: datetime) -> bool:
    """Count a scheduled run that could evaluate nothing as made, so the
    check is looked at again after its interval. Results are untouched."""
    rows = await _write(
        "UPDATE design_checks SET last_run_at = ? WHERE id = ? AND revision = ? AND enabled = 1 RETURNING id",
        (now, int(check_id), int(revision)),
    )
    return bool(rows)


# ── Results ──────────────────────────────────────────────────────────────────


def _all_devices_readable(group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """A condition on ``r`` (a row with ``host_ids_json``) keeping those with
    at least one device, all of them still in the inventory and in
    ``group_ids``. ``None``: no condition."""
    readable, params = group_ids_condition("h.group_id", group_ids)
    if not readable:
        return "", ()
    return (
        f""" AND r.host_ids_json <> '[]'
             AND NOT EXISTS (
                 SELECT 1 FROM jsonb_array_elements_text(CAST(r.host_ids_json AS jsonb)) AS d(host_id)
                   LEFT JOIN hosts h ON h.id = CAST(d.host_id AS INTEGER)
                  WHERE h.id IS NULL OR h.group_id IS NULL OR NOT ({readable}))""",
        params,
    )


_RESULT_ORDER = "CASE r.result WHEN 'fail' THEN 0 WHEN 'not_read' THEN 1 WHEN 'excepted' THEN 2 ELSE 3 END"


# What a subject no evaluation finds any more is shown with.
ABSENT_SUMMARY = "No longer reported"


async def store_design_check_results(
    check_id: int,
    results: list[dict],
    *,
    revision: int,
    now: datetime,
    keep_absent: Callable[[list[int]], bool] | None = None,
    forget_before: datetime | None = None,
) -> dict[str, int] | None:
    """Replace a check's results with those of one evaluation, in one
    transaction: all of them are stored or none. None, storing nothing, when
    the check is no longer at ``revision`` (changed or deleted since the
    evaluation read it) or is switched off.

    Each result has ``subject_key``, ``subject_kind``, ``host_ids``,
    ``result``, ``summary``, ``values`` and ``difference`` (the key of what
    differs, stored inside the values). A failure whose difference an
    exception that holds accepts is stored as ``excepted``. A subject keeps
    its ``status_since`` while its result stays the same, and its
    ``differing_since`` from its first failure until it passes, also while it
    is not read. The history gets a row for every subject whose result or
    difference changed, and the stretch before it is ended; so is the stretch
    of a subject this evaluation did not find. Each result keeps in
    ``last_read`` the result it had when it was last read.

    A subject this evaluation did not find is dropped, but for one that
    differed when it was last read (``fail`` or ``excepted``) and whose
    devices ``keep_absent`` says yes to: that one is not a passing subject. It
    is kept as ``not_read`` with ``ABSENT_SUMMARY`` and ``absent_since``,
    until it is found again or has been absent since before
    ``forget_before``. Without ``keep_absent`` every such subject is dropped.
    Returns how many subjects have each result."""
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
        cursor = await db.execute(
            """SELECT id, subject_key, result, difference_key FROM design_check_history
                WHERE check_id = ? AND ended_at IS NULL""",
            (int(check_id),),
        )
        held = {row["subject_key"]: row for row in rows_to_list(await cursor.fetchall())}
        found = {str(result["subject_key"]) for result in results}
        if keep_absent is not None:
            # Not those absent since before ``forget_before``: they are forgotten now.
            cursor = await db.execute(
                """SELECT subject_key, subject_kind, host_ids_json, values_json
                     FROM design_check_results
                    WHERE check_id = ? AND last_read IN ('fail', 'excepted')
                      AND (absent_since IS NULL OR CAST(? AS TIMESTAMPTZ) IS NULL
                           OR absent_since > CAST(? AS TIMESTAMPTZ))""",
                (int(check_id), forget_before, forget_before),
            )
            absent: list[dict] = []
            for row in rows_to_list(await cursor.fetchall()):
                if row["subject_key"] in found:
                    continue
                host_ids = [int(host_id) for host_id in json.loads(row["host_ids_json"] or "[]")]
                if keep_absent(host_ids):
                    absent.append(
                        {
                            "subject_key": row["subject_key"],
                            "subject_kind": row["subject_kind"],
                            "host_ids": host_ids,
                            "result": "not_read",
                            "summary": ABSENT_SUMMARY,
                            "values": json.loads(row["values_json"] or "{}"),
                            "difference": "",
                            "absent": True,
                        }
                    )
            results = [*results, *absent]
        counts: dict[str, int] = {}
        rows = []
        # (difference, when it begins: None for the result's own status_since, subject)
        begun: list[tuple] = []
        seen: set[str] = set()
        for result in results:
            key, verdict = str(result["subject_key"]), str(result["result"])
            difference = str(result.get("difference") or "")
            if verdict == "fail" and (key, difference) in accepted:
                verdict = "excepted"
            counts[verdict] = counts.get(verdict, 0) + 1
            if key not in seen:
                seen.add(key)
                before = held.get(key)
                if before is None:
                    # Also a result stored before there was a history: its stretch began with it.
                    begun.append((difference, None, int(check_id), key))
                elif (before["result"], before["difference_key"]) != (verdict, difference):
                    begun.append((difference, now, int(check_id), key))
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
                    now if verdict in ("fail", "excepted") else None,
                    "" if verdict == "not_read" else verdict,
                    now if result.get("absent") else None,
                )
            )
        if rows:
            await db.executemany(
                """INSERT INTO design_check_results
                       (check_id, subject_key, subject_kind, host_ids_json, result, values_json, summary,
                        checked_at, status_since, differing_since, last_read, absent_since)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (check_id, subject_key) DO UPDATE SET
                       subject_kind = excluded.subject_kind,
                       host_ids_json = excluded.host_ids_json,
                       values_json = excluded.values_json,
                       summary = excluded.summary,
                       checked_at = excluded.checked_at,
                       status_since = CASE WHEN design_check_results.result = excluded.result
                                           THEN design_check_results.status_since
                                           ELSE excluded.status_since END,
                       differing_since = CASE
                           WHEN excluded.result = 'pass' THEN NULL
                           WHEN excluded.result = 'not_read' THEN design_check_results.differing_since
                           ELSE COALESCE(design_check_results.differing_since, excluded.differing_since) END,
                       last_read = CASE WHEN excluded.result = 'not_read' THEN design_check_results.last_read
                                        ELSE excluded.result END,
                       absent_since = CASE WHEN excluded.absent_since IS NULL THEN NULL
                                           ELSE COALESCE(design_check_results.absent_since, excluded.absent_since) END,
                       result = excluded.result""",
                rows,
            )
        # The stretches that end now: a subject whose result or difference
        # changed, and one this evaluation did not find.
        started = {row[3] for row in begun}
        ended = [(now, int(row["id"])) for key, row in held.items() if key in started or key not in seen]
        if ended:
            await db.executemany("UPDATE design_check_history SET ended_at = ? WHERE id = ?", ended)
        if begun:
            await db.executemany(
                """INSERT INTO design_check_history
                       (check_id, subject_key, subject_kind, host_ids_json, result, difference_key, summary,
                        began_at, differing_since)
                   SELECT r.check_id, r.subject_key, r.subject_kind, r.host_ids_json, r.result, CAST(? AS TEXT),
                          r.summary, COALESCE(CAST(? AS TIMESTAMPTZ), r.status_since), r.differing_since
                     FROM design_check_results r WHERE r.check_id = ? AND r.subject_key = ?""",
                begun,
            )
        # A subject this evaluation did not find, and did not keep, is dropped.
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
    hidden, params = _all_devices_readable(group_ids)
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


async def count_design_check_results(*, group_ids: Iterable[int] | None = None) -> dict[int, dict[str, int]]:
    """How many stored results of each kind every check has, per check id.
    With ``group_ids``, only the results ``list_design_check_results`` would
    list for them are counted."""
    hidden, params = _all_devices_readable(group_ids)
    rows = await _read(
        f"""SELECT r.check_id, r.result, COUNT(*) AS n FROM design_check_results r
             WHERE 1 = 1{hidden}
             GROUP BY r.check_id, r.result""",  # nosec B608 - fixed fragments and placeholders
        params,
    )
    counts: dict[int, dict[str, int]] = {}
    for row in rows:
        counts.setdefault(int(row["check_id"]), {})[str(row["result"])] = int(row["n"])
    return counts


async def list_design_check_alert_rows(check_id: int | None = None) -> list[dict]:
    """What the alert pass reads of the stored results: per switched-on check
    (``check_id``: of that one only), the subjects that fail, and those not
    read that count for its alert: every one when the check asks for an alert
    on missing data, else only those that failed when they were last read.
    Each with ``check_id``, ``host_ids``, ``result`` and ``last_read``. The
    passing subjects are only counted: ``passing`` on a row of its own per
    check that has some (``result`` ``pass``, no devices)."""
    one, params = ("", ()) if check_id is None else (" AND c.id = ?", (int(check_id),))
    rows = await _read(
        f"""SELECT r.check_id, r.host_ids_json, r.result, r.last_read, 0 AS passing
              FROM design_check_results r JOIN design_checks c ON c.id = r.check_id
             WHERE c.enabled = 1{one}
               AND (r.result = 'fail'
                    OR (r.result = 'not_read' AND (c.alert_not_read = 1 OR r.last_read = 'fail')))
            UNION ALL
            SELECT r.check_id, '[]', 'pass', 'pass', COUNT(*)
              FROM design_check_results r JOIN design_checks c ON c.id = r.check_id
             WHERE c.enabled = 1{one} AND r.result = 'pass'
             GROUP BY r.check_id""",  # nosec B608 - a fixed fragment and placeholders
        (*params, *params),
    )
    for row in rows:
        row["host_ids"] = json.loads(row.pop("host_ids_json") or "[]")
    return rows


async def list_design_check_history(
    check_id: int, *, group_ids: Iterable[int] | None = None, host_id: int | None = None, limit: int = 200
) -> list[dict]:
    """A check's history, newest stretch first: what each subject's result
    was from ``began_at`` to ``ended_at`` (None: it still is). ``host_id``:
    only the subjects that involve that device. With ``group_ids``, only the
    stretches whose devices are all still in the inventory and in those
    groups."""
    hidden, params = _all_devices_readable(group_ids)
    device = ""
    if host_id is not None:
        device = """ AND EXISTS (
                         SELECT 1 FROM jsonb_array_elements_text(CAST(r.host_ids_json AS jsonb)) AS d(host_id)
                          WHERE CAST(d.host_id AS INTEGER) = ?)"""
        params = (*params, int(host_id))
    rows = await _read(
        f"""SELECT r.* FROM design_check_history r
             WHERE r.check_id = ?{hidden}{device}
             ORDER BY r.began_at DESC, r.id DESC LIMIT ?""",  # nosec B608 - fixed fragments and placeholders
        (int(check_id), *params, max(1, int(limit))),
    )
    for row in rows:
        row["host_ids"] = json.loads(row.pop("host_ids_json") or "[]")
    return rows


async def prune_design_check_history(before: datetime) -> int:
    """Delete the stretches of history that ended before ``before``; how
    many. The stretch a subject is in now is kept whatever its age."""
    return await _dbcore.chunked_delete("design_check_history", "ended_at IS NOT NULL AND ended_at < ?", (before,))


# ── Exceptions ───────────────────────────────────────────────────────────────


def _readable_subject(group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """A condition on ``e`` (an exception) keeping those whose subject has a
    stored result with at least one device, all of them still in the
    inventory and in ``group_ids``. ``None``: no condition."""
    hidden, params = _all_devices_readable(group_ids)
    if not hidden:
        return "", ()
    return (
        f""" AND EXISTS (
                SELECT 1 FROM design_check_results r
                 WHERE r.check_id = e.check_id AND r.subject_key = e.subject_key{hidden})""",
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


# ── Suggestions ──────────────────────────────────────────────────────────────

REJECTED, ACCEPTED = "rejected", "accepted"


def _suggestion(row: dict) -> dict:
    row["question"] = json.loads(row.pop("question_json") or "{}")
    return row


async def list_design_check_suggestions(decision: str | None = None) -> list[dict]:
    """The suggestions someone decided on (of one ``decision`` when given),
    newest first: the key, the decision, the check an accepted one became,
    the name and the question it had, who decided and when."""
    where, params = (" WHERE decision = ?", (decision,)) if decision else ("", ())
    rows = await _read(
        f"SELECT * FROM design_check_suggestions{where} ORDER BY decided_at DESC, suggestion_key",  # nosec B608 - fixed clause
        params,
    )
    return [_suggestion(row) for row in rows]


async def reject_design_check_suggestions(items: Iterable[dict], rejected_by: str) -> list[str]:
    """Record each of ``items`` (``key``, ``name``, ``kind``, ``question``)
    as rejected, in one transaction; the keys newly rejected. One already
    decided on (rejected, or accepted by someone else meanwhile) is left as
    it is."""
    db = await _dbcore.get_db()
    try:
        done: list[str] = []
        for item in items:
            cursor = await db.execute(
                """INSERT OR IGNORE INTO design_check_suggestions
                       (suggestion_key, decision, name, kind, question_json, decided_by)
                   VALUES (?, ?, ?, ?, ?, ?) RETURNING suggestion_key""",
                (item["key"], REJECTED, item["name"], item["kind"], json.dumps(item["question"]), rejected_by),
            )
            done += [str(row["suggestion_key"]) for row in rows_to_list(await cursor.fetchall())]
        await db.commit()
        return done
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def offer_design_check_suggestion(key: str) -> bool:
    """Forget that the suggestion was rejected, so that it is offered again
    while the network still shows it; False when it was not rejected."""
    rows = await _write(
        "DELETE FROM design_check_suggestions WHERE suggestion_key = ? AND decision = ? RETURNING suggestion_key",
        (str(key), REJECTED),
    )
    return bool(rows)


async def accept_design_check_suggestions(
    items: Iterable[dict], accepted_by: str, *, max_checks: int
) -> dict[str, int] | None:
    """Create the check of each of ``items`` (``key``, ``name``, ``kind``,
    ``question`` and ``fields``, the check to create) in one transaction:
    every one or none. Returns key -> the id of its new check; a key someone
    decided on meanwhile (two users accepting one suggestion, or one
    rejecting it) is left out and creates nothing. None, and nothing is
    created, when the new checks would pass ``max_checks``."""
    db = await _dbcore.get_db()
    try:
        created: dict[str, int] = {}
        for item in items:
            cursor = await db.execute(
                """INSERT OR IGNORE INTO design_check_suggestions
                       (suggestion_key, decision, name, kind, question_json, decided_by)
                   VALUES (?, ?, ?, ?, ?, ?) RETURNING suggestion_key""",
                (item["key"], ACCEPTED, item["name"], item["kind"], json.dumps(item["question"]), accepted_by),
            )
            if not await cursor.fetchall():
                continue
            marks = ", ".join("?" for _ in _FIELDS)
            cursor = await db.execute(
                f"INSERT INTO design_checks ({_COLUMN_LIST}, created_by, updated_by) VALUES ({marks}, ?, ?) RETURNING id",  # nosec B608 - fixed columns
                (*_values(item["fields"]), accepted_by, accepted_by),
            )
            check_id = int(rows_to_list(await cursor.fetchall())[0]["id"])
            await db.execute(
                "UPDATE design_check_suggestions SET check_id = ? WHERE suggestion_key = ?", (check_id, item["key"])
            )
            created[str(item["key"])] = check_id
        cursor = await db.execute("SELECT COUNT(*) AS n FROM design_checks")
        if created and int(rows_to_list(await cursor.fetchall())[0]["n"]) > int(max_checks):
            await db.rollback()
            return None
        await db.commit()
        return created
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


# ── Around a change ──────────────────────────────────────────────────────────


def _change_subject(deployment_id: int | None, upgrade_device_id: int | None) -> tuple[str, int]:
    """The column and id of the one change a row is about."""
    if (deployment_id is None) == (upgrade_device_id is None):
        raise ValueError("Name a deployment or an upgrade device, not both")
    if deployment_id is not None:
        return "deployment_id", int(deployment_id)
    assert upgrade_device_id is not None  # nosec B101 - decided above
    return "upgrade_device_id", int(upgrade_device_id)


async def store_change_design_before(
    before: dict, now: datetime, *, deployment_id: int | None = None, upgrade_device_id: int | None = None
) -> None:
    """Keep what the design checks said before a change, in place of the
    change's earlier row and its comparison (one transaction)."""
    column, subject_id = _change_subject(deployment_id, upgrade_device_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(f"DELETE FROM change_design_checks WHERE {column} = ?", (subject_id,))  # nosec B608 - fixed column
        await db.execute(
            f"INSERT INTO change_design_checks ({column}, before_json, before_at) VALUES (?, ?, ?)",  # nosec B608 - fixed column
            (subject_id, json.dumps(before), now),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def store_change_design_result(
    result: dict, now: datetime, *, deployment_id: int | None = None, upgrade_device_id: int | None = None
) -> None:
    """Keep what a change made of each subject. A change with no run before
    it (none was stored, or the server restarted before it was) gets a row
    that holds the comparison alone."""
    column, subject_id = _change_subject(deployment_id, upgrade_device_id)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"UPDATE change_design_checks SET result_json = ?, judged_at = ? WHERE {column} = ? RETURNING id",  # nosec B608 - fixed column
            (json.dumps(result), now, subject_id),
        )
        if not await cursor.fetchall():
            await db.execute(
                f"INSERT INTO change_design_checks ({column}, result_json, judged_at) VALUES (?, ?, ?)",  # nosec B608 - fixed column
                (subject_id, json.dumps(result), now),
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def get_change_design_checks(
    *, deployment_id: int | None = None, upgrade_device_id: int | None = None
) -> dict | None:
    """A change's row: ``before`` and ``result`` decoded (None: not stored),
    ``before_at`` and ``judged_at``. None when the change has no row."""
    column, subject_id = _change_subject(deployment_id, upgrade_device_id)
    rows = await _read(
        f"SELECT * FROM change_design_checks WHERE {column} = ?",  # nosec B608 - fixed column
        (subject_id,),
    )
    if not rows:
        return None
    row = rows[0]
    row["before"] = json.loads(row.pop("before_json") or "null")
    row["result"] = json.loads(row.pop("result_json") or "null")
    return row
