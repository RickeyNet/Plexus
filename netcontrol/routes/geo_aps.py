"""geo_aps.py - AP planner API: Wi-Fi access points on floor plans and the
Meraki floor plan import.

Mounted next to geolocation under the ``floor-plan`` feature (reads need
it, changes ``floor-plan.write``). Object scope: a floor's APs follow the
``floor`` model exactly as ``geolocation.py`` checks it (read for GET,
write for every change); an unreadable floor answers like an unknown one.

The live state of an AP (``status``, ``clients``, ``utilization``) is read
from the newest topology snapshot of its source, without a Meraki call, for
callers who may read sources (the ``topology`` feature, unrestricted); for
others it is empty. The ``/api/geo/meraki`` routes need the ``topology``
feature as well; a Meraki source is no inventory object, so a scoped caller
sees no networks and cannot import (as on ``/api/sources``). The same holds
for the imported networks of a site (``/api/geo/ap-sources``: their Sync
and auto-sync settings). Imports and Syncs run as background jobs
(``background_jobs``), one per source at a time
(``ap_planner.RUNNING_IMPORTS``, shared with the auto-sync after each
collection); the logic is ``netcontrol/ap_planner.py``. The APs that need a
location (``/api/geo/aps/pending``, a Dashboard task) follow the floor
scope. A name given in Plexus stays over every import: ``vendor_name`` is the
Meraki one, ``name_state`` how the two compare, and ``name_choice`` (PUT)
picks one. Every change is audited under the ``geolocation`` category.

Endpoints:
  GET    /api/geo/floors/{floor_id}/aps
  POST   /api/geo/floors/{floor_id}/aps
  PUT    /api/geo/floors/{floor_id}/aps/{ap_id}
  DELETE /api/geo/floors/{floor_id}/aps/{ap_id}
  POST   /api/geo/floors/{floor_id}/aps/{ap_id}/reset-position
  POST   /api/geo/floors/{floor_id}/aps/auto-place
  GET    /api/geo/aps/pending
  GET    /api/geo/meraki/networks
  POST   /api/geo/meraki/import
  GET    /api/geo/meraki/import/{job_id}
  PUT    /api/geo/ap-sources/{source_id}
  DELETE /api/geo/ap-sources/{source_id}
  POST   /api/geo/ap-sources/{source_id}/sync
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from netcontrol import ap_planner
from netcontrol.object_scope import refuse_scoped, request_scope, scoped, sql_condition
from netcontrol.routes import background_jobs
from netcontrol.routes.geolocation import _geo_audit, _require_floor
from netcontrol.routes.shared import _audit, _corr_id, _session_user, caller_features, require_any_feature
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.geolocation")

router = APIRouter()

_AP_NOT_FOUND = "Access point not found"
_JOB_KIND = "geo-meraki-import"
_JOB_NOT_FOUND = "Import job not found (it may have expired)"
_ORG_NOT_FOUND = "Meraki organization not found"
_SOURCE_NOT_FOUND = "Imported network not found"
_IMPORT_RUNNING = "A floor plan import is already running for this organization"
# org_ref -> job_id of the import running for that source (shared with the
# auto-sync after a collection).
_running_imports = ap_planner.RUNNING_IMPORTS
_SERIAL_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_NETWORK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


# ── Bodies ────────────────────────────────────────────────────────────────────


class RadioBody(BaseModel):
    """A planned radio. ``channel``, ``width_mhz`` and ``power_dbm`` null:
    not planned (automatic)."""

    band: Literal["2.4", "5", "6"]
    enabled: bool = True
    channel: int | None = None
    width_mhz: int | None = None
    power_dbm: float | None = None

    @model_validator(mode="after")
    def _valid(self) -> RadioBody:
        problem = ap_planner.radio_problem(self.model_dump())
        if problem:
            raise ValueError(problem)
        return self


def _radios(radios: list[RadioBody] | None) -> list[RadioBody] | None:
    if radios is not None:
        problem = ap_planner.radios_problem([r.model_dump() for r in radios])
        if problem:
            raise ValueError(problem)
    return radios


def _name(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise ValueError("name must not be blank")
    return value


class ApCreate(BaseModel):
    """A planned AP. With ``x_pct`` and ``y_pct`` it is placed (locked,
    source ``manual``); without, it waits in the tray."""

    name: str = Field(..., min_length=1, max_length=200)
    serial: str | None = Field(default=None, max_length=64)
    x_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    y_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    radios: list[RadioBody] = Field(default_factory=list, max_length=3)
    notes: str = Field(default="", max_length=2000)

    _clean_name = field_validator("name")(_name)
    _clean_radios = field_validator("radios")(_radios)

    @field_validator("serial")
    @classmethod
    def _serial(cls, value: str | None) -> str | None:
        value = (value or "").strip().upper()
        if not value:
            return None
        if not _SERIAL_RE.match(value):
            raise ValueError("serial may hold letters, digits and dashes only")
        return value

    @model_validator(mode="after")
    def _both(self) -> ApCreate:
        if (self.x_pct is None) != (self.y_pct is None):
            raise ValueError("give both x_pct and y_pct, or neither")
        return self


class ApUpdate(BaseModel):
    """A key left out keeps its value. ``x_pct`` and ``y_pct`` together:
    numbers place the AP (source ``manual``, locked, no longer to review),
    nulls put it back in the tray (locked, so an import leaves it there).
    ``locked`` set explicitly wins. ``needs_review`` false confirms the
    location. ``floor_id`` moves the AP to another floor of the same site,
    unplaced and locked (``x_pct``/``y_pct`` sent too place it there).
    ``name_choice`` (not with ``name``) settles a name that differs from
    the Meraki one: ``meraki`` takes that, ``plexus`` keeps the AP's own,
    until Meraki renames the AP again."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    name_choice: Literal["meraki", "plexus"] | None = None
    x_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    y_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    radios: list[RadioBody] | None = Field(default=None, max_length=3)
    notes: str | None = Field(default=None, max_length=2000)
    locked: bool | None = None
    needs_review: bool | None = None
    floor_id: int | None = Field(default=None, ge=1)

    _clean_name = field_validator("name")(_name)
    _clean_radios = field_validator("radios")(_radios)

    @field_validator("needs_review")
    @classmethod
    def _review(cls, value: bool | None) -> bool | None:
        if value:
            raise ValueError("needs_review can only be cleared (false)")
        return value

    @model_validator(mode="after")
    def _both(self) -> ApUpdate:
        sent = self.model_fields_set
        if ("x_pct" in sent) != ("y_pct" in sent) or (self.x_pct is None) != (self.y_pct is None):
            raise ValueError("give both x_pct and y_pct, or neither")
        return self

    @model_validator(mode="after")
    def _one_name(self) -> ApUpdate:
        if self.name is not None and self.name_choice is not None:
            raise ValueError("give name or name_choice, not both")
        return self


class MerakiImportBody(BaseModel):
    org_ref: int
    network_id: str = Field(..., min_length=1, max_length=64)
    site_id: int | None = None
    fallback_floor_id: int | None = None
    read_radios: bool = True
    auto_sync: bool = True

    @field_validator("network_id")
    @classmethod
    def _network(cls, value: str) -> str:
        value = value.strip()
        if not _NETWORK_ID_RE.match(value):
            raise ValueError("network_id is a Meraki network ID such as N_1234 or L_1234")
        return value


class ApSourceUpdate(BaseModel):
    """The settings of an imported network; a key left out keeps its value,
    ``fallback_floor_id`` null clears it."""

    auto_sync: bool | None = None
    fallback_floor_id: int | None = None
    read_radios: bool | None = None


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _require_ap(floor_id: int, ap_id: int) -> dict:
    ap = await db.get_geo_ap(ap_id)
    if not ap or int(ap["floor_id"]) != int(floor_id):
        raise HTTPException(404, _AP_NOT_FOUND)
    return ap


async def _reads_sources(request: Request) -> bool:
    """Whether the caller may see what the topology sources report."""
    features = await caller_features(request)
    if features is not None and "topology" not in features:
        return False
    return (await request_scope(request)).unrestricted


async def _live_state(request: Request, aps: list[dict]) -> dict[tuple[int | None, str], dict]:
    """``{(org_ref, serial): wireless item}`` from the newest snapshots
    (``(None, serial)`` keys too, for planned APs that name a serial)."""
    with_serial = [ap for ap in aps if ap.get("serial")]
    if not with_serial or not await _reads_sources(request):
        return {}
    refs = {int(ap["org_ref"]) for ap in with_serial if ap.get("org_ref") is not None}
    every_source = any(ap.get("org_ref") is None for ap in with_serial)
    try:
        sections = await db.get_latest_wireless_sections(None if every_source else refs)
    except Exception as exc:  # noqa: BLE001 - the live state is optional
        LOGGER.warning("ap planner: could not read the wireless snapshot sections: %s", redact_value(str(exc)))
        return {}
    out: dict[tuple[int | None, str], dict] = {}
    for org_ref, items in sections.items():
        for item in items:
            serial = str(item.get("serial") or "").upper()
            if serial:
                out[(org_ref, serial)] = item
                out.setdefault((None, serial), item)
    return out


def _serialize(ap: dict, live: dict[tuple[int | None, str], dict]) -> dict[str, Any]:
    serial = ap.get("serial") or None
    item = live.get((ap.get("org_ref"), serial or "")) if serial else None
    if item is None and serial and ap.get("org_ref") is None:
        item = live.get((None, serial))
    item = item or {}
    clients = item.get("clients")
    return {
        "id": ap["id"],
        "floor_id": ap["floor_id"],
        "org_ref": ap.get("org_ref"),
        "serial": serial,
        "name": ap.get("name") or "",
        "vendor_name": ap["vendor_name"],
        "name_state": ap_planner.name_state(ap),
        "model": ap.get("model") or "",
        "mac": ap.get("mac") or "",
        "x_pct": ap.get("x_pct"),
        "y_pct": ap.get("y_pct"),
        "position_source": ap.get("position_source"),
        "locked": bool(ap.get("locked")),
        "lat": ap.get("lat"),
        "lng": ap.get("lng"),
        "radios": ap.get("radios") or [],
        "observed": ap.get("observed") or [],
        "observed_at": ap.get("observed_at"),
        "rf_profile": ap.get("rf_profile") or "",
        "notes": ap.get("notes") or "",
        "needs_review": bool(ap.get("needs_review")),
        "status": str(item.get("status") or ""),
        "clients": clients if isinstance(clients, int) and not isinstance(clients, bool) else None,
        "utilization": [
            {"band": str(b.get("band") or ""), "label": str(b.get("label") or ""), "utilization": b.get("utilization")}
            for b in item.get("bands") or []
            if isinstance(b, dict)
        ],
        "created_at": ap.get("created_at"),
        "updated_at": ap.get("updated_at"),
    }


async def _one(request: Request, ap: dict | None) -> dict[str, Any]:
    if ap is None:
        raise HTTPException(404, _AP_NOT_FOUND)
    return _serialize(ap, await _live_state(request, [ap]))


# ── Access points ─────────────────────────────────────────────────────────────


@router.get("/api/geo/floors/{floor_id}/aps")
@scoped("floor")
async def list_floor_aps_api(floor_id: int, request: Request):
    await _require_floor(request, floor_id)
    aps = await db.list_geo_aps(floor_id)
    live = await _live_state(request, aps)
    return [_serialize(ap, live) for ap in aps]


@router.post("/api/geo/floors/{floor_id}/aps", status_code=201)
@scoped("floor")
async def create_floor_ap_api(floor_id: int, body: ApCreate, request: Request):
    await _require_floor(request, floor_id, write=True)
    placed = body.x_pct is not None
    try:
        ap = await db.create_geo_ap(
            floor_id,
            serial=body.serial,
            name=body.name,
            x_pct=body.x_pct,
            y_pct=body.y_pct,
            position_source="manual" if placed else None,
            locked=placed,
            radios=[r.model_dump() for r in body.radios],
            notes=body.notes,
        )
    except ValueError:
        raise HTTPException(409, db.GEO_AP_DUPLICATE_SERIAL) from None
    await _geo_audit(request, "geo_ap_create", f"Added AP '{body.name}' (id={ap['id']}) to floor id={floor_id}")
    return await _one(request, ap)


@router.put("/api/geo/floors/{floor_id}/aps/{ap_id}")
@scoped("floor")
async def update_floor_ap_api(floor_id: int, ap_id: int, body: ApUpdate, request: Request):
    floor = await _require_floor(request, floor_id, write=True)
    current = await _require_ap(floor_id, ap_id)
    sent = body.model_fields_set
    fields: dict[str, Any] = {}
    if body.floor_id is not None and body.floor_id != floor_id:
        # A move: write on both floors, within the site, unplaced and locked.
        target = await _require_floor(request, body.floor_id, write=True)
        if int(target["site_id"]) != int(floor["site_id"]):
            raise HTTPException(422, "An access point moves only to another floor of the same site")
        fields.update(floor_id=body.floor_id, x_pct=None, y_pct=None, position_source=None, locked=True)
    if body.name is not None:
        fields["name"] = body.name
        if body.name == current["vendor_name"]:
            fields["vendor_name_kept"] = ""
    elif body.name_choice is not None:
        if not current["vendor_name"]:
            raise HTTPException(422, "Meraki has not reported a name for this access point")
        if body.name_choice == "meraki":
            fields.update(name=current["vendor_name"], vendor_name_kept="")
        else:
            fields["vendor_name_kept"] = current["vendor_name"]
    if "x_pct" in sent:
        placed = body.x_pct is not None
        fields.update(
            x_pct=body.x_pct,
            y_pct=body.y_pct,
            position_source="manual" if placed else None,
            locked=True,
        )
        if placed:
            fields["needs_review"] = False
    if body.radios is not None:
        fields["radios"] = [r.model_dump() for r in body.radios]
    if body.notes is not None:
        fields["notes"] = body.notes
    if body.locked is not None:
        fields["locked"] = body.locked
    if body.needs_review is False:
        fields["needs_review"] = False
    try:
        ap = await db.update_geo_ap(ap_id, **fields)
    except ValueError:
        raise HTTPException(409, db.GEO_AP_DUPLICATE_SERIAL) from None
    if "needs_review" in fields:
        # Placed or confirmed: the site's alert closes with its last new AP.
        await ap_planner.resolve_new_ap_alert(int(floor["site_id"]))
    moved = f", moved to floor id={body.floor_id}" if "floor_id" in fields else ""
    await _geo_audit(
        request,
        "geo_ap_update",
        f"Updated AP id={ap_id} on floor id={floor_id} ({', '.join(sorted(fields)) or 'no change'}){moved}",
    )
    return await _one(request, ap)


@router.delete("/api/geo/floors/{floor_id}/aps/{ap_id}", status_code=204)
@scoped("floor")
async def delete_floor_ap_api(floor_id: int, ap_id: int, request: Request):
    floor = await _require_floor(request, floor_id, write=True)
    ap = await _require_ap(floor_id, ap_id)
    await db.delete_geo_ap(ap_id)
    if ap.get("needs_review"):
        await ap_planner.resolve_new_ap_alert(int(floor["site_id"]))
    await _geo_audit(request, "geo_ap_delete", f"Removed AP '{ap.get('name')}' (id={ap_id}) from floor id={floor_id}")
    return Response(status_code=204)


@router.post("/api/geo/floors/{floor_id}/aps/auto-place")
@scoped("floor")
async def auto_place_floor_aps_api(floor_id: int, request: Request):
    floor = await _require_floor(request, floor_id, write=True)
    result = await ap_planner.auto_place(floor)
    await _geo_audit(
        request,
        "geo_ap_auto_place",
        f"Auto-placed {result['placed']} APs on floor id={floor_id} (method {result['method'] or 'none'})",
    )
    return result


@router.post("/api/geo/floors/{floor_id}/aps/{ap_id}/reset-position")
@scoped("floor")
async def reset_floor_ap_position_api(floor_id: int, ap_id: int, request: Request):
    floor = await _require_floor(request, floor_id, write=True)
    ap = await _require_ap(floor_id, ap_id)
    updated = await ap_planner.reset_position(floor, ap)
    await _geo_audit(request, "geo_ap_reset_position", f"Reset the position of AP id={ap_id} on floor id={floor_id}")
    return await _one(request, updated)


@router.get("/api/geo/aps/pending")
@scoped("list")
async def list_pending_aps_api(request: Request):
    """The imported APs that need a location, per site (a Dashboard task):
    new ones a later import found (``new``) and unlocked ones with no
    position (``unplaced``), on the floors the caller may read."""
    return await db.list_pending_geo_aps(await sql_condition("floor", request, alias="f"))


# ── Meraki import ─────────────────────────────────────────────────────────────


@router.get("/api/geo/meraki/networks")
@scoped("list")
async def list_meraki_floor_networks_api(request: Request):
    """The Meraki sources and their networks, from the newest snapshot of
    each (no Meraki call). A scoped caller sees none."""
    await require_any_feature(request, "topology")
    if (await request_scope(request)).restricted:
        return []
    out = []
    for row in await db.list_meraki_snapshot_networks():
        demo = ap_planner.is_sample_source({"name": row["org_name"], "has_api_key": row["has_api_key"]})
        if not row["has_api_key"] and not demo:
            continue  # nothing to import with
        out.append(
            {
                "org_ref": row["org_ref"],
                "org_name": row["org_name"],
                "snapshot_at": row["snapshot_at"],
                "demo": demo,
                "networks": row["networks"],
            }
        )
    return out


async def _run_import(
    job_id: str, org: dict, network_id: str, options: dict[str, Any], user: str, correlation_id: str, action: str
) -> None:
    def progress(fields: dict) -> None:
        background_jobs.update_progress(job_id, **fields)

    try:
        result = await ap_planner.import_meraki_network(org, network_id, **options, user=user, progress=progress)
    except ap_planner.ImportFailedError as exc:
        background_jobs.finish_job(job_id, "failed", error=exc.message)
        return
    except Exception as exc:  # noqa: BLE001 - the job must always reach a terminal state
        background_jobs.finish_job(job_id, "failed", error=ap_planner.import_failure_message(exc))
        return
    finally:
        _running_imports.pop(org["id"], None)
    background_jobs.finish_job(job_id, "partial" if result["warnings"] else "completed", result=result)
    await _audit(
        "geolocation",
        action,
        user=user,
        detail=(
            f"Imported Meraki network {network_id} of org_ref={org['id']} into site id={result['site_id']}: "
            f"{ap_planner.outcome_summary(result)}"
        ),
        correlation_id=correlation_id,
    )


async def _importable_org(org_ref: int) -> dict:
    org = await db.get_meraki_org(org_ref)
    if not org or str(org.get("provider") or "meraki") != "meraki":
        raise HTTPException(404, _ORG_NOT_FOUND)
    if not org.get("has_api_key") and not ap_planner.is_sample_source(org):
        raise HTTPException(400, "No API key is stored for this organization")
    return org


def _start_import(request: Request, org: dict, network_id: str, options: dict[str, Any], action: str) -> str:
    """Start an import job of the source, or 409 while one runs. No await:
    the check-then-set of the guard is atomic under asyncio."""
    if org["id"] in _running_imports:
        raise HTTPException(409, _IMPORT_RUNNING)
    job = background_jobs.create_job(_JOB_KIND, {"phase": "starting", "done": 0, "total": 0})
    _running_imports[org["id"]] = job["job_id"]
    supervise_task(
        asyncio.create_task(
            _run_import(job["job_id"], org, network_id, options, _session_user(request), _corr_id(request), action)
        ),
        "geo-meraki-import",
    )
    return str(job["job_id"])


@router.post("/api/geo/meraki/import", status_code=202)
@scoped("refused")
async def start_meraki_floor_import_api(body: MerakiImportBody, request: Request):
    """Import a Meraki network's floor plans, AP positions and radios as a
    background job. Poll ``/api/geo/meraki/import/{job_id}``."""
    await require_any_feature(request, "topology")
    await refuse_scoped(request)
    org = await _importable_org(body.org_ref)
    if body.site_id is not None and not await db.get_geo_site(body.site_id):
        raise HTTPException(404, "Site not found")
    if body.fallback_floor_id is not None and not await db.get_geo_floor(body.fallback_floor_id):
        raise HTTPException(404, "Floor not found")
    options = {
        "site_id": body.site_id,
        "fallback_floor_id": body.fallback_floor_id,
        "read_radios": body.read_radios,
        "auto_sync": body.auto_sync,
    }
    job_id = _start_import(request, org, body.network_id, options, "geo_meraki_import")
    await _geo_audit(
        request,
        "geo_meraki_import_start",
        f"Started the import of Meraki network {body.network_id} of org_ref={org['id']}",
    )
    return {"job_id": job_id}


@router.get("/api/geo/meraki/import/{job_id}")
@scoped("hidden")
async def get_meraki_floor_import_api(job_id: str, request: Request):
    await require_any_feature(request, "topology")
    job = background_jobs.get_job(job_id, _JOB_KIND)
    if job is None or (await request_scope(request)).restricted:
        raise HTTPException(404, _JOB_NOT_FOUND)
    progress = job["progress"]
    out: dict[str, Any] = {
        "job_id": job["job_id"],
        "status": job["status"],
        "progress": {
            "phase": str(progress.get("phase") or ""),
            "done": int(progress.get("done") or 0),
            "total": int(progress.get("total") or 0),
        },
        "started_at": job["started_at"],
        "finished_at": job["finished_at"],
    }
    if job["result"] is not None:
        out["result"] = job["result"]
    if job["error"]:
        out["error"] = job["error"]
    return out


# ── Imported networks of a site ───────────────────────────────────────────────


def _source_out(row: dict) -> dict[str, Any]:
    return {
        "id": row["id"],
        "org_ref": row["org_ref"],
        "org_name": row.get("org_name") or "",
        "network_id": row["network_id"],
        "network_name": row.get("network_name") or "",
        "fallback_floor_id": row.get("fallback_floor_id"),
        "read_radios": bool(row.get("read_radios")),
        "auto_sync": bool(row.get("auto_sync")),
        "last_synced_at": row.get("last_synced_at"),
        "last_status": row.get("last_status") or "",
        "last_message": row.get("last_message") or "",
    }


async def site_ap_sources(request: Request, site_id: int) -> list[dict[str, Any]]:
    """The imported networks of a site for its detail (``geolocation.py``):
    empty for a caller who may not read the sources."""
    if not await _reads_sources(request):
        return []
    return [_source_out(row) for row in await db.list_geo_ap_sources(site_id=site_id)]


async def _require_source(request: Request, source_id: int) -> dict:
    """An imported network, for a caller with the ``topology`` feature and
    no scope restriction (``403`` otherwise, like the import)."""
    await require_any_feature(request, "topology")
    await refuse_scoped(request)
    row = await db.get_geo_ap_source(source_id)
    if not row:
        raise HTTPException(404, _SOURCE_NOT_FOUND)
    return row


@router.put("/api/geo/ap-sources/{source_id}")
@scoped("refused")
async def update_ap_source_api(source_id: int, body: ApSourceUpdate, request: Request):
    await _require_source(request, source_id)
    sent = body.model_fields_set
    fields: dict[str, Any] = {}
    for key in ("auto_sync", "read_radios"):
        if getattr(body, key) is not None:
            fields[key] = getattr(body, key)
    if "fallback_floor_id" in sent:
        if body.fallback_floor_id is not None and not await db.get_geo_floor(body.fallback_floor_id):
            raise HTTPException(404, "Floor not found")
        fields["fallback_floor_id"] = body.fallback_floor_id
    row = await db.update_geo_ap_source(source_id, **fields)
    if row is None:
        raise HTTPException(404, _SOURCE_NOT_FOUND)
    await _geo_audit(
        request,
        "geo_ap_source_update",
        f"Updated imported Meraki network id={source_id} ({', '.join(sorted(fields)) or 'no change'})",
    )
    return _source_out(row)


@router.delete("/api/geo/ap-sources/{source_id}", status_code=204)
@scoped("refused")
async def delete_ap_source_api(source_id: int, request: Request):
    """Unlink the network from its site; its floors and APs stay, and the
    APs it added are no longer new (``ap_planner.unlink_network``)."""
    row = await _require_source(request, source_id)
    await ap_planner.unlink_network(row)
    await _geo_audit(
        request,
        "geo_ap_source_delete",
        f"Unlinked Meraki network {row['network_id']} of org_ref={row['org_ref']} from site id={row['site_id']}",
    )
    return Response(status_code=204)


@router.post("/api/geo/ap-sources/{source_id}/sync", status_code=202)
@scoped("refused")
async def sync_ap_source_api(source_id: int, request: Request):
    """Import the network again now with its settings (images refreshed,
    per-AP radio reads when the organization reads are refused). Poll
    ``/api/geo/meraki/import/{job_id}``."""
    row = await _require_source(request, source_id)
    org = await _importable_org(int(row["org_ref"]))
    options = {
        "site_id": int(row["site_id"]),
        "fallback_floor_id": row.get("fallback_floor_id"),
        "read_radios": bool(row["read_radios"]),
        "auto_sync": bool(row["auto_sync"]),
    }
    job_id = _start_import(request, org, row["network_id"], options, "geo_meraki_sync")
    await _geo_audit(
        request,
        "geo_meraki_sync_start",
        f"Started the Sync of Meraki network {row['network_id']} of org_ref={org['id']} (id={source_id})",
    )
    return {"job_id": job_id}
