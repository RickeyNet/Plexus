"""Map BIG-IP configuration and statistics to HA links and monitored services.

Join by full path within the source (and within the pool for a member).
A missing statistics read is not an observation. A reported unknown or
administrative stop is an observation, but contributes no downtime.
"""

from __future__ import annotations

from typing import Any

from netcontrol.integrations.bigip.collector import is_true
from netcontrol.integrations.traffic import byte_count, counter_pair, traffic_block
from netcontrol.integrations.vsphere.metrics import Metric

CONNECTIONS = "bigip_connections"
METRICS = {CONNECTIONS: Metric("Current connections", "count")}

_DEVICE = {"active": "online", "standby": "online", "forcedoffline": "alerting", "offline": "offline"}
_SYNC = {
    "insync": "online", "standalone": "online", "syncing": "online",
    "awaitinginitialsync": "alerting", "changespending": "alerting", "notalldevicessynced": "alerting",
    "syncfailure": "alerting", "disconnected": "alerting", "outofsync": "alerting",
}
_HEALTH = {"available": "online", "unavailable": "alerting", "offline": "offline"}
_DISABLED = {"disabled", "disabledbyparent", "parentdisabled", "userdisabled", "forcedoffline", "userdown"}


def _word(value: Any) -> str:
    return str(value or "").lower().replace("-", "").replace("_", "").replace(" ", "")


def _group_status(rows: dict | None, path: str, *, sole_group: bool) -> str:
    """An unqualified status belongs to a group only if there is just one."""
    rows = rows or {}
    for key, entry in rows.items():
        fields = entry["fields"]
        group = fields.get("deviceGroup") or fields.get("groupName") or fields.get("tmName")
        if (group or key) == path or (not group and sole_group and len(rows) == 1 and not key.startswith("/")):
            return str(fields.get("status") or "")
    return ""


def device_role(device: dict, raw: dict) -> tuple[str, str]:
    role = str(device.get("failoverState") or "")
    if not role and is_true(device.get("selfDevice")):
        readings = list((raw.get("failover_status") or {}).values())
        if len(readings) == 1:
            role = str(readings[0]["fields"].get("status") or "")
    return role, _DEVICE.get(_word(role), "unknown")


def ha_block(raw: dict, devices: dict[str, str], local: str) -> dict:
    """Floating traffic groups report a role per device, sync a state per group."""
    groups = [g for g in raw.get("device_groups") or [] if g.get("fullPath") and not is_true(g.get("hidden"))]
    links: list[dict[str, str]] = []
    complete = True
    peers: set[str] = set()
    for group in groups:
        path = group["fullPath"]
        if group.get("type") == "sync-failover":
            if group.get("devices") is None:
                complete = False
            peers.update(d["fullPath"] for d in group.get("devices") or [] if d.get("fullPath"))
        status = _group_status(raw.get("sync_status"), path, sole_group=len(groups) == 1)
        if status:
            links.append({
                "id": f"sync:{path}", "name": f"Configuration sync {path}", "device": local,
                "kind": "Configuration sync", "status": _SYNC.get(_word(status), "unknown"), "raw_status": status,
            })
        else:
            complete = False

    floating = {
        g["fullPath"] for g in raw.get("traffic_groups") or [] if g.get("fullPath") and is_true(g.get("isFloating"))
    }
    roles: dict[str, dict[str, str]] = {}
    for entry in (raw.get("traffic_group_status") or {}).values():
        fields = entry["fields"]
        traffic, peer = fields.get("trafficGroup"), fields.get("deviceName")
        if traffic in floating and peer in peers and peer in devices:
            roles.setdefault(traffic, {})[peer] = str(fields.get("failoverState") or "")
    for traffic in sorted(floating):
        members = roles.get(traffic, {})
        if members.keys() != peers:
            complete = False
        # A lone healthy member has lost redundancy. Missing statistics
        # alone are not evidence that a peer stopped answering.
        healthy = sum(_DEVICE.get(_word(r)) == "online" for r in members.values())
        for peer, role in members.items():
            word = _word(role)
            state = _DEVICE.get(word, "unknown")
            if state == "online" and healthy == 1:
                if members.keys() != peers:
                    continue  # incomplete peer list: neither lose redundancy nor restore it
                if all(_DEVICE.get(_word(r)) in {"online", "offline"} for r in members.values()):
                    state = "alerting"
            tracked_role = {"active": "master", "standby": "backup"}.get(word, role)
            links.append({
                "id": f"traffic:{devices[peer]}:{traffic}", "name": f"{peer} traffic group {traffic}",
                "device": devices[peer], "kind": "Traffic group", "status": state,
                "raw_status": tracked_role, "role": tracked_role,
            })
    return {"device": local, "links": links, "complete": complete}


def _health(config: dict, fields: dict) -> tuple[str, str]:
    enabled = _word(fields.get("status.enabledState"))
    session = _word(config.get("session"))
    state = _word(config.get("state"))
    if state in {"userdown", "forcedoffline"} or enabled == "forcedoffline" or session == "forcedoffline":
        return "unknown", "forced offline"
    if (
        is_true(config.get("disabled")) or _word(config.get("enabled")) == "false"
        or state in _DISABLED or enabled in _DISABLED or session in _DISABLED
        or _word(fields.get("sessionStatus")) in _DISABLED
    ):
        return "unknown", "disabled"
    raw = str(fields.get("status.availabilityState") or "unknown")
    monitor = _word(fields.get("monitorStatus"))
    if enabled != "enabled" or monitor == "unchecked":
        return "unknown", "unchecked" if monitor == "unchecked" else raw
    if monitor == "down" and _word(raw) == "available":
        return "unknown", raw
    return _HEALTH.get(_word(raw), "unknown"), raw


def _service(key: str, kind: str, path: str, device: str, config: dict, entry: dict | None) -> dict[str, Any] | None:
    fields = entry["fields"] if entry else {}
    status, raw = _health(config, fields)
    if not entry and raw not in {"disabled", "forced offline"}:
        return None  # only an explicit administrative stop is known from configuration alone
    service: dict[str, Any] = {
        "id": key, "kind": kind, "name": f"{kind} {path}", "site": "bigip", "device": device,
        "status": status, "raw_status": raw, "reason": str(fields.get("status.statusReason") or ""),
    }
    side = "clientside" if kind == "Virtual server" else "serverside"
    bits = counter_pair(fields.get(f"{side}.bitsIn"), fields.get(f"{side}.bitsOut"))
    if bits is not None:
        service["traffic"] = traffic_block(key, None, {device: bits}, counter_bits=True)
    if kind != "Pool member" or f"{side}.curConns" in fields:
        service["values"] = {CONNECTIONS: byte_count(fields.get(f"{side}.curConns"))}
    return service


def services(raw: dict, device: str) -> list[dict]:
    found = []
    for virtual in raw.get("virtual_servers") or []:
        path = virtual.get("fullPath")
        entry = (raw.get("virtual_server_status") or {}).get(path)
        if path and (service := _service(f"virtual:{path}", "Virtual server", path, device, virtual, entry)):
            if virtual.get("pool"):
                service["pool"] = f"pool:{virtual['pool']}"
            found.append(service)

    for pool in raw.get("pools") or []:
        path = pool.get("fullPath")
        entry = (raw.get("pool_status") or {}).get(path)
        if not path:
            continue
        key = f"pool:{path}"
        service = _service(key, "Pool", path, device, pool, entry)
        if not service:
            continue
        children = (entry or {}).get("children", {}).get("members", {}).get("children", {})
        members = []
        for member in pool.get("members") or []:
            name = member.get("fullPath")
            if not name:
                continue
            item = _service(
                f"member:{path}:{name}", "Pool member", f"{path} / {name}", device, member, children.get(name)
            )
            if not item:
                continue
            if service["raw_status"] == "disabled":
                item.update(status="unknown", raw_status="disabled")
            item["pool"] = key
            members.append(item)
        enabled = [m for m in members if m["raw_status"] not in {"disabled", "forced offline"}]
        if members and not enabled and len(members) == len(pool["members"]):
            service.update(status="unknown", raw_status="disabled")
        elif service["status"] == "online" and any(m["status"] == "offline" for m in enabled):
            service.update(status="alerting", reason="An enabled pool member is down")
        elif service["status"] == "online" and (
            pool.get("members") is None or len(members) != len(pool["members"])
        ):
            # An incomplete read cannot clear an existing loss-of-member alert.
            service.update(status="unknown", reason="Member status incomplete")
        found.append(service)
        found.extend(members)
    return found
