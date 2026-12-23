"""What each device type can do in an upgrade campaign, read from its driver."""

import pytest
from netcontrol.drivers.base import (
    image_fits_device,
    upgrade_image_platform,
    upgrade_refusal,
    upgrade_steps,
)
from netcontrol.routes import upgrades

EVERY_STEP = {"prestage", "transfer", "activate", "verify", "commit", "rollback", "issu"}


def test_driver_with_every_step():
    assert upgrade_steps("cisco_xe") == EVERY_STEP
    assert upgrade_refusal("cisco_xe") == ""
    assert upgrade_image_platform("cisco_xe") == "iosxe"


@pytest.mark.parametrize("device_type", ["fortinet", "no_such_type", "", None])
def test_driver_with_no_upgrade_methods(device_type):
    assert upgrade_steps(device_type) == frozenset()
    assert "does not implement upgrade_activate_commands()" in upgrade_refusal(device_type)


def test_apc_ups_has_no_commit_rollback_or_issu():
    assert upgrade_steps("apc_ups") == {"prestage", "transfer", "activate", "verify"}
    assert upgrade_image_platform("apc_ups") == "apc_ups"


def test_platform_that_commits_during_activate_has_no_commit_step():
    assert upgrade_steps("cisco_nxos") == {"prestage", "transfer", "activate", "verify", "issu", "epld"}


def test_classic_ios_inventory_entry_is_treated_as_the_platform_it_may_report():
    assert upgrade_steps("cisco_ios") == EVERY_STEP


def test_images_go_only_to_devices_of_their_platform():
    assert image_fits_device("iosxe", "cisco_xe")
    assert image_fits_device("", "cisco_xe")
    assert not image_fits_device("apc_ups", "cisco_xe")
    assert image_fits_device("apc_ups", "apc_ups")
    assert not image_fits_device("iosxe", "apc_ups")
    assert image_fits_device("nxos", "cisco_nxos") and image_fits_device("nxos", "cisco_nxos_ssh")
    assert not image_fits_device("iosxe", "cisco_nxos")
    assert not image_fits_device("nxos", "cisco_xe")


def test_campaign_image_map_drops_images_for_another_platform():
    platforms = {"switch.bin": "iosxe", "ups.enc": "apc_ups"}
    image_map = {"93": "ups.enc", "9": "switch.bin", "C92": "gone.bin"}
    assert upgrades._images_for_device(image_map, platforms, "cisco_xe") == [("C92", "gone.bin"), ("9", "switch.bin")]


@pytest.mark.asyncio
async def test_device_types_endpoint_lists_support():
    listing = await upgrades.list_upgrade_device_types()
    assert listing["default_device_type"] == "cisco_xe"
    assert set(listing["device_types"]["cisco_xe"]["steps"]) == EVERY_STEP
    assert listing["device_types"]["fortinet"]["steps"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prestage", "transfer", "activate", "verify"])
async def test_phase_refuses_an_unsupported_device_before_signing_in(monkeypatch, phase):
    failed: list[str] = []

    async def images():
        return []

    async def get_device(_device_id):
        return None

    async def device_type(_dev):
        return "fortinet"

    async def quiet(*_args, **_kwargs):
        return None

    async def no_devices(_campaign_id):
        return []

    async def fail(_campaign_id, _device_id, _ip, message, **_kwargs):
        failed.append(message)

    async def never(*_args, **_kwargs):
        raise AssertionError("signed in to an unsupported device")

    monkeypatch.setattr(upgrades.db, "get_all_upgrade_images", images)
    monkeypatch.setattr(upgrades.db, "get_upgrade_device", get_device)
    monkeypatch.setattr(upgrades.db, "get_upgrade_devices", no_devices)
    monkeypatch.setattr(upgrades.db, "update_upgrade_campaign", quiet)
    monkeypatch.setattr(upgrades, "_resolve_device_type", device_type)
    monkeypatch.setattr(upgrades, "_emit", quiet)
    monkeypatch.setattr(upgrades, "_fail_upgrade_device", fail)
    monkeypatch.setattr(upgrades, "_connect_device", never)

    device = {"id": 1, "ip_address": "192.0.2.10"}
    await upgrades._run_phase(1, phase, [device], {}, [], {})

    assert failed == [upgrade_refusal("fortinet")]
