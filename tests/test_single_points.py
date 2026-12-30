"""Tests for the single points of failure (``netcontrol.single_points``, the
background run ``netcontrol.routes.single_points`` and
``/api/topology/failure/single-points``): a redundant network and one that
is not, a saved path that is cut, survives or cannot be decided, a run that
is cancelled, one that meets its time limit, one whose server stopped, two
users and one run, and a map of 1,000 devices within a stated time. Every
network here is invented; the small ones are those of
``tests/test_path_trace_failure.py``.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import failure_impact, single_points
from netcontrol.integrations.meraki.forwarding import new_block
from netcontrol.integrations.pathtrace import failure
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.routes import meraki_topology, single_points as runs

from mcp_helpers import admin_client, user_client
from test_path_trace_failure import (
    BRANCH,
    PATH,
    R1_FLOATING,
    R1_ONE_ROUTE,
    SQUARE_CONFIGS,
    WHEN,
    G,
    _edge,
    _map,
    _member,
    _node,
    _service,
    _square,
)

API = "/api/topology/failure/single-points"
BRANCH_LINK = f"R4 {G}3 to Branch 01 {G}0"
R1_R2 = f"R1 {G}1 to R2 {G}0"
# The saved path of the square, with the device each end is on.
FLOW = {**PATH, "source_node": "1", "destination_node": "4"}
# The time the check of the 1,000 device map below must end in, in seconds.
LARGE_MAP_SECONDS = 60.0


async def _go_on(done: int, total: int, phase: str) -> bool:
    return True


def _survey(sources: dict, paths: list[dict] = (), services: list[dict] = (), circuits: list[dict] = (), **more):
    more.setdefault("beat", _go_on)
    return asyncio.run(runs.survey(sources, list(paths), list(services), list(circuits), **more))


def _services() -> list[dict]:
    """One service on the branch alone, one on the two transit routers as backups of each other."""
    return [
        _service(1, "Branch app", [_member(BRANCH, "Branch 01")], uptime_target_pct=99.9),
        _service(2, "Core", [_member(2, "R2", "core"), _member(3, "R3", "core")]),
    ]


def _labels(rows: list[dict]) -> list[str]:
    return [row["label"] for row in rows]


def _row(body: dict, label: str) -> tuple[str, dict]:
    """``(the list a candidate is in, its row)``; redundant ones have no row."""
    for key in ("single_points", "undecided", "not_checked"):
        for row in body[key]:
            if row["label"] == label:
                return key, row
    return single_points.REDUNDANT, {}


@pytest.fixture
def configs(monkeypatch) -> dict[int, str]:
    """The configuration backups the simulation is given when it asks for a
    host's: those of R2, R3 and R4; a test adds R1's."""
    held = dict(SQUARE_CONFIGS)

    async def _backups(hosts: list[int]) -> dict[int, dict]:
        return {host: {"config_text": held[host], "captured_at": WHEN} for host in hosts if host in held}

    async def _states(hosts: list[int], kinds: tuple[str, ...]) -> dict[int, dict]:
        return {}

    monkeypatch.setattr(db, "get_latest_config_texts_for_hosts", _backups)
    monkeypatch.setattr(db, "get_latest_routing_state_for_hosts", _states)
    return held


# ── What is failed, and what each takes away ─────────────────────────────────


def test_every_device_and_every_link_that_is_up_is_failed_once():
    graph = _map()["graph"]
    graph["edges"].append({**_edge("old", 1, f"{G}9", 4, f"{G}9"), "status": "failed"})
    found, untied = single_points.candidates(graph)
    assert untied == []
    assert [c.key for c in found if c.kind == single_points.DEVICE] == [1, 2, 3, 4, BRANCH]
    assert [c.key for c in found if c.kind == single_points.LINK] == ["r1-r2", "r1-r3", "r2-r4", "r3-r4", "r4-b1"]
    assert next(c.label for c in found if c.key == "r4-b1") == BRANCH_LINK


def test_a_circuit_is_one_candidate_and_one_tied_to_nothing_is_left_out_by_name():
    graph = _map()["graph"]
    tied = {"id": 3, "cid": "CKT-1001", "terminations": [{"host_id": 4, "interface_name": f"{G}3"}]}
    loose = {"id": 4, "cid": "CKT-1002", "terminations": [{"host_id": None, "interface_name": ""}]}
    found, untied = single_points.candidates(graph, [tied, loose])
    assert untied == ["CKT-1002"]
    circuit = found[-1]
    assert (circuit.kind, circuit.key, circuit.label) == (single_points.CIRCUIT, 3, "CKT-1001")
    plan = single_points.Survey(graph)
    reached = plan.reach(plan.removal(circuit))
    assert reached.failed == set() and reached.cut_off == {BRANCH: 4}


def test_what_is_cut_off_is_what_the_impact_of_that_failure_lists():
    """The check works the cut-off devices out without a tracer; the report
    of one failure builds one. Both must say the same of every candidate."""
    sources = _map()
    plan = single_points.Survey(sources["graph"])
    for candidate in single_points.candidates(sources["graph"])[0]:
        tracer = failure.FailureTracer(sources, list(candidate.failures), failure.Collected())
        whole = failure_impact.reach(sources["graph"], tracer)
        mine = plan.reach(plan.removal(candidate))
        assert (mine.failed, mine.cut_off) == (whole.failed, whole.cut_off), candidate.label


# ── A redundant network and one that is not ──────────────────────────────────
#
#     R1 --- R2 --- R4          the ring: every device and link has another way round
#      \---- R3 ----/ \
#                      Branch 01   hangs off R4 by one link


def test_a_redundant_network_has_no_single_point():
    body, ended = _survey(_square(back_through=3), services=_services()[1:])
    assert ended == runs.DONE
    assert body["counts"] == {
        "candidates": 8,
        "single_point": 0,
        "undecided": 0,
        "not_checked": 0,
        "redundant": 8,
    }
    assert body["single_points"] == [] and body["undecided"] == [] and body["not_checked"] == []
    assert body["left_out"] == [] and body["progress"] == {"done": 8, "total": 8}


def test_a_network_that_is_not_redundant_lists_its_single_points_worst_first():
    body, ended = _survey(_map(), services=_services())
    assert ended == runs.DONE
    assert body["counts"] == {
        "candidates": 10,
        "single_point": 3,
        "undecided": 0,
        "not_checked": 0,
        "redundant": 7,
    }
    # R4 and its link to the branch each take the service and the branch; the branch itself only the service.
    assert _labels(body["single_points"]) == ["R4", BRANCH_LINK, "Branch 01"]
    worst = body["single_points"][0]
    assert (worst["kind"], worst["id"], worst["pick"]) == ("device", 4, {"device": 4})
    assert worst["status"] == single_points.SINGLE_POINT and worst["checked_in_full"] is True
    assert worst["devices"] == {"cut_off": 1, "labels": ["Branch 01"]}
    assert (worst["services"]["down"], worst["services"]["sla_at_risk"]) == (1, 1)
    assert [(s["name"], s["before"], s["after"]) for s in worst["services"]["rows"]] == [("Branch app", "up", "down")]
    assert worst["summary"] == "Its loss alone would take down or cut off: 1 service, 1 device."
    link = body["single_points"][1]
    assert link["pick"] == {"link": "r4-b1"} and link["devices"]["cut_off"] == 1
    assert body["single_points"][2]["devices"]["cut_off"] == 0
    # A transit router whose service has a backup on the other one is no single point.
    assert _row(body, "R2")[0] == single_points.REDUNDANT
    assert body["by_kind"]["link"]["single_point"] == 1 and body["by_kind"]["device"]["single_point"] == 2
    assert body["notes"][0] == single_points.RANKED


def test_service_with_its_only_member_already_down_cannot_prove_a_backup():
    service = _services()[0]
    service["status"] = service["members"][0]["state"] = "down"
    body, ended = _survey(_map(), services=[service])
    assert ended == runs.DONE
    found = {v["label"]: v["status"] for v in body["verdicts"]}
    assert found["Branch 01"] == single_points.UNDECIDED
    assert found["R2"] == single_points.REDUNDANT  # unrelated service outage
    assert found[BRANCH_LINK] == single_points.SINGLE_POINT  # still cuts off the branch


# ── Saved paths ──────────────────────────────────────────────────────────────


def test_a_link_whose_loss_cuts_a_saved_path_is_a_single_point(configs):
    configs[1] = R1_ONE_ROUTE  # R1 has one route to LAN B, over R2
    body, ended = _survey(_square(back_through=3), paths=[FLOW])
    assert ended == runs.DONE
    listed, row = _row(body, R1_R2)
    assert listed == "single_points"
    assert row["saved_paths"]["cut"] == 1 and row["saved_paths"]["not_checked"] == 0
    assert [(p["id"], p["before"], p["after"]) for p in row["saved_paths"]["rows"]] == [(11, "allowed", "lost")]
    assert body["saved_paths"] == {"total": 1, "checked": 1, "not_checked": [], "untraced": 0}
    assert sum(body["counts"][s] for s in ("single_point", "undecided", "not_checked", "redundant")) == 8


def test_a_link_with_a_backup_route_for_the_saved_path_is_redundant(configs):
    configs[1] = R1_FLOATING  # a second route over R3, in the configuration only
    body, _ended = _survey(_square(back_through=3), paths=[FLOW])
    assert _row(body, R1_R2)[0] == single_points.REDUNDANT


@pytest.mark.parametrize("untraced", [False, True])
def test_a_trace_that_stops_before_its_dependencies_cannot_establish_a_backup(monkeypatch, untraced):
    def stopped(*args, **kwargs):
        if untraced:
            raise ValueError("No network for the source.")
        return {"verdict": "unknown", "request": {"hops": []}, "reply": {"hops": []}}

    monkeypatch.setattr(Tracer, "trace", stopped)
    body, ended = _survey(_map(), paths=[FLOW])
    assert ended == runs.DONE
    assert body["saved_paths"]["untraced"] == int(untraced)
    found = {v["label"]: v["status"] for v in body["verdicts"]}
    assert found[R1_R2] == single_points.UNDECIDED
    assert found[BRANCH_LINK] == single_points.SINGLE_POINT


def test_a_saved_path_that_cannot_be_decided_is_counted_apart_never_as_redundant(configs):
    # R1's configuration was never backed up: whether it has another route is not known.
    body, ended = _survey(_square(back_through=3), paths=[FLOW])
    assert ended == runs.DONE
    listed, row = _row(body, R1_R2)
    assert listed == "undecided" and row["status"] == single_points.UNDECIDED
    assert row["saved_paths"]["unknown"] == 1 and row["saved_paths"]["cut"] == 0
    assert body["counts"]["undecided"] >= 1
    assert body["counts"]["redundant"] == 8 - sum(
        body["counts"][s] for s in ("single_point", "undecided", "not_checked")
    )


def test_a_saved_path_the_simulation_does_not_take_is_said_to_be_left_out():
    body, _ended = _survey(_square(back_through=3), paths=[{**FLOW, "destination_app": "example.com"}])
    assert body["saved_paths"]["checked"] == 0
    assert [(p["id"], p["checked"]) for p in body["saved_paths"]["not_checked"]] == [(11, False)]
    assert any("1 saved path(s) were not checked" in line for line in body["left_out"])


def test_only_the_saved_paths_a_failure_could_change_are_simulated():
    sources = _map()
    tracer = Tracer(sources["graph"], {}, {}, sources["host_forwarding"], [], placements={})
    index = single_points.PathIndex(sources, tracer.ip_owner)
    index.add(11, FLOW, tracer.trace(FLOW["source"], FLOW["destination"], source_node=1, destination_node=4))
    plan = single_points.Survey(sources["graph"])
    found = {c.label: c for c in single_points.candidates(sources["graph"])[0]}
    for label in ("R1", "R2", "R3", "R4", R1_R2, BRANCH_LINK, "Branch 01"):
        # On the path, or a link or a neighbor of a device on it.
        assert index.paths_for(found[label], plan.removal(found[label])) == {11}, label
    # Nothing the path rests on: two more devices behind the branch, and their link.
    sources["graph"]["nodes"] += [_node(6, "Far 1", "203.0.113.33"), _node(7, "Far 2", "203.0.113.34")]
    sources["graph"]["edges"] += [_edge("b1-f1", BRANCH, f"{G}1", 6, f"{G}0"), _edge("f1-f2", 6, f"{G}1", 7, f"{G}0")]
    plan = single_points.Survey(sources["graph"])
    found = {c.label: c for c in single_points.candidates(sources["graph"])[0]}
    for label in ("Far 2", f"Far 1 {G}1 to Far 2 {G}0"):
        assert index.paths_for(found[label], plan.removal(found[label])) == set(), label


# ── Cancelling, the time limit ───────────────────────────────────────────────


def test_a_cancelled_run_keeps_what_it_finished_and_counts_the_rest_as_not_checked(monkeypatch):
    monkeypatch.setattr(runs, "STEP", 2)
    asked: list[tuple[int, int, str]] = []

    async def _stop_at_the_fourth(done: int, total: int, phase: str) -> bool:
        asked.append((done, total, phase))
        return len(asked) < 4

    body, ended = _survey(_map(), services=_services(), beat=_stop_at_the_fourth)
    assert ended == runs.CANCELLED
    # Reading the map, then two steps of two devices; the third step was refused.
    assert [(done, phase) for done, _total, phase in asked] == [
        (0, runs.READING),
        (0, runs.WEIGHING),
        (2, runs.WEIGHING),
        (4, runs.WEIGHING),
    ]
    assert body["progress"] == {"done": 4, "total": 10}
    assert body["counts"] == {
        "candidates": 10,
        "single_point": 1,
        "undecided": 0,
        "not_checked": 6,
        "redundant": 3,
    }
    assert _labels(body["single_points"]) == ["R4"]
    # The branch and its link were not reached: they are not checked, not redundant.
    assert {"Branch 01", BRANCH_LINK} <= set(_labels(body["not_checked"]))
    assert any("cancelled" in line for line in body["left_out"])


def test_a_run_that_meets_its_time_limit_is_incomplete_and_calls_nothing_redundant():
    body, ended = _survey(_map(), services=_services(), seconds=-1.0)
    assert ended == runs.INCOMPLETE
    assert body["counts"]["not_checked"] == 10 and body["counts"]["redundant"] == 0
    assert any("time limit" in line for line in body["left_out"])


# ── A map of 1,000 devices ───────────────────────────────────────────────────


def _large_map() -> tuple[dict, list[str], list[str]]:
    """The square, a ring of 40 switches joined to R2 and R4, and 956 access
    devices: every tenth on one ring switch, the others on two. Returns the
    sources, the labels of the uplinks of the devices on one switch and
    those of one device on two."""
    sources = _square(back_through=3)
    # Lists of its own: the square's are shared by every test of that file.
    nodes, edges = list(sources["graph"]["nodes"]), list(sources["graph"]["edges"])
    sources["graph"] = {"nodes": nodes, "edges": edges}
    ring = list(range(5, 45))
    for at in ring:
        nodes.append(_node(at, f"Ring {at}", ""))
    for place, at in enumerate(ring):
        other = ring[(place + 1) % len(ring)]
        edges.append(_edge(f"ring-{at}", at, "Te1/1", other, "Te1/2"))
    edges += [_edge("r4-ring", 4, "Te9/1", ring[0], "Te1/3"), _edge("r2-ring", 2, "Te9/1", ring[20], "Te1/3")]
    single: list[str] = []
    double: list[str] = []
    for at in range(45, 1001):
        nodes.append(_node(at, f"Access {at}", ""))
        first, second = ring[at % 40], ring[(at + 7) % 40]
        edges.append(_edge(f"up-{at}-a", at, "Gi1/1", first, f"Gi2/{at}"))
        if at % 10 == 0:
            single.append(f"Access {at} Gi1/1 to Ring {first} Gi2/{at}")
            continue
        edges.append(_edge(f"up-{at}-b", at, "Gi1/2", second, f"Gi3/{at}"))
        if not double:
            double += [f"Access {at} Gi1/1 to Ring {first} Gi2/{at}", f"Access {at} Gi1/2 to Ring {second} Gi3/{at}"]
    for at in range(5, 1001):
        sources["host_forwarding"][at] = new_block()
    return sources, single, double


def test_a_map_of_1000_devices_is_checked_within_the_stated_time(configs):
    configs[1] = R1_FLOATING
    sources, single, double = _large_map()
    assert len(sources["graph"]["nodes"]) == 1000
    started = time.monotonic()
    body, ended = _survey(sources, paths=[FLOW])
    elapsed = time.monotonic() - started
    assert ended == runs.DONE
    assert elapsed < LARGE_MAP_SECONDS, f"took {elapsed:.1f} s"
    counts = body["counts"]
    assert counts["candidates"] == 1000 + len(sources["graph"]["edges"])
    assert counts["not_checked"] == 0
    assert sum(counts[s] for s in ("single_point", "undecided", "redundant")) == counts["candidates"]
    listed = {row["label"]: row for row in body["single_points"]}
    # The one uplink of a device with no other is a single point for it; an uplink of two is not.
    assert len(single) == 96 and set(single) <= set(listed)
    assert all(listed[label]["devices"]["cut_off"] == 1 for label in single)
    assert not set(double) & set(listed)
    # A ring switch cuts off the devices that hang off it alone, and ranks above one of their links.
    switches = [row for row in body["single_points"] if row["label"] in ("Ring 5", "Ring 15", "Ring 25", "Ring 35")]
    assert len(switches) == 4 and all(row["devices"]["cut_off"] == 24 for row in switches)
    assert _labels(body["single_points"]).index(switches[0]["label"]) < _labels(body["single_points"]).index(single[0])


# ── The run as the API serves it ─────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


@pytest.fixture
def held(admin, monkeypatch) -> list:
    """The map of the branch tests as what the check reads, and the runs the
    API started, held back: a test runs one with ``asyncio.run`` when it
    wants it to happen."""

    async def _fake_sources(scope=None) -> dict:
        return _map()

    started: list = []
    monkeypatch.setattr(meraki_topology, "_trace_sources", _fake_sources)
    monkeypatch.setattr(runs, "_launch", started.append)
    yield started
    for run in started:
        run.close()


def test_api_runs_the_check_in_the_background_and_shows_its_list(admin, held):
    assert admin.get(API).json() == {
        "available": True,
        "running": None,
        "last": None,
        "report": None,
        "time_limit_seconds": runs.RUN_SECONDS,
        "schedule": {"enabled": False, "interval_hours": 24},
    }
    first = admin.post(API)
    assert first.status_code == 202, first.text
    run = first.json()["run"]
    assert run["status"] == "running" and run["started_by"] == "admin" and run["cancel_requested"] is False
    # One run at a time, whoever asks.
    second = admin.post(API)
    assert second.status_code == 409, second.text
    assert "A check started by admin is running" in second.json()["error"]["message"]
    assert len(held) == 1
    now = admin.get(API).json()
    assert now["running"]["id"] == run["id"] and now["report"] is None

    asyncio.run(held.pop())
    after = admin.get(API).json()
    assert after["running"] is None and after["last"]["status"] == "done"
    report = after["report"]
    assert (report["id"], report["status"], report["started_by"]) == (run["id"], "done", "admin")
    assert (report["done"], report["total"]) == (10, 10)
    assert report["counts"]["candidates"] == 10 and report["counts"]["single_point"] == 2
    assert _labels(report["single_points"]) == ["R4", BRANCH_LINK]
    assert report["single_points"][0]["pick"] == {"device": 4}
    # It ended, so another may start.
    assert admin.post(API).status_code == 202


def test_api_cancel_is_for_who_started_the_run_or_an_administrator(admin, held):
    writer = user_client(admin, "sp-writer", features=["topology", "topology.write"])
    other = user_client(admin, "sp-other", features=["topology", "topology.write"])
    assert admin.post(f"{API}/cancel").status_code == 409
    started = writer.post(API)
    assert started.status_code == 202, started.text
    # Another user sees the run and its progress, and cannot stop it.
    assert other.get(API).json()["running"]["started_by"] == "sp-writer"
    refused = other.post(f"{API}/cancel")
    assert refused.status_code == 403, refused.text
    assert admin.get(API).json()["running"]["cancel_requested"] is False
    stopped = admin.post(f"{API}/cancel")
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["run"]["cancel_requested"] is True
    assert writer.get(API).json()["running"]["cancel_requested"] is True

    # The run sees the request at its next step, keeps what it had and says the rest was not checked.
    asyncio.run(held.pop())
    after = writer.get(API).json()
    assert after["running"] is None
    report = after["report"]
    assert report["status"] == "cancelled"
    assert report["counts"]["not_checked"] == 10 and report["counts"]["redundant"] == 0
    assert admin.post(f"{API}/cancel").status_code == 409


def test_api_needs_write_access_and_is_closed_to_a_user_limited_to_some_groups(admin, held):
    created = admin.post("/api/inventory", json={"name": "sp-site"})
    assert created.status_code == 201, created.text
    group = int(created.json()["id"])
    reader = user_client(admin, "sp-reader", features=["topology"])
    assert reader.get(API).status_code == 200
    assert reader.post(API).status_code == 403
    assert reader.post(f"{API}/cancel").status_code == 403
    limited = user_client(admin, "sp-limited", features=["topology", "topology.write"], read_groups=[group])
    assert limited.get(API).json() == {"available": False, "running": None, "last": None, "report": None}
    assert limited.post(API).status_code == 403
    assert limited.post(f"{API}/cancel").status_code == 403
    assert user_client(admin, "sp-outsider", features=["inventory"]).get(API).status_code == 403
    assert held == []


def test_a_run_whose_server_stopped_is_marked_interrupted_and_another_can_start(admin, held):
    long_ago = datetime.now(UTC) - timedelta(seconds=runs.STALE_SECONDS + 60)
    ghost = asyncio.run(db.start_single_point_run("ghost", long_ago, runs.STALE_SECONDS, runs.KEEP_RUNS))
    assert ghost is not None
    now = admin.get(API).json()
    assert now["running"] is None and now["report"] is None
    assert (now["last"]["id"], now["last"]["status"]) == (ghost, "interrupted")
    assert "Run it again" in now["last"]["error"]
    assert admin.post(API).status_code == 202
    # What the dead run would still write changes nothing.
    assert asyncio.run(db.beat_single_point_run(ghost, 1, 2, "", datetime.now(UTC))) is False
    assert asyncio.run(db.finish_single_point_run(ghost, "done", datetime.now(UTC), result={})) is False


def test_a_run_that_is_still_working_holds_its_claim(admin, held):
    assert admin.post(API).status_code == 202
    run_id = admin.get(API).json()["running"]["id"]
    assert asyncio.run(db.beat_single_point_run(run_id, 3, 10, runs.WEIGHING, datetime.now(UTC))) is True
    now = admin.get(API).json()["running"]
    assert (now["done"], now["total"], now["phase"]) == (3, 10, runs.WEIGHING)


def test_a_reader_without_monitoring_or_circuits_gets_no_service_names_and_no_circuits():
    stored = {
        "id": 1,
        "status": "done",
        "result": {
            "single_points": [
                {"kind": "device", "label": "R4", "services": {"down": 1, "rows": [{"name": "Branch app"}]}},
                {"kind": "circuit", "label": "CKT-1001", "services": {"down": 0, "rows": []}},
            ],
            "undecided": [],
            "not_checked": [],
            "left_out": [],
        },
    }
    whole = runs._visible(stored, None)
    assert _labels(whole["single_points"]) == ["R4", "CKT-1001"] and whole["left_out"] == []
    part = runs._visible(stored, frozenset({"topology"}))
    assert _labels(part["single_points"]) == ["R4"]
    assert part["single_points"][0]["services"] == {"down": 1, "rows": []}
    assert part["left_out"] == [runs.HIDDEN_SERVICES, runs.HIDDEN_CIRCUITS]
    assert stored["result"]["single_points"][0]["services"]["rows"] == [{"name": "Branch app"}]
