"""Near-real-time Meraki alerts: the normaliser
(``netcontrol.integrations.meraki.alerts``), the pipeline, the poll and the
webhook receiver (``netcontrol.routes.meraki_alerts``).

Built from the invented samples in
``netcontrol.integrations.meraki.alerts_sample``; the Dashboard API is an
``httpx.MockTransport``, so nothing touches the network.
"""

from __future__ import annotations

import base64
import json
import os

import httpx
import netcontrol.app as app_module
import netcontrol.routes.meraki_alerts as routes
import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from netcontrol.integrations.meraki import alerts, alerts_sample as sample

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name

T0 = "2026-11-10 08:00:00"
T1 = "2026-11-10 09:00:00"
T2 = "2026-11-10 10:00:00"
SETTINGS = "/api/monitoring/meraki-alerts/settings"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """Default settings, no status, back-off or transport left by another test."""
    monkeypatch.setattr(state, "MERAKI_ALERTS_CONFIG", state._sanitize_meraki_alerts_config(None))
    monkeypatch.setattr(routes, "_STATUS", json.loads(json.dumps(routes.STATUS_DEFAULTS)))
    monkeypatch.setattr(routes, "_BACKOFF", {})
    monkeypatch.setattr(routes, "_TRANSPORT", None)


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    # Both feeds deliver through topology_availability.deliver_alert.
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    # An alert no host matched is a monitoring alert with no host (MC-07): its
    # notification goes through the alert-created hook.
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    return events


async def _source(name: str = "Example Retail", *, org_id: str = sample.ORG_ID, api_key: str = "k") -> dict:
    org = await db_module.create_meraki_org(name, org_id=org_id, api_key=api_key)
    assert org
    return org


def _poll_event(org_ref: int, **fields) -> dict:
    event = alerts.from_assurance_alert(sample.assurance_alert(**fields), org_ref=org_ref, org={"name": "Example"})
    assert event
    return event


def _webhook_event(org_ref: int, payload: dict | None = None) -> dict:
    event = alerts.from_webhook(payload or sample.webhook_payload(), org_ref=org_ref, org={"name": "Example"})
    assert event
    return event


# ── Normaliser ───────────────────────────────────────────────────────────────


def test_an_assurance_alert_is_normalised():
    event = alerts.from_assurance_alert(sample.assurance_alert(), org_ref=5, org={"name": "Shop", "org_id": "9"})
    assert event is not None
    assert event["key"] == f"meraki:5:d:{sample.AP_SERIAL}:device_down"
    assert event["condition"] == alerts.DEVICE_DOWN and event["alert_type"] == "unreachable"
    assert event["severity"] == "critical" and event["state"] == "open" and event["source"] == "poll"
    assert event["device_serial"] == sample.AP_SERIAL and event["device_name"] == sample.AP_NAME
    assert event["network_id"] == sample.NETWORK_ID and event["network_name"] == sample.NETWORK_NAME
    assert event["started_at"] == "2026-11-10 08:15:00" and event["resolved_at"] == ""
    assert event["org_name"] == "Shop" and event["org_id"] == "9" and event["category"] == "connectivity"
    assert event["meraki_alert_id"] == "4000000001"


def test_assurance_scope_severity_and_network_alerts():
    rows = sample.sample_assurance_alerts()
    crc, info = (alerts.from_assurance_alert(r, org_ref=5) for r in rows[1:])
    assert crc and info
    # The first device of the scope (lowest order) is the subject.
    assert crc["device_serial"] == sample.SWITCH_SERIAL and crc["severity"] == "warning"
    assert crc["key"] == f"meraki:5:d:{sample.SWITCH_SERIAL}:crc_errors_error"
    assert crc["detail"]["device_count"] == 2
    assert info["severity"] == "info" and info["key"] == f"meraki:5:n:{sample.NETWORK_ID_2}:high_channel_utilization"
    assert alerts.from_assurance_alert({"unexpected": True}, org_ref=5) is None


@pytest.mark.parametrize("field", ["resolved_at", "dismissed_at"])
def test_a_resolved_or_dismissed_assurance_alert_is_a_resolved_event(field):
    event = alerts.from_assurance_alert(sample.assurance_alert(**{field: "2026-11-10T09:30:00+01:00"}), org_ref=5)
    assert event and event["state"] == "resolved" and event["resolved_at"] == "2026-11-10 08:30:00"


def test_a_webhook_is_normalised_to_the_same_key_and_never_keeps_the_secret():
    payload = sample.webhook_payload(alert_data={"sharedSecret": "nested", "duration": 300})
    event = alerts.from_webhook(payload, org_ref=5)
    polled = alerts.from_assurance_alert(sample.assurance_alert(), org_ref=5)
    assert event and polled
    assert event["key"] == polled["key"]
    assert event["source"] == "webhook" and event["severity"] == "critical" and event["state"] == "open"
    assert event["alert_type"] == "stopped_reporting" and event["title"] == "APs went down"
    assert event["device_model"] == "MR46" and event["started_at"] == "2026-11-10 08:14:30"
    assert event["detail"]["alert_data"] == {"duration": 300}
    assert sample.SHARED_SECRET not in json.dumps(event) and "nested" not in json.dumps(event)


def test_a_recovery_webhook_resolves_the_same_key():
    down = alerts.from_webhook(sample.webhook_payload(), org_ref=5)
    up = alerts.from_webhook(sample.webhook_recovery(), org_ref=5)
    assert down and up
    assert up["key"] == down["key"] and up["state"] == "resolved"
    assert up["resolved_at"] == "2026-11-10 08:40:00" and up["started_at"] == ""
    assert alerts.from_webhook({"organizationId": "1"}, org_ref=5) is None


def test_a_webhook_without_device_or_network_fields_has_no_resources():
    event = alerts.from_webhook({"alertTypeId": "settings_changed", "alertType": "Settings changed"}, org_ref=5)
    assert event and event["detail"]["resources"] == []


@pytest.mark.parametrize(
    ("type_id", "condition", "recovery"),
    [
        ("unreachable", "device_down", False),
        ("stopped_reporting", "device_down", False),
        # "APs came up": the id alone is a recovery, with or without alertType text.
        ("started_reporting", "device_down", True),
        ("appliances_went_down", "device_down", False),
        ("switches_came_up", "device_down", True),
        ("APs came back up", "device_down", True),
        ("power_supply_down", "power_supply", False),
        ("power_supply_up", "power_supply", True),
        ("settings_changed", "settings_changed", False),
        ("crc_errors_error", "crc_errors_error", False),
    ],
)
def test_conditions_merge_equivalent_types(type_id, condition, recovery):
    assert alerts.condition_of(type_id) == condition
    assert alerts.is_recovery(type_id) is recovery


def test_started_reporting_id_without_text_resolves_the_down_alert():
    down = alerts.from_webhook({"alertTypeId": "stopped_reporting", "deviceSerial": "Q2XX-0000-0001"}, org_ref=5)
    up = alerts.from_webhook({"alertTypeId": "started_reporting", "deviceSerial": "Q2XX-0000-0001"}, org_ref=5)
    assert down and up and down["state"] == "open"
    assert up["state"] == "resolved" and up["key"] == down["key"]


def test_severity_mapping_and_test_webhooks():
    assert [alerts.severity_of(v) for v in ("critical", "warning", "informational", "", "weird")] == [
        "critical",
        "warning",
        "info",
        "warning",
        "warning",
    ]
    assert alerts.is_test_webhook(sample.webhook_test())
    assert alerts.is_test_webhook(sample.webhook_payload(alert_data={"test": True}))
    assert not alerts.is_test_webhook(sample.webhook_payload())
    assert alerts.stamp("2026-11-10T10:00:00+02:00") == "2026-11-10 08:00:00"
    assert alerts.stamp("not a time") == ""


# ── Pipeline ─────────────────────────────────────────────────────────────────


async def test_the_same_alert_by_both_paths_is_one_alert_raised_once(notifications):
    org = await _source()
    first = await routes.ingest([_poll_event(org["id"])])
    assert first["new"] == 1 and first["alerted"] == 1
    second = await routes.ingest([_webhook_event(org["id"])])
    assert second["new"] == 0 and second["updated"] == 1 and second["alerted"] == 0
    # The poll reading it again is not a new occurrence and alerts nothing.
    await routes.ingest([_poll_event(org["id"])])
    rows = await db_module.list_meraki_alerts()
    assert len(rows) == 1
    row = rows[0]
    assert row["seen_via"] == ["poll", "webhook"] and row["occurrences"] == 2
    # No inventory host: a monitoring alert with no host, about the feed entry (MC-07).
    assert row["device_model"] == "MR46" and row["alert_via"] == "monitoring" and row["alert_state"] == "critical"
    assert len(notifications) == 1
    event = notifications[0]
    assert event["alert_type"] == routes.ALERT_TYPE and event["severity"] == "critical"
    assert event["dedup_key"] == f"meraki_alert:{row['alert_key']}" and event["host_id"] is None
    assert sample.AP_NAME in event["message"] and sample.NETWORK_NAME in event["message"]


async def test_a_recovery_webhook_closes_the_alert_and_a_poll_absence_does_too(notifications):
    org = await _source()
    await routes.ingest([_webhook_event(org["id"])])
    result = await routes.ingest([_webhook_event(org["id"], sample.webhook_recovery())])
    assert result["resolved"] == 1
    assert await db_module.list_meraki_alerts() == []
    (closed,) = await db_module.list_meraki_alerts(include_resolved=True)
    assert closed["status"] == "resolved" and closed["resolved_at"] == "2026-11-10 08:40:00"

    crc = alerts.from_assurance_alert(sample.sample_assurance_alerts()[1], org_ref=org["id"])
    assert crc
    await routes.ingest([crc], poll_scope=(org["id"], {crc["key"]}))
    assert len(await db_module.list_meraki_alerts()) == 1
    gone = await routes.ingest([], poll_scope=(org["id"], set()))
    assert gone["resolved"] == 1 and await db_module.list_meraki_alerts() == []


async def test_a_poll_absence_leaves_webhook_only_alerts_open(notifications):
    org = await _source()
    await routes.ingest([_webhook_event(org["id"])])
    await routes.ingest([], poll_scope=(org["id"], set()))
    assert len(await db_module.list_meraki_alerts()) == 1


async def test_an_alert_on_an_inventory_device_is_a_monitoring_alert_cleared_on_resolve(notifications):
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (951, 'Branch')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, serial_number) "
            f"VALUES (9511, 951, 'ap-lobby-01.example.com', '192.0.2.10', 'meraki', '{sample.AP_SERIAL}')"
        )
        await db.commit()
    finally:
        await db.close()
    org = await _source()
    event = _poll_event(org["id"])
    await routes.ingest([event], poll_scope=(org["id"], {event["key"]}))
    alerts_on_host = await db_module.get_monitoring_alerts(host_id=9511)
    assert len(alerts_on_host) == 1
    assert alerts_on_host[0]["alert_type"] == "meraki_alert" and alerts_on_host[0]["severity"] == "critical"
    (row,) = await db_module.list_meraki_alerts()
    assert row["alert_via"] == "monitoring" and row["host_id"] == 9511
    (notice,) = notifications  # the monitoring alert's own hook notifies, once
    assert notice["host_id"] == 9511 and notice["subject_kind"] == "vendor_alert"

    result = await routes.ingest([], poll_scope=(org["id"], set()))
    assert result["alerts_cleared"] == 1
    (cleared,) = await db_module.get_monitoring_alerts(host_id=9511)
    assert cleared["acknowledged"] and cleared["acknowledged_by"] == "auto-resolved"


async def test_informational_alerts_are_listed_never_raised(notifications):
    org = await _source()
    info = alerts.from_assurance_alert(sample.sample_assurance_alerts()[2], org_ref=org["id"])
    assert info
    result = await routes.ingest([info])
    assert result["new"] == 1 and result["alerted"] == 0 and notifications == []
    worse = dict(info, severity="warning")
    assert (await routes.ingest([worse]))["alerted"] == 1 and len(notifications) == 1


async def test_an_old_delivery_never_reopens_a_resolved_alert():
    event = _webhook_event(1)
    await db_module.apply_meraki_alert_events([event], now=T0)
    await db_module.apply_meraki_alert_events([dict(event, state="resolved", resolved_at=T1)], now=T1)
    late = await db_module.apply_meraki_alert_events([dict(event, started_at=T0)], now=T2)
    assert late["reopened"] == 0 and late["alerts"] == []
    again = await db_module.apply_meraki_alert_events([dict(event, started_at=T2)], now=T2)
    assert again["reopened"] == 1 and len(again["alerts"]) == 1


async def test_device_down_is_not_notified_twice_with_the_topology_tracker(notifications):
    org = await _source()
    serial = sample.AP_SERIAL
    node = {"id": f"d:{serial}", "kind": "wireless", "label": sample.AP_NAME, "serial": serial, "site": "s"}
    snapshot = {"nodes": [dict(node, status="online")], "sites": [{"id": "s", "name": "Branch"}]}
    await tracking.record_snapshot_states("meraki", org["id"], snapshot, now=T0)
    snapshot["nodes"][0]["status"] = "offline"
    await tracking.record_snapshot_states("meraki", org["id"], snapshot, now=T1)
    assert len(notifications) == 1 and notifications[0]["alert_type"] == "topology_availability"

    # The tracker already notified this device: the Meraki alert is recorded only.
    result = await routes.ingest([_webhook_event(org["id"])])
    assert result["alerted"] == 1 and len(notifications) == 1
    (row,) = await db_module.list_meraki_alerts()
    assert row["alert_via"] == "topology"


async def test_the_topology_tracker_skips_a_device_the_meraki_alert_covers(notifications):
    org = await _source()
    await routes.ingest([_webhook_event(org["id"])])
    assert len(notifications) == 1
    serial = sample.AP_SERIAL
    snapshot = {
        "nodes": [{"id": f"d:{serial}", "kind": "wireless", "label": "ap", "serial": serial, "status": "online"}],
        "sites": [],
    }
    await tracking.record_snapshot_states("meraki", org["id"], snapshot, now=T0)
    snapshot["nodes"][0]["status"] = "offline"
    result = await tracking.record_snapshot_states("meraki", org["id"], snapshot, now=T1)
    assert len(result["alerts"]) == 1 and len(notifications) == 1


async def test_webhook_only_alerts_expire_and_resolved_alerts_are_purged():
    event = _webhook_event(1)
    await db_module.apply_meraki_alert_events([event], now=T0)
    assert await db_module.expire_meraki_webhook_alerts(24, now=T1) == []
    # Resolved at the real time: the purge below counts its days from today.
    expired = await db_module.expire_meraki_webhook_alerts(1)
    assert [r["alert_key"] for r in expired] == [event["key"]]
    assert await db_module.purge_meraki_alerts(30) == 0
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE meraki_alerts SET resolved_at = '2000-01-01 00:00:00'")
        await db.commit()
    finally:
        await db.close()
    assert await db_module.purge_meraki_alerts(30) == 1


async def test_the_migration_created_the_table():
    db = await db_module.get_db(read_only=True)
    try:
        cursor = await db.execute("SELECT version FROM schema_migrations WHERE version = 81")
        assert await cursor.fetchone() is not None
        cursor = await db.execute("SELECT COUNT(*) FROM meraki_alerts")
        assert (await cursor.fetchone())[0] == 0
    finally:
        await db.close()


# ── Mutes ────────────────────────────────────────────────────────────────────


async def _mute_ap(org_ref: int) -> dict:
    return await db_module.create_topology_mute(
        "meraki",
        org_ref,
        "entity",
        entity_type="device",
        entity_id=f"d:{sample.AP_SERIAL}",
        reason="not installed",
        created_by="admin",
    )


async def test_muted_device_alert_is_stored_not_raised(notifications):
    org = await _source()
    await _mute_ap(org["id"])
    result = await routes.ingest([_poll_event(org["id"])])
    assert result["new"] == 1 and result["alerted"] == 0 and notifications == []
    (row,) = await db_module.list_meraki_alerts()
    assert row["alert_via"] == "muted" and row["alert_state"] == "critical"
    assert await db_module.get_monitoring_alerts() == []


async def test_muted_network_alert_is_not_raised(notifications):
    org = await _source()
    await db_module.create_topology_mute(
        "meraki", org["id"], "site", site="Branch-12", reason="not installed", created_by="admin"
    )
    event = _poll_event(org["id"], serial="", network_name="Branch-12", severity="warning")
    assert event["device_serial"] == ""
    result = await routes.ingest([event])
    assert result["alerted"] == 0 and notifications == []
    (row,) = await db_module.list_meraki_alerts()
    assert row["alert_via"] == "muted" and row["alert_state"] == "warning"
    # An alert of another network still notifies.
    other = _poll_event(
        org["id"],
        alert_id="4000000009",
        serial="",
        network_id=sample.NETWORK_ID_2,
        network_name="Hub",
        severity="warning",
    )
    assert (await routes.ingest([other]))["alerted"] == 1 and len(notifications) == 1


async def test_listed_alerts_carry_muted_flag(notifications):
    org = await _source()
    await _mute_ap(org["id"])
    await routes.ingest(
        [
            _poll_event(org["id"]),
            *(alerts.from_assurance_alert(r, org_ref=org["id"]) for r in sample.sample_assurance_alerts()[1:]),
        ]
    )
    listed = (await routes.list_meraki_alerts_api(include_resolved=False, org_ref=None, limit=500))["alerts"]
    flags = {r["device_serial"] or r["network_name"]: r["muted"] for r in listed}
    assert flags == {sample.AP_SERIAL: True, sample.SWITCH_SERIAL: False, sample.NETWORK_NAME_2: False}


async def test_unmuted_open_alert_does_not_notify_until_worse(notifications):
    org = await _source()
    mute = await _mute_ap(org["id"])
    event = _poll_event(org["id"], severity="warning")
    await routes.ingest([event])
    assert await db_module.delete_topology_mute(mute["id"])
    again = await routes.ingest([event])
    assert again["alerted"] == 0 and notifications == []
    worse = await routes.ingest([dict(event, severity="critical")])
    assert worse["alerted"] == 1 and len(notifications) == 1


async def test_a_warning_that_turns_critical_is_raised_and_notified_again(notifications):
    org = await _source()
    event = _poll_event(org["id"], severity="warning")
    await routes.ingest([event])
    (first,) = await db_module.get_monitoring_alerts()
    assert first["severity"] == "warning" and len(notifications) == 1
    await routes.ingest([dict(event, severity="critical")])
    (after,) = await db_module.get_monitoring_alerts()
    assert after["id"] == first["id"] and after["severity"] == "critical"
    assert [n.get("event") for n in notifications][-1] == "escalated" and len(notifications) == 2


# ── List search, filters and sources ─────────────────────────────────────────

ORG_A, ORG_B = 7, 3  # Example Org A sorts first by name, not by id


def _listed(key: str, org_ref: int, **fields) -> dict:
    """An invented open alert event with every searched column set."""
    return {
        "key": key,
        "state": "open",
        "source": "poll",
        "org_ref": org_ref,
        "org_name": "Example Org A" if org_ref == ORG_A else "Example Org B",
        "network_name": "Warehouse",
        "device_serial": "",
        "device_name": "",
        "alert_type": "crc_errors",
        "category": "switching",
        "title": "CRC errors",
        "message": "",
        "severity": "warning",
        "started_at": T0,
        **fields,
    }


async def _seed_listed() -> None:
    await db_module.apply_meraki_alert_events(
        [
            _listed(
                "m1",
                ORG_A,
                title="APs went down",
                device_name="ap-lobby-01",
                device_serial="Q2AA-0000-0001",
                network_name="Lobby",
                alert_type="unreachable",
                category="connectivity",
                severity="critical",
            ),
            _listed(
                "m2",
                ORG_A,
                title="Uplink down",
                message="WAN 2 lost carrier",
                device_name="mx-branch",
                device_serial="Q2BB-0000-0002",
                network_name="Branch-West",
                alert_type="uplink_down",
                category="connectivity",
            ),
            _listed(
                "m3",
                ORG_B,
                title="High channel use",
                alert_type="high_channel_utilization",
                category="wireless",
                severity="info",
            ),
            _listed("m4", ORG_B, title="CRC errors at 50%", device_name="sw_core", device_serial="Q2CC-0000-0003"),
            _listed(
                "m5", ORG_B, title="CRC errors at 500 ports", device_name="swxcore", device_serial="Q2DD-0000-0004"
            ),
        ],
        now=T0,
    )


async def _keys(**filters) -> set[str]:
    return {r["alert_key"] for r in await db_module.list_meraki_alerts(**filters)}


async def test_the_list_searches_each_column_with_literal_wildcards():
    await _seed_listed()
    expected = {
        "aps WENT": {"m1"},  # title, any case
        "lost carrier": {"m2"},  # message
        "mx-branch": {"m2"},  # device name
        "q2bb": {"m2"},  # serial
        "branch-west": {"m2"},  # network
        "org b": {"m3", "m4", "m5"},  # organization
        "channel_util": {"m3"},  # alert type
        "wireless": {"m3"},  # category
        "50%": {"m4"},  # % and _ match themselves only
        "sw_core": {"m4"},
        "  ": {"m1", "m2", "m3", "m4", "m5"},
        "nothing like it": set(),
    }
    for search, keys in expected.items():
        assert await _keys(search=search) == keys, search
        assert await db_module.count_meraki_alerts(search=search) == len(keys), search


async def test_the_list_filters_severity_and_counts_past_its_limit():
    await _seed_listed()
    assert await _keys(severity="critical") == {"m1"}
    assert await _keys(severity="warning", org_ref=ORG_B) == {"m4", "m5"}
    assert await _keys(search="crc", severity="info") == set()
    assert len(await db_module.list_meraki_alerts(limit=2)) == 2
    assert await db_module.count_meraki_alerts() == 5
    assert await db_module.count_meraki_alerts(org_ref=ORG_A, severity="warning") == 1

    page = await routes.list_meraki_alerts_api(include_resolved=False, org_ref=None, limit=1, q="org b")
    assert len(page["alerts"]) == 1 and page["total"] == 3
    # The organizations ignore the search, severity and organization filters.
    assert page["sources"] == [
        {"org_ref": ORG_A, "org_name": "Example Org A", "count": 2},
        {"org_ref": ORG_B, "org_name": "Example Org B", "count": 3},
    ]
    narrow = await routes.list_meraki_alerts_api(include_resolved=False, org_ref=ORG_B, limit=500, severity="info")
    assert [a["alert_key"] for a in narrow["alerts"]] == ["m3"] and narrow["total"] == 1
    assert len(narrow["sources"]) == 2

    # A resolved alert leaves the open list, its count and its organization's count.
    await db_module.apply_meraki_alert_events([dict(_listed("m5", ORG_B), state="resolved", resolved_at=T1)], now=T1)
    assert await db_module.count_meraki_alerts(search="crc") == 1
    assert await db_module.count_meraki_alerts(search="crc", include_resolved=True) == 2
    assert [s["count"] for s in await db_module.list_meraki_alert_sources()] == [2, 2]
    assert [s["count"] for s in await db_module.list_meraki_alert_sources(include_resolved=True)] == [2, 3]


async def test_object_scope_narrows_the_list_its_count_and_its_organizations():
    await _seed_listed()
    await db_module.set_meraki_alert_raised("m1", "critical", "monitoring", 9711)
    await db_module.set_meraki_alert_raised("m4", "warning", "monitoring", 9712)
    assert await _keys(host_ids={9711}) == {"m1"}
    assert await db_module.count_meraki_alerts(host_ids={9711}) == 1
    assert await db_module.list_meraki_alert_sources(host_ids={9711}) == [
        {"org_ref": ORG_A, "org_name": "Example Org A", "count": 1}
    ]
    assert await _keys(host_ids={9711, 9712}, search="crc") == {"m4"}
    assert await db_module.count_meraki_alerts(host_ids={9711, 9712}, search="crc") == 1
    assert await _keys(host_ids=set()) == set()
    assert await db_module.count_meraki_alerts(host_ids=set()) == 0
    assert await db_module.list_meraki_alert_sources(host_ids=set()) == []


# ── Poll ─────────────────────────────────────────────────────────────────────


def _transport(responses: dict[str, httpx.Response], calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        for org_id, response in responses.items():
            if f"/organizations/{org_id}/assurance/alerts" in request.url.path:
                assert request.url.params.get("perPage") == "300"
                assert request.method == "GET"
                return response
        return httpx.Response(404, json={"errors": ["Not found"]})

    return httpx.MockTransport(handler)


async def test_a_poll_cycle_isolates_a_failing_organization_and_backs_it_off(monkeypatch, notifications):
    good = await _source("Good", org_id="900001")
    bad = await _source("Bad", org_id="900002")
    calls: list[str] = []
    monkeypatch.setattr(
        routes,
        "_TRANSPORT",
        _transport(
            {
                "900001": httpx.Response(200, json=sample.sample_assurance_alerts()),
                "900002": httpx.Response(401, json={"errors": ["Invalid API key"]}),
            },
            calls,
        ),
    )
    result = await routes.run_alert_poll_cycle()
    assert result["polled"] == 2 and result["failed"] == 1 and result["new"] == 3
    by_ref = {r["org_ref"]: r for r in result["sources"]}
    assert by_ref[good["id"]]["ok"] and by_ref[bad["id"]] == {"org_ref": bad["id"], "ok": False, "error": "HTTP 401"}
    assert len(await db_module.list_meraki_alerts(org_ref=good["id"])) == 3
    assert len(notifications) == 2  # the critical and the warning; the info is listed only
    assert routes._STATUS["sources"][str(bad["id"])]["last_error"] == "HTTP 401"

    # The failing organization is backed off: the next cycle does not call it.
    calls.clear()
    second = await routes.run_alert_poll_cycle()
    assert second["polled"] == 1 and second["skipped_backoff"] == 1
    assert all("/900002/" not in path for path in calls)
    # Poll Now ignores back-off.
    assert (await routes.run_alert_poll_cycle("manual", force=True))["polled"] == 2


async def test_a_poll_resolves_what_meraki_no_longer_reports(monkeypatch, notifications):
    await _source()
    rows = sample.sample_assurance_alerts()
    monkeypatch.setattr(routes, "_TRANSPORT", _transport({sample.ORG_ID: httpx.Response(200, json=rows)}, []))
    await routes.run_alert_poll_cycle()
    monkeypatch.setattr(routes, "_TRANSPORT", _transport({sample.ORG_ID: httpx.Response(200, json=rows[1:])}, []))
    result = await routes.run_alert_poll_cycle()
    assert result["resolved"] == 1
    assert {r["condition"] for r in await db_module.list_meraki_alerts()} == {
        "crc_errors_error",
        "high_channel_utilization",
    }


async def test_excluded_sources_and_polling_off_are_not_polled(monkeypatch):
    org = await _source()
    calls: list[str] = []
    monkeypatch.setattr(routes, "_TRANSPORT", _transport({sample.ORG_ID: httpx.Response(200, json=[])}, calls))
    monkeypatch.setitem(state.MERAKI_ALERTS_CONFIG, "excluded_sources", [org["id"]])
    assert (await routes.run_alert_poll_cycle())["polled"] == 0
    monkeypatch.setitem(state.MERAKI_ALERTS_CONFIG, "excluded_sources", [])
    monkeypatch.setitem(state.MERAKI_ALERTS_CONFIG, "poll_enabled", False)
    off = await routes.run_alert_poll_cycle()
    assert off["polled"] == 0 and off["skipped"] == "polling is off" and calls == []
    assert (await routes.run_alert_poll_cycle("manual", force=True))["polled"] == 1 and len(calls) == 1


async def test_sources_without_a_key_or_org_id_and_demo_entries_are_skipped(monkeypatch):
    await _source("No key", api_key="")
    await _source("No org", org_id="")
    await db_module.create_meraki_org("Cato", provider="cato", org_id="1", api_key="k")
    calls: list[str] = []
    monkeypatch.setattr(routes, "_TRANSPORT", _transport({}, calls))
    assert (await routes.run_alert_poll_cycle())["polled"] == 0 and calls == []


async def _store_a_key_of_another_install(org_ref: int) -> None:
    """Replace the stored key by one sealed with an encryption key this
    install does not have, as after a database moved between installs."""
    nonce = os.urandom(12)
    sealed = AESGCM(AESGCM.generate_key(bit_length=256)).encrypt(nonce, b"k", None)
    stored = base64.urlsafe_b64encode(b"" + nonce + sealed).decode()
    conn = await db_module.get_db()
    try:
        await conn.execute("UPDATE meraki_orgs SET api_key_enc = ? WHERE id = ?", (stored, org_ref))
        await conn.commit()
    finally:
        await conn.close()


async def test_a_key_this_server_cannot_decrypt_is_not_reported_as_missing(monkeypatch):
    moved = await _source("Moved")
    empty = await _source("No key", org_id="900003", api_key="")
    await _store_a_key_of_another_install(moved["id"])

    assert await db_module.get_meraki_org_api_key(moved["id"]) == ""
    unreadable = db_module.SOURCE_API_KEY_UNREADABLE
    assert await db_module.missing_source_api_key_reason(moved["id"], "none stored") == unreadable
    assert await db_module.missing_source_api_key_reason(empty["id"], "none stored") == "none stored"

    # The poll names the reason, calls nothing and backs off as for a refused key.
    calls: list[str] = []
    monkeypatch.setattr(routes, "_TRANSPORT", _transport({}, calls))
    result = await routes.run_alert_poll_cycle()
    assert result["sources"] == [{"org_ref": moved["id"], "ok": False, "error": unreadable}] and calls == []
    monkeypatch.setitem(routes._BACKOFF, moved["id"], {"failures": 9.0, "next_at": 0.0})
    assert routes._back_off(moved["id"], routes.MerakiApiError(unreadable)) == routes._MAX_BACKOFF_AUTH


async def test_validate_names_a_key_this_server_cannot_decrypt(api):  # noqa: F811
    moved = await _source("Moved")
    await _store_a_key_of_another_install(moved["id"])
    checked = api.post(f"/api/sources/{moved['id']}/validate").json()
    assert checked == {"ok": False, "message": db_module.SOURCE_API_KEY_UNREADABLE, "organizations": []}

    empty = await _source("No key", org_id="900003", api_key="")
    assert api.post(f"/api/sources/{empty['id']}/validate").json()["message"] == (
        "No API key is stored for this organization"
    )


# ── Devices removed from Meraki ──────────────────────────────────────────────


def _removal_transport(alert_rows: list[dict], devices: httpx.Response, calls: list[httpx.Request]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/assurance/alerts"):
            return httpx.Response(200, json=alert_rows)
        if request.url.path.endswith(f"/organizations/{sample.ORG_ID}/devices"):
            return devices
        return httpx.Response(404, json={"errors": ["Not found"]})

    return httpx.MockTransport(handler)


async def _track_ap(org_ref: int) -> None:
    device_id = f"d:{sample.AP_SERIAL}"
    await db_module.apply_topology_entity_states(
        "meraki",
        org_ref,
        [
            {"entity_type": "device", "entity_id": device_id, "name": sample.AP_NAME, "state": "down"},
            {
                "entity_type": "uplink",
                "entity_id": f"uplink:w1>{device_id}:wan1",
                "name": f"{sample.AP_NAME} wan1",
                "state": "down",
                "meta": {"kind": "uplink", "a": "w1", "b": device_id},
            },
        ],
    )


async def _poll_twice(monkeypatch, devices: httpx.Response) -> tuple[dict, list[httpx.Request]]:
    """Poll 1 reports the AP unreachable; poll 2 no longer reports it."""
    org = await _source()
    await _track_ap(org["id"])
    calls: list[httpx.Request] = []
    monkeypatch.setattr(routes, "_TRANSPORT", _removal_transport([sample.assurance_alert()], devices, calls))
    first = await routes.run_alert_poll_cycle()
    assert first["removed"] == 0
    monkeypatch.setattr(routes, "_TRANSPORT", _removal_transport([], devices, calls))
    return await routes.run_alert_poll_cycle(), calls


async def test_vanished_alert_of_removed_device_removes_it(monkeypatch, notifications):
    result, calls = await _poll_twice(monkeypatch, httpx.Response(200, json=[]))
    assert result["ok"] and result["resolved"] == 1 and result["removed"] == 1
    assert result["sources"][0]["removed"] == 1
    assert await db_module.list_topology_entity_states("meraki") == []
    (confirm,) = [c for c in calls if c.url.path.endswith("/devices")]
    assert confirm.url.params.get_list("serials[]") == [sample.AP_SERIAL]


async def test_recovered_device_is_kept(monkeypatch, notifications):
    devices = httpx.Response(200, json=[{"serial": sample.AP_SERIAL, "networkId": sample.NETWORK_ID}])
    result, _calls = await _poll_twice(monkeypatch, devices)
    assert result["ok"] and result["removed"] == 0
    assert len(await db_module.list_topology_entity_states("meraki")) == 2


async def test_confirmation_failure_removes_nothing(monkeypatch, notifications):
    result, calls = await _poll_twice(monkeypatch, httpx.Response(500, json={"errors": ["boom"]}))
    assert result["ok"] is True and result["failed"] == 0 and result["removed"] == 0
    assert any(c.url.path.endswith("/devices") for c in calls)
    assert len(await db_module.list_topology_entity_states("meraki")) == 2


async def test_no_confirmation_call_without_tracked_serial(monkeypatch, notifications):
    await _source()
    calls: list[httpx.Request] = []
    devices = httpx.Response(200, json=[])
    monkeypatch.setattr(routes, "_TRANSPORT", _removal_transport([sample.assurance_alert()], devices, calls))
    await routes.run_alert_poll_cycle()
    monkeypatch.setattr(routes, "_TRANSPORT", _removal_transport([], devices, calls))
    result = await routes.run_alert_poll_cycle()
    assert result["resolved"] == 1 and result["removed"] == 0
    assert not any(c.url.path.endswith("/devices") for c in calls)


# ── Webhook receiver and API ─────────────────────────────────────────────────


def _post(client, payload, **kw):
    """Deliver like Meraki: no session cookie, no CSRF token."""
    client._c.cookies.clear()
    body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    headers = kw.pop("headers", {"Content-Type": "application/json"})
    return client._c.post(routes.WEBHOOK_PATH, content=body, headers=headers)


def _enable(client, secret: str = sample.SHARED_SECRET):
    resp = client.put(SETTINGS, json={"webhook_secret": secret})
    assert resp.status_code == 200, resp.text
    return resp


def test_the_receiver_is_hidden_until_a_secret_is_set(api):  # noqa: F811
    hidden = _post(api, sample.webhook_payload())
    missing = api._c.post("/api/webhooks/does-not-exist", content=b"{}", headers={"Content-Type": "application/json"})
    assert hidden.status_code == 404 and hidden.json() == {"detail": "Not Found"}
    assert hidden.status_code == missing.status_code


def test_settings_never_return_the_secret(api):  # noqa: F811
    resp = _enable(api)
    assert sample.SHARED_SECRET not in resp.text
    config = resp.json()["config"]
    assert config["webhook_secret_configured"] is True and config["webhook_enabled"] is True
    assert resp.json()["webhook_active"] is True and resp.json()["webhook_path"] == routes.WEBHOOK_PATH
    shown = api.get(SETTINGS)
    assert sample.SHARED_SECRET not in shown.text and "webhook_secret_enc" not in shown.text
    # Stored encrypted, never in clear.
    assert sample.SHARED_SECRET not in json.dumps(state.MERAKI_ALERTS_CONFIG)
    assert routes.webhook_secret() == sample.SHARED_SECRET

    bad = api.put(SETTINGS, json={"webhook_secret": "short-secret"})
    assert bad.status_code == 400 and "short-secret" not in bad.text

    clamped = api.put(SETTINGS, json={"interval_seconds": 5, "excluded_sources": [3, 3, -1]}).json()["config"]
    assert clamped["interval_seconds"] == 30 and clamped["excluded_sources"] == [3]

    cleared = api.put(SETTINGS, json={"clear_webhook_secret": True}).json()
    assert cleared["config"]["webhook_secret_configured"] is False and cleared["webhook_active"] is False
    assert _post(api, sample.webhook_payload()).status_code == 404


def test_settings_are_admin_only(api):  # noqa: F811
    api._c.cookies.clear()
    assert api.get(SETTINGS).status_code == 401
    assert api.post("/api/monitoring/meraki-alerts/poll").status_code == 401


def test_a_wrong_or_missing_secret_is_rejected_without_detail(api):  # noqa: F811
    _enable(api)
    wrong = _post(api, sample.webhook_payload(shared_secret="wrong-secret-wrong-secret"))
    assert wrong.status_code == 401 and wrong.json() == {"detail": "Unauthorized"}
    payload = sample.webhook_payload()
    payload.pop("sharedSecret")
    assert _post(api, payload).status_code == 401
    assert routes._STATUS["webhooks_rejected"] == 2 and routes._STATUS["last_webhook_at"] == ""


def test_oversized_and_non_json_bodies_are_rejected(api):  # noqa: F811
    _enable(api)
    big = sample.webhook_payload(alert_data={"pad": "x" * (routes.MAX_WEBHOOK_BODY_BYTES + 1)})
    assert _post(api, big).status_code == 413
    assert _post(api, "not json").status_code == 400
    assert _post(api, "[1, 2]").status_code == 400
    form = _post(api, json.dumps(sample.webhook_payload()), headers={"Content-Type": "text/plain"})
    assert form.status_code == 415


def test_a_webhook_from_an_unknown_organization_is_counted_and_ignored(api):  # noqa: F811
    _enable(api)
    resp = _post(api, sample.webhook_payload(org_id="123456789"))
    assert resp.status_code == 200 and resp.json() == {"ok": True}
    assert routes._STATUS["unknown_org_events"] == 1 and routes._STATUS["last_webhook_at"]
    api._c.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert api.get("/api/monitoring/meraki-alerts").json() == {"alerts": [], "total": 0, "sources": []}


def test_the_test_webhook_is_recorded_for_the_admin(api):  # noqa: F811
    _enable(api)
    assert _post(api, sample.webhook_test()).status_code == 200
    assert routes._STATUS["last_test_at"] and routes._STATUS["webhooks_accepted"] == 1
    api._c.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    status = api.get(SETTINGS).json()["status"]
    assert status["last_test_at"] and status["last_webhook_at"]
    assert api.get("/api/monitoring/meraki-alerts").json() == {"alerts": [], "total": 0, "sources": []}


def test_a_webhook_alert_is_stored_listed_and_cleared(api, notifications):  # noqa: F811
    created = api.post("/api/sources", json={"name": "Example Retail", "org_id": sample.ORG_ID, "api_key": "k"})
    assert created.status_code == 201, created.text
    _enable(api)
    assert _post(api, sample.webhook_payload()).status_code == 200
    api._c.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    body = api.get("/api/monitoring/meraki-alerts").json()
    listed = body["alerts"]
    assert len(listed) == 1 and listed[0]["seen_via"] == ["webhook"] and listed[0]["severity"] == "critical"
    org_ref = created.json()["org"]["id"]
    assert body["total"] == 1 and [s["org_ref"] for s in body["sources"]] == [org_ref]
    assert len(notifications) == 1
    # The search and the severity filter run on the server; the organizations stay listed.
    found = api.get("/api/monitoring/meraki-alerts", params={"q": sample.AP_NAME.upper(), "severity": "critical"})
    assert found.status_code == 200 and found.json()["total"] == 1
    missed = api.get("/api/monitoring/meraki-alerts", params={"q": "no such alert"}).json()
    assert missed["alerts"] == [] and missed["total"] == 0 and [s["org_ref"] for s in missed["sources"]] == [org_ref]
    assert api.get("/api/monitoring/meraki-alerts?severity=info").json()["alerts"] == []
    assert api.get("/api/monitoring/meraki-alerts?severity=urgent").status_code == 422
    assert api.get("/api/monitoring/meraki-alerts", params={"q": "x" * 201}).status_code == 422
    assert _post(api, sample.webhook_recovery()).status_code == 200
    api._c.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert api.get("/api/monitoring/meraki-alerts").json()["alerts"] == []
    assert len(api.get("/api/monitoring/meraki-alerts?include_resolved=true").json()["alerts"]) == 1


def test_webhook_deliveries_are_rate_limited_per_source_ip(api, monkeypatch):  # noqa: F811
    _enable(api)
    monkeypatch.setitem(state.API_RATE_LIMIT, "enabled", True)
    monkeypatch.setattr(app_module, "WEBHOOK_RATE_LIMIT_MAX", 2)
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    codes = [_post(api, sample.webhook_test()).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_poll_now_is_audited_and_reports_each_source(api, monkeypatch):  # noqa: F811
    created = api.post("/api/sources", json={"name": "Example Retail", "org_id": sample.ORG_ID, "api_key": "k"})
    assert created.status_code == 201
    monkeypatch.setattr(
        routes,
        "_TRANSPORT",
        _transport({sample.ORG_ID: httpx.Response(200, json=sample.sample_assurance_alerts())}, []),
    )
    resp = api.post("/api/monitoring/meraki-alerts/poll")
    assert resp.status_code == 200, resp.text
    assert resp.json()["polled"] == 1 and resp.json()["new"] == 3
    source = api.get(SETTINGS).json()["sources"][0]
    assert source["name"] == "Example Retail" and source["last_ok_at"] and source["last_error"] == ""


async def test_webhooks_reach_sources_that_are_not_polled(notifications):
    """A poll opt-out or a source without an API key still takes webhooks."""
    org = await _source(api_key="")
    state.MERAKI_ALERTS_CONFIG["excluded_sources"] = [org["id"]]
    result = await routes.process_webhook(sample.webhook_payload())
    assert result["new"] == 1
    (row,) = await db_module.list_meraki_alerts()
    assert row["org_ref"] == org["id"] and row["seen_via"] == ["webhook"]


async def test_the_poll_reuses_its_client_per_source_and_rebuilds_it_for_a_new_key(monkeypatch):
    org = await _source()
    built: list[routes.MerakiClient] = []

    class _Counting(routes.MerakiClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

    guarded: list[str] = []

    async def guard(url, label, error):
        guarded.append(url)

    monkeypatch.setattr(routes, "MerakiClient", _Counting)
    monkeypatch.setattr(routes, "guard_api_host", guard)
    monkeypatch.setattr(routes, "_TRANSPORT", _transport({sample.ORG_ID: httpx.Response(200, json=[])}, []))
    routes._POLL_CLIENTS.discard()
    try:
        await routes.poll_source(org)
        await routes.poll_source(org)
        assert len(built) == 1
        # The reused client's address is checked again on the second poll.
        assert guarded == ["https://api.meraki.com/api/v1"]

        await db_module.update_meraki_org(org["id"], api_key="k2")
        await routes.poll_source(org)
        assert len(built) == 2
        assert built[1]._api_key == "k2"
    finally:
        routes._POLL_CLIENTS.discard()


# ── Incident evidence ────────────────────────────────────────────────────────


def _walk_keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _walk_keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_keys(item)


def test_a_multi_device_assurance_alert_keeps_every_affected_resource_and_measurement():
    row = sample.assurance_alert()
    row["scope"] = {
        "devices": [
            {"serial": "QAAA-0001-AAAA", "name": "edge-a", "productType": "appliance", "order": 1},
            {"serial": "QAAA-0002-BBBB", "name": "edge-b", "productType": "appliance", "order": 2, "apiKey": "k1"},
        ],
        "peers": [{"networkId": "N_1", "name": "peer"}],
    }
    row["data"] = {"latency": {"value": 180, "unit": "ms"}, "nested": {"password": "pw", "loss": 2.5}}
    row["accessToken"] = "tok-123"
    event = alerts.from_assurance_alert(row, org_ref=5)
    detail = event["detail"]
    assert [r["serial"] for r in detail["resources"]] == ["QAAA-0001-AAAA", "QAAA-0002-BBBB"]
    assert detail["scope"]["peers"][0]["name"] == "peer"
    assert detail["extra"]["data"]["latency"] == {"value": 180, "unit": "ms"}
    assert detail["extra"]["data"]["nested"] == {"loss": 2.5}
    assert detail["timestamps"]["startedAt"] == event["started_at"]
    text = json.dumps(event)
    assert "tok-123" not in text and "pw" not in text and "k1" not in text


def test_a_no_device_assurance_alert_and_unknown_product_type_keep_their_evidence():
    row = {
        "id": "9",
        "type": "brand_new_thing",
        "title": "Something new",
        "deviceType": "quantumRouter",
        "network": {"id": "N_9", "name": "Lab"},
        "startedAt": "2026-11-10T08:00:00Z",
        "details": [{"name": "temp", "value": 91, "unit": "C"}],
    }
    event = alerts.from_assurance_alert(row, org_ref=5)
    assert event["product_type"] == "quantumRouter" and event["device_serial"] == ""
    assert event["key"] == "meraki:5:n:N_9:brand_new_thing"
    assert event["detail"]["resources"] == [] and event["detail"]["device_count"] == 0
    assert event["detail"]["extra"]["details"] == [{"name": "temp", "value": 91, "unit": "C"}]


def test_a_webhook_keeps_resources_units_and_unknown_fields_without_credentials():
    payload = sample.webhook_payload(
        alert_data={"threshold": 90, "unit": "percent", "client": {"authorization": "Bearer x", "mac": "aa"}},
    )
    payload.update(
        {"productType": "futureBox", "deviceMac": "00:11:22:33:44:55", "extraThing": {"apiKey": "abc", "n": 1}}
    )
    event = alerts.from_webhook(payload, org_ref=5)
    detail = event["detail"]
    assert event["product_type"] == "futureBox"
    assert detail["alert_data"] == {"threshold": 90, "unit": "percent", "client": {"mac": "aa"}}
    assert detail["resources"][0]["deviceMac"] == "00:11:22:33:44:55"
    assert detail["extra"]["extraThing"] == {"n": 1}
    assert detail["timestamps"]["occurredAt"] == event["started_at"]
    text = json.dumps(event)
    assert "Bearer" not in text and "abc" not in text and sample.SHARED_SECRET not in text


def test_a_webhook_without_a_device_or_alert_data_still_normalises():
    payload = {"alertTypeId": "mystery_event", "alertType": "Mystery", "networkId": "N_2", "alertData": ["x", 1]}
    event = alerts.from_webhook(payload, org_ref=5)
    assert event["key"] == "meraki:5:n:N_2:mystery_event" and event["detail"]["alert_data"] == ["x", 1]
    assert event["detail"]["resources"] == [{"networkId": "N_2"}]


def test_evidence_is_bounded_in_depth_width_text_and_size():
    deep = current = {}
    for _ in range(10):
        current["n"] = {}
        current = current["n"]
    out = alerts.sanitize(
        {"deep": deep, "long": "x" * 5000, "list": list(range(100)), "many": {str(i): i for i in range(100)}}
    )
    assert max(len(str(k)) for k in _walk_keys(out)) < 50
    assert len(out["long"]) < 400 and out["list"][-1] == {"truncated_items": 75} and len(out["list"]) == 26
    assert out["many"]["truncated_keys"] == 60
    secret_mix = alerts.sanitize({**{f"password{i}": "s" for i in range(10)}, **{f"k{i}": i for i in range(50)}})
    assert secret_mix["truncated_keys"] == 10 and not any(k.startswith("password") for k in secret_mix)
    assert "truncated" in json.dumps(out["deep"])
    huge = alerts.from_webhook(sample.webhook_payload(alert_data={f"k{i}": "y" * 290 for i in range(40)}), org_ref=5)
    data = huge["detail"]["alert_data"]
    assert 0 < len(json.dumps(data)) <= 4000 and data["truncated"] and len(data) > 1
    mixed = alerts.from_webhook(
        sample.webhook_payload(alert_data={"latency": 180, "unit": "ms", **{f"k{i}": "y" * 290 for i in range(40)}}),
        org_ref=5,
    )
    assert mixed["detail"]["alert_data"]["latency"] == 180 and mixed["detail"]["alert_data"]["unit"] == "ms"


def test_a_twenty_device_assurance_alert_keeps_its_first_devices_within_the_cap():
    row = sample.assurance_alert()
    row["scope"] = {
        "devices": [
            {
                "serial": f"QAAA-{i:04d}-AAAA",
                "name": f"edge-{i}",
                "productType": "appliance",
                "mac": "00:11:22:33:44:55",
                "lanIp": "192.0.2.10",
                "url": "https://example.com/" + "p" * 80,
                "order": i,
            }
            for i in range(25)
        ]
    }
    resources = alerts.from_assurance_alert(row, org_ref=5)["detail"]["resources"]
    assert isinstance(resources, list) and len(json.dumps(resources)) <= 4000
    assert resources[0]["serial"] == "QAAA-0000-AAAA" and "truncated_items" in resources[-1]


def test_numeric_measurements_with_credential_like_names_are_kept():
    kept = alerts.sanitize(
        {"sessionCount": 4, "tokens": 120, "snmp_communities": 2, "token_count": 0, "session_timeout_ms": 500}
    )
    assert kept == {
        "sessionCount": 4,
        "tokens": 120,
        "snmp_communities": 2,
        "token_count": 0,
        "session_timeout_ms": 500,
    }
    dropped = alerts.sanitize(
        {"token": 123456, "sessionId": 99, "communityString": "x", "tokens": "abc", "sessionCount": "abc", "apiKey": 5}
    )
    assert not {"token", "sessionId", "communityString", "tokens", "apiKey", "sessionCount"} & set(dropped)


# ── Evidence across deliveries ───────────────────────────────────────────────


async def _apply(*events: dict, now: str = T0) -> dict:
    return await db_module.apply_meraki_alert_events(list(events), now=now)


async def _stored(org_ref: int = 1, *, resolved: bool = True) -> list[dict]:
    return await db_module.list_meraki_alerts(include_resolved=resolved, org_ref=org_ref)


async def _detail(key: str, org_ref: int = 1) -> dict:
    (row,) = [r for r in await _stored(org_ref) if r["alert_key"] == key]
    return row["detail"]


async def _set_raw_detail(key: str, raw: str | None) -> None:
    db = await db_module.get_db()
    try:
        await db.execute("UPDATE meraki_alerts SET detail_json = ? WHERE alert_key = ?", (raw, key))
        await db.commit()
    finally:
        await db.close()


def _webhook_with(**alert_data) -> dict:
    return _webhook_event(1, sample.webhook_payload(alert_data=alert_data))


def test_merge_detail_keeps_stored_evidence_against_an_empty_update():
    from routes.db.alert_evidence import merge_detail

    stored = {"resources": [{"serial": "A"}], "alert_data": {"loss": 3}, "url": "https://x.example.com"}
    empty = {"resources": [], "alert_data": None, "url": "", "timestamps": {}, "extra": {}}
    assert merge_detail(stored, empty) == stored
    assert merge_detail(stored, {}) == stored
    assert merge_detail(stored, None) == stored


def test_merge_detail_adds_complementary_keys_and_is_the_same_on_a_retry():
    from routes.db.alert_evidence import merge_detail

    poll = {"resources": [{"serial": "A", "name": "ap-a"}], "device_count": 2, "scope": {"x": 1}}
    hook = {"resources": [{"serial": "A", "model": "M"}, {"serial": "B"}], "alert_data": {"loss": 3}, "device_count": 1}
    once = merge_detail(poll, hook)
    assert merge_detail(once, hook) == once
    assert merge_detail(once, poll) == once
    assert once["alert_data"] == {"loss": 3} and once["scope"] == {"x": 1}
    assert once["device_count"] == 2
    assert [r["serial"] for r in once["resources"]] == ["A", "B"]
    assert once["resources"][0] == {"serial": "A", "name": "ap-a", "model": "M"}
    # Either order holds the same evidence.
    other = merge_detail(hook, poll)
    assert {k: v for k, v in other.items() if k != "resources"} == {k: v for k, v in once.items() if k != "resources"}
    assert sorted(r["serial"] for r in other["resources"]) == ["A", "B"]


def test_merge_detail_never_replaces_evidence_with_a_marker_and_replaces_a_stored_marker():
    from routes.db.alert_evidence import merge_detail

    assert merge_detail({"alert_data": {"a": 1}}, {"alert_data": {"truncated": True, "size": 9000}}) == {
        "alert_data": {"a": 1}
    }
    assert merge_detail({"alert_data": {"truncated": True, "size": 9000}}, {"alert_data": {"a": 1}}) == {
        "alert_data": {"a": 1}
    }


def test_merge_detail_treats_old_or_damaged_rows_as_empty_and_keeps_the_new_evidence():
    from routes.db.alert_evidence import merge_detail, parse_detail

    new = {"resources": [{"serial": "A"}]}
    for raw in (None, "", "{}", "not json", "[]", "7", b"\xff", '"text"'):
        assert merge_detail(raw, new) == new
        assert parse_detail(raw) == {}
    assert merge_detail('{"device_count": 1, "dismissed": false, "url": ""}', new) == {
        "device_count": 1,
        "dismissed": False,
        "url": "",
        "resources": [{"serial": "A"}],
    }


def test_merge_detail_stays_bounded_over_many_distinct_resources():
    from routes.db.alert_evidence import merge_detail

    merged: dict = {}
    for n in range(80):
        merged = merge_detail(merged, {"resources": [{"serial": f"S{n:03}", "note": "x" * 40}]})
    assert len(merged["resources"]) == 26 and merged["resources"][-1]["truncated_items"] == 55
    assert len(json.dumps(merged)) < 16000


def test_retrying_a_delivery_naming_a_cut_device_does_not_count_it_again():
    from routes.db.alert_evidence import merge_detail

    merged: dict = {}
    for n in range(27):
        merged = merge_detail(merged, {"resources": [{"serial": f"S{n:03}"}]})
    assert merged["resources"][-1]["truncated_items"] == 2
    for _ in range(3):
        merged = merge_detail(merged, {"resources": [{"serial": "S026"}]})
        assert merged["resources"][-1]["truncated_items"] == 2 and len(merged["resources"]) == 26
    merged = merge_detail(merged, {"resources": [{"serial": "S099"}]})
    assert merged["resources"][-1]["truncated_items"] == 3


@pytest.mark.parametrize("poll_first", [True, False])
async def test_a_poll_and_a_webhook_keep_each_others_evidence_in_either_order(poll_first):
    poll = _poll_event(1)
    hook = _webhook_with(loss="12%")
    first, second = (poll, hook) if poll_first else (hook, poll)
    await _apply(first, now=T0)
    await _apply(second, now=T1)
    (row,) = await _stored()
    detail = row["detail"]
    assert row["occurrences"] >= 1 and row["seen_via"] == ["poll", "webhook"]
    assert detail["alert_data"] == {"loss": "12%"}
    assert detail["scope"] == poll["detail"]["scope"] and detail["device_type"] == "MR"
    assert detail["device_count"] == 1 and detail["url"]
    assert {r.get("serial") or r.get("deviceSerial") for r in detail["resources"]} == {sample.AP_SERIAL}
    assert {"startedAt", "occurredAt"} <= set(detail["timestamps"])


async def test_an_empty_update_never_replaces_richer_stored_evidence():
    await _apply(_webhook_with(loss="12%"), now=T0)
    before = await _detail(_webhook_event(1)["key"])
    bare = dict(_webhook_event(1), detail={"alert_data": None, "resources": [], "url": "", "timestamps": {}})
    await _apply(bare, now=T1)
    await _apply(dict(bare, detail={}), now=T2)
    await _apply(dict(bare, detail=None), now=T2)
    assert await _detail(bare["key"]) == before


async def test_a_retried_delivery_changes_no_evidence():
    event = _webhook_with(loss="12%")
    await _apply(event, now=T0)
    first = await _detail(event["key"])
    for now in (T1, T2):
        await _apply(event, now=now)
    assert await _detail(event["key"]) == first
    poll = _poll_event(1)
    await _apply(poll, now=T1)
    merged = await _detail(poll["key"])
    await _apply(poll, now=T2)
    assert await _detail(poll["key"]) == merged


async def test_distinct_affected_resources_of_one_alert_are_all_kept():
    first = _poll_event(
        1, alert_type="settings_changed", serial="", devices=[{"serial": "QAAA-0001-AAAA", "name": "a"}]
    )
    second = dict(first, detail=dict(first["detail"], resources=[{"serial": "QBBB-0002-BBBB", "name": "b"}]))
    assert first["key"] == second["key"]
    await _apply(first, now=T0)
    await _apply(second, now=T1)
    serials = {r["serial"] for r in (await _detail(first["key"]))["resources"]}
    assert serials == {"QAAA-0001-AAAA", "QBBB-0002-BBBB"}


async def test_two_events_for_one_alert_in_one_batch_merge_their_evidence():
    await _apply(_poll_event(1), _webhook_with(loss="12%"), now=T0)
    (row,) = await _stored()
    assert row["detail"]["alert_data"] == {"loss": "12%"} and row["detail"]["scope"]["applications"] == []


async def test_a_resolution_keeps_the_evidence_and_adds_its_own_without_overwriting():
    hook = _webhook_with(loss="12%")
    await _apply(hook, now=T0)
    close = dict(
        _poll_event(1, resolved_at="2026-11-10T09:00:00Z"),
        detail={"alert_data": {"loss": "0%", "note": "ok"}, "timestamps": {"resolvedAt": "2026-11-10 09:00:00"}},
    )
    await _apply(close, now=T1)
    (row,) = await _stored()
    assert row["status"] == "resolved"
    assert row["detail"]["alert_data"] == {"loss": "12%", "note": "ok"}
    assert row["detail"]["timestamps"]["resolvedAt"] == "2026-11-10 09:00:00"
    assert "occurredAt" in row["detail"]["timestamps"]


async def test_a_reopened_alert_starts_with_its_own_evidence_only():
    hook = _webhook_with(loss="12%")
    await _apply(hook, now=T0)
    await _apply(dict(hook, state="resolved", resolved_at=T1), now=T1)
    sparse = dict(hook, started_at=T2, detail={"alert_data": {"jitter": "9ms"}})
    result = await _apply(sparse, now=T2)
    assert result["reopened"] == 1
    detail = await _detail(hook["key"])
    assert detail == {"alert_data": {"jitter": "9ms"}}


async def test_a_resolved_alert_keeps_its_evidence_when_an_old_delivery_arrives():
    hook = _webhook_with(loss="12%")
    await _apply(hook, now=T0)
    await _apply(dict(hook, state="resolved", resolved_at=T1), now=T1)
    before = await _detail(hook["key"])
    late = await _apply(dict(hook, started_at=T0, detail={"alert_data": {"stale": 1}}), now=T2)
    assert late["reopened"] == 0 and await _detail(hook["key"]) == before


@pytest.mark.parametrize("stale_first", [True, False])
async def test_a_stale_delivery_batched_with_the_reopening_one_keeps_its_evidence_out(stale_first):
    hook = _webhook_with(loss="12%")
    await _apply(hook, now=T0)
    await _apply(dict(hook, state="resolved", resolved_at=T1), now=T1)
    stale = dict(hook, started_at=T0, detail={"alert_data": {"stale": 1}})
    fresh = dict(hook, started_at=T2, detail={"alert_data": {"jitter": "9ms"}})
    result = await _apply(*((stale, fresh) if stale_first else (fresh, stale)), now=T2)
    assert result["reopened"] == 1
    assert await _detail(hook["key"]) == {"alert_data": {"jitter": "9ms"}}


def test_merge_alert_events_keeps_a_stale_delivery_apart_from_the_reopening_one():
    from routes.db.vendor_alerts import merge_alert_events

    old = {"key": "k", "started_at": T0, "severity": "info", "detail": {"a": 1}}
    new = {"key": "k", "started_at": T2, "severity": "warning", "detail": {"b": 2}}
    twin = {"key": "k", "started_at": T2, "severity": "critical", "detail": {"c": 3}}
    assert merge_alert_events([new, old, twin], closed={"k": T1}) == [
        old,
        dict(new, severity="critical", detail={"b": 2, "c": 3}),
    ]
    # An alert that is open (or unknown) merges all its deliveries.
    (both,) = merge_alert_events([old, new])
    assert both["detail"] == {"a": 1, "b": 2}


@pytest.mark.parametrize(
    "raw",
    ["", "{}", "not json", "[]", '{"device_count": 1, "dismissed": false, "url": ""}',
     '{"alert_data": {"truncated": true, "size": 9000}, "url": ""}'],
)  # fmt: skip
async def test_a_row_stored_before_this_change_merges_and_lists(raw):
    poll = _poll_event(1)
    await _apply(poll, now=T0)
    await _set_raw_detail(poll["key"], raw)
    (listed,) = await _stored()
    assert isinstance(listed["detail"], dict)
    hook = _webhook_with(loss="12%")
    await _apply(hook, now=T1)
    detail = await _detail(poll["key"])
    assert detail["alert_data"] == {"loss": "12%"} and detail["resources"]
    # And a row with unreadable evidence still closes.
    await _set_raw_detail(poll["key"], raw)
    await _apply(dict(hook, state="resolved", resolved_at=T2), now=T2)
    assert (await _stored())[0]["status"] == "resolved"


def test_merge_detail_trims_inside_the_largest_entry_before_dropping_it():
    from routes.db.alert_evidence import merge_detail

    big = {"alert_data": {"title": "t"}, "resources": [{"serial": f"S{n:03}", "note": "x" * 700} for n in range(25)]}
    once = merge_detail(big, {"alert_data": {"title": "t"}, "extra": {"k": "y" * 5000}})
    assert len(json.dumps(once)) <= 16000
    assert once["alert_data"] == {"title": "t"} and "truncated" not in once
    assert once["resources"][0]["serial"] == "S000" and "truncated_items" in once["resources"][-1]
    assert once["extra"] == {"k": "y" * 5000}
    assert merge_detail(once, big) == once
