"""The Aruba AOS-CX driver's side of the upgrade tool.

All device output here is invented; the shapes the vendor pages do not show
are marked unconfirmed in the design
(docs/superpowers/specs/2026-12-21-upgrade-aruba-aoscx-design.md).
"""

import pytest
from netcontrol.drivers.base import (
    Driver,
    DriverCapabilityError,
    DriverInputError,
    get_driver,
    upgrade_refusal,
    upgrade_steps,
)

CX = get_driver("aruba_aoscx")
IMAGE = "FL_10_13_1000.swi"
FAMILY_IMAGE = "ArubaOS-CX_6400-6300_10_13_1000.swi"
PATH = f"secondary:{IMAGE}"
SHA = "a1" * 32
OLD_SHA = "b2" * 32


def show_version(release="FL.10.12.0006", active="primary"):
    return f"ArubaOS-CX\nVersion      : {release}\nActive Image : {active}\n"


def show_images(release="FL.10.13.1000", sha=SHA, default="primary"):
    return (
        "ArubaOS-CX Primary Image\n"
        f"Version : FL.10.12.0006\nSHA-256 : {OLD_SHA}\n\n"
        "ArubaOS-CX Secondary Image\n"
        f"Version : {release}\nSHA-256 : {sha}\n\n"
        f"Default Image : {default}\n"
    )


VERIFIED = "Primary : signed, compatible\nSecondary : signed, compatible\n"


@pytest.mark.parametrize("name", [IMAGE, FAMILY_IMAGE])
def test_release_from_both_file_name_forms(name):
    assert CX.upgrade_image_version(name) == "10.13.1000"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "switch-image.swi",
        "FL_10_13.swi",
        "FL_10_13_100.swi",
        "FL_10_13_1000.bin",
        "FL_10_13_1000.swi\nboot system primary",
        "x; reload FL_10_13_1000.swi",
        "../FL_10_13_1000.swi",
    ],
)
def test_bad_image_name_builds_no_command(name):
    assert CX.upgrade_image_version(name) is None
    assert "not an AOS-CX image name" in CX.upgrade_image_problem(name)
    for build in (CX.upgrade_activate_commands, CX.upgrade_impact_show_command):
        with pytest.raises(DriverInputError):
            build(f"secondary:{name}")


@pytest.mark.parametrize("path", [IMAGE, f"flash:{IMAGE}", f"secondary;reload:{IMAGE}", f"Secondary :{IMAGE}"])
def test_bad_slot_builds_no_command(path):
    with pytest.raises(DriverInputError):
        CX.upgrade_activate_commands(path)


def test_running_release_and_whole_comparison():
    assert CX.upgrade_running_version(show_version("FL.10.13.1000BJ")) == "10.13.1000"
    assert CX.upgrade_running_version(show_version("10.13.1000")) is None
    assert CX.upgrade_running_version("Version : FL.10.13.1000\n") is None
    assert CX.upgrade_release_matches("10.13.1000", "10.13.1000")
    assert not CX.upgrade_release_matches("10.13.100", "10.13.1000")
    assert not CX.upgrade_release_matches(None, None)


def test_release_refusals():
    assert CX.upgrade_release_problem("10.12.0006", "10.13.1000") == ""
    assert "current release" in CX.upgrade_release_problem(None, "10.13.1000")
    assert "target release" in CX.upgrade_release_problem("10.12.0006", None)
    assert "Downgrades" in CX.upgrade_release_problem("10.13.1000", "10.12.0006")
    assert "ISSU" in CX.upgrade_release_problem("10.12.0006", "10.13.1000", issu=True)


def test_series_of_the_image():
    assert CX.upgrade_series_problem(IMAGE, show_version()) == ""
    assert "another series" in CX.upgrade_series_problem(IMAGE, show_version("ML.10.12.0006"))
    assert "unknown" in CX.upgrade_series_problem(IMAGE, "% Invalid input")
    system = "Product Name : EX001A 6300M Example Switch\n"
    assert CX.upgrade_series_problem(FAMILY_IMAGE, show_version(), system) == ""
    other = "Product Name : EX002A 6100 Example Switch\n"
    assert "another series" in CX.upgrade_series_problem(FAMILY_IMAGE, show_version(), other)
    assert "could not be read" in CX.upgrade_series_problem(FAMILY_IMAGE, show_version(), "")
    assert "another series" in CX.upgrade_image_problem(FAMILY_IMAGE, "6100")
    assert CX.upgrade_image_problem(FAMILY_IMAGE, "UNKNOWN") == ""


@pytest.mark.parametrize("active,target", [("primary", "secondary"), ("secondary", "primary"), ("third", "")])
def test_target_slot_is_never_the_booted_one(active, target):
    assert CX.upgrade_target_slot(show_version(active=active)) == target


def test_storage_check_and_overwrite():
    outputs = {"show version": show_version(), "show images": show_images()}
    assert CX.upgrade_storage_commands() == list(outputs)
    assert CX.upgrade_storage_problem(outputs, 10**9) == ""
    assert "booted slot" in CX.upgrade_storage_problem({**outputs, "show version": "ArubaOS-CX\n"}, 1)
    assert "slots" in CX.upgrade_storage_problem({**outputs, "show images": "% Invalid input"}, 1)
    assert CX.upgrade_overwrite_refusal(PATH, {"booted": "primary"}) == ""
    assert "never overwritten" in CX.upgrade_overwrite_refusal(f"primary:{IMAGE}", {"booted": "primary"})
    assert "unknown" in CX.upgrade_overwrite_refusal(PATH, None)


def test_image_check_passes():
    assert CX.upgrade_slot_problem(PATH, show_images(), VERIFIED, SHA.upper()) == ""


def test_full_flash_leaves_a_slot_that_fails_the_image_check():
    # The copy ran out of room, so the slot holds no image.
    images = show_images().replace(f"Version : FL.10.13.1000\nSHA-256 : {SHA}\n", "")
    assert "no readable release" in CX.upgrade_slot_problem(PATH, images, VERIFIED, SHA)


def test_image_check_refusals():
    check = CX.upgrade_slot_problem
    assert "not 10.13.1000" in check(PATH, show_images("FL.10.13.100"), VERIFIED, SHA)
    assert "differs" in check(PATH, show_images(sha=OLD_SHA), VERIFIED, SHA)
    assert "could not be compared" in check(PATH, show_images(sha=""), VERIFIED, SHA)
    assert check(PATH, show_images(sha=OLD_SHA), VERIFIED, SHA, skip_checksum=True) == ""
    for reply in ("", "Secondary : unsigned, compatible\n", "Secondary : signed, not compatible\n"):
        assert "signed and compatible" in check(PATH, show_images(), reply, SHA, skip_checksum=True)


def test_prestage_reads_and_warnings():
    assert CX.parse_boot_vars(show_images(default="secondary"))["entries"][0]["boot"] == "secondary"
    assert CX.parse_boot_vars("") == {}
    outputs = {"show version": show_version(), "show images": show_images()}
    assert CX.parse_upgrade_advisories(outputs) == []
    outputs["show images"] = show_images(default="secondary")
    assert "power cut" in CX.parse_upgrade_advisories(outputs)[0]
    assert "could not be read" in CX.parse_upgrade_advisories({})[0]
    assert CX.parse_save_problem("Copying configuration: [Success]\n") == ""
    assert CX.parse_save_problem("Copying configuration: failed\n")


def test_every_show_command_is_allowed():
    commands = [
        *CX.upgrade_storage_commands(),
        *CX.upgrade_advisory_show_commands(),
        CX.upgrade_boot_vars_show_command(),
        CX.upgrade_impact_show_command(PATH),
        CX.show_version_command(),
        "show images verify",
        "show system",
        "show vsf",
        "show vsx status",
        "show vsx brief",
    ]
    assert [command for command in commands if not CX.show_commands.allows(command)] == []


def test_activate_commands():
    assert CX.upgrade_activate_commands(PATH) == ["boot system secondary"]
    assert CX.upgrade_reboot_wait() == 1800
    with pytest.raises(DriverCapabilityError):
        CX.upgrade_activate_commands(PATH, issu=True)


@pytest.mark.parametrize("prompt", ["Continue (y/n)? ", "Do you want to save the current configuration (y/n)? "])
def test_the_two_expected_prompts_are_answered(prompt):
    answer = CX.upgrade_activate_prompt(f"Default boot image set.\n{prompt}")
    assert (answer.answer, answer.reason) == ("y", "")
    assert answer.more == ("save" in prompt)


@pytest.mark.parametrize(
    "prompt,typed",
    [
        ("Erase the saved configuration (y/n)?", "n"),
        ("Unsafe updates are needed. Continue anyway (y/n)?", "n"),
        ("Proceed? [y/n]", "n"),
        ("Password:", ""),
        ("Press any key? ", ""),
    ],
)
def test_unexpected_prompt_is_not_accepted(prompt, typed):
    answer = CX.upgrade_activate_prompt(prompt)
    assert answer.answer == typed
    assert prompt.strip() in answer.reason


def test_parts_that_would_not_be_updated_stop_the_reload():
    text = "1 non-failsafe device(s) also need to be updated.\nContinue (y/n)?"
    answer = CX.upgrade_activate_prompt(text)
    assert answer.answer == "n" and "non-failsafe" in answer.reason


def test_unsafe_updates_in_the_preview():
    assert CX.upgrade_unsafe_updates("No component updates are needed\n") == []
    assert CX.upgrade_unsafe_updates("0 non-failsafe devices\nNon-failsafe updates : none\n") == []
    assert CX.upgrade_unsafe_updates("Module 1/1 CPLD  non-failsafe\nBoot ROM  failsafe\n") == [
        "Module 1/1 CPLD  non-failsafe"
    ]


@pytest.mark.parametrize("reply", ["", "Invalid input: vsx\n", "VSX is not configured\n"])
def test_a_switch_without_vsx(reply):
    assert CX.upgrade_pair_refusal(reply) == ""


def test_a_vsx_member_is_refused():
    assert "VSX pairs" in CX.upgrade_pair_refusal("ISL channel : In-Sync\n")


def test_release_of_a_slot():
    assert CX.upgrade_slot_release(PATH, show_images()) == "10.13.1000"
    assert CX.upgrade_slot_release(PATH, "") == ""


def test_no_prompt_and_failures():
    assert CX.upgrade_activate_prompt("Copying configuration: [Success]\nswitch#") is None
    # The read can stop on the save reply, before anything follows it.
    assert CX.upgrade_activate_prompt("Copying configuration: [Success]") is None
    assert CX.upgrade_activate_prompt("") is None
    assert CX.upgrade_activate_failure("ok\nInvalid input: boot\n") == "Invalid input: boot"
    assert CX.upgrade_activate_failure("Default boot image set.\n") == ""


def test_no_commit_and_rollback_by_hand():
    assert CX.upgrade_commit_command() == ""
    assert not CX.upgrade_supports_commit_hold()
    assert not CX.upgrade_supports_issu()
    assert not CX.upgrade_has_discrete_prestage()
    step = CX.upgrade_rollback_steps("primary:10.12.0006", router=False, stacked=False)[0]
    assert step == "To go back to 10.12.0006, run 'boot system primary' on the switch"
    assert "commit" not in CX.upgrade_unsettled_advice("10.13.1000", "").replace("no commit", "")
    with pytest.raises(DriverInputError):
        CX.upgrade_rollback_steps("flash", router=False, stacked=False)


def test_what_does_not_apply_stays_unimplemented():
    for method in ("upgrade_install_add_command", "upgrade_default_dest_path", "upgrade_checksum_show_command"):
        assert not CX.implements(method)
    with pytest.raises(DriverCapabilityError):
        CX.upgrade_install_add_command(PATH)
    assert type(get_driver("aruba_instant_on")).upgrade_activate_commands is Driver.upgrade_activate_commands


def test_campaign_steps():
    assert upgrade_steps("aruba_aoscx") == frozenset({"prestage", "transfer", "activate", "verify"})
    assert upgrade_refusal("aruba_aoscx") == ""
