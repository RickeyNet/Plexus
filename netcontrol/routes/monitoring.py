"""
monitoring.py -- Real-time device monitoring, alerting, SLA dashboards,
and background poll/escalation loops.

Object scope: polls, alerts, SLA and availability rows follow their host;
alert rules, suppressions and SLA targets follow the host or inventory group
they target (a global one is read by everyone, changed only by unrestricted
callers); topology (integration) entities are visible to a scoped caller
only when matched to one of their inventory hosts.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import random
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import routes.database as db
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

import netcontrol.routes.state as state
from netcontrol import (
    alert_guidance,
    alert_rule_conditions,
    cert_inventory,
    cpu_memory,
    custom_oids,
    device_restart,
    dhcp_pools,
    down_interfaces,
    escalation_policies,
    fix_evidence,
    flapping,
    ha_health,
    hardware_components,
    health_checks,
    health_memory,
    host_outage_cause,
    host_reachability,
    incidents,
    interface_choices,
    interface_rules,
    ipsec_health,
    layer2_health,
    measured_values,
    monitored_hosts,
    monitoring_mode,
    monitoring_repoll,
    neighbor_alerts,
    outage_review,
    poll_schedule,
    poll_staleness,
    poller_health,
    port_links,
    power_units,
    qos_health,
    remote_pollers,
    rest_pollers,
    route_monitor,
    schedule_wake,
    snmp_health,
    status_poll,
    storage_units,
    wireless_health,
)
from netcontrol.client_cache import fingerprint
from netcontrol.csv_cells import csv_document
from netcontrol.drivers import supports_cli
from netcontrol.executors import run_long_blocking
from netcontrol.integrations.apc import snmp as apc_snmp
from netcontrol.integrations.availability import ENTITY_TYPES as TOPOLOGY_ENTITY_TYPES
from netcontrol.integrations.bigip import availability as bigip_availability, metrics as bigip_metrics
from netcontrol.integrations.cato import snmp as cato_snmp
from netcontrol.integrations.cisco_aci import metrics as aci_metrics
from netcontrol.integrations.hyperv import metrics as hyperv_metrics
from netcontrol.integrations.opnsense import health as opnsense_health
from netcontrol.integrations.synology import snmp as synology_snmp
from netcontrol.integrations.vsphere import metrics as vsphere_metrics
from netcontrol.maintenance_schedule import RECURRENCES, suppression_matches
from netcontrol.managed_targets import (
    ADDRESS_AWAITING_CONFIRMATION,
    name_hosts_in_group,
    split_by_confirmation,
    unattended_credential,
)
from netcontrol.object_scope import (
    HOST_NOT_FOUND,
    READ_ONLY_DETAIL,
    ScopeModel,
    can_access,
    filter_rows,
    group_filter,
    readable_host_ids,
    refuse_scoped,
    register_model,
    request_scope,
    require_hosts,
    require_new_row,
    require_object_host,
    require_row,
    scope_exempt,
    scoped,
)
from netcontrol.payload_cache import PayloadCache
from netcontrol.routes import (
    azure_backup_evidence,
    entity_root_cause,
    meraki_incident_evidence,
    opnsense_health as opnsense_health_poll,
    topology_availability as topology_tracking,
)
from netcontrol.routes.config_visibility import mask_config_rows
from netcontrol.routes.icmp import ICMP_AVAILABLE, ping_host
from netcontrol.routes.maintenance_windows import _parse_iso
from netcontrol.routes.metrics_engine import (
    CUSTOM_METRIC_PREFIX,
    InterfaceRates,
    _parse_db_time,
    compute_interface_rates,
    db_time_text,
    emit_metric_samples_from_poll,
    poll_read_time,
    run_retention_cleanup as metrics_retention_cleanup,
    store_interface_error_metrics_from_poll,
    store_interface_ts_from_poll,
)
from netcontrol.routes.notification_channels import SUPPORTED_SEVERITIES
from netcontrol.routes.route_capture import (  # re-exported: tests and callers import them from here
    _is_route_table as _is_route_table,
    _parse_route_summary_count as _parse_route_summary_count,
    _route_table_commands as _route_table_commands,
    assemble_route_text,
    read_full_route_tables,
    store_route_snapshot,
)
from netcontrol.routes.routing_state_capture import read_routing_state, store_routing_state
from netcontrol.routes.shared import (
    _audit,
    _corr_id,
    _get_session,
    _session_user,
    caller_is_admin,
    fan_out,
    time_param,
    time_window,
)
from netcontrol.routes.snmp import (
    PYSMNP_AVAILABLE,
    SNMP_TIMEOUT_ERROR,
    SnmpEngine,
    _resolve_snmp_secrets,
    _snmp_get_values,
    _snmp_walk,
    by_last_index,
)
from netcontrol.telemetry import configure_logging, increment_metric, redact_value

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.monitoring")

# Alert rules, alert suppressions, SLA targets and baseline alert rules: a row
# that targets a host or an inventory group follows it; a global row (neither)
# is shared: every scoped caller reads it, only unrestricted callers change it.
MONITORING_RULE = register_model(
    ScopeModel(
        "monitoring_rule",
        {"host": "host_id", "group": "group_id"},
        shared=True,
        not_found="Rule not found",
        description="Alert rules, suppressions, SLA targets and baseline rules (by target host or group)",
    )
)


def _exc_text(exc: BaseException) -> str:
    """str(exc), falling back to the type name — TimeoutError and friends
    stringify to '' and would otherwise log an empty message."""
    return str(exc) or type(exc).__name__


async def _track_availability_from_poll(
    res: dict,
    poll_id: int,
    *,
    hostname: str | None = None,
    ip_address: str | None = None,
    at: str | None = None,
) -> None:
    """Record host/interface up-down transitions using batched DB writes.
    ``at``: the transitions' time as stored text (the poll's read time, for a
    result stored later than it was read); now when not given."""
    host_id = res["host_id"]
    transitions: list[tuple] = []

    new_host_state = "up" if res["poll_status"] == "ok" else "down"
    host_states = await db.get_last_availability_states(host_id, "host")
    prev_host = host_states.get("", "unknown")
    if prev_host != new_host_state:
        transitions.append(
            (host_id, "host", "", prev_host, new_host_state, poll_id),
        )

    if_states = await db.get_last_availability_states(host_id, "interface")
    for iface in res.get("if_details", []):
        if_idx = str(iface.get("if_index", ""))
        if not if_idx:
            continue
        # A port an operator shut down is kept apart from one that failed, so
        # shutting and enabling it is not counted as flapping.
        status = iface.get("status")
        if_state = status if status in ("up", "admin_down") else "down"
        prev_if = if_states.get(if_idx, "unknown")
        if prev_if != if_state:
            transitions.append(
                (host_id, "interface", if_idx, prev_if, if_state, poll_id),
            )

    if not transitions:
        return

    await db.record_availability_transitions_batch(transitions, transition_at=at)
    for _host_id, entity_type, entity_id, old_state, new_state, _poll_id in transitions:
        if entity_type == "host":
            LOGGER.info(
                "availability: host %s (%s) %s → %s",
                hostname or "?",
                ip_address or "?",
                old_state,
                new_state,
            )
            break


# ── Helpers ───────────────────────────────────────────────────────────────────


# Per-host route-poll cadence state: host_id -> (monotonic ts of the last full
# `show ip route` pull, route count from the last summary). The full table is
# only pulled when the summary count changes or route_full_interval_seconds
# has elapsed; the cheap summary runs every tick.
_ROUTE_POLL_STATE: dict[int, tuple[float, int | None]] = {}

# Per-host CLI (SSH) cadence state: host_id -> (monotonic ts of the last
# successful CLI read, its VPN and route fields of the poll result). The CLI
# part runs every cli_poll_interval_seconds; the polls between carry these
# fields forward, so a tunnel or route never seems to vanish (and fire or
# clear an alert) because the CLI was not read. In memory: the first poll
# after a restart reads it.
_CLI_POLL_STATE: dict[int, tuple[float, dict[str, Any]]] = {}
_CLI_RESULT_KEYS = ("vpn_tunnels_up", "vpn_tunnels_down", "vpn_details", "route_count", "vpn_read", "routes_read")
# The key _build_poll_targets puts each target host's effective poll interval
# under (netcontrol.poll_schedule), and the key of where it comes from.
_EFFECTIVE_INTERVAL_KEY = "poll_interval_effective"
# A poll that read the routing state (netcontrol/routing_state.py) carries
# the answers under this key: ``{command: (output, error type)}``.
_ROUTING_STATE_KEY = "routing_state"
# What those reads may take of a poll's session, and how much they may read.
_ROUTING_STATE_BUDGET_SECONDS = 20.0
_ROUTING_STATE_MAX_CHARS = 1_000_000
_INTERVAL_SOURCE_KEY = "poll_interval_source"
# A host a remote poller collects (netcontrol/remote_poller.py) carries the
# OID map of its device type central sent under this key. Such a poll reads
# no database: its SNMP secrets are already resolved, the health checks'
# memory stays in the poller's process, and the reads that keep state in
# the database (hardware components, custom OIDs, the OPNsense API) are
# skipped. Central never sets it.
_REMOTE_OID_MAP_KEY = "remote_oid_map"

# The rows of each interface column a poll reads: a big chassis is read
# whole up to here, and a table cut at it is said in the poll's poll_error
# (if_walk_cut_text) on a poll that still counts as answered.
IF_WALK_MAX_ROWS = 10_000


def if_walk_cut_text(rows: int) -> str:
    """The ``poll_error`` of a poll whose interface table was cut at ``rows``."""
    return f"Interface table cut at {rows} rows: the interfaces past it are not in this poll"


def _cli_poll_due(host_id: int, now: float, poll_interval: float | None = None) -> bool:
    """Whether a poll of the host reads the CLI part now: never read, or
    read ``cli_poll_interval_seconds`` ago (never less than the poll
    interval). Half a poll interval early counts, since a host is polled a
    little earlier or later in each sweep and an exact comparison would put
    the read off by a whole poll. ``poll_interval``: the host's effective
    interval (``netcontrol.poll_schedule``), else the global one."""
    last = _CLI_POLL_STATE.get(host_id)
    if last is None:
        return True
    config = state.MONITORING_CONFIG
    if poll_interval is None:
        poll_interval = float(config.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"]))
    cli_interval = max(
        poll_interval,
        float(config.get("cli_poll_interval_seconds", state.MONITORING_DEFAULTS["cli_poll_interval_seconds"])),
    )
    return now - last[0] >= cli_interval - poll_interval / 2


def _carry_cli_result(host_id: int, result: dict) -> None:
    """Fill the VPN and route fields of a poll that skipped the CLI part
    from the last CLI read (a part since switched off is not carried).
    ``vpn_read`` / ``routes_read`` carry whether that read had the part,
    which tells a real 0 from one not read (the alert resolve)."""
    _taken, fields = _CLI_POLL_STATE[host_id]
    result["cli_carried"] = True
    config = state.MONITORING_CONFIG
    if config.get("collect_vpn", True):
        result["vpn_tunnels_up"] = fields["vpn_tunnels_up"]
        result["vpn_tunnels_down"] = fields["vpn_tunnels_down"]
        result["vpn_details"] = [dict(row) for row in fields["vpn_details"]]
        result["vpn_read"] = bool(fields.get("vpn_read"))
    if config.get("collect_routes", True):
        # The count only: the snapshot is stored when it is read.
        result["route_count"] = fields["route_count"]
        result["routes_read"] = bool(fields.get("routes_read"))


def _cli_poll_reset(host_ids: Iterable[int]) -> None:
    """Make the CLI part of these hosts due (a manual poll reads it)."""
    for host_id in host_ids:
        _CLI_POLL_STATE.pop(host_id, None)


# Exponential backoff for hosts whose polls raise or time out. Each attempt
# holds a semaphore slot and an executor thread for the full per-host timeout;
# without backoff a dead host burns that every cycle. A skipped poll is stored
# as a failed poll (_backoff_skip_text), as the failed attempts are, so down
# detection and SLA see one row per interval. host_id ->
# [consecutive_failures, cycles_to_skip]. Manual polls (force=True) bypass the
# skip; any successful poll clears the entry.
_POLL_BACKOFF: dict[int, list[int]] = {}
_POLL_BACKOFF_MAX_SKIP = 8


def _poll_backoff_should_skip(host_id: int) -> bool:
    entry = _POLL_BACKOFF.get(host_id)
    if not entry or entry[1] <= 0:
        return False
    entry[1] -= 1
    return True


def _poll_backoff_record(host_id: int, *, ok: bool) -> None:
    if ok:
        _POLL_BACKOFF.pop(host_id, None)
        return
    failures = _POLL_BACKOFF.get(host_id, [0, 0])[0] + 1
    # 1st failure retries next cycle; from the 2nd on skip 1, 2, 4, ... cycles.
    skip = 0 if failures < 2 else min(2 ** (failures - 2), _POLL_BACKOFF_MAX_SKIP)
    _POLL_BACKOFF[host_id] = [failures, skip]


def _backoff_skip_text(host_id: int) -> str:
    """The ``poll_error`` of a poll the backoff skipped."""
    failures, left = _POLL_BACKOFF.get(host_id, [0, 0])
    retry = "at its next interval" if left <= 0 else f"in {left + 1} intervals"
    return f"Not polled: its last {failures} polls failed; it is tried again {retry}"


def _ping_decides_down(host: dict, result: dict, *, cli_answered: bool) -> bool:
    """Whether a ping with no reply fails this poll (the
    ``icmp_down_detection`` setting): the host gave no other sign of life.

    Not when SNMP read anything (CPU, memory, uptime, an interface table, a
    UPS state), an SSH session was read, or an OPNsense source's API gave
    its health. Not for a host the FDM poller reads either
    (``hosts.fdm_api_enabled``): its state comes from that poller, and this
    one would flip it back and forth."""
    if not state.MONITORING_CONFIG.get("icmp_down_detection", state.MONITORING_DEFAULTS["icmp_down_detection"]):
        return False
    if cli_answered or host.get("fdm_api_enabled"):
        return False
    snmp_answered = (
        any(result.get(key) is not None for key in ("cpu_percent", "memory_percent", "uptime_seconds"))
        or bool(result.get("if_up_count"))
        or bool(result.get("if_details"))
        or bool(result.get("ups"))
    )
    return not snmp_answered and not result.get("opnsense_health")


def poll_failure_text(err: BaseException) -> str:
    """The ``poll_error`` stored for a poll that timed out or raised: the
    timeout as such, else the error's type only (its text, which may hold
    device output, stays in the server log)."""
    if isinstance(err, TimeoutError):
        return f"Poll timed out ({_exc_text(err)})"
    return f"Poll failed ({type(err).__name__}); see the server log"


def failed_poll_result(host_id: int, error: str) -> dict:
    """The result stored for a poll that did not happen: one that timed out
    or raised, or one the failure backoff skipped. A failed poll that read
    nothing: it counts towards ``host_down_after_polls`` and SLA like a
    poll that got no answer, and raises or resolves no value alert."""
    result = _blank_poll_result(host_id)
    result["poll_status"] = "error"
    result["poll_error"] = str(error)[:500]
    return result


def _blank_poll_result(host_id: int) -> dict:
    """A poll result with nothing read yet (status ``ok``)."""
    return {
        "host_id": host_id,
        "cpu_percent": None,
        "memory_percent": None,
        "memory_used_mb": None,
        "memory_total_mb": None,
        "uptime_seconds": None,
        "if_up_count": 0,
        "if_down_count": 0,
        "if_admin_down": 0,
        "if_details": [],
        "vpn_tunnels_up": 0,
        "vpn_tunnels_down": 0,
        "vpn_details": [],
        "route_count": 0,
        "route_snapshot": "",
        # Whether the CLI part read (or carried) the VPN and route fields:
        # their 0 defaults also stand for "not read".
        "vpn_read": False,
        "routes_read": False,
        "poll_status": "ok",
        "poll_error": "",
        "response_time_ms": None,
        "packet_loss_pct": None,
        # ICMP is an independent liveness probe - it never gates SNMP or
        # SSH polling.  Recording icmp_alive separately lets the UI show
        # "pings fine but SNMP broken" as a distinct state, which is the
        # exact signal an operator needs when triaging a misconfigured
        # SNMPv3 setup on (eg) a Cisco FTD.
        "icmp_alive": None,
        "icmp_rtt_ms": None,
    }


def _apply_cli_readings(result: dict, outputs: dict) -> None:
    """Keep the original session row and distinguish a measured total from a line count."""
    vpn_text = outputs.get("vpn") or ""
    for line in vpn_text.strip().splitlines():
        parts = line.split()
        if len(parts) < 3 or line.lower().strip().startswith(("dst", "---", "status")):
            continue
        for word in parts:
            if word.lower() in {"qm_idle", "active", "established"}:
                status = "up"
            elif word.lower() in {"mm_no_state", "mm_key_exch", "deleted", "down", "inactive"}:
                status = "down"
            else:
                continue
            result[f"vpn_tunnels_{status}"] += 1
            result["vpn_details"].append({"peer": parts[0], "status": status, "raw": line.strip()})
            break
    result["vpn_read"] = "vpn" in outputs

    # Preserve monitoring's full-table fallback. It counts non-header lines,
    # which can include command errors, so it cannot verify a fix.
    total = outputs.get("route_summary_count")
    result["route_snapshot"], result["route_count"] = assemble_route_text(
        str(outputs.get("routes_full") or ""), str(outputs.get("routes_vrf") or ""), total,
    )
    result["routes_read"] = "route_summary_count" in outputs
    result["route_count_measured"] = type(total) is int and total >= 0


async def _poll_host_monitoring(host: dict, cred: dict, snmp_cfg: dict) -> dict:
    """Poll a single host for CPU, memory, interfaces, VPN, and routes via SNMP + SSH."""
    import netmiko
    from routes.crypto import decrypt

    result = _blank_poll_result(host["id"])
    result["poll_started_at"] = datetime.now(UTC).isoformat()

    poll_start = time.monotonic()

    # ── ICMP liveness probe (runs in parallel with SNMP/SSH) ──
    icmp_cfg = state.MONITORING_CONFIG
    icmp_task = None
    if ICMP_AVAILABLE and icmp_cfg.get("icmp_enabled", True):
        icmp_task = asyncio.create_task(
            ping_host(
                host["ip_address"],
                count=int(icmp_cfg.get("icmp_count", 3)),
                timeout=float(icmp_cfg.get("icmp_timeout_seconds", 2.0)),
                privileged=bool(icmp_cfg.get("icmp_privileged", False)),
            )
        )

    # ── SNMP polling for CPU, memory, interfaces ──
    # Skip SNMP entirely for icmp_only hosts: they're declared at onboarding
    # as ping-only, so issuing v3 walks against them would just produce a
    # cycle of timeouts and noisy log lines.
    is_icmp_only_host = host.get("device_type") == "icmp_only"
    remote_oid_map = host.get(_REMOTE_OID_MAP_KEY)
    # The one SNMP engine of this poll (below), closed when the poll ends.
    snmp_engine = None
    if PYSMNP_AVAILABLE and snmp_cfg.get("enabled") and not is_icmp_only_host:
        try:
            from netcontrol.routes.metrics_engine import resolve_oids_for_device

            device_type = host.get("device_type", "cisco_ios")
            # Every request of the poll goes through one engine: building one
            # costs about 90 ms of CPU on the event loop, and an SNMPv3 device
            # is discovered once instead of once per walk. Never shared with
            # another device. The secrets are resolved once for all of them.
            snmp_engine = SnmpEngine()
            if remote_oid_map is None:
                snmp_cfg = await _resolve_snmp_secrets(snmp_cfg)
            # An APC card's SNMP agent is small: it answers SNMPv3 slowly and
            # holds few requests, and loses some of the walks below when they
            # are sent together, and the UPS state with them. A UPS is asked
            # one request at a time.
            one_at_a_time = device_type == apc_snmp.STATUS_KIND
            snmp_turn = asyncio.Lock()
            snmp_errors: list[str] = []

            async def _in_turn(request: Callable[[], Awaitable[tuple[dict, str | None]]]) -> dict:
                """One request to a UPS card at a time, and none after one it
                did not answer: each would wait out one more timeout."""
                async with snmp_turn:
                    if SNMP_TIMEOUT_ERROR in snmp_errors:
                        return {}
                    values, error = await request()
                    if error:
                        snmp_errors.append(error)
                    return values

            incomplete_walks: set[str] = set()

            async def _walk(oid: str) -> dict:
                rows, complete = await _walk_table(oid, 500)
                if not complete:
                    incomplete_walks.add(oid)
                return rows

            async def _walk_table(oid: str, cap: int = health_checks.WALK_MAX_ROWS) -> tuple[dict, bool]:
                """A walk and whether it ran to its end: a table cut short by
                a timeout, or by the row cap (the walk stops there without an
                error), must not read as rows that left it. ``cap``: the
                health walks' cap, or a reader's own (hardware components)."""
                if not one_at_a_time:
                    rows, error = await _snmp_walk(
                        host["ip_address"], 5.0, snmp_cfg, oid, max_rows=cap, return_errors=True, engine=snmp_engine
                    )
                else:
                    errors_before = len(snmp_errors)
                    rows = await _in_turn(
                        lambda: _snmp_walk(
                            host["ip_address"], 5.0, snmp_cfg, oid, max_rows=cap, return_errors=True, engine=snmp_engine
                        )
                    )
                    error = snmp_errors[-1] if len(snmp_errors) > errors_before else None
                return rows, health_checks.walk_complete(rows, error, cap)

            async def _get(oids: tuple[str, ...]) -> dict:
                return await _in_turn(
                    lambda: _snmp_get_values(host["ip_address"], 5.0, snmp_cfg, oids, engine=snmp_engine)
                )

            # Resolve vendor-specific OIDs (DB overrides → built-in map → fallback)
            oid_map = dict(remote_oid_map) if remote_oid_map is not None else await resolve_oids_for_device(device_type)
            cpu_oid = oid_map.get("cpu_oid", "1.3.6.1.4.1.9.9.109.1.1.1.1.8")
            cpu_old_oid = "1.3.6.1.4.1.9.2.1.58.0"  # avgBusy5 (Cisco legacy fallback)
            mem_used_oid = oid_map.get("mem_used_oid", "1.3.6.1.4.1.9.9.48.1.1.1.5")
            mem_free_oid = oid_map.get("mem_free_oid", "1.3.6.1.4.1.9.9.48.1.1.1.6")
            mem_total_oid = oid_map.get("mem_total_oid", "")
            uptime_oid = oid_map.get("uptime_oid", "1.3.6.1.2.1.1.3")

            # Interface OIDs are standard MIB-II / IF-MIB - vendor-independent
            if_oper_status_oid = "1.3.6.1.2.1.2.2.1.8"  # ifOperStatus
            if_admin_status_oid = "1.3.6.1.2.1.2.2.1.7"  # ifAdminStatus
            if_name_oid = "1.3.6.1.2.1.31.1.1.1.1"  # ifName
            if_descr_oid = "1.3.6.1.2.1.2.2.1.2"  # ifDescr
            if_high_speed_oid = "1.3.6.1.2.1.31.1.1.1.15"  # ifHighSpeed
            if_hc_in_oid = "1.3.6.1.2.1.31.1.1.1.6"  # ifHCInOctets
            if_hc_out_oid = "1.3.6.1.2.1.31.1.1.1.10"  # ifHCOutOctets

            # Interface error/discard counter OIDs (IF-MIB)
            if_in_errors_oid = "1.3.6.1.2.1.2.2.1.14"  # ifInErrors
            if_out_errors_oid = "1.3.6.1.2.1.2.2.1.20"  # ifOutErrors
            if_in_discards_oid = "1.3.6.1.2.1.2.2.1.13"  # ifInDiscards
            if_out_discards_oid = "1.3.6.1.2.1.2.2.1.19"  # ifOutDiscards

            # Build walk list - skip empty OIDs
            async def _empty_walk():
                return {}

            # A scalar given with its .0 instance (Fortinet's) is walked from
            # its object OID: a walk of x.0 itself returns nothing.
            cpu_old_oid = cpu_memory.walk_oid(cpu_old_oid)
            cpu_oid, mem_used_oid, mem_free_oid, mem_total_oid = (
                cpu_memory.walk_oid(oid) for oid in (cpu_oid, mem_used_oid, mem_free_oid, mem_total_oid)
            )
            # Which rows are processors or RAM, and the RAM row's unit.
            extra_oids = cpu_memory.extra_walks(oid_map)

            # The interface columns: a big chassis is read whole up to
            # IF_WALK_MAX_ROWS, and a table cut there is said in the poll.
            # The alias and type, the CRC errors and the broadcast and
            # multicast packets follow (interface_choices.EXTRA_COLUMNS).
            if_columns = (
                if_oper_status_oid,
                if_admin_status_oid,
                if_name_oid,
                if_descr_oid,
                if_high_speed_oid,
                if_hc_in_oid,
                if_hc_out_oid,
                if_in_errors_oid,
                if_out_errors_oid,
                if_in_discards_oid,
                if_out_discards_oid,
                *interface_choices.EXTRA_COLUMNS.values(),
            )
            walk_targets = [
                _walk(cpu_oid) if cpu_oid else _empty_walk(),
                _walk(cpu_old_oid),
                _walk(mem_used_oid) if mem_used_oid else _empty_walk(),
                _walk(mem_free_oid) if mem_free_oid else _empty_walk(),
                _walk(mem_total_oid) if mem_total_oid else _empty_walk(),
                _walk(uptime_oid),
                *(_walk(oid) for oid in extra_oids),
            ]
            walk_results, if_walks = await asyncio.gather(
                asyncio.gather(*walk_targets),
                asyncio.gather(*(_walk_table(oid, IF_WALK_MAX_ROWS) for oid in if_columns)),
            )
            # When the counters were read: the interface rates are measured
            # read to read, not to when the result is processed.
            result["read_at"] = datetime.now(UTC).isoformat()

            cpu_vals = walk_results[0]
            cpu_old_vals = walk_results[1]
            mem_used_vals = walk_results[2]
            mem_free_vals = walk_results[3]
            mem_total_vals = walk_results[4]
            uptime_vals = walk_results[5]
            extra_vals = dict(zip(extra_oids, walk_results[6:], strict=True))
            if_rows = [rows for rows, _complete in if_walks]
            if not if_walks[0][1]:
                # The operational status walk may time out before the row cap.
                result["if_table_incomplete"] = True
            (
                if_oper,
                if_admin,
                if_names,
                if_descrs,
                if_speeds,
                hc_in,
                hc_out,
                if_in_errs,
                if_out_errs,
                if_in_disc,
                if_out_disc,
            ) = if_rows[:11]
            extra_columns = {
                key: by_last_index(rows)
                for key, rows in zip(interface_choices.EXTRA_COLUMNS, if_rows[11:], strict=True)
            }
            if any(len(rows) >= IF_WALK_MAX_ROWS for rows, _complete in if_walks):
                result["poll_error"] = if_walk_cut_text(IF_WALK_MAX_ROWS)
                LOGGER.warning(
                    "monitoring: interface table of %s cut at %d rows",
                    host["ip_address"],
                    IF_WALK_MAX_ROWS,
                )

            # CPU: the mean of the processor rows, each row kept.
            processor_oid = cpu_oid
            cpu_percent, per_cpu = cpu_memory.read_cpu(cpu_oid, cpu_vals, extra_vals)
            if cpu_percent is None:
                processor_oid = cpu_old_oid
                cpu_percent, per_cpu = cpu_memory.read_cpu(cpu_old_oid, cpu_old_vals, extra_vals)
            if cpu_percent is not None:
                result["cpu_percent"] = cpu_percent
                result[cpu_memory.PER_CPU_KEY] = per_cpu
                if not incomplete_walks.intersection((processor_oid, cpu_memory.JNX_OPERATING_DESCR)):
                    result["cpu_complete_oid"] = processor_oid
            elif cpu_vals or cpu_old_vals:
                LOGGER.warning(
                    "monitoring: no processor row in the CPU walk of %s (oid %s)", host["ip_address"], cpu_oid
                )

            # Memory: the RAM row (netcontrol/cpu_memory.py for each vendor's shape).
            memory = cpu_memory.read_memory(oid_map, mem_used_vals, mem_free_vals, mem_total_vals, extra_vals)
            if memory:
                result.update(memory)
            elif mem_used_vals:
                LOGGER.warning(
                    "monitoring: no memory row in the walks of %s (oid %s)",
                    host["ip_address"],
                    mem_used_oid,
                )

            # Uptime
            if uptime_vals:
                try:
                    ticks = int(next(iter(uptime_vals.values())))
                    result["uptime_seconds"] = ticks // 100
                except (ValueError, TypeError, StopIteration) as exc:
                    LOGGER.warning(
                        "monitoring: bad uptime value from %s (oid %s): %s",
                        host["ip_address"],
                        uptime_oid,
                        redact_value(str(exc)),
                    )

            # Interface details
            effective_names = if_names or if_descrs
            name_map = {idx: str(val) for idx, val in by_last_index(effective_names, first_wins=False).items()}

            # Each column keyed by ifIndex once: a per-interface scan of every
            # column was quadratic and ran on the event loop each poll.
            columns = {
                "ifHighSpeed": by_last_index(if_speeds),
                "ifHCInOctets": by_last_index(hc_in),
                "ifHCOutOctets": by_last_index(hc_out),
                "ifInErrors": by_last_index(if_in_errs),
                "ifOutErrors": by_last_index(if_out_errs),
                "ifInDiscards": by_last_index(if_in_disc),
                "ifOutDiscards": by_last_index(if_out_disc),
                **extra_columns,
            }
            # A device without the 64-bit octet counters (or without
            # ifHighSpeed) on some interface: its 32-bit ifInOctets /
            # ifOutOctets and ifSpeed, walked only then.
            oper_indexes = set(by_last_index(if_oper))
            if oper_indexes and not oper_indexes <= (
                set(columns["ifHCInOctets"]) & set(columns["ifHCOutOctets"]) & set(columns["ifHighSpeed"])
            ):
                fallback = await asyncio.gather(
                    *(_walk_table(oid, IF_WALK_MAX_ROWS) for oid in interface_choices.FALLBACK_COLUMNS.values())
                )
                for key, (rows, _complete) in zip(interface_choices.FALLBACK_COLUMNS, fallback, strict=True):
                    columns[key] = by_last_index(rows)

            def _column_value(column: str, idx: str) -> int | None:
                """The column's value for ``idx``; None when the walk did not
                return it or it is not a number. A counter left None gives no
                rate and leaves the stored counter (never a 0, which would
                make the next poll's delta the whole counter)."""
                if idx not in columns[column]:
                    return None
                try:
                    return int(columns[column][idx])
                except (ValueError, TypeError) as exc:
                    LOGGER.debug(
                        "monitoring: bad %s value from %s for ifIndex %s: %s",
                        column,
                        host["ip_address"],
                        idx,
                        str(exc),
                    )
                    return None

            if_details = []
            socket_interfaces: dict[str, dict[str, str]] = {}
            for oid, val in if_oper.items():
                idx = oid.rsplit(".", 1)[-1] if "." in oid else ""
                if not idx:
                    continue
                oper = int(val) if val else 0
                admin_oid = if_admin_status_oid + "." + idx
                admin_val = if_admin.get(admin_oid)
                admin = int(admin_val) if admin_val else 0

                iface_name = name_map.get(idx, f"ifIndex-{idx}")
                speed_mbps = _column_value("ifHighSpeed", idx) or 0
                if not speed_mbps and idx in columns.get("ifSpeed", {}):
                    # ifSpeed is in bits per second.
                    speed_mbps = (_column_value("ifSpeed", idx) or 0) // 1_000_000
                in_octets = _column_value("ifHCInOctets", idx)
                out_octets = _column_value("ifHCOutOctets", idx)
                counter_width = 64
                if (in_octets is None or out_octets is None) and idx in columns.get("ifInOctets", {}):
                    in_octets = _column_value("ifInOctets", idx)
                    out_octets = _column_value("ifOutOctets", idx) if idx in columns.get("ifOutOctets", {}) else None
                    counter_width = 32

                if device_type == cato_snmp.STATUS_KIND:
                    # Preserve unknown IF-MIB states before the generic up/down grouping.
                    socket_interfaces[idx] = cato_snmp.interface_reading(admin, oper, in_octets, out_octets)
                status_str = "up" if oper == 1 else ("admin_down" if admin == 2 else "down")
                if status_str == "up":
                    result["if_up_count"] += 1
                elif status_str == "admin_down":
                    result["if_admin_down"] += 1
                else:
                    result["if_down_count"] += 1

                if_details.append(
                    {
                        "if_index": int(idx),
                        "name": iface_name,
                        "status": status_str,
                        "speed_mbps": speed_mbps,
                        "in_octets": in_octets,
                        "out_octets": out_octets,
                        "in_errors": _column_value("ifInErrors", idx),
                        "out_errors": _column_value("ifOutErrors", idx),
                        "in_discards": _column_value("ifInDiscards", idx),
                        "out_discards": _column_value("ifOutDiscards", idx),
                        **interface_choices.extra_fields(
                            {key: columns[key].get(idx) for key in interface_choices.EXTRA_COLUMNS},
                            counter_width,
                        ),
                    }
                )

            result["if_details"] = if_details

            # State-based health (netcontrol/health_checks.py): hardware
            # modules, power supplies, fans, temperature, BGP peers, OSPF
            # neighbors, HA / redundancy units and links, VRRP / HSRP groups,
            # one walk of each status table the device type has, names only
            # for the items down. Not asked of a device that answered none of
            # the walks above: it would only wait out more timeouts.
            if uptime_vals or if_oper:
                # The checks' memory (peers and neighbors seen up, HA roles)
                # is loaded once per process and saved when it changed
                # (netcontrol/health_memory.py), so it survives a restart. A
                # remote poller keeps it in its own process only.
                if remote_oid_map is None:
                    await health_memory.ensure_loaded()

                # A Cisco switch's spanning tree is read per VLAN, each in its
                # own community / SNMPv3 context (netcontrol/layer2_health.py).
                def _get_in_vlan(vlan_id: int) -> snmp_health.Get:
                    vlan_cfg = layer2_health.vlan_snmp_config(snmp_cfg, vlan_id)

                    async def _vlan_get(oids: tuple[str, ...]) -> dict:
                        return (await _snmp_get_values(host["ip_address"], 5.0, vlan_cfg, oids, engine=snmp_engine))[0]

                    return _vlan_get

                health_get = layer2_health.VlanGet(_get, _get_in_vlan)
                # The plan is the device type's (its device definition's when
                # it has one); a remote poller's work gives it the plan.
                result.update(
                    await health_checks.read_health(
                        host["id"], device_type, health_get, _walk_table, host.get(health_checks.REMOTE_PLAN_KEY)
                    )
                )
                if remote_oid_map is None:
                    await health_memory.flush(host["id"])
                # Port-channel member counts on the interface rows.
                layer2_health.annotate_interfaces(if_details, result.get(layer2_health.AGGREGATES_KEY))
                # IP SLA round trip, jitter, loss and MOS per operation, and
                # temperature, voltage and current sensor readings
                # (netcontrol/measured_values.py): series and rule metrics.
                result.update(await measured_values.read_in_poll(host["id"], device_type, _get, _walk_table))
            # The reads below keep their state in the database: not by a
            # remote poller (_REMOTE_OID_MAP_KEY).
            if (uptime_vals or if_oper) and remote_oid_map is None:
                # Hardware components with serials (netcontrol/hardware_components.py):
                # at most every few hours, sooner after a module or restart
                # event; read and stored here, never raised.
                await hardware_components.collect_in_poll(host, device_type, _get, _walk_table)
                # Wireless controllers (netcontrol/wireless_health.py): their
                # access points, clients and channel use, on their own cadence.
                wireless = await wireless_health.collect_in_poll(host, _walk_table)
                if wireless is not None:
                    result[wireless_health.RESULT_KEY] = wireless
                # QoS class statistics (netcontrol/qos_health.py): Cisco IOS /
                # IOS XE, on their own cadence; never fails the poll.
                qos = await qos_health.read_in_poll(host["id"], device_type, _get, _walk_table, if_details)
                if qos is not None:
                    result[qos_health.RESULT_KEY] = qos
                    # Its counters and drop streaks survive a restart.
                    await health_memory.flush(host["id"])

            # Custom OID profiles (netcontrol/custom_oids.py): GETs of the
            # scalars and walks of the tables of the profiles that apply to
            # the host (by assignment, device type or the vendor of its OID
            # set), or of the entries a remote poller's work gave it; never
            # fails the poll.
            if uptime_vals or if_oper:
                result.update(
                    await custom_oids.read_for_host(
                        host, device_type, str(oid_map.get("vendor") or ""), _get, _walk_table
                    )
                )

            # An APC UPS: its battery, output and identity (PowerNet-MIB).
            if device_type == apc_snmp.STATUS_KIND:
                result["ups"] = await apc_snmp.read_ups_status(_get, _walk)
                if not result["ups"]:
                    # No state is no alerts and no UPS firmware row: say why.
                    LOGGER.warning(
                        "monitoring: no UPS state read from %s over SNMP: %s",
                        host.get("hostname", host["ip_address"]),
                        redact_value(
                            snmp_errors[-1] if snmp_errors else "the card answered none of the PowerNet-MIB objects"
                        ),
                    )
            # A UPS or power strip of another maker (netcontrol/power_units.py):
            # the same state, from the standard UPS-MIB or the maker's own MIB.
            elif device_type in power_units.DEVICE_TYPES and (uptime_vals or if_oper):
                result["ups"] = await power_units.read_status(device_type, _get, _walk_table)
            # Cato's interface extension uses the same ifIndex as IF-MIB.
            elif device_type == cato_snmp.STATUS_KIND and (uptime_vals or if_oper):
                result[cato_snmp.RESULT_KEY] = await cato_snmp.read_socket_status(
                    _get, _walk_table, interfaces=socket_interfaces
                )
            # A Synology NAS: system, disk, RAID / volume, expansion unit and
            # HA state (Synology MIBs). Not asked of a NAS that answered none
            # of the walks above.
            elif device_type == synology_snmp.STATUS_KIND and (uptime_vals or if_oper):
                result[synology_snmp.RESULT_KEY] = await synology_snmp.read_nas_status(_get, _walk_table)
                if not result[synology_snmp.RESULT_KEY]:
                    LOGGER.warning(
                        "monitoring: no NAS state read from %s over SNMP: the device answered none of the "
                        "Synology MIB objects",
                        host.get("hostname", host["ip_address"]),
                    )
            # A storage system of another maker (netcontrol/storage_units.py):
            # its pools, volumes, drives and space in the same state.
            elif device_type in storage_units.DEVICE_TYPES and (uptime_vals or if_oper):
                result[storage_units.RESULT_KEY] = await storage_units.read_status(device_type, _get, _walk_table)

        except Exception as exc:
            LOGGER.warning(
                "monitoring: SNMP poll failed for %s: %s",
                host.get("hostname", host["ip_address"]),
                redact_value(str(exc)),
            )
        finally:
            if snmp_engine is not None:
                snmp_engine.close_dispatcher()

    # ── SSH polling for VPN and routes ──
    # Not for a host that is only pinged, nor for a platform with no command
    # line (an Aruba Instant On switch): it is polled over SNMP alone. Read
    # every cli_poll_interval_seconds, not every poll (_cli_poll_due); between
    # reads the last one is carried forward. A host whose SNMP did not answer
    # is read every poll: the SSH session is then all that marks it up or down.
    cli_host = bool(cred) and supports_cli(host.get("device_type"))
    snmp_answered = result["cpu_percent"] is not None or result["if_up_count"] > 0
    cli_now = time.monotonic()
    # An SSH session that was read this poll: the host answered.
    cli_answered = False
    if cli_host and snmp_answered and not _cli_poll_due(host["id"], cli_now, host.get(_EFFECTIVE_INTERVAL_KEY)):
        _carry_cli_result(host["id"], result)
    elif cli_host:
        try:

            def _ssh_poll():
                device = {
                    "device_type": host.get("device_type", "cisco_ios"),
                    "host": host["ip_address"],
                    "username": cred["username"],
                    "password": decrypt(cred["password"]),
                    "secret": decrypt(cred.get("secret", "")),
                    "conn_timeout": 15,
                    "timeout": 30,
                    # Cap the whole SSH session. asyncio.wait_for can't kill the
                    # worker thread this runs in, so a wedged command must be
                    # bounded here too or it leaks a thread past the poll.
                    "session_timeout": 45,
                }
                # Per-command read ceiling: a command that connects but never
                # returns a prompt fails fast instead of burning the full
                # netmiko retry cycle.
                read_timeout = 20
                net_connect = netmiko.ConnectHandler(**device)
                try:
                    if device["secret"]:
                        net_connect.enable()
                    outputs = {}
                    routes_read_in_full = False

                    # VPN health
                    if state.MONITORING_CONFIG.get("collect_vpn", True):
                        dtype = host.get("device_type", "cisco_ios")
                        if dtype.startswith("cisco_asa") or dtype == "asa":
                            outputs["vpn"] = net_connect.send_command(
                                "show vpn-sessiondb summary", read_timeout=read_timeout
                            )
                        else:
                            outputs["vpn"] = net_connect.send_command(
                                "show crypto isakmp sa", read_timeout=read_timeout
                            )

                    # Route table: the cheap summary runs every tick; the full
                    # table (route_snapshot + churn hash) is only pulled when the
                    # summary count moves or the slow cadence elapses. Unparseable
                    # summaries fall back to pulling the full table every tick.
                    if state.MONITORING_CONFIG.get("collect_routes", True):
                        commands = _route_table_commands(str(host.get("device_type") or "cisco_ios"))
                        summary_count = None
                        if commands.summary:
                            outputs["routes"] = net_connect.send_command(commands.summary, read_timeout=read_timeout)
                            summary_count = _parse_route_summary_count(outputs["routes"])
                        outputs["route_summary_count"] = summary_count
                        full_interval = float(state.MONITORING_CONFIG.get("route_full_interval_seconds", 900))
                        last_full_ts, last_count = _ROUTE_POLL_STATE.get(host["id"], (0.0, None))
                        now = time.monotonic()
                        need_full = (
                            summary_count is None
                            or last_count is None
                            or summary_count != last_count
                            or full_interval <= 0
                            or (now - last_full_ts) >= full_interval
                        )
                        if need_full:
                            # The VRF tables too, for the path trace. Best-effort:
                            # a device that rejects the command keeps the global table.
                            outputs["routes_full"], outputs["routes_vrf"] = read_full_route_tables(
                                net_connect, commands, read_timeout
                            )
                            _ROUTE_POLL_STATE[host["id"]] = (now, summary_count)
                            routes_read_in_full = True
                        else:
                            _ROUTE_POLL_STATE[host["id"]] = (last_full_ts, summary_count)

                    # DHCP pools of a Cisco IOS / IOS XE DHCP server (netcontrol/dhcp_pools.py).
                    if dhcp_pools.enabled() and dhcp_pools.ios_reads_pools(host.get("device_type")):
                        outputs["dhcp_pools"] = net_connect.send_command(
                            dhcp_pools.IOS_COMMAND, read_timeout=read_timeout
                        )

                    # The routing state the route table does not show
                    # (netcontrol/routing_state.py), with the full route table
                    # and on this session. Last and bounded: it may use what
                    # is left of half the poll's ceiling, so it cannot cost
                    # the poll its other reads.
                    if routes_read_in_full:
                        budget = min(
                            _ROUTING_STATE_BUDGET_SECONDS,
                            _poll_settings()[1] / 2 - (time.monotonic() - poll_start),
                        )
                        try:
                            outputs["routing_state"] = read_routing_state(
                                net_connect,
                                str(host.get("device_type") or "cisco_ios"),
                                read_timeout,
                                budget_seconds=budget,
                                max_chars=_ROUTING_STATE_MAX_CHARS,
                            )
                        except Exception:  # noqa: BLE001 - the poll keeps what it read
                            LOGGER.debug("monitoring: routing state not read", exc_info=True)

                    return outputs
                finally:
                    # A read-timeout mid-command otherwise abandons the SSH
                    # socket + paramiko transport thread until GC — one leaked
                    # session per failing host per poll cycle on a flaky fleet.
                    try:
                        net_connect.disconnect()
                    except Exception:
                        LOGGER.debug("monitoring: SSH disconnect failed", exc_info=True)

            # A session can hold its thread for the whole per-host timeout:
            # the dedicated pool, not the one logins and short calls share.
            ssh_outputs = await run_long_blocking("ssh", _ssh_poll)

            _apply_cli_readings(result, ssh_outputs)
            if "dhcp_pools" in ssh_outputs:
                # Only on a CLI read: the polls between store and clear nothing.
                parsed_pools = dhcp_pools.parse_ios_dhcp_pools(str(ssh_outputs["dhcp_pools"] or ""))
                if parsed_pools is not None:
                    result[dhcp_pools.POOLS_KEY] = parsed_pools
            if ssh_outputs.get("routing_state") is not None:
                # Only on a full route read; stored with the poll (_ROUTING_STATE_KEY).
                # Empty: a platform with nothing to read, stored as unknown.
                result[_ROUTING_STATE_KEY] = ssh_outputs["routing_state"]
            _CLI_POLL_STATE[host["id"]] = (cli_now, {key: result[key] for key in _CLI_RESULT_KEYS})
            cli_answered = True

        except Exception as exc:
            # The next poll reads again; nothing stale is carried meanwhile.
            _CLI_POLL_STATE.pop(host["id"], None)
            LOGGER.warning(
                "monitoring: SSH poll failed for %s: %s",
                host.get("hostname", host["ip_address"]),
                redact_value(str(exc)),
            )
            if result["cpu_percent"] is None and result["if_up_count"] == 0:
                result["poll_status"] = "error"
                result["poll_error"] = str(exc)[:500]

    # ── Cisco IPsec tunnels read over SNMP (netcontrol/ipsec_health.py): when
    # that read has a state it fills the VPN fields, over the CLI read ──
    ipsec_health.apply_to_result(result, bool(state.MONITORING_CONFIG.get("collect_vpn", True)))

    # ── An OPNsense firewall's health over its API (no SNMP profile needed);
    # not by a remote poller (central holds the API key) ──
    if remote_oid_map is None:
        await opnsense_health_poll.add_to_poll(host, result)
        # REST pollers (netcontrol/rest_pollers.py): JSON endpoint values as
        # custom metrics, after the custom OIDs; central only (the secret
        # stays here); never fails the poll.
        await rest_pollers.add_to_poll(host, result)

    # ── ICMP results: real RTT + loss override the wall-clock placeholder ──
    icmp_result = None
    if icmp_task is not None:
        try:
            icmp_result = await icmp_task
        except Exception as exc:
            LOGGER.warning(
                "monitoring: ICMP probe failed for %s: %s",
                host.get("hostname", host["ip_address"]),
                redact_value(str(exc)),
            )

    if icmp_result is not None:
        result["icmp_alive"] = icmp_result["alive"]
        result["icmp_rtt_ms"] = icmp_result["rtt_ms"]
        result["response_time_ms"] = icmp_result["rtt_ms"]
        result["packet_loss_pct"] = icmp_result["packet_loss_pct"]
        # A ping with no reply fails the poll of a host that has nothing else
        # to tell it is up, so the availability state machine flips it to
        # "down": always for an ICMP-only host, and for any other host that
        # gave no SNMP, SSH or API answer (_ping_decides_down). The second
        # only when the ping ran: a ping that could not be sent (no socket
        # permission, a bad address) says nothing about the host.
        if not icmp_result["alive"] and (
            host.get("device_type") == "icmp_only"
            or (not icmp_result["error"] and _ping_decides_down(host, result, cli_answered=cli_answered))
        ):
            result["poll_status"] = "error"
            result["poll_error"] = icmp_result["error"] or "host did not respond to ICMP"
    else:
        # ICMP disabled or icmplib missing - fall back to the prior wall-clock
        # signal so dashboards built on response_time_ms keep working.
        poll_elapsed = (time.monotonic() - poll_start) * 1000  # ms
        result["response_time_ms"] = round(poll_elapsed, 2)
        result["packet_loss_pct"] = 100.0 if result["poll_status"] == "error" else 0.0

    # A CLI-only poll has no SNMP counter timestamp. Stamp it at the
    # collector, before any queueing, buffering or alert processing.
    result.setdefault("read_at", datetime.now(UTC).isoformat())
    return result


# The vendor states a poll result may carry, with their built-in alerts:
# (result key, the checks a state raises, the alerts it clears, the dedup key
# of one). An APC UPS: on battery, battery low / failed / to replace, output
# off or on bypass, overload, battery temperature (its traps use the same
# keys). An OPNsense firewall read over its API: a nearly full file system, a
# state table near its limit. A Synology NAS: system, power, fans,
# temperature, disks, RAID / volumes, expansion units, HA cluster. A Cato
# Socket: enabled WAN interfaces down, keyed individually by ifIndex.
_VENDOR_ALERTS: tuple[
    tuple[
        str,
        Callable[[dict], list[dict[str, Any]]],
        Callable[[dict, list[dict[str, Any]]], list[str]],
        Callable[[int, str], str],
    ],
    ...,
] = (
    ("ups", power_units.alert_checks, power_units.cleared_alerts, power_units.alert_dedup_key),
    (
        "opnsense_health",
        opnsense_health.firewall_alert_checks,
        opnsense_health.firewall_cleared_alerts,
        opnsense_health.alert_dedup_key,
    ),
    (
        synology_snmp.RESULT_KEY,
        synology_snmp.alert_checks,
        synology_snmp.cleared_alerts,
        synology_snmp.alert_dedup_key,
    ),
    (cato_snmp.RESULT_KEY, cato_snmp.alert_checks, cato_snmp.cleared_alerts, cato_snmp.alert_dedup_key),
)


def _metric_value_from_poll(res: dict, metric: str) -> float | None:
    """Extract a metric value from a poll result dict."""
    metric_map = {
        "cpu": res.get("cpu_percent"),
        "memory": res.get("memory_percent"),
        "interface_down": float(res.get("if_down_count", 0)),
        "vpn_down": float(res.get("vpn_tunnels_down", 0)),
        "route_count": float(res.get("route_count", 0)),
        "if_up": float(res.get("if_up_count", 0)),
        "uptime": float(res.get("uptime_seconds") or 0),
    }
    if metric in health_checks.METRICS:
        return health_checks.metric_value(res, metric)
    if metric in wireless_health.METRICS:
        return wireless_health.metric_value(res, metric)
    if metric in layer2_health.METRICS:
        return layer2_health.metric_value(res, metric)
    if metric in qos_health.METRICS:
        return qos_health.metric_value(res, metric)
    if metric in measured_values.METRICS:
        return measured_values.metric_value(res, metric)
    if metric in dhcp_pools.METRICS:
        return dhcp_pools.metric_value(res, metric)
    if metric in power_units.UPS_METRICS:
        return power_units.metric_value(res.get("ups"), metric)
    if metric in synology_snmp.METRICS:
        return synology_snmp.metric_value(res.get(synology_snmp.RESULT_KEY), metric)
    if metric in cato_snmp.METRICS:
        return cato_snmp.metric_value(res.get(cato_snmp.RESULT_KEY), metric)
    if metric in opnsense_health.FIREWALL_METRICS:
        return opnsense_health.firewall_metric_value(res.get("opnsense_health"), metric)
    if custom_oids.is_custom_metric(metric):
        # A custom OID profile's value (none when this poll did not read it).
        return (res.get("custom_metrics") or {}).get(metric)
    return metric_map.get(metric)


# The poll's own whole-host values (``_metric_value_from_poll``'s map).
_POLL_METRICS: tuple[str, ...] = ("cpu", "memory", "interface_down", "vpn_down", "route_count", "if_up", "uptime")


def _is_rule_metric(metric: str) -> bool:
    """Whether an alert rule on ``metric`` can ever fire: a value the poll
    reads (``_metric_value_from_poll``), a per-interface metric or a custom
    OID profile's metric. A misspelled metric is none of them."""
    return (
        metric in _POLL_METRICS
        or any(
            metric in names
            for names in (
                health_checks.METRICS,
                wireless_health.METRICS,
                layer2_health.METRICS,
                qos_health.METRICS,
                measured_values.METRICS,
                dhcp_pools.METRICS,
                power_units.UPS_METRICS,
                synology_snmp.METRICS,
                cato_snmp.METRICS,
                opnsense_health.FIREWALL_METRICS,
            )
        )
        or interface_rules.is_interface_metric(metric)
        or custom_oids.is_custom_metric(metric)
        # Read by a collection or a Hyper-V server's report, not a poll (``entity_values``).
        or aci_metrics.is_metric(metric)
        or vsphere_metrics.is_metric(metric)
        or hyperv_metrics.is_metric(metric)
        or bigip_metrics.is_metric(metric)
    )


def _metric_read_from_poll(res: dict, metric: str) -> float | None:
    """The value of ``metric`` the poll actually read; None when it read
    none. ``_metric_value_from_poll`` gives 0 for some values the poll did
    not read (no interface table, no CLI read): a 0 that must not resolve
    an alert. A failed poll read nothing."""
    if res.get("poll_status") != "ok":
        return None
    if metric in ("interface_down", "if_up") and not res.get("if_details"):
        return None
    if metric == "vpn_down" and not res.get("vpn_read"):
        return None
    if metric == "route_count" and not res.get("routes_read"):
        return None
    if metric == "uptime" and res.get("uptime_seconds") is None:
        return None
    return _metric_value_from_poll(res, metric)


# Evaluate a threshold condition (one compare for the poll, interface rules
# and the rule Test).
_check_threshold = alert_rule_conditions.check_threshold


# In-memory equivalent of db.is_alert_suppressed against a preloaded set of
# active suppression rows (db.get_active_alert_suppressions: suppressions,
# repeating ones in an occurrence, and maintenance windows that silence
# alerts): a global row, the host's own or its group's, whose metric is ''
# (all metrics) or this one.
_suppression_active_local = suppression_matches


# The same match for readers outside the poll (the topology status overlay).
suppression_active = _suppression_active_local


# The built-in poll checks that resolve when a poll reads their value and
# finds the condition gone: (metric, alert_type) of their dedup key.
_POLL_STATE_CHECKS: tuple[tuple[str, str], ...] = (
    ("cpu", "threshold"),
    ("memory", "threshold"),
    ("interface_down", "status"),
    ("vpn_down", "status"),
)

# A route table change over the churn threshold (netcontrol/route_monitor.py):
# an event alert per host, resolved an hour after the last change like a
# restart (_resolve_expired_poll_events).
ROUTE_CHURN_METRIC = route_monitor.CHURN_METRIC
ROUTE_CHURN_ALERT_TYPE = route_monitor.CHURN_ALERT_TYPE


_default_cooldown_minutes = state.default_cooldown_minutes


# (host id, rule id) -> the rule's state between polls
# (``alert_rule_conditions.HoldState``): polls in a row at which its
# condition held, for ``consecutive`` (in memory: after a restart a rule
# waits for that many polls again), since when it held, for
# ``duration_minutes`` (also kept in ``alert_rule_holds``, read back after a
# restart), and the previous read of a rate-of-change rule (in memory).
_RULE_STREAKS: dict[tuple[int, int], fix_evidence.PollHold] = {}

# The same for a rule on a per-interface metric: (host id, rule id) ->
# interface name -> polls in a row at which the condition held.
_INTERFACE_RULE_STREAKS: dict[tuple[int, int], dict[str, int]] = {}


def _rule_alert_key(host_id: int, metric: str, rule_id: int) -> str:
    return interface_rules.rule_alert_key(host_id, metric, rule_id)


def _rule_threshold(rule: dict, level: str) -> float | None:
    """The level a rule's alert crossed: its critical level at critical,
    else its value (none for a no-data rule)."""
    if alert_rule_conditions.rule_type(rule) == alert_rule_conditions.RULE_TYPE_NO_DATA:
        return None
    if level == alert_rule_conditions.LEVEL_CRITICAL and rule.get("critical_value") is not None:
        return float(rule["critical_value"])
    return float(rule.get("value") or 0)


def _rule_alert_message(
    rule: dict, value: float | None, level: str, others: dict[str, float | None] | None = None
) -> str:
    """The text of a whole-host rule's alert; a compound rule's names the
    values its other conditions read."""
    kind = alert_rule_conditions.rule_type(rule)
    name, metric, operator = rule.get("name"), rule.get("metric"), rule.get("operator")
    if kind == alert_rule_conditions.RULE_TYPE_NO_DATA:
        return f"Rule '{name}': no {metric} value read"
    threshold = _rule_threshold(rule, level)
    if kind == alert_rule_conditions.RULE_TYPE_RATE:
        text = f"Rule '{name}': {metric} changing {value} per minute {operator} {threshold}"
    else:
        text = f"Rule '{name}': {metric} = {value} {operator} {threshold}"
    if others:
        read = ", ".join(f"{m} = {v}" for m, v in others.items() if v is not None)
        if read:
            text += f"; with {read}"
    return text


# The critical interfaces of every host (netcontrol/interface_rules.py),
# loaded once for all hosts and kept _CRITICAL_CACHE_TTL seconds, keyed by
# the critical_links_auto setting; cleared when a host's flags or the
# setting change. A poll costs no query for them.
_CRITICAL_CACHE_TTL = 300.0
_CRITICAL_CACHE: PayloadCache[dict[int, interface_rules.CriticalSet]] = PayloadCache(
    "critical-interfaces", ttl=_CRITICAL_CACHE_TTL, max_entries=2
)
# The neighbor links that make an interface critical with critical_links_auto.
CRITICAL_LINK_PROTOCOLS: tuple[str, ...] = ("cdp", "lldp")
_NO_CRITICAL = interface_rules.CriticalSet()


def clear_critical_interface_cache() -> None:
    _CRITICAL_CACHE.clear()


def _critical_links_auto() -> bool:
    return bool(state.MONITORING_CONFIG.get("critical_links_auto", state.MONITORING_DEFAULTS["critical_links_auto"]))


async def _load_critical_sets(auto: bool, host_id: int | None = None) -> dict[int, interface_rules.CriticalSet]:
    """The critical interfaces of one host, or of every host."""
    flagged = await db.list_critical_interfaces(host_id)
    linked = await db.list_linked_interfaces(CRITICAL_LINK_PROTOCOLS, host_id) if auto else []
    return interface_rules.build_critical_sets(flagged, linked)


async def _critical_sets() -> dict[int, interface_rules.CriticalSet]:
    auto = _critical_links_auto()
    return await _CRITICAL_CACHE.get_or_build(auto, lambda: _load_critical_sets(auto))


async def critical_interface_sets() -> dict[int, interface_rules.CriticalSet]:
    """The critical interfaces of every host (cached), for readers outside
    the poll (the topology status overlay)."""
    return await _critical_sets()


def interface_down_alert_scope() -> str:
    """The ``interface_down_alert_scope`` setting: ``all``, ``critical`` or
    ``network_links``."""
    return str(
        state.MONITORING_CONFIG.get(
            "interface_down_alert_scope", state.MONITORING_DEFAULTS["interface_down_alert_scope"]
        )
    )


async def port_verdicts(host_id: int, if_names: Iterable[str]) -> dict[str, port_links.Verdict]:
    """Whether each of these interfaces of a host counts when it is down,
    with the scope ``network_links``, and why."""
    index = await port_links.load()
    critical = (await _critical_sets()).get(host_id, _NO_CRITICAL)
    return {name: index.verdict(host_id, name, critical) for name in if_names}


async def interface_down_counts(host_id: int, if_index: int) -> bool:
    """Whether the interface down alert scope counts a down interface a
    device reported by its ifIndex (a ``linkDown`` trap). With ``all`` and
    ``critical`` it does: they set the count alert only."""
    if interface_down_alert_scope() != interface_rules.SCOPE_NETWORK_LINKS:
        return True
    rows = await db.get_interface_stats_for_host(host_id)
    name = next((str(r.get("if_name") or "") for r in rows if int(r.get("if_index") or 0) == if_index), "")
    return bool(name) and (await port_verdicts(host_id, [name]))[name].counts


async def annotate_interface_down_scope(polls: list[dict]) -> str:
    """Add ``if_down_alert_count`` to each poll row and return the scope
    setting: the down interfaces the setting counts as a problem. With
    ``all`` that is ``if_down_count``; with ``critical`` only the down
    interfaces that are critical (flagged, or a neighbor link in the
    automatic mode), so the unused ports of a switch are not counted; with
    ``network_links`` the ports that link network devices
    (``port_verdicts``). The interface tables are read only for the hosts
    with a down interface, with ``critical`` of those the ones that have
    critical interfaces."""
    scope = interface_down_alert_scope()
    if scope not in (interface_rules.SCOPE_CRITICAL, interface_rules.SCOPE_NETWORK_LINKS):
        for row in polls:
            row["if_down_alert_count"] = row.get("if_down_count")
        return scope
    critical = await _critical_sets() if polls else {}
    candidates = [
        int(row["host_id"]) for row in polls if row.get("host_id") is not None and (row.get("if_down_count") or 0) > 0
    ]
    counts: dict[int, int]
    if scope == interface_rules.SCOPE_CRITICAL:
        candidates = [host_id for host_id in candidates if host_id in critical]
        counts = interface_rules.count_critical_down(await db.list_down_interfaces(candidates), critical)
    else:
        index = await port_links.load()
        counts = Counter(
            host_id
            for host_id, name in await db.list_down_interfaces(candidates)
            if index.verdict(host_id, name, critical.get(host_id)).counts
        )
    for row in polls:
        host_id = row.get("host_id")
        if row.get("if_down_count") is None or host_id is None:
            # No interface counts (a host monitored through its source).
            row["if_down_alert_count"] = None
        else:
            row["if_down_alert_count"] = counts.get(int(host_id), 0)
    return scope


async def _close_uncounted_link_traps(host_id: int, if_details: list[dict], active_keys: Iterable[str]) -> None:
    """Close, with no recovery notice, the host's open ``linkDown`` trap
    alerts on ports the scope ``network_links`` does not count: raised under
    another scope, or before the port's neighbor was known."""
    from netcontrol import trap_rules

    prefix = trap_rules.link_down_key(host_id, "")
    open_ports = {key.removeprefix(prefix): key for key in active_keys if key.startswith(prefix)}
    names = {str(i.get("if_index")): str(i.get("name") or "") for i in if_details}
    found = {names[index]: key for index, key in open_ports.items() if names.get(index)}
    if not found:
        return
    for name, verdict in (await port_verdicts(host_id, found)).items():
        if not verdict.counts:
            await db.resolve_monitoring_alerts(found[name], port_links.NOT_COUNTED_BY, notify=False)


def _interface_table_read(res: dict) -> bool:
    """Whether the poll read the host's interface table: the only polls
    that raise or resolve the per-interface alerts."""
    return res.get("poll_status") == "ok" and bool(res.get("if_details"))


def _rule_covers_host(rule: dict, host_id: int, group_id: int | None) -> bool:
    """Whether a rule's host, group and site / tag / device type scope takes
    in the host."""
    if rule.get("host_id") and rule["host_id"] != host_id:
        return False
    if rule.get("group_id") and rule["group_id"] != group_id:
        return False
    # A site, tag or device type scope: the hosts it covers this cycle.
    scope_hosts = rule.get("scope_host_ids")
    return scope_hosts is None or host_id in scope_hosts


async def _evaluate_interface_rule(
    res: dict,
    rule: dict,
    poll_id: int | None,
    hostname: str,
    critical: interface_rules.CriticalSet,
    suppressed: Callable[[str], Awaitable[bool]],
    active_keys: Callable[[], Awaitable[set[str]]],
    evidence: fix_evidence.PollEvidence | None = None,
) -> int:
    """A rule on a per-interface metric over one poll: one alert per
    interface it selects whose condition held for ``consecutive`` polls (at
    most ``interface_rules.MAX_ALERTS_PER_RULE``, lowest ifIndex first, and a
    summary alert for the rest); every other open alert of the rule on the
    host's interfaces resolves (the value is back, the interface went down,
    is no longer selected or left the table), except those of a value not
    read. A poll that did not read the interface table changes nothing.
    Returns the number of alerts raised."""
    if not _interface_table_read(res):
        return 0
    host_id = res["host_id"]
    rule_id = int(rule["id"])
    metric = str(rule["metric"])
    streak_key = (host_id, rule_id)
    result = interface_rules.evaluate_interface_rule(
        host_id,
        rule,
        res["if_details"],
        res.get("if_rates") or {},
        critical,
        _INTERFACE_RULE_STREAKS.get(streak_key, {}),
        _check_threshold,
    )
    if result.streaks:
        _INTERFACE_RULE_STREAKS[streak_key] = result.streaks
    else:
        _INTERFACE_RULE_STREAKS.pop(streak_key, None)

    keep = set(result.keep)
    summary_key = interface_rules.summary_alert_key(host_id, metric, rule_id)
    raised = [
        (interface_rules.interface_alert_key(host_id, metric, rule_id, name), name, value)
        for name, value in result.fire
    ]
    if await suppressed(metric):
        # Suppressed: nothing raised, nothing resolved.
        keep.update(key for key, _name, _value in raised)
        keep.add(summary_key)
        raised = []
    created = 0
    common: dict[str, Any] = {
        "host_id": host_id,
        "poll_id": poll_id,
        "alert_type": rule.get("rule_type", "threshold"),
        "metric": metric,
        "severity": rule.get("severity", "warning"),
        "threshold": rule["value"],
        "rule_id": rule_id,
        "channel_ids": rule.get("channel_ids", "") or "",
        "hostname": hostname,
        "cooldown_minutes": max(0, int(rule.get("cooldown_minutes") or 0)),
        "hold_acknowledged": True,
    }
    for key, name, value in raised:
        keep.add(key)
        await db.create_monitoring_alert(
            **common, message=interface_rules.interface_rule_message(rule, name, value), value=value, dedup_key=key,
            poll_condition=evidence.port_condition(rule, name) if evidence else None,
        )
        created += 1
    if raised and result.extra:
        keep.add(summary_key)
        await db.create_monitoring_alert(
            **common,
            message=interface_rules.summary_message(rule, result.extra),
            value=float(result.extra),
            dedup_key=summary_key,
        )
        created += 1

    for key in sorted(await active_keys()):
        parsed = interface_rules.parse_rule_alert_key(key)
        if (
            parsed is not None
            and parsed.per_interface
            and parsed.host_id == host_id
            and parsed.rule_id == rule_id
            and parsed.metric == metric
            and key not in keep
        ):
            await db.resolve_monitoring_alerts(key)
    return created


async def _evaluate_interface_flapping(
    res: dict,
    hostname: str,
    down_scope: str,
    critical: interface_rules.CriticalSet,
    suppressed: Callable[[str], Awaitable[bool]],
    wan_indexes: set[str],
    *,
    is_socket: bool,
) -> tuple[set[str], dict[str, str]]:
    """Start, keep and end the flapping alerts of a host's interfaces
    (``netcontrol.flapping``), for a poll that read its interface table.
    Returns the interfaces flapping now (their down alerts are held back) and
    those that just stopped while down, each with the key of its flapping
    alert, left open for the caller to close once the down alert is raised (so
    a restart in between loses nothing)."""
    host_id = res["host_id"]
    open_alerts = {
        str(a["dedup_key"]): a
        for a in await db.list_flapping_alerts((flapping.INTERFACE_METRIC,), host_id=host_id)
    }
    threshold, window = flapping.settings()
    if not open_alerts and threshold <= 0:
        return set(), {}
    now = datetime.now(UTC)
    opened = {k: flapping.parse_time(a.get("created_at")) for k, a in open_alerts.items()}
    changes = await db.get_interface_state_changes(host_id, flapping.history_start(now, window, opened.values()))
    ports = {
        interface_rules.flapping_key(host_id, str(i["name"])): i for i in res["if_details"] if i.get("name")
    }
    candidates = set(open_alerts) | {
        key
        for key, port in ports.items()
        if threshold > 0 and len(changes.get(str(port.get("if_index")), [])) >= threshold
    }
    if not candidates:
        return set(), {}
    # A device that is flapping itself keeps its own alert only.
    if await db.list_flapping_alerts((flapping.HOST_METRIC,), host_id=host_id):
        for key in open_alerts:
            await db.resolve_monitoring_alerts(key, flapping.REPLACED_BY, notify=False)
        return set(), {}
    names = {key: key.split(":", 2)[2] for key in candidates}
    verdicts = (
        await port_verdicts(host_id, names.values()) if down_scope == interface_rules.SCOPE_NETWORK_LINKS else {}
    )
    closed = await db.get_alert_closed_times(candidates)
    wan_links = (res.get(cato_snmp.RESULT_KEY) or {}).get("wan_links")
    missing_wan_table = wan_links is None and (is_socket or cato_snmp.RESULT_KEY in res)
    unread_wan_indexes = {link["index"] for link in wan_links or ()} - wan_indexes
    held: set[str] = set()
    ended: dict[str, str] = {}
    for key in sorted(candidates):
        name, alert, port = names[key], open_alerts.get(key), ports.get(key)
        opened_at = opened.get(key)
        if port is None:
            # Gone from the table (removed, or no longer monitored): nothing
            # tells whether it recovered, so it ends without a notice.
            if opened_at is not None and opened_at <= now - timedelta(minutes=window):
                await db.resolve_monitoring_alerts(key, "auto-resolved (stopped flapping)", notify=False)
            else:
                held.add(name)
            continue
        is_critical = critical.is_critical(name)
        counts = (
            down_scope == interface_rules.SCOPE_ALL or is_critical or (name in verdicts and verdicts[name].counts)
        )
        # A Socket WAN port has its own warning even outside the generic scope.
        index = str(port.get("if_index"))
        is_wan = index in wan_indexes
        status = port.get("status")
        # A missing WAN reading cannot retire a WAN-only flap. The next
        # measured poll checks quiet time against the stored IF-MIB changes.
        wan_unread = missing_wan_table or index in unread_wan_indexes
        if alert is not None and not counts and wan_unread and status in ("up", "down"):
            held.add(name)
            continue
        if not (counts or is_wan) or status not in ("up", "down"):
            # No longer counted, or shut down by an operator.
            if alert is not None:
                await db.resolve_monitoring_alerts(key, "auto-resolved (not counted)", notify=False)
            continue
        down_metrics = ["interface_down"] if counts and down_scope != interface_rules.SCOPE_CRITICAL else []
        if is_critical:
            down_metrics.append(interface_rules.CRITICAL_DOWN_METRIC)
        if is_wan:
            down_metrics.append(cato_snmp.ALERT_WAN_DOWN)
        muted = await suppressed(flapping.INTERFACE_METRIC) or all([await suppressed(m) for m in down_metrics])
        verdict = flapping.assess(
            filter(None, map(flapping.parse_time, changes.get(index, []))),
            now,
            threshold,
            window,
            opened_at=opened_at,
            closed_at=flapping.parse_time(closed.get(key)),
        )
        if alert is not None and verdict.quiet:
            if status == "down" and not muted:
                ended[name] = key
            else:
                await db.resolve_monitoring_alerts(
                    key, "auto-resolved (stopped flapping)", notify=status == "up" and not muted
                )
            continue
        if alert is None and (muted or not verdict.starts):
            continue
        held.add(name)
        if muted:
            continue
        text = flapping.message(f"Interface {name}", verdict)
        if alert is None or alert.get("message") != text:
            await db.create_monitoring_alert(
                host_id=host_id,
                poll_id=None,
                alert_type="status",
                metric=flapping.INTERFACE_METRIC,
                message=text,
                severity="critical" if is_critical else "warning",
                value=float(verdict.count),
                threshold=float(threshold),
                dedup_key=key,
                hostname=hostname,
                hold_acknowledged=True,
            )
    return held, ended


def _only_names_ports(message: str, names: set[str]) -> bool:
    """Whether the down-interface count alert with this message is about
    these interfaces alone (a list cut short is not)."""
    count, _, listed = message.partition(" interface(s) down: ")
    ports = listed.split(", ")
    return count == str(len(ports)) and set(ports) <= names


async def _evaluate_alerts_for_poll(
    res: dict,
    poll_id: int,
    group_id: int | None,
    rules: list[dict],
    hostname: str = "",
    suppressions: list[dict] | None = None,
    *,
    skipped_socket_indexes: set[str] | None = None,
    is_socket: bool = False,
) -> int:
    """Evaluate built-in thresholds and user-defined rules against a poll result.

    Returns the number of new alerts created (dedup'd alerts count as 0).

    ``suppressions`` is an optional preloaded list of active suppression rows
    (from db.get_active_alert_suppressions); when provided, suppression is
    tested in-memory instead of one DB round-trip per firing check. When None,
    falls back to the per-check db.is_alert_suppressed query.
    """
    alerts_created = 0
    host_id = res["host_id"]

    async def _suppressed(metric: str) -> bool:
        if suppressions is not None:
            return _suppression_active_local(suppressions, host_id, metric, group_id)
        return await db.is_alert_suppressed(host_id, metric, group_id)

    # The host's alerts a resolve may close (open, or acknowledged and held
    # until they clear): read once per poll, on first need, so a poll
    # resolves only the keys present instead of one UPDATE per check.
    active_keys: set[str] | None = None

    async def _active_keys() -> set[str]:
        nonlocal active_keys
        if active_keys is None:
            active_keys = set(await db.list_open_monitoring_alert_keys(host_id, include_held=True))
        return active_keys

    async def _resolve_if_active(dedup_key: str, *, silent_reason: str = "") -> None:
        if dedup_key in await _active_keys():
            if silent_reason:
                await db.resolve_monitoring_alerts(dedup_key, silent_reason, notify=False)
                (await _active_keys()).discard(dedup_key)
            else:
                await db.resolve_monitoring_alerts(dedup_key)

    # ── Built-in threshold checks (always active as fallbacks) ──
    built_in_checks = []
    cpu_thresh = state.MONITORING_CONFIG.get("cpu_threshold", 90)
    mem_thresh = state.MONITORING_CONFIG.get("memory_threshold", 90)

    if res["cpu_percent"] is not None and res["cpu_percent"] >= cpu_thresh:
        built_in_checks.append(
            {
                "metric": "cpu",
                "alert_type": "threshold",
                "message": f"CPU utilization at {res['cpu_percent']}% (threshold: {cpu_thresh}%)",
                "severity": "critical" if res["cpu_percent"] >= 95 else "warning",
                "value": res["cpu_percent"],
                "threshold": float(cpu_thresh),
            }
        )

    if res["memory_percent"] is not None and res["memory_percent"] >= mem_thresh:
        built_in_checks.append(
            {
                "metric": "memory",
                "alert_type": "threshold",
                "message": f"Memory utilization at {res['memory_percent']}% (threshold: {mem_thresh}%)",
                "severity": "critical" if res["memory_percent"] >= 95 else "warning",
                "value": res["memory_percent"],
                "threshold": float(mem_thresh),
            }
        )

    # The per-host count of down interfaces; with interface_down_alert_scope
    # "critical" it is not raised (each critical interface raises its own,
    # below) and an open one resolves at the next poll that read the table.
    # With "network_links" it counts only the ports that link network devices.
    down_scope = interface_down_alert_scope()
    critical = _NO_CRITICAL
    flapping_ports: set[str] = set()
    stopped_ports: dict[str, str] = {}
    wan_indexes = cato_snmp.measured_wan_indexes(res.get(cato_snmp.RESULT_KEY))
    if _interface_table_read(res):
        await port_links.record_members(host_id, res)
        critical = (await _critical_sets()).get(host_id, _NO_CRITICAL)
        flapping_ports, stopped_ports = await _evaluate_interface_flapping(
            res, hostname, down_scope, critical, _suppressed, wan_indexes, is_socket=is_socket
        )
    down_names: list[str] = []
    if res["if_down_count"] > 0 and down_scope != interface_rules.SCOPE_CRITICAL:
        # A flapping interface has its flapping alert only.
        down_names = [
            i["name"] for i in res["if_details"] if i.get("status") == "down" and i["name"] not in flapping_ports
        ]
        if down_scope == interface_rules.SCOPE_NETWORK_LINKS:
            verdicts = await port_verdicts(host_id, down_names)
            down_names = [name for name in down_names if verdicts[name].counts]
        if down_names:
            built_in_checks.append(
                {
                    "metric": "interface_down",
                    "alert_type": "status",
                    "message": f"{len(down_names)} interface(s) down: {', '.join(down_names[:5])}",
                    "severity": "warning",
                    "value": float(len(down_names)),
                    "threshold": None,
                    "after_flapping": bool(stopped_ports.keys() & set(down_names)),
                }
            )

    # The down alerts of a flapping interface close without a recovery notice.
    # One that stopped while down gets a new down alert, with its notice, so an
    # open one is closed first.
    count_key = f"{host_id}:interface_down:status"
    if flapping_ports or stopped_ports:
        replaced = [
            key
            for name in (*flapping_ports, *stopped_ports)
            if (key := interface_rules.critical_down_key(host_id, name)) in await _active_keys()
        ]
        if count_key in await _active_keys():
            if stopped_ports.keys() & set(down_names):
                if not await _suppressed("interface_down"):
                    replaced.append(count_key)
            elif not down_names and _only_names_ports(await db.get_open_alert_message(count_key), flapping_ports):
                replaced.append(count_key)
        for key in replaced:
            if key != count_key and await _suppressed(interface_rules.CRITICAL_DOWN_METRIC):
                continue
            await _resolve_if_active(key, silent_reason=flapping.REPLACED_BY)

    # The CLI read's per-host count; a host whose VPN fields came from the
    # SNMP tunnel read raises one alert per peer instead (below).
    if res["vpn_tunnels_down"] > 0 and res.get("vpn_source") != ipsec_health.SOURCE:
        down_peers = [v["peer"] for v in res["vpn_details"] if v.get("status") == "down"]
        built_in_checks.append(
            {
                "metric": "vpn_down",
                "alert_type": "status",
                "message": f"{res['vpn_tunnels_down']} VPN tunnel(s) down"
                + (f": {', '.join(down_peers[:3])}" if down_peers else ""),
                "severity": "warning",
                "value": float(res["vpn_tunnels_down"]),
                "threshold": None,
            }
        )

    # An explicit exclusion ends a WAN warning silently. A missing reading
    # is neither an exclusion nor evidence that a port recovered.
    for index in skipped_socket_indexes or ():
        await _resolve_if_active(cato_snmp.alert_dedup_key(host_id, index), silent_reason="auto-resolved (not monitored)")

    # Translate the name-based flap verdicts to the Socket's ifIndex keys.
    # An up sample during flapping must not send a second recovery notice.
    held_wan: set[str] = set()
    stopped_wan: set[str] = set()
    if wan_indexes and (flapping_ports or stopped_ports):
        for iface in res["if_details"]:
            index = str(iface.get("if_index"))
            name = iface.get("name")
            if index in wan_indexes and (name in flapping_ports or name in stopped_ports):
                key = cato_snmp.alert_dedup_key(host_id, index)
                (held_wan if name in flapping_ports else stopped_wan).add(key)
        if not await _suppressed(cato_snmp.ALERT_WAN_DOWN):
            for key in held_wan | stopped_wan:
                await _resolve_if_active(key, silent_reason=flapping.REPLACED_BY)

    # Vendor states (_VENDOR_ALERTS): each raises its own built-in alerts and
    # clears its open ones once the device reports the condition gone.
    for result_key, vendor_checks_of, vendor_cleared, vendor_key in _VENDOR_ALERTS:
        vendor_state = res.get(result_key) or {}
        vendor_checks = vendor_checks_of(vendor_state)
        for vendor_check in vendor_checks:
            if "instance" in vendor_check:
                key = vendor_key(host_id, vendor_check["instance"])
                if key in held_wan:
                    continue
                vendor_check["dedup_key"] = key
                vendor_check["after_flapping"] = key in stopped_wan
            built_in_checks.append(vendor_check)
        for identifier in vendor_cleared(vendor_state, vendor_checks):
            key = vendor_key(host_id, identifier)
            if key not in held_wan:
                await _resolve_if_active(key)

    # State-based health checks (modules, power supplies, fans, temperature,
    # BGP peers, OSPF neighbors, HA units and links, VRRP / HSRP groups): one
    # alert per item that is down, each cleared when its item reads OK, is
    # disabled by an operator or left the table. A poll that read no table of
    # a check clears nothing.
    for check in health_checks.CHECKS:
        check_status = res.get(check.result_key) or {}
        built_in_checks.extend(snmp_health.alert_checks(check, host_id, check_status))
        if check_status:
            for key in snmp_health.cleared_keys(check, host_id, check_status, sorted(await _active_keys())):
                await db.resolve_monitoring_alerts(key)

    # Cisco IPsec tunnels read over SNMP (netcontrol/ipsec_health.py): one
    # vpn_down alert per peer down, each cleared when the peer is up, idle,
    # no longer tracked or expected; the CLI's per-host alert is resolved
    # when this read has the host's VPN fields.
    built_in_checks.extend(ipsec_health.alert_checks(host_id, res))
    # QoS class drops (netcontrol/qos_health.py): one alert per class whose
    # drops held for the set reads; a QoS read clears every other one.
    built_in_checks.extend(qos_health.alert_checks(host_id, res))
    for key in qos_health.cleared_keys(host_id, res, sorted(await _active_keys())):
        await db.resolve_monitoring_alerts(key)
    # Wireless access points of a controller (netcontrol/wireless_health.py):
    # AP down (one summary alert for a mass drop), channel utilization and
    # client count; a read clears every one it did not raise again.
    built_in_checks.extend(wireless_health.poll_alert_checks(res))
    for key in wireless_health.cleared_keys(host_id, res, sorted(await _active_keys())):
        await db.resolve_monitoring_alerts(key)
    for key in ipsec_health.cleared_keys(host_id, res, sorted(await _active_keys())):
        await db.resolve_monitoring_alerts(key)

    # DHCP pools read over the CLI (netcontrol/dhcp_pools.py): one alert per
    # pool at warning or critical, the other level's and those of pools gone
    # cleared; only a poll that read the pools raises or clears them.
    built_in_checks.extend(dhcp_pools.alert_checks(host_id, res))
    for key in dhcp_pools.cleared_keys(host_id, res, sorted(await _active_keys())):
        await db.resolve_monitoring_alerts(key)

    # Critical interfaces (netcontrol/interface_rules.py): one alert per
    # critical interface that is down or, flagged, missing from the table;
    # each cleared when it reads up or admin down or is no longer critical.
    # Only a poll that read the interface table raises or clears them.
    if _interface_table_read(res):
        flapping_keys = {interface_rules.critical_down_key(host_id, name) for name in flapping_ports}
        stopped_keys = {interface_rules.critical_down_key(host_id, name) for name in stopped_ports}
        critical_checks = [
            {**check, "after_flapping": check["dedup_key"] in stopped_keys}
            for check in interface_rules.critical_down_checks(host_id, res["if_details"], critical)
            if check["dedup_key"] not in flapping_keys
        ]
        built_in_checks.extend(critical_checks)
        for key in interface_rules.critical_down_cleared(host_id, critical_checks, await _active_keys()):
            await db.resolve_monitoring_alerts(key)
        if down_scope == interface_rules.SCOPE_NETWORK_LINKS:
            await _close_uncounted_link_traps(host_id, res["if_details"], await _active_keys())

    # CPU, memory, interfaces and VPN tunnels: an alert resolves at the first
    # poll that read the value and found the condition gone. A value the
    # poll did not read (a failed poll, no SNMP answer, no interface table,
    # no CLI read of the tunnels) resolves nothing.
    raised_metrics = {chk["metric"] for chk in built_in_checks}
    for metric, alert_type in _POLL_STATE_CHECKS:
        if metric not in raised_metrics and _metric_read_from_poll(res, metric) is not None:
            await _resolve_if_active(f"{host_id}:{metric}:{alert_type}")

    # Events the poll saw (one alert per host each, resolved an hour after
    # the last one by _resolve_expired_poll_events): the uptime says the
    # device or its agent restarted; an HA unit or VRRP / HSRP group changed
    # role; a spanning tree root (or root port) changed.
    for event in (
        device_restart.alert_check(host_id, res.get("restart")),
        ha_health.role_change_check(host_id, res.get(ha_health.ROLE_CHANGES_KEY) or []),
        layer2_health.root_change_check(host_id, res.get(layer2_health.ROOT_CHANGES_KEY) or []),
    ):
        if event is not None:
            built_in_checks.append(event)

    # Fire built-in checks with dedup + suppression. Each alert is held by an
    # acknowledgement until it clears, and one cleared less than the default
    # cooldown ago is opened again instead of notified anew.
    default_cooldown = _default_cooldown_minutes()
    evidence = fix_evidence.PollEvidence(
        res, _metric_read_from_poll, {"cpu": cpu_thresh, "memory": mem_thresh},
        critical, flapping_ports, down_scope, set(down_names),
    )
    for chk in built_in_checks:
        if await _suppressed(chk["metric"]):
            continue
        dedup_key = chk.get("dedup_key") or f"{host_id}:{chk['metric']}:{chk['alert_type']}"
        await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=poll_id,
            alert_type=chk["alert_type"],
            metric=chk["metric"],
            message=chk["message"],
            severity=chk["severity"],
            value=chk["value"],
            threshold=chk.get("threshold"),
            dedup_key=dedup_key,
            hostname=hostname,
            # After flapping, an interface still down is a new alert with its
            # notice, also when it joins an incident.
            cooldown_minutes=0 if chk.get("after_flapping") else default_cooldown,
            own_notice=bool(chk.get("after_flapping")),
            hold_acknowledged=True,
            poll_condition=evidence.builtin_condition(chk),
        )
        alerts_created += 1
    for key in stopped_ports.values():
        await db.resolve_monitoring_alerts(key, "auto-resolved (stopped flapping)", notify=False)

    # ── User-defined rule checks ──
    applicable: set[int] = set()
    read_at = poll_read_time(res)
    # Since when each rule with a duration has held on this host, as stored
    # (read once per poll, only when an enabled rule has a duration).
    holds: dict[int, str] | None = None
    if any(int(r.get("duration_minutes") or 0) > 0 for r in rules):
        holds = await db.get_alert_rule_holds(host_id)
    for rule in rules:
        if not _rule_covers_host(rule, host_id, group_id):
            continue
        rule_id = int(rule["id"])
        applicable.add(rule_id)
        if rule["metric"] in interface_rules.CAPACITY_METRICS:
            continue  # judged once a day (netcontrol/capacity_alerts.py), its alerts stay
        if (
            vsphere_metrics.is_metric(rule["metric"])
            or hyperv_metrics.is_metric(rule["metric"])
            or bigip_metrics.is_metric(rule["metric"])
            or aci_metrics.is_metric(rule["metric"])
        ):
            # Judged at each vSphere, BIG-IP or ACI collection and each pass over the Hyper-V reports
            # (netcontrol/routes/entity_values.py): no poll reads it, so a no-data rule
            # must not fire here.
            continue
        if interface_rules.is_interface_metric(rule["metric"]):
            if not alert_rule_conditions.schedule_active(rule, read_at):
                continue  # paused outside its schedule; its alerts stay as they are
            # One alert per interface the rule selects.
            evidence.rules[rule_id] = rule
            alerts_created += await _evaluate_interface_rule(
                res, rule, poll_id, hostname, critical, _suppressed, _active_keys, evidence
            )
            continue
        dedup_key = _rule_alert_key(host_id, rule["metric"], rule_id)
        streak_key = (host_id, rule_id)

        # Only a value the poll read fires or resolves the rule: not the 0
        # of a value it lacked (a failed poll, no CLI read of the routes or
        # tunnels, no interface table), so ``route_count < 10`` stays quiet.
        # A no-data rule fires on exactly that.
        metric_val = _metric_read_from_poll(res, rule["metric"])
        rule_state = _RULE_STREAKS.get(streak_key) or fix_evidence.PollHold()
        duration = int(rule.get("duration_minutes") or 0)
        if duration > 0 and holds is not None:
            # The stored start wins (a restart, or another server polled the
            # host since): the duration is not counted again.
            rule_state.since = _parse_db_time(holds.get(rule_id))
        compound = alert_rule_conditions.rule_conditions(rule)
        others = (
            {m: _metric_read_from_poll(res, m) for m in alert_rule_conditions.condition_metrics(compound)}
            if compound is not None
            else None
        )
        if alert_rule_conditions.schedule_active(rule, read_at):
            evidence.rules[rule_id] = rule
        if metric_val is not None and alert_rule_conditions.rule_type(rule) == alert_rule_conditions.RULE_TYPE_RATE:
            evidence.capture_rate(rule, rule_state)
        step = alert_rule_conditions.step(rule, rule_state, metric_val, read_at, others)
        if rule_state.streak or rule_state.previous is not None:
            _RULE_STREAKS[streak_key] = rule_state
        else:
            _RULE_STREAKS.pop(streak_key, None)
        if duration > 0 and step.held_since_changed:
            await db.set_alert_rule_hold(
                host_id, rule_id, db_time_text(rule_state.since) if rule_state.since is not None else None
            )
        if step.resolve:
            await _resolve_if_active(dedup_key)
        if not step.fire:
            continue

        # Check suppression
        if await _suppressed(rule["metric"]):
            continue

        level = step.level or str(rule.get("severity") or "warning")
        msg = _rule_alert_message(rule, step.value, level, others)
        was_open = dedup_key in await _active_keys()
        alert_id = await db.create_monitoring_alert(
            host_id=host_id,
            poll_id=poll_id,
            alert_type=alert_rule_conditions.rule_type(rule),
            metric=rule["metric"],
            message=msg,
            severity=level,
            value=step.value,
            threshold=_rule_threshold(rule, level),
            rule_id=rule_id,
            dedup_key=dedup_key,
            channel_ids=rule.get("channel_ids", "") or "",
            hostname=hostname,
            cooldown_minutes=max(0, int(rule.get("cooldown_minutes") or 0)),
            hold_acknowledged=True,
            poll_condition=evidence.rule_condition(rule),
        )
        if was_open and level == alert_rule_conditions.LEVEL_CRITICAL and level != rule.get("severity"):
            # An open alert of the rule's own level that crossed the critical
            # level: raised to critical, with its escalated notice.
            current = await db.get_monitoring_alert(alert_id)
            if current is not None and current.get("severity") != level:
                await db.escalate_alert(alert_id, level, message=msg, value=step.value)
        alerts_created += 1

    # The streaks of rules no longer applying to the host are dropped, and
    # their alerts (a rule disabled, deleted or scoped elsewhere) resolved;
    # so are the alerts of a rule whose metric changed since they were
    # raised (another metric, or between whole-host and per-interface).
    for streak_key in [k for k in _RULE_STREAKS if k[0] == host_id and k[1] not in applicable]:
        del _RULE_STREAKS[streak_key]
    for stale_rule in sorted(set(holds or {}) - applicable):
        await db.set_alert_rule_hold(host_id, stale_rule, None)
    for if_streak_key in [k for k in _INTERFACE_RULE_STREAKS if k[0] == host_id and k[1] not in applicable]:
        del _INTERFACE_RULE_STREAKS[if_streak_key]
    if res.get("poll_status") == "ok":
        rule_metrics = {int(r["id"]): str(r["metric"]) for r in rules if int(r["id"]) in applicable}
        for key in sorted(await _active_keys()):
            parsed = interface_rules.parse_rule_alert_key(key)
            if parsed is None or parsed.host_id != host_id:
                continue
            metric_now = rule_metrics.get(parsed.rule_id)
            if (
                metric_now is None
                or parsed.metric != metric_now
                or parsed.per_interface != interface_rules.is_interface_metric(metric_now)
            ):
                await db.resolve_monitoring_alerts(key, db.RULE_REMOVED_RESOLVED_BY, notify=False)

    started = _parse_db_time(res.get("poll_started_at"))
    if poll_id and started and _parse_db_time(res.get("read_at")) and started <= read_at:
        try:
            await db.observe_fix_poll(host_id, poll_id, started, read_at, evidence.assess)
        except Exception as exc:
            LOGGER.warning("Could not record fix evidence for poll %s: %s", poll_id, type(exc).__name__)
    return alerts_created


async def _run_alert_escalation() -> int:
    """Escalate unacknowledged alerts that have exceeded the escalation timeout.

    An alert of a rule with ``escalate_after_minutes`` > 0 escalates after
    the rule's wait to the rule's ``escalate_to``; every other alert after
    the global wait to critical. Each escalation sends the alert's
    ``escalated`` notice to its channels (``db.escalate_alert``). Returns
    how many alerts this pass escalated."""
    if not state.MONITORING_CONFIG.get("escalation_enabled", True):
        return 0
    escalate_after = int(state.MONITORING_CONFIG.get("escalation_after_minutes", 30))
    if escalate_after <= 0:
        return 0

    # Rules with their own escalation: rule id -> (wait in minutes, severity).
    rule_escalation: dict[int, tuple[int, str]] = {}
    for r in await db.get_alert_rules(enabled_only=True):
        if int(r.get("escalate_after_minutes") or 0) > 0:
            rule_escalation[int(r["id"])] = (int(r["escalate_after_minutes"]), str(r.get("escalate_to") or "critical"))

    # The alerts past the shortest wait, each then held to its own.
    shortest = min([escalate_after, *(wait for wait, _target in rule_escalation.values())])
    alerts = await db.get_alerts_for_escalation(shortest)
    now = datetime.now(UTC)
    escalated = 0
    for alert in alerts:
        rule_id = alert.get("rule_id")
        own = rule_escalation.get(int(rule_id)) if rule_id else None
        wait, target = own or (escalate_after, "critical")
        if wait > shortest:
            created = _parse_db_time(str(alert.get("created_at") or ""))
            if created is None or now - created < timedelta(minutes=wait):
                continue
        # Due while an undone bulk change had it closed: raised quietly.
        quiet = _parse_db_time(str(alert.get("notices_quiet_before") or ""))
        created = _parse_db_time(str(alert.get("created_at") or ""))
        notify = quiet is None or created is None or created + timedelta(minutes=wait) > quiet
        if not await db.escalate_alert(alert["id"], target, notify=notify):
            continue  # another pass escalated it first: its notice is sent
        escalated += 1
        LOGGER.info(
            "monitoring: escalated alert %d (%s on %s) to %s",
            alert["id"],
            alert.get("metric", "?"),
            alert.get("hostname", "?"),
            target,
        )

    return escalated


# ── Background loops ─────────────────────────────────────────────────────────


async def _awaiting_confirmation_hosts() -> list[dict]:
    """The hosts a poll sweep skips because their address awaits an
    admin's confirmation (``managed_targets``)."""
    return split_by_confirmation(await db.get_all_hosts())[1]


async def _build_poll_targets() -> list[tuple[dict, dict | None, dict]]:
    """(host, credential, snmp_cfg) for every host in every group whose
    address an admin set or confirmed.

    Shared by the scheduled cycle and the manual SSE stream so credential
    resolution and target building can't drift apart. Signs in with the
    service credential (``managed_targets.unattended_credential``: the
    legacy default credential only when it is a service credential).

    A host whose address awaits an admin's confirmation is no target: it
    would get the service credential and the shared SNMP config. It is not
    polled, so no poll row, availability transition or alert is recorded
    for it (it never reads as down); the sweep counts it under
    ``awaiting_confirmation``.

    Each host carries its effective poll interval and its source
    (``_EFFECTIVE_INTERVAL_KEY``, ``_INTERVAL_SOURCE_KEY``).

    The monitoring mode (``netcontrol.monitoring_mode``) decides the rest:
    a ``source`` or ``off`` host is no target (no poll row, never down;
    the remote pollers' work is built here too, so they skip it as well),
    and a ``ping`` host is polled as an ``icmp_only`` device with SNMP off
    whatever profile or credential applies."""
    default_cred = await unattended_credential()
    config = state.MONITORING_CONFIG
    global_interval = config.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    floor = poll_schedule.floor_of(config)
    targets: list[tuple[dict, dict | None, dict]] = []
    for group in await db.get_all_groups():
        hosts, _awaiting = split_by_confirmation(await db.get_hosts_for_group(group["id"]))
        # Every confirmed host is a target whatever its SNMP state, carrying
        # its own effective SNMP config.
        for h, snmp_cfg in state._hosts_with_snmp_config(hosts, group["id"], enabled_only=False):
            mode, _origin = monitoring_mode.effective_mode(
                h.get("monitoring_mode"), group.get("monitoring_mode"), h.get("kind_off")
            )
            if not monitoring_mode.is_polled(mode):
                continue
            if mode == monitoring_mode.MODE_PING:
                h, snmp_cfg = monitoring_mode.ping_only_target(h, snmp_cfg)
            h[_EFFECTIVE_INTERVAL_KEY], h[_INTERVAL_SOURCE_KEY] = poll_schedule.effective_interval(
                h.get("poll_interval_seconds"), group.get("poll_interval_seconds"), global_interval, floor
            )
            targets.append((h, default_cred, snmp_cfg))
    return targets


def _retention_steps(retention_days: int, sla_retention_days: int) -> list[tuple[str, Callable[[], Awaitable[object]]]]:
    """The aged-row deletes of one retention pass, each named by what it
    prunes. Raw rows go at ``retention_days``, the SLA record (rollups,
    availability transitions, status periods) at ``sla_retention_days``."""
    days, sla_days = retention_days, sla_retention_days
    return [
        ("monitoring_polls", lambda: db.delete_old_monitoring_polls(days)),
        ("poll_sweeps", lambda: db.delete_old_poll_sweeps(days)),
        ("monitoring_alerts", lambda: db.delete_old_monitoring_alerts(days)),
        ("monitoring_incidents", lambda: db.delete_old_incidents(days)),
        ("route_snapshots", lambda: db.delete_old_route_snapshots(days)),
        ("routing_state_captures", lambda: db.delete_old_routing_state_captures(days)),
        ("route_changes", lambda: db.purge_route_changes(days)),
        ("alert_suppressions", db.delete_expired_suppressions),
        ("sla_metrics", lambda: db.delete_old_sla_metrics(sla_days)),
        # Transitions are the availability record the SLA reports compute
        # from, so they live as long as the SLA rollups, not the raw polls.
        ("availability_transitions", lambda: db.delete_old_availability_transitions(sla_days)),
        ("host_health_transitions", lambda: db.delete_old_host_health_transitions(sla_days)),
        # IPAM has no retention pass of its own; its history and subnet
        # utilization snapshots are pruned here at the functions' default
        # (closed history rows and snapshots older than 365 days).
        ("ip_history", db.prune_ip_history),
        ("subnet_utilization", db.prune_subnet_utilization),
        # Next-IP holds whose time ran out close as released.
        ("ip_holds", db.expire_stale_pending_allocations),
        ("metric_samples", metrics_retention_cleanup),
        # Topology entities' transitions are their SLA record, as the hosts'.
        ("topology_availability", lambda: db.purge_topology_availability(days, sla_days)),
        ("topology_entity_metrics", lambda: db.purge_topology_entity_metrics(days, sla_days)),
        # Synthetic probe checks go with the raw polls; their daily rollups
        # and the service status periods with the SLA rollups.
        ("synthetic_probe_data", lambda: db.purge_synthetic_probe_data(days, sla_days)),
        ("service_history", lambda: db.purge_service_history(sla_days)),
        ("meraki_alerts", lambda: db.purge_meraki_alerts(days)),
        ("vendor_alerts", lambda: db.purge_vendor_alerts(days)),
        ("security_events", lambda: db.purge_security_events(days)),
        ("path_test_runs", lambda: db.purge_path_test_runs(days)),
        ("saved_path_runs", lambda: db.purge_saved_path_runs(days)),
        # The ended stretches of the design checks' history; the one a subject is in stays.
        (
            "design_check_history",
            lambda: db.prune_design_check_history(datetime.now(UTC) - timedelta(days=days)),
        ),
        # Wireless AP samples with the raw polls, AP state changes with the SLA rollups.
        ("wireless_data", lambda: db.purge_wireless_data(days, sla_days)),
        ("dhcp_pool_samples", lambda: db.purge_dhcp_pool_samples(days)),
        ("tls_certificates", lambda: db.purge_tls_certificates(sla_days)),
    ]


async def run_retention_cleanup() -> list[str]:
    """One retention pass: every aged-row delete of ``_retention_steps``.
    A delete that fails is logged and the others still run; returns the
    names of the ones that failed."""
    config, defaults = state.MONITORING_CONFIG, state.MONITORING_DEFAULTS
    retention_days = int(config.get("retention_days", defaults["retention_days"]))
    sla_retention_days = int(config.get("sla_retention_days", defaults["sla_retention_days"]))
    failed: list[str] = []
    for name, step in _retention_steps(retention_days, sla_retention_days):
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failed.append(name)
            LOGGER.warning("monitoring: retention cleanup of %s failed: %s", name, redact_value(_exc_text(exc)))
    return failed


LOOP_RETENTION = "monitoring_retention"
# The retention loop's first pass after start: about the first sweep's time.
RETENTION_FIRST_PASS_SECONDS = 300.0
_RETENTION_WAKE = schedule_wake.ScheduleWake()


def _retention_interval_seconds() -> float:
    """Seconds between retention passes (``retention_interval_seconds``)."""
    return float(
        state.MONITORING_CONFIG.get(
            "retention_interval_seconds", state.MONITORING_DEFAULTS["retention_interval_seconds"]
        )
    )


async def _claimed_retention_pass() -> list[str]:
    """A retention pass, run by one of the app processes that share the
    database per interval (``claim_scheduled_run``); the others skip it."""
    if not await db.claim_scheduled_run(LOOP_RETENTION, schedule_wake.claim_gap(_retention_interval_seconds())):
        return []
    return await run_retention_cleanup()


async def _monitoring_retention_loop() -> None:
    """Retention in its own loop, apart from the poll sweep: a pass
    ``RETENTION_FIRST_PASS_SECONDS`` after start (when the first sweep ran
    it before), then every ``retention_interval_seconds``, with or without
    polling on, so a slow delete never holds up a sweep. The claim is kept
    in the database, so a restart does not repeat a recent pass."""
    await asyncio.sleep(RETENTION_FIRST_PASS_SECONDS)
    try:
        await poller_health.timed_pass(LOOP_RETENTION, _claimed_retention_pass)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        LOGGER.warning("monitoring: retention pass failed: %s", redact_value(_exc_text(exc)))
    await schedule_wake.run_on_schedule(
        _RETENTION_WAKE, _retention_interval_seconds, lambda: True, _claimed_retention_pass, name=LOOP_RETENTION
    )


# How many of a host's last polls are searched for one with an uptime (the
# polls in between failed or read no SNMP).
_RESTART_LOOKBACK_POLLS = 20


async def _restart_since_last_poll(host_id: int, uptime_seconds: int, read_at: datetime) -> dict | None:
    """The restart the new uptime shows against the host's last stored poll
    that read one (``netcontrol.device_restart``); None for none, or on the
    host's first poll. ``read_at``: when the uptime was read
    (``poll_read_time``), which for a buffered result is well before now."""
    history = await db.get_monitoring_poll_history(host_id, limit=_RESTART_LOOKBACK_POLLS)
    previous = next((p for p in history if p.get("uptime_seconds") is not None), None)
    if previous is None:
        return None
    polled_at = _parse_db_time(str(previous.get("polled_at") or ""))
    return device_restart.detect(previous, int(uptime_seconds), read_at, polled_at)


async def _resolve_expired_poll_events() -> int:
    """Resolve the poll's event alerts (a restart, an HA role change, a route
    table change) not seen again for ``device_restart.RESOLVE_MINUTES``."""
    resolved = 0
    for alert_type, metric in (
        (device_restart.ALERT_TYPE, device_restart.METRIC),
        (device_restart.ALERT_TYPE, ha_health.ROLE_CHANGE_METRIC),
        (device_restart.ALERT_TYPE, layer2_health.ROOT_CHANGE_METRIC),
        (ROUTE_CHURN_ALERT_TYPE, ROUTE_CHURN_METRIC),
    ):
        resolved += await db.resolve_stale_monitoring_alerts(
            alert_type, metric, device_restart.RESOLVE_MINUTES, "auto-resolved (no new event)"
        )
    return resolved


# ── Host down and unreachable hosts (netcontrol.host_reachability) ──────────

# One evaluation at a time: the scheduled sweep and a manual one may end
# together, and two evaluations could each raise the same new alert.
_HOST_REACHABILITY_LOCK = asyncio.Lock()
# When the last evaluation started (time.monotonic(); 0: none yet in this
# process), read by evaluate_host_reachability_if_due.
_HOST_REACHABILITY_LAST = [0.0]
# How many host names a host down alert lists before "and N more".
_HOST_NAMES_IN_MESSAGE = 10


def _host_down_after_polls() -> int:
    """How many failed polls in a row report a host down (1 to 10)."""
    config = state.MONITORING_CONFIG
    return max(1, min(10, int(config.get("host_down_after_polls", state.MONITORING_DEFAULTS["host_down_after_polls"]))))


async def _current_host_reachability() -> tuple[dict[int, dict], dict[int, host_reachability.Reachability]]:
    """The hosts down now and the class of each.

    First: every host whose last availability state is down, by id, with
    ``reported`` set when its last ``host_down_after_polls`` polls all
    failed (only a reported host is alerted on or shown down). A host whose
    address awaits an admin's confirmation is not polled and never counts as
    down. Second: the class of every down host when at least one is reported
    (``host_reachability.classify`` over the neighbor links and the manual
    "depends on" parents; a down host not yet reported still counts as down
    for its neighbors), else nothing. One query, a few more when a host is
    reported down."""
    after = _host_down_after_polls()
    confirmed, _awaiting = split_by_confirmation(await db.get_down_host_states(after))
    down: dict[int, dict] = {}
    for row in confirmed:
        row["reported"] = int(row.get("failed_polls") or 0) >= after
        down[int(row["host_id"])] = row
    if not any(row["reported"] for row in down.values()):
        return down, {}
    pairs = await db.get_topology_host_pairs(host_reachability.LINK_PROTOCOLS)
    # The manual "depends on" parents (host, else group): one-way ways in.
    parents = await db.get_effective_host_parents()
    return down, host_reachability.classify(down, host_reachability.neighbor_map(pairs), parents)


def _host_alert_key(host_id: int, metric: str) -> str:
    return f"{int(host_id)}:{metric}:{host_reachability.ALERT_TYPE}"


def _down_host_names(down: dict[int, dict], host_ids: Iterable[int], group_id: Any) -> str:
    """These down hosts for the message of an alert on a host of inventory
    group ``group_id``: the names of those in that group, by name, capped;
    the others are only counted. An alert is read by the users who may see
    its host's group, and its text must not name a host outside it."""
    rows = (
        {
            "hostname": down[h].get("hostname") or down[h].get("ip_address") or f"host {h}",
            "group_id": down[h].get("group_id"),
        }
        for h in host_ids
    )
    return name_hosts_in_group(rows, group_id, _HOST_NAMES_IN_MESSAGE)


def _down_since_text(value: Any) -> str:
    parsed = _parse_db_time(str(value or ""))
    if parsed is None:
        return str(value or "")[:16]
    return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _host_reachability_message(
    down: dict[int, dict], cls: host_reachability.Reachability, entities_behind: int = 0
) -> str:
    group_id = down[cls.host_id].get("group_id")
    if not cls.root_cause:
        return f"Unreachable behind {_down_host_names(down, cls.behind, group_id)} (down)"
    message = f"Host is down since {_down_since_text(down[cls.host_id].get('down_since'))}"
    count = len(cls.unreachable)
    if count:
        verb = "host behind it is" if count == 1 else "hosts behind it are"
        message += f"; {count} {verb} unreachable: {_down_host_names(down, cls.unreachable, group_id)}"
    if entities_behind:
        # API-collected entities down behind it (netcontrol.routes.entity_root_cause): counted, not named.
        noun = "collected entity is" if entities_behind == 1 else "collected entities are"
        message += f"; {entities_behind} {noun} down behind it"
    return message


async def _evaluate_host_flapping(
    suppressions: list[dict] | None,
    down: dict[int, dict],
    classes: dict[int, host_reachability.Reachability],
) -> tuple[set[int], dict[int, str], int]:
    """Start, keep and end the hosts' flapping alerts
    (``netcontrol.flapping``). Returns the hosts flapping now (their down
    alerts are held back), those that just stopped, and how many alerts
    were raised or changed. A stopped host still down maps to the key of its
    flapping alert, left open for the caller to close once the down alert is
    raised (so a restart in between loses nothing); any other maps to ""."""
    open_alerts = {
        int(a["host_id"]): a
        for a in await db.list_flapping_alerts((flapping.HOST_METRIC,))
        if a.get("host_id") is not None
    }
    threshold, window = flapping.settings()
    if not open_alerts and threshold <= 0:
        return set(), {}, 0
    now = datetime.now(UTC)
    opened = {h: flapping.parse_time(a.get("created_at")) for h, a in open_alerts.items()}
    # Only reported outages count: a missed poll too short to report is no change.
    since = flapping.history_start(now, window, opened.values())
    changes = await db.get_host_state_changes(since, _host_down_after_polls())
    candidates = set(open_alerts) | {h for h, times in changes.items() if threshold > 0 and len(times) >= threshold}
    if not candidates:
        return set(), {}, 0
    if suppressions is None:
        suppressions = await db.get_active_alert_suppressions()
    keys = {h: _host_alert_key(h, flapping.HOST_METRIC) for h in candidates}
    closed = await db.get_alert_closed_times(keys.values())
    held: set[int] = set()
    ended: dict[int, str] = {}
    raised = 0
    for host_id in sorted(candidates):
        alert = open_alerts.get(host_id)
        verdict = flapping.assess(
            filter(None, map(flapping.parse_time, changes.get(host_id, []))),
            now,
            threshold,
            window,
            opened_at=opened.get(host_id),
            closed_at=flapping.parse_time(closed.get(keys[host_id])),
        )
        if alert is None and not verdict.starts:
            continue
        host = await db.get_host(host_id)
        if not host:
            continue
        suppressed = any(
            _suppression_active_local(suppressions, host_id, m, host.get("group_id"))
            for m in (flapping.HOST_METRIC, host_reachability.METRIC_DOWN)
        )
        if alert is not None and verdict.quiet:
            if host_id in down and not down[host_id]["reported"]:
                # Missed a poll, not yet reported down: wait for the next one
                # rather than close the alert without its recovery notice.
                held.add(host_id)
                continue
            # Down: the down alert follows in this sweep and is the notice.
            # Only a host seen up again has recovered.
            if host_id in down:
                ended[host_id] = keys[host_id]
                continue
            recovered = False
            if not suppressed:
                last = await db.get_last_availability_state(host_id)
                recovered = bool(last) and last["new_state"] == "up"
            await db.resolve_monitoring_alerts(keys[host_id], "auto-resolved (stopped flapping)", notify=recovered)
            ended[host_id] = ""
            continue
        if alert is None:
            cls = classes.get(host_id)
            # Behind another host: that one is the cause.
            if suppressed or (cls is not None and not cls.root_cause):
                continue
        held.add(host_id)
        if suppressed:
            continue
        hostname = str(host.get("hostname") or host.get("ip_address") or f"host {host_id}")
        text = flapping.message("Host", verdict)
        if alert is None or alert.get("message") != text:
            await db.create_monitoring_alert(
                host_id=host_id,
                poll_id=None,
                alert_type=host_reachability.ALERT_TYPE,
                metric=flapping.HOST_METRIC,
                message=text,
                severity="critical",
                value=float(verdict.count),
                threshold=float(threshold),
                dedup_key=keys[host_id],
                hostname=hostname,
                hold_acknowledged=True,
                root_host_id=host_id,
            )
            raised += 1
        if alert is None:
            for metric in host_reachability.METRICS:
                await db.resolve_monitoring_alerts(
                    _host_alert_key(host_id, metric), flapping.REPLACED_BY, notify=False
                )
    return held, ended, raised


async def _flapping_resolved_by_hand(host_ids: Iterable[int]) -> dict[int, dict]:
    """Of these down hosts, those whose flapping alert a person resolved and
    that have stayed down since, with that alert: their down alert is still
    owed its notice. One that has changed since is marked followed up."""
    rows = [
        a
        for a in await db.list_resolved_flapping_to_follow_up(
            _host_alert_key(h, flapping.HOST_METRIC) for h in host_ids
        )
        # The others are Plexus closing it.
        if str(a["resolved_by"] or "") and not str(a["resolved_by"]).startswith(db.AUTO_RESOLVED)
    ]
    if not rows:
        return {}
    changes = await db.get_host_state_changes(min(str(a["resolved_at"]) for a in rows), _host_down_after_polls())
    owed: dict[int, dict] = {}
    for alert in rows:
        host_id = int(alert["host_id"])
        if any(t > str(alert["resolved_at"]) for t in changes.get(host_id, [])):
            await db.mark_flapping_resolve_followed_up(alert["id"], alert["resolved_at"])
        else:
            owed[host_id] = alert
    return owed


async def _evaluate_host_reachability(suppressions: list[dict] | None = None) -> int:
    """Raise and resolve the ``host_down`` / ``host_unreachable`` alerts
    from the hosts down now; run after each poll sweep. Returns how many
    alerts were raised or changed.

    A reported down host (``_current_host_reachability``) that is a root
    cause gets ``host_down`` (critical, notified); one unreachable behind a
    root cause gets ``host_unreachable`` (info, not notified). A host that
    is no longer down has both resolved, and a host whose class changed has
    the other one resolved. A suppressed host (a suppression of its metric
    or of ``host_down``) or one not yet reported raises nothing, and its open
    alerts are left as they are. An alert whose message has not changed is
    not written again: a sweep with nothing changed costs a few reads. An
    alert an operator acknowledged is held while the host stays down and
    cleared when it answers (``create_monitoring_alert``)."""
    async with _HOST_REACHABILITY_LOCK:
        _HOST_REACHABILITY_LAST[0] = time.monotonic()
        down, classes = await _current_host_reachability()
        flapping_hosts, stopped_flapping, raised = await _evaluate_host_flapping(suppressions, down, classes)
        # What was only learned since an outage ended: its cause may be power.
        await outage_review.review_hosts()
        # Open, or acknowledged and held until the host answers: the held
        # ones are resolved (cleared) too, so the next outage alerts again.
        open_rows = await db.list_open_monitoring_alerts_by_metric(host_reachability.METRICS, include_held=True)
        if not classes and not open_rows and not any(stopped_flapping.values()):
            return raised
        if suppressions is None:
            suppressions = await db.get_active_alert_suppressions()
        cooldown = int(
            state.MONITORING_CONFIG.get(
                "default_cooldown_minutes", state.MONITORING_DEFAULTS["default_cooldown_minutes"]
            )
        )
        open_by_key = {str(r.get("dedup_key") or ""): r for r in open_rows}
        entities_behind = await db.count_topology_entities_behind_hosts() if classes else {}
        by_hand = await _flapping_resolved_by_hand(h for h, row in down.items() if row["reported"])
        keep: set[str] = set()
        # The hosts that may be why a whole site is down.
        roots = {h: row for h, row in down.items() if row["reported"] and h in classes and classes[h].root_cause}
        outage_causes = await host_outage_cause.causes(
            [h for h in roots if host_outage_cause.alert_key(h) not in open_by_key]
        )
        for host_id, row in down.items():
            cls = classes.get(host_id)
            metric = host_reachability.METRIC_DOWN if cls and cls.root_cause else host_reachability.METRIC_UNREACHABLE
            if (
                cls is None
                or host_id in flapping_hosts
                or not row["reported"]
                or any(
                    _suppression_active_local(suppressions, host_id, m, row.get("group_id"))
                    for m in (host_reachability.METRIC_DOWN, metric)
                )
            ):
                keep.update(_host_alert_key(host_id, m) for m in host_reachability.METRICS)
                continue
            key = _host_alert_key(host_id, metric)
            keep.add(key)
            message = _host_reachability_message(down, cls, entities_behind.get(host_id, 0))
            existing = open_by_key.get(key)
            # Only a root cause's alert is notified: behind another, it waits.
            resolved = by_hand.get(host_id) if cls.root_cause else None
            if existing is not None and existing.get("message") == message:
                if resolved:
                    await db.mark_flapping_resolve_followed_up(resolved["id"], resolved["resolved_at"])
                continue
            after_flapping = host_id in stopped_flapping or resolved is not None
            await db.create_monitoring_alert(
                host_id=host_id,
                poll_id=row.get("poll_id"),
                alert_type=host_reachability.ALERT_TYPE,
                metric=metric,
                message=message,
                severity="critical" if cls.root_cause else "info",
                value=float(len(cls.unreachable)) if cls.root_cause else None,
                dedup_key=key,
                hostname=str(row.get("hostname") or ""),
                notify=cls.root_cause,
                # After flapping, a host still down is a new alert with its
                # notice, also when it joins an incident.
                cooldown_minutes=0 if after_flapping else cooldown,
                own_notice=after_flapping,
                hold_acknowledged=True,
                # Its incident: the root cause's (netcontrol.incidents).
                root_host_id=host_id if cls.root_cause else (cls.behind[0] if cls.behind else None),
                outage_cause=outage_causes.get(host_id) if existing is None else None,
            )
            raised += 1
            # After the alert: after a restart in between, this runs again.
            if resolved:
                await db.mark_flapping_resolve_followed_up(resolved["id"], resolved["resolved_at"])
        await host_outage_cause.refresh(
            {h: row.get("down_since") for h, row in roots.items() if host_outage_cause.alert_key(h) in open_by_key}
        )
        for key, alert in open_by_key.items():
            if not key or key in keep:
                continue
            still_down = alert.get("host_id") is not None and int(alert["host_id"]) in down
            # Still down behind a new root cause: not a recovery, no notice.
            await db.resolve_monitoring_alerts(
                key,
                "auto-resolved (root cause changed)" if still_down else "auto-resolved (host answers again)",
                notify=not still_down,
            )
        for key in filter(None, stopped_flapping.values()):
            await db.resolve_monitoring_alerts(key, "auto-resolved (stopped flapping)", notify=False)
        return raised


async def evaluate_host_reachability_if_due(suppressions: list[dict] | None = None) -> int:
    """``_evaluate_host_reachability`` unless an evaluation started less
    than one global poll interval ago (the scheduled sweep runs one every
    interval): a remote poller's batches, which arrive whenever its hosts
    are due, add at most one evaluation per interval instead of one over
    the whole fleet per batch. Returns how many alerts were raised."""
    interval = float(state.MONITORING_CONFIG.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"]))
    last = _HOST_REACHABILITY_LAST[0]
    if last and time.monotonic() - last < interval:
        return 0
    return await _evaluate_host_reachability(suppressions)


async def annotate_host_reachability(polls: list[dict], scope: dict, *, own_group: bool = False) -> None:
    """Add to each poll row what the Devices tab shows: ``reachability``
    (``down``, ``unreachable`` or ``""``), ``down_since`` and
    ``unreachable_behind`` (the names of the root causes; for a scoped
    caller only those of hosts in its groups; with ``own_group`` only those
    in the row's own ``group_id``, for a text every reader of it may see)."""
    if not polls:
        return
    down, classes = await _current_host_reachability()
    for row in polls:
        readable = {row.get("group_id")} if own_group else scope.get("group_ids")
        host_id = row.get("host_id")
        info = down.get(int(host_id)) if host_id is not None else None
        cls = classes.get(int(host_id)) if host_id is not None else None
        if info is None or cls is None or not info["reported"]:
            row.update(reachability="", down_since=None, unreachable_behind=[])
            continue
        behind = [
            str(down[h].get("hostname") or down[h].get("ip_address") or "")
            for h in cls.behind
            if readable is None or (down[h].get("group_id") is not None and int(down[h]["group_id"]) in readable)
        ]
        row.update(
            reachability="down" if cls.root_cause else "unreachable",
            down_since=info.get("down_since"),
            unreachable_behind=behind,
        )


# Per-poll interface counters: they change on every poll of a busy port and
# are stored per poll in interface_ts (octets and rates) and as error rate
# samples, so they are left out of the poll's detail digest.
_IF_COUNTER_KEYS = frozenset({"in_octets", "out_octets", *(field for field, _metric in db.INTERFACE_ERROR_COUNTERS)})


def poll_details_digest(if_details: list[dict], vpn_details: str, route_snapshot: str) -> str:
    """The state a poll's detail blobs describe: each interface without its
    counters (index, name, status, speed, ...), the VPN details and the
    stored route snapshot. Polls with the same digest show the same state,
    so ``create_monitoring_poll`` keeps the blobs only where it changes."""
    interfaces = [{k: v for k, v in iface.items() if k not in _IF_COUNTER_KEYS} for iface in if_details or []]
    return fingerprint(json.dumps(interfaces, sort_keys=True, default=str), vpn_details, route_snapshot)


async def _close_if_set_off(host_id: int) -> bool:
    """``db.close_host_off_poll_alerts``; False when it could not be told."""
    try:
        return await db.close_host_off_poll_alerts(host_id)
    except Exception as exc:  # the result is still stored and evaluated
        LOGGER.warning("monitoring: mode check of host %s failed: %s", host_id, redact_value(_exc_text(exc)))
        return False


async def _process_poll_result(
    h: dict,
    res: dict,
    alert_rules_cache: list,
    suppressions: list[dict] | None = None,
    *,
    backfill: bool = False,
    evaluate: bool = True,
    earlier_restart: dict | None = None,
) -> int:
    """Persist one poll result and run availability/alerting/metrics/baseline/
    churn for the host. Returns the number of alerts created.

    Invoked per-host as each poll completes (see ``_run_monitoring_poll_once``)
    so this DB and alert work overlaps with the network polls still in flight,
    rather than running as a serial tail after every device has been polled.

    ``backfill``: a result read earlier than it is stored (a remote poller's
    buffered results, stored oldest first): the poll row, its availability
    transitions and its metric samples are stored under the result's read
    time (``poll_read_time``), not now. ``evaluate`` False stores the reading
    only (poll row, availability, rates, metric samples): no alert, baseline,
    vendor state, DHCP / QoS state or route history, for a result an
    hour-old condition must not alert on because a newer one follows.
    ``earlier_restart``: the restart an earlier result of the same batch
    showed; a restart is an event, so the evaluated result raises its alert.

    A host set to off since its poll began is stored the same way as with
    ``evaluate`` False, and keeps no unresolved poll alert.
    """
    alerts_created = 0
    stored_at = db_time_text(poll_read_time(res)) if backfill else None

    # The interfaces not monitored (the skip rules, an operator's choice)
    # leave the result here, before anything stores or alerts on them; the
    # bandwidth overrides go on the rows kept (netcontrol/interface_choices.py).
    skipped = await interface_choices.apply_to_result(res)
    skipped_socket_indexes = set()
    is_socket = cato_snmp.RESULT_KEY in res or h.get("device_type") == cato_snmp.STATUS_KIND
    if skipped and is_socket:
        skipped_socket_indexes = {str(i["if_index"]) for i in skipped}
        cato_snmp.exclude_interfaces(res.get(cato_snmp.RESULT_KEY) or {}, skipped_socket_indexes)

    # A restart told from the uptime, against the host's last stored poll
    # (read before this one is stored); a restart may follow a module swap,
    # so the next poll reads the hardware components too.
    if res.get("uptime_seconds") is not None:
        try:
            res["restart"] = await _restart_since_last_poll(res["host_id"], res["uptime_seconds"], poll_read_time(res))
        except Exception as exc:
            LOGGER.debug("monitoring: restart check failed for host %s: %s", res["host_id"], redact_value(str(exc)))
        if res.get("restart"):
            monitoring_repoll.mark_hardware_stale(res["host_id"])
            # Its counters began again: no rate spans the restart. Done before
            # the poll row is stored, so a stop in between finds it again.
            try:
                await db.forget_interface_counter_baselines(res["host_id"])
            except Exception as exc:
                LOGGER.warning(
                    "monitoring: interface baselines of host %s not reset: %s", res["host_id"], redact_value(str(exc))
                )

    # Store poll result
    vpn_details = json.dumps(res["vpn_details"])
    route_snapshot = res["route_snapshot"][:5000]
    poll_id = await db.create_monitoring_poll(
        host_id=res["host_id"],
        cpu_percent=res["cpu_percent"],
        memory_percent=res["memory_percent"],
        memory_used_mb=res["memory_used_mb"],
        memory_total_mb=res["memory_total_mb"],
        uptime_seconds=res["uptime_seconds"],
        if_up_count=res["if_up_count"],
        if_down_count=res["if_down_count"],
        if_admin_down=res["if_admin_down"],
        if_details=json.dumps(res["if_details"]),
        vpn_tunnels_up=res["vpn_tunnels_up"],
        vpn_tunnels_down=res["vpn_tunnels_down"],
        vpn_details=vpn_details,
        route_count=res["route_count"],
        route_snapshot=route_snapshot,
        poll_status=res["poll_status"],
        poll_error=res["poll_error"],
        response_time_ms=res.get("response_time_ms"),
        packet_loss_pct=res.get("packet_loss_pct"),
        icmp_alive=res.get("icmp_alive"),
        icmp_rtt_ms=res.get("icmp_rtt_ms"),
        details_digest=poll_details_digest(res["if_details"], vpn_details, route_snapshot),
        polled_at=stored_at,
    )

    # ── Newest vendor state and identity ──
    for result_key, kind, identity in _VENDOR_STATES:
        if evaluate and res.get(result_key):
            try:
                await _store_vendor_status(h, kind, res[result_key], *identity(res[result_key]))
            except Exception as exc:
                LOGGER.warning(
                    "monitoring: storing %s state failed for host %s: %s",
                    kind,
                    res["host_id"],
                    redact_value(str(exc)),
                )

    # ── Availability Tracking: detect state transitions ──
    try:
        await _track_availability_from_poll(
            res,
            poll_id,
            hostname=h.get("hostname"),
            ip_address=h.get("ip_address"),
            at=stored_at,
        )
    except Exception as exc:
        LOGGER.debug("availability: tracking error for host %s: %s", res["host_id"], str(exc))

    # ── Interface rates: computed once against the previous counters, read
    # by the per-interface alert rules and stored by the metrics engine ──
    if_rates: InterfaceRates | None = None
    try:
        if_rates = await compute_interface_rates(
            res["host_id"],
            res.get("if_details", []),
            read_at=poll_read_time(res),
            restarted=bool(res.get("restart")),
        )
    except Exception as exc:
        LOGGER.debug("metrics: interface rates failed for host %s: %s", res["host_id"], redact_value(str(exc)))
    res["if_rates"] = if_rates.rates if if_rates is not None else {}
    if if_rates is not None:
        res["traffic_previous"] = if_rates.traffic_previous
        res["errors_previous"] = if_rates.errors_previous

    # Asked here, not when the poll began: the host may be off by now.
    if evaluate and await _close_if_set_off(res["host_id"]):
        evaluate = False

    if evaluate:
        # ── DHCP pools the CLI read: stored with their levels for the alerts ──
        await dhcp_pools.record_poll(h, res)
        # ── The newest QoS read, for the device page and the fleet view ──
        await qos_health.record_poll(h, res)
        # ── The latest custom OID values, for the device page ──
        try:
            await custom_oids.store_latest(int(res["host_id"]), res, db_time_text(poll_read_time(res)))
        except Exception as exc:
            LOGGER.warning(
                "custom OIDs: latest values of host %s not stored: %s", res["host_id"], redact_value(str(exc))
            )

        # A restart found earlier in the batch: alerted here, after the rates,
        # which it does not reset again.
        if earlier_restart and not res.get("restart"):
            res["restart"] = earlier_restart

        # ── Alerting Engine: evaluate built-in thresholds + user rules ──
        alerts_created += await _evaluate_alerts_for_poll(
            res,
            poll_id,
            h.get("group_id"),
            alert_rules_cache,
            hostname=h.get("hostname", ""),
            suppressions=suppressions,
            skipped_socket_indexes=skipped_socket_indexes,
            is_socket=is_socket,
        )

    # ── Metrics Engine: emit flexible metric samples + interface TS ──
    try:
        await emit_metric_samples_from_poll(res, sampled_at=stored_at)
        if if_rates is not None:
            await store_interface_ts_from_poll(res["host_id"], res.get("if_details", []), if_rates, backfill=backfill)
            await store_interface_error_metrics_from_poll(
                res["host_id"], res.get("if_details", []), if_rates, backfill=backfill
            )
    except Exception as exc:
        LOGGER.debug("metrics: emission error for host %s: %s", res["host_id"], redact_value(str(exc)))

    if not evaluate:
        return alerts_created

    # ── Baseline Deviation Alerting ──
    try:
        from netcontrol.routes.baseline_alerting import evaluate_baseline_alerts_for_poll

        baseline_alerts = await evaluate_baseline_alerts_for_poll(res, poll_id, h, suppressions)
        alerts_created += baseline_alerts
    except Exception as exc:
        LOGGER.debug("baseline: evaluation error for host %s: %s", res["host_id"], redact_value(str(exc)))

    # Route table monitoring (netcontrol/route_monitor.py): the per-prefix
    # history against the previous read, and the withdrawn / next hop / mass
    # withdrawal / churn alerts. The churn event resolves an hour after the
    # last one (_resolve_expired_poll_events).
    if res["route_snapshot"]:
        written, prev_snap = await store_route_snapshot(
            res["host_id"], res["route_snapshot"], res["route_count"], monitor=False
        )
        alerts_created += await route_monitor.process_capture(
            res["host_id"],
            res["route_snapshot"],
            res["route_count"],
            prev_snap,
            written,
            host={**h, "id": res["host_id"]},
            poll_id=poll_id,
        )

    # The routing state read with the full route table: a row per kind that changed.
    if res.get(_ROUTING_STATE_KEY) is not None:
        try:
            await store_routing_state(res["host_id"], str(h.get("device_type") or "cisco_ios"), res[_ROUTING_STATE_KEY])
        except Exception:  # noqa: BLE001 - the poll's own record is already stored
            LOGGER.warning("monitoring: routing state not stored for host %s", res["host_id"], exc_info=True)

    # Set to off while the alerts above were raised: close them too.
    await _close_if_set_off(res["host_id"])

    return alerts_created


def _ups_identity(ups: dict) -> tuple[str, str, str]:
    """A UPS's identity on its host: the UPS model and serial (the card's
    sysDescr names only the card) and the card's firmware as the software
    version."""
    return str(ups.get("model") or ""), str(ups.get("nmc_firmware") or ""), str(ups.get("serial") or "")


# The vendor states the poll keeps per host: (result key, the
# host_vendor_status kind, the (model, software version, serial) it gives
# the host).
_VENDOR_STATES: tuple[tuple[str, str, Callable[[dict], tuple[str, str, str]]], ...] = (
    ("ups", apc_snmp.STATUS_KIND, _ups_identity),
    (synology_snmp.RESULT_KEY, synology_snmp.STATUS_KIND, synology_snmp.host_identity),
    (cato_snmp.RESULT_KEY, cato_snmp.STATUS_KIND, cato_snmp.host_identity),
)


async def _store_vendor_status(h: dict, kind: str, status: dict, model: str, version: str, serial: str) -> None:
    """Keep a host's newest vendor state (``host_vendor_status``) and the
    identity it reported on the host. A field is written only when the
    device reported it and it changed."""
    await db.set_host_vendor_status(h["id"], kind, status)
    model, version, serial = model.strip(), version.strip(), serial.strip()
    if (model and model != (h.get("model") or "")) or (version and version != (h.get("software_version") or "")):
        await db.update_host_device_info(
            h["id"], model or h.get("model") or "", version or h.get("software_version") or ""
        )
    if serial and serial != (h.get("serial_number") or ""):
        await db.update_host_serial(h["id"], serial)


# host id -> the poll of that host now running, whichever sweep started it
# (the scheduled cycle, a manual poll, a re-poll after a trap). A device gets
# one monitoring session at a time: a sweep that reaches a host another sweep
# is polling waits for that poll and takes its outcome. The future resolves to
# ``(result, error)``, or to ``None`` when the poll was cancelled before it
# had an outcome.
_HOST_POLLS_RUNNING: dict[int, asyncio.Future] = {}


def _poll_settings() -> tuple[int, float]:
    """The sweep's fan-out and one device's poll ceiling, from Settings >
    Monitoring (``poll_concurrency``, ``per_host_timeout_seconds``; bounded
    by ``state._sanitize_monitoring_config``)."""
    config, defaults = state.MONITORING_CONFIG, state.MONITORING_DEFAULTS
    concurrency = max(1, int(config.get("poll_concurrency", defaults["poll_concurrency"])))
    timeout = float(config.get("per_host_timeout_seconds", defaults["per_host_timeout_seconds"]))
    return concurrency, timeout


# The most workers that store a sweep's results at once. Each holds one
# database connection while it stores a host (``_process_poll_result``), so
# the cap keeps the pool (``APP_DB_POOL_MAX``) free for the polls and the UI.
RESULT_WORKERS_MAX = 8


def _result_worker_count(concurrency: int) -> int:
    """How many workers store the results of a sweep polling ``concurrency``
    devices at once: as many, up to ``RESULT_WORKERS_MAX``."""
    return max(1, min(RESULT_WORKERS_MAX, int(concurrency)))


class _HostStoreOrder:
    """Stores a host's poll results one at a time, in the order the polls
    finished, whichever sweep holds them (the scheduled one and a manual one
    can overlap; ``_HOST_POLLS_RUNNING`` already keeps two polls of one
    device from overlapping, so the finish order is the poll order).

    ``ticket(host_id)`` is taken when a sweep gets the result; ``turn``
    waits for the host's earlier tickets and is released on leaving, also
    when the store failed or the sweep was cancelled (``release``)."""

    def __init__(self) -> None:
        self._tail: dict[int, asyncio.Future] = {}

    def ticket(self, host_id: int) -> tuple[asyncio.Future | None, asyncio.Future]:
        loop = asyncio.get_running_loop()
        before = self._tail.get(host_id)
        # A future of another event loop is one a closed loop left behind.
        if before is not None and (before.done() or before.get_loop() is not loop):
            before = None
        mine: asyncio.Future = loop.create_future()
        self._tail[host_id] = mine
        return before, mine

    def release(self, host_id: int, ticket: tuple[asyncio.Future | None, asyncio.Future]) -> None:
        mine = ticket[1]
        if not mine.done():
            mine.set_result(None)
        if self._tail.get(host_id) is mine:
            del self._tail[host_id]

    @contextlib.asynccontextmanager
    async def turn(self, host_id: int, ticket: tuple[asyncio.Future | None, asyncio.Future]):
        try:
            if ticket[0] is not None:
                # Shielded: cancelling this store must not cancel the other.
                await asyncio.shield(ticket[0])
            yield
        finally:
            self.release(host_id, ticket)


_HOST_STORE_ORDER = _HostStoreOrder()


async def _poll_target(
    host: dict, cred: dict | None, snmp_cfg: dict, sem: asyncio.Semaphore, poll_timeout: float
) -> tuple[dict, dict | None, Exception | None, bool]:
    """Poll one host of a sweep, under the sweep's concurrency limit and the
    per-device timeout: ``(host, result, error, joined)``.

    The timeout is a hard ceiling: without it a host whose SNMP agent stalls
    mid-walk, or whose SSH session connects but never returns a prompt, pins
    a semaphore slot for good. A failure is returned, not raised, so the sweep
    can name the device.

    ``joined`` is true when another sweep was already polling this host and
    its outcome is returned (``_HOST_POLLS_RUNNING``). That sweep stores the
    result and records the failure; the caller must not do either again."""
    host_id = int(host["id"])
    loop = asyncio.get_running_loop()
    async with sem:
        # A future of another event loop is one a closed loop left behind.
        while (running := _HOST_POLLS_RUNNING.get(host_id)) is not None and running.get_loop() is loop:
            # Shielded: cancelling this sweep must not cancel the other's future.
            shared = await asyncio.shield(running)
            if shared is not None:
                return host, shared[0], shared[1], True
        done: asyncio.Future = loop.create_future()
        _HOST_POLLS_RUNNING[host_id] = done
        outcome: tuple[dict | None, Exception | None] | None = None
        try:
            try:
                outcome = (
                    await asyncio.wait_for(_poll_host_monitoring(host, cred, snmp_cfg), timeout=poll_timeout),
                    None,
                )
            except TimeoutError:
                # Bare TimeoutError stringifies to ''; say what happened.
                outcome = (None, TimeoutError(f"poll exceeded {poll_timeout:.0f}s"))
            except Exception as exc:  # noqa: BLE001 - recorded per host by the sweep
                outcome = (None, exc)
            return host, outcome[0], outcome[1], False
        finally:
            if _HOST_POLLS_RUNNING.get(host_id) is done:
                del _HOST_POLLS_RUNNING[host_id]
            done.set_result(outcome)


async def _due_poll_targets(
    targets: list[tuple[dict, dict | None, dict]], now: float, *, prune: bool
) -> tuple[list[tuple[dict, dict | None, dict]], int]:
    """The targets due at ``now`` on their effective interval, and how many
    are not (``netcontrol.poll_schedule``). The first call after a start
    seeds the due state from each host's newest stored poll. ``prune``
    (a sweep over the whole fleet): forget the hosts no longer targets."""
    schedule = poll_schedule.SCHEDULE
    if not schedule.seeded:
        try:
            stored = await db.get_last_poll_times()
        except Exception as exc:  # no seed: every host counts as due, as before
            LOGGER.warning("monitoring: reading the last poll times failed: %s", redact_value(_exc_text(exc)))
        else:
            schedule.seed({host_id: _parse_db_time(at) for host_id, at in stored.items()}, now)
    global_interval = float(
        state.MONITORING_CONFIG.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    )
    intervals = {int(h["id"]): float(h.get(_EFFECTIVE_INTERVAL_KEY) or global_interval) for h, _c, _s in targets}
    if prune:
        schedule.forget(intervals)
        _SWEEP_INTERVALS.clear()
        _SWEEP_INTERVALS.update(intervals)
    due = set(poll_schedule.due_host_ids(intervals, schedule.last_polled, now))
    return [t for t in targets if int(t[0]["id"]) in due], len(targets) - len(due)


# ``{host_id: effective interval}`` of the targets of the last scheduled
# sweep over the whole fleet (``_due_poll_targets``), for ``_poll_sleep_seconds``.
_SWEEP_INTERVALS: dict[int, float] = {}


async def _poll_sleep_seconds(elapsed: float = 0.0) -> float:
    """The scheduled loop's sleep before its next sweep (before jitter),
    ``elapsed`` seconds after the start of the last sweep.

    With no interval override, or with monitoring off: the global interval
    counted from the start of the last sweep, so a sweep that takes a minute
    does not push every later one a minute back (0 when the sweep took the
    whole interval or more: the next starts at once). With an override in
    use: until the first host of the last sweep is due
    (``poll_schedule.sleep_before_sweep``), so a host on 120 seconds beside
    hosts on 90 is polled every 120 seconds and not at every second sweep,
    and the hosts on the global interval keep theirs."""
    config = state.MONITORING_CONFIG
    global_interval = int(config.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"]))
    floor = poll_schedule.floor_of(config)
    try:
        overrides = list(await db.get_poll_interval_overrides())
    except Exception as exc:
        LOGGER.warning("monitoring: reading the poll interval overrides failed: %s", redact_value(_exc_text(exc)))
        overrides = []
    shortest = max(0.0, poll_schedule.wake_interval(global_interval, overrides, floor) - max(0.0, elapsed))
    if not overrides or not config.get("enabled"):
        return shortest
    to_next_due = poll_schedule.seconds_to_next_due(_SWEEP_INTERVALS, poll_schedule.SCHEDULE.last_polled, time.time())
    return poll_schedule.sleep_before_sweep(shortest, to_next_due)


def _late_targets(targets: list[tuple[dict, dict | None, dict]], now: float) -> int:
    """How many of the due ``targets`` were last polled more than two of
    their effective intervals before ``now`` (never polled: not late)."""
    global_interval = float(
        state.MONITORING_CONFIG.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    )
    last_polled = poll_schedule.SCHEDULE.last_polled
    late = 0
    for h, _cred, _cfg in targets:
        last = last_polled.get(int(h["id"]))
        interval = float(h.get(_EFFECTIVE_INTERVAL_KEY) or global_interval)
        if last is not None and now - last > 2 * interval:
            late += 1
    return late


async def _store_failed_poll(h: dict, error: str, alert_rules_cache: list, suppressions: list[dict] | None) -> int:
    """Store a poll that did not happen (timed out, raised, or skipped by
    the backoff) as a failed poll of ``h``: its row, its availability
    change, its alerts. Returns the alerts created."""
    try:
        return await _process_poll_result(
            h, failed_poll_result(int(h["id"]), error), alert_rules_cache, suppressions=suppressions
        )
    except Exception as exc:  # one host's persistence must not abort the cycle
        LOGGER.warning(
            "monitoring: storing a failed poll of %s failed: %s", h.get("hostname", "?"), redact_value(_exc_text(exc))
        )
        return 0


async def _evaluate_not_polled(central: list[dict], suppressions: list[dict]) -> int:
    """The ``not_polled`` alerts (``netcontrol.poll_staleness``) of the
    hosts this server polls (``central``: every target of the sweep, due
    or not, without the remote pollers' hosts)."""
    global_interval = float(
        state.MONITORING_CONFIG.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    )
    intervals = {int(h["id"]): float(h.get(_EFFECTIVE_INTERVAL_KEY) or global_interval) for h in central}
    last = {
        host_id: (_parse_db_time(at), status) for host_id, (at, status) in (await db.get_last_poll_states()).items()
    }
    return await poll_staleness.evaluate(central, intervals, last, suppressions, _suppression_active_local, time.time())


# A host's poll claim holds its effective interval less this margin (never
# under half of it), so the server that polls it keeps it from sweep to sweep.
POLL_CLAIM_MARGIN_SECONDS = 10.0


def _host_interval(h: dict) -> float:
    """``h``'s effective poll interval (its override, or the global one)."""
    global_interval = float(
        state.MONITORING_CONFIG.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    )
    return float(h.get(_EFFECTIVE_INTERVAL_KEY) or global_interval)


async def _claim_poll_targets(
    targets: list[tuple[dict, dict | None, dict]], now: float, *, force: bool
) -> tuple[list[tuple[dict, dict | None, dict]], int]:
    """The ``targets`` this server polls now, and how many another app
    server sharing the database claimed (``db.claim_poll_hosts``): each
    host's claim holds its interval less ``POLL_CLAIM_MARGIN_SECONDS``. A
    manual poll (``force``) claims every host it polls. When the claim
    cannot be read the server polls them all, as a single server does."""
    if not targets:
        return targets, 0
    gaps = {
        int(h["id"]): float(schedule_wake.claim_gap(_host_interval(h), POLL_CLAIM_MARGIN_SECONDS))
        for h, _c, _s in targets
    }
    try:
        claimed = await db.claim_poll_hosts(gaps, now, force=force)
    except Exception as exc:
        LOGGER.warning("monitoring: claiming the hosts to poll failed: %s", redact_value(_exc_text(exc)))
        return targets, 0
    kept = [t for t in targets if int(t[0]["id"]) in claimed]
    return kept, len(targets) - len(kept)


def _runs_fleet_checks(*, force: bool, central: list[dict], due: int, claimed_elsewhere: int) -> bool:
    """Whether this sweep runs the fleet checks (``_run_fleet_checks``): a
    manual or partial one always; a scheduled one unless another app server
    sharing the database claimed every host due (a standby leaves them to
    the server that polls). A single server always runs them, as does one
    with no hosts of its own (the remote pollers are still checked)."""
    if force or not central:
        return True
    return due > 0 or claimed_elsewhere == 0


async def _record_host_health(host_ids: frozenset[int] | None) -> None:
    """Keep the health state changes of these hosts (None: every polled
    host; ``netcontrol.health_history``), after the checks they come from."""
    from netcontrol import health_history

    try:
        await health_history.record(host_ids)
    except Exception as exc:
        LOGGER.warning("monitoring: recording host health failed: %s", redact_value(_exc_text(exc)))


async def _run_fleet_checks(central: list[dict], suppressions_cache: list[dict], *, full: bool) -> int:
    """The checks over the whole fleet after a sweep; returns the alerts
    created. ``full``: the sweep covered every host, so the not polled
    check runs too."""
    alerts_created = 0
    # Host down / unreachable: over the whole fleet, also after a partial
    # sweep (one host coming back changes the class of those behind it).
    try:
        alerts_created += await _evaluate_host_reachability(suppressions_cache)
    except Exception as exc:
        LOGGER.warning("monitoring: host down evaluation failed: %s", redact_value(_exc_text(exc)))
    # Hosts this server polls whose newest poll is too old (netcontrol.poll_staleness).
    if full:
        try:
            alerts_created += await _evaluate_not_polled(central, suppressions_cache)
        except Exception as exc:
            LOGGER.warning("monitoring: not polled check failed: %s", redact_value(_exc_text(exc)))
    # Remote pollers that stopped checking in (netcontrol.remote_pollers).
    try:
        alerts_created += await remote_pollers.evaluate_offline(suppressions_cache, _suppression_active_local)
    except Exception as exc:
        LOGGER.warning("monitoring: remote poller offline check failed: %s", redact_value(_exc_text(exc)))

    try:
        await _resolve_expired_poll_events()
    except Exception as exc:
        LOGGER.warning("monitoring: resolving expired poll events failed: %s", redact_value(_exc_text(exc)))
    return alerts_created


async def _run_monitoring_poll_once(*, force: bool = False, host_ids: frozenset[int] | None = None) -> dict:
    """Run one monitoring poll cycle across all groups with SNMP enabled
    (``host_ids``: only those hosts, for a caller limited by object scope)."""
    if not force and not state.MONITORING_CONFIG.get("enabled"):
        # Polling is off: no host is overdue (netcontrol.poll_staleness).
        try:
            await poll_staleness.resolve_all()
        except Exception as exc:
            LOGGER.warning("monitoring: resolving not polled alerts failed: %s", redact_value(_exc_text(exc)))
        return {"enabled": False, "hosts_polled": 0, "alerts_created": 0, "errors": 0}

    hosts_polled = 0
    alerts_created = 0
    errors = 0
    # The sweep's own figures (netcontrol.poller_health): stored at its end.
    sweep_started = time.monotonic()

    max_concurrency, poll_timeout = _poll_settings()
    sem = asyncio.Semaphore(max_concurrency)

    # Pre-load user-defined alert rules + active suppressions once for this
    # cycle so alert evaluation matches them in-memory instead of issuing one
    # is_alert_suppressed() query per firing check per host.
    alert_rules_cache = await db.get_alert_rules(enabled_only=True)
    suppressions_cache = await db.get_active_alert_suppressions()

    # One flat work list across every group, polled as a single concurrent
    # batch (a per-group gather would let one slow host in an early group
    # delay every later group). Backed-off hosts are skipped unless this is
    # a manual (force) poll.
    targets: list[tuple[dict, dict | None, dict]] = []
    backed_off = 0
    # Not polled at all (see _build_poll_targets): reported, never "down".
    awaiting = [h for h in await _awaiting_confirmation_hosts() if host_ids is None or int(h["id"]) in host_ids]
    if awaiting:
        LOGGER.info(
            "monitoring: not polling %d host(s), %s: %s",
            len(awaiting),
            ADDRESS_AWAITING_CONFIRMATION,
            ", ".join(str(h.get("hostname") or h.get("ip_address") or h["id"]) for h in awaiting[:10]),
        )
    # A scheduled sweep polls only the hosts due on their own interval
    # (netcontrol.poll_schedule); a manual one polls them all.
    sweep_at = time.time()
    try:
        await db.close_kind_off_alerts()
    except Exception as exc:  # noqa: BLE001 - the sweep goes on; the next one closes them
        LOGGER.warning("monitoring: closing alerts of unmonitored kinds failed: %s", redact_value(str(exc)))
    candidates = [t for t in await _build_poll_targets() if host_ids is None or int(t[0]["id"]) in host_ids]
    # Hosts a remote poller polls (netcontrol.remote_pollers) are never polled
    # here; a manual poll asks their poller to poll them at its next check-in.
    candidates, remote = await remote_pollers.split_remote_targets(candidates, queue_poll_now=force)
    # Hosts whose monitoring mode is source or off: never targets. A manual
    # poll says how many and why (netcontrol.monitored_hosts).
    not_polled = await monitored_hosts.not_polled_summary(host_ids) if force else {"source": 0, "off": 0, "message": ""}
    not_due = 0
    # Every host this server polls, due or not (the not polled check).
    central = [t[0] for t in candidates]
    if not force:
        candidates, not_due = await _due_poll_targets(candidates, sweep_at, prune=host_ids is None)
    # Of the app servers that share the database, one polls each host per
    # interval: due hosts another server claimed are not due here.
    candidates, claimed_elsewhere = await _claim_poll_targets(candidates, sweep_at, force=force)
    not_due += claimed_elsewhere
    # Due hosts whose last poll is more than two of their intervals old:
    # the sweep reaches them a whole interval late (or later).
    late = _late_targets(candidates, sweep_at) if not force else 0
    # Hosts the backoff skips this time: each stores a failed poll, so a
    # failing host keeps one row per interval for down detection and SLA.
    skipped: list[dict] = []
    for h, cred, snmp_cfg in candidates:
        # The backoff counts the host's own polls: it is asked only when the
        # host is due, and a skipped poll waits a whole interval again.
        if not force and _poll_backoff_should_skip(h["id"]):
            backed_off += 1
            skipped.append(h)
            continue
        targets.append((h, cred, snmp_cfg))
    # Polled now, or skipped by the backoff: next due one interval later. A
    # manual poll resets the due time too, so the schedule does not poll a
    # device again right after it.
    poll_schedule.SCHEDULE.mark((int(h["id"]) for h, _cred, _cfg in candidates), sweep_at)
    if force:
        # A manual poll (or a re-poll after a trap) reads the CLI part too.
        _cli_poll_reset(int(h["id"]) for h, _cred, _cfg in targets)

    # Each result is stored as its poll completes, by one of several workers
    # (``_result_worker_count``), so storing (rows, alerts, metrics,
    # baselines, route churn) overlaps the polls still in flight and does not
    # become a serial tail of the sweep. A host always goes to the same
    # worker, and ``_HOST_STORE_ORDER`` keeps its results in poll order
    # across sweeps. Counters are only changed between awaits.
    counts = {"polled": 0, "alerts": 0, "errors": 0}
    worker_count = _result_worker_count(max_concurrency)
    queues: list[asyncio.Queue] = [asyncio.Queue() for _ in range(worker_count)]
    tickets: list[tuple[int, tuple[asyncio.Future | None, asyncio.Future]]] = []

    def _queue_for_store(h: dict, item: tuple) -> None:
        host_id = int(h["id"])
        ticket = _HOST_STORE_ORDER.ticket(host_id)
        tickets.append((host_id, ticket))
        queues[host_id % worker_count].put_nowait((h, ticket, item))

    async def _store(h: dict, item: tuple) -> None:
        kind = item[0]
        if kind == "skipped":
            # Skipped by the backoff: stored as a failed poll.
            created = await _store_failed_poll(
                h, _backoff_skip_text(int(h["id"])), alert_rules_cache, suppressions_cache
            )
        elif kind == "failed":
            # The poll did not happen: stored as a failed poll.
            created = await _store_failed_poll(h, poll_failure_text(item[1]), alert_rules_cache, suppressions_cache)
        else:
            try:
                created = await _process_poll_result(h, item[1], alert_rules_cache, suppressions=suppressions_cache)
            except Exception as exc:  # one host's persistence must not abort the cycle
                LOGGER.warning(
                    "monitoring: post-process error for %s: %s", h.get("hostname", "?"), redact_value(_exc_text(exc))
                )
                created = 0
        counts["alerts"] += created

    async def _result_worker(queue: asyncio.Queue) -> None:
        while (entry := await queue.get()) is not None:
            h, ticket, item = entry
            try:
                async with _HOST_STORE_ORDER.turn(int(h["id"]), ticket):
                    await _store(h, item)
            except Exception as exc:  # pragma: no cover - _store catches per host
                LOGGER.warning("monitoring: storing a poll failed: %s", redact_value(_exc_text(exc)))

    workers = [asyncio.create_task(_result_worker(q)) for q in queues]
    tasks = [asyncio.create_task(_poll_target(h, c, s, sem, poll_timeout)) for h, c, s in targets]
    try:
        # Backoff skips first: known before any poll returns.
        for h in skipped:
            _queue_for_store(h, ("skipped",))
        for coro in asyncio.as_completed(tasks):
            try:
                h, res, err, joined = await coro
            except Exception as exc:  # task crashed without host context
                counts["errors"] += 1
                LOGGER.warning("monitoring: poll task crashed: %s", redact_value(_exc_text(exc)))
                continue
            if err is not None:
                counts["errors"] += 1
                if not joined:
                    _poll_backoff_record(h["id"], ok=False)
                    LOGGER.warning(
                        "monitoring: poll exception for %s: %s", h.get("hostname", "?"), redact_value(_exc_text(err))
                    )
                    _queue_for_store(h, ("failed", err))
                continue
            counts["polled"] += 1
            if joined:
                # Polled by another sweep, which stores the result.
                continue
            _poll_backoff_record(h["id"], ok=True)
            _queue_for_store(h, ("ok", res))
        for queue in queues:
            queue.put_nowait(None)
        await asyncio.gather(*workers)
    finally:
        # Cancelled mid-sweep: stop the polls and workers, and free the
        # store order for results never stored.
        for task in (*tasks, *workers):
            if not task.done():
                task.cancel()
        for host_id, ticket in tickets:
            _HOST_STORE_ORDER.release(host_id, ticket)
    hosts_polled, alerts_created, errors = counts["polled"], counts["alerts"], counts["errors"]

    fleet_checks = _runs_fleet_checks(
        force=force or host_ids is not None, central=central, due=len(candidates), claimed_elsewhere=claimed_elsewhere
    )
    if fleet_checks:
        alerts_created += await _run_fleet_checks(central, suppressions_cache, full=host_ids is None)
        await _record_host_health(host_ids)

    LOGGER.info(
        "monitoring: poll complete - %d hosts, %d alerts, %d errors, %d backed off, %d not due",
        hosts_polled,
        alerts_created,
        errors,
        backed_off,
        not_due,
    )
    await poller_health.record_sweep(
        time.monotonic() - sweep_started,
        force,
        {
            "targets": len(central),
            "due": len(candidates),
            "polled": hosts_polled,
            "failed": errors,
            "backed_off": backed_off,
            "late": late,
            "not_due": not_due,
            "remote": remote.count,
            "alerts_created": alerts_created,
        },
    )
    return {
        "enabled": True,
        "hosts_polled": hosts_polled,
        "alerts_created": alerts_created,
        "errors": errors,
        "backed_off": backed_off,
        # Hosts a scheduled sweep left for later: not due on their interval.
        "not_due": not_due,
        # Due hosts another app server sharing the database polls this time.
        "claimed_elsewhere": claimed_elsewhere,
        # Hosts left out because their address awaits an admin's confirmation.
        "awaiting_confirmation": len(awaiting),
        "skipped_reason": ADDRESS_AWAITING_CONFIRMATION if awaiting else "",
        # Hosts left to remote pollers, and what a manual poll tells about them.
        "remote": remote.count,
        "remote_message": remote.message(),
        # Hosts not polled for their monitoring mode (counted by a manual poll).
        "not_polled_source": not_polled["source"],
        "not_polled_off": not_polled["off"],
        "not_polled_message": not_polled["message"],
    }


# One manual fleet sweep at a time: both poll-now endpoints and the admin
# run-now share this lock, so parallel requests cannot multiply the SSH/SNMP
# sessions to every device. A manual poll while another runs answers 409
# (FLEET_POLL_RUNNING). The lock is only taken when it is free, never waited
# on. The scheduled cycle does not take it: it runs one sweep at a time by
# itself, and holding the lock for its whole sweep would refuse every Poll
# Now pressed meanwhile. So two sweeps can run at once (the scheduled one and
# one manual), but never two polls of one device (_HOST_POLLS_RUNNING).
_FLEET_POLL_LOCK = asyncio.Lock()
FLEET_POLL_RUNNING = "A manual monitoring poll is already running. Try again when it finishes."


async def _run_fleet_poll(*, force: bool = False, host_ids: frozenset[int] | None = None) -> dict | None:
    """``_run_monitoring_poll_once`` under the manual poll lock; ``None``,
    without polling, when a manual sweep is already running."""
    if _FLEET_POLL_LOCK.locked():
        return None
    async with _FLEET_POLL_LOCK:
        return await _run_monitoring_poll_once(force=force, host_ids=host_ids)


async def poll_host_now(host_id: int) -> dict:
    """Poll one host now, outside the schedule, through the scheduled
    cycle's code (an APC UPS after one of its SNMP traps). Nothing while
    monitoring is off."""
    if not state.MONITORING_CONFIG.get("enabled"):
        return {"enabled": False, "hosts_polled": 0, "alerts_created": 0, "errors": 0}
    return await _run_monitoring_poll_once(force=True, host_ids=frozenset({int(host_id)}))


async def _monitoring_poll_loop() -> None:
    """Infinite loop that polls device health at configurable intervals:
    it sleeps the global interval when no group or host has an override,
    else until the first host is due (``_poll_sleep_seconds``), both timed
    from the start of the last sweep, and each sweep polls the hosts due."""
    last_started: float | None = None
    while True:
        try:
            elapsed = 0.0 if last_started is None else time.monotonic() - last_started
            interval = await _poll_sleep_seconds(elapsed)
            poller_health.note_poll_sleep(interval)
            # Small positive jitter so poll ticks don't stay phase-locked with
            # the other background loops (escalation, drift, federation, FDM)
            # that all start at the same instant on app startup.
            await asyncio.sleep(interval + random.uniform(0, max(1.0, interval * 0.05)))
            last_started = time.monotonic()
            # Its heartbeat: the poll loop behind alert (netcontrol.poller_health).
            await poller_health.timed_pass(poller_health.LOOP_POLL, _run_monitoring_poll_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("monitoring poll loop failure: %s", redact_value(_exc_text(exc)))
            await asyncio.sleep(state.MONITORING_DEFAULTS["interval_seconds"])


LOOP_BASELINE = "baseline_computation"
BASELINE_INTERVAL_SECONDS = 6 * 3600
LOOP_ESCALATION = "alert_escalation"
LOOP_SLA = "sla_rollup"


async def _claimed_baseline_pass() -> bool:
    """A baseline pass, run by one of the app servers that share the
    database per interval (``claim_scheduled_run``). Returns whether this
    server ran it."""
    from netcontrol.routes.baseline_alerting import run_baseline_computation_cycle

    if not await db.claim_scheduled_run(LOOP_BASELINE, schedule_wake.claim_gap(BASELINE_INTERVAL_SECONDS)):
        return False
    await run_baseline_computation_cycle()
    return True


async def _baseline_computation_loop() -> None:
    """Background loop that recomputes metric baselines every 6 hours."""
    while True:
        try:
            await asyncio.sleep(BASELINE_INTERVAL_SECONDS)
            await poller_health.timed_pass(LOOP_BASELINE, _claimed_baseline_pass)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.debug("baseline computation loop failure: %s", redact_value(str(exc)))
            await asyncio.sleep(3600)


def _escalation_interval_seconds() -> int:
    """Seconds between escalation passes (``escalation_check_interval``)."""
    return int(state.MONITORING_CONFIG.get("escalation_check_interval", 60))


async def _claimed_escalation_pass() -> int:
    """An escalation pass, run by one of the app servers that share the
    database per interval (``claim_scheduled_run``); the others escalate
    nothing. Each alert escalates once besides (``db.escalate_alert``)."""
    if not await db.claim_scheduled_run(LOOP_ESCALATION, schedule_wake.claim_gap(_escalation_interval_seconds(), 5)):
        return 0
    # Acknowledgements that ran out: their alerts are open again, so this
    # pass escalates them and their escalation policies resume.
    try:
        reopened = await db.expire_alert_acknowledgements()
    except Exception as exc:  # noqa: BLE001 - the next pass tries again
        LOGGER.warning("acknowledgement expiry pass failed: %s", type(exc).__name__)
        reopened = 0
    if reopened:
        LOGGER.info("monitoring: %d alert acknowledgements expired; the alerts are open again", reopened)
    escalated = await _run_alert_escalation()
    # Escalation policies: the steps and repeats of open, unacknowledged
    # alerts (netcontrol.escalation_policies), whether or not severity
    # escalation is on.
    try:
        steps = await escalation_policies.run_policy_pass()
    except Exception as exc:  # noqa: BLE001 - the next pass tries again
        LOGGER.warning("escalation policy pass failed: %s", type(exc).__name__)
        steps = 0
    if steps:
        LOGGER.info("monitoring: escalation policies sent %d steps", steps)
    # Incidents whose alerts are all resolved are resolved too.
    await incidents.close_finished()
    return escalated + steps


async def _alert_escalation_loop() -> None:
    """Background loop that checks for alerts needing escalation."""
    while True:
        try:
            await asyncio.sleep(_escalation_interval_seconds())
            escalated = await poller_health.timed_pass(LOOP_ESCALATION, _claimed_escalation_pass)
            if escalated > 0:
                LOGGER.info("monitoring: escalation cycle - %d alerts escalated", escalated)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("alert escalation loop failure: %s", redact_value(str(exc)))
            await asyncio.sleep(60)


# ── SLA rollups and target evaluation ───────────────────────────────────────

# The summary value each SLA metric is compared on, and how it is printed.
_SLA_VALUE_KEYS = {
    "uptime": "uptime_pct",
    "latency": "avg_latency_ms",
    "jitter": "jitter_ms",
    "packet_loss": "avg_packet_loss_pct",
}
_SLA_METRIC_LABELS = {
    "uptime": ("Uptime", "%"),
    "latency": ("Latency", " ms"),
    "jitter": ("Jitter", " ms"),
    "packet_loss": ("Packet loss", "%"),
}
_SLA_WINDOW_DAYS_MAX = 365
# First SLA pass after startup: soon, so a restart does not push the rollups
# back by a whole interval, but after the first poll cycles have settled.
_SLA_STARTUP_DELAY_SECONDS = 120


def classify_sla_value(metric: str, value: float | None, target_value: float, warning_value: float) -> str:
    """``met`` / ``warn`` / ``breach`` (``no_data`` without a value). Uptime is
    higher-is-better; latency, jitter and packet loss are lower-is-better."""
    if value is None:
        return "no_data"
    if metric == "uptime":
        if value >= target_value:
            return "met"
        return "warn" if value >= warning_value else "breach"
    if value <= target_value:
        return "met"
    return "warn" if value <= warning_value else "breach"


def _sla_alert_message(target: dict, status: str, value: float, window_days: int) -> str:
    label, unit = _SLA_METRIC_LABELS.get(target["metric"], (target["metric"], ""))
    state_text = "breached" if status == "breach" else "at warning level"
    return (
        f"SLA target '{target['name']}' {state_text}: {label} {value:g}{unit} over the last "
        f"{window_days} days (target {target['target_value']:g}{unit}, "
        f"warning {target['warning_value']:g}{unit})"
    )


# Who resolved an SLA alert whose target is met again (host and topology targets).
SLA_MET_RESOLVED_BY = "auto-resolved (target met)"


def _sla_alert_key(target_id: int, host_id: int) -> str:
    """The dedup key of the SLA alert of one (target, host)."""
    return f"sla:{target_id}:{host_id}"


async def _raise_sla_alert(target: dict, host: dict, status: str, value: float, window_days: int) -> int:
    """Open (or bump) the SLA alert of one (target, host). Severity is
    ``warning`` for warn and ``critical`` for breach; an open warning alert
    that turns into a breach is escalated to critical, which sends its
    ``escalated`` notice (``db.escalate_alert``). An alert an operator
    acknowledged is held while the target stays missed (``hold_acknowledged``):
    the next passes count on it instead of opening a new alert each cycle,
    until ``met`` clears it."""
    severity = "critical" if status == "breach" else "warning"
    threshold = target["warning_value"] if status == "breach" else target["target_value"]
    alert_id = await db.create_monitoring_alert(
        host_id=host["host_id"],
        poll_id=None,
        alert_type="sla_breach",
        metric=f"sla_{target['metric']}",
        message=_sla_alert_message(target, status, value, window_days),
        severity=severity,
        value=value,
        threshold=threshold,
        dedup_key=_sla_alert_key(target["id"], host["host_id"]),
        hostname=host.get("hostname") or "",
        hold_acknowledged=True,
    )
    if severity == "critical":
        existing = await db.get_monitoring_alert(alert_id)
        if existing and existing.get("severity") == "warning":
            await db.escalate_alert(alert_id, "critical")
    return alert_id


def _sla_sample_count(metric: str, values: dict | None) -> int:
    if values is None:
        return 0
    if metric == "uptime":
        return int(values["total_polls"])
    if metric == "packet_loss":
        return int(values["packet_loss_samples"])
    return int(values["latency_samples"])


async def evaluate_sla_targets(now: datetime | None = None) -> dict:
    """Evaluate every enabled SLA target for every host it applies to, store
    the result (latest status + history of changes) and open an alert for
    each warn/breach that no active suppression covers. Targets of topology
    entities (with a ``provider``) are left to ``topology_sla``."""
    targets = [t for t in await db.get_sla_targets() if t.get("enabled") and not str(t.get("provider") or "").strip()]
    evaluated_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    suppressions = await db.get_active_alert_suppressions()
    metrics_by_window: dict[int, dict] = {}
    results: list[dict] = []
    alerts: list[tuple[dict, dict, str, float, int]] = []
    suppressed = 0
    for target in targets:
        metric = target.get("metric")
        if metric not in _SLA_VALUE_KEYS:
            continue
        window_days = max(1, min(_SLA_WINDOW_DAYS_MAX, int(target.get("window_days") or 30)))
        if window_days not in metrics_by_window:
            metrics_by_window[window_days] = await db.get_sla_host_metrics(window_days, now=now)
        window = metrics_by_window[window_days]
        hosts = await db.get_sla_target_hosts(host_id=target.get("host_id"), group_id=target.get("group_id"))
        for host in hosts:
            values = window["hosts"].get(int(host["host_id"]))
            value = values.get(_SLA_VALUE_KEYS[metric]) if values else None
            status = classify_sla_value(metric, value, float(target["target_value"]), float(target["warning_value"]))
            results.append(
                {
                    "target_id": target["id"],
                    "host_id": host["host_id"],
                    "metric": metric,
                    "value": value,
                    "target_value": target["target_value"],
                    "warning_value": target["warning_value"],
                    "status": status,
                    "sample_count": _sla_sample_count(metric, values),
                    "window_days": window_days,
                    "window_start": window["window_start"],
                    "window_end": window["window_end"],
                }
            )
            if status in ("warn", "breach") and value is not None:
                if _suppression_active_local(suppressions, host["host_id"], f"sla_{metric}", host.get("group_id")):
                    suppressed += 1
                    continue
                alerts.append((target, host, status, value, window_days))

    await db.record_sla_target_statuses(results, evaluated_at)

    alerts_raised = 0
    for target, host, status, value, window_days in alerts:
        try:
            await _raise_sla_alert(target, host, status, value, window_days)
            alerts_raised += 1
        except Exception as exc:
            LOGGER.warning(
                "sla: alert for target %s host %s failed: %s",
                target["id"],
                host["host_id"],
                redact_value(_exc_text(exc)),
            )

    # A host whose target is met again has its SLA alert resolved (no data
    # resolves nothing). The open keys are read once per pass.
    met_keys = {_sla_alert_key(r["target_id"], r["host_id"]) for r in results if r["status"] == "met"}
    if met_keys:
        open_sla_keys = set(await db.list_open_monitoring_alert_keys(None, alert_type="sla_breach", include_held=True))
        for key in sorted(met_keys & open_sla_keys):
            await db.resolve_monitoring_alerts(key, SLA_MET_RESOLVED_BY)

    counts = {"met": 0, "warn": 0, "breach": 0, "no_data": 0}
    for res in results:
        counts[res["status"]] += 1
    return {
        "targets": len(targets),
        "evaluated": len(results),
        **counts,
        "alerts": alerts_raised,
        "suppressed": suppressed,
        "evaluated_at": evaluated_at,
    }


async def run_sla_cycle(now: datetime | None = None) -> dict:
    """One SLA pass: roll up the completed hours and days, then evaluate the
    host targets and the targets of topology entities."""
    # Imported here: topology_sla imports this module.
    from netcontrol.routes.topology_sla import evaluate_topology_sla_targets

    rollups = await db.rollup_sla_metrics(now)
    evaluation = await evaluate_sla_targets(now)
    try:
        topology = await evaluate_topology_sla_targets(await db.get_sla_targets(), now)
    except Exception as exc:
        LOGGER.warning("sla: topology targets not evaluated: %s", redact_value(_exc_text(exc)))
        topology = {
            "targets": 0,
            "evaluated": 0,
            "met": 0,
            "warn": 0,
            "breach": 0,
            "no_data": 0,
            "alerts": 0,
            "resolved": 0,
        }
    LOGGER.info(
        "sla: rollup %d hourly / %d daily rows; %d evaluations (%d met, %d warn, %d breach, %d no data), %d alerts",
        rollups["hourly_rows"],
        rollups["daily_rows"],
        evaluation["evaluated"],
        evaluation["met"],
        evaluation["warn"],
        evaluation["breach"],
        evaluation["no_data"],
        evaluation["alerts"],
    )
    if topology["evaluated"]:
        LOGGER.info(
            "sla: %d topology evaluations (%d met, %d warn, %d breach, %d no data), %d alerts",
            topology["evaluated"],
            topology["met"],
            topology["warn"],
            topology["breach"],
            topology["no_data"],
            topology["alerts"],
        )
    return {"rollups": rollups, "evaluation": evaluation, "topology_evaluation": topology}


def _sla_interval_seconds() -> int:
    """Seconds between SLA passes (``sla_rollup_interval_seconds``)."""
    return int(
        state.MONITORING_CONFIG.get(
            "sla_rollup_interval_seconds", state.MONITORING_DEFAULTS["sla_rollup_interval_seconds"]
        )
    )


async def _claimed_sla_pass() -> dict | None:
    """An SLA pass (``run_sla_cycle``), run by one of the app servers that
    share the database per interval (``claim_scheduled_run``); None on the
    others. ``POST /api/sla/evaluate`` runs the pass without the claim."""
    if not await db.claim_scheduled_run(LOOP_SLA, schedule_wake.claim_gap(_sla_interval_seconds())):
        return None
    return await run_sla_cycle()


async def _sla_rollup_loop() -> None:
    """Background loop: SLA rollups + target evaluation every
    ``sla_rollup_interval_seconds`` while monitoring is enabled."""
    delay: float = _SLA_STARTUP_DELAY_SECONDS
    while True:
        try:
            await asyncio.sleep(delay)
            interval = _sla_interval_seconds()
            delay = interval + random.uniform(0, max(1.0, interval * 0.05))
            if state.MONITORING_CONFIG.get("enabled"):
                await poller_health.timed_pass(LOOP_SLA, _claimed_sla_pass)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("sla rollup loop failure: %s", redact_value(_exc_text(exc)))
            delay = 300


# ── Scope helpers ─────────────────────────────────────────────────────────────

_ALERT_NOT_FOUND = "Alert not found"
# The alert list's lifecycle state filter (``db.ALERT_STATE_FILTERS``; '' for any).
_ALERT_STATE_PATTERN = rf"^({'|'.join(db.ALERT_STATE_FILTERS)})?$"
_TARGET_NOT_FOUND = "Target not found"
# What the alert list's subject filter takes (``_alert_subject_filter``):
# the subject kinds of ``db.ALERT_SUBJECT_KINDS``, an access point, a certificate.
_ALERT_GROUP_BY_PATTERN = rf"^({'|'.join(db.ALERT_GROUP_BYS)})?$"
# Longer than any group key (an alert type, device type, source or id).
_ALERT_GROUP_KEY_MAX = 200
_ALERT_SUBJECT_PATTERN = rf"^({'|'.join((*db.ALERT_SUBJECT_KINDS, 'ap', 'certificate', 'source'))})?$"
# A checked or manual certificate's key (``scan:12``, ``manual:3``) or id;
# an OPNsense or BIG-IP one's (``opnsense:<org_ref>:<entity id>``, ``bigip:...``).
_CERT_ID_KEY_RE = re.compile(r"^(?:(?:scan|manual):)?(\d{1,18})$")
_CERT_TRACKED_KEY_RE = re.compile(r"^(opnsense|bigip):(-?\d{1,10}):(.+)$")
_ENTITY_NOT_FOUND = "No such tracked entity"
_MUTE_NOT_FOUND = "Mute not found"


async def _require_alert(request: Request, alert_id: int, *, write: bool = False) -> None:
    """For a scoped caller: 404 unless the alert exists and is readable
    (``_require_alert_row``), 403 on ``write`` unless writable. Nothing is
    read for an unrestricted caller."""
    if (await request_scope(request)).unrestricted:
        return
    await _require_alert_row(request, await db.get_monitoring_alert(alert_id), write=write)


async def _require_alert_row(request: Request, alert: dict | None, *, write: bool = False) -> None:
    """404 unless ``alert`` is readable to the caller: its host is, or for
    an alert about a service with no host, the service is (every member on
    a readable host; ``services.require_alert_service``). Any other alert
    with no host is for unrestricted callers only. 403 on ``write`` unless
    writable the same way."""
    if alert and alert.get("host_id") is None and alert.get("subject_kind") == "service":
        # Imported here: services imports this module.
        from netcontrol.routes.services import require_alert_service

        await require_alert_service(
            request, str(alert.get("subject_ref") or ""), not_found=_ALERT_NOT_FOUND, write=write
        )
        return
    await require_object_host(request, alert.get("host_id") if alert else None, write=write, not_found=_ALERT_NOT_FOUND)


async def require_rule_change(request: Request, row: dict | None, changes: dict, *, not_found: str) -> dict:
    """A change to a monitoring rule row (alert rule, suppression, SLA
    target, baseline rule): 404 ``not_found`` when unknown or unreadable,
    403 when not writable, and 403 when ``changes`` moves it to a host or
    group the caller cannot write."""
    row = await require_row(request, MONITORING_RULE.name, row, write=True, not_found=not_found)
    moved = {k: changes[k] for k in ("host_id", "group_id") if k in changes}
    if moved:
        await require_new_row(request, MONITORING_RULE.name, {**row, **moved})
    return row


async def _require_sla_target(request: Request, target_id: int, *, write: bool = False) -> dict:
    """The SLA target; a topology target (no host or group) is hidden from
    a scoped caller like the topology entities it applies to."""
    target = await db.get_sla_target(target_id)
    if target and str(target.get("provider") or "").strip() and (await request_scope(request)).restricted:
        target = None
    return await require_row(request, MONITORING_RULE.name, target, write=write, not_found=_TARGET_NOT_FOUND)


def _topology_key(row: dict) -> tuple[str, int, str, str]:
    return (
        str(row.get("provider") or ""),
        int(row.get("org_ref") or 0),
        str(row.get("entity_type") or ""),
        str(row.get("entity_id") or ""),
    )


async def _topology_keys(request: Request, *, write: bool = False) -> set[tuple[str, int, str, str]] | None:
    """``None`` for an unrestricted caller; else the keys of the tracked
    topology entities matched to an inventory host the caller may read
    (``write``: change). Entities with no inventory host are not in a
    scoped caller's scope."""
    hosts = await readable_host_ids(request, write=write)
    if hosts is None:
        return None
    rows = await db.list_topology_entity_states() if hosts else []
    return {_topology_key(r) for r in rows if r.get("host_id") is not None and int(r["host_id"]) in hosts}


async def _filter_topology_rows(request: Request, rows: list[dict]) -> list[dict]:
    keys = await _topology_keys(request)
    if keys is None:
        return rows
    return [r for r in rows if _topology_key(r) in keys]


# ── Monitoring Routes ─────────────────────────────────────────────────────────


@router.get("/api/monitoring/summary")
@scoped("list")
async def monitoring_summary(request: Request, group_id: int | None = Query(default=None)):
    return await db.get_monitoring_summary(group_id, **await group_filter(request))


def _annotate_poll_intervals(polls: list[dict]) -> None:
    """Give each latest-poll row its host's effective poll interval
    (``poll_interval_seconds``) and where it comes from
    (``poll_interval_source``: ``host``, ``group`` or ``global``)."""
    config = state.MONITORING_CONFIG
    global_interval = config.get("interval_seconds", state.MONITORING_DEFAULTS["interval_seconds"])
    floor = poll_schedule.floor_of(config)
    for poll in polls:
        poll["poll_interval_seconds"], poll["poll_interval_source"] = poll_schedule.effective_interval(
            poll.pop("host_poll_interval_seconds", None),
            poll.pop("group_poll_interval_seconds", None),
            global_interval,
            floor,
        )


@router.get("/api/monitoring/polls")
@scoped("list")
async def monitoring_polls(
    request: Request,
    group_id: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=10000),
    include_details: bool = Query(default=False),
    q: str = Query(default="", max_length=200),
    offset: int = Query(default=0, ge=0),
    with_total: bool = Query(default=False),
    all_hosts: bool = Query(default=False),
    monitored_by: str | None = Query(default=None, pattern=r"^(poll|remote|ping|source|off)$"),
    down: str | None = Query(default=None, pattern=r"^(if_down|vpn_down)$"),
    problems: bool = Query(default=False),
):
    # include_details appends the large per-poll blobs (if_details, vpn_details,
    # route_snapshot). Bound that path so a wide ?limit can't serialize thousands
    # of full blobs at once; the lean list view (default) keeps the full range.
    if include_details:
        limit = min(limit, 500)
    # ``q`` matches hostname or IP address. The bare array stays the default
    # answer (API clients read it); ``with_total`` wraps it with the number
    # of matching hosts, counted under the same scope and search.
    # ``all_hosts``: every inventory host once, also those never polled (a
    # ``source`` or ``off`` host); ``monitored_by`` keeps one kind
    # (netcontrol.monitoring_mode.MONITORED_BY); ``down`` the hosts whose
    # latest poll has a down interface (``if_down``) or VPN tunnel
    # (``vpn_down``). ``problems``: only the hosts whose health state is not
    # ``ok`` (netcontrol.host_health). Filter before paging so ``total``
    # counts the flagged hosts. Only the page needs poll columns, never
    # the detail blobs (``include_details`` is ignored).
    scope = await group_filter(request)
    filters = {"search": q, "all_hosts": all_hosts, "monitored_by": monitored_by, "down": down, **scope}
    polls, flagged_total = await _poll_page(
        request, scope, filters, group_id, limit, offset, problems=problems, include_details=include_details
    )
    if not with_total:
        return polls
    total = flagged_total if problems else await db.count_latest_monitoring_polls(group_id, **filters)
    return {"polls": polls, "total": total}


async def _flagged_hosts(request: Request, scope: dict, filters: dict, group_id: int | None) -> tuple[dict, dict]:
    """The hosts whose health state is not ok (by host id, in list order) and
    their health. Reads and scores every matching host, so callers that page
    through the result compute it once."""
    from netcontrol import host_health

    readable = await readable_host_ids(request)
    hosts = await db.get_latest_monitoring_polls(group_id, None, health_only=True, **filters)
    await annotate_host_reachability(hosts, scope)
    health = await host_health.health_for_hosts(hosts, readable, problems_only=True)
    flagged = {row["host_id"]: row for row in hosts if row["host_id"] in health}
    return flagged, health


async def _poll_page(
    request: Request,
    scope: dict,
    filters: dict,
    group_id: int | None,
    limit: int,
    offset: int,
    *,
    problems: bool,
    include_details: bool = False,
    flagged_state: tuple[dict, dict] | None = None,
) -> tuple[list[dict], int]:
    """One page of the latest poll per host, annotated as the Devices list
    shows it, and with ``problems`` the number of flagged hosts (every page).
    ``flagged_state`` (from ``_flagged_hosts``) spares a repeat export page
    from scoring every host again."""
    from netcontrol import host_health

    flagged: dict = {}
    if problems:
        flagged, health = flagged_state or await _flagged_hosts(request, scope, filters, group_id)
        page_ids = list(flagged)[offset : offset + limit]
        polls = await db.get_latest_monitoring_polls(group_id, limit, host_ids=page_ids, **filters) if page_ids else []
        for poll in polls:
            host_id = poll["host_id"]
            host = flagged[host_id]
            for key in ("reachability", "down_since", "unreachable_behind"):
                poll[key] = host[key]
            poll["health"] = host_health.summary(health[host_id])
    else:
        readable = await readable_host_ids(request)
        polls = await db.get_latest_monitoring_polls(group_id, limit, include_details, offset=offset, **filters)
        # Down / unreachable behind (the host_down and host_unreachable alerts).
        await annotate_host_reachability(polls, scope)
        # The state, top reason and open alert count of each host
        # (netcontrol.host_health): a fixed number of reads for the whole page.
        await host_health.annotate_rows(polls, readable)
    _annotate_poll_intervals(polls)
    # The remote poller of each host it polls, and whether it checks in.
    await remote_pollers.annotate_polls(polls)
    # The monitoring mode of each host, and a source host's entity state.
    await monitored_hosts.annotate_polls(polls)
    return polls, len(flagged)


@router.get("/api/monitoring/polls/host-ids")
@scoped("list")
async def monitoring_poll_host_ids(
    request: Request,
    q: str = Query(default="", max_length=200),
    monitored_by: str | None = Query(default=None, pattern=r"^(poll|remote|ping|source|off)$"),
    down: str | None = Query(default=None, pattern=r"^(if_down|vpn_down)$"),
    problems: bool = Query(default=False),
):
    """The host ids of the Devices list with these filters, every page: what
    "all matching" selects there."""
    scope = await group_filter(request)
    filters = {"search": q, "all_hosts": True, "monitored_by": monitored_by, "down": down, **scope}
    if problems:
        flagged, _health = await _flagged_hosts(request, scope, filters, None)
        return {"host_ids": list(flagged)}
    hosts = await db.get_latest_monitoring_polls(None, None, health_only=True, **filters)
    return {"host_ids": [host["host_id"] for host in hosts]}


# The Devices list as a CSV: one column per thing the list shows.
_POLL_CSV_COLUMNS = (
    "Hostname",
    "IP address",
    "Device type",
    "Monitored by",
    "Health",
    "Top reason",
    "Open alerts",
    "Poll status",
    "CPU %",
    "Memory %",
    "Interfaces up",
    "Interfaces down",
    "Interfaces admin down",
    "VPN tunnels up",
    "VPN tunnels down",
    "Routes",
    "Uptime seconds",
    "Last polled",
    "Reachability",
    "Down since",
)
_POLL_EXPORT_PAGE = 500


def _poll_csv_row(poll: dict) -> list[Any]:
    health = poll.get("health") or {}
    reason = health.get("top_reason") or {}
    reason_text = reason.get("message") or reason.get("metric") or reason.get("kind") or ""
    cells = [
        poll.get("hostname"),
        poll.get("ip_address"),
        poll.get("device_type"),
        poll.get("monitored_by"),
        health.get("state"),
        reason_text,
        health.get("alerts_open"),
        poll.get("poll_status"),
        poll.get("cpu_percent"),
        poll.get("memory_percent"),
        poll.get("if_up_count"),
        poll.get("if_down_count"),
        poll.get("if_admin_down"),
        poll.get("vpn_tunnels_up"),
        poll.get("vpn_tunnels_down"),
        poll.get("route_count"),
        poll.get("uptime_seconds"),
        poll.get("polled_at"),
        poll.get("reachability"),
        poll.get("down_since"),
    ]
    return cells


def _poll_csv_text(polls: list[dict]) -> str:
    return csv_document(_POLL_CSV_COLUMNS, (_poll_csv_row(poll) for poll in polls))


@router.get("/api/monitoring/polls/export")
@scoped("list")
async def monitoring_polls_export(
    request: Request,
    group_id: int | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    all_hosts: bool = Query(default=False),
    monitored_by: str | None = Query(default=None, pattern=r"^(poll|remote|ping|source|off)$"),
    down: str | None = Query(default=None, pattern=r"^(if_down|vpn_down)$"),
    problems: bool = Query(default=False),
):
    """The Devices list as a CSV file: every host the caller may read that
    matches the same search and filters as ``GET /api/monitoring/polls``,
    all pages, in the list's order, with the columns the list shows."""
    scope = await group_filter(request)
    filters = {"search": q, "all_hosts": all_hosts, "monitored_by": monitored_by, "down": down, **scope}
    rows: list[dict] = []
    # Score the hosts once; each page then only fetches its own rows.
    flagged_state = await _flagged_hosts(request, scope, filters, group_id) if problems else None
    while True:
        page, _total = await _poll_page(
            request,
            scope,
            filters,
            group_id,
            _POLL_EXPORT_PAGE,
            len(rows),
            problems=problems,
            flagged_state=flagged_state,
        )
        rows.extend(page)
        if len(page) < _POLL_EXPORT_PAGE:
            break
    csv_text = await asyncio.to_thread(_poll_csv_text, rows)
    return StreamingResponse(
        io.StringIO(csv_text),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=devices.csv"},
    )


@router.get("/api/monitoring/polls/{host_id}/history")
@scoped("host")
async def monitoring_poll_history(
    request: Request,
    host_id: int,
    limit: int = Query(default=100, ge=1, le=10000),
    include_details: bool = Query(default=False),
):
    # Same blob gating as /api/monitoring/polls: history tables only need the
    # lean columns; the device-detail page opts in for the latest poll's blobs.
    if include_details:
        limit = min(limit, 500)
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    return await db.get_monitoring_poll_history(host_id, limit, include_details)


@router.get("/api/monitoring/hosts/{host_id}/alert-marks")
@scoped("host")
async def monitoring_host_alert_marks(
    request: Request,
    host_id: int,
    start: str | None = Query(default=None, max_length=64),
    end: str | None = Query(default=None, max_length=64),
):
    """The alerts of one host raised or cleared from ``start`` to ``end``
    (ISO 8601; both kept; no offset: UTC; 400 for anything else), for the
    marks on the device charts. Other hosts' alerts never appear."""
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    since, until = time_window(start, end)
    return {"alerts": await db.get_host_alert_marks(host_id, since, until)}


@router.get("/api/monitoring/alerts")
@scoped("list")
async def monitoring_alerts(
    request: Request,
    host_id: int | None = Query(default=None),
    acknowledged: bool | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=10000),
    q: str = Query(default="", max_length=200),
    metric: str | None = Query(default=None, max_length=200),
    source: str = Query(default="", max_length=32, pattern=r"^[a-z0-9_-]*$"),
    offset: int = Query(default=0, ge=0),
    with_total: bool = Query(default=False),
    rule_id: int | None = Query(default=None, ge=1),
    state: str = Query(default="", pattern=_ALERT_STATE_PATTERN),
    owner: str | None = Query(default=None, max_length=150),
    unowned: bool = Query(default=False),
    subject_kind: str = Query(default="", pattern=_ALERT_SUBJECT_PATTERN),
    subject_ref: str = Query(default="", max_length=db.SUBJECT_REF_MAX),
    group_by: str = Query(default="", pattern=_ALERT_GROUP_BY_PATTERN),
    group_key: str = Query(default="", max_length=_ALERT_GROUP_KEY_MAX),
):
    # ``group_by`` with ``group_key`` keeps the alerts of one group of
    # ``GET /api/monitoring/alerts/groups`` (``_alert_group_filter``).
    # ``subject_kind`` with ``subject_ref`` keeps the alerts about that one
    # thing, exactly (``_alert_subject_filter``), never by its name;
    # ``q`` matches hostname, message or metric; ``source`` keeps the alerts
    # an integration raised (meraki, cato, aws, azure, topology); ``rule_id``
    # those one alert rule raised; ``state`` those open, acknowledged,
    # resolved or unresolved (open or acknowledged); ``owner`` those that
    # user owns ('' or ``unowned``: nobody); with_total wraps the page with the number of
    # matching alerts (same scope and filters).
    scope = await group_filter(request)
    if unowned:
        owner = ""
    subject = await _alert_subject_filter(subject_kind, subject_ref)
    group = _alert_group_filter(group_by, group_key)
    alerts = await db.get_monitoring_alerts(
        host_id,
        acknowledged,
        severity,
        limit,
        search=q,
        metric=metric,
        source=source,
        offset=offset,
        rule_id=rule_id,
        state=state,
        owner=owner,
        **subject,
        **group,
        **scope,
    )
    _annotate_alert_rows(alerts)
    if not with_total:
        return alerts
    total = await db.count_monitoring_alerts(
        host_id,
        acknowledged,
        severity,
        search=q,
        metric=metric,
        source=source,
        rule_id=rule_id,
        state=state,
        owner=owner,
        **subject,
        **group,
        **scope,
    )
    return {"alerts": alerts, "total": total}


# The alert list as a CSV: one column per thing the list shows.
_ALERT_CSV_COLUMNS = (
    "Alert ID",
    "Created",
    "Last seen",
    "Severity",
    "State",
    "Hostname",
    "IP address",
    "About",
    "Alert type",
    "Metric",
    "Message",
    "Value",
    "Threshold",
    "Times seen",
    "Owner",
    "Rule",
    "Acknowledged by",
    "Acknowledged at",
    "Resolved by",
    "Resolved at",
)
_ALERT_EXPORT_PAGE = 1000
# The newest alerts one export holds, as the event export does.
ALERT_EXPORT_MAX_ROWS = 50_000


def _alert_csv_row(alert: dict) -> list[Any]:
    return [
        alert.get("id"),
        alert.get("created_at"),
        alert.get("last_seen_at"),
        alert.get("severity"),
        alert.get("state"),
        alert.get("hostname"),
        alert.get("ip_address"),
        alert.get("subject_name"),
        alert.get("alert_type"),
        alert.get("metric"),
        alert.get("message"),
        alert.get("value"),
        alert.get("threshold"),
        alert.get("occurrence_count"),
        alert.get("owner"),
        alert.get("rule_name"),
        alert.get("acknowledged_by"),
        alert.get("acknowledged_at"),
        alert.get("resolved_by"),
        alert.get("resolved_at"),
    ]


@router.get("/api/monitoring/alerts/export")
@scoped("list")
async def monitoring_alerts_export(
    request: Request,
    host_id: int | None = Query(default=None),
    acknowledged: bool | None = Query(default=None),
    severity: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    metric: str | None = Query(default=None, max_length=200),
    source: str = Query(default="", max_length=32, pattern=r"^[a-z0-9_-]*$"),
    rule_id: int | None = Query(default=None, ge=1),
    state: str = Query(default="", pattern=_ALERT_STATE_PATTERN),
    owner: str | None = Query(default=None, max_length=150),
    unowned: bool = Query(default=False),
    subject_kind: str = Query(default="", pattern=_ALERT_SUBJECT_PATTERN),
    subject_ref: str = Query(default="", max_length=db.SUBJECT_REF_MAX),
    group_by: str = Query(default="", pattern=_ALERT_GROUP_BY_PATTERN),
    group_key: str = Query(default="", max_length=_ALERT_GROUP_KEY_MAX),
):
    """The alert list as a CSV file: every alert the caller may read that
    matches the same filters as ``GET /api/monitoring/alerts``, all pages,
    newest first, at most ``ALERT_EXPORT_MAX_ROWS`` (the newest), with the
    columns the list shows."""
    scope = await group_filter(request)
    if unowned:
        owner = ""
    subject = await _alert_subject_filter(subject_kind, subject_ref)
    group = _alert_group_filter(group_by, group_key)
    # The window is fixed by the newest id on the first page, so an alert
    # raised during the export does not shift the later pages and repeat a
    # row; each page becomes CSV cells at once, so only cells are kept.
    cells: list[list[Any]] = []
    max_id: int | None = None
    while len(cells) < ALERT_EXPORT_MAX_ROWS:
        size = min(_ALERT_EXPORT_PAGE, ALERT_EXPORT_MAX_ROWS - len(cells))
        page = await db.get_monitoring_alerts(
            host_id,
            acknowledged,
            severity,
            size,
            search=q,
            metric=metric,
            source=source,
            offset=len(cells),
            max_id=max_id,
            rule_id=rule_id,
            state=state,
            owner=owner,
            **subject,
            **group,
            **scope,
        )
        if max_id is None and page:
            max_id = max(int(a["id"]) for a in page)
        cells.extend(_alert_csv_row(a) for a in page)
        if len(page) < size:
            break
    csv_text = await asyncio.to_thread(csv_document, _ALERT_CSV_COLUMNS, cells)
    return StreamingResponse(
        io.StringIO(csv_text),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=alerts.csv"},
    )


def _alert_group_filter(group_by: str, group_key: str) -> dict[str, str]:
    """The alert list filter of one group of the grouped view, as
    ``db.get_monitoring_alerts`` keywords. One half without the other is
    refused, so an action on every matching alert cannot widen to all."""
    if bool(group_by) != bool(group_key):
        raise HTTPException(status_code=400, detail="group_by and group_key are used together")
    return {"group_by": group_by, "group_key": group_key} if group_by else {}


async def _alert_subject_filter(kind: str, ref: str) -> dict[str, Any]:
    """The alert list filter of one subject, as ``db.get_monitoring_alerts``
    keywords: a probe, path test, service, feed entry or integration entity
    by its subject (``subject_kind``, ``subject_ref``); an access point
    (``ap``, its id) by its alerts' keys (``wireless_health.ap_alert_keys``);
    a certificate (``certificate``, its key or id) by its alerts' key
    (``tlscert:<id>``), an OPNsense or BIG-IP one as the entity it is; a source
    (``source``, ``<provider>:<org_ref>``: the availability alerts of
    everything it reports, a down summary's link). A subject that
    is not found matches nothing. The object scope of the list still
    applies; the lookup itself returns nothing to the caller."""
    if not kind:
        return {}
    ref = ref.strip()
    if not ref:
        raise HTTPException(status_code=400, detail="subject_ref is required with subject_kind")
    if kind == "ap":
        row = await db.get_wireless_ap(int(ref)) if ref.isdigit() and len(ref) <= 18 else None
        return {"dedup_keys": wireless_health.ap_alert_keys(row) if row else []}
    if kind == "certificate":
        if found := _CERT_ID_KEY_RE.match(ref):
            return {"dedup_key": cert_inventory.alert_key_prefix(int(found.group(1)))}
        if found := _CERT_TRACKED_KEY_RE.match(ref):
            provider, org, entity = found.groups()
            return {"subject_kind": "entity", "subject_ref": f"{provider}:{org}:certificate:{entity}"}
        return {"dedup_keys": []}
    if kind == "source":
        # No regular expression: CodeQL flags one run on the caller's value.
        provider, _, org = ref.partition(":")
        if provider.isascii() and provider.isalpha() and provider.islower() and org.isdecimal():
            return {"dedup_key": f"topo:{ref}"}
        return {"dedup_keys": []}
    return {"subject_kind": kind, "subject_ref": ref}


def _annotate_alert_rows(alerts: list[dict]) -> None:
    """Add to each alert row of a list the facts of its reason line
    (``reason``, ``netcontrol.host_health``) and its "what to check" entry
    by key (``guidance_key``, ``GET /api/monitoring/alert-guidance``)."""
    from netcontrol import host_health

    for alert in alerts:
        alert["reason"] = host_health.alert_reason(alert)
        alert["guidance_key"] = alert_guidance.guidance_key(alert.get("alert_type") or "", alert.get("metric") or "")


_INCIDENT_NOT_FOUND = "Incident not found"
# The most alerts the incident page lists.
_INCIDENT_ALERTS_MAX = 1000


@router.get("/api/monitoring/alerts/groups")
@scoped("list")
async def monitoring_alert_groups(
    request: Request,
    group_by: str = Query(pattern=rf"^({'|'.join(db.ALERT_GROUP_BYS)})$"),
    host_id: int | None = Query(default=None),
    acknowledged: bool | None = Query(default=None),
    severity: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    metric: str | None = Query(default=None, max_length=200),
    source: str = Query(default="", max_length=32, pattern=r"^[a-z0-9_-]*$"),
    rule_id: int | None = Query(default=None, ge=1),
    state: str = Query(default="", pattern=_ALERT_STATE_PATTERN),
    owner: str | None = Query(default=None, max_length=150),
    unowned: bool = Query(default=False),
    subject_kind: str = Query(default="", pattern=_ALERT_SUBJECT_PATTERN),
    subject_ref: str = Query(default="", max_length=db.SUBJECT_REF_MAX),
):
    """The alerts ``GET /api/monitoring/alerts`` would list with the same
    filters, all pages, grouped by alert type, source, site, device type or
    device, the largest group first: ``{"groups": [{key, name, total,
    critical, warning, info, oldest}], "total": <alerts>}``. The object scope
    of the list applies. A group's ``key`` is the list's ``group_key``."""
    scope = await group_filter(request)
    if unowned:
        owner = ""
    subject = await _alert_subject_filter(subject_kind, subject_ref)
    groups = await db.group_monitoring_alerts(
        group_by,
        host_id=host_id,
        acknowledged=acknowledged,
        severity=severity,
        search=q,
        metric=metric,
        source=source,
        rule_id=rule_id,
        state=state,
        owner=owner,
        **subject,
        **scope,
    )
    return {"groups": groups, "total": sum(g["total"] for g in groups)}


def _alert_entity(row: dict, entities: dict[str, dict]) -> dict | None:
    """The tracked integration entity an alert (a ``db.list_alert_subjects``
    row) is about, out of ``entities`` by their key: its subject, a vendor
    feed entry's entity, or the entity of its ``topo:<key>[:…]`` dedup key."""
    if row.get("subject_kind") == "entity":
        if found := entities.get(str(row.get("subject_ref") or "")):
            return found
    if row.get("entity_id"):
        provider = str(row.get("subject_ref") or "").split(":", 1)[0]
        key = topology_tracking.entity_subject_ref({**row, "provider": provider})
        if found := entities.get(key):
            return found
    dedup = str(row.get("dedup_key") or "")
    if not dedup.startswith("topo:"):
        return None
    key = dedup[len("topo:") :]
    # The entity id may hold colons, so parts are cut from the end.
    while key and key not in entities:
        key = key.rpartition(":")[0]
    return entities.get(key)


@router.get("/api/monitoring/alerts/stop-targets")
@scoped("list")
async def monitoring_alert_stop_targets(
    request: Request,
    alert_id: int | None = Query(default=None, ge=1),
    host_id: int | None = Query(default=None),
    acknowledged: bool | None = Query(default=None),
    severity: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    metric: str | None = Query(default=None, max_length=200),
    source: str = Query(default="", max_length=32, pattern=r"^[a-z0-9_-]*$"),
    rule_id: int | None = Query(default=None, ge=1),
    state: str = Query(default="", pattern=_ALERT_STATE_PATTERN),
    owner: str | None = Query(default=None, max_length=150),
    unowned: bool = Query(default=False),
    subject_kind: str = Query(default="", pattern=_ALERT_SUBJECT_PATTERN),
    subject_ref: str = Query(default="", max_length=db.SUBJECT_REF_MAX),
    group_by: str = Query(default="", pattern=_ALERT_GROUP_BY_PATTERN),
    group_key: str = Query(default="", max_length=_ALERT_GROUP_KEY_MAX),
):
    """What "Stop monitoring" covers for one alert (``alert_id``) or for the
    alerts the list's filters match: ``{"host_ids": [...], "entities":
    [{provider, org_ref, entity_type, name, site, raw_status}]}``, the
    inventory devices the alerts are on, and the tracked integration
    entities of the alerts with no device. A caller limited to some
    inventory groups gets no entities (rules reach beyond groups)."""
    if alert_id is not None:
        alert = await db.get_monitoring_alert(alert_id)
        if not alert:
            raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
        await _require_alert_row(request, alert)
        rows = await db.list_alert_subjects(alert_id=alert_id)
    else:
        rows = await db.list_alert_subjects(
            host_id=host_id,
            acknowledged=acknowledged,
            severity=severity,
            search=q,
            metric=metric,
            source=source,
            rule_id=rule_id,
            state=state,
            owner="" if unowned else owner,
            **await _alert_subject_filter(subject_kind, subject_ref),
            **_alert_group_filter(group_by, group_key),
            **await group_filter(request),
        )
    host_ids = sorted({int(r["host_id"]) for r in rows if r.get("host_id") is not None})
    others = [r for r in rows if r.get("host_id") is None]
    found: dict[str, dict] = {}
    if others and not (await request_scope(request)).restricted:
        entities = {topology_tracking.entity_subject_ref(e): e for e in await db.list_topology_entity_states()}
        for row in others:
            if entity := _alert_entity(row, entities):
                found[topology_tracking.entity_subject_ref(entity)] = entity
    fields = ("provider", "org_ref", "entity_type", "name", "site", "raw_status")
    return {
        "host_ids": host_ids,
        "entities": [{k: entity.get(k) for k in fields} for _, entity in sorted(found.items())],
    }


@router.get("/api/monitoring/incidents")
@scoped("list")
async def monitoring_incidents(
    request: Request,
    state: str = Query(default="", pattern=r"^(open|resolved)?$"),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Incidents (``netcontrol.incidents``: the alerts of one event grouped
    by root cause, site and time window), newest first, one page:
    ``{"incidents": [...], "total": <matching>, "open": <open incidents>,
    "all": <incidents of every state>}``.
    ``state`` keeps the open or the resolved ones. A scoped caller sees an
    incident when it may read one of its alerts' hosts, and its counts of
    those alerts only."""
    scope = await group_filter(request)
    rows = await db.list_incidents(state, limit=limit, offset=offset, **scope)
    total = await db.count_incidents(state, **scope)
    open_count = total if state == "open" else await db.count_incidents("open", **scope)
    every = total if not state else await db.count_incidents("", **scope)
    return {"incidents": rows, "total": total, "open": open_count, "all": every}


@router.get("/api/monitoring/incidents/{incident_id}")
@scoped("incident")
async def monitoring_incident_detail(incident_id: int, request: Request):
    """One incident with its alerts, newest first (those the caller may
    read, at most ``_INCIDENT_ALERTS_MAX``): the incident page. An incident
    none of whose alerts the caller may read is a 404, as an unknown one.
    ``root_ip_address`` is the root cause device's address (where the page's
    path trace starts), '' when there is none or the caller may not read it."""
    scope = await group_filter(request)
    incident = await db.get_incident(incident_id, **scope)
    if not incident:
        raise HTTPException(status_code=404, detail=_INCIDENT_NOT_FOUND)
    alerts = await db.get_monitoring_alerts(limit=_INCIDENT_ALERTS_MAX, incident_id=incident_id, **scope)
    _annotate_alert_rows(alerts)
    root_id = incident.get("root_host_id")
    readable = await readable_host_ids(request)
    root = None
    if root_id is not None and (readable is None or root_id in readable):
        root = await db.get_host(root_id)
    incident["root_ip_address"] = (root or {}).get("ip_address") or ""
    return {"incident": incident, "alerts": alerts}


@router.get("/api/monitoring/alert-guidance")
@scope_exempt("a fixed catalog of what each alert type means; no host or inventory group data")
async def monitoring_alert_guidance():
    """What each alert type and built-in rule means, its likely causes and
    what to check next (``netcontrol.alert_guidance``), by the key each
    alert of ``GET /api/monitoring/alerts`` carries (``guidance_key``)."""
    return {"entries": alert_guidance.catalog()}


@router.get("/api/monitoring/alert-counts/by-rule")
@scoped("list")
async def monitoring_open_alerts_by_rule(request: Request):
    """The unacknowledged alerts each rule raised, for Configure > Rules:
    ``{by_rule: {<alert rule id>: n}, by_metric: {<metric>: n}}`` (the
    syslog and trap rules' alerts by their metric). The object scope of the
    alert list applies."""
    return await db.count_open_alerts_by_rule(**await group_filter(request))


class AlertAckBody(BaseModel):
    """An acknowledgement: ``expires_minutes`` > 0 makes it run out after
    that long (the alert opens again); ``note`` is kept on the alert."""

    expires_minutes: int | None = Field(default=None, ge=0, le=db.MAX_ACK_EXPIRY_MINUTES)
    note: str = Field(default="", max_length=db.MAX_ALERT_NOTE_LENGTH)


class AlertResolveBody(BaseModel):
    """An operator's resolve; ``note`` is kept on the alert."""

    note: str = Field(default="", max_length=db.MAX_ALERT_NOTE_LENGTH)


class AlertOwnerBody(BaseModel):
    """The alert's owner: a username, or '' for none."""

    owner: str = Field(default="", max_length=150)


class AlertNoteBody(BaseModel):
    """A note an operator keeps on an alert."""

    body: str = Field(min_length=1, max_length=db.MAX_ALERT_NOTE_LENGTH)


async def _writable_alert(request: Request, alert_id: int) -> dict:
    """The alert, when it exists and the caller may change it: 404 (unknown
    or unreadable), 403 (readable only)."""
    alert = await db.get_monitoring_alert(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
    await _require_alert_row(request, alert, write=True)
    return alert


async def _keep_note(alert_id: int, user: str, note: str) -> None:
    if note.strip():
        await db.add_alert_note(alert_id, user, note.strip())


@router.post("/api/monitoring/alerts/{alert_id}/acknowledge")
@scoped("alert")
async def acknowledge_alert(alert_id: int, request: Request, body: AlertAckBody | None = None):
    """Acknowledge an open (or acknowledged) alert; a resolved one stays
    resolved (``acknowledged`` false). With ``expires_minutes`` the
    acknowledgement runs out and the alert opens again."""
    body = body or AlertAckBody()
    await _require_alert(request, alert_id, write=True)
    user = _session_user(request)
    done = await db.acknowledge_monitoring_alert(alert_id, user, expires_minutes=body.expires_minutes)
    if done:
        await _keep_note(alert_id, user, body.note)
    await _audit(
        "monitoring",
        "alert.acknowledged",
        user=user,
        detail=f"alert_id={alert_id} expires_minutes={body.expires_minutes or 0}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "acknowledged": done}


@router.post("/api/monitoring/alerts/{alert_id}/resolve")
@scoped("alert")
async def resolve_alert(alert_id: int, request: Request, body: AlertResolveBody | None = None):
    """An operator resolves an open or acknowledged alert: the next
    occurrence of its condition is a new alert. No recovery notice."""
    body = body or AlertResolveBody()
    await _writable_alert(request, alert_id)
    user = _session_user(request)
    count = await db.resolve_alerts_by_operator([alert_id], user)
    if count:
        await _keep_note(alert_id, user, body.note)
    await _audit(
        "monitoring", "alert.resolved", user=user, detail=f"alert_id={alert_id}", correlation_id=_corr_id(request)
    )
    return {"ok": True, "resolved": bool(count)}


@router.put("/api/monitoring/alerts/{alert_id}/owner")
@scoped("alert")
async def set_alert_owner_endpoint(alert_id: int, body: AlertOwnerBody, request: Request):
    """Make a user (by username; '' for none) the alert's owner."""
    await _writable_alert(request, alert_id)
    owner = body.owner.strip()
    if owner and not await db.get_user_by_username(owner):
        raise HTTPException(status_code=400, detail="owner must be the username of a Plexus user")
    await db.set_alert_owner(alert_id, owner)
    user = _session_user(request)
    await _audit(
        "monitoring",
        "alert.owner_set",
        user=user,
        detail=f"alert_id={alert_id} owner={owner or '-'}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "owner": owner}


@router.get("/api/monitoring/alerts/{alert_id}/notes")
@scoped("alert")
async def list_alert_notes_endpoint(alert_id: int, request: Request):
    """The notes kept on an alert, oldest first."""
    alert = await db.get_monitoring_alert(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
    await _require_alert_row(request, alert)
    return await db.list_alert_notes(alert_id)


@router.post("/api/monitoring/alerts/{alert_id}/notes")
@scoped("alert")
async def add_alert_note_endpoint(alert_id: int, body: AlertNoteBody, request: Request):
    """Keep a note on an alert, under the caller's name."""
    await _writable_alert(request, alert_id)
    text = body.body.strip()
    if not text:
        raise HTTPException(status_code=400, detail="note must not be empty")
    user = _session_user(request)
    note = await db.add_alert_note(alert_id, user, text)
    if note is None:
        raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
    await _audit(
        "monitoring", "alert.note_added", user=user, detail=f"alert_id={alert_id}", correlation_id=_corr_id(request)
    )
    return note


# The fields of the rule that raised an alert the alert detail page shows.
_ALERT_RULE_FIELDS = (
    "id",
    "name",
    "metric",
    "rule_type",
    "operator",
    "value",
    "severity",
    "critical_value",
    "reset_value",
    "duration_minutes",
    "conditions",
)


async def _alert_rule_summary(request: Request, rule_id: Any) -> dict | None:
    """The rule that raised an alert, when it still exists and the caller
    may read it (the check of ``get_alert_rule_endpoint``); else None."""
    if not rule_id:
        return None
    rule = await db.get_alert_rule(int(rule_id))
    if rule is None or not await can_access(request, MONITORING_RULE.name, rule):
        return None
    return {key: rule.get(key) for key in _ALERT_RULE_FIELDS}


def _alert_interface_name(alert: dict) -> str | None:
    """The interface a per-interface alert of ``alert``'s own host is about
    (``interface_rules.interface_of_alert``), else None."""
    port = interface_rules.interface_of_alert(str(alert.get("dedup_key") or ""))
    if port is None or alert.get("host_id") is None or port[0] != int(alert["host_id"]):
        return None
    return port[1]


async def _alert_interface_index(alert: dict, if_name: str | None) -> int | None:
    """The SNMP index of the interface ``if_name`` of ``alert``'s host, from
    its last poll (``interface_stats``); None with no name or no such row
    (the interface is gone or renamed)."""
    if if_name is None or alert.get("host_id") is None:
        return None
    for row in await db.get_interface_stats_for_host(int(alert["host_id"])):
        if row.get("if_name") == if_name:
            return int(row["if_index"])
    return None


@router.get("/api/monitoring/alerts/{alert_id}")
@scoped("alert")
async def get_alert_detail(alert_id: int, request: Request):
    """One alert with its host (``monitored_hosts.host_context``), the
    rule that raised it (None when it has none or the caller cannot read
    it) and the notices its notification channels were sent
    (``notifications``, oldest first; a delivery ``error`` for admins
    only), operators' notes (``notes``, oldest first), the escalation policy steps it reached (``escalation_steps``,
    oldest first; ``netcontrol.escalation_policies``) and what to check
    (``guidance``, ``netcontrol.alert_guidance``), the incident it is
    grouped into (``incident``, ``netcontrol.incidents``; None) and the
    interface a per-interface alert is about (``interface``, its name from
    the dedup key; None for any other) and, for a Meraki topology
    availability alert, the Meraki alerts that explain it
    (``vendor_evidence``; None for any other), or the stored Meraki alert a Meraki vendor alert was raised for (also ``vendor_evidence``): the alert detail page. An alert of
    a host the caller cannot read is a 404, as an unknown one."""
    alert = await db.get_monitoring_alert(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
    await _require_alert_row(request, alert)
    host_id = alert.get("host_id")
    if_name = _alert_interface_name(alert)
    from netcontrol.routes.fix_rules import fix_outcomes, pending_fixes

    fixes = await pending_fixes(request, alert_id=alert_id) if host_id is not None and alert.get("state") == "open" else []
    outcomes = await fix_outcomes(request, alert_id=alert_id) if host_id is not None and not fixes else []
    notifications = await db.list_alert_notifications(alert_id)
    if not await caller_is_admin(request):
        # A failed delivery's error names the channel's endpoint, which only
        # admins read (the notification channel routes are admin-only).
        for notice in notifications:
            notice["error"] = ""
    return {
        "alert": alert,
        **({"fix_proposal": fixes[0]} if fixes else {}),
        **({"fix_outcome": outcomes[0]} if outcomes else {}),
        "host": await monitored_hosts.host_context(int(host_id)) if host_id is not None else None,
        "rule": await _alert_rule_summary(request, alert.get("rule_id")),
        "notifications": notifications,
        "escalation_steps": await db.list_alert_escalation_steps(alert_id),
        "notes": await db.list_alert_notes(alert_id),
        "guidance": alert_guidance.alert_guidance(alert),
        "interface": if_name,
        "interface_index": await _alert_interface_index(alert, if_name),
        # What Meraki reported while a Meraki topology availability alert was
        # open (netcontrol.routes.meraki_incident_evidence), or None.
        "vendor_evidence": await meraki_incident_evidence.alert_evidence(alert, await readable_host_ids(request))
        or await meraki_incident_evidence.vendor_alert_evidence(alert, await readable_host_ids(request)),
        # What Azure reported of a failed Azure Backup job, or None.
        "backup_failure": await azure_backup_evidence.alert_evidence(alert, await readable_host_ids(request)),
        # The incident it is grouped into (netcontrol.incidents), or None.
        "incident": (
            await db.get_incident(int(alert["incident_id"]), **await group_filter(request))
            if alert.get("incident_id") is not None
            else None
        ),
    }


@router.get("/api/monitoring/alerts/{alert_id}/correlation")
@scoped("alert")
async def get_alert_correlation(alert_id: int, request: Request):
    """Return deployments and drift events correlated to an alert."""
    alert = await db.get_monitoring_alert(alert_id)
    if not alert:
        raise HTTPException(status_code=404, detail=_ALERT_NOT_FOUND)
    await _require_alert_row(request, alert)

    alert_time = alert.get("created_at", "")
    host_id = alert.get("host_id")
    window_start = (datetime.fromisoformat(alert_time) - timedelta(minutes=30)).isoformat() if alert_time else None

    related_deployments = (
        await db.get_deployments_for_host_in_range(host_id, window_start, alert_time)
        if host_id and window_start
        else []
    )
    related_drift = await mask_config_rows(
        request,
        (
            await db.get_config_drift_events_in_range([host_id], window_start, alert_time)
            if host_id and window_start
            else []
        ),
        "diff_text",
        keep_lines=True,
    )

    # A dead device's host down alert and its neighbors' alerts about it.
    related = await neighbor_alerts.correlate(alert, await readable_host_ids(request))
    return {
        "alert": alert,
        "related_deployments": related_deployments,
        "related_drift_events": related_drift,
        "down_host_alerts": related["down_host_alerts"],
        "neighbor_alerts": related["neighbor_alerts"],
    }


@router.get("/api/monitoring/routes/{host_id}")
@scoped("host")
async def monitoring_route_snapshots(request: Request, host_id: int, limit: int = Query(default=50, ge=1, le=10000)):
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    return await db.get_route_snapshots(host_id, limit)


@router.get("/api/monitoring/hosts/{host_id}/health")
@scoped("host")
async def monitoring_host_health(request: Request, host_id: int):
    """What state the host is in and why (``netcontrol.host_health``): its
    state, every open reason worst first, its open alert counts, the
    suppressions and maintenance windows that cover it. A host the caller
    cannot read is a 404, as an unknown one."""
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    host = await db.get_host(host_id)
    if not host:
        raise HTTPException(status_code=404, detail=HOST_NOT_FOUND)
    from netcontrol import host_health

    return await host_health.host_health(host, await group_filter(request), await readable_host_ids(request))


@router.get("/api/monitoring/hosts/{host_id}/health-history")
@scoped("host")
async def monitoring_host_health_history(request: Request, host_id: int, hours: int = Query(default=24, ge=1, le=720)):
    """The host's health line over the last ``hours``: the state the window
    opens with, each change inside it with its top reason, and how far the
    line is tracked (``netcontrol.health_history``). A ``service`` reason the
    caller may not read is blanked. A host the caller cannot read is a 404,
    as an unknown one."""
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    if not await db.get_host(host_id):
        raise HTTPException(status_code=404, detail=HOST_NOT_FOUND)
    from netcontrol import health_history

    return await health_history.history(host_id, hours, await readable_host_ids(request))


@router.get("/api/monitoring/health-rollup")
@scoped("host")
async def monitoring_health_rollup(
    request: Request,
    by: Literal["group", "site", "device_type"] = Query(default="group"),
    hours: int = Query(default=24, ge=1, le=720),
):
    """The stored health of the polled hosts over the last ``hours`` rolled up
    by inventory group, site or device type: hosts per state now and the share of host time
    in each state, the bucket's trend and its devices that are not ``ok``,
    worst bucket first (``netcontrol.health_history.rollup``). Only hosts the
    caller can read are counted or listed."""
    from netcontrol import health_history

    return await health_history.rollup(by, hours, await readable_host_ids(request))


@router.get("/api/monitoring/health-trend")
@scoped("host")
async def monitoring_health_trend(request: Request, hours: int = Query(default=24, ge=1, le=720)):
    """The network health figure (share of polled hosts healthy now) and its
    trend over the last ``hours`` (``netcontrol.health_history.trend``). Only
    hosts the caller can read are counted."""
    from netcontrol import health_history

    return await health_history.trend(hours, await readable_host_ids(request))


@router.get("/api/monitoring/hosts/{host_id}/neighbors")
@scoped("host")
async def monitoring_host_neighbors(request: Request, host_id: int):
    """The CDP / LLDP neighbors of a device (``netcontrol.device_neighbors``),
    one row per neighbor port; a neighbor in an inventory group the caller may
    not read is left out. A host the caller cannot read is a 404."""
    await _require_critical_host(request, host_id)
    from netcontrol import device_neighbors

    links = await db.get_topology_links_for_host(host_id)
    ends = {
        int(v)
        for link in links
        for v in (link.get("source_host_id"), link.get("target_host_id"))
        if v is not None and int(v) != host_id
    }
    readable = await readable_host_ids(request)
    if readable is not None:
        ends &= readable
    names = {int(h["id"]): h for h in await db.get_hosts_by_ids(sorted(ends))}
    hidden: list[dict] = []
    if readable is not None and any(
        link.get("source_host_id") is None or link.get("target_host_id") is None for link in links
    ):
        # A link that never resolved to a host: match its announced name and
        # address against the hosts the caller may not read.
        hidden = [h for h in await db.get_all_hosts(thin=True) if int(h["id"]) not in readable]
    return {
        "host_id": host_id,
        "neighbors": device_neighbors.neighbor_rows(host_id, links, names, readable, hidden),
    }


@router.get("/api/monitoring/hosts/{host_id}/vendor-status")
@scoped("host")
async def monitoring_vendor_status(request: Request, host_id: int):
    """The newest vendor-specific state the poll read from the host (an APC
    UPS's battery, output and identity; a Synology NAS's system, disks and
    volumes; a Cato Socket's WAN and tunnels): ``{"kind": "", "status": {}}``
    when there is none."""
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    row = await db.get_host_vendor_status(host_id)
    if not row or (row["kind"] == cato_snmp.STATUS_KIND and not cato_snmp.valid_status(row.get("status"))):
        return {"host_id": host_id, "kind": "", "status": {}, "polled_at": ""}
    return row


@router.post("/api/monitoring/poll-now")
@scoped("hosts")
async def monitoring_poll_now(request: Request):
    """Trigger an immediate monitoring poll across all groups (a caller
    limited by object scope polls the hosts it may change)."""
    session = _get_session(request)
    user = session["user"] if session else ""
    result = await _run_fleet_poll(force=True, host_ids=await readable_host_ids(request, write=True))
    if result is None:
        raise HTTPException(status_code=409, detail=FLEET_POLL_RUNNING)
    await _audit(
        "monitoring",
        "poll.manual",
        user=user,
        detail=f"hosts={result.get('hosts_polled', 0)} alerts={result.get('alerts_created', 0)}",
        correlation_id=_corr_id(request),
    )
    return result


@router.post("/api/monitoring/hosts/{host_id}/poll-now")
@scoped("host")
async def monitoring_poll_host_now(host_id: int, request: Request):
    """Poll one device now, outside its schedule (the device page's Poll now).
    Needs write access to the device's inventory group; a poll of that device
    already running is joined, not repeated (``_HOST_POLLS_RUNNING``). It does
    not take the fleet poll lock, so a fleet sweep does not refuse it. The
    answer is the sweep's, with ``message`` saying why the device was left
    out when it was not polled."""
    await _require_critical_host(request, host_id, write=True)
    session = _get_session(request)
    user = session["user"] if session else ""
    result = await _run_monitoring_poll_once(force=True, host_ids=frozenset({int(host_id)}))
    message = ""
    if not result.get("hosts_polled"):
        if result.get("errors"):
            message = "The poll of this device failed or timed out. The Plexus application log shows the cause."
        else:
            message = (
                result.get("remote_message")
                or result.get("not_polled_message")
                or (
                    "This device's address awaits confirmation, so it was not polled."
                    if result.get("skipped_reason")
                    else ""
                )
                or "This device was not polled: it has no SNMP or ping monitoring set up."
            )
    await _audit(
        "monitoring",
        "poll.manual_host",
        user=user,
        detail=f"host_id={host_id} polled={result.get('hosts_polled', 0)} alerts={result.get('alerts_created', 0)}",
        correlation_id=_corr_id(request),
    )
    return {**result, "host_id": int(host_id), "message": message}


@router.post("/api/monitoring/poll-now/stream")
@scoped("hosts")
async def monitoring_poll_now_stream(request: Request):
    """Trigger a monitoring poll with SSE progress events (a caller limited
    by object scope polls the hosts it may change)."""
    session = _get_session(request)
    user = session["user"] if session else ""
    allowed_hosts = await readable_host_ids(request, write=True)
    if _FLEET_POLL_LOCK.locked():
        raise HTTPException(status_code=409, detail=FLEET_POLL_RUNNING)

    async def _event_generator():
        # The fleet poll lock is taken here, not in the handler, so a response
        # whose body never starts cannot leave it held; ``async with`` frees it
        # when the sweep ends or fails, on cancellation and on a client
        # disconnect (GeneratorExit at a yield, which aclosing passes on to
        # the sweep so it cancels its polls). Another sweep may have started
        # since the handler's check: say so as an event.
        if _FLEET_POLL_LOCK.locked():
            yield f"data: {json.dumps({'type': 'error', 'error': FLEET_POLL_RUNNING})}\n\n"
            return
        async with _FLEET_POLL_LOCK, contextlib.aclosing(_sweep_events()) as events:
            async for chunk in events:
                yield chunk

    async def _sweep_events():
        # Same target building, persistence, and post-processing as the
        # scheduled cycle (_build_poll_targets/_process_poll_result) — this
        # stream previously carried an inline copy that silently drifted
        # (it skipped interface-error metrics and baseline alerting).
        all_hosts = await _build_poll_targets()
        if allowed_hosts is not None:
            all_hosts = [t for t in all_hosts if int(t[0]["id"]) in allowed_hosts]
        # Hosts of remote pollers: a poll-now request for their next check-in.
        all_hosts, remote = await remote_pollers.split_remote_targets(all_hosts, queue_poll_now=True)
        alert_rules_cache = await db.get_alert_rules(enabled_only=True)
        suppressions_cache = await db.get_active_alert_suppressions()

        total = len(all_hosts)
        yield f"data: {json.dumps({'type': 'start', 'total_hosts': total})}\n\n"
        if remote.count:
            yield f"data: {json.dumps({'type': 'remote', 'hosts': remote.count, 'message': remote.message()})}\n\n"
        # Hosts left out for their monitoring mode (source or off).
        not_polled = await monitored_hosts.not_polled_summary(allowed_hosts)
        if not_polled["message"]:
            yield f"data: {json.dumps({'type': 'not_polled', **not_polled})}\n\n"

        if total == 0:
            yield f"data: {json.dumps({'type': 'done', 'hosts_polled': 0, 'alerts_created': 0, 'errors': 0})}\n\n"
            return

        hosts_polled = 0
        alerts_created = 0
        errors = 0
        completed = 0
        max_concurrency, poll_timeout = _poll_settings()
        sem = asyncio.Semaphore(max_concurrency)

        _cli_poll_reset(int(h["id"]) for h, _cred, _cfg in all_hosts)
        # A manual poll resets each host's due time (netcontrol.poll_schedule).
        poll_schedule.SCHEDULE.mark((int(h["id"]) for h, _cred, _cfg in all_hosts), time.time())

        # A client disconnect lands GeneratorExit at a yield below: fan_out
        # then cancels the outstanding polls instead of letting the whole
        # fleet sweep run to completion with nobody consuming (or persisting) it.
        async with fan_out(
            _poll_target(h, cred, snmp_cfg, sem, poll_timeout) for h, cred, snmp_cfg in all_hosts
        ) as finished:
            for coro in finished:
                try:
                    h, res, err, joined = await coro
                except Exception as exc:  # task itself crashed (no host context)
                    errors += 1
                    completed += 1
                    LOGGER.warning("monitoring: poll exception: %s", redact_value(_exc_text(exc)))
                    yield f"data: {json.dumps({'type': 'host_error', 'completed': completed, 'total_hosts': total, 'hostname': '(unknown)', 'error': 'Poll failed for host.'})}\n\n"
                    continue

                if err is not None:
                    hostname = h.get("hostname", h.get("ip_address", "unknown"))
                    errors += 1
                    completed += 1
                    if not joined:
                        _poll_backoff_record(h["id"], ok=False)
                        LOGGER.warning("monitoring: poll failed for %s: %s", hostname, redact_value(_exc_text(err)))
                        # Stored as a failed poll, as by the scheduled cycle,
                        # after the host's results other sweeps hold.
                        async with _HOST_STORE_ORDER.turn(int(h["id"]), _HOST_STORE_ORDER.ticket(int(h["id"]))):
                            alerts_created += await _store_failed_poll(
                                h, poll_failure_text(err), alert_rules_cache, suppressions_cache
                            )
                    detail = (
                        "Timed out - device unresponsive." if isinstance(err, TimeoutError) else "Poll failed for host."
                    )
                    yield f"data: {json.dumps({'type': 'host_error', 'completed': completed, 'total_hosts': total, 'hostname': hostname, 'error': detail})}\n\n"
                    continue

                hostname = h.get("hostname", h.get("ip_address", "unknown"))
                hosts_polled += 1
                completed += 1
                host_alerts = 0
                # A host another sweep polled is stored (and its alerts
                # raised) by that sweep; this one only reports the reading.
                if not joined:
                    _poll_backoff_record(h["id"], ok=True)
                    try:
                        async with _HOST_STORE_ORDER.turn(int(h["id"]), _HOST_STORE_ORDER.ticket(int(h["id"]))):
                            host_alerts = await _process_poll_result(
                                h, res, alert_rules_cache, suppressions=suppressions_cache
                            )
                    except Exception as exc:  # one host's persistence must not kill the stream
                        LOGGER.warning(
                            "monitoring: post-process error for %s: %s", hostname, redact_value(_exc_text(exc))
                        )
                alerts_created += host_alerts

                status_icon = "ok" if res["poll_status"] == "ok" else "error"
                yield f"data: {json.dumps({'type': 'host_done', 'completed': completed, 'total_hosts': total, 'hostname': hostname, 'status': status_icon, 'cpu': res.get('cpu_percent'), 'memory': res.get('memory_percent'), 'alerts': host_alerts})}\n\n"

        # Host down / unreachable, as after the scheduled cycle.
        try:
            alerts_created += await _evaluate_host_reachability(suppressions_cache)
        except Exception as exc:
            LOGGER.warning("monitoring: host down evaluation failed: %s", redact_value(_exc_text(exc)))
        await _record_host_health(allowed_hosts)

        await _audit("monitoring", "poll.manual", user=user, detail=f"hosts={hosts_polled} alerts={alerts_created}")

        yield f"data: {json.dumps({'type': 'done', 'hosts_polled': hosts_polled, 'alerts_created': alerts_created, 'errors': errors})}\n\n"

    return StreamingResponse(_event_generator(), media_type="text/event-stream")


# ── Admin Monitoring Routes ───────────────────────────────────────────────────


def _check_poll_interval_settings(body: dict) -> None:
    """400 when the settings put the floor (``min_interval_seconds``) under
    its hard lower bound or the global interval under the floor; the
    sanitizer would otherwise raise them silently. Overrides stored under a
    floor raised here are clamped at poll time (``netcontrol.poll_schedule``)."""
    if not isinstance(body, dict):
        return
    current = state.MONITORING_CONFIG
    try:
        floor = int(body.get("min_interval_seconds", poll_schedule.floor_of(current)))
        interval = int(body.get("interval_seconds", current.get("interval_seconds", 0)))
    except TypeError, ValueError:
        raise HTTPException(status_code=400, detail="Poll intervals must be whole numbers of seconds") from None
    hard = poll_schedule.HARD_MIN_INTERVAL_SECONDS
    if floor < hard:
        raise HTTPException(status_code=400, detail=f"The minimum poll interval cannot be below {hard} seconds")
    if "interval_seconds" in body and interval < floor:
        raise HTTPException(
            status_code=400,
            detail=f"The poll interval ({interval} s) is below the minimum poll interval ({floor} s)",
        )


def _check_interface_skip_settings(body: dict) -> None:
    """400 naming the field when the interface skip rules are not a list of
    type numbers and a valid pattern (the sanitizer would drop them)."""
    if not isinstance(body, dict):
        return
    if interface_choices.SKIP_TYPES_KEY in body:
        try:
            interface_choices.validate_skip_types(body[interface_choices.SKIP_TYPES_KEY])
        except ValueError:
            raise HTTPException(
                status_code=400, detail="interface_skip_types must be a list of interface type numbers (1 to 1000)"
            ) from None
    if interface_choices.SKIP_PATTERN_KEY in body:
        try:
            interface_choices.validate_skip_pattern(body[interface_choices.SKIP_PATTERN_KEY])
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="interface_skip_name_pattern must be a valid regular expression of at most 256 characters",
            ) from None


@admin_router.get("/api/admin/monitoring")
async def admin_get_monitoring_config():
    return state.MONITORING_CONFIG


@admin_router.put("/api/admin/monitoring")
async def admin_update_monitoring_config(body: dict, request: Request):
    _check_poll_interval_settings(body)
    _check_interface_skip_settings(body)
    # A caller that does not send the scope does not change it (its default
    # differs between a new and an updated install).
    scope = interface_down_alert_scope()
    state.MONITORING_CONFIG = state._sanitize_monitoring_config({"interface_down_alert_scope": scope, **body})
    await db.set_auth_setting("monitoring", state.MONITORING_CONFIG)
    if interface_down_alert_scope() != scope:
        # The Meraki port alerts have no poll that would close them.
        from netcontrol.routes.meraki_alerts import close_ports_not_counted

        await close_ports_not_counted()
    # critical_links_auto changes which interfaces are critical.
    clear_critical_interface_cache()
    # A changed status poll interval is read at once.
    status_poll.WAKE.wake()
    session = _get_session(request)
    await _audit(
        "monitoring",
        "config.updated",
        user=session["user"] if session else "",
        detail=f"enabled={state.MONITORING_CONFIG['enabled']} interval={state.MONITORING_CONFIG['interval_seconds']}s",
        correlation_id=_corr_id(request),
    )
    return state.MONITORING_CONFIG


@admin_router.post("/api/admin/monitoring/run-now")
async def admin_run_monitoring_now(request: Request):
    result = await _run_fleet_poll(force=True)
    if result is None:
        raise HTTPException(status_code=409, detail=FLEET_POLL_RUNNING)
    session = _get_session(request)
    await _audit(
        "monitoring",
        "poll.admin_triggered",
        user=session["user"] if session else "",
        detail=f"hosts={result.get('hosts_polled', 0)}",
        correlation_id=_corr_id(request),
    )
    return result


@admin_router.post("/api/sla/evaluate")
async def admin_evaluate_sla(request: Request):
    """Run an SLA pass now: roll up the completed hours and days, then
    evaluate every enabled target (whether or not monitoring is enabled)."""
    result = await run_sla_cycle()
    session = _get_session(request)
    evaluation = result["evaluation"]
    await _audit(
        "sla",
        "targets.evaluated",
        user=session["user"] if session else "",
        detail=(
            f"evaluated={evaluation['evaluated']} met={evaluation['met']} warn={evaluation['warn']} "
            f"breach={evaluation['breach']} alerts={evaluation['alerts']}"
        ),
        correlation_id=_corr_id(request),
    )
    return result


# ── Alert Rules CRUD ─────────────────────────────────────────────────────────


def _normalize_channel_ids(raw) -> str:
    """Store a rule's notification-channel assignment as a JSON list string.

    Accepts a list, a comma-separated string, or None; always returns a stable
    JSON-encoded list (``"[]"`` when empty) for the ``alert_rules.channel_ids``
    TEXT column.
    """
    if raw is None:
        return "[]"
    if isinstance(raw, str):
        raw = [t.strip() for t in raw.split(",") if t.strip()]
    if not isinstance(raw, list):
        return "[]"
    return json.dumps([str(x).strip() for x in raw if str(x).strip()])


async def _rule_policy_id(raw: Any) -> int | None:
    """A rule's ``escalation_policy_id``: None (the default policy) for
    an empty value, else a policy that exists (400 naming the field)."""
    if raw in (None, "", 0):
        return None
    try:
        policy_id = int(raw)
    except TypeError, ValueError:
        raise HTTPException(status_code=400, detail="escalation_policy_id must be a policy id") from None
    if isinstance(raw, bool) or await db.get_escalation_policy(policy_id) is None:
        raise HTTPException(status_code=400, detail="escalation_policy_id: no such escalation policy")
    return policy_id


_ALERT_RULE_OPERATORS = {">", ">=", "<", "<=", "==", "!="}
# A rule's type (the alert type of its alerts) and the severities of its
# alerts and of their escalation.
_ALERT_RULE_TYPES = alert_rule_conditions.RULE_TYPES
_ALERT_RULE_SEVERITIES = SUPPORTED_SEVERITIES


# A rule's whole-number settings and their bounds: polls in a row before it
# fires, the cooldown (0: a new alert every time), its own escalation wait
# (0: the global one) and the minutes its condition must hold (0: none).
_ALERT_RULE_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "consecutive": (1, 100),
    "cooldown_minutes": (0, 1440),
    "escalate_after_minutes": (0, 1440),
    "duration_minutes": (0, 10080),
}
# A rule's active schedule (alert_rule_conditions.normalize_schedule).
_ALERT_RULE_SCHEDULE_FIELDS = ("schedule_days", "schedule_start", "schedule_end", "schedule_time_zone")
# A device type of a rule's scope: a driver key (hosts.device_type).
_DEVICE_TYPE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
# A rule's optional levels (None: not set): its critical and reset levels.
_ALERT_RULE_LEVELS = ("critical_value", "reset_value")
# The fields that change when a rule's condition holds: a change to any of
# them starts its duration again.
_ALERT_RULE_CONDITION_FIELDS = (
    "metric",
    "rule_type",
    "operator",
    "value",
    "severity",
    "critical_value",
    "reset_value",
    "duration_minutes",
    "host_id",
    "group_id",
    "enabled",
    "conditions",
    "site_id",
    "tag_id",
    "device_type",
    *_ALERT_RULE_SCHEDULE_FIELDS,
)


def _validate_alert_rule_fields(body: dict) -> dict:
    """Validated ``name`` / ``metric`` / ``operator`` / numeric fields present
    in ``body`` (HTTP 400 for a bad value). Shared by rule create and update."""
    out: dict = {}
    try:
        if "value" in body:
            out["value"] = float(body["value"])
        for key in _ALERT_RULE_INT_BOUNDS:
            if key in body:
                out[key] = int(body[key])
        for key in _ALERT_RULE_LEVELS:
            if key in body:
                raw = body[key]
                out[key] = None if raw is None or raw == "" else float(raw)
    except ValueError, TypeError:
        raise HTTPException(status_code=400, detail="Numeric fields must be valid numbers")
    for key, (low, high) in _ALERT_RULE_INT_BOUNDS.items():
        if key in out and not low <= out[key] <= high:
            raise HTTPException(status_code=400, detail=f"{key} must be {low} to {high}")
    if "name" in body:
        out["name"] = (body["name"] or "").strip()
        if not out["name"]:
            raise HTTPException(status_code=400, detail="Rule name is required")
    if "metric" in body:
        out["metric"] = (body["metric"] or "").strip()
        if not out["metric"]:
            raise HTTPException(status_code=400, detail="Metric is required")
        # A custom OID profile's metric: custom_ and a valid metric name.
        if out["metric"].startswith(CUSTOM_METRIC_PREFIX) and not custom_oids.is_custom_metric(out["metric"]):
            raise HTTPException(
                status_code=400,
                detail=f"A custom metric is {CUSTOM_METRIC_PREFIX} and the metric_name of an OID profile entry",
            )
        # A metric no poll reads would never fire.
        if not _is_rule_metric(out["metric"]):
            raise HTTPException(status_code=400, detail=f"metric '{out['metric']}' is not a metric the poll reads")
    for key, allowed in (
        ("rule_type", _ALERT_RULE_TYPES),
        ("severity", _ALERT_RULE_SEVERITIES),
        ("escalate_to", _ALERT_RULE_SEVERITIES),
    ):
        if key in body:
            if body[key] not in allowed:
                raise HTTPException(status_code=400, detail=f"{key} must be one of: {', '.join(allowed)}")
            out[key] = body[key]
    if "operator" in body:
        if body["operator"] not in _ALERT_RULE_OPERATORS:
            raise HTTPException(status_code=400, detail=f"Operator must be one of {_ALERT_RULE_OPERATORS}")
        out["operator"] = body["operator"]
    if "conditions" in body:
        try:
            out["conditions"] = alert_rule_conditions.normalize_conditions(body["conditions"], _is_whole_host_metric)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    for key in ("site_id", "tag_id"):
        if key in body:
            raw = body[key]
            try:
                out[key] = None if raw is None or raw == "" or raw == 0 else int(raw)
            except ValueError, TypeError:
                raise HTTPException(status_code=400, detail=f"{key} must be a whole number") from None
    if "device_type" in body:
        device_type = str(body["device_type"] or "").strip()
        if device_type and not _DEVICE_TYPE_RE.match(device_type):
            raise HTTPException(status_code=400, detail="device_type must be a device type key such as cisco_ios")
        out["device_type"] = device_type
    return out


def _is_whole_host_metric(metric: str) -> bool:
    """A metric a compound condition may compare: a whole-host rule metric."""
    return _is_rule_metric(metric) and not interface_rules.is_interface_metric(metric)


def _schedule_fields(body: dict, current: dict | None = None) -> dict:
    """The validated active schedule of a rule (HTTP 400 for a bad one).
    ``current``: the stored rule of an update, whose values stand for those
    not in ``body``; an update that names none of them returns nothing."""
    keys = _ALERT_RULE_SCHEDULE_FIELDS
    if current is not None and not any(k in body for k in keys):
        return {}
    merged = {k: body.get(k, (current or {}).get(k)) for k in keys}
    try:
        return alert_rule_conditions.normalize_schedule(
            merged["schedule_days"], merged["schedule_start"], merged["schedule_end"], merged["schedule_time_zone"]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


async def _check_scope_refs(fields: dict) -> None:
    """HTTP 400 for a site or tag of a rule's scope that does not exist."""
    if fields.get("site_id") and not await db.get_geo_site(int(fields["site_id"])):
        raise HTTPException(status_code=400, detail="Site not found")
    if fields.get("tag_id") and not await db.get_tag(int(fields["tag_id"])):
        raise HTTPException(status_code=400, detail="Tag not found")


def _rule_storage(fields: dict) -> dict:
    """Validated rule fields as stored: compound conditions as JSON text."""
    if "conditions" not in fields:
        return fields
    conditions = fields["conditions"]
    return {**fields, "conditions": json.dumps(conditions, separators=(",", ":")) if conditions else ""}


def _check_rule_conditions(rule: dict) -> None:
    """HTTP 400 for a rule (its fields after the change) whose levels or
    compound conditions do not fit together, or a per-interface rule with a
    condition only a whole-host rule has (another type, a second or reset
    level, a duration, compound conditions)."""
    fault = alert_rule_conditions.validate_levels(rule) or alert_rule_conditions.validate_compound(rule)
    if fault is None and interface_rules.is_interface_metric(str(rule.get("metric") or "")):
        if (
            alert_rule_conditions.rule_type(rule) != alert_rule_conditions.RULE_TYPE_THRESHOLD
            or any(rule.get(key) is not None for key in _ALERT_RULE_LEVELS)
            or int(rule.get("duration_minutes") or 0) > 0
            or alert_rule_conditions.rule_conditions(rule) is not None
        ):
            fault = (
                "A rule on a per-interface metric is a threshold with no critical, reset level,"
                " duration or compound conditions"
            )
    if fault is not None:
        raise HTTPException(status_code=400, detail=fault)


_INTERFACE_RULE_FIELDS = ("interface_scope", "interface_match")


def _interface_rule_fields(body: dict, metric: str, current: dict | None = None) -> dict:
    """Validated ``interface_scope`` / ``interface_match`` of a rule on
    ``metric`` (its metric after the change), HTTP 400 for a bad value.
    ``current``: the stored rule of an update, whose values stand for those
    not in ``body``; an update that changes neither them nor the metric
    returns nothing. A change to a whole-host metric clears them."""
    given = [k for k in _INTERFACE_RULE_FIELDS if k in body]
    if current is not None and not given and "metric" not in body:
        return {}
    if given or interface_rules.is_interface_metric(metric):
        scope = body.get("interface_scope", (current or {}).get("interface_scope", ""))
        match = body.get("interface_match", (current or {}).get("interface_match", ""))
    else:
        scope = match = ""
    try:
        scope, match = interface_rules.validate_rule_fields(metric, scope, match)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"interface_scope": scope, "interface_match": match}


def _capacity_rule_fields(body: dict, metric: str, current: dict | None = None) -> dict:
    """Validated ``capacity_threshold_pct`` of a rule on ``metric`` (its
    metric after the change), HTTP 400 for a bad value. An update that names
    neither it nor the metric returns nothing; a change to another metric
    clears it."""
    if current is not None and "capacity_threshold_pct" not in body and "metric" not in body:
        return {}
    value = body.get("capacity_threshold_pct")
    if "capacity_threshold_pct" not in body and metric == interface_rules.DAYS_TO_THRESHOLD_METRIC:
        value = (current or {}).get("capacity_threshold_pct")
    try:
        return {"capacity_threshold_pct": interface_rules.capacity_threshold(metric, value)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/api/monitoring/rules")
@scoped("list")
async def list_alert_rules(request: Request):
    return await filter_rows(MONITORING_RULE.name, await db.get_alert_rules(), request)


@router.post("/api/monitoring/rules", status_code=201)
@scoped("create")
async def create_alert_rule_endpoint(body: dict, request: Request):
    await require_new_row(
        request, MONITORING_RULE.name, {"host_id": body.get("host_id"), "group_id": body.get("group_id")}
    )
    session = _get_session(request)
    user = session["user"] if session else ""
    fields = _validate_alert_rule_fields(
        {
            "name": "",
            "metric": "",
            "operator": ">=",
            "value": 0,
            "consecutive": 1,
            "cooldown_minutes": 15,
            "escalate_after_minutes": 0,
            "duration_minutes": 0,
            "critical_value": None,
            "reset_value": None,
            "rule_type": "threshold",
            "severity": "warning",
            "escalate_to": "critical",
            "conditions": None,
            "site_id": None,
            "tag_id": None,
            "device_type": "",
            **body,
        }
    )
    _check_rule_conditions(fields)
    await _check_scope_refs(fields)
    interface_fields = _interface_rule_fields(body, fields["metric"])
    capacity_fields = _capacity_rule_fields(body, fields["metric"])
    schedule = _schedule_fields(body)
    stored = _rule_storage(fields)
    rule_id = await db.create_alert_rule(
        name=fields["name"],
        metric=fields["metric"],
        rule_type=fields["rule_type"],
        operator=fields["operator"],
        value=fields["value"],
        severity=fields["severity"],
        consecutive=fields["consecutive"],
        cooldown_minutes=fields["cooldown_minutes"],
        escalate_after_minutes=fields["escalate_after_minutes"],
        escalate_to=fields["escalate_to"],
        critical_value=fields["critical_value"],
        reset_value=fields["reset_value"],
        duration_minutes=fields["duration_minutes"],
        host_id=body.get("host_id"),
        group_id=body.get("group_id"),
        description=body.get("description", ""),
        created_by=user,
        channel_ids=_normalize_channel_ids(body.get("channel_ids")),
        escalation_policy_id=await _rule_policy_id(body.get("escalation_policy_id")),
        conditions=stored["conditions"],
        site_id=stored["site_id"],
        tag_id=stored["tag_id"],
        device_type=stored["device_type"],
        **schedule,
        **interface_fields,
        **capacity_fields,
    )
    await _audit(
        "monitoring",
        "rule.created",
        user=user,
        detail=f"rule_id={rule_id} name='{body.get('name', '')}' metric={body.get('metric', '')}",
        correlation_id=_corr_id(request),
    )
    return {"id": rule_id}


# The stored sample (``metric_samples.metric_name``) of a rule metric whose
# sample is named otherwise; every other metric is stored under its own name.
_RULE_SAMPLE_NAMES: dict[str, str] = {
    "cpu": "cpu_percent",
    "memory": "memory_percent",
    "interface_down": "if_down_count",
    "vpn_down": "vpn_tunnels_down",
    "if_up": "if_up_count",
    "uptime": "uptime_seconds",
}
# The rule Test: how far back (raw samples are kept 48 hours), how many hosts
# and samples at most.
RULE_TEST_MAX_HOURS = 48
RULE_TEST_MAX_HOSTS = 200
RULE_TEST_MAX_SAMPLES = 200_000


async def _rule_test_samples(
    metric: str, host_ids: list[int], start: datetime
) -> tuple[dict[int, list[tuple[datetime, float]]], bool]:
    """The whole-host samples of ``metric`` since ``start`` for the rule
    Test: host -> (read time, value) oldest first, and whether the cap cut
    them."""
    if not host_ids:
        return {}, False
    rows = await db.query_metric_samples(
        _RULE_SAMPLE_NAMES.get(metric, metric), host_ids, start=db_time_text(start), limit=RULE_TEST_MAX_SAMPLES
    )
    by_host: dict[int, list[tuple[datetime, float]]] = {}
    for row in reversed(rows):  # oldest first
        if str(row.get("labels_json") or "{}") != "{}":
            continue  # a per-item series (a CPU, a disk), not the whole-host value
        at = _parse_db_time(str(row.get("sampled_at") or ""))
        if at is not None and row.get("value") is not None:
            by_host.setdefault(int(row["host_id"]), []).append((at, float(row["value"])))
    return by_host, len(rows) >= RULE_TEST_MAX_SAMPLES


def _firing_payload(firing: alert_rule_conditions.Firing) -> dict:
    return {
        "started_at": db_time_text(firing.started_at),
        "ended_at": db_time_text(firing.ended_at) if firing.ended_at is not None else None,
        "severity": firing.severity,
        "peak": firing.peak,
        "polls": firing.polls,
    }


@router.post("/api/monitoring/rules/test")
@scoped("create")
async def test_alert_rule_endpoint(body: dict, request: Request):
    """When a rule (the fields of a new or changed rule, as for a create)
    would have fired over the stored history: its hosts' samples of the
    last ``hours`` (1 to 48), replayed with the rule's levels, reset,
    ``consecutive`` and duration. Cooldown, suppressions and
    acknowledgements are not replayed. Nothing is stored or raised."""
    await require_new_row(
        request, MONITORING_RULE.name, {"host_id": body.get("host_id"), "group_id": body.get("group_id")}
    )
    try:
        hours = int(body.get("hours") or 24)
    except ValueError, TypeError:
        raise HTTPException(status_code=400, detail="hours must be a whole number") from None
    if not 1 <= hours <= RULE_TEST_MAX_HOURS:
        raise HTTPException(status_code=400, detail=f"hours must be 1 to {RULE_TEST_MAX_HOURS}")
    fields = _validate_alert_rule_fields(
        {
            "name": "test",
            "operator": ">=",
            "value": 0,
            "consecutive": 1,
            "duration_minutes": 0,
            "critical_value": None,
            "reset_value": None,
            "rule_type": "threshold",
            "severity": "warning",
            "conditions": None,
            "site_id": None,
            "tag_id": None,
            "device_type": "",
            **{k: v for k, v in body.items() if k != "hours"},
            "metric": body.get("metric") or "",
        }
    )
    _check_rule_conditions(fields)
    fields.update(_schedule_fields(body))
    metric = fields["metric"]
    if interface_rules.is_interface_metric(metric):
        raise HTTPException(status_code=400, detail="The test covers whole-host metrics only")
    host_id, group_id = body.get("host_id"), body.get("group_id")
    # A site, tag or device type narrows the hosts further.
    narrowed = await db.alert_rule_scope_hosts(fields["site_id"], fields["tag_id"], fields["device_type"])
    if host_id:
        host_ids_in: list[int] | None = [int(host_id)] if narrowed is None or int(host_id) in narrowed else []
    else:
        host_ids_in = sorted(narrowed) if narrowed is not None else None
    hosts = await db.get_all_hosts(
        group_ids=[int(group_id)] if group_id and not host_id else None,
        host_ids=host_ids_in,
        thin=True,
        limit=RULE_TEST_MAX_HOSTS + 1,
    )
    truncated = len(hosts) > RULE_TEST_MAX_HOSTS
    hosts = hosts[:RULE_TEST_MAX_HOSTS]
    end = datetime.now(UTC)
    start = end - timedelta(hours=hours)
    host_ids = [int(h["id"]) for h in hosts]
    by_host, samples_truncated = await _rule_test_samples(metric, host_ids, start)
    # The other metrics of compound conditions: host -> metric -> samples.
    other_metrics = alert_rule_conditions.condition_metrics(alert_rule_conditions.rule_conditions(fields))
    others_by_host: dict[int, dict[str, list[tuple[datetime, float]]]] = {}
    for other in other_metrics:
        other_samples, cut = await _rule_test_samples(other, host_ids, start)
        samples_truncated = samples_truncated or cut
        for hid, series in other_samples.items():
            others_by_host.setdefault(hid, {})[other] = series
    interval = int(state.MONITORING_CONFIG.get("interval_seconds") or state.MONITORING_DEFAULTS["interval_seconds"])
    # A condition's value counts for a poll when read within one and a half intervals before it.
    max_age = timedelta(seconds=interval * 1.5)
    out_hosts = []
    for host in hosts:
        samples = by_host.get(int(host["id"]), [])
        if fields["rule_type"] == alert_rule_conditions.RULE_TYPE_NO_DATA:
            points: list[tuple[datetime, float | None]] = alert_rule_conditions.fill_gaps(samples, interval, start, end)
        else:
            points = list(samples)
        others_at = None
        if other_metrics:
            series = {m: others_by_host.get(int(host["id"]), {}).get(m, []) for m in other_metrics}

            def others_at(at: datetime, series=series) -> dict[str, float | None]:
                return alert_rule_conditions.values_at(series, at, max_age)

        result = alert_rule_conditions.replay(fields, points, others_at)
        out_hosts.append(
            {
                "host_id": int(host["id"]),
                "hostname": host.get("hostname") or "",
                "samples": len(samples),
                "firings": [_firing_payload(f) for f in result.firings],
            }
        )
    out_hosts.sort(key=lambda h: (-len(h["firings"]), str(h["hostname"])))
    return {
        "metric": metric,
        "hours": hours,
        "start": db_time_text(start),
        "end": db_time_text(end),
        "hosts": out_hosts,
        "hosts_truncated": truncated,
        "samples_truncated": samples_truncated,
        "firing_hosts": sum(1 for h in out_hosts if h["firings"]),
        "firings": sum(len(h["firings"]) for h in out_hosts),
    }


@router.get("/api/monitoring/rules/{rule_id}")
@scoped("rule")
async def get_alert_rule_endpoint(rule_id: int, request: Request):
    return await require_row(
        request, MONITORING_RULE.name, await db.get_alert_rule(rule_id), not_found="Rule not found"
    )


@router.put("/api/monitoring/rules/{rule_id}")
@scoped("rule")
async def update_alert_rule_endpoint(rule_id: int, body: dict, request: Request):
    rule = await require_rule_change(request, await db.get_alert_rule(rule_id), body, not_found="Rule not found")
    if "channel_ids" in body:
        body["channel_ids"] = _normalize_channel_ids(body.get("channel_ids"))
    if "escalation_policy_id" in body:
        body["escalation_policy_id"] = await _rule_policy_id(body.get("escalation_policy_id"))
    fields = _validate_alert_rule_fields(body)
    _check_rule_conditions({**rule, **fields})
    await _check_scope_refs(fields)
    metric = fields.get("metric", str(rule.get("metric") or ""))
    interface_fields = _interface_rule_fields(body, metric, rule)
    capacity_fields = _capacity_rule_fields(body, metric, rule)
    schedule = _schedule_fields(body, rule)
    await db.update_alert_rule(
        rule_id, **{**body, **_rule_storage(fields), **interface_fields, **capacity_fields, **schedule}
    )
    changed = {**body, **fields, **schedule}
    if any(key in changed and changed[key] != rule.get(key) for key in _ALERT_RULE_CONDITION_FIELDS):
        # A new condition or scope: the duration counts from the next poll.
        await db.clear_alert_rule_holds(rule_id)
        for key in [k for k in _RULE_STREAKS if k[1] == rule_id]:
            _RULE_STREAKS[key].since = None
            _RULE_STREAKS[key].streak = 0
    if "enabled" in body and not body["enabled"]:
        # A disabled rule's alerts resolve now, not at the hosts' next polls.
        await db.resolve_rule_alerts(rule_id)
    session = _get_session(request)
    await _audit(
        "monitoring",
        "rule.updated",
        user=session["user"] if session else "",
        detail=f"rule_id={rule_id}",
        correlation_id=_corr_id(request),
    )
    return await db.get_alert_rule(rule_id)


@router.delete("/api/monitoring/rules/{rule_id}")
@scoped("rule")
async def delete_alert_rule_endpoint(rule_id: int, request: Request):
    rule = await require_rule_change(request, await db.get_alert_rule(rule_id), {}, not_found="Rule not found")
    # Resolved before the delete: it unlinks the alerts from the rule.
    resolved = await db.resolve_rule_alerts(rule_id)
    await db.delete_alert_rule(rule_id)
    session = _get_session(request)
    await _audit(
        "monitoring",
        "rule.deleted",
        user=session["user"] if session else "",
        detail=f"rule_id={rule_id} name='{rule.get('name', '')}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "alerts_resolved": resolved}


# ── Critical interfaces ──────────────────────────────────────────────────────


async def _critical_interfaces_payload(host_id: int) -> dict:
    """A host's critical interfaces: the flagged ones (``manual``) and, with
    critical_links_auto on, those critical through a neighbor link
    (``link``, spelled as the host's interface table spells them)."""
    auto = _critical_links_auto()
    critical = (await _load_critical_sets(auto, host_id)).get(host_id, _NO_CRITICAL)
    known: list[str] = []
    if critical.links:
        known = [str(r.get("if_name") or "") for r in await db.get_interface_stats_for_host(host_id)]
    payload = {"host_id": host_id, "auto_links": auto, "interfaces": critical.listing(known)}
    if interface_down_alert_scope() == interface_rules.SCOPE_NETWORK_LINKS:
        # Whether each interface counts when it is down, and why.
        index = await port_links.load()
        rows = await db.get_interface_stats_for_host(host_id)
        found = {name: index.verdict(host_id, name, critical) for r in rows if (name := str(r.get("if_name") or ""))}
        if not found:
            # A Meraki switch watched through its source has no interface table.
            from netcontrol.routes.meraki_topology import switch_port_verdicts

            found = await switch_port_verdicts(host_id, critical)
        payload["ports"] = [
            {"if_name": name, "counts": v.counts, "reason": v.reason, "neighbor": v.neighbor}
            for name, v in found.items()
        ]
    return payload


async def _require_critical_host(request: Request, host_id: int, *, write: bool = False) -> None:
    await require_object_host(request, host_id, write=write, not_found=HOST_NOT_FOUND)
    if await db.get_host(host_id) is None:
        raise HTTPException(status_code=404, detail=HOST_NOT_FOUND)


@router.get("/api/monitoring/hosts/{host_id}/critical-interfaces")
@scoped("host")
async def get_critical_interfaces(host_id: int, request: Request):
    await _require_critical_host(request, host_id)
    return await _critical_interfaces_payload(host_id)


@router.put("/api/monitoring/hosts/{host_id}/critical-interfaces")
@scoped("host")
async def put_critical_interfaces(host_id: int, request: Request, body: Any = Body(default=None)):
    """Replace the interfaces flagged critical on a host."""
    await _require_critical_host(request, host_id, write=True)
    if not isinstance(body, dict) or "if_names" not in body:
        raise HTTPException(status_code=400, detail='The body must be {"if_names": [...]}')
    try:
        names = interface_rules.clean_flag_names(body["if_names"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    session = _get_session(request)
    user = session["user"] if session else ""
    count = await db.replace_critical_interfaces(host_id, names, created_by=user)
    clear_critical_interface_cache()
    await _audit(
        "monitoring",
        "critical_interfaces.updated",
        user=user,
        detail=f"host_id={host_id} count={count}",
        correlation_id=_corr_id(request),
    )
    return await _critical_interfaces_payload(host_id)


# ── Interface polling choices (netcontrol/interface_choices.py) ───────────────


async def _interface_choices_payload(host_id: int) -> dict:
    """The host's interfaces from its newest poll and those its polls leave
    out, each with its monitored choice and bandwidth override."""
    newest = await db.get_monitoring_poll_history(host_id, limit=1, include_details=True)
    polled: list[dict] = []
    if newest:
        try:
            value = json.loads(newest[0].get("if_details") or "[]")
            polled = value if isinstance(value, list) else []
        except TypeError, ValueError:
            polled = []
    return await interface_choices.host_interfaces(host_id, polled)


@router.get("/api/monitoring/hosts/{host_id}/interfaces")
@scoped("host")
async def get_interface_choices(host_id: int, request: Request):
    await _require_critical_host(request, host_id)
    return await _interface_choices_payload(host_id)


class InterfaceChoiceBody(BaseModel):
    if_name: str = Field(min_length=1, max_length=interface_rules.MAX_MATCH_LENGTH)
    # True / False: always / never monitored; None: the skip rules decide.
    monitored: bool | None = None
    in_bandwidth_mbps: float | None = None
    out_bandwidth_mbps: float | None = None


@router.put("/api/monitoring/hosts/{host_id}/interfaces")
@scoped("host")
async def put_interface_choice(host_id: int, body: InterfaceChoiceBody, request: Request):
    """Set one interface's monitored choice and bandwidth in and out (Mbit/s;
    null: its speed). Applies from the host's next poll."""
    await _require_critical_host(request, host_id, write=True)
    try:
        in_bw = interface_choices.validate_bandwidth(body.in_bandwidth_mbps, "in_bandwidth_mbps")
        out_bw = interface_choices.validate_bandwidth(body.out_bandwidth_mbps, "out_bandwidth_mbps")
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"A bandwidth must be above 0 and at most {interface_choices.MAX_BANDWIDTH_MBPS:.0f} Mbit/s",
        ) from None
    session = _get_session(request)
    user = session["user"] if session else ""
    name = body.if_name.strip()
    await db.set_interface_setting(
        host_id,
        name,
        monitored=body.monitored,
        in_bandwidth_mbps=in_bw,
        out_bandwidth_mbps=out_bw,
        updated_by=user,
    )
    interface_choices.clear_settings_cache()
    await _audit(
        "monitoring",
        "interface_choice.updated",
        user=user,
        detail=f"host_id={host_id} monitored={body.monitored} in_mbps={in_bw} out_mbps={out_bw}",
        correlation_id=_corr_id(request),
    )
    return await _interface_choices_payload(host_id)


# ── Down interfaces of every device (netcontrol/down_interfaces.py) ──────────

_DOWN_KIND_RE = "^(" + "|".join(down_interfaces.KINDS) + ")$"
_DOWN_SHOW_RE = f"^({down_interfaces.SHOW_MONITORED}|{down_interfaces.SHOW_NEVER})$"


class DownInterfaceFilters(BaseModel):
    group_id: int | None = None
    q: str = Field(default="", max_length=200)
    kind: str | None = Field(default=None, pattern=_DOWN_KIND_RE)
    counted: bool = False
    show: str = Field(default=down_interfaces.SHOW_MONITORED, pattern=_DOWN_SHOW_RE)


class DownInterfaceTarget(BaseModel):
    host_id: int
    if_name: str = Field(min_length=1, max_length=interface_rules.MAX_NAME_LENGTH)


class DownInterfaceMatching(DownInterfaceFilters):
    # How many matched when the caller confirmed.
    expected: int = Field(ge=0)


class DownInterfaceChoiceBody(BaseModel):
    action: Literal["never", "rules", "critical", "always"]
    interfaces: list[DownInterfaceTarget] | None = Field(default=None, max_length=down_interfaces.MAX_CHANGES)
    all_matching: DownInterfaceMatching | None = None


class DownInterfaceState(BaseModel):
    monitored: bool | None
    flags: list[str] = Field(max_length=20)


class DownInterfaceUndoEntry(DownInterfaceTarget):
    before: DownInterfaceState
    after: DownInterfaceState


class DownInterfaceUndoBody(BaseModel):
    changes: list[DownInterfaceUndoEntry] = Field(max_length=down_interfaces.MAX_CHANGES)


async def _down_interface_rows(request: Request, wanted: DownInterfaceFilters) -> list[dict]:
    return await down_interfaces.list_rows(
        down_interfaces.Filters(wanted.q, wanted.kind, wanted.counted, wanted.show),
        alert_scope=interface_down_alert_scope(),
        # Read afresh, not from the poll's cache, so a change shows at once.
        critical=await _load_critical_sets(_critical_links_auto()),
        group_id=wanted.group_id,
        **await group_filter(request),
    )


@router.get("/api/monitoring/interfaces/down")
@scoped("list")
async def get_down_interfaces(
    request: Request,
    group_id: int | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    kind: str | None = Query(default=None, pattern=_DOWN_KIND_RE),
    counted: bool = Query(default=False),
    show: str = Query(default=down_interfaces.SHOW_MONITORED, pattern=_DOWN_SHOW_RE),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    """One page of the down interfaces of every device the caller may read."""
    wanted = DownInterfaceFilters(group_id=group_id, q=q, kind=kind, counted=counted, show=show)
    rows = await _down_interface_rows(request, wanted)
    page = rows[offset : offset + limit]
    await down_interfaces.add_since(page)
    writable = await readable_host_ids(request, write=True)
    for row in page:
        row["writable"] = writable is None or row["host_id"] in writable
    return {"interfaces": page, "total": len(rows), "alert_scope": interface_down_alert_scope()}


def _interface_choices_changed() -> None:
    interface_choices.clear_settings_cache()
    clear_critical_interface_cache()


@router.post("/api/monitoring/interfaces/down/choice")
@scoped("hosts")
async def set_down_interface_choice(body: DownInterfaceChoiceBody, request: Request):
    """Set the ticked interfaces, or all that match the filters, to never
    monitored, back to by rules, critical, or always monitored. ``skipped``: matching ones on
    devices the caller may not change."""
    if (body.interfaces is None) == (body.all_matching is None):
        raise HTTPException(status_code=400, detail="Give either interfaces or all_matching")
    skipped = 0
    if body.all_matching is not None:
        rows = await _down_interface_rows(request, body.all_matching)
        if len(rows) > body.all_matching.expected:
            raise HTTPException(
                status_code=409, detail="More interfaces match now than you confirmed. Check the list and try again."
            )
        writable = await readable_host_ids(request, write=True)
        targets = [(r["host_id"], r["if_name"]) for r in rows if writable is None or r["host_id"] in writable]
        skipped = len(rows) - len(targets)
        if len(targets) > down_interfaces.MAX_CHANGES:
            raise HTTPException(status_code=400, detail="Too many interfaces at once; narrow the filters")
    else:
        targets = [(t.host_id, t.if_name) for t in body.interfaces or []]
        await require_hosts(request, [host_id for host_id, _ in targets], write=True)
        known = {int(h["id"]) for h in await db.get_hosts_by_ids(list({h for h, _ in targets}))}
        targets = [t for t in targets if t[0] in known]
    session = _get_session(request)
    user = session["user"] if session else ""
    try:
        undo = await down_interfaces.set_choice(body.action, targets, updated_by=user)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _interface_choices_changed()
    await _audit(
        "monitoring",
        "interface_choice.bulk_updated",
        user=user,
        detail=f"action={body.action} changed={len(undo)} skipped={skipped}",
        correlation_id=_corr_id(request),
    )
    return {"changed": len(undo), "skipped": skipped, "undo": undo}


@router.post("/api/monitoring/interfaces/down/undo")
@scoped("hosts")
async def undo_down_interface_choice(body: DownInterfaceUndoBody, request: Request):
    """Put back what a choice changed, where nothing changed it since."""
    await require_hosts(request, [c.host_id for c in body.changes], write=True)
    known = {int(h["id"]) for h in await db.get_hosts_by_ids(list({c.host_id for c in body.changes}))}
    session = _get_session(request)
    user = session["user"] if session else ""
    try:
        restored, left = await down_interfaces.undo_changes(
            [c.model_dump() for c in body.changes if c.host_id in known], updated_by=user
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _interface_choices_changed()
    await _audit(
        "monitoring",
        "interface_choice.bulk_undone",
        user=user,
        detail=f"restored={restored} left={left}",
        correlation_id=_corr_id(request),
    )
    return {"restored": restored, "left": left}


# ── IPsec peers tracked by the SNMP tunnel read (netcontrol/ipsec_health.py) ─


@router.get("/api/monitoring/hosts/{host_id}/ipsec-peers")
@scoped("host")
async def get_ipsec_peers(host_id: int, request: Request):
    """The IPsec peers the tunnel read tracks on a host: seen up, configured
    or no longer tracked."""
    await _require_critical_host(request, host_id)
    host = await db.get_host(host_id) or {}
    # Whether the host's device type reads the tunnels (IOS, IOS XE, ASA, FTD).
    applies = any(ipsec_health.KIND in chain.kinds for chain in health_checks.plan_for_device(host.get("device_type")))
    if not applies:
        return {"host_id": host_id, "applies": False, "peers": []}
    await health_memory.ensure_loaded()
    peers = ipsec_health.peers_listing(host_id, await ipsec_health.configured_peers(host_id))
    return {"host_id": host_id, "applies": True, "peers": peers}


@router.delete("/api/monitoring/hosts/{host_id}/ipsec-peers/{peer}")
@scoped("host")
async def forget_ipsec_peer(host_id: int, peer: str, request: Request):
    """Stop tracking an IPsec peer removed on purpose: it is forgotten and
    ignored until it is seen up again, and its open alert resolves."""
    await _require_critical_host(request, host_id, write=True)
    # Loaded first: a load after the forget would put the peer back.
    await health_memory.ensure_loaded()
    if not ipsec_health.forget_peer(host_id, peer):
        raise HTTPException(status_code=400, detail="The peer must be an IPv4 or IPv6 address")
    await health_memory.flush(host_id)
    resolved = await db.resolve_monitoring_alerts(
        ipsec_health.alert_key(host_id, peer), f"{db.AUTO_RESOLVED} (peer no longer tracked)", notify=False
    )
    await _audit(
        "monitoring",
        "ipsec_peer.forgotten",
        user=_session_user(request),
        detail=f"host_id={host_id} peer={ipsec_health.address_of_index(ipsec_health.peer_index(peer))}",
        correlation_id=_corr_id(request),
    )
    return {"host_id": host_id, "peer": peer, "alerts_resolved": resolved}


# ── Alert Suppressions CRUD ──────────────────────────────────────────────────


@router.get("/api/monitoring/suppressions")
@scoped("list")
async def list_alert_suppressions(request: Request, active_only: bool = Query(default=False)):
    return await filter_rows(MONITORING_RULE.name, await db.get_alert_suppressions(active_only), request)


@router.post("/api/monitoring/suppressions", status_code=201)
@scoped("create")
async def create_alert_suppression_endpoint(body: dict, request: Request):
    await require_new_row(
        request, MONITORING_RULE.name, {"host_id": body.get("host_id"), "group_id": body.get("group_id")}
    )
    session = _get_session(request)
    user = session["user"] if session else ""
    if not body.get("ends_at"):
        raise HTTPException(status_code=400, detail="ends_at is required")
    # A window that ends at or before its start never suppresses anything.
    # Without starts_at the window starts now, and an already-ended window is
    # still accepted (it is listed as expired).
    recurrence = str(body.get("recurrence") or "none")
    if recurrence not in RECURRENCES:
        raise HTTPException(status_code=400, detail=f"recurrence must be one of: {', '.join(RECURRENCES)}")
    try:
        weekday_mask = int(body.get("weekday_mask") or 0)
    except TypeError, ValueError:
        raise HTTPException(status_code=400, detail="weekday_mask must be a number")
    if recurrence == "weekly" and not (weekday_mask & 0x7F):
        raise HTTPException(status_code=400, detail="weekly recurrence requires weekday_mask != 0")
    # A repeating suppression repeats its first occurrence starts_at..ends_at.
    if recurrence != "none" and not body.get("starts_at"):
        raise HTTPException(status_code=400, detail="starts_at is required for a repeating suppression")
    if body.get("starts_at"):
        try:
            window_ok = _parse_iso(str(body["ends_at"])) > _parse_iso(str(body["starts_at"]))
        except ValueError:
            raise HTTPException(status_code=400, detail="starts_at and ends_at must be valid timestamps")
        if not window_ok:
            raise HTTPException(status_code=400, detail="ends_at must be after starts_at")
    sup_id = await db.create_alert_suppression(
        name=body.get("name", ""),
        ends_at=body["ends_at"],
        host_id=body.get("host_id"),
        group_id=body.get("group_id"),
        metric=body.get("metric", ""),
        reason=body.get("reason", ""),
        starts_at=body.get("starts_at", ""),
        created_by=user,
        recurrence=recurrence,
        weekday_mask=weekday_mask,
    )
    await _audit(
        "monitoring",
        "suppression.created",
        user=user,
        detail=(
            f"suppression_id={sup_id} name='{body.get('name', '')}' ends_at={body['ends_at']} recurrence={recurrence}"
        ),
        correlation_id=_corr_id(request),
    )
    return {"id": sup_id}


@router.delete("/api/monitoring/suppressions/{suppression_id}")
@scoped("rule")
async def delete_alert_suppression_endpoint(suppression_id: int, request: Request):
    if (await request_scope(request)).restricted:
        found = next((s for s in await db.get_alert_suppressions() if int(s["id"]) == suppression_id), None)
        await require_rule_change(request, found, {}, not_found="Suppression not found")
    await db.delete_alert_suppression(suppression_id)
    session = _get_session(request)
    await _audit(
        "monitoring",
        "suppression.deleted",
        user=session["user"] if session else "",
        detail=f"suppression_id={suppression_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Bulk Alert Operations ────────────────────────────────────────────────────


@router.post("/api/monitoring/alerts/bulk-acknowledge")
@scoped("hosts")
async def bulk_acknowledge_alerts_endpoint(body: dict, request: Request):
    """Acknowledge many alerts; a caller limited by object scope acknowledges
    only the alerts of hosts it may change (the others are skipped and not
    counted)."""
    alert_ids = body.get("alert_ids", [])
    if not alert_ids:
        raise HTTPException(status_code=400, detail="alert_ids required")
    if not isinstance(alert_ids, list) or len(alert_ids) > 1000:
        raise HTTPException(status_code=400, detail="alert_ids must be a list of at most 1000 IDs")
    expires = _expiry_minutes(body.get("expires_minutes"))
    session = _get_session(request)
    user = session["user"] if session else ""
    count = await db.bulk_acknowledge_alerts(
        alert_ids, user, host_ids=await readable_host_ids(request, write=True), expires_minutes=expires
    )
    await _audit(
        "monitoring",
        "alerts.bulk_acknowledged",
        user=user,
        detail=f"count={count} ids={alert_ids[:10]} expires_minutes={expires or 0}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "acknowledged": count}


def _expiry_minutes(value: Any) -> int | None:
    """An acknowledgement's ``expires_minutes`` from a request body: None or
    a whole number from 0 to ``db.MAX_ACK_EXPIRY_MINUTES``; 400 otherwise."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= db.MAX_ACK_EXPIRY_MINUTES:
        raise HTTPException(
            status_code=400,
            detail=f"expires_minutes must be a whole number from 0 to {db.MAX_ACK_EXPIRY_MINUTES}",
        )
    return value


@router.post("/api/monitoring/alerts/bulk-resolve")
@scoped("hosts")
async def bulk_resolve_alerts_endpoint(body: dict, request: Request):
    """Resolve many open or acknowledged alerts as the caller; a caller
    limited by object scope resolves only the alerts of hosts it may change
    (the others are skipped and not counted)."""
    alert_ids = body.get("alert_ids", [])
    if not alert_ids:
        raise HTTPException(status_code=400, detail="alert_ids required")
    if (
        not isinstance(alert_ids, list)
        or len(alert_ids) > 1000
        or not all(isinstance(i, int) and not isinstance(i, bool) for i in alert_ids)
    ):
        raise HTTPException(status_code=400, detail="alert_ids must be a list of at most 1000 IDs")
    user = _session_user(request)
    count = await db.resolve_alerts_by_operator(alert_ids, user, host_ids=await readable_host_ids(request, write=True))
    await _audit(
        "monitoring",
        "alerts.bulk_resolved",
        user=user,
        detail=f"count={count} ids={alert_ids[:10]}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "resolved": count}


class AlertFilterBody(BaseModel):
    """The filters of the alert list (``GET /api/monitoring/alerts``) a
    request on every matching alert applies; every one optional."""

    host_id: int | None = None
    severity: str | None = Field(default=None, max_length=32)
    q: str = Field(default="", max_length=200)
    metric: str | None = Field(default=None, max_length=200)
    source: str = Field(default="", max_length=32, pattern=r"^[a-z0-9_-]*$")
    rule_id: int | None = Field(default=None, ge=1)
    owner: str | None = Field(default=None, max_length=150)
    subject_kind: str = Field(default="", pattern=_ALERT_SUBJECT_PATTERN)
    subject_ref: str = Field(default="", max_length=db.SUBJECT_REF_MAX)
    group_by: str = Field(default="", pattern=_ALERT_GROUP_BY_PATTERN)
    group_key: str = Field(default="", max_length=_ALERT_GROUP_KEY_MAX)


class AlertMatchFilter(AlertFilterBody):
    """What an acknowledge-matching request takes."""

    expires_minutes: int | None = Field(default=None, ge=0, le=db.MAX_ACK_EXPIRY_MINUTES)


class AlertResolveMatching(AlertFilterBody):
    """What a resolve-matching request takes. ``preview`` only counts;
    ``max_id`` (from the preview) leaves out alerts raised after it."""

    state: str = Field(default="", pattern=_ALERT_STATE_PATTERN)
    preview: bool = False
    max_id: int | None = Field(default=None, ge=0)


async def _matching_filter(body: AlertFilterBody, request: Request) -> dict[str, Any]:
    """The request's filters and the caller's writable object scope as the
    keywords of the matching-alert queries."""
    return {
        "host_id": body.host_id,
        "severity": body.severity or None,
        "search": body.q,
        "metric": body.metric or None,
        "source": body.source,
        "rule_id": body.rule_id,
        "owner": body.owner,
        **await _alert_subject_filter(body.subject_kind, body.subject_ref),
        **_alert_group_filter(body.group_by, body.group_key),
        **await group_filter(request, write=True),
    }


def _filters_used(body: AlertFilterBody, *skip: str) -> str:
    """The filters of a request, for its audit entry."""
    used = " ".join(
        f"{key}={value!r}" for key, value in body.model_dump().items() if key not in skip and value not in (None, "")
    )
    return used or "none"


@router.post("/api/monitoring/alerts/acknowledge-matching")
@scoped("hosts")
async def acknowledge_matching_alerts_endpoint(body: AlertMatchFilter, request: Request):
    """Acknowledge every unacknowledged alert the list's filters match, on
    every page (``bulk-acknowledge`` takes the ids of one page). A caller
    limited by object scope acknowledges only the alerts of hosts it may
    change; the others are skipped and not counted. No filter: every open
    alert the caller may change (the UI confirms first)."""
    session = _get_session(request)
    user = session["user"] if session else ""
    count, change_id = await db.acknowledge_matching_alerts(
        user, expires_minutes=body.expires_minutes, **await _matching_filter(body, request)
    )
    await _audit(
        "monitoring",
        "alerts.matching_acknowledged",
        user=user,
        detail=f"count={count} filters: {_filters_used(body)}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "acknowledged": count, "change_id": change_id}


@router.post("/api/monitoring/alerts/resolve-matching")
@scoped("hosts")
async def resolve_matching_alerts_endpoint(body: AlertResolveMatching, request: Request):
    """Resolve every open or acknowledged alert the list's filters match, on
    every page, as ``bulk-resolve`` resolves the ids of one page. Object scope
    as ``acknowledge-matching``. With ``preview`` nothing changes: the answer
    is how many would be resolved and the ``max_id`` to send back."""
    filters = await _matching_filter(body, request)
    if body.preview:
        count, newest = await db.count_resolvable_alerts(body.state, **filters)
        return {"ok": True, "matching": count, "max_id": newest}
    user = _session_user(request)
    count, change_id = await db.resolve_matching_alerts(user, body.state, max_id=body.max_id, **filters)
    await _audit(
        "monitoring",
        "alerts.matching_resolved",
        user=user,
        detail=f"count={count} filters: {_filters_used(body, 'preview', 'max_id')}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, "resolved": count, "change_id": change_id}


@router.get("/api/monitoring/alert-changes")
@scoped("list")
async def list_alert_bulk_changes(request: Request):
    """The bulk acknowledges and resolves the caller can still undo, newest
    first, with what an undo of each would restore and leave."""
    return {"changes": await db.get_alert_bulk_changes(**await group_filter(request, write=True))}


@router.post("/api/monitoring/alert-changes/{change_id}/undo")
@scoped("hosts")
async def undo_alert_bulk_change_endpoint(change_id: int, request: Request):
    """Give the alerts a bulk acknowledge or resolve changed the state they
    had before. Alerts the caller may not change, or changed since (by their
    source or a user), stay as they are. No notice is sent."""
    result = await db.undo_alert_bulk_change(change_id, **await group_filter(request, write=True))
    if result is None:
        raise HTTPException(status_code=404, detail="Change not found")
    action = result.pop("action")
    await _audit(
        "monitoring",
        "alerts.bulk_change_undone",
        user=_session_user(request),
        detail=f"change={change_id} action={action} " + " ".join(f"{k}={v}" for k, v in result.items()),
        correlation_id=_corr_id(request),
    )
    return {"ok": True, **result}


# Topology source types and tracked entity types (query parameter patterns).
_TOPOLOGY_PROVIDER_RE = r"^(meraki|cato|fmc|panorama|appgate|opnsense|vsphere|bigip|cisco_sdwan|cisco_aci|hyperv|aws|azure|gcp)$"
_TOPOLOGY_ENTITY_RE = rf"^({'|'.join(TOPOLOGY_ENTITY_TYPES)})$"


# ── SLA Dashboard Routes ─────────────────────────────────────────────────────


@router.get("/api/sla/summary")
@scoped("list")
async def sla_summary(
    request: Request,
    group_id: int | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
):
    return await db.get_sla_summary(group_id, days, **await group_filter(request))


# The SLA list as a CSV: one column per thing the list shows.
_SLA_CSV_COLUMNS = (
    "Hostname",
    "IP address",
    "Period (days)",
    "Uptime (%)",
    "Unknown time (seconds)",
    "Down time (seconds)",
    "Average latency (ms)",
    "Jitter (ms)",
    "Average packet loss (%)",
    "SLA status",
)
_SLA_STATUS_LABELS = {"met": "Met", "warn": "At risk", "breach": "Missed", "no_data": "No data"}


def _sla_csv_row(host: dict, days: int) -> list[Any]:
    return [
        host.get("hostname"),
        host.get("ip_address"),
        days,
        host.get("uptime_pct"),
        host.get("unknown_seconds"),
        host.get("down_seconds"),
        host.get("avg_latency_ms"),
        host.get("jitter_ms"),
        host.get("avg_packet_loss_pct"),
        _SLA_STATUS_LABELS.get(host.get("sla_status") or "", "No targets"),
    ]


@router.get("/api/sla/summary/export")
@scoped("list")
async def sla_summary_export(
    request: Request,
    group_id: int | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
    q: str = Query(default="", max_length=200),
):
    """The SLA list as a CSV file: the devices of ``GET /api/sla/summary``
    (same ``group_id`` and ``days``) the caller may read, narrowed to those
    whose name or address holds ``q`` (the list's search), in the list's
    order, with the columns the list shows."""
    summary = await db.get_sla_summary(group_id, days, **await group_filter(request))
    needle = q.strip().lower()
    hosts = [
        h
        for h in summary["hosts"]
        if not needle or needle in (h.get("hostname") or "").lower() or needle in (h.get("ip_address") or "").lower()
    ]
    csv_text = await asyncio.to_thread(csv_document, _SLA_CSV_COLUMNS, [_sla_csv_row(h, days) for h in hosts])
    return StreamingResponse(
        io.StringIO(csv_text),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=sla.csv"},
    )


@router.get("/api/sla/compliance")
@scoped("list")
async def sla_compliance(
    request: Request,
    group_id: int | None = Query(default=None),
    host_id: int | None = Query(default=None),
    target_id: int | None = Query(default=None),
    scope: Literal["hosts", "topology"] = Query(default="hosts"),
    provider: str | None = Query(default=None, pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int | None = Query(default=None),
    entity_type: str | None = Query(default=None, pattern=_TOPOLOGY_ENTITY_RE),
    entity_id: str | None = Query(default=None, max_length=500),
):
    """Latest server-side evaluation of every SLA target for every host it
    applies to (``group_id`` includes the group's sub-groups). With
    ``scope=topology``: of every topology target for every tracked entity it
    applies to (filtered by ``provider``, ``org_ref``, ``entity_type``,
    ``entity_id``), worst first."""
    if scope == "topology":
        rows = await db.get_topology_sla_compliance(
            provider=provider, org_ref=org_ref, entity_type=entity_type, entity_id=entity_id, target_id=target_id
        )
        return await _filter_topology_rows(request, rows)
    return await db.get_sla_compliance(
        group_id=group_id, host_id=host_id, target_id=target_id, **await group_filter(request)
    )


@router.get("/api/sla/compliance/history")
@scoped("list")
async def sla_compliance_history(
    request: Request,
    target_id: int | None = Query(default=None),
    host_id: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    scope: Literal["hosts", "topology"] = Query(default="hosts"),
    provider: str | None = Query(default=None, pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int | None = Query(default=None),
    entity_id: str | None = Query(default=None, max_length=500),
):
    """SLA status changes, newest first (``scope=topology``: of the targets
    of topology entities)."""
    if scope == "topology":
        rows = await db.get_topology_sla_compliance_history(
            target_id=target_id, provider=provider, org_ref=org_ref, entity_id=entity_id, limit=limit
        )
        return await _filter_topology_rows(request, rows)
    return await db.get_sla_compliance_history(
        target_id=target_id, host_id=host_id, limit=limit, **await group_filter(request)
    )


@router.get("/api/sla/host/{host_id}")
@scoped("host")
async def sla_host_detail(request: Request, host_id: int, days: int = Query(default=30, ge=1, le=365)):
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    return await db.get_sla_host_detail(host_id, days)


@router.get("/api/sla/targets")
@scoped("list")
async def sla_targets_list(
    request: Request,
    host_id: int | None = Query(default=None),
    group_id: int | None = Query(default=None),
):
    targets = await db.get_sla_targets(host_id, group_id)
    if (await request_scope(request)).unrestricted:
        return targets
    # Topology targets apply to integration entities, not inventory hosts.
    targets = [t for t in targets if not str(t.get("provider") or "").strip()]
    return await filter_rows(MONITORING_RULE.name, targets, request)


def _validate_sla_target_fields(body: dict) -> dict:
    """Validated ``metric`` / ``window_days`` / threshold fields present in
    ``body`` (HTTP 400 for a bad value)."""
    out: dict = {}
    if "metric" in body:
        if body["metric"] not in _SLA_VALUE_KEYS:
            raise HTTPException(status_code=400, detail=f"metric must be one of: {', '.join(_SLA_VALUE_KEYS)}")
        out["metric"] = body["metric"]
    for key in ("target_value", "warning_value"):
        if key in body:
            try:
                out[key] = float(body[key])
            except ValueError, TypeError:
                raise HTTPException(status_code=400, detail="target_value and warning_value must be valid numbers")
    if "window_days" in body and body["window_days"] is not None:
        try:
            window_days = int(body["window_days"])
        except ValueError, TypeError:
            window_days = 0
        if not 1 <= window_days <= _SLA_WINDOW_DAYS_MAX:
            raise HTTPException(
                status_code=400, detail=f"window_days must be a whole number from 1 to {_SLA_WINDOW_DAYS_MAX}"
            )
        out["window_days"] = window_days
    out.update(_validate_sla_target_scope(body))
    return out


def _validate_sla_target_scope(body: dict) -> dict:
    """The topology scope fields present in ``body``: ``provider`` (a target
    of topology entities instead of hosts; ``""`` for hosts), ``org_ref``,
    ``entity_type`` and ``entity_id`` (HTTP 400 for a bad value, or for a
    provider combined with a host or group)."""
    out: dict = {}
    provider = str(body.get("provider") or "").strip()
    if "provider" in body:
        if provider and not re.fullmatch(_TOPOLOGY_PROVIDER_RE, provider):
            raise HTTPException(status_code=400, detail="provider must be a topology source type (e.g. opnsense)")
        out["provider"] = provider
    if provider and (body.get("host_id") is not None or body.get("group_id") is not None):
        raise HTTPException(status_code=400, detail="A target of topology entities has no host_id or group_id")
    if body.get("org_ref") is not None:
        try:
            out["org_ref"] = int(body["org_ref"])
        except ValueError, TypeError:
            raise HTTPException(status_code=400, detail="org_ref must be a whole number")
    if "entity_type" in body:
        entity_type = str(body.get("entity_type") or "").strip()
        if entity_type and not re.fullmatch(_TOPOLOGY_ENTITY_RE, entity_type):
            raise HTTPException(status_code=400, detail="entity_type is not a tracked entity type")
        out["entity_type"] = entity_type
    if "entity_id" in body:
        entity_id = str(body.get("entity_id") or "").strip()
        if len(entity_id) > 500:
            raise HTTPException(status_code=400, detail="entity_id is too long")
        out["entity_id"] = entity_id
    return out


def _check_aci_target(target: dict) -> None:
    if target.get("provider") == aci_metrics.PROVIDER and (
        target.get("metric") != "uptime"
        or target.get("entity_type") not in (None, "", "device", "link", "uplink", "tunnel", "peering")
    ):
        raise HTTPException(status_code=400, detail="Cisco ACI supports uptime targets for devices and connections.")


@router.post("/api/sla/targets", status_code=201)
@scoped("create")
async def sla_target_create(body: dict, request: Request):
    await require_new_row(
        request, MONITORING_RULE.name, {"host_id": body.get("host_id"), "group_id": body.get("group_id")}
    )
    session = _get_session(request)
    user = session["user"] if session else ""
    if not body.get("name") or not body.get("metric"):
        raise HTTPException(status_code=400, detail="name and metric required")
    fields = _validate_sla_target_fields({"target_value": 99.9, "warning_value": 99.0, "window_days": 30, **body})
    _check_aci_target(fields)
    target_id = await db.create_sla_target(
        name=body["name"],
        metric=fields["metric"],
        target_value=fields["target_value"],
        warning_value=fields["warning_value"],
        host_id=body.get("host_id"),
        group_id=body.get("group_id"),
        created_by=user,
        window_days=fields["window_days"],
        provider=fields.get("provider", ""),
        org_ref=fields.get("org_ref"),
        entity_type=fields.get("entity_type", ""),
        entity_id=fields.get("entity_id", ""),
    )
    await _audit(
        "sla",
        "target.created",
        user=user,
        detail=f"target_id={target_id} name='{body['name']}' metric={body['metric']}",
        correlation_id=_corr_id(request),
    )
    return {"id": target_id}


@router.put("/api/sla/targets/{target_id}")
@scoped("rule")
async def sla_target_update(target_id: int, body: dict, request: Request):
    target = await require_rule_change(
        request, await _require_sla_target(request, target_id), body, not_found=_TARGET_NOT_FOUND
    )
    fields = _validate_sla_target_fields(body)
    merged = {**target, **body, **fields}
    _check_aci_target(merged)
    if str(merged.get("provider") or "").strip() and (
        merged.get("host_id") is not None or merged.get("group_id") is not None
    ):
        raise HTTPException(status_code=400, detail="A target of topology entities has no host_id or group_id")
    await db.update_sla_target(target_id, **{**body, **fields})
    session = _get_session(request)
    await _audit(
        "sla",
        "target.updated",
        user=session["user"] if session else "",
        detail=f"target_id={target_id}",
        correlation_id=_corr_id(request),
    )
    return await db.get_sla_target(target_id)


@router.delete("/api/sla/targets/{target_id}")
@scoped("rule")
async def sla_target_delete(target_id: int, request: Request):
    target = await _require_sla_target(request, target_id, write=True)
    await db.delete_sla_target(target_id)
    session = _get_session(request)
    await _audit(
        "sla",
        "target.deleted",
        user=session["user"] if session else "",
        detail=f"target_id={target_id} name='{target.get('name', '')}'",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Availability Tracking Routes ─────────────────────────────────────────────


@router.get("/api/availability/summary")
@scoped("list")
async def availability_summary_api(
    request: Request,
    group_id: int | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
):
    return await db.get_availability_summary(group_id, days, **await group_filter(request))


# The Availability list as a CSV: one column per thing the list shows.
_AVAILABILITY_CSV_COLUMNS = (
    "Hostname",
    "IP address",
    "Period (days)",
    "State",
    "Uptime (%)",
    "Unknown time (seconds)",
    "Down time (seconds)",
    "Outages",
    "Last outage started",
    "Last outage ended",
)


def _availability_csv_row(host: dict, days: int) -> list[Any]:
    last = host.get("last_outage") or {}
    return [
        host.get("hostname"),
        host.get("ip_address"),
        days,
        host.get("current_state"),
        host.get("uptime_pct"),
        host.get("unknown_seconds"),
        host.get("down_seconds"),
        host.get("outage_count"),
        last.get("down_at"),
        last.get("up_at"),
    ]


@router.get("/api/availability/summary/export")
@scoped("list")
async def availability_summary_export(
    request: Request,
    group_id: int | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
):
    """The Availability list as a CSV file: the devices of
    ``GET /api/availability/summary`` (same ``group_id`` and ``days``) the
    caller may read, in the list's order, with the columns the list shows."""
    summary = await db.get_availability_summary(group_id, days, **await group_filter(request))
    csv_text = await asyncio.to_thread(
        csv_document, _AVAILABILITY_CSV_COLUMNS, [_availability_csv_row(h, days) for h in summary["hosts"]]
    )
    return StreamingResponse(
        io.StringIO(csv_text),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=availability.csv"},
    )


@router.get("/api/availability/transitions")
@scoped("list")
async def availability_transitions_api(
    request: Request,
    host_id: int | None = Query(default=None),
    group_id: int | None = Query(default=None),
    entity_type: str | None = Query(default=None),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    days: int | None = Query(default=None, ge=1, le=365),
    limit: int = Query(default=500, ge=1, le=10000),
):
    """Host and interface state changes, newest first. ``start`` and ``end``
    are ISO 8601 times (both kept; no offset: UTC); 400 for anything else."""
    return {
        "transitions": await db.get_availability_transitions(
            host_id=host_id,
            entity_type=entity_type,
            start=time_param(start, "start") if start else None,
            end=time_param(end, "end") if end else None,
            limit=limit,
            group_id=group_id,
            days=days,
            **await group_filter(request),
        )
    }


@router.get("/api/availability/outages")
@scoped("list")
async def availability_outages_api(
    request: Request,
    host_id: int | None = Query(default=None),
    group_id: int | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=200, ge=1, le=10000),
):
    return {
        "outages": await db.get_outage_history(
            host_id=host_id,
            group_id=group_id,
            days=days,
            limit=limit,
            **await group_filter(request),
        )
    }


@router.get("/api/availability/topology/summary")
@scoped("list")
async def topology_availability_summary_api(
    request: Request,
    provider: str | None = Query(default=None, pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int | None = Query(default=None),
    entity_type: str | None = Query(default=None, pattern=_TOPOLOGY_ENTITY_RE),
    days: int = Query(default=30, ge=1, le=365),
):
    """Uptime of the devices, sites, uplinks, tunnels, VPN connections,
    circuits, peerings and links that integrations collect. Each entity also
    carries the window means of the latency, jitter and loss its vendor
    reports (``null`` when none: OPNsense gateways, Meraki uplinks and Cato
    WAN links report them), of its
    traffic in / out in bits per second (``avg_in_bps`` / ``avg_out_bps``,
    ``null`` when none; for example, BIG-IP pools and virtual servers),
    ``alerting`` (an unresolved alert the caller reads is about it) and
    ``sla_status``, the worst latest status of the SLA targets that apply
    to it (``null`` when none)."""
    host_ids = await readable_host_ids(request)
    summary = await db.get_topology_availability_summary(provider, org_ref, entity_type, days, host_ids=host_ids)
    await _add_topology_entity_facts(summary["entities"], days, provider, org_ref, entity_type)
    await _mark_alerting_entities(request, summary["entities"])
    # The root causes it is behind: only those the caller reads are named.
    await entity_root_cause.scope_behind(summary["entities"], host_ids)
    return summary


async def _mark_alerting_entities(request: Request, entities: list[dict]) -> None:
    """Set ``alerting`` on each entity: whether an unresolved alert the caller
    reads is about it."""
    by_key = {topology_tracking.entity_subject_ref(e): e for e in entities}
    for entity in entities:
        entity["alerting"] = False
    for row in await db.list_alert_subjects(state="unresolved", **await group_filter(request)):
        if found := _alert_entity(row, by_key):
            found["alerting"] = True


_SLA_STATUS_RANK = {"breach": 3, "warn": 2, "met": 1, "no_data": 0}


async def _add_topology_entity_facts(
    entities: list[dict],
    days: int,
    provider: str | None,
    org_ref: int | None,
    entity_type: str | None,
    entity_id: str | None = None,
) -> list[dict]:
    """Add to each entity of the availability summary the window means of
    what its vendor measures and ``sla_status``, the worst latest status of
    the SLA targets that apply to it. Returns the SLA rows read."""
    metrics = await db.get_topology_entity_metric_values(
        days, provider=provider, org_ref=org_ref, entity_type=entity_type, entity_id=entity_id
    )
    # The entities with a value by metric name (a vSphere host's CPU, a datastore's space).
    measured = await db.list_topology_entities_with_values(
        days, provider=provider, org_ref=org_ref, entity_type=entity_type, entity_id=entity_id
    )
    sla_rows = await db.get_topology_sla_compliance(
        provider=provider, org_ref=org_ref, entity_type=entity_type, entity_id=entity_id
    )
    statuses: dict[tuple, list[str]] = {}
    for row in sla_rows:
        statuses.setdefault(_topology_key(row), []).append(row["status"])
    for entity in entities:
        key = _topology_key(entity)
        values = metrics["entities"].get(key) or {}
        for field in ("avg_latency_ms", "jitter_ms", "avg_packet_loss_pct", "avg_in_bps", "avg_out_bps"):
            entity[field] = values.get(field)
        entity["has_values"] = key in measured
        found = statuses.get(key)
        entity["sla_status"] = max(found, key=lambda s: _SLA_STATUS_RANK.get(s, 0)) if found else None
    return sla_rows


# Related alerts one entity's detail lists (newest first).
_ENTITY_ALERTS_LIMIT = 50


@router.get("/api/availability/topology/entity")
@scoped("entity")
async def topology_availability_entity_api(
    request: Request,
    provider: str = Query(pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int = Query(),
    entity_type: str = Query(pattern=_TOPOLOGY_ENTITY_RE),
    entity_id: str = Query(min_length=1, max_length=500),
    days: int = Query(default=7, ge=1, le=365),
):
    """One tracked entity of an integration, for its detail view: its row
    of the availability summary (state, the vendor's ``raw_status``,
    ``behind``: the root causes it is down behind, the mute, the uptime and
    measurements of the period, ``sla_status``), ``sla``: the latest
    evaluation of each SLA target that applies to it, ``host``: the
    inventory device it is matched to (``{id, hostname, ip_address}`` or
    null), and ``alerts``: its state, failover, expiry and SLA alerts and
    the vendor feed alerts about it (``subject_kind`` ``entity``), newest
    first. 404 when unknown or out of the caller's scope. Its outages and
    state changes are the outages and transitions lists with ``entity_id``."""
    host_ids = await readable_host_ids(request)
    summary = await db.get_topology_availability_summary(
        provider, org_ref, entity_type, days, host_ids=host_ids, entity_id=entity_id
    )
    entity = next(iter(summary["entities"]), None)
    if entity is None:
        raise HTTPException(status_code=404, detail=_ENTITY_NOT_FOUND)
    sla = await _add_topology_entity_facts([entity], days, provider, org_ref, entity_type, entity_id)
    await entity_root_cause.scope_behind([entity], host_ids)
    host = await db.get_host(int(entity["host_id"])) if entity.get("host_id") else None
    alerts = await db.get_monitoring_alerts(
        limit=_ENTITY_ALERTS_LIMIT,
        subject_kind="entity",
        subject_ref=topology_tracking.entity_subject_ref(entity),
        **await group_filter(request),
    )
    return {
        "period_days": summary["period_days"],
        "window_start": summary["window_start"],
        "window_end": summary["window_end"],
        "entity": entity,
        "sla": [
            {
                k: row.get(k)
                for k in (
                    "target_id",
                    "target_name",
                    "metric",
                    "value",
                    "target_value",
                    "warning_value",
                    "status",
                    "sample_count",
                    "window_days",
                    "window_start",
                    "window_end",
                    "evaluated_at",
                    "status_since",
                )
            }
            for row in sla
        ],
        "host": (
            {"id": int(host["id"]), "hostname": host.get("hostname") or "", "ip_address": host.get("ip_address") or ""}
            if host
            else None
        ),
        "alerts": alerts,
    }


@router.get("/api/availability/topology/metrics")
@scoped("entity")
async def topology_availability_metrics_api(
    request: Request,
    provider: str = Query(pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int = Query(),
    entity_type: str = Query(pattern=_TOPOLOGY_ENTITY_RE),
    entity_id: str = Query(min_length=1, max_length=500),
    days: int = Query(default=7, ge=1, le=365),
    limit: int = Query(default=5000, ge=1, le=50000),
):
    """The latency, jitter, loss and traffic history of one tracked entity
    (an OPNsense gateway uplink; an OPNsense tunnel or OpenVPN server for
    traffic, ``in_bps`` / ``out_bps``): the raw samples still retained, one
    row per day from the daily rollups (which outlive the raw retention),
    and the window means. ``values``: what a source measures of the entity
    by metric name (a vSphere host's, virtual machine's or datastore's CPU,
    memory, storage, disk latency and traffic; a Hyper-V server's or virtual
    machine's CPU and memory; a BIG-IP service's connections and a BIG-IP
    appliance's CPU, memory, disk, power supply, fan, temperature and
    interface readings; Cisco ACI fabric, tenant and endpoint group health scores), one entry per metric with
    its ``label`` and ``unit``, its raw ``samples`` (a ``value`` of null:
    the collection at that time did not read it, a gap) and its ``daily``
    rollups."""
    keys = await _topology_keys(request)
    if keys is not None and (provider, org_ref, entity_type, entity_id) not in keys:
        raise HTTPException(status_code=404, detail=_ENTITY_NOT_FOUND)
    history = await db.get_topology_entity_metric_history(provider, org_ref, entity_type, entity_id, days, limit=limit)
    stored = await db.get_topology_entity_value_history(provider, org_ref, entity_type, entity_id, days, limit=limit)
    history["values"] = [
        {"metric": metric, "label": described.label, "unit": described.unit, **stored[metric]}
        for metric, described in (
            vsphere_metrics.METRICS | hyperv_metrics.METRICS | bigip_availability.METRICS | bigip_metrics.METRICS
            | aci_metrics.METRICS
        ).items()
        if metric in stored
    ]
    return history


@router.get("/api/availability/topology/transitions")
@scoped("list")
async def topology_availability_transitions_api(
    request: Request,
    provider: str | None = Query(default=None, pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int | None = Query(default=None),
    entity_type: str | None = Query(default=None, pattern=_TOPOLOGY_ENTITY_RE),
    entity_id: str | None = Query(default=None, max_length=500),
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=500, ge=1, le=10000),
):
    return {
        "transitions": await db.get_topology_transitions(
            provider=provider,
            org_ref=org_ref,
            entity_type=entity_type,
            entity_id=entity_id,
            days=days,
            limit=limit,
            host_ids=await readable_host_ids(request),
        )
    }


@router.get("/api/availability/topology/outages")
@scoped("list")
async def topology_availability_outages_api(
    request: Request,
    provider: str | None = Query(default=None, pattern=_TOPOLOGY_PROVIDER_RE),
    org_ref: int | None = Query(default=None),
    entity_type: str | None = Query(default=None, pattern=_TOPOLOGY_ENTITY_RE),
    entity_id: str | None = Query(default=None, max_length=500),
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=200, ge=1, le=10000),
    include_muted: bool = Query(default=True),
):
    """The down intervals of the tracked entities, newest first. Each says
    whether a mute covers its entity now (``muted``); ``include_muted``
    false leaves those out before ``limit`` is applied."""
    return {
        "outages": await db.get_topology_outages(
            provider=provider,
            org_ref=org_ref,
            entity_type=entity_type,
            entity_id=entity_id,
            days=days,
            limit=limit,
            host_ids=await readable_host_ids(request),
            include_muted=include_muted,
        )
    }


# Mutes of topology entities: same gate as acknowledging an alert.
_MUTE_REASON_MAX = 500
# Most targets or ids one bulk mute or unmute takes.
_MUTE_BULK_MAX = 500
_TOPOLOGY_ENTITY_OR_EMPTY_RE = _TOPOLOGY_ENTITY_RE.replace("^(", "^(|", 1)


class TopologyMuteCreate(BaseModel):
    provider: str = Field(pattern=_TOPOLOGY_PROVIDER_RE)
    org_ref: int
    scope: Literal["entity", "site"]
    entity_type: str = Field(default="", pattern=_TOPOLOGY_ENTITY_OR_EMPTY_RE)
    entity_id: str = Field(default="", max_length=500)
    site: str = Field(default="", max_length=200)
    reason: str = ""


class TopologyMuteEntity(BaseModel):
    provider: str = Field(pattern=_TOPOLOGY_PROVIDER_RE)
    org_ref: int
    entity_type: str = Field(pattern=_TOPOLOGY_ENTITY_RE)
    entity_id: str = Field(min_length=1, max_length=500)


class TopologyMuteBulkCreate(BaseModel):
    reason: str = ""
    entities: list[TopologyMuteEntity] = Field(min_length=1, max_length=_MUTE_BULK_MAX)


class TopologyMuteBulkDelete(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=_MUTE_BULK_MAX)


def _mute_audit_detail(mute: dict) -> str:
    # The reason is free text: kept out of the audit detail.
    target = mute["entity_id"] or mute["site"]
    return f"{mute['provider']}:{mute['org_ref']} {mute['scope']} {mute['entity_type']}:{target}"


async def _audit_mutes(request: Request, action: str, mutes: list[dict]) -> None:
    """One ``monitoring`` audit row per mute."""
    for mute in mutes:
        await _audit(
            "monitoring",
            action,
            user=_session_user(request),
            detail=_mute_audit_detail(mute),
            correlation_id=_corr_id(request),
        )


def _mute_reason(reason: str) -> str:
    """The trimmed reason of a mute; 400 unless 1 to 500 characters."""
    reason = reason.strip()
    if not 1 <= len(reason) <= _MUTE_REASON_MAX:
        raise HTTPException(status_code=400, detail=f"A reason of 1 to {_MUTE_REASON_MAX} characters is required")
    return reason


async def _require_mutes(request: Request, mutes: list[dict], *, not_found: str | None) -> list[dict]:
    """The ``mutes`` (stored or about to be) the caller may change, checked
    against its object scope once for all of them. An unrestricted caller
    may change every mute; a scoped caller only a mute of one entity
    matched to an inventory host it may change. With ``not_found``, a site
    mute (it covers entities beyond any inventory group) is a 403 and a
    mute of an entity the caller may not read a 404 ``not_found``. With
    ``not_found`` None, a mute it may not read (a site mute too) is left
    out of the result as if it did not exist. Either way, a mute it may
    read but not change is a 403 for the whole call."""
    keys = await _topology_keys(request)
    if keys is None:
        return list(mutes)
    if not_found is not None and any(m.get("scope") != "entity" for m in mutes):
        await refuse_scoped(request)
    visible = [m for m in mutes if m.get("scope") == "entity" and _topology_key(m) in keys]
    if not_found is not None and len(visible) < len(mutes):
        raise HTTPException(status_code=404, detail=not_found)
    if visible:
        writable = await _topology_keys(request, write=True) or set()
        if any(_topology_key(m) not in writable for m in visible):
            raise HTTPException(status_code=403, detail=READ_ONLY_DETAIL)
    return visible


async def _require_tracked(targets: list[dict]) -> None:
    """404 unless every target names a tracked entity. The states are read
    once per source (just the one row when a source has one target)."""
    wanted: dict[tuple[str, int], set[tuple[str, int, str, str]]] = {}
    for target in targets:
        key = _topology_key(target)
        wanted.setdefault(key[:2], set()).add(key)
    for (provider, org_ref), keys in wanted.items():
        if len(keys) == 1:
            ((_provider, _org_ref, entity_type, entity_id),) = keys
            rows = (
                await db.list_topology_entity_states(provider, org_ref, entity_type, entity_id=entity_id)
                if entity_type and entity_id
                else []
            )
        else:
            rows = await db.list_topology_entity_states(provider, org_ref)
        if not keys <= {_topology_key(r) for r in rows}:
            raise HTTPException(status_code=404, detail=_ENTITY_NOT_FOUND)


async def _acknowledge_muted(mutes: list[dict]) -> int:
    """Acknowledge as ``muted`` the open alerts the new ``mutes`` cover.
    ``mute_entities`` covers every mute of a mute's source, so it runs once
    per source."""
    acknowledged = 0
    for mute in {(m["provider"], int(m["org_ref"])): m for m in mutes}.values():
        acknowledged += await topology_tracking.mute_entities(mute)
    return acknowledged


@router.get("/api/availability/topology/mutes")
@scoped("list")
async def list_topology_mutes_api(request: Request):
    mutes = await db.list_topology_mutes()
    if (await request_scope(request)).restricted:
        mutes = [m for m in await _filter_topology_rows(request, mutes) if m.get("scope") == "entity"]
    return {"mutes": mutes}


@router.post("/api/availability/topology/mutes", status_code=201)
@scoped("entity")
async def create_topology_mute_api(body: TopologyMuteCreate, request: Request):
    """Mute one tracked entity, or every entity at one site, of one source.
    Its open alerts are acknowledged as ``muted``."""
    await _require_mutes(request, [body.model_dump()], not_found=_ENTITY_NOT_FOUND)
    reason = _mute_reason(body.reason)
    if body.scope == "entity":
        await _require_tracked([body.model_dump()])
    else:
        site = body.site.strip()
        rows = await db.list_topology_entity_states(body.provider, body.org_ref) if site else []
        if not any(str(r.get("site") or "") == site for r in rows):
            raise HTTPException(status_code=404, detail="No tracked entity is at that site")
    mute = await db.create_topology_mute(
        body.provider,
        body.org_ref,
        body.scope,
        entity_type=body.entity_type,
        entity_id=body.entity_id,
        site=body.site.strip(),
        reason=reason,
        created_by=_session_user(request),
    )
    acknowledged = await _acknowledge_muted([mute])
    await _audit_mutes(request, "topology.muted", [mute])
    return {"mute": mute, "acknowledged": acknowledged}


@router.post("/api/availability/topology/mutes/bulk", status_code=201)
@scoped("entity")
async def bulk_create_topology_mutes_api(body: TopologyMuteBulkCreate, request: Request):
    """Mute several tracked entities at once, all or none: nothing is
    stored unless every entity is tracked and, for a scoped caller, one it
    may change. An entity named twice is muted once. An entity already
    muted is skipped, so a repeated request keeps the existing mutes (id,
    reason, author) and audits nothing new; each returned mute says
    ``created``. Open alerts are acknowledged as ``muted`` once per source."""
    targets: dict[tuple[str, int, str, str], dict] = {}
    for entity in body.entities:
        target = {**entity.model_dump(), "scope": "entity"}
        targets.setdefault(_topology_key(target), target)
    wanted = list(targets.values())
    await _require_mutes(request, wanted, not_found=_ENTITY_NOT_FOUND)
    reason = _mute_reason(body.reason)
    await _require_tracked(wanted)
    mutes = await db.create_topology_mutes(wanted, reason=reason, created_by=_session_user(request), keep_existing=True)
    acknowledged = await _acknowledge_muted(mutes)
    await _audit_mutes(request, "topology.muted", [m for m in mutes if m["created"]])
    return {"mutes": mutes, "acknowledged": acknowledged}


@router.post("/api/availability/topology/mutes/bulk-delete")
@scoped("entity")
async def bulk_delete_topology_mutes_api(body: TopologyMuteBulkDelete, request: Request):
    """Unmute several mutes (entity or site scope) at once. An id that is
    gone, or a mute the caller may not see, is skipped; one it may see but
    not change refuses the whole request (403, nothing deleted). Nothing is
    raised retroactively."""
    mutes = await _require_mutes(request, await db.list_topology_mutes(ids=body.ids), not_found=None)
    deleted = set(await db.delete_topology_mutes([m["id"] for m in mutes]))
    gone = [m for m in mutes if m["id"] in deleted]
    await _audit_mutes(request, "topology.unmuted", gone)
    return {"ok": True, "deleted": len(gone)}


@router.delete("/api/availability/topology/mutes/{mute_id}")
@scoped("entity")
async def delete_topology_mute_api(mute_id: int, request: Request):
    """Unmute. Nothing is raised retroactively: an alert swallowed while
    muted counts as raised. A mute the caller may not see is not found."""
    mute = await db.get_topology_mute(mute_id)
    if mute is not None and not await _require_mutes(request, [mute], not_found=None):
        mute = None
    if mute is None or not await db.delete_topology_mute(mute_id):
        raise HTTPException(status_code=404, detail=_MUTE_NOT_FOUND)
    await _audit_mutes(request, "topology.unmuted", [mute])
    return {"ok": True}


# Not monitored rules (``routes.db.topology_rules``). They cover entities
# beyond any inventory group, so only an unrestricted caller may write one.
_RULE_NOT_FOUND = "Rule not found"
_RULE_PREVIEW_LIMIT = 50
_RULE_NAMES_LIMIT = 5
_RULE_PREVIEW_KEYS = (
    "provider",
    "org_ref",
    "org_name",
    "entity_type",
    "entity_id",
    "name",
    "site",
    "raw_status",
    "state",
    "state_since",
)
_DB_INT_MAX = 2**31 - 1


class TopologyRuleConditions(BaseModel):
    # An unknown field is refused: a misspelt condition would widen the rule.
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(default="", pattern=_TOPOLOGY_PROVIDER_RE.replace("^(", "^(|", 1))
    org_ref: int | None = Field(default=None, ge=0, le=_DB_INT_MAX)
    entity_type: str = Field(default="", pattern=_TOPOLOGY_ENTITY_OR_EMPTY_RE)
    raw_status: str = Field(default="", max_length=200)
    site: str = Field(default="", max_length=200)
    name_contains: str = Field(default="", max_length=200)
    down_days: int | None = None


class TopologyRuleBody(TopologyRuleConditions):
    reason: str = Field(default="", max_length=_MUTE_REASON_MAX)


class TopologyRuleEnabled(BaseModel):
    enabled: bool


def _rule_conditions(body: TopologyRuleConditions) -> dict:
    """The stored form of the conditions of ``body``; 400 when no rule can be
    made of them."""
    try:
        return db.clean_topology_rule_conditions(body.model_dump(exclude={"reason"}))
    except ValueError as exc:  # its messages name the condition only
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _rule_out(rule: dict) -> dict:
    return {**rule, "enabled": bool(rule["enabled"])}


def _rule_audit_conditions(rule: dict) -> str:
    # The reason is free text: kept out of the audit detail.
    return " ".join(f"{k}={rule[k]}" for k in db.TOPOLOGY_RULE_CONDITIONS if rule.get(k) not in ("", None))


async def _audit_rule(request: Request, action: str, rule: dict, previous: dict | None = None) -> None:
    detail = f"rule {rule['id']}: {_rule_audit_conditions(rule)}"
    if previous:
        detail += f"; was {_rule_audit_conditions(previous)}"
    await _audit(
        "monitoring",
        action,
        user=_session_user(request),
        detail=detail,
        correlation_id=_corr_id(request),
    )


async def _close_ruled_alerts() -> int:
    """Close at once the open alerts of what the rules now cover. The rule is
    already stored, so a failure is only logged: the minute pass closes them."""
    try:
        return await topology_tracking.close_not_monitored()
    except Exception as exc:  # noqa: BLE001 - retried every minute
        LOGGER.warning("monitoring: closing not monitored alerts failed: %s", type(exc).__name__)
        return 0


async def _rule_choice_saved() -> None:
    """A rule also decides which software alerts a device raises."""
    from netcontrol.routes.software import refresh_after_monitoring_choice

    await refresh_after_monitoring_choice()


@router.get("/api/availability/topology/rules")
@scoped("list")
async def list_topology_rules_api(request: Request):
    """Every rule, oldest first, with how many entities the caller may read
    it matches now (one turned off: would match) and the first few names. A
    scoped caller gets the rules that match an entity it may read."""
    rules = await db.list_topology_monitoring_rules()
    if not rules:
        return {"rules": []}
    restricted = (await request_scope(request)).restricted
    rows = await db.list_topology_entity_states()
    if restricted:
        rows = await _filter_topology_rows(request, rows)
    now = datetime.now(UTC).replace(tzinfo=None)
    out = []
    for rule in rules:
        names = [str(row.get("name") or "") for row in rows if db.topology_rule_matches(rule, row, now)]
        if names or not restricted:
            out.append({**_rule_out(rule), "match_count": len(names), "match_names": names[:_RULE_NAMES_LIMIT]})
    return {"rules": out}


@router.post("/api/availability/topology/rules/preview")
@scoped("refused")
async def preview_topology_rule_api(body: TopologyRuleConditions, request: Request):
    """How many tracked entities a rule with these conditions would match
    now, and the first 50. Nothing is saved."""
    await refuse_scoped(request)
    rule = _rule_conditions(body)
    now = datetime.now(UTC).replace(tzinfo=None)
    matched = [
        row
        for row in await db.list_topology_entity_states(rule["provider"] or None, rule["org_ref"])
        if db.topology_rule_matches(rule, row, now)
    ]
    return {
        "count": len(matched),
        "entities": [{k: row.get(k) for k in _RULE_PREVIEW_KEYS} for row in matched[:_RULE_PREVIEW_LIMIT]],
    }


@router.post("/api/availability/topology/rules", status_code=201)
@scoped("refused")
async def create_topology_rule_api(body: TopologyRuleBody, request: Request):
    """Add a rule. The open alerts of what it matches are closed."""
    await refuse_scoped(request)
    rule = await db.create_topology_monitoring_rule(
        reason=body.reason, created_by=_session_user(request), **_rule_conditions(body)
    )
    await _audit_rule(request, "topology.rule_created", rule)
    await _rule_choice_saved()
    return {"rule": _rule_out(rule), "closed": await _close_ruled_alerts()}


@router.put("/api/availability/topology/rules/{rule_id}")
@scoped("refused")
async def update_topology_rule_api(rule_id: int, body: TopologyRuleBody, request: Request):
    """Replace the conditions and reason of a rule (one not sent is no longer
    set); it stays on or off. What it no longer matches is monitored again,
    with nothing raised for what happened meanwhile."""
    await refuse_scoped(request)
    conditions = _rule_conditions(body)
    previous: dict = {}
    rule = (
        await db.update_topology_monitoring_rule(rule_id, reason=body.reason, previous=previous, **conditions)
        if 0 < rule_id <= _DB_INT_MAX
        else None
    )
    if rule is None:
        raise HTTPException(status_code=404, detail=_RULE_NOT_FOUND)
    await _audit_rule(request, "topology.rule_updated", rule, previous)
    await _rule_choice_saved()
    return {"rule": _rule_out(rule), "closed": await _close_ruled_alerts()}


@router.post("/api/availability/topology/rules/{rule_id}/enabled")
@scoped("refused")
async def enable_topology_rule_api(rule_id: int, body: TopologyRuleEnabled, request: Request):
    """Turn a rule on or off. Off, it matches nothing, as if deleted."""
    await refuse_scoped(request)
    rule = await db.set_topology_monitoring_rule_enabled(rule_id, body.enabled) if 0 < rule_id <= _DB_INT_MAX else None
    if rule is None:
        raise HTTPException(status_code=404, detail=_RULE_NOT_FOUND)
    await _audit_rule(request, "topology.rule_enabled" if body.enabled else "topology.rule_disabled", rule)
    await _rule_choice_saved()
    return {"rule": _rule_out(rule), "closed": await _close_ruled_alerts() if body.enabled else 0}


@router.delete("/api/availability/topology/rules/{rule_id}")
@scoped("refused")
async def delete_topology_rule_api(rule_id: int, request: Request):
    """Delete a rule. What it matched is monitored again; nothing is raised
    for what was already down."""
    await refuse_scoped(request)
    rule = await db.get_topology_monitoring_rule(rule_id) if 0 < rule_id <= _DB_INT_MAX else None
    if rule is None or not await db.delete_topology_monitoring_rule(rule_id):
        raise HTTPException(status_code=404, detail=_RULE_NOT_FOUND)
    await _audit_rule(request, "topology.rule_deleted", rule)
    await _rule_choice_saved()
    return {"ok": True}


# ── Per-Port Utilization Routes ──────────────────────────────────────────────


@router.get("/api/interfaces/{host_id}/summary")
@scoped("host")
async def interface_utilization_summary_api(
    request: Request,
    host_id: int,
    days: int = Query(default=1, ge=1, le=365),
):
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    return {
        "host_id": host_id,
        "interfaces": await db.get_interface_utilization_summary(host_id, days),
    }


@router.get("/api/interfaces/{host_id}/port/{if_index}")
@scoped("host")
async def port_detail_api(
    request: Request,
    host_id: int,
    if_index: int,
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    limit: int = Query(default=5000, ge=1, le=50000),
):
    await require_object_host(request, host_id, not_found=HOST_NOT_FOUND)
    return await db.get_port_detail_ts(host_id, if_index, start, end, limit)
