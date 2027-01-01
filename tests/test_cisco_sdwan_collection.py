"""Offline Manager collection: invented responses, no database, SDK or network."""

import asyncio
import json
import logging
import ssl
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.cisco_sdwan import client as api, collector
from netcontrol.integrations.cisco_sdwan.normalize import build_snapshot, transport_state
from netcontrol.integrations.cisco_sdwan.sample import MANAGER_URL, sample_alarm, sample_data
from netcontrol.routes import net_guard

CURSOR = "opaque &/+?=1"


class Manager:
    """Assert the wire contract independently of the client's paths."""

    def __init__(self):
        self.data = sample_data()
        self.data["alarms"] = [sample_alarm()]
        self.alarm_windows = []
        self.username = "observer"
        self.password = "invented & value"
        self.calls = []
        self.logins = 0
        self.overrides = {}
        self.starts = []

    def client(self):
        return api.CiscoSdwanClient(MANAGER_URL, "observer", "invented & value", transport=httpx.MockTransport(self.reply))

    def reply(self, request):
        assert request.url.host == "manager.example.com" and request.url.scheme == "https"
        path = request.url.path
        query = dict(request.url.params)
        if path == "/j_security_check":
            name = "login"
            self.logins += 1
            assert request.method == "POST" and not query
            assert "cookie" not in request.headers and "x-xsrf-token" not in request.headers
            assert request.headers["content-type"] == "application/x-www-form-urlencoded"
            assert parse_qs(request.content.decode()) == {"j_username": [self.username], "j_password": [self.password]}
        else:
            assert request.headers["cookie"] == f"JSESSIONID=session-{self.logins}"
            assert not request.content
            if path == "/logout":
                name = "logout"
                assert request.method == "POST" and not query
            else:
                assert request.method == "GET"
                if path == "/dataservice/device/bfd/sites/detail":
                    assert query["state"] in ("siteup", "sitepartial", "sitedown")
                    name = query["state"]
                elif path == "/dataservice/alarms/page":
                    name = "alarms"
                    if "scrollId" in query:
                        assert query == {"count": "1000", "scrollId": CURSOR}
                    else:
                        assert query["count"] == "1000"
                        search = json.loads(query["query"])
                        assert search["size"] == 10000
                        (rule,) = search["query"]["rules"]
                        assert rule["field"] == "entry_time" and rule["operator"] == "between"
                        self.alarm_windows.append(rule["value"])
                elif path.startswith("/dataservice/alarms/uuid/"):
                    assert not query
                    name = "alarm_detail"
                else:
                    name = {
                        "/dataservice/client/token": "token",
                        "/dataservice/client/server": "server",
                        "/dataservice/system/device/controllers": "controllers",
                        "/dataservice/system/device/vedges": "edges",
                        "/dataservice/device": "devices",
                        "/dataservice/device/tloc": "transports",
                        "/dataservice/data/device/state/BFDSessions": "tunnels",
                        "/dataservice/statistics/approute/page": "quality",
                        "/dataservice/device/ip/routetable": "routes",
                        "/dataservice/template/policy/vsmart": "central",
                        "/dataservice/template/policy/list/site": "site",
                        "/dataservice/template/policy/list/vpn": "vpn",
                        "/dataservice/template/policy/list/dataprefix": "dataprefix",
                        "/dataservice/template/policy/definition/data/00000000-0000-4000-8000-000000000020": "definition",
                    }[path]
                if name != "token":
                    assert request.headers["x-xsrf-token"] == f"xsrf-{self.logins}"
                if name == "tunnels":
                    self.starts.append(query.get("startId"))
                if name == "quality":
                    if "scrollId" in query:
                        assert query == {"count": query["count"], "scrollId": CURSOR}
                    else:
                        assert json.loads(query["query"])["query"]["rules"] == [
                            {"field": "entry_time", "type": "date", "operator": "last_n_hours", "value": ["1"]}
                        ]
        self.calls.append(name)
        if self.overrides.get(name):
            answer = self.overrides[name].pop(0)
            if isinstance(answer, BaseException):
                raise answer
            if answer is not None:
                return answer
        if name == "login":
            return httpx.Response(200, headers={"set-cookie": f"JSESSIONID=session-{self.logins}; Secure; Path=/"})
        if name == "token":
            return httpx.Response(200, text=f"xsrf-{self.logins}")
        if name == "logout":
            return httpx.Response(200)
        if name == "routes":
            assert query == {"deviceId": query["deviceId"], "address-family": "IPv4"}
            return httpx.Response(200, json=self.data["routes"][query["deviceId"]])
        if name == "alarm_detail":
            return httpx.Response(200, json={"data": [
                row for row in self.data.get("older", []) if path.endswith("/" + row["uuid"])
            ]})
        if name in ("quality", "alarms"):
            size = int(query["count"])
            start = size if "scrollId" in query else 0
            rows = self.data[name][start:start + size]
            return httpx.Response(200, json={
                "data": rows, "pageInfo": {"hasMoreData": start + size < len(self.data[name]), "scrollId": CURSOR,
                                           "count": len(rows), "totalCount": len(self.data[name])},
            })
        if name == "tunnels":
            size = int(query["count"])
            assert query.get("startId") in (None, CURSOR)
            start = size if "startId" in query else 0
            rows = self.data[name][start:start + size]
            return httpx.Response(200, json={
                "data": rows, "pageInfo": {"moreEntries": start + size < len(self.data[name]),
                                           "count": len(rows), "endId": CURSOR},
            })
        return httpx.Response(200, json=self.data[name])


@pytest.fixture
def manager(monkeypatch):
    fake = Manager()
    fake.delays = []
    fake.now = 0.0
    deadlines = {}
    holders = set()

    class Budget:
        """New lease on each pass; only the origin's deadline survives release."""

        def __init__(self, origin):
            self.origin = origin

        async def acquire(self):
            assert self.origin not in holders
            holders.add(self.origin)

        async def held(self):
            return self.origin in holders

        async def cooldown_remaining(self):
            assert await self.held()
            return max(0, deadlines.get(self.origin, 0) - fake.now)

        async def extend_cooldown(self, seconds):
            assert await self.held()
            deadlines[self.origin] = max(deadlines.get(self.origin, 0), fake.now + seconds)

        async def release(self):
            holders.remove(self.origin)

    async def delay(seconds):
        fake.delays.append(seconds)
        fake.now += seconds

    monkeypatch.setattr(api, "_manager_lease", Budget)
    monkeypatch.setattr(api, "time", SimpleNamespace(monotonic=lambda: fake.now))
    monkeypatch.setattr(asyncio, "sleep", delay)
    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [(None, None, None, "", ("192.0.2.1", 0))])
    return fake


async def test_read_only_pass_uses_verified_tls_and_opaque_pages(manager, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    manager.data["server"]["data"]["session"] = "private-session"
    manager.data["edges"][0]["extra"] = "private-field"
    send = api.send_request

    async def checked(*args, **kwargs):
        assert kwargs["verify"] is True
        return await send(*args, **kwargs)

    monkeypatch.setattr(api, "send_request", checked)
    result = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert result["complete"] and result["inventory_complete"]
    assert manager.calls == ["login", "token", "server", "controllers", "edges", "devices", "siteup",
                             "sitepartial", "sitedown", "transports", "tunnels", "tunnels", "quality", "quality",
                             "routes", "routes", "central", "site", "vpn", "dataprefix", "definition", "logout"]
    assert manager.starts == [None, CURSOR]
    assert result["parts"]["tunnels"]["pages"] == 2
    assert result["parts"]["quality"]["pages"] == 2
    observed = result["observations"]
    assert observed["sites"] == {"20": "up", "30": "degraded"}
    assert [r["state"] for r in observed["transports"]] == ["up", "down"]
    assert [(r["local"], r["peer"], r["state"]) for r in observed["tunnels"]] == [
        ("unit-4", "unit-5", "up"), ("unit-5", "unit-4", "down"),
    ]
    assert [r["metric_samples"][0]["loss_pct"] for r in observed["tunnels"]] == [0, 6.5]
    assert {d["platform"] for d in observed["devices"].values()} == {
        "sdwan-manager", "sdwan-controller", "sdwan-validator", "ios-xe", "sdwan-vedge",
    }
    for private in ("private-session", "private-field", "session-1", "xsrf-1", "invented & value", "startId", "opaque"):
        assert private not in json.dumps(result) + caplog.text


@pytest.mark.parametrize("expired", [httpx.Response(401), httpx.Response(200, text=" <html>login</html>")])
async def test_expired_session_rechecks_manager_and_restarts_dataset(manager, expired):
    manager.overrides["tunnels"] = [None, expired]
    result = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert result["complete"] and len(result["tunnels"]) == 2
    assert manager.starts == [None, CURSOR, None, CURSOR]
    assert manager.calls.count("server") == manager.calls.count("logout") == 2
    assert manager.calls.count("controllers") == 1


async def test_second_expiry_stops_without_losing_inventory(manager):
    manager.overrides["sitepartial"] = [httpx.Response(401), httpx.Response(401)]
    result = await collector.collect_cisco_sdwan(manager.client())
    assert result["stopped"] and result["edges"] and manager.logins == 2
    assert result["parts"]["transports"]["reason"] == "not_tried"
    assert manager.calls[-1] == "logout"


async def test_changed_tenant_on_renewal_stops_the_run(manager):
    manager.overrides["devices"] = [httpx.Response(401)]
    manager.overrides["server"] = [None, httpx.Response(200, json={
        "data": {**manager.data["server"]["data"], "tenantId": "other"},
    })]
    result = await collector.collect_cisco_sdwan(manager.client())
    assert result["stopped"] and not result["inventory_complete"]
    assert manager.calls.count("devices") == 1


async def test_rate_limit_respects_long_server_delay_and_bounds_retries(manager):
    manager.overrides["transports"] = [httpx.Response(429, headers={"Retry-After": "75"})]
    manager.overrides["tunnels"] = [httpx.Response(429) for _ in range(3)]
    result = await collector.collect_cisco_sdwan(manager.client())
    assert result["transports"] and result["tunnels"] is None
    assert any(delay == pytest.approx(75) for delay in manager.delays)
    assert manager.calls.count("tunnels") == 3 and result["stats"]["rate_limited"] == 4
    assert result["parts"]["tunnels"]["reason"] == "rate_limit"


@pytest.mark.parametrize("phase", ["login", "last_page_attempt", "deadline", "logout"])
async def test_rate_limit_survives_handoff_before_next_sign_in(manager, phase):
    seconds = 300 if phase == "deadline" else 75
    limited = httpx.Response(429, headers={"Retry-After": str(seconds)})
    if phase in ("login", "logout"):
        manager.overrides[phase] = [limited]
    elif phase == "deadline":
        manager.overrides["tunnels"] = [limited]
    else:
        manager.overrides["tunnels"] = [httpx.Response(503), httpx.Response(503), limited]

    if phase == "login":
        with pytest.raises(api.CiscoSdwanApiError, match="rate limit"):
            await collector.collect_cisco_sdwan(manager.client())
    else:
        result = await collector.collect_cisco_sdwan(manager.client())
        if phase != "logout":
            assert result["parts"]["tunnels"]["reason"] == "rate_limit"
            assert "logout" not in manager.calls

    earliest = manager.now + seconds
    if phase == "deadline":
        with pytest.raises(api.CiscoSdwanApiError, match="rate limit"):
            await collector.collect_cisco_sdwan(manager.client())
        assert manager.logins == 1
        manager.now += 100

    original = manager.reply

    def after_handoff(request):
        if request.url.path == "/j_security_check":
            assert manager.now >= earliest or manager.now == pytest.approx(earliest)
        return original(request)

    manager.reply = after_handoff
    assert (await collector.collect_cisco_sdwan(manager.client()))["complete"]
    assert manager.logins == 2


async def test_missing_right_keeps_other_datasets_and_makes_sites_unknown(manager):
    manager.overrides["sitedown"] = [httpx.Response(403, text="private refusal")]
    result = await collector.collect_cisco_sdwan(manager.client())
    assert not result["complete"] and result["inventory_complete"]
    assert manager.calls.count("sitedown") == manager.logins == 1
    assert result["parts"]["sitedown"]["reason"] == "refused"
    assert result["sitedown"] is None and result["siteup"] and result["tunnels"]
    assert set(result["observations"]["sites"].values()) == {"unknown"}
    assert "private refusal" not in json.dumps(result)


async def test_failed_inventory_keeps_evidence_but_prevents_access_approval(manager):
    manager.overrides["edges"] = [httpx.Response(503) for _ in range(3)]
    result = await collector.check_access(manager.client())
    assert not result["ok"] and result["parts"]["controllers"]["items"] == 3
    assert result["parts"]["tunnels"]["items"] == 2
    assert manager.calls.count("edges") == 3


async def test_access_probe_is_bounded_and_disjoint_manager_is_rejected(manager):
    manager.overrides["tunnels"] = [httpx.Response(200, json={
        "data": manager.data["tunnels"][:1], "pageInfo": {"moreEntries": True, "endId": CURSOR},
    })]
    check = await collector.check_access(manager.client())
    assert check["ok"] and check["binding"]["managers"] == ["unit-1"]
    assert check["parts"]["tunnels"]["reason"] == "partial" and manager.starts == [None]
    manager.data["controllers"]["data"][0]["uuid"] = "replacement"
    manager.data["devices"]["data"][0]["uuid"] = "replacement"
    with pytest.raises(api.CiscoSdwanApiError, match="binding"):
        await collector.collect_cisco_sdwan(manager.client(), binding=check["binding"])
    assert manager.calls[-2:] == ["devices", "logout"]


@pytest.mark.parametrize("conflict", ["controller", "personality", "edge"])
async def test_disputed_manager_cannot_approve_or_reconfirm_binding(manager, conflict):
    check = await collector.check_access(manager.client())
    if conflict == "controller":
        manager.data["controllers"]["data"][0]["deviceType"] = "vsmart"
    elif conflict == "personality":
        manager.data["devices"]["data"][0]["personality"] = "vbond"
    else:
        manager.data["edges"].append({**manager.data["edges"][0], "uuid": "unit-1"})
    refused = await collector.check_access(manager.client())
    assert not refused["ok"] and refused["binding"] is None
    result = await collector.collect_cisco_sdwan(manager.client())
    assert not result["inventory_complete"] and not result["managers"]
    with pytest.raises(api.CiscoSdwanApiError, match="binding"):
        await collector.collect_cisco_sdwan(manager.client(), binding=check["binding"])


async def test_only_consistent_manager_ids_are_in_the_binding(manager):
    manager.data["controllers"]["data"][1]["deviceType"] = "vmanage"
    check = await collector.check_access(manager.client())
    assert check["ok"] and check["binding"]["managers"] == ["unit-1"]


@pytest.mark.parametrize("conflict", ["other_bucket", "same_bucket", "inventory", "wrong_ip"])
async def test_one_edge_claimed_by_two_sites_invalidates_both(manager, conflict):
    edge = manager.data["siteup"]["data"][0]
    if conflict == "inventory":
        manager.data["devices"]["data"][3]["site-id"] = "30"
    elif conflict == "wrong_ip":
        manager.data["sitepartial"]["data"][0]["system-ip"] = edge["system-ip"]
    else:
        bucket = "sitedown" if conflict == "other_bucket" else "siteup"
        manager.data[bucket]["data"].append({**edge, "site-id": "30"})
    result = await collector.collect_cisco_sdwan(manager.client())
    assert result["observations"]["sites"] == {"20": "unknown", "30": "unknown"}


async def test_failed_later_page_discards_prefix_and_next_run_starts_clean(manager):
    manager.overrides["tunnels"] = [None, httpx.Response(404)]
    result = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert result["tunnels"] is None and result["transports"] and result["edges"]
    assert not result["complete"] and result["inventory_complete"]
    fresh = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert fresh["complete"] and manager.starts == [None, CURSOR, None, CURSOR]


async def test_quality_scroll_restarts_or_discards_the_whole_window(manager):
    manager.overrides["quality"] = [None, httpx.ReadTimeout("interrupted")]
    result = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert manager.calls.count("quality") == 4 and len(result["quality"]) == 2
    manager.overrides["quality"] = [None, httpx.Response(403)]
    result = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert result["quality"] is None and not result["complete"]
    paths = [e for e in extract_entity_states("cisco_sdwan", 1, build_snapshot(result)) if e.entity_type == "tunnel"]
    assert {e.state for e in paths} == {"up", "down"} and not any(e.metric_samples for e in paths)


async def test_quality_requires_exact_direction_class_and_unambiguous_time(manager):
    first, second = manager.data["quality"]
    first.update(latency=-1, jitter="NaN", loss_percentage=0)
    manager.data["quality"] += [
        {**first, "id": "other-color", "remote_color": "mpls"},
        {**first, "id": "other-proto", "proto": "gre"},
        {**first, "id": "old", "entry_time": 0},
        {**first, "id": "invalid", "entry_time": first["entry_time"] - 300_000, "loss_percentage": 101},
        {**second, "id": "collision", "latency": 999},
    ]
    result = await collector.collect_cisco_sdwan(manager.client())
    forward, reverse = result["observations"]["tunnels"]
    (sample,) = forward["metric_samples"]
    assert sample["loss_pct"] == 0 and sample["latency_ms"] is sample["jitter_ms"] is None
    assert not reverse["metric_samples"]
    manager.data["quality"].append({**first, "id": "another", "app_probe_class": "voice"})
    result = await collector.collect_cisco_sdwan(manager.client())
    assert not any(t.get("metric_samples") for t in result["observations"]["tunnels"])


@pytest.mark.parametrize(("reach", "health", "expected"), [
    ("reachable", "normal", "up"), ("reachable", "warning", "degraded"), ("reachable", "error", "degraded"),
    ("unreachable", "normal", "down"), ("auth-failed", "normal", "unknown"), ("reachable", "new", "unknown"),
])
async def test_controller_and_edge_availability(manager, reach, health, expected):
    for detail in manager.data["controllers"]["data"] + manager.data["edges"]:
        detail["reachability"] = reach
    for live in manager.data["devices"]["data"]:
        live.update(reachability=reach, status=health)
    result = await collector.collect_cisco_sdwan(manager.client())
    states = extract_entity_states("cisco_sdwan", 1, build_snapshot(result))
    assert {e.entity_id for e in states if e.entity_type == "device" and e.state == expected} == {
        f"d:unit-{i}" for i in range(1, 6)
    }


async def test_site_and_transport_states_and_stale_tunnel(manager):
    manager.data["sitedown"]["data"] = manager.data["siteup"]["data"]
    manager.data["siteup"]["data"] = []
    manager.data["transports"][0]["bfdSessionsDown"] = 1
    manager.data["transports"][1]["lastupdated"] = 0
    manager.data["tunnels"][1]["lastupdated"] = 0
    result = await collector.collect_cisco_sdwan(manager.client())
    states = extract_entity_states("cisco_sdwan", 1, build_snapshot(result))
    assert {e.entity_id: e.state for e in states if e.entity_type == "site"} == {
        "10": "unknown", "20": "down", "30": "degraded",
    }
    assert {e.state for e in states if e.entity_type == "uplink"} == {"degraded", "unknown"}
    assert {e.state for e in states if e.entity_type == "tunnel"} == {"up", "unknown"}


async def test_planned_shutdown_is_not_an_outage(manager):
    manager.data["controllers"]["data"][0].update(reachability="unreachable", enabled=False)
    manager.data["devices"]["data"][0]["reachability"] = "unreachable"
    manager.data["transports"][1]["admin-state"] = "down"
    manager.data["tunnels"][1]["adminState"] = "disabled"
    result = await collector.collect_cisco_sdwan(manager.client())
    states = extract_entity_states("cisco_sdwan", 1, build_snapshot(result))
    assert not any(e.state == "down" or e.metric_samples for e in states)
    assert next(e.state for e in states if e.entity_id == "d:unit-1") == "unknown"
    assert next(e.state for e in states if e.entity_type == "uplink" and e.model == "biz-internet") == "unknown"
    assert all(e.state == "unknown" for e in states if e.entity_type == "tunnel")


@pytest.mark.parametrize("difference", [{"proto": "gre"}, {"color": "public-internet"}])
async def test_session_shutdown_spares_only_the_exact_reverse(manager, difference):
    local, peer = manager.data["tunnels"]
    local["shutdown"] = True
    # The peer reports first. An unrelated failure shares the peer's transport.
    manager.data["tunnels"] = [peer, {**peer, "vdevice-dataKey": "other", **difference}, local]
    manager.data["transports"][1]["bfdSessionsDown"] = 2
    observed = (await collector.collect_cisco_sdwan(manager.client()))["observations"]
    assert [t["state"] for t in observed["tunnels"]] == ["unknown", "down", "unknown"]
    assert observed["transports"][1]["state"] == "down"


@pytest.mark.parametrize(("bfd", "controls", "expected"), [
    ((0, 0), (2, 0), "unknown"),  # The stopped session has dropped out of the totals.
    ((1, 0), (2, 0), "unknown"),  # It could still be counted as up.
    ((0, 1), (2, 0), "unknown"),
    ((1, 1), (2, 0), "unknown"),  # The failed session may be unrelated.
    ((2, 1), (2, 0), "unknown"),  # A working session does not prove recovery.
    ((2, 1), (0, 1), "degraded"),  # Even without detail, at least one path works.
    ((0, 2), (2, 0), "down"),     # Only one failure can be explained.
    ((1, 2), (2, 0), "degraded"),
    ((0, 1), (0, 1), "down"),
    ((0, 1), (1, 1), "degraded"),
    ((0, 1), (1, None), "unknown"),
    ((0, None), (0, 1), "down"),  # A bad BFD count cannot hide a control failure.
    ((0, 2), (0, None), "down"),
])
def test_independent_transport_evidence_with_one_stopped_path(bfd, controls, expected):
    row = {"bfdSessionsUp": bfd[0], "bfdSessionsDown": bfd[1],
           "controlConnectionsUp": controls[0], "controlConnectionsDown": controls[1]}
    assert transport_state(row, stopped_sessions=1)[0] == expected


@pytest.mark.parametrize("info", [{}, {"moreEntries": True}, {"moreEntries": "false"},
                                  {"moreEntries": False, "count": 2}, {"moreEntries": True, "endId": CURSOR}])
async def test_unprovable_last_page_is_partial(manager, info):
    page = {"data": [manager.data["tunnels"][1]], "pageInfo": info}
    manager.overrides["tunnels"] = [None, httpx.Response(200, json=page)]
    result = await collector.collect_cisco_sdwan(manager.client(), page_size=1)
    assert not result["complete"] and result["tunnels"] is None and len(manager.starts) == 2


async def test_forwarding_reads_restart_and_discard_incomplete_evidence(manager):
    manager.overrides["routes"] = [None, httpx.Response(401)]
    manager.data["definition"]["description"] = "private template notes"
    raw = await collector.collect_cisco_sdwan(manager.client())
    assert raw["complete"] and manager.calls.count("routes") == 4
    assert "private template notes" not in json.dumps(raw)
    manager.data["routes"]["192.0.2.5"]["pageInfo"] = {"moreEntries": True}
    manager.overrides["definition"] = [httpx.Response(403)]
    incomplete = await collector.collect_cisco_sdwan(manager.client())
    assert incomplete["inventory_complete"] and not incomplete["complete"]
    assert set(incomplete["routes"]) == {"unit-4"} and incomplete["policies"] is None
    assert incomplete["parts"]["routes"]["reason"] == "partial"
    assert incomplete["parts"]["policies"]["reason"] == "refused"
    assert len(build_snapshot(incomplete)["edges"]) == 4


@pytest.mark.parametrize("dataset", ["routes", "site", "vpn", "dataprefix"])
async def test_inconsistent_forwarding_totals_discard_the_incomplete_read(manager, dataset):
    body = manager.data["routes"]["192.0.2.4"] if dataset == "routes" else manager.data[dataset]
    count = len(body["data"])
    body["pageInfo"] = {"moreEntries": False, "count": count, "totalCount": count + 1}
    raw = await collector.collect_cisco_sdwan(manager.client())
    assert raw["inventory_complete"] and not raw["complete"]
    if dataset == "routes":
        assert set(raw["routes"]) == {"unit-5"}
    else:
        assert raw["policies"] is None


async def test_overlay_default_reaches_hub_policy_in_same_vpn_and_fabric(manager):
    from netcontrol.integrations.meraki.subnets import subnet_index
    from netcontrol.integrations.meraki.unified import meraki_graph_id

    from test_path_trace import _tracer

    # A branch default points at a hub. Internet breakout applies there only,
    # to traffic arriving over a tunnel. The hub also has a default drop.
    manager.data["routes"]["192.0.2.4"]["data"][1]["prefix"] = "0.0.0.0/0"
    manager.data["site"]["data"][0]["entries"] = [{"siteId": "30-39"}]
    manager.data["central"]["data"][0]["policyDefinition"]["assembly"][0]["entries"][0]["direction"] = "tunnel"
    manager.data["definition"]["defaultAction"]["type"] = "drop"
    snapshot = build_snapshot(await collector.collect_cisco_sdwan(manager.client()))
    other = build_snapshot(await collector.collect_cisco_sdwan(manager.client()))
    other["sdwan_policy"] = None
    snapshots = {5: other, 6: snapshot}
    subnets = [{"org_ref": ref, **row} for ref, snap in snapshots.items() for row in subnet_index(snap)]
    tracer = _tracer(snapshots, subnets=subnets)
    flow = {"source": "198.51.100.9", "destination": "203.0.113.12", "protocol": "tcp", "port": 443}
    assert tracer.trace(**flow)["verdict"] == "unknown"
    branch, hub = meraki_graph_id(6, "d:unit-4"), meraki_graph_id(6, "d:unit-5")
    request = tracer.trace(**flow, source_node=branch)["request"]
    assert request["verdict"] == "allowed"
    assert [hop["node"] for hop in request["hops"]] == [branch, hub, None]
    denied = tracer.trace(**{**flow, "destination": "192.0.2.90"}, source_node=branch)
    assert denied["verdict"] == "blocked" and "Default action" in denied["summary"]
    assert tracer.trace(**flow, source_node=meraki_graph_id(5, "d:unit-4"))["verdict"] == "unknown"


async def test_error_envelope_and_conflicting_rows_are_not_empty_successes(manager):
    manager.data["siteup"] = {"error": "unavailable", "data": []}
    manager.data["transports"].append({**manager.data["transports"][0], "bfdSessionsDown": 2})
    result = await collector.collect_cisco_sdwan(manager.client())
    assert result["siteup"] is result["transports"] is None
    assert result["sitedown"] == [] and result["tunnels"]


async def test_identity_collision_and_stale_readings_do_not_invent_paths_or_outages(manager):
    manager.data["controllers"]["data"][0]["system-ip"] = "192.0.2.5"
    manager.data["devices"]["data"][3].update(lastupdated=1, reachability="unreachable")
    manager.data["sitepartial"]["data"].append(manager.data["siteup"]["data"][0])
    observed = (await collector.collect_cisco_sdwan(manager.client()))["observations"]
    assert observed["devices"]["unit-4"]["state"] == "unknown"
    assert observed["sites"] == {"20": "unknown", "30": "unknown"}
    assert observed["tunnels"] == []


async def test_ambiguous_software_and_incomplete_counts_are_not_guessed(manager):
    edge = manager.data["devices"]["data"][3]
    edge.update({"device-model": "unreviewed", "status": "warning"})
    del edge["version"]
    del manager.data["transports"][1]["bfdSessionsDown"]
    observed = (await collector.collect_cisco_sdwan(manager.client()))["observations"]
    device = observed["devices"]["unit-4"]
    assert device["platform"] == "unclassified" and device["state"] == "degraded"
    assert device["version"] == "17.18.1a" and device["version_source"] == "inventory"
    assert observed["transports"][1]["state"] == "unknown"


@pytest.mark.parametrize("answer", [
    httpx.Response(200, text="<html>login</html>"), httpx.Response(200),
    httpx.Response(302, headers={"location": "https://other.example.com/"}),
])
async def test_html_missing_cookie_and_redirect_cannot_authenticate(manager, answer):
    manager.overrides["login"] = [answer]
    with pytest.raises(api.CiscoSdwanApiError):
        await collector.collect_cisco_sdwan(manager.client())
    assert manager.calls == ["login"]


@pytest.mark.parametrize("field,value", [("platformVersion", "20.18.10"), ("tenancyMode", "MultiTenant")])
async def test_unqualified_manager_stops_before_inventory(manager, field, value):
    manager.data["server"]["data"][field] = value
    with pytest.raises(api.CiscoSdwanApiError):
        await collector.collect_cisco_sdwan(manager.client())
    assert manager.calls == ["login", "token", "server", "logout"]


async def test_token_failure_and_cancellation_both_release_session(manager):
    manager.overrides["token"] = [httpx.Response(200, json={"token": "unexpected"})]
    with pytest.raises(api.CiscoSdwanApiError):
        await collector.collect_cisco_sdwan(manager.client())
    assert manager.calls[-1] == "logout"
    manager.overrides["edges"] = [asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await collector.collect_cisco_sdwan(manager.client())
    assert manager.calls.count("logout") == 2


async def test_certificate_failure_is_terminal(manager):
    error = httpx.ConnectError("private connection detail")
    error.__cause__ = ssl.SSLCertVerificationError()
    manager.overrides["login"] = [error]
    with pytest.raises(api.CiscoSdwanApiError, match="certificate") as failure:
        await collector.collect_cisco_sdwan(manager.client())
    assert failure.value.kind == "certificate" and manager.calls == ["login"]


async def test_address_guard_and_bad_ca_prevent_sign_in(manager, monkeypatch):
    with pytest.raises(ValueError, match="CA certificate"):
        api.CiscoSdwanClient(MANAGER_URL, "observer", "invented", ca_pem="not a certificate")
    monkeypatch.setattr(net_guard, "_getaddrinfo", lambda host: [])
    monkeypatch.delenv("APP_SSRF_ALLOW", raising=False)
    with pytest.raises(api.CiscoSdwanApiError, match="address refused"):
        await collector.collect_cisco_sdwan(manager.client())
    assert not manager.calls


@pytest.mark.parametrize("address", ["http://manager.example.com", MANAGER_URL + "/admin",
                                     MANAGER_URL + "?mode=write", "https://user@manager.example.com"])
def test_only_https_origins(address):
    with pytest.raises(ValueError):
        api.CiscoSdwanClient(address, "observer", "invented")
