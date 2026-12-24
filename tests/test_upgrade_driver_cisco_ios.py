"""Classic Cisco IOS upgrade methods of the driver. All output is invented."""

from __future__ import annotations

import pytest
from netcontrol.drivers.base import DriverCapabilityError, DriverInputError
from netcontrol.drivers.cisco_ios import (
    CiscoIOSDriver,
    IosUpgradeState,
    ios_release_key,
    parse_ios_image_name,
    same_ios_release,
)
from netcontrol.routes import upgrades

DRV = CiscoIOSDriver()

OLD_BIN = "c2960x-universalk9-mz.152-7.E2.bin"
OLD_PATH = f"flash:/c2960x-universalk9-mz.152-7.E2/{OLD_BIN}"
NEW_BIN = "c2960x-universalk9-mz.152-7.E8.bin"
NEW_TAR = "c2960x-universalk9-tar.152-7.E8.tar"
NEW_EXTRACTED = f"flash:/c2960x-universalk9-mz.152-7.E8/{NEW_BIN}"
RTR_OLD = "c2900-universalk9-mz.SPA.157-3.M5.bin"
RTR_NEW = "c2900-universalk9-mz.SPA.159-3.M3.bin"
RTR_TAR = "c2900-universalk9-tar.159-3.M3.tar"

MODERN_CONFIG = "hostname lab-sw-01\ntacacs server LAB\n address ipv4 192.0.2.10\n key 7 0000\nend\n"


def switch_version(release: str = "15.2(7)E2", image: str = OLD_PATH, members: int = 1, model="WS-C2960X-24TS-L"):
    rows = "\n".join(
        f"{'*' if n == 1 else ' '}    {n} 28    {model}   {release}             C2960X-UNIVERSALK9-M"
        for n in range(1, members + 1)
    )
    return f"""\
Cisco IOS Software, C2960X Software (C2960X-UNIVERSALK9-M), Version {release}, RELEASE SOFTWARE (fc1)
lab-sw-01 uptime is 3 weeks, 2 days
System image file is "{image}"
cisco {model} (APM86XXX) processor (revision A0) with 524288K bytes of memory.
Model number                    : {model}

Switch Ports Model              SW Version            SW Image
------ ----- -----              ----------            ----------
{rows}

Configuration register is 0xF
"""


def router_version(
    release: str = "15.7(3)M5",
    register: str = "0x2102",
    image: str = f"flash0:{RTR_OLD}",
    software: str = "C2900 Software (C2900-UNIVERSALK9-M)",
):
    return f"""\
Cisco IOS Software, {software}, Version {release}, RELEASE SOFTWARE (fc1)
lab-rtr-01 uptime is 1 week
System image file is "{image}"
Cisco CISCO2911/K9 (revision 1.0) with 483328K/40960K bytes of memory.
Configuration register is {register}
"""


def switch_boot(*paths: str, manual: str = "no") -> str:
    """``show boot``: the first member has no heading, the others do."""
    blocks = [
        f"BOOT path-list      : {path}\nConfig file         : flash:/config.text\nManual Boot         : {manual}\n"
        for path in paths
    ]
    return "".join(
        block if n == 1 else f"-------------------\nSwitch {n}\n-------------------\n{block}"
        for n, block in enumerate(blocks, 1)
    )


def router_boot(*paths: str) -> str:
    value = "".join(f"{path},1;" for path in paths)
    return f"BOOT variable = {value}\nCONFIG_FILE variable =\nStandby not ready to show bootvar\n\nConfiguration register is 0x2102\n"


def show_switch(*states: str) -> str:
    rows = "\n".join(
        f"{'*' if n == 1 else ' '}{n}       {'Master' if n == 1 else 'Member'} 0000.5e00.530{n}     1      4       {state}"
        for n, state in enumerate(states, 1)
    )
    return f"Switch#  Role   Mac Address     Priority Version  State\n{'-' * 58}\n{rows}\n"


def switch_state(release="15.2(7)E2", boot=None, **kwargs) -> IosUpgradeState:
    return DRV.parse_upgrade_state(
        switch_version(release, **kwargs), switch_boot(OLD_PATH) if boot is None else boot, show_switch("Ready")
    )


def stack_state(*states: str, boot: str | None = None, release="15.2(7)E2", members: int | None = None):
    return DRV.parse_upgrade_state(
        switch_version(release, members=members or len(states)),
        boot if boot is not None else switch_boot(*[OLD_PATH] * len(states)),
        show_switch(*states) if states else "% Invalid input detected",
    )


def router_state(boot: str | None = None, **kwargs) -> IosUpgradeState:
    return DRV.parse_upgrade_state(router_version(**kwargs), router_boot(f"flash0:{RTR_OLD}") if boot is None else boot)


def refusals(image: str, state: IosUpgradeState, config: str = MODERN_CONFIG, **kwargs) -> str:
    return "; ".join(
        DRV.upgrade_image_file_refusals(image, state, running_config=config, **{"previous_on_flash": True, **kwargs})
    )


# ── Names and releases ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "platform", "release", "archive"),
    [
        (NEW_BIN, "c2960x", "15.2(7)E8", False),
        ("c2960x-universalk9-mz.152-7E.bin", "c2960x", "15.2(7)E", False),
        ("c2960xr-universalk9-tar.152-7.E8.tar", "c2960xr", "15.2(7)E8", True),
        (RTR_NEW, "c2900", "15.9(3)M3", False),
        ("c2900-universalk9-mz.SPA.159-3.M3a.bin", "c2900", "15.9(3)M3a", False),
    ],
)
def test_image_name(name, platform, release, archive):
    image = parse_ios_image_name(name)
    assert image is not None
    assert (image.platform, image.release, image.archive) == (platform, release, archive)


BAD_NAMES = [
    "",
    "cat9k_iosxe.17.12.04.SPA.bin",
    "cat3k_caa-universalk9.SPA.03.06.06.E.152-2.E6.bin",  # IOS XE 3.x carries an IOS release too
    "cat3k_caa-universalk9.SPA.03.06.06E.152-2.E6.bin",
    "cat3k_caa-universalk9.SPA.03.06.05bE.152-2.E5b.bin",
    "cat3k_caa-universalk9.SPA.03.03.05SE.150-1.EZ5.bin",
    "cat4500e-universalk9.SPA.03.11.03a.E.152-7.E3a.bin",
    "c2960x-universalk9-mz.latest.bin",
    f"{NEW_BIN}\nreload",
    f"{NEW_BIN}\n",
    f"x;{NEW_BIN}",
    f"-{NEW_BIN}",
    f"../{NEW_BIN}",
    f"c2960x mz{NEW_BIN}",
    f"c2960x-|{NEW_BIN}",
]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_bad_image_name_reaches_no_command(name):
    assert parse_ios_image_name(name) is None
    assert "could not be read from the image name" in refusals(name, switch_state())
    with pytest.raises(DriverInputError):
        DRV.upgrade_activate_commands(f"flash:{name}", previous_image=OLD_PATH)
    with pytest.raises(DriverInputError):
        DRV.upgrade_storage_plan(name, 100)


@pytest.mark.parametrize(
    "path", ["", NEW_BIN, f"tftp:{NEW_BIN}", f"flash:../{NEW_BIN}", "flash:a b.bin", "flash:a\nreload"]
)
def test_only_a_plain_file_on_flash_reaches_a_command(path):
    calls = (
        DRV.upgrade_md5_command,
        DRV.upgrade_file_show_command,
        lambda p: DRV.upgrade_boot_commands(p, previous_image=OLD_PATH, router=True, stacked=False),
        lambda p: DRV.upgrade_boot_commands(f"flash:{NEW_BIN}", previous_image=p, router=True, stacked=False),
        lambda p: DRV.upgrade_restore_boot_commands(p, router=True, stacked=False),
    )
    for call in calls:
        with pytest.raises(DriverInputError):
            call(path)


def test_releases_compare_whole_and_in_order():
    assert same_ios_release("15.2(7)E8", " 15.2(7)E8")
    assert not same_ios_release("15.2(7)E", "15.2(7)E8")
    assert not same_ios_release("", "") and not same_ios_release(None, None)
    order = ["15.0(2)EX", "15.2(3)E", "15.2(3)E3", "15.2(7)E2", "15.2(7)E8", "15.2(7)E10", "15.9(3)M"]
    assert sorted(reversed(order), key=ios_release_key) == order
    assert ios_release_key("17.12.4") is None


# ── What the device reports ─────────────────────────────────────────────────


def test_switch_state():
    state = switch_state()
    assert (state.kind, state.model, state.release) == ("switch", "WS-C2960X-24TS-L", "15.2(7)E2")
    assert state.running_image == OLD_PATH and state.members == {"1": "Ready"} and state.stack_size == 1
    assert state.previous_boot == OLD_PATH


def test_router_state_and_register_at_next_reload():
    state = router_state(register="0x2102 (will be 0x2142 at next reload)")
    assert (state.kind, state.release, state.config_register) == ("router", "15.7(3)M5", "0x2142")
    assert state.boot["entries"] == [
        {
            "scope": "active",
            "boot": f"flash0:{RTR_OLD}",
            "boot_list": f"flash0:{RTR_OLD}",
            "manual_boot": None,
            "config_register": "0x2102",
        }
    ]


def test_ios_xe_and_unreadable_show_version_give_no_state():
    for output in ("", "Cisco IOS XE Software, Version 17.12.04\n"):
        assert DRV.parse_upgrade_state(output) == IosUpgradeState()
    assert "not recognised" in refusals(NEW_BIN, IosUpgradeState())


def test_boot_variable_forms():
    entries = DRV.parse_boot_vars(switch_boot(OLD_PATH, NEW_EXTRACTED, manual="yes"))["entries"]
    assert [(e["scope"], e["boot"], e["manual_boot"]) for e in entries] == [
        ("active", OLD_PATH, True),
        ("switch 2", NEW_EXTRACTED, True),
    ]
    both = DRV.parse_boot_vars(
        "Current Boot Variables:\nBOOT variable = flash:a.bin;\nBoot Variables on next reload:\nBOOT variable = flash:b.bin;\n"
    )
    assert both["entries"][0]["boot"] == "flash:b.bin"
    assert DRV.parse_boot_vars("BOOT variable does not exist\n")["entries"][0]["boot"] == ""
    assert DRV.parse_boot_vars("% Invalid input detected") == {}
    assert DRV.parse_boot_vars("Configuration register is 0x2102\n") == {}


def test_show_commands_are_on_the_allow_list():
    commands = [
        DRV.show_version_command(),
        DRV.upgrade_boot_vars_show_command(),
        DRV.upgrade_boot_vars_show_command(router=True),
        DRV.upgrade_stack_show_command(),
    ]
    assert commands == ["show version", "show boot", "show bootvar", "show switch"]
    assert all(DRV.show_commands.allows(command) for command in commands)
    assert not DRV.show_commands.allows("show running-config")


# ── Storage and image check ─────────────────────────────────────────────────


def test_storage_needed():
    assert DRV.upgrade_storage_plan(NEW_BIN, 1000) == {"": 1100}
    assert DRV.upgrade_storage_plan(NEW_BIN, 1000, image_on_flash=True) == {"": 0}
    assert DRV.upgrade_storage_plan(NEW_TAR, 1000) == {"": 2200}
    assert DRV.upgrade_storage_plan(NEW_TAR, 1000, image_on_flash=True, stack_members=["1", "2"]) == {
        "": 1200,
        "flash1:": 1200,
        "flash2:": 1200,
    }


def test_full_or_unreadable_flash_refuses():
    assert DRV.upgrade_storage_show_command("flash:") == "dir flash: | include bytes"
    assert DRV.upgrade_storage_refusal("flash:", "122185728 bytes total (1100 bytes free)", 1100) == ""
    full = DRV.upgrade_storage_refusal("flash:", "122185728 bytes total (0 bytes free)", 1100)
    assert full == "Not enough space on flash:: 0 bytes free, 1100 needed"
    for output in ("", "% Invalid input detected", "122185728 bytes total"):
        assert "could not be read" in DRV.upgrade_storage_refusal("flash:", output, 1100)
    for path in ("tftp:", "flash: | redirect x", "flash:\n"):
        with pytest.raises(DriverInputError):
            DRV.upgrade_storage_show_command(path)


def test_file_present_needs_a_size():
    path = f"flash:/{NEW_BIN}"
    assert DRV.upgrade_file_show_command(path) == f"dir flash:{NEW_BIN}"
    listing = f"Directory of flash:/{NEW_BIN}\n\n  5  -rwx    {{}}  Jan 2 2026 03:04:05 +00:00  {NEW_BIN}\n"
    assert DRV.parse_file_present(path, listing.format(25000000))
    assert not DRV.parse_file_present(path, listing.format(0))
    assert not DRV.parse_file_present(path, f"%Error opening flash:/{NEW_BIN} (No such file or directory)")


def test_md5_reply():
    digest = "0123456789abcdef" * 2
    assert DRV.upgrade_md5_command(f"flash:{NEW_BIN}") == f"verify /md5 flash:{NEW_BIN}"
    assert DRV.parse_md5(f"....Done!\nverify /md5 (flash:{NEW_BIN}) = {digest.upper()}\n") == digest
    assert DRV.parse_md5("%Error verifying flash (No such file or directory)") == ""


# ── Refusals ────────────────────────────────────────────────────────────────


def test_healthy_devices_have_no_refusal():
    assert refusals(NEW_BIN, switch_state()) == ""
    assert refusals(NEW_TAR, stack_state("Ready", "Ready")) == ""
    assert refusals(RTR_NEW, router_state(), config="") == ""


@pytest.mark.parametrize(
    ("image", "state", "options", "message"),
    [
        (RTR_NEW, switch_state(), {}, "does not match this model"),
        ("c2960xr-universalk9-mz.152-7.E8.bin", switch_state(), {}, "does not match this model"),
        (NEW_BIN, router_state(), {}, "does not match this model"),
        (RTR_TAR, router_state(), {}, "Routers take a .bin"),
        (NEW_BIN, stack_state("Ready", "Ready"), {}, "Use the .tar image for a stack"),
        (NEW_TAR, stack_state("Ready", "Version Mismatch"), {}, "Stack is not healthy: 2 Version Mismatch"),
        (NEW_TAR, stack_state("Ready", "VERSION_MISMATCH"), {}, "Stack is not healthy"),
        (NEW_TAR, stack_state(members=2), {}, "show switch does not list every member"),
        (NEW_BIN, switch_state(), {"issu": True}, "Not supported on classic IOS"),
        (
            RTR_NEW,
            router_state(boot=f"BOOT variable = flash0:{RTR_OLD};\nStandby BOOT variable = flash0:{RTR_OLD};\n"),
            {},
            "two supervisors",
        ),
        (NEW_BIN, switch_state(model="WS-C4506-E"), {}, "WS-C4506-E are not supported"),
        (NEW_BIN, switch_state(boot=switch_boot(OLD_PATH, manual="yes")), {}, "would not boot the new image by itself"),
        (RTR_NEW, router_state(register="0x2142"), {}, "would not boot the new image by itself"),
        (NEW_BIN, switch_state(boot="% Invalid input detected"), {}, "No way back could be recorded"),
        (NEW_BIN, switch_state(image="tftp://192.0.2.10/image.bin"), {}, "No way back could be recorded"),
        (NEW_BIN, switch_state(), {"previous_on_flash": False}, "running image is not on flash"),
        (NEW_BIN, switch_state(), {"config": ""}, "running configuration could not be read"),
        (NEW_BIN, switch_state(), {"config": "hostname lab-sw-01\ntacacs"}, "running configuration could not be read"),
    ],
)
def test_refusal(image, state, options, message):
    assert message in refusals(image, state, **options)


@pytest.mark.parametrize(
    ("image", "state", "message"),
    [
        (NEW_BIN, stack_state("Ready", "Ready"), "Use the .tar image for a stack"),
        (NEW_BIN, stack_state(members=2), "Use the .tar image for a stack"),  # ``show switch`` not read
        (RTR_TAR, router_state(), "Routers take a .bin image"),
        (NEW_TAR, stack_state("Ready", "Ready"), ""),
        (NEW_BIN, switch_state(), ""),
        (NEW_TAR, switch_state(), ""),
        (RTR_NEW, router_state(), ""),
    ],
)
def test_file_type_the_device_takes(image, state, message):
    assert DRV.upgrade_file_type_refusal(image, state) == message


@pytest.mark.parametrize(
    ("running", "target", "message"),
    [
        ("15.0(2)EX", "152-7.E8", "Upgrade to 15.2(3)E3 first"),
        ("15.2(3)E", "152-7.E8", "Upgrade to 15.2(3)E3 first"),
        ("15.0(2)EX", "152-3.E3", ""),
        ("15.2(3)E3", "152-7.E8", ""),
        ("15.2(7)E8", "150-2.EX", "This downgrade is not supported"),
        ("not-a-release", "152-7.E8", "running release could not be read"),
    ],
)
def test_release_limits(running, target, message):
    found = refusals(f"c2960x-universalk9-mz.{target}.bin", switch_state(running))
    assert (message in found) if message else found == ""


GROUP = "aaa group server {} LAB\n server-private 192.0.2.10 key {}\nend\n"


@pytest.mark.parametrize(
    ("running", "target", "config", "message"),
    [
        ("15.2(7)E2", "152-7.E8", "tacacs-server host 192.0.2.10\nend\n", "`tacacs server` form"),
        ("15.2(7)E2", "152-7.E8", GROUP.format("tacacs+", "7 00"), "Replace `server-private`"),
        ("15.2(7)E2", "152-7.E8", GROUP.format("radius", "7 00"), ""),
        ("15.2(7)E2", "152-7.E3", "tacacs server LAB\n key 6 invented\nend\n", ""),
        ("15.2(7)E8", "152-7.E2", "tacacs server LAB\n key 6 invented\nend\n", "Remove Type 6"),
        ("15.2(7)E8", "152-7.E2", "tacacs-server host 192.0.2.10 key 6 invented\nend\n", "Remove Type 6"),
        ("15.2(7)E8", "152-7.E2", GROUP.format("tacacs+", "6 invented"), "Remove Type 6"),
        ("15.2(7)E8", "152-7.E2", GROUP.format("radius", "6 invented"), ""),
        ("15.2(7)E8", "152-7.E2", "radius server LAB\n key 6 invented\nend\n", ""),
        ("15.2(7)E8", "152-7.E2", "tacacs server LAB\n key 7 00\nend\n", ""),
    ],
)
def test_tacacs_limits(running, target, config, message):
    found = refusals(f"c2960x-universalk9-mz.{target}.bin", switch_state(running), config)
    assert (message in found) if message else found == ""


def test_renamed_running_image_still_checks_the_platform():
    renamed = {"image": "flash0:ios.bin", "boot": router_boot("flash0:ios.bin")}
    other = "c3900-universalk9-mz.SPA.159-3.M3.bin"
    assert router_state(**renamed).platform == "c2900"
    assert refusals(RTR_NEW, router_state(**renamed)) == ""
    assert "does not match this model" in refusals(other, router_state(**renamed))
    unnamed = router_state(**renamed, software="Software")
    assert unnamed.kind == "router" and unnamed.platform == ""
    assert "does not name the platform" in refusals(RTR_NEW, unnamed)


def test_switch_whose_members_cannot_be_read_is_refused():
    version = switch_version(members=0)
    state = DRV.parse_upgrade_state(version, switch_boot(OLD_PATH), "% Invalid input detected")
    assert "Stack is not healthy" in refusals(NEW_BIN, state)


# ── Activate, reload, commit, rollback ──────────────────────────────────────


def test_router_commands_keep_the_old_image_as_fallback():
    assert DRV.upgrade_activate_commands(f"flash0:{RTR_NEW}", previous_image=f"flash0:{RTR_OLD}", router=True) == [
        "configure terminal",
        "no boot system",
        f"boot system flash0:{RTR_NEW}",
        f"boot system flash0:{RTR_OLD}",
        "end",
        "write memory",
        "reload",
    ]


def test_switch_commands():
    assert DRV.upgrade_boot_commands(f"flash:/{NEW_BIN}", previous_image=OLD_PATH, router=False, stacked=False) == [
        "configure terminal",
        f"boot system flash:{NEW_BIN}",
        "end",
        "write memory",
    ]
    assert DRV.upgrade_boot_commands(f"flash:{NEW_TAR}", previous_image=OLD_PATH, router=False, stacked=True) == [
        f"archive download-sw /leave-old-sw flash:{NEW_TAR}",
        "write memory",
    ]


def test_activate_needs_a_way_back_and_the_right_image():
    with pytest.raises(DriverCapabilityError, match="way back"):
        DRV.upgrade_activate_commands(f"flash:{NEW_BIN}")
    with pytest.raises(DriverCapabilityError, match="ISSU"):
        DRV.upgrade_activate_commands(f"flash:{NEW_BIN}", issu=True, previous_image=OLD_PATH)
    for image, previous, options in (
        (NEW_BIN, OLD_PATH, {"stacked": True}),
        (NEW_TAR, OLD_PATH, {"router": True}),
        (RTR_NEW, f"flash0:{RTR_NEW}", {"router": True}),
    ):
        with pytest.raises(DriverInputError):
            DRV.upgrade_activate_commands(f"flash:{image}", previous_image=previous, **options)


def test_boot_variable_read_back():
    new_bin = f"flash:{NEW_BIN}"
    assert DRV.upgrade_boot_problem(new_bin, switch_state(boot=switch_boot(f"flash:/{NEW_BIN}"))) == ""
    assert "not the new image" in DRV.upgrade_boot_problem(new_bin, switch_state())
    assert "is empty" in DRV.upgrade_boot_problem(new_bin, switch_state(boot=switch_boot("")))
    assert "could not be read" in DRV.upgrade_boot_problem(new_bin, switch_state(boot="garbage"))
    tar = f"flash:{NEW_TAR}"
    ready = ("Ready", "Ready")
    assert DRV.upgrade_boot_problem(tar, stack_state(*ready, boot=switch_boot(NEW_EXTRACTED, NEW_EXTRACTED))) == ""
    one_old = DRV.upgrade_boot_problem(tar, stack_state(*ready, boot=switch_boot(NEW_EXTRACTED, OLD_PATH)))
    assert one_old.startswith("The boot variable (switch 2)")
    assert "every member" in DRV.upgrade_boot_problem(tar, stack_state(*ready, boot=switch_boot(NEW_EXTRACTED)))


@pytest.mark.parametrize(
    ("release", "boot", "image", "recorded", "present", "step"),
    [
        ("15.2(7)E8", NEW_EXTRACTED, OLD_PATH, OLD_PATH, True, "compare"),
        ("15.2(7)E2", OLD_PATH, "", "", True, "start"),
        ("15.2(7)E2", NEW_EXTRACTED, OLD_PATH, OLD_PATH, True, "reload"),
        ("15.2(7)E2", NEW_EXTRACTED, OLD_PATH, OLD_PATH, False, "restore"),
        ("15.2(7)E2", "", OLD_PATH, OLD_PATH, True, "restore"),
        ("15.2(7)E2", "flash:other.bin", OLD_PATH, "", True, "restore"),
        # Recorded, then interrupted before the first change.
        ("15.2(7)E2", OLD_PATH, OLD_PATH, OLD_PATH, True, "start"),
        ("15.2(7)E2", "", OLD_PATH, "", True, "start"),
        # Rolled back with the logged steps, which name only the previous image.
        ("15.2(7)E2", OLD_PATH, OLD_PATH, "flash:/other.bin", True, "start"),
        ("15.2(7)E2", OLD_PATH, OLD_PATH, f"{OLD_PATH};flash:/spare.bin", True, "start"),
        ("15.2(7)E2", f"{OLD_PATH};flash:/new.bin", OLD_PATH, "flash:/other.bin", True, "restore"),
        ("15.2(7)E2", "", OLD_PATH, "flash:/other.bin", True, "restore"),
    ],
)
def test_resume_after_a_restart(release, boot, image, recorded, present, step):
    state = switch_state(release, boot=switch_boot(boot))
    assert (
        DRV.upgrade_resume_step(
            f"flash:{NEW_TAR}", state, previous_image=image, previous_boot=recorded, boot_files_present=present
        )
        == step
    )


def booted_after(commands: list[str]) -> list[str]:
    """The files the ``boot system`` lines name, as the device then lists them."""
    lines = [
        c.removeprefix("boot system ").removesuffix(" switch all") for c in commands if c.startswith("boot system")
    ]
    return [path for line in lines for path in line.split(";")]


@pytest.mark.parametrize("recorded", [OLD_PATH, "", f"{OLD_PATH};flash:/spare.bin"])
@pytest.mark.parametrize("members", [1, 2])
def test_switch_can_start_again_after_one_restore(recorded, members):
    def step(*boot):
        state = stack_state(*["Ready"] * members, boot=switch_boot(*boot))
        return DRV.upgrade_resume_step(
            f"flash:{NEW_TAR}", state, previous_image=OLD_PATH, previous_boot=recorded, boot_files_present=False
        )

    assert step(*[NEW_EXTRACTED] * members) == "restore"
    commands = DRV.upgrade_restore_boot_commands(OLD_PATH, recorded, router=False, stacked=members > 1)
    assert step(*[";".join(booted_after(commands))] * members) == "start"
    typed = DRV.upgrade_restore_boot_commands(OLD_PATH, router=False, stacked=members > 1)  # the rollback steps
    assert step(*[";".join(booted_after(typed))] * members) == "start"
    if members > 1:
        assert step(OLD_PATH, NEW_EXTRACTED) == "restore"
        assert step(OLD_PATH) == "restore"  # a member not read


@pytest.mark.parametrize("recorded", ["", f"flash0:{RTR_OLD}", f"flash0:{RTR_OLD};flash0:spare.bin"])
def test_router_can_start_again_after_one_restore(recorded):
    previous = f"flash0:{RTR_OLD}"

    def step(*boot):
        return DRV.upgrade_resume_step(
            f"flash0:{RTR_NEW}",
            router_state(boot=router_boot(*boot)),
            previous_image=previous,
            previous_boot=recorded,
            boot_files_present=False,
        )

    assert step(f"flash0:{RTR_NEW}", previous) == "restore"
    assert (
        step(*booted_after(DRV.upgrade_restore_boot_commands(previous, recorded, router=True, stacked=False)))
        == "start"
    )


def test_reload_answers_only_its_own_confirmation():
    assert DRV.upgrade_reload_command() == "reload"
    assert DRV.upgrade_reload_reply("reload\nProceed with reload? [confirm]") == "\n"
    for output in (
        "",
        "System configuration has been modified. Save? [yes/no]: ",
        "Proceed with reload? [confirm]\nSystem configuration has been modified. Save? [yes/no]:",
        "Erase flash:? [confirm]",
        "lab-sw-01#",
    ):
        assert DRV.upgrade_reload_reply(output) is None


def test_nothing_to_commit_or_hold():
    assert DRV.upgrade_commit_command() == ""
    assert DRV.upgrade_supports_commit_hold() is False
    assert DRV.upgrade_supports_issu() is False
    assert DRV.upgrade_has_discrete_prestage() is False
    with pytest.raises(DriverCapabilityError):
        DRV.upgrade_install_add_command(f"flash:{NEW_BIN}")


def test_restore_puts_back_the_list_as_read():
    first, second = f"flash0:{RTR_OLD}", "flash0:old-fallback.bin"
    recorded = router_state(boot=router_boot(first, second)).previous_boot
    assert DRV.upgrade_restore_boot_commands(first, recorded, router=True, stacked=False) == [
        "configure terminal",
        "no boot system",
        f"boot system {first}",
        f"boot system {second}",
        "end",
        "write memory",
    ]
    # No list on record (the variable was empty): the image that ran.
    path = OLD_PATH.replace(":/", ":")
    assert DRV.upgrade_restore_boot_commands(OLD_PATH, router=False, stacked=False)[1] == f"boot system {path}"
    assert (
        DRV.upgrade_restore_boot_commands(OLD_PATH, router=False, stacked=True)[1] == f"boot system {path} switch all"
    )


def test_rollback_steps_name_the_recorded_image():
    steps = "\n".join(DRV.upgrade_rollback_steps(f"flash0:{RTR_OLD}", router=True, stacked=False))
    for text in (f"dir flash0:{RTR_OLD}", "no boot system", "write memory", "show bootvar", "reload", "show version"):
        assert text in steps


# ── The campaign's boot check ───────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("device_type", "boot", "refused"),
    [
        ("cisco_ios", switch_boot(OLD_PATH), ""),
        ("cisco_ios", switch_boot(""), ""),
        ("cisco_ios", switch_boot(OLD_PATH, manual="yes"), "manual boot is enabled"),
        ("cisco_xe", "BOOT variable = flash:image.bin;\n", "not a .conf file"),
    ],
)
async def test_campaign_boot_check_wants_packages_conf_from_ios_xe_only(monkeypatch, device_type, boot, refused):
    class Conn:
        def send_command(self, command, **_kwargs):
            assert command == "show boot"
            return boot

    async def emit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(upgrades, "_emit", emit)
    error = await upgrades._boot_vars_gate(Conn(), 1, 1, "192.0.2.1", device_type)
    assert (refused in (error or "")) if refused else error is None
