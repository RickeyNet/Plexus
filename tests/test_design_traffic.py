"""Design checks of which traffic must pass and which must never pass
(``netcontrol/design_traffic.py``), judged by path trace: traffic that must
pass and does, traffic that must never pass and does not, a violation of
each, and the traces that cannot be decided, which are never a pass. Most
tests hand the judge a trace as the path tracer returns it; the last ones
trace over a firewall and a router read from invented configurations. Every
name and address is invented."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from netcontrol import design_checks as dc, design_traffic as dt

from test_path_trace_asa import _asa_hosts

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
FRESH = NOW - timedelta(hours=1)
OLD = NOW - timedelta(days=10)

EDGE, CORE, FW = 1, 2, 3
HOSTS = {EDGE: {"hostname": "edge-01"}, CORE: {"hostname": "core-01"}, FW: {"hostname": "fw-01"}}
USERS, GUESTS, SERVERS = "192.0.2.0/25", "192.0.2.128/25", "198.51.100.0/24"
BRANCH = "meraki:9:mx"
READ = {host_id: {"route table": FRESH, "configuration": FRESH} for host_id in HOSTS}
FLOW = f"tcp/443 from {USERS} on edge-01 to {SERVERS} on core-01"
KEY = f"{EDGE}:{USERS}>{CORE}:{SERVERS}"
STALE = "last read 10 days ago"
DENY = "Rule 9 (deny ip any any) denies it"


# ── A map and the traces a tracer returns over it ────────────────────────────


def _row(host_id: int, cidr: str, kind: str = "svi") -> dict:
    return {"org_ref": -4, "node_id": str(host_id), "cidr": cidr, "kind": kind, "name": f"network {cidr}"}


class _Map:
    """What the judge reads of a path tracer: the subnet index, the
    forwarding block of each device, the nodes of the map and ``trace``,
    which answers ``answer`` (raised when it is an error)."""

    def __init__(self, answer: Any = None, *, generated_at: Any = FRESH) -> None:
        self.subnets = [
            _row(EDGE, USERS),
            _row(EDGE, GUESTS),
            # A static route points at a network elsewhere: it is no network of the device.
            _row(EDGE, "203.0.113.0/24", "static"),
            _row(CORE, SERVERS, "connected"),
        ]
        self.host_forwarding = {
            EDGE: {
                "interfaces": [
                    {"name": "Vlan10", "cidr": USERS, "zone": "users"},
                    {"name": "Vlan20", "cidr": GUESTS, "zone": "guest"},
                ]
            },
            CORE: {"interfaces": [{"name": "Ethernet1", "cidr": SERVERS, "zone": "servers"}]},
        }
        self.graph_of = {(-4, str(host_id)): host_id for host_id in HOSTS}
        self.refs_of = {BRANCH: [(9, "mx", "meraki")]}
        self.snapshots = {9: {"generated_at": generated_at}}
        self.answer = answer
        self.asked: list[tuple[str, str, dict]] = []

    def trace(self, source: str, destination: str, **asked: Any) -> dict:
        self.asked.append((source, destination, asked))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _item(stage: str, status: str, where: str, text: str) -> dict:
    return {"stage": stage, "status": status, "where": where, "text": text, "rule": None}


def _hop(node: Any, label: str, *items: dict) -> dict:
    statuses = [item["status"] for item in items]
    status = next((each for each in ("blocked", "unknown", "partial") if each in statuses), "ok")
    return {"node": node, "label": label, "in": "", "out": "", "status": status, "items": list(items)}


_ROUTED = _item("route", "ok", "Route table", "A route carries it")
_PERMIT = _item("acl", "ok", "ACL inside_in", "Rule 2 permits it")
_EDGE_HOP = _hop(EDGE, "edge-01", _ROUTED)
_CORE_HOP = _hop(CORE, "core-01", _ROUTED)
_NOT_TRACED = {"verdict": "unknown", "summary": "Not traced: the request does not reach the destination.", "hops": []}


def _direction(verdict: str, summary: str, *hops: dict) -> dict:
    return {"verdict": verdict, "summary": summary, "hops": list(hops), "ports": None}


def _trace(verdict: str, request: dict, reply: dict | None = None, summary: str = "") -> dict:
    return {
        "applies": True,
        "verdict": verdict,
        "summary": summary or request["summary"],
        "request": request,
        "reply": reply or _NOT_TRACED,
    }


def _allowed(middle: dict | None = None) -> dict:
    middle = middle or _hop(FW, "fw-01", _PERMIT, _ROUTED)
    there = _direction("allowed", "Every hop allows it.", _EDGE_HOP, middle, _CORE_HOP)
    back = _direction("allowed", "Every hop allows it.", _CORE_HOP, middle, _EDGE_HOP)
    return _trace("allowed", there, back)


def _stopped(verdict: str, stage: str, status: str, where: str, text: str) -> dict:
    """A request that ends at fw-01 on one item."""
    stopped = _hop(FW, "fw-01", _item(stage, status, where, text))
    return _trace(verdict, _direction(verdict, f"At fw-01, {where}: {text}", _EDGE_HOP, stopped))


def _blocked() -> dict:
    return _stopped("blocked", "acl", "blocked", "ACL inside_in", DENY)


def _undecided() -> dict:
    return _stopped("unknown", "acl", "unknown", "Access lists", "Access lists are not collected")


def _replies_blocked() -> dict:
    there = _allowed()["request"]
    back = _direction(
        "blocked", "Blocked at fw-01.", _CORE_HOP, _hop(FW, "fw-01", _item("acl", "blocked", "ACL dmz_in", DENY))
    )
    return _trace("blocked", there, back, "Replies: Blocked at fw-01.")


def _judged(
    kind: str,
    answer: Any,
    *,
    params: dict | None = None,
    read_at: dict | None = None,
    first: tuple[int, ...] = (EDGE,),
    second: tuple[int, ...] = (CORE,),
    world: _Map | None = None,
) -> tuple[list[dict], _Map]:
    """The results of a check of tcp/443 from the users' zone of ``first``
    to the networks of ``second``, over a tracer that answers ``answer``."""
    world = world or _Map(answer)
    settings = dc.clean_params(kind, {"protocol": "tcp", "port": 443, "from_zone": "users", **(params or {})})
    results, cut = dt.evaluate(
        kind,
        settings,
        {"first": first, "second": second},
        {"hosts": HOSTS, "read_at": READ if read_at is None else read_at},
        world,
        now=NOW,
        max_age_hours=48,
    )
    assert cut is False
    return results, world


def _one(kind: str, answer: Any, **more: Any) -> dict:
    [result] = _judged(kind, answer, **more)[0]
    assert (result["subject_key"], result["subject_kind"]) == (KEY, "path")
    return result


# ── The networks of a side ───────────────────────────────────────────────────


def test_a_side_is_the_networks_of_the_chosen_devices_narrowed_by_zone_and_by_network():
    networks = dt.device_networks(_Map())
    assert {host_id: [row["cidr"] for row in rows] for host_id, rows in networks.items()} == {
        EDGE: [USERS, GUESTS],
        CORE: [SERVERS],
    }
    assert [(row["zone"], row["port"]) for row in networks[EDGE]] == [("users", "Vlan10"), ("guest", "Vlan20")]

    def cidrs(zone: str = "", typed: tuple[str, ...] = (), hosts: tuple[int, ...] = (EDGE, CORE)) -> list:
        return [(row["host_id"], row["cidr"]) for row in dt.side(networks, hosts, zone, typed)]

    assert cidrs() == [(EDGE, USERS), (EDGE, GUESTS), (CORE, SERVERS)]
    # A zone is matched whatever its case; a device with no interface in it gives nothing.
    assert cidrs("Guest") == [(EDGE, GUESTS)] and cidrs("dmz") == []
    # A typed network keeps the networks inside it, and is traced itself where it is inside one.
    assert cidrs(typed=("192.0.2.0/24",)) == [(EDGE, USERS), (EDGE, GUESTS)]
    assert cidrs(typed=("192.0.2.0/26", "198.51.100.64/26")) == [(EDGE, "192.0.2.0/26"), (CORE, "198.51.100.64/26")]
    assert cidrs("users", ("198.51.100.0/24",)) == []
    assert cidrs(hosts=(FW,)) == []

    # A network is not traced to itself, nor to one that shares addresses with it.
    ours = dt.side(networks, (EDGE,), "", ())
    assert [(a["cidr"], b["cidr"]) for a, b in dt.pairs(ours, ours)] == [(USERS, GUESTS), (GUESTS, USERS)]
    assert dt.pairs(ours, dt.side(networks, (EDGE,), "", ("192.0.2.0/24",))) == dt.pairs(ours, ours)


def test_the_settings_of_a_traffic_check():
    assert dc.clean_params("traffic_denied", {}) == {
        "protocol": "",
        "port": None,
        "from_zone": "",
        "to_zone": "",
        "from_networks": [],
        "to_networks": [],
    }
    sent = {"protocol": "udp", "port": 53, "to_zone": " dmz ", "from_networks": ["192.0.2.7/25", "192.0.2.0/25"]}
    assert dc.clean_params("traffic_allowed", sent) == {
        "protocol": "udp",
        "port": 53,
        "from_zone": "",
        "to_zone": "dmz",
        "from_networks": [USERS],
        "to_networks": [],
    }
    for wrong, says in (
        ({"protocol": "gre"}, "tcp, udp or icmp"),
        ({"protocol": "icmp", "port": 8}, "Only tcp and udp"),
        ({"port": 443}, "Only tcp and udp"),
        ({"protocol": "tcp", "port": 0}, "1 to 65535"),
        ({"from_networks": "192.0.2.0/24"}, "list"),
        ({"to_networks": ["core-01"]}, "as a prefix"),
        ({"to_zone": 7}, "name of a zone"),
        # What must pass is said by the kind, never by a verdict in the settings.
        ({"verdict": "allowed"}, "not a setting"),
    ):
        with pytest.raises(ValueError, match=says):
            dc.clean_params("traffic_allowed", wrong)
    assert set(dt.KINDS) == set(dc.TRAFFIC_KINDS) <= set(dc.SECOND_SELECTION)


# ── Traffic that must pass ───────────────────────────────────────────────────


def test_traffic_that_must_pass_and_does_names_the_path_and_the_device_that_allows_it():
    results, world = _judged("traffic_allowed", _allowed())
    [result] = results
    assert world.asked == [
        (
            USERS,
            SERVERS,
            {"source_node": EDGE, "destination_node": CORE, "protocol": "tcp", "port": 443, "place_user": False},
        )
    ]
    assert (result["result"], result["difference"]) == ("pass", "")
    assert result["summary"] == f"{FLOW} passes: edge-01 → fw-01 → core-01; allowed by fw-01 (ACL inside_in)."
    # The device in between is a device of the subject, with when it was read.
    assert result["host_ids"] == [EDGE, CORE, FW]
    source, destination, hop = result["values"]["ends"]
    assert (source["device"], source["port"], source["value"]) == (
        "edge-01",
        "Vlan10",
        {"role": "source", "network": USERS, "zone": "users"},
    )
    assert (destination["device"], destination["value"]["role"]) == ("core-01", "destination")
    assert (hop["device"], hop["value"], hop["reason"]) == ("fw-01", {"role": "hop"}, "") and hop["read_at"]
    assert [each["device"] for each in result["values"]["path"]] == ["edge-01", "fw-01", "core-01"]
    assert [each["host_id"] for each in result["values"]["reply_path"]] == [CORE, FW, EDGE]
    assert (result["values"]["traffic"], result["values"]["verdict"]) == ("tcp/443", "allowed")


def test_traffic_that_must_pass_and_is_blocked_fails_and_names_the_device_that_blocks_it():
    result = _one("traffic_allowed", _blocked())
    assert (result["result"], result["difference"]) == ("fail", "blocked:fw-01")
    assert result["summary"] == f"{FLOW} does not pass: fw-01 blocks it (ACL inside_in: {DENY})"
    assert result["host_ids"] == [EDGE, CORE, FW]
    assert result["values"]["path"][-1] == {
        "device": "fw-01",
        "host_id": FW,
        "in": "",
        "out": "",
        "status": "blocked",
        "decided": f"ACL inside_in: {DENY}",
    }


def test_traffic_that_must_pass_fails_with_no_route_a_link_down_blocked_replies_or_a_part_blocked():
    no_route = _one("traffic_allowed", _stopped("unreachable", "route", "blocked", "Route table", "No route"))
    assert (no_route["result"], no_route["difference"]) == ("fail", "no_path:fw-01")
    assert no_route["summary"] == f"{FLOW} does not pass: no path at fw-01 (Route table: No route)"
    # A link that is down now carries nothing now.
    down = _one("traffic_allowed", _stopped("unreachable", "link", "blocked", "Link to core-01", "The link is down"))
    assert (down["result"], down["difference"]) == ("fail", "no_path:fw-01")

    replies = _one("traffic_allowed", _replies_blocked())
    assert (replies["result"], replies["difference"]) == ("fail", "blocked:fw-01")
    assert replies["summary"] == f"The replies of {FLOW} do not pass: fw-01 blocks it (ACL dmz_in: {DENY})"

    part = _hop(FW, "fw-01", _item("acl", "partial", "ACL inside_in", "Rule 4 denies part of the source"))
    there = _direction("partial", "Allowed in part. fw-01, ACL inside_in.", _EDGE_HOP, part, _CORE_HOP)
    partly = _one("traffic_allowed", _trace("partial", there, _allowed()["reply"]))
    assert (partly["result"], partly["difference"]) == ("fail", "in_part:edge-01 → fw-01 → core-01")
    assert partly["summary"] == f"{FLOW} passes only in part: Allowed in part. fw-01, ACL inside_in."


# ── Traffic that must never pass ─────────────────────────────────────────────


def test_traffic_that_must_never_pass_and_is_blocked_passes_and_names_the_device_that_blocks_it():
    result = _one("traffic_denied", _blocked())
    assert (result["result"], result["difference"]) == ("pass", "")
    assert result["summary"] == f"{FLOW} does not pass: fw-01 blocks it (ACL inside_in: {DENY})"
    assert result["host_ids"] == [EDGE, CORE, FW]
    # No route to the network is as good: nothing carries the traffic there.
    no_route = _one("traffic_denied", _stopped("unreachable", "route", "blocked", "Route table", "No route"))
    assert no_route["result"] == "pass"
    assert no_route["summary"] == f"{FLOW} does not pass: no path at fw-01 (Route table: No route)"


def test_traffic_that_must_never_pass_and_does_fails_and_names_the_path_and_the_device_that_allows_it():
    result = _one("traffic_denied", _allowed())
    assert (result["result"], result["difference"]) == ("fail", "passes:edge-01 → fw-01 → core-01")
    assert result["summary"] == f"{FLOW} passes: edge-01 → fw-01 → core-01; allowed by fw-01 (ACL inside_in)"
    assert result["host_ids"] == [EDGE, CORE, FW]
    # Traffic that arrives is a failure even when its replies never come back.
    one_way = _one("traffic_denied", _replies_blocked())
    assert (one_way["result"], one_way["difference"]) == ("fail", "passes:edge-01 → fw-01 → core-01")
    # A path no device filters says so.
    plain = _one("traffic_denied", _allowed(_hop(FW, "fw-01", _ROUTED)))
    assert plain["summary"].endswith("edge-01 → fw-01 → core-01; no device of the path filters it")
    # Part of it getting through is a failure too.
    part = _hop(FW, "fw-01", _item("acl", "partial", "ACL inside_in", "Rule 4 permits part of the source"))
    there = _direction("partial", "Allowed in part. fw-01, ACL inside_in.", _EDGE_HOP, part, _CORE_HOP)
    partly = _one("traffic_denied", _trace("partial", there, _allowed()["reply"]))
    assert (partly["result"], partly["difference"]) == ("fail", "in_part:edge-01 → fw-01 → core-01")


# ── A trace that cannot be decided is never a pass ───────────────────────────


@pytest.mark.parametrize("kind", dt.KINDS)
def test_a_trace_that_cannot_be_decided_is_not_read_whatever_must_happen(kind):
    result = _one(kind, _undecided())
    assert (result["result"], result["difference"]) == ("not_read", "")
    assert result["summary"] == "At fw-01, Access lists: Access lists are not collected"
    assert result["values"]["verdict"] == "unknown" and result["values"]["path"][-1]["status"] == "unknown"

    # A flow the tracer refuses, in its own words.
    refused = _one(kind, ValueError("source and destination must both be IPv4 or both be IPv6"))
    assert refused["result"] == "not_read" and refused["summary"].startswith("source and destination must both")
    assert refused["values"]["path"] == [] and refused["host_ids"] == [EDGE, CORE]

    # An end the tracer could not place: nothing was walked.
    nowhere = {**_trace("unknown", _direction("unknown", "Not traced.")), "summary": "No place to start."}
    assert _one(kind, nowhere)["result"] == "not_read" and _one(kind, nowhere)["summary"] == "No place to start."


@pytest.mark.parametrize("kind", dt.KINDS)
@pytest.mark.parametrize("answer", [_allowed, _blocked])
def test_a_device_of_the_path_read_too_long_ago_decides_nothing(kind, answer):
    """Neither a pass nor a failure rests on a route table or a
    configuration older than the check accepts, whatever the trace says."""
    for what in ("route table", "configuration"):
        result = _one(kind, answer(), read_at={**READ, FW: {**READ[FW], what: OLD}})
        assert (result["result"], result["difference"]) == ("not_read", "")
        assert result["summary"] == f"fw-01: its {what} was {STALE}"
        assert [end["reason"] for end in result["values"]["ends"]] == ["", "", f"its {what} was {STALE}"]
    # The device the traffic starts at counts as well.
    source = _one(kind, answer(), read_at={**READ, EDGE: {"route table": OLD, "configuration": None}})
    assert source["result"] == "not_read" and source["summary"] == f"edge-01: its route table was {STALE}"
    # A device with neither has no age of its own: the trace says what is not known there.
    assert _one(kind, answer(), read_at={})["result"] in ("pass", "fail")


def test_what_else_is_not_decided():
    # The replies of traffic that must pass were not traced.
    there = _allowed()["request"]
    silent = _direction("unknown", "Not traced: where the replies go is not known.")
    unanswered = _one("traffic_allowed", _trace("allowed", there, silent))
    assert unanswered["result"] == "not_read"
    assert (
        unanswered["summary"]
        == f"The replies of {FLOW} were not decided: Not traced: where the replies go is not known."
    )

    # Traffic that must never pass and stops at a link that is down: nothing forbids it.
    down = _stopped("unreachable", "link", "blocked", "Link to core-01", "The link is down")
    stopped = _one("traffic_denied", down)
    assert stopped["result"] == "not_read" and "the way on is down now" in stopped["summary"]

    # More equal-cost paths than were followed: one not walked could let it through.
    many = _blocked()
    many["request"]["summary"] += " Equal-cost paths followed: 8 (8 blocked). At least 2 more were not followed."
    unfollowed = _one("traffic_denied", many)
    assert unfollowed["result"] == "not_read" and "more equal-cost paths than were followed" in unfollowed["summary"]

    # A device that is not on the map is traced from nowhere: no trace is asked for.
    world = _Map(_allowed())
    del world.graph_of[(-4, str(CORE))]
    [lost] = _judged("traffic_allowed", None, world=world)[0]
    assert lost["result"] == "not_read" and lost["summary"].startswith("core-01: it is not on the map")
    assert world.asked == []


def test_a_chosen_device_with_no_collected_network_has_a_result_of_its_own():
    results, world = _judged("traffic_denied", _blocked(), second=(CORE, FW))
    by_key = {result["subject_key"]: result for result in results}
    assert set(by_key) == {KEY, f"device:{FW}"} and len(world.asked) == 1
    alone = by_key[f"device:{FW}"]
    assert (alone["result"], alone["subject_kind"], alone["host_ids"]) == ("not_read", "device", [FW])
    assert alone["summary"].startswith("fw-01: its networks are not known")
    # With no network on one side there is no pair, and nothing is traced.
    results, world = _judged("traffic_allowed", _allowed(), params={"to_zone": "dmz"})
    assert results == [] and world.asked == []


def test_a_path_over_a_device_that_is_no_inventory_device():
    over = _allowed(_hop(BRANCH, "branch-mx", _ROUTED))
    result = _one("traffic_allowed", over)
    # No account limited to some inventory groups may read the device the summary names.
    assert result["result"] == "pass" and result["host_ids"] == [dt.OUTSIDE_INVENTORY, EDGE, CORE]
    assert result["values"]["path"][1] == {
        "device": "branch-mx",
        "host_id": None,
        "in": "",
        "out": "",
        "status": "ok",
        "decided": "",
    }
    # Its source collected too long ago decides nothing either.
    stale = _one("traffic_allowed", over, world=_Map(over, generated_at=OLD.isoformat()))
    assert stale["result"] == "not_read" and stale["summary"] == f"branch-mx: its source was {STALE}"


def test_pairs_beyond_the_limit_are_left_out_and_said(monkeypatch):
    monkeypatch.setattr(dt, "MAX_PAIRS", 1)
    settings = dc.clean_params("traffic_allowed", {})
    data = {"hosts": HOSTS, "read_at": READ}
    results, cut = dt.evaluate(
        "traffic_allowed",
        settings,
        {"first": [EDGE], "second": [CORE]},
        data,
        _Map(_allowed()),
        now=NOW,
        max_age_hours=48,
    )
    assert [result["subject_key"] for result in results] == [KEY] and cut is True
    assert "any traffic from" in results[0]["summary"]
    with pytest.raises(KeyError):
        dt.evaluate("default_route", {}, {}, data, _Map(), now=NOW, max_age_hours=48)


# ── Judged by the path trace itself ──────────────────────────────────────────

ASA, ROUTER = 7, 8
INSIDE, PARTNER = "10.1.0.0/24", "172.16.5.0/24"


def _traced(kind: str, port: int, *, outbound: bool = True) -> dict:
    """One check over the firewall ``edge-fw1`` and the router ``edge-rtr1``
    of ``test_path_trace_asa``: tcp/``port`` between the firewall's inside
    zone and the router's partner network, outbound or the other way."""
    inside, partner = {"zone": "inside"}, {"networks": [PARTNER]}
    first, second = (inside, partner) if outbound else (partner, inside)
    sent = {"protocol": "tcp", "port": port}
    sent.update({f"from_{name}": value for name, value in first.items()})
    sent.update({f"to_{name}": value for name, value in second.items()})
    hosts = {ASA: {"hostname": "edge-fw1"}, ROUTER: {"hostname": "edge-rtr1"}}
    selections = {"first": [ASA if outbound else ROUTER], "second": [ROUTER if outbound else ASA]}
    results, cut = dt.evaluate(
        kind,
        dc.clean_params(kind, sent),
        selections,
        {"hosts": hosts, "read_at": {}},
        _asa_hosts(),
        now=NOW,
        max_age_hours=48,
    )
    [result] = results
    assert cut is False and result["subject_kind"] == "path" and result["host_ids"] == [ASA, ROUTER]
    assert {end["value"]["network"] for end in result["values"]["ends"]} == {INSIDE, PARTNER}
    return result


def test_the_path_trace_judges_what_must_pass_and_what_must_never_pass():
    # Inside to the partner on 443: the firewall's inbound list permits it and the replies come back.
    out = _traced("traffic_allowed", 443)
    assert out["result"] == "pass", out["summary"]
    assert "passes: edge-fw1 → edge-rtr1; allowed by edge-fw1 (" in out["summary"]
    assert out["subject_key"] == f"{ASA}:{INSIDE}>{ROUTER}:{PARTNER}"
    # The same traffic, when it must never pass, is a failure that names the path and who allows it.
    leak = _traced("traffic_denied", 443)
    assert (leak["result"], leak["difference"]) == ("fail", "passes:edge-fw1 → edge-rtr1")
    assert "allowed by edge-fw1 (" in leak["summary"]

    # The partner to inside on 22: the outside list's default denies it at the firewall.
    kept_out = _traced("traffic_denied", 22, outbound=False)
    assert kept_out["result"] == "pass", kept_out["summary"]
    assert "does not pass: edge-fw1 blocks it (ACL outside_in" in kept_out["summary"]
    # The same traffic, when it must pass, is a failure that names the device that blocks it.
    cut_off = _traced("traffic_allowed", 22, outbound=False)
    assert (cut_off["result"], cut_off["difference"]) == ("fail", "blocked:edge-fw1")
    assert [hop["device"] for hop in cut_off["values"]["path"]] == ["edge-rtr1", "edge-fw1"]

    # 8443 meets a rule that names an object group the configuration does not define: the trace
    # cannot be decided, which is neither a pass nor a failure, whatever must happen.
    for kind in dt.KINDS:
        unknown = _traced(kind, 8443)
        assert (unknown["result"], unknown["difference"]) == ("not_read", ""), unknown["summary"]
        assert "MISSING-NETS" in unknown["summary"]
