"""The Cisco NX-OS upgrade methods of ``CiscoNXOSDriver``: what is sent, what
is read from the replies and how the install's questions are answered. All
switch output is invented."""

import pytest
from netcontrol.drivers import DriverCapabilityError, DriverInputError, get_driver
from netcontrol.drivers.base import UpgradeAnswer, flash_free_bytes

DRIVER = get_driver("cisco_nxos")
IMAGE = "nxos64-cs.10.6.2.F.bin"
PATH = f"bootflash:{IMAGE}"
MB = 1024 * 1024
REFUSED = "                       ^\n% Invalid command at '^' marker.\n"

# ── Releases and image names ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("filename", "version"),
    [
        ("nxos64-cs.10.6.2.F.bin", "10.6(2)"),
        ("nxos64-cs.10.6.3s.F.bin", "10.6(3s)"),
        ("nxos64-cs.10.5.4.M.bin", "10.5(4)"),
        ("nxos64-msll.10.5.3.F.bin", "10.5(3)"),
        ("nxos64-s1.10.5.3.bin", "10.5(3)"),
        ("nxos64-s1-dpu.10.6.2.F.bin", "10.6(2)"),
        ("nxos64-msx.10.6.2n.F.bin", "10.6(2n)"),
        ("nxos.9.3.16.bin", "9.3(16)"),
        ("nxos.7.0.3.I7.9.bin", "7.0(3)I7(9)"),
    ],
)
def test_version_of_each_image_name_form(filename, version):
    assert DRIVER.upgrade_image_version(filename) == version
    assert DRIVER.upgrade_image_problem(filename) == ""
    assert DRIVER.upgrade_activate_commands(f"bootflash:{filename}") == [f"install all nxos bootflash:{filename}"]


BAD_NAMES = [
    "",
    "nxos64-cs.bin",
    "cat9k_iosxe.17.15.05.SPA.bin",
    "nxos64-cs.10.6.2.F.bin.txt",
    "nxos64-zz.10.6.2.F.bin",
    "nxos64-cs.10.6.F.bin",
    "NXOS64-CS.10.6.2.F.BIN",
    "n9000-epld.10.5.2.F.img",
    "nxos64-cs.CSCxx00000-1.0.0-10.6.2.lib32_64_n9000.rpm",
    "nxos64-cs.10.6.2.F.bin\n",
    "nxos64-cs.10.6.2.F.bin non-interruptive",
    "nxos64-cs.10.6.2.F.bin ; reload",
    "nxos64-cs.10.6.2.F.bin\nreload",
    "../nxos64-cs.10.6.2.F.bin",
]


@pytest.mark.parametrize("filename", BAD_NAMES)
def test_bad_image_name_is_refused_and_never_reaches_a_command(filename):
    assert DRIVER.upgrade_image_version(filename) is None
    assert "is not the name of an NX-OS image" in DRIVER.upgrade_image_problem(filename)
    for build in (
        DRIVER.upgrade_activate_commands,
        DRIVER.upgrade_checksum_show_command,
        DRIVER.upgrade_compatibility_show_command,
        DRIVER.upgrade_impact_show_command,
    ):
        with pytest.raises(DriverInputError):
            build(f"bootflash:{filename}")


@pytest.mark.parametrize(
    "path",
    [IMAGE, f"flash:{IMAGE}", f"tftp://192.0.2.9/{IMAGE}", f"bootflash://sup-standby/{IMAGE}", f"bootflash:x/{IMAGE}"],
)
def test_only_the_bootflash_of_the_active_supervisor_is_installed_from(path):
    with pytest.raises(DriverInputError):
        DRIVER.upgrade_activate_commands(path)


def test_path_is_sent_as_the_caller_spelled_it():
    assert DRIVER.image_filesystem == "bootflash:"
    assert DRIVER.upgrade_activate_commands(f"bootflash:///{IMAGE}") == [f"install all nxos bootflash:///{IMAGE}"]


@pytest.mark.parametrize(
    ("model", "filename", "fits"),
    [
        ("N9K-C93180YC-EX", "nxos64-cs.10.6.2.F.bin", True),
        ("C93180YC-EX", "nxos64-s1.10.6.2.F.bin", False),
        ("N9K-C9808", "nxos64-s1.10.6.2.F.bin", True),
        ("C9808", "nxos64-cs.10.6.2.F.bin", False),
        ("N9364E-SG2-Q", "nxos64-cs.10.6.2.F.bin", False),
        ("N9364E-SG2-Q", "nxos64-s1.10.6.2.F.bin", True),
        ("N9324C-SE1U", "nxos64-s1.10.6.2.F.bin", False),
        ("N9324C-SE1U", "nxos64-s1-dpu.10.6.2.F.bin", True),
        ("N9164E-NS4-O", "nxos64-msx.10.6.2n.F.bin", True),
        ("N9K-X9636C-R", "nxos64-cs.10.6.2.F.bin", False),
        ("N9K-C9508-FM-R2", "nxos64-msll.10.6.2.F.bin", True),
        ("C9508", "nxos64-msll.10.6.2.F.bin", True),
        ("C9508", "nxos64-s1.10.6.2.F.bin", False),
        # Not known here: the switch's own impact check decides.
        ("N3K-C3172PQ", "nxos.9.3.16.bin", True),
        (None, "nxos64-s1.10.6.2.F.bin", True),
    ],
)
def test_image_prefix_has_to_fit_a_known_model(model, filename, fits):
    problem = DRIVER.upgrade_image_problem(filename, model)
    assert (problem == "") is fits
    if not fits:
        assert problem.startswith(f"{filename} does not fit the {model}")


def _show_version(line: str) -> str:
    return (
        "Cisco Nexus Operating System (NX-OS) Software\n"
        "the GNU Lesser General Public License (LGPL) Version 2.1\n\n"
        f"Software\n  BIOS: version 05.51\n{line}\n"
        "  NXOS image file is: bootflash:///nxos64-cs.10.6.2.F.bin\n\n"
        "Hardware\n  cisco Nexus9000 C93180YC-EX chassis\n  Device name: lab-nx-01\n"
    )


@pytest.mark.parametrize(
    ("line", "version"),
    [
        (" NXOS: version 10.6(2)", "10.6(2)"),
        ("  NXOS: version 10.6(3s) [Feature Release]", "10.6(3s)"),
        ("  NXOS: version 10.6(2)F", "10.6(2)"),
        ("  system:    version 7.0(3)I7(9)", "7.0(3)I7(9)"),
        # No release line: the licence's "Version 2.1" is not taken for one.
        ("  NXOS: not shown", None),
    ],
)
def test_running_version_from_show_version(line, version):
    assert DRIVER.upgrade_running_version(_show_version(line)) == version


def test_running_version_of_another_system_or_an_empty_reply_is_none():
    assert DRIVER.upgrade_running_version("Cisco IOS XE Software, Version 17.15.05\n") is None
    assert DRIVER.upgrade_running_version("") is None


def test_image_and_show_version_agree_only_on_the_same_release():
    running = DRIVER.upgrade_running_version(_show_version(" NXOS: version 10.6(3)"))
    assert DRIVER.upgrade_image_version("nxos64-cs.10.6.3.F.bin") == running
    assert DRIVER.upgrade_image_version("nxos64-cs.10.6.3s.F.bin") != running


@pytest.mark.parametrize(
    ("running", "target", "issu", "refused"),
    [
        ("9.3(16)", "10.6(2)", False, ""),
        ("10.6(2)", "10.6(2)", True, ""),
        ("10.5(3)", "10.4(6)", False, "10.5(4)M or later first"),
        ("10.5(1)", "10.4(7)", False, "10.5(4)M or later first"),
        ("10.5(4)", "10.4(6)", False, ""),
        ("10.5(3)", "10.4(5)", False, ""),
        ("10.4(6)", "10.5(2)", False, "10.5(4)M or later instead"),
        ("10.4(6)", "10.5(4)", False, ""),
        ("10.4(6)", "10.6(2)", False, "known defect"),
        ("10.4(7)", "10.6(2)", False, "known defect"),
        ("10.6(2)", "10.5(4)", False, ""),
        ("10.6(2)", "10.5(4)", True, "never in-service"),
        ("10.6(10)", "10.6(9)", True, "never in-service"),
        ("10.6(9)", "10.6(10)", True, ""),
        (None, "10.6(2)", False, "running release could not be read"),
        ("10.6(2)", "", False, "target release could not be read"),
    ],
)
def test_release_steps_cisco_does_not_support(running, target, issu, refused):
    problem = DRIVER.upgrade_release_problem(running, target, issu=issu)
    assert refused in problem and bool(problem) == bool(refused)


# ── Storage check ───────────────────────────────────────────────────────────


def _dir(free: int, where: str = "bootflash://sup-local") -> str:
    return (
        "       4096    Jan 05 10:00:00 2026  .rpmstore/\n"
        " 2000000000    Jan 05 10:05:00 2026  nxos.9.3.16.bin\n\n"
        f"Usage for {where}\n 2100000000 bytes used\n {free} bytes free\n {2100000000 + free} bytes total\n"
    )


def test_storage_is_read_on_each_supervisor():
    assert DRIVER.upgrade_storage_commands() == ["dir bootflash:"]
    both = DRIVER.upgrade_storage_commands(dual_supervisor=True)
    assert both == ["dir bootflash:", "dir bootflash://sup-standby/"]
    assert DRIVER.upgrade_storage_problem(dict.fromkeys(both, _dir(3000 * MB)), 2200 * MB) == ""
    assert flash_free_bytes(_dir(7)) == 7


def test_full_flash_names_the_figures_and_asks_the_operator_to_delete():
    problem = DRIVER.upgrade_storage_problem({"dir bootflash:": _dir(100 * MB)}, 2200 * MB)
    assert problem.startswith("Not enough free space on bootflash:: 100 MB free, 2200 MB needed")
    assert "Plexus deletes nothing" in problem
    # Exactly the needed space is not enough, as in the shared flow.
    assert DRIVER.upgrade_storage_problem({"dir bootflash:": _dir(MB)}, MB)


def test_full_or_unreadable_standby_flash_is_a_problem():
    outputs = {"dir bootflash:": _dir(3000 * MB), "dir bootflash://sup-standby/": _dir(0, "bootflash://sup-remote")}
    assert "bootflash://sup-standby/: 0 MB free" in DRIVER.upgrade_storage_problem(outputs, 2200 * MB)
    outputs["dir bootflash://sup-standby/"] = "No such file or directory\n"
    assert DRIVER.upgrade_storage_problem(outputs, 1) == (
        "The free space on bootflash://sup-standby/ could not be read"
    )
    assert "was not read" in DRIVER.upgrade_storage_problem({}, 1)


# ── Transfer and image check ────────────────────────────────────────────────


def _features(scp: str = "enabled", onep: str = "disabled") -> str:
    return (
        "Feature Name          Instance  State\n--------------------  --------  --------\n"
        f"bgp                    1          enabled(not-running)\nonep                   1          {onep}\n"
        f"scpServer              1          {scp}\nsftpServer             1          disabled\n"
    )


def test_scp_server_has_to_be_on():
    assert DRIVER.parse_transfer_problem(_features()) == ""
    assert "'feature scp-server'" in DRIVER.parse_transfer_problem(_features(scp="disabled"))


@pytest.mark.parametrize("reply", ["", REFUSED, "sftpServer             1          enabled\n"])
def test_scp_server_that_cannot_be_read_is_a_problem(reply):
    assert "does not say" in DRIVER.parse_transfer_problem(reply)


def test_checksum_is_the_bare_digest():
    digest = "0123456789abcdef0123456789abcdef"
    assert DRIVER.upgrade_checksum_show_command(PATH) == f"show file {PATH} md5sum"
    assert DRIVER.parse_checksum(f"{digest.upper()}\n") == digest
    for reply in ("", REFUSED, digest[:-1], f"{digest}{digest}", f"{digest}\n{digest[::-1]}\n", f"error {digest}"):
        assert DRIVER.parse_checksum(reply) is None


CLEAN = "Checking incompatible configuration(s) for vdc 'lab-nx-01':\n-----------------------\nNo incompatible configurations\n"


def test_compatibility_reply_has_to_be_clean_in_every_section():
    assert DRIVER.upgrade_compatibility_show_command(PATH) == f"show incompatibility-all nxos {PATH}"
    assert DRIVER.parse_compatibility_problem(CLEAN) == ""
    found = CLEAN + "\nChecking dynamic incompatibilities:\n-----------\n1) Service : lab , Capability : CAP_LAB\n"
    assert "Service : lab , Capability : CAP_LAB" in DRIVER.parse_compatibility_problem(found)
    assert DRIVER.parse_compatibility_problem("") == "The compatibility check gave no answer"
    assert "refused" in DRIVER.parse_compatibility_problem(REFUSED)


# The layout of the replies in Cisco's bug reports CSCvx02717 and CSCwh29075.
DYNAMIC = "\nChecking dynamic incompatibilities:\n-----------------------------------\nNo incompatible configurations\n"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("colon", [":", ""])
def test_compatibility_headings_are_no_finding_with_or_without_a_colon(colon, newline):
    reply = (CLEAN + DYNAMIC).replace(":\n", f"{colon}\n").replace("\n", newline)
    assert DRIVER.parse_compatibility_problem(reply) == ""
    # A heading alone is no clean answer.
    assert "no answer" in DRIVER.parse_compatibility_problem(reply.replace("No incompatible configurations", ""))
    found = reply.replace("No incompatible configurations", "1) Service : lab , Capability : CAP_LAB", 1)
    problem = DRIVER.parse_compatibility_problem(found)
    assert problem == "The image does not support this configuration: 1) Service : lab , Capability : CAP_LAB"


@pytest.mark.parametrize(
    "line",
    [
        "Checking failed",
        "Checking dynamic incompatibilities failed",
        "Checking incompatible configuration(s) for vdc 'lab-nx-01' timed out",
    ],
)
def test_other_text_after_a_compatibility_heading_is_a_finding(line):
    assert line in DRIVER.parse_compatibility_problem(f"{CLEAN}\n{line}\n")


def _impact(*rows: str) -> str:
    return (
        "Installer will perform compatibility check first. Please wait.\n"
        'Verifying image bootflash:/nxos64-cs.10.6.2.F.bin for boot variable "nxos".\r'
        "[####################] 100% -- SUCCESS\r\n\r\n"
        "Compatibility check is done:\n"
        "Module  bootable          Impact  Install-type  Reason\n"
        "------  --------  --------------  ------------  ------\n" + "".join(f"{row}\n" for row in rows) + "\n"
        "Images will be upgraded according to following table:\n"
        "Module       Image                  Running-Version(pri:alt)           New-Version  Upg-Required\n"
        "------  ----------  ----------------------------------------  --------------------  ------------\n"
        "     1        nxos                                   9.3(16)               10.6(2)           yes\n\n"
    )


DISRUPTIVE = _impact("     1       yes      disruptive         reset  default upgrade is not hitless")
HITLESS = _impact("     1       yes  non-disruptive         reset")
NOT_BOOTABLE = _impact(
    "     1       yes      disruptive         reset  default upgrade is not hitless",
    "    27        no            none          none  Incompatible image",
)


def test_impact_command_asks_for_the_kind_of_upgrade_that_will_run():
    assert DRIVER.upgrade_impact_show_command(PATH) == f"show install all impact nxos {PATH}"
    assert DRIVER.upgrade_impact_show_command(PATH, issu=True) == f"show install all impact nxos {PATH} non-disruptive"


def test_impact_table_is_read_per_module():
    impact = DRIVER.parse_upgrade_impact(NOT_BOOTABLE)
    assert impact["unread"] == []
    assert impact["modules"][0] == {
        "module": 1,
        "bootable": True,
        "impact": "disruptive",
        "install_type": "reset",
        "reason": "default upgrade is not hitless",
    }
    assert [(m["module"], m["bootable"]) for m in impact["modules"]] == [(1, True), (27, False)]
    assert DRIVER.parse_upgrade_impact(NOT_BOOTABLE.replace("\n", "\r\r\n")) == impact
    wrapped = _impact(
        "     1       yes      disruptive         reset  default upgrade", "                 is not hitless"
    )
    assert DRIVER.parse_upgrade_impact(wrapped)["modules"][0]["reason"] == "default upgrade is not hitless"


@pytest.mark.parametrize(
    ("output", "issu", "problem"),
    [
        (DISRUPTIVE, False, ""),
        (HITLESS, False, ""),
        (HITLESS, True, ""),
        (DISRUPTIVE, True, "module 1 would be disruptive, not non-disruptive (default upgrade is not hitless)"),
        (NOT_BOOTABLE, False, "module 27 cannot boot the image (Incompatible image)"),
        (_impact("     1       yes  non-disruptive"), True, "could not be read"),
        (_impact(), False, "no compatibility table"),
        ("", False, "no compatibility table"),
        (HITLESS + "Pre-upgrade check failed. Return code 0x40930011\n", False, "Pre-upgrade check failed"),
        (REFUSED, False, "refused the command"),
    ],
)
def test_impact_decides(output, issu, problem):
    found = DRIVER.upgrade_impact_problem(output, issu=issu)
    assert problem in found and bool(found) == bool(problem)


# ── Prestage ────────────────────────────────────────────────────────────────


def _modules(standby: str = "ha-standby", line_card: str = "ok") -> str:
    return (
        "Mod Ports             Module-Type                       Model          Status\n"
        "--- ----- ------------------------------------- --------------------- ---------\n"
        f"1    48   48x10G Ethernet Module                N9K-X9748            {line_card}\n"
        "27   0    Supervisor Module                     N9K-SUP-A            active *\n"
        f"28   0    Supervisor Module                     N9K-SUP-A            {standby}\n"
        "29   0    System Controller                     N9K-SC-A             active\n"
        "30   0    System Controller                     N9K-SC-A             standby\n\n"
        "Mod  Sw                       Hw    Slot\n---  ----------------------  ------ ----\n"
        "1    10.5(4)                  1.0    LC1\n27   10.5(4)                  1.0    SUP1\n\n"
        "Xbar Ports             Module-Type                       Model          Status\n"
        "---- ----- ------------------------------------- --------------------- ---------\n"
        "22   0    Fabric Module                         N9K-C9504-FM         ok\n"
    )


def test_modules_of_a_healthy_chassis():
    state = DRIVER.parse_module_state(_modules())
    assert state["modular"] is True
    by_slot = {module["slot"]: module for module in state["modules"]}
    assert set(by_slot) == {1, 22, 27, 28, 29, 30}
    assert {module["status"] for module in state["modules"]} == {"ok"}
    assert (by_slot[27]["role"], by_slot[28]["role"]) == ("active", "standby")
    assert by_slot[27]["supervisor"] and not by_slot[29]["supervisor"]
    assert (by_slot[1]["sw"], by_slot[1]["model"]) == ("10.5(4)", "N9K-X9748")


@pytest.mark.parametrize(
    ("kwargs", "slot", "status"),
    [
        ({"standby": "powered-up"}, 28, "powered-up"),
        ({"standby": "standby"}, 28, "standby"),
        ({"line_card": "powered-dn"}, 1, "powered-dn"),
        ({"line_card": "Failure (code 7)"}, 1, "not readable"),
    ],
)
def test_module_that_is_not_healthy_keeps_its_status(kwargs, slot, status):
    modules = DRIVER.parse_module_state(_modules(**kwargs))["modules"]
    assert [(m["slot"], m["status"]) for m in modules if m["status"] != "ok"] == [(slot, status)]
    assert next(m["role"] for m in modules if m["slot"] == slot) is None


@pytest.mark.parametrize(
    ("shown", "sw"),
    [("10.6(3s)", "10.6(3s)"), ("10.6(3)F", "10.6(3)"), ("7.0(3)I7(9)", "7.0(3)I7(9)"), ("NA", None), ("--", None)],
)
def test_module_release_is_spelled_like_the_running_release(shown, sw):
    output = _modules().replace("1    10.5(4)  ", f"1    {shown}  ")
    assert output != _modules()
    assert next(m["sw"] for m in DRIVER.parse_module_state(output)["modules"] if m["slot"] == 1) == sw


def test_fixed_switch_is_not_modular():
    fixed = (
        "Mod Ports             Module-Type                       Model          Status\n"
        "--- ----- ------------------------------------- --------------------- ---------\n"
        "1    54   48x10G+6x40G Supervisor               N9K-C93180YC-EX       active *\n"
    )
    state = DRIVER.parse_module_state(fixed)
    assert state["modular"] is False and state["modules"][0]["status"] == "ok"
    assert DRIVER.parse_module_state(REFUSED) == {}


def _redundancy(state: str) -> str:
    return (
        "Redundancy mode\n---------------\n      administrative:   HA\n         operational:   HA\n\n"
        "This supervisor (sup-1)\n-----------------------\n    Supervisor state:   Active\n\n"
        f"Other supervisor (sup-2)\n------------------------\n    Supervisor state:   {state}\n"
    )


def test_redundancy_states():
    ready = DRIVER.parse_redundancy_state(_redundancy("HA standby"))
    assert (ready["redundant"], ready["standby_hot"], ready["operating_mode"]) == (True, True, "ha")
    cold = DRIVER.parse_redundancy_state(_redundancy("Offline"))
    assert (cold["redundant"], cold["standby_hot"], cold["peer_state"]) == (True, False, "Offline")
    for reply in (_redundancy("Not present"), REFUSED, ""):
        assert DRIVER.parse_redundancy_state(reply)["redundant"] is False


def test_environment_problems():
    text = (
        "Fan:\nFan             Model                Hw     Direction     Status\n"
        "Fan1(sys_fan1)  LAB-FAN-1            --     front-to-back  Ok\n"
        "Fan2(sys_fan2)  LAB-FAN-1            --     front-to-back  Failure\n\n"
        "Power Supply:\nSupply    Model        Output     Capacity    Status\n"
        "1         LAB-PAC-1    120 W      650 W       Ok\n2         LAB-PAC-1    0 W        650 W       Shutdown\n"
    )
    [command] = DRIVER.upgrade_environment_show_commands()
    problems = DRIVER.parse_environment_state({command: text})["problems"]
    assert problems == ["fan Fan2(sys_fan2) is failure", "PS 2 is shutdown"]
    assert DRIVER.parse_environment_state({command: REFUSED}) == {"problems": []}


def test_resources():
    text = (
        "Load average:   1 minute: 0.40   5 minutes: 0.50   15 minutes: 0.45\n"
        "CPU states  :   5.00% user,   2.50% kernel,   92.50% idle\n"
        "Memory usage:   24000000K total,   6000000K used,   18000000K free\n"
    )
    assert DRIVER.parse_resources(text) == {"cpu_pct": 7.5, "memory_pct": 25.0}
    assert DRIVER.parse_resources(REFUSED) == {"cpu_pct": None, "memory_pct": None}


def test_configuration_session_and_save():
    assert DRIVER.parse_session_problem("There are no active configuration sessions\n") == ""
    assert "lab-change" in DRIVER.parse_session_problem("Name          Owner\nlab-change    operator\n")
    assert DRIVER.parse_session_problem("").endswith("no reply")
    assert DRIVER.parse_save_problem("[########] 100%\nCopy complete.\n") == ""
    assert "Copy failed" in DRIVER.parse_save_problem("Copy failed: startup-config is locked\n")
    assert DRIVER.parse_save_problem("").endswith("no reply")


# ── Activate and reload ─────────────────────────────────────────────────────

QUESTION = "Do you want to continue with the installation (y/n)?  [n] "


def test_activate_commands_never_hold_a_keyword_that_skips_checks():
    assert DRIVER.upgrade_supports_issu() is True
    assert DRIVER.upgrade_activate_commands(PATH) == [f"install all nxos {PATH}"]
    assert DRIVER.upgrade_activate_commands(PATH, issu=True) == [f"install all nxos {PATH} non-disruptive"]
    assert DRIVER.upgrade_activate_commands(PATH, skip_epld=True) == [f"install all nxos {PATH} skip-epld"]


def test_the_install_question_is_answered_once_by_the_table():
    assert DRIVER.upgrade_activate_prompt(DISRUPTIVE) is None
    assert DRIVER.upgrade_activate_prompt(DISRUPTIVE + QUESTION) == UpgradeAnswer("y")
    assert DRIVER.upgrade_activate_prompt(HITLESS + QUESTION, issu=True) == UpgradeAnswer("y")
    # The question arrives in pieces; the echo of the answer ends it.
    assert DRIVER.upgrade_activate_prompt(DISRUPTIVE + "Do you want to continue with the") is None
    assert DRIVER.upgrade_activate_prompt(DISRUPTIVE + QUESTION[:-6]) == UpgradeAnswer("y")
    assert DRIVER.upgrade_activate_prompt(DISRUPTIVE + QUESTION + "y\n\nInstall is in progress, please wait.\n") is None
    again = DRIVER.upgrade_activate_prompt(DISRUPTIVE + QUESTION + "y\n" + QUESTION)
    assert again and again.answer == "n" and "asked again" in again.reason


@pytest.mark.parametrize(
    ("output", "issu", "reason"),
    [
        (DISRUPTIVE, True, "would be disruptive"),
        (NOT_BOOTABLE, False, "cannot boot"),
        ("", False, "no compatibility table"),
    ],
)
def test_the_install_is_declined_when_the_table_does_not_match(output, issu, reason):
    answer = DRIVER.upgrade_activate_prompt(output + QUESTION, issu=issu)
    assert answer and answer.answer == "n" and reason in answer.reason


@pytest.mark.parametrize(
    ("question", "answer"),
    [
        ("Do you want to continue (y/n) ?  [n]", "n"),
        ("Do you want to overwrite the boot variables (y/n)?[n]", "n"),
        ("Continue without saving? [yes/no]: ", "no"),
        ("Which supervisor?", ""),
        ("Password: ", ""),
        ("--More--", ""),
    ],
)
def test_an_unexpected_prompt_never_gets_a_go_ahead(question, answer):
    found = DRIVER.upgrade_activate_prompt(DISRUPTIVE + question)
    assert found and found.answer == answer and question.strip() in found.reason


@pytest.mark.parametrize("line", ["lab-nx-01# ", "[#####     ]  45%", "Performing module support checks."])
def test_progress_and_the_switch_prompt_are_no_question(line):
    assert DRIVER.upgrade_activate_prompt(DISRUPTIVE + line) is None


def test_failure_lines():
    line = "Install has failed. Return code 0x40930011 (lab failure)."
    assert DRIVER.upgrade_activate_failure(f"{DISRUPTIVE}{QUESTION}y\n{line}\n") == line
    assert "No space left" in DRIVER.upgrade_activate_failure("copy: No space left on device\n")
    assert (
        DRIVER.upgrade_activate_failure(DISRUPTIVE + "Finishing the upgrade, switch will reboot in 10 seconds.") == ""
    )


@pytest.mark.parametrize(
    ("output", "status"),
    [
        ("There is an on-going installation...\nEnter Ctrl-C to go back to the prompt.\n", "running"),
        ("This is the log of last installation.\n\nInstall has been successful.\n", "success"),
        ("This is the log of last installation.\n\nInstall has failed. Return code 0x1\n", "failed"),
        ("There is no on-going installation.\n", ""),
        (REFUSED, ""),
        ("", ""),
    ],
)
def test_install_status(output, status):
    assert DRIVER.parse_install_status(output) == status


def test_failure_reason_is_read_as_the_install_log():
    assert DRIVER.parse_install_log('Service "lab" in vdc 1: refused the upgrade\n') == {
        "operation": "install all",
        "result": "FAILED",
        "reasons": ['Service "lab" in vdc 1: refused the upgrade'],
    }
    for reply in ("", REFUSED):
        assert DRIVER.parse_install_log(reply) == {}


@pytest.mark.parametrize(
    "reply",
    [
        "No install all failed previously.\n",
        "\n-----\nno previous install all failure\n",
        "No failure-reason recorded\r\n",
        "No failures",
    ],
)
def test_no_failed_install_is_no_failure_reason(reply):
    assert DRIVER.parse_install_log(reply) == {}


@pytest.mark.parametrize(
    "reason",
    [
        "No space left on device",
        "No space left on device, install all failed",
        "No response from module 2",
        "No such file or directory",
        "No failover supervisor found",
        "No compatible image found; upgrade failed",
        "Non-disruptive upgrade failed",
        "No",
    ],
)
def test_a_failure_reason_that_starts_with_no_is_kept(reason):
    log = DRIVER.parse_install_log(f"\n{reason}\nReturn code 0x1\n")
    assert (log["result"], log["reasons"]) == ("FAILED", [reason, "Return code 0x1"])


def test_issu_is_ruled_out_by_poap_and_onepk():
    clean = {"show boot": "Current Boot Variables:\n\nBoot POAP Disabled\n", "show feature": _features()}
    assert DRIVER.parse_issu_problems(clean) == []
    problems = DRIVER.parse_issu_problems(
        {"show boot": "Boot POAP Enabled\n", "show feature": _features(onep="enabled")}
    )
    assert len(problems) == 2 and "POAP" in problems[0] and "onePK" in problems[1]
    problems = DRIVER.parse_issu_problems({})
    assert len(problems) == 2 and all("could not be read" in problem for problem in problems)


_BOOT = (
    "Current Boot Variables:\n\nsup-1\nNXOS variable = bootflash:/nxos64-cs.10.5.4.M.bin\nBoot POAP {now}\n\n"
    "Boot Variables on next reload:\n\nsup-1\nNXOS variable = bootflash:/nxos64-cs.10.5.4.M.bin\nBoot POAP {next}\n"
)


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        (_BOOT.format(now="Disabled", next="Disabled"), ""),
        (_BOOT.format(now="Disabled", next="Disabled").replace("\n", "\r\n"), ""),
        (_BOOT.format(now="Disabled", next="Enabled"), "POAP is turned on"),
        (_BOOT.format(now="Disabled", next="Pending"), "show boot could not be read"),
        (_BOOT.format(now="Disabled", next=""), "show boot could not be read"),
        ("", "show boot could not be read"),
        ("Current Boot Variables:\n\nsup-1\nNXOS variable = bootflash:/lab.bin\n", "show boot could not be read"),
        ("          ^\n% Invalid command at '^' marker.\n", "show boot could not be read"),
    ],
)
def test_issu_needs_a_show_boot_that_says_poap_is_off(reply, says):
    problems = DRIVER.parse_issu_problems({"show boot": reply, "show feature": _features()})
    assert len(problems) == bool(says) and all(says in problem for problem in problems)


@pytest.mark.parametrize(
    ("target", "skip_epld", "says"),
    [
        ("10.5(3)", False, "the new BIOS and EPLD take effect"),
        ("10.6(2)", True, "the new BIOS takes effect"),
        ("10.5(2)", False, ""),
        (None, False, ""),
    ],
)
def test_reload_still_needed_after_issu(target, skip_epld, says):
    warning = DRIVER.upgrade_reload_still_needed(target, skip_epld=skip_epld)
    assert says in warning and bool(warning) == bool(says)


# ── EPLD ────────────────────────────────────────────────────────────────────


def _epld(upgradable: str = "Yes", required: str = "Yes", extra: str = "", extra_version: str = "") -> str:
    return (
        "Compatibility check:\nModule        Type         Upgradable        Impact   Reason\n"
        "------  -----------------  ----------    ----------   ------\n"
        f"     1            SUP           {upgradable}       disruptive   Module Upgradable\n{extra}\n"
        "Retrieving EPLD versions.... Please wait.\nImages will be upgraded according to following table:\n"
        "Module  Type   EPLD              Running-Version   New-Version  Upg-Required\n"
        "------  ----  -------------      ---------------   -----------  ------------\n"
        f"     1   SUP  MI FPGA                   0x04        0x05            {required}\n"
        f"     1   SUP  IO FPGA                   0x09        0x09             No\n{extra_version}"
        "The above modules require upgrade.\nThe switch will be reloaded at the end of the upgrade.\n"
    )


EPLD_QUESTION = "Do you want to continue (y/n) ?  [n] "


def test_epld_commands_take_an_epld_image_or_an_nxos_image_that_holds_one():
    for name in (IMAGE, "nxos64-cs.10.5.3.F.bin", "n9000-epld.10.5.2.F.img"):
        assert DRIVER.upgrade_epld_command(f"bootflash:{name}") == f"install epld bootflash:{name} module all"
        impact = DRIVER.upgrade_epld_impact_show_command(f"bootflash:{name}")
        assert impact == f"show install all impact epld bootflash:{name}"
    for name in ("nxos64-cs.10.5.2.F.bin", "nxos.9.3.16.bin", "golden.img", "n9000-epld.10.5.2.F.img golden"):
        with pytest.raises(DriverInputError):
            DRIVER.upgrade_epld_command(f"bootflash:{name}")


def test_epld_image_names():
    assert DRIVER.upgrade_epld_image_version("n9000-epld.10.5.2.F.img") == "10.5(2)"
    assert DRIVER.upgrade_epld_image_version(IMAGE) is None
    assert DRIVER.upgrade_image_holds_epld(IMAGE) and DRIVER.upgrade_image_holds_epld("nxos64-cs.10.5.3.F.bin")
    assert not DRIVER.upgrade_image_holds_epld("nxos64-cs.10.5.2.F.bin")
    path = "bootflash:n9000-epld.10.5.2.F.img"
    assert DRIVER.upgrade_epld_checksum_show_command(path) == f"show file {path} md5sum"
    assert DRIVER.show_commands.allows(DRIVER.upgrade_epld_checksum_show_command(path))
    with pytest.raises(DriverInputError):
        DRIVER.upgrade_epld_checksum_show_command(path + " ; reload")


def test_epld_tables():
    impact = DRIVER.parse_epld_impact(_epld())
    assert impact["unread"] == []
    assert impact["modules"][0]["reason"] == "Module Upgradable"
    assert impact["versions"] == [
        {"module": 1, "type": "SUP", "epld": "MI FPGA", "running": "0x04", "new": "0x05", "required": True},
        {"module": 1, "type": "SUP", "epld": "IO FPGA", "running": "0x09", "new": "0x09", "required": False},
    ]


@pytest.mark.parametrize(
    ("output", "answer", "reason"),
    [
        (_epld(), "y", ""),
        (_epld(required="No"), "n", "No EPLD needs an upgrade"),
        (_epld(upgradable=" No"), "n", "not upgradable on module 1"),
        (
            _epld(extra="     2            SUP           Yes       disruptive   Module Upgradable\n"),
            "n",
            "two supervisors",
        ),
        (
            _epld(extra_version="     2    LC  MI FPGA                   0x04        0x05            Yes\n"),
            "n",
            "module 2",
        ),
        (_epld(extra="     2   garbled\n"), "n", "could not be read"),
        ("", "n", "could not be read"),
    ],
)
def test_epld_question(output, answer, reason):
    found = DRIVER.upgrade_epld_prompt(output + EPLD_QUESTION)
    assert found and found.answer == answer and reason in found.reason and bool(found.reason) == bool(reason)
    assert DRIVER.upgrade_epld_prompt(output + EPLD_QUESTION + "y\nProceeding to upgrade Modules.\n") is None


def test_epld_unexpected_prompt_is_declined():
    for output in (_epld() + QUESTION, _epld() + EPLD_QUESTION + "y\n" + EPLD_QUESTION):
        found = DRIVER.upgrade_epld_prompt(output)
        assert found and found.answer == "n"


def test_epld_result_and_versions():
    table = "Module        Type  Upgrade-Result\n------  ------------------  --------------\n"
    assert DRIVER.parse_epld_result_problem(table + "     1           SUP         Success\n") == ""
    assert "module 1: Failed" in DRIVER.parse_epld_result_problem(table + "     1           SUP         Failed\n")
    assert DRIVER.parse_epld_result_problem("") == ""  # cut off before it: the versions decide
    assert DRIVER.upgrade_epld_version_show_command(1) == "show version module 1 epld"
    text = "EPLD Device                     Version\n---------------------------------------\nMI FPGA                         0x5\n"
    assert DRIVER.parse_epld_versions(text) == {"MI FPGA": "0x5"}


# ── The rest of the surface ─────────────────────────────────────────────────


def test_nothing_to_commit_or_hold():
    assert DRIVER.upgrade_commit_command() == ""
    assert DRIVER.upgrade_supports_commit_hold() is False
    assert DRIVER.upgrade_has_discrete_prestage() is False


@pytest.mark.parametrize(
    "call",
    [
        lambda d: d.upgrade_install_add_command(PATH),
        lambda d: d.upgrade_boot_mode_show_command(),
        lambda d: d.upgrade_boot_vars_show_command(),
        lambda d: d.upgrade_transfer_window_show_command(),
        lambda d: d.upgrade_cpld_show_command(),
        lambda d: d.upgrade_cpld_command("active"),
    ],
)
def test_steps_nxos_does_not_have_still_raise(call):
    with pytest.raises(DriverCapabilityError):
        call(DRIVER)


@pytest.mark.parametrize("device_type", ["cisco_nxos", "cisco_nxos_ssh"])
def test_every_show_command_is_on_the_allow_list(device_type):
    driver = get_driver(device_type)
    commands = [
        driver.show_version_command(),
        driver.upgrade_transfer_show_command(),
        driver.upgrade_checksum_show_command(PATH),
        driver.upgrade_compatibility_show_command(PATH),
        driver.upgrade_impact_show_command(PATH),
        driver.upgrade_impact_show_command(PATH, issu=True),
        driver.upgrade_module_show_command(),
        driver.upgrade_redundancy_show_command(),
        *driver.upgrade_environment_show_commands(),
        driver.upgrade_resources_show_command(),
        driver.upgrade_session_show_command(),
        *driver.upgrade_issu_show_commands(),
        *driver.upgrade_pair_show_commands(),
        driver.upgrade_install_status_show_command(),
        driver.upgrade_install_log_show_command(),
        driver.upgrade_epld_impact_show_command(PATH),
        driver.upgrade_epld_version_show_command(1),
    ]
    assert [command for command in commands if not driver.show_commands.allows(command)] == []
    for change in (*driver.upgrade_activate_commands(PATH), driver.upgrade_epld_command(PATH)):
        assert not driver.show_commands.allows(change)


def test_other_platforms_raise_for_the_nxos_checks():
    other = get_driver("cisco_xe")
    for call in (
        lambda: other.upgrade_image_version(IMAGE),
        lambda: other.upgrade_activate_prompt(QUESTION),
        lambda: other.upgrade_epld_command(PATH),
        lambda: other.upgrade_pair_show_commands(),
        lambda: other.parse_pair_state({}),
    ):
        with pytest.raises(DriverCapabilityError):
            call()
    assert other.upgrade_reload_still_needed("17.15.05") == ""


VPC_ON = "Feature Name          Instance  State\nvpc                   1         enabled\n"
VPC_BRIEF = """\
vPC domain id                     : 10
Peer status                       : peer adjacency formed ok
vPC keep-alive status             : peer is alive
Configuration consistency status  : success
Per-vlan consistency status       : success

vPC Peer-link status
---------------------------------------------------------------------
id    Port   Status Active vlans
--    ----   ------ --------------------------------------------------
1     Po1    up     10,20

vPC status
----------------------------------------------------------------------------
Id    Port          Status Consistency Reason                Active vlans
--    ------------  ------ ----------- ------                ---------------
50    Po50          down   success     success               10
"""
VPC_ROLE = """\
vPC Role status
----------------------------------------------------
vPC role                        : secondary, operational primary
Dual Active Detection Status    : 0
vPC system-mac                  : 00:00:5e:00:53:0a
vPC system-priority             : 32667
vPC local system-mac            : 00:00:5e:00:53:11
vPC peer system-mac             : 0000.5e00.5312
"""


def _pair(feature: str = VPC_ON, brief: str = VPC_BRIEF, role: str = VPC_ROLE) -> dict:
    return DRIVER.parse_pair_state({"show feature": feature, "show vpc brief": brief, "show vpc role": role})


def test_a_vpc_pair_is_named_the_same_by_both_peers():
    assert _pair() == {
        "on": True,
        "group": "10/00005e00530a",
        "local": "00005e005311",
        "peer": "00005e005312",
        "primary": True,  # the role it has now, not the one it was given
        "problems": [],
        "up": [],
    }
    assert _pair(brief=VPC_BRIEF.replace("down   success", "up     success"))["up"] == ["vpc 50"]


@pytest.mark.parametrize(
    ("text", "primary"),
    [
        ("primary", True),
        ("secondary", False),
        ("primary, operational secondary", False),
        ("none established", None),
        ("", None),
    ],
)
def test_vpc_role(text, primary):
    assert _pair(role=VPC_ROLE.replace("secondary, operational primary", text))["primary"] is primary


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("peer adjacency formed ok", "peer link is down", "vPC peer: peer link is down"),
        ("peer is alive", "peer is not reachable through peer-keepalive", "vPC keep-alive: peer is not reachable"),
        (
            "Configuration consistency status  : success",
            "Configuration consistency status  : failed",
            "vPC configuration consistency: failed",
        ),
        ("1     Po1    up ", "1     Po1    down ", "vPC peer-link: down"),
    ],
)
def test_vpc_problems(old, new, problem):
    (found,) = _pair(brief=VPC_BRIEF.replace(old, new))["problems"]
    assert problem in found


def test_vpc_that_is_off_or_cannot_be_read():
    assert _pair(feature="vpc                   1         disabled\n")["on"] is False
    assert _pair(feature="% Permission denied\n")["on"] is None
    unread = _pair(brief="", role="")
    assert (unread["group"], unread["primary"]) == ("", None)
    assert unread["problems"] == [
        "vPC peer: not readable",
        "vPC keep-alive: not readable",
        "vPC configuration consistency: not readable",
        "vPC peer-link: not readable",
    ]
    # A peer that is not seen is shown as zeros, which is no address.
    assert _pair(role=VPC_ROLE.replace("0000.5e00.5312", "00:00:00:00:00:00"))["peer"] == ""
