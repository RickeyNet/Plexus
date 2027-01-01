"""Which interfaces of a host are monitored, and their bandwidth.

Every row of a device's interface table is read by the poll's walks (a walk
reads a whole column); this module decides, as each poll result is stored
(``netcontrol.routes.monitoring._process_poll_result``, central and remote
results alike), which rows are kept:

- **The skip rules** of the monitoring settings: ``interface_skip_types``
  (``ifType`` numbers, such as 24 for a loopback or 135 for a VLAN
  subinterface) and ``interface_skip_name_pattern`` (a regular expression
  matched against the interface name or its alias). A row a rule matches
  is not monitored.
- **The per-interface choice** (``interface_settings``, keyed by host and
  interface name): ``monitored`` 1 or 0 overrides the rules; a bandwidth in
  and out (Mbit/s) replaces the interface's speed for utilization
  (``metrics_engine._traffic_rates``).

A row not monitored leaves the poll result before anything reads it: no
counters, rates, history, availability transitions or alerts. The rows left
out are kept per host (``host_skipped_interfaces``, written when the list
changes) so the device page lists them and they can be turned back on.

The poll also reads, per interface, the alias (``ifAlias``), the type
(``ifType``), the CRC / FCS errors (EtherLike-MIB ``dot3StatsFCSErrors``)
and the broadcast and multicast packets (IF-MIB ``ifHC*Pkts``), and, on a
device without the 64-bit octet counters, the 32-bit ones
(``FALLBACK_COLUMNS``).
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.client_cache import fingerprint

LOGGER = logging.getLogger(__name__)

# Interface columns the poll walks besides its core ones: by key, the OID.
EXTRA_COLUMNS: dict[str, str] = {
    "ifAlias": "1.3.6.1.2.1.31.1.1.1.18",
    "ifType": "1.3.6.1.2.1.2.2.1.3",
    "dot3StatsFCSErrors": "1.3.6.1.2.1.10.7.2.1.3",
    "ifHCInBroadcastPkts": "1.3.6.1.2.1.31.1.1.1.9",
    "ifHCOutBroadcastPkts": "1.3.6.1.2.1.31.1.1.1.13",
    "ifHCInMulticastPkts": "1.3.6.1.2.1.31.1.1.1.8",
    "ifHCOutMulticastPkts": "1.3.6.1.2.1.31.1.1.1.12",
}
# Walked only when an interface lacks the 64-bit octets or ifHighSpeed:
# the 32-bit octet counters and ifSpeed (bit/s).
FALLBACK_COLUMNS: dict[str, str] = {
    "ifInOctets": "1.3.6.1.2.1.2.2.1.10",
    "ifOutOctets": "1.3.6.1.2.1.2.2.1.16",
    "ifSpeed": "1.3.6.1.2.1.2.2.1.5",
}
# The counter columns above, by the interface row's field.
_COUNTER_FIELDS: dict[str, str] = {
    "in_crc_errors": "dot3StatsFCSErrors",
    "in_broadcast_pkts": "ifHCInBroadcastPkts",
    "out_broadcast_pkts": "ifHCOutBroadcastPkts",
    "in_multicast_pkts": "ifHCInMulticastPkts",
    "out_multicast_pkts": "ifHCOutMulticastPkts",
}

# The common ifType numbers (IANAifType-MIB), named for the settings and
# the device page; any other number is shown as itself.
IF_TYPE_NAMES: dict[int, str] = {
    1: "other",
    6: "ethernetCsmacd",
    23: "ppp",
    24: "softwareLoopback",
    53: "propVirtual",
    71: "ieee80211",
    117: "gigabitEthernet",
    131: "tunnel",
    135: "l2vlan",
    136: "l3ipvlan",
    161: "ieee8023adLag",
    166: "mpls",
}

SKIP_TYPES_KEY = "interface_skip_types"
SKIP_PATTERN_KEY = "interface_skip_name_pattern"
MAX_PATTERN_LENGTH = 256
MAX_BANDWIDTH_MBPS = 10_000_000.0

# The settings of every host, read at most once a minute per process (a
# change made here clears it at once; another app server sees it within
# the minute).
_SETTINGS_TTL_SECONDS = 60.0
_settings_cache: dict[str, Any] = {"at": None, "rows": {}}
# A fingerprint of the rows each host's last poll left out, so the stored
# list is written only when it changes (and again after a restart).
_skipped_digest: dict[int, str] = {}


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def extra_fields(values: dict[str, Any], counter_width: int) -> dict[str, Any]:
    """The added fields of one interface row from its ``EXTRA_COLUMNS``
    values (None: not returned): ``alias``, ``alias_read``, ``if_type``, the
    counters (None when not read, never 0) and ``counter_bits`` 32 when its
    octets are the 32-bit counters. ``alias`` is '' both for an empty
    description and for one not returned; ``alias_read`` tells them apart (a
    row without it, stored before it existed, says nothing about an empty
    ``alias``)."""
    alias = values.get("ifAlias")
    fields: dict[str, Any] = {
        "alias": str(alias).strip() if alias is not None else "",
        "alias_read": alias is not None,
        "if_type": _int_or_none(values.get("ifType")),
    }
    for field, column in _COUNTER_FIELDS.items():
        fields[field] = _int_or_none(values.get(column))
    if counter_width == 32:
        fields["counter_bits"] = 32
    return fields


def validate_skip_types(value: Any) -> list[int]:
    """The ``interface_skip_types`` setting: a list of ifType numbers (1 to
    1000), sorted, without repeats. ValueError when not."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("interface_skip_types must be a list of interface type numbers")
    types: set[int] = set()
    for item in value:
        number = _int_or_none(item)
        if number is None or isinstance(item, bool) or not 1 <= number <= 1000:
            raise ValueError("interface_skip_types must be a list of interface type numbers")
        types.add(number)
    return sorted(types)


def validate_skip_pattern(value: Any) -> str:
    """The ``interface_skip_name_pattern`` setting: a regular expression of
    at most ``MAX_PATTERN_LENGTH`` characters ('' matches nothing).
    ValueError when not."""
    text = str(value or "").strip()
    if len(text) > MAX_PATTERN_LENGTH:
        raise ValueError(f"interface_skip_name_pattern is longer than {MAX_PATTERN_LENGTH} characters")
    if text:
        try:
            re.compile(text)
        except re.error as exc:
            raise ValueError("interface_skip_name_pattern is not a valid regular expression") from exc
    return text


def validate_bandwidth(value: Any, name: str) -> float | None:
    """A bandwidth in Mbit/s (above 0, at most ``MAX_BANDWIDTH_MBPS``) or
    None (no override). ValueError naming ``name`` when not."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number of Mbit/s") from exc
    if isinstance(value, bool) or not 0 < number <= MAX_BANDWIDTH_MBPS:
        raise ValueError(f"{name} must be above 0 and at most {MAX_BANDWIDTH_MBPS:.0f} Mbit/s")
    return number


def _compiled_pattern(config: dict) -> re.Pattern[str] | None:
    text = str(config.get(SKIP_PATTERN_KEY) or "")
    if not text:
        return None
    try:
        return re.compile(text)
    except re.error:
        return None


def _skip_types(config: dict) -> list[int]:
    value = config.get(SKIP_TYPES_KEY)
    return [int(v) for v in value] if isinstance(value, list) else []


def rule_skips(iface: dict, config: dict | None = None) -> str:
    """Why the skip rules leave ``iface`` out ('' when they do not): its
    type is a skipped one, or the name pattern matches its name or alias."""
    config = dict(state.MONITORING_CONFIG) if config is None else config
    if_type = iface.get("if_type")
    if if_type is not None and int(if_type) in set(_skip_types(config)):
        return "type"
    pattern = _compiled_pattern(config)
    if pattern is not None and (
        pattern.search(str(iface.get("name") or "")) or pattern.search(str(iface.get("alias") or ""))
    ):
        return "name"
    return ""


def clear_settings_cache() -> None:
    _settings_cache["at"] = None
    _settings_cache["rows"] = {}


def forget_skipped() -> None:
    """Drop the per-host fingerprints (tests; host ids restart with the database)."""
    _skipped_digest.clear()


async def _all_settings() -> dict[int, dict[str, dict]]:
    now = time.monotonic()
    at = _settings_cache["at"]
    if at is None or now - at >= _SETTINGS_TTL_SECONDS:
        _settings_cache["rows"] = await db.get_all_interface_settings()
        _settings_cache["at"] = now
    return _settings_cache["rows"]


def apply(res: dict, settings: dict[str, dict], config: dict | None = None) -> list[dict]:
    """Keep the monitored interfaces of one poll result: the rows left out
    are removed from ``res["if_details"]`` (and the up / down / admin down
    counts recounted), and each kept row with a bandwidth override gets
    ``in_bandwidth_mbps`` / ``out_bandwidth_mbps``. Returns the rows left
    out, each ``{if_index, name, alias, if_type, status, reason}`` (reason
    ``setting``, ``type`` or ``name``)."""
    details = res.get("if_details") or []
    kept: list[dict] = []
    skipped: list[dict] = []
    for iface in details:
        choice = settings.get(str(iface.get("name") or ""))
        monitored = choice.get("monitored") if choice else None
        reason = "setting" if monitored == 0 else ("" if monitored == 1 else rule_skips(iface, config))
        if reason:
            skipped.append(
                {
                    "if_index": iface.get("if_index"),
                    "name": iface.get("name", ""),
                    "alias": iface.get("alias", ""),
                    "if_type": iface.get("if_type"),
                    "status": iface.get("status", ""),
                    "reason": reason,
                }
            )
            continue
        if choice:
            for key in ("in_bandwidth_mbps", "out_bandwidth_mbps"):
                if choice.get(key):
                    iface[key] = float(choice[key])
        kept.append(iface)
    if skipped:
        res["if_details"] = kept
        res["if_up_count"] = sum(1 for i in kept if i.get("status") == "up")
        res["if_admin_down"] = sum(1 for i in kept if i.get("status") == "admin_down")
        res["if_down_count"] = len(kept) - res["if_up_count"] - res["if_admin_down"]
    return skipped


async def apply_to_result(res: dict) -> list[dict]:
    """Apply the host's choices and return the excluded rows for other
    readings keyed by ifIndex. Save changes for the device page. A failure
    to save the list does not undo the exclusions or fail the poll."""
    if not res.get("if_details"):
        return []
    host_id = int(res["host_id"])
    skipped: list[dict] = []
    try:
        settings = (await _all_settings()).get(host_id, {})
        skipped = apply(res, settings)
        digest = fingerprint(json.dumps(skipped, sort_keys=True, default=str))
        if _skipped_digest.get(host_id) != digest:
            await db.set_host_skipped_interfaces(host_id, json.dumps(skipped))
            _skipped_digest[host_id] = digest
    except Exception as exc:  # noqa: BLE001 - the poll result is stored whatever happens here
        LOGGER.warning("monitoring: interface choices failed for host %s: %s", host_id, type(exc).__name__)
    return skipped


async def filter_monitored(host_id: int, details: list[dict]) -> list[dict]:
    """The monitored rows of ``details`` (``apply`` with the host's stored
    choices, bandwidth overrides set on the rows kept), for a reading that
    may carry only some interfaces (streaming telemetry): the skipped list
    the device page shows is not rewritten. An error keeps every row."""
    if not details:
        return details
    res: dict[str, Any] = {"if_details": list(details)}
    try:
        apply(res, (await _all_settings()).get(host_id, {}))
    except Exception as exc:  # noqa: BLE001 - the samples are stored whatever happens here
        LOGGER.warning("monitoring: interface choices failed for host %s: %s", host_id, type(exc).__name__)
        return details
    return res["if_details"]


async def host_interfaces(host_id: int, polled: list[dict]) -> dict:
    """The device page's interface list: the interfaces of the last poll
    (``polled``: its ``if_details``) and those it left out, each with its
    stored choice (``monitored``: True, False or None for "by the rules";
    the bandwidths), whether it is monitored now, and the skip rule that
    matches it whatever its choice (``rule_reason``)."""
    settings = await db.get_interface_settings(host_id)
    skipped = await db.get_host_skipped_interfaces(host_id)
    rows: list[dict] = []
    seen: set[str] = set()
    for iface, monitored_now, reason in [
        *((i, True, "") for i in polled),
        *((i, False, i.get("reason", "")) for i in skipped),
    ]:
        name = str(iface.get("name") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        choice = settings.get(name, {})
        stored = choice.get("monitored")
        rows.append(
            {
                "if_index": iface.get("if_index"),
                "name": name,
                "alias": iface.get("alias", ""),
                "if_type": iface.get("if_type"),
                "if_type_name": IF_TYPE_NAMES.get(int(iface["if_type"])) if iface.get("if_type") is not None else None,
                "status": iface.get("status", ""),
                "speed_mbps": iface.get("speed_mbps"),
                "monitored": monitored_now,
                "skip_reason": reason,
                "rule_reason": rule_skips(iface),
                "setting_monitored": None if stored is None else bool(stored),
                "in_bandwidth_mbps": choice.get("in_bandwidth_mbps"),
                "out_bandwidth_mbps": choice.get("out_bandwidth_mbps"),
            }
        )
    # Choices of interfaces the device no longer reports are listed too.
    for name, choice in settings.items():
        if name in seen:
            continue
        stored = choice.get("monitored")
        rows.append(
            {
                "if_index": None,
                "name": name,
                "alias": "",
                "if_type": None,
                "if_type_name": None,
                "status": "",
                "speed_mbps": None,
                "monitored": None,
                "skip_reason": "",
                "rule_reason": rule_skips({"name": name}),
                "setting_monitored": None if stored is None else bool(stored),
                "in_bandwidth_mbps": choice.get("in_bandwidth_mbps"),
                "out_bandwidth_mbps": choice.get("out_bandwidth_mbps"),
            }
        )
    rows.sort(key=lambda r: (r["if_index"] is None, r["if_index"] or 0, r["name"]))
    return {"host_id": host_id, "interfaces": rows, "type_names": {str(k): v for k, v in IF_TYPE_NAMES.items()}}
