"""Path tests (netcontrol/path_tests.py, routes/db/path_tests.py,
netcontrol/routes/path_tests.py).

* pure logic - field validation, the path signature and hash with
               unanswered hops, change confirmation over two runs, the
               return to the old path, the unreachable and latency streaks,
               an error run, the error queue control message parser
* stored     - a run with a fake engine: hops named after inventory hosts,
               the state columns, alerts raised and resolved on a host,
               a hostless test's alert to the channels, suppressions, the
               scheduler, retention
* API        - permissions, object scope, 400 / 404 / 409, the outbound
               check, ``supported``, ``changes_only``

The traceroute engine needs Linux sockets; every test here replaces it
(``path_tests.TRACE_ENGINE``). Invented names and documentation addresses
only.
"""

from __future__ import annotations

import ipaddress
import struct
from datetime import UTC, datetime, timedelta

import netcontrol.routes.path_tests as routes_pt
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import path_tests as pt
from netcontrol.routes import notification_channels

from mcp_helpers import admin_client, user_client

BASE = "/api/monitoring/path-tests"
GW = "192.0.2.1"
MID = "198.51.100.5"
DEST = "203.0.113.10"
OTHER = "198.51.100.66"


# ── Fixtures ────────────────────────────────────────────────────────────────


class FakeEngine:
    """Answers each trace with the next scripted result (the last one
    repeats) and records the requests."""

    def __init__(self, *results: pt.TraceResult):
        self.results = list(results)
        self.requests: list[pt.TraceRequest] = []

    def __call__(self, req: pt.TraceRequest) -> pt.TraceResult:
        self.requests.append(req)
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        return pt.TraceResult([dict(h) for h in result.hops], result.reached, result.error)


def hops(*addresses: str | None, rtt: float = 5.0) -> list[dict]:
    return [
        {
            "ttl": i,
            "address": a,
            "rtt_ms": None if a is None else rtt,
            "loss_pct": 100.0 if a is None else 0.0,
        }
        for i, a in enumerate(addresses, 1)
    ]


def reached(*addresses: str | None, rtt: float = 5.0) -> pt.TraceResult:
    return pt.TraceResult(hops(*addresses, rtt=rtt), True)


def unreached(*addresses: str | None) -> pt.TraceResult:
    return pt.TraceResult(hops(*addresses), False)


@pytest.fixture(autouse=True)
def _recorders(monkeypatch):
    """Monitoring alert notifications and channel deliveries, recorded."""
    sent: dict[str, list[dict]] = {"alerts": [], "channels": [], "resolved": []}

    async def _hook(alert: dict) -> None:
        sent["alerts"].append(alert)

    async def _resolved(alert: dict) -> None:
        sent["resolved"].append(alert)

    async def _channels(event: dict) -> None:
        sent["channels"].append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    monkeypatch.setattr(notification_channels, "on_alert_created", _channels)
    monkeypatch.setattr(routes_pt, "_RUNNING", set())
    return sent


def use_engine(monkeypatch, *results: pt.TraceResult) -> FakeEngine:
    fake = FakeEngine(*results)
    monkeypatch.setattr(pt, "TRACE_ENGINE", fake)
    return fake


# ── Pure: validation ────────────────────────────────────────────────────────


def test_create_defaults():
    out = pt.validate_fields({"name": " Edge ", "target": DEST})
    assert out == {
        "name": "Edge",
        "target": DEST,
        "host_id": None,
        "protocol": "icmp",
        "port": None,
        "max_hops": 30,
        "interval_seconds": 900,
        "failures_to_alert": 2,
        "enabled": True,
        "alert_on_change": True,
        "latency_warn_ms": None,
    }
    udp = pt.validate_fields({"name": "u", "target": "edge.example.com", "protocol": "udp"})
    assert udp["port"] == 33434
    # Read-only response fields sent back are ignored.
    assert "status" not in pt.validate_fields({"name": "x", "target": DEST, "status": "reached", "hops": []})


@pytest.mark.parametrize(
    "body, reason",
    [
        ({"target": DEST}, "name is required"),
        ({"name": "x" * 121, "target": DEST}, "at most 120"),
        ({"name": "x"}, "target is required"),
        ({"name": "x", "target": "not a host!"}, "host name or an IP address"),
        ({"name": "x", "target": "a" * 256}, "at most 255"),
        ({"name": "x", "target": DEST, "protocol": "tcp"}, "icmp or udp"),
        ({"name": "x", "target": DEST, "port": 53}, "only used with the udp protocol"),
        ({"name": "x", "target": DEST, "protocol": "udp", "port": 0}, "port must be from 1 to 65535"),
        ({"name": "x", "target": DEST, "max_hops": 65}, "max_hops must be from 1 to 64"),
        ({"name": "x", "target": DEST, "interval_seconds": 299}, "interval_seconds must be from 300"),
        ({"name": "x", "target": DEST, "failures_to_alert": 11}, "failures_to_alert"),
        ({"name": "x", "target": DEST, "max_hops": "30"}, "whole number"),
        ({"name": "x", "target": DEST, "enabled": "yes"}, "true or false"),
        ({"name": "x", "target": DEST, "latency_warn_ms": 0}, "above 0"),
        ({"name": "x", "target": DEST, "host_id": 0}, "host_id"),
    ],
)
def test_invalid_fields(body, reason):
    with pytest.raises(pt.FieldError, match=reason):
        pt.validate_fields(body)


def test_update_fields_follow_the_protocol():
    current = {**pt.DEFAULTS, "name": "a", "target": DEST, "protocol": "udp", "port": 40000}
    # Only what is given; the stored udp port stays.
    assert pt.validate_fields({"max_hops": 12}, current) == {"max_hops": 12}
    # To icmp: the port goes; back to udp without a port: the default.
    assert pt.validate_fields({"protocol": "icmp"}, current) == {"protocol": "icmp", "port": None}
    icmp = {**current, "protocol": "icmp", "port": None}
    assert pt.validate_fields({"protocol": "udp"}, icmp) == {"protocol": "udp", "port": 33434}
    assert pt.validate_fields({"latency_warn_ms": None}, current) == {"latency_warn_ms": None}


# ── Pure: signature, hash, parser ───────────────────────────────────────────


def test_signature_drops_trailing_unanswered_hops():
    assert pt.signature(hops(GW, None, DEST, None, None)) == [GW, None, DEST]
    assert pt.signature(hops(None, None)) == []


def test_an_unanswered_hop_is_a_wildcard():
    assert not pt.paths_differ([GW, None, DEST], [GW, MID, DEST])
    assert pt.paths_differ([GW, OTHER, DEST], [GW, MID, DEST])
    assert pt.paths_differ([GW, DEST], [GW, MID, DEST])  # length
    assert pt.merge_paths([GW, None, DEST], [GW, MID, DEST]) == [GW, MID, DEST]


def test_path_hash_is_stable_and_marks_wildcards():
    assert pt.path_hash([GW, MID]) == pt.path_hash([GW, MID])
    assert pt.path_hash([GW, None]) != pt.path_hash([GW, MID])
    assert len(pt.path_hash([])) == 16


def _sockaddr_in(address: str) -> bytes:
    return struct.pack("=HH4s8x", pt.LINUX_AF_INET, 0, ipaddress.IPv4Address(address).packed)


def test_parse_extended_error_v4_and_v6():
    err = struct.pack("=IBBBBII", 113, pt.SO_EE_ORIGIN_ICMP, 11, 0, 0, 0, 0) + _sockaddr_in(MID)
    parsed = pt.parse_extended_error(pt.SOL_IP, pt.IP_RECVERR, err)
    assert parsed == pt.ExtendedError(113, pt.SO_EE_ORIGIN_ICMP, 11, 0, MID)
    v6 = struct.pack("=IBBBBII", 111, pt.SO_EE_ORIGIN_ICMP6, 1, 4, 0, 0, 0) + struct.pack(
        "=HHI16sI", pt.LINUX_AF_INET6, 0, 0, ipaddress.IPv6Address("2001:db8::9").packed, 0
    )
    parsed6 = pt.parse_extended_error(pt.SOL_IPV6, pt.IPV6_RECVERR, v6)
    assert parsed6 is not None and parsed6.offender == "2001:db8::9" and parsed6.icmp_type == 1
    # No offender, a short message, another control message.
    bare = struct.pack("=IBBBBII", 90, pt.SO_EE_ORIGIN_LOCAL, 0, 0, 0, 1400, 0) + struct.pack("=H14x", 0)
    assert pt.parse_extended_error(pt.SOL_IP, pt.IP_RECVERR, bare).offender is None
    assert pt.parse_extended_error(pt.SOL_IP, pt.IP_RECVERR, b"\x00" * 8) is None
    assert pt.parse_extended_error(pt.SOL_IP, pt.IP_TTL, err) is None


def test_hop_summary_from_probe_answers():
    answers = [pt._Answer(MID, 2.0, False), None, pt._Answer(MID, 4.0, False)]
    assert pt._hop(3, answers) == {"ttl": 3, "address": MID, "rtt_ms": 3.0, "loss_pct": 33.3}
    assert pt._hop(4, [None, None, None]) == {"ttl": 4, "address": None, "rtt_ms": None, "loss_pct": 100.0}


def test_engine_reports_an_unsupported_platform(monkeypatch):
    monkeypatch.setattr(pt.sys, "platform", "win32")
    ok, reason = pt.engine_support()
    assert not ok and "Linux" in reason
    result = pt.run_traceroute(pt.TraceRequest(DEST))
    assert result.error == reason and result.hops == [] and not result.reached


# ── Pure: applying runs ─────────────────────────────────────────────────────

TEST = {"id": 7, "name": "dc edge", "target": DEST, "failures_to_alert": 2, "alert_on_change": True}


def _apply(state_: pt.PathState, result: pt.TraceResult, **test) -> pt.RunEvaluation:
    return pt.evaluate_run({**TEST, **test}, state_, result)


def _metrics(ev: pt.RunEvaluation, action: str) -> list[str]:
    return [a.metric for a in ev.actions if a.action == action]


def test_first_run_is_the_baseline_and_a_lost_answer_is_no_change():
    ev = _apply(pt.PathState(), reached(GW, MID, DEST))
    assert ev.status == "reached" and not ev.changed and ev.state.path == [GW, MID, DEST]
    assert ev.rtt_ms == 5.0 and ev.hop_count == 3
    ev = _apply(ev.state, reached(GW, None, DEST))
    assert not ev.changed and ev.state.pending is None and ev.actions == []


def test_a_change_is_confirmed_by_the_second_run_and_resolves_on_return():
    st = _apply(pt.PathState(), reached(GW, MID, DEST)).state
    first = _apply(st, reached(GW, OTHER, DEST))
    assert not first.changed and first.state.pending == [GW, OTHER, DEST] and first.actions == []
    second = _apply(first.state, reached(GW, OTHER, DEST))
    assert second.changed and second.state.path == [GW, OTHER, DEST]
    assert _metrics(second, "raise") == [pt.METRIC_CHANGED]
    assert second.state.baseline == [GW, MID, DEST] and second.state.alerted[pt.METRIC_CHANGED]
    # Back to the old path: confirmed again, and the alert resolves.
    back = _apply(_apply(second.state, reached(GW, MID, DEST)).state, reached(GW, MID, DEST))
    assert back.changed and _metrics(back, "resolve") == [pt.METRIC_CHANGED]
    assert not back.state.alerted[pt.METRIC_CHANGED] and back.state.baseline is None


def test_a_pending_path_is_dropped_by_a_run_on_the_stored_path():
    st = _apply(pt.PathState(), reached(GW, MID, DEST)).state
    st = _apply(st, reached(GW, OTHER, DEST)).state
    st = _apply(st, reached(GW, MID, DEST)).state
    assert st.pending is None
    assert not _apply(st, reached(GW, OTHER, DEST)).changed


def test_a_change_without_alert_on_change_raises_nothing():
    st = _apply(pt.PathState(), reached(GW, MID, DEST)).state
    st = _apply(st, reached(GW, OTHER, DEST), alert_on_change=False).state
    ev = _apply(st, reached(GW, OTHER, DEST), alert_on_change=False)
    assert ev.changed and ev.actions == []


def test_unreachable_streak_raises_once_and_resolves():
    st = _apply(pt.PathState(), reached(GW, DEST)).state
    one = _apply(st, unreached(GW, None))
    assert one.status == "unreached" and one.actions == [] and one.rtt_ms is None
    two = _apply(one.state, unreached(GW, None))
    assert _metrics(two, "raise") == [pt.METRIC_UNREACHABLE]
    assert _metrics(_apply(two.state, unreached(GW)), "raise") == []  # raised once
    # An unreached run does not touch the stored path.
    assert two.state.path == [GW, DEST]
    back = _apply(two.state, reached(GW, DEST))
    assert _metrics(back, "resolve") == [pt.METRIC_UNREACHABLE] and back.state.consecutive_unreached == 0


def test_latency_streak_against_the_destination_rtt():
    st = _apply(pt.PathState(), reached(GW, DEST, rtt=5.0), latency_warn_ms=50).state
    slow = _apply(st, reached(GW, DEST, rtt=80.0), latency_warn_ms=50)
    assert slow.actions == [] and slow.state.consecutive_slow == 1
    # An unreached run leaves the count as it is.
    mid = _apply(slow.state, unreached(GW), latency_warn_ms=50, failures_to_alert=5)
    assert mid.state.consecutive_slow == 1
    slow2 = _apply(slow.state, reached(GW, DEST, rtt=90.0), latency_warn_ms=50)
    raised = [a for a in slow2.actions if a.action == "raise"]
    assert [a.metric for a in raised] == [pt.METRIC_LATENCY] and raised[0].value == 90.0 and raised[0].threshold == 50
    ok = _apply(slow2.state, reached(GW, DEST, rtt=10.0), latency_warn_ms=50)
    assert _metrics(ok, "resolve") == [pt.METRIC_LATENCY]
    # The threshold removed: the open alert resolves.
    assert _metrics(_apply(slow2.state, reached(GW, DEST, rtt=90.0)), "resolve") == [pt.METRIC_LATENCY]


def test_an_error_run_changes_nothing():
    st = _apply(pt.PathState(), reached(GW, DEST)).state
    st.consecutive_unreached = 1
    st.alerted[pt.METRIC_LATENCY] = True
    ev = _apply(st, pt.TraceResult(error="no route"))
    assert ev.status == "error" and ev.actions == [] and ev.state is st and not ev.changed


def test_state_columns_round_trip():
    st = pt.PathState(path=[GW, None, DEST], pending=[GW], consecutive_slow=2)
    st.alerted[pt.METRIC_CHANGED] = True
    back = pt.state_from_row(pt.state_columns(st))
    assert back == st
    assert pt.state_from_row({}) == pt.PathState()


# ── Stored runs with a fake engine ──────────────────────────────────────────


async def _inventory() -> dict[str, int]:
    """A destination host (management address DEST), a router owning MID as
    an interface IP alias and GW as a stored interface address."""
    await db.init_db()
    group = await db.create_group("pt-site")
    dest = await db.add_host(group, "dc-edge-1", DEST)
    router = await db.add_host(group, "core-rtr-1", "192.0.2.200")
    await db.set_host_ip_aliases(router, "192.0.2.200", [MID])
    conn = await db.get_db()
    try:
        await conn.execute(
            "INSERT INTO interface_addresses (host_id, interface, address) VALUES (?, ?, ?)", (router, "Gi0/0", GW)
        )
        await conn.commit()
    finally:
        await conn.close()
    return {"group": group, "dest": dest, "router": router}


async def _create(**fields) -> dict:
    values = pt.validate_fields({"name": "to dc", "target": DEST, **fields})
    return await db.get_path_test(await db.create_path_test(values, created_by="tester"))


async def _run(test_id: int) -> dict:
    await routes_pt.run_path_test(await db.get_path_test(test_id))
    return await db.get_path_test(test_id)


async def _open_alerts(host_id: int) -> list[dict]:
    return [a for a in await db.get_monitoring_alerts(host_id=host_id, acknowledged=False)]


async def test_find_hosts_by_ips_prefers_the_management_address():
    inv = await _inventory()
    found = await db.find_hosts_by_ips([GW, MID, DEST, OTHER, ""])
    assert found == {
        GW: {"host_id": inv["router"], "hostname": "core-rtr-1"},
        MID: {"host_id": inv["router"], "hostname": "core-rtr-1"},
        DEST: {"host_id": inv["dest"], "hostname": "dc-edge-1"},
    }
    assert await db.find_hosts_by_ips([]) == {}


async def test_a_run_is_stored_with_named_hops_and_state(monkeypatch):
    inv = await _inventory()
    fake = use_engine(monkeypatch, reached(GW, MID, None, DEST, rtt=12.5))
    test = await _create(host_id=inv["dest"], protocol="udp", max_hops=20)
    row = await _run(test["id"])
    assert fake.requests == [pt.TraceRequest(address=DEST, protocol="udp", port=33434, max_hops=20)]
    assert row["status"] == "reached" and row["last_hop_count"] == 4 and row["last_rtt_ms"] == 12.5
    assert row["last_run_at"].endswith("Z") and row["status_since"] == row["last_run_at"]
    assert [(h["address"], h["hostname"]) for h in row["hops"]] == [
        (GW, "core-rtr-1"),
        (MID, "core-rtr-1"),
        (None, None),
        (DEST, "dc-edge-1"),
    ]
    assert row["path_signature"] and row["path_hash"] == pt.path_hash([GW, MID, None, DEST])
    runs = await db.list_path_test_runs(test["id"], datetime.now(UTC) - timedelta(hours=1))
    assert len(runs) == 1 and runs[0]["hops"][0]["host_id"] == inv["router"] and not runs[0]["changed"]


async def test_host_linked_alerts_raise_and_resolve(monkeypatch, _recorders):
    inv = await _inventory()
    use_engine(monkeypatch, reached(GW, DEST), unreached(GW), reached(GW, DEST))
    test = await _create(host_id=inv["dest"], failures_to_alert=1)
    await _run(test["id"])
    row = await _run(test["id"])
    assert row["status"] == "unreached"
    alerts = await _open_alerts(inv["dest"])
    assert [(a["metric"], a["dedup_key"], a["alert_type"]) for a in alerts] == [
        ("path_unreachable", f"pathtest:{test['id']}:unreachable", "path_test")
    ]
    assert len(_recorders["alerts"]) == 1 and _recorders["channels"] == []
    row = await _run(test["id"])
    assert row["status"] == "reached" and await _open_alerts(inv["dest"]) == []


async def test_a_confirmed_change_is_marked_and_alerted(monkeypatch):
    inv = await _inventory()
    use_engine(monkeypatch, reached(GW, MID, DEST), reached(GW, OTHER, DEST))
    test = await _create(host_id=inv["dest"])
    for _ in range(3):
        row = await _run(test["id"])
    assert row["last_changed_at"] is not None
    since = datetime.now(UTC) - timedelta(hours=1)
    changes = await db.list_path_test_runs(test["id"], since, changes_only=True)
    assert len(changes) == 1 and changes[0]["path_hash"] == pt.path_hash([GW, OTHER, DEST])
    assert len(await db.list_path_test_runs(test["id"], since)) == 3
    assert [a["metric"] for a in await _open_alerts(inv["dest"])] == ["path_changed"]


async def test_a_hostless_test_raises_an_alert_with_no_host_and_resolves_it(monkeypatch, _recorders):
    """MC-07: the alert of a test with no inventory host is a monitoring
    alert about the test; it resolves when the path is back and sends a
    recovery notice."""
    await db.init_db()
    use_engine(monkeypatch, unreached(GW), unreached(GW), unreached(GW), reached(GW, DEST))
    test = await _create(failures_to_alert=2)
    await _run(test["id"])
    assert _recorders["alerts"] == []
    await _run(test["id"])
    await _run(test["id"])  # raised once, not again while it lasts
    key = f"pathtest:{test['id']}:unreachable"
    assert [(e["metric"], e["host_id"], e["dedup_key"]) for e in _recorders["alerts"]] == [
        ("path_unreachable", None, key)
    ]
    assert _recorders["alerts"][0]["subject_kind"] == "path_test"
    assert _recorders["alerts"][0]["hostname"] == "to dc" and _recorders["channels"] == []
    (row,) = [a for a in await db.get_monitoring_alerts(acknowledged=False) if a["dedup_key"] == key]
    assert row["host_id"] is None and row["subject_ref"] == str(test["id"]) and row["subject_name"] == "to dc"
    assert row["occurrence_count"] == 1
    await _run(test["id"])  # reached again
    assert [a for a in await db.get_monitoring_alerts(acknowledged=False) if a["dedup_key"] == key] == []
    (notice,) = _recorders["resolved"]
    assert notice["event"] == "resolved" and notice["dedup_key"] == key and notice["subject_kind"] == "path_test"


async def test_an_error_run_raises_nothing(monkeypatch, _recorders):
    inv = await _inventory()
    use_engine(monkeypatch, pt.TraceResult(error="The probe could not be sent (Network is unreachable)."))
    test = await _create(host_id=inv["dest"], failures_to_alert=1)
    row = await _run(test["id"])
    assert row["status"] == "error" and "could not be sent" in row["last_error"]
    assert row["consecutive_unreached"] == 0 and row["hops"] == []
    assert await _open_alerts(inv["dest"]) == [] and _recorders["channels"] == []


async def test_a_refused_target_is_an_error_run(monkeypatch):
    await db.init_db()
    fake = use_engine(monkeypatch, reached(DEST))
    test = await _create(target="metadata.example.com")
    monkeypatch.setattr(
        "netcontrol.routes.net_guard._getaddrinfo", lambda host, port=None: [(2, 1, 6, "", ("169.254.169.254", 0))]
    )
    row = await _run(test["id"])
    assert row["status"] == "error" and "outbound address check" in row["last_error"]
    assert fake.requests == []


async def test_a_suppression_holds_the_alert_back(monkeypatch):
    inv = await _inventory()
    use_engine(monkeypatch, unreached(GW))
    test = await _create(host_id=inv["dest"], failures_to_alert=1)
    ends = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    sid = await db.create_alert_suppression("work", ends, host_id=inv["dest"], metric="path_unreachable")
    row = await _run(test["id"])
    assert await _open_alerts(inv["dest"]) == [] and '"path_unreachable": false' in row["alert_state"]
    await db.delete_alert_suppression(sid)
    await _run(test["id"])
    assert [a["metric"] for a in await _open_alerts(inv["dest"])] == ["path_unreachable"]


async def test_the_scheduler_runs_due_tests_while_monitoring_is_on(monkeypatch):
    await db.init_db()
    fake = use_engine(monkeypatch, reached(DEST))
    due = await _create(name="due")
    await _create(name="off", enabled=False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    assert await routes_pt.run_due_path_tests() == []
    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", True)
    tasks = await routes_pt.run_due_path_tests()
    for task in tasks:
        await task
    assert len(tasks) == 1 and len(fake.requests) == 1
    assert (await db.get_path_test(due["id"]))["status"] == "reached"
    # Not due again before its interval.
    assert await routes_pt.run_due_path_tests() == []
    later = datetime.now(UTC) + timedelta(seconds=901)
    assert await db.claim_due_path_tests(later, 60) == [due["id"]]
    # Claimed: another process does not take it until the claim is stale.
    assert await db.claim_due_path_tests(later, 600) == []


async def test_old_runs_are_purged(monkeypatch):
    await db.init_db()
    test = await _create()
    for days in (40, 1):
        await db.record_path_test_run(
            test["id"],
            started_at=datetime.now(UTC) - timedelta(days=days),
            status="reached",
            hops=[],
            hop_count=0,
            rtt_ms=None,
            changed=False,
            path_hash="",
            error="",
            state=None,
        )
    assert await db.purge_path_test_runs(30) == 1
    assert len(await db.list_path_test_runs(test["id"], datetime.now(UTC) - timedelta(days=60))) == 1


async def test_deleting_the_host_keeps_the_test(monkeypatch):
    inv = await _inventory()
    test = await _create(host_id=inv["dest"])
    await db.remove_host(inv["dest"])
    row = await db.get_path_test(test["id"])
    assert row is not None and row["host_id"] is None


# ── API ─────────────────────────────────────────────────────────────────────


def _message(resp) -> str:
    body = resp.json()
    return str(body.get("detail") or (body.get("error") or {}).get("message") or "")


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _group(admin, name: str) -> int:
    resp = admin.post("/api/inventory", json={"name": name})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _host(admin, group_id: int, name: str, ip: str) -> int:
    resp = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": ip})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def test_api_crud_validation_and_audit(admin, monkeypatch):
    use_engine(monkeypatch, reached(GW, DEST))
    audited: list[tuple[str, str]] = []

    async def _audit(category, action, **_kw):
        audited.append((category, action))

    monkeypatch.setattr(routes_pt, "_audit", _audit)
    created = admin.post(BASE, json={"name": "To DC", "target": DEST, "protocol": "udp", "max_hops": 12})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "unknown" and body["port"] == 33434 and body["hops"] == []
    assert body["hostname"] is None and body["created_by"] == "admin" and body["created_at"].endswith("Z")
    assert set(body) >= {"last_run_at", "last_rtt_ms", "last_hop_count", "last_error", "last_changed_at", "updated_at"}
    test_id = body["id"]

    assert admin.post(BASE, json={"name": "to dc", "target": DEST}).status_code == 409
    bad = admin.post(BASE, json={"name": "x", "target": DEST, "max_hops": 0})
    assert bad.status_code == 400 and "max_hops" in _message(bad)
    meta = admin.post(BASE, json={"name": "meta", "target": "169.254.169.254"})
    assert meta.status_code == 400 and "outbound address check" in _message(meta)
    assert admin.post(BASE, json={"name": "y", "target": DEST, "host_id": 99999}).status_code == 400

    updated = admin.put(f"{BASE}/{test_id}", json={"protocol": "icmp", "latency_warn_ms": 40})
    assert updated.status_code == 200 and updated.json()["port"] is None and updated.json()["latency_warn_ms"] == 40
    assert admin.put(f"{BASE}/9999", json={"max_hops": 3}).status_code == 404
    assert admin.put(f"{BASE}/{test_id}", json={"port": 53}).status_code == 400

    ran = admin.post(f"{BASE}/{test_id}/run")
    assert ran.status_code == 200 and ran.json()["status"] == "reached" and len(ran.json()["hops"]) == 2
    assert admin.post(f"{BASE}/9999/run").status_code == 404

    listed = admin.get(BASE).json()
    assert [t["name"] for t in listed["path_tests"]] == ["To DC"]
    assert isinstance(listed["supported"], bool) and isinstance(listed["unsupported_reason"], str)

    disabled = admin.put(f"{BASE}/{test_id}", json={"enabled": False}).json()
    assert disabled["status"] == "unknown"
    refused = admin.post(f"{BASE}/{test_id}/run")
    assert refused.status_code == 409 and "disabled" in _message(refused)

    assert admin.delete(f"{BASE}/{test_id}").status_code == 200
    assert admin.delete(f"{BASE}/{test_id}").status_code == 404
    assert audited == [
        ("monitoring", "path_test.created"),
        ("monitoring", "path_test.updated"),
        ("monitoring", "path_test.run"),
        ("monitoring", "path_test.updated"),
        ("monitoring", "path_test.deleted"),
    ]


def test_api_runs_and_changes_only(admin, monkeypatch):
    use_engine(monkeypatch, reached(GW, MID, DEST), reached(GW, OTHER, DEST))
    test_id = admin.post(BASE, json={"name": "chg", "target": DEST}).json()["id"]
    for _ in range(3):
        assert admin.post(f"{BASE}/{test_id}/run").status_code == 200
    runs = admin.get(f"{BASE}/{test_id}/runs").json()
    assert runs["path_test_id"] == test_id and runs["hours"] == 24 and len(runs["runs"]) == 3
    assert [r["changed"] for r in runs["runs"]] == [True, False, False]  # newest first
    assert set(runs["runs"][0]) == {"id", "started_at", "status", "hop_count", "rtt_ms", "changed", "path_hash", "hops"}
    only = admin.get(f"{BASE}/{test_id}/runs?hours=1&changes_only=true").json()
    assert len(only["runs"]) == 1 and only["hours"] == 1
    assert admin.get(f"{BASE}/{test_id}/runs?hours=721").status_code == 400
    assert admin.get(f"{BASE}/9999/runs").status_code == 404
    assert admin.get(BASE).json()["path_tests"][0]["last_changed_at"] is not None


def test_api_one_run(admin, monkeypatch):
    use_engine(monkeypatch, reached(GW, MID, DEST))
    test_id = admin.post(BASE, json={"name": "one-run", "target": DEST}).json()["id"]
    other_id = admin.post(BASE, json={"name": "other", "target": OTHER}).json()["id"]
    admin.post(f"{BASE}/{test_id}/run")
    listed = admin.get(f"{BASE}/{test_id}/runs").json()["runs"][0]
    assert admin.get(f"{BASE}/{test_id}/runs/{listed['id']}").json() == listed
    # An unknown run, and a run read through another test.
    for path in (f"{test_id}/runs/999999", f"{other_id}/runs/{listed['id']}"):
        assert admin.get(f"{BASE}/{path}").status_code == 404
    assert admin.get(f"{BASE}/9999/runs/{listed['id']}").status_code == 404


async def test_trace_sources_are_the_servers_and_the_pollers_addresses():
    from netcontrol.trace_source import trace_sources

    assert (await trace_sources([None]))(None) == ""  # not set: never guessed
    await db.set_software_settings({"connectivity_source_address": "192.0.2.50"})
    poller_id = await db.create_remote_poller("branch", "", "hash", "pfx", created_by="admin")
    other_id = await db.create_remote_poller("new", "", "hash2", "pfx", created_by="admin")
    await db.record_remote_poller_check_in(poller_id, address="198.51.100.7")
    source_of = await trace_sources([None, poller_id, other_id])
    assert [source_of(None), source_of(poller_id), source_of(other_id)] == ["192.0.2.50", "198.51.100.7", ""]


def test_api_names_the_trace_source(admin):
    admin.post(BASE, json={"name": "src", "target": DEST})
    assert admin.get(BASE).json()["path_tests"][0]["trace_source"] == ""
    saved = admin.put("/api/software/settings", json={"connectivity_source_address": "192.0.2.50"})
    assert saved.status_code == 200, saved.text
    assert admin.get(BASE).json()["path_tests"][0]["trace_source"] == "192.0.2.50"
    admin.post("/api/monitoring/probes", json={"name": "ping", "probe_type": "icmp", "target": DEST})
    assert admin.get("/api/monitoring/probes").json()["probes"][0]["trace_source"] == "192.0.2.50"


def test_api_supported_flag(admin, monkeypatch):
    monkeypatch.setattr(pt, "engine_support", lambda: (False, "Path tests need Linux."))
    body = admin.get(BASE).json()
    assert body == {"path_tests": [], "supported": False, "unsupported_reason": "Path tests need Linux."}


def test_api_permissions(admin):
    reader = user_client(admin, "pt-reader", features=["monitoring", "monitoring.write"])
    assert reader.get(BASE).status_code == 200
    assert reader.post(BASE, json={"name": "r", "target": DEST}).status_code == 403
    test_id = admin.post(BASE, json={"name": "perm", "target": DEST}).json()["id"]
    assert reader.put(f"{BASE}/{test_id}", json={"max_hops": 3}).status_code == 403
    assert reader.delete(f"{BASE}/{test_id}").status_code == 403
    assert reader.post(f"{BASE}/{test_id}/run").status_code == 403
    assert reader.get(f"{BASE}/{test_id}/runs").status_code == 200
    outsider = user_client(admin, "pt-outsider", features=["inventory"])
    assert outsider.get(BASE).status_code == 403
    assert outsider.get(f"{BASE}/{test_id}/runs").status_code == 403


def test_api_object_scope(admin):
    a, b = _group(admin, "pt-a"), _group(admin, "pt-b")
    host_a, host_b = _host(admin, a, "edge-a", "192.0.2.10"), _host(admin, b, "edge-b", "198.51.100.20")
    ids = {}
    for name, host in (("on-a", host_a), ("on-b", host_b), ("none", None)):
        resp = admin.post(BASE, json={"name": name, "target": DEST, "host_id": host})
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    assert admin.get(BASE).json()["path_tests"][1]["hostname"] == "edge-a"
    scoped = user_client(admin, "pt-scoped", features=["monitoring"], read_groups=[a])
    assert [t["name"] for t in scoped.get(BASE).json()["path_tests"]] == ["on-a"]
    assert scoped.get(f"{BASE}/{ids['on-a']}/runs").status_code == 200
    assert scoped.get(f"{BASE}/{ids['on-b']}/runs").status_code == 404
    assert scoped.get(f"{BASE}/{ids['none']}/runs").status_code == 404
    unknown = admin.get(f"{BASE}/9999/runs/1")
    for name in ("on-b", "none"):
        hidden = scoped.get(f"{BASE}/{ids[name]}/runs/1")
        assert (hidden.status_code, hidden.json()) == (404, unknown.json())


def test_api_object_scope_hides_hop_hosts_outside_scope(admin, monkeypatch):
    a, b = _group(admin, "pth-a"), _group(admin, "pth-b")
    host_a, host_b = _host(admin, a, "hop-a", "192.0.2.10"), _host(admin, b, "hop-b", "198.51.100.20")
    test_id = admin.post(BASE, json={"name": "through-b", "target": DEST, "host_id": host_a}).json()["id"]
    use_engine(monkeypatch, reached("192.0.2.10", "198.51.100.20", DEST))
    assert admin.post(f"{BASE}/{test_id}/run").status_code == 200

    def names(client) -> list[tuple]:
        listed = [(h["address"], h["host_id"], h["hostname"]) for h in client.get(BASE).json()["path_tests"][0]["hops"]]
        run = client.get(f"{BASE}/{test_id}/runs").json()["runs"][0]
        assert [(h["address"], h["host_id"], h["hostname"]) for h in run["hops"]] == listed
        assert client.get(f"{BASE}/{test_id}/runs/{run['id']}").json() == run
        return listed

    assert names(admin) == [("192.0.2.10", host_a, "hop-a"), ("198.51.100.20", host_b, "hop-b"), (DEST, None, None)]
    scoped = user_client(admin, "pth-scoped", features=["monitoring"], read_groups=[a])
    # The address is what the trace saw; the inventory host behind it is not the caller's to see.
    assert names(scoped) == [("192.0.2.10", host_a, "hop-a"), ("198.51.100.20", None, None), (DEST, None, None)]


def test_api_limit(admin, monkeypatch):
    monkeypatch.setattr(routes_pt, "MAX_PATH_TESTS", 1)
    assert admin.post(BASE, json={"name": "one", "target": DEST}).status_code == 201
    resp = admin.post(BASE, json={"name": "two", "target": DEST})
    assert resp.status_code == 400 and "At most 1" in _message(resp)


async def test_migration_0154_is_idempotent():
    import importlib

    await db.init_db()
    migration = importlib.import_module("routes.migrations.0154_path_tests")
    assert migration.VERSION == 154
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)
    finally:
        await conn.close()
    test = await _create(name="after migration")
    assert test["status"] == "unknown" and test["hops"] == []
