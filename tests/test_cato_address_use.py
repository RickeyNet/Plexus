"""Cato addresses in use: what one collection feeds IPAM.

The connected remote users' VPN IPs inside a VPN pool, the SDP static IP
allocations and the sites' known and static hosts become the leases, and the
sites' own DHCP ranges and the VPN pools the scopes, of the account's
collection-fed IPAM DHCP server (provider ``cato``). Built from the sample
account (``netcontrol.integrations.cato.sample``), no SDK, no network: the
pure ``address_use``, then the store into a real database
(``netcontrol.routes.lease_feed``, feed ``CATO``) and what IPAM, the DHCP servers API
and the DHCP pool monitoring make of it.

Every name, address and MAC below is invented test data.
"""

from __future__ import annotations

import asyncio

import netcontrol.routes.meraki_topology as routes_module
import pytest
import routes.database as db_module
from netcontrol.integrations.cato.address_use import ACTIVE_WITHIN_SECONDS, address_use, source_key, vpn_pools
from netcontrol.integrations.cato.normalize import CLOUD_NODE_ID, build_snapshot
from netcontrol.integrations.cato.sample import build_sample_raw
from netcontrol.routes import state
from netcontrol.routes.lease_feed import CATO, SECTION_ADDRESS_USE, store_address_use

from mcp_helpers import CsrfClient, admin_client

# ── Pure: leases and scopes of one collection ────────────────────────────────


def _use(raw: dict) -> dict:
    return address_use(raw, build_snapshot(raw))


def _leases(found: dict) -> dict[str, dict]:
    return {lease["address"]: lease for lease in found["leases"]}


def _scopes(found: dict) -> dict[str, dict]:
    return {scope["name"]: scope for scope in found["scopes"]}


def _span(scope: dict) -> tuple:
    keys = ("subnet", "range_start", "range_end", "total_addresses", "used_addresses", "free_addresses")
    return tuple(scope[k] for k in keys)


def test_the_vpn_pools_are_read_from_the_cato_cloud_table():
    assert vpn_pools(build_snapshot(build_sample_raw())) == [
        ("10.89.0.0/24", "SDP-Engineering"),
        ("10.88.0.0/16", "Default range"),
    ]
    assert vpn_pools({"nodes": []}) == []


def test_the_sample_accounts_leases():
    found = _use(build_sample_raw())
    leases = _leases(found)
    dana = leases["10.88.0.11"]
    assert (dana["state"], dana["scope_subnet"], dana["hostname"], dana["client_id"]) == (
        "active",
        "10.88.0.0/16",
        "LT-DANA",
        "Dana Reyes",
    )
    assert dana["metadata"] == {"source": "remote_user", "user_id": "9001", "pop": "New York", "pool": "Default range"}
    # Lee's SDP static IP is held by his connected client: one lease, his.
    assert leases["10.88.0.14"]["metadata"]["source"] == "remote_user"
    laptop = leases["10.50.20.101"]
    assert (laptop["state"], laptop["scope_subnet"], laptop["mac_address"], laptop["hostname"]) == (
        "active",
        "10.50.20.0/24",
        "3c:22:fb:01:01:01",
        "HQ-LT-0101",
    )
    # Expires 17400 s after the collection; the 8 h lease started 8 h before.
    assert (laptop["starts_at"], laptop["ends_at"]) == ("2026-10-01T09:50:00+00:00", "2026-10-01T17:50:00+00:00")
    assert laptop["metadata"]["site"] == "HQ-DataCenter" and laptop["metadata"]["allocation"] == "DYNAMIC"
    # The reserved domain controller and the static printers hold theirs for good.
    assert (leases["10.50.10.10"]["state"], leases["10.50.10.10"]["ends_at"]) == ("static", "")
    printer = leases["10.50.20.20"]
    assert (printer["state"], printer["scope_subnet"], printer["hostname"], printer["metadata"]["source"]) == (
        "static",
        "10.50.20.0/24",
        "printer-hq",
        "static_host",
    )
    assert found["counts"] == {
        "remote_users": 4,
        "outside_pools": 0,
        "static_allocations": 0,
        "known_hosts": 4,
        "static_hosts": 2,
        "site_ranges": 3,
        "vpn_pools": 2,
    }


def test_the_sample_accounts_scopes():
    scopes = _scopes(_use(build_sample_raw()))
    # No scope for Guest Wi-Fi (account default), Servers (relay), the
    # Native ranges and AWS (DHCP disabled): Plexus does not know their range.
    assert sorted(scopes) == [
        "Branch-Denver Users",
        "Branch-Madison Users",
        "HQ-DataCenter Users",
        "VPN pool Default range",
        "VPN pool SDP-Engineering",
    ]
    hq = scopes["HQ-DataCenter Users"]
    # The two laptops; the printer's .20 is outside the range.
    assert _span(hq) == ("10.50.20.0/24", "10.50.20.100", "10.50.20.250", 151, 2, 149)
    assert hq["metadata"] == {
        "kind": "site_range",
        "site": "HQ-DataCenter",
        "site_id": "1001",
        "range": "Users",
        "vlan": 20,
    }
    assert scopes["Branch-Madison Users"]["used_addresses"] == 1
    assert scopes["Branch-Denver Users"]["used_addresses"] == 0
    # A pool's usable addresses, filled by the connected users.
    assert _span(scopes["VPN pool Default range"]) == ("10.88.0.0/16", "10.88.0.1", "10.88.255.254", 65534, 4, 65530)
    assert _span(scopes["VPN pool SDP-Engineering"]) == ("10.89.0.0/24", "10.89.0.1", "10.89.0.254", 254, 0, 254)


def _host(ip: str, allocation: str, **fields) -> dict:
    return {
        "ip": ip,
        "macAddress": "00:00:5e:00:53:" + ip.rsplit(".", 1)[-1][-2:].zfill(2),
        "hostName": f"den-{ip.rsplit('.', 1)[-1]}",
        "ipAllocationType": allocation,
        "dhcpRange": "10.61.20.0/24",
        "networkRange": {"name": "Users", "subnet": "10.61.20.0/24"},
        "leaseTimeSeconds": None,
        "expiresInSeconds": None,
        "lastActivitySeconds": None,
        **fields,
    }


def test_known_hosts_count_by_their_allocation_type():
    raw = build_sample_raw()
    raw["site_config"]["sites"]["1003"]["known_hosts"] = [
        _host("10.61.20.51", "DYNAMIC", leaseTimeSeconds=3600, expiresInSeconds=600),
        _host("10.61.20.52", "DYNAMIC", expiresInSeconds=0),
        _host("10.61.20.53", "RESERVED"),
        _host("10.61.20.54", "NA", lastActivitySeconds=3600),
        _host("10.61.20.55", "UNKNOWN", lastActivitySeconds=ACTIVE_WITHIN_SECONDS + 1),
        _host("10.61.20.56", "NA"),
        _host("", "DYNAMIC"),
    ]
    found = _use(raw)
    leases = _leases(found)
    denver = {address: lease["state"] for address, lease in leases.items() if address.startswith("10.61.20.")}
    # Seen within IPAM's window or given out by DHCP: in use; the rest left out.
    assert denver == {
        "10.61.20.51": "active",
        "10.61.20.52": "expired",
        "10.61.20.53": "static",
        "10.61.20.54": "active",
    }
    assert leases["10.61.20.51"]["ends_at"] == "2026-10-01T13:10:00+00:00"
    assert leases["10.61.20.51"]["starts_at"] == "2026-10-01T12:10:00+00:00"
    assert leases["10.61.20.54"]["ends_at"] == "" and leases["10.61.20.54"]["starts_at"] == ""
    # An expired lease does not hold its address.
    assert _scopes(found)["Branch-Denver Users"]["used_addresses"] == 3


def test_a_range_is_a_scope_only_when_cato_hands_it_out_and_its_hosts_were_read():
    raw = build_sample_raw()
    sites = raw["site_config"]["sites"]
    denver = next(r for r in sites["1003"]["ranges"] if r["name"] == "Users")
    denver["dhcpSettings"] = {**denver["dhcpSettings"], "dhcpType": "DHCP_RELAY"}
    # Madison's known hosts were not read: its range's use is not known.
    sites["1002"].pop("known_hosts")
    found = _use(raw)
    names = set(_scopes(found))
    assert "Branch-Denver Users" not in names and "Branch-Madison Users" not in names
    assert "HQ-DataCenter Users" in names
    # Madison's static printer is still an address in use.
    assert _leases(found)["10.60.20.20"]["state"] == "static"
    # A range text that names no IPv4 range is no scope either.
    hq = next(r for r in sites["1001"]["ranges"] if r["name"] == "Users")
    hq["dhcpSettings"] = {**hq["dhcpSettings"], "ipRange": "10.50.20.250-10.50.20.100"}
    assert "HQ-DataCenter Users" not in _scopes(_use(raw))


def test_users_outside_every_known_pool_are_not_stored():
    raw = build_sample_raw()
    # Cato's default range assumed: the users' 10.88.0.x is in no known pool.
    raw["options"] = {**raw["options"], "default_user_range": ""}
    found = _use(raw)
    leases = _leases(found)
    assert not {"10.88.0.11", "10.88.0.12", "10.88.0.13"} & set(leases)
    # Lee's address is his SDP static IP: stored from the policy.
    lee = leases["10.88.0.14"]
    assert (lee["state"], lee["scope_subnet"], lee["hostname"], lee["client_id"]) == (
        "static",
        "",
        "Lee Park",
        "Lee Park",
    )
    assert lee["metadata"] == {"source": "static_ip_allocation", "rule": "Lee fixed address", "pool": ""}
    assert (found["counts"]["remote_users"], found["counts"]["outside_pools"]) == (0, 3)
    assert found["counts"]["static_allocations"] == 1
    assumed = _scopes(found)["VPN pool Default range (assumed)"]
    assert _span(assumed)[:5] == ("10.41.0.0/16", "10.41.0.1", "10.41.255.254", 65534, 0)


def test_vpn_pools_are_scopes_only_with_the_users_and_up_to_the_size_cap():
    raw = build_sample_raw()
    # A /7 is past MAX_POOL_SIZE: listed in IPAM, no scope.
    raw["options"] = {**raw["options"], "default_user_range": "10.0.0.0/7, 10.88.0.0/16"}
    found = _use(raw)
    pools = sorted(s["subnet"] for s in found["scopes"] if s["metadata"]["kind"] == "vpn_pool")
    assert pools == ["10.88.0.0/16", "10.89.0.0/24"]
    # The most specific pool holds a user.
    assert _leases(found)["10.88.0.11"]["scope_subnet"] == "10.88.0.0/16"
    # Users not collected: no pool is a scope, no user a lease; the static
    # IP allocation is a policy, read without them.
    raw["options"] = {**raw["options"], "include_users": False}
    found = _use(raw)
    assert not any(s["metadata"]["kind"] == "vpn_pool" for s in found["scopes"])
    assert not any(lease["metadata"]["source"] == "remote_user" for lease in found["leases"])
    assert _leases(found)["10.88.0.14"]["state"] == "static"


def test_nothing_to_store_without_users_or_site_configuration():
    raw = build_sample_raw()
    raw["options"] = {**raw["options"], "include_users": False}
    raw["site_config"] = None
    assert _use(raw) is None
    # Asked for but refused: not collected either.
    raw["options"] = {**raw["options"], "include_users": True}
    raw["errors"] = [{"scope": "account", "path": "accountSnapshot.users", "status": 403, "message": "denied"}]
    assert _use(raw) is None


# ── Stored: the account's IPAM DHCP server ───────────────────────────────────


@pytest.fixture
def cato_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-cato-ipam")
    monkeypatch.setattr(state, "MONITORING_CONFIG", {**state.MONITORING_CONFIG, "collect_dhcp_pools": True})
    asyncio.run(db_module.init_db())


def _section(snapshot: dict, title: str) -> dict[str, object]:
    cloud = next(n for n in snapshot["nodes"] if n["id"] == CLOUD_NODE_ID)
    (section,) = [s for s in cloud["sections"] if s["title"] == title]
    return dict(section["rows"])


async def _cato_servers() -> list[dict]:
    return [s for s in await db_module.list_dhcp_servers() if s["provider"] == "cato"]


def test_a_collection_replaces_the_leases_and_scopes_of_the_accounts_server(cato_db):
    async def _go():
        raw = build_sample_raw()
        snapshot = build_snapshot(raw)
        result = await store_address_use(CATO, raw, snapshot)
        (server,) = await _cato_servers()
        assert server["base_url"] == source_key(raw) == "cato:sample"
        assert server["name"] == "Sample Cato Account (Cato)" and server["auth_type"] == "none"
        assert result == {"leases_stored": 10, "scopes_stored": 5, "dhcp_server_id": server["id"]}
        leases = {lease["address"]: lease for lease in await db_module.list_dhcp_leases(server_id=server["id"])}
        assert leases["10.88.0.11"]["hostname"] == "LT-DANA" and leases["10.50.20.20"]["state"] == "static"
        scopes = {s["name"]: s for s in await db_module.list_dhcp_scopes(server_id=server["id"])}
        assert scopes["HQ-DataCenter Users"]["used_addresses"] == 2
        # The scopes are DHCP pools of the server, with the range's VLAN.
        pools = {p["pool_name"]: p for p in await db_module.list_dhcp_pools(source_ref=f"dhcp_server:{server['id']}")}
        assert set(pools) == set(scopes)
        hq = pools["HQ-DataCenter Users"]
        assert (hq["source"], hq["size"], hq["used"], hq["vlan"], hq["dhcp_server_id"]) == (
            "cato",
            151,
            2,
            "20",
            server["id"],
        )
        section = _section(snapshot, SECTION_ADDRESS_USE)
        assert section["Remote users in a VPN pool"] == "4" and section["Site DHCP ranges"] == "3"
        assert "Remote users in no known pool (not stored)" not in section
        assert section["IPAM DHCP server"] == "10 addresses and 5 ranges in DHCP server 'Sample Cato Account (Cato)'"

        # The next collection replaces them, under the source's new name.
        raw = build_sample_raw()
        raw["account"]["name"] = "Renamed account"
        raw["site_config"]["sites"]["1001"]["static_hosts"] = []
        await store_address_use(CATO, raw, build_snapshot(raw))
        (renamed,) = await _cato_servers()
        assert renamed["id"] == server["id"] and renamed["name"] == "Renamed account (Cato)"
        addresses = {lease["address"] for lease in await db_module.list_dhcp_leases(server_id=server["id"])}
        assert len(addresses) == 9 and "10.50.20.20" not in addresses

    asyncio.run(_go())


def test_a_disabled_server_and_an_empty_collection_store_nothing(cato_db):
    async def _go():
        raw = build_sample_raw()
        await store_address_use(CATO, raw, build_snapshot(raw))
        (server,) = await _cato_servers()
        await db_module.update_dhcp_server(int(server["id"]), enabled=False)
        raw["site_config"]["sites"]["1001"]["static_hosts"] = []
        snapshot = build_snapshot(raw)
        result = await store_address_use(CATO, raw, snapshot)
        assert result is not None and result["leases_stored"] is None
        assert _section(snapshot, SECTION_ADDRESS_USE)["IPAM DHCP server"] == (
            "Not stored: DHCP server 'Sample Cato Account (Cato)' is disabled in IPAM"
        )
        # The leases of the last stored collection are kept.
        assert len(await db_module.list_dhcp_leases(server_id=server["id"])) == 10

        # Neither users nor site configuration collected: nothing changes,
        # nothing is added to the snapshot.
        raw = build_sample_raw()
        raw["options"] = {**raw["options"], "include_users": False}
        raw["site_config"] = None
        raw["account"]["id"] = "4343"
        snapshot = build_snapshot(raw)
        assert await store_address_use(CATO, raw, snapshot) is None
        assert len(await _cato_servers()) == 1
        cloud = next(n for n in snapshot["nodes"] if n["id"] == CLOUD_NODE_ID)
        assert not any(s["title"] == SECTION_ADDRESS_USE for s in cloud["sections"])

    asyncio.run(_go())


# ── Through the build: IPAM counts the addresses ─────────────────────────────


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    routes_module._SNAPSHOT_CACHE.clear()
    return admin_client(monkeypatch, request)


def _build(admin: CsrfClient, monkeypatch) -> dict:
    async def _fake_collect(_client, account_id, _options, _progress, **_kwargs):
        raw = build_sample_raw()
        raw["account"]["id"] = account_id
        return raw

    monkeypatch.setattr(routes_module, "collect_account", _fake_collect)
    body = {"name": "Demo Cato", "provider": "cato", "org_id": "4242", "api_key": "k"}
    org = admin.post("/api/sources", json=body).json()["org"]
    started = admin.post(f"/api/sources/{org['id']}/build")
    assert started.status_code == 202, started.text
    job: dict = {}
    for _ in range(300):
        job = admin.get(f"/api/sources/builds/{started.json()['job_id']}").json()
        if job["status"] != "running":
            break
    assert job["status"] == "completed", job
    return {"org": org, "job": job}


def test_a_build_feeds_ipam_the_addresses_in_use(admin, monkeypatch):
    built = _build(admin, monkeypatch)
    (server,) = [s for s in admin.get("/api/dhcp/servers").json()["servers"] if s["provider"] == "cato"]
    assert server["name"] == "Demo Cato (Cato)" and server["base_url"] == "cato:4242"
    assert (server["lease_count"], server["scope_count"]) == (10, 5)
    # Collection-fed: never synced from the DHCP servers API.
    refused = admin.post(f"/api/dhcp/servers/{server['id']}/sync")
    assert refused.status_code == 409 and "collection_fed" in refused.text

    # The pool and the site range count the addresses as seen in use.
    body = admin.get("/api/ipam/overview").json()
    subnets = {(s["subnet"], s["vrf_name"] or ""): s for s in body["subnets"]}
    assert subnets[("10.88.0.0/16", "")]["seen_address_count"] == 4
    assert subnets[("10.50.20.0/24", "")]["seen_address_count"] == 3
    detail = admin.get("/api/ipam/subnets/10.88.0.0/16").json()
    seen = {row["ip_address"]: row for row in detail["allocations"] if row["source_type"] == "seen"}
    assert set(seen) == {"10.88.0.11", "10.88.0.12", "10.88.0.13", "10.88.0.14"}
    assert seen["10.88.0.11"]["seen_via"] == ["dhcp"] and seen["10.88.0.11"]["hostname"] == "LT-DANA"

    # The DHCP pool monitoring lists the ranges, labelled by vendor.
    pools = [p for p in admin.get("/api/monitoring/dhcp-pools").json()["pools"] if p["source"] == "cato"]
    assert {p["source_label"] for p in pools} == {"Cato"} and len(pools) == 5

    # The snapshot says what was stored.
    data = admin.get(f"/api/sources/snapshots/{built['job']['result']['snapshot_id']}/data").json()
    assert _section(data, SECTION_ADDRESS_USE)["IPAM DHCP server"].startswith("10 addresses and 5 ranges")

    # Deleting the source leaves the server (and its leases) in IPAM, as an
    # OPNsense firewall's: it is deleted there.
    assert admin.delete(f"/api/sources/{built['org']['id']}").status_code == 200
    assert [s["id"] for s in admin.get("/api/dhcp/servers").json()["servers"] if s["provider"] == "cato"] == [
        server["id"]
    ]
