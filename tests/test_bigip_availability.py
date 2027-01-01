"""BIG-IP sample through the shared availability, traffic and SLA pipelines."""

import json
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.bigip import metrics, sample
from netcontrol.integrations.bigip.availability import CONNECTIONS
from netcontrol.integrations.bigip.normalize import build_snapshot
from netcontrol.routes import entity_values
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


def _set_cpu(health, percent):
    for core in health["cpu"]["0"]["children"]["cpuInfo"]["children"].values():
        core["fields"]["oneMinAvgRatio"] = percent


async def _record(raw, minute, *, ref=7):
    snapshot = build_snapshot(raw)
    snapshot["generated_at"] = _at(minute)
    await record_collection_traffic("bigip", ref, snapshot)
    result = await record_snapshot_states("bigip", ref, snapshot, now=_at(minute))
    await entity_values.record_bigip_values(ref, snapshot, now=_at(minute))
    return result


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
    for change in result["failovers"]:
        key = f"topo:bigip:7:link:{change['entity_id']}:failover:{change['new_role']}"
        (warning,) = await db.get_monitoring_alerts(dedup_keys=[key])
        assert warning["metric"] == "topology failover" and warning["severity"] == "warning"
    assert not (await _record(raw, 20))["failovers"]


async def test_out_of_sync_persists_through_a_missing_read_and_resolves_on_sync():
    raw = sample.build_sample_raw()
    group = f"sync:{sample.FAILOVER_GROUP}"
    key = f"topo:bigip:7:link:{group}"
    await _record(raw, 0)
    raw["sync_status"]["0"]["fields"]["status"] = "Not All Devices Synced"
    result = await _record(raw, 5)
    assert [(t["entity_id"], t["new_state"]) for t in result["alerts"]] == [(group, "degraded")]
    raw["sync_status"] = None
    await _record(raw, 10)
    (state,) = await db.list_topology_entity_states("bigip", 7, "link", entity_id=group)
    assert state["last_seen"] == _at(5) and state["state"] == "degraded"
    (warning,) = await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    assert warning["severity"] == "warning"
    result = await _record(sample.build_sample_raw(), 15)
    assert [r["entity_id"] for r in result["recoveries"]] == [group]
    assert not await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")


async def test_health_values_on_the_reporting_appliance_have_history_alerts_and_recovery(monkeypatch):
    monkeypatch.setattr(entity_values, "_RULE_STATES", {})
    device = "d:invented-chassis-a"
    prefix = f"topo:bigip:7:device:{device}:"
    rule = await db.create_alert_rule("Busy appliance", metrics.CPU_PCT, operator=">", value=80)

    async def open_keys():
        return {k for k in await db.list_open_monitoring_alert_keys(None, include_held=True) if k.startswith(prefix)}

    raw = sample.build_sample_raw()
    await _record(raw, 0)
    assert not await open_keys()
    health = raw["health"]
    _set_cpu(health, 94)
    health["memory"]["memory-host"]["children"]["0"]["fields"].update(
        memoryUsed=15_680_000_000, tmmMemoryUsed=7_600_000_000
    )
    health["logical_disks"][1]["vgFree"] = 0
    hardware = health["hardware"]
    hardware["chassis-fan-status-index"]["children"]["2"]["fields"]["status"] = "failed"
    hardware["chassis-power-supply-status-index"]["children"]["1"]["fields"]["status"] = "down"
    hardware["chassis-temperature-status-index"]["children"]["1"]["fields"]["temperature"] = 69
    health["interface_status"]["1.2"]["fields"]["status"] = "down"
    await _record(raw, 5)
    expected = {
        metrics.CPU_PCT: (26, 94, "warning", "CPU"),
        metrics.MEMORY_PCT: (60, 98, "critical", "memory"),
        metrics.TMM_MEMORY_PCT: (20, 95, "critical", "TMM"),
        metrics.DISK_PCT: (40, 100, "critical", "HD2"),
        metrics.POWER_SUPPLIES_DOWN: (0, 1, "critical", "power supply 1"),
        metrics.FANS_DOWN: (0, 1, "warning", "fan 2"),
        metrics.TEMPERATURE_C: (44, 69, "critical", "Inlet"),
        metrics.INTERFACES_DOWN: (0, 1, "warning", "1.2"),
    }
    opened = await open_keys()
    assert f"{prefix}rule:{rule}" in opened
    alerts = await db.get_monitoring_alerts(dedup_keys=[k for k in opened if ":value:" in k])
    assert {a["metric"] for a in alerts} == set(expected)
    for alert in alerts:
        _, value, severity, detail = expected[alert["metric"]]
        assert (alert["value"], alert["severity"]) == (value, severity)
        assert detail in alert["message"]

    # A restart and a collection with missing readings are not a recovery.
    entity_values._RULE_STATES.clear()
    await _record({**raw, "health": {}}, 10)
    assert await open_keys() == opened
    # Another source with the same device id cannot clear these alerts.
    await _record(sample.build_sample_raw(), 12, ref=8)
    assert await open_keys() == opened
    await _record(sample.build_sample_raw(), 15)
    assert not await open_keys()
    history = await db.get_topology_entity_value_history("bigip", 7, "device", device, now=_at(20))
    for metric, (normal, bad, _, _) in expected.items():
        assert [s["value"] for s in history[metric]["samples"]] == [normal, bad, None, normal]
        (day,) = history[metric]["daily"]
        assert day["samples"] == 3 and day["max"] == bad
    assert not await db.get_topology_entity_value_history("bigip", 7, "device", "d:invented-chassis-b", now=_at(20))


async def test_empty_fan_and_missing_disk_size_keep_builtin_and_custom_alerts_open(monkeypatch):
    monkeypatch.setattr(entity_values, "_RULE_STATES", {})
    prefix = "topo:bigip:7:device:d:invented-chassis-a:"
    rule = await db.create_alert_rule("Disk allocation", metrics.DISK_PCT, operator=">", value=85)
    keys = [prefix + "value:fan", prefix + "value:disk", f"{prefix}rule:{rule}"]
    raw = sample.build_sample_raw()
    health = raw["health"]
    fans = health["hardware"]["chassis-fan-status-index"]["children"]
    fans["2"]["fields"]["status"] = "failed"
    disks = health["logical_disks"]
    disks[1]["vgFree"] = 0
    # A known breach is actionable even when another disk wasn't read.
    first_size = disks[0].pop("size")
    await _record(raw, 0)
    opened = await db.get_monitoring_alerts(dedup_keys=keys, state="unresolved")
    assert {a["dedup_key"] for a in opened} == set(keys)
    fans["2"]["fields"] = {}
    disks[0]["size"] = first_size
    disks[1].pop("size")
    entity_values._RULE_STATES.clear()
    await _record(raw, 5)
    remaining = await db.get_monitoring_alerts(dedup_keys=keys, state="unresolved")
    assert {a["id"] for a in remaining} == {a["id"] for a in opened}
    await _record(sample.build_sample_raw(), 10)
    assert not await db.get_monitoring_alerts(dedup_keys=keys, state="unresolved")


async def test_unreadable_fan_count_fires_no_data_until_complete(monkeypatch):
    monkeypatch.setattr(entity_values, "_RULE_STATES", {})
    rule = await db.create_alert_rule("Fan count unread", metrics.FANS_DOWN, rule_type="no_data")
    key = f"topo:bigip:7:device:d:invented-chassis-a:rule:{rule}"
    raw = sample.build_sample_raw()
    fans = raw["health"]["hardware"]["chassis-fan-status-index"]["children"]
    fans["2"]["fields"] = {}
    await _record(raw, 0)
    (alert,) = await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    assert alert["alert_type"] == "no_data"

    await _record(sample.build_sample_raw(), 5)
    assert not await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")


async def test_disk_or_cpu_fires_on_high_cpu_and_needs_both_healthy_to_resolve(monkeypatch):
    monkeypatch.setattr(entity_values, "_RULE_STATES", {})
    cpu = {"metric": metrics.CPU_PCT, "operator": ">", "value": 80}
    rule = await db.create_alert_rule(
        "Disk or CPU busy", metrics.DISK_PCT, operator=">", value=85,
        conditions=json.dumps({"match": "any", "groups": [{"match": "all", "conditions": [cpu]}]}),
    )
    key = f"topo:bigip:7:device:d:invented-chassis-a:rule:{rule}"
    raw = sample.build_sample_raw()
    health = raw["health"]
    health["logical_disks"][1].pop("size")
    _set_cpu(health, 85)
    await _record(raw, 0)
    (opened,) = await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    assert opened["value"] is None

    entity_values._RULE_STATES.clear()
    _set_cpu(health, 26)
    await _record(raw, 5)
    (remaining,) = await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    assert remaining["id"] == opened["id"]

    await _record(sample.build_sample_raw(), 10)
    assert not await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")


async def test_zero_temperature_limit_does_not_mask_recovery_of_another_sensor():
    key = "topo:bigip:7:device:d:invented-chassis-a:value:temperature"
    raw = sample.build_sample_raw()
    sensors = raw["health"]["hardware"]["chassis-temperature-status-index"]["children"]
    inlet = sensors["1"]["fields"]
    sensors["2"]["fields"]["hiLimit"] = 0
    inlet["temperature"] = 69
    await _record(raw, 0)
    assert await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    inlet["temperature"] = 31
    del inlet["hiLimit"]
    await _record(raw, 5)
    assert await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    inlet["hiLimit"] = 65
    await _record(raw, 10)
    assert not await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")


def test_health_keeps_status_and_counters_without_inventing_missing_readings():
    raw = sample.build_sample_raw()
    raw["health"]["hardware"] = {}
    raw["health"]["interface_status"]["1.1"]["fields"]["counters.errorsOut"] = 3
    raw["health"]["memory"]["memory-host"]["children"]["0"]["fields"]["memoryUsed"] = "NaN"
    (row,) = metrics.entity_values(build_snapshot(raw))
    interface = next(i for i in row["detail"]["interfaces"] if i["name"] == "1.1")
    assert (interface["status"], interface["bits_in"], interface["bits_out"], interface["errors"]) == (
        "up", 8_000_000_000, 64_000_000_000, 3,
    )
    assert row["values"][metrics.INTERFACES_DOWN] == 0
    for metric in (metrics.MEMORY_PCT, metrics.POWER_SUPPLIES_DOWN, metrics.FANS_DOWN, metrics.TEMPERATURE_C):
        assert row["values"][metric] is None
    assert not metrics.alert_checks(row)
    del raw["health"]
    assert not metrics.entity_values(build_snapshot(raw))


def test_partial_sensor_tables_can_report_a_failure_but_cannot_confirm_recovery():
    raw = sample.build_sample_raw()
    health = raw["health"]
    fans = health["hardware"]["chassis-fan-status-index"]["children"]
    fans["1"]["fields"]["status"] = "unknown"
    fans["2"]["fields"]["status"] = "down"
    disks = health["logical_disks"]
    disks[0].pop("size")
    disks[1]["vgFree"] = 0
    sensors = health["hardware"]["chassis-temperature-status-index"]["children"]
    sensors["1"]["fields"].pop("temperature")
    sensors["2"]["fields"]["temperature"] = 80
    (row,) = metrics.entity_values(build_snapshot(raw))
    affected = {metrics.FAN, metrics.DISK, metrics.TEMPERATURE}
    assert {check["name"] for check in metrics.alert_checks(row)} == affected
    fans["2"]["fields"]["status"] = "up"
    disks[1]["vgFree"] = 429246
    sensors["2"]["fields"]["temperature"] = 44
    (row,) = metrics.entity_values(build_snapshot(raw))
    assert not metrics.alert_checks(row)
    assert affected.isdisjoint(metrics.cleared_alerts(row))


async def test_missing_server_ssl_profile_is_not_a_confirmed_detachment():
    raw = sample.build_sample_raw(now=START.timestamp())
    entity = f"cert:{sample.CERT_BACKEND}"
    key = f"topo:bigip:7:certificate:{entity}:expiry:expiring"
    await _record(raw, 0)
    (warning,) = await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
    raw["certificates"]["server_ssl_profiles"] = []
    for minute in (5, 10):
        await _record(raw, minute)
        (stored,) = await db.list_topology_entity_states("bigip", 7, "certificate", entity_id=entity)
        assert stored["last_seen"] == _at(0) and stored["meta"]["used_by"] == [sample.VS_API]
        (still_open,) = await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")
        assert still_open["id"] == warning["id"]
    virtual = next(v for v in raw["virtual_servers"] if v["fullPath"] == sample.VS_API)
    virtual["profiles"] = [p for p in virtual["profiles"] if p["fullPath"] != sample.PROFILE_BACKEND]
    await _record(raw, 15)
    assert not await db.list_topology_entity_states("bigip", 7, "certificate", entity_id=entity)
    assert not await db.get_monitoring_alerts(dedup_keys=[key], state="unresolved")


async def test_certificate_joins_and_expiry_tiers_survive_partial_and_older_collections():
    raw = sample.build_sample_raw(now=START.timestamp())
    records = {c["name"]: c for c in build_snapshot(raw)["certificates"]}
    assert records[sample.CERT_WWW]["used_by"] == [sample.VS_WWW_HTTPS, sample.VS_API]
    assert records[sample.CERT_CHAIN]["bundle"] and records[sample.CERT_CHAIN]["tracked"]
    assert not records[sample.CERT_DEFAULT]["tracked"]
    entity = f"cert:{sample.CERT_BACKEND}"
    prefix = f"topo:bigip:7:certificate:{entity}:expiry:"

    async def tiers():
        keys = await db.list_open_monitoring_alert_keys(None)
        return {k.removeprefix(prefix) for k in keys if k.startswith(prefix)}

    first = await _record(raw, 0)
    assert [(c["entity_id"], c["new_tier"]) for c in first["expiries"]] == [(entity, "expiring")]
    assert not (await _record(raw, 5))["expiries"]
    partial = sample.build_sample_raw()
    partial["virtual_servers"][0]["profiles"] = None
    await _record(partial, 10)
    partial = sample.build_sample_raw()
    partial["certificates"]["ssl_certificates"] = []
    await _record(partial, 12)
    partial = sample.build_sample_raw()
    inherited = next(
        p for p in partial["certificates"]["client_ssl_profiles"] if p["fullPath"] == sample.PROFILE_API
    )
    inherited["defaultsFrom"] = sample.PROFILE_API
    await _record(partial, 14)
    del partial["certificates"]
    await _record(partial, 15)
    (stored,) = await db.list_topology_entity_states("bigip", 7, "certificate", entity_id=entity)
    assert not stored["missing"] and stored["last_seen"] == _at(5)
    assert await tiers() == {"expiring"}
    backend = next(c for c in raw["certificates"]["ssl_certificates"] if c["fullPath"] == sample.CERT_BACKEND)
    backend["expirationDate"] = (START.timestamp() + 86400) * 1000
    await _record(raw, 20)
    assert await tiers() == {"critical"}
    backend.update(expirationDate="not a date", expirationString="2025-12-31T23:59:59Z")
    await _record(raw, 25)
    assert await tiers() == {"expired"}
    backend["expirationString"] = ""
    await _record(raw, 27)
    assert await tiers() == {"expired"}
    backend["expirationDate"] = START.timestamp() + 365 * 86400
    await _record(raw, 30)
    assert not await tiers()
    next(v for v in raw["virtual_servers"] if v["fullPath"] == sample.VS_API)["profiles"] = []
    await _record(raw, 35)
    assert not await db.list_topology_entity_states("bigip", 7, "certificate", entity_id=entity)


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
