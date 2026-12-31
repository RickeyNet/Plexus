"""Availability of what a vSphere collection reads
(``netcontrol.integrations.vsphere.availability`` and the shared tracker,
``netcontrol.routes.topology_availability``).

Every inventory is the invented one of ``netcontrol.integrations.vsphere.sample``,
changed by the test where it says so; no server is asked.

  * the state rules  - every state of a host, a virtual machine, a
                       datastore and a cluster
  * the entities     - what the sample vCenter and ESXi host are tracked as
  * no outage        - a machine someone switched off, a host in
                       maintenance mode: no downtime, no alert, and an open
                       alert is not closed by it
  * an outage        - a state change, its outage, the uptime, an alert
                       raised once and resolved on the inventory host
  * a lost vCenter   - a collection that fails stores nothing and changes
                       no state; a part that was not read makes nothing
                       down and removes nothing
  * SLA              - an uptime target over hosts and machines
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime

import netcontrol.routes.meraki_topology as topology
import netcontrol.routes.monitoring as monitoring_routes
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations import availability
from netcontrol.integrations.vsphere import availability as rules, sample, source

from source_build_wait import wait_for_build
from test_meraki_topology import api  # noqa: F401 - the fixture is used by name
from test_vsphere_collection import _FakeVsphere
from test_vsphere_source import _add, _no_build_left_running, _serve, _untrusted  # noqa: F401 - fixture by name

T0 = "2026-01-01 00:00:00"
T1 = "2026-01-02 00:00:00"
T2 = "2026-01-03 00:00:00"
T3 = "2026-01-04 00:00:00"

HOST_A = "HostSystem:host-21"
HOST_B = "HostSystem:host-22"
HOST_LAB = "HostSystem:host-32"
CLUSTER = "ClusterComputeResource:domain-c10"
STANDALONE = "ComputeResource:domain-s30"
DATASTORE_A = "Datastore:datastore-41"
DATASTORE_B = "Datastore:datastore-42"
WEB = "vm:50210a11-1111-4aaa-8aaa-000000000101"
DB = "vm:50210a11-1111-4aaa-8aaa-000000000102"
BATCH = "vm:50210a11-1111-4aaa-8aaa-000000000103"
LAB = "vm:50210a11-1111-4aaa-8aaa-000000000105"


def _raw(kind: str = "vcenter") -> dict:
    return copy.deepcopy(sample.build_sample_raw(kind))


def _snapshot(raw: dict) -> dict:
    return source.build_snapshot(copy.deepcopy(raw))


def _named(raw: dict, key: str, name: str) -> dict:
    return next(row for row in raw[key] if row["name"] == name)


def _states(raw: dict, org_ref: int = 1) -> dict[str, availability.EntityState]:
    return {e.entity_id: e for e in availability.extract_entity_states("vsphere", org_ref, _snapshot(raw))}


def _part_not_read(raw: dict, key: str) -> dict:
    """``raw`` as the collector returns it when the part ``key`` failed."""
    raw = copy.deepcopy(raw)
    raw[key] = []
    raw["sections"][key].update(complete=False, objects=0, pages=0, error="Could not reach the vSphere server")
    raw["complete_lists"][key] = False
    raw["complete"] = False
    return raw


async def _stored(org_ref: int) -> dict[str, dict]:
    return {str(s["entity_id"]): s for s in await db_module.list_topology_entity_states("vsphere", org_ref)}


async def _record(org_ref: int, raw: dict, now: str) -> dict:
    return await tracking.record_snapshot_states("vsphere", org_ref, _snapshot(raw), snapshot_ref=f"at:{now}", now=now)


@pytest.fixture
def notifications(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


# ── The state rules ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ({"connection_state": "connected", "power_state": "poweredOn", "status": "green"}, ("up", "connected")),
        ({"connection_state": "connected", "power_state": "poweredOn", "status": "gray"}, ("up", "connected")),
        (
            {"connection_state": "connected", "power_state": "poweredOn", "status": "yellow"},
            ("degraded", "yellow status"),
        ),
        ({"connection_state": "connected", "power_state": "poweredOn", "status": "red"}, ("degraded", "red status")),
        ({"connection_state": "notResponding", "power_state": "poweredOn"}, ("down", "not responding")),
        ({"connection_state": "connected", "power_state": "poweredOff"}, ("down", "powered off")),
        # Taken out of service on purpose: no outage.
        (
            {"connection_state": "connected", "power_state": "poweredOn", "maintenance": True, "status": "red"},
            ("unknown", "maintenance mode"),
        ),
        # Restarted while in maintenance mode: still no outage.
        (
            {"connection_state": "notResponding", "power_state": "poweredOff", "maintenance": True},
            ("unknown", "maintenance mode"),
        ),
        ({"connection_state": "connected", "power_state": "standBy"}, ("unknown", "standby")),
        ({"connection_state": "disconnected", "power_state": "poweredOn"}, ("unknown", "disconnected")),
        # Not read: never a state.
        ({"connection_state": "", "power_state": "poweredOff", "maintenance": None}, ("unknown", "")),
        ({"connection_state": "connected", "power_state": ""}, ("unknown", "")),
    ],
)
def test_host_states(host, expected):
    assert rules.host_state(host) == expected


@pytest.mark.parametrize(
    ("vm", "expected"),
    [
        ({"power_state": "poweredOn", "connection_state": "connected", "status": "green"}, ("up", "running")),
        ({"power_state": "poweredOn", "connection_state": "connected", "status": "red"}, ("degraded", "red status")),
        ({"power_state": "poweredOn", "connection_state": "inaccessible"}, ("down", "inaccessible")),
        ({"power_state": "poweredOn", "connection_state": "invalid"}, ("down", "invalid")),
        # Switched off by someone: no outage, whatever else vCenter says of it.
        ({"power_state": "poweredOff", "connection_state": "connected", "status": "green"}, ("unknown", "powered off")),
        ({"power_state": "poweredOff", "connection_state": "inaccessible"}, ("unknown", "powered off")),
        ({"power_state": "suspended", "connection_state": "connected"}, ("unknown", "suspended")),
        # vCenter lost it: not known to have stopped.
        ({"power_state": "poweredOn", "connection_state": "disconnected"}, ("unknown", "disconnected")),
        ({"power_state": "poweredOn", "connection_state": "orphaned"}, ("unknown", "orphaned")),
        ({"power_state": "", "connection_state": "connected"}, ("unknown", "")),
        ({"power_state": "poweredOn", "connection_state": ""}, ("unknown", "")),
    ],
)
def test_virtual_machine_states(vm, expected):
    assert rules.vm_state(vm) == expected


@pytest.mark.parametrize(
    ("datastore", "mounting", "expected"),
    [
        ({"accessible": True, "status": "green"}, ["up"], ("up", "accessible")),
        ({"accessible": True, "status": "yellow"}, ["up"], ("degraded", "yellow status")),
        ({"accessible": False, "status": "red"}, ["up", "unknown"], ("down", "inaccessible")),
        ({"accessible": False}, ["down"], ("down", "inaccessible")),
        # Only mounted by hosts taken out of service: no outage.
        ({"accessible": False}, ["unknown"], ("unknown", "inaccessible, no host in service")),
        # The hosts were not read: nothing proves an outage.
        ({"accessible": False}, None, ("unknown", "inaccessible, no host in service")),
        ({"accessible": None, "status": "red"}, ["up"], ("unknown", "")),
    ],
)
def test_datastore_states(datastore, mounting, expected):
    assert rules.datastore_state(datastore, mounting) == expected


@pytest.mark.parametrize(
    ("status", "members", "expected"),
    [
        ("green", ["up", "up"], ("up", "green status")),
        ("gray", ["up", "unknown"], ("up", "hosts in service")),
        ("yellow", ["up", "down"], ("degraded", "yellow status")),
        ("red", ["degraded"], ("degraded", "red status")),
        ("red", ["down", "down"], ("down", "no host in service")),
        ("red", ["down", "unknown"], ("down", "no host in service")),
        # Every host is in maintenance mode: no outage.
        ("red", ["unknown", "unknown"], ("unknown", "hosts out of service")),
        # The hosts were not read: the cluster's own status only, never down.
        ("red", None, ("degraded", "red status")),
        ("green", None, ("up", "green status")),
        ("gray", None, ("unknown", "gray")),
        ("", [], ("unknown", "")),
    ],
)
def test_cluster_states(status, members, expected):
    assert rules.cluster_state({"status": status}, members) == expected


# ── The entities ─────────────────────────────────────────────────────────────


def test_the_sample_vcenter_is_tracked_as_hosts_machines_clusters_and_datastores():
    found = _states(_raw())
    assert {(e.entity_type, e.entity_id, e.state, e.raw_status) for e in found.values()} == {
        ("device", HOST_A, "up", "connected"),
        ("device", HOST_B, "unknown", "maintenance mode"),
        ("device", HOST_LAB, "up", "connected"),
        ("service", CLUSTER, "degraded", "yellow status"),
        ("service", DATASTORE_A, "up", "accessible"),
        ("service", DATASTORE_B, "up", "accessible"),
        ("device", WEB, "up", "running"),
        ("device", DB, "up", "running"),
        ("device", BATCH, "unknown", "powered off"),
        ("device", LAB, "up", "running"),
    }
    # A standalone host's compute resource is the host; a template is no machine.
    assert STANDALONE not in found and not any("template" in e.name for e in found.values())
    assert all(e.state in availability.STATES and e.site == "dc-east" for e in found.values())
    host, machine = found[HOST_A], found[WEB]
    assert host.name == "esx-prod-01.example.com" and host.model == "VMware ESXi 8.0.3" and host.host_id is None
    assert host.meta == {"kind": "host", "cluster": "prod-cluster"}
    assert machine.name == "web-01" and machine.model == "Ubuntu Linux (64-bit)"
    assert machine.meta == {"kind": "virtual_machine", "host": "esx-prod-01.example.com", "cluster": "prod-cluster"}
    assert found[CLUSTER].meta == {"kind": "cluster"} and found[DATASTORE_A].model == "VMFS"


def test_the_sample_esxi_host_is_tracked_without_a_cluster():
    found = _states(_raw("esxi"))
    assert sorted((e.entity_type, e.name, e.state) for e in found.values()) == [
        ("device", "backup-01", "up"),
        ("device", "esx-solo.example.com", "up"),
        ("device", "test-01", "unknown"),
        ("service", "datastore1", "up"),
    ]


def test_machines_that_cannot_be_told_apart_are_left_out():
    raw = _raw()
    _named(raw, "virtual_machines", "db-01")["instance_uuid"] = _named(raw, "virtual_machines", "web-01")[
        "instance_uuid"
    ]
    _named(raw, "virtual_machines", "lab-01")["instance_uuid"] = ""
    found = _states(raw)
    assert {e.name for e in found.values() if e.meta["kind"] == "virtual_machine"} == {"batch-01"}


def test_a_machine_keeps_its_identity_when_it_moves_or_is_renamed():
    raw = _raw()
    machine = _named(raw, "virtual_machines", "web-01")
    machine.update(name="web-renamed", host=HOST_LAB, cluster=STANDALONE, ref="VirtualMachine:vm-999")
    moved = _states(raw)[WEB]
    assert moved.name == "web-renamed" and moved.meta["host"] == "esx-lab-01.example.com"


def test_a_part_that_was_not_read_makes_nothing_down():
    raw = _raw()
    _named(raw, "datastores", "ds-prod-ssd")["accessible"] = False
    _named(raw, "clusters", "prod-cluster")["status"] = "red"
    assert _states(raw)[DATASTORE_A].state == "down"
    found = _states(_part_not_read(raw, "hosts"))
    assert found[DATASTORE_A].state == "unknown" and found[CLUSTER].state == "degraded"
    assert not any(e.state == "down" for e in found.values())


def test_only_a_complete_collection_proves_that_something_is_gone():
    raw = _raw()
    assert availability.clean_entity_types("vsphere", _snapshot(raw)) == frozenset(availability.ENTITY_TYPES)
    assert availability.clean_entity_types("vsphere", _snapshot(_part_not_read(raw, "virtual_machines"))) == frozenset()
    # Whatever the warnings say: an incomplete read never removes.
    incomplete = _snapshot(raw)
    incomplete["summary"]["complete"] = False
    assert availability.clean_entity_types("vsphere", incomplete) == frozenset()


# ── No outage ────────────────────────────────────────────────────────────────


async def test_a_machine_someone_switched_off_is_no_outage(notifications):
    raw = _raw()
    first = await _record(41, raw, T0)
    assert first["tracked"] == 10 and first["alerts"] == [] and notifications == []

    off = _raw()
    _named(off, "virtual_machines", "web-01").update(power_state="poweredOff")
    _named(off, "virtual_machines", "db-01").update(power_state="suspended")
    second = await _record(41, off, T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in second["transitions"]}
    assert changed == {WEB: ("up", "unknown"), DB: ("up", "unknown")}
    assert second["alerts"] == [] and second["alerted"] == 0 and notifications == []
    stored = await _stored(41)
    assert (stored[WEB]["state"], stored[WEB]["raw_status"]) == ("unknown", "powered off")
    assert stored[WEB]["missing"] is False and stored[WEB]["alert_state"] == ""

    # Switched on again: up, with no recovery to announce.
    third = await _record(41, raw, T2)
    assert third["recoveries"] == [] and notifications == []
    summary = await db_module.get_topology_availability_summary("vsphere", 41, "device", 2, now=T2)
    row = next(e for e in summary["entities"] if e["entity_id"] == WEB)
    # Up the first day; the day it was off counts neither way.
    assert row["down_seconds"] == 0 and row["outage_count"] == 0 and row["uptime_pct"] == pytest.approx(100.0)
    assert await db_module.get_topology_outages("vsphere", 41, "device", WEB, days=2, now=T2) == []


async def test_a_host_in_maintenance_mode_is_no_outage(notifications):
    raw = _raw()
    await _record(42, raw, T0)
    # Put into maintenance mode, then restarted in it; its datastore goes with it.
    maintained = _raw()
    _named(maintained, "hosts", "esx-lab-01.example.com").update(
        maintenance=True, connection_state="notResponding", status="red"
    )
    _named(maintained, "virtual_machines", "lab-01").update(connection_state="disconnected")
    _named(maintained, "hosts", "esx-prod-01.example.com")["datastores"] = [DATASTORE_A]
    _named(maintained, "datastores", "ds-shared-nfs").update(accessible=False, status="red")
    second = await _record(42, maintained, T1)
    changed = {t["entity_id"]: t["new_state"] for t in second["transitions"]}
    assert changed == {HOST_LAB: "unknown", LAB: "unknown", DATASTORE_B: "unknown"}
    assert second["alerts"] == [] and notifications == []
    summary = await db_module.get_topology_availability_summary("vsphere", 42, None, 1, now=T1)
    assert summary["down"] == 0 and all(e["down_seconds"] == 0 for e in summary["entities"])

    # The whole cluster in maintenance mode: no outage either.
    for name in ("esx-prod-01.example.com", "esx-prod-02.example.com"):
        _named(maintained, "hosts", name).update(maintenance=True, connection_state="notResponding")
    third = await _record(42, maintained, T2)
    assert {t["entity_id"]: t["new_state"] for t in third["transitions"]}[CLUSTER] == "unknown"
    assert third["alerts"] == [] and notifications == []


async def test_switching_a_failed_machine_off_does_not_close_its_alert(notifications):
    raw = _raw()
    await _record(43, raw, T0)
    failed = _raw()
    _named(failed, "virtual_machines", "web-01").update(connection_state="inaccessible")
    await _record(43, failed, T1)
    assert [e["dedup_key"] for e in notifications] == [f"topo:vsphere:43:device:{WEB}"]

    off = _raw()
    _named(off, "virtual_machines", "web-01").update(connection_state="inaccessible", power_state="poweredOff")
    result = await _record(43, off, T2)
    assert result["recoveries"] == [] and (await _stored(43))[WEB]["alert_state"] == "down"
    # The outage ended when it was switched off: the time after is not downtime.
    outages = await db_module.get_topology_outages("vsphere", 43, "device", WEB, days=3, now=T3)
    assert [(o["started_at"], o["ended_at"]) for o in outages] == [(T1, T2)]
    # Running again: the recovery.
    result = await _record(43, raw, T3)
    assert [t["entity_id"] for t in result["recoveries"]] == [WEB]
    assert (await _stored(43))[WEB]["alert_state"] == "" and len(notifications) == 1


# ── An outage ────────────────────────────────────────────────────────────────


async def test_state_changes_outage_history_and_uptime(notifications):
    raw = _raw()
    await _record(44, raw, T0)
    broken = _raw()
    _named(broken, "virtual_machines", "web-01").update(connection_state="inaccessible")
    _named(broken, "datastores", "ds-prod-ssd").update(accessible=False, status="red")
    _named(broken, "virtual_machines", "lab-01")["status"] = "yellow"
    second = await _record(44, broken, T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in second["transitions"]}
    assert changed == {WEB: ("up", "down"), DATASTORE_A: ("up", "down"), LAB: ("up", "degraded")}
    by_key = {e["dedup_key"]: e for e in notifications}
    assert set(by_key) == {
        f"topo:vsphere:44:device:{WEB}",
        f"topo:vsphere:44:service:{DATASTORE_A}",
        f"topo:vsphere:44:device:{LAB}",
    }
    down = by_key[f"topo:vsphere:44:device:{WEB}"]
    assert down["severity"] == "critical" and down["alert_type"] == "topology_availability"
    assert "web-01" in down["message"] and "is down" in down["message"]
    assert by_key[f"topo:vsphere:44:device:{LAB}"]["severity"] == "warning"

    # Still down: no second alert.
    await _record(44, broken, T2)
    assert len(notifications) == 3
    third = await _record(44, raw, T3)
    assert {t["entity_id"] for t in third["recoveries"]} == {WEB, DATASTORE_A, LAB}

    transitions = await db_module.get_topology_transitions(provider="vsphere", org_ref=44, entity_id=WEB, days=3650)
    assert [t["new_state"] for t in transitions] == ["up", "down", "up"]
    summary = await db_module.get_topology_availability_summary("vsphere", 44, None, 3, now=T3)
    rows = {e["entity_id"]: e for e in summary["entities"]}
    # Up one day, down two.
    assert rows[WEB]["down_seconds"] == 2 * 86400 and rows[WEB]["uptime_pct"] == pytest.approx(33.333)
    assert rows[WEB]["outage_count"] == 1 and rows[WEB]["current_state"] == "up"
    # Degraded counts as available.
    assert rows[LAB]["uptime_pct"] == pytest.approx(100.0) and rows[LAB]["outage_count"] == 0
    outages = await db_module.get_topology_outages("vsphere", 44, "service", DATASTORE_A, days=3, now=T3)
    assert [(o["started_at"], o["ended_at"], o["duration_seconds"]) for o in outages] == [(T1, T3, 2 * 86400)]


async def test_a_cluster_with_no_host_left_is_down(notifications):
    raw = _raw()
    await _record(45, raw, T0)
    # One host is in maintenance mode already; the other stops responding.
    lost = _raw()
    _named(lost, "hosts", "esx-prod-01.example.com").update(connection_state="notResponding")
    result = await _record(45, lost, T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in result["transitions"]}
    assert changed == {HOST_A: ("up", "down"), CLUSTER: ("degraded", "down")}
    assert {e["dedup_key"] for e in notifications} >= {f"topo:vsphere:45:device:{HOST_A}"}
    assert all(e["severity"] == "critical" for e in notifications)


async def test_an_alert_on_an_inventory_host_is_raised_once_and_resolved(notifications, monkeypatch):
    from routes.db import monitoring as db_monitoring

    resolved: list[dict] = []

    async def _capture_resolved(event: dict) -> None:
        resolved.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _capture_resolved)
    group_id = await db_module.create_group("hypervisors")
    host_id = int(await db_module.add_host(int(group_id), "esx-prod-01", "192.0.2.61", "linux"))

    async def collect(change, now: str) -> dict:
        raw = _raw()
        change(_named(raw, "hosts", "esx-prod-01.example.com"))
        snapshot = _snapshot(raw)
        # As a stored collection does it.
        await topology._note_vsphere_inventory_hosts(snapshot)
        return await tracking.record_snapshot_states("vsphere", 46, snapshot, now=now)

    await collect(lambda host: None, T0)
    assert (await _stored(46))[HOST_A]["host_id"] == host_id
    assert (await _stored(46))[HOST_LAB]["host_id"] is None

    await collect(lambda host: host.update(connection_state="notResponding"), T1)
    (alert,) = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alert["alert_type"] == "topology_availability" and alert["severity"] == "critical"
    assert alert["dedup_key"] == f"topo:vsphere:46:device:{HOST_A}" and not alert["acknowledged"]
    # Still down: the same alert.
    await collect(lambda host: host.update(connection_state="notResponding"), T2)
    assert len(await db_module.get_monitoring_alerts(host_id=host_id)) == 1

    result = await collect(lambda host: None, T3)
    assert HOST_A in [t["entity_id"] for t in result["recoveries"]]
    (alert,) = await db_module.get_monitoring_alerts(host_id=host_id)
    assert alert["acknowledged"] and alert["acknowledged_by"] == "auto-resolved"
    assert len(resolved) == 1  # the recovery notice


# ── A lost vCenter ───────────────────────────────────────────────────────────


async def test_a_part_that_could_not_be_read_changes_nothing_to_down(notifications):
    raw = _raw()
    await _record(47, raw, T0)
    result = await _record(47, _part_not_read(_part_not_read(raw, "virtual_machines"), "hosts"), T1)
    assert result["removed"] == 0 and result["alerts"] == [] and notifications == []
    stored = await _stored(47)
    assert len(stored) == 10 and not any(s["state"] == "down" for s in stored.values())
    assert stored[WEB]["state"] == "unknown" and stored[WEB]["missing"] is True
    assert stored[HOST_A]["state"] == "unknown" and stored[DATASTORE_A]["state"] == "up"
    summary = await db_module.get_topology_availability_summary("vsphere", 47, None, 1, now=T1)
    assert all(e["down_seconds"] == 0 and e["outage_count"] == 0 for e in summary["entities"])
    # Read again in full: back as they were, nothing to announce.
    await _record(47, raw, T2)
    assert (await _stored(47))[WEB]["state"] == "up" and notifications == []


async def test_a_machine_gone_from_a_complete_collection_is_removed(notifications):
    raw = _raw()
    await _record(48, raw, T0)
    gone = _raw()
    gone["virtual_machines"].remove(_named(gone, "virtual_machines", "lab-01"))
    result = await _record(48, gone, T1)
    assert result["removed"] == 1 and LAB not in await _stored(48) and notifications == []


def test_api_a_vcenter_that_cannot_be_reached_changes_no_state(api, monkeypatch):  # noqa: F811
    _serve(monkeypatch, _FakeVsphere())
    org = _add(api)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "completed", job

    def summary() -> dict:
        resp = api.get(f"/api/availability/topology/summary?provider=vsphere&org_ref={org['id']}&days=1")
        assert resp.status_code == 200, resp.text
        return resp.json()

    def transitions() -> list:
        resp = api.get(f"/api/availability/topology/transitions?provider=vsphere&org_ref={org['id']}")
        assert resp.status_code == 200, resp.text
        return resp.json()["transitions"]

    before = summary()
    assert before["entity_count"] == 10 and before["down"] == 0 and before["up"] == 7
    changes = transitions()
    states = {e["entity_id"]: (e["current_state"], e["last_change"]) for e in before["entities"]}

    _untrusted(monkeypatch)
    job = wait_for_build(api, api.post(f"/api/sources/{org['id']}/build").json()["job_id"])
    assert job["status"] == "failed"
    after = summary()
    assert {e["entity_id"]: (e["current_state"], e["last_change"]) for e in after["entities"]} == states
    assert after["down"] == 0 and transitions() == changes
    outages = api.get(f"/api/availability/topology/outages?provider=vsphere&org_ref={org['id']}").json()["outages"]
    assert outages == []


# ── SLA ──────────────────────────────────────────────────────────────────────


async def test_an_uptime_sla_target_counts_outages_and_not_switched_off_time(notifications, monkeypatch):
    import routes.db.monitoring as db_monitoring

    async def _created(event: dict) -> None:
        notifications.append(event)

    # An entity with no inventory host gets an alert row about the entity:
    # its notice comes through the alert-created hook.
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _created)
    await _record(49, _raw(), T0)
    changed = _raw()
    _named(changed, "virtual_machines", "web-01").update(connection_state="inaccessible")
    _named(changed, "virtual_machines", "lab-01").update(power_state="poweredOff")
    await _record(49, changed, T1)
    notifications.clear()

    target = await db_module.create_sla_target(
        "Machine uptime", "uptime", 99.0, 95.0, window_days=2, provider="vsphere", org_ref=49, entity_type="device"
    )
    try:
        result = await monitoring_routes.run_sla_cycle(datetime(2026, 1, 3, tzinfo=UTC))
        assert result["topology_evaluation"]["targets"] >= 1
        rows = await db_module.get_topology_sla_compliance(provider="vsphere", org_ref=49, target_id=target)
        by_id = {r["entity_id"]: r for r in rows}
        # Up one day, down one.
        assert by_id[WEB]["status"] == "breach" and by_id[WEB]["value"] == pytest.approx(50.0)
        # Running one day, switched off the next: only the running day counts.
        assert by_id[LAB]["status"] == "met" and by_id[LAB]["value"] == pytest.approx(100.0)
        assert by_id[HOST_A]["status"] == "met"
        # Off, or in maintenance mode, the whole window: nothing to judge.
        assert by_id[BATCH]["status"] == "no_data" and by_id[HOST_B]["status"] == "no_data"

        alerts = [e for e in notifications if e["alert_type"] == "sla_breach"]
        assert [e["dedup_key"] for e in alerts] == [f"sla:topo:{target}:vsphere:49:device:{WEB}"]
        assert alerts[0]["severity"] == "critical" and "Machine uptime" in alerts[0]["message"]
        # Unchanged status: no second alert.
        await monitoring_routes.run_sla_cycle(datetime(2026, 1, 3, 1, tzinfo=UTC))
        assert len([e for e in notifications if e["alert_type"] == "sla_breach"]) == 1
    finally:
        await db_module.delete_sla_target(target)
