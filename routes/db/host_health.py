"""Reads of the host health reasons (``netcontrol.host_health``).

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
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list

# Open: unacknowledged, or acknowledged while its source has not seen the
# condition clear (``routes.db.monitoring._OPEN_OR_HELD_SQL`` on alias ``a``).
_OPEN_SQL = "(a.acknowledged = 0 OR (a.acknowledged = 1 AND a.auto_clear = 1 AND a.cleared_at IS NULL))"

__all__ = [
    "list_open_alerts_for_hosts",
    "list_sla_misses_for_hosts",
    "list_certificates_for_hosts",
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
