"""Reads of the host health reasons (``netcontrol.host_health``) and the
host health history (``netcontrol.health_history``).

Star re-exported by routes/database.py. Each reader is one set-based query
over the hosts given (``None``: every host), never one query per host:

- the open monitoring alerts of the hosts, with the name of the rule that
  raised each (open: unacknowledged, or acknowledged while its condition
  has not cleared, ``held``);
- the SLA target results of the hosts that are not met (``warn`` or
  ``breach``), with the target's name;
- the certificates on the hosts that have an end date, lean (no chain).

Vendor states (an APC UPS, a Synology NAS) are read with
``list_host_vendor_status``, probes and services with
``list_synthetic_probes`` and ``list_services`` (a few hundred rows at
most).

The history is ``host_health_transitions`` (migration 0222): one row per
change of a host's state. ``list_host_health_states`` reads the newest of
each polled host, ``record_host_health_transitions`` adds rows,
``delete_old_host_health_transitions`` is its retention, and
``get_host_health_history`` the window one host's line is drawn from.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.monitoring_modes import POLLED_HOST_SQL

# Advisory lock that serializes writes to the health history between the app
# processes that share the database.
_HISTORY_LOCK_KEY = 22206

# Open: unacknowledged, or acknowledged while its source has not seen the
# condition clear (``routes.db.monitoring._OPEN_OR_HELD_SQL`` on alias ``a``).
_OPEN_SQL = "(a.acknowledged = 0 OR (a.acknowledged = 1 AND a.auto_clear = 1 AND a.cleared_at IS NULL))"

__all__ = [
    "list_open_alerts_for_hosts",
    "list_sla_misses_for_hosts",
    "list_certificates_for_hosts",
    "list_host_health_states",
    "record_host_health_transitions",
    "get_host_health_history",
    "get_host_health_rollup_rows",
    "delete_old_host_health_transitions",
]


def _hosts_clause(column: str, host_ids: Iterable[int] | None) -> tuple[str, tuple[int, ...]] | None:
    """``AND <column> IN (?, ...)`` and its values; ``("", ())`` for every
    host; ``None`` for no host at all (the caller returns nothing)."""
    if host_ids is None:
        return "", ()
    wanted = tuple(sorted({int(h) for h in host_ids}))
    if not wanted:
        return None
    marks = ", ".join("?" for _ in wanted)
    return f" AND {column} IN ({marks})", wanted  # placeholders only


async def _rows(sql: str, params: tuple) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_open_alerts_for_hosts(host_ids: Iterable[int] | None = None) -> list[dict]:
    """The open alerts of these hosts, worst and oldest first: the alert
    columns the reason line needs, ``held`` (acknowledged, not cleared) and
    ``rule_name`` (empty when no rule raised it)."""
    clause = _hosts_clause("a.host_id", host_ids)
    if clause is None:
        return []
    where, params = clause
    rows = await _rows(
        f"""SELECT a.id, a.host_id, a.rule_id, a.alert_type, a.metric, a.message, a.severity,
                   a.value, a.threshold, a.dedup_key, a.acknowledged, a.created_at, a.last_seen_at,
                   COALESCE(r.name, '') AS rule_name
            FROM monitoring_alerts a
            LEFT JOIN alert_rules r ON r.id = a.rule_id
            WHERE {_OPEN_SQL} AND a.host_id IS NOT NULL{where}
            ORDER BY a.created_at, a.id""",  # nosec B608 - fixed clauses and placeholders only
        params,
    )
    for row in rows:
        row["held"] = bool(row.get("acknowledged"))
    return rows


async def list_sla_misses_for_hosts(host_ids: Iterable[int] | None = None) -> list[dict]:
    """The latest SLA result of each enabled (target, host) of these hosts
    that is at warning level or breached, with the target's name."""
    clause = _hosts_clause("s.host_id", host_ids)
    if clause is None:
        return []
    where, params = clause
    return await _rows(
        f"""SELECT s.target_id, s.host_id, s.metric, s.value, s.target_value, s.warning_value,
                   s.status, s.window_days, s.status_since, s.evaluated_at, COALESCE(t.name, '') AS target_name
            FROM sla_target_status s
            JOIN sla_targets t ON t.id = s.target_id
            WHERE t.enabled = 1 AND s.status IN ('warn', 'breach'){where}
            ORDER BY s.host_id, s.target_id""",  # nosec B608 - placeholders only
        params,
    )


async def list_certificates_for_hosts(host_ids: Iterable[int] | None = None) -> list[dict]:
    """The certificates on these hosts that have an end date: id, host,
    source, port, name, common name, status and ``not_after``."""
    clause = _hosts_clause("host_id", host_ids)
    if clause is None:
        return []
    where, params = clause
    return await _rows(
        f"""SELECT id, host_id, source, port, name, common_name, status, not_after
            FROM tls_certificates
            WHERE host_id IS NOT NULL AND not_after IS NOT NULL{where}
            ORDER BY host_id, not_after, id""",  # nosec B608 - placeholders only
        params,
    )


async def list_host_health_states(host_ids: Iterable[int] | None = None) -> list[dict]:
    """The hosts Plexus polls (``POLLED_HOST_SQL``) that have a poll, of
    these hosts, by id: ``host_id``, ``group_id``, ``address_confirmed``, and
    the id and state of their newest health transition (``last_id``,
    ``last_state``; None: none yet)."""
    clause = _hosts_clause("h.id", host_ids)
    if clause is None:
        return []
    where, params = clause
    return await _rows(
        f"""SELECT h.id AS host_id, h.group_id, h.address_confirmed, t.id AS last_id, t.new_state AS last_state
            FROM hosts h
            LEFT JOIN LATERAL (
                SELECT x.id, x.new_state FROM host_health_transitions x
                WHERE x.host_id = h.id ORDER BY x.id DESC LIMIT 1
            ) t ON TRUE
            WHERE {POLLED_HOST_SQL}
              AND EXISTS (SELECT 1 FROM monitoring_polls p WHERE p.host_id = h.id){where}
            ORDER BY h.id""",  # nosec B608 - fixed fragments and placeholders only
        params,
    )


async def record_host_health_transitions(changes: Iterable[tuple[int, int, str, str, str | None]]) -> None:
    """Add health state changes, each ``(host_id, last_id, old_state,
    new_state, top_reason)``. ``last_id`` is the host's newest transition the
    change was worked out from (0: none). When another sweep has added one
    since, the change is dropped: the next sweep compares again."""
    rows = [(old, new, reason, host, last) for host, last, old, new, reason in changes]
    if not rows:
        return
    db = await _dbcore.get_db()
    try:
        # A SELECT alone opens no transaction: the lock would be let go at once.
        async with db.atomic():
            await db.execute("SELECT pg_advisory_xact_lock(?)", (_HISTORY_LOCK_KEY,))
        await db.executemany(
            """INSERT INTO host_health_transitions (host_id, old_state, new_state, top_reason)
               SELECT h.id, CAST(? AS TEXT), CAST(? AS TEXT), CAST(? AS TEXT)
               FROM hosts h
               WHERE h.id = ?
                 AND COALESCE((SELECT MAX(t.id) FROM host_health_transitions t WHERE t.host_id = h.id), 0) = ?""",
            rows,
        )
        await db.commit()
    finally:
        await db.close()


async def get_host_health_history(host_id: int, start: datetime) -> dict:
    """What one host's health line over the window from ``start`` is drawn
    from: ``carried`` (the newest change before ``start``, the state the
    window opens with; None: none stored), ``changes`` (those from ``start``
    on, oldest first), ``address_confirmed`` (the ``hosts`` column; an unconfirmed address is not
    polled), ``polled`` (the host is polled now: monitoring mode
    ``full`` or ``ping``) and ``last_poll_at`` (its newest poll, as stored;
    None: never polled). A transition row has ``id``, ``old_state``,
    ``new_state``, ``top_reason`` (JSON text) and ``transition_at``."""
    columns = "id, old_state, new_state, top_reason, transition_at"
    carried = await _rows(
        f"SELECT {columns} FROM host_health_transitions"  # nosec B608 - fixed column list
        " WHERE host_id = ? AND transition_at < ? ORDER BY id DESC LIMIT 1",
        (host_id, start),
    )
    changes = await _rows(
        f"SELECT {columns} FROM host_health_transitions"  # nosec B608 - fixed column list
        " WHERE host_id = ? AND transition_at >= ? ORDER BY id",
        (host_id, start),
    )
    status = await _rows(
        f"""SELECT CASE WHEN {POLLED_HOST_SQL} THEN 1 ELSE 0 END AS polled, h.address_confirmed,
                   (SELECT MAX(p.polled_at) FROM monitoring_polls p WHERE p.host_id = h.id) AS last_poll_at
            FROM hosts h WHERE h.id = ?""",  # nosec B608 - fixed fragment
        (host_id,),
    )
    row = status[0] if status else {}
    return {
        "carried": carried[0] if carried else None,
        "changes": changes,
        "polled": bool(row.get("polled")),
        "address_confirmed": row.get("address_confirmed"),
        "last_poll_at": row.get("last_poll_at"),
    }


async def get_host_health_rollup_rows(host_ids: Iterable[int] | None, start: datetime) -> dict:
    """What the group and site roll-up of the health history is worked out
    from, for the hosts Plexus polls (``POLLED_HOST_SQL``) that have a poll,
    of these hosts (None: every host): ``hosts`` (``host_id``, ``group_id``,
    ``group_name``, ``site_id``, ``site_name``, ``device_type``, ``hostname``,
    ``ip_address``,
    ``address_confirmed``, and ``carried_state``, ``carried_reason`` and
    ``carried_at``: the state, top reason and time of the newest change before
    ``start``, None: none) and ``changes`` (``host_id``, ``new_state``,
    ``top_reason``, ``transition_at`` of each change from ``start`` on, oldest
    first). Two statements for any
    number of hosts."""
    clause = _hosts_clause("h.id", host_ids)
    if clause is None:
        return {"hosts": [], "changes": []}
    where, params = clause
    polled = f"{POLLED_HOST_SQL} AND EXISTS (SELECT 1 FROM monitoring_polls p WHERE p.host_id = h.id){where}"
    hosts = await _rows(
        f"""SELECT h.id AS host_id, h.group_id, g.name AS group_name, h.site_id, s.name AS site_name,
                   h.device_type, h.hostname, h.ip_address, h.address_confirmed, c.new_state AS carried_state,
                   c.top_reason AS carried_reason, c.transition_at AS carried_at
            FROM hosts h
            JOIN inventory_groups g ON g.id = h.group_id
            LEFT JOIN geo_sites s ON s.id = h.site_id
            LEFT JOIN LATERAL (
                SELECT x.new_state, x.top_reason, x.transition_at FROM host_health_transitions x
                WHERE x.host_id = h.id AND x.transition_at < ? ORDER BY x.id DESC LIMIT 1
            ) c ON TRUE
            WHERE {polled}
            ORDER BY h.id""",  # nosec B608 - fixed fragments and placeholders only
        (start, *params),
    )
    changes = await _rows(
        f"""SELECT t.host_id, t.new_state, t.top_reason, t.transition_at
            FROM host_health_transitions t
            JOIN hosts h ON h.id = t.host_id
            WHERE t.transition_at >= ? AND {polled}
            ORDER BY t.id""",  # nosec B608 - fixed fragments and placeholders only
        (start, *params),
    )
    return {"hosts": hosts, "changes": changes}


async def delete_old_host_health_transitions(retention_days: int) -> int:
    """Drop health transitions older than ``retention_days``, except the
    newest of those per host: the state a window opens with, and the current
    one of a host that has not changed since. Returns the number of rows
    deleted."""
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    return await _dbcore.chunked_delete(
        "host_health_transitions",
        "transition_at < ?"
        " AND EXISTS (SELECT 1 FROM host_health_transitions n"
        " WHERE n.host_id = host_health_transitions.host_id"
        " AND n.id > host_health_transitions.id"
        " AND n.transition_at < ?)",
        (cutoff, cutoff),
    )
