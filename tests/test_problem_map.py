"""The topology around one alert or incident
(``netcontrol.routes.problem_map``)."""

from __future__ import annotations

import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import service_status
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


async def _subject_alert(kind: str, ref: str) -> int:
    """An alert with no inventory device of its own."""
    return await db.create_monitoring_alert(
        None, None, "status", "subject_down", "Down", "critical", subject_kind=kind, subject_ref=ref
    )


def test_service_alert_shows_its_member_devices(admin):
    async def _setup() -> tuple[list[int], int]:
        group = await db.create_group("problem-service")
        hosts = [await db.add_host(group, f"svc-{n}", f"192.0.2.{n}", address_confirmed=True) for n in (31, 32)]
        members = [{"member_type": "host", "host_id": h} for h in hosts]
        fields = service_status.validate_service({"name": "Example service", "members": members})
        service = await db.create_service(fields)
        return hosts, await _subject_alert("service", str(service))

    hosts, alert = admin.raw.portal.call(_setup)
    nodes = _nodes(admin.get(f"/api/monitoring/alerts/{alert}/topology"))
    assert set(nodes) == set(hosts)
    assert all(node["subject"] and node["affected"] for node in nodes.values())


def test_collected_device_alert_shows_that_device(admin):
    async def _setup() -> int:
        device = {"entity_type": "device", "entity_id": "dev-1", "name": "branch-gw", "state": "down"}
        await db.apply_topology_entity_states("cato", 11, [device])
        return await _subject_alert("entity", "cato:11:device:dev-1")

    alert = admin.raw.portal.call(_setup)
    resp = admin.get(f"/api/monitoring/alerts/{alert}/topology")
    nodes = _nodes(resp)
    assert set(nodes) == {"entity:cato:11:dev-1"}
    node = nodes["entity:cato:11:dev-1"]
    assert (node["host_id"], node["in_inventory"], node["label"], node["state"]) == (None, False, "branch-gw", "down")
    assert node["subject"] and resp.json()["total"] == 1


@pytest.mark.parametrize(("kind", "ref"), [("service", "999999"), ("entity", "cato:11:device:gone")])
def test_alert_with_no_resolvable_device_is_empty(admin, kind, ref):
    alert = admin.raw.portal.call(_subject_alert, kind, ref)
    resp = admin.get(f"/api/monitoring/alerts/{alert}/topology")
    assert _nodes(resp) == {}
    assert (resp.json()["links"], resp.json()["total"]) == ([], 0)


# ── What changed before the first alert ──────────────────────────────────────

FIRST = "2026-03-10 12:00:00"
INSIDE = "2026-03-10 11:00:00"
EDGE_OF_WINDOW = "2026-03-09 12:00:00"
TOO_OLD = "2026-03-09 11:59:00"
AFTER = "2026-03-10 12:01:00"


async def _stamp(table: str, column: str, row_id: int, value: str) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(f"UPDATE {table} SET {column} = ? WHERE id = ?", (value, row_id))
        await conn.commit()
    finally:
        await conn.close()


async def _changed_world() -> dict:
    """``_world`` with one change of each kind on ``core`` inside the window,
    and changes outside it."""
    ids = await _world()
    core = ids["core"]
    await _stamp("monitoring_alerts", "created_at", ids["root_alert"], FIRST)
    credential = await db.create_credential("problem-cred", "user", "x")
    snapshot = await db.create_config_snapshot(core, "hostname core-01")
    for label, at in (
        ("drift", INSIDE),
        ("drift_edge", EDGE_OF_WINDOW),
        ("drift_old", TOO_OLD),
        ("drift_after", AFTER),
    ):
        ids[label] = await db.create_config_drift_event(core, snapshot, None, "+x", 1, 0)
        await _stamp("config_drift_events", "detected_at", ids[label], at)
    for label, at in (("deployment", INSIDE), ("deployment_old", TOO_OLD)):
        ids[label] = await db.create_deployment(label, ids["a"], credential, host_ids=f"[{core}]")
        await _stamp("deployments", "started_at", ids[label], at)
    for label, at in (("campaign", INSIDE), ("campaign_old", TOO_OLD)):
        ids[label] = await db.create_upgrade_campaign(label, "", {}, {}, "admin")
        device = await db.add_upgrade_device(ids[label], core, "192.0.2.2", "core-01")
        event = await db.add_upgrade_event(ids[label], device, "info", "activating")
        await _stamp("upgrade_events", "timestamp", event, at)
    for label, at in (("link", INSIDE), ("link_old", TOO_OLD)):
        await db.insert_topology_change("removed", core, "core-01", "Gi0/9", label, "Gi0/1")
        row = next(r for r in await db.get_topology_changes(limit=10) if r["target_device_name"] == label)
        ids[label] = row["id"]
        await _stamp("topology_changes", "detected_at", row["id"], at)
    return ids


def _changes(client, ids) -> set[tuple[str, int]]:
    resp = client.get(f"/api/monitoring/alerts/{ids['root_alert']}/topology")
    assert resp.status_code == 200, resp.text
    return {(c["kind"], c["id"]) for c in resp.json()["changes"]}


def test_changes_of_each_kind_in_the_day_before_the_first_alert(admin):
    ids = admin.raw.portal.call(_changed_world)
    body = admin.get(f"/api/monitoring/alerts/{ids['root_alert']}/topology").json()
    assert _changes(admin, ids) == {
        ("config", ids["drift"]),
        ("config", ids["drift_edge"]),
        ("deployment", ids["deployment"]),
        ("upgrade", ids["campaign"]),
        ("topology", ids["link"]),
    }
    times = [c["at"] for c in body["changes"]]
    assert times == sorted(times, reverse=True)
    assert body["changes"][-1]["id"] == ids["drift_edge"]
    assert all(c["devices"] == ["core-01"] for c in body["changes"])
    assert (body["changes_total"], body["changes_hours"]) == (5, 24)


@pytest.mark.parametrize(
    ("feature", "kind"), [("config-drift", "config"), ("deployments", "deployment"), ("upgrades", "upgrade")]
)
def test_each_kind_needs_its_feature(admin, feature, kind):
    ids = admin.raw.portal.call(_changed_world)
    base = ["monitoring", "topology"]
    without = user_client(admin, "no-kinds", features=base, read_groups=[ids["a"]])
    assert {k for k, _ in _changes(without, ids)} == {"topology"}
    holder = user_client(admin, "one-kind", features=[*base, feature], read_groups=[ids["a"]])
    assert {k for k, _ in _changes(holder, ids)} == {"topology", kind}


def test_changes_of_devices_outside_the_callers_groups_are_left_out(admin):
    ids = admin.raw.portal.call(_changed_world)

    async def _outside() -> None:
        # A campaign and a deployment that also touch a device in group B, and
        # a link change naming it.
        device = await db.add_upgrade_device(ids["campaign"], ids["other"], "192.0.2.20", "other-01")
        assert device
        await _stamp("deployments", "host_ids", ids["deployment"], f"[{ids['core']}, {ids['other']}]")
        await _stamp("topology_changes", "target_device_name", ids["link"], "other-01")

    admin.raw.portal.call(_outside)
    features = ["monitoring", "topology", "config-drift", "deployments", "upgrades"]
    viewer = user_client(admin, "group-a-only", features=features, read_groups=[ids["a"]])
    assert {k for k, _ in _changes(viewer, ids)} == {"config"}
