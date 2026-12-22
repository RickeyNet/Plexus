"""MCP IPAM tools (``netcontrol.mcp.tools.ipam``).

``ipam_next_prefix``: the answer of ``GET /api/ipam/next-prefix`` through
the same function; the route's errors as tool errors; the ``ipam`` category
and feature; an unscoped owner and one limited by access group scope rules
(an aggregate of another tenant is "not found", as on the route).

``ipam_address_lookup``: the answer of ``GET /api/ipam/address/{ip}``
through the same function for a known, an unknown and an invalid address;
the MAC address only with ``mac-tracking``; an owner limited to inventory
groups gets what the route gives that user.

``ipam_subnets``: the subnets of ``GET /api/ipam/overview`` fullest first;
the text, holder and minimum percent filters; the limit (default 25, at
most 100) beside the total; an owner limited by scope rules gets the
subnets the route gives that user.

Every name, address and MAC below is invented test data."""

from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
import routes.database as db
from netcontrol.mcp import auth, registry
from netcontrol.object_scope import MCP_SCOPED_DETAIL
from netcontrol.routes import state

from mcp_helpers import (
    TOKENS,
    CsrfClient,
    admin_client,
    call,
    create_token,
    create_user,
    scope_rule_client,
    user_client,
)

API = "/api/ipam"
NEXT = f"{API}/next-prefix"
TOOL = "ipam_next_prefix"
UNKNOWN = (f"Unknown tool: {TOOL}", True)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    registry.load_tools()
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    return admin_client(monkeypatch, request)


def _ok(resp, status: int = 200) -> dict:
    assert resp.status_code == status, resp.text
    return resp.json()


def _define(admin: CsrfClient, subnet: str, **extra) -> dict:
    return _ok(admin.post(f"{API}/prefixes", json={"subnet": subnet, **extra}), 201)["prefix"]


def _aggregate(admin: CsrfClient, prefix: str, tenant_id: int | None = None) -> int:
    rirs = _ok(admin.get(f"{API}/rirs"))["rirs"]
    rir = rirs[0] if rirs else _ok(admin.post(f"{API}/rirs", json={"name": "RFC 5737"}), 201)
    body = {"prefix": prefix, "rir_id": rir["id"], "tenant_id": tenant_id}
    return int(_ok(admin.post(f"{API}/aggregates", json=body), 201)["id"])


def _tenant(admin: CsrfClient, name: str) -> int:
    return int(_ok(admin.post("/api/organization/tenants", json={"name": name}), 201)["id"])


def _user_id(admin: CsrfClient, username: str) -> int:
    return next(int(u["id"]) for u in _ok(admin.get("/api/admin/users")) if u["username"] == username)


def _ctx(token: str) -> auth.McpContext:
    ctx = asyncio.run(auth.resolve_token(token))
    assert ctx is not None
    return ctx


def _tool(ctx: auth.McpContext, args: dict, tool: str = TOOL) -> tuple:
    return asyncio.run(call(ctx, tool, args))


def test_the_tool_answers_what_the_route_answers(admin):
    agg = _aggregate(admin, "198.51.100.0/24")
    lab = _ok(admin.post(f"{API}/namespaces", json={"name": "Lab"}), 201)["id"]
    _define(admin, "198.51.100.0/26")
    _define(admin, "198.51.100.64/26", vrf="RED")
    _define(admin, "192.0.2.0/25", namespace_id=lab)
    assert "ipam" in _ok(admin.get(TOKENS))["categories"]
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))

    cases = [
        {"parent": "198.51.100.0/24", "length": 26, "count": 4},
        {"aggregate_id": agg, "length": 27, "count": 32},
        {"parent": "198.51.100.0/24", "length": 26, "vrf": "RED", "count": 2},
        {"parent": "192.0.2.0/24", "length": 26, "namespace_id": lab, "count": 4},
        {"parent": "198.51.100.0/24", "length": 26},
    ]
    answers = []
    for args in cases:
        data, is_error = _tool(ctx, args)
        assert is_error is False, (args, data)
        assert data == _ok(admin.get(NEXT, params=args)), args
        answers.append(data)
    # In the default VRF the RED subnet leaves its block free; in the
    # aggregate every subnet inside it takes space, of any VRF.
    assert answers[0] == {
        "parent": "198.51.100.0/24",
        "aggregate_id": None,
        "length": 26,
        "vrf": "",
        "namespace_id": 1,
        "prefixes": ["198.51.100.64/26", "198.51.100.128/26", "198.51.100.192/26"],
    }
    assert (answers[1]["parent"], answers[1]["aggregate_id"]) == ("198.51.100.0/24", agg)
    assert answers[1]["prefixes"] == [f"198.51.100.{n}/27" for n in (128, 160, 192, 224)]
    assert answers[2]["prefixes"] == ["198.51.100.0/26", "198.51.100.128/26"]
    assert (answers[3]["namespace_id"], answers[3]["prefixes"]) == (lab, ["192.0.2.128/26", "192.0.2.192/26"])
    assert answers[4]["prefixes"] == ["198.51.100.64/26"]
    # A whole number sent as 27.0 passes the schema and is read as 27.
    data, is_error = _tool(ctx, {"aggregate_id": float(agg), "length": 27.0, "count": 32})
    assert (is_error, data) == (False, answers[1])

    events = asyncio.run(db.get_audit_events(limit=50, category="mcp"))
    calls = [json.loads(e["detail"]) for e in events if e["action"] == "tool_call"]
    assert sum(1 for c in calls if c["tool"] == TOOL and c["outcome"] == "ok") == len(cases) + 1


def test_the_route_errors_come_back_as_tool_errors(admin):
    lab = _ok(admin.post(f"{API}/namespaces", json={"name": "Lab"}), 201)["id"]
    _ok(admin.post(f"{API}/vrfs", json={"name": "LABNET", "namespace_id": lab}), 201)
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))
    cases = [
        ({"length": 26}, "Give a parent prefix or an aggregate_id."),
        ({"parent": "  ", "length": 26}, "Give a parent prefix or an aggregate_id."),
        (
            {"parent": "192.0.2.0/24", "aggregate_id": 1, "length": 26},
            "Give a parent prefix or an aggregate_id, not both.",
        ),
        ({"parent": "not-a-prefix", "length": 26}, "CIDR"),
        ({"parent": "192.0.2.7/24", "length": 26}, "did you mean 192.0.2.0/24"),
        (
            {"parent": "192.0.2.0/24", "length": 24},
            "The length must be from 25 to 32 for the IPv4 prefix 192.0.2.0/24.",
        ),
        ({"parent": "192.0.2.1", "length": 32}, "192.0.2.1/32 is one address; it holds no smaller block."),
        ({"aggregate_id": 999, "length": 26}, "Aggregate not found"),
        (
            {"parent": "192.0.2.0/24", "length": 26, "namespace_id": 999},
            "Unknown id: namespace_id. No record with id 999.",
        ),
        ({"parent": "192.0.2.0/24", "length": 26, "vrf": "LABNET", "namespace_id": 1}, "is in another namespace"),
        # The argument schema, before the handler runs.
        ({"parent": "192.0.2.0/24", "length": 26, "count": 33}, f"Invalid arguments for {TOOL}: count"),
        ({"parent": "192.0.2.0/24", "length": 26, "count": 0}, f"Invalid arguments for {TOOL}: count"),
        ({"parent": "192.0.2.0/24"}, "'length' is a required property"),
        ({"parent": "192.0.2.0/24", "length": 26, "tenant_id": 1}, "tenant_id"),
        ({"parent": "192.0.2.0/24", "length": "26"}, f"Invalid arguments for {TOOL}: length"),
    ]
    for args, needle in cases:
        text, is_error = _tool(ctx, args)
        assert is_error is True, (args, text)
        assert needle in text, (args, text)
    # A full range is an empty list, not an error.
    _define(admin, "192.0.2.0/25")
    _define(admin, "192.0.2.128/25")
    data, is_error = _tool(ctx, {"parent": "192.0.2.0/24", "length": 30})
    assert (is_error, data["prefixes"]) == (False, [])


def test_the_tool_needs_the_ipam_category_and_feature(admin):
    agg = _aggregate(admin, "203.0.113.0/24", tenant_id=_tenant(admin, "west-co"))
    args = {"aggregate_id": agg, "length": 25}
    # An admin owner whose token lacks the category.
    assert _tool(_ctx(create_token(admin, categories=("inventory",), name="inventory-bot")), args) == UNKNOWN
    # An owner with the category on the token but without the ipam feature.
    plain = create_user(admin, "inventory-reader", features=["inventory"])
    assert _tool(_ctx(create_token(admin, owner=plain, categories=("ipam",), name="plain-bot")), args) == UNKNOWN
    # An unscoped owner with the feature (an access group covering every
    # object) reads every aggregate, of any tenant.
    reader = create_user(admin, "ipam-reader", features=["ipam"])
    ctx = _ctx(create_token(admin, owner=reader, categories=("ipam",), name="reader-bot"))
    assert ctx.object_scoped is False
    data, is_error = _tool(ctx, args)
    assert (is_error, data["prefixes"]) == (False, ["203.0.113.0/25"])


def test_a_scoped_owner_reads_only_the_aggregates_of_its_tenants(admin):
    t_a, t_b = _tenant(admin, "east-co"), _tenant(admin, "west-co")
    agg_a = _aggregate(admin, "198.51.100.0/24", tenant_id=t_a)
    agg_b = _aggregate(admin, "203.0.113.0/24", tenant_id=t_b)
    # A prefix of the other tenant still takes space.
    _define(admin, "198.51.100.0/25", tenant_id=t_b)
    rules = [{"model": "aggregate", "attribute": "tenant", "value_id": t_a}]
    scoped = scope_rule_client(admin, "east-reader", rules)
    owner = _user_id(admin, "east-reader")
    ctx = _ctx(create_token(admin, owner=owner, categories=("ipam",), name="east-bot"))

    # AI access refuses a token of a scoped owner before any tool runs.
    assert ctx.object_scoped is True
    assert _tool(ctx, {"aggregate_id": agg_a, "length": 25}) == (MCP_SCOPED_DETAIL, True)

    # The tool applies the owner's scope itself, as the route does for the
    # same user: shown with that refusal lifted.
    lifted = dataclasses.replace(ctx, object_scoped=False)
    for args in (
        {"aggregate_id": agg_a, "length": 25},
        {"parent": "198.51.100.0/24", "length": 25},
    ):
        data, is_error = _tool(lifted, args)
        assert (is_error, data) == (False, _ok(scoped.get(NEXT, params=args))), args
        assert data["prefixes"] == ["198.51.100.128/25"]
    assert _tool(lifted, {"aggregate_id": agg_b, "length": 25}) == ("Aggregate not found", True)
    assert scoped.get(NEXT, params={"aggregate_id": agg_b, "length": 25}).status_code == 404
    # An unknown aggregate gives the same answer.
    assert _tool(lifted, {"aggregate_id": 999, "length": 25}) == ("Aggregate not found", True)


# ── ipam_address_lookup ──────────────────────────────────────────────────────

LOOKUP = "ipam_address_lookup"
ADDRESS = f"{API}/address"
MAC = "00:00:5e:00:53:04"


def _host(admin: CsrfClient, group: str, name: str, ip: str) -> tuple[int, int]:
    """A new inventory group with one host: (group id, host id)."""
    group_id = int(_ok(admin.post("/api/inventory", json={"name": group}), 201)["id"])
    host = _ok(admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": ip}), 201)
    return group_id, int(host["id"])


async def _arp(*rows: tuple[int, str, str, str]) -> None:
    """ARP rows (host id, address, MAC, VRF) seen now."""
    conn = await db.get_db()
    try:
        for row in rows:
            await conn.execute("INSERT INTO arp_table (host_id, ip_address, mac_address, vrf) VALUES (?, ?, ?, ?)", row)
        await conn.commit()
    finally:
        await conn.close()


@pytest.fixture
def network(admin) -> dict[str, int]:
    """Two inventory groups with one switch each, both holding 192.0.2.20
    (a conflict); the subnet 192.0.2.0/24 in the global table and in VRF
    blue; a laptop the east switch sees at 192.0.2.4, and a device it sees
    at 192.0.2.50 in VRF blue."""
    east, east_sw = _host(admin, "east-site", "east-sw-01", "192.0.2.20")
    west, _ = _host(admin, "west-site", "west-sw-01", "192.0.2.20")
    _define(admin, "192.0.2.0/24")
    _define(admin, "192.0.2.0/24", vrf="blue")
    asyncio.run(_arp((east_sw, "192.0.2.4", MAC, ""), (east_sw, "192.0.2.50", "00:00:5e:00:53:50", "blue")))
    return {"east": east, "west": west}


def test_the_address_lookup_answers_what_the_route_answers(admin, network):
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))
    cases = [
        {"ip": "192.0.2.4"},  # known: in a subnet and seen
        {"ip": "192.0.2.20"},  # known: on two hosts
        {"ip": "192.0.2.50", "vrf": "blue"},
        {"ip": "192.0.2.50", "vrf": ""},  # the global table only
        {"ip": "203.0.113.9"},  # unknown: no subnet, never seen
        {"ip": "2001:db8::9"},
    ]
    answers = []
    for args in cases:
        data, is_error = _tool(ctx, args, LOOKUP)
        assert is_error is False, (args, data)
        params = {"vrf": args["vrf"]} if "vrf" in args else {}
        assert data == _ok(admin.get(f"{ADDRESS}/{args['ip']}", params=params)), args
        answers.append(data)
    seen, conflict, blue, not_blue, unknown, unknown_v6 = answers
    assert (seen["matched_subnet"]["subnet"], seen["matched_subnet"]["vrf_name"]) == ("192.0.2.0/24", "")
    assert seen["seen"]["last_seen"] and seen["seen"]["mac_address"] == MAC
    assert (seen["is_conflict"], seen["conflict_groups"]) == (False, [])
    assert conflict["is_conflict"] is True
    assert len(conflict["conflict_groups"]) == 2
    assert (blue["vrf_name"], blue["matched_subnet"]["vrf_name"]) == ("blue", "blue")
    assert blue["seen"]["seen_via"] == ["arp"]
    assert not_blue["seen"] is None
    for miss in (unknown, unknown_v6):
        assert (miss["matched_subnet"], miss["seen"], miss["is_conflict"]) == (None, None, False)
        assert miss["interfaces"] == [] and miss["seen_window_days"]
    # Spaces around the address are dropped.
    data, is_error = _tool(ctx, {"ip": " 192.0.2.4 "}, LOOKUP)
    assert (is_error, data) == (False, seen)


def test_an_invalid_address_is_a_tool_error(admin, network):
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))
    cases = [
        ({"ip": "not-an-ip"}, "Invalid IP address"),
        ({"ip": "192.0.2.300"}, "Invalid IP address"),
        ({"ip": "192.0.2.0/24"}, "Invalid IP address"),
        ({"ip": ""}, "Invalid IP address"),
        # The argument schema, before the handler runs.
        ({}, "'ip' is a required property"),
        ({"ip": 3221225988}, f"Invalid arguments for {LOOKUP}: ip"),
        ({"ip": "192.0.2.4", "vrf": 7}, f"Invalid arguments for {LOOKUP}: vrf"),
        ({"ip": "192.0.2.4", "group_id": 1}, "group_id"),
    ]
    for args, needle in cases:
        text, is_error = _tool(ctx, args, LOOKUP)
        assert is_error is True, (args, text)
        assert needle in text, (args, text)
    assert admin.get(f"{ADDRESS}/not-an-ip").status_code == 400


def test_the_address_lookup_needs_the_ipam_category_and_feature(admin, network):
    args = {"ip": "192.0.2.4"}
    unknown = (f"Unknown tool: {LOOKUP}", True)
    assert _tool(_ctx(create_token(admin, categories=("inventory",), name="inventory-bot")), args, LOOKUP) == unknown
    plain = create_user(admin, "inventory-reader", features=["inventory"])
    ctx = _ctx(create_token(admin, owner=plain, categories=("ipam",), name="plain-bot"))
    assert _tool(ctx, args, LOOKUP) == unknown


def test_the_mac_of_a_seen_address_needs_mac_tracking(admin, network):
    ipam_only = user_client(admin, "ipam-only", features=["ipam"])
    ctx = _ctx(create_token(admin, owner=_user_id(admin, "ipam-only"), categories=("ipam",), name="ipam-only-bot"))
    data, is_error = _tool(ctx, {"ip": "192.0.2.4"}, LOOKUP)
    assert (is_error, data) == (False, _ok(ipam_only.get(f"{ADDRESS}/192.0.2.4")))
    assert data["seen"]["last_seen"] and data["seen"]["mac_address"] == ""

    both = user_client(admin, "ipam-mac", features=["ipam", "mac-tracking"])
    ctx = _ctx(create_token(admin, owner=_user_id(admin, "ipam-mac"), categories=("ipam",), name="ipam-mac-bot"))
    data, is_error = _tool(ctx, {"ip": "192.0.2.4"}, LOOKUP)
    assert (is_error, data) == (False, _ok(both.get(f"{ADDRESS}/192.0.2.4")))
    assert data["seen"]["mac_address"] == MAC


def test_a_scoped_owner_looks_up_only_what_its_groups_hold(admin, network):
    # Limited to the west group: the east switch, its ARP table and the
    # subnets defined in Plexus (of no tenant in the scope) are out of reach.
    scoped = user_client(admin, "west-reader", features=["ipam", "mac-tracking"], read_groups=[network["west"]])
    ctx = _ctx(create_token(admin, owner=_user_id(admin, "west-reader"), categories=("ipam",), name="west-bot"))
    assert ctx.object_scoped is True
    assert _tool(ctx, {"ip": "192.0.2.4"}, LOOKUP) == (MCP_SCOPED_DETAIL, True)

    # The tool applies the owner's scope itself: shown with that refusal lifted.
    lifted = dataclasses.replace(ctx, object_scoped=False)
    whole = _ok(admin.get(f"{ADDRESS}/192.0.2.4"))
    data, is_error = _tool(lifted, {"ip": "192.0.2.4"}, LOOKUP)
    assert (is_error, data) == (False, _ok(scoped.get(f"{ADDRESS}/192.0.2.4")))
    # The east switch saw it; the west reader does not.
    assert whole["seen"]["mac_address"] == MAC and data["seen"] is None
    assert data != whole

    # Its own host is known; the second holder, in the east group, is not,
    # so there is no conflict to show.
    data, is_error = _tool(lifted, {"ip": "192.0.2.20"}, LOOKUP)
    assert (is_error, data) == (False, _ok(scoped.get(f"{ADDRESS}/192.0.2.20")))
    assert _ok(admin.get(f"{ADDRESS}/192.0.2.20"))["is_conflict"] is True
    assert (data["is_conflict"], data["conflict_groups"]) == (False, [])


# ── ipam_subnets ─────────────────────────────────────────────────────────────

SUBNETS = "ipam_subnets"
OVERVIEW = f"{API}/overview"


async def _interface(host_id: int, name: str, address: str, network: str) -> None:
    """A device interface address: the host holds ``network`` (On-prem)."""
    conn = await db.get_db()
    try:
        await conn.execute(
            """INSERT INTO interface_addresses
               (host_id, interface, interface_key, address, prefix_length, network, vrf_name, role, protocol, svi_vid)
               VALUES (?, ?, ?, ?, ?, ?, '', 'primary', 'ipv4', 0)""",
            (host_id, name, name.lower(), address, int(network.split("/")[1]), network),
        )
        await conn.commit()
    finally:
        await conn.close()


def _listed(client: CsrfClient) -> list[dict]:
    """The route's subnets as the tool lists them, fullest first."""
    rows = [
        {
            "subnet": s["subnet"],
            "vrf": s["vrf_name"],
            "holders": s["used_by"],
            "used": s["in_use_address_count"],
            "free": s["available_address_count"],
            "usable": s["total_count"],
            "percent": s["utilization_pct"],
        }
        for s in _ok(client.get(OVERVIEW))["subnets"]
    ]
    return sorted(rows, key=lambda r: -r["percent"])


def _names(data: dict) -> list[tuple[str, str]]:
    return [(row["subnet"], row["vrf"]) for row in data["subnets"]]


FULL, HALF, SIXTH, EMPTY = (
    ("203.0.113.0/30", ""),
    ("192.0.2.0/30", ""),
    ("198.51.100.0/29", ""),
    ("198.51.100.64/26", "blue"),
)


@pytest.fixture
def space(admin) -> dict[str, int]:
    """Four subnets: 203.0.113.0/30 defined in Plexus with both addresses
    on hosts (full), 192.0.2.0/30 held by a switch interface (half),
    198.51.100.0/29 defined in Plexus with one host (a sixth), and
    198.51.100.64/26 of tenant east-co in VRF blue (empty)."""
    east = _tenant(admin, "east-co")
    _define(admin, "203.0.113.0/30")
    _host(admin, "edge-a", "edge-rtr-01", "203.0.113.1")
    _host(admin, "edge-b", "edge-rtr-02", "203.0.113.2")
    _, core = _host(admin, "core-site", "core-sw-01", "192.0.2.1")
    asyncio.run(_interface(core, "Vlan10", "192.0.2.1", "192.0.2.0/30"))
    _define(admin, "198.51.100.0/29")
    _host(admin, "lab-site", "lab-sw-01", "198.51.100.1")
    _define(admin, "198.51.100.64/26", vrf="blue", tenant_id=east)
    return {"east": east}


def test_the_subnets_are_listed_fullest_first(admin, space):
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))
    data, is_error = _tool(ctx, {}, SUBNETS)
    assert is_error is False, data
    assert data == {"total": 4, "limit": 25, "subnets": _listed(admin)}
    assert _names(data) == [FULL, HALF, SIXTH, EMPTY]
    assert data["subnets"][0] == {
        "subnet": "203.0.113.0/30",
        "vrf": "",
        "holders": ["Plexus"],
        "used": 2,
        "free": 0,
        "usable": 2,
        "percent": 100.0,
    }
    assert [row["percent"] for row in data["subnets"]] == [100.0, 50.0, 16.7, 0.0]
    assert data["subnets"][1]["holders"] == ["On-prem"]
    assert (data["subnets"][3]["used"], data["subnets"][3]["free"]) == (0, 62)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        # Text: part of a subnet, of a VRF name, of a holder name; case ignored.
        ({"text": "198.51.100."}, [SIXTH, EMPTY]),
        ({"text": "BLU"}, [EMPTY]),
        ({"text": "on-prem"}, [HALF]),
        ({"text": "no-such-thing"}, []),
        # Holder: the whole name, case ignored; part of one is no match.
        ({"holder": "Plexus"}, [FULL, SIXTH, EMPTY]),
        ({"holder": "on-prem"}, [HALF]),
        ({"holder": "Plex"}, []),
        # Minimum percent: at least that full.
        ({"min_percent": 50}, [FULL, HALF]),
        ({"min_percent": 16.7}, [FULL, HALF, SIXTH]),
        ({"min_percent": 50.1}, [FULL]),
        ({"min_percent": 0}, [FULL, HALF, SIXTH, EMPTY]),
        # Together: every filter must match.
        ({"text": "198.51.100.", "holder": "plexus", "min_percent": 10}, [SIXTH]),
    ],
)
def test_each_filter_narrows_the_subnets(admin, space, args, expected):
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))
    data, is_error = _tool(ctx, args, SUBNETS)
    assert is_error is False, data
    assert (_names(data), data["total"]) == (expected, len(expected))


def test_the_limit_cuts_the_list_and_the_total_counts_every_match(admin, space):
    ctx = _ctx(create_token(admin, categories=("ipam",), name="ipam-bot"))
    data, _ = _tool(ctx, {"limit": 2}, SUBNETS)
    assert (_names(data), data["total"], data["limit"]) == ([FULL, HALF], 4, 2)
    data, _ = _tool(ctx, {"limit": 1, "holder": "Plexus", "min_percent": 10}, SUBNETS)
    assert (_names(data), data["total"]) == ([FULL], 2)

    # 26 more subnets, 30 in all: 25 by default, all of them when asked.
    for third in range(26):
        _define(admin, f"203.0.113.{64 + 4 * third}/30")
    data, _ = _tool(ctx, {}, SUBNETS)
    assert (len(data["subnets"]), data["total"], data["limit"]) == (25, 30, 25)
    assert _names(data)[:3] == [FULL, HALF, SIXTH]
    data, _ = _tool(ctx, {"limit": 100}, SUBNETS)
    assert (len(data["subnets"]), data["total"]) == (30, 30)
    assert data["subnets"] == _listed(admin)

    # More than 100, less than 1 and a percent out of range are refused.
    for args in ({"limit": 101}, {"limit": 0}, {"min_percent": 101}, {"min_percent": -1}, {"group": "core-site"}):
        _, is_error = _tool(ctx, args, SUBNETS)
        assert is_error is True, args


def test_the_subnet_list_needs_the_ipam_category_and_feature(admin, space):
    unknown = (f"Unknown tool: {SUBNETS}", True)
    assert _tool(_ctx(create_token(admin, categories=("inventory",), name="inv-bot")), {}, SUBNETS) == unknown
    owner = create_user(admin, "no-ipam", features=["inventory"])
    assert (
        _tool(_ctx(create_token(admin, owner=owner, categories=("ipam",), name="no-ipam-bot")), {}, SUBNETS) == unknown
    )


def test_a_scoped_owner_lists_only_the_subnets_in_its_scope(admin, space):
    # Limited to the prefixes of tenant east-co: the other tenants' subnets
    # and the hosts and interfaces of every inventory group are out of reach.
    rules = [{"model": "ipam_prefix", "attribute": "tenant", "value_id": space["east"]}]
    scoped = scope_rule_client(admin, "east-reader", rules)
    ctx = _ctx(create_token(admin, owner=_user_id(admin, "east-reader"), categories=("ipam",), name="east-bot"))
    assert ctx.object_scoped is True
    assert _tool(ctx, {}, SUBNETS) == (MCP_SCOPED_DETAIL, True)

    # The tool applies the owner's scope itself: shown with that refusal lifted.
    lifted = dataclasses.replace(ctx, object_scoped=False)
    data, is_error = _tool(lifted, {}, SUBNETS)
    assert (is_error, data) == (False, {"total": 1, "limit": 25, "subnets": _listed(scoped)})
    assert _names(data) == [EMPTY]
    # A filter cannot reach past the scope.
    for args in ({"text": "203.0.113."}, {"holder": "On-prem"}, {"min_percent": 50}):
        assert _tool(lifted, args, SUBNETS) == ({"total": 0, "limit": 25, "subnets": []}, False), args
