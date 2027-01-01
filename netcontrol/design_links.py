"""Design checks: comparing the two ends of a link
(docs/superpowers/specs/2026-12-30-design-checks-design.md).

Pure: it is handed the links, the port tables and the routing state captures
already stored, and decides one result per link. It reads nothing itself and
imports nothing from compliance or intended configuration.

A link is a neighbor table row whose far end is an inventory device and that
names the port on both sides. Reported from both sides it is one subject.

What is compared, per kind:

* ``link_speed_duplex``: the speed and the duplex of the two ports.
* ``link_mtu``: their MTU.
* ``link_vlans``: the VLANs two trunks allow, or the VLAN of two access
  ports; with ``require_defined``, also that a VLAN the link carries is
  defined on both devices or on neither.
* ``link_native_vlan``: the native VLAN of two trunks.
* ``link_port_channel``: whether both ports are in a port channel, both
  bundled, in port channels with the same number of members.
* ``link_ospf``: the routing neighbor. Both ports are in OSPF in the same
  area and each device lists the other as a neighbor on that port, in a
  settled state; with ``same_cost``, at the same cost.

Every result names both devices and ports and holds both values. The rule
for an end that could not be read: it never makes a pass, and it makes a
failure only when the values that were read already differ. Otherwise the
result is ``not_read`` with the reason beside the device it concerns.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.drivers import parse_vlan_ranges
from netcontrol.interface_rules import port_key as _port_key
from netcontrol.service_status import iso_z, parse_utc

PASS = "pass"
FAIL = "fail"
NOT_READ = "not_read"
EXCEPTED = "excepted"

SUBJECT_KIND = "link"
KINDS: tuple[str, ...] = (
    "link_speed_duplex",
    "link_mtu",
    "link_vlans",
    "link_native_vlan",
    "link_port_channel",
    "link_ospf",
)
# The routing state capture a kind reads, for the kinds that read one.
CAPTURES: dict[str, str] = {"link_port_channel": "port_channel", "link_ospf": "ospf"}
# A check stores at most this many subjects; the rest are not judged.
MAX_SUBJECTS = 20_000

_DUPLEX = ("full", "half")
_SETTLED = ("FULL", "2WAY")
_CAPTURE_LABEL = {
    "port_channel": "port channels",
    "ospf": "OSPF",
    "bgp": "BGP",
    "gateway": "gateway groups",
    "pair": "pair state",
}
# The devices named in one sentence; beyond these, how many more.
NAMED_MAX = 5
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

Subject = dict[str, Any]
End = dict[str, Any]
Result = dict[str, Any]
# A difference: its stable key (what an exception accepts) and its sentence.
Difference = tuple[str, str]


# ── Subjects ─────────────────────────────────────────────────────────────────


def link_subjects(links: Iterable[dict], selected: Iterable[int], *, one_end: bool = False) -> list[Subject]:
    """One subject per link between two inventory devices, from the
    ``topology_links`` rows. A link is covered when both ends are in
    ``selected``; with ``one_end``, when either is. A row that names no port
    on one side, or whose far end is no inventory device, is no subject."""
    chosen = {int(host_id) for host_id in selected}
    found: dict[str, Subject] = {}
    for row in links:
        source, target = row.get("source_host_id"), row.get("target_host_id")
        near, far = str(row.get("source_interface") or "").strip(), str(row.get("target_interface") or "").strip()
        if source is None or target is None or int(source) == int(target) or not near or not far:
            continue
        ends = sorted(
            [
                {"host_id": int(source), "port_key": _port_key(near), "port": near, "own": True},
                {"host_id": int(target), "port_key": _port_key(far), "port": far, "own": False},
            ],
            key=lambda end: (end["host_id"], end["port_key"]),
        )
        inside = [end["host_id"] in chosen for end in ends]
        if not (any(inside) if one_end else all(inside)):
            continue
        key = "link:" + "|".join(f"{end['host_id']}:{end['port_key']}" for end in ends)
        subject = found.setdefault(key, {"key": key, "ends": ends})
        # The name a device prints for its own port wins over the name its
        # neighbor reports for it.
        for stored, seen in zip(subject["ends"], ends, strict=True):
            if seen["own"] and not stored["own"]:
                stored.update(port=seen["port"], own=True)
    return [found[key] for key in sorted(found)]


# ── Readings ─────────────────────────────────────────────────────────────────

_PORT_FIELDS = ("speed_mbps", "duplex", "mtu")


def _moment(value: Any) -> datetime:
    return parse_utc(value) or _EPOCH


def port_table(rows: Iterable[dict]) -> dict[str, dict[str, Any]]:
    """A device's ``interface_inventory`` rows by port, the port named as
    ``interface_rules.port_key`` writes it. A port can have two rows (one
    read over SNMP, one over SSH, spelled differently): each value is taken
    from the newest row that holds it, with that row's time. ``vlans`` is
    the access VLAN, the allowed VLANs and the native VLAN of the newest row
    that holds an access VLAN or allowed VLANs."""
    table: dict[str, dict[str, Any]] = {}
    for row in sorted(rows, key=lambda row: _moment(row.get("collected_at")), reverse=True):
        key = _port_key(str(row.get("name") or ""))
        if not key:
            continue
        port = table.setdefault(key, {"seen_at": row.get("collected_at"), "at": {}})
        for field in _PORT_FIELDS:
            value = row.get(field)
            if field == "duplex":
                value = str(value or "").lower()
                value = value if value in _DUPLEX else ""
            if value and field not in port:
                port[field], port["at"][field] = value, row.get("collected_at")
        trunk = str(row.get("trunk_vlans") or "").strip()
        access = int(row.get("access_vlan") or 0)
        if "vlans" not in port and (trunk or access):
            port["vlans"] = {"trunk": trunk, "access": access, "native": int(row.get("native_vlan") or 0)}
            port["at"]["vlans"] = row.get("collected_at")
    return table


class _Readings:
    """What an evaluation reads from, with the time and the oldest reading
    accepted. ``hosts``: id -> row; ``ports``: host id -> ``port_table``;
    ``states``: host id -> capture kind -> ``routing_state_captures`` row;
    ``vlans``: host id -> the VLANs defined on it (absent: not read)."""

    def __init__(self, data: dict[str, Any], now: datetime, max_age_hours: int) -> None:
        self.hosts: dict[int, dict] = data.get("hosts") or {}
        self.ports: dict[int, dict[str, dict[str, Any]]] = data.get("ports") or {}
        self.states: dict[int, dict[str, dict]] = data.get("states") or {}
        self.vlans: dict[int, set[int]] = data.get("vlans") or {}
        self.now = now
        self.max_age = timedelta(hours=max_age_hours)
        self._decoded: dict[tuple[int, str], dict] = {}

    def device(self, end: End) -> str:
        host = self.hosts.get(end["host_id"]) or {}
        return str(host.get("hostname") or f"device {end['host_id']}")

    def named(self, end: End) -> str:
        return f"{self.device(end)} {end['port']}"

    def name(self, host_id: int) -> str:
        return self.device({"host_id": int(host_id)})

    def names(self, host_ids: Iterable[int]) -> str:
        """Device names in a sentence; beyond a few, how many more."""
        found = sorted({self.name(host_id) for host_id in host_ids})
        if len(found) > NAMED_MAX:
            return ", ".join(found[:NAMED_MAX]) + f" and {len(found) - NAMED_MAX} more"
        return found[0] if len(found) == 1 else ", ".join(found[:-1]) + " and " + found[-1] if found else ""

    def too_old(self, at: Any) -> str:
        """Why a reading taken at ``at`` is not accepted; '' when it is."""
        moment = parse_utc(at)
        if moment is None:
            return "never read"
        age = self.now - moment
        if age <= self.max_age:
            return ""
        hours = int(age.total_seconds() // 3600)
        return f"last read {hours // 24} days ago" if hours >= 48 else f"last read {hours} hours ago"

    def port(self, end: End, field: str, what: str) -> tuple[Any, Any, str]:
        """``(value, read at, why not)`` of one reading of an end's port."""
        table = self.ports.get(end["host_id"])
        if not table:
            return None, None, "its ports were never collected: collect this device again"
        port = table.get(end["port_key"])
        if port is None:
            return None, None, f"{end['port']} is not in its port table"
        if field not in port:
            return None, port.get("seen_at"), f"{what} of {end['port']} was not read"
        at = port["at"][field]
        old = self.too_old(at)
        return (None if old else port[field]), at, old

    def state(self, end: End, capture: str) -> tuple[dict | None, Any, str]:
        """``(state, read at, why not)`` of a device's newest capture."""
        row = (self.states.get(end["host_id"]) or {}).get(capture)
        label = _CAPTURE_LABEL[capture]
        if row is None:
            return None, None, f"{label} never collected: collect this device again"
        at = row.get("checked_at") or row.get("captured_at")
        if str(row.get("status") or "") != "ok" or row.get("truncated"):
            return None, at, str(row.get("reason") or "").strip() or f"{label} could not be read on this device"
        old = self.too_old(at)
        if old:
            return None, at, old
        cached = (end["host_id"], capture)
        if cached not in self._decoded:
            try:
                decoded = json.loads(row.get("state_json") or "{}")
            except ValueError:
                decoded = None
            self._decoded[cached] = decoded if isinstance(decoded, dict) else {}
        return self._decoded[cached], at, ""


# ── Results ──────────────────────────────────────────────────────────────────


def _end(readings: _Readings, end: End, value: Any, at: Any, reason: str) -> dict[str, Any]:
    return {
        "host_id": end["host_id"],
        "device": readings.device(end),
        "port": end["port"],
        "value": value,
        "read_at": iso_z(at),
        "reason": reason,
    }


def _decided(
    subject: Subject,
    ends: list[dict[str, Any]],
    differences: list[Difference],
    passed: str,
    *,
    kind: str = SUBJECT_KIND,
    notes: Iterable[str] = (),
) -> Result:
    """The result of a subject from its ends as read and the differences
    found between the values that were read. ``kind``: what the subject is;
    ``notes``: why it cannot be decided, where no single end is the reason."""
    missing = [f"{end['device']}: {end['reason']}" for end in ends if end["reason"]] + list(notes)
    if differences:
        result, summary = FAIL, "; ".join(text for _key, text in differences)
    elif missing:
        result, summary = NOT_READ, "; ".join(missing)
    else:
        result, summary = PASS, passed
    return {
        "subject_key": subject["key"],
        "subject_kind": kind,
        "host_ids": sorted({end["host_id"] for end in ends}),
        "result": result,
        "summary": summary,
        "difference": ";".join(sorted(key for key, _text in differences)) if result == FAIL else "",
        "values": {"ends": ends},
    }


def _differs(name: str, label: str, unit: str, first: Any, second: Any) -> list[Difference]:
    """The difference of one value read on both ends; none when either end
    was not read or they agree."""
    if first is None or second is None or first == second:
        return []
    return [(f"{name}:{first}|{second}", f"{label} differs: {first} and {second}{unit}")]


def vlan_ranges(vlans: Iterable[int]) -> str:
    """VLAN numbers as ranges: ``10,20-22``."""
    out: list[str] = []
    run: list[int] = []
    for vlan in [*sorted(set(vlans)), None]:
        if run and vlan is not None and vlan == run[-1] + 1:
            run.append(vlan)
            continue
        if run:
            out.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
        run = [] if vlan is None else [vlan]
    return ",".join(out)


def _only(name: str, verb: str, vlans: set[int], readings: _Readings, end: End) -> list[Difference]:
    if not vlans:
        return []
    text = vlan_ranges(vlans)
    subject = f"VLAN {text} is" if len(vlans) == 1 else f"VLANs {text} are"
    return [(f"{name}:{end['host_id']}:{text}", f"{subject} {verb} on {readings.device(end)} only")]


# ── The kinds ────────────────────────────────────────────────────────────────


def _speed_duplex(readings: _Readings, subject: Subject, _params: dict[str, Any]) -> Result | None:
    ends, speeds, duplexes = [], [], []
    for end in subject["ends"]:
        speed, speed_at, no_speed = readings.port(end, "speed_mbps", "the speed")
        duplex, duplex_at, no_duplex = readings.port(end, "duplex", "the duplex")
        speeds.append(speed)
        duplexes.append(duplex)
        at = min((at for at in (speed_at, duplex_at) if at), key=_moment, default=None)
        ends.append(_end(readings, end, {"speed_mbps": speed, "duplex": duplex}, at, no_speed or no_duplex))
    differences = _differs("speed", "Speed", " Mb/s", *speeds) + _differs("duplex", "Duplex", "", *duplexes)
    return _decided(subject, ends, differences, f"Both ends read {speeds[0]} Mb/s, {duplexes[0]} duplex")


def _mtu(readings: _Readings, subject: Subject, _params: dict[str, Any]) -> Result | None:
    ends, values = [], []
    for end in subject["ends"]:
        mtu, at, reason = readings.port(end, "mtu", "the MTU")
        values.append(mtu)
        ends.append(_end(readings, end, {"mtu": mtu}, at, reason))
    return _decided(subject, ends, _differs("mtu", "MTU", "", *values), f"Both ends read an MTU of {values[0]}")


def _vlans(readings: _Readings, subject: Subject, params: dict[str, Any]) -> Result | None:
    ends, read = [], []
    for end in subject["ends"]:
        vlans, at, reason = readings.port(end, "vlans", "the VLAN list")
        value: dict[str, Any] | None = None
        carried: set[int] | None = None
        if vlans is not None:
            trunk = bool(vlans["trunk"])
            carried = parse_vlan_ranges(vlans["trunk"]) if trunk else {int(vlans["access"])}
            value = (
                {"mode": "trunk", "vlans": vlan_ranges(carried)}
                if trunk
                else {"mode": "access", "vlan": vlans["access"]}
            )
        read.append((value, carried))
        ends.append(_end(readings, end, value, at, reason))
    (first, first_vlans), (second, second_vlans) = read
    one, two = subject["ends"]
    differences: list[Difference] = []
    passed = "Both ends carry the same VLANs"
    if first is not None and second is not None and first_vlans is not None and second_vlans is not None:
        if first["mode"] != second["mode"]:
            words = {"trunk": "a trunk", "access": "an access port"}
            differences.append(
                (
                    f"mode:{first['mode']}|{second['mode']}",
                    f"{readings.named(one)} is {words[first['mode']]} and "
                    f"{readings.named(two)} is {words[second['mode']]}",
                )
            )
        elif first["mode"] == "access":
            differences += _differs("access", "Access VLAN", "", first["vlan"], second["vlan"])
            passed = f"Both ends are access ports in VLAN {first['vlan']}"
        else:
            differences += _only("allowed", "allowed", first_vlans - second_vlans, readings, one)
            differences += _only("allowed", "allowed", second_vlans - first_vlans, readings, two)
            passed = f"Both ends allow VLANs {first['vlans']}"
        if params.get("require_defined") and not differences:
            defined = [readings.vlans.get(end["host_id"]) for end in subject["ends"]]
            for stored, known in zip(ends, defined, strict=True):
                if known is None and not stored["reason"]:
                    stored["reason"] = "its VLAN table was never collected: collect this device again"
            if defined[0] is not None and defined[1] is not None:
                carried = first_vlans & second_vlans
                differences += _only("defined", "defined", (defined[0] - defined[1]) & carried, readings, one)
                differences += _only("defined", "defined", (defined[1] - defined[0]) & carried, readings, two)
    return _decided(subject, ends, differences, passed)


def _native_vlan(readings: _Readings, subject: Subject, _params: dict[str, Any]) -> Result | None:
    ends, values = [], []
    for end in subject["ends"]:
        vlans, at, reason = readings.port(end, "vlans", "the VLAN list")
        native = None
        if vlans is not None:
            if not vlans["trunk"]:
                # An access port has no native VLAN: its VLAN is link_vlans's question.
                return None
            native = vlans["native"] or None
            if native is None:
                reason = f"the native VLAN of {end['port']} was not read"
        values.append(native)
        ends.append(_end(readings, end, {"native_vlan": native}, at, reason))
    differences = _differs("native", "Native VLAN", "", *values)
    return _decided(subject, ends, differences, f"Both ends have the native VLAN {values[0]}")


def _channel_of(state: dict, port_key: str) -> dict[str, Any]:
    """What a device's port channel capture says of one port."""
    for channel in state.get("channels") or []:
        members = channel.get("members") or []
        for member in members:
            if _port_key(str(member.get("port") or "")) != port_key:
                continue
            flags = [m.get("bundled") for m in members]
            return {
                "port_channel": str(channel.get("name") or ""),
                "bundled": member.get("bundled"),
                "members": len(members),
                "bundled_members": None if any(flag is None for flag in flags) else sum(1 for flag in flags if flag),
            }
    return {"port_channel": None, "bundled": None, "members": 0, "bundled_members": None}


def _port_channel(readings: _Readings, subject: Subject, _params: dict[str, Any]) -> Result | None:
    ends, values = [], []
    for end in subject["ends"]:
        state, at, reason = readings.state(end, "port_channel")
        value = None if state is None else _channel_of(state, end["port_key"])
        values.append(value)
        ends.append(_end(readings, end, value, at, reason))
    first, second = values
    one, two = subject["ends"]
    differences: list[Difference] = []
    passed = "Neither end is in a port channel"
    # A member read as not bundled fails the link whatever the other end is.
    for end, value in zip(subject["ends"], values, strict=True):
        if value is not None and value["port_channel"] and value["bundled"] is False:
            differences.append(
                (
                    f"unbundled:{end['host_id']}:{end['port_key']}",
                    f"{end['port']} on {readings.device(end)} is not bundled in {value['port_channel']}",
                )
            )
    if first is not None and second is not None:
        if bool(first["port_channel"]) != bool(second["port_channel"]):
            inside, outside = (one, two) if first["port_channel"] else (two, one)
            channel = first["port_channel"] or second["port_channel"]
            differences.append(
                (
                    f"member:{inside['host_id']}",
                    f"{inside['port']} on {readings.device(inside)} is in {channel}; "
                    f"{outside['port']} on {readings.device(outside)} is in no port channel",
                )
            )
        elif first["port_channel"]:
            count = "bundled_members"
            if first[count] is None or second[count] is None:
                # A platform that does not say which members are bundled:
                # only membership is compared.
                count = "members"
            word = "bundled members" if count == "bundled_members" else "members"
            if first[count] != second[count]:
                differences.append(
                    (
                        f"{count}:{first[count]}|{second[count]}",
                        f"{first['port_channel']} on {readings.device(one)} has {first[count]} {word}, "
                        f"{second['port_channel']} on {readings.device(two)} has {second[count]}",
                    )
                )
            passed = f"Both ends are in a port channel with {first[count]} {word}"
    return _decided(subject, ends, differences, passed)


def _ospf_of(state: dict, port_key: str) -> dict[str, Any]:
    """What a device's OSPF capture says of one port: its area, cost and
    address, and the neighbors it lists on it."""
    for row in state.get("interfaces") or []:
        if _port_key(str(row.get("name") or "")) != port_key:
            continue
        neighbors = [
            {"address": str(n.get("address") or ""), "state": str(n.get("state") or "").upper()}
            for n in state.get("neighbors") or []
            if _port_key(str(n.get("interface") or "")) == port_key
        ]
        return {
            "ospf": True,
            "area": str(row.get("area") or ""),
            "cost": row.get("cost"),
            "address": str(row.get("address") or "").split("/")[0],
            "neighbors": neighbors,
        }
    return {"ospf": False}


def _neighbor_state(mine: dict[str, Any], peer_address: str) -> str:
    """The state this end holds the other end in; '' when it does not list
    it. Without the other end's address, any neighbor on the port is it."""
    states = [n["state"] for n in mine["neighbors"] if not peer_address or n["address"] == peer_address]
    return next((state for state in states if state in _SETTLED), states[0] if states else "")


def _ospf(readings: _Readings, subject: Subject, params: dict[str, Any]) -> Result | None:
    ends, values = [], []
    for end in subject["ends"]:
        state, at, reason = readings.state(end, "ospf")
        value = None if state is None else _ospf_of(state, end["port_key"])
        values.append(value)
        ends.append(_end(readings, end, value, at, reason))
    first, second = values
    one, two = subject["ends"]
    if first is not None and second is not None and not first["ospf"] and not second["ospf"]:
        return None  # a link on which neither end runs OSPF
    differences: list[Difference] = []
    passed = ""
    if first is not None and second is not None:
        if first["ospf"] != second["ospf"]:
            inside, outside, value = (one, two, first) if first["ospf"] else (two, one, second)
            differences.append(
                (
                    f"ospf:{inside['host_id']}",
                    f"{inside['port']} on {readings.device(inside)} is in OSPF area {value['area']}; "
                    f"{outside['port']} on {readings.device(outside)} is not in OSPF",
                )
            )
        else:
            differences += _differs("area", "Area", "", first["area"], second["area"])
            pairs = ((one, first, second, ends[0]), (two, second, first, ends[1]))
            for end, mine, theirs, stored in pairs:
                held = _neighbor_state(mine, theirs["address"])
                stored["value"] = {**mine, "neighbor": held or None}
                if not held:
                    at = f" at {theirs['address']}" if theirs["address"] else ""
                    differences.append(
                        (
                            f"neighbor:{end['host_id']}:none",
                            f"{readings.device(end)} lists no OSPF neighbor on {end['port']}{at}",
                        )
                    )
                elif held not in _SETTLED:
                    differences.append(
                        (
                            f"neighbor:{end['host_id']}:{held}",
                            f"{readings.device(end)} holds its OSPF neighbor on {end['port']} in state {held}",
                        )
                    )
            if params.get("same_cost"):
                differences += _differs("cost", "Cost", "", first["cost"], second["cost"])
                for value, stored in ((first, ends[0]), (second, ends[1])):
                    if value["cost"] is None and not stored["reason"]:
                        stored["reason"] = f"the OSPF cost of {stored['port']} was not read"
            passed = f"Both ends are OSPF neighbors in area {first['area']}"
    for stored in ends:
        if isinstance(stored["value"], dict):
            stored["value"] = {k: v for k, v in stored["value"].items() if k not in ("neighbors", "address")}
    return _decided(subject, ends, differences, passed)


# What the routing checks (netcontrol/design_routing.py) and the redundancy
# checks (netcontrol/design_redundancy.py) share with these.
Readings = _Readings
end_of = _end
decided = _decided
only = _only

_JUDGES: dict[str, Callable[[_Readings, Subject, dict[str, Any]], Result | None]] = {
    "link_speed_duplex": _speed_duplex,
    "link_mtu": _mtu,
    "link_vlans": _vlans,
    "link_native_vlan": _native_vlan,
    "link_port_channel": _port_channel,
    "link_ospf": _ospf,
}


def evaluate(
    kind: str,
    params: dict[str, Any],
    subjects: list[Subject],
    data: dict[str, Any],
    *,
    now: datetime,
    max_age_hours: int,
) -> list[Result]:
    """One result per link of ``subjects`` that the kind has something to
    say about (a link on which neither end runs OSPF, or between two access
    ports for the native VLAN, is left out). ``data`` is described at
    ``_Readings``. Raises ``KeyError`` for a kind that compares no link ends."""
    judge = _JUDGES[kind]
    readings = _Readings(data, now, max_age_hours)
    results = []
    for subject in subjects:
        result = judge(readings, subject, params)
        if result is not None:
            results.append(result)
    return results
