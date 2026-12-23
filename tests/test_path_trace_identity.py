"""Who a flow through Cato is from (``netcontrol.integrations.pathtrace.identity``):
the connected user whose Client holds the address a trace starts at, or the
user a trace is asked about, and the firewall and network rules decided by it:
the users, users groups and system groups a rule names, the connection's
origin, the device's OS, the country, and a rule's exceptions."""

from __future__ import annotations

import json
import re

import pytest
from netcontrol.integrations.cato.normalize import build_snapshot
from netcontrol.integrations.cato.sample import (
    NAT_NEW_YORK,
    _endpoint,
    _fw_rule,
    _ref,
    build_sample_raw,
    network_rule,
)
from netcontrol.integrations.meraki.forwarding import exception, rule
from netcontrol.integrations.pathtrace import apps, identity, sweep
from netcontrol.integrations.pathtrace.model import FULL, NONE

from test_path_trace import (
    _DANA,
    _LEE,
    _MADISON_OUT,
    _SAM,
    _behind_branch,
    _behind_tracer,
    _cato_tracer,
    _direct_through_cato,
    _policies,
    _tracer,
)

_HTTPS = {"protocol": "tcp", "port": 443}
_PUBLIC = "203.0.113.9"
_HQ_SERVER = "10.50.10.20"
_PRIYA = {"source_node": "meraki:3:cato:user:9003"}  # in the office, behind a site

# How a text goes on past a rule 1 that may apply, in the rules of ``_internet``.
_ALLOWED_ELSE = "Where rule 1 does not apply, rule 9 Allow all allows it."

_LISTED = [
    {"user_id": "9001", "name": "Dana Reyes", "email": "dana.reyes@example.com"},
    {"user_id": "9004", "name": "Lee Park", "email": "lee.park@example.com"},
    {"user_id": "9010", "name": "Lee Park", "email": "lee.park2@example.com"},
]


def _user_rule(ident: str, name: str, **fields) -> dict:
    return _fw_rule(1, "Block by user", "BLOCK", source=_endpoint(user=[_ref(ident, name)]), **fields)


def _group_rule(ident: str, name: str, action: str = "BLOCK", field: str = "usersGroup", **fields) -> dict:
    return _fw_rule(1, "Block by group", action, source=_endpoint(**{field: [_ref(ident, name)]}), **fields)


def _internet(*rules: dict, raw: dict | None = None):
    """The sample account with ``rules`` ahead of an Internet rule that allows all."""
    raw = raw or build_sample_raw()
    raw["internet_firewall"]["rules"] = [*rules, _fw_rule(9, "Allow all", "ALLOW")]
    return _cato_tracer(raw)


def _wan(*rules: dict, raw: dict | None = None):
    """The sample account with only ``rules`` in its WAN firewall."""
    raw = raw or build_sample_raw()
    raw["wan_firewall"]["rules"] = list(rules)
    return _cato_tracer(raw)


def _firewall(result: dict) -> tuple[str, str]:
    """The status and text of what the firewall at the PoP decided, without
    the action, addresses and ports a rule's name is followed by."""
    *_exceptions, (status, _name, text) = _policies(result["request"]["hops"][1])
    return status, re.sub(r" \([^()]*→[^()]*\)", "", text)


# ── The account's users ──────────────────────────────────────────────────────


def test_a_user_is_known_by_every_key_the_account_has_for_them():
    directory = identity.Directory(_LISTED)
    keys = {"9001", "dana reyes", "dana.reyes@example.com"}
    for typed in ("Dana Reyes", " DANA.REYES@example.com ", "9001", "example\\dana reyes"):
        who = directory.asked(typed)
        assert who.listed and len(who.users) == 1 and keys <= set(who.users[0]), typed
        # The trace says the user the way they were asked about.
        assert who.name == typed.strip().lower()

    # Someone the list does not hold is known by the text alone; no text is no user.
    stranger = directory.asked("nobody@example.com")
    assert (stranger.users, stranger.listed) == ((("nobody@example.com",),), False)
    assert not directory.asked("  ").known

    # A connection fills what it does not say from the list.
    own = directory.connected({"id": "9001", "origin": "REMOTE_CLIENT", "os": "WINDOWS"})
    assert own.name == "Dana Reyes" and set(own.users[0]) == keys
    assert own.remote and own.listed and own.os == "WINDOWS"
    assert not directory.connected({}).known and not directory.connected(None).known


def test_two_users_of_one_name_are_told_apart_or_neither_is_taken():
    directory = identity.Directory(_LISTED)
    both = directory.asked("Lee Park")
    assert len(both.users) == 2 and directory.shared("lee park")

    def match(*keys: str) -> tuple[int, str]:
        return apps.identity_match(apps.criterion(apps.USERS_GROUP, "Design", "users group Design", keys=keys), both)

    # A group that holds one of them may hold the one meant; both or none decides it.
    found, why = match("lee.park2@example.com")
    assert found == FULL and why == "it names users group Design, and 2 users of the account are named lee park"
    assert match("9004", "lee.park2@example.com") == (FULL, "")
    assert match("dana.reyes@example.com") == (NONE, "")

    # An e-mail or a connection is one of them: the shared name is no key of theirs.
    second = directory.asked("lee.park2@example.com")
    assert second.users == (("lee.park2@example.com", "9010"),)
    connected = directory.connected({"id": "9004", "name": "Lee Park", "email": "lee.park@example.com"})
    assert connected.users == (("9004", "lee.park@example.com"),)
    assert connected.name == "Lee Park (lee.park@example.com)"

    # Nor is a name the list has for somebody with another e-mail address.
    assert directory.own_name("Dana Reyes", "9044", "dana.reyes2@example.com") == ""
    assert directory.own_name("Dana Reyes", "", "dana.reyes2@example.com") == ""
    assert directory.own_name("Dana Reyes", "9001", "dana.reyes2@example.com") == "Dana Reyes"  # one account
    assert directory.own_name("Dana Reyes", "9044") == "Dana Reyes"  # nothing says it is another
    assert directory.own_name("Lee Park") == "Lee Park"


def test_a_user_listed_with_a_domain_is_known_by_the_plain_name():
    directory = identity.Directory(
        [
            {"user_id": "9001", "name": "example\\Dana Reyes", "email": "dana.reyes@example.com"},
            {"user_id": "9004", "name": "example\\Lee Park", "email": "lee.park@example.com"},
            {"user_id": "9010", "name": "corp\\Lee Park", "email": "lee.park2@example.com"},
            {"user_id": "9020", "name": "Sam Okafor", "email": "sam.okafor@example.com"},
            {"user_id": "9021", "name": "example\\Sam Okafor", "email": "sam.okafor2@example.com"},
        ]
    )
    for typed in ("dana reyes", "EXAMPLE\\Dana Reyes"):
        who = directory.asked(typed)
        assert who.listed and len(who.users) == 1 and "9001" in who.users[0], typed
    # Another domain is another user, two domains share the name, and the very name comes first.
    assert not directory.asked("corp\\dana reyes").listed
    assert directory.shared("lee park") and len(directory.asked("Lee Park").users) == 2
    assert "9010" in directory.asked("corp\\lee park").users[0]
    assert [keys[1] for keys in directory.asked("sam okafor").users] == ["9020"]


def test_an_entry_kept_from_an_earlier_collection_is_not_another_user():
    # The account was made again: a new id, the same person.
    directory = identity.Directory(
        [
            {"user_id": "77", "name": "Dana Reyes", "email": "dana.reyes@example.com", "source": "history"},
            {"user_id": "9001", "name": "Dana Reyes", "email": "dana.reyes@example.com"},
        ]
    )
    assert not directory.shared("Dana Reyes")
    assert "9001" in directory.asked("dana reyes").users[0]


@pytest.mark.parametrize(
    ("group", "who", "expected"),
    [
        ("All SDP Users", {"users": (("9001",),), "listed": True, "origin": "REMOTE_CLIENT"}, (FULL, "")),
        ("All VPN Users", {"users": (("9001",),), "listed": True, "origin": "REMOTE"}, (FULL, "")),
        ("All Remote Users", {"users": (("9001",),), "listed": True, "origin": "REMOTE_CLIENT"}, (FULL, "")),
        # Not enforced when the user is at the office, whoever it is.
        ("All Remote Users", {"users": (("9001",),), "listed": True, "origin": "SITE"}, (NONE, "")),
        ("All Remote Users", {"origin": "SITE"}, (NONE, "")),
        # Enforced at the office or remotely.
        ("All Users", {"users": (("9001",),), "listed": True, "origin": "SITE"}, (FULL, "")),
        ("All Users", {"users": (("9001",),), "listed": True}, (FULL, "")),
        ("All Sites", {"origin": "SITE"}, (FULL, "")),
        ("All Sites", {"users": (("9001",),), "listed": True, "origin": "REMOTE_CLIENT"}, (NONE, "")),
        # What is not known decides nothing.
        (
            "All Sites",
            {"users": (("9001",),), "listed": True},
            (FULL, "and whether the flow comes from a site is not known"),
        ),
        (
            "All SDP Users",
            {"users": (("9001",),), "listed": True, "origin": "SITE"},
            (FULL, "and whether that counts a user at a site is not known"),
        ),
        (
            "All SDP Users",
            {"users": (("9001",),), "listed": True},
            (FULL, "and how the user is connected is not known"),
        ),
        (
            "All Users",
            {"name": "nobody", "users": (("nobody",),), "origin": "REMOTE_CLIENT"},
            (FULL, "and nobody is not in the account's collected user list"),
        ),
        ("All Users", {"origin": "SITE"}, (FULL, "and which user the flow is from is not known")),
        (
            "All ZTNA Users",
            {"users": (("9001",),), "listed": True, "origin": "REMOTE_CLIENT"},
            (FULL, "whose members are not collected"),
        ),
    ],
)
def test_a_system_group_is_decided_by_what_it_stands_for(group, who, expected):
    assert identity.system_group(group, identity.Who(**who)) == expected


@pytest.mark.parametrize(
    ("kind", "values", "who", "holds"),
    [
        ("origin", ["REMOTE_CLIENT"], {"origin": "REMOTE_CLIENT"}, True),
        ("origin", ["SITE"], {"origin": "REMOTE_CLIENT"}, False),
        ("origin", ["REMOTE_BROWSER"], {"origin": "SITE"}, False),
        ("origin", ["SITE"], {}, None),
        # A remote connection of a kind that is not known.
        ("origin", ["REMOTE_BROWSER", "REMOTE_CLIENT", "REMOTE_EXTENSION"], {"origin": "REMOTE"}, True),
        ("origin", ["REMOTE_BROWSER"], {"origin": "REMOTE"}, None),
        ("origin", ["SITE"], {"origin": "REMOTE"}, False),
        # An origin Plexus does not know.
        ("origin", ["REMOTE_KIOSK"], {"origin": "REMOTE_CLIENT"}, None),
        ("os", ["WINDOWS", "MACOS"], {"os": "MACOS"}, True),
        ("os", ["LINUX"], {"os": "MACOS"}, False),
        ("os", ["LINUX"], {}, None),
        ("country", [["US", "United States"]], {"country": "US"}, True),
        ("country", [["US", "United States"]], {"country": "CA", "country_name": "Canada"}, False),
        ("country", [["233", "United States"]], {"country_name": "united states"}, True),
        # Two names of one country can differ.
        ("country", [["233", "USA"]], {"country": "US", "country_name": "United States"}, None),
        ("country", [["US", "United States"]], {}, None),
        ("a kind added later", ["x"], {"origin": "SITE"}, None),
    ],
)
def test_a_condition_holds_fails_or_stays_open(kind, values, who, holds):
    may, settled = identity.conditions([identity.condition(kind, values, ["its text"])], identity.Who(**who))
    assert (may, settled) == {True: (True, ["its text"]), False: (False, []), None: (True, [])}[holds]


def test_every_condition_of_a_rule_must_hold():
    windows = identity.condition("os", ["WINDOWS"], ["device OS WINDOWS"])
    remote = identity.condition("origin", ["REMOTE_CLIENT"], ["connection origin remote client"])
    here = identity.Who(origin="REMOTE_CLIENT", os="WINDOWS")
    assert identity.conditions([windows, remote], here) == (
        True,
        ["device OS WINDOWS", "connection origin remote client"],
    )
    assert identity.conditions([windows, remote], identity.Who(origin="SITE", os="WINDOWS")) == (False, [])
    assert identity.conditions(None, here) == (True, [])


# ── Traces from a connected user ─────────────────────────────────────────────


def test_a_rule_names_the_users_and_groups_of_its_source():
    source = _endpoint(user=[_ref("9001", "Dana Reyes")], usersGroup=[_ref("ug-3", "Engineering")], ip=["192.0.2.7"])
    result = _internet(_fw_rule(1, "Mixed", "BLOCK", source=source)).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    [(_status, _name, text)] = _policies(result["request"]["hops"][1])
    assert text.startswith("Rule 1 Mixed (deny any user Dana Reyes, users group Engineering, 192.0.2.7/32 → any any): ")


def test_a_trace_from_a_users_address_is_decided_for_that_user():
    # A rule for the user, one for a group that holds the user, and one for a system group.
    for source, matched_on in (
        ({"user": [_ref("9001", "Dana Reyes")]}, "user Dana Reyes"),
        ({"usersGroup": [_ref("g-2", "Contractors")]}, "users group Contractors"),
        ({"systemGroup": [_ref("11S", "All SDP Users")]}, "system group All SDP Users"),
        ({"systemGroup": [_ref("12S", "All Remote Users")]}, "system group All Remote Users"),
    ):
        tracer = _internet(_fw_rule(1, "Block some users", "BLOCK", source=_endpoint(**source)))
        result = tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
        status, text = _firewall(result)
        assert status == "blocked" and result["verdict"] == "blocked", matched_on
        assert text == f"Rule 1 Block some users: denies it. It matches user Dana Reyes on {matched_on}."
        # The result says who was traced, and that nobody had to name them.
        assert (result["source_user"], result["source_user_from"]) == ("Dana Reyes", "connection")

    # Rules for other users, and for a group the user is not in, leave the flow to the next rule.
    for other in (
        _user_rule("9002", "Sam Okafor"),
        _group_rule("ug-3", "Engineering"),
        _group_rule("13S", "All Sites", field="systemGroup"),
    ):
        status, text = _firewall(_internet(other).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))
        assert status == "ok" and text.startswith("Rule 9 Allow all"), other["source"]


def test_an_allow_rule_for_the_user_opens_a_wan_firewall_that_blocks_the_rest():
    tracer = _wan(_group_rule("g-2", "Contractors", "ALLOW"))
    dana = tracer.trace("10.88.0.11", _HQ_SERVER, **_DANA, **_HTTPS)
    assert _firewall(dana) == (
        "ok",
        "Rule 1 Block by group: allows it. It matches user Dana Reyes on users group Contractors.",
    )
    assert dana["verdict"] == "allowed"
    # Lee is no contractor: no rule matches, and the WAN firewall blocks what no rule allows.
    lee = tracer.trace("10.88.0.14", _HQ_SERVER, **_LEE, **_HTTPS)
    assert _firewall(lee)[0] == "blocked" and lee["verdict"] == "blocked"


def test_a_group_whose_members_were_not_read_leaves_the_user_undecided():
    result = _internet(_group_rule("ug-4", "All Staff")).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    status, text = _firewall(result)
    assert status == "unknown" and result["verdict"] == "unknown"
    assert text == (
        "Rule 1 Block by group may match user Dana Reyes: "
        "it names users group All Staff, whose members are not collected. " + _ALLOWED_ELSE
    )


def test_the_rules_for_a_user_are_read_past_category_rules_nobody_can_decide():
    """An Internet firewall starts with category blocks, and an address says
    nothing of its category: the rules below them that name users still count."""
    malware = _fw_rule(1, "Malware", "BLOCK", destination=_endpoint(appCategory=[_ref("malware", "Malware")]))
    gambling = _fw_rule(2, "Gambling", "BLOCK", destination=_endpoint(appCategory=[_ref("gambling", "Gambling")]))
    contractors = _fw_rule(3, "No contractors", "BLOCK", source=_endpoint(usersGroup=[_ref("g-2", "Contractors")]))
    tracer = _internet(malware, gambling, contractors)
    # Blocked whatever the category is.
    dana = tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    assert dana["verdict"] == "blocked"
    assert _firewall(dana) == (
        "blocked",
        "Rule 3 No contractors: denies it. It matches user Dana Reyes on users group Contractors. "
        "Rule 1 and rule 2 may also apply, with the same result.",
    )
    # Not decided for a user no later rule blocks, and why.
    sam = tracer.trace("10.88.0.12", _PUBLIC, source_node="meraki:3:cato:user:9002", **_HTTPS)
    assert _firewall(sam) == (
        "unknown",
        "Rule 1 Malware also matches on app category Malware, which Plexus cannot evaluate. "
        "Whether rule 2 applies is not known either. Where neither applies, rule 9 Allow all allows it.",
    )


def test_what_the_destination_names_is_not_decided_with_the_source():
    """The same object at both ends, and the same country a user connects
    from and the traffic goes to: only the first is known of a user."""
    us = [_ref("US", "United States")]
    home = _fw_rule(1, "Home", "ALLOW", country=us, destination=_endpoint(country=us))
    result = _internet(home, _fw_rule(2, "Block all", "BLOCK")).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    assert _firewall(result) == (
        "unknown",
        "Rule 1 Home also matches on country United States, which Plexus cannot evaluate. "
        "Where rule 1 does not apply, rule 2 Block all denies it.",
    )

    # Sites that learn routes of a BGP peer: a host behind one is in All Sites, an address may not be.
    raw = build_sample_raw()
    raw["bgp_peers"] = [{"id": "bgp-1", "siteId": "1002", "site": _ref("1002", "Branch-Madison"), "name": "Core"}]
    sites = _endpoint(systemGroup=[_ref("13S", "All Sites")])
    tracer = _wan(_fw_rule(1, "Between sites", "ALLOW", source=sites, destination=sites, direction="TO"), raw=raw)
    result = tracer.trace("10.60.20.5", _HQ_SERVER, **_MADISON_OUT)
    assert _firewall(result) == (
        "unknown",
        "Rule 1 Between sites also matches on destination system group All Sites, which Plexus cannot evaluate. "
        "Where rule 1 does not apply, the default action denies it.",
    )

    # In an exception too, and with a host beside the user.
    printer = [_ref("h-1", "printer")]
    left = _exception(
        "To the printer",
        source=_endpoint(user=[_ref("9001", "Dana Reyes")], host=printer),
        destination=_endpoint(host=printer),
    )
    block = _fw_rule(1, "No printing", "BLOCK", exceptions=[left], direction="TO")
    result = _wan(block, _fw_rule(2, "Any", "ALLOW", direction="TO")).trace("10.88.0.11", _HQ_SERVER, **_DANA, **_HTTPS)
    assert _firewall(result) == (
        "unknown",
        "Rule 1 No printing has exception To the printer, which may exclude this flow: it matches on "
        "destination host printer, which Plexus cannot evaluate. Where rule 1 does not apply, rule 2 Any allows it.",
    )


def test_a_user_asked_about_by_name_takes_the_place_of_the_connected_one():
    tracer = _internet(_user_rule("9001", "Dana Reyes"))
    for typed in ("sam okafor", "sam.okafor@example.com"):
        result = tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS, source_user=typed)
        assert _firewall(result)[0] == "ok"
        assert result["source_user"] == typed and "source_user_from" not in result
    # The rule names Dana by id and name; the account's list knows the e-mail too, from any address.
    asked = tracer.trace("10.60.20.5", _PUBLIC, **_MADISON_OUT, source_user="Dana.Reyes@example.com")
    assert _firewall(asked) == (
        "blocked",
        "Rule 1 Block by user: denies it. It matches user dana.reyes@example.com on user Dana Reyes.",
    )


def test_the_trace_says_when_the_account_has_no_user_of_the_name_typed():
    # Part of a name reads like a user no rule names: the answer must not pass for that of the user meant.
    said = "No user collected from Cato Sample Cato Account has the name, e-mail or id typed: "
    said += "its rules that name users are decided for that text alone."
    tracer = _internet(_user_rule("9001", "Dana Reyes"))
    for typed, notes in (("Dana", [said]), ("Dana Reyes", []), ("dana.reyes@example.com", []), ("", [])):
        result = tracer.trace("10.60.20.5", _PUBLIC, **_MADISON_OUT, source_user=typed)
        assert (result["notes"], result["verdict"]) == (notes, "allowed" if typed in ("", "Dana") else "blocked"), typed
    # A sweep says it once, for all of its networks.
    rows = [{"org_ref": 3, "node_id": "d:5003", "cidr": cidr} for cidr in ("10.60.20.0/25", "10.60.20.128/25")]
    for typed, notes in (("Dana", [said]), ("Dana Reyes", []), (None, [])):
        report = sweep.run(tracer, rows, _PUBLIC, **_HTTPS, source_user=typed)
        assert (report["notes"], len(report["rows"])) == (notes, 2), typed
        assert not any(said in row["notes"] for row in report["rows"]), typed
    # A collection that read no users has no list to miss anyone in.
    tracer = _internet(_user_rule("9001", "Dana Reyes"))
    del tracer.snapshots[3]["remote_user_directory"]
    assert tracer.trace("10.60.20.5", _PUBLIC, **_MADISON_OUT, source_user="Dana")["notes"] == []


def test_who_a_flow_is_from_is_worked_out_once_for_the_flows_of_one_user(monkeypatch):
    tracer = _internet(_user_rule("9001", "Dana Reyes"))
    worked_out: list[tuple] = []
    real = tracer._who_enters
    monkeypatch.setattr(tracer, "_who_enters", lambda *asked: worked_out.append(asked) or real(*asked))

    def verdict(port: int = 443, **asked) -> str:
        return tracer.trace("10.88.0.11", _PUBLIC, **_DANA, protocol="tcp", port=port, **asked)["verdict"]

    assert verdict() == "blocked"
    once = len(worked_out)
    assert [verdict(port) for port in (80, 53)] == ["blocked", "blocked"] and len(worked_out) == once
    # Asked about as another user it is another's, and Dana's again without.
    assert verdict(source_user="Sam Okafor") == "allowed" and len(worked_out) > once
    twice = len(worked_out)
    assert verdict() == "blocked" and len(worked_out) == twice


def test_the_user_is_found_by_address_when_no_device_is_picked():
    result = _internet(_user_rule("9001", "Dana Reyes")).trace("10.88.0.11", _PUBLIC, **_HTTPS)
    assert result["verdict"] == "blocked" and result["source_user"] == "Dana Reyes"


def test_a_whole_network_is_from_no_user():
    tracer = _internet(_user_rule("9001", "Dana Reyes"))
    result = tracer.trace("10.88.0.0/28", _PUBLIC, **_DANA, **_HTTPS)
    assert "source_user" not in result
    # Dana's address is one of those: the rule applies to a part of them.
    assert _firewall(result) == ("partial", "rule 1 denies part of it; the rest is allowed by rule 9.")


def test_a_snapshot_stored_before_nodes_named_their_user_still_does():
    raw = build_sample_raw()
    raw["internet_firewall"]["rules"] = [_group_rule("g-2", "Contractors"), _fw_rule(9, "Allow all", "ALLOW")]
    snapshot = build_snapshot(raw)
    for node in snapshot["nodes"]:
        node.pop("identity", None)

    result = _tracer({3: snapshot}).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    assert result["verdict"] == "blocked" and result["source_user"] == "Dana Reyes"
    assert _firewall(result)[1].endswith("It matches user Dana Reyes on users group Contractors.")


def test_another_address_than_the_one_collected_is_said():
    result = _internet(_user_rule("9001", "Dana Reyes")).trace("10.88.0.99", _PUBLIC, **_DANA, **_HTTPS)
    assert result["verdict"] == "blocked" and result["source_user"] == "Dana Reyes"
    # Said once, not also that nothing collected places the address on Dana's device.
    assert result["notes"] == [
        "Dana Reyes was connected with the address 10.88.0.11 when Cato was last collected, not 10.88.0.99: "
        "rules that name addresses are decided for 10.88.0.99."
    ]
    same = _internet().trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    assert not [n for n in same["notes"] if "was connected with the address" in n]


# ── The connection a flow comes in by ────────────────────────────────────────


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"connectionsOriginList": ["REMOTE_CLIENT"]}, "blocked"),
        ({"connectionsOriginList": ["SITE"]}, "ok"),
        ({"connectionsOriginList": ["REMOTE_BROWSER", "REMOTE_EXTENSION"]}, "ok"),
        # The list replaces the single field, which Cato still fills in.
        ({"connectionOrigin": "ANY", "connectionsOriginList": ["SITE"]}, "ok"),
        ({"connectionOrigin": "REMOTE"}, "blocked"),
        ({"connectionOrigin": "SITE"}, "ok"),
        ({"deviceOS": ["WINDOWS"]}, "blocked"),
        ({"deviceOS": ["MACOS", "LINUX"]}, "ok"),
        ({"country": [_ref("US", "United States")]}, "blocked"),
        ({"country": [_ref("CA", "Canada")]}, "ok"),
        # Every condition must hold; what Plexus cannot evaluate keeps the rule open.
        ({"deviceOS": ["WINDOWS"], "country": [_ref("CA", "Canada")]}, "ok"),
        ({"deviceOS": ["WINDOWS"], "device": [_ref("dp-1", "Disk encryption")]}, "unknown"),
        ({"deviceOS": ["LINUX"], "device": [_ref("dp-1", "Disk encryption")]}, "ok"),
    ],
)
def test_what_a_rule_matches_on_of_the_connection_is_decided_for_a_connected_user(fields, status):
    result = _internet(_fw_rule(1, "Block by connection", "BLOCK", **fields)).trace(
        "10.88.0.11", _PUBLIC, **_DANA, **_HTTPS
    )
    assert _firewall(result)[0] == status, _firewall(result)[1]


def test_a_rule_says_what_of_the_connection_it_matched_and_what_it_could_not():
    windows = _fw_rule(1, "Windows", "BLOCK", deviceOS=["WINDOWS"], connectionsOriginList=["REMOTE_CLIENT"])
    status, text = _firewall(_internet(windows).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))
    assert status == "blocked"
    assert text == (
        "Rule 1 Windows: denies it. It matches user Dana Reyes on "
        "connection origin remote client and device OS WINDOWS."
    )
    posture = _fw_rule(1, "Unmanaged", "BLOCK", deviceOS=["WINDOWS"], device=[_ref("dp-1", "Unmanaged")])
    status, text = _firewall(_internet(posture).trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))
    assert (status, text) == (
        "unknown",
        "Rule 1 Unmanaged also matches on device posture Unmanaged, which Plexus cannot evaluate. " + _ALLOWED_ELSE,
    )


def test_a_site_is_an_origin_too_and_its_hosts_devices_are_not_known():
    remote = _fw_rule(1, "Remote only", "BLOCK", connectionsOriginList=["REMOTE_CLIENT"])
    assert _firewall(_internet(remote).trace("10.60.20.5", _PUBLIC, **_MADISON_OUT))[0] == "ok"
    site = _fw_rule(1, "Sites only", "BLOCK", connectionsOriginList=["SITE"])
    assert _firewall(_internet(site).trace("10.60.20.5", _PUBLIC, **_MADISON_OUT))[0] == "blocked"
    mac = _fw_rule(1, "Macs", "BLOCK", deviceOS=["MACOS"])
    assert _firewall(_internet(mac).trace("10.60.20.5", _PUBLIC, **_MADISON_OUT))[0] == "unknown"


def test_a_user_in_office_mode_is_at_a_site():
    remote = _fw_rule(1, "Remote only", "BLOCK", source=_endpoint(systemGroup=[_ref("12S", "All Remote Users")]))
    status, text = _firewall(_internet(remote).trace("10.88.0.13", _PUBLIC, **_PRIYA, **_HTTPS))
    assert status == "ok" and text.startswith("Rule 9 Allow all")
    everyone = _group_rule("10S", "All Users", field="systemGroup")
    result = _internet(everyone).trace("10.88.0.13", _PUBLIC, **_PRIYA, **_HTTPS)
    assert _firewall(result)[0] == "blocked" and result["source_user"] == "Priya Nair"


def test_traffic_a_split_tunnel_sends_out_of_the_device_directly_does_not_come_in_by_the_client():
    """The device's local address is one of Cato's own user pool, so the
    flow goes on from the Cato Cloud: nothing there says it is from Sam."""
    raw = build_sample_raw()
    against_sam = _user_rule("9002", "Sam Okafor", direction="TO")
    raw["wan_firewall"]["rules"] = [against_sam, _fw_rule(2, "Any", "ALLOW", direction="TO")]
    tracer = _direct_through_cato("10.88.0.77", raw)
    for asked, status in (({}, "ok"), ({"source_user": "Sam Okafor"}, "blocked")):
        result = tracer.trace("10.88.0.12", _HQ_SERVER, **_SAM, **_HTTPS, **asked)
        first, second = result["request"]["hops"][:2]
        assert (first["out"], second["label"]) == ("Local network (direct)", "Cato Cloud")
        assert _firewall(result)[0] == status, asked


def test_all_sites_holds_every_host_behind_a_site_whatever_its_address():
    rule_ = _group_rule("13S", "All Sites", field="systemGroup")
    tracer = _internet(rule_)
    assert _firewall(tracer.trace("10.60.20.5", _PUBLIC, **_MADISON_OUT))[0] == "blocked"
    # An address in no collected range of the site: it still comes in from a site.
    assert _firewall(tracer.trace("10.99.1.5", _PUBLIC, **_MADISON_OUT))[0] == "blocked"
    # A site that learns routes of a BGP peer: its ranges are not known in full, its flows still are a site's.
    raw = build_sample_raw()
    raw["bgp_peers"] = [{"id": "bgp-1", "siteId": "1002", "site": _ref("1002", "Branch-Madison"), "name": "Core"}]
    assert _firewall(_internet(rule_, raw=raw).trace("10.60.20.5", _PUBLIC, **_MADISON_OUT))[0] == "blocked"


def test_users_groups_still_are_their_members_addresses_for_a_host_no_user_is_known_for():
    # A host behind a site: nobody says who uses it.
    tracer = _internet(_group_rule("ug-3", "Engineering"))
    plain = tracer.trace("10.60.20.5", _PUBLIC, **_MADISON_OUT)
    assert _firewall(plain)[0] == "ok" and "source_user" not in plain
    everyone = _internet(_group_rule("10S", "All Users", field="systemGroup"))
    status, text = _firewall(everyone.trace("10.60.20.5", _PUBLIC, **_MADISON_OUT))
    assert (status, text) == (
        "unknown",
        "Rule 1 Block by group also matches on system group All Users, which Plexus cannot evaluate. " + _ALLOWED_ELSE,
    )


# ── Exceptions ───────────────────────────────────────────────────────────────


def _exception(name: str, **fields) -> dict:
    empty = {"source": _endpoint(), "destination": _endpoint(), "service": {"standard": [], "custom": []}}
    return {"name": name, **empty, "connectionOrigin": "ANY", "country": [], "device": [], "deviceOS": [], **fields}


def test_an_exception_takes_the_user_out_of_the_rule():
    left = _exception("Contractors", source=_endpoint(usersGroup=[_ref("g-2", "Contractors")]))
    tracer = _internet(_fw_rule(1, "Block everyone", "BLOCK", exceptions=[left]))
    dana = tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS)
    assert [(status, text) for status, _name, text in _policies(dana["request"]["hops"][1])] == [
        (
            "info",
            "Rule 1 Block everyone (deny any any → any any) does not apply: "
            "its exception Contractors excludes this flow.",
        ),
        ("ok", "Rule 9 Allow all (allow any any → any any): allows it."),
    ]
    # Nobody else is excepted, and the exception is no reason to doubt the rule.
    priya = tracer.trace("10.88.0.13", _PUBLIC, **_PRIYA, **_HTTPS)
    assert _firewall(priya) == ("blocked", "Rule 1 Block everyone: denies it.")


def test_an_exception_that_may_apply_leaves_the_rule_open_and_says_why():
    left = _exception("Staff", source=_endpoint(usersGroup=[_ref("ug-4", "All Staff")]))
    tracer = _internet(_fw_rule(1, "Block everyone", "BLOCK", exceptions=[left]))
    status, text = _firewall(tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))
    assert (status, text) == (
        "unknown",
        "Rule 1 Block everyone has exception Staff, which may exclude this flow: "
        "it names users group All Staff, whose members are not collected. " + _ALLOWED_ELSE,
    )
    posture = _exception("Managed", device=[_ref("dp-1", "Managed laptops")])
    tracer = _internet(_fw_rule(1, "Block everyone", "BLOCK", exceptions=[posture]))
    status, text = _firewall(tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))
    assert (status, text) == (
        "unknown",
        "Rule 1 Block everyone has exception Managed, which may exclude this flow: "
        "it matches on device posture Managed laptops, which Plexus cannot evaluate. " + _ALLOWED_ELSE,
    )
    # The reduced query says only that there is an exception.
    tracer = _internet(_fw_rule(1, "Block everyone", "BLOCK", exceptions=[{"name": "Unread"}]))
    status, text = _firewall(tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))
    assert status == "unknown" and "has exception Unread, which may exclude this flow" in text


def test_an_exception_for_one_port_leaves_the_rule_the_others():
    web = _exception("Web", service={"standard": [], "custom": [{"port": [443], "protocol": "TCP"}]})
    tracer = _internet(_fw_rule(1, "Block everyone", "BLOCK", exceptions=[web]))
    assert _firewall(tracer.trace("10.88.0.11", _PUBLIC, **_DANA, **_HTTPS))[0] == "ok"
    ssh = tracer.trace("10.88.0.11", _PUBLIC, **_DANA, protocol="tcp", port=22)
    assert _firewall(ssh) == ("blocked", "Rule 1 Block everyone: denies it.")

    # Asked about any port, the rule set lets that one through.
    asked = tracer.trace("10.88.0.11", _PUBLIC, **_DANA, protocol="tcp")
    [ports] = [i["ports"] for i in asked["request"]["hops"][1]["items"] if i.get("ports")]
    assert ports["text"] == "allowed tcp 443"


def _custom(protocol: str, *ports: int) -> list[dict]:
    return [{"port": list(ports), "protocol": protocol}]


def test_with_no_port_asked_an_exception_is_read_against_what_the_rule_covers():
    dana = _endpoint(user=[_ref("9001", "Dana Reyes")])
    https = {"standard": [], "custom": _custom("TCP", 443)}
    http = {"standard": [], "custom": _custom("TCP", 80)}

    def asked(*rules: dict) -> tuple[str, str]:
        return _firewall(_internet(*rules).trace("10.88.0.11", _PUBLIC, **_DANA, protocol="tcp"))

    # All that the rule covers is taken out for Dana, so the next rule decides, either way.
    may = _exception("Dana", source=dana, service=https)
    only = _fw_rule(1, "Https", "ALLOW", custom=_custom("TCP", 443), exceptions=[may])
    assert asked(only, _fw_rule(2, "Block all", "BLOCK")) == ("blocked", "Rule 2 Block all: denies it.")
    only = _fw_rule(1, "No https", "BLOCK", custom=_custom("TCP", 443), exceptions=[may])
    assert asked(only) == ("ok", "Rule 9 Allow all: allows it.")
    # So do two exceptions that share it out, and the trace names both.
    web = _fw_rule(
        1,
        "No web",
        "BLOCK",
        custom=_custom("TCP", 80, 443),
        exceptions=[_exception("Plain", service=http), _exception("Dana", source=dana, service=https)],
    )
    result = _internet(web).trace("10.88.0.11", _PUBLIC, **_DANA, protocol="tcp")
    assert "its exception Plain and exception Dana exclude this flow" in _policies(result["request"]["hops"][1])[0][2]
    assert _firewall(result)[0] == "ok"
    # A port the rule keeps is not a later rule's to deny.
    keeps = _fw_rule(1, "All but https", "ALLOW", exceptions=[may])
    assert asked(keeps, _fw_rule(2, "No alt http", "BLOCK", custom=_custom("TCP", 8080)))[0] == "ok"
    # What Plexus cannot evaluate stays open, but for the port an exception takes out.
    malware = _endpoint(appCategory=[_ref("malware", "Malware")])
    result = _internet(_fw_rule(1, "Malware", "BLOCK", destination=malware, exceptions=[may])).trace(
        "10.88.0.11", _PUBLIC, **_DANA, protocol="tcp"
    )
    [ports] = [i["ports"] for i in result["request"]["hops"][1]["items"] if i.get("ports")]
    assert (_firewall(result)[0], ports["text"]) == ("partial", "allowed tcp 443; not decided tcp 0-442, 444-65535")


def test_with_no_port_asked_a_rule_for_the_user_comes_before_one_for_everybody():
    dana = _endpoint(user=[_ref("9001", "Dana Reyes")])
    https = {"custom": _custom("TCP", 443), "direction": "TO"}
    everyone = _fw_rule(2, "Everyone https", "ALLOW", **https)
    tracer = _wan(_fw_rule(1, "Dana no https", "BLOCK", source=dana, **https), everyone)
    assert _firewall(tracer.trace("10.88.0.11", _HQ_SERVER, **_DANA)) == (
        "blocked",
        "rule 1 denies part of it, and the default action the rest. Rule 1 matches user Dana Reyes on user Dana Reyes.",
    )
    assert _firewall(tracer.trace("10.88.0.14", _HQ_SERVER, **_LEE)) == (
        "partial",
        "rule 2 allows part of it; the rest is denied by the default action.",
    )
    # Whether the group's rule blocks Dana is not known, so what follows is not said to allow it.
    staff = _endpoint(usersGroup=[_ref("ug-4", "All Staff")])
    tracer = _wan(_fw_rule(1, "Staff no https", "BLOCK", source=staff, **https), everyone)
    assert _firewall(tracer.trace("10.88.0.11", _HQ_SERVER, **_DANA)) == (
        "unknown",
        "Rule 1 Staff no https may match user Dana Reyes: it names users group All Staff, whose members are "
        "not collected. Where rule 1 does not apply, rule 2 allows part of it; "
        "the rest is denied by the default action.",
    )


def test_a_rule_for_two_protocols_says_whom_it_matches_once():
    web = _custom("TCP", 443) + _custom("UDP", 443)
    tracer = _internet(_user_rule("9001", "Dana Reyes", service={"standard": [], "custom": web}))
    assert _firewall(tracer.trace("10.88.0.11", _PUBLIC, **_DANA)) == (
        "partial",
        "rule 1 denies part of it; the rest is allowed by rule 9. Rule 1 matches user Dana Reyes on user Dana Reyes.",
    )


def test_the_exceptions_of_a_two_way_rule_are_read_the_way_the_flow_goes():
    server = _endpoint(ip=[_HQ_SERVER])
    dana = _endpoint(user=[_ref("9001", "Dana Reyes")])
    # Dana may open connections to the server; the server may not open one to Dana.
    left = _exception("Dana out", source=dana, destination=server, direction="TO")
    block = _fw_rule(1, "Apart", "BLOCK", source=_endpoint(), destination=server, direction="BOTH", exceptions=[left])
    tracer = _wan(block, _fw_rule(2, "Any", "ALLOW", direction="TO"))
    out = tracer.trace("10.88.0.11", _HQ_SERVER, **_DANA, **_HTTPS)
    assert _firewall(out)[0] == "ok"
    back = tracer.trace(_HQ_SERVER, "10.88.0.11", source_node="meraki:3:d:5001", **_HTTPS)
    assert back["verdict"] == "blocked"


# ── What a connected user does not decide ────────────────────────────────────


def test_a_user_named_as_the_destination_is_the_address_the_user_has():
    block = _fw_rule(1, "To Dana", "BLOCK", destination=_endpoint(user=[_ref("9001", "Dana Reyes")]), direction="TO")
    tracer = _wan(block, _fw_rule(2, "Any", "ALLOW", direction="TO"))
    from_lee = tracer.trace("10.88.0.14", "10.88.0.11", **_LEE, **_HTTPS)
    assert from_lee["source_user"] == "Lee Park" and _firewall(from_lee)[0] == "blocked"
    # The other way the rule does not apply: Dana is not the destination.
    assert _firewall(tracer.trace("10.88.0.11", "10.88.0.14", **_DANA, **_HTTPS))[0] == "ok"


def test_somebody_who_shares_a_members_name_is_not_taken_for_the_member():
    """Two accounts named Lee Park, one of them in the group a rule names, at either end."""
    raw = build_sample_raw()
    other = next(u for u in raw["users"] if u["id"] == "9001")
    other["name"] = "Lee Park"
    other["info"] = {**other["info"], "name": "Lee Park", "email": "lee.park2@example.com"}
    engineers, servers = _endpoint(usersGroup=[_ref("ug-3", "Engineering")]), _endpoint(ip=[_HQ_SERVER])
    tracer = _wan(
        _fw_rule(1, "To engineers", "ALLOW", direction="TO", source=servers, destination=engineers),
        _fw_rule(2, "From engineers", "ALLOW", direction="TO", source=engineers, destination=servers),
        raw=raw,
    )
    for address, verdict in (("10.88.0.14", "allowed"), ("10.88.0.11", "blocked")):
        to = tracer.trace(_HQ_SERVER, address, source_node="meraki:3:d:5001", **_HTTPS)
        assert to["verdict"] == verdict, address
        assert tracer.trace(address, _HQ_SERVER, **_HTTPS)["verdict"] == verdict, address


def test_a_name_two_users_share_is_the_one_whose_device_the_trace_starts_at():
    raw = build_sample_raw()
    other = next(u for u in raw["users"] if u["id"] == "9001")
    other["name"] = "Lee Park"
    other["info"] = {**other["info"], "name": "Lee Park", "email": "lee.park2@example.com"}
    blocked = _user_rule("9001", "Lee Park", direction="TO")
    tracer = _wan(blocked, _fw_rule(2, "Any", "ALLOW", direction="TO"), raw=raw)
    for address, device, status in (("10.88.0.11", _DANA, "blocked"), ("10.88.0.14", _LEE, "ok")):
        result = tracer.trace(address, _HQ_SERVER, **device, **_HTTPS, source_user="lee park")
        assert _firewall(result)[0] == status and result["source_user"] == "lee park", address
    # From anywhere else either may be meant.
    status, text = _firewall(tracer.trace("10.60.20.5", _HQ_SERVER, **_MADISON_OUT, source_user="lee park"))
    assert status == "unknown" and "2 users of the account are named lee park" in text


def test_a_user_typed_with_a_domain_starts_at_their_device_and_is_decided_as_them():
    tracer = _internet(_user_rule("9001", "Dana Reyes"))
    result = tracer.trace("10.60.20.5", _PUBLIC, **_HTTPS, source_user="EXAMPLE\\Dana Reyes")
    assert result["source"]["node"] == _DANA["source_node"] and result["source"]["address"] == "10.88.0.11"
    assert result["verdict"] == "blocked" and result["source_user"] == "EXAMPLE\\Dana Reyes"


def test_a_user_listed_with_a_domain_is_decided_as_them_by_the_plain_name():
    listed = json.dumps(build_sample_raw()).replace("Dana Reyes", "example\\\\Dana Reyes")
    tracer = _internet(
        _fw_rule(1, "Block by id", "BLOCK", source=_endpoint(user=[_ref("9001", "D. Reyes")])), raw=json.loads(listed)
    )
    result = tracer.trace("10.60.20.5", _PUBLIC, **_HTTPS, source_user="dana reyes")
    assert result["source"]["node"] == _DANA["source_node"] and result["verdict"] == "blocked"
    assert not [note for note in result["notes"] if note.startswith("No user collected")]


def test_the_replies_are_decided_for_no_user():
    # Dana may be reached from the servers, and the WAN firewall holds a rule against Dana's own connections.
    tracer = _wan(_user_rule("9001", "Dana Reyes", direction="TO"), _fw_rule(2, "Any", "ALLOW", direction="TO"))
    result = tracer.trace(_HQ_SERVER, "10.88.0.11", source_node="meraki:3:d:5001", **_HTTPS)
    assert "source_user" not in result and result["request"]["verdict"] == "allowed"
    assert result["reply"]["verdict"] == "allowed" and "Block by user" not in str(result["reply"])

    # Cato keeps state, so no rule is read for a reply. Did a rule set keep none, what a rule says of who
    # opened the connection could not be read off the end that answers it: Dana's, which is a remote user's.
    remote = _fw_rule(1, "Remote only", "BLOCK", connectionsOriginList=["REMOTE_CLIENT"], direction="TO")
    tracer = _wan(remote, _fw_rule(2, "Any", "ALLOW", direction="TO"))
    for node in tracer.snap_nodes.values():
        for policy in (node.get("forwarding") or {}).get("policies") or []:
            policy["stateful"] = False
    result = tracer.trace(_HQ_SERVER, "10.88.0.11", source_node="meraki:3:d:5001", **_HTTPS)
    assert result["request"]["verdict"] == "allowed"
    [(status, text)] = [
        (i["status"], i["text"])
        for hop in result["reply"]["hops"]
        for i in hop["items"]
        if i["where"] == "WAN firewall rules" and i["status"] != "info"
    ]
    assert status == "unknown" and "also matches on connection origin remote client" in text


def test_another_vendors_user_rules_are_not_decided_by_a_cato_connection():
    """What Sam's Client sends directly passes the branch MX the device is
    behind: who Cato knows it is from is not what that MX knows."""
    snapshots = _behind_branch()
    named = apps.criterion(apps.USER, "Sam Okafor", "user Sam Okafor", keys=["sam okafor"])
    mx = next(n for n in snapshots[1]["nodes"] if n["kind"] == "appliance")
    lan = next(p for p in mx["forwarding"]["policies"] if p["applies"] == "lan_in")
    lan["rules"].insert(0, rule(0, "deny", name="Sam", src_users=[named], unresolved=["user Sam Okafor"]))
    [user] = snapshots[2]["nodes"]
    user["identity"] = {"id": "1", "name": "Sam Okafor", "email": "", "origin": "REMOTE_CLIENT"}
    tracer = _behind_tracer(snapshots)
    start = {"source_node": f"meraki:2:{user['id']}"}

    def rules(result: dict) -> list[tuple[str, str]]:
        return [
            (i["status"], i["text"])
            for h in result["request"]["hops"]
            for i in h["items"]
            if i["where"] == "Layer 3 firewall rules"
        ]

    connected = tracer.trace("10.41.0.5", "10.0.10.20", **start, **_HTTPS)
    assert connected["source_user"] == "Sam Okafor"
    [(status, text)] = rules(connected)
    assert status == "unknown" and "also matches on user Sam Okafor, which Plexus cannot evaluate." in text
    asked = tracer.trace("10.41.0.5", "10.0.10.20", **start, **_HTTPS, source_user="Sam Okafor")
    assert rules(asked)[0][0] == "blocked"


# ── Network rules (the egress) ───────────────────────────────────────────────


def test_a_connected_users_group_picks_the_egress():
    raw = build_sample_raw()
    raw["internet_firewall"]["rules"] = [_fw_rule(1, "Allow all", "ALLOW")]
    contractors = _endpoint(usersGroup=[_ref("g-2", "Contractors")])
    raw["wan_network"]["rules"] = [
        network_rule(1, "Contractors out", "NAT", source=contractors, allocation=[dict(NAT_NEW_YORK)])
    ]
    tracer = _cato_tracer(raw)

    def egress(address: str, start: dict) -> str:
        hops = tracer.trace(address, _PUBLIC, **start, **_HTTPS)["request"]["hops"]
        return " ".join(i["text"] for h in hops for i in h["items"] if i["where"].startswith("Network rule"))

    # Another address than the one collected: the group is Dana, not the address Dana had.
    for address in ("10.88.0.11", "10.88.0.99"):
        assert egress(address, _DANA).startswith("Rule 1 Contractors out routes it: NAT out of the allocated IP ")
    assert "Contractors out" not in egress("10.88.0.13", _PRIYA)


# ── The parts a rule carries ─────────────────────────────────────────────────


def test_an_exception_keeps_only_what_it_matches_on():
    built = exception("Web", "exception Web", [("tcp", "443")], {"src": ["any"], "dst": ["any"], "unresolved": []})
    assert built == {
        "name": "Web",
        "text": "exception Web",
        "services": [["tcp", "443"]],
        "src": ["any"],
        "dst": ["any"],
        "unresolved": [],
    }
    # No service is every service.
    assert exception("All", "exception All", None, {"src": [], "dst": [], "conditions": []})["services"] == [
        ["any", "any"]
    ]


def test_the_group_of_every_site_decides_a_source_no_user_is_known_for():
    sites = [apps.criterion(apps.SYSTEM_GROUP, "All Sites", "system group All Sites")]
    users = [apps.criterion(apps.SYSTEM_GROUP, "All Users", "system group All Users")]
    at_site, remote = identity.Who(origin="SITE"), identity.Who(origin="REMOTE_CLIENT")
    assert apps.decides_source(sites, at_site) and not apps.decides_source(users, at_site)
    assert not apps.decides_source(sites, remote) and not apps.decides_source(sites, identity.Who())
    known = identity.Who(name="dana", users=(("dana",),))
    assert apps.decides_source(users, known)
    assert not apps.decides_source([], known) and not apps.decides_source(None, known)
