"""The reason in a Meraki notification: what Meraki reports, the resource it
is about, then labelled readings with units and when it started. Vendor
alerts and topology availability alerts; late or absent detail; the
recovery notice; and no second notification when detail arrives later."""

from __future__ import annotations

import json

import netcontrol.routes.meraki_alerts as routes
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.db.monitoring as db_monitoring
from netcontrol.integrations.meraki import alerts, alerts_sample as sample, incident_match as im
from netcontrol.integrations.meraki.notice import observations

from test_meraki_alerts import _clean, _poll_event, _source, _webhook_event  # noqa: F401 - _clean is autouse


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    return events


@pytest.fixture
def resolved(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _capture)
    return events


def _payload(**data):
    return sample.webhook_payload(alert_data=data or None)


async def test_a_vendor_alert_leads_with_the_condition_then_labelled_readings(notifications):
    org = await _source()
    await routes.ingest([_webhook_event(org["id"], _payload(duration=300, packetLossPct=12.5))])
    (event,) = notifications
    head, _, tail = event["message"].partition(". ")
    assert head.startswith("Meraki Example: APs went down") and sample.AP_NAME in head
    assert "Duration: 300" in tail and "Packet loss pct: 12.5%" in tail
    # Meraki does not state the unit of a bare duration, so none is guessed.
    assert "Duration: 300 s" not in tail
    assert tail.endswith("; Since: 2026-11-10 08:14 UTC")


async def test_absent_detail_leaves_just_the_headline(notifications):
    org = await _source()
    await routes.ingest([_webhook_event(org["id"], sample.webhook_payload())])
    (event,) = notifications
    assert ". " not in event["message"].split(")", 1)[-1]
    assert observations({}) == "" and observations({"detail": "junk", "detail_json": "{broken"}) == ""
    assert observations({"detail": {"alert_data": {"mac": "x", "url": "y", "ok": True}}}) == ""


async def test_late_detail_does_not_page_again(notifications):
    org = await _source()
    await routes.ingest([_poll_event(org["id"])])
    again = await routes.ingest([_webhook_event(org["id"], _payload(duration=300))])
    assert again["alerted"] == 0 and len(notifications) == 1


async def test_many_affected_devices_are_counted_and_named(notifications):
    org = await _source()
    devices = [{"serial": f"Q2XX-0000-{i:04d}", "name": f"ap-{i}", "productType": "wireless"} for i in range(6)]
    event = alerts.from_assurance_alert(sample.assurance_alert(devices=devices), org_ref=org["id"])
    assert event
    await routes.ingest([event])
    (note,) = notifications
    assert "Affected: 6 devices: ap-0, ap-1, ap-2 (+3 more)" in note["message"]


async def test_the_recovery_notice_keeps_the_reason(notifications, resolved):
    org = await _source()
    await routes.ingest([_webhook_event(org["id"], _payload(duration=300))])
    await routes.ingest([_webhook_event(org["id"], sample.webhook_recovery())])
    (done,) = resolved
    assert done["event"] == "resolved" and "Duration: 300" in done["message"]
    assert done["message"] == notifications[0]["message"]


def test_a_topology_alert_names_meraki_reading_and_when():
    row = {
        "alert_key": "k",
        "title": "High packet loss",
        "match": "resource",
        "started_at": "2026-11-10 07:55:00",
        "detail": {"alert_data": {"latencyMs": 180, "loss": "12%"}},
    }
    text = im.summary_text({"matches": [row], "ambiguous": False})
    assert text == ". Meraki reports: High packet loss. Latency ms: 180 ms; Loss: 12%; Since: 2026-11-10 07:55 UTC"
    # Late or absent detail: only the condition.
    bare = {**row, "detail": {}}
    assert im.summary_text({"matches": [bare], "ambiguous": False}) == ". Meraki reports: High packet loss"
    assert json.dumps(observations(row))


async def test_a_field_that_only_ends_in_id_letters_is_still_shown():
    detail = {"alert_data": {"ssid": "Guest-Example", "networkId": "N_1", "apiKey": "k", "device_id": "7"}}
    assert observations({"detail": detail}) == "Ssid: Guest-Example"
