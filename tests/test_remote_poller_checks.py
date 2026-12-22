"""Remote pollers do the rest (migration 0215): synthetic probes and path
tests run from a remote poller, and syslog messages, SNMP traps and flow
exports received at the poller's site relayed to central
(``netcontrol.remote_pollers.CheckPlan``, ``netcontrol.remote_poller``,
``netcontrol.remote_poller_relay``, ``netcontrol.routes.remote_pollers``).
Invented data only.

Covers:
  * plan      - who runs a check: its poller, its failover (central, a
                backup or nobody), central for a disabled poller
  * API       - ``poller_id`` validated and stored, cleared when the poller
                is deleted; Run now refused; the work lists the checks with
                an application probe's credential; central's schedulers
                skip them
  * results   - a probe check and a traceroute from the poller are stored
                and alerted on as central's; a check of another poller, an
                old one and one out of shape are refused and counted
  * relay     - syslog, traps and flows only from the poller's hosts;
                stored as central's receivers store theirs
  * agent     - checks run on their interval in tasks and are sent with the
                next POST; the relay listener admits only the hosts; the
                buffers are bounded and survive a failed POST
"""

from __future__ import annotations

import base64
import json
import struct
import time
from datetime import UTC, datetime

import netcontrol.routes.metrics_engine as me
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import (
    path_tests as pt,
    remote_poller as agent_mod,
    remote_poller_relay as relay_mod,
    remote_pollers as rp,
    synthetic_probes as sp,
)
from netcontrol.remote_poller_protocol import InvalidResult, clean_event, clean_flow_record, clean_trace
from netcontrol.remote_poller_relay import Relay
from netcontrol.routes import flow_collector, path_tests as path_routes, synthetic_probes as probe_routes

from test_meraki_topology import _CsrfClient, api  # noqa: F401 - the fixture is used by name
from test_remote_poller_failover import INTERVAL, NOW, THRESHOLD, _poller, _set_ago
from test_remote_pollers import _WORK, _FakeCentral, _poller_call, _rows, _setup

PROBE = {"name": "Clinic portal", "probe_type": "http", "target": "https://portal.example.com/health"}
PATH = {"name": "Clinic uplink", "target": "198.51.100.7", "protocol": "icmp", "interval_seconds": 300}


# ── Plan ─────────────────────────────────────────────────────────────────────


def _checks(pollers: list[dict]) -> rp.CheckPlan:
    return rp.plan_checks({p["id"]: p for p in pollers}, NOW, THRESHOLD, INTERVAL)


def test_a_check_runs_on_its_poller_or_its_failover():
    plan = _checks(
        [
            _poller(1),
            _poller(2, seen_ago=3600),
            _poller(3, seen_ago=3600, policy="poller", backup=1),
            _poller(4, seen_ago=3600, policy="none"),
            _poller(5, enabled=False),
        ]
    )
    assert plan.runner(None) is None and plan.runner(99) is None
    assert plan.runner(1) == 1
    assert plan.runner(2) is None  # offline, failover central
    assert plan.runner(3) == 1  # offline, its backup runs it
    assert plan.runner(4) == rp.NO_RUNNER  # offline, failover none: nobody
    assert plan.runner(5) is None  # disabled: central, as its hosts
    assert plan.central_skips() == {1, 3, 4}
    assert plan.run_by(1) == {1, 3} and plan.run_by(4) == set()
    assert plan.failover(3) == {"to": "poller", "poller_id": 1, "poller_name": "poller-1"}
    assert plan.failover(1) is None


# ── API, work and results ────────────────────────────────────────────────────


def _post(client, token: str, **extras):
    body = json.dumps({"agent": {"counts": {}}, "results": [], **extras})
    return _poller_call(
        client, token, "post", "/api/poller/v1/results", content=body, headers={"Content-Type": "application/json"}
    )


def _probe(client, poller_id: int | None, **over) -> dict:
    made = client.post("/api/monitoring/probes", json={**PROBE, "poller_id": poller_id, **over})
    assert made.status_code == 201, made.text
    return made.json()


def test_probes_and_path_tests_take_a_poller_and_the_work_lists_them(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    assert api.post("/api/monitoring/probes", json={**PROBE, "poller_id": 99999}).status_code == 400
    assert api.post("/api/monitoring/probes", json={**PROBE, "poller_id": "x"}).status_code == 400
    probe = _probe(api, ids["poller"])
    assert probe["poller_id"] == ids["poller"] and probe["poller_name"] == "north-poller"
    app = _probe(
        api,
        ids["poller"],
        name="Clinic home",
        probe_type="app",
        target="https://home.example.com:8123/",
        options={"app": "home_assistant"},
        credential="invented-app-token",
    )
    central = _probe(api, None, name="Central portal", target="https://portal.example.com/")
    assert central["poller_id"] is None
    # A target is checked at the poller's site, not here: an unknown name is accepted.
    made = api.post(
        "/api/monitoring/path-tests", json={**PATH, "target": "uplink.site.example", "poller_id": ids["poller"]}
    )
    assert made.status_code == 201, made.text
    test = made.json()
    assert test["poller_id"] == ids["poller"] and test["poller_name"] == "north-poller"

    work = _poller_call(api, ids["token"]).json()
    by_id = {p["id"]: p for p in work["probes"]}
    assert set(by_id) == {probe["id"], app["id"]}
    assert by_id[app["id"]]["credential"] == "invented-app-token" and "credential" not in by_id[probe["id"]]
    assert [t["id"] for t in work["path_tests"]] == [test["id"]]
    assert work["path_tests"][0]["target"] == "uplink.site.example"

    # Moving the app probe to central needs its credential again.
    moved = api.put(f"/api/monitoring/probes/{app['id']}", json={"poller_id": None})
    assert moved.status_code == 400 and "credential" in moved.text
    # Run now: the poller runs it at its interval.
    assert api.post(f"/api/monitoring/probes/{probe['id']}/run").status_code == 409
    assert api.post(f"/api/monitoring/path-tests/{test['id']}/run").status_code == 409

    # A disabled probe leaves the work; deleting the poller sends the checks to central.
    assert api.put(f"/api/monitoring/probes/{probe['id']}", json={"enabled": False}).status_code == 200
    assert [p["id"] for p in _poller_call(api, ids["token"]).json()["probes"]] == [app["id"]]
    assert api.delete(f"/api/admin/remote-pollers/{ids['poller']}").status_code == 200
    assert api.get("/api/monitoring/path-tests").json()["path_tests"][0]["poller_id"] is None
    assert {p["poller_id"] for p in api.get("/api/monitoring/probes").json()["probes"]} == {None}


def test_a_pollers_probe_checks_are_stored_and_alerted_as_centrals(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    ids = _setup(api)
    probe = _probe(api, ids["poller"], failures_to_alert=2, host_id=ids["n1"])
    other = _probe(api, None, name="Central portal", target="https://portal.example.com/")
    now = time.time()
    down = sp.check_result("down", "HTTP 503")
    answer = _post(
        api,
        ids["token"],
        probe_results=[
            {"probe_id": probe["id"], "checked_at": now - 120, "result": down},
            {"probe_id": probe["id"], "checked_at": now - 60, "result": down},
            {"probe_id": other["id"], "checked_at": now, "result": down},
            {"probe_id": probe["id"], "checked_at": now - 86400, "result": down},
            {"probe_id": probe["id"], "checked_at": now - 30, "result": {**down, "status": "sideways"}},
        ],
    )
    assert answer.status_code == 200, answer.text
    counts = answer.json()
    assert counts["checks_accepted"] == 2 and counts["checks_rejected"] == 1
    assert counts["checks_stale"] == 1 and counts["checks_invalid"] == 1
    stored = next(p for p in api.get("/api/monitoring/probes").json()["probes"] if p["id"] == probe["id"])
    assert stored["status"] == "down" and stored["consecutive_failures"] == 2
    alerts = api.get("/api/monitoring/alerts", params={"host_id": ids["n1"]}).json()
    rows = alerts if isinstance(alerts, list) else alerts.get("alerts", [])
    assert any(a["metric"] == "probe_down" for a in rows)
    results = api.get(f"/api/monitoring/probes/{probe['id']}/results").json()["results"]
    assert len(results) == 2
    # Sent again after a lost answer: not newer than the stored check.
    again = _post(api, ids["token"], probe_results=[{"probe_id": probe["id"], "checked_at": now - 60, "result": down}])
    assert again.json()["checks_stale"] == 1


def test_a_pollers_traceroute_is_stored_with_its_hops_named(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    test = api.post("/api/monitoring/path-tests", json={**PATH, "poller_id": ids["poller"]}).json()
    hops = [
        {"ttl": 1, "address": "192.0.2.21", "rtt_ms": 1.2, "loss_pct": 0.0},
        {"ttl": 2, "address": None, "rtt_ms": None, "loss_pct": 100.0},
        {"ttl": 3, "address": "198.51.100.7", "rtt_ms": 9.5, "loss_pct": 0.0},
    ]
    run = {"test_id": test["id"], "started_at": time.time() - 5, "hops": hops, "reached": True, "error": ""}
    counts = _post(api, ids["token"], path_runs=[run, {**run, "test_id": 99999}]).json()
    assert counts["checks_accepted"] == 1 and counts["checks_rejected"] == 1
    stored = api.get("/api/monitoring/path-tests").json()["path_tests"][0]
    assert stored["status"] == "reached" and stored["last_hop_count"] == 3
    # The first hop is an inventory host's address: named as central names it.
    assert stored["hops"][0]["host_id"] == ids["n1"] and stored["hops"][0]["hostname"] == "edge-21"
    bad = {**run, "started_at": time.time(), "hops": [{"ttl": 0, "address": "x", "loss_pct": 0}]}
    assert _post(api, ids["token"], path_runs=[bad]).json()["checks_invalid"] == 1


async def test_central_schedulers_skip_the_checks_a_poller_runs(monkeypatch):
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    poller = await db.create_remote_poller("ridge-poller", "", "hash-rg", "plx_poller_rg0001")
    await db.record_remote_poller_check_in(poller, address="192.0.2.70", offline_after=900)
    remote = await db.create_synthetic_probe(sp.validate_probe(PROBE) | {"poller_id": poller})
    local = await db.create_synthetic_probe(sp.validate_probe({**PROBE, "name": "Central portal"}))
    test_remote = await db.create_path_test(pt.validate_fields({**PATH, "name": "ridge"}) | {"poller_id": poller})
    test_local = await db.create_path_test(pt.validate_fields(PATH))
    skips = await rp.central_check_skips()
    assert skips == {poller}
    claimed = {p["id"] for p in await db.claim_due_synthetic_probes(exclude_poller_ids=skips)}
    assert claimed == {local}
    now = datetime.now(UTC)
    assert await db.claim_due_path_tests(now, 300, exclude_poller_ids=skips) == [test_local]

    # Offline (failover central): central takes them over.
    await _set_ago(poller, "last_seen_at", 7200)
    assert await rp.central_check_skips() == set()
    assert [p["id"] for p in await db.claim_due_synthetic_probes(exclude_poller_ids=set())] == [remote]
    assert await db.claim_due_path_tests(now, 300, exclude_poller_ids=set()) == [test_remote]

    # The scheduler passes the skips.
    seen: dict = {}

    async def claim(limit=500, exclude_poller_ids=()):
        seen["probes"] = set(exclude_poller_ids)
        return []

    async def claim_tests(now, stale, limit=50, exclude_poller_ids=()):
        seen["tests"] = set(exclude_poller_ids)
        return []

    async def skip_set():
        return {poller}

    monkeypatch.setattr(db, "claim_due_synthetic_probes", claim)
    monkeypatch.setattr(db, "claim_due_path_tests", claim_tests)
    monkeypatch.setattr(rp, "central_check_skips", skip_set)
    monkeypatch.setattr(probe_routes, "_RUNNING", set())
    monkeypatch.setattr(path_routes, "_RUNNING", set())
    await probe_routes.run_due_probes()
    await path_routes.run_due_path_tests()
    assert seen == {"probes": {poller}, "tests": {poller}}


# ── Relay ────────────────────────────────────────────────────────────────────


def _event(kind: str, source: str, data: bytes) -> dict:
    return {"kind": kind, "source": source, "data": base64.b64encode(data).decode()}


def _flow_record(**over) -> dict:
    when = datetime.now(UTC).isoformat()
    return {
        "src_ip": "192.0.2.21",
        "dst_ip": "203.0.113.9",
        "src_port": 51000,
        "dst_port": 443,
        "protocol": 6,
        "bytes": 1500,
        "packets": 3,
        "src_as": 0,
        "dst_as": 0,
        "input_if": 1,
        "output_if": 2,
        "tos": 0,
        "tcp_flags": 24,
        "start_time": when,
        "end_time": when,
        **over,
    }


def test_relayed_events_and_flows_come_only_from_the_pollers_hosts(api, monkeypatch):  # noqa: F811
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    ids = _setup(api)
    seen: list[tuple[str, str, bytes]] = []
    monkeypatch.setattr(me, "ingest_relayed_event", lambda kind, data, source: seen.append((kind, source, data)))
    syslog = b"<187>Dec 14 10:00:00 edge-21 %LINK-3-UPDOWN: Interface Gi0/1, changed state to down"
    counts = _post(
        api,
        ids["token"],
        events=[
            _event("syslog", "192.0.2.21", syslog),
            _event("trap", "192.0.2.22", b"\x30\x00"),
            _event("syslog", "192.0.2.23", syslog),  # the south host: central's own
            {"kind": "syslog", "source": "192.0.2.21", "data": "not base64!"},
        ],
        flows=[
            {
                "exporter": "192.0.2.21",
                "flow_type": "netflow_v9",
                "sampling_rate": 0,
                "packets": 1,
                "records": [_flow_record()],
            },
            {"exporter": "203.0.113.50", "flow_type": "netflow_v9", "packets": 1, "records": [_flow_record()]},
            {"exporter": "192.0.2.22", "flow_type": "netflow_v9", "records": [_flow_record(dst_port=70000)]},
        ],
    ).json()
    assert counts["events_accepted"] == 2 and counts["flows_accepted"] == 1
    assert counts["relay_rejected"] == 2 and counts["relay_invalid"] == 2
    assert seen == [("syslog", "192.0.2.21", syslog), ("trap", "192.0.2.22", b"\x30\x00")]
    rows = api._c.portal.call(_rows, "SELECT exporter_ip, host_id, dst_port FROM flow_records", ())
    assert rows == [{"exporter_ip": "192.0.2.21", "host_id": ids["n1"], "dst_port": 443}]
    too_many = [_event("syslog", "192.0.2.21", b"x")] * 2001
    assert _post(api, ids["token"], events=too_many).status_code == 413


class _BusyWriter:
    def done(self) -> bool:
        return False


async def test_a_relayed_syslog_message_is_stored_as_a_received_one(monkeypatch):
    monkeypatch.setattr(me, "_trap_event_writer_task", _BusyWriter())
    me._syslog_event_buffer.clear()
    before = me._RECEIVER_STATS["syslog"].received
    me.ingest_relayed_event(
        "syslog", b"<187>edge-31 %LINK-3-UPDOWN: Interface Gi0/2, changed state to down", "192.0.2.31"
    )
    assert me._RECEIVER_STATS["syslog"].received == before + 1
    await me._flush_trap_syslog_batch(me._take_trap_event_batch())
    events = [e for e in await db.get_trap_syslog_events("syslog") if e["source_ip"] == "192.0.2.31"]
    assert len(events) == 1 and events[0]["severity"] == "warning" and "Gi0/2" in events[0]["message"]


async def test_relayed_flows_are_stored_with_their_exporter_counted():
    record = clean_flow_record(_flow_record(), "192.0.2.41", "ipfix")
    stored = await flow_collector.ingest_relayed_flows([("192.0.2.41", None, [record, record], 0, 2)])
    assert stored == 2
    rows = await _rows("SELECT flow_type, bytes FROM flow_records WHERE exporter_ip = ?", ("192.0.2.41",))
    assert [r["flow_type"] for r in rows] == ["ipfix", "ipfix"]
    exporters = await _rows("SELECT packets_received FROM flow_exporters WHERE exporter_ip = ?", ("192.0.2.41",))
    assert exporters and int(exporters[0]["packets_received"]) == 2


@pytest.mark.parametrize(
    "raw",
    [
        {"kind": "telemetry", "source": "192.0.2.1", "data": "eA=="},
        {"kind": "syslog", "source": "edge", "data": "eA=="},
        {"kind": "syslog", "source": "192.0.2.1", "data": ""},
        {"kind": "trap", "source": "192.0.2.1", "data": "A" * 100_000},
    ],
)
def test_a_relayed_event_out_of_shape_is_refused(raw):
    with pytest.raises(InvalidResult):
        clean_event(raw)


def test_an_ipv4_mapped_source_is_its_ipv4_address_and_a_trace_is_bounded():
    assert clean_event({"kind": "trap", "source": "::ffff:192.0.2.5", "data": "eA=="})[1] == "192.0.2.5"
    with pytest.raises(InvalidResult):
        clean_trace({"hops": [{"ttl": 1, "loss_pct": 0}] * 65})
    with pytest.raises(InvalidResult):
        clean_flow_record(_flow_record(src_ip="not-an-ip"), "192.0.2.1", "ipfix")


# ── The agent ────────────────────────────────────────────────────────────────


@pytest.fixture
def checks_agent(monkeypatch):
    monkeypatch.setattr(state, "MONITORING_CONFIG", dict(state.MONITORING_CONFIG))

    async def collect(host, cred, snmp_cfg):
        return None

    import netcontrol.routes.monitoring as monitoring

    monkeypatch.setattr(monitoring, "_poll_host_monitoring", collect)
    monkeypatch.setattr(monitoring, "_POLL_BACKOFF", {})
    monkeypatch.setattr(monitoring, "_HOST_POLLS_RUNNING", {})
    checked: list[int] = []

    async def run_check(probe, *, icmp_privileged=False):
        checked.append(int(probe["id"]))
        assert probe.get("credential") in (None, "invented-app-token")
        return sp.check_result("up", "HTTP 200", latency_ms=12.0, cert_expires_at=datetime(2027, 1, 1, tzinfo=UTC))

    traced: list[str] = []

    async def trace(req):
        traced.append(req.address)
        return pt.TraceResult([{"ttl": 1, "address": "198.51.100.7", "rtt_ms": 4.0, "loss_pct": 0.0}], True)

    monkeypatch.setattr(agent_mod.synthetic_probes, "run_check", run_check)
    monkeypatch.setattr(agent_mod.path_tests, "trace", trace)
    monkeypatch.setattr(path_routes, "_resolve_target", lambda target: "198.51.100.7")
    central = _FakeCentral()
    central.work["probes"] = [
        {
            "id": 7,
            "name": "portal",
            "probe_type": "http",
            "target": "https://portal.example.com/",
            "interval_seconds": 60,
            "timeout_seconds": 5,
            "options": {},
        },
        {
            "id": 8,
            "name": "home",
            "probe_type": "app",
            "target": "https://home.example.com/",
            "interval_seconds": 300,
            "timeout_seconds": 5,
            "options": {"app": "home_assistant"},
            "credential": "invented-app-token",
        },
        {"id": 9, "probe_type": "gopher", "target": "x", "interval_seconds": 60},
    ]
    central.work["path_tests"] = [
        {
            "id": 3,
            "name": "uplink",
            "target": "uplink.site.example",
            "protocol": "udp",
            "port": 33434,
            "max_hops": 20,
            "interval_seconds": 300,
        },
        {"id": "bad", "target": "x", "protocol": "icmp", "interval_seconds": 300},
    ]
    clock = {"now": 2_000_000.0}
    relay = Relay()
    agent = agent_mod.Agent(central, clock=lambda: clock["now"], jitter=lambda: 0.0, relay=relay)  # type: ignore[arg-type]
    return agent, central, clock, checked, traced, relay


async def test_the_agent_runs_its_checks_on_their_interval_and_sends_them(checks_agent):
    agent, central, clock, checked, traced, _relay = checks_agent
    await agent.run_cycle()
    await agent.wait_checks()
    assert sorted(checked) == [7, 8] and traced == ["198.51.100.7"]
    # Sent with the next POST, the certificate expiry as text.
    await agent.send(clock["now"])
    extras = {k: v for sent in central.extras for k, v in sent.items()}
    by_id = {e["probe_id"]: e for e in extras["probe_results"]}
    assert set(by_id) == {7, 8} and by_id[7]["result"]["cert_expires_at"].startswith("2027-01-01")
    assert by_id[7]["checked_at"] == clock["now"]
    (run,) = extras["path_runs"]
    assert run["test_id"] == 3 and run["reached"] is True and run["hops"][0]["address"] == "198.51.100.7"
    assert agent.probe_results == [] and agent.path_runs == []
    # A check is due again after its own interval; the agent wakes for it.
    assert agent.sleep_seconds(clock["now"]) <= 60
    clock["now"] += 61
    checked.clear()
    await agent.run_cycle()
    await agent.wait_checks()
    assert checked == [7]
    # Central unreachable: the results wait, bounded.
    central.down = True
    clock["now"] += 61
    await agent.run_cycle()
    await agent.wait_checks()
    assert len(agent.probe_results) >= 1
    agent.probe_results = [{"probe_id": 7, "checked_at": 1.0, "result": {}}] * (agent_mod.MAX_PENDING_CHECKS + 5)
    agent._trim_checks()
    assert len(agent.probe_results) == agent_mod.MAX_PENDING_CHECKS and agent.counts["checks_dropped"] >= 5


def test_parse_checks_skips_malformed_entries():
    probes, tests = agent_mod.parse_checks(
        {
            "probes": [{"id": 1, "probe_type": "tcp", "target": "192.0.2.9", "port": 22, "interval_seconds": 60}, "x"],
            "path_tests": [{"id": 2, "protocol": "icmp", "target": "192.0.2.9", "interval_seconds": 0}],
        }
    )
    assert [p["id"] for p in probes] == [1] and probes[0]["timeout_seconds"] == 5 and tests == []
    assert agent_mod.parse_checks({}) == ([], [])


def _v5(source_count: int = 1) -> bytes:
    header = struct.pack("!HHIIIIBBH", 5, source_count, 100_000, int(time.time()), 0, 1, 0, 0, 0)
    record = struct.pack(
        "!IIIHHIIIIHHBBBBHHBBH",
        0xC0000215,
        0xCB007109,
        0,
        1,
        2,
        3,
        1500,
        99_000,
        99_900,
        51000,
        443,
        0,
        24,
        6,
        0,
        0,
        0,
        24,
        24,
        0,
    )
    return header + record * source_count


def test_the_relay_admits_only_its_hosts_and_decodes_flows_at_the_site():
    relay = Relay()
    relay.set_sources(["192.0.2.21"])
    listener_syslog = relay_mod._Listener(relay, "syslog")
    listener_flow = relay_mod._Listener(relay, "netflow")
    listener_syslog.datagram_received(b"<14>hello", ("192.0.2.21", 514))
    listener_syslog.datagram_received(b"<14>stranger", ("203.0.113.66", 514))
    listener_flow.datagram_received(_v5(2), ("::ffff:192.0.2.21", 2055))
    listener_flow.datagram_received(b"\x00\x07junk", ("192.0.2.21", 2055))
    assert relay.counts["relay_refused_source"] == 1 and relay.counts["relay_undecoded"] == 1
    events, flows = relay.take()
    assert [base64.b64decode(e["data"]) for e in events] == [b"<14>hello"]
    (export,) = flows
    assert export["exporter"] == "192.0.2.21" and export["flow_type"] == "netflow_v5" and len(export["records"]) == 2
    assert export["records"][0]["dst_ip"] == "203.0.113.9" and export["records"][0]["dst_port"] == 443
    # Every relayed record passes central's check.
    clean_flow_record(export["records"][0], "192.0.2.21", "netflow_v5")
    assert len(relay) == 0
    relay.put_back(events, flows)
    assert len(relay) == 3


async def test_relayed_data_rides_the_next_post_and_waits_through_an_outage(checks_agent):
    agent, central, clock, _checked, _traced, relay = checks_agent
    central.work["probes"], central.work["path_tests"] = [], []
    await agent.run_cycle()
    assert relay.sources == frozenset({"192.0.2.21", "192.0.2.22"})
    relay.add_event("trap", "192.0.2.22", b"\x30\x01")
    central.down = True
    clock["now"] += 60
    await agent.run_cycle()
    assert len(relay) == 1
    central.down = False
    clock["now"] += 600
    await agent.run_cycle()
    assert [e["source"] for e in central.extras[-1]["events"]] == ["192.0.2.22"] and len(relay) == 0
    assert central.posts[-1][1]["counts"]["relay_received"] == 0


def test_the_agent_options_name_the_listener_ports():
    args = agent_mod.build_parser().parse_args(["--syslog-port", "5514", "--sflow-port", "6343"])
    assert (args.syslog_port, args.trap_port, args.netflow_port, args.sflow_port) == (5514, 0, 0, 6343)


def test_the_work_template_is_unchanged():
    # The shared fake work of test_remote_pollers has no checks of its own.
    assert "probes" not in _WORK and "path_tests" not in _WORK
