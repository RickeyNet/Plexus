"""An escalation is heard (``db.escalate_alert``).

* notice   - an escalation sends one ``escalated`` notice through the
             alert-created hook, with the new severity, the one before and
             the owning rule's channels; a second call to the same severity
             changes and sends nothing
* floor    - a channel whose severity floor dropped the warning hears the
             escalation to critical; the notice is kept on the alert's
             notice timeline as ``escalated``
* callers  - the escalation pass, the SLA warn-to-breach step and the IPAM
             fill alerts each send it once per escalation
* format   - the title, the webhook event and the card facts say escalated

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio

import netcontrol.ipam_snapshots as snapshots
import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring

GATEWAY_SUBNET = "192.0.2.0/28"  # 14 usable addresses


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    """The events handed to the alert-created hook."""
    events: list[dict] = []

    async def _hook(alert: dict) -> None:
        events.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    return events


async def _host(name: str = "edge-esc-1", ip: str = "192.0.2.20") -> int:
    await db_module.init_db()
    group_id = await db_module.create_group(f"grp-{name}")
    return await db_module.add_host(group_id, name, ip)


async def _alert(host_id: int, severity: str = "warning", **kw) -> int:
    return await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric=kw.pop("metric", "cpu"),
        message="CPU 95% on edge-esc-1",
        severity=severity,
        value=95.0,
        threshold=90.0,
        **kw,
    )


def _escalated(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("event") == "escalated"]


# ── notice ───────────────────────────────────────────────────────────────────


async def test_an_escalation_sends_one_escalated_notice(sent):
    host_id = await _host()
    alert_id = await _alert(host_id)
    assert [e.get("event") for e in sent] == [None]  # the raise

    assert await db_module.escalate_alert(alert_id, "critical") is True
    [notice] = _escalated(sent)
    assert notice["alert_id"] == alert_id and notice["host_id"] == host_id
    assert (notice["severity"], notice["previous_severity"]) == ("critical", "warning")
    assert notice["hostname"] == "edge-esc-1" and notice["metric"] == "cpu"
    assert notice["message"] == "CPU 95% on edge-esc-1"

    # Already critical and escalated: nothing changes, nothing is sent.
    assert await db_module.escalate_alert(alert_id, "critical") is False
    assert len(_escalated(sent)) == 1
    row = await db_module.get_monitoring_alert(alert_id)
    assert row["severity"] == "critical" and row["escalation_count"] == 1


async def test_the_notice_carries_the_new_text_and_the_rule_channels(sent):
    host_id = await _host()
    rule_id = await db_module.create_alert_rule(
        name="esc-rule", metric="cpu", operator=">", value=90.0, severity="warning", channel_ids='["pager"]'
    )
    alert_id = await _alert(host_id, rule_id=rule_id)
    assert await db_module.escalate_alert(alert_id, "critical", message="CPU 99% on edge-esc-1", value=99.0)
    [notice] = _escalated(sent)
    assert notice["channel_ids"] == '["pager"]' and notice["rule_id"] == rule_id
    assert (notice["message"], notice["value"]) == ("CPU 99% on edge-esc-1", 99.0)
    row = await db_module.get_monitoring_alert(alert_id)
    assert (row["message"], row["value"]) == ("CPU 99% on edge-esc-1", 99.0)


async def test_a_missing_alert_escalates_nothing(sent):
    await db_module.init_db()
    assert await db_module.escalate_alert(999_999, "critical") is False
    assert sent == []


# ── floor and timeline ───────────────────────────────────────────────────────


async def test_the_floor_is_checked_against_the_new_severity_and_the_notice_is_kept(monkeypatch):
    delivered: list[dict] = []

    async def _deliver(cfg, alert):
        delivered.append(alert)

    monkeypatch.setattr(nc, "deliver", _deliver)
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", nc.on_alert_created)
    pager = nc.sanitize_channel(
        {
            "id": "pager",
            "name": "On-call",
            "type": "webhook",
            "webhook_url": "https://example.com/p",
            "severity_floor": "critical",
        }
    )
    await nc.start_dispatcher([pager], default_channel_ids=["pager"])
    try:
        host_id = await _host()
        alert_id = await _alert(host_id)
        assert {s["id"]: s for s in nc.get_stats()}["pager"]["dropped_below_severity"] == 1

        assert await db_module.escalate_alert(alert_id, "critical")
        rows: list[dict] = []
        for _ in range(60):
            rows = await db_module.list_alert_notifications(alert_id)
            if rows:
                break
            await asyncio.sleep(0.05)
        assert [(r["channel_id"], r["event"], r["ok"]) for r in rows] == [("pager", "escalated", 1)]
        assert [(a["event"], a["severity"]) for a in delivered] == [("escalated", "critical")]
    finally:
        await nc.stop_dispatcher()


# ── callers ──────────────────────────────────────────────────────────────────


async def test_the_escalation_pass_notifies_once(sent, monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "escalation_after_minutes", 30)
    host_id = await _host()
    alert_id = await _alert(host_id)
    conn = await db_module.get_db()
    try:
        await conn.execute("UPDATE monitoring_alerts SET created_at = datetime('now', '-40 minutes')")
        await conn.commit()
    finally:
        await conn.close()

    assert await monitoring._run_alert_escalation() == 1
    assert await monitoring._run_alert_escalation() == 0
    assert [(e["alert_id"], e["severity"], e["previous_severity"]) for e in _escalated(sent)] == [
        (alert_id, "critical", "warning")
    ]


async def test_an_sla_warning_turning_into_a_breach_notifies_once(sent):
    host_id = await _host("sla-esc-1", "192.0.2.21")
    target = {"id": 7, "name": "Edge latency", "metric": "latency", "target_value": 10.0, "warning_value": 50.0}
    host = {"host_id": host_id, "hostname": "sla-esc-1"}
    alert_id = await monitoring._raise_sla_alert(target, host, "warn", 20.0, 30)
    assert _escalated(sent) == []

    assert await monitoring._raise_sla_alert(target, host, "breach", 80.0, 30) == alert_id
    assert await monitoring._raise_sla_alert(target, host, "breach", 85.0, 30) == alert_id
    [notice] = _escalated(sent)
    assert (notice["alert_id"], notice["severity"], notice["previous_severity"]) == (alert_id, "critical", "warning")
    assert notice["metric"] == "sla_latency" and notice["value"] == 80.0


async def test_an_ipam_fill_warning_turning_critical_notifies_once(sent, monkeypatch):
    monkeypatch.setattr(state, "IPAM_SNAPSHOT_CONFIG", dict(state.IPAM_SNAPSHOT_DEFAULTS))
    channel_only: list[dict] = []

    async def _channels(event: dict) -> None:
        channel_only.append(event)

    monkeypatch.setattr(nc, "on_alert_created", _channels)
    host_id = await _host("gw-esc-1", "203.0.113.30")
    assert await db_module.replace_host_bindings(
        host_id,
        [
            {
                "interface": "Vlan30",
                "interface_key": "vlan30",
                "address": "192.0.2.1",
                "prefix_length": 28,
                "network": GATEWAY_SUBNET,
                "vrf_name": "",
                "role": "primary",
                "protocol": "ipv4",
                "svi_vid": 30,
            }
        ],
        {},
    )

    def _row(used: int) -> dict:
        return {"subnet": GATEWAY_SUBNET, "vrf_name": "", "total": 14, "used": used, "inferred": False}

    assert (await snapshots.evaluate_fill_alerts([_row(12)], complete=True))["raised"] == 1
    [raised] = [e for e in sent if e["metric"] == snapshots.METRIC]
    assert raised["severity"] == "warning"

    assert (await snapshots.evaluate_fill_alerts([_row(13)], complete=True))["escalated"] == 1
    assert (await snapshots.evaluate_fill_alerts([_row(13)], complete=True))["escalated"] == 0
    [notice] = _escalated(sent)
    assert (notice["alert_id"], notice["severity"], notice["previous_severity"]) == (
        raised["alert_id"],
        "critical",
        "warning",
    )
    assert GATEWAY_SUBNET in notice["message"]
    # The stored alert's notice replaces the old channel-only delivery.
    assert channel_only == []
    row = await db_module.get_monitoring_alert(raised["alert_id"])
    assert row["severity"] == "critical" and row["escalation_count"] == 1


# ── format ───────────────────────────────────────────────────────────────────


def test_the_formatters_say_escalated():
    notice = {
        "event": "escalated",
        "alert_id": 1,
        "host_id": 2,
        "hostname": "edge-esc-1",
        "metric": "cpu",
        "severity": "critical",
        "previous_severity": "warning",
    }
    assert nc.alert_summary(notice) == "[Plexus][ESCALATED CRITICAL] edge-esc-1: cpu"
    body = nc.format_webhook(notice)
    assert (body["event"], body["previous_severity"]) == ("monitoring.alert.escalated", "warning")
    assert ("State", "Escalated from warning") in nc.alert_facts(notice)
    assert nc.format_webhook({**notice, "event": None})["event"] == "monitoring.alert"
