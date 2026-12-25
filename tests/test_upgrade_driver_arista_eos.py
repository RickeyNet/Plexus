"""The Arista EOS driver's side of the upgrade tool, and the route that runs it.

All device output here is invented; the shapes the vendor pages do not show
are marked unconfirmed in the design
(docs/superpowers/specs/2026-12-21-upgrade-arista-eos-design.md).
"""

import hashlib

import pytest
from netcontrol.drivers.base import Driver, DriverCapabilityError, DriverInputError, get_driver
from netcontrol.routes import upgrades

from test_upgrades_activate_commit import _final_status, _final_verify_state, _patched  # noqa: F401

EOS = get_driver("arista_eos")
IMAGE = "EOS-4.32.4M.swi"
PATH = f"flash:{IMAGE}"
OLD = "EOS-4.31.2F.swi"
MB = 1024**2
BOOT_CONFIG = f"Software image: flash:/{OLD}\nConsole speed: (not set)\n"


def show_version(release="4.31.2F"):
    return f"Arista DCS-7050SX3-48YC8\nSoftware image version: {release}\nSerial number: ABC00000001\n"


def dir_flash(free, files=((OLD, 900),)):
    listing = "".join(f"       -rwx   {size}   Dec 21 10:00   {name}\n" for name, size in files)
    return f"Directory of flash:/\n\n{listing}\n3519041536 bytes total ({free} bytes free)\n"


# ── Releases and image names ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "release"),
    [
        (IMAGE, "4.32.4M"),
        ("EOS64-4.33.1F.swi", "4.33.1F"),
        ("EOS-2GB-4.32.4.1M.swi", "4.32.4.1M"),
        ("vEOS-lab-4.33.1F.swi", "4.33.1F"),
        ("vEOS64-lab-4.33.1f.SWI", "4.33.1F"),
    ],
)
def test_release_from_the_image_name(name, release):
    assert EOS.upgrade_image_version(name) == release
    assert EOS.upgrade_image_problem(name) == ""


BAD_NAMES = [
    "",
    "EOS.swi",
    "EOS-4.32.swi",
    "cat9k_iosxe.17.09.04a.SPA.bin",
    f"{IMAGE} now",
    f"{IMAGE}\nwrite erase",
    f"{IMAGE}\n",
    f"{IMAGE};reload",
    f"{IMAGE}|more",
    f"../{IMAGE}",
    f"-{IMAGE}",
]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_a_bad_image_name_reaches_no_command(name):
    assert EOS.upgrade_image_version(name) is None
    assert "could not be read" in EOS.upgrade_image_problem(name)
    for build in (
        EOS.upgrade_checksum_show_command,
        EOS.upgrade_boot_image_commands,
        EOS.upgrade_activate_commands,
    ):
        with pytest.raises(DriverInputError):
            build(f"flash:{name}")


@pytest.mark.parametrize("path", [IMAGE, f"file:/mnt/flash/{IMAGE}", f"flash:sub/{IMAGE}", f"usb1:{IMAGE}"])
def test_only_flash_paths_reach_a_command(path):
    with pytest.raises(DriverInputError):
        EOS.upgrade_activate_commands(path)


@pytest.mark.parametrize(
    ("output", "release"),
    [
        (show_version(), "4.31.2F"),
        (show_version("4.32.4M-40123456.4324M (engineering build)"), "4.32.4M"),
        (show_version("4.33.1.1F"), "4.33.1.1F"),
        (show_version("trunk"), None),
        ("% Invalid input", None),
        ("Cisco IOS XE Software, Version 17.09.04a\n", None),
        ("", None),
    ],
)
def test_running_release_from_show_version(output, release):
    assert EOS.upgrade_running_version(output) == release


def test_releases_match_only_whole():
    assert EOS.upgrade_release_matches("4.33.1f-123", "4.33.1F")
    for other in ("4.33.1.1F", "4.33.1M", "4.33.1", "", None):
        assert not EOS.upgrade_release_matches(other, "4.33.1F")


def test_release_step():
    assert EOS.upgrade_release_problem("4.32.4M", "4.31.2F") == ""  # a rollback campaign
    assert "running" in EOS.upgrade_release_problem(None, "4.32.4M")
    assert "target" in EOS.upgrade_release_problem("4.32.4M", None)


# ── Storage ──────────────────────────────────────────────────────────────────


def test_storage_figures():
    assert EOS.upgrade_storage_needed(1000) == 2000 + 240 * MB
    assert EOS.upgrade_storage_needed(1000, on_device=True) == 1000 + 240 * MB
    assert EOS.upgrade_storage_commands(dual_supervisor=True) == ["dir flash:"]


def test_a_full_flash_refuses_and_names_the_images():
    problem = EOS.upgrade_storage_problem({"dir flash:": dir_flash(1024)}, 500 * MB)
    assert "500 MB needed" in problem and "500 MB short" in problem and OLD in problem
    assert EOS.upgrade_storage_problem({"dir flash:": dir_flash(600 * MB)}, 500 * MB) == ""
    for unread in ({}, {"dir flash:": "% Error opening flash:"}):
        assert "could not be read" in EOS.upgrade_storage_problem(unread, 1)


def test_file_size_from_dir():
    listing = dir_flash(1, files=((IMAGE, 845215231),))
    assert EOS.parse_image_size(listing, IMAGE) == 845215231
    assert EOS.parse_image_size(listing, OLD) is None


# ── Checksum, boot-config, activate, rollback ────────────────────────────────


def test_checksum_command_and_reply():
    digest = "Ab" * 64
    assert EOS.upgrade_checksum_show_command(PATH) == f"verify /sha512 {PATH}"
    assert EOS.parse_checksum(f"verify /sha512 (flash:{IMAGE}) = {digest}\n") == digest.lower()
    for unread in ("", "% Error", "a" * 32, f"{digest} {'c' * 128}"):
        assert EOS.parse_checksum(unread) is None


def test_boot_config():
    state = EOS.parse_boot_vars(BOOT_CONFIG)
    assert state["entries"][0]["boot"] == f"flash:/{OLD}"
    assert EOS.upgrade_boot_problem(f"flash:{OLD}", state) == ""
    assert OLD in EOS.upgrade_boot_problem(PATH, state)
    assert EOS.parse_boot_vars("Software image: (not set)\n") == {}
    assert EOS.parse_boot_vars("% Invalid input") == {}
    assert "could not be read" in EOS.upgrade_boot_problem(PATH, {})
    assert "names this image" in EOS.upgrade_overwrite_refusal(f"flash:{OLD}", state)
    assert EOS.upgrade_overwrite_refusal(PATH, state) == ""
    assert "could not be read" in EOS.upgrade_overwrite_refusal(PATH, {})


def test_boot_and_reload_commands():
    assert EOS.upgrade_boot_image_commands(PATH) == ([f"boot system {PATH}"], True)
    assert EOS.upgrade_boot_image_commands(PATH, dual_supervisor=True) == ([f"install source {PATH}"], False)
    assert EOS.upgrade_reload_commands() == ["reload now"]
    assert EOS.upgrade_reload_commands(dual_supervisor=True) == ["reload all now"]
    assert EOS.upgrade_reload_command() == "reload now"
    with pytest.raises(DriverCapabilityError):
        EOS.upgrade_activate_commands(PATH, issu=True)


def test_an_unexpected_prompt_is_not_answered():
    assert EOS.upgrade_reload_reply("Proceed with reload? [confirm]") == "\n"
    for prompt in (
        "System configuration has been modified. Save? [yes/no/cancel/diff]:",
        "Do you want to continue? [y/N]",
        "Password:",
        "",
    ):
        assert EOS.upgrade_reload_reply(prompt) is None
    assert EOS.upgrade_activate_failure("Copying\n% Error: not a valid image\n") == "% Error: not a valid image"
    assert EOS.parse_save_problem("Copy completed successfully.") == ""
    assert EOS.parse_save_problem("% Error copying") == "% Error copying"


def test_no_commit_and_rollback_by_hand():
    assert EOS.upgrade_commit_command() == ""
    assert not EOS.upgrade_supports_commit_hold() and not EOS.upgrade_supports_issu()
    assert EOS.upgrade_rollback_steps(f"flash:/{OLD}", router=False, stacked=False) == [
        "configure",
        f"boot system flash:{OLD}",
        "end",
        "copy running-config startup-config",
        "reload",
    ]
    assert EOS.upgrade_rollback_steps(PATH, router=False, stacked=True) == [
        f"install source {PATH}",
        "copy running-config startup-config",
        "reload all",
    ]


def test_what_eos_leaves_out():
    for method in ("upgrade_install_add_command", "upgrade_module_show_command", "upgrade_transfer_show_command"):
        assert getattr(type(EOS), method) is getattr(Driver, method)


def test_show_commands_sent_are_on_the_allow_list():
    for command in (EOS.show_version_command(), EOS.upgrade_boot_vars_show_command()):
        assert EOS.show_commands.allows(command)


# ── The upgrade route ────────────────────────────────────────────────────────


class _Switch:
    """An invented EOS switch: ``releases`` answers each ``show version`` in turn."""

    def __init__(self, releases=("4.31.2F",), *, checksum="", listing="", boot_config=BOOT_CONFIG, save=""):
        self.releases = list(releases)
        self.replies = {
            f"verify /sha512 {PATH}": f"verify /sha512 (flash:{IMAGE}) = {checksum}\n",
            "dir flash:": listing,
            "show boot-config": boot_config,
            "copy running-config startup-config": save or "Copy completed successfully.\n",
        }
        self.commands: list[str] = []

    def send_command(self, command, **_):
        self.commands.append(command)
        if command == "show version":
            return show_version(self.releases.pop(0) if len(self.releases) > 1 else self.releases[0])
        return self.replies.get(command, "")

    def disconnect(self):
        pass


@pytest.fixture
def server_image(tmp_path):
    image = tmp_path / IMAGE
    image.write_bytes(b"invented image")
    return image


@pytest.fixture
def eos_route(monkeypatch, _patched, server_image):  # noqa: F811
    async def resolve(_dev):
        return "arista_eos"

    monkeypatch.setattr(upgrades, "_resolve_device_type", resolve)
    monkeypatch.setattr(upgrades, "_local_image_path", lambda _name: str(server_image))
    return _patched


async def _activate(route, switch):
    route["holder"]["conn"] = switch
    dev = {"id": 42, "ip_address": "192.0.2.10", "target_image": IMAGE}
    await upgrades._device_activate(campaign_id=1, dev=dev, credentials={}, image_map={}, options={})


def _sha512(path):
    return hashlib.sha512(path.read_bytes()).hexdigest()


@pytest.mark.asyncio
async def test_activate_checks_sha512_saves_then_reloads(eos_route, server_image):
    switch = _Switch(("4.31.2F", "4.32.4M"), checksum=_sha512(server_image))
    await _activate(eos_route, switch)
    sent = [c for c in switch.commands if c.startswith(("verify", "copy", "install", "reload"))]
    assert sent == [
        f"verify /sha512 {PATH}",
        "copy running-config startup-config",
        f"install source {PATH}",
        "reload now",
    ]
    assert _final_verify_state(eos_route["db"])[0] == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("switch", "reason"),
    [
        (_Switch(checksum="0" * 128), "SHA-512 mismatch"),
        (_Switch(checksum="not shown"), "could not be read"),
    ],
)
async def test_activate_stops_on_a_bad_checksum(eos_route, switch, reason):
    await _activate(eos_route, switch)
    assert not [c for c in switch.commands if c.startswith(("install", "reload"))]
    assert reason in _final_verify_state(eos_route["db"])[1]


@pytest.mark.asyncio
async def test_activate_stops_when_the_save_fails(eos_route, server_image):
    switch = _Switch(checksum=_sha512(server_image), save="% Error copying")
    await _activate(eos_route, switch)
    assert not [c for c in switch.commands if c.startswith(("install", "reload"))]
    assert _final_status(eos_route["db"], "activate_status") == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("free", "files", "ready", "room"),
    [
        # Not on flash: two copies and the diagnostics.
        (2 * 100 * MB + 240 * MB, (), False, True),
        (2 * 100 * MB + 240 * MB - 1, (), False, False),
        # A good copy is there: one more and the diagnostics.
        (340 * MB, ((IMAGE, 100 * MB),), True, True),
        # A cut-off copy is replaced, so its room counts as free.
        (400 * MB, ((IMAGE, 40 * MB),), False, True),
        (1024, (), False, False),
    ],
)
async def test_transfer_storage_gate(free, files, ready, room):
    switch = _Switch(listing=dir_flash(free, files))
    problem = await upgrades._storage_gate(switch, "arista_eos", None, IMAGE, 100 * MB, image_ready=ready)
    assert (problem == "") is room, problem
    assert switch.commands == ["dir flash:"]
