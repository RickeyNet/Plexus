"""The likely outage cause on a Meraki availability alert: kept with the
alert, part of its notice, and never at the alert's expense."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import netcontrol.alert_outage_cause as outage
import netcontrol.routes.topology_availability as tracking
import netcontrol.wan_facts as wan_facts
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki.normalize import build_snapshot
from netcontrol.routes.notification_channels import notice_lines, outage_cause_of
from routes.db import monitoring as db_monitoring

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
HOST_ID = 9411
SERIAL = "Q2XX-0001"
SPARE = "Q2XX-0002"
SWITCH = "Q2SW-0001"


def _snapshot(wan2: str = "active", host_id: int | None = HOST_ID, *, status: str = "online", spare: str = "") -> dict:
    """One site with two WANs, ``wan2`` in the given Meraki status, its
    appliance in ``status``, a switch, and with ``spare`` a second appliance
    in that status."""
    serials = [(SERIAL, "appliance"), (SWITCH, "switch")] + ([(SPARE, "appliance")] if spare else [])
    snapshot = build_snapshot(
        {
            "organization": {"id": "1", "name": "Example"},
            "networks": [{"id": "N_1", "name": "Branch"}],
            "devices": [{"serial": s, "name": s, "networkId": "N_1", "productType": kind} for s, kind in serials],
            "org": {
                "uplink_statuses": [
                    {
                        "serial": SERIAL,
                        "networkId": "N_1",
                        "uplinks": [
                            {"interface": "wan1", "status": "active", "publicIp": "198.51.100.10"},
                            {"interface": "wan2", "status": wan2, "publicIp": "203.0.113.10"},
                        ],
                    }
                ]
            },
        }
    )
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    nodes[f"d:{SERIAL}"]["status"] = status
    nodes[f"d:{SWITCH}"]["status"] = status
    if spare:
        nodes[f"d:{SPARE}"]["status"] = spare
    if host_id:
        nodes[f"d:{SERIAL}"]["inventory"] = {"host_id": host_id}
    return snapshot


@pytest.fixture
def notices(monkeypatch):
    """The notices of new alerts, with and without an inventory host."""
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


async def _add_host() -> None:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (941, 'Edge')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            f"VALUES ({HOST_ID}, 941, 'branch-mx.example.com', '192.0.2.41', 'meraki')"
        )
        await db.commit()
    finally:
        await db.close()


async def _go_from(before: dict, after: dict) -> None:
    await tracking.record_snapshot_states("meraki", 41, before, now=T0)
    await tracking.record_snapshot_states("meraki", 41, after, now=T1)


async def _darken() -> None:
    """The appliance, matched to an inventory host, stops reporting."""
    await _add_host()
    await _go_from(_snapshot(), _snapshot(status="offline"))


async def _appliance_alert() -> dict:
    alerts = await db_module.get_monitoring_alerts(host_id=HOST_ID)
    (alert,) = [a for a in alerts if a["metric"] == "topology device"]
    return alert


def _notice(notices: list[dict], metric: str) -> dict:
    (notice,) = [n for n in notices if n["metric"] == metric and SWITCH not in n["dedup_key"]]
    return notice


async def test_appliance_alert_keeps_the_cause_and_its_notice_carries_it(notices):
    await _darken()
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "unknown" and stored["confidence"] == "low" and stored["evidence"]
    notice = _notice(notices, "topology device")
    assert notice["outage_cause"] == stored
    assert "Likely cause: Unknown" in "\n".join(notice_lines(notice))


async def test_an_open_meraki_alert_takes_the_cause_when_the_collection_shows_the_device_down(notices):
    """Meraki's own device-down alert came first: no second alert or notice."""
    await _add_host()
    await tracking.record_snapshot_states("meraki", 41, _snapshot(), now=T0)
    await db_module.apply_meraki_alert_events(
        [
            {
                "key": "meraki:41:device_down:example",
                "status": "open",
                "source": "poll",
                "org_ref": 41,
                "condition": "device_down",
                "severity": "critical",
                "device_serial": SERIAL,
            }
        ]
    )
    await db_module.set_meraki_alert_raised("meraki:41:device_down:example", "critical", "monitoring", HOST_ID)
    await db_module.create_monitoring_alert(
        host_id=HOST_ID,
        poll_id=None,
        alert_type="meraki_alert",
        metric="meraki connectivity",
        message="Appliance went offline",
        severity="critical",
        dedup_key="meraki_alert:meraki:41:device_down:example",
    )
    sent = len(notices)

    await tracking.record_snapshot_states("meraki", 41, _snapshot(status="offline"), now=T1)

    (alert,) = [a for a in await db_module.get_monitoring_alerts(host_id=HOST_ID)]
    assert alert["metric"] == "meraki connectivity" and alert["occurrence_count"] == 1
    stored = json.loads(alert["outage_cause"])
    assert stored["cause"] == "unknown" and stored["confidence"] == "low" and stored["evidence"]
    assert [n for n in notices[sent:] if n["metric"] == "topology device" and SERIAL in n["dedup_key"]] == []


async def test_uplink_notice_carries_the_cause(notices):
    await _go_from(_snapshot(), _snapshot("failed"))
    notice = _notice(notices, "topology uplink")
    assert notice["outage_cause"]["cause"] == "isp_link_down"
    assert "Likely cause: ISP link down" in "\n".join(notice_lines(notice))


@pytest.mark.parametrize(
    ("serial", "spare", "expected"),
    [(SERIAL, "", True), (SERIAL, "offline", True), (SERIAL, "online", False), (SWITCH, "", False)],
)
async def test_which_device_alerts_get_the_cause_of_the_site(serial, spare, expected):
    """Not a switch, and not an appliance whose standby partner still works."""
    down = {"provider": "meraki", "org_ref": 41, "entity_type": "device", "entity_id": f"d:{serial}"}
    found = await outage.causes([{**down, "new_state": "down"}], _snapshot(status="offline", spare=spare))
    assert bool(found) is expected


async def test_failure_to_decide_leaves_the_alert_unchanged(notices, monkeypatch):
    def _fail(*_args, **_kwargs):
        raise RuntimeError("broken")

    monkeypatch.setattr(outage, "likely_cause", _fail)
    await _darken()
    alert = await _appliance_alert()
    assert alert["outage_cause"] is None and alert["severity"] == "critical"
    assert "outage_cause" not in _notice(notices, "topology device")


async def test_a_reading_that_hangs_does_not_hold_the_alert(notices, monkeypatch):
    async def _hang(*_args):
        await asyncio.sleep(60)

    monkeypatch.setattr(outage, "_reader", lambda _provider: _hang)
    monkeypatch.setattr(outage, "BUDGET_SECONDS", 0.05)
    await _darken()
    assert (await _appliance_alert())["outage_cause"] is None
    assert "outage_cause" not in _notice(notices, "topology device")


async def test_a_history_read_that_hangs_costs_only_the_history(notices, monkeypatch):
    """The cause is then decided from the snapshot alone."""
    asked: list[str] = []

    async def _hang(*_args, **_kwargs):
        asked.append("history")
        await asyncio.sleep(60)

    monkeypatch.setattr(db_module, "list_topology_entity_quality_samples", _hang)
    monkeypatch.setattr(wan_facts, "SAMPLE_READ_SECONDS", 0.05)
    await _go_from(_snapshot(), _snapshot("failed"))
    assert asked
    assert _notice(notices, "topology uplink")["outage_cause"]["cause"] == "isp_link_down"


async def test_alert_without_a_cause_still_opens_and_keeps_one_once_known(notices):
    await _add_host()
    cause = {"cause": "vpn", "confidence": "low", "evidence": ["The tunnel to hub is down."]}

    async def _raise(**more) -> int:
        return await db_module.create_monitoring_alert(
            HOST_ID, None, "topology_availability", "topology site", "down", dedup_key="topo:test", **more
        )

    alert_id = await _raise()
    alert = await db_module.get_monitoring_alert(alert_id)
    assert alert["outage_cause"] is None and outage_cause_of(notices[0]) is None
    assert await _raise(outage_cause=cause) == alert_id
    assert await _raise() == alert_id  # none this time: the kept one stays
    alert = await db_module.get_monitoring_alert(alert_id)
    assert outage_cause_of(alert)["evidence"] == cause["evidence"]


@pytest.mark.parametrize("stored", [None, "", "not json", "[]", '{"cause": "vpn"}'])
def test_unusable_stored_cause_is_left_out(stored):
    assert outage_cause_of({"outage_cause": stored}) is None


T2 = "2026-01-02 00:10:00"
UPS_ID = 9412


async def _add_ups_on_battery(place: str = "pin") -> None:
    """A UPS at the same Geolocation site as the appliance: both pinned on a
    floor plan of it, or with no pin and only their Site or rack set."""
    db = await db_module.get_db()
    try:
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            f"VALUES ({UPS_ID}, 941, 'branch-ups.example.com', '192.0.2.42', 'apc_ups')"
        )
        await db.execute("INSERT INTO geo_sites (id, name) VALUES (941, 'Branch')")
        await db.execute("INSERT INTO geo_floors (id, site_id, name) VALUES (941, 941, 'Ground')")
        await db.execute("INSERT INTO racks (id, site_id, name) VALUES (941, 941, 'R1')")
        for host_id in (HOST_ID, UPS_ID):
            if place == "pin":
                await db.execute(f"INSERT INTO geo_placements (floor_id, host_id) VALUES (941, {host_id})")
            else:
                column = {"site": "site_id", "rack": "rack_id"}[place]
                await db.execute(f"UPDATE hosts SET {column} = 941 WHERE id = {host_id}")
        await db.commit()
    finally:
        await db.close()
    await db_module.create_monitoring_alert(
        host_id=UPS_ID, poll_id=None, alert_type="status", metric="ups_on_battery", message="UPS on battery"
    )


async def _come_back() -> None:
    await tracking.record_snapshot_states("meraki", 41, _snapshot(), now=T2)


@pytest.mark.parametrize("place", ["pin", "site", "rack"])
async def test_unknown_becomes_power_when_the_site_is_back(notices, place):
    await _darken()
    await _add_ups_on_battery(place)
    sent = len(notices)
    await _come_back()
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "power" and stored["confidence"] == "medium"
    assert stored["thought_at_the_time"]["cause"] == "unknown"
    assert any("thought to be unknown" in line for line in stored["evidence"])
    assert len(notices) == sent


async def test_the_later_cause_does_not_name_a_ups_of_another_group(notices):
    await _darken()
    await _add_ups_on_battery()
    await _sql(
        "INSERT INTO inventory_groups (id, name) VALUES (942, 'Power')",
        f"UPDATE hosts SET group_id = 942 WHERE id = {UPS_ID}",
    )
    await _come_back()
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "power"
    assert "A device at the site was running on battery during the outage." in stored["evidence"] or (
        "A device at the site was found on battery right after the site came back." in stored["evidence"]
    )
    assert not any("branch-ups" in line for line in stored["evidence"])


async def test_a_cause_stays_without_new_evidence(notices):
    await _darken()
    before = (await _appliance_alert())["outage_cause"]
    await _come_back()
    assert (await _appliance_alert())["outage_cause"] == before


async def test_a_restart_of_plexus_during_the_outage(notices):
    """Nothing is kept in memory: the alert is stored, the device restart is
    polled after the site is back, and a later read picks it up."""
    await _darken()
    await _come_back()
    await db_module.create_monitoring_alert(
        host_id=HOST_ID, poll_id=None, alert_type="event", metric="device_restarted", message="Restarted", value=60.0
    )
    await tracking.record_snapshot_states("meraki", 41, _snapshot(), now="2026-01-02 00:20:00")
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "power" and stored["confidence"] == "low"


async def test_an_alert_a_person_resolved_before_the_site_was_back(notices):
    """The site returns three hours after the resolve: the restart found then counts."""
    await _darken()
    alert_id = (await _appliance_alert())["id"]
    assert await db_module.resolve_alerts_by_operator([alert_id], "operator") == 1
    db = await db_module.get_db()
    try:
        await db.execute(
            "UPDATE monitoring_alerts SET created_at = datetime('now', '-4 hours'), "
            "cleared_at = datetime('now', '-3 hours'), resolved_at = datetime('now', '-3 hours') WHERE id = ?",
            (alert_id,),
        )
        await db.commit()
    finally:
        await db.close()
    await db_module.create_monitoring_alert(
        host_id=HOST_ID, poll_id=None, alert_type="event", metric="device_restarted", message="Restarted", value=60.0
    )
    sent = len(notices)
    await tracking.record_snapshot_states(
        "meraki", 41, _snapshot(), now=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    )
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "power" and stored["confidence"] == "low"
    assert stored["thought_at_the_time"]["cause"] == "unknown"
    assert len(notices) == sent


@pytest.mark.parametrize(("after", "expected"), [(timedelta(minutes=3), "power"), (timedelta(hours=1), "unknown")])
async def test_a_ups_first_read_after_the_return(notices, after, expected):
    """On battery right after the site is back counts; long after does not."""
    await _darken()
    await _come_back()
    await _add_ups_on_battery()
    back = datetime.fromisoformat(str((await _appliance_alert())["cleared_at"]))
    raised = (back + after).strftime("%Y-%m-%d %H:%M:%S")
    db = await db_module.get_db()
    try:
        await db.execute(
            "UPDATE monitoring_alerts SET created_at = ?, last_seen_at = ? WHERE metric = 'ups_on_battery'",
            (raised, raised),
        )
        await db.commit()
    finally:
        await db.close()
    sent = len(notices)
    await tracking.record_snapshot_states("meraki", 41, _snapshot(), now="2026-01-02 00:20:00")
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == expected
    assert len(notices) == sent


def _read_at(minute: str, wan2: str = "active", losses: tuple[tuple[str, float], ...] = ()) -> dict:
    """A reading at 11:``minute``, ``wan2`` carrying a loss sample for each
    ``(end of its five minutes, percent)`` of ``losses``."""
    snapshot = _snapshot(wan2)
    snapshot["generated_at"] = f"2026-01-02 11:{minute}:00"
    edge = next(e for e in snapshot["edges"] if e["kind"] == "uplink" and e["b_port"] == "wan2")
    edge["metric_samples"] = [
        {"start": f"2026-01-02 {end}:00", "at": f"2026-01-02 {end}:00", "loss_pct": loss, "latency_ms": 20.0}
        for end, loss in losses
    ]
    return snapshot


@pytest.mark.parametrize("status_read", [False, True])
@pytest.mark.parametrize(
    ("losses", "rose"),
    [
        ((("10:00", 0.0), ("10:50", 30.0), ("10:55", 30.0)), True),
        # The same loss all along.
        ((("10:00", 30.0), ("10:50", 30.0), ("10:55", 30.0)), False),
        # One raised reading only.
        ((("10:00", 0.0), ("10:55", 30.0)), False),
    ],
)
async def test_stored_uplink_history_shows_degradation(notices, status_read, losses, rose):
    """The reading that finds the drop has no sample: the history is the stored one."""
    before = _read_at("00", losses=losses)
    await tracking.record_snapshot_states("meraki", 41, before, now=before["generated_at"])
    after = _read_at("05", "failed")
    await tracking.record_snapshot_states(
        "meraki", 41, after, now=after["generated_at"], status_read=status_read, base_snapshot=before
    )
    cause = _notice(notices, "topology uplink")["outage_cause"]
    assert cause["cause"] == ("circuit_degradation" if rose else "isp_link_down")
    assert any("packet loss rose from 0% to at least 30%" in line for line in cause["evidence"]) is rose


async def _sql(*statements: str) -> None:
    db = await db_module.get_db()
    try:
        for statement in statements:
            await db.execute(statement)
        await db.commit()
    finally:
        await db.close()


async def _go_dark_with_ups(*, ups: str = "open", elsewhere: bool = False, other_group: bool = False) -> None:
    """The site goes dark at ``T1``; before that a UPS was read on battery,
    still ``open`` then or ``ended`` before it, at the site or ``elsewhere``."""
    await _add_host()
    await _add_ups_on_battery()
    cleared = "'2026-01-01 23:40:00'" if ups == "ended" else "NULL"
    await _sql(
        "UPDATE monitoring_alerts SET created_at = '2026-01-01 23:30:00', "
        f"last_seen_at = '2026-01-01 23:35:00', cleared_at = {cleared} WHERE metric = 'ups_on_battery'"
    )
    if elsewhere:
        await _sql(
            "INSERT INTO geo_sites (id, name) VALUES (942, 'Depot')",
            "INSERT INTO geo_floors (id, site_id, name) VALUES (942, 942, 'Ground')",
            f"UPDATE geo_placements SET floor_id = 942 WHERE host_id = {UPS_ID}",
        )
    if other_group:
        await _sql(
            "INSERT INTO inventory_groups (id, name) VALUES (942, 'Power')",
            f"UPDATE hosts SET group_id = 942 WHERE id = {UPS_ID}",
        )
    before, dark = _snapshot(), _snapshot(status="offline")
    before["generated_at"], dark["generated_at"] = T0, T1
    await _go_from(before, dark)


@pytest.mark.parametrize(
    ("other_group", "said"),
    [(False, "branch-ups.example.com was running on battery."), (True, "A UPS at the site was running on battery.")],
)
async def test_a_dark_site_with_a_ups_on_battery_alerts_as_a_power_cut(notices, other_group, said):
    await _go_dark_with_ups(other_group=other_group)
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "power" and stored["confidence"] == "medium"
    assert said in stored["evidence"]
    notice = _notice(notices, "topology device")
    assert notice["outage_cause"] == stored
    assert ("branch-ups" in "\n".join(notice_lines(notice))) is not other_group


@pytest.mark.parametrize(("ups", "elsewhere"), [("ended", False), ("open", True)])
async def test_a_ups_that_does_not_belong_to_the_drop_changes_nothing(notices, ups, elsewhere):
    await _go_dark_with_ups(ups=ups, elsewhere=elsewhere)
    stored = json.loads((await _appliance_alert())["outage_cause"])
    assert stored["cause"] == "unknown"
    assert not any("battery" in line for line in stored["evidence"])
