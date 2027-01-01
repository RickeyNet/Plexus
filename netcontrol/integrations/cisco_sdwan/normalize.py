"""Interpret one source's evidence without turning missing reads into outages."""

from __future__ import annotations

import time
from collections import defaultdict

from .client import BUCKETS

_CONTROLLERS = {"vmanage": "sdwan-manager", "vsmart": "sdwan-controller", "vbond": "sdwan-validator"}
_EDGE_MODELS = {"vedge-c8000v": "ios-xe", "vedge-cloud": "sdwan-vedge"}
_SITE_STATES = {"siteup": "up", "sitepartial": "degraded", "sitedown": "down"}


def _word(value: object) -> str:
    return str(value or "").strip().lower()


def _fresh(row: dict, now_ms: int) -> bool:
    # Candidate epoch milliseconds and two ten-minute collection intervals.
    stamp = str(row.get("lastupdated"))
    return stamp.isascii() and stamp.isdecimal() and 0 <= now_ms - int(stamp) <= 1_200_000


def device_state(live: dict) -> str:
    reach = _word(live.get("reachability"))
    if reach == "unreachable":
        return "down"
    if reach != "reachable":
        return "unknown"
    return {"normal": "up", "warning": "degraded", "error": "degraded"}.get(_word(live.get("status")), "unknown")


def transport_state(row: dict) -> tuple[str, str]:
    counts: list[int] = []
    for prefix in ("bfdSessions", "controlConnections"):
        up, down = prefix + "Up", prefix + "Down"
        if up not in row and down not in row:
            counts.extend((0, 0))
        else:
            for key in (up, down):
                value = str(row.get(key))
                if not value.isascii() or not value.isdecimal():
                    return "unknown", "invalid counts"
                counts.append(int(value))
    up_bfd, down_bfd, up_control, down_control = counts
    if up_bfd:
        return ("degraded" if down_bfd or down_control else "up"), "bfd"
    if down_bfd:
        return "down", "bfd"
    if up_control:
        return ("degraded" if down_control else "up"), "control only"
    return ("down", "control only") if down_control else ("unknown", "no evidence")


def _role(detail: dict, live: dict) -> str:
    roles = {_word(x) for x in (detail.get("deviceType"), live.get("device-type"), live.get("personality")) if x}
    return next(iter(roles)) if len(roles) == 1 else ""


def _inventory(raw: dict) -> tuple[dict, dict, dict]:
    controllers = {r["uuid"]: r for r in raw["controllers"] or []}
    edges = {r["uuid"]: r for r in raw["edges"] or []}
    live = {r["uuid"]: r for r in raw["devices"] or []}
    return controllers, edges, live


def manager_ids(raw: dict) -> list[str]:
    """Only undisputed Manager identities can confirm a source binding."""
    controllers, edges, live = _inventory(raw)
    return sorted(
        uid for uid in controllers.keys() | live.keys()
        if uid not in edges and _role(controllers.get(uid, {}), live.get(uid, {})) == "vmanage"
    )


def _device(detail: dict, live: dict, now_ms: int) -> dict:
    role = _role(detail, live)
    models = {_word(x) for x in (detail.get("deviceModel"), live.get("device-model")) if x}
    platform = _CONTROLLERS.get(role)
    if role == "vedge" and len(models) == 1:
        platform = _EDGE_MODELS.get(next(iter(models)))
    state = device_state(live) if _fresh(live, now_ms) else "unknown"
    if role not in _CONTROLLERS and role != "vedge":
        state = "unknown"
    if detail.get("reachability") and _word(detail["reachability"]) != _word(live.get("reachability")):
        state = "unknown"
    ips = {d["system-ip"] for d in (detail, live) if d.get("system-ip")}
    sites = {d["site-id"] for d in (detail, live) if d.get("site-id")}
    if len(ips) > 1 or len(sites) > 1:
        state = "unknown"
    return {
        "role": role, "platform": platform or "unclassified",
        "version": live.get("version") or detail.get("version"),
        "version_source": "devices" if live.get("version") else "inventory" if detail.get("version") else None,
        "state": state, "access_warning": _word(live.get("reachability")) == "auth-failed",
        "system-ip": next(iter(ips)) if len(ips) == 1 else None,
        "site-id": next(iter(sites)) if len(sites) == 1 else None,
    }


def observations(raw: dict) -> dict:
    """UUID joins are local to this run. Retain unjoinable evidence only in raw."""
    now_ms = int(time.time() * 1000)
    controllers, edges, live = _inventory(raw)
    details = controllers | edges
    devices = {}
    owners: dict[str, set[str]] = defaultdict(set)
    members: dict[str, set[str]] = defaultdict(set)
    for uid in details.keys() | live.keys():
        device = _device(details.get(uid, {}), live.get(uid, {}), now_ms)
        devices[uid] = device
        if uid in controllers and uid in edges:
            device.update(role="", platform="unclassified", state="unknown")
        for row in (controllers.get(uid), edges.get(uid), live.get(uid)):
            if row and row.get("system-ip"):
                owners[row["system-ip"]].add(uid)
        # Keep both membership claims on disagreement, so neither site can
        # appear complete just because its disputed edge dropped out.
        if uid in edges or device["role"] == "vedge":
            for row in (edges.get(uid), live.get(uid)):
                if row and row.get("site-id"):
                    members[row["site-id"]].add(uid)

    by_ip = {
        device["system-ip"]: uid for uid, device in devices.items()
        if device["system-ip"] and len(owners[device["system-ip"]]) == 1
        and uid in edges and device["role"] == "vedge" and raw["inventory_complete"]
    }
    sites = dict.fromkeys(members, "unknown")
    if all(raw[b] is not None for b in BUCKETS):
        seen: dict[str, set[str]] = defaultdict(set)
        states: dict[str, set[str]] = defaultdict(set)
        disputed: set[str] = set()
        reported: set[str] = set()
        for bucket in BUCKETS:
            for row in raw[bucket]:
                uid, site, ip = row["uuid"], row["site-id"], row["system-ip"]
                seen[site].add(uid)
                states[site].add(_SITE_STATES[bucket])
                if by_ip.get(ip) != uid:
                    disputed.update(owners.get(ip, ()))
                    disputed.add(uid)
                if uid in reported or devices.get(uid, {}).get("site-id") != site or not _fresh(row, now_ms):
                    disputed.add(uid)
                reported.add(uid)
        for site, expected in members.items():
            if seen[site] == expected and expected.isdisjoint(disputed) and len(states[site]) == 1:
                sites[site] = next(iter(states[site]))

    transports = []
    for row in raw["transports"] or []:
        uid = by_ip.get(row["system-ip"])
        if uid:
            state, basis = transport_state(row)
            transports.append({"local": uid, "color": row["color"], "state": state, "basis": basis})
    tunnels: dict[tuple, dict] = {}
    for row in raw["tunnels"] or []:
        local, peer = by_ip.get(row["vdevice-name"]), by_ip.get(row["system-ip"])
        if not local or not peer or local == peer:
            continue
        key = (local, row["local-color"], peer, row["color"], row["proto"])
        state = _word(row.get("state"))
        if key in tunnels or state not in ("up", "down") or not _fresh(row, now_ms):
            state = "unknown"
        tunnels[key] = {"local": local, "peer": peer, "local-color": row["local-color"],
                        "color": row["color"], "proto": row["proto"], "state": state}
    return {"devices": devices, "sites": sites, "transports": transports, "tunnels": list(tunnels.values())}
