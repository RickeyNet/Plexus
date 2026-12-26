"""What a CDP / LLDP neighbor is: a network device or an end device. Pure.

``classify`` answers for one neighbor (its name, platform or system
description, capabilities, address, and the inventory host it is, when it is
one): ``NETWORK`` (a switch, router, firewall, access point or wireless
controller), ``END_DEVICE`` (a computer, server, printer, phone, camera, UPS)
or ``UNKNOWN`` (nothing it said tells). ``netcontrol.port_links`` keeps the
answer's input per port; the topology map uses the capability part alone
(``neighbor_is_end_device``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from netcontrol.routes.snmp import _infer_device_category

NETWORK: Final = "network"
END_DEVICE: Final = "end_device"
UNKNOWN: Final = "unknown"

# CDP words ("Host Phone Two-port Mac Relay") and LLDP letters ("B,T") that
# name an end device, and the ones that name nothing in particular.
PHONE_CAPABILITIES = {"phone", "telephone", "t"}
STATION_CAPABILITIES = {
    "host",
    "h",
    "station",
    "s",
    "other",
    "o",
    "igmp",
    "remote",
    "cvta",
    "two-port",
    "mac",
    "relay",
}

# ``netcontrol.device_categories.DEVICE_CATEGORIES`` and Meraki product types.
_NETWORK_KINDS = frozenset({"router", "switch", "firewall", "wireless", "wlc", "appliance", "cellularGateway"})
_END_KINDS = frozenset({"phone", "server", "ups", "camera", "sensor"})
# Inventory device types of network devices, by how they start.
_NETWORK_TYPES = ("cisco", "juniper", "arista", "fortinet", "palo", "aruba", "netgear", "opnsense")

_PHONE_NAME = re.compile(r"^SEP[0-9A-F]{12}\b", re.IGNORECASE)
# Read before anything else a neighbor says: a server may bridge, and a
# printer's model may look like a switch's.
_END_TEXT = re.compile(
    r"\bphone\b|\bcamera\b|\bprinter\b|laserjet|officejet|jetdirect|imagerunner|bizhub|\b(?:lexmark|xerox|"
    r"kyocera|ricoh|epson|zebra)\b|\bwindows\b|\bvmware\b|\besxi?\b|\bproxmox\b|\bxenserver\b|\bnutanix\b|"
    r"\b(?:ubuntu|debian|centos|fedora|red hat|rocky linux|almalinux|suse)\b|\bmac ?os\b|\bdarwin\b|"
    r"\bsynology\b|\bqnap\b|\bidrac\b|\bintegrated lights-out\b",
    re.IGNORECASE,
)
# A network operating system built on one of the Linux distributions above.
_NETWORK_OS = re.compile(
    r"cumulus|\bsonic\b|\bvyos\b|\bedgeos\b|\barista\b|opnsense|pfsense|\bcisco (?:ios|nx-os)|\bjunos\b",
    re.IGNORECASE,
)
_NETWORK_TEXT = re.compile(
    r"\bswitch\b|\brouter\b|\bfirewall\b|\baccess point\b|\bmanaged ap\b|\b(?:wireless|wlan) (?:lan )?controller\b|"
    r"\bcisco (?:ios|nx-os|ap|adaptive|controller|firepower)|\bnx-os\b|\bios[- ]x[er]\b|\bjunos\b|\barista\b|"
    r"\bforti(?:gate|switch|ap)|\bpan-os\b|palo alto|\barubaos|\baos-cx\b|procurve|\bprosafe\b|routeros|"
    r"cumulus|\bsonic\b|\bvyos\b|\bedgeos\b|opnsense|pfsense|\bmeraki (?:ms|mx|mr|mg|cw|z)\d",
    re.IGNORECASE,
)


def capability_words(capabilities: str) -> set[str]:
    return {w for w in re.split(r"[\s,]+", str(capabilities or "").strip().lower()) if w}


def neighbor_is_end_device(capabilities: str, *, platform: str = "", ip: str = "", protocol: str = "") -> bool:
    """Whether what a neighbor advertises over CDP / LLDP describes an end
    device (a phone, or a station such as a server or a camera) rather than
    network infrastructure (a bridge, router, access point or repeater).
    Capabilities decide; a phone's bridge capability is its PC port, so a
    phone counts as an end device even when it also bridges. An LLDP
    neighbor that advertises nothing but its name (no capabilities, no
    system description, no management address) is a workstation or server
    running a host LLDP agent: every switch, router and AP advertises at
    least its capabilities. Otherwise a neighbor whose capabilities were not
    read is not an end device: the map draws what it cannot classify."""
    words = capability_words(capabilities)
    if not words:
        return protocol == "lldp" and not str(platform or "").strip() and not str(ip or "").strip()
    if words & PHONE_CAPABILITIES:
        return True
    return words <= STATION_CAPABILITIES


def _kind_of(category: str) -> str:
    if category in _NETWORK_KINDS:
        return NETWORK
    return END_DEVICE if category in _END_KINDS else UNKNOWN


def _host_kind(host: Mapping[str, Any]) -> str:
    device_type = str(host.get("device_type") or "")
    category = str(host.get("device_category") or "") or _infer_device_category(
        str(host.get("model") or ""), "", device_type
    )
    kind = _kind_of(category)
    if kind == UNKNOWN and device_type.startswith(_NETWORK_TYPES):
        return NETWORK
    return kind


def classify(neighbor: Mapping[str, Any], host: Mapping[str, Any] | None = None) -> str:
    """``NETWORK``, ``END_DEVICE`` or ``UNKNOWN`` for a neighbor:
    ``{"name", "ip", "platform", "capabilities", "protocol", "product"}``
    (``product``: the Meraki product type of a Meraki device). ``host``: the
    inventory host it is."""
    known = _kind_of(str(neighbor.get("product") or ""))
    if known == UNKNOWN and host is not None:
        known = _host_kind(host)
    if known != UNKNOWN:
        return known
    text = str(neighbor.get("platform") or "")
    capabilities = str(neighbor.get("capabilities") or "")
    protocol = str(neighbor.get("protocol") or "")
    if _PHONE_NAME.search(str(neighbor.get("name") or "")):
        return END_DEVICE
    if _END_TEXT.search(text) and not _NETWORK_OS.search(text):
        return END_DEVICE
    if neighbor_is_end_device(capabilities, platform=text, ip=str(neighbor.get("ip") or ""), protocol=protocol):
        return END_DEVICE
    if capability_words(capabilities) or _NETWORK_TEXT.search(text):
        return NETWORK
    return _kind_of(_infer_device_category(text, "", ""))
