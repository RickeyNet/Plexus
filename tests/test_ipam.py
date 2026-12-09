"""Tests for lightweight IPAM overview API."""

from __future__ import annotations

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
    pairs, total, vpn_total = find(entries)
    assert total == len(pairs) == 6 and vpn_total == 1
    as_text = {(p["a"]["owner"], p["b"]["owner"], p["relation"], p["vpn_conflict"]) for p in pairs}
    assert as_text == {
        ("prod-vpc", "A", "contains", False),
        ("prod-vpc", "B", "contains", False),
        ("prod-vpc", "C", "contains", False),
        ("A", "B", "same", True),
        ("A", "C", "contains", False),
        ("B", "C", "contains", False),
    }
    # The limit caps the list, not the count.
    pairs, total, _vpn = find(entries, limit=2)
    assert len(pairs) == 2 and total == 6
    assert find([]) == ([], 0, 0)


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
        # Branch-A/Branch-B share a VLAN (a VPN conflict); the Cato range sits
        # inside the AWS VPC; the hub's route and the SVI duplicate count for nothing.
        assert summary["overlap_count"] == 2 and summary["vpn_overlap_count"] == 1
        pairs = body["overlaps"]
        assert [(p["a"]["owner"], p["b"]["owner"], p["relation"], p["vpn_conflict"]) for p in pairs] == [
            ("Branch-A", "Branch-B", "same", True),
            ("prod-vpc (Prod AWS)", "Denver", "contains", False),
        ]
        assert pairs[0]["a"] == {
            "subnet": "192.168.10.0/24",
            "owner": "Branch-A",
            "source": "topology",
            "provider": "meraki",
            "name": "VLAN 10 Users",
            "in_vpn": True,
        }
        assert pairs[1]["a"]["source"] == "cloud" and pairs[1]["a"]["provider"] == "aws"
        assert pairs[1]["b"]["subnet"] == "10.0.0.128/25" and pairs[1]["b"]["provider"] == "cato"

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
        assert subnet_map["192.168.0.0/16"]["source_types"] == ["topology"]
        assert subnet_map["192.168.0.0/16"]["overlap_count"] == 0
        assert subnet_map["10.0.0.128/25"]["vlan_ids"] == ["20"] and subnet_map["10.0.0.128/25"]["overlap_count"] == 1
        assert subnet_map["10.250.0.0/22"]["source_types"] == ["topology"]
        assert subnet_map["10.250.0.0/22"]["topology_providers"] == ["fmc"]
        assert "garbage" not in subnet_map and "192.0.2.1/32" not in subnet_map
        # Cloud rows now carry their resource names and VPC ranges are checked.
        vpc = subnet_map["10.0.0.0/24"]
        assert vpc["source_types"] == ["cloud"]
        assert vpc["cloud_resource_names_preview"] == ["prod-vpc"] and vpc["overlap_count"] == 1
        assert vpc["version"] == 4 and vpc["prefix_length"] == 24 and vpc["total_addresses"] == 256
        assert vpc["allocated_address_count"] == 2 and vpc["available_address_count"] == 252

        # Topology can be left out, like cloud.
        body = client.get("/api/ipam/overview?include_topology=false").json()
        assert body["summary"]["topology_subnets"] == 0 and body["summary"]["total_subnets"] == 3
        assert body["overlaps"] == [] and body["summary"]["overlap_count"] == 0
        assert "192.168.10.0/24" not in {item["subnet"] for item in body["subnets"]}
    finally:
        client._client.__exit__(None, None, None)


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
