"""Command runs (migration 0216): read-only show commands sent to inventory
hosts and what each host answered (``netcontrol/routes/command_runs.py``).

``command_runs`` is one run, ``command_run_hosts`` one row per host of it and
``command_run_outputs`` one row per command of a host. Every reader takes
``group_ids`` (the caller's readable inventory groups; ``None``: no limit) and
answers from the hosts in those groups only, counts included, so a run with
no readable host does not exist for that caller. A host deleted since keeps
its rows with ``host_id`` null, for unlimited callers only.

A run made for an alert (``alert_id``, migration 0217;
``netcontrol/routes/alert_commands.py``) is listed with its alert only
(``list_alert_command_runs``) and goes with it, whatever the job history
retention. ``created_by`` is empty on a run Plexus started by itself.

A run's server bumps ``updated_at`` while it works. A run still ``running``
with no bump for ``STALE_SECONDS`` lost its server (a restart) and reads as
``interrupted``, its unfinished hosts too; nothing is written for it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

__all__ = [
    "COMMAND_RUN_HEARTBEAT_SECONDS",
    "count_active_command_runs",
    "create_command_run",
    "delete_expired_command_runs",
    "finish_command_run",
    "finish_command_run_host",
    "get_command_run",
    "get_command_run_host",
    "get_command_run_results",
    "list_alert_command_runs",
    "list_command_runs",
    "start_command_run_host",
    "touch_command_run",
]

COMMAND_RUN_HEARTBEAT_SECONDS = 60
STALE_SECONDS = 600

_STALE = f"(r.status = 'running' AND r.updated_at < datetime('now', '-{STALE_SECONDS} seconds'))"
_RUN_STATUS = f"CASE WHEN {_STALE} THEN 'interrupted' ELSE r.status END"
_HOST_STATUS = f"CASE WHEN rh.status IN ('queued', 'running') AND {_STALE} THEN 'interrupted' ELSE rh.status END"


def _readable(group_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]]:
    """The condition on ``command_run_hosts rh`` keeping hosts of these groups."""
    if group_ids is None:
        return "1 = 1", ()
    ids = sorted({int(g) for g in group_ids})
    if not ids:
        return "1 = 0", ()
    marks = ",".join("?" * len(ids))
    return f"rh.host_id IN (SELECT id FROM hosts WHERE group_id IN ({marks}))", tuple(ids)  # nosec B608 - placeholders only


def _decode_run(row: dict) -> dict:
    row["sets"] = json.loads(row.pop("sets_json") or "[]")
    row["commands"] = json.loads(row.pop("commands_json") or "[]")
    return row


async def create_command_run(
    *,
    name: str,
    group_id: int | None,
    sets: list[str],
    commands: list[str],
    created_by: str,
    hosts: list[dict],
    alert_id: int | None = None,
) -> tuple[int, dict[int, int]]:
    """Store a running run with its ``hosts`` (``id``, ``hostname``,
    ``ip_address``, ``device_type``, and ``skip``: why the host is not
    contacted, or empty), for the alert ``alert_id`` when given. Returns the run id and host id -> run host id."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO command_runs (name, group_id, sets_json, commands_json, created_by, alert_id) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (name, group_id, json.dumps(sets), json.dumps(commands), created_by, alert_id),
        )
        run_id = int((await cursor.fetchone())["id"])
        run_hosts: dict[int, int] = {}
        for host in hosts:
            skip = host.get("skip") or ""
            cursor = await db.execute(
                "INSERT INTO command_run_hosts (run_id, host_id, hostname, ip_address, device_type, status, error) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    run_id,
                    int(host["id"]),
                    host.get("hostname") or "",
                    host.get("ip_address") or "",
                    host.get("device_type") or "",
                    "skipped" if skip else "queued",
                    skip,
                ),
            )
            run_hosts[int(host["id"])] = int((await cursor.fetchone())["id"])
        await db.commit()
        return run_id, run_hosts
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def _write(sql: str, params: tuple) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(sql, params)
        await db.commit()
        return max(0, cursor.rowcount or 0)
    finally:
        await db.close()


async def touch_command_run(run_id: int) -> None:
    """Say the run's server is still working on it."""
    await _write("UPDATE command_runs SET updated_at = datetime('now') WHERE id = ?", (run_id,))


async def start_command_run_host(run_host_id: int) -> None:
    await _write(
        "UPDATE command_run_hosts SET status = 'running', started_at = datetime('now') WHERE id = ?", (run_host_id,)
    )


async def finish_command_run_host(run_host_id: int, status: str, error: str, outputs: list[dict]) -> None:
    """Store a host's result: its ``status`` (``success``, ``partial``,
    ``failed``, ``skipped``) and per command ``command``, ``status`` (``ok``,
    ``failed``, ``not_allowed``), ``output``, ``error`` and ``truncated``."""
    db = await _dbcore.get_db()
    try:
        for position, item in enumerate(outputs):
            text = item.get("output") or ""
            await db.execute(
                "INSERT INTO command_run_outputs "
                "(run_host_id, position, command, status, output, error, truncated, digest) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_host_id,
                    position,
                    item["command"],
                    item["status"],
                    text,
                    item.get("error") or "",
                    1 if item.get("truncated") else 0,
                    hashlib.sha256(text.encode("utf-8")).hexdigest(),
                ),
            )
        await db.execute(
            "UPDATE command_run_hosts SET status = ?, error = ?, finished_at = datetime('now') WHERE id = ?",
            (status, error, run_host_id),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def finish_command_run(run_id: int) -> str:
    """Close a run from its hosts' results: ``success`` when every host that
    was not skipped succeeded, ``failed`` when none gave any output, else
    ``partial``. A host left unfinished counts, and is closed, as failed."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE command_run_hosts SET status = 'failed', error = 'The run ended before this device was read', "
            "finished_at = datetime('now') WHERE run_id = ? AND status IN ('queued', 'running')",
            (run_id,),
        )
        cursor = await db.execute(
            "SELECT status, COUNT(*) AS n FROM command_run_hosts WHERE run_id = ? GROUP BY status", (run_id,)
        )
        counts = {row["status"]: int(row["n"]) for row in rows_to_list(await cursor.fetchall())}
        if not counts.get("success") and not counts.get("partial"):
            status = "failed"
        elif counts.get("failed") or counts.get("partial"):
            status = "partial"
        else:
            status = "success"
        await db.execute(
            "UPDATE command_runs SET status = ?, updated_at = datetime('now'), finished_at = datetime('now') "
            "WHERE id = ?",
            (status, run_id),
        )
        await db.commit()
        return status
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def count_active_command_runs() -> int:
    """Runs a user started being worked on now, on any server of this
    database (those Plexus starts by itself have their own limit)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT COUNT(*) AS n FROM command_runs r WHERE r.status = 'running' AND r.created_by <> '' "
            f"AND NOT {_STALE}"  # nosec B608 - fixed condition
        )
        return int((await cursor.fetchone())["n"])
    finally:
        await db.close()


async def _runs(
    where: str, params: tuple, group_ids: Iterable[int] | None, *, limit: int = 1, offset: int = 0
) -> list[dict]:
    readable, readable_params = _readable(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT r.id, r.name, r.group_id, g.name AS group_name, r.sets_json, r.commands_json, r.created_by,
                       r.created_at, r.finished_at, {_RUN_STATUS} AS status,
                       c.hosts_total, c.hosts_ok, c.hosts_partial, c.hosts_failed, c.hosts_skipped
                  FROM command_runs r
                  JOIN (SELECT rh.run_id, COUNT(*) AS hosts_total,
                               SUM(CASE WHEN rh.status = 'success' THEN 1 ELSE 0 END) AS hosts_ok,
                               SUM(CASE WHEN rh.status = 'partial' THEN 1 ELSE 0 END) AS hosts_partial,
                               SUM(CASE WHEN rh.status = 'failed' THEN 1 ELSE 0 END) AS hosts_failed,
                               SUM(CASE WHEN rh.status = 'skipped' THEN 1 ELSE 0 END) AS hosts_skipped
                          FROM command_run_hosts rh WHERE {readable} GROUP BY rh.run_id) c ON c.run_id = r.id
                  LEFT JOIN inventory_groups g ON g.id = r.group_id
                 WHERE {where}
                 ORDER BY r.id DESC LIMIT ? OFFSET ?""",  # nosec B608 - fixed fragments, values bound
            (*readable_params, *params, limit, offset),
        )
        return [_decode_run(row) for row in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def list_command_runs(*, group_ids: Iterable[int] | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """The runs with a readable host, newest first; not those of an alert."""
    return await _runs("r.alert_id IS NULL", (), group_ids, limit=limit, offset=offset)


async def list_alert_command_runs(
    alert_id: int, *, group_ids: Iterable[int] | None = None, limit: int = 20
) -> list[dict]:
    """The runs made for an alert, newest first: ``id``, ``commands``,
    ``created_by`` (empty: Plexus, when the alert was raised),
    ``created_at``, ``finished_at``, and of its one device ``run_host_id``,
    ``status`` (a host's) and ``error``."""
    readable, params = _readable(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT r.id, r.commands_json, r.created_by, r.created_at, r.finished_at,
                       rh.id AS run_host_id, {_HOST_STATUS} AS status, rh.error
                  FROM command_runs r JOIN command_run_hosts rh ON rh.run_id = r.id
                 WHERE r.alert_id = ? AND {readable} ORDER BY r.id DESC LIMIT ?""",  # nosec B608 - fixed fragments, values bound
            (alert_id, *params, limit),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return [{**row, "commands": json.loads(row.pop("commands_json") or "[]")} for row in rows]


async def get_command_run(run_id: int, *, group_ids: Iterable[int] | None = None) -> dict | None:
    """One run with its readable ``hosts``, or ``None``."""
    found = await _runs("r.id = ?", (run_id,), group_ids)
    if not found:
        return None
    run = found[0]
    readable, params = _readable(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT rh.id, rh.host_id, rh.hostname, rh.ip_address, rh.device_type, {_HOST_STATUS} AS status,
                       rh.error, rh.started_at, rh.finished_at
                  FROM command_run_hosts rh JOIN command_runs r ON r.id = rh.run_id
                 WHERE rh.run_id = ? AND {readable} ORDER BY rh.hostname, rh.id""",  # nosec B608 - fixed fragments, values bound
            (run_id, *params),
        )
        run["hosts"] = rows_to_list(await cursor.fetchall())
        return run
    finally:
        await db.close()


async def get_command_run_host(
    run_id: int, *, run_host_id: int | None = None, host_id: int | None = None, group_ids: Iterable[int] | None = None
) -> dict | None:
    """One readable host of a run, by its row id or its inventory host id,
    with its ``outputs`` in the order they were read, or ``None``."""
    column, value = ("rh.id", run_host_id) if run_host_id is not None else ("rh.host_id", host_id)
    readable, params = _readable(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT rh.id, rh.run_id, rh.host_id, rh.hostname, rh.ip_address, rh.device_type,
                       {_HOST_STATUS} AS status, rh.error, rh.started_at, rh.finished_at
                  FROM command_run_hosts rh JOIN command_runs r ON r.id = rh.run_id
                 WHERE rh.run_id = ? AND {column} = ? AND {readable}""",  # nosec B608 - fixed fragments, values bound
            (run_id, value, *params),
        )
        rows = rows_to_list(await cursor.fetchall())
        if not rows:
            return None
        cursor = await db.execute(
            "SELECT command, status, output, error, truncated FROM command_run_outputs "
            "WHERE run_host_id = ? ORDER BY position",
            (rows[0]["id"],),
        )
        return {**rows[0], "outputs": rows_to_list(await cursor.fetchall())}
    finally:
        await db.close()


async def get_command_run_results(run_id: int, *, group_ids: Iterable[int] | None = None) -> list[dict]:
    """Every command result of a run's readable inventory hosts without its
    text: ``host_id``, ``hostname``, ``command``, ``status`` and the output's
    ``digest`` (two equal digests: the same output)."""
    readable, params = _readable(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT rh.host_id, rh.hostname, o.command, o.status, o.digest
                  FROM command_run_outputs o JOIN command_run_hosts rh ON rh.id = o.run_host_id
                 WHERE rh.run_id = ? AND rh.host_id IS NOT NULL AND {readable}
                 ORDER BY rh.hostname, rh.id, o.position""",  # nosec B608 - fixed fragments, values bound
            (run_id, *params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def delete_expired_command_runs(retention_days: int) -> int:
    """Delete the runs started more than ``retention_days`` ago, with their
    output, but for those kept with an alert. Returns how many."""
    return await _write(
        "DELETE FROM command_runs WHERE alert_id IS NULL AND created_at < datetime('now', ?)",
        (f"-{max(1, int(retention_days))} days",),
    )
