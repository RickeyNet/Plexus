"""Alerts whose subject is not an inventory host (MC-07, migration 0191;
services and integration entities, MP-03).

* migration  - 0191 upgrades the previous ``monitoring_alerts`` shape: host_id
               nullable, subject columns, the host-or-subject check
* store      - create needs a host or a known subject; a hostless alert is
               listed, counted, searched and resolved; host-only readers
               (topology overlay, host health) leave it out
* notices    - a resolve by an alert's source sends one recovery notice, host
               alerts included (named by the host, routed to the rule's
               channels), formatted as such by every channel; a mute, a rule
               removed and an entity gone send none
* vendor     - a feed entry no host matched raises, resolves and notifies; a
               mute closes it without a notice
* scope      - each subject kind: unrestricted callers read, list and
               acknowledge a hostless alert; a scoped caller gets 404, an
               empty list and nothing acknowledged; an alert of a subject on a
               host follows that host; a service alert is read by whoever
               reads the service (every member on a readable host)
"""

from __future__ import annotations

import asyncio
import importlib

import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import netcontrol.routes.topology_availability as tracking
import netcontrol.routes.vendor_alerts as feeds
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol.integrations.cato import sample

import pg_raw
from mcp_helpers import admin_client, user_client
from test_cato_alerts import _alerts, _source

SUBJECTS = {
    "probe": ("synthetic_probe", "probe_down", "probe:{ref}:down", "Portal"),
    "path_test": ("path_test", "path_unreachable", "pathtest:{ref}:unreachable", "to dc"),
    "vendor_alert": ("vendor_alert", "cato Disconnected", "vendor_alert:cato:9:site:{ref}", "Branch-Example"),
    "entity": ("sla_breach", "sla_latency", "sla:topo:1:meraki:9:uplink:{ref}", "Uplink wan1 (Meraki)"),
}


@pytest.fixture(autouse=True)
def _hooks(monkeypatch):
    """Record the alert-created and alert-resolved hooks."""
    sent: dict[str, list[dict]] = {"created": [], "resolved": []}

    async def _created(alert: dict) -> None:
        sent["created"].append(alert)

    async def _resolved(alert: dict) -> None:
        sent["resolved"].append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _created)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    return sent


async def _hostless(kind: str, ref: str = "7", host_id: int | None = None) -> int:
    alert_type, metric, key, name = SUBJECTS[kind]
    return await db.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type=alert_type,
        metric=metric,
        message=f"{name} is down",
        severity="critical",
        dedup_key=key.format(ref=ref),
        subject_kind=kind,
        subject_ref=ref,
        subject_name=name,
    )


# ── Migration ────────────────────────────────────────────────────────────────


async def test_migration_0191_upgrades_the_previous_shape():
    await db.init_db()
    group = await db.create_group("mig-site")
    host = await db.add_host(group, "edge-1", "192.0.2.21")
    # The table as it was before 0191, holding one alert.
    await pg_raw.execute("DROP INDEX IF EXISTS idx_monitoring_alerts_subject")
    await pg_raw.execute("ALTER TABLE monitoring_alerts DROP CONSTRAINT IF EXISTS ck_monitoring_alerts_host_or_subject")
    for column in ("subject_kind", "subject_ref", "subject_name"):
        await pg_raw.execute(f"ALTER TABLE monitoring_alerts DROP COLUMN IF EXISTS {column}")
    await pg_raw.execute("ALTER TABLE monitoring_alerts ALTER COLUMN host_id SET NOT NULL")
    await pg_raw.execute(
        "INSERT INTO monitoring_alerts (host_id, alert_type, metric, message) VALUES ($1, 'threshold', 'cpu', 'old')",
        host,
    )
    migration = importlib.import_module("routes.migrations.0191_hostless_alerts")
    assert migration.VERSION == 191
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)  # again: nothing changes
    finally:
        await conn.close()
    (old,) = await pg_raw.fetch("SELECT host_id, subject_kind, subject_ref, subject_name FROM monitoring_alerts")
    assert dict(old) == {"host_id": host, "subject_kind": "", "subject_ref": "", "subject_name": ""}
    nullable = await pg_raw.fetchval(
        "SELECT is_nullable FROM information_schema.columns WHERE table_name = 'monitoring_alerts' AND column_name = 'host_id'"
    )
    assert nullable == "YES"
    assert await _hostless("probe") > 0
    # About nothing at all: refused by the check, not only by the code.
    with pytest.raises(Exception, match="ck_monitoring_alerts_host_or_subject"):
        await pg_raw.execute("INSERT INTO monitoring_alerts (host_id, metric) VALUES (NULL, 'cpu')")
    indexes = await pg_raw.fetch("SELECT indexname FROM pg_indexes WHERE tablename = 'monitoring_alerts'")
    assert "idx_monitoring_alerts_subject" in {r["indexname"] for r in indexes}


# ── Store ────────────────────────────────────────────────────────────────────


async def test_an_alert_needs_a_host_or_a_known_subject():
    await db.init_db()
    with pytest.raises(ValueError, match="host or a subject"):
        await db.create_monitoring_alert(None, None, "threshold", "cpu", "m")
    with pytest.raises(ValueError, match="subject kind"):
        await db.create_monitoring_alert(None, None, "x", "m", "m", subject_kind="nonsense", subject_ref="1")


@pytest.mark.parametrize("kind", sorted(SUBJECTS))
async def test_each_subject_kind_raises_lists_and_resolves(kind, _hooks):
    await db.init_db()
    alert_id = await _hostless(kind)
    again = await _hostless(kind)
    assert again == alert_id  # the open alert of the key counts the occurrence
    (created,) = _hooks["created"]
    assert created["host_id"] is None and created["subject_kind"] == kind and created["hostname"] == SUBJECTS[kind][3]

    (row,) = await db.get_monitoring_alerts(acknowledged=False)
    assert row["id"] == alert_id and row["host_id"] is None and row["hostname"] is None
    assert (row["subject_kind"], row["subject_ref"], row["subject_name"]) == (kind, "7", SUBJECTS[kind][3])
    assert row["occurrence_count"] == 2
    assert await db.count_monitoring_alerts(acknowledged=False) == 1
    assert [a["id"] for a in await db.get_monitoring_alerts(search=SUBJECTS[kind][3])] == [alert_id]
    assert (await db.get_monitoring_alert(alert_id))["subject_kind"] == kind
    assert (await db.get_monitoring_summary())["open_alerts"] == 1
    # A scoped reader's query keeps no alert without a host.
    assert await db.get_monitoring_alerts(group_ids=[1]) == []
    assert await db.count_monitoring_alerts(group_ids=[1]) == 0

    key = SUBJECTS[kind][2].format(ref="7")
    assert await db.resolve_monitoring_alerts(key, "auto-resolved (recovered)") == 1
    assert await db.get_monitoring_alerts(acknowledged=False) == []
    (notice,) = _hooks["resolved"]
    assert notice["event"] == "resolved" and notice["alert_id"] == alert_id and notice["dedup_key"] == key
    assert notice["subject_kind"] == kind and notice["hostname"] == SUBJECTS[kind][3]
    assert notice["resolved_by"] == "auto-resolved (recovered)"
    # Nothing open: a second resolve sends nothing.
    assert await db.resolve_monitoring_alerts(key) == 0
    assert len(_hooks["resolved"]) == 1


async def test_host_alerts_send_a_recovery_notice_where_they_went(_hooks):
    await db.init_db()
    host = await db.add_host(await db.create_group("plain"), "edge-2", "192.0.2.22")
    await db.create_monitoring_alert(host, None, "threshold", "cpu", "cpu high", dedup_key="cpu-key")
    assert await db.resolve_monitoring_alerts("cpu-key") == 1
    (notice,) = _hooks["resolved"]
    assert (notice["event"], notice["host_id"], notice["hostname"]) == ("resolved", host, "edge-2")
    assert notice["subject_kind"] == "" and notice["channel_ids"] == ""

    # A rule's alert recovers to the rule's channels.
    rule_id = await db.create_alert_rule(name="cpu rule", metric="cpu", operator=">", value=90.0, channel_ids="ops")
    await db.create_monitoring_alert(host, None, "threshold", "cpu", "cpu high", rule_id=rule_id, dedup_key="rule-key")
    await db.resolve_monitoring_alerts("rule-key")
    assert _hooks["resolved"][-1]["channel_ids"] == "ops"

    # A stale event alert recovers too; a rule deleted (stale resolve with
    # notify off) or removed sends none.
    await db.create_monitoring_alert(host, None, "syslog", "syslog_x", "x", dedup_key="ev-1")
    assert await db.resolve_stale_monitoring_alerts("syslog", "syslog_x", 0) == 1
    assert len(_hooks["resolved"]) == 3
    await db.create_monitoring_alert(host, None, "syslog", "syslog_x", "x", dedup_key="ev-2")
    assert await db.resolve_stale_monitoring_alerts("syslog", "syslog_x", 0, "rule deleted", notify=False) == 1
    await db.create_monitoring_alert(host, None, "threshold", "cpu", "x", rule_id=rule_id, dedup_key="rule-key")
    assert await db.resolve_rule_alerts(rule_id) == 1
    await db.create_monitoring_alert(host, None, "threshold", "cpu", "x", dedup_key="muted-key")
    assert await db.resolve_monitoring_alerts("muted-key", "muted", notify=False) == 1
    assert len(_hooks["resolved"]) == 3


async def test_host_only_readers_leave_hostless_alerts_out():
    await db.init_db()
    host = await db.add_host(await db.create_group("overlay"), "edge-3", "192.0.2.23")
    await db.create_monitoring_alert(host, None, "threshold", "cpu", "cpu high")
    await _hostless("probe")
    by_host = await db.count_open_alerts_by_host()
    assert [r["host_id"] for r in by_host] == [host]
    assert [a["host_id"] for a in await db.list_open_alerts_for_hosts(None)] == [host]
    assert await db.list_open_interface_alerts(["probe_down"]) == []


# ── Recovery notice formats ──────────────────────────────────────────────────


def test_every_channel_formats_a_recovery_as_such():
    alert = {
        "event": "resolved",
        "alert_id": 3,
        "host_id": None,
        "hostname": "Portal",
        "subject_kind": "probe",
        "subject_ref": "3",
        "metric": "probe_down",
        "alert_type": "synthetic_probe",
        "message": "Portal is down",
        "severity": "critical",
        "dedup_key": "probe:3:down",
    }
    assert nc.alert_summary(alert) == "[Plexus][RESOLVED] Portal: probe_down"
    cfg = nc.sanitize_channel({"id": "pd", "name": "pd", "type": "pagerduty", "routing_key": "r" * 32, "enabled": True})
    assert cfg is not None
    paged = nc.format_pagerduty(alert, cfg)
    assert paged["event_action"] == "resolve" and paged["dedup_key"] == "probe:3:down"
    hook = nc.format_webhook(alert)
    assert hook["event"] == "monitoring.alert.resolved" and hook["subject_kind"] == "probe"
    assert ("State", "Resolved") in nc.alert_facts(alert)
    raised = {k: v for k, v in alert.items() if k != "event"}
    assert nc.format_pagerduty(raised, cfg)["event_action"] == "trigger"
    assert nc.format_webhook(raised)["event"] == "monitoring.alert"


async def test_a_recovery_goes_where_the_alert_went(monkeypatch):
    queued: list[dict] = []

    async def _created(alert: dict) -> None:
        queued.append(alert)

    monkeypatch.setattr(nc, "on_alert_created", _created)
    await nc.on_alert_resolved({"alert_id": 1, "severity": "critical", "channel_ids": ""})
    assert queued == [{"alert_id": 1, "severity": "critical", "channel_ids": "", "event": "resolved"}]


# ── Vendor feed entry with no host ───────────────────────────────────────────


async def test_a_feed_entry_no_host_matched_raises_resolves_and_notifies(monkeypatch, _hooks):
    monkeypatch.setattr(feeds, "_CONFIG", {})
    monkeypatch.setattr(feeds, "_LAST_CYCLE", {})
    org = await _source()
    (down,) = _alerts(org["id"], sample.site_disconnected())
    await feeds.ingest("cato", [down])
    (row,) = await db.get_monitoring_alerts(acknowledged=False)
    assert row["host_id"] is None and row["subject_kind"] == "vendor_alert"
    assert row["subject_ref"] == f"cato:{down['key']}" and row["subject_name"]
    (up,) = _alerts(org["id"], sample.site_connected())
    assert (await feeds.ingest("cato", [up]))["alerts_cleared"] == 1
    assert await db.get_monitoring_alerts(acknowledged=False) == []
    (notice,) = _hooks["resolved"]
    assert notice["subject_ref"] == f"cato:{down['key']}" and notice["event"] == "resolved"


async def test_a_muted_feed_entry_closes_without_a_recovery_notice(monkeypatch, _hooks):
    monkeypatch.setattr(feeds, "_CONFIG", {})
    monkeypatch.setattr(feeds, "_LAST_CYCLE", {})
    org = await _source()
    (down,) = _alerts(org["id"], sample.site_disconnected())
    await feeds.ingest("cato", [down])
    assert len(await db.get_monitoring_alerts(acknowledged=False)) == 1
    mute = await db.create_topology_mute(
        "cato", org["id"], "site", site="Branch-Denver", reason="site closed", created_by="admin"
    )
    assert await tracking.mute_entities(mute) >= 1
    assert await db.get_monitoring_alerts(acknowledged=False) == []
    assert _hooks["resolved"] == []


# ── Who may read a hostless alert ────────────────────────────────────────────


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


def _ids(body) -> set[int]:
    rows = body if isinstance(body, list) else body.get("alerts", [])
    return {int(r["id"]) for r in rows}


def test_each_subject_kind_is_read_by_who_reads_its_subject(admin):
    group = admin.post("/api/inventory", json={"name": "east"})
    assert group.status_code == 201, group.text
    group_id = int(group.json()["id"])
    added = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": "edge-east", "ip_address": "192.0.2.30"})
    assert added.status_code in (200, 201), added.text
    host_id = int(added.json()["id"])
    hostless = {kind: _run(_hostless(kind)) for kind in SUBJECTS}
    # A probe that belongs to a host: its alert follows the host.
    on_host = _run(_hostless("probe", ref="8", host_id=host_id))

    # Unrestricted: every alert, each one readable.
    listed = admin.get("/api/monitoring/alerts?with_total=true").json()
    assert set(hostless.values()) | {on_host} <= _ids(listed) and listed["total"] == len(SUBJECTS) + 1
    for alert_id in hostless.values():
        detail = admin.get(f"/api/monitoring/alerts/{alert_id}")
        assert detail.status_code == 200 and detail.json()["host"] is None
    plain = user_client(admin, "plain-reader", features=["monitoring"])
    assert set(hostless.values()) <= _ids(plain.get("/api/monitoring/alerts").json())

    # Scoped to the host's group: only the alert on the host.
    scoped = user_client(admin, "east-writer", features=["monitoring", "monitoring.write"], write_groups=[group_id])
    assert _ids(scoped.get("/api/monitoring/alerts").json()) == {on_host}
    assert scoped.get("/api/monitoring/alerts?with_total=true").json()["total"] == 1
    for kind, alert_id in hostless.items():
        assert scoped.get(f"/api/monitoring/alerts/{alert_id}").status_code == 404, kind
        assert scoped.get(f"/api/monitoring/alerts/{alert_id}/correlation").status_code == 404, kind
        assert scoped.post(f"/api/monitoring/alerts/{alert_id}/acknowledge").status_code == 404, kind
    bulk = scoped.post("/api/monitoring/alerts/bulk-acknowledge", json={"alert_ids": list(hostless.values())})
    assert bulk.status_code == 200
    matching = scoped.post("/api/monitoring/alerts/acknowledge-matching", json={})
    assert matching.status_code == 200
    still_open = _ids(admin.get("/api/monitoring/alerts?acknowledged=false").json())
    assert set(hostless.values()) <= still_open and on_host not in still_open
    assert scoped.get(f"/api/monitoring/alerts/{on_host}").status_code == 200

    # The unrestricted caller acknowledges a hostless alert.
    assert admin.post(f"/api/monitoring/alerts/{hostless['path_test']}/acknowledge").status_code == 200
    assert hostless["path_test"] not in _ids(admin.get("/api/monitoring/alerts?acknowledged=false").json())


def test_a_service_alert_is_read_by_who_reads_the_service(admin):
    """A service's alert has no host: a scoped caller reads it when every
    member of the service is on a host they read, acknowledges it when they
    change them all, and gets 404 for a service with a member outside."""
    hosts = {}
    for group, name, address in (("north", "edge-n", "192.0.2.41"), ("south", "edge-s", "198.51.100.42")):
        made = admin.post("/api/inventory", json={"name": group})
        assert made.status_code == 201, made.text
        group_id = int(made.json()["id"])
        added = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": address})
        assert added.status_code in (200, 201), added.text
        hosts[group] = (group_id, int(added.json()["id"]))
    services = {}
    for name, members in (
        ("north-only", [hosts["north"][1]]),
        ("both", [hosts["north"][1], hosts["south"][1]]),
    ):
        made = admin.post(
            "/api/monitoring/services",
            json={"name": name, "members": [{"member_type": "host", "host_id": h} for h in members]},
        )
        assert made.status_code == 201, made.text
        services[name] = int(made.json()["id"])

    async def _service_alert(service_id: int, name: str) -> int:
        return await db.create_monitoring_alert(
            host_id=None,
            poll_id=None,
            alert_type="service_status",
            metric="service_down",
            message=f"Service '{name}' is down",
            severity="critical",
            dedup_key=f"service:{service_id}:status",
            subject_kind="service",
            subject_ref=str(service_id),
            subject_name=name,
        )

    alerts = {name: _run(_service_alert(sid, name)) for name, sid in services.items()}
    reader = user_client(admin, "north-reader", features=["monitoring"], read_groups=[hosts["north"][0]])
    assert _ids(reader.get("/api/monitoring/alerts").json()) == {alerts["north-only"]}
    assert reader.get("/api/monitoring/alerts?with_total=true").json()["total"] == 1
    assert reader.get(f"/api/monitoring/alerts/{alerts['north-only']}").status_code == 200
    assert reader.get(f"/api/monitoring/alerts/{alerts['both']}").status_code == 404
    assert reader.get(f"/api/monitoring/alerts/{alerts['both']}/correlation").status_code == 404

    writer = user_client(
        admin, "north-writer", features=["monitoring", "monitoring.write"], write_groups=[hosts["north"][0]]
    )
    assert writer.post(f"/api/monitoring/alerts/{alerts['both']}/acknowledge").status_code == 404
    assert writer.post(f"/api/monitoring/alerts/{alerts['north-only']}/acknowledge").status_code == 200
    still_open = _ids(admin.get("/api/monitoring/alerts?acknowledged=false").json())
    assert still_open == {alerts["both"]}
    # Unrestricted callers read both.
    assert admin.get(f"/api/monitoring/alerts/{alerts['both']}").status_code == 200
