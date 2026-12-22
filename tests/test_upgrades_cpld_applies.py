"""``cpld_applies`` in the campaign answer matches what Firmware (CPLD) would skip."""

from __future__ import annotations

import pytest
from netcontrol.routes import upgrades

_HOSTS = {1: "cisco_xe", 2: "cisco_xe", 3: "apc_ups"}
_MODELS = {1: "C9407R", 2: "C9300-48P", 3: "SMT1500"}


@pytest.mark.asyncio
async def test_campaign_devices_flag_cpld_applies(monkeypatch) -> None:
    devices = [{"id": i, "host_id": i, "model": _MODELS[i]} for i in _HOSTS]

    async def _require(request, campaign_id, write=False):
        return {"id": campaign_id}

    async def _repair(c):
        return c

    async def _noop(*a, **k):
        return None

    async def _devs(campaign_id):
        return devices

    async def _ops(campaign_id):
        return []

    reads = []

    async def _hosts(host_ids):
        reads.append(list(host_ids))
        return [{"id": i, "device_type": _HOSTS[i]} for i in host_ids]

    async def _no_single(host_id):
        raise AssertionError("one read per device")

    monkeypatch.setattr(upgrades, "_require_campaign", _require)
    monkeypatch.setattr(upgrades, "_repair_stale_running_campaign", _repair)
    monkeypatch.setattr(upgrades, "_flag_can_manage", _noop)
    monkeypatch.setattr(upgrades.db, "get_upgrade_devices", _devs)
    monkeypatch.setattr(upgrades.db, "get_upgrade_operations", _ops)
    monkeypatch.setattr(upgrades.db, "get_hosts_by_ids", _hosts)
    monkeypatch.setattr(upgrades.db, "get_host", _no_single)

    answer = (
        await upgrades.get_campaign.__wrapped__(7, None)
        if hasattr(upgrades.get_campaign, "__wrapped__")
        else await upgrades.get_campaign(7, None)
    )
    assert [d["cpld_applies"] for d in answer["devices"]] == [True, False, False]
    assert reads == [[1, 2, 3]]  # a single batched read


def test_helper_fallbacks() -> None:
    assert upgrades._cpld_applies("cisco_xe") is True  # no stored model: driver capability
    assert upgrades._cpld_applies("cisco_ios", "C9410R") is True
    assert upgrades._cpld_applies("cisco_ios", "C9200L-24P") is False
    assert upgrades._cpld_applies("apc_ups", "C9407R") is False
    assert upgrades._cpld_applies("cisco_ios") is None  # model not read yet: unknown
