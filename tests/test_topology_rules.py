"""Rules that mark what an integration collects as not monitored.

* store    - create, replace, list and delete a rule; at least one condition
* matching - each condition, all of them together, "down for more than N
             days" and its end, one collected later, no cascade to a device's
             tunnels, the first rule wins
* effects  - no alert or notice, open alerts closed with no recovery notice,
             out of the counts, uptime averages, outage list and SLA targets,
             still listed with its rule; feeds, security events, DHCP pools
             and the devices monitored through their source too
* mutes    - unchanged next to a rule
* api      - list, create, change, turn off, delete and preview; Modify,
             scope and audit; nothing raised when a rule goes

All names, serials and sites are invented.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta

import netcontrol.dhcp_pools as dhcp_pools
import netcontrol.monitored_hosts as monitored_hosts
import netcontrol.routes.meraki_alerts as meraki_alerts
import netcontrol.routes.metrics_engine as metrics_engine
import netcontrol.routes.security_events as security_events
import netcontrol.routes.topology_availability as tracking
import netcontrol.routes.topology_monitoring as topology_monitoring
import netcontrol.routes.topology_sla as topology_sla
import netcontrol.routes.vendor_alerts as feeds
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol.integrations.cato import sample as cato_sample
from netcontrol.integrations.meraki import alerts as normaliser, alerts_sample

from mcp_helpers import admin_client, user_client
from test_cato_alerts import _alerts as cato_alerts

NOW = datetime(2026, 3, 1, 12, 0, 0)
FMT = "%Y-%m-%d %H:%M:%S"
BY = "auto-resolved (not monitored)"


def _at(days: float = 0) -> str:
    """``days`` before ``NOW``."""
    return (NOW - timedelta(days=days)).strftime(FMT)


def _entity(name: str, state: str = "up", entity_type: str = "device", **fields) -> dict:
    return {
        "entity_type": entity_type,
        "entity_id": f"{entity_type[0]}:{name}",
        "name": name,
        "state": state,
        "raw_status": {"up": "online", "down": "offline"}.get(state, state),
        "site": "Hub",
        **fields,
    }


async def _apply(entities: list[dict], days: float = 0, *, provider: str = "meraki", org_ref: int = 7) -> dict:
    return await db.apply_topology_entity_states(provider, org_ref, entities, org_name="Example", now=_at(days))


@pytest.fixture(autouse=True)
async def no_built_in_rule():
    """These tests make their own rules: ``test_topology_rules_dormant`` has
    the built-in one."""
    for rule in await db.list_topology_monitoring_rules():
        await db.delete_topology_monitoring_rule(rule["id"])


@pytest.fixture(autouse=True)
def hooks(monkeypatch):
    """What was notified: alerts and recovery notices."""
    sent: dict[str, list[dict]] = {"created": [], "resolved": []}

    async def _created(alert: dict) -> None:
        sent["created"].append(alert)

    async def _resolved(alert: dict) -> None:
        sent["resolved"].append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _created)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _created)
    return sent


@pytest.fixture
def collect(monkeypatch):
    """Record a collection made of ready entity dicts."""

    class _State:
        def __init__(self, row: dict) -> None:
            self.row = row

        def as_dict(self) -> dict:
            return self.row

    async def run(entities: list[dict], days: float = 0, *, provider: str = "meraki", org_ref: int = 7) -> dict:
        monkeypatch.setattr(tracking, "extract_entity_states", lambda *_a: [_State(e) for e in entities])
        return await tracking.record_snapshot_states(
            provider, org_ref, {"org": {"name": "Example"}, "nodes": [], "edges": []}, now=_at(days)
        )

    return run


async def _host(name: str) -> int:
    group = await db.create_group(f"group-{name}")
    return int(await db.add_host(group, name, "192.0.2.10", "cisco_ios"))


async def _open() -> list[str]:
    return sorted(a["dedup_key"] for a in await db.get_monitoring_alerts(acknowledged=False))


async def _matched(now: str | None = None) -> set[str]:
    return {r["name"] for r in (await db.load_topology_mute_index(now=now or _at())).not_monitored()}


# ── Store ────────────────────────────────────────────────────────────────────


async def test_a_rule_is_stored_replaced_and_deleted():
    rule = await db.create_topology_monitoring_rule(
        provider="meraki", org_ref=7, down_days=30, reason=" gone ", created_by="admin"
    )
    assert (rule["provider"], rule["org_ref"], rule["down_days"], rule["site"]) == ("meraki", 7, 30, "")
    assert rule["reason"] == "gone" and rule["created_by"] == "admin" and rule["created_at"]
    changed = await db.update_topology_monitoring_rule(rule["id"], name_contains="lab")
    # What is not given is no longer a condition; the rule itself is the same one.
    assert (changed["name_contains"], changed["provider"], changed["down_days"]) == ("lab", "", None)
    assert [changed[k] for k in ("id", "created_by", "created_at")] == [
        rule[k] for k in ("id", "created_by", "created_at")
    ]
    assert await db.get_topology_monitoring_rule(rule["id"]) == changed
    assert await db.list_topology_monitoring_rules() == [changed]
    assert await db.delete_topology_monitoring_rule(rule["id"]) is True
    assert await db.delete_topology_monitoring_rule(rule["id"]) is False
    assert await db.update_topology_monitoring_rule(rule["id"], site="Hub") is None


@pytest.mark.parametrize("bad", [{}, {"provider": "  ", "org_ref": None}, {"down_days": 0}, {"model": "x"}])
async def test_a_rule_needs_a_valid_condition(bad):
    with pytest.raises(ValueError):
        await db.create_topology_monitoring_rule(**bad)
    rule = await db.create_topology_monitoring_rule(site="Hub")
    with pytest.raises(ValueError):
        await db.update_topology_monitoring_rule(rule["id"], **bad)
    assert await db.list_topology_monitoring_rules() == [rule]


async def test_a_rule_stored_before_it_could_be_turned_off_stays_on():
    raw = await db.get_db()
    try:
        await raw.execute("ALTER TABLE topology_monitoring_rules DROP COLUMN enabled")
        await raw.execute("INSERT INTO topology_monitoring_rules (site) VALUES ('Hub')")
        await raw.commit()
        migration = importlib.import_module("routes.migrations.0241_topology_monitoring_rules_enabled")
        await migration.up(raw)
        await migration.up(raw)
    finally:
        await raw.close()
    (rule,) = await db.list_topology_monitoring_rules()
    assert rule["site"] == "Hub" and rule["enabled"] == 1


# ── Matching ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("conditions", "expected"),
    [
        ({"provider": "cato"}, {"Far"}),
        ({"org_ref": 8}, {"Other"}),
        ({"entity_type": "uplink"}, {"wan1"}),
        ({"raw_status": "DORMANT"}, {"LAB-ap"}),
        ({"site": "branch"}, {"LAB-ap", "wan1"}),
        ({"name_contains": "lab"}, {"LAB-ap"}),
        ({"down_days": 7}, {"wan1"}),
        ({"site": "Branch", "entity_type": "device"}, {"LAB-ap"}),
        ({"site": "Branch", "provider": "cato"}, set()),
    ],
)
async def test_each_condition_and_all_together(conditions, expected):
    await _apply(
        [
            _entity("Core"),
            _entity("LAB-ap", "unknown", raw_status="dormant", site="Branch"),
            _entity("wan1", "down", "uplink", site="Branch"),
        ],
        days=8,
    )
    await _apply([_entity("Other")], org_ref=8)
    await _apply([_entity("Far")], provider="cato", org_ref=9)
    await db.create_topology_monitoring_rule(**conditions)
    assert await _matched() == expected


async def test_down_for_needs_more_than_the_days_and_ends_when_it_is_up():
    await db.create_topology_monitoring_rule(down_days=7)
    await _apply([_entity("A", "down")], days=20)
    assert await _matched(_at(13)) == set()  # exactly 7 days
    assert await _matched(_at(12.9)) == {"A"}
    await _apply([_entity("A", "up")], days=2)
    assert await _matched() == set()
    await _apply([_entity("A", "down")], days=1)
    assert await _matched() == set()  # down again: counted from then


async def test_down_for_is_not_restarted_by_an_unknown_reading():
    await db.create_topology_monitoring_rule(down_days=7)
    # Dated from the real clock: the dashboard judges the rule at it, not at NOW.
    today = datetime.now(UTC)
    for days, state in ((20, "down"), (2, "unknown"), (1, "down")):
        await db.apply_topology_entity_states(
            "meraki", 7, [_entity("A", state)], now=(today - timedelta(days=days)).strftime(FMT)
        )
    summary = await tracking.dashboard_topology_summary()
    assert (summary["entity_counts"]["down"], summary["entity_counts"]["not_monitored"]) == (0, 1)


async def test_one_collected_later_matches_and_the_first_rule_is_named():
    first = await db.create_topology_monitoring_rule(name_contains="lab")
    await db.create_topology_monitoring_rule(site="Hub")
    await _apply([_entity("lab-1", "down")])
    index = await db.load_topology_mute_index()
    (row,) = index.not_monitored()
    assert index.match_rule(row)["id"] == first["id"] and index.match(row) is None


async def test_a_matched_device_does_not_cover_its_uplinks():
    await db.create_topology_monitoring_rule(name_contains="mx-1")
    await _apply([_entity("mx-1", "down"), _entity("wan1", "down", "uplink", meta={"a": "w", "b": "d:mx-1"})])
    assert await _matched() == {"mx-1"}


# ── No alert, open alerts closed ─────────────────────────────────────────────


async def test_a_match_raises_nothing_and_others_still_do(collect, hooks):
    await db.create_topology_monitoring_rule(name_contains="lab")
    await collect([_entity("lab-1"), _entity("mx-1")], 2)
    result = await collect([_entity("lab-1", "down"), _entity("mx-1", "down")], 1)
    assert result["alerted"] == 1 and result["muted_alerts"] == 1
    assert [a["hostname"] for a in hooks["created"]] == ["mx-1"]
    # It recovers as silently.
    await collect([_entity("lab-1"), _entity("mx-1")], 0)
    assert hooks["resolved"] == []


async def test_a_new_rule_closes_open_alerts_with_no_recovery_notice(collect, hooks):
    host = await _host("edge-1")
    await collect([_entity("mx-1", host_id=host), _entity("mx-2", host_id=host)], 2)
    await collect([_entity("mx-1", "down", host_id=host), _entity("mx-2", "down", host_id=host)], 1)
    assert await _open() == ["topo:meraki:7:device:d:mx-1", "topo:meraki:7:device:d:mx-2"]
    await db.create_topology_monitoring_rule(name_contains="mx-1")
    assert await tracking.close_not_monitored() == 1
    assert await _open() == ["topo:meraki:7:device:d:mx-2"]
    (closed,) = await db.get_monitoring_alerts(acknowledged=True)
    assert closed["resolved_by"] == BY and closed["cleared_at"]
    assert await tracking.close_not_monitored() == 0
    # The unmatched one still sends its recovery notice, the matched one none.
    await collect([_entity("mx-1", host_id=host), _entity("mx-2", host_id=host)], 0)
    assert [n["dedup_key"] for n in hooks["resolved"]] == ["topo:meraki:7:device:d:mx-2"]


async def test_a_collection_that_makes_it_match_closes_without_notice_even_when_it_recovers(collect, hooks):
    host = await _host("edge-1")
    await db.create_topology_monitoring_rule(site="Store room")
    await collect([_entity("mx-1", host_id=host)], 2)
    await collect([_entity("mx-1", "down", host_id=host)], 1)
    assert len(await _open()) == 1
    await collect([_entity("mx-1", "up", host_id=host, site="Store room")], 0)
    assert await _open() == [] and hooks["resolved"] == []


async def test_the_minute_pass_closes_what_has_now_been_down_long_enough(collect, hooks, monkeypatch):
    """No collection and no call at creation: a restart between the two."""
    host = await _host("edge-1")
    await collect([_entity("mx-1", host_id=host)], 20)
    await collect([_entity("mx-1", "down", host_id=host)], 10)
    assert len(await _open()) == 1
    await db.create_topology_monitoring_rule(down_days=9)
    real = db.load_topology_mute_index

    async def _index(*args, now=None, **kwargs):
        return await real(*args, now=now or _at(), **kwargs)

    monkeypatch.setattr(db, "load_topology_mute_index", _index)
    await metrics_engine._downsampling_minute()
    assert await _open() == [] and hooks["resolved"] == []


async def test_down_for_alerts_again_after_it_came_back(collect, hooks):
    host = await _host("edge-1")
    await db.create_topology_monitoring_rule(down_days=7)
    await collect([_entity("mx-1", host_id=host)], 30)
    await collect([_entity("mx-1", "down", host_id=host)], 29)
    assert len(hooks["created"]) == 1  # not down for 7 days yet
    await collect([_entity("mx-1", "down", host_id=host)], 20)
    assert await _open() == []
    await collect([_entity("mx-1", host_id=host)], 2)
    await collect([_entity("mx-1", "down", host_id=host)], 1)
    assert len(hooks["created"]) == 2 and len(await _open()) == 1
    assert hooks["resolved"] == []


# ── Counts, averages, lists ──────────────────────────────────────────────────


async def test_the_summary_lists_it_with_its_rule_and_leaves_it_out():
    await _apply([_entity("lab-1", "down"), _entity("lab-2"), _entity("mx-1")], days=2)
    before = await db.get_topology_availability_summary(days=1, now=_at())
    assert before["down"] == 1 and before["avg_uptime_pct"] < 70 and before["total_outages"] == 1
    rule = await db.create_topology_monitoring_rule(name_contains="lab", reason="bench")
    after = await db.get_topology_availability_summary(days=1, now=_at())
    assert (after["entity_count"], after["up"], after["down"], after["not_monitored"], after["muted"]) == (
        3,
        1,
        0,
        2,
        0,
    )
    assert after["avg_uptime_pct"] == 100 and after["total_outages"] == 0
    listed = {e["name"]: e for e in after["entities"]}
    assert listed["lab-1"]["not_monitored"] == rule and listed["mx-1"]["not_monitored"] is None
    assert listed["lab-1"]["muted"] is False and listed["lab-1"]["mute"] is None

    (outage,) = await db.get_topology_outages(days=1, now=_at())
    assert outage["not_monitored"] is True and outage["muted"] is False
    assert await db.get_topology_outages(days=1, now=_at(), include_muted=False) == []


async def test_the_dashboard_and_map_leave_it_out():
    await _apply([_entity("lab-1", "down"), _entity("lab-2"), _entity("mx-1", "down"), _entity("mx-2")])
    await db.create_topology_monitoring_rule(name_contains="lab")
    summary = await tracking.dashboard_topology_summary()
    assert summary["entity_counts"] == {
        "up": 1, "degraded": 0, "down": 1, "unknown": 0, "muted": 0, "not_monitored": 2, "total": 4
    }  # fmt: skip
    assert summary["problem_count"] == 1 and [p["name"] for p in summary["problems"]] == ["mx-1"]
    assert summary["by_source"][0]["not_monitored"] == summary["by_provider"]["meraki"]["not_monitored"] == 2
    overlay = await topology_monitoring.monitoring_overlay(readable=None, group_scope={}, link_visible=None)
    assert [e["name"] for e in overlay["entities"]] == ["mx-1"]


async def test_a_host_monitored_through_it_leaves_the_dashboard():
    host = await _host("edge-1")
    raw = await db.get_db()
    try:
        await raw.execute(
            "UPDATE hosts SET monitoring_mode = 'source', source_provider = 'meraki', source_org_ref = 7,"
            " source_device_id = 'd:mx-1' WHERE id = ?",
            (host,),
        )
        await raw.commit()
    finally:
        await raw.close()
    await _apply([_entity("mx-1", "down")])
    assert [r["host_id"] for r in await monitored_hosts.apply_to_dashboard([])] == [host]
    await db.create_topology_monitoring_rule(name_contains="mx")
    assert await monitored_hosts.apply_to_dashboard([]) == []


async def test_a_mute_next_to_a_rule_stays_a_mute():
    await _apply([_entity("mx-1", "down"), _entity("mx-2", "down")])
    mute = await db.create_topology_mute(
        "meraki", 7, "entity", entity_type="device", entity_id="d:mx-1", reason="r", created_by="admin"
    )
    rule = await db.create_topology_monitoring_rule(name_contains="mx")
    summary = await db.get_topology_availability_summary(days=1)
    row = next(e for e in summary["entities"] if e["name"] == "mx-1")
    assert row["mute"]["id"] == mute["id"] and row["not_monitored"]["id"] == rule["id"]
    assert (summary["muted"], summary["not_monitored"], summary["down"]) == (1, 1, 0)
    counts = (await tracking.dashboard_topology_summary())["entity_counts"]
    assert (counts["muted"], counts["not_monitored"], counts["down"], counts["total"]) == (1, 1, 0, 2)
    # Without the rule the mute is what it was.
    await db.delete_topology_monitoring_rule(rule["id"])
    assert await _matched() == set()
    assert (await db.load_topology_mute_index()).match({**_entity("mx-1"), "provider": "meraki", "org_ref": 7})


# ── SLA targets ──────────────────────────────────────────────────────────────


async def test_sla_targets_leave_it_out_and_its_alert_closes(hooks):
    await _apply([_entity("lab-1", "down"), _entity("mx-1", "down")], days=2)
    target_id = await db.create_sla_target("Uptime", "uptime", 99.9, 99.0, window_days=1, provider="meraki", org_ref=7)
    now = NOW.replace(tzinfo=UTC)

    async def evaluate() -> dict:
        return await topology_sla.evaluate_topology_sla_targets(await db.get_sla_targets(), now=now)

    assert (await evaluate())["breach"] == 2 and len(await _open()) == 2
    await db.create_topology_monitoring_rule(name_contains="lab")
    # Out of the compliance list at once, before the next evaluation.
    assert [r["name"] for r in await db.get_topology_sla_compliance(target_id=target_id)] == ["mx-1"]
    assert await tracking.close_not_monitored() == 1
    assert await _open() == [f"sla:topo:{target_id}:meraki:7:device:d:mx-1"]
    result = await evaluate()
    assert result["evaluated"] == 1 and result["breach"] == 1 and hooks["resolved"] == []


async def test_the_sla_history_leaves_it_out_while_the_rule_is_on():
    await _apply([_entity("mx-1", "down"), _entity("spare-1", "down")], days=2)
    rule = await db.create_topology_monitoring_rule(name_contains="spare")
    target_id = await db.create_sla_target("Uptime", "uptime", 99.9, 99.0, window_days=1, provider="meraki", org_ref=7)
    await topology_sla.evaluate_topology_sla_targets(await db.get_sla_targets(), now=NOW.replace(tzinfo=UTC))

    async def history(**kwargs) -> list[str]:
        rows = await db.get_topology_sla_compliance_history(target_id=target_id, **kwargs)
        return sorted(r["entity_id"] for r in rows)

    assert await history() == ["d:mx-1"]
    # A row left out does not use up the limit.
    assert await history(limit=1) == ["d:mx-1"]
    await db.delete_topology_monitoring_rule(rule["id"])
    assert await history() == ["d:mx-1", "d:spare-1"]


# ── Vendor feeds, security events, DHCP pools ────────────────────────────────


def _meraki_event(**fields) -> dict:
    event = normaliser.from_assurance_alert(alerts_sample.assurance_alert(**fields), org_ref=7, org={"name": "Example"})
    assert event
    return event


async def test_meraki_alerts_of_it_are_not_raised_and_open_ones_close(hooks):
    await meraki_alerts.ingest([_meraki_event()])
    assert len(await _open()) == 1 and len(hooks["created"]) == 1
    await db.create_topology_monitoring_rule(name_contains=alerts_sample.AP_NAME)
    assert await tracking.close_not_monitored() == 1
    assert await _open() == [] and hooks["resolved"] == []
    (row,) = await db.list_meraki_alerts()
    assert row["alert_via"] == "not_monitored" and row["status"] == "open"
    result = await meraki_alerts.ingest(
        [_meraki_event(alert_id="4000000002", alert_type="poe_fault", title="PoE fault")]
    )
    assert result["new"] == 1 and result["alerted"] == 0 and len(hooks["created"]) == 1


async def test_a_meraki_alert_about_several_devices_needs_them_all():
    event = {
        **_meraki_event(),
        "detail": {
            "device_count": 2,
            "resources": [
                {"serial": alerts_sample.AP_SERIAL, "name": alerts_sample.AP_NAME},
                {"serial": "Q2ZZ-0000-0002", "name": "Core switch"},
            ],
        },
    }
    row = {**event, "device_name": alerts_sample.AP_NAME}
    await db.create_topology_monitoring_rule(name_contains=alerts_sample.AP_NAME)
    assert meraki_alerts._not_monitored(row, await db.load_topology_mute_index()) is False
    await db.create_topology_monitoring_rule(name_contains="core")
    index = await db.load_topology_mute_index()
    assert meraki_alerts._not_monitored(row, index) is True
    # One cut from the stored list is not known, so the alert stays.
    row["detail"] = {**event["detail"], "device_count": 30}
    assert meraki_alerts._not_monitored(row, index) is False


async def test_vendor_feed_alerts_of_it_are_not_raised_and_open_ones_close(monkeypatch, hooks):
    monkeypatch.setattr(feeds, "_CONFIG", {})
    monkeypatch.setattr(feeds, "_LAST_CYCLE", {})
    down = cato_alerts(7, cato_sample.site_disconnected())
    await feeds.ingest("cato", down)
    assert len(await _open()) == 1
    rule = await db.create_topology_monitoring_rule(provider="cato", site="branch-denver")
    assert await tracking.close_not_monitored("cato", 7) == 1
    assert await _open() == [] and hooks["resolved"] == []
    # Not monitored through another kind of thing at the site only: it raises again.
    await feeds.ingest("cato", cato_alerts(7, cato_sample.site_connected()))
    result = await feeds.ingest("cato", down)
    assert result["alerted"] == 0
    index = await db.load_topology_mute_index()
    account = {"provider": "cato", "org_ref": 7, "title": "Account alert"}
    assert feeds.not_monitored(account, index) is None
    await db.update_topology_monitoring_rule(rule["id"], provider="cato", entity_type="uplink")
    assert feeds.not_monitored({**down[0], "provider": "cato"}, await db.load_topology_mute_index()) is None


@pytest.mark.parametrize("sites", [("Lab", "HQ"), ("HQ", "Lab")])
async def test_alerts_that_name_only_a_site_are_judged_by_their_own_site(monkeypatch, hooks, sites):
    """Two tracked sites, a rule for one: whichever is asked about first."""
    monkeypatch.setattr(feeds, "_CONFIG", {})
    monkeypatch.setattr(feeds, "_LAST_CYCLE", {})
    for provider in ("meraki", "cato"):
        await _apply([_entity(s, entity_type="site", site=s) for s in sites], provider=provider)
    (cato,) = cato_alerts(7, cato_sample.site_disconnected())

    def events(batch: str) -> tuple[list[dict], list[dict]]:
        blank = {"entity_type": "", "entity_id": "", "entity_name": "", "tracker_scope": ""}
        return (
            [
                _meraki_event(alert_id=f"{batch}{s}", serial="", network_id=f"N_{batch}{s}", network_name=s)
                for s in sites
            ],
            [{**cato, **blank, "key": f"cato:7:{batch}:{s}", "site": s} for s in sites],
        )

    async def ingest(batch: str) -> int:
        meraki_events, cato_events = events(batch)
        raised = (await meraki_alerts.ingest(meraki_events))["alerted"]
        return raised + (await feeds.ingest("cato", cato_events))["alerted"]

    async def handled() -> dict[str, set[str]]:
        found: dict[str, set[str]] = {s: set() for s in sites}
        for row in await db.list_meraki_alerts():
            found[row["network_name"]].add(row["alert_via"])
        for row in await db.list_vendor_alerts(provider="cato"):
            found[row["site"]].add(row["alert_via"])
        return found

    assert await ingest("before") == 4 and len(await _open()) == 4
    await db.create_topology_monitoring_rule(name_contains="lab")
    index = await db.load_topology_mute_index()
    assert {s: bool(index.match_rule_site("meraki", 7, s)) for s in sites} == {"Lab": True, "HQ": False}
    # The open alerts of the matched site close, the other site's stay.
    assert await tracking.close_not_monitored() == 2
    assert await handled() == {"Lab": {"not_monitored"}, "HQ": {"monitoring"}}
    # New alerts: only the other site's are raised.
    assert await ingest("after") == 2
    assert await handled() == {"Lab": {"not_monitored"}, "HQ": {"monitoring"}}
    assert len(await _open()) == 4 and hooks["resolved"] == []


async def test_security_event_alerts_close_only_for_what_is_not_monitored(hooks):
    one, two = await _host("edge-1"), await _host("edge-2")
    await _apply([_entity("fw-1", host_id=one), _entity("fw-2", host_id=two)])
    for sid, host in ((1, one), (2, two)):
        await tracking.deliver_alert(
            host_id=host,
            name="fw",
            alert_type=security_events.ALERT_TYPE,
            metric="ids",
            message="m",
            severity="critical",
            dedup_key=security_events.dedup_key("meraki", 7, "ids", sid),
        )
    rule = await db.create_topology_monitoring_rule(name_contains="fw-1")
    assert await security_events.source_muted("meraki", 7) is False
    assert await tracking.close_not_monitored() == 1
    assert await _open() == [security_events.dedup_key("meraki", 7, "ids", 2)]
    await db.update_topology_monitoring_rule(rule["id"], name_contains="fw")
    assert await security_events.source_muted("meraki", 7) is True
    assert await tracking.close_not_monitored() == 1 and hooks["resolved"] == []


async def test_dhcp_pool_alerts_of_it_close(hooks):
    host = await _host("edge-1")
    await _apply([_entity("Q2ZZ-0001", host_id=host)])
    pools = [dhcp_pools.pool_record(name="LAN", size=50, used=49)]
    await dhcp_pools.record_api_pools("meraki", "meraki:7:Q2ZZ-0001", pools, host_id=host)
    assert len(await _open()) == 1
    await db.create_topology_monitoring_rule(entity_type="device")
    assert await tracking.close_not_monitored() == 1
    assert await _open() == [] and hooks["resolved"] == []


# ── API ──────────────────────────────────────────────────────────────────────

RULES = "/api/availability/topology/rules"


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _call(client, method: str, url: str, body: dict | None = None):
    kwargs = {} if body is None else {"json": body}
    return getattr(client, method)(url, **kwargs)


def _ok(client, method: str, url: str, body: dict | None = None, status: int = 200) -> dict:
    resp = _call(client, method, url, body)
    assert resp.status_code == status, resp.text
    return resp.json()


def _run(admin, coro_fn):
    """Run a database coroutine on the app's event loop."""
    return admin.raw.portal.call(coro_fn)


async def _rule_audit() -> list[tuple[str, str, str]]:
    rows = await db.get_audit_events(limit=200)
    return sorted((r["action"], r["user"], r["detail"]) for r in rows if r["action"].startswith("topology.rule_"))


def test_api_lists_creates_changes_turns_off_and_deletes_a_rule(admin):
    assert _ok(admin, "get", RULES) == {"rules": []}
    made = _ok(admin, "post", RULES, {"name_contains": " lab ", "reason": "bench"}, 201)
    rule = made["rule"]
    assert (rule["name_contains"], rule["reason"], rule["enabled"], rule["created_by"]) == (
        "lab",
        "bench",
        True,
        "admin",
    )
    assert made["closed"] == 0
    url = f"{RULES}/{rule['id']}"

    off = _ok(admin, "post", f"{url}/enabled", {"enabled": False})["rule"]
    assert off["enabled"] is False and off["name_contains"] == "lab"
    # A change replaces the conditions and leaves it off.
    changed = _ok(admin, "put", url, {"site": "Hub", "down_days": 3})["rule"]
    assert (changed["site"], changed["down_days"], changed["name_contains"], changed["reason"]) == ("Hub", 3, "", "")
    assert changed["enabled"] is False and changed["id"] == rule["id"]
    assert _ok(admin, "get", RULES)["rules"] == [{**changed, "match_count": 0, "match_names": []}]
    assert _ok(admin, "post", f"{url}/enabled", {"enabled": True})["rule"]["enabled"] is True

    assert _ok(admin, "delete", url) == {"ok": True}
    assert _ok(admin, "get", RULES) == {"rules": []}
    for method, path, body in (
        ("delete", url, None),
        ("put", url, {"site": "Hub"}),
        ("post", f"{url}/enabled", {"enabled": True}),
        ("delete", f"{RULES}/{2**40}", None),
    ):
        assert _call(admin, method, path, body).status_code == 404, (method, path)

    rid = f"rule {rule['id']}: "
    assert _run(admin, _rule_audit) == sorted(
        [
            ("topology.rule_created", "admin", rid + "name_contains=lab"),
            ("topology.rule_disabled", "admin", rid + "name_contains=lab"),
            ("topology.rule_updated", "admin", rid + "site=Hub down_days=3; was name_contains=lab"),
            ("topology.rule_enabled", "admin", rid + "site=Hub down_days=3"),
            ("topology.rule_deleted", "admin", rid + "site=Hub down_days=3"),
        ]
    )


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"name_contains": "   "},
        {"down_days": 0},
        {"provider": "nope"},
        {"entity_type": "nope"},
        {"name_contains": "lab", "model": "x"},
    ],
)
def test_api_refuses_a_rule_without_a_valid_condition(admin, bad):
    rule = _ok(admin, "post", RULES, {"site": "Hub"}, 201)["rule"]
    for method, url in (("post", RULES), ("post", f"{RULES}/preview"), ("put", f"{RULES}/{rule['id']}")):
        assert _call(admin, method, url, bad).status_code in (400, 422), (method, url)
    assert _ok(admin, "get", RULES)["rules"] == [{**rule, "match_count": 0, "match_names": []}]


def test_api_preview_counts_and_gives_the_first_50_without_saving(admin):
    async def seed():
        await _apply([_entity(f"lab-{i:02d}") for i in range(60)] + [_entity("mx-1")])
        await _apply([_entity("lab-cato")], provider="cato", org_ref=8)

    _run(admin, seed)
    found = _ok(admin, "post", f"{RULES}/preview", {"name_contains": "LAB"})
    assert found["count"] == 61 and len(found["entities"]) == 50
    assert found["entities"][1]["name"] == "lab-00" and found["entities"][0]["provider"] == "cato"
    one = _ok(admin, "post", f"{RULES}/preview", {"provider": "meraki", "org_ref": 7, "name_contains": "mx"})
    assert one["count"] == 1
    assert (one["entities"][0]["entity_id"], one["entities"][0]["site"], one["entities"][0]["state"]) == (
        "d:mx-1",
        "Hub",
        "up",
    )
    assert _ok(admin, "get", RULES) == {"rules": []} and _run(admin, _rule_audit) == []


def test_api_needs_modify_and_a_scoped_caller_may_not_write(admin):
    async def seed():
        group = await db.create_group("mine")
        host = int(await db.add_host(group, "edge-1", "192.0.2.10", "cisco_ios"))
        await _apply([_entity("mx-1", host_id=host), _entity("far-1", site="Far")])
        return group

    group = _run(admin, seed)
    seen = _ok(admin, "post", RULES, {"name_contains": "mx"}, 201)["rule"]
    hidden = _ok(admin, "post", RULES, {"site": "Far"}, 201)["rule"]
    url = f"{RULES}/{seen['id']}"
    writes = [
        ("post", RULES, {"site": "Hub"}),
        ("post", f"{RULES}/preview", {"site": "Hub"}),
        ("put", url, {"site": "Hub"}),
        ("post", f"{url}/enabled", {"enabled": False}),
        ("delete", url, None),
    ]
    reader = user_client(admin, "reader", features=["monitoring"])
    scoped = user_client(admin, "scoped", features=["monitoring", "monitoring.write"], read_groups=[group])
    nobody = user_client(admin, "nobody", features=["inventory"])
    for client in (reader, scoped, nobody):
        for method, path, body in writes:
            assert _call(client, method, path, body).status_code == 403, (method, path)
    listed = [
        {**seen, "match_count": 1, "match_names": ["mx-1"]},
        {**hidden, "match_count": 1, "match_names": ["far-1"]},
    ]
    assert _ok(reader, "get", RULES)["rules"] == listed
    assert _ok(scoped, "get", RULES)["rules"] == listed[:1]
    assert _call(nobody, "get", RULES).status_code == 403
    assert _ok(admin, "get", RULES)["rules"] == listed
    assert len(_run(admin, _rule_audit)) == 2

    writer = user_client(admin, "writer", features=["monitoring", "monitoring.write"])
    assert _ok(writer, "post", f"{url}/enabled", {"enabled": False})["rule"]["enabled"] is False


@pytest.mark.parametrize("how", ["delete", "off", "narrow"])
def test_api_taking_a_rule_away_raises_nothing_for_what_was_already_down(admin, collect, hooks, how):
    now = NOW.replace(tzinfo=UTC)

    async def evaluate() -> dict:
        return await topology_sla.evaluate_topology_sla_targets(await db.get_sla_targets(), now=now)

    async def seed():
        await db.create_sla_target("Uptime", "uptime", 99.9, 99.0, window_days=1, provider="meraki", org_ref=7)
        host = await _host("edge-1")
        await collect([_entity("lab-1", host_id=host), _entity("lab-2")], 3)

    _run(admin, seed)
    rule = _ok(admin, "post", RULES, {"name_contains": "lab"}, 201)["rule"]
    down = [_entity("lab-1", "down"), _entity("lab-2", "down")]

    async def go_down():
        await collect(down, 2)
        result = await evaluate()
        assert (result["evaluated"], result["breach"], result["alerts"]) == (0, 0, 0)
        assert await db.get_topology_sla_compliance() == []

    _run(admin, go_down)
    url = f"{RULES}/{rule['id']}"
    if how == "delete":
        _ok(admin, "delete", url)
    elif how == "off":
        _ok(admin, "post", f"{url}/enabled", {"enabled": False})
    else:
        _ok(admin, "put", url, {"name_contains": "zzz"})

    async def after():
        await collect(down, 1)
        await metrics_engine._downsampling_minute()
        result = await evaluate()
        assert (result["evaluated"], result["breach"], result["alerts"]) == (2, 2, 0)
        assert len(await db.get_topology_sla_compliance()) == 2
        assert await _open() == [] and hooks["created"] == []

    _run(admin, after)


def test_api_a_new_or_turned_on_rule_closes_the_open_alerts(admin, collect, hooks):
    async def seed():
        host = await _host("edge-1")
        await collect([_entity("lab-1", host_id=host)], 2)
        await collect([_entity("lab-1", "down", host_id=host)], 1)

    _run(admin, seed)
    assert len(_run(admin, _open)) == 1
    made = _ok(admin, "post", RULES, {"name_contains": "lab"}, 201)
    assert made["closed"] == 1 and _run(admin, _open) == [] and hooks["resolved"] == []
    url = f"{RULES}/{made['rule']['id']}/enabled"
    assert _ok(admin, "post", url, {"enabled": False})["closed"] == 0
    assert _run(admin, _matched) == set() and _run(admin, _open) == []
