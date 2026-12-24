"""Juniper Junos driver - the first non-Cisco driver in the framework.

Junos diverges from Cisco IOS / IOS-XE / NX-OS in nearly every capability:

  - Configuration syntax is "set ..." statements, not config-mode stanzas.
  - There is no ``running-config`` vs ``startup-config`` split; the
    candidate config is persisted by ``commit``, so ``save_config_commands``
    returns an empty list (Netmiko's ``save_config`` on a Junos session
    calls ``commit`` itself).
  - NetFlow is configured as a sampling instance under
    ``forwarding-options``; there is no per-interface ``ip flow ingress``
    line, the binding is via a firewall filter referenced from the
    interface family.  Plexus models the global half of that here and
    leaves per-interface binding to the caller (filter names depend on
    site policy and aren't generic enough to template).
  - Chassis serial is reported by ``show chassis hardware`` on the line
    that starts with "Chassis ".  The serial is the second whitespace-
    separated token after the label.
"""

from __future__ import annotations

import fnmatch
import posixpath
import re
from typing import NamedTuple

from netcontrol.drivers import show_commands as show
from netcontrol.drivers.base import (
    Driver,
    DriverCapabilityError,
    DriverInputError,
    NetflowConfig,
    RouteTableCommands,
    UpgradeAnswer,
    register_driver,
)
from netcontrol.drivers.show_version import parse_show_version, software_versions

_CONFIG_HOST_NAME = re.compile(r'^\s*(?:set\s+system\s+)?host-name\s+"?([^";\s]+)"?\s*;?\s*$', re.MULTILINE)


# ── Tables read by the upgrade checks and by a state capture ──────────────────

_FPC = re.compile(r"^\s*(?P<slot>\d+)\s+(?P<state>Online|Offline|Onlining|Offlining|Present|Fault|Check)\b")


def fpc_states(text: str) -> dict[str, str]:
    """The state of each filled slot of ``show chassis fpc``; temperatures and
    utilisation are left out."""
    return {f"fpc {m['slot']}": m["state"] for line in text.splitlines() if (m := _FPC.match(line))}


_VC_MEMBER = re.compile(r"^\s*(?P<member>\d+)\s+\(FPC\s+\d+\)\s+(?P<status>\S+)(?P<rest>.*)$")
_VC_ROLE = re.compile(r"\b(Primary|Master|Backup|Linecard)\b")
MEMBER_PRESENT = "Prsnt"


def virtual_chassis_members(text: str) -> dict[str, str]:
    """The members of ``show virtual-chassis``: status and role."""
    items: dict[str, str] = {}
    for line in text.splitlines():
        found = _VC_MEMBER.match(line)
        if found:
            role = _VC_ROLE.search(found["rest"])
            items[f"member {found['member']}"] = f"{found['status']} {role[1] if role else '-'}"
    return items


def chassis_environment(text: str) -> dict[str, str]:
    """The power supplies and fans of ``show chassis environment``: a status
    each. The class is printed on the first line of its group only."""
    items: dict[str, str] = {}
    kind = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[0].isspace():
            kind, _, line = line.partition(" ")
        columns = re.split(r"\s{2,}", line.strip())
        if kind in ("Power", "Fans") and len(columns) >= 2:
            items[columns[0]] = columns[1].lower()
    return items


# ── Releases ──────────────────────────────────────────────────────────────────

# ``m.nZb.s``, ``23.4R2-S4.11``, ``15.1X49-D75.5``, with ``-EVO`` for Junos OS
# Evolved. The guards at both ends stop a longer number, or an X release
# without its ``-D`` part, being read as a shorter release.
_RELEASE = re.compile(
    r"(?<!\d)(?<!\d\.)"
    r"(?P<major>\d+)\.(?P<minor>\d+)"
    r"(?:X(?P<x>\d+)-D(?P<d>\d+)|(?P<letter>[RBIS])(?P<build>\d+)(?:-S(?P<service>\d+))?)"
    r"(?:\.(?P<spin>\d+))?(?P<evo>-EVO)?(?![-.]?[A-Z]?\d)",
    re.IGNORECASE,
)


def junos_release(text: str | None) -> str | None:
    """The first whole Junos release in ``text``, in capitals, or None."""
    match = _RELEASE.search(text or "")
    return match.group(0).upper() if match else None


class _Release(NamedTuple):
    train: tuple[int, int]  # 23.4
    kind: str  # R, B, I, S or X
    build: tuple[int, int]  # R2-S4 -> (2, 4), X49-D75 -> (49, 75)
    spin: int | None


def _parsed(release: str) -> _Release | None:
    match = _RELEASE.fullmatch(release.strip())
    if not match:
        return None
    if match["x"]:
        kind, build = "X", (int(match["x"]), int(match["d"]))
    else:
        kind, build = match["letter"].upper(), (int(match["build"]), int(match["service"] or 0))
    spin = int(match["spin"]) if match["spin"] else None
    return _Release((int(match["major"]), int(match["minor"])), kind, build, spin)


def _older(first: _Release, second: _Release) -> bool | None:
    """Whether ``first`` is an older release than ``second``; None when the
    two are of different kinds of one train, which have no known order."""
    if first.train != second.train:
        return first.train < second.train
    if first.kind != second.kind:
        return None
    if first.build != second.build:
        return first.build < second.build
    return first.spin is not None and second.spin is not None and first.spin < second.spin


_R21_2 = _Release((21, 2), "R", (1, 0), None)
_R24_4 = _Release((24, 4), "R", (1, 0), None)
_R17_3 = _Release((17, 3), "R", (1, 0), None)

# The SRX300 series has its own rule for 24.4R1, from these releases only.
_SRX300_SERIES = re.compile(r"SRX(?:300|320|340|345|380)(?![0-9])", re.IGNORECASE)
_SRX300_SOURCES = {((23, 4), "R", (2, 3)), ((24, 2), "R", (2, 0))}


def _below(release: _Release, line: _Release) -> bool:
    """Whether ``release`` is before ``line`` (any other kind of the same
    train counts as before its first R release)."""
    return _older(release, line) is not False


def _is_srx300_move(running: _Release, target: _Release, model: str | None) -> bool:
    return bool(_SRX300_SERIES.match(model or "")) and _below(running, _R24_4) and not _below(target, _R24_4)


# ── Packages ──────────────────────────────────────────────────────────────────

PACKAGE_DIR = "/var/tmp/"  # nosec B108 - a directory on the device, not on this server
_ROLLBACK_DIR = "/var/sw/pkg"
_PACKAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}\.tgz")
_PACKAGE_PREFIX = re.compile(r"(?:junos-install|junos-srxsme|junos-arm-32(?!\d)|jinstall)(?=[-_.\d])", re.IGNORECASE)
_VMHOST = re.compile(r"vmhost", re.IGNORECASE)
_EVOLVED = re.compile(r"junos-evo|-EVO\b", re.IGNORECASE)
# The product family a package name carries. The vendor page spells the
# SRX300-series package of 24.4R1 ``srsxme``.
_PACKAGE_FAMILY = re.compile(r"[-_](srxsme|srsxme|v?srx|qfx|ex|v?mx|acx|ptx)(?=[-_.\d])", re.IGNORECASE)
_MODEL_FAMILY = re.compile(r"V?(EX|QFX|SRX|MX|[A-Z]+)(?=\d|$)", re.IGNORECASE)
# The models whose packages are named ``junos-arm-32``, with no family in the name.
_ARM_32_MODELS = re.compile(r"EX(?:2300|3400)(?!\d)", re.IGNORECASE)
# EX models built on QFX hardware.
_EX_ON_QFX = re.compile(r"EX46\d\d", re.IGNORECASE)
# Models that always run Junos as a guest of a VM host, from the vendor's "VM
# Host Overview", ``request vmhost software add`` and the Software Installation
# and Upgrade Guide. QFX10008, QFX10016 and ACX710 are not among them: the
# vendor upgrades those with ``request system software add``.
_VMHOST_MODELS = re.compile(
    r"(?:ACX5448|MX(?:204|301|304|2008|10003|10004|10008|10016)|NFX\d+|"
    r"PTX(?:1000|10001-20C|10002-60C|10008|10016)|QFX10002-60C|SRX(?:1600|2300|4120|4300|4700))(?!\d)",
    re.IGNORECASE,
)
# Chassis that take either kind of routing engine, and the names the VM host
# ones have in ``show chassis routing-engine`` ("Supported Routing Engines by
# Router") or as a part number.
_VMHOST_BY_ENGINE = re.compile(
    r"(?:MX(?:240|480|960|2010|2020)|EX92(?:04|08|14)|PTX[35]000|SRX5[468]00)(?!\d)", re.IGNORECASE
)
_VMHOST_ENGINE = re.compile(r"2X00x[68]|RE-2000x6|RE-S-1600x8|X[68]-\d+G|SRX5K-RE3|EX9200-RE2", re.IGNORECASE)
_MODULAR_EX = re.compile(r"EX(?:62|82|92)\d\d", re.IGNORECASE)


def _model_family(model: str | None) -> str:
    match = _MODEL_FAMILY.match((model or "").strip())
    return match.group(1).upper() if match else ""


# ── Replies ───────────────────────────────────────────────────────────────────

# A line that says a command failed. Warnings are not failures: a normal
# install prints several.
_FAILURE_LINE = re.compile(
    r"(?:^|\s)error:|\b(?:validation|installation|upgrade|verification|snapshot|command) (?:has )?failed\b|"
    r"\bnot enough (?:space|room)\b|\binsufficient (?:space|storage)\b|\bno space left\b|"
    r"\bno such file\b|\bpermission denied\b|\bincompatible\b|\baborted\b|"
    r"\bonly in-service upgrades? (?:is|are) supported\b",
    re.IGNORECASE,
)
_WARNING_LINE = re.compile(r"\s*(?:warning|notice)\b", re.IGNORECASE)
_YES_NO = re.compile(r"[\[(]\s*(?:y|yes|n|no)\s*[,/|]\s*(?:y|yes|n|no)\s*[\])]", re.IGNORECASE)


def _failure_line(output: str) -> str:
    """The line of a reply that says the command failed, or ``""``."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in lines:
        if _FAILURE_LINE.search(line) and not _WARNING_LINE.match(line):
            return line[:500]
    return " ".join(lines[:3])[:500] if show.command_rejected(output) else ""


# ``fpc0:`` / ``member0:`` / ``localre:`` over the part of a reply that one member printed.
_MEMBER_HEADER = re.compile(r"^\s*(localre|(?:fpc|member)\d+):\s*$", re.MULTILINE)


def _member_parts(output: str) -> list[str]:
    """What each Virtual Chassis member printed; the whole reply when it names none."""
    pieces = _MEMBER_HEADER.split(output)
    return pieces[2::2] or [output]


# Size, Used, Avail, Capacity, Mounted on: a long device name puts them on a
# line of their own. A full file system can show less than nothing available.
_STORAGE_ROW = re.compile(
    r"(?:^|\s)-?[\d.]+[BKMGTP]\s+-?[\d.]+[BKMGTP]\s+(?P<avail>-?\d+(?:\.\d+)?)(?P<unit>[BKMGTP])\s+\d+%\s+(?P<mount>/\S*)\s*$"
)
_UNITS = {unit: 1024**power for power, unit in enumerate("BKMGTP")}
# Where a platform really mounts /var.
_MOUNT_ALIAS = re.compile(r"^/(?:\.mount|cf)(?=/)")


def _device_path(path: str) -> str:
    return posixpath.normpath(_MOUNT_ALIAS.sub("", re.sub(r"/{2,}", "/", path)))


def _free_bytes(part: str) -> int | None:
    """The space available on the file system that holds ``/var/tmp``. The
    root file system is not taken for it when no ``/var`` is listed."""
    found: dict[str, int] = {}
    for line in part.splitlines():
        row = _STORAGE_ROW.search(line)
        if row:
            mount = _device_path(row["mount"])
            free = int(float(row["avail"]) * _UNITS[row["unit"]])
            found[mount] = min(free, found.get(mount, free))
    return found.get("/var/tmp", found.get("/var"))  # nosec B108 - a path on the device


# ``show chassis routing-engine``: one heading per chassis, ``Slot N:`` per engine.
_ENGINE_STATUS = re.compile(r"Routing Engine status", re.IGNORECASE)
_ENGINE_SLOT = re.compile(r"^\s*Slot (\d+):", re.IGNORECASE | re.MULTILINE)
_ENGINE_MODEL = re.compile(r"^[ \t]*Model[ \t]+(\S.*?)[ \t\r]*$", re.IGNORECASE | re.MULTILINE)

_CLEANUP_NOISE = re.compile(
    r"currently rotating log files.*|this operation can take up to.*|size\s+date\s+name|\{\S+\}", re.IGNORECASE
)
_CLEANUP_HEADING = re.compile(r"(?:list of files|director(?:y|ies)) to delete:", re.IGNORECASE)

# Statements the software add refuses, or that need the in-service procedure.
_SWITCHOVER_STATEMENTS = (
    (("chassis", "redundancy", "graceful-switchover"), "graceful Routing Engine switchover (GRES)"),
    (("routing-options", "nonstop-routing"), "nonstop active routing (NSR)"),
    (("protocols", "layer2-control", "nonstop-bridging"), "nonstop bridging"),
)


def _configured(config: str, statement: tuple[str, ...]) -> bool:
    """Whether a ``| display set`` configuration holds ``statement`` anywhere,
    in a group too, on a line that is not deactivated."""
    lines = [line.split() for line in config.splitlines()]
    inactive = [words[1:] for words in lines if len(words) > 1 and words[0] == "deactivate"]
    for words in lines:
        if not words or words[0] != "set":
            continue
        path = words[1:]
        holds = any(tuple(path[i : i + len(statement)]) == statement for i in range(len(path)))
        if holds and not any(path[: len(off)] == off for off in inactive):
            return True
    return False


@register_driver
class JuniperJunosDriver(Driver):
    device_types = ("juniper_junos",)
    vendor = "juniper"
    display_name = "Juniper Junos"
    show_commands = show.JUNIPER_JUNOS

    def route_table_commands(self) -> RouteTableCommands:
        # ``show route`` prints every routing instance's table already.
        return RouteTableCommands("show route summary", "show route", None)

    def build_netflow_config(self, cfg: NetflowConfig) -> list[str]:
        # Junos "set" form for j-flow / IPFIX sampling.  Emits the
        # sampling instance, template, and per-interface family-inet
        # sampling toggle.  Per-interface enablement assumes inet (IPv4)
        # family; sites running pure inet6 would need a follow-up edit.
        sampling_rate = max(cfg.sampling_rate, 1)
        template = cfg.record_name  # reuse the generic name as the template id
        instance = cfg.monitor_name  # and as the sampling-instance id
        cmds = [
            # Forwarding-options: sampling instance with collector + version.
            f"set forwarding-options sampling instance {instance} family inet "
            f"output flow-server {cfg.collector_ip} port {cfg.collector_port}",
            f"set forwarding-options sampling instance {instance} family inet "
            f"output flow-server {cfg.collector_ip} version9 template {template}",
            # Sampling input: rate=1 means "every packet"; Junos's
            # native knob is the same "1 out of N" ratio.
            f"set forwarding-options sampling instance {instance} input rate {sampling_rate}",
            # Services-style flow template (v9) with the same 5-tuple +
            # counters as the Cisco drivers emit.
            f"set services flow-monitoring version9 template {template} flow-active-timeout 60",
            f"set services flow-monitoring version9 template {template} template-refresh-rate packets 1000 seconds 60",
            f"set services flow-monitoring version9 template {template} ipv4-template",
        ]
        for intf in cfg.interfaces:
            cmds.append(f"set interfaces {intf} unit 0 family inet sampling input")
            cmds.append(f"set interfaces {intf} unit 0 family inet sampling output")
        return cmds

    def netflow_verify_command(self) -> str:
        # Junos exposes the sampling state under "show services accounting"
        # for the services-style template, and "show forwarding-options
        # sampling" for the instance.  The latter is the closest analogue
        # to Cisco's "show flow exporter" (proves the collector is wired
        # up) so it's what the driver returns.
        return "show forwarding-options sampling"

    def capture_running_config_command(self) -> str:
        # ``| display set`` prints the config as discrete "set ..." lines,
        # which is what Plexus's backup/diff code expects (text lines, not
        # the curly-brace tree).
        return "show configuration | display set"

    def parse_config_hostname(self, config_text: str) -> str:
        # ``set system host-name X`` (``| display set``) or ``host-name X;``
        # (the curly-brace tree).
        match = _CONFIG_HOST_NAME.search(str(config_text or ""))
        return match.group(1) if match else ""

    def vlan_show_command(self) -> str:
        return "show vlans"

    def neighbor_show_commands(self) -> list[tuple[str, str]]:
        # The template of the summary table carries every field Plexus stores.
        return [("lldp", "show lldp neighbors")]

    def parse_vlans(self, rows: list[dict]) -> list[dict]:
        # Junos names a VLAN first and prints its id as the "Tag" column.
        return self._parse_cisco_style_vlan_rows(rows)

    def parse_neighbors(self, protocol: str, rows: list[dict]) -> list[dict]:
        return self._parse_neighbor_rows(protocol, rows)

    def save_config_commands(self) -> list[str]:
        # Junos has no running-vs-startup split: ``commit`` persists the
        # candidate config.  Netmiko's ``save_config()`` on a Junos
        # session invokes commit itself, so the driver returns an empty
        # list to signal "no extra save step needed beyond commit".
        return []

    def snmpv3_show_existing_command(self) -> str:
        # Print just the SNMP stanza as set lines; mirrors what the Cisco
        # drivers do with "| include snmp-server".
        return "show configuration snmp | display set"

    def snmpv3_engine_id_show_command(self) -> str:
        # Junos persists the SNMP engine ID across reboots and does not
        # expose a routinely-configurable pin knob (the ``set snmp
        # engine-id`` form exists but is rarely used outside high-
        # security templates).  Returning an empty string short-circuits
        # the engine-ID pin step in the playbook - same pattern NX-OS
        # uses.  Sites that *do* pin engine IDs on Junos can subclass.
        return ""

    def snmpv3_engine_id_pin_command(self, engine_id: str) -> str:
        # Counterpart to the empty show command above.  Pin is a no-op.
        return ""

    def snmpv3_verify_users_command(self) -> str:
        return "show snmp v3 user"

    def show_version_command(self) -> str:
        return "show version"

    def serial_number_show_command(self) -> str:
        # ``show chassis hardware`` is the canonical way to read the
        # chassis serial on Junos; ``| match Chassis`` filters down to
        # the one line we want.  Anchoring on the word "Chassis " (with
        # trailing space) avoids matching the FPC/PIC chassis lines that
        # share the table.
        return "show chassis hardware | match Chassis"

    # ── Software upgrade capability surface ────────────────────────────────
    #
    # ``request system software add <package> reboot`` validates, installs
    # and reboots in one command, so there is no separate prestage
    # (``upgrade_has_discrete_prestage()`` stays False). Junos can install
    # without rebooting, but that leaves a package that any later reboot
    # applies, so Plexus never splits the two.
    #
    # The design, with what no vendor page confirmed, is
    # ``docs/superpowers/specs/2026-12-21-upgrade-juniper-junos-design.md``.
    # A reply that cannot be read refuses the device. Every command holding a
    # package is built by ``_package_path``, which takes a checked name only.

    def _package_path(self, image_path: str) -> str:
        folder, name = image_path[: len(PACKAGE_DIR)], image_path[len(PACKAGE_DIR) :]
        problem = self.upgrade_dest_path_problem(folder) or self.upgrade_image_problem(name)
        if problem:
            raise DriverInputError(problem)
        return folder + name

    # Releases and packages

    def parse_image_version(self, filename: str) -> str | None:
        if not _PACKAGE_NAME.fullmatch(filename):
            return None
        releases = {match.group(0).upper() for match in _RELEASE.finditer(filename)}
        return releases.pop() if len(releases) == 1 else None

    def upgrade_running_version(self, output: str) -> str | None:
        # A Virtual Chassis prints a version per member: members on different
        # releases are not running any one of them.
        if parse_show_version(output).os_device_type != "juniper_junos":
            return None
        releases = {junos_release(version) for version in software_versions(output)}
        return releases.pop() if len(releases) == 1 else None

    def upgrade_image_problem(self, filename: str, model: str | None = None) -> str:
        if not _PACKAGE_NAME.fullmatch(filename):
            return (
                "The image name is not a Junos package name: letters, digits, dots, hyphens and underscores, "
                "ending in .tgz"
            )
        if _VMHOST.search(filename):
            return "VM host packages are not supported"
        if _EVOLVED.search(filename):
            return "Junos OS Evolved packages are not supported"
        prefix = _PACKAGE_PREFIX.match(filename)
        if not prefix:
            return f"{filename} is not a Junos install package (junos-install, junos-srxsme, junos-arm-32 or jinstall)"
        if not self.parse_image_version(filename):
            return f"No single Junos release can be read from the image name {filename}: pick the right image"
        family = _model_family(model)
        if not family:
            return ""
        carried = _PACKAGE_FAMILY.search(filename)
        if prefix.group(0).lower() == "junos-arm-32":
            fits = bool(_ARM_32_MODELS.match((model or "").strip()))
        elif carried or prefix.group(0).lower() == "junos-srxsme":
            word = carried.group(1).lower() if carried else "srxsme"
            package = "SRX" if word.startswith("sr") else word.removeprefix("v").upper()
            fits = package == family or (package == "QFX" and bool(_EX_ON_QFX.match(model or "")))
        else:
            # A plain jinstall package is for QFX, MX and other routers.
            fits = prefix.group(0).lower() != "jinstall" or family not in ("SRX", "EX")
        return "" if fits else f"{filename} is not a package for {model}: pick the right image"

    def upgrade_release_problem(
        self, running: str | None, target: str | None, *, issu: bool = False, model: str | None = None
    ) -> str:
        if issu:
            return "In-service upgrade is not supported for Junos"
        if not running or not target:
            return f"The {'target' if running else 'running'} Junos release could not be read"
        if _EVOLVED.search(f"{running} {target}"):
            return "Junos OS Evolved is not supported"
        now, then = _parsed(running), _parsed(target)
        if now is None or then is None:
            return f"{target if now else running} is not a Junos release"
        backwards = _older(then, now)
        if backwards is None:
            return f"Plexus cannot tell whether {target} is newer than {running}"
        if backwards:
            return f"{target} is older than the running {running}: Plexus does not downgrade Junos"
        if _is_srx300_move(now, then, model):
            if (then.train, then.kind, then.build[0]) != ((24, 4), "R", 1):
                return f"The vendor gives no command to take {model} from {running} to {target}: pick 24.4R1 first"
            if (now.train, now.kind, now.build) not in _SRX300_SOURCES:
                return f"{model} can only move to 24.4R1 from 23.4R2-S3 or 24.2R2: upgrade to one of those first"
        return ""

    def upgrade_unvalidated_reason(self, running: str | None, target: str | None, model: str | None = None) -> str:
        now, then = _parsed(running or ""), _parsed(target or "")
        if now is None or then is None:
            return ""
        if _is_srx300_move(now, then, model):
            return (
                f"The configuration is not checked against {target}: the vendor's command for {model} skips it. "
                "This model cannot roll back from 24.4R1 with the rollback command"
            )
        if _below(now, _R21_2) and not _below(then, _R21_2):
            return (
                f"The configuration is not checked against {target}: a device below 21.2R1 cannot validate "
                "a package of 21.2R1 or later"
            )
        return ""

    # Refusals: read before anything changes

    def upgrade_refusal_commands(self) -> list[str]:
        return [
            "show version",
            "show chassis routing-engine",
            "show virtual-chassis",
            "show chassis cluster status",
        ]

    def upgrade_refusals(self, outputs: dict[str, str], config: str) -> list[str]:
        version = outputs.get("show version") or ""
        model = parse_show_version(version).model
        family = _model_family(model)
        if not family:
            return ["The device model could not be read from show version"]
        problems: list[str] = []
        if _EVOLVED.search(version):
            problems.append("Junos OS Evolved is not supported")
        engines = outputs.get("show chassis routing-engine") or ""
        problem = self._vmhost_problem(version, engines, model or "")
        if problem:
            problems.append(problem)
        if (model or "").upper().startswith("QFX3000"):
            problems.append("QFabric is not supported")

        members, problem = self._members(outputs.get("show virtual-chassis") or "", family)
        if problem:
            problems.append(problem)
        problem = self._engine_problem(engines, model or "", members)
        if problem:
            problems.append(problem)
        if family == "SRX":
            cluster = outputs.get("show chassis cluster status") or ""
            if re.search(r"^\s*Cluster ID:|\bRedundancy group:", cluster, re.IGNORECASE | re.MULTILINE):
                problems.append("SRX chassis clusters are not supported")
            elif not re.search(r"cluster is not enabled", cluster, re.IGNORECASE):
                problems.append("Whether the firewall is in a chassis cluster could not be read")

        if not re.search(r"^\s*set\s", config, re.MULTILINE):
            problems.append("The configuration could not be read, so GRES, NSR and nonstop bridging are not ruled out")
        for statement, name in _SWITCHOVER_STATEMENTS:
            if _configured(config, statement):
                problems.append(
                    f"{name} is configured: remove it before the upgrade, or upgrade by hand with an in-service upgrade"
                )
        if _configured(config, ("chassis", "satellite-management")):
            problems.append("Junos Fusion is not supported")
        return problems

    @staticmethod
    def _members(output: str, family: str) -> tuple[list[str], str]:
        """The Virtual Chassis member numbers, and why the device is refused for them."""
        states = virtual_chassis_members(output)
        members = [name.split()[1] for name in states]
        if states and family not in ("EX", "QFX"):
            return members, f"A Virtual Chassis of {family} devices is not supported"
        lost = [name for name, state in states.items() if state.split()[0] != MEMBER_PRESENT]
        if lost:
            return members, f"Virtual Chassis {', '.join(lost)} is not present: restore it first"
        # A platform without the feature rejects the command.
        none = show.command_rejected(output) or (
            family not in ("EX", "QFX") and re.search(r"not running|not (?:enabled|configured|supported)", output)
        )
        return members, "" if states or none else "The Virtual Chassis state could not be read"

    @staticmethod
    def _vmhost_problem(version: str, engines: str, model: str) -> str:
        if _VMHOST.search(version) or _VMHOST_MODELS.match(model):
            return "VM host platforms are not supported"
        names = _ENGINE_MODEL.findall(engines)
        for name in names:
            if _VMHOST_ENGINE.search(name):
                return f"VM host platforms are not supported (routing engine {name})"
        # A reply that is no engine status at all is refused by _engine_problem().
        if not names and _VMHOST_BY_ENGINE.match(model) and _ENGINE_STATUS.search(engines):
            return "The routing engine model could not be read, so a VM host is not ruled out"
        return ""

    @staticmethod
    def _engine_problem(output: str, model: str, members: list[str]) -> str:
        if not _ENGINE_STATUS.search(output):
            return "The number of routing engines could not be read"
        for part in _member_parts(output):
            slots = _ENGINE_SLOT.findall(part)
            # Without a heading per member, a fixed switch lists its Virtual
            # Chassis members as slots.
            per_member = (
                not _MEMBER_HEADER.search(output) and set(slots) <= set(members) and not _MODULAR_EX.match(model)
            )
            if len(slots) > 1 and not per_member:
                return "Two routing engines: upgrade by the vendor's dual-engine procedure"
        return ""

    def upgrade_member_count(self, outputs: dict[str, str]) -> int:
        return max(1, len(virtual_chassis_members(outputs.get("show virtual-chassis") or "")))

    # Verify: every member back, on the target

    def upgrade_members_commands(self, *, members: int = 1) -> list[str]:
        # ``all-members`` is documented for EX4200 and MX only; the plain
        # command counts when its reply has a part for every member.
        if members <= 1:
            return ["show version"]
        return ["show virtual-chassis", "show version", "show version all-members"]

    def upgrade_members_problem(self, outputs: dict[str, str], target: str, *, members: int = 1) -> str:
        if members > 1:
            states = virtual_chassis_members(outputs.get("show virtual-chassis") or "")
            lost = [name for name, state in states.items() if state.split()[0] != MEMBER_PRESENT]
            if lost:
                return f"Virtual Chassis {', '.join(lost)} is not present"
            if len(states) < members:
                return f"{len(states)} of {members} Virtual Chassis members are present"
        most = 0
        for command in ("show version", "show version all-members"):
            # The members that say what they run; one naming two releases runs neither.
            shown = [
                releases
                for part in _member_parts(outputs.get(command) or "")
                if (releases := {junos_release(version) for version in software_versions(part)})
            ]
            other = sorted({release or "an unknown release" for releases in shown for release in releases} - {target})
            if other:
                return f"A member runs {', '.join(other)}, not {target}" if members > 1 else f"Runs {', '.join(other)}"
            most = max(most, len(shown))
        if most >= members:
            return ""
        return (
            f"{most} of {members} Virtual Chassis members show the release they run"
            if members > 1
            else ("The running Junos release could not be read")
        )

    # Storage check

    def upgrade_storage_commands(self, *, members: int = 1) -> list[str]:
        # ``all-members`` is documented for EX4200 and MX only; the plain
        # command counts when its reply has a part for every member.
        plain = "show system storage"
        return [f"{plain} all-members", plain] if members > 1 else [plain]

    def upgrade_storage_needed(self, image_size: int, *, on_device: bool = False) -> int:
        # Plexus's own margin: the vendor gives no figure.
        return image_size * (11 if on_device else 22) // 10 + 1

    def upgrade_storage_problem(self, outputs: dict[str, str], needed_bytes: int, *, members: int = 1) -> str:
        for output in outputs.values():
            free = [_free_bytes(part) for part in _member_parts(output or "")]
            read = [value for value in free if value is not None]
            if len(read) < max(members, 1) or len(read) < len(free):
                continue
            if min(read) >= needed_bytes:
                return ""
            where = " on a Virtual Chassis member" if len(read) > 1 else ""
            return (
                f"Not enough free space for {PACKAGE_DIR}{where}: {max(min(read), 0) // 1024**2} MB free, "
                f"{-(-needed_bytes // 1024**2)} MB needed"
            )
        of_each = " of every Virtual Chassis member" if members > 1 else ""
        return f"The free space for {PACKAGE_DIR}{of_each} could not be read"

    # Transfer and image check

    def upgrade_default_dest_path(self) -> str:
        return PACKAGE_DIR

    def upgrade_dest_path_problem(self, dest_path: str) -> str:
        return "" if dest_path == PACKAGE_DIR else f"Junos packages are copied to {PACKAGE_DIR} only"

    def upgrade_checksum_show_command(self, image_path: str) -> str:
        return f"file checksum md5 {self._package_path(image_path)}"

    def parse_checksum(self, output: str) -> str | None:
        found = {value.lower() for value in re.findall(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{32}(?![0-9A-Za-z])", output or "")}
        return found.pop() if len(found) == 1 else None

    def upgrade_validate_command(self, image_path: str) -> str:
        return f"request system software validate {self._package_path(image_path)}"

    def parse_validate_problem(self, output: str) -> str:
        # The success text is not confirmed, so a reply without a failure
        # passes: the activate validates again on the device.
        if not (output or "").strip():
            return "The device did not say whether the package is valid"
        return _failure_line(output)

    # Prestage

    def upgrade_resources_show_command(self) -> str:
        return "show chassis routing-engine"

    def parse_resources(self, output: str) -> dict[str, float | None]:
        # The busiest engine. Newer releases print the CPU over 5 seconds to
        # 15 minutes: the last, longest one counts.
        idle = [
            values[-1]
            for part in re.split(r"Routing Engine status|^\s*Slot \d+:", output or "", flags=re.MULTILINE)
            if (values := [int(value) for value in re.findall(r"\bIdle\s+(\d+)\s*percent", part)])
        ]
        memory = [int(value) for value in re.findall(r"Memory utilization\s+(\d+)\s*percent", output or "")]
        return {
            "cpu_pct": float(100 - min(idle)) if idle else None,
            "memory_pct": float(max(memory)) if memory else None,
        }

    def upgrade_environment_show_commands(self) -> list[str]:
        return ["show chassis environment", "show chassis alarms", "show system alarms"]

    def parse_environment_state(self, outputs: dict[str, str]) -> dict:
        problems = [
            f"{item} is {status}"
            for item, status in chassis_environment(outputs.get("show chassis environment") or "").items()
            if re.search(r"check|fail|fault|bad", status)
        ]
        for command in ("show chassis alarms", "show system alarms"):
            for line in (outputs.get(command) or "").splitlines():
                # Without the time: the same alarm is raised again at each boot.
                alarm = re.search(r"\bMajor\b\s*(.*)$", line, re.IGNORECASE)
                if alarm:
                    problems.append(f"Major alarm: {' '.join((alarm[1] or line).split())[:160]}")
        return {"problems": list(dict.fromkeys(problems))}

    def upgrade_module_show_command(self) -> str:
        return "show chassis fpc"

    def parse_module_state(self, output: str) -> dict:
        modules = [
            {
                "chassis": None,
                "slot": int(name.split()[1]),
                "model": "",
                "card_type": "",
                "sw": None,
                "status": "ok" if state == "Online" else state.lower(),
                "supervisor": False,
                "role": None,
            }
            for name, state in fpc_states(output or "").items()
        ]
        return {"modular": True, "chassis_type": None, "modules": modules} if modules else {}

    def upgrade_cleanup_preview_command(self) -> str:
        return "request system storage cleanup dry-run"

    def upgrade_cleanup_command(self) -> str:
        return "request system storage cleanup no-confirm"

    def parse_cleanup_preview(self, output: str) -> list[str] | None:
        paths: list[str] = []
        listed = False
        for line in (output or "").splitlines():
            text = line.strip()
            if not text or _CLEANUP_NOISE.fullmatch(text):
                continue
            if _CLEANUP_HEADING.fullmatch(text):
                listed = True
                continue
            entry = re.search(r"(?:^|\s)(/.*)$", text)
            if not listed or not entry:
                return None
            paths.append(entry.group(1))
        return paths if listed else None

    def upgrade_cleanup_problem(self, output: str, image_path: str, running: str | None) -> str:
        now = _parsed(running or "")
        if now is None or _below(now, _R17_3):
            return "This release cannot clean its storage without asking (17.3R1 and later can)"
        paths = self.parse_cleanup_preview(output)
        if paths is None:
            return "The list of files the cleanup would delete could not be read"
        kept = (self._package_path(image_path), _ROLLBACK_DIR)
        for path in paths:
            entry = _device_path(path)
            inside = entry == _ROLLBACK_DIR or entry.startswith(_ROLLBACK_DIR + "/")
            holds = any(item == entry or item.startswith(entry.rstrip("/") + "/") for item in kept)
            # A pattern could stand for either.
            pattern = any(char in entry for char in "*?[") and (
                any(fnmatch.fnmatch(item, entry) for item in kept) or fnmatch.fnmatch(f"{_ROLLBACK_DIR}/x", entry)
            )
            if inside or holds or pattern:
                return f"The cleanup would delete {path}, which the upgrade or a rollback needs"
        return ""

    def upgrade_alternate_copy_command(self, model: str, *, members: int = 1) -> str:
        if _model_family(model) != "EX" or model.upper().startswith("EX4650"):
            raise DriverCapabilityError(f"{model or 'This device'} has no alternate partition to copy the release to")
        return "request system snapshot slice alternate" + (" all-members" if members > 1 else "")

    def upgrade_alternate_copy_show_command(self) -> str:
        return "show system snapshot media internal"

    def parse_alternate_copy_problem(self, output: str) -> str:
        if not (output or "").strip():
            return "The device did not say whether the release was copied to the alternate partition"
        return _failure_line(output)

    # Activate and reload

    def upgrade_activate_commands(self, image_path: str, *, issu: bool = False) -> list[str]:
        if issu:
            raise DriverCapabilityError("Junos driver has no in-service (ISSU) activate; use a full reload")
        # The device validates the package by default. ``no-validate`` is sent
        # only where the vendor calls for it (``upgrade_activate_commands_from``).
        return [f"request system software add {self._package_path(image_path)} reboot"]

    def upgrade_activate_commands_from(
        self, image_path: str, *, running: str | None, model: str | None, issu: bool = False
    ) -> list[str]:
        commands = self.upgrade_activate_commands(image_path, issu=issu)
        path = self._package_path(image_path)
        name = path[len(PACKAGE_DIR) :]
        target = self.parse_image_version(name)
        problem = self.upgrade_image_problem(name, model) or self.upgrade_release_problem(running, target, model=model)
        now, then = _parsed(running or ""), _parsed(target or "")
        srx300_move = now is not None and then is not None and _is_srx300_move(now, then, model)
        if srx300_move and not re.match(r"junos-install-(?:srsxme|srxsme)-", name, re.IGNORECASE):
            problem = problem or f"{model} takes the junos-install-srsxme package of 24.4R1: pick the right image"
        if problem:
            raise DriverInputError(problem)
        if srx300_move:
            return [f"request system software add {path} no-copy no-validate reboot"]
        if self.upgrade_unvalidated_reason(running, target, model):
            return [f"request system software add {path} no-validate reboot"]
        return commands

    def upgrade_activate_prompt(self, output: str, *, issu: bool = False) -> UpgradeAnswer | None:
        # No confirmation prompt is documented, so none is ever answered.
        lines = [line for line in (output or "").splitlines() if line.strip()]
        if not lines:
            return None
        last = lines[-1].strip()
        unfinished = not output.endswith(("\n", "\r"))
        if _YES_NO.search(last) or (unfinished and last[-1] in ":?"):
            return UpgradeAnswer("", f"The device asked a question Plexus does not answer: {last[:200]}")
        return None

    def upgrade_activate_failure(self, output: str) -> str:
        return _failure_line(output or "")

    def upgrade_reboot_wait(self, *, members: int = 1) -> int:
        return (45 if members > 1 else 30) * 60

    # Commit or confirm

    def upgrade_commit_command(self) -> str:
        # The release the device boots is the one it runs: there is nothing
        # to commit. ``commit`` and ``commit confirmed`` act on configuration.
        return ""

    # Rollback: by hand

    def upgrade_rollback_advice(
        self, model: str | None, running: str | None, *, members: int = 1, alternate_copied: bool = False
    ) -> list[str]:
        family = _model_family(model)
        now = _parsed(running or "")
        if _SRX300_SERIES.match(model or "") and (now is None or not _below(now, _R24_4)):
            return [f"{model} cannot roll back from 24.4R1: install the older package as a downgrade"]
        rollback = "request system software rollback"
        if members > 1 and re.match(r"EX4200(?!\d)", model or "", re.IGNORECASE):
            rollback += " all-members"
        steps = [
            f"Run '{rollback}' to return to the package installed before this one",
            "Run 'request system reboot' for it to take effect",
        ]
        if alternate_copied and family == "EX":
            steps.append(
                "If the device cannot run its current partition, 'request system reboot slice alternate' boots "
                "the release copied there before the upgrade"
            )
        return steps

    def parse_serial_number(self, output: str) -> str | None:
        # The Junos table is whitespace-aligned, e.g.:
        #   Item             Version  Part number  Serial number  Description
        #   Chassis                                JN12345AB      EX4300-48T
        # We anchor on lines that *start* with "Chassis" (not lines
        # that merely contain it - "Routing Engine 0" lines also list
        # the chassis description) and pick the first token that looks
        # like a serial (alphanumeric, length >= 6).  Length filter
        # rules out the empty Version / Part-number columns that may
        # appear on chassis rows where those fields are blank.
        for line in output.splitlines():
            stripped = line.strip()
            if not stripped.startswith("Chassis"):
                continue
            # Drop the "Chassis" label itself and look at the remaining
            # whitespace-separated columns.
            rest = stripped[len("Chassis") :].split()
            # A Junos serial is alphanumeric and mixes letters and digits
            # (e.g. "JN12345AB"). On models where the Chassis row also carries
            # a Part number (e.g. "750-012345"), the old first-alnum-token
            # rule returned the part number. Prefer a token that has both a
            # letter and a digit; treat all-digit tokens (part numbers) as
            # non-serials; fall back to the first alnum token otherwise.
            fallback = None
            for token in rest:
                core = token.replace("-", "")
                if len(token) < 6 or not core.isalnum():
                    continue
                if core.isdigit():
                    # All-digit (part number / numeric column), not a serial.
                    continue
                if fallback is None:
                    fallback = token
                if any(c.isalpha() for c in core) and any(c.isdigit() for c in core):
                    return token
            return fallback
        return None
