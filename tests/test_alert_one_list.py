"""The one Alerts list and the alert page's timeline (MC-08).

* source    - the Source filter keeps the alerts raised on a device itself,
              about a probe or path test, by an integration or by a Cato
              check; the count and "acknowledge all matching" narrow alike
* notices   - every notice a channel sends for a stored alert is kept,
              delivered or given up on (with the error), and goes with the
              alert; an alert id that is not a stored alert keeps nothing
* migration - 0192 makes the table on a database that lacks it, twice
* page      - GET /api/monitoring/alerts/{id} returns the notices, oldest first;
              a delivery error to admins only
"""

from __future__ import annotations

import asyncio
import importlib

import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring

from mcp_helpers import admin_client


@pytest.fixture(autouse=True)
async def _quiet_hooks(monkeypatch):
    """No notification engine behind the alerts these tests store."""

    async def _none(alert: dict) -> None:
        return None

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _none)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _none)
    await nc.stop_dispatcher()
    yield
    await nc.stop_dispatcher()


async def _alerts_by_source() -> dict[str, int]:
    """One invented alert of each kind the Source filter tells apart."""
    await db.init_db()
    host = await db.add_host(await db.create_group("src-site"), "edge-src", "192.0.2.40")
    made = {
        "device": await db.create_monitoring_alert(host, None, "threshold", "cpu", "cpu high", dedup_key="d:cpu"),
        "meraki": await db.create_monitoring_alert(
            host,
            None,
            "meraki_alert",
            "meraki wireless",
            "AP down",
            dedup_key="d:meraki",
            subject_kind="vendor_alert",
            subject_ref="meraki:k1",
            subject_name="ap-1",
        ),
        "cato-egress": await db.create_monitoring_alert(
            host, None, "cato_egress", "cato egress", "rule admits", dedup_key="d:egress"
        ),
        "topology": await db.create_monitoring_alert(
            host, None, "topology", "topology site", "down", dedup_key="d:topo"
        ),
        "probe": await db.create_monitoring_alert(
            None,
            None,
            "synthetic_probe",
            "probe_down",
            "portal down",
            dedup_key="d:probe",
            subject_kind="probe",
            subject_ref="5",
            subject_name="Portal",
        ),
        "path_test": await db.create_monitoring_alert(
            None,
            None,
            "path_test",
            "path_unreachable",
            "no path",
            dedup_key="d:path",
            subject_kind="path_test",
            subject_ref="3",
            subject_name="to dc",
        ),
    }
    return made


async def test_the_source_filter_keeps_each_kind_of_alert():
    made = await _alerts_by_source()

    async def ids(source: str) -> set[int]:
        rows = await db.get_monitoring_alerts(source=source)
        assert await db.count_monitoring_alerts(source=source) == len(rows)
        return {int(r["id"]) for r in rows}

    assert await ids("device") == {made["device"]}
    assert await ids("probe") == {made["probe"]}
    assert await ids("path_test") == {made["path_test"]}
    assert await ids("cato-egress") == {made["cato-egress"]}
    assert await ids("cato-shared-hosts") == set()
    # An integration: its metric prefix (the egress check's alerts are Cato's too).
    assert await ids("meraki") == {made["meraki"]}
    assert await ids("cato") == {made["cato-egress"]}
    assert await ids("topology") == {made["topology"]}
    assert await ids("") == set(made.values())


async def test_acknowledge_matching_takes_the_same_source():
    made = await _alerts_by_source()
    assert (await db.acknowledge_matching_alerts("tester", source="probe"))[0] == 1
    assert {int(r["id"]) for r in await db.get_monitoring_alerts(acknowledged=False)} == set(made.values()) - {
        made["probe"]
    }


async def test_each_notice_is_kept_on_its_alert_and_goes_with_it():
    made = await _alerts_by_source()
    alert_id = made["device"]
    await db.record_alert_notification(
        alert_id, channel_id="c1", channel_name="NOC email", channel_type="email", event="raised", ok=True, attempts=1
    )
    await db.record_alert_notification(
        alert_id,
        channel_id="c2",
        channel_name="On-call",
        channel_type="pagerduty",
        event="raised",
        ok=False,
        attempts=3,
        error="HTTP 503",
    )
    # An id that is no stored alert keeps nothing.
    await db.record_alert_notification(
        999_999, channel_id="c1", channel_name="x", channel_type="email", event="raised", ok=True, attempts=1
    )
    rows = await db.list_alert_notifications(alert_id)
    assert [(r["channel_name"], r["ok"], r["attempts"], r["error"]) for r in rows] == [
        ("NOC email", 1, 1, ""),
        ("On-call", 0, 3, "HTTP 503"),
    ]
    assert rows[0]["sent_at"]
    assert await db.list_alert_notifications(999_999) == []
    # Removed with the alert (retention deletes alerts by age).
    await db.remove_host(int((await db.get_monitoring_alert(alert_id))["host_id"]))
    assert await db.list_alert_notifications(alert_id) == []


async def test_a_channel_records_what_it_delivered_and_what_it_gave_up_on(monkeypatch):
    made = await _alerts_by_source()
    calls = {"n": 0}

    async def deliver(cfg, alert):
        calls["n"] += 1
        if cfg.id == "bad":
            raise RuntimeError("refused")

    monkeypatch.setattr(nc, "deliver", deliver)
    good = nc.sanitize_channel(
        {"id": "good", "name": "NOC hook", "type": "webhook", "webhook_url": "https://example.com/h"}
    )
    bad = nc.sanitize_channel(
        {
            "id": "bad",
            "name": "Pager hook",
            "type": "webhook",
            "webhook_url": "https://example.com/p",
            "max_retries": 1,
            "backoff_base": 0.05,
            "backoff_cap": 0.05,
        }
    )
    await nc.start_dispatcher([good, bad], default_channel_ids=["good", "bad"])
    await nc.on_alert_created({"alert_id": made["probe"], "severity": "critical", "channel_ids": ""})
    await nc.on_alert_resolved({"alert_id": made["probe"], "severity": "critical", "channel_ids": ""})
    # A notice with no stored alert (a Cato check finding on no host) keeps nothing.
    await nc.on_alert_created({"alert_id": "cato_egress:k", "severity": "critical", "channel_ids": ""})

    async def _settled() -> list[dict]:
        for _ in range(60):
            rows = await db.list_alert_notifications(made["probe"])
            if len(rows) >= 4:
                return rows
            await asyncio.sleep(0.05)
        return await db.list_alert_notifications(made["probe"])

    rows = await _settled()
    got = sorted((r["channel_id"], r["event"], r["ok"], r["attempts"]) for r in rows)
    assert got == [
        ("bad", "raised", 0, 2),
        ("bad", "resolved", 0, 2),
        ("good", "raised", 1, 1),
        ("good", "resolved", 1, 1),
    ]
    assert all(r["error"] for r in rows if r["channel_id"] == "bad")


async def test_migration_0192_makes_the_table_once():
    await db.init_db()
    conn = await db.get_db()
    try:
        await conn.execute("DROP TABLE IF EXISTS monitoring_alert_notifications")
        await conn.commit()
        migration = importlib.import_module("routes.migrations.0192_alert_notifications")
        await migration.up(conn)
        await migration.up(conn)
        cursor = await conn.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'monitoring_alert_notifications' ORDER BY indexname"
        )
        names = [r[0] for r in await cursor.fetchall()]
    finally:
        await conn.close()
    assert "idx_monitoring_alert_notifications_alert" in names


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


def test_the_alert_page_returns_its_notices(admin):
    made = asyncio.run(_alerts_by_source())
    asyncio.run(
        db.record_alert_notification(
            made["path_test"],
            channel_id="c1",
            channel_name="NOC email",
            channel_type="email",
            event="raised",
            ok=True,
            attempts=1,
        )
    )
    body = admin.get(f"/api/monitoring/alerts/{made['path_test']}").json()
    assert [n["channel_name"] for n in body["notifications"]] == ["NOC email"]
    assert admin.get(f"/api/monitoring/alerts/{made['device']}").json()["notifications"] == []
    listed = admin.get("/api/monitoring/alerts?source=path_test&with_total=true").json()
    assert listed["total"] == 1 and listed["alerts"][0]["id"] == made["path_test"]


def test_only_an_admin_reads_why_a_notice_failed(admin):
    """A delivery error names the channel's endpoint, which only admins read
    (the notification channel routes are admin-only): a monitoring reader
    sees the notice failed, not why."""
    from mcp_helpers import user_client

    made = asyncio.run(_alerts_by_source())
    asyncio.run(
        db.record_alert_notification(
            made["device"],
            channel_id="c2",
            channel_name="Ops hook",
            channel_type="webhook",
            event="raised",
            ok=False,
            attempts=3,
            error="connect to hooks.example.com failed",
        )
    )
    url = f"/api/monitoring/alerts/{made['device']}"
    assert admin.get(url).json()["notifications"][0]["error"] == "connect to hooks.example.com failed"
    reader = user_client(admin, "notice-reader", features=["monitoring"])
    notice = reader.get(url).json()["notifications"][0]
    assert notice["error"] == "" and notice["ok"] in (False, 0) and notice["channel_name"] == "Ops hook"
