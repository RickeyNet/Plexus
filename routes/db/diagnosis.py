"""Diagnosis runbooks (``diagnosis_runbooks``, ``diagnosis_runbook_steps``)
and their runs (``diagnosis_runs``, ``diagnosis_run_steps``)
(``netcontrol/routes/diagnosis.py``).

A runbook and its steps are written in one transaction and read in one query,
so a reader never sees half of a save. ``version`` goes up with every save. A
built-in runbook is never changed or deleted here, apart from the alerts that
start it, which are the user's and which a release leaves alone. Definitions are checked by
``netcontrol/diagnosis_runbooks.py`` before they are stored.

A run (``netcontrol/diagnosis_runner.py``) holds a copy of its steps. A step's
``result`` is empty until it ends, then ``pass``, ``fail``, ``not_read`` or
``skipped``. Every write of a run first takes its row while it is ``running``,
so once a run has ended (finished, cancelled, interrupted) nothing changes it.
A run whose server gave no sign for the command runs' ``STALE_SECONDS`` is
closed as interrupted: at start-up and before runs are read or started. At
start-up a run is also closed when its ``server`` no longer holds its lock
(``SERVER_LOCK_SPACE``), however short ago it gave a sign.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from netcontrol.schedule_wake import FIX_MATCH_WAKE

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.command_runs import STALE_SECONDS
from routes.db.fix_proposals import lock_diagnosis_target, record_fix_event

__all__ = [
    "SERVER_LOCK_SPACE",
    "close_stale_diagnosis_runs",
    "create_diagnosis_run",
    "create_diagnosis_runbook",
    "delete_diagnosis_runbook",
    "delete_expired_diagnosis_runs",
    "finish_diagnosis_run",
    "finish_diagnosis_step",
    "get_diagnosis_run",
    "get_diagnosis_runbook",
    "get_running_diagnosis_run_id",
    "list_diagnosis_runbooks",
    "list_diagnosis_runs",
    "seed_built_in_diagnosis_runbooks",
    "set_diagnosis_runbook_alerts",
    "set_diagnosis_step_command_run",
    "start_diagnosis_step",
    "touch_diagnosis_run",
    "update_diagnosis_runbook",
]

_SELECT = (
    "SELECT r.id, r.name, r.description, r.device_types_json, r.findings_json, r.default_finding, "
    "r.on_alerts_json, r.built_in, r.version, r.created_by, r.created_at, r.updated_at, "
    "s.position, s.kind, s.label, s.params_json, s.on_pass, s.on_fail, s.on_not_read "
    "FROM diagnosis_runbooks r LEFT JOIN diagnosis_runbook_steps s ON s.runbook_id = r.id"
)
_RUNBOOK_FIELDS = ("id", "name", "description", "version", "created_by", "created_at", "updated_at", "default_finding")
_STEP_FIELDS = ("position", "kind", "label", "on_pass", "on_fail", "on_not_read")


def _assemble(rows: list[dict]) -> list[dict]:
    runbooks: dict[int, dict] = {}
    for row in rows:
        runbook = runbooks.get(row["id"])
        if runbook is None:
            runbook = runbooks[row["id"]] = {
                **{key: row[key] for key in _RUNBOOK_FIELDS},
                "device_types": json.loads(row["device_types_json"]),
                "findings": json.loads(row["findings_json"]),
                "on_alerts": json.loads(row["on_alerts_json"]),
                "built_in": bool(row["built_in"]),
                "steps": [],
            }
        if row["position"] is not None:
            runbook["steps"].append(
                {**{key: row[key] for key in _STEP_FIELDS}, "params": json.loads(row["params_json"])}
            )
    return list(runbooks.values())


async def _insert_steps(db, runbook_id: int, steps: list[dict]) -> None:
    for position, step in enumerate(steps, start=1):
        await db.execute(
            "INSERT INTO diagnosis_runbook_steps "
            "(runbook_id, position, kind, label, params_json, on_pass, on_fail, on_not_read) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                runbook_id,
                position,
                step["kind"],
                step["label"],
                json.dumps(step["params"]),
                step["on_pass"],
                step["on_fail"],
                step["on_not_read"],
            ),
        )


def _values(runbook: dict) -> tuple:
    return (
        runbook["name"],
        runbook["description"],
        json.dumps(runbook["device_types"]),
        json.dumps(runbook["findings"]),
        runbook["default_finding"],
        json.dumps(runbook.get("on_alerts") or []),
    )


async def list_diagnosis_runbooks() -> list[dict]:
    """Every runbook with its steps, by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " ORDER BY LOWER(r.name), r.id, s.position")
        return _assemble(rows_to_list(await cursor.fetchall()))
    finally:
        await db.close()


async def get_diagnosis_runbook(runbook_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(_SELECT + " WHERE r.id = ? ORDER BY s.position", (runbook_id,))
        found = _assemble(rows_to_list(await cursor.fetchall()))
        return found[0] if found else None
    finally:
        await db.close()


async def create_diagnosis_runbook(runbook: dict, *, created_by: str, built_in: bool = False) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO diagnosis_runbooks "
            "(name, description, device_types_json, findings_json, default_finding, on_alerts_json, built_in, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (*_values(runbook), int(built_in), created_by),
        )
        runbook_id = int((await cursor.fetchone())[0])
        await _insert_steps(db, runbook_id, runbook["steps"])
        await db.commit()
        return runbook_id
    finally:
        await db.close()


async def update_diagnosis_runbook(runbook_id: int, runbook: dict, *, version: int | None = None) -> bool:
    """Save a new version of a custom runbook. ``False`` when there is none,
    or ``version`` is given and is no longer the stored one."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE diagnosis_runbooks SET name = ?, description = ?, device_types_json = ?, findings_json = ?, "
            "default_finding = ?, on_alerts_json = ?, version = version + 1, updated_at = datetime('now') "
            "WHERE id = ? AND built_in = 0 AND version = COALESCE(CAST(? AS INTEGER), version) RETURNING id",
            (*_values(runbook), runbook_id, version),
        )
        if await cursor.fetchone() is None:
            return False
        await db.execute("DELETE FROM diagnosis_runbook_steps WHERE runbook_id = ?", (runbook_id,))
        await _insert_steps(db, runbook_id, runbook["steps"])
        await db.commit()
        return True
    finally:
        await db.close()


async def set_diagnosis_runbook_alerts(runbook_id: int, on_alerts: list[str], *, version: int | None = None) -> bool:
    """Set the alerts that start a runbook, built-in or custom, as a new
    version. ``False`` as ``update_diagnosis_runbook`` gives it."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE diagnosis_runbooks SET on_alerts_json = ?, version = version + 1, updated_at = datetime('now') "
            "WHERE id = ? AND version = COALESCE(CAST(? AS INTEGER), version) RETURNING id",
            (json.dumps(on_alerts), runbook_id, version),
        )
        saved = await cursor.fetchone() is not None
        await db.commit()
        return saved
    finally:
        await db.close()


async def delete_diagnosis_runbook(runbook_id: int) -> bool:
    """Delete a custom runbook and its steps."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM diagnosis_runbooks WHERE id = ? AND built_in = 0 RETURNING id", (runbook_id,)
        )
        deleted = await cursor.fetchone() is not None
        await db.commit()
        return deleted
    finally:
        await db.close()


# Held while the built-ins are written, so two servers starting at once add one.
_SEED_LOCK_KEY = 0x44494147


async def seed_built_in_diagnosis_runbooks(runbooks: list[dict]) -> int:
    """Add the built-in runbooks that are not stored, and save a new version of
    those a release has changed; each is found by its name among the built-ins.
    ``runbooks`` are as ``clean_runbook`` gives them. A stored built-in keeps the
    alerts that start it. Returns how many were written. Custom runbooks, copies included, are never touched."""
    db = await _dbcore.get_db()
    try:
        # A SELECT alone opens no transaction: the lock would be let go at once.
        async with db.atomic():
            await db.execute("SELECT pg_advisory_xact_lock(?)", (_SEED_LOCK_KEY,))
        cursor = await db.execute(_SELECT + " WHERE r.built_in = 1 ORDER BY r.id, s.position")
        stored = {found["name"]: found for found in _assemble(rows_to_list(await cursor.fetchall()))}
        written = 0
        for runbook in runbooks:
            old = stored.get(runbook["name"])
            if old is None:
                cursor = await db.execute(
                    "INSERT INTO diagnosis_runbooks "
                    "(name, description, device_types_json, findings_json, default_finding, on_alerts_json, "
                    "built_in, created_by) VALUES (?, ?, ?, ?, ?, ?, 1, 'system') RETURNING id",
                    _values(runbook),
                )
                runbook_id = int((await cursor.fetchone())[0])
            else:
                steps = [{key: value for key, value in step.items() if key != "position"} for step in old["steps"]]
                if {**old, "steps": steps} == {**old, **runbook, "on_alerts": old["on_alerts"]}:
                    continue
                runbook_id = old["id"]
                await db.execute(
                    "UPDATE diagnosis_runbooks SET name = ?, description = ?, device_types_json = ?, "
                    "findings_json = ?, default_finding = ?, version = version + 1, "
                    "updated_at = datetime('now') WHERE id = ?",
                    (*_values(runbook)[:-1], runbook_id),
                )
                await db.execute("DELETE FROM diagnosis_runbook_steps WHERE runbook_id = ?", (runbook_id,))
            await _insert_steps(db, runbook_id, runbook["steps"])
            written += 1
        await db.commit()
        return written
    finally:
        await db.close()


# ── Runs ─────────────────────────────────────────────────────────────────────

_RUN_SELECT = (
    "SELECT r.id, r.runbook_id, r.runbook_name, r.runbook_version, r.host_id, "
    "COALESCE(h.hostname, r.hostname) AS hostname, r.alert_id, r.path_test_id, r.started_by, r.status, "
    "r.finding_code, r.finding_text, r.created_at, r.updated_at, r.finished_at "
    "FROM diagnosis_runs r LEFT JOIN hosts h ON h.id = r.host_id"
)
STALE_FINDING = "Plexus stopped working on this run before it finished, for example because it was restarted."
_CUT_OFF = "The run ended before this step did"

# A server working on runs holds the ``SessionLock`` of this space and its name.
SERVER_LOCK_SPACE = 0x44495356  # "DISV"
_SERVER_GONE = (
    "(server <> '' AND NOT EXISTS (SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' AND l.granted "
    f"AND l.classid = {SERVER_LOCK_SPACE} AND l.objid = hashtext(server)::oid AND l.objsubid = 2))"
)


async def create_diagnosis_run(
    runbook: dict,
    host: dict,
    *,
    started_by: str,
    started_by_id: int | None = None,
    alert_id: int | None = None,
    expected_generation: int | None = None,
    path_test_id: int | None = None,
    skip: str = "",
    server: str = "",
) -> int | None:
    """Store a running run of ``runbook`` (as ``get_diagnosis_runbook`` gives
    it) on ``host`` with a copy of its steps; its id, or ``None`` when that
    runbook is already running on that device or the occurrence that
    queued an automatic diagnosis has ended. A manual run links to the
    eligible occurrence at insertion, if any.

    ``server``: whose lock says the run is worked on; empty when it has none.
    ``skip``: why it is not run; it is stored as ``skipped``, with that as its
    finding and every step skipped."""
    db = await _dbcore.get_db()
    try:
        if not skip:
            # Start the transaction before the SELECT; the reservation lasts
            # through the commit below, including creation of the step rows.
            async with db.atomic():
                await lock_diagnosis_target(db, int(host["id"]), runbook["id"])
        cursor = await db.execute(
            "INSERT INTO diagnosis_runs "
            "(runbook_id, runbook_name, runbook_version, host_id, hostname, alert_id, path_test_id, started_by, server, "
            "status, started_by_id, alert_generation) "
            "SELECT ?, ?, ?, src.host_id, ?, src.alert_id, ?, ?, ?, ?, ?, a.fix_generation "
            "FROM (VALUES (?::int, ?::bigint, ?::bigint)) AS src(host_id, alert_id, expected) "
            "LEFT JOIN monitoring_alerts a ON a.id = src.alert_id AND a.host_id = src.host_id "
            "AND a.state = 'open' AND a.acknowledged = 0 AND a.cleared_at IS NULL AND a.resolved_at IS NULL "
            "WHERE src.expected IS NULL OR a.fix_generation = src.expected "
            "ON CONFLICT (runbook_id, host_id) WHERE status = 'running' DO NOTHING RETURNING id",
            (
                runbook["id"],
                runbook["name"],
                runbook["version"],
                host.get("hostname") or "",
                path_test_id,
                started_by,
                server,
                "skipped" if skip else "running",
                started_by_id,
                int(host["id"]),
                alert_id,
                expected_generation,
            ),
        )
        row = await cursor.fetchone()
        if row is None:
            await db.rollback()
            return None
        run_id = int(row[0])
        if skip:  # inserted and ended in one transaction: never seen running
            await db.execute(
                "UPDATE diagnosis_runs SET finding_code = 'skipped', finding_text = ?, "
                "finished_at = datetime('now') WHERE id = ?",
                (skip, run_id),
            )
        for position, step in enumerate(runbook["steps"], start=1):
            await db.execute(
                "INSERT INTO diagnosis_run_steps (run_id, position, kind, label, params_json, result) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, position, step["kind"], step["label"], json.dumps(step["params"]), "skipped" if skip else ""),
            )
        await db.commit()
        return run_id
    finally:
        await db.close()


async def get_running_diagnosis_run_id(runbook_id: int, host_id: int) -> int | None:
    """The run of this runbook going on on this device, if any."""
    await close_stale_diagnosis_runs()
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id FROM diagnosis_runs WHERE runbook_id = ? AND host_id = ? AND status = 'running'",
            (runbook_id, host_id),
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else None
    finally:
        await db.close()


async def _change_running(run_id: int, sql: str = "", params: tuple = ()) -> bool:
    """Run ``sql`` while the run is ``running``, its row held so that it
    cannot end in between; ``False``, changing nothing, when it has ended."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE diagnosis_runs SET updated_at = datetime('now') WHERE id = ? AND status = 'running' RETURNING id",
            (run_id,),
        )
        if await cursor.fetchone() is None:
            return False
        if sql:
            await db.execute(sql, params)
        await db.commit()
        return True
    finally:
        await db.close()


async def touch_diagnosis_run(run_id: int) -> bool:
    """Say the run's server is still working on it."""
    return await _change_running(run_id)


async def start_diagnosis_step(run_id: int, position: int) -> bool:
    """Mark a step as begun, and those jumped over to get there as skipped.
    ``False``: the run has ended, so the step must not be run."""
    return await _change_running(
        run_id,
        "UPDATE diagnosis_run_steps SET "
        "started_at = CASE WHEN position = ? THEN datetime('now') ELSE started_at END, "
        "result = CASE WHEN position < ? THEN 'skipped' ELSE result END "
        "WHERE run_id = ? AND position <= ? AND result = ''",
        (position, position, run_id, position),
    )


async def set_diagnosis_step_command_run(run_id: int, position: int, command_run_id: int) -> bool:
    """Point a step at the command run that keeps its output."""
    return await _change_running(
        run_id,
        "UPDATE diagnosis_run_steps SET command_run_id = ? WHERE run_id = ? AND position = ?",
        (command_run_id, run_id, position),
    )


async def finish_diagnosis_step(
    run_id: int, position: int, result: str, summary: str, *, path_run_id: int | None = None
) -> bool:
    """Store what a step found. ``False``: the run ended meanwhile."""
    # The path run may have gone since it was read; the result still counts.
    return await _change_running(
        run_id,
        "UPDATE diagnosis_run_steps SET result = ?, summary = ?, finished_at = datetime('now'), "
        "path_run_id = (SELECT id FROM path_test_runs WHERE id = ?) WHERE run_id = ? AND position = ?",
        (result, summary, path_run_id, run_id, position),
    )


async def _close_runs(where: str, params: tuple, status: str, code: str, text: str) -> list[int]:
    """End the running runs that match, with their open steps: one that had
    begun was not read, the others are skipped. Returns their ids."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE diagnosis_runs SET status = ?, finding_code = ?, finding_text = ?, "
            "updated_at = datetime('now'), finished_at = datetime('now') "
            f"WHERE status = 'running' AND {where} RETURNING id",  # nosec B608 - fixed conditions, values bound
            (status, code, text, *params),
        )
        ids = [int(row[0]) for row in await cursor.fetchall()]
        recorded = False
        for run_id in ids:
            await db.execute(
                "UPDATE diagnosis_run_steps SET "
                "result = CASE WHEN started_at IS NULL THEN 'skipped' ELSE 'not_read' END, "
                "summary = CASE WHEN started_at IS NULL THEN '' ELSE ? END, "
                "finished_at = CASE WHEN started_at IS NULL THEN NULL ELSE datetime('now') END "
                "WHERE run_id = ? AND result = ''",
                (_CUT_OFF, run_id),
            )
            if status == "finished" and await record_fix_event(db, run_id=run_id):
                recorded = True
        await db.commit()
        if recorded:
            FIX_MATCH_WAKE.wake()
        return ids
    finally:
        await db.close()


async def finish_diagnosis_run(run_id: int, status: str, code: str, text: str) -> bool:
    """End a run (``finished``, ``cancelled``, ``interrupted``) with its
    finding. ``False``: it had already ended, and stays as it was."""
    return bool(await _close_runs("id = ?", (run_id,), status, code, text))


async def close_stale_diagnosis_runs(*, starting: bool = False) -> int:
    """End the runs whose server is gone as interrupted; how many.

    ``starting``: Plexus starts, so do not wait for the runs of a server whose
    lock is gone to become stale. Only then: a server that lost its database
    connection for a moment is without its lock until it has a new one."""
    where = f"updated_at < datetime('now', '-{STALE_SECONDS} seconds')"
    if starting:
        where = f"({where} OR {_SERVER_GONE})"
    return len(await _close_runs(where, (), "interrupted", "interrupted", STALE_FINDING))


def _run_readable(group_ids: Iterable[int] | None) -> tuple[str, tuple]:
    if group_ids is None:
        return "1 = 1", ()
    ids = sorted({int(g) for g in group_ids})
    if not ids:
        return "1 = 0", ()
    return f"h.group_id IN ({','.join('?' * len(ids))})", tuple(ids)


async def list_diagnosis_runs(
    *,
    host_id: int | None = None,
    alert_id: int | None = None,
    run_id: int | None = None,
    group_ids: Iterable[int] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Runs without their steps, newest first, on the devices of these
    inventory groups (``None``: no limit, runs of deleted devices too)."""
    await close_stale_diagnosis_runs()
    readable, values = _run_readable(group_ids)
    where, params = [readable], list(values)
    for column, value in (("r.host_id", host_id), ("r.alert_id", alert_id), ("r.id", run_id)):
        if value is not None:
            where.append(f"{column} = ?")
            params.append(value)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_RUN_SELECT} WHERE {' AND '.join(where)} ORDER BY r.id DESC LIMIT ? OFFSET ?",  # nosec B608 - fixed conditions, values bound
            (*params, limit, offset),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_diagnosis_run(run_id: int, *, group_ids: Iterable[int] | None = None) -> dict | None:
    """One readable run with its ``steps``. A step's output is that of
    ``command_run_host_id`` in its ``command_run_id``."""
    found = await list_diagnosis_runs(run_id=run_id, group_ids=group_ids, limit=1)
    if not found:
        return None
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT s.position, s.kind, s.label, s.params_json, s.result, s.summary, s.command_run_id, "
            "(SELECT MIN(ch.id) FROM command_run_hosts ch WHERE ch.run_id = s.command_run_id) AS command_run_host_id, "
            "s.path_run_id, s.started_at, s.finished_at "
            "FROM diagnosis_run_steps s WHERE s.run_id = ? ORDER BY s.position",
            (run_id,),
        )
        steps = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {**found[0], "steps": [{**step, "params": json.loads(step.pop("params_json"))} for step in steps]}


async def delete_expired_diagnosis_runs(retention_days: int) -> int:
    """Delete the runs started more than ``retention_days`` ago, with their
    steps; how many."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM diagnosis_runs WHERE created_at < datetime('now', ?)",
            (f"-{max(1, int(retention_days))} days",),
        )
        await db.commit()
        return max(0, cursor.rowcount or 0)
    finally:
        await db.close()
