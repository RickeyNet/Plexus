"""The ArubaOS-Switch driver's side of the upgrade tool.

All device output here is invented; the design
(docs/superpowers/specs/2026-12-21-upgrade-arubaos-switch-design.md) marks
the layouts and prompts that are not confirmed. No test reaches a switch.
"""

import threading

import paramiko
import pytest
from netcontrol.drivers import aruba
from netcontrol.drivers.base import (
    DriverCapabilityError,
    DriverInputError,
    ImageUploadError,
    get_driver,
    image_file_driver,
    upgrade_refusal,
    upgrade_steps,
)
from netcontrol.routes.upgrades import _runs_release

SW = get_driver("aruba_osswitch")
NAME = "WC_16_11_0002.swi"
OLD, NEW = "WC.16.10.0009", "WC.16.11.0002"
PATH = f"secondary:{NAME}"
SIZE = 31_000_000
VALID = "Signature is valid"
REJECTED = "Invalid input: signature"


def version(release=OLD, booted="Primary"):
    return (
        "Image stamp:    /ws/invented/build\n"
        "                Dec 21 2026 10:00:00\n"
        f"                {release}\n"
        "                100\n"
        f"Boot Image:     {booted}\n"
    )


def flash(primary=(SIZE, OLD), secondary=(SIZE, OLD), default="Primary"):
    def row(label, size, release):
        return f"{label:<16}: {size:<10} {'12/21/26 ' + release if release else ''}\n"

    out = "Image           Size (bytes) Date     Version\n-----           ------------ -------- -------------\n"
    out += row("Primary Image", *primary) + row("Secondary Image", *secondary)
    out += "Boot ROM Version: WC.16.01.0006\n"
    return out + (f"Default Boot    : {default}\n" if default else "")


def config_files(active="config", extra=""):
    return (
        "Configuration files:\n\n"
        " id | act pri sec | name\n"
        " ---+-------------+-----------------------\n"
        f"  1 |  *   *   *  | {active}\n"
        f"  2 |{extra:<13}| spare\n"
        "  3 |             |\n"
    )


# ── Releases and image names ─────────────────────────────────────────────────


@pytest.mark.parametrize("device_type", ["aruba_osswitch", "aruba_procurve", "hp_procurve"])
def test_every_device_type_takes_aos_switch_images(device_type):
    driver = get_driver(device_type)
    assert driver.image_platform == "aos-switch"
    assert driver.upgrade_image_version(NAME) == NEW
    # The campaign steps are not built, so the tool refuses the platform.
    assert upgrade_steps(device_type) == frozenset()
    assert "not available" in upgrade_refusal(device_type)


@pytest.mark.parametrize(
    ("name", "release"),
    [(NAME, NEW), ("KB_16_10_0001.swi", "KB.16.10.0001"), ("K_15_18_0013.swi", "K.15.18.0013")],
)
def test_release_from_the_image_name(name, release):
    assert SW.upgrade_image_version(name) == release
    assert SW.upgrade_image_problem(name) == ""
    assert image_file_driver(name).image_platform == "aos-switch"


@pytest.mark.parametrize(
    "name",
    [
        "",
        "WC_16_11_0002_copy.swi",
        "wc_16_11_0002.swi",
        "WC_16_11.swi",
        f"{NAME}\n",
        f"{NAME};reload",
        f"{NAME} primary",
        f"../{NAME}",
        "FL_10_13_1000.swi",
    ],
)
def test_a_bad_image_name_reaches_no_command(name):
    assert SW.upgrade_image_version(name) is None
    assert SW.upgrade_image_problem(name)
    for call in (SW.upgrade_activate_commands, SW.upgrade_boot_image_commands):
        with pytest.raises(DriverInputError):
            call(f"secondary:{name}")


@pytest.mark.parametrize("path", [NAME, f"flash:{NAME}", f"/os/primary:{NAME}", f"primary;x:{NAME}"])
def test_only_the_two_slots_take_an_image(path):
    with pytest.raises(DriverInputError):
        SW.upgrade_activate_commands(path)


def test_aos_cx_names_stay_with_aos_cx():
    assert image_file_driver("FL_10_13_1000.swi").image_platform == "aos-cx"


def test_show_version():
    assert SW.upgrade_running_version(version()) == OLD
    assert SW.upgrade_running_version(version("Q.11.57")) == "Q.11.57"
    assert SW.upgrade_running_version("Version : FL.10.13.1000") is None
    assert SW.upgrade_booted_slot(version()) == "primary"
    assert SW.upgrade_target_slot(version()) == "secondary"
    assert SW.upgrade_target_slot(version(booted="Secondary")) == "primary"
    assert SW.upgrade_booted_slot("") == SW.upgrade_target_slot("") == ""


def test_branch_and_downgrade_refusals():
    assert SW.upgrade_series_problem(NAME, version()) == ""
    assert "branch" in SW.upgrade_series_problem("KB_16_11_0002.swi", version())
    assert SW.upgrade_series_problem(NAME, "") == "The current release is unknown"
    assert SW.upgrade_release_problem(OLD, NEW) == ""
    assert SW.upgrade_release_problem(OLD, OLD) == ""
    assert "Downgrades" in SW.upgrade_release_problem(NEW, OLD)
    assert "branch" in SW.upgrade_release_problem(OLD, "KB.16.11.0002")
    assert SW.upgrade_release_problem(None, NEW)
    assert SW.upgrade_release_problem(OLD, None)
    assert SW.upgrade_release_problem(OLD, NEW, issu=True)
    assert SW.upgrade_release_matches(NEW, NEW)
    assert not SW.upgrade_release_matches(OLD, NEW)
    assert not SW.upgrade_release_matches(None, None)


def test_a_letter_suffix_is_still_the_release_of_the_image():
    target = SW.upgrade_image_version("K_15_18_0013.swi")
    running = SW.upgrade_running_version(version("K.15.18.0013m"))
    assert running == "K.15.18.0013m"
    for matches in (SW.upgrade_release_matches, lambda now, then: _runs_release(now, then, "aruba_osswitch")):
        assert matches(running, target)
        assert not matches("K.15.18.0014m", target)
        assert not matches("KB.15.18.0013m", target)


# ── Storage check ────────────────────────────────────────────────────────────


def test_storage_check_reads_both_slots():
    outputs = {"show version": version(), "show flash": flash(secondary=(0, ""))}
    assert SW.upgrade_storage_problem(outputs, SIZE) == ""
    assert "show flash" in SW.upgrade_storage_problem({**outputs, "show flash": ""}, SIZE)
    assert "show version" in SW.upgrade_storage_problem({**outputs, "show version": ""}, SIZE)


def state(booted="primary", **kwargs):
    return {**SW.parse_boot_vars(flash(**kwargs)), "booted": booted}


@pytest.mark.parametrize(("booted", "target"), [("primary", "secondary"), ("secondary", "primary")])
def test_copy_goes_to_the_slot_not_booted(booted, target):
    path = f"{target}:{NAME}"
    assert SW.upgrade_overwrite_refusal(path, state(booted, default=booted.title())) == ""
    assert "never overwritten" in SW.upgrade_overwrite_refusal(f"{booted}:{NAME}", state(booted))


def test_no_copy_onto_the_default_boot_slot():
    refusal = SW.upgrade_overwrite_refusal(PATH, state(secondary=(SIZE, "WC.16.08.0001"), default="Secondary"))
    assert "primary holds WC.16.10.0009" in refusal and "secondary holds WC.16.08.0001" in refusal
    assert "boot set-default flash primary" in refusal


def test_no_copy_when_default_boot_cannot_be_read():
    assert SW.parse_boot_vars(flash(default="")) == {}
    assert "could not be read" in SW.upgrade_overwrite_refusal(PATH, state(default=""))
    assert SW.upgrade_overwrite_refusal(PATH, None)


def test_advisories_name_what_a_copy_replaces():
    outputs = {"show version": version(), "show flash": flash(secondary=(SIZE, "WC.16.08.0001"))}
    assert SW.parse_upgrade_advisories(outputs) == ["Secondary holds WC.16.08.0001; a copy to it overwrites that"]
    outputs["verify signature flash secondary"] = REJECTED
    assert "not checked" in SW.parse_upgrade_advisories(outputs)[-1]


# ── Transfer and image check ─────────────────────────────────────────────────


def slot_problem(listing, verify=VALID, size=SIZE):
    return SW.upgrade_slot_problem(PATH, listing, verify, "", image_size=size)


def test_image_check():
    good = flash(secondary=(SIZE, NEW))
    assert slot_problem(good) == ""
    assert slot_problem(good, REJECTED) == ""  # a release without the command
    assert "signature" in slot_problem(good, "Signature is invalid")
    assert "signature" in slot_problem(good, "")
    assert "could not be compared" in slot_problem(good, size=0)
    assert SW.upgrade_slot_release(PATH, good) == NEW
    assert SW.upgrade_image_verify_command("secondary", "") == "verify signature flash secondary"
    with pytest.raises(DriverInputError):
        SW.upgrade_image_verify_command("secondary\nreload", "")


def test_a_full_flash_or_truncated_copy_fails_the_image_check():
    assert "not " + NEW in slot_problem(flash(secondary=(0, "")))
    assert "bytes" in slot_problem(flash(secondary=(SIZE - 4096, NEW)))


class FakeSftp:
    def __init__(self, client):
        self.client = client

    def put(self, local, remote, callback, confirm):
        if self.client.put_error:
            raise self.client.put_error
        self.client.sent.append(remote)
        callback(SIZE, SIZE)


class FakeHostKey:
    def get_name(self):
        return "ssh-ed25519"


class FakeSession:
    """The command session, down to the host key it saw."""

    host_key = FakeHostKey()

    @property
    def remote_conn(self):
        return self

    def get_transport(self):
        return self

    def get_remote_server_key(self):
        return self.host_key


class FakeClient:
    connect_error = sftp_error = put_error = None

    def __init__(self):
        self.sent, self.closed, self.pinned = [], False, paramiko.HostKeys()

    def get_host_keys(self):
        return self.pinned

    def connect(self, host, **kwargs):
        if self.connect_error:
            raise self.connect_error

    def open_sftp(self):
        if self.sftp_error:
            raise self.sftp_error
        return FakeSftp(self)

    def close(self):
        self.closed = True


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(aruba.paramiko, "SSHClient", lambda: fake)
    return fake


@pytest.fixture
def image(tmp_path):
    path = tmp_path / NAME
    path.write_bytes(b"invented")
    return str(path)


def upload(image, **kwargs):
    kwargs.setdefault("session", FakeSession())
    SW.upgrade_upload_image("192.0.2.20", "operator", "invented-secret", PATH, image, **kwargs)


def test_upload_into_the_slot(client, image):
    seen = []
    upload(image, progress=lambda *args: seen.append(args))
    assert client.sent == ["/os/secondary"] and client.closed
    assert client.pinned["192.0.2.20"]["ssh-ed25519"] is FakeSession.host_key
    assert seen[-1] == (NAME, SIZE, SIZE)


@pytest.mark.parametrize(
    ("attribute", "error", "text", "retry"),
    [
        ("connect_error", paramiko.AuthenticationException("denied invented-secret"), "sign-in", False),
        ("connect_error", OSError("timed out"), "reached", True),
        (
            "connect_error",
            paramiko.BadHostKeyException("192.0.2.20", paramiko.PKey(), paramiko.PKey()),
            "different SSH host",
            False,
        ),
        ("sftp_error", paramiko.SSHException("channel closed"), "ip ssh filetransfer", True),
        ("put_error", OSError("No space left on flash"), "No space left on flash", True),
    ],
)
def test_upload_failures(client, image, attribute, error, text, retry):
    setattr(client, attribute, error)
    with pytest.raises(ImageUploadError) as raised:
        upload(image)
    assert text in str(raised.value) and "invented-secret" not in str(raised.value)
    assert raised.value.retry is retry and client.closed


def test_upload_needs_the_session_host_key(client, image):
    with pytest.raises(ImageUploadError, match="no SSH host"):
        upload(image, session=None)
    assert client.sent == []


def test_a_cancelled_upload_writes_nothing(client, image):
    stop = threading.Event()
    stop.set()
    with pytest.raises(ImageUploadError, match="cancelled"):
        upload(image, stop=stop)
    assert client.sent == [] and client.closed


def test_upload_of_a_missing_file(client, tmp_path):
    with pytest.raises(ImageUploadError, match="not stored"):
        upload(str(tmp_path / "gone.swi"))


# ── Activate, commit and rollback ────────────────────────────────────────────


def test_activate_commands():
    assert SW.save_config_commands() == ["write memory"]
    assert SW.upgrade_keep_config_command(config_files()) == "copy config config config plexus-pre-upgrade"
    assert SW.upgrade_boot_image_commands(PATH).commands == ["boot set-default flash secondary"]
    assert SW.upgrade_activate_commands(PATH) == ["boot system flash secondary"]
    assert SW.upgrade_boot_problem(PATH, SW.parse_boot_vars(flash(default="Secondary"))) == ""
    assert SW.upgrade_boot_problem(PATH, SW.parse_boot_vars(flash()))
    assert SW.upgrade_boot_problem(PATH, {})
    with pytest.raises(DriverCapabilityError):
        SW.upgrade_activate_commands(PATH, issu=True)


@pytest.mark.parametrize(
    "output",
    [
        "",
        config_files("config;reload"),
        config_files("two words"),
        config_files(extra=" *"),
        config_files("plexus-pre-upgrade"),
    ],
)
def test_no_configuration_copy_without_one_usable_active_file(output):
    with pytest.raises(DriverInputError):
        SW.upgrade_keep_config_command(output)


@pytest.mark.parametrize(
    "output",
    [
        "Do you want to continue (y/n)? ",
        "Device will be rebooted, do you want to continue [y/n]? ",
        "This changes the default boot. Continue (y/n)?",
    ],
)
def test_the_go_ahead(output):
    assert SW.upgrade_activate_prompt(output).answer == "y"


@pytest.mark.parametrize(
    ("output", "answer"),
    [
        ("Erase the startup configuration (y/n)? ", "n"),
        ("Do you want to save current configuration [y/n/^C]? ", ""),
        ("Password: ", ""),
        ("Which image?", ""),
    ],
)
def test_an_unexpected_prompt_is_never_confirmed(output, answer):
    reply = SW.upgrade_activate_prompt(output)
    assert reply.answer == answer and reply.reason


def test_no_question_waiting_and_failures():
    assert SW.upgrade_activate_prompt("access-sw-01# ") is None
    assert SW.upgrade_activate_failure("Unable to copy: no free configuration slot")
    assert SW.upgrade_activate_failure("Invalid input: flash")
    assert SW.upgrade_activate_failure("access-sw-01# ") == ""


def test_nothing_to_commit():
    assert SW.upgrade_commit_command() == ""
    assert not SW.upgrade_supports_commit_hold()
    assert not SW.upgrade_supports_issu()
    assert not SW.upgrade_has_discrete_prestage()
    assert "no commit" in SW.upgrade_unsettled_advice(NEW, "none")


def test_default_boot_goes_back_to_the_booted_slot():
    previous = f"primary:{OLD}"
    commands = SW.upgrade_restore_boot_commands(previous, "secondary", router=False, stacked=False)
    assert commands == ["boot set-default flash primary"]
    assert SW.upgrade_boot_restored(SW.parse_boot_vars(flash()), previous, "secondary")
    assert not SW.upgrade_boot_restored({}, previous, "")


def test_rollback_steps_name_the_slot():
    steps = "\n".join(SW.upgrade_rollback_steps(f"primary:{OLD}", router=False, stacked=False))
    assert "boot set-default flash primary" in steps
    assert "boot system flash primary config plexus-pre-upgrade" in steps
    with pytest.raises(DriverInputError):
        SW.upgrade_rollback_steps("flash:x", router=False, stacked=False)


def test_every_upgrade_show_command_is_allowed():
    commands = {
        *SW.upgrade_storage_commands(),
        *SW.upgrade_advisory_show_commands(),
        *SW.upgrade_slot_show_commands(),
        SW.upgrade_boot_vars_show_command(),
        SW.upgrade_config_files_show_command(),
        SW.show_version_command(),
    }
    assert all(SW.show_commands.allows(command) for command in commands)
