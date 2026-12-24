"""Wireless diagnostics added to the Meraki evidence of an availability alert.

``attach`` adds ``wireless`` to each matched MR alert of
``meraki_incident_evidence.alert_evidence``: the access point's Ethernet
reading for a link or power alert (``wireless_diagnostics``) and what the
last collection knew of the access point for any wireless alert.

Reads are batched and cached by source (organization entry):

  - one paginated organization call (``ETHERNET_PATH``) covers every AP, made
    at most once per :data:`FRESH_SECONDS` per source however many alerts or
    matches are read, and never twice at once;
  - the call goes through the poll client of ``meraki_alerts`` (its address
    guard, short timeout, retry and per-source rate limiting, which honors
    ``Retry-After``);
  - a refused (401/403/404), failed or unreadable call is remembered for
    :data:`RETRY_SECONDS`, so a denied key is not retried per alert view, and
    the last good reading is shown as stale for up to :data:`STALE_SECONDS`.

The snapshot's wireless section is cached per source and snapshot id. Nothing
here raises or changes whether an alert is raised, muted or notified.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol.integrations.meraki import wireless_diagnostics as wd
from netcontrol.integrations.meraki.client import MerakiApiError
from netcontrol.integrations.meraki.incident_match import product_family
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki_wireless_diagnostics")

FRESH_SECONDS = 300.0
RETRY_SECONDS = 60.0
STALE_SECONDS = 24 * 3600.0
READ_TIMEOUT_SECONDS = 20.0
PAGE_WAIT_SECONDS = 4.0  # the alert page waits this long for a read, no more
_DENIED = (401, 403, 404)
_FMT = "%Y-%m-%d %H:%M:%S"

# Monotonic clock, a module attribute so tests can move time.
_clock = time.monotonic

# org_ref -> {"at": monotonic, "wall": str, "data": parsed or None, "status": str, "next": monotonic}
_ethernet: dict[int, dict[str, Any]] = {}
_tasks: dict[int, asyncio.Task] = {}
# org_ref -> (snapshot id, created_at, {SERIAL: ap})
_aps: dict[int, tuple[int, str, dict[str, dict]]] = {}


def clear() -> None:
    """Drop every cached read (tests)."""
    _ethernet.clear()
    for task in _tasks.values():
        task.cancel()
    _tasks.clear()
    _aps.clear()


def _status_of(exc: Exception) -> str:
    code = getattr(exc, "status_code", None)
    return "denied" if code in _DENIED else "unavailable"


async def _fetch(org_ref: int) -> list[Any]:
    from netcontrol.routes import meraki_alerts  # lazy: it imports the availability tracker

    org = await db.get_meraki_org(org_ref)
    if not org or str(org.get("provider") or "meraki") != "meraki":
        raise MerakiApiError("not a Meraki source", status_code=404)
    client, org_id = await meraki_alerts._poll_client(org)
    return await asyncio.wait_for(
        client.get_all(f"organizations/{org_id}/{wd.ETHERNET_PATH}", per_page=wd.PER_PAGE),
        READ_TIMEOUT_SECONDS,
    )


async def _refresh(org_ref: int) -> None:
    """Read the statuses once and store the result (never raises); the page
    does not wait on it past ``PAGE_WAIT_SECONDS``, so it runs as its own task."""
    now = _clock()
    entry = _ethernet.get(org_ref)
    wall = datetime.now(UTC).strftime(_FMT)
    try:
        data = wd.parse_ethernet(await _fetch(org_ref))
    except (MerakiApiError, TimeoutError, OSError, ValueError) as exc:
        status = _status_of(exc)
        LOGGER.warning("meraki wireless diagnostics: source %s ethernet not read: %s", org_ref, type(exc).__name__)
        entry = {**(entry or {"at": 0.0, "wall": "", "data": None}), "status": status, "next": now + RETRY_SECONDS}
    except Exception as exc:  # noqa: BLE001 - the alert detail goes on without the reading
        LOGGER.warning("meraki wireless diagnostics: source %s ethernet failed: %s", org_ref, type(exc).__name__)
        entry = {
            **(entry or {"at": 0.0, "wall": "", "data": None}),
            "status": "unavailable",
            "next": now + RETRY_SECONDS,
        }
    else:
        entry = {"at": now, "wall": wall, "data": data, "status": "ok", "next": now + FRESH_SECONDS}
    _ethernet[org_ref] = entry


async def ethernet_for(org_ref: int) -> dict[str, Any]:
    """``{"status", "data", "observed_at", "stale"}`` for source ``org_ref``:
    ``status`` is ``ok``, ``denied``, ``unavailable`` or ``pending`` (the read
    is still running after ``PAGE_WAIT_SECONDS``; it finishes in the
    background and the next open shows it); ``data`` the parsed statuses by
    serial (the last good reading, ``stale`` True, when the latest read
    failed or is pending), or ``None``."""
    now = _clock()
    entry = _ethernet.get(org_ref)
    if entry and now < entry["next"]:
        return _view(entry, now)
    task = _tasks.get(org_ref)
    if task is None or task.done():
        task = _tasks[org_ref] = asyncio.create_task(_refresh(org_ref))
    await asyncio.wait({task}, timeout=PAGE_WAIT_SECONDS)
    now = _clock()
    entry = _ethernet.get(org_ref)
    if task.done():
        return _view(entry, now) if entry else _view({"at": 0.0, "wall": "", "data": None, "status": "unavailable"}, now)
    return _view({**(entry or {"at": 0.0, "wall": "", "data": None}), "status": "pending"}, now)


def _view(entry: dict[str, Any], now: float) -> dict[str, Any]:
    data = entry.get("data")
    age = now - entry["at"]
    if data is not None and entry["status"] != "ok" and age > STALE_SECONDS:
        data = None
    return {
        "status": entry["status"],
        "data": data,
        "observed_at": entry.get("wall") or "",
        "stale": data is not None and entry["status"] != "ok",
    }


async def _access_points(org_ref: int) -> tuple[str, dict[str, dict]]:
    """The last collection's ``wireless`` items by serial, and when it was
    collected; cached by snapshot id."""
    try:
        latest = await db.list_meraki_snapshots(org_ref, 1)
        if not latest:
            return "", {}
        snap_id, created = int(latest[0]["id"]), str(latest[0].get("created_at") or "")
        cached = _aps.get(org_ref)
        if cached and cached[0] == snap_id:
            return cached[1], cached[2]
        body = await db.get_meraki_snapshot(snap_id)
        items = ((body or {}).get("snapshot") or {}).get("wireless") or []
        aps = {str(i["serial"]).upper(): i for i in items if isinstance(i, dict) and i.get("serial")}
        _aps[org_ref] = (snap_id, created, aps)
        return created, aps
    except Exception as exc:  # noqa: BLE001 - no telemetry, the rest still shows
        LOGGER.warning("meraki wireless diagnostics: source %s snapshot not read: %s", org_ref, type(exc).__name__)
        return "", {}


def _serial_of(match: dict, entity: dict) -> str:
    serial = str(match.get("device_serial") or "").strip().upper()
    if serial:
        return serial
    node = str(entity.get("entity_id") or "")
    return node[2:].upper() if entity.get("entity_type") == "device" and node.startswith("d:") else ""


def _is_wireless(match: dict, entity: dict) -> bool:
    return product_family(match.get("product_type"), match.get("device_model"), entity.get("model")) == "wireless"


async def attach(entity: dict, result: dict, org_ref: int) -> dict:
    """Add ``wireless`` (``{"serial", "ethernet", "ethernet_status",
    "telemetry"}``) to each wireless match of ``result``; returns
    ``result``. Never raises."""
    try:
        targets = [
            (m, serial)
            for m in result.get("matches") or []
            if _is_wireless(m, entity) and (serial := _serial_of(m, entity))
        ]
        if not targets:
            return result
        reading = None
        if any(wd.wants_ethernet(m) for m, _ in targets):
            reading = await ethernet_for(org_ref)
        telemetry_at, aps = await _access_points(org_ref)
        for match, serial in targets:
            info: dict[str, Any] = {"serial": serial, "ethernet": None, "ethernet_status": "not_needed"}
            if reading is not None and wd.wants_ethernet(match):
                info["ethernet_status"] = reading["status"]
                entry = (reading["data"] or {}).get(serial)
                if reading["data"] is not None and entry is None and reading["status"] == "ok":
                    info["ethernet_status"] = "missing"
                if entry is not None:
                    info["ethernet"] = wd.ethernet_diagnosis(
                        match, entry, reading["observed_at"], stale=reading["stale"]
                    )
                    if reading["stale"]:
                        info["ethernet_status"] = "stale"
            info["telemetry"] = wd.telemetry_for(aps.get(serial), telemetry_at)
            match["wireless"] = info
    except Exception as exc:  # noqa: BLE001 - the evidence goes out without diagnostics
        LOGGER.warning("meraki wireless diagnostics: not added: %s", type(exc).__name__)
    return result
