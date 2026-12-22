"""The CDP / LLDP discovery crawl (``netcontrol/discovery_crawl.py``,
``netcontrol/routes/discovery_crawl.py``, ``routes/db/discovery_crawl.py``):
the hop limit, the address bounds and the device limit of one crawl over a
fake network, the stored review list (a dismissed find stays dismissed, a
find the inventory gains is dropped), the admin API (setting, run now, add,
dismiss, restore) and the CDP / LLDP parsing the crawl shares with topology
discovery.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
import socket
import time

import netcontrol.discovery_crawl as crawl_mod
import netcontrol.routes.snmp as snmp
import pytest
import routes.database as db_module
from netcontrol.routes import state

from mcp_helpers import admin_client, user_client

SEED = "192.0.2.1"
KNOWN = "192.0.2.2"  # an inventory switch the crawl walks through
NEAR = "192.0.2.10"  # hop 1
BEYOND_KNOWN = "192.0.2.20"  # hop 2, seen from KNOWN
FAR = "192.0.2.30"  # hop 2, seen from NEAR
FARTHEST = "192.0.2.40"  # hop 3
OUTSIDE = "198.51.100.5"  # outside the ranges


def _nbr(name: str, ip: str, protocol: str = "cdp", local: str = "Gi1/0/1") -> dict:
    return {
        "remote_device_name": name,
        "remote_ip": ip,
        "remote_interface": "Gi0/1",
        "local_interface": local,
        "protocol": protocol,
        "remote_platform": "cisco WS-C9300",
    }


# The fake network: address -> its neighbors (an address missing: no answer).
NETWORK: dict[str, list[dict]] = {
    SEED: [
        _nbr("near-sw", NEAR),
        _nbr("known-sw", KNOWN, "lldp", "Gi1/0/2"),
        _nbr("isp-edge", OUTSIDE),
        _nbr("phone", ""),
    ],
    KNOWN: [_nbr("beyond-sw", BEYOND_KNOWN), _nbr("seed-sw", SEED)],
    NEAR: [_nbr("far-sw", FAR), _nbr("seed-sw", SEED)],
    FAR: [_nbr("farthest-sw", FARTHEST)],
}


def _fake_walk(walked: list[str]):
    async def walk(address: str, snmp_config: dict, timeout_s: float) -> list[dict] | None:
        walked.append(address)
        return NETWORK.get(address)

    return walk


@pytest.fixture
def crawl_db(monkeypatch) -> dict:
    """A database with a seed switch and a known switch (SNMP on), the
    crawl setting from the seed's group out over 192.0.2.0/24."""
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-crawl")
    monkeypatch.setattr(state, "SNMP_DISCOVERY_CONFIG", {"enabled": True, "version": "2c", "community": "crawl-test"})
    monkeypatch.setattr(state, "DISCOVERY_CRAWL_CONFIG", dict(state.DISCOVERY_CRAWL_DEFAULTS))

    async def _prepare() -> dict:
        await db_module.init_db()
        core = await db_module.create_group("crawl-core")
        other = await db_module.create_group("crawl-new")
        seed = await db_module.add_host(core, "seed-sw", SEED, address_confirmed=True)
        known = await db_module.add_host(other, "known-sw", KNOWN, address_confirmed=True)
        return {"core": core, "other": other, "seed": seed, "known": known}

    ids = asyncio.run(_prepare())
    cfg = state._sanitize_discovery_crawl_config(
        {"seed_group_ids": [ids["core"]], "max_hops": 2, "address_ranges": ["192.0.2.0/24"], "max_devices": 50}
    )
    return {**ids, "cfg": cfg}


# ── One crawl ───────────────────────────────────────────────────────────────


def test_crawl_follows_neighbors_within_hops_and_ranges(crawl_db):
    walked: list[str] = []
    result = asyncio.run(crawl_mod.crawl(crawl_db["cfg"], walk=_fake_walk(walked)))

    finds = {f["ip_address"]: f for f in result["finds"]}
    assert set(finds) == {NEAR, BEYOND_KNOWN, FAR}
    assert finds[NEAR]["hops"] == 1 and finds[FAR]["hops"] == 2
    assert finds[NEAR]["seen_from_name"] == "seed-sw" and finds[NEAR]["seen_from_host_id"] == crawl_db["seed"]
    assert finds[BEYOND_KNOWN]["seen_from_ip"] == KNOWN
    assert finds[NEAR]["hostname"] == "near-sw" and finds[NEAR]["protocol"] == "cdp"
    # NEAR was walked and answered; the hop-2 finds were listed, not walked.
    assert finds[NEAR]["snmp_answered"] == 1
    assert finds[FAR]["snmp_answered"] == -1
    assert sorted(walked) == sorted([SEED, NEAR, KNOWN])
    assert FARTHEST not in finds
    assert result["out_of_range"] == 1 and result["no_address"] == 1
    assert result["in_inventory"] == 1 and result["seeds"] == 1 and result["walked"] == 3
    assert result["device_limit_reached"] is False


def test_hop_limit_one_walks_only_the_seeds(crawl_db):
    walked: list[str] = []
    cfg = {**crawl_db["cfg"], "max_hops": 1}
    result = asyncio.run(crawl_mod.crawl(cfg, walk=_fake_walk(walked)))
    assert walked == [SEED]
    assert [f["ip_address"] for f in result["finds"]] == [NEAR]


def test_no_range_lists_and_walks_nothing_past_the_seeds(crawl_db):
    walked: list[str] = []
    cfg = {**crawl_db["cfg"], "address_ranges": []}
    result = asyncio.run(crawl_mod.crawl(cfg, walk=_fake_walk(walked)))
    assert walked == [SEED] and result["finds"] == []
    assert result["out_of_range"] == 3


def test_device_limit_stops_the_crawl(crawl_db):
    walked: list[str] = []
    cfg = {**crawl_db["cfg"], "max_devices": 2}
    result = asyncio.run(crawl_mod.crawl(cfg, walk=_fake_walk(walked)))
    assert len(walked) == 2 and result["device_limit_reached"] is True


def test_a_device_that_does_not_answer_is_marked(crawl_db):
    network = {SEED: [_nbr("near-sw", NEAR)]}

    async def walk(address, snmp_config, timeout_s):
        if address == NEAR:
            raise TimeoutError
        return network.get(address)

    result = asyncio.run(crawl_mod.crawl(crawl_db["cfg"], walk=walk))
    assert result["finds"][0]["snmp_answered"] == 0 and result["no_answer"] == 1


def test_seed_without_confirmed_address_is_not_walked(crawl_db, monkeypatch):
    async def _unconfirmed() -> int:
        return await db_module.add_host(crawl_db["core"], "new-sw", "192.0.2.3")

    asyncio.run(_unconfirmed())
    walked: list[str] = []
    result = asyncio.run(crawl_mod.crawl({**crawl_db["cfg"], "max_hops": 1}, walk=_fake_walk(walked)))
    assert walked == [SEED] and result["seeds_without_snmp"] == 1


# ── The stored review list ──────────────────────────────────────────────────


def test_run_stores_finds_and_keeps_review_status(crawl_db):
    walk = _fake_walk([])
    summary = asyncio.run(crawl_mod.run_crawl(crawl_db["cfg"], walk=walk))
    assert summary["ok"] is True and summary["found"] == 3 and summary["new"] == 3
    status = asyncio.run(crawl_mod.get_status())
    assert status["found"] == 3 and status["running"] is False

    rows = asyncio.run(db_module.list_discovery_crawl_finds("new"))
    assert [r["ip_address"] for r in rows] == [NEAR, BEYOND_KNOWN, FAR]
    far = next(r for r in rows if r["ip_address"] == FAR)
    asyncio.run(db_module.set_discovery_crawl_find_status([far["id"]], "dismissed"))

    # Seen again: refreshed, still dismissed, nothing new.
    summary = asyncio.run(crawl_mod.run_crawl(crawl_db["cfg"], walk=walk))
    assert summary["new"] == 0
    assert [r["ip_address"] for r in asyncio.run(db_module.list_discovery_crawl_finds("dismissed"))] == [FAR]

    # NEAR joins the inventory another way: its new find is dropped.
    asyncio.run(db_module.add_host(crawl_db["other"], "near-sw", NEAR, address_confirmed=True))
    asyncio.run(crawl_mod.run_crawl(crawl_db["cfg"], walk=walk))
    assert NEAR not in {r["ip_address"] for r in asyncio.run(db_module.list_discovery_crawl_finds(None))}


def test_scheduled_pass_runs_once_per_interval(crawl_db, monkeypatch):
    monkeypatch.setattr(state, "DISCOVERY_CRAWL_CONFIG", {**crawl_db["cfg"], "enabled": True})
    monkeypatch.setattr(crawl_mod, "_default_walk", _fake_walk([]))
    assert asyncio.run(crawl_mod.scheduled_pass())["found"] == 3
    assert asyncio.run(crawl_mod.scheduled_pass()) is None


def test_setting_sanitizer():
    cfg = state._sanitize_discovery_crawl_config(
        {"max_hops": 99, "max_devices": 0, "interval_hours": "x", "seed_host_ids": [3, "3", -1, "a"]}
    )
    assert cfg["max_hops"] == state.DISCOVERY_CRAWL_MAX_HOPS and cfg["max_devices"] == 1
    assert cfg["interval_hours"] == 24 and cfg["seed_host_ids"] == [3]
    assert state._sanitize_discovery_crawl_config({"address_ranges": ["192.0.2.9/24", "nope"]})["address_ranges"] == [
        "192.0.2.0/24"
    ]
    with pytest.raises(ValueError):
        state._sanitize_discovery_crawl_config({"address_ranges": ["nope"]}, strict=True)
    assert crawl_mod.neighbor_address("c0a80001") == ""
    assert crawl_mod.neighbor_address(" 2001:db8::1 ") == "2001:db8::1"


# ── The admin API ───────────────────────────────────────────────────────────


def test_settings_api(crawl_db, monkeypatch, request):
    woken: list[bool] = []
    monkeypatch.setattr(crawl_mod, "wake_discovery_crawl", lambda: woken.append(True))
    admin = admin_client(monkeypatch, request)
    reader = user_client(admin, "crawl-reader", features=["inventory"])
    assert reader.get("/api/admin/discovery-crawl").status_code == 403
    assert reader.put("/api/admin/discovery-crawl", json={}).status_code == 403

    body = {
        "enabled": True,
        "interval_hours": 12,
        "seed_hosts": ["SEED-SW", KNOWN],
        "seed_group_ids": [crawl_db["core"]],
        "max_hops": 3,
        "address_ranges": ["192.0.2.0/24", "2001:db8::/64"],
        "max_devices": 100,
    }
    saved = admin.put("/api/admin/discovery-crawl", json=body)
    assert saved.status_code == 200, saved.text
    config = saved.json()["config"]
    assert config["seed_host_ids"] == [crawl_db["seed"], crawl_db["known"]]
    assert [h["hostname"] for h in config["seed_hosts"]] == ["seed-sw", "known-sw"]
    assert state.DISCOVERY_CRAWL_CONFIG["max_hops"] == 3 and woken == [True]
    assert asyncio.run(db_module.get_auth_setting("discovery_crawl"))["interval_hours"] == 12

    assert admin.put("/api/admin/discovery-crawl", json={**body, "seed_hosts": ["ghost-sw"]}).status_code == 400
    assert admin.put("/api/admin/discovery-crawl", json={**body, "address_ranges": ["x"]}).status_code == 400
    assert admin.put("/api/admin/discovery-crawl", json={**body, "seed_group_ids": [999999]}).status_code == 404
    assert admin.put("/api/admin/discovery-crawl", json={**body, "max_hops": 0}).status_code == 422
    assert admin.get("/api/admin/discovery-crawl").json()["config"]["max_hops"] == 3


def test_run_now_and_review_api(crawl_db, monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    # Set after the app start, which loads the saved settings.
    monkeypatch.setattr(state, "SNMP_DISCOVERY_CONFIG", {"enabled": True, "version": "2c", "community": "crawl-test"})
    monkeypatch.setattr(state, "DISCOVERY_CRAWL_CONFIG", crawl_db["cfg"])
    monkeypatch.setattr(crawl_mod, "_default_walk", _fake_walk([]))
    reader = user_client(admin, "crawl-viewer", features=["inventory"], write_groups=[crawl_db["core"]])

    assert reader.post("/api/admin/discovery-crawl/run-now").status_code == 403
    started = admin.post("/api/admin/discovery-crawl/run-now")
    assert started.status_code == 202, started.text
    # The crawl runs in the background on the app's loop: wait for its summary.
    deadline = time.monotonic() + 20
    status: dict = {}
    while time.monotonic() < deadline:
        status = admin.get("/api/admin/discovery-crawl").json()["status"]
        if status.get("finished_at") and not status.get("running"):
            break
        time.sleep(0.05)
    assert status.get("ok") is True and status.get("found") == 3, status

    assert reader.get("/api/admin/discovery-crawl/finds").status_code == 403
    finds = admin.get("/api/admin/discovery-crawl/finds").json()["finds"]
    by_ip = {f["ip_address"]: f for f in finds}
    assert set(by_ip) == {NEAR, BEYOND_KNOWN, FAR}
    assert admin.get("/api/admin/discovery-crawl/finds", params={"status": "bogus"}).status_code == 400

    add = {"ids": [by_ip[NEAR]["id"]], "group_id": crawl_db["other"], "device_type": "cisco_ios"}
    assert reader.post("/api/admin/discovery-crawl/finds/add", json=add).status_code == 403
    assert admin.post("/api/admin/discovery-crawl/finds/add", json={**add, "group_id": 999999}).status_code == 404
    assert admin.post("/api/admin/discovery-crawl/finds/add", json={**add, "ids": [999999]}).status_code == 404
    added = admin.post("/api/admin/discovery-crawl/finds/add", json=add)
    assert added.status_code == 200, added.text
    assert added.json()["added"] == 1 and added.json()["not_added"] == []
    hosts = asyncio.run(db_module.get_hosts_for_group(crawl_db["other"]))
    new_host = next(h for h in hosts if h["ip_address"] == NEAR)
    assert new_host["hostname"] == "near-sw" and new_host["device_type"] == "cisco_ios"
    row = next(r for r in asyncio.run(db_module.list_discovery_crawl_finds("added")))
    assert row["ip_address"] == NEAR and row["added_host_id"] == new_host["id"]

    far = {"ids": [by_ip[FAR]["id"]]}
    assert reader.post("/api/admin/discovery-crawl/finds/dismiss", json=far).status_code == 403
    assert admin.post("/api/admin/discovery-crawl/finds/dismiss", json=far).json() == {"changed": 1}
    remaining = admin.get("/api/admin/discovery-crawl/finds").json()["finds"]
    assert [f["ip_address"] for f in remaining] == [BEYOND_KNOWN]
    assert admin.post("/api/admin/discovery-crawl/finds/restore", json=far).json() == {"changed": 1}
    all_rows = admin.get("/api/admin/discovery-crawl/finds", params={"status": "all"}).json()["finds"]
    assert len(all_rows) == 3


# ── CDP / LLDP parsing shared with topology discovery ───────────────────────


def test_parse_cdp_lldp_neighbors():
    walks = {
        snmp.CDP_DEVICE_ID_OID: {f"{snmp.CDP_DEVICE_ID_OID}.5.1": "edge-sw.example.com(FOC123)"},
        snmp.CDP_ADDRESS_OID: {f"{snmp.CDP_ADDRESS_OID}.5.1": socket.inet_aton("192.0.2.50")},
        snmp.CDP_PORT_OID: {f"{snmp.CDP_PORT_OID}.5.1": "Gi0/48"},
        snmp.CDP_PLATFORM_OID: {f"{snmp.CDP_PLATFORM_OID}.5.1": "cisco C9300"},
        snmp.LLDP_SYS_NAME_OID: {
            f"{snmp.LLDP_SYS_NAME_OID}.0.7.1": "ap-01",
            # The CDP neighbor again on the same port: listed once.
            f"{snmp.LLDP_SYS_NAME_OID}.0.5.2": "edge-sw.example.com",
        },
        snmp.LLDP_MAN_ADDR_OID: {f"{snmp.LLDP_MAN_ADDR_OID}.0.7.1.1.4.192.0.2.60": socket.inet_aton("192.0.2.60")},
    }
    neighbors = snmp.parse_cdp_lldp_neighbors(None, SEED, {"5": "Gi1/0/5", "7": "Gi1/0/7"}, walks)
    assert [(n["protocol"], n["remote_ip"], n["local_interface"]) for n in neighbors] == [
        ("cdp", "192.0.2.50", "Gi1/0/5"),
        ("lldp", "192.0.2.60", "Gi1/0/7"),
    ]
    assert neighbors[0]["remote_device_name"] == "edge-sw.example.com"


def test_walk_returns_none_when_nothing_answers(monkeypatch):
    async def silent(*args, **kwargs):
        return {}

    monkeypatch.setattr(snmp, "_snmp_walk", silent)
    assert asyncio.run(snmp.walk_cdp_lldp_neighbors(SEED, {"enabled": True, "community": "x"})) is None

    async def answers(ip, timeout_s, cfg, oid, **kwargs):
        if oid == snmp.IF_NAME_OID:
            return {f"{oid}.5": "Gi1/0/5"}
        if oid == snmp.CDP_DEVICE_ID_OID:
            return {f"{oid}.5.1": "edge-sw"}
        return {}

    monkeypatch.setattr(snmp, "_snmp_walk", answers)
    got = asyncio.run(snmp.walk_cdp_lldp_neighbors(SEED, {"enabled": True, "community": "x"}))
    assert got and got[0]["local_interface"] == "Gi1/0/5" and got[0]["source_host_id"] is None
