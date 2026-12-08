"""OPNsense VPN address pools from ``config.xml``.

The collection parses the address pools the firewall hands its VPN clients
from the ``config.xml`` it downloads (``collector.collect_opnsense``, raw
key ``vpn_pools``; ``None`` without config.xml). ``normalize`` lists them
as the "VPN address pools" section of the firewall's site, which the subnet
index (``netcontrol.integrations.meraki.subnets``) reads as kind ``pool``,
so they reach IPAM and Path Mode. No secrets are read: only names and
networks.

What is read (element names of the ``opnsense/core`` models and the legacy
sections, the same containers ``netcontrol.integrations.pathtrace.opnsense_config``
recognises; checked against the core source, not against a live firewall):

  - OpenVPN instances (23.7+): ``OPNsense/OpenVPN/Instances/Instance`` with
    ``role`` ``server``: ``server`` (IPv4 tunnel network), ``server_ipv6``,
    ``description``; skipped when ``enabled`` is ``0``.
  - Legacy OpenVPN servers: ``openvpn/openvpn-server``: ``tunnel_network``,
    ``tunnel_networkv6``, ``description``; skipped when ``disable`` is set.
  - WireGuard instances: ``OPNsense/wireguard/server/servers/server``:
    ``tunneladdress`` (comma list of interface addresses, each taken as its
    network), ``name``; skipped when ``enabled`` is ``0``.
  - IPsec mobile pools: ``OPNsense/Swanctl/Pools/Pool``: ``addrs``, ``name``;
    skipped when ``enabled`` is ``0``. Legacy mobile clients: ``ipsec/client``
    ``pool_address`` / ``pool_netbits`` and ``pool_address_v6`` /
    ``pool_netbits_v6`` while ``ipsec/client/enable`` is set.

A value that is no network, and a host network (/32, /128), is skipped; an
address with host bits counts as its network. One record per network: the
first source that names it wins.
"""

from __future__ import annotations

import ipaddress
import xml.etree.ElementTree as ElementTree  # nosec B405 - types only; parsing goes through safe_xml
from typing import Any

from netcontrol.integrations.meraki.forwarding import canonical
from netcontrol.integrations.opnsense.names import _set, _text
from netcontrol.integrations.pathtrace.opnsense_config import parse_xml

TYPE_OPENVPN = "OpenVPN"
TYPE_WIREGUARD = "WireGuard"
TYPE_IPSEC = "IPsec"


def _enabled(element: ElementTree.Element) -> bool:
    """An MVC entry is off only when ``enabled`` is ``0`` (a missing field
    takes the model's default, which is on)."""
    return _text(element, "enabled") != "0"


def pool_networks(value: str) -> list[str]:
    """The networks of a comma list of CIDRs or interface addresses, host
    bits cleared; anything else and host networks are left out."""
    found: list[str] = []
    for part in value.replace(";", ",").split(","):
        text = part.strip()
        if "/" not in text:
            continue
        cidr = canonical(text)
        if cidr and ipaddress.ip_network(cidr).prefixlen < ipaddress.ip_network(cidr).max_prefixlen:
            found.append(cidr)
    return found


def vpn_pools_from_config(config_xml: str | None) -> list[dict[str, Any]] | None:
    """The VPN address pools of a ``config.xml`` (``cidr``, ``name``,
    ``type``), one per network; ``None`` when the text is no OPNsense
    configuration."""
    root = parse_xml(config_xml or "")
    if root is None:
        return None
    pools: dict[str, dict[str, Any]] = {}

    def add(value: str, name: str, kind: str) -> None:
        for cidr in pool_networks(value):
            pools.setdefault(cidr, {"cidr": cidr, "name": name, "type": kind})

    for item in root.findall("OPNsense/OpenVPN/Instances/Instance"):
        if _text(item, "role") != "server" or not _enabled(item):
            continue
        name = _text(item, "description") or f"OpenVPN instance {_text(item, 'vpnid')}".strip()
        add(f"{_text(item, 'server')},{_text(item, 'server_ipv6')}", name, TYPE_OPENVPN)
    for item in root.findall("openvpn/openvpn-server"):
        if _set(item, "disable"):
            continue
        name = _text(item, "description") or f"OpenVPN server {_text(item, 'vpnid')}".strip()
        add(f"{_text(item, 'tunnel_network')},{_text(item, 'tunnel_networkv6')}", name, TYPE_OPENVPN)
    for item in root.findall("OPNsense/wireguard/server/servers/server"):
        if not _enabled(item):
            continue
        add(_text(item, "tunneladdress"), _text(item, "name") or "WireGuard", TYPE_WIREGUARD)
    for item in root.findall("OPNsense/Swanctl/Pools/Pool"):
        if not _enabled(item):
            continue
        add(_text(item, "addrs"), _text(item, "name") or "IPsec pool", TYPE_IPSEC)
    client = root.find("ipsec/client")
    if client is not None and _set(client, "enable"):
        for address, bits in (("pool_address", "pool_netbits"), ("pool_address_v6", "pool_netbits_v6")):
            if _text(client, address) and _text(client, bits):
                add(f"{_text(client, address)}/{_text(client, bits)}", "Mobile clients", TYPE_IPSEC)
    return list(pools.values())
