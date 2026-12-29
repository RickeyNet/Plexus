"""What is read to tell which inventory hosts make up a site and which
circuits end there (``netcontrol.inventory_sites``).

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface. A host's one site is, first that applies: the
Site set on the host, its rack's site, the site of a floor plan it is pinned
on, else the one the circuit terminations that name it are at.
"""

from __future__ import annotations

from collections.abc import Iterable

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.monitoring_modes import POLLED_HOST_SQL

__all__ = [
    "list_circuit_ends",
    "list_cleared_host_down_alerts",
    "list_covered_sites",
    "list_site_members",
]

_ENDS = """
    SELECT t.site_id, t.host_id, c.id AS circuit_id, p.name AS provider
    FROM circuit_terminations t
    JOIN circuits c ON c.id = t.circuit_id AND c.status = 'active'
    JOIN circuit_providers p ON p.id = c.provider_id
    WHERE t.site_id IS NOT NULL
"""

# ``placed``: each host's one site, its own Site, else its rack's, else a floor
# plan pin's (one with coordinates first), as ``get_geo_site_hosts`` counts
# them. Shared with the queries that leave circuit records out.
PLACED_HOSTS_CTE = """
    placed AS (
        SELECT DISTINCT ON (c.host_id) c.host_id, c.site_id
        FROM (
            SELECT id AS host_id, site_id, 1 AS rank, 0 AS pin FROM hosts
            UNION ALL
            SELECT rh.id, r.site_id, 2, 0 FROM hosts rh JOIN racks r ON r.id = rh.rack_id
            UNION ALL
            SELECT p.host_id, f.site_id, 3, p.id FROM geo_placements p JOIN geo_floors f ON f.id = p.floor_id
        ) c
        JOIN geo_sites s ON s.id = c.site_id
        ORDER BY c.host_id, c.rank, (s.lat IS NULL OR s.lng IS NULL), c.pin DESC
    )
"""

# Circuit records count only for a host that is not ``placed``, when they name
# one site.
_MEMBERS = f"""
    WITH {PLACED_HOSTS_CTE}, ends AS ({_ENDS}
    ), members AS (
        SELECT host_id, site_id FROM placed
        UNION ALL
        SELECT e.host_id, MIN(e.site_id) FROM ends e
        WHERE e.host_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM placed x WHERE x.host_id = e.host_id)
        GROUP BY e.host_id HAVING MIN(e.site_id) = MAX(e.site_id)
    )
"""


async def _select(sql: str, params: tuple = ()) -> list[dict]:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, params)
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def list_circuit_ends() -> list[dict]:
    """``site_id``, ``host_id``, ``circuit_id`` and ``provider`` of each
    termination of an active circuit at a site."""
    return await _select(_ENDS + " ORDER BY c.id, t.term_side")


async def list_site_members(host_ids: Iterable[int] = ()) -> list[dict]:
    """The hosts of every site with an active circuit, and of the sites of
    ``host_ids``: the site, the host and its last availability state
    (``since``: when it took it; ``last_ok``: for a down host, its last poll
    that worked before then). ``seen_up_at``: when an integration last read
    the host as up."""
    ids = sorted({int(i) for i in host_ids})
    return await _select(
        f"""{_MEMBERS}
            SELECT s.id AS site_id, s.name AS site_name, s.address, s.lat, s.lng,
                   h.id AS host_id, h.hostname, h.group_id, h.address_confirmed,
                   CASE WHEN {POLLED_HOST_SQL} THEN 1 ELSE 0 END AS polled,
                   t.new_state AS state, t.transition_at AS since,
                   CASE WHEN t.new_state = 'down' THEN (
                       SELECT MAX(p.polled_at) FROM monitoring_polls p
                       WHERE p.host_id = h.id AND p.poll_status = 'ok' AND p.polled_at <= t.transition_at
                   ) END AS last_ok,
                   (SELECT MAX(e.last_seen) FROM topology_entity_state e
                    WHERE e.host_id = h.id AND e.entity_type = 'device' AND e.state IN ('up', 'degraded')
                   ) AS seen_up_at
            FROM members m
            JOIN geo_sites s ON s.id = m.site_id
            JOIN hosts h ON h.id = m.host_id
            LEFT JOIN LATERAL (
                SELECT a.new_state, a.transition_at FROM availability_transitions a
                WHERE a.host_id = h.id AND a.entity_type = 'host' AND a.entity_id = ''
                  AND a.new_state <> 'unknown'
                ORDER BY a.id DESC LIMIT 1
            ) t ON TRUE
            WHERE m.site_id IN (
                SELECT site_id FROM ends
                UNION SELECT site_id FROM members WHERE host_id = ANY(CAST(? AS bigint[]))
            )
            ORDER BY s.id, h.id""",  # nosec B608 - fixed fragments
        (ids,),
    )


async def list_covered_sites(site_ids: Iterable[int]) -> list[dict]:
    """Of these sites, those where an integration reports WAN links: the
    ``site_id`` with the ``provider``, ``org_ref`` and ``device_id`` of each
    such device there."""
    ids = sorted({int(i) for i in site_ids})
    if not ids:
        return []
    return await _select(
        f"""{_MEMBERS}
            SELECT DISTINCT m.site_id, l.provider, l.org_ref, l.device_id
            FROM members m
            JOIN hosts h ON h.id = m.host_id
            JOIN site_wan_links l
              ON (l.provider = h.source_provider AND l.org_ref = h.source_org_ref
                  AND l.device_id = h.source_device_id)
              OR EXISTS (SELECT 1 FROM topology_entity_state e
                         WHERE e.host_id = h.id AND e.entity_type = 'device' AND e.provider = l.provider
                           AND e.org_ref = l.org_ref AND e.entity_id = l.device_id)
            WHERE m.site_id = ANY(CAST(? AS bigint[]))""",  # nosec B608 - fixed fragments
        (ids,),
    )


async def list_cleared_host_down_alerts(since: str) -> list[dict]:
    """The ``host_down`` alerts with a cause, of hosts that are up now, whose
    ``back_at`` is ``since`` or later.

    ``back_at`` is when the condition cleared, or, for an alert a person
    resolved while the host was still down, when the host next came up."""
    return await _select(
        """SELECT id, host_id, outage_cause, created_at, back_at FROM (
             SELECT a.id, a.host_id, a.outage_cause, a.created_at,
                    GREATEST(a.cleared_at, (
                      SELECT MIN(u.transition_at) FROM availability_transitions u
                      WHERE u.host_id = a.host_id AND u.entity_type = 'host' AND u.entity_id = ''
                        AND u.new_state = 'up'
                        AND u.transition_at >= GREATEST(a.created_at, (
                          SELECT MAX(r.reopened_at) FROM monitoring_alert_reopens r WHERE r.alert_id = a.id))
                    )) AS back_at
             FROM monitoring_alerts a
             WHERE a.acknowledged = 1 AND a.cleared_at IS NOT NULL AND a.metric = 'host_down'
               AND a.outage_cause IS NOT NULL
               AND (SELECT t.new_state FROM availability_transitions t
                    WHERE t.host_id = a.host_id AND t.entity_type = 'host' AND t.entity_id = ''
                      AND t.new_state <> 'unknown'
                    ORDER BY t.id DESC LIMIT 1) = 'up'
           ) cleared
           WHERE back_at >= ?
           ORDER BY id""",
        (since,),
    )
