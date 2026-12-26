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
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.inventory import group_ids_condition

__all__ = [
    "EFFECTIVE_MODE_SQL",
    "MONITORED_BY_SQL",
    "MONITORING_OFF_RESOLVED_BY",
    "POLLED_HOST_SQL",
    "get_monitoring_mode_hosts",
    "set_group_monitoring_mode",
    "set_host_source_link",
    "set_hosts_monitoring_mode",
]

# The effective mode of host ``h``: its own, else its group's, else full.
EFFECTIVE_MODE_SQL = (
    "COALESCE(h.monitoring_mode, (SELECT mm_g.monitoring_mode FROM inventory_groups mm_g "
    "WHERE mm_g.id = h.group_id), 'full')"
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
# Ids per statement, under the driver's limit of bound values.
_IDS_PER_STATEMENT = 10_000


async def _close_off_poll_alerts(db, host_condition: str, params: Iterable[int]) -> int:
    """Resolve the unresolved poll alerts of the hosts ``h`` matching
    ``host_condition`` that are effectively off, on the caller's transaction.
    No recovery notice. Returns how many were closed."""
    types = ", ".join("?" for _ in _POLL_ALERT_TYPES)
    not_integration = " AND ".join("metric NOT LIKE ?" for _ in _INTEGRATION_METRIC_PREFIXES)
    # An open alert is acknowledged by Plexus; one an operator acknowledged
    # keeps their name.
    cursor = await db.execute(
        f"""UPDATE monitoring_alerts
            SET acknowledged_by = CASE WHEN acknowledged = 0 THEN ? ELSE acknowledged_by END,
                acknowledged_at = CASE WHEN acknowledged = 0 THEN datetime('now') ELSE acknowledged_at END,
                acknowledged = 1, state = 'resolved', ack_expires_at = NULL,
                resolved_at = datetime('now'), resolved_by = ?, cleared_at = datetime('now')
            WHERE state <> 'resolved' AND subject_kind = '' AND alert_type IN ({types})
              AND {not_integration}
              AND host_id IN (SELECT h.id FROM hosts h
                              WHERE {host_condition} AND {EFFECTIVE_MODE_SQL} = 'off')""",  # noqa: S608 - fixed fragments, placeholders only
        (
            MONITORING_OFF_RESOLVED_BY,
            MONITORING_OFF_RESOLVED_BY,
            *_POLL_ALERT_TYPES,
            *(f"{prefix}%" for prefix in _INTEGRATION_METRIC_PREFIXES),
            *params,
        ),
    )
    return int(cursor.rowcount or 0)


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


async def set_hosts_monitoring_mode(host_ids: Iterable[int], mode: str | None) -> tuple[int, int]:
    """Set the hosts' own monitoring mode (None: their group's). Of those that
    are now off, the unresolved poll alerts are resolved in the same
    transaction, with no recovery notice. Returns how many hosts were written
    (unknown ids are skipped) and how many alerts were closed."""
    ids = sorted({int(h) for h in host_ids})
    if not ids:
        return 0, 0
    updated = closed = 0
    db = await _dbcore.get_db()
    try:
        for start in range(0, len(ids), _IDS_PER_STATEMENT):
            chunk = ids[start : start + _IDS_PER_STATEMENT]
            marks = ", ".join("?" for _ in chunk)
            cursor = await db.execute(
                f"UPDATE hosts SET monitoring_mode = ? WHERE id IN ({marks})",  # noqa: S608 - placeholders only
                (mode, *chunk),
            )
            updated += int(cursor.rowcount or 0)
            closed += await _close_off_poll_alerts(db, f"h.id IN ({marks})", chunk)
        await db.commit()
        return updated, closed
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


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
