"""Software versions: parsing, ordering, platform classification and
advisory matching.

Every source Plexus has reports versions in its own shape - an SNMP sysDescr
("Version 17.9.4a"), a Meraki firmware name ("wired-18-107-2"), a Cato
Socket build ("22.0.19221"), an FMC device record ("7.4.1 (build 172)") -
so the tracker reduces each to one ``version`` string and a ``platform``
key, and orders versions by their numeric and alphabetic parts rather than
as text, so ``17.9.4a`` is newer than ``17.9.4`` and ``15.2(7)E10`` is
newer than ``15.2(7)E8``.

Advisories name the versions they affect with a small specification
grammar (see :func:`version_matches`), so a hand-written advisory can cover
a range ("<17.6.5") while an advisory synced from Cisco PSIRT lists the
exact versions Cisco answered for; ``*`` alone is every version (a hardware
field notice that affects a model whatever it runs).

The advisory catalogue holds two kinds of entry (``ADVISORY_KINDS``):
security advisories and Cisco field notices, matched alike. Every entry may
name Cisco bug IDs (:func:`normalize_bug_id`); :func:`advisory_matches_search`
is the catalogue search of the Software page, the API and the MCP tools.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Iterable
from typing import Any

from netcontrol.integrations.provider_keys import provider_key

# ── Platforms ────────────────────────────────────────────────────────────────

# key -> label and the Cisco PSIRT openVuln ``OSType`` the platform can be
# queried by (``None``: the platform has no version query at Cisco PSIRT).
PLATFORMS: dict[str, dict[str, Any]] = {
    "ios": {"label": "Cisco IOS", "psirt": "ios"},
    "ios-xe": {"label": "Cisco IOS XE", "psirt": "iosxe"},
    "ios-xr": {"label": "Cisco IOS XR", "psirt": "iosxr"},
    "nx-os": {"label": "Cisco NX-OS", "psirt": "nxos"},
    "aci-apic": {"label": "Cisco ACI APIC", "psirt": None},
    "aci-switch": {"label": "Cisco ACI switch", "psirt": "aci"},
    "aci-unverified": {"label": "Cisco ACI (conflicting or unfamiliar build)", "psirt": None},
    "asa": {"label": "Cisco ASA", "psirt": "asa"},
    "ftd": {"label": "Cisco Secure Firewall Threat Defense", "psirt": "ftd"},
    "fmc": {"label": "Cisco Secure Firewall Management Center", "psirt": "fmc"},
    "fxos": {"label": "Cisco FXOS", "psirt": "fxos"},
    "meraki-mx": {"label": "Meraki MX", "psirt": None},
    "meraki-ms": {"label": "Meraki MS", "psirt": None},
    "meraki-mr": {"label": "Meraki MR", "psirt": None},
    "meraki-mg": {"label": "Meraki MG", "psirt": None},
    "meraki-mv": {"label": "Meraki MV", "psirt": None},
    "meraki-mt": {"label": "Meraki MT", "psirt": None},
    "meraki": {"label": "Meraki", "psirt": None},
    "cato-socket": {"label": "Cato Socket", "psirt": None},
    "junos": {"label": "Juniper Junos", "psirt": None},
    "eos": {"label": "Arista EOS", "psirt": None},
    "fortios": {"label": "FortiOS", "psirt": None},
    "pan-os": {"label": "PAN-OS", "psirt": None},
    "panorama": {"label": "Palo Alto Panorama", "psirt": None},
    "appgate": {"label": "Appgate SDP appliance", "psirt": None},
    "opnsense": {"label": "OPNsense", "psirt": None},
    # Each appliance's version from the source's device list. No advisory
    # source is synced and no end-of-support date is built in: the vendor
    # publishes both as knowledge articles an automated client cannot read
    # (docs/f5-big-ip.md). Advisories and lifecycle entries are entered.
    "bigip": {"label": "F5 BIG-IP", "psirt": None},
    "sdwan-manager": {"label": "Cisco Catalyst SD-WAN Manager", "psirt": None},
    "sdwan-controller": {"label": "Cisco Catalyst SD-WAN Controller", "psirt": None},
    "sdwan-validator": {"label": "Cisco Catalyst SD-WAN Validator", "psirt": None},
    "sdwan-vedge": {"label": "Cisco SD-WAN vEdge", "psirt": None},
    "sdwan-unclassified": {"label": "Cisco Catalyst SD-WAN (unclassified)", "psirt": None},
    "aos-cx": {"label": "Aruba AOS-CX", "psirt": None},
    "aos-switch": {"label": "Aruba AOS-Switch / HP ProCurve", "psirt": None},
    "instant-on": {"label": "Aruba Instant On", "psirt": None},
    "netgear-managed": {"label": "Netgear managed switch", "psirt": None},
    "netgear-smart": {"label": "Netgear smart switch", "psirt": None},
    "netgear-ap": {"label": "Netgear access point", "psirt": None},
    # Switches read over SNMP by a device definition
    # (``netcontrol/device_definitions``); no advisory source is synced.
    "os10": {"label": "Dell SmartFabric OS10", "psirt": None},
    "exos": {"label": "ExtremeXOS", "psirt": None},
    "comware": {"label": "HPE Comware", "psirt": None},
    "fastiron": {"label": "Ruckus FastIron (ICX)", "psirt": None},
    "vrp": {"label": "Huawei VRP (S series)", "psirt": None},
    "edgeswitch": {"label": "Ubiquiti EdgeSwitch", "psirt": None},
    "routeros": {"label": "MikroTik RouterOS", "psirt": None},
    "vyos": {"label": "VyOS", "psirt": None},
    "edgeos": {"label": "Ubiquiti EdgeOS (EdgeRouter)", "psirt": None},
    "gaia": {"label": "Check Point Gaia", "psirt": None},
    "sonicos": {"label": "SonicWall SonicOS", "psirt": None},
    "fireware": {"label": "WatchGuard Fireware", "psirt": None},
    # UPS cards and rack power strips read over SNMP (netcontrol/power_units.py).
    "eaton-ups-card": {"label": "Eaton UPS network card", "psirt": None},
    "liebert-ups-card": {"label": "Vertiv Liebert UPS card", "psirt": None},
    "raritan-px": {"label": "Raritan PX power strip", "psirt": None},
    "servertech-pro": {"label": "Server Technology PRO power strip", "psirt": None},
    # A server's management controller: the controller's own firmware.
    "supermicro-bmc": {"label": "Supermicro BMC firmware", "psirt": None},
    # Storage systems recognised by a device definition. None of the three
    # gives its version in an object its maker documents openly: the entry
    # is for a version a sync or a person stores on the host.
    "qts": {"label": "QNAP QTS / QuTS hero", "psirt": None},
    "ontap": {"label": "NetApp ONTAP", "psirt": None},
    "truenas": {"label": "TrueNAS", "psirt": None},
    # Wireless controllers and access points recognised by a device
    # definition. Ruckus documents the SmartZone version only in a table a
    # definition cannot address: its entry is for a version a person stores.
    "smartzone": {"label": "Ruckus SmartZone", "psirt": None},
    "extreme-wireless": {"label": "Extreme wireless controller", "psirt": None},
    "unifi-ap": {"label": "Ubiquiti UniFi access point firmware", "psirt": None},
    # Printers and room sensor units recognised by a device definition. The
    # standard Printer MIB has no version object and the Geist MIB was not
    # reviewed: their entries are for a version a person stores.
    "printer-firmware": {"label": "Printer firmware", "psirt": None},
    "netbotz": {"label": "APC NetBotz Rack Monitor", "psirt": None},
    "geist-monitor": {"label": "Vertiv Geist environmental monitor", "psirt": None},
    # An APC Smart-UPS host is two tracked devices: its Network Management
    # Card (the host's own version, the card's AOS firmware) and the UPS
    # behind it (``UPS_FIRMWARE_PLATFORM``, from the poll's PowerNet-MIB read).
    "apc-nmc": {"label": "APC Network Management Card", "psirt": None},
    "apc-ups": {"label": "APC Smart-UPS firmware", "psirt": None},
    # Applications read over their own API by an application probe
    # (``netcontrol.integrations.apps``): one tracked device per component
    # (``probe:<id>``, ``probe:<id>:os``, ``probe:<id>:supervisor``). Home
    # Assistant's calendar versions (2026.11.3) order as numbers here.
    "home-assistant": {"label": "Home Assistant Core", "psirt": None},
    "home-assistant-os": {"label": "Home Assistant OS", "psirt": None},
    "home-assistant-supervisor": {"label": "Home Assistant Supervisor", "psirt": None},
    "jellyfin": {"label": "Jellyfin Server", "psirt": None},
    # A Synology NAS: DSM's version from SYNOLOGY-SYSTEM-MIB, as ``dsm_version``.
    "dsm": {"label": "Synology DSM", "psirt": None},
    # A vSphere source (``snapshot["inventory"]``): every ESXi host it read
    # and, for a vCenter, the vCenter itself, as ``<version>-<build>``
    # (:func:`vsphere_version`).
    "esxi": {"label": "VMware ESXi", "psirt": None},
    "vcenter": {"label": "VMware vCenter Server", "psirt": None},
    # A Microsoft Hyper-V server: the version of Windows its agent reports,
    # with the update revision when it is known (:func:`windows_server_version`).
    "windows-server": {"label": "Windows Server", "psirt": None},
    "other": {"label": "Other", "psirt": None},
}

SEVERITIES = ("critical", "high", "medium", "low", "info")
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
_SEVERITY_ALIASES = {"informational": "info", "information": "info", "moderate": "medium", "important": "high"}

# Inventory device type (driver key) -> platform.
DEVICE_TYPE_PLATFORMS = {
    "cisco_xe": "ios-xe",
    "cisco_ios": "ios",
    "cisco_nxos": "nx-os",
    "cisco_xr": "ios-xr",
    "cisco_ftd": "ftd",
    "cisco_asa": "asa",
    "juniper_junos": "junos",
    "arista_eos": "eos",
    "fortinet_fortios": "fortios",
    "fortinet": "fortios",
    "paloalto_panos": "pan-os",
    "aruba_aoscx": "aos-cx",
    "aruba_osswitch": "aos-switch",
    "aruba_procurve": "aos-switch",
    "hp_procurve": "aos-switch",
    "aruba_instant_on": "instant-on",
    "netgear_prosafe": "netgear-managed",
    "netgear_smart": "netgear-smart",
    "netgear_ap": "netgear-ap",
    "dell_os10": "os10",
    "extreme_exos": "exos",
    "hp_comware": "comware",
    "ruckus_fastiron": "fastiron",
    "huawei_vrp": "vrp",
    "ubiquiti_edgeswitch": "edgeswitch",
    "mikrotik_routeros": "routeros",
    "vyos": "vyos",
    "ubiquiti_edgerouter": "edgeos",
    "checkpoint_gaia": "gaia",
    "sonicwall_sonicos": "sonicos",
    "watchguard_firebox": "fireware",
    "eaton_ups": "eaton-ups-card",
    "vertiv_ups": "liebert-ups-card",
    "raritan_pdu": "raritan-px",
    "servertech_pdu": "servertech-pro",
    "supermicro_bmc": "supermicro-bmc",
    "qnap_nas": "qts",
    "netapp_ontap": "ontap",
    "truenas": "truenas",
    "ruckus_smartzone": "smartzone",
    "extreme_wireless": "extreme-wireless",
    "ubiquiti_unifi_ap": "unifi-ap",
    "printer": "printer-firmware",
    "apc_netbotz": "netbotz",
    "geist_watchdog": "geist-monitor",
    "apc_ups": "apc-nmc",
    "synology_dsm": "dsm",
    "cato_socket": "cato-socket",
}

# The platform of the UPS firmware of an ``apc_ups`` host (its own tracked
# device, ``host:<id>:ups``).
UPS_FIRMWARE_PLATFORM = "apc-ups"

_MERAKI_KIND_PLATFORMS = {
    "appliance": "meraki-mx",
    "switch": "meraki-ms",
    "wireless": "meraki-mr",
    "cellularGateway": "meraki-mg",
    "camera": "meraki-mv",
    "sensor": "meraki-mt",
}

# Keyword -> platform, for a host whose driver does not say.
_TEXT_PLATFORMS = (
    ("ios xe", "ios-xe"),
    ("ios-xe", "ios-xe"),
    ("iosxe", "ios-xe"),
    ("ios xr", "ios-xr"),
    ("ios-xr", "ios-xr"),
    ("nx-os", "nx-os"),
    ("nxos", "nx-os"),
    ("adaptive security appliance", "asa"),
    ("threat defense", "ftd"),
    ("firepower", "ftd"),
    ("meraki", "meraki"),
    ("junos", "junos"),
    ("arista", "eos"),
    ("forti", "fortios"),
    ("pan-os", "pan-os"),
    ("palo alto", "pan-os"),
    ("instant on", "instant-on"),
    ("aos-cx", "aos-cx"),
    ("procurve", "aos-switch"),
    ("management card", "apc-nmc"),
    ("synology", "dsm"),
    ("diskstation", "dsm"),
    ("rackstation", "dsm"),
    ("dsm 6.", "dsm"),
    ("dsm 7.", "dsm"),
    ("vmware esxi", "esxi"),
)

# An IOS XE release is 16.x or later with three dotted parts; classic IOS
# is "15.2(7)E8". A host polled by the cisco_ios driver may run either.
_IOS_XE_RELEASE = re.compile(r"^(1[6-9]|[2-9]\d)\.\d+\.\d+")

# Rows of a snapshot node's detail sections that carry its version.
VERSION_ROW_KEYS = ("Firmware", "Software", "Socket version", "Version")
# Rows that name a newer major release the device reports as available
# (an OPNsense firewall's ``upgrade_major_version``).
MAJOR_UPGRADE_ROW_KEYS = ("Major upgrade available",)

_VERSION_RE = re.compile(r"\d[\w.()\-]*")
_TOKEN_RE = re.compile(r"\d+|[A-Za-z]+")


# ── Version strings ──────────────────────────────────────────────────────────


def extract_version(raw: Any) -> str:
    """The version inside a free-text version field.

    ``"Version 17.9.4a, RELEASE SOFTWARE"`` -> ``"17.9.4a"``;
    ``"wired-18-107-2"`` -> ``"18-107-2"``; ``"v7.2.5,build1517"`` ->
    ``"7.2.5"``; ``"7.4.1 (build 172)"`` -> ``"7.4.1"``.
    """
    match = _VERSION_RE.search(str(raw or ""))
    return match.group(0).rstrip(".-(") if match else ""


def version_tokens(text: Any) -> tuple[tuple[int, Any], ...]:
    """The comparable form of a version: its numbers and letters in order.

    Numbers compare as numbers and sort after letters at the same position,
    so ``17.09.4`` equals ``17.9.4``, ``17.9.4a`` is newer than ``17.9.4``
    and ``15.2(7)E10`` is newer than ``15.2(7)E8``. Text before the version
    (``wired-``, ``Version``) is ignored, so ``wired-18-107-2`` equals
    ``18.107.2``.
    """
    return tuple(
        (1, int(part)) if part.isdigit() else (0, part.lower()) for part in _TOKEN_RE.findall(extract_version(text))
    )


def canonical_version(text: Any) -> str:
    """One spelling for equal versions: ``wired-18-107-2`` and ``18.107.2``
    both become ``18.107.2``; ``15.2(7)E8`` is kept as written."""
    version = extract_version(text)
    if "(" in version:
        return version
    return (
        version.replace("-", ".") if "-" in version and version.replace("-", "").replace(".", "").isdigit() else version
    )


SDWAN_PLATFORMS = ("sdwan-manager", "sdwan-controller", "sdwan-validator", "sdwan-vedge")
SDWAN_XE_LIFECYCLE_PREFIX = "lifecycle:sdwan-ios-xe:"
_SDWAN_RELEASE = re.compile(
    r"(?:version\s+|v)?(\d{1,2})\.(\d{1,2})(?:\.(\d{1,4})([a-z]?(?:\.\d+)*(?:-[a-z0-9]+(?:[._-][a-z0-9]+)*)?))?",
    re.IGNORECASE | re.ASCII,
)
_SDWAN_IOS_XE = re.compile(r"(?:16|17|26)\.[0-9]{1,2}\.[0-9]{1,3}[a-z]?")


def reported_build(raw: Any) -> str:
    """A controller's version field, excluding missing-value markers. Keep opaque builds for history."""
    text = str(raw or "").strip()
    return "" if text.lower() in {"-", "--", "0", "0.0.0", "n/a", "na", "none", "null", "unknown", "not available"} else text


sdwan_build = reported_build
ACI_PLATFORMS = ("aci-apic", "aci-switch")
_ACI_RELEASE = re.compile(r"([1-9][0-9]?)\.[0-9]{1,2}\([0-9]{1,3}[a-z]?\)")


def aci_version(platform: str, raw: Any) -> str:
    """Keep the exact maintenance suffix. A switch never inherits the APIC release."""
    version = reported_build(raw)
    if platform == "aci-switch":
        version = re.sub(r"^n9000-", "", version, flags=re.IGNORECASE)
    match = _ACI_RELEASE.fullmatch(version)
    if not match or platform not in ACI_PLATFORMS:
        return ""
    major = int(match[1])
    if platform == "aci-apic":
        return version if major < 10 else ""
    return version if 11 <= major < 20 else ""


def aci_release(device: dict) -> str:
    """Require agreement between the saved build and the release used for matching."""
    platform = str(device.get("platform") or "")
    version = str(device.get("version") or "")
    if device.get("version_conflict") or aci_version(platform, device.get("raw_version") or version) != version:
        return ""
    return version


def sdwan_version(raw: Any) -> str:
    """Parse the whole release, never just the first number in a model or part of a build."""
    match = _SDWAN_RELEASE.fullmatch(sdwan_build(raw))
    if not match:
        return ""
    major, minor, patch, suffix = match.groups()
    release = f"{int(major)}.{int(minor)}"
    return f"{release}.{int(patch)}{suffix}" if patch else release


def sdwan_psirt_eligible(device: dict) -> bool:
    """Only an identified IOS XE edge with a plain release can use the OS query.

    Recheck the raw field too: an older tracker row may have dropped a build suffix.
    """
    version = str(device.get("version") or "")
    return (
        device.get("platform") == "ios-xe"
        and bool(_SDWAN_IOS_XE.fullmatch(version))
        and sdwan_version(device.get("raw_version") or version) == version
    )


def psirt_release_key(platform: str, version: str) -> str:
    """One exact OS query. Normalize padded IOS XE numbers as Manager does."""
    if platform == "ios-xe":
        version = sdwan_version(version) or version
    return f"{platform}:{version}"


def psirt_releases(advisory: dict) -> list[str]:
    """Confirmed pairs, including old single-platform PSIRT answers.

    Never reconstruct a cross-product from a shared advisory's flat version
    list. Only subsequent OS-specific answers can qualify those releases.
    """
    if advisory.get("source") != "cisco-psirt":
        return []
    if pairs := advisory.get("psirt_releases"):
        return pairs
    platform = advisory.get("platform")
    if not platform:
        return []
    return [psirt_release_key(platform, v) for v in advisory.get("affected_versions") or []]


# A DSM release: version, build and the update number, written as Synology's
# release notes ("7.2.1-69057 Update 5") or its security advisories
# ("7.2.1-69057-5") write it; the SYNOLOGY-SYSTEM-MIB ``version`` object may
# carry a "DSM" / "DSM UC" prefix. SYNOLOGY-SYSTEM-MIB documents the object
# only as "The version of this DSM", not its format.
_DSM_VERSION = re.compile(
    r"(?:\bDSM\s*(?:UC\s*)?)?(\d+(?:\.\d+)+)-(\d+)(?:\s*Update\s*(\d+)|-(\d+))?",
    re.IGNORECASE,
)


def dsm_version(raw: Any) -> str:
    """A DSM version as ``<version>-<build>[-<update>]``, the form of
    Synology's advisories, so releases order by version, build and update:
    ``"DSM 7.2.1-69057 Update 5"`` -> ``"7.2.1-69057-5"``; ``"7.2-64570"``
    -> ``"7.2-64570"``. ``""`` for text with no version and build."""
    match = _DSM_VERSION.search(str(raw or ""))
    if not match:
        return ""
    version, build, update, suffix = match.groups()
    update = update or suffix
    return f"{version}-{build}" + (f"-{update}" if update else "")


# A vSphere release: the version and, where it is given, the build, written
# as the server's own full name writes it ("VMware ESXi 8.0.3
# build-24022510") or as the tracker stores it ("8.0.3-24022510").
_VSPHERE_VERSION = re.compile(r"(\d+(?:\.\d+){1,3})(?:[ ,]{0,3}build[ -]?(\d+)|-(\d+))?", re.IGNORECASE)


def vsphere_version(raw: Any, build: Any = "") -> str:
    """An ESXi or vCenter version as ``<version>-<build>``: the build is what
    tells two patch levels of one update apart, and it is what the vendor's
    advisories name as fixed. ``("8.0.3", "24022510")`` and ``"VMware ESXi
    8.0.3 build-24022510"`` -> ``"8.0.3-24022510"``; a version with no build
    stays as it is (``"8.0.3"``). ``""`` for text with no dotted version. A
    ``build`` given apart wins over one in the text; one that is not a
    number is left out."""
    match = _VSPHERE_VERSION.search(str(raw or ""))
    if not match:
        return ""
    version, named, suffix = match.groups()
    given = str(build if build is not None else "").strip()
    number = given if given.isdigit() else (named or suffix or "")
    return f"{version}-{number}" if number else version


WINDOWS_SERVER_PLATFORM = "windows-server"
# A Windows version as the system itself gives it: major, minor and build,
# and the update revision where it was read ("10.0.20348.2227").
_WINDOWS_VERSION = re.compile(r"\d{1,3}\.\d{1,3}\.\d{3,6}(?:\.\d{1,6})?")


def windows_server_version(raw: Any) -> str:
    """A Windows Server version as it is tracked: ``10.0.20348.2227`` (the
    build tells the release, the last number its cumulative update), or
    ``10.0.20348`` when the update revision was not read. ``""`` for
    anything else: a release name alone ("2022") is not a version."""
    text = str(raw or "").strip()
    return text if _WINDOWS_VERSION.fullmatch(text) else ""


def compare_versions(a: Any, b: Any) -> int:
    """-1, 0 or 1 as ``a`` is older than, the same as or newer than ``b``."""
    ka, kb = version_tokens(a), version_tokens(b)
    return (ka > kb) - (ka < kb)


def newest_version(versions: list[str]) -> str:
    """The newest of ``versions`` (``""`` when the list is empty)."""
    return max((v for v in versions if v), key=version_tokens, default="")


# ── Version specifications ───────────────────────────────────────────────────

_OPERATORS = {
    "<=": operator.le,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    ">": operator.gt,
}
# The specification of every version (any version that has a number).
EVERY_VERSION = "*"


def _constraint_matches(key: tuple, constraint: str) -> bool:
    if constraint == EVERY_VERSION:
        return True
    for symbol, compare in _OPERATORS.items():
        if constraint.startswith(symbol):
            other = version_tokens(constraint[len(symbol) :])
            return bool(other) and compare(key, other)
    if ".." in constraint:
        low, high = (version_tokens(side) for side in constraint.split("..", 1))
        return (not low or low <= key) and (not high or key <= high) and bool(low or high)
    if constraint.endswith("*"):
        prefix = version_tokens(constraint[:-1])
        return bool(prefix) and key[: len(prefix)] == prefix
    return key == version_tokens(constraint)


def version_matches(version: Any, spec: str) -> bool:
    """Whether ``version`` satisfies one specification.

    A specification is a comma-separated list of constraints that must all
    hold: an exact version (``17.9.4a``), a prefix (``17.9.*``), a
    comparison (``<17.6.5``, ``>=15.2(7)E8``), an inclusive range
    (``17.3..17.6.4``), or ``*`` alone for every version. Versions compare
    as in :func:`version_tokens`; a device without a version matches none.
    """
    key = version_tokens(version)
    constraints = [part.strip() for part in str(spec or "").split(",") if part.strip()]
    if not key or not constraints:
        return False
    return all(_constraint_matches(key, constraint) for constraint in constraints)


def version_affected(version: Any, specs: list[str]) -> bool:
    """Whether ``version`` satisfies any of ``specs``."""
    return any(version_matches(version, spec) for spec in specs or [])


def validate_version_spec(spec: str) -> str:
    """``""`` when ``spec`` is well-formed, else what is wrong with it."""
    constraints = [part.strip() for part in str(spec or "").split(",") if part.strip()]
    if not constraints:
        return "empty version specification"
    for constraint in constraints:
        if constraint == EVERY_VERSION:
            continue
        body = constraint
        for symbol in _OPERATORS:
            if constraint.startswith(symbol):
                body = constraint[len(symbol) :]
                break
        if ".." in body:
            low, high = body.split("..", 1)
            if not version_tokens(low) and not version_tokens(high):
                return f"range {constraint!r} has no bounds"
            continue
        if not version_tokens(body.rstrip("*")):
            return f"{constraint!r} is not a version"
    return ""


# ── Severity ─────────────────────────────────────────────────────────────────


def normalize_severity(raw: Any, default: str = "medium") -> str:
    text = str(raw or "").strip().lower()
    text = _SEVERITY_ALIASES.get(text, text)
    return text if text in _SEVERITY_RANK else default


def severity_at_least(severity: str, floor: str) -> bool:
    """Whether ``severity`` is as severe as ``floor`` or more."""
    return _SEVERITY_RANK.get(normalize_severity(severity), 99) <= _SEVERITY_RANK.get(normalize_severity(floor), 99)


# ── Classification ───────────────────────────────────────────────────────────


def classify_host(device_type: Any, model: Any, raw_version: Any) -> tuple[str, str]:
    """``(platform, version)`` of an inventory host from its driver, model
    and the version string SNMP or SSH stored for it."""
    version = canonical_version(raw_version)
    text = f"{model or ''} {raw_version or ''}".lower()
    platform = DEVICE_TYPE_PLATFORMS.get(str(device_type or "").strip().lower(), "")
    if platform == "ios" and ("xe" in text or _IOS_XE_RELEASE.match(version)):
        platform = "ios-xe"
    if platform == "ftd" and "adaptive security" in text:
        platform = "asa"
    if not platform:
        platform = next((key for needle, key in _TEXT_PLATFORMS if needle in text), "")
    if platform == "dsm":
        # Build and update number kept apart from the version (``dsm_version``).
        version = dsm_version(raw_version) or version
    if platform == "esxi":
        # The same form as a host read through a vSphere source.
        version = vsphere_version(raw_version) or version
    if not platform and version:
        platform = "other"
    return platform, version


def _version_row(node: dict, keys: tuple[str, ...] = VERSION_ROW_KEYS) -> str:
    for section in node.get("sections") or []:
        if section.get("kind") != "kv":
            continue
        for row in section.get("rows") or []:
            if isinstance(row, list) and len(row) >= 2 and row[0] in keys and str(row[1]).strip():
                return str(row[1]).strip()
    return ""


# Providers whose snapshot devices report a software version.
_VERSIONED_PROVIDERS = ("meraki", "cato", "fmc", "panorama", "appgate", "opnsense", "bigip", "cisco_sdwan", "cisco_aci")
# Management servers whose own node (kind "cloud") reports a version.
_MANAGER_PLATFORMS = ("fmc", "panorama")


# The provider key of a vSphere source (``vsphere.source.PROVIDER``) and the
# node id of a vCenter's own tracked device.
VSPHERE_PROVIDER = "vsphere"
VSPHERE_SERVER_NODE = "server"
# ``inventory.source.kind`` of a vCenter.
_VSPHERE_VCENTER = "vcenter"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _vsphere_device(node_id: str, name: str, platform: str, version: str, raw: str, **more: Any) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": name or node_id,
        "kind": "host" if platform == "esxi" else "cloud",
        "model": PLATFORMS[platform]["label"],
        "serial": "",
        "site": "",
        "platform": platform,
        "version": version,
        "raw_version": raw,
        "major_upgrade": "",
        "host_id": None,
    } | more


def _vsphere_raw(product: dict[str, Any]) -> str:
    """What the server said, as its full name writes it: ``8.0.3 build-24022510``."""
    version, build = (str(product.get(key) or "").strip() for key in ("version", "build"))
    return f"{version} build-{build}" if version and build else version


def vsphere_devices(snapshot: dict) -> list[dict[str, Any]]:
    """The devices of a vSphere snapshot that report a software version, in
    the shape of :func:`snapshot_devices`: every ESXi host whose product
    version came back (platform ``esxi``, node id the server's own reference
    of the host, the one its availability is tracked under) and, for a
    vCenter, the vCenter itself (platform ``vcenter``, node id ``server``).

    A host whose version was not read is left out, never given another
    host's; the one host of an ESXi source takes what the server says about
    itself, which is that host. Virtual machines are not tracked: the guest
    name vSphere holds is not a patch level."""
    # The offline path tracer imports version helpers but carries no vSphere modules.
    from netcontrol.integrations.vsphere import availability as vsphere_availability

    inventory = _dict(snapshot.get("inventory"))
    source = _dict(inventory.get("source"))
    is_vcenter = str(source.get("kind") or "") == _VSPHERE_VCENTER
    about = vsphere_version(source.get("version"), source.get("build"))
    about_raw = _vsphere_raw(source)
    datacenters = {str(d.get("ref") or ""): str(d.get("name") or "") for d in _rows(inventory.get("datacenters"))}
    hosts = [h for h in _rows(inventory.get("hosts")) if str(h.get("ref") or "").strip()]
    devices: list[dict[str, Any]] = []
    if is_vcenter and about:
        name = str(_dict(snapshot.get("org")).get("name") or source.get("name") or "vCenter")
        devices.append(_vsphere_device(VSPHERE_SERVER_NODE, name, "vcenter", about, about_raw))
    for host in hosts:
        product = _dict(host.get("product"))
        version = vsphere_version(product.get("version"), product.get("build"))
        raw = _vsphere_raw(product)
        if not version and not is_vcenter and len(hosts) == 1:
            version, raw = about, about_raw
        if not version:
            continue
        devices.append(
            _vsphere_device(
                str(host["ref"]).strip(),
                str(host.get("name") or "").strip(),
                "esxi",
                version,
                raw,
                site=datacenters.get(str(host.get("datacenter") or ""), ""),
                host_id=vsphere_availability.linked_host_id(host),
            )
        )
    return devices


def snapshot_platform(provider: str, node: dict) -> str:
    """The platform of a device of a ``provider`` snapshot ('' when unknown);
    a legacy provider key reads as its current one."""
    provider = provider_key(provider)
    kind = str(node.get("kind") or "")
    model = str(node.get("model") or "").lower()
    if provider == "meraki":
        return _MERAKI_KIND_PLATFORMS.get(kind, "meraki")
    if provider == "cato":
        return "cato-socket"
    if provider == "fmc":
        if "management center" in model:
            return "fmc"
        return "asa" if "adaptive security" in model else "ftd"
    if provider == "panorama":
        # Panorama itself, and the PAN-OS firewalls it manages (the same
        # platform as a PAN-OS firewall found in the inventory).
        return "panorama" if kind == "cloud" else "pan-os"
    if provider == "appgate":
        # Every appliance (Controller, Gateway, Portal...) runs the same image.
        return "appgate" if kind == "appliance" else ""
    if provider == "bigip":
        return "bigip" if kind == "appliance" else ""
    if provider == "cisco_aci":
        platform = str(node.get("platform") or "")
        return platform if platform in ACI_PLATFORMS else ""
    if provider == "cisco_sdwan":
        platform = str(node.get("platform") or "")
        if platform == "ios-xe" or platform in SDWAN_PLATFORMS:
            return platform
        return "sdwan-unclassified" if kind == "appliance" else ""
    if provider == "opnsense":
        # The firewall itself; its OpenVPN servers and gateways carry no version.
        return "opnsense" if kind == "appliance" else ""
    return ""


def snapshot_devices(snapshot: dict, provider: str) -> list[dict[str, Any]]:
    """The devices of a topology snapshot that report a software version.

    Meraki devices carry their firmware, Cato Sockets their Socket version,
    the FTDs of a Cisco FMC their software and the FMC its own version, the
    firewalls of a Palo Alto Panorama their PAN-OS and Panorama its own, the
    appliances of an Appgate SDP collective their appliance version, an
    OPNsense firewall its OPNsense version (and the newer major release it
    reports as available, ``major_upgrade``); all
    are read from the detail sections the snapshot already holds, so
    snapshots collected before the tracker existed are covered. Nodes
    without a version (a Cato IPsec site, a PoP, a users node) are skipped.
    AWS snapshots carry no software versions. A vSphere snapshot has no
    nodes: its ESXi hosts and the vCenter are read from the inventory it
    stores (:func:`vsphere_devices`).
    """
    provider = provider_key(provider)
    if provider == VSPHERE_PROVIDER:
        return vsphere_devices(snapshot)
    if provider not in _VERSIONED_PROVIDERS:
        return []
    site_names = {s.get("id"): s.get("name") or s.get("id") or "" for s in snapshot.get("sites") or []}
    devices: list[dict[str, Any]] = []
    for node in snapshot.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        kind = str(node.get("kind") or "")
        if kind in ("wan", "external", "vpn_peer", "users", "user", "vpc"):
            continue
        raw_version = _version_row(node)
        if provider == "cisco_aci":
            raw_version = reported_build(node.get("version") or raw_version)
        platform = snapshot_platform(provider, node)
        if not raw_version or not platform or (kind == "cloud" and platform not in _MANAGER_PLATFORMS):
            continue
        if provider == "cisco_aci":
            # Keep the observation in history, but persist the uncertainty
            # across reloads and exclude it from both PSIRT and lifecycle.
            version = aci_version(platform, raw_version)
            if node.get("version_conflict") or not version:
                platform, version = "aci-unverified", raw_version
        elif provider == "cisco_sdwan":
            version = sdwan_version(raw_version)
            if not version:
                # Retain an unfamiliar build without treating a substring as a known release.
                platform, version = "sdwan-unclassified", sdwan_build(raw_version)
        else:
            version = canonical_version(raw_version)
        if not version:
            continue
        inventory = node.get("inventory") if isinstance(node.get("inventory"), dict) else {}
        devices.append(
            {
                "node_id": str(node.get("id") or ""),
                "name": str(node.get("label") or node.get("serial") or node.get("id") or ""),
                "kind": kind,
                "model": str(node.get("model") or ""),
                "serial": str(node.get("serial") or ""),
                "site": str(site_names.get(node.get("site"), "") or ""),
                "platform": platform,
                "version": version,
                "raw_version": raw_version,
                "major_upgrade": canonical_version(_version_row(node, MAJOR_UPGRADE_ROW_KEYS)),
                "host_id": inventory.get("host_id") if inventory else None,
            }
            | ({"source": provider} if provider in ("cisco_sdwan", "cisco_aci") else {})
            # The firmware status a collector read (Meraki), for the firmware findings.
            | ({"firmware_status": node["firmware_status"]} if isinstance(node.get("firmware_status"), dict) else {})
            # The hardware end-of-sale / end-of-support status a collector read (Meraki).
            | ({"hardware_eox": node["hardware_eox"]} if isinstance(node.get("hardware_eox"), dict) else {})
        )
    return devices


def snapshot_device_key(provider: str, org_ref: int, device: dict) -> str:
    """The tracked-device key of a ``snapshot_devices`` entry of one source:
    ``<provider>:<org_ref>:<serial, else node id>``. ACI node numbers
    repeat across pods and a replacement at the same DN has its own history."""
    if provider == "cisco_aci":
        return f"{provider}:{org_ref}:{device['node_id']}:{device.get('serial') or ''}"
    return f"{provider}:{org_ref}:{device.get('serial') or device.get('node_id')}"


# ── Catalogue entries: kinds, Cisco bug IDs, field notice numbers ────────────

# ``software_advisories.kind`` (migration 0185): a security advisory, or a
# Cisco field notice (a hardware or software problem that is not a
# vulnerability). Both are matched, alerted and notified alike.
ADVISORY_KINDS = ("advisory", "field-notice")
FIELD_NOTICE = "field-notice"

# A Cisco defect (bug) ID: "CSC", two letters and five digits (CSCwf67316).
_BUG_ID_RE = re.compile(r"CSC([a-z]{2})([0-9]{5})", re.ASCII | re.IGNORECASE)
# A Cisco field notice number: FN74035, fn-74035, "FN 74035", "FN - 74035",
# or the bare number. The second run of spaces is only tried after a dash,
# so a long run of spaces has one way to match (no polynomial backtracking).
_FIELD_NOTICE_RE = re.compile(r"(?:FN\s*(?:-\s*)?)?([0-9]{4,6})", re.ASCII | re.IGNORECASE)


def normalize_bug_id(text: Any) -> str:
    """A Cisco bug ID as Cisco writes it (``CSCwf67316``: ``CSC``, the two
    letters in lower case, the digits), or ``""`` when ``text`` is not one."""
    match = _BUG_ID_RE.fullmatch(str(text or "").strip())
    return f"CSC{match.group(1).lower()}{match.group(2)}" if match else ""


def normalize_bug_ids(values: Iterable[Any]) -> tuple[list[str], list[str]]:
    """The Cisco bug IDs of ``values`` in canonical form, each once in the
    order given, and the non-blank values that are not bug IDs."""
    bug_ids: list[str] = []
    invalid: list[str] = []
    for value in values or []:
        text = str(value or "").strip()
        if not text:
            continue
        bug_id = normalize_bug_id(text)
        if not bug_id:
            invalid.append(text)
        elif bug_id not in bug_ids:
            bug_ids.append(bug_id)
    return bug_ids, invalid


def normalize_field_notice_id(text: Any) -> str:
    """A Cisco field notice number as ``FN<number>`` (``FN 74035``,
    ``fn-74035`` and ``74035`` are ``FN74035``), or ``""`` when ``text`` is
    not one. The cisco.com address of the notice is not derived from it:
    its folder is not reliably derivable from the number."""
    match = _FIELD_NOTICE_RE.fullmatch(str(text or "").strip())
    return f"FN{match.group(1)}" if match else ""


def advisory_search_terms(term: Any) -> list[str]:
    """What a catalogue search for ``term`` looks for, in lower case: the
    term itself and, when it is a field notice number in any spelling
    (``FN 74035``), the ID the notice is stored under. Empty for a blank term."""
    needle = str(term or "").strip().lower()
    stored_id = normalize_field_notice_id(needle).lower()
    return list(dict.fromkeys(text for text in (needle, stored_id) if text))


def advisory_matches_search(advisory: dict, term: Any) -> bool:
    """Whether ``term`` (see :func:`advisory_search_terms`) is a
    case-insensitive part of the catalogue entry's ID, title, one of its
    CVEs or one of its Cisco bug IDs (a blank term matches every entry)."""
    needles = advisory_search_terms(term)
    if not needles:
        return True
    texts = (
        advisory.get("advisory_id"),
        advisory.get("title"),
        *(advisory.get("cves") or []),
        *(advisory.get("bug_ids") or []),
    )
    return any(needle in str(text or "").lower() for text in texts for needle in needles)


# ── Advisory matching ────────────────────────────────────────────────────────


# The ``software_advisories.source`` of a Cisco product search. An
# advisory that names a family but no affected version is stored
# with the specification ``*`` and is an *unconfirmed* match.
MERAKI_ADVISORY_SOURCE = "cisco-psirt-meraki"
APIC_ADVISORY_SOURCE = "cisco-psirt-apic"
CONFIRMED = "confirmed"
UNCONFIRMED = "unconfirmed"


def advisory_match_confidence(advisory: dict) -> str:
    """A Cisco product search alone is not evidence for an affected release."""
    if advisory.get("source") in (MERAKI_ADVISORY_SOURCE, APIC_ADVISORY_SOURCE) and EVERY_VERSION in (
        advisory.get("affected_versions") or []
    ):
        return UNCONFIRMED
    return CONFIRMED


def _fixed_for_train(version: Any, fixed_versions: list[str]) -> bool:
    """Whether ``version`` is at or above the fixed release of its own train
    (the first number: ``18`` for ``18.107.2``); a train with no fix is not."""
    key = version_tokens(version)
    if not key:
        return False
    for fixed in fixed_versions:
        other = version_tokens(fixed)
        if other and other[:1] == key[:1] and key >= other:
            return True
    return False


def advisory_applies(device: dict, advisory: dict) -> bool:
    """Whether ``advisory`` names the platform, product and version of
    ``device``. An advisory without a platform applies to every platform;
    ``product_match`` is a case-insensitive substring of the model. An
    advisory with ``device_keys`` (one found on given devices, such as an
    OPNsense audit finding) applies only to those devices."""
    if not advisory.get("enabled", True):
        return False
    scope = advisory.get("device_keys") or []
    if scope and str(device.get("device_key") or "") not in scope:
        return False
    platform = str(advisory.get("platform") or "")
    if platform and platform != str(device.get("platform") or ""):
        return False
    if device.get("platform") == "aci-unverified":
        return False
    if advisory.get("source") == APIC_ADVISORY_SOURCE and device.get("platform") != "aci-apic":
        return False
    if device.get("platform") in ACI_PLATFORMS:
        release = aci_release(device)
        if not release:
            return False
        if advisory.get("source") == "cisco-psirt":
            if device["platform"] != "aci-switch" or psirt_release_key("aci-switch", release) not in psirt_releases(advisory):
                return False
    # IOS XE is shared with inventory. The built-in SD-WAN dates cover
    # only Manager devices; a normal administrator entry still covers both.
    if advisory.get("source") == "lifecycle" and str(advisory.get("advisory_id")).startswith(SDWAN_XE_LIFECYCLE_PREFIX):
        if device.get("source") != "cisco_sdwan":
            return False
    if device.get("source") == "cisco_sdwan" or device.get("platform") in SDWAN_PLATFORMS:
        if advisory.get("source") == "cisco-psirt":
            if not sdwan_psirt_eligible(device):
                return False
            if psirt_release_key(device["platform"], device["version"]) not in psirt_releases(advisory):
                return False
    if device.get("platform") == "sdwan-unclassified" and (not platform or not sdwan_version(device.get("version"))):
        return False
    product = str(advisory.get("product_match") or "").strip().lower()
    if product and product not in str(device.get("model") or "").lower():
        return False
    if not version_affected(device.get("version"), list(advisory.get("affected_versions") or [])):
        return False
    if advisory_match_confidence(advisory) == UNCONFIRMED:
        return not _fixed_for_train(device.get("version"), list(advisory.get("fixed_versions") or []))
    return True


def find_advisory_matches(devices: list[dict], advisories: list[dict]) -> list[dict[str, Any]]:
    """Matching devices and advisories, most severe first. Confidence in the
    version match is independent of the advisory's severity."""
    matches: list[dict[str, Any]] = []
    for device in devices:
        for advisory in advisories:
            if advisory_applies(device, advisory):
                matches.append(
                    {
                        "device_key": device["device_key"],
                        "advisory_id": advisory["advisory_id"],
                        "severity": normalize_severity(advisory.get("severity")),
                        "match_confidence": advisory_match_confidence(advisory),
                    }
                )
    matches.sort(key=lambda m: (_SEVERITY_RANK[m["severity"]], m["device_key"], m["advisory_id"]))
    return matches


def version_spread(devices: list[dict]) -> list[dict[str, Any]]:
    """Per platform: how many devices run each version, the newest version
    seen and the most common one, newest version first."""
    by_platform: dict[str, dict[str, int]] = {}
    for device in devices:
        platform = str(device.get("platform") or "other")
        version = str(device.get("version") or "")
        if not version:
            continue
        by_platform.setdefault(platform, {})
        by_platform[platform][version] = by_platform[platform].get(version, 0) + 1
    spread: list[dict[str, Any]] = []
    for platform, counts in by_platform.items():
        # Opaque/conflicting observations have no safe release ordering.
        ordered = platform != "aci-unverified"
        newest = newest_version(list(counts)) if ordered else ""
        most_common = max(counts, key=lambda v: (counts[v], version_tokens(v) if ordered else ()))
        total = sum(counts.values())
        versions = [
            {"version": version, "count": count, "behind_newest": ordered and version != newest}
            for version, count in sorted(counts.items(), key=lambda item: version_tokens(item[0]) if ordered else (), reverse=True)
        ]
        spread.append(
            {
                "platform": platform,
                "label": PLATFORMS.get(platform, PLATFORMS["other"])["label"],
                "device_count": total,
                "version_count": len(counts),
                "newest_version": newest,
                "most_common_version": most_common,
                "behind_newest": total - counts[newest] if ordered else 0,
                "versions": versions,
            }
        )
    spread.sort(key=lambda p: (-p["device_count"], p["label"]))
    return spread
