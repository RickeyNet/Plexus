"""One summary instead of one notice each when a collection of one source
finds many things newly down (``topology_availability.record_snapshot_states``,
``notification_channels.queue_down_summary``)."""

from __future__ import annotations

import asyncio
import json

import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db
from netcontrol.integrations.availability import EntityState
from netcontrol.routes import notification_channels as nc

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
T2 = "2026-01-03 00:00:00"
LIMIT = 4


@pytest.fixture(autouse=True)
async def _dispatcher(monkeypatch):
    await nc.stop_dispatcher()
    await db.init_db()
    monkeypatch.setattr(nc, "_down_summary_limit", LIMIT)
    monkeypatch.setattr(nc, "_default_channel_ids", [])
    monkeypatch.setattr(nc, "_routes", [])
    # As the app wires it: a new alert sends its notice unless told not to.
    db.set_alert_created_hook(nc.on_alert_created)
    yield
    db.set_alert_created_hook(None)
    await nc.stop_dispatcher()


def _idle_channel(cid: str = "w", url: str = "http://127.0.0.1:9/hook", **extra) -> nc.ChannelRuntime:
    """A running channel whose sender is not started: notices stay stored."""
    cfg = nc.sanitize_channel({"id": cid, "type": "webhook", "webhook_url": url, **extra})
    rt = nc.ChannelRuntime(config=cfg)
    nc._channels[cid] = rt
    nc._default_channel_ids.append(cid)
    return rt


def _collect(monkeypatch, states: list[str], host_id: int | None = None):
    """A collection of ``states``: a device on ``host_id`` first when given,
    then uplinks with no inventory device, over two sites."""

    def _extract(provider, org_ref, snapshot):
        return [
            EntityState(
                provider=provider,
                org_ref=org_ref,
                entity_type="device" if host_id and i == 0 else "uplink",
                entity_id=f"e{i}",
                name=f"thing-{i}",
                state=state,
                site="Branch A" if i % 2 == 0 else "Branch B",
                host_id=host_id if i == 0 else None,
            )
            for i, state in enumerate(states)
        ]

    monkeypatch.setattr(tracking, "extract_entity_states", _extract)


async def _outage(monkeypatch, count: int, host_id: int | None = None) -> dict:
    snapshot = {"org": {"name": "Example Org"}}
    _collect(monkeypatch, ["up"] * count, host_id)
    await tracking.record_snapshot_states("meraki", 3, snapshot, now=T0)
    _collect(monkeypatch, ["down"] * count, host_id)
    return await tracking.record_snapshot_states("meraki", 3, snapshot, now=T1)


async def _outbox(channel: str = "w") -> list[dict]:
    rows = await db.claim_notification_outbox(channel, 100, "test", 60)
    await db.release_notification_outbox("test")
    return [json.loads(r["payload"]) for r in rows]


async def _alerts() -> list[dict]:
    return await db.get_monitoring_alerts(dedup_key="topo:meraki:3", limit=None)


async def _host() -> int:
    return await db.add_host(await db.create_group("summary-grp"), "summary-sw1", "192.0.2.40")


async def test_below_the_limit_each_thing_sends_its_own_notice(monkeypatch):
    _idle_channel()
    result = await _outage(monkeypatch, LIMIT - 1)
    assert result["alerted"] == LIMIT - 1
    notices = await _outbox()
    assert [n.get("event") for n in notices] == [None] * (LIMIT - 1)
    assert await _alerts() == []  # no inventory device: a notice only, as before


@pytest.mark.parametrize("count", [LIMIT, LIMIT + 3])
async def test_from_the_limit_one_summary_and_every_alert_stored(monkeypatch, count):
    _idle_channel()
    result = await _outage(monkeypatch, count)
    assert result["alerted"] == count
    (notice,) = await _outbox()
    assert notice["event"] == "down_summary"
    assert notice["summary_count"] == count
    assert notice["summary_by_type"] == {"Uplink": count}
    assert sum(notice["summary_by_site"].values()) == count
    assert set(notice["summary_by_site"]) == {"Branch A", "Branch B"}
    assert nc.alert_summary(notice) == f"[Plexus][CRITICAL] Meraki (Example Org): {count} newly down"
    assert "/monitoring/alerts?subject_kind=source&subject_ref=meraki%3A3" in notice["message"]
    assert nc.format_webhook(notice)["event"] == "monitoring.down_summary"
    assert len(await _alerts()) == count

    # Recovery closes the stored alerts as quietly as before they were stored.
    _collect(monkeypatch, ["up"] * count)
    await tracking.record_snapshot_states("meraki", 3, {}, now=T2)
    assert {a["state"] for a in await _alerts()} == {"resolved"}
    assert len(await _outbox()) == 1


async def test_critical_alert_on_an_inventory_device_keeps_its_notice(monkeypatch):
    _idle_channel()
    host_id = await _host()
    await _outage(monkeypatch, LIMIT, host_id)
    notices = await _outbox()
    summary = next(n for n in notices if n.get("event") == "down_summary")
    (own,) = [n for n in notices if n is not summary]
    assert own["host_id"] == host_id and own["severity"] == "critical"
    assert summary["summary_count"] == LIMIT
    assert summary["summary_by_type"] == {"Uplink": LIMIT - 1, "Device": 1}
    assert "also sent on their own: 1" in summary["message"]


async def test_limit_zero_turns_summaries_off(monkeypatch):
    monkeypatch.setattr(nc, "_down_summary_limit", 0)
    _idle_channel()
    await _outage(monkeypatch, LIMIT + 1)
    assert len(await _outbox()) == LIMIT + 1


async def test_a_channel_nothing_routes_to_gets_no_summary(monkeypatch):
    _idle_channel()
    unrouted = _idle_channel("other")
    nc._default_channel_ids.remove("other")
    await _outage(monkeypatch, LIMIT)
    assert len(await _outbox()) == 1
    assert await _outbox(unrouted.config.id) == []  # no rule or default sends to it


async def test_a_channel_below_its_severity_floor_gets_no_summary():
    takes = _idle_channel()
    above = _idle_channel("other", severity_floor="critical")
    alerts = [
        {"dedup_key": f"topo:meraki:3:e{i}", "severity": "warning", "type_label": "Uplink", "site": "Branch A"}
        for i in range(LIMIT)
    ]
    woken = await nc.queue_down_summary("Meraki (Example Org)", "meraki:3", alerts, alerts, "/monitoring/alerts")
    assert woken == [takes]
    (notice,) = await _outbox()
    assert notice["summary_count"] == LIMIT
    assert await _outbox(above.config.id) == []
    assert above.dropped_below_severity == LIMIT
    assert takes.dropped_below_severity == 0


async def test_summary_is_stored_before_the_alerts_so_a_restart_keeps_it(monkeypatch):
    _idle_channel()

    async def _stopped(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(tracking, "_raise_alert", _stopped)
    with pytest.raises(asyncio.CancelledError):
        await _outage(monkeypatch, LIMIT)
    (notice,) = await _outbox()
    assert notice["event"] == "down_summary"


async def test_unreachable_channel_keeps_the_alerts_and_says_so_on_each(monkeypatch):
    rt = _idle_channel(max_retries=0)

    async def _refused(cfg, alert, attachments=None):
        raise OSError("connection refused")

    monkeypatch.setattr(nc, "deliver", _refused)
    await _outage(monkeypatch, LIMIT)
    rt.task = asyncio.create_task(nc._channel_loop(rt))
    alerts = await _alerts()
    assert len(alerts) == LIMIT
    for _ in range(200):
        history = [await db.list_alert_notifications(int(a["id"])) for a in alerts]
        if all(history):
            break
        await asyncio.sleep(0.02)
    for entries in history:
        (entry,) = entries
        assert not entry["ok"] and "connection refused" in entry["error"]
    assert await _outbox() == []
    assert rt.delivery_failures == 1


async def test_source_filter_lists_the_alerts_of_that_source_only():
    from netcontrol.routes.monitoring import _alert_subject_filter

    assert await _alert_subject_filter("source", "meraki:3") == {"dedup_key": "topo:meraki:3"}
    for ref in ("meraki", "meraki:", ":3", "Meraki:3", "me_raki:3", "m\u00e9raki:3", "meraki:x", "meraki:3:4"):
        assert await _alert_subject_filter("source", ref) == {"dedup_keys": []}, ref


def test_stored_limit_is_read_with_its_default():
    assert nc.down_summary_limit_of(None) == nc.DEFAULT_DOWN_SUMMARY_LIMIT == 10
    assert nc.down_summary_limit_of(0) == 0
    assert nc.down_summary_limit_of("25") == 25
