"""Tests for the Cato Networks topology integration.

Covers the pipeline with no network access:
  * CatoClient  - API key header, GraphQL errors, rate-limit retry, URL trust
  * collector   - reduced-query fallback, best-effort users/ranges, paging
  * normalize   - sites, Sockets, WAN links, PoPs, remote users, subnets
  * unified     - a Cato snapshot merges into the Topology graph as-is
  * HTTP API    - account CRUD, sample build, merged /api/topology, subnets,
                  node details, deep search, collection job
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime

import httpx
import netcontrol.app as app_module
import pytest
from netcontrol.integrations.availability import clean_entity_types
from netcontrol.integrations.cato.client import CatoApiError, CatoClient, validate_base_url
from netcontrol.integrations.cato.collector import (
    MAX_DEFAULT_USER_RANGES,
    POLICIES,
    SITES_QUERY_WAN,
    collect_account,
    sanitize_options,
    user_ranges,
)
from netcontrol.integrations.cato.normalize import (
    ASSUMED_POOL_NAME,
    ASSUMED_POOL_RULE,
    CATO_DEFAULT_USER_RANGE,
    CLOUD_NODE_ID,
    CLOUD_SITE_ID,
    DEFAULT_POOL_NAME,
    DEFAULT_POOL_RULE,
    POP_SITE_ID,
    UNPOOLED_USERS_PATH,
    USER_NODE_PREFIX,
    USERS_SITE_ID,
    VPN_POOL_TITLE,
    _Builder,
    build_snapshot,
)
from netcontrol.integrations.cato.sample import build_sample_raw
from netcontrol.integrations.meraki.normalize import InventoryIndex
from netcontrol.integrations.meraki.subnets import subnet_index, subnets_containing
from netcontrol.integrations.meraki.unified import graph_to_snapshot, merge_meraki_into_graph, node_details
from netcontrol.integrations.remote_users import DIRECTORY_KEY, SECTION_TITLE, apply_user_directory

# ── Client ───────────────────────────────────────────────────────────────────


def _client(handler, **kwargs) -> CatoClient:
    kwargs.setdefault("requests_per_second", 1000)
    return CatoClient("test-key", transport=httpx.MockTransport(handler), **kwargs)


def _operation(request: httpx.Request) -> dict:
    return json.loads(request.content)


@pytest.mark.asyncio
async def test_client_posts_query_with_api_key_header():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == "https://api.catonetworks.com/api/v1/graphql2"
        assert request.headers["x-api-key"] == "test-key"
        body = _operation(request)
        assert body["variables"] == {"accountID": "42"} and "query" in body
        return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42"}}})

    async with _client(handler) as client:
        data = await client.query("q", "query q { x }", {"accountID": "42"})
    assert data == {"accountSnapshot": {"id": "42"}}


@pytest.mark.asyncio
async def test_client_turns_graphql_errors_into_exceptions_with_detail():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "errors": [
                    {"message": 'Cannot query field "nope" on type "SiteSnapshot".'},
                    {"message": 'Cannot query field "keys" on type "HaStatus".'},
                ]
            },
        )

    async with _client(handler) as client:
        with pytest.raises(CatoApiError) as excinfo:
            await client.query("q", "query q { x }")
    assert excinfo.value.graphql is True and excinfo.value.status_code is None
    # Every refused field is reported, so one collection names them all.
    assert '"nope"' in excinfo.value.detail and '"keys"' in excinfo.value.detail


@pytest.mark.asyncio
async def test_client_retries_rate_limit_then_succeeds(monkeypatch):
    import netcontrol.integrations.cato.client as client_module

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429)
        if calls["n"] == 2:
            return httpx.Response(200, json={"errors": [{"message": "Rate limit exceeded for accountSnapshot"}]})
        return httpx.Response(200, json={"data": {"ok": True}})

    async with _client(handler) as client:
        assert await client.query("q", "query q { x }") == {"ok": True}
        assert client.stats["rate_limited"] == 2


@pytest.mark.asyncio
async def test_client_does_not_retry_a_rejected_key():
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401)

    async with _client(handler) as client:
        with pytest.raises(CatoApiError) as excinfo:
            await client.query("q", "query q { x }")
    assert excinfo.value.status_code == 401 and calls["n"] == 1


def test_base_url_must_be_https_cato():
    assert validate_base_url("") == "https://api.catonetworks.com/api/v1/graphql2"
    assert validate_base_url("https://api.us1.catonetworks.com/api/v1/graphql2/").startswith("https://api.us1.")
    for bad in (
        "http://api.catonetworks.com/api/v1/graphql2",
        "https://evil.example.com/api/v1/graphql2",
        "https://catonetworks.com.evil.example/graphql2",
    ):
        with pytest.raises(ValueError):
            validate_base_url(bad)


# ── Collector ────────────────────────────────────────────────────────────────


def test_sanitize_options_defaults_and_coerces():
    opts = sanitize_options({"include_users": 0, "site_name_contains": "  branch ", "bogus": 1})
    assert opts["include_users"] is False and opts["include_ranges"] is True
    assert opts["site_name_contains"] == "branch" and "bogus" not in opts
    assert opts["include_client_reports"] is True
    assert sanitize_options({"include_client_reports": ""})["include_client_reports"] is False
    assert opts["default_user_range"] == ""


def test_sanitize_options_keeps_the_default_user_range_canonical():
    text = " 10.41.0.1/16,198.51.100.0/24  10.41.0.0/16, bogus 2001:db8::/48,192.0.2.7 "
    assert sanitize_options({"default_user_range": text})["default_user_range"] == (
        "10.41.0.0/16, 198.51.100.0/24, 192.0.2.7/32"
    )
    assert user_ranges("bogus, 2001:db8::/48") == [] and user_ranges(None) == []
    many = ", ".join(f"198.51.100.{n}/32" for n in range(MAX_DEFAULT_USER_RANGES + 3))
    assert len(user_ranges(many)) == MAX_DEFAULT_USER_RANGES


@pytest.mark.asyncio
async def test_collect_account_falls_back_and_stays_best_effort():
    sample = build_sample_raw()
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        name, variables = body["operationName"], body["variables"]
        seen.append((name, variables))
        if name == "plexusSites":
            return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "hostCount"'}]})
        if name == "plexusSitesWan":
            return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "haRole"'}]})
        if name == "plexusSitesBasic":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusUsers":
            return httpx.Response(403)
        if name == "plexusBgpPeersOfSite":
            return httpx.Response(200, json={"data": {"site": {"bgpPeerList": {"bgpPeer": [], "total": 0}}}})
        if name in ("plexusSplitTunnel", "plexusGlobalIpRanges"):
            return httpx.Response(403)
        # The registry of SDP users is refused: recorded, and the map still builds.
        if variables["type"] == "vpnUser":
            return httpx.Response(403)
        # entityLookup: the large page is refused, the default page size works.
        if variables["limit"] == 1000:
            return httpx.Response(200, json={"errors": [{"message": "limit too large"}]})
        items = sample["ranges"] if variables["type"] == "siteRange" else sample["interfaces"]
        page = items[variables["from"] : variables["from"] + 2]
        return httpx.Response(200, json={"data": {"entityLookup": {"total": len(items), "items": page}}})

    progress: list[dict] = []
    async with _client(handler) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "site_name_contains": "branch",
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
                "include_client_reports": False,
            },
            progress.append,
        )

    assert [s["info"]["name"] for s in raw["sites"]] == ["Branch-Madison", "Branch-Denver"]
    assert raw["users"] == []
    assert len(raw["ranges"]) == len(sample["ranges"]) and len(raw["interfaces"]) == len(sample["interfaces"])
    scopes = [e["path"] for e in raw["errors"]]
    assert scopes == [
        "accountSnapshot.sites (full detail)",
        "accountSnapshot.sites (WAN links)",
        "accountSnapshot.users",
        "entityLookup vpnUser",
        "policy.splitTunnel",
        "object.globalIpRangeList",
    ]
    assert "hostCount" in raw["errors"][0]["message"] and raw["errors"][2]["status"] == 403
    # Refused: not collected, which the normalizer tells from a policy with no rules.
    assert raw["split_tunnel"] is None and raw["global_ip_ranges"] is None
    assert progress[-1]["phase"] == "collected" and progress[-1]["calls_done"] == progress[-1]["calls_total"]
    assert raw["wan_firewall"] is None and raw["internet_firewall"] is None
    assert raw["bgp_peers"] == []
    assert raw["vpn_users"] is None
    # The reduced snapshot still builds a map.
    snapshot = build_snapshot(raw)
    assert snapshot["summary"]["sites"] == 2
    assert snapshot["remote_user_directory"] == {"node_id": CLOUD_NODE_ID, "users": []}


@pytest.mark.asyncio
async def test_collect_account_keeps_the_wan_links_when_the_full_query_is_refused():
    # The WAN links' public addresses are what tie a vSocket to its cloud instance.
    sample = build_sample_raw()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        name = _operation(request)["operationName"]
        seen.append(name)
        if name == "plexusSites":
            return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "keys" on type "HaStatus"'}]})
        if name == "plexusSitesWan":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        raise AssertionError(name)

    async with _client(handler) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_ranges": False,
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
        )

    assert seen == ["plexusSites", "plexusSitesWan"]
    assert [e["path"] for e in raw["errors"]] == ["accountSnapshot.sites (full detail)"]
    wans = [n for n in build_snapshot(raw)["nodes"] if n["kind"] == "wan"]
    assert wans and all(n["ip"] for n in wans if n["status"] == "online")
    assert "tunnelRemoteIP" in SITES_QUERY_WAN and "haStatus" not in SITES_QUERY_WAN


@pytest.mark.asyncio
async def test_collect_account_falls_back_to_the_basic_user_query():
    sample = build_sample_raw()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        name = _operation(request)["operationName"]
        seen.append(name)
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusUsers":
            return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "recentConnections"'}]})
        if name == "plexusUsersBasic":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"users": sample["users"]}}})
        if name == "plexusLookup":
            assert _operation(request)["variables"]["type"] == "vpnUser"
            items = sample["vpn_users"]
            return httpx.Response(200, json={"data": {"entityLookup": {"total": len(items), "items": items}}})
        if name == "plexusUserDetails":
            # The registered users not in the snapshot's list, asked for by ID.
            assert _operation(request)["variables"]["userIDs"] == ["9006"]
            return httpx.Response(200, json={"data": {"accountSnapshot": {"users": sample["vpn_user_details"]}}})
        if name == "plexusSplitTunnel":
            return _policy_response("splitTunnel", sample["split_tunnel"])
        if name == "plexusGlobalIpRanges":
            items = sample["global_ip_ranges"]
            return httpx.Response(200, json={"data": {"object": {"globalIpRangeList": {"items": items}}}})
        raise AssertionError(name)

    async with _client(handler) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_ranges": False,
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
                "include_client_reports": False,
            },
        )

    # The Split Tunnel policy, and the global IP ranges its rules name, come with the users.
    # Every registered SDP user is read with the users.
    assert seen == [
        "plexusSites",
        "plexusUsers",
        "plexusUsersBasic",
        "plexusLookup",
        "plexusUserDetails",
        "plexusSplitTunnel",
        "plexusGlobalIpRanges",
    ]
    assert len(raw["users"]) == len(sample["users"])
    assert raw["vpn_users"] == sample["vpn_users"]
    assert raw["vpn_user_details"] == sample["vpn_user_details"]
    assert [e["path"] for e in raw["errors"]] == ["accountSnapshot.users (full detail)"]


@pytest.mark.asyncio
async def test_collect_account_reads_the_users_not_connected_by_id_in_pages():
    sample = build_sample_raw()
    # 250 registered users the snapshot does not list: three pages of 100.
    extra = [{"entity": {"id": str(20000 + i), "name": f"User {i}", "type": "vpnUser"}} for i in range(250)]
    asked: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        name = body["operationName"]
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusUsers":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"users": sample["users"]}}})
        if name == "plexusLookup":
            items = sample["vpn_users"][:5] + extra
            return httpx.Response(200, json={"data": {"entityLookup": {"total": len(items), "items": items}}})
        if name == "plexusUserDetails":
            assert "users(userIDs: $userIDs)" in body["query"] and body["variables"]["accountID"] == "42"
            ids = body["variables"]["userIDs"]
            asked.append(ids)
            found = [{"id": i, "connectivityStatus": "disconnected", "deviceName": f"LT-{i}"} for i in ids]
            return httpx.Response(200, json={"data": {"accountSnapshot": {"users": found}}})
        if name == "plexusSplitTunnel":
            return _policy_response("splitTunnel", sample["split_tunnel"])
        items = sample["global_ip_ranges"]
        return httpx.Response(200, json={"data": {"object": {"globalIpRangeList": {"items": items}}}})

    progress: list[dict] = []
    async with _client(handler) as client:
        raw = await collect_account(client, "42", _USERS_ONLY, progress.append)
    # The users the snapshot lists (connected or not) are not asked for again.
    assert [len(page) for page in asked] == [100, 100, 50]
    assert asked[0][0] == "20000" and "9005" not in sum(asked, [])
    assert len(raw["vpn_user_details"]) == 250 and raw["errors"] == []
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 5 + 3
    # A user read by ID is a row of the directory, never a node.
    snap = build_snapshot(raw)
    entry = next(u for u in snap[DIRECTORY_KEY]["users"] if u["user_id"] == "20007")
    assert (entry["name"], entry["status"], entry["device"]) == ("User 7", "disconnected", "LT-20007")
    assert snap["summary"]["remote_users"] == 4
    assert not any(n["id"].endswith("20007") for n in snap["nodes"])


@pytest.mark.asyncio
async def test_collect_account_lists_users_by_name_when_cato_refuses_them_by_id():
    sample = build_sample_raw()
    seen: list[str] = []
    refused = httpx.Response(200, json={"errors": [{"message": 'Unknown argument "userIDs"'}]})
    policy = {
        "plexusSplitTunnel": lambda _q: _policy_response("splitTunnel", sample["split_tunnel"]),
    }
    others = _split_handler(sample, seen, policy)

    def handler(request: httpx.Request) -> httpx.Response:
        if _operation(request)["operationName"] == "plexusUserDetails":
            seen.append("plexusUserDetails")
            return refused
        return others(request)

    progress: list[dict] = []
    async with _client(handler) as client:
        raw = await collect_account(client, "42", _USERS_ONLY, progress.append)
    assert seen.count("plexusUserDetails") == 1 and raw["vpn_user_details"] is None
    assert [e["path"] for e in raw["errors"]] == ["accountSnapshot.users (by ID)"]
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 6
    jordan = next(u for u in build_snapshot(raw)[DIRECTORY_KEY]["users"] if u["name"] == "Jordan Blake")
    assert (jordan["status"], jordan["device"], jordan["email"]) == ("disconnected", "", "jordan.blake@example.com")


def _policy_response(field: str, payload: dict) -> httpx.Response:
    """A policy as Cato returns it: every rule wrapped in ``rule``."""
    policy = {"enabled": payload["enabled"], "rules": [{"rule": r} for r in payload["rules"]]}
    if "attributes" in payload:
        policy["additionalAttributes"] = payload["attributes"]
    return httpx.Response(200, json={"data": {"policy": {field: {"policy": policy}}}})


@pytest.mark.asyncio
async def test_collect_account_reads_the_wan_and_internet_firewall_policies():
    sample = build_sample_raw()
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        seen.append((body["operationName"], body["variables"]))
        if body["operationName"] == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if body["operationName"] == "plexusWanFirewall":
            assert "policy(accountId: $accountId)" in body["query"] and "direction" in body["query"]
            return _policy_response("wanFirewall", sample["wan_firewall"])
        if body["operationName"] == "plexusInternetFirewall":
            assert "appCategory" in body["query"] and "direction" not in body["query"]
            return _policy_response("internetFirewall", sample["internet_firewall"])
        if body["operationName"] == "plexusGlobalIpRanges":
            # The objects rules name, read with the rules: one unpaged list.
            assert "object(accountId: $accountId)" in body["query"] and "globalIpRangeList" in body["query"]
            items = sample["global_ip_ranges"]
            return httpx.Response(
                200, json={"data": {"object": {"globalIpRangeList": {"items": items, "total": len(items)}}}}
            )
        raise AssertionError(body["operationName"])

    progress: list[dict] = []
    async with _client(handler) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_ranges": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
            progress.append,
        )

    assert seen[1:] == [
        ("plexusWanFirewall", {"accountId": "42"}),
        ("plexusInternetFirewall", {"accountId": "42"}),
        ("plexusGlobalIpRanges", {"accountId": "42"}),
    ]
    assert raw["errors"] == []
    assert raw["wan_firewall"] == sample["wan_firewall"]
    assert raw["internet_firewall"] == sample["internet_firewall"]
    assert raw["global_ip_ranges"] == sample["global_ip_ranges"]
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 4


@pytest.mark.asyncio
async def test_collect_account_falls_back_to_the_reduced_firewall_queries():
    sample = build_sample_raw()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        name = _operation(request)["operationName"]
        seen.append(name)
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusWanFirewallBasic":
            return _policy_response("wanFirewall", sample["wan_firewall"])
        if name in ("plexusWanFirewall", "plexusInternetFirewall", "plexusInternetFirewallBasic"):
            return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "policy" on type "Query"'}]})
        if name == "plexusGlobalIpRanges":
            return httpx.Response(403)
        raise AssertionError(name)

    async with _client(handler) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_ranges": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
        )

    # Neither is asked for again without the origin field Cato is removing:
    # they were refused for something else, and a rule that has its origin
    # there alone would be read as one for every origin.
    assert seen == [
        "plexusSites",
        "plexusWanFirewall",
        "plexusWanFirewallBasic",
        "plexusInternetFirewall",
        "plexusInternetFirewallBasic",
        "plexusGlobalIpRanges",
    ]
    # The reduced rules are kept, and marked as such.
    assert raw["wan_firewall"]["reduced"] is True and len(raw["wan_firewall"]["rules"]) == 4
    # Not collected at all: absent, not an empty policy. The same for the objects.
    assert raw["internet_firewall"] is None and raw["global_ip_ranges"] is None
    assert [e["path"] for e in raw["errors"]] == [
        "policy.wanFirewall (full detail)",
        "policy.internetFirewall (full detail)",
        "policy.internetFirewall",
        "object.globalIpRangeList",
    ]
    cloud = next(n for n in build_snapshot(raw)["nodes"] if n["id"] == CLOUD_NODE_ID)["forwarding"]
    assert [p["name"] for p in cloud["policies"]] == ["WAN firewall rules"]
    # The ranges were not asked for either.
    assert cloud["not_collected"] == ["Route table (site network ranges)", "Internet firewall rules"]
    # What the reduced query leaves out may narrow any rule: none is decided on addresses alone.
    assert all(r["src"] == r["dst"] == ["any"] for r in cloud["policies"][0]["rules"])
    assert all("fields Cato did not return" in r["unresolved"] for r in cloud["policies"][0]["rules"])


@pytest.mark.asyncio
async def test_a_policy_is_read_in_full_without_the_origin_field_cato_removes():
    """Cato replaced ``connectionOrigin`` by a list and gave it an end of
    life: a schema without it refuses the query that still asks for it."""
    sample = build_sample_raw()
    seen: list[tuple[str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        name, query = body["operationName"], body["query"]
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusGlobalIpRanges":
            return httpx.Response(200, json={"data": {}})
        old = re.search(r"\bconnectionOrigin\b", query) is not None
        assert "connectionsOriginList" in query
        seen.append((name, old))
        if old:
            return _refused("connectionOrigin")
        field = "wanFirewall" if name == "plexusWanFirewall" else "internetFirewall"
        return _policy_response(field, sample["wan_firewall" if field == "wanFirewall" else "internet_firewall"])

    options = {**_POLICIES_ONLY, "include_policies": False, "include_firewall": True}
    async with _client(handler) as client:
        raw = await collect_account(client, "42", options)

    assert seen == [
        ("plexusWanFirewall", True),
        ("plexusWanFirewall", False),
        ("plexusInternetFirewall", True),
        ("plexusInternetFirewall", False),
    ]
    # Every other field is there: not the reduced query, and nothing to report.
    assert raw["wan_firewall"] == sample["wan_firewall"] and raw["internet_firewall"] == sample["internet_firewall"]
    assert not [e for e in raw["errors"] if e["path"].startswith("policy.")]


def _split_handler(sample: dict, seen: list[str], split_tunnel: dict):
    """The site and user lists, the registry of SDP users and the global IP
    ranges, then ``split_tunnel[operation]()`` for the Split Tunnel queries."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        name = body["operationName"]
        seen.append(name)
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusUsers":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"users": sample["users"]}}})
        if name == "plexusLookup":
            items = sample["vpn_users"]
            return httpx.Response(200, json={"data": {"entityLookup": {"total": len(items), "items": items}}})
        if name == "plexusUserDetails":
            # The registered users not in the snapshot's list, asked for by ID.
            assert _operation(request)["variables"]["userIDs"] == ["9006"]
            return httpx.Response(200, json={"data": {"accountSnapshot": {"users": sample["vpn_user_details"]}}})
        if name == "plexusGlobalIpRanges":
            items = sample["global_ip_ranges"]
            return httpx.Response(200, json={"data": {"object": {"globalIpRangeList": {"items": items}}}})
        assert "policy(accountId: $accountId)" in body["query"] and "splitTunnel" in body["query"]
        assert body["variables"] == {"accountId": "42"}
        return split_tunnel[name](body["query"])

    return handler


_USERS_ONLY = {
    "include_ranges": False,
    "include_firewall": False,
    "include_policies": False,
    "include_site_config": False,
    "include_link_metrics": False,
    "include_client_reports": False,
}


@pytest.mark.asyncio
async def test_collect_account_reads_the_split_tunnel_policy_with_the_users():
    sample = build_sample_raw()
    seen: list[str] = []

    def full(query: str) -> httpx.Response:
        # Every rule field the normalizer reads; the published policy (no input).
        for field in ("routingPriority", "coverage", "dnsExclusion { domain }", "sourceNetworkType", "fqdn"):
            assert field in query
        assert "SplitTunnelPolicyInput" not in query
        return _policy_response("splitTunnel", sample["split_tunnel"])

    progress: list[dict] = []
    async with _client(_split_handler(sample, seen, {"plexusSplitTunnel": full})) as client:
        raw = await collect_account(client, "42", _USERS_ONLY, progress.append)

    assert seen == [
        "plexusSites",
        "plexusUsers",
        "plexusLookup",
        "plexusUserDetails",
        "plexusSplitTunnel",
        "plexusGlobalIpRanges",
    ]
    assert raw["errors"] == [] and raw["split_tunnel"] == sample["split_tunnel"]
    assert raw["global_ip_ranges"] == sample["global_ip_ranges"]
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 6
    assert progress[-1]["split_tunnel_rules"] == 4

    # Without the users there is nothing for the policy to route: not asked for.
    seen.clear()
    async with _client(_split_handler(sample, seen, {})) as client:
        raw = await collect_account(client, "42", {**_USERS_ONLY, "include_users": False})
    assert seen == ["plexusSites"] and raw["split_tunnel"] is None and raw["vpn_users"] is None


@pytest.mark.asyncio
async def test_collect_account_falls_back_to_the_reduced_split_tunnel_query():
    sample = build_sample_raw()
    seen: list[str] = []

    def basic(query: str) -> httpx.Response:
        assert "routingPriority" not in query and "globalIpRange" in query
        return _policy_response("splitTunnel", sample["split_tunnel"])

    answers = {"plexusSplitTunnel": lambda _q: _refused("routingPriority"), "plexusSplitTunnelBasic": basic}
    async with _client(_split_handler(sample, seen, answers)) as client:
        raw = await collect_account(client, "42", _USERS_ONLY)

    assert seen[4:6] == ["plexusSplitTunnel", "plexusSplitTunnelBasic"]
    assert raw["split_tunnel"]["reduced"] is True and len(raw["split_tunnel"]["rules"]) == 4
    assert [e["path"] for e in raw["errors"]] == ["policy.splitTunnel (full detail)"]


@pytest.mark.asyncio
async def test_collect_account_leaves_the_split_tunnel_policy_uncollected_when_cato_refuses_it():
    # A key without the SDP Split Tunnel permission: best effort, like a refused firewall.
    sample = build_sample_raw()
    seen: list[str] = []
    denied = httpx.Response(200, json={"errors": [{"message": "Permission denied"}]})
    answers = {"plexusSplitTunnel": lambda _q: denied, "plexusSplitTunnelBasic": lambda _q: denied}
    async with _client(_split_handler(sample, seen, answers)) as client:
        raw = await collect_account(client, "42", _USERS_ONLY)

    assert raw["split_tunnel"] is None and len(raw["users"]) == len(sample["users"])
    assert [e["path"] for e in raw["errors"]] == ["policy.splitTunnel (full detail)", "policy.splitTunnel"]
    users = [n for n in build_snapshot(raw)["nodes"] if n["kind"] == "user" and n["label"] != "Priya Nair"]
    assert users and all(n["forwarding"]["not_collected"] == ["Route table (Split Tunnel policy)"] for n in users)


@pytest.mark.asyncio
async def test_collect_account_reads_the_client_reports_after_the_users():
    sample = build_sample_raw()
    seen: list[str] = []
    policy = {"plexusSplitTunnel": lambda _q: _policy_response("splitTunnel", sample["split_tunnel"])}
    others = _split_handler(sample, seen, policy)
    dana = sample["client_reports"]["rows"][0]
    fields = {**{k: v for k, v in dana.items() if k != "time"}, "last_time": "2026-10-01 12:40:05.000"}
    answer = {"data": {"events": {"from": None, "to": None, "totalCount": 1, "records": [{"fieldsMap": fields}]}}}

    def handler(request: httpx.Request) -> httpx.Response:
        if _operation(request)["operationName"] == "plexusClientReports":
            seen.append("plexusClientReports")
            return httpx.Response(200, json=answer)
        return others(request)

    options = {**_USERS_ONLY, "include_client_reports": True}
    progress: list[dict] = []
    async with _client(handler) as client:
        raw = await collect_account(client, "42", options, progress.append)
    assert seen == [
        "plexusSites",
        "plexusUsers",
        "plexusLookup",
        "plexusUserDetails",
        "plexusClientReports",
        "plexusSplitTunnel",
        "plexusGlobalIpRanges",
    ]
    assert raw["errors"] == [] and raw["client_reports"]["rows"] == [dana]
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 7

    # Refused (no View permission for events): not collected, and the rest still loads.
    answer = {"errors": [{"message": "Permission denied"}]}
    progress.clear()
    async with _client(handler) as client:
        raw = await collect_account(client, "42", options, progress.append)
    assert raw["client_reports"] is None and raw["split_tunnel"] == sample["split_tunnel"]
    assert [e["path"] for e in raw["errors"]] == ["events (Client Connectivity Policy)"]
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 7


_BGP_PEER = {
    "id": "b-1",
    "name": "Core router",
    "site": {"id": "1002", "name": "Branch-Madison"},
    "peerAsn": 65010,
    "catoAsn": 8075,
    "peerIp": "10.60.20.2",
    "catoIp": "10.60.20.1",
    "advertiseDefaultRoute": True,
    "advertiseAllRoutes": False,
    "advertiseSummaryRoutes": True,
    "summaryRoute": [{"route": "10.0.0.0/8"}],
}

_SITE_IDS = ["1001", "1002", "1003", "1004"]


def _bgp_handler(sample: dict, seen: list[str], answers: dict):
    """The site list and empty lookups, then ``answers[operation](site_id)``
    for the per-site BGP peer queries."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        name = body["operationName"]
        seen.append(name)
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name == "plexusLookup":
            return httpx.Response(200, json={"data": {"entityLookup": {"total": 0, "items": []}}})
        assert name in ("plexusBgpPeersOfSite", "plexusBgpPeersOfSiteBasic")
        assert "site(accountId: $accountId)" in body["query"] and "bgpPeerList(input: $input)" in body["query"]
        assert "$input: BgpPeerListInput!" in body["query"]
        # A secret: never asked for.
        assert "md5AuthKey" not in body["query"]
        site_id = body["variables"]["input"]["site"]["input"]
        assert body["variables"] == {"accountId": "42", "input": {"site": {"by": "ID", "input": site_id}}}
        return answers[name](site_id)

    return handler


def _peers_response(peers: list[dict]) -> httpx.Response:
    return httpx.Response(200, json={"data": {"site": {"bgpPeerList": {"bgpPeer": peers, "total": len(peers)}}}})


def _refused(field: str) -> httpx.Response:
    return httpx.Response(200, json={"errors": [{"message": f'Cannot query field "{field}"'}]})


@pytest.mark.asyncio
async def test_collect_account_reads_the_bgp_peers_site_by_site_with_the_ranges():
    sample = build_sample_raw()
    seen: list[str] = []
    asked: list[str] = []
    unnamed = {"id": "b-2", "name": "VPC router", "peerIp": "172.21.0.2"}

    def of_site(site_id: str) -> httpx.Response:
        asked.append(site_id)
        return _peers_response({"1002": [_BGP_PEER], "1004": [unnamed]}.get(site_id, []))

    progress: list[dict] = []
    async with _client(_bgp_handler(sample, seen, {"plexusBgpPeersOfSite": of_site})) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
            progress.append,
        )

    assert seen == ["plexusSites", "plexusLookup", "plexusLookup"] + ["plexusBgpPeersOfSite"] * 4
    assert asked == _SITE_IDS
    # A peer that does not name its site is given the one asked for.
    assert raw["bgp_peers"] == [_BGP_PEER, {**unnamed, "site": {"id": "1004"}}]
    assert raw["errors"] == []
    # Progress is reported once for the routing data, not per site.
    assert [p["phase"] for p in progress].count("cato routing") == 1
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 4
    notes = {
        n["id"]: n["forwarding"]["not_collected"]
        for n in build_snapshot(raw)["nodes"]
        if n["id"] in ("d:5003", "s:1004", "d:5001")
    }
    assert notes == {"d:5001": [], "d:5003": ["Routes learned by BGP"], "s:1004": ["Routes learned by BGP"]}


@pytest.mark.asyncio
async def test_collect_account_falls_back_to_the_reduced_bgp_peer_query():
    sample = build_sample_raw()
    seen: list[str] = []
    asked: list[str] = []
    reduced = {"id": "b-1", "name": "Core router", "site": {"id": "1002"}, "peerIp": "10.60.20.2"}

    def basic(site_id: str) -> httpx.Response:
        asked.append(site_id)
        return _peers_response([reduced] if site_id == "1002" else [])

    answers = {"plexusBgpPeersOfSite": lambda _site: _refused("catoAsn"), "plexusBgpPeersOfSiteBasic": basic}
    async with _client(_bgp_handler(sample, seen, answers)) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
        )

    # Refused once: the full query is not asked again for the later sites.
    assert seen[3:] == ["plexusBgpPeersOfSite"] + ["plexusBgpPeersOfSiteBasic"] * 4
    assert asked == _SITE_IDS
    assert raw["bgp_peers"] == [reduced]
    assert [e["path"] for e in raw["errors"]] == ["site.bgpPeerList (full detail)"]


@pytest.mark.asyncio
async def test_collect_account_leaves_the_bgp_peers_uncollected_when_cato_refuses_them():
    sample = build_sample_raw()
    seen: list[str] = []
    answers = {
        "plexusBgpPeersOfSite": lambda _site: _refused("catoAsn"),
        "plexusBgpPeersOfSiteBasic": lambda _site: _refused("bgpPeer"),
    }
    async with _client(_bgp_handler(sample, seen, answers)) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
        )

    # The first site's reduced query is refused too: no other site is asked.
    assert seen[3:] == ["plexusBgpPeersOfSite", "plexusBgpPeersOfSiteBasic"]
    # None, not []: the normalizer must not take it for sites without peers.
    assert raw["bgp_peers"] is None
    assert [e["path"] for e in raw["errors"]] == ["site.bgpPeerList (full detail)", "site.bgpPeerList"]


@pytest.mark.asyncio
async def test_collect_account_asks_for_no_bgp_peers_without_the_ranges():
    sample = build_sample_raw()
    seen: list[str] = []
    async with _client(_bgp_handler(sample, seen, {})) as client:
        raw = await collect_account(
            client,
            "42",
            {
                "include_users": False,
                "include_ranges": False,
                "include_firewall": False,
                "include_policies": False,
                "include_site_config": False,
                "include_link_metrics": False,
            },
        )
    assert seen == ["plexusSites"] and raw["bgp_peers"] is None


@pytest.mark.asyncio
async def test_collect_account_fails_when_sites_unreadable():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    async with _client(handler) as client:
        with pytest.raises(CatoApiError):
            await collect_account(client, "42")


# ── Normalize ────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def snapshot() -> dict:
    return build_snapshot(build_sample_raw())


def _section(entity: dict, title: str) -> dict:
    return next(s for s in entity["sections"] if s["title"] == title)


def test_snapshot_counts_sites_sockets_and_users(snapshot):
    summary = snapshot["summary"]
    assert snapshot["provider"] == "cato" and snapshot["schema"] == 1
    assert summary["sites"] == 4 and summary["devices"] == 5
    assert summary["devices_by_status"] == {"online": 4, "offline": 1}
    assert summary["wan_uplinks"] == 4 and summary["remote_users"] == 4 and summary["vlans"] == 6
    # The cloud is a box of its own, sorted ahead of the sites.
    assert snapshot["sites"][0]["id"] == CLOUD_SITE_ID


def test_snapshot_nodes_are_positioned_and_edges_resolve(snapshot):
    ids = {n["id"] for n in snapshot["nodes"]}
    assert all("x" in n and "y" in n for n in snapshot["nodes"])
    assert all(e["a"] in ids and e["b"] in ids and e["sections"] for e in snapshot["edges"])


def test_snapshot_joins_sockets_to_their_pop_and_pops_to_the_cloud(snapshot):
    links = {(e["a"], e["b"]): e for e in snapshot["edges"]}
    assert links[("d:5003", "pop:New York")]["status"] == "reachable"
    assert links[("d:5001", "pop:Ashburn")]["kind"] == "vpn"
    assert ("pop:Ashburn", CLOUD_NODE_ID) in links and ("pop:New York", CLOUD_NODE_ID) in links
    # A site without a Socket is one node standing for its connection, with
    # an edge per IPsec tunnel: the primary first, the secondary standing by.
    tunnels = [e for e in snapshot["edges"] if (e["a"], e["b"]) == ("s:1004", "pop:Ashburn")]
    assert [(e["kind"], e["label"], e["status"], e["a_port"], e["b_port"]) for e in tunnels] == [
        ("vpn3p", "IPsec tunnel (primary)", "reachable", "192.0.2.90", "192.0.2.80"),
        ("vpn3p", "IPsec tunnel (secondary)", "ready", "192.0.2.91", "192.0.2.81"),
    ]
    assert dict(tunnels[0]["sections"][0]["rows"]) == {
        "A end": "AWS-us-east-1",
        "B end": "PoP Ashburn",
        "Site IP": "192.0.2.90",
        "Cato IP": "192.0.2.80",
        "IKE version": "2",
        "Primary": "Yes",
        # The newest accountMetrics bucket of the tunnel (traffic only).
        "Loss / RTT / jitter / traffic": "in 1.00 Mbps, out 400.00 Kbps (5 min to 2026-10-01 12:55 UTC)",
        "Status": "reachable",
        "Discovered via": "Cato API",
    }
    assert tunnels[0]["sections"][0]["title"] == "IPsec tunnel (primary)"
    # Four Sockets' tunnels, two PoPs' backbone links, four users' and the two IPsec tunnels.
    assert snapshot["summary"]["vpn_tunnels"] == len([e for e in snapshot["edges"] if e["kind"] != "uplink"]) == 12
    # A site that is down stays attached to the cloud by a down tunnel.
    assert links[("d:5004", CLOUD_NODE_ID)]["status"] == "unreachable"
    down = next(n for n in snapshot["nodes"] if n["id"] == "d:5004")
    assert down["status"] == "offline"


def test_an_ipsec_site_reads_cato_list_of_tunnels():
    # Cato returns a site's IPsec settings as a list, one per tunnel (the
    # sample has the primary second); older captures hold a single object.
    site = next(s for s in build_snapshot(build_sample_raw())["sites"] if s["id"] == "1004")
    rows = _section(site, "IPsec tunnel")["rows"]
    assert [(r[1], r[4]) for r in rows] == [("192.0.2.90", "reachable"), ("192.0.2.91", "ready")]
    raw = build_sample_raw()
    for item in raw["sites"]:
        if item["info"]["ipsec"]:
            item["info"]["ipsec"] = item["info"]["ipsec"][1]
        # Object fields that come back as a list of objects are read too.
        item["haStatus"] = [item["haStatus"]]
        for device in item["devices"]:
            device["socketInfo"] = [device["socketInfo"]]
            for iface in device["interfaces"]:
                iface["tunnelRemoteIPInfo"] = [iface["tunnelRemoteIPInfo"]]
    built = build_snapshot(raw)
    node = next(n for n in built["nodes"] if n["id"] == "s:1004")
    assert node["ip"] == "192.0.2.90"
    # One tunnel: one edge.
    tunnels = [e for e in built["edges"] if e["a"] == "s:1004"]
    assert [(e["b"], e["label"], e["a_port"]) for e in tunnels] == [
        ("pop:Ashburn", "IPsec tunnel (primary)", "192.0.2.90")
    ]
    primary = next(n for n in built["nodes"] if n["id"] == "d:5001")
    assert primary["serial"] == "X1700-0001-AAAA" and primary.get("site_sections") is True


def test_snapshot_ha_pair_and_wan_links(snapshot):
    labels = {n["id"]: n["label"] for n in snapshot["nodes"]}
    assert labels["d:5001"] == "HQ-DataCenter (primary)" and labels["d:5002"] == "HQ-DataCenter (secondary)"
    primary = next(n for n in snapshot["nodes"] if n["id"] == "d:5001")
    assert primary.get("site_sections") is True and primary["serial"] == "X1700-0001-AAAA"
    assert len(_section(primary, "WAN links")["rows"]) == 2
    wans = [n for n in snapshot["nodes"] if n["kind"] == "wan"]
    # The unused second WAN port of the branch is not drawn.
    assert sorted(n["ip"] for n in wans) == ["198.51.100.10", "198.51.100.11", "198.51.100.30", "203.0.113.10"]


def test_every_remote_user_is_a_node_in_the_box_of_its_pop(snapshot):
    users = {n["label"]: n for n in snapshot["nodes"] if n["kind"] == "user"}
    assert sorted(users) == ["Dana Reyes", "Lee Park", "Priya Nair", "Sam Okafor"]
    dana = users["Dana Reyes"]
    assert dana["id"] == f"{USER_NODE_PREFIX}9001" and dana["ip"] == "10.88.0.11"
    assert dana["site"] == f"{POP_SITE_ID}:New York" and users["Sam Okafor"]["site"] == f"{POP_SITE_ID}:Ashburn"
    boxes = {s["id"]: s for s in snapshot["sites"]}
    ashburn = boxes[f"{POP_SITE_ID}:Ashburn"]
    assert ashburn["name"] == "PoP Ashburn" and ashburn["device_count"] == 3
    assert [r[0] for r in _section(ashburn, "Connected remote users")["rows"]] == ["Priya Nair", "Sam Okafor"]
    # The PoPs' boxes are not counted as sites.
    assert snapshot["summary"]["sites"] == 4
    pop = next(n for n in snapshot["nodes"] if n["id"] == "pop:Ashburn")
    # The PoP is in its box, over its users; the backbone is in a box alone.
    assert pop["site"] == f"{POP_SITE_ID}:Ashburn"
    assert all(pop["y"] < users[name]["y"] for name in ("Priya Nair", "Sam Okafor"))
    assert [n["id"] for n in snapshot["nodes"] if n["site"] == CLOUD_SITE_ID] == [CLOUD_NODE_ID]
    assert ["Remote users connected", "2"] in _section(pop, "Cato PoP")["rows"]
    rows = _section(pop, "Connected remote users")["rows"]
    assert [r[0] for r in rows] == ["Priya Nair", "Sam Okafor"]
    assert rows[1][3:5] == ["10.88.0.12", "198.51.100.12"]


def test_a_remote_user_says_where_it_connects_from_and_to(snapshot):
    users = {n["label"]: n for n in snapshot["nodes"] if n["kind"] == "user"}
    dana = users["Dana Reyes"]
    assert ["Email", "dana.reyes@example.com"] in _section(dana, "Remote user")["rows"]
    origin = dict(_section(dana, "Connecting from")["rows"])
    assert origin["Connected from"] == "Remote (not in an office)" and origin["Public IP"] == "198.51.100.201"
    assert origin["ISP"] == "Example ISP" and origin["City"] == "Helena" and origin["State"] == "Montana"
    target = dict(_section(dana, "Connected to (Cato)")["rows"])
    assert target["PoP"] == "New York" and target["VPN IP"] == "10.88.0.11"
    assert dict(_section(dana, "Device")["rows"])["Device"] == "LT-DANA"
    recent = _section(dana, "Recent connections")
    assert recent["rows"][0][4] == "New York" and recent["rows"][0][3] == "Wi-Fi"
    # A user in an office is told which one, from the office's public address.
    priya = dict(_section(users["Priya Nair"], "Connecting from")["rows"])
    assert priya["Connected from"] == "Office: HQ-DataCenter"


def test_a_users_node_says_who_it_is_and_how_it_is_connected(snapshot):
    """What a path trace from the user's address decides rules by."""
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    assert nodes[f"{USER_NODE_PREFIX}9001"]["identity"] == {
        "id": "9001",
        "name": "Dana Reyes",
        "email": "dana.reyes@example.com",
        "origin": "REMOTE_CLIENT",
        "os": "WINDOWS",
        "country": {"id": "US", "name": "United States"},
    }
    # In Office Mode the Client sets up no tunnel: the traffic is the site's.
    assert nodes[f"{USER_NODE_PREFIX}9003"]["identity"] == {
        "id": "9003",
        "name": "Priya Nair",
        "email": "priya.nair@example.com",
        "origin": "SITE",
    }
    assert not any("identity" in n for n in nodes.values() if n["kind"] != "user")

    # No Client version is no Client: a browser, of which kind is not said.
    raw = build_sample_raw()
    raw["users"][0].update(version="", osType="OS_NEW", remoteIPInfo=None)
    nodes = {n["id"]: n for n in build_snapshot(raw)["nodes"]}
    browser = nodes[f"{USER_NODE_PREFIX}9001"]["identity"]
    assert (browser["origin"], browser["country"]) == ("REMOTE", {"id": "", "name": ""})


def test_remote_users_link_to_the_pops_they_use(snapshot):
    links = {(e["a"], e["b"]): e for e in snapshot["edges"]}
    assert links[(f"{USER_NODE_PREFIX}9002", "pop:Ashburn")]["label"] == "Cato Client"
    assert links[(f"{USER_NODE_PREFIX}9001", "pop:New York")]["kind"] == "vpn"
    # Every user has a PoP, so none is tied to the backbone.
    assert not any(a.startswith(USER_NODE_PREFIX) and b == CLOUD_NODE_ID for a, b in links)


def test_a_pop_only_remote_users_use_is_drawn_behind_them():
    raw = build_sample_raw()
    raw["users"][0]["popName"] = "Hong Kong"
    raw["users"].append({"id": "9", "name": "No PoP", "connectivityStatus": "connected"})
    raw["users"].append({"id": "10", "name": "Gone", "connectivityStatus": "disconnected"})
    snap = build_snapshot(raw)
    links = {(e["a"], e["b"]) for e in snap["edges"]}
    assert (f"{USER_NODE_PREFIX}9001", "pop:Hong Kong") in links and ("pop:Hong Kong", CLOUD_NODE_ID) in links
    # A user without a PoP is tied to the backbone, in a box of its own.
    assert (f"{USER_NODE_PREFIX}9", CLOUD_NODE_ID) in links
    assert next(n for n in snap["nodes"] if n["id"] == f"{USER_NODE_PREFIX}9")["site"] == USERS_SITE_ID
    # A disconnected user is not drawn.
    assert not any(n["id"] == f"{USER_NODE_PREFIX}10" for n in snap["nodes"])


def test_remote_users_can_be_left_out():
    raw = build_sample_raw()
    raw["options"] = {"include_users": False}
    snap = build_snapshot(raw)
    assert not any(n["kind"] == "user" for n in snap["nodes"])
    assert not any(s["id"].startswith(USERS_SITE_ID) for s in snap["sites"])
    # The PoPs keep their boxes.
    assert {s["name"] for s in snap["sites"] if s["id"].startswith(POP_SITE_ID)} == {"PoP Ashburn", "PoP New York"}


def test_every_registered_user_is_in_the_directory_connected_or_not(snapshot):
    directory = snapshot[DIRECTORY_KEY]
    # The Cato Cloud lists every user, and is on the map with nobody connected too.
    assert directory["node_id"] == CLOUD_NODE_ID
    users = {u["name"]: u for u in directory["users"]}
    assert sorted(users) == ["Dana Reyes", "Jordan Blake", "Lee Park", "Morgan Ellis", "Priya Nair", "Sam Okafor"]
    dana = users["Dana Reyes"]
    assert (dana["status"], dana["source"], dana["address"], dana["public_ip"]) == (
        "connected",
        "session",
        "10.88.0.11",
        "198.51.100.201",
    )
    assert dana["email"] == "dana.reyes@example.com" and dana["user_id"] == "9001"
    # In the snapshot's users but not connected: no tunnel, so no address.
    morgan = users["Morgan Ellis"]
    assert (morgan["status"], morgan["source"], morgan["address"], morgan["public_ip"]) == (
        "disconnected",
        "registry",
        "",
        "",
    )
    assert morgan["last_seen"] == "2026-09-28T16:20:00Z" and morgan["email"] == "morgan.ellis@example.com"
    # Listed only by the vpnUser registry.
    jordan = users["Jordan Blake"]
    assert (jordan["status"], jordan["source"], jordan["user_id"], jordan["email"]) == (
        "disconnected",
        "registry",
        "9006",
        "jordan.blake@example.com",
    )
    # Read by ID: the device and the last connection of a user not connected.
    assert (jordan["device"], jordan["last_seen"]) == ("LT-JORDAN", "2026-09-12T09:05:00Z")
    assert snapshot["summary"]["remote_users"] == 4 and snapshot["summary"]["registered_users"] == 6
    assert ["Registered users", "6"] in _section(
        next(n for n in snapshot["nodes"] if n["id"] == CLOUD_NODE_ID), "Cato Cloud"
    )["rows"]


def _namesakes() -> dict:
    """The sample with the account ``9001`` under the name of ``9004``: two
    people called Lee Park, told apart by their id and e-mail address."""
    raw = build_sample_raw()
    other = next(u for u in raw["users"] if u["id"] == "9001")
    other["name"] = "Lee Park"
    other["info"] = {**other["info"], "name": "Lee Park", "email": "lee.park2@example.com"}
    entity = next(v["entity"] for v in raw["vpn_users"] if v["entity"]["id"] == "9001")
    entity["name"] = "Lee Park"
    return raw


def test_two_registered_users_of_one_name_are_both_listed():
    raw = build_sample_raw()
    registry = raw["vpn_users"]
    # Not connected, called the same as a connected user, with an e-mail address of their own.
    registry.append({"entity": {"id": "9040", "name": "Lee Park"}, "helperFields": {"email": "lee.park2@example.com"}})
    # No e-mail address says these are not the users the account snapshot spells with another id.
    registry.append({"entity": {"id": "9041", "name": "Sam Okafor"}, "helperFields": {}})
    registry.append({"entity": {"id": "9042", "name": "D. Reyes"}, "helperFields": {"email": "Dana.Reyes@example.com"}})
    users = [(u["user_id"], u["name"]) for u in build_snapshot(raw)[DIRECTORY_KEY]["users"]]
    assert sorted(i for i, name in users if name == "Lee Park") == ["9004", "9040"]
    assert not {"9041", "9042"} & {i for i, _name in users}


def test_a_disconnected_user_has_no_node_address_or_subnet():
    raw = build_sample_raw()
    # A stale VPN address Cato still reports for a disconnected user.
    morgan = next(u for u in raw["users"] if u["name"] == "Morgan Ellis")
    morgan["internalIP"] = "192.0.2.77"
    snap = build_snapshot(raw)
    assert not any(n["id"] == f"{USER_NODE_PREFIX}9005" for n in snap["nodes"])
    assert not any(e["cidr"].startswith("192.0.2.77") for e in subnet_index(snap))
    builder = _Builder(raw, InventoryIndex())
    builder.build_sites()
    book = builder._address_book()["user"]
    assert "9001" in book and "9005" not in book and "morgan ellis" not in book and "9006" not in book
    entry = next(u for u in snap[DIRECTORY_KEY]["users"] if u["name"] == "Morgan Ellis")
    assert entry["address"] == ""


def test_the_directory_is_stored_as_the_clouds_all_users_table():
    raw = build_sample_raw()
    raw["users"] = [u for u in raw["users"] if u["connectivityStatus"] == "disconnected"]
    snap = build_snapshot(raw)
    # Nobody is connected: the Cloud still holds the table.
    assert snap["summary"]["remote_users"] == 0
    assert apply_user_directory(snap, None, now=datetime(2026, 10, 1, 13, 0, tzinfo=UTC)) == 6
    cloud = next(n for n in snap["nodes"] if n["id"] == CLOUD_NODE_ID)
    rows = _section(cloud, SECTION_TITLE)["rows"]
    assert {r[0] for r in rows} == {
        "Dana Reyes",
        "Jordan Blake",
        "Lee Park",
        "Morgan Ellis",
        "Priya Nair",
        "Sam Okafor",
    }
    assert all(r[2] == "disconnected" for r in rows)


def test_registry_users_are_listed_once_each():
    raw = build_sample_raw()
    raw["vpn_users"] += [
        # The same user spelled with another ID but the same email.
        {"entity": {"id": "x-9001", "name": "Dana Reyes"}, "helperFields": {"email": "dana.reyes@example.com"}},
        # Two people of one name are both kept; a repeated ID is not.
        {"entity": {"id": "9101", "name": "Alex Kim"}, "description": "alex.kim@example.com"},
        {"entity": {"id": "9102", "name": "Alex Kim"}, "helperFields": {}},
        {"entity": {"id": "9102", "name": "Alex Kim"}, "helperFields": {}},
        {"entity": {}, "helperFields": {}},
        "not an entity",
    ]
    users = build_snapshot(raw)[DIRECTORY_KEY]["users"]
    assert [u["name"] for u in users].count("Dana Reyes") == 1
    alex = [u for u in users if u["name"] == "Alex Kim"]
    assert [(u["user_id"], u["email"]) for u in alex] == [("9101", "alex.kim@example.com"), ("9102", "")]


def test_the_directory_is_left_out_without_the_users():
    raw = build_sample_raw()
    raw["options"] = {"include_users": False}
    snap = build_snapshot(raw)
    assert DIRECTORY_KEY not in snap and snap["summary"]["registered_users"] == 0
    # Collected before the registry was read: the snapshot's users only.
    raw = build_sample_raw()
    raw.pop("vpn_users")
    assert len(build_snapshot(raw)[DIRECTORY_KEY]["users"]) == 5


def test_snapshot_ranges_are_deduplicated_per_site(snapshot):
    hq = next(s for s in snapshot["sites"] if s["name"] == "HQ-DataCenter")
    subnets = [r[0] for r in _section(hq, "Network ranges")["rows"]]
    assert sorted(subnets) == ["10.50.1.0/24", "10.50.10.0/24", "10.50.20.0/24"]
    branch = next(s for s in snapshot["sites"] if s["name"] == "Branch-Madison")
    # Listed both as a range and as the interface's native range: kept once.
    assert [r[:2] for r in _section(branch, "Network ranges")["rows"]] == [["10.60.20.0/24", "Users"]]


def test_subnet_index_places_ranges_on_the_site_gateway(snapshot):
    index = {s["cidr"]: s for s in subnet_index(snapshot)}
    assert index["10.50.10.0/24"]["node_id"] == "d:5001" and index["10.50.10.0/24"]["kind"] == "range"
    assert index["10.50.10.0/24"]["name"] == "Servers (VLAN 10)" and index["10.50.10.0/24"]["in_vpn"] is True
    assert index["172.21.0.0/16"]["node_id"] == "s:1004"
    # Nothing is owned by a PoP, the backbone or the user group but the
    # remote users' address pools, which the Cato Cloud hands out.
    assert not any(s["site_id"] == CLOUD_SITE_ID and s["kind"] != "pool" for s in index.values())


def test_subnet_index_gives_each_remote_user_its_own_address(snapshot):
    index = {(e["cidr"], e["node_id"]): e for e in subnet_index(snapshot)}
    dana = index[("10.88.0.11/32", f"{USER_NODE_PREFIX}9001")]
    assert dana["kind"] == "user" and dana["name"] == "Cato Client Dana Reyes" and dana["in_vpn"] is None
    assert dana["site_id"] == f"{POP_SITE_ID}:New York" and dana["site_name"] == "PoP New York"
    # Who it is, for a picker that finds the user by name, e-mail or device.
    assert dana["user"] == {"name": "Dana Reyes", "email": "dana.reyes@example.com", "device": "LT-DANA"}
    assert [e for e in index.values() if "user" in e] == [e for e in index.values() if e["kind"] == "user"]
    assert index[("10.88.0.12/32", f"{USER_NODE_PREFIX}9002")]["site_name"] == "PoP Ashburn"
    # A typed address finds the user ahead of its VPN pool (the default remote
    # user range) and of a range another source keeps for the whole client
    # pool (a Meraki site's non-Meraki VPN peer).
    pool = {"cidr": "10.88.0.0/16", "name": "Behind Cato", "kind": "peer", "node_id": "peer", "site_name": ""}
    found = subnets_containing([*index.values(), pool], "10.88.0.11")
    assert [(e["cidr"], e["kind"]) for e in found] == [
        ("10.88.0.11/32", "user"),
        ("10.88.0.0/16", "pool"),
        ("10.88.0.0/16", "peer"),
    ]


@pytest.mark.asyncio
async def test_ipam_leaves_the_remote_users_addresses_out(snapshot, monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    async def entries():
        return [(3, {"snapshot": snapshot})]

    monkeypatch.setattr(routes_module, "_latest_entries", entries)
    rows = await routes_module.ipam_subnets()
    assert rows and all(r["provider"] == "cato" and r["org_ref"] == 3 for r in rows)
    assert "10.50.10.0/24" in {r["cidr"] for r in rows}
    # The default remote user range holding them is listed, not the users.
    assert not any(r["kind"] == "user" for r in rows)
    assert [(r["cidr"], r["kind"]) for r in rows if r["cidr"].startswith("10.88.")] == [("10.88.0.0/16", "pool")]


def _with_unconfigured_range() -> dict:
    """The sample account with a range the HQ site presents (its entity
    lookup lists it) that the site's configuration does not have."""
    raw = build_sample_raw()
    raw["ranges"].append(
        {
            "entity": {"id": "r-extra", "name": "HQ-DataCenter \\ LAN 01 \\ Behind router", "type": "siteRange"},
            "helperFields": {"subnet": "10.50.99.0/24"},
        }
    )
    return raw


def test_subnet_index_marks_ranges_the_site_configuration_lists():
    index = {s["cidr"]: s for s in subnet_index(build_snapshot(_with_unconfigured_range()))}
    assert index["10.50.10.0/24"]["configured"] is True
    # Still a range of the site for Path Mode and the search.
    assert index["10.50.99.0/24"]["kind"] == "range" and index["10.50.99.0/24"]["configured"] is False


def _pools(snap: dict) -> list[tuple[str, str]]:
    return [(p["cidr"], p["name"]) for p in subnet_index(snap) if p["kind"] == "pool"]


def _pool_rows(snap: dict) -> list[list[str]]:
    return _section(next(n for n in snap["nodes"] if n["id"] == CLOUD_NODE_ID), VPN_POOL_TITLE)["rows"]


def test_subnet_index_lists_the_dynamic_ip_allocation_ranges_as_pools(snapshot):
    pools = [s for s in subnet_index(snapshot) if s["kind"] == "pool"]
    assert [(p["cidr"], p["name"], p["node_id"]) for p in pools] == [
        ("10.88.0.0/16", "VPN pool Default range", CLOUD_NODE_ID),
        ("10.89.0.0/24", "VPN pool SDP-Engineering", CLOUD_NODE_ID),
    ]
    # The rules' ranges first, then the default range the source's settings name.
    assert _pool_rows(snapshot) == [
        ["10.89.0.0/24", "SDP-Engineering", "Engineering pool"],
        ["10.88.0.0/16", DEFAULT_POOL_NAME, DEFAULT_POOL_RULE],
    ]


def test_a_disabled_dynamic_ip_allocation_policy_leaves_the_default_range():
    raw = build_sample_raw()
    raw["dynamic_ip_allocation"]["enabled"] = False
    assert _pools(build_snapshot(raw)) == [("10.88.0.0/16", "VPN pool Default range")]
    raw.pop("dynamic_ip_allocation")
    assert _pools(build_snapshot(raw)) == [("10.88.0.0/16", "VPN pool Default range")]


def test_an_empty_default_user_range_assumes_catos_default():
    raw = build_sample_raw()
    raw["options"] = {**raw["options"], "default_user_range": ""}
    snap = build_snapshot(raw)
    assert _pool_rows(snap)[-1] == [CATO_DEFAULT_USER_RANGE, ASSUMED_POOL_NAME, ASSUMED_POOL_RULE]
    assert (CATO_DEFAULT_USER_RANGE, "VPN pool Default range (assumed)") in _pools(snap)
    # Users not asked for: no range is assumed.
    raw["options"] = {**raw["options"], "include_users": False}
    assert _pools(build_snapshot(raw)) == [("10.89.0.0/24", "VPN pool SDP-Engineering")]


def test_a_rule_range_named_as_the_default_range_keeps_its_rule_row():
    raw = build_sample_raw()
    raw["options"] = {**raw["options"], "default_user_range": "10.89.0.0/24, 10.88.0.0/16"}
    assert _pool_rows(build_snapshot(raw)) == [
        ["10.89.0.0/24", "SDP-Engineering", "Engineering pool"],
        ["10.88.0.0/16", DEFAULT_POOL_NAME, DEFAULT_POOL_RULE],
    ]


def _unpooled_warnings(snap: dict) -> list[dict]:
    return [e for e in snap["collection"]["errors"] if e.get("path") == UNPOOLED_USERS_PATH]


def test_users_in_no_known_pool_raise_an_info_warning():
    raw = build_sample_raw()
    # The sample's default range holds every connected user: no warning.
    assert _unpooled_warnings(build_snapshot(raw)) == []
    # Cato's default assumed (10.41.0.0/16): the users at 10.88.0.11-13 are
    # in no pool; Lee's 10.88.0.14 is his SDP static IP.
    raw["options"] = {**raw["options"], "default_user_range": ""}
    snap = build_snapshot(raw)
    (warning,) = _unpooled_warnings(snap)
    assert warning["info"] is True and warning["message"].startswith("3 connected remote users hold")
    assert "default remote user range" in warning["message"] and "10.88." not in warning["message"]
    assert clean_entity_types("cato", snap) == clean_entity_types("cato", build_snapshot(build_sample_raw()))
    # A disabled static allocation rule leaves Lee's address unexplained too.
    raw["sdp_static_ip_allocation"]["rules"][0]["enabled"] = False
    assert _unpooled_warnings(build_snapshot(raw))[0]["message"].startswith("4 connected")
    # Users not collected: nothing to check.
    raw["options"] = {**raw["options"], "include_users": False}
    assert _unpooled_warnings(build_snapshot(raw)) == []


@pytest.mark.asyncio
async def test_ipam_lists_only_configured_ranges_and_the_vpn_pools(monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    snapshot = build_snapshot(_with_unconfigured_range())

    async def entries():
        return [(3, {"snapshot": snapshot})]

    monkeypatch.setattr(routes_module, "_latest_entries", entries)
    cidrs = {r["cidr"]: r["kind"] for r in await routes_module.ipam_subnets()}
    assert cidrs["10.50.10.0/24"] == "range" and cidrs["10.89.0.0/24"] == "pool"
    assert "10.50.99.0/24" not in cidrs


@pytest.mark.asyncio
async def test_ipam_keeps_every_range_of_a_site_whose_configuration_was_not_read(monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    raw = _with_unconfigured_range()
    raw.pop("site_config", None)
    snapshot = build_snapshot(raw)

    async def entries():
        return [(3, {"snapshot": snapshot})]

    monkeypatch.setattr(routes_module, "_latest_entries", entries)
    assert "10.50.99.0/24" in {r["cidr"] for r in await routes_module.ipam_subnets()}


def test_account_without_sites_builds_only_the_cloud():
    empty = build_snapshot({"account": {"id": "1"}, "sites": [], "options": {"include_users": False}})
    assert [n["id"] for n in empty["nodes"]] == [CLOUD_NODE_ID]
    assert empty["summary"]["sites"] == 0 and empty["edges"] == []


# ── Merge into the Topology graph ────────────────────────────────────────────


def test_merge_marks_cato_nodes_with_their_provider(snapshot):
    nodes: dict = {}
    edges: list[dict] = []
    merge_meraki_into_graph(nodes, edges, [(7, snapshot)], host_node=lambda _id: None, resolve_external=lambda *_: None)
    socket = nodes["meraki:7:d:5003"]
    assert socket["device_type"] == "cato" and socket["device_category"] == "firewall"
    assert socket["meraki"]["provider"] == "cato" and socket["meraki"]["site_name"] == "Branch-Madison"
    assert nodes["meraki:7:cato:cloud"]["meraki"]["kind"] == "cloud"
    tunnel = next(e for e in edges if e["from"] == "meraki:7:d:5003" and e["to"] == "meraki:7:pop:New York")
    assert tunnel["protocol"] == "vpn" and tunnel["provider"] == "cato"
    assert len(edges) == len(snapshot["edges"])


def test_export_marks_only_the_cloud_to_pop_links_as_backbone(snapshot):
    nodes: dict = {}
    edges: list[dict] = []
    merge_meraki_into_graph(nodes, edges, [(7, snapshot)], host_node=lambda _id: None, resolve_external=lambda *_: None)
    export = graph_to_snapshot({"nodes": list(nodes.values()), "edges": edges}, {7: snapshot}, {})
    backbone = {(e["a"], e["b"]) for e in export["edges"] if e.get("backbone")}
    pops = [n["id"] for n in snapshot["nodes"] if n["id"].startswith("pop:")]
    # The HTML viewer always draws these; site tunnels and users stay optional.
    assert backbone == {(f"meraki:7:{pop}", "meraki:7:cato:cloud") for pop in pops}
    # An IPsec site's tunnels are IPsec links, not backbone.
    ipsec = [e for e in export["edges"] if e["a"] == "meraki:7:s:1004"]
    assert [(e["b"], e["kind"], e.get("backbone", False)) for e in ipsec] == [
        ("meraki:7:pop:Ashburn", "vpn3p", False),
        ("meraki:7:pop:Ashburn", "vpn3p", False),
    ]
    merged = [e for e in edges if e["from"] == "meraki:7:s:1004"]
    assert [e["protocol"] for e in merged] == ["vpn-ipsec", "vpn-ipsec"]


def test_node_details_report_the_provider_and_site(snapshot):
    details = node_details(snapshot, "d:5001")
    assert details["provider"] == "cato" and details["site_name"] == "HQ-DataCenter"
    assert any(s["title"] == "Network ranges" for s in details["site_sections"])
    # The cloud's nodes carry no site addressing.
    assert node_details(snapshot, CLOUD_NODE_ID)["site_addressing"] == []


# ── HTTP API ─────────────────────────────────────────────────────────────────


class _CsrfClient:
    def __init__(self, client, csrf):
        self._c, self._headers = client, {"X-CSRF-Token": csrf}

    def get(self, url, **kw):
        return self._c.get(url, **kw)

    def post(self, url, **kw):
        return self._c.post(url, headers=self._headers, **kw)

    def put(self, url, **kw):
        return self._c.put(url, headers=self._headers, **kw)

    def delete(self, url, **kw):
        return self._c.delete(url, headers=self._headers, **kw)


@pytest.fixture
def api(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-cato")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    # Each test gets a fresh database, where snapshot ids start over; the
    # parsed-snapshot cache is keyed by id and must not outlive the database.
    import netcontrol.routes.meraki_topology as routes_module

    routes_module._SNAPSHOT_CACHE.clear()

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    return _CsrfClient(client, resp.json().get("csrf_token", ""))


def test_api_cato_account_crud_keeps_the_key_write_only(api):
    listing = api.get("/api/sources").json()
    assert listing["cato_default_options"]["include_users"] is True

    created = api.post(
        "/api/sources",
        json={"name": "Acme Cato", "provider": "cato", "org_id": "4242", "api_key": "super-secret-key"},
    )
    assert created.status_code == 201, created.text
    org = created.json()["org"]
    assert org["provider"] == "cato" and org["has_api_key"] is True
    assert org["base_url"] == "https://api.catonetworks.com/api/v1/graphql2"
    assert org["options"] == {
        "site_name_contains": "",
        "include_users": True,
        "include_ranges": True,
        "include_firewall": True,
        "include_policies": True,
        "include_site_config": True,
        "include_client_reports": True,
        "include_link_metrics": True,
        "inventory_enrich": True,
        "default_user_range": "",
    }
    assert listing["cato_default_options"]["include_policies"] is True
    assert listing["cato_default_options"]["include_site_config"] is True
    assert "super-secret-key" not in created.text
    assert "super-secret-key" not in api.get("/api/sources").text

    # The key only ever goes to a Cato host, and the provider is a known one.
    bad_url = {"name": "Evil", "provider": "cato", "base_url": "https://api.meraki.com/api/v1"}
    assert api.post("/api/sources", json=bad_url).status_code == 400
    assert api.post("/api/sources", json={"name": "Other", "provider": "zscaler"}).status_code == 400

    updated = api.put(f"/api/sources/{org['id']}", json={"options": {"include_users": False}})
    assert updated.status_code == 200
    assert updated.json()["org"]["options"]["include_users"] is False
    assert updated.json()["org"]["has_api_key"] is True

    # The default remote user range is stored canonical; text naming no IPv4
    # network is refused rather than stored empty (Cato's default).
    url = f"/api/sources/{org['id']}"
    ranged = api.put(url, json={"options": {"default_user_range": "10.41.0.0/16 198.51.100.1/24"}})
    assert ranged.json()["org"]["options"]["default_user_range"] == "10.41.0.0/16, 198.51.100.0/24"
    refused = api.put(url, json={"options": {"default_user_range": "not a range"}})
    assert refused.status_code == 400 and "Default remote user range" in refused.text
    bad = {"name": "Typo", "provider": "cato", "org_id": "4243", "options": {"default_user_range": "10.41/x"}}
    assert api.post("/api/sources", json=bad).status_code == 400

    # A Meraki organization is unaffected by the provider column.
    meraki = api.post("/api/sources", json={"name": "Acme Meraki"}).json()["org"]
    assert meraki["provider"] == "meraki" and "include_lldp_cdp" in meraki["options"]

    assert api.delete(f"/api/sources/{org['id']}").status_code == 200


def test_api_cato_sample_is_merged_into_the_topology(api):
    built = api.post("/api/sources/sample?provider=cato")
    assert built.status_code == 201, built.text
    assert built.json()["summary"]["remote_users"] == 4
    org_ref = built.json()["org_ref"]

    # An inventory host on a user's VPN address is not that user: the address
    # is Cato's, handed out to whoever connects.
    group = api.post("/api/inventory", json={"name": "core", "description": ""})
    assert group.status_code in (200, 201), group.text
    host = api.post(
        f"/api/inventory/{group.json()['id']}/hosts",
        json={"hostname": "not-dana", "ip_address": "10.88.0.11", "device_type": "cisco_xe"},
    )
    assert host.status_code in (200, 201), host.text

    graph = api.get("/api/topology").json()
    cato = [n for n in graph["nodes"] if (n.get("meraki") or {}).get("provider") == "cato"]
    assert {n["meraki"]["kind"] for n in cato} == {"appliance", "wan", "cloud", "user"}
    dana = next(n for n in cato if n["label"] == "Dana Reyes")
    assert dana["ip"] == "10.88.0.11" and dana["meraki"]["site_name"] == "PoP New York"
    assert dana["source"] == "meraki" and not dana["in_inventory"]
    assert any(e.get("provider") == "cato" and e["protocol"] == "vpn" for e in graph["edges"])

    details = api.get(f"/api/sources/nodes?org_ref={org_ref}&node_id=d:5003").json()
    assert details["provider"] == "cato" and details["site_name"] == "Branch-Madison"

    # Subnets of Cato sites can be picked as path endpoints.
    subnets = api.get("/api/sources/subnets").json()["subnets"]
    vpc = next(s for s in subnets if s["cidr"] == "172.21.0.0/16")
    assert vpc["site_name"] == "AWS-us-east-1" and vpc["org_ref"] == org_ref

    # A remote user is found by name, on their own node, their PoP and the
    # Cato Cloud's "All users" table.
    hits = api.get("/api/topology/search/deep?q=dana").json()["results"]
    assert sorted((h["org_ref"], h["node_id"]) for h in hits) == [
        (org_ref, CLOUD_NODE_ID),
        (org_ref, f"{USER_NODE_PREFIX}9001"),
        (org_ref, "pop:New York"),
    ]
    # A user who is not connected is found too, on the Cato Cloud.
    for name in ("morgan", "jordan blake"):
        hits = api.get(f"/api/topology/search/deep?q={name}").json()["results"]
        assert [(h["org_ref"], h["node_id"]) for h in hits] == [(org_ref, CLOUD_NODE_ID)]

    # Both samples share the map and the HTML export.
    assert api.post("/api/sources/sample").status_code == 201
    merged = api.get("/api/topology").json()["nodes"]
    assert {(n.get("meraki") or {}).get("provider") for n in merged if n.get("meraki")} == {"meraki", "cato"}
    export = api.get("/api/topology/export.html")
    assert export.status_code == 200 and "PoP New York" in export.text


def _finished_build(api, started, seconds: float = 30.0) -> dict:
    """The collection job ``started`` answered with, once it no longer runs."""
    deadline = time.monotonic() + seconds
    while True:
        job = api.get(f"/api/sources/builds/{started.json()['job_id']}").json()
        if job["status"] != "running" or time.monotonic() > deadline:
            return job
        time.sleep(0.02)


def test_api_cato_build_job_runs_the_cato_collector(api, monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    async def _fake_collect(_client, account_id, options, progress, **_kwargs):
        assert account_id == "4242" and options["include_ranges"] is True
        progress({"phase": "cato sites"})
        return build_sample_raw()

    monkeypatch.setattr(routes_module, "collect_account", _fake_collect)
    body = {"name": "Acme Cato", "provider": "cato", "org_id": "4242", "api_key": "k"}
    org = api.post("/api/sources", json=body).json()["org"]
    started = api.post(f"/api/sources/{org['id']}/build")
    assert started.status_code == 202, started.text

    job = _finished_build(api, started)
    assert job["status"] == "completed", job
    assert job["result"]["summary"]["sites"] == 4 and "clients_tracked" not in job["result"]
    # The snapshot is named after the entry, not the collector's placeholder.
    snapshot = api.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data").json()
    assert snapshot["org"]["name"] == "Acme Cato"


def test_api_collection_warnings_are_listed_for_the_sources_dialog(api, monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    async def _fake_collect(_client, _account_id, _options, _progress, **_kwargs):
        raw = build_sample_raw()
        raw["errors"] = [
            {"scope": "account", "path": "accountSnapshot.users", "status": 403, "message": "Permission denied"}
        ]
        return raw

    monkeypatch.setattr(routes_module, "collect_account", _fake_collect)
    body = {"name": "Warned Cato", "provider": "cato", "org_id": "4243", "api_key": "k"}
    org = api.post("/api/sources", json=body).json()["org"]
    started = api.post(f"/api/sources/{org['id']}/build")
    job = _finished_build(api, started)
    assert job["status"] == "partial", job

    sources = api.get("/api/topology/sources").json()["sources"]
    source = next(s for s in sources if s["key"] == f"org:{org['id']}")
    assert source["warning_count"] == 1 and source["snapshot_id"] == job["result"]["snapshot_id"]

    listed = api.get(f"/api/sources/snapshots/{source['snapshot_id']}/warnings").json()
    assert listed["warnings"] == [
        {"scope": "account", "path": "accountSnapshot.users", "status": 403, "message": "Permission denied"}
    ]
    assert api.get("/api/sources/snapshots/999999/warnings").status_code == 404


def test_api_sources_carry_the_progress_of_a_running_collection(api, monkeypatch):
    """However a collection started (Collect All, the scheduler, another tab),
    its source shows the job's progress; an idle source shows none."""
    import netcontrol.routes.meraki_topology as routes_module
    from netcontrol.routes import background_jobs

    body = {"name": "Busy Cato", "provider": "cato", "org_id": "4243", "api_key": "k"}
    busy = api.post("/api/sources", json=body).json()["org"]
    idle = api.post("/api/sources", json={**body, "name": "Idle Cato"}).json()["org"]
    # A registry of this test's own, restored afterwards.
    monkeypatch.setattr(background_jobs, "_jobs", {})
    job = background_jobs.create_job("meraki_topology_build", {"phase": "sites", "calls_done": 3, "calls_total": 8})
    monkeypatch.setitem(routes_module._running_builds, busy["id"], job["job_id"])
    sources = {s["key"]: s for s in api.get("/api/topology/sources").json()["sources"]}
    running = sources[f"org:{busy['id']}"]
    assert running["collecting"] is True
    assert running["progress"] == {"phase": "sites", "calls_done": 3, "calls_total": 8}
    assert sources[f"org:{idle['id']}"]["collecting"] is False
    assert sources[f"org:{idle['id']}"]["progress"] is None
    assert sources["neighbors"]["progress"] is None

    # A job record already dropped still reads as a collection under way.
    monkeypatch.setitem(routes_module._running_builds, busy["id"], "gone")
    sources = {s["key"]: s for s in api.get("/api/topology/sources").json()["sources"]}
    assert sources[f"org:{busy['id']}"]["progress"] == {}


def test_api_cato_build_needs_an_account_id(api):
    org = api.post("/api/sources", json={"name": "NoAccount", "provider": "cato", "api_key": "k"}).json()["org"]
    started = api.post(f"/api/sources/{org['id']}/build")
    assert started.status_code == 202
    job = _finished_build(api, started)
    assert job["status"] == "failed" and "account ID" in job["error"]


def test_export_draws_each_pop_over_its_users(snapshot):
    nodes: dict = {}
    edges: list[dict] = []
    merge_meraki_into_graph(nodes, edges, [(7, snapshot)], host_node=lambda _id: None, resolve_external=lambda *_: None)
    export = graph_to_snapshot({"nodes": list(nodes.values()), "edges": edges}, {7: snapshot}, {})
    by_label = {n["label"]: n for n in export["nodes"]}
    pop = by_label["PoP Ashburn"]
    users = [by_label["Priya Nair"], by_label["Sam Okafor"]]
    assert all(u["site"] == pop["site"] and u["y"] > pop["y"] for u in users)
    assert min(u["x"] for u in users) <= pop["x"] <= max(u["x"] for u in users)


def test_export_draws_a_pop_over_its_only_user_too():
    # One user, whose name sorts before "PoP ...": the tree is still rooted at the PoP.
    raw = build_sample_raw()
    raw["users"][0]["popName"] = "Hong Kong"
    raw["users"][0]["name"] = "Aaron Chen"
    snap = build_snapshot(raw)
    nodes: dict = {}
    edges: list[dict] = []
    merge_meraki_into_graph(nodes, edges, [(7, snap)], host_node=lambda _id: None, resolve_external=lambda *_: None)
    export = graph_to_snapshot({"nodes": list(nodes.values()), "edges": edges}, {7: snap}, {})
    by_label = {n["label"]: n for n in export["nodes"]}
    pop, user = by_label["PoP Hong Kong"], by_label["Aaron Chen"]
    assert user["site"] == pop["site"] and user["y"] > pop["y"]


# ── Forwarding data (path tracing) ───────────────────────────────────────────


def _fwd(snapshot: dict, node_id: str) -> dict:
    return next(n for n in snapshot["nodes"] if n["id"] == node_id)["forwarding"]


def test_sockets_pops_and_the_cloud_carry_forwarding_hops(snapshot):
    socket = _fwd(snapshot, "d:5003")  # Branch-Madison, on PoP New York
    assert set(socket) == {"version", "interfaces", "routes", "vpn", "policies", "nat", "not_collected"}
    assert [(i["name"], i["kind"], i["ip"], i["cidr"]) for i in socket["interfaces"]] == [
        ("WAN 01", "wan", "198.51.100.30", ""),
        ("Users (10.60.20.0/24)", "lan", "", "10.60.20.0/24"),
    ]
    assert [(r["prefix"], r["kind"], r["peer"]) for r in socket["routes"]] == [
        ("10.60.20.0/24", "connected", None),
        ("0.0.0.0/0", "default", {"org_node": "pop:New York"}),
    ]
    # The firewall policies are the Cloud's, not the Sockets'.
    assert socket["policies"] == [] and socket["nat"] == [] and socket["vpn"] == []
    assert socket["not_collected"] == []

    # A PoP routes its own sites to their Socket, the rest over the backbone.
    pop = {r["prefix"]: r for r in _fwd(snapshot, "pop:New York")["routes"]}
    assert pop["10.60.20.0/24"]["peer"] == {"org_node": "d:5003"} and pop["10.60.20.0/24"]["kind"] == "static"
    assert pop["10.50.10.0/24"]["peer"] == {"org_node": CLOUD_NODE_ID}
    assert pop["10.88.0.11/32"]["peer"] == {"org_node": "cato:user:9001"}
    assert pop["0.0.0.0/0"]["kind"] == "default" and pop["0.0.0.0/0"]["peer"] == {"org_node": CLOUD_NODE_ID}

    # The Cato Cloud hands each range to the PoP of its site.
    cloud = _fwd(snapshot, CLOUD_NODE_ID)
    by_prefix = {r["prefix"]: r for r in cloud["routes"]}
    assert by_prefix["10.50.10.0/24"]["peer"] == {"org_node": "pop:Ashburn"}
    assert by_prefix["10.60.20.0/24"]["peer"] == {"org_node": "pop:New York"}
    assert by_prefix["172.21.0.0/16"]["peer"] == {"org_node": "pop:Ashburn"}
    # A site that is down is reached over its down tunnel to the cloud.
    assert by_prefix["10.61.20.0/24"]["peer"] == {"org_node": "d:5004"}
    assert _fwd(snapshot, "d:5004")["routes"][-1]["peer"] == {"org_node": CLOUD_NODE_ID}
    # Everything else leaves for the internet, from the address the network
    # rules pick (an allocated IP, else a PoP's shared one): no NAT rule of its own.
    assert [(i["name"], i["kind"], i["ip"]) for i in cloud["interfaces"]] == [("Internet", "wan", "")]
    default = by_prefix["0.0.0.0/0"]
    assert (default["kind"], default["interface"], default["peer"]) == ("default", "Internet", None)
    assert cloud["routes"][-1] is default
    assert cloud["nat"] == []
    egress = cloud["egress_policy"]
    assert (egress["kind"], egress["collected"]) == ("cato_network_rules", True)
    # Only the INTERNET rules, in Cato's order; the WAN rule is listed, not evaluated.
    assert [(r["index"], r["egress"]["route"]) for r in egress["rules"]] == [(2, "NAT"), (3, "NAT"), (4, "NONE")]
    assert [(p["name"], p["applies"], p["default"]) for p in cloud["policies"]] == [
        ("WAN firewall rules", "wan_traffic", "deny"),
        ("Internet firewall rules", "internet_traffic", "allow"),
    ]
    assert cloud["not_collected"] == []
    # Cato enforces its policy at the PoP a flow enters by: every PoP carries the same rule sets.
    for pop_id in ("pop:New York", "pop:Ashburn"):
        assert _fwd(snapshot, pop_id)["policies"] == cloud["policies"]
        assert _fwd(snapshot, pop_id)["policies"] is not cloud["policies"]


def test_firewall_policies_not_collected_are_notes_on_the_pops_and_the_cloud():
    raw = build_sample_raw()
    raw["wan_firewall"] = raw["internet_firewall"] = None
    snapshot = build_snapshot(raw)
    for node_id in (CLOUD_NODE_ID, "pop:New York", "pop:Ashburn"):
        block = _fwd(snapshot, node_id)
        assert block["policies"] == []
        assert block["not_collected"] == ["WAN firewall rules", "Internet firewall rules"]
    assert _fwd(snapshot, "d:5003")["not_collected"] == []


def _rules(snapshot: dict, name: str) -> list[dict]:
    policy = next(p for p in _fwd(snapshot, CLOUD_NODE_ID)["policies"] if p["name"] == name)
    return policy["rules"]


def test_sample_firewall_rules_map_onto_forwarding_rules(snapshot):
    wan = _rules(snapshot, "WAN firewall rules")
    assert [(r["index"], r["name"], r["action"]) for r in wan] == [
        (1, "Isolate Denver from servers", "deny"),
        # Direction BOTH: a second rule with the ends swapped.
        (1, "Isolate Denver from servers (two-way rule, reverse direction)", "deny"),
        (2, "Sites to HQ servers", "allow"),
        (3, "Remote users to HQ", "allow"),
        (4, "Any to any", "allow"),
    ]
    # A site is every range of it.
    assert (wan[0]["src"], wan[0]["dst"]) == (["10.61.20.0/24"], ["10.50.10.0/24"])
    assert (wan[1]["src"], wan[1]["dst"]) == (["10.50.10.0/24"], ["10.61.20.0/24"])
    # A range is found by its entity id; a custom service is its protocol and ports.
    servers = wan[2]
    assert servers["src"] == ["10.60.20.0/24", "172.21.0.0/16"] and servers["dst"] == ["10.50.10.0/24"]
    assert (servers["protocol"], servers["dst_ports"], servers["unresolved"]) == ("tcp", "443", [])
    # A users group is not addresses: any, and named as unresolved.
    assert wan[3]["src"] == ["any"] and wan[3]["unresolved"] == ["users group VPN Users"]
    assert wan[3]["dst"] == ["10.50.10.0/24", "10.50.20.0/24", "10.50.1.0/24"]
    assert (wan[4]["src"], wan[4]["dst"], wan[4]["protocol"], wan[4]["dst_ports"]) == (["any"], ["any"], "any", "any")

    internet = _rules(snapshot, "Internet firewall rules")
    assert [(r["index"], r["action"], r["unresolved"]) for r in internet] == [
        (1, "deny", ["app category Malware"]),
        (2, "allow", []),
    ]


def _rule_raw(**fields) -> dict:
    return {"id": "x", "name": "Rule", "index": 1, "enabled": True, "action": "ALLOW", **fields}


def _one_policy(rules: list[dict], key: str = "wan_firewall", raw: dict | None = None) -> list[dict]:
    raw = raw or build_sample_raw()
    raw[key] = {"enabled": True, "rules": rules, "reduced": False}
    name = "WAN firewall rules" if key == "wan_firewall" else "Internet firewall rules"
    return _rules(build_snapshot(raw), name)


def test_firewall_rule_addresses_services_and_conditions_are_resolved_or_kept_unresolved():
    rules = _one_policy(
        [
            _rule_raw(
                index=2,
                name="Ranges and users",
                direction="FROM",
                source={
                    "ip": ["10.9.0.1"],
                    "ipRange": [{"from": "10.9.1.0", "to": "10.9.1.255"}],
                    "siteNetworkSubnet": [{"name": "Servers"}],
                    "user": [{"id": "nope", "name": "Dana Reyes"}],
                },
                destination={"networkInterface": [{"name": "HQ-DataCenter \\ LAN 01"}]},
                service={
                    "custom": [
                        {"port": ["80", "8080"], "protocol": "TCP"},
                        {"portRange": {"from": "1000", "to": "2000"}, "protocol": "TCP_UDP"},
                    ]
                },
            ),
            _rule_raw(
                index=1,
                name="Shared names",
                action="PROMPT",
                enabled=False,
                source={"siteNetworkSubnet": [{"name": "Users"}], "host": [{"name": "printer"}]},
                service={"standard": [{"name": "HTTPS"}, {"name": "Microsoft Teams"}]},
                schedule={"activeOn": "WORKING_HOURS"},
                connectionOrigin="REMOTE",
            ),
            _rule_raw(index=3, name="Isolated", action="RBI", service={"standard": [{"name": "SSH"}]}),
        ]
    )
    # Cato's order, by index.
    assert [r["name"] for r in rules] == ["Shared names", "Ranges and users", "Ranges and users", "Isolated"]

    shared = rules[0]
    assert shared["enabled"] is False and shared["action"] == "prompt"
    # "Users" is a range of several sites: not a guess at one of them.
    assert shared["src"] == ["any"] and shared["protocol"] == "any" and shared["dst_ports"] == "any"
    assert shared["unresolved"] == [
        "network range Users",
        "host printer",
        "service Microsoft Teams",
        "connection origin remote",
        "schedule working hours",
    ]

    # FROM: the rule applies from its destination to its source. One rule per protocol.
    tcp, udp = rules[1], rules[2]
    assert tcp["src"] == ["10.50.10.0/24", "10.50.20.0/24", "10.50.1.0/24"]
    assert tcp["dst"] == ["10.9.0.1/32", "10.9.1.0/24", "10.50.10.0/24", "10.88.0.11/32"]
    assert (tcp["protocol"], tcp["dst_ports"]) == ("tcp", "80,8080,1000-2000")
    assert (udp["protocol"], udp["dst_ports"], udp["src"], udp["dst"]) == ("udp", "1000-2000", tcp["src"], tcp["dst"])
    assert tcp["unresolved"] == udp["unresolved"] == []

    isolated = rules[3]
    assert (isolated["action"], isolated["comment"]) == ("allow", "Remote browser isolation")
    assert (isolated["protocol"], isolated["dst_ports"]) == ("tcp", "22")


def test_the_users_and_users_groups_a_source_names_are_kept_for_a_trace_asked_about_a_user():
    raw = build_sample_raw()
    # A users group whose one member is not connected: no address now.
    raw["user_groups"].append(
        {
            "id": "ug-9",
            "name": "Night shift",
            "members": [{"id": "9005", "displayName": "Morgan Ellis", "email": "morgan.ellis@example.com"}],
        }
    )
    rules = _one_policy(
        [
            _rule_raw(
                index=1,
                name="Dana and the servers",
                direction="TO",
                source={
                    "user": [{"id": "9001", "name": "Dana Reyes"}],
                    "siteNetworkSubnet": [{"id": "r-HQ-DataCenter-10.50.10.0/24", "name": "Servers"}],
                    "host": [{"name": "printer"}],
                },
            ),
            _rule_raw(index=2, name="Night shift", direction="TO", source={"usersGroup": [{"id": "ug-9"}]}),
            _rule_raw(
                index=3,
                name="Madison and the users",
                direction="BOTH",
                source={"site": [{"id": "1002", "name": "Branch-Madison"}]},
                destination={
                    "user": [{"name": "Jordan Blake"}, {"id": "u-77", "name": "Plexus Service"}],
                    "usersGroup": [{"id": "ug-4", "name": "All Staff"}],
                },
            ),
        ],
        raw=raw,
    )
    assert [r["name"] for r in rules] == [
        "Dana and the servers",
        "Night shift",
        "Madison and the users",
        "Madison and the users (two-way rule, reverse direction)",
    ]
    dana, night, forward, reverse = rules

    # Asked about no user, as before: Dana's VPN address, the host unresolved.
    assert dana["src"] == ["any"] and dana["unresolved"] == ["host printer"]
    # Asked about one: the user by its id, name and e-mail, beside the range; the host may match.
    assert dana["src_cidrs"] == ["10.50.10.0/24"]
    user, host = dana["src_names"]
    assert (user["kind"], user["text"]) == ("user", "user Dana Reyes") and "email_unknown" not in user
    assert user["keys"] == ["9001", "dana reyes", "dana.reyes@example.com"]
    assert (host["kind"], host["text"]) == ("other", "host printer")

    # Its only member is not connected: no address, so only a trace asked about a user can match it.
    assert night["src"] == [] and night["src_cidrs"] == [] and night["unresolved"] == []
    [group] = night["src_names"]
    assert group["keys"] == ["9005", "morgan ellis", "morgan.ellis@example.com"]

    # The reverse direction of a two-way rule starts at its destination: the users are its source there.
    assert "src_names" not in forward
    jordan, service, staff = reverse["src_names"]
    assert {"9006", "jordan blake", "jordan.blake@example.com"} <= set(jordan["keys"])
    # Not in the collected user list: known by the rule's id and name only.
    assert service["keys"] == ["plexus service", "u-77"] and service["email_unknown"] is True
    assert (staff["kind"], staff["keys"]) == ("users_group", None)
    assert reverse["unresolved"] == ["user Jordan Blake", "user Plexus Service", "users group All Staff"]


def test_what_a_rule_matches_on_of_the_connection_is_kept_as_conditions():
    """A trace that knows who the flow is from decides them; the texts stay
    in ``unresolved`` for one that does not."""
    remote = ["REMOTE_BROWSER", "REMOTE_CLIENT", "REMOTE_EXTENSION"]
    rules = _one_policy(
        [
            _rule_raw(
                index=1,
                name="Everything",
                connectionsOriginList=["REMOTE_CLIENT"],
                connectionOrigin="ANY",
                country=[{"id": "US", "name": "United States"}, {"id": "CA", "name": "Canada"}],
                deviceOS=["WINDOWS", "MACOS"],
                device=[{"id": "dp-1", "name": "Managed laptops"}],
            ),
            # The field the list replaces: remote is every remote kind.
            _rule_raw(index=2, name="Older account", connectionOrigin="REMOTE"),
            _rule_raw(index=3, name="Every origin", connectionsOriginList=["SITE", *remote], connectionOrigin="SITE"),
            _rule_raw(index=4, name="Any origin", connectionOrigin="ANY", connectionsOriginList=[]),
            # An OS Plexus cannot tell from another: text only.
            _rule_raw(index=5, name="New OS", deviceOS=["WINDOWS", "TOASTER"]),
        ],
        key="internet_firewall",
    )
    everything, older, every, any_, new = rules
    assert everything["conditions"] == [
        {"kind": "origin", "values": ["REMOTE_CLIENT"], "texts": ["connection origin remote client"]},
        {
            "kind": "country",
            "values": [["US", "United States"], ["CA", "Canada"]],
            "texts": ["connection country United States", "connection country Canada"],
        },
        {"kind": "os", "values": ["WINDOWS", "MACOS"], "texts": ["device OS WINDOWS", "device OS MACOS"]},
    ]
    assert everything["unresolved"] == [
        "connection origin remote client",
        "connection country United States",
        "connection country Canada",
        "device posture Managed laptops",
        "device OS WINDOWS",
        "device OS MACOS",
    ]
    assert older["conditions"] == [{"kind": "origin", "values": remote, "texts": ["connection origin remote"]}]
    for rule in (every, any_):
        assert "conditions" not in rule and rule["unresolved"] == [], rule["name"]
    assert "conditions" not in new and new["unresolved"] == ["device OS WINDOWS", "device OS TOASTER"]


def _system(name: str, end: str = "source", raw: dict | None = None) -> dict:
    """A WAN rule whose ``end`` names only the system group ``name``."""
    [rule] = _one_policy([_rule_raw(**{end: {"systemGroup": [{"id": "11S", "name": name}]}})], raw=raw)
    return rule


def test_a_system_group_is_the_addresses_it_stands_for_at_each_end():
    ranges = ["10.50.10.0/24", "10.50.20.0/24", "10.50.1.0/24", "10.60.20.0/24", "10.61.20.0/24", "172.21.0.0/16"]
    # The pools the users are given, which hold the addresses of those connected remotely.
    remote = ["10.88.0.0/16", "10.89.0.0/24"]
    for end, field in (("source", "src"), ("destination", "dst")):
        sites = _system("All Sites", end)
        assert sorted(sites[field]) == sorted(ranges) and sites["unresolved"] == [], end
    assert _system("All Remote Users")["src"] == remote
    for name in ("All Remote Users", "All Users", "All SDP Users", "All VPN Users"):
        # Cato matches no user behind a site as a destination: their remote addresses are all there is.
        found = _system(name, "destination")
        assert found["dst"] == remote and found["unresolved"] == [], name
    # At a flow's start these hold users at a site too, whose address does not say who they are.
    for name in ("All Users", "All SDP Users", "All VPN Users"):
        found = _system(name)
        assert found["src"] == ["any"] and found["unresolved"] == [f"system group {name}"], name
        [who] = found["src_names"]
        assert (who["kind"], who["value"], who["text"]) == ("system_group", name, f"system group {name}")
    # One Plexus does not know.
    other = _system("All Contractors", "destination")
    assert other["dst"] == ["any"] and other["unresolved"] == ["destination system group All Contractors"]


def test_an_object_both_ends_name_is_said_of_each():
    """A trace that decides the users of the source takes their entries out
    of ``unresolved``: what the destination names must not be the same entry."""
    both = {
        "host": [{"id": "h-1", "name": "printer"}],
        "systemGroup": [{"id": "11S", "name": "All Contractors"}],
        "globalIpRange": [{"id": "gr-9", "name": "Elsewhere"}],
    }
    source = ["host printer", "system group All Contractors", "global IP range Elsewhere"]
    destination = [f"destination {text}" for text in source]
    fields = {"source": both, "destination": both, "direction": "BOTH"}
    application = {"globalIpRange": both["globalIpRange"]}
    rules = _one_policy([_rule_raw(**fields, application=application, exceptions=[_rule_raw(**fields)])])
    assert len(rules) == 2
    for each in rules:
        texts = [*source, *destination, "application global IP range Elsewhere", "exception Rule"]
        assert sorted(each["unresolved"]) == sorted(texts), each["name"]
        assert {c["text"] for c in each["src_names"]} == set(source)
        assert [c["text"] for c in each["app_names"]] == ["application global IP range Elsewhere"]
        for left in each["exceptions"]:
            assert sorted(left["unresolved"]) == sorted([*source, *destination])
            assert {c["text"] for c in left["src_names"]} == set(source)

    # A trace to an application decides the names of the destination; the
    # country a user connects from is not the one the traffic goes to.
    us = [{"id": "US", "name": "United States"}]
    to = {**both, "country": us, "application": [{"id": "youtube", "name": "YouTube"}]}
    [away] = _one_policy([_rule_raw(source=both, destination=to, country=us)], key="internet_firewall")
    named = [*destination, "country United States", "application YouTube"]
    assert sorted(away["unresolved"]) == sorted([*source, *named, "connection country United States"])
    assert {c["text"] for c in away["dst_names"]} == set(named)
    assert [c["texts"] for c in away["conditions"]] == [["connection country United States"]]


def test_all_sites_is_not_resolved_while_a_range_may_be_missing():
    def unresolved(**changes) -> bool:
        found = _system("All Sites", raw={**build_sample_raw(), **changes})
        assert (found["src"] == ["any"]) == bool(found["unresolved"])
        return found["unresolved"] == ["system group All Sites"]

    sample = build_sample_raw()
    assert not unresolved()
    # Only some of the sites were asked for.
    assert unresolved(options={**sample["options"], "site_name_contains": "HQ"})
    # The ranges were not read, or routes a BGP peer advertises are not known.
    denied = {"scope": "account", "path": "entityLookup.siteRange", "status": 403, "message": "denied"}
    assert unresolved(errors=[denied])
    assert unresolved(bgp_peers=[{"id": "b1", "siteId": "1002", "site": {"id": "1002"}, "name": "Core"}])


def test_a_user_group_at_a_destination_never_holds_a_pool_that_is_only_assumed():
    raw = build_sample_raw()
    raw["options"] = {**raw["options"], "default_user_range": ""}
    found = _system("All SDP Users", "destination", raw)
    # The addresses in use then, not that of Priya, who is in the office.
    assert found["dst"] == ["10.88.0.11/32", "10.88.0.12/32", "10.88.0.14/32", "10.89.0.0/24"]
    # Every rule keeps its own list: neighbours are one range in it.
    raw["users"] = [
        {"id": f"95{n:02}", "name": f"User {n:02}", "connectivityStatus": "connected", "internalIP": f"10.88.4.{n}"}
        for n in range(64, 96)
    ]
    assert _system("All SDP Users", "destination", raw)["dst"] == ["10.88.4.64/27", "10.89.0.0/24"]
    # Users not read: nothing is known of their addresses.
    raw["errors"] = [{"scope": "account", "path": "accountSnapshot.users", "status": 403, "message": "denied"}]
    assert _system("All SDP Users", "destination", raw)["unresolved"] == ["destination system group All SDP Users"]


def test_the_exceptions_of_a_rule_are_kept_as_rules_of_their_own():
    dana = {"user": [{"id": "9001", "name": "Dana Reyes"}]}
    servers = {"siteNetworkSubnet": [{"id": "r-HQ-DataCenter-10.50.10.0/24", "name": "Servers"}]}
    rules = _one_policy(
        [
            _rule_raw(
                name="Apart",
                action="BLOCK",
                direction="BOTH",
                source={"site": [{"id": "1002", "name": "Branch-Madison"}]},
                exceptions=[
                    {
                        "name": "Dana to the servers",
                        "direction": "TO",
                        "source": dana,
                        "destination": servers,
                        "service": {"custom": [{"port": ["443"], "protocol": "TCP"}]},
                        "connectionsOriginList": ["REMOTE_CLIENT"],
                        "device": [{"name": "Managed"}],
                    },
                    # The reduced query reads the name only.
                    {"name": "Unread"},
                ],
            ),
        ]
    )
    # Both directions of the rule carry them, and say so for a trace that does not evaluate them.
    assert len(rules) == 2 and rules[0]["exceptions"] == rules[1]["exceptions"]
    assert rules[0]["unresolved"] == rules[1]["unresolved"] == ["exception Dana to the servers", "exception Unread"]
    named, *unread = rules[0]["exceptions"]
    assert (named["name"], named["text"]) == ("Dana to the servers", "exception Dana to the servers")
    assert (named["src"], named["dst"]) == (["10.88.0.11/32"], ["10.50.10.0/24"])
    assert named["services"] == [["tcp", "443"]] and named["src_names"][0]["text"] == "user Dana Reyes"
    assert named["conditions"][0]["kind"] == "origin"
    assert named["unresolved"] == ["connection origin remote client", "device posture Managed"]
    # With nothing to tell it by, it may take any flow out, in either direction of the rule.
    assert len(unread) == 2 and all(e["name"] == "Unread" and len(e["unresolved"]) == 1 for e in unread)


def test_a_firewall_rule_outside_its_active_period_is_skipped_as_cato_skips_it():
    def period(**fields) -> dict:
        return {"effectiveFrom": None, "expiresAt": None, "useEffectiveFrom": False, "useExpiresAt": False, **fields}

    rules = _one_policy(
        [
            _rule_raw(
                index=1, name="Expired", activePeriod=period(useExpiresAt=True, expiresAt="2001-01-01T00:00:00Z")
            ),
            _rule_raw(
                index=2, name="Not yet", activePeriod=period(useEffectiveFrom=True, effectiveFrom="2999-01-01T00:00:00")
            ),
            _rule_raw(
                index=3,
                name="Current",
                activePeriod=period(
                    useEffectiveFrom=True,
                    effectiveFrom="2001-01-01T00:00:00.000Z",
                    useExpiresAt=True,
                    expiresAt="2999-01-01T00:00:00+02:00",
                ),
            ),
            # A bound whose flag is off does not count.
            _rule_raw(index=4, name="Unused bound", activePeriod=period(expiresAt="2001-01-01T00:00:00Z")),
            _rule_raw(index=5, name="Unreadable", activePeriod=period(useExpiresAt=True, expiresAt="next week")),
            _rule_raw(index=6, name="Always"),
        ]
    )
    assert [(r["index"], r["enabled"], r["unresolved"]) for r in rules] == [
        (1, False, []),
        (2, False, []),
        (3, True, []),
        (4, True, []),
        (5, True, ["active period until next week"]),
        (6, True, []),
    ]


def test_a_firewall_rule_matching_on_device_attributes_is_kept_unresolved():
    (rule,) = _one_policy(
        [
            _rule_raw(
                deviceAttributes={
                    "category": ["IoT"],
                    "manufacturer": [],
                    "model": [],
                    "os": [],
                    "osVersion": ["12"],
                    "type": ["Printer"],
                }
            )
        ]
    )
    assert rule["unresolved"] == ["device category IoT", "device OS version 12", "device type Printer"]


def test_global_ip_range_objects_named_by_rules_are_resolved_when_collected():
    rules = _one_policy(
        [
            _rule_raw(
                index=1,
                name="Lab pool to scanners",
                source={"globalIpRange": [{"id": "gr-1", "name": "Lab-Pool"}]},
                # By name, and a from-to range that is not one subnet.
                destination={"ip": ["10.9.0.1"], "globalIpRange": [{"name": "Scanners"}]},
            ),
            _rule_raw(index=2, name="Retired object", source={"globalIpRange": [{"id": "gr-9", "name": "Retired"}]}),
        ]
    )
    pool, retired = rules
    assert pool["src"] == ["10.77.128.0/22"] and pool["dst"] == ["10.9.0.1/32", "10.50.10.200/30"]
    assert pool["unresolved"] == []
    # An object the account does not list: any, and named as unresolved.
    assert retired["src"] == ["any"] and retired["unresolved"] == ["global IP range Retired"]

    # The objects were not read (the query failed): never a guess from the name.
    raw = build_sample_raw()
    raw["global_ip_ranges"] = None
    pool_rule = _rule_raw(index=1, name="Lab pool", source={"globalIpRange": [{"id": "gr-1", "name": "Lab-Pool"}]})
    raw["wan_firewall"] = {"enabled": True, "rules": [pool_rule], "reduced": False}
    (pool,) = _rules(build_snapshot(raw), "WAN firewall rules")
    assert pool["src"] == ["any"] and pool["unresolved"] == ["global IP range Lab-Pool"]


def test_a_firewall_policy_turned_off_has_no_rules_and_an_unknown_default():
    # What Cato does with traffic when a policy is off is not documented: never a guess.
    raw = build_sample_raw()
    raw["wan_firewall"]["enabled"] = False
    policy = next(p for p in _fwd(build_snapshot(raw), CLOUD_NODE_ID)["policies"] if p["name"] == "WAN firewall rules")
    assert policy["rules"] == [] and policy["default"] == "unknown"


def test_ha_sockets_ipsec_sites_and_users_carry_forwarding_too(snapshot):
    assert _fwd(snapshot, "d:5002")["routes"] == _fwd(snapshot, "d:5001")["routes"]
    ipsec = _fwd(snapshot, "s:1004")
    assert [(r["prefix"], r["peer"]) for r in ipsec["routes"]] == [
        ("172.21.0.0/16", None),
        ("0.0.0.0/0", {"org_node": "pop:Ashburn"}),
    ]
    # Each IPsec tunnel is an interface of the site, named like its edge.
    assert [(i["name"], i["kind"], i["ip"], i["enabled"]) for i in ipsec["interfaces"]] == [
        ("IPsec tunnel (primary)", "tunnel", "192.0.2.90", True),
        ("IPsec tunnel (secondary)", "tunnel", "192.0.2.91", True),
        ("VPC (172.21.0.0/16)", "lan", "", True),
    ]
    # Dana's Split Tunnel rule (decided by her Client's report): one exception, the rest to her PoP.
    user = _fwd(snapshot, "cato:user:9001")
    assert user["interfaces"][0]["ip"] == "10.88.0.11" and user["interfaces"][0]["kind"] == "tunnel"
    assert [(r["prefix"], r["kind"]) for r in user["routes"]] == [
        ("10.88.0.11/32", "connected"),
        ("10.77.128.0/22", "static"),
        ("0.0.0.0/0", "default"),
    ]


def _ipsec_site(raw: dict) -> dict:
    return next(s for s in raw["sites"] if s["id"] == "1004")


def test_ipsec_tunnel_states_follow_the_site():
    # Cato reports no state per tunnel: a disconnected site has every tunnel down.
    raw = build_sample_raw()
    _ipsec_site(raw)["connectivityStatus"] = "disconnected"
    snap = build_snapshot(raw)
    tunnels = [e for e in snap["edges"] if e["a"] == "s:1004"]
    assert [(e["b"], e["status"]) for e in tunnels] == [("pop:Ashburn", "unreachable"), ("pop:Ashburn", "unreachable")]
    block = _fwd(snap, "s:1004")
    assert [(i["name"], i["enabled"]) for i in block["interfaces"] if i["kind"] == "tunnel"] == [
        ("IPsec tunnel (primary)", False),
        ("IPsec tunnel (secondary)", False),
    ]
    # Still routed by its PoP, where the trace meets the down tunnels.
    assert block["routes"][-1]["peer"] == {"org_node": "pop:Ashburn"}
    assert {r["prefix"]: r["peer"] for r in _fwd(snap, "pop:Ashburn")["routes"]}["172.21.0.0/16"] == {
        "org_node": "s:1004"
    }
    site = next(s for s in snap["sites"] if s["id"] == "1004")
    assert [r[4] for r in _section(site, "IPsec tunnel")["rows"]] == ["unreachable", "unreachable"]

    _ipsec_site(raw)["connectivityStatus"] = "degraded"
    degraded = [e["status"] for e in build_snapshot(raw)["edges"] if e["a"] == "s:1004"]
    assert degraded == ["degraded", "degraded"]

    # No PoP: the one tunnel to the Cato Cloud, as for a Socket.
    _ipsec_site(raw)["popName"] = None
    _ipsec_site(raw)["connectivityStatus"] = "disconnected"
    links = [(e["b"], e["kind"], e["status"]) for e in build_snapshot(raw)["edges"] if e["a"] == "s:1004"]
    assert links == [(CLOUD_NODE_ID, "vpn", "unreachable")]


_SITE_BLOCKS = ("d:5001", "d:5002", "d:5003", "d:5004", "s:1004")


def test_a_site_with_a_bgp_peer_may_learn_routes_that_are_not_collected():
    raw = build_sample_raw()
    # Named by site name only (the reduced query's peers may lack the id).
    raw["bgp_peers"] = [_BGP_PEER, {"id": "b-2", "name": "VPC router", "site": {"name": "aws-us-east-1"}}]
    snap = build_snapshot(raw)
    notes = {node_id: _fwd(snap, node_id)["not_collected"] for node_id in _SITE_BLOCKS}
    assert notes == {
        "d:5001": [],
        "d:5002": [],
        "d:5003": ["Routes learned by BGP"],
        "d:5004": [],
        "s:1004": ["Routes learned by BGP"],
    }
    assert _fwd(snap, "pop:New York")["not_collected"] == [] and _fwd(snap, CLOUD_NODE_ID)["not_collected"] == []

    columns = ["Peer", "Peer IP", "Peer ASN", "Cato IP", "Cato ASN", "Advertises"]
    row = ["Core router", "10.60.20.2", "65010", "10.60.20.1", "8075", "Default route, Summary routes 10.0.0.0/8"]
    site = next(s for s in snap["sites"] if s["id"] == "1002")
    socket = next(n for n in snap["nodes"] if n["id"] == "d:5003")
    for entity in (site, socket):
        section = _section(entity, "BGP peers")
        assert section["columns"] == columns and section["rows"] == [row]
    assert not any(s["title"] == "BGP peers" for s in next(x for x in snap["sites"] if x["id"] == "1001")["sections"])


def test_bgp_peers_not_read_are_a_note_on_every_site():
    raw = build_sample_raw()
    raw["bgp_peers"] = None
    snap = build_snapshot(raw)
    for node_id in _SITE_BLOCKS:
        assert _fwd(snap, node_id)["not_collected"] == ["Routes learned by BGP (BGP peers were not read)"]
    # The PoPs and the Cloud have the ranges; only the sites may learn more.
    assert _fwd(snap, "pop:Ashburn")["not_collected"] == []
    # Read and empty: nothing is missing (the sample).
    assert all(_fwd(build_snapshot(build_sample_raw()), n)["not_collected"] == [] for n in _SITE_BLOCKS)


def test_ranges_not_read_leave_every_route_table_incomplete():
    raw = build_sample_raw()
    raw["ranges"] = raw["interfaces"] = []
    raw["errors"] = [{"scope": "account", "path": "entityLookup siteRange", "status": 403, "message": "denied"}]
    snap = build_snapshot(raw)
    for node_id in (*_SITE_BLOCKS, "pop:Ashburn", "pop:New York", CLOUD_NODE_ID):
        assert _fwd(snap, node_id)["not_collected"] == ["Route table (site network ranges)"], node_id
    assert _fwd(snap, "cato:user:9001")["not_collected"] == []

    # Not asked for: neither the ranges nor the BGP peers were read, and one note says so.
    raw = build_sample_raw()
    raw["options"] = {**raw["options"], "include_ranges": False}
    raw["ranges"] = raw["interfaces"] = []
    raw["bgp_peers"] = None
    snap = build_snapshot(raw)
    for node_id in (*_SITE_BLOCKS, "pop:Ashburn", CLOUD_NODE_ID):
        assert _fwd(snap, node_id)["not_collected"] == ["Route table (site network ranges)"], node_id


# ── Split Tunnel policy ──────────────────────────────────────────────────────

_DANA_ID, _SAM_ID, _PRIYA_ID, _LEE_ID = (f"{USER_NODE_PREFIX}{n}" for n in ("9001", "9002", "9003", "9004"))


def _split_rule(index: int, name: str, action: str, **fields) -> dict:
    return {
        "id": f"t-{index}",
        "name": name,
        "index": index,
        "enabled": True,
        "action": action,
        "source": {"user": [{"id": "9001", "name": "Dana Reyes"}], "usersGroup": []},
        "platform": [],
        "country": [],
        "destination": {"application": [], "globalIpRange": [], "domain": [], "fqdn": []},
        "sourceNetwork": {"sourceNetworkType": "ANY"},
        "coverage": "ALL",
        "routingPriority": "TUNNEL",
        **fields,
    }


def _with_split(rules: list[dict], reports: list[dict] | None = None, **policy) -> dict:
    """The sample with these Split Tunnel rules and, when given, these Client
    reports (else the reports were not collected)."""
    raw = build_sample_raw()
    raw["split_tunnel"] = {"enabled": True, "rules": rules, "reduced": False, **policy}
    raw["client_reports"] = None if reports is None else {"from": "", "to": "", "rows": reports}
    return build_snapshot(raw)


def _report(split: str, device: str = "LT-DANA", user: str = "9001") -> dict:
    """A Client Connectivity Policy report, as ``collect_client_reports`` stores it."""
    return {
        "user_id": user,
        "user_name": "Dana Reyes",
        "device_name": device,
        "os_type": "OS_WINDOWS",
        "split_tunnel_configuration": split,
        "office_mode": "Disabled",
        "trusted_networks": "Enabled",
        "src_ip": "198.51.100.201",
        "pop_name": "New York",
        "time": "2026-10-01T12:40:05Z",
        "event_count": 3,
    }


def _routes(block: dict) -> list[tuple]:
    return [(r["prefix"], r["kind"], r["interface"], r["peer"], r["source"]) for r in block["routes"]]


def _split_rows(snapshot: dict, node_id: str) -> dict:
    node = next(n for n in snapshot["nodes"] if n["id"] == node_id)
    return dict(_section(node, "Split Tunnel")["rows"])


_TO_NEW_YORK = {"org_node": "pop:New York"}
_CONNECTED = ("10.88.0.11/32", "connected", "Cato Client", None, "Address given by Cato")
_FULL_TUNNEL = [_CONNECTED, ("0.0.0.0/0", "default", "", _TO_NEW_YORK, "Cato Client tunnel to PoP New York")]


def test_an_except_rule_sends_its_exception_ranges_out_of_the_device_and_the_rest_to_the_pop(snapshot):
    sam = _fwd(snapshot, _SAM_ID)
    assert _routes(sam) == [
        ("10.88.0.12/32", "connected", "Cato Client", None, "Address given by Cato"),
        (
            "10.77.128.0/22",
            "static",
            "Local network (direct)",
            None,
            "Split Tunnel rule Sam direct to the lab: exception",
        ),
        ("0.0.0.0/0", "default", "", {"org_node": "pop:Ashburn"}, "Cato Client tunnel to PoP Ashburn"),
    ]
    # The device's own network: no address is collected, as for the Cloud's "Internet".
    assert [(i["name"], i["kind"], i["ip"]) for i in sam["interfaces"]][1] == ("Local network (direct)", "wan", "")
    # A domain exception is no route: the default route may not be what carries a flow.
    assert sam["not_collected"] == ["Route table (Split Tunnel exceptions by domain, FQDN or application)"]
    rows = _split_rows(snapshot, _SAM_ID)
    assert rows["Rule"] == "1 Sam direct to the lab"
    assert rows["Mode"] == "Route all traffic to Cato except the exceptions"
    assert rows["Exceptions"] == "Lab-Pool (10.77.128.0/22), domain updates.example.com"
    assert (rows["Coverage"], rows["Routing priority"]) == ("All traffic", "Tunnel")


def test_an_only_selected_rule_sends_its_ranges_to_the_pop_and_the_rest_out_of_the_device(snapshot):
    lee = _fwd(snapshot, _LEE_ID)
    assert _routes(lee) == [
        ("10.88.0.14/32", "connected", "Cato Client", None, "Address given by Cato"),
        ("10.0.0.0/8", "static", "", _TO_NEW_YORK, "Split Tunnel rule Lee corporate only: routed to Cato"),
        (
            "0.0.0.0/0",
            "default",
            "Local network (direct)",
            None,
            "Split Tunnel rule Lee corporate only: everything else leaves the device directly",
        ),
    ]
    assert lee["not_collected"] == []
    rows = _split_rows(snapshot, _LEE_ID)
    assert rows["Mode"] == "Route only the selected destinations to Cato"
    assert rows["Selected destinations"] == "Corp-Networks (10.0.0.0/8)"


def _direct(snapshot: dict, node_id: str) -> dict:
    return next(i for i in _fwd(snapshot, node_id)["interfaces"] if i["name"] == "Local network (direct)")


def test_the_direct_interface_sits_behind_the_public_address_the_client_connects_from(snapshot):
    # Sam's sample public address is a documentation one, which stands for a public address.
    assert _direct(snapshot, _SAM_ID)["behind_ip"] == "198.51.100.12"
    assert _direct(snapshot, _LEE_ID)["behind_ip"] == "198.51.100.204"
    sam = next(n for n in snapshot["nodes"] if n["id"] == _SAM_ID)
    assert sam["device_name"] == "LT-SAM"

    def lee_from(**fields) -> dict:
        raw = build_sample_raw()
        lee = next(u for u in raw["users"] if u["id"] == "9004")
        lee.update(fields)
        return _direct(build_snapshot(raw), _LEE_ID)

    # A global address, from the location record when remoteIP is empty.
    assert lee_from(remoteIP="", remoteIPInfo={"ip": "198.51.100.34"})["behind_ip"] == "198.51.100.34"
    # A private or missing address is not one a device on the map can answer on.
    assert "behind_ip" not in lee_from(remoteIP="192.168.1.20", remoteIPInfo={"ip": "192.168.1.20"})
    assert "behind_ip" not in lee_from(remoteIP="", remoteIPInfo={})


def test_no_rule_matching_and_office_mode_keep_the_full_tunnel(snapshot):
    # Rules 1 and 2 name other users; rule 3 is a group's, for a platform Dana does not run.
    first_three = _with_split(build_sample_raw()["split_tunnel"]["rules"][:3])
    assert _routes(_fwd(first_three, _DANA_ID)) == _FULL_TUNNEL
    assert _fwd(first_three, _DANA_ID)["not_collected"] == []
    assert _split_rows(first_three, _DANA_ID) == {"Rule": "No rule matches: all traffic to Cato"}
    # Office Mode: behind the site, the policy does not apply. A plain note, not a route note.
    priya = _fwd(snapshot, _PRIYA_ID)
    assert [r["kind"] for r in priya["routes"]] == ["connected", "default"]
    assert priya["not_collected"] == [
        "Split Tunnel policy does not apply in Office Mode: the site's configuration steers the traffic"
    ]
    assert _split_rows(snapshot, _PRIYA_ID) == {"Rule": "Office Mode: the policy does not apply"}


def test_a_rule_that_may_match_ahead_of_one_that_does_leaves_the_choice_undetermined():
    groups = _split_rule(
        1, "Remote staff", "ROUTE_ONLY_SELECTED", source={"user": [], "usersGroup": [{"id": "g", "name": "Staff"}]}
    )
    # A users group the account does not list: its members are not known.
    snap = _with_split([groups, _split_rule(2, "Dana direct", "ROUTE_ONLY_SELECTED")])
    dana = _fwd(snap, _DANA_ID)
    assert _routes(dana) == _FULL_TUNNEL
    assert dana["not_collected"] == [
        "Route table (Split Tunnel rule Remote staff may apply: the members of users group Staff were not read)"
    ]
    assert (
        _split_rows(snap, _DANA_ID)["Rule"]
        == "Undetermined: rule 1 Remote staff may apply (the members of users group Staff were not read)"
    )
    # The users groups were not collected at all.
    raw = build_sample_raw()
    raw["user_groups"] = raw["client_reports"] = None
    raw["split_tunnel"] = {"enabled": True, "rules": [groups], "reduced": False}
    assert _fwd(build_snapshot(raw), _DANA_ID)["not_collected"] == [
        "Route table (Split Tunnel rule Remote staff may apply: users groups are not collected)"
    ]

    # Every criterion Plexus cannot evaluate is named; one that does not match skips the rule.
    managed = _split_rule(1, "Managed", "OFF", sourceNetwork={"sourceNetworkType": "ANY_MANAGED_NETWORK"})
    linux = _split_rule(1, "Linux", "OFF", platform=["LINUX"])
    abroad = _split_rule(2, "Abroad", "OFF", country=[{"id": "FR", "name": "France"}])
    home = _split_rule(3, "Home", "OFF", country=[{"id": "US", "name": "United States"}], platform=["WINDOWS"])
    assert _fwd(_with_split([managed]), _DANA_ID)["not_collected"] == [
        "Route table (Split Tunnel rule Managed may apply: whether the device is on a managed network is not "
        "known (not reported by Cato's API; the Client's last report is not collected))"
    ]
    snap = _with_split([linux, abroad, home])
    assert _fwd(snap, _DANA_ID)["not_collected"] == [] and _split_rows(snap, _DANA_ID)["Rule"] == "3 Home"
    assert _split_rows(snap, _DANA_ID)["Mode"] == "Off: all traffic to Cato"


def test_a_rule_from_the_reduced_query_may_match_on_countries_it_does_not_have():
    snap = _with_split([_split_rule(1, "Dana direct", "ROUTE_ONLY_SELECTED")], reduced=True)
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL
    assert _fwd(snap, _DANA_ID)["not_collected"] == [
        "Route table (Split Tunnel rule Dana direct may apply: its countries are not collected "
        "(fields Cato did not return))"
    ]


def test_a_split_tunnel_policy_not_collected_is_a_route_note_on_every_remote_user():
    raw = build_sample_raw()
    raw["split_tunnel"] = None
    snap = build_snapshot(raw)
    for node_id in (_DANA_ID, _SAM_ID, _LEE_ID):
        assert _fwd(snap, node_id)["not_collected"] == ["Route table (Split Tunnel policy)"], node_id
        assert _split_rows(snap, node_id) == {"Rule": "Not collected"}
    # The routes are Cato's default, which the note says rests on data not collected.
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL
    cloud = next(n for n in snap["nodes"] if n["id"] == CLOUD_NODE_ID)
    assert dict(_section(cloud, "Cato Cloud")["rows"])["Split Tunnel policy"] == "Not collected"
    assert not any(s["title"].startswith("Split Tunnel policy") for s in cloud["sections"])
    # The Cloud's block has no list, and a plain note (its own routes do not rest on the policy).
    assert "split_tunnel" not in cloud["forwarding"]
    assert cloud["forwarding"]["not_collected"] == ["Split Tunnel policy"]


def test_the_cloud_block_lists_the_split_tunnel_rules_in_order(snapshot):
    cloud = _fwd(snapshot, CLOUD_NODE_ID)
    assert cloud["split_tunnel"] == [
        {
            "index": 1,
            "name": "Sam direct to the lab",
            "mode": "except",
            "applies_to": "Sam Okafor",
            "cidrs": ["10.77.128.0/22"],
            "unresolved": ["domain updates.example.com"],
        },
        {
            "index": 2,
            "name": "Lee corporate only",
            "mode": "only",
            "applies_to": "Lee Park",
            "cidrs": ["10.0.0.0/8"],
            "unresolved": [],
        },
        {
            "index": 3,
            "name": "Contractors on Linux",
            "mode": "except",
            "applies_to": "group Contractors; platform LINUX",
            "cidrs": [],
            "unresolved": ["FQDN repo.example.com"],
        },
        {
            "index": 4,
            "name": "Contractors away from the office",
            "mode": "except",
            "applies_to": "group Contractors; source network any unmanaged network",
            "cidrs": ["10.77.128.0/22"],
            "unresolved": [],
        },
    ]
    assert cloud["not_collected"] == []
    # Only the Cloud carries the list.
    assert all("split_tunnel" not in n.get("forwarding", {}) for n in snapshot["nodes"] if n["id"] != CLOUD_NODE_ID)


def test_the_cloud_split_tunnel_list_skips_disabled_rules_and_names_what_is_not_an_address():
    rules = [
        _split_rule(1, "Dana old", "ROUTE_ONLY_SELECTED", enabled=False),
        # No name, the pre-2026 spelling, a range that is not collected, an application, any user in a country.
        _split_rule(
            2,
            "",
            "INCLUDE",
            source={"user": [], "usersGroup": []},
            country=[{"id": "NL", "name": "Netherlands"}],
            destination={
                "application": [{"id": "app-1", "name": "Demo Meetings"}],
                "globalIpRange": [{"id": "gr-1", "name": "Lab-Pool"}, {"id": "gr-404", "name": "Retired"}],
                "domain": [],
                "fqdn": [],
            },
        ),
        _split_rule(3, "Dana off", "OFF"),
        _split_rule(4, "Dana file", "USER_DEFINED"),
        _split_rule(5, "Dana new", "SOMETHING_NEW"),
    ]
    listed = _fwd(_with_split(rules), CLOUD_NODE_ID)["split_tunnel"]
    assert listed[0] == {
        "index": 2,
        "name": "Rule 2",
        "mode": "only",
        "applies_to": "Any user; country Netherlands",
        "cidrs": ["10.77.128.0/22"],
        "unresolved": ["global IP range Retired", "application Demo Meetings"],
    }
    assert [(r["index"], r["name"], r["mode"]) for r in listed[1:]] == [
        (3, "Dana off", "off"),
        (4, "Dana file", "user"),
        (5, "Dana new", ""),
    ]
    assert all(r["applies_to"] == "Dana Reyes" and r["cidrs"] == [] and r["unresolved"] == [] for r in listed[1:])


def test_the_cloud_split_tunnel_list_is_empty_when_the_policy_is_off_or_has_no_enabled_rule():
    rule = _split_rule(1, "Dana direct", "ROUTE_ONLY_SELECTED")
    off = _fwd(_with_split([rule], enabled=False), CLOUD_NODE_ID)
    assert off["split_tunnel"] == [] and off["not_collected"] == []
    none_enabled = _fwd(_with_split([{**rule, "enabled": False}]), CLOUD_NODE_ID)
    assert none_enabled["split_tunnel"] == [] and none_enabled["not_collected"] == []


def test_an_account_without_its_users_has_no_split_tunnel_list_and_no_note_for_it():
    # The policy is read with the users: without them it is not missing, it does not apply.
    raw = build_sample_raw()
    raw["options"] = {**(raw.get("options") or {}), "include_users": False}
    raw["split_tunnel"] = None
    cloud = _fwd(build_snapshot(raw), CLOUD_NODE_ID)
    assert "split_tunnel" not in cloud and "Split Tunnel policy" not in cloud["not_collected"]


def test_a_disabled_policy_and_an_off_rule_are_the_full_tunnel():
    snap = _with_split([_split_rule(1, "Dana direct", "ROUTE_ONLY_SELECTED")], enabled=False)
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL and _fwd(snap, _DANA_ID)["not_collected"] == []
    assert _split_rows(snap, _DANA_ID) == {"Rule": "Policy disabled: all traffic to Cato"}
    # A disabled rule is skipped.
    snap = _with_split([_split_rule(1, "Dana direct", "ROUTE_ONLY_SELECTED", enabled=False)])
    assert _split_rows(snap, _DANA_ID)["Rule"] == "No rule matches: all traffic to Cato"
    snap = _with_split([_split_rule(1, "Dana off", "OFF")])
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL and _fwd(snap, _DANA_ID)["not_collected"] == []


def test_split_tunnel_destinations_routes_cannot_express_are_route_notes():
    # The pre-2026 spelling, a range that is not collected, web-only coverage, LAN priority.
    rule = _split_rule(
        1,
        "Dana direct",
        "INCLUDE",
        destination={
            "globalIpRange": [{"id": "gr-9", "name": "Retired"}],
            "application": [{"id": "a", "name": "Zoom"}],
        },
        coverage="WEB_ONLY",
        routingPriority="LAN",
        dnsExclusion={"domain": ["corp.example.com"]},
    )
    snap = _with_split([rule])
    dana = _fwd(snap, _DANA_ID)
    assert _routes(dana)[1:] == [
        (
            "0.0.0.0/0",
            "default",
            "Local network (direct)",
            None,
            "Split Tunnel rule Dana direct: everything else leaves the device directly",
        )
    ]
    assert dana["not_collected"] == [
        "Traffic to the device's local subnet stays on the LAN (the subnet is not collected)",
        "Route table (Split Tunnel selected destinations by domain, FQDN or application)",
        "Route table (Split Tunnel selected destinations: global IP range Retired)",
        "Route table (Split Tunnel web-only coverage: non-web traffic leaves the device directly)",
    ]
    rows = _split_rows(snap, _DANA_ID)
    assert rows["Selected destinations"] == "global IP range Retired (not resolved), application Zoom"
    assert (rows["Coverage"], rows["Routing priority"], rows["DNS exclusions"]) == (
        "Web traffic only",
        "LAN",
        "corp.example.com",
    )

    # A user-defined file, and EXCLUDE, the old spelling of "all to Cato except".
    snap = _with_split([_split_rule(1, "Dana file", "USER_DEFINED")])
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL
    assert _fwd(snap, _DANA_ID)["not_collected"] == ["Route table (Split Tunnel user-defined routing file)"]
    exclude = _split_rule(1, "Dana lab", "EXCLUDE", destination={"globalIpRange": [{"name": "Scanners"}]})
    assert [r[:3] for r in _routes(_fwd(_with_split([exclude]), _DANA_ID))] == [
        _CONNECTED[:3],
        ("10.50.10.200/30", "static", "Local network (direct)"),
        ("0.0.0.0/0", "default", ""),
    ]


def test_the_split_tunnel_query_asks_only_for_the_destination_fields_the_schema_is_known_to_have():
    from netcontrol.integrations.cato.collector import SPLIT_TUNNEL_QUERY, SPLIT_TUNNEL_QUERY_BASIC

    assert "destination { application { id name } globalIpRange { id name } domain fqdn }" in SPLIT_TUNNEL_QUERY
    assert "destination { globalIpRange { id name } }" in SPLIT_TUNNEL_QUERY_BASIC


def test_split_tunnel_destination_reads_only_the_fields_the_schema_has():
    # Cato's SplitTunnelDestination has no ip, subnet or ipRange: such a key is not read.
    lab = {"id": "gr-1", "name": "Lab-Pool"}
    destination = {"globalIpRange": [lab], "ip": ["192.0.2.7"], "subnet": ["198.51.100.0/24"]}
    snap = _with_split([_split_rule(1, "Dana lab", "ROUTE_ALL_TO_CATO_EXCEPT", destination=destination)])
    [listed] = _fwd(snap, CLOUD_NODE_ID)["split_tunnel"]
    assert (listed["cidrs"], listed["unresolved"]) == (["10.77.128.0/22"], [])
    assert _split_rows(snap, _DANA_ID)["Exceptions"] == "Lab-Pool (10.77.128.0/22)"


# ── Client connection reports ────────────────────────────────────────────────

_REPORTED_AT = "2026-10-01 12:40:05 UTC"
_LAB = {"application": [], "globalIpRange": [{"id": "gr-1", "name": "Lab-Pool"}], "domain": [], "fqdn": []}


def _away(index: int = 1, name: str = "Dana away", action: str = "ROUTE_ALL_TO_CATO_EXCEPT", **fields) -> dict:
    """A rule for Dana that only applies off (or on) a managed network."""
    network = fields.pop("network", "ANY_MANAGED_NETWORK")
    return _split_rule(index, name, action, sourceNetwork={"sourceNetworkType": network}, destination=_LAB, **fields)


def test_a_users_client_report_is_a_section_of_its_node(snapshot):
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    assert _section(nodes[_DANA_ID], "Client report")["rows"] == [
        ["Reported", _REPORTED_AT],
        ["Device", "LT-DANA"],
        ["OS", "OS_WINDOWS"],
        ["Split Tunnel", "Admin Defined"],
        ["Office Mode", "Disabled"],
        ["Managed Networks (Trusted Networks)", "Enabled"],
        ["Public IP", "198.51.100.201"],
        ["PoP", "New York"],
    ]
    titles = [s["title"] for s in nodes[_DANA_ID]["sections"]]
    assert titles.index("Client report") == titles.index("Device") + 1
    # Sam's only report is from another device: shown, and said not to be used.
    sam = dict(_section(nodes[_SAM_ID], "Client report")["rows"])
    assert sam["Device"] == "LT-SAM-OLD"
    assert (
        sam["Note"] == "From another device than the one connected now (LT-SAM): not used for the Split Tunnel decision"
    )

    rules = build_sample_raw()["split_tunnel"]["rules"]
    lee = next(n for n in _with_split(rules)["nodes"] if n["id"] == _LEE_ID)
    assert _section(lee, "Client report")["rows"] == [["Reports", "Not collected"]]
    lee = next(n for n in _with_split(rules, reports=[])["nodes"] if n["id"] == _LEE_ID)
    assert _section(lee, "Client report")["rows"] == [
        ["Reports", "No Client Connectivity Policy event in the last 7 days"]
    ]


def test_admin_defined_with_one_rule_that_may_apply_decides_it():
    snap = _with_split([_away()], reports=[_report("Admin Defined")])
    dana = _fwd(snap, _DANA_ID)
    assert _routes(dana) == [
        _CONNECTED,
        ("10.77.128.0/22", "static", "Local network (direct)", None, "Split Tunnel rule Dana away: exception"),
        _FULL_TUNNEL[1],
    ]
    assert dana["not_collected"] == []
    rows = _split_rows(snap, _DANA_ID)
    assert rows["Rule"] == (
        f'1 Dana away (decided by the Client\'s report of Split Tunnel "Admin Defined" on LT-DANA at {_REPORTED_AT})'
    )
    assert rows["Exceptions"] == "Lab-Pool (10.77.128.0/22)"
    # The sample: Dana's report decides rule 4, the one Admin Defined rule that may apply to her.
    assert _split_rows(build_snapshot(build_sample_raw()), _DANA_ID)["Rule"].startswith(
        "4 Contractors away from the office (decided by the Client's report"
    )


def test_disabled_is_all_traffic_to_cato():
    snap = _with_split([_away()], reports=[_report("Disabled")])
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL and _fwd(snap, _DANA_ID)["not_collected"] == []
    assert _split_rows(snap, _DANA_ID) == {
        "Rule": f'All traffic to Cato: the Client reported Split Tunnel "Disabled" on LT-DANA at {_REPORTED_AT} '
        "(rule 1 Dana away would otherwise be undetermined: whether the device is on a managed network is not "
        "known (not reported by Cato's API))"
    }


def test_a_report_that_fits_several_rules_leaves_the_choice_undetermined():
    rules = [_away(), _away(2, "Dana off", "OFF"), _away(3, "Dana only", "ROUTE_ONLY_SELECTED", network="ANY")]
    snap = _with_split(rules, reports=[_report("Admin Defined")])
    why = f'the Client reported Split Tunnel "Admin Defined" at {_REPORTED_AT}, and rules 1 Dana away, 3 Dana only could be the one applied'
    assert _routes(_fwd(snap, _DANA_ID)) == _FULL_TUNNEL
    assert _fwd(snap, _DANA_ID)["not_collected"] == [f"Route table (Split Tunnel rule Dana away may apply: {why})"]
    assert _split_rows(snap, _DANA_ID) == {"Rule": f"Undetermined: rule 1 Dana away may apply ({why})"}
    # User Defined: no rule that may apply has that mode.
    snap = _with_split(rules, reports=[_report("User Defined")])
    assert _split_rows(snap, _DANA_ID)["Rule"].endswith("and no rule that may apply has that mode)")
    # A value Plexus does not know is never guessed.
    snap = _with_split(rules, reports=[_report("Sometimes")])
    assert _split_rows(snap, _DANA_ID) == {
        "Rule": 'Undetermined: rule 1 Dana away may apply (the Client reported Split Tunnel "Sometimes", '
        "which Plexus does not know)"
    }


def test_a_report_from_another_device_is_shown_but_not_used():
    snap = _with_split([_away()], reports=[_report("Disabled", device="OLD-PC")])
    assert _fwd(snap, _DANA_ID)["not_collected"] == [
        "Route table (Split Tunnel rule Dana away may apply: whether the device is on a managed network is not "
        "known (not reported by Cato's API; the Client's last report is not found for this device))"
    ]
    dana = next(n for n in snap["nodes"] if n["id"] == _DANA_ID)
    assert dict(_section(dana, "Client report")["rows"])["Device"] == "OLD-PC"


def test_a_report_never_overrides_a_rule_decided_from_the_configuration():
    rules = build_sample_raw()["split_tunnel"]["rules"]
    lee = _fwd(_with_split(rules, reports=[_report("Disabled", device="LT-LEE", user="9004")]), _LEE_ID)
    assert _routes(lee)[1][4] == "Split Tunnel rule Lee corporate only: routed to Cato"
    assert lee["not_collected"] == [
        f'The Client reported Split Tunnel "Disabled" at {_REPORTED_AT}, which does not agree with rule 2 Lee '
        "corporate only"
    ]
    # One that agrees adds nothing.
    lee = _fwd(_with_split(rules, reports=[_report("Admin Defined", device="LT-LEE", user="9004")]), _LEE_ID)
    assert lee["not_collected"] == []


def test_the_cloud_lists_the_split_tunnel_policy(snapshot):
    cloud = next(n for n in snapshot["nodes"] if n["id"] == CLOUD_NODE_ID)
    assert dict(_section(cloud, "Cato Cloud")["rows"])["Split Tunnel policy"] == "Enabled, 4 rules"
    table = _section(cloud, "Split Tunnel policy")
    assert table["columns"] == [
        "#",
        "Rule",
        "Enabled",
        "Users",
        "Platforms",
        "Countries",
        "Source network",
        "Mode",
        "Destinations",
        "Coverage",
        "Routing priority",
    ]
    assert [r[:4] for r in table["rows"]] == [
        ["1", "Sam direct to the lab", "Yes", "Sam Okafor"],
        ["2", "Lee corporate only", "Yes", "Lee Park"],
        ["3", "Contractors on Linux", "Yes", "group Contractors"],
        ["4", "Contractors away from the office", "Yes", "group Contractors"],
    ]
    assert table["rows"][3][6] == "Any unmanaged network"
    assert table["rows"][2][4:] == [
        "LINUX",
        "Any",
        "Any",
        "Route all traffic to Cato except the exceptions",
        "FQDN repo.example.com",
        "All traffic",
        "Tunnel",
    ]


# ── Every other policy and the objects rules name ────────────────────────────

_LISTED = POLICIES[3:]
_POLICIES_ONLY = {
    "include_users": False,
    "include_ranges": False,
    "include_firewall": False,
    "include_site_config": False,
    "include_link_metrics": False,
}


def _policies_handler(sample: dict, seen: list[str], answers: dict):
    """The site list, then ``answers[operation](body)``; anything else is
    refused, as by a key without the permission."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        name = body["operationName"]
        seen.append(name)
        if name == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if name in answers:
            return answers[name](body)
        return httpx.Response(200, json={"errors": [{"message": "Permission denied"}]})

    return handler


def test_the_policy_table_lists_every_policy_of_catos_schema_once():
    assert len(POLICIES) == 18 and len({p.key for p in POLICIES}) == len({p.field for p in POLICIES}) == 18
    assert {p.field for p in POLICIES} == {
        "antiMalwareFileHash", "applicationControl", "appTenantRestriction", "clientConnectivity",
        "dynamicIpAllocation", "internetFirewall", "privateAccess", "remotePortFwd", "sdpStaticIpAllocation",
        "siteWebProxy", "socketBypass", "socketLan", "splitTunnel", "terminalServer", "tlsInspect",
        "wanFirewall", "wanNetwork", "ztnaAlwaysOn",
    }  # fmt: skip
    # The options of the three path tracing evaluates are the ones stored entries already have.
    assert [(p.key, p.option) for p in POLICIES[:3]] == [
        ("wan_firewall", "include_firewall"),
        ("internet_firewall", "include_firewall"),
        ("split_tunnel", "include_users"),
    ]
    assert all(p.option == "include_policies" for p in _LISTED)
    for spec in POLICIES:
        # snake_case of the field; every query reads the published policy and no secret.
        assert spec.key == "".join("_" + c.lower() if c.isupper() else c for c in spec.field)
        for query in (spec.full, spec.basic):
            assert "policy(accountId: $accountId)" in query and f"{spec.field} {{" in query and "@" not in query
            assert "Keytab" not in query and "password" not in query.lower()
        if spec in _LISTED:
            assert "rule { id name index enabled }" in " ".join(spec.basic.split())


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", _LISTED, ids=[p.key for p in _LISTED])
async def test_collect_account_reads_every_other_policy_in_full(spec):
    sample = build_sample_raw()
    seen: list[str] = []
    operation = "plexus" + spec.field[0].upper() + spec.field[1:]

    def full(body: dict) -> httpx.Response:
        assert body["query"] == spec.full and body["variables"] == {"accountId": "42"}
        return _policy_response(spec.field, sample[spec.key])

    async with _client(_policies_handler(sample, seen, {operation: full})) as client:
        raw = await collect_account(client, "42", _POLICIES_ONLY)

    assert raw[spec.key] == sample[spec.key]
    assert operation in seen and f"{operation}Basic" not in seen
    assert f"policy.{spec.field}" not in [e["path"] for e in raw["errors"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", _LISTED, ids=[p.key for p in _LISTED])
async def test_collect_account_falls_back_to_the_reduced_query_of_every_other_policy(spec):
    sample = build_sample_raw()
    seen: list[str] = []
    operation = "plexus" + spec.field[0].upper() + spec.field[1:]
    reduced = {"enabled": True, "rules": [{"id": "r", "name": "Kept", "index": 1, "enabled": True}]}

    def basic(body: dict) -> httpx.Response:
        assert body["query"] == spec.basic
        return _policy_response(spec.field, reduced)

    answers = {operation: lambda _b: _refused("section"), f"{operation}Basic": basic}
    async with _client(_policies_handler(sample, seen, answers)) as client:
        raw = await collect_account(client, "42", _POLICIES_ONLY)

    assert raw[spec.key] == {**reduced, "reduced": True}
    paths = [e["path"] for e in raw["errors"]]
    assert f"policy.{spec.field} (full detail)" in paths and f"policy.{spec.field}" not in paths
    # Listed with what was read, and said to be reduced.
    cloud = next(n for n in build_snapshot(raw)["nodes"] if n["id"] == CLOUD_NODE_ID)
    table = _section(cloud, f"{spec.label} policy (reduced)")
    assert [r[:3] for r in table["rows"]] == [["1", "Kept", "Yes"]]
    assert spec.label in dict(_section(cloud, "Cato Cloud")["rows"])["Policies read with the reduced query"]


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", _LISTED, ids=[p.key for p in _LISTED])
async def test_a_policy_cato_refuses_is_not_collected_and_the_rest_still_load(spec):
    sample = build_sample_raw()
    seen: list[str] = []
    answers = {
        "plexus" + other.field[0].upper() + other.field[1:]: (
            lambda _b, other=other: _policy_response(other.field, sample[other.key])
        )
        for other in _LISTED
        if other is not spec
    }
    async with _client(_policies_handler(sample, seen, answers)) as client:
        raw = await collect_account(client, "42", _POLICIES_ONLY)

    assert raw[spec.key] is None
    assert all(raw[other.key] == sample[other.key] for other in _LISTED if other is not spec)
    paths = [e["path"] for e in raw["errors"] if e["path"].split(" ")[0] == f"policy.{spec.field}"]
    assert paths == [f"policy.{spec.field} (full detail)", f"policy.{spec.field}"]
    cloud = next(n for n in build_snapshot(raw)["nodes"] if n["id"] == CLOUD_NODE_ID)
    rows = dict(_section(cloud, "Cato Cloud")["rows"])
    assert rows["Policies not collected"] == spec.label
    assert rows["Policies not asked for"] == "WAN firewall, Internet firewall, Split Tunnel"
    assert not any(s["title"].startswith(f"{spec.label} policy") for s in cloud["sections"])


@pytest.mark.asyncio
async def test_include_policies_off_sends_none_of_the_other_queries():
    sample = build_sample_raw()
    seen: list[str] = []
    async with _client(_policies_handler(sample, seen, {})) as client:
        raw = await collect_account(client, "42", {**_POLICIES_ONLY, "include_policies": False})
    assert seen == ["plexusSites"] and raw["errors"] == []
    objects = ["groups", "user_groups", "containers", "custom_applications", "allocated_ips"]
    for key in [p.key for p in POLICIES] + objects:
        assert raw[key] is None, key
    assert raw["wan_firewall_policies"] is raw["socket_lan_policies"] is None
    assert raw["site_config"] is None
    # The stored options of an entry made before the option existed read it as on.
    assert sanitize_options({"include_firewall": True})["include_policies"] is True
    assert sanitize_options({"include_policies": 0})["include_policies"] is False
    assert sanitize_options({})["include_site_config"] is True


@pytest.mark.asyncio
async def test_site_configuration_is_read_with_the_sites_and_counted_in_the_progress():
    """The site and network configuration (``site_config``) is read right
    after the site list, for the sites the build keeps, and its queries are
    part of the progress total."""
    sample = build_sample_raw()
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _operation(request)
        seen.append(body["operationName"])
        if body["operationName"] == "plexusSites":
            return httpx.Response(200, json={"data": {"accountSnapshot": {"id": "42", "sites": sample["sites"]}}})
        if body["operationName"] == "plexusAccountInfo":
            return httpx.Response(200, json={"data": {"accountManagement": {"account": {"id": "42", "name": "Acme"}}}})
        # Every other configuration query is refused: best-effort, like the rest.
        return httpx.Response(200, json={"errors": [{"message": "no permission"}]})

    progress: list[dict] = []
    options = {**_POLICIES_ONLY, "include_policies": False, "include_site_config": True, "site_name_contains": "hq"}
    async with _client(handler) as client:
        raw = await collect_account(client, "42", options, progress.append)

    assert seen[0] == "plexusSites" and "plexusAccountInfo" in seen and "plexusSiteNetworkRanges" in seen
    assert [s["info"]["name"] for s in raw["sites"]] == ["HQ-DataCenter"]
    assert raw["site_config"]["account"] == {"id": "42", "name": "Acme"}
    assert list(raw["site_config"]["sites"]) == ["1001"] and raw["site_config"]["sites"]["1001"]["ranges"] is None
    assert any(e["path"] == "site.networkRangeList" and e["scope"] == "site HQ-DataCenter" for e in raw["errors"])
    assert progress[-1]["phase"] == "collected" and progress[-1]["calls_done"] == progress[-1]["calls_total"]


def test_site_configuration_sections_are_on_the_sockets_and_the_cloud(snapshot):
    """The demo account's configuration shows on its Sockets (the site's
    settings, ranges with DHCP, hosts) and on the Cato Cloud (DHCP, DNS)."""
    by_id = {n["id"]: n for n in snapshot["nodes"]}
    hq_titles = [s["title"] for s in by_id["d:5001"]["sections"]]
    assert "Site settings" in hq_titles and "Network range settings" in hq_titles and "Known hosts" in hq_titles
    # The HA pair: each Socket shows its own configuration only.
    socket = next(s for s in by_id["d:5001"]["sections"] if s["title"] == "Socket configuration")
    assert ["Serial", "X1700-0001-AAAA"] in socket["rows"]
    socket = next(s for s in by_id["d:5002"]["sections"] if s["title"] == "Socket configuration")
    assert ["Serial", "X1700-0002-BBBB"] in socket["rows"]
    # An IPsec site has no Socket, but its ranges and settings still show.
    assert "Network range settings" in [s["title"] for s in by_id["s:1004"]["sections"]]
    cloud_titles = [s["title"] for s in by_id[CLOUD_NODE_ID]["sections"]]
    assert "DHCP settings" in cloud_titles and "DNS forwarding rules" in cloud_titles and "Account" in cloud_titles
    # Not collected: no section, and the map still builds.
    raw = build_sample_raw()
    raw["site_config"] = None
    bare = {n["id"]: n for n in build_snapshot(raw)["nodes"]}
    assert "Site settings" not in [s["title"] for s in bare["d:5001"]["sections"]]


@pytest.mark.asyncio
async def test_collect_account_reads_the_policies_sub_policies_and_objects(monkeypatch):
    import netcontrol.integrations.cato.collector as collector_module

    sample = build_sample_raw()
    seen: list[str] = []
    answers = {
        "plexus" + p.field[0].upper() + p.field[1:]: (lambda _b, p=p: _policy_response(p.field, sample[p.key]))
        for p in POLICIES
    }

    def policy_list(body: dict) -> httpx.Response:
        # Only the Socket LAN firewall: the WAN and Internet ones come with the firewall option.
        assert "$input: SocketLanPolicyListInput!" in body["query"]
        assert body["variables"]["input"] == {"paging": {"limit": 100, "from": 0}}
        items = sample["socket_lan_policies"]
        payload = {"policyList": {"items": items, "paging": {"total": len(items)}}}
        return httpx.Response(200, json={"data": {"policy": {"socketLan": payload}}})

    def page(items: list[dict], body: dict) -> dict:
        paging = body["variables"]["input"]["paging"]
        return {"items": items[paging["from"] : paging["from"] + paging["limit"]], "paging": {"total": len(items)}}

    def users_groups(body: dict) -> httpx.Response:
        listed = [{k: v for k, v in g.items() if k != "members"} for g in sample["user_groups"][:2]]
        return httpx.Response(200, json={"data": {"user": {"usersGroupList": page(listed, body)}}})

    def users_group_members(body: dict) -> httpx.Response:
        group = next(g for g in sample["user_groups"] if g["id"] == body["variables"]["group"]["group"]["input"])
        payload = {"usersGroup": {"members": page(group["members"], body)}}
        return httpx.Response(200, json={"data": {"user": payload}})

    def containers(body: dict) -> httpx.Response:
        assert body["variables"]["input"] == {"refs": [], "types": []}
        listed = [{k: v for k, v in c.items() if k != "members"} for c in sample["containers"]]
        return httpx.Response(200, json={"data": {"container": {"list": {"containers": listed}}}})

    def custom_apps(body: dict) -> httpx.Response:
        payload = {"customApplicationList": page(sample["custom_applications"], body)}
        return httpx.Response(200, json={"data": {"customAppData": payload}})

    def allocated_ips(body: dict) -> httpx.Response:
        assert body["variables"] == {"accountId": "42"} and "allocatedIpList(input: {})" in body["query"]
        payload = {"allocatedIpList": {"allocatedIp": sample["allocated_ips"], "paging": {"total": 2}}}
        return httpx.Response(200, json={"data": {"popLocations": payload}})

    def app_catalog(body: dict) -> httpx.Response:
        listed = page(sample["app_catalog"], body)
        payload = {"catalogApplicationList": {"application": listed["items"], "pageInfo": listed["paging"]}}
        return httpx.Response(200, json={"data": {"catalogs": payload}})

    answers |= {
        "plexusAllocatedIps": allocated_ips,
        "plexusAppCatalog": app_catalog,
        "plexusSocketLanPolicies": policy_list,
        "plexusGroups": lambda _b: httpx.Response(200, json={"errors": [{"message": "Permission denied"}]}),
        "plexusUsersGroups": users_groups,
        "plexusUsersGroupMembers": users_group_members,
        "plexusContainers": containers,
        "plexusCustomApplications": custom_apps,
        "plexusGlobalIpRanges": lambda _b: httpx.Response(
            200, json={"data": {"object": {"globalIpRangeList": {"items": sample["global_ip_ranges"]}}}}
        ),
    }
    monkeypatch.setattr(collector_module, "_USERS_GROUP_PAGE", 1)
    progress: list[dict] = []
    async with _client(_policies_handler(sample, seen, answers)) as client:
        raw = await collect_account(client, "42", {**_POLICIES_ONLY}, progress.append)

    assert seen[0] == "plexusSites" and len([n for n in seen if n.endswith("Basic")]) == 0
    assert all(raw[p.key] == sample[p.key] for p in _LISTED)
    assert raw["socket_lan_policies"] == sample["socket_lan_policies"]
    assert raw["wan_firewall_policies"] is None and raw["wan_firewall"] is None
    # Refused: not collected, and said so.
    assert raw["groups"] is None and [e["path"] for e in raw["errors"]] == ["groups.groupList"]
    # One page per users group and per member, at a page size of one.
    assert seen.count("plexusUsersGroups") == 2 and seen.count("plexusUsersGroupMembers") == 1 + 2
    assert raw["user_groups"] == sample["user_groups"][:2]
    # Contents of a container are a file download: not read.
    assert raw["containers"] == sample["containers"] and all(c["members"] is None for c in raw["containers"])
    assert raw["custom_applications"] == sample["custom_applications"]
    # The allocated IPs network rules NAT to.
    assert raw["allocated_ips"] == sample["allocated_ips"]
    # Cato's application catalog, for traces asked about an application.
    assert raw["app_catalog"] == sample["app_catalog"]
    assert progress[-1]["calls_done"] == progress[-1]["calls_total"] == 1 + 15 + 1 + 1 + 6


@pytest.mark.asyncio
async def test_group_members_are_paged_and_capped(monkeypatch):
    import netcontrol.integrations.cato.collector as collector_module

    monkeypatch.setattr(collector_module, "_GROUP_PAGE", 2)
    monkeypatch.setattr(collector_module, "_MAX_GROUP_MEMBERS", 3)
    monkeypatch.setattr(collector_module, "_MAX_GROUPS_WITH_MEMBERS", 2)

    def member(n: int) -> dict:
        return {"id": f"s{n}", "name": f"Site {n}", "type": "SITE"}

    groups = {
        "a": [member(1), member(2), member(3)],  # two pages
        "b": [member(n) for n in range(5)],  # more members than the cap: not asked
        "c": [member(9)],
        "d": [member(8)],  # past the groups cap: not asked
    }
    listed = [{"id": k, "name": k.upper(), "membersCount": len(v)} for k, v in groups.items()]
    asked: list[tuple[str, int]] = []

    def respond(body: dict) -> httpx.Response:
        paging = body["variables"]["input"]["paging"]
        if body["operationName"] == "plexusGroups":
            payload = {"items": listed[paging["from"] : paging["from"] + paging["limit"]], "paging": {"total": 4}}
            return httpx.Response(200, json={"data": {"groups": {"groupList": payload}}})
        group = body["variables"]["group"]
        assert group["by"] == "ID"
        asked.append((group["input"], paging["from"]))
        items = groups[group["input"]][paging["from"] : paging["from"] + paging["limit"]]
        payload = {"id": group["input"], "members": {"items": items, "paging": {"total": len(groups[group["input"]])}}}
        return httpx.Response(200, json={"data": {"groups": {"group": payload}}})

    seen: list[str] = []
    answers = {"plexusGroups": respond, "plexusGroupMembers": respond}
    async with _client(_policies_handler(build_sample_raw(), seen, answers)) as client:
        raw = await collect_account(client, "42", _POLICIES_ONLY)

    assert seen.count("plexusGroups") == 2
    assert asked == [("a", 0), ("a", 2), ("c", 0)]
    members = {g["id"]: g["members"] for g in raw["groups"]}
    assert members == {"a": groups["a"], "b": None, "c": groups["c"], "d": None}
    caps = [e["message"] for e in raw["errors"] if e["path"] == "groups.group.members"]
    assert caps == [
        "1 groups have more than 3 members: their members were not read",
        "the members of 1 groups were not read: Plexus reads the members of 2 groups at most, "
        "the groups rules name first",
    ]


@pytest.mark.asyncio
async def test_the_groups_a_rule_names_are_read_ahead_of_the_others(monkeypatch):
    """A rule whose group was not read cannot be decided for a user: the cap
    leaves out the groups no rule names."""
    monkeypatch.setattr("netcontrol.integrations.cato.collector._MAX_GROUPS_WITH_MEMBERS", 2)
    sample = build_sample_raw()
    listed = [{"id": f"ug-{n}", "name": f"Group {n}", "membersCount": 1} for n in range(1, 6)]
    asked: list[str] = []

    def members(body: dict) -> httpx.Response:
        group = body["variables"]["group"]["group"]["input"]
        asked.append(group)
        items = [{"id": f"u-{group}", "displayName": group, "email": "", "userId": f"u-{group}"}]
        payload = {"id": group, "members": {"items": items, "paging": {"total": 1}}}
        return httpx.Response(200, json={"data": {"user": {"usersGroup": payload}}})

    # A firewall rule names one group, an exception of another rule the second.
    sample["internet_firewall"]["rules"] = [
        _rule_raw(source={"usersGroup": [{"id": "ug-5", "name": "Group 5"}]}),
        _rule_raw(index=2, exceptions=[{"name": "Left out", "source": {"usersGroup": [{"id": "ug-3"}]}}]),
    ]
    answers = {
        "plexusInternetFirewall": lambda _b: _policy_response("internetFirewall", sample["internet_firewall"]),
        "plexusUsersGroups": lambda _b: httpx.Response(
            200, json={"data": {"user": {"usersGroupList": {"items": listed, "paging": {"total": 5}}}}}
        ),
        "plexusUsersGroupMembers": members,
    }
    async with _client(_policies_handler(sample, [], answers)) as client:
        raw = await collect_account(client, "42", {**_POLICIES_ONLY, "include_firewall": True})

    assert asked == ["ug-3", "ug-5"]
    # Listed as Cato lists them, the ones not read said so.
    assert [(g["id"], g["members"] is not None) for g in raw["user_groups"]] == [
        ("ug-1", False),
        ("ug-2", False),
        ("ug-3", True),
        ("ug-4", False),
        ("ug-5", True),
    ]


@pytest.mark.asyncio
async def test_a_users_group_member_refusal_stops_the_member_reads():
    sample = build_sample_raw()
    listed = [{k: v for k, v in g.items() if k != "members"} for g in sample["user_groups"][:2]]
    seen: list[str] = []
    answers = {
        "plexusUsersGroups": lambda _b: httpx.Response(
            200, json={"data": {"user": {"usersGroupList": {"items": listed, "paging": {"total": 2}}}}}
        ),
        "plexusUsersGroupMembers": lambda _b: _refused("usersGroup"),
    }
    async with _client(_policies_handler(sample, seen, answers)) as client:
        raw = await collect_account(client, "42", _POLICIES_ONLY)
    assert seen.count("plexusUsersGroupMembers") == 1
    assert [g["members"] for g in raw["user_groups"]] == [None, None]
    [error] = [e for e in raw["errors"] if e["path"] == "user.usersGroup.members"]
    assert error["message"].endswith("(members of 0 of 2 groups read)")


def test_the_cloud_lists_every_policy_of_the_sample(snapshot):
    cloud = next(n for n in snapshot["nodes"] if n["id"] == CLOUD_NODE_ID)
    titles = [s["title"] for s in cloud["sections"]]
    for spec in POLICIES:
        assert f"{spec.label} policy" in titles, spec.label
    rows = dict(_section(cloud, "Cato Cloud")["rows"])
    assert "Policies not collected" not in rows and "Policies read with the reduced query" not in rows
    # The policy-level settings and the sub-policies.
    assert dict(_section(cloud, "TLS inspection settings")["rows"]) == {
        "Default rule action": "INSPECT",
        "Default rule untrusted certificate action": "PROMPT",
    }
    assert [r[:3] for r in _section(cloud, "WAN firewall sub-policies")["rows"]] == [
        ["Main", "MAIN", "Yes"],
        ["Lab", "SUB_POLICY", "No"],
    ]
    wan_network = _section(cloud, "WAN network policy")
    assert wan_network["columns"][3:] == [
        "Type",
        "Source",
        "Destination",
        "Application",
        "Bandwidth priority",
        "Route",
        "Transport",
        "Optimizations",
        "Exceptions",
    ]
    assert wan_network["rows"][0][7:10] == [
        "P10",
        "OPTIMIZED",
        "primary WAN (interfaces AUTOMATIC/AUTOMATIC), secondary AUTOMATIC (interfaces AUTOMATIC/AUTOMATIC)",
    ]
    allocation = _section(cloud, "Dynamic IP allocation policy")
    assert (
        allocation["rows"][0][3] == "group Engineering"
        and allocation["rows"][0][-1] == "SDP-Engineering (10.89.0.0/24)"
    )
    forwarding = _section(cloud, "Remote port forwarding policy")["rows"][0]
    assert forwarding[3:8] == ["203.0.113.200", "8443", "10.60.20.40", "443", "No"]
    # The firewalls are listed too: a disabled one says so.
    raw = build_sample_raw()
    raw["wan_firewall"]["enabled"] = False
    cloud = next(n for n in build_snapshot(raw)["nodes"] if n["id"] == CLOUD_NODE_ID)
    assert any(s["title"] == "WAN firewall policy (disabled)" for s in cloud["sections"])


def test_a_long_list_in_a_cell_is_cut_and_counted():
    raw = build_sample_raw()
    users = [{"id": str(n), "name": f"User {n:02}"} for n in range(25)]
    raw["sdp_static_ip_allocation"]["rules"][0]["source"] = {"user": users}
    cloud = next(n for n in build_snapshot(raw)["nodes"] if n["id"] == CLOUD_NODE_ID)
    cell = _section(cloud, "SDP static IP allocation policy")["rows"][0][3]
    assert cell.split(", ")[-1] == "… +5" and cell.count("User") == 20


def test_site_scoped_policies_are_listed_on_the_sockets_of_their_sites(snapshot):
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    madison = _section(nodes["d:5003"], "Socket LAN policy: rules for this site")
    assert [r[:4] for r in madison["rows"]] == [
        ["1", "Madison LAN to LAN", "Yes", "This site"],
        ["2", "Every site routes guest traffic", "Yes", "All sites"],
    ]
    # By group membership (the group's members were read).
    bypass = _section(nodes["d:5003"], "Socket bypass policy: rules for this site")
    assert [r[:4] for r in bypass["rows"]] == [["1", "Backup to the local NAS", "Yes", "Group Branch sites"]]
    titles = [s["title"] for s in nodes["d:5001"]["sections"]]
    assert "Socket bypass policy: rules for this site" not in titles
    assert "Site web proxy policy: rules for this site" in titles
    # Both Sockets of an HA pair; never the IPsec site.
    assert "Site web proxy policy: rules for this site" in [s["title"] for s in nodes["d:5002"]["sections"]]
    assert not any("rules for this site" in s["title"] for s in nodes["s:1004"]["sections"])

    # A group whose members were not read may apply.
    raw = build_sample_raw()
    raw["groups"][0]["members"] = None
    node = next(n for n in build_snapshot(raw)["nodes"] if n["id"] == "d:5001")
    rows = _section(node, "Socket bypass policy: rules for this site")["rows"]
    assert rows[0][3] == "Group Branch sites: may apply (its members were not read)"


def test_client_policies_are_listed_on_the_users_they_name(snapshot):
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    sam = _section(nodes[_SAM_ID], "Client policies")
    assert [r[:5] for r in sam["rows"]] == [
        ["Client connectivity", "1", "Engineering on managed devices", "Yes", "Group Engineering"],
        ["Client connectivity", "2", "Block everyone else from abroad", "Yes", "All users"],
        ["Dynamic IP allocation", "1", "Engineering pool", "Yes", "Group Engineering"],
        ["ZTNA always-on", "1", "Always on for staff", "Yes", "Group All Staff: may apply (its members were not read)"],
        [
            "Private access",
            "1",
            "Staff to the intranet",
            "Yes",
            "Group All Staff: may apply (its members were not read)",
        ],
    ]
    assert "Allocation ranges: SDP-Engineering (10.89.0.0/24)" in sam["rows"][2][5]
    lee = [r[:5] for r in _section(nodes[_LEE_ID], "Client policies")["rows"]]
    assert ["SDP static IP allocation", "1", "Lee fixed address", "Yes", "This user"] in lee
    dana = [r[0] for r in _section(nodes[_DANA_ID], "Client policies")["rows"]]
    assert dana == ["Client connectivity", "ZTNA always-on", "Private access"]
    # Listed only: the new policies add nothing to the users' forwarding data.
    assert _routes(_fwd(snapshot, _LEE_ID))[1][4] == "Split Tunnel rule Lee corporate only: routed to Cato"


def test_a_client_policy_that_names_a_system_group_is_listed_on_the_users_it_holds():
    raw = build_sample_raw()
    rules = raw["client_connectivity"]["rules"]
    for index, name in enumerate(("All Remote Users", "All SDP Users", "All Contractors"), 1):
        source = {"systemGroup": [{"id": f"1{index}S", "name": name}]}
        rules.append({"id": f"sg-{index}", "name": name, "index": 100 + index, "enabled": True, "source": source})
    rules[-1]["connectionsOriginList"] = ["REMOTE_CLIENT"]
    rules[-1]["connectionOrigin"] = ["ANY"]
    snapshot = build_snapshot(raw)
    nodes = {n["id"]: n for n in snapshot["nodes"]}

    def named(node_id: str) -> dict[str, str]:
        rows = _section(nodes[node_id], "Client policies")["rows"]
        return {r[2]: r[4] for r in rows if r[0] == "Client connectivity"}

    dana = named(_DANA_ID)
    assert dana["All Remote Users"] == "System group All Remote Users"
    assert dana["All SDP Users"] == "System group All SDP Users"
    assert dana["All Contractors"] == "System group All Contractors: may apply (its members are not collected)"
    # In the office: not one of the users who work remotely, and why another group may not count them.
    priya = named(f"{USER_NODE_PREFIX}9003")
    assert "All Remote Users" not in priya
    assert priya["All SDP Users"] == (
        "System group All SDP Users: may apply (whether that counts a user at a site is not known)"
    )

    # The origin list, not the field it replaces, is what the policy says.
    table = _section(nodes[CLOUD_NODE_ID], "Client connectivity policy")
    origin = table["columns"].index("Origin")
    assert next(r for r in table["rows"] if r[1] == "All Contractors")[origin] == "REMOTE_CLIENT"


def test_somebody_with_the_name_of_a_member_is_not_in_the_group():
    raw = _namesakes()
    other, lee = _DANA_ID, _LEE_ID
    # Engineering holds Sam and Lee, and not the other Lee Park.
    engineering = {"user": [], "usersGroup": [{"id": "ug-3", "name": "Engineering"}]}
    only_lee = {"user": [{"id": "9004", "name": "Lee Park"}], "usersGroup": []}
    for source in (engineering, only_lee):
        raw["split_tunnel"] = {"enabled": True, "rules": [_split_rule(1, "Some", "OFF", source=source)]}
        snap = build_snapshot(raw)
        assert _split_rows(snap, lee)["Rule"] == "1 Some"
        assert _split_rows(snap, other) == {"Rule": "No rule matches: all traffic to Cato"}
    nodes = {n["id"]: n for n in snap["nodes"]}

    def applied(node_id: str) -> dict[str, str]:
        return {r[2]: r[4] for r in _section(nodes[node_id], "Client policies")["rows"]}

    assert applied(lee)["Engineering pool"] == "Group Engineering" and applied(lee)["Lee fixed address"] == "This user"
    assert not {"Engineering pool", "Lee fixed address"} & set(applied(other))

    # As the destination of a rule: the addresses of the members, and of the user the rule names.
    def ends() -> list[tuple[list[str], list[str]]]:
        members = _rule_raw(index=1, name="Members", destination={"usersGroup": engineering["usersGroup"]})
        named = _rule_raw(index=2, name="Named", destination={"user": only_lee["user"]})
        return [(r["dst"], r["unresolved"]) for r in _one_policy([members, named], raw=raw)]

    assert ends() == [(["10.88.0.12/32", "10.88.0.14/32"], []), (["10.88.0.14/32"], [])]
    # With Lee not connected, the other one's address is not Lee's.
    next(u for u in raw["users"] if u["id"] == "9004")["connectivityStatus"] = "disconnected"
    assert ends() == [(["10.88.0.12/32"], []), (["any"], ["destination user Lee Park"])]


def test_a_member_the_user_list_does_not_hold_is_not_the_user_of_that_name():
    raw = build_sample_raw()
    member = {"id": "9044", "displayName": "Dana Reyes", "email": "dana.reyes2@example.com"}
    raw["user_groups"].append({"id": "ug-9", "name": "Auditors", "members": [member]})
    group = {"usersGroup": [{"id": "ug-9", "name": "Auditors"}]}
    rules = [_rule_raw(index=1, name="To", destination=group), _rule_raw(index=2, name="By", source=group)]
    # Dana Reyes, who is connected, has another id and e-mail address: nobody to reach in the group.
    [by] = _one_policy(rules, raw=raw)
    assert (by["name"], by["src"]) == ("By", [])
    assert by["src_names"][0]["keys"] == ["9044", "dana.reyes2@example.com"]
    # With no e-mail address to tell them apart, the name is what there is.
    member["email"] = ""
    [to, by] = _one_policy(rules, raw=raw)
    assert by["src_names"][0]["keys"] == ["9044", "dana reyes"] and to["dst"] == by["src"] == ["10.88.0.11/32"]


def _wan_rule(**fields) -> dict:
    return _rule_raw(**fields)


def test_groups_users_groups_and_containers_resolve_through_their_members():
    raw = build_sample_raw()
    raw["user_groups"].append({"id": "ug-9", "name": "Nobody online", "members": [{"id": "77", "displayName": "X"}]})
    raw["containers"][0]["members"] = ["192.0.2.0/25", "192.0.2.128-192.0.2.255"]
    rules = [
        _wan_rule(name="Branches", source={"group": [{"id": "g-10", "name": "Branch sites"}]}),
        _wan_rule(name="Engineering", source={"usersGroup": [{"name": "Engineering"}]}),
        _wan_rule(name="Printers", source={"group": [{"id": "g-11", "name": "Printers"}]}),
        _wan_rule(name="Staff", source={"usersGroup": [{"id": "ug-4", "name": "All Staff"}]}),
        _wan_rule(name="Offline", source={"usersGroup": [{"id": "ug-9", "name": "Nobody online"}]}),
        _wan_rule(
            name="Offline or Lee", source={"usersGroup": [{"id": "ug-9"}], "user": [{"id": "9004", "name": "Lee Park"}]}
        ),
    ]
    raw["wan_firewall"] = {
        "enabled": True,
        "rules": [{**r, "index": n} for n, r in enumerate(rules, 1)],
        "reduced": False,
    }
    raw["internet_firewall"] = {
        "enabled": True,
        "reduced": False,
        "rules": [
            _wan_rule(
                destination={"containers": {"ipAddressRangeContainer": [{"id": "c-1", "name": "Blocked ranges"}]}}
            ),
            _wan_rule(
                index=2, destination={"containers": {"fqdnContainer": [{"id": "c-2", "name": "Blocked domains"}]}}
            ),
        ],
    }
    snap = build_snapshot(raw)
    wan = {r["name"]: r for r in _rules(snap, "WAN firewall rules")}
    # A group of sites is every range of them.
    assert wan["Branches"]["src"] == ["10.60.20.0/24", "10.61.20.0/24"] and wan["Branches"]["unresolved"] == []
    # A users group is the VPN addresses of its connected members.
    assert wan["Engineering"]["src"] == ["10.88.0.12/32", "10.88.0.14/32"] and wan["Engineering"]["unresolved"] == []
    # A host member, or members not read: unresolved, as before.
    assert wan["Printers"]["src"] == ["any"] and wan["Printers"]["unresolved"] == ["group Printers"]
    assert wan["Staff"]["unresolved"] == ["users group All Staff"]
    # No member connected: no address, so the rule matches no flow by address (only a trace from a
    # member); with a user beside it, that user.
    assert wan["Offline"]["src"] == [] and wan["Offline"]["unresolved"] == []
    assert wan["Offline"]["src_names"][0]["keys"] == ["77", "x"]
    assert wan["Offline or Lee"]["src"] == ["10.88.0.14/32"]
    internet = _rules(snap, "Internet firewall rules")
    assert internet[0]["dst"] == ["192.0.2.0/25", "192.0.2.128/25"] and internet[0]["unresolved"] == []
    assert internet[1]["dst"] == ["any"] and internet[1]["unresolved"] == ["FQDN container Blocked domains"]

    # Users not read: a users group cannot be resolved from them.
    raw["errors"] = [{"scope": "account", "path": "accountSnapshot.users", "status": 403, "message": "denied"}]
    wan = {r["name"]: r for r in _rules(build_snapshot(raw), "WAN firewall rules")}
    assert wan["Engineering"]["unresolved"] == ["users group Engineering"] and "Offline" in wan


def test_a_split_tunnel_rule_naming_a_users_group_is_decided_by_membership():
    engineering = _split_rule(
        1, "Engineering direct", "ROUTE_ONLY_SELECTED", source={"user": [], "usersGroup": [{"id": "ug-3"}]}
    )
    snap = _with_split([engineering])
    # Sam is a member: the rule applies.
    assert _split_rows(snap, _SAM_ID)["Rule"] == "1 Engineering direct"
    # Dana is not: no rule matches, and nothing is left undetermined.
    assert _split_rows(snap, _DANA_ID) == {"Rule": "No rule matches: all traffic to Cato"}
    assert _fwd(snap, _DANA_ID)["not_collected"] == []
    # The Contractors group of the sample is decided too: Dana is a member, but runs Windows.
    contractors = _split_rule(1, "Contractors", "OFF", source={"user": [], "usersGroup": [{"name": "Contractors"}]})
    assert _split_rows(_with_split([contractors]), _DANA_ID)["Rule"] == "1 Contractors"
    assert _split_rows(_with_split([contractors]), _SAM_ID)["Rule"] == "No rule matches: all traffic to Cato"
    # Members not read in full: may apply, as before.
    staff = _split_rule(1, "Staff", "OFF", source={"user": [], "usersGroup": [{"id": "ug-4", "name": "All Staff"}]})
    assert _fwd(_with_split([staff]), _SAM_ID)["not_collected"] == [
        "Route table (Split Tunnel rule Staff may apply: the members of users group All Staff were not read)"
    ]
