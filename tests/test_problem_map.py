"""The topology around one alert or incident
(``netcontrol.routes.problem_map``)."""

from __future__ import annotations

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol.routes import problem_map, topology
from netcontrol.routes.monitoring import _track_availability_from_poll

from mcp_helpers import admin_client, user_client

# ── Pure helpers ─────────────────────────────────────────────────────────────


def test_nearest_walks_two_hops_and_orders_subjects_first():
    adjacency = {1: {2}, 2: {1, 3}, 3: {2, 4}, 4: {3}, 9: set()}
    labels = {1: "a", 2: "b", 3: "c", 4: "d", 9: "z"}
    assert problem_map.nearest({9}, {1}, adjacency, labels) == [(9, 0), (1, 0), (2, 1), (3, 2)]


# ── The endpoints ────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setitem(state.MONITORING_CONFIG, "host_down_after_polls", 2)
    topology.invalidate_topology_cache()
    request.addfinalizer(topology.invalidate_topology_cache)
    return admin_client(monkeypatch, request)


async def _poll(host_id: int, status: str) -> None:
    poll_id = await db.create_monitoring_poll(host_id, poll_status=status, if_details="[]")
    await _track_availability_from_poll({"host_id": host_id, "poll_status": status, "if_details": []}, poll_id)


async def _link(a: int, b: int, port: int) -> None:
    await db.upsert_topology_link(a, "", f"Gi0/{port}", b, "", f"host-{b}", "Gi0/48")


async def _alert(host_id: int, message: str) -> int:
    return await db.create_monitoring_alert(
        host_id, None, "status", "host_down", message, "critical", dedup_key=f"{host_id}:host_down:status"
    )


async def _world() -> dict[str, int]:
    """edge - core - dist, three devices behind dist in a chain (all four
    stopped answering), a neighbor of core in group B and a device with no
    links."""
    group_a = await db.create_group("problem-a")
    group_b = await db.create_group("problem-b")
    ids = {"a": group_a, "b": group_b}
    names = ("edge", "core", "dist", "acc", "ap", "cam", "lone")
    for number, name in enumerate(names, start=1):
        ids[name] = await db.add_host(group_a, f"{name}-01", f"192.0.2.{number}", address_confirmed=True)
    ids["other"] = await db.add_host(group_b, "other-01", "192.0.2.20", address_confirmed=True)
    chain = ("edge", "core", "dist", "acc", "ap", "cam")
    for port, (a, b) in enumerate(zip(chain, chain[1:]), start=1):
        await _link(ids[a], ids[b], port)
    await _link(ids["core"], ids["other"], 20)
    for name in (*names, "other"):
        await _poll(ids[name], "ok")
    for _ in range(2):
        for name in ("dist", "acc", "ap", "cam"):
            await _poll(ids[name], "error")
    ids["root_alert"] = await _alert(ids["dist"], "Host is down")
    ids["lone_alert"] = await _alert(ids["lone"], "Host is down")
    return ids


def _nodes(resp) -> dict[int, dict]:
    assert resp.status_code == 200, resp.text
    return {n["id"]: n for n in resp.json()["nodes"]}


def test_root_cause_shows_what_is_behind_it_and_two_hops_around(admin):
    ids = admin.raw.portal.call(_world)
    resp = admin.get(f"/api/monitoring/alerts/{ids['root_alert']}/topology")
    nodes = _nodes(resp)
    assert set(nodes) == {ids[n] for n in ("edge", "core", "dist", "acc", "ap", "cam", "other")}
    assert nodes[ids["dist"]]["subject"] and nodes[ids["dist"]]["state"] == "down"
    assert nodes[ids["dist"]]["alerts_open"] == 1
    for name in ("acc", "ap", "cam"):
        assert nodes[ids[name]]["affected"] and nodes[ids[name]]["distance"] == 0
        assert nodes[ids[name]]["state"] == "unreachable"
    assert (nodes[ids["core"]]["distance"], nodes[ids["edge"]]["distance"]) == (1, 2)
    body = resp.json()
    assert resp.json()["nodes"][0]["id"] == ids["dist"]
    assert {(link["from"], link["to"]) for link in body["links"]} >= {(ids["core"], ids["dist"])}
    assert (body["truncated"], body["total"], body["omitted"]) == (False, 7, 0)


def test_device_with_no_links_is_shown_alone(admin):
    ids = admin.raw.portal.call(_world)
    resp = admin.get(f"/api/monitoring/alerts/{ids['lone_alert']}/topology")
    assert set(_nodes(resp)) == {ids["lone"]}
    assert resp.json()["links"] == []


def test_manual_dependency_counts_as_a_link(admin):
    ids = admin.raw.portal.call(_world)
    admin.raw.portal.call(db.set_host_dependencies, ids["lone"], [ids["core"]])
    resp = admin.get(f"/api/monitoring/alerts/{ids['lone_alert']}/topology")
    assert ids["core"] in _nodes(resp)
    assert {"from": ids["lone"], "to": ids["core"], "protocol": "depends-on"}.items() <= next(
        link for link in resp.json()["links"] if link["protocol"] == "depends-on"
    ).items()


def test_cap_keeps_the_nearest_and_says_so(admin, monkeypatch):
    ids = admin.raw.portal.call(_world)
    monkeypatch.setattr(problem_map, "MAX_DEVICES", 5)
    resp = admin.get(f"/api/monitoring/alerts/{ids['root_alert']}/topology")
    nodes = _nodes(resp)
    assert set(nodes) == {ids[n] for n in ("dist", "acc", "ap", "cam", "core")}
    body = resp.json()
    assert (body["truncated"], body["total"], body["omitted"], body["limit"]) == (True, 7, 2, 5)
    assert all(link["from"] in nodes and link["to"] in nodes for link in body["links"])


def test_scoped_user_sees_only_their_devices(admin):
    ids = admin.raw.portal.call(_world)
    features = ["monitoring", "topology"]
    viewer = user_client(admin, "problem-a-viewer", features=features, read_groups=[ids["a"]])
    nodes = _nodes(viewer.get(f"/api/monitoring/alerts/{ids['root_alert']}/topology"))
    assert ids["other"] not in nodes and ids["dist"] in nodes
    outsider = user_client(admin, "problem-b-viewer", features=features, read_groups=[ids["b"]])
    assert outsider.get(f"/api/monitoring/alerts/{ids['root_alert']}/topology").status_code == 404
    assert outsider.get("/api/monitoring/incidents/999999/topology").status_code == 404


def test_incident_is_mapped_around_its_alerts_devices(admin):
    ids = admin.raw.portal.call(_world)

    async def _incident() -> int:
        acc = await _alert(ids["acc"], "Host is down")
        grouped = await db.group_alert_into_incident(acc, root_host_id=ids["dist"])
        return int(grouped["incident_id"])

    incident_id = admin.raw.portal.call(_incident)
    resp = admin.get(f"/api/monitoring/incidents/{incident_id}/topology")
    nodes = _nodes(resp)
    assert nodes[ids["dist"]]["subject"] and nodes[ids["acc"]]["subject"]
    assert ids["core"] in nodes and ids["lone"] not in nodes
