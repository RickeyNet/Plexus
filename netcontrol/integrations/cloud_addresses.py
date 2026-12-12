"""The private addresses a stored cloud resource holds, the same way for AWS,
Azure and GCP: what IPAM counts as seen for a cloud account
(``routes/db/ipam.py``, "Addresses seen live on the network").

Discovery stores each resource (``cloud_resources``) with its metadata as the
collectors build it (``netcontrol.integrations.<provider>.collect``), and the
three providers name a held address with the same keys:

  - ``private_ip`` and ``private_ips``: an AWS or GCP instance's and an Azure
    VM's primary address, an AWS NAT gateway's addresses, an Azure
    Firewall's;
  - ``interfaces[].private_ips`` with the interface's ``mac``: every network
    interface of an instance or VM, and those of an AWS load balancer,
    VPC endpoint or FSx file system;
  - ``endpoints[].ip_addresses``: the private endpoints of a managed service
    (``netcontrol.integrations.cloud_services.endpoint``; public addresses
    are its ``public_ips``, never an endpoint's): an MSK, Redshift or EFS
    endpoint, an Azure load balancer or application gateway frontend, a
    private endpoint, a GCP internal load balancer, Private Service Connect
    endpoint, Cloud SQL or Memorystore instance. An endpoint that is a DNS
    name only (RDS, ElastiCache, OpenSearch) holds no address here.

A network interface stored as a resource of its own (``network_interface``)
keeps the same keys at the top, with its ``mac``. Never read: ``public_ip``,
``public_ips`` and every other key (an on-premises peer's address, a
subnet's gateway, a GCP alias range), a range (``/`` in the text), a
link-local, loopback, multicast or unspecified address.

Pure: no database, no SDK.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from typing import Any

from netcontrol.integrations.aws.normalize import FSX_SVM_TYPE, FSX_TYPE, SERVICE_TYPES as _AWS_SERVICE_TYPES
from netcontrol.integrations.azure.normalize import SERVICE_TYPES as _AZURE_SERVICE_TYPES
from netcontrol.integrations.gcp.normalize import SERVICE_TYPES as _GCP_SERVICE_TYPES
from netcontrol.integrations.meraki.clients import normalize_mac

Address = ipaddress.IPv4Address | ipaddress.IPv6Address

# A network interface stored as a resource of its own.
NETWORK_INTERFACE_TYPE = "network_interface"

# The resource types that can hold a private address: compute (an AWS or GCP
# instance, an Azure VM), a network interface, the gateways and firewalls
# that sit in a subnet, and every managed service with endpoints. The other
# types (networks, subnets, route tables, rules, peerings...) hold none, so
# IPAM reads only these.
ADDRESS_HOLDER_TYPES: tuple[str, ...] = tuple(
    sorted(
        {
            "instance",
            "vm",
            NETWORK_INTERFACE_TYPE,
            "nat_gateway",
            "azure_firewall",
            FSX_TYPE,
            FSX_SVM_TYPE,
            *_AWS_SERVICE_TYPES,
            *_AZURE_SERVICE_TYPES,
            *_GCP_SERVICE_TYPES,
        }
    )
)
_HOLDERS = frozenset(ADDRESS_HOLDER_TYPES)


def _held(text: Any) -> Address | None:
    """The address ``text`` names when a resource can hold it in a subnet:
    one address (not a range), neither link-local, loopback, multicast nor
    unspecified, with no zone."""
    raw = str(text or "").strip()
    if not raw or "/" in raw:
        return None
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if addr.is_link_local or addr.is_loopback or addr.is_multicast or addr.is_unspecified:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.scope_id:
        return None
    return addr


def _texts(value: Any) -> list[Any]:
    """``value`` as a list: one text, or the items of a list."""
    if isinstance(value, list):
        return value
    return [] if value is None else [value]


def _dicts(value: Any) -> Iterable[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def held_addresses(resource_type: Any, metadata: Mapping[str, Any] | None) -> dict[Address, str]:
    """The private addresses a cloud resource of ``resource_type`` holds, read
    from its stored ``metadata`` (see the module docstring), each once, with
    the MAC address (``aa:bb:cc:dd:ee:ff``) of the interface that has it, or
    ``""`` when the metadata gives none (GCP reports none, nor does a
    service endpoint). The interfaces come first, so an instance's
    ``private_ip`` takes its interface's MAC. ``{}`` for a type that holds
    no address (``ADDRESS_HOLDER_TYPES``)."""
    if str(resource_type or "").strip().lower() not in _HOLDERS or not isinstance(metadata, Mapping):
        return {}
    found: dict[Address, str] = {}

    def add(values: Any, mac: Any = "") -> None:
        for text in _texts(values):
            addr = _held(text)
            if addr is not None and not found.get(addr):
                found[addr] = normalize_mac(mac)

    for interface in _dicts(metadata.get("interfaces")):
        add(interface.get("private_ips"), interface.get("mac"))
    own_mac = metadata.get("mac") or metadata.get("mac_address")
    add(metadata.get("private_ip"), own_mac)
    add(metadata.get("private_ips"), own_mac)
    for endpoint in _dicts(metadata.get("endpoints")):
        add(endpoint.get("ip_addresses"))
    return found
