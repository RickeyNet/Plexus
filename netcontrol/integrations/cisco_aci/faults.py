"""Turn a complete APIC fault read into one ordered observation per occurrence."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

from netcontrol.integrations.traffic import store_time

from . import PROVIDER

_SEVERITY = {"critical": "critical", "major": "critical", "minor": "warning", "warning": "warning", "info": "info"}
_PENDING = {"soaking", "soaking-clearing", "raised-clearing"}
_ACK = {"yes": True, "true": True, "1": True, "no": False, "false": False, "0": False}
# A configuration fault on a down switch is still a separate problem.
_OUTAGES = {
    "device": {"node-down", "node-inactive", "node-unreachable", "node-not-reachable", "fabric-node-down"},
    "link": {"link-down", "fabric-link-down", "interface-down"},
    "uplink": {"link-down", "interface-down", "port-down"},
    "tunnel": {"tunnel-down"},
    "peering": {"adjacency-down", "peer-down", "bgp-peer-down", "ospf-adjacency-down"},
}


def _timestamp(text: str) -> datetime | None:
    try:
        value = datetime.fromisoformat(text)
        return value.astimezone(UTC) if value.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _state(lifecycle: str, severity: str) -> str:
    if lifecycle == "raised" and severity in _SEVERITY:
        return "open"
    if lifecycle in _PENDING and severity in (*_SEVERITY, "cleared"):
        return "pending"
    if (lifecycle == "retaining" and severity in ("", "cleared")) or (not lifecycle and severity == "cleared"):
        return "resolved"
    return "uncertain"


def parent_index(nodes: list[dict], tracked: list[dict]) -> dict[str, dict]:
    """The parent is the exact DN, never a prefix, IP, or another node in the pod."""
    # A controller can still report a node's fault after that node drops
    # out of fabricNode. Keep exact matches from this source's tracker.
    parents = {t["entity_id"]: t for t in tracked}
    for node in nodes:
        if node["role"] in ("controller", "leaf", "spine"):
            dn = node["dn"]
            parents[dn] = {"entity_type": "device", "name": node.get("name") or dn, "site": dn.split("/")[1]}
    return parents


def events(rows: list[dict], org: dict, parents: dict[str, dict], scan: str) -> tuple[list[dict], bool]:
    """Project a bounded batch after the collector has verified DN uniqueness."""
    now = datetime.now(UTC)
    batch = []
    uncertain = False
    for row in rows:
        created = _timestamp(row.get("created", ""))
        changed = _timestamp(row.get("lastTransition", ""))
        code = row.get("code", "")
        if (not created or not changed or not created <= changed <= now
                or not code or not row["dn"].endswith("/fault-" + code)):
            uncertain = True
            continue
        identity = f"{row['dn']}\0{created.isoformat()}"
        key = f"{PROVIDER}:{org['id']}:{hashlib.sha256(identity.encode()).hexdigest()}"
        revision = changed.isoformat(timespec="microseconds")
        severity, lifecycle = row.get("severity", ""), row.get("lc", "")
        state = _state(lifecycle, severity)
        if state == "resolved" and changed == created:
            state = "uncertain"
        uncertain |= state == "uncertain"
        parent = row["parent"]
        subject = parents.get(parent, {})
        kind = subject.get("entity_type", "")
        cause = row.get("cause", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", cause):
            cause = ""
        ack = row.get("ack", "").lower()
        occur = row.get("occur", "")
        batch.append({
            "key": key, "state": state, "org_ref": org["id"], "org_name": org["name"],
            "entity_type": kind, "entity_id": parent, "entity_name": subject.get("name") or parent,
            "site": subject.get("site", ""), "tracker_scope": "entity" if cause in _OUTAGES.get(kind, ()) else "",
            "condition": code, "event_type": "Fault", "event_sub_type": severity,
            "title": f"APIC fault {code}", "message": cause, "severity": _SEVERITY.get(severity, "info"),
            "started_at": store_time(created), "resolved_at": store_time(changed) if state == "resolved" else "",
            "vendor_event_id": row["dn"],
            "detail": {
                "scan": scan, "created": created.isoformat(), "lastTransition": revision,
                "lc": lifecycle if lifecycle in (*_PENDING, "raised", "retaining") else "unknown",
                "severity": severity if severity in (*_SEVERITY, "cleared") else "unknown",
                "ack": _ACK.get(ack),
                "occur": int(occur) if re.fullmatch(r"[0-9]{1,10}", occur) else None,
                "observation": state,
            },
        })
    return batch, uncertain
