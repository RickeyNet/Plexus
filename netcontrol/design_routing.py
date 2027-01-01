"""Design checks: what routing should look like
(docs/superpowers/specs/2026-12-30-design-checks-design.md, "Routing").

Pure: it is handed the devices chosen, the routing state captures, the route
tables and the interface addresses already stored, and decides the results.
It reads nothing itself and imports nothing from compliance or intended
configuration.

What is judged, per kind:

* ``routing_neighbors``: every device of the selection holds a routing
  neighbor (OSPF in FULL or 2WAY, BGP Established) with the devices of the
  second selection: with every one of them, or with at least
  ``min_neighbors``. One result per device.
* ``unique_router_id``: no two devices of the selection use the same OSPF
  or BGP router ID. One result for the selection.
* ``bgp_session``: for each BGP session between two chosen devices, each
  lists the other, both read Established, and the AS each expects of the
  other is the other's own AS. One result per pair of devices.
* ``ospf_area``: the OSPF interfaces that two or more chosen devices have
  in one network are in the same area. One result per network.
* ``route_path``: every device of the selection reaches ``network`` through
  a device of the second selection (the preferred path) and, when
  ``backup_via`` is set, holds a second path through a device of that
  selection (read from the BGP table). One result per device.
* ``default_route``: every device of the selection has a default route,
  learned the way ``learned`` says when it is set. One result per device.

Every result names its devices and holds what each was read as. The rule for
a reading that is missing (never collected, not read on the platform, too
old): it never makes a pass, and it makes a failure only when what was read
already decides it. Otherwise the result is ``not_read`` with the reason
beside the device it concerns. A neighbor or a next hop is tied to a device
through the interface addresses; one that can be tied to none while the
addresses of a device it could be were never collected decides nothing.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any

from netcontrol import design_links as dl
from netcontrol.route_monitor import Table, read_table

KINDS: tuple[str, ...] = (
    "routing_neighbors",
    "unique_router_id",
    "bgp_session",
    "ospf_area",
    "route_path",
    "default_route",
)
# The kinds that read the route table.
ROUTE_KINDS: tuple[str, ...] = ("route_path", "default_route")
DEFAULT = "0.0.0.0/0"  # nosec B104 - the default route, not a socket bind

_LABEL = {"ospf": "OSPF", "bgp": "BGP"}
_SETTLED = {"ospf": ("FULL", "2WAY"), "bgp": ("ESTABLISHED",)}
# How a route table names the protocol a ``learned`` setting asks for.
_LEARNED = {"static": "a static route", "ospf": "OSPF", "bgp": "BGP"}
_NAMED_MAX = dl.NAMED_MAX

Result = dict[str, Any]
Difference = tuple[str, str]


def captures(kind: str, params: dict[str, Any]) -> tuple[str, ...]:
    """The routing state captures a check of ``kind`` reads."""
    if kind in ("routing_neighbors", "unique_router_id"):
        return (str(params.get("protocol") or "ospf"),)
    if kind == "bgp_session":
        return ("bgp",)
    if kind == "ospf_area":
        return ("ospf",)
    if kind == "route_path" and params.get("backup_via"):
        return ("bgp",)
    return ()


def route_tables(snapshots: dict[int, dict], hosts: dict[int, dict]) -> dict[int, dict[str, Any]]:
    """The stored route tables as ``_Readings`` takes them: host id ->
    ``{"table", "at"}``. ``table`` is ``None`` for a platform whose table is
    not parsed or a text not recognised; ``at`` is when the table was last
    read and found as stored."""
    return {
        int(host_id): {
            "table": read_table(row.get("routes_text") or "", (hosts.get(int(host_id)) or {}).get("device_type")),
            "at": row.get("checked_at") or row.get("captured_at"),
        }
        for host_id, row in snapshots.items()
    }


def _device(host_id: int, port: str = "") -> dict[str, Any]:
    return {"host_id": int(host_id), "port": port}


def _bare(address: Any) -> str:
    return str(address or "").split("/")[0].strip()


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


class _Readings(dl.Readings):
    """The link readings, with what routing adds. ``addresses``: host id ->
    the addresses of its interfaces (absent or empty: never collected);
    ``routes``: host id -> ``route_tables`` entry (absent: never captured)."""

    def __init__(self, data: dict[str, Any], now: datetime, max_age_hours: int) -> None:
        super().__init__(data, now, max_age_hours)
        self.addresses: dict[int, set[str]] = data.get("addresses") or {}
        self.routes: dict[int, dict[str, Any]] = data.get("routes") or {}
        self._owners: dict[str, set[int]] | None = None
        self._router_ids: dict[str, set[int]] = {}
        self._known: set[int] = set()

    def _index(self) -> dict[str, set[int]]:
        """Address -> the devices that hold it: the collected interface
        addresses, the addresses the captures themselves name (an OSPF
        interface, the local end of a BGP session) and the address a device
        is managed at."""
        if self._owners is not None:
            return self._owners
        owners: dict[str, set[int]] = {}
        for host_id, held in self.addresses.items():
            for address in held or ():
                owners.setdefault(_bare(address), set()).add(int(host_id))
                self._known.add(int(host_id))
        for host_id in self.states:
            me = _device(host_id)
            ospf = self.state(me, "ospf")[0] if "ospf" in self.states[host_id] else None
            for row in (ospf or {}).get("interfaces") or []:
                if _bare(row.get("address")):
                    owners.setdefault(_bare(row.get("address")), set()).add(int(host_id))
                    self._known.add(int(host_id))
            for process in (ospf or {}).get("processes") or []:
                if process.get("router_id"):
                    self._router_ids.setdefault(str(process["router_id"]), set()).add(int(host_id))
            bgp = self.state(me, "bgp")[0] if "bgp" in self.states[host_id] else None
            for session in (bgp or {}).get("sessions") or []:
                if _bare(session.get("local_address")):
                    owners.setdefault(_bare(session.get("local_address")), set()).add(int(host_id))
        for host_id, host in self.hosts.items():
            if _bare(host.get("ip_address")):
                owners.setdefault(_bare(host.get("ip_address")), set()).add(int(host_id))
        owners.pop("", None)
        self._owners = owners
        return owners

    def owners(self, address: str, router_id: str = "") -> set[int]:
        """The devices ``address`` belongs to; with ``router_id``, also the
        one device that uses it as its OSPF router ID."""
        found = set(self._index().get(_bare(address), ()))
        by_id = self._router_ids.get(router_id, set()) if router_id else set()
        return found | (by_id if len(by_id) == 1 else set())

    def knows(self, host_id: int) -> bool:
        """Whether the addresses of a device's interfaces are known."""
        self._index()
        return int(host_id) in self._known

    def table(self, host_id: int) -> tuple[Table | None, Any, str]:
        """``(route table, read at, why not)`` of a device."""
        row = self.routes.get(int(host_id))
        if row is None:
            return None, None, "its route table was never collected: collect this device again"
        at = row.get("at")
        if row.get("table") is None:
            return None, at, "its route table is not read on this platform, or was not recognised"
        old = self.too_old(at)
        return (None if old else row["table"]), at, old


def _result(
    key: str,
    kind: str,
    ends: list[dict[str, Any]],
    differences: list[Difference],
    passed: str,
    notes: Iterable[str] = (),
) -> Result:
    return dl.decided({"key": key}, ends, differences, passed, kind=kind, notes=notes)


# ── Neighbors a device must have ─────────────────────────────────────────────


def _listed(readings: _Readings, state: dict, protocol: str) -> list[dict[str, Any]]:
    """The neighbors a device's capture lists: address, state, whether the
    state is settled, and the devices the neighbor can be."""
    rows: list[dict[str, Any]] = []
    if not state.get("running"):
        return rows
    if protocol == "ospf":
        for neighbor in state.get("neighbors") or []:
            rows.append(
                {
                    "address": _bare(neighbor.get("address")),
                    "id": str(neighbor.get("id") or ""),
                    "state": str(neighbor.get("state") or "").upper(),
                }
            )
    else:
        for session in state.get("sessions") or []:
            held = "Established" if session.get("established") else str(session.get("state") or "")
            rows.append({"address": _bare(session.get("peer")), "id": "", "state": held})
    for row in rows:
        row["settled"] = row["state"].upper() in _SETTLED[protocol]
        row["hosts"] = readings.owners(row["address"], row["id"])
    return rows


def _neighbors(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    protocol = str(params.get("protocol") or "ospf")
    label = _LABEL[protocol]
    wanted = int(params.get("min_neighbors") or 0)
    results: list[Result] = []
    for host_id in chosen["first"]:
        required = [other for other in chosen["second"] if other != host_id]
        me = _device(host_id)
        name = readings.name(host_id)
        key = f"neighbors:{host_id}"
        state, at, reason = readings.state(me, protocol)
        ends = [dl.end_of(readings, me, None, at, reason)]
        if not required:
            notes = ["Nothing to compare: no other device is chosen to be a neighbor"]
            results.append(_result(key, "device", ends, [], "", notes))
            continue
        if state is None:
            results.append(_result(key, "device", ends, [], ""))
            continue
        listed = _listed(readings, state, protocol)
        held: dict[int, tuple[bool, str]] = {}
        for row in listed:
            for other in row["hosts"]:
                if other in required and held.get(other, (False, ""))[0] is False:
                    held[other] = (row["settled"], row["state"])
        up = [other for other in required if held.get(other, (False, ""))[0]]
        need = wanted or len(required)
        ends[0]["value"] = {"running": bool(state.get("running")), "neighbors": [readings.name(o) for o in up]}
        shown = required if not wanted else [other for other in required if other in held]
        for other in shown:
            ends.append(dl.end_of(readings, _device(other), held.get(other, (False, None))[1], None, ""))
        short = need - len(up)
        if short <= 0:
            results.append(_result(key, "device", ends, [], f"{name} holds {label} neighbors: {readings.names(up)}"))
            continue
        missing = [other for other in required if other not in up]
        unknown = [other for other in missing if not readings.knows(other)]
        loose = [row for row in listed if row["settled"] and not row["hosts"]]
        if min(len(loose), len(unknown)) >= short:
            # A neighbor that is up could be a device whose addresses are not known.
            ends[0]["reason"] = (
                f"{len(loose)} of its {label} neighbors could not be tied to a device: "
                f"the addresses of {readings.names(unknown)} were never collected"
            )
            results.append(_result(key, "device", ends, [], ""))
            continue
        if not state.get("running"):
            text = f"{name} does not run {label}"
        elif wanted:
            text = f"{name} holds {len(up)} of {need} {label} neighbors among the {len(required)} devices chosen"
        else:
            text = f"{name} holds no {label} neighbor with {readings.names(missing)}"
        waiting = [f"{readings.name(o)} is held in state {held[o][1]}" for o in missing if o in held and held[o][1]]
        if waiting:
            text += f" ({', '.join(waiting[:_NAMED_MAX])})"
        difference = (
            f"neighbors:{protocol}:{len(up)}of{need}"
            if wanted
            else f"neighbors:{protocol}:" + ",".join(str(other) for other in sorted(missing))
        )
        results.append(_result(key, "device", ends, [(difference, text)], ""))
    return results


# ── Router IDs ───────────────────────────────────────────────────────────────


def _router_ids_of(state: dict, protocol: str) -> list[str]:
    if protocol == "bgp":
        return [str(state["router_id"])] if state.get("router_id") else []
    return sorted({str(p["router_id"]) for p in state.get("processes") or [] if p.get("router_id")})


def _router_ids(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    protocol = str(params.get("protocol") or "ospf")
    label = _LABEL[protocol]
    ends: list[dict[str, Any]] = []
    users: dict[str, set[int]] = {}
    for host_id in chosen["first"]:
        me = _device(host_id)
        state, at, reason = readings.state(me, protocol)
        value = None
        if state is not None:
            if not state.get("running"):
                continue  # a device that does not run the protocol has no router ID
            found = _router_ids_of(state, protocol)
            if found:
                value = ", ".join(found)
                for router_id in found:
                    users.setdefault(router_id, set()).add(host_id)
            else:
                reason = f"its {label} router ID was not read"
        ends.append(dl.end_of(readings, me, value, at, reason))
    if not chosen["first"]:
        return []
    differences: list[Difference] = []
    for router_id in sorted(users):
        hosts = sorted(users[router_id])
        if len(hosts) > 1:
            word = "both" if len(hosts) == 2 else "all"
            differences.append(
                (
                    f"router_id:{router_id}:" + "|".join(str(host) for host in hosts),
                    f"{readings.names(hosts)} {word} use {label} router ID {router_id}",
                )
            )
    read = sum(1 for end in ends if end["value"])
    notes = []
    if read < 2 and not differences and not any(end["reason"] for end in ends):
        notes.append(f"Nothing to compare: fewer than two devices of the selection run {label}")
    passed = f"{read} devices, each with its own {label} router ID"
    return [_result(f"router_id:{protocol}", "set", ends, differences, passed, notes)]


# ── BGP sessions: the AS numbers agree ───────────────────────────────────────


def _session_value(state: dict, sessions: list[dict]) -> dict[str, Any]:
    return {
        "local_as": str(state.get("local_as") or ""),
        "sessions": [
            {
                "peer": _bare(session.get("peer")),
                "remote_as": str(session.get("remote_as") or ""),
                "state": "Established" if session.get("established") else str(session.get("state") or ""),
            }
            for session in sessions
        ],
    }


def _sessions(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    selected = set(chosen["first"])
    views: dict[int, tuple[dict | None, Any, str]] = {}
    pairs: dict[tuple[int, int], dict[int, list[dict]]] = {}
    for host_id in chosen["first"]:
        views[host_id] = readings.state(_device(host_id), "bgp")
        state = views[host_id][0]
        if state is None or not state.get("running"):
            continue
        for session in state.get("sessions") or []:
            for other in (readings.owners(_bare(session.get("peer"))) & selected) - {host_id}:
                first, second = sorted((host_id, other))
                pairs.setdefault((first, second), {}).setdefault(host_id, []).append(session)
    results: list[Result] = []
    paired: set[int] = set()
    for (first, second), seen in sorted(pairs.items()):
        ends: list[dict[str, Any]] = []
        differences: list[Difference] = []
        for mine, other in ((first, second), (second, first)):
            state, at, reason = views[mine]
            sessions = seen.get(mine, [])
            name, far = readings.name(mine), readings.name(other)
            value = None
            if state is not None:
                value = _session_value(state, sessions)
                theirs = seen.get(other, [])
                peers = [_bare(s.get("peer")) for s in state.get("sessions") or []] if state.get("running") else []
                if sessions:
                    far_as = str((views[other][0] or {}).get("local_as") or "")
                    for session in value["sessions"]:
                        if session["state"] != "Established":
                            differences.append(
                                (
                                    f"state:{mine}:{session['state']}",
                                    f"{name} holds its BGP session to {far} ({session['peer']}) in state {session['state']}",
                                )
                            )
                        if far_as and session["remote_as"] != far_as:
                            differences.append(
                                (
                                    f"as:{mine}:{session['remote_as']}|{far_as}",
                                    f"{name} expects AS {session['remote_as']}, {far} is AS {far_as}",
                                )
                            )
                elif any(not _bare(s.get("local_address")) for s in theirs) and any(
                    not readings.owners(peer) for peer in peers
                ):
                    # It lists a peer that may be the other device at an address not known.
                    reason = f"its BGP sessions could not be tied to {far}: the address {far} uses is not known"
                else:
                    differences.append((f"session:{mine}:none", f"{name} lists no BGP session to {far}"))
            ends.append(dl.end_of(readings, _device(mine), value, at, reason))
        both = [end["value"]["local_as"] if end["value"] else "" for end in ends]
        passed = (
            f"{readings.name(first)} (AS {both[0]}) and {readings.name(second)} (AS {both[1]}) "
            "hold an established BGP session"
        )
        results.append(_result(f"bgp:{first}|{second}", "pair", ends, differences, passed))
        paired |= {first, second}
    for host_id in chosen["first"]:
        state, at, reason = views[host_id]
        if state is None and host_id not in paired:
            # Its sessions are not known, so no session of its can pass.
            end = dl.end_of(readings, _device(host_id), None, at, reason)
            results.append(_result(f"bgp:{host_id}", "device", [end], [], ""))
    return results


# ── OSPF areas agree ─────────────────────────────────────────────────────────


def _areas(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    networks: dict[str, list[dict[str, Any]]] = {}
    unread: list[dict[str, Any]] = []
    for host_id in chosen["first"]:
        state, at, reason = readings.state(_device(host_id), "ospf")
        if state is None:
            unread.append(dl.end_of(readings, _device(host_id), None, at, reason))
            continue
        for row in state.get("interfaces") or []:
            address = str(row.get("address") or "")
            try:
                interface = ipaddress.ip_interface(address)
            except ValueError:
                continue
            if "/" not in address or interface.network.prefixlen >= interface.max_prefixlen:
                continue  # a loopback or an address without its mask shares no network
            end = dl.end_of(readings, _device(host_id, str(row.get("name") or "")), str(row.get("area") or ""), at, "")
            networks.setdefault(str(interface.network), []).append(end)
    results: list[Result] = []
    for network in sorted(networks):
        ends = networks[network]
        if len({end["host_id"] for end in ends}) < 2:
            continue
        areas = sorted({end["value"] for end in ends})
        differences: list[Difference] = []
        if len(areas) > 1:
            told = ", ".join(f"{end['device']} {end['port']} is in area {end['value']}" for end in ends)
            differences.append(("area:" + "|".join(areas), f"On {network}, {told}"))
        passed = f"Every OSPF interface on {network} is in area {areas[0]}"
        results.append(_result(f"ospf_area:{network}", "network", ends, differences, passed))
    for end in unread:
        # Its interfaces are not known, so no network of its can pass.
        results.append(_result(f"ospf_area:device:{end['host_id']}", "device", [end], [], ""))
    return results


# ── The path to a network, and the default route ─────────────────────────────

_PARTIAL = "its route table is larger than what is stored, so the route may be beyond it"


def _backup(
    readings: _Readings, host_id: int, network: str, used: set[str], backups: set[int]
) -> tuple[list[Difference], str, list[int]]:
    """``(differences, why not read, the backup devices found)`` of the
    second path a device holds to ``network``: a valid path of its BGP table
    through a next hop it does not use now."""
    name = readings.name(host_id)
    state, _at, why = readings.state(_device(host_id), "bgp")
    if state is None:
        return [], f"its backup path could not be read: {why}", []
    table = state.get("table") or {}
    paths = [
        path
        for path in (table.get("paths") or [] if state.get("running") and table.get("read") else [])
        if path.get("prefix") == network and path.get("valid")
    ]
    if not paths:
        return [], f"a backup path is read from the BGP table, which does not hold {network} on this device", []
    spare = sorted({_bare(path.get("next_hop")) for path in paths} - used - {""})
    if not spare:
        return [("backup:none", f"{name} holds no second path to {network}")], "", []
    found = sorted({owner for hop in spare for owner in readings.owners(hop) & backups})
    if found:
        return [], "", found
    unknown = [other for other in backups if not readings.knows(other)]
    if unknown and any(not readings.owners(hop) for hop in spare):
        return (
            [],
            f"the second path through {', '.join(spare)} could not be tied to a device: "
            f"the addresses of {readings.names(unknown)} were never collected",
            [],
        )
    through = readings.names({owner for hop in spare for owner in readings.owners(hop)}) or ", ".join(spare)
    text = f"{name}'s second path to {network} goes through {through}, which is not a device of the backup path"
    return [("backup:" + ",".join(spare), text)], "", []


def _path(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    network = str(params.get("network") or "")
    preferred = set(chosen["second"])
    backups = None if chosen.get("backup") is None else set(chosen["backup"])
    results: list[Result] = []
    for host_id in chosen["first"]:
        if host_id in preferred:
            continue  # a device of the preferred path is not judged on reaching itself
        name = readings.name(host_id)
        table, at, reason = readings.table(host_id)
        ends = [dl.end_of(readings, _device(host_id), None, at, reason)]
        differences: list[Difference] = []
        through: set[int] = set()
        spare: list[int] = []
        route = table.routes.get(("", network)) if table is not None else None
        if table is not None and route is None:
            if table.complete:
                differences.append(("path:none", f"{name} has no route to {network}"))
            else:
                ends[0]["reason"] = _PARTIAL
        if route is not None:
            hops = list(route.next_hops)
            ends[0]["value"] = {"protocol": route.protocol, "next_hops": hops}
            if not hops:
                differences.append(("path:none", f"{name} has a route to {network} with no next hop"))
            for hop in hops:
                owners = readings.owners(hop) if _is_address(hop) else set()
                if owners & preferred:
                    through |= owners & preferred
                elif owners:
                    text = f"{name} reaches {network} through {readings.names(owners)} ({hop}), which is not a device of the preferred path"
                    differences.append((f"path:{hop}", text))
                    through |= owners
                elif not _is_address(hop):
                    text = f"{name} reaches {network} directly ({hop}), not through a device of the preferred path"
                    differences.append((f"path:{hop}", text))
                else:
                    unknown = [other for other in preferred if not readings.knows(other)]
                    if unknown:
                        ends[0]["reason"] = (
                            f"the next hop {hop} could not be tied to a device: "
                            f"the addresses of {readings.names(unknown)} were never collected"
                        )
                    else:
                        text = f"{name} reaches {network} through {hop}, which is no address of a device of the preferred path"
                        differences.append((f"path:{hop}", text))
            if backups is not None:
                more, why, spare = _backup(readings, host_id, network, set(hops), backups)
                differences += more
                if why and not ends[0]["reason"]:
                    ends[0]["reason"] = why
        for other in sorted(through):
            ends.append(dl.end_of(readings, _device(other), "preferred" if other in preferred else "in use", None, ""))
        for other in spare:
            if other not in through:
                ends.append(dl.end_of(readings, _device(other), "backup", None, ""))
        passed = f"{name} reaches {network} through {readings.names(through)}"
        if spare:
            passed += f", with a second path through {readings.names(spare)}"
        results.append(_result(f"route_path:{host_id}", "device", ends, differences, passed))
    return results


def _default_route(readings: _Readings, chosen: dict[str, list[int]], params: dict[str, Any]) -> list[Result]:
    learned = str(params.get("learned") or "")
    results: list[Result] = []
    for host_id in chosen["first"]:
        name = readings.name(host_id)
        table, at, reason = readings.table(host_id)
        end = dl.end_of(readings, _device(host_id), None, at, reason)
        differences: list[Difference] = []
        passed = ""
        route = table.routes.get(("", DEFAULT)) if table is not None else None
        if table is not None and route is None:
            if table.complete:
                differences.append(("default:none", f"{name} has no default route"))
            else:
                end["reason"] = _PARTIAL
        if route is not None:
            end["value"] = {"protocol": route.protocol, "next_hops": list(route.next_hops)}
            if learned and not route.protocol.lower().startswith(learned):
                text = f"{name} learns its default route from {route.protocol or 'an unnamed source'}, not from {_LEARNED[learned]}"
                differences.append((f"default:{route.protocol.lower()}", text))
            passed = f"{name} has a default route through {route.hops_text() or 'no next hop'}"
        results.append(_result(f"default_route:{host_id}", "device", [end], differences, passed))
    return results


_JUDGES: dict[str, Callable[[_Readings, dict[str, list[int]], dict[str, Any]], list[Result]]] = {
    "routing_neighbors": _neighbors,
    "unique_router_id": _router_ids,
    "bgp_session": _sessions,
    "ospf_area": _areas,
    "route_path": _path,
    "default_route": _default_route,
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
    """The results of a routing check. ``selections``: ``first`` (the devices
    judged), ``second`` (the neighbors to have, or the devices of the
    preferred path) and ``backup`` (the devices of the backup path; ``None``:
    no backup is asked for), as host ids. ``data``: what ``design_links``
    reads (``hosts``, ``states``) with ``addresses`` and ``routes``, described
    at ``_Readings``. Raises ``KeyError`` for a kind that is not about routing."""
    judge = _JUDGES[kind]
    chosen: dict[str, Any] = {
        "first": sorted({int(host_id) for host_id in selections.get("first") or ()}),
        "second": sorted({int(host_id) for host_id in selections.get("second") or ()}),
        "backup": None
        if selections.get("backup") is None
        else sorted({int(host_id) for host_id in selections.get("backup") or ()}),
    }
    return judge(_Readings(data, now, max_age_hours), chosen, params)


def neighbors_of(protocol: str, data: dict[str, Any], *, now: datetime, max_age_hours: int) -> dict[int, set[int]]:
    """The devices each device holds a settled ``protocol`` neighbor (OSPF)
    or session (BGP) with now: host id -> host ids, as ``routing_neighbors``
    reads them. ``data``: as for ``evaluate``. A device whose capture is
    missing, failed or too old has no entry; one that does not run the
    protocol has an empty one."""
    readings = _Readings(data, now, max_age_hours)
    found: dict[int, set[int]] = {}
    for host_id in sorted(readings.states):
        if protocol not in readings.states[host_id]:
            continue
        state, _at, _reason = readings.state(_device(host_id), protocol)
        if state is None:
            continue
        found[int(host_id)] = {
            int(other)
            for row in _listed(readings, state, protocol)
            if row["settled"]
            for other in row["hosts"]
            if int(other) != int(host_id)
        }
    return found
