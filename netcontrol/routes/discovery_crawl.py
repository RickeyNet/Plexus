"""Admin routes of the CDP / LLDP discovery crawl (``netcontrol.discovery_crawl``,
docs/discovery-crawl.md): its setting and last summary, a crawl now, and the
review list of what it found, whose finds an admin adds to an inventory
group or dismisses. Mounted admin-only in ``netcontrol.app``.

- ``GET /api/admin/discovery-crawl``: the setting (with the seed devices'
  names) and the last crawl's summary.
- ``PUT /api/admin/discovery-crawl``: save the setting; ``seed_hosts`` names
  seed devices by inventory name or address.
- ``POST /api/admin/discovery-crawl/run-now``: crawl now, in the background.
- ``GET /api/admin/discovery-crawl/finds?status=new``: the review list.
- ``POST /api/admin/discovery-crawl/finds/add``: add finds to a group.
- ``POST /api/admin/discovery-crawl/finds/dismiss`` and ``.../restore``.
"""

from __future__ import annotations

import asyncio

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import netcontrol.routes.state as state
from netcontrol import discovery_crawl as crawl
from netcontrol.managed_targets import address_writer_id
from netcontrol.object_scope import scoped
from netcontrol.routes.shared import _audit, _corr_id, _session_user, supervise_task
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.discovery_crawl.routes")

router = APIRouter(prefix="/api/admin/discovery-crawl")

_MAX_IDS = 1000


class CrawlSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    interval_hours: int = Field(default=24, ge=1, le=state.DISCOVERY_CRAWL_MAX_HOURS)
    seed_hosts: list[str] = Field(default_factory=list, max_length=state.DISCOVERY_CRAWL_MAX_SEEDS)
    seed_group_ids: list[int] = Field(default_factory=list, max_length=state.DISCOVERY_CRAWL_MAX_SEEDS)
    max_hops: int = Field(default=2, ge=1, le=state.DISCOVERY_CRAWL_MAX_HOPS)
    address_ranges: list[str] = Field(default_factory=list, max_length=state.DISCOVERY_CRAWL_MAX_RANGES)
    max_devices: int = Field(default=200, ge=1, le=state.DISCOVERY_CRAWL_MAX_DEVICES)


class FindIds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[int] = Field(min_length=1, max_length=_MAX_IDS)


class AddFinds(FindIds):
    group_id: int
    device_type: str = Field(default="unknown", min_length=1, max_length=64)


async def _seed_hosts(host_ids: list[int]) -> list[dict]:
    hosts = {int(h["id"]): h for h in await db.get_hosts_by_ids(list(host_ids))}
    return [
        {"id": hid, "hostname": hosts[hid].get("hostname") or "", "ip_address": hosts[hid].get("ip_address") or ""}
        for hid in host_ids
        if hid in hosts
    ]


async def _settings_payload() -> dict:
    cfg = dict(state.DISCOVERY_CRAWL_CONFIG)
    return {
        "config": {**cfg, "seed_hosts": await _seed_hosts(list(cfg.get("seed_host_ids") or []))},
        "status": await crawl.get_status(),
    }


async def _resolve_seed_hosts(names: list[str]) -> list[int]:
    """Inventory host ids for seed devices named by hostname (any case) or
    address; 400 naming the first one the inventory does not have."""
    wanted = [n.strip() for n in names if n and n.strip()]
    if not wanted:
        return []
    hosts = await db.get_all_hosts(thin=True)
    by_key: dict[str, int] = {}
    for h in hosts:
        for key in (str(h.get("ip_address") or "").strip(), str(h.get("hostname") or "").strip().lower()):
            if key:
                by_key.setdefault(key, int(h["id"]))
    ids: list[int] = []
    for name in wanted:
        hid = by_key.get(name) or by_key.get(name.lower())
        if hid is None:
            raise HTTPException(400, f"No inventory device is named {name[:100]}")
        if hid not in ids:
            ids.append(hid)
    return ids


@router.get("")
@scoped("admin")
async def get_crawl(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await _settings_payload()


@router.put("")
@scoped("admin")
async def update_crawl(body: CrawlSettings, request: Request) -> dict:
    data = body.model_dump()
    data["seed_host_ids"] = await _resolve_seed_hosts(data.pop("seed_hosts"))
    known_groups = {int(g["id"]) for g in await db.get_all_groups()}
    missing = [g for g in data["seed_group_ids"] if g not in known_groups]
    if missing:
        raise HTTPException(404, "Group not found")
    try:
        cfg = state._sanitize_discovery_crawl_config(data, strict=True)
    except ValueError:
        raise HTTPException(400, "Each address range must be an address or network, such as 192.0.2.0/24") from None
    state.DISCOVERY_CRAWL_CONFIG = cfg
    await db.set_auth_setting("discovery_crawl", cfg)
    crawl.wake_discovery_crawl()
    await _audit(
        "inventory",
        "discovery_crawl.settings",
        user=_session_user(request),
        detail=(
            f"enabled={cfg['enabled']} seeds={len(cfg['seed_host_ids'])} hosts, "
            f"{len(cfg['seed_group_ids'])} groups hops={cfg['max_hops']} ranges={len(cfg['address_ranges'])}"
        ),
        correlation_id=_corr_id(request),
    )
    return await _settings_payload()


async def _crawl_now() -> None:
    try:
        await crawl.run_crawl()
    except RuntimeError:
        pass  # a scheduled crawl started first


@router.post("/run-now", status_code=202)
@scoped("admin")
async def run_crawl_now(request: Request) -> dict:
    """Crawl now, in the background; the summary shows when it is done."""
    if crawl.RUN_LOCK.locked():
        raise HTTPException(409, "A discovery crawl is already running")
    supervise_task(asyncio.create_task(_crawl_now()), "discovery-crawl")
    await _audit(
        "inventory",
        "discovery_crawl.run",
        user=_session_user(request),
        correlation_id=_corr_id(request),
    )
    return {"started": True}


@router.get("/finds")
@scoped("admin")
async def list_finds(status: str | None = Query(default="new")) -> dict:
    if status and status not in db.FIND_STATUSES and status != "all":
        raise HTTPException(400, "Unknown status")
    finds = await db.list_discovery_crawl_finds(None if status in (None, "", "all") else status)
    return {"finds": finds}


async def _require_finds(ids: list[int]) -> list[dict]:
    finds = await db.get_discovery_crawl_finds(ids)
    if len(finds) != len(set(ids)):
        raise HTTPException(404, "Find not found")
    return finds


@router.post("/finds/add")
@scoped("admin")
async def add_finds(body: AddFinds, request: Request) -> dict:
    """Add the finds to the group: each becomes an inventory host (or
    matches the one the group already has) and is marked added."""
    from netcontrol.routes.inventory import _invalidate_topology_cache, _software_changed, _sync_group_hosts

    if not await db.get_group(body.group_id):
        raise HTTPException(404, "Group not found")
    finds = await _require_finds(body.ids)
    entries = [
        {
            "ip_address": f["ip_address"],
            "hostname": f.get("hostname") or "",
            "device_type": body.device_type,
            "status": "online" if int(f.get("snmp_answered") or 0) == 1 else "unknown",
            "discovery": {"protocol": "snmp" if int(f.get("snmp_answered") or 0) == 1 else "cdp-lldp"},
        }
        for f in finds
    ]
    result = await _sync_group_hosts(
        body.group_id,
        entries,
        remove_absent=False,
        address_confirmed=True,
        address_set_by=await address_writer_id(request),
    )
    index = await db.get_host_ip_index(body.group_id)
    host_ids = {int(f["id"]): index[f["ip_address"]] for f in finds if f["ip_address"] in index}
    await db.set_discovery_crawl_find_status(list(host_ids), "added", host_ids=host_ids)
    if result.get("added") or result.get("updated"):
        _invalidate_topology_cache()
        try:
            await _software_changed()
        except Exception as exc:  # noqa: BLE001 - the hosts are stored
            LOGGER.warning("discovery crawl: software refresh failed: %s", type(exc).__name__)
    await _audit(
        "inventory",
        "discovery_crawl.add",
        user=_session_user(request),
        detail=f"group_id={body.group_id} finds={len(finds)} added={result.get('added', 0)}",
        correlation_id=_corr_id(request),
    )
    return {
        "group_id": body.group_id,
        "added": result.get("added", 0),
        "matched": len(host_ids) - int(result.get("added", 0) or 0),
        "not_added": [int(f["id"]) for f in finds if int(f["id"]) not in host_ids],
    }


async def _set_status(body: FindIds, request: Request, status: str, action: str) -> dict:
    finds = await _require_finds(body.ids)
    changed = await db.set_discovery_crawl_find_status([int(f["id"]) for f in finds], status)
    await _audit(
        "inventory",
        f"discovery_crawl.{action}",
        user=_session_user(request),
        detail=f"finds={changed}",
        correlation_id=_corr_id(request),
    )
    return {"changed": changed}


@router.post("/finds/dismiss")
@scoped("admin")
async def dismiss_finds(body: FindIds, request: Request) -> dict:
    return await _set_status(body, request, "dismissed", "dismiss")


@router.post("/finds/restore")
@scoped("admin")
async def restore_finds(body: FindIds, request: Request) -> dict:
    """Put dismissed finds back on the review list."""
    return await _set_status(body, request, "new", "restore")
