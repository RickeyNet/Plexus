"""Remote polling agents: storage only (the assignment rules and the offline
check are ``netcontrol.remote_pollers``, the API
``netcontrol.routes.remote_pollers``, the agent ``netcontrol.remote_poller``).

Tables (migration 0166):

- ``remote_pollers``: one row per poller. ``token_hash`` is the SHA-256 of
  its token (the token itself is shown once and never stored);
  ``token_prefix`` the first characters, to tell tokens apart. The
  check-in columns (``last_seen_at``, ``agent_version``, ``last_address``,
  ``last_counts`` JSON, ``last_error``) are written by every authenticated
  request of the poller. ``poll_now_host_ids`` (JSON list) holds the hosts a
  manual poll asked it to poll; the next ``work`` answer hands them out and
  empties it. Migration 0170 adds ``failover_policy`` (``central``,
  ``poller`` or ``none``), ``backup_poller_id`` and ``returned_at`` (the
  first check-in after the poller was offline).
- ``group_poller_assignments``: an inventory group polled by a poller.
- ``host_poller_assignments``: a host's own choice; ``poller_id`` NULL is
  "central" over its group's poller.

Times are ``TIMESTAMPTZ``; rows hand them out as ISO 8601 UTC text and as
epoch seconds (``*_epoch``) for the offline check.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.path_tests import utc_text

__all__ = [
    "create_remote_poller",
    "delete_remote_poller",
    "get_poller_assignment_rows",
    "get_remote_poller",
    "get_remote_poller_by_token_hash",
    "list_remote_pollers",
    "record_remote_poller_check_in",
    "remote_poller_name_taken",
    "set_group_poller",
    "set_host_poller",
    "set_remote_poller_token",
    "take_remote_poller_poll_now",
    "queue_remote_poller_poll_now",
    "update_remote_poller",
]

_COLUMNS = """
    p.id, p.name, p.description, p.token_hash, p.token_prefix, p.enabled, p.created_by,
    p.created_at, p.token_rotated_at, p.last_seen_at, p.agent_version, p.last_address,
    p.last_counts, p.last_error, p.poll_now_host_ids, p.failover_policy, p.backup_poller_id,
    p.job_peer, p.job_generation, p.job_groups, p.job_secrets, p.job_contract,
    (p.job_seen > NOW() - INTERVAL '15 seconds') AS job_fresh,
    EXTRACT(EPOCH FROM p.created_at) AS created_epoch,
    EXTRACT(EPOCH FROM p.last_seen_at) AS last_seen_epoch,
    EXTRACT(EPOCH FROM p.returned_at) AS returned_epoch
"""
# A check-in that ends a gap longer than the offline threshold (or the first
# one of a poller created longer ago than that): the poller returns.
_GAP_SQL = "NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))"
_RETURNED_SQL = (
    f"returned_at = CASE WHEN (last_seen_at IS NULL AND created_at < {_GAP_SQL}) "
    f"OR last_seen_at < {_GAP_SQL} THEN NOW() ELSE returned_at END"
)


def _failover_columns(row: dict) -> None:
    """``failover_policy`` (``central`` when unset), ``backup_poller_id``
    (int or None) and ``returned_epoch`` (float or None), in place."""
    row["failover_policy"] = str(row.get("failover_policy") or "central")
    backup = row.get("backup_poller_id")
    row["backup_poller_id"] = int(backup) if backup is not None else None
    returned = row.get("returned_epoch")
    row["returned_epoch"] = float(returned) if returned is not None else None


def _loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _poller_row(row: dict) -> dict:
    for column in ("created_at", "token_rotated_at", "last_seen_at"):
        row[column] = utc_text(row.get(column))
    for column in ("created_epoch", "last_seen_epoch"):
        row[column] = float(row[column]) if row.get(column) is not None else None
    row["enabled"] = bool(row.get("enabled"))
    counts = _loads(row.get("last_counts"), {})
    row["last_counts"] = counts if isinstance(counts, dict) else {}
    pending = _loads(row.get("poll_now_host_ids"), [])
    row["poll_now_host_ids"] = [int(h) for h in pending if isinstance(h, int)] if isinstance(pending, list) else []
    _failover_columns(row)
    return row


async def list_remote_pollers() -> list[dict]:
    """Every poller (token hash included: callers strip it before answering)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_COLUMNS} FROM remote_pollers p ORDER BY LOWER(p.name), p.id")  # nosec B608 - fixed columns
        return [_poller_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_remote_poller(poller_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_COLUMNS} FROM remote_pollers p WHERE p.id = ?", (int(poller_id),))  # nosec B608 - fixed columns
        row = await cursor.fetchone()
        return _poller_row(dict(row)) if row else None
    finally:
        await db.close()


async def get_remote_poller_by_token_hash(token_hash: str) -> dict | None:
    """The poller whose token has this SHA-256, or None."""
    if not token_hash:
        return None
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_COLUMNS} FROM remote_pollers p WHERE p.token_hash = ?", (token_hash,))  # nosec B608 - fixed columns
        row = await cursor.fetchone()
        return _poller_row(dict(row)) if row else None
    finally:
        await db.close()


async def remote_poller_name_taken(name: str, exclude_id: int | None = None) -> bool:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT id FROM remote_pollers WHERE LOWER(name) = LOWER(?) AND id <> ?",
            (name, int(exclude_id or 0)),
        )
        return (await cursor.fetchone()) is not None
    finally:
        await db.close()


async def create_remote_poller(
    name: str,
    description: str,
    token_hash: str,
    token_prefix: str,
    created_by: str = "",
    *,
    failover_policy: str = "central",
    backup_poller_id: int | None = None,
) -> int:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO remote_pollers
                   (name, description, token_hash, token_prefix, created_by, failover_policy, backup_poller_id)
               VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id""",
            (name, description, token_hash, token_prefix, created_by, failover_policy, backup_poller_id),
        )
        await db.commit()
        return int(cursor.lastrowid)
    finally:
        await db.close()


async def update_remote_poller(
    poller_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
    enabled: bool | None = None,
    failover: tuple[str, int | None] | None = None,
) -> None:
    """Change the given fields; ``failover`` is ``(policy, backup poller id
    or None)``, both written."""
    sets: list[str] = []
    params: list[Any] = []
    if name is not None:
        sets.append("name = ?")
        params.append(name)
    if description is not None:
        sets.append("description = ?")
        params.append(description)
    if enabled is not None:
        sets.append("enabled = ?")
        params.append(1 if enabled else 0)
        if not enabled:
            sets.extend(["job_peer = ''", "job_generation = job_generation + 1", "job_seen = NULL",
                         "job_groups = '[]'", "job_secrets = '[]'", "job_contract = ''"])
    if failover is not None:
        sets.extend(["failover_policy = ?", "backup_poller_id = ?"])
        params.extend([failover[0], failover[1]])
    if not sets:
        return
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE remote_pollers SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*params, int(poller_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def set_remote_poller_token(poller_id: int, token_hash: str, token_prefix: str) -> None:
    """Replace the poller's token (the old one stops working at once)."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """UPDATE remote_pollers SET token_hash = ?, token_prefix = ?, token_rotated_at = NOW(),
               job_peer = '', job_generation = job_generation + 1, job_seen = NULL,
               job_groups = '[]', job_secrets = '[]', job_contract = '' WHERE id = ?""",
            (token_hash, token_prefix, int(poller_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def delete_remote_poller(poller_id: int) -> bool:
    """Delete the poller and its assignments; False when it did not exist.
    The pollers it was the backup of fail over to central again, and the
    probes and path tests it ran run from central."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE remote_pollers SET failover_policy = 'central', backup_poller_id = NULL WHERE backup_poller_id = ?",
            (int(poller_id),),
        )
        # Its probes and path tests run from central again.
        await db.execute("UPDATE synthetic_probes SET poller_id = NULL WHERE poller_id = ?", (int(poller_id),))
        await db.execute("UPDATE path_tests SET poller_id = NULL WHERE poller_id = ?", (int(poller_id),))
        cursor = await db.execute("DELETE FROM remote_pollers WHERE id = ?", (int(poller_id),))
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def record_remote_poller_check_in(
    poller_id: int,
    *,
    address: str,
    agent_version: str | None = None,
    counts: dict | None = None,
    error: str | None = None,
    offline_after: float | None = None,
) -> None:
    """A request of the poller came in: its last-seen time and address, and
    what the agent reported (left as they are when not given). With
    ``offline_after`` (seconds), a check-in after a longer gap sets
    ``returned_at`` (the failover hand-back waits from there)."""
    sets = ["last_seen_at = NOW()", "last_address = ?"]
    params: list[Any] = [address]
    if offline_after is not None:
        sets.append(_RETURNED_SQL)
        params.extend([float(offline_after), float(offline_after)])
    if agent_version is not None:
        sets.append("agent_version = ?")
        params.append(agent_version)
    if counts is not None:
        sets.append("last_counts = ?")
        params.append(json.dumps(counts, sort_keys=True))
    if error is not None:
        sets.append("last_error = ?")
        params.append(error)
    db = await _dbcore.get_db()
    try:
        await db.execute(
            f"UPDATE remote_pollers SET {', '.join(sets)} WHERE id = ?",  # nosec B608 - fixed column names
            (*params, int(poller_id)),
        )
        await db.commit()
    finally:
        await db.close()


async def queue_remote_poller_poll_now(poller_id: int, host_ids: Iterable[int], limit: int) -> None:
    """Add hosts to the poller's poll-now list (at most ``limit`` kept)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT poll_now_host_ids FROM remote_pollers WHERE id = ?", (int(poller_id),))
        row = await cursor.fetchone()
        if not row:
            return
        current = _loads(dict(row).get("poll_now_host_ids"), [])
        merged = sorted({*(int(h) for h in current if isinstance(h, int)), *(int(h) for h in host_ids)})[:limit]
        await db.execute(
            "UPDATE remote_pollers SET poll_now_host_ids = ? WHERE id = ?", (json.dumps(merged), int(poller_id))
        )
        await db.commit()
    finally:
        await db.close()


async def take_remote_poller_poll_now(poller_id: int) -> list[int]:
    """The poller's poll-now list, emptied."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT poll_now_host_ids FROM remote_pollers WHERE id = ? FOR UPDATE", (int(poller_id),)
        )
        row = await cursor.fetchone()
        taken = _loads(dict(row).get("poll_now_host_ids"), []) if row else []
        if taken:
            await db.execute("UPDATE remote_pollers SET poll_now_host_ids = '[]' WHERE id = ?", (int(poller_id),))
        await db.commit()
        return [int(h) for h in taken if isinstance(h, int)] if isinstance(taken, list) else []
    finally:
        await db.close()


async def get_poller_assignment_rows(*, for_jobs: bool = False) -> tuple[dict[int, int], dict[int, int | None], dict[int, dict]]:
    """``(group -> poller, host -> poller or None (central), poller id ->
    {id, name, enabled, last_seen_epoch, created_epoch, returned_epoch,
    failover_policy, backup_poller_id})`` in three reads. Jobs take the
    separate job policy and heartbeat instead of monitoring failover."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT group_id, poller_id FROM group_poller_assignments")
        groups = {int(r["group_id"]): int(r["poller_id"]) for r in rows_to_list(await cursor.fetchall())}
        cursor = await db.execute("SELECT host_id, poller_id FROM host_poller_assignments")
        hosts = {
            int(r["host_id"]): (int(r["poller_id"]) if r["poller_id"] is not None else None)
            for r in rows_to_list(await cursor.fetchall())
        }
        if for_jobs:
            cursor = await db.execute("""SELECT id,name,enabled,job_peer,job_generation,job_groups,
                    job_secrets,job_contract,(job_seen > NOW() - INTERVAL '15 seconds') AS job_fresh
                    FROM remote_pollers""")
            return groups, hosts, {r["id"]: dict(r) for r in await cursor.fetchall()}
        cursor = await db.execute(
            """SELECT id, name, enabled, failover_policy, backup_poller_id,
                      EXTRACT(EPOCH FROM last_seen_at) AS last_seen_epoch,
                      EXTRACT(EPOCH FROM created_at) AS created_epoch,
                      EXTRACT(EPOCH FROM returned_at) AS returned_epoch
               FROM remote_pollers"""
        )
        pollers: dict[int, dict] = {}
        for r in rows_to_list(await cursor.fetchall()):
            poller = {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "enabled": bool(r["enabled"]),
                "last_seen_epoch": float(r["last_seen_epoch"]) if r["last_seen_epoch"] is not None else None,
                "created_epoch": float(r["created_epoch"]) if r["created_epoch"] is not None else None,
                "failover_policy": r["failover_policy"],
                "backup_poller_id": r["backup_poller_id"],
                "returned_epoch": r["returned_epoch"],
            }
            _failover_columns(poller)
            pollers[poller["id"]] = poller
        return groups, hosts, pollers
    finally:
        await db.close()


async def set_group_poller(group_id: int, poller_id: int | None) -> None:
    """The group's poller (None: central)."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM group_poller_assignments WHERE group_id = ?", (int(group_id),))
        if poller_id is not None:
            await db.execute(
                "INSERT INTO group_poller_assignments (group_id, poller_id) VALUES (?, ?)",
                (int(group_id), int(poller_id)),
            )
        await db.commit()
    finally:
        await db.close()


async def set_host_poller(host_id: int, mode: str, poller_id: int | None = None) -> None:
    """The host's own choice: ``inherit`` (its group's: no row),
    ``central`` (a row with no poller) or ``poller`` (``poller_id``)."""
    db = await _dbcore.get_db()
    try:
        await db.execute("DELETE FROM host_poller_assignments WHERE host_id = ?", (int(host_id),))
        if mode != "inherit":
            await db.execute(
                "INSERT INTO host_poller_assignments (host_id, poller_id) VALUES (?, ?)",
                (int(host_id), int(poller_id) if mode == "poller" and poller_id is not None else None),
            )
        await db.commit()
    finally:
        await db.close()
