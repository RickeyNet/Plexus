"""Design check suggestions: the checks the network as it is read now would
mostly pass (docs/superpowers/specs/2026-12-30-design-checks-design.md,
"Suggestions").

Pure: it is handed the sets the devices are already sorted into (roles,
inventory groups) and what the devices report now (who is linked to whom,
who holds a routing neighbor with whom, which devices have a partner, which
device is the spanning tree root of each VLAN), and proposes checks. It reads
nothing itself and imports nothing from compliance or intended
configuration. The API is ``netcontrol/routes/design_suggestions.py``, which
evaluates each proposal on the stored data and offers only those that hold
somewhere now.

A suggestion never holds an expected value for one device. Its numbers come
from the majority: a set is asked for what more than half of its devices
already do, so the devices that do not are shown as differing at once.

Four families:

* ``roots``: the devices of a set hold the spanning tree root of more than
  half of the VLANs whose root is an inventory device: ``root_in_set`` with
  that set as the intended roots, read from every device.
* ``pairs``: more than half of the devices of a set report a partner:
  ``pair_health`` on that set; and ``pair_alike`` on every device, which
  finds its pairs itself.
* ``links``: each kind that compares the two ends of a link, on every device.
* ``neighbors``: more than half of the devices of a set have links to (or
  hold OSPF or BGP neighbors with) at least N devices of a set: ``linked_to``
  or ``routing_neighbors`` with that N.

``suggestion_key`` names a suggestion by what it asks of which devices, with
the counted number left out, so that a suggestion someone rejected does not
come back with another number when a link is added.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from netcontrol import design_checks as dc, design_links as dl

FAMILIES: tuple[str, ...] = ("roots", "pairs", "links", "neighbors")
ALL: dict[str, Any] = {"all": True}
# Settings that hold a number counted from the network, not a question.
_COUNTED = ("min_links", "min_neighbors")
NAME_MAX = 100
_LABEL_MAX = 30

# What each link kind asks of the two ends of a link.
_LINK_ASKS: dict[str, str] = {
    "link_speed_duplex": "the same speed and duplex",
    "link_mtu": "the same MTU",
    "link_vlans": "the same VLANs",
    "link_native_vlan": "the same native VLAN",
    "link_port_channel": "matching port channels",
    "link_ospf": "the same OSPF area, as neighbors",
}
# What ties two devices together, the kind that asks for it and its setting.
_TIES: tuple[tuple[str, str, dict[str, Any], str, str], ...] = (
    ("links", "linked_to", {}, "min_links", "links to"),
    ("ospf", "routing_neighbors", {"protocol": "ospf"}, "min_neighbors", "OSPF neighbors with"),
    ("bgp", "routing_neighbors", {"protocol": "bgp"}, "min_neighbors", "BGP sessions with"),
)

DeviceSet = dict[str, Any]
Candidate = dict[str, Any]


def suggestion_key(
    kind: str, params: Mapping[str, Any], selection: Mapping[str, Any], second_selection: Mapping[str, Any] | None
) -> str:
    """The name of what a check asks of which devices: the same for a
    suggestion and for a saved check that asks it, whatever number was
    counted."""
    asked = {name: value for name, value in params.items() if name not in _COUNTED}
    text = json.dumps([kind, asked, selection, second_selection], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def reached_by_most(counts: Iterable[int]) -> int:
    """The largest number that more than half of ``counts`` reach; 0 for none."""
    ordered = sorted(counts, reverse=True)
    return ordered[len(ordered) // 2] if ordered else 0


def paired_devices(data: dict[str, Any], *, now: datetime, max_age_hours: int) -> dict[int, bool]:
    """Whether each device whose pair state was read reports a partner:
    host id -> paired. ``data``: what ``design_links`` reads (``hosts``,
    ``states``). A device whose pair state is missing, failed or too old has
    no entry."""
    readings = dl.Readings(data, now, max_age_hours)
    found: dict[int, bool] = {}
    for host_id in sorted(readings.states):
        if "pair" not in readings.states[host_id]:
            continue
        state, _at, _reason = readings.state({"host_id": int(host_id), "port": ""}, "pair")
        if state is not None:
            found[int(host_id)] = bool(state.get("paired"))
    return found


def root_owners(stp: Mapping[int, Mapping[int, Mapping[str, Any]]]) -> dict[int, set[int]]:
    """VLAN -> the devices that say of themselves that they are its spanning
    tree root. ``stp``: what ``design_redundancy.stp_roots`` returns. A VLAN
    whose root is no inventory device has no entry."""
    owners: dict[int, set[int]] = {}
    for host_id, vlans in stp.items():
        for vlan, reading in vlans.items():
            if reading.get("is_root") and reading.get("root"):
                owners.setdefault(int(vlan), set()).add(int(host_id))
    return owners


def _label(device_set: DeviceSet) -> str:
    label = " ".join(str(device_set.get("label") or "").split()) or "A set of devices"
    return label if len(label) <= _LABEL_MAX else label[: _LABEL_MAX - 3].rstrip() + "..."


def _candidate(
    family: str, kind: str, params: dict[str, Any], selection: dict[str, Any], second: dict[str, Any] | None, name: str
) -> Candidate:
    return {
        "family": family,
        "kind": kind,
        "params": params,
        "selection": selection,
        "second_selection": second,
        "name": name[:NAME_MAX],
    }


def _roots(sets: list[DeviceSet], owners: Mapping[int, Iterable[int]]) -> list[Candidate]:
    owned = {vlan: set(hosts) for vlan, hosts in owners.items() if hosts}
    found = []
    for device_set in sets:
        members = set(device_set["hosts"])
        held = [vlan for vlan, hosts in owned.items() if hosts & members]
        if len(held) * 2 > len(owned):
            name = f"{_label(device_set)}: holds the spanning tree root of every VLAN"
            found.append(_candidate("roots", "root_in_set", {}, device_set["selection"], dict(ALL), name))
    return found


def _pairs(sets: list[DeviceSet], paired: Mapping[int, bool]) -> list[Candidate]:
    found = []
    for device_set in sets:
        members = device_set["hosts"]
        if sum(1 for host_id in members if paired.get(host_id)) * 2 > len(members):
            name = f"{_label(device_set)}: every device has a partner that is ready"
            found.append(_candidate("pairs", "pair_health", {}, device_set["selection"], None, name))
    # The pairs are found by the check itself: two devices that hold one
    # virtual address, and a device that reports a pair of its own.
    found.append(_candidate("pairs", "pair_alike", {}, dict(ALL), None, "Both members of a pair are configured alike"))
    return found


def _links() -> list[Candidate]:
    return [
        _candidate("links", kind, {}, dict(ALL), None, f"Both ends of a link have {_LINK_ASKS[kind]}")
        for kind in dl.KINDS
        if kind in _LINK_ASKS
    ]


def _neighbors(sets: list[DeviceSet], ties: Mapping[str, Mapping[int, Iterable[int]]]) -> list[Candidate]:
    found = []
    for tie, kind, settings, counted, words in _TIES:
        tied = {int(host_id): {int(other) for other in others} for host_id, others in (ties.get(tie) or {}).items()}
        if not tied:
            continue
        for first in sets:
            if len(first["hosts"]) < 2:
                continue
            for second in sets:
                others = set(second["hosts"])
                counts = [len(tied.get(host_id, set()) & (others - {host_id})) for host_id in first["hosts"]]
                most = min(reached_by_most(counts), dc.MIN_LINKS_MAX)
                if most < 1:
                    continue
                whom = "its own devices" if first is second else _label(second)
                name = f"{_label(first)}: {words} at least {most} of {whom}"
                params = {**settings, counted: most}
                found.append(_candidate("neighbors", kind, params, first["selection"], second["selection"], name))
    return found


def candidates(sets: Iterable[DeviceSet], facts: Mapping[str, Any]) -> list[Candidate]:
    """The checks the network as it is now would mostly pass, in the order
    of ``FAMILIES``. ``sets``: the sets the devices are sorted into, each
    ``{"label", "selection", "hosts"}`` (the selection that covers exactly
    those host ids now). ``facts``: ``root_owners`` (what ``root_owners``
    returns), ``paired`` (what ``paired_devices`` returns) and ``ties``
    (``links``, ``ospf`` and ``bgp``: host id -> the devices it is tied to).
    Each is ``{"family", "kind", "params", "selection", "second_selection",
    "name"}``; whether it holds anywhere is the caller's to evaluate."""
    known = [device_set for device_set in sets if device_set.get("hosts")]
    return [
        *_roots(known, facts.get("root_owners") or {}),
        *_pairs(known, facts.get("paired") or {}),
        *_links(),
        *_neighbors(known, facts.get("ties") or {}),
    ]


def standing(counts: Mapping[str, int], subject: str = "subject") -> str:
    """How a suggestion stands now, in a sentence: how many subjects agree
    and how many differ or could not be read."""
    agree, differ, unread = (int(counts.get(name) or 0) for name in (dl.PASS, dl.FAIL, dl.NOT_READ))
    total = agree + differ + unread
    text = f"Holds now for {agree} of {total} {subject}{'' if total == 1 else 's'}"
    if differ:
        text += f"; {differ} already differ{'s' if differ == 1 else ''}"
    if unread:
        text += f"; {unread} could not be read"
    return text
