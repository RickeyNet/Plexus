"""Which devices of a source's topology snapshot can become inventory hosts.

After a Meraki organization, Cato account, Cisco FMC, Palo Alto Panorama,
Appgate SDP collective or OPNsense firewall is collected, the administrator may import the
devices it found into the inventory (``netcontrol.routes.source_import``).
This module decides, from the snapshot alone, which devices those are and
what Plexus can do with each once it is a host:

  - a device is one of the source's own devices (or, for Meraki, a CDP/LLDP
    neighbor a Meraki device reported) with a usable management address;
    WAN uplinks, VPN peers, remote users, the source's cloud/manager node
    and Cato IPsec sites (whose address is the far end of a tunnel) are not;
  - its device type is the inventory driver key of its platform, the same
    platform the software tracker gives it; a platform with no driver that
    still answers SNMP (OPNsense) gets a device type of its own
    (``SNMP_DEVICE_TYPES``); any other platform with no driver (Meraki,
    Appgate appliance) or none known is ``icmp_only``;
  - SNMP polling works for every type but ``icmp_only`` (the monitoring
    poller skips SNMP for those and only pings them); configuration backup
    works where the driver names a capture command
    (``netcontrol.drivers.supports_config_capture``).

Pure (no I/O): the inventory is passed in.
"""

from __future__ import annotations

from collections.abc import Mapping
from ipaddress import ip_address
from typing import Any

from netcontrol.drivers import registered_device_types, supports_config_capture
from netcontrol.integrations.meraki.normalize import InventoryIndex
from netcontrol.integrations.provider_keys import FABRIC_PROVIDERS, provider_key
from netcontrol.integrations.software.versions import DEVICE_TYPE_PLATFORMS, classify_host, snapshot_platform
from netcontrol.routes.host_identity import host_ip_problem

ICMP_ONLY = "icmp_only"

# The node ids of a provider's devices. Meraki: its devices ("d:") and the
# CDP/LLDP neighbors they report ("x:"); Cato: Sockets ("d:"; an IPsec site
# is "s:" and its address is the far end of the tunnel); FMC: its FTDs;
# Panorama: its firewalls; Appgate: the appliances of the collective ("a:");
# OPNsense: the firewall itself.
DEVICE_NODE_PREFIXES: dict[str, tuple[str, ...]] = {
    "meraki": ("d:", "x:"),
    "cato": ("d:",),
    "fmc": ("d:",),
    "panorama": ("d:",),
    "appgate": ("a:",),
    "opnsense": ("d:",),
    "bigip": ("d:",),
    "cisco_sdwan": ("d:",),
    "cisco_aci": ("topology/pod-",),
}

# What a provider's own devices are, and why Plexus can only ping them:
# shown next to the list so the administrator knows before importing.
PROVIDER_NOTES: dict[str, str] = {
    "meraki": (
        "Meraki devices are cloud-managed: Plexus pings them, and their status, firmware and alerts "
        "come from the Meraki collection. CDP/LLDP neighbors of a known platform can be polled over SNMP."
    ),
    "cato": (
        "Cato Sockets are pinged at their LAN address and, once an SNMP profile is assigned, polled over "
        "SNMP for CPU, memory and interfaces. Their status and version come from the Cato collection."
    ),
    "fmc": (
        "FTDs are polled over SNMP once an SNMP profile is assigned. Their configuration lives in "
        "the FMC, so Config Backups does not read it from the device."
    ),
    "panorama": (
        "PAN-OS firewalls are polled over SNMP once an SNMP profile is assigned. Their configuration "
        "lives in Panorama, so Config Backups does not read it from the device."
    ),
    "appgate": ("Appgate appliances are pinged; their status and version come from the Appgate collection."),
    "bigip": (
        "Plexus adds BIG-IP appliances by management address. New hosts get their status "
        "from the BIG-IP collection. Existing hosts keep their monitoring settings."
    ),
    "cisco_sdwan": (
        "Plexus adds controllers and WAN edges with a unique system IP. This identifies the device in the fabric "
        "and may not be reachable directly. New hosts use Manager status. A matching address or name alone "
        "cannot link an existing host."
    ),
    "cisco_aci": (
        "Only controllers, leaves and spines with a unique fabric address can be imported. This address may not "
        "be reachable outside the fabric. New hosts use source monitoring; ACI status is currently unknown."
    ),
    "opnsense": (
        "OPNsense firewalls are polled over SNMP through the generic path once an SNMP profile is assigned. "
        "Their configuration backup comes from the OPNsense collection (config.xml over the API), not from "
        "SSH, once the firewall is an inventory host; status, gateways, tunnels and version come from the "
        "OPNsense collection."
    ),
    # No device prefix above: nothing of a vSphere collection is a map node yet.
    "vsphere": (
        "The clusters and virtual machines of a vSphere source appear under Virtualization. Its hosts are not "
        "imported into the inventory yet. Add an ESXi host under Inventory to monitor it; the next collection "
        "links it to its cluster."
    ),
}

# platform -> the inventory device type of a platform Plexus polls over SNMP
# like any host: one it has no SSH driver for (``GenericDriver``: no
# configuration capture over SSH), or a Cato Socket. The Cato Socket type
# is not in ``DEVICE_TYPE_PLATFORMS``, which the software tracker reads.
CATO_SOCKET_DEVICE_TYPE = "cato_socket"
SNMP_DEVICE_TYPES: dict[str, str] = {"opnsense": "opnsense", "cato-socket": CATO_SOCKET_DEVICE_TYPE}

NO_SNAPSHOT_REASON = "This source has not been collected yet. Collect it first, then import its devices."
NO_DEVICES_REASON = "The latest collection of this source found no devices with a management address."


def fabric_conflict(provider: str) -> str:
    label = "Cisco ACI" if provider == "cisco_aci" else "Cisco SD-WAN"
    return f"Inventory conflict with a {label} device. No link was made."


def _device_types_by_platform() -> dict[str, str]:
    """platform -> the inventory device type of it that has a driver, or
    that is polled over SNMP without one."""
    registered = set(registered_device_types())
    out: dict[str, str] = dict(SNMP_DEVICE_TYPES)
    for device_type, platform in DEVICE_TYPE_PLATFORMS.items():
        if device_type in registered:
            out.setdefault(platform, device_type)
    return out


def device_platform(provider: str, node: dict) -> str:
    """The software platform of a device node: the tracker's platform for
    the provider's own devices, the model text for a CDP/LLDP neighbor."""
    if str(node.get("id") or "").startswith("x:"):
        return classify_host(None, node.get("model"), "")[0]
    return snapshot_platform(provider_key(provider), node)


def device_type_for(provider: str, node: dict) -> str:
    """The inventory device type a device node gets: the driver of its
    platform, the SNMP-only type of it, or ``icmp_only``."""
    if provider in FABRIC_PROVIDERS:
        # A fabric address is not necessarily an SSH/SNMP endpoint.
        return ICMP_ONLY
    return _device_types_by_platform().get(device_platform(provider, node), ICMP_ONLY)


def capabilities(device_type: str) -> dict[str, bool]:
    """What Plexus does with a host of ``device_type`` beyond pinging it."""
    return {
        "snmp_polling": device_type != ICMP_ONLY,
        "config_backup": supports_config_capture(device_type),
    }


def _usable_ip(raw: Any) -> str:
    ip = str(raw or "").strip()
    return ip if ip and not host_ip_problem(ip) else ""


def _existing(node: dict, ip: str, hosts_by_ip: Mapping[str, dict], hosts_by_id: Mapping[int, dict]) -> dict | None:
    """The inventory host this device already is: one with its address, or
    the one the collection matched it to (by serial or another address)."""
    host = hosts_by_ip.get(ip)
    if host is None:
        ref = node.get("inventory")
        host_id = ref.get("host_id") if isinstance(ref, dict) else None
        try:
            host = hosts_by_id.get(int(host_id)) if host_id is not None else None
        except TypeError, ValueError:
            host = None
    return host


def _host_summary(host: dict | None) -> dict | None:
    if host is None:
        return None
    return {
        "host_id": host.get("id"),
        "hostname": str(host.get("hostname") or ""),
        "ip_address": str(host.get("ip_address") or ""),
        "group_id": host.get("group_id"),
        "group_name": str(host.get("group_name") or ""),
    }


def importable_devices(
    snapshot: dict | None,
    provider: str,
    hosts: list[dict] | None = None,
    *,
    org_ref: int | None = None,
    aliases: list[dict] | None = None,
) -> dict[str, Any]:
    """The devices of ``snapshot`` (a ``provider`` source's latest
    collection) that can be imported into the inventory.

    ``hosts`` are the inventory hosts (``id``, ``hostname``, ``ip_address``,
    ``group_id`` and optionally ``group_name``). Returns ``devices``, one
    per management address (the first node wins), sorted by name, and
    ``reason``: why the list is empty, or ``""``. Each device has ``key``
    (its node id, what an import names it by), ``name``, ``ip``,
    ``model``, ``serial``, ``kind``, ``site``, ``platform``,
    ``device_type``, ``capabilities`` and ``existing`` (the inventory host
    it already is, or ``None``). ACI and SD-WAN require an exact source link;
    a conflicting inventory address or name is a separate ``conflict``.
    For other sources, ``aliases`` includes interface addresses of fabric
    hosts so the picker can flag the same collisions as bulk add.
    """
    provider = provider_key(provider)
    if not snapshot:
        return {"devices": [], "reason": NO_SNAPSHOT_REASON}
    prefixes = DEVICE_NODE_PREFIXES.get(provider)
    if not prefixes:
        return {"devices": [], "reason": f"Devices of a {provider or 'this'} source cannot be imported."}
    hosts = hosts or []
    fabric = provider in FABRIC_PROVIDERS
    # A fabric-local identity can block an insert in either direction,
    # but only an exact source link can identify a fabric host.
    indexed = hosts if fabric else [h for h in hosts if h.get("source_provider") in FABRIC_PROVIDERS]
    index = InventoryIndex(indexed, aliases)
    hosts_by_ip = {str(h.get("ip_address") or "").strip(): h for h in hosts if h.get("ip_address")}
    hosts_by_id = {int(h["id"]): h for h in hosts if h.get("id") is not None}
    site_names = {
        s.get("id"): str(s.get("name") or s.get("id") or "") for s in snapshot.get("sites") or [] if isinstance(s, dict)
    }
    by_ip: dict[str, dict[str, Any]] = {}
    ambiguous: set[str] = set()
    for node in snapshot.get("nodes") or []:
        if not isinstance(node, dict) or not str(node.get("id") or "").startswith(prefixes):
            continue
        if provider == "cisco_aci":
            if node.get("role") not in ("controller", "leaf", "spine"):
                continue
            ip = _usable_ip(node.get("fabric_ip"))
            if not ip or "%" in ip:
                continue
            address = ip_address(ip)
            if address.is_unspecified or address.is_multicast:
                continue
            ip = str(address)
            if ip in by_ip:
                ambiguous.add(ip)
        else:
            # Older Manager snapshots stored the system IP under "ip".
            ip = _usable_ip(node.get("system_ip", node.get("ip")) if fabric else node.get("ip"))
        if not ip or ip in by_ip:
            continue
        device_type = device_type_for(provider, node)
        name = str(node.get("label") or node.get("serial") or ip)
        if fabric:
            host = index.match_source(provider, org_ref, node["id"]) if org_ref is not None else None
        else:
            host = _existing(node, ip, hosts_by_ip, hosts_by_id)
        by_ip[ip] = {
            "key": str(node["id"]),
            "name": name,
            "ip": ip,
            "model": str(node.get("model") or ""),
            "serial": str(node.get("serial") or ""),
            "kind": str(node.get("kind") or ""),
            "site": site_names.get(node.get("site"), ""),
            "platform": device_platform(provider, node),
            "device_type": device_type,
            "capabilities": capabilities(device_type),
            "existing": _host_summary(host),
        }
        if not fabric and host and host.get("source_provider") in FABRIC_PROVIDERS:
            by_ip[ip]["existing"] = None
            by_ip[ip]["conflict"] = fabric_conflict(host["source_provider"])
        elif not host and indexed:
            serial = by_ip[ip]["serial"][:128] if device_type == CATO_SOCKET_DEVICE_TYPE else ""
            other, matched_by = index.match_key(serial=serial, ips=[ip], name=name)
            if other and fabric:
                address_label = "fabric address" if provider == "cisco_aci" else "system IP"
                field = address_label if matched_by == "ip" else "name"
                by_ip[ip]["conflict"] = f"Another inventory host uses this {field}. No link was made."
            elif other:
                by_ip[ip]["conflict"] = fabric_conflict(other["source_provider"])
    for ip in ambiguous:
        del by_ip[ip]
    if provider == "cisco_aci" and not by_ip:
        return {"devices": [], "reason": "No controller, leaf or spine has a unique usable fabric address."}
    devices = sorted(by_ip.values(), key=lambda d: (d["name"].lower(), d["ip"]))
    return {"devices": devices, "reason": "" if devices else NO_DEVICES_REASON}
