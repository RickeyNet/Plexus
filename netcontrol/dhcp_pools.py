"""DHCP pool utilization: the pools, their alert level and their alerts.

Sources (docs/monitoring.md#dhcp-pool-utilization):

* **Cisco IOS / IOS XE** inventory hosts (``cisco_ios``, ``cisco_xe``):
  ``show ip dhcp pool``, sent in the CLI part of the monitoring poll (the
  same SSH session as the VPN and route reads, at its slower
  ``cli_poll_interval_seconds`` cadence; ``parse_ios_dhcp_pools``). SNMP is
  not used: CISCO-IETF-DHCP-SERVER-MIB is a draft-based MIB that most IOS XE
  releases do not implement, while the command answers on every IOS / IOS XE
  DHCP server. A pool's size is its ``Total addresses`` less its
  ``Excluded addresses`` (an excluded address is never leased), its use its
  ``Leased addresses`` (the free count Cisco documents: total - (leased +
  excluded)).
* **Meraki** appliances: ``GET /devices/{serial}/appliance/dhcp/subnets``
  (``subnet``, ``vlanId``, ``usedCount``, ``freeCount``) in the collection
  (``netcontrol.integrations.meraki.dhcp_subnets``), stored from the
  snapshot (``record_snapshot_pools``).
* **IPAM DHCP servers** (``dhcp_scopes``): the Kea, Windows and Infoblox
  servers IPAM syncs, an OPNsense firewall's ISC / Kea / Dnsmasq ranges
  with their active leases (``netcontrol.integrations.opnsense.dhcp_ranges``),
  a Cato account's site DHCP ranges and remote user VPN pools with the
  addresses its collection found in use
  (``netcontrol.integrations.cato.address_use``), and the VPN address pools
  of an Appgate collective, a Cisco FMC's FTDs, a Panorama's GlobalProtect
  gateways and a Meraki MX's client VPN with the connected users' tunnel
  addresses (``netcontrol.integrations.address_use``; the lease feed,
  ``netcontrol.routes.lease_feed``), stored after each sync or collection
  (``record_server_scopes``).

Levels (``next_level``): ``critical`` at or above ``dhcp_pool_critical_pct``
or with fewer than ``dhcp_pool_min_free`` free addresses (0: off),
``warning`` at or above ``dhcp_pool_warning_pct``. A pool smaller than
``dhcp_pool_min_size`` addresses (a /29 or /30) is judged on neither: it is
``warning`` when it has no free address, else ``ok``. A pool leaves a level
only once it is ``dhcp_pool_hysteresis_pct`` points below the threshold it
crossed (and that many addresses above the free count), so a pool at the
edge does not flap.

Alerts (type and metric ``dhcp_pool``, dedup key
``dhcp_pool:<pool key>:<level>``): for a pool read by the poll, a built-in
check of ``_evaluate_alerts_for_poll`` at every CLI read while the pool is
at warning or critical (``alert_checks``), the other levels' alerts and
those of pools no longer reported resolved (``cleared_keys``); suppressions
apply as for every built-in check. For an API-collected pool the alert is
raised once per level entered (``record_api_pools``) through
``topology_availability.deliver_alert``: a monitoring alert on the pool's
inventory host when it has one, else straight to the notification channels;
alert suppressions of the metric (the host's, or global ones), and for a
Meraki appliance the topology mutes of the device, are honoured.

Every save keeps a sample of the pool's size and use
(``dhcp_pool_samples``, monitoring ``retention_days``). Best-effort
throughout: a failure is logged and never fails a poll or a collection.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.integrations.dhcp_pools import (  # re-exported: the poll reads them from here
    IOS_COMMAND as IOS_COMMAND,
    ios_reads_pools as ios_reads_pools,
    parse_ios_dhcp_pools as parse_ios_dhcp_pools,
    pool_record,
    utilization_pct as utilization_pct,
)
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.dhcp_pools")

ALERT_TYPE = "dhcp_pool"
METRIC = "dhcp_pool"
# The rule metric of user alert rules: the highest utilization (%) of the
# host's pools read by this poll.
MAX_UTILIZATION_METRIC = "dhcp_pool_max_utilization"
METRICS = frozenset({MAX_UTILIZATION_METRIC})

LEVEL_OK = "ok"
LEVEL_WARNING = "warning"
LEVEL_CRITICAL = "critical"
LEVEL_RANK = {LEVEL_OK: 0, LEVEL_WARNING: 1, LEVEL_CRITICAL: 2}
ALERT_LEVELS = (LEVEL_WARNING, LEVEL_CRITICAL)

SOURCE_CISCO_IOS = "cisco_ios"
SOURCE_MERAKI = "meraki"
SOURCE_LABELS = {
    SOURCE_CISCO_IOS: "Cisco IOS",
    SOURCE_MERAKI: "Meraki",
    "opnsense": "OPNsense",
    "cato": "Cato",
    "appgate": "Appgate SDP",
    "fmc": "Cisco FMC",
    "panorama": "Palo Alto Panorama",
    "kea": "Kea",
    "windows": "Windows DHCP",
    "infoblox": "Infoblox",
}

# The poll result keys: the pools the CLI read (absent: not read this poll)
# and, once stored, the pools with their levels and the removed pool keys.
POOLS_KEY = "dhcp_pools"
LEVELS_KEY = "dhcp_pool_levels"


@dataclass(frozen=True)
class Thresholds:
    warning_pct: float = 80.0
    critical_pct: float = 95.0
    min_free: int = 5
    min_size: int = 8
    hysteresis_pct: float = 5.0


def thresholds(config: dict | None = None) -> Thresholds:
    """The thresholds of the monitoring settings (``dhcp_pool_*``)."""
    cfg: dict[str, Any] = state.MONITORING_CONFIG if config is None else config
    defaults: dict[str, Any] = state.MONITORING_DEFAULTS

    def value(key: str) -> Any:
        return cfg.get(key, defaults[key])

    return Thresholds(
        warning_pct=float(value("dhcp_pool_warning_pct")),
        critical_pct=float(value("dhcp_pool_critical_pct")),
        min_free=int(value("dhcp_pool_min_free")),
        min_size=int(value("dhcp_pool_min_size")),
        hysteresis_pct=float(value("dhcp_pool_hysteresis_pct")),
    )


def enabled() -> bool:
    return bool(state.MONITORING_CONFIG.get("collect_dhcp_pools", state.MONITORING_DEFAULTS["collect_dhcp_pools"]))


# ── Levels ──────────────────────────────────────────────────────────────────


def level_of(size: int, used: int, t: Thresholds, *, relaxed: bool = False) -> str:
    """The level of a pool against the thresholds; ``relaxed``: every
    threshold moved down by the hysteresis (the free count up by the same
    share of the pool), the bar a pool must pass to leave a level."""
    free = max(0, size - used)
    if size < max(1, t.min_size):
        return LEVEL_WARNING if free <= 0 else LEVEL_OK
    pct = used * 100.0 / size if size else 0.0
    margin = t.hysteresis_pct if relaxed else 0.0
    free_margin = math.ceil(size * t.hysteresis_pct / 100.0) if relaxed else 0
    if pct >= t.critical_pct - margin or (t.min_free > 0 and free < t.min_free + free_margin):
        return LEVEL_CRITICAL
    if pct >= t.warning_pct - margin:
        return LEVEL_WARNING
    return LEVEL_OK


def next_level(size: int, used: int, previous: str | None, t: Thresholds) -> str:
    """The pool's level now, from the level it had: a worse level is
    entered at once, a better one only past the hysteresis."""
    now = level_of(size, used, t)
    before = previous if previous in LEVEL_RANK else LEVEL_OK
    if LEVEL_RANK[now] >= LEVEL_RANK[before]:
        return now
    held = level_of(size, used, t, relaxed=True)
    return held if LEVEL_RANK[now] <= LEVEL_RANK[held] <= LEVEL_RANK[before] else before


# ── Storing ─────────────────────────────────────────────────────────────────


def alert_key(pool_key: str, level: str) -> str:
    return f"dhcp_pool:{pool_key}:{level}"


def _where(pool: dict) -> str:
    device = pool.get("device_name") or ""
    subnet = f" ({pool['subnet']})" if pool.get("subnet") and pool["subnet"] != pool.get("pool_name") else ""
    vlan = f" VLAN {pool['vlan']}" if pool.get("vlan") else ""
    return f"DHCP pool {pool.get('pool_name') or pool.get('subnet')}{subnet}{vlan}" + (
        f" on {device}" if device else ""
    )


def alert_message(pool: dict) -> str:
    return (
        f"{_where(pool)} is {pool['utilization_pct']:g}% used: "
        f"{pool['used']} of {pool['size']} addresses leased, {pool['free']} free"
    )


async def apply_pools(
    source: str,
    source_ref: str,
    pools: list[dict[str, Any]],
    *,
    host_id: int | None = None,
    dhcp_server_id: int | None = None,
    device_name: str = "",
    site: str = "",
) -> dict[str, Any]:
    """Store ``pools`` as every pool of ``source_ref`` with their new levels.
    Returns ``pools`` (each with ``pool_key``, ``level`` and
    ``previous_level``: ``None`` for a pool seen for the first time) and
    ``removed`` (the rows of pools no longer reported)."""
    t = thresholds()
    before = {r["pool_key"]: r for r in await db.list_dhcp_pools(source_ref=source_ref)}
    stored: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pool in pools:
        key = f"{source_ref}:{pool['key']}"
        if key in seen:
            continue
        seen.add(key)
        previous = (before.get(key) or {}).get("level")
        row = {
            "host_id": host_id,
            "dhcp_server_id": dhcp_server_id,
            "device_name": device_name,
            "site": site,
            **{k: v for k, v in pool.items() if k != "key"},
            "pool_key": key,
            "source": source,
            "source_ref": source_ref,
            "level": next_level(pool["size"], pool["used"], previous, t),
        }
        row["previous_level"] = previous
        stored.append(row)
    removed = await db.save_dhcp_pools(source_ref, stored)
    return {"pools": stored, "removed": removed}


# ── The monitoring poll (Cisco IOS / IOS XE) ────────────────────────────────


async def record_poll(host: dict, res: dict) -> None:
    """Store the pools this poll read (``res[POOLS_KEY]``; nothing when the
    CLI part was not read) and put them with their levels under
    ``res[LEVELS_KEY]`` for ``alert_checks`` / ``cleared_keys``."""
    pools = res.get(POOLS_KEY)
    if pools is None or res.get("poll_status") != "ok":
        return
    host_id = int(res["host_id"])
    try:
        res[LEVELS_KEY] = await apply_pools(
            SOURCE_CISCO_IOS,
            f"host:{host_id}",
            pools,
            host_id=host_id,
            device_name=str(host.get("hostname") or host.get("ip_address") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - the poll is stored anyway
        LOGGER.warning("dhcp pools: storing the pools of host %s failed: %s", host_id, type(exc).__name__)


def alert_checks(host_id: int, res: dict) -> list[dict[str, Any]]:
    """One built-in check per pool this poll read at warning or critical."""
    checks: list[dict[str, Any]] = []
    for pool in (res.get(LEVELS_KEY) or {}).get("pools") or []:
        if pool["level"] not in ALERT_LEVELS:
            continue
        checks.append(
            {
                "metric": METRIC,
                "alert_type": ALERT_TYPE,
                "message": alert_message(pool),
                "severity": pool["level"],
                "value": float(pool["utilization_pct"]),
                "threshold": float(
                    thresholds().critical_pct if pool["level"] == LEVEL_CRITICAL else thresholds().warning_pct
                ),
                "dedup_key": alert_key(pool["pool_key"], pool["level"]),
            }
        )
    return checks


def cleared_keys(host_id: int, res: dict, open_keys: list[str]) -> list[str]:
    """The open pool alerts of the host this poll's read clears: another
    level of a pool read, or a pool no longer reported. A poll that did not
    read the pools clears nothing; with the read turned off
    (``collect_dhcp_pools``) every open pool alert of the host clears."""
    prefix = f"dhcp_pool:host:{host_id}:"
    if not enabled():
        return [k for k in open_keys if k.startswith(prefix)]
    levels = res.get(LEVELS_KEY)
    if not levels:
        return []
    current = {alert_key(p["pool_key"], p["level"]) for p in levels["pools"] if p["level"] in ALERT_LEVELS}
    return [k for k in open_keys if k.startswith(prefix) and k not in current]


def metric_value(res: dict, metric: str) -> float | None:
    """The rule metric: the highest utilization of the pools this poll read
    (``None`` when it read none)."""
    if metric != MAX_UTILIZATION_METRIC:
        return None
    pools = res.get(POOLS_KEY)
    if not pools:
        return None
    return max(float(p["utilization_pct"]) for p in pools)


# ── API-collected pools (Meraki, IPAM DHCP servers) ────────────────────────


async def _resolve(key: str) -> None:
    try:
        await db.resolve_monitoring_alerts(key, "auto-resolved")
    except Exception as exc:  # noqa: BLE001 - best effort
        LOGGER.warning("dhcp pools: clearing %s failed: %s", key, type(exc).__name__)


async def record_api_pools(
    source: str,
    source_ref: str,
    pools: list[dict[str, Any]],
    *,
    host_id: int | None = None,
    dhcp_server_id: int | None = None,
    device_name: str = "",
    site: str = "",
    muted: bool = False,
) -> dict[str, Any]:
    """Store an API-collected source's pools and raise or resolve their
    alerts: one alert per level a pool enters (a pool seen first at
    warning or critical alerts at once), the alert of the level it left
    resolved, as are those of pools no longer reported. ``muted``: nothing
    is raised (a Meraki device that is muted or not monitored). Returns ``stored``, ``raised`` and
    ``resolved`` counts. Never raises."""
    from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert

    counts = {"stored": 0, "raised": 0, "resolved": 0}
    try:
        applied = await apply_pools(
            source,
            source_ref,
            pools,
            host_id=host_id,
            dhcp_server_id=dhcp_server_id,
            device_name=device_name,
            site=site,
        )
    except Exception as exc:  # noqa: BLE001 - the collection is stored anyway
        LOGGER.warning("dhcp pools: storing %s failed: %s", source_ref, type(exc).__name__)
        return counts
    counts["stored"] = len(applied["pools"])
    for gone in applied["removed"]:
        if gone.get("level") in ALERT_LEVELS:
            await _resolve(alert_key(gone["pool_key"], gone["level"]))
            counts["resolved"] += 1
    try:
        host = await db.get_host(int(host_id)) if host_id else None
    except Exception as exc:  # noqa: BLE001 - alert without the host then
        LOGGER.warning("dhcp pools: reading host %s failed: %s", host_id, type(exc).__name__)
        host = None
    cooldown_setting: Any = state.MONITORING_CONFIG.get(
        "default_cooldown_minutes", state.MONITORING_DEFAULTS["default_cooldown_minutes"]
    )
    cooldown = int(cooldown_setting)
    for pool in applied["pools"]:
        level, previous = pool["level"], pool["previous_level"]
        if level == (previous or LEVEL_OK):
            continue
        if previous in ALERT_LEVELS:
            await _resolve(alert_key(pool["pool_key"], previous))
            counts["resolved"] += 1
        if level not in ALERT_LEVELS or muted or await alert_suppressed(host, METRIC):
            continue
        t = thresholds()
        try:
            await deliver_alert(
                host_id=host["id"] if host else None,
                name=str((host or {}).get("hostname") or device_name or pool["pool_name"]),
                alert_type=ALERT_TYPE,
                metric=METRIC,
                message=alert_message(pool),
                severity=level,
                dedup_key=alert_key(pool["pool_key"], level),
                value=float(pool["utilization_pct"]),
                threshold=float(t.critical_pct if level == LEVEL_CRITICAL else t.warning_pct),
                cooldown_minutes=cooldown,
                hold_acknowledged=True,
            )
            counts["raised"] += 1
        except Exception as exc:  # noqa: BLE001 - best effort
            LOGGER.warning("dhcp pools: alert for %s failed: %s", pool["pool_key"], type(exc).__name__)
    return counts


def scope_pools(scopes: list[dict]) -> list[dict[str, Any]]:
    """The ``dhcp_scopes`` rows of an IPAM DHCP server as pool records."""
    found: list[dict[str, Any]] = []
    for scope in scopes:
        start, end = str(scope.get("range_start") or ""), str(scope.get("range_end") or "")
        meta = scope.get("metadata_json")
        record = pool_record(
            name=str(scope.get("name") or scope.get("subnet") or ""),
            size=int(scope.get("total_addresses") or 0),
            used=int(scope.get("used_addresses") or 0),
            subnet=str(scope.get("subnet") or ""),
            address_range=f"{start} - {end}" if start and end else "",
            vlan=_vlan_of(meta),
            key=f"{scope.get('subnet')}:{scope.get('external_id') or start}",
        )
        if record is not None:
            found.append(record)
    return found


def _vlan_of(meta: Any) -> str:
    if isinstance(meta, str):
        try:
            meta = json.loads(meta or "{}")
        except ValueError:
            return ""
    return str((meta or {}).get("vlan") or "") if isinstance(meta, dict) else ""


async def record_server_scopes(server_id: int, *, host_id: int | None = None) -> dict[str, Any]:
    """After a sync of an IPAM DHCP server: its stored scopes as pools.
    ``host_id``: the inventory host the server is (an OPNsense firewall).
    Never raises."""
    if not enabled():
        return {"stored": 0, "raised": 0, "resolved": 0}
    try:
        server = await db.get_dhcp_server(int(server_id))
        scopes = await db.list_dhcp_scopes(server_id=int(server_id)) if server else []
    except Exception as exc:  # noqa: BLE001 - the sync is stored anyway
        LOGGER.warning("dhcp pools: reading DHCP server %s failed: %s", server_id, type(exc).__name__)
        return {"stored": 0, "raised": 0, "resolved": 0}
    if not server:
        return {"stored": 0, "raised": 0, "resolved": 0}
    return await record_api_pools(
        str(server.get("provider") or ""),
        f"dhcp_server:{int(server_id)}",
        scope_pools(scopes),
        host_id=host_id,
        dhcp_server_id=int(server_id),
        device_name=str(server.get("name") or ""),
    )


async def open_device_alert_keys(devices: list[dict]) -> list[str]:
    """The open pool alerts of the Meraki devices among ``devices``
    (topology state rows), by their dedup keys."""
    refs = {
        f"meraki:{int(d['org_ref'])}:{str(d['entity_id']).removeprefix('d:')}"
        for d in devices
        if d.get("provider") == SOURCE_MERAKI and d.get("entity_type") == "device"
    }
    if not refs:
        return []
    open_keys = set(await db.list_open_monitoring_alert_keys(None, alert_type=ALERT_TYPE, include_held=True))
    if not open_keys:
        return []
    pools = [p for p in await db.list_dhcp_pools() if p.get("source_ref") in refs]
    return sorted(open_keys & {alert_key(p["pool_key"], level) for p in pools for level in ALERT_LEVELS})


async def _meraki_mutes(org_ref: int) -> Any:
    try:
        return await db.load_topology_mute_index("meraki", org_ref)
    except Exception as exc:  # noqa: BLE001 - nothing is muted then
        LOGGER.warning("dhcp pools: mutes not read: %s", type(exc).__name__)
        return None


async def record_snapshot_pools(provider: str, org_ref: int, snapshot: dict | None) -> dict[str, Any]:
    """After a stored collection: the DHCP pools its snapshot carries
    (``snapshot["dhcp_pools"]``: a Meraki collection's appliances, see
    ``meraki.dhcp_subnets``). A snapshot without them (not collected)
    changes nothing. Never raises."""
    totals = {"stored": 0, "raised": 0, "resolved": 0}
    appliances = (snapshot or {}).get("dhcp_pools")
    if provider != SOURCE_MERAKI or not isinstance(appliances, list) or not enabled():
        return totals
    nodes = {str(n.get("id")): n for n in (snapshot or {}).get("nodes") or [] if isinstance(n, dict)}
    sites = {
        str(s.get("id")): str(s.get("name") or "") for s in (snapshot or {}).get("sites") or [] if isinstance(s, dict)
    }
    index = await _meraki_mutes(int(org_ref))
    for appliance in appliances:
        if not isinstance(appliance, dict) or not appliance.get("node_id"):
            continue
        node_id = str(appliance["node_id"])
        node = nodes.get(node_id) or {}
        site = sites.get(str(node.get("site") or ""), str(node.get("site") or ""))
        entity = {
            "provider": SOURCE_MERAKI,
            "org_ref": int(org_ref),
            "entity_type": "device",
            "entity_id": node_id,
            "name": str(node.get("label") or ""),
            "site": site,
            "meta": {},
        }
        try:
            muted = bool(index and index.covered(entity))
        except Exception:  # noqa: BLE001 - not muted then
            muted = False
        counts = await record_api_pools(
            SOURCE_MERAKI,
            f"meraki:{int(org_ref)}:{appliance.get('serial') or node_id}",
            [p for p in appliance.get("pools") or [] if isinstance(p, dict)],
            host_id=((node.get("inventory") or {}).get("host_id")),
            device_name=str(node.get("label") or appliance.get("serial") or ""),
            site=site,
            muted=muted,
        )
        for key in totals:
            totals[key] += counts[key]
    return totals
