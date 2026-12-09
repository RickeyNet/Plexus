"""Geolocation persistence helpers.

Split out of routes/database.py; star re-exported there so the
``routes.database`` facade keeps its full public surface.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import routes.database as _dbcore
from routes.database import (
    _LOGGER,
    _is_unique_violation,
    _safe_dynamic_update,
    row_to_dict,
    rows_to_list,
)
from routes.db.change_events import tracks_changes
from routes.db.inventory import group_ids_condition

__all__ = [
    "list_geo_sites",
    "get_geo_site",
    "get_geo_site_by_name",
    "create_geo_site",
    "update_geo_site",
    "delete_geo_site",
    "list_geo_floors",
    "get_geo_floor",
    "get_geo_floor_by_vendor_ref",
    "create_geo_floor",
    "update_geo_floor",
    "delete_geo_floor",
    "get_geo_placements",
    "upsert_geo_placement",
    "delete_geo_placement",
    "get_geo_overview",
]

# ═════════════════════════════════════════════════════════════════════════════
# Geolocation - Sites, Floors, Placements
# ═════════════════════════════════════════════════════════════════════════════


async def list_geo_sites(group_ids: Iterable[int] | None = None) -> list:
    """Every site with its ``floor_count``, ``placed_device_count``,
    ``host_count`` (hosts whose ``site_id`` is the site), ``region_name``
    and ``tenant_name``. ``group_ids``: the device counts cover the hosts of
    those inventory groups only."""
    if group_ids is not None:
        return await _scoped_geo_sites(group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT s.*,
                      COUNT(DISTINCT f.id)                                AS floor_count,
                      COUNT(DISTINCT p.id)                                AS placed_device_count,
                      (SELECT COUNT(*) FROM hosts h WHERE h.site_id = s.id) AS host_count,
                      (SELECT r.name FROM regions r WHERE r.id = s.region_id) AS region_name,
                      (SELECT t.name FROM tenants t WHERE t.id = s.tenant_id) AS tenant_name
               FROM geo_sites s
               LEFT JOIN geo_floors f ON f.site_id = s.id
               LEFT JOIN geo_placements p ON p.floor_id = f.id
               GROUP BY s.id
               ORDER BY s.name"""
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def _scoped_geo_sites(group_ids: Iterable[int]) -> list:
    """``list_geo_sites`` with device counts over the hosts of ``group_ids``."""
    scope_sql, scope_params = group_ids_condition("group_id", group_ids)
    host_sql, _ = group_ids_condition("h.group_id", group_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT s.*,
                       COUNT(DISTINCT f.id)                                AS floor_count,
                       COUNT(DISTINCT p.id)                                AS placed_device_count,
                       (SELECT COUNT(*) FROM hosts h WHERE h.site_id = s.id AND {host_sql}) AS host_count,
                       (SELECT r.name FROM regions r WHERE r.id = s.region_id) AS region_name,
                       (SELECT t.name FROM tenants t WHERE t.id = s.tenant_id) AS tenant_name
                FROM geo_sites s
                LEFT JOIN geo_floors f ON f.site_id = s.id
                LEFT JOIN geo_placements p ON p.floor_id = f.id
                     AND p.host_id IN (SELECT id FROM hosts WHERE {scope_sql})
                GROUP BY s.id
                ORDER BY s.name""",
            scope_params + scope_params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_geo_site(site_id: int) -> dict:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM geo_sites WHERE id = ?", (site_id,))
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def get_geo_site_by_name(name: str) -> dict | None:
    """The site named exactly ``name`` (names are unique), or ``None``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT * FROM geo_sites WHERE name = ?", (name,))
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


# The location and tenancy columns a site write may set (migration 0098).
GEO_SITE_ORG_FIELDS: tuple[str, ...] = ("region_id", "status", "facility", "time_zone", "tenant_id")


@tracks_changes("site", "create")
async def create_geo_site(
    name: str,
    description: str = "",
    address: str = "",
    lat: float | None = None,
    lng: float | None = None,
    created_by: str = "",
    region_id: int | None = None,
    status: str = "active",
    facility: str = "",
    time_zone: str = "",
    tenant_id: int | None = None,
) -> dict:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO geo_sites (name, description, address, lat, lng, created_by,
                                      region_id, status, facility, time_zone, tenant_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, description, address, lat, lng, created_by, region_id, status, facility, time_zone, tenant_id),
        )
        await db.commit()
        site_id = cursor.lastrowid
        cursor2 = await db.execute("SELECT * FROM geo_sites WHERE id = ?", (site_id,))
        return row_to_dict(await cursor2.fetchone())
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError(f"Site name '{name}' already exists.")
        raise
    finally:
        await db.close()


@tracks_changes("site", "update", id_arg="site_id")
async def update_geo_site(site_id: int, **kwargs) -> dict | None:
    allowed = {"name", "description", "address", "lat", "lng", *GEO_SITE_ORG_FIELDS}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_geo_site(site_id)
    updates["updated_at"] = "datetime('now')"
    set_exprs = [f"{k} = ?" for k in updates if k != "updated_at"]
    set_exprs.append("updated_at = datetime('now')")
    vals = [v for k, v in updates.items() if k != "updated_at"]
    sql, params = _safe_dynamic_update("geo_sites", set_exprs, vals, "id = ?", site_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, params)
        await db.commit()
        cursor = await db.execute("SELECT * FROM geo_sites WHERE id = ?", (site_id,))
        return row_to_dict(await cursor.fetchone())
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("Site name already exists.")
        raise
    finally:
        await db.close()


@tracks_changes("site", "delete", id_arg="site_id")
async def delete_geo_site(site_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM geo_sites WHERE id = ?", (site_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


# A floor row as the API hands it out: its columns, ``ap_count`` (AP planner
# placements, migration 0183), ``georeferenced`` (its four corners are
# known), ``vendor`` (``meraki`` for a floor a floor plan import made),
# ``vendor_source`` (the source and network that import read, to run it
# again) and ``corners`` decoded.
_FLOOR_SELECT = """SELECT f.*,
                          (SELECT COUNT(*) FROM geo_ap_placements a WHERE a.floor_id = f.id) AS ap_count
                   FROM geo_floors f"""
# The columns of a floor a write may clear (set to NULL).
_FLOOR_NULLABLE = frozenset({"width_m", "height_m", "corners", "vendor_ref"})


def _floor_row(row) -> dict | None:
    floor = row_to_dict(row)
    if floor is None:
        return None
    corners = floor.get("corners")
    try:
        floor["corners"] = json.loads(corners) if corners else None
    except TypeError, ValueError:
        floor["corners"] = None
    floor["georeferenced"] = isinstance(floor["corners"], dict)
    # ``<vendor>:<source id>:<network id>:<floor plan id>`` (netcontrol/ap_planner.py).
    parts = str(floor.get("vendor_ref") or "").split(":")
    floor["vendor"] = parts[0] if len(parts) > 1 and parts[0] else None
    floor["vendor_source"] = (
        {"org_ref": int(parts[1]), "network_id": parts[2]}
        if len(parts) == 4 and parts[1].isdigit() and parts[2]
        else None
    )
    floor["ap_count"] = int(floor.get("ap_count") or 0)
    return floor


def _floor_value(key: str, value):
    """A floor column value to bind: ``corners`` as JSON text."""
    if key == "corners" and value is not None and not isinstance(value, str):
        return json.dumps(value, separators=(",", ":"))
    return value


async def list_geo_floors(site_id: int) -> list:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT f.*,
                      COUNT(p.id) AS placed_device_count,
                      (SELECT COUNT(*) FROM geo_ap_placements a WHERE a.floor_id = f.id) AS ap_count
               FROM geo_floors f
               LEFT JOIN geo_placements p ON p.floor_id = f.id
               WHERE f.site_id = ?
               GROUP BY f.id
               ORDER BY f.floor_number, f.name""",
            (site_id,),
        )
        return [_floor_row(r) for r in await cursor.fetchall()]
    finally:
        await db.close()


async def get_geo_floor(floor_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_FLOOR_SELECT} WHERE f.id = ?", (floor_id,))  # nosec B608 - constant SQL
        return _floor_row(await cursor.fetchone())
    finally:
        await db.close()


async def get_geo_floor_by_vendor_ref(vendor_ref: str) -> dict | None:
    """The floor a floor plan import made for ``vendor_ref``
    (``meraki:<source id>:<network id>:<floor plan id>``), or ``None``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"{_FLOOR_SELECT} WHERE f.vendor_ref = ?", (vendor_ref,))  # nosec B608 - constant SQL
        return _floor_row(await cursor.fetchone())
    finally:
        await db.close()


async def create_geo_floor(
    site_id: int,
    name: str,
    floor_number: int = 0,
    *,
    width_m: float | None = None,
    height_m: float | None = None,
    corners: dict | None = None,
    vendor_ref: str | None = None,
) -> dict:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            """INSERT INTO geo_floors (site_id, name, floor_number, width_m, height_m, corners, vendor_ref)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (site_id, name, floor_number, width_m, height_m, _floor_value("corners", corners), vendor_ref),
        )
        await db.commit()
        floor_id = cursor.lastrowid
        cursor2 = await db.execute(f"{_FLOOR_SELECT} WHERE f.id = ?", (floor_id,))  # nosec B608 - constant SQL
        return _floor_row(await cursor2.fetchone())
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError(f"Floor name '{name}' already exists in this site.")
        raise
    finally:
        await db.close()


async def update_geo_floor(floor_id: int, **kwargs) -> dict | None:
    """Set the given columns; ``None`` leaves a column as it is, except
    ``width_m``, ``height_m``, ``corners`` and ``vendor_ref``, which it
    clears."""
    allowed = {
        "name",
        "floor_number",
        "image_filename",
        "image_width",
        "image_height",
        "width_m",
        "height_m",
        "corners",
        "vendor_ref",
    }
    updates = {
        k: _floor_value(k, v) for k, v in kwargs.items() if k in allowed and (v is not None or k in _FLOOR_NULLABLE)
    }
    if not updates:
        return await get_geo_floor(floor_id)
    set_exprs = [f"{k} = ?" for k in updates]
    set_exprs.append("updated_at = datetime('now')")
    vals = list(updates.values())
    sql, params = _safe_dynamic_update("geo_floors", set_exprs, vals, "id = ?", floor_id)
    db = await _dbcore.get_db()
    try:
        await db.execute(sql, params)
        await db.commit()
        cursor = await db.execute(f"{_FLOOR_SELECT} WHERE f.id = ?", (floor_id,))  # nosec B608 - constant SQL
        return _floor_row(await cursor.fetchone())
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise ValueError("Floor name already exists in this site.")
        raise
    finally:
        await db.close()


async def delete_geo_floor(floor_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute("DELETE FROM geo_floors WHERE id = ?", (floor_id,))
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_geo_placements(floor_id: int) -> list:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT p.id, p.floor_id, p.host_id, p.x_pct, p.y_pct,
                      h.hostname, h.ip_address, h.status
               FROM geo_placements p
               JOIN hosts h ON h.id = p.host_id
               WHERE p.floor_id = ?
               ORDER BY h.hostname""",
            (floor_id,),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def upsert_geo_placement(floor_id: int, host_id: int, x_pct: float, y_pct: float) -> dict:
    """Place a host on a floor; a host with no site takes the floor's site."""
    db = await _dbcore.get_db()
    try:
        await db.execute(
            """INSERT INTO geo_placements (floor_id, host_id, x_pct, y_pct)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(floor_id, host_id)
               DO UPDATE SET x_pct = excluded.x_pct,
                             y_pct = excluded.y_pct,
                             updated_at = datetime('now')""",
            (floor_id, host_id, x_pct, y_pct),
        )
        await db.execute(
            """UPDATE hosts SET site_id = (SELECT site_id FROM geo_floors WHERE id = ?)
               WHERE id = ? AND site_id IS NULL""",
            (floor_id, host_id),
        )
        await db.commit()
        cursor = await db.execute(
            "SELECT * FROM geo_placements WHERE floor_id = ? AND host_id = ?",
            (floor_id, host_id),
        )
        return row_to_dict(await cursor.fetchone())
    finally:
        await db.close()


async def delete_geo_placement(floor_id: int, host_id: int) -> bool:
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "DELETE FROM geo_placements WHERE floor_id = ? AND host_id = ?",
            (floor_id, host_id),
        )
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_geo_overview(group_ids: Iterable[int] | None = None) -> list:
    """Return all sites enriched with floor count and device status counts;
    ``group_ids``: the counts cover the hosts of those inventory groups only."""
    placement_scope, params = "", ()
    if group_ids is not None:
        scope_sql, params = group_ids_condition("group_id", group_ids)
        placement_scope = f" AND p.host_id IN (SELECT id FROM hosts WHERE {scope_sql})"
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT s.id, s.name, s.description, s.address, s.lat, s.lng,
                      s.created_by, s.created_at, s.updated_at,
                      COUNT(DISTINCT f.id)   AS floor_count,
                      COUNT(DISTINCT p.id)   AS placed_device_count,
                      SUM(CASE WHEN h.status = 'up'      THEN 1 ELSE 0 END) AS online_count,
                      SUM(CASE WHEN h.status = 'down'    THEN 1 ELSE 0 END) AS offline_count,
                      SUM(CASE WHEN h.status NOT IN ('up','down') OR h.status IS NULL
                               THEN 1 ELSE 0 END) AS unknown_count
               FROM geo_sites s
               LEFT JOIN geo_floors f    ON f.site_id = s.id
               LEFT JOIN geo_placements p ON p.floor_id = f.id"""
            + placement_scope
            + """
               LEFT JOIN hosts h          ON h.id = p.host_id
               GROUP BY s.id
               ORDER BY s.name""",
            params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
