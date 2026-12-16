"""
endpoint_tracking.py -- MAC tracking on its own schedule, the watch list, the
new-address rules and the free-port report (docs/network-tools.md).

Reads follow the read-only ``mac-tracking`` feature; changing the watch list
or a rule also needs ``inventory.write``, as a collection does. The schedule
(auth setting ``mac_tracking``) is an administrator's.

Object scope: a watch or rule looks at every switch, so both are for callers
who see the whole inventory: one limited to selected inventory groups gets an
empty list, 404 for any id and 403 on a create. The free-port report lists
the switches the caller can read.

The collection itself is ``netcontrol/routes/mac_tracking.py``, the alerts
``netcontrol/endpoint_watch.py``.
"""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import UTC, datetime, timedelta
from typing import Literal

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator

import netcontrol.routes.state as state
from netcontrol import endpoint_tracking as et, endpoint_watch
from netcontrol.csv_cells import csv_text_row
from netcontrol.integrations.meraki.clients import normalize_mac
from netcontrol.object_scope import group_filter, refuse_scoped, request_scope, require_group, require_host, scoped
from netcontrol.routes import mac_tracking
from netcontrol.routes.shared import _audit, _corr_id, _session_user, require_any_feature
from netcontrol.schedule_wake import ScheduleWake, run_on_schedule
from netcontrol.telemetry import configure_logging

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.endpoint_tracking")

WATCH_NOT_FOUND = "Watched address not found"
RULE_NOT_FOUND = "New-address rule not found"
MAX_WATCHES, MAX_RULES = 500, 50
MAX_FREE_PORT_DAYS = 365
REMOVED_BY = "auto-resolved (watch or rule changed)"

# The loop's heartbeat name (System health) and its claim (standby servers).
LOOP_NAME = "MAC tracking"
RUN_NAME = "mac_tracking"
CHECK_SECONDS = 60
SCHEDULE_WAKE = ScheduleWake()

Severity = Literal["info", "warning", "critical"]


# ── The collection schedule ──────────────────────────────────────────────────


async def scheduled_collection() -> bool:
    """Collect every switch when an interval has passed since the last
    scheduled run of any app process. False: not due, or a full collection
    is running."""
    interval = int(state.MAC_TRACKING_CONFIG["interval_seconds"])
    if mac_tracking.full_collection_running() or not await db.claim_scheduled_run(RUN_NAME, interval - 5):
        return False
    total = await mac_tracking.collect_fleet()
    LOGGER.info(
        "mac tracking: scheduled run read %d hosts, %d MACs, %d ARP entries, %d errors",
        total["hosts_collected"],
        total["macs_found"],
        total["arps_found"],
        len(total["errors"]),
    )
    return True


async def mac_tracking_loop() -> None:
    """Look every ``CHECK_SECONDS``, and at once when the setting changes,
    whether a scheduled collection is due."""
    await run_on_schedule(
        SCHEDULE_WAKE,
        lambda: CHECK_SECONDS,
        lambda: bool(state.MAC_TRACKING_CONFIG.get("enabled")),
        lambda: scheduled_collection(),
        name=LOOP_NAME,
        pass_on_wake=True,
    )


class ScheduleBody(BaseModel):
    enabled: bool
    interval_seconds: int = Field(ge=state.MAC_TRACKING_MIN_INTERVAL, le=state.MAC_TRACKING_MAX_INTERVAL)


@admin_router.get("/api/admin/mac-tracking")
async def get_mac_tracking_schedule_api():
    """The schedule of the MAC and ARP table collection."""
    return state.MAC_TRACKING_CONFIG


@admin_router.put("/api/admin/mac-tracking")
async def update_mac_tracking_schedule_api(body: ScheduleBody, request: Request):
    state.MAC_TRACKING_CONFIG = state._sanitize_mac_tracking_config(body.model_dump())
    await db.set_auth_setting("mac_tracking", state.MAC_TRACKING_CONFIG)
    SCHEDULE_WAKE.wake()
    await _log(request, "schedule.updated", f"enabled={body.enabled} interval_seconds={body.interval_seconds}")
    return state.MAC_TRACKING_CONFIG


# ── Payloads ─────────────────────────────────────────────────────────────────


def _clean_name(value: str) -> str:
    if not value.strip():
        raise ValueError("name is required")
    return " ".join(value.split())


class WatchUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    alert_appears: bool = True
    alert_moves: bool = True
    absent_hours: int = Field(default=24, ge=1, le=8760)
    severity: Severity = "warning"

    _name = field_validator("name")(_clean_name)


class WatchCreate(WatchUpdate):
    mac_address: str = Field(min_length=12, max_length=40)


class RuleUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    scope: Literal["all", "groups", "hosts", "meraki"] = "all"
    scope_ids: list[int] = Field(default_factory=list, max_length=500)
    vlans: list[int] = Field(default_factory=list, max_length=200)
    skip_randomized: bool = False
    severity: Severity = "warning"

    _name = field_validator("name")(_clean_name)

    @field_validator("vlans")
    @classmethod
    def _vlan_ids(cls, value: list[int]) -> list[int]:
        if any(not 1 <= vlan <= 4094 for vlan in value):
            raise ValueError("a VLAN is a number from 1 to 4094")
        return sorted(set(value))


class RuleCreate(RuleUpdate):
    # Addresses first seen within this many hours are learned, not alerted.
    learn_hours: int = Field(default=24, ge=0, le=720)


# ── Helpers ──────────────────────────────────────────────────────────────────


async def _require_write(request: Request) -> None:
    await require_any_feature(request, "inventory.write")


async def _log(request: Request, action: str, detail: str) -> None:
    await _audit("mac-tracking", action, user=_session_user(request), detail=detail, correlation_id=_corr_id(request))


async def _watch_or_404(request: Request, watch_id: int) -> dict:
    """The watch; 404 for an unknown id and for a scoped caller."""
    watch = None if (await request_scope(request)).restricted else await db.get_mac_watch(watch_id)
    if watch is None:
        raise HTTPException(status_code=404, detail=WATCH_NOT_FOUND)
    return watch


async def _rule_or_404(request: Request, rule_id: int) -> dict:
    rule = None if (await request_scope(request)).restricted else await db.get_mac_new_rule(rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail=RULE_NOT_FOUND)
    return rule


_WATCH_PUBLIC = (
    "id",
    "mac_address",
    "name",
    "alert_appears",
    "alert_moves",
    "absent_hours",
    "severity",
    "location_text",
    "location_uplink",
    "host_id",
    "vlan",
    "ip_address",
    "last_seen_at",
    "missing_since",
    "created_by",
    "created_at",
)


def _watch_payload(row: dict) -> dict:
    """``missing_since``: the first collection that no longer saw it."""
    return {key: row[key] for key in _WATCH_PUBLIC}


# ── The watch list ───────────────────────────────────────────────────────────


@router.get("/api/mac-tracking/watches")
@scoped("list")
async def list_watches_api(request: Request):
    """The watched addresses. ``available`` is false for a caller limited to
    selected inventory groups, who has none."""
    if (await request_scope(request)).restricted:
        return {"watches": [], "available": False}
    return {"watches": [_watch_payload(row) for row in await db.list_mac_watches()], "available": True}


@router.post("/api/mac-tracking/watches", status_code=201, dependencies=[Depends(_require_write)])
@scoped("create")
async def create_watch_api(body: WatchCreate, request: Request):
    """Watch an address. One that is on the network now starts from where it
    is; any other appears when it is first seen."""
    await refuse_scoped(request)
    mac = normalize_mac(body.mac_address)
    if not mac or not et.is_station(mac):
        raise HTTPException(status_code=400, detail="Enter the MAC address of one device, such as 02:00:5e:10:00:01")
    if await db.count_mac_watches() >= MAX_WATCHES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_WATCHES} addresses can be watched")
    start = await endpoint_watch.starting_state(mac, datetime.now(UTC))
    fields = {**body.model_dump(exclude={"mac_address"}), **start}
    watch_id = await db.create_mac_watch(mac, fields, created_by=_session_user(request))
    if watch_id is None:
        raise HTTPException(status_code=409, detail=f"{mac} is watched already")
    await _log(request, "watch.created", f"watch_id={watch_id} mac={mac} name='{body.name}'")
    return _watch_payload(await _watch_or_404(request, watch_id))


@router.put("/api/mac-tracking/watches/{watch_id}", dependencies=[Depends(_require_write)])
@scoped("refused")
async def update_watch_api(watch_id: int, body: WatchUpdate, request: Request):
    watch = await _watch_or_404(request, watch_id)
    await db.update_mac_watch(watch_id, body.model_dump())
    for wanted, event in ((body.alert_appears, et.APPEARED), (body.alert_moves, et.MOVED)):
        if not wanted:
            await db.resolve_endpoint_alerts(f"{endpoint_watch.watch_key(watch_id)}{event}:", REMOVED_BY)
    await _log(request, "watch.updated", f"watch_id={watch_id} mac={watch['mac_address']} name='{body.name}'")
    return _watch_payload(await _watch_or_404(request, watch_id))


@router.delete("/api/mac-tracking/watches/{watch_id}", dependencies=[Depends(_require_write)])
@scoped("refused")
async def delete_watch_api(watch_id: int, request: Request):
    watch = await _watch_or_404(request, watch_id)
    await db.delete_mac_watch(watch_id)
    await db.resolve_endpoint_alerts(endpoint_watch.watch_key(watch_id), REMOVED_BY)
    await _log(request, "watch.deleted", f"watch_id={watch_id} mac={watch['mac_address']} name='{watch['name']}'")
    return {"ok": True}


# ── New-address rules ────────────────────────────────────────────────────────


async def _rule_fields(body: RuleUpdate) -> dict:
    """The rule's columns; 400 for a scope that names nothing or an unknown
    group or device."""
    fields = body.model_dump(exclude={"learn_hours"})
    fields["scope_ids"] = sorted(set(body.scope_ids)) if body.scope in (et.SCOPE_GROUPS, et.SCOPE_HOSTS) else []
    if body.scope == et.SCOPE_GROUPS:
        existing = {int(group["id"]) for group in await db.get_all_groups()}
    elif body.scope == et.SCOPE_HOSTS:
        existing = {host_id for host_id in fields["scope_ids"] if await db.get_host(host_id)}
    else:
        return fields
    what = "inventory group" if body.scope == et.SCOPE_GROUPS else "device"
    if not fields["scope_ids"]:
        raise HTTPException(status_code=400, detail=f"Choose at least one {what}")
    if not set(fields["scope_ids"]) <= existing:
        raise HTTPException(status_code=400, detail=f"A chosen {what} no longer exists")
    return fields


def _name_taken(name: str) -> HTTPException:
    return HTTPException(status_code=409, detail=f"A new-address rule named '{name}' already exists")


@router.get("/api/mac-tracking/new-address-rules")
@scoped("list")
async def list_new_rules_api(request: Request):
    """The new-address rules. ``available`` as for the watch list."""
    if (await request_scope(request)).restricted:
        return {"rules": [], "available": False}
    return {"rules": await db.list_mac_new_rules(), "available": True}


@router.post("/api/mac-tracking/new-address-rules", status_code=201, dependencies=[Depends(_require_write)])
@scoped("create")
async def create_new_rule_api(body: RuleCreate, request: Request):
    """Alert on an address never seen before in a scope. Every address
    Plexus has seen there so far is known."""
    await refuse_scoped(request)
    if await db.count_mac_new_rules() >= MAX_RULES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_RULES} new-address rules can be kept")
    fields = await _rule_fields(body)
    fields["learn_until"] = datetime.now(UTC) + timedelta(hours=body.learn_hours) if body.learn_hours else None
    rule_id = await db.create_mac_new_rule(fields, created_by=_session_user(request))
    if rule_id is None:
        raise _name_taken(body.name)
    await _log(request, "new_address_rule.created", f"rule_id={rule_id} name='{body.name}' scope={body.scope}")
    return await _rule_or_404(request, rule_id)


@router.put("/api/mac-tracking/new-address-rules/{rule_id}", dependencies=[Depends(_require_write)])
@scoped("refused")
async def update_new_rule_api(rule_id: int, body: RuleUpdate, request: Request):
    await _rule_or_404(request, rule_id)
    if await db.mac_new_rule_name_taken(body.name, rule_id):
        raise _name_taken(body.name)
    await db.update_mac_new_rule(rule_id, await _rule_fields(body))
    if not body.enabled:
        await db.resolve_endpoint_alerts(endpoint_watch.rule_key(rule_id), REMOVED_BY)
    await _log(request, "new_address_rule.updated", f"rule_id={rule_id} name='{body.name}' scope={body.scope}")
    return await _rule_or_404(request, rule_id)


@router.delete("/api/mac-tracking/new-address-rules/{rule_id}", dependencies=[Depends(_require_write)])
@scoped("refused")
async def delete_new_rule_api(rule_id: int, request: Request):
    rule = await _rule_or_404(request, rule_id)
    await db.delete_mac_new_rule(rule_id)
    await db.resolve_endpoint_alerts(endpoint_watch.rule_key(rule_id), REMOVED_BY)
    await _log(request, "new_address_rule.deleted", f"rule_id={rule_id} name='{rule['name']}'")
    return {"ok": True}


# ── Free ports ───────────────────────────────────────────────────────────────


async def free_port_switches(
    days: int, group_id: int | None = None, host_id: int | None = None, group_ids: frozenset[int] | None = None
) -> list[dict]:
    """Each switch with its port counts and ``port_list``. A switch is an
    inventory host that reported a MAC table and whose ports were read."""
    switches = await db.list_switches_with_macs(group_id, host_id, group_ids)
    ids = [int(row["host_id"]) for row in switches]
    inventory, use = await db.get_switch_port_inventory(ids), await db.get_switch_port_use(ids)
    now = datetime.now(UTC)

    def build() -> list[dict]:
        found = []
        for switch in switches:
            key = int(switch["host_id"])
            ports = et.port_rows(inventory.get(key, ()), use.get(key, {}), days, now)
            if ports:
                found.append({**switch, **et.port_summary(ports), "port_list": ports})
        return found

    return await asyncio.to_thread(build)


def _export_rows(switches: list[dict]) -> list[dict]:
    """The free ports, one flat row each."""
    return [
        {
            "hostname": switch["hostname"],
            "ip_address": switch["ip_address"],
            "group": switch["group_name"] or "",
            "port": port["port"],
            "description": port["description"],
            "shut_down": "yes" if port["shut_down"] else "no",
            "vlan": port["vlan"] or "",
            "speed_mbps": port["speed_mbps"] or "",
            "last_used_at": port["last_used_at"] or "never seen in use",
            "watched_since": port["watched_since"] or "",
            "read_at": port["read_at"],
        }
        for switch in switches
        for port in switch["port_list"]
        if port["status"] == et.FREE
    ]


async def _readable_groups(request: Request) -> frozenset[int] | None:
    return (await group_filter(request)).get("group_ids")


_DAYS = Query(default=30, ge=1, le=MAX_FREE_PORT_DAYS)


@router.get("/api/mac-tracking/free-ports")
@scoped("list")
async def list_free_ports_api(request: Request, days: int = _DAYS, group_id: int | None = Query(default=None)):
    """Per switch, how many ports are in use, used in the last ``days``,
    free, or not read for that long yet."""
    if group_id is not None:
        await require_group(request, group_id)
    switches = await free_port_switches(days, group_id, group_ids=await _readable_groups(request))
    for switch in switches:
        del switch["port_list"]
    return {"days": days, "switches": switches}


@router.get("/api/mac-tracking/free-ports/export")
@scoped("list")
async def export_free_ports_api(
    request: Request,
    days: int = _DAYS,
    group_id: int | None = Query(default=None),
    host_id: int | None = Query(default=None),
):
    """The free ports as CSV."""
    if group_id is not None:
        await require_group(request, group_id)
    if host_id is not None:
        await require_host(request, host_id)
    rows = _export_rows(await free_port_switches(days, group_id, host_id, await _readable_groups(request)))
    output = io.StringIO()
    columns = ["hostname", "ip_address", "group", "port", "description", "shut_down", "vlan", "speed_mbps"]
    writer = csv.DictWriter(output, fieldnames=[*columns, "last_used_at", "watched_since", "read_at"])
    writer.writeheader()
    writer.writerows(csv_text_row(row) for row in rows)
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=free_ports.csv"},
    )


@router.get("/api/mac-tracking/free-ports/{host_id}")
@scoped("host")
async def get_switch_ports_api(host_id: int, request: Request, days: int = _DAYS):
    """Every physical port of one switch with its status (``switch`` null and
    no ports while none have been read)."""
    await require_host(request, host_id)
    switches = await free_port_switches(days, host_id=host_id)
    ports = switches[0].pop("port_list") if switches else []
    return {"days": days, "switch": switches[0] if switches else None, "ports": ports}
