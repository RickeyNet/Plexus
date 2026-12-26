"""Layer 2 health read by the monitoring poll: spanning tree root changes
and topology change storms, and LACP port-channel members leaving their
bundle.

Two sources on the shared ``snmp_health`` shape, in the device plans of
``health_checks`` (one walk of each column per poll, the empty-table rules
of every other health table, a device without the MIB walked once an hour):

**Spanning tree** (``STP``, BRIDGE-MIB, RFC 4188). Per instance the
designated root, the root port, the topology change counter and the time
since the last change. The default context is the device's spanning tree
(RSTP, or the CIST of MSTP; VLAN 1 on a Cisco switch running PVST+). On a
Cisco IOS / IOS XE switch each other operational VLAN (CISCO-VTP-MIB
``vtpVlanState``, the reserved 1002-1005 left out, at most the
``stp_max_vlans`` setting, lowest first) is read in its own context
(``community@vlan``, or the SNMPv3 context ``vlan-<id>``): one GET of the
four scalars per VLAN.

* ``stp_root_change`` (event, warning, one per host, resolved an hour after
  the last): the root bridge of an instance is another bridge than the one
  remembered, or this switch reaches the same root through another root
  port. The message names the old and new root (a bridge MAC Plexus knows
  as an inventory switch's own bridge address is given its name) and says
  when this switch became, or stopped being, the root. The first reading
  of an instance only remembers it.
* ``stp_topology_storm`` (status, warning, one per instance): the topology
  change counter rose by ``STORM_CHANGES_PER_POLL`` or more at
  ``STORM_POLLS`` polls in a row; resolved at the first poll it rose by
  less. A counter that went back (a reload) starts over.

Root changes and storms are also written to the topology STP event log
(``stp_topology_events``), the one the topology view's STP events list
reads, so they show there next to those of the topology STP scan.

Port roles and states are not judged: a port going to blocking or
discarding is what spanning tree does on any change, and whether it was
meant to is not in the MIB. The topology STP scan records them as events.

**LACP** (``LACP``, IEEE8023-LAG-MIB ``dot3adAggPortTable``, indexed by the
port's ifIndex): the aggregator the port is attached to and the actor and
partner LACP state bits. A port is bundled when it is attached to an
aggregator and its actor state has synchronization, collecting and
distributing set.

* ``lacp_member_down`` (status, warning, one per member): a port seen
  bundled is no longer (not attached, out of sync, not collecting or
  distributing, or its link down). A member shut by an operator
  (``ifAdminStatus`` down) is not a failure: it is an ``admin_down`` item,
  shown and not alerted. A port never seen bundled raises nothing; a port
  that left the table (taken out of the channel) is forgotten.
* ``lacp_bundle_degraded`` (status, critical, one per port-channel): a
  port-channel that lost a member is down to its last member (of two or
  more), or has none left.

Each port-channel's active and known member counts are added to the
poll's interface rows (``lacp_active_members``, ``lacp_members``), which
the device's Interfaces tab shows and the per-interface rule metric
``lacp_active_members`` tests.

The memory (members seen bundled and their port-channel, each instance's
root and root port, the topology change counter and the polls in a row at
storm rate, this switch's bridge address) is saved with the other health
memory (``netcontrol.health_memory``), so a member lost or a root changed
across a restart still alerts, and a storm open across it neither raises
its event again nor waits two more polls. A saved counter or streak older
than a few poll intervals is not put back: the first poll after a long
downtime only remembers the counter.

Each read can be turned off in Settings > Monitoring
(``stp_health_enabled``, ``lacp_health_enabled``); a read turned off walks
nothing and resolves its open alerts.

Sources, checked against the MIB texts:

  BRIDGE-MIB (RFC 4188, dot1dBridge 1.3.6.1.2.1.17):
    dot1dBaseBridgeAddress          .1.1   MacAddress
    dot1dStpTimeSinceTopologyChange .2.3   TimeTicks
    dot1dStpTopChanges              .2.4   Counter32
    dot1dStpDesignatedRoot          .2.5   BridgeId (2 octets priority, 6 MAC)
    dot1dStpRootPort                .2.7   Integer32, 0 on the root bridge
    dot1dBasePortIfIndex            .1.4.1.2  (bridge port -> ifIndex)
  CISCO-VTP-MIB vtpVlanState 1.3.6.1.4.1.9.9.46.1.3.1.1.2, indexed by
    managementDomainIndex.vlanIndex: operational(1)
  IEEE8023-LAG-MIB (lagMIB 1.2.840.10006.300.43), dot3adAggPortTable
  .1.2.1, entry .1.2.1.1 indexed by dot3adAggPortIndex (ifIndex):
    dot3adAggPortAttachedAggID    .13  InterfaceIndex, 0 when not attached
    dot3adAggPortActorOperState   .21  LacpState
    dot3adAggPortPartnerOperState .23  LacpState
    LacpState BITS: lacpActivity(0) lacpTimeout(1) aggregation(2)
                    synchronization(3) collecting(4) distributing(5)
                    defaulted(6) expired(7)
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol import poll_schedule, snmp_health as sh
from netcontrol.routes.snmp import oid_sort_key, snmp_int
from netcontrol.snmp_health import ADMIN_DOWN, DOWN, OK, TRANSITIONAL, HealthCheck

LOGGER = logging.getLogger("plexus.layer2_health")

KIND_STP = "stp_instance"
KIND_LACP_MEMBER = "lacp_member"
KIND_LACP_BUNDLE = "lacp_bundle"

STP_STORM = HealthCheck(
    metric="stp_topology_storm",
    result_key="stp_storm_health",
    kind=KIND_STP,
    severity="warning",
    noun="Spanning tree instance",
)
LACP_MEMBER = HealthCheck(
    metric="lacp_member_down",
    result_key="lacp_member_health",
    kind=KIND_LACP_MEMBER,
    severity="warning",
    noun="Port-channel member",
)
LACP_BUNDLE = HealthCheck(
    metric="lacp_bundle_degraded",
    result_key="lacp_bundle_health",
    kind=KIND_LACP_BUNDLE,
    severity="critical",
    noun="Port-channel",
)
CHECKS = (STP_STORM, LACP_MEMBER, LACP_BUNDLE)

# The event alert of a root change: one per host, resolved an hour after the
# last change (``netcontrol.routes.monitoring``).
ROOT_CHANGE_METRIC = "stp_root_change"
ROOT_CHANGE_SEVERITY = "warning"
# Poll result keys: the root changes of a poll, and the port-channels' member
# counts. Both are lists a table carries and ``health_checks.read_health``
# gathers (``TABLE_LISTS``).
ROOT_CHANGES_KEY = "stp_root_changes"
AGGREGATES_KEY = "lacp_aggregates"
# The ports bundled now or lost: ``{"if_index", "aggregate"}`` (netcontrol/port_links.py).
MEMBER_PORTS_KEY = "lacp_member_ports"
TABLE_LISTS = (ROOT_CHANGES_KEY, AGGREGATES_KEY, MEMBER_PORTS_KEY)

# The poll metric (alert rules): topology changes counted in this poll over
# every instance read, None when no instance had a count to compare with.
TOPOLOGY_CHANGES_METRIC = "stp_topology_changes"
METRICS = frozenset({TOPOLOGY_CHANGES_METRIC})

# A storm: the counter rose by at least this much at this many polls in a row.
STORM_CHANGES_PER_POLL = 5
STORM_POLLS = 2
# How long a member seen bundled, and a topology change count, are kept.
LAYER2_MEMORY_SECONDS = 7 * 24 * 3600
# How many root changes the alert message names.
MESSAGE_CHANGES = 5

# ── OIDs ─────────────────────────────────────────────────────────────────────

BASE_BRIDGE_ADDRESS = "1.3.6.1.2.1.17.1.1.0"
BASE_PORT_IF_INDEX = "1.3.6.1.2.1.17.1.4.1.2"
STP_TIME_SINCE_CHANGE = "1.3.6.1.2.1.17.2.3.0"
STP_TOP_CHANGES = "1.3.6.1.2.1.17.2.4.0"
STP_DESIGNATED_ROOT = "1.3.6.1.2.1.17.2.5"
STP_ROOT_PORT = "1.3.6.1.2.1.17.2.7.0"
STP_SCALARS = (f"{STP_DESIGNATED_ROOT}.0", STP_ROOT_PORT, STP_TOP_CHANGES, STP_TIME_SINCE_CHANGE)
VTP_VLAN_STATE = "1.3.6.1.4.1.9.9.46.1.3.1.1.2"
VTP_OPERATIONAL = 1
# Token Ring and FDDI defaults: no spanning tree of their own.
RESERVED_VLANS = frozenset({1002, 1003, 1004, 1005})

AGG_PORT_ATTACHED = "1.2.840.10006.300.43.1.2.1.1.13"
AGG_PORT_ACTOR_OPER_STATE = "1.2.840.10006.300.43.1.2.1.1.21"
AGG_PORT_PARTNER_OPER_STATE = "1.2.840.10006.300.43.1.2.1.1.23"
LACP_SYNCHRONIZATION = 3
LACP_COLLECTING = 4
LACP_DISTRIBUTING = 5

# Cisco PVST+: the default context is VLAN 1; IOS and IOS XE serve the other
# VLANs' BRIDGE-MIB under a community or context of their own.
PVST_TYPES = frozenset({"cisco_ios", "cisco_xe", "cisco_nxos", "cisco_nxos_ssh"})
PER_VLAN_TYPES = frozenset({"cisco_ios", "cisco_xe"})


def stp_enabled() -> bool:
    return bool(state.MONITORING_CONFIG.get("stp_health_enabled", state.MONITORING_DEFAULTS["stp_health_enabled"]))


def lacp_enabled() -> bool:
    return bool(state.MONITORING_CONFIG.get("lacp_health_enabled", state.MONITORING_DEFAULTS["lacp_health_enabled"]))


def max_vlans() -> int:
    return max(0, int(str(state.MONITORING_CONFIG.get("stp_max_vlans", state.MONITORING_DEFAULTS["stp_max_vlans"]))))


# ── Requests in a VLAN's context ─────────────────────────────────────────────


class VlanGet:
    """The poll's GET (``snmp_health.Get``) that can also ask in one VLAN's
    context: ``in_vlan(vlan_id)`` gives a GET of that VLAN's BRIDGE-MIB
    (built by the poll, which holds the device's SNMP settings)."""

    def __init__(self, get: sh.Get, in_vlan: Callable[[int], sh.Get]) -> None:
        self._get = get
        self.in_vlan = in_vlan

    async def __call__(self, oids: tuple[str, ...]) -> dict:
        return await self._get(oids)


def vlan_snmp_config(snmp_cfg: dict, vlan_id: int) -> dict:
    """The SNMP settings that read VLAN ``vlan_id``'s BRIDGE-MIB on a Cisco
    switch (``community@vlan``, or the SNMPv3 context ``vlan-<id>``): the
    topology STP scan's own rule."""
    from netcontrol.routes.topology import _snmp_cfg_for_vlan

    return _snmp_cfg_for_vlan(snmp_cfg, vlan_id)


# ── Memory ───────────────────────────────────────────────────────────────────

# Per host: members seen bundled ``{port ifIndex: (aggregator ifIndex,
# monotonic time last seen bundled)}``; each STP instance's root
# ``{instance: {"root": MAC, "label": text, "port": root port}}``; the
# topology change counter ``{instance: (count, monotonic time)}``; the polls
# in a row at storm rate; this switch's bridge address.
_MEMBERS: dict[int, dict[str, tuple[str, float]]] = {}
_ROOTS: dict[int, dict[str, dict[str, Any]]] = {}
_COUNTS: dict[int, dict[str, tuple[int, float]]] = {}
_STREAKS: dict[int, dict[str, int]] = {}
_BRIDGES: dict[int, str] = {}


def forget_all() -> None:
    """Drop the per-host memory (tests). The saved copy is left alone."""
    for memo in (_MEMBERS, _ROOTS, _COUNTS, _STREAKS, _BRIDGES):
        memo.clear()


class _Layer2Memory:
    """The memory above as rows for ``netcontrol.health_memory``: kinds
    ``lacp_member`` (value the aggregator, the time last seen bundled),
    ``stp_root`` (the root, no time), ``stp_changes`` (the counter, its
    time), ``stp_streak`` (the polls in a row at storm rate, the time of
    the counter) and ``bridge`` (key ``address``, this switch's bridge
    MAC). A counter or streak is put back only while it is fresh
    (``poll_schedule.saved_state_fresh`` of the global poll interval): an
    older counter would count the whole downtime's changes as one poll's.
    """

    name = "layer2"

    def dump(self, host_id: int) -> dict[tuple[str, str], tuple[Any, float | None]]:
        rows: dict[tuple[str, str], tuple[Any, float | None]] = {}
        for port, (agg, at) in _MEMBERS.get(host_id, {}).items():
            rows[("lacp_member", port)] = (agg, at)
        for instance, root in _ROOTS.get(host_id, {}).items():
            rows[("stp_root", instance)] = (root, None)
        counts = _COUNTS.get(host_id, {})
        for instance, (count, at) in counts.items():
            rows[("stp_changes", instance)] = (count, at)
        for instance, streak in _STREAKS.get(host_id, {}).items():
            if instance in counts:
                rows[("stp_streak", instance)] = (streak, counts[instance][1])
        if host_id in _BRIDGES:
            rows[("bridge", "address")] = (_BRIDGES[host_id], None)
        return rows

    def restore(self, host_id: int, kind: str, key: str, value: Any, at: float | None) -> bool:
        age = None if at is None else time.monotonic() - at
        expired = age is None or age > LAYER2_MEMORY_SECONDS
        fresh = age is not None and poll_schedule.saved_state_fresh(
            age, poll_schedule.global_interval(state.MONITORING_CONFIG, state.MONITORING_DEFAULTS["interval_seconds"])
        )
        if kind == "lacp_member" and isinstance(value, str) and not expired and at is not None:
            _MEMBERS.setdefault(host_id, {}).setdefault(key, (value, at))
        elif kind == "stp_root" and isinstance(value, dict) and isinstance(value.get("root"), str):
            _ROOTS.setdefault(host_id, {}).setdefault(key, value)
        elif kind == "stp_changes" and isinstance(value, int) and fresh and at is not None:
            _COUNTS.setdefault(host_id, {}).setdefault(key, (value, at))
        elif kind == "stp_streak" and isinstance(value, int) and value > 0 and fresh:
            _STREAKS.setdefault(host_id, {}).setdefault(key, value)
        elif kind == "bridge" and isinstance(value, str):
            _BRIDGES.setdefault(host_id, value)
        else:
            return False
        return True


MEMORY = _Layer2Memory()


# ── Values ───────────────────────────────────────────────────────────────────


def mac_text(data: bytes) -> str:
    return ":".join(f"{b:02x}" for b in data)


def bridge_id(raw: Any) -> tuple[str, str] | None:
    """A BridgeId (2 octets of priority, then the MAC) as ``(MAC, label)``,
    the label ``00:00:5e:00:53:01 priority 32769``; None for a value that
    is not one (missing, a sentinel, all zero)."""
    data = sh.octets(raw)
    if data is None or len(data) != 8 or not any(data[2:]):
        return None
    mac = mac_text(data[2:])
    return mac, f"{mac} priority {int.from_bytes(data[:2], 'big')}"


def bridge_address(raw: Any) -> str | None:
    data = sh.octets(raw)
    if data is None or len(data) != 6 or not any(data):
        return None
    return mac_text(data)


def _counter(raw: Any) -> int | None:
    value = snmp_int(raw)
    return value if value is not None and value >= 0 else None


def _instance_name(instance: str) -> str:
    return "Spanning tree" if instance == "0" else f"VLAN {instance} spanning tree"


def _instance_label(instance: str) -> str:
    return "the spanning tree" if instance == "0" else f"VLAN {instance}"


async def _host_names(macs: set[str]) -> dict[str, str]:
    """The inventory host name of each bridge MAC that is a polled switch's
    own bridge address."""
    owners = {mac: host_id for host_id, mac in _BRIDGES.items() if mac in macs}
    names: dict[str, str] = {}
    for mac, host_id in owners.items():
        try:
            host = await db.get_host(host_id)
        except Exception:  # noqa: BLE001 - a name is a nicety
            host = None
        if host and host.get("hostname"):
            names[mac] = str(host["hostname"])
    return names


async def _port_name(get: sh.Get, port: int) -> str:
    """A bridge port as its interface name (dot1dBasePortIfIndex, ifName);
    ``bridge port N`` when not answered."""
    if port <= 0:
        return "none"
    answers = await sh.get_all(get, [f"{BASE_PORT_IF_INDEX}.{port}"]) or {}
    if_index = snmp_int(answers.get(f"{BASE_PORT_IF_INDEX}.{port}"))
    if if_index:
        names = await sh.get_all(get, [f"{sh.IF_NAME}.{if_index}"]) or {}
        name = sh.text(names.get(f"{sh.IF_NAME}.{if_index}"))
        if name:
            return name
    return f"bridge port {port}"


async def _record_event(host_id: int, instance: str, event_type: str, severity: str, details: str, old: str, new: str):
    """Write an event to the topology STP event log; a failure only logs."""
    try:
        await db.insert_stp_topology_event(
            host_id=host_id,
            vlan_id=int(instance),
            event_type=event_type,
            severity=severity,
            details=details,
            old_value=old,
            new_value=new,
        )
    except Exception as exc:  # noqa: BLE001 - the event log is a copy; the alert is raised anyway
        LOGGER.warning("layer 2 health: STP event not recorded for host %s: %s", host_id, exc)


# ── Spanning tree ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class StpSource:
    """BRIDGE-MIB spanning tree state, per instance (see the module
    docstring). ``per_vlan``: read each VLAN in its own context (Cisco IOS
    and IOS XE); ``pvst``: the default context is VLAN 1."""

    key: str
    vendor: str
    kinds: frozenset[str] = frozenset({KIND_STP})
    pvst: bool = False
    per_vlan: bool = False

    async def _vlans(self, walk: sh.Walk) -> list[int] | None:
        walked = await sh.walk_column(walk, VTP_VLAN_STATE)
        if walked is None:
            return None
        vlans = set()
        for index, raw in sh.rows_by_index(walked, VTP_VLAN_STATE).items():
            vlan = int(index.rsplit(".", 1)[-1]) if index.rsplit(".", 1)[-1].isdigit() else 0
            if snmp_int(raw) == VTP_OPERATIONAL and 1 < vlan <= 4094 and vlan not in RESERVED_VLANS:
                vlans.add(vlan)
        return sorted(vlans)[: max_vlans()]

    async def read(self, get: sh.Get, walk: sh.Walk, host_id: int, now: float | None = None) -> dict[str, Any] | None:
        if not stp_enabled():
            _STREAKS.pop(host_id, None)
            return {"source": self.key, "vendor": self.vendor, "items": []}
        walked = await sh.walk_column(walk, STP_DESIGNATED_ROOT)
        if walked is None:
            return None
        if not sh.rows_by_index(walked, STP_DESIGNATED_ROOT):
            return sh.empty_table(self.key, self.vendor)
        answers = await sh.get_all(get, [*STP_SCALARS[1:], BASE_BRIDGE_ADDRESS])
        if answers is None:
            return None
        answers[f"{STP_DESIGNATED_ROOT}.0"] = next(iter(walked.values()))
        default = "1" if self.pvst else "0"
        readings: dict[str, tuple[dict[str, Any], sh.Get]] = {default: (answers, get)}
        own = bridge_address(answers.get(BASE_BRIDGE_ADDRESS))
        if own:
            _BRIDGES[host_id] = own
        complete = True
        in_vlan = getattr(get, "in_vlan", None)
        if self.per_vlan and in_vlan is not None and max_vlans() > 0:
            vlans = await self._vlans(walk)
            if vlans is None:
                complete = False
            else:
                vlan_gets = {vlan: in_vlan(vlan) for vlan in vlans}
                results = await asyncio.gather(*(sh.get_all(g, list(STP_SCALARS)) for g in vlan_gets.values()))
                for vlan, result in zip(vlan_gets, results, strict=True):
                    if result is None:
                        complete = False
                    elif bridge_id(result.get(f"{STP_DESIGNATED_ROOT}.0")) is not None:
                        readings[str(vlan)] = (result, vlan_gets[vlan])
        now = time.monotonic() if now is None else now
        table: dict[str, Any] = {"source": self.key, "vendor": self.vendor, "items": []}
        changes: list[dict[str, Any]] = []
        for instance in sorted(readings, key=int):
            values, instance_get = readings[instance]
            change = await self._root(host_id, instance, values, instance_get, own)
            if change:
                changes.append(change)
            table["items"].append(await self._storm(host_id, instance, values, now))
        if complete:
            for memo in (_ROOTS, _COUNTS, _STREAKS):
                for instance in [i for i in memo.get(host_id, {}) if i not in readings]:
                    del memo[host_id][instance]
        if changes:
            names = await _host_names({c["from_mac"] for c in changes} | {c["to_mac"] for c in changes})
            for change in changes:
                change["from"] = _with_name(change.pop("from_label"), change["from_mac"], names)
                change["to"] = _with_name(change.pop("to_label"), change["to_mac"], names)
                await _record_event(
                    host_id,
                    change["instance"],
                    "root_changed",
                    ROOT_CHANGE_SEVERITY,
                    f"Root changed on {_instance_label(change['instance'])} (monitoring poll)",
                    change["from"],
                    change["to"],
                )
            table[ROOT_CHANGES_KEY] = changes
        return table

    async def _root(
        self, host_id: int, instance: str, values: dict[str, Any], get: sh.Get, own: str | None
    ) -> dict[str, Any] | None:
        """Remember the instance's root; the change against the one
        remembered, or None."""
        root = bridge_id(values.get(f"{STP_DESIGNATED_ROOT}.0"))
        port = snmp_int(values.get(STP_ROOT_PORT))
        if root is None or port is None:
            return None
        mac, label = root
        roots = _ROOTS.setdefault(host_id, {})
        before = roots.get(instance)
        roots[instance] = {"root": mac, "label": label, "port": port}
        if before is None:
            return None
        is_root = port == 0 and (own is None or own == mac)
        was_root = int(before.get("port") or 0) == 0
        change: dict[str, Any] = {
            "instance": instance,
            "from_mac": before["root"],
            "to_mac": mac,
            "from_label": str(before.get("label") or before["root"]),
            "to_label": label,
            "became_root": is_root and not was_root,
            "lost_root": was_root and not is_root,
        }
        if before["root"] != mac:
            return change
        if port != before.get("port") and port > 0 and int(before.get("port") or 0) > 0:
            change["root_port"] = {
                "from": await _port_name(get, int(before["port"])),
                "to": await _port_name(get, port),
            }
            return change
        return None

    async def _storm(self, host_id: int, instance: str, values: dict[str, Any], now: float) -> dict[str, Any]:
        """The instance's storm item from its topology change counter."""
        count = _counter(values.get(STP_TOP_CHANGES))
        counts = _COUNTS.setdefault(host_id, {})
        streaks = _STREAKS.setdefault(host_id, {})
        before = counts.get(instance)
        item = {
            "index": instance,
            "kind": KIND_STP,
            "name": _instance_name(instance),
            "model": "",
            "status": "no topology change count to compare with yet",
            "state": 0,
            "class": TRANSITIONAL,
            "severity": None,
        }
        if count is None:
            return item
        counts[instance] = (count, now)
        if before is None or count < before[0] or now - before[1] > LAYER2_MEMORY_SECONDS:
            streaks.pop(instance, None)
            return item
        delta = count - before[0]
        item["changes"] = delta
        item["state"] = delta
        if delta < STORM_CHANGES_PER_POLL:
            streaks.pop(instance, None)
            item["status"] = f"{delta} topology changes since the last poll"
            item["class"] = OK
            return item
        streak = streaks.get(instance, 0) + 1
        streaks[instance] = streak
        if streak < STORM_POLLS:
            item["status"] = f"{delta} topology changes since the last poll (one poll at storm rate)"
            return item
        item["status"] = (
            f"in a topology change storm: {delta} changes since the last poll, "
            f"{STORM_CHANGES_PER_POLL} or more at {streak} polls in a row"
        )
        item["class"] = DOWN
        if streak == STORM_POLLS:
            await _record_event(
                host_id,
                instance,
                "topology_change_storm",
                "critical",
                f"Topology change storm on {_instance_label(instance)} (monitoring poll): {delta} changes in one poll",
                str(before[0]),
                str(count),
            )
        return item


def _with_name(label: str, mac: str, names: dict[str, str]) -> str:
    return f"{label} ({names[mac]})" if mac in names else label


STP = StpSource(key="bridge_mib_stp", vendor="BRIDGE-MIB")
STP_PVST = StpSource(key="bridge_mib_stp", vendor="BRIDGE-MIB", pvst=True)
STP_PER_VLAN = StpSource(key="bridge_mib_stp", vendor="BRIDGE-MIB", pvst=True, per_vlan=True)


def stp_source(device_type: str) -> StpSource:
    if device_type in PER_VLAN_TYPES:
        return STP_PER_VLAN
    return STP_PVST if device_type in PVST_TYPES else STP


def _change_text(change: dict[str, Any]) -> str:
    where = _instance_label(change["instance"])
    if "root_port" in change:
        return f"{where} root port {change['root_port']['from']} -> {change['root_port']['to']}"
    text = f"{where} root {change['from']} -> {change['to']}"
    if change.get("became_root"):
        text += ", this switch is now the root"
    elif change.get("lost_root"):
        text += ", this switch is no longer the root"
    return text


def root_changes_message(changes: list[dict[str, Any]]) -> str:
    """``Spanning tree root changed: VLAN 10 root 00:00:5e:00:53:01
    priority 32778 (sw-a) -> ...; ...`` (at most five named)."""
    shown = "; ".join(_change_text(c) for c in changes[:MESSAGE_CHANGES])
    more = f"; {len(changes) - MESSAGE_CHANGES} more" if len(changes) > MESSAGE_CHANGES else ""
    return f"Spanning tree root changed: {shown}{more}"


def root_change_check(host_id: int, changes: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The poll's built-in event alert of a poll's root changes; None when
    there is none."""
    if not changes:
        return None
    return {
        "metric": ROOT_CHANGE_METRIC,
        "alert_type": "event",
        "message": root_changes_message(changes),
        "severity": ROOT_CHANGE_SEVERITY,
        "value": float(len(changes)),
        "threshold": None,
        "dedup_key": f"{host_id}:{ROOT_CHANGE_METRIC}:event",
    }


def metric_value(res: dict, metric: str) -> float | None:
    """``stp_topology_changes``: the topology changes the poll counted over
    the instances it could compare; None when it compared none."""
    if metric != TOPOLOGY_CHANGES_METRIC:
        return None
    items = [i for i in (res.get(STP_STORM.result_key) or {}).get("items") or [] if "changes" in i]
    return float(sum(int(i["changes"]) for i in items)) if items else None


# ── LACP ─────────────────────────────────────────────────────────────────────


def _bundled(attached: int | None, actor: bytes | None) -> bool:
    return bool(
        attached
        and actor is not None
        and all(sh.bit_set(actor, bit) for bit in (LACP_SYNCHRONIZATION, LACP_COLLECTING, LACP_DISTRIBUTING))
    )


def _why(attached: int | None, actor: bytes | None, partner: bytes | None, oper: int | None) -> str:
    if oper is not None and oper != sh.IF_OPER_UP:
        return "link down"
    if not attached:
        return "not attached to the port-channel"
    if actor is None or not sh.bit_set(actor, LACP_SYNCHRONIZATION):
        return "not in sync"
    if partner is not None and not sh.bit_set(partner, LACP_SYNCHRONIZATION):
        return "partner not in sync"
    return "not collecting and distributing"


def _members_text(active: int, total: int) -> str:
    return f"{active} of {total} member{'s' if total != 1 else ''} active"


@dataclass(frozen=True)
class LacpSource:
    """IEEE8023-LAG-MIB port-channel members (see the module docstring)."""

    key: str = "ieee8023_lag"
    vendor: str = "IEEE8023-LAG-MIB"
    kinds: frozenset[str] = frozenset({KIND_LACP_MEMBER, KIND_LACP_BUNDLE})

    async def read(self, get: sh.Get, walk: sh.Walk, host_id: int, now: float | None = None) -> dict[str, Any] | None:
        if not lacp_enabled():
            return {"source": self.key, "vendor": self.vendor, "items": []}
        walked = await sh.walk_column(walk, AGG_PORT_ATTACHED)
        if walked is None:
            return None
        attached_rows = sh.rows_by_index(walked, AGG_PORT_ATTACHED)
        if not attached_rows:
            return sh.empty_table(self.key, self.vendor)
        actor_walk = await sh.walk_column(walk, AGG_PORT_ACTOR_OPER_STATE)
        partner_walk = await sh.walk_column(walk, AGG_PORT_PARTNER_OPER_STATE)
        if actor_walk is None or partner_walk is None:
            return None
        actors = sh.rows_by_index(actor_walk, AGG_PORT_ACTOR_OPER_STATE)
        partners = sh.rows_by_index(partner_walk, AGG_PORT_PARTNER_OPER_STATE)
        now = time.monotonic() if now is None else now
        seen = _MEMBERS.setdefault(host_id, {})
        attached = {port: snmp_int(raw) for port, raw in attached_rows.items()}
        bundled: dict[str, str] = {}
        for port, attached_to in attached.items():
            if _bundled(attached_to, sh.octets(actors.get(port))):
                bundled[port] = str(attached_to)
                seen[port] = (str(attached_to), now)
        # Forget a port taken out of the table, or not seen bundled for long.
        for port in [p for p, (_a, at) in seen.items() if p not in attached or now - at > LAYER2_MEMORY_SECONDS]:
            del seen[port]
        lost = sorted((p for p in seen if p not in bundled), key=oid_sort_key)
        aggs = sorted({agg for agg, _at in seen.values()}, key=oid_sort_key)
        if_indexes = sorted({*lost, *(seen[p][0] for p in lost)}, key=oid_sort_key)
        columns = (sh.IF_NAME, sh.IF_ADMIN_STATUS, sh.IF_OPER_STATUS)
        answers = await sh.get_all(get, [f"{oid}.{i}" for i in if_indexes for oid in columns]) if if_indexes else {}
        answers = answers or {}

        def name(if_index: str) -> str:
            return sh.text(answers.get(f"{sh.IF_NAME}.{if_index}")) or f"ifIndex {if_index}"

        admin_down = {p for p in lost if snmp_int(answers.get(f"{sh.IF_ADMIN_STATUS}.{p}")) == sh.IF_ADMIN_DOWN}
        table: dict[str, Any] = {"source": self.key, "vendor": self.vendor, "items": []}
        counts: list[dict[str, Any]] = []
        for agg in aggs:
            members = [p for p, (a, _at) in seen.items() if a == agg]
            active = sum(1 for p in members if bundled.get(p) == agg)
            failed = [p for p in members if p in lost and p not in admin_down]
            counts.append({"if_index": int(agg), "active": active, "members": len(members)})
            count_text = _members_text(active, len(members))
            for port in sorted((p for p in members if p in lost), key=oid_sort_key):
                port_name = f"{name(agg)} member {name(port)}"
                if port in admin_down:
                    table["items"].append(
                        _item(port, KIND_LACP_MEMBER, port_name, f"shut down by an operator ({count_text})", ADMIN_DOWN)
                    )
                    continue
                why = _why(
                    attached.get(port),
                    sh.octets(actors.get(port)),
                    sh.octets(partners.get(port)),
                    snmp_int(answers.get(f"{sh.IF_OPER_STATUS}.{port}")),
                )
                table["items"].append(
                    _item(port, KIND_LACP_MEMBER, port_name, f"out of the bundle ({why}): {count_text}", DOWN)
                )
            if failed and (active == 0 or (active == 1 and len(members) >= 2)):
                state_text = "without an active member" if active == 0 else "down to its last member"
                lost_names = ", ".join(name(p) for p in failed)
                status = f"{state_text}: {count_text} (lost {lost_names})"
                item = _item(agg, KIND_LACP_BUNDLE, name(agg), status, DOWN)
                item["state"] = active
                table["items"].append(item)
            else:
                table["items"].append(_item(agg, KIND_LACP_BUNDLE, f"ifIndex {agg}", count_text, OK))
        table[AGGREGATES_KEY] = counts
        table[MEMBER_PORTS_KEY] = [
            {"if_index": int(port), "aggregate": int(agg)} for port, (agg, _at) in sorted(seen.items())
        ]
        return table


def _item(index: str, kind: str, name: str, status: str, klass: str) -> dict[str, Any]:
    return {
        "index": index,
        "kind": kind,
        "name": name,
        "model": "",
        "status": status,
        "state": 0,
        "class": klass,
        "severity": None,
    }


LACP = LacpSource()


def annotate_interfaces(if_details: list[dict], aggregates: list[dict] | None) -> None:
    """Add each port-channel's active and known member counts to its row of
    the poll's interface table."""
    by_index = {int(a["if_index"]): a for a in aggregates or []}
    if not by_index:
        return
    for iface in if_details:
        agg = by_index.get(int(iface.get("if_index") or 0))
        if agg is not None:
            iface["lacp_active_members"] = int(agg["active"])
            iface["lacp_members"] = int(agg["members"])
