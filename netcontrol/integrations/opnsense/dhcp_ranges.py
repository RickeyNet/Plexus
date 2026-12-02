"""OPNsense DHCPv4 ranges from ``config.xml`` and their use by the leases.

The collection parses the dynamic ranges of each DHCPv4 service from the
``config.xml`` it downloads (``collector.collect_opnsense``, raw key
``dhcp_ranges``); ``range_scopes`` counts the collected leases in each range
and ``netcontrol.routes.opnsense_collection.sync_clients`` stores the result
as the scopes of the firewall's ``opnsense`` IPAM DHCP server, from which the
DHCP pool monitoring (``netcontrol.dhcp_pools``) reads them. Without
config.xml the ranges stored by the last collection that had it are used.

What is read (element names as in ``names``, which reads the reservations of
the same services; checked against ``opnsense/core`` master and the 24.7 /
25.1 tags, not against a live firewall):

  - ISC DHCPv4: ``dhcpd/<interface>/range/from`` and ``range/to`` of each
    interface whose service is enabled (``enable``); the subnet is the
    interface's ``ipaddr`` / ``subnet``.
  - Kea DHCPv4: ``//OPNsense/Kea/dhcp4/subnets/subnet4`` (``subnet``,
    ``pools``: one pool per line or comma, ``<first>-<last>`` or a CIDR,
    ``description``) while ``general/enabled`` is ``1``.
  - Dnsmasq: ``dnsmasq/dhcp_ranges`` (``interface``, ``start_addr``,
    ``end_addr``) while ``dnsmasq/enable`` is set; IPv6 ranges are skipped.

A lease counts as used unless its state is free, expired, released or
backup (an ISC failover peer's). Static mappings outside the ranges are not
counted: they are no pool addresses.
"""

from __future__ import annotations

import ipaddress
import json
import xml.etree.ElementTree as ElementTree  # nosec B405 - types only; parsing goes through safe_xml
from typing import Any

from netcontrol.integrations.dhcp_pools import covering_network, range_size
from netcontrol.integrations.opnsense.names import _interface_label, _on, _set, _text
from netcontrol.integrations.pathtrace.opnsense_config import parse_xml

BACKEND_ISC = "isc"
BACKEND_KEA = "kea"
BACKEND_DNSMASQ = "dnsmasq"
_FREE_STATES = frozenset({"free", "expired", "released", "backup"})


def _range(backend: str, interface: str, name: str, subnet: str, start: str, end: str) -> dict[str, Any] | None:
    try:
        first, last = ipaddress.ip_address(start.strip()), ipaddress.ip_address(end.strip())
    except ValueError:
        return None
    if first.version != 4 or last.version != 4 or int(last) < int(first):
        return None
    return {
        "backend": backend,
        "interface": interface,
        "name": name,
        "subnet": subnet or covering_network(str(first), str(last)),
        "start": str(first),
        "end": str(last),
    }


def _interface_subnet(root: ElementTree.Element, key: str) -> str:
    interface = root.find(f"interfaces/{key}")
    address, bits = _text(interface, "ipaddr"), _text(interface, "subnet")
    try:
        return str(ipaddress.ip_network(f"{address}/{bits}", strict=False))
    except ValueError:
        return ""


def _isc(root: ElementTree.Element) -> list[dict[str, Any]]:
    found = []
    holder = root.find("dhcpd")
    for interface in list(holder) if holder is not None else []:
        if not _set(interface, "enable"):
            continue
        label = _interface_label(root, interface.tag)
        found.append(
            _range(
                BACKEND_ISC,
                label,
                label,
                _interface_subnet(root, interface.tag),
                _text(interface, "range/from"),
                _text(interface, "range/to"),
            )
        )
    return [r for r in found if r]


def _pool_bounds(text: str) -> tuple[str, str] | None:
    text = text.strip()
    if "-" in text:
        start, _, end = text.partition("-")
        return start.strip(), end.strip()
    try:
        network = ipaddress.ip_network(text, strict=False)
    except ValueError:
        return None
    return str(network[0]), str(network[-1])


def _kea(root: ElementTree.Element) -> list[dict[str, Any]]:
    model = root.find("OPNsense/Kea/dhcp4")
    if model is None or not _on(model, "general/enabled"):
        return []
    found = []
    for subnet in model.findall("subnets/subnet4"):
        cidr = _text(subnet, "subnet")
        name = _text(subnet, "description") or cidr
        for part in _text(subnet, "pools").replace(",", "\n").splitlines():
            bounds = _pool_bounds(part) if part.strip() else None
            if bounds:
                found.append(_range(BACKEND_KEA, name, name, cidr, *bounds))
    return [r for r in found if r]


def _dnsmasq(root: ElementTree.Element) -> list[dict[str, Any]]:
    service = root.find("dnsmasq")
    if service is None or not _set(service, "enable"):
        return []
    found = []
    for item in service.findall("dhcp_ranges"):
        key = _text(item, "interface")
        label = _interface_label(root, key) if key else "Dnsmasq"
        found.append(
            _range(
                BACKEND_DNSMASQ,
                label,
                label,
                _interface_subnet(root, key) if key else "",
                _text(item, "start_addr"),
                _text(item, "end_addr"),
            )
        )
    return [r for r in found if r]


def dhcp_ranges_from_config(config_xml: str | None) -> list[dict[str, Any]] | None:
    """The DHCPv4 dynamic ranges of a ``config.xml`` (``backend``,
    ``interface``, ``name``, ``subnet``, ``start``, ``end``); ``None`` when
    the text is no OPNsense configuration."""
    root = parse_xml(config_xml or "")
    if root is None:
        return None
    return _isc(root) + _kea(root) + _dnsmasq(root)


def ranges_of_scopes(scopes: list[dict]) -> list[dict[str, Any]]:
    """The ranges stored as scopes by an earlier collection (a collection
    without config.xml keeps using them)."""
    found = []
    for scope in scopes:
        meta = scope.get("metadata")
        if meta is None:
            try:
                meta = json.loads(scope.get("metadata_json") or "{}")
            except ValueError:
                meta = {}
        meta = meta if isinstance(meta, dict) else {}
        found.append(
            _range(
                str(meta.get("backend") or ""),
                str(meta.get("interface") or ""),
                str(scope.get("name") or ""),
                str(scope.get("subnet") or ""),
                str(scope.get("range_start") or ""),
                str(scope.get("range_end") or ""),
            )
        )
    return [r for r in found if r]


def range_scopes(ranges: list[dict[str, Any]], leases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each range as a ``dhcp_scopes`` record of ``replace_dhcp_server_snapshot``,
    with the leases whose address is in it and whose state is not free as
    its used addresses."""
    taken: list[int] = []
    for lease in leases:
        if str(lease.get("state") or "").lower() in _FREE_STATES:
            continue
        try:
            address = ipaddress.ip_address(str(lease.get("address") or ""))
        except ValueError:
            continue
        if address.version == 4:
            taken.append(int(address))
    scopes = []
    for r in ranges:
        first, last = int(ipaddress.ip_address(r["start"])), int(ipaddress.ip_address(r["end"]))
        total = range_size(r["start"], r["end"])
        used = min(total, sum(1 for a in taken if first <= a <= last))
        scopes.append(
            {
                "subnet": r["subnet"],
                "name": r["name"],
                "external_id": f"{r['backend']}:{r['start']}-{r['end']}",
                "range_start": r["start"],
                "range_end": r["end"],
                "total_addresses": total,
                "used_addresses": used,
                "free_addresses": total - used,
                "state": "active",
                "metadata": {"backend": r["backend"], "interface": r["interface"]},
            }
        )
    return scopes
