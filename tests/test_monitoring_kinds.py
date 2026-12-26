"""Tests for the standing "do not monitor this kind of device" choices
(``monitoring_kind_rules``, migration 0246). Invented data only.
"""

from __future__ import annotations

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import routes.database as db

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name

KINDS = "/api/monitoring-kind-rules"


async def _targets() -> set[int]:
    return {int(h["id"]) for h, _cred, _cfg in await monitoring._build_poll_targets()}


async def _add(group: int, name: str, address: str, device_type: str) -> int:
    return await db.add_host(group, name, address, device_type, address_confirmed=True)


async def test_a_host_added_later_is_no_target_until_the_choice_is_off(monkeypatch, api):  # noqa: F811
    monkeypatch.setattr(state, "SNMP_PROFILES", {})
    monkeypatch.setattr(state, "GROUP_SNMP_ASSIGNMENTS", {})
    group = await db.create_group("Branch")
    first = await _add(group, "br-ups-1", "192.0.2.41", "apc_ups")
    router = await _add(group, "br-rtr", "192.0.2.42", "cisco_ios")
    await db.create_monitoring_alert(first, None, "status", "reachability", "br-ups-1 is down")

    async with _CsrfClient(api) as client:
        saved = await client.post(KINDS, json={"device_type": "apc_ups"})
        assert saved.status_code == 200 and saved.json()["alerts_closed"] == 1
        rule_id = saved.json()["id"]

        later = await _add(group, "br-ups-2", "192.0.2.43", "apc_ups")
        # Its own mode does not bring it back while the choice is on.
        await db.set_hosts_monitoring_mode([later], "full")
        assert await _targets() == {router}
        (rule,) = (await client.get(KINDS)).json()["rules"]
        assert rule["match_count"] == 2 and rule["enabled"]
        assert await db.get_monitoring_alerts(acknowledged=False) == []

        off = await client.put(f"{KINDS}/{rule_id}/enabled", json={"enabled": False})
        assert off.status_code == 200
        assert await _targets() == {router, first, later}

        await client.put(f"{KINDS}/{rule_id}/enabled", json={"enabled": True})
        assert await _targets() == {router}
        assert (await client.delete(f"{KINDS}/{rule_id}")).status_code == 200
        assert await _targets() == {router, first, later}
        assert (await client.delete(f"{KINDS}/{rule_id}")).status_code == 404


async def test_the_count_before_saving_and_an_empty_kind_is_refused(api):  # noqa: F811
    group = await db.create_group("Branch")
    await _add(group, "br-ups-1", "192.0.2.41", "apc_ups")
    async with _CsrfClient(api) as client:
        preview = await client.post(f"{KINDS}/preview", json={"device_type": "apc_ups"})
        assert preview.json() == {"match_count": 1}
        assert (await client.post(KINDS, json={})).status_code == 400
        assert (await client.get(KINDS)).json()["rules"] == []
