"""Cisco IOS driver (classic, pre-Flexible-NetFlow)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    CiscoShowInventory,
    CiscoStyleTables,
    Driver,
    DriverCapabilityError,
    DriverInputError,
    NetflowConfig,
    RouteTableCommands,
    register_driver,
)
from netcontrol.drivers.show_version import parse_show_version

# ── Software upgrades (bundle mode) ─────────────────────────────────────────
#
# Design: docs/superpowers/specs/2026-12-21-upgrade-cisco-ios-design.md. One
# image on flash, chosen by ``boot system``; nothing to install or commit.

# A release as ``show version`` prints it (``15.2(7)E8``) and as an image file
# name spells it (``.152-7.E8.bin``).
_RELEASE = re.compile(r"(\d+)\.(\d+)\((\d+)([a-z]?)\)([A-Z]+)(\d*)([a-z]?)")
_IMAGE_RELEASE = re.compile(r"\.(\d{2})(\d)-(\d+[a-z]?)\.?([A-Z]+\d*[a-z]?)\.(bin|tar)$")
# An IOS XE 3.x name carries its own dotted release before the IOS one, its
# train after a dot or not: ``.03.06.06.E.``, ``.03.06.06E.``, ``.03.06.05bE.``.
_DOTTED_RELEASE = re.compile(r"\.\d{1,2}\.\d{1,2}\.\d{1,2}[A-Za-z]*\.")

_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_IMAGE_NAME = re.compile(_NAME)
_FILESYSTEM = r"(?:flash\d*|bootflash|usbflash\d+|slot\d+|disk\d+):"
_DEST_PATH = re.compile(rf"{_FILESYSTEM}/?")
_FILE_PATH = re.compile(rf"({_FILESYSTEM})/?((?:{_NAME}/)*{_NAME})")

# Release limits of the 2960-X and 2960-XR release notes, 15.2(7)E.
_FIXED_RELEASE_FLOOR = "15.2(3)E3"
_TACACS_FORM_RELEASE = "15.2(7)E3"
_BOOTING_REGISTERS = ("0x2102", "0x102")

# ``Cisco IOS Software, C2900 Software (C2900-UNIVERSALK9-M), Version ...``: the
# platform as the image file name starts with it, whatever the file is called now.
_RUNNING_PLATFORM = re.compile(r"\bIOS\b.*\(([A-Z]\w*)-[\w-]+\),\s*Version\s", re.IGNORECASE)
_SYSTEM_IMAGE = re.compile(r'^\s*System image file is "([^"]+)"', re.MULTILINE)
_REGISTER = re.compile(
    r"^\s*Configuration register is\s+(0x[0-9a-f]+)(?:\s*\(will be\s+(0x[0-9a-f]+)\s+at next reload\))?",
    re.IGNORECASE | re.MULTILINE,
)
_MODEL_NUMBER = re.compile(r"^\s*Model number\s*:", re.IGNORECASE | re.MULTILINE)
_VERSION_MEMBER = re.compile(r"^\s*\*?\s*(\d+)\s+\d+\s+\S+\s+\d+\.\d+\(", re.MULTILINE)
# Every state is kept, known or not: a member in an unfamiliar state must read
# as not ready, never as absent (``cisco_xe.parse_stack_members`` drops it).
_STACK_ROW = re.compile(
    r"^\s*\*?\s*(\d+)\s+\S+\s+[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}\s+\d+\s+(?:V?\d+\s+)?([a-z].*?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_RELOAD_CONFIRM = re.compile(r"Proceed with reload\?\s*\[confirm\]", re.IGNORECASE)


@dataclass(frozen=True)
class IosImage:
    """What a classic IOS image file name says."""

    name: str
    platform: str  # ``c2960x``
    release: str  # ``15.2(7)E8``
    archive: bool  # a ``.tar`` for ``archive download-sw``


@dataclass(frozen=True)
class IosUpgradeState:
    """What a classic IOS device reports before an upgrade step
    (``CiscoIOSDriver.parse_upgrade_state``). An unread value is empty."""

    kind: str = ""  # "switch" | "router" | "" (not told, or not classic IOS)
    model: str = ""
    platform: str = ""  # of the running image: ``c2900``
    release: str = ""
    running_image: str = ""  # path of the file it booted
    config_register: str = ""  # the value at the next reload
    boot: dict = field(default_factory=dict)  # ``parse_boot_vars``
    members: dict[str, str] = field(default_factory=dict)  # stack member -> state
    version_members: int = 0  # members listed by ``show version``

    @property
    def stack_size(self) -> int:
        return max(len(self.members), self.version_members, 1)

    @property
    def stack_problem(self) -> str:
        """Why the stack is not whole, ``""`` when every member is ready (or
        on a router). A switch lists itself, so no member read is a problem."""
        if self.kind != "switch":
            return ""
        unready = [f"{number} {value}" for number, value in self.members.items() if value.lower() != "ready"]
        if unready or len(self.members) < max(self.version_members, 1):
            return f"Stack is not healthy: {', '.join(unready) or 'show switch does not list every member'}"
        return ""

    @property
    def previous_boot(self) -> str:
        """The boot list as read, for ``upgrade_restore_boot_commands``."""
        entries = self.boot.get("entries") or []
        return str(entries[0]["boot_list"]) if entries else ""


def parse_ios_image_name(name: str | None) -> IosImage | None:
    """The platform and release in a classic IOS image file name, or None for
    any other name (an IOS XE image, an unsafe or unknown one)."""
    text = name or ""
    if not _IMAGE_NAME.fullmatch(text) or _DOTTED_RELEASE.search(text):
        return None
    match = _IMAGE_RELEASE.search(text)
    platform, dash, _ = text.partition("-")
    if not match or not dash:
        return None
    major, minor, maintenance, train, kind = match.groups()
    return IosImage(text, platform.lower(), f"{major}.{minor}({maintenance}){train}", kind == "tar")


def ios_release_key(release: str | None) -> tuple[int, int, int, str, int, str] | None:
    """The order of a classic release: major, minor, maintenance, then rebuild.
    The train letters are not part of it. None when it is not a classic release."""
    match = _RELEASE.fullmatch((release or "").strip())
    if not match:
        return None
    major, minor, maintenance, letter, _train, rebuild, suffix = match.groups()
    return int(major), int(minor), int(maintenance), letter, int(rebuild or 0), suffix


def same_ios_release(a: str | None, b: str | None) -> bool:
    """Whether two texts name one classic release: ``15.2(7)E`` is not ``15.2(7)E8``."""
    return ios_release_key(a) is not None and (a or "").strip() == (b or "").strip()


def _file_path(path: str) -> str:
    """``path`` as commands name it (``flash:dir/file``); raises
    ``DriverInputError`` for anything but a plain file on the device."""
    match = _FILE_PATH.fullmatch(path or "")
    if not match:
        raise DriverInputError(f"Not a file on the device's flash: {path!r}")
    return match.group(1) + match.group(2)


def _is_file_path(path: str) -> bool:
    return bool(_FILE_PATH.fullmatch(path or ""))


def _same_file(a: str, b: str) -> bool:
    """Whether two paths name one file; ``flash0:`` is a router's ``flash:``."""
    if not _is_file_path(a) or not _is_file_path(b):
        return False
    return re.sub(r"^flash0:", "flash:", _file_path(a)) == re.sub(r"^flash0:", "flash:", _file_path(b))


def _image_at(path: str) -> IosImage:
    """The image a device path names; raises ``DriverInputError`` otherwise."""
    image = parse_ios_image_name(_file_path(path).rsplit(":", 1)[1].rsplit("/", 1)[-1])
    if image is None:
        raise DriverInputError(f"The release could not be read from the image name: {path!r}")
    return image


def _file_type_problem(image: IosImage, *, router: bool, stacked: bool) -> str:
    """Why a device of this kind cannot take a ``.bin`` or a ``.tar``, or ``""``."""
    if router and image.archive:
        return "Routers take a .bin image"
    if stacked and not image.archive:
        return "Use the .tar image for a stack"
    return ""


def _tacacs_lines(config: str) -> tuple[bool, bool, bool]:
    """Whether a running configuration has ``tacacs-server`` lines,
    ``server-private`` lines in a TACACS+ group, and Type 6 TACACS+ keys."""
    legacy = private = type6 = False
    block = ""
    for raw in config.splitlines():
        line = " ".join(raw.split())
        if not raw[:1].isspace():
            block = line
        is_legacy = block == line and line.startswith("tacacs-server ")
        is_private = block.startswith("aaa group server tacacs+") and line.startswith("server-private ")
        legacy |= is_legacy
        private |= is_private
        if is_legacy or is_private or block.startswith("tacacs server "):
            type6 |= bool(re.search(r"\bkey 6 ", line))
    return legacy, private, type6


@register_driver
class CiscoIOSDriver(CiscoShowInventory, CiscoStyleTables, Driver):
    device_types = ("cisco_ios",)
    upgrade_as = "cisco_xe"
    vendor = "cisco"
    display_name = "Cisco IOS"
    show_commands = show.CISCO_IOS

    def route_table_commands(self) -> RouteTableCommands:
        return RouteTableCommands("show ip route summary", "show ip route", "show ip route vrf *")

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        # Classic IOS NetFlow v9 - global export destination + per-interface
        # ingress/egress.  No Flexible NetFlow, so no record/exporter/monitor
        # constructs and the sampling_rate field is ignored (the platform
        # doesn't expose a sampler under this config style).
        cmds = [
            f"ip flow-export destination {cfg.collector_ip} {cfg.collector_port}",
            "ip flow-export version 9",
            "ip flow-export source Loopback0",
        ]
        for intf in cfg.interfaces:
            cmds += [
                f"interface {intf}",
                "ip flow ingress",
                "ip flow egress",
                "exit",
            ]
        return cmds

    def netflow_verify_command(self) -> str:
        return "show ip flow export"

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def capture_full_config_command(self) -> str:
        return "show running-config all"

    def save_config_commands(self) -> list[str]:
        return ["write memory"]

    def mac_table_show_command(self) -> str:
        return "show mac address-table"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        return self._parse_cisco_style_mac_rows(parsed_rows)

    def vlan_show_command(self) -> str:
        return "show vlan brief"

    def interface_status_show_command(self) -> str:
        return "show interfaces status"

    def interface_detail_show_command(self) -> str:
        return "show interfaces"

    def interface_switchport_show_command(self) -> str:
        return "show interfaces switchport"

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        return [("cdp", "show cdp neighbors detail"), ("lldp", "show lldp neighbors detail")]

    def snmpv3_show_existing_command(self) -> str:
        return "show running-config | include snmp-server"

    def snmpv3_engine_id_show_command(self) -> str:
        return "show snmp engineID"

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        return f"snmp-server engineID local {engine_id}"

    def snmpv3_verify_users_command(self) -> str:
        return "show snmp user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        return "show version | include System Serial Number"

    def parse_serial_number(self, output: str) -> str | None:
        # Typical IOS line: "System Serial Number              : FCW2346L0AJ"
        for line in output.splitlines():
            if "System Serial Number" in line:
                parts = line.split(":", 1)
                if len(parts) == 2 and parts[1].strip():
                    return parts[1].strip()
        return None

    # ── Upgrade: storage and image check ──

    def upgrade_storage_show_command(self, dest_path: str) -> str:
        if not _DEST_PATH.fullmatch(dest_path or ""):
            raise DriverInputError(f"Not a flash filesystem: {dest_path!r}")
        return f"dir {dest_path} | include bytes"

    def upgrade_storage_plan(
        self, image_name: str, image_size: int, *, image_on_flash: bool = False, stack_members: list[str] | None = None
    ) -> dict[str, int]:
        """Free bytes needed per filesystem, beside the image that is kept.

        ``""`` is the campaign's destination. A ``.bin`` needs its size plus 10
        percent; a ``.tar`` its own size and, on every stack member, 1.2 times
        that for the extracted files.
        """
        image = self._require_image(image_name)
        if not image.archive:
            return {"": 0 if image_on_flash else (image_size * 11 + 9) // 10}
        extracted = (image_size * 12 + 9) // 10
        needed = {"": extracted + (0 if image_on_flash else image_size)}
        if len(stack_members or []) > 1:
            needed.update({f"flash{int(member)}:": extracted for member in stack_members or []})
        return needed

    def upgrade_storage_refusal(self, filesystem: str, output: str, needed: int) -> str:
        """Why the ``upgrade_storage_show_command`` reply has no room for
        ``needed`` bytes, or ``""``. An unreadable figure refuses."""
        match = re.search(r"\((\d+) bytes free\)", output or "")
        if not match:
            return f"Free space on {filesystem} could not be read ({needed} bytes needed)"
        free = int(match.group(1))
        return "" if free >= needed else f"Not enough space on {filesystem}: {free} bytes free, {needed} needed"

    def upgrade_file_show_command(self, path: str) -> str:
        return f"dir {_file_path(path)}"

    def parse_file_present(self, path: str, output: str) -> bool:
        """Whether the ``upgrade_file_show_command`` reply lists the file with a size."""
        return bool(self.parse_file_size(path, output))

    def parse_file_size(self, path: str, output: str) -> int | None:
        name = re.escape(_file_path(path).rsplit(":", 1)[1].rsplit("/", 1)[-1])
        match = re.search(rf"^\s*\d+\s+-\S+\s+(\d+)\s.*\s{name}\s*$", output or "", re.MULTILINE)
        return int(match.group(1)) if match else None

    def upgrade_overwrite_refusal(self, path: str, state: IosUpgradeState) -> str:
        """The running image is the way back. The same file on any filesystem
        counts: ``flash:`` and ``flash1:`` can be one on a stack."""
        if not state.running_image:
            return "The running image could not be read from show version, so nothing is copied to flash"
        if not _is_file_path(state.running_image):
            return ""  # not booted from flash
        target, running = (_file_path(item).split(":", 1)[1].lower() for item in (path, state.running_image))
        return f"{path} is the running image and is not overwritten" if target == running else ""

    def upgrade_md5_command(self, path: str) -> str:
        return f"verify /md5 {_file_path(path)}"

    def parse_md5(self, output: str) -> str:
        """The hash in a ``verify /md5`` reply, ``""`` when there is none (a failed check)."""
        match = re.search(r"(?:=\s*|^\s*)([0-9a-f]{32})\s*$", output or "", re.IGNORECASE | re.MULTILINE)
        return match.group(1).lower() if match else ""

    # ── Upgrade: what the device reports ──

    def upgrade_boot_vars_show_command(self, *, router: bool = False) -> str:
        return "show bootvar" if router else "show boot"

    def upgrade_stack_show_command(self) -> str:
        return "show switch"

    def parse_boot_vars(self, output: str) -> dict:
        # Switch (one block per stack member after the first):
        #
        #   BOOT path-list      : flash:/c2960x-universalk9-mz.152-7.E8.bin
        #   Manual Boot         : no
        #
        # Router:
        #
        #   BOOT variable = flash:c2900-universalk9-mz.SPA.159-3.M3.bin,1;
        #   Configuration register is 0x2102
        #
        # Beside the base class' keys an entry has ``boot_list``, every file in
        # order (``;`` between them), to put back when an activate fails.
        entries: dict[str, dict] = {}
        scope, following = "active", False
        for raw in (output or "").splitlines():
            line = raw.strip()
            if member := re.fullmatch(r"Switch\s+(\d+)", line, re.IGNORECASE):
                scope, following = f"switch {member[1]}", False
                continue
            if re.match(r"(?:Current Boot Variables|Boot Variables on next reload)\s*:", line, re.IGNORECASE):
                following = "next" in line.lower()
                continue
            standby = line.startswith("Standby ")
            body = line.removeprefix("Standby ")
            boot = re.fullmatch(r"BOOT (?:path-list|variable)\s*(?:[:=]\s*(.*)|does not exist.*)", body, re.IGNORECASE)
            register = _REGISTER.match(body)
            manual = re.match(r"Manual[ _]Boot(?: variable)?\s*[:=]\s*(\w+)", body, re.IGNORECASE)
            if not (boot or register or manual):
                continue
            entry = entries.setdefault(
                "standby" if standby else scope,
                {"boot": None, "boot_list": "", "manual_boot": None, "config_register": None},
            )
            if boot and (entry["boot"] is None or following):
                files = [re.sub(r",\d+$", "", item.strip()) for item in (boot[1] or "").strip(' "').split(";")]
                files = [item for item in files if item]
                entry["boot"], entry["boot_list"] = (files[0] if files else ""), ";".join(files)
            elif register:
                entry["config_register"] = (register[2] or register[1]).lower()
            elif manual:
                entry["manual_boot"] = manual[1].lower() in ("yes", "1", "true")
        read = [{"scope": name, **entry} for name, entry in entries.items() if entry["boot"] is not None]
        return {"entries": read} if read else {}

    def read_upgrade_state(self, send: Callable[[str], str]) -> IosUpgradeState:
        version = send(self.show_version_command())
        kind = self.parse_upgrade_state(version).kind
        if not kind:
            return IosUpgradeState()
        router = kind == "router"
        boot = send(self.upgrade_boot_vars_show_command(router=router))
        return self.parse_upgrade_state(version, boot, "" if router else send(self.upgrade_stack_show_command()))

    def parse_upgrade_state(
        self, version_output: str, boot_output: str = "", stack_output: str = ""
    ) -> IosUpgradeState:
        """Read ``show version``, the boot variable and ``show switch``."""
        text = version_output or ""
        facts = parse_show_version(text)
        if facts.os_device_type != "cisco_ios":
            return IosUpgradeState()
        model = (facts.model or "").upper()
        register = _REGISTER.search(text)
        kind = ""
        if _MODEL_NUMBER.search(text) or model.startswith("WS-C"):
            kind = "switch"
        elif register:
            kind = "router"
        image = _SYSTEM_IMAGE.search(text)
        platform = _RUNNING_PLATFORM.search(text)
        return IosUpgradeState(
            kind=kind,
            model=model,
            platform=platform.group(1).lower() if platform else "",
            release=facts.software_version or "",
            running_image=image.group(1) if image else "",
            config_register=(register[2] or register[1]).lower() if register else "",
            boot=self.parse_boot_vars(boot_output),
            members={row[1]: row[2] for row in _STACK_ROW.finditer(stack_output or "")},
            version_members=len(set(_VERSION_MEMBER.findall(text))),
        )

    # ── Upgrade: refusals ──

    def upgrade_on_target(self, image_name: str, state: IosUpgradeState) -> bool:
        """Whether the device already runs the image's release: nothing to activate."""
        image = parse_ios_image_name(image_name)
        return image is not None and same_ios_release(image.release, state.release)

    def upgrade_file_type_refusal(self, image_name: str, state: IosUpgradeState) -> str:
        """Known before the copy, so Transfer asks it too. Raises
        ``DriverInputError`` for a name that is not a classic IOS image."""
        return _file_type_problem(
            self._require_image(image_name),
            router=state.kind == "router",
            stacked=state.kind == "switch" and state.stack_size > 1,
        )

    def upgrade_image_file_refusals(
        self,
        image_name: str,
        state: IosUpgradeState,
        *,
        previous_on_flash: bool,
        running_config: str = "",
        issu: bool = False,
    ) -> list[str]:
        """Why the image must not be activated, ``[]`` when nothing stands against
        it. Flash space and the MD5 have their own checks."""
        image = parse_ios_image_name(image_name)
        if image is None:
            return ["The release could not be read from the image name"]
        problems: list[str] = []
        if not state.kind:
            return ["show version was not recognised as classic Cisco IOS"]
        access_switch = re.search(r"C2960X(R?)-", state.model)
        entries = state.boot.get("entries") or []
        if issu or any(entry["scope"] == "standby" for entry in entries):
            problems.append("Not supported on classic IOS: an in-service upgrade or two supervisors")
        if state.kind == "switch" and not access_switch:
            problems.append(
                f"Upgrades of the switch model {state.model or 'reported'} are not supported on classic IOS"
            )
        expected = f"c2960x{access_switch[1].lower()}" if access_switch else state.platform
        if not expected:
            problems.append("Image does not match this model: show version does not name the platform it runs")
        elif image.platform != expected:
            problems.append("Image does not match this model")
        problems += filter(None, (self.upgrade_file_type_refusal(image_name, state), state.stack_problem))
        if any(entry["manual_boot"] for entry in entries) or (
            state.kind == "router" and state.config_register not in _BOOTING_REGISTERS
        ):
            problems.append("The device would not boot the new image by itself")
        boot_files = [item for entry in entries for item in entry["boot_list"].split(";") if item]
        if not entries or not all(map(_is_file_path, (state.running_image, *boot_files))):
            problems.append(
                "No way back could be recorded: the boot variable or running image is not a readable local file"
            )
        elif not previous_on_flash:
            problems.append("No way back: the running image is not on flash")
        if access_switch:
            problems += self._access_switch_limits(image.release, state.release, running_config)
        return problems

    @staticmethod
    def _access_switch_limits(target: str, running: str, running_config: str) -> list[str]:
        """The 2960-X and 2960-XR release note limits on both directions."""
        new, old = ios_release_key(target), ios_release_key(running)
        floor, tacacs_form = ios_release_key(_FIXED_RELEASE_FLOOR), ios_release_key(_TACACS_FORM_RELEASE)
        assert new and floor and tacacs_form  # parsed from an image name, and constants
        if old is None:
            return ["The running release could not be read from show version"]
        problems = []
        if old < floor < new:
            problems.append(f"Upgrade to {_FIXED_RELEASE_FLOOR} first, then to this release")
        if new < floor < old:
            problems.append("This downgrade is not supported")
        # A whole configuration ends with ``end``; part of one could hide a line.
        if not re.search(r"^end\s*$", running_config or "", re.MULTILINE):
            return [*problems, "The running configuration could not be read"]
        legacy, private, type6 = _tacacs_lines(running_config)
        if new >= tacacs_form:
            if legacy:
                problems.append("Move to the `tacacs server` form first")
            if private:
                problems.append("Replace `server-private` with a public server and `server name` first")
        elif type6:
            problems.append("Remove Type 6 encryption from the TACACS+ keys first")
        return problems

    # ── Upgrade: activate, reload and the way back ──

    @staticmethod
    def _require_image(image_name: str) -> IosImage:
        image = parse_ios_image_name(image_name)
        if image is None:
            raise DriverInputError(f"The release could not be read from the image name: {image_name!r}")
        return image

    def upgrade_boot_commands(self, image_path: str, *, previous_image: str, router: bool, stacked: bool) -> list[str]:
        """The commands that make the next reload boot ``image_path``, saved but
        not reloaded: read the boot variable back (``upgrade_boot_problem``)
        before ``upgrade_reload_command``."""
        image, path, previous = _image_at(image_path), _file_path(image_path), _file_path(previous_image)
        if _same_file(path, previous):
            raise DriverInputError("The new image is the running image")
        wrong_type = _file_type_problem(image, router=router, stacked=stacked)
        if wrong_type:
            raise DriverInputError(wrong_type)
        if image.archive:
            return [f"archive download-sw /leave-old-sw {path}", "write memory"]
        if router:
            return self._boot_config("no boot system", f"boot system {path}", f"boot system {previous}")
        return self._boot_config(f"boot system {path}")

    @staticmethod
    def _boot_config(*lines: str) -> list[str]:
        return ["configure terminal", *lines, "end", "write memory"]

    def upgrade_activate_commands(
        self,
        image_path: str,
        *,
        issu: bool = False,
        previous_image: str = "",
        router: bool = False,
        stacked: bool = False,
    ) -> list[str]:
        # Refused without the running image on record: there would be no way
        # back. A caller that knows only the IOS XE flow stops here.
        if issu:
            raise DriverCapabilityError("CiscoIOSDriver does not support ISSU")
        if not previous_image:
            raise DriverCapabilityError("classic IOS needs the running image recorded first, as the way back")
        return [
            *self.upgrade_boot_commands(image_path, previous_image=previous_image, router=router, stacked=stacked),
            self.upgrade_reload_command(),
        ]

    @staticmethod
    def _is_image(path: str, image_path: str) -> bool:
        """Whether ``path`` is the image, or the file its archive holds (the
        archive names its own directory)."""
        image = _image_at(image_path)
        if not image.archive:
            return _same_file(path, image_path)
        named = parse_ios_image_name(path.rsplit(":", 1)[-1].rsplit("/", 1)[-1])
        return (
            _is_file_path(path)
            and named is not None
            and not named.archive
            and (named.platform, named.release) == (image.platform, image.release)
        )

    def upgrade_run_problem(self, image_path: str, state: IosUpgradeState) -> str:
        image = _image_at(image_path)
        if not self.upgrade_on_target(image.name, state):
            return f"Version mismatch: running {state.release or 'an unknown release'}, expected {image.release}"
        if not self._is_image(state.running_image, image_path):
            return f"Running {state.release} from {state.running_image or 'an unread file'}, not from the new image"
        return ""

    def upgrade_record_holds(self, previous_image: str, state: IosUpgradeState) -> bool:
        return _same_file(previous_image, state.running_image)

    def upgrade_member_files(self, path: str, state: IosUpgradeState) -> list[str]:
        if not _is_file_path(path):
            return []
        name = _file_path(path)
        if state.stack_size < 2:
            return [name]
        return [f"flash{int(member)}:{name.split(':', 1)[1]}" for member in state.members]

    def upgrade_boot_files(self, state: IosUpgradeState) -> list[str]:
        files = []
        for entry in state.boot.get("entries") or []:
            if not _is_file_path(entry["boot"]):
                return []
            name = _file_path(entry["boot"])
            member = re.fullmatch(r"switch (\d+)", entry["scope"])
            files.append(f"flash{member[1]}:{name.split(':', 1)[1]}" if member else name)
        return files

    def upgrade_boot_problem(self, image_path: str, state: IosUpgradeState) -> str:
        """Why the boot variable read back would not boot the image on every
        member, ``""`` when it would. The files it names must also exist
        (``upgrade_file_show_command``)."""
        entries = state.boot.get("entries") or []
        if len(entries) < state.stack_size:
            return "The boot variable could not be read on every member"
        for entry in entries:
            boot = entry["boot"]
            if not self._is_image(boot, image_path):
                return f"The boot variable ({entry['scope']}) is {boot or 'empty'}, not the new image"
        return ""

    def upgrade_resume_step(
        self,
        image_path: str,
        state: IosUpgradeState,
        *,
        previous_image: str,
        previous_boot: str,
        boot_files_present: bool,
    ) -> str:
        """What an Activate does next, read from the device rather than assumed:
        ``compare`` (it runs the target: never reload again), ``start``,
        ``reload`` (an interrupted run set the boot variable: repeat the gates,
        save, read back, reload) or ``restore`` (put the previous boot back and fail).

        ``previous_image`` and ``previous_boot`` are the recorded way back,
        ``""`` when none is. The caller keeps the record: once the boot variable
        is as recorded again, or never changed, the answer is ``start``, so one
        ``restore`` is enough for the next Activate to go ahead. So it is when
        only ``previous_image`` is named, as ``upgrade_rollback_steps`` leave it."""
        if self.upgrade_on_target(_image_at(image_path).name, state):
            return "compare"
        if not previous_image:
            return "start"
        if boot_files_present and not self.upgrade_boot_problem(image_path, state):
            return "reload"
        known = (previous_boot, previous_image)
        return "start" if any(self.upgrade_boot_restored(state, previous_image, boot) for boot in known) else "restore"

    def upgrade_boot_restored(self, state: IosUpgradeState, previous_image: str, previous_boot: str) -> bool:
        """Whether every member boots as recorded: untouched, or as
        ``upgrade_restore_boot_commands`` leaves it."""
        entries = state.boot.get("entries") or []
        if len(entries) < state.stack_size:
            return False
        recorded = previous_boot.split(";") if previous_boot else [previous_image]
        for entry in entries:
            files = entry["boot_list"].split(";") if entry["boot_list"] else []
            if not files and not previous_boot:
                continue  # it was empty before the first change too
            if len(files) != len(recorded) or not all(map(_same_file, files, recorded)):
                return False
        return True

    def upgrade_reload_command(self) -> str:
        return "reload"

    def upgrade_reload_reply(self, output: str) -> str | None:
        """What to send to the reload's prompt: Enter to its confirmation, None
        (send nothing, fail the device) to any other text, "Save?" included."""
        lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
        return "\n" if lines and _RELOAD_CONFIRM.fullmatch(lines[-1]) else None

    def upgrade_commit_command(self) -> str:
        # Saved before the reload: the new release is permanent once it runs.
        return ""

    def upgrade_restore_boot_commands(
        self, previous_image: str, previous_boot: str = "", *, router: bool, stacked: bool
    ) -> list[str]:
        """Put the boot variable back: the list as it was read, or the image
        that ran when that list was empty."""
        files = [_file_path(item) for item in previous_boot.split(";") if item] or [_file_path(previous_image)]
        if router:
            return self._boot_config("no boot system", *(f"boot system {path}" for path in files))
        return self._boot_config(f"boot system {';'.join(files)}{' switch all' if stacked else ''}")

    def upgrade_rollback_steps(self, previous_image: str, *, router: bool, stacked: bool) -> list[str]:
        """The rollback an operator types, for a failed device's log. Plexus
        does not run it."""
        restore = self.upgrade_restore_boot_commands(previous_image, router=router, stacked=stacked)
        return [
            f"Check that the previous image is still on flash: {self.upgrade_file_show_command(previous_image)}",
            f"Point the boot variable at it and save: {' / '.join(restore)}",
            f"Check the boot variable of every member: {self.upgrade_boot_vars_show_command(router=router)}",
            f"Restart: {self.upgrade_reload_command()}",
            f"Check the release and compare with the state before the upgrade: {self.show_version_command()}",
        ]
