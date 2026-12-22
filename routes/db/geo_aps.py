"""AP planner storage: Wi-Fi access points on floor plans
(``geo_ap_placements``, migration 0183; ``needs_review``, 0184;
``vendor_name``, the name Meraki last reported, and ``vendor_name_kept``,
the Meraki name a person kept their own name over, 0186), the Meraki
networks imported into a site (``geo_ap_sources``, migration 0184), the
APs that need a location (``list_pending_geo_aps``, one aggregate query),
and the reads of the stored topology snapshots the planner needs (the
Meraki networks and the newest ``wireless`` section of a source, extracted
in SQL so a multi-megabyte snapshot body never leaves the database).

Star re-exported by ``routes/database.py``. Logic: ``netcontrol/ap_planner.py``;
API: ``netcontrol/routes/geo_aps.py``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

import routes.database as _dbcore
from routes.database import _is_unique_violation, _safe_dynamic_update, row_to_dict, rows_to_list
from routes.db.meraki import _iso_stamps

__all__ = [
    "list_geo_aps",
    "list_geo_aps_by_serials",
    "get_geo_ap",
    "create_geo_ap",
    "update_geo_ap",
    "delete_geo_ap",
    "list_meraki_snapshot_networks",
    "get_latest_wireless_sections",
    "list_pending_geo_aps",
    "list_geo_ap_sources",
    "get_geo_ap_source",
    "get_geo_ap_source_by_network",
    "upsert_geo_ap_source",
    "update_geo_ap_source",
    "delete_geo_ap_source",
    "clear_geo_ap_review_of_source",
    "get_geo_ap_alert",
    "open_geo_ap_alert",
    "update_geo_ap_alert",
    "close_geo_ap_alert",
    "resolve_geo_ap_alert",
    "GEO_AP_DUPLICATE_SERIAL",
]

GEO_AP_DUPLICATE_SERIAL = "An access point with this serial is already on this floor"

# Columns a write may set; the JSON ones are given as lists.
_WRITABLE = frozenset(
    {
        "floor_id",
        "org_ref",
        "serial",
        "name",
        "model",
        "mac",
        "x_pct",
        "y_pct",
        "position_source",
        "locked",
        "lat",
        "lng",
        "radios",
        "observed",
        "observed_at",
        "rf_profile",
        "notes",
        "needs_review",
        "vendor_name",
        "vendor_name_kept",
    }
)
_JSON_COLUMNS = frozenset({"radios", "observed"})
_FLAG_COLUMNS = frozenset({"locked", "needs_review"})


def _loads(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw) if raw else []
    except TypeError, ValueError:
        return []
    return value if isinstance(value, list) else []


def _ap_row(row) -> dict | None:
    ap = row_to_dict(row)
    if ap is None:
        return None
    ap["radios"] = _loads(ap.get("radios"))
    ap["observed"] = _loads(ap.get("observed"))
    ap["locked"] = bool(ap.get("locked"))
    ap["needs_review"] = bool(ap.get("needs_review"))
    for key in ("name", "model", "mac", "rf_profile", "notes", "vendor_name", "vendor_name_kept"):
        ap[key] = ap.get(key) or ""
    return ap


def _marks(values: list) -> str:
    return ", ".join("?" * len(values))


def _bind(key: str, value: Any) -> Any:
    if key in _JSON_COLUMNS:
        return json.dumps(value if isinstance(value, list) else [], separators=(",", ":"))
    if key in _FLAG_COLUMNS:
        return 1 if value else 0
    return value


async def list_geo_aps(floor_id: int) -> list[dict]:
    """The APs of a floor, by name."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            "SELECT * FROM geo_ap_placements WHERE floor_id = ? ORDER BY name, id",
            (floor_id,),
        )
        return [_ap_row(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def list_geo_aps_by_serials(serials: Iterable[str], floor_ids: Iterable[int]) -> list[dict]:
    """The APs with one of ``serials`` on one of ``floor_ids``."""
    serial_list = sorted({s for s in serials if s})
    floor_list = sorted({int(f) for f in floor_ids})
    if not serial_list or not floor_list:
        return []
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT * FROM geo_ap_placements WHERE serial IN ({_marks(serial_list)}) "  # nosec B608 - placeholders only
            f"AND floor_id IN ({_marks(floor_list)}) ORDER BY id",
            (*serial_list, *floor_list),
        )
        return [_ap_row(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_geo_ap(ap_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM geo_ap_placements WHERE id = ?", (ap_id,))
        return _ap_row(await cursor.fetchone())
    finally:
        await db.close()


async def create_geo_ap(floor_id: int, **fields: Any) -> dict:
    """Add an AP to a floor; ``ValueError(GEO_AP_DUPLICATE_SERIAL)`` when
    its serial is on the floor already."""
    values = {k: _bind(k, v) for k, v in fields.items() if k in _WRITABLE and k != "floor_id"}
    columns = ["floor_id", *values]
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO geo_ap_placements ({', '.join(columns)}) "  # nosec B608 - columns from _WRITABLE
            f"VALUES ({', '.join('?' * len(columns))}) RETURNING *",
            (floor_id, *values.values()),
        )
        row = await cursor.fetchone()
        await db.commit()
        return _ap_row(row) or {}
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError(GEO_AP_DUPLICATE_SERIAL) from None
        raise
    finally:
        await db.close()


async def update_geo_ap(ap_id: int, **fields: Any) -> dict | None:
    """Set the given columns (``None`` sets NULL where the column allows it:
    ``x_pct``, ``y_pct``, ``position_source``, ``lat``, ``lng``,
    ``observed_at``, ``org_ref``, ``serial``); ``ValueError`` on a duplicate
    serial on the floor."""
    values = {k: _bind(k, v) for k, v in fields.items() if k in _WRITABLE}
    if not values:
        return await get_geo_ap(ap_id)
    set_exprs = [f"{k} = ?" for k in values]
    set_exprs.append("updated_at = datetime('now')")
    sql, params = _safe_dynamic_update("geo_ap_placements", set_exprs, list(values.values()), "id = ?", ap_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, params)
        await db.commit()
        cursor = await db.execute("SELECT * FROM geo_ap_placements WHERE id = ?", (ap_id,))
        return _ap_row(await cursor.fetchone())
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError(GEO_AP_DUPLICATE_SERIAL) from None
        raise
    finally:
        await db.close()


async def delete_geo_ap(ap_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM geo_ap_placements WHERE id = ?", (ap_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


# The newest snapshot of each source, by org_ref.
_LATEST = "(SELECT org_ref, MAX(id) AS id FROM meraki_topology_snapshots GROUP BY org_ref)"


async def list_meraki_snapshot_networks() -> list[dict]:
    """For the newest snapshot of every Meraki source: ``org_ref``,
    ``org_name``, ``snapshot_at``, ``org_options`` and ``networks``
    (``id``, ``name``, ``ap_count``: its wireless nodes), read in SQL from
    the snapshot's ``sites`` and ``nodes`` without loading the body."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT o.id AS org_ref, o.name AS org_name, o.org_id, o.api_key_enc <> '' AS has_api_key,
                       s.created_at AS snapshot_at,
                       (SELECT COALESCE(jsonb_agg(jsonb_build_object('id', site->>'id', 'name', site->>'name')),
                                        '[]'::jsonb)::text
                          FROM jsonb_array_elements(COALESCE(j.body->'sites', '[]'::jsonb)) AS site
                         WHERE jsonb_typeof(site) = 'object') AS sites,
                       (SELECT COALESCE(jsonb_agg(node->>'site'), '[]'::jsonb)::text
                          FROM jsonb_array_elements(COALESCE(j.body->'nodes', '[]'::jsonb)) AS node
                         WHERE jsonb_typeof(node) = 'object' AND node->>'kind' = 'wireless') AS ap_sites
                FROM {_LATEST} latest
                JOIN meraki_topology_snapshots s ON s.id = latest.id
                JOIN meraki_orgs o ON o.id = s.org_ref
                CROSS JOIN LATERAL (SELECT s.snapshot_json::jsonb AS body) j
                WHERE COALESCE(NULLIF(o.provider, ''), 'meraki') = 'meraki'
                ORDER BY o.name""",  # nosec B608 - constant SQL
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    out = []
    for row in rows:
        _iso_stamps(row, "snapshot_at")
        counts: dict[str, int] = {}
        for site in _loads(row.get("ap_sites")):
            counts[str(site)] = counts.get(str(site), 0) + 1
        networks = [
            {"id": str(s.get("id") or ""), "name": str(s.get("name") or s.get("id") or ""), "ap_count": 0}
            for s in _loads(row.get("sites"))
            if isinstance(s, dict) and s.get("id") and not str(s["id"]).startswith("__")
        ]
        for network in networks:
            network["ap_count"] = counts.get(network["id"], 0)
        out.append(
            {
                "org_ref": int(row["org_ref"]),
                "org_name": row.get("org_name") or "",
                "org_id": row.get("org_id") or "",
                "has_api_key": bool(row.get("has_api_key")),
                "snapshot_at": row.get("snapshot_at"),
                "networks": sorted(networks, key=lambda n: n["name"].lower()),
            }
        )
    return out


# org_ref -> (snapshot identity, its wireless items). A stored snapshot is
# never changed, so its section is parsed once: every AP list and every
# saved AP asks for it, and the body of a large organization is several
# megabytes. The identity is the id with the creation time, so a restored
# or recreated database that reuses an id is not taken for the same snapshot.
_wireless_cache: dict[int, tuple[tuple[int, str], list[dict]]] = {}


async def get_latest_wireless_sections(org_refs: Iterable[int] | None = None) -> dict[int, list[dict]]:
    """``{org_ref: items}``: the ``wireless`` section (one item per access
    point: ``serial``, ``status``, ``clients``, ``bands`` ...) of the newest
    snapshot of each source, or of ``org_refs`` only. Extracted in SQL, and
    only for a snapshot not read before (``_wireless_cache``): a call with
    nothing new costs the newest-snapshot lookup alone."""
    refs = None if org_refs is None else sorted({int(r) for r in org_refs})
    if refs == []:
        return {}
    where = "" if refs is None else f"WHERE org_ref IN ({_marks(refs)})"
    params: tuple = () if refs is None else tuple(refs)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT DISTINCT ON (org_ref) org_ref, id, created_at::text "  # nosec B608 - placeholders only
            f"FROM meraki_topology_snapshots {where} ORDER BY org_ref, id DESC",
            params,
        )
        newest = {int(row[0]): (int(row[1]), str(row[2])) for row in await cursor.fetchall()}
        stale = sorted(key[0] for ref, key in newest.items() if _wireless_cache.get(ref, (None,))[0] != key)
        if stale:
            cursor = await db.execute(
                f"SELECT org_ref, (snapshot_json::jsonb -> 'wireless')::text "  # nosec B608 - placeholders only
                f"FROM meraki_topology_snapshots WHERE id IN ({_marks(stale)})",
                tuple(stale),
            )
            for row in await cursor.fetchall():
                ref = int(row[0])
                _wireless_cache[ref] = (newest[ref], [i for i in _loads(row[1]) if isinstance(i, dict)])
    finally:
        await db.close()
    # A source with no snapshot left (deleted) has no live state.
    for ref in [r for r in _wireless_cache if r not in newest and (refs is None or r in refs)]:
        del _wireless_cache[ref]
    return {ref: _wireless_cache[ref][1] for ref in newest if ref in _wireless_cache and _wireless_cache[ref][1]}


# ── APs that need a location ──────────────────────────────────────────────────

# An imported AP a later import found new (reason "new"), or one with no
# position that no person put in the tray (reason "unplaced").
_PENDING = "a.org_ref IS NOT NULL AND (a.needs_review = 1 OR (a.locked = 0 AND (a.x_pct IS NULL OR a.y_pct IS NULL)))"
# The "new" ones only (the alert of a site).
_NEW = "a.org_ref IS NOT NULL AND a.needs_review = 1"


async def list_pending_geo_aps(
    scope: tuple[str, tuple] = ("", ()),
    per_site: int = 5,
    *,
    site_id: int | None = None,
    new_only: bool = False,
) -> dict[str, Any]:
    """The imported APs that need a location, per site: ``{total, sites:
    [{site_id, site_name, count, floor_id, aps}]}``. ``floor_id`` is the
    floor holding most of the site's pending APs; ``aps`` the first
    ``per_site`` of them (``id``, ``floor_id``, ``floor_name``, ``name``,
    ``reason`` ``new`` or ``unplaced``), new first. ``scope`` is an
    ``object_scope.sql_condition("floor", ..., alias="f")`` condition;
    ``site_id`` keeps one site, ``new_only`` the ``new`` APs. One query,
    its rows bounded by ``per_site`` for each site."""
    condition, scope_params = scope
    clauses = [_NEW if new_only else _PENDING]
    params: list[Any] = []
    if site_id is not None:
        clauses.append("f.site_id = ?")
        params.append(int(site_id))
    if condition:
        clauses.append(condition)
        params.extend(scope_params)
    where = " AND ".join(f"({c})" for c in clauses)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""WITH pending AS (
                    SELECT a.id, a.floor_id, a.name, f.name AS floor_name, f.site_id, s.name AS site_name,
                           CASE WHEN a.needs_review = 1 THEN 'new' ELSE 'unplaced' END AS reason
                      FROM geo_ap_placements a
                      JOIN geo_floors f ON f.id = a.floor_id
                      JOIN geo_sites s ON s.id = f.site_id
                     WHERE {where}
                ), counted AS (
                    SELECT p.*, COUNT(*) OVER (PARTITION BY p.site_id, p.floor_id) AS on_floor,
                           COUNT(*) OVER (PARTITION BY p.site_id) AS in_site
                      FROM pending p
                ), ranked AS (
                    SELECT c.*,
                           FIRST_VALUE(c.floor_id) OVER (
                               PARTITION BY c.site_id ORDER BY c.on_floor DESC, c.floor_id
                           ) AS main_floor,
                           ROW_NUMBER() OVER (
                               PARTITION BY c.site_id ORDER BY (c.reason = 'new') DESC, lower(c.name), c.id
                           ) AS position
                      FROM counted c
                )
                SELECT site_id, site_name, in_site, main_floor, id, floor_id, floor_name, name, reason
                  FROM ranked
                 WHERE position <= ?
                 ORDER BY lower(site_name), site_id, position""",  # nosec B608 - constant SQL and a scope condition of placeholders
            (*params, int(per_site)),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    sites: dict[int, dict[str, Any]] = {}
    for row in rows:
        site = sites.setdefault(
            int(row["site_id"]),
            {
                "site_id": int(row["site_id"]),
                "site_name": row["site_name"] or "",
                "count": int(row["in_site"]),
                "floor_id": int(row["main_floor"]),
                "aps": [],
            },
        )
        site["aps"].append(
            {
                "id": int(row["id"]),
                "floor_id": int(row["floor_id"]),
                "floor_name": row["floor_name"] or "",
                "name": row["name"] or "",
                "reason": row["reason"],
            }
        )
    listed = list(sites.values())
    return {"total": sum(s["count"] for s in listed), "sites": listed}


# ── Imported networks (geo_ap_sources) ────────────────────────────────────────

_SOURCE_WRITABLE = frozenset(
    {
        "site_id",
        "network_name",
        "fallback_floor_id",
        "read_radios",
        "auto_sync",
        "last_synced_at",
        "last_status",
        "last_message",
    }
)
_SOURCE_FLAGS = frozenset({"read_radios", "auto_sync"})
_SOURCE_SELECT = """SELECT g.*, COALESCE(o.name, '') AS org_name
                      FROM geo_ap_sources g
                      LEFT JOIN meraki_orgs o ON o.id = g.org_ref"""


def _source_row(row) -> dict | None:
    source = row_to_dict(row)
    if source is None:
        return None
    for key in _SOURCE_FLAGS:
        source[key] = bool(source.get(key))
    for key in ("network_name", "last_status", "last_message", "org_name"):
        source[key] = source.get(key) or ""
    return source


def _source_value(key: str, value: Any) -> Any:
    return (1 if value else 0) if key in _SOURCE_FLAGS else value


async def list_geo_ap_sources(
    *, site_id: int | None = None, org_ref: int | None = None, auto_sync: bool | None = None
) -> list[dict]:
    """The imported networks, of one site or one source, by network name."""
    clauses, params = [], []
    for column, value in (("g.site_id", site_id), ("g.org_ref", org_ref)):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(int(value))
    if auto_sync is not None:
        clauses.append("g.auto_sync = ?")
        params.append(1 if auto_sync else 0)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_SOURCE_SELECT} {where} ORDER BY lower(g.network_name), g.network_id, g.id",  # nosec B608 - constant clauses
            tuple(params),
        )
        return [s for s in (_source_row(r) for r in await cursor.fetchall()) if s]
    finally:
        await db.close()


async def get_geo_ap_source(source_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_SOURCE_SELECT} WHERE g.id = ?", (source_id,))  # nosec B608 - constant SQL
        return _source_row(await cursor.fetchone())
    finally:
        await db.close()


async def get_geo_ap_source_by_network(org_ref: int, network_id: str) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_SOURCE_SELECT} WHERE g.org_ref = ? AND g.network_id = ?",  # nosec B608 - constant SQL
            (org_ref, network_id),
        )
        return _source_row(await cursor.fetchone())
    finally:
        await db.close()


async def upsert_geo_ap_source(org_ref: int, network_id: str, **fields: Any) -> dict | None:
    """Create or update the link of a Meraki network (``org_ref``,
    ``network_id``) with the given columns (``site_id`` is needed to create
    one)."""
    values = {k: _source_value(k, v) for k, v in fields.items() if k in _SOURCE_WRITABLE}
    columns = ["org_ref", "network_id", *values]
    updates = ", ".join(f"{k} = excluded.{k}" for k in values)
    updates = f"{updates}, updated_at = datetime('now')" if updates else "updated_at = datetime('now')"
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"INSERT INTO geo_ap_sources ({', '.join(columns)}) "  # nosec B608 - columns from _SOURCE_WRITABLE
            f"VALUES ({', '.join('?' * len(columns))}) "
            f"ON CONFLICT (org_ref, network_id) DO UPDATE SET {updates} RETURNING id",
            (org_ref, network_id, *values.values()),
        )
        row = await cursor.fetchone()
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
    return await get_geo_ap_source(int(row[0])) if row else None


async def update_geo_ap_source(source_id: int, **fields: Any) -> dict | None:
    """Set the given columns (``fallback_floor_id`` and ``last_synced_at``
    may be ``None``)."""
    values = {k: _source_value(k, v) for k, v in fields.items() if k in _SOURCE_WRITABLE}
    if not values:
        return await get_geo_ap_source(source_id)
    set_exprs = [f"{k} = ?" for k in values]
    set_exprs.append("updated_at = datetime('now')")
    sql, params = _safe_dynamic_update("geo_ap_sources", set_exprs, list(values.values()), "id = ?", source_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, params)
        await db.commit()
    finally:
        await db.close()
    return await get_geo_ap_source(source_id)


async def delete_geo_ap_source(source_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM geo_ap_sources WHERE id = ?", (source_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def clear_geo_ap_review_of_source(org_ref: int, site_id: int) -> int:
    """After a network is unlinked: the APs of its source at the site are no
    longer new, unless another network of the source still syncs into the
    site. Returns how many were cleared."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """UPDATE geo_ap_placements SET needs_review = 0, updated_at = datetime('now')
                WHERE needs_review = 1 AND org_ref = ?
                  AND floor_id IN (SELECT id FROM geo_floors WHERE site_id = ?)
                  AND NOT EXISTS (SELECT 1 FROM geo_ap_sources WHERE org_ref = ? AND site_id = ?)""",
            (org_ref, site_id, org_ref, site_id),
        )
        await db.commit()
        return int(cursor.rowcount or 0)
    finally:
        await db.close()


# ── The "access points need a location" alert of a site (geo_ap_alerts) ───────


async def get_geo_ap_alert(site_id: int) -> dict | None:
    """The open alert of a site (``site_id``, ``ap_count``, ``message``,
    ``raised_at``, ``updated_at``), or ``None``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM geo_ap_alerts WHERE site_id = ?", (site_id,))
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def open_geo_ap_alert(site_id: int, ap_count: int, message: str) -> bool:
    """Open the alert of a site; ``False`` when one is open already (one
    statement: two runs cannot both open it)."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "INSERT INTO geo_ap_alerts (site_id, ap_count, message) VALUES (?, ?, ?) "
            "ON CONFLICT (site_id) DO NOTHING RETURNING site_id",
            (site_id, ap_count, message),
        )
        opened = await cursor.fetchone() is not None
        await db.commit()
        return opened
    finally:
        await db.close()


async def update_geo_ap_alert(site_id: int, ap_count: int, message: str) -> bool:
    """Update the open alert of a site; ``False`` when none is open."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "UPDATE geo_ap_alerts SET ap_count = ?, message = ?, updated_at = datetime('now') WHERE site_id = ?",
            (ap_count, message, site_id),
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def close_geo_ap_alert(site_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM geo_ap_alerts WHERE site_id = ?", (site_id,))
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()


async def resolve_geo_ap_alert(site_id: int) -> bool:
    """Close the open alert of a site when no new AP is left there (one
    statement). Returns whether it closed one."""
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"""DELETE FROM geo_ap_alerts
                 WHERE site_id = ?
                   AND NOT EXISTS (
                       SELECT 1 FROM geo_ap_placements a JOIN geo_floors f ON f.id = a.floor_id
                        WHERE f.site_id = ? AND {_NEW}
                   )""",  # nosec B608 - a constant condition
            (site_id, site_id),
        )
        await db.commit()
        return bool(cursor.rowcount)
    finally:
        await db.close()
