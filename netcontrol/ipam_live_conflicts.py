"""Two devices answering on one IP address, found in the ARP tables.

``find_live_conflicts`` compares the ARP (and NDP) entries MAC tracking
stored for the inventory devices and lists the addresses that different
devices hold with different MAC addresses. No database access here:
``GET /api/ipam/live-conflicts`` (``netcontrol/routes/ipam.py``) reads the
rows. The rules, each there to keep a false alarm out (users read them in
``docs/ipam.md``, "Two devices on one address"; keep both in step):

1. **Seen recently.** The caller passes only entries inside the freshness
   window (``netcontrol.endpoint_watch.fresh_for``). Of those an entry
   counts only when it was in its device's newest reading of that IP version
   (``_READING_SPREAD``): a device keeps one MAC per address and Plexus does
   not delete the entry when it is gone, so one that was not refreshed is a
   replaced network card or a host that left.
2. **Same VRF, same subnet.** The device must have an interface address in
   the subnet that holds the address. Collectors store no VRF with an entry,
   so a blank one is the VRF of the interface the entry was learned on.
3. **Shared MACs are no device.** HSRP, VRRP and GLBP virtual MACs and
   multicast MACs (clusters) are left out.
4. **Proxy ARP.** A MAC a router's own address answers with is that
   router's: its answers for addresses it does not have (or has only as a
   virtual address, with ``use-bia``) are left out. So is a MAC that answers
   for more than ``MAX_ADDRESSES_PER_MAC`` addresses of one subnet.
5. **The same range at separate sites.** Two devices with an interface in
   ``192.0.2.0/24`` need not be on one network. They are when they hold the
   same MAC for some address (``_agreed_networks``; a chain of such devices
   is one network). Devices that agree on nothing are taken to be on one
   network only when nothing speaks against it: exactly two such groups
   differ, on exactly one address of the subnet, no interface address is on
   both sides, that address is no interface address of either side, and
   their inventory sites are not different (``_may_share``). An interface
   address speaks against it: a point-to-point range reused on two links has
   the far end of one link on the address of the near end of the other.
"""

from __future__ import annotations

import ipaddress
import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from netcontrol.integrations.meraki.clients import normalize_mac
from netcontrol.integrations.pathtrace.route_tables import interface_key

# The entries of one reading are written in one batch; shorter than the
# shortest collection interval (5 minutes).
_READING_SPREAD = timedelta(minutes=2)
# A host may have a few addresses of its own; a MAC that answers for more in
# one subnet is taken for proxy ARP.
MAX_ADDRESSES_PER_MAC = 3

# How collectors store a MAC; any other spelling goes through normalize_mac,
# too slow for every one of 100,000 entries.
_CANONICAL_MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")

_VIRTUAL_MACS = (
    "00:00:0c:07:ac:",  # HSRP version 1
    "00:00:0c:9f:f",  # HSRP version 2
    "00:05:73:a0:0",  # HSRP for IPv6
    "00:00:5e:00:01:",  # VRRP
    "00:00:5e:00:02:",  # VRRP for IPv6
    "00:07:b4:0",  # GLBP
)

# An address as (IP version, number); a subnet as (VRF, network text).
_Address = tuple[int, int]
_Subnet = tuple[str, str]


class _Interface(NamedTuple):
    subnet: _Subnet
    name: str  # as ``interface_key`` gives it
    version: int
    first: int
    last: int


class _Entry(NamedTuple):
    host_id: int
    mac: str
    interface: str
    last_seen: str


# The entries of a subnet: address -> the entry of each device.
_Table = dict[_Address, dict[int, _Entry]]


def is_shared_mac(mac: str) -> bool:
    """Whether ``mac`` (``aa:bb:cc:dd:ee:ff``) is no single device's: a
    virtual router's, a multicast or broadcast one, or all zeros."""
    return mac.startswith(_VIRTUAL_MACS) or bool(int(mac[:2], 16) & 1) or mac == "00:00:00:00:00:00"


def _address(text: str) -> _Address | None:
    """``None``: no address, or one that is not unique to a network."""
    try:
        addr = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    if addr.is_link_local or addr.is_multicast or addr.is_loopback or addr.is_unspecified:
        return None
    return addr.version, int(addr)


def _span(text: str) -> tuple[int, int, int] | None:
    """IP version, first and last number of a network; ``None`` for a host route."""
    try:
        net = ipaddress.ip_network(text, strict=False)
    except ValueError:
        return None
    if net.num_addresses == 1:
        return None
    return net.version, int(net.network_address), int(net.broadcast_address)


class _Devices:
    """The interface addresses of the inventory devices."""

    def __init__(self, rows: Iterable[Mapping[str, Any]]) -> None:
        self.names: dict[int, str] = {}
        self.sites: dict[int, int | None] = {}
        self.interfaces: dict[int, list[_Interface]] = defaultdict(list)
        # Which devices have an address of their own, and which are
        # configured with it at all (a virtual address too).
        self.own: dict[tuple[_Subnet, _Address], set[int]] = defaultdict(set)
        self.configured: dict[tuple[_Subnet, _Address], set[int]] = defaultdict(set)
        self.own_in: dict[tuple[int, _Subnet], set[_Address]] = defaultdict(set)
        spans: dict[str, tuple[int, int, int] | None] = {}
        for row in rows:
            text = str(row["network"] or "").strip()
            if text not in spans:
                spans[text] = _span(text)
            span = spans[text]
            address = _address(str(row["address"] or ""))
            if span is None or address is None:
                continue
            host_id = int(row["host_id"])
            subnet = (str(row["vrf_name"] or "").strip(), text)
            self.names[host_id] = str(row["hostname"] or "")
            self.sites[host_id] = row["site_id"]
            self.configured[subnet, address].add(host_id)
            if row["role"] == "virtual":
                continue
            self.own[subnet, address].add(host_id)
            self.own_in[host_id, subnet].add(address)
            self.interfaces[host_id].append(_Interface(subnet, interface_key(row["interface"]), *span))

    def subnet_of(self, host_id: int, vrf: str, learned_on: str, address: _Address) -> _Subnet | None:
        """The connected subnet of the device that holds ``address`` (the
        smallest), on the interface the entry names when its configuration
        has it. An entry of an unknown interface without a VRF is in the
        global table."""
        interfaces = self.interfaces.get(host_id, [])
        named = [i for i in interfaces if i.name == learned_on] if learned_on else []
        best: _Interface | None = None
        for i in named or interfaces:
            if (vrf or not named) and i.subnet[0] != vrf:
                continue
            if i.version != address[0] or not i.first <= address[1] <= i.last:
                continue
            if best is None or i.last - i.first < best.last - best.first:
                best = i
        return best.subnet if best else None

    def own_addresses(self, host_ids: Iterable[int], subnet: _Subnet) -> set[_Address]:
        found: set[_Address] = set()
        for host_id in host_ids:
            found |= self.own_in.get((host_id, subnet), set())
        return found


def _current_entries(devices: _Devices, arp_rows: Iterable[Mapping[str, Any]]) -> dict[_Subnet, _Table]:
    """Rules 1 to 3."""
    addresses: dict[str, _Address | None] = {}
    macs: dict[str, str] = {}
    names: dict[str, str] = {}
    rows: list[tuple[_Address, Mapping[str, Any]]] = []
    # The newest entry by device and IP version: a firewall's IPv6 entries
    # can come from another collection than its IPv4 ones.
    newest: dict[tuple[int, int], str] = {}
    for row in arp_rows:
        text = str(row["ip_address"] or "")
        if text not in addresses:
            addresses[text] = _address(text)
        address = addresses[text]
        if address is None:
            continue
        rows.append((address, row))
        reading = (row["host_id"], address[0])
        if row["last_seen"] > newest.get(reading, ""):
            newest[reading] = row["last_seen"]
    oldest = {
        reading: (datetime.fromisoformat(when) - _READING_SPREAD).strftime("%Y-%m-%d %H:%M:%S")
        for reading, when in newest.items()
    }
    tables: dict[_Subnet, _Table] = defaultdict(lambda: defaultdict(dict))
    for address, row in rows:
        host_id, last_seen, raw_mac = row["host_id"], row["last_seen"], str(row["mac_address"] or "")
        if last_seen < oldest[host_id, address[0]]:
            continue
        if raw_mac not in macs:
            mac = raw_mac if _CANONICAL_MAC.fullmatch(raw_mac) else normalize_mac(raw_mac)
            macs[raw_mac] = "" if not mac or is_shared_mac(mac) else mac
        if not macs[raw_mac]:
            continue
        interface = str(row["interface_name"] or "")
        if interface not in names:
            names[interface] = interface_key(interface)
        subnet = devices.subnet_of(host_id, str(row["vrf"] or "").strip(), names[interface], address)
        if subnet is None:
            continue
        held = tables[subnet][address]
        if host_id not in held or held[host_id].last_seen < last_seen:
            held[host_id] = _Entry(host_id, macs[raw_mac], interface, last_seen)
    return tables


def _drop_proxies(devices: _Devices, subnet: _Subnet, table: _Table) -> None:
    """Rule 4: take the answers a router gave for others out of ``table``."""
    routers: dict[str, set[int]] = defaultdict(set)
    answers: dict[str, int] = defaultdict(int)
    for address, held in table.items():
        owners = devices.own.get((subnet, address), set())
        for mac in {entry.mac for entry in held.values()}:
            answers[mac] += 1
            routers[mac] |= owners
    # The only addresses such a MAC speaks for itself on.
    own = {
        mac: devices.own_addresses(routers[mac], subnet)
        for mac, count in answers.items()
        if routers[mac] or count > MAX_ADDRESSES_PER_MAC
    }
    for address, held in table.items():
        if len(held) > 1:
            for host_id in [h for h, entry in held.items() if entry.mac in own and address not in own[entry.mac]]:
                del held[host_id]


def _agreed_networks(devices: _Devices, subnet: _Subnet, table: _Table) -> dict[int, int]:
    """Device -> its network, named by one device of it: the devices that
    hold the same MAC for an address, directly or through others.

    No proof of one network: a locally administered MAC (containers and
    anycast gateways repeat them at every site), and an address several
    devices are configured with."""
    parent: dict[int, int] = {}

    def root(host_id: int) -> int:
        parent.setdefault(host_id, host_id)
        while parent[host_id] != host_id:
            parent[host_id] = parent[parent[host_id]]
            host_id = parent[host_id]
        return host_id

    for address, held in table.items():
        repeated = len(devices.configured.get((subnet, address), ())) > 1
        first: dict[str, int] = {}
        for host_id, entry in held.items():
            here = root(host_id)
            if not repeated and not int(entry.mac[:2], 16) & 2:
                parent[here] = root(first.setdefault(entry.mac, host_id))
    return {host_id: root(host_id) for host_id in list(parent)}


def _may_share(devices: _Devices, subnet: _Subnet, one: set[int], other: set[int], address: _Address) -> bool:
    """Whether two groups of devices that agree on no address and differ on
    ``address`` can still be on one network: no address of their own on both
    sides, ``address`` not their own on either, and not known to stand at
    different sites."""
    ours, theirs = devices.own_addresses(one, subnet), devices.own_addresses(other, subnet)
    if ours & theirs or address in ours or address in theirs:
        return False
    here, there = ({devices.sites[h] for h in group} - {None} for group in (one, other))
    return not here or not there or bool(here & there)


def _macs(entries: Iterable[_Entry]) -> set[str]:
    return {entry.mac for entry in entries}


def _conflicts_in(devices: _Devices, subnet: _Subnet, table: _Table) -> list[tuple[_Address, list[_Entry]]]:
    """Rule 5: the addresses of one subnet several MACs answer on, each with
    its entries; an address in conflict at two sites is listed for each."""
    disputed = {address: held for address, held in table.items() if len(held) > 1 and len(_macs(held.values())) > 1}
    if not disputed:
        return []
    network_of = _agreed_networks(devices, subnet, table)
    found: list[tuple[_Address, list[_Entry]]] = []
    # The addresses that networks agreeing on nothing differ on.
    between: dict[_Address, list[int]] = {}
    for address, held in disputed.items():
        networks: dict[int, list[_Entry]] = defaultdict(list)
        for entry in held.values():
            networks[network_of[entry.host_id]].append(entry)
        if len(networks) > 1:
            between[address] = list(networks)
        found.extend((address, entries) for entries in networks.values() if len(_macs(entries)) > 1)
    if len(between) == 1:
        ((address, networks_there),) = between.items()
        if len(networks_there) == 2:
            one, other = ({h for h, network in network_of.items() if network == n} for n in networks_there)
            if _may_share(devices, subnet, one, other, address):
                found = [item for item in found if item[0] != address]
                found.append((address, list(disputed[address].values())))
    return found


def find_live_conflicts(
    arp_rows: Iterable[Mapping[str, Any]],
    interface_rows: Iterable[Mapping[str, Any]],
    *,
    host_ids: Collection[int] | None = None,
) -> list[dict[str, Any]]:
    """The addresses two or more devices answer on, by VRF and address.

    ``arp_rows``: the entries inside the freshness window
    (``db.list_arp_entries_since``); ``interface_rows``: the interface
    addresses of every device (``db.list_interface_networks``). Each
    conflict: ``address``, ``vrf_name``, ``subnet`` and ``holders``, one per
    MAC with its ``mac_address`` and ``seen_by``, the devices that hold it
    (``host_id``, ``hostname``, ``interface``, ``last_seen``).

    ``host_ids`` (object scope; ``None``: all) lists only what those devices
    saw, and a conflict only when they saw two of its MACs. The rules still
    judge every row, so a narrower scope never turns a proxy ARP answer or a
    range reused at another site into a conflict.
    """
    devices = _Devices(interface_rows)
    conflicts: list[dict[str, Any]] = []
    order: list[tuple[str, _Address, str, int]] = []
    for subnet, table in _current_entries(devices, arp_rows).items():
        _drop_proxies(devices, subnet, table)
        for address, entries in _conflicts_in(devices, subnet, table):
            holders: dict[str, list[_Entry]] = defaultdict(list)
            for entry in sorted(entries, key=lambda e: (devices.names[e.host_id].lower(), e.host_id)):
                if host_ids is None or entry.host_id in host_ids:
                    holders[entry.mac].append(entry)
            if len(holders) < 2:
                continue
            order.append((subnet[0], address, subnet[1], len(conflicts)))
            conflicts.append(
                {
                    "address": str((ipaddress.IPv4Address if address[0] == 4 else ipaddress.IPv6Address)(address[1])),
                    "vrf_name": subnet[0],
                    "subnet": subnet[1],
                    "holders": [
                        {
                            "mac_address": mac,
                            "seen_by": [
                                {
                                    "host_id": e.host_id,
                                    "hostname": devices.names[e.host_id],
                                    "interface": e.interface,
                                    "last_seen": e.last_seen,
                                }
                                for e in seen
                            ],
                        }
                        for mac, seen in holders.items()
                    ],
                }
            )
    return [conflicts[at] for *_key, at in sorted(order)]
