"""Design checks: what a check that compares several devices may ask
(docs/superpowers/specs/2026-12-30-design-checks-design.md).

Pure: the kinds, the settings of each kind, the forms a selection of devices
takes, and the names of a check's alerts. The API and storage are
``netcontrol/routes/design_checks.py`` and ``routes/db/design_checks.py``.
It imports nothing from compliance or intended configuration.

A design check never holds an expected value for one device: every setting
here says how devices are compared with each other.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from routes.user_regex import compile_user_regex

ALERT_TYPE = "design_check"

LINK_KINDS: tuple[str, ...] = (
    "link_speed_duplex",
    "link_vlans",
    "link_native_vlan",
    "link_subnet",
    "link_ospf",
    "link_port_channel",
    "link_mtu",
)
SHARED_KINDS: tuple[str, ...] = ("gateway_group", "bgp_session")
SET_KINDS: tuple[str, ...] = ("same_value", "root_in_set", "linked_to")
# What routing should look like (netcontrol/design_routing.py, which also
# judges ``bgp_session``).
ROUTING_KINDS: tuple[str, ...] = ("routing_neighbors", "unique_router_id", "ospf_area", "route_path", "default_route")
# What redundancy should look like (netcontrol/design_redundancy.py, which
# also judges ``root_in_set`` and ``linked_to``).
REDUNDANCY_KINDS: tuple[str, ...] = ("gateway_active", "pair_health", "pair_alike")
# Which traffic must pass and which must never pass, judged by path trace
# (netcontrol/design_traffic.py).
TRAFFIC_KINDS: tuple[str, ...] = ("traffic_allowed", "traffic_denied")
KINDS: tuple[str, ...] = (*LINK_KINDS, *SHARED_KINDS, *SET_KINDS, *ROUTING_KINDS, *REDUNDANCY_KINDS, *TRAFFIC_KINDS)
# Kinds with one result per device: one device is enough to be judged.
DEVICE_KINDS: tuple[str, ...] = ("linked_to", "routing_neighbors", "route_path", "default_route", "pair_health")
# Kinds whose first selection names an intention (the devices meant to be
# active, the intended roots): one device is enough there too.
INTENDED_KINDS: tuple[str, ...] = ("gateway_active", "root_in_set")

# Kinds whose data no collection stores yet: they cannot be chosen. None now.
NOT_COLLECTED: dict[str, str] = {}

# Kinds with a second selection, and what it holds.
SECOND_SELECTION: dict[str, str] = {
    "linked_to": "the devices to be linked to",
    "root_in_set": "the devices whose spanning tree is read",
    "routing_neighbors": "the devices to be routing neighbors of",
    "route_path": "the devices the preferred path goes through",
    "gateway_active": "the devices meant to be standby",
    "traffic_allowed": "the devices that hold the networks the traffic goes to",
    "traffic_denied": "the devices that hold the networks the traffic goes to",
}

# What a ``same_value`` check can compare.
VALUES: tuple[str, ...] = ("software_version", "model", "vlans", "stp_mode", "ospf_areas", "config")
SPLIT_BY: tuple[str, ...] = ("", "site", "platform", "model", "role")
SPLIT_KINDS: tuple[str, ...] = ("same_value", "root_in_set")

PATTERN_MAX = 500
VLANS_MAX = 200
MIN_LINKS_MAX = 16
# The routing protocols a neighbor or a router ID is read from, and how a
# default route may be asked to be learned ('' for any way).
PROTOCOLS: tuple[str, ...] = ("ospf", "bgp")
LEARNED: tuple[str, ...] = ("", "static", "ospf", "bgp")
# What the two members of a pair can be compared on: the virtual addresses
# each holds, the VLANs defined, the software version and the model.
PAIR_COMPARE: tuple[str, ...] = ("gateways", "vlans", "version", "model")
PAIR_COMPARE_DEFAULT: tuple[str, ...] = ("gateways", "vlans")
# The traffic a path is traced for ('' for any traffic), and how many networks
# one side may be narrowed to.
TRAFFIC_PROTOCOLS: tuple[str, ...] = ("", "tcp", "udp", "icmp")
TRAFFIC_NETWORKS_MAX = 50
ZONE_MAX = 100

# The yes-or-no settings of each kind, all off unless sent.
_OPTIONS: dict[str, tuple[str, ...]] = {
    "link_speed_duplex": ("one_end",),
    "link_mtu": ("one_end",),
    "link_vlans": ("one_end", "require_defined"),
    "link_native_vlan": ("one_end",),
    "link_subnet": ("one_end",),
    "link_ospf": ("one_end", "same_cost"),
    "link_port_channel": ("one_end",),
    "gateway_group": ("at_least_two",),
    "bgp_session": (),
    "same_value": (),
    "root_in_set": (),
    "linked_to": (),
    "routing_neighbors": (),
    "unique_router_id": (),
    "ospf_area": (),
    "route_path": (),
    "default_route": (),
    "gateway_active": (),
    "pair_health": (),
    "pair_alike": (),
    "traffic_allowed": (),
    "traffic_denied": (),
}
_TRAFFIC_SETTINGS = ("protocol", "port", "from_zone", "to_zone", "from_networks", "to_networks")
# The other settings of each kind.
_SETTINGS: dict[str, tuple[str, ...]] = {
    "same_value": ("value", "pattern", "split_by"),
    "root_in_set": ("vlans", "split_by"),
    "linked_to": ("min_links",),
    "routing_neighbors": ("protocol", "min_neighbors"),
    "unique_router_id": ("protocol",),
    "route_path": ("network", "backup_via"),
    "default_route": ("learned",),
    "pair_alike": ("compare",),
    "traffic_allowed": _TRAFFIC_SETTINGS,
    "traffic_denied": _TRAFFIC_SETTINGS,
}


def alert_metric(check_id: int) -> str:
    return f"design_check_{int(check_id)}"


# ── The alert of a check ─────────────────────────────────────────────────────

# What a check's alert is about (``routes.db.monitoring.ALERT_SUBJECT_KINDS``);
# its ref is the check's id. It has no inventory host: it names several.
ALERT_SUBJECT_KIND = "design_check"
# The devices an alert's text names; the others are counted.
ALERT_NAMES_MAX = 10


def alert_key(check_id: int) -> str:
    """The dedup key of a check's one alert."""
    return f"design_check:{int(check_id)}"


def alert_decision(rows: Iterable[dict], *, alert_not_read: bool, quiet: Callable[[int], bool]) -> dict[str, Any]:
    """What a check's stored results ask of its one alert.

    ``rows``: the check's results with ``host_ids``, ``result`` and
    ``last_read`` (the result when last read). ``quiet(host_id)``: whether a
    suppression or a maintenance window silences this check's alert for that
    device (0: for an alert with no device). ``alert_not_read``: the check
    asks for an alert on missing data too.

    Returns ``raise`` (an alert is to be open, about ``differing`` and
    ``unread``: the ids of the devices of the subjects that fail, and of
    those not read when that was asked for), ``hold`` (no alert is to be
    raised, and an open one is not to be resolved) and ``agree`` (a subject
    was read and passes).

    - A failing subject one of whose devices is quiet raises nothing, and
      holds an open alert: it still differs.
    - A subject that is not read raises nothing unless ``alert_not_read``.
      One that failed when it was last read holds an open alert: missing
      data is not agreement.
    - ``excepted`` and ``pass`` ask for nothing."""
    differing: set[int] = set()
    unread: set[int] = set()
    raised = hold = agree = False
    subjects = 0
    for row in rows:
        result = str(row.get("result") or "")
        if result == "pass":
            agree = True
            continue
        if result not in ("fail", "not_read"):
            continue
        devices = [int(host_id) for host_id in row.get("host_ids") or [] if int(host_id) > 0]
        silenced = any(quiet(host_id) for host_id in devices) if devices else quiet(0)
        if result == "fail":
            if silenced:
                hold = True
            else:
                raised = True
                subjects += 1
                differing.update(devices)
        else:
            if str(row.get("last_read") or "") == "fail":
                hold = True
            if alert_not_read:
                if silenced:
                    hold = True
                else:
                    raised = True
                    unread.update(devices)
    return {
        "raise": raised,
        "hold": hold,
        "agree": agree,
        "differing": sorted(differing),
        "unread": sorted(unread - differing),
        "subjects": subjects,
    }


def _named(host_ids: list[int], names: Mapping[int, str]) -> str:
    shown = sorted(names.get(host_id) or f"device {host_id}" for host_id in host_ids)
    more = len(shown) - ALERT_NAMES_MAX
    listed = ", ".join(shown[:ALERT_NAMES_MAX])
    return f"{listed} and {more} more" if more > 0 else listed


def _devices(count: int) -> str:
    return f"{count} device{'' if count == 1 else 's'}"


def alert_message(name: str, decision: Mapping[str, Any], names: Mapping[int, str]) -> str:
    """The text of a check's alert: the check and the devices that differ,
    then those that could not be read when the check asks for that. The same
    results give the same text, so a text that changed is a change."""
    differing, unread = list(decision["differing"]), list(decision["unread"])
    parts: list[str] = []
    if differing:
        parts.append(f'Design check "{name}" failed on {_devices(len(differing))}: {_named(differing, names)}.')
    elif decision.get("subjects"):
        count = int(decision["subjects"])
        parts.append(
            f'Design check "{name}" failed on {count} result{"" if count == 1 else "s"} with no inventory device.'
        )
    if unread:
        read = f"{_devices(len(unread))}: {_named(unread, names)}."
        parts.append(f"Not read: {read}" if parts else f'Design check "{name}" could not be read on {read}')
    elif not parts:
        parts.append(f'Design check "{name}" could not be read.')
    return " ".join(parts)


def _whole_number(raw: object, name: str, low: int, high: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not low <= raw <= high:
        raise ValueError(f"{name}: a whole number from {low} to {high}")
    return raw


def _config_pattern(raw: object) -> str:
    """The pattern of a value taken from the configuration: RE2, with the
    one capture group whose text is compared between devices."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("pattern: Type a regular expression with one capture group")
    pattern = raw.strip()
    if len(pattern) > PATTERN_MAX:
        raise ValueError(f"pattern: At most {PATTERN_MAX} characters")
    try:
        compiled = compile_user_regex(pattern, ignore_case=False, multiline=True)
    except ValueError as exc:
        raise ValueError(f"pattern: Not a supported regular expression: {exc}") from exc
    if getattr(compiled, "groups", None) != 1:
        raise ValueError("pattern: Exactly one capture group is needed: its text is what the devices are compared on")
    return pattern


def _protocol(raw: object) -> str:
    if raw not in PROTOCOLS:
        raise ValueError("protocol: Choose the routing protocol: " + " or ".join(PROTOCOLS))
    return str(raw)


def clean_network(raw: object) -> str:
    """The network a path is checked to: a prefix as the route tables spell
    it; ``default`` is ``0.0.0.0/0``. Raises ``ValueError`` otherwise."""
    text = str(raw or "").strip().lower() if isinstance(raw, str) else ""
    if text == "default":
        return "0.0.0.0/0"
    try:
        return str(ipaddress.ip_network(text, strict=False))
    except ValueError:
        raise ValueError("network: Type the network as a prefix such as 192.0.2.0/24, or default") from None


def _zone(raw: object, name: str) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str) or len(raw.strip()) > ZONE_MAX:
        raise ValueError(f"{name}: The name of a zone, at most {ZONE_MAX} characters; empty for every zone")
    return raw.strip()


def _networks(raw: object, name: str) -> list[str]:
    """Networks as prefixes, each once, in the order sent."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > TRAFFIC_NETWORKS_MAX:
        raise ValueError(f"{name}: A list of at most {TRAFFIC_NETWORKS_MAX} networks; empty for every network")
    found: list[str] = []
    for each in raw:
        try:
            network = str(ipaddress.ip_network(each.strip() if isinstance(each, str) else "", strict=False))
        except ValueError:
            raise ValueError(f"{name}: Type each network as a prefix such as 192.0.2.0/24") from None
        if network not in found:
            found.append(network)
    return found


def _traffic_params(raw: dict[str, Any]) -> dict[str, Any]:
    """The settings of a check of which traffic must or must never pass:
    the traffic, and what narrows the networks of each side."""
    protocol = raw.get("protocol") or ""
    if protocol not in TRAFFIC_PROTOCOLS:
        raise ValueError("protocol: Choose the traffic: tcp, udp or icmp; empty for any traffic")
    port = raw.get("port")
    if port is not None:
        if protocol not in ("tcp", "udp"):
            raise ValueError("port: Only tcp and udp traffic has a port")
        port = _whole_number(port, "port", 1, 65535)
    return {
        "protocol": protocol,
        "port": port,
        "from_zone": _zone(raw.get("from_zone"), "from_zone"),
        "to_zone": _zone(raw.get("to_zone"), "to_zone"),
        "from_networks": _networks(raw.get("from_networks"), "from_networks"),
        "to_networks": _networks(raw.get("to_networks"), "to_networks"),
    }


def clean_params(kind: str, raw: object) -> dict[str, Any]:
    """The settings of a check of ``kind``, checked and complete. Raises
    ``ValueError`` with what is wrong, written for the user."""
    if kind not in KINDS:
        raise ValueError("kind: Unknown kind of design check")
    if kind in NOT_COLLECTED:
        raise ValueError(f"kind: {NOT_COLLECTED[kind]}, so this kind cannot be chosen")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("params: Must be an object of settings")
    options, settings = _OPTIONS[kind], _SETTINGS.get(kind, ())
    unknown = sorted(str(key) for key in raw if key not in options and key not in settings)
    if unknown:
        raise ValueError(f"params: {unknown[0]} is not a setting of this kind")
    params: dict[str, Any] = {}
    for name in options:
        value = raw.get(name, False)
        if not isinstance(value, bool):
            raise ValueError(f"{name}: Must be true or false")
        params[name] = value
    if kind in SPLIT_KINDS:
        split = raw.get("split_by") or ""
        if split not in SPLIT_BY:
            raise ValueError("split_by: Split by nothing, site, platform, model or role")
        params["split_by"] = split
    if kind == "same_value":
        value = raw.get("value")
        if value not in VALUES:
            raise ValueError("value: Choose what the devices are compared on: " + ", ".join(VALUES))
        params["value"] = value
        if value == "config":
            params["pattern"] = _config_pattern(raw.get("pattern"))
        elif raw.get("pattern") not in (None, ""):
            raise ValueError("pattern: Only a value taken from the configuration has a pattern")
    elif kind == "root_in_set":
        vlans = raw.get("vlans", [])
        if not isinstance(vlans, list) or len(vlans) > VLANS_MAX:
            raise ValueError(f"vlans: A list of at most {VLANS_MAX} VLAN numbers; empty for every VLAN")
        params["vlans"] = sorted({_whole_number(vlan, "vlans", 1, 4094) for vlan in vlans})
    elif kind == "linked_to":
        params["min_links"] = _whole_number(raw.get("min_links", 2), "min_links", 1, MIN_LINKS_MAX)
    elif kind == "routing_neighbors":
        params["protocol"] = _protocol(raw.get("protocol", "ospf"))
        # 0: a neighbor of every device of the second selection.
        params["min_neighbors"] = _whole_number(raw.get("min_neighbors", 0), "min_neighbors", 0, MIN_LINKS_MAX)
    elif kind == "unique_router_id":
        params["protocol"] = _protocol(raw.get("protocol", "ospf"))
    elif kind == "route_path":
        params["network"] = clean_network(raw.get("network"))
        backup = raw.get("backup_via")
        if backup is not None:
            try:
                selection_form(backup)
            except ValueError as exc:
                raise ValueError(f"backup_via: {exc}") from exc
        # The devices the backup path goes through; None: no backup is asked for.
        params["backup_via"] = backup
    elif kind == "default_route":
        learned = raw.get("learned") or ""
        if learned not in LEARNED:
            raise ValueError("learned: Choose how the default route is learned: static, ospf or bgp; empty for any way")
        params["learned"] = learned
    elif kind == "pair_alike":
        compare = raw.get("compare", list(PAIR_COMPARE_DEFAULT))
        if not isinstance(compare, list) or not compare or any(what not in PAIR_COMPARE for what in compare):
            raise ValueError("compare: A list of what the two members are compared on: " + ", ".join(PAIR_COMPARE))
        params["compare"] = [what for what in PAIR_COMPARE if what in compare]
    elif kind in TRAFFIC_KINDS:
        params.update(_traffic_params(raw))
    return params


# ── Selections ───────────────────────────────────────────────────────────────

ALL = "all"
DYNAMIC_GROUP = "dynamic_group"
FILTER = "filter"


def selection_form(raw: object) -> str:
    """Which of the forms a selection takes: ``ALL`` (``{"all": true}``),
    ``DYNAMIC_GROUP`` (``{"dynamic_group_id": n}``) or ``FILTER`` (the
    criteria of a dynamic group, checked by its own validator). Raises
    ``ValueError`` for one that mixes them or is empty."""
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Choose the devices: every device, a saved dynamic group, or criteria")
    if "all" in raw:
        if raw != {"all": True}:
            raise ValueError("Every device is chosen with all set to true and nothing else")
        return ALL
    if "dynamic_group_id" in raw:
        group_id = raw["dynamic_group_id"]
        if len(raw) != 1 or isinstance(group_id, bool) or not isinstance(group_id, int) or group_id <= 0:
            raise ValueError("A saved dynamic group is chosen by its id and nothing else")
        return DYNAMIC_GROUP
    return FILTER


def names_one_device(selection: dict[str, Any]) -> bool:
    """Whether the selection can only ever hold one device: a search for
    one whole name (``^name$``) with no alternative in it."""
    search = selection.get("search")
    if not isinstance(search, dict) or search.get("mode") != "regex":
        return False
    pattern = str(search.get("value") or "")
    if not (pattern.startswith("^") and pattern.endswith("$")):
        return False
    literal = re.sub(r"\\[.\-]", "", pattern[1:-1])
    return bool(literal) and re.fullmatch(r"[A-Za-z0-9_\-]+", literal) is not None


def refuse_lone_device(kind: str, params: dict[str, Any], selection: dict[str, Any]) -> None:
    """Raise ``ValueError`` for a configuration value compared on a single
    named device: that grades one device, which is compliance's question."""
    if kind == "same_value" and params.get("value") == "config" and names_one_device(selection):
        raise ValueError(
            "selection: A value taken from the configuration is compared between devices; "
            "a single named device has nothing to be compared with. Use a compliance rule for one device"
        )
