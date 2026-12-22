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
from routes.db.like import like_prefix, search_clause
from routes.db.scalars import fetch_required_scalar, fetch_scalar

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
    "GEO_FLOOR_PLAN_NAME_MAX",
    "list_geo_floor_plans",
    "get_geo_floor_plan",
    "create_geo_floor_plan",
    "update_geo_floor_plan",
    "set_geo_floor_plan_image",
    "set_geo_floor_main_plan_image",
    "delete_geo_floor_plan",
    "list_geo_floor_image_files",
    "geo_floor_image_in_use",
    "get_geo_pin_plan_id",
    "get_geo_placements",
    "upsert_geo_placement",
    "delete_geo_placement",
    "get_geo_overview",
    "get_geo_site_hosts",
    "search_geo_sites",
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


async def search_geo_sites(search: str, *, site_ids: Iterable[int] | None = None, limit: int = 8) -> list[dict]:
    """Sites whose name, description or address contains ``search`` (any
    case), best match first (a name that starts with the text), only those in
    ``site_ids`` (object scope; an empty set matches nothing; ``None``: every
    site). Rows of ``id``, ``name``, ``address`` and ``region_name`` only: no
    counts and no tenant."""
    text = str(search or "").strip().lower()
    if not text:
        return []
    params: list = []
    clauses = [search_clause(("s.name", "s.description", "s.address"), text, params)]
    cond, cond_params = group_ids_condition("s.id", site_ids)
    if cond:
        clauses.append(cond)
        params.extend(cond_params)
    params.append(like_prefix(text))
    params.append(max(1, int(limit)))
    sql = (  # nosec B608 - fixed columns and clauses, placeholders only
        "SELECT s.id, s.name, s.address, (SELECT r.name FROM regions r WHERE r.id = s.region_id) AS region_name"
        " FROM geo_sites s WHERE "
        + " AND ".join(clauses)
        + " ORDER BY (LOWER(s.name) LIKE ? ESCAPE '\\') DESC, s.name, s.id LIMIT ?"
    )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, tuple(params))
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
    """The floors of a site with ``placed_device_count`` (pins on any of
    their plans), ``ap_count`` and ``plan_count``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT f.*,
                      COUNT(p.id) AS placed_device_count,
                      (SELECT COUNT(*) FROM geo_ap_placements a WHERE a.floor_id = f.id) AS ap_count,
                      (SELECT COUNT(*) FROM geo_floor_plans pl WHERE pl.floor_id = f.id) AS plan_count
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
    clears. ``image_filename`` is not one of them: it mirrors the floor's
    main plan (``_sync_floor_image``)."""
    allowed = {
        "name",
        "floor_number",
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


# ── Floor plans ──────────────────────────────────────────────────────────────
#
# A floor holds any number of plans (drawings), each with its own image and
# its own device pins (``geo_placements.plan_id``; 0 = pinned on a floor
# that has no plan). The main plan is the first by (sort_order, id);
# ``geo_floors.image_filename`` mirrors its file (``_sync_floor_image``, run
# in the transaction of every plan write) for the readers that know one
# image per floor (the AP planner). Image files are written and removed by
# ``netcontrol/floor_images.py``.

# The longest plan name (the API refuses a longer one).
GEO_FLOOR_PLAN_NAME_MAX = 200

_PLAN_SELECT = """SELECT p.id, p.floor_id, p.name, p.image_filename, p.sort_order, p.created_at, p.updated_at,
                         p.id = (SELECT m.id FROM geo_floor_plans m WHERE m.floor_id = p.floor_id
                                 ORDER BY m.sort_order, m.id LIMIT 1) AS is_main
                  FROM geo_floor_plans p"""
_PLAN_ORDER = "ORDER BY p.sort_order, p.id"


def _plan_row(row) -> dict | None:
    plan = row_to_dict(row)
    if plan is not None:
        plan["is_main"] = bool(plan.get("is_main"))
    return plan


async def _lock_floor(db, floor_id: int) -> bool:
    """Lock the floor's row in ``db``'s transaction (opened here), so the
    plan writes of one floor run one after the other; whether it exists."""
    async with db.atomic():
        cursor = await db.execute("SELECT id FROM geo_floors WHERE id = ? FOR UPDATE", (int(floor_id),))
        return await cursor.fetchone() is not None


async def _plan_ids(db, floor_id: int) -> list[int]:
    """The ids of the floor's plans, main first."""
    cursor = await db.execute(
        "SELECT id FROM geo_floor_plans WHERE floor_id = ? ORDER BY sort_order, id",
        (int(floor_id),),
    )
    return [int(r[0]) for r in await cursor.fetchall()]


async def _read_plan(db, floor_id: int, plan_id: int) -> dict | None:
    cursor = await db.execute(
        f"{_PLAN_SELECT} WHERE p.id = ? AND p.floor_id = ?",  # nosec B608 - constant SQL
        (int(plan_id), int(floor_id)),
    )
    return _plan_row(await cursor.fetchone())


async def _sync_floor_image(db, floor_id: int) -> None:
    """Set ``geo_floors.image_filename`` to the main plan's file (NULL
    without a plan). The one writer of that column: every function that
    writes plans calls it in its transaction."""
    await db.execute(
        """UPDATE geo_floors AS f
           SET image_filename = m.image_filename, updated_at = datetime('now')
           FROM (SELECT (SELECT p.image_filename FROM geo_floor_plans p WHERE p.floor_id = ?
                         ORDER BY p.sort_order, p.id LIMIT 1) AS image_filename) AS m
           WHERE f.id = ? AND f.image_filename IS DISTINCT FROM m.image_filename""",
        (int(floor_id), int(floor_id)),
    )


def _with_suffix(base: str, n: int, limit: int) -> str:
    """``base`` (cut so the whole fits ``limit``) with `` (n)`` for n > 1."""
    if n <= 1:
        return base[:limit]
    suffix = f" ({n})"
    return base[: limit - len(suffix)].rstrip() + suffix


def _plan_name_taken(name: str) -> ValueError:
    return ValueError(f"A plan named '{name}' already exists on this floor.")


async def _insert_plan(
    db, floor_id: int, name: str, image_filename: str, auto_name: bool, max_plans: int | None
) -> int:
    """Add a plan at the end of the floor's plans, in ``db``'s transaction
    (the floor locked). ``auto_name``: ``name`` (or ``Plan N`` when empty)
    is made free with `` (2)``, `` (3)`` ...; otherwise a used name is a
    ``ValueError``. The floor's first plan takes its ``plan_id = 0`` pins."""
    cursor = await db.execute(
        "SELECT name, sort_order FROM geo_floor_plans WHERE floor_id = ?",
        (int(floor_id),),
    )
    rows = await cursor.fetchall()
    if max_plans is not None and len(rows) >= max_plans:
        raise ValueError(f"A floor holds at most {max_plans} plans.")
    used = {str(r[0]) for r in rows}
    if auto_name:
        base = name or f"Plan {len(rows) + 1}"
        n = 1
        while _with_suffix(base, n, GEO_FLOOR_PLAN_NAME_MAX) in used:
            n += 1
        name = _with_suffix(base, n, GEO_FLOOR_PLAN_NAME_MAX)
    elif name in used:
        raise _plan_name_taken(name)
    sort_order = max((int(r[1]) for r in rows), default=-1) + 1
    cursor = await db.execute(
        """INSERT INTO geo_floor_plans (floor_id, name, image_filename, sort_order)
           VALUES (?, ?, ?, ?) RETURNING id""",
        (int(floor_id), name, image_filename, sort_order),
    )
    plan_id = int(await fetch_required_scalar(cursor, "geo_floor_plans insert"))
    if not rows:
        await db.execute(
            "UPDATE geo_placements SET plan_id = ?, updated_at = datetime('now') WHERE floor_id = ? AND plan_id = 0",
            (plan_id, int(floor_id)),
        )
    await _sync_floor_image(db, floor_id)
    return plan_id


async def list_geo_floor_plans(floor_id: int) -> list[dict]:
    """The floor's plans, main first, then by (sort_order, id)."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"{_PLAN_SELECT} WHERE p.floor_id = ? {_PLAN_ORDER}",  # nosec B608 - constant SQL
            (int(floor_id),),
        )
        return [p for p in (_plan_row(r) for r in await cursor.fetchall()) if p is not None]
    finally:
        await db.close()


async def get_geo_floor_plan(floor_id: int, plan_id: int) -> dict | None:
    """Plan ``plan_id`` when it is a plan of floor ``floor_id``, else ``None``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        return await _read_plan(db, floor_id, plan_id)
    finally:
        await db.close()


async def create_geo_floor_plan(
    floor_id: int,
    name: str,
    image_filename: str,
    *,
    auto_name: bool = False,
    max_plans: int | None = None,
) -> dict | None:
    """Add a plan showing ``image_filename`` at the end of the floor's
    plans; ``None`` when the floor does not exist. ``auto_name``: see
    ``_insert_plan``. ``ValueError`` for a used name or a floor that holds
    ``max_plans`` already."""
    db = await _dbcore.get_db()
    try:
        if not await _lock_floor(db, floor_id):
            await db.rollback()
            return None
        plan_id = await _insert_plan(db, floor_id, name, image_filename, auto_name, max_plans)
        await db.commit()
        return await _read_plan(db, floor_id, plan_id)
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc):
            raise _plan_name_taken(name) from None
        raise
    finally:
        await db.close()


async def update_geo_floor_plan(
    floor_id: int, plan_id: int, *, name: str | None = None, main: bool = False
) -> dict | None:
    """Rename a plan and/or make it the floor's main plan (first in order);
    ``None`` when it is not a plan of the floor. ``ValueError`` for a name
    another plan of the floor has."""
    db = await _dbcore.get_db()
    try:
        await _lock_floor(db, floor_id)
        if await _read_plan(db, floor_id, plan_id) is None:
            await db.rollback()
            return None
        if name is not None:
            cursor = await db.execute(
                "SELECT 1 FROM geo_floor_plans WHERE floor_id = ? AND name = ? AND id <> ?",
                (int(floor_id), name, int(plan_id)),
            )
            if await cursor.fetchone() is not None:
                raise _plan_name_taken(name)
            await db.execute(
                "UPDATE geo_floor_plans SET name = ?, updated_at = datetime('now') WHERE id = ?",
                (name, int(plan_id)),
            )
        if main and (await _plan_ids(db, floor_id))[0] != int(plan_id):
            # 0 for this plan, and the others keep their order after it.
            await db.execute(
                """UPDATE geo_floor_plans
                   SET sort_order = CASE WHEN id = ? THEN 0 ELSE sort_order + 1 END,
                       updated_at = CASE WHEN id = ? THEN datetime('now') ELSE updated_at END
                   WHERE floor_id = ?""",
                (int(plan_id), int(plan_id), int(floor_id)),
            )
            await _sync_floor_image(db, floor_id)
        await db.commit()
        return await _read_plan(db, floor_id, plan_id)
    except Exception as exc:
        await db.rollback()
        if _is_unique_violation(exc) and name is not None:
            raise _plan_name_taken(name) from None
        raise
    finally:
        await db.close()


async def set_geo_floor_plan_image(floor_id: int, plan_id: int, image_filename: str) -> tuple[dict, str] | None:
    """Show ``image_filename`` on a plan (its pins stay): the plan and the
    file it showed before; ``None`` when it is not a plan of the floor."""
    db = await _dbcore.get_db()
    try:
        await _lock_floor(db, floor_id)
        before = await _read_plan(db, floor_id, plan_id)
        if before is None:
            await db.rollback()
            return None
        await db.execute(
            "UPDATE geo_floor_plans SET image_filename = ?, updated_at = datetime('now') WHERE id = ?",
            (image_filename, int(plan_id)),
        )
        await _sync_floor_image(db, floor_id)
        await db.commit()
        plan = await _read_plan(db, floor_id, plan_id)
        return (plan, str(before["image_filename"])) if plan is not None else None
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def set_geo_floor_main_plan_image(
    floor_id: int, image_filename: str, name: str = ""
) -> tuple[dict, str | None] | None:
    """Show ``image_filename`` on the floor's main plan, or add the floor's
    first plan with it (named ``name`` made free, ``Plan 1`` when empty):
    the plan and the file the main plan showed before (``None`` for a new
    plan); ``None`` when the floor does not exist."""
    db = await _dbcore.get_db()
    try:
        if not await _lock_floor(db, floor_id):
            await db.rollback()
            return None
        ids = await _plan_ids(db, floor_id)
        old: str | None = None
        if ids:
            plan_id = ids[0]
            before = await _read_plan(db, floor_id, plan_id)
            old = str(before["image_filename"]) if before else None
            await db.execute(
                "UPDATE geo_floor_plans SET image_filename = ?, updated_at = datetime('now') WHERE id = ?",
                (image_filename, plan_id),
            )
            await _sync_floor_image(db, floor_id)
        else:
            plan_id = await _insert_plan(db, floor_id, name, image_filename, True, None)
        await db.commit()
        plan = await _read_plan(db, floor_id, plan_id)
        return (plan, old) if plan is not None else None
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_geo_floor_plan(floor_id: int, plan_id: int) -> dict | None:
    """Delete a plan and its pins; the next plan becomes the main one. The
    deleted plan, ``None`` when it is not a plan of the floor. Its image
    file is the caller's to remove (``netcontrol/floor_images.py``)."""
    db = await _dbcore.get_db()
    try:
        await _lock_floor(db, floor_id)
        plan = await _read_plan(db, floor_id, plan_id)
        if plan is None:
            await db.rollback()
            return None
        await db.execute(
            "DELETE FROM geo_placements WHERE floor_id = ? AND plan_id = ?",
            (int(floor_id), int(plan_id)),
        )
        await db.execute("DELETE FROM geo_floor_plans WHERE id = ?", (int(plan_id),))
        await _sync_floor_image(db, floor_id)
        await db.commit()
        return plan
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def list_geo_floor_image_files(*, floor_id: int | None = None, site_id: int | None = None) -> list[str]:
    """The image files the plans of a floor, or of every floor of a site,
    show (with the floors' own ``image_filename``), each once."""
    if (floor_id is None) == (site_id is None):
        raise ValueError("Give floor_id or site_id")
    where, value = ("f.id = ?", floor_id) if floor_id is not None else ("f.site_id = ?", site_id)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT p.image_filename FROM geo_floor_plans p JOIN geo_floors f ON f.id = p.floor_id
                WHERE {where}
                UNION
                SELECT f.image_filename FROM geo_floors f
                WHERE {where} AND f.image_filename IS NOT NULL""",  # nosec B608 - one of two constant conditions
            (int(value), int(value)),
        )
        return sorted({str(r[0]) for r in await cursor.fetchall() if r[0]})
    finally:
        await db.close()


async def geo_floor_image_in_use(filename: str) -> bool:
    """Whether a plan (or a floor's ``image_filename``) names ``filename``:
    two plans of a floor can show the same bytes, so the same file."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT EXISTS (SELECT 1 FROM geo_floor_plans WHERE image_filename = ?)
                   OR EXISTS (SELECT 1 FROM geo_floors WHERE image_filename = ?)""",
            (filename, filename),
        )
        return bool(await fetch_scalar(cursor, False))
    finally:
        await db.close()


# ── Device placements (pins) ─────────────────────────────────────────────────


async def _pin_plan_id(db, floor_id: int, plan_id: int | None) -> int | None:
    """The plan a pin goes on: ``plan_id`` when it is a plan of the floor
    (0 only on a floor without plans), the main plan (0 without one) for
    ``None``; ``None`` for a plan of no use here."""
    ids = await _plan_ids(db, floor_id)
    if plan_id is None:
        return ids[0] if ids else 0
    if int(plan_id) in ids or (int(plan_id) == 0 and not ids):
        return int(plan_id)
    return None


async def get_geo_pin_plan_id(floor_id: int, plan_id: int | None = None) -> int | None:
    """The plan of a floor a pin request means (``_pin_plan_id``): the
    given plan when it is one of the floor's, else ``None``; the main plan,
    or 0 when the floor has none, when ``plan_id`` is ``None``."""
    db = await _dbcore.get_db(read_only=True)
    try:
        return await _pin_plan_id(db, floor_id, plan_id)
    finally:
        await db.close()


async def get_geo_placements(floor_id: int, plan_id: int | None = None) -> list:
    """The pins of one plan of a floor, or of all its plans for ``None``."""
    plan_sql, params = ("", (floor_id,)) if plan_id is None else (" AND p.plan_id = ?", (floor_id, int(plan_id)))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT p.id, p.floor_id, p.plan_id, p.host_id, p.x_pct, p.y_pct,
                       h.hostname, h.ip_address, h.status
                FROM geo_placements p
                JOIN hosts h ON h.id = p.host_id
                WHERE p.floor_id = ?{plan_sql}
                ORDER BY h.hostname, p.plan_id""",  # nosec B608 - constant condition
            params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def upsert_geo_placement(
    floor_id: int, host_id: int, x_pct: float, y_pct: float, plan_id: int | None = None
) -> dict | None:
    """Pin a host on a plan of a floor (``None``: the main plan, or 0 when
    the floor has none); a host with no site takes the floor's site.
    ``None`` when the floor does not exist or ``plan_id`` is no plan of it."""
    db = await _dbcore.get_db()
    try:
        if not await _lock_floor(db, floor_id):
            await db.rollback()
            return None
        plan = await _pin_plan_id(db, floor_id, plan_id)
        if plan is None:
            await db.rollback()
            return None
        await db.execute(
            """INSERT INTO geo_placements (floor_id, host_id, plan_id, x_pct, y_pct)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(floor_id, host_id, plan_id)
               DO UPDATE SET x_pct = excluded.x_pct,
                             y_pct = excluded.y_pct,
                             updated_at = datetime('now')""",
            (floor_id, host_id, plan, x_pct, y_pct),
        )
        await db.execute(
            """UPDATE hosts SET site_id = (SELECT site_id FROM geo_floors WHERE id = ?)
               WHERE id = ? AND site_id IS NULL""",
            (floor_id, host_id),
        )
        await db.commit()
        cursor = await db.execute(
            "SELECT * FROM geo_placements WHERE floor_id = ? AND host_id = ? AND plan_id = ?",
            (floor_id, host_id, plan),
        )
        return row_to_dict(await cursor.fetchone())
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


async def delete_geo_placement(floor_id: int, host_id: int, plan_id: int | None = None) -> bool:
    """Remove a host's pin from a plan of a floor (``None``: the main plan,
    or 0 when the floor has none)."""
    db = await _dbcore.get_db()
    try:
        plan = await _pin_plan_id(db, floor_id, plan_id)
        if plan is None:
            return False
        cursor = await db.execute(
            "DELETE FROM geo_placements WHERE floor_id = ? AND host_id = ? AND plan_id = ?",
            (floor_id, host_id, plan),
        )
        await db.commit()
        return cursor.rowcount > 0
    finally:
        await db.close()


async def get_geo_overview(group_ids: Iterable[int] | None = None) -> list:
    """Every site with its ``floor_count`` and ``placed_device_count``;
    ``group_ids``: the pins counted are those of the hosts of those
    inventory groups only."""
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
                      COUNT(DISTINCT p.id)   AS placed_device_count
               FROM geo_sites s
               LEFT JOIN geo_floors f    ON f.site_id = s.id
               LEFT JOIN geo_placements p ON p.floor_id = f.id"""
            + placement_scope
            + """
               GROUP BY s.id
               ORDER BY s.name""",
            params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def get_geo_site_hosts(group_ids: Iterable[int] | None = None, *, site_id: int | None = None) -> list[dict]:
    """The hosts standing in each site (their own site, their rack's or a
    floor plan pin's, as ``get_group_scope_keys``), one row per site and
    host: ``site_id``, ``host_id``, ``group_id``, ``hostname``,
    ``ip_address``, ``pins`` (its pins on the site's floor plans) and
    ``polled`` (it has a monitoring poll). ``group_ids``: the hosts of those
    inventory groups only; ``site_id``: the hosts of that site only."""
    conditions: list[str] = []
    params: tuple = ()
    if group_ids is not None:
        scope_sql, params = group_ids_condition("h.group_id", group_ids)
        conditions.append(scope_sql)
    if site_id is not None:
        conditions.append("m.site_id = ?")
        params = (*params, int(site_id))
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT m.site_id, h.id AS host_id, h.group_id, h.hostname, h.ip_address, SUM(m.pin) AS pins,
                      CASE WHEN EXISTS (SELECT 1 FROM monitoring_polls mp WHERE mp.host_id = h.id)
                           THEN 1 ELSE 0 END AS polled
               FROM (SELECT site_id, id AS host_id, 0 AS pin FROM hosts
                     UNION ALL
                     SELECT r.site_id, rh.id, 0 FROM hosts rh JOIN racks r ON r.id = rh.rack_id
                     UNION ALL
                     SELECT f.site_id, p.host_id, 1
                     FROM geo_placements p JOIN geo_floors f ON f.id = p.floor_id) m
               JOIN geo_sites s ON s.id = m.site_id
               JOIN hosts h ON h.id = m.host_id"""
            + where
            + """
               GROUP BY m.site_id, h.id, h.group_id, h.hostname, h.ip_address""",  # nosec B608 - constant conditions
            params,
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
