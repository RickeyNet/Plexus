"""
topology.py -- Topology visualization, discovery, and change-tracking routes.

Object scope: a caller limited to selected inventory groups sees the hosts of
those groups and the links between them, plus the neighbors those hosts
report that are not inventory hosts (``LinkScope``); a link to a host outside
the scope is left out, and so are the Meraki, Cato and cloud organizations.
Discovery, acknowledgements and node positions are confined to the caller's
groups.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request

import netcontrol.routes.state as state
from netcontrol import port_links
from netcontrol.db_errors import client_error_for
from netcontrol.device_neighbors import name_key as _name_key
from netcontrol.integrations.meraki.unified import external_key, external_keys
from netcontrol.integrations.provider_keys import FABRIC_PROVIDERS
from netcontrol.interface_rules import normalize_interface_name as _normalize_iface, port_key
from netcontrol.managed_targets import ADDRESS_AWAITING_CONFIRMATION, split_by_confirmation
from netcontrol.neighbor_kind import PHONE_CAPABILITIES, capability_words, neighbor_is_end_device
from netcontrol.object_scope import (
    ObjectScope,
    group_filter,
    readable_host_ids,
    request_scope,
    require_group,
    require_host,
    scoped,
)
from netcontrol.payload_cache import JsonPayload, PayloadCache, json_response
from netcontrol.prefix_index import PrefixIndex
from netcontrol.routes import topology_monitoring
from netcontrol.routes.metrics_engine import (
    TOPOLOGY_32_COUNTER_SOURCE,
    TOPOLOGY_HC_COUNTER_SOURCE,
    _counter_delta,
    _parse_db_time,
    counter_bits,
    db_time_text,
    is_poll_counter_source,
)
from netcontrol.routes.shared import DISCOVERY_RUNS, LIVE_STREAMS, fan_out
from netcontrol.routes.snmp import (  # noqa: F401
    _discover_neighbors,
    _infer_device_category,
    _resolve_snmp_secrets,
    _snmp_walk,
    device_snmp_engine,
)
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

LOGGER = configure_logging("plexus.topology")

# Two routers: one for topology-feature routes, one for admin routes
router = APIRouter()
admin_router = APIRouter()


# ── Helpers ──────────────────────────────────────────────────────────────────


def _normalize_link_key(
    source_host_id: int,
    source_interface: str,
    target_device_name: str,
    target_interface: str,
) -> tuple:
    """Normalize a link key so minor SNMP string variations don't cause false
    change detections (case, domain suffix, whitespace)."""
    # Strip domain suffixes (e.g. "switch1.domain.local" → "switch1")
    tgt = target_device_name.strip().lower().split(".")[0]
    return (
        source_host_id,
        source_interface.strip().lower(),
        tgt,
        target_interface.strip().lower(),
    )


async def _write_links_and_stats(host_id: int, neighbors: list[dict], if_stats: list[dict]) -> None:
    """Persist one host's discovered neighbors and interface counters.

    Two batched writes instead of a delete plus one round-trip per row. The
    neighbors are remembered per port first (``port_links``): the links hold
    only what this read saw, so a lost uplink is gone from them.
    """
    await port_links.record_neighbors(host_id, neighbors)
    await db.replace_topology_links_for_host(
        host_id,
        [
            {
                "source_host_id": n["source_host_id"],
                "source_ip": n["source_ip"],
                "source_interface": n["local_interface"],
                "target_host_id": None,
                "target_ip": n.get("remote_ip", ""),
                "target_device_name": n["remote_device_name"],
                "target_interface": n["remote_interface"],
                "protocol": n["protocol"],
                "target_platform": n.get("remote_platform", ""),
                "target_capabilities": n.get("remote_capabilities", ""),
            }
            for n in neighbors
        ],
    )
    if if_stats:
        rows = await _topology_stat_rows(host_id, if_stats)
        if rows:
            await db.upsert_interface_stats_batch(rows)
    # Links/stats changed → drop the assembled-topology cache so the next
    # /api/topology load reflects this discovery instead of a stale snapshot.
    invalidate_topology_cache()


# A monitoring poll's counters newer than this are kept: topology discovery
# does not overwrite them (the poll reads more often, so its rates are the
# better ones); an older poll row (monitoring off for the host) is taken over.
_POLL_COUNTERS_FRESH_SECONDS = 3600


async def _topology_stat_rows(host_id: int, if_stats: list[dict]) -> list[tuple]:
    """The ``interface_stats`` rows of one discovery's counters. An
    interface whose octets the walk did not return, or whose stored counters
    are a recent monitoring poll's, is left as stored: discovery and the poll
    never share a baseline (``counter_source``)."""
    existing = {int(r["if_index"]): r for r in await db.get_interface_stats_for_host(host_id)}
    now = datetime.now(UTC)
    rows: list[tuple] = []
    for s in if_stats:
        if s.get("in_octets") is None or s.get("out_octets") is None:
            continue
        stored = existing.get(int(s["if_index"]))
        if stored is not None and is_poll_counter_source(stored.get("counter_source")):
            polled = _parse_db_time(stored.get("polled_at"))
            if polled is not None and (now - polled).total_seconds() < _POLL_COUNTERS_FRESH_SECONDS:
                continue
        read_at = _parse_db_time(s.get("read_at"))
        source = TOPOLOGY_32_COUNTER_SOURCE if s.get("counter_bits") == 32 else TOPOLOGY_HC_COUNTER_SOURCE
        rows.append(
            (
                s["host_id"],
                s["if_index"],
                s["if_name"],
                s["if_speed_mbps"],
                s["in_octets"],
                s["out_octets"],
                db_time_text(read_at) if read_at is not None else None,
                source,
            )
        )
    return rows


def _normalize_ip_text(raw_ip: str) -> str:
    text = str(raw_ip or "").strip()
    if not text:
        return ""
    try:
        if "/" in text:
            return str(ipaddress.ip_interface(text).ip)
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


def _build_ipam_subnet_index(subnets: list[dict]) -> PrefixIndex[dict]:
    """The IPAM subnets indexed once per build, so each node is one lookup
    instead of a scan of every subnet."""
    indexed: list[tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, dict]] = []
    for row in subnets:
        subnet_text = str(row.get("subnet") or "").strip()
        if not subnet_text:
            continue
        try:
            network = ipaddress.ip_network(subnet_text, strict=False)
        except ValueError:
            continue
        indexed.append((network, row))
    return PrefixIndex(indexed)


def _match_ipam_subnet(ip_text: str, subnet_index: PrefixIndex[dict]) -> dict | None:
    normalized = _normalize_ip_text(ip_text)
    if not normalized:
        return None
    try:
        addr = ipaddress.ip_address(normalized)
    except ValueError:
        return None

    row = subnet_index.match(addr)
    if row is None:
        return None
    return {
        "subnet": row.get("subnet") or "",
        "utilization_pct": row.get("utilization_pct"),
        "source_types": list(row.get("source_types") or []),
    }


async def _record_topology_changes(
    host: dict,
    old_link_keys: set[tuple],
    new_link_keys: set[tuple],
    new_neighbors: list[dict],
    old_links: list[dict],
) -> None:
    """Compare old vs new link keys and record added/removed changes."""
    hostname = host.get("hostname", "")

    # Links that were removed (present before, gone now)
    removed_keys = old_link_keys - new_link_keys
    for key in removed_keys:
        _src_id, src_iface, tgt_name, tgt_iface = key
        # Find protocol from old links (compare normalized)
        protocol = ""
        target_ip = ""
        for ol in old_links:
            if (
                _normalize_link_key(
                    ol["source_host_id"], ol["source_interface"], ol["target_device_name"], ol["target_interface"]
                )
                == key
            ):
                protocol = ol.get("protocol", "")
                target_ip = ol.get("target_ip", "")
                break
        await db.insert_topology_change(
            change_type="removed",
            source_host_id=host["id"],
            source_hostname=hostname,
            source_interface=src_iface,
            target_device_name=tgt_name,
            target_interface=tgt_iface,
            target_ip=target_ip,
            protocol=protocol,
        )

    # Links that were added (not present before, present now)
    added_keys = new_link_keys - old_link_keys
    for key in added_keys:
        _src_id, src_iface, tgt_name, tgt_iface = key
        protocol = ""
        target_ip = ""
        for n in new_neighbors:
            if (
                _normalize_link_key(
                    n["source_host_id"], n["local_interface"], n["remote_device_name"], n["remote_interface"]
                )
                == key
            ):
                protocol = n.get("protocol", "")
                target_ip = n.get("remote_ip", "")
                break
        await db.insert_topology_change(
            change_type="added",
            source_host_id=host["id"],
            source_hostname=hostname,
            source_interface=src_iface,
            target_device_name=tgt_name,
            target_interface=tgt_iface,
            target_ip=target_ip,
            protocol=protocol,
        )


def _weathermap_color(utilization_pct: float) -> str:
    """Map utilization % to a hex color: green → yellow → orange → red."""
    pct = max(0, min(100, utilization_pct))
    if pct < 1:
        return "#808080"  # grey - idle / no traffic
    if pct < 25:
        return "#00cc00"  # green
    if pct < 50:
        return "#92d050"  # light green
    if pct < 60:
        return "#ffff00"  # yellow
    if pct < 70:
        return "#ffc000"  # amber
    if pct < 80:
        return "#ff8000"  # orange
    if pct < 90:
        return "#ff4000"  # red-orange
    return "#ff0000"  # red - near saturation


def _weathermap_width(utilization_pct: float) -> int:
    """Map utilization % to an edge width (1–8)."""
    pct = max(0, min(100, utilization_pct))
    if pct < 10:
        return 1
    if pct < 30:
        return 2
    if pct < 50:
        return 3
    if pct < 70:
        return 4
    if pct < 85:
        return 6
    return 8


def _calc_interface_utilization(stat: dict) -> dict | None:
    """Calculate utilization percentage from two counter snapshots."""
    if not stat.get("prev_polled_at") or not stat.get("polled_at"):
        return None
    try:
        t1 = _parse_db_time(stat["prev_polled_at"])
        t2 = _parse_db_time(stat["polled_at"])
        if t1 is None or t2 is None:
            return None
        delta_sec = (t2 - t1).total_seconds()
        if delta_sec <= 0:
            return None
        speed_bps = (stat.get("if_speed_mbps") or 0) * 1_000_000
        if speed_bps <= 0:
            return None

        # Guard against NULL previous counters (first poll has no baseline)
        if stat.get("prev_in_octets") is None or stat.get("prev_out_octets") is None:
            return None

        # Width-aware wrap/reset handling (see _counter_delta). A reboot
        # between polls yields a negative delta on 64-bit counters; drop the
        # interval instead of inventing a spike.
        bits = counter_bits(stat.get("counter_source"))
        in_delta = _counter_delta(stat["prev_in_octets"], stat["in_octets"], bits=bits)
        out_delta = _counter_delta(stat["prev_out_octets"], stat["out_octets"], bits=bits)
        if in_delta is None or out_delta is None:
            return None

        in_bps = (in_delta * 8) / delta_sec
        out_bps = (out_delta * 8) / delta_sec
        in_pct = min(100.0, (in_bps / speed_bps) * 100)
        out_pct = min(100.0, (out_bps / speed_bps) * 100)
        util_pct = max(in_pct, out_pct)

        return {
            "in_bps": round(in_bps),
            "out_bps": round(out_bps),
            "in_pct": round(in_pct, 1),
            "out_pct": round(out_pct, 1),
            "utilization_pct": round(util_pct, 1),
            "speed_mbps": stat.get("if_speed_mbps", 0),
            "color": _weathermap_color(util_pct),
            "width": _weathermap_width(util_pct),
        }
    except Exception:
        return None


_STP_PORT_STATE_MAP = {
    1: "disabled",
    2: "blocking",
    3: "listening",
    4: "learning",
    5: "forwarding",
    6: "broken",
}

STP_ROOT_CHANGE_LOOKBACK_MINUTES = max(1, int(os.getenv("APP_STP_ROOT_LOOKBACK_MINUTES", "30")))
STP_ROOT_CHANGE_ANOMALY_THRESHOLD = max(2, int(os.getenv("APP_STP_ROOT_CHANGE_THRESHOLD", "3")))
STP_TOPOLOGY_STORM_DELTA_THRESHOLD = max(2, int(os.getenv("APP_STP_TOPOLOGY_STORM_DELTA", "5")))
STP_TOPOLOGY_STORM_WINDOW_SECONDS = max(30, int(os.getenv("APP_STP_TOPOLOGY_STORM_WINDOW_SECONDS", "300")))
STP_SCAN_DEFAULT_MAX_VLANS = max(1, int(os.getenv("APP_STP_SCAN_MAX_VLANS", "64")))


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except Exception:
        return default


def _as_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _normalize_stp_bridge_id(raw_value) -> str:
    """Normalize bridge IDs into compact, display-safe text."""
    text = str(raw_value).strip()
    if not text:
        return ""
    return " ".join(text.split())


def _extract_walk_scalar(table: dict[str, str], base_oid: str) -> str:
    """Extract scalar value from a walk dict (prefers <oid>.0 key)."""
    if not table:
        return ""
    direct = table.get(f"{base_oid}.0")
    if direct is not None:
        return str(direct).strip()
    for oid, value in table.items():
        if oid == base_oid or oid.startswith(base_oid + "."):
            return str(value).strip()
    return ""


def _stp_port_state_name(raw_value) -> str:
    numeric = _safe_int(raw_value, default=0)
    return _STP_PORT_STATE_MAP.get(numeric, str(raw_value).strip().lower() or "unknown")


def _stp_port_role(port_state: str, bridge_port: int, root_port: int) -> str:
    state = (port_state or "").strip().lower()
    if root_port > 0 and bridge_port == root_port:
        return "root"
    if state in {"blocking", "discarding", "disabled", "broken"}:
        return "blocked"
    if state in {"listening", "learning"}:
        return "alternate"
    if state == "forwarding":
        return "designated"
    return "unknown"


def _snmp_cfg_for_vlan(snmp_cfg: dict, vlan_id: int) -> dict:
    """Return an SNMP config adjusted for Cisco per-VLAN polling when possible."""
    cfg = dict(snmp_cfg or {})
    version = str(cfg.get("version", "2c")).strip().lower()
    if vlan_id <= 1:
        return cfg

    if version == "2c":
        community = str(cfg.get("community", "")).strip()
        if not community:
            return cfg
        base_community = community.split("@", 1)[0].strip()
        if not base_community:
            return cfg
        cfg["community"] = f"{base_community}@{vlan_id}"
        return cfg

    # SNMPv3: Cisco IOS/IOS-XE serves the per-VLAN bridge/Q-BRIDGE FDB under
    # the context "vlan-<id>" (the v3 analogue of "<community>@<vlan>").
    cfg["snmp_context"] = f"vlan-{vlan_id}"
    return cfg


async def _discover_vlan_ids_for_host(
    ip_address: str,
    snmp_cfg: dict,
    *,
    timeout_seconds: float = 5.0,
    max_vlans: int = STP_SCAN_DEFAULT_MAX_VLANS,
    engine: Any = None,
) -> list[int]:
    """Discover candidate VLAN IDs using Q-BRIDGE-MIB dot1qVlanStaticName.

    dot1qVlanStaticName lives in the default SNMP context, so it is walkable
    over SNMPv3 as well as v2c. We attempt it for any version and fall back
    to [1] only when the walk yields nothing -- previously v3 always returned
    [1], which made every MAC collect under VLAN 0. ``engine``: as for
    ``_snmp_walk``.
    """
    base_oid = "1.3.6.1.2.1.17.7.1.4.3.1.1"
    vlan_ids: set[int] = {1}
    try:
        rows = await _snmp_walk(ip_address, timeout_seconds, snmp_cfg, base_oid, max_rows=5000, engine=engine)
    except Exception:
        return [1]

    for oid in rows.keys():
        suffix = oid[len(base_oid) :].lstrip(".")
        vid = _safe_int(suffix, default=-1)
        if 1 <= vid <= 4094:
            vlan_ids.add(vid)

    ordered = sorted(vlan_ids)
    return ordered[: max(1, min(int(max_vlans), 256))]


async def _collect_stp_snapshot_for_host(
    host: dict,
    snmp_cfg: dict,
    *,
    vlan_id: int = 1,
    timeout_seconds: float = 5.0,
    engine: Any = None,
) -> dict:
    """Collect Bridge-MIB STP state for one host. ``engine``: as for
    ``_snmp_walk``; one engine serves every VLAN's walks of the host (a v2c
    ``community@vlan`` and a v3 ``vlan-<id>`` context are per request)."""
    host_id = int(host["id"])
    ip_address = host["ip_address"]
    effective_snmp_cfg = _snmp_cfg_for_vlan(snmp_cfg, vlan_id)

    # Bridge-MIB OIDs (generic STP instance; vlan_id kept for future PVST/MST expansion)
    if_name_oid = "1.3.6.1.2.1.31.1.1.1.1"
    if_descr_oid = "1.3.6.1.2.1.2.2.1.2"
    dot1d_base_port_ifindex_oid = "1.3.6.1.2.1.17.1.4.1.2"
    dot1d_stp_port_state_oid = "1.3.6.1.2.1.17.2.15.1.3"
    dot1d_stp_port_designated_bridge_oid = "1.3.6.1.2.1.17.2.15.1.8"
    dot1d_stp_designated_root_oid = "1.3.6.1.2.1.17.2.5"
    dot1d_stp_root_port_oid = "1.3.6.1.2.1.17.2.7"
    dot1d_stp_top_changes_oid = "1.3.6.1.2.1.17.2.4"
    dot1d_stp_time_since_change_oid = "1.3.6.1.2.1.17.2.3"

    async def _walk(oid: str, max_rows: int = 800) -> dict[str, str]:
        return await _snmp_walk(ip_address, timeout_seconds, effective_snmp_cfg, oid, max_rows=max_rows, engine=engine)

    (
        if_names,
        if_descr,
        base_port_ifindex,
        stp_port_states,
        stp_port_designated_bridge,
        designated_root_scalar,
        root_port_scalar,
        top_changes_scalar,
        time_since_change_scalar,
    ) = await asyncio.gather(
        _walk(if_name_oid),
        _walk(if_descr_oid),
        _walk(dot1d_base_port_ifindex_oid),
        _walk(dot1d_stp_port_state_oid),
        _walk(dot1d_stp_port_designated_bridge_oid),
        _walk(dot1d_stp_designated_root_oid, max_rows=8),
        _walk(dot1d_stp_root_port_oid, max_rows=8),
        _walk(dot1d_stp_top_changes_oid, max_rows=8),
        _walk(dot1d_stp_time_since_change_oid, max_rows=8),
    )

    effective_if_names = if_names or if_descr
    if_index_to_name: dict[str, str] = {}
    for oid, val in effective_if_names.items():
        idx = oid.rsplit(".", 1)[-1] if "." in oid else ""
        if idx:
            if_index_to_name[idx] = str(val).strip()

    bridge_port_to_ifindex: dict[int, int] = {}
    for oid, val in base_port_ifindex.items():
        suffix = oid[len(dot1d_base_port_ifindex_oid) :].lstrip(".")
        bridge_port = _safe_int(suffix, default=-1)
        if bridge_port < 0:
            continue
        bridge_port_to_ifindex[bridge_port] = _safe_int(val, default=0)

    designated_bridge_by_port: dict[int, str] = {}
    for oid, val in stp_port_designated_bridge.items():
        suffix = oid[len(dot1d_stp_port_designated_bridge_oid) :].lstrip(".")
        bridge_port = _safe_int(suffix, default=-1)
        if bridge_port < 0:
            continue
        designated_bridge_by_port[bridge_port] = _normalize_stp_bridge_id(val)

    root_bridge_id = _normalize_stp_bridge_id(
        _extract_walk_scalar(designated_root_scalar, dot1d_stp_designated_root_oid)
    )
    root_port = _safe_int(_extract_walk_scalar(root_port_scalar, dot1d_stp_root_port_oid), default=0)
    topology_change_count = _safe_int(_extract_walk_scalar(top_changes_scalar, dot1d_stp_top_changes_oid), default=0)
    time_since_topology_change = _safe_int(
        _extract_walk_scalar(time_since_change_scalar, dot1d_stp_time_since_change_oid), default=0
    )
    is_root_bridge = root_port == 0 and bool(root_bridge_id)

    port_rows: list[dict] = []
    for oid, raw_state in stp_port_states.items():
        suffix = oid[len(dot1d_stp_port_state_oid) :].lstrip(".")
        bridge_port = _safe_int(suffix, default=-1)
        if bridge_port < 0:
            continue

        if_index = bridge_port_to_ifindex.get(bridge_port, 0)
        interface_name = if_index_to_name.get(str(if_index), f"bridge-port-{bridge_port}")
        port_state = _stp_port_state_name(raw_state)
        port_role = _stp_port_role(port_state, bridge_port, root_port)

        port_rows.append(
            {
                "host_id": host_id,
                "vlan_id": vlan_id,
                "bridge_port": bridge_port,
                "if_index": if_index,
                "interface_name": interface_name,
                "port_state": port_state,
                "port_role": port_role,
                "designated_bridge_id": designated_bridge_by_port.get(bridge_port, ""),
                "root_bridge_id": root_bridge_id,
                "root_port": root_port,
                "topology_change_count": topology_change_count,
                "time_since_topology_change": time_since_topology_change,
                "is_root_bridge": is_root_bridge,
            }
        )

    return {
        "host_id": host_id,
        "hostname": host.get("hostname", ""),
        "ip_address": ip_address,
        "vlan_id": vlan_id,
        "root_bridge_id": root_bridge_id,
        "root_port": root_port,
        "topology_change_count": topology_change_count,
        "time_since_topology_change": time_since_topology_change,
        "is_root_bridge": is_root_bridge,
        "ports": port_rows,
    }


async def _create_stp_monitoring_alert(
    host_id: int,
    vlan_id: int,
    *,
    alert_type: str,
    metric: str,
    message: str,
    severity: str,
    value: float | None = None,
    dedup_suffix: str = "",
) -> None:
    dedup_key = f"stp:{host_id}:vlan{vlan_id}:{dedup_suffix or metric}:{alert_type}"
    try:
        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=None,
            alert_type=alert_type,
            metric=metric,
            message=message,
            severity=severity,
            value=value,
            dedup_key=dedup_key,
        )
    except Exception:
        # STP runs under topology feature; monitoring may be disabled or unavailable.
        pass


async def _record_stp_events_for_host(
    host: dict,
    vlan_id: int,
    old_rows: list[dict],
    snapshot: dict,
    *,
    expected_root_bridge_id: str = "",
    expected_root_hostname: str = "",
) -> None:
    """Derive STP events/anomalies by comparing old and new snapshots."""
    if not old_rows:
        return

    host_id = int(host["id"])
    hostname = host.get("hostname", str(host_id))
    old_by_port = {int(r.get("bridge_port", -1)): r for r in old_rows}

    old_root = str(old_rows[0].get("root_bridge_id", "")).strip() if old_rows else ""
    new_root = str(snapshot.get("root_bridge_id", "")).strip()
    expected_root = _normalize_stp_bridge_id(expected_root_bridge_id)
    expected_root_label = (expected_root_hostname or "").strip() or expected_root
    if old_root and new_root and old_root != new_root:
        await db.insert_stp_topology_event(
            host_id=host_id,
            vlan_id=vlan_id,
            event_type="root_changed",
            severity="critical",
            interface_name="",
            details=f"Root bridge changed on {hostname}",
            old_value=old_root,
            new_value=new_root,
        )
        await _create_stp_monitoring_alert(
            host_id,
            vlan_id,
            alert_type="anomaly",
            metric="stp_root_bridge",
            message=f"STP root bridge changed on {hostname} (VLAN {vlan_id}): {old_root} -> {new_root}",
            severity="critical",
            dedup_suffix="root-change",
        )

        if expected_root and new_root != expected_root:
            await db.insert_stp_topology_event(
                host_id=host_id,
                vlan_id=vlan_id,
                event_type="unexpected_root_election",
                severity="critical",
                interface_name="",
                details=(
                    f"Unexpected STP root election on {hostname} VLAN {vlan_id} "
                    f"(expected {expected_root_label}, observed {new_root})"
                ),
                old_value=expected_root,
                new_value=str(new_root),
            )
            await _create_stp_monitoring_alert(
                host_id,
                vlan_id,
                alert_type="anomaly",
                metric="stp_unexpected_root_election",
                message=(
                    f"Unexpected STP root bridge on {hostname} VLAN {vlan_id}: "
                    f"expected {expected_root_label}, observed {new_root}"
                ),
                severity="critical",
                dedup_suffix="unexpected-root",
            )

        recent_root_changes = await db.count_recent_stp_topology_events(
            host_id=host_id,
            vlan_id=vlan_id,
            event_type="root_changed",
            within_minutes=STP_ROOT_CHANGE_LOOKBACK_MINUTES,
            max_rows=1000,
        )
        # >= not ==: between two polls the count can jump past the threshold
        # (e.g. threshold 3 but 5 changes landed in the window), and an exact
        # match would then never fire. Dedup on dedup_suffix prevents spam.
        if recent_root_changes >= STP_ROOT_CHANGE_ANOMALY_THRESHOLD:
            await db.insert_stp_topology_event(
                host_id=host_id,
                vlan_id=vlan_id,
                event_type="root_election_instability",
                severity="critical",
                interface_name="",
                details=(
                    f"Root changed {recent_root_changes} times in "
                    f"{STP_ROOT_CHANGE_LOOKBACK_MINUTES}m on {hostname} VLAN {vlan_id}"
                ),
                old_value=str(old_root),
                new_value=str(new_root),
            )
            await _create_stp_monitoring_alert(
                host_id,
                vlan_id,
                alert_type="anomaly",
                metric="stp_root_election_instability",
                message=(
                    f"STP root election instability on {hostname} VLAN {vlan_id}: "
                    f"{recent_root_changes} root changes in {STP_ROOT_CHANGE_LOOKBACK_MINUTES}m"
                ),
                severity="critical",
                value=float(recent_root_changes),
                dedup_suffix="root-instability",
            )

    old_top_changes = max((_safe_int(r.get("topology_change_count"), 0) for r in old_rows), default=0)
    new_top_changes = _safe_int(snapshot.get("topology_change_count"), 0)
    top_change_delta = max(0, new_top_changes - old_top_changes)
    if top_change_delta > 0:
        await db.insert_stp_topology_event(
            host_id=host_id,
            vlan_id=vlan_id,
            event_type="topology_change",
            severity="warning",
            interface_name="",
            details=f"STP topology change counter incremented on {hostname}",
            old_value=str(old_top_changes),
            new_value=str(new_top_changes),
        )

        time_since_change_cs = _safe_int(snapshot.get("time_since_topology_change"), 0)
        recent_change = 0 <= time_since_change_cs <= STP_TOPOLOGY_STORM_WINDOW_SECONDS * 100
        if top_change_delta >= STP_TOPOLOGY_STORM_DELTA_THRESHOLD and recent_change:
            await db.insert_stp_topology_event(
                host_id=host_id,
                vlan_id=vlan_id,
                event_type="topology_change_storm",
                severity="critical",
                interface_name="",
                details=(
                    f"STP topology-change storm on {hostname} VLAN {vlan_id} "
                    f"(delta={top_change_delta} in <= {STP_TOPOLOGY_STORM_WINDOW_SECONDS}s)"
                ),
                old_value=str(old_top_changes),
                new_value=str(new_top_changes),
            )
            await _create_stp_monitoring_alert(
                host_id,
                vlan_id,
                alert_type="churn",
                metric="stp_topology_change_storm",
                message=(
                    f"STP topology-change storm on {hostname} VLAN {vlan_id}: "
                    f"counter +{top_change_delta} within {STP_TOPOLOGY_STORM_WINDOW_SECONDS}s"
                ),
                severity="critical",
                value=float(top_change_delta),
                dedup_suffix="topo-storm",
            )

    for row in snapshot.get("ports", []):
        bridge_port = int(row.get("bridge_port", -1))
        old = old_by_port.get(bridge_port)
        if not old:
            continue
        old_state = str(old.get("port_state", "")).strip().lower()
        new_state = str(row.get("port_state", "")).strip().lower()
        old_role = str(old.get("port_role", "")).strip().lower()
        new_role = str(row.get("port_role", "")).strip().lower()

        if old_state == new_state and old_role == new_role:
            continue

        iface = row.get("interface_name", f"bridge-port-{bridge_port}")
        await db.insert_stp_topology_event(
            host_id=host_id,
            vlan_id=vlan_id,
            event_type="port_state_change",
            severity="warning",
            interface_name=iface,
            details=f"STP port state/role changed on {iface}",
            old_value=f"{old_state}/{old_role}",
            new_value=f"{new_state}/{new_role}",
        )


# ── Inferred topology (FDB+ARP correlation, no CDP/LLDP) ────────────────────


def _normalize_mac(raw: str) -> str:
    """Lowercase MAC, strip separators. Returns '' if not 12 hex chars."""
    if not raw:
        return ""
    cleaned = re.sub(r"[^0-9a-fA-F]", "", str(raw)).lower()
    return cleaned if len(cleaned) == 12 else ""


_MAC_TEXT = re.compile(r"[0-9a-f]{12}|(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}|(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}")


def _mac_digits(text: str) -> str:
    """The 12 hex digits of ``text`` when it is written as a MAC address
    (``a8469d228c9e``, ``a846.9d22.8c9e``, ``a8:46:9d:22:8c:9e``), else ''.
    A device name that merely contains hex letters is not one."""
    lowered = str(text or "").strip().lower()
    return _normalize_mac(lowered) if _MAC_TEXT.fullmatch(lowered) else ""


async def _build_mac_ownership_map(host_ids: list[int]) -> dict[str, tuple[int, str]]:
    """For every interface MAC across the given hosts, return mac -> (host_id, if_name).

    Reads from snmp_data_sources (populated by auto_discover_data_sources), where
    each interface row stores its ifPhysAddress in oids_json.
    """
    owners: dict[str, tuple[int, str]] = {}
    for host_id in host_ids:
        try:
            sources = await db.list_snmp_data_sources(host_id, "interface")
        except Exception:
            continue
        for src in sources:
            raw_oids = src.get("oids_json") or "{}"
            try:
                meta = json.loads(raw_oids) if isinstance(raw_oids, str) else raw_oids
            except Exception:
                continue
            mac = _normalize_mac(meta.get("mac", "") if isinstance(meta, dict) else "")
            if not mac:
                continue
            if_name = src.get("name") or src.get("instance_label") or src.get("instance_key", "")
            owners.setdefault(mac, (host_id, str(if_name)))
    return owners


async def _correlate_fdb_topology(
    hosts: list[dict],
    existing_neighbors_by_host: dict[int, list[dict]],
) -> dict[int, list[dict]]:
    """Infer device-to-device links from MAC forwarding (FDB) + ARP tables.

    Heuristic: if switch H sees, on local port P, exactly one MAC that is owned
    by some device D in inventory, that's a direct link H[P] -> D. Ports that
    learn MACs belonging to multiple inventory devices are uplinks/trunks and
    are skipped (they would otherwise produce false adjacencies).

    ARP entries are folded into the ownership map so a router IP without a
    pre-learned ifPhysAddress can still anchor an inferred edge.

    Returns {host_id: [neighbor_dict, ...]} for protocol="inferred-fdb".
    Skips any (host, local_iface) already covered by an existing CDP/LLDP edge.
    """
    host_ids = [h["id"] for h in hosts]
    host_by_id: dict[int, dict] = {h["id"]: h for h in hosts}

    owners = await _build_mac_ownership_map(host_ids)

    # Augment ownership via ARP: ip -> host_id (if that ip belongs to a known host).
    ip_to_host: dict[str, int] = {}
    for h in hosts:
        ip = (h.get("ip_address") or "").strip()
        if ip:
            ip_to_host[ip] = h["id"]

    for host_id in host_ids:
        try:
            arps = await db.get_arp_table_for_host(host_id)
        except Exception:
            arps = []
        for entry in arps:
            ip = (entry.get("ip_address") or "").strip()
            mac = _normalize_mac(entry.get("mac_address", ""))
            if not mac or mac in owners:
                continue
            target = ip_to_host.get(ip)
            if target is not None:
                # ARP says this MAC speaks for an inventory host's IP.
                # We don't know which interface on that host, so leave it blank.
                owners[mac] = (target, "")

    inferred_by_host: dict[int, list[dict]] = {}

    for host in hosts:
        host_id = host["id"]
        # Build set of (normalized) local interfaces that already have a CDP/LLDP edge.
        covered_ifaces: set[str] = set()
        for n in existing_neighbors_by_host.get(host_id, []):
            proto = (n.get("protocol") or "").lower()
            if proto in ("cdp", "lldp"):
                iface = (n.get("local_interface") or "").strip().lower()
                if iface:
                    covered_ifaces.add(iface)

        try:
            mac_rows = await db.get_mac_table_for_host(host_id)
        except Exception:
            continue

        # Group MACs by local port_name; record which inventory hosts each port "sees".
        port_to_owners: dict[str, set[int]] = {}
        port_to_owner_iface: dict[str, dict[int, str]] = {}
        for row in mac_rows:
            port = (row.get("port_name") or "").strip()
            if not port:
                continue
            mac = _normalize_mac(row.get("mac_address", ""))
            if not mac or mac not in owners:
                continue
            owner_host_id, owner_iface = owners[mac]
            if owner_host_id == host_id:
                # Self-MAC (the device's own interface MAC); ignore.
                continue
            port_to_owners.setdefault(port, set()).add(owner_host_id)
            port_to_owner_iface.setdefault(port, {})[owner_host_id] = owner_iface

        for port, owner_set in port_to_owners.items():
            if len(owner_set) != 1:
                # Trunk/uplink toward an aggregation switch - too ambiguous to draw.
                continue
            if port.lower() in covered_ifaces:
                continue
            (target_host_id,) = tuple(owner_set)
            target_host = host_by_id.get(target_host_id)
            if not target_host:
                continue
            target_iface = port_to_owner_iface[port].get(target_host_id, "")

            inferred_by_host.setdefault(host_id, []).append(
                {
                    "source_host_id": host_id,
                    "source_ip": host.get("ip_address", ""),
                    "local_interface": port,
                    "remote_device_name": target_host.get("hostname", "") or target_host.get("ip_address", ""),
                    "remote_ip": target_host.get("ip_address", ""),
                    "remote_interface": target_iface,
                    "protocol": "inferred-fdb",
                    "remote_platform": "inferred from FDB+ARP",
                }
            )

    return inferred_by_host


_SNMP_NOT_ENABLED_DETAIL = "SNMP is not enabled for this group or any of its hosts. Configure an SNMP profile first."


def _snmp_hosts(hosts: list[dict], group_id: int | None) -> tuple[list[dict], dict[int, dict]]:
    """The hosts of a group that have SNMP enabled (their own profile, else
    the group's config) and each one's effective config by host id. A host
    whose address awaits an admin's confirmation is left out: the walks send
    it the shared SNMP config (``managed_targets``)."""
    confirmed, awaiting = split_by_confirmation(hosts)
    if awaiting:
        LOGGER.info(
            "topology: not walking %d host(s) of group %s, %s",
            len(awaiting),
            group_id,
            ADDRESS_AWAITING_CONFIRMATION,
        )
    pairs = state._hosts_with_snmp_config(confirmed, group_id)
    return [h for h, _ in pairs], {h["id"]: cfg for h, cfg in pairs}


def _any_inferred_topology(snmp_cfgs: dict[int, dict]) -> bool:
    return any(cfg.get("enable_inferred_topology") for cfg in snmp_cfgs.values())


async def _apply_inferred_topology(
    walk_results: list[tuple[dict, list[dict] | None, list[dict]]],
    snmp_cfgs: dict[int, dict],
) -> tuple[list[tuple[dict, list[dict] | None, list[dict]]], int]:
    """For every successfully walked host whose SNMP config (``snmp_cfgs``,
    by host id) enables inferred topology, refresh FDB/ARP/ifPhysAddress, run
    _correlate_fdb_topology, and merge inferred neighbors into each host's
    neighbor list.

    Returns (new_walk_results, inferred_count). On any failure, returns the
    input walk_results unchanged with inferred_count=0 - discovery should never
    fail because correlation failed.
    """
    if not _any_inferred_topology(snmp_cfgs):
        return walk_results, 0
    try:
        from netcontrol.routes.mac_tracking import collect_mac_arp_tables
        from netcontrol.routes.snmp import auto_discover_data_sources

        walked_hosts = [
            h
            for h, n, _ in walk_results
            if n is not None and snmp_cfgs.get(h["id"], {}).get("enable_inferred_topology")
        ]
        if not walked_hosts:
            return walk_results, 0

        # Bound the fleet-wide fan-out with the shared device-op semaphore so a
        # large subnet can't fire 2*N heavy SNMP/CLI collectors at once (each
        # collect_mac_arp_tables only bounds its own per-VLAN work, not across
        # hosts). Mirrors the semaphore pattern in mac_tracking / config_backups.
        sem = state.device_op_semaphore()

        async def _refresh_one(h: dict) -> None:
            cfg = snmp_cfgs[h["id"]]
            # Both collections of the host through one engine, built once
            # the permit is held.
            async with sem, device_snmp_engine() as engine:
                await collect_mac_arp_tables(
                    h["id"],
                    h["ip_address"],
                    cfg,
                    device_type=h.get("device_type", ""),
                    host=h,
                    engine=engine,
                )
                await auto_discover_data_sources(h["id"], h["ip_address"], cfg, engine=engine)

        await asyncio.gather(*(_refresh_one(h) for h in walked_hosts), return_exceptions=True)

        existing_by_host: dict[int, list[dict]] = {h["id"]: (n or []) for h, n, _ in walk_results}
        inferred_by_host = await _correlate_fdb_topology(walked_hosts, existing_by_host)

        inferred_count = 0
        new_walk_results: list[tuple[dict, list[dict] | None, list[dict]]] = []
        for h, n, s in walk_results:
            if n is None:
                new_walk_results.append((h, n, s))
                continue
            extra = inferred_by_host.get(h["id"], [])
            if extra:
                n = list(n) + extra
                inferred_count += len(extra)
            new_walk_results.append((h, n, s))
        return new_walk_results, inferred_count
    except Exception as exc:
        LOGGER.warning("topology: inferred correlation failed: %s", exc)
        return walk_results, 0


# ── Background loops ─────────────────────────────────────────────────────────


async def _run_topology_discovery_once() -> dict:
    """Run neighbor discovery across all SNMP-enabled groups."""
    if not state.TOPOLOGY_DISCOVERY_CONFIG.get("enabled"):
        return {"enabled": False, "groups_scanned": 0, "links_discovered": 0, "errors": 0}

    groups = await db.get_all_groups()
    total_links = 0
    total_errors = 0
    groups_scanned = 0

    for group in groups:
        hosts, snmp_cfgs = _snmp_hosts(await db.get_hosts_for_group(group["id"]), group["id"])
        if not hosts:
            continue

        groups_scanned += 1
        semaphore = asyncio.Semaphore(max(1, state.DISCOVERY_MAX_CONCURRENT_PROBES))

        async def _walk_host(host: dict, _cfgs=snmp_cfgs) -> tuple[dict, list[dict] | None, list[dict]]:
            async with semaphore:
                try:
                    neighbors, if_stats = await _discover_neighbors(
                        host["id"],
                        host["ip_address"],
                        _cfgs[host["id"]],
                        timeout_seconds=5.0,
                    )
                    return host, neighbors, if_stats
                except Exception as exc:
                    LOGGER.warning("topology scheduled: discovery failed for %s: %s", host["ip_address"], exc)
                    return host, None, []

        walk_results = await asyncio.gather(*[_walk_host(h) for h in hosts])
        walk_results, _inferred_count = await _apply_inferred_topology(list(walk_results), snmp_cfgs)

        total_errors += sum(1 for _host, neighbors, _stats in walk_results if neighbors is None)
        # Hosts run side by side under the shared device-op cap; each catches
        # its own failures, so one host cannot cancel the others.
        follow_ups = [
            _discovery_follow_up(host, neighbors, if_stats, snmp_cfgs[host["id"]])
            for host, neighbors, if_stats in walk_results
            if neighbors is not None
        ]
        for links_found, failed in await asyncio.gather(*follow_ups):
            total_links += links_found
            total_errors += failed

    if groups_scanned > 0:
        try:
            await db.resolve_topology_target_host_ids()
        except Exception as exc:
            LOGGER.warning("topology scheduled: target host id resolution failed: %s", exc)
        from netcontrol import endpoint_watch

        await endpoint_watch.after_collection()
        LOGGER.info(
            "topology scheduled: scanned %d groups, %d links discovered, %d errors",
            groups_scanned,
            total_links,
            total_errors,
        )
        increment_metric("topology.discovery.scheduled.success")

    return {
        "enabled": True,
        "groups_scanned": groups_scanned,
        "links_discovered": total_links,
        "errors": total_errors,
    }


async def _discovery_follow_up(host: dict, neighbors: list[dict], if_stats: list[dict], cfg: dict) -> tuple[int, int]:
    """Store one walked host's links and stats and run its collectors, under
    a permit of the shared device-op semaphore; ``(links found, errors)``.
    Nothing in here may take that semaphore again (it would deadlock). The
    three collectors share one SNMP engine, built once the permit is held."""
    async with state.device_op_semaphore(), device_snmp_engine() as engine:
        try:
            # Snapshot old links for change detection
            old_links = await db.get_topology_links_for_host(host["id"])
            old_link_keys = {
                _normalize_link_key(
                    link["source_host_id"],
                    link["source_interface"],
                    link["target_device_name"],
                    link["target_interface"],
                )
                for link in old_links
                if link["source_host_id"] == host["id"]
            }
            new_link_keys = {
                _normalize_link_key(
                    n["source_host_id"], n["local_interface"], n["remote_device_name"], n["remote_interface"]
                )
                for n in neighbors
            }

            await _write_links_and_stats(host["id"], neighbors, if_stats)
            # Auto-apply interface-scope graph templates
            if if_stats:
                try:
                    await db.apply_interface_graph_templates_to_host(host["id"], if_stats)
                except Exception as exc:
                    LOGGER.warning(
                        "topology scheduled: graph template apply failed for %s: %s", host["ip_address"], exc
                    )
            # Auto-discover SNMP data sources (interfaces, storage)
            try:
                from netcontrol.routes.snmp import auto_discover_data_sources

                await auto_discover_data_sources(host["id"], host["ip_address"], cfg, engine=engine)
            except Exception as exc:
                LOGGER.warning(
                    "topology scheduled: data source auto-discovery failed for %s: %s", host["ip_address"], exc
                )
            # Collect MAC/ARP tables during topology discovery, unless
            # they are collected on a schedule of their own
            try:
                from netcontrol.routes.mac_tracking import collect_mac_arp_tables

                if not state.MAC_TRACKING_CONFIG.get("enabled"):
                    await collect_mac_arp_tables(
                        host["id"],
                        host["ip_address"],
                        cfg,
                        device_type=host.get("device_type", ""),
                        host=host,
                        engine=engine,
                    )
            except Exception as exc:
                LOGGER.warning("topology scheduled: MAC/ARP collection failed for %s: %s", host["ip_address"], exc)
            # Per-port inventory + VLAN definitions (feeds audit rules)
            try:
                from netcontrol.routes.mac_tracking import collect_interface_inventory

                await collect_interface_inventory(host["id"], host["ip_address"], cfg, engine=engine)
            except Exception as exc:
                LOGGER.warning(
                    "topology scheduled: interface inventory collection failed for %s: %s", host["ip_address"], exc
                )
            # Record topology changes (only if there were previous links)
            if old_link_keys:
                await _record_topology_changes(host, old_link_keys, new_link_keys, neighbors, old_links)
            return len(neighbors), 0
        except Exception as exc:
            LOGGER.warning("topology scheduled: DB write failed for %s: %s", host["ip_address"], exc)
            return 0, 1


async def _topology_discovery_loop() -> None:
    while True:
        try:
            await asyncio.sleep(
                int(
                    state.TOPOLOGY_DISCOVERY_CONFIG.get(
                        "interval_seconds", state.TOPOLOGY_DISCOVERY_DEFAULTS["interval_seconds"]
                    )
                )
            )
            await _run_topology_discovery_once()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("topology discovery loop failure: %s", redact_value(str(exc)))
            increment_metric("topology.discovery.scheduled.failed")
            await asyncio.sleep(state.TOPOLOGY_DISCOVERY_DEFAULTS["interval_seconds"])


async def _stp_discovery_loop() -> None:
    while True:
        try:
            await asyncio.sleep(
                int(
                    state.STP_DISCOVERY_CONFIG.get(
                        "interval_seconds",
                        state.STP_DISCOVERY_DEFAULTS["interval_seconds"],
                    )
                )
            )
            cfg = state._sanitize_stp_discovery_config(state.STP_DISCOVERY_CONFIG)
            state.STP_DISCOVERY_CONFIG = cfg
            result = await _run_stp_discovery_once(
                vlan_id=int(cfg.get("vlan_id", 1)),
                all_vlans=bool(cfg.get("all_vlans", False)),
                max_vlans=int(cfg.get("max_vlans", STP_SCAN_DEFAULT_MAX_VLANS)),
                require_enabled=True,
            )
            if result.get("enabled"):
                LOGGER.info(
                    "topology stp scheduled: scanned %d groups, %d hosts, %d ports, %d errors",
                    int(result.get("groups_scanned", 0)),
                    int(result.get("hosts_scanned", 0)),
                    int(result.get("ports_collected", 0)),
                    int(result.get("errors", 0)),
                )
                increment_metric("topology.stp.discovery.scheduled.success")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("topology stp discovery loop failure: %s", redact_value(str(exc)))
            increment_metric("topology.stp.discovery.scheduled.failed")
            await asyncio.sleep(state.STP_DISCOVERY_DEFAULTS["interval_seconds"])


# ══════════════════════════════════════════════════════════════════════════════
# Admin routes (admin_router - registered with require_admin dependency)
# ══════════════════════════════════════════════════════════════════════════════


@admin_router.get("/api/admin/topology-discovery")
async def admin_get_topology_discovery_config():
    return state.TOPOLOGY_DISCOVERY_CONFIG


@admin_router.put("/api/admin/topology-discovery")
async def admin_update_topology_discovery_config(body: dict):
    state.TOPOLOGY_DISCOVERY_CONFIG = state._sanitize_topology_discovery_config(body)
    await db.set_auth_setting("topology_discovery", state.TOPOLOGY_DISCOVERY_CONFIG)
    return state.TOPOLOGY_DISCOVERY_CONFIG


@admin_router.post("/api/admin/topology-discovery/run-now")
async def admin_run_topology_discovery_now():
    result = await _run_topology_discovery_once()
    return {"ok": True, "result": result}


@admin_router.get("/api/admin/topology-stp-discovery")
async def admin_get_topology_stp_discovery_config():
    return state.STP_DISCOVERY_CONFIG


@admin_router.put("/api/admin/topology-stp-discovery")
async def admin_update_topology_stp_discovery_config(body: dict):
    state.STP_DISCOVERY_CONFIG = state._sanitize_stp_discovery_config(body)
    await db.set_auth_setting("topology_stp_discovery", state.STP_DISCOVERY_CONFIG)
    return state.STP_DISCOVERY_CONFIG


@admin_router.post("/api/admin/topology-stp-discovery/run-now")
async def admin_run_topology_stp_discovery_now():
    cfg = state._sanitize_stp_discovery_config(state.STP_DISCOVERY_CONFIG)
    state.STP_DISCOVERY_CONFIG = cfg
    result = await _run_stp_discovery_once(
        vlan_id=int(cfg.get("vlan_id", 1)),
        all_vlans=bool(cfg.get("all_vlans", False)),
        max_vlans=int(cfg.get("max_vlans", STP_SCAN_DEFAULT_MAX_VLANS)),
        require_enabled=True,
    )
    return {"ok": True, "result": result}


@admin_router.get("/api/admin/topology-stp-root-policies")
async def admin_get_topology_stp_root_policies(
    group_id: int | None = Query(default=None),
    vlan_id: int | None = Query(default=None),
    enabled_only: bool = Query(default=False),
    limit: int = Query(default=2000, ge=1, le=10000),
):
    rows = await db.get_stp_root_policies(
        group_id=group_id,
        vlan_id=vlan_id,
        enabled_only=enabled_only,
        limit=limit,
    )
    return {"policies": rows, "count": len(rows)}


@admin_router.put("/api/admin/topology-stp-root-policies")
async def admin_upsert_topology_stp_root_policy(body: dict):
    group_id = _safe_int(body.get("group_id"), default=0)
    if group_id <= 0:
        raise HTTPException(status_code=400, detail="group_id is required")
    group = await db.get_group(group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    vlan_id = max(1, min(4094, _safe_int(body.get("vlan_id"), default=1)))
    expected_root_bridge_id = _normalize_stp_bridge_id(body.get("expected_root_bridge_id"))
    if not expected_root_bridge_id:
        raise HTTPException(status_code=400, detail="expected_root_bridge_id is required")

    expected_root_hostname = str(body.get("expected_root_hostname", "")).strip()
    enabled = _as_bool(body.get("enabled"), default=True)

    await db.upsert_stp_root_policy(
        group_id=group_id,
        vlan_id=vlan_id,
        expected_root_bridge_id=expected_root_bridge_id,
        expected_root_hostname=expected_root_hostname,
        enabled=enabled,
    )
    policy = await db.get_stp_root_policy(group_id, vlan_id)
    return {"ok": True, "policy": policy}


@admin_router.delete("/api/admin/topology-stp-root-policies/{policy_id}")
async def admin_delete_topology_stp_root_policy(policy_id: int):
    deleted = await db.delete_stp_root_policy(policy_id)
    if deleted <= 0:
        raise HTTPException(status_code=404, detail="Policy not found")
    return {"deleted": deleted}


# ══════════════════════════════════════════════════════════════════════════════
# Topology-feature routes (router - registered with require_auth + require_feature("topology"))
# ══════════════════════════════════════════════════════════════════════════════


# The most changes counted for a scoped caller (filtered in Python).
_SCOPED_CHANGE_LIMIT = 10000


@dataclass(frozen=True)
class LinkScope:
    """Which discovered links (and topology changes) a caller limited to
    selected inventory groups sees: those whose source is a host it can read
    and whose other end is either such a host or a neighbor that is no
    inventory host. A neighbor that is a host outside the scope (by its
    resolved id, its address or its name) is never shown, so the link to it
    is left out."""

    read_groups: frozenset[int]
    read_hosts: frozenset[int]
    hidden_ips: frozenset[str] = field(default_factory=frozenset)
    hidden_names: frozenset[str] = field(default_factory=frozenset)

    def visible(self, link: dict) -> bool:
        source = link.get("source_host_id")
        if source is None or int(source) not in self.read_hosts:
            return False
        target = link.get("target_host_id")
        if target:
            return int(target) in self.read_hosts
        if str(link.get("target_ip") or "").strip() in self.hidden_ips:
            return False
        return _name_key(link.get("target_device_name") or "") not in self.hidden_names


async def link_scope(scope: ObjectScope) -> LinkScope | None:
    """The ``LinkScope`` of a scoped caller; ``None`` (no filter) for an
    unrestricted one."""
    if scope.unrestricted:
        return None
    read_hosts = frozenset((await scope.reach()).read_hosts)
    hosts = await db.get_all_hosts()
    visible_names = {_name_key(h.get("hostname") or "") for h in hosts if int(h["id"]) in read_hosts}
    hidden = [h for h in hosts if int(h["id"]) not in read_hosts]
    return LinkScope(
        read_groups=scope.read_groups,
        read_hosts=read_hosts,
        hidden_ips=frozenset(ip for h in hidden if (ip := str(h.get("ip_address") or "").strip())),
        # A name an in-scope host also has resolves to that host.
        hidden_names=frozenset(
            name for h in hidden if (name := _name_key(h.get("hostname") or "")) and name not in visible_names
        ),
    )


async def _scoped_changes(links: LinkScope, *, unacknowledged_only: bool, limit: int) -> list[dict]:
    """The topology changes a scoped caller sees: of its hosts, not naming a
    host outside its scope."""
    rows = await db.get_topology_changes(
        unacknowledged_only=unacknowledged_only, limit=limit, group_ids=links.read_groups
    )
    return [row for row in rows if links.visible(row)]


async def _change_count(links: LinkScope | None) -> int:
    """The unacknowledged topology changes the caller sees (``links``: a
    scoped caller's ``LinkScope``, ``None`` for an unrestricted one)."""
    if links is None:
        return await db.get_topology_changes_count(unacknowledged_only=True)
    return len(await _scoped_changes(links, unacknowledged_only=True, limit=_SCOPED_CHANGE_LIMIT))


# Assembled-graph cache. Building the topology graph is the heaviest handler on
# the request path (~9 DB round-trips + O(nodes*subnets) IPAM prefix matching +
# dedup passes), and on SQLite it serializes behind the global access lock. The
# frontend loads it per Topology view and the util SSE re-pulls related data;
# caching the finished {nodes, edges, unacknowledged_changes} per group_id for a
# few seconds removes almost all of that cost. Concurrent misses (e.g. several
# tabs opening at once) share one build, per cache key, so one slow build does
# not hold up the graphs of other groups or scopes (``PayloadCache``).
# invalidate_topology_cache() is called when discovery rewrites links or a user
# acknowledges changes; the short TTL bounds staleness otherwise.
# A scoped caller's graph is cached under (group_id, its readable groups).
# Each entry keeps its JSON body and ETag, so a hit is not serialized again.
_TOPOLOGY_CACHE_TTL = 15.0  # seconds
_TOPOLOGY_CACHE: PayloadCache[JsonPayload] = PayloadCache("topology", ttl=_TOPOLOGY_CACHE_TTL, max_entries=256)


def invalidate_topology_cache() -> None:
    """Drop the assembled-topology cache (called on link/change writes)."""
    _TOPOLOGY_CACHE.clear()


@router.get("/api/topology")
@scoped("list")
async def get_topology(group_id: int | None = Query(default=None), request: Request = None) -> dict:  # type: ignore[assignment]
    """Return topology graph data (nodes + edges) for vis-network rendering.

    Served from a short-TTL per-group cache (see _TOPOLOGY_CACHE), with an
    ETag (a 304 when the caller holds this body). A scoped caller gets the
    graph of its inventory groups (``LinkScope``)."""
    scope = await request_scope(request)
    if scope.restricted and group_id is not None:
        await require_group(request, group_id)
    return json_response(request, await _topology_payload(group_id, scope))  # type: ignore[return-value]


async def topology_graph(group_id: int | None, scope: ObjectScope | None = None) -> dict:
    """The topology graph of ``group_id`` (every group when ``None``) as
    ``scope`` may see it (``None``: everything), from the TTL cache."""
    return (await _topology_payload(group_id, scope)).value


async def _topology_payload(group_id: int | None, scope: ObjectScope | None) -> JsonPayload:
    restricted = scope is not None and scope.restricted
    key: Any = (group_id, scope.read_groups) if scope is not None and restricted else group_id

    async def build() -> JsonPayload:
        if scope is not None and restricted:
            return JsonPayload(await _build_topology(group_id, await link_scope(scope)))
        return JsonPayload(await _build_topology(group_id))

    return await _TOPOLOGY_CACHE.get_or_build(key, build)


def _one_link_per_neighbor(edges: list[dict]) -> list[dict]:
    """``edges`` with one link per device port and neighbor. A neighbor can
    answer CDP and LLDP under two names and two port names (a Meraki access
    point: its MAC address and ``Port 0``, its name and ``0``), which only
    turn out to be one device once every node is resolved. CDP's row is kept,
    as in ``parse_cdp_lldp_neighbors``. Only the port the device reports as
    its own counts: what it says of the far port may be a description that
    several ports share."""
    kept: dict[Any, dict] = {}
    for index, edge in enumerate(edges):
        port = port_key(str(edge.get("source_interface") or ""))
        key: Any = index
        if port and edge.get("source") != "meraki" and edge.get("protocol") in ("cdp", "lldp"):
            key = (str(edge["from"]), port, str(edge["to"]))
        if key not in kept or (edge.get("protocol") == "cdp" and kept[key].get("protocol") == "lldp"):
            kept[key] = edge
    return list(kept.values())


async def _build_topology(group_id: int | None, links_scope: LinkScope | None = None) -> dict:
    """Assemble the topology graph (nodes + edges + change count) from the DB.
    Uncached; called by get_topology behind the TTL cache. ``links_scope``:
    only what a scoped caller sees (and no Meraki, Cato or cloud sources)."""
    try:
        links = await db.get_topology_links(group_id)
        if links_scope is not None:
            links = [link for link in links if links_scope.visible(link)]

        # Build node set from hosts in groups + external neighbors
        nodes_by_id: dict[str | int, dict] = {}
        edges: list[dict] = []

        # Gather all host IDs referenced as sources
        source_host_ids = {link["source_host_id"] for link in links}
        # Also gather resolved target host IDs
        target_host_ids = {link["target_host_id"] for link in links if link.get("target_host_id")}
        all_host_ids = source_host_ids | target_host_ids

        # Fetch all referenced inventory hosts
        if all_host_ids:
            hosts = await db.get_hosts_by_ids(list(all_host_ids))
        else:
            hosts = []

        # Also resolve external neighbor IPs to inventory hosts that were
        # manually added (target_host_id is NULL but the host exists by IP).
        existing_ids = {h["id"] for h in hosts}
        ext_ips = {
            link["target_ip"].strip() for link in links if link.get("target_ip") and not link.get("target_host_id")
        }
        if ext_ips:
            _db = await db.get_db()
            try:
                placeholders = ",".join("?" * len(ext_ips))
                cursor = await _db.execute(
                    f"SELECT * FROM hosts WHERE ip_address IN ({placeholders})",
                    list(ext_ips),
                )
                rows = await cursor.fetchall()
            finally:
                await _db.close()
            for row in rows:
                h = dict(row)
                if links_scope is not None and int(h["id"]) not in links_scope.read_hosts:
                    continue
                if h["id"] not in existing_ids:
                    hosts.append(h)
                    existing_ids.add(h["id"])

        # If filtering by group, also include all hosts in that group as nodes
        if group_id is not None:
            group_hosts = await db.get_hosts_for_group(group_id)
            for h in group_hosts:
                if h["id"] not in {hh["id"] for hh in hosts}:
                    hosts.append(h)

        # Fetch group names
        groups = await db.get_all_groups()
        group_name_map = {g["id"]: g["name"] for g in groups}

        # Pull IPAM overview once and attach longest-prefix subnet context to nodes.
        try:
            ipam_overview = await db.get_ipam_overview(group_id=group_id, include_cloud=True, include_external=True)
            ipam_subnet_index = _build_ipam_subnet_index(ipam_overview.get("subnets") or [])
        except Exception:
            ipam_subnet_index = PrefixIndex([])

        def _host_node(h: dict) -> dict:
            ipam_match = _match_ipam_subnet(h.get("ip_address") or "", ipam_subnet_index)
            return {
                "id": h["id"],
                "label": h["hostname"],
                "ip": h["ip_address"],
                "device_type": h["device_type"],
                "device_category": h.get("device_category", ""),
                "model": h.get("model", ""),
                "group_id": h["group_id"],
                "group_name": group_name_map.get(h["group_id"], ""),
                "status": h["status"],
                "in_inventory": True,
                "ipam_subnet": (ipam_match or {}).get("subnet", ""),
                "ipam_utilization_pct": (ipam_match or {}).get("utilization_pct"),
                "ipam_source_types": (ipam_match or {}).get("source_types", []),
            }

        # Build inventory nodes
        for h in hosts:
            nodes_by_id[h["id"]] = _host_node(h)

        # Fetch interface stats for utilization overlay
        all_stats = await db.get_interface_stats_by_hosts(list(all_host_ids)) if all_host_ids else []
        # Build lookup: (host_id, if_name) -> utilization data
        util_map: dict[tuple[int, str], dict] = {}
        for stat in all_stats:
            util = _calc_interface_utilization(stat)
            if util:
                util_map[(stat["host_id"], stat["if_name"])] = util

        # Fetch unacknowledged change count
        change_count = await _change_count(links_scope)

        # Build edges + external nodes
        # Deduplicate bidirectional links: when both A→B and B→A are
        # discovered via CDP, keep only the first occurrence.  We normalise
        # interface names so "GigabitEthernet1/0/46" and "Gi1/0/46" match.
        #
        # Because target_host_id may not always be resolved (CDP-reported
        # hostname can include domain suffixes the DB resolver doesn't match),
        # one direction may use int host IDs while the reverse uses "ext_..."
        # string IDs for the same physical device.  We build a mapping from
        # ext_ keys → inventory host IDs so the dedup key is consistent.
        #
        # We also handle duplicate inventory hosts (same hostname, different
        # DB IDs) by mapping all IDs to the lowest canonical ID.
        _ext_to_host: dict[str, int] = {}
        _dup_host_map: dict[int, int] = {}  # duplicate host_id -> canonical host_id
        _hostname_to_canonical: dict[str, int] = {}
        _ip_to_host: dict[str, int] = {}  # IP address -> host_id
        fabric_hosts = {h["id"] for h in hosts if h.get("source_provider") in FABRIC_PROVIDERS}
        for nid, ndata in nodes_by_id.items():
            if isinstance(nid, int) and nid not in fabric_hosts:
                norm = ndata["label"].strip().lower().split(".")[0]
                ext_key_for = f"ext_{norm}"
                _ext_to_host[ext_key_for] = nid
                # Build IP lookup for resolving external nodes
                host_ip = (ndata.get("ip") or "").strip()
                if host_ip:
                    _ip_to_host[host_ip] = nid
                # Track duplicate inventory hosts by hostname
                if norm in _hostname_to_canonical:
                    canonical = _hostname_to_canonical[norm]
                    _dup_host_map[nid] = canonical
                else:
                    _hostname_to_canonical[norm] = nid

        # Fold in each device's secondary interface IPs so a neighbor reported
        # via one of those IPs resolves to the owning host instead of spawning a
        # duplicate external node (a router advertises CDP/LLDP from whichever
        # interface faces the neighbor, not its management IP).
        _node_host_ids = [nid for nid in nodes_by_id if isinstance(nid, int)]
        try:
            for alias in await db.get_ip_aliases_for_hosts(_node_host_ids):
                alias_ip = (alias.get("ip_address") or "").strip()
                alias_host = alias.get("host_id")
                if alias_ip and alias_ip not in _ip_to_host and alias_host in nodes_by_id:
                    _ip_to_host[alias_ip] = alias_host
        except Exception as exc:
            LOGGER.debug("topology: interface-IP alias resolution skipped: %s", exc)

        # Remove duplicate inventory nodes (keep the canonical one)
        for dup_id in _dup_host_map:
            nodes_by_id.pop(dup_id, None)

        def _canonical_id(node_id) -> str:
            """Map ext_ and duplicate-host nodes to canonical host ID."""
            if isinstance(node_id, int) and node_id in _dup_host_map:
                return str(_dup_host_map[node_id])
            if isinstance(node_id, str) and node_id in _ext_to_host:
                return str(_ext_to_host[node_id])
            return str(node_id)

        seen_edge_keys: set[tuple] = set()

        # A neighbor name several addresses print ("Polycom VVX 250" on every
        # phone port, a camera's one-letter name) is not one device: one shared
        # node would cable every switch that sees the name together.
        addresses_by_name: dict[str, set[str]] = {}
        for link in links:
            if link.get("target_host_id") in nodes_by_id:
                continue
            name_key = external_key(link.get("target_device_name") or "", "")
            address = (link.get("target_ip") or "").strip()
            if address:
                addresses_by_name.setdefault(name_key, set()).add(address)
        shared_names = {name for name, addresses in addresses_by_name.items() if len(addresses) > 1}

        for link in links:
            src_id = link["source_host_id"]
            tgt_host_id = link.get("target_host_id")
            tgt_name = link.get("target_device_name", "")
            tgt_ip = link.get("target_ip", "")

            if tgt_host_id and tgt_host_id in nodes_by_id:
                tgt_id = tgt_host_id
            else:
                # External neighbor -- normalize to prevent duplicate nodes
                # from minor SNMP string variations (case, domain suffix, whitespace)
                norm_ip = tgt_ip.strip() if tgt_ip else ""
                ext_key = external_key(tgt_name, norm_ip, per_address=external_key(tgt_name, "") in shared_names)

                # Check if this external neighbor matches an inventory host
                # by hostname or by IP address
                matched_host_id = _ext_to_host.get(external_key(tgt_name, norm_ip))
                if not matched_host_id and norm_ip:
                    matched_host_id = _ip_to_host.get(norm_ip)
                if matched_host_id and matched_host_id in nodes_by_id:
                    tgt_id = matched_host_id
                else:
                    tgt_id = ext_key
                    if ext_key not in nodes_by_id:
                        tgt_platform = link.get("target_platform", "")
                        ext_category = _infer_device_category(tgt_platform, "", "unknown")
                        capabilities = str(link.get("target_capabilities") or "")
                        end_device = neighbor_is_end_device(
                            capabilities,
                            platform=tgt_platform,
                            ip=tgt_ip,
                            protocol=str(link.get("protocol") or ""),
                        )
                        if end_device and not ext_category and PHONE_CAPABILITIES & capability_words(capabilities):
                            ext_category = "phone"
                        ipam_match = _match_ipam_subnet(tgt_ip, ipam_subnet_index)
                        nodes_by_id[ext_key] = {
                            "id": ext_key,
                            "label": tgt_name or tgt_ip or "unknown",
                            "ip": tgt_ip,
                            "device_type": "unknown",
                            "device_category": ext_category,
                            "model": tgt_platform,
                            "group_id": None,
                            "group_name": "",
                            "status": "unknown",
                            "in_inventory": False,
                            "platform": tgt_platform,
                            # A phone or a station by its CDP / LLDP capabilities:
                            # the map leaves end devices out unless asked for them.
                            "end_device": end_device,
                            "ipam_subnet": (ipam_match or {}).get("subnet", ""),
                            "ipam_utilization_pct": (ipam_match or {}).get("utilization_pct"),
                            "ipam_source_types": (ipam_match or {}).get("source_types", []),
                        }

            src_iface = link.get("source_interface", "")
            tgt_iface = link.get("target_interface", "")

            # Build a direction-independent key for dedup: sort the two
            # endpoint tuples so A→B and B→A produce the same key.
            norm_src_iface = _normalize_iface(src_iface)
            norm_tgt_iface = _normalize_iface(tgt_iface)
            endpoint_a = (_canonical_id(src_id), norm_src_iface)
            endpoint_b = (_canonical_id(tgt_id), norm_tgt_iface)
            edge_key = (min(endpoint_a, endpoint_b), max(endpoint_a, endpoint_b))
            if edge_key in seen_edge_keys:
                continue
            seen_edge_keys.add(edge_key)

            label_parts = []
            if src_iface:
                label_parts.append(src_iface)
            if tgt_iface:
                label_parts.append(tgt_iface)
            edge_label = " -- ".join(label_parts) if label_parts else ""

            # Remap duplicate host IDs to canonical IDs so edges
            # reference nodes that exist in the output node list.
            eff_src = _dup_host_map.get(src_id, src_id)
            eff_tgt = _dup_host_map.get(tgt_id, tgt_id) if isinstance(tgt_id, int) else tgt_id

            edge_data = {
                "id": link["id"],
                "from": eff_src,
                "to": eff_tgt,
                "label": edge_label,
                "protocol": link.get("protocol", "cdp"),
                "source_interface": src_iface,
                "target_interface": tgt_iface,
            }

            # Attach utilization + weathermap data (use source interface stats)
            util = util_map.get((src_id, src_iface))
            if util:
                edge_data["utilization"] = util
                edge_data["color"] = util.get("color", "#808080")
                edge_data["width"] = util.get("width", 1)
            else:
                edge_data["color"] = "#808080"
                edge_data["width"] = 1

            edges.append(edge_data)

        # Meraki organizations join the all-groups view (their devices belong
        # to no inventory group). Best-effort: a problem with Meraki data must
        # never take the SNMP-discovered map down with it.
        if group_id is None and links_scope is None:
            try:
                await _merge_meraki(nodes_by_id, edges, _host_node, _dup_host_map, _ext_to_host, _ip_to_host)
            except Exception as exc:
                LOGGER.warning("topology: Meraki merge skipped: %s", redact_value(str(exc)), exc_info=True)
            # Virtualization hosts, with the machines and networks on them
            # and their links to switch ports. Best-effort in the same way.
            try:
                from netcontrol.routes.virtual_topology import merge_into_graph

                await merge_into_graph(nodes_by_id, edges, _host_node, _dup_host_map)
            except Exception as exc:
                LOGGER.warning("topology: virtualization hosts skipped: %s", redact_value(str(exc)), exc_info=True)

        return {
            "nodes": list(nodes_by_id.values()),
            "edges": _one_link_per_neighbor(edges),
            "unacknowledged_changes": change_count,
        }
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("topology: failed to build graph: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to build topology graph")


async def _merge_meraki(
    nodes_by_id: dict,
    edges: list[dict],
    host_node_factory,
    dup_host_map: dict[int, int],
    ext_to_host: dict[str, int],
    ip_to_host: dict[str, int],
) -> None:
    """Fold the latest snapshot of each Meraki organization and Cato account,
    and the AWS discovery, into the graph."""
    from netcontrol.integrations.meraki.enrich import load_inventory_index
    from netcontrol.integrations.meraki.unified import merge_meraki_into_graph
    from netcontrol.routes.meraki_topology import latest_snapshots

    snapshots = await latest_snapshots()
    if not snapshots:
        return

    # Snapshots record the inventory match made when they were built; matching
    # again here picks up hosts added to the inventory since.
    inventory = await load_inventory_index()
    live_match: dict[tuple[int, str], int] = {}
    wanted: set[int] = set()

    def match(n: dict) -> dict | None:
        label = n.get("label") or ""
        return inventory.match(
            instance_id=n.get("instance_id") or "",
            serial=n.get("serial") or "",
            ips=[n.get("ip") or "", *(n.get("alias_ips") or [])],
            name=label if n["kind"] == "external" else "",
        )

    merged: list[tuple[int, dict]] = []
    for org_ref, snap in snapshots:
        for n in snap.get("nodes") or []:
            built = (n.get("inventory") or {}).get("host_id")
            if built is not None:
                wanted.add(int(built))
            # Not devices: a WAN stub, a VPN peer, a cloud, a remote user
            # (its VPN address is Cato's, not an inventory host's).
            if n["kind"] in ("wan", "vpn_peer", "cloud", "users", "user"):
                continue
            if snap.get("provider") in FABRIC_PROVIDERS:
                host = inventory.match_source(snap["provider"], org_ref, n["id"])
            else:
                host = match(n)
            if host:
                live_match[(org_ref, n["id"])] = host["id"]
                wanted.add(host["id"])
        # A cloud instance that is not a node becomes one when it is a host
        # added to the inventory since the snapshot was built. The cached
        # snapshot is left as it is.
        latent = snap.get("latent") or {}
        promoted: list[dict] = []
        for n in latent.get("nodes") or []:
            host = match(n)
            if host:
                promoted.append(n)
                live_match[(org_ref, n["id"])] = host["id"]
                wanted.add(host["id"])
        if promoted:
            ids = {n["id"] for n in promoted}
            links = [e for e in latent.get("edges") or [] if e["a"] in ids or e["b"] in ids]
            snap = {
                **snap,
                "nodes": [*(snap.get("nodes") or []), *promoted],
                "edges": [*(snap.get("edges") or []), *links],
            }
        merged.append((org_ref, snap))
    snapshots = merged

    # A Meraki node can match an inventory host that has no discovered links
    # and so is not on the map yet; those are pulled in on demand.
    missing = [hid for hid in wanted if dup_host_map.get(hid, hid) not in nodes_by_id]
    extra_hosts = {h["id"]: h for h in await db.get_hosts_by_ids(missing)} if missing else {}

    def host_node(host_id: int) -> dict | None:
        canonical = dup_host_map.get(host_id, host_id)
        if canonical not in nodes_by_id and canonical in extra_hosts:
            nodes_by_id[canonical] = host_node_factory(extra_hosts[canonical])
        return nodes_by_id.get(canonical)

    def resolve_external(name: str, ip: str):
        host_id = ext_to_host.get(external_key(name, ip)) or (ip_to_host.get(ip) if ip else None)
        if host_id is not None and host_id in nodes_by_id:
            return host_id
        return next((key for key in external_keys(name, ip) if key in nodes_by_id), None)

    def match_host(org_ref: int, node: dict) -> int | None:
        return live_match.get((org_ref, node["id"]))

    # The unknown neighbors inventory discovery made, by the name CDP / LLDP
    # printed and by MAC (CDP names a Meraki device by its MAC address).
    ext_by_mac: dict[str, list[str]] = {}
    for nid, ndata in nodes_by_id.items():
        if isinstance(nid, str) and nid.startswith("ext_"):
            mac = _mac_digits(ndata.get("label") or "")
            if mac:
                ext_by_mac.setdefault(mac, []).append(nid)

    def discovered(node: dict) -> list[str]:
        label = str(node.get("label") or "")
        name = "" if _normalize_ip_text(label) else label  # a device labelled by its address has no name
        found = [key for key in external_keys(name, node.get("ip") or "") if key in nodes_by_id]
        found.extend(ext_by_mac.get(_mac_digits(node.get("mac") or ""), []))
        return found

    merge_meraki_into_graph(
        nodes_by_id,
        edges,
        snapshots,
        host_node=host_node,
        resolve_external=resolve_external,
        match_host=match_host,
        discovered=discovered,
    )


# Utilization map cache. Both the on-demand /utilization endpoint and the
# per-client /utilization/stream SSE recompute the same links + interface-stats
# + _calc_interface_utilization map every call/tick. With N open Topology tabs
# that's N* the DB+compute work per tick, all through the global SQLite lock.
# Caching the (links, util_map) briefly coalesces concurrent streams onto one
# computation without meaningfully staling a 5-300s SSE cadence. Each endpoint
# still builds its own edge list (they filter edges differently). Entries are
# unscoped; a scoped caller's links are filtered after the cache.
_UTIL_CACHE_TTL = 4.0  # seconds
_UTIL_CACHE: PayloadCache[tuple[list, dict]] = PayloadCache(
    "topology-utilization", ttl=_UTIL_CACHE_TTL, max_entries=256
)


async def _compute_util_map_and_links(group_id: int | None) -> tuple[list, dict]:
    all_host_ids = set()
    links = await db.get_topology_links()
    for link in links:
        all_host_ids.add(link["source_host_id"])
        if link.get("target_host_id"):
            all_host_ids.add(link["target_host_id"])
    if group_id is not None:
        hosts = await db.get_hosts_for_group(group_id)
        all_host_ids = {h["id"] for h in hosts}
    all_stats = await db.get_interface_stats_by_hosts(list(all_host_ids)) if all_host_ids else []
    util_map: dict[tuple[int, str], dict] = {}
    for stat in all_stats:
        util = _calc_interface_utilization(stat)
        if util:
            util_map[(stat["host_id"], stat["if_name"])] = util
    return links, util_map


async def _get_util_map_and_links(group_id: int | None) -> tuple[list, dict]:
    return await _UTIL_CACHE.get_or_build(group_id, lambda: _compute_util_map_and_links(group_id))


async def _visible_links(request: Any, group_id: int | None) -> LinkScope | None:
    """For a scoped caller: 404 unless ``group_id`` (when given) is readable,
    and the ``LinkScope`` its links are filtered by; ``None`` when unrestricted."""
    scope = await request_scope(request)
    if scope.unrestricted:
        return None
    if group_id is not None:
        await require_group(request, group_id)
    return await link_scope(scope)


@router.get("/api/topology/utilization")
@scoped("list")
async def get_topology_utilization(group_id: int | None = Query(None), request: Request = None):  # type: ignore[assignment]
    """Return lightweight utilization data for all topology edges."""
    links_scope = await _visible_links(request, group_id)
    links, util_map = await _get_util_map_and_links(group_id)
    if links_scope is not None:
        links = [link for link in links if links_scope.visible(link)]

    edges = []
    for link in links:
        src_id = link["source_host_id"]
        src_iface = link.get("source_interface", "")
        util_data = util_map.get((src_id, src_iface))
        edges.append(
            {
                "source_host_id": src_id,
                "target_host_id": link.get("target_host_id"),
                "source_interface": src_iface,
                "utilization": util_data,
            }
        )

    return {"edges": edges}


@router.get("/api/topology/utilization/stream")
@scoped("list")
async def stream_topology_utilization(
    group_id: int | None = Query(None),
    interval: int = Query(30, ge=5, le=300),
    request: Request = None,  # type: ignore[assignment]
):
    """SSE endpoint that pushes utilization updates at regular intervals."""
    # The caller's scope is read once, when the stream opens.
    links_scope = await _visible_links(request, group_id)
    # The first tick is computed before the stream opens: a group id the
    # database refuses is answered as an error, not as a stream that ends
    # without data. The stream's first tick reads it from the cache.
    await _get_util_map_and_links(group_id)
    # Held until the stream ends; nothing between the claim and the return
    # can fail and leave it held.
    slot = LIVE_STREAMS.claim(request)

    async def _event_gen():
        try:
            while True:
                # Shared short-TTL cache so concurrent streams (multiple open
                # tabs) reuse one computation per tick instead of each doing the
                # full links+stats+util recompute.
                links, util_map = await _get_util_map_and_links(group_id)

                edges = []
                for link in links:
                    if links_scope is not None and not links_scope.visible(link):
                        continue
                    src_id = link["source_host_id"]
                    src_iface = link.get("source_interface", "")
                    util_data = util_map.get((src_id, src_iface))
                    if util_data:
                        edges.append(
                            {
                                "source_host_id": src_id,
                                "target_host_id": link.get("target_host_id"),
                                "source_interface": src_iface,
                                "utilization": util_data,
                            }
                        )

                payload = json.dumps({"edges": edges})
                yield f"data: {payload}\n\n"
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return

    return slot.stream(_event_gen())


async def _discoverable_groups(request: Any) -> list[dict]:
    """The inventory groups a run over "all groups" covers: every group, or
    for a scoped caller the groups it can change."""
    groups = await db.get_all_groups()
    scope = await request_scope(request)
    if scope.unrestricted:
        return groups
    return [group for group in groups if scope.can_write_group(group["id"])]


@router.post("/api/topology/discover/stream")
@scoped("groups")
async def discover_topology_stream(request: Request = None):  # type: ignore[assignment]
    """Run neighbor discovery on all groups, streaming progress via SSE."""
    # Held until the stream ends; nothing between the claim and the return
    # can fail and leave it held.
    slot = DISCOVERY_RUNS.claim(request)

    async def _event_generator():
        try:
            groups = await _discoverable_groups(request)
            # (group, SNMP-enabled hosts, their configs by host id) per group
            work: list[tuple[dict, list[dict], dict[int, dict]]] = []
            for group in groups:
                hosts, snmp_cfgs = _snmp_hosts(await db.get_hosts_for_group(group["id"]), group["id"])
                if hosts:
                    work.append((group, hosts, snmp_cfgs))

            total_hosts = sum(len(hosts) for _, hosts, _ in work)
            yield f"data: {json.dumps({'type': 'start', 'total_hosts': total_hosts, 'total_groups': len(work)})}\n\n"

            if total_hosts == 0:
                yield f"data: {json.dumps({'type': 'done', 'hosts_scanned': 0, 'links_discovered': 0, 'errors': 0})}\n\n"
                return

            scanned = 0
            total_links = 0
            total_errors = 0
            semaphore = asyncio.Semaphore(max(1, state.DISCOVERY_MAX_CONCURRENT_PROBES))

            for group, hosts, snmp_cfgs in work:
                group_name = group.get("name", f"Group {group['id']}")
                yield f"data: {json.dumps({'type': 'group_start', 'group': group_name, 'host_count': len(hosts)})}\n\n"

                # Phase 1: concurrent SNMP walks with per-host progress
                walk_results: list[tuple[dict, list[dict] | None, list[dict]]] = []

                async def _walk_host(host: dict, _cfgs=snmp_cfgs):
                    async with semaphore:
                        try:
                            neighbors, if_stats = await _discover_neighbors(
                                host["id"],
                                host["ip_address"],
                                _cfgs[host["id"]],
                                timeout_seconds=5.0,
                            )
                            return host, neighbors, if_stats
                        except Exception as exc:
                            LOGGER.warning("topology: neighbor discovery failed for %s: %s", host["ip_address"], exc)
                            return host, None, []

                # A client that goes away cancels the walks still pending.
                async with fan_out(_walk_host(h) for h in hosts) as finished:
                    for coro in finished:
                        host, neighbors, if_stats = await coro
                        walk_results.append((host, neighbors, if_stats))
                        scanned += 1
                        neighbor_count = len(neighbors) if neighbors is not None else 0
                        yield f"data: {json.dumps({'type': 'host_walked', 'scanned': scanned, 'total_hosts': total_hosts, 'hostname': host['hostname'], 'ip': host['ip_address'], 'neighbors': neighbor_count, 'ok': neighbors is not None})}\n\n"

                # Phase 1b: optional inferred topology via FDB+ARP correlation.
                if _any_inferred_topology(snmp_cfgs):
                    yield f"data: {json.dumps({'type': 'inferred_start', 'group': group_name})}\n\n"
                    walk_results, _inferred_count = await _apply_inferred_topology(walk_results, snmp_cfgs)
                    yield f"data: {json.dumps({'type': 'inferred_done', 'group': group_name, 'inferred_links': _inferred_count})}\n\n"

                # Phase 2: sequential DB writes
                yield f"data: {json.dumps({'type': 'db_write_start', 'group': group_name, 'host_count': len(walk_results)})}\n\n"

                group_links = 0
                for host, neighbors, if_stats in walk_results:
                    if neighbors is None:
                        total_errors += 1
                        continue
                    try:
                        old_links = await db.get_topology_links_for_host(host["id"])
                        old_link_keys = {
                            _normalize_link_key(
                                link["source_host_id"],
                                link["source_interface"],
                                link["target_device_name"],
                                link["target_interface"],
                            )
                            for link in old_links
                            if link["source_host_id"] == host["id"]
                        }
                        new_link_keys = {
                            _normalize_link_key(
                                n["source_host_id"],
                                n["local_interface"],
                                n["remote_device_name"],
                                n["remote_interface"],
                            )
                            for n in neighbors
                        }
                        await _write_links_and_stats(host["id"], neighbors, if_stats)
                        if old_link_keys:
                            await _record_topology_changes(host, old_link_keys, new_link_keys, neighbors, old_links)
                        group_links += len(neighbors)
                    except Exception as exc:
                        LOGGER.warning("topology: DB write failed for %s: %s", host["ip_address"], exc)
                        total_errors += 1

                total_links += group_links
                yield f"data: {json.dumps({'type': 'group_done', 'group': group_name, 'links': group_links})}\n\n"

            # Resolve target host IDs
            yield f"data: {json.dumps({'type': 'resolving'})}\n\n"
            resolved = await db.resolve_topology_target_host_ids()

            yield f"data: {json.dumps({'type': 'done', 'hosts_scanned': scanned, 'links_discovered': total_links, 'targets_resolved': resolved, 'errors': total_errors})}\n\n"
        except Exception as exc:
            LOGGER.error("topology: streaming discovery error: %s", exc, exc_info=True)
            yield f"data: {json.dumps({'type': 'error', 'message': 'An internal error occurred during discovery.'})}\n\n"

    return slot.stream(_event_generator())


@router.post("/api/topology/discover/{group_id}")
@scoped("group")
async def discover_topology_for_group(group_id: int, request: Request = None):  # type: ignore[assignment]
    """Run CDP/LLDP neighbor discovery on all hosts in a group."""
    if (await request_scope(request)).restricted:
        await require_group(request, group_id, write=True)
    slot = DISCOVERY_RUNS.claim(request)
    try:
        group = await db.get_group(group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")
        hosts = await db.get_hosts_for_group(group_id)
        if not hosts:
            return {"hosts_scanned": 0, "links_discovered": 0, "errors": 0}

        hosts, snmp_cfgs = _snmp_hosts(hosts, group_id)
        if not hosts:
            raise HTTPException(status_code=400, detail=_SNMP_NOT_ENABLED_DETAIL)

        LOGGER.info(
            "topology: starting discovery for group %d (%s) -- %d hosts", group_id, group.get("name", "?"), len(hosts)
        )

        semaphore = asyncio.Semaphore(max(1, state.DISCOVERY_MAX_CONCURRENT_PROBES))
        errors = 0
        total_links = 0

        # Phase 1: concurrent SNMP walks (no DB writes)
        async def _walk_host(host: dict) -> tuple[dict, list[dict] | None, list[dict]]:
            async with semaphore:
                try:
                    LOGGER.info("topology: walking %s (%s)...", host["hostname"], host["ip_address"])
                    neighbors, if_stats = await _discover_neighbors(
                        host["id"],
                        host["ip_address"],
                        snmp_cfgs[host["id"]],
                        timeout_seconds=5.0,
                    )
                    LOGGER.info(
                        "topology: %s done -- %d neighbors, %d if_stats",
                        host["hostname"],
                        len(neighbors),
                        len(if_stats),
                    )
                    return host, neighbors, if_stats
                except Exception as exc:
                    LOGGER.warning(
                        "topology: neighbor discovery failed for %s (%s): %s", host["hostname"], host["ip_address"], exc
                    )
                    return host, None, []

        walk_results = await asyncio.gather(*[_walk_host(h) for h in hosts])
        walk_results, _inferred_count = await _apply_inferred_topology(list(walk_results), snmp_cfgs)
        LOGGER.info("topology: all SNMP walks complete, writing results to DB...")

        # Phase 2: sequential DB writes (avoids "database is locked")
        for host, neighbors, if_stats in walk_results:
            if neighbors is None:
                errors += 1
                continue
            try:
                # Snapshot old links for change detection
                old_links = await db.get_topology_links_for_host(host["id"])
                old_link_keys = {
                    _normalize_link_key(
                        link["source_host_id"],
                        link["source_interface"],
                        link["target_device_name"],
                        link["target_interface"],
                    )
                    for link in old_links
                    if link["source_host_id"] == host["id"]
                }
                new_link_keys = {
                    _normalize_link_key(
                        n["source_host_id"], n["local_interface"], n["remote_device_name"], n["remote_interface"]
                    )
                    for n in neighbors
                }

                await _write_links_and_stats(host["id"], neighbors, if_stats)
                # Auto-apply interface-scope graph templates
                if if_stats:
                    try:
                        await db.apply_interface_graph_templates_to_host(host["id"], if_stats)
                    except Exception as exc:
                        LOGGER.warning("topology: graph template apply failed for %s: %s", host["ip_address"], exc)
                # Record topology changes (only if there were previous links)
                if old_link_keys:
                    await _record_topology_changes(host, old_link_keys, new_link_keys, neighbors, old_links)
                total_links += len(neighbors)
            except Exception as exc:
                LOGGER.warning("topology: DB write failed for %s (%s): %s", host["hostname"], host["ip_address"], exc)
                errors += 1

        # Resolve target host IDs against inventory
        resolved = await db.resolve_topology_target_host_ids()
        LOGGER.info(
            "topology: discovered %d links from %d hosts (group %d), resolved %d targets, %d errors",
            total_links,
            len(hosts),
            group_id,
            resolved,
            errors,
        )

        return {
            "hosts_scanned": len(hosts),
            "links_discovered": total_links,
            "targets_resolved": resolved,
            "errors": errors,
        }
    except HTTPException:
        raise
    except Exception as exc:
        LOGGER.error("topology: discovery error for group %d: %s", group_id, exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred during topology discovery.")
    finally:
        slot.release()


@router.post("/api/topology/discover")
@scoped("groups")
async def discover_topology_all(request: Request = None):  # type: ignore[assignment]
    """Run CDP/LLDP neighbor discovery on all groups."""
    slot = DISCOVERY_RUNS.claim(request)
    try:
        groups = await _discoverable_groups(request)
        total_hosts = 0
        total_links = 0
        total_errors = 0

        for group in groups:
            hosts, snmp_cfgs = _snmp_hosts(await db.get_hosts_for_group(group["id"]), group["id"])
            if not hosts:
                continue

            semaphore = asyncio.Semaphore(max(1, state.DISCOVERY_MAX_CONCURRENT_PROBES))

            # Phase 1: concurrent SNMP walks (no DB writes)
            async def _walk_host(host: dict, _cfgs=snmp_cfgs) -> tuple[dict, list[dict] | None, list[dict]]:
                async with semaphore:
                    try:
                        neighbors, if_stats = await _discover_neighbors(
                            host["id"],
                            host["ip_address"],
                            _cfgs[host["id"]],
                            timeout_seconds=5.0,
                        )
                        return host, neighbors, if_stats
                    except Exception as exc:
                        LOGGER.warning("topology: neighbor discovery failed for %s: %s", host["ip_address"], exc)
                        return host, None, []

            walk_results = await asyncio.gather(*[_walk_host(h) for h in hosts])
            walk_results, _inferred_count = await _apply_inferred_topology(list(walk_results), snmp_cfgs)

            # Phase 2: sequential DB writes (avoids "database is locked")
            for host, neighbors, if_stats in walk_results:
                if neighbors is None:
                    total_errors += 1
                    continue
                try:
                    # Snapshot old links for change detection
                    old_links = await db.get_topology_links_for_host(host["id"])
                    old_link_keys = {
                        _normalize_link_key(
                            link["source_host_id"],
                            link["source_interface"],
                            link["target_device_name"],
                            link["target_interface"],
                        )
                        for link in old_links
                        if link["source_host_id"] == host["id"]
                    }
                    new_link_keys = {
                        _normalize_link_key(
                            n["source_host_id"], n["local_interface"], n["remote_device_name"], n["remote_interface"]
                        )
                        for n in neighbors
                    }

                    await _write_links_and_stats(host["id"], neighbors, if_stats)
                    # Auto-apply interface-scope graph templates
                    if if_stats:
                        try:
                            await db.apply_interface_graph_templates_to_host(host["id"], if_stats)
                        except Exception as exc:
                            LOGGER.warning("topology: graph template apply failed for %s: %s", host["ip_address"], exc)
                    # Record topology changes (only if there were previous links)
                    if old_link_keys:
                        await _record_topology_changes(host, old_link_keys, new_link_keys, neighbors, old_links)
                    total_links += len(neighbors)
                except Exception as exc:
                    LOGGER.warning("topology: DB write failed for %s: %s", host["ip_address"], exc)
                    total_errors += 1
            total_hosts += len(hosts)

        resolved = await db.resolve_topology_target_host_ids()
        return {
            "hosts_scanned": total_hosts,
            "links_discovered": total_links,
            "targets_resolved": resolved,
            "errors": total_errors,
        }
    except Exception as exc:
        LOGGER.error("topology: full discovery error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred during topology discovery.")
    finally:
        slot.release()


@router.post("/api/topology/discover/{group_id}/stream")
@scoped("group")
async def discover_topology_for_group_stream(group_id: int, request: Request = None):  # type: ignore[assignment]
    """Run neighbor discovery on a single group, streaming progress via SSE."""

    # Validate upfront before starting the stream
    if (await request_scope(request)).restricted:
        await require_group(request, group_id, write=True)
    group = await db.get_group(group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    group_hosts = await db.get_hosts_for_group(group_id)
    hosts, snmp_cfgs = _snmp_hosts(group_hosts, group_id)
    # An empty group is only an error when the group itself has SNMP off.
    if not hosts and (group_hosts or not state._resolve_snmp_discovery_config(group_id).get("enabled", False)):
        raise HTTPException(status_code=400, detail=_SNMP_NOT_ENABLED_DETAIL)
    # Held until the stream ends; nothing between the claim and the return
    # can fail and leave it held.
    slot = DISCOVERY_RUNS.claim(request)

    async def _event_generator():
        try:
            group_name = group.get("name", f"Group {group_id}")
            total_hosts = len(hosts) if hosts else 0
            yield f"data: {json.dumps({'type': 'start', 'total_hosts': total_hosts, 'total_groups': 1})}\n\n"

            if not hosts:
                yield f"data: {json.dumps({'type': 'done', 'hosts_scanned': 0, 'links_discovered': 0, 'errors': 0})}\n\n"
                return

            yield f"data: {json.dumps({'type': 'group_start', 'group': group_name, 'host_count': total_hosts})}\n\n"

            semaphore = asyncio.Semaphore(max(1, state.DISCOVERY_MAX_CONCURRENT_PROBES))
            scanned = 0
            total_links = 0
            errors = 0

            # Phase 1: concurrent SNMP walks
            walk_results: list[tuple[dict, list[dict] | None, list[dict]]] = []

            async def _walk_host(host: dict):
                async with semaphore:
                    try:
                        neighbors, if_stats = await _discover_neighbors(
                            host["id"],
                            host["ip_address"],
                            snmp_cfgs[host["id"]],
                            timeout_seconds=5.0,
                        )
                        return host, neighbors, if_stats
                    except Exception as exc:
                        LOGGER.warning(
                            "topology: neighbor discovery failed for %s (%s): %s",
                            host["hostname"],
                            host["ip_address"],
                            exc,
                        )
                        return host, None, []

            # A client that goes away cancels the walks still pending.
            async with fan_out(_walk_host(h) for h in hosts) as finished:
                for coro in finished:
                    host, neighbors, if_stats = await coro
                    walk_results.append((host, neighbors, if_stats))
                    scanned += 1
                    neighbor_count = len(neighbors) if neighbors is not None else 0
                    yield f"data: {json.dumps({'type': 'host_walked', 'scanned': scanned, 'total_hosts': total_hosts, 'hostname': host['hostname'], 'ip': host['ip_address'], 'neighbors': neighbor_count, 'ok': neighbors is not None})}\n\n"

            # Phase 1b: optional inferred topology via FDB+ARP correlation.
            if _any_inferred_topology(snmp_cfgs):
                yield f"data: {json.dumps({'type': 'inferred_start'})}\n\n"
                walk_results, inferred_count = await _apply_inferred_topology(walk_results, snmp_cfgs)
                yield f"data: {json.dumps({'type': 'inferred_done', 'inferred_links': inferred_count})}\n\n"

            # Phase 2: sequential DB writes
            yield f"data: {json.dumps({'type': 'db_write_start', 'group': group_name, 'host_count': len(walk_results)})}\n\n"

            for host, neighbors, if_stats in walk_results:
                if neighbors is None:
                    errors += 1
                    continue
                try:
                    old_links = await db.get_topology_links_for_host(host["id"])
                    old_link_keys = {
                        _normalize_link_key(
                            link["source_host_id"],
                            link["source_interface"],
                            link["target_device_name"],
                            link["target_interface"],
                        )
                        for link in old_links
                        if link["source_host_id"] == host["id"]
                    }
                    new_link_keys = {
                        _normalize_link_key(
                            n["source_host_id"], n["local_interface"], n["remote_device_name"], n["remote_interface"]
                        )
                        for n in neighbors
                    }
                    await _write_links_and_stats(host["id"], neighbors, if_stats)
                    if old_link_keys:
                        await _record_topology_changes(host, old_link_keys, new_link_keys, neighbors, old_links)
                    total_links += len(neighbors)
                except Exception as exc:
                    LOGGER.warning(
                        "topology: DB write failed for %s (%s): %s", host["hostname"], host["ip_address"], exc
                    )
                    errors += 1

            yield f"data: {json.dumps({'type': 'group_done', 'group': group_name, 'links': total_links})}\n\n"

            # Resolve target host IDs
            yield f"data: {json.dumps({'type': 'resolving'})}\n\n"
            resolved = await db.resolve_topology_target_host_ids()

            yield f"data: {json.dumps({'type': 'done', 'hosts_scanned': scanned, 'links_discovered': total_links, 'targets_resolved': resolved, 'errors': errors})}\n\n"
        except Exception as exc:
            LOGGER.error("topology: streaming discovery error for group %d: %s", group_id, exc, exc_info=True)
            yield f"data: {json.dumps({'type': 'error', 'message': 'An internal error occurred during discovery.'})}\n\n"

    return slot.stream(_event_generator())


@router.get("/api/topology/host/{host_id}")
@scoped("host")
async def get_host_topology(host_id: int, request: Request = None):  # type: ignore[assignment]
    """Return topology links for a specific host."""
    links_scope = await _visible_links(request, None)
    try:
        host: dict | None = (
            await require_host(request, host_id) if links_scope is not None else await db.get_host(host_id)
        )
        if not host:
            raise HTTPException(status_code=404, detail="Host not found")
        links = await db.get_topology_links_for_host(host_id)
        if links_scope is not None:
            links = [link for link in links if links_scope.visible(link)]
        return {"host": host, "links": links}
    except HTTPException:
        raise
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("topology: host topology error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


@router.get("/api/topology/changes")
@scoped("list")
async def get_topology_changes(
    unacknowledged: bool = Query(default=True),
    limit: int = Query(default=100, ge=1, le=10000),
    request: Request = None,  # type: ignore[assignment]
):
    """Return recent topology changes (added/removed links)."""
    links_scope = await _visible_links(request, None)
    try:
        if links_scope is not None:
            changes = await _scoped_changes(links_scope, unacknowledged_only=unacknowledged, limit=limit)
        else:
            changes = await db.get_topology_changes(unacknowledged_only=unacknowledged, limit=limit)
        count = await _change_count(links_scope)
        return {"changes": changes, "unacknowledged_count": count}
    except Exception as exc:
        LOGGER.error("topology: changes error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


@router.post("/api/topology/changes/acknowledge")
@scoped("groups")
async def acknowledge_topology_changes(request: Request = None):  # type: ignore[assignment]
    """Mark all topology changes as acknowledged (a scoped caller: those of
    the hosts of the groups it can change)."""
    scope_kwargs = await group_filter(request, write=True)
    try:
        count = await db.acknowledge_topology_changes(**scope_kwargs)
        invalidate_topology_cache()  # refresh the unacknowledged_changes badge now
        return {"acknowledged": count}
    except Exception as exc:
        LOGGER.error("topology: acknowledge error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


async def _run_stp_discovery_once(
    *,
    group_id: int | None = None,
    vlan_id: int = 1,
    all_vlans: bool = False,
    max_vlans: int = STP_SCAN_DEFAULT_MAX_VLANS,
    require_enabled: bool = False,
    group_ids: frozenset[int] | None = None,
) -> dict:
    """Run STP snapshot collection across one group or all SNMP-enabled groups.
    ``group_ids``: only these groups (a scoped caller's writable groups), and
    the unacknowledged events counted over them."""
    count_kwargs = {} if group_ids is None else {"group_ids": group_ids}
    if require_enabled and not state.STP_DISCOVERY_CONFIG.get("enabled"):
        return {
            "enabled": False,
            "groups_scanned": 0,
            "hosts_scanned": 0,
            "hosts_updated": 0,
            "ports_collected": 0,
            "errors": 0,
            "vlan_id": None,
            "all_vlans": False,
            "vlans_scanned": [],
            "unacknowledged_events": await db.get_stp_topology_events_count(unacknowledged_only=True, **count_kwargs),
        }

    group_filter = group_id if (group_id is not None and int(group_id) > 0) else None
    vlan_id_int = max(0, min(4094, _safe_int(vlan_id, default=1)))
    max_vlans_int = max(1, min(256, _safe_int(max_vlans, default=STP_SCAN_DEFAULT_MAX_VLANS)))
    all_vlans_flag = _as_bool(all_vlans, default=False)

    if group_filter is not None:
        group = await db.get_group(int(group_filter))
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")
        groups = [group]
    else:
        groups = await db.get_all_groups()
    if group_ids is not None:
        groups = [group for group in groups if int(group["id"]) in group_ids]

    try:
        policy_rows = await db.get_stp_root_policies(enabled_only=True, limit=10000)
    except Exception:
        policy_rows = []
    policy_by_group_vlan: dict[tuple[int, int], dict] = {
        (int(row.get("group_id", 0)), int(row.get("vlan_id", 0))): row for row in policy_rows
    }

    total_hosts = 0
    updated_hosts = 0
    total_ports = 0
    total_errors = 0
    groups_scanned = 0
    vlan_ids_seen: set[int] = set()

    for group in groups:
        hosts, snmp_cfgs = _snmp_hosts(await db.get_hosts_for_group(group["id"]), group["id"])
        if not hosts:
            continue

        groups_scanned += 1
        total_hosts += len(hosts)
        semaphore = asyncio.Semaphore(max(1, state.DISCOVERY_MAX_CONCURRENT_PROBES))

        async def _collect_host(host: dict, _cfgs=snmp_cfgs):
            # Every walk of the host, each VLAN's included, through one
            # engine, with the secrets resolved once.
            _cfg = await _resolve_snmp_secrets(_cfgs[host["id"]])
            async with semaphore, device_snmp_engine() as engine:
                target_vlans: list[int]
                if all_vlans_flag or vlan_id_int == 0:
                    target_vlans = await _discover_vlan_ids_for_host(
                        host["ip_address"],
                        _cfg,
                        timeout_seconds=5.0,
                        max_vlans=max_vlans_int,
                        engine=engine,
                    )
                else:
                    target_vlans = [vlan_id_int]

                snapshots: list[dict] = []
                host_errors = 0
                for vid in target_vlans:
                    try:
                        snap = await _collect_stp_snapshot_for_host(
                            host, _cfg, vlan_id=vid, timeout_seconds=5.0, engine=engine
                        )
                        snapshots.append(snap)
                    except Exception:
                        host_errors += 1

                return host, snapshots, host_errors

        collect_results = await asyncio.gather(*[_collect_host(h) for h in hosts])

        for host, snapshots, err_count in collect_results:
            if not snapshots:
                total_errors += max(1, int(err_count or 0))
                LOGGER.warning(
                    "topology stp: collection failed for %s (%s): %s",
                    host.get("hostname", ""),
                    host.get("ip_address", ""),
                    "no STP snapshots collected",
                )
                continue

            host_updated = False
            for snapshot in snapshots:
                snapshot_vlan = _safe_int(snapshot.get("vlan_id"), default=1)
                vlan_ids_seen.add(snapshot_vlan)
                try:
                    old_rows = await db.get_stp_port_states(
                        host_id=host["id"],
                        vlan_id=snapshot_vlan,
                        limit=5000,
                    )
                    await db.delete_stp_port_states_for_host(host["id"], vlan_id=snapshot_vlan)
                    for row in snapshot.get("ports", []):
                        await db.upsert_stp_port_state(
                            host_id=row["host_id"],
                            vlan_id=row["vlan_id"],
                            bridge_port=row["bridge_port"],
                            if_index=row["if_index"],
                            interface_name=row["interface_name"],
                            port_state=row["port_state"],
                            port_role=row["port_role"],
                            designated_bridge_id=row["designated_bridge_id"],
                            root_bridge_id=row["root_bridge_id"],
                            root_port=row["root_port"],
                            topology_change_count=row["topology_change_count"],
                            time_since_topology_change=row["time_since_topology_change"],
                            is_root_bridge=bool(row["is_root_bridge"]),
                        )

                    policy = policy_by_group_vlan.get((int(group["id"]), int(snapshot_vlan)), {})
                    await _record_stp_events_for_host(
                        host,
                        snapshot_vlan,
                        old_rows,
                        snapshot,
                        expected_root_bridge_id=str(policy.get("expected_root_bridge_id", "")),
                        expected_root_hostname=str(policy.get("expected_root_hostname", "")),
                    )
                    total_ports += len(snapshot.get("ports", []))
                    host_updated = True
                except Exception as exc:
                    total_errors += 1
                    LOGGER.warning(
                        "topology stp: DB write failed for %s (%s) vlan=%d: %s",
                        host.get("hostname", ""),
                        host.get("ip_address", ""),
                        snapshot_vlan,
                        redact_value(str(exc)),
                    )

            if host_updated:
                updated_hosts += 1
            total_errors += int(err_count or 0)

    unacknowledged = await db.get_stp_topology_events_count(unacknowledged_only=True, **count_kwargs)
    return {
        "enabled": True,
        "groups_scanned": groups_scanned,
        "hosts_scanned": total_hosts,
        "hosts_updated": updated_hosts,
        "ports_collected": total_ports,
        "errors": total_errors,
        "vlan_id": vlan_id_int if vlan_id_int > 0 else None,
        "all_vlans": bool(all_vlans_flag or vlan_id_int == 0),
        "max_vlans": max_vlans_int,
        "vlans_scanned": sorted(vlan_ids_seen),
        "unacknowledged_events": unacknowledged,
    }


@router.post("/api/topology/stp/discover")
@scoped("groups")
async def discover_topology_stp(
    group_id: int | None = Query(default=None),
    vlan_id: int = Query(default=1, ge=0, le=4094),
    all_vlans: bool = Query(default=False),
    max_vlans: int = Query(default=STP_SCAN_DEFAULT_MAX_VLANS, ge=1, le=256),
    request: Request = None,  # type: ignore[assignment]
):
    """Poll Bridge-MIB STP state for all SNMP-enabled hosts (or one group);
    a scoped caller polls the groups it can change."""
    group_id_int = _safe_int(group_id, default=0) if group_id is not None else 0
    scope_kwargs: dict[str, Any] = {}
    scope = await request_scope(request)
    if scope.restricted:
        if group_id_int > 0:
            await require_group(request, group_id_int, write=True)
        scope_kwargs["group_ids"] = scope.write_groups
    try:
        return await _run_stp_discovery_once(
            group_id=group_id_int if group_id_int > 0 else None,
            vlan_id=max(0, min(4094, _safe_int(vlan_id, default=1))),
            all_vlans=_as_bool(all_vlans, default=False),
            max_vlans=max(1, min(256, _safe_int(max_vlans, default=STP_SCAN_DEFAULT_MAX_VLANS))),
            require_enabled=False,
            **scope_kwargs,
        )
    except HTTPException:
        raise
    except Exception as exc:
        LOGGER.error("topology stp: discovery error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred during STP discovery.")


@router.get("/api/topology/stp")
@scoped("list")
async def get_topology_stp_state(
    group_id: int | None = Query(default=None),
    host_id: int | None = Query(default=None),
    vlan_id: int = Query(default=1, ge=1, le=4094),
    limit: int = Query(default=5000, ge=1, le=20000),
    request: Request = None,  # type: ignore[assignment]
):
    """Return latest STP state rows for topology overlay."""
    scope_kwargs = await group_filter(request)
    if scope_kwargs:
        if group_id is not None:
            await require_group(request, group_id)
        if host_id is not None:
            await require_host(request, host_id)
    try:
        rows = await db.get_stp_port_states(
            group_id=group_id,
            host_id=host_id,
            vlan_id=vlan_id,
            limit=limit,
            **scope_kwargs,
        )

        by_state: dict[str, int] = {}
        root_bridges: list[dict] = []
        seen_roots: set[tuple[int, int]] = set()
        for row in rows:
            state_name = (row.get("port_state") or "unknown").strip().lower() or "unknown"
            by_state[state_name] = by_state.get(state_name, 0) + 1
            if row.get("is_root_bridge"):
                key = (int(row.get("host_id", 0)), int(row.get("vlan_id", vlan_id)))
                if key not in seen_roots:
                    seen_roots.add(key)
                    root_bridges.append(
                        {
                            "host_id": row.get("host_id"),
                            "hostname": row.get("hostname"),
                            "ip_address": row.get("ip_address"),
                            "vlan_id": row.get("vlan_id"),
                            "root_bridge_id": row.get("root_bridge_id", ""),
                        }
                    )

        unacknowledged = await db.get_stp_topology_events_count(unacknowledged_only=True, **scope_kwargs)
        return {
            "vlan_id": vlan_id,
            "count": len(rows),
            "states": rows,
            "summary": {
                "by_state": by_state,
                "root_bridges": root_bridges,
            },
            "unacknowledged_events": unacknowledged,
        }
    except Exception as exc:
        if client_error_for(exc) is not None:
            raise  # the caller's mistake: answered as one, not logged as a failure
        LOGGER.error("topology stp: state query failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch STP state")


@router.get("/api/topology/stp/events")
@scoped("list")
async def get_topology_stp_events(
    unacknowledged: bool = Query(default=True),
    limit: int = Query(default=200, ge=1, le=5000),
    request: Request = None,  # type: ignore[assignment]
):
    """Return recent STP events (root/state/topology changes)."""
    scope_kwargs = await group_filter(request)
    try:
        events = await db.get_stp_topology_events(
            unacknowledged_only=unacknowledged,
            limit=limit,
            **scope_kwargs,
        )
        count = await db.get_stp_topology_events_count(unacknowledged_only=True, **scope_kwargs)
        return {"events": events, "unacknowledged_count": count}
    except Exception as exc:
        LOGGER.error("topology stp: events query failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


@router.post("/api/topology/stp/events/acknowledge")
@scoped("groups")
async def acknowledge_topology_stp_events(request: Request = None):  # type: ignore[assignment]
    """Mark all unacknowledged STP events as acknowledged (a scoped caller:
    those of the hosts of the groups it can change)."""
    scope_kwargs = await group_filter(request, write=True)
    try:
        count = await db.acknowledge_stp_topology_events(**scope_kwargs)
        return {"acknowledged": count}
    except Exception as exc:
        LOGGER.error("topology stp: acknowledge failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


def _host_node_id(node_id: Any) -> int | None:
    """The host id a saved position's node id names (``None``: not a host)."""
    text = str(node_id).strip()
    return int(text) if text.isdigit() else None


@router.get("/api/topology/positions")
@scoped("list")
async def get_topology_positions(request: Request = None):  # type: ignore[assignment]
    """Return saved node positions (a scoped caller: of the hosts it can read)."""
    hosts = await readable_host_ids(request)
    try:
        positions = await db.get_topology_positions()
        if hosts is not None:
            positions = {k: v for k, v in positions.items() if _host_node_id(k) in hosts}
        return positions
    except Exception as exc:
        LOGGER.error("topology: get positions error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


@router.put("/api/topology/positions")
@scoped("hosts")
async def save_topology_positions(payload: dict, request: Request = None):  # type: ignore[assignment]
    """Save/update node positions. Body: {positions: {nodeId: {x, y}}}. The
    layout is shared: a scoped caller places only the hosts it can read
    (other nodes it sends are skipped)."""
    hosts = await readable_host_ids(request)
    try:
        positions = payload.get("positions", {})
        if hosts is not None and isinstance(positions, dict):
            positions = {k: v for k, v in positions.items() if _host_node_id(k) in hosts}
        count = await db.save_topology_positions(positions)
        return {"saved": count}
    except Exception as exc:
        LOGGER.error("topology: save positions error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


@router.delete("/api/topology/positions")
@scoped("hosts")
async def delete_topology_positions(request: Request = None):  # type: ignore[assignment]
    """Delete all saved node positions (reset layout); a scoped caller resets
    those of the hosts it can read."""
    hosts = await readable_host_ids(request)
    try:
        if hosts is not None:
            saved = await db.get_topology_positions()
            count = await db.save_topology_positions({k: None for k in saved if _host_node_id(k) in hosts})
        else:
            count = await db.delete_topology_positions()
        return {"deleted": count}
    except Exception as exc:
        LOGGER.error("topology: delete positions error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred.")


# ── Map search and status overlay ───────────────────────────────────────────
#
# Read by the topology page only, so they sit on this router and need the
# topology feature, as every other /api/topology route does.


@router.get("/api/topology/search/hosts-by-vlan")
@scoped("list")
async def search_hosts_by_vlan(request: Request, vlan_id: int = Query(..., ge=1, le=4094)):
    """Return every host that carries a given VLAN, with how it carries it.

    Powers the topology search panel's VLAN-highlight mode. A host is
    considered to "carry" a VLAN if any of:
      * `vlan_definitions` has a row for that vlan_id on the host
      * any `interface_inventory` row has `access_vlan = vlan_id`
      * any `interface_inventory.trunk_vlans` CSV contains the vlan_id

    The same host can appear in multiple buckets; the response collapses
    them into one row per host with a `roles` list (definition/access/trunk).
    """
    conn = await db.get_db()
    try:
        roles: dict[int, dict] = {}

        cursor = await conn.execute(
            "SELECT v.host_id, v.name, h.hostname "
            "FROM vlan_definitions v LEFT JOIN hosts h ON h.id = v.host_id "
            "WHERE v.vlan_id = ?",
            (vlan_id,),
        )
        for row in await cursor.fetchall():
            hid = row[0]
            entry = roles.setdefault(hid, {"host_id": hid, "hostname": row[2], "roles": [], "ports": []})
            if "definition" not in entry["roles"]:
                entry["roles"].append("definition")
            if row[1]:
                entry["vlan_name"] = row[1]

        # Access ports, then trunk ports: the matching the VLAN records use too.
        for port in await db.list_vlan_ports(vlan_id):
            hid, mode = port["host_id"], port["mode"]
            entry = roles.setdefault(hid, {"host_id": hid, "hostname": port["hostname"], "roles": [], "ports": []})
            if mode not in entry["roles"]:
                entry["roles"].append(mode)
            entry["ports"].append({"name": port["interface"], "kind": mode})

    finally:
        await conn.close()
    scope_hosts = await readable_host_ids(request)
    hosts = [h for h in roles.values() if scope_hosts is None or h["host_id"] in scope_hosts]
    return {"vlan_id": vlan_id, "hosts": hosts}


# ── Topology status overlay (Phase D) ───────────────────────────────────────
#
# One aggregate call powers the topology "Status Overlay" toggle: it returns
# per-host counts for the three status sources we already track separately
# (drift events, audit findings, interface error events). Bundling avoids
# N+1 round-trips when the graph has 50+ nodes.


@router.get("/api/topology/overlay/status")
@scoped("list")
async def topology_overlay_status(request: Request):
    """Return per-host status badges for the topology status overlay.

    For every host with at least one open finding/event/drift or monitoring
    state to show, returns:
      * `drift_open`:  count of open config_drift_events
      * `audit_worst`: worst severity in audit_findings (from the latest run only)
      * `audit_counts`: dict of severity -> count for that latest run
      * `errors_open`: count of unresolved interface_error_events
      * `errors_worst`: worst severity among unresolved interface_error_events
      * `monitoring`: reachability, open alerts, suppression and maintenance
        (``netcontrol.routes.topology_monitoring``)

    Plus `links` (discovered links with an end down, critical or alerting)
    and `entities` (API-collected devices down or degraded).
    """
    conn = await db.get_db()
    try:
        # Latest audit run -- findings from earlier runs are stale for badge
        # purposes (a fix in a later run should clear the badge).
        cursor = await conn.execute("SELECT id FROM audit_runs WHERE status = 'completed' ORDER BY id DESC LIMIT 1")
        row = await cursor.fetchone()
        latest_run_id = row[0] if row else None

        out: dict[int, dict] = {}

        def slot(hid: int) -> dict:
            return out.setdefault(
                hid,
                {
                    "host_id": hid,
                    "drift_open": 0,
                    "audit_worst": None,
                    "audit_counts": {},
                    "errors_open": 0,
                    "errors_worst": None,
                },
            )

        cursor = await conn.execute(
            "SELECT host_id, COUNT(*) FROM config_drift_events WHERE status = 'open' GROUP BY host_id"
        )
        for hid, n in await cursor.fetchall():
            slot(hid)["drift_open"] = n

        if latest_run_id is not None:
            cursor = await conn.execute(
                "SELECT host_id, severity, COUNT(*) FROM audit_findings "
                "WHERE run_id = ? AND host_id IS NOT NULL "
                "GROUP BY host_id, severity",
                (latest_run_id,),
            )
            severity_rank = {
                "critical": 0,
                "high": 1,
                "medium": 2,
                "low": 3,
                "info": 4,
            }
            for hid, sev, n in await cursor.fetchall():
                entry = slot(hid)
                entry["audit_counts"][sev] = n
                cur = entry["audit_worst"]
                if cur is None or severity_rank.get(sev, 99) < severity_rank.get(cur, 99):
                    entry["audit_worst"] = sev

        cursor = await conn.execute(
            "SELECT host_id, severity, COUNT(*) FROM interface_error_events "
            "WHERE resolved_at IS NULL GROUP BY host_id, severity"
        )
        err_rank = {"critical": 0, "high": 1, "warning": 2, "info": 3}
        for hid, sev, n in await cursor.fetchall():
            entry = slot(hid)
            entry["errors_open"] += n
            cur = entry["errors_worst"]
            if cur is None or err_rank.get(sev, 99) < err_rank.get(cur, 99):
                entry["errors_worst"] = sev

    finally:
        await conn.close()
    scope_hosts = await readable_host_ids(request)
    links = await link_scope(await request_scope(request))
    monitoring = await topology_monitoring.monitoring_overlay(
        readable=scope_hosts,
        group_scope=await group_filter(request),
        link_visible=links.visible if links is not None else None,
    )
    for hid, fields in monitoring["hosts"].items():
        slot(hid)["monitoring"] = fields
    for entry in out.values():
        entry.setdefault("monitoring", topology_monitoring.empty_host_monitoring())
    return {
        "latest_audit_run_id": latest_run_id,
        "hosts": [h for h in out.values() if scope_hosts is None or h["host_id"] in scope_hosts],
        "links": monitoring["links"],
        "entities": monitoring["entities"],
    }
