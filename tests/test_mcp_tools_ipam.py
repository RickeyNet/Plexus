"""MCP IPAM tool ``ipam_next_prefix`` (``netcontrol.mcp.tools.ipam``): the
answer of ``GET /api/ipam/next-prefix`` through the same function; the
route's errors as tool errors; the ``ipam`` category and feature; an
unscoped owner and one limited by access group scope rules (an aggregate
of another tenant is "not found", as on the route)."""

from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
import routes.database as db
from netcontrol.mcp import auth, registry
from netcontrol.object_scope import MCP_SCOPED_DETAIL
from netcontrol.routes import state

from mcp_helpers import TOKENS, CsrfClient, admin_client, call, create_token, create_user, scope_rule_client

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


def _tool(ctx: auth.McpContext, args: dict) -> tuple:
    return asyncio.run(call(ctx, TOOL, args))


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
