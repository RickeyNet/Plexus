"""The remote poller API, version 1: shared names, limits and the checks of
what crosses it (docs/remote-pollers.md, docs/api-reference.md).

Central (``netcontrol.routes.remote_pollers``) and the agent
(``netcontrol.remote_poller``) both import this module; it holds no state
and reads no database.

* ``GET  /api/poller/v1/work``: the poller's hosts, their SNMP settings and
  the collection settings (``work_settings``), the OID map of each device
  type, the hosts a manual poll asked for.
* ``POST /api/poller/v1/results``: ``{"agent": {...}, "results": [{"host_id",
  "polled_at", "result"}]}``. Every request is a check-in; a POST with no
  result is the heartbeat. It may also carry what the agent ran or
  received besides the poll: ``probe_results`` (``probe_id``,
  ``checked_at``, ``result``), ``path_runs`` (``test_id``, ``started_at``,
  ``hops``, ``reached``, ``error``), ``events`` (relayed syslog messages and
  SNMP traps: ``kind``, ``source``, ``data`` in base64)
  and ``flows`` (decoded flow exports: ``exporter``, ``flow_type``,
  ``sampling_rate``, ``packets``, ``records``); ``clean_probe_result``,
  ``clean_trace``, ``clean_event`` and ``clean_flow_record`` check them.
* The work answer also lists the poller's ``probes`` and ``path_tests``.

Results come from a machine outside central and are untrusted:
``clean_result`` rebuilds each one in the exact shape the central poll
produces (``netcontrol.routes.monitoring._poll_host_monitoring``), with
every number in range and every string and list bounded, before it reaches
the database or an alert message. Keys it does not know are dropped and
counted.
"""

from __future__ import annotations

import base64
import ipaddress
import math
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from netcontrol import (
    cpu_memory,
    custom_oids,
    ha_health,
    health_checks,
    ipsec_health,
    layer2_health,
    measured_values,
)
from netcontrol.integrations.cato import snmp as cato_snmp
from netcontrol.integrations.synology.snmp import RESULT_KEY as _SYNOLOGY_KEY

_VENDOR_KEYS = ("ups", _SYNOLOGY_KEY, cato_snmp.RESULT_KEY)

PROTOCOL_VERSION = 1
API_PREFIX = "/api/poller/v1"
WORK_PATH = f"{API_PREFIX}/work"
RESULTS_PATH = f"{API_PREFIX}/results"
PATHS = frozenset({WORK_PATH, RESULTS_PATH})

# A poller token: this prefix and 32 random bytes (``netcontrol.mcp.auth.generate_token``).
TOKEN_PREFIX = "plx_poller_"  # nosec B105 - a public prefix, not a credential
# The agent's version, sent with every request.
VERSION_HEADER = "X-Plexus-Poller-Version"
# Central: answer the poller API over plain HTTP too (a lab without TLS).
# Agent: accept an http:// central URL. Off unless set to 1 / true / yes.
ALLOW_HTTP_ENV = "PLEXUS_POLLER_ALLOW_HTTP"

# Results per POST and the body of one POST.
MAX_RESULTS_PER_BATCH = 200
MAX_RESULTS_BODY_BYTES = 8 * 1024 * 1024
# Hosts one poll-now list holds.
MAX_POLL_NOW_HOSTS = 1000
# The most results of one host an agent keeps while central is unreachable
# (``--buffer-per-host``); central stores every one of them that is not
# older than this many poll intervals of the host.
MAX_BUFFER_PER_HOST = 20

# Bounds of a result.
MAX_INTERFACES = 4096
MAX_VPN_ROWS = 2000
MAX_TEXT = 512
MAX_NAME = 128
MAX_ERROR = 500
MAX_COUNTER = 2**64 - 1
MAX_EXTRA_DEPTH = 6
MAX_EXTRA_LIST = 2000
MAX_EXTRA_KEYS = 200
# Values one result's health entries may hold in all.
MAX_EXTRA_NODES = 50_000
# A result whose poll time is this far ahead of central's clock is refused.
MAX_CLOCK_AHEAD_SECONDS = 300.0

# Agent report fields.
MAX_VERSION = 64
MAX_AGENT_ERRORS = 10

# The monitoring settings the collection reads, sent in ``work`` (with
# their defaults in ``netcontrol.routes.state.MONITORING_DEFAULTS``).
WORK_SETTINGS = (
    "enabled",
    "interval_seconds",
    "min_interval_seconds",
    "poll_concurrency",
    "per_host_timeout_seconds",
    "icmp_enabled",
    "icmp_count",
    "icmp_timeout_seconds",
    "icmp_privileged",
    "icmp_down_detection",
    "collect_vpn",
    "stp_health_enabled",
    "lacp_health_enabled",
    "stp_max_vlans",
)
_BOOL_SETTINGS = frozenset(
    {
        "enabled",
        "icmp_enabled",
        "icmp_privileged",
        "icmp_down_detection",
        "collect_vpn",
        "stp_health_enabled",
        "lacp_health_enabled",
    }
)
# (low, high) of each number setting.
_NUMBER_SETTINGS: dict[str, tuple[float, float]] = {
    "interval_seconds": (30, 86400),
    "min_interval_seconds": (30, 86400),
    "poll_concurrency": (1, 256),
    "per_host_timeout_seconds": (5, 3600),
    "icmp_count": (1, 20),
    "icmp_timeout_seconds": (0.1, 30),
    "stp_max_vlans": (0, 256),
}


def truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def work_settings(config: Mapping[str, Any], defaults: Mapping[str, Any]) -> dict[str, Any]:
    """The collection settings of ``config`` for the work answer (central)."""
    out: dict[str, Any] = {}
    for key in WORK_SETTINGS:
        value = config.get(key, defaults.get(key))
        if key == "per_host_timeout_seconds" and value is None:
            value = 90
        if value is not None:
            out[key] = value
    return clean_settings(out)


def clean_settings(raw: Any) -> dict[str, Any]:
    """The collection settings of a work answer, each of the right type and
    in range; anything else is left out (the agent then keeps its default)."""
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for key in WORK_SETTINGS:
        value = raw.get(key)
        if key in _BOOL_SETTINGS:
            if isinstance(value, bool):
                out[key] = value
            continue
        number = _number(value)
        if number is None:
            continue
        low, high = _NUMBER_SETTINGS[key]
        number = max(low, min(high, number))
        out[key] = number if key == "icmp_timeout_seconds" else int(number)
    return out


# ── Results ──────────────────────────────────────────────────────────────────


class InvalidResult(ValueError):
    """A result that cannot be stored; the message names the field."""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _float(raw: dict, key: str, low: float, high: float, *, nullable: bool = True) -> float | None:
    value = raw.get(key)
    if value is None and nullable:
        return None
    number = _number(value)
    if number is None or not low <= number <= high:
        raise InvalidResult(f"{key} must be a number from {low:g} to {high:g}")
    return number


def _int(raw: dict, key: str, low: int, high: int, *, nullable: bool = False, default: int = 0) -> int | None:
    value = raw.get(key, None if nullable else default)
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InvalidResult(f"{key} must be a whole number from {low} to {high}")
    return int(value)


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidResult("a text field is not text")
    return value[:limit]


def _bool(raw: dict, key: str, *, nullable: bool = False) -> bool | None:
    value = raw.get(key)
    if value is None:
        return None if nullable else False
    if not isinstance(value, bool):
        raise InvalidResult(f"{key} must be true or false")
    return value


_IF_STATUSES = frozenset({"up", "down", "admin_down"})
_IF_COUNTERS = ("in_octets", "out_octets", "in_errors", "out_errors", "in_discards", "out_discards")
_IF_EXTRA = ("lacp_active_members", "lacp_members")


def _interface(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise InvalidResult("if_details holds an entry that is not an object")
    status = raw.get("status")
    if status not in _IF_STATUSES:
        raise InvalidResult("if_details status must be up, down or admin_down")
    row: dict[str, Any] = {
        "if_index": _int(raw, "if_index", 0, 2**31 - 1),
        "name": _text(raw.get("name"), MAX_NAME),
        "status": status,
        "speed_mbps": _int(raw, "speed_mbps", 0, 10**9),
    }
    for key in _IF_COUNTERS:
        # None: the poller's walk did not return the counter (no rate, the
        # stored counter is kept); never read as 0.
        row[key] = _int(raw, key, 0, MAX_COUNTER, nullable=True)
    for key in _IF_EXTRA:
        if key in raw:
            row[key] = _int(raw, key, 0, 10_000)
    # The description. An older poller sends none, or no ``alias_read``: an
    # empty one then stays unknown (interface_choices.extra_fields).
    if "alias" in raw:
        row["alias"] = _text(raw["alias"], MAX_TEXT)
    if "alias_read" in raw:
        row["alias_read"] = _bool(raw, "alias_read")
    if "if_type" in raw:
        row["if_type"] = _int(raw, "if_type", 0, 2**31 - 1, nullable=True)
    return row


_VPN_TEXT_FIELDS = ("peer", "status", "raw", "detail", "where", "source")


def _vpn_row(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise InvalidResult("vpn_details holds an entry that is not an object")
    return {key: _text(raw.get(key), MAX_TEXT) for key in _VPN_TEXT_FIELDS if key in raw}


def read_time(value: Any, now: float | None = None) -> str | None:
    """A result's ``read_at`` (when its counters were read: ISO 8601 text, or
    epoch seconds) as aware ISO text; None when it is missing, not a time,
    or more than ``MAX_CLOCK_AHEAD_SECONDS`` ahead of central's clock."""
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(float(value), UTC)
        elif isinstance(value, str) and len(value) <= 64:
            parsed = datetime.fromisoformat(value)
        else:
            return None
    except ValueError, OverflowError, OSError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if parsed.timestamp() > (time.time() if now is None else now) + MAX_CLOCK_AHEAD_SECONDS:
        return None
    return parsed.astimezone(UTC).isoformat()


def extra_result_keys() -> frozenset[str]:
    """The health entries a result may carry besides the core fields: the
    state of every SNMP health check (``health_checks``), the HA role
    changes, the layer 2 lists, the IPsec state, vendor states and each
    processor row's CPU percent."""
    keys = {check.result_key for check in (*health_checks.CHECKS, *health_checks.STATE_ONLY_CHECKS)}
    keys.update(layer2_health.TABLE_LISTS)
    keys.update({ha_health.ROLE_CHANGES_KEY, ipsec_health.RESULT_KEY, *_VENDOR_KEYS, cpu_memory.PER_CPU_KEY})
    # IP SLA operation statistics and sensor readings (``measured_values``).
    keys.update(measured_values.RESULT_KEYS)
    return frozenset(keys)


class _Budget:
    def __init__(self, nodes: int) -> None:
        self.left = nodes

    def spend(self) -> None:
        self.left -= 1
        if self.left < 0:
            raise InvalidResult("the health entries are too large")


def _bounded(value: Any, depth: int, budget: _Budget) -> Any:
    """A JSON value with every string, list and object bounded and every
    number finite."""
    budget.spend()
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if _number(value) is None:
            raise InvalidResult("a health entry holds a number that is not finite")
        if isinstance(value, int) and abs(value) > MAX_COUNTER:
            raise InvalidResult("a health entry holds a number out of range")
        return value
    if isinstance(value, str):
        return value[:MAX_TEXT]
    if depth <= 0:
        raise InvalidResult("a health entry is nested too deep")
    if isinstance(value, list):
        if len(value) > MAX_EXTRA_LIST:
            raise InvalidResult("a health entry holds too long a list")
        return [_bounded(item, depth - 1, budget) for item in value]
    if isinstance(value, dict):
        if len(value) > MAX_EXTRA_KEYS:
            raise InvalidResult("a health entry holds too many fields")
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > MAX_NAME:
                raise InvalidResult("a health entry holds a bad field name")
            out[key] = _bounded(item, depth - 1, budget)
        return out
    raise InvalidResult("a health entry holds a value that is not JSON")


# The core fields of a poll result and how each is checked. route_snapshot,
# restart, if_rates and DHCP pools are never taken from a poller: the CLI
# part does not run there, and central computes the rest. The custom OID
# values a poller read (custom_metrics, custom_values) are rebuilt by
# custom_oids.clean_remote.
_CORE_KEYS = frozenset(
    {
        "host_id",
        "cpu_percent",
        "cpu_complete_oid",
        "memory_percent",
        "memory_used_mb",
        "memory_total_mb",
        "uptime_seconds",
        "if_up_count",
        "if_down_count",
        "if_admin_down",
        "if_details",
        "vpn_tunnels_up",
        "vpn_tunnels_down",
        "vpn_details",
        "route_count",
        "route_snapshot",
        "vpn_read",
        "routes_read",
        "poll_status",
        "poll_error",
        "read_at",
        "poll_started_at",
        "if_table_incomplete",
        "cli_carried",
        "response_time_ms",
        "packet_loss_pct",
        "icmp_alive",
        "icmp_rtt_ms",
        "vpn_source",
    }
)


_CUSTOM_KEYS = frozenset({"custom_metrics", "custom_values"})


def clean_result(host_id: int, raw: Any, extra_keys: frozenset[str] | None = None) -> tuple[dict[str, Any], int]:
    """A poller's poll result for ``host_id`` in the shape of a central
    poll, and how many unknown keys were dropped. Raises ``InvalidResult``
    for a field of the wrong type or out of range."""
    if not isinstance(raw, dict):
        raise InvalidResult("the result is not an object")
    allowed = extra_result_keys() if extra_keys is None else extra_keys
    if_details_raw = raw.get("if_details") or []
    vpn_raw = raw.get("vpn_details") or []
    if not isinstance(if_details_raw, list) or len(if_details_raw) > MAX_INTERFACES:
        raise InvalidResult(f"if_details must be a list of at most {MAX_INTERFACES} interfaces")
    if not isinstance(vpn_raw, list) or len(vpn_raw) > MAX_VPN_ROWS:
        raise InvalidResult(f"vpn_details must be a list of at most {MAX_VPN_ROWS} rows")
    poll_status = raw.get("poll_status", "ok")
    if poll_status not in ("ok", "error"):
        raise InvalidResult("poll_status must be ok or error")
    result: dict[str, Any] = {
        "host_id": int(host_id),
        "cpu_percent": _float(raw, "cpu_percent", 0, 100),
        "memory_percent": _float(raw, "memory_percent", 0, 100),
        "memory_used_mb": _float(raw, "memory_used_mb", 0, 1e9),
        "memory_total_mb": _float(raw, "memory_total_mb", 0, 1e9),
        "uptime_seconds": _int(raw, "uptime_seconds", 0, 2**40, nullable=True),
        "if_up_count": _int(raw, "if_up_count", 0, MAX_INTERFACES),
        "if_down_count": _int(raw, "if_down_count", 0, MAX_INTERFACES),
        "if_admin_down": _int(raw, "if_admin_down", 0, MAX_INTERFACES),
        "if_details": [_interface(row) for row in if_details_raw],
        "vpn_tunnels_up": _int(raw, "vpn_tunnels_up", 0, MAX_VPN_ROWS * 10),
        "vpn_tunnels_down": _int(raw, "vpn_tunnels_down", 0, MAX_VPN_ROWS * 10),
        "vpn_details": [_vpn_row(row) for row in vpn_raw],
        "route_count": 0,
        "route_snapshot": "",
        "vpn_read": _bool(raw, "vpn_read"),
        "routes_read": False,
        "poll_status": poll_status,
        "poll_error": _text(raw.get("poll_error"), MAX_ERROR),
        "response_time_ms": _float(raw, "response_time_ms", 0, 3_600_000),
        "packet_loss_pct": _float(raw, "packet_loss_pct", 0, 100),
        "icmp_alive": _bool(raw, "icmp_alive", nullable=True),
        "icmp_rtt_ms": _float(raw, "icmp_rtt_ms", 0, 3_600_000),
    }
    if raw.get("vpn_source") is not None:
        result["vpn_source"] = _text(raw.get("vpn_source"), 32)
    if raw.get("cpu_complete_oid") is not None:
        result["cpu_complete_oid"] = _text(raw.get("cpu_complete_oid"), MAX_TEXT)
    read_at = read_time(raw.get("read_at"))
    if read_at is not None:
        result["read_at"] = read_at
    started_at = read_time(raw.get("poll_started_at"))
    if started_at is not None and read_at is not None:
        result["poll_started_at"] = started_at
    for flag in ("if_table_incomplete", "cli_carried"):
        if _bool(raw, flag):
            result[flag] = True
    try:
        result.update(custom_oids.clean_remote(raw.get("custom_metrics"), raw.get("custom_values")))
    except ValueError as exc:
        raise InvalidResult(str(exc)) from None
    budget = _Budget(MAX_EXTRA_NODES)
    dropped = 0
    for key, value in raw.items():
        if key in _CORE_KEYS or key in _CUSTOM_KEYS:
            continue
        if key == cato_snmp.RESULT_KEY and key in allowed and not cato_snmp.valid_status(value):
            raise InvalidResult("cato_socket has invalid fields or interface or tunnel rows")
        if key not in allowed or value is None:
            dropped += 1
            continue
        if key in _VENDOR_KEYS and not isinstance(value, dict):
            raise InvalidResult(f"{key} must be an object")
        result[key] = _bounded(value, MAX_EXTRA_DEPTH, budget)
    return result, dropped


def clean_agent_report(raw: Any) -> dict[str, Any]:
    """What the agent says about itself in a results POST: its counts and
    up to ``MAX_AGENT_ERRORS`` error lines, bounded."""
    if not isinstance(raw, dict):
        return {"counts": {}, "errors": []}
    counts: dict[str, int] = {}
    raw_counts = raw.get("counts")
    if isinstance(raw_counts, dict):
        for key, value in list(raw_counts.items())[:20]:
            if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
                counts[key[:40]] = max(0, min(value, 2**31 - 1))
    errors_raw = raw.get("errors")
    errors = (
        [str(e)[:MAX_TEXT] for e in errors_raw[:MAX_AGENT_ERRORS] if isinstance(e, str)]
        if isinstance(errors_raw, list)
        else []
    )
    return {"counts": counts, "errors": errors}


def clean_version(raw: str | None) -> str:
    """The agent version header, printable and bounded."""
    text = "".join(ch for ch in (raw or "") if ch.isprintable())
    return text.strip()[:MAX_VERSION]


# ── Probes, path tests, relayed syslog / traps / flows ───────────────────────

# Per results POST, besides the poll results.
MAX_CHECK_RESULTS_PER_BATCH = 500
MAX_EVENTS_PER_BATCH = 2000
MAX_FLOW_RECORDS_PER_BATCH = 20_000
# One relayed datagram (a UDP datagram is at most 65,507 bytes).
MAX_EVENT_BYTES = 65_507
MAX_PATH_HOPS = 64
MAX_PROBE_DETAIL = 200
MAX_LATENCY_MS = 600_000.0
# The kinds of a relayed datagram and of a relayed flow export.
EVENT_KINDS = frozenset({"syslog", "trap"})
FLOW_TYPES = frozenset({"netflow_v5", "netflow_v9", "ipfix", "sflow"})
PROBE_STATUSES = frozenset({"up", "down"})


def _address(value: Any) -> str | None:
    """An IP address in its canonical text (an IPv4-mapped IPv6 one as its
    IPv4 address); None for anything else."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return str(parsed)


def _when(value: Any, now: float | None = None) -> datetime | None:
    """An epoch or ISO time as an aware datetime (``read_time``'s rules)."""
    text = read_time(value, now)
    return datetime.fromisoformat(text) if text else None


def clean_probe_result(raw: Any, *, app: bool = False) -> dict[str, Any]:
    """A synthetic probe check result of a poller in the shape
    ``synthetic_probes.run_check`` returns. ``app``: an application probe,
    whose ``app`` facts are kept bounded."""
    if not isinstance(raw, dict):
        raise InvalidResult("a probe result must be an object")
    status = raw.get("status")
    if status not in PROBE_STATUSES:
        raise InvalidResult("a probe result status must be up or down")
    cert = raw.get("cert_expires_at")
    result: dict[str, Any] = {
        "status": status,
        "latency_ms": _float(raw, "latency_ms", 0, MAX_LATENCY_MS),
        "packet_loss_pct": _float(raw, "packet_loss_pct", 0, 100),
        "detail": " ".join(_text(raw.get("detail"), MAX_PROBE_DETAIL).split()),
        # A certificate's expiry may be far ahead: only its form is checked.
        "cert_expires_at": _when(cert, now=float("inf")) if cert is not None else None,
    }
    if app:
        facts = raw.get("app")
        result["app"] = _bounded(facts, MAX_EXTRA_DEPTH, _Budget(5000)) if isinstance(facts, dict) else None
    return result


def clean_trace(raw: Any) -> tuple[list[dict[str, Any]], bool, str]:
    """``(hops, reached, error)`` of a poller's traceroute, each hop
    ``{ttl, address, rtt_ms, loss_pct}`` as ``path_tests.trace`` gives it."""
    if not isinstance(raw, dict):
        raise InvalidResult("a path test run must be an object")
    hops_raw = raw.get("hops")
    if not isinstance(hops_raw, list) or len(hops_raw) > MAX_PATH_HOPS:
        raise InvalidResult(f"hops must be a list of at most {MAX_PATH_HOPS} hops")
    hops: list[dict[str, Any]] = []
    for hop in hops_raw:
        if not isinstance(hop, dict):
            raise InvalidResult("hops holds an entry that is not an object")
        address = hop.get("address")
        if address is not None and _address(address) is None:
            raise InvalidResult("a hop address must be an IP address or null")
        hops.append(
            {
                "ttl": _int(hop, "ttl", 1, 255),
                "address": _address(address) if address is not None else None,
                "rtt_ms": _float(hop, "rtt_ms", 0, MAX_LATENCY_MS),
                "loss_pct": _float(hop, "loss_pct", 0, 100, nullable=False),
            }
        )
    reached = _bool(raw, "reached")
    return hops, bool(reached), _text(raw.get("error"), MAX_ERROR)


def clean_event(raw: Any) -> tuple[str, str, bytes]:
    """``(kind, source address, datagram)`` of a relayed syslog message or
    SNMP trap (``data``: the datagram in base64)."""
    if not isinstance(raw, dict):
        raise InvalidResult("an event must be an object")
    kind = raw.get("kind")
    if kind not in EVENT_KINDS:
        raise InvalidResult("an event kind must be syslog or trap")
    source = _address(raw.get("source"))
    if source is None:
        raise InvalidResult("an event source must be an IP address")
    data = raw.get("data")
    if not isinstance(data, str) or len(data) > (MAX_EVENT_BYTES * 4) // 3 + 4:
        raise InvalidResult("an event's data must be base64 text of at most one datagram")
    try:
        datagram = base64.b64decode(data, validate=True)
    except ValueError:
        raise InvalidResult("an event's data is not base64") from None
    if not datagram:
        raise InvalidResult("an event's data is empty")
    return str(kind), source, datagram


_FLOW_INT_FIELDS: dict[str, int] = {
    "src_port": 65535,
    "dst_port": 65535,
    "protocol": 255,
    "bytes": MAX_COUNTER,
    "packets": MAX_COUNTER,
    "src_as": 2**32 - 1,
    "dst_as": 2**32 - 1,
    "input_if": 2**32 - 1,
    "output_if": 2**32 - 1,
    "tos": 255,
    "tcp_flags": 65535,
}


def clean_flow_record(raw: Any, exporter: str, flow_type: str) -> dict[str, Any]:
    """One flow record of a relayed export, in the shape the flow collector's
    parsers give it (``flow_collector.parse_netflow_v5`` and the others),
    with the export's exporter and type."""
    if not isinstance(raw, dict):
        raise InvalidResult("a flow record must be an object")
    record: dict[str, Any] = {"exporter_ip": exporter, "flow_type": flow_type}
    for key in ("src_ip", "dst_ip"):
        value = raw.get(key)
        if value in (None, ""):
            record[key] = ""
            continue
        address = _address(value)
        if address is None:
            raise InvalidResult(f"{key} must be an IP address")
        record[key] = address
    for key, high in _FLOW_INT_FIELDS.items():
        record[key] = _int(raw, key, 0, high)
    for key in ("start_time", "end_time"):
        when = _when(raw.get(key))
        if when is None:
            raise InvalidResult(f"{key} must be a time")
        record[key] = when.isoformat()
    record["application_id"] = _text(raw.get("application_id"), MAX_NAME)
    return record
