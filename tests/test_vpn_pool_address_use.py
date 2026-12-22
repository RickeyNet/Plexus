"""VPN pool addresses in use: what Appgate, FMC, Panorama and Meraki
collections feed IPAM (the lease feed).

The connected remote access users' tunnel addresses become the leases, and
the VPN address pools the scopes, of each source's collection-fed IPAM DHCP
server. Built from each vendor's sample (``sample.py``) or a hand-made raw
dict, no SDK, no network: the shared pure helpers
(``netcontrol.integrations.address_use``), each vendor's ``address_use``,
then the store (``netcontrol.routes.lease_feed``) into a real database and,
through a source build, what IPAM and the DHCP pool monitoring make of it.
Cato's part of the feed: ``tests/test_cato_address_use.py``.

Every name and address below is invented test data.
"""

from __future__ import annotations

import asyncio
import ipaddress

import netcontrol.routes.meraki_topology as routes_module
import pytest
import routes.database as db_module
from netcontrol.integrations import address_use as shared
from netcontrol.integrations.appgate import address_use as appgate_use
from netcontrol.integrations.appgate.normalize import COLLECTIVE_NODE_ID, build_snapshot as build_appgate
from netcontrol.integrations.appgate.sample import build_sample_raw as appgate_raw
from netcontrol.integrations.dhcp_pools import holding_addresses
from netcontrol.integrations.fmc import address_use as fmc_use
from netcontrol.integrations.fmc.normalize import FMC_NODE_ID, build_snapshot as build_fmc
from netcontrol.integrations.fmc.sample import build_sample_raw as fmc_raw
from netcontrol.integrations.meraki import address_use as meraki_use
from netcontrol.integrations.meraki.normalize import build_snapshot as build_meraki
from netcontrol.integrations.meraki.sample import build_sample_raw as meraki_raw
from netcontrol.integrations.panorama import address_use as panorama_use
from netcontrol.integrations.panorama.normalize import PANORAMA_NODE_ID, build_snapshot as build_panorama
from netcontrol.integrations.panorama.sample import build_sample_raw as panorama_raw
from netcontrol.routes import lease_feed, state
from netcontrol.routes.dhcp_adapters import LEASE_FEED_PROVIDERS, is_collection_fed
from netcontrol.routes.lease_feed import SECTION_ADDRESS_USE, store_address_use

from mcp_helpers import CsrfClient, admin_client

# ── Shared: pool tables, leases, scopes ──────────────────────────────────────


def _table(title: str, columns: list[str], rows: list[list[str]]) -> dict:
    return {"title": title, "kind": "table", "columns": columns, "rows": rows}


def test_every_vpn_pool_table_is_read_by_column_name():
    snapshot = {
        "sites": [
            {
                "id": "s1",
                "name": "Edge pair",
                "sections": [
                    _table(
                        "VPN address pools",
                        ["Subnet", "Pool", "Range", "Gateways"],
                        [["192.0.2.0/24", "Staff", "192.0.2.10-192.0.2.200", "gw-1"], ["not a network", "x", "", ""]],
                    )
                ],
            },
            {"id": "s2", "name": "Other", "sections": [_table("Something else", ["Subnet"], [["198.51.100.0/24"]])]},
        ],
        "nodes": [
            {
                "id": "cloud",
                "kind": "cloud",
                "site": "c1",
                "sections": [
                    _table(
                        "VPN address pools",
                        ["Subnet", "Name"],
                        [["198.51.100.0/25", "Remote"], ["192.0.2.0/24", "Listed twice"]],
                    )
                ],
            },
            # Only a site's and a cloud node's tables are IPAM's VPN pools.
            {
                "id": "fw",
                "kind": "appliance",
                "site": "s1",
                "sections": [_table("VPN address pools", ["Subnet", "Name"], [["203.0.113.0/24", "Ignored"]])],
            },
        ],
    }
    assert shared.vpn_pools(snapshot) == [
        {
            "cidr": "192.0.2.0/24",
            "name": "Staff",
            "range": "192.0.2.10-192.0.2.200",
            "site_id": "s1",
            "site": "Edge pair",
        },
        {"cidr": "198.51.100.0/25", "name": "Remote", "range": "", "site_id": "c1", "site": ""},
    ]
    # One node's table only (Cato's Cloud), whatever its kind.
    assert [p["cidr"] for p in shared.vpn_pools(snapshot, node_id="fw")] == ["203.0.113.0/24"]
    assert shared.vpn_pools({}) == []


def _span(scope: dict) -> tuple:
    keys = ("subnet", "range_start", "range_end", "total_addresses", "used_addresses", "free_addresses")
    return tuple(scope[k] for k in keys)


def test_a_pool_scope_is_its_range_inside_its_network_else_its_usable_addresses():
    taken = holding_addresses([{"address": a, "state": "active"} for a in ("192.0.2.5", "192.0.2.20")])

    def pool(cidr: str, rng: str = "", site: str = "") -> dict:
        return {"cidr": cidr, "name": "P", "range": rng, "site_id": "", "site": site}

    scopes = shared.pool_scopes(
        [
            pool("192.0.2.0/24", "192.0.2.10-192.0.2.200", site="Edge pair"),
            pool("198.51.100.0/24"),
            # A range text that is a network, or holds none of the network: its usable addresses.
            pool("203.0.113.0/26", "203.0.113.0/26"),
            pool("203.0.113.64/26", "198.51.100.1-198.51.100.9"),
            # IPv6, and past MAX_POOL_SIZE: listed in IPAM, no scope.
            pool("2001:db8::/64"),
            pool("10.0.0.0/7"),
        ],
        taken,
    )
    assert [_span(s) for s in scopes] == [
        ("192.0.2.0/24", "192.0.2.10", "192.0.2.200", 191, 1, 190),
        ("198.51.100.0/24", "198.51.100.1", "198.51.100.254", 254, 0, 254),
        ("203.0.113.0/26", "203.0.113.1", "203.0.113.62", 62, 0, 62),
        ("203.0.113.64/26", "203.0.113.65", "203.0.113.126", 62, 0, 62),
    ]
    assert scopes[0]["name"] == "VPN pool P" and scopes[0]["external_id"] == "pool:192.0.2.0/24"
    assert scopes[0]["metadata"] == {"kind": "vpn_pool", "pool": "P", "site": "Edge pair"}
    assert scopes[1]["metadata"] == {"kind": "vpn_pool", "pool": "P"}


def test_remote_user_leases_keep_an_address_outside_every_pool_unless_told_not_to():
    networks = shared.by_specificity([("192.0.2.0/24", "Wide"), ("192.0.2.0/26", "Narrow")])
    users = [
        {"address": "192.0.2.10", "name": "alex", "user_id": "u1", "device": "LT-ALEX", "metadata": {"site": "A"}},
        # The first user of an address wins.
        {"address": "192.0.2.10", "name": "late"},
        {"address": "192.0.2.100", "email": "dana@example.com"},
        {"address": "203.0.113.7", "name": "relay-user", "mac": "00-00-5E-00-53-01"},
        {"address": "not an address", "name": "nobody"},
    ]
    leases: dict[str, dict] = {}
    assert shared.remote_user_leases(users, networks, leases) == (2, 1)
    alex = leases["192.0.2.10"]
    assert (alex["state"], alex["scope_subnet"], alex["hostname"], alex["client_id"]) == (
        "active",
        "192.0.2.0/26",
        "LT-ALEX",
        "alex",
    )
    assert alex["metadata"] == {"source": "remote_user", "user_id": "u1", "site": "A", "pool": "Narrow"}
    # No device: named after the user; no name: the email.
    assert (leases["192.0.2.100"]["hostname"], leases["192.0.2.100"]["client_id"]) == (
        "dana@example.com",
        "dana@example.com",
    )
    relay = leases["203.0.113.7"]
    assert (relay["scope_subnet"], relay["mac_address"], relay["metadata"]["pool"]) == ("", "00:00:5e:00:53:01", "")
    only_pooled: dict[str, dict] = {}
    assert shared.remote_user_leases(users, networks, only_pooled, in_pool_only=True) == (2, 0)
    assert "203.0.113.7" not in only_pooled


def _leases(found: dict) -> dict[str, dict]:
    return {lease["address"]: lease for lease in found["leases"]}


def _scopes(found: dict) -> dict[str, dict]:
    return {scope["name"]: scope for scope in found["scopes"]}


# ── Appgate SDP: the tunIPv4 / tunIPv6 claims ────────────────────────────────


def _appgate(raw: dict | None = None) -> dict | None:
    raw = raw or appgate_raw()
    return appgate_use.address_use(raw, build_appgate(raw))


def test_appgate_connected_sessions_hold_their_tunnel_addresses():
    raw = appgate_raw()
    # Dana's session was also given an IPv6 tunnel address: no IPv6 pool is
    # listed, so it is in use outside every pool.
    dana = raw["sessions"][0]["distinguishedName"]
    raw["session_details"][dana]["data"]["appgate-gw-hq-1"]["systemClaims"]["tunIPv6"] = "2001:db8:253::11"
    found = _appgate(raw)
    assert found is not None
    leases = _leases(found)
    assert sorted(leases) == ["10.253.0.11", "10.253.0.12", "10.253.0.13", "10.253.0.14", "2001:db8:253::11"]
    lease = leases["10.253.0.11"]
    assert (lease["state"], lease["scope_subnet"], lease["hostname"], lease["client_id"]) == (
        "active",
        "10.253.0.0/22",
        "DANA-LT14",
        "dana.reyes",
    )
    assert lease["metadata"] == {"source": "remote_user", "user_id": "Okta SAML/dana.reyes", "pool": "Client pool v4"}
    assert leases["2001:db8:253::11"]["scope_subnet"] == ""
    # The IP pool's range, filled by the four IPv4 tunnels.
    assert _span(_scopes(found)["VPN pool Client pool v4"]) == (
        "10.253.0.0/22",
        "10.253.0.1",
        "10.253.3.254",
        1022,
        4,
        1018,
    )
    assert found["counts"] == {"remote_users": 5, "in_pools": 4, "outside_pools": 1, "vpn_pools": 1}
    (panel,) = found["panels"]
    assert panel["node_id"] == COLLECTIVE_NODE_ID
    assert dict(panel["rows"])["In no listed VPN pool"] == 1
    assert appgate_use.source_key(raw, {}) == "appgate:0c011ec7-0001-4000-8000-00000000acde"


def test_appgate_stores_nothing_without_the_active_sessions_and_their_details():
    raw = appgate_raw()
    # An older Controller's on-boarded devices say nothing of connections.
    raw["sessions_source"] = "on-boarded-devices"
    assert _appgate(raw) is None
    raw = appgate_raw()
    raw["sessions"] = None
    assert _appgate(raw) is None
    # Connected users whose access details (the tunnel addresses) were not read.
    raw = appgate_raw()
    raw["session_details"] = None
    assert _appgate(raw) is None
    # Nobody connected: the pool is tracked, empty.
    raw = appgate_raw()
    raw["sessions"], raw["session_details"] = [], None
    found = _appgate(raw)
    assert found is not None and found["leases"] == []
    assert [_span(s)[4] for s in found["scopes"]] == [0]


# ── Cisco FMC: the sessions' assigned addresses ──────────────────────────────


def _fmc(raw: dict) -> dict | None:
    return fmc_use.address_use(raw, build_fmc(raw))


def test_fmc_sessions_hold_their_assigned_addresses():
    raw = fmc_raw()
    raw["sessions"][0]["assignedIpv6"] = "2001:db8:220::14"
    # The CLI says "none" for a session without IPv6.
    raw["sessions"][1]["assignedIpv6"] = "none"
    # An address RADIUS assigned outside every pool is still in use.
    raw["sessions"][3]["assignedIpv4Address"] = "203.0.113.50"
    found = _fmc(raw)
    assert found is not None
    leases = _leases(found)
    assert sorted(leases) == ["10.220.0.14", "10.220.0.21", "10.220.1.3", "2001:db8:220::14", "203.0.113.50"]
    dana = leases["10.220.0.14"]
    assert (dana["scope_subnet"], dana["hostname"], dana["client_id"]) == ("10.220.0.0/22", "dana.reyes", "dana.reyes")
    assert dana["metadata"] == {
        "source": "remote_user",
        "user_id": "",
        "headend": "ftdv-ravpn-1",
        "pool": "RAVPN-Pool-Employees",
    }
    assert leases["203.0.113.50"]["scope_subnet"] == "" and leases["2001:db8:220::14"]["scope_subnet"] == ""
    scopes = _scopes(found)
    # Each pool's ipAddressRange inside its network.
    assert _span(scopes["VPN pool RAVPN-Pool-Employees"]) == (
        "10.220.0.0/22",
        "10.220.0.1",
        "10.220.3.254",
        1022,
        3,
        1019,
    )
    assert _span(scopes["VPN pool RAVPN-Pool-Contractors"])[3:5] == (254, 0)
    assert found["counts"] == {"remote_users": 5, "in_pools": 3, "outside_pools": 2, "vpn_pools": 2}
    assert found["panels"][0]["node_id"] == FMC_NODE_ID
    assert fmc_use.source_key(raw, {}) == f"fmc:10.210.2.25/{raw['fmc']['domain_uuid']}"


def test_fmc_stores_nothing_when_the_sessions_were_not_read():
    raw = fmc_raw()
    raw["sessions"] = None
    assert _fmc(raw) is None
    # Read, nobody connected: the pools are tracked, empty.
    raw["sessions"] = []
    found = _fmc(raw)
    assert found is not None and found["leases"] == [] and len(found["scopes"]) == 2


# ── Palo Alto Panorama: GlobalProtect virtual IPs ────────────────────────────


def _panorama(raw: dict) -> dict | None:
    return panorama_use.address_use(raw, build_panorama(raw))


def _gp_serial(raw: dict) -> str:
    return next(serial for serial, found in raw["state"].items() if found.get("gp_users"))


def test_globalprotect_users_hold_their_virtual_ips():
    raw = panorama_raw()
    found = _panorama(raw)
    assert found is not None
    leases = _leases(found)
    assert sorted(leases) == ["10.252.0.11", "10.252.0.12", "10.252.1.7"]
    alex = leases["10.252.0.11"]
    assert (alex["scope_subnet"], alex["hostname"], alex["client_id"]) == ("10.252.0.0/22", "LT-AKIM", "corp\\alex.kim")
    assert alex["metadata"]["source"] == "remote_user" and alex["metadata"]["pool"] == "10.252.0.0/22"
    (scope,) = found["scopes"]
    assert _span(scope) == ("10.252.0.0/22", "10.252.0.1", "10.252.3.254", 1022, 3, 1019)
    assert found["panels"][0]["node_id"] == PANORAMA_NODE_ID
    assert panorama_use.source_key(raw, {}) == "panorama:000710000301"


def test_a_firewall_whose_users_were_not_read_adds_no_lease_and_no_scope():
    raw = panorama_raw()
    raw["state"][_gp_serial(raw)].pop("gp_users")
    found = _panorama(raw)
    # Other firewalls were read; the gateway's pool use is not known.
    assert found is not None and found["leases"] == [] and found["scopes"] == []
    for found_state in raw["state"].values():
        found_state.pop("gp_users", None)
    assert _panorama(raw) is None


# ── Meraki: online clients inside an MX's client VPN pool ────────────────────


def _client(ip: str, *, status: str = "Online", user: str = "", description: str = "", mac: str = "") -> dict:
    return {"ip": ip, "status": status, "user": user, "description": description, "mac": mac, "id": f"k{ip[-2:]}"}


def _meraki_raw() -> dict:
    raw = meraki_raw()
    hq, atlanta = raw["networks_detail"]["N_1000"], raw["networks_detail"]["N_1002"]
    # A client VPN pool of each: a local network that is no VLAN or route.
    hq["site_to_site_vpn"]["subnets"].append({"localSubnet": "192.0.2.0/24", "useVpn": True})
    atlanta["site_to_site_vpn"]["subnets"].append({"localSubnet": "198.51.100.0/25", "useVpn": False})
    hq["clients"] += [
        _client("192.0.2.10", user="alex@example.com", description="LT-ALEX", mac="00:00:5e:00:53:0a"),
        _client("192.0.2.12", description="phone-12"),
        _client("192.0.2.11", status="Offline", user="dana@example.com"),
    ]
    # Atlanta's clients were not read: its pool's use is not known.
    atlanta.pop("clients")
    return raw


def _meraki(raw: dict) -> dict | None:
    return meraki_use.address_use(raw, build_meraki(raw))


def test_meraki_online_clients_inside_a_client_vpn_pool_hold_their_addresses():
    found = _meraki(_meraki_raw())
    assert found is not None
    leases = _leases(found)
    # The LAN clients are not in a client VPN pool; the offline one holds nothing.
    assert sorted(leases) == ["192.0.2.10", "192.0.2.12"]
    alex = leases["192.0.2.10"]
    assert (alex["scope_subnet"], alex["hostname"], alex["client_id"], alex["mac_address"]) == (
        "192.0.2.0/24",
        "LT-ALEX",
        "alex@example.com",
        "00:00:5e:00:53:0a",
    )
    assert alex["metadata"] == {
        "source": "remote_user",
        "user_id": "k10",
        "network": "HQ-DataCenter",
        "pool": "Client VPN",
    }
    # No user: named after the description.
    assert leases["192.0.2.12"]["client_id"] == "phone-12"
    (scope,) = found["scopes"]
    assert _span(scope) == ("192.0.2.0/24", "192.0.2.1", "192.0.2.254", 254, 2, 252)
    (panel,) = found["panels"]
    assert panel == {
        "site_id": "N_1000",
        "rows": [("Online clients in a client VPN pool", 2), ("Client VPN pools tracked", 1)],
    }
    assert meraki_use.source_key({}, {"org": {"id": "4242"}}) == "meraki:4242"


def test_meraki_stores_nothing_without_a_client_vpn_pool_whose_clients_were_read():
    assert _meraki(meraki_raw()) is None
    raw = _meraki_raw()
    raw["networks_detail"]["N_1000"].pop("clients")
    assert _meraki(raw) is None


# ── Stored: each source's IPAM DHCP server ───────────────────────────────────


def test_every_feed_is_a_collection_fed_provider_and_no_other_is():
    # Two lists name the lease feed's providers: they must agree, or a fed
    # server could be synced or added by hand.
    assert set(lease_feed.FEEDS) == set(LEASE_FEED_PROVIDERS)
    assert all(is_collection_fed(provider) and feed.provider == provider for provider, feed in lease_feed.FEEDS.items())


@pytest.fixture
def feed_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-vpn-pools")
    monkeypatch.setattr(state, "MONITORING_CONFIG", {**state.MONITORING_CONFIG, "collect_dhcp_pools": True})
    asyncio.run(db_module.init_db())


def _section(items: list[dict], item_id: str) -> dict[str, object]:
    item = next(i for i in items if i["id"] == item_id)
    (section,) = [s for s in item["sections"] if s["title"] == SECTION_ADDRESS_USE]
    return dict(section["rows"])


async def _server(provider: str) -> dict:
    (server,) = [s for s in await db_module.list_dhcp_servers() if s["provider"] == provider]
    return server


def test_each_vendors_collection_replaces_its_servers_leases_and_scopes(feed_db):
    cases = [
        (lease_feed.APPGATE, appgate_raw(), build_appgate, "Edge SDP", ("nodes", COLLECTIVE_NODE_ID), 4, 1),
        (lease_feed.FMC, fmc_raw(), build_fmc, "Edge FMC", ("nodes", FMC_NODE_ID), 4, 2),
        (lease_feed.PANORAMA, panorama_raw(), build_panorama, "Edge Panorama", ("nodes", PANORAMA_NODE_ID), 3, 1),
        (lease_feed.MERAKI, _meraki_raw(), build_meraki, "Edge Meraki", ("sites", "N_1000"), 2, 1),
    ]

    async def _go():
        for feed, raw, build, name, (where, holder_id), leases, scopes in cases:
            snapshot = build(raw)
            result = await store_address_use(feed, raw, snapshot, name=name)
            server = await _server(feed.provider)
            assert server["name"] == f"{name} ({feed.label})" and server["base_url"] == feed.key(raw, snapshot)
            assert server["base_url"].startswith(f"{feed.provider}:") and is_collection_fed(server["provider"])
            assert result == {"leases_stored": leases, "scopes_stored": scopes, "dhcp_server_id": server["id"]}
            stored = await db_module.list_dhcp_leases(server_id=server["id"])
            assert len(stored) == leases and {lease["client_id"] for lease in stored} != {""}
            # The scopes are DHCP pools of the server, labelled by vendor.
            pools = await db_module.list_dhcp_pools(source_ref=f"dhcp_server:{server['id']}")
            assert len(pools) == scopes and {p["source"] for p in pools} == {feed.provider}
            section = _section(snapshot[where], holder_id)
            assert section["IPAM DHCP server"] == (
                f"{leases} addresses and {scopes} ranges in DHCP server '{name} ({feed.label})'"
            )
            assert section["Source"] == feed.source

    asyncio.run(_go())


def test_a_collection_that_did_not_read_the_users_keeps_the_stored_leases(feed_db):
    async def _go():
        raw = appgate_raw()
        await store_address_use(lease_feed.APPGATE, raw, build_appgate(raw))
        server = await _server("appgate")
        raw["session_details"] = None
        snapshot = build_appgate(raw)
        assert await store_address_use(lease_feed.APPGATE, raw, snapshot) is None
        assert len(await db_module.list_dhcp_leases(server_id=server["id"])) == 4
        collective = next(n for n in snapshot["nodes"] if n["id"] == COLLECTIVE_NODE_ID)
        assert not any(s["title"] == SECTION_ADDRESS_USE for s in collective["sections"])

        # A disabled server keeps the last collection's leases.
        await db_module.update_dhcp_server(int(server["id"]), enabled=False)
        raw = appgate_raw()
        raw["sessions"], raw["session_details"] = [], None
        snapshot = build_appgate(raw)
        result = await store_address_use(lease_feed.APPGATE, raw, snapshot)
        assert result is not None and result["leases_stored"] is None
        assert _section(snapshot["nodes"], COLLECTIVE_NODE_ID)["IPAM DHCP server"] == (
            "Not stored: DHCP server 'Acme Appgate (Appgate SDP)' is disabled in IPAM"
        )
        assert len(await db_module.list_dhcp_leases(server_id=server["id"])) == 4

        # A collection naming no source stores nothing, and says so.
        raw = fmc_raw()
        raw["fmc"]["url"] = ""
        snapshot = build_fmc(raw)
        result = await store_address_use(lease_feed.FMC, raw, snapshot)
        assert result == {"leases_stored": None, "scopes_stored": None, "dhcp_server_id": None}
        assert _section(snapshot["nodes"], FMC_NODE_ID)["IPAM DHCP server"] == "Not stored: the collection names no FMC"

        # A provider without a feed (an OPNsense firewall stores its own leases).
        await lease_feed.after_collection("opnsense", {}, {}, {"id": 1, "name": "fw"})
        assert {s["provider"] for s in await db_module.list_dhcp_servers()} == {"appgate"}

    asyncio.run(_go())


# ── Through the build: IPAM counts the tunnel addresses ──────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    routes_module._SNAPSHOT_CACHE.clear()
    return admin_client(monkeypatch, request)


def test_a_build_feeds_ipam_the_tunnel_addresses(admin, monkeypatch):
    async def _fake_collect(org, _password, _options, _progress):
        raw = appgate_raw()
        raw["collective"]["name"] = org["name"]
        return raw

    monkeypatch.setattr(routes_module, "_collect_appgate", _fake_collect)
    body = {
        "name": "Demo SDP",
        "provider": "appgate",
        "base_url": "https://sdp.example.com:8443",
        "api_key": "k",
        "options": {"username": "plexus"},
    }
    org = admin.post("/api/sources", json=body).json()["org"]
    started = admin.post(f"/api/sources/{org['id']}/build")
    assert started.status_code == 202, started.text
    job: dict = {}
    for _ in range(300):
        job = admin.get(f"/api/sources/builds/{started.json()['job_id']}").json()
        if job["status"] != "running":
            break
    assert job["status"] in ("completed", "partial"), job

    (server,) = [s for s in admin.get("/api/dhcp/servers").json()["servers"] if s["provider"] == "appgate"]
    assert server["name"] == "Demo SDP (Appgate SDP)" and (server["lease_count"], server["scope_count"]) == (4, 1)
    refused = admin.post(f"/api/dhcp/servers/{server['id']}/sync")
    assert refused.status_code == 409 and "collection_fed" in refused.text

    # The pool counts the tunnel addresses as seen in use.
    subnets = {(s["subnet"], s["vrf_name"] or ""): s for s in admin.get("/api/ipam/overview").json()["subnets"]}
    assert subnets[("10.253.0.0/22", "")]["seen_address_count"] == 4
    detail = admin.get("/api/ipam/subnets/10.253.0.0/22").json()
    seen = {row["ip_address"]: row for row in detail["allocations"] if row["source_type"] == "seen"}
    assert set(seen) == {str(ipaddress.ip_address("10.253.0.11") + i) for i in range(4)}
    # Each names its holder: the drill-down reads "Appgate SDP remote user <user>".
    holders = [row["lease"] for row in seen.values()]
    assert {(h["provider"], h["source"], h["server_name"]) for h in holders} == {
        ("appgate", "remote_user", "Demo SDP (Appgate SDP)")
    }
    assert all(h["client_id"] for h in holders)

    # The DHCP pool monitoring tracks the IP pool, labelled by vendor.
    pools = [p for p in admin.get("/api/monitoring/dhcp-pools").json()["pools"] if p["source"] == "appgate"]
    assert [(p["source_label"], p["size"], p["used"]) for p in pools] == [("Appgate SDP", 1022, 4)]

    data = admin.get(f"/api/sources/snapshots/{job['result']['snapshot_id']}/data").json()
    assert _section(data["nodes"], COLLECTIVE_NODE_ID)["IPAM DHCP server"].startswith("4 addresses and 1 ranges")
