"""Monitoring reads of the topology status overlay (``netcontrol.routes.topology_monitoring``).

Star re-exported by routes/database.py. Each reader is one set-based query
over every host (or the hosts given), never one query per host:

- the open monitoring alerts per host, severity and acknowledgement;
- the open per-interface alerts (critical interface down, per-interface
  rules), with their dedup keys, which name the interface;
- the interfaces each host's newest poll read as down (oper down, not admin
  down), taken out of the poll's interface table on the server.

An alert is "open" while unacknowledged, or acknowledged while its condition
has not cleared (held, ``create_monitoring_alert``): the second kind is
returned with ``held`` set.
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.latest_rows import latest_row_lateral
from routes.db.monitoring import _OPEN_OR_HELD_SQL

__all__ = [
    "count_open_alerts_by_host",
    "list_open_interface_alerts",
    "list_down_interfaces",
]

_HELD_SQL = "CASE WHEN acknowledged = 1 THEN 1 ELSE 0 END"


async def count_open_alerts_by_host() -> list[dict]:
    """``{"host_id", "severity", "held", "count"}`` rows: how many open
    alerts each host has of each severity, unacknowledged (``held`` 0) and
    acknowledged but not cleared (``held`` 1). Alerts with no host are
    not counted."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT host_id, severity, {_HELD_SQL} AS held, COUNT(*) AS count
                FROM monitoring_alerts
                WHERE {_OPEN_OR_HELD_SQL} AND host_id IS NOT NULL
                GROUP BY host_id, severity, {_HELD_SQL}"""  # nosec B608 - fixed clauses only
        )
        return [
            {
                "host_id": int(r["host_id"]),
                "severity": str(r["severity"] or ""),
                "held": bool(r["held"]),
                "count": int(r["count"]),
            }
            for r in rows_to_list(await cursor.fetchall())
        ]
    finally:
        await db.close()


async def list_open_interface_alerts(metrics: Iterable[str]) -> list[dict]:
    """The open alerts of these metrics on every host: ``{"host_id",
    "dedup_key", "severity", "held"}``. The caller tells the interface from
    the dedup key."""
    wanted = sorted({str(m) for m in metrics})
    if not wanted:
        return []
    marks = ", ".join("?" for _ in wanted)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT host_id, dedup_key, severity, {_HELD_SQL} AS held
                FROM monitoring_alerts
                WHERE {_OPEN_OR_HELD_SQL} AND host_id IS NOT NULL AND metric IN ({marks})""",  # nosec B608 - placeholders only
            tuple(wanted),
        )
        return [
            {
                "host_id": int(r["host_id"]),
                "dedup_key": str(r["dedup_key"] or ""),
                "severity": str(r["severity"] or ""),
                "held": bool(r["held"]),
            }
            for r in rows_to_list(await cursor.fetchall())
        ]
    finally:
        await db.close()


async def list_down_interfaces(host_ids: Iterable[int]) -> list[tuple[int, str]]:
    """``(host_id, interface name)`` of each interface the newest poll of
    these hosts read as ``down``. A host whose newest poll failed or read no
    interface table has none. Only the down interfaces leave the database,
    not the whole interface table."""
    wanted = sorted({int(h) for h in host_ids})
    if not wanted:
        return []
    marks = ", ".join("?" for _ in wanted)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT h.id AS host_id, e.value ->> 'name' AS if_name
                FROM hosts h
                {latest_row_lateral("monitoring_polls", "host_id = h.id", "p")}
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE WHEN LEFT(COALESCE(p.if_details, ''), 1) = '[' THEN p.if_details::jsonb
                         ELSE '[]'::jsonb END
                ) e
                WHERE h.id IN ({marks}) AND p.poll_status = 'ok'
                  AND jsonb_typeof(e.value) = 'object' AND e.value ->> 'status' = 'down'""",  # nosec B608 - placeholders only
            tuple(wanted),
        )
        return [
            (int(r["host_id"]), str(r["if_name"])) for r in rows_to_list(await cursor.fetchall()) if r.get("if_name")
        ]
    finally:
        await db.close()
