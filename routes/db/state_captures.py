"""State captures (migration 0218): what devices held at one moment, taken
before and after a deployment or on demand
(``netcontrol/routes/state_captures.py``).

``state_captures`` is one capture, ``state_capture_hosts`` one row per host
of it: ``state_json`` is the whole state (``netcontrol/device_state.py``),
``summary_json`` the same without its items, so a list never reads the
route tables.

Every reader for a user takes ``group_ids`` (the caller's readable inventory
groups; ``None``: no limit) and answers from the hosts in those groups only,
and ``deployments_of``: the user whose deployments' captures are listed too
(``None``: everyone's, for an admin; empty: nobody's).

A deployment's captures go with it; an upgrade device's go with the device
(and so with its campaign) and are never aged out, so a held device keeps its
evidence (migration 0229). The others go with the job history retention.
``state_capture_hosts.config_backup_id`` points at the config backup taken on
the same session; deleting that backup empties it. A capture still ``running`` whose server stopped reads as
``interrupted``, as a command run does (``command_runs.py``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.command_runs import STALE_SECONDS, _readable, _write

__all__ = [
    "count_active_state_captures",
    "create_state_capture",
    "delete_expired_state_captures",
    "delete_upgrade_state_capture",
    "finish_state_capture",
    "finish_state_capture_host",
    "get_deployment_state_captures",
    "get_upgrade_state_captures",
    "get_upgrade_before_state",
    "get_state_capture",
    "get_state_capture_states",
    "list_state_captures",
    "set_state_capture_host_backup",
    "touch_state_capture",
]

_STALE = f"(r.status = 'running' AND r.updated_at < datetime('now', '-{STALE_SECONDS} seconds'))"
_STATUS = f"CASE WHEN {_STALE} THEN 'interrupted' ELSE r.status END"
_HOST_STATUS = f"CASE WHEN rh.status = 'queued' AND {_STALE} THEN 'interrupted' ELSE rh.status END"


async def create_state_capture(
    *,
    name: str,
    group_id: int | None,
    created_by: str,
    hosts: list[dict],
    deployment_id: int | None = None,
    upgrade_device_id: int | None = None,
    phase: str = "",
) -> tuple[int, dict[int, int]]:
    """Store a running capture with its ``hosts`` (inventory rows, with
    ``skip``: why the host is not contacted, or empty). ``phase``: ``before``
    or ``after`` the deployment or upgrade device (``upgrade_device_id``).
    A host without an ``id`` (an upgrade device added by address only) is
    stored with no inventory host, and a ``config_backup_id`` on a host row
    is stored with it. Returns the capture id and host id -> capture host id;
    a host without an ``id`` is keyed ``-1``, ``-2`` ... in order."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO state_captures (name, group_id, deployment_id, upgrade_device_id, phase, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (name, group_id, deployment_id, upgrade_device_id, phase, created_by),
        )
        capture_id = int((await cursor.fetchone())["id"])
        rows: dict[int, int] = {}
        unnamed = 0
        for host in hosts:
            skip = host.get("skip") or ""
            host_id = host.get("id")
            if host_id is None:
                unnamed += 1
                key = -unnamed
            else:
                key = int(host_id)
            cursor = await db.execute(
                "INSERT INTO state_capture_hosts "
                "(capture_id, host_id, hostname, ip_address, device_type, status, error, config_backup_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    capture_id,
                    None if host_id is None else key,
                    host.get("hostname") or "",
                    host.get("ip_address") or "",
                    host.get("device_type") or "",
                    "skipped" if skip else "queued",
                    skip,
                    host.get("config_backup_id"),
                ),
            )
            rows[key] = int((await cursor.fetchone())["id"])
        await db.commit()
        return capture_id, rows
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_state_capture_host_backup(row_id: int, config_backup_id: int | None) -> None:
    """Point a capture host at the config backup taken on its session
    (``None``: none)."""
    await _write("UPDATE state_capture_hosts SET config_backup_id = ? WHERE id = ?", (config_backup_id, row_id))


async def touch_state_capture(capture_id: int) -> None:
    """Say the capture's server is still working on it."""
    await _write("UPDATE state_captures SET updated_at = datetime('now') WHERE id = ?", (capture_id,))


async def finish_state_capture_host(row_id: int, status: str, error: str, summary: dict, state: dict) -> None:
    """Store what a host held: ``status`` ``success``, ``partial`` or ``failed``."""
    await _write(
        "UPDATE state_capture_hosts SET status = ?, error = ?, summary_json = ?, state_json = ?, "
        "finished_at = datetime('now') WHERE id = ?",
        (status, error, json.dumps(summary), json.dumps(state), row_id),
    )


async def finish_state_capture(capture_id: int) -> str:
    """Close a capture from its hosts' results, as ``finish_command_run``."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE state_capture_hosts SET status = 'failed', error = 'The capture ended before this device was read', "
            "finished_at = datetime('now') WHERE capture_id = ? AND status = 'queued'",
            (capture_id,),
        )
        cursor = await db.execute("SELECT DISTINCT status FROM state_capture_hosts WHERE capture_id = ?", (capture_id,))
        found = {row["status"] for row in rows_to_list(await cursor.fetchall())}
        if not found & {"success", "partial"}:
            status = "failed"
        else:
            status = "partial" if found & {"failed", "partial"} else "success"
        await db.execute(
            "UPDATE state_captures SET status = ?, updated_at = datetime('now'), finished_at = datetime('now') "
            "WHERE id = ?",
            (status, capture_id),
        )
        await db.commit()
        return status
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def count_active_state_captures() -> int:
    """Captures on demand being taken now, on any server of this database."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT COUNT(*) AS n FROM state_captures r WHERE r.status = 'running' AND r.deployment_id IS NULL "
            "AND r.upgrade_device_id IS NULL "
            f"AND NOT {_STALE}"  # nosec B608 - fixed condition
        )
        return int((await cursor.fetchone())["n"])
    finally:
        await db.close()


async def _captures(
    where: str,
    params: tuple,
    group_ids: Iterable[int] | None,
    deployments_of: str | None,
    *,
    limit: int = 1,
    offset: int = 0,
) -> list[dict]:
    readable, readable_params = _readable(group_ids)
    if deployments_of is not None:
        where = f"({where}) AND (r.deployment_id IS NULL OR (d.created_by <> '' AND d.created_by = ?))"
        params = (*params, deployments_of)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT r.id, r.name, r.group_id, g.name AS group_name, r.deployment_id, d.name AS deployment_name,
                       r.phase, r.created_by, r.created_at, r.finished_at, {_STATUS} AS status,
                       c.hosts_total, c.hosts_ok, c.hosts_partial, c.hosts_failed, c.hosts_skipped
                  FROM state_captures r
                  JOIN (SELECT rh.capture_id, COUNT(*) AS hosts_total,
                               SUM(CASE WHEN rh.status = 'success' THEN 1 ELSE 0 END) AS hosts_ok,
                               SUM(CASE WHEN rh.status = 'partial' THEN 1 ELSE 0 END) AS hosts_partial,
                               SUM(CASE WHEN rh.status = 'failed' THEN 1 ELSE 0 END) AS hosts_failed,
                               SUM(CASE WHEN rh.status = 'skipped' THEN 1 ELSE 0 END) AS hosts_skipped
                          FROM state_capture_hosts rh WHERE {readable} GROUP BY rh.capture_id) c
                    ON c.capture_id = r.id
                  LEFT JOIN inventory_groups g ON g.id = r.group_id
                  LEFT JOIN deployments d ON d.id = r.deployment_id
                 WHERE {where}
                 ORDER BY r.id DESC LIMIT ? OFFSET ?""",  # nosec B608 - fixed fragments, values bound
            (*readable_params, *params, limit, offset),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_state_captures(
    *, group_ids: Iterable[int] | None = None, deployments_of: str | None = None, limit: int = 50, offset: int = 0
) -> list[dict]:
    """The captures with a readable host, newest first. An upgrade device's
    are reached from its campaign."""
    return await _captures("r.upgrade_device_id IS NULL", (), group_ids, deployments_of, limit=limit, offset=offset)


async def get_state_capture(
    capture_id: int, *, group_ids: Iterable[int] | None = None, deployments_of: str | None = None
) -> dict | None:
    """One capture with its readable ``hosts``, each with its ``areas``
    (the state without its items), or ``None``. An upgrade device's capture
    is ``None`` here: it is reached from its campaign
    (``get_upgrade_state_captures``)."""
    found = await _captures("r.id = ? AND r.upgrade_device_id IS NULL", (capture_id,), group_ids, deployments_of)
    if not found:
        return None
    readable, params = _readable(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT rh.id, rh.host_id, rh.hostname, rh.ip_address, rh.device_type, {_HOST_STATUS} AS status,
                       rh.error, rh.finished_at, rh.summary_json
                  FROM state_capture_hosts rh JOIN state_captures r ON r.id = rh.capture_id
                 WHERE rh.capture_id = ? AND {readable} ORDER BY rh.hostname, rh.id""",  # nosec B608 - fixed fragments, values bound
            (capture_id, *params),
        )
        hosts = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {**found[0], "hosts": [{**h, "areas": json.loads(h.pop("summary_json") or "{}")} for h in hosts]}


async def get_state_capture_states(
    capture_id: int, *, group_ids: Iterable[int] | None = None, include_address_only: bool = False
) -> list[dict]:
    """The readable inventory hosts of a capture with their whole ``state``
    (empty for a host that was not read), by name. Callers that key rows by
    ``host_id`` keep the default; an upgrade capture of a device added by
    address only has ``host_id`` ``None`` and is read with
    ``include_address_only=True`` (only for an unscoped read: a scoped one
    cannot place such a host in a group)."""
    readable, params = _readable(group_ids)
    linked = "1 = 1" if include_address_only and group_ids is None else "rh.host_id IS NOT NULL"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT rh.host_id, rh.hostname, rh.status, rh.error, rh.config_backup_id, rh.state_json FROM state_capture_hosts rh
                 WHERE rh.capture_id = ? AND {linked} AND {readable}
                 ORDER BY rh.hostname, rh.id""",  # nosec B608 - fixed fragments, values bound
            (capture_id, *params),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return [{**row, "state": json.loads(row.pop("state_json") or "{}")} for row in rows]


async def get_deployment_state_captures(deployment_id: int) -> tuple[dict | None, dict | None]:
    """The captures of a deployment's latest run: the newest one before it,
    and the one after it when it was taken since. The caller has checked the
    deployment."""
    before = await _captures("r.deployment_id = ? AND r.phase = 'before'", (deployment_id,), None, None)
    if not before:
        return None, None
    after = await _captures(
        "r.deployment_id = ? AND r.phase = 'after' AND r.id > ?", (deployment_id, before[0]["id"]), None, None
    )
    return before[0], (after[0] if after else None)


async def get_upgrade_state_captures(upgrade_device_id: int) -> tuple[dict | None, dict | None]:
    """The newest capture ``before`` an upgrade device's reload, and the one
    ``after`` it when it was taken since (a device activated again has a new
    pair). The caller has checked the campaign."""
    before = await _captures("r.upgrade_device_id = ? AND r.phase = 'before'", (upgrade_device_id,), None, None)
    if not before:
        return None, None
    after = await _captures(
        "r.upgrade_device_id = ? AND r.phase = 'after' AND r.id > ?", (upgrade_device_id, before[0]["id"]), None, None
    )
    return before[0], (after[0] if after else None)


async def get_upgrade_before_state(upgrade_device_id: int) -> dict | None:
    """The whole state stored ``before`` an upgrade device's newest reload,
    also for a device added by address only; ``None`` when there is none or
    it was not read. The caller has checked the campaign."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT rh.status, rh.state_json FROM state_capture_hosts rh
                 JOIN state_captures r ON r.id = rh.capture_id
                WHERE r.upgrade_device_id = ? AND r.phase = 'before'
                ORDER BY r.id DESC, rh.id DESC LIMIT 1""",
            (upgrade_device_id,),
        )
        row = await cursor.fetchone()
    finally:
        await db.close()
    if not row or dict(row)["status"] == "failed":
        return None
    return json.loads(dict(row)["state_json"] or "{}") or None


async def delete_upgrade_state_capture(capture_id: int, upgrade_device_id: int) -> int:
    """Delete one capture of an upgrade device (its hosts go with it), as a
    later read of the same state replaces it. A capture of anything else is
    left alone. Returns how many."""
    return await _write(
        "DELETE FROM state_captures WHERE id = ? AND upgrade_device_id = ?", (capture_id, upgrade_device_id)
    )


async def delete_expired_state_captures(retention_days: int) -> int:
    """Delete the captures on demand older than ``retention_days``. Returns
    how many; a deployment's stay with it and an upgrade device's with the
    device."""
    return await _write(
        "DELETE FROM state_captures WHERE deployment_id IS NULL AND upgrade_device_id IS NULL AND created_at < datetime('now', ?)",
        (f"-{max(1, int(retention_days))} days",),
    )
