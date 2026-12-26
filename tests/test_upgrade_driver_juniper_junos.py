"""The Junos driver's side of the upgrade tool: releases, checks and commands.

All device output here is invented; the shapes the vendor pages do not show
are marked unconfirmed in the design
(docs/superpowers/specs/2026-12-21-upgrade-juniper-junos-design.md).
"""

import inspect

import pytest
from netcontrol.drivers.base import Driver, DriverCapabilityError, DriverInputError, get_driver, upgrade_steps
from netcontrol.drivers.juniper_junos import junos_release

JUNOS = get_driver("juniper_junos")
EX_PACKAGE = "jinstall-ex-4300-23.4R2.13.tgz"
EX_PATH = f"/var/tmp/{EX_PACKAGE}"
SRX_PATH = "/var/tmp/junos-install-srsxme-mips-64-24.4R1.9.tgz"
CONFIG = "set version 21.4R3.15\nset system host-name lab-sw-01\n"
MB = 1024**2


def show_version(release="21.4R3.15", model="ex4300-48t"):
    return f"Hostname: lab-sw-01\nModel: {model}\nJunos: {release}\nJUNOS EX  Software Suite [{release}]\n"


# ── Releases and image names ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "release"),
    [
        ("23.4R2.13", "23.4R2.13"),
        ("23.4r2-s4.11", "23.4R2-S4.11"),
        ("15.1X49-D75.5", "15.1X49-D75.5"),
        ("23.4R2-S1.5-EVO", "23.4R2-S1.5-EVO"),
        ("15.1X49", None),
        ("23.4R2.13.7", None),
        ("1.23.4R2", None),
        ("17.09.04a", None),
        ("", None),
        (None, None),
    ],
)
def test_release_is_read_whole_or_not_at_all(text, release):
    assert junos_release(text) == release


@pytest.mark.parametrize(
    ("name", "release"),
    [
        ("junos-install-ex-x86-64-23.4R2.13.tgz", "23.4R2.13"),
        ("jinstall-ex-4300-21.4R3-S5.4-signed.tgz", "21.4R3-S5.4"),
        ("junos-srxsme-15.1X49-D100.6-domestic.tgz", "15.1X49-D100.6"),
        ("junos-arm-32-23.4R2-S4.11.tgz", "23.4R2-S4.11"),
        ("junos-arm-32-15.1X53-D50.2-limited.tgz", "15.1X53-D50.2"),
        ("junos-install-mx-x86-64.tgz", None),
        ("jinstall-21.2R1.10-to-21.4R3.15.tgz", None),
        ("jinstall-ex-4300-23.4R2.13.tgz; request system reboot", None),
    ],
)
def test_release_from_the_image_name(name, release):
    assert JUNOS.upgrade_image_version(name) == release


def test_running_release_from_show_version():
    assert JUNOS.upgrade_running_version(show_version()) == "21.4R3.15"
    old_form = "Model: ex4200-24t\nJUNOS Base OS boot [12.3R12.4]\nJUNOS Base OS Software Suite [12.3R12.4]\n"
    assert JUNOS.upgrade_running_version(old_form) == "12.3R12.4"
    for unreadable in ("", "syntax error, expecting <command>.", "Cisco IOS XE Software, Version 17.09.04a"):
        assert JUNOS.upgrade_running_version(unreadable) is None


def test_members_on_different_releases_have_no_running_release():
    same = "fpc0:\n" + show_version() + "\nfpc1:\n" + show_version()
    assert JUNOS.upgrade_running_version(same) == "21.4R3.15"
    assert JUNOS.upgrade_running_version(same + "\nfpc2:\n" + show_version("23.4R2.13")) is None


def test_a_service_release_is_another_release():
    assert JUNOS.upgrade_running_version(show_version("23.4R2-S4.11")) != JUNOS.upgrade_image_version(
        "junos-install-ex-x86-64-23.4R2.tgz"
    )


BAD_NAMES = [
    "",
    "jinstall-ex-4300-23.4R2.13.tgz reboot",
    "jinstall-ex-4300-23.4R2.13.tgz\nrequest system zeroize",
    "jinstall-ex-4300-23.4R2.13.tgz\n",
    "jinstall-ex-4300-23.4R2.13.tgz|no-more",
    "../etc/jinstall-ex-4300-23.4R2.13.tgz",
    "-jinstall-23.4R2.13.tgz",
    "jinstall-ex-4300-23.4R2.13.bin",
    "cat9k_iosxe.17.15.05.SPA.bin",
    "jinstall-ex-4300.tgz",
    "holiday-photos-23.4R2.13.tgz",
    "junos-arm-64-23.4R2.13.tgz",
    "junos-arm-320-23.4R2.13.tgz",
    "junos-arm-32.tgz",
    "junos-vmhost-install-mx-x86-64-23.4R2.13.tgz",
    "junos-evo-install-ptx-x86-64-23.4R2.13-EVO.tgz",
]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_no_command_is_built_from_a_bad_image_name(name):
    assert JUNOS.upgrade_image_problem(name)
    path = "/var/tmp/" + name
    builders = (
        JUNOS.upgrade_activate_commands,
        JUNOS.upgrade_checksum_show_command,
        JUNOS.upgrade_validate_command,
        lambda p: JUNOS.upgrade_activate_commands_from(p, running="21.4R3.15", model="EX4300-48T"),
    )
    for build in builders:
        with pytest.raises(DriverInputError):
            build(path)


@pytest.mark.parametrize("folder", ["flash:", "/var/tmp", "/var/tmp/../", "/tmp/", ""])
def test_only_the_package_folder_is_accepted(folder):
    assert JUNOS.upgrade_dest_path_problem(folder)
    with pytest.raises(DriverInputError):
        JUNOS.upgrade_activate_commands(folder + EX_PACKAGE)


def test_default_folder_is_accepted():
    assert JUNOS.upgrade_default_dest_path() == "/var/tmp/"
    assert JUNOS.upgrade_dest_path_problem("/var/tmp/") == ""


@pytest.mark.parametrize(
    ("name", "model", "fits"),
    [
        (EX_PACKAGE, "ex4300-48t", True),
        (EX_PACKAGE, "SRX345", False),
        (EX_PACKAGE, "QFX5120-48Y", False),
        (EX_PACKAGE, None, True),
        ("junos-install-ex-x86-64-23.4R2.13.tgz", "EX4100-48P", True),
        ("jinstall-host-qfx-5e-x86-64-23.4R2.13.tgz", "QFX5120-48Y", True),
        ("jinstall-host-qfx-5e-x86-64-23.4R2.13.tgz", "EX4650-48Y", True),
        ("jinstall-host-qfx-5e-x86-64-23.4R2.13.tgz", "EX4300-48T", False),
        ("junos-install-mx-x86-64-23.4R2.13.tgz", "MX480", True),
        ("junos-install-mx-x86-64-23.4R2.13.tgz", "EX4100-48P", False),
        ("jinstall-23.4R2.13.tgz", "MX480", True),
        ("jinstall-23.4R2.13.tgz", "SRX345", False),
        ("junos-srxsme-23.4R1.10.tgz", "srx345", True),
        ("junos-srxsme-23.4R1.10.tgz", "EX4300-48T", False),
        ("junos-install-srsxme-mips-64-24.4R1.9.tgz", "SRX345", True),
        ("junos-arm-32-23.4R2.13.tgz", "EX2300-C-12P", True),
        ("junos-arm-32-23.4R2.13.tgz", "ex3400-48t", True),
        ("junos-arm-32-23.4R2.13.tgz", None, True),
        ("junos-arm-32-23.4R2.13.tgz", "EX4300-48T", False),
        ("junos-arm-32-23.4R2.13.tgz", "EX4100-48P", False),
        ("junos-arm-32-23.4R2.13.tgz", "QFX5120-48Y", False),
        ("junos-arm-32-23.4R2.13.tgz", "SRX345", False),
        ("junos-arm-32-23.4R2.13.tgz", "MX480", False),
    ],
)
def test_package_must_fit_the_model(name, model, fits):
    assert (JUNOS.upgrade_image_problem(name, model) == "") is fits


# ── Which moves are allowed ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("running", "target", "reason"),
    [
        ("21.4R3.15", "23.4R2.13", ""),
        ("23.4R2.13", "23.4R2-S4.11", ""),
        ("23.4R2.13", "23.4R2.13", ""),
        ("23.4R2.13", "23.4R2", ""),
        ("15.1X49-D75.5", "15.1X49-D100.6", ""),
        ("23.4R2-S4.11", "23.4R2.13", "does not downgrade"),
        ("23.4R2.13", "21.4R3.15", "does not downgrade"),
        ("9.6R1.13", "10.4R1.9", ""),
        ("15.1X49-D75.5", "15.1R7.9", "cannot tell"),
        ("23.4R2.13-EVO", "24.2R1.13", "Evolved"),
        (None, "23.4R2.13", "running Junos release could not be read"),
        ("23.4R2.13", None, "target Junos release could not be read"),
        ("banana", "23.4R2.13", "not a Junos release"),
    ],
)
def test_release_moves(running, target, reason):
    problem = JUNOS.upgrade_release_problem(running, target, model="EX4300-48T")
    assert reason in problem if reason else problem == ""


def test_in_service_upgrade_is_refused():
    assert "In-service" in JUNOS.upgrade_release_problem("21.4R3.15", "23.4R2.13", issu=True)
    with pytest.raises(DriverCapabilityError):
        JUNOS.upgrade_activate_commands(EX_PATH, issu=True)


@pytest.mark.parametrize(
    ("running", "target", "model", "reason"),
    [
        ("23.4R2-S3.9", "24.4R1.9", "SRX345", ""),
        ("24.2R2.17", "24.4R1-S2.4", "srx300", ""),
        ("23.4R2-S4.11", "24.4R1.9", "SRX345", "23.4R2-S3 or 24.2R2"),
        ("21.4R3.15", "24.4R1.9", "SRX380", "23.4R2-S3 or 24.2R2"),
        ("24.2R2.17", "24.4R2.5", "SRX345", "pick 24.4R1"),
        ("24.2R2.17", "25.2R1.9", "SRX345", "pick 24.4R1"),
        ("24.4R1.9", "24.4R2.5", "SRX345", ""),
        ("21.4R3.15", "23.4R1.10", "SRX345", ""),
        ("21.4R3.15", "24.4R1.9", "SRX3400", ""),
        ("21.4R3.15", "24.4R1.9", "SRX1500", ""),
    ],
)
def test_srx300_series_moves(running, target, model, reason):
    problem = JUNOS.upgrade_release_problem(running, target, model=model)
    assert reason in problem if reason else problem == ""


# ── Activate commands ────────────────────────────────────────────────────────


def activate(path, running, model):
    commands = JUNOS.upgrade_activate_commands_from(path, running=running, model=model)
    assert len(commands) == 1
    return commands[0]


def test_activate_is_one_command_and_validates_by_default():
    expected = f"request system software add {EX_PATH} reboot"
    assert JUNOS.upgrade_activate_commands(EX_PATH) == [expected]
    assert activate(EX_PATH, "21.4R3.15", "EX4300-48T") == expected
    assert JUNOS.upgrade_unvalidated_reason("21.4R3.15", "23.4R2.13", "EX4300-48T") == ""


@pytest.mark.parametrize(
    ("package", "model"),
    [
        (EX_PACKAGE, "EX4300-48T"),
        ("jinstall-host-qfx-5e-x86-64-23.4R2.13.tgz", "QFX5120-48Y"),
        ("junos-arm-32-23.4R2.13.tgz", "EX2300-24T"),
    ],
)
def test_crossing_21_2_skips_validation_with_a_warning(package, model):
    path = f"/var/tmp/{package}"
    assert activate(path, "20.4R3.8", model) == f"request system software add {path} no-validate reboot"
    assert "21.2R1" in JUNOS.upgrade_unvalidated_reason("20.4R3.8", "23.4R2.13", model)
    assert JUNOS.upgrade_unvalidated_reason("21.2R1.10", "23.4R2.13", model) == ""


def test_srx300_series_gets_the_vendors_command():
    expected = f"request system software add {SRX_PATH} no-copy no-validate reboot"
    assert activate(SRX_PATH, "23.4R2-S3.9", "SRX345") == expected
    assert "cannot roll back" in JUNOS.upgrade_unvalidated_reason("23.4R2-S3.9", "24.4R1.9", "SRX345")


@pytest.mark.parametrize(
    ("path", "running", "model"),
    [
        (SRX_PATH, "21.4R3.15", "SRX345"),
        ("/var/tmp/junos-install-srx-x86-64-24.4R1.9.tgz", "24.2R2.17", "SRX345"),
        (EX_PATH, "24.2R1.13", "EX4300-48T"),
        (EX_PATH, None, "EX4300-48T"),
        (EX_PATH, "21.4R3.15", "SRX1500"),
        ("/var/tmp/junos-arm-32-23.4R2.13.tgz", "21.4R3.15", "EX4300-48T"),
    ],
)
def test_a_refused_move_has_no_command(path, running, model):
    with pytest.raises(DriverInputError):
        JUNOS.upgrade_activate_commands_from(path, running=running, model=model)


def test_other_platforms_keep_their_activate():
    xe = get_driver("cisco_xe")
    path = "flash:cat9k_iosxe.17.15.05.SPA.bin"
    assert xe.upgrade_activate_commands_from(path, running="17.09.04a", model=None) == xe.upgrade_activate_commands(
        path
    )


@pytest.mark.parametrize(
    "output",
    [
        "Validating package...\nReboot the system ? [yes,no] (no) ",
        "This package replaces the boot loader. Continue? (y/n)\n",
        "Proceed with an unsigned package? ",
        "Password:",
        "Enter the slice to install to: ",
    ],
)
def test_an_unexpected_prompt_is_never_answered(output):
    answer = JUNOS.upgrade_activate_prompt(output)
    assert answer is not None
    assert answer.answer == ""
    assert output.strip().splitlines()[-1].strip() in answer.reason


@pytest.mark.parametrize(
    "output",
    [
        "",
        "\n",
        "Verified package signed by ExampleSigner (RSA)",
        "Checking configuration:\n",
        "{master:0}\nlab@lab-sw-01>",
    ],
)
def test_progress_is_not_a_prompt(output):
    assert JUNOS.upgrade_activate_prompt(output) is None


def test_activate_failure_is_the_devices_own_line():
    refused = "Checking...\nerror: only in-service upgrades are supported with GRES\n"
    assert JUNOS.upgrade_activate_failure(refused) == "error: only in-service upgrades are supported with GRES"
    rejected = "                 ^\nsyntax error, expecting <command>."
    assert "syntax error" in JUNOS.upgrade_activate_failure(rejected)
    normal = "Installing package...\nWARNING: a failed upgrade failed before\nSaving state for rollback ...\n"
    assert JUNOS.upgrade_activate_failure(normal) == ""


def test_reboot_wait_is_longer_for_a_virtual_chassis():
    assert (JUNOS.upgrade_reboot_wait(), JUNOS.upgrade_reboot_wait(members=2)) == (1800, 2700)


# ── Storage ──────────────────────────────────────────────────────────────────


def storage(avail="2.0G", mount="/.mount/var"):
    return (
        "Filesystem              Size       Used      Avail  Capacity   Mounted on\n"
        "/dev/gpt/junos          1.3G       600M       700M       46%  /.mount\n"
        "tmpfs                   9.9G        20K       9.9G        0%  /.mount/tmp\n"
        f"/dev/gpt/var            2.4G       400M       {avail}       17%  {mount}\n"
    )


def storage_problem(output, needed=1000 * MB, members=1):
    commands = JUNOS.upgrade_storage_commands(members=members)
    return JUNOS.upgrade_storage_problem({commands[0]: output}, needed, members=members)


@pytest.mark.parametrize("mount", ["/.mount/var", "/var", "/var/tmp", "/cf/var"])
def test_room_on_the_file_system_of_var_tmp(mount):
    assert storage_problem(storage(mount=mount)) == ""


@pytest.mark.parametrize("avail", ["0B", "-150M", "999M", "512K"])
def test_a_full_flash_fails(avail):
    assert "Not enough free space" in storage_problem(storage(avail))


def test_var_tmp_of_its_own_counts_before_var():
    both = storage("2.0G", "/var") + "/dev/da0s3d   369M   300M   69M   81%  /var/tmp\n"
    assert "69 MB free" in storage_problem(both)


def test_a_wrapped_row_is_read():
    assert storage_problem("/dev/a-very-long-device-name\n      2.4G   400M   2.0G   17%  /var\n") == ""


@pytest.mark.parametrize(
    "output",
    ["", "error: could not read", storage(mount="/"), storage("2.0"), "syntax error, expecting <command>."],
)
def test_unreadable_free_space_fails(output):
    assert "could not be read" in storage_problem(output)


def test_every_virtual_chassis_member_needs_room():
    def stack(first, second):
        return f"fpc0:\n-----\n{storage(first)}\nfpc1:\n-----\n{storage(second)}"

    assert storage_problem(stack("2.0G", "2.0G"), members=2) == ""
    assert storage_problem(stack("2.0G", "2.0G").replace("fpc0:", "localre:"), members=2) == ""
    assert "member" in storage_problem(stack("2.0G", "10M"), members=2)
    # One member silent, unreadable, or no per-member parts at all.
    assert "could not be read" in storage_problem(stack("2.0G", "2.0G"), members=3)
    assert "could not be read" in storage_problem(stack("2.0G", "?"), members=2)
    assert "could not be read" in storage_problem(storage(), members=2)
    # The switch rejects ``all-members`` but lists every member without it.
    all_members, plain = JUNOS.upgrade_storage_commands(members=2)
    replies = {all_members: "syntax error, expecting <command>.", plain: stack("2.0G", "2.0G")}
    assert JUNOS.upgrade_storage_problem(replies, 1000 * MB, members=2) == ""


def test_room_needed():
    assert 2.2 * 500 * MB <= JUNOS.upgrade_storage_needed(500 * MB) <= 2.2 * 500 * MB + 2
    assert 1.1 * 500 * MB <= JUNOS.upgrade_storage_needed(500 * MB, on_device=True) <= 1.1 * 500 * MB + 2


# ── Transfer ─────────────────────────────────────────────────────────────────


def test_checksum():
    md5 = "0123456789abcdef0123456789abcdef"
    assert JUNOS.upgrade_checksum_show_command(EX_PATH) == f"file checksum md5 {EX_PATH}"
    assert JUNOS.parse_checksum(f"MD5 ({EX_PATH}) = {md5.upper()}\n") == md5
    assert JUNOS.parse_checksum(f"md5: {EX_PATH}: No such file or directory") is None
    assert JUNOS.parse_checksum(f"SHA256 ({EX_PATH}) = {md5}{md5}") is None
    assert JUNOS.parse_checksum(f"{md5}\n{md5[::-1]}") is None
    assert JUNOS.parse_checksum("") is None


def test_configuration_check():
    assert JUNOS.upgrade_validate_command(EX_PATH) == f"request system software validate {EX_PATH}"
    assert JUNOS.parse_validate_problem("Checking compatibility with configuration\nValidation succeeded\n") == ""
    failed = "Checking compatibility with configuration\nmgd: error: statement not found\nValidation failed\n"
    assert JUNOS.parse_validate_problem(failed) == "mgd: error: statement not found"
    assert JUNOS.parse_validate_problem("  \n")
    assert JUNOS.parse_validate_problem("unknown command.")


# ── Prestage ─────────────────────────────────────────────────────────────────

ENGINE = (
    "Routing Engine status:\n  Slot 0:\n    Current state                  Master\n    Memory utilization          45 percent\n"
    "    5 sec CPU utilization:\n      Idle                      10 percent\n"
    "    15 min CPU utilization:\n      Idle                      88 percent\n"
)
SECOND_SLOT = "  Slot 1:\n    Current state                  Backup\n    Memory utilization          61 percent\n"
MEMBERS = (
    "Virtual Chassis ID: 0000.0000.0001\n"
    "Member ID       Status   Serial No    Model        prio  Role\n"
    "0 (FPC 0)       Prsnt    LAB0000001   ex4300-48t   128   Master*\n"
)
SECOND_MEMBER = "1 (FPC 1)       Prsnt    LAB0000002   ex4300-48t   128   Backup\n"
REJECTED = "syntax error, expecting <command>."


def refusals(config=CONFIG, **replies):
    outputs = {
        "show version": show_version(),
        "show chassis routing-engine": ENGINE,
        "show virtual-chassis": MEMBERS,
        "show chassis cluster status": REJECTED,
    }
    outputs.update(
        {name.replace("_", " ").replace("routing engine", "routing-engine"): v for name, v in replies.items()}
    )
    if "virtual" in replies:
        outputs["show virtual-chassis"] = outputs.pop("virtual")
    assert set(outputs) == set(JUNOS.upgrade_refusal_commands())
    return JUNOS.upgrade_refusals(outputs, config)


def test_supported_devices_are_not_refused():
    assert refusals() == []
    srx = {"show_version": show_version(model="srx345"), "virtual": REJECTED}
    assert refusals(**srx, show_chassis_cluster_status="error: Chassis cluster is not enabled.") == []
    mx = {"show_version": show_version(model="mx480"), "virtual": REJECTED}
    assert refusals(**mx, show_chassis_routing_engine=engine("RE-S-1800x4")) == []


def engine(name):
    return ENGINE + f"    Model                          {name}\n    Serial ID                      LAB0000009\n"


def device_refusals(model, engines):
    """The refusals of a device of ``model`` that is in no stack or cluster."""
    return refusals(
        show_version=show_version(model=model),
        virtual=REJECTED if not model.startswith(("ex", "qfx")) else MEMBERS,
        show_chassis_cluster_status="error: Chassis cluster is not enabled.",
        show_chassis_routing_engine=engines,
    )


# The vendor's VM host pages name each of these.
@pytest.mark.parametrize(
    "model",
    "acx5448 acx5448-d mx204 mx301 mx304 mx2008 mx10003 mx10004 mx10008 mx10016 nfx150 nfx250 nfx350 ptx1000 "
    "ptx10001-20c ptx10002-60c ptx10008 ptx10016 qfx10002-60c srx1600 srx2300 srx4120 srx4300 srx4700".split(),
)
def test_models_that_always_run_on_a_vm_host_are_refused(model):
    assert device_refusals(model, ENGINE) == ["VM host platforms are not supported"]


@pytest.mark.parametrize(
    "model",
    "acx710 mx104 mx10 qfx10002-36q qfx10002-72q qfx10008 qfx10016 qfx5120-48y ex4650-48y "
    "srx1500 srx4100 srx4200 srx4600".split(),
)
def test_models_without_a_vm_host_are_not_refused(model):
    assert device_refusals(model, ENGINE) == []


@pytest.mark.parametrize(
    ("model", "name", "vmhost"),
    [
        ("mx240", "RE-S-2X00x6", True),
        ("mx480", "RE-S-2X00x6-LT", True),
        ("mx960", "RE-S-2X00x6-128", True),
        ("mx960", "RE-S-X6-128G-K", True),
        ("mx2010", "RE-S-2X00x8", True),
        ("mx2020", "RE-MX200X8-128G", True),
        ("ex9208", "RE-S-EX9200-2X00x6", True),
        ("ptx3000", "RE-PTX-2X00x6", True),
        ("ptx5000", "RE-PTX-2X00x8-128G", True),
        ("srx5800", "SRX5k RE-2000x6", True),
        ("mx240", "RE-S-2000", False),
        ("mx480", "RE-S-1800X4", False),
        ("mx960", "RE-S-1800x2", False),
        ("mx2020", "RE-S-1800x4", False),
        ("ptx5000", "RE-DUO-2600", False),
        ("srx5600", "SRX5k RE-1800X4", False),
        ("srx5400", "SRX5k RE-13-20", False),
    ],
)
def test_the_routing_engine_decides_whether_a_chassis_is_a_vm_host(model, name, vmhost):
    expected = [f"VM host platforms are not supported (routing engine {name})"] if vmhost else []
    assert device_refusals(model, engine(name)) == expected
    assert device_refusals(model, engine(name).replace("\n", "\r\n")) == expected


@pytest.mark.parametrize("model", ["mx240", "mx2010", "ex9214", "ptx5000", "srx5400"])
def test_a_chassis_whose_routing_engine_has_no_model_is_refused(model):
    (problem,) = device_refusals(model, ENGINE)
    assert "routing engine model could not be read" in problem


def test_virtual_chassis_members_are_not_routing_engines():
    stack = MEMBERS + SECOND_MEMBER
    assert refusals(virtual=stack, show_chassis_routing_engine=ENGINE + SECOND_SLOT) == []
    per_member = f"fpc0:\n-----\n{ENGINE}\nfpc1:\n-----\n{ENGINE}"
    assert refusals(virtual=stack, show_chassis_routing_engine=per_member) == []


@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ({"show_chassis_routing_engine": ENGINE + SECOND_SLOT}, "Two routing engines"),
        ({"show_chassis_routing_engine": ""}, "routing engines could not be read"),
        (
            {
                "show_version": show_version(model="ex9208"),
                "virtual": MEMBERS + SECOND_MEMBER,
                "show_chassis_routing_engine": engine("RE-S-EX9200-1800X4") + SECOND_SLOT,
            },
            "Two routing engines",
        ),
        ({"virtual": MEMBERS + SECOND_MEMBER.replace("Prsnt", "NotPrsnt")}, "member 1 is not present"),
        ({"virtual": ""}, "Virtual Chassis state could not be read"),
        ({"show_version": show_version(model="mx104")}, "Virtual Chassis of MX"),
        ({"show_version": show_version(model="mx204"), "virtual": REJECTED}, "VM host"),
        ({"show_version": show_version("23.4R2.13-EVO")}, "Evolved"),
        ({"show_version": show_version(model="qfx3000-g")}, "QFabric"),
        ({"show_version": ""}, "model could not be read"),
        (
            {
                "show_version": show_version(model="srx345"),
                "virtual": REJECTED,
                "show_chassis_cluster_status": "Cluster ID: 1\nRedundancy group: 0 , Failover count: 1\n",
            },
            "clusters are not supported",
        ),
        (
            {"show_version": show_version(model="srx345"), "virtual": REJECTED, "show_chassis_cluster_status": ""},
            "chassis cluster could not be read",
        ),
        ({"config": CONFIG + "set chassis satellite-management fpc 100\n"}, "Fusion"),
        ({"config": ""}, "configuration could not be read"),
        ({"config": REJECTED}, "configuration could not be read"),
    ],
)
def test_refused_devices(replies, reason):
    found = refusals(**replies)
    assert len(found) == 1
    assert reason in found[0]


@pytest.mark.parametrize(
    "statement",
    [
        "chassis redundancy graceful-switchover",
        "routing-options nonstop-routing",
        "protocols layer2-control nonstop-bridging",
    ],
)
def test_switchover_features_are_refused_unless_deactivated(statement):
    first = statement.split()[0]
    assert "remove it before the upgrade" in refusals(f"{CONFIG}set {statement}\n")[0]
    assert len(refusals(f"{CONFIG}set groups lab-ha {statement}\n")) == 1
    assert refusals(f"{CONFIG}set {statement}\ndeactivate {statement}\n") == []
    assert refusals(f"{CONFIG}set {statement}\ndeactivate {first}\n") == []
    # Deactivated in one place, active in another.
    assert len(refusals(f"{CONFIG}set {statement}\nset groups lab-ha {statement}\ndeactivate {statement}\n")) == 1


def test_cpu_and_memory():
    assert JUNOS.parse_resources(ENGINE + SECOND_SLOT) == {"cpu_pct": 12.0, "memory_pct": 61.0}
    assert JUNOS.parse_resources(REJECTED) == {"cpu_pct": None, "memory_pct": None}


def test_health_problems():
    environment, chassis, system = JUNOS.upgrade_environment_show_commands()
    healthy = {
        environment: "Class Item                     Status     Measurement\n"
        "Power FPC 0 Power Supply 0       OK\n      FPC 0 Power Supply 1       Absent\n"
        "Fans  FPC 0 Fan 1                OK         Spinning at normal speed\n",
        chassis: "No alarms currently active\n",
        system: "1 alarms currently active\n2026-12-01 10:00:00 UTC  Minor  Rescue configuration is not set\n",
    }
    assert JUNOS.parse_environment_state(healthy) == {"problems": []}
    sick = {
        environment: "Power FPC 0 Power Supply 0       Failed\n",
        chassis: "1 alarms currently active\n2026-12-01 10:00:00 UTC  Major  PEM 0 Not Powered\n",
        system: "",
    }
    problems = JUNOS.parse_environment_state(sick)["problems"]
    assert problems[0] == "FPC 0 Power Supply 0 is failed"
    assert "PEM 0 Not Powered" in problems[1]


def test_line_cards():
    output = (
        "Slot State            (C)  Total\n  0  Online            35      7\n  1  Offline         ---\n  2  Empty\n"
    )
    modules = JUNOS.parse_module_state(output)["modules"]
    assert [(m["slot"], m["status"]) for m in modules] == [(0, "ok"), (1, "offline")]
    assert JUNOS.parse_module_state(REJECTED) == {}


def cleanup(*paths):
    rows = "".join(f"  11.4K Dec  8 15:00  {path}\n" for path in paths)
    return (
        "Currently rotating log files, please wait.\nThis operation can take up to a minute.\n\n"
        f"List of files to delete:\n\n         Size Date         Name\n{rows}"
    )


def cleanup_problem(output, running="21.4R3.15"):
    return JUNOS.upgrade_cleanup_problem(output, EX_PATH, running)


def test_cleanup_commands_and_a_harmless_list():
    assert JUNOS.upgrade_cleanup_preview_command() == "request system storage cleanup dry-run"
    assert JUNOS.upgrade_cleanup_command() == "request system storage cleanup no-confirm"
    paths = ["/var/log/messages.0.gz", "/var/tmp/old notes.txt", "/var/sw/pkgs-old/a.tgz"]
    assert JUNOS.parse_cleanup_preview(cleanup(*paths)) == paths
    assert cleanup_problem(cleanup(*paths)) == ""
    assert cleanup_problem(cleanup()) == ""


@pytest.mark.parametrize(
    "path",
    [
        EX_PATH,
        "/cf" + EX_PATH,
        "/var//tmp/./" + EX_PACKAGE,
        "/var/tmp/",
        "/var/tmp/*",
        "/var/sw/pkg/jinstall-ex-4300-21.4R3.15.tgz",
        "/.mount/var/sw/pkg",
        "/var/sw/pkg/*.tgz",
        "/var/sw",
        "/",
    ],
)
def test_cleanup_is_skipped_when_it_would_delete_what_is_needed(path):
    problem = cleanup_problem(cleanup("/var/log/messages.0.gz", path))
    assert path in problem


def test_cleanup_reads_a_directory_list():
    output = cleanup("/var/log/messages.0.gz") + "\nDirectory to delete:\n  /var/sw/pkg\n"
    assert "/var/sw/pkg" in cleanup_problem(output)


@pytest.mark.parametrize("output", ["", REJECTED, cleanup() + "  something else\n", "/var/log/messages.0.gz\n"])
def test_cleanup_is_skipped_when_the_list_cannot_be_read(output):
    assert JUNOS.parse_cleanup_preview(output) is None
    assert "could not be read" in cleanup_problem(output)


@pytest.mark.parametrize("running", ["15.1X49-D75.5", "17.2R3.4", None])
def test_cleanup_is_skipped_on_a_release_that_asks(running):
    assert "17.3R1" in cleanup_problem(cleanup(), running)


def test_copy_to_the_alternate_partition():
    assert JUNOS.upgrade_alternate_copy_command("EX4300-48T") == "request system snapshot slice alternate"
    assert JUNOS.upgrade_alternate_copy_command("ex4300-48t", members=2).endswith("slice alternate all-members")
    for model in ("QFX5120-48Y", "MX480", "SRX345", "EX4650-48Y", ""):
        with pytest.raises(DriverCapabilityError):
            JUNOS.upgrade_alternate_copy_command(model)
    assert (
        JUNOS.parse_alternate_copy_problem("Copying '/dev/da0s1a' to '/dev/da0s2a' .. (this may take a while)\n") == ""
    )
    assert JUNOS.parse_alternate_copy_problem(REJECTED)
    assert JUNOS.parse_alternate_copy_problem("")


# ── Commit and rollback ──────────────────────────────────────────────────────


def test_there_is_nothing_to_commit_or_hold():
    assert JUNOS.upgrade_commit_command() == ""
    assert JUNOS.upgrade_supports_commit_hold() is False
    assert upgrade_steps("juniper_junos") == {"prestage", "transfer", "activate", "verify"}


def test_rollback_is_advice_only():
    steps = JUNOS.upgrade_rollback_advice("EX4300-48T", "23.4R2.13")
    assert "'request system software rollback'" in steps[0]
    assert "'request system reboot'" in steps[1]
    assert len(steps) == 2
    copied = JUNOS.upgrade_rollback_advice("EX4200-24T", "15.1R7.9", members=2, alternate_copied=True)
    assert "rollback all-members" in copied[0]
    assert "slice alternate" in copied[2]
    assert "downgrade" in JUNOS.upgrade_rollback_advice("SRX345", "24.4R1.9")[0]
    assert "software rollback" in JUNOS.upgrade_rollback_advice("SRX345", "23.4R1.10")[0]


# ── Allow list and capabilities ──────────────────────────────────────────────


def test_every_show_command_is_on_the_allow_list():
    commands = [
        *JUNOS.upgrade_refusal_commands(),
        *JUNOS.upgrade_storage_commands(members=2),
        *JUNOS.upgrade_environment_show_commands(),
        JUNOS.show_version_command(),
        JUNOS.upgrade_resources_show_command(),
        JUNOS.upgrade_module_show_command(),
        JUNOS.upgrade_alternate_copy_show_command(),
    ]
    assert [command for command in commands if not JUNOS.show_commands.allows(command)] == []
    for command in (JUNOS.upgrade_cleanup_command(), *JUNOS.upgrade_activate_commands(EX_PATH), "show configuration"):
        assert not JUNOS.show_commands.allows(command)


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("upgrade_install_add_command", (EX_PATH,)),
        ("upgrade_redundancy_show_command", ()),
        ("upgrade_boot_mode_show_command", ()),
        ("upgrade_transfer_window_show_command", ()),
        ("upgrade_boot_vars_show_command", ()),
        ("upgrade_standby_flash_filesystems", ()),
        ("upgrade_cpld_show_command", ()),
    ],
)
def test_what_junos_lacks_still_raises(method, arguments):
    with pytest.raises(DriverCapabilityError):
        getattr(JUNOS, method)(*arguments)


def test_new_methods_raise_on_a_driver_without_them():
    # A caller learns from the raise that the platform lacks the capability.
    generic = get_driver("frobozz_os")
    names = [
        name
        for name in vars(type(JUNOS))
        if name.startswith(("upgrade_", "parse_image", "parse_checksum", "parse_validate", "parse_resources"))
        or name in ("parse_cleanup_preview", "parse_alternate_copy_problem")
    ]
    assert len(names) > 30
    for name in names:
        method = getattr(generic, name)
        required = {
            p.name: "" for p in inspect.signature(method).parameters.values() if p.default is inspect.Parameter.empty
        }
        assert hasattr(Driver, name)
        with pytest.raises(DriverCapabilityError):
            method(**required)
