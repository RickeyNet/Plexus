"""
metrics_engine.py -- Prometheus-style metrics infrastructure:
  - Data downsampling (raw → hourly → daily rollups)
  - Multi-vendor OID registry with HOST-RESOURCES-MIB fallback
  - Per-interface time-series storage with rate calculation
  - Flexible metric_samples (Prometheus data model)
  - Structured metrics query API
  - SNMP trap / syslog UDP receiver

Object scope: metric series, interface series and trap/syslog events follow
their host (a scoped caller's "all hosts" is the hosts it may read; an event
from an unknown source is visible to unrestricted callers only); the metric
names and the vendor OID registry hold no host data.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import socket
import struct
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated, Any

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import netcontrol.routes.state as state
from netcontrol import (
    cpu_memory,
    event_alerts,
    executors,
    health_checks,
    interface_history,
    interface_rules,
    ipsec_health,
    listener_sources,
    measured_values,
    qos_health,
    schedule_wake,
    snmpv3_engine,
    syslog_rules,
    syslog_stream,
    syslog_tls,
    telemetry_receiver,
    trap_rules,
)
from netcontrol.bounded_map import BoundedDict
from netcontrol.csv_cells import csv_document
from netcontrol.integrations.apc.traps import handle_apc_trap, parse_apc_trap
from netcontrol.integrations.cato import snmp as cato_snmp
from netcontrol.integrations.opnsense.health import FIREWALL_METRICS, firewall_metric_samples
from netcontrol.integrations.synology import snmp as synology_snmp
from netcontrol.integrations.traffic import parse_time
from netcontrol.object_scope import (
    HOST_NOT_FOUND,
    group_filter,
    readable_host_ids,
    require_object_host,
    scope_exempt,
    scoped,
)
from netcontrol.payload_cache import PayloadCache
from netcontrol.power_units import UPS_METRICS, metric_samples as ups_metric_samples
from netcontrol.routes import opnsense_filterlog
from netcontrol.routes.shared import _audit, _corr_id, _get_session, custom_window, supervise_task
from netcontrol.routes.snmp import trap_community_matches
from netcontrol.sample_history import history_complete
from netcontrol.snmp_trap_codec import decode_snmp_trap, decode_trap_batch, snmp_inform_response
from netcontrol.snmp_traps import name_trap
from netcontrol.snmpv3_traps import (
    REFUSED as SNMPV3_REFUSED,
    PendingV3Trap,
    ReplayGuard,
    V3Failure,
    V3Header,
    decode_snmpv3_inform,
    decode_snmpv3_trap,
    engine_discovery_report,
    parse_snmpv3_header,
    resolve_trap_v3_credentials,
)
from netcontrol.telemetry import configure_logging, redact_value

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.metrics_engine")


# ═════════════════════════════════════════════════════════════════════════════
# 1.  VENDOR OID REGISTRY  (Multi-vendor SNMP support)
# ═════════════════════════════════════════════════════════════════════════════

_AOS_SWITCH_OIDS = {
    "vendor": "Aruba",
    "device_type": "aruba_osswitch",
    "cpu_oid": "1.3.6.1.4.1.11.2.14.11.5.1.9.6.1",  # hpSwitchCpuStat (walked to its .0)
    "cpu_walk": 1,
    "mem_used_oid": "1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.7",  # hpLocalMemAllocBytes
    "mem_free_oid": "1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.6",  # hpLocalMemFreeBytes
    "mem_total_oid": "",
    "uptime_oid": "1.3.6.1.2.1.1.3",
}

# Built-in vendor OID map.  The DB table lets operators add their own.
# HOST-RESOURCES-MIB OIDs are the universal fallback.
VENDOR_OID_DEFAULTS: dict[str, dict] = {
    "cisco_ios": {
        "vendor": "Cisco",
        "device_type": "cisco_ios",
        "cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8",
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.4.1.9.9.48.1.1.1.5",
        "mem_free_oid": "1.3.6.1.4.1.9.9.48.1.1.1.6",
        "mem_total_oid": "",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    "cisco_nxos": {
        "vendor": "Cisco",
        "device_type": "cisco_nxos",
        "cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.8",
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.4.1.9.9.48.1.1.1.5",
        "mem_free_oid": "1.3.6.1.4.1.9.9.48.1.1.1.6",
        "mem_total_oid": "",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    "juniper": {
        "vendor": "Juniper",
        "device_type": "juniper",
        "cpu_oid": "1.3.6.1.4.1.2636.3.1.13.1.8",  # jnxOperatingCPU
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.4.1.2636.3.1.13.1.11",  # jnxOperatingBuffer
        "mem_free_oid": "",
        "mem_total_oid": "",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    "arista_eos": {
        "vendor": "Arista",
        "device_type": "arista_eos",
        "cpu_oid": "1.3.6.1.2.1.25.3.3.1.2",  # hrProcessorLoad (HOST-RESOURCES)
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.2.1.25.2.3.1.6",  # hrStorageUsed
        "mem_free_oid": "",
        "mem_total_oid": "1.3.6.1.2.1.25.2.3.1.5",  # hrStorageSize
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    # Cato Socket: SNMP only; CPU, memory and uptime come from the standard
    # HOST-RESOURCES entries (the private MIB is read by integrations/cato).
    "cato_socket": {
        "vendor": "Cato",
        "device_type": "cato_socket",
        "cpu_oid": "1.3.6.1.2.1.25.3.3.1.2",  # hrProcessorLoad
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.2.1.25.2.3.1.6",  # hrStorageUsed
        "mem_free_oid": "",
        "mem_total_oid": "1.3.6.1.2.1.25.2.3.1.5",  # hrStorageSize
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    "fortinet": {
        "vendor": "Fortinet",
        "device_type": "fortinet",
        "cpu_oid": "1.3.6.1.4.1.12356.101.4.1.3.0",  # fgSysCpuUsage
        "cpu_walk": 0,
        "mem_used_oid": "1.3.6.1.4.1.12356.101.4.1.4.0",  # fgSysMemUsage (%)
        "mem_free_oid": "",
        "mem_total_oid": "1.3.6.1.4.1.12356.101.4.1.5.0",  # fgSysMemCapacity
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    "paloalto": {
        "vendor": "Palo Alto",
        "device_type": "paloalto",
        "cpu_oid": "1.3.6.1.2.1.25.3.3.1.2",  # hrProcessorLoad
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.2.1.25.2.3.1.6",
        "mem_free_oid": "",
        "mem_total_oid": "1.3.6.1.2.1.25.2.3.1.5",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    # ASA and FTD share the same LINA datapath/MIBs.  CPU comes from
    # CISCO-PROCESS-MIB (cpmCPUTotal5secRev, walked because there is
    # one entry per CPU); memory from CISCO-ENHANCED-MEMPOOL-MIB
    # (cempMemPoolHCUsed/Free, walked across the "processor" pool).
    # Substring match in resolve_oids_for_device() picks the longest
    # key, so "cisco_ftd" wins over "cisco_ios" / "cisco" automatically.
    "cisco_asa": {
        "vendor": "Cisco",
        "device_type": "cisco_asa",
        "cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.7",  # cpmCPUTotal5secRev
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.4.1.9.9.221.1.1.1.1.18",  # cempMemPoolHCUsed
        "mem_free_oid": "1.3.6.1.4.1.9.9.221.1.1.1.1.20",  # cempMemPoolHCFree
        "mem_total_oid": "",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    "cisco_ftd": {
        "vendor": "Cisco",
        "device_type": "cisco_ftd",
        "cpu_oid": "1.3.6.1.4.1.9.9.109.1.1.1.1.7",  # cpmCPUTotal5secRev
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.4.1.9.9.221.1.1.1.1.18",  # cempMemPoolHCUsed
        "mem_free_oid": "1.3.6.1.4.1.9.9.221.1.1.1.1.20",  # cempMemPoolHCFree
        "mem_total_oid": "",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    # Aruba AOS-Switch / HP ProCurve: HP-ICF MIBs. CPU is one scalar
    # (hpSwitchCpuStat, a percentage); memory is a table with one row per
    # management module (hpLocalMemAllocBytes / hpLocalMemFreeBytes).
    # AOS-CX and Instant On have no entry and use the fallback below.
    "aruba_osswitch": _AOS_SWITCH_OIDS,
    "hp_procurve": {**_AOS_SWITCH_OIDS, "device_type": "hp_procurve"},
    "aruba_procurve": {**_AOS_SWITCH_OIDS, "device_type": "aruba_procurve"},
    # APC Smart-UPS (Network Management Card): no CPU or memory to read, so
    # the HOST-RESOURCES fallback is not walked; the UPS state (battery,
    # output, runtime) is read by netcontrol/integrations/apc/snmp.py.
    "apc_ups": {
        "vendor": "APC",
        "device_type": "apc_ups",
        "cpu_oid": "",
        "cpu_walk": 0,
        "mem_used_oid": "",
        "mem_free_oid": "",
        "mem_total_oid": "",
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
    # Universal fallback - HOST-RESOURCES-MIB works on most Linux/SNMP agents
    "_fallback": {
        "vendor": "Generic",
        "device_type": "",
        "cpu_oid": "1.3.6.1.2.1.25.3.3.1.2",  # hrProcessorLoad
        "cpu_walk": 1,
        "mem_used_oid": "1.3.6.1.2.1.25.2.3.1.6",  # hrStorageUsed
        "mem_free_oid": "",
        "mem_total_oid": "1.3.6.1.2.1.25.2.3.1.5",  # hrStorageSize
        "uptime_oid": "1.3.6.1.2.1.1.3",
    },
}


# Short-TTL cache for OID resolution. resolve_oids_for_device() is called once
# per host per monitoring cycle, but the result is a pure function of
# device_type (DB overrides change only via the admin vendor-OID endpoints,
# which call clear_oid_cache()). Without this, a 500-host fleet issues 500
# identical get_vendor_oid_for_host() round-trips every cycle. Keyed by
# device_type; hosts of one type polled at once share one lookup. TTL bounds
# staleness if an override write somehow misses the invalidation hook.
# Entries are never handed out: callers get a copy.
_OID_CACHE_TTL = 300.0  # seconds
_OID_CACHE: PayloadCache[dict] = PayloadCache("vendor-oids", ttl=_OID_CACHE_TTL, max_entries=1024)


def clear_oid_cache() -> None:
    """Drop the resolved-OID cache. Called when vendor-OID overrides change."""
    _OID_CACHE.clear()


async def _resolve_oids_uncached(device_type: str) -> dict:
    # 1. Check DB for operator-defined overrides
    db_entry = await db.get_vendor_oid_for_host(device_type)
    if db_entry:
        return db_entry

    # 2. The device definition of the exact device type
    # (netcontrol/device_definitions, which imports this module).
    from netcontrol import device_definitions  # noqa: PLC0415

    definition = device_definitions.definition_for(device_type)
    if definition is not None:
        return definition.oid_map((device_type or "").strip().lower())

    # 3. Built-in map: match longest substring
    dt_lower = (device_type or "").lower()
    best_key = "_fallback"
    best_len = 0
    for key, oids in VENDOR_OID_DEFAULTS.items():
        if key == "_fallback":
            continue
        if oids["device_type"] and oids["device_type"].lower() in dt_lower:
            if len(oids["device_type"]) > best_len:
                best_key = key
                best_len = len(oids["device_type"])

    return dict(VENDOR_OID_DEFAULTS[best_key])


async def resolve_oids_for_device(device_type: str) -> dict:
    """Return the best-matching OID set for a device_type string.

    Order: DB custom entries  →  the device definition of the exact type
    →  built-in vendor map  →  _fallback.
    Cached per device_type for _OID_CACHE_TTL seconds (see _OID_CACHE).
    """

    from netcontrol import device_definitions

    await device_definitions.refresh_if_due()

    async def build() -> dict:
        return dict(await _resolve_oids_uncached(device_type))

    return dict(await _OID_CACHE.get_or_build(device_type or "", build))


# ═════════════════════════════════════════════════════════════════════════════
# 2.  INTERFACE TIME-SERIES  (rate calculation + historical storage)
# ═════════════════════════════════════════════════════════════════════════════


def _parse_db_time(value) -> datetime | None:
    """Parse a DB timestamp into an aware UTC datetime.

    ``polled_at``/``prev_polled_at`` are written by SQLite ``datetime('now')``
    as *naive* UTC strings. Parsing them yields a naive datetime; subtracting
    that from an aware ``datetime.now(UTC)`` raises ``TypeError`` — which the
    old broad ``except`` swallowed, leaving every interface rate NULL. Normalize
    to aware UTC so the arithmetic is well-defined on both stored and live
    timestamps.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError, TypeError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _counter_delta(prev: int, cur: int, *, bits: int | None = None, restarted: bool = False) -> int | None:
    """Width-aware delta between two monotonic SNMP counters.

    ``bits``: the counter's width when the caller knows it. A drop on a
    64-bit counter (``ifHCInOctets``) is always a reset: it would take years
    of line rate to wrap. A drop on a 32-bit counter is a wrap (``+2**32``).
    Unknown width (``None``): a wrap only when both samples fit in 32 bits.
    A reset (reboot / agent restart) leaves the interval unusable (``None``)
    rather than "corrected" into a fabricated multi-terabit spike.
    ``restarted``: the device's uptime showed a restart since the previous
    sample, so a drop on a 32-bit counter is a reset, not a wrap.
    """
    delta = cur - prev
    if delta >= 0:
        return delta
    if bits == 64 or restarted:
        return None
    if prev < 2**32 and cur < 2**32:
        return delta + 2**32
    return None


# Who wrote an ``interface_stats`` row's counters (``counter_source``). The
# monitoring poll reads the 64-bit counters; topology discovery reads them
# too, or the 32-bit ones on a device without them. A rate is taken only
# between two reads of the same source, so the writers never share a
# baseline (``upsert_interface_stats_batch`` starts a new one on a change).
POLL_COUNTER_SOURCE = "poll"
# The poll on a device without the 64-bit counters (no ifXTable octets):
# its 32-bit ifInOctets / ifOutOctets, wrap-aware.
POLL_32_COUNTER_SOURCE = "poll_32"
TOPOLOGY_HC_COUNTER_SOURCE = "topology_hc"
TOPOLOGY_32_COUNTER_SOURCE = "topology_32"
_COUNTER_SOURCE_BITS = {
    POLL_COUNTER_SOURCE: 64,
    POLL_32_COUNTER_SOURCE: 32,
    TOPOLOGY_HC_COUNTER_SOURCE: 64,
    TOPOLOGY_32_COUNTER_SOURCE: 32,
}


def poll_counter_source(iface: dict) -> str:
    """The ``counter_source`` of one polled interface's octets: the 64-bit
    counters, or the 32-bit ones when the poll fell back to them
    (``counter_bits`` 32 on the interface row)."""
    return POLL_32_COUNTER_SOURCE if iface.get("counter_bits") == 32 else POLL_COUNTER_SOURCE


def is_poll_counter_source(counter_source: str | None) -> bool:
    """Whether a stored row's counters are the monitoring poll's (either width)."""
    return counter_source in (POLL_COUNTER_SOURCE, POLL_32_COUNTER_SOURCE)


def counter_bits(counter_source: str | None) -> int | None:
    """The width of the octet counters a ``counter_source`` reads (None:
    a row written before the source was kept)."""
    return _COUNTER_SOURCE_BITS.get(counter_source or "")


def db_time_text(value: datetime) -> str:
    """A time as the ``polled_at`` text the database itself writes
    (``NOW()::text``: UTC, space separated, with the offset)."""
    return value.astimezone(UTC).isoformat(sep=" ")


def poll_read_time(res: dict) -> datetime:
    """When a poll result's counters were read (its ``read_at``, set as the
    walks return), or now for a result without one."""
    parsed = _parse_db_time(res.get("read_at"))
    return parsed if parsed is not None else datetime.now(UTC)


@dataclass
class InterfaceRates:
    """One poll's per-interface rates (``compute_interface_rates``).

    ``rates``: by ``if_index``, each of ``interface_rules.TRAFFIC_METRICS``
    (bits per second in and out, utilization percent) and
    ``interface_rules.ERROR_RATE_METRICS`` (errors and discards per second);
    None for a value not read (the first poll of an interface, a counter
    reset, speed 0 for utilization; an error rate also on the second poll,
    which has no previous interval). ``error_baselines``: by ``(if_index,
    counter metric)``, the error rate of the interval before (the spike
    check's baseline)."""

    rates: dict[int, dict[str, float | None]] = field(default_factory=dict)
    error_baselines: dict[tuple[int, str], float] = field(default_factory=dict)
    # When the counters were read: the poll's read time, stored as the
    # counters' ``polled_at`` so the next poll's interval is read to read.
    read_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Verification must be able to reject an interval spanning a fix or
    # a reused index. Keep references to the baselines already read.
    traffic_previous: dict[str, dict] = field(default_factory=dict)
    errors_previous: dict[str, dict] = field(default_factory=dict)


def _if_index(iface: dict, position: int) -> int:
    """An interface's index; its 1-based position when the poll gave none."""
    return iface.get("if_index") or (position + 1)


async def compute_interface_rates(
    host_id: int,
    if_details: list[dict],
    *,
    traffic: bool = True,
    errors: bool = True,
    read_at: datetime | None = None,
    restarted: bool = False,
) -> InterfaceRates:
    """The rates of one poll's interfaces against the previous counters
    (``interface_stats`` for the octets, ``interface_error_stats`` for the
    errors and discards), each table read once. Computed once per poll,
    before the alert rules run; ``store_interface_ts_from_poll`` and
    ``store_interface_error_metrics_from_poll`` store from it. ``traffic`` /
    ``errors``: compute only that part (a caller storing only one of them).
    ``read_at``: when the counters were read (``poll_read_time``); the
    interval runs from the previous read to it, not to when the result is
    processed. A counter the poll did not read (None) gives no rate.
    ``restarted``: the poll's uptime showed a restart since the previous poll;
    a counter that dropped is then a reset, never a 32-bit wrap."""
    now = read_at if read_at is not None else datetime.now(UTC)
    result = InterfaceRates(read_at=now)
    if not if_details:
        return result
    prev_traffic: dict[str, dict] = {}
    prev_errors: dict[str, dict] = {}
    if traffic:
        prev_traffic = {str(s["if_index"]): s for s in await db.get_interface_stats_for_host(host_id)}
    if errors:
        prev_errors = {str(s["if_index"]): s for s in await db.get_interface_error_stats_for_host(host_id)}
    result.traffic_previous = prev_traffic
    result.errors_previous = prev_errors

    for i, iface in enumerate(if_details):
        if_index = _if_index(iface, i)
        entry: dict[str, float | None] = result.rates.setdefault(if_index, {})
        if traffic:
            entry.update(_traffic_rates(iface, prev_traffic.get(str(if_index)), now, restarted=restarted))
        if errors:
            prev = prev_errors.get(str(if_index))
            for (field_name, metric_name), rate_metric in zip(
                db.INTERFACE_ERROR_COUNTERS, interface_rules.ERROR_RATE_METRICS, strict=True
            ):
                rate, baseline = _error_rate(iface.get(field_name), field_name, prev, now, restarted=restarted)
                entry[rate_metric] = rate
                if baseline is not None:
                    result.error_baselines[(if_index, metric_name)] = baseline
    return result


def interface_capacities(iface: dict) -> tuple[float, float]:
    """Inbound and outbound Mbps on the same basis as the utilization reading."""
    speed = iface.get("speed_mbps") or 0
    return iface.get("in_bandwidth_mbps") or speed, iface.get("out_bandwidth_mbps") or speed


def _traffic_rates(
    iface: dict, prev: dict | None, now: datetime, *, restarted: bool = False
) -> dict[str, float | None]:
    """Bits per second in and out and utilization of one interface against
    its previous ``interface_stats`` row. None when either counter was not
    read this poll, or the row is not this poll's kind (topology discovery's
    counters, the other counter width, or a row from before the source was
    kept): no shared baseline. Utilization is each direction's rate over its
    bandwidth (``in_bandwidth_mbps`` / ``out_bandwidth_mbps``, an operator's
    override, else the speed), the higher of the two."""
    in_rate_bps = None
    out_rate_bps = None
    utilization_pct = None
    in_capacity, out_capacity = interface_capacities(iface)
    cur_in = iface.get("in_octets")
    cur_out = iface.get("out_octets")
    source = poll_counter_source(iface)
    bits = counter_bits(source)
    usable = (
        prev is not None
        and cur_in is not None
        and cur_out is not None
        and prev.get("counter_source") == source
        and prev.get("in_octets") is not None
        and prev.get("out_octets") is not None
    )
    t_prev = _parse_db_time(prev.get("polled_at")) if usable and prev is not None else None
    if prev is not None and t_prev is not None and cur_in is not None and cur_out is not None:
        dt_sec = (now - t_prev).total_seconds()
        if dt_sec > 0:
            delta_in = _counter_delta(prev["in_octets"], cur_in, bits=bits, restarted=restarted)
            delta_out = _counter_delta(prev["out_octets"], cur_out, bits=bits, restarted=restarted)
            # A None delta means a counter reset this interval — skip it
            # rather than emit a fabricated spike.
            if delta_in is not None and delta_out is not None:
                in_rate_bps = (delta_in * 8) / dt_sec
                out_rate_bps = (delta_out * 8) / dt_sec
                if in_capacity > 0 and out_capacity > 0:
                    utilization_pct = max(
                        in_rate_bps / (in_capacity * 1_000_000), out_rate_bps / (out_capacity * 1_000_000)
                    )
                    utilization_pct = min(utilization_pct * 100, 100.0)
    return {
        interface_rules.IN_RATE_METRIC: in_rate_bps,
        interface_rules.OUT_RATE_METRIC: out_rate_bps,
        interface_rules.UTILIZATION_METRIC: utilization_pct,
    }


def _error_rate(
    counter_val: int | None, field_name: str, prev: dict | None, now: datetime, *, restarted: bool = False
) -> tuple[float | None, float | None]:
    """One error counter's rate per second against its previous
    ``interface_error_stats`` row, and the rate of the interval before it
    (None when either is not known, or the poll did not read the counter, or
    the previous row has no value of it). Each counter's width:
    ``db.INTERFACE_COUNTER_BITS`` (errors, discards, CRC 32-bit; packets
    64-bit)."""
    if counter_val is None:
        return None, None
    # A rate needs a previous sample that itself followed one.
    t_prev = _parse_db_time(prev.get("polled_at")) if prev is not None and prev.get("prev_polled_at") else None
    if prev is None or t_prev is None or prev.get(field_name) is None:
        return None, None
    bits = db.INTERFACE_COUNTER_BITS.get(field_name, 32)
    dt_sec = (now - t_prev).total_seconds()
    delta = _counter_delta(prev[field_name], counter_val, bits=bits, restarted=restarted)
    if dt_sec <= 0 or delta is None:
        return None, None
    rate = delta / dt_sec
    # The baseline: the interval between the two previous samples.
    prev_prev_val = prev.get(f"prev_{field_name}")
    if prev_prev_val is None:
        return rate, None
    prev_val = prev[field_name]
    t_pp = _parse_db_time(prev.get("prev_polled_at"))
    t_p = _parse_db_time(prev.get("polled_at"))
    prev_delta = _counter_delta(prev_prev_val, prev_val, bits=bits)
    pp_dt = (t_p - t_pp).total_seconds() if (t_pp and t_p) else 0
    if pp_dt > 0 and prev_delta is not None:
        return rate, prev_delta / pp_dt
    return rate, None


async def store_interface_ts_from_poll(
    host_id: int, if_details: list[dict], rates: InterfaceRates | None = None, *, backfill: bool = False
) -> int:
    """After a monitoring poll, store per-interface counters as time-series
    with their rates (``rates``: the poll's ``compute_interface_rates``,
    computed here when not given) and keep the counters in interface_stats
    for the next poll's rates. ``backfill``: a reading stored later than it
    was read (a remote poller's buffered result): the samples are timed at
    the read time, not now."""
    if not if_details:
        return 0
    if rates is None:
        rates = await compute_interface_rates(host_id, if_details, errors=False)

    rows: list[tuple] = []
    for i, iface in enumerate(if_details):
        if_index = _if_index(iface, i)
        entry = rates.rates.get(if_index, {})
        rows.append(
            (
                host_id,
                if_index,
                iface.get("name", ""),
                iface.get("speed_mbps", 0) or 0,
                # None: the poll did not read the counter (never stored as 0).
                iface.get("in_octets"),
                iface.get("out_octets"),
                entry.get(interface_rules.IN_RATE_METRIC),
                entry.get(interface_rules.OUT_RATE_METRIC),
                entry.get(interface_rules.UTILIZATION_METRIC),
            )
        )

    # Update interface_stats with current counters so the *next* poll
    # can calculate deltas, stamped with the time they were read. An
    # interface whose octets the poll did not read keeps its stored
    # counters and their time: the next read is measured against them.
    read_at = db_time_text(rates.read_at)
    stat_rows: list[tuple] = []
    for iface in if_details:
        stat_index = iface.get("if_index")
        if not stat_index or iface.get("in_octets") is None or iface.get("out_octets") is None:
            continue
        stat_rows.append(
            (
                host_id,
                stat_index,
                iface.get("name", ""),
                iface.get("speed_mbps", 0) or 0,
                iface["in_octets"],
                iface["out_octets"],
                read_at,
                poll_counter_source(iface),
            )
        )
    if stat_rows:
        await db.upsert_interface_stats_batch(stat_rows)

    return await db.create_interface_ts_batch(rows, sampled_at=read_at if backfill else None)


# ═════════════════════════════════════════════════════════════════════════════
# 2b. INTERFACE ERROR/DISCARD METRICS  (counter tracking + rate + spike detection)
# ═════════════════════════════════════════════════════════════════════════════

# Spike detection thresholds
_ERROR_SPIKE_FACTOR = 5.0  # current rate must be ≥5× baseline to trigger
_ERROR_MIN_RATE = 1.0  # minimum errors/sec to consider a spike (ignore noise)
_SPIKE_COOLDOWN_SECONDS = 900  # 15 min between duplicate events per interface+metric

# The counters a spike is detected on: errors, discards and CRC errors.
_SPIKE_METRICS = frozenset(metric for field, metric in db.INTERFACE_ERROR_COUNTERS if not field.endswith("_pkts"))

# In-memory cooldown tracker: (host_id, if_index, metric_name) → last event timestamp
_spike_cooldown: dict[tuple, float] = {}


async def store_interface_error_metrics_from_poll(
    host_id: int,
    if_details: list[dict],
    rates: InterfaceRates | None = None,
    *,
    backfill: bool = False,
) -> int:
    """Store interface error/discard rates as metric_samples and detect spikes.
    ``backfill``: timed at the read time, as ``store_interface_ts_from_poll``.

    Stores one ``<metric>_rate`` sample per counter and interface from the
    poll's rates (``rates``: its ``compute_interface_rates``, computed here
    when not given) and keeps the counters in interface_error_stats for the
    next poll. The raw counters themselves are not written as samples:
    the newest values live in interface_error_stats (which the error summary
    reads), and every chart, rollup and spike check works from the rates.
    Detects spikes by comparing current rate to recent baseline average.
    """
    if not if_details:
        return 0
    if rates is None:
        rates = await compute_interface_rates(host_id, if_details, traffic=False)

    metric_rows: list[tuple] = []
    error_stat_rows: list[tuple] = []

    for i, iface in enumerate(if_details):
        if_index = _if_index(iface, i)
        if_name = iface.get("name", "")
        labels = json.dumps({"if_index": if_index, "if_name": if_name})
        entry = rates.rates.get(if_index, {})

        for (_field, metric_name), rate_metric in zip(
            db.INTERFACE_ERROR_COUNTERS, interface_rules.ERROR_RATE_METRICS, strict=True
        ):
            rate = entry.get(rate_metric)
            if rate is None:
                continue
            # Store the rate as a separate metric
            metric_rows.append((host_id, rate_metric, labels, rate))

            # Spike detection: compare to baseline from previous intervals
            # (errors, discards and CRC; a packet count is no error).
            baseline_rate = rates.error_baselines.get((if_index, metric_name))
            if baseline_rate is None or metric_name not in _SPIKE_METRICS:
                continue
            if (
                rate >= _ERROR_MIN_RATE
                and baseline_rate >= 0
                and (baseline_rate == 0 or rate / max(baseline_rate, 0.001) >= _ERROR_SPIKE_FACTOR)
            ):
                cooldown_key = (host_id, if_index, metric_name)
                now_ts = datetime.now(UTC).timestamp()
                last_event = _spike_cooldown.get(cooldown_key, 0)
                if now_ts - last_event >= _SPIKE_COOLDOWN_SECONDS:
                    _spike_cooldown[cooldown_key] = now_ts
                    spike_factor = rate / max(baseline_rate, 0.001)
                    severity = "critical" if spike_factor >= 20 or rate >= 100 else "warning"
                    # Trigger root-cause correlation asynchronously
                    supervise_task(
                        asyncio.ensure_future(
                            _create_correlated_error_event(
                                host_id=host_id,
                                if_index=if_index,
                                if_name=if_name,
                                metric_name=metric_name,
                                current_rate=rate,
                                baseline_rate=baseline_rate,
                                spike_factor=spike_factor,
                                severity=severity,
                            )
                        ),
                        "metrics error-spike correlation",
                    )

        # A counter the poll did not read keeps the stored counters and their
        # time (the next read is measured against them), never a 0.
        # The added counters (CRC, broadcast, multicast) may be None: stored
        # as NULL, which gives no rate against them.
        if any(iface.get(field_name) is None for field_name in db.INTERFACE_CORE_ERROR_FIELDS):
            continue
        counters = [iface.get(field_name) for field_name, _metric in db.INTERFACE_ERROR_COUNTERS]
        error_stat_rows.append((if_index, if_name, *counters))

    if error_stat_rows:
        await db.upsert_interface_error_stats_batch(host_id, error_stat_rows, polled_at=db_time_text(rates.read_at))

    sampled_at = db_time_text(rates.read_at) if backfill else None
    stored = await db.create_metric_samples_batch(metric_rows, sampled_at=sampled_at) if metric_rows else 0
    return stored


async def _create_correlated_error_event(
    host_id: int,
    if_index: int,
    if_name: str,
    metric_name: str,
    current_rate: float,
    baseline_rate: float,
    spike_factor: float,
    severity: str,
) -> None:
    """Create an interface error event with root-cause correlation."""
    try:
        now = datetime.now(UTC)
        window_start = (now - timedelta(minutes=30)).isoformat()
        window_end = now.isoformat()

        # Gather correlated events within ±30 min window
        config_changes = await db.get_config_drift_events_in_range([host_id], window_start, window_end)
        deployments = await db.get_deployments_for_host_in_range(host_id, window_start, window_end)
        topology_changes = await db.get_topology_changes_in_range(host_id, window_start, window_end)
        syslog_events = await db.get_trap_syslog_events_in_range(host_id, window_start, window_end)

        # Classify root cause
        category, hint = _classify_root_cause(
            metric_name=metric_name,
            config_changes=config_changes,
            deployments=deployments,
            topology_changes=topology_changes,
            syslog_events=syslog_events,
            spike_factor=spike_factor,
        )

        correlation = {
            "config_changes": len(config_changes),
            "deployments": len(deployments),
            "topology_changes": len(topology_changes),
            "syslog_events": len(syslog_events),
            "window": {"start": window_start, "end": window_end},
        }

        await db.create_interface_error_event(
            host_id=host_id,
            if_index=if_index,
            if_name=if_name,
            event_type="spike",
            metric_name=metric_name,
            severity=severity,
            current_rate=round(current_rate, 4),
            baseline_rate=round(baseline_rate, 4),
            spike_factor=round(spike_factor, 2),
            root_cause_hint=hint,
            root_cause_category=category,
            correlation_details=json.dumps(correlation),
        )
        LOGGER.info(
            "interface_errors: spike detected host=%d if=%s metric=%s rate=%.2f/s baseline=%.2f/s (%.1f×) cause=%s",
            host_id,
            if_name,
            metric_name,
            current_rate,
            baseline_rate,
            spike_factor,
            category,
        )
    except Exception as exc:
        LOGGER.debug("interface_errors: correlation failed: %s", str(exc))


def _classify_root_cause(
    metric_name: str,
    config_changes: list[dict],
    deployments: list[dict],
    topology_changes: list[dict],
    syslog_events: list[dict],
    spike_factor: float,
) -> tuple[str, str]:
    """Heuristic root-cause classification.

    Returns (category, human-readable hint).
    Categories: config_change, deployment, topology, physical_layer,
                congestion, unknown.
    """
    # Priority 1: Recent config change or deployment
    if deployments:
        dep_names = [d.get("name", "unnamed") for d in deployments[:3]]
        return (
            "deployment",
            f"Deployment detected within 30 min: {', '.join(dep_names)}. "
            "Error spike may be caused by the deployed configuration change.",
        )

    if config_changes:
        drift_count = len(config_changes)
        return (
            "config_change",
            f"{drift_count} config change(s) detected within 30 min. "
            "Error spike correlates with configuration drift - review recent changes.",
        )

    # Priority 2: Topology change (link flap, STP change)
    if topology_changes:
        change_types = set(c.get("change_type", "") for c in topology_changes)
        return (
            "topology",
            f"Topology change(s) detected: {', '.join(change_types)}. "
            "Errors may be caused by link state transitions or reconvergence.",
        )

    # Priority 3: Syslog/trap events (e.g., link down, module reset)
    physical_keywords = {"link", "duplex", "speed", "sfp", "transceiver", "optic", "cable", "crc", "err-disabled"}
    if syslog_events:
        phys_events = [
            e for e in syslog_events if any(kw in (e.get("message", "") or "").lower() for kw in physical_keywords)
        ]
        if phys_events:
            return (
                "physical_layer",
                f"Physical layer syslog events detected ({len(phys_events)} events). "
                "Suspect cable, SFP/optic, or duplex mismatch issue.",
            )

    # Priority 4: Error type heuristics (no correlated events found)
    error_hints = {
        "if_in_errors": (
            "physical_layer",
            "Input errors (CRC, frame, runts) with no config change - "
            "suspect physical layer: check cable, SFP/optic, or duplex mismatch.",
        ),
        "if_out_errors": (
            "congestion",
            "Output errors with no config change - suspect interface congestion or speed/duplex mismatch.",
        ),
        "if_in_discards": (
            "congestion",
            "Input discards increasing - possible input queue overflow due to high traffic or slow CPU.",
        ),
        "if_out_discards": (
            "congestion",
            "Output discards increasing - suspect output queue congestion; check QoS policy and interface speed.",
        ),
    }

    if metric_name in error_hints:
        return error_hints[metric_name]

    return (
        "unknown",
        f"Error rate spike ({spike_factor:.1f}× baseline) with no correlated events. Manual investigation recommended.",
    )


# ═════════════════════════════════════════════════════════════════════════════
# 3.  METRIC SAMPLE EMITTER  (write poll results as flexible metrics)
# ═════════════════════════════════════════════════════════════════════════════


async def emit_metric_samples_from_poll(poll_result: dict, *, sampled_at: str | None = None) -> int:
    """Convert a monitoring poll result dict into metric_samples rows.
    ``sampled_at``: their time as text (``db_time_text`` of the poll's read
    time, for a result stored later than it was read); now when not given."""
    host_id = poll_result["host_id"]
    rows: list[tuple] = []

    if poll_result.get("cpu_percent") is not None:
        rows.append((host_id, "cpu_percent", "{}", poll_result["cpu_percent"]))
    if poll_result.get("memory_percent") is not None:
        rows.append((host_id, "memory_percent", "{}", poll_result["memory_percent"]))
    if poll_result.get("memory_used_mb") is not None:
        rows.append((host_id, "memory_used_mb", "{}", poll_result["memory_used_mb"]))
    if poll_result.get("memory_total_mb") is not None:
        rows.append((host_id, "memory_total_mb", "{}", poll_result["memory_total_mb"]))
    if poll_result.get("uptime_seconds") is not None:
        rows.append((host_id, "uptime_seconds", "{}", float(poll_result["uptime_seconds"])))
    if poll_result.get("response_time_ms") is not None:
        rows.append((host_id, "response_time_ms", "{}", poll_result["response_time_ms"]))
    if poll_result.get("packet_loss_pct") is not None:
        rows.append((host_id, "packet_loss_pct", "{}", poll_result["packet_loss_pct"]))

    rows.append((host_id, "if_up_count", "{}", float(poll_result.get("if_up_count", 0))))
    rows.append((host_id, "if_down_count", "{}", float(poll_result.get("if_down_count", 0))))
    rows.append((host_id, "vpn_tunnels_up", "{}", float(poll_result.get("vpn_tunnels_up", 0))))
    rows.append((host_id, "vpn_tunnels_down", "{}", float(poll_result.get("vpn_tunnels_down", 0))))
    rows.append((host_id, "route_count", "{}", float(poll_result.get("route_count", 0))))
    # The SNMP health checks (modules, power supplies, fans, temperature, BGP
    # peers, OSPF neighbors): items down, for each table the poll read.
    rows.extend(health_checks.metric_sample_rows(poll_result))
    # Each processor row of a device with several CPUs (label "cpu").
    rows.extend(cpu_memory.metric_sample_rows(poll_result))
    # Cisco IPsec tunnels read over SNMP: each peer's traffic rates (label "peer").
    rows.extend(ipsec_health.metric_sample_rows(poll_result))
    # QoS class statistics: each class's rates (labels if_name, direction,
    # policy, class, parent) and the whole-host drop metrics.
    rows.extend(qos_health.metric_sample_rows(poll_result))
    # IP SLA operations (rtt, jitter, loss, MOS) and temperature, voltage and
    # current sensors (labels index, name), and their whole-host rule metrics.
    rows.extend(measured_values.metric_sample_rows(poll_result))
    # A UPS: battery, runtime, load and the output / battery state codes.
    rows.extend(ups_metric_samples(host_id, poll_result.get("ups") or {}))
    # A Synology NAS: system and disk temperatures, volume use (labels disk,
    # volume) and the disks and storage items with a problem.
    rows.extend(synology_snmp.metric_samples(host_id, poll_result.get(synology_snmp.RESULT_KEY) or {}))
    rows.extend(cato_snmp.socket_metric_samples(host_id, poll_result.get(cato_snmp.RESULT_KEY) or {}))
    # An OPNsense firewall read over its API: disks, temperature, state table, load.
    rows.extend(firewall_metric_samples(host_id, poll_result.get("opnsense_health") or {}))
    # Custom OID profiles (netcontrol/custom_oids.py): each number read,
    # already named custom_<metric_name> (a counter as its rate per second),
    # a table row's labelled {"row": <row>}.
    from netcontrol import custom_oids  # noqa: PLC0415 - custom_oids imports this module

    rows.extend(custom_oids.sample_rows(host_id, poll_result))

    return await db.create_metric_samples_batch(rows, sampled_at=sampled_at)


# ═════════════════════════════════════════════════════════════════════════════
# 4.  DOWNSAMPLING ENGINE  (raw 48h → hourly 30d → daily 1yr)
# ═════════════════════════════════════════════════════════════════════════════

# Core metrics to downsample
_DOWNSAMPLE_METRICS = [
    "cpu_percent",
    cpu_memory.PER_CPU_METRIC,
    "memory_percent",
    "memory_used_mb",
    "memory_total_mb",
    "uptime_seconds",
    "response_time_ms",
    "packet_loss_pct",
    "if_up_count",
    "if_down_count",
    "vpn_tunnels_up",
    "vpn_tunnels_down",
    "route_count",
    # The raw error counters are no longer sampled (the rates below are); the
    # names stay so samples written before that change still roll up.
    "if_in_errors",
    "if_out_errors",
    "if_in_discards",
    "if_out_discards",
    "if_in_errors_rate",
    "if_out_errors_rate",
    "if_in_discards_rate",
    "if_out_discards_rate",
    # The added interface counters' rates (CRC, broadcast, multicast).
    *(f"{metric}_rate" for _field, metric in db.INTERFACE_ERROR_COUNTERS[4:]),
    *health_checks.METRICS,
    *ipsec_health.TRAFFIC_METRICS,
    *qos_health.CLASS_METRICS,
    *sorted(qos_health.METRICS),
    *measured_values.SERIES_METRICS,
    *UPS_METRICS,
    *FIREWALL_METRICS,
    *synology_snmp.METRICS,
    *cato_snmp.SERIES_METRICS,
]

# The metrics of custom OID profiles are this prefix and the profile's
# metric_name (netcontrol/custom_oids.py); every one of them is rolled up.
# No built-in metric starts with it.
CUSTOM_METRIC_PREFIX = "custom_"


# Raw retention of the two sample tables (run_retention_cleanup); the move
# of their pre-0144 history (netcontrol.sample_history) uses the same.
# Interface samples are kept the ``interface_detail_retention_days``
# monitoring setting (``interface_history.detail_retention_days``); this is
# its default, which outlasts the longest billing period (31 days) by a few
# days, so a month billed just after it ends still has its first samples.
RAW_SAMPLE_RETENTION_HOURS = 48
INTERFACE_TS_RETENTION_DAYS = state.INTERFACE_RETENTION_DEFAULTS["interface_detail_retention_days"]


async def _downsample_window(
    time_window: str,
    period_start: str,
    period_end: str,
    *,
    history_checked: bool = False,
) -> int:
    """Aggregate raw metric_samples into a rollup row for each host+metric+labels.

    The database aggregates the window in one statement (min, avg, max and
    an interpolated 95th percentile), so no raw sample reaches Python.

    A rollup row is written once and never revised, so a window that starts
    before migration 0144 swapped the table is deferred while its older
    rows are still being moved (``history_checked`` skips the check, for
    ``roll_up_windows_around``, which runs once they all are).
    """
    if not history_checked and not await history_complete("metric_samples", period_start):
        LOGGER.info(
            "metrics: %s rollup of %s deferred until the sample history move finishes", time_window, period_start
        )
        return 0
    return await db.rollup_metric_samples(
        _DOWNSAMPLE_METRICS, time_window, period_start, period_end, name_prefix=CUSTOM_METRIC_PREFIX
    )


async def roll_up_windows_around(swapped_at: str, now: datetime | None = None) -> int:
    """Roll up the hour and the day that contain ``swapped_at`` (the swap of
    migration 0144), the only windows ``_downsample_window`` deferred: later
    windows start after the swap, earlier ones ended before this process
    started. Called once the old rows are all moved; a window that has not
    ended yet is left to the hourly and daily rollups."""
    at = parse_time(swapped_at)
    if at is None:
        return 0
    now = now or datetime.now(UTC)
    hour = at.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    day = hour.replace(hour=0)
    created = 0
    for time_window, start, end in (
        ("hourly", hour, hour + timedelta(hours=1)),
        ("daily", day, day + timedelta(days=1)),
    ):
        if end <= now:
            created += await _downsample_window(
                time_window,
                start.strftime("%Y-%m-%d %H:%M:%S"),
                end.strftime("%Y-%m-%d %H:%M:%S"),
                history_checked=True,
            )
    return created


async def run_hourly_rollup() -> int:
    """Roll up the previous complete hour of raw samples."""
    now = datetime.now(UTC)
    period_end = now.replace(minute=0, second=0, microsecond=0)
    period_start = period_end - timedelta(hours=1)
    return await _downsample_window(
        "hourly",
        period_start.strftime("%Y-%m-%d %H:%M:%S"),
        period_end.strftime("%Y-%m-%d %H:%M:%S"),
    )


async def run_daily_rollup() -> int:
    """Roll up the previous complete day of hourly rollups
    (using raw samples as source for the daily aggregate)."""
    now = datetime.now(UTC)
    period_end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    period_start = period_end - timedelta(days=1)
    return await _downsample_window(
        "daily",
        period_start.strftime("%Y-%m-%d %H:%M:%S"),
        period_end.strftime("%Y-%m-%d %H:%M:%S"),
    )


# The interface rollup (``run_interface_rollup``): a bucket is rolled up once
# it ended this long ago (a poll's insert is stamped when it starts); each
# statement covers at most one step of raw rows; one pass works for at most
# the budget, pausing after each step that wrote rows.
INTERFACE_ROLLUP_GRACE_SECONDS = 300
INTERFACE_ROLLUP_STEP_SECONDS = 2 * 3600
INTERFACE_ROLLUP_BUDGET_SECONDS = 10.0
INTERFACE_ROLLUP_PAUSE_SECONDS = 0.2


def _edge_floor(at: float, width: int) -> float:
    return float((at // width) * width)


def _edge_ceil(at: float, width: int) -> float:
    return float(-((-at) // width) * width)


async def _interface_rollup_floor(now: float) -> float | None:
    """The earliest bucket start the interface rollup may write: the first
    edge inside the interface retention and, while the rows migration 0144
    left behind are still moving, the first edge at or after the swap (an
    older bucket may still gain rows, and a rollup row is never revised).
    ``None`` while the swap time is not known yet."""
    width = db.INTERFACE_ROLLUP_SECONDS
    floor = _edge_ceil(now - interface_history.detail_retention_days() * 86400, width)
    if await history_complete("interface_ts"):
        return floor
    swapped = await db.get_sample_move_swapped_at("interface_ts")
    if swapped is None:  # the move finished in between
        return floor
    at = parse_time(swapped)
    if at is None or at.timestamp() > now:
        return None
    return max(floor, _edge_ceil(at.timestamp(), width))


async def run_interface_rollup(*, budget_seconds: float = INTERFACE_ROLLUP_BUDGET_SECONDS) -> dict:
    """Extend the covered span of ``interface_ts_rollups``: first forward
    over the buckets that closed since the newest rollup, then backward
    over the stored history, newest first, down to the retention (or the
    0144 swap while that history is moving). Runs from the downsampling
    loop every minute, so the backfill after an upgrade proceeds in
    bounded steps and resumes after a restart from the stored coverage.
    Returns the rollup rows written and the span covered afterwards (epoch
    seconds)."""
    width = db.INTERFACE_ROLLUP_SECONDS
    deadline = time.monotonic() + budget_seconds
    coverage = await db.get_interface_rollup_coverage()
    now = float(coverage["now"] or time.time())
    floor = await _interface_rollup_floor(now)
    if floor is None:
        return {"written": 0, "covered_from": coverage["covered_from"], "covered_to": coverage["covered_to"]}
    cutoff = _edge_floor(now - INTERFACE_ROLLUP_GRACE_SECONDS, width)
    low, high = coverage["covered_from"], coverage["covered_to"]
    written = 0
    if low is None or high is None:
        # First pass: an empty span at the newest closed edge.
        low = high = max(cutoff, floor)
        await db.rollup_interface_ts(low, high)

    async def _step(start: float, end: float) -> None:
        nonlocal written
        rows = await db.rollup_interface_ts(start, end)
        written += rows
        if rows:
            await asyncio.sleep(INTERFACE_ROLLUP_PAUSE_SECONDS)

    while high < cutoff and time.monotonic() < deadline:
        end = min(high + INTERFACE_ROLLUP_STEP_SECONDS, cutoff)
        await _step(high, end)
        high = end
    while low > floor and time.monotonic() < deadline:
        # Jump over a stretch without samples: start the step at the
        # bucket of the newest sample below the span.
        newest = await db.newest_interface_ts_before(low, floor)
        begin = floor
        if newest is not None:
            begin = max(floor, _edge_floor(newest, width) + width - INTERFACE_ROLLUP_STEP_SECONDS)
        await _step(begin, low)
        low = begin
    return {"written": written, "covered_from": low, "covered_to": high}


def event_retention_days() -> int:
    """How many days received syslog messages and traps are kept: the
    monitoring setting ``event_retention_days``."""
    lowest, highest = state.EVENT_RETENTION_BOUNDS
    default: Any = state.MONITORING_DEFAULTS["event_retention_days"]
    value: Any = state.MONITORING_CONFIG.get("event_retention_days", default)
    try:
        return max(lowest, min(highest, int(value)))
    except TypeError, ValueError:
        return int(default)


async def run_retention_cleanup() -> dict:
    """Enforce tiered retention:  raw 48h, hourly 30d, daily 365d; interface
    samples (day partitions dropped), their 30-minute rollups and the
    hourly and daily interface tiers by the interface history settings
    (``netcontrol.interface_history``); received syslog messages and traps
    at ``event_retention_days``."""
    raw_deleted = await db.delete_old_metric_samples(hours=RAW_SAMPLE_RETENTION_HOURS)
    hourly_deleted = await db.delete_old_metric_rollups("hourly", 30)
    daily_deleted = await db.delete_old_metric_rollups("daily", 365)
    interface = await interface_history.run_retention()
    # The rollups keep as long as the raw rows, so the longest chart (30 d)
    # reads its whole range from them.
    ifts_rollups_deleted = await db.delete_old_interface_ts_rollups(interface_history.detail_retention_days())
    traps_deleted = await db.delete_old_trap_syslog_events(event_retention_days())
    error_events_deleted = await db.delete_old_interface_error_events(90)
    filterlog_deleted = await opnsense_filterlog.delete_old_evidence()
    return {
        "raw_samples_deleted": raw_deleted,
        "hourly_rollups_deleted": hourly_deleted,
        "daily_rollups_deleted": daily_deleted,
        **interface,
        "interface_ts_rollups_deleted": ifts_rollups_deleted,
        "trap_events_deleted": traps_deleted,
        "error_events_deleted": error_events_deleted,
        "filterlog_evidence_deleted": filterlog_deleted,
    }


# The claims of the downsampling loop's passes (``auth_settings`` rows
# ``run:<name>``): of the app servers that share the database, one runs each
# per period. Name -> seconds the claim holds.
DOWNSAMPLING_CLAIMS = {
    "metrics_hourly_rollup": 1800,
    "metrics_daily_rollup": 12 * 3600,
    "metrics_retention": schedule_wake.claim_gap(6 * 3600),
    "metrics_minute": schedule_wake.claim_gap(60, 10),
}


def new_downsampling_marks(now: datetime | None = None) -> dict[str, datetime]:
    """A downsampling loop's own marks at its start: the hour, day and
    cleanup it counts as done."""
    now = now or datetime.now(UTC)
    return {
        "hourly": now.replace(minute=0, second=0, microsecond=0),
        "daily": now.replace(hour=0, minute=0, second=0, microsecond=0),
        "cleanup": now,
    }


async def _downsampling_claimed(name: str) -> bool:
    """Whether this server runs the downsampling pass ``name`` now
    (``db.claim_scheduled_run`` for ``DOWNSAMPLING_CLAIMS[name]``)."""
    return await db.claim_scheduled_run(name, DOWNSAMPLING_CLAIMS[name])


async def downsampling_pass(now: datetime, marks: dict[str, datetime]) -> list[str]:
    """One minute of the downsampling loop: the hourly rollup when an hour
    closed, the daily one when a day did, retention every 6 hours (``marks``
    moves on either way), then the interface rollups and the alert
    timeouts. Each claims its period in the database, so servers that
    share it run each once. Returns the passes this server ran."""
    ran: list[str] = []

    # Hourly rollup
    current_hour = now.replace(minute=0, second=0, microsecond=0)
    if current_hour > marks["hourly"]:
        marks["hourly"] = current_hour
        if await _downsampling_claimed("metrics_hourly_rollup"):
            created = await run_hourly_rollup()
            LOGGER.info("metrics: hourly rollup created %d aggregates", created)
            ran.append("hourly")

    # Daily rollup
    current_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if current_day > marks["daily"]:
        marks["daily"] = current_day
        if await _downsampling_claimed("metrics_daily_rollup"):
            created = await run_daily_rollup()
            LOGGER.info("metrics: daily rollup created %d aggregates", created)
            ran.append("daily")

    # Retention cleanup every 6 hours
    if (now - marks["cleanup"]).total_seconds() >= 6 * 3600:
        marks["cleanup"] = now
        if await _downsampling_claimed("metrics_retention"):
            result = await run_retention_cleanup()
            LOGGER.info("metrics: retention cleanup: %s", result)
            ran.append("retention")

    if not await _downsampling_claimed("metrics_minute"):
        return ran
    ran.append("minute")
    await _downsampling_minute()
    return ran


async def _downsampling_minute() -> None:
    """The every-minute part of the downsampling loop, each step guarded."""
    # Interface rollups: closed buckets, then the backfill. Its own
    # guard: a failure here must not stop the passes below.
    try:
        result = await run_interface_rollup()
        if result["written"]:
            LOGGER.info("metrics: interface rollup wrote %d rows", result["written"])
    except Exception as exc:
        LOGGER.warning("metrics: interface rollup failed: %s", type(exc).__name__)

    # Interface history: the day partitions ahead, then the hourly and
    # daily tiers. Each its own guard, as the rollup above.
    try:
        created = await interface_history.maintain_partitions()
        if created:
            LOGGER.info("metrics: created %d interface sample partitions", created)
    except Exception as exc:
        LOGGER.warning("metrics: interface partition upkeep failed: %s", type(exc).__name__)
    try:
        tiers = await interface_history.run_tier_rollup()
        if any(tiers.values()):
            LOGGER.info("metrics: interface tier rollup wrote %s", tiers)
    except Exception as exc:
        LOGGER.warning("metrics: interface tier rollup failed: %s", type(exc).__name__)

    # Syslog alerts that time out (a flapping link quiet again).
    # Its own guard: a failure here must not delay the rollups.
    try:
        resolved = await syslog_rules.resolve_expired_alerts()
        if resolved:
            LOGGER.info("metrics: auto-resolved %d syslog alerts", resolved)
    except Exception as exc:
        LOGGER.warning("metrics: syslog alert auto-resolve failed: %s", redact_value(str(exc)))
    try:
        resolved = await trap_rules.resolve_expired_alerts()
        if resolved:
            LOGGER.info("metrics: auto-resolved %d trap alerts", resolved)
    except Exception as exc:
        LOGGER.warning("metrics: trap alert auto-resolve failed: %s", redact_value(str(exc)))

    # Security event (IDS) alerts whose signature went quiet.
    try:
        from netcontrol.routes.security_events import resolve_quiet_alerts

        resolved = await resolve_quiet_alerts()
        if resolved:
            LOGGER.info("metrics: auto-resolved %d security event alerts", resolved)
    except Exception as exc:
        LOGGER.warning("metrics: security event alert auto-resolve failed: %s", type(exc).__name__)

    # Flapping alerts of collected entities that went quiet with no collection.
    try:
        from netcontrol.routes.topology_availability import evaluate_flapping

        await evaluate_flapping()
    except Exception as exc:
        LOGGER.warning("metrics: flapping check failed: %s", type(exc).__name__)

    # Alerts of what a rule marks as not monitored (one can start to match with no collection).
    try:
        from netcontrol.routes.topology_availability import close_not_monitored

        await close_not_monitored()
    except Exception as exc:
        LOGGER.warning("metrics: closing not monitored alerts failed: %s", type(exc).__name__)


async def _downsampling_loop() -> None:
    """Background loop: hourly rollup every hour, daily rollup once per day,
    retention cleanup every 6 hours (``downsampling_pass`` every minute)."""
    marks = new_downsampling_marks()
    while True:
        try:
            await asyncio.sleep(60)  # check every minute
            await downsampling_pass(datetime.now(UTC), marks)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("metrics: downsampling loop error: %s", redact_value(str(exc)))
            await asyncio.sleep(300)


# ═════════════════════════════════════════════════════════════════════════════
# 5.  SNMP TRAP / SYSLOG UDP RECEIVER
# ═════════════════════════════════════════════════════════════════════════════


# Runs of >=6 printable ASCII chars in a trap PDU - the readable candidates
# the old byte-by-byte Python scan extracted, as a single compiled regex.
_PRINTABLE_RUN = re.compile(rb"[ -~]{6,}")


class _ReceiverStats:
    """Counters of one receiver (UDP, or a syslog TCP / TLS listener) since
    it last started. Updated on the message hot path, so only plain
    attribute writes. ``deferred`` and ``decode_dropped`` are the trap
    receiver's datagrams decoded off the event loop and dropped at a full
    decode backlog (``_TRAP_DECODE_BUDGET_SECONDS``)."""

    __slots__ = ("received", "errors", "last_message_at", "started_at", "deferred", "decode_dropped")

    def __init__(self) -> None:
        self.reset(0.0)

    def reset(self, started_at: float) -> None:
        self.received = 0
        self.errors = 0
        self.last_message_at = 0.0
        self.started_at = started_at
        self.deferred = 0
        self.decode_dropped = 0


_RECEIVER_STATS: dict[str, _ReceiverStats] = {"trap": _ReceiverStats(), "syslog": _ReceiverStats()}


class _TrapSyslogProtocol(asyncio.DatagramProtocol):
    """Async UDP listener for SNMP traps and syslog (ports from
    state.EVENT_RECEIVER_CONFIG; 10162 and 1514 by default). A datagram
    whose source the listener allowlist refuses, or over its per-source
    rate limit (``netcontrol.listener_sources``), is counted there and
    dropped before it is parsed or counted as received."""

    def __init__(self, event_type: str):
        self.event_type = event_type
        self._stats = _RECEIVER_STATS[event_type]
        self._guard = listener_sources.guard(event_type)

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple):
        # An IPv6 source in one form; an IPv4-mapped one as its IPv4 address.
        source_ip = listener_sources.canonical_address(addr[0])
        if not self._guard.admit(source_ip):
            return
        stats = self._stats
        stats.received += 1
        stats.last_message_at = time.time()
        try:
            if self.event_type == "trap":
                self._handle_trap(data, source_ip, addr)
            else:
                self._handle_syslog(data, source_ip)
        except Exception as exc:
            stats.errors += 1
            LOGGER.debug("metrics: %s parse error from %s: %s", self.event_type, source_ip, exc)

    def _acknowledge_inform(self, response: bytes, addr: tuple) -> None:
        """Send the Response an SNMPv2c InformRequest's sender waits for
        (``snmp_inform_response``), to the address and port it came from.
        Called by the batch writer, after it compared the inform's community
        with the source host's (``_answer_held_inform``)."""
        transport = getattr(self, "transport", None)
        if transport is not None:
            transport.sendto(response, addr)

    def _handle_trap(self, data: bytes, source_ip: str, addr: tuple | None = None):
        # Only the stored prefix is hexed (raw_data is capped at 2000 chars =
        # 1000 bytes anyway).
        raw_hex = data[:1000].hex()
        # An SNMPv3 datagram needs the source host's keys: only its header is
        # read here, and it is queued whole for the batch writer's keyed
        # decode (``_screen_traps``) when the source is an inventory host.
        v3_header = parse_snmpv3_header(data)
        if v3_header is not None:
            if not self._handle_v3_confirmed(data, source_ip, raw_hex, v3_header, addr):
                self._queue_v3_trap(data, source_ip, raw_hex, v3_header)
            return
        # A v1 / v2c trap (or v2c inform) is decoded, named from the trap
        # registry (netcontrol.snmp_traps) and queued with its decoded form:
        # the batch writer checks its community against the source host's
        # and runs the trap rules on it, or, for an APC UPS trap
        # (PowerNet-MIB, stored with its name and severity), the APC
        # handler. Nothing that needs the database runs outside the bounded
        # queue: an inform's Response is built here and waits in the queue
        # with it, sent by the writer once the community is the host's.
        if len(_trap_event_buffer) >= _TRAP_EVENT_BUFFER_MAX:
            # Its event would be dropped at the full buffer: not decoded
            # (nor an inform answered, so its sender sends it again).
            _note_event_dropped("trap")
            return
        if not _trap_decode_inline():
            self._defer_trap(data, source_ip, raw_hex, addr)
            return
        started = _trap_decode_clock()
        response = None
        try:
            trap = decode_snmp_trap(data)
            if trap is not None and trap.get("pdu") == "inform" and addr is not None:
                response = snmp_inform_response(data)
        finally:
            _TRAP_DECODE_BUDGET.spent += _trap_decode_clock() - started
        _queue_decoded_trap(data, source_ip, raw_hex, trap, _held_ack(response, addr, self))

    def _defer_trap(self, data: bytes, source_ip: str, raw_hex: str, addr: tuple | None) -> None:
        """Put a v1 / v2c datagram over the decode budget in the decode
        backlog, for the decode process (``_trap_decode_loop``); dropped and
        counted when the backlog is full."""
        global _trap_decode_backlog_bytes, _trap_decode_task
        stats = self._stats
        if (
            len(_trap_decode_backlog) >= _TRAP_DECODE_BACKLOG_MAX
            or _trap_decode_backlog_bytes + len(data) > _TRAP_DECODE_BACKLOG_MAX_BYTES
        ):
            stats.decode_dropped += 1
            _TRAP_DECODE_LOG.note(dropped=1)
            return
        _trap_decode_backlog.append((bytes(data), source_ip, raw_hex, addr, self))
        _trap_decode_backlog_bytes += len(data)
        stats.deferred += 1
        _TRAP_DECODE_LOG.note(deferred=1)
        if _trap_decode_task is None or _trap_decode_task.done():
            _trap_decode_task = asyncio.ensure_future(_trap_decode_loop())

    def _handle_v3_confirmed(
        self, data: bytes, source_ip: str, raw_hex: str, header: V3Header, addr: tuple | None
    ) -> bool:
        """An SNMPv3 message with the reportable flag (an inform) from an
        inventory host while the receiver's SNMPv3 engine is started
        (``snmpv3_engine.LOCAL``): True when handled here. One for another
        engine ID (a discovery probe) is answered at once with the
        unknown-engine-ID Report (keyless, ``engine_discovery_report``) and
        not stored; one for the local engine is queued whole, with the
        address to answer, for the batch writer's keyed decode
        (``_decode_v3_row``), within ``_V3_PENDING_MAX``. Anything else
        (no engine, not reportable, not an inventory source, the pending
        limit reached) is False: stored undecoded as before."""
        global _v3_pending, _replies_waiting
        engine = snmpv3_engine.LOCAL
        if engine is None or not header.reportable or addr is None:
            return False
        if listener_sources.inventory_host_id(source_ip) is None:
            return False
        if header.engine_id != engine.engine_id:
            report = engine_discovery_report(data, engine)
            if report is None:
                # Not a probe to answer (a trap sent with the reportable
                # flag set, a reply too large): the trap path takes it.
                return False
            _send_reply(report, addr)
            return True
        if _v3_pending >= _V3_PENDING_MAX:
            return False
        _v3_pending += 1
        _replies_waiting += 1
        oid, message = _undecoded_trap_fields(data, source_ip)
        _queue_trap_syslog_event(
            source_ip, "trap", "", "info", oid, message, raw_hex, PendingV3Trap(bytes(data), header, tuple(addr))
        )
        return True

    def _queue_v3_trap(self, data: bytes, source_ip: str, raw_hex: str, header: V3Header) -> None:
        """Queue an SNMPv3 datagram: stored as an undecoded trap unless the
        batch writer decodes it. Its bytes ride along (``PendingV3Trap``)
        only from an inventory source and while fewer than
        ``_V3_PENDING_MAX`` wait in the buffer, so a flood holds at most
        that many datagrams; a source admitted by an extra network or the
        ``any`` policy has no SNMPv3 user to check them with."""
        global _v3_pending
        oid, message = _undecoded_trap_fields(data, source_ip)
        pending = None
        if listener_sources.inventory_host_id(source_ip) is not None and _v3_pending < _V3_PENDING_MAX:
            pending = PendingV3Trap(bytes(data), header)
            _v3_pending += 1
        _queue_trap_syslog_event(source_ip, "trap", "", "info", oid, message, raw_hex, pending)

    def _handle_syslog(self, data: bytes, source_ip: str):
        handle_syslog_message(data, source_ip)


def _undecoded_trap_fields(data: bytes, source_ip: str) -> tuple[str, str]:
    """``(oid, message)`` an undecoded trap is stored with: its size and the
    last printable run that looks like an OID."""
    message = f"SNMP trap from {source_ip} ({len(data)} bytes)"
    oid = ""
    # Last printable run that looks like an OID wins (matches the old scan)
    for m in _PRINTABLE_RUN.finditer(data):
        candidate = m.group().decode("ascii")
        if "." in candidate:
            oid = candidate
    return oid, message


def _queue_decoded_trap(data: bytes, source_ip: str, raw_hex: str, trap: dict | None, ack: tuple | None = None) -> None:
    """Queue a v1 / v2c datagram with its decoded form (``decode_snmp_trap``,
    None when it did not decode), decoded inline or by the decode process.
    ``ack`` (``_held_ack``) is the Response of an inform: it is queued with
    the inform (``HeldInform``), within ``_HELD_INFORMS_MAX``; past that the
    inform is dropped like one at a full buffer, so its sender sends it
    again."""
    global _held_informs, _replies_waiting
    if ack is not None and trap is not None:
        if _held_informs >= _HELD_INFORMS_MAX or len(_trap_event_buffer) >= _TRAP_EVENT_BUFFER_MAX:
            _note_event_dropped("trap")
            return
        trap = HeldInform(trap)
        trap.ack = ack
        _held_informs += 1
        _replies_waiting += 1
    apc_trap = parse_apc_trap(trap)
    if apc_trap is not None:
        _queue_trap_syslog_event(
            source_ip, "trap", "", apc_trap.severity, apc_trap.trap_oid, apc_trap.message, raw_hex, trap
        )
        return
    if trap is not None:
        severity, oid, message = trap_event_fields(trap)
        _queue_trap_syslog_event(source_ip, "trap", "", severity, oid, message, raw_hex, trap)
        return
    # Not decodable (malformed): stored with its size and the last
    # readable run that looks like an OID.
    oid, message = _undecoded_trap_fields(data, source_ip)
    _queue_trap_syslog_event(source_ip, "trap", "", "info", oid, message, raw_hex, trap)


def trap_event_fields(trap: dict) -> tuple[str, str, str]:
    """``(severity, oid, message)`` a decoded trap is stored with (a dict of
    ``decode_snmp_trap``'s shape, from any decoder): named by the trap
    registry, its severity set by the trap rules (``trap_rules.event_fields``)."""
    return trap_rules.event_fields(name_trap(trap))


# RFC 5424 numeric severities → Plexus taxonomy. 0-2 (Emergency/Alert/
# Critical) are critical; 3-4 (Error/Warning) map to warning so routine
# device "error" syslogs don't flood the critical tier; 5-7 (Notice/Info/
# Debug) are info.
_SYSLOG_SEVERITY = {
    0: "critical",
    1: "critical",
    2: "critical",
    3: "warning",
    4: "warning",
    5: "info",
    6: "info",
    7: "info",
}


def ingest_relayed_event(kind: str, data: bytes, source_ip: str) -> None:
    """A syslog message or SNMP trap a remote poller received over UDP at
    its site and relayed (docs/remote-pollers.md): counted and handled as
    one this server's UDP receiver took from ``source_ip`` (the caller
    checked that the source is one of the poller's hosts). An inform is not
    answered from here: the poller answers nothing either, so its sender
    sends it again."""
    stats = _RECEIVER_STATS[kind]
    stats.received += 1
    stats.last_message_at = time.time()
    try:
        if kind == "trap":
            _TrapSyslogProtocol("trap")._handle_trap(data, source_ip, None)
        else:
            handle_syslog_message(data, source_ip)
    except Exception as exc:
        stats.errors += 1
        LOGGER.debug("metrics: relayed %s parse error from %s: %s", kind, source_ip, exc)


def handle_syslog_message(data: bytes, source_ip: str, transport: str = "udp") -> None:
    """Parse one syslog message (a UDP datagram, or a TCP / TLS frame from
    ``netcontrol.syslog_stream``) and queue it, with the ``transport`` it
    arrived over, for the batch writer."""
    try:
        text = data.decode("utf-8", errors="replace").strip()
    except Exception:
        text = data.hex()[:2000]

    # Parse RFC 3164 / RFC 5424 priority
    facility = ""
    severity = "info"
    message = text
    if text.startswith("<") and ">" in text[:6]:
        try:
            pri_end = text.index(">")
            pri = int(text[1:pri_end])
            facility = str((pri >> 3) & 0x1F)
            severity = _SYSLOG_SEVERITY.get(pri & 0x07, "info")
            message = text[pri_end + 1 :].strip()
        except (ValueError, IndexError) as exc:
            LOGGER.debug("metrics: syslog priority parse failed from %s: %s", source_ip, exc)

    _queue_trap_syslog_event(source_ip, "syslog", facility, severity, "", message, text[:2000], None, transport)


# ── Buffered trap/syslog persistence ─────────────────────────────────────────
#
# The old path did a host lookup plus a single-row INSERT+commit per
# datagram - two writer-lock round-trips per syslog line, so a device log
# storm on port 514 stalled the whole app. Events buffer in memory (bounded,
# drop-newest with a counter) and a single writer flushes them in batches,
# resolving source IPs through a short-lived cache. Traps and syslog have a
# buffer and drop count each: a syslog flood never drops a link-down trap.

_TRAP_EVENT_FLUSH_SECONDS = 1.0
_TRAP_EVENT_BUFFER_MAX = 10000
_SYSLOG_EVENT_BUFFER_MAX = 10000
_HOST_IP_CACHE_TTL_SECONDS = 300.0

_HOST_IP_CACHE_MAX = 4096
# A batch holds up to both buffers' events: the writer yields to
# the event loop every this many (syslog_rules._RESTORE_YIELD_EVERY, the
# restore replay's step), and hands the rule engines this many at a time.
_TRAP_EVENT_YIELD_EVERY = 1000

# (source_ip, event_type, facility, severity, oid, message, raw_data, trap,
# transport): ``trap`` is the decoded v1 / v2c trap (``decode_snmp_trap``),
# an SNMPv3 datagram waiting for the batch writer's keyed decode
# (``PendingV3Trap``), or None for syslog and for a trap that could not be
# decoded; ``transport`` is ``udp``, ``tcp`` or ``tls``. Traps queue in
# _trap_event_buffer, syslog messages in _syslog_event_buffer (same row shape).
_trap_event_buffer: list[tuple] = []
_syslog_event_buffer: list[tuple] = []
# SNMPv3 datagrams held in the buffer (``PendingV3Trap``): at most
# _V3_PENDING_MAX (16 KiB each); reset when the writer takes the buffer.
_V3_PENDING_MAX = 1000
_v3_pending = 0
# Of those, the informs waiting for their Response, and the SNMPv2c informs
# whose Response waits in the buffer (the writer flushes early).
_replies_waiting = 0
# SNMPv2c informs held in the buffer with their Response (``HeldInform``),
# at most _HELD_INFORMS_MAX: a Response is about the size of its inform.
_HELD_INFORMS_MAX = 1000
_held_informs = 0
# The SNMPv3 timeliness / replay state of the trap receiver (RFC 3414
# 3.2.7 b), per (source, engine ID): loaded when the trap receiver starts
# and written back at most once a minute and at shutdown (snmpv3_engine).
_V3_REPLAY_GUARD = ReplayGuard()
_trap_events_dropped = 0
_syslog_events_dropped = 0
# Never reset (the writer resets the two above each flush): shown in the
# receiver settings as events dropped since Plexus started, per kind.
_trap_events_dropped_total = 0
_syslog_events_dropped_total = 0
_trap_event_writer_task: asyncio.Task | None = None


def _host_ip_entry_expired(_ip: str, entry: tuple[int | None, float], now: float) -> bool:
    return entry[1] <= now


# source_ip -> (host_id or None, expiry). Bounded: forged sources cannot grow it.
_host_ip_cache: BoundedDict = BoundedDict(_HOST_IP_CACHE_MAX, _host_ip_entry_expired, clock=time.monotonic)


class HeldInform(dict):
    """A decoded SNMPv2c inform (the dict of ``decode_snmp_trap``) queued
    with its Response: ``ack`` is ``(Response, address, protocol)``. The
    Response is sent by the batch writer, and only when the inform's
    community is the one stored for its source host, or when the source is
    no inventory host and there is none to compare (``_screen_traps``). An
    inform with another community gets no answer: its sender learns
    nothing, and does not take the dropped inform for a delivered one."""

    __slots__ = ("ack",)
    ack: tuple


def _held_ack(response: bytes | None, addr: tuple | None, protocol: Any) -> tuple | None:
    """The ``ack`` of a ``HeldInform``, or None without a Response to send."""
    if response is None or addr is None:
        return None
    return (response, tuple(addr), protocol)


def _answer_held_inform(trap: Any) -> None:
    """Send the Response a queued SNMPv2c inform waits for, if it holds one."""
    if not isinstance(trap, HeldInform):
        return
    response, addr, protocol = trap.ack
    try:
        protocol._acknowledge_inform(response, addr)
    except Exception as exc:  # noqa: BLE001 - a failed answer is the sender's retry
        LOGGER.debug("metrics: inform Response to %s not sent: %s", addr[0], type(exc).__name__)


def _queue_trap_syslog_event(
    source_ip,
    event_type,
    facility,
    severity,
    oid,
    message,
    raw_data,
    trap: dict | PendingV3Trap | None = None,
    transport: str = "udp",
) -> None:
    global _trap_event_writer_task
    kind = "syslog" if event_type == "syslog" else "trap"
    buffer, limit = (
        (_syslog_event_buffer, _SYSLOG_EVENT_BUFFER_MAX)
        if kind == "syslog"
        else (_trap_event_buffer, _TRAP_EVENT_BUFFER_MAX)
    )
    if len(buffer) >= limit:
        _note_event_dropped(kind)
        return
    buffer.append((source_ip, event_type, facility, severity, oid, message[:2000], raw_data[:2000], trap, transport))
    if _trap_event_writer_task is None or _trap_event_writer_task.done():
        _trap_event_writer_task = asyncio.ensure_future(_trap_event_writer_loop())


def _note_event_dropped(kind: str) -> None:
    """Count an event dropped at its full buffer, ``kind`` ``trap`` or
    ``syslog`` (logged at the next flush)."""
    global _trap_events_dropped, _trap_events_dropped_total
    global _syslog_events_dropped, _syslog_events_dropped_total
    if kind == "syslog":
        _syslog_events_dropped += 1
        _syslog_events_dropped_total += 1
    else:
        _trap_events_dropped += 1
        _trap_events_dropped_total += 1


# ── Trap decode budget ───────────────────────────────────────────────────────
#
# pysnmp's BER decode of a v1 / v2c trap costs about 0.9 ms of the event loop
# for 5 varbinds and 4 ms for 30, an inform about 2.5 times that (its
# Response decodes and encodes it again): a burst of 1,000 traps a second
# held the loop. A thread does not help (the decode holds the GIL). Within a
# budget of loop time per window a datagram is decoded inline as before;
# past it, and until the backlog this starts is
# empty (so events keep their arrival order), datagrams wait in a bounded
# backlog and are decoded in batches by a worker process
# (``executors.run_in_process("trap_decode")``, started on first use). An
# inform's Response is built with the decode and sent by the batch writer
# (``HeldInform``). A datagram that does not
# fit in the backlog is dropped and counted (``decode_dropped``).

# 20% of the loop: about 200 small traps a second decoded inline, far above
# the usual rate of a network's traps, and 80% of the loop left for the API
# and the pollers during a burst.
_TRAP_DECODE_BUDGET_SECONDS = 0.2
_TRAP_DECODE_WINDOW_SECONDS = 1.0
# About two seconds of what the decode process gets through (some 1,000
# small traps a second), so a burst is absorbed rather than dropped ...
_TRAP_DECODE_BACKLOG_MAX = 2000
# ... and no more bytes than the flow collector's decode queue holds (a UDP
# datagram reaches 64 KB).
_TRAP_DECODE_BACKLOG_MAX_BYTES = 16 * 1024 * 1024
# Datagrams per hand-off to the decode process: the pickling round trip is
# paid per batch, and a batch is back in about 0.1 s.
_TRAP_DECODE_BATCH_MAX = 100
# Results of a batch are named and queued on the loop (about 0.1 ms each),
# yielding to it every this many.
_TRAP_DECODE_YIELD_EVERY = 20
# After the decode process fails (it died, or cannot start: a launcher whose
# main module a spawned process cannot import again), the backlog is decoded
# on the loop, one trap at a time, for this long before the process is tried
# again: starting one costs the loop a thread hand-off and the host a process.
_TRAP_DECODE_RETRY_SECONDS = 60.0
# The clock the budget is measured with; replaced in tests.
_trap_decode_clock: Any = time.perf_counter


class _DecodeBudget:
    """Loop time spent on inline decodes in the current window."""

    __slots__ = ("window_start", "spent")

    def __init__(self) -> None:
        self.window_start = float("-inf")
        self.spent = 0.0


class _DecodeLog:
    """One warning per ``listener_sources.DROP_LOG_INTERVAL_SECONDS`` with
    the datagrams deferred and dropped since the last one."""

    __slots__ = ("deferred", "dropped", "logged_at")

    def __init__(self) -> None:
        self.deferred = 0
        self.dropped = 0
        self.logged_at = float("-inf")

    def note(self, deferred: int = 0, dropped: int = 0) -> None:
        self.deferred += deferred
        self.dropped += dropped
        now = time.monotonic()
        if now - self.logged_at < listener_sources.DROP_LOG_INTERVAL_SECONDS:
            return
        LOGGER.warning(
            "metrics: SNMP trap receiver over its decode budget - %d trap(s) decoded off the event loop, "
            "%d dropped at a full decode backlog since the last report",
            self.deferred,
            self.dropped,
        )
        self.deferred = 0
        self.dropped = 0
        self.logged_at = now


_TRAP_DECODE_BUDGET = _DecodeBudget()
_TRAP_DECODE_LOG = _DecodeLog()
# (datagram, source_ip, raw_hex, reply address, receiving protocol), in
# arrival order; bounded by _TRAP_DECODE_BACKLOG_MAX and _MAX_BYTES.
_trap_decode_backlog: deque[tuple[bytes, str, str, tuple | None, _TrapSyslogProtocol]] = deque()
_trap_decode_backlog_bytes = 0
# Datagrams taken from the backlog whose decode has not been queued yet.
_trap_decode_in_flight = 0
_trap_decode_task: asyncio.Task | None = None
_trap_decode_failed_at = float("-inf")


def _trap_decode_inline() -> bool:
    """Whether the next v1 / v2c datagram is decoded on the loop: nothing
    waits in the decode backlog and the window's budget is not spent."""
    if _trap_decode_backlog or _trap_decode_in_flight:
        return False
    budget = _TRAP_DECODE_BUDGET
    now = _trap_decode_clock()
    if now - budget.window_start >= _TRAP_DECODE_WINDOW_SECONDS:
        budget.window_start = now
        budget.spent = 0.0
    return budget.spent < _TRAP_DECODE_BUDGET_SECONDS


async def _decode_off_loop(datagrams: list[bytes]) -> list[tuple[dict | None, bytes | None]]:
    """``decode_trap_batch`` in the decode process; replaced in tests."""
    return await executors.run_in_process("trap_decode", decode_trap_batch, datagrams)


async def _decode_on_loop(datagrams: list[bytes]) -> list[tuple[dict | None, bytes | None]]:
    """``decode_trap_batch`` on the loop, one datagram at a time with a yield
    between them: the fallback when the decode process fails."""
    out: list[tuple[dict | None, bytes | None]] = []
    for data in datagrams:
        out.extend(decode_trap_batch([data]))
        await asyncio.sleep(0)
    return out


async def _trap_decode_loop() -> None:
    """Hand the decode backlog to the decode process a batch at a time and
    queue each result as an inline decode would be (an inform with its
    Response), until the backlog is empty."""
    global _trap_decode_backlog_bytes, _trap_decode_in_flight, _trap_decode_failed_at
    while _trap_decode_backlog:
        batch = [_trap_decode_backlog.popleft() for _ in range(min(_TRAP_DECODE_BATCH_MAX, len(_trap_decode_backlog)))]
        _trap_decode_backlog_bytes -= sum(len(entry[0]) for entry in batch)
        _trap_decode_in_flight = len(batch)
        try:
            datagrams = [entry[0] for entry in batch]
            if time.monotonic() - _trap_decode_failed_at < _TRAP_DECODE_RETRY_SECONDS:
                results = await _decode_on_loop(datagrams)
            else:
                try:
                    results = await _decode_off_loop(datagrams)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the traps are still decoded, on the loop
                    _trap_decode_failed_at = time.monotonic()
                    LOGGER.warning(
                        "metrics: trap decode process failed (%s); decoding traps on the event loop for %d s",
                        type(exc).__name__,
                        int(_TRAP_DECODE_RETRY_SECONDS),
                    )
                    results = await _decode_on_loop(datagrams)
            for n, ((data, source_ip, raw_hex, addr, protocol), (trap, response)) in enumerate(
                zip(batch, results, strict=True), 1
            ):
                if n % _TRAP_DECODE_YIELD_EVERY == 0:
                    await asyncio.sleep(0)
                try:
                    _queue_decoded_trap(data, source_ip, raw_hex, trap, _held_ack(response, addr, protocol))
                except Exception as exc:  # noqa: BLE001 - as datagram_received: one trap must not stop the rest
                    protocol._stats.errors += 1
                    LOGGER.debug("metrics: trap parse error from %s: %s", source_ip, exc)
        finally:
            _trap_decode_in_flight = 0


def _stop_trap_decode() -> None:
    """Stop the deferred decode (the trap receiver stopped): the backlog is
    dropped and counted, the decode task cancelled and the decode process
    closed."""
    global _trap_decode_backlog_bytes, _trap_decode_in_flight, _trap_decode_task, _trap_decode_failed_at
    if _trap_decode_backlog:
        _RECEIVER_STATS["trap"].decode_dropped += len(_trap_decode_backlog)
        _trap_decode_backlog.clear()
    _trap_decode_backlog_bytes = 0
    _trap_decode_in_flight = 0
    _trap_decode_failed_at = float("-inf")
    task, _trap_decode_task = _trap_decode_task, None
    if task is not None and not task.done():
        task.cancel()
    executors.shutdown_process_pool("trap_decode")


async def _resolve_host_id_cached(source_ip: str) -> int | None:
    # The listener allowlist's inventory map (primary IPs win over interface
    # IPs, lowest host id between interface IPs, as find_host_by_ip) is
    # reloaded on every host change and at most a minute apart, fresher than
    # this cache's entries: a source in it needs no database query. It is
    # keyed in canonical form, so it also matches an IPv6 host address
    # stored in another spelling than the socket's.
    host_id = listener_sources.inventory_host_id(source_ip)
    if host_id is not None:
        return host_id
    now = time.monotonic()
    cached = _host_ip_cache.get(source_ip)
    if cached is not None and cached[1] > now:
        return cached[0]
    host_id = None
    try:
        # A device often sends from an interface other than its primary
        # address: recorded interface IPs match too.
        host = await db.find_host_by_ip(source_ip, include_aliases=True)
        if host:
            host_id = host["id"]
    except Exception as exc:
        LOGGER.debug("metrics: host lookup failed for %s: %s", source_ip, exc)
    # Bounded (BoundedDict): a scanner spraying forged sources cannot grow it.
    _host_ip_cache[source_ip] = (host_id, now + _HOST_IP_CACHE_TTL_SECONDS)
    return host_id


def _take_trap_event_batch() -> list[tuple]:
    """Everything queued, traps first, both buffers emptied (each overflow
    count logged)."""
    global _trap_events_dropped, _syslog_events_dropped, _v3_pending, _replies_waiting, _held_informs
    batch = _trap_event_buffer + _syslog_event_buffer
    _trap_event_buffer.clear()
    _syslog_event_buffer.clear()
    _v3_pending = 0
    _replies_waiting = 0
    _held_informs = 0
    if _trap_events_dropped:
        LOGGER.warning("metrics: trap buffer overflow - dropped %d traps", _trap_events_dropped)
        _trap_events_dropped = 0
    if _syslog_events_dropped:
        LOGGER.warning("metrics: syslog buffer overflow - dropped %d messages", _syslog_events_dropped)
        _syslog_events_dropped = 0
    return batch


# An inform waits for its Response: while one is queued the writer
# looks every _TRAP_EVENT_REPLY_SECONDS instead of once a second.
_TRAP_EVENT_REPLY_SECONDS = 0.1


async def _trap_event_writer_loop() -> None:
    while True:
        waited = 0.0
        while waited < _TRAP_EVENT_FLUSH_SECONDS:
            await asyncio.sleep(_TRAP_EVENT_REPLY_SECONDS)
            waited += _TRAP_EVENT_REPLY_SECONDS
            if _replies_waiting:
                break
        if not _trap_event_buffer and not _syslog_event_buffer:
            continue
        await _flush_trap_syslog_batch(_take_trap_event_batch())
        await snmpv3_engine.persist_replay(_V3_REPLAY_GUARD)


async def flush_v3_state() -> int:
    """Write the SNMPv3 replay record now (shutdown): only the process
    whose trap receiver listens holds one. Returns the rows written."""
    if snmpv3_engine.LOCAL is None:
        return 0
    return await snmpv3_engine.persist_replay(_V3_REPLAY_GUARD, force=True)


def _trap_believed(trap: dict, host: dict, v3_authenticated: bool = False) -> bool:
    """Whether a decoded trap from inventory ``host`` may be acted on: a v1
    / v2c trap carries the host's stored community; an SNMPv3 trap was
    authenticated by the batch writer with the host's SNMPv3 user
    (``v3_authenticated``, never read from the trap itself)."""
    if trap.get("version") == "v3":
        return v3_authenticated
    return trap_community_matches(trap, host)


_V3_DROP = "drop"
# An inform outside the local engine's time window that was answered with
# the usmStatsNotInTimeWindows Report: the sender's time synchronization
# (RFC 3414 section 4), neither stored nor counted as a refusal.
_V3_HANDSHAKE = "handshake"


async def _decode_v3_row(
    row: tuple, pending: PendingV3Trap, host: dict, credentials: dict[int, Any]
) -> tuple | str | None:
    """The keyed decode of one queued SNMPv3 datagram from inventory
    ``host`` (``snmpv3_traps``): the row with the decoded trap, named, in
    its trap slot; ``_V3_DROP`` when the message is refused (not from the
    host's SNMPv3 user as configured, a replay, outside the time window);
    None to store it as an undecoded trap (a discovery probe, another PDU).
    The host's credentials are resolved once per batch.

    An inform for the local engine (``reply_to`` set) is decoded on the
    authoritative path (``decode_snmpv3_inform``) and its answer (the
    Response, or a Report) sent to ``reply_to``; one answered with the
    time-window Report is ``_V3_HANDSHAKE``."""
    host_id = int(host["id"])
    if host_id not in credentials:
        try:
            credentials[host_id] = await resolve_trap_v3_credentials(host)
        except Exception as exc:  # noqa: BLE001 - a bad stored config is "no SNMPv3 user"
            LOGGER.debug("metrics: SNMPv3 credentials of host %s not resolved: %s", host_id, exc)
            credentials[host_id] = None
    engine = snmpv3_engine.LOCAL
    if pending.reply_to is not None and engine is not None and pending.header.engine_id == engine.engine_id:
        result = decode_snmpv3_inform(
            pending.data, credentials[host_id], engine, snmpv3_engine.INFORM_REPLAY_GUARD, row[0]
        )
        if result.reply is not None:
            _send_reply(result.reply, pending.reply_to)
        if result.failure is V3Failure.NOT_IN_TIME_WINDOW and result.reply is not None:
            return _V3_HANDSHAKE
    else:
        result = decode_snmpv3_trap(pending.data, credentials[host_id], _V3_REPLAY_GUARD, row[0])
    if result.trap is None:
        LOGGER.debug("metrics: SNMPv3 message from %s not decoded: %s", row[0], result.failure)
        return _V3_DROP if result.failure in SNMPV3_REFUSED else None
    apc_trap = parse_apc_trap(result.trap)
    if apc_trap is not None:
        severity, oid, message = apc_trap.severity, apc_trap.trap_oid, apc_trap.message
    else:
        severity, oid, message = trap_event_fields(result.trap)
    return (row[0], "trap", "", severity, oid, message[:2000], row[6], result.trap, row[8])


async def _screen_traps(
    batch: list[tuple], host_ids: dict[str, int | None]
) -> tuple[list[tuple], list[tuple], list[tuple]]:
    """The batch without the decoded (v1 / v2c) traps whose source is an
    inventory host but whose community is not that host's (each counted as
    a ``community`` drop of the trap listener), the APC traps to act on
    (``(source_ip, ApcTrap, authenticated host id or None)``) and the other
    traps for the trap rules (``(host_id, trap)``), from inventory sources
    only. A trap from a source admitted only by an extra network or the
    ``any`` policy has no host whose community could be checked: it is
    stored, never acted on. An undecodable trap (malformed) is stored and
    never acted on. An SNMPv2c inform that is kept is answered here
    (``HeldInform``); one dropped for its community is not.

    An SNMPv3 datagram (``PendingV3Trap``) from an inventory host is
    decoded here with that host's SNMPv3 poll user (``_decode_v3_row``):
    decoded, it is stored named and acted on like a believed v1 / v2c trap;
    refused, it is dropped and counted as a ``v3`` drop; anything else (a
    discovery probe, another PDU) is stored undecoded. An inform for the
    local engine is answered there too, and one that only resynchronized
    its sender's clock is neither stored nor counted. One from any other
    source is stored undecoded, never decoded."""
    trap_host_ids = sorted(
        {hid for row in batch if row[1] == "trap" and row[7] is not None and (hid := host_ids.get(row[0])) is not None}
    )
    hosts = {int(h["id"]): h for h in await db.get_hosts_by_ids(trap_host_ids)} if trap_host_ids else {}
    guard = listener_sources.guard("trap")
    credentials: dict[int, Any] = {}
    kept: list[tuple] = []
    apc: list[tuple] = []
    believed: list[tuple] = []
    for n, row in enumerate(batch, 1):
        if n % _TRAP_EVENT_YIELD_EVERY == 0:
            await asyncio.sleep(0)
        trap = row[7]
        if row[1] == "trap" and isinstance(trap, PendingV3Trap):
            host_id = host_ids.get(row[0])
            host = hosts.get(int(host_id)) if host_id is not None else None
            decoded = await _decode_v3_row(row, trap, host, credentials) if host is not None else None
            if decoded == _V3_DROP:
                guard.note_drop("v3", row[0])
                continue
            if decoded == _V3_HANDSHAKE:
                continue
            if not isinstance(decoded, tuple) or host is None or not _trap_believed(decoded[7], host, True):
                kept.append((*row[:7], None, *row[8:]))
                continue
            row, trap = decoded, decoded[7]
            apc_trap = parse_apc_trap(trap)
            if apc_trap is not None:
                apc.append((row[0], apc_trap, int(host["id"])))
            else:
                believed.append((int(host["id"]), trap))
        elif row[1] == "trap" and trap is not None:
            host_id = host_ids.get(row[0])
            if host_id is not None:
                host = hosts.get(int(host_id))
                if host is None or not _trap_believed(trap, host):
                    guard.note_drop("community", row[0])
                    continue
                apc_trap = parse_apc_trap(trap)
                if apc_trap is not None:
                    apc.append((row[0], apc_trap, None))
                else:
                    believed.append((int(host_id), trap))
            _answer_held_inform(trap)
        kept.append(row)
    return kept, apc, believed


async def _flush_trap_syslog_batch(batch: list[tuple]) -> None:
    """Store a batch of queued events (``_trap_event_buffer`` rows), then
    run the syslog rules on it, act on its APC traps and run the trap rules
    on its other believed traps, one after another: the work a datagram
    causes stays inside the bounded queue."""
    rows: list[tuple] = []
    apc: list[tuple] = []
    believed: list[tuple] = []
    try:
        host_ids = {ip: await _resolve_host_id_cached(ip) for ip in {row[0] for row in batch}}
        batch, apc, believed = await _screen_traps(batch, host_ids)
        rows = [
            (source_ip, host_ids.get(source_ip), event_type, facility, severity, oid, message, raw_data, transport)
            for (source_ip, event_type, facility, severity, oid, message, raw_data, _trap, transport) in batch
        ]
        # OPNsense firewall log lines are summed per rule, never stored
        # raw nor run through the syslog rules.
        rows = opnsense_filterlog.divert(rows)
        await db.create_trap_syslog_events_batch(rows)
    except Exception as exc:
        LOGGER.warning("metrics: trap/syslog batch write failed, dropping %d events: %s", len(batch), exc)
    await _evaluate_syslog_rules(rows)
    for n, (source_ip, apc_trap, authenticated_host_id) in enumerate(apc, 1):
        if n % _TRAP_EVENT_YIELD_EVERY == 0:
            await asyncio.sleep(0)
        try:
            if authenticated_host_id is None:
                await handle_apc_trap(source_ip, apc_trap)
            else:
                # SNMPv3: authenticated with that host's user, no community.
                await handle_apc_trap(source_ip, apc_trap, authenticated_host_id=authenticated_host_id)
        except Exception as exc:  # noqa: BLE001 - one trap must not stop the writer
            LOGGER.warning("metrics: handling an APC trap from %s failed: %s", source_ip, exc)
    await _evaluate_trap_rules(believed)


async def _evaluate_trap_rules(believed: list[tuple]) -> None:
    """Hand the believed traps of inventory hosts (``(host_id, trap)``, the
    trap a dict of ``decode_snmp_trap``'s shape) to the trap rule engine
    (``netcontrol.trap_rules``: alerts, re-poll and config-change triggers).
    A rule error is logged: it never touches the stored events."""
    async for chunk in _chunks(believed):
        try:
            await trap_rules.process_trap_batch([(host_id, name_trap(trap)) for host_id, trap in chunk])
        except Exception as exc:  # noqa: BLE001 - a rule failure must not stop the writer
            LOGGER.warning("metrics: trap rule evaluation failed for %d traps: %s", len(chunk), exc)


async def _chunks(rows: list) -> AsyncIterator[list]:
    """``rows`` in slices of ``_TRAP_EVENT_YIELD_EVERY``, yielding to the
    event loop between slices: the rule engines run each slice in one
    synchronous pass, and a full batch of them would stall every request
    and poller sharing the loop. The engines keep their counters between
    calls, so slices evaluate as the whole batch would, in order."""
    for start in range(0, len(rows), _TRAP_EVENT_YIELD_EVERY):
        if start:
            await asyncio.sleep(0)
        yield rows[start : start + _TRAP_EVENT_YIELD_EVERY]


async def _evaluate_syslog_rules(rows: list[tuple]) -> None:
    """Hand the syslog messages of inventory hosts in a flushed batch to the
    syslog rule engine (alerts, config-change and re-poll triggers), and
    every syslog message, with its source address, to the OPNsense
    re-collection trigger (a firewall need not be an inventory host). A
    rule or trigger error is logged: it never touches the stored events.

    Rows are ``(source_ip, host_id, event_type, facility, severity, oid,
    message, raw_data[, transport])`` (no transport: ``udp``). With the
    ``syslog_udp_actions`` switch off, a message that arrived over UDP,
    whose source address can be forged, is stored only: it reaches no rule
    and no trigger."""
    if not syslog_rules.receiver_flag("syslog_udp_actions"):
        rows = [row for row in rows if len(row) > 8 and row[8] != "udp"]
    syslog_rows = [(row[1], row[6]) for row in rows if row[2] == "syslog" and row[1] is not None]
    async for chunk in _chunks(syslog_rows):
        try:
            await syslog_rules.process_syslog_batch(chunk)
        except Exception as exc:
            LOGGER.warning("metrics: syslog rule evaluation failed for %d events: %s", len(chunk), exc)
    recollect_rows = [(row[0], row[1], row[6]) for row in rows if row[2] == "syslog"]
    async for chunk in _chunks(recollect_rows):
        try:
            await syslog_rules.process_recollect_batch(chunk)
        except Exception as exc:
            LOGGER.warning("metrics: syslog re-collect trigger failed for %d events: %s", len(chunk), exc)


# ── Receiver lifecycle ──────────────────────────────────────────────────────
#
# Settings (ports, on/off, rule-engine switches) live in
# state.EVENT_RECEIVER_CONFIG, persisted in auth_settings("event_receivers")
# and applied at startup and by PUT /api/admin/metrics/receivers/config.
# The default ports are unprivileged because the container runs as a
# non-root user; publish host 162 -> 10162 and 514 -> 1514 to use the
# standard ports.

# Listen on every interface: devices send from anywhere. Tests rebind it to
# loopback.
_RECEIVER_BIND_HOST = "0.0.0.0"  # nosec B104 - trap/syslog listener must accept devices on any interface
_RECEIVER_LABELS = {"trap": "SNMP trap", "syslog": "syslog"}
_receiver_transports: dict[str, asyncio.DatagramTransport | None] = {"trap": None, "syslog": None}
_receiver_ports: dict[str, int] = {"trap": 0, "syslog": 0}
# The receivers that also listen on IPv6, on a second socket (IPV6_V6ONLY,
# so the IPv4 socket above is unchanged) on the same port: the IPv6
# wildcard when the IPv4 bind host is the IPv4 wildcard, ::1 for loopback
# (tests), none for any other bind host. A host without IPv6 logs the
# failed bind and keeps listening on IPv4. The syslog UDP receiver is
# IPv4 only.
_IPV6_RECEIVERS: tuple[str, ...] = ("trap",)
_IPV6_BIND_HOSTS = {"0.0.0.0": "::", "127.0.0.1": "::1"}  # nosec B104 - see _RECEIVER_BIND_HOST
_receiver_transports6: dict[str, asyncio.DatagramTransport | None] = {"trap": None, "syslog": None}


def _send_reply(data: bytes, addr: tuple) -> None:
    """Send an SNMP answer (a v3 Response or Report) to ``addr`` from the
    trap receiver's socket of its address family; nothing when that socket
    is closed."""
    transport = _receiver_transports6["trap"] if len(addr) == 4 else _receiver_transports["trap"]
    if transport is None:
        return
    try:
        transport.sendto(data, addr)
    except Exception as exc:  # noqa: BLE001 - a failed answer is the sender's retry
        LOGGER.debug("metrics: SNMP answer to %s not sent: %s", addr[0], type(exc).__name__)


def _stream_handler(transport: str) -> syslog_stream.Handler:
    def handle(data: bytes, source_ip: str) -> None:
        handle_syslog_message(data, source_ip, transport)

    return handle


# Syslog over TCP and TLS (netcontrol.syslog_stream), each with its own
# counters; every message goes through handle_syslog_message as UDP does.
_STREAM_LISTENERS: dict[str, syslog_stream.StreamListener] = {
    transport: syslog_stream.StreamListener(transport, _stream_handler(transport), _ReceiverStats())
    for transport in syslog_stream.TRANSPORTS
}


def _udp_running(kind: str) -> bool:
    return _receiver_transports.get(kind) is not None


def receiver_running(kind: str) -> bool:
    """Whether the ``kind`` receiver listens; ``syslog``: on UDP, TCP or TLS."""
    if kind == "syslog" and any(listener.running for listener in _STREAM_LISTENERS.values()):
        return True
    return _udp_running(kind)


async def _start_receiver(kind: str, port: int) -> bool:
    """Bind one UDP receiver. True when it is (already) listening. A failed
    bind is logged and returns False; it never raises."""
    if _receiver_transports[kind] is not None:
        return True
    label = _RECEIVER_LABELS[kind]
    try:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _TrapSyslogProtocol(kind),
            local_addr=(_RECEIVER_BIND_HOST, port),
        )
    except Exception as exc:
        LOGGER.warning("metrics: failed to start %s receiver on UDP port %d: %s", label, port, exc)
        return False
    _receiver_transports[kind] = transport
    _receiver_ports[kind] = port
    _RECEIVER_STATS[kind].reset(time.time())
    if kind in _IPV6_RECEIVERS:
        await _start_receiver6(kind, int(transport.get_extra_info("sockname")[1]))
    # The source allowlist needs the inventory addresses from the first datagram.
    await listener_sources.refresh_inventory()
    if kind == "trap":
        # Only the process that bound the port gets here: it alone counts
        # an engine boot and holds the SNMPv3 replay record.
        await snmpv3_engine.start()
        await snmpv3_engine.restore_replay(_V3_REPLAY_GUARD)
    LOGGER.info("metrics: %s receiver started on UDP port %d", label, port)
    return True


async def _start_receiver6(kind: str, port: int) -> bool:
    """Bind the IPv6 socket of a receiver in ``_IPV6_RECEIVERS`` on
    ``port`` (see ``_IPV6_BIND_HOSTS``). True when it listens; a failed
    bind is logged and returns False."""
    _close_receiver6(kind)
    host = _IPV6_BIND_HOSTS.get(_RECEIVER_BIND_HOST)
    if host is None or not socket.has_ipv6:
        return False
    sock = None
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
        sock.setblocking(False)
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: _TrapSyslogProtocol(kind), sock=sock
        )
    except Exception as exc:  # noqa: BLE001 - IPv4 keeps listening
        if sock is not None:
            sock.close()
        LOGGER.warning("metrics: %s receiver not listening on IPv6 UDP port %d: %s", _RECEIVER_LABELS[kind], port, exc)
        return False
    _receiver_transports6[kind] = transport
    LOGGER.info("metrics: %s receiver listening on IPv6 UDP port %d", _RECEIVER_LABELS[kind], port)
    return True


def _close_receiver6(kind: str) -> None:
    transport = _receiver_transports6.get(kind)
    _receiver_transports6[kind] = None
    if transport is not None:
        try:
            transport.close()
        except RuntimeError:
            pass  # its event loop is already closed


def _stop_receiver(kind: str) -> bool:
    """Close one UDP receiver. True when it was running."""
    transport = _receiver_transports[kind]
    if transport is None:
        return False
    transport.close()
    _close_receiver6(kind)
    if kind == "trap":
        _stop_trap_decode()
    _receiver_transports[kind] = None
    _receiver_ports[kind] = 0
    LOGGER.info("metrics: %s receiver stopped", _RECEIVER_LABELS[kind])
    return True


async def start_trap_receiver(port: int = 10162) -> bool:
    """Start the SNMP trap UDP listener (10162 by default: unprivileged)."""
    return await _start_receiver("trap", port)


async def start_syslog_receiver(port: int = 1514) -> bool:
    """Start the syslog UDP listener (1514 by default: unprivileged)."""
    return await _start_receiver("syslog", port)


def stop_trap_receiver() -> bool:
    return _stop_receiver("trap")


def stop_syslog_receiver() -> bool:
    return _stop_receiver("syslog")


async def stop_telemetry_receiver() -> bool:
    """Stop the streaming telemetry receiver (shutdown). True when it was running."""
    return await telemetry_receiver.RECEIVER.stop()


def stop_receivers() -> None:
    _stop_receiver("trap")
    _stop_receiver("syslog")
    for listener in _STREAM_LISTENERS.values():
        listener.stop()


async def _apply_stream_listeners(cfg: dict) -> None:
    """Reconcile the TCP and TLS syslog listeners: each is started, stopped
    or rebound only when its own on/off or port, or (TLS) the stored
    certificate, client CA or client certificate mode, differs from what is
    running. A TLS listener without a usable certificate is logged, keeps
    the reason in its ``error`` and stays stopped. With
    ``syslog_tls_match_client_cert`` the TLS listener checks that each
    client certificate names the inventory host at its source address."""
    require_client_cert = bool(cfg.get("syslog_tls_require_client_cert"))
    match_client_cert = require_client_cert and bool(cfg.get("syslog_tls_match_client_cert"))
    for transport, listener in _STREAM_LISTENERS.items():
        enabled = bool(cfg.get(f"syslog_{transport}_enabled"))
        port = int(cfg.get(f"syslog_{transport}_port") or 0)
        key = syslog_tls.material_key(require_client_cert, match_client_cert) if transport == "tls" else ""
        if listener.running and (not enabled or listener.port != port or listener.config_key != key):
            listener.stop()
        if not enabled:
            listener.error = ""
            continue
        if listener.running:
            continue
        context = None
        peer_check = None
        if transport == "tls":
            try:
                context = syslog_tls.server_context(require_client_cert)
            except syslog_tls.TlsMaterialError as exc:
                listener.error = str(exc)
                LOGGER.warning("metrics: syslog TLS receiver not started: %s", exc)
                continue
            if match_client_cert:
                peer_check = _client_cert_names_host
        await listener.start(_RECEIVER_BIND_HOST, port, context, key, peer_check)


def _client_cert_names_host(source_ip: str, peercert: dict | None) -> str:
    """The syslog TLS peer check: "" when the client certificate names the
    sender (a SAN IP equal to ``source_ip``, or a SAN DNS name or common
    name matching the hostname of the inventory host at it), else why not."""
    return syslog_tls.peer_mismatch(peercert, source_ip, listener_sources.inventory_hostname(source_ip))


async def apply_event_receiver_config(new_cfg: dict) -> dict:
    """Make state.EVENT_RECEIVER_CONFIG ``new_cfg`` (already sanitized) and
    reconcile the listeners: a receiver is started, stopped or rebound only
    when its own on/off or port differs from what is running. Returns the
    config snapshot."""
    state.EVENT_RECEIVER_CONFIG.update(new_cfg)
    cfg = state.EVENT_RECEIVER_CONFIG
    for kind in ("syslog", "trap"):
        enabled = bool(cfg.get(f"{kind}_enabled"))
        port = int(cfg.get(f"{kind}_port") or 0)
        running = _udp_running(kind)
        if running and (not enabled or _receiver_ports[kind] != port):
            _stop_receiver(kind)
            running = False
        if enabled and not running:
            await _start_receiver(kind, port)
    await _apply_stream_listeners(cfg)
    await telemetry_receiver.apply_config(cfg)
    return event_receiver_snapshot()


def _epoch_iso(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat() if value else ""


def event_receiver_snapshot() -> dict:
    """The persisted receiver config plus the live listener state and the
    counters since each receiver last started."""
    snapshot = dict(state.EVENT_RECEIVER_CONFIG)
    for kind in ("syslog", "trap"):
        stats = _RECEIVER_STATS[kind]
        running = _udp_running(kind)
        snapshot[f"{kind}_running"] = running
        snapshot[f"{kind}_listening_port"] = _receiver_ports[kind] if running else None
        snapshot[f"{kind}_received"] = stats.received
        snapshot[f"{kind}_errors"] = stats.errors
        snapshot[f"{kind}_last_message_at"] = _epoch_iso(stats.last_message_at)
        snapshot[f"{kind}_started_at"] = _epoch_iso(stats.started_at)
        # Refused by the listener allowlist / rate limit (and, for traps, a
        # wrong community or an SNMPv3 trap failing its USM checks) since
        # Plexus started.
        drops = listener_sources.guard(kind).stats()
        snapshot[f"{kind}_dropped_source"] = drops["dropped_source"]
        snapshot[f"{kind}_dropped_rate"] = drops["dropped_rate"]
        if kind == "trap":
            snapshot["trap_dropped_community"] = drops["dropped_community"]
            snapshot["trap_dropped_v3"] = drops["dropped_v3"]
            snapshot["trap_ipv6_listening"] = running and _receiver_transports6["trap"] is not None
            # Since the receiver started: v1 / v2c traps over the loop's
            # decode budget, decoded by the decode process, and those
            # dropped at its full backlog; and those waiting now.
            snapshot["trap_deferred"] = stats.deferred
            snapshot["trap_decode_dropped"] = stats.decode_dropped
            snapshot["trap_decode_backlog"] = len(_trap_decode_backlog)
            # The receiver's own SNMPv3 engine (informs) and its counters.
            snapshot.update(snmpv3_engine.snapshot())
    # The TCP and TLS syslog listeners share the syslog drop counters above.
    for transport, listener in _STREAM_LISTENERS.items():
        prefix = f"syslog_{transport}"
        stats = listener.stats
        snapshot[f"{prefix}_running"] = listener.running
        snapshot[f"{prefix}_listening_port"] = listener.port if listener.running else None
        snapshot[f"{prefix}_received"] = stats.received
        snapshot[f"{prefix}_errors"] = stats.errors
        snapshot[f"{prefix}_last_message_at"] = _epoch_iso(stats.last_message_at)
        snapshot[f"{prefix}_started_at"] = _epoch_iso(stats.started_at)
        snapshot[f"{prefix}_connections"] = listener.connections
        snapshot[f"{prefix}_connections_refused"] = listener.refused
        if transport == "tls":
            # Closed because the client certificate did not name the host.
            snapshot[f"{prefix}_connections_cert_refused"] = listener.cert_refused
        snapshot[f"{prefix}_error"] = listener.error
    # Streaming telemetry (netcontrol.telemetry_receiver): its own counters.
    snapshot.update(telemetry_receiver.RECEIVER.snapshot())
    snapshot["source_policy"] = listener_sources.CONFIG.get("policy")
    # Each kind has its own buffer and drop count; the plain keys are both.
    snapshot["trap_events_dropped"] = _trap_events_dropped_total
    snapshot["syslog_events_dropped"] = _syslog_events_dropped_total
    snapshot["trap_events_pending"] = len(_trap_event_buffer)
    snapshot["syslog_events_pending"] = len(_syslog_event_buffer)
    snapshot["events_dropped"] = _trap_events_dropped_total + _syslog_events_dropped_total
    snapshot["events_pending"] = len(_trap_event_buffer) + len(_syslog_event_buffer)
    # OPNsense firewall log lines, summed per rule since Plexus started.
    snapshot.update(opnsense_filterlog.receiver_stats())
    return snapshot


# ═════════════════════════════════════════════════════════════════════════════
# 6.  API ROUTES
# ═════════════════════════════════════════════════════════════════════════════

# ── Metrics Query API ────────────────────────────────────────────────────────


async def _confine_hosts(request: Request, host_ids: list[int] | None) -> list[int] | None:
    """The host filter of a metrics query for the caller: unchanged for an
    unrestricted caller; for a scoped one, "all hosts" (``None`` or empty)
    becomes the hosts it may read and an explicit list keeps only those
    (``[-1]``, no host, when nothing is left: the readers treat an empty
    list as all)."""
    allowed = await readable_host_ids(request)
    if allowed is None:
        return host_ids
    if not host_ids:
        return sorted(allowed) or [-1]
    return [h for h in host_ids if h in allowed] or [-1]


@router.get("/api/metrics/query")
@scoped("list")
async def metrics_query(
    request: Request,
    metric: str = Query(..., description="Metric name, e.g. cpu_percent"),
    host: str = Query(default="*", description="Host ID, comma-separated IDs, or * for all"),
    range: str = Query(default="6h", description="Time range: 1h, 6h, 24h, 7d, 30d"),
    step: str = Query(default="auto", description="Resolution: raw, hourly, daily, or auto"),
    group: int | None = Query(default=None, description="Filter by inventory group ID"),
    start: Annotated[str | None, Query(description="ISO 8601 start of a custom window, with end")] = None,
    end: Annotated[str | None, Query(description="ISO 8601 end of a custom window, with start")] = None,
) -> dict:
    """Structured metrics query - no PromQL needed.
    Returns time-series data for the requested metric across hosts, newest
    first. ``step=auto`` aggregates on the server (``bucket_seconds``: raw
    samples averaged into buckets sized to the range, or the hourly or
    daily rollups); ``raw``, ``hourly`` and ``daily`` return the stored rows.
    ``limit`` is the row cap and ``truncated`` says when it cut the oldest
    rows. ``start`` and ``end`` replace ``range`` (``range`` in the response
    is then ``custom``)."""

    # Parse host filter
    host_ids = None
    if host != "*":
        try:
            host_ids = [int(h.strip()) for h in host.split(",") if h.strip()]
        except ValueError:
            raise HTTPException(400, "Invalid host parameter - use IDs or *")

    # A group scopes the query: with host * it picks the group's hosts, with
    # named hosts it keeps only those that are in the group (as the status
    # panel does).
    if group:
        group_ids = [h["id"] for h in await db.get_hosts_for_group(group)]
        if host_ids is not None:
            group_set = set(group_ids)
            group_ids = [h for h in host_ids if h in group_set]
        # An empty/nonexistent group must scope to no hosts, not silently fall
        # through to the whole fleet (downstream treats an empty list as "all").
        host_ids = group_ids or [-1]
    host_ids = await _confine_hosts(request, host_ids)

    # Parse time range
    now = datetime.now(UTC)
    range_map = {
        "1h": timedelta(hours=1),
        "6h": timedelta(hours=6),
        "12h": timedelta(hours=12),
        "24h": timedelta(hours=24),
        "2d": timedelta(days=2),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
        "365d": timedelta(days=365),
    }
    window = custom_window(start, end)
    if window is None:
        delta = range_map.get(range)
        if not delta:
            raise HTTPException(400, f"Invalid range - use one of: {', '.join(range_map.keys())}")
        since, until = now - delta, now
    else:
        since, until = window
        delta = until - since
        range = "custom"

    start_time = since.strftime("%Y-%m-%d %H:%M:%S")
    # Stored sample times carry fractions of a second: an end cut to the whole
    # second would leave out the samples of the second the query runs in.
    end_time = until.strftime("%Y-%m-%d %H:%M:%S.%f")

    # Resolution: step=auto buckets on the server (_auto_resolution); an
    # explicit raw, hourly or daily step returns the stored rows, capped.
    bucket_seconds = 0
    cap = _QUERY_EXPLICIT_CAP
    if step == "auto":
        series = len(host_ids) if host_ids else await db.count_hosts()
        if window is None:
            step, bucket_seconds = _auto_resolution(delta, series)
        else:
            step, bucket_seconds = _auto_resolution(delta, series, age=now - since)
        cap = _QUERY_AUTO_CAP

    if step == "raw":
        data = await db.query_metric_samples(
            metric_name=metric,
            host_ids=host_ids,
            start=start_time,
            end=end_time,
            limit=cap + 1,
            bucket_seconds=bucket_seconds,
        )
    else:
        data = await db.query_metric_rollups(
            metric_name=metric,
            time_window=step,
            host_ids=host_ids,
            start=start_time,
            end=end_time,
            limit=cap + 1,
        )
    # Newest first: a capped response loses the oldest rows and says so.
    truncated = len(data) > cap
    data = data[:cap]
    return {
        "metric": metric,
        "step": step,
        "range": range,
        "bucket_seconds": bucket_seconds,
        "count": len(data),
        "limit": cap,
        "truncated": truncated,
        "data": data,
    }


# step=auto of /api/metrics/query: raw samples (kept 48 h,
# ``run_retention_cleanup``) bucketed on the server up to that span, hourly
# rollups (kept 30 d) when they give few enough points, else daily rollups.
_RAW_SAMPLE_SPAN = timedelta(hours=48)
# A window starting this little past a limit still reads the finer source: the
# period before a 24 h range starts 48 h before the browser asked, and a moment
# has passed since.
_WINDOW_AGE_SLACK = timedelta(minutes=5)
_HOURLY_ROLLUP_SPAN = timedelta(days=30)
# Points per series step=auto aims for, and the most it allows.
_QUERY_TARGET_POINTS = 360
_QUERY_MAX_POINTS = 1000
# Rows a response holds at most (``truncated`` says when more matched).
_QUERY_AUTO_CAP = 20_000
_QUERY_EXPLICIT_CAP = 10_000
# The bucket widths step=auto picks from, in seconds (1 min to 6 h).
_QUERY_BUCKET_WIDTHS = (60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600)


def _auto_resolution(delta: timedelta, series: int, *, age: timedelta | None = None) -> tuple[str, int]:
    """``(step, bucket_seconds)`` of a step=auto query over ``delta`` for
    about ``series`` series (hosts): the points per series shrink when
    many series would pass the row cap. ``age`` is how long ago the window
    starts when it does not end now: it decides what is still kept."""
    age = delta if age is None else age
    per_series = _QUERY_AUTO_CAP // max(1, series)
    target = max(1, min(_QUERY_TARGET_POINTS, per_series))
    most = max(1, min(_QUERY_MAX_POINTS, per_series))
    span = delta.total_seconds()
    if age <= _RAW_SAMPLE_SPAN + _WINDOW_AGE_SLACK:
        wanted = span / target
        width = next((w for w in _QUERY_BUCKET_WIDTHS if w >= wanted), _QUERY_BUCKET_WIDTHS[-1])
        return "raw", width
    if age <= _HOURLY_ROLLUP_SPAN and span / 3600 <= most:
        return "hourly", 0
    return "daily", 0


def _rollups_by_host(data: list[dict]) -> list[tuple[int | None, str, list[dict]]]:
    """Daily rollup rows grouped per host, as ``(host_id, name, rows)`` in
    the order the hosts first appear. The key is the host id: two hosts
    that share a hostname each keep their own trend. A row with no host id
    is grouped by its name."""
    groups: dict[Any, tuple[int | None, str, list[dict]]] = {}
    for d in data:
        host_id = d.get("host_id")
        name = d.get("hostname") or f"host-{'?' if host_id is None else host_id}"
        key = name if host_id is None else host_id
        if key not in groups:
            groups[key] = (host_id, name, [])
        groups[key][2].append(d)
    return list(groups.values())


# The history windows a capacity trend is fitted over (``range=``).
_CAPACITY_RANGES = {
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
    "180d": timedelta(days=180),
    "365d": timedelta(days=365),
}


def _capacity_range(time_range: str) -> timedelta:
    """The span of a capacity ``range=``; 400 naming the choices otherwise."""
    delta = _CAPACITY_RANGES.get(time_range)
    if not delta:
        raise HTTPException(400, f"Invalid range - use one of: {', '.join(_CAPACITY_RANGES)}")
    return delta


async def _capacity_host_ids(request: Request, host: str, group: int | None) -> list[int] | None:
    """The hosts of a capacity query (``host=`` ids or ``*``, narrowed by
    ``group``), confined to what the caller may read."""
    host_ids = None
    if host != "*":
        try:
            host_ids = [int(h.strip()) for h in host.split(",") if h.strip()]
        except ValueError:
            raise HTTPException(400, "Invalid host parameter")
    if group and host == "*":
        group_hosts = await db.get_hosts_for_group(group)
        # An empty/nonexistent group must scope to no hosts, not silently fall
        # through to the whole fleet (downstream treats an empty list as "all").
        host_ids = [h["id"] for h in group_hosts] or [-1]
    return await _confine_hosts(request, host_ids)


# An estimate further out than this (about 100 years) has no date.
_ETA_HORIZON_DAYS = 36_500


def interface_capacity_estimate(trend: dict, threshold: float, now: datetime) -> dict | None:
    """One interface's capacity estimate from its fitted daily utilization
    line (a row of ``db.interface_utilization_trends``): ``current_value``
    (the line today), ``slope_per_day``, and when it reaches ``threshold``:
    ``days_until`` and ``date`` (0 and today when the line is there
    already, ``None`` past ~100 years). ``None`` for an interface whose
    line is flat or falling and still under the threshold: it is not
    heading for it."""
    slope = trend.get("slope")
    intercept = trend.get("intercept")
    if slope is None or intercept is None:
        return None
    today = now.timestamp() / 86400
    current = slope * today + intercept
    reached = current >= threshold
    if not reached and slope <= 0:
        return None
    days_until = 0.0 if reached else (threshold - current) / slope
    dated = days_until <= _ETA_HORIZON_DAYS
    return {
        "host_id": trend["host_id"],
        "hostname": trend.get("hostname") or f"host-{trend['host_id']}",
        "if_index": trend["if_index"],
        "if_name": trend.get("if_name") or f"ifIndex {trend['if_index']}",
        "if_speed_mbps": trend.get("if_speed_mbps") or None,
        "days": trend["days"],
        "latest_value": None if trend.get("latest") is None else round(trend["latest"], 2),
        "latest_day": trend.get("latest_day"),
        "peak_value": None if trend.get("peak") is None else round(trend["peak"], 2),
        "current_value": round(current, 2),
        "slope_per_day": round(slope, 4),
        "reached": reached,
        "days_until": round(days_until) if dated else None,
        "date": (now + timedelta(days=days_until)).strftime("%Y-%m-%d") if dated else None,
    }


@router.get("/api/metrics/interface-capacity")
@scoped("list")
async def interface_capacity(
    request: Request,
    host: str = Query(default="*", description="Host ID, comma-separated IDs, or * for all"),
    time_range: str = Query(
        default="90d", alias="range", description="History the trend is fitted over: 30d, 90d, 180d, 365d"
    ),
    group: int | None = Query(default=None, description="Filter by inventory group ID"),
    threshold: float = Query(default=80.0, gt=0, le=1000, description="Utilization % to estimate a time-to-reach for"),
    stat: str = Query(
        default="p95", description="Daily utilization statistic the trend is fitted over: p95, avg or max"
    ),
    limit: int = Query(default=50, ge=1, le=500, description="Interfaces returned at most, soonest first"),
) -> dict:
    """Interface capacity estimates: a straight line through each
    interface's daily utilization (the daily tier of the interface history,
    95th percentile by default), and the interfaces heading for
    ``threshold`` soonest first: those already there (``reached``), then by
    ``days_until``. ``count`` is every interface heading for it,
    ``truncated`` says ``limit`` cut the list, ``fitted`` is the interfaces
    with two days or more of history."""
    if stat not in db.UTILIZATION_TREND_STATS:
        raise HTTPException(400, f"Invalid stat - use one of: {', '.join(db.UTILIZATION_TREND_STATS)}")
    delta = _capacity_range(time_range)
    host_ids = await _capacity_host_ids(request, host, group)
    now = datetime.now(UTC)
    trends = await db.interface_utilization_trends(
        (now - delta).strftime("%Y-%m-%d %H:%M:%S+00"), stat=stat, host_ids=host_ids
    )
    estimates = [e for t in trends if (e := interface_capacity_estimate(t, threshold, now))]
    estimates.sort(
        key=lambda e: (
            not e["reached"],
            e["days_until"] if e["days_until"] is not None else float("inf"),
            -e["current_value"],
            e["hostname"],
            e["if_name"],
        )
    )
    return {
        "range": time_range,
        "stat": stat,
        "threshold": threshold,
        "fitted": len(trends),
        "count": len(estimates),
        "limit": limit,
        "truncated": len(estimates) > limit,
        "interfaces": estimates[:limit],
    }


@router.get("/api/metrics/capacity-planning")
@scoped("list")
async def capacity_planning(
    request: Request,
    metric: str = Query(..., description="Metric name, e.g. cpu_percent"),
    host: str = Query(default="*", description="Host ID, comma-separated IDs, or * for all"),
    time_range: str = Query(default="90d", alias="range", description="Time range: 30d, 90d, 365d"),
    group: int | None = Query(default=None, description="Filter by inventory group ID"),
    projection_days: int = Query(default=30, ge=1, le=365, description="Days to project forward"),
    threshold: float = Query(default=90.0, description="Capacity threshold for ETA calculation"),
):
    """Long-term capacity planning with trend projection."""
    host_ids = await _capacity_host_ids(request, host, group)

    now = datetime.now(UTC)
    delta = _capacity_range(time_range)

    start_time = (now - delta).strftime("%Y-%m-%d %H:%M:%S")
    end_time = now.strftime("%Y-%m-%d %H:%M:%S")

    # Query daily rollups
    data = await db.query_metric_rollups(
        metric_name=metric,
        time_window="daily",
        host_ids=host_ids,
        start=start_time,
        end=end_time,
        limit=50000,
    )

    if not data:
        return {
            "metric": metric,
            "range": time_range,
            "count": 0,
            "data": [],
            "trend": None,
            "projection": [],
            "per_host": [],
        }

    per_host_results: list[dict[str, Any]] = []

    for host_id, hostname, points in _rollups_by_host(data):
        # Convert to (day_offset, value) for regression
        regression_points = []
        for p in points:
            ts_str = p.get("period_start", "")
            val = p.get("val_avg")
            if val is None or not ts_str:
                continue
            try:
                ts = datetime.fromisoformat(ts_str).replace(tzinfo=None)
                day_offset = (ts - (now.replace(tzinfo=None) - delta)).total_seconds() / 86400
                regression_points.append((day_offset, val))
            except ValueError, TypeError:
                continue

        if len(regression_points) < 2:
            per_host_results.append(
                {
                    "host_id": host_id,
                    "hostname": hostname,
                    "trend": None,
                    "projection": [],
                    "threshold_eta": None,
                }
            )
            continue

        slope, intercept = _linear_regression(regression_points)
        total_days = delta.days

        # Generate projection points
        projection = []
        for d_offset in range(1, projection_days + 1):
            future_day = total_days + d_offset
            predicted = slope * future_day + intercept
            future_date = (now + timedelta(days=d_offset)).strftime("%Y-%m-%d")
            projection.append({"date": future_date, "value": round(predicted, 2)})

        # Calculate threshold ETA
        threshold_eta = None
        if slope > 0:
            current_val = slope * total_days + intercept
            if current_val < threshold:
                days_until = (threshold - current_val) / slope
                # A near-flat slope makes days_until astronomically large;
                # timedelta(days=days_until) overflows (uncaught 500). Only
                # render an ETA date inside a sane horizon (~100 years).
                if 0 <= days_until <= _ETA_HORIZON_DAYS:
                    eta_date = (now + timedelta(days=days_until)).strftime("%Y-%m-%d")
                else:
                    eta_date = None
                threshold_eta = {
                    "date": eta_date,
                    "days_until": round(days_until) if days_until <= _ETA_HORIZON_DAYS else None,
                    "current_value": round(current_val, 2),
                }

        per_host_results.append(
            {
                "host_id": host_id,
                "hostname": hostname,
                "trend": {"slope": round(slope, 6), "intercept": round(intercept, 2)},
                "projection": projection,
                "threshold_eta": threshold_eta,
            }
        )

    return {
        "metric": metric,
        "range": time_range,
        "threshold": threshold,
        "projection_days": projection_days,
        "count": len(data),
        "data": data,
        "per_host": per_host_results,
    }


def _linear_regression(points: list[tuple[float, float]]) -> tuple[float, float]:
    """Simple least-squares linear regression. Returns (slope, intercept)."""
    n = len(points)
    if n < 2:
        return (0.0, points[0][1] if points else 0.0)
    sum_x = sum(p[0] for p in points)
    sum_y = sum(p[1] for p in points)
    sum_xy = sum(p[0] * p[1] for p in points)
    sum_x2 = sum(p[0] ** 2 for p in points)
    denom = n * sum_x2 - sum_x**2
    if denom == 0:
        return (0.0, sum_y / n)
    slope = (n * sum_xy - sum_x * sum_y) / denom
    intercept = (sum_y - slope * sum_x) / n
    return (slope, intercept)


@router.get("/api/metrics/names")
@scope_exempt("static list of metric names")
async def metrics_names():
    """List available metric names."""
    return {"metrics": _DOWNSAMPLE_METRICS}


# ── Interface Time-Series API ────────────────────────────────────────────────

# Range -> (span, bucket width in seconds; 0 = raw samples). Widths keep
# each interface at about 300-365 points: 24 h / 5 min, 7 d / 30 min,
# 30 d / 2 h, 90 d / 6 h, 365 d / 1 day. Short ranges stay raw (capped per
# interface in the query).
_INTERFACE_TS_RANGES: dict[str, tuple[timedelta, int]] = {
    "1h": (timedelta(hours=1), 0),
    "6h": (timedelta(hours=6), 0),
    "24h": (timedelta(hours=24), 300),
    "7d": (timedelta(days=7), 1800),
    "30d": (timedelta(days=30), 7200),
    "90d": (timedelta(days=90), 21600),
    "365d": (timedelta(days=365), 86400),
}
# The ranges read from an interface history tier instead of the samples.
_INTERFACE_TIER_RANGES = {"90d": "hourly", "365d": "daily"}


def _interface_window_source(span: timedelta, age: timedelta) -> tuple[str | None, int]:
    """``(tier, bucket_seconds)`` of a custom window ``span`` wide that starts
    ``age`` ago: the tier by what is still kept that far back, the bucket by
    the width. A detail window is always bucketed: the raw read keeps each
    interface's newest samples, which may all be after the window."""
    widest = max((b for d, b in _INTERFACE_TS_RANGES.values() if d <= span), default=0)
    if age <= _INTERFACE_TS_RANGES["30d"][0]:
        return None, max(widest, 60)
    if age <= _INTERFACE_TS_RANGES["90d"][0]:
        return "hourly", max(widest, 3600)
    return "daily", 86400


@router.get("/api/metrics/interfaces/{host_id}")
@scoped("host")
async def interface_timeseries(
    request: Request,
    host_id: int,
    if_index: int | None = Query(default=None),
    range: str = Query(default="6h"),
    start: Annotated[str | None, Query()] = None,
    end: Annotated[str | None, Query()] = None,
):
    """Get per-interface utilization time-series for a host.

    ``data`` covers the whole range, ordered by ``if_index`` then time.
    Ranges up to 6 h are raw samples; longer ones are bucket averages
    (``bucket_seconds``), a few hundred points per interface; the 7 d and
    30 d buckets come from the 30-minute rollups where those are complete
    and from raw samples elsewhere; 90 d reads the hourly tier and 365 d
    the daily tier (``tier``), each point with the highest 95th percentile
    and maximum of the rates in its bucket. ``latest`` holds each
    interface's newest raw sample in the range (none for a tier range).
    ``p95`` holds each interface's 95th percentile of the in and out rate
    over the range: of the samples, or of the tier's hourly or daily
    averages (``p95_basis``). ``start`` and ``end`` (ISO 8601) replace
    ``range`` (``custom`` in the response); ``latest`` is then empty unless
    the window reaches now.
    """
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    now = datetime.now(UTC)
    window = custom_window(start, end)
    until = None
    if window is None:
        if range not in _INTERFACE_TS_RANGES:
            range = "6h"
        delta, bucket_seconds = _INTERFACE_TS_RANGES[range]
        start = (now - delta).strftime("%Y-%m-%d %H:%M:%S")
        tier = _INTERFACE_TIER_RANGES.get(range)
    else:
        since, stop = window
        range = "custom"
        tier, bucket_seconds = _interface_window_source(stop - since, now - since)
        start = since.strftime("%Y-%m-%d %H:%M:%S")
        # A window that ends now is left open, so the newest sample shows.
        if now - stop > timedelta(minutes=1):
            until = stop.strftime("%Y-%m-%d %H:%M:%S")

    if tier is None:
        series = await db.query_interface_ts_series(
            host_id,
            start,
            bucket_seconds=bucket_seconds,
            if_index=if_index,
        )
        data, latest = series["data"], series["latest"]
        if until is not None:
            data, latest = [row for row in data if str(row["sampled_at"]) < until], []
    else:
        data = await db.query_interface_tier_series(
            host_id, tier, start, bucket_seconds=bucket_seconds, if_index=if_index
        )
        if until is not None:
            data = [row for row in data if str(row["sampled_at"]) < until]
        latest = []
    p95 = await db.interface_window_p95(host_id, start, tier=tier, if_index=if_index, end=until)
    return {
        "host_id": host_id,
        "if_index": if_index,
        "range": range,
        "bucket_seconds": bucket_seconds,
        "tier": tier or "detail",
        "count": len(data),
        "data": data,
        "latest": latest,
        "p95": [{"if_index": idx, **values} for idx, values in sorted(p95.items())],
        "p95_basis": tier or "samples",
    }


# ── Vendor OID Registry API ─────────────────────────────────────────────────


@router.get("/api/metrics/vendor-oids")
@scope_exempt("fleet-wide vendor OID registry; holds no host data")
async def vendor_oids_list():
    """List all vendor OID registry entries (built-in + custom)."""
    custom = await db.get_vendor_oid_entries()
    return {
        "builtin": VENDOR_OID_DEFAULTS,
        "custom": custom,
    }


# NOTE: create/delete live on admin_router (require_admin). Custom OID entries
# override built-ins fleet-wide, so redirecting SNMP polling to bogus OIDs would
# silently break CPU/memory monitoring for every device — an admin-only action.
@admin_router.post("/api/metrics/vendor-oids")
async def vendor_oids_create(body: dict, request: Request):
    """Add a custom vendor OID mapping."""
    vendor = body.get("vendor", "")
    device_type = body.get("device_type", "")
    if not vendor or not device_type:
        raise HTTPException(400, "vendor and device_type are required")
    try:
        cpu_walk = int(body.get("cpu_walk", 1))
    except TypeError, ValueError:
        raise HTTPException(400, "cpu_walk must be an integer")
    entry_id = await db.upsert_vendor_oid(
        vendor=vendor,
        device_type=device_type,
        cpu_oid=body.get("cpu_oid", ""),
        cpu_walk=cpu_walk,
        mem_used_oid=body.get("mem_used_oid", ""),
        mem_free_oid=body.get("mem_free_oid", ""),
        mem_total_oid=body.get("mem_total_oid", ""),
        uptime_oid=body.get("uptime_oid", "1.3.6.1.2.1.1.3"),
        notes=body.get("notes", ""),
    )
    clear_oid_cache()  # a new/updated override must take effect next poll
    return {"id": entry_id}


@admin_router.delete("/api/metrics/vendor-oids/{entry_id}")
async def vendor_oids_delete(entry_id: int):
    ok = await db.delete_vendor_oid(entry_id)
    if not ok:
        raise HTTPException(404, "Entry not found")
    clear_oid_cache()  # removing an override reverts to built-in map next poll
    return {"ok": True}


# ── Trap / Syslog Events API ────────────────────────────────────────────────


@router.get("/api/metrics/events")
@scoped("list")
async def trap_syslog_events(
    request: Request,
    event_type: str | None = Query(default=None),
    host_id: int | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=5000),
    q: str = Query(default="", max_length=200),
    since: str = Query(default="", max_length=40),
    until: str = Query(default="", max_length=40),
    offset: int = Query(default=0, ge=0),
    with_total: bool = Query(default=False),
):
    """Received syslog messages or traps, newest first. ``q`` matches the
    message, sender address, hostname, OID or facility (case ignored);
    ``since`` / ``until`` (ISO or ``YYYY-MM-DD HH:MM:SS`` UTC) keep those
    received in that window; ``offset`` pages. ``with_total`` wraps the
    page as ``{"events", "total"}`` with the number matching."""
    filters = event_filters(event_type, host_id, severity, q, since, until)
    group_ids = (await group_filter(request)).get("group_ids")
    events = await db.get_trap_syslog_events(limit=limit, offset=offset, group_ids=group_ids, **filters)
    events = await event_alerts.attach_alerts(events)
    if not with_total:
        return events
    total = await db.count_trap_syslog_events(group_ids=group_ids, **filters)
    return {"events": events, "total": total}


# The event viewer as a CSV: one column per thing the list shows.
_EVENT_CSV_COLUMNS = (
    "Received",
    "Type",
    "Severity",
    "Hostname",
    "Source address",
    "In inventory",
    "Facility",
    "Transport",
    "OID",
    "Message",
    "Alert ID",
    "Alert rule",
)
_EVENT_EXPORT_PAGE = 1000
# The most events one export holds (the newest ones), as the hardware export.
EVENT_EXPORT_MAX_ROWS = 50_000


def _event_csv_row(event: dict) -> list[Any]:
    alert = event.get("alert") or {}
    return [
        event.get("received_at"),
        event.get("event_type"),
        event.get("severity"),
        event.get("hostname"),
        event.get("source_ip") or event.get("ip_address"),
        "yes" if event.get("host_id") else "no",
        event.get("facility"),
        event.get("transport"),
        event.get("oid"),
        event.get("message"),
        alert.get("id"),
        alert.get("rule_name"),
    ]


@router.get("/api/metrics/events/export")
@scoped("list")
async def trap_syslog_events_export(
    request: Request,
    event_type: str | None = Query(default=None),
    host_id: int | None = Query(default=None),
    severity: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    since: str = Query(default="", max_length=40),
    until: str = Query(default="", max_length=40),
):
    """The event viewer as a CSV file: every syslog message or trap the
    caller may read that matches the same filters as
    ``GET /api/metrics/events``, all pages, newest first, at most
    ``EVENT_EXPORT_MAX_ROWS`` (the newest)."""
    filters = event_filters(event_type, host_id, severity, q, since, until)
    group_ids = (await group_filter(request)).get("group_ids")
    # The newest ``EVENT_EXPORT_MAX_ROWS`` matches. The window is fixed by the
    # newest id seen on the first page, so events that arrive during the export
    # do not shift the later pages and repeat rows; each page follows the last
    # (received_at, id) seen, so a deep page costs as little as the first; each page is turned into
    # CSV rows at once, so only the cells are kept, not the stored events.
    cells: list[list[Any]] = []
    max_id: int | None = None
    before: tuple[str, int] | None = None
    while len(cells) < EVENT_EXPORT_MAX_ROWS:
        size = min(_EVENT_EXPORT_PAGE, EVENT_EXPORT_MAX_ROWS - len(cells))
        page = await db.get_trap_syslog_events(
            limit=size,
            group_ids=group_ids,
            max_id=max_id,
            before=before,
            **filters,
        )
        if max_id is None and page:
            max_id = max(int(e["id"]) for e in page)
        if page:
            before = (str(page[-1]["received_at"]), int(page[-1]["id"]))
        cells.extend(_event_csv_row(e) for e in await event_alerts.attach_alerts(page))
        if len(page) < size:
            break
    csv_text = await asyncio.to_thread(csv_document, _EVENT_CSV_COLUMNS, cells)
    return StreamingResponse(
        io.StringIO(csv_text),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=events.csv"},
    )


def _event_time(value: str, name: str) -> datetime | None:
    """A ``since`` / ``until`` query value as a time; 400 when it is none."""
    if not value.strip():
        return None
    moment = parse_time(value)
    if moment is None:
        raise HTTPException(status_code=400, detail=f"'{name}' must be a date and time")
    return moment


def event_filters(
    event_type: str | None,
    host_id: int | None,
    severity: str | None,
    q: str,
    since: str,
    until: str,
) -> dict[str, Any]:
    """The event viewer's filters as ``db.get_trap_syslog_events`` takes
    them (also the volume chart's: ``netcontrol.routes.event_viewer``)."""
    start, end = _event_time(since, "since"), _event_time(until, "until")
    if start is not None and end is not None and end <= start:
        raise HTTPException(status_code=400, detail="'until' must be after 'since'")
    return {
        "event_type": event_type or None,
        "host_id": host_id,
        "severity": severity or None,
        "search": q,
        "since": start,
        "until": end,
    }


_EVENT_NOT_FOUND = "Event not found"


@router.get("/api/metrics/events/{event_id}")
@scoped("host")
async def trap_syslog_event_detail(event_id: int, request: Request):
    """One received syslog message or trap with its decoded fields, the
    rules it raises or clears and the alert it raised
    (``netcontrol.event_alerts``). 404 for an event of a host outside the
    caller's scope, and for a scoped caller one from an unknown source, as
    the list leaves those out."""
    event = await db.get_event_with_host(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail=_EVENT_NOT_FOUND)
    await require_object_host(request, event.get("host_id"), not_found=_EVENT_NOT_FOUND)
    return await event_alerts.event_detail(event)


# ── Admin: Receiver control ─────────────────────────────────────────────────


#
# The receivers' settings are the persisted state.EVENT_RECEIVER_CONFIG. The
# older start/stop endpoints write the same settings (both receivers on or
# off, saved), so a receiver started through the API also starts with
# Plexus and the Settings tab always shows what is running.


class EventReceiverStartRequest(BaseModel):
    """Optional ports; a port left out keeps its saved value."""

    trap_port: int | None = Field(default=None, ge=1, le=65535)
    syslog_port: int | None = Field(default=None, ge=1, le=65535)


class EventReceiverConfigRequest(BaseModel):
    """PUT body: a field left out keeps its saved value."""

    syslog_enabled: bool | None = None
    syslog_port: int | None = Field(default=None, ge=1, le=65535)
    trap_enabled: bool | None = None
    trap_port: int | None = Field(default=None, ge=1, le=65535)
    syslog_alerts: bool | None = None
    config_change_trigger: bool | None = None
    repoll_trigger: bool | None = None
    recollect_trigger: bool | None = None
    filterlog_evidence: bool | None = None
    syslog_tcp_enabled: bool | None = None
    syslog_tcp_port: int | None = Field(default=None, ge=1, le=65535)
    syslog_tls_enabled: bool | None = None
    syslog_tls_port: int | None = Field(default=None, ge=1, le=65535)
    syslog_tls_require_client_cert: bool | None = None
    syslog_tls_match_client_cert: bool | None = None
    syslog_udp_actions: bool | None = None
    trap_alerts: bool | None = None
    telemetry_enabled: bool | None = None
    telemetry_port: int | None = Field(default=None, ge=1, le=65535)


def _receiver_config_error(cfg: dict) -> str:
    """Why a sanitized receiver config cannot be saved ("" when it can)."""
    if cfg["syslog_enabled"] and cfg["trap_enabled"] and cfg["syslog_port"] == cfg["trap_port"]:
        return "The syslog and trap receivers cannot use the same UDP port."
    tcp, tls = cfg["syslog_tcp_enabled"], cfg["syslog_tls_enabled"]
    if tcp and tls and cfg["syslog_tcp_port"] == cfg["syslog_tls_port"]:
        return "The syslog TCP and TLS receivers cannot use the same TCP port."
    if cfg["telemetry_enabled"]:
        port = cfg["telemetry_port"]
        if (tcp and cfg["syslog_tcp_port"] == port) or (tls and cfg["syslog_tls_port"] == port):
            return "The streaming telemetry receiver cannot use the TCP port of a syslog receiver."
    if tls and not syslog_tls.has_certificate():
        return "Store or generate a server certificate before turning on the syslog TLS receiver."
    if cfg["syslog_tls_require_client_cert"] and not syslog_tls.has_client_ca():
        return "Store a client CA before requiring client certificates."
    if cfg["syslog_tls_match_client_cert"] and not cfg["syslog_tls_require_client_cert"]:
        return "Require client certificates before requiring that the certificate names the host."
    if not cfg["syslog_udp_actions"] and not (tcp or tls):
        return "Turn on the syslog TCP or TLS receiver before turning off actions on UDP messages."
    return ""


async def _save_event_receiver_config(cfg: dict, request: Request, action: str) -> dict:
    """Sanitize, persist, apply and audit a receiver config. Returns the snapshot."""
    sanitized = state._sanitize_event_receiver_config(cfg)
    error = _receiver_config_error(sanitized)
    if error:
        raise HTTPException(400, error)
    await db.set_auth_setting("event_receivers", sanitized)
    snapshot = await apply_event_receiver_config(sanitized)
    session = _get_session(request)
    await _audit(
        "system",
        action,
        user=session["user"] if session else "",
        detail=(
            f"syslog={'on' if sanitized['syslog_enabled'] else 'off'}:{sanitized['syslog_port']} "
            f"trap={'on' if sanitized['trap_enabled'] else 'off'}:{sanitized['trap_port']} "
            f"syslog_alerts={sanitized['syslog_alerts']} "
            f"config_change_trigger={sanitized['config_change_trigger']} "
            f"repoll_trigger={sanitized['repoll_trigger']} "
            f"recollect_trigger={sanitized['recollect_trigger']} "
            f"filterlog_evidence={sanitized['filterlog_evidence']} "
            f"syslog_tcp={'on' if sanitized['syslog_tcp_enabled'] else 'off'}:{sanitized['syslog_tcp_port']} "
            f"syslog_tls={'on' if sanitized['syslog_tls_enabled'] else 'off'}:{sanitized['syslog_tls_port']} "
            f"syslog_tls_require_client_cert={sanitized['syslog_tls_require_client_cert']} "
            f"syslog_tls_match_client_cert={sanitized['syslog_tls_match_client_cert']} "
            f"syslog_udp_actions={sanitized['syslog_udp_actions']} "
            f"trap_alerts={sanitized['trap_alerts']} "
            f"telemetry={'on' if sanitized['telemetry_enabled'] else 'off'}:{sanitized['telemetry_port']}"
        ),
        correlation_id=_corr_id(request),
    )
    return snapshot


@admin_router.post("/api/admin/metrics/receivers/start")
async def admin_start_receivers(request: Request, body: EventReceiverStartRequest | None = None):
    """Turn both UDP receivers on (optionally on new ports) and save that.
    The syslog TCP and TLS listeners are left as saved."""
    cfg = {**state.EVENT_RECEIVER_CONFIG, "syslog_enabled": True, "trap_enabled": True}
    if body is not None:
        cfg.update(body.model_dump(exclude_none=True))
    snapshot = await _save_event_receiver_config(cfg, request, "event_receivers.started")
    return {"trap_started": snapshot["trap_running"], "syslog_started": snapshot["syslog_running"], **snapshot}


@admin_router.post("/api/admin/metrics/receivers/stop")
async def admin_stop_receivers(request: Request):
    """Turn both UDP receivers off and save that, so they stay off after a
    restart. The syslog TCP and TLS listeners are left as saved."""
    cfg = {**state.EVENT_RECEIVER_CONFIG, "syslog_enabled": False, "trap_enabled": False}
    await _save_event_receiver_config(cfg, request, "event_receivers.stopped")
    return {"ok": True}


@admin_router.get("/api/admin/metrics/receivers/config")
async def admin_get_event_receiver_config():
    return event_receiver_snapshot()


@admin_router.put("/api/admin/metrics/receivers/config")
async def admin_update_event_receiver_config(body: EventReceiverConfigRequest, request: Request):
    changes = body.model_dump(exclude_none=True)
    cfg = {**state.EVENT_RECEIVER_CONFIG, **changes}
    return await _save_event_receiver_config(cfg, request, "event_receivers.config.updated")


# ── Admin: syslog TLS certificate ───────────────────────────────────────────
#
# The server certificate and client CA of the syslog TLS receiver
# (netcontrol.syslog_tls), in auth_settings("syslog_tls") with the private
# key encrypted at rest. No response, log line or audit entry carries the
# key. A change restarts a running TLS listener (open connections drop).


class SyslogTlsRequest(BaseModel):
    """PUT body. ``cert_pem`` and ``key_pem`` go together (both left out:
    the server certificate is kept); ``client_ca_pem`` on its own ("":
    removed). Sizes are checked by ``syslog_tls``, not here, so a refused
    key is never echoed in a validation error log."""

    cert_pem: str | None = None
    key_pem: str | None = None
    client_ca_pem: str | None = None


class SyslogTlsGenerateRequest(BaseModel):
    common_name: str = Field(min_length=1, max_length=syslog_tls.MAX_COMMON_NAME_CHARS)
    sans: list[str] = Field(default_factory=list, max_length=syslog_tls.MAX_SANS)
    days: int = Field(default=825, ge=syslog_tls.MIN_DAYS, le=syslog_tls.MAX_DAYS)


async def _save_syslog_tls(material: dict, request: Request, action: str, detail: str) -> dict:
    """Persist and apply the TLS material, rebuild a running TLS listener,
    audit. Returns the GET view."""
    await db.set_auth_setting(syslog_tls.SETTING_KEY, material)
    syslog_tls.apply(material)
    await apply_event_receiver_config(state.EVENT_RECEIVER_CONFIG)
    view = syslog_tls.public_view()
    fingerprint = (view["certificate"] or {}).get("sha256_fingerprint", "")
    session = _get_session(request)
    await _audit(
        "system",
        action,
        user=session["user"] if session else "",
        detail=f"{detail} certificate={fingerprint or 'none'} client_ca_certs={len(view['client_ca'])}",
        correlation_id=_corr_id(request),
    )
    return view


@admin_router.get("/api/admin/metrics/receivers/tls")
async def admin_get_syslog_tls():
    return syslog_tls.public_view()


@admin_router.put("/api/admin/metrics/receivers/tls")
async def admin_update_syslog_tls(body: SyslogTlsRequest, request: Request):
    material = dict(syslog_tls.MATERIAL)
    changed: list[str] = []
    if (body.cert_pem is None) != (body.key_pem is None):
        raise HTTPException(400, "Give the certificate and its private key together.")
    try:
        if body.cert_pem is not None and body.key_pem is not None:
            material["cert_pem"], material["key_pem"] = syslog_tls.validate_server_pair(body.cert_pem, body.key_pem)
            changed.append("certificate")
        if body.client_ca_pem is not None:
            if body.client_ca_pem.strip():
                material["client_ca_pem"] = syslog_tls.validate_client_ca(body.client_ca_pem)
            elif state.EVENT_RECEIVER_CONFIG.get("syslog_tls_require_client_cert"):
                raise HTTPException(400, "Turn off Require client certificates before removing the client CA.")
            else:
                material["client_ca_pem"] = ""
            changed.append("client_ca")
    except syslog_tls.TlsMaterialError as exc:
        raise HTTPException(400, str(exc)) from None
    if not changed:
        return syslog_tls.public_view()
    return await _save_syslog_tls(material, request, "syslog_tls.updated", f"changed={','.join(changed)}")


@admin_router.post("/api/admin/metrics/receivers/tls/generate")
async def admin_generate_syslog_tls(body: SyslogTlsGenerateRequest, request: Request):
    try:
        cert_pem, key_pem = await asyncio.to_thread(
            syslog_tls.generate_self_signed, body.common_name, body.sans, body.days
        )
    except syslog_tls.TlsMaterialError as exc:
        raise HTTPException(400, str(exc)) from None
    material = {**syslog_tls.MATERIAL, "cert_pem": cert_pem, "key_pem": key_pem}
    return await _save_syslog_tls(material, request, "syslog_tls.generated", f"days={body.days}")


@admin_router.delete("/api/admin/metrics/receivers/tls")
async def admin_delete_syslog_tls(request: Request):
    if state.EVENT_RECEIVER_CONFIG.get("syslog_tls_enabled"):
        raise HTTPException(400, "Turn off the syslog TLS receiver before removing its certificate.")
    material = {**syslog_tls.MATERIAL, "cert_pem": "", "key_pem": ""}
    return await _save_syslog_tls(material, request, "syslog_tls.deleted", "changed=certificate")


@admin_router.post("/api/admin/metrics/rollup/hourly")
async def admin_trigger_hourly_rollup():
    """Manually trigger an hourly rollup."""
    created = await run_hourly_rollup()
    return {"rollups_created": created}


@admin_router.post("/api/admin/metrics/rollup/daily")
async def admin_trigger_daily_rollup():
    """Manually trigger a daily rollup."""
    created = await run_daily_rollup()
    return {"rollups_created": created}


@admin_router.post("/api/admin/metrics/retention-cleanup")
async def admin_retention_cleanup():
    """Manually trigger retention cleanup."""
    return await run_retention_cleanup()
