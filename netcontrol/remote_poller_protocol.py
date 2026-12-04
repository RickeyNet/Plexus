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
  result is the heartbeat.

Results come from a machine outside central and are untrusted:
``clean_result`` rebuilds each one in the exact shape the central poll
produces (``netcontrol.routes.monitoring._poll_host_monitoring``), with
every number in range and every string and list bounded, before it reaches
the database or an alert message. Keys it does not know are dropped and
counted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from netcontrol import ha_health, health_checks, ipsec_health, layer2_health
from netcontrol.integrations.synology.snmp import RESULT_KEY as _SYNOLOGY_KEY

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
        row[key] = _int(raw, key, 0, MAX_COUNTER)
    for key in _IF_EXTRA:
        if key in raw:
            row[key] = _int(raw, key, 0, 10_000)
    return row


_VPN_TEXT_FIELDS = ("peer", "status", "raw", "detail", "where", "source")


def _vpn_row(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise InvalidResult("vpn_details holds an entry that is not an object")
    return {key: _text(raw.get(key), MAX_TEXT) for key in _VPN_TEXT_FIELDS if key in raw}


def extra_result_keys() -> frozenset[str]:
    """The health entries a result may carry besides the core fields: the
    state of every SNMP health check (``health_checks``), the HA role
    changes, the layer 2 lists, the IPsec state, an APC UPS state and a
    Synology NAS state."""
    keys = {check.result_key for check in (*health_checks.CHECKS, *health_checks.STATE_ONLY_CHECKS)}
    keys.update(layer2_health.TABLE_LISTS)
    keys.update({ha_health.ROLE_CHANGES_KEY, ipsec_health.RESULT_KEY, "ups", _SYNOLOGY_KEY})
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
# restart, if_rates, custom_metrics and DHCP pools are never taken from a
# poller: the CLI part does not run there, and central computes the rest.
_CORE_KEYS = frozenset(
    {
        "host_id",
        "cpu_percent",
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
        "response_time_ms",
        "packet_loss_pct",
        "icmp_alive",
        "icmp_rtt_ms",
        "vpn_source",
    }
)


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
    budget = _Budget(MAX_EXTRA_NODES)
    dropped = 0
    for key, value in raw.items():
        if key in _CORE_KEYS:
            continue
        if key not in allowed or value is None:
            dropped += 1
            continue
        if key in ("ups", _SYNOLOGY_KEY) and not isinstance(value, dict):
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
