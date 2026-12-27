"""The Netgear ProSAFE driver's side of the upgrade tool.

All device output here is invented; the design
(docs/superpowers/specs/2026-12-21-upgrade-netgear-prosafe-design.md) marks
the layouts and prompts that are not confirmed.
"""

import pytest
from netcontrol.drivers.base import (
    DriverCapabilityError,
    DriverInputError,
    get_driver,
    image_file_driver,
    upgrade_refusal,
    upgrade_steps,
)

SW = get_driver("netgear_prosafe")
IMAGE = "M4350-v14.0.9.10.stk"
OLD, NEW = "14.0.6.19", "14.0.9.10"
MB = 1024**2


def bootvar(*rows, current="image1", following="image1"):
    rows = rows or ((OLD, "14.0.4.2"),)
    body = "".join(
        f"    {unit}    {one}    {two}    {current}    {following}\n" for unit, (one, two) in enumerate(rows, 1)
    )
    return (
        "Image Descriptions\n\n image1 :\n image2 :\n\n Images currently available on Flash\n\n"
        "------------------------------------------------------\n"
        " unit    image1    image2    current-active    next-active\n"
        "------------------------------------------------------\n\n" + body
    )


def flash(free=None, size=30 * MB):
    listing = "".join(f" -rwx  {size}  Dec 21 2026 10:00:00  {name}\n" for name in ("image1", "image2"))
    return listing + (f"\nBytes Free: {free}\n" if free is not None else "")


def switches(*rows):
    head = "SW  Role       Preconfig   Plugged-in   Switch Status    Code Version\n--- ---- ---- ----\n"
    return head + "".join(
        f"{unit}   Stack Mbr  M4350-24X4V M4350-24X4V  {status:<16} {version}\n"
        for unit, (status, version) in enumerate(rows, 1)
    )


REJECTED = "% Invalid input detected at '^' marker."


# ── Releases and image names ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "release", "model"),
    [
        (IMAGE, NEW, "M4350-24X4V"),
        ("M4300-v12.0.19.24.stk", "12.0.19.24", "M4300-52G"),
        ("M4250L-v13.0.7.6.stk", "13.0.7.6", "M4250-10G2F-PoE+"),
    ],
)
def test_release_from_the_image_name(name, release, model):
    assert SW.upgrade_image_version(name) == release
    assert SW.upgrade_image_problem(name, model) == ""
    assert image_file_driver(name).vendor == "netgear"


BAD_NAMES = [
    "",
    "M4350-v14.0.9.stk",
    "M4350.stk",
    f"{IMAGE}\n",
    f"{IMAGE};reload",
    f"{IMAGE} image1",
    f"../{IMAGE}",
    "M4350-v14.0.9.1000000000000000.stk",
]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_a_bad_image_name_reaches_no_command(name):
    assert SW.upgrade_image_problem(name)
    with pytest.raises(DriverInputError):
        SW.upgrade_pull_copy_command("tftp://192.0.2.20/", name, "image2")


@pytest.mark.parametrize(
    ("name", "model", "said"),
    [
        (IMAGE, "M4300-52G", "M4300 family"),
        (IMAGE, "M4500-32C", "not supported"),
        (IMAGE, "GSM7252PS", "not supported"),
        ("M4250L-v13.0.7.6.stk", "M4250-40G8F-PoE+", "not confirmed"),
        ("M4500-v7.0.4.30.stk", None, "not supported"),
    ],
)
def test_image_that_does_not_fit_the_model(name, model, said):
    assert said in SW.upgrade_image_problem(name, model)


def test_releases_compare_as_four_numbers():
    assert SW.upgrade_running_version(f"Machine Model.... M4350-24X4V\nSoftware Version........ {NEW}\n") == NEW
    assert SW.upgrade_running_version("Software Version........ 14.0.9\n") is None
    assert SW.upgrade_release_problem("14.0.9.2", NEW) == ""
    assert "does not downgrade" in SW.upgrade_release_problem(NEW, "14.0.9.2")
    assert "could not be read" in SW.upgrade_release_problem(None, NEW)
    assert not SW.upgrade_release_matches("14.0.9.1", NEW)


# ── Boot images and storage ──────────────────────────────────────────────────


def test_boot_vars_name_the_backup_slot():
    state = SW.parse_boot_vars(bootvar((OLD, NEW), (OLD, NEW)))
    assert SW.upgrade_backup_slot(state) == "image2"
    assert SW.upgrade_unit_slot_problem(state, "image2", NEW) == ""
    assert SW.upgrade_overwrite_refusal("image2", state) == ""
    assert "never overwritten" in SW.upgrade_overwrite_refusal("image1", state)
    mixed = SW.parse_boot_vars(bootvar((OLD, NEW), (OLD, "none")))
    assert "unit 2 has none" in SW.upgrade_unit_slot_problem(mixed, "image2", NEW)


def test_a_selected_but_not_running_image_leaves_no_backup_slot():
    # Stopped between "boot system" and "reload".
    state = SW.parse_boot_vars(bootvar((OLD, NEW), current="image1", following="image2"))
    assert SW.upgrade_backup_slot(state) == ""
    for slot in ("image1", "image2"):
        assert SW.upgrade_overwrite_refusal(slot, state)
    assert SW.upgrade_boot_problem("image2", state) == ""


@pytest.mark.parametrize(
    "output",
    [
        "",
        REJECTED,
        "image1 is active\nimage2 is backup\n",
        bootvar() + "    2    unreadable\n",
        bootvar() + f"    2    {OLD}    {NEW}    image2    image2\n",
    ],
)
def test_unread_or_disagreeing_boot_vars(output):
    assert SW.parse_boot_vars(output) == {}


def storage(listing, size=40 * MB, **kwargs):
    outputs = {"show bootvar": bootvar(), "dir": listing}
    return SW.upgrade_storage_problem(outputs, SW.upgrade_storage_needed(size), **kwargs)


def test_storage_check():
    assert storage(flash(free=20 * MB)) == ""  # 20 free + 30 replaced >= 44
    assert storage(flash()) == ""  # no free figure: the switch decides
    assert "Not enough free space" in storage(flash(free=0))  # a full flash
    assert "could not be read" in storage(REJECTED)
    assert "could not be read" in storage("something else")
    assert "could not be read" in storage(flash(free=99 * MB), members=2)


# ── Transfer ─────────────────────────────────────────────────────────────────


def test_pull_copy_command_and_prompt():
    command = SW.upgrade_pull_copy_command("tftp://192.0.2.20/images/", "M4300-v12.0.19.24.stk", "image2")
    assert command == "copy tftp://192.0.2.20/images/M4300-v12.0.19.24.stk image2"
    assert SW.upgrade_pull_copy_prompt("Are you sure you want to start? (y/n) ").answer == "y"
    odd = SW.upgrade_pull_copy_prompt("Remote password: overwrite? (y/n)")
    assert odd.answer == "" and "Unexpected question" in odd.reason
    assert SW.upgrade_pull_copy_prompt("Transferring...") is None
    assert SW.parse_pull_copy_problem("File transfer operation completed successfully.") == ""
    assert SW.parse_pull_copy_problem("File transfer failed.")


@pytest.mark.parametrize(
    "url", ["", "192.0.2.20", "scp://192.0.2.20/", "tftp://192.0.2.20/ image1", "tftp://192.0.2.20/\nreload"]
)
def test_a_bad_image_server_reaches_no_command(url):
    with pytest.raises(DriverInputError):
        SW.upgrade_pull_copy_command(url, IMAGE, "image2")


def test_scp_server_and_image_verify():
    assert SW.upgrade_transfer_method("M4350-24X4V") == "scp"
    assert SW.upgrade_transfer_method("M4300-52G") == "tftp"
    assert SW.parse_transfer_problem("!\nip scp server enable\n!") == ""
    assert "is off" in SW.parse_transfer_problem("!\nhostname lab-sw\n!")
    assert "could not be read" in SW.parse_transfer_problem("")
    assert SW.upgrade_scp_server_commands(enable=False) == ["configure", "no ip scp server enable", "exit"]
    assert SW.upgrade_image_verify_command("image2", "M4350-24X4V") == "image verify image2"
    with pytest.raises(DriverCapabilityError):
        SW.upgrade_image_verify_command("image2", "M4300-52G")
    assert SW.parse_image_verify_problem("Image verified successfully.") == ""
    for reply in ("", "done", "Verification was not successful", "Error: no signature"):
        assert SW.parse_image_verify_problem(reply)


# ── Activate, verify and rollback ────────────────────────────────────────────


def test_activate_and_rollback_commands():
    assert SW.upgrade_activate_commands("image2") == [
        "write memory confirm",
        "boot system image2",
        "update bootcode",
        "reload",
    ]
    assert SW.upgrade_rollback_steps("image1", router=False, stacked=False) == [
        "boot system image1",
        "update bootcode",
        "reload",
    ]
    assert SW.upgrade_commit_command() == ""
    assert not SW.upgrade_supports_commit_hold() and not SW.upgrade_supports_issu()
    with pytest.raises(DriverCapabilityError):
        SW.upgrade_activate_commands("image2", issu=True)
    for path in ("image3", "image2 ; reload", "backup", IMAGE):
        with pytest.raises(DriverInputError):
            SW.upgrade_activate_commands(path)


def test_only_the_expected_prompts_are_answered():
    confirm = "Are you sure you want to reload the stack? (y/n) "
    assert SW.upgrade_reload_reply(confirm) == "y"
    unsaved = "There are unsaved changes. Would you like to save them now? (y/n)"
    assert SW.upgrade_reload_reply(unsaved) is None
    assert SW.upgrade_activate_prompt(unsaved).answer == ""
    assert SW.parse_save_problem("Configuration Saved!") == ""
    assert SW.parse_save_problem("Are you sure you want to save? (y/n)")
    assert SW.parse_bootcode_problem("Boot code updated successfully.") == ""
    assert SW.parse_bootcode_problem("Error: update failed")
    assert SW.parse_bootcode_problem("Continue? (y/n)")


def test_stack_health_and_members():
    healthy = switches(("OK", NEW), ("OK", NEW))
    outputs = {"show bootvar": bootvar((NEW, OLD), (NEW, OLD)), "show switch": healthy}
    assert SW.upgrade_reload_blockers(outputs) == []
    assert SW.upgrade_members_problem(outputs, NEW, members=2) == ""
    for output, said in [
        (switches(("OK", NEW), ("Code Mismatch", OLD)), "unit 2 is Code Mismatch"),
        (switches(("OK", NEW), ("OK", OLD)), f"unit 2 runs {OLD}"),
        (switches(("OK", NEW)), "1 of 2 units"),
        (REJECTED, "could not be read"),
    ]:
        assert said in SW.upgrade_members_problem({**outputs, "show switch": output}, NEW, members=2)
    assert SW.upgrade_reload_blockers({"show switch": "garbage"})
    assert SW.upgrade_reload_blockers({"show switch": REJECTED}) == []  # no model given
    assert SW.upgrade_reload_blockers({"show switch": REJECTED}, model="M4250-10G2F-PoE+") == []
    for stackable in ("M4300-28G", "M4350-24X4V"):
        assert SW.upgrade_reload_blockers({"show switch": REJECTED}, model=stackable) == [
            "The stack members could not be read (show switch)"
        ]
    assert "stack" in SW.parse_upgrade_advisories({"dir": flash(free=1), "show switch": healthy})[0]


def test_show_commands_are_on_the_allow_list():
    used = [
        SW.show_version_command(),
        SW.upgrade_boot_vars_show_command(),
        *[c for c in SW.upgrade_storage_commands() + SW.upgrade_advisory_show_commands() if c.startswith("show")],
        *SW.upgrade_members_commands(),
    ]
    assert all(SW.show_commands.allows(command) for command in used)


def test_upgrade_tool_runs_every_step_but_commit_rollback_and_issu():
    assert upgrade_steps("netgear_prosafe") == {"prestage", "transfer", "activate", "verify"}
    assert upgrade_refusal("netgear_prosafe") == ""
