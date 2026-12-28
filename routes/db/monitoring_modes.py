"""Monitoring modes of inventory groups and hosts, and the host's topology
source link: storage only (the rules are ``netcontrol.monitoring_mode``, the
reads that join them to the topology entity states
``netcontrol.monitored_hosts``).

Columns (migration 0167): ``inventory_groups.monitoring_mode`` (``full`` by
default), ``hosts.monitoring_mode`` (NULL inherits the group's) and
``hosts.source_provider`` / ``source_org_ref`` / ``source_device_id``.

The SQL fragments below are shared by the reads that leave out the hosts
that are not polled (``routes.db.monitoring``, ``routes.db.metrics``): each
expects the host table aliased ``h`` and needs no join of its own.

A host of a kind that a standing choice covers (``monitoring_kind_rules``,
``routes.db.monitoring_kinds``) is ``off`` whatever its own or its group's
mode says; neither is rewritten, so turning the choice off brings them back.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.alert_changes import mark_closed_since
from routes.db.inventory import group_ids_condition
from routes.db.monitoring_kinds import KIND_OFF_SQL, kind_match_sql

__all__ = [
    "EFFECTIVE_MODE_SQL",
    "KIND_RULE_CONDITIONS",
    "MONITORED_BY_SQL",
    "MONITORING_OFF_RESOLVED_BY",
    "POLLED_HOST_SQL",
    "close_host_off_poll_alerts",
    "close_kind_off_alerts",
    "count_monitoring_kind_hosts",
    "create_monitoring_kind_rule",
    "delete_monitoring_kind_rule",
    "get_monitoring_kind_values",
    "get_monitoring_mode_changes",
    "get_monitoring_mode_hosts",
    "list_monitoring_kind_rules",
    "set_group_monitoring_mode",
    "set_host_source_link",
    "set_hosts_monitoring_mode",
    "set_monitoring_kind_rule_enabled",
    "undo_monitoring_mode_change",
]

# What can name a kind of device; each is a column of ``hosts``.
KIND_RULE_CONDITIONS = ("device_type", "device_category", "model")

# The effective mode of host ``h``: off when a standing choice covers its
# kind, else its own, else its group's, else full.
EFFECTIVE_MODE_SQL = (
    f"CASE WHEN {KIND_OFF_SQL} THEN 'off' ELSE "
    "COALESCE(h.monitoring_mode, (SELECT mm_g.monitoring_mode FROM inventory_groups mm_g "
    "WHERE mm_g.id = h.group_id), 'full') END"
)
# Host ``h`` is polled (full or ping): the hosts inventory availability, SLA
# and the down evaluation cover.
POLLED_HOST_SQL = f"{EFFECTIVE_MODE_SQL} IN ('full', 'ping')"
# The enabled remote poller that polls host ``h`` (its own choice, which may
# be central, else its group's), or NULL; ``netcontrol.remote_pollers.effective_pollers``.
_REMOTE_POLLER_SQL = (
    "(SELECT mm_p.id FROM remote_pollers mm_p WHERE mm_p.enabled <> 0 AND mm_p.id = "
    "CASE WHEN EXISTS (SELECT 1 FROM host_poller_assignments mm_h WHERE mm_h.host_id = h.id) "
    "THEN (SELECT mm_h.poller_id FROM host_poller_assignments mm_h WHERE mm_h.host_id = h.id) "
    "ELSE (SELECT mm_a.poller_id FROM group_poller_assignments mm_a WHERE mm_a.group_id = h.group_id) END)"
)
# What monitors host ``h`` (``netcontrol.monitoring_mode.monitored_by``).
MONITORED_BY_SQL = (
    f"CASE WHEN {EFFECTIVE_MODE_SQL} = 'off' THEN 'off' "
    f"WHEN {EFFECTIVE_MODE_SQL} = 'source' THEN 'source' "
    f"WHEN {_REMOTE_POLLER_SQL} IS NOT NULL THEN 'remote' "
    f"WHEN {EFFECTIVE_MODE_SQL} = 'ping' THEN 'ping' ELSE 'poll' END"
)


# Who resolved a poll alert of a host that was set to off.
MONITORING_OFF_RESOLVED_BY = "auto-resolved (monitoring off)"
# The alerts polling a device raises, which nothing clears once it is not
# polled. Alerts from syslog, traps, security events and vendor feeds stay.
_POLL_ALERT_TYPES = (
    "threshold",
    "status",
    "event",
    "rate_of_change",
    "no_data",
    "baseline_deviation",
    "churn",
    "running_check",
    "sla_breach",
)
# Metrics of an integration start with its name: its collection raised them.
_INTEGRATION_METRIC_PREFIXES = ("meraki ", "cato ", "aws ", "azure ", "topology ")
# The keys of the DHCP pool alerts a device's own poll raises; those of a
# DHCP server or a vendor feed share the type and stay.
_POLLED_DHCP_POOL_KEYS = "dhcp_pool:host:%"
# Ids per statement, under the driver's limit of bound values.
_IDS_PER_STATEMENT = 10_000
# How many changes are kept for undo; older ones are dropped.
_CHANGES_KEPT = 50
# Host ``h`` still has the mode change ``m`` gave it and no later change that
# is not undone holds it: undoing ``m`` (row ``c``) would overwrite nothing
# chosen since.
_UNDOABLE_SQL = (
    "COALESCE(h.monitoring_mode, '') = COALESCE(m.mode, '') AND NOT EXISTS "
    "(SELECT 1 FROM monitoring_mode_change_hosts later "
    "WHERE later.host_id = c.host_id AND later.change_id > c.change_id)"
)


async def _close_off_poll_alerts(db, host_condition: str, params: Iterable[int]) -> int:
    """Resolve the unresolved poll alerts of the hosts ``h`` matching
    ``host_condition`` that are effectively off, on the caller's transaction.
    No recovery notice. Returns how many were closed."""
    params = tuple(params)
    types = ", ".join("?" for _ in _POLL_ALERT_TYPES)
    not_integration = " AND ".join("metric NOT LIKE ?" for _ in _INTEGRATION_METRIC_PREFIXES)
    # An open alert is acknowledged by Plexus; one an operator acknowledged
    # keeps their name.
    off_alerts = f"""subject_kind = '' AND (alert_type IN ({types}) OR dedup_key LIKE ?)
              AND {not_integration}
              AND host_id IN (SELECT h.id FROM hosts h
                              WHERE {host_condition} AND {EFFECTIVE_MODE_SQL} = 'off')"""  # noqa: S608 - fixed fragments, placeholders only
    off_params = (
        *_POLL_ALERT_TYPES,
        _POLLED_DHCP_POOL_KEYS,
        *(f"{prefix}%" for prefix in _INTEGRATION_METRIC_PREFIXES),
        *params,
    )
    # Those already resolved are not written below: an undo must leave them so.
    await mark_closed_since(db, off_alerts, off_params)
    cursor = await db.execute(
        f"""UPDATE monitoring_alerts
            SET acknowledged_by = CASE WHEN acknowledged = 0 THEN ? ELSE acknowledged_by END,
                acknowledged_at = CASE WHEN acknowledged = 0 THEN datetime('now') ELSE acknowledged_at END,
                acknowledged = 1, state = 'resolved', ack_expires_at = NULL,
                resolved_at = datetime('now'), resolved_by = ?, cleared_at = datetime('now')
            WHERE state <> 'resolved' AND {off_alerts}""",  # noqa: S608 - as above
        (MONITORING_OFF_RESOLVED_BY, MONITORING_OFF_RESOLVED_BY, *off_params),
    )
    return int(cursor.rowcount or 0)


async def close_host_off_poll_alerts(host_id: int) -> bool:
    """Whether the host is off now; if so, its unresolved poll alerts are
    resolved, with no recovery notice. For a poll result that arrives after
    the host was set to off. A mode change still being saved is waited for."""
    host_id = int(host_id)
    db = await _dbcore.get_db()
    try:
        off = False
        async with db.atomic():
            # The rows a mode change writes, locked before the mode is read.
            await db.execute(
                "SELECT id FROM inventory_groups WHERE id = (SELECT group_id FROM hosts WHERE id = ?) FOR SHARE",
                (host_id,),
            )
            await db.execute("SELECT id FROM hosts WHERE id = ? FOR SHARE", (host_id,))
            cursor = await db.execute(
                f"SELECT 1 FROM hosts h WHERE h.id = ? AND {EFFECTIVE_MODE_SQL} = 'off'",  # noqa: S608 - fixed fragments
                (host_id,),
            )
            if await cursor.fetchone():
                off = True
                await _close_off_poll_alerts(db, "h.id = ?", (host_id,))
        await db.commit()
        return off
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_group_monitoring_mode(group_id: int, mode: str) -> None:
    """Set the monitoring mode of a group's hosts (those with none of their
    own). If that turns them off, their unresolved poll alerts are resolved in
    the same transaction, with no recovery notice."""
    db = await _dbcore.get_db()
    try:
        await db.execute("UPDATE inventory_groups SET monitoring_mode = ? WHERE id = ?", (mode, int(group_id)))
        await _close_off_poll_alerts(db, "h.group_id = ?", (int(group_id),))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_hosts_monitoring_mode(
    host_ids: Iterable[int], mode: str | None, *, record_by: str | None = None
) -> tuple[int, int, int | None]:
    """Set the hosts' own monitoring mode (None: their group's). Of those that
    are now off, the unresolved poll alerts are resolved in the same
    transaction, with no recovery notice. With ``record_by`` the hosts whose
    mode differs are recorded with the one they had, also in that transaction,
    for ``undo_monitoring_mode_change``. Returns how many hosts were written
    (unknown ids are skipped), how many alerts were closed and the id of the
    recorded change (None when nothing was recorded)."""
    ids = sorted({int(h) for h in host_ids})
    if not ids:
        return 0, 0, None
    db = await _dbcore.get_db()
    try:
        # atomic: the row locks of the record need an open transaction.
        async with db.atomic():
            change_id = None if record_by is None else await _record_mode_change(db, ids, mode, record_by)
            updated, closed = await _write_host_modes(db, ids, mode)
        await db.commit()
        return updated, closed, change_id
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def _write_host_modes(db, ids: list[int], mode: str | None) -> tuple[int, int]:
    """``set_hosts_monitoring_mode``'s writes, on the caller's transaction."""
    updated = closed = 0
    for start in range(0, len(ids), _IDS_PER_STATEMENT):
        chunk = ids[start : start + _IDS_PER_STATEMENT]
        marks = ", ".join("?" for _ in chunk)
        cursor = await db.execute(
            f"UPDATE hosts SET monitoring_mode = ? WHERE id IN ({marks})",  # noqa: S608 - placeholders only
            (mode, *chunk),
        )
        updated += int(cursor.rowcount or 0)
        closed += await _close_off_poll_alerts(db, f"h.id IN ({marks})", chunk)
    return updated, closed


async def _record_mode_change(db, ids: list[int], mode: str | None, created_by: str) -> int | None:
    """Keep the own mode of the hosts of ``ids`` that ``mode`` will change."""
    chunks = [ids[start : start + _IDS_PER_STATEMENT] for start in range(0, len(ids), _IDS_PER_STATEMENT)]
    # Locked first, so change ids follow the order the hosts are written in.
    for chunk in chunks:
        marks = ", ".join("?" for _ in chunk)
        await db.execute(f"SELECT id FROM hosts WHERE id IN ({marks}) ORDER BY id FOR UPDATE", tuple(chunk))  # noqa: S608
    cursor = await db.execute(
        "INSERT INTO monitoring_mode_changes (mode, created_by) VALUES (?, ?) RETURNING id", (mode, created_by)
    )
    change_id = int((await cursor.fetchone())["id"])
    recorded = 0
    for chunk in chunks:
        marks = ", ".join("?" for _ in chunk)
        cursor = await db.execute(
            f"""INSERT INTO monitoring_mode_change_hosts (change_id, host_id, previous_mode)
                SELECT CAST(? AS INTEGER), id, monitoring_mode FROM hosts
                WHERE id IN ({marks}) AND monitoring_mode IS DISTINCT FROM ?""",  # noqa: S608 - placeholders only
            (change_id, *chunk, mode),
        )
        recorded += int(cursor.rowcount or 0)
    if not recorded:
        await db.execute("DELETE FROM monitoring_mode_changes WHERE id = ?", (change_id,))
        return None
    # An undo locks its change, then its hosts; the hosts are already locked
    # here. So a change that an undo holds is skipped, never waited for: waiting
    # would deadlock. The next recorded change drops it if it is still there.
    await db.execute(
        "DELETE FROM monitoring_mode_changes WHERE id IN "
        "(SELECT id FROM monitoring_mode_changes WHERE id NOT IN "
        "(SELECT id FROM monitoring_mode_changes ORDER BY id DESC LIMIT ?) "
        "FOR UPDATE SKIP LOCKED)",
        (_CHANGES_KEPT,),
    )
    return change_id


async def get_monitoring_mode_changes(can_write: Callable[[int | None], bool]) -> list[dict]:
    """The recorded changes that can still be undone by a caller who may write
    the groups ``can_write`` accepts, newest first. Each has ``id``, ``mode``,
    ``created_by``, ``created_at`` and, of its hosts not yet undone:
    ``devices`` (an undo would change them), ``skipped`` (the caller may not)
    and ``changed_since`` (their mode was changed again)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT t.id, t.mode, t.created_by, t.created_at, t.group_id, t.undoable, COUNT(*) AS n
                FROM (SELECT m.id, m.mode, m.created_by, m.created_at, h.group_id,
                             CASE WHEN {_UNDOABLE_SQL} THEN 1 ELSE 0 END AS undoable
                      FROM monitoring_mode_changes m
                      JOIN monitoring_mode_change_hosts c ON c.change_id = m.id
                      JOIN hosts h ON h.id = c.host_id) AS t
                GROUP BY t.id, t.mode, t.created_by, t.created_at, t.group_id, t.undoable
                ORDER BY t.id DESC"""  # noqa: S608 - fixed fragments only
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    changes: dict[int, dict] = {}
    for row in rows:
        change = changes.setdefault(
            row["id"],
            {
                **{key: row[key] for key in ("id", "mode", "created_by", "created_at")},
                "devices": 0,
                "skipped": 0,
                "changed_since": 0,
            },
        )
        if not can_write(row["group_id"]):
            change["skipped"] += int(row["n"])
        else:
            change["devices" if row["undoable"] else "changed_since"] += int(row["n"])
    return [c for c in changes.values() if c["devices"]]


async def undo_monitoring_mode_change(change_id: int, can_write: Callable[[int | None], bool]) -> dict | None:
    """Give each host of a recorded change the own mode it had before, in one
    transaction. Hosts in groups ``can_write`` rejects, and hosts whose mode
    was changed again since, are left and counted (``skipped``,
    ``changed_since``); their record is kept. Poll alerts of hosts now off are
    resolved. Returns those counts with ``restored`` and ``alerts_closed``, or
    None when there is no such change with a host the caller may write."""
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            result = await _undo_mode_change(db, int(change_id), can_write)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def _undo_mode_change(db, change_id: int, can_write: Callable[[int | None], bool]) -> dict | None:
    """``undo_monitoring_mode_change``'s reads and writes, inside its transaction."""
    # A second undo of the same change waits here, then finds no rows. Locked
    # before the hosts: a bulk change, which locks hosts first, never waits for
    # this row (its pruning delete in _record_mode_change skips locked ones).
    await db.execute("SELECT id FROM monitoring_mode_changes WHERE id = ? FOR UPDATE", (change_id,))
    cursor = await db.execute(
        f"""SELECT c.host_id, c.previous_mode, h.group_id,
                   CASE WHEN {_UNDOABLE_SQL} THEN 1 ELSE 0 END AS undoable
            FROM monitoring_mode_changes m
            JOIN monitoring_mode_change_hosts c ON c.change_id = m.id
            JOIN hosts h ON h.id = c.host_id
            WHERE m.id = ?
            ORDER BY h.id
            FOR UPDATE OF h""",  # noqa: S608 - fixed fragments, placeholders only
        (change_id,),
    )
    rows = rows_to_list(await cursor.fetchall())
    writable = [r for r in rows if can_write(r["group_id"])]
    if not writable:
        return None
    by_mode: dict[str | None, list[int]] = {}
    for row in writable:
        if row["undoable"]:
            by_mode.setdefault(row["previous_mode"], []).append(int(row["host_id"]))
    restored = closed = 0
    for previous, ids in by_mode.items():
        updated, resolved = await _write_host_modes(db, ids, previous)
        restored += updated
        closed += resolved
        for start in range(0, len(ids), _IDS_PER_STATEMENT):
            chunk = ids[start : start + _IDS_PER_STATEMENT]
            marks = ", ".join("?" for _ in chunk)
            await db.execute(
                f"DELETE FROM monitoring_mode_change_hosts WHERE change_id = ? AND host_id IN ({marks})",  # noqa: S608
                (change_id, *chunk),
            )
    await db.execute(
        "DELETE FROM monitoring_mode_changes WHERE id = ? AND NOT EXISTS "
        "(SELECT 1 FROM monitoring_mode_change_hosts WHERE change_id = ?)",
        (change_id, change_id),
    )
    return {
        "restored": restored,
        "skipped": len(rows) - len(writable),
        "changed_since": len(writable) - restored,
        "alerts_closed": closed,
    }


async def set_host_source_link(host_id: int, provider: str, org_ref: int | None, device_id: str) -> None:
    """Link a host to the topology source device it is (``""`` / None: no link)."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            "UPDATE hosts SET source_provider = ?, source_org_ref = ?, source_device_id = ? WHERE id = ?",
            (str(provider or ""), org_ref, str(device_id or ""), int(host_id)),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def get_monitoring_mode_hosts(
    *, group_ids: Iterable[int] | None = None, host_ids: Iterable[int] | None = None
) -> list[dict]:
    """Every host (of ``group_ids`` / ``host_ids`` when given) with what its
    monitoring mode needs: ``host_id``, ``hostname``, ``ip_address``,
    ``device_type``, ``group_id``, ``group_name``, ``host_monitoring_mode``,
    ``group_monitoring_mode``, the source link columns and ``remote``
    (whether an enabled remote poller polls it)."""
    clauses: list[str] = []
    params: list = []
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)
    if host_ids is not None:
        ids = sorted({int(h) for h in host_ids})
        if not ids:
            return []
        clauses.append(f"h.id IN ({', '.join('?' for _ in ids)})")
        params.extend(ids)
    where = " AND ".join(clauses) or "1=1"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, h.hostname, h.ip_address, h.device_type, h.group_id,
                       g.name AS group_name, h.address_confirmed,
                       h.monitoring_mode AS host_monitoring_mode,
                       g.monitoring_mode AS group_monitoring_mode,
                       {KIND_OFF_SQL} AS kind_off,
                       h.source_provider, h.source_org_ref, h.source_device_id,
                       {_REMOTE_POLLER_SQL} IS NOT NULL AS remote
                FROM hosts h
                LEFT JOIN inventory_groups g ON g.id = h.group_id
                WHERE {where}
                ORDER BY h.hostname, h.id""",  # noqa: S608 - fixed fragments, placeholders only
            tuple(params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_monitoring_kind_rules(*, group_ids: Iterable[int] | None = None) -> list[dict]:
    """Every standing choice, oldest first, each with ``match_count``: the
    hosts (of ``group_ids`` when given) of its kind, whether it is on or not."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT r.id, r.device_type, r.device_category, r.model, r.enabled,
                       r.created_by, r.created_at,
                       (SELECT COUNT(*) FROM hosts h
                        WHERE {kind_match_sql("r")} AND {scope_sql or "1=1"}) AS match_count
                FROM monitoring_kind_rules r ORDER BY r.id""",  # noqa: S608 - fixed fragments, placeholders only
            tuple(scope_params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def count_monitoring_kind_hosts(conditions: dict[str, str], *, group_ids: Iterable[int] | None = None) -> int:
    """How many hosts (of ``group_ids`` when given) are of the kind the
    conditions name."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT COUNT(*) AS n FROM hosts h,
                       (SELECT CAST(? AS TEXT) AS device_type, CAST(? AS TEXT) AS device_category,
                               CAST(? AS TEXT) AS model) AS r
                WHERE {kind_match_sql("r")} AND {scope_sql or "1=1"}""",  # noqa: S608 - fixed fragments, placeholders only
            (*(conditions.get(c, "") for c in KIND_RULE_CONDITIONS), *scope_params),
        )
        row = await cursor.fetchone()
        return int(row["n"]) if row else 0
    finally:
        await db.close()


async def get_monitoring_kind_values(*, group_ids: Iterable[int] | None = None) -> list[dict]:
    """The distinct ``device_type``, ``device_category`` and ``model``
    combinations of the hosts (of ``group_ids`` when given), each with its
    number of ``hosts``."""
    scope_sql, scope_params = group_ids_condition("h.group_id", group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT h.device_type, COALESCE(h.device_category, '') AS device_category,
                       COALESCE(h.model, '') AS model, COUNT(*) AS hosts
                FROM hosts h WHERE {scope_sql or "1=1"}
                GROUP BY h.device_type, COALESCE(h.device_category, ''), COALESCE(h.model, '')
                ORDER BY 1, 2, 3""",  # noqa: S608 - fixed fragments, placeholders only
            tuple(scope_params),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def create_monitoring_kind_rule(conditions: dict[str, str], created_by: str) -> tuple[int, int]:
    """Save a standing choice (at least one condition), or turn on the one
    with the same conditions. The open poll alerts of the hosts of that kind
    are resolved in the same transaction, with no recovery notice. Returns
    the choice's id and how many alerts were closed."""
    values = [str(conditions.get(c) or "").strip() for c in KIND_RULE_CONDITIONS]
    if not any(values):
        raise ValueError("Choose a device type, a category or a model.")
    same = "device_type = ? AND device_category = ? AND LOWER(model) = LOWER(?)"
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(f"SELECT id FROM monitoring_kind_rules WHERE {same}", tuple(values))  # noqa: S608
        row = await cursor.fetchone()
        if row:
            rule_id = int(row["id"])
            await db.execute("UPDATE monitoring_kind_rules SET enabled = 1 WHERE id = ?", (rule_id,))
        else:
            cursor = await db.execute(
                "INSERT INTO monitoring_kind_rules (device_type, device_category, model, created_by, created_at)"
                " VALUES (?,?,?,?,?)",
                (*values, created_by, datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")),
            )
            rule_id = int(cursor.lastrowid)
        closed = await _close_off_poll_alerts(db, KIND_OFF_SQL, ())
        await db.commit()
        return rule_id, closed
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_monitoring_kind_rule_enabled(rule_id: int, enabled: bool) -> int | None:
    """Turn a standing choice on or off. On, the open poll alerts of its
    hosts are resolved as in ``create_monitoring_kind_rule``. Returns how many
    alerts were closed, or None when there is no such choice."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE monitoring_kind_rules SET enabled = ? WHERE id = ?", (1 if enabled else 0, int(rule_id))
        )
        if not cursor.rowcount:
            await db.rollback()
            return None
        closed = await _close_off_poll_alerts(db, KIND_OFF_SQL, ()) if enabled else 0
        await db.commit()
        return closed
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_monitoring_kind_rule(rule_id: int) -> bool:
    """Delete a standing choice; False when there is no such choice."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM monitoring_kind_rules WHERE id = ?", (int(rule_id),))
        await db.commit()
        return bool(cursor.rowcount)
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def close_kind_off_alerts() -> int:
    """Resolve the open poll alerts of hosts that a standing choice covers:
    a host can come to match after the choice was saved (its type or model
    changed), or a poll under way then can raise one. Returns how many."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("SELECT 1 FROM monitoring_kind_rules WHERE enabled <> 0 LIMIT 1")
        if not await cursor.fetchone():
            return 0
        closed = await _close_off_poll_alerts(db, KIND_OFF_SQL, ())
        await db.commit()
        return closed
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
