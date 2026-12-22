"""Alerts for an address two devices answer on
(``netcontrol/ipam_conflict_alerts.py``): raised after two passes, not
repeated, resolved and suppressed.

Every name, address and MAC here is invented test data.
"""

from __future__ import annotations

import asyncio

import netcontrol.ipam_conflict_alerts as conflicts
import netcontrol.ipam_snapshots as snapshots
import netcontrol.routes.ipam as ipam_routes
import pytest
import routes.database as db_module
from netcontrol.routes import notification_channels, state

from mcp_helpers import admin_client

SUBNET = "192.0.2.0/24"
ADDRESS = "192.0.2.50"
MAC_A = "00:11:22:33:44:01"
MAC_B = "00:11:22:33:44:02"


@pytest.fixture
def lan(monkeypatch) -> dict:
    """A gateway and a second switch in ``SUBNET`` that hold ``ADDRESS``
    with different MAC addresses."""
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-conflict")
    monkeypatch.setattr(state, "IPAM_SNAPSHOT_CONFIG", dict(state.IPAM_SNAPSHOT_DEFAULTS))

    async def _channels(event: dict) -> None:
        return None

    monkeypatch.setattr(notification_channels, "on_alert_created", _channels)

    async def _prepare() -> list[int]:
        await db_module.init_db()
        group_id = await db_module.create_group("conflict-core")
        hosts = []
        for number, name in enumerate(("gw-conflict-01", "sw-conflict-02"), start=1):
            host_id = await db_module.add_host(group_id, name, f"203.0.113.{number}")
            assert await db_module.replace_host_bindings(
                host_id,
                [
                    {
                        "interface": "Vlan10",
                        "interface_key": "vlan10",
                        "address": f"192.0.2.{number}",
                        "prefix_length": 24,
                        "network": SUBNET,
                        "vrf_name": "",
                        "role": "primary",
                        "protocol": "ipv4",
                        "svi_vid": 10,
                    }
                ],
                {},
            )
            hosts.append(host_id)
        return hosts

    return {"hosts": asyncio.run(_prepare())}


def _learn(lan: dict, second_mac: str = MAC_B) -> None:
    """A new ARP reading: the two switches also agree on each other's
    address, so they are on one network."""

    async def _write() -> None:
        for host_id, mac in zip(lan["hosts"], (MAC_A, second_mac), strict=True):
            await db_module.upsert_arp_entries_batch(
                host_id,
                [
                    {"ip_address": ADDRESS, "mac_address": mac, "interface_name": "Vlan10", "vrf": ""},
                    {
                        "ip_address": "192.0.2.9",
                        "mac_address": "00:11:22:33:44:09",
                        "interface_name": "Vlan10",
                        "vrf": "",
                    },
                ],
            )

    asyncio.run(_write())


def _pass() -> dict[str, int]:
    return asyncio.run(conflicts.evaluate_conflict_alerts())


def _alerts() -> list[dict]:
    async def _read() -> list[dict]:
        db = await db_module.get_db()
        try:
            cursor = await db.execute(
                """SELECT host_id, severity, message, dedup_key, occurrence_count, acknowledged
                   FROM monitoring_alerts WHERE metric = ? ORDER BY id""",
                (conflicts.METRIC,),
            )
            return [dict(r) for r in await cursor.fetchall()]
        finally:
            await db.close()

    return asyncio.run(_read())


def _open() -> list[dict]:
    return [a for a in _alerts() if not a["acknowledged"]]


def test_a_conflict_alerts_after_two_passes_once_and_resolves(lan):
    _learn(lan)
    assert _pass()["raised"] == 0
    assert _alerts() == []
    # The passes are kept in the database, so a restart counts on from here.
    assert _pass()["raised"] == 1
    (alert,) = _open()
    assert alert["host_id"] == lan["hosts"][0]
    assert alert["severity"] == "warning"
    assert ADDRESS in alert["message"] and "00:11" not in alert["message"] + alert["dedup_key"]

    # A later reading with another MAC is the same conflict: no second alert.
    _learn(lan, "00:11:22:33:44:03")
    assert _pass()["raised"] == 0
    assert [a["occurrence_count"] for a in _alerts()] == [1]

    _learn(lan, MAC_A)
    assert _pass()["resolved"] == 1
    assert _open() == []

    # Back again: two passes, then a new alert.
    _learn(lan)
    assert _pass()["raised"] == 0
    assert _pass()["raised"] == 1
    assert len(_open()) == 1  # within the cooldown the earlier alert reopens


def test_a_conflict_gone_after_one_pass_never_alerts(lan):
    _learn(lan)
    _pass()
    _learn(lan, MAC_A)
    _pass()
    _learn(lan)
    assert _pass()["raised"] == 0
    assert _alerts() == []


def test_a_stop_after_the_alert_went_out_does_not_raise_it_twice(lan, monkeypatch):
    _learn(lan)
    _pass()
    store = conflicts._store
    writes: list[int] = []

    async def _stops(entries: list[dict]) -> None:
        writes.append(1)
        if len(writes) == 2:
            raise RuntimeError("stopped")
        await store(entries)

    monkeypatch.setattr(conflicts, "_store", _stops)
    with pytest.raises(RuntimeError):
        _pass()
    monkeypatch.setattr(conflicts, "_store", store)
    _pass()
    assert [a["occurrence_count"] for a in _open()] == [2]  # counted on, one alert


def test_deleting_the_alert_device_raises_the_alert_on_another(lan):
    async def _third() -> int:
        group_id = (await db_module.get_host(lan["hosts"][0]))["group_id"]
        host_id = await db_module.add_host(group_id, "sw-conflict-03", "203.0.113.3")
        binding = {
            "interface": "Vlan10",
            "interface_key": "vlan10",
            "address": "192.0.2.3",
            "prefix_length": 24,
            "network": SUBNET,
            "vrf_name": "",
            "role": "primary",
            "protocol": "ipv4",
            "svi_vid": 10,
        }
        assert await db_module.replace_host_bindings(host_id, [binding], {})
        return host_id

    async def _learn_third(host_id: int) -> None:
        entries = [
            {"ip_address": ADDRESS, "mac_address": MAC_A, "interface_name": "Vlan10", "vrf": ""},
            {"ip_address": "192.0.2.9", "mac_address": "00:11:22:33:44:09", "interface_name": "Vlan10", "vrf": ""},
        ]
        await db_module.upsert_arp_entries_batch(host_id, entries)

    third = asyncio.run(_third())
    _learn(lan)
    asyncio.run(_learn_third(third))
    _pass()
    assert _pass()["raised"] == 1
    assert [a["host_id"] for a in _open()] == [lan["hosts"][0]]
    # While the alert is there, a pass raises nothing.
    assert _pass()["raised"] == 0
    assert [a["occurrence_count"] for a in _alerts()] == [1]

    asyncio.run(db_module.remove_host(lan["hosts"][0]))
    assert _alerts() == []
    # The other two devices still see the conflict: alerted again at once.
    assert _pass() == {"conflicts": 1, "raised": 1, "resolved": 0, "suppressed": 0}
    (alert,) = _open()
    assert alert["host_id"] in (lan["hosts"][1], third)
    assert _pass()["raised"] == 0
    assert [a["occurrence_count"] for a in _alerts()] == [1]


def test_an_acknowledged_alert_is_not_raised_again(lan):
    _learn(lan)
    _pass()
    _pass()

    async def _acknowledge() -> None:
        db = await db_module.get_db()
        try:
            await db.execute(
                "UPDATE monitoring_alerts SET acknowledged = 1, acknowledged_by = 'operator',"
                " acknowledged_at = datetime('now') WHERE metric = ?",
                (conflicts.METRIC,),
            )
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_acknowledge())
    assert _pass()["raised"] == 0
    assert [(a["acknowledged"], a["occurrence_count"]) for a in _alerts()] == [(1, 1)]


def test_alerts_that_cannot_be_read_leave_the_conflict_raised(lan, monkeypatch):
    _learn(lan)
    _pass()
    _pass()

    async def _fails(*args, **kwargs) -> list[str]:
        raise RuntimeError("no database")

    monkeypatch.setattr(db_module, "list_open_monitoring_alert_keys", _fails)
    assert _pass()["raised"] == 0
    assert [a["occurrence_count"] for a in _alerts()] == [1]


def test_a_suppression_holds_the_alert_until_it_ends(lan):
    async def _suppress() -> int:
        return await db_module.create_alert_suppression(
            name="quiet",
            host_id=lan["hosts"][0],
            metric=conflicts.METRIC,
            ends_at="2999-01-01 00:00:00",
        )

    suppression_id = asyncio.run(_suppress())
    _learn(lan)
    _pass()
    assert _pass()["suppressed"] == 1
    assert _alerts() == []
    asyncio.run(db_module.delete_alert_suppression(suppression_id))
    assert _pass()["raised"] == 1


def test_the_scheduled_pass_judges_conflicts(lan, monkeypatch):
    async def _snapshot() -> dict[str, int]:
        return {"snapshots": 0, "raised": 0, "escalated": 0, "resolved": 0, "suppressed": 0}

    async def _claim(name: str, gap: int) -> bool:
        return True

    monkeypatch.setattr(snapshots, "run_snapshot_pass", _snapshot)
    monkeypatch.setattr(db_module, "claim_scheduled_run", _claim)
    _learn(lan)
    asyncio.run(snapshots.scheduled_pass())
    asyncio.run(snapshots.scheduled_pass())
    assert len(_open()) == 1


def test_turning_the_snapshots_off_resolves_the_alerts(lan, monkeypatch, request):
    monkeypatch.setattr(ipam_routes, "wake_ipam_snapshots", lambda: None)
    admin = admin_client(monkeypatch, request)
    _learn(lan)
    _pass()
    _pass()
    # The fill alert switch is for fill alerts only.
    assert admin.put("/api/ipam/snapshot-config", json={"alerts_enabled": False}).status_code == 200
    assert len(_open()) == 1
    assert admin.put("/api/ipam/snapshot-config", json={"enabled": False}).status_code == 200
    assert _open() == []
    assert asyncio.run(db_module.get_auth_setting(conflicts.STATE_KEY)) == {"conflicts": []}


def test_a_range_in_conflict_at_two_sites_is_two_conflicts():
    def entry(hosts: list[int], macs: list[str]) -> dict:
        return {"address": ADDRESS, "vrf_name": "", "subnet": SUBNET, "hosts": hosts, "macs": macs}

    first, second = entry([1, 2], [MAC_A, MAC_B]), entry([3, 4], [MAC_A, MAC_B])
    assert conflicts._match([second, first], [first, second]) == {0: 1, 1: 0}
    taken: set[str] = set()
    for site in (first, second):
        taken.add(conflicts._new_key(site, taken))
    assert len(taken) == 2
