"""Availability, SLA, measured values, alerts and version tracking of the
Microsoft Hyper-V servers that report through their Windows agents
(``netcontrol.integrations.hyperv.availability`` and ``metrics``,
``netcontrol.routes.hyperv_monitoring``, and the Windows Server part of
``netcontrol.integrations.software``).

Every report is an invented one of ``netcontrol.integrations.hyperv.sample``,
changed by the test where it says so; no server is asked.

  * the report   - the health and the use of a machine: accepted, refused,
                   and left out by an older agent
  * each state   - of a virtual machine, a server and a failover cluster
  * the picture  - one inventory from every server's own report: a report
                   that grew old, a read that failed, a machine that moved,
                   a machine that is gone, a server without the role
  * tracking     - outages of switched-off and failed machines, with
                   their alerts, recoveries and uptime; a
                   server its cluster has down; a silent server; a restart;
                   a revoked agent; an uptime SLA target
  * each value   - CPU and memory of a server, its running machines and the
                   memory assigned to them; CPU and assigned memory of a
                   machine; a value that was not read is a gap
  * alerts       - a server short of CPU, a server short of memory, an
                   alert rule on a value: each raised and resolved
  * versions     - the Windows version of each server in Software Versions,
                   with the end of support of its release
"""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, date, datetime, timedelta

import netcontrol.routes.entity_values as entity_values
import netcontrol.routes.monitoring as monitoring_routes
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db
from netcontrol import server_agent_protocol as protocol
from netcontrol.integrations.availability import clean_entity_types, extract_entity_states
from netcontrol.integrations.hyperv import availability, metrics, records, sample
from netcontrol.integrations.hyperv.report import VirtualizationReport
from netcontrol.integrations.software import lifecycle
from netcontrol.integrations.software.versions import PLATFORMS, windows_server_version
from netcontrol.integrations.traffic import store_time
from netcontrol.routes import hyperv_monitoring as monitor, hyperv_virtualization as sync, software, state as app_state
from pydantic import ValidationError
from routes.db import hyperv as store, server_agents as agents

from mcp_helpers import admin_client, user_client
from test_hyperv_virtualization import _clusters, _machines, _reported, _server

T0 = "2026-01-10 00:00:00"
T1 = "2026-01-11 00:00:00"
T2 = "2026-01-12 00:00:00"
T3 = "2026-01-13 00:00:00"

ORG = availability.DOMAIN
CLUSTER_ID = f"cluster:{sample.CLUSTER}"
WEB = f"vm:{sample.WEB}"
DB = f"vm:{sample.DB}"
FILES = f"vm:{sample.FILES}"
BUILD = f"vm:{sample.BUILD}"
# The inventory host ids of the pure tests.
N1, N2, LAB = 1, 2, 3
STALE = protocol.VIRTUALIZATION_STALE_SECONDS


# ── Pure helpers: one inventory from hand-made stored rows ───────────────────


def _row(host_id: int, name: str, report: dict | None = None, **more) -> dict:
    """A row of ``store.domain_reports`` for server ``name``."""
    report = copy.deepcopy(report) if report is not None else sample.report(name)
    clustered = (report["hyperv"].get("cluster") or {}).get("status") == "ok" or name != sample.LAB
    return {
        "host_id": host_id,
        "hostname": name,
        "ip_address": sample.ADDRESSES[name],
        "age_seconds": 30.0,
        "received_epoch": 1_800_000_000 - (more.get("age_seconds", 30.0) or 0),
        "report": report,
        "cluster_uid": CLUSTER_ID if clustered else f"host:{host_id}",
        "cluster_id": 70 if clustered else 80,
        "cluster_name": sample.CLUSTER if clustered else name,
        "health": sample.health(),
        "posture": sample.posture(),
        "health_age_seconds": 20.0,
    } | more


def _rows(**changes) -> list[dict]:
    """The three invented servers; ``changes``: per server (``n1``, ``n2``,
    ``lab``) what differs."""
    return [
        _row(N1, sample.NODE_1, **changes.get("n1", {})),
        _row(N2, sample.NODE_2, **changes.get("n2", {})),
        _row(LAB, sample.LAB, **changes.get("lab", {})),
    ]


def _bound(**changes) -> list[dict]:
    """The rows of ``store.held_machines``: each machine with its holder."""
    rows = {
        sample.WEB: {"vm_uid": sample.WEB, "holder_id": N1, "misses": 0, "name": "web-01"},
        sample.DB: {"vm_uid": sample.DB, "holder_id": N2, "misses": 0, "name": "db-01"},
        sample.FILES: {"vm_uid": sample.FILES, "holder_id": N1, "misses": 0, "name": "files-01"},
        sample.BUILD: {"vm_uid": sample.BUILD, "holder_id": LAB, "misses": 0, "name": "build-01"},
    }
    for uid, change in changes.items():
        rows[getattr(sample, uid.upper())].update(change)
    return list(rows.values())


def _inventory(rows: list[dict] | None = None, bound: list[dict] | None = None) -> dict:
    return availability.build_inventory(
        _rows() if rows is None else rows,
        _bound() if bound is None else bound,
        stale_seconds=STALE,
        health_stale_seconds=protocol.OFFLINE_SECONDS,
        misses_limit=protocol.VIRTUALIZATION_MISSES,
    )


def _states(inventory: dict) -> dict[str, tuple[str, str]]:
    return {r["entity_id"]: (r["state"], r["raw_status"]) for r in availability.entity_records(inventory)}


def _changed(server: str, uid: str, **values) -> dict:
    """The report of ``server`` with machine ``uid`` changed."""
    report = sample.report(server)
    row = next(m for m in report["hyperv"]["machines"]["rows"] if records.vm_uid(m) == uid)
    row.update(values)
    for key in [k for k, v in row.items() if v is None]:
        del row[key]  # as the route stores it: a value that was not read is absent
    return report


def _nodes(server: str, **states) -> dict:
    """The report of ``server`` with the state it gives each node
    (``one``, ``two``)."""
    report = sample.report(server)
    names = {"one": sample.NODE_1.upper(), "two": sample.NODE_2.upper()}
    for node in report["hyperv"]["cluster"]["nodes"]:
        for key, state in states.items():
            if node["name"] == names[key]:
                node["state"] = state
    return report


def _values(inventory: dict) -> dict[str, dict]:
    return {row["entity_id"]: row["values"] for row in metrics.entity_values(inventory)}


# ── The report ───────────────────────────────────────────────────────────────


def test_a_report_carries_the_health_and_the_use_of_a_machine():
    accepted = VirtualizationReport.model_validate_json(json.dumps(sample.report(sample.NODE_1)))
    web, files = accepted.hyperv.machines.rows
    assert (web.health, web.cpu_percent, web.memory_assigned_mb) == ("ok", 25, 8192)
    # A machine that is off uses nothing: the agent sends no value, which is not a zero.
    assert (files.health, files.cpu_percent, files.memory_assigned_mb) == ("ok", None, None)


def test_the_report_of_an_agent_that_reads_neither_is_still_accepted():
    report = sample.report(sample.NODE_1)
    for row in report["hyperv"]["machines"]["rows"]:
        for key in ("health", "cpu_percent", "memory_assigned_mb"):
            row.pop(key, None)
    accepted = VirtualizationReport.model_validate_json(json.dumps(report))
    assert [(m.health, m.cpu_percent, m.memory_assigned_mb) for m in accepted.hyperv.machines.rows] == [
        (None, None, None)
    ] * 2


@pytest.mark.parametrize(
    "change",
    [
        {"health": "broken"},
        {"health": 5},
        {"cpu_percent": 101},
        {"cpu_percent": -1},
        {"cpu_percent": 12.5},
        {"cpu_percent": "25"},
        {"memory_assigned_mb": -1},
        {"memory_assigned_mb": "8192"},
    ],
)
def test_a_report_with_a_value_out_of_bounds_is_refused(change):
    report = sample.report(sample.NODE_1)
    report["hyperv"]["machines"]["rows"][0].update(change)
    with pytest.raises(ValidationError):
        VirtualizationReport.model_validate_json(json.dumps(report))


# ── Each state ───────────────────────────────────────────────────────────────

_HOLDER = {"fresh": True, "role": "ok", "machines": []}


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ({"state": "running", "health": "ok"}, ("up", "running")),
        # An agent that reads no health, and a health Hyper-V does not give: the machine runs.
        ({"state": "running"}, ("up", "running")),
        ({"state": "running", "health": "unknown"}, ("up", "running")),
        ({"state": "running", "health": "degraded"}, ("degraded", "running, degraded health")),
        ({"state": "running", "health": "failed"}, ("down", "running, failed health")),
        # Being moved changes nothing.
        ({"state": "running", "health": "ok", "migrating": True}, ("up", "running")),
        # An explicit off report is an outage regardless of health.
        ({"state": "off", "health": "ok"}, ("down", "off")),
        ({"state": "off", "health": "failed"}, ("down", "off")),
        ({"state": "saved", "health": "ok"}, ("unknown", "saved")),
        ({"state": "paused", "health": "ok"}, ("unknown", "paused")),
        ({"state": "paused"}, ("unknown", "paused")),
        # Hyper-V paused it because it cannot go on.
        ({"state": "paused", "health": "failed"}, ("down", "paused, failed health")),
        # Between two states: nothing is known yet.
        ({"state": "other", "health": "failed"}, ("unknown", "changing state")),
        # Its server does not list it (or lists it twice).
        (None, ("unknown", "not listed by its server")),
    ],
)
def test_virtual_machine_states(reported, expected):
    assert availability.vm_state({"reported": reported}, _HOLDER) == expected


@pytest.mark.parametrize(
    ("holder", "expected"),
    [
        (None, ("unknown", "its server has not reported")),
        ({"fresh": False, "role": "ok", "machines": []}, ("unknown", "its server has not reported")),
        ({"fresh": True, "role": "failed", "machines": None}, ("unknown", "machines not read")),
        ({"fresh": True, "role": "ok", "machines": None}, ("unknown", "machines not read")),
    ],
)
def test_a_machine_whose_server_says_nothing_current_is_never_down(holder, expected):
    # Even a machine last reported as failed: an old or failed read is no evidence.
    assert availability.vm_state({"reported": {"state": "running", "health": "failed"}}, holder) == expected


def _host(**values) -> dict:
    return {"fresh": True, "role": "ok", "node_states": [], "switches": []} | values


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        (_host(), ("up", "reporting")),
        (_host(node_states=["up", "up"]), ("up", "reporting")),
        (_host(switches=[{"id": "s1", "name": "External", "health": "ok"}]), ("up", "reporting")),
        (_host(switches=None), ("up", "reporting")),  # the switches were not read
        (
            _host(switches=[{"id": "s1", "name": "External", "health": "degraded"}]),
            ("degraded", "virtual switch External degraded"),
        ),
        (
            _host(
                switches=[
                    {"id": "s1", "name": "External", "health": "degraded"},
                    {"id": "s2", "name": "Storage", "health": "failed"},
                ]
            ),
            ("degraded", "virtual switch Storage failed"),
        ),
        # It reports, so it runs; its cluster service does not.
        (_host(node_states=["down", "down"]), ("degraded", "reporting, down in its cluster")),
        # Drained for maintenance: no outage.
        (_host(node_states=["paused"]), ("unknown", "paused in its cluster")),
        # The nodes disagree: nothing is taken from them.
        (_host(node_states=["up", "down"]), ("up", "reporting")),
        (_host(role="failed"), ("unknown", "hyper-v could not be read")),
        # Silence is not an outage.
        (_host(fresh=False), ("unknown", "no recent report")),
        (_host(fresh=False, node_states=["up"]), ("unknown", "no recent report")),
        (_host(fresh=False, node_states=["paused"]), ("unknown", "no recent report")),
        (_host(fresh=False, node_states=["up", "down"]), ("unknown", "no recent report")),
        # Silent, and another node says in a current report that it is down.
        (_host(fresh=False, node_states=["down"]), ("down", "its cluster reports the node down")),
    ],
)
def test_server_states(host, expected):
    assert availability.host_state(host) == expected


def _cluster(*nodes: list[str], witnesses: int = 1) -> dict:
    return {"witnesses": witnesses, "nodes": [{"name": f"n{i}", "states": states} for i, states in enumerate(nodes)]}


@pytest.mark.parametrize(
    ("cluster", "expected"),
    [
        (_cluster(["up"], ["up"]), ("up", "2 of 2 nodes up")),
        (_cluster(["up", "up"], ["up", "up"], witnesses=2), ("up", "2 of 2 nodes up")),
        # A node drained on purpose leaves the cluster up.
        (_cluster(["up"], ["paused"], ["joining"]), ("up", "1 of 3 nodes up")),
        (_cluster(["up"], ["down"], ["up"]), ("degraded", "1 of 3 nodes down")),
        (_cluster(["paused"], ["down"]), ("down", "no node up")),
        (_cluster(["paused"], ["unknown"]), ("unknown", "no node up")),
        # Two current reports disagree about the one node: nothing is known of it.
        (_cluster(["up", "down"], witnesses=2), ("unknown", "no node up")),
        # No server of it has a current report that read the cluster.
        (_cluster(["up"], ["up"], witnesses=0), ("unknown", "no recent report from a node")),
        (_cluster(witnesses=1), ("unknown", "no recent report from a node")),
    ],
)
def test_cluster_states(cluster, expected):
    assert availability.cluster_state(cluster) == expected


# ── The picture: one inventory from every server's own report ────────────────


def test_the_sample_servers_are_tracked_as_servers_a_cluster_and_machines():
    found = {r["entity_id"]: r for r in availability.entity_records(_inventory())}
    assert {key: (r["entity_type"], r["state"], r["raw_status"]) for key, r in found.items()} == {
        f"host:{N1}": ("device", "up", "reporting"),
        f"host:{N2}": ("device", "up", "reporting"),
        f"host:{LAB}": ("device", "up", "reporting"),
        CLUSTER_ID: ("service", "up", "2 of 2 nodes up"),
        WEB: ("device", "up", "running"),
        DB: ("device", "up", "running"),
        FILES: ("device", "down", "off"),
        BUILD: ("device", "up", "running"),
    }
    host, vm = found[f"host:{N1}"], found[WEB]
    # A server's alerts are raised on the inventory host it is.
    assert (host["host_id"], host["name"], host["model"]) == (N1, sample.NODE_1, "Windows Server 2022")
    assert host["meta"] == {"kind": "host", "cluster": sample.CLUSTER}
    assert (vm["host_id"], vm["name"], vm["site"]) == (None, "web-01", "")
    assert vm["meta"] == {"kind": "virtual_machine", "host": sample.NODE_1, "cluster": sample.CLUSTER}
    # A server on its own has no cluster of its own to track.
    assert found[f"host:{LAB}"]["meta"] == {"kind": "host"}
    assert found[CLUSTER_ID]["model"] == "Failover cluster"


def test_the_tracker_reads_the_inventory_as_its_entities():
    snapshot = monitor.snapshot_of(_inventory())
    entities = {e.entity_id: e for e in extract_entity_states("hyperv", ORG, snapshot)}
    assert len(entities) == 8 and entities[FILES].state == "down" and entities[f"host:{N1}"].host_id == N1
    assert all(e.provider == "hyperv" and e.org_ref == ORG for e in entities.values())
    # The inventory holds everything that is still followed: what it lacks is gone.
    assert "device" in clean_entity_types("hyperv", snapshot) and "service" in clean_entity_types("hyperv", snapshot)
    assert clean_entity_types("hyperv", {"provider": "hyperv"}) == frozenset()
    assert re.fullmatch(monitoring_routes._TOPOLOGY_PROVIDER_RE, "hyperv")
    assert tracking.PROVIDER_LABELS["hyperv"] == "Microsoft Hyper-V"


def test_a_report_that_grew_old_says_nothing_any_more():
    states = _states(_inventory(_rows(n2={"age_seconds": STALE + 1.0})))
    assert states[f"host:{N2}"] == ("unknown", "no recent report")
    assert states[DB] == ("unknown", "its server has not reported")
    # The other node still vouches for the cluster, and its own machines are untouched.
    assert states[CLUSTER_ID] == ("up", "2 of 2 nodes up") and states[WEB] == ("up", "running")
    # Exactly at the limit a report is still current; an age that is not known is not.
    assert _states(_inventory(_rows(n2={"age_seconds": float(STALE)})))[f"host:{N2}"][0] == "up"
    assert _states(_inventory(_rows(n2={"age_seconds": None})))[f"host:{N2}"][0] == "unknown"


def test_a_silent_server_its_cluster_has_down_is_down_and_its_machines_are_not():
    rows = _rows(n1={"report": _nodes(sample.NODE_1, two="down")}, n2={"age_seconds": STALE + 1.0})
    states = _states(_inventory(rows))
    assert states[f"host:{N2}"] == ("down", "its cluster reports the node down")
    # The cluster restarts its machines elsewhere: they are not known to have stopped.
    assert states[DB] == ("unknown", "its server has not reported")
    assert states[CLUSTER_ID] == ("degraded", "1 of 2 nodes down")
    assert states[f"host:{N1}"] == ("up", "reporting")


def test_an_old_report_is_no_witness_of_another_node():
    # Both reports are old: what the first said of the second proves nothing now.
    rows = _rows(
        n1={"report": _nodes(sample.NODE_1, two="down"), "age_seconds": STALE + 5.0},
        n2={"age_seconds": STALE + 5.0},
    )
    states = _states(_inventory(rows))
    assert states[f"host:{N2}"] == ("unknown", "no recent report")
    assert states[CLUSTER_ID] == ("unknown", "no recent report from a node")


def test_a_server_that_reports_while_its_cluster_has_it_down_is_degraded():
    rows = _rows(n1={"report": _nodes(sample.NODE_1, two="down")}, n2={"report": _nodes(sample.NODE_2, two="down")})
    states = _states(_inventory(rows))
    assert states[f"host:{N2}"] == ("degraded", "reporting, down in its cluster")
    assert states[DB] == ("up", "running")


def test_a_read_that_failed_makes_nothing_down():
    failed = sample.report(sample.NODE_1)
    failed["hyperv"]["machines"] = {"status": "failed"}
    states = _states(_inventory(_rows(n1={"report": failed})))
    assert states[WEB] == ("unknown", "machines not read") and states[FILES] == ("unknown", "machines not read")
    assert states[f"host:{N1}"] == ("up", "reporting")

    unread = {"schema_version": 1, "kind": "virtualization", "distro": "windows", "hyperv": {"status": "failed"}}
    states = _states(_inventory(_rows(n1={"report": unread})))
    assert states[f"host:{N1}"] == ("unknown", "hyper-v could not be read")
    assert states[WEB] == ("unknown", "machines not read")
    # Its cluster is still vouched for by the other node.
    assert states[CLUSTER_ID] == ("up", "2 of 2 nodes up")

    cluster_unread = sample.report(sample.NODE_1)
    cluster_unread["hyperv"]["cluster"] = {"status": "failed"}
    both = _rows(n1={"report": cluster_unread}, n2={"age_seconds": STALE + 1.0})
    assert _states(_inventory(both))[CLUSTER_ID] == ("unknown", "no recent report from a node")


def test_a_machine_its_server_does_not_list_is_unknown_until_it_is_counted_gone():
    without = sample.report(sample.NODE_1, (sample.FILES,))
    states = _states(_inventory(_rows(n1={"report": without}), _bound(web={"misses": 1})))
    assert states[WEB] == ("unknown", "not listed by its server")
    # Counted gone by the sync: no longer followed.
    gone = _states(_inventory(_rows(n1={"report": without}), _bound(web={"misses": protocol.VIRTUALIZATION_MISSES})))
    assert WEB not in gone and FILES in gone

    twice = sample.report(sample.NODE_1, (sample.WEB, sample.WEB, sample.FILES))
    assert _states(_inventory(_rows(n1={"report": twice})))[WEB] == ("unknown", "not listed by its server")


def test_a_machine_keeps_its_identity_when_it_moves_or_is_renamed():
    moved_rows = _rows(
        n1={"report": sample.report(sample.NODE_1, (sample.FILES,))},
        n2={"report": sample.report(sample.NODE_2, (sample.DB, sample.WEB))},
    )
    found = {
        r["entity_id"]: r
        for r in availability.entity_records(
            _inventory(moved_rows, _bound(web={"holder_id": N2, "name": "web-renamed"}))
        )
    }
    assert (found[WEB]["state"], found[WEB]["name"]) == ("up", "web-renamed")
    assert found[WEB]["meta"]["host"] == sample.NODE_2


def test_what_no_longer_reports_through_an_agent_is_not_in_the_picture():
    # The agent of the second node is no longer enrolled: its report is gone.
    rows = [row for row in _rows() if row["host_id"] != N2]
    states = _states(_inventory(rows))
    assert f"host:{N2}" not in states and DB not in states
    assert states[CLUSTER_ID] == ("up", "2 of 2 nodes up") and states[WEB] == ("up", "running")
    # A server that lost the Hyper-V role, and one whose machines' server was deleted.
    no_role = _states(_inventory(_rows(lab={"report": sample.without_role()})))
    assert f"host:{LAB}" not in no_role and BUILD not in no_role
    assert BUILD not in _states(_inventory(bound=_bound(build={"holder_id": None})))
    assert _states(_inventory([], [])) == {}


# ── Each value ───────────────────────────────────────────────────────────────


def test_every_metric_is_labelled_and_belongs_to_a_kind():
    assert set(metrics.METRICS) == {m for names in metrics.KIND_METRICS.values() for m in names}
    assert all(metrics.is_metric(name) and name.startswith("hyperv_") for name in metrics.METRICS)
    assert not metrics.is_metric("vsphere_cpu_pct") and not metrics.is_metric("cpu")
    assert (metrics.METRICS[metrics.CPU_PCT].unit, metrics.METRICS[metrics.MEMORY_ASSIGNED_MB].unit) == ("%", "MB")
    # A rule on one of them is accepted, and is not judged at a poll.
    assert all(monitoring_routes.hyperv_metrics.is_metric(name) for name in metrics.METRICS)


def test_the_values_of_a_server_and_of_a_machine():
    values = _values(_inventory(_rows(n1={"health": sample.health(cpu=41.5, memory=72.0)})))
    assert values[f"host:{N1}"] == {
        metrics.CPU_PCT: 41.5,
        metrics.MEMORY_PCT: 72.0,
        # web-01 runs with 8192 MB assigned; files-01 is off.
        metrics.MEMORY_ASSIGNED_MB: 8192.0,
        metrics.RUNNING_MACHINES: 1.0,
    }
    assert values[WEB] == {metrics.CPU_PCT: 25.0, metrics.MEMORY_ASSIGNED_MB: 8192.0}
    # Dynamic memory: what is assigned now, not the 32768 MB it may start with.
    assert values[DB] == {metrics.CPU_PCT: 70.0, metrics.MEMORY_ASSIGNED_MB: 20480.0}
    # A machine that does not run has no use: not read, never 0.
    assert values[FILES] == {metrics.CPU_PCT: None, metrics.MEMORY_ASSIGNED_MB: None}
    # A failover cluster has no values of its own.
    assert CLUSTER_ID not in values
    # A machine with 0% load is a value.
    idle = _values(_inventory(_rows(n1={"report": _changed(sample.NODE_1, sample.WEB, cpu_percent=0)})))
    assert idle[WEB][metrics.CPU_PCT] == 0.0


def test_a_value_that_was_not_read_is_none_and_never_zero():
    # An agent that reads no use, and one whose health report has no CPU.
    old_agent = _changed(sample.NODE_1, sample.WEB, cpu_percent=None, memory_assigned_mb=None)
    values = _values(_inventory(_rows(n1={"report": old_agent, "health": sample.health(cpu=None)})))
    assert values[WEB] == {metrics.CPU_PCT: None, metrics.MEMORY_ASSIGNED_MB: None}
    host = values[f"host:{N1}"]
    assert host[metrics.CPU_PCT] is None and host[metrics.MEMORY_PCT] == 60.0
    # One running machine without its memory: the sum is not known; the count is.
    assert host[metrics.MEMORY_ASSIGNED_MB] is None and host[metrics.RUNNING_MACHINES] == 1.0

    # A health report that is old, or none at all: the server's own use is not known.
    for change in ({"health_age_seconds": protocol.OFFLINE_SECONDS + 1.0}, {"health": None}):
        host = _values(_inventory(_rows(n1=change)))[f"host:{N1}"]
        assert host[metrics.CPU_PCT] is None and host[metrics.MEMORY_PCT] is None
        assert host[metrics.RUNNING_MACHINES] == 1.0

    # A list that was cut gives no count and no sum; a list that failed neither.
    cut = sample.report(sample.NODE_1)
    cut["hyperv"]["machines"]["status"] = "partial"
    failed = sample.report(sample.NODE_1)
    failed["hyperv"]["machines"] = {"status": "failed"}
    for report in (cut, failed):
        host = _values(_inventory(_rows(n1={"report": report})))[f"host:{N1}"]
        assert host[metrics.RUNNING_MACHINES] is None and host[metrics.MEMORY_ASSIGNED_MB] is None
        assert host[metrics.CPU_PCT] == 35.0

    # A report that grew old measures nothing now, of the server or of its machines.
    stale = _values(_inventory(_rows(n1={"age_seconds": STALE + 1.0})))
    assert set(stale[f"host:{N1}"].values()) == {None} and set(stale[WEB].values()) == {None}

    # A server that runs no machine has assigned no memory: a true 0.
    empty = _values(_inventory(_rows(lab={"report": sample.report(sample.LAB, ())}), _bound(build={"misses": 9})))
    assert empty[f"host:{LAB}"][metrics.RUNNING_MACHINES] == 0.0
    assert empty[f"host:{LAB}"][metrics.MEMORY_ASSIGNED_MB] == 0.0


# ── Built-in alerts (pure) ───────────────────────────────────────────────────


def _host_row(cpu: float | None, memory: float | None) -> dict:
    rows = metrics.entity_values(_inventory(_rows(n1={"health": sample.health(cpu=cpu, memory=memory)})))
    return next(row for row in rows if row["entity_id"] == f"host:{N1}")


@pytest.mark.parametrize(
    ("cpu", "memory", "expected"),
    [
        (89.9, 89.9, []),
        (90.0, 50.0, [("host_cpu", "warning", 90.0, 90.0)]),
        (95.0, 50.0, [("host_cpu", "critical", 95.0, 95.0)]),
        (50.0, 92.5, [("host_memory", "warning", 92.5, 90.0)]),
        (50.0, 99.0, [("host_memory", "critical", 99.0, 95.0)]),
        (97.0, 91.0, [("host_cpu", "critical", 97.0, 95.0), ("host_memory", "warning", 91.0, 90.0)]),
        (None, None, []),
    ],
)
def test_a_server_short_of_cpu_or_memory_raises_its_alert(cpu, memory, expected):
    checks = metrics.alert_checks(_host_row(cpu, memory))
    assert [(c["name"], c["severity"], c["value"], c["threshold"]) for c in checks] == expected


def test_alert_texts_and_what_clears_an_alert():
    cpu, memory = metrics.alert_checks(_host_row(93.75, 97.3))
    assert cpu["message"] == f"Hyper-V server {sample.NODE_1} is using 93.8% of its CPU"
    assert memory["message"] == f"Hyper-V server {sample.NODE_1} is using 97.3% of its memory"
    assert (cpu["metric"], memory["metric"]) == (metrics.CPU_PCT, metrics.MEMORY_PCT)
    assert metrics.cleared_alerts(_host_row(20.0, 30.0)) == ["host_cpu", "host_memory"]
    assert metrics.cleared_alerts(_host_row(93.0, 30.0)) == ["host_memory"]
    # A value that was not read clears nothing.
    assert metrics.cleared_alerts(_host_row(None, None)) == []
    # A busy machine raises no built-in alert.
    rows = metrics.entity_values(_inventory(_rows(n1={"report": _changed(sample.NODE_1, sample.WEB, cpu_percent=100)})))
    assert metrics.alert_checks(next(row for row in rows if row["entity_id"] == WEB)) == []


def _volume_report(server: str, **changes) -> dict:
    report = sample.report(server, storage=True)
    report["hyperv"]["storage"]["rows"][0].update(changes)
    return report


def test_storage_is_optional_bounded_and_strict():
    old = VirtualizationReport.model_validate(sample.report(sample.LAB))
    assert old.hyperv.storage is None and _inventory()["datastores"] == []
    for bad in ({"free_bytes": -1}, {"capacity_bytes": True}, {"state": "bad"}, {"host_id": N1}):
        with pytest.raises(ValidationError):
            VirtualizationReport.model_validate(_volume_report(sample.LAB, **bad))
    report = _volume_report(sample.LAB)
    storage = report["hyperv"]["storage"]
    row = storage["rows"][0]
    storage["rows"] = [row, {**row, "id": row["id"].upper()}]
    with pytest.raises(ValidationError):
        VirtualizationReport.model_validate(report)
    storage["rows"] = [{**row, "id": str(i)} for i in range(protocol.MAX_HYPERV_VOLUMES + 1)]
    with pytest.raises(ValidationError):
        VirtualizationReport.model_validate(report)


def test_shared_space_uses_one_current_report_and_never_fills_a_gap_from_another_node():
    first = _row(N1, sample.NODE_1, _volume_report(sample.NODE_1, state="no_access"), age_seconds=STALE + 1)
    newer = _volume_report(sample.NODE_2, state="redirected", free_bytes=None)
    volume = newer["hyperv"]["storage"]["rows"][0]
    volume["id"] = volume["id"].upper()
    second = _row(N2, sample.NODE_2, newer)
    inventory = _inventory([first, second])
    (shared,) = inventory["datastores"]
    uid = shared["uid"]
    assert _states(inventory)[uid] == ("degraded", "redirected access")
    assert _values(inventory)[uid] == {
        metrics.STORAGE_CAPACITY_BYTES: 1e12,
        metrics.STORAGE_FREE_BYTES: None,
        metrics.STORAGE_USED_BYTES: None,
        metrics.STORAGE_USED_PCT: None,
    }
    assert monitor._reported_by(inventory, {N1})["datastores"] == []
    stale = _inventory([first])
    assert _states(stale)[uid][0] == "unknown" and set(_values(stale)[uid].values()) == {None}
    # A server that has not been admitted to that cluster cannot speak for it.
    assert not _inventory([{**second, "cluster_uid": f"host:{N2}"}])["datastores"]


def test_local_volumes_are_host_specific_and_zero_free_is_full():
    local = _volume_report(sample.LAB, free_bytes=0)
    inventory = _inventory([_row(LAB, sample.LAB, local), _row(4, sample.LAB, local)], [])
    stores = [row for row in metrics.entity_values(inventory) if row["kind"] == "datastore"]
    assert len({row["entity_id"] for row in stores}) == 2
    assert all(metrics.alert_checks(row)[0]["severity"] == "critical" for row in stores)
    assert all(row["values"][metrics.STORAGE_USED_PCT] == 100 for row in stores)


# ── Tracking: stored reports, the shared tracker ─────────────────────────────


@pytest.fixture(autouse=True)
def _fresh_process():
    """As after a start of the application: nothing recorded yet in memory."""
    monitor._LAST = None
    entity_values._RULE_STATES.clear()
    yield
    monitor._LAST = None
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


def _raised(notices: list) -> list[str]:
    return [event["dedup_key"] for kind, event in notices if kind == "raised"]


async def _agent_says(host: int, health: dict | None = None, posture: dict | None = None, seconds: int = 0) -> None:
    """What the agent of ``host`` last said of Windows itself, ``seconds`` ago."""
    async with agents.connection() as conn:
        await conn.execute(
            """UPDATE server_agents SET health_json = ?, posture_json = ?,
                      last_seen_at = NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))
               WHERE host_id = ?""",
            (json.dumps(health) if health else None, json.dumps(posture) if posture else None, seconds, host),
        )
        await conn.commit()


async def _report_aged(host: int, seconds: int) -> None:
    """Make the stored Hyper-V report of ``host`` ``seconds`` old."""
    async with agents.connection() as conn:
        await conn.execute(
            """UPDATE hyperv_reports SET received_at = NOW() - make_interval(secs => CAST(? AS DOUBLE PRECISION))
               WHERE host_id = ?""",
            (seconds, host),
        )
        await conn.commit()


async def _domain() -> dict[str, tuple[int, str, str]]:
    """The three invented servers, enrolled, each with a health and a
    posture report and one synced Hyper-V report."""
    servers = {}
    for name in (sample.NODE_1, sample.NODE_2, sample.LAB):
        servers[name] = await _server(name)
        await _agent_says(servers[name][0], sample.health(), sample.posture())
        await _reported(servers[name][2], sample.report(name))
    return servers


async def _stored() -> dict[str, dict]:
    return {str(s["entity_id"]): s for s in await db.list_topology_entity_states("hyperv", ORG)}


async def _open_keys() -> set[str]:
    return set(await db.list_open_monitoring_alert_keys(None, include_held=True))


def _key(entity_id: str, entity_type: str = "device") -> str:
    return f"topo:hyperv:{ORG}:{entity_type}:{entity_id}"


async def _history(entity_id: str, now: str, days: int = 7) -> dict:
    return await db.get_topology_entity_value_history("hyperv", ORG, "device", entity_id, days, now=now)


async def test_the_stored_reports_become_one_inventory():
    servers = await _domain()
    one, two, lab = (servers[name][0] for name in (sample.NODE_1, sample.NODE_2, sample.LAB))
    inventory = await monitor.build_inventory()
    assert [h["host_id"] for h in inventory["hosts"]] == sorted([one, two, lab])
    assert all(h["fresh"] and h["role"] == "ok" for h in inventory["hosts"])
    (cluster,) = inventory["clusters"]
    assert (cluster["uid"], cluster["name"], cluster["hosts"], cluster["witnesses"]) == (
        CLUSTER_ID,
        sample.CLUSTER,
        sorted([one, two]),
        2,
    )
    holders = {vm["uid"]: vm["holder_id"] for vm in inventory["virtual_machines"]}
    assert holders == {sample.WEB: one, sample.FILES: one, sample.DB: two, sample.BUILD: lab}
    by_id = {h["host_id"]: h for h in inventory["hosts"]}
    assert by_id[one]["os"] == {"release": sample.RELEASE, "version": sample.PATCHED_VERSION}
    assert (by_id[one]["cpu_percent"], by_id[one]["memory_percent"]) == (35.0, 60.0)
    assert (by_id[lab]["cluster_uid"], by_id[lab]["cluster"]) == ("", "")


async def test_a_machine_reported_off_then_running_has_one_outage(notices):
    servers = await _domain()
    one = servers[sample.NODE_1]
    first = await monitor.record(now=T0)
    assert first["tracked"] == 8 and first["alerts"] == [] and notices == []
    stored = await _stored()
    assert stored[f"host:{one[0]}"]["host_id"] == one[0] and stored[WEB]["host_id"] is None
    assert (stored[FILES]["state"], stored[FILES]["raw_status"]) == ("down", "off")

    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, state="off", cpu_percent=None, memory_assigned_mb=None))
    second = await monitor.record([one[0]], now=T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in second["transitions"]}
    assert changed == {WEB: ("up", "down")}
    assert _raised(notices) == [_key(WEB)]
    stored = await _stored()
    assert (stored[WEB]["state"], stored[WEB]["raw_status"], stored[WEB]["alert_state"]) == ("down", "off", "down")

    await _reported(one[2], sample.report(sample.NODE_1))
    third = await monitor.record([one[0]], now=T2)
    assert [t["entity_id"] for t in third["recoveries"]] == [WEB]
    summary = await db.get_topology_availability_summary("hyperv", ORG, "device", 2, now=T2)
    row = next(e for e in summary["entities"] if e["entity_id"] == WEB)
    assert row["down_seconds"] == 86400 and row["outage_count"] == 1 and row["uptime_pct"] == pytest.approx(50.0)
    outages = await db.get_topology_outages("hyperv", ORG, "device", WEB, days=2, now=T2)
    assert [(o["started_at"], o["ended_at"], o["duration_seconds"]) for o in outages] == [(T1, T2, 86400)]


async def test_saved_or_paused_time_is_not_an_outage(notices):
    one = (await _domain())[sample.NODE_1]
    await monitor.record(now=T0)
    for state in ("saved", "paused"):
        await _reported(one[2], _changed(sample.NODE_1, sample.WEB, state=state))
        again = await monitor.record([one[0]], now=T1)
        assert again["alerts"] == [] and (await _stored())[WEB]["state"] == "unknown"

    # Switched on again: up, with no recovery to announce.
    await _reported(one[2], sample.report(sample.NODE_1))
    third = await monitor.record([one[0]], now=T2)
    assert third["recoveries"] == [] and notices == []
    summary = await db.get_topology_availability_summary("hyperv", ORG, "device", 2, now=T2)
    row = next(e for e in summary["entities"] if e["entity_id"] == WEB)
    # Up the first day; the day it was saved or paused counts neither way.
    assert row["down_seconds"] == 0 and row["outage_count"] == 0 and row["uptime_pct"] == pytest.approx(100.0)
    assert await db.get_topology_outages("hyperv", ORG, "device", WEB, days=2, now=T2) == []


async def test_a_failed_machine_is_an_outage_with_its_alert_recovery_and_uptime(notices):
    servers = await _domain()
    one, two = servers[sample.NODE_1], servers[sample.NODE_2]
    await monitor.record(now=T0)

    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, health="failed"))
    await _reported(two[2], _changed(sample.NODE_2, sample.DB, health="degraded"))
    second = await monitor.record([one[0], two[0]], now=T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in second["transitions"]}
    assert changed == {WEB: ("up", "down"), DB: ("up", "degraded")}
    by_key = {event["dedup_key"]: event for kind, event in notices if kind == "raised"}
    assert set(by_key) == {_key(WEB), _key(DB)}
    down = by_key[_key(WEB)]
    assert down["severity"] == "critical" and down["alert_type"] == "topology_availability"
    assert "web-01" in down["message"] and "is down" in down["message"]
    assert by_key[_key(DB)]["severity"] == "warning"

    # Still down at the next report: no second alert.
    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, health="failed"))
    await monitor.record([one[0]], now=T2)
    assert len(_raised(notices)) == 2

    await _reported(one[2], sample.report(sample.NODE_1))
    await _reported(two[2], sample.report(sample.NODE_2))
    third = await monitor.record([one[0], two[0]], now=T3)
    assert {t["entity_id"] for t in third["recoveries"]} == {WEB, DB}

    transitions = await db.get_topology_transitions(provider="hyperv", org_ref=ORG, entity_id=WEB, days=3650)
    assert [t["new_state"] for t in transitions] == ["up", "down", "up"]
    summary = await db.get_topology_availability_summary("hyperv", ORG, None, 3, now=T3)
    rows = {e["entity_id"]: e for e in summary["entities"]}
    # Up one day, down two.
    assert rows[WEB]["down_seconds"] == 2 * 86400 and rows[WEB]["uptime_pct"] == pytest.approx(33.333)
    assert rows[WEB]["outage_count"] == 1 and rows[WEB]["current_state"] == "up"
    # Degraded counts as available.
    assert rows[DB]["uptime_pct"] == pytest.approx(100.0) and rows[DB]["outage_count"] == 0
    outages = await db.get_topology_outages("hyperv", ORG, "device", WEB, days=3, now=T3)
    assert [(o["started_at"], o["ended_at"], o["duration_seconds"]) for o in outages] == [(T1, T3, 2 * 86400)]


async def test_switching_a_failed_machine_off_does_not_close_its_alert(notices):
    servers = await _domain()
    one = servers[sample.NODE_1]
    await monitor.record(now=T0)
    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, health="failed"))
    await monitor.record([one[0]], now=T1)
    assert (await _stored())[WEB]["alert_state"] == "down"

    # A change of reason while still down does not split the outage.
    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, state="off", health="failed"))
    result = await monitor.record([one[0]], now=T2)
    assert result["transitions"] == [] and result["recoveries"] == [] and (await _stored())[WEB]["state"] == "down"
    assert [kind for kind, _ in notices] == ["raised"]


async def test_a_server_that_falls_silent_is_unknown_and_raises_nothing(notices):
    servers = await _domain()
    two = servers[sample.NODE_2]
    await monitor.record(now=T0)
    # Nothing new and nothing changed: nothing is recorded.
    assert await monitor.record(now=T0) is None

    # Its report grows old with no new report at all: the next pass sees it.
    await _report_aged(two[0], STALE + 60)
    result = await monitor.record(now=T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in result["transitions"]}
    assert changed == {f"host:{two[0]}": ("up", "unknown"), DB: ("up", "unknown")}
    assert result["alerts"] == [] and notices == []
    assert (await _stored())[f"host:{two[0]}"]["raw_status"] == "no recent report"
    assert await monitor.record(now=T1) is None

    # It reports again: up, and no recovery, because there was no outage.
    await _reported(two[2], sample.report(sample.NODE_2))
    back = await monitor.record([two[0]], now=T2)
    assert back["recoveries"] == [] and notices == []
    assert (await _stored())[DB]["state"] == "up"
    summary = await db.get_topology_availability_summary("hyperv", ORG, "device", 2, now=T2)
    row = next(e for e in summary["entities"] if e["entity_id"] == f"host:{two[0]}")
    assert row["down_seconds"] == 0 and row["outage_count"] == 0


async def test_a_server_its_cluster_has_down_alerts_on_its_inventory_host_and_recovers(notices):
    servers = await _domain()
    one, two = servers[sample.NODE_1], servers[sample.NODE_2]
    await monitor.record(now=T0)

    await _report_aged(two[0], STALE + 60)
    await _reported(one[2], _nodes(sample.NODE_1, two="down"))
    result = await monitor.record([one[0]], now=T1)
    changed = {t["entity_id"]: (t["old_state"], t["new_state"]) for t in result["transitions"]}
    assert changed == {
        f"host:{two[0]}": ("up", "down"),
        CLUSTER_ID: ("up", "degraded"),
        DB: ("up", "unknown"),
    }
    (alert,) = await db.get_monitoring_alerts(host_id=two[0])
    assert alert["alert_type"] == "topology_availability" and alert["severity"] == "critical"
    assert alert["dedup_key"] == _key(f"host:{two[0]}") and not alert["acknowledged"]
    # The machine of the lost node raised nothing; the cluster a warning.
    assert _key(DB) not in _raised(notices) and _key(CLUSTER_ID, "service") in _raised(notices)

    # Still down: the same alert.
    await _reported(one[2], _nodes(sample.NODE_1, two="down"))
    await monitor.record([one[0]], now=T2)
    assert len(await db.get_monitoring_alerts(host_id=two[0])) == 1

    await _reported(two[2], sample.report(sample.NODE_2))
    await _reported(one[2], sample.report(sample.NODE_1))
    back = await monitor.record([one[0], two[0]], now=T3)
    assert {f"host:{two[0]}", CLUSTER_ID} <= {t["entity_id"] for t in back["recoveries"]}
    (alert,) = await db.get_monitoring_alerts(host_id=two[0])
    assert alert["acknowledged"] and alert["acknowledged_by"] == "auto-resolved"
    assert _key(f"host:{two[0]}") in [event["dedup_key"] for kind, event in notices if kind == "resolved"]


async def test_a_restart_counts_nothing_twice_and_keeps_an_open_alert(notices):
    servers = await _domain()
    one = servers[sample.NODE_1]
    await monitor.record(now=T0)
    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, health="failed"))
    await monitor.record([one[0]], now=T1)
    assert _raised(notices) == [_key(WEB)]

    # The application restarts between two reports: the first pass records again.
    monitor._LAST = None
    entity_values._RULE_STATES.clear()
    again = await monitor.record(now=T2)
    assert again is not None and again["transitions"] == [] and again["alerts"] == [] and again["recoveries"] == []
    assert _raised(notices) == [_key(WEB)]
    assert (await _stored())[WEB]["alert_state"] == "down"
    outages = await db.get_topology_outages("hyperv", ORG, "device", WEB, days=3, now=T2)
    assert [(o["started_at"], o["ended_at"]) for o in outages] == [(T1, None)]
    # A report stored before the restart and not synced yet is used by the first pass after it.
    body = VirtualizationReport.model_validate_json(json.dumps(sample.report(sample.NODE_1))).model_dump(
        mode="json", exclude_none=True
    )
    uids, complete = records.sighted(body["hyperv"])
    assert await store.ingest(one[2], body, uids, complete, 0) == one[0]
    monitor._LAST = None
    assert await monitor.run_pass() == 1
    assert (await _stored())[WEB]["state"] == "up"
    assert await store.pending() == []


async def test_a_pass_with_no_hyperv_server_records_nothing():
    assert await monitor.run_pass() == 0
    assert await db.list_topology_entity_states("hyperv", ORG) == []
    # A Windows server without the role is none either.
    host, _, digest = await _server(sample.LAB)
    await _reported(digest, sample.without_role())
    assert await monitor.record([host], now=T0) is not None
    assert await db.list_topology_entity_states("hyperv", ORG) == []


async def test_a_revoked_agent_is_no_longer_followed_and_its_alerts_close(notices):
    servers = await _domain()
    one, two = servers[sample.NODE_1], servers[sample.NODE_2]
    await _agent_says(two[0], sample.health(cpu=97.0), sample.posture())
    await _reported(two[2], _changed(sample.NODE_2, sample.DB, health="failed"))
    await monitor.record([two[0]], now=T0)  # first sight: a baseline
    await _reported(two[2], sample.report(sample.NODE_2))
    await monitor.record([two[0]], now=T1)
    await _reported(two[2], _changed(sample.NODE_2, sample.DB, health="failed"))
    await monitor.record([two[0]], now=T2)
    cpu_key = f"{_key(f'host:{two[0]}')}:value:host_cpu"
    assert {_key(DB), cpu_key} <= await _open_keys() | set(_raised(notices))
    assert cpu_key in await _open_keys()

    assert await agents.revoke(two[0])
    await sync.retire_unreported_machines()
    await monitor.forget_removed()
    stored = await _stored()
    assert f"host:{two[0]}" not in stored and DB not in stored
    # The other node, its machines and the cluster stay.
    assert {f"host:{one[0]}", WEB, FILES, CLUSTER_ID} <= set(stored)
    assert cpu_key not in await _open_keys()
    # No recovery was announced for something that did not recover.
    assert [event["dedup_key"] for kind, event in notices if kind == "resolved"] == []


async def test_an_uptime_sla_target_counts_switched_off_time_as_down(notices):
    servers = await _domain()
    one, lab = servers[sample.NODE_1], servers[sample.LAB]
    await monitor.record(now="2026-01-01 00:00:00")
    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, health="failed"))
    await _reported(lab[2], _changed(sample.LAB, sample.BUILD, state="off"))
    await monitor.record([one[0], lab[0]], now="2026-01-02 00:00:00")
    notices.clear()

    target = await db.create_sla_target(
        "Machine uptime", "uptime", 99.0, 95.0, window_days=2, provider="hyperv", org_ref=ORG, entity_type="device"
    )
    try:
        result = await monitoring_routes.run_sla_cycle(datetime(2026, 1, 3, tzinfo=UTC))
        assert result["topology_evaluation"]["targets"] >= 1
        rows = await db.get_topology_sla_compliance(provider="hyperv", org_ref=ORG, target_id=target)
        by_id = {r["entity_id"]: r for r in rows}
        # Up one day, down one.
        assert by_id[WEB]["status"] == "breach" and by_id[WEB]["value"] == pytest.approx(50.0)
        # Running one day, switched off the next.
        assert by_id[BUILD]["status"] == "breach" and by_id[BUILD]["value"] == pytest.approx(50.0)
        assert by_id[f"host:{one[0]}"]["status"] == "met" and by_id[DB]["status"] == "met"
        # Already off at the first report.
        assert by_id[FILES]["status"] == "breach" and by_id[FILES]["value"] == pytest.approx(0.0)

        alerts = [event for kind, event in notices if kind == "raised" and event["alert_type"] == "sla_breach"]
        assert {e["dedup_key"] for e in alerts} == {
            f"sla:topo:{target}:hyperv:{ORG}:device:{uid}" for uid in (WEB, BUILD, FILES)
        }
        assert all(e["severity"] == "critical" and "Machine uptime" in e["message"] for e in alerts)
        # Unchanged status: no second alert.
        await monitoring_routes.run_sla_cycle(datetime(2026, 1, 3, 1, tzinfo=UTC))
        assert len([e for kind, e in notices if kind == "raised" and e["alert_type"] == "sla_breach"]) == 3
    finally:
        await db.delete_sla_target(target)


# ── Values and their alerts, stored ──────────────────────────────────────────


async def test_virtualization_health_limits_hosts_and_records_to_the_readers_group(monkeypatch, request):
    monkeypatch.setattr(app_state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    servers = await _domain()
    lab, _, digest = servers[sample.LAB]
    clusters, machines = await _clusters(), await _machines()
    lab_id = str(clusters[sample.LAB]["id"])
    build_id = str(machines["build-01"]["id"])

    # Both reports must fall inside the health query's rolling seven-day window.
    now = datetime.now(UTC)
    await _agent_says(lab, sample.health(memory=97.3), sample.posture())
    first = await monitor.record([lab], now=store_time(now - timedelta(minutes=1)))
    assert first["values"]["raised"] == 1
    # Memory recovers, the server's CPU is busy, and the VM's CPU is now unread.
    await _agent_says(lab, sample.health(cpu=93.75), sample.posture())
    await _reported(digest, _changed(sample.LAB, sample.BUILD, cpu_percent=None))
    await monitor.record([lab], now=store_time(now))

    built = admin.post("/api/sources/sample?provider=vsphere")
    assert built.status_code == 201, built.text
    response = admin.get("/api/virtualization/health")
    assert response.status_code == 200, response.text
    health = response.json()
    assert {d["provider"] for d in health["datastores"]} == {"vsphere"}
    assert {h["provider"] for h in health["hosts"]} == {"vsphere", "hyperv"}
    assert {h["host_id"] for h in health["hosts"] if h["provider"] == "hyperv"} == {s[0] for s in servers.values()}
    assert health["clusters"][str(clusters[sample.CLUSTER]["id"])]["entity"] == f"hyperv:{ORG}:service:{CLUSTER_ID}"
    assert health["virtual_machines"][str(machines["web-01"]["id"])]["entity"] == f"hyperv:{ORG}:device:{WEB}"
    assert any(vm["provider"] == "vsphere" for vm in health["virtual_machines"].values())

    host = next(h for h in health["hosts"] if h["host_id"] == lab)
    assert host["cluster_id"] == int(lab_id)
    assert (host["load"]["cpu_pct"], host["alerts"], host["alert_severity"]) == (93.75, 1, "warning")
    build = health["virtual_machines"][build_id]
    assert build["entity"] == f"hyperv:{ORG}:device:{BUILD}"
    assert build["sampled_at"] == store_time(now)
    assert build["load"] == {"cpu_pct": None, "memory_mb": 2048}

    group_id = (await db.get_host(lab))["group_id"]
    reader = user_client(admin, "lab-reader", features=["virtualization"], read_groups=[group_id])
    response = reader.get("/api/virtualization/health")
    assert response.status_code == 200, response.text
    scoped = response.json()
    assert scoped["datastores"] == []
    assert scoped["hosts"] == [host]
    assert scoped["clusters"] == {lab_id: health["clusters"][lab_id]}
    assert scoped["virtual_machines"] == {build_id: build}
    assert scoped["virtual_machines"][build_id]["load"]["cpu_pct"] is None


async def test_values_are_stored_once_per_report_and_a_value_not_read_is_a_gap():
    servers = await _domain()
    one, two = servers[sample.NODE_1], servers[sample.NODE_2]
    first = await monitor.record([one[0], two[0]], now=T0)
    # Two servers with four values each, three machines with two each.
    assert first["values"]["stored"] == 2 * 4 + 3 * 2

    # Only the first node reports again: the second gets no new value.
    await _agent_says(one[0], sample.health(cpu=None, memory=64.0), sample.posture())
    await _reported(one[2], _changed(sample.NODE_1, sample.WEB, cpu_percent=None, memory_assigned_mb=9000))
    second = await monitor.record([one[0]], now=T1)
    assert second["values"]["stored"] == 4 + 2 * 2

    host = await _history(f"host:{one[0]}", T1)
    assert set(host) == set(metrics.KIND_METRICS["host"])
    assert host[metrics.MEMORY_PCT]["samples"] == [
        {"sampled_at": T0, "value": 60.0},
        {"sampled_at": T1, "value": 64.0},
    ]
    # Not read: a gap, no 0, and left out of the daily rollup.
    assert [s["value"] for s in host[metrics.CPU_PCT]["samples"]] == [35.0, None]
    assert [d["avg"] for d in host[metrics.CPU_PCT]["daily"]] == [35.0]
    assert [s["value"] for s in host[metrics.RUNNING_MACHINES]["samples"]] == [1.0, 1.0]
    web = await _history(WEB, T1)
    assert set(web) == set(metrics.KIND_METRICS["virtual_machine"])
    assert [s["value"] for s in web[metrics.CPU_PCT]["samples"]] == [25.0, None]
    assert [s["value"] for s in web[metrics.MEMORY_ASSIGNED_MB]["samples"]] == [8192.0, 9000.0]
    # A machine that is off: every value a gap.
    files = await _history(FILES, T1)
    assert {s["value"] for name in files for s in files[name]["samples"]} == {None}
    other = await _history(f"host:{two[0]}", T1)
    assert [s["sampled_at"] for s in other[metrics.CPU_PCT]["samples"]] == [T0]
    # The server that was not in either pass has no history yet.
    assert await _history(f"host:{servers[sample.LAB][0]}", T1) == {}


async def test_shared_datastore_on_both_pages_with_one_chart_sample(monkeypatch, request):
    monkeypatch.setattr(app_state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    one, two = await _server(sample.NODE_1), await _server(sample.NODE_2)
    for server, report in ((one, _volume_report(sample.NODE_1, free_bytes=0)), (two, _volume_report(sample.NODE_2))):
        body = VirtualizationReport.model_validate(report).model_dump(mode="json", exclude_none=True)
        uids, complete = records.sighted(body["hyperv"])
        assert await store.ingest(server[2], body, uids, complete, 0) == server[0]
    assert await monitor.run_pass() == 2
    assert await monitor.run_pass() == 0
    assert admin.post("/api/sources/sample?provider=vsphere").status_code == 201
    stores = admin.get("/api/virtualization/health").json()["datastores"]
    assert {d["provider"] for d in stores} == {"hyperv", "vsphere"}
    (shared,) = [d for d in stores if d["provider"] == "hyperv"]
    assert shared["state"] == "up" and shared["alerts"] == 0 and "Blue" in shared["name"]
    assert shared["load"] == {"storage_pct": 75, "storage_bytes": 750e9, "free_bytes": 250e9, "capacity_bytes": 1e12}
    uid = shared["entity"].split(":", 3)[3]
    base = "/api/availability/topology"
    params = {"provider": "hyperv", "org_ref": ORG, "entity_type": "service", "entity_id": uid}
    entity = admin.get(f"{base}/entity", params=params).json()["entity"]
    assert entity["has_values"] and entity["org_name"] == "Microsoft Hyper-V"
    values = admin.get(f"{base}/metrics", params=params).json()["values"]
    usage = next(v for v in values if v["metric"] == metrics.STORAGE_USED_PCT)
    assert usage["unit"] == "%" and [s["value"] for s in usage["samples"]] == [75]
    # Either node can raise or resolve the same volume's alert.
    key = f"{_key(uid, 'service')}:value:datastore_full"
    now = datetime.now(UTC)
    await _reported(one[2], _volume_report(sample.NODE_1, free_bytes=0))
    await monitor.record([one[0]], now=store_time(now + timedelta(minutes=5)))
    assert key in await _open_keys()
    await _reported(two[2], _volume_report(sample.NODE_2))
    await monitor.record([two[0]], now=store_time(now + timedelta(minutes=10)))
    assert key not in await _open_keys()
    group = (await db.get_host(one[0]))["group_id"]
    reader = user_client(admin, "volume-reader", features=["virtualization"], read_groups=[group])
    assert reader.get("/api/virtualization/health").json()["datastores"] == []


async def test_datastore_full_and_rule_survive_a_failed_read_and_restart_then_resolve(notices):
    host, _, digest = await _server(sample.LAB)
    rule = await db.create_alert_rule("Low free space", metrics.STORAGE_FREE_BYTES, operator="<", value=160e9)
    await _reported(digest, _volume_report(sample.LAB, free_bytes=150_000_000_000))
    first = await monitor.record([host], now=T0)
    assert first["values"]["raised"] == 2
    (uid,) = [key for key in await _stored() if key.startswith("datastore:")]
    key = _key(uid, "service")
    full, low = f"{key}:value:datastore_full", f"{key}:rule:{rule}"
    assert await _open_keys() == {full, low}
    (alert,) = await db.get_monitoring_alerts(dedup_keys=[full], limit=None)
    assert alert["host_id"] is None and alert["severity"] == "warning" and alert["value"] == 85
    assert "filling up" in alert["message"]
    monitor._LAST = None
    assert (await monitor.record(now=T1))["values"]["stored"] == 0
    await _reported(digest, sample.report(sample.LAB))
    legacy = await monitor.record([host], now="2026-01-11 12:00:00")
    assert legacy["values"]["raised"] == legacy["values"]["resolved"] == 0
    assert (await _stored())[uid]["state"] == "up"
    assert await _open_keys() == {full, low}
    failed = sample.report(sample.LAB)
    failed["hyperv"]["storage"] = {"status": "failed"}
    await _reported(digest, failed)
    await monitor.record([host], now=T2)
    assert (await _stored())[uid]["state"] == "unknown" and await _open_keys() == {full, low}
    await _reported(digest, _volume_report(sample.LAB))
    assert (await monitor.record([host], now=T3))["values"]["resolved"] == 2
    assert not await _open_keys()
    history = await db.get_topology_entity_value_history("hyperv", ORG, "service", uid, 7, now=T3)
    assert [s["value"] for s in history[metrics.STORAGE_USED_PCT]["samples"]] == [85, None, 75]


async def test_omitted_storage_keeps_the_original_state_and_space_until_it_expires(monkeypatch, request):
    monkeypatch.setattr(app_state, "API_RATE_LIMIT_TRACKER", {})
    admin = admin_client(monkeypatch, request)
    host, _, digest = await _server(sample.LAB)
    await _reported(digest, _volume_report(sample.LAB))
    await _report_aged(host, 300)
    await monitor.record([host], now=store_time(datetime.now(UTC) - timedelta(minutes=5)))
    (before,) = admin.get("/api/virtualization/health").json()["datastores"]
    uid = before["entity"].split(":", 3)[3]
    observed = (await _stored())[uid]["meta"]["observed_epoch"]
    await _reported(digest, sample.report(sample.LAB))
    monitor._LAST = None
    await monitor.record([host])
    (after,) = admin.get("/api/virtualization/health").json()["datastores"]
    assert after["state"] == before["state"] == "up"
    assert after["load"] == before["load"] and after["load"]["storage_pct"] == 75
    assert after["sampled_at"] == before["sampled_at"]
    previous = (await _stored())[uid]
    assert previous["meta"]["observed_epoch"] == observed
    # Another report without storage arrives just past the original expiry.
    row = _row(host, sample.LAB, age_seconds=0, received_epoch=observed + STALE + 1)
    aged = availability.build_inventory(
        [row], [], stale_seconds=STALE, health_stale_seconds=protocol.OFFLINE_SECONDS,
        misses_limit=protocol.VIRTUALIZATION_MISSES, previous_services=[previous],
    )
    assert _states(aged)[uid] == ("unknown", "no recent report")
    assert monitor._reported_by(aged, {host})["datastores"] == []


@pytest.mark.parametrize("new_state", ["online", "no_access"])
@pytest.mark.parametrize("failed", [False, True])
async def test_old_peer_cannot_reverse_a_newer_volume_decision_after_restart(new_state, failed, notices):
    one, two = await _server(sample.NODE_1), await _server(sample.NODE_2)
    old_state = "no_access" if new_state == "online" else "online"
    await _reported(one[2], _volume_report(sample.NODE_1, state=old_state))
    await monitor.record([one[0]], now=T0)
    await _reported(two[2], _volume_report(sample.NODE_2, state=new_state))
    await monitor.record([two[0]], now=T1)
    (uid,) = [key for key in await _stored() if key.startswith("datastore:")]
    expected = "up" if new_state == "online" else "down"
    assert (await _stored())[uid]["state"] == expected
    key = _key(uid, "service")
    assert (key in await _open_keys()) == (expected == "down")
    notices.clear()
    report = sample.report(sample.NODE_2)
    if failed:
        report["hyperv"]["storage"] = {"status": "failed"}
    await _reported(two[2], report)
    monitor._LAST = None
    await monitor.record([two[0]], now=T2)
    assert (await _stored())[uid]["state"] == ("unknown" if failed else expected)
    assert (key in await _open_keys()) == (expected == "down")
    assert not [event for _, event in notices if event["dedup_key"] == key]


async def test_only_a_newer_complete_list_retires_a_shared_volume(notices):
    one, two = await _server(sample.NODE_1), await _server(sample.NODE_2)
    empty = sample.report(sample.NODE_1)
    empty["hyperv"]["storage"] = {"status": "ok", "rows": []}
    await _reported(one[2], empty)
    await monitor.record([one[0]], now=T0)
    full = _volume_report(sample.NODE_2, free_bytes=40_000_000_000)
    await _reported(two[2], full)
    await monitor.record([two[0]], now=T1)
    (uid,) = [key for key in await _stored() if key.startswith("datastore:")]
    key = f"{_key(uid, 'service')}:value:datastore_full"
    assert key in await _open_keys()
    failed = sample.report(sample.NODE_2)
    failed["hyperv"]["storage"] = {"status": "failed"}
    await _reported(two[2], failed)
    monitor._LAST = None
    await monitor.record([two[0]], now=T2)
    assert (await _stored())[uid]["state"] == "unknown" and key in await _open_keys()
    await _reported(two[2], full)
    await monitor.record([two[0]], now=T3)
    await _reported(one[2], empty)
    await monitor.record([one[0]], now="2026-01-13 00:05:00")
    assert uid not in await _stored() and key not in await _open_keys()
    await _reported(one[2], sample.report(sample.NODE_1))
    monitor._LAST = None
    await monitor.record([one[0]], now="2026-01-13 00:10:00")
    assert uid not in await _stored()


async def test_datastore_outage_counts_against_service_uptime_sla(notices):
    host, _, digest = await _server(sample.NODE_1)
    for at, state in ((T0, "online"), (T1, "no_access"), (T2, "online")):
        await _reported(digest, _volume_report(sample.NODE_1, state=state))
        await monitor.record([host], now=at)
    (uid,) = [key for key in await _stored() if key.startswith("datastore:")]
    outages = await db.get_topology_outages("hyperv", ORG, "service", uid, days=2, now=T2)
    assert [o["duration_seconds"] for o in outages] == [86400]
    target = await db.create_sla_target(
        "Volume uptime", "uptime", 99.0, 95.0, window_days=2, provider="hyperv", org_ref=ORG, entity_type="service"
    )
    try:
        await monitoring_routes.run_sla_cycle(datetime(2026, 1, 12, tzinfo=UTC))
        rows = await db.get_topology_sla_compliance(provider="hyperv", org_ref=ORG, target_id=target)
        volume = next(row for row in rows if row["entity_id"] == uid)
        assert volume["status"] == "breach" and volume["value"] == pytest.approx(50)
    finally:
        await db.delete_sla_target(target)


async def test_a_server_short_of_cpu_alerts_on_its_host_escalates_and_resolves(notices):
    servers = await _domain()
    one = servers[sample.NODE_1]
    key = f"{_key(f'host:{one[0]}')}:value:host_cpu"
    await monitor.record([one[0]], now=T0)
    assert key not in await _open_keys()

    async def report(cpu: float | None, now: str) -> dict:
        await _agent_says(one[0], sample.health(cpu=cpu), sample.posture())
        await _reported(one[2], sample.report(sample.NODE_1))
        return (await monitor.record([one[0]], now=now))["values"]

    assert (await report(93.75, T1))["raised"] == 1
    (alert,) = await db.get_monitoring_alerts(dedup_keys=[key], limit=None)
    assert alert["host_id"] == one[0] and alert["severity"] == "warning" and alert["metric"] == metrics.CPU_PCT
    assert alert["value"] == 93.75 and alert["threshold"] == 90.0
    assert alert["message"] == f"Hyper-V server {sample.NODE_1} is using 93.8% of its CPU"

    await report(97.0, T2)
    (alert,) = await db.get_monitoring_alerts(dedup_keys=[key], limit=None)
    assert alert["severity"] == "critical" and not alert["acknowledged"]

    # Not read: the alert neither closes nor repeats as resolved.
    counts = await report(None, "2026-01-12 06:00:00")
    assert counts["resolved"] == 0 and key in await _open_keys()

    counts = await report(40.0, T3)
    assert counts["resolved"] == 1 and key not in await _open_keys()
    assert [event["dedup_key"] for kind, event in notices if kind == "resolved"] == [key]


async def test_a_server_short_of_memory_alerts_and_a_mute_holds_it_back(notices):
    servers = await _domain()
    one, two = servers[sample.NODE_1], servers[sample.NODE_2]
    await monitor.record([one[0], two[0]], now=T0)
    await db.create_topology_mute(
        "hyperv",
        ORG,
        "entity",
        entity_type="device",
        entity_id=f"host:{two[0]}",
        reason="planned work",
        created_by="admin",
    )
    for server, name in ((one, sample.NODE_1), (two, sample.NODE_2)):
        await _agent_says(server[0], sample.health(memory=97.3), sample.posture())
        await _reported(server[2], sample.report(name))
    counts = (await monitor.record([one[0], two[0]], now=T1))["values"]
    assert counts["raised"] == 1
    key = f"{_key(f'host:{one[0]}')}:value:host_memory"
    (alert,) = await db.get_monitoring_alerts(dedup_keys=[key], limit=None)
    assert alert["severity"] == "critical" and "97.3% of its memory" in alert["message"]
    # The muted server raised nothing.
    assert f"{_key(f'host:{two[0]}')}:value:host_memory" not in await _open_keys()


async def test_an_alert_rule_on_a_machine_value_is_raised_and_resolved(notices):
    rule_id = await db.create_alert_rule(
        "Busy machine", metrics.CPU_PCT, operator=">=", value=80, severity="warning", critical_value=95
    )
    servers = await _domain()
    two = servers[sample.NODE_2]
    key = f"{_key(DB)}:rule:{rule_id}"
    await monitor.record([two[0]], now=T0)
    # db-01 at 70% and the server at 35%: nothing.
    assert not {k for k in await _open_keys() if ":rule:" in k}

    await _reported(two[2], _changed(sample.NODE_2, sample.DB, cpu_percent=88))
    counts = (await monitor.record([two[0]], now=T1))["values"]
    assert counts["raised"] == 1
    (alert,) = await db.get_monitoring_alerts(dedup_keys=[key], limit=None)
    assert alert["rule_id"] == rule_id and alert["alert_type"] == "threshold" and alert["severity"] == "warning"
    assert alert["metric"] == metrics.CPU_PCT and alert["value"] == 88.0 and alert["threshold"] == 80.0
    assert alert["message"].startswith("db-01: Rule 'Busy machine'") and alert["subject_kind"] == "entity"

    # The machine is switched off: its CPU is not read, which resolves nothing.
    await _reported(two[2], _changed(sample.NODE_2, sample.DB, state="off", cpu_percent=None, memory_assigned_mb=None))
    counts = (await monitor.record([two[0]], now=T2))["values"]
    assert counts["resolved"] == 0 and key in await _open_keys()

    await _reported(two[2], sample.report(sample.NODE_2))
    counts = (await monitor.record([two[0]], now=T3))["values"]
    assert counts["resolved"] == 1 and key not in await _open_keys()


async def test_a_scoped_rule_takes_in_the_server_it_names_and_no_machine():
    servers = await _domain()
    one, two = servers[sample.NODE_1], servers[sample.NODE_2]
    scoped = await db.create_alert_rule(
        "This server's machines", metrics.RUNNING_MACHINES, operator=">=", value=1, host_id=one[0]
    )
    await monitor.record([one[0], two[0]], now=T0)
    # The second node runs a machine too, but the rule names the first.
    assert {k for k in await _open_keys() if ":rule:" in k} == {f"{_key(f'host:{one[0]}')}:rule:{scoped}"}
    (alert,) = await db.get_monitoring_alerts(host_id=one[0])
    assert alert["rule_id"] == scoped


# ── Software versions ────────────────────────────────────────────────────────


def test_a_windows_version_is_tracked_as_the_system_gives_it():
    assert windows_server_version("10.0.20348.2227") == "10.0.20348.2227"
    assert windows_server_version(" 10.0.20348 ") == "10.0.20348"
    for raw in ("2022", "unknown", "", None, "10.0", "Windows Server 2022", "10.0.20348.2227 extra"):
        assert windows_server_version(raw) == ""
    assert PLATFORMS["windows-server"]["label"] == "Windows Server"


@pytest.mark.parametrize(
    ("version", "series", "ends"),
    [
        ("10.0.14393.7426", "10.0.14393", "2027-01-12"),
        ("10.0.17763.6414", "10.0.17763", "2029-01-09"),
        ("10.0.20348", "10.0.20348", "2031-10-14"),
        ("10.0.20348.2227", "10.0.20348", "2031-10-14"),
        ("10.0.26100.2314", "10.0.26100", "2034-11-14"),
    ],
)
def test_each_windows_server_release_has_its_published_end_of_support(version, series, ends):
    found = lifecycle.evaluate("windows-server", version, date(2026, 6, 1))
    assert (found["series"], found["date"], found["source"]) == (series, ends, "published")
    assert found["status"] == "supported" and ends in found["basis"] and "extended support" in found["basis"]
    assert lifecycle.evaluate("windows-server", version, date.fromisoformat(ends))["status"] == "end_of_life"


def test_a_windows_release_that_is_not_listed_is_unknown_and_an_entry_wins():
    unknown = lifecycle.evaluate("windows-server", "10.0.25398.1085", date(2026, 6, 1))
    assert (unknown["series"], unknown["status"], unknown["date"]) == ("10.0.25398", "unknown", None)
    assert lifecycle.evaluate("windows-server", "", date(2026, 6, 1))["status"] == "unknown"
    entry = {"platform": "windows-server", "series": "10.0.20348", "eol_date": "2026-01-31", "enabled": True}
    mine = lifecycle.evaluate("windows-server", "10.0.20348.2227", date(2026, 6, 1), [entry])
    assert (mine["date"], mine["source"], mine["status"]) == ("2026-01-31", "entry", "end_of_life")
    # The date of one platform is not another's.
    assert lifecycle.evaluate("esxi", "10.0.20348", date(2026, 6, 1))["date"] is None


async def test_each_hyperv_server_is_listed_once_with_its_windows_version():
    servers = await _domain()
    one, two, lab = (servers[name][0] for name in (sample.NODE_1, sample.NODE_2, sample.LAB))
    # The second node sent no posture report yet: the version without its update revision.
    await _agent_says(two, sample.health(), None)
    # The third sent no report that names a version at all.
    await _agent_says(lab, None, None)
    # The inventory knows a version of the first node too (read some other way).
    await db.update_host_device_info(one, "Example Server", "10.0.20348")

    devices = {d["device_key"]: d for d in await monitor.tracked_devices()}
    assert set(devices) == {f"hyperv:{one}", f"hyperv:{two}"}
    first = devices[f"hyperv:{one}"]
    assert (first["platform"], first["version"], first["raw_version"]) == (
        "windows-server",
        sample.PATCHED_VERSION,
        sample.PATCHED_VERSION,
    )
    assert (first["source"], first["org_ref"], first["host_id"], first["name"]) == ("hyperv", ORG, one, sample.NODE_1)
    assert (first["model"], first["site"], first["org_name"]) == (
        "Windows Server 2022",
        sample.CLUSTER,
        "Microsoft Hyper-V",
    )
    assert devices[f"hyperv:{two}"]["version"] == sample.BASE_VERSION

    entries = await software.collect_software_entries()
    mine = [e for e in entries if e.get("host_id") in (one, two, lab)]
    # Once each: the inventory's own row of the first node is not listed beside it.
    assert sorted(e["device_key"] for e in mine) == sorted([f"hyperv:{one}", f"hyperv:{two}"])


async def test_a_posture_report_from_before_an_upgrade_does_not_name_the_version():
    servers = await _domain()
    one = servers[sample.NODE_1][0]
    # Upgraded to Windows Server 2025: the health report is the newer one.
    newer = sample.health() | {"release": "2025", "kernel": "10.0.26100"}
    await _agent_says(one, newer, sample.posture())
    (device,) = [d for d in await monitor.tracked_devices() if d["host_id"] == one]
    assert (device["version"], device["model"]) == ("10.0.26100", "Windows Server 2025")
