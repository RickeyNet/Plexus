"""Design checks: what redundancy should look like
(docs/superpowers/specs/2026-12-30-design-checks-design.md, "Redundancy").

Pure: it is handed the devices chosen, the gateway and pair captures, the
spanning tree roots, the neighbor links and the VLAN tables already stored,
and decides the results. It reads nothing itself and imports nothing from
compliance or intended configuration.

What is judged, per kind:

* ``gateway_active``: for each virtual address (HSRP, VRRP) the chosen
  devices hold, a device of the selection is the active one and the devices
  of the second selection that hold it are standby. One result per virtual
  address.
* ``root_in_set``: the spanning tree root of each VLAN (or of the VLANs
  named), as the devices of the second selection report it, is a device of
  the selection: the intended root. One result per VLAN.
* ``pair_health``: every device of the selection is one of a pair whose
  other unit is ready, with every interface the pair watches up. One result
  per device.
* ``pair_alike``: both members of a pair are configured alike. Two chosen
  devices that hold one virtual address are a pair, compared on what
  ``compare`` names (the virtual addresses each holds, the VLANs defined, the
  software version, the model); a device that reports a pair of its own (a
  firewall pair) is judged on whether its units are in sync. One result per
  pair.
* ``linked_to``: every device of the selection has links to at least
  ``min_links`` different devices of the second selection. One result per
  device.

Every result names its devices and holds what each was read as. The rule for
a reading that is missing (never collected, not read on the platform, too
old): it never makes a pass, and it makes a failure only when what was read
already decides it. Otherwise the result is ``not_read`` with the reason
beside the device it concerns. A device whose reading is missing and that is
part of no other result has a result of its own, so that no subject is
silently absent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from itertools import combinations
from typing import Any

from netcontrol import design_links as dl
from netcontrol.service_status import parse_utc

KINDS: tuple[str, ...] = ("gateway_active", "root_in_set", "pair_health", "pair_alike", "linked_to")

# The states a gateway group is held in, as the captures spell them, lowered.
_ACTIVE = ("active", "master")
_STANDBY = ("standby", "backup")
# A third device of a group listens while another one is the standby.
_WAITING = ("listen",)
# What ``split_by`` cuts a selection on, as the host rows name it.
_SPLIT_FIELD = {"site": "site_id", "platform": "device_type", "model": "model", "role": "role_id"}
_NEVER = "{what} never collected: collect this device again"

Result = dict[str, Any]
Difference = tuple[str, str]


def captures(kind: str, params: dict[str, Any]) -> tuple[str, ...]:
    """The routing state captures a check of ``kind`` reads."""
    if kind == "gateway_active":
        return ("gateway",)
    if kind == "pair_health":
        return ("pair",)
    if kind == "pair_alike":
        return ("gateway", "pair")
    return ()


def stp_roots(rows: Iterable[dict]) -> dict[int, dict[int, dict[str, Any]]]:
    """The spanning tree root each device reports per VLAN, from its
    ``stp_port_states`` rows: host id -> VLAN -> ``{"root", "is_root",
    "at"}``, of the newest row of the VLAN. A device with no row was never
    collected and has no entry."""
    found: dict[int, dict[int, dict[str, Any]]] = {}
    for row in rows:
        vlans = found.setdefault(int(row["host_id"]), {})
        vlan = int(row.get("vlan_id") or 0)
        at = row.get("collected_at")
        held = vlans.get(vlan)
        if held is None or _newer(at, held["at"]):
            vlans[vlan] = {
                "root": " ".join(str(row.get("root_bridge_id") or "").split()),
                "is_root": bool(row.get("is_root_bridge")),
                "at": at,
            }
    return found


def _newer(at: Any, than: Any) -> bool:
    """Whether ``at`` is a later moment than ``than``; a time not read is the earliest."""
    first, second = parse_utc(at), parse_utc(than)
    return first is not None and (second is None or first > second)


def _device(host_id: int) -> dict[str, Any]:
    return {"host_id": int(host_id), "port": ""}


class _Readings(dl.Readings):
    """The link readings, with what redundancy adds. ``links``: the
    ``topology_links`` rows; ``stp``: what ``stp_roots`` returns."""

    def __init__(self, data: dict[str, Any], now: datetime, max_age_hours: int) -> None:
        super().__init__(data, now, max_age_hours)
        self.links: list[dict] = data.get("links") or []
        self.stp: dict[int, dict[int, dict[str, Any]]] = data.get("stp") or {}

    def end(self, host_id: int, value: Any = None, at: Any = None, reason: str = "") -> dict[str, Any]:
        return dl.end_of(self, _device(host_id), value, at, reason)


def _result(
    key: str,
    kind: str,
    ends: list[dict[str, Any]],
    differences: list[Difference],
    passed: str,
    notes: Iterable[str] = (),
) -> Result:
    return dl.decided({"key": key}, ends, differences, passed, kind=kind, notes=notes)


def _alone(
    readings: _Readings, key: str, hosts: Iterable[int], used: list[Result], why: dict[int, tuple]
) -> list[Result]:
    """A result of its own (*not read*) for each device of ``hosts`` that is
    in no result of ``used``. ``why``: host id -> ``(read at, reason)``."""
    seen = {host_id for result in used for host_id in result["host_ids"]}
    return [
        _result(f"{key}:device:{host_id}", "device", [readings.end(host_id, None, *why[host_id])], [], "")
        for host_id in hosts
        if host_id not in seen
    ]


# ── Which device is active and which is standby ──────────────────────────────


def _held(state: dict) -> dict[str, str]:
    """Virtual address -> the state the device holds it in. An address
    every switch answers for (a virtual router with no election) is left
    out: it has no active and no standby."""
    held: dict[str, str] = {}
    for group in state.get("groups") or []:
        address = str(group.get("virtual_ip") or "")
        if address and group.get("protocol") != "varp" and address not in held:
            held[address] = str(group.get("state") or "")
    return held


def _gateways(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    # A device in both selections is meant to be active.
    meant = {host_id: "standby" for host_id in chosen["second"]} | {host_id: "active" for host_id in chosen["first"]}
    unread: dict[int, tuple] = {}
    read_at: dict[int, Any] = {}
    holders: dict[str, dict[int, str]] = {}
    for host_id in sorted(meant):
        state, at, reason = readings.state(_device(host_id), "gateway")
        if state is None:
            unread[host_id] = (at, reason)
            continue
        read_at[host_id] = at
        for virtual, held_as in _held(state).items():
            holders.setdefault(virtual, {})[host_id] = held_as
    results: list[Result] = []
    for address in sorted(holders):
        told = holders[address]
        ends = [
            readings.end(host_id, {"meant": meant[host_id], "state": told[host_id]}, read_at[host_id])
            for host_id in sorted(told)
        ]
        differences: list[Difference] = []
        by_role: dict[str, list[int]] = {"active": [], "standby": []}
        for host_id in sorted(told):
            role, state_name = meant[host_id], told[host_id].lower()
            by_role[role].append(host_id)
            right = _ACTIVE if role == "active" else (*_STANDBY, *_WAITING)
            if state_name not in right:
                differences.append(
                    (
                        f"{role}:{host_id}:{state_name}",
                        f"{readings.name(host_id)} is meant to be {role} for {address} and reads {told[host_id]}",
                    )
                )
        if len(by_role["active"]) > 1 and all(told[host_id].lower() in _ACTIVE for host_id in by_role["active"]):
            differences.append(
                (
                    "active:several:" + "|".join(str(host_id) for host_id in by_role["active"]),
                    f"{readings.names(by_role['active'])} are all active for {address}",
                )
            )
        # A role nobody holds, or holds only as a listener, is a failure once
        # every device meant for it was read: an unread one could hold it.
        waiting: list[int] = []
        for role in ("active", "standby"):
            listening = [host_id for host_id in by_role[role] if told[host_id].lower() in _WAITING]
            if by_role[role] and (role == "active" or len(listening) < len(by_role[role])):
                continue
            others = [host_id for host_id in sorted(unread) if meant[host_id] == role]
            if others:
                waiting += others
            elif listening:
                text = f"No device reads Standby for {address}: {readings.names(listening)} only listen"
                differences.append((f"{role}:none", text))
            else:
                differences.append((f"{role}:none", f"None of the devices meant to be {role} holds {address}"))
        if not differences:
            ends += [readings.end(host_id, None, *unread[host_id]) for host_id in waiting]
        passed = f"{address}: {readings.names(by_role['active'])} active, {readings.names(by_role['standby'])} standby"
        results.append(_result(f"gateway:{address}", "address", ends, differences, passed))
    return results + _alone(readings, "gateway", sorted(unread), results, unread)


# ── The intended spanning tree root ──────────────────────────────────────────

_STP_NEVER = _NEVER.format(what="its spanning tree was")


def _roots(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    field = _SPLIT_FIELD.get(str(params.get("split_by") or ""))
    named = [int(vlan) for vlan in params.get("vlans") or []]

    def part(host_id: int) -> str:
        return str((readings.hosts.get(host_id) or {}).get(field) or "") if field else ""

    groups: dict[str, list[int]] = {}
    for host_id in chosen["second"]:
        groups.setdefault(part(host_id), []).append(host_id)
    results: list[Result] = []
    for value in sorted(groups):
        readers = groups[value]
        allowed = [host_id for host_id in chosen["first"] if part(host_id) == value]
        vlans = named or sorted({vlan for host_id in readers for vlan in readings.stp.get(host_id, {})})
        for vlan in vlans:
            ends: list[dict[str, Any]] = []
            reported: dict[str, list[int]] = {}
            for host_id in readers:
                if host_id not in readings.stp:
                    ends.append(readings.end(host_id, None, None, _STP_NEVER))
                    continue
                reading = readings.stp[host_id].get(vlan)
                if reading is None:
                    continue  # the device is not in this VLAN
                old = readings.too_old(reading["at"])
                if old or not reading["root"]:
                    why = old or f"the root of VLAN {vlan} was not read"
                    ends.append(readings.end(host_id, None, reading["at"], why))
                    continue
                ends.append(readings.end(host_id, reading["root"], reading["at"]))
                reported.setdefault(reading["root"], []).append(host_id)
            differences: list[Difference] = []
            notes: list[str] = []
            good: set[int] = set()
            if not allowed:
                notes.append("Nothing to compare: no device is chosen to be the root")
            elif not ends:
                notes.append(f"No device read reports VLAN {vlan}")
            for bridge in sorted(reported) if allowed else ():
                # The root is the device that says of itself that it is.
                owners = sorted(
                    host_id
                    for host_id, told in readings.stp.items()
                    if (told.get(vlan) or {}).get("is_root") and told[vlan]["root"] == bridge
                )
                if set(owners) & set(allowed):
                    good |= set(owners) & set(allowed)
                elif owners:
                    text = f"The root of VLAN {vlan} is {readings.names(owners)}, which is not in the selection"
                    differences.append((f"root:{vlan}:" + "|".join(str(owner) for owner in owners), text))
                else:
                    # A chosen device whose spanning tree was never read could be it.
                    unknown = [host_id for host_id in allowed if host_id not in readings.stp]
                    listed = {end["host_id"] for end in ends}
                    ends += [readings.end(h, None, None, _STP_NEVER) for h in unknown if h not in listed]
                    if not unknown:
                        text = f"The root of VLAN {vlan} is the bridge {bridge}, which is none of the devices chosen"
                        differences.append((f"root:{vlan}:{bridge}", text))
            passed = f"The root of VLAN {vlan} is {readings.names(good)}"
            key = f"root:{value}:{vlan}" if field else f"root:{vlan}"
            results.append(_result(key, "vlan", ends, differences, passed, notes))
    never = {host_id: (None, _STP_NEVER) for host_id in chosen["second"] if host_id not in readings.stp}
    return results + _alone(readings, "root", sorted(never), results, never)


# ── A healthy partner ────────────────────────────────────────────────────────


def _units(state: dict) -> dict[str, str]:
    """Serial -> name of the units of a pair."""
    return {
        str(unit.get("serial") or ""): str(unit.get("name") or unit.get("serial") or "")
        for unit in state.get("units") or []
    }


def _partners(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    results: list[Result] = []
    for host_id in chosen["first"]:
        name = readings.name(host_id)
        state, at, reason = readings.state(_device(host_id), "pair")
        end = readings.end(host_id, None, at, reason)
        differences: list[Difference] = []
        passed = ""
        if state is not None:
            units = _units(state)
            end["value"] = {
                "paired": bool(state.get("paired")),
                "mode": str(state.get("mode") or ""),
                "health": str(state.get("health") or ""),
                "units": sorted(units.values()),
            }
            if not state.get("paired"):
                differences.append(("pair:alone", f"{name} has no partner: it runs {state.get('mode') or 'alone'}"))
            else:
                ready = state.get("standby_ready")
                if ready is None:
                    end["reason"] = "the health of its pair was not read"
                elif not ready:
                    text = (
                        f"The partner of {name} is not ready: the pair's health reads {state.get('health') or 'not OK'}"
                    )
                    differences.append(("pair:not_ready", text))
                for row in state.get("monitored") or []:
                    if row.get("up") is False:
                        unit, port = str(row.get("unit") or ""), str(row.get("interface") or "")
                        text = f"{port} of {units.get(unit, unit)} is down"
                        differences.append((f"pair:down:{unit}:{port}", text))
                passed = f"{name} has a partner that is ready ({', '.join(sorted(units.values()))})"
        results.append(_result(f"pair:{host_id}", "device", [end], differences, passed))
    return results


# ── Both members of a pair configured alike ──────────────────────────────────

_FACTS = {"version": ("software_version", "Software version"), "model": ("model", "Model")}


def _fact(readings: _Readings, what: str, ends: list[dict[str, Any]]) -> list[Difference]:
    """The difference of a value the two devices of a pair have one of each."""
    field, label = _FACTS[what]
    told = [str((readings.hosts.get(end["host_id"]) or {}).get(field) or "").strip() for end in ends]
    for end, value in zip(ends, told, strict=True):
        end["value"][what] = value
        if not value and not end["reason"]:
            end["reason"] = f"its {label.lower()} was not read"
    if not all(told) or told[0] == told[1]:
        return []
    text = f"{label} differs: {ends[0]['device']} has {told[0]}, {ends[1]['device']} has {told[1]}"
    return [(f"{what}:{told[0]}|{told[1]}", text)]


def _alike(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    compare = [str(what) for what in params.get("compare") or ()]
    held: dict[int, set[str]] = {}
    read_at: dict[int, Any] = {}
    unread: dict[int, tuple] = {}
    sharing: dict[str, list[int]] = {}
    for host_id in chosen["first"]:
        state, at, reason = readings.state(_device(host_id), "gateway")
        if state is None:
            unread[host_id] = (at, reason)
            continue
        read_at[host_id] = at
        held[host_id] = {str(g.get("virtual_ip") or "") for g in state.get("groups") or []} - {""}
        for address in held[host_id]:
            sharing.setdefault(address, []).append(host_id)
    pairs = sorted({pair for hosts in sharing.values() for pair in combinations(sorted(hosts), 2)})
    results: list[Result] = []
    for pair in pairs:
        ends = [readings.end(host_id, {}, read_at[host_id]) for host_id in pair]
        differences: list[Difference] = []
        if "gateways" in compare:
            for end, mine, theirs in zip(ends, pair, reversed(pair), strict=True):
                end["value"]["gateways"] = sorted(held[mine])
                for address in sorted(held[mine] - held[theirs]):
                    text = f"{address} is held by {end['device']} only"
                    differences.append((f"gateway:{mine}:{address}", text))
        if "vlans" in compare:
            vlans = [readings.vlans.get(host_id) for host_id in pair]
            for end, defined in zip(ends, vlans, strict=True):
                end["value"]["vlans"] = None if defined is None else dl.vlan_ranges(defined)
                if defined is None and not end["reason"]:
                    end["reason"] = "its VLANs were never collected: collect this device again"
            if vlans[0] is not None and vlans[1] is not None:
                differences += dl.only("vlans", "defined", vlans[0] - vlans[1], readings, ends[0])
                differences += dl.only("vlans", "defined", vlans[1] - vlans[0], readings, ends[1])
        for what in _FACTS:
            if what in compare:
                differences += _fact(readings, what, ends)
        passed = f"{ends[0]['device']} and {ends[1]['device']} are configured alike"
        results.append(
            _result("alike:" + "|".join(str(host_id) for host_id in pair), "pair", ends, differences, passed)
        )
    for host_id in chosen["first"]:
        # A device that reports a pair of its own: its units are in sync.
        state, at, _reason = readings.state(_device(host_id), "pair")
        if state is None or not state.get("paired"):
            continue
        units = [unit for unit in state.get("units") or [] if isinstance(unit, dict)]
        value = {"units": sorted(str(unit.get("name") or "") for unit in units), "in_sync": state.get("in_sync")}
        end = readings.end(host_id, value, at)
        differences = []
        if state.get("in_sync") is None:
            end["reason"] = "whether the units of its pair are in sync was not read"
        elif not state.get("in_sync"):
            out = sorted(
                str(unit.get("name") or unit.get("serial") or "") for unit in units if unit.get("in_sync") is False
            )
            text = f"The units of {readings.name(host_id)}'s pair are not in sync"
            differences.append(("sync:" + "|".join(out), text + (f": {', '.join(out)}" if out else "")))
        passed = f"The units of {readings.name(host_id)}'s pair are in sync"
        results.append(_result(f"alike:unit:{host_id}", "device", [end], differences, passed))
    return results + _alone(readings, "alike", sorted(unread), results, unread)


# ── A minimum number of links ────────────────────────────────────────────────


def _links(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    need = int(params.get("min_links") or 2)
    # Per device: when its own neighbor table was last read, and the devices
    # a link read recently enough ties it to, from either side.
    newest: dict[int, Any] = {}
    fresh: set[int] = set()
    linked: dict[int, set[int]] = {}
    for row in readings.links:
        source, target, at = int(row["source_host_id"]), row.get("target_host_id"), row.get("discovered_at")
        if source not in newest or _newer(at, newest[source]):
            newest[source] = at
        if readings.too_old(at):
            continue
        fresh.add(source)
        if target is not None and int(target) != source:
            linked.setdefault(source, set()).add(int(target))
            linked.setdefault(int(target), set()).add(source)
    results: list[Result] = []
    for host_id in chosen["first"]:
        name = readings.name(host_id)
        wanted = set(chosen["second"]) - {host_id}
        found = sorted(linked.get(host_id, set()) & wanted)
        end = readings.end(host_id, {"links": len(found), "needed": need}, newest.get(host_id))
        ends = [end] + [readings.end(other, "linked") for other in found]
        differences: list[Difference] = []
        notes: list[str] = []
        if not wanted:
            notes.append("Nothing to compare: no other device is chosen to be linked to")
        elif len(found) < need:
            if host_id not in newest:
                end["reason"] = _NEVER.format(what="its neighbors were")
            elif host_id not in fresh:
                end["reason"] = "its neighbors were " + readings.too_old(newest[host_id])
            else:
                text = f"{name} has links to {len(found)} of the {need} devices needed"
                differences.append(
                    (f"links:{len(found)}of{need}", text + (f" ({readings.names(found)} only)" if found else ""))
                )
        passed = f"{name} has links to {readings.names(found)}"
        results.append(_result(f"linked:{host_id}", "device", ends, differences, passed, notes))
    return results


_JUDGES: dict[str, Callable[[_Readings, dict[str, list[int]], dict[str, Any]], list[Result]]] = {
    "gateway_active": _gateways,
    "root_in_set": _roots,
    "pair_health": _partners,
    "pair_alike": _alike,
    "linked_to": _links,
}


def evaluate(
    kind: str,
    params: dict[str, Any],
    selections: Mapping[str, Iterable[int] | None],
    data: dict[str, Any],
    *,
    now: datetime,
    max_age_hours: int,
) -> list[Result]:
    """The results of a redundancy check. ``selections``: ``first`` (the
    devices meant to be active, the intended roots, or the devices judged)
    and ``second`` (the devices meant to be standby, the devices whose
    spanning tree is read, or the devices to be linked to), as host ids.
    ``data``: what ``design_links`` reads (``hosts``, ``states``, ``vlans``)
    with ``links`` and ``stp``, described at ``_Readings``. Raises
    ``KeyError`` for a kind that is not about redundancy."""
    judge = _JUDGES[kind]
    chosen = {
        "first": sorted({int(host_id) for host_id in selections.get("first") or ()}),
        "second": sorted({int(host_id) for host_id in selections.get("second") or ()}),
    }
    return judge(_Readings(data, now, max_age_hours), chosen, params)
