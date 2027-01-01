"""The measured values of a vSphere source: their history, the built-in
alerts on them and the alert rules that use them
(``netcontrol.integrations.vsphere.metrics``,
``netcontrol.routes.entity_values`` and the value tables of
``routes.db.topology_availability``).

Every inventory is the invented one of ``netcontrol.integrations.vsphere.sample``,
changed by the test where it says so; no server is asked.

  * each value   - CPU, memory, storage, disk latency and traffic of a
                   host and of a virtual machine, the snapshot age of a
                   machine, the space of a datastore
  * a gap        - a value that was not read is stored as "not read" and
                   comes back with no value; it is no 0, it is left out of
                   the daily rollup, it raises nothing and resolves nothing
  * retention    - raw rows go with the monitoring retention, daily rows
                   stay for the SLA retention
  * alerts       - a full datastore, a host short of CPU, a host short of
                   memory, an old snapshot: each raised and resolved
  * alert rules  - a rule on one of the values, raised and resolved
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime

import netcontrol.routes.entity_values as entity_values
import netcontrol.routes.meraki_topology as topology
import netcontrol.routes.monitoring as monitoring_routes
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations.vsphere import metrics, sample, source

from source_build_wait import wait_for_build
from test_meraki_topology import api  # noqa: F401 - the fixture is used by name
from test_vsphere_collection import _FakeVsphere
from test_vsphere_source import _add, _no_build_left_running, _serve  # noqa: F401 - fixture by name

T0 = "2026-01-10 00:00:00"
T1 = "2026-01-10 01:00:00"
T2 = "2026-01-10 02:00:00"
T3 = "2026-01-10 03:00:00"
T4 = "2026-01-11 00:00:00"
NOON = datetime(2026, 1, 10, 12, tzinfo=UTC)

HOST_A = "HostSystem:host-21"
HOST_B = "HostSystem:host-22"
DATASTORE_A = "Datastore:datastore-41"
DATASTORE_B = "Datastore:datastore-42"
WEB = "vm:50210a11-1111-4aaa-8aaa-000000000101"
DB = "vm:50210a11-1111-4aaa-8aaa-000000000102"
BATCH = "vm:50210a11-1111-4aaa-8aaa-000000000103"
TIB = 2**40


def _raw(kind: str = "vcenter") -> dict:
    return copy.deepcopy(sample.build_sample_raw(kind))


def _named(raw: dict, key: str, name: str) -> dict:
    return next(row for row in raw[key] if row["name"] == name)


def _values(raw: dict, now: datetime = NOON) -> dict[str, dict]:
    return {row["entity_id"]: row for row in metrics.entity_values(raw, now)}


def _fill(raw: dict, name: str, percent: float) -> dict:
    """``raw`` with datastore ``name`` used to ``percent``."""
    datastore = _named(raw, "datastores", name)
    datastore["free_bytes"] = int(datastore["capacity_bytes"] * (100 - percent) / 100)
    return raw


async def _collect(org_ref: int, raw: dict, now: str) -> dict:
    """One stored collection, as ``_store_snapshot`` does it: the inventory
    hosts are noted, the availability recorded, then the values."""
    snapshot = source.build_snapshot(copy.deepcopy(raw))
    await topology._note_vsphere_inventory_hosts(snapshot)
    await tracking.record_snapshot_states("vsphere", org_ref, snapshot, snapshot_ref=f"at:{now}", now=now)
    return await entity_values.record_vsphere_values(org_ref, snapshot, now=now)


async def _open_keys() -> set[str]:
    return set(await db_module.list_open_monitoring_alert_keys(None, include_held=True))


async def _alert(key: str) -> dict:
    (found,) = await db_module.get_monitoring_alerts(dedup_keys=[key], limit=None)
    return found


def _built_in(org_ref: int, entity_type: str, entity_id: str, name: str) -> str:
    return f"topo:vsphere:{org_ref}:{entity_type}:{entity_id}:value:{name}"


def _rule_key(org_ref: int, entity_type: str, entity_id: str, rule_id: int) -> str:
    return f"topo:vsphere:{org_ref}:{entity_type}:{entity_id}:rule:{rule_id}"


async def _history(org_ref: int, entity_type: str, entity_id: str, now: str, days: int = 7) -> dict:
    return await db_module.get_topology_entity_value_history("vsphere", org_ref, entity_type, entity_id, days, now=now)


@pytest.fixture(autouse=True)
def _fresh_rule_states():
    entity_values._RULE_STATES.clear()
    yield
    entity_values._RULE_STATES.clear()


@pytest.fixture
def notices(monkeypatch):
    """The raised and the recovery notices of alerts, in order."""
    from routes.db import monitoring as db_monitoring

    events: list[tuple[str, dict]] = []

    async def _created(event: dict) -> None:
        events.append(("raised", event))

    async def _resolved(event: dict) -> None:
        events.append(("resolved", event))

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _created)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _created)
    return events


# ── Each value ───────────────────────────────────────────────────────────────


def test_every_metric_has_a_label_and_a_unit_and_belongs_to_a_kind():
    assert set(metrics.METRICS) == {m for names in metrics.KIND_METRICS.values() for m in names}
    assert all(described.label and described.unit for described in metrics.METRICS.values())
    assert all(name.startswith("vsphere_") for name in metrics.METRICS)
    # Every one can be named by an alert rule.
    assert all(monitoring_routes._is_rule_metric(name) for name in metrics.METRICS)
    assert not monitoring_routes._is_rule_metric("vsphere_made_up")


def test_the_values_of_a_host():
    host = _values(_raw())[HOST_A]
    assert (host["entity_type"], host["kind"], host["name"]) == ("device", "host", "esx-prod-01.example.com")
    assert set(host["values"]) == set(metrics.KIND_METRICS["host"])
    values = host["values"]
    # 4200 of 16 x 2400 MHz; 98304 of 262144 MB.
    assert values[metrics.CPU_MHZ] == 4200 and values[metrics.CPU_PCT] == pytest.approx(10.94)
    assert values[metrics.MEMORY_MB] == 98304 and values[metrics.MEMORY_PCT] == pytest.approx(37.5)
    # Both datastores it mounts: 2.5 of 4 TiB and 3 of 8 TiB.
    assert values[metrics.STORAGE_USED_BYTES] == 5.5 * TIB
    assert values[metrics.STORAGE_USED_PCT] == pytest.approx(45.83)
    assert values[metrics.DISK_LATENCY_MS] == 4.0
    assert (values[metrics.NET_IN_BPS], values[metrics.NET_OUT_BPS]) == (2000 * 8192.0, 1500 * 8192.0)


def test_the_values_of_a_virtual_machine():
    raw = _raw()
    _named(raw, "virtual_machines", "web-01")["snapshots"] = [
        {"name": "before upgrade", "created": "2026-01-02T12:00:00Z"},
        {"name": "after upgrade", "created": "2026-01-08T12:00:00Z"},
    ]
    machines = _values(raw)
    web = machines[WEB]
    assert (web["entity_type"], web["kind"], web["name"]) == ("device", "virtual_machine", "web-01")
    assert set(web["values"]) == set(metrics.KIND_METRICS["virtual_machine"])
    values = web["values"]
    assert values[metrics.CPU_MHZ] == 350
    # What its host gives it, and what the guest is using.
    assert (values[metrics.MEMORY_MB], values[metrics.GUEST_MEMORY_MB]) == (6144, 2048)
    assert values[metrics.STORAGE_USED_BYTES] == 30 * 2**30
    assert values[metrics.DISK_LATENCY_MS] == 2.0
    assert (values[metrics.NET_IN_BPS], values[metrics.NET_OUT_BPS]) == (300 * 8192.0, 120 * 8192.0)
    # The oldest of its snapshots, eight days before noon on the 10th.
    assert values[metrics.SNAPSHOT_AGE_DAYS] == 8.0
    assert web["detail"] == {"snapshot_name": "before upgrade", "snapshot_count": 2}
    # No snapshot is an age of 0, which is a value.
    assert machines[DB]["values"][metrics.SNAPSHOT_AGE_DAYS] == 0.0


def test_the_values_of_a_datastore():
    store = _values(_raw())[DATASTORE_A]
    assert (store["entity_type"], store["kind"], store["name"]) == ("service", "datastore", "ds-prod-ssd")
    assert store["values"] == {
        metrics.STORAGE_USED_PCT: 62.5,
        metrics.STORAGE_USED_BYTES: 2.5 * TIB,
        metrics.STORAGE_FREE_BYTES: 1.5 * TIB,
        metrics.STORAGE_CAPACITY_BYTES: 4 * TIB,
    }


def test_a_cluster_has_no_values_of_its_own():
    assert "ClusterComputeResource:domain-c10" not in _values(_raw())
    # Three hosts, four machines (the template is not collected), two datastores.
    assert len(_values(_raw())) == 9
    assert len(_values(_raw("esxi"))) == 4


def test_a_machine_that_is_switched_off_has_storage_and_snapshots_and_nothing_else():
    values = _values(_raw())[BATCH]["values"]
    assert values[metrics.STORAGE_USED_BYTES] == 30 * 2**30 and values[metrics.SNAPSHOT_AGE_DAYS] == 0.0
    for name in (metrics.CPU_MHZ, metrics.MEMORY_MB, metrics.GUEST_MEMORY_MB, metrics.DISK_LATENCY_MS):
        assert values[name] is None
    assert values[metrics.NET_IN_BPS] is None and values[metrics.NET_OUT_BPS] is None


def test_a_value_that_was_not_read_is_none_never_zero():
    raw = _raw()
    host = _named(raw, "hosts", "esx-prod-01.example.com")
    host.update(cpu_capacity_mhz=None, memory_usage_mb=None, disk_latency_ms=None, net_in_bps=None)
    _named(raw, "datastores", "ds-shared-nfs").update(free_bytes=None)
    _named(raw, "virtual_machines", "web-01").update(snapshots=None, storage_committed_bytes=None)
    found = _values(raw)
    values = found[HOST_A]["values"]
    # The use without the capacity is still a value; its share is not.
    assert values[metrics.CPU_MHZ] == 4200 and values[metrics.CPU_PCT] is None
    assert values[metrics.MEMORY_MB] is None and values[metrics.MEMORY_PCT] is None
    assert values[metrics.DISK_LATENCY_MS] is None and values[metrics.NET_IN_BPS] is None
    assert values[metrics.NET_OUT_BPS] == 1500 * 8192.0
    # One of the datastores it mounts has no free space read: no sum.
    assert values[metrics.STORAGE_USED_BYTES] is None and values[metrics.STORAGE_USED_PCT] is None
    store = found[DATASTORE_B]["values"]
    assert store[metrics.STORAGE_CAPACITY_BYTES] == 8 * TIB
    assert store[metrics.STORAGE_FREE_BYTES] is None and store[metrics.STORAGE_USED_PCT] is None
    web = found[WEB]["values"]
    assert web[metrics.SNAPSHOT_AGE_DAYS] is None and web[metrics.STORAGE_USED_BYTES] is None
    # Every metric of the kind is still there, to be stored as a gap.
    assert set(values) == set(metrics.KIND_METRICS["host"])


def test_a_host_sum_needs_the_whole_datastore_list():
    raw = _raw()
    raw["complete_lists"]["datastores"] = False
    values = _values(raw)[HOST_A]["values"]
    assert values[metrics.STORAGE_USED_BYTES] is None and values[metrics.STORAGE_USED_PCT] is None
    assert values[metrics.CPU_MHZ] == 4200


@pytest.mark.parametrize(
    ("snapshots", "expected"),
    [
        (None, (None, "", 0)),
        ("not a list", (None, "", 0)),
        ([], (0.0, "", 0)),
        ([{"name": "a", "created": "2026-01-09T12:00:00Z"}], (1.0, "a", 1)),
        # No zone: read as UTC. The oldest one counts.
        (
            [{"name": "new", "created": "2026-01-10T00:00:00"}, {"name": "old", "created": "2025-12-11T12:00:00Z"}],
            (30.0, "old", 2),
        ),
        # A creation time in the future (a clock that is off) is an age of 0.
        ([{"name": "ahead", "created": "2026-01-11T12:00:00Z"}], (0.0, "ahead", 1)),
        # Snapshots, and none with a time that can be read: unknown, not 0.
        ([{"name": "a", "created": "yesterday"}, {"name": "b"}], (None, "", 2)),
        ([{"name": "a", "created": "nonsense"}, {"name": "b", "created": "2026-01-08T12:00:00Z"}], (2.0, "b", 2)),
    ],
)
def test_the_age_of_the_oldest_snapshot(snapshots, expected):
    assert metrics.snapshot_age(snapshots, NOON) == expected


# ── The alert levels ─────────────────────────────────────────────────────────


def _row(kind: str, **values) -> dict:
    return {"name": "thing-01", "kind": kind, "values": values, "detail": {}}


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_row("datastore", **{metrics.STORAGE_USED_PCT: 84.9}), []),
        (_row("datastore", **{metrics.STORAGE_USED_PCT: 85.0}), [("datastore_full", "warning", 85.0)]),
        (_row("datastore", **{metrics.STORAGE_USED_PCT: 95.0}), [("datastore_full", "critical", 95.0)]),
        (_row("host", **{metrics.CPU_PCT: 91.0, metrics.MEMORY_PCT: 50.0}), [("host_cpu", "warning", 90.0)]),
        (_row("host", **{metrics.CPU_PCT: 10.0, metrics.MEMORY_PCT: 97.0}), [("host_memory", "critical", 95.0)]),
        (_row("virtual_machine", **{metrics.SNAPSHOT_AGE_DAYS: 6.9}), []),
        (_row("virtual_machine", **{metrics.SNAPSHOT_AGE_DAYS: 400.0}), [("old_snapshot", "warning", 7.0)]),
        # Not read: nothing.
        (_row("datastore", **{metrics.STORAGE_USED_PCT: None}), []),
        (_row("host", **{metrics.CPU_PCT: None, metrics.MEMORY_PCT: None}), []),
        # A host's own storage share raises no datastore alert.
        (_row("host", **{metrics.STORAGE_USED_PCT: 99.0}), []),
    ],
)
def test_the_levels_of_the_built_in_alerts(row, expected):
    assert [(c["name"], c["severity"], c["threshold"]) for c in metrics.alert_checks(row)] == expected


def test_only_a_value_that_was_read_and_is_under_its_level_clears_an_alert():
    assert metrics.cleared_alerts(_row("datastore", **{metrics.STORAGE_USED_PCT: 60.0})) == ["datastore_full"]
    assert metrics.cleared_alerts(_row("datastore", **{metrics.STORAGE_USED_PCT: 90.0})) == []
    assert metrics.cleared_alerts(_row("datastore", **{metrics.STORAGE_USED_PCT: None})) == []
    host = _row("host", **{metrics.CPU_PCT: None, metrics.MEMORY_PCT: 20.0})
    assert metrics.cleared_alerts(host) == ["host_memory"]
    assert metrics.cleared_alerts(_row("virtual_machine", **{metrics.SNAPSHOT_AGE_DAYS: 0.0})) == ["old_snapshot"]


def test_the_alert_texts_name_the_thing_and_the_value():
    store = _values(_fill(_raw(), "ds-prod-ssd", 96))[DATASTORE_A]
    (check,) = metrics.alert_checks(store)
    assert check["message"] == "Datastore ds-prod-ssd is 96.0% full (163.8 GB free of 4096.0 GB)"
    raw = _raw()
    _named(raw, "virtual_machines", "web-01")["snapshots"] = [
        {"name": "before upgrade", "created": "2025-12-31T12:00:00Z"},
        {"name": "later", "created": "2026-01-09T12:00:00Z"},
    ]
    (check,) = metrics.alert_checks(_values(raw)[WEB])
    assert check["message"] == (
        'Virtual machine web-01 has a snapshot ("before upgrade") that is 10 days old, 2 snapshots in all'
    )


# ── History, gaps, rollups, retention ────────────────────────────────────────


async def test_each_value_is_kept_per_collection_with_its_daily_rollup():
    first = _raw()
    assert (await _collect(61, first, T0))["stored"] == sum(len(row["values"]) for row in metrics.entity_values(first))
    busier = _raw()
    _named(busier, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=9600, disk_latency_ms=12.0)
    await _collect(61, busier, T1)

    history = await _history(61, "device", HOST_A, T1)
    assert set(history) == set(metrics.KIND_METRICS["host"])
    assert history[metrics.CPU_MHZ]["samples"] == [
        {"sampled_at": T0, "value": 4200.0},
        {"sampled_at": T1, "value": 9600.0},
    ]
    assert [s["value"] for s in history[metrics.CPU_PCT]["samples"]] == [pytest.approx(10.94), 25.0]
    assert [s["value"] for s in history[metrics.DISK_LATENCY_MS]["samples"]] == [4.0, 12.0]
    assert history[metrics.CPU_MHZ]["daily"] == [
        {"day": "2026-01-10", "avg": 6900.0, "min": 4200.0, "max": 9600.0, "samples": 2}
    ]
    # A virtual machine and a datastore, each with every metric of its kind.
    machine = await _history(61, "device", WEB, T1)
    assert set(machine) == set(metrics.KIND_METRICS["virtual_machine"])
    assert [s["value"] for s in machine[metrics.NET_IN_BPS]["samples"]] == [300 * 8192.0] * 2
    store = await _history(61, "service", DATASTORE_A, T1)
    assert set(store) == set(metrics.KIND_METRICS["datastore"])
    # A size in bytes is kept exactly.
    assert store[metrics.STORAGE_CAPACITY_BYTES]["samples"][0]["value"] == 4 * TIB
    assert store[metrics.STORAGE_FREE_BYTES]["daily"][0]["avg"] == 1.5 * TIB
    # Another source's values are not mixed in.
    assert await _history(62, "device", HOST_A, T1) == {}


async def test_a_value_that_was_not_read_is_a_gap_in_the_history():
    await _collect(63, _raw(), T0)
    lost = _raw()
    # The performance read failed for this host, and its CPU did not come back.
    _named(lost, "hosts", "esx-prod-01.example.com").update(
        cpu_usage_mhz=None, disk_latency_ms=None, net_in_bps=None, net_out_bps=None
    )
    await _collect(63, lost, T1)
    await _collect(63, _raw(), T2)

    history = await _history(63, "device", HOST_A, T2)
    for name in (metrics.CPU_MHZ, metrics.CPU_PCT, metrics.DISK_LATENCY_MS, metrics.NET_IN_BPS, metrics.NET_OUT_BPS):
        samples = history[name]["samples"]
        # A point at the time of the collection, with no value: neither left
        # out (the line would be drawn across it) nor 0.
        assert [s["sampled_at"] for s in samples] == [T0, T1, T2], name
        assert samples[1]["value"] is None and samples[0]["value"] is not None and samples[2]["value"] is not None
        # The rollup of the day counts what was read.
        assert history[name]["daily"][0]["samples"] == 2, name
    assert history[metrics.CPU_MHZ]["daily"][0] == {
        "day": "2026-01-10",
        "avg": 4200.0,
        "min": 4200.0,
        "max": 4200.0,
        "samples": 2,
    }
    # What was read at that collection is there as usual.
    assert [s["value"] for s in history[metrics.MEMORY_MB]["samples"]] == [98304.0] * 3


async def test_a_metric_never_read_has_gaps_only_and_no_rollup():
    raw = _raw()
    for host in raw["hosts"]:
        host.update(disk_latency_ms=None)
    await _collect(64, raw, T0)
    history = await _history(64, "device", HOST_A, T0)
    assert history[metrics.DISK_LATENCY_MS] == {"samples": [{"sampled_at": T0, "value": None}], "daily": []}


async def test_a_collection_recorded_twice_counts_once():
    """A restart between storing a collection and finishing it runs the
    recording again: nothing is stored a second time."""
    raw = _raw()
    first = await _collect(65, raw, T0)
    again = await _collect(65, raw, T0)
    assert first["stored"] > 0 and again["stored"] == 0
    history = await _history(65, "device", HOST_A, T0)
    assert len(history[metrics.CPU_MHZ]["samples"]) == 1 and history[metrics.CPU_MHZ]["daily"][0]["samples"] == 1


async def test_raw_values_age_out_and_the_daily_rollups_stay():
    await _collect(66, _raw(), T0)
    await _collect(66, _raw(), T4)
    # Everything here is far older than a day: the raw rows go, and with a
    # long SLA retention the daily rows stay.
    assert await db_module.purge_topology_entity_metrics(1, 36500) > 0
    history = await _history(66, "device", HOST_A, T4, days=7)
    assert history[metrics.CPU_MHZ]["samples"] == []
    assert [d["day"] for d in history[metrics.CPU_MHZ]["daily"]] == ["2026-01-10", "2026-01-11"]
    assert ("vsphere", 66, "device", HOST_A) in await db_module.list_topology_entities_with_values(7, now=T4)
    # Past the SLA retention the daily rows go too.
    await db_module.purge_topology_entity_metrics(1, 1)
    assert await _history(66, "device", HOST_A, T4, days=7) == {}
    assert await db_module.list_topology_entities_with_values(7, now=T4) == set()


async def test_the_retention_pass_prunes_the_values(monkeypatch):
    names = [name for name, _step in monitoring_routes._retention_steps(30, 400)]
    # The step that prunes the link measurements prunes these tables too.
    assert "topology_entity_metrics" in names


# ── Built-in alerts: raised and resolved ─────────────────────────────────────


async def test_a_datastore_filling_up_is_raised_escalated_and_resolved(notices):
    key = _built_in(71, "service", DATASTORE_A, "datastore_full")
    await _collect(71, _raw(), T0)
    assert key not in await _open_keys() and notices == []

    counts = await _collect(71, _fill(_raw(), "ds-prod-ssd", 90), T1)
    assert counts["raised"] == 1 and key in await _open_keys()
    alert = await _alert(key)
    assert alert["severity"] == "warning" and alert["metric"] == metrics.STORAGE_USED_PCT
    assert alert["host_id"] is None and alert["subject_kind"] == "entity"
    assert alert["subject_ref"] == f"vsphere:71:service:{DATASTORE_A}"
    assert alert["value"] == pytest.approx(90.0, abs=0.01) and alert["threshold"] == 85.0
    assert "ds-prod-ssd" in alert["message"] and "% full" in alert["message"]
    assert [kind for kind, _event in notices] == ["raised"]

    # Still filling: the same alert, now critical.
    await _collect(71, _fill(_raw(), "ds-prod-ssd", 97), T2)
    assert (await _alert(key))["severity"] == "critical"
    assert len(await db_module.get_monitoring_alerts(dedup_keys=[key], limit=None)) == 1

    counts = await _collect(71, _raw(), T3)
    assert counts["resolved"] == 1 and key not in await _open_keys()
    assert (await _alert(key))["acknowledged_by"] == "auto-resolved"
    assert notices[-1][0] == "resolved" and notices[-1][1]["dedup_key"] == key


async def test_a_host_short_of_cpu_is_raised_and_resolved(notices):
    key = _built_in(72, "device", HOST_A, "host_cpu")
    busy = _raw()
    _named(busy, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=36000)  # 93.75 %
    await _collect(72, busy, T0)
    alert = await _alert(key)
    assert alert["severity"] == "warning" and alert["metric"] == metrics.CPU_PCT
    assert alert["message"] == "Host esx-prod-01.example.com is using 93.8% of its CPU"
    # The other hosts and its memory are fine.
    assert {k for k in await _open_keys() if ":value:" in k} == {key}

    await _collect(72, _raw(), T1)
    assert key not in await _open_keys() and notices[-1][0] == "resolved"


async def test_a_host_short_of_memory_is_raised_on_its_inventory_host_and_resolved(notices):
    group_id = await db_module.create_group("hypervisors")
    host_id = int(await db_module.add_host(int(group_id), "esx-prod-01", "192.0.2.61", "linux"))
    key = _built_in(73, "device", HOST_A, "host_memory")
    full = _raw()
    _named(full, "hosts", "esx-prod-01.example.com").update(memory_usage_mb=255000)  # 97.3 %
    await _collect(73, full, T0)
    (alert,) = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alert["dedup_key"] == key and alert["severity"] == "critical"
    assert alert["metric"] == metrics.MEMORY_PCT and alert["threshold"] == 95.0
    assert "97.3% of its memory" in alert["message"]

    await _collect(73, _raw(), T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alert["acknowledged"] and alert["acknowledged_by"] == "auto-resolved"
    assert [kind for kind, _event in notices] == ["raised", "resolved"]


async def test_an_old_snapshot_is_raised_and_resolved_when_it_is_deleted(notices):
    key = _built_in(74, "device", WEB, "old_snapshot")
    kept = _raw()
    _named(kept, "virtual_machines", "web-01")["snapshots"] = [
        {"name": "before upgrade", "created": "2026-01-05T00:00:00Z"}
    ]
    # Five days old: not yet.
    await _collect(74, kept, T0)
    assert key not in await _open_keys()
    # A week later it is.
    counts = await _collect(74, kept, "2026-01-17 00:00:00")
    assert counts["raised"] == 1
    alert = await _alert(key)
    assert alert["severity"] == "warning" and alert["metric"] == metrics.SNAPSHOT_AGE_DAYS
    assert alert["value"] == 12.0 and alert["threshold"] == 7.0 and "before upgrade" in alert["message"]

    await _collect(74, _raw(), "2026-01-17 01:00:00")
    assert key not in await _open_keys() and notices[-1][0] == "resolved"


async def test_a_value_that_was_not_read_resolves_nothing_and_raises_nothing(notices):
    store_key = _built_in(75, "service", DATASTORE_A, "datastore_full")
    snap_key = _built_in(75, "device", WEB, "old_snapshot")
    cpu_key = _built_in(75, "device", HOST_A, "host_cpu")
    bad = _fill(_raw(), "ds-prod-ssd", 96)
    _named(bad, "virtual_machines", "web-01")["snapshots"] = [{"name": "old", "created": "2025-12-01T00:00:00Z"}]
    _named(bad, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=37000)
    await _collect(75, bad, T0)
    assert {store_key, snap_key, cpu_key} <= await _open_keys()
    notices.clear()

    # The next collection reads none of the three values.
    blind = _raw()
    _named(blind, "datastores", "ds-prod-ssd").update(free_bytes=None)
    _named(blind, "virtual_machines", "web-01").update(snapshots=None)
    _named(blind, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=None)
    counts = await _collect(75, blind, T1)
    assert counts["resolved"] == 0 and counts["raised"] == 0
    assert {store_key, snap_key, cpu_key} <= await _open_keys() and notices == []

    # A collection whose datastore part failed says nothing about it either.
    partial = _raw()
    partial["datastores"] = []
    partial["sections"]["datastores"].update(complete=False, objects=0, pages=0, error="not read")
    partial["complete_lists"]["datastores"] = False
    partial["complete"] = False
    _named(partial, "virtual_machines", "web-01").update(snapshots=None)
    _named(partial, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=None)
    await _collect(75, partial, T2)
    assert {store_key, snap_key, cpu_key} <= await _open_keys() and notices == []

    # Read again, and fine: all three resolve.
    await _collect(75, _raw(), T3)
    assert not {store_key, snap_key, cpu_key} & await _open_keys()
    assert [kind for kind, _event in notices] == ["resolved"] * 3


async def test_a_muted_datastore_raises_nothing_and_a_mute_closes_its_alert(notices):
    key = _built_in(76, "service", DATASTORE_A, "datastore_full")
    await _collect(76, _fill(_raw(), "ds-prod-ssd", 96), T0)
    assert key in await _open_keys()
    mute = await db_module.create_topology_mute(
        "vsphere", 76, "entity", entity_type="service", entity_id=DATASTORE_A, reason="being emptied", created_by="t"
    )
    notices.clear()
    assert await tracking.mute_entities(mute) >= 1
    assert key not in await _open_keys()
    # Still full while muted: nothing is raised, and no recovery was announced.
    counts = await _collect(76, _fill(_raw(), "ds-prod-ssd", 97), T1)
    assert counts["raised"] == 0 and key not in await _open_keys() and notices == []
    # The values are kept all the same.
    history = await _history(76, "service", DATASTORE_A, T1)
    assert [s["value"] for s in history[metrics.STORAGE_USED_PCT]["samples"]] == [pytest.approx(96.0, abs=0.01), 97.0]


async def test_a_datastore_that_is_gone_takes_its_alert_with_it(notices):
    key = _built_in(77, "service", DATASTORE_B, "datastore_full")
    await _collect(77, _fill(_raw(), "ds-shared-nfs", 96), T0)
    assert key in await _open_keys()
    notices.clear()
    gone = _raw()
    gone["datastores"].remove(_named(gone, "datastores", "ds-shared-nfs"))
    for row in gone["hosts"] + gone["virtual_machines"]:
        row["datastores"] = [ref for ref in row["datastores"] if ref != DATASTORE_B]
    await _collect(77, gone, T1)
    assert key not in await _open_keys()
    # Removed, not recovered: no recovery notice.
    assert [kind for kind, _event in notices] == []


async def test_an_alert_suppression_of_the_metric_holds_the_alert_back():
    key = _built_in(78, "service", DATASTORE_A, "datastore_full")
    suppression = await db_module.create_alert_suppression(
        "quiet storage", metric=metrics.STORAGE_USED_PCT, ends_at="2099-01-01 00:00:00", created_by="t"
    )
    await _collect(78, _fill(_raw(), "ds-prod-ssd", 96), T0)
    assert key not in await _open_keys()
    await db_module.delete_alert_suppression(suppression)
    await _collect(78, _fill(_raw(), "ds-prod-ssd", 96), T1)
    assert key in await _open_keys()


async def test_deleting_the_source_closes_the_alerts_on_its_values(notices):
    key = _built_in(79, "service", DATASTORE_A, "datastore_full")
    other = _built_in(791, "service", DATASTORE_A, "datastore_full")
    await _collect(79, _fill(_raw(), "ds-prod-ssd", 96), T0)
    await _collect(791, _fill(_raw(), "ds-prod-ssd", 96), T0)
    notices.clear()
    assert await entity_values.close_source_alerts(79) == 1
    # Source 791 shares the first digits of its number, and nothing else.
    assert key not in await _open_keys() and other in await _open_keys() and notices == []


# ── Alert rules ──────────────────────────────────────────────────────────────


async def test_an_alert_rule_on_a_value_is_raised_and_resolved(notices):
    rule_id = await db_module.create_alert_rule(
        "Slow disks", metrics.DISK_LATENCY_MS, operator=">=", value=20, severity="warning", critical_value=50
    )
    key = _rule_key(81, "device", WEB, rule_id)
    await _collect(81, _raw(), T0)
    assert key not in await _open_keys()

    slow = _raw()
    _named(slow, "virtual_machines", "web-01").update(disk_latency_ms=31.0)
    counts = await _collect(81, slow, T1)
    assert counts["raised"] == 1
    alert = await _alert(key)
    assert alert["rule_id"] == rule_id and alert["alert_type"] == "threshold" and alert["severity"] == "warning"
    assert alert["metric"] == metrics.DISK_LATENCY_MS and alert["value"] == 31.0 and alert["threshold"] == 20.0
    assert alert["message"].startswith("web-01: Rule 'Slow disks'") and alert["subject_kind"] == "entity"
    # No other machine or host crossed it.
    assert {k for k in await _open_keys() if ":rule:" in k} == {key}

    # Past the critical level: the same alert, raised to critical.
    _named(slow, "virtual_machines", "web-01").update(disk_latency_ms=80.0)
    await _collect(81, slow, T2)
    assert (await _alert(key))["severity"] == "critical"

    counts = await _collect(81, _raw(), T3)
    assert counts["resolved"] == 1 and key not in await _open_keys()
    assert notices[-1][0] == "resolved" and notices[-1][1]["dedup_key"] == key


@pytest.mark.parametrize(("consecutive", "duration_minutes"), [(2, 0), (1, 60)])
async def test_rule_hold_survives_a_restart_between_collections(consecutive, duration_minutes):
    rule_id = await db_module.create_alert_rule(
        "Slow disks",
        metrics.DISK_LATENCY_MS,
        operator=">=",
        value=20,
        consecutive=consecutive,
        duration_minutes=duration_minutes,
    )
    slow = _raw()
    _named(slow, "virtual_machines", "web-01").update(disk_latency_ms=31.0)
    key = _rule_key(87, "device", WEB, rule_id)
    await _collect(87, slow, T0)
    assert key not in await _open_keys()

    entity_values._RULE_STATES.clear()
    await _collect(87, slow, T1)
    assert {k for k in await _open_keys() if k.endswith(f":rule:{rule_id}")} == {key}


async def test_a_rule_neither_fires_nor_resolves_on_a_value_that_was_not_read():
    rule_id = await db_module.create_alert_rule("Busy host", metrics.CPU_PCT, operator=">", value=80)
    key = _rule_key(82, "device", HOST_A, rule_id)
    busy = _raw()
    _named(busy, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=36000)
    await _collect(82, busy, T0)
    assert key in await _open_keys()
    blind = _raw()
    _named(blind, "hosts", "esx-prod-01.example.com").update(cpu_usage_mhz=None)
    counts = await _collect(82, blind, T1)
    assert counts == {"stored": counts["stored"], "raised": 0, "resolved": 0} and key in await _open_keys()
    # A missing reading after a restart still leaves the alert open.
    entity_values._RULE_STATES.clear()
    await _collect(82, blind, T2)
    assert key in await _open_keys()
    await _collect(82, _raw(), T3)
    assert key not in await _open_keys()


async def test_a_rule_applies_to_the_kinds_that_have_its_metric_only():
    # A no-data rule on the snapshot age: hosts and datastores have no such
    # value and must not count as "no data".
    rule_id = await db_module.create_alert_rule(
        "Snapshots unread", metrics.SNAPSHOT_AGE_DAYS, rule_type="no_data", severity="warning"
    )
    raw = _raw()
    _named(raw, "virtual_machines", "db-01").update(snapshots=None)
    await _collect(83, raw, T0)
    assert {k for k in await _open_keys() if ":rule:" in k} == {_rule_key(83, "device", DB, rule_id)}
    await _collect(83, _raw(), T1)
    assert not {k for k in await _open_keys() if ":rule:" in k}


async def test_a_scoped_rule_takes_in_the_inventory_host_and_nothing_else():
    group_id = int(await db_module.create_group("hypervisors"))
    host_id = int(await db_module.add_host(group_id, "esx-prod-01", "192.0.2.61", "linux"))
    scoped = await db_module.create_alert_rule(
        "This host's memory", metrics.MEMORY_MB, operator=">", value=1000, host_id=host_id
    )
    await _collect(84, _raw(), T0)
    # Host B and the machines use more than 1000 MB too, but are no inventory hosts.
    assert {k for k in await _open_keys() if ":rule:" in k} == {_rule_key(84, "device", HOST_A, scoped)}
    (alert,) = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alert["rule_id"] == scoped


async def test_a_poll_of_an_inventory_host_never_judges_these_rules():
    from snmp_health_fakes import evaluate, open_alerts, res

    group_id = int(await db_module.create_group("switches"))
    host_id = int(await db_module.add_host(group_id, "sw-01", "192.0.2.71", "cisco_ios"))
    await db_module.create_alert_rule("No latency read", metrics.DISK_LATENCY_MS, rule_type="no_data")
    rules = await db_module.get_alert_rules(enabled_only=True)
    result = {**res(host_id), "poll_status": "ok", "cpu_percent": 5.0, "memory_percent": 5.0}
    assert await evaluate(host_id, group_id, result, rules, hostname="sw-01") == 0
    # No poll reads a vSphere value: that is not "no data" for a switch.
    assert await open_alerts(host_id) == {}


async def test_a_deleted_or_disabled_rule_closes_its_alerts(notices):
    rule_id = await db_module.create_alert_rule("Busy host", metrics.CPU_PCT, operator=">", value=5)
    await _collect(85, _raw(), T0)
    keys = {k for k in await _open_keys() if k.endswith(f":rule:{rule_id}")}
    assert len(keys) == 3  # the three hosts
    notices.clear()
    await db_module.update_alert_rule(rule_id, enabled=0)
    counts = await _collect(85, _raw(), T1)
    assert counts["resolved"] == 3 and not keys & await _open_keys()
    # The rule went away; nothing recovered.
    assert [kind for kind, _event in notices] == []


async def test_a_rule_alert_of_a_muted_or_missing_entity():
    rule_id = await db_module.create_alert_rule("Any traffic", metrics.NET_IN_BPS, operator=">", value=1)
    await _collect(86, _raw(), T0)
    web, db = _rule_key(86, "device", WEB, rule_id), _rule_key(86, "device", DB, rule_id)
    assert {web, db} <= await _open_keys()
    # The machine part of the next collection failed: its alerts stay.
    partial = _raw()
    partial["virtual_machines"] = []
    partial["sections"]["virtual_machines"].update(complete=False, objects=0, pages=0, error="not read")
    partial["complete_lists"]["virtual_machines"] = False
    partial["complete"] = False
    await _collect(86, partial, T1)
    assert {web, db} <= await _open_keys()
    # Muted: its rule alert is closed and not raised again.
    await db_module.create_topology_mute(
        "vsphere", 86, "entity", entity_type="device", entity_id=WEB, reason="noisy", created_by="t"
    )
    await _collect(86, _raw(), T2)
    assert web not in await _open_keys() and db in await _open_keys()
    # Gone from a complete collection: closed with it.
    gone = _raw()
    gone["virtual_machines"].remove(_named(gone, "virtual_machines", "db-01"))
    await _collect(86, gone, T3)
    assert db not in await _open_keys()


# ── Through the API ──────────────────────────────────────────────────────────


def test_api_a_collection_stores_the_values_and_the_entity_view_shows_them(api, monkeypatch):  # noqa: F811
    fake = _FakeVsphere()
    # One machine's values cannot be read at this collection.
    fake.perf_refused = {f"{sample.VM_DB.type}:{sample.VM_DB.value}"}
    _serve(monkeypatch, fake)
    org = _add(api)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "completed", job
    assert fake.counts["QueryPerf"] >= 2

    summary = api.get(f"/api/availability/topology/summary?provider=vsphere&org_ref={org['id']}&days=1").json()
    measured = {e["entity_id"] for e in summary["entities"] if e["has_values"]}
    assert {HOST_A, WEB, DB, DATASTORE_A} <= measured
    assert "ClusterComputeResource:domain-c10" not in measured

    def series(entity_type: str, entity_id: str) -> dict[str, dict]:
        resp = api.get(
            "/api/availability/topology/metrics",
            params={"provider": "vsphere", "org_ref": org["id"], "entity_type": entity_type, "entity_id": entity_id},
        )
        assert resp.status_code == 200, resp.text
        return {entry["metric"]: entry for entry in resp.json()["values"]}

    host = series("device", HOST_A)
    assert list(host) == [name for name in metrics.METRICS if name in metrics.KIND_METRICS["host"]]
    assert host[metrics.CPU_PCT]["label"] == "CPU used" and host[metrics.CPU_PCT]["unit"] == "%"
    assert host[metrics.DISK_LATENCY_MS]["samples"][0]["value"] == 4.0
    assert host[metrics.NET_IN_BPS]["unit"] == "bps"
    # The machine that was refused: a point with no value, and no rollup.
    refused = series("device", DB)
    assert [s["value"] for s in refused[metrics.DISK_LATENCY_MS]["samples"]] == [None]
    assert refused[metrics.DISK_LATENCY_MS]["daily"] == []
    assert refused[metrics.CPU_MHZ]["samples"][0]["value"] == 350.0
    store = series("service", DATASTORE_A)
    assert store[metrics.STORAGE_USED_PCT]["samples"][0]["value"] == 62.5
    # A cluster has no values of its own.
    assert series("service", "ClusterComputeResource:domain-c10") == {}


def test_api_a_rule_on_a_vsphere_value_is_accepted(api):  # noqa: F811
    created = api.post(
        "/api/monitoring/rules",
        json={"name": "Datastores at 70", "metric": metrics.STORAGE_USED_PCT, "operator": ">=", "value": 70},
    )
    assert created.status_code == 201, created.text
    refused = api.post(
        "/api/monitoring/rules", json={"name": "Typo", "metric": "vsphere_storage_pct", "operator": ">=", "value": 70}
    )
    assert refused.status_code == 400
