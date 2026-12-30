"""Arista EOS driver - second non-Cisco vendor after Juniper Junos.

Arista's CLI is deliberately Cisco-IOS-flavoured (Arista marketed early
on around "looks like IOS, runs like Linux") so syntactically most of
the show / config commands are within one or two tokens of IOS-XE.  The
differences that motivate a dedicated driver instead of reusing
``CiscoXEDriver``:

  - NetFlow on EOS uses ``flow tracking hardware`` / ``flow tracking
    sampled`` rather than Cisco's Flexible NetFlow ``flow record`` +
    ``flow exporter`` + ``flow monitor`` triad.  The tracker is the
    closest analogue but the syntax is its own thing - feeding Cisco
    Flexible NetFlow lines at EOS would parse-error on the first ``flow
    record`` line.
  - EOS chassis serial line in ``show version`` is labelled
    ``Serial number:`` (lowercase ``n``, with a colon and space), not
    ``System Serial Number  :`` like IOS / IOS-XE.  The IOS include
    filter would return zero rows on EOS and the IOS parser would
    never find a serial.
  - Upgrade is single-phase: boot-config names the new image, then a
    reload boots it.  There is no commit step.
  - ``copy running-config startup-config`` is the canonical save -
    ``write memory`` also works on EOS but the explicit copy form is
    what Arista's documentation calls out and what NX-OS uses too, so
    using it here keeps the save surface consistent across the two
    datacenter drivers.
"""

from __future__ import annotations

import re

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    BootImageCommands,
    CiscoStyleTables,
    Driver,
    DriverCapabilityError,
    DriverInputError,
    NetflowConfig,
    RouteTableCommands,
    flash_free_bytes,
    register_driver,
)
from netcontrol.drivers.show_version import parse_show_version

FLASH = "flash:"
_MB = 1024**2
# Room the vendor asks for beside the image copies, for diagnostic information.
_DIAGNOSTIC_SPACE = 240 * _MB
_RELEASE = r"\d+\.\d+\.\d+(?:\.\d+)?[A-Z]?"
# The standard, 64-bit, small-storage and virtual lab images.
_IMAGE_NAME = re.compile(rf"(?:EOS|EOS64|EOS-2GB|vEOS-lab|vEOS64-lab)-({_RELEASE})\.swi", re.IGNORECASE)
_SWI_LISTED = re.compile(r"^\s*-[rwx-]+\s.*?\s([\w.-]+\.swi)\s*$", re.MULTILINE | re.IGNORECASE)
_BOOT_IMAGE = re.compile(r"^[ \t]*Software image:[ \t]*(\S+)[ \t]*\r?$", re.MULTILINE)
# A file name safe to put in a command: a running image can have been renamed.
_SAFE_SWI = re.compile(r"[A-Za-z0-9][\w.-]*\.swi", re.IGNORECASE | re.ASCII)
_SHA512 = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{128}(?![0-9A-Za-z])")
_RELOAD_CONFIRM = re.compile(r"Proceed with reload\?\s*\[confirm\]\s*$")
_CPU_IDLE = re.compile(r"^%?Cpu\(s\):.*?([\d.]+)[ %]*id\b", re.MULTILINE)
_MEMORY_TOTAL = re.compile(r"^[KMG]iB Mem\s*:\s*([\d.]+)\+?\s*total", re.MULTILINE)
_MEMORY_AVAILABLE = re.compile(r"([\d.]+)\+?\s*avail Mem")
_MODULE_TABLE = re.compile(r"^\s*Module\b.*\bCard Type\b", re.MULTILINE | re.IGNORECASE)
_MODULAR = re.compile(r"\bSupervisor|-SUP|\bLine ?card|\bFabric", re.IGNORECASE)
# The ``show mlag`` lines of a healthy pair.
_MLAG_HEALTHY = {
    "state": "active",
    "negotiation status": "connected",
    "peer-link status": "up",
    "local-int status": "up",
}


def _image_name(path: str) -> str:
    """The file name in a flash path, as ``show boot-config`` or a command writes it."""
    return path.rsplit(":", 1)[-1].lstrip("/")


def _mlag_state(output: str) -> tuple[str | None, list[str]]:
    """The MLAG domain in ``show mlag`` (``""`` when MLAG is not configured,
    None when the reply cannot be read) and what is not healthy."""
    if _error_line(output) or "mlag" not in output.lower():
        return None, []
    said: dict[str, str] = {}
    for line in output.splitlines():
        key, _, value = line.partition(":")
        said.setdefault(key.strip().lower(), value.strip())
    domain = said.get("domain-id", "")
    if not domain:
        return "", []
    wrong = [
        f"{key} is {said.get(key) or 'not shown'}"
        for key, healthy in _MLAG_HEALTHY.items()
        if said.get(key, "").lower() != healthy
    ]
    if said.get("active-partial", "0") != "0":
        wrong.append(f"{said['active-partial']} port(s) active-partial")
    return domain, wrong


def _error_line(output: str) -> str:
    """The first ``%`` line of a reply, which is how EOS reports an error."""
    return next((line.strip() for line in (output or "").splitlines() if line.lstrip().startswith("%")), "")


def _no_module_command(output: str) -> bool:
    """``show module`` on hardware that has no modules to show (a fixed switch)."""
    return "unavailable command" in output.lower()


@register_driver
class AristaEOSDriver(CiscoStyleTables, Driver):
    device_types = ("arista_eos",)
    vendor = "arista"
    display_name = "Arista EOS"
    show_commands = show.ARISTA_EOS

    def route_table_commands(self) -> RouteTableCommands:
        # EOS prints every VRF with ``vrf all``, as NX-OS does.
        return RouteTableCommands("show ip route summary", "show ip route", "show ip route vrf all")

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        # EOS "flow tracking" is the v9/IPFIX-capable analogue to
        # Cisco's Flexible NetFlow.  ``hardware`` enables tracking in
        # ASIC fast-path (which is what every production deployment
        # wants); ``sampled`` is the software-path variant and is
        # intentionally not used here.  The exporter sits inside the
        # tracker block, which means port + collector + version are
        # all nested under one stanza rather than being separate
        # top-level config objects like on IOS-XE.
        sample_rate = max(cfg.sampling_rate, 1)
        cmds = [
            "flow tracking hardware",
            f"  tracker {cfg.monitor_name}",
            f"    exporter {cfg.exporter_name}",
            f"      collector {cfg.collector_ip} port {cfg.collector_port}",
            "      format ipfix version 10",
            "      template interval 60000",
            "    exit",
            "    record export on inactive timeout 15000",
            "    record export on interval 60000",
            "  exit",
            f"  sample {sample_rate}",
            "  no shutdown",
            "exit",
        ]
        for intf in cfg.interfaces:
            cmds += [
                f"interface {intf}",
                f"  flow tracker hardware {cfg.monitor_name}",
                "exit",
            ]
        return cmds

    def netflow_verify_command(self) -> str:
        # ``show flow tracking hardware`` is the EOS analogue to Cisco's
        # ``show flow exporter`` - it prints the tracker state, exporter
        # status, and per-interface attachment counts.  Sending the Cisco
        # form at EOS would parse-error (no ``flow`` top-level show
        # command with that wording).
        return "show flow tracking hardware"

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def capture_full_config_command(self) -> str:
        return "show running-config all"

    def save_config_commands(self) -> list[str]:
        # EOS accepts both ``write memory`` and ``copy running-config
        # startup-config``; the latter is Arista's documented form and
        # mirrors the NX-OS driver, so the explicit-copy save surface
        # is consistent across the two datacenter platforms.
        return ["copy running-config startup-config"]

    def mac_table_show_command(self) -> str:
        # Arista's EOS CLI is deliberately IOS-flavoured (see module
        # docstring); ``show mac address-table`` returns the same column
        # layout the cisco-style normaliser already handles.
        return "show mac address-table"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        return self._parse_cisco_style_mac_rows(parsed_rows)

    def vlan_show_command(self) -> str:
        return "show vlan brief"

    def interface_status_show_command(self) -> str:
        return "show interfaces status"

    def interface_detail_show_command(self) -> str:
        return "show interfaces"

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        # EOS speaks LLDP only; no switchport template ships for it, so a
        # trunk's allowed VLANs stay unknown.
        return [("lldp", "show lldp neighbors detail")]

    def snmpv3_show_existing_command(self) -> str:
        # EOS mirrors IOS-XE's ``snmp-server`` config noun, so the same
        # include filter works.
        return "show running-config | include snmp-server"

    def snmpv3_engine_id_show_command(self) -> str:
        # EOS supports ``snmp-server engineID local`` as a config knob
        # and prints the running engine ID via ``show snmp engineID`` -
        # so unlike NX-OS / Junos, pinning is meaningful here.  Engine
        # ID regen would localize-invalidate SNMPv3 keys, same risk as
        # on IOS / IOS-XE.
        return "show snmp engineID"

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        return f"snmp-server engineID local {engine_id}"

    def snmpv3_verify_users_command(self) -> str:
        # ``show snmp user`` is the common form across IOS / IOS-XE /
        # NX-OS / EOS.
        return "show snmp user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # EOS labels the chassis serial ``Serial number:`` (note
        # lowercase ``n``).  The IOS form ``System Serial Number``
        # does not appear in EOS ``show version`` output, so the
        # IOS include filter would return zero rows here.
        return "show version | include Serial number"

    def parse_serial_number(self, output: str) -> str | None:
        # Typical EOS line: ``Serial number:                          JPE19450ABC``
        # (colon + variable whitespace + value).  Anchoring on the
        # leading "Serial number" phrase (no anchor on the colon
        # position - EOS releases vary in column alignment) and
        # splitting on the colon yields the value.
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("serial number"):
                parts = stripped.split(":", 1)
                if len(parts) == 2 and parts[1].strip():
                    return parts[1].strip()
        return None

    # ── Software upgrade capability surface ────────────────────────────────
    #
    # The design, with what no vendor page confirmed, is
    # ``docs/superpowers/specs/2026-12-21-upgrade-arista-eos-design.md``.
    # A reply that cannot be read refuses the device. Every command holding an
    # image is built by ``_image_path``, which takes a checked name only.
    # EOS has no separate prestage, so ``upgrade_install_add_command`` stays
    # unimplemented. Smart System Upgrade stays off until its precheck answer
    # has been seen on a switch.

    image_checksum = "sha512"
    # The library checks the copy with Linux commands from the switch's shell.
    transfer_filesystem = "/mnt/flash"

    def _image_path(self, image_path: str) -> str:
        prefix = next((p for p in (f"{FLASH}/", FLASH) if image_path.startswith(p)), "")
        name = image_path[len(prefix) :]
        problem = self.upgrade_dest_path_problem(prefix) or self.upgrade_image_problem(name)
        if problem:
            raise DriverInputError(problem)
        return FLASH + name

    # Releases and images

    def upgrade_image_version(self, filename: str) -> str | None:
        match = _IMAGE_NAME.fullmatch(filename)
        return match.group(1).upper() if match else None

    def upgrade_running_version(self, output: str) -> str | None:
        facts = parse_show_version(output)
        if facts.os_device_type != "arista_eos":
            return None
        # A build suffix after "-" is not part of the release.
        release = (facts.software_version or "").split("-", 1)[0]
        return release.upper() if re.fullmatch(_RELEASE, release, re.IGNORECASE) else None

    def upgrade_release_matches(self, running: str | None, target: str | None) -> bool:
        # Whole releases: 4.33.1 is inside 4.33.1.1F, which is another one.
        now, then = ((value or "").split("-", 1)[0].upper() for value in (running, target))
        return bool(now) and now == then

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        if _IMAGE_NAME.fullmatch(filename):
            return ""
        return (
            "The release could not be read: the image name is not an EOS image "
            "(EOS-, EOS64-, EOS-2GB-, vEOS-lab- or vEOS64-lab-<release>.swi)"
        )

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        # An older target is how a rollback campaign goes back, so it is allowed.
        if not running or not target:
            return f"The {'target' if running else 'running'} EOS release could not be read"
        return ""

    # Storage check

    def upgrade_storage_commands(self, *, dual_supervisor: bool = False, members: int = 1) -> list[str]:
        # The command that lists a standby supervisor's flash is not confirmed,
        # so none is sent: ``install source`` fails there before any reload.
        return ["dir flash:"]

    def upgrade_storage_needed(self, image_size: int, *, on_device: bool = False) -> int:
        # Room for the copy and for the one the boot process makes.
        return image_size * (1 if on_device else 2) + _DIAGNOSTIC_SPACE

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        for output in outputs.values():
            free = flash_free_bytes(output)
            if free is None:
                return "The free space on flash: could not be read"
            if free < needed_bytes:
                images = ", ".join(_SWI_LISTED.findall(output)) or "none listed"
                return (
                    f"Not enough free space on flash: {free // _MB} MB free, {-(-needed_bytes // _MB)} MB "
                    f"needed ({-(-(needed_bytes - free) // _MB)} MB short). Images on flash: {images}. "
                    "Plexus deletes nothing; keep the running and previous images"
                )
        return "" if outputs else "The free space on flash: could not be read"

    def parse_image_size(self, output: str, filename: str) -> int | None:
        match = re.search(rf"^\s*-[rwx-]+\s+(\d+)\s.*?\s{re.escape(filename)}\s*$", output or "", re.MULTILINE)
        return int(match.group(1)) if match else None

    # Transfer and image check

    def upgrade_default_dest_path(self) -> str:
        return FLASH

    def upgrade_dest_path_problem(self, dest_path: str) -> str:
        return "" if dest_path in (FLASH, f"{FLASH}/") else f"EOS images are copied to {FLASH} only"

    def upgrade_checksum_show_command(self, image_path: str) -> str:
        return f"verify /sha512 {self._image_path(image_path)}"

    def parse_checksum(self, output: str) -> str | None:
        found = {value.lower() for value in _SHA512.findall(output or "")}
        return found.pop() if len(found) == 1 else None

    def upgrade_overwrite_refusal(self, path: str, state: dict | None) -> str:
        """``state`` is ``parse_boot_vars`` of ``show boot-config``."""
        entries = (state or {}).get("entries") or []
        if not entries:
            return "boot-config could not be read, so no file is copied over"
        if any(_image_name(entry["boot"]).lower() == _image_name(path).lower() for entry in entries):
            return "boot-config names this image; point it at the running image first"
        return ""

    # Prestage

    def parse_save_problem(self, output: str) -> str:
        return _error_line(output)

    def upgrade_boot_vars_show_command(self) -> str:
        return "show boot-config"

    def parse_boot_vars(self, output: str) -> dict:
        match = _BOOT_IMAGE.search(output or "")
        if not match:
            return {}
        entry = {"scope": "active", "boot": match.group(1), "manual_boot": None, "config_register": None}
        return {"entries": [entry]}

    def upgrade_boot_image_missing(self, state: dict, listing: str) -> str:
        boot = state["entries"][0]["boot"]
        if self.parse_image_size(listing, _image_name(boot)) is not None:
            return ""
        return f"boot-config names {boot}, which dir flash: does not list, so a reload would not boot it"

    # Health

    def upgrade_resources_show_command(self) -> str:
        return "show processes top once"

    def parse_resources(self, output: str) -> dict[str, float | None]:
        # Memory in use is what is not available: "used" alone leaves out the
        # cache on some releases and counts it on others.
        idle = _CPU_IDLE.search(output or "")
        total, available = (pattern.search(output or "") for pattern in (_MEMORY_TOTAL, _MEMORY_AVAILABLE))
        memory = None
        if total and available and float(total[1]):
            memory = round(100 * (1 - float(available[1]) / float(total[1])), 1)
        return {"cpu_pct": round(100 - float(idle[1]), 1) if idle else None, "memory_pct": memory}

    def upgrade_advisory_show_commands(self) -> list[str]:
        return ["show mlag", "show module"]

    def parse_upgrade_advisories(self, outputs: dict[str, str]) -> list[str]:
        warnings = []
        domain, wrong = _mlag_state(outputs.get("show mlag", ""))
        if domain is None:
            warnings.append("Whether this switch is in an MLAG pair could not be read")
        elif domain:
            health = "not healthy: " + ", ".join(wrong) if wrong else "healthy"
            warnings.append(
                f"This switch is in MLAG pair {domain} ({health}). "
                "Do not reload both switches of the pair at once, and Activate refuses it"
            )
        # How many supervisors a chassis holds is not read: no confirmed layout.
        modules = outputs.get("show module", "")
        if _error_line(modules) and not _no_module_command(modules):
            warnings.append("The modules could not be read")
        elif re.search(r"\bSupervisor", modules, re.IGNORECASE):
            warnings.append(
                "Modular chassis: whether it has a second supervisor is not read, so Activate refuses it, "
                "and standby flash space could not be read"
            )
        return warnings

    # Activate and reload

    upgrade_reload_confirms = False  # ``now``: the reload asks nothing

    def upgrade_reload_blockers(self, outputs: dict[str, str], *, model: str | None = None) -> list[str]:
        """``outputs``: the replies of ``upgrade_advisory_show_commands``. No
        campaign option lifts what is returned."""
        blockers = []
        domain, wrong = _mlag_state(outputs.get("show mlag", ""))
        if domain is None:
            blockers.append("Whether this switch is in an MLAG pair could not be read (show mlag)")
        elif domain:
            # The lines that show the delay are not confirmed. Without it the
            # wait for the pair has no length, and the peer could go too early.
            health = f" ({', '.join(wrong)})" if wrong else ""
            blockers.append(
                f"This switch is in MLAG pair {domain}{health}. The MLAG reload delay could not be read, so Plexus "
                "does not reload it"
            )
        modules = outputs.get("show module", "")
        if _MODULAR.search(modules):
            blockers.append(
                "This is a modular chassis, and Plexus cannot tell that it has only one supervisor (show module)"
            )
        elif not _MODULE_TABLE.search(modules) and not _no_module_command(modules):
            blockers.append("Whether this is a modular chassis could not be read (show module)")
        return blockers

    def upgrade_after_reload_problem(self, outputs: dict[str, str]) -> str:
        domain, wrong = _mlag_state(outputs.get("show mlag", ""))
        if domain is None:
            return "Whether this switch is in an MLAG pair could not be read (show mlag)"
        return f"MLAG pair {domain} has not formed again: {', '.join(wrong)}" if wrong else ""

    def upgrade_named_boot_image(self, state: dict | None) -> str:
        entries = (state or {}).get("entries") or []
        return self._previous_path(entries[0]["boot"]) if entries else ""

    def _previous_path(self, path: str) -> str:
        """The flash path of an image the switch already boots, whatever its
        release: it can have been renamed."""
        name = _image_name(path)
        if not path.lower().startswith(FLASH) or not _SAFE_SWI.fullmatch(name):
            raise DriverInputError(f"boot-config names {path}, which Plexus cannot point back at")
        return FLASH + name

    def upgrade_restore_boot_commands(
        self, previous_image: str, previous_boot: str = "", *, router: bool, stacked: bool
    ) -> list[str]:
        """``stacked``: the chassis has two supervisors."""
        path = self._previous_path(previous_boot or previous_image)
        return [f"install source {path}"] if stacked else ["configure terminal", f"boot system {path}", "end"]

    def upgrade_boot_restored(self, state: dict | None, previous_image: str, previous_boot: str) -> bool:
        entries = (state or {}).get("entries") or []
        wanted = _image_name(previous_boot or previous_image).lower()
        return bool(entries) and all(_image_name(entry["boot"]).lower() == wanted for entry in entries)

    def upgrade_boot_commands(self, image_path: str, *, previous_image: str, router: bool, stacked: bool) -> list[str]:
        boot = self.upgrade_boot_image_commands(image_path, dual_supervisor=stacked)
        return ["configure terminal", *boot.commands, "end"] if boot.config_mode else boot.commands

    def upgrade_boot_image_commands(self, image_path: str, *, dual_supervisor: bool = False) -> BootImageCommands:
        path = self._image_path(image_path)
        if dual_supervisor:
            # Sets boot-config and copies the image to the standby.
            return BootImageCommands([f"install source {path}"], False)
        return BootImageCommands([f"boot system {path}"], True)

    def upgrade_boot_problem(self, image_path: str, state: dict | None) -> str:
        """``state`` is ``parse_boot_vars`` of ``show boot-config``."""
        name = _image_name(self._image_path(image_path))
        entries = (state or {}).get("entries") or []
        if not entries:
            return "boot-config could not be read"
        other = next((entry["boot"] for entry in entries if _image_name(entry["boot"]) != name), "")
        return f"boot-config names {other}, not {name}" if other else ""

    def upgrade_reload_commands(self, *, dual_supervisor: bool = False) -> list[str]:
        # ``now`` asks no question. ``reload all now`` is not confirmed as one
        # line: a dual-supervisor chassis stays refused until it is.
        return ["reload all now" if dual_supervisor else "reload now"]

    def upgrade_reload_command(self) -> str:
        return self.upgrade_reload_commands()[0]

    def upgrade_reload_reply(self, output: str) -> str | None:
        # Only the vendor's one reload confirmation is answered.
        return "\n" if _RELOAD_CONFIRM.search(output or "") else None

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False) -> list[str]:
        if issu:
            raise DriverCapabilityError("EOS driver has no in-service (ISSU) activate; use a full reload")
        # For one supervisor. The route sends them step by step: it reads
        # boot-config back before the save and the reload.
        return [
            *self.upgrade_boot_commands(image_path, previous_image="", router=False, stacked=False),
            *self.save_config_commands(),
            self.upgrade_reload_command(),
        ]

    def upgrade_activate_failure(self, output: str) -> str:
        return _error_line(output)

    # Commit or confirm

    def upgrade_commit_command(self) -> str:
        # The release boot-config names stays once booted: nothing to commit.
        return ""

    # Rollback: by hand

    def upgrade_rollback_steps(self, previous_image: str, *, router: bool, stacked: bool) -> list[str]:
        """``stacked``: the chassis has two supervisors."""
        steps = self.upgrade_restore_boot_commands(previous_image, router=router, stacked=stacked)
        return [*steps, *self.save_config_commands(), "reload all" if stacked else "reload"]
