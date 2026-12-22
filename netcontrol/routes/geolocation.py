"""geolocation.py - Site, floor, floor plan, and device placement API routes.

A floor holds up to 50 plans (drawings, ``/api/geo/floors/{id}/plans``),
each with its own image and its own device pins; the first is its main
plan, whose image ``/api/geo/floors/{id}/image`` reads and replaces.

Object scope: sites and floors follow the ``site`` and ``floor`` models (a
caller limited to selected inventory groups reads a site that holds one of
its hosts, or one its tenant or a scope rule grants, and changes one through
its tenant or a writable rule); a floor's plans follow the floor; device
counts cover its hosts, and a placement follows its host: it is listed when
the host is readable and placed or removed when the host is writable.

``GET /api/geo/overview`` states the health of each site from that of the
readable hosts standing in it (``netcontrol.host_health``);
``GET /api/geo/sites/{site_id}/flagged-hosts`` lists one site's hosts that are
down, unreachable, critical or warning, by the same evaluation. Reasons
are returned only to callers with access to Monitoring.
"""

from __future__ import annotations

import os
from collections.abc import Iterable

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator
from starlette.datastructures import UploadFile

from netcontrol import host_health, monitored_hosts
from netcontrol.floor_images import (
    ALLOWED_CONTENT_TYPES,
    MAX_IMAGE_BYTES as _MAX_IMAGE_BYTES,
    PLAN_NAME_MAX,
    TOO_LARGE,
    UNSUPPORTED_TYPE,
    FloorImageError,
    add_floor_plan,
    content_type_of,
    delete_floor_plan,
    image_path,
    media_type_for,
    plan_name_from_filename,
    remove_unused_floor_images,
    replace_floor_plan_image,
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
from netcontrol.routes.monitoring import annotate_host_reachability
from netcontrol.routes.shared import FILE_UPLOAD_OPENAPI, _audit, _corr_id, _get_session, caller_features, uploaded_file
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.geolocation")

router = APIRouter()


async def _geo_audit(request: Request, action: str, detail: str) -> None:
    session = _get_session(request)
    user = session.get("user", "") if session else ""
    await _audit("geolocation", action, user=user, detail=detail, correlation_id=_corr_id(request))


# Floor plan images are stored by ``netcontrol.floor_images`` (outside the
# web-served static tree) and served by /api/geo/floors/{id}/plans/{id}/image
# (the main plan's also by /api/geo/floors/{id}/image); ``_MAX_IMAGE_BYTES``
# is also the body limit of the upload routes (``netcontrol/body_limit.py``).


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
    """``plan_id``: the plan of the floor the pin goes on (left out: the
    main plan, or 0 on a floor without plans)."""

    x_pct: float = Field(..., ge=0.0, le=1.0)
    y_pct: float = Field(..., ge=0.0, le=1.0)
    plan_id: int | None = Field(default=None, ge=0)


class GeoFloorPlanUpdate(BaseModel):
    """Rename a plan and/or make it the floor's main plan (``main: true``);
    at least one of the two."""

    name: str | None = Field(default=None, max_length=PLAN_NAME_MAX + 50)
    main: bool | None = None

    @model_validator(mode="after")
    def _one_change(self) -> GeoFloorPlanUpdate:
        if self.name is None and self.main is None:
            raise ValueError("Send a name or main")
        if self.name is not None:
            self.name = _clean_plan_name(self.name)
        return self


def _clean_plan_name(raw: str) -> str:
    """A plan name a caller sent, trimmed; ``ValueError`` (422) when empty
    or longer than ``PLAN_NAME_MAX``."""
    name = raw.strip()
    if not 1 <= len(name) <= PLAN_NAME_MAX:
        raise ValueError(f"A plan name has 1 to {PLAN_NAME_MAX} characters")
    return name


# ── Overview ──────────────────────────────────────────────────────────────────


_SITE_NOT_FOUND = "Site not found"
_FLOOR_NOT_FOUND = "Floor not found"
_PLAN_NOT_FOUND = "Floor plan not found"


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


# A site's state is the first of these that one of its hosts is in.
_SITE_STATES = (*host_health.STATES, "unknown")


# The states that put a host on a site's flagged list.
_FLAGGED_STATES = tuple(state for state in host_health.STATES if state != "ok")


async def _host_health(request: Request | None, members: list[dict]) -> dict[int, dict]:
    """The health of each host of ``members``
    (``db.get_geo_site_hosts`` rows), by host id
    (``host_health.health_for_hosts``). A host with nothing open
    that nothing monitors (never polled, monitoring off, no known source
    state) is ``unknown``, not ``ok``."""
    hosts = {int(m["host_id"]): {"host_id": int(m["host_id"]), "group_id": m["group_id"]} for m in members}
    if not hosts:
        return {}
    scope_kwargs = await group_filter(request)
    polls = [dict(hosts[h]) for h in {int(m["host_id"]) for m in members if m["polled"]}]
    await annotate_host_reachability(polls, scope_kwargs)
    # The monitoring modes, as the Dashboard counts them.
    monitored = {
        int(row["host_id"]): row
        for row in await monitored_hosts.apply_to_dashboard(polls, **scope_kwargs)
        if int(row["host_id"]) in hosts
    }
    health = await host_health.health_for_hosts(
        [monitored.get(host_id, row) for host_id, row in hosts.items()], await readable_host_ids(request)
    )
    for host_id, found in health.items():
        row = monitored.get(host_id)
        known = row is not None and (row.get("source") or {}).get("state") != "unknown"
        if found["state"] == "ok" and not known:
            found["state"] = "unknown"
    return health


def _site_health(members: Iterable[dict], health: dict[int, dict]) -> dict:
    """The counts of one site: its hosts by health state, the worst state
    (``None``: no host), and its pins by whether their host answers."""
    by_state = dict.fromkeys(_SITE_STATES, 0)
    pins = {"online_count": 0, "offline_count": 0, "unknown_count": 0}
    for member in members:
        found = health.get(int(member["host_id"]))
        if found is None:
            continue
        state = found["state"]
        by_state[state] += 1
        key = (
            "offline_count"
            if state in ("down", "unreachable")
            else "unknown_count"
            if state == "unknown"
            else "online_count"
        )
        pins[key] += int(member["pins"] or 0)
    return {
        **pins,
        "health_state": next((s for s in _SITE_STATES if by_state[s]), None),
        "health_counts": by_state,
    }


@router.get("/api/geo/overview")
@scoped("list")
async def geo_overview_api(request: Request = None):  # type: ignore[assignment]
    scope_kwargs = await group_filter(request)
    overview = await db.get_geo_overview(**scope_kwargs)
    if scope_kwargs:
        readable = {int(site["id"]) for site in await _readable_sites(request)}
        overview = [site for site in overview if int(site["id"]) in readable]
    members = await db.get_geo_site_hosts(scope_kwargs.get("group_ids"))
    health = await _host_health(request, members)
    by_site: dict[int, list[dict]] = {}
    for member in members:
        by_site.setdefault(int(member["site_id"]), []).append(member)
    return [{**site, **_site_health(by_site.get(int(site["id"]), ()), health)} for site in overview]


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


@router.get("/api/geo/sites/{site_id}/flagged-hosts")
@scoped("site")
async def get_geo_site_flagged_hosts_api(site_id: int, request: Request):
    """The readable flagged hosts of a site, worst first. Counts and states
    match the overview; the top reason is available with Monitoring access."""
    site = await _require_site(request, site_id)
    features = await caller_features(request)
    can_read_monitoring = features is None or "monitoring" in features
    scope_kwargs = await group_filter(request)
    members = await db.get_geo_site_hosts(scope_kwargs.get("group_ids"), site_id=site_id)
    health = await _host_health(request, members)
    flagged = []
    for member in members:
        found = health.get(int(member["host_id"]))
        if found is None or found["state"] not in _FLAGGED_STATES:
            continue
        row = {
            "host_id": int(member["host_id"]),
            "hostname": member["hostname"],
            "ip_address": member["ip_address"],
            "state": found["state"],
        }
        if can_read_monitoring:
            summary = host_health.summary(found)
            row["monitoring"] = {key: summary[key] for key in ("top_reason", "reason_count")}
        flagged.append(row)
    flagged.sort(
        key=lambda h: (_FLAGGED_STATES.index(h["state"]), str(h["hostname"] or h["ip_address"]).lower(), h["host_id"])
    )
    return {
        "site_id": site_id,
        "name": site["name"],
        "health_counts": _site_health(members, health)["health_counts"],
        "hosts": flagged,
    }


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
    # The image files of every plan of its floors go with it.
    files = await db.list_geo_floor_image_files(site_id=site_id)
    await db.delete_geo_site(site_id)
    await remove_unused_floor_images(files)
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


async def _with_plans(floor: dict) -> dict:
    return {**floor, "plans": await db.list_geo_floor_plans(int(floor["id"]))}


@router.get("/api/geo/floors/{floor_id}")
@scoped("floor")
async def get_geo_floor_api(floor_id: int, request: Request = None):  # type: ignore[assignment]
    return await _with_plans(await _require_floor(request, floor_id))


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
    return await _with_plans(updated) if updated else updated


@router.delete("/api/geo/floors/{floor_id}")
@scoped("floor")
async def delete_geo_floor_api(floor_id: int, request: Request):
    floor = await _require_floor(request, floor_id, write=True)
    files = await db.list_geo_floor_image_files(floor_id=floor_id)
    await db.delete_geo_floor(floor_id)
    await remove_unused_floor_images(files)
    # Its APs went with it: the AP planner's alert of the site may be over
    # (imported here: geo_aps imports this module).
    from netcontrol.ap_planner import resolve_new_ap_alert

    await resolve_new_ap_alert(int(floor["site_id"]))
    await _geo_audit(request, "geo_floor_delete", f"Deleted floor id={floor_id}")
    return {"ok": True}


# ── Floor plans and their images ─────────────────────────────────────────────


async def _read_image_upload(file: UploadFile) -> tuple[bytes, str]:
    """An uploaded image's bytes and content type, read with the size limit
    before anything is written: 400 for a type that is not allowed, 413
    past ``_MAX_IMAGE_BYTES``."""
    content_type = content_type_of(file.content_type)
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(400, UNSUPPORTED_TYPE)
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
    return b"".join(chunks), content_type


def _image_response(filename: str | None) -> FileResponse:
    """A stored floor plan image; 404 when there is none."""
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


async def _require_plan(request: Request | None, floor_id: int, plan_id: int, *, write: bool = False) -> dict:
    """Plan ``plan_id`` of a floor the caller may read (or change); 404
    when it is not a plan of that floor."""
    await _require_floor(request, floor_id, write=write)
    plan = await db.get_geo_floor_plan(floor_id, plan_id)
    if not plan:
        raise HTTPException(404, _PLAN_NOT_FOUND)
    return plan


@router.post("/api/geo/floors/{floor_id}/image", openapi_extra=FILE_UPLOAD_OPENAPI)
@scoped("floor")
async def upload_floor_image_api(floor_id: int, request: Request):
    """Replace the main plan's image, or add the floor's first plan (named
    after the file) when it has none. Multipart form field ``file``, read
    only after the caller is checked (``shared.uploaded_file``)."""
    await _require_floor(request, floor_id, write=True)
    async with uploaded_file(request) as file:
        data, content_type = await _read_image_upload(file)
        name = plan_name_from_filename(file.filename)
    try:
        filename = await save_floor_image(floor_id, data, content_type, plan_name=name)
    except FloorImageError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    await _geo_audit(request, "geo_floor_image_upload", f"Uploaded floor plan for floor id={floor_id}")
    return {"ok": True, "filename": filename}


@router.get("/api/geo/floors/{floor_id}/image")
@scoped("floor")
async def get_floor_image_api(floor_id: int, request: Request = None):  # type: ignore[assignment]
    floor = await _require_floor(request, floor_id)
    return _image_response(floor.get("image_filename"))


@router.post("/api/geo/floors/{floor_id}/plans", status_code=201, openapi_extra=FILE_UPLOAD_OPENAPI)
@scoped("floor")
async def create_floor_plan_api(
    floor_id: int,
    request: Request,
    name: str | None = Query(default=None, max_length=PLAN_NAME_MAX + 50),
):
    """Add a plan to the floor (multipart form field ``file``, read only
    after the caller is checked). ``name`` left out: the upload's file name
    (``Plan N`` without one), made free with `` (2)`` ... when used."""
    await _require_floor(request, floor_id, write=True)
    explicit = None
    if name is not None:
        try:
            explicit = _clean_plan_name(name)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
    async with uploaded_file(request) as file:
        data, content_type = await _read_image_upload(file)
        auto = plan_name_from_filename(file.filename)
    try:
        plan = await add_floor_plan(
            floor_id, data, content_type, explicit if explicit is not None else auto, auto_name=explicit is None
        )
    except FloorImageError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    if plan is None:
        raise HTTPException(404, _FLOOR_NOT_FOUND)
    await _geo_audit(
        request, "geo_floor_plan_create", f"Added floor plan '{plan['name']}' (id={plan['id']}) to floor id={floor_id}"
    )
    return plan


@router.put("/api/geo/floors/{floor_id}/plans/{plan_id}")
@scoped("floor")
async def update_floor_plan_api(floor_id: int, plan_id: int, body: GeoFloorPlanUpdate, request: Request):
    """Rename a plan and/or make it the floor's main plan."""
    await _require_plan(request, floor_id, plan_id, write=True)
    try:
        plan = await db.update_geo_floor_plan(floor_id, plan_id, name=body.name, main=bool(body.main))
    except ValueError as exc:
        # The database layer's own message: the name is used on the floor.
        raise HTTPException(409, str(exc)) from None
    if plan is None:
        raise HTTPException(404, _PLAN_NOT_FOUND)
    changes = [f"name '{body.name}'"] if body.name is not None else []
    if body.main:
        changes.append("main plan")
    await _geo_audit(
        request,
        "geo_floor_plan_update",
        f"Updated floor plan id={plan_id} of floor id={floor_id}: " + ", ".join(changes),
    )
    return plan


@router.post("/api/geo/floors/{floor_id}/plans/{plan_id}/image", openapi_extra=FILE_UPLOAD_OPENAPI)
@scoped("floor")
async def upload_floor_plan_image_api(floor_id: int, plan_id: int, request: Request):
    """Replace a plan's image (multipart form field ``file``, read only
    after the caller is checked); its pins stay."""
    await _require_plan(request, floor_id, plan_id, write=True)
    async with uploaded_file(request) as file:
        data, content_type = await _read_image_upload(file)
    try:
        plan = await replace_floor_plan_image(floor_id, plan_id, data, content_type)
    except FloorImageError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    if plan is None:
        raise HTTPException(404, _PLAN_NOT_FOUND)
    await _geo_audit(
        request, "geo_floor_plan_image_upload", f"Replaced the image of floor plan id={plan_id} of floor id={floor_id}"
    )
    return plan


@router.get("/api/geo/floors/{floor_id}/plans/{plan_id}/image")
@scoped("floor")
async def get_floor_plan_image_api(floor_id: int, plan_id: int, request: Request = None):  # type: ignore[assignment]
    plan = await _require_plan(request, floor_id, plan_id)
    return _image_response(plan.get("image_filename"))


@router.delete("/api/geo/floors/{floor_id}/plans/{plan_id}")
@scoped("floor")
async def delete_floor_plan_api(floor_id: int, plan_id: int, request: Request):
    """Delete a plan and its pins; the next plan becomes the main one."""
    await _require_plan(request, floor_id, plan_id, write=True)
    plan = await delete_floor_plan(floor_id, plan_id)
    if plan is None:
        raise HTTPException(404, _PLAN_NOT_FOUND)
    await _geo_audit(
        request, "geo_floor_plan_delete", f"Deleted floor plan '{plan['name']}' (id={plan_id}) of floor id={floor_id}"
    )
    return {"ok": True}


# ── Device placements ─────────────────────────────────────────────────────────


async def _pin_plan(floor_id: int, plan_id: int | None) -> int:
    """The plan of the floor a pin request means: ``plan_id`` when it is a
    plan of the floor (0 only on a floor without plans), the main plan (0
    without one) when left out; 404 otherwise."""
    resolved = await db.get_geo_pin_plan_id(floor_id, plan_id)
    if resolved is None:
        raise HTTPException(404, _PLAN_NOT_FOUND)
    return resolved


@router.get("/api/geo/floors/{floor_id}/placements")
@scoped("floor")
async def get_floor_placements_api(
    floor_id: int,
    request: Request = None,  # type: ignore[assignment]
    plan_id: int | None = Query(default=None, ge=0),
):
    """The pins of one plan of the floor (left out: the main plan)."""
    await _require_floor(request, floor_id)
    placements = await db.get_geo_placements(floor_id, await _pin_plan(floor_id, plan_id))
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
    plan_id = await _pin_plan(floor_id, body.plan_id)
    placement = await db.upsert_geo_placement(floor_id, host_id, body.x_pct, body.y_pct, plan_id)
    if placement is None:
        # The plan or the floor went meanwhile.
        raise HTTPException(404, _PLAN_NOT_FOUND)
    await _geo_audit(
        request,
        "geo_placement_upsert",
        f"Placed host id={host_id} on floor id={floor_id} plan id={plan_id} at ({body.x_pct:.3f}, {body.y_pct:.3f})",
    )
    return placement


@router.delete("/api/geo/floors/{floor_id}/placements/{host_id}")
@scoped("host")
async def delete_floor_placement_api(
    floor_id: int,
    host_id: int,
    request: Request,
    plan_id: int | None = Query(default=None, ge=0),
):
    if (await request_scope(request)).restricted:
        # An unreadable floor or host answers like a missing placement.
        await _require_floor(request, floor_id, not_found="Placement not found")
        await require_host(request, host_id, write=True, not_found="Placement not found")
    pin_plan = await _pin_plan(floor_id, plan_id)
    removed = await db.delete_geo_placement(floor_id, host_id, pin_plan)
    if not removed:
        raise HTTPException(404, "Placement not found")
    await _geo_audit(
        request, "geo_placement_delete", f"Removed host id={host_id} from floor id={floor_id} plan id={pin_plan}"
    )
    return {"ok": True}
