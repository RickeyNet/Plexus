"""Driver ABC, registry, and shared dataclasses.

A ``Driver`` is stateless: methods take parameters and return data
(command lists, show-command strings).  Network I/O stays in the
caller (the playbook or route handler) so drivers remain trivially
unit-testable without Netmiko or a real device.

Registration is by Plexus ``device_type`` string (the same value stored
on ``hosts.device_type`` and accepted by Netmiko).  A single driver
class can register itself for several device_types via the
``device_types`` class variable; ``cisco_nxos`` and ``cisco_nxos_ssh``
share one driver, for example.
"""

from __future__ import annotations

import ipaddress
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar, NamedTuple

from netcontrol.drivers.show_commands import NONE as NO_SHOW_COMMANDS, ShowCommands


class DriverCapabilityError(NotImplementedError):
    """Raised when a driver is asked for a capability it does not implement.

    Subclasses ``NotImplementedError`` so callers can catch the standard
    type, but the dedicated subclass makes it obvious in logs/tracebacks
    that the failure is a driver gap (add the method to the vendor's
    driver) versus a generic abstract-method bug.
    """


class DriverInputError(ValueError):
    """Raised when a value handed to a driver cannot go into a command line."""


class ImageUploadError(Exception):
    """An image upload over a device's API that did not succeed
    (``Driver.upgrade_upload_image``). ``retry``: whether the same upload may
    work a second time."""

    def __init__(self, message: str, *, retry: bool) -> None:
        super().__init__(message)
        self.retry = retry


class BootImageCommands(NamedTuple):
    """What points a device's next boot at an image. ``config_mode``: the
    lines are configuration, else exec commands."""

    commands: list[str]
    config_mode: bool


class UpgradeAnswer(NamedTuple):
    """What to type at a question an install asks. ``answer`` is empty when
    nothing may be typed at it; ``reason`` is empty only for a go-ahead.
    ``more``: this is not the go-ahead yet, the install asks again."""

    answer: str
    reason: str = ""
    more: bool = False


class SelfCommit(NamedTuple):
    """Whether an install commits itself. ``case`` says why it does (empty:
    it does not); ``note`` warns that it is not known."""

    case: str
    note: str


_YES_NO = re.compile(r"[\[(]\s*(?:y|yes|n|no)\s*[,/|]\s*(?:y|yes|n|no)\s*[\])]", re.IGNORECASE)


def unanswered_question(output: str | None, device: str) -> UpgradeAnswer | None:
    """For an install no question is documented for: the refusal to answer
    the one ``output`` ends in, or None while none is waiting."""
    lines = [line for line in (output or "").splitlines() if line.strip()]
    if not lines:
        return None
    last = lines[-1].strip()
    unfinished = not str(output).endswith(("\n", "\r"))
    if _YES_NO.search(last) or (unfinished and last[-1] in ":?"):
        return UpgradeAnswer("", f"The {device} asked a question Plexus does not answer: {last[:200]}")
    return None


def flash_free_bytes(output: str | None) -> int | None:
    """The ``N bytes free`` figure of a Cisco ``dir`` reply."""
    match = re.search(r"(\d+)\s+bytes\s+free", output or "")
    return int(match.group(1)) if match else None


# An interface name as a driver puts it into a command: letters, digits and
# ``/ . : _ , -`` in words with one space between them (``GigabitEthernet 0/1``,
# ``range Gi1/0/1 - 4``). Nothing a device reads as a second line, a help
# request or a pipe.
_INTERFACE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9/.:_,-]*(?: [A-Za-z0-9/.:_,-]+)*")
_INTERFACE_NAME_MAX = 100


def _normalise_mac(raw: str) -> str:
    """Convert any common MAC representation to lower-case colon-separated hex.

    Cisco show output uses Cisco-style ``aabb.ccdd.eeff``; Arista / Junos
    print ``aa:bb:cc:dd:ee:ff``; some platforms print hyphen-separated.
    The downstream sqlite/postgres rows store the colon form, so we
    canonicalise here once.
    """
    hex_only = "".join(c for c in raw.lower() if c in "0123456789abcdef")
    if len(hex_only) != 12:
        return raw.strip().lower()
    return ":".join(hex_only[i : i + 2] for i in range(0, 12, 2))


# Every VLAN a trunk can carry, stored literally instead of 4094 ids.
ALL_VLANS = "1-4094"
_VLAN_RANGE = re.compile(r"^(\d+)\s*-\s*(\d+)$")


def parse_vlan_ranges(text: str) -> set[int]:
    """The VLAN ids of a list such as ``"1-5,10,20-22"`` (``"ALL"``: every
    VLAN, ``"NONE"`` or an unreadable item: none). Ids outside 1-4094 are dropped."""
    out: set[int] = set()
    for part in str(text or "").split(","):
        part = part.strip()
        if part.upper() == "ALL":
            return set(range(1, 4095))
        match = _VLAN_RANGE.match(part)
        if match:
            first, last = int(match.group(1)), int(match.group(2))
            out.update(range(max(first, 1), min(last, 4094) + 1))
        elif part.isdigit() and 1 <= int(part) <= 4094:
            out.add(int(part))
    return out


def vlan_csv(text: str) -> str:
    """The comma-separated sorted VLAN ids of a trunk's allowed list (the
    ``interface_inventory.trunk_vlans`` form), or ``ALL_VLANS`` for every VLAN."""
    vlans = parse_vlan_ranges(text)
    if len(vlans) == 4094:
        return ALL_VLANS
    return ",".join(str(v) for v in sorted(vlans))


def _row_value(row: dict, *keys: str) -> str:
    """The first non-empty of ``keys`` in an ntc-templates row, as text (a
    List value is joined with commas). The names differ between templates
    and between ntc-templates versions, so callers name every candidate."""
    for key in keys:
        value = row.get(key)
        if isinstance(value, list):
            value = ",".join(str(v).strip() for v in value if str(v).strip())
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _ip_or_blank(text: str) -> str:
    try:
        return str(ipaddress.ip_address(text.strip()))
    except ValueError:
        return ""


def _speed_mbps(text: str) -> int:
    """Mbps of a status table's speed column (``a-1000``, ``10G``, ``2.5G``, ``100``; ``auto``: 0)."""
    value = text.strip().lower().removeprefix("a-")
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([gm]?)", value)
    if not match:
        return 0
    number = float(match.group(1))
    return int(number * 1000) if match.group(2) == "g" else int(number)


def _duplex_word(text: str) -> str:
    value = text.strip().lower()
    if not value:
        return ""
    if "full" in value:
        return "full"
    if "half" in value:
        return "half"
    return "unknown"


# Status-table words of a port whose link is up, and of one shut down by its configuration.
_OPER_UP = frozenset({"connected", "up", "monitoring"})
_ADMIN_DOWN = frozenset({"disabled"})
_CONFIG_VLAN = re.compile(r"^vlan\s+([\d,\s-]+)$", re.IGNORECASE)
_CONFIG_NAME = re.compile(r"^\s+name\s+(.+?)\s*$", re.IGNORECASE)
# ``hostname X`` (IOS, IOS-XE, IOS-XR, NX-OS, EOS, ASA / FTD, AOS-CX),
# ``hostname "X"`` (AOS-Switch), ``switchname X`` (older NX-OS).
_CONFIG_HOSTNAME = re.compile(r'^(?:hostname|switchname)\s+(?:"([^"]+)"|(\S+))\s*$', re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True, slots=True)
class NetflowConfig:
    """Inputs to ``Driver.build_netflow_config``.

    Kept as a dataclass (rather than positional args) so future fields
    - export protocol version, source interface override, IPFIX vs v9
    selection - can be added without changing every driver signature.
    """

    collector_ip: str
    collector_port: int
    interfaces: list[str]
    sampling_rate: int = 1
    exporter_name: str = "PLEXUS-EXPORT"
    monitor_name: str = "PLEXUS-MON"
    record_name: str = "PLEXUS-RECORD"
    sampler_name: str = "PLEXUS-SAMPLER"

    def __post_init__(self) -> None:
        # Every driver builds ``interface <name>`` from these, whoever supplied them.
        for name in self.interfaces:
            if not isinstance(name, str) or len(name) > _INTERFACE_NAME_MAX or not _INTERFACE_NAME.fullmatch(name):
                raise DriverInputError(f"{str(name)[:80]!r} is not an interface name")


@dataclass(frozen=True, slots=True)
class RouteTableCommands:
    """The show commands that read a device's route table.

    ``summary`` is the cheap command the monitoring poll runs every tick to
    see whether the table moved (``None``: the platform has none, so the
    full table is read every tick); ``table`` prints the full table of the
    global routing instance; ``all_vrfs`` prints every VRF's table
    (``None``: ``table`` already does, or the platform has no VRFs). The
    path trace reads the stored output (``netcontrol.integrations.pathtrace``).
    """

    summary: str | None
    table: str
    all_vrfs: str | None = None


# What the monitoring poll sent to every device before the drivers knew the
# commands: the fallback for a device_type without a driver.
IOS_ROUTE_TABLE_COMMANDS = RouteTableCommands("show ip route summary", "show ip route", "show ip route vrf *")


class Driver:
    """Vendor-neutral capability surface for a network device.

    Concrete drivers override ``device_types`` (the set of Plexus
    device_type strings they handle) and whichever capability methods
    they support.  Anything left as the base implementation raises
    ``DriverCapabilityError`` so callers fail loudly rather than
    silently doing the wrong thing.
    """

    device_types: ClassVar[tuple[str, ...]] = ()
    vendor: ClassVar[str] = "generic"
    display_name: ClassVar[str] = "Generic"
    # False for a device with no command line to log in to (an Aruba Instant
    # On switch): nothing opens an SSH session to it, see ``supports_cli``.
    cli: ClassVar[bool] = True
    # The Netmiko platform a session is opened as, when it is not the device
    # type itself: ntc-templates files its templates under one name per
    # platform (``hp_procurve``), and Netmiko looks them up by the session's.
    session_type: ClassVar[str | None] = None
    # The ntc-templates platform the show commands are parsed as, when the
    # session's has no templates: a Netgear managed switch is reached with
    # Netmiko's ``netgear_prosafe`` and prints the Broadcom ICOS tables.
    template_platform: ClassVar[str | None] = None
    # The read-only commands the command runner may send to the platform
    # (``show_commands.py``). Nothing is allowed unless the driver says so.
    show_commands: ClassVar[ShowCommands] = NO_SHOW_COMMANDS

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        """Return the config-mode command lines that enable NetFlow export."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement build_netflow_config()")

    def netflow_verify_command(self) -> str:
        """Return a ``show`` command that confirms the exporter is up."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement netflow_verify_command()")

    def netflow_statistics_command(self) -> str:
        """Read exporter counters on platforms with a separate statistics view."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement netflow_statistics_command()")

    def capture_running_config_command(self) -> str:
        """Return the show command that dumps the device's running config.

        The result is consumed by config-backup and lab snapshot code that
        SSHes to the device, runs the command, and stores the raw text.
        Vendor-specific because e.g. Juniper Junos uses
        ``show configuration | display set`` while Cisco uses
        ``show running-config``.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement capture_running_config_command()")

    def capture_full_config_command(self) -> str:
        """Return the show command that dumps the running config with
        default values included.

        Config Backups stores this form so a search finds settings left
        at their default (``show running-config`` omits them).  Platforms
        with no such form keep the plain capture command, which is what
        this default returns.
        """
        return self.capture_running_config_command()

    def route_table_commands(self) -> RouteTableCommands:
        """Return the show commands that read the device's route table.

        Consumed by the monitoring poll, which stores the output for the
        path trace. Vendor-specific because an ASA or Junos prints its
        table with ``show route`` and a FortiGate with ``get router info
        routing-table all``, and because the all-VRFs form differs
        (``vrf *`` on IOS, ``vrf all`` on NX-OS and EOS).
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement route_table_commands()")

    def state_parsers(self) -> dict[str, Callable[[str], dict[str, str]]]:
        """The parsers of the state-capture areas whose output this platform
        prints its own way (area -> one answer to ``{name: text}``). An area
        left out is read by ``netcontrol/device_state.py``'s own parser."""
        return {}

    def save_config_commands(self) -> list[str]:
        """Return the command(s) that persist running-config to startup.

        Returned as a list because some platforms (NX-OS) want a single
        ``copy running-config startup-config`` while others may need
        multiple steps.  An empty list means "no save step required"
        (e.g. Junos commit semantics, where ``commit`` already persists).

        Most callers will prefer Netmiko's ``conn.save_config()`` which
        handles vendor quirks automatically; this exists for routes that
        push config without Netmiko's high-level helper.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement save_config_commands()")

    # ── MAC address-table capability surface ───────────────────────────────
    #
    # The mac_tracking collector historically polled the bridge / Q-BRIDGE
    # MIB over SNMP, which on Cisco needs a per-VLAN SNMPv3 context dance
    # to see anything beyond VLAN 1.  CLI scraping with ntc-templates
    # parses the same data from one ``show mac address-table`` command
    # without any of that ceremony.  The driver owns the command and the
    # row-normalisation so the collector stays vendor-neutral.
    #
    # The default implementation here covers every CLI that ships
    # Cisco-style output (``show mac address-table`` returning a vlan /
    # mac / type / port-name table parseable by the bundled ntc-template
    # ``cisco_ios_show_mac_address-table``).  That's IOS, IOS-XE, NX-OS,
    # and Arista EOS — all four can rely on the base implementation.
    # Junos, Palo Alto, Fortinet, Cisco XR all need overrides if/when MAC
    # tracking is wanted there.

    def mac_table_show_command(self) -> str:
        """Return the show command that dumps the device's MAC address table.

        Raises ``DriverCapabilityError`` by default so a firewall driver
        (which has no L2 forwarding table) doesn't accidentally get a
        switch-only command shipped to its SSH session.  Switch / bridge
        drivers override.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement mac_table_show_command()")

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        """Normalise textfsm-parsed rows into the collector's schema.

        Input is what Netmiko returns from ``send_command(...,
        use_textfsm=True)`` — a list of dicts whose keys come from the
        ntc-template column names (vendor-specific).  Output is a list of
        ``{"mac", "vlan", "port", "type"}`` dicts the collector can hand
        straight to ``upsert_mac_entry``.

        Default raises ``DriverCapabilityError`` to match the show-command
        contract above; switch drivers override with vendor-appropriate
        column names.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_mac_table()")

    @staticmethod
    def _parse_cisco_style_mac_rows(parsed_rows: list[dict]) -> list[dict]:
        """Shared helper for drivers whose textfsm template matches the
        cisco_ios ``show mac address-table`` schema (vlan / destination_address
        / type / destination_port).  IOS, IOS-XE, NX-OS and Arista EOS all
        use this layout, so they call into this helper rather than duplicating
        the row-normalisation logic.
        """
        out: list[dict] = []
        for row in parsed_rows or []:
            mac_raw = (row.get("destination_address") or row.get("mac") or row.get("mac_address") or "").strip()
            if not mac_raw:
                continue
            # ntc-templates 9 names the column vlan_id and prints the ports as a list.
            vlan_raw = _row_value(row, "vlan_id", "vlan")
            try:
                vlan = int(vlan_raw)
            except ValueError, TypeError:
                # Cisco prints "All" for system / multicast entries — skip
                # them, they're not learnt MACs.
                continue
            port = _row_value(row, "destination_port", "ports", "port").split(",")[0].strip()
            if not port or port.lower() in ("cpu", "router", "switch"):
                continue
            type_raw = str(row.get("type", "dynamic")).strip().lower()
            out.append(
                {
                    "mac": _normalise_mac(mac_raw),
                    "vlan": vlan,
                    "port": port,
                    "type": type_raw if type_raw in ("dynamic", "static") else "dynamic",
                }
            )
        return out

    # ── VLAN, port and neighbor tables (CLI) ──────────────────────────────
    #
    # The topology inventory collection reads these over the SSH session it
    # already holds, so a switch without SNMP still gets its VLANs, ports and
    # CDP/LLDP neighbors. Each show command is parsed by ntc-templates
    # (Netmiko ``use_textfsm=True``) and the driver turns those rows into the
    # Plexus rows: ``parse_vlans`` -> ``{"vlan_id", "name", "state"}``,
    # ``parse_interfaces`` -> the ``interface_inventory`` fields,
    # ``parse_neighbors`` -> ``{"local_interface", "remote_device_name",
    # "remote_ip", "remote_interface", "protocol", "remote_platform"}`` (the
    # SNMP neighbor discovery's keys) plus ``"remote_capabilities"``. A
    # firewall keeps the raising defaults.

    def vlan_show_command(self) -> str:
        """Return the show command that lists the VLANs defined on the device."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement vlan_show_command()")

    def interface_status_show_command(self) -> str:
        """Return the show command that prints one status line per port."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement interface_status_show_command()")

    def interface_switchport_show_command(self) -> str:
        """Return the show command that prints each port's access VLAN and trunk VLANs."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement interface_switchport_show_command()")

    def interface_detail_show_command(self) -> str:
        """Return the show command that prints each interface's MTU, for a
        platform whose status table does not carry it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement interface_detail_show_command()")

    def parse_port_readings(
        self, status_rows: list[dict], switchport_rows: list[dict], detail_rows: list[dict]
    ) -> dict[str, dict[str, int]]:
        """``interface_key(name) -> {"mtu", "native_vlan"}`` from the parsed
        status, switchport and ``interface_detail_show_command()`` rows; 0
        where a value was not printed."""
        return Driver._parse_port_reading_rows(status_rows, switchport_rows, detail_rows)

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        """Return ``(protocol, command)`` pairs that print the CDP / LLDP neighbors, CDP first."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement neighbor_show_commands()")

    def parse_vlans(self, rows: list[dict]) -> list[dict]:
        """Normalise the parsed ``vlan_show_command()`` rows into ``{"vlan_id", "name", "state"}``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_vlans()")

    def parse_config_vlans(self, config_text: str) -> list[dict]:
        """The VLANs a running configuration declares, for a device whose
        VLAN command was rejected or not parsed (same row shape as ``parse_vlans``)."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_config_vlans()")

    def parse_config_hostname(self, config_text: str) -> str:
        """The device's own name, as its running configuration sets it, or
        ``""`` when it sets none. The default reads the Cisco-style
        top-level ``hostname X`` line; a platform that writes its name
        another way overrides this."""
        return self._parse_cisco_style_config_hostname(config_text)

    def parse_interfaces(self, status_rows: list[dict], switchport_rows: list[dict]) -> list[dict]:
        """Merge the parsed status and switchport rows into ``interface_inventory`` rows."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_interfaces()")

    def parse_neighbors(self, protocol: str, rows: list[dict]) -> list[dict]:
        """Normalise the parsed rows of one ``neighbor_show_commands()`` command."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_neighbors()")

    @staticmethod
    def _parse_cisco_style_vlan_rows(rows: list[dict]) -> list[dict]:
        """Shared helper for the ``show vlan`` templates of IOS, NX-OS and EOS
        (vlan_id / vlan_name / status)."""
        out: dict[int, dict] = {}
        for row in rows or []:
            raw = _row_value(row, "vlan_id", "vlan", "tag")
            if not raw.isdigit() or not 1 <= int(raw) <= 4094:
                continue
            state = _row_value(row, "status", "state").lower() or "active"
            out[int(raw)] = {"vlan_id": int(raw), "name": _row_value(row, "vlan_name", "name"), "state": state}
        return [out[vid] for vid in sorted(out)]

    @staticmethod
    def _parse_cisco_style_config_vlans(config_text: str) -> list[dict]:
        """Shared helper: the ``vlan N`` / `` name X`` blocks of an IOS, NX-OS
        or EOS configuration (``vlan 10,20-22`` declares several, unnamed)."""
        found: dict[int, str] = {}
        current: int | None = None
        for line in str(config_text or "").splitlines():
            match = _CONFIG_VLAN.match(line.rstrip())
            if match:
                ids = parse_vlan_ranges(match.group(1).replace(" ", ""))
                for vid in ids:
                    found.setdefault(vid, "")
                current = next(iter(ids)) if len(ids) == 1 else None
                continue
            name = _CONFIG_NAME.match(line)
            if current is not None and name:
                # AOS-Switch quotes the name.
                found[current] = name.group(1).strip('"')
            elif line.strip() and not line.startswith((" ", "\t")):
                current = None
        return [{"vlan_id": vid, "name": found[vid], "state": "active"} for vid in sorted(found)]

    @staticmethod
    def _parse_cisco_style_config_hostname(config_text: str) -> str:
        """Shared helper: the first top-level ``hostname X`` (or quoted, or
        NX-OS ``switchname X``) line of a configuration, or ``""``."""
        match = _CONFIG_HOSTNAME.search(str(config_text or ""))
        return (match.group(1) or match.group(2)).strip() if match else ""

    @staticmethod
    def _parse_cisco_style_interface_rows(status_rows: list[dict], switchport_rows: list[dict]) -> list[dict]:
        """Shared helper for the ``show interface(s) status`` and ``show
        interface(s) switchport`` templates of IOS, NX-OS and EOS. Rows are
        matched by interface name across the abbreviations; the status
        table's spelling is stored. Value conventions follow the SNMP
        collector: up/down words, Mbps, access VLAN 0 when none, trunk VLANs
        as ``vlan_csv``."""
        from netcontrol.integrations.pathtrace.route_tables import interface_key

        switchports = {
            interface_key(_row_value(row, "interface", "name", "port")): row
            for row in switchport_rows or []
            if _row_value(row, "interface", "name", "port")
        }
        out: list[dict] = []
        for row in status_rows or []:
            port = _row_value(row, "port", "interface")
            if not port:
                continue
            status = _row_value(row, "status").lower()
            status_vlan = _row_value(row, "vlan_id", "vlan").lower()
            switchport = switchports.get(interface_key(port), {})
            mode = _row_value(switchport, "mode", "operational_mode").lower()
            admin_mode = _row_value(switchport, "admin_mode", "administrative_mode").lower()
            trunk = "trunk" in mode or ("trunk" in admin_mode and mode in ("", "down")) or status_vlan == "trunk"
            access = _row_value(switchport, "access_vlan") or status_vlan.split(",")[0]
            description = _row_value(row, "name", "description")
            out.append(
                {
                    "name": port,
                    # NX-OS prints "--" for a port without a description.
                    "description": "" if description == "--" else description,
                    "admin_state": "down" if status in _ADMIN_DOWN else ("up" if status else ""),
                    "oper_state": "up" if status in _OPER_UP else ("down" if status else ""),
                    "speed_mbps": _speed_mbps(_row_value(row, "speed")),
                    "duplex": _duplex_word(_row_value(row, "duplex")),
                    "access_vlan": 0 if trunk or not access.isdigit() else int(access),
                    # A trunk whose allowed list was not printed (no switchport row) stays unknown.
                    "trunk_vlans": vlan_csv(_row_value(switchport, "trunking_vlans", "trunk_vlans", "allowed_vlans"))
                    if trunk
                    else "",
                }
            )
        return out

    @staticmethod
    def _parse_port_reading_rows(*tables: list[dict]) -> dict[str, dict[str, int]]:
        """Shared helper: the MTU and the native VLAN of each port, from any
        parsed table that names them (``mtu``; ``native_vlan`` or
        ``vlan_native``). A later table wins; a value out of range is no
        reading."""
        from netcontrol.integrations.pathtrace.route_tables import interface_key

        found: dict[str, dict[str, int]] = {}
        for rows in tables:
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                name = _row_value(row, "port", "interface")
                if not name:
                    continue
                entry = found.setdefault(interface_key(name), {"mtu": 0, "native_vlan": 0})
                mtu = _row_value(row, "mtu")
                if mtu.isdigit() and 64 <= int(mtu) <= 65535:
                    entry["mtu"] = int(mtu)
                native = _row_value(row, "native_vlan", "vlan_native")
                if native.isdigit() and 1 <= int(native) <= 4094:
                    entry["native_vlan"] = int(native)
        return found

    @staticmethod
    def _parse_neighbor_rows(protocol: str, rows: list[dict]) -> list[dict]:
        """Shared helper for every CDP / LLDP neighbor template (IOS, NX-OS,
        EOS, Junos, IOS-XR name the same things differently)."""
        out: list[dict] = []
        for row in rows or []:
            local = _row_value(row, "local_interface", "local_port")
            name = _row_value(row, "neighbor_name", "neighbor", "destination_host", "system_name", "chassis_id")
            if not local or not name:
                continue
            if protocol == "cdp":
                # NX-OS prints "name(SERIAL)" as the Device ID; the SNMP discovery keeps the name.
                name = name.split("(")[0].strip() or name
                remote = _row_value(row, "neighbor_interface", "remote_port", "port_id")
                platform = _row_value(row, "platform")
            else:
                remote = _row_value(row, "neighbor_port_id", "neighbor_interface", "neighbor_port_description")
                platform = _row_value(row, "neighbor_description", "system_description", "platform")
            out.append(
                {
                    "local_interface": local,
                    "remote_device_name": name,
                    "remote_ip": _ip_or_blank(
                        _row_value(row, "mgmt_address", "management_ip", "management_address", "interface_ip")
                    ),
                    "remote_interface": remote,
                    "protocol": protocol,
                    "remote_platform": platform[:200],
                    # As printed: CDP words ("Router Switch IGMP", "Host Phone"),
                    # LLDP letters ("B,R", "B,T"). The map tells end devices by them.
                    "remote_capabilities": _row_value(row, "capabilities")[:100],
                }
            )
        return out

    # ── SNMPv3 capability surface ──────────────────────────────────────────
    #
    # SNMPv3 provisioning happens in a single playbook
    # (``templates/playbooks/snmpv3_configurator.py``).  The playbook owns
    # the high-level flow (show existing → pin engine ID → push user
    # template → verify); each step's vendor-specific command comes from
    # the driver so the playbook itself can be vendor-neutral.

    def snmpv3_show_existing_command(self) -> str:
        """Return a show command that prints the device's current SNMP config.

        Used by the SNMPv3 playbook as the "before" snapshot so the
        operator can see what was already there.  Cisco platforms use
        ``show running-config | include snmp-server``; Junos would be
        ``show configuration snmp | display set``.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement snmpv3_show_existing_command()")

    def snmpv3_engine_id_show_command(self) -> str:
        """Return the show command that prints the local SNMP engine ID.

        Returns an empty string when the platform doesn't expose engine
        ID pinning as a config knob (NX-OS persists the engine ID by
        default, so pinning is unnecessary and ``snmp-server engineID
        local`` is not a valid command).
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement snmpv3_engine_id_show_command()")

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        """Return the config line that pins the SNMP engine ID.

        Cisco IOS / IOS-XE regenerate the engine ID when certain
        ``snmp-server`` lines are added or removed.  Because SNMPv3 keys
        are *localized* to the engine ID, regeneration silently
        invalidates every existing user - monitoring then breaks until
        the keys are re-cut.  Pinning the current ID before any change
        keeps the keys valid.

        Returns an empty string when the platform doesn't support
        pinning (see ``snmpv3_engine_id_show_command``).
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement snmpv3_engine_id_pin_command()")

    def snmpv3_verify_users_command(self) -> str:
        """Return the show command that lists configured SNMPv3 users.

        Used as the "after" verification step in the SNMPv3 playbook.
        ``show snmp user`` is the de-facto common command across IOS,
        IOS-XE, and NX-OS; Junos uses ``show snmp v3 user``.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement snmpv3_verify_users_command()")

    # ── Health-check / fingerprint capability surface ──────────────────────
    #
    # Inventory's "fetch serial" feature and the upgrade pre-stage health
    # check both need to read the device's chassis identity (serial,
    # model, software version).  Each platform spells these differently:
    # IOS / IOS-XE expose "System Serial Number" via ``show version``,
    # NX-OS calls the same field "Processor Board ID" in its ``show
    # version`` output, Junos uses ``show chassis hardware`` and prints
    # "Serial number" lines.  The driver owns both the command to run
    # and the parser that pulls the serial out so callers don't have to
    # branch on device_type.

    def show_version_command(self) -> str:
        """Return the full ``show version`` command for this platform.

        Used by the upgrade pre-stage code that needs the unfiltered
        version output to extract both software version and chassis
        model.  Most platforms accept ``show version`` verbatim; Junos
        would override with ``show version detail``.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement show_version_command()")

    def serial_number_show_command(self) -> str:
        """Return an include-filtered show command for the serial line only.

        The inventory fetch-serial UI fires this against many hosts in
        parallel; filtering at the device (rather than pulling the
        whole ``show version`` over SSH) keeps the round-trip small.
        IOS / IOS-XE use ``show version | include System Serial Number``;
        NX-OS uses ``show version | include "Processor Board"`` because
        the NX-OS chassis serial is printed as "Processor Board ID" not
        "System Serial Number".
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement serial_number_show_command()")

    def parse_serial_number(self, output: str) -> str | None:
        """Extract the chassis serial from ``show version`` output.

        Accepts either the full ``show version`` output or the
        filtered output from ``serial_number_show_command()`` - the
        parser scans line-by-line for the platform's serial label.
        Returns ``None`` when no serial line is found (the caller
        decides whether that is a 422 or a "try again later").
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_serial_number()")

    def show_inventory_command(self) -> str:
        """Return the show command that lists every hardware component with
        a serial (chassis, modules, power supplies, fans, transceivers).

        Only the Cisco platforms implement it (``CiscoShowInventory``):
        their ``show inventory`` prints NAME / DESCR / PID / VID / SN
        blocks, read by ``netcontrol.drivers.show_inventory``. The fetch
        serial action skips the component read for any other driver.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement show_inventory_command()")

    # ── Software upgrade capability surface ────────────────────────────────
    #
    # The upgrades route (``netcontrol/routes/upgrades.py``) historically
    # hard-coded Cisco IOS-XE "install mode" verbs: ``install add file``
    # to pre-stage, ``install activate prompt-level none`` to activate +
    # reload, ``install commit`` to make the new image permanent.  Junos
    # uses ``request system software add`` + ``request system reboot``
    # in a single phase (no separate add/activate split); NX-OS uses
    # ``install all nxos``; classic IOS uses ``copy tftp:`` + ``boot
    # system flash:`` + ``reload``.  These methods give the driver a
    # place to surface the right verb so the route doesn't have to
    # branch on device_type.  Routes that have only implemented the
    # IOS-XE flow can still call ``upgrade_install_add_command`` on a
    # Junos host and get a clear ``DriverCapabilityError`` instead of
    # silently shipping Cisco syntax to a Juniper SSH session.

    # A device type that may turn out to run another one's platform once it is
    # asked (classic IOS inventory entries often run IOS XE): the upgrade tool
    # treats it as that type until the device says otherwise.
    upgrade_as: str = ""
    # The software image platform this driver's upgrades take.
    image_platform: str = "iosxe"
    # Whether a stored image with the default platform is this platform's when
    # ``upgrade_claims_file`` says so: one uploaded before it claimed the name.
    upgrade_adopts_default_images: bool = False
    # Other platforms a stored image may carry that are this platform's in the
    # same way: ones whose driver claimed the name before this one did.
    upgrade_adopted_platforms: tuple[str, ...] = ()
    # The filesystem an image is copied to.
    image_filesystem: str = "flash:"
    # What ``upgrade_checksum_show_command`` computes (a ``hashlib`` name).
    image_checksum: str = "md5"

    # True where Prestage copies the image to the device as well as Transfer:
    # there is no install step, and the copy changes nothing that runs or boots.
    upgrade_prestage_copies: bool = False
    # True where ``upgrade_overwrite_refusal`` reads the boot settings, so it is
    # asked just before each copy, and only when a copy is needed.
    upgrade_overwrite_reads_boot: bool = False

    # Seconds a switch that may restart a second time by itself has to stay up
    # after its reload before it is checked; 0: the first answer is the end.
    upgrade_second_boot_wait: int = 0

    # False while a platform has upgrade methods but the campaign steps that
    # use them safely are not built: the upgrade tool then refuses it.
    upgrade_ready: bool = True

    def implements(self, method: str) -> bool:
        """Whether this driver has its own ``method``, so that a caller can
        branch on what the platform can do instead of on its name."""
        return getattr(type(self), method) is not getattr(Driver, method)

    def upgrade_has_discrete_prestage(self) -> bool:
        """Return True if the platform has a separate "stage image" step.

        IOS-XE install mode splits the workflow in two: ``install add
        file`` pre-stages the package, then a later ``install activate``
        flips to it and reloads.  The upgrade route runs both as
        distinct phases (``transfer`` ends with the install-add;
        ``activate`` runs after operator approval).

        Junos collapses the two into a single ``request system software
        add ... reboot`` operation - there is no "staged but not yet
        activated" state to land in - so the route must skip the
        prestage call and let the activate phase do both at once.

        Default is False so drivers that don't override (Junos, NX-OS,
        classic IOS) get the single-phase shape, which matches the
        majority of non-IOS-XE vendors.  IOS-XE returns True.
        """
        return False

    def upgrade_install_add_command(self, image_path: str) -> str:
        """Return the command that pre-stages a software image.

        ``image_path`` is the full device-side path (e.g.
        ``flash:cat9k_iosxe.17.09.04a.SPA.bin``).  IOS-XE: ``install
        add file <path>``.  Platforms that don't have a discrete
        pre-stage step (Junos performs add+activate as one operation)
        should raise ``DriverCapabilityError`` so the caller routes
        through ``upgrade_activate_commands`` instead.

        Callers should consult ``upgrade_has_discrete_prestage()`` and
        skip this call entirely when it returns False - otherwise the
        ``DriverCapabilityError`` raised here will surface as a "pre-
        stage not supported" error in the operator log, which is
        misleading for platforms that simply don't need pre-staging.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_install_add_command()")

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False) -> list[str]:
        """Return the command(s) that activate the staged image and reboot.

        Returns a list because some platforms need multiple steps
        (e.g. Junos: ``request system software add ... no-validate``
        then ``request system reboot``).  The final command in the
        list is expected to trigger the reload - the caller treats a
        dropped SSH session after the last command as success.

        ``issu=True`` requests an in-service upgrade (standby reloads
        first, switchover, then the old active reloads) so a dual-sup
        chassis or StackWise Virtual pair never fully leaves the
        network.  Callers must check ``upgrade_supports_issu()`` first;
        drivers that don't override this default ignore the flag, so
        passing it blindly would silently run a disruptive reload.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_activate_commands()")

    def upgrade_supports_issu(self) -> bool:
        """Return True if ``upgrade_activate_commands(issu=True)`` is meaningful.

        Default False.  IOS-XE install mode supports ``install activate
        issu`` on redundant platforms (Catalyst 9400/9600 dual-sup,
        9500 StackWise Virtual).  The route refuses an ISSU campaign
        on any driver that returns False rather than downgrading to a
        disruptive reload behind the operator's back.
        """
        return False

    def upgrade_supports_commit_hold(self) -> bool:
        """Return True if an activated release can wait for an operator's
        Commit (the campaign option Hold before commit).

        Default False.  IOS-XE install mode keeps the new release
        uncommitted, with its auto-abort timer, until ``install commit``.
        A platform that commits during the activate has nothing to hold.
        """
        return False

    def upgrade_install_state_show_commands(self) -> list[str]:
        """For a platform that needs more than one reply to tell the install
        state (IOS-XR); ``parse_install_state_replies`` reads them."""
        return []

    def parse_install_state_replies(self, outputs: dict[str, str]) -> dict:
        """``parse_install_state`` for the replies of
        ``upgrade_install_state_show_commands()``, by command."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_install_state_replies()")

    # Whether Prestage and Activate save the configuration first. False where
    # the running configuration is already the one a reload loads.
    upgrade_saves_config: bool = True

    # Seconds after the activate command in which the reload may still not
    # have started (the install runs on by itself); 0: the route's default.
    install_reload_window: int = 0

    # True where the install asks for a go-ahead before it starts, which
    # ``upgrade_activate_prompt`` then gives. Elsewhere that method only
    # tells a question apart, and nothing is ever typed.
    asks_before_install: bool = False

    def upgrade_self_commit(self, running: str | None, target: str | None, model: str | None = None) -> SelfCommit:
        """Whether going from ``running`` to ``target`` commits by itself, so
        that it cannot be held."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_self_commit()")

    def upgrade_release_warnings(
        self, running: str | None, target: str | None, filename: str, model: str | None = None
    ) -> list[str]:
        """What the operator must know before this install; nothing refused."""
        return []

    def upgrade_sign_in_problem(self, running: str | None, target: str | None, model: str | None = None) -> str:
        """Why this upgrade can leave nobody able to sign in, or ``""``. The
        campaign option ``accept_password_reset`` lifts it."""
        return ""

    def upgrade_reload_rollback_text(
        self, running: str | None, target: str | None, model: str | None = None, *, still_open: bool = False
    ) -> str:
        """What a reload of the router does before ``install commit``.
        ``still_open``: the router was read and the install is uncommitted,
        whatever ``upgrade_self_commit`` expected."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_reload_rollback_text()")

    def upgrade_running_label(self, output: str) -> str:
        """The label of the running image in the ``show version`` output, on a
        platform where one release comes with several; ``""`` when none is shown."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_running_label()")

    def upgrade_install_history_show_command(self) -> str:
        """The command whose reply the operator reads to see how the last
        install went, logged as it is after the reload; ``""`` for none."""
        return ""

    def upgrade_no_return_advice(self, running: str | None, target: str | None) -> str:
        """What to add when the device does not come back, or ``""``."""
        return ""

    def upgrade_storage_warning(self, outputs: dict[str, str]) -> str:
        """What the replies of ``upgrade_storage_commands()`` left unread on a
        platform that copies anyway, or ``""``."""
        return ""

    def upgrade_redundancy_show_command(self) -> str:
        """Return the command that reports supervisor/SVL redundancy state.

        IOS-XE: ``show redundancy``.  Used by the upgrade pre-flight
        health check (standby must be STANDBY HOT before an activate
        on a redundant chassis) and as a hard gate before an ISSU
        activate (which additionally requires SSO).  Platforms with no
        redundancy concept should leave this unimplemented - the route
        treats ``DriverCapabilityError`` as "standalone, skip check".
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_redundancy_show_command()")

    def parse_redundancy_state(self, output: str) -> dict:
        """Parse ``upgrade_redundancy_show_command()`` output.

        Returns a dict with at least:

        - ``redundant`` (bool): a peer supervisor / SVL member exists
        - ``standby_hot`` (bool): peer is fully synced (STANDBY HOT)
        - ``hardware_mode`` / ``operating_mode`` / ``peer_state``
          (str | None): raw fields for the operator log
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_redundancy_state()")

    def upgrade_boot_mode_show_command(self) -> str:
        """Return the command that reports the software boot mode.

        IOS-XE Catalyst 9k boots either in INSTALL mode (packages.conf
        + unpacked .pkg files - the only mode ``install add`` /
        ``install activate`` work in) or BUNDLE mode (boots the .bin
        directly; ``install add`` errors out).  The route runs this
        before the first install verb so a BUNDLE-mode chassis fails
        fast with a clear message instead of a cryptic CLI error.
        Platforms without the concept leave this unimplemented - the
        route treats ``DriverCapabilityError`` as "no gate".
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_mode_show_command()")

    def parse_boot_mode(self, output: str) -> str | None:
        """Parse ``upgrade_boot_mode_show_command()`` output.

        Returns ``"install"``, ``"bundle"``, or ``None`` when the mode
        can't be determined (the route only *blocks* on ``"bundle"``;
        unknown is logged as a warning and allowed through).
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_boot_mode()")

    def upgrade_transfer_window_show_command(self) -> str:
        """Return the command that reports the device's receive windows.

        An SCP push is flow-controlled by the receiver: throughput is
        capped at roughly window / round-trip time, so a small TCP or
        SSH window on the device makes an image copy over a
        high-latency path crawl no matter how fast the link is.  The
        route reads this before the copy and warns the operator - it
        never blocks and never changes device config.  Platforms
        without the knobs leave this unimplemented and the route treats
        ``DriverCapabilityError`` as "no check".
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_transfer_window_show_command()")

    def parse_transfer_window(self, output: str) -> dict:
        """Parse ``upgrade_transfer_window_show_command()`` output.

        Returns a dict with:

        - ``tcp_window`` (int | None): configured TCP receive window in
          bytes, ``None`` when the platform default is in effect
        - ``ssh_window`` (int | None): configured SSH receive window in
          bytes, ``None`` when unset
        - ``ssh_bulk_mode`` (bool): SSH bulk-transfer mode is enabled
        - ``problems`` (list[str]): one operator-facing phrase per
          setting that will throttle the copy (empty when none)
        - ``recommended`` (list[str]): config commands that fix them
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_transfer_window()")

    def upgrade_install_state_show_command(self) -> str:
        """Return the command that lists installed packages and their state.

        IOS-XE install mode: ``show install summary``, which marks each
        package Inactive, Activated & Uncommitted, Activated & Committed
        or Deactivated & Uncommitted and shows the auto-abort timer.  The
        route reads it before an activate, because an install left
        uncommitted by an earlier upgrade blocks the next one.  Default
        is an empty string: the platform has no such check and the route
        proceeds as before.
        """
        return ""

    def parse_install_state(self, output: str) -> dict:
        """Parse ``upgrade_install_state_show_command()`` output.

        Returns a dict with:

        - ``packages`` (list[dict]): ``{"type", "state", "version"}`` per
          distinct package line, state one of ``I``/``U``/``C``/``D``
        - ``committed`` / ``uncommitted`` / ``inactive`` /
          ``deactivated`` (list[str]): versions per state
        - ``auto_abort_timer`` (``"active"`` | ``"inactive"`` | None, or
          ``"none"`` on a platform that has no such timer)
        - ``rollback_in`` (``"HH:MM:SS"`` | None): time left on an
          active timer

        An empty dict means the output was not recognised; the route
        never blocks on that.  Default: always empty.
        """
        return {}

    def upgrade_install_log_show_command(self) -> str:
        """Return the command that shows the history of install operations.

        IOS-XE: ``show install log``.  Read only to explain a failed
        activate.  Default is an empty string (no such log).
        """
        return ""

    def parse_install_log(self, output: str) -> dict:
        """Summarise the last operation in ``upgrade_install_log_show_command()`` output.

        Returns ``{"operation": str, "result": "SUCCESS" | "FAILED" | None,
        "reasons": list[str]}`` for the last operation that started, or an
        empty dict when none is found.  Default: always empty.
        """
        return {}

    def upgrade_boot_vars_show_command(self) -> str:
        """Return the command that shows the boot variables of every supervisor.

        IOS-XE: ``show boot``.  The route reads it before work that ends in
        a reload: a BOOT variable naming a .bin (or nothing), manual boot
        or a config register that stops at ROMMON means the activated
        packages are never booted.  Platforms without the concept leave
        this unimplemented and the route skips the check.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_vars_show_command()")

    def parse_boot_vars(self, output: str) -> dict:
        """Parse ``upgrade_boot_vars_show_command()`` output.

        Returns ``{"entries": [...]}`` with one dict per supervisor or
        stack member: ``scope`` (``"active"``, ``"standby"``,
        ``"switch 1"``...), ``boot`` (first entry of the BOOT variable
        that applies at the next reload, ``""`` when empty),
        ``manual_boot`` (bool | None) and ``config_register`` (str |
        None, the value at the next reload).  An empty dict means the
        output was not recognised; the route never blocks on that.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_boot_vars()")

    def upgrade_module_show_command(self) -> str:
        """Return the command that lists the chassis modules or stack members.

        IOS-XE: ``show module``.  Read before an activate (as the baseline)
        and after the reload, so a line card or supervisor that does not
        come back, or comes back on another release, is caught before
        ``install commit``.  Platforms without it leave this unimplemented.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_module_show_command()")

    def parse_module_state(self, output: str) -> dict:
        """Parse ``upgrade_module_show_command()`` output.

        Returns ``{"modular": bool, "chassis_type": str | None,
        "modules": [...]}``; each module has ``chassis`` (int | None, the
        StackWise Virtual member), ``slot`` (int), ``model``,
        ``card_type``, ``sw`` (str | None), ``status`` (str | None when
        the format has no status column), ``supervisor`` (bool) and
        ``role`` (``"active"``, ``"standby"``, another lower-cased role,
        or None).  An empty dict means the output was not recognised.
        A driver with ``upgrade_running_version`` writes ``sw`` the same
        way, None when it is not a release: the target must equal it.
        An optional ``refusal`` says why the system is not upgraded at all.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_module_state()")

    def upgrade_environment_show_commands(self) -> list[str]:
        """Return the commands that report power supply and fan state."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_environment_show_commands()")

    def parse_environment_state(self, outputs: dict[str, str]) -> dict:
        """Parse the replies of ``upgrade_environment_show_commands()``.

        ``outputs`` maps each command to its reply.  Returns ``{"problems":
        [...]}``, one phrase per power supply or fan in a positively bad
        state.  Absent or unknown readings are not problems.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_environment_state()")

    def upgrade_standby_flash_filesystems(self) -> list[str]:
        """Return the standby supervisor's flash filesystems, in the order to try.

        IOS-XE ``install add`` copies the unpacked packages to the standby,
        so the route checks its free space too.  Platforms without a
        standby filesystem leave this unimplemented.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_standby_flash_filesystems()")

    def upgrade_commit_command(self) -> str:
        """Return the command that makes the new image permanent.

        Cisco IOS-XE install mode rolls back automatically on the
        next reload unless ``install commit`` runs after the activate
        completes.  NX-OS auto-commits.  Junos persists on commit.
        Platforms with no separate commit step should return an empty
        string so the caller can short-circuit.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_commit_command()")

    # ── Checks and answers of a platform that installs from the file ──
    #
    # NX-OS checks an image itself and asks before it reloads. A platform
    # that works that way implements these; its device text stays in the
    # driver. A method named ``*_problem`` returns the reason to stop, or
    # ``""``.

    def upgrade_claims_file(self, filename: str) -> bool:
        """Whether an uploaded file's name says it is this platform's, an
        image that cannot be installed included. The platform then judges it
        (``upgrade_image_problem``) and names its release."""
        return False

    def upgrade_image_model_pattern(self, filename: str) -> str:
        """The model pattern an image file name carries, or "" when the
        operator has to fill it in."""
        return ""

    def upgrade_image_version(self, filename: str) -> str | None:
        """The release an image file name carries, written as ``show version``
        writes it, or None when the name is not one of this platform's."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_image_version()")

    def upgrade_running_version(self, output: str) -> str | None:
        """The release in ``show_version_command()`` output, written as
        ``upgrade_image_version`` writes it, or None when it is not shown or
        the members of a stack run different ones. The two are compared for equality, never as text within text."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_running_version()")

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        """Why ``filename`` cannot be installed on ``model``, or ``""``. A
        model the driver does not know is not a problem."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_image_problem()")

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        """Why ``model`` may not go from ``running`` to ``target`` in one
        step, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_release_problem()")

    def upgrade_storage_commands(self, *, dual_supervisor: bool = False, members: int = 1) -> list[str]:
        """The commands whose replies hold the free space an install needs,
        on a chassis with two supervisors or a stack of ``members``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_storage_commands()")

    def upgrade_held_storage_problem(self, outputs: dict[str, str], needed_bytes: int) -> str:
        """``upgrade_storage_problem`` where the image is already there. A
        platform whose ``needed_bytes`` cannot say so overrides this."""
        return self.upgrade_storage_problem(outputs, needed_bytes)

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        """Why the replies of ``upgrade_storage_commands()`` do not show room
        for ``needed_bytes`` on every filesystem and member, or ``""``. A figure that
        cannot be read is a problem."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_storage_problem()")

    def parse_image_size(self, output: str, filename: str) -> int | None:
        """The size in bytes of ``filename`` in a ``dir`` reply, or None when
        the reply does not list it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_image_size()")

    def upgrade_path_show_command(self, image_path: str) -> str:
        """The command that says whether the running release can move to the
        image at ``image_path``. Its answer is logged by Prestage."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_path_show_command()")

    def parse_upgrade_path(self, output: str) -> str:
        """The answer in ``output``, or ``""`` when the command gave none."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_upgrade_path()")

    def upgrade_firmware_show_command(self) -> str:
        """The command that lists the hardware firmware and its state."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_firmware_show_command()")

    def parse_firmware_state(self, output: str) -> dict:
        """``{"not_current": [text, ...], "upgrading": [text, ...]}`` (the
        second is part of the first), or ``{}`` when not recognised."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_firmware_state()")

    def upgrade_transfer_show_command(self) -> str:
        """The command that shows whether the device accepts an SCP copy."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_transfer_show_command()")

    def parse_transfer_problem(self, output: str) -> str:
        """Why the device does not accept an SCP copy, with the command that
        changes it, or ``""``. Plexus never sends that command."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_transfer_problem()")

    def upgrade_checksum_show_command(self, image_path: str) -> str:
        """The command that computes the ``image_checksum`` of the image on
        the device."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_checksum_show_command()")

    def parse_checksum(self, output: str) -> str | None:
        """The lower-case checksum in ``upgrade_checksum_show_command()`` output,
        None when it shows none."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_checksum()")

    # ── A platform that keeps a configuration the old release can read ──

    def upgrade_config_files_show_command(self) -> str:
        """The command that lists the configuration files."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_config_files_show_command()")

    def upgrade_keep_config_command(self, output: str) -> str:
        """The command that copies the active one, from the reply of the
        listing. Raises ``DriverInputError`` when no copy can be made."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_keep_config_command()")

    # ── A platform that takes the image into one of two slots over its API ──

    def upgrade_model_show_command(self) -> str:
        """The command that names the model, where ``show version`` does not."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_model_show_command()")

    def upgrade_model(self, output: str) -> str | None:
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_model()")

    def upgrade_upload_image(
        self,
        host: str,
        username: str,
        password: str,
        image_path: str,
        file_path: str,
        *,
        verify: bool = True,
        progress: Callable[[str, int, int], None] | None = None,
        stop: threading.Event | None = None,
        session=None,
    ) -> None:
        """Send the local ``file_path`` to the device over its API, to
        ``image_path``. ``session`` is the open command session, for a copy
        that checks the device against it. Raises ``ImageUploadError``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_upload_image()")

    def upgrade_booted_slot(self, version_output: str) -> str:
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_booted_slot()")

    def upgrade_target_slot(self, version_output: str) -> str:
        """The slot the device is not booted from, "" when that is unknown."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_target_slot()")

    def upgrade_series_problem(self, filename: str, version_output: str, system_output: str = "") -> str:
        """Why the image is not shown to be for this device, or ""."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_series_problem()")

    def upgrade_slot_show_commands(self) -> list[str]:
        """What ``upgrade_slot_problem`` reads, in its argument order."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_slot_show_commands()")

    def upgrade_slot_problem(
        self,
        image_path: str,
        images_output: str,
        verify_output: str,
        sha256: str,
        *,
        skip_checksum: bool = False,
    ) -> str:
        """Why the slot of ``image_path`` does not hold the image, or "".
        A driver with this boots one of two slots: Activate boots the other
        one, and the methods below go with it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_slot_problem()")

    def upgrade_slot_release(self, image_path: str, images_output: str) -> str:
        """The release in the slot of ``image_path``, "" when none is shown."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_slot_release()")

    def upgrade_stack_problem(self, outputs: dict[str, str], *, before_reload: bool) -> str:
        """Why the stack is not whole, or ""; ``before_reload``: also why it
        must not be reloaded. ``outputs`` are the replies of the ``stack``
        commands of a state capture."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_stack_problem()")

    def upgrade_pair_refusal(self, output: str) -> str:
        """Why a device that answers ``show vsx status`` with ``output`` is
        not upgraded, or ""."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_pair_refusal()")

    def upgrade_unsafe_updates(self, output: str) -> list[str]:
        """The lines of ``upgrade_impact_show_command()`` that name a part
        which cannot recover from an update that is cut off."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_unsafe_updates()")

    def upgrade_allow_unsafe_command(self) -> str:
        """The configuration command that lets the next reload update them."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_allow_unsafe_command()")

    def upgrade_resources_show_command(self) -> str:
        """The command that shows CPU and memory use."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_resources_show_command()")

    def parse_resources(self, output: str) -> dict[str, float | None]:
        """``{"cpu_pct", "memory_pct"}`` in use, None for one not shown."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_resources()")

    # Where the SCP copy goes when the library needs another spelling than the
    # device's own, one it reads from a shell on the device ("": the destination).
    transfer_filesystem: str = ""

    def upgrade_boot_image_missing(self, state: dict, listing: str) -> str:
        """Why the image the boot settings name (``parse_boot_vars``) is not in
        ``listing`` (the reply of the storage command), or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_image_missing()")

    def upgrade_advisory_show_commands(self) -> list[str]:
        """Commands whose answers Prestage and Transfer report as warnings."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_advisory_show_commands()")

    def parse_upgrade_advisories(self, outputs: dict[str, str]) -> list[str]:
        """The warnings in the replies of ``upgrade_advisory_show_commands()``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_upgrade_advisories()")

    def upgrade_session_show_command(self) -> str:
        """The command that lists open configuration sessions."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_session_show_command()")

    def parse_session_problem(self, output: str) -> str:
        """Why the reply does not show that no session is open, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_session_problem()")

    def parse_save_problem(self, output: str) -> str:
        """Why the reply of ``save_config_commands()`` does not show the
        configuration was saved, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_save_problem()")

    def upgrade_compatibility_show_command(self, image_path: str) -> str:
        """The command that lists configuration the image does not support."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_compatibility_show_command()")

    def parse_compatibility_problem(self, output: str) -> str:
        """What the image does not support, in the device's words, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_compatibility_problem()")

    def upgrade_impact_show_command(self, image_path: str, *, issu: bool = False) -> str:
        """The command that says what an install would do, changing nothing."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_impact_show_command()")

    def parse_upgrade_impact(self, output: str) -> dict:
        """``{"modules": [{"module", "bootable", "impact", "install_type",
        "reason"}], "unread": [...]}`` from the last compatibility table;
        ``unread`` holds the lines of it that could not be read."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_upgrade_impact()")

    def upgrade_impact_problem(self, output: str, *, issu: bool = False) -> str:
        """Why the reply does not allow the install, or ``""``. With ``issu``
        every module must be upgraded without disruption."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_impact_problem()")

    def upgrade_issu_show_commands(self) -> list[str]:
        """What is read before an in-service upgrade, to show the operator."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_issu_show_commands()")

    def parse_issu_problems(self, outputs: dict[str, str]) -> list[str]:
        """What in the replies of ``upgrade_issu_show_commands()`` rules an
        in-service upgrade out. A reply that decides and cannot be read is a
        problem too."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_issu_problems()")

    def upgrade_activate_prompt(self, output: str, *, issu: bool = False) -> UpgradeAnswer | None:
        """What to answer the question that ends ``output``, everything read
        since the activate command was sent. None while none is waiting. Ask
        once the output has stopped: a line still being printed can look
        like a question."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_activate_prompt()")

    def upgrade_activate_failure(self, output: str) -> str:
        """The line of an activate's output that says it failed, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_activate_failure()")

    def upgrade_install_status_show_command(self) -> str:
        """The command that shows a running install, or how the last one
        ended. It is read after a reload or a restart of Plexus."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_install_status_show_command()")

    def parse_install_status(self, output: str) -> str:
        """``"running"``, ``"success"``, ``"failed"`` or ``""`` when the reply
        says none of them."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_install_status()")

    def upgrade_reload_still_needed(self, target: str | None, *, skip_epld: bool = False) -> str:
        """After an in-service upgrade to ``target``: why the device still
        needs a reload, or ``""``."""
        return ""

    def upgrade_unsettled_advice(self, running_version: str, timer: str) -> str:
        """What to tell the operator of a device that runs the new release
        but did not come back healthy. ``timer`` is the state of its
        auto-abort timer."""
        return (
            f"install commit was NOT sent ({timer}). Check the chassis, then either run 'install commit' "
            f"on the switch to keep {running_version}, or run 'install abort' (or let an active auto-abort "
            "timer expire) to roll back to the previous release."
        )

    # ── Pairs: two devices that carry each other's traffic (NX-OS vPC) ──

    def upgrade_pair_show_commands(self) -> list[str]:
        """The commands that show whether the device is one of a pair, which
        role it has and how the pair is. Only a platform whose pairs are
        upgraded one device at a time implements this."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_pair_show_commands()")

    def parse_pair_state(self, outputs: dict[str, str]) -> dict:
        """Parse the replies of ``upgrade_pair_show_commands()``.

        ``on``: whether the device is set up for a pair (None: not
        readable). ``group``: the text both peers show for their pair, empty
        when not readable. ``local`` and ``peer``: what tells the two apart,
        empty when not shown; another pair may show the same ``group``.
        ``primary``: whether it is upgraded first (None: not readable).
        ``problems``: what keeps the pair from being healthy. ``up``: the
        names of the shared links that are up on this device.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_pair_state()")

    # ── EPLD (the separate step after the release is verified) ──

    # ``upgrade_images.platform`` of a file that holds EPLDs only.
    epld_image_platform: str = ""

    def upgrade_epld_image_version(self, filename: str) -> str | None:
        """The release of a file that holds EPLDs only, None for any other
        file."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_image_version()")

    def upgrade_image_holds_epld(self, filename: str) -> bool:
        """Whether the software image ``filename`` holds the EPLDs too, so
        that the EPLD step installs from it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_image_holds_epld()")

    def upgrade_epld_checksum_show_command(self, file_path: str) -> str:
        """``upgrade_checksum_show_command`` for a file EPLDs are installed
        from."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_checksum_show_command()")

    def upgrade_epld_impact_show_command(self, file_path: str) -> str:
        """The command that says which EPLDs ``file_path`` would upgrade."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_impact_show_command()")

    def upgrade_epld_command(self, file_path: str) -> str:
        """The command that upgrades the EPLDs and reloads the device."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_command()")

    def parse_epld_impact(self, output: str) -> dict:
        """``{"modules": [{"module", "type", "upgradable", "impact",
        "reason"}], "versions": [{"module", "type", "epld", "running", "new",
        "required"}], "unread": [...]}`` from the last pair of tables."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_epld_impact()")

    def upgrade_epld_problem(self, output: str) -> str:
        """Why the EPLDs in these tables must not be upgraded, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_problem()")

    def upgrade_epld_prompt(self, output: str) -> UpgradeAnswer | None:
        """What to answer the question that ends the EPLD command's output.
        None while none is waiting."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_prompt()")

    def parse_epld_result_problem(self, output: str) -> str:
        """Which modules the EPLD command's output does not show as done, or
        ``""``, also when the session closed before it showed any result: the
        versions read afterwards decide."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_epld_result_problem()")

    def upgrade_epld_version_show_command(self, module: int) -> str:
        """The command that shows the EPLD versions of one module."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_epld_version_show_command()")

    def parse_epld_versions(self, output: str) -> dict[str, str]:
        """EPLD name -> running version of one module."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_epld_versions()")

    # ── Checks of a platform that installs from the package file ──
    #
    # A platform whose install command checks, installs and reloads in one
    # go (Junos) implements these too. ``upgrade_refusal_commands`` marks it:
    # the upgrade route then takes the package checks, not the ones above.
    # ``members`` is the number of stack (Virtual Chassis) members.

    def upgrade_unvalidated_reason(self, running: str | None, target: str | None, model: str | None = None) -> str:
        """Why the device cannot check its configuration against ``target``,
        a warning for the operator, or ``""`` when it can. With a reason,
        ``upgrade_validate_command`` is not sent."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_unvalidated_reason()")

    def upgrade_refusal_commands(self) -> list[str]:
        """The commands whose replies ``upgrade_refusals()`` reads."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_refusal_commands()")

    def upgrade_refusals(self, outputs: dict[str, str], config: str) -> list[str]:
        """Why this device may not be upgraded, whatever the campaign's
        options: ``outputs`` are the replies of ``upgrade_refusal_commands()``,
        ``config`` that of ``capture_running_config_command()``. What cannot
        be read is a reason too."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_refusals()")

    def upgrade_member_count(self, outputs: dict[str, str]) -> int:
        """The stack members in the replies of ``upgrade_refusal_commands()``;
        1 for a device that is not stacked."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_member_count()")

    def upgrade_members_commands(self, *, members: int = 1) -> list[str]:
        """The commands whose replies ``upgrade_members_problem()`` reads."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_members_commands()")

    def upgrade_members_problem(self, outputs: dict[str, str], target: str, *, members: int = 1) -> str:
        """Why the replies of ``upgrade_members_commands()`` do not show all
        ``members`` present and running ``target``, or ``""``. What cannot
        be read is a problem."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_members_problem()")

    def upgrade_storage_needed(self, image_size: int, *, on_device: bool = False) -> int:
        """The free bytes an image of ``image_size`` needs; less when the
        file is already ``on_device``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_storage_needed()")

    def upgrade_default_dest_path(self) -> str:
        """The folder on the device an image is copied to; put before the
        file name, it is the ``image_path`` of the methods here."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_default_dest_path()")

    def upgrade_dest_path_problem(self, dest_path: str) -> str:
        """Why an image may not be copied to ``dest_path``, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_dest_path_problem()")

    def upgrade_validate_command(self, image_path: str) -> str:
        """The command that checks the configuration against the image,
        installing nothing."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_validate_command()")

    def parse_validate_problem(self, output: str) -> str:
        """What ``upgrade_validate_command()`` found wrong, in the device's
        words, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_validate_problem()")

    def upgrade_cleanup_preview_command(self) -> str:
        """The command that lists what ``upgrade_cleanup_command()`` would delete."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cleanup_preview_command()")

    def upgrade_cleanup_command(self) -> str:
        """The command that frees storage by deleting files, without asking.
        Sent only when ``upgrade_cleanup_problem()`` finds nothing."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cleanup_command()")

    def parse_cleanup_preview(self, output: str) -> list[str] | None:
        """The paths the preview lists, or None when it cannot be read whole."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_cleanup_preview()")

    def upgrade_cleanup_problem(self, output: str, image_path: str, running: str | None) -> str:
        """Why the cleanup must be skipped, from the preview's ``output``, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cleanup_problem()")

    def upgrade_alternate_copy_command(self, model: str, *, members: int = 1) -> str:
        """The command that copies the running release to the alternate
        partition, as a fallback. Raises for a model without one."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_alternate_copy_command()")

    def upgrade_alternate_copy_show_command(self) -> str:
        """The command that shows what the partitions hold."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_alternate_copy_show_command()")

    def parse_alternate_copy_problem(self, output: str) -> str:
        """Why the reply of either command above is a failure, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_alternate_copy_problem()")

    def upgrade_activate_commands_from(
        self, image_path: str, *, running: str | None, model: str | None, issu: bool = False
    ) -> list[str]:
        """``upgrade_activate_commands()`` for a device whose running release
        and model are known, on a platform where they change the command.
        Raises ``DriverInputError`` for a move that is refused."""
        return self.upgrade_activate_commands(image_path, issu=issu)

    def upgrade_reboot_wait(self, *, members: int = 1) -> int:
        """Seconds to wait for SSH to answer after the activate, by default."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_reboot_wait()")

    def upgrade_rollback_advice(
        self, model: str | None, running: str | None, *, members: int = 1, alternate_copied: bool = False
    ) -> list[str]:
        """The steps that return to the previous release by hand, for the
        operator of a failed device. Plexus sends none of them."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_rollback_advice()")

    # ── Devices with two named image slots ──

    def upgrade_transfer_method(self, model: str) -> str:
        """ "scp" when Plexus pushes the image to the model, "tftp" when the
        device pulls it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_transfer_method()")

    def upgrade_scp_server_commands(self, *, enable: bool) -> list[str]:
        """The lines that turn the device's SCP server on or off."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_scp_server_commands()")

    def upgrade_pull_copy_command(self, server_url: str, image_name: str, slot: str) -> str:
        """The command that makes the device fetch the image into ``slot``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_pull_copy_command()")

    def upgrade_pull_copy_prompt(self, output: str) -> UpgradeAnswer | None:
        """What to answer the question the copy asks. None while none is waiting."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_pull_copy_prompt()")

    def parse_pull_copy_problem(self, output: str) -> str:
        """Why the copy's output does not show success, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_pull_copy_problem()")

    def upgrade_image_verify_command(self, slot: str, model: str) -> str:
        """The command that has the device check the image in ``slot``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_image_verify_command()")

    def parse_image_verify_problem(self, output: str) -> str:
        """Why the check's reply does not report success, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_image_verify_problem()")

    def upgrade_bootcode_command(self) -> str:
        """The command that updates the boot code to match the selected image."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_bootcode_command()")

    def parse_bootcode_problem(self, output: str) -> str:
        """Why the boot code update's output does not show success, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_bootcode_problem()")

    def upgrade_backup_slot(self, state: dict) -> str:
        """The image slot an upgrade may write, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_backup_slot()")

    def upgrade_unit_slot_problem(self, state: dict, slot: str, target: str) -> str:
        """Why ``slot`` does not hold ``target`` on every unit, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_unit_slot_problem()")

    # ── Upgrades that boot an image file (no install step) ──
    #
    # A platform whose new release is one file on flash, chosen by the boot
    # variable (classic IOS), implements all of these.  The route asks
    # ``read_upgrade_state`` first and treats ``DriverCapabilityError`` as "not
    # such a platform"; the state it returns is the driver's own type and is
    # only handed back to the driver, save for the fields the route logs.

    def read_upgrade_state(self, send: Callable[[str], str]) -> Any:
        """What the device reports before an upgrade step.  ``send`` runs one
        show command and returns its reply."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement read_upgrade_state()")

    def upgrade_on_target(self, image_name: str, state: Any) -> bool:
        """Whether the device already runs the image's release."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_on_target()")

    def upgrade_file_type_refusal(self, image_name: str, state: Any) -> str:
        """Why the device cannot take this type of image file, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_file_type_refusal()")

    def upgrade_overwrite_refusal(self, path: str, state: Any) -> str:
        """Why no file may be copied to ``path`` (the running image is never
        overwritten), or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_overwrite_refusal()")

    def upgrade_refused_session_problem(self, error: str) -> str:
        """What a failed sign-in's ``error`` means for an upgrade, or ``""``
        when the error itself is all there is to say."""
        return ""

    def upgrade_storage_show_command(self, dest_path: str) -> str:
        """The command that shows the free space of a filesystem."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_storage_show_command()")

    def upgrade_storage_plan(
        self, image_name: str, image_size: int, *, image_on_flash: bool = False, stack_members: list[str] | None = None
    ) -> dict[str, int]:
        """Free bytes needed per filesystem; ``""`` is the campaign's destination."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_storage_plan()")

    def upgrade_storage_refusal(self, filesystem: str, output: str, needed: int) -> str:
        """Why the ``upgrade_storage_show_command`` reply has no room, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_storage_refusal()")

    def upgrade_file_show_command(self, path: str) -> str:
        """The command that lists one file on the device."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_file_show_command()")

    def parse_file_size(self, path: str, output: str) -> int | None:
        """The file's size in the ``upgrade_file_show_command`` reply, None when not listed."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_file_size()")

    def upgrade_md5_command(self, path: str) -> str:
        """The command that hashes a file on the device."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_md5_command()")

    def parse_md5(self, output: str) -> str:
        """The hash in the ``upgrade_md5_command`` reply, ``""`` when there is none."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_md5()")

    def upgrade_image_file_refusals(
        self,
        image_name: str,
        state: Any,
        *,
        previous_on_flash: bool,
        running_config: str = "",
        issu: bool = False,
    ) -> list[str]:
        """Why the image must not be activated, ``[]`` when nothing stands against it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_image_file_refusals()")

    def upgrade_member_files(self, path: str, state: Any) -> list[str]:
        """``path`` as each stack member holds it (``path`` itself off a stack);
        ``[]`` when it is not a file on flash."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_member_files()")

    def upgrade_boot_files(self, state: Any) -> list[str]:
        """The file each member boots next; ``[]`` when one is not a file on flash."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_files()")

    def upgrade_boot_commands(self, image_path: str, *, previous_image: str, router: bool, stacked: bool) -> list[str]:
        """Make the next reload boot the image, saved but not reloaded."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_commands()")

    def upgrade_restore_boot_commands(
        self, previous_image: str, previous_boot: str = "", *, router: bool, stacked: bool
    ) -> list[str]:
        """Put the recorded boot variable back."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_restore_boot_commands()")

    def upgrade_boot_restored(self, state: Any, previous_image: str, previous_boot: str) -> bool:
        """Whether the boot variable is the recorded one on every member."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_restored()")

    def upgrade_boot_problem(self, image_path: str, state: Any) -> str:
        """Why the boot variable would not boot the image on every member, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_problem()")

    def upgrade_run_problem(self, image_path: str, state: Any) -> str:
        """Why the device does not run the image, by release and file, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_run_problem()")

    def upgrade_record_holds(self, previous_image: str, state: Any) -> bool:
        """Whether the device still runs the image recorded as its way back."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_record_holds()")

    def upgrade_resume_step(
        self, image_path: str, state: Any, *, previous_image: str, previous_boot: str, boot_files_present: bool
    ) -> str:
        """What an Activate does next: ``compare``, ``start``, ``reload`` or ``restore``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_resume_step()")

    def upgrade_release_matches(self, running: str | None, target: str | None) -> bool:
        """Whether ``running`` is the release ``target``, both whole."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_release_matches()")

    # A platform whose Activate names the image in its boot settings, reads
    # them back, saves and reloads (EOS) has ``upgrade_boot_image_commands``.
    # ``state`` below is what ``parse_boot_vars`` made of those settings.

    # Whether ``upgrade_reload_command`` asks for a confirmation first.
    upgrade_reload_confirms: bool = True

    def upgrade_reload_blockers(self, outputs: dict[str, str], *, model: str | None = None) -> list[str]:
        """Why the device must not be reloaded, from the replies of
        ``upgrade_advisory_show_commands()``. ``model``: for a platform where
        what a reply means depends on it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_reload_blockers()")

    def upgrade_after_reload_problem(self, outputs: dict[str, str]) -> str:
        """What of the same replies is not back after the reload, or ``""``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_after_reload_problem()")

    def upgrade_named_boot_image(self, state: dict | None) -> str:
        """The path of the image the boot settings name, ``""`` when they were
        not read. Raises ``DriverInputError`` for one that cannot be put back."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_named_boot_image()")

    def upgrade_boot_image_commands(self, image_path: str, *, dual_supervisor: bool = False) -> BootImageCommands:
        """Point the next boot at the image, neither saved nor reloaded."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_boot_image_commands()")

    def upgrade_reload_commands(self, *, dual_supervisor: bool = False) -> list[str]:
        """The command(s) that restart the device after
        ``upgrade_boot_image_commands``."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_reload_commands()")

    def upgrade_reload_command(self) -> str:
        """The command that restarts the device."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_reload_command()")

    def upgrade_reload_reply(self, output: str) -> str | None:
        """What to answer the reload's prompt; None for one that is not recognised."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_reload_reply()")

    def upgrade_rollback_steps(self, previous_image: str, *, router: bool, stacked: bool) -> list[str]:
        """The rollback an operator types; Plexus does not run it."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_rollback_steps()")

    # ── Supervisor CPLD (the upgrade campaign's "Firmware (CPLD)" phase) ──
    #
    # A platform whose release does not bring the supervisor's
    # field-programmable hardware up to date on its own, and documents a
    # manual command for it, implements these. The route treats
    # ``DriverCapabilityError`` from ``upgrade_cpld_show_command`` as "not
    # applicable" and skips the device.

    def upgrade_cpld_show_command(self) -> str:
        """Return the command that lists the current CPLD version per slot."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cpld_show_command()")

    def parse_cpld_state(self, output: str) -> dict:
        """Parse ``upgrade_cpld_show_command()`` output.

        Returns ``{"chassis_type": str | None, "svl": bool, "slots":
        [...]}``; each slot has ``switch`` (int | None, the StackWise
        Virtual member), ``slot`` (int), ``type`` (str | None),
        ``supervisor`` (bool), ``cpld`` (str) and ``firmware`` (str |
        None). Only slots that report a CPLD version are listed. An empty
        dict means the output was not recognised.
        """
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_cpld_state()")

    def upgrade_cpld_required_version(self, supervisor_model: str, release: str) -> str | None:
        """The CPLD version the vendor documents for ``supervisor_model`` on
        ``release``, or None when the vendor's table does not list the pair
        (the route then refuses rather than guess)."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cpld_required_version()")

    def upgrade_cpld_config_commands(self, enable: bool) -> list[str]:
        """Configuration lines the CPLD upgrade command needs (``enable``)
        or that undo them afterwards (``enable=False``)."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cpld_config_commands()")

    def upgrade_cpld_config_show_command(self) -> str:
        """Return the command that shows whether the configuration lines of
        ``upgrade_cpld_config_commands(True)`` are already present."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cpld_config_show_command()")

    def parse_cpld_config_enabled(self, output: str) -> bool | None:
        """Whether ``upgrade_cpld_config_show_command()`` output shows the
        lines present; None when the reply is an error or not recognised."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement parse_cpld_config_enabled()")

    def upgrade_cpld_command(self, target: str) -> str:
        """Return the exec command that upgrades the CPLD of the ``standby``
        or ``active`` supervisor from the running release."""
        raise DriverCapabilityError(f"{type(self).__name__} does not implement upgrade_cpld_command()")


class CiscoStyleTables:
    """Mixin: the ``parse_*`` methods of the VLAN, port and neighbor tables
    for a platform whose ntc-templates follow the Cisco layout (IOS,
    IOS-XE, NX-OS, EOS). The driver still names its own show commands."""

    def parse_vlans(self, rows: list[dict]) -> list[dict]:
        return Driver._parse_cisco_style_vlan_rows(rows)

    def parse_config_vlans(self, config_text: str) -> list[dict]:
        return Driver._parse_cisco_style_config_vlans(config_text)

    def parse_interfaces(self, status_rows: list[dict], switchport_rows: list[dict]) -> list[dict]:
        return Driver._parse_cisco_style_interface_rows(status_rows, switchport_rows)

    def parse_neighbors(self, protocol: str, rows: list[dict]) -> list[dict]:
        return Driver._parse_neighbor_rows(protocol, rows)


class CiscoShowInventory:
    """Mixin: ``show inventory`` (IOS, IOS XE, NX-OS, IOS XR, ASA, FTD),
    whose NAME / DESCR / PID / VID / SN blocks one parser reads
    (``netcontrol.drivers.show_inventory.parse_show_inventory``)."""

    def show_inventory_command(self) -> str:
        return "show inventory"


class GenericDriver(Driver):
    """Fallback used when no driver is registered for a device_type.

    All capability methods raise ``DriverCapabilityError`` so an
    unknown vendor never silently falls through to a Cisco code path -
    the operator gets a clear "no driver for foo_os" error instead.
    """

    vendor = "unknown"
    display_name = "Unknown"


_REGISTRY: dict[str, type[Driver]] = {}


def register_driver(cls: type[Driver]) -> type[Driver]:
    """Class decorator that registers ``cls`` for each of its device_types.

    Re-registering an existing device_type is a programming error and
    raises ``ValueError`` - silently shadowing a driver would make
    "which driver am I getting?" depend on import order.
    """
    if not cls.device_types:
        raise ValueError(f"{cls.__name__} must declare a non-empty device_types tuple before it can be registered.")
    for dt in cls.device_types:
        existing = _REGISTRY.get(dt)
        if existing is not None and existing is not cls:
            raise ValueError(
                f"device_type {dt!r} already registered to {existing.__name__}; cannot re-register to {cls.__name__}"
            )
        _REGISTRY[dt] = cls
    return cls


def get_driver(device_type: str | None) -> Driver:
    """Return a driver instance for ``device_type``, or ``GenericDriver``.

    ``None`` and unknown strings both yield the generic driver - callers
    that care about the distinction should check ``isinstance(drv,
    GenericDriver)`` or inspect ``drv.vendor``.
    """
    if not device_type:
        return GenericDriver()
    cls = _REGISTRY.get(device_type, GenericDriver)
    return cls()


def supports_config_capture(device_type: str | None) -> bool:
    """Whether Config Backups can read the running configuration of a
    ``device_type``: its driver names the command
    (``capture_running_config_command``). Firewalls whose configuration
    lives in their manager (FTD under an FMC, PAN-OS under Panorama,
    FortiOS) and types with no driver say no."""
    try:
        get_driver(device_type).capture_running_config_command()
    except DriverCapabilityError:
        return False
    return True


def supports_cli(device_type: str | None) -> bool:
    """Whether an SSH session can be opened to a ``device_type``: not to a
    host that is only pinged, nor to a platform with no command line (its
    driver says ``cli = False``). A type without a driver says yes, as it
    is sent the Cisco IOS commands."""
    return str(device_type or "") != "icmp_only" and get_driver(device_type).cli


def session_platform(device_type: str) -> str:
    """The Netmiko platform a session to a ``device_type`` is opened as
    (see ``Driver.session_type``)."""
    return get_driver(device_type).session_type or device_type


# The platform an uploaded software image is recorded with when nothing about
# the file names another one.
DEFAULT_IMAGE_PLATFORM = "iosxe"


def _upgrade_driver(device_type: str | None) -> Driver:
    """The driver an upgrade of ``device_type`` runs with: its own, or the one
    named by ``upgrade_as`` when the device may report that platform."""
    driver = get_driver(device_type)
    return get_driver(driver.upgrade_as) if driver.upgrade_as else driver


def upgrade_steps(device_type: str | None) -> frozenset[str]:
    """The upgrade campaign steps a ``device_type`` supports, read from the
    ``upgrade_*`` methods of its driver: ``prestage``, ``transfer``,
    ``activate``, ``verify``, ``commit``, ``rollback``, ``issu`` and
    ``epld``.

    A driver that cannot activate an image supports none of them. ``commit``
    needs a commit command of its own, ``rollback`` a release that stays
    uncommitted until then (``upgrade_supports_commit_hold``).
    """
    driver = _upgrade_driver(device_type)
    if not driver.upgrade_ready or type(driver).upgrade_activate_commands is Driver.upgrade_activate_commands:
        return frozenset()
    steps = {"prestage", "transfer", "activate", "verify"}
    if type(driver).upgrade_commit_command is not Driver.upgrade_commit_command and driver.upgrade_commit_command():
        steps.add("commit")
    if driver.upgrade_supports_commit_hold():
        steps.add("rollback")
    if driver.upgrade_supports_issu():
        steps.add("issu")
    if driver.implements("upgrade_epld_command"):
        steps.add("epld")
    return frozenset(steps)


def upgrade_refusal(device_type: str | None) -> str:
    """Why a ``device_type`` cannot be upgraded, or ``""`` when it can."""
    if upgrade_steps(device_type):
        return ""
    driver = _upgrade_driver(device_type)
    name = type(driver).__name__
    if not driver.upgrade_ready:
        return f"Upgrades are not available on this platform yet: {driver.display_name}"
    return f"Activate not supported on this platform: {name} does not implement upgrade_activate_commands()"


def upgrade_image_platform(device_type: str | None) -> str:
    """The software image platform a ``device_type`` takes."""
    return _upgrade_driver(device_type).image_platform


def image_fits_device(image_platform: str | None, device_type: str | None) -> bool:
    """Whether an image recorded as ``image_platform`` is for a ``device_type``."""
    return (image_platform or DEFAULT_IMAGE_PLATFORM) == upgrade_image_platform(device_type)


def image_file_driver(filename: str) -> Driver | None:
    """The driver whose platform an uploaded file belongs to by its name
    (``Driver.upgrade_claims_file``), or None when no platform claims it."""
    drivers = (cls() for cls in dict.fromkeys(_REGISTRY.values()))
    return next((driver for driver in drivers if driver.upgrade_claims_file(filename)), None)


def registered_device_types() -> tuple[str, ...]:
    """Sorted tuple of every device_type that currently has a driver.

    Useful for surfacing supported platforms in the UI or for
    diagnostics endpoints.
    """
    return tuple(sorted(_REGISTRY.keys()))
