"""Alerts for an address two devices answer on (alert type and metric
``ipam_ip_conflict``; docs/ipam.md, "Conflict alerts").

After each scheduled IPAM snapshot pass (``netcontrol.ipam_snapshots``) the
conflicts of ``find_live_conflicts`` are read (``read_live_conflicts``). One
that two passes in a row find raises one alert; one a pass no longer finds
resolves it. What the passes found is kept in the auth setting
``STATE_KEY``, so a restart neither raises an alert twice nor starts the two
passes again.

A conflict is the one of an earlier pass when it has the same address, VRF
and subnet and shares a device or a MAC address with it: a range used at two
sites can be in conflict at both, each with its own alert.

The alert is on a device that saw the conflict (the subnet's gateway when it
did), and that device's and global suppressions of the metric apply. A
suppressed or failed alert is tried again at the next pass. Its message and
dedup key hold no MAC address: alerts are read without the MAC Tracking
feature, which the conflict list asks for them.

Deleting the alert's device from the inventory deletes the alert with it.
A conflict the other devices still see is then alerted again, on one of
them, by the next pass.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from datetime import UTC, datetime

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.endpoint_watch import fresh_for
from netcontrol.ipam_live_conflicts import find_live_conflicts
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.ipam_conflict_alerts")

ALERT_TYPE = "ipam_ip_conflict"
METRIC = "ipam_ip_conflict"
STATE_KEY = "ipam_conflict_alerts"
# How many passes in a row must find a conflict before it alerts.
PASSES_TO_ALERT = 2


async def read_live_conflicts(host_ids: Collection[int] | None = None) -> list[dict]:
    """The addresses two devices answer on now (``find_live_conflicts``),
    from the ARP entries fresh enough to count; ``host_ids``: object scope."""
    cutoff = (datetime.now(UTC) - fresh_for()).strftime("%Y-%m-%d %H:%M:%S")
    # Judged off the event loop: a large network has 100,000 entries.
    return await asyncio.to_thread(
        find_live_conflicts,
        await db.list_arp_entries_since(cutoff),
        await db.list_interface_networks(),
        host_ids=host_ids,
    )


# ── What the passes found ───────────────────────────────────────────────────


async def _stored() -> list[dict]:
    return list((await db.get_auth_setting(STATE_KEY) or {}).get("conflicts") or [])


async def _store(entries: list[dict]) -> None:
    await db.set_auth_setting(STATE_KEY, {"conflicts": entries})


def _seen(conflict: dict) -> dict:
    """One conflict as it is kept between passes."""
    holders = conflict["holders"]
    return {
        "address": conflict["address"],
        "vrf_name": conflict["vrf_name"],
        "subnet": conflict["subnet"],
        "macs": sorted(holder["mac_address"] for holder in holders),
        "hosts": sorted({seer["host_id"] for holder in holders for seer in holder["seen_by"]}),
    }


def _match(found: list[dict], stored: list[dict]) -> dict[int, int]:
    """Index in ``found`` -> index in ``stored`` of the same conflict, those
    sharing the most devices, then MAC addresses, first."""
    pairs: list[tuple[int, int, int, int]] = []
    for new_at, new in enumerate(found):
        for old_at, old in enumerate(stored):
            if any(new[field] != old[field] for field in ("address", "vrf_name", "subnet")):
                continue
            hosts = len(set(new["hosts"]) & set(old["hosts"]))
            macs = len(set(new["macs"]) & set(old["macs"]))
            if hosts or macs:
                pairs.append((-hosts, -macs, new_at, old_at))
    matched: dict[int, int] = {}
    for *_shared, new_at, old_at in sorted(pairs):
        if new_at not in matched and old_at not in matched.values():
            matched[new_at] = old_at
    return matched


def _new_key(entry: dict, taken: set[str]) -> str:
    base = f"{ALERT_TYPE}:{entry['address']}@{entry['vrf_name']}#{entry['hosts'][0]}"
    key, number = base, 1
    while key in taken:
        number += 1
        key = f"{base}-{number}"
    return key


# ── Alerts ──────────────────────────────────────────────────────────────────


def alert_message(entry: dict) -> str:
    where = entry["subnet"] + (f" (VRF {entry['vrf_name']})" if entry["vrf_name"] else "")
    return (
        f"IP address {entry['address']} in subnet {where} answers with "
        f"{len(entry['macs'])} different MAC addresses: two devices are using it"
    )


async def _resolve(key: str) -> bool:
    try:
        await db.resolve_monitoring_alerts(key, "auto-resolved")
    except Exception as exc:  # noqa: BLE001 - best effort, tried again next pass
        LOGGER.warning("ipam conflicts: clearing %s failed: %s", key, type(exc).__name__)
        return False
    return True


async def _alert_gone(entries: list[dict]) -> set[str]:
    """The keys of ``entries`` marked raised whose alert is neither open nor
    held by an acknowledgement: its device was deleted, and the alert with
    it. None when the alerts cannot be read (asked again next pass)."""
    keys = {entry["key"] for entry in entries if entry["raised"]}
    if not keys:
        return set()
    try:
        live = await db.list_open_monitoring_alert_keys(None, METRIC, alert_type=ALERT_TYPE, include_held=True)
    except Exception as exc:  # noqa: BLE001 - best effort, tried again next pass
        LOGGER.warning("ipam conflicts: reading the open alerts failed: %s", type(exc).__name__)
        return set()
    return keys - set(live)


async def _raise(entry: dict, gateways: dict) -> str:
    """``raised``, ``suppressed`` or ``failed``."""
    from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert

    try:
        gateway = gateways.get((entry["subnet"], entry["vrf_name"]))
        host: dict | None = gateway
        if not gateway or gateway["id"] not in entry["hosts"]:
            host = await db.get_host(entry["hosts"][0])
        if await alert_suppressed(host, METRIC):
            return "suppressed"
        await deliver_alert(
            host_id=host["id"] if host else None,
            name=str((host or {}).get("hostname") or entry["address"]),
            alert_type=ALERT_TYPE,
            metric=METRIC,
            message=alert_message(entry),
            severity="warning",
            dedup_key=entry["key"],
            value=float(len(entry["macs"])),
            cooldown_minutes=state.default_cooldown_minutes(),
            hold_acknowledged=True,
        )
    except Exception as exc:  # noqa: BLE001 - best effort, tried again next pass
        LOGGER.warning("ipam conflicts: alert for %s failed: %s", entry["key"], type(exc).__name__)
        return "failed"
    return "raised"


async def evaluate_conflict_alerts() -> dict[str, int]:
    """Judge the conflicts found now against those of the passes before.
    Returns ``conflicts``, ``raised``, ``resolved`` and ``suppressed``
    counts."""
    found = [_seen(conflict) for conflict in await read_live_conflicts()]
    stored = await _stored()
    matched = _match(found, stored)
    counts = {"conflicts": len(found), "raised": 0, "resolved": 0, "suppressed": 0}

    kept: list[dict] = []
    for old_at, old in enumerate(stored):
        if old_at in matched.values():
            continue
        if old["raised"]:
            if not await _resolve(old["key"]):
                kept.append(old)
                continue
            counts["resolved"] += 1

    taken = {old["key"] for old in stored}
    current: list[dict] = []
    for new_at, entry in enumerate(found):
        before = stored[matched[new_at]] if new_at in matched else None
        if before:
            entry.update(key=before["key"], passes=before["passes"] + 1, raised=before["raised"])
        else:
            entry.update(key=_new_key(entry, taken), passes=1, raised=False)
            taken.add(entry["key"])
        current.append(entry)
    gone = await _alert_gone(current)
    for entry in current:
        if entry["key"] in gone:
            entry["raised"] = False

    # Kept before an alert goes out: the key stays the same after a restart,
    # so the alert already open for it is not raised again.
    await _store(kept + current)
    due = [entry for entry in current if not entry["raised"] and entry["passes"] >= PASSES_TO_ALERT]
    if due:
        gateways = await db.list_subnet_gateways()
        for entry in due:
            outcome = await _raise(entry, gateways)
            if outcome == "raised":
                entry["raised"] = True
            if outcome in counts:
                counts[outcome] += 1
        await _store(kept + current)
    return counts


async def clear_conflict_alerts() -> None:
    """Resolve every open conflict alert and forget what the passes found
    (the snapshots were turned off)."""
    kept = [old for old in await _stored() if old["raised"] and not await _resolve(old["key"])]
    await _store(kept)
