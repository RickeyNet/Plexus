"""Offline APIC collection, using invented data and no network, SDK or database."""

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from netcontrol.integrations import http_common
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.cisco_aci import client as api
from netcontrol.integrations.cisco_aci.collector import check_access, collect_cisco_aci
from netcontrol.integrations.cisco_aci.normalize import build_snapshot
from netcontrol.integrations.cisco_aci.sample import (
    APIC_URL,
    CONTROLLER,
    LEAF,
    PAIR,
    PATH,
    POD,
    ROUTED,
    SPINE,
    build_sample_raw,
    sample_data,
)
from netcontrol.routes import net_guard


def error(code, text, status=200):
    return httpx.Response(status, json={"imdata": [{"error": {"attributes": {"code": code, "text": text}}}]})


def reply(name, rows, total):
    return httpx.Response(200, json={"totalCount": total, "imdata": [{name: {"attributes": r}} for r in rows]})


class Apic:
    def __init__(self):
        self.data = sample_data()
        self.username = "observer"
        self.password = "invented value"
        self.calls = []
        self.overrides = {}
        self.token = ""
        self.now = 0.0
        self.lease = AsyncMock()
        self.lease.held.return_value = True
        self.lease.cooldown_remaining.return_value = 0

    def client(self, **options):
        return api.CiscoAciClient(
            APIC_URL, "observer", "invented value", transport=httpx.MockTransport(self.handle), **options,
        )

    def pages(self, name):
        return [page for op, page, *_ in self.calls if op == name]

    def handle(self, request):
        assert str(request.url).startswith("https://192.0.2.1/api/")
        assert request.headers["host"] == request.extensions["sni_hostname"] == "apic.example.com"
        assert request.extensions["timeout"]["connect"] == 5
        assert request.extensions["timeout"]["read"] == 95
        path = request.url.path
        query = dict(request.url.params)
        root = ""
        page = 0
        if path == "/api/aaaLogin.json":
            name = "login"
            assert request.method == "POST" and not query and "cookie" not in request.headers
            assert json.loads(request.content) == {"aaaUser": {"attributes": {"name": self.username, "pwd": self.password}}}
        else:
            assert self.token and request.headers["cookie"] == f"APIC-cookie={self.token}"
            if path == "/api/aaaLogout.json":
                name = "logout"
                assert request.method == "POST" and not query
                assert json.loads(request.content) == {"aaaUser": {"attributes": {"name": self.username}}}
            elif path == "/api/aaaRefresh.json":
                name = "refresh"
                assert request.method == "GET" and not query and not request.content
            else:
                assert request.method == "GET" and not request.content
                if path.startswith("/api/mo/"):
                    root = path.removeprefix("/api/mo/").removesuffix(".json")
                    assert root in {POD, CONTROLLER, LEAF, SPINE}
                    assert query.pop("query-target") == "subtree"
                    name = query.pop("target-subtree-class")
                    assert name in {"l1PhysIf", "ethpmPhysIf", "tunnelIf", "bgpPeerEntry", "ospfAdjEp"}
                else:
                    name = path.removeprefix("/api/class/").removesuffix(".json")
                    assert path == f"/api/class/{name}.json"
                assert name in self.data
                page = int(query["page"])
                size = int(query["page-size"])
                assert query == {"page": str(page), "page-size": str(size), "order-by": f"{name}.dn|asc"}
        self.calls.append((name, page, root, self.now))
        if self.overrides.get(name):
            result = self.overrides[name].pop(0)
            if isinstance(result, BaseException):
                raise result
            if result is not None:
                return result
        if name in ("login", "refresh"):
            self.token = f"invented-session-{len(self.calls)}"
            attrs = {"token": self.token}
            if name == "login":
                attrs["refreshTimeoutSeconds"] = "600"
            return httpx.Response(200, headers={"Set-Cookie": f"APIC-cookie={self.token}; Secure; HttpOnly; Path=/"},
                                  json={"imdata": [{"aaaLogin": {"attributes": attrs}}]})
        if name == "logout":
            return httpx.Response(200)
        rows = sorted((r for r in self.data[name] if not root or r["dn"].startswith(root + "/")), key=lambda r: r["dn"])
        return reply(name, rows[page * size:(page + 1) * size], str(len(rows)))


@pytest.fixture
def apic(monkeypatch):
    fake = Apic()

    async def sleep(seconds):
        fake.now += seconds

    clock = SimpleNamespace(monotonic=lambda: fake.now)
    monkeypatch.setattr(http_common, "time", clock)
    monkeypatch.setattr(api, "time", clock)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(api, "_origin_lease", lambda origin: fake.lease)
    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [(None, None, None, "", ("192.0.2.1", 0))])
    return fake


async def test_read_only_fabric_scan(apic, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    send = api.send_request

    async def verified(*args, **kwargs):
        assert kwargs["verify"] is True
        return await send(*args, **kwargs)

    monkeypatch.setattr(api, "send_request", verified)
    apic.data["fabricNode"][0]["privateAttribute"] = "not-for-storage"
    raw = await collect_cisco_aci(apic.client(), page_size=2)
    assert raw["complete"] and set(raw["parts"]) == set(apic.data)
    assert apic.pages("fabricNode") == [0, 1]
    assert apic.calls[-1][0] == "logout"
    assert all(b[-1] - a[-1] >= 1 for a, b in zip(apic.calls, apic.calls[1:]))
    assert raw["stats"]["requests"] == len(apic.calls)
    snapshot = build_snapshot(raw)
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    assert [(nodes[dn]["role"], nodes[dn]["platform"]) for dn in (CONTROLLER, LEAF, SPINE)] == [
        ("controller", "aci-apic"), ("leaf", "aci-switch"), ("spine", "aci-switch"),
    ]
    assert nodes[LEAF]["version"] == "16.1(2a)" and nodes[LEAF]["status"] == "online"
    link, = snapshot["edges"]
    assert (link["a"], link["b"], link["a_port"], link["b_port"]) == (LEAF, SPINE, "eth1/49", "eth1/2")
    targets = {r["class"]: r for r in snapshot["external"] if "target" in r}
    assert targets["l3extRsNodeL3OutAtt"]["target"] == LEAF
    assert targets["l3extRsPathL3OutAtt"]["target"] == PATH
    assert targets["l3extRsPathL3OutAtt"]["parent"].endswith("/lifp-Uplink")
    assert targets["l2extRsPathL2OutAtt"]["target"] == PAIR
    for secret in ("not-for-storage", "invented value", "invented-session-"):
        assert secret not in json.dumps([raw, snapshot]) + caplog.text
    assert POD not in caplog.text


def _states(raw):
    return {e.entity_id: e.state for e in extract_entity_states("cisco_aci", 1, build_snapshot(raw))}


@pytest.mark.parametrize("membership,runtime,expected", [
    ("active", "in-service", "up"), ("inactive", "out-of-service", "down"),
    ("active", "downloading-firmware", "degraded"), ("discovering", "in-service", "degraded"),
    ("active", "out-of-service", "unknown"), ("inactive", "in-service", "unknown"),
    ("maintenance", "out-of-service", "unknown"), ("disabled", "out-of-service", "unknown"),
    ("decommissioned", "out-of-service", "unknown"), ("new-word", "in-service", "unknown"),
])
def test_aci_switch_membership_and_runtime(membership, runtime, expected):
    raw = build_sample_raw()
    for node in raw["fabricNode"][1:]:
        node["fabricSt"] = membership
    for system in raw["topSystem"][1:]:
        system["state"] = runtime
    states = _states(raw)
    assert states[LEAF] == states[SPINE] == expected
    assert states[CONTROLLER] == "up"


def test_aci_controller_requires_corroboration_and_active_admin():
    raw = build_sample_raw()
    view, = raw["infraWiNode"]
    view.update(apicMode="standby", health="data-layer-partially-diverged")
    assert _states(raw)[CONTROLLER] == "degraded"
    view["operSt"] = "unavailable"
    assert _states(raw)[CONTROLLER] == "unknown"
    other = POD + "/node-2"
    raw["fabricNode"].append({**raw["fabricNode"][0], "dn": other, "serial": "SAMPLE-C2", "id": "2"})
    report = {**view, "dn": other + "/av/node-1"}
    raw["infraWiNode"].append(report)
    assert _states(raw)[CONTROLLER] == "down"
    assert _states(raw)[other] == "unknown"
    report["operSt"] = "available"
    assert _states(raw)[CONTROLLER] == "unknown"
    report.update(operSt="unavailable", adminSt="out-of-service")
    assert _states(raw)[CONTROLLER] == "unknown"


@pytest.mark.parametrize("admin,oper,qualifier", [
    ("down", "down", "none"), ("up", "down", "admin-down"), ("up", "down", "administratively-down"),
    ("up", "down", "channel-admin-down"), ("up", "channel-admin-down", "none"),
])
def test_aci_link_uses_both_enabled_ends_and_direct_external_port(admin, oper, qualifier):
    raw = build_sample_raw()
    link, = raw["fabricLink"]
    key = link["dn"]
    states = _states(raw)
    assert states[key] == states[PATH] == "up"
    assert PAIR not in states and ROUTED not in states
    link["linkState"] = "invalid"
    assert _states(raw)[key] == "degraded"
    raw["ethpmPhysIf"][1]["operSt"] = "down"
    raw["ethpmPhysIf"][0]["operSt"] = "down"
    states = _states(raw)
    assert states[key] == states[PATH] == "down"
    raw["l1PhysIf"][2]["adminSt"] = "down"
    raw["l1PhysIf"][0]["adminSt"] = admin
    raw["ethpmPhysIf"][0].update(operSt=oper, operStQual=qualifier)
    raw["ospfAdjEp"][0]["operSt"] = "down"
    states = _states(raw)
    assert states[key] == states[PATH] == "unknown"
    assert states[raw["ospfAdjEp"][0]["dn"]] == "unknown"
    raw["l1PhysIf"] = None
    assert _states(raw)[key] == "unknown"


@pytest.mark.parametrize("family,down,partial,off", [
    ("tunnelIf", "down", "unsupported", "down"),
    ("bgpPeerEntry", "idle", "active", "shut"),
    ("ospfAdjEp", "down", "exchange", "two-way"),
])
def test_aci_connection_states(family, down, partial, off):
    raw = build_sample_raw()
    row, = raw[family]
    key = row["dn"]
    assert _states(raw)[key] == "up"
    row["operSt"] = down
    assert _states(raw)[key] == "down"
    row["operSt"] = partial
    assert _states(raw)[key] == ("unknown" if family == "tunnelIf" else "degraded")
    row["operSt"] = off
    if family == "tunnelIf":
        row["adminSt"] = "down"
    assert _states(raw)[key] == "unknown"
    raw["fabricNode"][1]["fabricSt"] = "maintenance"
    row.update(operSt=down, adminSt="up")
    assert _states(raw)[key] == "unknown"


async def test_relogin_replays_only_expired_page(apic):
    apic.overrides["fabricNode"] = [None, error("403", "Token was invalid (Old Token)", 403)]
    raw = await collect_cisco_aci(apic.client(), page_size=2)
    assert raw["complete"] and apic.pages("login") == [0, 0]
    assert apic.pages("fabricNode") == [0, 1, 1] and len(raw["fabricNode"]) == 3


async def test_refresh_rotates_cookie_and_repeated_expiry_stops(apic):
    def advance(name):
        if name == "Cisco ACI: fabricLink":
            apic.now += 400

    apic.overrides["fabricLink"] = [error("403", "Session expired") for _ in range(2)]
    raw = await collect_cisco_aci(apic.client(), advance)
    assert raw["stopped"] and raw["fabricNode"] and raw["fabricLink"] is None
    assert apic.pages("refresh") == [0] and apic.pages("login") == [0, 0]
    assert apic.pages("fabricLink") == [0, 0] and not apic.pages("l3extOut")


@pytest.mark.parametrize("code", [429, 503])
async def test_rate_limit_cools_origin_and_retries_same_page(apic, code):
    apic.overrides["fabricLink"] = [httpx.Response(code, headers={"Retry-After": "9"})]
    raw = await collect_cisco_aci(apic.client())
    first, second = [t for name, _, _, t in apic.calls if name == "fabricLink"]
    assert second - first >= 9 and raw["complete"] and raw["stats"]["rate_limited"] == 1
    assert apic.lease.extend_cooldown.await_args.args[0] >= 9


async def test_long_pause_defers_without_losing_inventory(apic):
    apic.overrides["fabricLink"] = [httpx.Response(429, headers={"Retry-After": "900"})]
    raw = await collect_cisco_aci(apic.client())
    assert raw["fabricNode"] and raw["stopped"] and raw["parts"]["fabricLink"]["reason"] == "rate_limit"
    assert apic.lease.extend_cooldown.await_args.args[0] >= 900
    assert apic.calls[-1][0] == "fabricLink"
    apic.lease.release.assert_awaited_once()


async def test_denial_empty_and_failed_reads_are_distinct(apic, caplog):
    apic.overrides["fabricPathEp"] = [error("403", "denied private detail")]
    apic.overrides["l3extSubnet"] = [error("404", "DN/Class Not Found", 404)]
    apic.overrides["l2extInstP"] = [httpx.Response(500, text="private detail")]
    apic.data["ospfAdjEp"] = []
    raw = await collect_cisco_aci(apic.client())
    assert not raw["complete"] and not raw["stopped"] and apic.pages("login") == [0]
    assert raw["fabricPathEp"] is None and raw["parts"]["fabricPathEp"]["reason"] == "restricted"
    assert raw["parts"]["l3extSubnet"]["reason"] == "unsupported_or_restricted"
    assert raw["parts"]["l2extInstP"]["reason"] == "http_error"
    assert raw["ospfAdjEp"] == [] and raw["parts"]["ospfAdjEp"]["reason"] == "empty"
    assert raw["fabricLink"] and raw["l3extOut"] and raw["l2extRsPathL2OutAtt"]
    paths = [r for r in build_snapshot(raw)["external"] if "RsPath" in r["class"]]
    assert len(paths) == 2 and all(r["unresolved"] == "target_not_visible" for r in paths)
    assert "private detail" not in json.dumps(raw) + caplog.text


async def test_torn_pages_restart_then_discard_only_failed_class(apic):
    rows = apic.data["fabricPathEp"]
    apic.overrides["fabricPathEp"] = [None, reply("fabricPathEp", rows[1:], "3"),
                                     None, reply("fabricPathEp", rows[:1], "2")]
    raw = await collect_cisco_aci(apic.client(), page_size=1)
    assert apic.pages("fabricPathEp") == [0, 1, 0, 1]
    assert raw["fabricPathEp"] is None and raw["fabricLink"] and raw["l3extOut"]
    assert raw["errors"] == [{"class": "fabricPathEp", "page": 1, "reason": "paging"}]


async def test_oversized_pod_splits_and_keeps_successful_nodes(apic):
    apic.overrides["bgpPeerEntry"] = [error("120", "Result set too large", 503), httpx.Response(403)]
    raw = await collect_cisco_aci(apic.client())
    assert [r for op, _, r, _ in apic.calls if op == "bgpPeerEntry"] == [POD, CONTROLLER, LEAF, SPINE]
    assert raw["bgpPeerEntry"] == apic.data["bgpPeerEntry"] and not raw["parts"]["bgpPeerEntry"]["complete"]
    assert raw["ospfAdjEp"] and not raw["complete"]


async def test_check_access_pins_fabric_before_optional_reads(apic):
    apic.overrides["l2extOut"] = [httpx.Response(403)]
    checked = await check_access(apic.client())
    assert checked["ok"] and checked["errors"] and checked["binding"]["controllers"] == ["SAMPLE-C1"]
    apic.data["fabricNode"][0]["serial"] = "REPLACED"
    with pytest.raises(api.CiscoAciApiError, match="binding"):
        await collect_cisco_aci(apic.client(), binding=checked["binding"])
    assert len(apic.pages("fabricLink")) == 1
    with pytest.raises(api.CiscoAciApiError, match="binding"):
        await collect_cisco_aci(apic.client(), binding={**checked["binding"], "address": "https://other.example.com"})
    assert len(apic.pages("login")) == 2


@pytest.mark.parametrize("failure,category", [
    (httpx.Response(401), "login"),
    (httpx.Response(307, headers={"Location": "https://other.example.com"}), "redirect"),
    (reply("aaaLogin", [{"token": "missing-cookie", "refreshTimeoutSeconds": "600"}], "1"), "session"),
    (httpx.ConnectError("certificate_verify_failed"), "tls"),
])
async def test_login_fails_closed(apic, failure, category):
    apic.overrides["login"] = [failure]
    with pytest.raises(api.CiscoAciApiError, match=category):
        await collect_cisco_aci(apic.client())
    assert len(apic.calls) == 1
    apic.lease.release.assert_awaited_once()


async def test_cancel_discards_pages_and_next_session_starts_fresh(apic):
    apic.overrides["fabricNode"] = [None, asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await collect_cisco_aci(apic.client(), page_size=2)
    assert apic.calls[-1][0] == "logout"
    apic.lease.release.assert_awaited_once()
    assert (await collect_cisco_aci(apic.client(), page_size=2))["complete"]
    assert apic.pages("fabricNode") == [0, 1, 0, 1]


async def test_malformed_inventory_never_becomes_a_query_root(apic):
    apic.data["fabricNode"][1]["dn"] = POD + "/node-101/../../aaaLogout"
    with pytest.raises(api.CiscoAciApiError, match="schema"):
        await collect_cisco_aci(apic.client())
    assert not apic.pages("infraCont") and apic.calls[-1][0] == "logout"


async def test_guard_refuses_before_login(apic, monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [])
    with pytest.raises(api.CiscoAciApiError, match="guard"):
        await check_access(apic.client())
    assert not apic.calls


async def test_required_read_denial_stops_without_relogin(apic):
    apic.overrides["infraCont"] = [error("403", "private fabric domain", 403)]
    with pytest.raises(api.CiscoAciApiError, match="infraCont page 0: restricted") as exc:
        await check_access(apic.client())
    assert "private" not in str(exc.value)
    assert [op for op, *_ in apic.calls] == ["login", "fabricNode", "infraCont", "logout"]


async def test_page_budget_does_not_publish_half_a_class(apic, monkeypatch):
    monkeypatch.setattr(api, "MAX_PAGES", 6)
    raw = await collect_cisco_aci(apic.client(), page_size=1)
    assert raw["stopped"] and raw["stats"]["pages"] == 6
    assert raw["parts"]["topSystem"]["reason"] == "budget" and raw["topSystem"] is None
    assert len(raw["fabricNode"]) == 3 and apic.calls[-1][0] == "logout"


async def test_versions_and_parallel_links_keep_their_own_evidence(apic):
    apic.data["firmwareRunning"][0]["version"] = "16.1(2b)"
    link = apic.data["fabricLink"][0]
    second = POD + "/lnkcnt-101/lnk-101-1-50-to-201-1-3"
    apic.data["fabricLink"].append({**link, "dn": second, "p1": "50", "p2": "3"})
    snapshot = build_snapshot(await collect_cisco_aci(apic.client()))
    nodes = {node["id"]: node for node in snapshot["nodes"]}
    assert nodes[LEAF]["version_conflict"] and nodes[LEAF]["version"] == "16.1(2b)"
    assert nodes[CONTROLLER]["version"] == "6.1(2a)" and not nodes[CONTROLLER]["version_conflict"]
    assert [(e["id"], e["a"], e["a_port"], e["b"], e["b_port"]) for e in snapshot["edges"]] == [
        (POD + "/lnkcnt-101/lnk-101-1-49-to-201-1-2", LEAF, "eth1/49", SPINE, "eth1/2"),
        (second, LEAF, "eth1/50", SPINE, "eth1/3"),
    ]
    assert {e.entity_id: e.state for e in extract_entity_states("cisco_aci", 1, snapshot) if e.entity_type == "link"} == {
        link["dn"]: "up", second: "unknown",
    }


@pytest.mark.parametrize("change", [
    {"dn": POD + "/link-1"},
    {"dn": POD + "/lnkcnt-101/lnk-101-1-49-to-201-1"},
    {"n1": "102"}, {"s1": "2"}, {"p1": "50"}, {"n2": "202"}, {"s2": "2"}, {"p2": "3"},
])
async def test_invalid_fabric_link_is_incomplete(apic, change):
    apic.data["fabricLink"][0].update(change)
    raw = await collect_cisco_aci(apic.client())
    part = raw["parts"]["fabricLink"]
    assert not part["complete"] and part["reason"] == "schema"
    assert raw["fabricLink"] is None and raw["l3extSubnet"]


async def test_fabric_routing_subnet_is_separate_from_external_epg(apic):
    profile = "uni/tn-Sample/fabricExtConnP-1/fabricExtRoutingP-Transit"
    subnet = {"dn": profile + "/extsubnet-[198.51.100.0/24]", "ip": "198.51.100.0/24"}
    apic.data["l3extSubnet"].append(subnet)
    raw = await collect_cisco_aci(apic.client())
    part = raw["parts"]["l3extSubnet"]
    assert part["complete"] and part["items"] == 2
    snapshot = build_snapshot(raw)
    epg, = (r for r in snapshot["external"] if r["class"] == "l3extSubnet")
    assert (epg["ip"], epg["out"], epg["parent"]) == ("203.0.113.0/24", ROUTED, ROUTED + "/instP-Outside")
    assert snapshot["fabric_routing_subnets"] == [{**subnet, "class": "l3extSubnet", "parent": profile}]


@pytest.mark.parametrize("parent, ip", [
    (ROUTED + "/fabricExtRoutingP-Transit", "198.51.100.0/24"),
    ("uni/tn-Sample/fabricExtConnP-1/instP-Outside", "198.51.100.0/24"),
    ("uni/tn-Sample/fabricExtConnP-1/fabricExtRoutingP-Transit", "192.0.2.0/24"),
])
async def test_invalid_external_subnet_is_incomplete(apic, parent, ip):
    apic.data["l3extSubnet"].append({"dn": parent + "/extsubnet-[198.51.100.0/24]", "ip": ip})
    raw = await collect_cisco_aci(apic.client())
    part = raw["parts"]["l3extSubnet"]
    assert not part["complete"] and part["reason"] == "schema"
    assert raw["l3extSubnet"] is None and raw["fabricLink"]


async def test_dns_rotation_keeps_one_member_then_discards_unfinished_pages(apic, monkeypatch):
    def addresses(host):
        first = (None, None, None, "", ("192.0.2.1", 0))
        second = (None, None, None, "", ("192.0.2.2", 0))
        if apic.pages("fabricPathEp"):
            return [second]
        return [second, first] if apic.pages("fabricNode") else [first, second]

    monkeypatch.setattr(net_guard, "_getaddrinfo", addresses)
    raw = await collect_cisco_aci(apic.client(), page_size=1)
    # The mock checks the actual destination, Host header and TLS name on every exchange.
    assert apic.pages("fabricNode") == [0, 1, 2] and len(raw["fabricNode"]) == 3
    assert apic.pages("fabricPathEp") == [0] and raw["fabricPathEp"] is None
    assert raw["stopped"] and not raw["complete"] and raw["parts"]["fabricPathEp"]["reason"] == "guard"
    assert not apic.pages("logout") and not apic.pages("l1PhysIf")


async def test_minute_budget_includes_retries_and_session_calls(apic, monkeypatch):
    monkeypatch.setattr(api, "MAX_SECONDS", 3600)
    send = api.send_request

    async def delayed_first_read(method, url, **options):
        if "fabricNode" in url and not apic.pages("fabricNode"):
            apic.now += 5  # Slow connection establishment before APIC sees the request.
        return await send(method, url, **options)

    monkeypatch.setattr(api, "send_request", delayed_first_read)
    apic.overrides["fabricNode"] = [httpx.Response(429, headers={"Retry-After": "3"}), error("403", "Token expired")]
    raw = await collect_cisco_aci(apic.client(requests_per_minute=1))
    assert raw["complete"] and apic.pages("fabricNode") == [0, 0, 0]
    assert len(apic.pages("login")) == 2 and apic.pages("refresh") and apic.pages("logout") == [0]
    assert all(b[-1] - a[-1] >= 60 - 1e-8 for a, b in zip(apic.calls, apic.calls[1:]))


async def test_throttled_pod_does_not_trigger_child_reads(apic):
    limited = error("503", "Too many requests", 503)
    limited.headers["Retry-After"] = "900"
    apic.overrides["bgpPeerEntry"] = [limited]
    raw = await collect_cisco_aci(apic.client())
    assert raw["stopped"] and raw["parts"]["bgpPeerEntry"]["reason"] == "rate_limit"
    assert apic.lease.extend_cooldown.await_args.args[0] == 900
    assert apic.pages("bgpPeerEntry") == [0] and apic.calls[-1][:3] == ("bgpPeerEntry", 0, POD)


@pytest.mark.parametrize("expected", [100001, None])
async def test_visible_children_do_not_prove_complete_pod(apic, expected):
    name = "bgpPeerEntry"
    oversized = reply(name, [], str(expected)) if expected else error("120", "Result set too large", 503)
    apic.overrides[name] = [oversized]
    raw = await collect_cisco_aci(apic.client())
    assert raw[name] == apic.data[name] and raw["ospfAdjEp"]
    assert not raw["complete"] and not raw["parts"][name]["complete"]
    assert raw["errors"] == [{
        "class": name, "reason": "split_count_mismatch" if expected else "split_unverified",
        "expected": expected, "received": 1,
    }]


async def test_node_is_not_a_path_even_if_attachment_agrees(apic):
    apic.data["fabricPathEp"][0]["dn"] = LEAF
    relation = apic.data["l3extRsPathL3OutAtt"][0]
    relation.update(dn=relation["dn"].replace(PATH, LEAF), tDn=LEAF)
    raw = await collect_cisco_aci(apic.client())
    assert not raw["complete"] and raw["fabricLink"]
    assert raw["fabricPathEp"] is None and raw["l3extRsPathL3OutAtt"] is None
    assert not any(r.get("target") for r in build_snapshot(raw)["external"] if "RsPath" in r["class"])


@pytest.mark.parametrize("name", ["l3extRsNodeL3OutAtt", "l3extRsPathL3OutAtt", "l2extRsPathL2OutAtt"])
async def test_attachment_under_wrong_owner_is_incomplete(apic, name):
    relation = apic.data[name][0]
    relation["dn"] = relation["dn"].replace("/lnodep-", "/instP-")
    raw = await collect_cisco_aci(apic.client())
    assert not raw["complete"] and raw["parts"][name]["reason"] == "schema"
    assert not any(r["class"] == name for r in build_snapshot(raw)["external"])


async def test_attachment_keeps_valid_extender_but_requires_visible_owner(apic):
    extended = PATH.replace("/pathep-", "/extpaths-111/pathep-")
    apic.data["fabricPathEp"][0]["dn"] = extended
    relation = apic.data["l3extRsPathL3OutAtt"][0]
    relation.update(dn=relation["dn"].replace(PATH, extended), tDn=extended)
    apic.overrides["l3extLIfP"] = [httpx.Response(403)]
    raw = await collect_cisco_aci(apic.client())
    assert raw["parts"]["fabricPathEp"]["complete"]
    path, = (r for r in build_snapshot(raw)["external"] if r["class"] == "l3extRsPathL3OutAtt")
    assert "target" not in path and path["unresolved"] == "parent_not_visible"
