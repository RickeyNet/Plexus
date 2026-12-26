"""Port sets of a path trace: which ports of which protocol a rule set lets
through (``netcontrol.integrations.pathtrace.ports``)."""

from __future__ import annotations

import pytest
from netcontrol.integrations.meraki.forwarding import exception, interface, new_block, policy_set, route, rule
from netcontrol.integrations.meraki.unified import merge_meraki_into_graph
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.ports import (
    BLOCKED,
    FULL,
    NONE,
    OK,
    PART,
    PARTIAL,
    UNKNOWN,
    Asked,
    Match,
    Shares,
    allow_list,
    combine,
    first_match,
    from_json,
    status_of,
    to_json,
    uniform,
)

ANY = Asked("")
TCP = Asked("tcp")


def _m(protocol: str, ports, action: str, cover: int = FULL, **kw) -> Match:
    return Match(cover=cover, protocol=protocol, ports=ports, action=action, **kw)


# ── Rendering ────────────────────────────────────────────────────────────────


def test_uniform_sets_render_any_and_none():
    assert to_json(uniform(OK, ANY)) == {
        "allowed": {"tcp": "any", "udp": "any", "icmp": "any"},
        "partial": {},
        "unknown": {},
        "text": "allowed tcp any · udp any · icmp",
    }
    unknown = to_json(uniform(UNKNOWN, ANY))
    assert unknown["allowed"] == {} and unknown["text"] == "allowed none; not decided tcp any · udp any · icmp"
    assert to_json(uniform(BLOCKED, ANY)) == {"allowed": {}, "partial": {}, "unknown": {}, "text": "allowed none"}


def test_port_lists_are_sorted_and_merged():
    rules = [_m("tcp", "8000-8080", "allow"), _m("tcp", "443, 80", "allow"), _m("tcp", "81-90,91", "allow")]
    found = to_json(first_match(rules, ANY, "deny"))
    assert found["allowed"] == {"tcp": "80-91, 443, 8000-8080"}
    assert found["text"] == "allowed tcp 80-91, 443, 8000-8080"
    # A list that covers every port but 0 is any.
    assert to_json(first_match([_m("udp", "1-65535", "allow")], ANY, "deny"))["allowed"] == {"udp": "any"}


def test_a_single_asked_port_renders_as_that_port():
    asked = Asked("tcp", (443, 443))
    assert to_json(first_match([_m("tcp", "80,443", "allow")], asked, "deny"))["allowed"] == {"tcp": "443"}
    assert to_json(first_match([_m("tcp", "80", "allow")], asked, "deny"))["text"] == "allowed none"


# ── Ordered rule sets ────────────────────────────────────────────────────────


def test_first_match_decides_each_port_by_the_first_rule_that_covers_it():
    rules = [
        _m("tcp", "22", "deny"),
        _m("tcp", "1-1023", "allow"),
        _m("udp", "53", "allow"),
        _m("icmp", "any", "deny"),
    ]
    found = first_match(rules, ANY, "deny")
    assert status_of(found, "tcp", 22) == BLOCKED and status_of(found, "tcp", 80) == OK
    assert status_of(found, "tcp", 1024) == BLOCKED and status_of(found, "udp", 53) == OK
    assert status_of(found, "icmp") == BLOCKED
    assert to_json(found)["text"] == "allowed tcp 1-21, 23-1023 · udp 53"


def test_monitor_rules_log_and_let_later_rules_decide():
    found = first_match([_m("any", None, "monitor"), _m("tcp", "443", "allow")], TCP, "deny")
    assert to_json(found)["allowed"] == {"tcp": "443"}


def test_an_unresolved_rule_makes_only_its_own_ports_unknown():
    rules = [_m("tcp", "8080", "deny", unresolved=True), _m("tcp", "1-9000", "allow")]
    found = to_json(first_match(rules, TCP, "deny"))
    assert found["unknown"] == {"tcp": "8080"}
    assert found["allowed"] == {"tcp": "1-8079, 8081-9000"}
    assert found["text"] == "allowed tcp 1-8079, 8081-9000; not decided tcp 8080"
    # Allowed whether it matches or not, there is nothing it leaves open.
    rules = [_m("tcp", "8080", "allow", unresolved=True), _m("tcp", "1-9000", "allow")]
    assert to_json(first_match(rules, TCP, "deny"))["text"] == "allowed tcp 1-9000"


def test_port_0_is_never_listed_alone():
    # No traffic has it: a rule for ports 1-65535 is one for every port.
    assert to_json(first_match([_m("tcp", "1-65535", "deny")], TCP, "allow"))["text"] == "allowed none"
    low = first_match([_m("udp", "1-1023", "deny")], ANY, "allow")
    assert to_json(low)["allowed"] == {"tcp": "any", "udp": "1024-65535", "icmp": "any"}
    out = _m("tcp", None, "allow", exceptions=(_m("tcp", "1-1023", ""),))
    assert to_json(first_match([out], TCP, "deny"))["allowed"] == {"tcp": "1024-65535"}


def test_an_action_plexus_cannot_evaluate_is_unknown():
    assert to_json(first_match([_m("tcp", "443", "prompt")], TCP, "deny"))["unknown"] == {"tcp": "443"}


def test_a_rule_covering_part_of_the_addresses_makes_the_other_way_partial():
    rules = [_m("tcp", "80", "allow", cover=PART), _m("any", None, "deny")]
    found = to_json(first_match(rules, ANY, "allow"))
    assert found == {
        "allowed": {},
        "partial": {"tcp": "80"},
        "unknown": {},
        "text": "allowed none; in part tcp 80",
    }
    # The same way as what decides changes nothing.
    same = [_m("tcp", "80", "deny", cover=PART), _m("tcp", None, "deny")]
    assert to_json(first_match(same, TCP, "allow"))["partial"] == {}


def test_an_exception_leaves_its_ports_to_the_rules_after_it():
    web, high = _m("tcp", "80,443", ""), _m("tcp", "1024-65535", "", unresolved=True)
    block = _m("any", None, "deny", exceptions=(web, high))
    found = first_match([block, _m("any", None, "allow")], TCP, "deny")
    assert to_json(found)["allowed"] == {"tcp": "80, 443"}
    # An exception that may apply leaves its ports open, on the rule that has it.
    assert to_json(found)["unknown"] == {"tcp": "1024-65535"}
    assert status_of(found, "tcp", 22) == BLOCKED
    # An exception for part of the addresses: the rule still decides the rest of them.
    some = _m("tcp", "443", "", cover=PART)
    partly = first_match([_m("any", None, "deny", exceptions=(some,)), _m("any", None, "allow")], TCP, "deny")
    assert (status_of(partly, "tcp", 443), status_of(partly, "tcp", 80)) == (PARTIAL, BLOCKED)
    # An exception for another protocol takes nothing out.
    other = first_match([_m("any", None, "deny", exceptions=(_m("udp", "53", ""),))], TCP, "allow")
    assert status_of(other, "tcp", 53) == BLOCKED


def test_a_later_rule_has_no_share_of_the_ports_an_earlier_one_decides():
    shares = Shares(TCP)
    shares.take(_m("tcp", "443", "deny"))
    shares.take(_m("tcp", "443", "allow"))
    found = shares.close("deny")
    assert (found.against, found.along, found.rest, found.status) == ((), (0,), True, BLOCKED)

    # Between them two rules decide it all, whatever the default (port 0 is none).
    shares = Shares(TCP)
    shares.take(_m("tcp", "1-1023", "deny"))
    assert not shares.done
    shares.take(_m("any", "1024-65535", "allow"))
    assert shares.done
    found = shares.close("deny")
    assert (found.against, found.along, found.rest, found.status) == ((1,), (0,), False, PARTIAL)

    # A rule for part of the addresses leaves its ports to the rules after it.
    shares = Shares(TCP)
    shares.take(_m("tcp", "443", "deny", cover=PART))
    shares.take(_m("tcp", "443", "allow"))
    assert shares.close("deny").status == PARTIAL

    # Any traffic is more than what has ports: a rule that names some leaves the rest.
    shares = Shares(ANY)
    shares.take(_m("any", None, "allow", other_ports="1024-65535"))
    assert not shares.done and shares.close("deny").status == PARTIAL


def test_a_rule_that_may_not_match_counts_only_where_it_matters():
    def closed(asked: Asked, action: str, *rules: Match) -> tuple[tuple[int, ...], tuple[int, ...], str]:
        shares = Shares(asked)
        for each in rules:
            shares.take(each)
        found = shares.close(action)
        return found.may, found.idle, found.status

    maybe = _m("tcp", "443", "deny", unresolved=True)
    assert closed(TCP, "deny", maybe) == ((), (0,), BLOCKED)
    assert closed(TCP, "allow", maybe) == ((0,), (), PARTIAL)
    # What it may decide is all that is asked about: nothing is certain.
    https = Asked("tcp", (443, 443))
    assert closed(https, "allow", maybe) == ((0,), (), UNKNOWN)

    # Only what comes after it counts: here it is denied whether rule 1 matches or not.
    assert closed(https, "allow", maybe, _m("any", None, "deny")) == ((), (0,), BLOCKED)
    # Rule 0 allows what rule 1 may deny otherwise, so both matter; rule 2 has nothing left to decide.
    allows, denies = _m("tcp", "443", "allow", unresolved=True), _m("tcp", None, "deny", unresolved=True)
    assert closed(https, "allow", allows, denies) == ((0, 1), (), UNKNOWN)
    done = (_m("tcp", "443", "allow"), denies, _m("tcp", "443", "deny"))
    assert closed(https, "deny", *done) == ((), (), OK)
    # Allowed either way, but past the rule set that comes next or not.
    assert closed(https, "allow", _m("tcp", "443", "fastpath", unresolved=True)) == ((0,), (), OK)
    # What a rule does is not known: never the same as anything.
    assert closed(TCP, "", _m("tcp", "443", "", unresolved=True)) == ((0,), (), UNKNOWN)

    # One for part of the addresses leaves the rest of them to what follows.
    some = _m("tcp", "443", "deny", cover=PART, unresolved=True)
    assert closed(https, "allow", some) == ((0,), (), PARTIAL)
    assert closed(https, "deny", some, _m("tcp", "443", "allow", cover=PART)) == ((0,), (), UNKNOWN)


def test_the_exceptions_of_a_rule_are_read_against_what_the_rule_would_decide():
    https, high = _m("tcp", "443", ""), _m("tcp", "1024-65535", "", unresolved=True)
    found = Shares(TCP).excepted(_m("tcp", "443", "deny", exceptions=(high, https)))
    assert (found.all, found.by, found.doubted) == (True, (1,), ())
    # Two that share it out take all of it out between them.
    web = Shares(TCP).excepted(_m("tcp", "80,443", "deny", exceptions=(https, _m("any", "80", ""))))
    assert (web.all, web.by) == (True, (0, 1))
    found = Shares(TCP).excepted(_m("any", None, "deny", exceptions=(https, high)))
    assert (found.all, found.part, found.by, found.doubted) == (False, True, (0,), (1,))
    # One for ports the rule does not cover, or an earlier rule decides, does nothing.
    shares = Shares(TCP)
    shares.take(_m("tcp", "443", "allow"))
    found = shares.excepted(_m("any", None, "deny", exceptions=(https, _m("udp", "53", ""))))
    assert (found.all, found.part, found.by, found.doubted) == (False, False, (), ())
    shares.take(_m("tcp", "1024-65535", "allow"))
    assert shares.excepted(_m("any", None, "deny", exceptions=(high,))).doubted == ()


def test_the_default_action_decides_what_no_rule_covers():
    rules = [_m("tcp", "22", "deny")]
    assert to_json(first_match(rules, TCP, "allow"))["allowed"] == {"tcp": "0-21, 23-65535"}
    assert to_json(first_match(rules, TCP, "unknown"))["unknown"] == {"tcp": "0-21, 23-65535"}
    cut = to_json(first_match([_m("tcp", "443", "allow")], ANY, "deny", complete=False))
    assert cut["allowed"] == {"tcp": "443"}
    assert cut["unknown"] == {"tcp": "0-442, 444-65535", "udp": "any", "icmp": "any"}


def test_ports_and_protocols_the_rule_cannot_be_read_on():
    # A service name: every port, covered in part.
    found = first_match([_m("tcp", "https", "allow"), _m("any", None, "deny")], TCP, "allow")
    assert to_json(found)["partial"] == {"tcp": "any"}
    # ICMP has no ports; numbered protocols are read.
    found = first_match([_m("1", "443", "allow"), _m("6", "22", "allow")], ANY, "deny")
    assert to_json(found)["allowed"] == {"tcp": "22", "icmp": "any"}


def test_the_other_side_ports_narrow_the_cover():
    asked = Asked("tcp", None, (1024, 65535))
    rules = [_m("tcp", "443", "allow", other_ports="1024-65535"), _m("tcp", "80", "allow", other_ports="53")]
    assert to_json(first_match(rules, asked, "deny"))["allowed"] == {"tcp": "443"}
    partly = first_match([_m("tcp", "80", "allow", other_ports="2000-3000"), _m("any", None, "deny")], asked, "deny")
    assert to_json(partly)["partial"] == {"tcp": "80"}


# ── Allow lists, combining ───────────────────────────────────────────────────


def test_allow_list_is_a_union_of_allows():
    rules = [
        _m("tcp", (443, 443), "allow"),
        _m("tcp", (22, None), "allow", cover=PART),
        _m("udp", (None, None), "allow"),
    ]
    found = to_json(allow_list(rules, ANY))
    assert found["allowed"] == {"tcp": "443", "udp": "any"}
    assert found["partial"] == {"tcp": "22"}
    assert found["unknown"] == {}
    missing = to_json(allow_list([_m("tcp", (443, 443), "allow", cover=NONE)], TCP, missing=True))
    assert missing["unknown"] == {"tcp": "any"} and missing["allowed"] == {}


def test_combine_keeps_the_worst_status_of_each_port():
    allow_web = first_match([_m("tcp", "80,443", "allow")], TCP, "deny")
    some_unknown = first_match([_m("tcp", "443", "allow"), _m("tcp", "80", "prompt")], TCP, "allow")
    found = to_json(combine(allow_web, some_unknown))
    assert found["allowed"] == {"tcp": "443"} and found["unknown"] == {"tcp": "80"}
    assert to_json(combine(uniform(PARTIAL, ANY), uniform(OK, ANY)))["partial"] == {
        "tcp": "any",
        "udp": "any",
        "icmp": "any",
    }


def test_json_reads_back_over_the_ports_asked():
    found = first_match([_m("tcp", "22", "deny"), _m("tcp", "1-1023", "allow")], ANY, "unknown")
    assert to_json(from_json(to_json(found), ANY)) == to_json(found)
    # One port asked about: a NAT may have changed the port a later rule set saw.
    asked = Asked("tcp", (8080, 8080))
    translated = to_json(first_match([_m("tcp", "80", "allow")], Asked("tcp", (80, 80)), "deny"))
    assert status_of(from_json(translated, asked), "tcp", 8080) == OK


# ── Agreement with the tracer ────────────────────────────────────────────────


def _tracer(l3: list[dict], *, default: str = "allow", complete: bool = True) -> Tracer:
    block = new_block()
    for name, ip, cidr in (("VLAN 10", "10.1.10.1", "10.1.10.0/24"), ("VLAN 20", "10.1.20.1", "10.1.20.0/24")):
        block["interfaces"].append(interface(name, "vlan", ip=ip, cidr=cidr))
        block["routes"].append(route(cidr, "connected", interface=name, source=f"Connected {name}"))
    block["policies"] = [
        policy_set("Layer 3 firewall rules", "firewall", "lan_in", l3, default=default, complete=complete)
    ]
    node = {
        "id": "d:MX",
        "kind": "appliance",
        "site": "S",
        "label": "Branch MX",
        "status": "online",
        "x": 0.0,
        "y": 0.0,
        "sections": [],
        "forwarding": block,
    }
    snapshots = {
        1: {
            "org": {"name": "Acme"},
            "provider": "meraki",
            "sites": [{"id": "S", "name": "Branch"}],
            "nodes": [node],
            "edges": [],
        }
    }
    nodes: dict = {}
    edges: list = []
    merge_meraki_into_graph(
        nodes, edges, list(snapshots.items()), host_node=lambda _id: None, resolve_external=lambda _n, _i: None
    )
    subnets = [{"org_ref": 1, "node_id": "d:MX", "cidr": c} for c in ("10.1.10.0/24", "10.1.20.0/24")]
    return Tracer({"nodes": list(nodes.values()), "edges": edges}, snapshots, {}, {}, subnets)


def _l3(result: dict) -> dict:
    """The item that carries the rule set's decision (after any monitor rule's)."""
    found = [i for i in result["request"]["hops"][0]["items"] if i["where"] == "Layer 3 firewall rules"]
    assert all("ports" not in i for i in found[:-1])
    return found[-1]


def _left(name: str, services: list[tuple[str, str]] | None, **matches) -> dict:
    """An exception of a rule: any address of any end unless given."""
    return exception(name, f"exception {name}", services, {"src": ["any"], "dst": ["any"], "unresolved": [], **matches})


_RULE_SETS = {
    "web and no ssh": (
        [
            rule(1, "deny", protocol="tcp", dst=["10.0.0.0/8"], dst_ports="22"),
            rule(2, "allow", protocol="tcp", dst_ports="80,443"),
            rule(3, "deny", protocol="udp"),
            rule(4, "allow", comment="Default rule"),
        ],
        "allow",
        True,
    ),
    "part of the source": (
        [
            rule(1, "allow", protocol="tcp", src=["10.1.10.0/25"], dst_ports="443"),
            rule(2, "deny", protocol="tcp", src=["10.1.10.128/25"], dst_ports="1000-2000"),
            rule(3, "allow", protocol="tcp", dst_ports="1-1023"),
            rule(4, "allow", protocol="icmp", src=["10.1.10.0/25"]),
        ],
        "deny",
        True,
    ),
    "exceptions": (
        [
            rule(1, "deny", protocol="tcp", exceptions=[_left("web", [("tcp", "80,443"), ("udp", "53")])]),
            rule(2, "deny", protocol="udp", exceptions=[_left("some hosts", None, src=["10.1.10.0/25"])]),
            rule(3, "deny", protocol="icmp", exceptions=[_left("half", None, src=["10.1.10.128/25"])]),
            rule(4, "allow", protocol="tcp", dst_ports="22-443", exceptions=[_left("H", None, unresolved=["host H"])]),
            rule(5, "allow", comment="Default rule"),
        ],
        "deny",
        True,
    ),
    "exceptions of rules that allow": (
        [
            rule(1, "monitor", exceptions=[_left("web", [("tcp", "443")])]),
            rule(2, "allow", exceptions=[_left("high", [("tcp", "1024-65535")]), _left("dns", [("any", "53")])]),
            rule(3, "allow", protocol="udp", exceptions=[_left("maybe", [("udp", "53")], unresolved=["host H"])]),
        ],
        "deny",
        True,
    ),
    "ports an earlier rule decides": (
        [
            rule(1, "deny", protocol="tcp", dst_ports="443"),
            rule(2, "allow", protocol="tcp", dst_ports="80,443", exceptions=[_left("web", [("tcp", "80")])]),
            rule(3, "allow", protocol="udp", dst_ports="0-1023"),
            rule(4, "allow", protocol="udp", dst_ports="1024-65535"),
            rule(5, "deny", unresolved=["application HTTP"]),
        ],
        "deny",
        True,
    ),
    "rules that may apply to all of it": (
        [
            rule(1, "allow", unresolved=["application HTTP"]),
            rule(2, "deny", protocol="tcp", dst_ports="22,443", unresolved=["host H"]),
            rule(3, "allow", protocol="tcp", dst_ports="1-1023"),
            rule(4, "allow", protocol="udp", src=["10.1.10.0/25"], unresolved=["host H"]),
            rule(5, "deny", protocol="udp", dst_ports="53"),
            rule(6, "allow", protocol="udp", dst_ports="1500"),
            rule(7, "allow", protocol="icmp", unresolved=["routing-instance B"], opaque=True),
        ],
        "deny",
        True,
    ),
    "unresolved, monitor and cut": (
        [
            rule(1, "monitor"),
            rule(2, "allow", protocol="tcp", dst_ports="8080", unresolved=["application HTTP"]),
            rule(3, "deny", protocol="tcp", dst_ports="1-1023", src_ports="1024-65535"),
            rule(4, "allow", protocol="udp", dst_ports="53", src_ports="53"),
        ],
        "deny",
        False,
    ),
}


@pytest.mark.parametrize("name", list(_RULE_SETS))
@pytest.mark.parametrize("source", ["10.1.10.5", "10.1.10.0/24"])
def test_each_port_of_the_set_agrees_with_tracing_that_port_alone(name, source):
    rules, default, complete = _RULE_SETS[name]
    tracer = _tracer(rules, default=default, complete=complete)
    found = from_json(_l3(tracer.trace(source, "10.1.20.7"))["ports"], ANY)
    for protocol, port in [
        *((p, n) for p in ("tcp", "udp") for n in (22, 53, 80, 443, 1500, 3000, 8080)),
        ("icmp", None),
    ]:
        alone = _l3(tracer.trace(source, "10.1.20.7", protocol=protocol, port=port))
        assert alone["status"] == status_of(found, protocol, port), (protocol, port, alone["text"])
        # The single-port item carries its own set, which agrees too.
        assert (
            status_of(from_json(alone["ports"], Asked(protocol, (port, port) if port else None)), protocol, port)
            == (alone["status"])
        )


@pytest.mark.parametrize("name", list(_RULE_SETS))
@pytest.mark.parametrize("protocol", ["tcp", "udp"])
def test_asked_about_every_port_the_status_is_what_the_ports_add_up_to(name, protocol):
    rules, default, complete = _RULE_SETS[name]
    found = _l3(_tracer(rules, default=default, complete=complete).trace("10.1.10.5", "10.1.20.7", protocol=protocol))
    statuses = {status for _low, _high, status in from_json(found["ports"], Asked(protocol)).segments[protocol]}
    if len(statuses) == 1:
        assert {found["status"]} == statuses, found["text"]
    elif UNKNOWN in statuses:
        assert found["status"] in (UNKNOWN, PARTIAL), found["text"]
    else:
        assert found["status"] == PARTIAL, found["text"]


_SAME = "Rule 1 may also apply, with the same result."


def _said(*rules: dict, protocol: str = "tcp", port: int | None = None, **policy) -> tuple[str, str]:
    """The status and text of a rule set (default deny unless given)."""
    tracer = _tracer(list(rules), **{"default": "deny", **policy})
    found = _l3(tracer.trace("10.1.10.5", "10.1.20.7", protocol=protocol, port=port))
    return found["status"], found["text"]


def test_the_text_says_which_rules_share_out_the_traffic():
    https = rule(1, "deny", protocol="tcp", dst_ports="443")
    web = rule(2, "allow", protocol="tcp", dst_ports="80,443")
    assert _said(https, web) == ("partial", "rule 2 allows part of it; the rest is denied by the default action.")
    # Rule 1 takes the port rule 2 allows, so nothing is allowed.
    again = rule(2, "allow", protocol="tcp", dst_ports="443")
    assert _said(https, again) == ("blocked", "rule 1 denies part of it, and the default action the rest.")
    # Two rules decide all of it: the default and the rules after them have no say.
    low, high = rule(1, "deny", dst_ports="1-1023"), rule(2, "allow", dst_ports="1024-65535")
    assert _said(low, high) == ("partial", "rule 2 allows part of it; rule 1 denies the rest.")
    both = rule(2, "deny", dst_ports="1024-65535"), rule(3, "allow")
    assert _said(low, *both) == ("blocked", "rule 1 and rule 2 deny all of it.")
    asks = rule(1, "prompt", protocol="tcp", dst_ports="443")
    assert _said(asks, web) == (
        "partial",
        "rule 1 prompts the user for part of it; rule 2 allows part of it; the rest is denied by the default action.",
    )
    assert _said(asks) == (
        "unknown",
        "rule 1 prompts the user for part of it; the rest is denied by the default action.",
    )
    # A rule read as one entry for each of its services is one rule, and no more than four are named.
    entries = [rule(1, "allow", protocol="tcp", dst_ports=str(port)) for port in (80, 443, 8080)]
    assert _said(*entries) == ("partial", "rule 1 allows part of it; the rest is denied by the default action.")
    many = [rule(n, "allow", protocol="tcp", dst_ports=str(80 + n)) for n in range(1, 8)]
    assert _said(*many) == (
        "partial",
        "rule 1, rule 2, rule 3, rule 4 and 3 more allow part of it; the rest is denied by the default action.",
    )
    # What decides the rest is not known.
    assert _said(web, default="unknown") == (
        "unknown",
        "rule 2 allows part of it; no rule decides the rest, and the default action is not known.",
    )
    assert _said(web, complete=False) == (
        "unknown",
        "rule 2 allows part of it; only the first 1 rules were collected, and none decides the rest.",
    )
    assert _said(web, rule(3, "prompt")) == (
        "partial",
        "rule 2 allows part of it; rule 3 prompts the user for the rest.",
    )


def test_a_rule_that_may_apply_is_said_first_with_what_holds_where_it_does_not():
    maybe = rule(1, "deny", protocol="tcp", dst_ports="443", unresolved=["application HTTP"])
    why = "Rule 1 (deny tcp any → any 443) also matches on application HTTP, which Plexus cannot evaluate."
    any_ = rule(2, "allow", name="Any")
    for port, status in ((None, "partial"), (443, "unknown")):
        assert _said(maybe, any_, port=port) == (
            status,
            f"{why} Where rule 1 does not apply, rule 2 Any (allow any any → any any) allows it.",
        )
    # It stops nothing: the rules after it, and the default, are read as if it were not there.
    assert _said(maybe, port=443) == ("blocked", "No rule is known to match: the default action denies it. " + _SAME)
    assert _said(maybe, rule(2, "deny"), port=443) == (
        "blocked",
        "Rule 2 (deny any any → any any): denies it. " + _SAME,
    )
    assert _said(maybe, default="allow", port=443) == (
        "unknown",
        f"{why} Where rule 1 does not apply, the default action allows it.",
    )
    assert _said(maybe, default="unknown", port=443) == (
        "unknown",
        f"{why} Where rule 1 does not apply, no rule matches, and the default action is not known.",
    )
    assert _said(maybe, complete=False, port=443) == (
        "unknown",
        f"{why} Where rule 1 does not apply, only the first 1 rules were collected, and none matches.",
    )
    # Several: the first says why, the others are named.
    host = rule(2, "deny", protocol="tcp", dst_ports="80,443", unresolved=["host H"])
    assert _said(maybe, host, rule(3, "allow"), port=443) == (
        "unknown",
        f"{why} Whether rule 2 applies is not known either. "
        "Where neither applies, rule 3 (allow any any → any any) allows it.",
    )
    more = [rule(n, "deny", unresolved=[f"host {n}"]) for n in range(2, 8)]
    assert _said(maybe, *more, default="allow", port=443) == (
        "unknown",
        f"{why} Whether rule 2, rule 3, rule 4, rule 5 and 2 more apply is not known either. "
        "Where none of them applies, the default action allows it.",
    )
    # One that logs and goes on changes nothing, whether it applies or not.
    logs = rule(1, "monitor", unresolved=["application HTTP"])
    assert _said(logs, any_, port=443) == ("ok", "Rule 2 Any (allow any any → any any): allows it.")


def test_a_rule_read_as_several_entries_is_one_rule_in_the_text():
    """A policy with several services, or a rule for TCP and UDP, is one
    entry each: one may apply where another decides."""
    https = rule(3, "deny", protocol="tcp", dst_ports="443", unresolved=["group X"])
    why = "Rule 3 (deny tcp any → any 443) also matches on group X, which Plexus cannot evaluate."
    assert _said(rule(3, "deny", protocol="tcp", dst_ports="80"), https, default="allow") == (
        "partial",
        f"{why} Where rule 3 does not apply, the default action allows it. In any case, rule 3 denies part of it.",
    )
    # Its other entry changes nothing: that is no other rule with the same result.
    quic = rule(3, "deny", protocol="udp", dst_ports="443", unresolved=["group X"])
    assert _said(https, quic, rule(4, "deny", protocol="udp"), protocol="", default="allow") == (
        "partial",
        f"{why} Where rule 3 does not apply, rule 4 denies part of it; the rest is allowed by the default action.",
    )
    assert _said(https, rule(3, "deny"), port=443) == ("blocked", "Rule 3 (deny any any → any any): denies it.")


def test_a_rule_decides_what_an_exception_in_doubt_does_not_touch():
    maybe = _left("jump hosts", [("tcp", "22")], unresolved=["host H"])
    low = rule(1, "allow", protocol="tcp", dst_ports="1-100", exceptions=[maybe])
    why = "Rule 1 (allow tcp any → any 1-100) has exception jump hosts, which may exclude this flow: "
    why += "it matches on host H, which Plexus cannot evaluate."
    assert _said(low, rule(2, "allow", protocol="tcp", dst_ports="200")) == (
        "partial",
        f"{why} Where rule 1 does not apply, rule 2 allows part of it; the rest is denied by the default action. "
        "In any case, rule 1 allows part of it.",
    )
    # Where the exception is all of what is asked about, the rule decides nothing for certain.
    assert _said(low, port=22) == (
        "unknown",
        f"{why} Where rule 1 does not apply, the default action denies it.",
    )


def test_a_rule_whose_effect_is_not_known_ends_the_evaluation():
    # Not a condition of the rule: whatever the rules after it say, what becomes of the flow is not known.
    unread = rule(1, "allow", unresolved=["access list EDGE (not in the configuration)"], opaque=True)
    text = "Rule 1 (allow any any → any any) also matches on access list EDGE (not in the configuration), "
    text += "which Plexus cannot evaluate."
    for after in ([], [rule(2, "allow")], [rule(2, "deny")]):
        for default in ("allow", "deny", "unknown"):
            for port in (443, None):
                assert _said(unread, *after, default=default, port=port) == ("unknown", text)
    # For some of the ports it leaves the others to the rules after it.
    some = rule(1, "allow", protocol="tcp", dst_ports="443", unresolved=["routing-instance B"], opaque=True)
    status, text = _said(some, rule(2, "allow", name="Any"))
    assert status == "partial" and text.endswith(
        "Where rule 1 does not apply, rule 2 Any (allow any any → any any) allows it."
    )
    assert _said(some, rule(2, "deny"))[0] == "unknown"
    # Before it, a rule decides what it covers.
    assert _said(rule(1, "deny", protocol="tcp", dst_ports="443"), unread, port=443)[0] == "blocked"
