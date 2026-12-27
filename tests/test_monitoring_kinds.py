"""Tests for the standing "do not monitor this kind of device" choices
(``monitoring_kind_rules``, migration 0247). Invented data only.
"""

from __future__ import annotations

from functools import partial

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import routes.database as db

from test_meraki_topology import api  # noqa: F401 - the fixture is used by name

KINDS = "/api/monitoring-kind-rules"


async def _targets() -> set[int]:
    return {int(h["id"]) for h, _cred, _cfg in await monitoring._build_poll_targets()}


def _add(api, group: int, name: str, address: str, device_type: str) -> int:  # noqa: F811
    # Database calls run on the app's event loop, which owns the connection pool.
    return api._c.portal.call(partial(db.add_host, group, name, address, device_type, address_confirmed=True))


def test_a_host_added_later_is_no_target_until_the_choice_is_off(monkeypatch, api):  # noqa: F811
    monkeypatch.setattr(state, "SNMP_PROFILES", {})
    monkeypatch.setattr(state, "GROUP_SNMP_ASSIGNMENTS", {})
    run = api._c.portal.call
    group = run(db.create_group, "Branch")
    first = _add(api, group, "br-ups-1", "192.0.2.41", "apc_ups")
    router = _add(api, group, "br-rtr", "192.0.2.42", "cisco_ios")
    run(db.create_monitoring_alert, first, None, "status", "reachability", "br-ups-1 is down")

    saved = api.post(KINDS, json={"device_type": "apc_ups"})
    assert saved.status_code == 200 and saved.json()["alerts_closed"] == 1
    rule_id = saved.json()["id"]

    later = _add(api, group, "br-ups-2", "192.0.2.43", "apc_ups")
    # The app starts with demo devices: compare only the ones added here.
    mine = {first, router, later}
    # Its own mode does not bring it back while the choice is on.
    run(db.set_hosts_monitoring_mode, [later], "full")
    assert run(_targets) & mine == {router}
    (rule,) = api.get(KINDS).json()["rules"]
    assert rule["match_count"] == 2 and rule["enabled"]
    assert run(partial(db.get_monitoring_alerts, host_id=first, acknowledged=False)) == []

    off = api.put(f"{KINDS}/{rule_id}/enabled", json={"enabled": False})
    assert off.status_code == 200
    assert run(_targets) & mine == mine

    api.put(f"{KINDS}/{rule_id}/enabled", json={"enabled": True})
    assert run(_targets) & mine == {router}
    assert api.delete(f"{KINDS}/{rule_id}").status_code == 200
    assert run(_targets) & mine == mine
    assert api.delete(f"{KINDS}/{rule_id}").status_code == 404


def test_the_count_before_saving_and_an_empty_kind_is_refused(api):  # noqa: F811
    group = api._c.portal.call(db.create_group, "Branch")
    _add(api, group, "br-ups-1", "192.0.2.41", "apc_ups")
    preview = api.post(f"{KINDS}/preview", json={"device_type": "apc_ups"})
    assert preview.json() == {"match_count": 1}
    assert api.post(KINDS, json={}).status_code == 400
    assert api.get(KINDS).json()["rules"] == []
