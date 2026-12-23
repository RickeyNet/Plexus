"""Tests for DHCP scope/lease integration (Phase F)."""

from __future__ import annotations

import asyncio
import contextlib

import netcontrol.app as app_module
import netcontrol.routes.dhcp as dhcp_routes
import pytest
import routes.database as db_module
from netcontrol.object_scope import ObjectScope, ScopeRule
from netcontrol.routes import state
from netcontrol.routes.dhcp import (
    SCOPE_EXHAUSTION_PCT,
    _correlate_leases_to_inventory,
    _scope_utilization_pct,
)
from netcontrol.routes.dhcp_adapters import (
    DhcpAdapterError,
    collect_dhcp_snapshot,
    is_collection_fed,
    normalize_dhcp_provider,
)

# ─────────────────────────────────────────────────────────────────────────────
# Pure-function / adapter tests
# ─────────────────────────────────────────────────────────────────────────────


def test_normalize_dhcp_provider_accepts_valid():
    assert normalize_dhcp_provider("kea") == "kea"
    assert normalize_dhcp_provider("WINDOWS") == "windows"
    assert normalize_dhcp_provider(" Infoblox ") == "infoblox"


def test_normalize_dhcp_provider_rejects_invalid():
    with pytest.raises(ValueError):
        normalize_dhcp_provider("dhcpd")


def test_scope_utilization_pct_handles_zero_total():
    assert _scope_utilization_pct({"total_addresses": 0, "used_addresses": 0}) == 0.0


def test_scope_utilization_pct_normal():
    assert _scope_utilization_pct({"total_addresses": 100, "used_addresses": 75}) == 75.0


def test_scope_utilization_threshold_is_90():
    # Sanity check on the alerting threshold
    assert SCOPE_EXHAUSTION_PCT == 90.0


def test_kea_adapter_normalizes_scopes_and_leases():
    server = {"provider": "kea", "base_url": "http://kea.example/", "auth_type": "none", "verify_tls": 1}

    async def _fake_fetch(url, *, method="GET", headers=None, params=None, json_body=None, auth=None, verify=True):
        cmd = (json_body or {}).get("command")
        if cmd == "config-get":
            return [
                {
                    "result": 0,
                    "arguments": {
                        "Dhcp4": {
                            "subnet4": [
                                {
                                    "id": 1,
                                    "subnet": "10.0.0.0/24",
                                    "comment": "wired",
                                    "pools": [{"pool": "10.0.0.10 - 10.0.0.200"}],
                                },
                            ]
                        }
                    },
                }
            ]
        if cmd == "lease4-get-all":
            return [
                {
                    "result": 0,
                    "arguments": {
                        "leases": [
                            {
                                "ip-address": "10.0.0.10",
                                "hw-address": "aa:bb:cc:dd:ee:01",
                                "hostname": "host1",
                                "subnet-id": 1,
                                "state": 0,
                            },
                            {
                                "ip-address": "10.0.0.11",
                                "hw-address": "aabbccddee02",
                                "hostname": "host2",
                                "subnet-id": 1,
                                "state": 0,
                            },
                        ]
                    },
                }
            ]
        return {}

    snapshot = asyncio.run(collect_dhcp_snapshot(server, {}, fetch_json=_fake_fetch))
    assert snapshot["summary"]["scope_count"] == 1
    assert snapshot["summary"]["lease_count"] == 2

    scope = snapshot["scopes"][0]
    assert scope["subnet"] == "10.0.0.0/24"
    assert scope["used_addresses"] == 2
    assert scope["range_start"] == "10.0.0.10"
    assert scope["range_end"] == "10.0.0.200"

    leases_by_addr = {lease["address"]: lease for lease in snapshot["leases"]}
    assert leases_by_addr["10.0.0.10"]["mac_address"] == "aa:bb:cc:dd:ee:01"
    # MAC normalized from compact form
    assert leases_by_addr["10.0.0.11"]["mac_address"] == "aa:bb:cc:dd:ee:02"


def _kea_snapshot(subnets: list[dict], leases: list[dict] | None = None) -> dict:
    server = {"provider": "kea", "base_url": "http://kea.example/", "auth_type": "none", "verify_tls": 1}

    async def _fake_fetch(url, *, method="GET", headers=None, params=None, json_body=None, auth=None, verify=True):
        if (json_body or {}).get("command") == "config-get":
            return [{"result": 0, "arguments": {"Dhcp4": {"subnet4": subnets}}}]
        return [{"result": 0, "arguments": {"leases": leases or []}}]

    return asyncio.run(collect_dhcp_snapshot(server, {}, fetch_json=_fake_fetch))


def test_kea_adapter_works_out_lease_end_from_cltt_and_lifetime():
    """Kea's lease4-get-all gives no end time: it is cltt + valid-lft."""
    leases = [
        # 1767225600 = 2026-01-01T00:00:00Z, one hour's lifetime.
        {"ip-address": "192.0.2.10", "subnet-id": 7, "cltt": 1767225600, "valid-lft": 3600},
        # Numbers sent as text still count.
        {"ip-address": "192.0.2.11", "subnet-id": 7, "cltt": "1767225600", "valid-lft": "86400"},
        # No end to work out: a part missing, null, zero or no number,
        # and Kea's infinite lifetime.
        {"ip-address": "192.0.2.12", "subnet-id": 7},
        {"ip-address": "192.0.2.13", "subnet-id": 7, "cltt": 1767225600},
        {"ip-address": "192.0.2.14", "subnet-id": 7, "valid-lft": 3600},
        {"ip-address": "192.0.2.15", "subnet-id": 7, "cltt": None, "valid-lft": 0},
        {"ip-address": "192.0.2.16", "subnet-id": 7, "cltt": "soon", "valid-lft": [3600]},
        {"ip-address": "192.0.2.17", "subnet-id": 7, "cltt": 1767225600, "valid-lft": 4294967295},
        {"ip-address": "192.0.2.18", "subnet-id": 7, "cltt": 10**20, "valid-lft": 3600},
    ]
    snapshot = _kea_snapshot([{"id": 7, "subnet": "192.0.2.0/24"}], leases)
    ends = {lease["address"]: lease["ends_at"] for lease in snapshot["leases"]}
    assert ends.pop("192.0.2.10") == "2026-01-01T01:00:00+00:00"
    assert ends.pop("192.0.2.11") == "2026-01-02T00:00:00+00:00"
    assert len(ends) == 7 and set(ends.values()) == {""}


def test_kea_adapter_stores_every_pool_of_a_subnet():
    snapshot = _kea_snapshot(
        [
            {
                "id": 7,
                "subnet": "192.0.2.0/24",
                "comment": "branch",
                "pools": [
                    {"pool": "192.0.2.10 - 192.0.2.19"},
                    {"pool": "192.0.2.64/28"},
                    {"pool": "not a pool"},
                    {"pool": "192.0.2.90-192.0.2.80"},
                    "192.0.2.200-192.0.2.210",
                    {"pool": "192.0.2.100-192.0.2.109"},
                ],
            },
            # A pool written as a CIDR, alone: the scope's own range.
            {"id": 8, "subnet": "198.51.100.0/24", "pools": [{"pool": "198.51.100.128/25"}]},
            {"id": 9, "subnet": "203.0.113.0/24"},
        ],
        [{"ip-address": "192.0.2.70", "subnet-id": 7, "state": 0}],
    )
    rows = [
        (s["external_id"], s["subnet"], s["range_start"], s["range_end"], s["total_addresses"], s["used_addresses"])
        for s in snapshot["scopes"]
    ]
    assert rows == [
        ("7", "192.0.2.0/24", "192.0.2.10", "192.0.2.19", 254, 1),
        # The further pools: their range alone, so no count is doubled.
        ("7:pool2", "192.0.2.0/24", "192.0.2.64", "192.0.2.79", 0, 0),
        ("7:pool3", "192.0.2.0/24", "192.0.2.100", "192.0.2.109", 0, 0),
        ("8", "198.51.100.0/24", "198.51.100.128", "198.51.100.255", 254, 0),
        ("9", "203.0.113.0/24", "", "", 254, 0),
    ]
    assert {s["name"] for s in snapshot["scopes"][:3]} == {"branch"}
    assert snapshot["scopes"][1]["metadata"] == {"pool_of": "7", "pool": 2}
    # Only the subnet's first row is a pool to the utilization alerts.
    from netcontrol.dhcp_pools import scope_pools

    assert [p["key"] for p in scope_pools(snapshot["scopes"])] == [
        "192.0.2.0/24:7",
        "198.51.100.0/24:8",
        "203.0.113.0/24:9",
    ]


def test_windows_adapter_calculates_utilization_from_inuse_free():
    server = {"provider": "windows", "base_url": "https://winsrv.example", "auth_type": "none", "verify_tls": 1}

    async def _fake_fetch(url, *, method="GET", headers=None, params=None, json_body=None, auth=None, verify=True):
        if url.endswith("/scopes"):
            return [
                {
                    "ScopeId": "192.168.1.0",
                    "SubnetMask": "255.255.255.0",
                    "Name": "office",
                    "StartRange": "192.168.1.10",
                    "EndRange": "192.168.1.250",
                    "AddressesInUse": 200,
                    "AddressesFree": 41,
                    "State": "Active",
                }
            ]
        if url.endswith("/leases"):
            return [
                {
                    "IPAddress": "192.168.1.50",
                    "ClientId": "11-22-33-44-55-66",
                    "HostName": "laptop",
                    "AddressState": "Active",
                }
            ]
        return {}

    snapshot = asyncio.run(collect_dhcp_snapshot(server, {}, fetch_json=_fake_fetch))
    scope = snapshot["scopes"][0]
    assert scope["subnet"] == "192.168.1.0/24"
    assert scope["total_addresses"] == 241
    assert scope["used_addresses"] == 200
    assert scope["free_addresses"] == 41

    lease = snapshot["leases"][0]
    assert lease["address"] == "192.168.1.50"
    assert lease["mac_address"] == "11:22:33:44:55:66"
    assert lease["scope_subnet"] == "192.168.1.0/24"


def _windows_fetch(scopes, exclusions=None, *, exclusions_status=200):
    """A fake Windows DHCP gateway: ``scopes``, no leases, and ``exclusions``
    (or an HTTP error of ``exclusions_status``) at /exclusions."""
    import httpx

    async def _fake_fetch(url, *, method="GET", headers=None, params=None, json_body=None, auth=None, verify=True):
        if url.endswith("/scopes"):
            return scopes
        if url.endswith("/exclusions"):
            if exclusions_status != 200:
                request = httpx.Request("GET", url)
                raise httpx.HTTPStatusError(
                    "error", request=request, response=httpx.Response(exclusions_status, request=request)
                )
            return exclusions or []
        return []

    return _fake_fetch


_WINDOWS_SERVER = {"provider": "windows", "base_url": "https://winsrv.example", "auth_type": "none", "verify_tls": 1}
_WINDOWS_SCOPE = {
    "ScopeId": "192.0.2.0",
    "SubnetMask": "255.255.255.0",
    "Name": "office",
    "StartRange": "192.0.2.10",
    "EndRange": "192.0.2.200",
    "AddressesInUse": 20,
    "AddressesFree": 160,
    "State": "Active",
}


def _windows_ranges(snapshot):
    return [(s["external_id"], s["range_start"], s["range_end"], s["total_addresses"]) for s in snapshot["scopes"]]


def test_windows_adapter_cuts_exclusion_ranges_out_of_a_scope_range():
    other = {**_WINDOWS_SCOPE, "ScopeId": "198.51.100.0", "StartRange": "198.51.100.10", "EndRange": "198.51.100.50"}
    exclusions = [
        {"ScopeId": "192.0.2.0", "StartRange": "192.0.2.50", "EndRange": "192.0.2.59"},
        # At the start of the range, and overlapping the one above.
        {"ScopeId": "192.0.2.0", "StartRange": "192.0.2.1", "EndRange": "192.0.2.19"},
        {"ScopeId": "192.0.2.0", "StartRange": "192.0.2.55", "EndRange": "192.0.2.64"},
        # Of another scope, and not a range: neither cuts anything here.
        {"ScopeId": "198.51.100.0", "StartRange": "198.51.100.50", "EndRange": "198.51.100.50"},
        {"ScopeId": "192.0.2.0", "StartRange": "192.0.2.90", "EndRange": "192.0.2.80"},
        {"ScopeId": "192.0.2.0", "StartRange": "bogus", "EndRange": "192.0.2.80"},
    ]
    snapshot = asyncio.run(
        collect_dhcp_snapshot(_WINDOWS_SERVER, {}, fetch_json=_windows_fetch([_WINDOWS_SCOPE, other], exclusions))
    )
    assert _windows_ranges(snapshot) == [
        ("192.0.2.0", "192.0.2.20", "192.0.2.49", 180),
        # The rest of the range: a row of its own, with no count.
        ("192.0.2.0:pool2", "192.0.2.65", "192.0.2.200", 0),
        ("198.51.100.0", "198.51.100.10", "198.51.100.49", 180),
    ]
    assert snapshot["scopes"][1]["state"] == "Active"
    assert snapshot["scopes"][1]["metadata"] == {"pool_of": "192.0.2.0", "pool": 2}


def test_windows_adapter_reads_exclusions_listed_on_the_scope():
    scope = {
        **_WINDOWS_SCOPE,
        "ExclusionRanges": [{"StartRange": "192.0.2.100", "EndRange": "192.0.2.200"}],
    }
    snake = {
        "subnet": "198.51.100.0/24",
        "range_start": "198.51.100.10",
        "range_end": "198.51.100.20",
        "exclusion_ranges": [{"range_start": "198.51.100.10", "range_end": "198.51.100.20"}],
    }
    snapshot = asyncio.run(collect_dhcp_snapshot(_WINDOWS_SERVER, {}, fetch_json=_windows_fetch([scope, snake])))
    assert _windows_ranges(snapshot) == [
        ("192.0.2.0", "192.0.2.10", "192.0.2.99", 180),
        # Wholly excluded: the scope stays, with no range to lease from.
        ("198.51.100.0/24", "", "", 0),
    ]


def test_windows_adapter_syncs_a_gateway_without_an_exclusions_endpoint():
    fetch = _windows_fetch([_WINDOWS_SCOPE], exclusions_status=404)
    snapshot = asyncio.run(collect_dhcp_snapshot(_WINDOWS_SERVER, {}, fetch_json=fetch))
    assert _windows_ranges(snapshot) == [("192.0.2.0", "192.0.2.10", "192.0.2.200", 180)]


def test_windows_adapter_fails_the_sync_when_the_exclusions_read_fails():
    import httpx

    fetch = _windows_fetch([_WINDOWS_SCOPE], exclusions_status=500)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(collect_dhcp_snapshot(_WINDOWS_SERVER, {}, fetch_json=fetch))


def test_infoblox_adapter_falls_back_to_subnet_size_when_total_missing():
    server = {"provider": "infoblox", "base_url": "https://ib.example/wapi/v2.10", "auth_type": "none", "verify_tls": 1}

    async def _fake_fetch(url, *, method="GET", headers=None, params=None, json_body=None, auth=None, verify=True):
        if url.endswith("/network"):
            return [{"_ref": "network/abc", "network": "172.16.0.0/24", "comment": "lab"}]
        if url.endswith("/lease"):
            return [
                {
                    "address": "172.16.0.5",
                    "binding_state": "ACTIVE",
                    "client_hostname": "tester",
                    "hardware": "ab:cd:ef:01:02:03",
                    "network": "172.16.0.0/24",
                }
            ]
        return {}

    snapshot = asyncio.run(collect_dhcp_snapshot(server, {}, fetch_json=_fake_fetch))
    scope = snapshot["scopes"][0]
    # /24 has 256 addresses, minus 2 (network+broadcast) = 254
    assert scope["total_addresses"] == 254
    lease = snapshot["leases"][0]
    assert lease["address"] == "172.16.0.5"
    assert lease["scope_subnet"] == "172.16.0.0/24"
    # A source that answers no range keeps its scope, with a blank range.
    assert (scope["range_start"], scope["range_end"]) == ("", "")
    assert len(snapshot["scopes"]) == 1


def _infoblox_snapshot(networks: list[dict], ranges: object) -> tuple[dict, list[tuple[str, dict]]]:
    server = {"provider": "infoblox", "base_url": "https://ib.example/wapi/v2.10", "auth_type": "none", "verify_tls": 1}
    calls: list[tuple[str, dict]] = []

    async def _fake_fetch(url, *, method="GET", headers=None, params=None, json_body=None, auth=None, verify=True):
        calls.append((url.rsplit("/", 1)[-1], params or {}))
        if url.endswith("/network"):
            return networks
        if url.endswith("/range"):
            if isinstance(ranges, Exception):
                raise ranges
            return ranges
        return []

    return asyncio.run(collect_dhcp_snapshot(server, {}, fetch_json=_fake_fetch)), calls


def test_infoblox_adapter_stores_every_dynamic_range_of_a_network():
    snapshot, calls = _infoblox_snapshot(
        [
            {
                "_ref": "network/aaa",
                "network": "192.0.2.0/24",
                "comment": "branch",
                "total_hosts": 254,
                "used_hosts": 9,
            },
            {"_ref": "network/bbb", "network": "198.51.100.0/24"},
            {"_ref": "network/ccc", "network": "203.0.113.0/24"},
            # The same network in a second network view: no range twice.
            {"_ref": "network/ddd", "network": "192.0.2.0/24"},
        ],
        [
            # Out of order: the rows follow the addresses.
            {"network": "192.0.2.0/24", "start_addr": "192.0.2.100", "end_addr": "192.0.2.109"},
            {"network": "192.0.2.0/24", "start_addr": "192.0.2.10", "end_addr": "192.0.2.19"},
            {"network": "192.0.2.0/24", "start_addr": "192.0.2.10", "end_addr": "192.0.2.19"},
            {"network": "192.0.2.0/24", "start_addr": "192.0.2.200", "end_addr": "192.0.2.210", "disable": True},
            {"network": "192.0.2.0/24", "start_addr": "192.0.2.90", "end_addr": "192.0.2.80"},
            {"network": "192.0.2.0/24", "start_addr": "not an address", "end_addr": "192.0.2.80"},
            # No network named: the one that holds both ends.
            {"start_addr": "198.51.100.128", "end_addr": "198.51.100.191"},
            # In no network that was read.
            {"network": "2001:db8::/64", "start_addr": "2001:db8::10", "end_addr": "2001:db8::20"},
        ],
    )
    rows = [
        (s["external_id"], s["subnet"], s["range_start"], s["range_end"], s["total_addresses"], s["used_addresses"])
        for s in snapshot["scopes"]
    ]
    assert rows == [
        ("network/aaa", "192.0.2.0/24", "192.0.2.10", "192.0.2.19", 254, 9),
        ("network/aaa:pool2", "192.0.2.0/24", "192.0.2.100", "192.0.2.109", 0, 0),
        ("network/bbb", "198.51.100.0/24", "198.51.100.128", "198.51.100.191", 254, 0),
        ("network/ccc", "203.0.113.0/24", "", "", 254, 0),
        ("network/ddd", "192.0.2.0/24", "", "", 254, 0),
    ]
    assert snapshot["scopes"][1]["name"] == "branch"
    assert snapshot["scopes"][1]["metadata"] == {"pool_of": "network/aaa", "pool": 2}
    assert snapshot["summary"]["scope_count"] == 5
    asked = dict(calls)
    assert set(asked) == {"network", "range", "lease"}
    assert asked["range"] == {"_return_fields": "network,start_addr,end_addr,disable"}


def test_infoblox_adapter_fails_the_sync_when_ranges_cannot_be_read():
    # Scopes stored with no range would hide the fixed addresses in one.
    with pytest.raises(DhcpAdapterError):
        _infoblox_snapshot([{"_ref": "network/aaa", "network": "192.0.2.0/24"}], DhcpAdapterError("HTTP 403"))


# ─────────────────────────────────────────────────────────────────────────────
# Database integration tests
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def dhcp_db(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-dhcp")

    async def _prepare():
        await db_module.init_db()

    asyncio.run(_prepare())


def test_create_and_get_dhcp_server(dhcp_db):
    async def _go():
        server = await db_module.create_dhcp_server(
            provider="kea",
            name="Kea-DC1",
            base_url="http://kea.example/",
            auth_type="none",
            auth_config={},
            enabled=True,
            verify_tls=False,
            created_by="admin",
        )
        assert server is not None
        fetched = await db_module.get_dhcp_server(int(server["id"]))
        assert fetched["name"] == "Kea-DC1"
        assert fetched["provider"] == "kea"
        assert fetched["enabled"] is True
        assert fetched["verify_tls"] is False

    asyncio.run(_go())


def test_replace_dhcp_server_snapshot_persists_scopes_and_leases(dhcp_db):
    async def _go():
        server = await db_module.create_dhcp_server(
            provider="kea",
            name="Kea-Test",
            base_url="http://x",
            auth_type="none",
            auth_config={},
            enabled=True,
        )
        sid = int(server["id"])
        result = await db_module.replace_dhcp_server_snapshot(
            sid,
            scopes=[
                {
                    "external_id": "1",
                    "subnet": "10.0.0.0/24",
                    "name": "a",
                    "total_addresses": 254,
                    "used_addresses": 240,
                    "free_addresses": 14,
                },
                {
                    "external_id": "2",
                    "subnet": "10.0.1.0/24",
                    "name": "b",
                    "total_addresses": 254,
                    "used_addresses": 50,
                    "free_addresses": 204,
                },
            ],
            leases=[
                {
                    "address": "10.0.0.5",
                    "scope_subnet": "10.0.0.0/24",
                    "mac_address": "aa:bb:cc:dd:ee:ff",
                    "hostname": "h1",
                    "state": "active",
                },
            ],
        )
        assert result == {"scopes": 2, "leases": 1}

        scopes = await db_module.list_dhcp_scopes(server_id=sid)
        assert len(scopes) == 2
        leases = await db_module.list_dhcp_leases(server_id=sid)
        assert len(leases) == 1 and leases[0]["address"] == "10.0.0.5"

        srv_after = await db_module.get_dhcp_server(sid)
        assert srv_after["last_sync_status"] == "success"
        assert srv_after["scope_count"] == 2
        assert srv_after["lease_count"] == 1

    asyncio.run(_go())


def test_replace_dhcp_snapshot_clears_previous_rows(dhcp_db):
    async def _go():
        server = await db_module.create_dhcp_server(
            provider="kea",
            name="Kea-X",
            base_url="http://x",
            auth_type="none",
            auth_config={},
            enabled=True,
        )
        sid = int(server["id"])
        await db_module.replace_dhcp_server_snapshot(
            sid,
            scopes=[{"subnet": "10.0.0.0/24", "total_addresses": 254, "used_addresses": 1, "free_addresses": 253}],
            leases=[{"address": "10.0.0.1", "scope_subnet": "10.0.0.0/24"}],
        )
        # Replace with empty
        await db_module.replace_dhcp_server_snapshot(sid, scopes=[], leases=[])
        scopes = await db_module.list_dhcp_scopes(server_id=sid)
        leases = await db_module.list_dhcp_leases(server_id=sid)
        assert scopes == [] and leases == []

    asyncio.run(_go())


def test_correlate_leases_to_inventory_classifies_known_and_unknown(dhcp_db):
    async def _go():
        # Seed a host
        d = await db_module.get_db()
        try:
            cursor = await d.execute("INSERT INTO inventory_groups (name) VALUES ('Test')")
            gid = int(cursor.lastrowid)
            await d.execute(
                "INSERT INTO hosts (group_id, hostname, ip_address, status) VALUES (?, ?, ?, ?)",
                (gid, "known-host", "10.0.0.5", "online"),
            )
            await d.commit()
        finally:
            await d.close()

        leases = [
            {
                "address": "10.0.0.5",
                "mac_address": "aa:bb:cc:dd:ee:01",
                "hostname": "known-host",
                "scope_subnet": "10.0.0.0/24",
            },
            {
                "address": "10.0.0.99",
                "mac_address": "aa:bb:cc:dd:ee:99",
                "hostname": "rogue",
                "scope_subnet": "10.0.0.0/24",
            },
        ]
        result = await _correlate_leases_to_inventory(leases, ObjectScope(unrestricted=True))
        assert len(result["known"]) == 1
        assert result["known"][0]["address"] == "10.0.0.5"
        assert result["known"][0]["inventory_hostname"] == "known-host"
        assert len(result["unknown"]) == 1
        assert result["unknown"][0]["address"] == "10.0.0.99"

    asyncio.run(_go())


async def _seed_records() -> dict:
    """Two groups with a host each, interface addresses and IPAM allocations,
    and a DHCP server whose leases hit each of them."""
    ids: dict = {}
    for name, n in (("near", 1), ("far", 2)):
        group_id = await db_module.create_group(f"{name}-group")
        host_id = await db_module.add_host(group_id, f"{name}-sw", f"192.0.2.{n}")
        ids[f"{name}_group"] = group_id
        await db_module.replace_host_bindings(
            host_id,
            [
                {
                    "interface": "Vlan10",
                    "interface_key": "vlan10",
                    "address": f"198.51.100.{n}",
                    "prefix_length": 24,
                    "network": "198.51.100.0/24",
                    "vrf_name": "",
                    "role": "primary",
                    "protocol": "",
                    "svi_vid": 10,
                }
            ],
            {},
        )
    tenant = await db_module.create_tenant(name="Example Tenant")
    ids["tenant"] = tenant["id"]
    source = await db_module.get_or_create_builtin_ipam_source()
    for address, tenant_id in (
        ("203.0.113.1", ids["tenant"]),
        ("203.0.113.2", None),
        ("192.0.2.1", ids["tenant"]),
        ("2001:0DB8:0000::0005", ids["tenant"]),
    ):
        await db_module.create_local_ipam_allocation(source["id"], "203.0.113.0/24", address, tenant_id=tenant_id)
    server = await db_module.create_dhcp_server(provider="kea", name="lab-kea", base_url="http://kea.example.com/")
    addresses = [
        "192.0.2.1",  # host address and allocation
        "192.0.2.2",  # host address, far
        "198.51.100.1",  # interface address
        "198.51.100.2",  # interface address, far
        "198.51.100.99",  # nothing
        "2001:db8::5",  # allocation written long
        "203.0.113.1",  # allocation of the tenant
        "203.0.113.2",  # allocation without a tenant
    ]
    await db_module.replace_dhcp_server_snapshot(
        int(server["id"]), scopes=[], leases=[{"address": a} for a in addresses]
    )
    return ids


def _by_address(result: dict) -> dict:
    return {
        e["address"]: (e["matched_by"], e["inventory_hostname"]) for name in ("known", "unknown") for e in result[name]
    }


def test_correlation_names_each_kind_of_match(dhcp_db):
    async def _go():
        await _seed_records()
        leases = await db_module.list_dhcp_leases(limit=None)
        result = await _correlate_leases_to_inventory(leases, ObjectScope(unrestricted=True))
        assert _by_address(result) == {
            "192.0.2.1": (["inventory", "ipam"], "near-sw"),
            "192.0.2.2": (["inventory"], "far-sw"),
            "198.51.100.1": (["interface"], "near-sw"),
            "198.51.100.2": (["interface"], "far-sw"),
            "198.51.100.99": ([], ""),
            "2001:db8::5": (["ipam"], ""),
            "203.0.113.1": (["ipam"], ""),
            "203.0.113.2": (["ipam"], ""),
        }
        assert [e["address"] for e in result["unknown"]] == ["198.51.100.99"]

    asyncio.run(_go())


def test_correlation_matches_only_records_a_scoped_caller_reads(dhcp_db, monkeypatch):
    async def _go():
        ids = await _seed_records()
        scope = ObjectScope(
            unrestricted=False,
            read_groups=frozenset({ids["near_group"]}),
            rules=(ScopeRule("ipam_allocation", "tenant", ids["tenant"]),),
        )
        leases = await db_module.list_dhcp_leases(limit=None)
        found = _by_address(await _correlate_leases_to_inventory(leases, scope))
        assert found["192.0.2.1"] == (["inventory", "ipam"], "near-sw")
        assert found["198.51.100.1"] == (["interface"], "near-sw")
        assert found["203.0.113.1"] == (["ipam"], "")
        for hidden in ("192.0.2.2", "198.51.100.2", "203.0.113.2"):
            assert found[hidden] == ([], "")

        # A DHCP server is in no group, so the route shows a scoped caller no lease.
        async def _request_scope(request):
            return request

        monkeypatch.setattr(dhcp_routes, "request_scope", _request_scope)
        answer = await dhcp_routes.dhcp_correlation_api(scope, server_id=None, limit=1000)
        assert answer == {"totals": {"known": 0, "unknown": 0}, "known": [], "unknown": []}

    asyncio.run(_go())


def test_correlation_totals_count_leases_past_the_limit(dhcp_db, monkeypatch):
    async def _go():
        await _seed_records()

        async def _request_scope(request):
            return request

        monkeypatch.setattr(dhcp_routes, "request_scope", _request_scope)
        answer = await dhcp_routes.dhcp_correlation_api(ObjectScope(unrestricted=True), server_id=None, limit=2)
        assert answer["totals"] == {"known": 7, "unknown": 1}
        assert [e["address"] for e in answer["known"]] == ["192.0.2.1", "192.0.2.2"]
        # The unknown lease sorts after the first two and is still listed.
        assert [e["address"] for e in answer["unknown"]] == ["198.51.100.99"]

    asyncio.run(_go())


def test_delete_dhcp_server_cascades_to_scopes_and_leases(dhcp_db):
    async def _go():
        server = await db_module.create_dhcp_server(
            provider="kea",
            name="Cascade",
            base_url="http://x",
            auth_type="none",
            auth_config={},
            enabled=True,
        )
        sid = int(server["id"])
        await db_module.replace_dhcp_server_snapshot(
            sid,
            scopes=[{"subnet": "10.0.0.0/24", "total_addresses": 254, "used_addresses": 1, "free_addresses": 253}],
            leases=[{"address": "10.0.0.1", "scope_subnet": "10.0.0.0/24"}],
        )
        ok = await db_module.delete_dhcp_server(sid)
        assert ok is True
        scopes = await db_module.list_dhcp_scopes(server_id=sid)
        leases = await db_module.list_dhcp_leases(server_id=sid)
        assert scopes == [] and leases == []

    asyncio.run(_go())


def test_kea_adapter_rejects_missing_base_url():
    server = {"provider": "kea", "base_url": "", "auth_type": "none", "verify_tls": 1}

    async def _fake_fetch(*args, **kwargs):
        return {}

    with pytest.raises(DhcpAdapterError):
        asyncio.run(collect_dhcp_snapshot(server, {}, fetch_json=_fake_fetch))


def test_a_cato_server_is_collection_fed(monkeypatch, request):
    """A Cato account's server is filled by its topology collection: listed
    like the others, never created by hand nor synced."""
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)
    assert is_collection_fed("cato") and is_collection_fed(" Cato ") and not is_collection_fed("kea")
    server = asyncio.run(db_module.create_dhcp_server(provider="cato", name="Demo (Cato)", base_url="cato:4242"))
    refused = admin.post(f"/api/dhcp/servers/{server['id']}/sync")
    assert refused.status_code == 409 and "collection_fed" in refused.text and "OPNsense" not in refused.text
    assert admin.post("/api/dhcp/servers", json={"provider": "cato", "name": "x"}).status_code == 400
    listed = [s for s in admin.get("/api/dhcp/servers").json()["servers"] if s["provider"] == "cato"]
    assert [s["name"] for s in listed] == ["Demo (Cato)"]


def test_dhcp_server_changes_are_audited_under_the_signed_in_user(monkeypatch, request):
    """Adding, editing, syncing and deleting a server each name the user in
    the audit log, and a new server records who created it."""
    from mcp_helpers import admin_client
    from pg_raw import fetchval

    async def _snapshot(server, auth_config):
        return {"summary": {"scope_count": 0, "lease_count": 0}, "scopes": [], "leases": []}

    monkeypatch.setattr(dhcp_routes, "collect_dhcp_snapshot", _snapshot)
    admin = admin_client(monkeypatch, request)
    made = admin.post(
        "/api/dhcp/servers", json={"provider": "kea", "name": "kea-audit", "base_url": "http://kea.example.com:8000"}
    )
    assert made.status_code == 200, made.text
    server_id = made.json()["id"]
    assert asyncio.run(fetchval("SELECT created_by FROM dhcp_servers WHERE id = $1", server_id)) == "admin"
    assert admin.patch(f"/api/dhcp/servers/{server_id}", json={"notes": "edited"}).status_code == 200
    assert admin.post(f"/api/dhcp/servers/{server_id}/sync").status_code == 200
    assert admin.delete(f"/api/dhcp/servers/{server_id}").status_code == 200

    events = [e for e in asyncio.run(db_module.get_audit_events(limit=50)) if e["category"] == "dhcp"]
    users = {e["action"]: e["user"] for e in events}
    assert users == {
        "server_create": "admin",
        "server_update": "admin",
        "server_sync": "admin",
        "server_delete": "admin",
    }


# ── The sync schedule ─────────────────────────────────────────────────────────


@pytest.fixture
def default_schedule(monkeypatch):
    monkeypatch.setattr(state, "DHCP_SYNC_CONFIG", dict(state.DHCP_SYNC_DEFAULTS))


def test_dhcp_sync_config_is_saved_and_loaded_at_start(monkeypatch, request, default_schedule):
    from mcp_helpers import admin_client

    woken: list[bool] = []
    monkeypatch.setattr(dhcp_routes, "wake_dhcp_sync", lambda: woken.append(True))
    admin = admin_client(monkeypatch, request)
    assert admin.get("/api/dhcp/sync-config").json()["config"] == state.DHCP_SYNC_DEFAULTS

    saved = admin.put("/api/dhcp/sync-config", json={"enabled": False, "interval_seconds": 900})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"ok": True, "config": {"enabled": False, "interval_seconds": 900}}
    assert woken == [True]
    assert asyncio.run(db_module.get_auth_setting("dhcp_sync")) == {"enabled": False, "interval_seconds": 900}
    # A field left out keeps its value.
    partial = admin.put("/api/dhcp/sync-config", json={"enabled": True})
    assert partial.json()["config"] == {"enabled": True, "interval_seconds": 900}
    audited = [e for e in asyncio.run(db_module.get_audit_events(limit=20)) if e["action"] == "update_sync_config"]
    assert audited and all(e["category"] == "dhcp" and e["user"] == "admin" for e in audited)

    # A restart: memory back to the defaults, then the startup load.
    state.DHCP_SYNC_CONFIG = dict(state.DHCP_SYNC_DEFAULTS)
    asyncio.run(app_module._load_persisted_security_settings())
    reloaded = admin.get("/api/dhcp/sync-config")
    assert reloaded.json()["config"] == {"enabled": True, "interval_seconds": 900}


def test_dhcp_sync_config_bounds(monkeypatch, request, default_schedule):
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)
    low = admin.put("/api/dhcp/sync-config", json={"interval_seconds": 1})
    assert low.json()["config"]["interval_seconds"] == state.DHCP_SYNC_MIN_INTERVAL
    high = admin.put("/api/dhcp/sync-config", json={"interval_seconds": 10**9})
    assert high.json()["config"]["interval_seconds"] == state.DHCP_SYNC_MAX_INTERVAL
    assert admin.put("/api/dhcp/sync-config", json={"interval_seconds": "soon"}).status_code == 422
    # A stored value that is no number keeps the default, so the start goes on.
    for bad in ("soon", None, [5]):
        assert state._sanitize_dhcp_sync_config({"enabled": False, "interval_seconds": bad}) == {
            "enabled": False,
            "interval_seconds": state.DHCP_SYNC_DEFAULTS["interval_seconds"],
        }
    assert state._sanitize_dhcp_sync_config(None) == state.DHCP_SYNC_DEFAULTS


def test_dhcp_sync_config_permissions(monkeypatch, request, default_schedule):
    from mcp_helpers import admin_client, user_client

    admin = admin_client(monkeypatch, request)
    reader = user_client(admin, "dhcp-reader", features=["ipam"])
    other = user_client(admin, "no-ipam", features=["topology"])
    assert reader.get("/api/dhcp/sync-config").status_code == 200
    assert reader.put("/api/dhcp/sync-config", json={"enabled": False}).status_code == 403
    assert other.get("/api/dhcp/sync-config").status_code == 403
    assert other.put("/api/dhcp/sync-config", json={"enabled": False}).status_code == 403
    assert state.DHCP_SYNC_CONFIG == state.DHCP_SYNC_DEFAULTS
    assert asyncio.run(db_module.get_auth_setting("dhcp_sync")) is None


@pytest.mark.asyncio
async def test_dhcp_sync_loop_applies_a_new_interval_at_once(monkeypatch):
    ran = asyncio.Event()

    async def _fake_pass():
        # Back to a long wait, so the loop does not run again in the test.
        state.DHCP_SYNC_CONFIG = {"enabled": True, "interval_seconds": 86400}
        ran.set()

    monkeypatch.setattr(app_module, "_dhcp_sync_pass", _fake_pass)
    monkeypatch.setattr(state, "DHCP_SYNC_MIN_INTERVAL", 0)
    monkeypatch.setattr(state, "DHCP_SYNC_CONFIG", {"enabled": True, "interval_seconds": 86400})
    loop_task = asyncio.create_task(app_module._dhcp_sync_loop())
    try:
        await asyncio.sleep(0.05)
        assert not ran.is_set()
        # What PUT /api/dhcp/sync-config does: a new schedule, then the wake.
        state.DHCP_SYNC_CONFIG = {"enabled": True, "interval_seconds": 0}
        dhcp_routes.wake_dhcp_sync()
        await asyncio.wait_for(ran.wait(), timeout=5)
    finally:
        loop_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await loop_task


# ── Searching and paging the leases ───────────────────────────────────────────


async def _seed_server(name: str, ranges: list[tuple[str, str]], leases=(), **kwargs) -> int:
    server = await db_module.create_dhcp_server(
        provider=kwargs.pop("provider", "kea"), name=name, base_url="http://dhcp.example.com/", **kwargs
    )
    scopes = [
        {"external_id": str(n), "subnet": "192.0.2.0/24", "range_start": start, "range_end": end}
        for n, (start, end) in enumerate(ranges)
    ]
    await db_module.replace_dhcp_server_snapshot(int(server["id"]), scopes=scopes, leases=list(leases))
    return int(server["id"])


def _conflicts(result: dict) -> list[tuple[str, str, str]]:
    return [(c["address"], c["record"]["kind"], c["server"]["name"]) for c in result["conflicts"]]


def test_range_conflicts_names_each_record_scope_and_lease(monkeypatch, request):
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)

    async def _seed():
        await _seed_records()
        # The range ends are inclusive; blank and backwards ranges are ignored.
        await _seed_server(
            "dc-kea",
            [("192.0.2.1", "192.0.2.2"), ("198.51.100.2", "198.51.100.2"), ("", ""), ("203.0.113.9", "203.0.113.1")],
            leases=[
                {"address": "192.0.2.1", "mac_address": "00:00:5e:00:53:01", "state": "active"},
                {"address": "192.0.2.2", "state": "expired"},
            ],
        )
        # A second server over the same address, and an IPv6 range.
        await _seed_server("dr-kea", [("192.0.2.2", "192.0.2.200"), ("2001:db8::1", "2001:db8::ff")])

    asyncio.run(_seed())
    body = admin.get("/api/dhcp/range-conflicts").json()
    assert _conflicts(body) == [
        ("192.0.2.1", "inventory", "dc-kea"),
        ("192.0.2.1", "ipam", "dc-kea"),
        ("192.0.2.2", "inventory", "dc-kea"),
        ("192.0.2.2", "inventory", "dr-kea"),
        ("198.51.100.2", "interface", "dc-kea"),
        ("2001:db8::5", "ipam", "dr-kea"),
    ]
    assert body["total"] == 6
    first = body["conflicts"][0]
    assert first["record"]["hostname"] == "near-sw"
    assert (first["scope"]["range_start"], first["scope"]["range_end"]) == ("192.0.2.1", "192.0.2.2")
    assert first["server"]["provider"] == "kea"
    assert first["lease"]["mac_address"] == "00:00:5e:00:53:01"
    # An expired lease holds nothing, and another server's lease is not this one's.
    assert [c["lease"] for c in body["conflicts"][2:4]] == [None, None]
    assert body["conflicts"][4]["record"]["interface"] == "Vlan10"


def test_range_conflicts_leaves_out_what_is_no_conflict(monkeypatch, request):
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)

    async def _seed():
        group_id = await db_module.create_group("lab")
        await db_module.add_host(group_id, "plain-sw", "192.0.2.10")
        await db_module.add_host(group_id, "vrf-sw", "192.0.2.11", vrf_name="blue")
        host_id = await db_module.add_host(group_id, "vrf-port-sw", "203.0.113.10")
        await db_module.replace_host_bindings(
            host_id,
            [
                {
                    "interface": "Vlan20",
                    "interface_key": "vlan20",
                    "address": "192.0.2.12",
                    "prefix_length": 24,
                    "network": "192.0.2.0/24",
                    "vrf_name": "blue",
                    "role": "primary",
                    "protocol": "",
                    "svi_vid": 20,
                }
            ],
            {},
        )
        source = await db_module.get_or_create_builtin_ipam_source()
        await db_module.create_local_ipam_allocation(source["id"], "192.0.2.0/24", "192.0.2.13", vrf_name="blue")
        await db_module.create_local_ipam_allocation(source["id"], "192.0.2.0/24", "192.0.2.20")
        await db_module.create_local_ipam_allocation(source["id"], "192.0.2.0/24", "192.0.2.30")
        await db_module.create_ipam_reservation("192.0.2.0/24", "192.0.2.20", "192.0.2.29")
        ranges = [("192.0.2.1", "192.0.2.99")]
        await _seed_server("off-kea", ranges, enabled=False)
        for provider in ("opnsense", "cato", "meraki"):
            await _seed_server(f"fed-{provider}", ranges, provider=provider)

    asyncio.run(_seed())
    assert admin.get("/api/dhcp/range-conflicts").json() == {"conflicts": [], "total": 0}
    asyncio.run(_seed_server("on-kea", [("192.0.2.1", "192.0.2.99")]))
    assert _conflicts(admin.get("/api/dhcp/range-conflicts").json()) == [
        ("192.0.2.10", "inventory", "on-kea"),
        ("192.0.2.30", "ipam", "on-kea"),
    ]


def test_range_conflicts_of_a_scoped_caller(monkeypatch, request):
    from mcp_helpers import admin_client, user_client

    admin = admin_client(monkeypatch, request)

    async def _seed():
        ids = await _seed_records()
        ids["server"] = await _seed_server(
            "dc-kea", [("192.0.2.1", "192.0.2.9"), ("198.51.100.1", "198.51.100.9"), ("203.0.113.1", "203.0.113.9")]
        )
        return ids

    ids = asyncio.run(_seed())
    reader = user_client(admin, "dhcp-ranges", features=["ipam"], read_groups=[ids["near_group"]])
    # A DHCP server is in no group, so a scoped caller sees no conflict.
    assert reader.get("/api/dhcp/range-conflicts").json() == {"conflicts": [], "total": 0}

    # Should a caller read the server, only the records it reads are named.
    scope = ObjectScope(
        unrestricted=False,
        read_groups=frozenset({ids["near_group"]}),
        rules=(ScopeRule("ipam_allocation", "tenant", ids["tenant"]),),
    )

    async def _servers(_request):
        return {ids["server"]}

    monkeypatch.setattr(dhcp_routes, "_visible_server_ids", _servers)
    found = _conflicts(asyncio.run(dhcp_routes.dhcp_range_conflicts_api(scope)))
    assert found == [
        ("192.0.2.1", "inventory", "dc-kea"),
        ("192.0.2.1", "ipam", "dc-kea"),
        ("198.51.100.1", "interface", "dc-kea"),
        ("203.0.113.1", "ipam", "dc-kea"),
    ]


def _seed_leases() -> tuple[int, int]:
    """Two servers; their ids. MACs are stored as various collections wrote them."""

    async def _go():
        ids = []
        for name in ("Kea-A", "Kea-B"):
            server = await db_module.create_dhcp_server(provider="kea", name=name, base_url="http://kea.example/")
            ids.append(int(server["id"]))
        await db_module.replace_dhcp_server_snapshot(
            ids[0],
            scopes=[],
            leases=[
                {"address": "192.0.2.10", "mac_address": "00:00:5e:00:53:0a", "hostname": "Print_Room"},
                {"address": "192.0.2.11", "mac_address": "00-00-5E-00-53-0B", "hostname": "laptop-7"},
                {"address": "2001:db8::5", "mac_address": "", "hostname": "printXroom"},
            ],
        )
        await db_module.replace_dhcp_server_snapshot(
            ids[1],
            scopes=[],
            leases=[{"address": "198.51.100.20", "mac_address": "0000.5e00.530c", "hostname": "camera"}],
        )
        return ids[0], ids[1]

    return asyncio.run(_go())


def _search(client, **params) -> tuple[list[str], int]:
    resp = client.get("/api/dhcp/leases", params=params)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return [lease["address"] for lease in body["leases"]], body["total"]


@pytest.mark.parametrize(
    ("q", "found"),
    [
        ("2.0.2.1", ["192.0.2.10", "192.0.2.11"]),
        ("2001:0DB8:0000:0000:0000:0000:0000:0005", ["2001:db8::5"]),
        ("00:00:5E:00:53:0B", ["192.0.2.11"]),
        ("00-00-5e-00-53-0a", ["192.0.2.10"]),
        ("0000.5e00.530a", ["192.0.2.10"]),
        ("00005e00530c", ["198.51.100.20"]),
        ("00005e-00530c", ["198.51.100.20"]),
        ("53:0c", ["198.51.100.20"]),
        ("LAPTOP", ["192.0.2.11"]),
        ("print_", ["192.0.2.10"]),  # "_" is itself, not "any character"
        ("%", []),
        ("  ", ["192.0.2.10", "192.0.2.11", "198.51.100.20", "2001:db8::5"]),
    ],
)
def test_dhcp_lease_search(monkeypatch, request, q, found):
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)
    _seed_leases()
    assert _search(admin, q=q) == (found, len(found))


@pytest.mark.parametrize(
    ("q", "found"),
    [
        # Separators say where the bytes are: "53:0c" is no part of "05:30:c0".
        ("53:0c", ["203.0.113.2"]),
        ("53-0C", ["203.0.113.2"]),
        ("53:0", ["203.0.113.2"]),
        ("0:53:0c", ["203.0.113.2"]),
        ("5:30:c0", ["203.0.113.1"]),
        ("05:30:", ["203.0.113.1"]),
        ("5e05.30c0", ["203.0.113.1"]),
        ("e05.30c0", ["203.0.113.1"]),
        ("5e0.530c", []),
        ("05e-0530c0", ["203.0.113.1"]),
        ("5e0-0530c", []),
        ("1:00:00:5e:00:53:0c", []),
        # Digits with no separator match anywhere.
        ("530c", ["203.0.113.1", "203.0.113.2"]),
    ],
)
def test_dhcp_lease_search_keeps_mac_separators_in_place(monkeypatch, request, q, found):
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)

    async def _seed() -> None:
        server = await db_module.create_dhcp_server(provider="kea", name="kea-mac", base_url="http://kea.example/")
        await db_module.replace_dhcp_server_snapshot(
            int(server["id"]),
            scopes=[],
            leases=[
                {"address": "203.0.113.1", "mac_address": "00:00:5e:05:30:c0", "hostname": "badge-reader"},
                {"address": "203.0.113.2", "mac_address": "0000.5e00.530c", "hostname": "door-panel"},
            ],
        )

    asyncio.run(_seed())
    assert _search(admin, q=q) == (found, len(found))


def test_dhcp_lease_paging_and_total(monkeypatch, request):
    from mcp_helpers import admin_client

    admin = admin_client(monkeypatch, request)
    first, _ = _seed_leases()
    everything = ["192.0.2.10", "192.0.2.11", "198.51.100.20", "2001:db8::5"]
    # A caller that sends none of the new parameters gets the same rows.
    assert _search(admin) == (everything, 4)
    assert _search(admin, limit=3) == (everything[:3], 4)
    assert _search(admin, limit=3, offset=3) == (everything[3:], 4)
    assert _search(admin, offset=10) == ([], 4)
    assert _search(admin, server_id=first, q="192.0.2", limit=1, offset=1) == (["192.0.2.11"], 2)
    assert admin.get("/api/dhcp/leases?offset=-1").status_code == 422


def test_dhcp_leases_of_a_scoped_user(monkeypatch, request):
    from mcp_helpers import admin_client, user_client

    admin = admin_client(monkeypatch, request)
    _, second = _seed_leases()
    group = asyncio.run(db_module.create_group("Branch"))
    scoped_reader = user_client(admin, "dhcp-scoped", features=["ipam"], read_groups=[group])
    # A DHCP server belongs to no inventory group: no lease and no count.
    assert _search(scoped_reader) == ([], 0)
    assert _search(scoped_reader, q="camera") == ([], 0)

    # A caller who reads only some servers: the limit counts only their rows,
    # though another server's addresses sort first.
    async def _only_second(_request):
        return {second}

    monkeypatch.setattr(dhcp_routes, "_visible_server_ids", _only_second)
    assert _search(scoped_reader, limit=1) == (["198.51.100.20"], 1)
