"""BIG-IP sample through the shared availability, traffic and SLA pipelines."""

from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.bigip import sample
from netcontrol.integrations.bigip.availability import CONNECTIONS
from netcontrol.integrations.bigip.normalize import build_snapshot
from netcontrol.routes.topology_availability import record_snapshot_states
from netcontrol.routes.topology_sla import evaluate_topology_sla_targets
from netcontrol.routes.topology_traffic import record_collection_traffic

START = datetime(2026, 1, 1, tzinfo=UTC)
WEB = f"virtual:{sample.VS_WWW_HTTPS}"
SHOP = f"pool:{sample.POOL_SHOP_WEB}"
MEMBER = "/Common/198.51.100.22:8080"


def _at(minutes):
    return (START + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def _entities(raw):
    entries = extract_entity_states("bigip", 7, build_snapshot(raw))
    return {e.entity_id: e for e in entries}


def _member_fields(raw, pool, name):
    return raw["pool_status"][pool]["children"]["members"]["children"][name]["fields"]


async def _record(raw, minute, *, ref=7):
    snapshot = build_snapshot(raw)
    snapshot["generated_at"] = _at(minute)
    await record_collection_traffic("bigip", ref, snapshot)
    return await record_snapshot_states("bigip", ref, snapshot, now=_at(minute))


@pytest.mark.parametrize("role,state", [
    ("active", "up"), ("standby", "up"), ("forced-offline", "degraded"), ("offline", "down"), ("other", "unknown"),
])
def test_device_and_floating_traffic_group_states(role, state):
    raw = sample.build_sample_raw()
    raw["devices"][1]["failoverState"] = role
    for entry in raw["traffic_group_status"].values():
        if entry["fields"]["deviceName"] == sample.DEVICE_B:
            entry["fields"]["failoverState"] = role
    entities = _entities(raw)
    assert entities["d:invented-chassis-b"].state == state
    assert entities[f"traffic:d:invented-chassis-b:{sample.TRAFFIC_GROUP}"].state == state
    if state == "down":
        assert entities[f"traffic:d:invented-chassis-a:{sample.TRAFFIC_GROUP}"].state == "degraded"
    assert len([e for e in entities.values() if e.entity_type == "link"]) == 3


@pytest.mark.parametrize("word,state", [
    ("In Sync", "up"), ("Syncing", "up"), ("Standalone", "up"), ("Changes Pending", "degraded"),
    ("Sync Failure", "degraded"), ("Disconnected", "degraded"), ("other", "unknown"),
])
def test_configuration_sync_is_not_a_traffic_outage(word, state):
    raw = sample.build_sample_raw()
    raw["sync_status"]["0"]["fields"]["status"] = word
    assert _entities(raw)[f"sync:{sample.FAILOVER_GROUP}"].state == state


async def test_role_swap_while_healthy_is_a_failover():
    raw = sample.build_sample_raw()
    assert not (await _record(raw, 0))["failovers"]
    for entry in raw["traffic_group_status"].values():
        entry["fields"]["failoverState"] = "standby" if entry["fields"]["deviceName"] == sample.DEVICE_A else "active"
    result = await _record(raw, 10)
    assert {(r["old_role"], r["new_role"]) for r in result["failovers"]} == {
        ("master", "backup"), ("backup", "master")
    }
    assert not result["transitions"]
    assert not (await _record(raw, 20))["failovers"]


@pytest.mark.parametrize("availability,state", [
    ("available", "up"), ("offline", "down"), ("unavailable", "degraded"), ("unknown", "unknown"), ("new", "unknown"),
])
def test_virtual_pool_and_member_states(availability, state):
    raw = sample.build_sample_raw()
    path = sample.POOL_COMMON_WEB
    name = "/Common/198.51.100.11:80"
    for fields in (
        raw["virtual_server_status"][sample.VS_WWW_HTTPS]["fields"],
        raw["pool_status"][path]["fields"],
        _member_fields(raw, path, name),
    ):
        fields["status.availabilityState"] = availability
    entities = _entities(raw)
    assert entities[WEB].state == entities[f"pool:{path}"].state == entities[f"member:{path}:{name}"].state == state


def test_partitioned_pools_and_disabled_or_unchecked_members():
    raw = sample.build_sample_raw()
    entities = _entities(raw)
    assert entities[SHOP].state == "degraded"
    assert entities[f"pool:{sample.POOL_COMMON_WEB}"].state == "up"
    assert entities[f"pool:{sample.POOL_API}"].state == "down"
    assert entities[f"virtual:{sample.VS_PARKED}"].state == "unknown"
    member = f"member:{sample.POOL_SHOP_WEB}:{MEMBER}"
    assert entities[member].state == "down" and "monitor" in entities[member].meta["detail"]
    fields = _member_fields(raw, sample.POOL_SHOP_WEB, MEMBER)
    fields["monitorStatus"] = "unchecked"
    assert _entities(raw)[member].state == "unknown"
    fields["monitorStatus"] = "down"
    config = raw["pools"][1]["members"][1]
    config["session"] = "user-disabled"
    assert _entities(raw)[member].state == "unknown" and _entities(raw)[SHOP].state == "up"
    config["state"] = "user-down"
    assert _entities(raw)[member].raw_status == "forced offline"


async def test_stopping_on_purpose_adds_no_outage_or_alert():
    raw = sample.build_sample_raw()
    await _record(raw, 0)
    fields = raw["virtual_server_status"][sample.VS_WWW_HTTPS]["fields"]
    fields.update({"status.enabledState": "disabled-by-parent", "status.availabilityState": "offline"})
    pool = raw["pool_status"][sample.POOL_COMMON_WEB]["fields"]
    pool.update({"status.enabledState": "disabled", "status.availabilityState": "offline"})
    raw["pools"][0]["members"][0]["state"] = "user-down"
    member = _member_fields(raw, sample.POOL_COMMON_WEB, "/Common/198.51.100.11:80")
    member.update({"status.availabilityState": "offline", "monitorStatus": "down"})
    result = await _record(raw, 10)
    assert {t["entity_id"] for t in result["transitions"]} == {
        WEB, f"pool:{sample.POOL_COMMON_WEB}", f"member:{sample.POOL_COMMON_WEB}:/Common/198.51.100.11:80",
        f"member:{sample.POOL_COMMON_WEB}:/Common/198.51.100.12:80",
    }
    assert {t["new_state"] for t in result["transitions"]} == {"unknown"}
    assert not result["alerts"]
    await _record(sample.build_sample_raw(), 20)
    assert not await db.get_topology_outages("bigip", 7, "service", WEB, days=1, now=_at(30))


async def test_member_loss_warns_on_the_pool_until_a_confirmed_recovery():
    raw = sample.build_sample_raw()
    path = sample.POOL_COMMON_WEB
    member = "/Common/198.51.100.11:80"
    await _record(raw, 0)
    fields = _member_fields(raw, path, member)
    fields.update({"status.availabilityState": "offline", "monitorStatus": "down"})
    result = await _record(raw, 10)
    assert {t["entity_id"]: t["new_state"] for t in result["alerts"]} == {
        f"pool:{path}": "degraded", f"member:{path}:{member}": "down",
    }
    assert not (await _record(raw, 20))["alerts"]
    raw["pool_status"][path]["children"]["members"]["children"].pop(member)
    assert not (await _record(raw, 30))["recoveries"]
    key = f"topo:bigip:7:service:pool:{path}"
    (warning,) = await db.get_monitoring_alerts(dedup_key=key, state="unresolved")
    assert warning["severity"] == "warning"
    await _record(sample.build_sample_raw(), 40)
    assert not await db.get_monitoring_alerts(dedup_key=key, state="unresolved")


async def test_outage_partial_read_recovery_and_sla_alerts():
    raw = sample.build_sample_raw()
    await _record(raw, 0)
    fields = raw["virtual_server_status"][sample.VS_WWW_HTTPS]["fields"]
    fields["status.availabilityState"] = "offline"
    down = await _record(raw, 60)
    assert [t["entity_id"] for t in down["alerts"]] == [WEB]
    key = f"topo:bigip:7:service:{WEB}"
    assert len(await db.get_monitoring_alerts(dedup_key=key, state="unresolved")) == 1
    partial = sample.build_sample_raw()
    partial.update(complete=False, virtual_server_status=None)
    gap = await _record(partial, 90)
    assert not gap["transitions"] and not gap["removed"] and not gap["recoveries"] and not gap["alerted"]
    (stored,) = await db.list_topology_entity_states("bigip", 7, "service", entity_id=WEB)
    assert stored["state"] == "down" and stored["last_seen"] == _at(60)
    target = await db.create_sla_target(
        "Web uptime", "uptime", 99.9, 99, window_days=1, provider="bigip", org_ref=7, entity_type="service", entity_id=WEB
    )
    targets = await db.get_sla_targets()
    breach = await evaluate_topology_sla_targets(targets, now=START + timedelta(hours=2))
    assert breach["evaluated"] == breach["breach"] == breach["alerts"] == 1
    sla_key = f"sla:topo:{target}:bigip:7:service:{WEB}"
    assert len(await db.get_monitoring_alerts(dedup_key=sla_key, state="unresolved")) == 1
    fields["status.availabilityState"] = "available"
    recovery = await _record(raw, 120)
    assert [r["entity_id"] for r in recovery["recoveries"]] == [WEB]
    assert not await db.get_monitoring_alerts(dedup_key=key, state="unresolved")
    summary = await db.get_topology_availability_summary("bigip", 7, "service", 365, now=_at(240), entity_id=WEB)
    assert summary["entities"][0]["uptime_pct"] == 75
    (outage,) = await db.get_topology_outages("bigip", 7, "service", WEB, days=365, now=_at(240))
    assert (outage["started_at"], outage["ended_at"], outage["duration_seconds"]) == (_at(60), _at(120), 3600)
    met = await evaluate_topology_sla_targets(targets, now=START + timedelta(days=2))
    assert met["met"] == met["resolved"] == 1
    assert not await db.get_monitoring_alerts(dedup_key=sla_key, state="unresolved")


async def test_connection_and_traffic_history_is_source_scoped_and_skips_resets():
    raw = sample.build_sample_raw()
    await _record(raw, 0)
    virtual = raw["virtual_server_status"][sample.VS_WWW_HTTPS]["fields"]
    pool = raw["pool_status"][sample.POOL_SHOP_WEB]["fields"]
    for fields, side in ((virtual, "clientside"), (pool, "serverside")):
        fields[f"{side}.bitsIn"] += 6006
        fields[f"{side}.bitsOut"] += 12000
        fields[f"{side}.curConns"] = 0
    await _record(raw, 5, ref=8)
    await _record(raw, 10)
    await _record(sample.build_sample_raw(), 20)  # both counters went backwards
    for entity, initial in ((WEB, 5), (SHOP, 3)):
        history = await db.get_topology_entity_metric_history("bigip", 7, "service", entity, now=_at(30))
        (rate,) = history["samples"]
        assert rate["in_bps"] == pytest.approx(10.01) and rate["out_bps"] == 20
        assert history["daily"][0]["traffic_in"]["avg"] == 10.01
        other = await db.get_topology_entity_metric_history("bigip", 8, "service", entity, now=_at(30))
        assert not other["samples"]
        values = await db.get_topology_entity_value_history("bigip", 7, "service", entity, now=_at(30))
        assert [s["value"] for s in values[CONNECTIONS]["samples"]] == [initial, 0, initial]
        assert values[CONNECTIONS]["daily"][0]["samples"] == 3
