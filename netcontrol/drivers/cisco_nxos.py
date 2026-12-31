"""Cisco NX-OS driver (Flexible NetFlow, requires ``feature netflow``)."""

from __future__ import annotations

import re
from typing import NamedTuple

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    CiscoShowInventory,
    CiscoStyleTables,
    Driver,
    DriverInputError,
    NetflowConfig,
    RouteTableCommands,
    UpgradeAnswer,
    flash_free_bytes,
    register_driver,
)
from netcontrol.drivers.nxos_tables import (
    nxos_environment,
    nxos_module_rows,
    nxos_redundancy,
    nxos_stack,
    nxos_vpc,
)
from netcontrol.drivers.show_commands import command_rejected
from netcontrol.drivers.show_inventory import is_supervisor
from netcontrol.drivers.show_version import parse_show_version

# ── Releases and image names ────────────────────────────────────────────────


class _Release(NamedTuple):
    """An NX-OS release in the order releases are compared: ``10.6(3s)`` is
    (10, 6, 3, "s", "", 0, ""), ``7.0(3)I7(9)`` is (7, 0, 3, "", "I7", 9, "")."""

    major: int
    minor: int
    maintenance: int
    letters: str = ""
    train: str = ""
    rebuild: int = 0
    rebuild_letters: str = ""

    def __str__(self) -> str:
        train = f"{self.train}({self.rebuild}{self.rebuild_letters})" if self.train else ""
        return f"{self.major}.{self.minor}({self.maintenance}{self.letters}){train}"


_NUMBER = "[0-9]{1,4}"
# As ``show version`` prints it. A train letter behind it (``10.6(2)F``) is
# not part of the release.
_SHOWN_RELEASE = re.compile(
    rf"({_NUMBER})\.({_NUMBER})\(({_NUMBER})([a-z]{{0,2}})\)(?:([A-Z][0-9]{{1,2}})\(({_NUMBER})([a-z]{{0,2}})\))?[FM]?"
)
# As a file name spells it: ``10.6.2.F``, ``9.3.16``, ``7.0.3.I7.9``.
_FILE_RELEASE = (
    rf"({_NUMBER})\.({_NUMBER})\.({_NUMBER})([a-z]{{0,2}})"
    rf"(?:\.([A-Z][0-9]{{1,2}})\.({_NUMBER})([a-z]{{0,2}}))?(?:\.[FM])?"
)
_IMAGE_NAME = re.compile(rf"(nxos64-cs|nxos64-msll|nxos64-s1|nxos64-s1-dpu|nxos64-msx|nxos)\.{_FILE_RELEASE}\.bin")
_EPLD_NAME = re.compile(rf"n9000-epld\.{_FILE_RELEASE}\.img")
_IMAGE_PATH = re.compile(r"bootflash:(?:/|///)?([A-Za-z0-9][A-Za-z0-9._-]*)")

# The image prefixes a model takes, first match wins. The model is spelled
# without ``N9K-`` and the letter before its number.
_MODEL_PREFIXES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"9364E-SG2|98[0-9]{2}(?![0-9])"), ("nxos64-s1",)),
    (re.compile(r"(?:9324C|9348Y2C6D)-SE1U"), ("nxos64-s1-dpu",)),
    (re.compile(r"9164E-NS4"), ("nxos64-msx",)),
    (re.compile(r"(?:95[0-9]{2}|X9).*-R[X2]?$"), ("nxos64-msll",)),
    # The chassis name of a 9500 does not say whether it holds -R cards.
    (re.compile(r"95[0-9]{2}(?![0-9])"), ("nxos64-cs", "nxos64-msll", "nxos")),
    (re.compile(r"9[23][0-9]{2,}"), ("nxos64-cs", "nxos")),
)

# From this release the EPLDs are inside the NX-OS image.
_EPLD_IN_IMAGE = (10, 5, 3)


def _release(groups: tuple[str | None, ...]) -> _Release:
    major, minor, maintenance, letters, train, rebuild, rebuild_letters = groups
    return _Release(
        int(major or 0),
        int(minor or 0),
        int(maintenance or 0),
        letters or "",
        train or "",
        int(rebuild or 0),
        rebuild_letters or "",
    )


def _shown_release(text: str | None) -> _Release | None:
    found = _SHOWN_RELEASE.fullmatch(str(text or "").strip())
    return _release(found.groups()) if found else None


def _image_release(filename: str) -> _Release | None:
    found = _IMAGE_NAME.fullmatch(filename)
    return _release(found.groups()[1:]) if found else None


def _epld_release(filename: str) -> _Release | None:
    found = _EPLD_NAME.fullmatch(filename)
    return _release(found.groups()) if found else None


def _checked_path(path: str, *, epld: bool = False) -> str:
    """``path`` when it names an image file on the bootflash and nothing
    else. Every upgrade command is built from what this returns."""
    found = _IMAGE_PATH.fullmatch(path)
    name = found.group(1) if found else ""
    release = _image_release(name)
    if epld:
        accepted = _epld_release(name) is not None or (release is not None and release[:3] >= _EPLD_IN_IMAGE)
    else:
        accepted = release is not None
    if not accepted:
        kind = "an EPLD image, or an NX-OS image from 10.5(3) on," if epld else "an NX-OS image"
        raise DriverInputError(f"{path[:120]!r} is not the path of {kind} on bootflash:")
    return path


# ── Install output ──────────────────────────────────────────────────────────

_INSTALL_QUESTION = re.compile(
    r"Do you want to continue with the installation\s*\(y/n\)\s*\??\s*(?:\[\w*\])?$", re.IGNORECASE
)
_EPLD_QUESTION = re.compile(r"Do you want to continue\s*\(y/n\)\s*\??\s*(?:\[\w*\])?$", re.IGNORECASE)
# Any other question left waiting: ``(y/n)``, ``[yes/no]:``, ``...?``, a login or a pager.
_CHOICE = re.compile(r"[(\[](y/n|yes/no)[)\]]\s*[?:]?\s*(?:\[\w*\])?\s*[?:]?$", re.IGNORECASE)
_OPEN_QUESTION = re.compile(
    r"\?\s*(?:\[[^\]]*\])?\s*:?$|\b(?:password|passphrase|login|username)\s*:$|--\s*More\s*--", re.I
)

_INSTALL_FAILED = re.compile(
    r"\bInstall has failed\b|\bPre-upgrade check\b.*\bfailed\b|\bno space left\b|"
    r"\b(?:not enough|insufficient)\b.*\bspace\b",
    re.IGNORECASE,
)
_INSTALL_DONE = re.compile(r"\bInstall has been successful\b", re.IGNORECASE)
_INSTALL_RUNNING = re.compile(
    r"^(?!.*\b(?:no|not)\b).*\b(?:on-?going install(?:ation)?|install(?:ation)?(?: all)?(?: is)? in progress)\b",
    re.IGNORECASE,
)
# "No install all failed previously.": the whole line says that no install
# failed. The exact wording is unconfirmed, so any other line that starts with
# "No" ("No space left on device") is taken as a reason and shown.
_NO_FAILED_INSTALL = re.compile(
    r"no(?=.*\bfail)(?:[\s-]+(?:previous(?:ly)?|prior|last|recent|install(?:ation)?s?|upgrades?|all|has|have|been|"
    r"is|was|were|fail(?:ed|ures?)|reasons?|recorded|reported|logged|found|available|to|report|display|show))+[\s.!]*",
    re.IGNORECASE,
)

_IMPACT_HEADER = re.compile(r"^\s*Module\s+bootable\s+Impact\s+Install-type\s+Reason\s*$", re.IGNORECASE)
_IMPACT_ROW = re.compile(r"^\s*(\d+)\s+(yes|no)\s+(\S+)\s+(\S+)(?:\s+(\S.*?))?\s*$", re.IGNORECASE)
_EPLD_HEADER = re.compile(r"^\s*Module\s+Type\s+Upgradable\s+Impact\s+Reason\s*$", re.IGNORECASE)
_EPLD_ROW = re.compile(r"^\s*(\d+)\s+(\S.*?)\s+(yes|no)\s+(\S+)(?:\s+(\S.*?))?\s*$", re.IGNORECASE)
_EPLD_VERSION_HEADER = re.compile(r"^\s*Module\s+Type\s+EPLD\s+Running-Version\s+New-Version\s+Upg-Required", re.I)
_EPLD_VERSION_ROW = re.compile(r"^\s*(\d+)\s+(\S+)\s+(\S.*?)\s+(\S+)\s+(\S+)\s+(yes|no)\s*$", re.IGNORECASE)
_EPLD_RESULT_HEADER = re.compile(r"^\s*Module\s+Type\s+Upgrade-Result\s*$", re.IGNORECASE)
_EPLD_RESULT_ROW = re.compile(r"^\s*(\d+)\s+(\S.*?)\s{2,}(\S.*?)\s*$")

_ENVIRONMENT_BAD = re.compile(r"fail|fault|not-ok|shut|powered-dn|bad", re.IGNORECASE)


def _lines(output: str | None) -> list[str]:
    """The lines of a session's output, a progress bar's redraws as lines of their own."""
    return re.split(r"\r*\n|\r", output or "")


def _last_table(
    output: str | None, header: re.Pattern[str], row: re.Pattern[str]
) -> tuple[list[tuple[str, ...]], list[str]]:
    """The rows of the last table under ``header``, and the lines of it that
    start with a module number but could not be read. An indented line under a
    row goes on with that row's last column."""
    rows: list[tuple[str, ...]] = []
    unread: list[str] = []
    inside = False
    for line in _lines(output):
        if header.match(line):
            rows, unread, inside = [], [], True
        elif not inside or line.strip().startswith("--"):
            continue
        elif found := row.match(line):
            rows.append(tuple((value or "").strip() for value in found.groups()))
        elif re.match(r"\s*\d", line):
            unread.append(line.strip())
        elif rows and line[:1].isspace() and line.strip():
            rows[-1] = (*rows[-1][:-1], f"{rows[-1][-1]} {line.strip()}".strip())
        else:
            inside = False
    return rows, unread


def _text(output: str | None) -> str:
    """The reply on one line, as a message quotes it."""
    return " ".join((output or "").split())[:1000]


def _waiting(output: str) -> str:
    """The last line of ``output``: where a question that waits stands."""
    return next((line.strip() for line in reversed(_lines(output)) if line.strip()), "")


def _asked_twice(output: str) -> bool:
    """Whether a go-ahead was asked for before: one is given only once."""
    return sum("do you want to continue" in line.lower() for line in _lines(output)) > 1


def _other_question(line: str) -> UpgradeAnswer | None:
    """The answer to a question the driver does not know: no, where it can
    be answered with no, and nothing at all where it cannot."""
    reason = f"The switch asked something Plexus does not answer: {line[:300]}"
    if choice := _CHOICE.search(line):
        return UpgradeAnswer("n" if choice.group(1).lower() == "y/n" else "no", reason)
    return UpgradeAnswer("", reason) if _OPEN_QUESTION.search(line) else None


def _feature_states(output: str) -> dict[str, list[str]]:
    """Feature -> the state of each instance, from ``show feature``."""
    states: dict[str, list[str]] = {}
    for line in _lines(output):
        if found := re.match(r"^\s*(\S+)\s+\d+\s+(enabled|disabled)\b", line, re.IGNORECASE):
            states.setdefault(found[1].lower().replace("-", ""), []).append(found[2].lower())
    return states


def _mac(text: str) -> str:
    """A MAC address as twelve hex digits, or ``""``. One that is all zeros
    names no switch."""
    digits = re.sub(r"[:.\-]", "", text.strip().lower())
    return digits if re.fullmatch(r"[0-9a-f]{12}", digits) and int(digits, 16) else ""


@register_driver
class CiscoNXOSDriver(CiscoShowInventory, CiscoStyleTables, Driver):
    # Netmiko exposes both ssh and non-ssh transports under separate
    # device_type strings; both map to the same NX-OS syntax here.
    device_types = ("cisco_nxos", "cisco_nxos_ssh")
    vendor = "cisco"
    display_name = "Cisco NX-OS"
    show_commands = show.CISCO_NXOS

    def route_table_commands(self) -> RouteTableCommands:
        # NX-OS spells the all-VRFs form ``vrf all`` (IOS: ``vrf *``).
        return RouteTableCommands("show ip route summary", "show ip route", "show ip route vrf all")

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        cmds = [
            "feature netflow",
            f"flow record {cfg.record_name}",
            " match ipv4 source address",
            " match ipv4 destination address",
            " match transport source-port",
            " match transport destination-port",
            " match ip protocol",
            " collect counter bytes",
            " collect counter packets",
            " collect timestamp sys-uptime first",
            " collect timestamp sys-uptime last",
            "exit",
            f"flow exporter {cfg.exporter_name}",
            f" destination {cfg.collector_ip}",
            f" transport udp {cfg.collector_port}",
            " version 9",
            " source loopback0",
            "exit",
            f"flow monitor {cfg.monitor_name}",
            f" record {cfg.record_name}",
            f" exporter {cfg.exporter_name}",
            "exit",
        ]
        if cfg.sampling_rate > 1:
            cmds += [
                f"sampler {cfg.sampler_name}",
                f" mode 1 out-of {cfg.sampling_rate}",
                "exit",
            ]
        for intf in cfg.interfaces:
            cmds.append(f"interface {intf}")
            cmds.append(f" ip flow monitor {cfg.monitor_name} input")
            if cfg.sampling_rate > 1:
                cmds.append(f" ip flow monitor {cfg.monitor_name} sampler {cfg.sampler_name}")
            cmds.append("exit")
        return cmds

    def netflow_verify_command(self) -> str:
        return "show flow exporter PLEXUS-EXPORT"

    def capture_running_config_command(self) -> str:
        return "show running-config"

    def capture_full_config_command(self) -> str:
        return "show running-config all"

    def save_config_commands(self) -> list[str]:
        # NX-OS doesn't accept "write memory" - the canonical save command
        # is the explicit copy form.
        return ["copy running-config startup-config"]

    def mac_table_show_command(self) -> str:
        # NX-OS uses the same verb as IOS/IOS-XE; the textfsm template
        # ``cisco_nxos_show_mac_address-table`` returns the same columns
        # the cisco-style normaliser expects.
        return "show mac address-table"

    def parse_mac_table(self, parsed_rows: list[dict]) -> list[dict]:
        return self._parse_cisco_style_mac_rows(parsed_rows)

    def vlan_show_command(self) -> str:
        return "show vlan brief"

    def interface_status_show_command(self) -> str:
        # NX-OS spells it ``interface`` (singular), as its templates do.
        return "show interface status"

    def interface_detail_show_command(self) -> str:
        return "show interface"

    def interface_switchport_show_command(self) -> str:
        return "show interface switchport"

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        return [("cdp", "show cdp neighbors detail"), ("lldp", "show lldp neighbors detail")]

    def snmpv3_show_existing_command(self) -> str:
        # NX-OS accepts the same include-style filter as IOS/XE.
        return "show running-config | include snmp-server"

    def snmpv3_engine_id_show_command(self) -> str:
        # NX-OS persists the SNMP engine ID across reloads automatically
        # and does not expose a configurable ``snmp-server engineID
        # local`` knob.  Returning an empty string signals the playbook
        # to skip the engine-ID pin step entirely on this platform.
        return ""

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        # Counterpart to the empty show-command above.  Pinning is a no-op
        # on NX-OS because the engine ID is already stable.
        return ""

    def snmpv3_verify_users_command(self) -> str:
        return "show snmp user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # NX-OS labels the chassis serial "Processor Board ID" in show
        # version output (not "System Serial Number" like IOS/XE), so the
        # include filter has to match that phrase instead.
        return 'show version | include "Processor Board ID"'

    def parse_serial_number(self, output: str) -> str | None:
        # Typical NX-OS line: "Processor Board ID FOX1234ABCD"
        # Note: NX-OS uses a space after the label, not a colon - parser
        # has to handle both the "Label: VALUE" and "Label VALUE" shapes.
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith("Processor Board ID"):
                # Strip the label prefix and any optional colon/whitespace.
                tail = stripped[len("Processor Board ID") :].lstrip(": ").strip()
                if tail:
                    return tail
        return None

    # ── Software upgrade ───────────────────────────────────────────────────
    #
    # ``docs/superpowers/specs/2026-12-21-upgrade-cisco-nxos-design.md``.
    # ``install all nxos <image>`` checks the image, asks, sets the boot
    # variables, copies the image to a standby supervisor and reloads. There
    # is no add step (``upgrade_install_add_command`` stays raising) and no
    # commit, so nothing can be held. Output layouts the design marks
    # Unconfirmed are read strictly: a reply that is not recognised is never
    # taken for a go-ahead.

    image_platform = "nxos"
    epld_image_platform = "nxos_epld"
    image_filesystem = "bootflash:"

    # Releases and image names

    def upgrade_claims_file(self, filename: str) -> bool:
        return filename.lower().startswith(("nxos", "n9000-epld"))

    def upgrade_image_version(self, filename: str) -> str | None:
        release = _image_release(filename)
        return str(release) if release else None

    def upgrade_running_version(self, output: str) -> str | None:
        # Not every version text will do: the licence lines of ``show
        # version`` hold a "Version 2.1" of their own.
        facts = parse_show_version(output)
        release = _shown_release(facts.software_version) if facts.os_device_type == "cisco_nxos" else None
        return str(release) if release else None

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        found = _IMAGE_NAME.fullmatch(filename)
        if not found:
            return (
                f"{filename[:120]!r} is not the name of an NX-OS image, such as nxos64-cs.10.6.2.F.bin. "
                "EPLD images and software maintenance updates cannot be installed as one"
            )
        name = re.sub(r"^(?:NEXUS\s*|N9K-)*(?:[CN](?=9))?", "", (model or "").strip().upper())
        for pattern, prefixes in _MODEL_PREFIXES:
            if pattern.match(name):
                if found.group(1) in prefixes:
                    return ""
                return f"{filename} does not fit the {model}, which takes {' or '.join(prefixes)} images"
        return ""

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        now, then = _shown_release(running), _shown_release(target)
        if now is None or then is None:
            which = "running" if now is None else "target"
            return f"The {which} release could not be read, so the upgrade path cannot be checked"
        if issu and then < now:
            return f"{now} to {then} is a downgrade, which is never in-service; turn the ISSU option off"
        step = f"{now} to {then} is not supported by Cisco"
        if now[:2] == (10, 5) and 1 <= now.maintenance <= 3 and then[:2] == (10, 4) and then.maintenance >= 6:
            return f"{step}: go to 10.5(4)M or later first"
        if now[:3] == (10, 4, 6) and then[:2] == (10, 5) and 1 <= then.maintenance <= 3:
            return f"{step}: go to 10.5(4)M or later instead"
        if now[:3] in ((10, 4, 6), (10, 4, 7)) and then[:2] == (10, 6):
            return f"{now} to {then} meets a known defect: go to 10.5(4)M first, as Cisco recommends"
        return ""

    # Storage check

    def upgrade_standby_flash_filesystems(self) -> list[str]:
        return ["bootflash://sup-standby/"]

    def upgrade_storage_commands(self, *, dual_supervisor: bool = False, members: int = 1) -> list[str]:
        standby = self.upgrade_standby_flash_filesystems() if dual_supervisor else []
        return [f"dir {filesystem}" for filesystem in (self.image_filesystem, *standby)]

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        problems = [] if outputs else ["The free space on bootflash: was not read"]
        for command, output in outputs.items():
            filesystem = command.removeprefix("dir ")
            free = flash_free_bytes(output)
            if free is None:
                problems.append(f"The free space on {filesystem} could not be read")
            elif free <= needed_bytes:
                problems.append(
                    f"Not enough free space on {filesystem}: {free / 1024 / 1024:.0f} MB free, "
                    f"{needed_bytes / 1024 / 1024:.0f} MB needed. Delete files there that are no longer needed, "
                    "but keep an earlier image for recovery; Plexus deletes nothing"
                )
        return "; ".join(problems)

    def parse_image_size(self, output: str, filename: str) -> int | None:
        #  1980000000    Dec 21 10:00:00 2026  nxos64-cs.10.6.2.F.bin
        for words in (line.split() for line in _lines(output)):
            if len(words) > 2 and words[0].isdecimal() and words[-1] == filename:
                return int(words[0])
        return None

    # Transfer and image check

    def upgrade_transfer_show_command(self) -> str:
        return "show feature"

    def parse_transfer_problem(self, output: str) -> str:
        states = _feature_states(output).get("scpserver")
        if not states:
            return "show feature does not say whether the SCP server is on, so the image is not copied"
        if "enabled" in states:
            return ""
        return "The SCP server is off, so the image cannot be copied. Turn it on with 'feature scp-server'"

    def upgrade_checksum_show_command(self, image_path: str) -> str:
        return f"show file {_checked_path(image_path)} md5sum"

    def parse_checksum(self, output: str) -> str | None:
        digests = [line.strip().lower() for line in _lines(output) if re.fullmatch(r"\s*[0-9a-fA-F]{32}\s*", line)]
        return digests[0] if len(digests) == 1 else None

    def upgrade_compatibility_show_command(self, image_path: str) -> str:
        return f"show incompatibility-all nxos {_checked_path(image_path)}"

    def parse_compatibility_problem(self, output: str) -> str:
        # Each kind of check has a heading and its own clean line, so one
        # clean line does not speak for the others. Cisco's published output
        # ends each heading with a colon. The two known headings are accepted
        # without one; any other line without one counts as a finding.
        if command_rejected(output):
            return f"The switch refused the compatibility check: {_text(output)}"
        clean = False
        found: list[str] = []
        for line in (line.strip() for line in _lines(output)):
            if re.fullmatch(r"No incompatible configurations?\.?", line, re.IGNORECASE):
                clean = True
            elif line.strip("-= ") and not re.match(
                r"Checking\b.*:$"
                r"|Checking (?:incompatible configuration(?:\(s\)|s)?|dynamic incompatibilities)(?: for vdc '[^']*')?$"
                r"|show incompatibility-all\b",
                line,
                re.IGNORECASE,
            ):
                found.append(line)
        if found:
            return "The image does not support this configuration: " + _text(" ".join(found))
        return "" if clean else "The compatibility check gave no answer"

    def upgrade_impact_show_command(self, image_path: str, *, issu: bool = False) -> str:
        # Without the keyword the switch reports the impact of a disruptive
        # upgrade, whatever it could do in service.
        return f"show install all impact nxos {_checked_path(image_path)}" + (" non-disruptive" if issu else "")

    def parse_upgrade_impact(self, output: str) -> dict:
        rows, unread = _last_table(output, _IMPACT_HEADER, _IMPACT_ROW)
        modules = [
            {
                "module": int(module),
                "bootable": bootable.lower() == "yes",
                "impact": impact.lower(),
                "install_type": install_type,
                "reason": reason,
            }
            for module, bootable, impact, install_type, reason in rows
        ]
        return {"modules": modules, "unread": unread}

    def upgrade_impact_problem(self, output: str, *, issu: bool = False) -> str:
        if failure := self.upgrade_activate_failure(output):
            return failure
        impact = self.parse_upgrade_impact(output)
        if impact["unread"]:
            return f"The compatibility table could not be read: {_text(impact['unread'][0])}"
        if not impact["modules"]:
            return "The switch showed no compatibility table"
        problems = []
        for module in impact["modules"]:
            why = f" ({module['reason']})" if module["reason"] else ""
            if not module["bootable"]:
                problems.append(f"module {module['module']} cannot boot the image{why}")
            elif issu and module["impact"] != "non-disruptive":
                problems.append(f"module {module['module']} would be {module['impact']}, not non-disruptive{why}")
        return "The switch does not accept the upgrade: " + "; ".join(problems) if problems else ""

    # Prestage

    def upgrade_module_show_command(self) -> str:
        return "show module"

    def parse_module_state(self, output: str) -> dict:
        rows = nxos_module_rows(output or "")
        if not rows:
            return {}
        # "Mod  Sw  Hw  Slot", a table below the modules.
        software: dict[tuple[str, int], str] = {}
        kind = ""
        for words in (line.split() for line in _lines(output)):
            if words[:2] in (["Mod", "Sw"], ["Xbar", "Sw"]):
                kind = "slot" if words[0] == "Mod" else "xbar"
            elif not words:
                kind = ""
            elif kind and words[0].isdecimal() and len(words) > 1 and words[1] != "NA":
                # Spelled as ``upgrade_running_version`` spells it: the two are compared.
                if release := _shown_release(words[1]):
                    software[kind, int(words[0])] = str(release)
        modules = []
        for row in rows:
            supervisor = is_supervisor(row.card_type, row.model)
            role = {"ha-standby": "standby"}.get(row.status, row.status)
            # A system controller idles as "standby"; a supervisor does not.
            healthy = row.status in ("ok", "active", "ha-standby") or (row.status == "standby" and not supervisor)
            modules.append(
                {
                    "chassis": None,
                    "slot": row.slot,
                    "model": row.model or None,
                    "card_type": row.card_type or None,
                    "sw": software.get((row.kind, row.slot)),
                    "status": "ok" if healthy else row.status or "not readable",
                    "supervisor": supervisor,
                    "role": role if healthy and role in ("active", "standby") else None,
                }
            )
        # A fixed switch is one module, which may call itself a supervisor.
        modular = len(modules) > 1 and any(module["supervisor"] for module in modules)
        return {"modular": modular, "chassis_type": None, "modules": modules}

    def upgrade_redundancy_show_command(self) -> str:
        return "show system redundancy status"

    def parse_redundancy_state(self, output: str) -> dict:
        mode, standby = nxos_redundancy(output or "")
        return {
            "redundant": bool(standby),
            "standby_hot": standby.lower() == "ha standby",
            "hardware_mode": None,
            "operating_mode": mode.lower() or None,
            "peer_state": standby or None,
        }

    def upgrade_environment_show_commands(self) -> list[str]:
        return ["show environment"]

    def parse_environment_state(self, outputs: dict[str, str]) -> dict:
        states = [item for output in outputs.values() for item in nxos_environment(output or "").items()]
        return {"problems": [f"{name} is {status}" for name, status in states if _ENVIRONMENT_BAD.search(status)]}

    def upgrade_resources_show_command(self) -> str:
        return "show system resources"

    def parse_resources(self, output: str) -> dict[str, float | None]:
        # CPU states  :   5.00% user,   2.50% kernel,   92.50% idle
        # Memory usage:   24000000K total,   9000000K used,   15000000K free
        cpu = re.search(r"^\s*CPU states\s*:.*?([\d.]+)%\s*idle", output or "", re.MULTILINE | re.IGNORECASE)
        memory = re.search(
            r"^\s*Memory usage\s*:\s*(\d+)K\s+total,\s*(\d+)K\s+used", output or "", re.MULTILINE | re.IGNORECASE
        )
        total = int(memory.group(1)) if memory else 0
        return {
            "cpu_pct": round(100 - float(cpu.group(1)), 1) if cpu else None,
            "memory_pct": round(100 * int(memory.group(2)) / total, 1) if memory and total else None,
        }

    def upgrade_session_show_command(self) -> str:
        return "show configuration session summary"

    def parse_session_problem(self, output: str) -> str:
        if re.search(r"\bno (?:active |open )?(?:config(?:uration)? )?sessions?\b", output or "", re.IGNORECASE):
            return ""
        return "A configuration session is open, or the switch did not say that none is: " + (
            _text(output) or "no reply"
        )

    def parse_save_problem(self, output: str) -> str:
        if re.search(r"\bcopy complete\b", output or "", re.IGNORECASE):
            return ""
        return "The running configuration was not saved: " + (_text(output) or "no reply")

    # Activate and reload

    def upgrade_supports_issu(self) -> bool:
        return True

    def upgrade_issu_show_commands(self) -> list[str]:
        return ["show boot", "show feature", "show spanning-tree issu-impact", "show boot mode"]

    def parse_issu_problems(self, outputs: dict[str, str]) -> list[str]:
        # How the spanning tree and boot mode replies read is unconfirmed:
        # the operator sees them and the impact table decides.
        problems = []
        # "Boot POAP Disabled", once for the running boot and once for the next.
        states = re.findall(
            r"^[ \t]*Boot POAP\b[ \t:]*(\w*)", outputs.get("show boot") or "", re.MULTILINE | re.IGNORECASE
        )
        poap = {state.lower() for state in states}
        if "enabled" in poap:
            problems.append("POAP is turned on for the next boot (boot poap enable)")
        elif poap != {"disabled"}:
            problems.append("show boot could not be read, so POAP may be on for the next boot")
        features = _feature_states(outputs.get("show feature", ""))
        if not features:
            problems.append("show feature could not be read, so onePK may be on")
        elif "enabled" in features.get("onep", []):
            problems.append("onePK is on (feature onep)")
        return problems

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False, skip_epld: bool = False) -> list[str]:
        command = f"install all nxos {_checked_path(image_path)}"
        return [command + (" non-disruptive" if issu else "") + (" skip-epld" if skip_epld else "")]

    asks_before_install = True

    def upgrade_activate_prompt(self, output: str, *, issu: bool = False) -> UpgradeAnswer | None:
        line = _waiting(output)
        if not _INSTALL_QUESTION.search(line):
            return _other_question(line)
        if _asked_twice(output):
            return UpgradeAnswer("n", "The switch asked again after its question was answered")
        problem = self.upgrade_impact_problem(output, issu=issu)
        return UpgradeAnswer("n", problem) if problem else UpgradeAnswer("y")

    def upgrade_activate_failure(self, output: str) -> str:
        if command_rejected(output):
            return f"The switch refused the command: {_text(output)}"
        return next((line.strip() for line in _lines(output) if _INSTALL_FAILED.search(line)), "")

    def upgrade_install_status_show_command(self) -> str:
        return "show install all status"

    def parse_install_status(self, output: str) -> str:
        # The last line that says something counts.
        status = ""
        for line in _lines(output):
            if _INSTALL_FAILED.search(line):
                status = "failed"
            elif _INSTALL_DONE.search(line):
                status = "success"
            elif _INSTALL_RUNNING.search(line):
                status = "running"
        return status

    def upgrade_install_log_show_command(self) -> str:
        return "show install all failure-reason"

    def parse_install_log(self, output: str) -> dict:
        reasons = [line.strip() for line in _lines(output) if line.strip("-= \t")]
        if not reasons or command_rejected(output) or _NO_FAILED_INSTALL.fullmatch(reasons[0]):
            return {}
        return {"operation": "install all", "result": "FAILED", "reasons": reasons}

    def upgrade_reload_still_needed(self, target: str | None, *, skip_epld: bool = False) -> str:
        release = _shown_release(target)
        if release is None or release[:3] < _EPLD_IN_IMAGE:
            return ""
        parts, verb = ("BIOS", "takes") if skip_epld else ("BIOS and EPLD", "take")
        return f"Reload still needed: the new {parts} {verb} effect only after the switch is reloaded"

    def upgrade_unsettled_advice(self, running_version: str, timer: str) -> str:
        return (
            f"The install already made {running_version} permanent. Check the switch; going back is a new "
            "campaign with the earlier image."
        )

    # vPC pairs

    def upgrade_pair_show_commands(self) -> list[str]:
        return ["show feature", "show vpc brief", "show vpc role"]

    def parse_pair_state(self, outputs: dict[str, str]) -> dict:
        features = _feature_states(outputs.get("show feature", ""))
        on = "enabled" in features.get("vpc", []) if features else None
        values, peer_link = nxos_vpc(outputs.get("show vpc brief", ""))
        roles, _ = nxos_vpc(outputs.get("show vpc role", ""))
        # "secondary, operational primary": the role it has now counts.
        role = re.search(r"^(?:.*\boperational )?(primary|secondary)\b", roles.get("vpc role", ""), re.IGNORECASE)
        domain = values.get("vpc domain id", "")
        system, local, peer = (_mac(roles.get(f"vpc {name}system-mac", "")) for name in ("", "local ", "peer "))
        problems = []
        for label, name, good in (
            ("peer status", "peer", "peer adjacency formed ok"),
            ("vpc keep-alive status", "keep-alive", "peer is alive"),
            ("configuration consistency status", "configuration consistency", "success"),
        ):
            if values.get(label, "").lower() != good:
                problems.append(f"vPC {name}: {values.get(label) or 'not readable'}")
        if peer_link != "up":
            problems.append(f"vPC peer-link: {peer_link or 'not readable'}")
        return {
            "on": on,
            "group": f"{domain}/{system}" if domain.isdecimal() and system else "",
            "local": local,
            "peer": peer,
            "primary": role.group(1).lower() == "primary" if role else None,
            "problems": problems,
            "up": [name for name, state in nxos_stack(outputs.get("show vpc brief", "")).items() if state == "vpc up"],
        }

    # EPLD

    def upgrade_epld_image_version(self, filename: str) -> str | None:
        release = _epld_release(filename)
        return str(release) if release else None

    def upgrade_image_holds_epld(self, filename: str) -> bool:
        release = _image_release(filename)
        return release is not None and release[:3] >= _EPLD_IN_IMAGE

    def upgrade_epld_checksum_show_command(self, file_path: str) -> str:
        return f"show file {_checked_path(file_path, epld=True)} md5sum"

    def upgrade_epld_impact_show_command(self, file_path: str) -> str:
        return f"show install all impact epld {_checked_path(file_path, epld=True)}"

    def upgrade_epld_command(self, file_path: str) -> str:
        return f"install epld {_checked_path(file_path, epld=True)} module all"

    def parse_epld_impact(self, output: str) -> dict:
        modules, unread = _last_table(output, _EPLD_HEADER, _EPLD_ROW)
        versions, unread_versions = _last_table(output, _EPLD_VERSION_HEADER, _EPLD_VERSION_ROW)
        return {
            "modules": [
                {
                    "module": int(module),
                    "type": card,
                    "upgradable": upgradable.lower() == "yes",
                    "impact": impact.lower(),
                    "reason": reason,
                }
                for module, card, upgradable, impact, reason in modules
            ],
            "versions": [
                {
                    "module": int(module),
                    "type": card,
                    "epld": epld,
                    "running": running,
                    "new": new,
                    "required": required.lower() == "yes",
                }
                for module, card, epld, running, new, required in versions
            ],
            "unread": unread + unread_versions,
        }

    def upgrade_epld_prompt(self, output: str) -> UpgradeAnswer | None:
        line = _waiting(output)
        if not _EPLD_QUESTION.search(line):
            return _other_question(line)
        if _asked_twice(output):
            return UpgradeAnswer("n", "The switch asked again after its question was answered")
        problem = self.upgrade_epld_problem(output)
        return UpgradeAnswer("n", problem) if problem else UpgradeAnswer("y")

    def upgrade_epld_problem(self, output: str) -> str:
        impact = self.parse_epld_impact(output)
        if impact["unread"] or not impact["modules"] or not impact["versions"]:
            return "The EPLD tables could not be read"
        if sum(module["type"].upper() == "SUP" for module in impact["modules"]) > 1:
            return "A chassis with two supervisors needs its EPLDs upgraded by hand, standby first"
        required = {version["module"] for version in impact["versions"] if version["required"]}
        if not required:
            return "No EPLD needs an upgrade"
        ready = {module["module"] for module in impact["modules"] if module["upgradable"]}
        blocked = sorted(required - ready)
        return f"EPLD not upgradable on module {', '.join(str(module) for module in blocked)}" if blocked else ""

    def parse_epld_result_problem(self, output: str) -> str:
        rows, unread = _last_table(output, _EPLD_RESULT_HEADER, _EPLD_RESULT_ROW)
        failed = [f"module {module}: {result}" for module, _, result in rows if result.lower() != "success"]
        return "EPLD upgrade failed on " + "; ".join(failed + unread) if failed or unread else ""

    def upgrade_epld_version_show_command(self, module: int) -> str:
        return f"show version module {int(module)} epld"

    def parse_epld_versions(self, output: str) -> dict[str, str]:
        rows = (re.match(r"^\s*(\S.*?)\s{2,}(0x[0-9a-f]+)\b", line, re.IGNORECASE) for line in _lines(output))
        return {row[1]: row[2].lower() for row in rows if row}

    # Commit

    def upgrade_commit_command(self) -> str:
        # ``install all`` sets the boot variables itself: nothing to commit.
        return ""
