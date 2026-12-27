"""Netgear drivers: fully managed switches, smart switches and access points.

Three product lines, told apart by what they can be managed with:

  - **Fully managed switches** (M4250, M4300, M4350, M4500, and the M4100,
    M5300, M6100, M7100 and GSM72xx before them). An SSH command line
    derived from Broadcom's ICOS (FASTPATH): ``show mac-addr-table``,
    ``show vlan brief``, ``show lldp remote-device all``, and ISDP in place
    of CDP. Netmiko reaches it as ``netgear_prosafe``; ntc-templates has no
    Netgear templates and files the ones for this command set under
    ``broadcom_icos``, so the tables are parsed with those
    (``template_platform``).
  - **Smart switches** (GS1xxT, GS3xxT, GS7xxT, XS7xxT, MS5xxT: the Smart,
    Smart Managed Pro and S350 lines). No command line: managed from their
    web page or the Insight cloud, they answer SNMP. Plexus polls them over
    SNMP and never opens an SSH session (``cli = False``).
  - **Access points** (WAX, WBE and WAC series). The same: a web page or
    Insight, and SNMP when it is enabled on a standalone access point.

Plus switches (GS105E, GS308E) have neither SNMP nor a command line and
are ICMP-only hosts.

Not implemented on the managed switches, so the callers report it instead
of sending another vendor's syntax: the port table over SSH (ntc-templates
has no template for ``show port all``; ports come from SNMP IF-MIB), the
SNMPv3 setup playbook and NetFlow export (these switches export sFlow).

The ``upgrade_*`` methods follow
docs/superpowers/specs/2026-12-21-upgrade-netgear-prosafe-design.md: M4250,
M4300 and M4350 keep two images, ``image1`` and ``image2``, and a method that
takes an image path here takes that slot name. No switch has been tried: a
reply that is not the expected one refuses. A campaign runs Prestage,
Transfer, Activate, Verify and Check status with them. There is no commit, no
ISSU and no roll-back button.
"""

from __future__ import annotations

import re

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    BootImageCommands,
    Driver,
    DriverCapabilityError,
    DriverInputError,
    RouteTableCommands,
    UpgradeAnswer,
    _row_value,
    flash_free_bytes,
    register_driver,
)
from netcontrol.drivers.show_version import parse_show_version

# "Serial Number........ X" of ``show version``.
_SERIAL = re.compile(r"^\s*Serial\s+Number\s*\.+\s*(\S+)", re.IGNORECASE | re.MULTILINE)
# Statuses of ``show mac-addr-table`` that are not a station behind a port:
# the switch's own addresses.
_OWN_MAC_STATUSES = frozenset({"management", "self"})

# ── Upgrade ──

_MB = 1024**2
_SLOTS = ("image1", "image2")
_RELEASE = re.compile(r"\d+\.\d+\.\d+\.\d+", re.ASCII)
_IMAGE_NAME = re.compile(r"(M4[0-9]{3}L?)-v(\d+\.\d+\.\d+\.\d+)\.stk", re.ASCII)
_CLAIMED = re.compile(r"M4(?:250|300|350|500)[\w.-]*\.stk", re.IGNORECASE | re.ASCII)
_IMAGE_NAME_MAX = 31  # the limit of ``copy``
_SERVER_URL = re.compile(
    r"tftp://(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:.]+\])(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)*/?", re.ASCII
)
# The ``show bootvar`` table. Its layout is not confirmed: anything else is unread.
_BOOTVAR_HEADER = re.compile(r"\s*unit\s+image1\s+image2\s+current-active\s+next-active\s*", re.IGNORECASE)
_BOOTVAR_ROW = re.compile(r"\s*(\d+)\s+(\S+)\s+(\S+)\s+(image[12])\s+(image[12])\s*")
_DIR_FILE = re.compile(r"^\s*(?:\d+\s+)?-[rwx-]+\s+(\d+)\s.*?\s(\S+)[ \t\r]*$", re.MULTILINE)
_BYTES_FREE = re.compile(r"^\s*Bytes\s+Free\s*[:.]+\s*(\d+)", re.IGNORECASE | re.MULTILINE)
# A ``show switch`` row: unit number first, the code version last when shown.
_SWITCH_ROW = re.compile(r"^\s*(\d+)\s+(.*?)[ \t\r]*$", re.MULTILINE)
_MEMBER_STATUS = re.compile(
    r"\s(OK|Code Mismatch|Config Mismatch|SDM Mismatch|STM Mismatch|Not Present|Unsupported)(?=\s|$)"
)
_ERROR = re.compile(r"^.*(?:^\s*%|\berror\b|\bfail|\binvalid\b|\bnot\b|\bunable\b|\bcorrupt).*$", re.I | re.M)
_QUESTION = re.compile(r"\(y/n\)[ \t]*$", re.IGNORECASE)
_RELOAD_CONFIRM = re.compile(
    r"Are you sure (?:you want to|you would like to) reload(?: the (?:stack|switch|system))?\?\s*\(y/n\)[ \t]*$",
    re.IGNORECASE,
)
_COPY_CONFIRM = re.compile(r"Are you sure you want to start\?\s*\(y/n\)[ \t]*$", re.IGNORECASE)
_COPY_DONE = re.compile(r"File transfer operation completed successfully", re.IGNORECASE)
_SAVED = re.compile(r"Configuration Saved", re.IGNORECASE)
# M4300: older password hashes are not migrated from this release on.
_M4300_PASSWORDS = (12, 0, 17, 6)
# From these on a password outside the policy must be replaced at first sign-in.
_PASSWORD_POLICY = {"M4350": (14, 0, 6, 9), "M4250L": (13, 0, 5, 16)}
_SUCCESS = re.compile(r"\bsuccess(?:ful|fully)?\b|\bsucceeded\b", re.IGNORECASE)


def _slot(text: str) -> str:
    if text not in _SLOTS:
        raise DriverInputError("The image slot must be image1 or image2")
    return text


def _other(slot: str) -> str:
    return _SLOTS[1 - _SLOTS.index(slot)]


def _crosses(running: str | None, target: str | None, release: tuple[int, ...]) -> bool:
    """Whether the upgrade goes from below ``release`` to it or above."""
    if not (running and target and _RELEASE.fullmatch(running) and _RELEASE.fullmatch(target)):
        return False
    before, after = (tuple(int(part) for part in value.split(".")) for value in (running, target))
    return before < release <= after


def _family(model: str) -> tuple[str, str]:
    """``(image family a model takes, "")``, or ``("", why it takes none)``."""
    name = model.strip().upper()
    if name.startswith(("M4300", "M4350")):
        return name[:5], ""
    ports = re.match(r"M4250-(\d+)", name)
    if ports and int(ports[1]) <= 16:
        return "M4250L", ""
    if ports:
        return "", "The image file name of an M4250 with 24 ports or more is not confirmed"
    return "", f"This model is not supported by the upgrade tool: {model}"


def _error_line(output: str) -> str:
    match = _ERROR.search(output or "")
    return match.group(0).strip() if match else ""


def _no_success(output: str, success: re.Pattern[str], what: str) -> str:
    """Why ``output`` does not show that ``what`` worked, or ``""``."""
    text = (output or "").strip()
    if not _error_line(text) and success.search(text) and not _QUESTION.search(text):
        return ""
    return f"{what} did not report success: {text[-300:] or 'no reply'}"


def _answer(output: str, expected: re.Pattern[str]) -> UpgradeAnswer | None:
    """ "y" to the one question expected; any other is not answered."""
    text = (output or "").rstrip()
    if expected.search(text):
        return UpgradeAnswer("y")
    if _QUESTION.search(text):
        return UpgradeAnswer("", f"Unexpected question: {text.splitlines()[-1].strip()[:200]}")
    return None


def _free_bytes(listing: str) -> int | None:
    match = _BYTES_FREE.search(listing or "")
    return int(match[1]) if match else flash_free_bytes(listing)


def _members(output: str) -> list[tuple[str, str, str]]:
    """``(unit, status, code version or "")`` of each ``show switch`` row; a
    row whose status is not a known one has status ``""``."""
    rows = []
    for unit, rest in _SWITCH_ROW.findall(output or ""):
        status = _MEMBER_STATUS.search(f" {rest}")
        last = rest.split()[-1] if rest else ""
        rows.append((unit, status[1] if status else "", last if _RELEASE.fullmatch(last) else ""))
    return rows


def _stack_problems(output: str, model: str | None = None) -> list[str]:
    """What in ``show switch`` keeps a stack from being healthy. A switch
    that does not know the command (M4250) is not a stack. An M4300 or M4350
    can be one, so there a rejected command leaves the members unread."""
    rejected = show.command_rejected(output)
    if rejected and not (model and _family(model)[0] in ("M4300", "M4350")):
        return []
    rows = [] if rejected else _members(output)
    if not rows:
        return ["The stack members could not be read (show switch)"]
    return [f"Stack unit {unit} is {status or 'in an unknown state'}" for unit, status, _ in rows if status != "OK"]


@register_driver
class NetgearManagedDriver(Driver):
    device_types = ("netgear_prosafe",)
    vendor = "netgear"
    display_name = "Netgear managed switch"
    show_commands = show.NETGEAR
    template_platform = "broadcom_icos"
    image_platform = "netgear_prosafe"

    # ── Upgrade: releases and images ──

    def upgrade_claims_file(self, filename: str) -> bool:
        return bool(_CLAIMED.fullmatch(filename))

    def upgrade_image_version(self, filename: str) -> str | None:
        match = _IMAGE_NAME.fullmatch(filename)
        return match[2] if match else None

    def upgrade_running_version(self, output: str) -> str | None:
        release = parse_show_version(output).software_version or ""
        return release if _RELEASE.fullmatch(release) else None

    def upgrade_release_matches(self, running: str | None, target: str | None) -> bool:
        return bool(running) and running == target

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        family, unsupported = _family(model) if model else ("", "")
        if unsupported:
            return unsupported
        match = _IMAGE_NAME.fullmatch(filename)
        if not match or len(filename) > _IMAGE_NAME_MAX:
            return (
                "The image name is not a Netgear image: expected <family>-v<a.b.c.d>.stk of at most "
                f"{_IMAGE_NAME_MAX} characters"
            )
        if match[1] not in ("M4250L", "M4300", "M4350"):
            return f"Images of the {match[1]} family are not supported by the upgrade tool"
        if family and match[1] != family:
            return f"This model takes an image of the {family} family, not {match[1]}"
        return ""

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        if issu:
            return "These switches have no in-service upgrade"
        if model and (unsupported := _family(model)[1]):
            return unsupported
        for name, release in (("running", running), ("target", target)):
            if not release or not _RELEASE.fullmatch(release):
                return f"The {name} release could not be read"
        if [int(p) for p in str(target).split(".")] < [int(p) for p in str(running).split(".")]:
            return f"{target} is older than the running {running}: the upgrade tool does not downgrade"
        return ""

    def upgrade_sign_in_problem(self, running: str | None, target: str | None, model: str | None = None) -> str:
        if not model or _family(model)[0] != "M4300" or not _crosses(running, target, _M4300_PASSWORDS):
            return ""
        return (
            f"From {running} to {target} the M4300 does not keep user, line and enable passwords stored as salted "
            "MD5, nor SNMPv3 MD5 and SHA passwords. Have console access, check them, then set the campaign option "
            '"I have checked that sign-in passwords survive this upgrade"'
        )

    def upgrade_release_warnings(
        self, running: str | None, target: str | None, filename: str, model: str | None = None
    ) -> list[str]:
        policy = _PASSWORD_POLICY.get(_family(model)[0]) if model else None
        if not policy or not _crosses(running, target, policy):
            return []
        return [
            f"From {'.'.join(map(str, policy))} on, a password that does not meet the switch's policy must be replaced "
            "at the first sign-in. Plexus cannot sign in until that is done"
        ]

    # ── Upgrade: storage check ──

    def upgrade_boot_vars_show_command(self) -> str:
        return "show bootvar"

    def parse_boot_vars(self, output: str) -> dict:
        """``{"units": {unit: {"images": {slot: version}, "current", "next"}},
        "current", "next"}``, or ``{}`` unless every row of the table is read
        and the units agree on both slots."""
        lines = (output or "").splitlines()
        start = next((i for i, line in enumerate(lines) if _BOOTVAR_HEADER.fullmatch(line)), None)
        if start is None:
            return {}
        units: dict[int, dict] = {}
        for line in lines[start + 1 :]:
            if not line.strip("- \t"):
                continue
            row = _BOOTVAR_ROW.fullmatch(line)
            if not row or int(row[1]) in units:
                return {}
            unit, first, second, current, following = row.groups()
            if not all(_RELEASE.fullmatch(v) or v.lower() == "none" for v in (first, second)):
                return {}
            units[int(unit)] = {"images": {"image1": first, "image2": second}, "current": current, "next": following}
        agreed = {(u["current"], u["next"]) for u in units.values()}
        if len(agreed) != 1:
            return {}
        current, following = agreed.pop()
        return {"units": units, "current": current, "next": following}

    def upgrade_backup_slot(self, state: dict) -> str:
        # With another image selected than the one running, "the other slot"
        # would be the running release.
        if not state or state["current"] != state["next"]:
            return ""
        return _other(state["next"])

    def upgrade_unit_slot_problem(self, state: dict, slot: str, target: str) -> str:
        slot = _slot(slot)
        if not state:
            return "The boot images could not be read"
        wrong = [
            f"unit {unit} has {values['images'][slot]}"
            for unit, values in state["units"].items()
            if values["images"][slot] != target
        ]
        return f"{slot} does not hold {target}: {', '.join(wrong)}. Run Transfer" if wrong else ""

    def upgrade_overwrite_refusal(self, path: str, state: dict | None) -> str:
        slot = _slot(path)
        if not state:
            return "The boot images could not be read, so nothing is copied"
        if slot in (state["current"], state["next"]):
            return f"{slot} is the running or selected image; it is never overwritten"
        return ""

    def upgrade_storage_commands(self, *, dual_supervisor: bool = False, members: int = 1) -> list[str]:
        return ["show bootvar", "dir"]

    def upgrade_storage_needed(self, image_size: int, *, on_device: bool = False) -> int:
        return 0 if on_device else image_size + -(-image_size // 10)

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        """``needed_bytes``: of ``upgrade_storage_needed``. The backup image
        is replaced, so its size counts as free. A listing without a free
        figure passes: the switch rejects a copy that does not fit."""
        state = self.parse_boot_vars(outputs.get("show bootvar", ""))
        if not state or len(state["units"]) < members:
            return "The boot images could not be read (show bootvar)"
        listing = outputs.get("dir", "")
        free = _free_bytes(listing)
        if show.command_rejected(listing) or (
            free is None and all(self.parse_image_size(listing, slot) is None for slot in _SLOTS)
        ):
            return "The flash listing could not be read (dir)"
        if free is None:
            return ""
        free += self.parse_image_size(listing, _other(state["next"])) or 0
        if free >= needed_bytes:
            return ""
        return (
            f"Not enough free space in flash: {free // _MB} MB with the backup image, "
            f"{-(-needed_bytes // _MB)} MB needed. Plexus deletes nothing"
        )

    def parse_image_size(self, output: str, filename: str) -> int | None:
        return next((int(size) for size, name in _DIR_FILE.findall(output or "") if name == filename), None)

    # ── Upgrade: transfer and image check ──

    def upgrade_transfer_method(self, model: str) -> str:
        family, unsupported = _family(model)
        if unsupported:
            raise DriverInputError(unsupported)
        return "tftp" if family == "M4300" else "scp"

    def upgrade_transfer_show_command(self) -> str:
        # No show command for the SCP server is confirmed: its configuration line is read.
        return self.capture_running_config_command()

    def parse_transfer_problem(self, output: str) -> str:
        if re.search(r"^\s*ip scp server enable\s*$", output or "", re.MULTILINE):
            return ""
        if not (output or "").strip() or show.command_rejected(output):
            return "Whether the SCP server is on could not be read"
        return "The SCP server is off (ip scp server enable)"

    def upgrade_scp_server_commands(self, *, enable: bool) -> list[str]:
        return ["configure", f"{'' if enable else 'no '}ip scp server enable", "exit"]

    def upgrade_pull_copy_command(self, server_url: str, image_name: str, slot: str) -> str:
        if not _SERVER_URL.fullmatch(server_url):
            raise DriverInputError("The image server must be a tftp:// address of a host and folder")
        if problem := self.upgrade_image_problem(image_name):
            raise DriverInputError(problem)
        return f"copy {server_url.rstrip('/')}/{image_name} {_slot(slot)}"

    def upgrade_pull_copy_prompt(self, output: str) -> UpgradeAnswer | None:
        return _answer(output, _COPY_CONFIRM)

    def parse_pull_copy_problem(self, output: str) -> str:
        return _no_success(output, _COPY_DONE, "The copy")

    def upgrade_image_verify_command(self, slot: str, model: str) -> str:
        if self.upgrade_transfer_method(model) == "tftp":
            raise DriverCapabilityError("The M4300 has no image verify command")
        return f"image verify {_slot(slot)}"

    def parse_image_verify_problem(self, output: str) -> str:
        return _no_success(output, _SUCCESS, "image verify")

    # ── Upgrade: prestage ──

    def upgrade_advisory_show_commands(self) -> list[str]:
        return ["dir", "show switch"]

    def parse_upgrade_advisories(self, outputs: dict[str, str]) -> list[str]:
        warnings = []
        if _free_bytes(outputs.get("dir", "")) is None:
            warnings.append("Free space in flash could not be read; the switch rejects a copy that does not fit")
        if len(_members(outputs.get("show switch", ""))) > 1:
            warnings.append("This is a stack: the reload restarts every member at once")
        return warnings

    def parse_save_problem(self, output: str) -> str:
        return _no_success(output, _SAVED, "write memory")

    # ── Upgrade: activate and reload ──

    def upgrade_reload_blockers(self, outputs: dict[str, str], *, model: str | None = None) -> list[str]:
        return _stack_problems(outputs.get("show switch", ""), model)

    def upgrade_boot_image_commands(self, image_path: str, *, dual_supervisor: bool = False) -> BootImageCommands:
        # Without a unit number it applies to every stack member.
        return BootImageCommands([f"boot system {_slot(image_path)}"], False)

    def upgrade_boot_commands(self, image_path: str, *, previous_image: str, router: bool, stacked: bool) -> list[str]:
        return self.upgrade_boot_image_commands(image_path).commands

    def upgrade_boot_problem(self, image_path: str, state: dict | None) -> str:
        slot = _slot(image_path)
        if not state:
            return "The boot images could not be read"
        return "" if state["next"] == slot else f"show bootvar reports {state['next']} as next-active, not {slot}"

    def upgrade_bootcode_command(self) -> str:
        return "update bootcode"

    def parse_bootcode_problem(self, output: str) -> str:
        return _no_success(output, _SUCCESS, "update bootcode")

    def upgrade_reload_command(self) -> str:
        return "reload"

    def upgrade_reload_commands(self, *, dual_supervisor: bool = False) -> list[str]:
        return [self.upgrade_reload_command()]

    def upgrade_reload_reply(self, output: str) -> str | None:
        return "y" if _RELOAD_CONFIRM.search((output or "").rstrip()) else None

    def upgrade_activate_prompt(self, output: str, *, issu: bool = False) -> UpgradeAnswer | None:
        return _answer(output, _RELOAD_CONFIRM)

    def upgrade_activate_failure(self, output: str) -> str:
        return _error_line(output)

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False) -> list[str]:
        """The order of the activate. A caller sends them one at a time and
        reads ``show bootvar`` and each reply before the next."""
        if issu:
            raise DriverCapabilityError("These switches have no in-service (ISSU) upgrade")
        return [
            *self.save_config_commands(),
            *self.upgrade_boot_image_commands(image_path).commands,
            self.upgrade_bootcode_command(),
            self.upgrade_reload_command(),
        ]

    # ── Upgrade: verify ──

    def upgrade_member_count(self, outputs: dict[str, str]) -> int:
        """From ``show switch``; 1 for a switch that is not stacked."""
        return max(1, len(_members(outputs.get("show switch", ""))))

    def upgrade_members_commands(self, *, members: int = 1) -> list[str]:
        return ["show bootvar", "show switch"]

    def upgrade_members_problem(self, outputs: dict[str, str], target: str, *, members: int = 1) -> str:
        state = self.parse_boot_vars(outputs.get("show bootvar", ""))
        if not state:
            return "The boot images could not be read (show bootvar)"
        if len(state["units"]) < members:
            return f"show bootvar lists {len(state['units'])} of {members} units"
        if state["current"] != state["next"]:
            return f"{state['next']} is selected for the next boot but {state['current']} is running"
        if problem := self.upgrade_unit_slot_problem(state, state["current"], target):
            return problem
        output = outputs.get("show switch", "")
        problems = _stack_problems(output)
        if show.command_rejected(output):
            return "" if members == 1 else "The stack members could not be read (show switch)"
        rows = _members(output)
        if len(rows) < members:
            problems.append(f"show switch lists {len(rows)} of {members} units")
        problems += [
            f"Stack unit {unit} runs {version or 'an unread release'}, not {target}"
            for unit, status, version in rows
            if status == "OK" and version != target
        ]
        return "; ".join(problems)

    def upgrade_unsettled_advice(self, running_version: str, timer: str) -> str:
        return (
            f"This platform keeps {running_version} without a commit, and no timer rolls it back. Check the switch, "
            "then run Verify."
        )

    # ── Upgrade: commit and rollback ──

    def upgrade_commit_command(self) -> str:
        # The selected image stays at every later reload: nothing to commit.
        return ""

    def upgrade_named_boot_image(self, state: dict | None) -> str:
        return state["next"] if state else ""

    def upgrade_restore_boot_commands(
        self, previous_image: str, previous_boot: str = "", *, router: bool, stacked: bool
    ) -> list[str]:
        return self.upgrade_boot_image_commands(previous_boot or previous_image).commands

    def upgrade_boot_restored(self, state: dict | None, previous_image: str, previous_boot: str) -> bool:
        return state is not None and state.get("next") == _slot(previous_boot or previous_image)

    def upgrade_rollback_steps(self, previous_image: str, *, router: bool, stacked: bool) -> list[str]:
        """By hand. ``previous_image``: the slot with the previous release."""
        restore = self.upgrade_restore_boot_commands(previous_image, router=router, stacked=stacked)
        return [*restore, self.upgrade_bootcode_command(), self.upgrade_reload_command()]

    def route_table_commands(self) -> RouteTableCommands:
        # No summary command is read: the table is read at each collection.
        # The M4250 / M4300 have one routing table; a VRF of an M4500 is not read.
        return RouteTableCommands(None, "show ip route", None)

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def capture_full_config_command(self) -> str:
        return "show running-config all"

    def save_config_commands(self) -> list[str]:
        # Without ``confirm`` the switch asks "Are you sure you want to save? (y/n)".
        return ["write memory confirm"]

    def mac_table_show_command(self) -> str:
        return "show mac-addr-table"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        rows = []
        for row in parsed_rows or []:
            status = _row_value(row, "status").lower()
            if status in _OWN_MAC_STATUSES:
                continue
            rows.append(
                {**row, "port": _row_value(row, "interface"), "type": "static" if status == "static" else "dynamic"}
            )
        return self._parse_cisco_style_mac_rows(rows)

    def vlan_show_command(self) -> str:
        return "show vlan brief"

    def parse_vlans(self, rows: list[dict]) -> list[dict]:
        # The third column is how the VLAN was made (Default, Static), not a state.
        return [{**vlan, "state": "active"} for vlan in self._parse_cisco_style_vlan_rows(rows)]

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        # ISDP is the switch's CDP: it hears Cisco devices and is stored as CDP.
        # The LLDP summary has no management address, so a neighbor is matched by its name.
        return [("cdp", "show isdp neighbors"), ("lldp", "show lldp remote-device all")]

    def parse_neighbors(self, protocol: str, rows: list[dict]) -> list[dict]:
        if protocol == "lldp":
            # A port without a neighbor is printed too, as its name alone;
            # the chassis id is not a name to fall back to.
            rows = [
                {k: v for k, v in row.items() if k != "chassis_id"}
                for row in rows or []
                if _row_value(row, "neighbor_name")
            ]
        return self._parse_neighbor_rows(protocol, rows)

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # Not filtered with ``| include``: older releases have no output filters.
        return "show version"

    def parse_serial_number(self, output: str) -> str | None:
        match = _SERIAL.search(output or "")
        return match.group(1) if match else None


@register_driver
class NetgearSmartSwitchDriver(Driver):
    """A Netgear smart switch: SNMP and ICMP only (see the module docstring).
    Every command capability keeps the raising default."""

    device_types = ("netgear_smart",)
    vendor = "netgear"
    display_name = "Netgear smart switch"
    cli = False


@register_driver
class NetgearAccessPointDriver(Driver):
    """A Netgear access point: SNMP and ICMP only."""

    device_types = ("netgear_ap",)
    vendor = "netgear"
    display_name = "Netgear access point"
    cli = False
