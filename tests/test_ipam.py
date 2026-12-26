"""Tests for lightweight IPAM overview API."""

from __future__ import annotations

import asyncio
import sys

import netcontrol.app as app_module
import netcontrol.routes.ipam as ipam_routes
import netcontrol.routes.ipam_push as ipam_push
import pytest
import routes.database as db_module


class _AuthClient:
    def __init__(self, client, csrf_token: str):
        self._client = client
        self._csrf = csrf_token

    def _merge_headers(self, kw):
        headers = kw.pop("headers", {})
        headers["X-CSRF-Token"] = self._csrf
        kw["headers"] = headers

    def get(self, url, **kw):
        return self._client.get(url, **kw)

    def post(self, url, **kw):
        self._merge_headers(kw)
        return self._client.post(url, **kw)

    def put(self, url, **kw):
        self._merge_headers(kw)
        return self._client.put(url, **kw)

    def patch(self, url, **kw):
        self._merge_headers(kw)
        return self._client.patch(url, **kw)

    def delete(self, url, **kw):
        self._merge_headers(kw)
        return self._client.delete(url, **kw)


def _auth_client(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("APP_ALLOW_SELF_REGISTER", "true")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "0")
    monkeypatch.setenv("PLEXUS_INITIAL_ADMIN_PASSWORD", "netcontrol")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    import asyncio

    async def _prepare_db():
        await db_module.init_db()
        db = await db_module.get_db()
        try:
            await db.execute("INSERT INTO inventory_groups (name) VALUES ('bootstrap-sentinel')")
            await db.commit()
        finally:
            await db.close()

    asyncio.run(_prepare_db())

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    response = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "netcontrol"},
    )
    data = response.json()
    csrf_token = data.get("csrf_token", "")
    if data.get("must_change_password"):
        client.post(
            "/api/auth/change-password",
            json={
                "current_password": "netcontrol",
                "new_password": "netcontrol-updated",
            },
            headers={"X-CSRF-Token": csrf_token},
        )
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "netcontrol-updated"},
        )
        csrf_token = response.json().get("csrf_token", "")
    return _AuthClient(client, csrf_token)


def _seed_ipam_data():
    async def _seed():
        db = await db_module.get_db()
        try:
            core_cursor = await db.execute("INSERT INTO inventory_groups (name) VALUES ('IPAM Core')")
            access_cursor = await db.execute("INSERT INTO inventory_groups (name) VALUES ('IPAM Access')")
            remote_cursor = await db.execute("INSERT INTO inventory_groups (name) VALUES ('IPAM Remote')")
            core_group_id = int(core_cursor.lastrowid)
            access_group_id = int(access_cursor.lastrowid)
            remote_group_id = int(remote_cursor.lastrowid)

            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, status) VALUES (101, ?, 'core-sw-01', '10.0.0.1', 'online')",
                (core_group_id,),
            )
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, status) VALUES (201, ?, 'access-sw-01', '10.0.0.20', 'online')",
                (access_group_id,),
            )
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, status) VALUES (301, ?, 'remote-rtr-01', '10.0.0.20', 'warning')",
                (remote_group_id,),
            )
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address, status) VALUES (302, ?, 'remote-rtr-02', '10.0.1.5/24', 'online')",
                (remote_group_id,),
            )

            await db.execute(
                "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled) VALUES (1, 'aws', 'Prod AWS', '123456789012', 1)"
            )
            await db.execute(
                """INSERT INTO cloud_resources
                   (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                   VALUES (1, 'aws', 'vpc-1', 'vpc', 'prod-vpc', 'us-east-1', '10.0.0.0/24', '{}')"""
            )
            await db.execute(
                """INSERT INTO cloud_resources
                   (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                   VALUES (1, 'aws', 'subnet-1', 'subnet', 'app-subnet', 'us-east-1', '10.0.2.0/24', '{}')"""
            )
            await db.commit()
            return {
                "core_group_id": core_group_id,
                "access_group_id": access_group_id,
                "remote_group_id": remote_group_id,
            }
        finally:
            await db.close()

    return _seed()


def _seed_external_ipam_snapshot():
    async def _seed():
        source = await db_module.create_ipam_source(
            provider="netbox",
            name="NetBox Lab",
            base_url="https://netbox.example/api",
            auth_type="token",
            auth_config={"token": "token-value"},
            enabled=1,
            verify_tls=0,
            created_by="admin",
        )
        assert source is not None
        await db_module.replace_ipam_source_snapshot(
            int(source["id"]),
            prefixes=[
                {
                    "external_id": "prefix-100",
                    "subnet": "10.0.0.0/24",
                    "description": "Campus users",
                    "status": "active",
                }
            ],
            allocations=[
                {
                    "address": "10.0.0.30",
                    "dns_name": "user-vip.example",
                    "status": "active",
                    "description": "VIP",
                    "prefix_subnet": "10.0.0.0/24",
                }
            ],
        )
        return source

    return _seed()


def test_ipam_overview_returns_subnets_and_duplicates(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        asyncio.run(_seed_ipam_data())

        response = client.get("/api/ipam/overview")
        assert response.status_code == 200
        body = response.json()

        summary = body["summary"]
        assert summary["inventory_host_count"] == 4
        assert summary["total_subnets"] == 3
        # The 10.0.0.x hosts are addresses in the VPC's range; only the host
        # stored with its prefix names an on-prem subnet.
        assert summary["inventory_subnets"] == 1
        assert summary["unplaced_host_count"] == 0 and summary["inferred_subnets"] == 0
        assert summary["cloud_subnets"] == 2
        assert summary["duplicate_ip_count"] == 1
        assert summary["exact_source_overlap_count"] == 1

        subnet_map = {item["subnet"]: item for item in body["subnets"]}
        assert subnet_map["10.0.0.0/24"]["inventory_host_count"] == 3
        assert subnet_map["10.0.0.0/24"]["cloud_resource_count"] == 1
        assert subnet_map["10.0.0.0/24"]["group_names"] == ["IPAM Access", "IPAM Core", "IPAM Remote"]
        assert subnet_map["10.0.2.0/24"]["inventory_host_count"] == 0
        assert subnet_map["10.0.2.0/24"]["cloud_resource_count"] == 1

        duplicates = body["duplicate_ips"]
        assert len(duplicates) == 1
        assert duplicates[0]["ip_address"] == "10.0.0.20"
        assert duplicates[0]["host_count"] == 2
        assert duplicates[0]["groups"] == ["IPAM Access", "IPAM Remote"]
    finally:
        client._client.__exit__(None, None, None)


def _topology_rows() -> list[dict]:
    """What the Topology feature's subnet index says, for three sites."""

    def row(org_ref, provider, site, cidr, kind, name, in_vpn=None, site_id=None):
        return {
            "org_ref": org_ref,
            "org_name": f"Org {org_ref}",
            "provider": provider,
            "site_id": site_id or site,
            "site_name": site,
            "node_id": f"n:{site}",
            "cidr": cidr,
            "kind": kind,
            "name": name,
            "in_vpn": in_vpn,
        }

    return [
        # Two Meraki branches with the same user VLAN, both in AutoVPN.
        row(7, "meraki", "Branch-A", "192.168.10.0/24", "vlan", "VLAN 10 Users", True),
        row(7, "meraki", "Branch-B", "192.168.10.0/24", "vlan", "VLAN 10 Users", True),
        # The same range at Branch-B again as the switch SVI: not a pair.
        row(7, "meraki", "Branch-B", "192.168.10.0/24", "svi", "VLAN 10 Users", None),
        # The hub's summary route covers the branches: routes are not owners.
        row(7, "meraki", "Hub", "192.168.0.0/16", "static", "Static route Branches", True),
        # A Cato site range that overlaps the inventory's cloud VPC, not in VPN terms.
        row(8, "cato", "Denver", "10.0.0.128/25", "range", "Users (VLAN 20)", True),
        # A Cisco FMC remote access VPN pool on its own.
        row(9, "fmc", "ftdv-1", "10.250.0.0/22", "pool", "VPN pool Corp", None),
        # One address on a tunnel interface: no subnet.
        row(9, "fmc", "ftdv-1", "192.0.2.1/32", "connected", "Tunnel1 (vpn)", None),
        # Not a network.
        row(9, "fmc", "ftdv-1", "garbage", "pool", "VPN pool Broken", None),
    ]


def test_find_subnet_overlaps_pairs_ranges_held_by_different_owners():
    find = db_module.find_subnet_overlaps
    entries = [
        {"cidr": "10.0.0.0/16", "owner": "vpc-1", "label": "prod-vpc", "source": "cloud", "in_vpn": None},
        {"cidr": "10.0.5.0/24", "owner": "site-a", "label": "A", "source": "topology", "in_vpn": True},
        {"cidr": "10.0.5.0/24", "owner": "site-b", "label": "B", "source": "topology", "in_vpn": True},
        {"cidr": "10.0.5.0/24", "owner": "site-b", "label": "B", "source": "topology", "in_vpn": False},  # SVI
        {"cidr": "10.0.5.128/25", "owner": "site-c", "label": "C", "source": "topology", "in_vpn": False},
        {"cidr": "10.9.0.0/24", "owner": "site-d", "label": "D", "source": "topology", "in_vpn": True},
        {"cidr": "0.0.0.0/0", "owner": "site-d", "label": "D", "source": "topology", "in_vpn": True},
        {"cidr": "nope", "owner": "site-d", "label": "D", "source": "topology", "in_vpn": True},
    ]
    found = find(entries)
    # A and B advertise the same range: one group, not a pair.
    [group] = found["range_groups"]
    assert (group["subnet"], group["kind"], group["owner_count"]) == ("10.0.5.0/24", "vpn_conflict", 2)
    assert [side["owner"] for side in group["owners"]] == ["A", "B"]
    as_text = [
        (p["a"]["owner"], p["b"]["owner"], p["relation"], p["kind"], p["vpn_conflict"]) for p in found["overlaps"]
    ]
    # C keeps its range local inside A's and B's advertised one: shadowed,
    # listed before the pairs with the VPC (reach unknown).
    assert as_text == [
        ("A", "C", "contains", "shadowed", False),
        ("B", "C", "contains", "shadowed", False),
        ("prod-vpc", "A", "contains", "overlap", False),
        ("prod-vpc", "B", "contains", "overlap", False),
        ("prod-vpc", "C", "contains", "overlap", False),
    ]
    assert (found["overlap_count"], found["vpn_overlap_count"], found["shadowed_overlap_count"]) == (6, 1, 2)
    assert found["shared_local_count"] == 0
    # A range counts each finding it is part of: its group once, each pair.
    assert found["subnet_overlap_counts"] == {"10.0.5.0/24": 5, "10.0.5.128/25": 3, "10.0.0.0/16": 3}
    assert found["subnet_reach_counts"]["10.0.5.0/24"] == {"routed": 2, "local": 0, "nat": 0, "unknown": 0}
    side = found["overlaps"][0]["b"]
    assert side == {
        "subnet": "10.0.5.128/25",
        "owner": "C",
        "source": "topology",
        "provider": "",
        "name": "",
        "in_vpn": False,
        "owner_key": "site-c",
        "nat_subnet": "",
        "reach": "local",
        "reach_source": "discovered",
        "rule_disagrees": False,
    }
    # The limit caps the list, not the count.
    limited = find(entries, limit=2)
    assert len(limited["overlaps"]) == 2 and limited["overlap_count"] == 6
    empty = find([])
    assert (empty["range_groups"], empty["overlaps"], empty["overlap_count"]) == ([], [], 0)


def _site(n: int, cidr: str, in_vpn: bool | None, **extra) -> dict:
    return {
        "cidr": cidr,
        "owner": f"topology:1:N_{n}",
        "label": f"Branch-{n:02d}",
        "source": "topology",
        "provider": "meraki",
        "name": "VLAN 10 Data",
        "in_vpn": in_vpn,
        **extra,
    }


TEMPLATE_RANGE = "198.51.100.0/24"


def test_a_template_range_local_at_every_site_is_one_shared_local_group():
    found = db_module.find_subnet_overlaps([_site(n, TEMPLATE_RANGE, False) for n in range(40)])
    [group] = found["range_groups"]
    assert (group["kind"], group["owner_count"], group["owners_truncated"]) == ("shared_local", 40, 0)
    assert group["reach_counts"] == {"routed": 0, "local": 40, "nat": 0, "unknown": 0}
    assert len(group["owners"]) == 40 and group["owners"][0]["owner"] == "Branch-00"
    # Not a finding: nothing counted, nothing listed, no badge on the subnet.
    assert found["overlaps"] == [] and found["overlap_count"] == 0 and found["vpn_overlap_count"] == 0
    assert found["shared_local_count"] == 1 and found["subnet_overlap_counts"] == {}
    assert found["subnet_reach_counts"][TEMPLATE_RANGE]["local"] == 40


def test_a_range_advertised_at_one_site_and_local_at_others_is_shadowed():
    entries = [_site(n, TEMPLATE_RANGE, False) for n in range(1, 39)] + [_site(39, TEMPLATE_RANGE, True)]
    found = db_module.find_subnet_overlaps(entries)
    [group] = found["range_groups"]
    assert group["kind"] == "shadowed" and group["reach_counts"]["routed"] == 1
    # The site that advertises it comes first.
    assert (group["owners"][0]["owner"], group["owners"][0]["reach"]) == ("Branch-39", "routed")
    assert (found["overlap_count"], found["shadowed_overlap_count"], found["vpn_overlap_count"]) == (1, 1, 0)
    assert found["subnet_overlap_counts"] == {TEMPLATE_RANGE: 1}
    # Two sites advertising it: a VPN conflict, whatever the others do.
    entries.append(_site(40, TEMPLATE_RANGE, True))
    found = db_module.find_subnet_overlaps(entries)
    assert found["range_groups"][0]["kind"] == "vpn_conflict"
    assert (found["vpn_overlap_count"], found["shadowed_overlap_count"]) == (1, 0)


def test_unknown_reach_is_an_overlap_and_groups_sort_by_kind():
    entries = [
        _site(1, "192.0.2.0/26", False),
        _site(2, "192.0.2.0/26", False),
        _site(1, "192.0.2.64/26", None),
        _site(2, "192.0.2.64/26", False),
        _site(1, "203.0.113.0/26", True),
        _site(2, "203.0.113.0/26", True),
    ]
    found = db_module.find_subnet_overlaps(entries)
    assert [(g["subnet"], g["kind"]) for g in found["range_groups"]] == [
        ("203.0.113.0/26", "vpn_conflict"),
        ("192.0.2.64/26", "overlap"),
        ("192.0.2.0/26", "shared_local"),
    ]
    assert (found["overlap_count"], found["shared_local_count"]) == (2, 1)


def test_one_owner_listing_a_range_twice_keeps_the_known_vpn_value():
    # A VLAN (advertised) and the switch SVI of the same site (not said).
    entries = [_site(1, TEMPLATE_RANGE, None), _site(1, TEMPLATE_RANGE, True), _site(2, TEMPLATE_RANGE, False)]
    [group] = db_module.find_subnet_overlaps(entries)["range_groups"]
    assert group["owner_count"] == 2 and group["kind"] == "shadowed"
    assert [(s["owner"], s["in_vpn"], s["reach"]) for s in group["owners"]] == [
        ("Branch-01", True, "routed"),
        ("Branch-02", False, "local"),
    ]


def test_vpn_nat_sites_translating_one_range_do_not_conflict():
    real = "198.51.100.0/26"
    entries = [
        # Two sites keep the real range local and advertise it translated.
        _site(1, real, True, nat_subnet="203.0.113.0/26"),
        _site(1, "203.0.113.0/26", True, name="VPN NAT of VLAN 10 Data (198.51.100.0/26)"),
        _site(2, real, True, nat_subnet="203.0.113.64/26"),
        _site(2, "203.0.113.64/26", True, name="VPN NAT of VLAN 10 Data (198.51.100.0/26)"),
        # A third site keeps it plainly local.
        _site(3, real, False),
    ]
    found = db_module.find_subnet_overlaps(entries)
    [group] = found["range_groups"]
    assert (group["subnet"], group["kind"]) == (real, "shared_local")
    assert group["reach_counts"] == {"routed": 0, "local": 1, "nat": 2, "unknown": 0}
    nat_sides = {s["owner"]: s["nat_subnet"] for s in group["owners"] if s["reach"] == "nat"}
    assert nat_sides == {"Branch-01": "203.0.113.0/26", "Branch-02": "203.0.113.64/26"}
    assert found["overlap_count"] == 0 and found["overlaps"] == []
    assert found["subnet_reach_counts"]["203.0.113.0/26"]["routed"] == 1
    # Translated ranges conflict only with each other.
    entries.append(_site(4, "203.0.113.64/26", True))
    found = db_module.find_subnet_overlaps(entries)
    assert [(g["subnet"], g["kind"]) for g in found["range_groups"]] == [
        ("203.0.113.64/26", "vpn_conflict"),
        (real, "shared_local"),
    ]


def test_a_reach_rule_fills_in_an_unknown_reach():
    entries = [_site(n, TEMPLATE_RANGE, None) for n in range(1, 4)]
    assert db_module.find_subnet_overlaps(entries)["range_groups"][0]["kind"] == "overlap"
    rules = [
        {"id": 1, "subnet": "198.51.100.0/23", "site_key": "", "reach": "local"},
        {"id": 2, "subnet": TEMPLATE_RANGE, "site_key": "topology:1:N_3", "reach": "routed"},
    ]
    found = db_module.find_subnet_overlaps(entries, reach_rules=rules)
    [group] = found["range_groups"]
    assert group["kind"] == "shadowed"
    assert [(s["owner"], s["reach"], s["reach_source"]) for s in group["owners"]] == [
        ("Branch-03", "routed", "rule"),
        ("Branch-01", "local", "rule"),
        ("Branch-02", "local", "rule"),
    ]
    # What the platform reports wins; a rule that says otherwise is flagged.
    entries[0]["in_vpn"] = True
    [group] = db_module.find_subnet_overlaps(entries, reach_rules=rules)["range_groups"]
    owners = {s["owner"]: s for s in group["owners"]}
    assert (owners["Branch-01"]["reach"], owners["Branch-01"]["reach_source"]) == ("routed", "discovered")
    assert owners["Branch-01"]["rule_disagrees"] is True


def test_the_limit_never_hides_a_vpn_conflict():
    vpc = {"cidr": "192.0.2.0/24", "owner": "cloud:aws:vpc-1", "label": "lab-vpc", "source": "cloud", "in_vpn": None}
    entries = [vpc] + [_site(n, f"192.0.2.{n * 16}/28", False) for n in range(8)]
    # Late in address order: a routed range inside another site's routed one.
    entries += [_site(20, "203.0.113.0/24", True), _site(21, "203.0.113.128/25", True)]
    # Two local ranges nested: no finding.
    entries += [_site(22, "198.51.100.0/24", False), _site(23, "198.51.100.0/25", False)]
    found = db_module.find_subnet_overlaps(entries, limit=3)
    assert found["overlap_count"] == 9 and found["vpn_overlap_count"] == 1
    assert [p["kind"] for p in found["overlaps"]] == ["vpn_conflict", "overlap", "overlap"]
    assert found["overlaps"][0]["a"]["subnet"] == "203.0.113.0/24"
    assert not any("198.51.100.0/25" in (p["a"]["subnet"], p["b"]["subnet"]) for p in found["overlaps"])


# â”€â”€ Cloud networks and the subnets carved out of them â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

HUB = "cloud:azure:azure:vnet:sub-1:rg-net:hub"
HUB_LABEL = "hub (Example Sub)"


def _network(key: str, cidr: str, label: str = HUB_LABEL, provider: str = "azure") -> dict:
    """A range of a cloud network as the overview lists it for the overlap check."""
    kind = "vnet" if provider == "azure" else "vpc"
    return {"cidr": cidr, "owner": key, "label": label, "source": "cloud", "provider": provider, "name": kind}


def _at(site: str, cidr: str, in_vpn: bool | None = True, kind: str = "range", provider: str = "cato") -> dict:
    """A range a site of a Topology collection holds."""
    return {
        "cidr": cidr,
        "owner": f"topology:3:{site}",
        "label": site,
        "source": "topology",
        "provider": provider,
        "name": f"Range {cidr}",
        "in_vpn": in_vpn,
        "kind": kind,
    }


def _hub(*ranges: str, **subnets: str) -> dict:
    """The networks argument: the VNet hub with its ranges and subnets (name=cidr)."""
    listed = [{"subnet": cidr, "name": name} for name, cidr in subnets.items()]
    return {HUB: {"ranges": list(ranges or ("198.51.100.0/24",)), "subnets": listed}}


def _cloud_rows(found: dict) -> list[tuple]:
    return [
        (e["kind"], e["site"]["subnet"], e["site"]["owner"], e["network"]["subnet"], e["cloud_subnet"])
        for e in found["cloud_ranges"]
    ]


APP = {"subnet": "198.51.100.0/26", "name": "app"}
DATA = {"subnet": "198.51.100.64/26", "name": "data"}
HUB_SUBNETS = _hub(app="198.51.100.0/26", data="198.51.100.64/26")


def test_a_site_whose_ranges_are_subnets_of_a_vnet_sits_in_it():
    entries = [
        _network(HUB, "198.51.100.0/24"),
        # A vSocket site in the VNet: its ranges are the VNet's subnets; its
        # VPN pool lies elsewhere and does not count.
        _at("vSocket-Hub", "198.51.100.0/26"),
        _at("vSocket-Hub", "198.51.100.64/26"),
        _at("vSocket-Hub", "203.0.113.0/24", kind="pool"),
    ]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=HUB_SUBNETS)
    assert found["overlaps"] == [] and found["range_groups"] == []
    assert found["overlap_count"] == 0 and found["subnet_overlap_counts"] == {}
    assert found["cloud_range_count"] == 2
    assert _cloud_rows(found) == [
        ("cloud_network", "198.51.100.0/26", "vSocket-Hub", "198.51.100.0/24", APP),
        ("cloud_network", "198.51.100.64/26", "vSocket-Hub", "198.51.100.0/24", DATA),
    ]
    entry = found["cloud_ranges"][0]
    assert (entry["network"]["owner"], entry["network"]["owner_key"], entry["network"]["source"]) == (
        HUB_LABEL,
        HUB,
        "cloud",
    )
    # Without the networks' subnets, each range is an overlap with the VNet.
    plain = db_module.find_subnet_overlaps(entries)
    assert plain["overlap_count"] == 2 and plain["cloud_ranges"] == [] and plain["cloud_range_count"] == 0
    assert all(pair["cloud_subnet"] is None for pair in plain["overlaps"])


def test_a_branch_range_in_address_space_no_subnet_uses_is_no_finding():
    entries = [
        _network(HUB, "198.51.100.0/24"),
        # A branch with a range outside the VNet does not sit in it.
        _at("Branch-01", "192.0.2.0/26", provider="meraki"),
        _at("Branch-01", "198.51.100.192/27", provider="meraki"),
    ]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=HUB_SUBNETS)
    assert found["overlaps"] == [] and found["overlap_count"] == 0
    assert _cloud_rows(found) == [("cloud_space", "198.51.100.192/27", "Branch-01", "198.51.100.0/24", None)]
    # A site whose only ranges are a VPN pool sits in no network.
    pool = [_network(HUB, "198.51.100.0/24"), _at("ravpn", "198.51.100.128/26", None, kind="pool", provider="fmc")]
    found = db_module.find_subnet_overlaps(pool, cloud_networks=HUB_SUBNETS)
    assert _cloud_rows(found) == [("cloud_space", "198.51.100.128/26", "ravpn", "198.51.100.0/24", None)]


def test_a_branch_range_on_a_vnet_subnet_is_a_finding_that_names_the_subnet():
    entries = [
        _network(HUB, "198.51.100.0/24"),
        _at("Branch-02", "192.0.2.64/26", provider="meraki"),
        # The same range as the subnet app, and a range inside the subnet data.
        _at("Branch-02", "198.51.100.0/26", provider="meraki"),
        _at("Branch-02", "198.51.100.64/27", in_vpn=False, provider="meraki"),
    ]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=HUB_SUBNETS)
    assert [(p["a"]["owner"], p["b"]["subnet"], p["kind"], p["cloud_subnet"]) for p in found["overlaps"]] == [
        (HUB_LABEL, "198.51.100.0/26", "overlap", APP),
        (HUB_LABEL, "198.51.100.64/27", "overlap", DATA),
    ]
    assert found["overlap_count"] == 2 and found["cloud_ranges"] == []
    # A range that holds subnets names the first one inside it.
    entries = [_network(HUB, "198.51.100.0/24"), _at("Branch-03", "192.0.2.0/26"), _at("Branch-03", "198.51.100.0/25")]
    [pair] = db_module.find_subnet_overlaps(entries, cloud_networks=HUB_SUBNETS)["overlaps"]
    assert pair["cloud_subnet"] == APP


def test_a_site_holding_the_range_of_the_vnet_it_sits_in_makes_no_group():
    entries = [_network(HUB, "198.51.100.0/24"), _at("vSocket-Hub", "198.51.100.0/24")]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=HUB_SUBNETS)
    assert found["range_groups"] == [] and found["overlap_count"] == 0
    # It names the first subnet inside the range; both still hold the range.
    assert _cloud_rows(found) == [("cloud_network", "198.51.100.0/24", "vSocket-Hub", "198.51.100.0/24", APP)]
    assert found["subnet_reach_counts"]["198.51.100.0/24"] == {"routed": 1, "local": 0, "nat": 0, "unknown": 1}
    # A branch that holds it too is in a group with the site, not the VNet.
    entries += [_at("Branch-04", "198.51.100.0/24", False, provider="meraki"), _at("Branch-04", "192.0.2.0/26", False)]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=HUB_SUBNETS)
    [group] = found["range_groups"]
    assert [side["owner"] for side in group["owners"]] == ["vSocket-Hub", "Branch-04"]
    assert (group["kind"], group["owner_count"], group["cloud_subnet"]) == ("shadowed", 2, None)
    assert found["overlap_count"] == 1 and len(found["cloud_ranges"]) == 1
    # A branch alone on the VNet's range: a finding on its subnets...
    alone = [_network(HUB, "198.51.100.0/24"), *entries[2:]]
    [group] = db_module.find_subnet_overlaps(alone, cloud_networks=HUB_SUBNETS)["range_groups"]
    assert [side["owner"] for side in group["owners"]] == [HUB_LABEL, "Branch-04"]
    assert (group["kind"], group["cloud_subnet"]) == ("overlap", APP)
    # ...address space only when the VNet has none.
    found = db_module.find_subnet_overlaps(alone, cloud_networks=_hub())
    assert found["range_groups"] == [] and found["overlap_count"] == 0
    assert _cloud_rows(found) == [("cloud_space", "198.51.100.0/24", "Branch-04", "198.51.100.0/24", None)]


def test_a_vnet_with_two_address_prefixes():
    networks = _hub(
        "198.51.100.0/24", "203.0.113.0/24", app="198.51.100.0/26", edge="203.0.113.0/26", web="203.0.113.64/26"
    )
    entries = [
        _network(HUB, "198.51.100.0/24"),
        _network(HUB, "203.0.113.0/24"),
        # A range in each prefix: the site sits in the VNet.
        _at("vSocket-Hub", "198.51.100.0/26"),
        _at("vSocket-Hub", "203.0.113.0/26"),
        # A branch range on the subnet web of the second prefix.
        _at("Branch-05", "192.0.2.0/26", provider="meraki"),
        _at("Branch-05", "203.0.113.64/27", provider="meraki"),
        # A branch range inside a range of the site in the VNet: compared
        # with the site's range, not again with the VNet.
        _at("Branch-06", "192.0.2.64/26", provider="meraki"),
        _at("Branch-06", "203.0.113.16/28", provider="meraki"),
    ]
    edge, web = {"subnet": "203.0.113.0/26", "name": "edge"}, {"subnet": "203.0.113.64/26", "name": "web"}
    found = db_module.find_subnet_overlaps(entries, cloud_networks=networks)
    assert [
        (p["a"]["owner"], p["a"]["subnet"], p["b"]["subnet"], p["kind"], p["cloud_subnet"]) for p in found["overlaps"]
    ] == [
        ("vSocket-Hub", "203.0.113.0/26", "203.0.113.16/28", "vpn_conflict", None),
        (HUB_LABEL, "203.0.113.0/24", "203.0.113.64/27", "overlap", web),
    ]
    assert _cloud_rows(found) == [
        ("cloud_network", "198.51.100.0/26", "vSocket-Hub", "198.51.100.0/24", APP),
        ("cloud_network", "203.0.113.0/26", "vSocket-Hub", "203.0.113.0/24", edge),
    ]
    # Knowing only the first prefix, the site does not sit in the VNet.
    found = db_module.find_subnet_overlaps(entries[:1] + entries[2:], cloud_networks=_hub(app="198.51.100.0/26"))
    assert [(p["a"]["owner"], p["b"]["subnet"]) for p in found["overlaps"] if p["a"]["source"] == "cloud"] == [
        (HUB_LABEL, "198.51.100.0/26"),
    ]


def test_two_branches_in_one_big_vnet_still_pair_with_each_other():
    entries = [
        _network(HUB, "198.51.100.0/24"),
        _at("Branch-07", "198.51.100.0/26", provider="meraki"),
        _at("Branch-08", "198.51.100.0/26", provider="meraki"),
        _at("Branch-08", "198.51.100.64/26", False, provider="meraki"),
        _at("Branch-09", "198.51.100.64/27", True, provider="meraki"),
    ]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=_hub())
    [group] = found["range_groups"]
    assert (group["subnet"], group["kind"], [s["owner"] for s in group["owners"]]) == (
        "198.51.100.0/26",
        "vpn_conflict",
        ["Branch-07", "Branch-08"],
    )
    assert [(p["a"]["owner"], p["b"]["owner"], p["kind"]) for p in found["overlaps"]] == [
        ("Branch-08", "Branch-09", "shadowed"),
    ]
    assert found["overlap_count"] == 2
    assert [(kind, subnet, site) for kind, subnet, site, _net, _sub in _cloud_rows(found)] == [
        ("cloud_network", "198.51.100.0/26", "Branch-07"),
        ("cloud_network", "198.51.100.0/26", "Branch-08"),
        ("cloud_network", "198.51.100.64/26", "Branch-08"),
        ("cloud_network", "198.51.100.64/27", "Branch-09"),
    ]


def test_cloud_networks_that_overlap_are_still_a_finding():
    core, lab, edge = "cloud:aws:aws:vpc:vpc-0c0re", "cloud:aws:aws:vpc:vpc-0la8", "cloud:aws:aws:vpc:vpc-0ed9e"
    networks = {
        core: {"ranges": ["192.0.2.0/24"], "subnets": [{"subnet": "192.0.2.0/26", "name": "core-a"}]},
        lab: {"ranges": ["192.0.2.0/24"], "subnets": []},
        edge: {"ranges": ["192.0.2.0/25"], "subnets": []},
    }
    entries = [
        _network(core, "192.0.2.0/24", "core (Example Account)", "aws"),
        _network(lab, "192.0.2.0/24", "lab (Example Account)", "aws"),
        _network(edge, "192.0.2.0/25", "edge (Example Account)", "aws"),
    ]
    found = db_module.find_subnet_overlaps(entries, cloud_networks=networks)
    [group] = found["range_groups"]
    assert (group["kind"], [s["owner"] for s in group["owners"]]) == (
        "overlap",
        ["core (Example Account)", "lab (Example Account)"],
    )
    assert [(p["a"]["owner"], p["b"]["owner"]) for p in found["overlaps"]] == [
        ("core (Example Account)", "edge (Example Account)"),
        ("lab (Example Account)", "edge (Example Account)"),
    ]
    assert found["overlap_count"] == 3 and found["cloud_ranges"] == []
    # A site in both VPCs stands for one of them only: the other still conflicts.
    entries.append(_at("vSocket-Core", "192.0.2.0/24"))
    found = db_module.find_subnet_overlaps(entries, cloud_networks=networks)
    [group] = found["range_groups"]
    assert [s["owner"] for s in group["owners"]] == ["vSocket-Core", "lab (Example Account)"]
    assert _cloud_rows(found)[0][:3] == ("cloud_network", "192.0.2.0/24", "vSocket-Core")
    # A site range that holds a VPC's range is a finding as before.
    assert ("vSocket-Core", "edge (Example Account)") in [(p["a"]["owner"], p["b"]["owner"]) for p in found["overlaps"]]
    assert found["overlap_count"] == 4


def test_ipam_overview_lists_topology_subnets_and_overlaps(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        asyncio.run(_seed_ipam_data())

        async def _fake_topology_subnets():
            return _topology_rows()

        monkeypatch.setattr(ipam_routes, "topology_subnets", _fake_topology_subnets)

        body = client.get("/api/ipam/overview").json()
        summary = body["summary"]
        assert summary["topology_subnets"] == 4
        assert summary["total_subnets"] == 3 + 4
        # Branch-A/Branch-B share a VLAN (a VPN conflict); the Cato site's only
        # range lies in the AWS VPC, so the site sits in it (no finding); the
        # hub's route and the SVI duplicate count for nothing.
        assert summary["overlap_count"] == 1 and summary["vpn_overlap_count"] == 1
        assert summary["cloud_range_count"] == 1
        assert summary["shadowed_overlap_count"] == 0 and summary["shared_local_count"] == 0
        [group] = body["range_groups"]
        assert (group["subnet"], group["kind"], group["owner_count"]) == ("192.168.10.0/24", "vpn_conflict", 2)
        assert group["owners"][0] == {
            "subnet": "192.168.10.0/24",
            "owner": "Branch-A",
            "source": "topology",
            "provider": "meraki",
            "name": "VLAN 10 Users",
            "in_vpn": True,
            "owner_key": "topology:7:Branch-A",
            "reach": "routed",
            "reach_source": "discovered",
            "nat_subnet": "",
            "rule_disagrees": False,
        }
        assert body["overlaps"] == []
        [inside] = body["cloud_ranges"]
        assert (inside["kind"], inside["network"]["owner"], inside["site"]["owner"]) == (
            "cloud_network",
            "prod-vpc (Prod AWS)",
            "Denver",
        )
        assert inside["network"]["source"] == "cloud" and inside["network"]["provider"] == "aws"
        assert inside["network"]["owner_key"] == "cloud:aws:vpc-1" and inside["network"]["reach"] == "unknown"
        assert inside["site"]["subnet"] == "10.0.0.128/25" and inside["site"]["provider"] == "cato"
        assert inside["cloud_subnet"] is None

        subnet_map = {item["subnet"]: item for item in body["subnets"]}
        users = subnet_map["192.168.10.0/24"]
        assert users["source_types"] == ["topology"]
        assert users["topology_count"] == 3 and users["topology_providers"] == ["meraki"]
        assert users["topology_sites_preview"] == [
            "Branch-A (VLAN 10 Users)",
            "Branch-B (VLAN 10 Users)",
            "Branch-B (VLAN 10 Users)",
        ]
        assert users["vlan_ids"] == ["10"] and users["overlap_count"] == 1
        assert users["reach_counts"] == {"routed": 2, "local": 0, "nat": 0, "unknown": 0}
        assert subnet_map["192.168.0.0/16"]["source_types"] == ["topology"]
        # A static route is no owner: no reach.
        assert subnet_map["192.168.0.0/16"]["overlap_count"] == 0
        assert sum(subnet_map["192.168.0.0/16"]["reach_counts"].values()) == 0
        assert subnet_map["10.0.0.128/25"]["vlan_ids"] == ["20"] and subnet_map["10.0.0.128/25"]["overlap_count"] == 0
        assert subnet_map["10.250.0.0/22"]["source_types"] == ["topology"]
        assert subnet_map["10.250.0.0/22"]["topology_providers"] == ["fmc"]
        assert "garbage" not in subnet_map and "192.0.2.1/32" not in subnet_map
        # Cloud rows now carry their resource names and VPC ranges are checked.
        vpc = subnet_map["10.0.0.0/24"]
        assert vpc["source_types"] == ["cloud"]
        assert vpc["cloud_resource_names_preview"] == ["prod-vpc"] and vpc["overlap_count"] == 0
        assert vpc["version"] == 4 and vpc["prefix_length"] == 24 and vpc["total_addresses"] == 256
        assert vpc["allocated_address_count"] == 2 and vpc["available_address_count"] == 252

        # Topology can be left out, like cloud.
        body = client.get("/api/ipam/overview?include_topology=false").json()
        assert body["summary"]["topology_subnets"] == 0 and body["summary"]["total_subnets"] == 3
        assert body["overlaps"] == [] and body["summary"]["overlap_count"] == 0
        assert body["range_groups"] == [] and body["cloud_ranges"] == []
        assert "192.168.10.0/24" not in {item["subnet"] for item in body["subnets"]}
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_overview_classifies_shared_template_ranges_and_vpn_nat(monkeypatch):
    """Sites of a template share their local ranges; one site translates its
    VLAN into the VPN (VPN NAT); a reach rule fills in what no site says."""
    import asyncio

    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-reach")

    def row(site: str, cidr: str, kind: str, name: str, in_vpn: bool | None, **extra) -> dict:
        return {
            "org_ref": 4,
            "org_name": "Example Org",
            "provider": "meraki",
            "site_id": f"N_{site}",
            "site_name": site,
            "node_id": f"d:{site}",
            "cidr": cidr,
            "kind": kind,
            "name": name,
            "in_vpn": in_vpn,
            **extra,
        }

    rows = [row(f"Branch-{n:02d}", "198.51.100.0/26", "vlan", "VLAN 10 Data", False) for n in range(1, 6)]
    rows += [
        # One branch translates the same VLAN into the VPN.
        row("Branch-06", "198.51.100.0/26", "vlan", "VLAN 10 Data", True, vpn_nat_subnet="203.0.113.0/26"),
        row(
            "Branch-06",
            "203.0.113.0/26",
            "vpn_nat",
            "VPN NAT of VLAN 10 Data (198.51.100.0/26)",
            True,
            nat_of="198.51.100.0/26",
        ),
        # Voice: no site says whether it is in the VPN.
        row("Branch-01", "198.51.100.64/26", "vlan", "VLAN 20 Voice", None),
        row("Branch-02", "198.51.100.64/26", "vlan", "VLAN 20 Voice", None),
    ]

    async def _go():
        await db_module.init_db()
        plain = await db_module.get_ipam_overview(include_cloud=False, include_external=False, topology_subnets=rows)
        ruled = await db_module.get_ipam_overview(
            include_cloud=False,
            include_external=False,
            topology_subnets=rows,
            reach_rules=[{"id": 9, "subnet": "198.51.100.0/24", "site_key": "", "reach": "local"}],
        )
        return plain, ruled

    plain, ruled = asyncio.run(_go())
    groups = {g["subnet"]: g for g in plain["range_groups"]}
    data = groups["198.51.100.0/26"]
    assert data["kind"] == "shared_local"
    assert data["reach_counts"] == {"routed": 0, "local": 5, "nat": 1, "unknown": 0}
    nat = next(s for s in data["owners"] if s["reach"] == "nat")
    assert (nat["owner"], nat["nat_subnet"]) == ("Branch-06", "203.0.113.0/26")
    assert groups["198.51.100.64/26"]["kind"] == "overlap"
    summary = plain["summary"]
    assert (summary["overlap_count"], summary["vpn_overlap_count"], summary["shared_local_count"]) == (1, 0, 1)
    subnets = {s["subnet"]: s for s in plain["subnets"]}
    # The translated range is address space in use, held by its site.
    translated = subnets["203.0.113.0/26"]
    assert translated["source_types"] == ["topology"] and translated["topology_providers"] == ["meraki"]
    assert translated["topology_sites_preview"] == ["Branch-06 (VPN NAT of VLAN 10 Data (198.51.100.0/26))"]
    assert translated["reach_counts"]["routed"] == 1 and translated["overlap_count"] == 0
    assert translated["vlan_ids"] == []
    assert subnets["198.51.100.0/26"]["overlap_count"] == 0
    assert subnets["198.51.100.0/26"]["reach_counts"]["local"] == 5
    assert subnets["198.51.100.64/26"]["overlap_count"] == 1
    # A rule that both voice sites keep it local: no finding left.
    assert ruled["summary"]["overlap_count"] == 0 and ruled["summary"]["shared_local_count"] == 2
    voice = {g["subnet"]: g for g in ruled["range_groups"]}["198.51.100.64/26"]
    assert {(s["reach"], s["reach_source"]) for s in voice["owners"]} == {("local", "rule")}


def test_ipam_overview_tells_cloud_subnets_from_their_network(monkeypatch):
    """An Azure VNet (two address prefixes) and an AWS VPC with their
    subnets, a GCP legacy network with a range and no subnets, a Cato site
    in the VNet and branches with ranges in the networks."""
    import asyncio
    import json

    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-cloud")

    def resource(account: int, provider: str, uid: str, kind: str, name: str, cidr: str, **meta) -> tuple:
        return (account, provider, uid, kind, name, cidr, json.dumps(meta))

    hub = "sub-1:rg-net:hub"
    prefixes = ["198.51.100.0/24", "203.0.113.0/25"]
    resources = [
        resource(1, "azure", f"azure:vnet:{hub}", "vnet", "hub", "198.51.100.0/24", address_prefixes=prefixes),
        resource(1, "azure", f"azure:subnet:{hub}/app", "subnet", "app", "198.51.100.0/26", vnet_id=hub),
        resource(1, "azure", f"azure:subnet:{hub}/data", "subnet", "data", "198.51.100.64/26", vnet_id=hub),
        resource(2, "aws", "aws:vpc:vpc-0c0re", "vpc", "core", "192.0.2.0/24", cidr_blocks=["192.0.2.0/24"]),
        resource(2, "aws", "aws:subnet:subnet-0c0re0a", "subnet", "core-a", "192.0.2.0/26", vpc_id="vpc-0c0re"),
        resource(3, "gcp", "gcp:vpc:example-project:legacy", "vpc", "legacy", "203.0.113.128/25"),
    ]

    def row(provider: str, site: str, cidr: str, kind: str = "range", in_vpn: bool | None = True) -> dict:
        return {
            "org_ref": 5,
            "org_name": "Example Org",
            "provider": provider,
            "site_id": site,
            "site_name": site,
            "node_id": f"n:{site}",
            "cidr": cidr,
            "kind": kind,
            "name": f"Range {cidr}",
            "in_vpn": in_vpn,
        }

    topology = [
        # A Cato vSocket site in the VNet: a range on each subnet and one in the second prefix.
        row("cato", "vSocket-Hub", "198.51.100.0/26"),
        row("cato", "vSocket-Hub", "198.51.100.64/26"),
        row("cato", "vSocket-Hub", "203.0.113.0/26"),
        # A branch with ranges in addresses no subnet of the VNet or the VPC uses.
        row("meraki", "Branch-01", "192.0.2.128/26", "vlan"),
        row("meraki", "Branch-01", "198.51.100.192/26", "vlan"),
        # A branch on the VPC's subnet core-a.
        row("meraki", "Branch-02", "192.0.2.0/26", "vlan", False),
        row("meraki", "Branch-02", "2001:db8:2::/64", "vlan", False),
        # A branch in the GCP legacy network's range: it has no subnets, so the
        # range is compared as it is.
        row("meraki", "Branch-03", "203.0.113.192/26", "vlan"),
        row("meraki", "Branch-03", "2001:db8:3::/64", "vlan"),
    ]

    async def _go():
        await db_module.init_db()
        db = await db_module.get_db()
        try:
            for account, provider, name in (
                (1, "azure", "Example Sub"),
                (2, "aws", "Example Account"),
                (3, "gcp", "Example Project"),
            ):
                await db.execute(
                    "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled) VALUES (?, ?, ?, ?, 1)",
                    (account, provider, name, f"acct-{account}"),
                )
            for values in resources:
                await db.execute(
                    """INSERT INTO cloud_resources
                       (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                       VALUES (?, ?, ?, ?, ?, 'region-1', ?, ?)""",
                    values,
                )
            await db.commit()
        finally:
            await db.close()
        return await db_module.get_ipam_overview(include_external=False, topology_subnets=topology)

    body = asyncio.run(_go())
    pairs = [(p["a"]["owner"], p["b"]["subnet"], p["kind"], p["cloud_subnet"]) for p in body["overlaps"]]
    assert pairs == [
        ("core (Example Account)", "192.0.2.0/26", "overlap", {"subnet": "192.0.2.0/26", "name": "core-a"}),
        ("legacy (Example Project)", "203.0.113.192/26", "overlap", None),
    ]
    assert body["range_groups"] == []
    assert _cloud_rows(body) == [
        ("cloud_space", "192.0.2.128/26", "Branch-01", "192.0.2.0/24", None),
        ("cloud_network", "198.51.100.0/26", "vSocket-Hub", "198.51.100.0/24", APP),
        ("cloud_network", "198.51.100.64/26", "vSocket-Hub", "198.51.100.0/24", DATA),
        ("cloud_space", "198.51.100.192/26", "Branch-01", "198.51.100.0/24", None),
        # In the VNet's second address prefix, which no subnet uses.
        ("cloud_network", "203.0.113.0/26", "vSocket-Hub", "203.0.113.0/25", None),
    ]
    assert [e["network"]["owner"] for e in body["cloud_ranges"][:2]] == ["core (Example Account)", "hub (Example Sub)"]
    assert body["cloud_ranges"][1]["network"]["owner_key"] == HUB
    summary = body["summary"]
    assert (summary["overlap_count"], summary["cloud_range_count"]) == (2, 5)
    # The VNet's other prefix is a row of the list too, held by the VNet.
    assert summary["cloud_subnets"] == 7
    subnets = {s["subnet"]: s for s in body["subnets"]}
    other = subnets["203.0.113.0/25"]
    assert (other["source_types"], other["cloud_providers"]) == (["cloud"], ["azure"])
    assert (other["cloud_resource_names_preview"], other["overlap_count"]) == (["hub"], 0)
    # ...and space the next free subnet and the aggregates count as used.
    known = {row["subnet"] for row in asyncio.run(db_module.list_ipam_known_subnets(None))}
    assert {"198.51.100.0/24", "203.0.113.0/25", "192.0.2.0/24", "203.0.113.128/25"} <= known
    # Ranges inside a cloud network that are no finding carry no overlap badge.
    assert subnets["198.51.100.0/24"]["overlap_count"] == 0 and subnets["198.51.100.0/26"]["overlap_count"] == 0
    assert subnets["192.0.2.128/26"]["overlap_count"] == 0
    assert subnets["192.0.2.0/24"]["overlap_count"] == 1 and subnets["192.0.2.0/26"]["overlap_count"] == 1


def test_ipam_overview_checks_site_ranges_against_gcp_subnets(monkeypatch):
    """A GCP network has no range of its own: it holds the ranges of its
    subnets, the secondary ranges included. A branch range on one of them is
    a finding that names the subnet, a site whose ranges are subnets of the
    network sits in it, and a range beside the subnets is compared with
    nothing."""
    import asyncio
    import json

    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-gcp")
    network_id = "example-project:prod"
    prod = f"cloud:gcp:gcp:vpc:{network_id}"

    def subnet(name: str, cidr: str, **meta) -> tuple:
        meta = {"network_id": network_id, "network_name": "prod", **meta}
        return (f"gcp:subnet:example-project:region-1:{name}", "subnet", name, cidr, json.dumps(meta))

    resources = [
        # A custom mode network: no range of its own.
        (f"gcp:vpc:{network_id}", "vpc", "prod", "", "{}"),
        subnet("app", "198.51.100.0/25", secondary_ranges=[{"name": "pods", "cidr": "203.0.113.0/24"}]),
        subnet("db", "198.51.100.128/26"),
        subnet("web", "192.0.2.0/25"),
    ]

    def row(provider: str, site: str, cidr: str) -> dict:
        return {
            "org_ref": 5,
            "org_name": "Example Org",
            "provider": provider,
            "site_id": site,
            "site_name": site,
            "node_id": f"n:{site}",
            "cidr": cidr,
            "kind": "vlan" if provider == "meraki" else "range",
            "name": f"Range {cidr}",
            "in_vpn": True,
        }

    topology = [
        # On the subnet app, on its secondary range pods, and beside the subnets.
        row("meraki", "Branch-01", "198.51.100.0/26"),
        row("meraki", "Branch-01", "203.0.113.64/26"),
        row("meraki", "Branch-01", "198.51.100.192/26"),
        # The whole range of the subnet web, and a LAN outside the network.
        row("meraki", "Branch-02", "192.0.2.0/25"),
        row("meraki", "Branch-02", "192.0.2.128/26"),
        # A Cato vSocket site in the network: its range is the subnet db.
        row("cato", "vSocket-GCP", "198.51.100.128/26"),
    ]

    async def _go():
        await db_module.init_db()
        db = await db_module.get_db()
        try:
            await db.execute(
                "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled) VALUES (1, 'gcp', ?, ?, 1)",
                ("Example Project", "example-project"),
            )
            for values in resources:
                await db.execute(
                    """INSERT INTO cloud_resources
                       (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                       VALUES (1, 'gcp', ?, ?, ?, 'region-1', ?, ?)""",
                    values,
                )
            await db.commit()
        finally:
            await db.close()
        return await db_module.get_ipam_overview(include_external=False, topology_subnets=topology)

    body = asyncio.run(_go())
    label = "prod (Example Project)"
    pairs = [
        (p["a"]["owner"], p["a"]["owner_key"], p["a"]["subnet"], p["b"]["subnet"], p["kind"], p["cloud_subnet"])
        for p in body["overlaps"]
    ]
    assert pairs == [
        (label, prod, "198.51.100.0/25", "198.51.100.0/26", "overlap", {"subnet": "198.51.100.0/25", "name": "app"}),
        # The secondary range is checked under the name of its subnet.
        (label, prod, "203.0.113.0/24", "203.0.113.64/26", "overlap", {"subnet": "203.0.113.0/24", "name": "app"}),
    ]
    groups = [(g["subnet"], g["cloud_subnet"], sorted(o["owner"] for o in g["owners"])) for g in body["range_groups"]]
    assert groups == [("192.0.2.0/25", {"subnet": "192.0.2.0/25", "name": "web"}, ["Branch-02", label])]
    db_subnet = {"subnet": "198.51.100.128/26", "name": "db"}
    assert _cloud_rows(body) == [
        ("cloud_network", "198.51.100.128/26", "vSocket-GCP", "198.51.100.128/26", db_subnet),
    ]
    side = body["overlaps"][0]["a"]
    assert (side["source"], side["provider"], side["name"]) == ("cloud", "gcp", "vpc")
    summary = body["summary"]
    assert (summary["overlap_count"], summary["cloud_range_count"]) == (3, 1)
    # The secondary range is a row of the list too, held by its subnet.
    assert summary["cloud_subnets"] == 4
    subnets = {s["subnet"]: s for s in body["subnets"]}
    pods = subnets["203.0.113.0/24"]
    assert (pods["source_types"], pods["cloud_providers"]) == (["cloud"], ["gcp"])
    assert (pods["cloud_resource_names_preview"], pods["overlap_count"]) == (["app"], 1)
    # ...and space the next free subnet and the aggregates count as used.
    known = {row["subnet"] for row in asyncio.run(db_module.list_ipam_known_subnets(None))}
    assert {"198.51.100.0/25", "203.0.113.0/24", "198.51.100.128/26", "192.0.2.0/25"} <= known
    assert subnets["198.51.100.0/25"]["overlap_count"] == 1 and subnets["192.0.2.0/25"]["overlap_count"] == 1
    assert subnets["198.51.100.192/26"]["overlap_count"] == 0 and subnets["198.51.100.128/26"]["overlap_count"] == 0


def test_ipam_lists_and_checks_the_ipv6_ranges_of_cloud_networks(monkeypatch):
    """The IPv6 ranges of a cloud network are ranges like the others: the
    IPv6 blocks of an AWS VPC and of its subnets, the IPv6 range of a GCP
    subnet and the IPv6 prefix of an Azure VNet are rows of the list, known
    subnets, and compared with a site's range."""
    import asyncio
    import json

    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-ipam-cloud-ipv6")
    network_id = "example-project:prod"

    def resource(account: int, provider: str, uid: str, kind: str, name: str, cidr: str, **meta) -> tuple:
        return (account, provider, uid, kind, name, cidr, json.dumps(meta))

    resources = [
        resource(
            1, "aws", "aws:vpc:vpc-0c0re", "vpc", "core", "192.0.2.0/24",
            cidr_blocks=["192.0.2.0/24"], ipv6_cidr_blocks=["2001:db8:a00::/56"],
        ),
        resource(
            1, "aws", "aws:subnet:subnet-0c0re0a", "subnet", "core-a", "192.0.2.0/26",
            vpc_id="vpc-0c0re", ipv6_cidrs=["2001:db8:a00:1::/64"],
        ),
        resource(2, "gcp", f"gcp:vpc:{network_id}", "vpc", "prod", ""),
        resource(
            2, "gcp", "gcp:subnet:example-project:region-1:db", "subnet", "db", "198.51.100.0/25",
            network_id=network_id, network_name="prod", ipv6_cidr="2001:db8:b00:20::/64",
        ),
        resource(
            3, "azure", "azure:vnet:sub-1:rg-net:hub", "vnet", "hub", "203.0.113.0/24",
            address_prefixes=["203.0.113.0/24", "2001:db8:c00::/48"],
        ),
    ]  # fmt: skip
    site = {"org_ref": 5, "org_name": "Example Org", "provider": "meraki", "site_id": "B1", "site_name": "Branch-01"}
    topology = [
        # On the IPv6 range of the AWS subnet core-a, on that of the GCP subnet
        # db, and in the VPC's IPv6 block where no subnet is.
        {**site, "cidr": "2001:db8:a00:1::/72", "kind": "vlan", "name": "VLAN 5", "in_vpn": True},
        {**site, "cidr": "2001:db8:b00:20::/72", "kind": "vlan", "name": "VLAN 6", "in_vpn": True},
        {**site, "cidr": "2001:db8:a00:80::/64", "kind": "vlan", "name": "VLAN 7", "in_vpn": True},
        # A LAN outside every network: the branch sits in none.
        {**site, "cidr": "198.51.100.128/26", "kind": "vlan", "name": "VLAN 8", "in_vpn": True},
    ]

    async def _go():
        await db_module.init_db()
        db = await db_module.get_db()
        try:
            for account, provider in ((1, "aws"), (2, "gcp"), (3, "azure")):
                await db.execute(
                    "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled) VALUES (?, ?, ?, ?, 1)",
                    (account, provider, f"Example {provider}", f"acct-{account}"),
                )
            for values in resources:
                await db.execute(
                    """INSERT INTO cloud_resources
                       (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                       VALUES (?, ?, ?, ?, ?, 'region-1', ?, ?)""",
                    values,
                )
            await db.commit()
        finally:
            await db.close()
        overview = await db_module.get_ipam_overview(include_external=False, topology_subnets=topology)
        return overview, await db_module.list_ipam_known_subnets(None)

    body, known = asyncio.run(_go())
    pairs = [(p["a"]["owner"], p["a"]["subnet"], p["b"]["subnet"], p["cloud_subnet"]) for p in body["overlaps"]]
    assert pairs == [
        (
            "core (Example aws)",
            "2001:db8:a00::/56",
            "2001:db8:a00:1::/72",
            {"subnet": "2001:db8:a00:1::/64", "name": "core-a"},
        ),
        (
            "prod (Example gcp)",
            "2001:db8:b00:20::/64",
            "2001:db8:b00:20::/72",
            {"subnet": "2001:db8:b00:20::/64", "name": "db"},
        ),
    ]
    assert _cloud_rows(body) == [("cloud_space", "2001:db8:a00:80::/64", "Branch-01", "2001:db8:a00::/56", None)]
    subnets = {s["subnet"]: s for s in body["subnets"]}
    listed = {
        "2001:db8:a00::/56": (["aws"], ["core"]),
        "2001:db8:a00:1::/64": (["aws"], ["core-a"]),
        "2001:db8:b00:20::/64": (["gcp"], ["db"]),
        "2001:db8:c00::/48": (["azure"], ["hub"]),
    }
    for cidr, held in listed.items():
        row = subnets[cidr]
        assert (row["cloud_providers"], row["cloud_resource_names_preview"]) == held and row["version"] == 6
    assert set(listed) <= {row["subnet"] for row in known}


def test_ipam_overview_group_filter_scopes_inventory_only(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        seeded = asyncio.run(_seed_ipam_data())

        response = client.get(f"/api/ipam/overview?group_id={seeded['core_group_id']}")
        assert response.status_code == 200
        body = response.json()

        assert body["summary"]["group_id"] == seeded["core_group_id"]
        assert body["summary"]["inventory_host_count"] == 1

        subnet_map = {item["subnet"]: item for item in body["subnets"]}
        assert subnet_map["10.0.0.0/24"]["inventory_host_count"] == 1
        assert subnet_map["10.0.0.0/24"]["group_names"] == ["IPAM Core"]
        assert body["duplicate_ips"] == []
        # Only the subnets the group's hosts are in are listed, each with who
        # holds it; the cloud subnet beside them is counted, not listed.
        assert set(subnet_map) == {"10.0.0.0/24"}
        assert subnet_map["10.0.0.0/24"]["used_by"] == ["AWS"]
        assert body["summary"]["cloud_subnets"] == 2 and body["summary"]["total_subnets"] == 2
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_overview_names_who_holds_a_subnet_and_lists_cloud_networks_only(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        asyncio.run(_seed_ipam_data())
        asyncio.run(_seed_external_ipam_snapshot())

        async def _referenced_ranges():
            # Ranges a cloud resource only refers to: a route's destination,
            # a rule of a security group and of a network ACL.
            db = await db_module.get_db()
            try:
                for uid, kind, cidr in (
                    ("route-1", "route_entry", "172.16.0.0/16"),
                    ("sg-rule-1", "security_group", "203.0.113.0/24"),
                    ("acl-1", "network_acl", "198.51.100.0/24"),
                ):
                    await db.execute(
                        """INSERT INTO cloud_resources
                           (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                           VALUES (1, 'aws', ?, ?, ?, 'us-east-1', ?, '{}')""",
                        (uid, kind, uid, cidr),
                    )
                await db.commit()
            finally:
                await db.close()

        asyncio.run(_referenced_ranges())

        async def _fake_topology_subnets():
            return _topology_rows()

        monkeypatch.setattr(ipam_routes, "topology_subnets", _fake_topology_subnets)
        assert client.post("/api/ipam/prefixes", json={"subnet": "10.0.1.0/24"}).status_code == 201

        body = client.get("/api/ipam/overview").json()
        subnet_map = {item["subnet"]: item for item in body["subnets"]}
        assert not {"172.16.0.0/16", "203.0.113.0/24", "198.51.100.0/24"} & set(subnet_map)
        assert body["summary"]["cloud_subnets"] == 2

        # Inventory hosts in a subnet are addresses in use, not a holder of it.
        assert subnet_map["10.0.0.0/24"]["used_by"] == ["AWS", "NetBox"]
        assert subnet_map["10.0.0.0/24"]["inventory_host_count"] == 3
        assert subnet_map["10.0.0.0/24"]["cloud_providers"] == ["aws"]
        assert subnet_map["10.0.0.0/24"]["external_providers"] == ["netbox"]
        assert subnet_map["10.0.1.0/24"]["used_by"] == ["On-prem", "Plexus"]
        assert subnet_map["10.0.2.0/24"]["used_by"] == ["AWS"]
        assert subnet_map["192.168.10.0/24"]["used_by"] == ["Meraki"]
        assert subnet_map["10.0.0.128/25"]["used_by"] == ["Cato"]
        assert subnet_map["10.250.0.0/22"]["used_by"] == ["Cisco FMC"]
    finally:
        client._client.__exit__(None, None, None)


def _interface(name: str, address: str, vid: int = 0, vrf: str = "") -> dict:
    """An interface address row as ``bindings_from_config`` builds it."""
    import ipaddress

    iface = ipaddress.ip_interface(address)
    return {
        "interface": name,
        "interface_key": name.lower(),
        "address": str(iface.ip),
        "prefix_length": iface.network.prefixlen,
        "network": str(iface.network),
        "vrf_name": vrf,
        "role": "primary",
        "protocol": "ipv4",
        "svi_vid": vid,
    }


def test_ipam_on_prem_subnets_are_the_interface_subnets_of_devices(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        seeded = asyncio.run(_seed_ipam_data())

        async def _more():
            # core-sw-01 is the gateway of a /23 and has a loopback.
            assert await db_module.replace_host_bindings(
                101, [_interface("Vlan30", "10.30.0.1/23", 30), _interface("Loopback0", "10.255.0.1/32")], {}
            )
            db = await db_module.get_db()
            try:
                # One host inside the /23, one in no subnet anything holds.
                await db.execute(
                    "INSERT INTO hosts (id, group_id, hostname, ip_address, status) VALUES (401, ?, 'srv-01', '10.30.1.50', 'online')",
                    (seeded["access_group_id"],),
                )
                await db.execute(
                    "INSERT INTO hosts (id, group_id, hostname, ip_address, status) VALUES (402, ?, 'lost-01', '172.20.5.9', 'online')",
                    (seeded["access_group_id"],),
                )
                await db.commit()
            finally:
                await db.close()

        asyncio.run(_more())

        body = client.get("/api/ipam/overview").json()
        subnet_map = {item["subnet"]: item for item in body["subnets"]}
        svi = subnet_map["10.30.0.0/23"]
        assert svi["source_types"] == ["inventory"] and svi["used_by"] == ["On-prem"] and svi["inferred"] is False
        assert svi["gateway_count"] == 1 and svi["gateways_preview"] == ["core-sw-01 (Vlan30)"]
        assert svi["vlan_ids"] == ["30"]
        # The host inside the /23 is counted there, not in a /24 of its own.
        assert svi["inventory_host_count"] == 1 and svi["allocated_address_count"] == 1
        assert svi["group_names"] == ["IPAM Access", "IPAM Core"]
        # No guessed /24, no loopback, and the host nothing holds is counted.
        assert not {"10.30.1.0/24", "10.255.0.1/32", "10.255.0.0/24", "172.20.5.0/24"} & set(subnet_map)
        assert body["summary"]["unplaced_host_count"] == 1 and body["summary"]["inferred_subnets"] == 0
        assert body["summary"]["inventory_subnets"] == 2

        guessed = client.get("/api/ipam/overview?include_inferred=true").json()
        lost = {item["subnet"]: item for item in guessed["subnets"]}["172.20.5.0/24"]
        assert lost["inferred"] is True and lost["used_by"] == ["On-prem (inferred)"]
        assert lost["source_types"] == ["inventory"] and lost["inventory_host_count"] == 1
        assert guessed["summary"]["inferred_subnets"] == 1 and guessed["summary"]["unplaced_host_count"] == 1

        # An inventory group: the subnets its hosts and its devices' interfaces are in.
        core = client.get(f"/api/ipam/overview?group_id={seeded['core_group_id']}").json()
        assert {item["subnet"] for item in core["subnets"]} == {"10.0.0.0/24", "10.30.0.0/23"}
    finally:
        client._client.__exit__(None, None, None)


@pytest.mark.asyncio
async def test_ipam_takes_only_configured_subnets_from_topology(monkeypatch):
    import netcontrol.routes.meraki_topology as topology_routes

    def row(kind: str, cidr: str) -> dict:
        return {"cidr": cidr, "kind": kind, "name": kind, "site_id": "s1", "site_name": "Branch", "node_id": "n1"}

    index = [
        row("vlan", "192.168.10.0/24"),
        row("lan", "192.168.20.0/24"),
        row("svi", "192.168.30.0/24"),
        row("connected", "192.168.40.0/24"),
        row("range", "192.168.50.0/24"),
        row("pool", "192.168.60.0/24"),
        # Routes to someone else's space, and single addresses.
        row("static", "10.0.0.0/8"),
        row("vpn", "172.16.0.0/16"),
        row("peer", "172.17.0.0/16"),
        row("user", "192.168.99.7/32"),
        row("host", "192.168.99.8/32"),
    ]

    async def entries():
        return [(7, {"snapshot": {"provider": "meraki", "org": {"name": "Example Org"}}, "subnets": index})]

    monkeypatch.setattr(topology_routes, "_latest_entries", entries)
    rows = await topology_routes.ipam_subnets()
    assert [r["kind"] for r in rows] == ["vlan", "lan", "svi", "connected", "range", "pool"]
    assert all(r["provider"] == "meraki" and r["org_name"] == "Example Org" for r in rows)


def test_ipam_subnet_detail_reports_available_capacity_and_allocations(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        asyncio.run(_seed_ipam_data())
        asyncio.run(_seed_external_ipam_snapshot())

        reservation_response = client.post(
            "/api/ipam/subnets/10.0.0.0%2F24/reservations",
            json={
                "start_ip": "10.0.0.1",
                "end_ip": "10.0.0.10",
                "reason": "Gateway and DHCP reserve",
            },
        )
        assert reservation_response.status_code == 200

        response = client.get("/api/ipam/subnets/10.0.0.0%2F24")
        assert response.status_code == 200
        body = response.json()

        summary = body["summary"]
        assert summary["inventory_host_count"] == 3
        assert summary["external_allocation_count"] == 1
        assert summary["usable_address_count"] == 254
        assert summary["reserved_address_count"] == 10
        assert summary["allocated_address_count"] == 2
        assert summary["available_address_count"] == 242

        allocations = body["allocations"]
        assert any(item["source_type"] == "inventory" and item["ip_address"] == "10.0.0.20" for item in allocations)
        assert any(item["source_type"] == "external" and item["ip_address"] == "10.0.0.30" for item in allocations)
        assert any(item["is_reserved"] for item in allocations if item["ip_address"] == "10.0.0.1")

        reservations = body["reservations"]
        assert any(item["kind"] == "custom" and item["address_count"] == 10 for item in reservations)
        assert body["available_preview"][0] == "10.0.0.11"
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_subnet_detail_names_the_cloud_resources_that_hold_the_range(monkeypatch, request):
    """The drill-down names the cloud networks and subnets the overview
    counts on the row (``cloud_resource_count``): matched on every range of
    a resource, not only its ``cidr``; none without ``include_cloud``, in a
    named VRF or for a scoped caller."""
    import asyncio
    import json
    from urllib.parse import quote

    from mcp_helpers import admin_client, user_client

    admin = admin_client(monkeypatch, request)
    vpc_ranges = {"cidr_blocks": ["192.0.2.0/24", "198.51.100.0/24"], "ipv6_cidr_blocks": ["2001:db8:200::/56"]}
    subnet_ranges = {"vpc_id": "vpc-0e1", "ipv6_cidrs": ["2001:db8:200:10::/64"]}
    vnet_ranges = {"address_prefixes": ["203.0.113.0/24", "198.51.100.0/24"]}
    resources = [
        (1, "aws", "aws:vpc:vpc-0e1", "vpc", "core", "192.0.2.0/24", vpc_ranges),
        (1, "aws", "aws:subnet:subnet-0a1", "subnet", "core-a", "198.51.100.0/26", subnet_ranges),
        (2, "azure", "azure:vnet:rg-hub:hub", "vnet", "hub", "203.0.113.0/24", vnet_ranges),
        # A route only refers to the range: never listed.
        (1, "aws", "aws:route_table:rtb-0e1", "route_table", "core-rt", "192.0.2.0/24", {}),
    ]

    async def _seed() -> int:
        db = await db_module.get_db()
        try:
            cursor = await db.execute("INSERT INTO inventory_groups (name) VALUES ('cloud-core')")
            group_id = int(cursor.lastrowid)
            await db.execute(
                "INSERT INTO hosts (group_id, hostname, ip_address, status) VALUES (?, 'app-01', '192.0.2.10/24', 'online')",
                (group_id,),
            )
            for account, provider, name in ((1, "aws", "Example Account"), (2, "azure", "Example Sub")):
                await db.execute(
                    "INSERT INTO cloud_accounts (id, provider, name, account_identifier, enabled) VALUES (?, ?, ?, ?, 1)",
                    (account, provider, name, f"acct-{account}"),
                )
            for account, provider, uid, kind, name, cidr, metadata in resources:
                await db.execute(
                    """INSERT INTO cloud_resources
                       (account_id, provider, resource_uid, resource_type, name, region, cidr, metadata_json)
                       VALUES (?, ?, ?, ?, ?, 'region-1', ?, ?)""",
                    (account, provider, uid, kind, name, cidr, json.dumps(metadata)),
                )
            await db.commit()
            return group_id
        finally:
            await db.close()

    group_id = asyncio.run(_seed())

    def held(client, subnet: str, **params) -> list[tuple]:
        resp = client.get(f"/api/ipam/subnets/{quote(subnet, safe='')}", params=params)
        assert resp.status_code == 200, resp.text
        return [
            (r["provider"], r["resource_type"], r["name"], r["account_name"]) for r in resp.json()["cloud_resources"]
        ]

    core = ("aws", "vpc", "core", "Example Account")
    assert held(admin, "192.0.2.0/24") == [core]
    # A secondary block of the VPC that is a second address prefix of the VNet.
    assert held(admin, "198.51.100.0/24") == [core, ("azure", "vnet", "hub", "Example Sub")]
    assert held(admin, "2001:db8:200:10::/64") == [("aws", "subnet", "core-a", "Example Account")]
    assert held(admin, "198.51.100.64/26") == []
    # What the list row of the same range counts.
    overview = admin.get("/api/ipam/overview").json()
    counts = {s["subnet"]: s["cloud_resource_count"] for s in overview["subnets"] if not s.get("vrf_name")}
    assert (counts["192.0.2.0/24"], counts["198.51.100.0/24"], counts["2001:db8:200:10::/64"]) == (1, 2, 1)

    assert held(admin, "192.0.2.0/24", include_cloud="false") == []
    # Cloud resources have no VRF.
    assert held(admin, "192.0.2.0/24", vrf="blue") == []
    # A scoped caller reads the hosts of the subnet, never a cloud resource.
    reader = user_client(admin, "cloud-core-reader", features=["ipam"], read_groups=[group_id])
    detail = reader.get(f"/api/ipam/subnets/{quote('192.0.2.0/24', safe='')}").json()
    assert detail["summary"]["inventory_host_count"] == 1 and detail["cloud_resources"] == []


def test_ipam_source_sync_updates_overview_contract(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:

        async def _fake_collect_ipam_snapshot(source, auth_config):
            assert source["provider"] == "netbox"
            assert auth_config["token"] == "netbox-token"
            return {
                "prefixes": [
                    {
                        "external_id": "netbox-prefix-1",
                        "subnet": "10.20.0.0/24",
                        "description": "WAN pool",
                        "status": "active",
                    }
                ],
                "allocations": [
                    {
                        "address": "10.20.0.5",
                        "dns_name": "wan-edge-1.example",
                        "status": "active",
                        "description": "WAN edge",
                        "prefix_subnet": "10.20.0.0/24",
                    }
                ],
                "summary": {"provider": "netbox", "prefix_count": 1, "allocation_count": 1},
            }

        monkeypatch.setattr(ipam_routes, "collect_ipam_snapshot", _fake_collect_ipam_snapshot)

        create_response = client.post(
            "/api/ipam/sources",
            json={
                "provider": "netbox",
                "name": "NetBox Prod",
                "base_url": "https://netbox.example",
                "auth_type": "token",
                "auth_config": {"token": "netbox-token"},
                "enabled": True,
                "verify_tls": False,
            },
        )
        assert create_response.status_code == 201
        source_id = create_response.json()["source"]["id"]

        sync_response = client.post(f"/api/ipam/sources/{source_id}/sync")
        assert sync_response.status_code == 200
        sync_body = sync_response.json()
        assert sync_body["summary"]["prefix_count"] == 1
        assert sync_body["sync"]["prefixes"] == 1
        assert sync_body["sync"]["allocations"] == 1

        overview_response = client.get("/api/ipam/overview")
        assert overview_response.status_code == 200
        overview = overview_response.json()
        assert overview["summary"]["external_subnets"] == 1

        subnet_map = {item["subnet"]: item for item in overview["subnets"]}
        assert subnet_map["10.20.0.0/24"]["external_prefix_count"] == 1
        assert subnet_map["10.20.0.0/24"]["external_allocation_count"] == 1
        assert "external" in subnet_map["10.20.0.0/24"]["source_types"]
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_sync_config_get_and_update(monkeypatch, request):
    import netcontrol.routes.state as state_module

    client = _auth_client(monkeypatch, request)
    try:
        # GET returns current config
        response = client.get("/api/ipam/sync-config")
        assert response.status_code == 200
        body = response.json()
        assert "config" in body
        assert "enabled" in body["config"]
        assert "interval_seconds" in body["config"]

        # PUT updates config
        put_response = client.put(
            "/api/ipam/sync-config",
            json={"enabled": False, "interval_seconds": 900},
        )
        assert put_response.status_code == 200
        updated = put_response.json()
        assert updated["ok"] is True
        assert updated["config"]["enabled"] is False
        assert updated["config"]["interval_seconds"] == 900

        # Interval clamped to minimum
        clamped_response = client.put(
            "/api/ipam/sync-config",
            json={"enabled": True, "interval_seconds": 1},
        )
        assert clamped_response.status_code == 200
        assert clamped_response.json()["config"]["interval_seconds"] == state_module.IPAM_SYNC_MIN_INTERVAL
    finally:
        import netcontrol.routes.state as sm

        sm.IPAM_SYNC_CONFIG = dict(sm.IPAM_SYNC_DEFAULTS)
        client._client.__exit__(None, None, None)


def test_ipam_reservation_delete_removes_entry(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        import asyncio

        asyncio.run(_seed_ipam_data())

        # Create a reservation
        create_resp = client.post(
            "/api/ipam/subnets/10.0.0.0%2F24/reservations",
            json={"start_ip": "10.0.0.200", "end_ip": "10.0.0.210", "reason": "Test reserve"},
        )
        assert create_resp.status_code == 200
        reservation_id = create_resp.json()["reservation"]["id"]

        # Drilldown shows the reservation
        detail_resp = client.get("/api/ipam/subnets/10.0.0.0%2F24")
        assert detail_resp.status_code == 200
        custom_reservations = [r for r in detail_resp.json()["reservations"] if r["kind"] == "custom"]
        assert any(r["id"] == reservation_id for r in custom_reservations)

        # Delete it
        del_resp = client.delete(f"/api/ipam/reservations/{reservation_id}")
        assert del_resp.status_code == 200
        assert del_resp.json()["ok"] is True

        # Drilldown no longer shows it
        detail_after = client.get("/api/ipam/subnets/10.0.0.0%2F24")
        assert detail_after.status_code == 200
        custom_after = [r for r in detail_after.json()["reservations"] if r["kind"] == "custom"]
        assert not any(r["id"] == reservation_id for r in custom_after)

        # 404 on second delete
        del_404 = client.delete(f"/api/ipam/reservations/{reservation_id}")
        assert del_404.status_code == 404
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_address_context_returns_subnet_and_conflict(monkeypatch, request):
    """GET /api/ipam/address/{ip} returns matched subnet and conflict status."""
    import asyncio

    client = _auth_client(monkeypatch, request)
    try:
        asyncio.run(_seed_ipam_data())

        # IP that belongs to the 10.0.0.0/24 subnet with no conflict
        resp = client.get("/api/ipam/address/10.0.0.1")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ip"] == "10.0.0.1"
        assert body["matched_subnet"] is not None
        assert body["matched_subnet"]["subnet"] == "10.0.0.0/24"
        assert body["is_conflict"] is False
        assert body["conflict_groups"] == []

        # IP that appears in two groups - should be flagged as conflict
        resp_conflict = client.get("/api/ipam/address/10.0.0.20")
        assert resp_conflict.status_code == 200
        conflict_body = resp_conflict.json()
        assert conflict_body["ip"] == "10.0.0.20"
        assert conflict_body["matched_subnet"]["subnet"] == "10.0.0.0/24"
        assert conflict_body["is_conflict"] is True
        assert len(conflict_body["conflict_groups"]) >= 2

        # IP outside any known subnet - no match
        resp_miss = client.get("/api/ipam/address/192.168.99.1")
        assert resp_miss.status_code == 200
        miss_body = resp_miss.json()
        assert miss_body["matched_subnet"] is None
        assert miss_body["is_conflict"] is False

        # Invalid IP address - 400
        resp_bad = client.get("/api/ipam/address/not-an-ip")
        assert resp_bad.status_code == 400
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_address_context_of_a_polled_host_is_in_its_vrf(monkeypatch, request):
    """The device page asks for the address and VRF of the host's newest
    poll: it gets the subnet of that VRF, not the same range outside it."""
    import asyncio

    client = _auth_client(monkeypatch, request)

    async def _seed():
        group_id = await db_module.create_group("vrf-group")
        await db_module.add_host(group_id, "sw-global", "192.0.2.10")
        host_id = await db_module.add_host(group_id, "sw-blue", "192.0.2.20", vrf_name="blue")
        await db_module.create_monitoring_poll(host_id)
        return host_id

    host_id = asyncio.run(_seed())
    (poll,) = client.get(f"/api/monitoring/polls/{host_id}/history?limit=1&include_details=true").json()
    resp = client.get(f"/api/ipam/address/{poll['ip_address']}?vrf={poll['vrf_name']}")
    assert resp.status_code == 200
    matched = resp.json()["matched_subnet"]
    assert (matched["subnet"], matched["vrf_name"]) == ("192.0.2.0/24", "blue")


def test_ipam_local_prefix_and_allocation_crud(monkeypatch, request):
    """Native Plexus IPAM: create prefix, allocate IP, verify in overview and detail, then delete both."""
    import asyncio

    client = _auth_client(monkeypatch, request)
    try:
        # Create a local subnet prefix via the native API
        r = client.post("/api/ipam/prefixes", json={"subnet": "192.168.10.0/24", "description": "Test LAN"})
        assert r.status_code == 201, r.text
        prefix = r.json()["prefix"]
        prefix_id = prefix["id"]

        # Verify it appears in the IPAM overview with local_subnets count
        overview = client.get("/api/ipam/overview").json()
        assert overview["summary"]["local_subnets"] >= 1
        subnet_map = {s["subnet"]: s for s in overview["subnets"]}
        assert "192.168.10.0/24" in subnet_map
        assert "local" in subnet_map["192.168.10.0/24"]["source_types"]

        # Add an IP allocation within that subnet
        r2 = client.post(
            "/api/ipam/subnets/192.168.10.0%2F24/allocations",
            json={"address": "192.168.10.5", "hostname": "printer-01", "description": "Floor 2 printer"},
        )
        assert r2.status_code == 201, r2.text
        alloc_id = r2.json()["allocation"]["id"]

        # Verify the allocation appears in the subnet detail with source_type="local"
        detail = client.get("/api/ipam/subnets/192.168.10.0%2F24").json()
        local_allocs = [a for a in detail["allocations"] if a.get("source_type") == "local"]
        assert any(a["ip_address"] == "192.168.10.5" for a in local_allocs)

        # Reject an IP that is outside the subnet
        r_bad = client.post(
            "/api/ipam/subnets/192.168.10.0%2F24/allocations",
            json={"address": "10.0.0.1"},
        )
        assert r_bad.status_code == 400

        # Delete the allocation
        r_del_alloc = client.delete(f"/api/ipam/allocations/{alloc_id}")
        assert r_del_alloc.status_code == 200

        # Delete the prefix
        r_del_prefix = client.delete(f"/api/ipam/prefixes/{prefix_id}")
        assert r_del_prefix.status_code == 200

        # Prefix should be gone from the overview
        overview2 = client.get("/api/ipam/overview").json()
        subnet_map2 = {s["subnet"]: s for s in overview2["subnets"]}
        local_sources2 = subnet_map2.get("192.168.10.0/24", {}).get("source_types", [])
        assert "local" not in local_sources2
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_builtin_source_cannot_be_deleted(monkeypatch, request):
    """The built-in Plexus IPAM source must not be deletable via the API."""
    import asyncio

    client = _auth_client(monkeypatch, request)
    try:
        builtin = asyncio.run(db_module.get_or_create_builtin_ipam_source())
        source_id = builtin["id"]
        r = client.delete(f"/api/ipam/sources/{source_id}")
        assert r.status_code == 400
        body = r.json()
        message = body.get("detail", "") or body.get("error", {}).get("message", "")
        assert "built-in" in message.lower()
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_source_create_and_update_push_toggle(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    try:
        create_response = client.post(
            "/api/ipam/sources",
            json={
                "provider": "netbox",
                "name": "Push NetBox",
                "base_url": "https://netbox.example",
                "auth_type": "token",
                "auth_config": {"token": "abc"},
                "enabled": True,
                "push_enabled": True,
                "verify_tls": True,
            },
        )
        assert create_response.status_code == 201
        source = create_response.json()["source"]
        assert source["push_enabled"] is True

        source_id = source["id"]
        update_response = client.put(
            f"/api/ipam/sources/{source_id}",
            json={"push_enabled": False},
        )
        assert update_response.status_code == 200
        updated = update_response.json()["source"]
        assert updated["push_enabled"] is False
    finally:
        client._client.__exit__(None, None, None)


def test_ipam_push_helper_only_targets_push_enabled_sources(monkeypatch):
    async def _fake_list_ipam_sources(enabled_only=False, provider=None):
        assert enabled_only is True
        assert provider is None
        return [
            {
                "id": 11,
                "provider": "netbox",
                "name": "NetBox Push",
                "push_enabled": True,
                "enabled": True,
                "base_url": "https://netbox.example",
                "auth_type": "token",
                "verify_tls": True,
            },
            {
                "id": 12,
                "provider": "phpipam",
                "name": "phpIPAM Pull Only",
                "push_enabled": False,
                "enabled": True,
                "base_url": "https://phpipam.example/api/app",
                "auth_type": "token",
                "verify_tls": True,
            },
            {
                "id": 13,
                "provider": "plexus",
                "name": "Built-in",
                "push_enabled": True,
                "enabled": True,
                "base_url": "",
                "auth_type": "none",
                "verify_tls": True,
            },
        ]

    async def _fake_get_auth_config(source_id):
        return {"token": f"token-{source_id}"}

    pushed = []

    async def _fake_push_to_provider(source, auth_config, **kwargs):
        pushed.append(
            {
                "source_id": source["id"],
                "provider": source["provider"],
                "auth_config": auth_config,
                "address": kwargs.get("address"),
                "dns_name": kwargs.get("dns_name"),
            }
        )

    monkeypatch.setattr(ipam_push.db, "list_ipam_sources", _fake_list_ipam_sources)
    monkeypatch.setattr(ipam_push.db, "get_ipam_source_auth_config", _fake_get_auth_config)
    monkeypatch.setattr(ipam_push, "push_allocation_to_provider", _fake_push_to_provider)

    import asyncio

    result = asyncio.run(
        ipam_push.push_inventory_host_allocation(
            hostname="edge-sw-01",
            ip_address="10.50.60.70/24",
            source_hint="test-case",
        )
    )

    assert result["attempted"] == 1
    assert result["pushed"] == 1
    assert result["failed"] == 0
    assert len(pushed) == 1
    assert pushed[0]["source_id"] == 11
    assert pushed[0]["provider"] == "netbox"
    assert pushed[0]["address"] == "10.50.60.70"
    assert pushed[0]["dns_name"] == "edge-sw-01"


def test_ipam_push_helper_skips_addresses_outside_a_sync_scope(monkeypatch):
    common = {"enabled": True, "push_enabled": True, "auth_type": "token", "verify_tls": True}
    sources = [
        {"id": 21, "provider": "netbox", "base_url": "https://netbox.example.com", "sync_scope": "within=192.0.2.0/24"},
        # A view cannot be read from an address: its synced prefixes are its range.
        {"id": 22, "provider": "infoblox", "base_url": "https://gm.example.com", "sync_scope": "network_view=lab"},
        # Stored before scopes were checked and not a phpIPAM key: its range is unknown.
        {"id": 23, "provider": "phpipam", "base_url": "https://ipam.example.com/api/app", "sync_scope": "site=site-a"},
    ]

    async def _fake_list_ipam_sources(enabled_only=False, provider=None):
        return [{**common, **source} for source in sources]

    async def _fake_prefix_records(source_id=None):
        assert source_id == 22
        return [{"subnet": "198.51.100.0/24"}]

    async def _fake_get_auth_config(source_id):
        return {"token": "t"}

    pushed: list[tuple[int, str]] = []

    async def _fake_push_to_provider(source, auth_config, **kwargs):
        pushed.append((source["id"], kwargs["address"]))

    monkeypatch.setattr(ipam_push.db, "list_ipam_sources", _fake_list_ipam_sources)
    monkeypatch.setattr(ipam_push.db, "list_ipam_prefix_records", _fake_prefix_records)
    monkeypatch.setattr(ipam_push.db, "get_ipam_source_auth_config", _fake_get_auth_config)
    monkeypatch.setattr(ipam_push, "push_allocation_to_provider", _fake_push_to_provider)

    import asyncio

    inside_within = asyncio.run(ipam_push.push_inventory_host_allocation(hostname="sw-a", ip_address="192.0.2.10"))
    assert inside_within == {"attempted": 1, "pushed": 1, "failed": 0, "skipped": 2}
    inside_view = asyncio.run(ipam_push.push_inventory_host_allocation(hostname="sw-b", ip_address="198.51.100.10"))
    assert inside_view == {"attempted": 1, "pushed": 1, "failed": 0, "skipped": 2}
    assert pushed == [(21, "192.0.2.10"), (22, "198.51.100.10")]


def test_ipam_source_sync_scope_is_checked_on_save(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    base = {
        "provider": "netbox",
        "name": "Scoped NetBox",
        "base_url": "https://netbox.example.com",
        "auth_type": "token",
        "auth_config": {"token": "abc"},
    }

    refused = client.post("/api/ipam/sources", json={**base, "sync_scope": "site=site-a, section=core"})
    assert refused.status_code == 400
    body = refused.json()
    assert "unknown key 'section'" in body["error"]["message"]
    # The message also comes per field, for the dialog to show under Sync Scope.
    assert body["detail"]["fields"]["sync_scope"] == body["error"]["message"]

    created = client.post("/api/ipam/sources", json={**base, "sync_scope": " site=site-a, within=192.0.2.0/24 "})
    assert created.status_code == 201
    source = created.json()["source"]
    assert source["sync_scope"] == "site=site-a, within=192.0.2.0/24"

    bad_cidr = client.put(f"/api/ipam/sources/{source['id']}", json={"sync_scope": "within=192.0.2.0/33"})
    assert bad_cidr.status_code == 400
    assert "'192.0.2.0/33' is not a valid CIDR" in bad_cidr.json()["error"]["message"]
    # The stored scope is read with the new provider's keys: a site is no phpIPAM key.
    moved = client.put(f"/api/ipam/sources/{source['id']}", json={"provider": "phpipam"})
    assert moved.status_code == 400
    assert "unknown key 'site'" in moved.json()["error"]["message"]

    narrowed = client.put(f"/api/ipam/sources/{source['id']}", json={"sync_scope": "tenant=tenant-b"})
    assert narrowed.status_code == 200
    assert narrowed.json()["source"]["sync_scope"] == "tenant=tenant-b"
    assert narrowed.json()["source"]["provider"] == "netbox"


def test_ipam_sync_config_survives_a_restart(monkeypatch, request):
    import asyncio

    import netcontrol.routes.state as state_module

    woken: list[bool] = []
    monkeypatch.setattr(ipam_routes, "wake_ipam_sync", lambda: woken.append(True))
    client = _auth_client(monkeypatch, request)
    try:
        saved = client.put("/api/ipam/sync-config", json={"enabled": False, "interval_seconds": 900})
        assert saved.status_code == 200
        assert woken == [True]
        assert asyncio.run(db_module.get_auth_setting("ipam_sync")) == {"enabled": False, "interval_seconds": 900}

        # A restart: memory back to the defaults, then the startup load.
        state_module.IPAM_SYNC_CONFIG = dict(state_module.IPAM_SYNC_DEFAULTS)
        asyncio.run(app_module._load_persisted_security_settings())
        reloaded = client.get("/api/ipam/sync-config")
        assert reloaded.json()["config"] == {"enabled": False, "interval_seconds": 900}
    finally:
        state_module.IPAM_SYNC_CONFIG = dict(state_module.IPAM_SYNC_DEFAULTS)


@pytest.mark.asyncio
async def test_ipam_sync_loop_applies_a_new_interval_at_once(monkeypatch):
    import asyncio
    import contextlib

    import netcontrol.routes.state as state_module

    ran = asyncio.Event()

    async def _fake_pass():
        # Back to a long wait, so the loop does not run again in the test.
        state_module.IPAM_SYNC_CONFIG = {"enabled": True, "interval_seconds": 86400}
        ran.set()

    monkeypatch.setattr(app_module, "_ipam_sync_pass", _fake_pass)
    monkeypatch.setattr(state_module, "IPAM_SYNC_MIN_INTERVAL", 0)
    monkeypatch.setattr(state_module, "IPAM_SYNC_CONFIG", {"enabled": True, "interval_seconds": 86400})
    loop_task = asyncio.create_task(app_module._ipam_sync_loop())
    try:
        await asyncio.sleep(0.05)
        assert not ran.is_set()
        # What PUT /api/ipam/sync-config does: a new schedule, then the wake.
        state_module.IPAM_SYNC_CONFIG = {"enabled": True, "interval_seconds": 0}
        ipam_routes.wake_ipam_sync()
        await asyncio.wait_for(ran.wait(), timeout=5)
    finally:
        loop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop_task


def test_patch_allocation_changes_host_name_and_description(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    r_alloc = client.post(
        "/api/ipam/subnets/192.0.2.0/24/allocations",
        json={"address": "192.0.2.20", "hostname": "printer-a", "description": "Lobby", "vrf_name": "BLUE"},
    )
    assert r_alloc.status_code == 201, r_alloc.text
    alloc_id = r_alloc.json()["allocation"]["id"]
    url = f"/api/ipam/allocations/{alloc_id}"
    tenant = client.post("/api/organization/tenants", json={"name": "Example Retail"}).json()["id"]

    def stored() -> tuple:
        row = asyncio.run(db_module.get_ipam_allocation(alloc_id))
        return row["dns_name"], row["description"], row["tenant_id"]

    def history() -> list[tuple]:
        rows = asyncio.run(db_module.get_ip_history("192.0.2.20", "BLUE"))
        return sorted((h["hostname"], h["ended_at"] is None, h["recorded_by"]) for h in rows)

    def last_audit() -> tuple[str, str]:
        events = asyncio.run(db_module.get_audit_events(limit=20, category="ipam"))
        event = max(events, key=lambda e: e["id"])
        return event["action"], event["detail"]

    # Tenant only, as before; history and the text fields are left alone.
    assert client.patch(url, json={"tenant_id": tenant}).status_code == 200
    assert stored() == ("printer-a", "Lobby", tenant)
    assert last_audit() == ("set_allocation_tenant", f"allocation_id={alloc_id},tenant_id={tenant}")
    assert len(history()) == 1

    # A field left out is unchanged; a description alone adds no history.
    assert client.patch(url, json={"description": "Second floor"}).status_code == 200
    assert stored() == ("printer-a", "Second floor", tenant)
    assert last_audit() == ("update_allocation", f"allocation_id={alloc_id},description=Second floor")
    assert len(history()) == 1

    assert client.patch(url, json={"hostname": "printer-b"}).status_code == 200
    assert stored() == ("printer-b", "Second floor", tenant)
    assert last_audit() == ("update_allocation", f"allocation_id={alloc_id},hostname=printer-b")
    user = history()[0][2]
    assert user
    assert history() == [("printer-a", False, user), ("printer-b", True, user)]
    # The same name again adds nothing.
    assert client.patch(url, json={"hostname": "printer-b"}).status_code == 200
    assert len(history()) == 2

    # An explicit null still clears the tenant, beside the other fields.
    body = {"tenant_id": None, "hostname": "", "description": ""}
    assert client.patch(url, json=body).status_code == 200
    assert stored() == ("", "", None)
    assert last_audit() == ("update_allocation", f"allocation_id={alloc_id},hostname=,description=,tenant_id=-")

    for bad in ({}, {"hostname": None}, {"description": None}, {"address": "192.0.2.21"}):
        assert client.patch(url, json=bad).status_code == 422, bad
    assert client.patch(url, json={"hostname": "x", "tenant_id": 999}).status_code == 400
    assert stored() == ("", "", None)
    # As long a host name as the CSV import's dns_name takes, no longer.
    assert client.patch(url, json={"hostname": "h" * 256}).status_code == 422
    assert stored() == ("", "", None)
    assert client.patch(url, json={"hostname": "h" * 255}).status_code == 200
    assert stored() == ("h" * 255, "", None)
    assert client.patch(url, json={"hostname": ""}).status_code == 200
    assert client.patch("/api/ipam/allocations/99999", json={"hostname": "x"}).status_code == 404


def test_a_repeated_rename_completes_an_interrupted_history(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    r_alloc = client.post(
        "/api/ipam/subnets/192.0.2.0/24/allocations",
        json={"address": "192.0.2.30", "hostname": "camera-a"},
    )
    alloc_id = r_alloc.json()["allocation"]["id"]
    record = db_module.record_ip_assignment

    async def stopped(**_kwargs):
        raise RuntimeError("stopped")

    ipam_db = sys.modules[db_module.update_ipam_allocation.__module__]
    url = f"/api/ipam/allocations/{alloc_id}"
    monkeypatch.setattr(ipam_db, "record_ip_assignment", stopped)
    assert client.patch(url, json={"hostname": "camera-b"}).status_code == 200
    monkeypatch.setattr(ipam_db, "record_ip_assignment", record)
    assert client.patch(url, json={"hostname": "camera-b"}).status_code == 200
    rows = asyncio.run(db_module.get_ip_history("192.0.2.30"))
    assert [h["hostname"] for h in rows if h["ended_at"] is None] == ["camera-b"]


def test_patch_prefix_changes_description_site_and_vlan(monkeypatch, request):
    """A Plexus prefix takes each of the three on its own or together; a
    field left out stays, ``""`` clears it, and the CIDR and VRF are fixed."""
    client = _auth_client(monkeypatch, request)
    created = client.post(
        "/api/ipam/prefixes",
        json={"subnet": "198.51.100.0/24", "description": "Old name", "vrf": "blue"},
    )
    assert created.status_code == 201
    url = f"/api/ipam/prefixes/{created.json()['prefix']['id']}"

    def _values(response):
        assert response.status_code == 200, response.text
        prefix = response.json()["prefix"]
        assert (prefix["subnet"], prefix["vrf"]) == ("198.51.100.0/24", "blue")
        return prefix["description"], prefix["site"], prefix["vlan"]

    assert _values(client.patch(url, json={"site": "Example Lab"})) == ("Old name", "Example Lab", "")
    assert _values(client.patch(url, json={"vlan": "120"})) == ("Old name", "Example Lab", "120")
    both = {"description": "Lab servers", "site": "", "vlan": "121"}
    assert _values(client.patch(url, json=both)) == ("Lab servers", "", "121")
    # The tenant-only body leaves the text alone.
    assert _values(client.patch(url, json={"tenant_id": None})) == ("Lab servers", "", "121")

    detail = client.get("/api/ipam/subnets/198.51.100.0/24?vrf=blue").json()
    [record] = detail["prefixes"]
    assert (record["description"], record["site"], record["vlan"]) == ("Lab servers", "", "121")

    for body in ({}, {"subnet": "203.0.113.0/24"}, {"vrf": "red"}, {"description": None}):
        assert client.patch(url, json=body).status_code == 422, body
    assert client.patch("/api/ipam/prefixes/99999", json={"site": "x"}).status_code == 404


def test_patch_external_prefix_takes_only_the_tenant(monkeypatch, request):
    """An external source's next sync would undo a text change: 400, and
    nothing (the tenant sent with it neither) is saved."""
    client = _auth_client(monkeypatch, request)

    async def _seed():
        source = await db_module.create_ipam_source(provider="netbox", name="Example NetBox")
        prefix = await db_module.create_ipam_prefix(source["id"], "203.0.113.0/24", "Synced")
        return prefix["id"]

    prefix_id = asyncio.run(_seed())
    url = f"/api/ipam/prefixes/{prefix_id}"
    tenant = client.post("/api/organization/tenants", json={"name": "Example Retail"})
    assert tenant.status_code == 201, tenant.text
    tenant_id = tenant.json()["id"]
    for field in ("description", "site", "vlan"):
        refused = client.patch(url, json={field: "Changed", "tenant_id": tenant_id})
        assert refused.status_code == 400, refused.text
        assert "Example NetBox" in refused.text
    kept = asyncio.run(db_module.get_ipam_prefix(prefix_id))
    assert (kept["description"], kept["site"], kept["vlan"], kept["tenant_id"]) == ("Synced", "", "", None)

    allowed = client.patch(url, json={"tenant_id": tenant_id})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["prefix"]["tenant_id"] == tenant_id


def test_patch_external_allocation_takes_only_the_tenant(monkeypatch, request):
    client = _auth_client(monkeypatch, request)

    async def _seed() -> dict:
        source = await db_module.create_ipam_source(
            provider="netbox", name="Example NetBox", base_url="https://netbox.example.com"
        )
        await db_module.replace_ipam_source_snapshot(
            source["id"],
            prefixes=[{"subnet": "198.51.100.0/24"}],
            allocations=[{"address": "198.51.100.7", "dns_name": "ext-a", "description": "Synced"}],
        )
        [row] = await db_module.list_ipam_allocation_records(address="198.51.100.7")
        return row

    row = asyncio.run(_seed())
    url = f"/api/ipam/allocations/{row['id']}"
    for body in ({"hostname": "other"}, {"description": ""}, {"tenant_id": None, "hostname": "other"}):
        resp = client.patch(url, json=body)
        assert resp.status_code == 400, resp.text
        assert "Example NetBox" in resp.text
    after = asyncio.run(db_module.get_ipam_allocation(row["id"]))
    assert (after["dns_name"], after["description"]) == ("ext-a", "Synced")
    assert client.patch(url, json={"tenant_id": None}).status_code == 200


def test_source_routes_accept_auto_reconcile(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    body = {"provider": "netbox", "name": "Auto NetBox", "base_url": "https://netbox.example.com"}

    plain = client.post("/api/ipam/sources", json=body)
    assert plain.status_code == 201 and plain.json()["source"]["auto_reconcile"] is False
    created = client.post("/api/ipam/sources", json={**body, "name": "Auto NetBox 2", "auto_reconcile": True})
    assert created.json()["source"]["auto_reconcile"] is True

    url = f"/api/ipam/sources/{created.json()['source']['id']}"
    # An edit that leaves the setting out keeps it.
    assert client.put(url, json={"notes": "kept"}).json()["source"]["auto_reconcile"] is True
    assert client.put(url, json={"auto_reconcile": False}).json()["source"]["auto_reconcile"] is False
    assert client.put(url, json={"auto_reconcile": True}).json()["source"]["auto_reconcile"] is True
    listed = {s["name"]: s["auto_reconcile"] for s in client.get("/api/ipam/sources").json()["sources"]}
    assert listed["Auto NetBox 2"] is True and listed["Auto NetBox"] is False

    fed = asyncio.run(db_module.create_ipam_source(provider="opnsense", name="edge-fw (OPNsense)"))
    refused = client.put(f"/api/ipam/sources/{fed['id']}", json={"auto_reconcile": True})
    assert refused.status_code == 400


def test_listed_and_overlap_checked_kinds_differ_only_as_stated():
    """A kind is in both lists unless ``ipam_model`` says why not. A change to
    either difference must be made here too, with docs/ipam.md."""
    from netcontrol.ipam_model import IPAM_SUBNET_KINDS, OVERLAP_CHECKED_KINDS

    assert set(IPAM_SUBNET_KINDS) - set(OVERLAP_CHECKED_KINDS) == {"connected"}
    assert set(OVERLAP_CHECKED_KINDS) - set(IPAM_SUBNET_KINDS) == {"subnet"}
