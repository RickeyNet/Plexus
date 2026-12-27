"""HPE Aruba switch drivers: AOS-CX, AOS-Switch (HP ProCurve) and Instant On.

Three product lines that share a vendor and little else:

  - **AOS-CX** (6000 to 10000 series). An IOS-like command line with its own
    table commands (``show mac-address-table``, ``show lldp neighbor-info
    detail``) and one ``show interface`` that prints state, speed and VLAN
    membership per port, so there is no separate switchport table.
  - **AOS-Switch** (2530, 2930, 3810, 5400R and the HP ProCurve switches
    before them). ``show interfaces brief`` gives the port state and ``show
    interfaces status`` the port names and VLANs; MAC addresses print as
    ``aabbcc-ddeeff``; names in the configuration are quoted. It hears CDP
    as well as LLDP. Netmiko reaches it as ``aruba_osswitch``,
    ``aruba_procurve`` or ``hp_procurve``, and ntc-templates files its
    templates under the last two, so the session is opened as
    ``hp_procurve`` whichever of them the host has.
  - **Instant On** (1830, 1930, 1960). No command line at all: the switch
    is managed from its web page or the Instant On cloud portal and answers
    SNMP read requests. Plexus polls it over SNMP and never opens an SSH
    session to it (``cli = False``).

Not implemented, so the callers report it instead of sending another
vendor's syntax: NetFlow export (these switches export sFlow, and AOS-CX
IPFIX only on some models) and the software upgrade workflow of AOS-Switch
and Instant On. On AOS-CX an upgrade campaign sends the image over the REST
API (``aoscx_rest.py``) and boots the slot it went to; a VSX pair is refused
(``docs/superpowers/specs/2026-12-21-upgrade-aruba-aoscx-design.md``).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable

from netcontrol.drivers import aos_switch_state, aoscx_rest, show_commands as show
from netcontrol.drivers.base import (
    CiscoStyleTables,
    Driver,
    DriverCapabilityError,
    DriverInputError,
    RouteTableCommands,
    UpgradeAnswer,
    _duplex_word,
    _row_value,
    _speed_mbps,
    register_driver,
    vlan_csv,
)
from netcontrol.drivers.show_version import parse_show_version

# "Chassis Serial Nbr : X" (AOS-CX ``show system``), "Serial Number : X"
# (AOS-Switch ``show system information``).
_SERIAL = re.compile(r"Serial\s+(?:Number|Nbr)\s*:\s*(\S+)", re.IGNORECASE)
# The device id of a ``show cdp neighbors detail`` entry that AOS-Switch
# learned over LLDP: the neighbor's MAC address, not a name.
# The Mode column of ``show interfaces brief``: 1000FDx, 100HDx, 10GigFD.
_MODE_SPEED = re.compile(r"^(\d+)(gig)?", re.IGNORECASE)

# ── AOS-CX upgrade ──

_SLOTS = ("primary", "secondary")
# ``FL_10_13_1000.swi``, or ``ArubaOS-CX_6400-6300_10_13_1000.swi``. The whole
# name must match: it goes into messages and names the release to expect.
_IMAGE_NAME = re.compile(
    r"(?:(?P<code>[A-Z]{2})|ArubaOS-CX_(?P<family>\d{4,5}i?(?:-\d{4,5}i?)*))"
    r"_(?P<a>\d{2})_(?P<b>\d{2})_(?P<c>\d{4})\.swi",
    re.IGNORECASE | re.ASCII,
)
# ``FL.10.13.1000``; a letter suffix after the release is not part of it.
_RUNNING = re.compile(r"(?P<code>[A-Z]{2})\.(?P<release>\d{2}\.\d{2}\.\d{4})(?:[A-Z]{1,3})?", re.ASCII)
_ACTIVE_IMAGE = re.compile(r"^[ \t]*Active Image[ \t]*:[ \t]*(\S+)[ \t]*\r?$", re.MULTILINE | re.IGNORECASE)
_DEFAULT_IMAGE = re.compile(r"^[ \t]*Default Image[ \t]*:[ \t]*(\S+)[ \t]*\r?$", re.MULTILINE | re.IGNORECASE)
_PRODUCT_NAME = re.compile(r"^[ \t]*Product Name[ \t]*:(.*)$", re.MULTILINE | re.IGNORECASE)
# ``show system`` usage lines. The labels are not confirmed on a switch.
_CPU_USE = re.compile(r"^[ \t]*CPU Util \(%\)[ \t]*:[ \t]*(\d+)", re.MULTILINE | re.IGNORECASE)
_MEMORY_USE = re.compile(r"^[ \t]*Memory Usage \(%\)[ \t]*:[ \t]*(\d+)", re.MULTILINE | re.IGNORECASE)
# ``show images``: a block per slot, under a line naming it.
_SLOT_HEADER = re.compile(r"^[ \t]*(?:ArubaOS-CX[ \t]+)?(Primary|Secondary) Image[ \t]*\r?$", re.IGNORECASE)
_SLOT_FIELD = re.compile(r"^[ \t]*(Version|SHA-?256)[ \t]*:[ \t]*(\S+)", re.IGNORECASE)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_CONTINUE = re.compile(r"^Continue \(y/n\)\?$", re.IGNORECASE)
_SAVE = re.compile(
    r"^(?:Do you want to )?save the (?:current |running[ -])?config(?:uration)?"
    r"(?: before (?:rebooting|reboot))?\?? ?\(y/n\)\??$",
    re.IGNORECASE,
)
_YES_NO = re.compile(r"[\[(]\s*y(?:es)?\s*/\s*n(?:o)?\s*[\])]\s*[?:]?$", re.IGNORECASE)
_OTHER_QUESTION = re.compile(r"(?:\?|password:|\[[^\]]*\]:?)$", re.IGNORECASE)
# ``boot system`` says so before its last question when parts stay behind.
_UNSAFE_LEFT_OUT = re.compile(r"non-?failsafe device\(s\) also need|run the '?allow-unsafe-updates", re.IGNORECASE)
_UNSAFE_PART = re.compile(r"non-?failsafe|unsafe", re.IGNORECASE)
_NO_PART = re.compile(r"^\s*(?:no|0)\b|:\s*(?:none|no|0)\s*$", re.IGNORECASE)
_NO_VSX = re.compile(r"\b(?:not (?:configured|enabled|supported|present)|no vsx)\b", re.IGNORECASE)
_FAILURE = re.compile(r"^\s*(?:%|Invalid input|Error\b)|\b(?:failed|aborted)\b", re.IGNORECASE)


def _image_match(filename: str) -> re.Match[str] | None:
    return _IMAGE_NAME.fullmatch(filename or "")


def _slot_of(value: str) -> str:
    slot = (value or "").strip().lower()
    return slot if slot in _SLOTS else ""


def _one_field(pattern: re.Pattern[str], output: str) -> str:
    """The one value ``pattern`` finds, "" when none or several differ."""
    found = {match.group(1).strip().lower() for match in pattern.finditer(output or "")}
    return found.pop() if len(found) == 1 else ""


def _slot_images(output: str) -> dict[str, dict[str, str]]:
    """``show images`` as slot -> ``{"release", "sha256"}``, "" for what a
    slot does not show. The layout is not confirmed on a switch."""
    slots: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for line in (output or "").splitlines():
        header = _SLOT_HEADER.match(line)
        if header:
            current = slots.setdefault(header.group(1).lower(), {"release": "", "sha256": ""})
            continue
        field = _SLOT_FIELD.match(line)
        if current is None or not field:
            if _DEFAULT_IMAGE.match(line):
                current = None
            continue
        key, value = field.group(1).lower(), field.group(2)
        if key == "version":
            running = _RUNNING.fullmatch(value)
            current["release"] = running.group("release") if running else ""
        elif _SHA256.fullmatch(value):
            current["sha256"] = value.lower()
    return slots


def _verified(output: str, slot: str) -> bool:
    """Whether ``show images verify`` calls the slot's image signed and
    compatible. The exact reply is not confirmed, so only a line naming the
    slot with both words and no denial counts."""
    lines = [line.lower() for line in (output or "").splitlines()]
    said = [line for line in lines if re.match(rf"\s*{slot}\b", line)]
    return bool(said) and all(
        re.search(r"\bsigned\b", line)
        and re.search(r"\bcompatible\b", line)
        and not re.search(r"\b(?:not|no|fail\w*|invalid|unsigned|incompatible)\b", line)
        for line in said
    )


def _parse_serial(output: str) -> str | None:
    match = _SERIAL.search(output or "")
    return match.group(1) if match else None


@register_driver
class ArubaAOSCXDriver(CiscoStyleTables, Driver):
    device_types = ("aruba_aoscx",)
    vendor = "aruba"
    display_name = "Aruba AOS-CX"
    show_commands = show.ARUBA_AOSCX
    asks_before_install = True  # ``boot system`` asks before it reloads
    image_platform = "aos-cx"
    upgrade_adopts_default_images = True  # ``.swi`` rows stored as IOS-XE

    def route_table_commands(self) -> RouteTableCommands:
        # ``all-vrfs`` prints every VRF's table under a "VRF: NAME" header.
        return RouteTableCommands(None, "show ip route", "show ip route all-vrfs")

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def capture_full_config_command(self) -> str:
        return "show running-config all"

    def save_config_commands(self) -> list[str]:
        return ["write memory"]

    def mac_table_show_command(self) -> str:
        return "show mac-address-table"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        return self._parse_cisco_style_mac_rows(parsed_rows)

    def vlan_show_command(self) -> str:
        return "show vlan"

    def parse_vlans(self, rows: list[dict]) -> list[dict]:
        # The Status column says whether a port of the VLAN is up, not
        # whether the VLAN exists; only one shut down by the configuration
        # ("admin_down") is not active.
        reasons = {_row_value(row, "vlan_id"): _row_value(row, "reason").lower() for row in rows or []}
        return [
            {**vlan, "state": "suspended" if reasons.get(str(vlan["vlan_id"])) == "admin_down" else "active"}
            for vlan in self._parse_cisco_style_vlan_rows(rows)
        ]

    def interface_status_show_command(self) -> str:
        return "show interface"

    def parse_interfaces(self, status_rows: list[dict], switchport_rows: list[dict]) -> list[dict]:
        # ``show interface`` carries the VLAN membership too; AOS-CX has no
        # switchport table, so ``switchport_rows`` is always empty.
        out: list[dict] = []
        for row in status_rows or []:
            name = _row_value(row, "interface")
            if not name:
                continue
            mode = _row_value(row, "vlan_mode").lower()
            # "native-untagged" / "native-tagged" are the two trunk modes.
            trunk = mode.startswith("native") or "trunk" in mode
            access = _row_value(row, "vlan_access")
            out.append(
                {
                    "name": name,
                    "description": _row_value(row, "interface_desc"),
                    "admin_state": _row_value(row, "link_admin").lower(),
                    "oper_state": _row_value(row, "link_status").lower(),
                    "speed_mbps": _speed_mbps(_row_value(row, "speed")),
                    "duplex": _duplex_word(_row_value(row, "duplex")),
                    "access_vlan": int(access) if not trunk and access.isdigit() else 0,
                    "trunk_vlans": vlan_csv(_row_value(row, "vlan_trunk")) if trunk else "",
                }
            )
        return out

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        return [("lldp", "show lldp neighbor-info detail")]

    def snmpv3_show_existing_command(self) -> str:
        return "show running-config | include snmp"

    def snmpv3_engine_id_show_command(self) -> str:
        # The engine ID is kept across reloads and configuration changes, so
        # there is nothing to pin (as on NX-OS and Junos).
        return ""

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        return ""

    def snmpv3_verify_users_command(self) -> str:
        return "show snmpv3 users"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # ``show version`` prints no serial; ``show system`` does.
        return "show system | include Serial"

    def parse_serial_number(self, output: str) -> str | None:
        return _parse_serial(output)

    # ── Software upgrade capability surface ────────────────────────────────
    #
    # The design, with what no vendor page confirmed, is
    # ``docs/superpowers/specs/2026-12-21-upgrade-aruba-aoscx-design.md``.
    # The shapes of ``show images``, ``show images verify``, ``show system``
    # and the save question are unconfirmed: a reply that cannot be read
    # refuses the device.
    #
    # An image path here is ``<slot>:<image name>``, built from the two checked
    # parts only. There is no default destination: the slot is the one the
    # switch is not booted from (``upgrade_target_slot``). A full reload has no
    # commit, so the commit, hold and ISSU defaults stand.

    def _image_slot(self, image_path: str) -> str:
        slot, _, name = image_path.partition(":")
        problem = self.upgrade_dest_path_problem(f"{slot}:") or self.upgrade_image_problem(name)
        if problem:
            raise DriverInputError(problem)
        return slot

    # Releases and images

    def upgrade_claims_file(self, filename: str) -> bool:
        # Arista images end in ``.swi`` too, so only the two AOS-CX name forms.
        return _image_match(filename) is not None

    def upgrade_image_model_pattern(self, filename: str) -> str:
        match = _image_match(filename)
        return (match["family"] or "") if match else ""

    def upgrade_image_version(self, filename: str) -> str | None:
        match = _image_match(filename)
        return f"{match['a']}.{match['b']}.{match['c']}" if match else None

    def upgrade_running_version(self, output: str) -> str | None:
        facts = parse_show_version(output)
        if facts.os_device_type != "aruba_aoscx":
            return None
        match = _RUNNING.fullmatch(facts.software_version or "")
        return match["release"] if match else None

    def upgrade_release_matches(self, running: str | None, target: str | None) -> bool:
        return bool(running) and running == target

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        match = _image_match(filename)
        if not match:
            return "The image name is not an AOS-CX image name (<code>_10_13_1000.swi)"
        series = re.findall(r"(?<![0-9])\d{4,5}i?(?![0-9])", (model or "").lower())
        family = (match["family"] or "").lower().split("-")
        if match["family"] and series and not set(series) & set(family):
            return "The image is for another series"
        return ""

    def upgrade_series_problem(self, filename: str, version_output: str, system_output: str = "") -> str:
        """Why the image is not shown to be for this switch, or "": its
        platform code against that of the running release, or its family
        against the product name in ``show system``."""
        problem = self.upgrade_image_problem(filename)
        if problem:
            return problem
        match = _image_match(filename)
        assert match is not None
        if match["code"]:
            facts = parse_show_version(version_output)
            running = _RUNNING.fullmatch(facts.software_version or "")
            if not running:
                return "The current release is unknown"
            return "" if running["code"] == match["code"].upper() else "The image is for another series"
        product = _PRODUCT_NAME.search(system_output or "")
        words = set(re.findall(r"(?<![0-9a-z])(\d{4,5}i?)[a-z]?(?![0-9a-z])", product[1].lower())) if product else set()
        if not words:
            return "The model of the switch could not be read (show system)"
        return "" if words & set(match["family"].lower().split("-")) else "The image is for another series"

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        if issu:
            return "ISSU not supported on this platform"
        if not running:
            return "The current release is unknown"
        if not target:
            return "The target release is unknown"
        # Both are fixed-width, so text order is release order.
        if target < running:
            return "Downgrades are done by hand: the target release is older than the running one"
        return ""

    # Model and health

    def upgrade_model_show_command(self) -> str:
        return "show system"

    def upgrade_model(self, output: str) -> str | None:
        """The product name, which the campaign's image map is matched on."""
        match = _PRODUCT_NAME.search(output or "")
        return (match[1].strip() or None) if match else None

    def upgrade_resources_show_command(self) -> str:
        return "show system"

    def parse_resources(self, output: str) -> dict[str, float | None]:
        cpu, memory = _CPU_USE.search(output or ""), _MEMORY_USE.search(output or "")
        return {"cpu_pct": float(cpu[1]) if cpu else None, "memory_pct": float(memory[1]) if memory else None}

    # Storage check

    def upgrade_booted_slot(self, version_output: str) -> str:
        return _slot_of(_one_field(_ACTIVE_IMAGE, version_output))

    def upgrade_target_slot(self, version_output: str) -> str:
        """The slot the switch is not booted from, "" when that is unknown."""
        booted = self.upgrade_booted_slot(version_output)
        return next(slot for slot in _SLOTS if slot != booted) if booted else ""

    def upgrade_storage_commands(self, *, dual_supervisor: bool = False, members: int = 1) -> list[str]:
        return ["show version", "show images"]

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        # ``needed_bytes`` is not checked: no command is confirmed to report the
        # room an image copy has, and a copy replaces the slot's image. A full
        # flash shows as the upload's error and a failed image check.
        if not self.upgrade_booted_slot(outputs.get("show version", "")):
            return "The booted slot is unknown"
        if set(_slot_images(outputs.get("show images", ""))) != set(_SLOTS):
            return "The image slots could not be read (show images)"
        return ""

    def upgrade_overwrite_refusal(self, path: str, state: dict | None) -> str:
        """``state``: ``{"booted": slot}``. The booted slot is never written."""
        booted = _slot_of((state or {}).get("booted", ""))
        if not booted:
            return "The booted slot is unknown, so no image is copied"
        slot = self._image_slot(path)
        return f"The switch is booted from the {slot} slot, which is never overwritten" if slot == booted else ""

    # Transfer and image check

    def upgrade_dest_path_problem(self, dest_path: str) -> str:
        return "" if dest_path in ("primary:", "secondary:") else "AOS-CX images go to primary: or secondary: only"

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
    ) -> None:
        """Send the local ``file_path`` into the slot of ``image_path``."""
        slot = self._image_slot(image_path)
        name = image_path.partition(":")[2]
        aoscx_rest.upload_firmware(
            host, username, password, slot, name, file_path, verify=verify, progress=progress, stop=stop
        )

    def upgrade_slot_show_commands(self) -> list[str]:
        """What ``upgrade_slot_problem`` reads, in its argument order."""
        return ["show images", "show images verify"]

    def upgrade_slot_problem(
        self,
        image_path: str,
        images_output: str,
        verify_output: str,
        sha256: str,
        *,
        skip_checksum: bool = False,
    ) -> str:
        """Why the slot does not hold the image, or "": its release, then the
        SHA-256 (``sha256``: that of the local file), then its signature.
        ``skip_checksum`` leaves out the SHA-256 only."""
        slot = self._image_slot(image_path)
        release = self.upgrade_image_version(image_path.partition(":")[2])
        held = _slot_images(images_output).get(slot)
        if not held or held["release"] != release:
            found = (held or {}).get("release") or "no readable release"
            return f"The {slot} slot shows {found}, not {release}"
        if not skip_checksum:
            if not _SHA256.fullmatch(sha256 or "") or not held["sha256"]:
                return f"The SHA-256 of the {slot} slot could not be compared"
            if held["sha256"] != sha256.lower():
                return f"The SHA-256 of the {slot} slot differs from the image file's"
        if not _verified(verify_output, slot):
            return f"show images verify does not report the {slot} image as signed and compatible"
        return ""

    def upgrade_slot_release(self, image_path: str, images_output: str) -> str:
        return (_slot_images(images_output).get(self._image_slot(image_path)) or {}).get("release", "")

    def upgrade_impact_show_command(self, image_path: str, *, issu: bool = False) -> str:
        return f"show needed-updates next-boot {self._image_slot(image_path)}"

    def upgrade_unsafe_updates(self, output: str) -> list[str]:
        lines = [line.strip() for line in (output or "").splitlines()]
        return [line for line in lines if _UNSAFE_PART.search(line) and not _NO_PART.search(line)]

    def upgrade_allow_unsafe_command(self) -> str:
        # Minutes until the reload has to have started.
        return "allow-unsafe-updates 30"

    def upgrade_pair_refusal(self, output: str) -> str:
        """The prompts of ``vsx update-software`` were not seen on a pair yet,
        so any answer that does not deny VSX refuses the switch."""
        if not (output or "").strip() or show.command_rejected(output) or _NO_VSX.search(output):
            return ""
        return "VSX pairs cannot be upgraded yet: this switch answers show vsx status as a member of one"

    # Prestage

    def parse_save_problem(self, output: str) -> str:
        return self.upgrade_activate_failure(output)

    def upgrade_boot_vars_show_command(self) -> str:
        return "show images"

    def parse_boot_vars(self, output: str) -> dict:
        slot = _slot_of(_one_field(_DEFAULT_IMAGE, output))
        if not slot:
            return {}
        return {"entries": [{"scope": "active", "boot": slot, "manual_boot": None, "config_register": None}]}

    def upgrade_advisory_show_commands(self) -> list[str]:
        return ["show version", "show images"]

    def parse_upgrade_advisories(self, outputs: dict[str, str]) -> list[str]:
        target = self.upgrade_target_slot(outputs.get("show version", ""))
        boot = self.parse_boot_vars(outputs.get("show images", ""))
        if not target or not boot:
            return ["The booted or default image slot could not be read"]
        if boot["entries"][0]["boot"] != target:
            return []
        return [f"The {target} slot, which the new image goes to, is the default: a power cut would boot it"]

    # Activate and reload

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False) -> list[str]:
        if issu:
            raise DriverCapabilityError("AOS-CX driver has no in-service (ISSU) activate; use a full reload")
        # The campaign saves the configuration before this.
        return [f"boot system {self._image_slot(image_path)}"]

    def upgrade_activate_prompt(self, output: str, *, issu: bool = False) -> UpgradeAnswer | None:
        lines = (output or "").rstrip().splitlines()
        line = lines[-1].strip() if lines else ""
        if _SAVE.match(line):
            return UpgradeAnswer("y", more=True)  # ``Continue`` comes after it
        if _CONTINUE.match(line):
            left_out = next((text.strip() for text in lines if _UNSAFE_LEFT_OUT.search(text)), "")
            if left_out:
                return UpgradeAnswer("n", f"Parts need an update that is not allowed, answered no: {left_out}")
            return UpgradeAnswer("y")
        if _YES_NO.search(line):
            return UpgradeAnswer("n", f"Unexpected question, answered no: {line}")
        if _OTHER_QUESTION.search(line):
            return UpgradeAnswer("", f"Unexpected question, not answered: {line}")
        return None

    def upgrade_activate_failure(self, output: str) -> str:
        return next((line.strip() for line in (output or "").splitlines() if _FAILURE.search(line)), "")

    def upgrade_reboot_wait(self, *, members: int = 1) -> int:
        # Plexus's own figure: component updates make a reload slow.
        return 1800

    # Commit or confirm

    def upgrade_commit_command(self) -> str:
        # ``boot system`` makes the slot the default: nothing to commit.
        return ""

    def upgrade_unsettled_advice(self, running_version: str, timer: str) -> str:
        return (
            f"The switch keeps {running_version}: this platform has no commit and no timer that rolls it back. "
            "Fix the stack, then run Verify."
        )

    # Rollback: by hand

    def upgrade_rollback_steps(self, previous_image: str, *, router: bool, stacked: bool) -> list[str]:
        """``previous_image``: the slot booted before and its release, as
        ``primary:10.12.0006``."""
        name, _, release = previous_image.partition(":")
        slot = _slot_of(name)
        if not slot:
            raise DriverInputError("The slot booted before the upgrade is unknown")
        return [
            f"To go back to {release or 'the previous release'}, run 'boot system {slot}' on the switch",
            "It may not load a configuration saved by the newer release: keep the backup taken before Activate at hand",
            "Until the new release is accepted, do not copy one image slot over the other: that overwrites the way back",
        ]


@register_driver
class ArubaOSSwitchDriver(Driver):
    device_types = ("aruba_osswitch", "aruba_procurve", "hp_procurve")
    vendor = "aruba"
    display_name = "Aruba AOS-Switch / HP ProCurve"
    show_commands = show.ARUBA_OSSWITCH
    session_type = "hp_procurve"

    def route_table_commands(self) -> RouteTableCommands:
        # One routing table: no summary command and no VRFs.
        return RouteTableCommands(None, "show ip route", None)

    def state_parsers(self) -> dict[str, Callable[[str], dict[str, str]]]:
        return aos_switch_state.PARSERS

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def save_config_commands(self) -> list[str]:
        return ["write memory"]

    def mac_table_show_command(self) -> str:
        return "show mac-address"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        return self._parse_cisco_style_mac_rows(parsed_rows)

    def vlan_show_command(self) -> str:
        return "show vlans"

    def parse_vlans(self, rows: list[dict]) -> list[dict]:
        # The Status column is how the VLAN was made (Port-based, Dynamic),
        # not a state: every VLAN listed is active.
        return [{**vlan, "state": "active"} for vlan in self._parse_cisco_style_vlan_rows(rows)]

    def parse_config_vlans(self, config_text: str) -> list[dict]:
        return self._parse_cisco_style_config_vlans(config_text)

    def interface_status_show_command(self) -> str:
        # Every release has this table; it has the state, speed and duplex.
        return "show interfaces brief"

    def interface_switchport_show_command(self) -> str:
        # The port names and VLANs. Releases before 16.x reject it, and the
        # ports are then stored without them.
        return "show interfaces status"

    def parse_interfaces(self, status_rows: list[dict], switchport_rows: list[dict]) -> list[dict]:
        vlans = {_row_value(row, "port").lower(): row for row in switchport_rows or [] if _row_value(row, "port")}
        out: list[dict] = []
        for row in status_rows or []:
            port = _row_value(row, "port")
            if not port:
                continue
            status = _row_value(row, "status").lower()
            enabled = _row_value(row, "enabled").lower()
            mode = _row_value(row, "mode")
            speed = _MODE_SPEED.match(mode)
            membership = vlans.get(port.lower(), {})
            tagged = _row_value(membership, "vlan_tagged").lower()
            untagged = _row_value(membership, "vlan_untagged")
            # A port that carries a tagged VLAN is a trunk in the Cisco
            # sense. "multi" says several are tagged without naming them.
            trunk = tagged not in ("", "no")
            out.append(
                {
                    "name": port,
                    "description": _row_value(membership, "name"),
                    "admin_state": {"yes": "up", "no": "down"}.get(enabled, ""),
                    "oper_state": status if status in ("up", "down") else "",
                    "speed_mbps": int(speed.group(1)) * (1000 if speed.group(2) else 1) if speed else 0,
                    "duplex": "full" if "fd" in mode.lower() else ("half" if "hd" in mode.lower() else ""),
                    "access_vlan": int(untagged) if not trunk and untagged.isdigit() else 0,
                    "trunk_vlans": vlan_csv(tagged) if trunk else "",
                }
            )
        return out

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        # The LLDP summary table: every release prints it for all ports at
        # once (the detail form takes a port list). It has no management
        # address, so a neighbor is matched by its name.
        return [("cdp", "show cdp neighbors detail"), ("lldp", "show lldp info remote-device")]

    def parse_neighbors(self, protocol: str, rows: list[dict]) -> list[dict]:
        if protocol == "cdp":
            # The CDP table also lists LLDP neighbors, by MAC address; the
            # LLDP table names them.
            rows = [
                row for row in rows or [] if not aos_switch_state.MAC_DEVICE_ID.match(_row_value(row, "chassis_id"))
            ]
        else:
            # In the summary table this column is the neighbor's port
            # description, not its platform.
            rows = [{k: v for k, v in row.items() if k != "neighbor_description"} for row in rows or []]
        return self._parse_neighbor_rows(protocol, rows)

    def snmpv3_show_existing_command(self) -> str:
        return "show running-config | include snmp"

    def snmpv3_engine_id_show_command(self) -> str:
        # Derived from the switch's MAC address and kept: nothing to pin.
        return ""

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        return ""

    def snmpv3_verify_users_command(self) -> str:
        return "show snmpv3 user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # ``show version`` prints no serial. Not filtered with ``| include``:
        # older ProCurve releases have no output filters, and the output is short.
        return "show system information"

    def parse_serial_number(self, output: str) -> str | None:
        return _parse_serial(output)


@register_driver
class ArubaInstantOnDriver(Driver):
    """An Instant On switch: SNMP and ICMP only (see the module docstring).
    Every command capability keeps the raising default."""

    device_types = ("aruba_instant_on",)
    vendor = "aruba"
    display_name = "Aruba Instant On"
    cli = False
