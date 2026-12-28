"""Cisco IOS-XR driver - service-provider / core platform.

IOS-XR is the third Cisco driver, after IOS and IOS-XE. The differences
that motivate a dedicated driver instead of reusing
``CiscoXEDriver``:

  - NetFlow on XR uses ``flow exporter-map`` / ``flow monitor-map`` /
    ``sampler-map`` nouns, not IOS-XE's ``flow exporter`` / ``flow
    monitor``.  The per-interface attachment is also different:
    ``flow ipv4 monitor <name> sampler <name> ingress`` rather than
    XE's ``ip flow monitor <name> input``.  Feeding XE Flexible NetFlow
    config at an XR session would parse-error on the very first
    ``flow record`` line - XR does not have that command.
  - ``show version`` on XR labels the chassis serial as
    ``Serial Number   :`` (with the second word capitalised - distinct
    from EOS's lowercase-n ``Serial number:``).  The IOS / IOS-XE
    filter (``System Serial Number``) returns zero rows on XR, and
    the EOS filter (lowercase ``number``) is case-sensitive so it
    would also miss.
  - An upgrade is one ``install replace`` of an ISO from ``harddisk:``, which
    stages, installs and reloads; ``install commit`` keeps it.
  - Save form is ``commit`` (XR is commit-based - the running and
    candidate configs are distinct), not ``write memory`` or ``copy
    running-config startup-config``.  XR's NetFlow / SNMP playbooks
    have to commit the candidate to make changes live; without the
    commit, the candidate sits pending forever and an operator
    reviewing the box would see "no changes."
"""

from __future__ import annotations

import re
from typing import Any

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    CiscoShowInventory,
    Driver,
    DriverCapabilityError,
    DriverInputError,
    NetflowConfig,
    RouteTableCommands,
    SelfCommit,
    UpgradeAnswer,
    register_driver,
    unanswered_question,
)
from netcontrol.drivers.show_version import parse_show_version

# ── Tables read by the upgrade checks and by a state capture ──────────────────

_NODE = re.compile(r"^\d+/[A-Z0-9]+(?:/[A-Z0-9]+)*$")
# The rack a node is in; a fabric rack has a letter (``F0``).
_RACK = re.compile(r"^\s*([A-Z]?\d+)/[A-Z]", re.MULTILINE)
_ROLE = re.compile(r"\s*\((Active|Standby)\)")
# The states of a node that is running (``show platform``).
RUNNING_NODE_STATES = ("IOS XR RUN", "OPERATIONAL")
_ROUTE_PROCESSOR = re.compile(r"/RS?P\d+(?:/|$)")


def _node_rows(text: str) -> list[list[str]]:
    """The rows of ``show platform``: node, type, state and what follows."""
    rows = (re.split(r"\s{2,}", line.strip()) for line in text.splitlines())
    return [columns for columns in rows if len(columns) >= 3 and _NODE.match(columns[0])]


def platform_nodes(text: str) -> dict[str, str]:
    """The nodes of ``show platform``: type and state. Which route processor
    is active and the config state column are left out."""
    return {columns[0]: f"{_ROLE.sub('', columns[1])} {columns[2]}" for columns in _node_rows(text)}


_PAIR = re.compile(
    r"^\s*(?P<one>\d+/\w+/CPU\d+)(?:\([A-Z]\))?\s+(?P<two>\d+/\w+/CPU\d+)(?:\([A-Z]\))?\s*"
    r"\(\s*(?:Node )?(?P<state>Ready|Not Ready)\b(?:[^)]*?NSR\s*:\s*(?P<nsr>Ready|Not Ready))?"
)


def redundancy_pairs(text: str) -> dict[str, str]:
    """The node pairs of ``show redundancy summary``: standby ready or not.
    Which of the two is active (it may move on a reload) and the NSR state
    are left out."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _PAIR.match(line)
        if found:
            pair = " and ".join(sorted((found["one"], found["two"])))
            items[pair] = found["state"].replace(" ", "")
    return items


# ── Images and releases ───────────────────────────────────────────────────────

IMAGE_FILESYSTEM = "harddisk:"
_IMAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}\.iso")
_IMAGE_RELEASE = re.compile(r"(?<!\d)(?<!\d\.)\d+\.\d+\.\d+(?!\.?\d)")
_GOLDEN = re.compile(r"golden|giso", re.IGNORECASE)
_RUNNING_RELEASE = re.compile(r"\d+\.\d+\.\d+(?:\.\d+[A-Z]?)?")
_LABEL = re.compile(r"^\s*Label\s*:\s*(\S+)", re.MULTILINE)

# The oldest release with ``install replace``.
_OLDEST = (6, 5, 2)
# Disk encryption starts here (Cisco 8000).
_ENCRYPTED = (25, 2, 1)
# Transactional rollback is back from here.
_TRANSACTIONAL = (25, 4, 1)


def _numbers(release: str | None) -> tuple[int, ...] | None:
    """A release to compare as numbers, or None."""
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", release or "")
    return tuple(int(part) for part in found.groups()) if found else None


def _is_8000(model: str | None) -> bool:
    """Every model but ASR and NCS, one that cannot be read included."""
    return not re.match(r"\s*(?:Cisco\s+)?(?:ASR|NCS)", model or "", re.IGNORECASE)


def _image_label(filename: str) -> str:
    """The label a golden ISO name ends in (``...-24.1.2-1337.iso``), or ``""``."""
    release = _IMAGE_RELEASE.search(filename)
    if not release or not _GOLDEN.search(filename):
        return ""
    return filename[release.end() : -len(".iso")].lstrip("-_")


# A row of ``show hw-module fpd``: location, card, hardware version, device,
# attributes (may be blank), status.
_FPD_ROW = re.compile(
    r"^\s*(?P<node>\d+/[\w/]+)\s+\S+\s+\d+\.\d+\s+(?P<device>\S+)\s+(?:[BSP*]{1,3}\s+)?"
    r"(?P<status>[A-Z]{2,}(?: [A-Z]+)*)(?=\s|$)",
    re.MULTILINE,
)

# The states of a firmware upgrade that has not ended.
_FPD_UPGRADING = ("UPGRADING", "UPGD PREP", "IN QUEUE", "IN PROGRESS")

# ── Storage and install state ─────────────────────────────────────────────────

_GIB = 1024**3
_ROOTFS_LIMIT_PCT = 92
_HARDDISK_MARGIN = _GIB
_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": _GIB, "T": 1024**4}
# ``show media``: Partition, Size, Used, Percent, Avail.
_MEDIA_ROW = re.compile(
    r"^\s*(?P<name>rootfs|harddisk):\s+[\d.]+[KMGT]?\s+[\d.]+[KMGT]?\s+(?P<percent>\d+)%\s+"
    r"(?P<avail>\d+(?:\.\d+)?)(?P<unit>[KMGT]?)\s*$",
    re.MULTILINE,
)


def _partitions(output: str) -> dict[str, tuple[int, int]]:
    """``rootfs`` and ``harddisk`` of ``show media``: percent used, free bytes."""
    return {
        row["name"]: (int(row["percent"]), int(float(row["avail"]) * _UNITS[row["unit"]]))
        for row in _MEDIA_ROW.finditer(output or "")
    }


_SHOW_ACTIVE = "show install active summary"
_SHOW_COMMITTED = "show install committed summary"
_SUMMARY_HEADING = re.compile(r"^\s*(?:Active|Committed) Packages\s*:(?P<rest>.*)$", re.MULTILINE)
_HASH = re.compile(r"^\s*Software Hash\s*:\s*(\S+)", re.MULTILINE)
# A timestamp, a node heading and what a node boots from name no package.
_SUMMARY_NOISE = re.compile(
    r"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) |Node |Boot Partition|SDR|Label\s*:|Software Hash\s*:|-{3,}|Package\s+Version)"
)


def _summary(output: str) -> tuple[str, tuple] | None:
    """One install summary as ``(release, what is compared)``; None when it
    cannot be read."""
    heading = _SUMMARY_HEADING.search(output or "")
    if not heading or show.command_rejected(output):
        return None
    packages = sorted(
        line
        for raw in output[heading.end() :].splitlines()
        if (line := " ".join(raw.split())) and not _SUMMARY_NOISE.match(line)
    )
    if not packages:
        return None
    label = _LABEL.search(output)
    digest = _HASH.search(output)
    releases = {found.group(0) for text in ([label[1]] if label else packages) if (found := _RELEASE_IN.search(text))}
    if len(releases) != 1:
        return None
    count = heading["rest"].split()
    compared = (tuple(count), label[1] if label else "", digest[1] if digest else "", tuple(packages))
    return releases.pop(), compared


_RELEASE_IN = re.compile(r"(?<!\d)\d+\.\d+\.\d+")

# A line of the install command's reply that says it was not started.
_FAILURE_LINE = re.compile(
    r"^\s*%|^\s*error\b|\b(?:failed|aborted|not allowed|could not|cannot|another install)\b",
    re.IGNORECASE | re.MULTILINE,
)


@register_driver
class CiscoXRDriver(CiscoShowInventory, Driver):
    device_types = ("cisco_xr",)
    vendor = "cisco"
    display_name = "Cisco IOS-XR"
    show_commands = show.CISCO_XR

    def route_table_commands(self) -> RouteTableCommands:
        # XR has no ``ip`` word: ``show route``, and ``vrf all`` for every VRF.
        return RouteTableCommands("show route summary", "show route", "show route vrf all")

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        # XR NetFlow has its own noun set: ``flow exporter-map`` (not
        # ``flow exporter``), ``flow monitor-map`` (not ``flow monitor``),
        # ``sampler-map`` (not ``sampler``).  The exporter destination
        # and transport are inside the exporter-map stanza, then the
        # monitor-map references the exporter by name.  Per-interface
        # attachment is ``flow ipv4 monitor <name> [sampler <name>]
        # ingress`` - the ``ipv4`` keyword is required (XR also has
        # ``flow ipv6 monitor`` and ``flow mpls monitor`` variants and
        # makes the operator pick).
        cmds = [
            f"flow exporter-map {cfg.exporter_name}",
            f" destination {cfg.collector_ip}",
            f" transport udp {cfg.collector_port}",
            " version v9",
            "  options interface-table",
            "  options sampler-table",
            "  template data timeout 60",
            " !",
            "exit",
            f"flow monitor-map {cfg.monitor_name}",
            " record ipv4",
            f" exporter {cfg.exporter_name}",
            " cache entries 65535",
            " cache timeout active 60",
            " cache timeout inactive 15",
            "exit",
        ]
        if cfg.sampling_rate > 1:
            # XR's sampler-map uses ``random 1 out-of <N>``, same shape
            # as IOS-XE's ``mode random 1 out-of N`` minus the leading
            # ``mode`` keyword.  Sampler is only emitted when sampling
            # is actually requested - matches the XE driver's pattern.
            cmds += [
                f"sampler-map {cfg.sampler_name}",
                f" random 1 out-of {cfg.sampling_rate}",
                "exit",
            ]
        for intf in cfg.interfaces:
            cmds.append(f"interface {intf}")
            if cfg.sampling_rate > 1:
                cmds.append(f" flow ipv4 monitor {cfg.monitor_name} sampler {cfg.sampler_name} ingress")
            else:
                cmds.append(f" flow ipv4 monitor {cfg.monitor_name} ingress")
            cmds.append("exit")
        return cmds

    def netflow_verify_command(self) -> str:
        # XR's ``show flow exporter-map`` is the analogue to IOS-XE's
        # ``show flow exporter``.  The IOS-XE wording (no ``-map``
        # suffix) does not exist on XR and parse-errors.  The exporter
        # name is interpolated from the NetflowConfig default the
        # builder uses; callers that override ``exporter_name`` should
        # construct the verify command themselves (matches the XE
        # driver's pattern - Plexus always uses PLEXUS-EXPORT today).
        return "show flow exporter-map PLEXUS-EXPORT"

    def capture_running_config_command(self) -> str:
        # XR has a running config concept similar to IOS - ``show
        # running-config`` dumps the active committed config.  The
        # candidate-config side is reached via ``show configuration``
        # but the backup code wants the committed view, which is what
        # this returns.
        return "show running-config"

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        return [("cdp", "show cdp neighbors detail"), ("lldp", "show lldp neighbors detail")]

    def parse_neighbors(self, protocol: str, rows: list[dict]) -> list[dict]:
        return self._parse_neighbor_rows(protocol, rows)

    def save_config_commands(self) -> list[str]:
        # XR is commit-based: edits go into a candidate config and must
        # be committed before they take effect.  ``commit`` is the
        # canonical save - there is no ``write memory`` or ``copy
        # running-config startup-config`` on XR.  Empty list would
        # leave the candidate config pending forever and the operator
        # would see "no changes" on the box.
        return ["commit"]

    def snmpv3_show_existing_command(self) -> str:
        # XR accepts the same include-filter form as IOS / IOS-XE for
        # show-running output.
        return "show running-config | include snmp-server"

    def snmpv3_engine_id_show_command(self) -> str:
        # XR supports ``snmp-server engineID local`` as a config knob
        # (same as IOS / IOS-XE / EOS) and prints the running engine
        # ID via ``show snmp engineid`` (note: lowercase ``id`` on XR,
        # not ``engineID`` - XR's CLI is case-insensitive on input but
        # the help / completion shows the lowercase form).  Engine ID
        # regen would localize-invalidate SNMPv3 keys, same risk as
        # on the other IOS-family platforms - so pinning is meaningful
        # here, unlike NX-OS / Junos.
        return "show snmp engineid"

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        return f"snmp-server engineID local {engine_id}"

    def snmpv3_verify_users_command(self) -> str:
        # ``show snmp user`` is the common form across IOS / IOS-XE /
        # NX-OS / EOS / XR.
        return "show snmp user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # XR labels the chassis serial ``Serial Number`` (capital N,
        # space-separated from a colon).  The IOS form ``System Serial
        # Number`` does not appear in XR ``show version`` output, so
        # the IOS include filter would return zero rows here.  EOS's
        # lowercase-n filter would also miss because XR's casing is
        # different.
        return 'show version | include "Serial Number"'

    def parse_serial_number(self, output: str) -> str | None:
        # Typical XR line: ``Serial Number   : FOX2436A0XX``
        # (label + variable whitespace + colon + variable whitespace +
        # value).  Anchoring on the literal "Serial Number" phrase
        # (case-sensitive to avoid matching EOS-style "Serial number"
        # mistakenly) and splitting on the colon yields the value.
        # The case-sensitivity is the explicit boundary between this
        # parser and the EOS parser; a future refactor that switches
        # to ``.lower()`` would silently start accepting EOS-shaped
        # lines and the cross-vendor parser-mixup is exactly the bug
        # the driver framework exists to prevent.
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith("Serial Number"):
                parts = stripped.split(":", 1)
                if len(parts) == 2 and parts[1].strip():
                    return parts[1].strip()
        return None

    # ── Software upgrade capability surface ────────────────────────────────
    #
    # The design, with what no vendor page confirmed, is
    # ``docs/superpowers/specs/2026-12-21-upgrade-cisco-iosxr-design.md``.
    # One ``install replace`` adds, applies and reloads, so there is no
    # prestage (``upgrade_has_discrete_prestage()`` stays False). Every command
    # holding an image is built by ``_image_path``, from a checked name only.

    image_filesystem = IMAGE_FILESYSTEM
    upgrade_saves_config = False
    install_reload_window = 3600

    def _image_path(self, image_path: str) -> str:
        """``harddisk:x.iso`` or ``/harddisk:/x.iso`` as the latter."""
        found = re.fullmatch(r"/?harddisk:/?(?P<name>[^/]*)", image_path)
        if not found:
            raise DriverInputError(f"IOS-XR images are installed from {IMAGE_FILESYSTEM} only")
        problem = self.upgrade_image_problem(found["name"])
        if problem:
            raise DriverInputError(problem)
        return f"/{IMAGE_FILESYSTEM}/{found['name']}"

    # Releases and images

    def upgrade_image_version(self, filename: str) -> str | None:
        if not _IMAGE_NAME.fullmatch(filename):
            return None
        release = _IMAGE_RELEASE.search(filename)
        return release.group(0) if release else None

    def upgrade_running_version(self, output: str) -> str | None:
        facts = parse_show_version(output)
        if facts.os_device_type != "cisco_xr" or not _RUNNING_RELEASE.fullmatch(facts.software_version or ""):
            return None
        return facts.software_version

    def upgrade_running_label(self, output: str) -> str:
        found = _LABEL.search(output or "")
        return found[1] if found else ""

    def upgrade_on_target(self, image_name: str, state: Any) -> bool:
        """``state`` is the ``show version`` output. A golden ISO can carry new
        fixes on the same release, so its label must be the running one too."""
        release = self.upgrade_image_version(image_name)
        if not release or self.upgrade_running_version(state) != release:
            return False
        label = _image_label(image_name)
        if not label:
            return True
        return self.upgrade_running_label(state) in (label, f"{release}-{label}")

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        if not self.upgrade_image_version(filename):
            return "IOS-XR upgrades need an ISO or golden ISO with the release in its name"
        return ""

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        if issu:
            return "ISSU not supported on cisco_xr; disable the ISSU option or use a full reload"
        now = _numbers(running)
        if now is None or _numbers(target) is None:
            return f"The {'target' if now else 'running'} IOS XR release could not be read"
        if now < _OLDEST:
            return f"This release is too old for install replace ({running}); upgrade it by hand"
        return ""

    def upgrade_release_warnings(
        self, running: str | None, target: str | None, filename: str, model: str | None = None
    ) -> list[str]:
        warnings: list[str] = []
        if not _GOLDEN.search(filename) and not (filename.startswith("8000-x64-")):
            warnings.append(
                f"{filename} is not a golden ISO: it holds no optional packages, so any the router has are removed"
            )
        now, then = _numbers(running), _numbers(target)
        if now is None or then is None:
            return warnings
        encrypted = _is_8000(model)
        if encrypted and now < _ENCRYPTED <= then:
            warnings.append(
                f"On a router with disk encryption, moving to {target} keeps only up to 1 GB of harddisk:. "
                "Copy the previous ISO and anything else you need off the router first"
            )
        if then < now:
            warnings.append(
                "A downgrade loses the Type 6 master key and the configuration history, and crypto keys and "
                "certificates have to be made again"
            )
            if encrypted and then < _ENCRYPTED <= now:
                warnings.append(f"On a router with disk encryption, moving down to {target} erases harddisk:")
        return warnings

    # Storage check

    def upgrade_storage_commands(self, *, dual_supervisor: bool = False, members: int = 1) -> list[str]:
        return ["show media"]

    def upgrade_storage_needed(self, image_size: int, *, on_device: bool = False) -> int:
        # The image's size either way: the check derives both partitions'
        # figures from it. An image already there changes only what harddisk:
        # needs, which is ``upgrade_held_storage_problem``'s to say.
        return image_size

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        """``needed_bytes`` is the image's size. A partition that cannot be
        read is not a problem but a warning (``upgrade_storage_warning``)."""
        return self._partition_problem(outputs, needed_bytes, needed_bytes + _HARDDISK_MARGIN)

    def upgrade_held_storage_problem(self, outputs: dict[str, str], needed_bytes: int) -> str:
        """The image takes no more of ``harddisk:``, which keeps its margin;
        ``rootfs:`` needs the same as before the copy."""
        return self._partition_problem(outputs, needed_bytes, _HARDDISK_MARGIN)

    def _partition_problem(self, outputs: dict[str, str], image_size: int, harddisk_needed: int) -> str:
        found = _partitions(outputs.get("show media") or "")
        problems: list[str] = []
        if "rootfs" in found:
            percent, free = found["rootfs"]
            if percent > _ROOTFS_LIMIT_PCT:
                problems.append(f"rootfs: is {percent}% used and installs are blocked above {_ROOTFS_LIMIT_PCT}%")
            if free < 2 * image_size:
                problems.append(f"rootfs: has {free // 1024**2} MB free, {-(-2 * image_size // 1024**2)} MB needed")
        if "harddisk" in found:
            free = found["harddisk"][1]
            if free < harddisk_needed:
                problems.append(f"harddisk: has {free // 1024**2} MB free, {-(-harddisk_needed // 1024**2)} MB needed")
        if not problems:
            return ""
        return f"Not enough space: {'; '.join(problems)}. Remove old .iso and .tar files and try again"

    def upgrade_storage_warning(self, outputs: dict[str, str]) -> str:
        unread = {"rootfs", "harddisk"} - set(_partitions(outputs.get("show media") or ""))
        if not unread:
            return ""
        return f"The free space of {' and '.join(f'{name}:' for name in sorted(unread))} could not be read"

    # Transfer and image check

    def upgrade_default_dest_path(self) -> str:
        return IMAGE_FILESYSTEM

    def upgrade_dest_path_problem(self, dest_path: str) -> str:
        return "" if dest_path == IMAGE_FILESYSTEM else f"IOS-XR images are copied to {IMAGE_FILESYSTEM} only"

    def upgrade_checksum_show_command(self, image_path: str) -> str:
        return f"show md5 file {self._image_path(image_path)}"

    def parse_checksum(self, output: str) -> str | None:
        found = {value.lower() for value in re.findall(r"^\s*([0-9A-Fa-f]{32})(?:\s|$)", output or "", re.MULTILINE)}
        return found.pop() if len(found) == 1 else None

    def parse_image_size(self, output: str, filename: str) -> int | None:
        # ``<inode> <mode> [<links>] <size> [<date>] <name>``
        for words in (line.split() for line in (output or "").splitlines()):
            if len(words) < 4 or not words[1].startswith("-") or re.split(r"[/:]", words[-1])[-1] != filename:
                continue
            numbers = words[2:4]
            size = numbers[1] if numbers[1].isdecimal() else numbers[0]
            return int(size) if size.isdecimal() else None
        return None

    # Prestage

    def upgrade_path_show_command(self, image_path: str) -> str:
        return f"show install upgrade-matrix iso {self._image_path(image_path)}"

    def parse_upgrade_path(self, output: str) -> str:
        return "" if show.command_rejected(output) else (output or "").strip()

    def upgrade_firmware_show_command(self) -> str:
        return "show hw-module fpd"

    def parse_firmware_state(self, output: str) -> dict:
        rows = list(_FPD_ROW.finditer(output or ""))
        if not rows:
            return {}
        return {
            "not_current": [
                f"{row['node']} {row['device']} {row['status']}" for row in rows if row["status"] != "CURRENT"
            ],
            "upgrading": [
                f"{row['node']} {row['device']} {row['status']}" for row in rows if row["status"] in _FPD_UPGRADING
            ],
        }

    def upgrade_redundancy_show_command(self) -> str:
        return "show redundancy summary"

    def parse_redundancy_state(self, output: str) -> dict:
        matches = [
            found
            for line in (output or "").splitlines()
            if (found := _PAIR.match(line)) and _ROUTE_PROCESSOR.search(found["one"])
        ]
        states = [found["state"] for found in matches]
        nsr = [found["nsr"] for found in matches if found["nsr"]]
        peer = ("Not Ready" if "Not Ready" in states else "Ready") if states else None
        return {
            "redundant": bool(states),
            "standby_hot": peer == "Ready",
            "hardware_mode": None,
            "operating_mode": None,
            "peer_state": peer,
            "nsr_ready": all(state == "Ready" for state in nsr) if nsr else None,
        }

    def upgrade_module_show_command(self) -> str:
        return "show platform"

    def parse_module_state(self, output: str) -> dict:
        rows = _node_rows(output or "")
        if not rows:
            return {}
        processors = sum(1 for columns in rows if _ROUTE_PROCESSOR.search(columns[0]))
        modules = []
        for node, kind, state, *_ in rows:
            role = _ROLE.search(kind)
            modules.append(
                {
                    "chassis": None,
                    "slot": node,
                    "model": _ROLE.sub("", kind),
                    "card_type": "",
                    "sw": None,
                    "status": "ok" if state in RUNNING_NODE_STATES else state,
                    # A router with one route processor is not short of one.
                    "supervisor": processors > 1 and bool(_ROUTE_PROCESSOR.search(node)),
                    "role": role[1].lower() if role else None,
                }
            )
        racks = sorted(set(_RACK.findall(output)))
        refusal = ""
        if len(racks) > 1:
            refusal = f"This is a multi-chassis system (racks {', '.join(racks)}). Upgrade this system by hand"
        return {"modular": True, "chassis_type": None, "modules": modules, "refusal": refusal}

    def upgrade_install_status_show_command(self) -> str:
        return "show install request"

    def parse_install_status(self, output: str) -> str:
        text = output or ""
        if show.command_rejected(text):
            return ""
        if re.search(r"\bno (?:install )?(?:operation|request)s?\b", text, re.IGNORECASE):
            return ""
        if re.search(r"\b(?:failed|failure|aborted)\b", text, re.IGNORECASE):
            return "failed"
        if re.search(r"\bin[ -]progress\b|\d+% complete|\boperation \d+ is\b", text, re.IGNORECASE):
            return "running"
        return "success" if re.search(r"\bsuccess(?:ful|fully)?\b", text, re.IGNORECASE) else ""

    def upgrade_install_state_show_commands(self) -> list[str]:
        return [_SHOW_ACTIVE, _SHOW_COMMITTED]

    def parse_install_state_replies(self, outputs: dict[str, str]) -> dict:
        active = _summary(outputs.get(_SHOW_ACTIVE) or "")
        committed = _summary(outputs.get(_SHOW_COMMITTED) or "")
        if active is None or committed is None:
            return {}
        same = active[1] == committed[1]
        packages = [{"type": "ISO", "state": "C" if same else "U", "version": active[0]}]
        if not same:
            packages.append({"type": "ISO", "state": "C", "version": committed[0]})
        return {
            "packages": packages,
            "committed": [committed[0]],
            "uncommitted": [] if same else [active[0]],
            "inactive": [],
            "deactivated": [],
            "auto_abort_timer": "none",
            "rollback_in": None,
        }

    # Activate and reload

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False) -> list[str]:
        if issu:
            raise DriverCapabilityError("IOS-XR driver has no in-service (ISSU) activate; use a full reload")
        # Never ``commit``: that would commit before the state is compared.
        return [f"install replace {self._image_path(image_path)} noprompt"]

    def upgrade_activate_prompt(self, output: str, *, issu: bool = False) -> UpgradeAnswer | None:
        # ``noprompt`` is sent, so no question is expected and none answered.
        return unanswered_question(output, "router")

    def upgrade_activate_failure(self, output: str) -> str:
        for line in (output or "").splitlines():
            if _FAILURE_LINE.search(line):
                return line.strip()[:500]
        return ""

    # Commit or confirm

    def upgrade_supports_commit_hold(self) -> bool:
        return True

    def upgrade_commit_command(self) -> str:
        return "install commit"

    def upgrade_install_history_show_command(self) -> str:
        return "show install history last transaction verbose"

    def upgrade_unsettled_advice(self, running_version: str, timer: str) -> str:
        return (
            "Plexus did not send install commit. Check the router, then run Verify: it compares the state and, "
            f"while {running_version} is uncommitted, waits for Commit"
        )

    def upgrade_self_commit(self, running: str | None, target: str | None, model: str | None = None) -> SelfCommit:
        now, then = _numbers(running), _numbers(target)
        case = ""
        if now is None or then is None:
            case = "the releases could not be read, so it cannot be ruled out"
        elif (now < _ENCRYPTED) != (then < _ENCRYPTED):
            case = f"it moves between releases below and above 25.2.1 ({running} to {target})"
        elif then < now and then < _TRANSACTIONAL:
            case = f"it is a downgrade ({running} to {target})"
        if not case or _is_8000(model):
            return SelfCommit(case, "")
        return SelfCommit(
            "", f"Whether {model} commits this upgrade by itself is not covered by the vendor guide Plexus follows"
        )

    # Rollback: by hand, Plexus sends none

    def upgrade_reload_rollback_text(
        self, running: str | None, target: str | None, model: str | None = None, *, still_open: bool = False
    ) -> str:
        expected = not still_open and self.upgrade_self_commit(running, target, model).case
        if expected and _numbers(running) and _numbers(target):
            return "Already committed: a reload will not undo it"
        now, then = _numbers(running), _numbers(target)
        if now and then and now < _ENCRYPTED and then < _ENCRYPTED:
            return "A reload returns to the old release"
        if now and then and now >= _TRANSACTIONAL and then >= _TRANSACTIONAL:
            return (
                "On a router with disk encryption a reload returns to the old release and undoes this upgrade. "
                "Do not reload it unless you mean that"
            )
        return "A reload may not return the old release; go back with install replace of the previous image"

    def upgrade_no_return_advice(self, running: str | None, target: str | None) -> str:
        now, then = _numbers(running), _numbers(target)
        if now and then and now < _ENCRYPTED and then < _ENCRYPTED:
            return ""
        return "After this release change it may not recover by itself: check it on the console"

    def upgrade_rollback_advice(
        self, model: str | None, running: str | None, *, members: int = 1, alternate_copied: bool = False
    ) -> list[str]:
        return [
            "After a commit, go back with a new campaign that has the previous ISO (install replace). "
            "From 25.2.1 'install rollback' does not change releases",
            "Keep a copy of the previous ISO off harddisk:",
        ]
