"""Interpret one source's evidence without turning missing reads into outages."""

from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from urllib.parse import quote

from netcontrol.integrations import link_metrics
from netcontrol.integrations.availability import edge_entity_id, edge_state
from netcontrol.integrations.meraki.normalize import SCHEMA_VERSION, _layout, kv_section
from netcontrol.integrations.software.versions import sdwan_build
from netcontrol.integrations.traffic import parse_time

from . import alarms, forwarding, source
from .client import BUCKETS

_CONTROLLERS = {"vmanage": "sdwan-manager", "vsmart": "sdwan-controller", "vbond": "sdwan-validator"}
# Manager calls both families "vedge". Match reviewed device models, never
# infer the OS from the release number or a generic edge role.
_EDGE_MODELS = {
    "vedge-c8000v": "ios-xe",
    "vedge-c8200-1n-4t": "ios-xe",
    "vedge-c8200l-1n-4t": "ios-xe",
    "vedge-c8300-1n1s-4t2x": "ios-xe",
    "vedge-c8300-1n1s-6t": "ios-xe",
    "vedge-c8300-2n2s-4t2x": "ios-xe",
    "vedge-c8300-2n2s-6t": "ios-xe",
    "vedge-cloud": "sdwan-vedge",
    "vedge-100": "sdwan-vedge",
    "vedge-1000": "sdwan-vedge",
    "vedge-2000": "sdwan-vedge",
    "vedge-5000": "sdwan-vedge",
}
_SITE_STATES = {"siteup": "up", "sitepartial": "degraded", "sitedown": "down"}
_NODE_STATUS = {"up": "online", "down": "offline", "degraded": "alerting", "unknown": "unknown"}
_EDGE_STATUS = {"up": "reachable", "down": "unreachable", "degraded": "degraded", "unknown": "unknown"}
_ADMIN_STATE = ("admin-state", "adminState", "admin-status", "adminStatus", "admin_state")
ADMIN_FIELDS = (*_ADMIN_STATE, "enabled", "disabled", "shutdown", "state", "status")
_OFF = {"disabled", "shutdown", "shut", "admin-down", "admin_down", "administratively down", "standby"}
_ADMIN_OFF = _OFF | {"down", "off"}
_FAILURES = {"down", "degraded"}


def _word(value: object) -> str:
    return str(value or "").strip().lower()


def _reported_ms(row: dict) -> int:
    stamp = str(row.get("lastupdated"))
    return int(stamp) if stamp.isascii() and stamp.isdecimal() else 0


def _fresh(row: dict, now_ms: int) -> bool:
    # Candidate epoch milliseconds and two ten-minute collection intervals.
    return 0 <= now_ms - _reported_ms(row) <= 1_200_000


def _replayed(stamp: int, boundary: int) -> bool:
    """Compare dated evidence only. Some Manager counters have no date."""
    return 0 < stamp < boundary


def _shutdown_boundary(previous: int, reported: int, observed: int, concurrent: int = 0) -> int:
    """A repeated dated stop is the same event, not a new stop at collection
    time. Only an undated stop needs the collection and concurrent readings
    as a guard against a cached restart."""
    return max(previous, reported or max(observed, concurrent))


def _inactive(row: dict) -> bool:
    """An operational 'down' alone is never evidence of a planned shutdown."""
    return (
        any(_word(row.get(key)) in _ADMIN_OFF for key in _ADMIN_STATE)
        or any(_word(row.get(key)) in _OFF for key in ("status", "state", "reachability"))
        or str(row.get("enabled")).lower() in ("false", "0", "no")
        or any(_word(row.get(key)) in ("true", "1", "yes") for key in ("disabled", "shutdown"))
    )


def _explicitly_enabled(row: dict) -> bool:
    """An operational state alone says nothing about administrative intent."""
    return (
        any(_word(row.get(key)) in ("up", "enabled", "on") for key in _ADMIN_STATE)
        or _word(row.get("enabled")) in ("true", "1", "yes")
        or any(str(row.get(key)).lower() in ("false", "0", "no") for key in ("disabled", "shutdown"))
    )


def device_state(live: dict) -> str:
    if _inactive(live):
        return "unknown"
    reach = _word(live.get("reachability"))
    if reach == "unreachable":
        return "down"
    if reach != "reachable":
        return "unknown"
    return {"normal": "up", "warning": "degraded", "error": "degraded"}.get(_word(live.get("status")), "unknown")


class _CountEvidence(NamedTuple):
    state: str
    working: bool = False


def _count_state(
    row: dict, prefix: str, stopped: int = 0, active: set[str] | None = None, *, recovering: bool = False,
) -> _CountEvidence:
    """Each counter pair stands on its own. Manager may count a stopped
    session as down, or omit it altogether. A known active failure still counts."""
    # A working session limits the severity of a control failure even if
    # the totals are missing. It cannot prove that another session recovered.
    live = bool(active and "up" in active)
    keys = prefix + "Up", prefix + "Down"
    if any(k in row for k in keys):
        values = [str(row.get(k)) for k in keys]
        if not all(v.isascii() and v.isdecimal() for v in values):
            return _CountEvidence("invalid", live)
        up, down = map(int, values)
        failed = bool(active and "down" in active)
        if down > stopped or (down and failed):
            return _CountEvidence("degraded", True) if up else _CountEvidence("down")
        # Manager may omit a stopped session entirely. Mixed totals cannot
        # identify the failed path, even when their sum exceeds the number
        # stopped. Never use a different working session to clear a fault.
        # At most `stopped` of the up reports can be inactive.
        working = up > stopped or live
        if failed:
            # The count says zero failures, but a specific active path
            # contradicts it. Neither this total nor healthy controls prove
            # that a previous BFD fault has cleared.
            return _CountEvidence("conflict", live)
        if up and down and (not live or recovering):
            return _CountEvidence("ambiguous", working)
        if up and working:
            return _CountEvidence("up", True)
    return _CountEvidence("inactive" if stopped else "absent", live)


def _transport_reading(
    row: dict, stopped: int, active: set[str], pending: dict[str, int] | None, sessions: dict[str, int | None] | None = None,
) -> tuple[str, str, dict[str, int]]:
    """Keep aggregate faults and identified session faults independent.
    A session can recover by itself or through a trustworthy healthy total.
    None starts a reading without a prior incident. An empty failure map
    means all faults cleared but the link still needs a usable reading."""
    if _inactive(row):
        return "unknown", "administratively inactive", pending or {}
    # In addition to the two counters, remember failed directions by their
    # exact tunnel IDs. Only an explicit up reading (None) removes a path.
    paths = dict(pending or {})
    counters: dict[str, int] = {key: paths.pop(key) for key in ("bfd", "control") if key in paths}
    rejected: dict[str, int] = {key: paths.pop(key) for key in ("rejected_ms", "rejected_up") if key in paths}
    for ident, failed_at in (sessions or {}).items():
        if failed_at is None:
            paths.pop(ident, None)
        else:
            paths[ident] = failed_at
    down_ms = max(paths.values(), default=0)
    if "bfd" in counters:
        # A failed total needs a healthy total, even if one tunnel returns.
        counters["bfd"] = max(counters["bfd"], down_ms)
    elif not paths:
        rejected.clear()
    if row.get("stale"):
        return "unknown", "stale", counters | paths | rejected
    recovering_bfd = "bfd" in counters or bool(paths)
    bfd, working = _count_state(row, "bfdSessions", stopped, active, recovering=recovering_bfd)
    control = _count_state(row, "controlConnections").state
    # A working sibling is not evidence that the missing session recovered.
    # Check the two counters against their own last failure, not the time
    # of the latest collection (which may itself have been a replay).
    stamp = row.get("_updated_ms", 0)
    if recovering_bfd and bfd in ("conflict", "up"):
        # Both have zero down. Remember the exact contradicted BFD count,
        # including an undated one, independently of the control counts.
        # Losing the failed direction cannot turn that same count into proof.
        observation = {"rejected_ms": stamp, "rejected_up": int(row["bfdSessionsUp"])}
        if bfd == "conflict":
            rejected = observation
        elif rejected == observation or _replayed(stamp, max(counters.get("bfd", 0), down_ms)):
            bfd, working = "stale", "up" in active
    if control == "up" and _replayed(stamp, counters.get("control", 0)):
        control = "stale"
    readings = {"bfd": bfd, "control": control}
    unresolved = {key: since for key, since in counters.items() if readings[key] != "up"}
    for key, state in readings.items():
        if state in _FAILURES:
            unresolved[key] = max(stamp, counters.get(key, 0), down_ms if key == "bfd" else 0)
    if bfd != "up":
        if "bfd" not in unresolved:
            unresolved.update(paths)
        unresolved.update(rejected)
    if bfd in _FAILURES:
        return bfd, "bfd", unresolved
    if control in _FAILURES:
        if working:
            return "degraded", "control connections", unresolved
        return control, "control only", unresolved
    if bfd == "conflict":
        return "unknown", "conflicting session counts", unresolved
    if bfd in ("absent", "inactive") and "down" in active:
        return "unknown", "missing session counts", unresolved
    if "invalid" in (bfd, control):
        # Bad counters cannot clear counter faults or undo a session's
        # independent recovery.
        return "unknown", "invalid counts", counters | paths | rejected
    if unresolved:
        return "unknown", "awaiting recovery", unresolved
    if bfd == "up":
        return "up", "bfd", unresolved
    if control == "up" and (bfd == "absent" or pending is not None):
        return "up", "control only", unresolved
    if bfd == "ambiguous":
        return "unknown", "ambiguous session counts", unresolved
    return "unknown", "inactive path" if stopped else "no evidence", unresolved


def transport_state(row: dict, *, stopped_sessions: int = 0) -> tuple[str, str]:
    """Interpret a single Manager transport without a previous collection."""
    state, basis, _ = _transport_reading(row, stopped_sessions, set(), None)
    return state, basis


def _path_states(
    links: dict, stopped: Counter, active: dict, device_sites: dict, stopped_devices: set,
    stopped_colors: set, pending: dict | None = None, sessions: dict | None = None,
) -> tuple[dict, set]:
    """Discount only the stopped sessions. Site evidence can also come
    from an active transport when the optional BFD detail read failed."""
    inactive = set(stopped) | stopped_colors
    failures = {endpoint for endpoint, readings in active.items() if "down" in readings}
    states = {}
    for endpoint, row in links.items():
        # Inherit a router stop only for evaluation. The color's own
        # administrative state must survive a router restart independently.
        if endpoint[0] in stopped_devices or endpoint in stopped_colors:
            row = {**row, "disabled": True}
        state, basis, unresolved = _transport_reading(
            row, stopped[endpoint], active.get(endpoint, set()), (pending or {}).get(endpoint),
            (sessions or {}).get(endpoint),
        )
        # The site buckets describe BFD connectivity. A control incident
        # alone cannot confirm a site outage during a planned BFD stop.
        if state in _FAILURES and basis == "bfd":
            failures.add(endpoint)
        states[endpoint] = state, basis, unresolved
    inactive_sites = {device_sites[uid] for uid, _ in inactive if uid in device_sites}
    inactive_sites.update(device_sites[uid] for uid in stopped_devices if uid in device_sites)
    failed_sites = {device_sites[uid] for uid, _ in failures if uid in device_sites}
    return states, inactive_sites - failed_sites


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
    live_build = sdwan_build(live.get("version"))
    version = live_build or sdwan_build(detail.get("version"))
    return {
        "role": role, "platform": platform or "unclassified",
        "version": version or None,
        "version_source": "devices" if live_build else "inventory" if version else None,
        "state": state, "access_warning": _word(live.get("reachability")) == "auth-failed",
        "system-ip": next(iter(ips)) if len(ips) == 1 else None,
        "site-id": next(iter(sites)) if len(sites) == 1 else None,
    }


def _attach_quality(tunnels: dict[tuple, dict], rows: list[dict], by_ip: dict, now_ms: int) -> None:
    """Match only one BFD direction and one probe class. Manager observations
    are points, not five-minute averages. Store each at its own UTC second."""
    classes: dict[tuple, set[str]] = defaultdict(set)
    buckets: dict[tuple, dict[int, dict | None]] = defaultdict(dict)
    for row in rows:
        key = (by_ip.get(row.get("local_system_ip")), row.get("local_color"),
               by_ip.get(row.get("remote_system_ip")), row.get("remote_color"), row.get("proto"))
        if key not in tunnels or tunnels[key]["state"] == "unknown":
            continue
        stamp = str(row.get("entry_time"))
        if not stamp.isascii() or not stamp.isdecimal() or not 0 <= now_ms - int(stamp) <= 3_600_000:
            continue
        probe = str(row.get("app_probe_class") or "").strip()
        classes[key].add(probe)
        second = int(stamp) // 1000
        # Identical IDs were deduplicated during paging. Different observations
        # in the same stored second cannot be told apart on a later collection.
        buckets[key][second] = None if second in buckets[key] else row

    def reading(row: dict, name: str) -> float | None:
        value = link_metrics.number(row.get(name))
        if value is None or value < 0 or (name == "loss_percentage" and value > 100):
            return None
        return value

    for key, points in buckets.items():
        if len(classes[key]) != 1 or "" in classes[key]:
            continue
        samples = []
        for second, point in sorted(points.items()):
            if point is None:
                continue
            end = datetime.fromtimestamp(second, UTC)
            sample = link_metrics.make_sample(
                end - timedelta(seconds=1), end, latency_ms=reading(point, "latency"),
                jitter_ms=reading(point, "jitter"), loss_pct=reading(point, "loss_percentage"),
            )
            if sample:
                samples.append(sample)
        tunnels[key]["metric_samples"] = samples[-link_metrics.MAX_SAMPLES_PER_LINK:]
        if samples:
            tunnels[key]["probe_class"] = next(iter(classes[key]))


def observations(raw: dict) -> dict:
    """UUID joins are local to this run. Retain unjoinable evidence only in raw."""
    now_ms = int(time.time() * 1000)
    controllers, edges, live = _inventory(raw)
    details = controllers | edges
    devices = {}
    inactive: set[str] = set()
    owners: dict[str, set[str]] = defaultdict(set)
    members: dict[str, set[str]] = defaultdict(set)
    for uid in details.keys() | live.keys():
        detail, current = details.get(uid, {}), live.get(uid, {})
        device = _device(detail, current, now_ms)
        devices[uid] = device
        if uid in controllers and uid in edges:
            device.update(role="", platform="unclassified", state="unknown")
        stops = [_reported_ms(row) for row in (detail, current) if _inactive(row)]
        if stops:
            inactive.add(uid)
            # An unrelated live refresh cannot redate an inventory stop.
            device["_shutdown_ms"] = max(stops) if all(stops) else 0
            device["_reported_state"] = device["state"]
            device["state"] = "unknown"
        # A stop supersedes both cached rows. For a restart, use only the
        # timestamp of the row that actually reports an enable or live status.
        device["_updated_ms"] = max((
            int(row["lastupdated"]) for row in (detail, current)
            if _fresh(row, now_ms) and (
                uid in inactive or _explicitly_enabled(row)
                or (row is current and device["state"] in ("up", "degraded"))
            )
        ), default=0)
        device["_live_ms"] = int(current["lastupdated"]) if _fresh(current, now_ms) else 0
        for row in (controllers.get(uid), edges.get(uid), live.get(uid)):
            if row and row.get("system-ip"):
                owners[row["system-ip"]].add(uid)
        # Keep both membership claims on disagreement, so neither site can
        # appear complete just because its disputed edge dropped out.
        if uid in edges or device["role"] == "vedge":
            for row in (edges.get(uid), live.get(uid)):
                if row and row.get("site-id"):
                    members[row["site-id"]].add(uid)

    # A system IP is a fabric identifier, not proof of a unique management
    # address. Never offer either claimant of a disputed IP for import.
    for device in devices.values():
        if device["system-ip"] and len(owners[device["system-ip"]]) != 1:
            device["system-ip"] = None

    by_ip = {
        device["system-ip"]: uid for uid, device in devices.items()
        if device["system-ip"] and len(owners[device["system-ip"]]) == 1
        and uid in edges and device["role"] == "vedge" and raw["inventory_complete"]
    }
    sites = dict.fromkeys(members, "unknown")
    site_updated: dict[str, int] = {}
    if all(raw[b] is not None for b in BUCKETS):
        seen: dict[str, set[str]] = defaultdict(set)
        states: dict[str, set[str]] = defaultdict(set)
        disputed = inactive.copy()
        reported: set[str] = set()
        for bucket in BUCKETS:
            for row in raw[bucket]:
                uid, site, ip = row["uuid"], row["site-id"], row["system-ip"]
                seen[site].add(uid)
                states[site].add(_SITE_STATES[bucket])
                if by_ip.get(ip) != uid:
                    disputed.update(owners.get(ip, ()))
                    disputed.add(uid)
                if (uid in reported or devices.get(uid, {}).get("site-id") != site
                        or not _fresh(row, now_ms) or _inactive(row)):
                    disputed.add(uid)
                else:
                    stamp = int(row["lastupdated"])
                    site_updated[site] = min(stamp, site_updated.get(site, stamp))
                reported.add(uid)
        for site, expected in members.items():
            if seen[site] == expected and expected.isdisjoint(disputed) and len(states[site]) == 1:
                sites[site] = next(iter(states[site]))

    links = {}
    for row in raw["transports"] or []:
        uid = by_ip.get(row["system-ip"])
        if uid:
            links[uid, row["color"]] = {
                "disabled": _inactive(row),
                "_reported_ms": _reported_ms(row),
                "_enabled": _explicitly_enabled(row),
                "stale": "lastupdated" in row and not _fresh(row, now_ms),
                "_updated_ms": int(row["lastupdated"]) if _fresh(row, now_ms) else 0,
                **{k: v for k, v in row.items() if k.startswith(("bfdSessions", "controlConnections"))},
            }
    disabled_links = {key for key, row in links.items() if row["disabled"]}
    tunnels: dict[tuple, dict] = {}
    stopped = set()
    for row in raw["tunnels"] or []:
        local, peer = by_ip.get(row["vdevice-name"]), by_ip.get(row["system-ip"])
        if not local or not peer or local == peer:
            continue
        key = (local, row["local-color"], peer, row["color"], row["proto"])
        state = _word(row.get("state"))
        shutdown = _inactive(row)
        if (shutdown or local in inactive or peer in inactive
                or key[:2] in disabled_links or key[2:4] in disabled_links):
            # Either end can report the shutdown. Match only this protocol and
            # these two colors, even when the peer's down row arrived first.
            stopped.add(key)
            stopped.add((peer, row["color"], local, row["local-color"], row["proto"]))
        fresh = key not in tunnels and _fresh(row, now_ms)
        if not fresh or state not in ("up", "down"):
            state = "unknown"
        stop_ms = tunnels.get(key, {}).get("_shutdown_ms")
        if shutdown:
            stamp = _reported_ms(row)
            stop_ms = stamp if stop_ms is None else (max(stamp, stop_ms) if stamp and stop_ms else 0)
        admin = "off" if stop_ms is not None else ""
        if not admin and fresh and _explicitly_enabled(row):
            admin = "on"
        tunnels[key] = {"local": local, "peer": peer, "local-color": row["local-color"],
                        "color": row["color"], "proto": row["proto"], "state": state, "_admin": admin,
                        "_shutdown_ms": stop_ms, "_updated_ms": int(row["lastupdated"]) if fresh else 0}
    for key in stopped:
        if key in tunnels:
            tunnels[key].update(state="unknown", inactive=True, _reported_state=tunnels[key]["state"])
    inactive_paths = Counter(key[:2] for key in stopped)
    active: dict[tuple, set[str]] = defaultdict(set)
    for key, tunnel in tunnels.items():
        if key not in stopped:
            active[key[:2]].add(tunnel["state"])
    link_states, masked = _path_states(
        links, inactive_paths, active, {k: v["site-id"] for k, v in devices.items()}, inactive, disabled_links,
    )
    transports = [
        {"local": uid, "color": color, "state": state, "basis": basis, "_counts": links[uid, color]}
        for (uid, color), (state, basis, _) in link_states.items()
    ]
    for site in masked:
        if sites.get(site) in ("down", "degraded"):
            sites[site] = "unknown"
    _attach_quality(tunnels, raw.get("quality") or [], by_ip, now_ms)
    return {"devices": devices, "sites": sites, "site_updated": site_updated,
            "transports": transports, "tunnels": list(tunnels.values())}


def _tunnel_identity(local: str, local_color: str, peer: str, peer_color: str, proto: str) -> dict:
    return {
        "kind": "vpn", "a": f"d:{local}", "b": f"d:{peer}",
        "a_port": local_color, "b_port": peer_color, "label": f"{local_color} → {peer_color} ({proto})",
    }


def _stored_path(row: dict) -> dict | None:
    """Recover a pre-upgrade pairing only from an unambiguous original label."""
    meta = row.get("meta", {})
    history = meta.get("sdwan_quality", {})
    if path := history.get("path") or history.get("stopped_path"):
        return path
    match = re.fullmatch(r"([\w.-]+) → ([\w.-]+) \(([\w.-]+)\)", row.get("model") or "")
    if not match or not all(str(meta.get(k)).startswith("d:") for k in ("a", "b")):
        return None
    local, peer, proto = match.groups()
    reverse = _tunnel_identity(meta["b"][2:], peer, meta["a"][2:], local, proto)
    return {"local": local, "peer": peer, "reverse": edge_entity_id(source.PROVIDER, reverse)}


def build_snapshot(raw: dict, inventory=None) -> dict:
    """Publish only projected observations. System IPs are local to this fabric."""
    source.require_inventory(raw)
    seen = raw["observations"]
    controllers, edges, live = _inventory(raw)
    nodes: dict[str, dict] = {}
    counts: Counter[str] = Counter()
    links: list[dict] = []
    peers = {
        device["system-ip"]: f"d:{uid}" for uid, device in seen["devices"].items()
        if uid in edges and device["role"] == "vedge" and device["system-ip"] and device["site-id"]
    }
    for uid, device in sorted(seen["devices"].items()):
        detail = controllers.get(uid) or edges.get(uid) or {}
        current = live.get(uid, {})
        site = device["site-id"] or "__unassigned"
        counts[site] += 1
        key = f"d:{uid}"
        section = kv_section("Cisco Catalyst SD-WAN", [
            ("Role", device["role"]), ("UUID", uid), ("System IP", device["system-ip"]),
            ("Version", device["version"]), ("Version source", device["version_source"]),
            ("Access", "Authentication failed" if device["access_warning"] else ""),
        ])
        nodes[key] = {
            "id": key, "site": site, "kind": "appliance", "status": _NODE_STATUS[device["state"]],
            "label": str(current.get("host-name") or detail.get("host-name") or uid),
            # Never advertise this fabric-local identifier as a management or VPN address.
            "system_ip": device["system-ip"] or "",
            "_shutdown_ms": device.get("_shutdown_ms"),
            "_reported_status": _NODE_STATUS[device.get("_reported_state", device["state"])],
            "_updated_ms": device["_updated_ms"],
            "_live_ms": device["_live_ms"],
            "model": str(current.get("device-model") or detail.get("deviceModel") or ""),
            "sdwan_role": device["role"],
            "platform": device["platform"], "sections": [section] if section else [],
        }
        if device["role"] == "vedge":
            routes = (raw.get("routes") or {}).get(uid, []) if peers.get(device["system-ip"]) == key else []
            forwarding.attach(nodes[key], routes, peers)
    sites = [
        {"id": site, "name": "Unassigned" if site == "__unassigned" else f"Site {site}", "device_count": count,
         "_updated_ms": seen["site_updated"].get(site, 0),
         "status": _NODE_STATUS[seen["sites"].get(site, "unknown")], "tags": [], "vpn_mode": "", "sections": []}
        for site, count in counts.items()
    ]
    for transport in seen["transports"]:
        parent = f"d:{transport['local']}"
        color = transport["color"]
        stub = f"wan:{quote(transport['local'], safe='')}:{quote(color, safe='')}"
        nodes[stub] = {
            "id": stub, "site": nodes[parent]["site"], "parent": parent, "kind": "wan", "label": color,
            "status": _NODE_STATUS[transport["state"]], "sections": [],
        }
        links.append({
            "id": f"e{len(links)}", "kind": "uplink", "a": stub, "b": parent, "label": color,
            "b_port": color, "detail": transport["basis"], "status": _EDGE_STATUS[transport["state"]], "sections": [],
            "_counts": transport.get("_counts"),
        })
    for tunnel in seen["tunnels"]:
        local, peer = tunnel["local"], tunnel["peer"]
        local_color, peer_color, proto = tunnel["local-color"], tunnel["color"], tunnel["proto"]
        reverse = _tunnel_identity(peer, peer_color, local, local_color, proto)
        links.append({
            "id": f"e{len(links)}", **_tunnel_identity(local, local_color, peer, peer_color, proto),
            "encap": proto,
            "_reverse_id": edge_entity_id(source.PROVIDER, reverse),
            "_admin": tunnel.get("_admin", ""),
            "_shutdown_ms": tunnel["_shutdown_ms"],
            "_reported_status": _EDGE_STATUS[tunnel.get("_reported_state", tunnel["state"])],
            "_updated_ms": tunnel["_updated_ms"],
            "status": _EDGE_STATUS[tunnel["state"]], "sections": [],
            "inactive": tunnel.get("inactive", False), "probe_class": tunnel.get("probe_class", ""),
            "metric_samples": tunnel.get("metric_samples", []),
        })
    _layout(sites, nodes, links)
    warnings = [
        {"scope": "Manager", "path": name, "status": None, "message": source.read_message(name, part["reason"])}
        for name, part in raw["parts"].items() if not part["complete"]
    ]
    return {
        "schema": SCHEMA_VERSION, "provider": source.PROVIDER, "generated_at": datetime.now(UTC).isoformat(),
        "_pending_quality": True,
        "sdwan_policy": raw.get("policies"),
        "org": {"name": raw.get("name") or "Cisco Catalyst SD-WAN", "id": "", "url": raw["address"]},
        "summary": {
            "sites": len(sites), "devices": len(seen["devices"]), "devices_by_kind": {"appliance": len(seen["devices"])},
            "devices_by_status": dict(Counter(_NODE_STATUS[d["state"]] for d in seen["devices"].values())),
            "transports": len(seen["transports"]), "tunnels": len(seen["tunnels"]), "complete": raw["complete"],
        },
        "collection": {"sources": ["Cisco Catalyst SD-WAN API"], "stats": raw["stats"], "errors": warnings},
        "sites": sites, "nodes": list(nodes.values()), "edges": links,
    }


def _endpoint_history(
    edges: list[dict], stored: list[dict], now: str, stopped_devices: set, observed_ms: int, device_resume: dict,
) -> dict:
    """A color can be disabled before Manager has ever listed a tunnel.
    Keep its pause and return boundary on the transport, not on a guessed path."""
    endpoints = {}
    for row in stored:
        if row["entity_type"] == "uplink":
            meta = row.get("meta") or {}
            if "sdwan_quality" in meta:
                endpoints[meta["b"], row["model"]] = meta["sdwan_quality"]
    for edge in edges:
        if edge["kind"] != "uplink":
            continue
        endpoint = edge["b"], edge["b_port"]
        prior = endpoints.get(endpoint, {})
        counts = edge["_counts"]
        # A router restart invalidates old measurements, not a separate
        # administrative stop of this color. Only the color can lift that.
        enabled = prior.get("enabled_ms", 0)
        resumed = max(prior.get("resumed_ms", 0), device_resume.get(edge["b"], 0))
        if _replayed(counts["_reported_ms"], resumed):
            disabled = counts["disabled"] and not _replayed(counts["_reported_ms"], enabled)
            counts = edge["_counts"] = {**counts, "stale": True, "disabled": disabled}
        paused = counts["disabled"]
        after = prior.get("after", "")
        stopped_at = prior.get("stopped_at_ms", 0)
        if paused:
            stopped_at = _shutdown_boundary(stopped_at, counts["_reported_ms"], observed_ms)
        elif prior.get("paused"):
            # A dated row from before the stop is a cached reading, whatever
            # it says. Rows without a date can only be judged by content.
            cached = 0 < counts["_updated_ms"] <= stopped_at
            working = edge["b"] not in stopped_devices and any(
                _count_state(counts, key).working for key in ("bfdSessions", "controlConnections")
            )
            if counts["stale"] or cached or not (counts["_enabled"] or working):
                paused = True
            else:
                after = max(after, now)
                enabled = counts["_updated_ms"] or observed_ms
                resumed = max(resumed, enabled)
        if paused or after or resumed:
            info = {"paused": paused, "after": after, "resumed_ms": resumed, "enabled_ms": enabled}
            if paused:
                info["stopped_at_ms"] = stopped_at
            edge["sdwan_quality"] = endpoints[endpoint] = info
    return endpoints


def _transport_faults(previous: dict) -> dict:
    """A missing uplink retains its last row. Its router can have newer
    session evidence, including an empty map when the last fault cleared."""
    pending, gaps = {}, {}
    for (kind, ident), old in previous.items():
        meta = old.get("meta", {})
        if kind == "device":
            for color, faults in meta.get("sdwan_quality", {}).get("missing_transports", {}).items():
                gaps[ident, color] = faults
        elif kind == "uplink" and meta.get("b") and (old.get("alert_state") or meta.get("sdwan_failures")):
            # Pre-existing rows only had the display detail.
            control = meta.get("sdwan_control_basis") or meta.get("detail") in ("control only", "control connections")
            faults = meta.get("sdwan_failures", ["control" if control else "bfd"])
            # Older snapshots named the unresolved counters without dates.
            pending[meta["b"], old["model"]] = faults if isinstance(faults, dict) else dict.fromkeys(faults, 0)
    return pending | gaps


def _restore_shutdowns(
    edges: list[dict], previous: dict, endpoints: dict, devices: dict, stopped_devices: set, observed_ms: int,
    device_resume: dict,
) -> tuple[set, dict]:
    """Missing BFD detail does not undo a shutdown. Use the same exact
    session pair for the tunnel pause and both colors' aggregate counts."""
    device_sites = {device: node["site"] for device, node in devices.items()}
    tunnels = {edge_entity_id(source.PROVIDER, e): e for e in edges if e["kind"] == "vpn"}
    admin = {ident: edge.pop("_admin", "") for ident, edge in tunnels.items()}
    updated = {ident: edge.pop("_updated_ms") for ident, edge in tunnels.items()}
    reporters: dict[str, int] = {}
    # `resumed` bounds operational evidence from either endpoint. In
    # contrast, a session enable belongs to the end that stopped it.
    enabled: dict[str, int] = {}
    stopped_colors = {endpoint for endpoint, info in endpoints.items() if info.get("paused")}
    stopped = set()
    active: dict[tuple, set[str]] = defaultdict(set)
    sessions: dict[tuple, dict[str, int | None]] = defaultdict(dict)
    paths = {}
    resumed: dict[str, int] = {}
    site_resume: dict[str, int] = defaultdict(int)
    for device, at in device_resume.items():
        if device in device_sites:
            site_resume[device_sites[device]] = max(site_resume[device_sites[device]], at)
    for (device, _), info in endpoints.items():
        if device in device_sites:
            site_resume[device_sites[device]] = max(site_resume[device_sites[device]], info.get("resumed_ms", 0))

    def remember_pair(ident: str, reverse: str, local: tuple, peer: tuple) -> None:
        paths[ident] = local, reverse
        paths[reverse] = peer, ident
        for endpoint in (local, peer):
            if endpoint[0] in stopped_devices or endpoint in stopped_colors:
                stopped.add((local, ident))
                stopped.add((peer, reverse))
            at = max(device_resume.get(endpoint[0], 0), endpoints.get(endpoint, {}).get("resumed_ms", 0))
            resumed[ident] = resumed[reverse] = max(resumed.get(ident, 0), at)

    # A pair may lose either or both rows. A newer reading on one end
    # supersedes an older missing row, even if the two ends alternate.
    for (kind, ident), old in previous.items():
        if kind != "tunnel":
            continue
        meta = old.get("meta", {})
        history = meta.get("sdwan_quality", {})
        path = _stored_path(old)
        if not path:
            continue
        reverse = path["reverse"]
        other = previous.get(("tunnel", reverse), {})
        if (str(other.get("last_seen") or ""), not other.get("missing")) > (
            str(old.get("last_seen") or ""), not old.get("missing")
        ):
            continue
        local = meta["a"], path["local"]
        peer = meta["b"], path["peer"]
        # A transport may be shut down on the very read that loses both
        # sessions. The last known pair still explains the peer's count.
        remember_pair(ident, reverse, local, peer)
        resume = max(resumed[ident], history.get("resumed_ms", 0))
        for owner, at in history.get("enabled_ms", {}).items():
            enabled[owner] = max(enabled.get(owner, 0), at)
        prior = history.get("stopped_by", {})
        if not isinstance(prior, dict) or "stopped_path" in history:
            # Older rows recorded just the reporting directions.
            last = parse_time(old.get("last_seen"))
            owners = prior or ([ident] if "stopped_path" in history else [])
            prior = dict.fromkeys(owners, int(last.timestamp() * 1000) if last else observed_ms)
        for owner, since in prior.items():
            # Down is not a restart. Require a later working session or
            # a later explicit enable from the end that stopped it.
            restarts = [
                updated[k] for k in (ident, reverse) if k in tunnels and updated[k] > since
                and (
                    (k == owner and admin[k] == "on")
                    or ((local, ident) not in stopped and updated[k] >= resumed[ident]
                        and tunnels[k]["status"] == _EDGE_STATUS["up"])
                )
            ]
            if restarts:
                enabled[owner] = max(enabled.get(owner, 0), min(restarts))
                resume = max(resume, enabled[owner])
            else:
                reporters[owner] = max(since, reporters.get(owner, 0))
        resumed[ident] = resumed[reverse] = resume

    for ident, edge in tunnels.items():
        local = edge["a"], edge["a_port"]
        peer = edge["b"], edge["b_port"]
        reverse = edge["_reverse_id"]
        remember_pair(ident, reverse, local, peer)
        stop_ms = edge.pop("_shutdown_ms")
        if stop_ms is not None and not _replayed(stop_ms, enabled.get(ident, 0)):
            reporters[ident] = _shutdown_boundary(
                reporters.get(ident, 0), stop_ms, observed_ms, max(updated[ident], updated.get(reverse, 0)),
            )

    pending = _transport_faults(previous)
    links = {}
    for edge in edges:
        if edge["kind"] == "uplink" and (counts := edge.pop("_counts", None)):
            endpoint = edge["b"], edge["b_port"]
            links[endpoint] = counts

    # A restart is not a fresh reading of the other end. Qualify each
    # direction and its aggregate separately, even when BFD detail is gone.
    # Only this session can explain an old count, never the peer's controls.
    for ident, (local, reverse) in paths.items():
        at = resumed[ident]
        if local[0] in device_sites:
            site = device_sites[local[0]]
            site_resume[site] = max(site_resume[site], at)
        paused = (local, ident) in stopped or ident in reporters or reverse in reporters
        cached = ident in updated and updated[ident] < at
        counted_at = links.get(local, {}).get("_updated_ms", 0)
        cached_count = counted_at < at if counted_at else cached
        if paused or cached_count:
            stopped.add((local, ident))
        if ident not in tunnels:
            continue
        edge = tunnels[ident]
        reported = edge.pop("_reported_status")
        edge["_stopped_by"] = {k: reporters[k] for k in (ident, reverse) if k in reporters}
        edge["_enabled_ms"] = {k: enabled[k] for k in (ident, reverse) if k in enabled}
        edge["_resumed_ms"] = at
        if paused or cached:
            # A replay is a gap, not another administrative pause.
            edge.update(inactive=paused, status=_EDGE_STATUS["unknown"], metric_samples=[])
        else:
            edge.update(inactive=False, status=reported)
            active[local].add(edge_state(reported))
            if reported == _EDGE_STATUS["down"]:
                sessions[local][ident] = updated[ident]
            elif reported == _EDGE_STATUS["up"] and ident in pending.get(local, {}):
                sessions[local][ident] = None
    # As with stale counts, apply only the individual session observations.
    # Do not publish a transport or advance its last-seen time during a gap.
    missing = {key for key in pending.keys() | sessions.keys() if key not in links and key[0] in devices}
    links.update({key: {"stale": True} for key in missing})
    states, masked = _path_states(
        links, Counter(key for key, _ in stopped), active, device_sites, stopped_devices, stopped_colors, pending, sessions,
    )
    for device, color in missing:
        history = devices[device]["sdwan_quality"]
        history.setdefault("missing_transports", {})[color] = states[device, color][2]
    for edge in edges:
        if edge["kind"] == "uplink" and (edge["b"], edge["b_port"]) in states:
            state, basis, unresolved = states[edge["b"], edge["b_port"]]
            # Empty is meaningful while the alert is open: no failed
            # counters remain. Only legacy rows lack this field altogether.
            edge.update(status=_EDGE_STATUS[state], detail=basis, sdwan_failures=unresolved)
    return masked, site_resume


def qualify_history(snapshot: dict, stored: list[dict], now: str) -> dict:
    """Qualify control recoveries and Manager's rolling hour against the last collection.

    The saved entity metadata outlives the client session and missing reads.
    Boundaries are exclusive: evidence from the second of a change could
    belong to either side of it. Leave the input reusable for a later pass.
    """
    previous = {(r["entity_type"], r["entity_id"]): r for r in stored}
    observed_ms = int((parse_time(now) or datetime.now(UTC)).timestamp() * 1000)
    nodes = [dict(n) for n in snapshot["nodes"]]
    edges = [dict(e) for e in snapshot["edges"]]
    sites = [dict(s) for s in snapshot["sites"]]
    bound_after = {}
    device_resume = {}
    awaiting_sites = set()
    # A remembered pair can outlast both the router and its transport
    # rows. Its peer still needs the router's stop and restart boundaries.
    stopped_devices = set()
    for (kind, ident), row in previous.items():
        if kind != "device":
            continue
        history = row.get("meta", {}).get("sdwan_quality", {})
        if history.get("paused"):
            stopped_devices.add(ident)
        if history.get("awaiting_live_ms"):  # Older rows stored an exclusive cutoff.
            device_resume[ident] = history["awaiting_live_ms"] + 1
        elif history.get("resumed_ms"):
            device_resume[ident] = history["resumed_ms"]
    for node in nodes:
        if node["kind"] != "appliance":
            continue
        device = node["id"]
        old = previous.get(("device", device), {})
        prior = old.get("meta", {}).get("sdwan_quality", {})
        ip = node["system_ip"]
        # Only the first inventory may backfill without evidence of continuity.
        # A returning UUID can also have lent its IP to another router while
        # absent. Save the boundary even if BFD has not reported a path yet.
        after = prior.get("after", "")
        if stored and (old.get("missing") or not ip or prior.get("system_ip") != ip or prior.get("paused")):
            after = max(after, now)
        bound_after[device] = after
        evidence_ms, live_ms = node.pop("_updated_ms"), node.pop("_live_ms")
        stopped_at = prior.get("stopped_at_ms", 0)
        if prior.get("paused") and not stopped_at:
            last = parse_time(old.get("last_seen"))
            stopped_at = int(last.timestamp() * 1000) if last else observed_ms
        # An enable in inventory says nothing about reachability. Each
        # dependent reading must be from the restart or later, including
        # when Manager replays an older page after a good collection.
        resumed = device_resume.get(device, 0)
        stop_ms = node.pop("_shutdown_ms")
        reported = node.pop("_reported_status")
        if stop_ms is not None:
            if _replayed(stop_ms, resumed):
                node["status"] = reported
            else:
                stopped_at = _shutdown_boundary(stopped_at, stop_ms, observed_ms, evidence_ms)
        elif stopped_at and evidence_ms > stopped_at:
            resumed = evidence_ms
            stopped_at = 0
        node["sdwan_quality"] = {"system_ip": ip, "after": after, "paused": bool(stopped_at)}
        # Quality must restart after a missed collection, but alarms from
        # before the gap still belong to this UUID if its IP is unchanged.
        # Bound the saved history and never bridge the unobserved interval.
        if ip and prior.get("system_ip") == ip and not prior.get("paused"):
            windows = prior.get("previous_ip_windows", [])
            if old.get("missing") and old.get("first_seen"):
                windows = alarms.ownership_windows(old)[-32:]
            if windows:
                node["sdwan_quality"]["previous_ip_windows"] = windows
        if resumed:
            device_resume[device] = node["sdwan_quality"]["resumed_ms"] = resumed
        if stopped_at:
            node["status"] = _NODE_STATUS["unknown"]
            node["sdwan_quality"]["stopped_at_ms"] = stopped_at
            stopped_devices.add(device)
        else:
            stopped_devices.discard(device)
            if live_ms < resumed:
                node["status"] = _NODE_STATUS["unknown"]
                awaiting_sites.add(node["site"])

    endpoints = _endpoint_history(edges, stored, now, stopped_devices, observed_ms, device_resume)
    masked, site_resume = _restore_shutdowns(
        edges, previous, endpoints, {n["id"]: n for n in nodes if n["kind"] == "appliance"},
        stopped_devices, observed_ms, device_resume,
    )
    for site in sites:
        if site.pop("_updated_ms") < site_resume.get(site["id"], 0) or (
            site["id"] in masked | awaiting_sites and site["status"] in (_NODE_STATUS["down"], _NODE_STATUS["degraded"])
        ):
            site["status"] = _NODE_STATUS["unknown"]
    wan_nodes = {n["id"]: n for n in nodes if n["kind"] == "wan"}
    for edge in edges:
        if edge["kind"] == "uplink":
            wan_nodes[edge["a"]]["status"] = _NODE_STATUS[edge_state(edge["status"])]
            continue
        if edge["kind"] != "vpn":
            continue
        old = previous.get(("tunnel", edge_entity_id(source.PROVIDER, edge)), {})
        prior = old.get("meta", {}).get("sdwan_quality", {})
        reverse_id = edge.pop("_reverse_id")
        reverse = previous.get(("tunnel", reverse_id))
        was_paused = prior.get("paused", False)
        # BFD may first report the return direction after a shutdown. Carry
        # that pause on the known direction until the peer has its own row.
        # Probe classes and ordinary gaps remain strictly directional.
        if not old and reverse:
            other = reverse.get("meta", {}).get("sdwan_quality", {})
            was_paused = other.get("paused") or other.get("reverse_pending", False)
        after = max(
            prior.get("after", ""), bound_after[edge["a"]], bound_after[edge["b"]],
            endpoints.get((edge["a"], edge["a_port"]), {}).get("after", ""),
            endpoints.get((edge["b"], edge["b_port"]), {}).get("after", ""),
        )
        paused = edge["inactive"] or (was_paused and edge["status"] == "unknown")
        if old.get("missing") or (was_paused and not paused):
            # A stopped session might disappear from BFD altogether. Keep
            # the return boundary even if the quality read itself failed.
            after = max(after, now)
        probe = prior.get("probe_class", "")
        samples = edge["metric_samples"]
        if paused or (probe and probe != edge["probe_class"]):
            samples = []
        edge["metric_samples"] = [s for s in samples if s["at"] > after]
        if edge["metric_samples"]:
            probe = edge["probe_class"]
        edge["sdwan_quality"] = {
            "after": after, "paused": paused, "probe_class": probe,
            "path": {"local": edge["a_port"], "peer": edge["b_port"], "reverse": reverse_id},
            "stopped_by": edge.pop("_stopped_by"),
            "enabled_ms": edge.pop("_enabled_ms"),
            "resumed_ms": edge.pop("_resumed_ms"),
        }
        if not reverse and (was_paused or prior.get("reverse_pending")):
            edge["sdwan_quality"]["reverse_pending"] = True

    statuses = Counter(n["status"] for n in nodes if n["kind"] == "appliance")
    qualified = {**snapshot, "nodes": nodes, "edges": edges, "sites": sites,
                 "summary": {**snapshot["summary"], "devices_by_status": dict(statuses)}}
    qualified.pop("_pending_quality")
    return qualified
