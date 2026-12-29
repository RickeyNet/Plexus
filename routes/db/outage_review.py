"""What is read and written to decide an outage's cause again once the site is
back (``netcontrol.outage_review``).

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface. Times of alerts are the database's own
(``datetime('now')``, UTC); times of transitions are the collections'.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.inventory_sites import PLACED_HOSTS_CTE

__all__ = [
    "list_came_back_entities",
    "list_cleared_alerts",
    "list_host_power_alerts",
    "list_hosts_at_named_sites",
    "list_hosts_placed_with",
    "list_source_site_hosts",
    "set_cleared_alert_causes",
]


async def _select(sql: str, params: tuple) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_came_back_entities(provider: str, org_ref: int, since: str) -> list[dict]:
    """The sites, devices and uplinks of a source that came up at ``since`` or
    later and are still up: ``entity_type``, ``entity_id``, ``site``, ``host_id`` and
    ``meta_json``."""
    return await _select(
        """SELECT DISTINCT s.entity_type, s.entity_id, s.site, s.host_id, s.meta_json
           FROM topology_availability_transitions t
           JOIN topology_entity_state s
             ON s.provider = t.provider AND s.org_ref = t.org_ref
            AND s.entity_type = t.entity_type AND s.entity_id = t.entity_id
           WHERE t.provider = ? AND t.org_ref = ? AND t.transition_at >= ?
             AND t.entity_type IN ('site', 'device', 'uplink')
             AND t.new_state IN ('up', 'degraded') AND s.state IN ('up', 'degraded')""",
        (provider, int(org_ref), since),
    )


async def list_cleared_alerts(dedup_keys: Iterable[str], since: str) -> list[dict]:
    """The alerts of these keys whose ``back_at`` is ``since`` or later.

    ``back_at`` is when the condition cleared, or, for an alert a person
    resolved while it was still down, when its entity next came up."""
    keys = sorted({str(k) for k in dedup_keys})
    if not keys:
        return []
    return await _select(
        """SELECT id, dedup_key, host_id, outage_cause, created_at, back_at FROM (
             SELECT a.id, a.dedup_key, a.host_id, a.outage_cause, a.created_at,
                    GREATEST(a.cleared_at, (
                      SELECT MIN(t.transition_at) FROM topology_availability_transitions t
                      WHERE t.provider = s.provider AND t.org_ref = s.org_ref
                        AND t.entity_type = s.entity_type AND t.entity_id = s.entity_id
                        AND t.new_state IN ('up', 'degraded')
                        AND t.transition_at >= GREATEST(a.created_at, (
                          SELECT MAX(r.reopened_at) FROM monitoring_alert_reopens r WHERE r.alert_id = a.id))
                    )) AS back_at
             FROM monitoring_alerts a
             JOIN topology_entity_state s
               ON a.dedup_key = 'topo:' || s.provider || ':' || s.org_ref || ':' || s.entity_type || ':' || s.entity_id
             WHERE a.acknowledged = 1 AND a.cleared_at IS NOT NULL AND a.dedup_key = ANY(CAST(? AS text[]))
           ) cleared
           WHERE back_at >= ?
           ORDER BY id""",
        (keys, since),
    )


async def list_source_site_hosts(provider: str, org_ref: int, sites: Iterable[str]) -> list[dict]:
    """``site`` and ``host_id`` of the source's devices at these sites that are
    inventory hosts."""
    names = sorted({str(s) for s in sites if s})
    if not names:
        return []
    return await _select(
        """SELECT DISTINCT site, host_id FROM topology_entity_state
           WHERE provider = ? AND org_ref = ? AND host_id IS NOT NULL AND site = ANY(CAST(? AS text[]))""",
        (provider, int(org_ref), names),
    )


async def list_hosts_placed_with(host_ids: Iterable[int]) -> list[dict]:
    """``host_id`` and ``other_id``: each host at the same Geolocation site as
    one of these, by its Site, else its rack's, else a floor plan pin's."""
    ids = sorted({int(i) for i in host_ids})
    if not ids:
        return []
    return await _select(
        f"""WITH {PLACED_HOSTS_CTE}
            SELECT p.host_id, o.host_id AS other_id
            FROM placed p
            JOIN placed o ON o.site_id = p.site_id
            WHERE p.host_id = ANY(CAST(? AS bigint[]))""",  # nosec B608 - fixed fragment
        (ids,),
    )


async def list_hosts_at_named_sites(names: Iterable[str]) -> list[dict]:
    """``name`` (lower case) and ``host_id``: each host at a Geolocation site
    with one of these names, in any case, placed as for
    ``list_hosts_placed_with``."""
    wanted = sorted({str(n).strip().lower() for n in names if str(n or "").strip()})
    if not wanted:
        return []
    return await _select(
        f"""WITH {PLACED_HOSTS_CTE}
            SELECT LOWER(TRIM(s.name)) AS name, p.host_id
            FROM placed p
            JOIN geo_sites s ON s.id = p.site_id
            WHERE LOWER(TRIM(s.name)) = ANY(CAST(? AS text[]))""",  # nosec B608 - fixed fragment
        (wanted,),
    )


async def list_host_power_alerts(host_ids: Iterable[int], metrics: Iterable[str], since: str) -> list[dict]:
    """The alerts of these metrics on these hosts, open or seen since
    ``since``, resolved ones included."""
    ids = sorted({int(i) for i in host_ids})
    if not ids:
        return []
    return await _select(
        """SELECT a.host_id, h.hostname, h.group_id, a.metric, a.value, a.created_at, a.last_seen_at, a.cleared_at
           FROM monitoring_alerts a JOIN hosts h ON h.id = a.host_id
           WHERE a.host_id = ANY(CAST(? AS bigint[])) AND a.metric = ANY(CAST(? AS text[]))
             AND (a.cleared_at IS NULL OR a.last_seen_at >= ?)
           ORDER BY h.hostname, a.id""",
        (ids, sorted(metrics), since),
    )


async def set_cleared_alert_causes(causes: Mapping[int, str]) -> None:
    """Set the ``outage_cause`` (JSON text) of each alert by id, resolved or
    not. No notice is sent."""
    if not causes:
        return
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            "UPDATE monitoring_alerts SET outage_cause = ? WHERE id = ?", [(c, i) for i, c in sorted(causes.items())]
        )
        await db.commit()
    finally:
        await db.close()
