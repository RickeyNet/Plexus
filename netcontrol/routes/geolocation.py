"""geolocation.py - Site, floor plan, and device placement API routes.

Object scope: sites and floors follow the ``site`` and ``floor`` models (a
caller limited to selected inventory groups reads a site that holds one of
its hosts, or one its tenant or a scope rule grants, and changes one through
its tenant or a writable rule); device counts cover its hosts, and a
placement follows its host: it is listed when the host is readable and
placed or removed when the host is writable.
"""

from __future__ import annotations

import os

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from netcontrol.floor_images import (
    ALLOWED_CONTENT_TYPES,
    MAX_IMAGE_BYTES as _MAX_IMAGE_BYTES,
    TOO_LARGE,
    UNSUPPORTED_TYPE,
    FloorImageError,
    content_type_of,
    image_path,
    media_type_for,
    remove_floor_image,
    save_floor_image,
)
from netcontrol.object_scope import (
    filter_rows,
    group_filter,
    readable_host_ids,
    request_scope,
    require_host,
    require_new_row,
    require_row,
    scoped,
)
from netcontrol.organization import (
    FACILITY_MAX,
    TIME_ZONE_MAX,
    OrganizationValueError,
    clean_site_status,
    clean_text,
    clean_time_zone,
)
from netcontrol.routes.shared import FILE_UPLOAD_OPENAPI, _audit, _corr_id, _get_session, uploaded_file
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.geolocation")

router = APIRouter()


async def _geo_audit(request: Request, action: str, detail: str) -> None:
    session = _get_session(request)
    user = session.get("user", "") if session else ""
    await _audit("geolocation", action, user=user, detail=detail, correlation_id=_corr_id(request))


# Floor plan images are stored by ``netcontrol.floor_images`` (outside the
# web-served static tree) and served by /api/geo/floors/{id}/image;
# ``_MAX_IMAGE_BYTES`` is also the body limit of the upload route
# (``netcontrol/body_limit.py``).


# ── Pydantic models ───────────────────────────────────────────────────────────


class GeoSiteCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str = ""
    address: str = ""
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    # Location hierarchy and tenancy (docs/locations-and-tenancy.md).
    region_id: int | None = None
    status: str = Field(default="active", max_length=40)
    facility: str = Field(default="", max_length=FACILITY_MAX + 50)
    time_zone: str = Field(default="", max_length=TIME_ZONE_MAX + 50)
    tenant_id: int | None = None


class GeoSiteUpdate(BaseModel):
    """A key left out keeps its value; ``region_id`` or ``tenant_id``
    ``null`` clears it."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    address: str | None = None
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    region_id: int | None = None
    status: str | None = Field(default=None, max_length=40)
    facility: str | None = Field(default=None, max_length=FACILITY_MAX + 50)
    time_zone: str | None = Field(default=None, max_length=TIME_ZONE_MAX + 50)
    tenant_id: int | None = None


def _site_invalid(fields: dict[str, str]) -> HTTPException:
    return HTTPException(
        status_code=422, detail={"message": "Site not valid: " + ", ".join(sorted(fields)), "fields": fields}
    )


async def _org_values(body: BaseModel) -> dict:
    """The location and tenancy values a site body sent, cleaned; 422 naming
    each bad field (an unknown status or time zone, a region or tenant id
    that names nothing)."""
    sent = body.model_fields_set
    values: dict = {}
    errors: dict[str, str] = {}
    cleaners = {"status": clean_site_status, "time_zone": clean_time_zone}
    for key in ("status", "facility", "time_zone"):
        raw = getattr(body, key)
        if raw is None or (key not in sent and not isinstance(body, GeoSiteCreate)):
            continue
        try:
            values[key] = cleaners[key](raw) if key in cleaners else clean_text(raw, key, FACILITY_MAX)
        except OrganizationValueError as exc:
            errors[exc.field] = exc.message
    for key, lookup, what in (("region_id", db.get_region, "region"), ("tenant_id", db.get_tenant, "tenant")):
        if key not in sent:
            continue
        ref = getattr(body, key)
        if ref is not None and (ref <= 0 or await lookup(ref) is None):
            errors[key] = f"No {what} with id {ref}."
        values[key] = ref
    if errors:
        raise _site_invalid(errors)
    return values


class GeoFloorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    floor_number: int = 0


class GeoFloorUpdate(BaseModel):
    """A key left out keeps its value. ``width_m`` / ``height_m``: the
    floor's size in meters, ``null`` clears it. ``image_width`` /
    ``image_height``: the image's natural size in pixels (the planner
    sends it when it loads the image)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    floor_number: int | None = None
    width_m: float | None = Field(default=None, gt=0, le=100000)
    height_m: float | None = Field(default=None, gt=0, le=100000)
    image_width: int | None = Field(default=None, gt=0, le=100000)
    image_height: int | None = Field(default=None, gt=0, le=100000)


class GeoPlacementUpsert(BaseModel):
    x_pct: float = Field(..., ge=0.0, le=1.0)
    y_pct: float = Field(..., ge=0.0, le=1.0)


# ── Overview ──────────────────────────────────────────────────────────────────


_SITE_NOT_FOUND = "Site not found"
_FLOOR_NOT_FOUND = "Floor not found"


async def _readable_sites(request: Request | None) -> list[dict]:
    """The sites the caller may read, with device counts over its hosts."""
    scope_kwargs = await group_filter(request)
    sites = await db.list_geo_sites(**scope_kwargs)
    return await filter_rows("site", sites, request) if scope_kwargs else sites


async def _require_site(request: Request | None, site_id: int, *, write: bool = False) -> dict:
    site = await db.get_geo_site(site_id)
    if not site:
        raise HTTPException(404, _SITE_NOT_FOUND)
    await require_row(request, "site", site, write=write, not_found=_SITE_NOT_FOUND)
    return site


async def _require_floor(
    request: Request | None, floor_id: int, *, write: bool = False, not_found: str = _FLOOR_NOT_FOUND
) -> dict:
    floor = await db.get_geo_floor(floor_id)
    if not floor:
        raise HTTPException(404, not_found)
    await require_row(request, "floor", floor, write=write, not_found=not_found)
    return floor


@router.get("/api/geo/overview")
@scoped("list")
async def geo_overview_api(request: Request = None):  # type: ignore[assignment]
    scope_kwargs = await group_filter(request)
    overview = await db.get_geo_overview(**scope_kwargs)
    if not scope_kwargs:
        return overview
    readable = {int(site["id"]) for site in await _readable_sites(request)}
    return [site for site in overview if int(site["id"]) in readable]


# ── Sites ─────────────────────────────────────────────────────────────────────


@router.get("/api/geo/sites")
@scoped("list")
async def list_geo_sites_api(request: Request = None):  # type: ignore[assignment]
    return await _readable_sites(request)


@router.post("/api/geo/sites", status_code=201)
@scoped("create")
async def create_geo_site_api(body: GeoSiteCreate, request: Request):
    session = _get_session(request)
    user = session.get("user", "unknown") if session else "unknown"
    org = await _org_values(body)
    if (await request_scope(request)).restricted:
        await require_new_row(request, "site", {"id": None, "tenant_id": org.get("tenant_id")})
    try:
        site = await db.create_geo_site(
            name=body.name,
            description=body.description,
            address=body.address,
            lat=body.lat,
            lng=body.lng,
            created_by=user,
            **org,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    await _geo_audit(request, "geo_site_create", f"Created site '{body.name}'")
    return site


@router.get("/api/geo/sites/{site_id}")
@scoped("site")
async def get_geo_site_api(site_id: int, request: Request = None):  # type: ignore[assignment]
    site = await _require_site(request, site_id)
    floors = await db.list_geo_floors(site_id)
    # Imported here: geo_aps imports this module.
    from netcontrol.routes.geo_aps import site_ap_sources

    return {**site, "floors": floors, "ap_sources": await site_ap_sources(request, site_id)}


@router.put("/api/geo/sites/{site_id}")
@scoped("site")
async def update_geo_site_api(site_id: int, body: GeoSiteUpdate, request: Request):
    existing = await _require_site(request, site_id, write=True)
    updates = body.model_dump(exclude_none=True)
    updates.update(await _org_values(body))
    if "tenant_id" in updates and (await request_scope(request)).restricted:
        await require_new_row(request, "site", {**existing, "tenant_id": updates["tenant_id"]})
    try:
        site = await db.update_geo_site(site_id, **updates)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    await _geo_audit(request, "geo_site_update", f"Updated site id={site_id}")
    return site


@router.delete("/api/geo/sites/{site_id}")
@scoped("site")
async def delete_geo_site_api(site_id: int, request: Request):
    existing = await _require_site(request, site_id, write=True)
    # Racks and power panels (DCIM) keep their site: delete them first.
    dcim_records = await db.count_site_dcim_records(site_id)
    if dcim_records:
        held = ", ".join(f"{n} {kind.replace('_', ' ')}" for kind, n in dcim_records.items())
        raise HTTPException(409, f"The site still has {held}; delete or move them first.")
    # Clean up floor plan images for all floors in this site
    floors = await db.list_geo_floors(site_id)
    for floor in floors:
        remove_floor_image(floor.get("image_filename"))
    await db.delete_geo_site(site_id)
    await _geo_audit(request, "geo_site_delete", f"Deleted site '{existing.get('name')}'")
    return {"ok": True}


# ── Floors ────────────────────────────────────────────────────────────────────


@router.post("/api/geo/sites/{site_id}/floors", status_code=201)
@scoped("site")
async def create_geo_floor_api(site_id: int, body: GeoFloorCreate, request: Request):
    await _require_site(request, site_id)
    await require_new_row(request, "floor", {"site_id": site_id})
    try:
        floor = await db.create_geo_floor(
            site_id=site_id,
            name=body.name,
            floor_number=body.floor_number,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    await _geo_audit(request, "geo_floor_create", f"Created floor '{body.name}' in site id={site_id}")
    return floor


@router.get("/api/geo/floors/{floor_id}")
@scoped("floor")
async def get_geo_floor_api(floor_id: int, request: Request = None):  # type: ignore[assignment]
    return await _require_floor(request, floor_id)


@router.put("/api/geo/floors/{floor_id}")
@scoped("floor")
async def update_geo_floor_api(floor_id: int, body: GeoFloorUpdate, request: Request):
    await _require_floor(request, floor_id, write=True)
    updates = body.model_dump(exclude_none=True)
    # An explicit null clears the floor's size.
    updates.update(
        {k: None for k in ("width_m", "height_m") if k in body.model_fields_set and getattr(body, k) is None}
    )
    try:
        updated = await db.update_geo_floor(floor_id, **updates)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    await _geo_audit(request, "geo_floor_update", f"Updated floor id={floor_id}")
    return updated


@router.delete("/api/geo/floors/{floor_id}")
@scoped("floor")
async def delete_geo_floor_api(floor_id: int, request: Request):
    floor = await _require_floor(request, floor_id, write=True)
    remove_floor_image(floor.get("image_filename"))
    await db.delete_geo_floor(floor_id)
    # Its APs went with it: the AP planner's alert of the site may be over
    # (imported here: geo_aps imports this module).
    from netcontrol.ap_planner import resolve_new_ap_alert

    await resolve_new_ap_alert(int(floor["site_id"]))
    await _geo_audit(request, "geo_floor_delete", f"Deleted floor id={floor_id}")
    return {"ok": True}


# ── Floor plan image upload / download ───────────────────────────────────────


@router.post("/api/geo/floors/{floor_id}/image", openapi_extra=FILE_UPLOAD_OPENAPI)
@scoped("floor")
async def upload_floor_image_api(floor_id: int, request: Request):
    """Upload a floor plan image (multipart form field ``file``), read
    only after the caller is checked (``shared.uploaded_file``)."""
    floor = await _require_floor(request, floor_id, write=True)
    async with uploaded_file(request) as file:
        return await _store_floor_image(request, floor_id, floor, file)


async def _store_floor_image(request: Request, floor_id: int, floor: dict, file: UploadFile) -> dict:
    content_type = content_type_of(file.content_type)
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(400, UNSUPPORTED_TYPE)
    # Read with the size limit before anything is written.
    chunks = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_IMAGE_BYTES:
            raise HTTPException(413, TOO_LARGE)
        chunks.append(chunk)
    try:
        filename = await save_floor_image(floor_id, b"".join(chunks), content_type, floor.get("image_filename"))
    except FloorImageError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    await _geo_audit(request, "geo_floor_image_upload", f"Uploaded floor plan for floor id={floor_id}")
    return {"ok": True, "filename": filename}


@router.get("/api/geo/floors/{floor_id}/image")
@scoped("floor")
async def get_floor_image_api(floor_id: int, request: Request = None):  # type: ignore[assignment]
    floor = await _require_floor(request, floor_id)
    filename = floor.get("image_filename")
    if not filename:
        raise HTTPException(404, "No floor plan image uploaded")
    path = image_path(filename)
    if not os.path.isfile(path):
        raise HTTPException(404, "Floor plan image file not found")

    media_type = media_type_for(filename)
    headers = None
    if media_type == "image/svg+xml":
        # An uploaded SVG can carry inline <script>; when opened directly as a
        # top-level document that script would run in the app origin (stored
        # XSS). A restrictive CSP with `sandbox` (no allow-scripts) neutralizes
        # it while still allowing the image to render inline via <img>.
        headers = {
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        }
    return FileResponse(path, media_type=media_type, headers=headers)


# ── Device placements ─────────────────────────────────────────────────────────


@router.get("/api/geo/floors/{floor_id}/placements")
@scoped("floor")
async def get_floor_placements_api(floor_id: int, request: Request = None):  # type: ignore[assignment]
    await _require_floor(request, floor_id)
    placements = await db.get_geo_placements(floor_id)
    hosts = await readable_host_ids(request)
    if hosts is not None:
        placements = [p for p in placements if int(p["host_id"]) in hosts]
    return placements


@router.put("/api/geo/floors/{floor_id}/placements/{host_id}")
@scoped("host")
async def upsert_floor_placement_api(
    floor_id: int,
    host_id: int,
    body: GeoPlacementUpsert,
    request: Request,
):
    await _require_floor(request, floor_id)
    host: dict | None = (
        await require_host(request, host_id, write=True)
        if (await request_scope(request)).restricted
        else await db.get_host(host_id)
    )
    if not host:
        raise HTTPException(404, "Host not found")
    placement = await db.upsert_geo_placement(floor_id, host_id, body.x_pct, body.y_pct)
    await _geo_audit(
        request,
        "geo_placement_upsert",
        f"Placed host id={host_id} on floor id={floor_id} at ({body.x_pct:.3f}, {body.y_pct:.3f})",
    )
    return placement


@router.delete("/api/geo/floors/{floor_id}/placements/{host_id}")
@scoped("host")
async def delete_floor_placement_api(floor_id: int, host_id: int, request: Request):
    if (await request_scope(request)).restricted:
        # An unreadable floor or host answers like a missing placement.
        await _require_floor(request, floor_id, not_found="Placement not found")
        await require_host(request, host_id, write=True, not_found="Placement not found")
    removed = await db.delete_geo_placement(floor_id, host_id)
    if not removed:
        raise HTTPException(404, "Placement not found")
    await _geo_audit(request, "geo_placement_delete", f"Removed host id={host_id} from floor id={floor_id}")
    return {"ok": True}
