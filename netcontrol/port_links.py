"""What each port was last connected to, and whether it counts when down.

With the monitoring setting ``interface_down_alert_scope`` on
``network_links`` a down port is a problem only when it is critical, a
port-channel or a member of one, or its last known neighbor is a network
device (``netcontrol.neighbor_kind``). An unplugged computer, printer or
phone is not, nor is a port nothing is known about.

``topology_links`` cannot answer that: it holds what CDP / LLDP show now, and
the entry of a lost uplink ages out within minutes. So every read of a
device's neighbors is also remembered here (``port_last_links``), port by
port. A port not in a read keeps what it had; a port with a neighbor in it
gets that neighbor instead. The writers:

- ``record_neighbors``: the CDP / LLDP neighbors of an inventory host;
- ``record_members``: the port-channel members a poll read (LACP);
- ``record_meraki``: the LLDP / CDP neighbors and link aggregations of a
  Meraki collection (``snapshot["port_links"]``), by serial and port.

An inventory host that is a Meraki device has its own ports' memory and the
Meraki one. ``load`` is every port's memory, classified and cached.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

import routes.database as db

from netcontrol import layer2_health
from netcontrol.interface_rules import CriticalSet, port_key
from netcontrol.neighbor_kind import END_DEVICE, NETWORK, UNKNOWN, classify
from netcontrol.payload_cache import PayloadCache
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.port_links")

# Why a port counts, or does not.
CRITICAL: Final = "critical"
PORT_CHANNEL: Final = "port_channel"
MEMBER: Final = "port_channel_member"
# What closed an alert about a port the scope does not count.
NOT_COUNTED_BY: Final = "auto-resolved (port not counted)"
_COUNTED: frozenset[str] = frozenset({CRITICAL, PORT_CHANNEL, MEMBER, NETWORK})

# The neighbor protocols that name what is on the cable (routing adjacencies
# and links inferred from MAC tables do not).
_PROTOCOLS = frozenset({"cdp", "lldp"})
_PROVIDER = "meraki"

_PORT_CHANNEL_NAME = re.compile(r"(?:po|ae|bundle-ether|be|trk|lag|agg|aggr|bond|reth)[_-]?\d")
_NOT_A_PORT = re.compile(r"vlan|vl\d|lo|tu|null|po\d")
_SINGLE_NUMBER = re.compile(r"[a-z]*[_-]?(\d+)")
_FIXED_SLOT = re.compile(r"\w+?/0/(\d+)")


@dataclass(frozen=True)
class PortLink:
    """What is remembered of one port."""

    kind: str = UNKNOWN
    neighbor: str = ""
    channel: str = ""


@dataclass(frozen=True)
class Verdict:
    """Whether a port counts when it is down, and why: ``critical``,
    ``port_channel``, ``port_channel_member``, ``network`` (counts), or
    ``end_device``, ``unknown`` (does not). ``neighbor``: the name of its
    last known neighbor."""

    reason: str
    neighbor: str = ""

    @property
    def counts(self) -> bool:
        return self.reason in _COUNTED


@dataclass
class PortIndex:
    """Every port's memory: by inventory host, and by Meraki source and serial."""

    hosts: dict[int, dict[str, PortLink]] = field(default_factory=dict)
    devices: dict[tuple[int, str], dict[str, PortLink]] = field(default_factory=dict)
    host_device: dict[int, tuple[int, str]] = field(default_factory=dict)

    def link(self, host_id: int, if_name: str) -> PortLink:
        own = self.hosts.get(host_id, {}).get(port_key(if_name), PortLink())
        device = self.host_device.get(host_id)
        number = meraki_port_of(if_name) if device else ""
        other = self.devices.get(device, {}).get(number) if device and number else None
        if other is None:
            return own
        base = own if own.kind != UNKNOWN else other
        return PortLink(base.kind, base.neighbor, own.channel or other.channel)

    def verdict(self, host_id: int, if_name: str, critical: CriticalSet | None = None) -> Verdict:
        """The verdict on an interface of an inventory host."""
        link = self.link(host_id, if_name)
        if critical is not None and critical.is_critical(if_name):
            return Verdict(CRITICAL, link.neighbor)
        if is_port_channel(if_name):
            return Verdict(PORT_CHANNEL, link.neighbor)
        return _verdict(link)

    def device_verdict(self, org_ref: int, serial: str, port: str, critical: CriticalSet | None = None) -> Verdict:
        """The verdict on a port of a Meraki device, by its Meraki port id.
        ``critical``: the critical interfaces of the inventory host it is."""
        key = meraki_port_key(port)
        link = self.devices.get((int(org_ref), serial.upper()), {}).get(key, PortLink())
        if critical is not None and any(meraki_port_of(n) == key for n in critical.manual | critical.links):
            return Verdict(CRITICAL, link.neighbor)
        return _verdict(link)


def _verdict(link: PortLink) -> Verdict:
    return Verdict(MEMBER if link.channel else link.kind, link.neighbor)


def is_port_channel(if_name: str) -> bool:
    """Whether an interface is a port-channel by its name (Port-channel,
    Bundle-Ether, ae, lag, Trk, bond ...)."""
    return _PORT_CHANNEL_NAME.match(port_key(if_name)) is not None


def meraki_port_key(port: Any) -> str:
    """A Meraki port id (``12``, ``Port 12``, ``1_MA-MOD-4X10G_1``) as stored."""
    text = str(port or "").strip().lower()
    return text.removeprefix("port").strip(" -_")


def meraki_port_of(if_name: str) -> str:
    """The Meraki port id an SNMP interface name of a Meraki device stands
    for (``Port 12``, ``GigabitEthernet1/0/12``: ``12``), or its own text."""
    text = meraki_port_key(if_name)
    key = port_key(text)
    if _NOT_A_PORT.match(key):
        return ""
    hit = _SINGLE_NUMBER.fullmatch(key) or _FIXED_SLOT.fullmatch(key)
    return hit.group(1) if hit else text


# ── Reading ──────────────────────────────────────────────────────────────────

_TTL = 300.0
_CACHE: PayloadCache[PortIndex] = PayloadCache("port-links", ttl=_TTL, max_entries=1)


def clear() -> None:
    """Forget the loaded memory (it is read again on the next use)."""
    _CACHE.clear()


async def load() -> PortIndex:
    """Every port's memory, kept for ``_TTL`` seconds or until a write."""
    return await _CACHE.get_or_build("all", _build)


def _short_name(name: Any) -> str:
    """A device name without its domain or the serial CDP adds, lower case."""
    return str(name or "").split("(")[0].strip().lower().split(".")[0]


def _parse(raw: Any) -> list[dict]:
    try:
        value = json.loads(raw or "[]")
    except TypeError, ValueError:
        return []
    return [n for n in value if isinstance(n, dict)] if isinstance(value, list) else []


async def _build() -> PortIndex:
    rows = await db.list_port_last_links()
    index = PortIndex()
    if not rows:
        return index
    hosts = await db.get_all_hosts()
    by_ip = {str(h["ip_address"]): h for h in hosts if h.get("ip_address")}
    by_name = {_short_name(h.get("hostname")): h for h in hosts if h.get("hostname")}

    def port_link(row: Mapping[str, Any]) -> PortLink:
        best = PortLink()
        for neighbor in _parse(row["neighbors"]):
            host = by_ip.get(str(neighbor.get("ip") or "")) or by_name.get(_short_name(neighbor.get("name")))
            kind = classify(neighbor, host)
            name = str(neighbor.get("name") or neighbor.get("ip") or "")
            # Several neighbors on one port (a phone and its PC): a network
            # device among them decides, then a known end device.
            if kind == NETWORK:
                best = PortLink(kind, name)
                break
            if best.kind == UNKNOWN and (kind == END_DEVICE or not best.neighbor):
                best = PortLink(kind, name)
        return PortLink(best.kind, best.neighbor, str(row["channel"] or ""))

    for row in rows:
        if row.get("host_id") is not None:
            index.hosts.setdefault(int(row["host_id"]), {})[row["port_key"]] = port_link(row)
        elif row.get("org_ref") is not None:
            owner = (int(row["org_ref"]), str(row["device_id"]))
            index.devices.setdefault(owner, {})[row["port_key"]] = port_link(row)
    if index.devices:
        await _match_hosts(index, hosts)
    return index


def meraki_device_of(host: Mapping[str, Any]) -> tuple[int, str] | None:
    """The Meraki source and serial an inventory host was imported from."""
    if host.get("source_provider") != _PROVIDER or host.get("source_org_ref") is None:
        return None
    return int(host["source_org_ref"]), str(host.get("source_device_id") or "").removeprefix("d:").upper()


async def _match_hosts(index: PortIndex, hosts: list[dict]) -> None:
    """Which Meraki device each inventory host is: by its source link, its
    serial number, or the match the collection made."""
    by_serial = {serial: (org_ref, serial) for org_ref, serial in index.devices}
    for state in await db.list_topology_entity_states(_PROVIDER, entity_type="device"):
        owner = (int(state["org_ref"]), str(state.get("entity_id") or "").removeprefix("d:").upper())
        if state.get("host_id") is not None and owner in index.devices:
            index.host_device[int(state["host_id"])] = owner
    for host in hosts:
        found = by_serial.get(str(host.get("serial_number") or "").strip().upper())
        linked = meraki_device_of(host)
        if linked in index.devices:
            found = linked
        if found is not None:
            index.host_device[int(host["id"])] = found


# ── Writing ──────────────────────────────────────────────────────────────────


def _host_owner(host_id: int) -> dict[str, Any]:
    return {"owner": f"host:{int(host_id)}", "host_id": int(host_id)}


def _device_owner(org_ref: int, serial: str) -> dict[str, Any]:
    serial = serial.upper()
    return {"owner": f"{_PROVIDER}:{int(org_ref)}:{serial}", "org_ref": int(org_ref), "device_id": serial}


async def _save_changes(stored: list[dict], neighbors: list[dict[str, Any]], channels: list[dict[str, Any]]) -> None:
    """Write the rows that differ from the stored ones; the loaded memory is
    dropped only when something did."""
    have = {(r["owner"], r["port_key"]): r for r in stored}

    def changed(rows: list[dict[str, Any]], column: str, empty: str) -> list[dict[str, Any]]:
        return [r for r in rows if (have.get((r["owner"], r["port_key"])) or {column: empty})[column] != r[column]]

    new_neighbors = changed(neighbors, "neighbors", "[]")
    new_channels = changed(channels, "channel", "")
    if new_neighbors:
        await db.save_port_neighbors(new_neighbors)
    if new_channels:
        await db.save_port_channels(new_channels)
    if new_neighbors or new_channels:
        clear()


def _neighbor_rows(ports: Mapping[tuple[str, str], list[dict]], owners: Mapping[str, dict]) -> list[dict[str, Any]]:
    """The rows of ``{(owner, port key): neighbors}``, in a stable order."""
    return [
        {
            **owners[owner],
            "port_key": key,
            "neighbors": json.dumps(sorted(found, key=lambda n: json.dumps(n, sort_keys=True)), sort_keys=True),
        }
        for (owner, key), found in ports.items()
    ]


async def record_neighbors(host_id: int, neighbors: Iterable[Mapping[str, Any]]) -> None:
    """Remember the CDP / LLDP neighbors just read from a host (the rows
    neighbor discovery stores). Best effort: a failure is logged."""
    owner = _host_owner(host_id)
    ports: dict[tuple[str, str], list[dict]] = {}
    for row in neighbors:
        protocol = str(row.get("protocol") or "").lower()
        key = port_key(str(row.get("local_interface") or ""))
        if protocol not in _PROTOCOLS or not key:
            continue
        ports.setdefault((owner["owner"], key), []).append(
            {
                "name": str(row.get("remote_device_name") or ""),
                "ip": str(row.get("remote_ip") or ""),
                "platform": str(row.get("remote_platform") or ""),
                "capabilities": str(row.get("remote_capabilities") or ""),
                "protocol": protocol,
            }
        )
    if not ports:
        return
    try:
        stored = await db.list_port_last_links(host_id=host_id)
        await _save_changes(stored, _neighbor_rows(ports, {owner["owner"]: owner}), [])
    except Exception as exc:  # noqa: BLE001 - discovery goes on without it
        LOGGER.warning("port links: neighbors of host %s not remembered: %s", host_id, redact_value(str(exc)))


async def record_members(host_id: int, res: Mapping[str, Any]) -> None:
    """Remember the port-channel members a poll read, and forget the
    membership of a port that is up outside every port-channel (it was taken
    out). A member that is down stays one. Best effort: a failure is logged."""
    try:
        await _record_members(host_id, res)
    except Exception as exc:  # noqa: BLE001 - the poll goes on without it
        LOGGER.warning("port links: members of host %s not remembered: %s", host_id, redact_value(str(exc)))


async def _record_members(host_id: int, res: Mapping[str, Any]) -> None:
    members = {int(m["if_index"]): m for m in res.get(layer2_health.MEMBER_PORTS_KEY) or []}
    if not members and not (layer2_health.lacp_enabled() and res.get(layer2_health.LACP_MEMBER.result_key)):
        return  # LACP not read by this poll
    details = res.get("if_details") or []
    names = {int(i.get("if_index") or 0): str(i.get("name") or "") for i in details}
    known = (await load()).hosts.get(host_id, {})
    owner = _host_owner(host_id)
    rows = []
    for iface in details:
        key = port_key(str(iface.get("name") or ""))
        member = members.get(int(iface.get("if_index") or 0))
        had = known[key].channel if key in known else ""
        if member is not None:
            aggregate = int(member["aggregate"])
            channel = names.get(aggregate) or f"ifIndex {aggregate}"
        else:
            channel = "" if iface.get("status") == "up" else had
        if key and channel != had:
            rows.append({**owner, "port_key": key, "channel": channel})
    if rows:
        await db.save_port_channels(rows)
        clear()


async def record_meraki(org_ref: int, found: Mapping[str, Any]) -> None:
    """Remember what a Meraki collection read (``normalize``'s
    ``port_links``): ``neighbors`` rows by serial and port, and ``channels``
    ``{serial: {port: aggregation}}`` of the switches whose link
    aggregations were read. Best effort: a failure is logged."""
    owners: dict[str, dict] = {}
    ports: dict[tuple[str, str], list[dict]] = {}
    for row in found.get("neighbors") or []:
        owner = _device_owner(org_ref, str(row["serial"]))
        key = meraki_port_key(row["port"])
        if not key:
            continue
        owners[owner["owner"]] = owner
        ports.setdefault((owner["owner"], key), []).append(
            {k: str(row.get(k) or "") for k in ("name", "ip", "platform", "capabilities", "protocol", "product")}
        )
    try:
        stored = await db.list_port_last_links(org_ref=org_ref)
        channels: list[dict[str, Any]] = []
        for serial, members in (found.get("channels") or {}).items():
            owner = _device_owner(org_ref, str(serial))
            now = {meraki_port_key(port): str(channel) for port, channel in members.items()}
            before = {r["port_key"] for r in stored if r["owner"] == owner["owner"] and r["channel"]}
            channels += [{**owner, "port_key": k, "channel": now.get(k, "")} for k in sorted(before | set(now)) if k]
        await _save_changes(stored, _neighbor_rows(ports, owners), channels)
    except Exception as exc:  # noqa: BLE001 - the collection goes on without it
        LOGGER.warning("port links: Meraki source %s not remembered: %s", org_ref, redact_value(str(exc)))
