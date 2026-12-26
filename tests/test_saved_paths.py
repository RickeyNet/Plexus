"""Saved and past paths (netcontrol/trace_compare.py,
netcontrol/routes/past_paths.py, netcontrol/routes/saved_paths.py,
routes/db/saved_paths.py).

* pure    - when two traces differ, the fingerprint, the hops side by side,
            the alert's sentence
* past    - a trace as of a date reads the route table, backup and collection
            kept from then, never today's, and says what is not kept
* saved   - the first run is the expected one, a change of verdict or hops
            alerts once and resolves, accepting, the schedule, an error run,
            runs as of a date, retention
* API     - permissions, object scope, 400 / 404 / 409

Invented names and documentation addresses only.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import netcontrol.routes.meraki_topology as topo
import netcontrol.routes.past_paths as past_paths
import netcontrol.routes.saved_paths as saved
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import trace_compare as tc

from mcp_helpers import admin_client, user_client

BASE = "/api/topology/saved-paths"
NOW = datetime.now(UTC).replace(microsecond=0)

CORE = """\
hostname core-sw1
!
interface Vlan10
 ip address 10.1.10.1 255.255.255.0
{acl}!
interface GigabitEthernet0/1
 ip address 10.0.1.1 255.255.255.252
!
ip route 10.20.0.0 255.255.255.0 10.0.1.2
!
ip access-list extended NO-WEB
 10 deny tcp any any eq 443
 20 permit ip any any
!
end
"""
SERVERS = """\
hostname srv-sw1
!
interface GigabitEthernet0/1
 ip address 10.0.1.2 255.255.255.252
!
interface Vlan20
 ip address 10.20.0.1 255.255.255.0
!
ip route 10.1.0.0 255.255.0.0 10.0.1.1
!
end
"""
OPEN, CLOSED = CORE.format(acl=""), CORE.format(acl=" ip access-group NO-WEB in\n")
FLOW = {"source": "10.1.10.20", "destination": "10.20.0.10", "protocol": "tcp", "port": 443}


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


# ── Pure ─────────────────────────────────────────────────────────────────────


def hop(label: str, *, out: str = "", items=(), **fields) -> dict:
    return {
        "node": label, "label": label, "site": "", "in": "", "out": out, "status": "ok",
        "items": [{"stage": "route", "status": "ok", "where": "Routes", "text": t} for t in items], **fields,
    }  # fmt: skip


def trace(*hops: dict, verdict: str = "allowed", paths=None, **fields) -> dict:
    request = {"verdict": verdict, "summary": "", "hops": list(hops)}
    if paths:
        request["paths"] = paths
    reply = {"verdict": "unknown", "summary": "", "hops": []}
    return {"applies": True, "verdict": verdict, "summary": "why", "request": request, "reply": reply, **fields}


def test_a_trace_differs_by_verdict_device_or_interface_only():
    base = trace(hop("a", out="e1"), hop("b"))
    assert not tc.differs(base, copy.deepcopy(base))
    assert not tc.differs(base, trace(hop("a", out="e1", items=["via 10.0.0.2"]), hop("b")))
    # A device deleted and added again has another id.
    assert not tc.differs(base, trace(hop("a", out="e1", node=77), hop("b")))
    assert tc.differs(base, trace(hop("a", out="e2"), hop("b")))
    assert tc.differs(base, trace(hop("a", out="e1"), hop("c"), hop("b")))
    assert tc.differs(base, trace(hop("a", out="e1"), hop("b"), verdict="blocked"))
    assert tc.differs(base, {**base, "applies": False})


def test_equal_cost_paths_count_as_a_set():
    one, two = [hop("a", out="e1"), hop("b")], [hop("a", out="e2"), hop("c")]
    first = trace(*one, paths=[{"label": "x", "verdict": "allowed", "hops": two}])
    other_shown = trace(*two, paths=[{"label": "y", "verdict": "allowed", "hops": one}])
    assert not tc.differs(first, other_shown)
    assert tc.differs(first, trace(*one))
    assert tc.change_text(first, trace(*one)) == "The other equal-cost paths of the request changed."


def test_fingerprint_sees_the_texts_but_not_a_looked_up_address():
    assert tc.fingerprint(trace(hop("a"))) != tc.fingerprint(trace(hop("a", items=["via 10.0.0.2"])))
    apps = [
        trace(hop("a", items=[f"to {ip}"]), destination_app={"name": "App", "address": ip})
        for ip in ("203.0.113.5", "203.0.113.9")
    ]
    assert tc.fingerprint(apps[0]) == tc.fingerprint(apps[1])
    # A name with rotating addresses: another set, order and canonical name each time.
    rotating = [
        trace(
            hop("a", items=[f"to {ips[0]}"]),
            destination_app={"name": "App", "address": ips[0]},
            lookup={"addresses": ips, "address": ips[0], "canonical_name": alias, "note": f"Nothing owns {ips[0]}."},
        )
        for ips, alias in (
            (["203.0.113.5", "203.0.113.9"], "edge-1.example.net"),
            (["203.0.113.9", "203.0.113.5"], "edge-1.example.net"),
            (["198.51.100.20", "198.51.100.21"], "edge-2.example.net"),
        )
    ]
    assert len({tc.fingerprint(result) for result in rotating}) == 1


def test_compare_lists_the_hops_side_by_side():
    before = trace(hop("a", items=["via b"]), hop("b"), hop("d"))
    after = trace(hop("a", items=["via c"]), hop("c"), hop("d"), verdict="blocked")
    found = tc.compare(before, after)
    assert (found["changed"], found["verdict_before"], found["verdict_after"]) == (True, "allowed", "blocked")
    request, reply = found["directions"]
    assert [(r["change"], (r["after"] or r["before"])["label"]) for r in request["rows"]] == [
        ("changed", "a"),
        ("removed", "b"),
        ("added", "c"),
        ("same", "d"),
    ]
    assert [(i["change"], i["text"]) for i in request["rows"][0]["items"]] == [("removed", "via b"), ("added", "via c")]
    assert request["hops_changed"] and not reply["hops_changed"] and reply["rows"] == []
    text = tc.change_text(before, after)
    assert text == "The verdict was Allowed and is now Blocked: why The request went a → b → d and now a → c → d."
    assert tc.change_text(before, before) == ""


def test_a_link_state_not_kept_is_no_difference():
    def link(state: str) -> dict:
        return trace(hop("a") | {"items": [{"stage": "link", "where": "Link to b", "status": "ok", "text": state}]})

    today, past_day = link("LAN link, up."), link(f"LAN link, {tc.LINK_STATE_NOT_KEPT}.")
    assert tc.compare(past_day, today)["directions"][0]["rows"][0]["change"] == "same"
    assert tc.compare(link("LAN link, degraded."), today)["directions"][0]["rows"][0]["change"] == "changed"


def test_as_of_must_be_a_past_time():
    assert past_paths.parse_as_of(None) is None and past_paths.parse_as_of(" ") is None
    assert past_paths.parse_as_of("2026-01-02T03:04:00+02:00") == datetime(2026, 1, 2, 1, 4, tzinfo=UTC)
    assert past_paths.parse_as_of("2026-01-02T03:04") == datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
    for bad in ("yesterday", "2999-01-01T00:00:00Z", "0001-01-01T00:00:00+14:00"):
        with pytest.raises(ValueError):
            past_paths.parse_as_of(bad)


# ── A small network ──────────────────────────────────────────────────────────


async def _exec(sql: str, params: tuple = ()) -> None:
    conn = await db.get_db()
    try:
        await conn.execute(sql, params)
        await conn.commit()
    finally:
        await conn.close()


async def backup(host_id: int, text: str, at: datetime) -> None:
    await _exec(
        "INSERT INTO config_backups (host_id, config_text, status, captured_at) VALUES (?, ?, 'success', ?)",
        (host_id, text, stamp(at)),
    )


@pytest.fixture
def network():
    """core-sw1 (users) linked to srv-sw1 (servers). core-sw1 let web traffic
    through until five days ago, when an access list was bound."""

    async def build() -> tuple[int, int]:
        topo._topology_changed()
        topo._HOST_FORWARDING.clear()
        past_paths._FORWARDING.clear()
        past_paths._SNAPSHOTS.clear()
        await _exec("INSERT INTO inventory_groups (name) VALUES ('campus')")
        conn = await db.get_db(read_only=True)
        try:
            group = int(
                (await (await conn.execute("SELECT id FROM inventory_groups WHERE name='campus'")).fetchone())[0]
            )
        finally:
            await conn.close()
        core = await db.add_host(group, "core-sw1", "192.0.2.1", "cisco_ios")
        servers = await db.add_host(group, "srv-sw1", "192.0.2.2", "cisco_ios")
        await _exec(
            "INSERT INTO topology_links (source_host_id, source_ip, source_interface, target_host_id, target_ip,"
            " target_device_name, target_interface, protocol) VALUES (?, '192.0.2.1', 'Gi0/1', ?, '192.0.2.2',"
            " 'srv-sw1', 'Gi0/1', 'cdp')",
            (core, servers),
        )
        await backup(core, OPEN, ago(days=10))
        await backup(core, CLOSED, ago(days=5))
        await backup(servers, SERVERS, ago(days=10))
        return core, servers

    return build


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """The notices of new and resolved alerts."""
    out: dict[str, list[dict]] = {"raised": [], "resolved": []}

    async def _raised(alert: dict) -> None:
        out["raised"].append(alert)

    async def _resolved(alert: dict) -> None:
        out["resolved"].append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _raised)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    return out


async def past(at: datetime, **flow) -> dict:
    found = await past_paths.past_tracer(at)
    return found.describe(found.make_tracer().trace(**{**FLOW, **flow}))


# ── As of a past date ────────────────────────────────────────────────────────


async def test_a_past_trace_reads_the_backups_of_then(network):
    await network()
    now = (await topo._path_tracer())().trace(**FLOW)
    assert now["verdict"] == "blocked"

    then = await past(ago(days=7))
    assert (then["verdict"], then["as_of"]) == ("allowed", ago(days=7).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert [h["label"] for h in then["request"]["hops"]] == ["core-sw1", "srv-sw1"]
    assert "No configuration backup" not in " ".join(then["notes"])
    assert any("those on the map today" in n for n in then["notes"])
    assert (await past(ago(days=4)))["verdict"] == "blocked"


async def test_a_past_trace_never_uses_what_was_stored_later(network):
    await network()
    then = await past(ago(days=20))
    assert then["verdict"] == "unknown"
    # The end is still placed, by today's networks.
    assert then["source"]["label"] == "core-sw1"
    assert "No configuration backup from that time is kept for core-sw1." in then["notes"]
    assert "No route table from that time is kept for core-sw1." in then["notes"]


async def test_a_past_trace_reads_the_route_table_of_then(network):
    core, _servers = await network()
    table = "Gateway of last resort is not set\n\n{}C        10.1.10.0/24 is directly connected, Vlan10\n"
    table += "C        10.0.1.0/30 is directly connected, GigabitEthernet0/1\n"
    route = "S        10.20.0.0/24 [1/0] via 10.0.1.2\n"
    for text, at in ((table.format(route), ago(days=9)), (table.format(""), ago(days=8))):
        await _exec(
            "INSERT INTO route_snapshots (host_id, routes_text, routes_hash, captured_at) VALUES (?, ?, ?, ?)",
            (core, text, str(at), stamp(at)),
        )
    assert (await past(ago(days=8, hours=12)))["verdict"] == "allowed"
    assert (await past(ago(days=7)))["verdict"] == "unreachable"


async def test_an_interface_down_today_does_not_stop_a_past_trace(network):
    core, _servers = await network()
    await _exec(
        "INSERT INTO interface_inventory (host_id, if_index, name, admin_state) VALUES (?, 1, 'GigabitEthernet0/1', 'down')",
        (core,),
    )
    assert (await past(ago(days=7)))["verdict"] == "allowed"


def _snapshot(status: str, sites: list[dict]) -> dict:
    edge = {"id": "e1", "a": "n1", "b": "n2", "kind": "vpn", "status": status}
    return {
        "provider": "meraki",
        "org": {"id": "1", "name": "Example org"},
        "sites": sites,
        "nodes": [],
        "edges": [edge],
    }


async def test_a_source_is_read_from_its_collection_of_then_or_not_at_all():
    today = {"snapshot": _snapshot("unreachable", [])}
    org = await db.create_meraki_org("Example org")
    org_ref = int(org["id"]) if isinstance(org, dict) else int(org)
    await db.create_meraki_snapshot(org_ref, _snapshot("reachable", [{"id": "s1", "name": "Then"}]))
    await _exec("UPDATE meraki_topology_snapshots SET created_at = ?", (ago(days=3),))
    past_paths._SNAPSHOTS.clear()

    kept, _ = await past_paths._sources(
        [(org_ref, today), (-1, {"snapshot": {"provider": "aws", "org": {"name": "AWS"}}})], ago(days=2)
    )
    assert kept[org_ref]["sites"][0]["name"] == "Then"
    assert kept[-1]["not_kept"].startswith("AWS: no collection from that time is kept")
    links = [{"id": f"meraki:{org_ref}:e1", "status": "unreachable"}, {"id": "e5", "status": "failed"}]
    assert [e["status"] for e in past_paths._links(links, kept)] == ["reachable", past_paths.LINK_STATE_NOT_KEPT]

    older, _ = await past_paths._sources([(org_ref, today)], ago(days=4))
    assert older[org_ref]["nodes"] == [] and "Example org" in older[org_ref]["not_kept"]


async def test_retention_keeps_the_rows_in_force_when_the_kept_period_starts(network):
    core, _servers = await network()
    for at in (ago(days=50), ago(days=40), ago(days=10)):
        await _exec("INSERT INTO route_snapshots (host_id, captured_at) VALUES (?, ?)", (core, stamp(at)))
        await backup(core, OPEN, at)
    assert await db.delete_old_route_snapshots(30) == 1
    # The backups of the network fixture come first; the 40 days old one is in force 30 days ago.
    assert await db.delete_old_config_backups(30) == 1
    cut = stamp(ago(days=20))
    assert core in await db.get_route_snapshot_ids_as_of([core], cut)
    assert core in await db.get_config_backup_ids_as_of([core], cut)


# ── Saved paths ──────────────────────────────────────────────────────────────


async def make(name: str = "Users to web", **fields) -> int:
    defaults = {"source_node": "", "destination_node": "", "destination_app": "", "source_user": ""}
    settings = {"name": name, "scheduled": True, "interval_seconds": 300, "alert_on_change": True}
    return await db.create_saved_path({**FLOW, **defaults, **settings, **fields}, created_by="admin")


async def alerts(**fields) -> list[dict]:
    rows = await db.get_monitoring_alerts(**fields)
    return [r for r in rows if r["subject_kind"] == "saved_path"]


async def test_a_changed_path_alerts_once_and_resolves_when_it_is_back(network, sent):
    core, _servers = await network()
    path_id = await make()
    assert await saved.run_due_saved_paths(NOW) == 1
    first = await db.get_saved_path(path_id)
    assert (first["status"], first["verdict"]) == ("expected", "blocked")
    assert first["expected_run_id"] == first["last_run_id"]
    # Not due yet; then the same result again counts on the same run.
    assert await saved.run_due_saved_paths(NOW + timedelta(seconds=60)) == 0
    assert await saved.run_due_saved_paths(NOW + timedelta(seconds=300)) == 1
    (run,) = await db.list_saved_path_runs(path_id, 10)
    assert run["run_count"] == 2 and not run["changed"]
    assert sent["raised"] == []

    await backup(core, OPEN, NOW)
    for n in (2, 3):  # the second changed run raises nothing more
        assert await saved.run_due_saved_paths(NOW + timedelta(seconds=300 * n)) == 1
    changed = await db.get_saved_path(path_id)
    assert (changed["status"], changed["verdict"], changed["alerted"]) == ("changed", "allowed", True)
    assert changed["expected_run_id"] != changed["last_run_id"]
    (alert,) = sent["raised"]
    assert alert["severity"] == "warning" and alert["subject_ref"] == str(path_id)
    assert "The verdict was Blocked and is now Allowed" in alert["message"]
    assert "10.1.10.20 to 10.20.0.10, tcp/443" in alert["message"]

    await backup(core, CLOSED, NOW)
    await saved.run_due_saved_paths(NOW + timedelta(seconds=1200))
    back = await db.get_saved_path(path_id)
    assert (back["status"], back["alerted"]) == ("expected", False)
    assert len(sent["resolved"]) == 1


async def test_a_path_that_stops_working_is_critical(network, sent):
    core, _servers = await network()
    await backup(core, OPEN, NOW)
    await make()
    await saved.run_due_saved_paths(NOW)
    await backup(core, CLOSED, NOW)
    await saved.run_due_saved_paths(NOW + timedelta(seconds=300))
    assert [a["severity"] for a in sent["raised"]] == ["critical"]


async def test_a_change_of_the_hops_alone_alerts(network, sent):
    core, _servers = await network()
    await backup(core, OPEN, NOW)
    path_id = await make()
    await saved.run_due_saved_paths(NOW)
    await backup(core, OPEN.replace("GigabitEthernet0/1", "GigabitEthernet0/9"), NOW)
    await saved.run_due_saved_paths(NOW + timedelta(seconds=300))
    path = await db.get_saved_path(path_id)
    assert (path["verdict"], path["status"]) == ("allowed", "changed")
    assert "GigabitEthernet0/9" in sent["raised"][0]["message"]


async def test_no_alert_without_the_choice_or_under_a_suppression(network, sent, monkeypatch):
    core, _servers = await network()
    quiet = await make("Quiet", alert_on_change=False)
    by_hand = await make("By hand", scheduled=False)
    held = await make("Held")
    suppressed = True

    async def _suppressed(_host, _metric):
        return suppressed

    monkeypatch.setattr(saved, "alert_suppressed", _suppressed)
    await saved.run_due_saved_paths(NOW)
    await backup(core, OPEN, NOW)
    await saved.run_due_saved_paths(NOW + timedelta(seconds=300))
    assert (await db.get_saved_path(quiet))["status"] == "changed"
    assert (await db.get_saved_path(by_hand))["last_run_at"] is None
    assert sent["raised"] == []
    # Once the suppression ends the standing change is raised.
    suppressed = False
    await saved.run_due_saved_paths(NOW + timedelta(seconds=600))
    assert [a["subject_ref"] for a in sent["raised"]] == [str(held)]


async def test_an_error_run_keeps_the_runs_and_the_others_go_on(network):
    await network()
    bad = await make("A bad one", source="nowhere.example.com")
    good = await make("B good one")
    assert await saved.run_due_saved_paths(NOW) == 2
    row = await db.get_saved_path(bad)
    assert row["status"] == "error" and "nowhere.example.com" in row["last_error"] and row["last_run_id"] is None
    assert (await db.get_saved_path(good))["status"] == "expected"


async def test_a_map_that_cannot_be_read_is_said_on_the_path(network, monkeypatch):
    await network()
    path_id = await make()

    async def _broken():
        raise RuntimeError("secret detail")

    monkeypatch.setattr(saved, "_path_tracer", _broken)
    await saved.run_due_saved_paths(NOW)
    row = await db.get_saved_path(path_id)
    assert row["status"] == "error" and "secret" not in row["last_error"]


async def test_a_claimed_path_is_not_run_twice():
    await make()
    assert len(await db.claim_due_saved_paths(NOW, 900, 5)) == 1
    assert await db.claim_due_saved_paths(NOW, 900, 5) == []
    assert len(await db.claim_due_saved_paths(NOW + timedelta(seconds=901), 900, 5)) == 1


async def test_retention_keeps_the_expected_and_newest_runs():
    path_id = await make()

    def run(n: int) -> dict:
        return {"verdict": "allowed", "summary": "", "fingerprint": str(n), "result": trace(hop(f"d{n}"))}

    for n in range(4):
        await db.record_saved_path_run(path_id, started_at=ago(days=90 - n), run=run(n), differs=tc.differs)
    await db.record_past_saved_path_run(path_id, started_at=ago(days=80), as_of=ago(days=100), run=run(9))
    assert await db.purge_saved_path_runs(30) == 3
    path = await db.get_saved_path(path_id)
    kept = {r["id"] for r in await db.list_saved_path_runs(path_id, 10)}
    assert kept == {path["expected_run_id"], path["last_run_id"]} and len(kept) == 2


# ── API ──────────────────────────────────────────────────────────────────────


def test_api_saves_runs_compares_and_accepts(monkeypatch, request, network):
    admin = admin_client(monkeypatch, request)
    # The scheduler of the running app stays out of the way.
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    core, _servers = admin.raw.portal.call(network)
    body = {**FLOW, "name": " Users  to web "}
    made = admin.post(BASE, json=body)
    assert made.status_code == 201, made.text
    path = made.json()
    assert (path["name"], path["status"], path["verdict"], path["scheduled"]) == (
        "Users to web",
        "expected",
        "blocked",
        True,
    )
    url = f"{BASE}/{path['id']}"

    then = admin.post(f"{url}/run", json={"as_of": ago(days=7).isoformat()}).json()
    assert then["saved_path"]["last_run_id"] == path["last_run_id"], "a past run leaves the state alone"
    runs = admin.get(f"{url}/runs").json()["runs"]
    assert [(r["verdict"], r["as_of"] is not None) for r in runs] == [("allowed", True), ("blocked", False)]
    assert "result" not in runs[0]
    assert admin.get(f"{url}/runs/{then['run_id']}").json()["result"]["verdict"] == "allowed"
    found = admin.get(f"{url}/compare?before={then['run_id']}&after={path['last_run_id']}").json()
    assert found["comparison"]["verdict_before"] == "allowed" and found["comparison"]["verdict_after"] == "blocked"
    assert "result" not in found["before"]

    admin.raw.portal.call(backup, core, OPEN, NOW)
    again = admin.post(f"{url}/run").json()["saved_path"]
    assert (again["status"], again["verdict"]) == ("changed", "allowed")
    listed = admin.get(f"/api/monitoring/alerts?subject_kind=saved_path&subject_ref={path['id']}").json()
    assert [a["acknowledged"] for a in listed] == [0]
    assert admin.get("/api/monitoring/alerts?source=saved_path").json()[0]["id"] == listed[0]["id"]
    detail = admin.get(f"/api/monitoring/alerts/{listed[0]['id']}").json()
    assert detail["guidance"]["title"] == "A saved path changed"
    accepted = admin.post(f"{url}/accept").json()
    assert accepted["status"] == "expected" and accepted["expected_run_id"] == accepted["last_run_id"]
    assert admin.get(f"/api/monitoring/alerts/{listed[0]['id']}").json()["alert"]["state"] == "resolved"

    settings = {"name": "Web", "scheduled": False, "interval_seconds": 600, "alert_on_change": False}
    changed = admin.put(url, json={**settings, "source": "10.9.9.9"}).json()
    assert (changed["name"], changed["interval_seconds"], changed["source"]) == ("Web", 600, "10.1.10.20")
    assert [p["id"] for p in admin.get(BASE).json()["saved_paths"]] == [path["id"]]
    assert admin.delete(url).status_code == 200
    assert admin.get(f"{url}/runs").status_code == 404


def test_api_lists_the_saved_paths_crossing_a_device(monkeypatch, request, network):
    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    core, _servers = admin.raw.portal.call(network)
    path = admin.post(BASE, json={**FLOW, "name": "Users to web"}).json()

    (found,) = admin.get(f"{BASE}?host_id={core}").json()["saved_paths"]
    assert (found["id"], found["verdict"]) == (path["id"], "blocked")
    assert admin.get(f"{BASE}?host_id=999999").json()["saved_paths"] == []
    assert admin.get(f"{BASE}?host_id=0").status_code == 422


def test_api_refuses_bad_requests(monkeypatch, request, network):
    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    admin.raw.portal.call(network)
    path = admin.post(BASE, json={**FLOW, "name": "One"}).json()
    other = admin.post(BASE, json={**FLOW, "name": "Two"}).json()
    url = f"{BASE}/{path['id']}"
    assert admin.post(BASE, json={**FLOW, "name": "one"}).status_code == 409
    assert admin.post(BASE, json={**FLOW, "name": "x", "source": "nowhere"}).status_code == 400
    assert admin.post(BASE, json={**FLOW, "name": "x", "destination": ""}).status_code == 400
    assert admin.post(BASE, json={**FLOW, "name": "x", "destination_app": "example.com"}).status_code == 400
    assert admin.post(BASE, json={**FLOW, "name": "x", "interval_seconds": 5}).status_code == 422
    assert admin.post(BASE, json={**FLOW, "name": "  "}).status_code == 422
    assert admin.post(f"{url}/run", json={"as_of": "2999-01-01T00:00:00Z"}).status_code == 400
    # A run of another path is not found under this one.
    assert admin.get(f"{url}/runs/{other['last_run_id']}").status_code == 404
    both = f"before={path['last_run_id']}&after={other['last_run_id']}"
    assert admin.get(f"{url}/compare?{both}").status_code == 404
    query = "source=10.1.10.20&destination=10.20.0.10&protocol=tcp&port=443"
    then = admin.get(f"/api/topology/path?{query}&as_of={ago(days=7).strftime('%Y-%m-%dT%H:%M:%SZ')}").json()
    assert then["verdict"] == "allowed" and then["as_of"]
    assert all("interfaces" not in h for h in then["request"]["hops"]) and "access" not in then["source"]
    assert admin.get(f"/api/topology/path?{query}&as_of=soon").status_code == 400


def test_api_permissions_and_object_scope(monkeypatch, request, network):
    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    core, _servers = admin.raw.portal.call(network)
    path = admin.post(BASE, json={**FLOW, "name": "One"}).json()
    url, run = f"{BASE}/{path['id']}", path["last_run_id"]
    settings = {"name": "Taken over", "scheduled": False, "interval_seconds": 600, "alert_on_change": False}

    reader = user_client(admin, "map-reader", features=["topology"])
    assert reader.get(BASE).json()["available"] is True and reader.get(f"{url}/runs/{run}").status_code == 200
    none = user_client(admin, "no-map", features=["monitoring"])
    assert none.get(BASE).status_code == 403
    group = admin.raw.portal.call(db.get_host, core)["group_id"]
    limited = user_client(admin, "one-group", features=["topology", "topology.write"], write_groups=[group])
    assert limited.get(BASE).json() == {"saved_paths": [], "available": False}
    assert limited.post(BASE, json={**FLOW, "name": "Mine"}).status_code == 403
    for read in (f"{url}/runs", f"{url}/runs/{run}", f"{url}/compare?before={run}&after={run}"):
        assert limited.get(read).status_code == 404
    for user, code in ((reader, 403), (limited, 404)):
        assert user.put(url, json=settings).status_code == code
        assert user.post(f"{url}/run").status_code == code
        assert user.post(f"{url}/accept").status_code == code
        assert user.delete(url).status_code == code
    assert admin.get(BASE).json()["saved_paths"] == [path]
