"""Topology feature tests.

Covers:
  1. _parse_cdp_address helper (binary → IPv4, hex fallback, bad input)
  2. _build_snmp_auth with v2c and v3 configs
  3. _discover_neighbors orchestration with mocked SNMP walks
  4. Topology DB CRUD (upsert, get, delete, resolve)
  5. GET /api/topology graph response structure
  6. POST /api/topology/discover/{group_id} with serialized DB writes
  7. GET /api/topology/host/{host_id}
"""

from __future__ import annotations

import asyncio
import json
import socket
from typing import cast
from unittest.mock import AsyncMock, patch

import netcontrol.app as app_module
import netcontrol.routes.inventory as inventory_module
import netcontrol.routes.snmp as snmp_module
import netcontrol.routes.state as state_module
import netcontrol.routes.topology as topology_module
import pytest
import routes.database as db_module
from fastapi import Request


@pytest.fixture(autouse=True)
def _clear_topology_caches():
    """get_topology / utilization now use short-TTL module caches keyed by
    group_id. Clear them around each test so a cached result from one case
    can't leak into the next (they mostly use group_id=None)."""
    topology_module.invalidate_topology_cache()
    topology_module._UTIL_CACHE.clear()
    yield
    topology_module.invalidate_topology_cache()
    topology_module._UTIL_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_meraki_snapshots(monkeypatch):
    """These tests mock the discovery tables only. Keep Meraki snapshots that
    happen to be in the database under test out of the graph they assert on."""
    import netcontrol.routes.meraki_topology as meraki_module

    monkeypatch.setattr(meraki_module, "latest_snapshots", AsyncMock(return_value=[]))


# ── Helpers ──────────────────────────────────────────────────────────────────


class DummyRequest:
    def __init__(self):
        self.cookies = {}
        self.state = type("S", (), {"correlation_id": "test-corr"})()


# ═════════════════════════════════════════════════════════════════════════════
# 1. _parse_cdp_address
# ═════════════════════════════════════════════════════════════════════════════


def test_parse_cdp_address_ipv4():
    """4-byte binary should convert to dotted IPv4."""
    raw = bytes([10, 0, 1, 1])
    assert app_module._parse_cdp_address(raw) == "10.0.1.1"


def test_parse_cdp_address_ipv4_zeros():
    raw = bytes([0, 0, 0, 0])
    assert app_module._parse_cdp_address(raw) == "0.0.0.0"


def test_parse_cdp_address_non_4byte_returns_hex():
    """Non-4-byte binary should return hex string."""
    raw = bytes([0xDE, 0xAD, 0xBE, 0xEF, 0x01])
    assert app_module._parse_cdp_address(raw) == "deadbeef01"


def test_parse_cdp_address_bad_input_returns_str():
    """Non-bytes input should return str() fallback."""
    assert app_module._parse_cdp_address("not-binary") == "not-binary"


def test_parse_cdp_address_empty_bytes():
    raw = bytes([])
    result = app_module._parse_cdp_address(raw)
    assert result == ""  # empty hex


# ═════════════════════════════════════════════════════════════════════════════
# 2. _build_snmp_auth
# ═════════════════════════════════════════════════════════════════════════════


def test_build_snmp_auth_disabled():
    result = app_module._build_snmp_auth({"enabled": False})
    assert result is None


def test_build_snmp_auth_v2c():
    cfg = {"enabled": True, "version": "2c", "community": "public", "port": 161, "timeout_seconds": 2.0, "retries": 1}
    result = app_module._build_snmp_auth(cfg)
    if not app_module.PYSMNP_AVAILABLE:
        assert result is None
        return
    assert result is not None
    auth_data, version, port, timeout, retries = result
    assert version == "2c"
    assert port == 161
    assert retries == 1


def test_build_snmp_auth_v2c_empty_community():
    cfg = {"enabled": True, "version": "2c", "community": "", "port": 161, "timeout_seconds": 2.0, "retries": 0}
    result = app_module._build_snmp_auth(cfg)
    if not app_module.PYSMNP_AVAILABLE:
        assert result is None
        return
    assert result is None


def test_build_snmp_auth_v3():
    cfg = {
        "enabled": True,
        "version": "3",
        "port": 161,
        "timeout_seconds": 2.0,
        "retries": 0,
        "v3": {
            "username": "admin",
            "auth_protocol": "sha",
            "auth_password": "authpass",
            "priv_protocol": "aes128",
            "priv_password": "privpass",
        },
    }
    result = app_module._build_snmp_auth(cfg)
    if not app_module.PYSMNP_AVAILABLE:
        assert result is None
        return
    assert result is not None
    _, version, _, _, _ = result
    assert version == "3"


def test_build_snmp_auth_v3_missing_username():
    cfg = {
        "enabled": True,
        "version": "3",
        "port": 161,
        "timeout_seconds": 2.0,
        "retries": 0,
        "v3": {"username": "", "auth_password": "pass"},
    }
    result = app_module._build_snmp_auth(cfg)
    if not app_module.PYSMNP_AVAILABLE:
        assert result is None
        return
    assert result is None


# ═════════════════════════════════════════════════════════════════════════════
# 3. _discover_neighbors (mocked SNMP walks)
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_discover_neighbors_cdp(monkeypatch):
    """CDP discovery should parse ifName + CDP tables into neighbor dicts."""
    cdp_device_id_base = "1.3.6.1.4.1.9.9.23.1.2.1.1.6"
    cdp_address_base = "1.3.6.1.4.1.9.9.23.1.2.1.1.4"
    cdp_port_base = "1.3.6.1.4.1.9.9.23.1.2.1.1.7"
    cdp_platform_base = "1.3.6.1.4.1.9.9.23.1.2.1.1.8"

    walk_responses = {
        "1.3.6.1.2.1.31.1.1.1.1": {
            "1.3.6.1.2.1.31.1.1.1.1.1": "GigabitEthernet0/1",
            "1.3.6.1.2.1.31.1.1.1.1.2": "GigabitEthernet0/2",
        },
        cdp_device_id_base: {
            f"{cdp_device_id_base}.1.1": "switch-b.example.com",
        },
        cdp_address_base: {
            f"{cdp_address_base}.1.1": bytes([192, 168, 1, 2]),
        },
        cdp_port_base: {
            f"{cdp_port_base}.1.1": "Gi0/1",
        },
        cdp_platform_base: {
            f"{cdp_platform_base}.1.1": "cisco WS-C3750",
        },
        # LLDP tables - empty
        "1.0.8802.1.1.2.1.4.1.1.9": {},
        "1.0.8802.1.1.2.1.4.1.1.7": {},
        "1.0.8802.1.1.2.1.4.1.1.8": {},
        "1.0.8802.1.1.2.1.4.1.1.10": {},
        "1.0.8802.1.1.2.1.4.2.1.4": {},
    }

    async def fake_snmp_walk(ip, timeout_s, cfg, base_oid, max_rows=500, engine=None):
        return walk_responses.get(base_oid, {})

    monkeypatch.setattr(app_module, "_snmp_walk", fake_snmp_walk)
    monkeypatch.setattr(snmp_module, "_snmp_walk", fake_snmp_walk)

    neighbors, _if_stats = await app_module._discover_neighbors(
        host_id=10,
        ip_address="10.0.0.1",
        snmp_config={"enabled": True, "version": "2c", "community": "public"},
        timeout_seconds=2.0,
    )

    assert len(neighbors) == 1
    n = neighbors[0]
    assert n["source_host_id"] == 10
    assert n["source_ip"] == "10.0.0.1"
    assert n["local_interface"] == "GigabitEthernet0/1"
    assert n["remote_device_name"] == "switch-b.example.com"
    assert n["remote_ip"] == "192.168.1.2"
    assert n["remote_interface"] == "Gi0/1"
    assert n["protocol"] == "cdp"
    assert n["remote_platform"] == "cisco WS-C3750"


@pytest.mark.asyncio
async def test_discover_neighbors_lldp(monkeypatch):
    """LLDP discovery should produce neighbor entries when CDP is empty."""
    lldp_sys_name_base = "1.0.8802.1.1.2.1.4.1.1.9"
    lldp_port_id_base = "1.0.8802.1.1.2.1.4.1.1.7"
    lldp_port_desc_base = "1.0.8802.1.1.2.1.4.1.1.8"
    lldp_sys_desc_base = "1.0.8802.1.1.2.1.4.1.1.10"

    walk_responses = {
        "1.3.6.1.2.1.31.1.1.1.1": {
            "1.3.6.1.2.1.31.1.1.1.1.3": "eth0",
        },
        # CDP - empty
        "1.3.6.1.4.1.9.9.23.1.2.1.1.6": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.4": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.7": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.8": {},
        # LLDP entries indexed by timeMark.localPortNum.index
        lldp_sys_name_base: {
            f"{lldp_sys_name_base}.0.3.1": "router-a",
        },
        lldp_port_id_base: {
            f"{lldp_port_id_base}.0.3.1": "ge-0/0/0",
        },
        lldp_port_desc_base: {
            f"{lldp_port_desc_base}.0.3.1": "uplink",
        },
        lldp_sys_desc_base: {
            f"{lldp_sys_desc_base}.0.3.1": "Juniper JunOS",
        },
        "1.0.8802.1.1.2.1.4.2.1.4": {},
    }

    async def fake_snmp_walk(ip, timeout_s, cfg, base_oid, max_rows=500, engine=None):
        return walk_responses.get(base_oid, {})

    monkeypatch.setattr(app_module, "_snmp_walk", fake_snmp_walk)
    monkeypatch.setattr(snmp_module, "_snmp_walk", fake_snmp_walk)

    neighbors, _if_stats = await app_module._discover_neighbors(
        host_id=20,
        ip_address="10.0.0.2",
        snmp_config={"enabled": True},
        timeout_seconds=2.0,
    )

    assert len(neighbors) == 1
    n = neighbors[0]
    assert n["protocol"] == "lldp"
    assert n["remote_device_name"] == "router-a"
    assert n["local_interface"] == "eth0"
    # LLDP uses port_desc ("uplink") over port_id ("ge-0/0/0") when both present
    assert n["remote_interface"] == "uplink"


@pytest.mark.asyncio
async def test_discover_neighbors_empty_walks(monkeypatch):
    """No neighbors found should return empty list."""

    async def fake_snmp_walk(ip, timeout_s, cfg, base_oid, max_rows=500, engine=None):
        return {}

    monkeypatch.setattr(app_module, "_snmp_walk", fake_snmp_walk)
    monkeypatch.setattr(snmp_module, "_snmp_walk", fake_snmp_walk)

    neighbors, _if_stats = await app_module._discover_neighbors(
        host_id=1,
        ip_address="10.0.0.1",
        snmp_config={"enabled": True},
        timeout_seconds=2.0,
    )
    assert neighbors == []


@pytest.mark.asyncio
async def test_discover_neighbors_ospf(monkeypatch):
    """OSPF neighbor discovery should produce entries with protocol=ospf."""
    ospf_rtr_id_base = "1.3.6.1.2.1.14.10.1.3"
    ospf_state_base = "1.3.6.1.2.1.14.10.1.6"

    walk_responses = {
        # ifName - empty (no L2 data needed for OSPF)
        "1.3.6.1.2.1.31.1.1.1.1": {},
        # CDP - empty
        "1.3.6.1.4.1.9.9.23.1.2.1.1.6": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.4": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.7": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.8": {},
        # LLDP - empty
        "1.0.8802.1.1.2.1.4.1.1.9": {},
        "1.0.8802.1.1.2.1.4.1.1.7": {},
        "1.0.8802.1.1.2.1.4.1.1.8": {},
        "1.0.8802.1.1.2.1.4.1.1.10": {},
        "1.0.8802.1.1.2.1.4.2.1.4": {},
        # OSPF neighbor table
        ospf_rtr_id_base: {
            f"{ospf_rtr_id_base}.10.0.0.2.0": "1.1.1.2",
        },
        ospf_state_base: {
            f"{ospf_state_base}.10.0.0.2.0": "8",
        },
        # BGP - empty
        "1.3.6.1.2.1.15.3.1.2": {},
        "1.3.6.1.2.1.15.3.1.9": {},
    }

    async def fake_snmp_walk(ip, timeout_s, cfg, base_oid, max_rows=500, engine=None):
        return walk_responses.get(base_oid, {})

    monkeypatch.setattr(app_module, "_snmp_walk", fake_snmp_walk)
    monkeypatch.setattr(snmp_module, "_snmp_walk", fake_snmp_walk)

    neighbors, _if_stats = await app_module._discover_neighbors(
        host_id=1,
        ip_address="10.0.0.1",
        snmp_config={"enabled": True},
        timeout_seconds=2.0,
    )

    assert len(neighbors) == 1
    n = neighbors[0]
    assert n["protocol"] == "ospf"
    assert n["remote_ip"] == "10.0.0.2"
    assert n["remote_device_name"] == "1.1.1.2"  # router ID


@pytest.mark.asyncio
async def test_discover_neighbors_bgp(monkeypatch):
    """BGP peer discovery should produce entries with protocol=bgp."""
    bgp_state_base = "1.3.6.1.2.1.15.3.1.2"
    bgp_as_base = "1.3.6.1.2.1.15.3.1.9"

    walk_responses = {
        "1.3.6.1.2.1.31.1.1.1.1": {},
        # CDP - empty
        "1.3.6.1.4.1.9.9.23.1.2.1.1.6": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.4": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.7": {},
        "1.3.6.1.4.1.9.9.23.1.2.1.1.8": {},
        # LLDP - empty
        "1.0.8802.1.1.2.1.4.1.1.9": {},
        "1.0.8802.1.1.2.1.4.1.1.7": {},
        "1.0.8802.1.1.2.1.4.1.1.8": {},
        "1.0.8802.1.1.2.1.4.1.1.10": {},
        "1.0.8802.1.1.2.1.4.2.1.4": {},
        # OSPF - empty
        "1.3.6.1.2.1.14.10.1.3": {},
        "1.3.6.1.2.1.14.10.1.6": {},
        # BGP peer table
        bgp_state_base: {
            f"{bgp_state_base}.172.16.0.2": "6",
        },
        bgp_as_base: {
            f"{bgp_as_base}.172.16.0.2": "65001",
        },
    }

    async def fake_snmp_walk(ip, timeout_s, cfg, base_oid, max_rows=500, engine=None):
        return walk_responses.get(base_oid, {})

    monkeypatch.setattr(app_module, "_snmp_walk", fake_snmp_walk)
    monkeypatch.setattr(snmp_module, "_snmp_walk", fake_snmp_walk)

    neighbors, _if_stats = await app_module._discover_neighbors(
        host_id=1,
        ip_address="10.0.0.1",
        snmp_config={"enabled": True},
        timeout_seconds=2.0,
    )

    assert len(neighbors) == 1
    n = neighbors[0]
    assert n["protocol"] == "bgp"
    assert n["remote_ip"] == "172.16.0.2"
    assert n["remote_device_name"] == "AS65001"
    # Two peers in one AS stay two stored links (unique per interface pair).
    assert n["remote_interface"] == "172.16.0.2"
    assert "AS 65001" in n["remote_platform"]


@pytest.mark.asyncio
async def test_discover_neighbors_deduplicates_cdp_lldp(monkeypatch):
    """Same neighbor on same interface via both CDP and LLDP should keep CDP."""
    cdp_device_id_base = "1.3.6.1.4.1.9.9.23.1.2.1.1.6"
    lldp_sys_name_base = "1.0.8802.1.1.2.1.4.1.1.9"

    walk_responses = {
        "1.3.6.1.2.1.31.1.1.1.1": {
            "1.3.6.1.2.1.31.1.1.1.1.1": "Gi0/1",
        },
        cdp_device_id_base: {
            f"{cdp_device_id_base}.1.1": "peer-switch",
        },
        "1.3.6.1.4.1.9.9.23.1.2.1.1.4": {
            "1.3.6.1.4.1.9.9.23.1.2.1.1.4.1.1": bytes([10, 0, 0, 5]),
        },
        "1.3.6.1.4.1.9.9.23.1.2.1.1.7": {
            "1.3.6.1.4.1.9.9.23.1.2.1.1.7.1.1": "Gi0/2",
        },
        "1.3.6.1.4.1.9.9.23.1.2.1.1.8": {},
        lldp_sys_name_base: {
            f"{lldp_sys_name_base}.0.1.1": "peer-switch",
        },
        "1.0.8802.1.1.2.1.4.1.1.7": {
            "1.0.8802.1.1.2.1.4.1.1.7.0.1.1": "Gi0/2",
        },
        "1.0.8802.1.1.2.1.4.1.1.8": {},
        "1.0.8802.1.1.2.1.4.1.1.10": {},
        "1.0.8802.1.1.2.1.4.2.1.4": {},
    }

    async def fake_snmp_walk(ip, timeout_s, cfg, base_oid, max_rows=500, engine=None):
        return walk_responses.get(base_oid, {})

    monkeypatch.setattr(app_module, "_snmp_walk", fake_snmp_walk)
    monkeypatch.setattr(snmp_module, "_snmp_walk", fake_snmp_walk)

    neighbors, _if_stats = await app_module._discover_neighbors(
        host_id=1,
        ip_address="10.0.0.1",
        snmp_config={"enabled": True},
        timeout_seconds=2.0,
    )

    # Should have CDP entry; LLDP duplicate filtered out
    cdp_entries = [n for n in neighbors if n["protocol"] == "cdp"]
    lldp_entries = [n for n in neighbors if n["protocol"] == "lldp"]
    assert len(cdp_entries) >= 1
    # LLDP for same peer on same local interface should be deduplicated
    for lldp in lldp_entries:
        matching_cdp = [
            c
            for c in cdp_entries
            if c["remote_device_name"] == lldp["remote_device_name"] and c["local_interface"] == lldp["local_interface"]
        ]
        assert len(matching_cdp) == 0, "LLDP duplicate of CDP entry should be filtered"


# ═════════════════════════════════════════════════════════════════════════════
# 4. Topology DB CRUD
# ═════════════════════════════════════════════════════════════════════════════


@pytest.fixture
async def topo_db():
    """Set up the schema for topology tests."""
    await db_module.init_db()

    # Insert a group and two hosts for FK references
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (1, 'core')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, status) "
            "VALUES (100, 1, 'sw-core-01', '10.0.1.1', 'cisco_ios', 'online')"
        )
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type, status) "
            "VALUES (200, 1, 'sw-dist-01', '10.0.1.2', 'cisco_ios', 'online')"
        )
        await db.commit()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_upsert_and_get_topology_link(topo_db):
    link_id = await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="10.0.1.2",
        target_device_name="sw-dist-01",
        target_interface="Gi0/1",
        protocol="cdp",
        target_platform="WS-C3750",
    )
    assert link_id > 0

    links = await db_module.get_topology_links()
    assert len(links) == 1
    assert links[0]["source_host_id"] == 100
    assert links[0]["target_device_name"] == "sw-dist-01"
    assert links[0]["protocol"] == "cdp"


@pytest.mark.asyncio
async def test_upsert_topology_link_deduplicates(topo_db):
    """Upserting same source+interface+target should update, not duplicate."""
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="10.0.1.2",
        target_device_name="sw-dist-01",
        target_interface="Gi0/1",
        protocol="cdp",
    )
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="10.0.1.99",
        target_device_name="sw-dist-01",
        target_interface="Gi0/1",
        protocol="lldp",
    )
    links = await db_module.get_topology_links()
    assert len(links) == 1
    # Should have the updated values
    assert links[0]["target_ip"] == "10.0.1.99"
    assert links[0]["protocol"] == "lldp"


@pytest.mark.asyncio
async def test_get_topology_links_filter_by_group(topo_db):
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="10.0.1.2",
        target_device_name="sw-dist-01",
        target_interface="Gi0/1",
    )
    # Group 1 should return the link
    links = await db_module.get_topology_links(group_id=1)
    assert len(links) == 1

    # Group 999 should return nothing
    links = await db_module.get_topology_links(group_id=999)
    assert len(links) == 0


@pytest.mark.asyncio
async def test_get_topology_links_for_host(topo_db):
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=200,
        target_ip="10.0.1.2",
        target_device_name="sw-dist-01",
        target_interface="Gi0/1",
    )
    # Source host
    links = await db_module.get_topology_links_for_host(100)
    assert len(links) == 1
    # Target host
    links = await db_module.get_topology_links_for_host(200)
    assert len(links) == 1
    # Unrelated host
    links = await db_module.get_topology_links_for_host(999)
    assert len(links) == 0


@pytest.mark.asyncio
async def test_delete_topology_links_for_host(topo_db):
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="",
        target_device_name="peer-a",
        target_interface="eth0",
    )
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/2",
        target_host_id=None,
        target_ip="",
        target_device_name="peer-b",
        target_interface="eth0",
    )
    deleted = await db_module.delete_topology_links_for_host(100)
    assert deleted == 2
    links = await db_module.get_topology_links()
    assert len(links) == 0


@pytest.mark.asyncio
async def test_delete_all_topology_links(topo_db):
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="",
        target_device_name="a",
        target_interface="eth0",
    )
    await db_module.upsert_topology_link(
        source_host_id=200,
        source_ip="10.0.1.2",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="",
        target_device_name="b",
        target_interface="eth0",
    )
    deleted = await db_module.delete_all_topology_links()
    assert deleted == 2


@pytest.mark.asyncio
async def test_resolve_topology_target_host_ids(topo_db):
    """resolve should match target_ip to hosts.ip_address."""
    await db_module.upsert_topology_link(
        source_host_id=100,
        source_ip="10.0.1.1",
        source_interface="Gi0/1",
        target_host_id=None,
        target_ip="10.0.1.2",
        target_device_name="sw-dist-01",
        target_interface="Gi0/1",
    )
    resolved = await db_module.resolve_topology_target_host_ids()
    assert resolved >= 1

    links = await db_module.get_topology_links()
    assert links[0]["target_host_id"] == 200


# ═════════════════════════════════════════════════════════════════════════════
# 5. GET /api/topology graph response
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_get_topology_builds_graph(monkeypatch):
    """get_topology should produce nodes + edges from DB links."""
    fake_links = [
        {
            "id": 1,
            "source_host_id": 10,
            "target_host_id": None,
            "target_device_name": "ext-switch",
            "target_ip": "172.16.0.1",
            "target_platform": "cisco WS-C2960",
            "source_interface": "Gi0/1",
            "target_interface": "Gi0/2",
            "protocol": "cdp",
        },
    ]
    fake_hosts = [
        {
            "id": 10,
            "hostname": "core-sw",
            "ip_address": "10.0.0.1",
            "device_type": "cisco_ios",
            "group_id": 1,
            "status": "online",
        },
    ]
    fake_groups = [{"id": 1, "name": "Core"}]

    monkeypatch.setattr(app_module.db, "get_topology_links", AsyncMock(return_value=fake_links))
    monkeypatch.setattr(app_module.db, "get_hosts_by_ids", AsyncMock(return_value=fake_hosts))
    monkeypatch.setattr(app_module.db, "get_all_groups", AsyncMock(return_value=fake_groups))
    monkeypatch.setattr(app_module.db, "get_interface_stats_by_hosts", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_topology_changes_count", AsyncMock(return_value=0))
    monkeypatch.setattr(app_module.db, "get_ipam_overview", AsyncMock(return_value={"subnets": []}))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    result = json.loads((await topology_module.get_topology(group_id=None)).body)

    assert "nodes" in result
    assert "edges" in result
    assert len(result["edges"]) == 1

    # Should have 2 nodes: inventory host + external neighbor
    node_ids = {n["id"] for n in result["nodes"]}
    assert 10 in node_ids
    assert "ext_ext-switch" in node_ids

    ext_node = next(n for n in result["nodes"] if n["id"] == "ext_ext-switch")
    assert ext_node["in_inventory"] is False
    assert ext_node["label"] == "ext-switch"

    inv_node = next(n for n in result["nodes"] if n["id"] == 10)
    assert inv_node["in_inventory"] is True
    assert inv_node["group_name"] == "Core"

    edge = result["edges"][0]
    assert edge["from"] == 10
    assert edge["to"] == "ext_ext-switch"
    assert edge["label"] == "Gi0/1 -- Gi0/2"


@pytest.mark.asyncio
async def test_get_topology_empty(monkeypatch):
    """Empty links should return empty nodes and edges."""
    monkeypatch.setattr(app_module.db, "get_topology_links", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_hosts_by_ids", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_all_groups", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_interface_stats_by_hosts", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_topology_changes_count", AsyncMock(return_value=0))
    monkeypatch.setattr(app_module.db, "get_ipam_overview", AsyncMock(return_value={"subnets": []}))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    result = json.loads((await topology_module.get_topology(group_id=None)).body)
    assert result == {"nodes": [], "edges": [], "unacknowledged_changes": 0}


@pytest.mark.asyncio
async def test_get_topology_enriches_nodes_with_ipam_utilization(monkeypatch):
    fake_links = [
        {
            "id": 1,
            "source_host_id": 10,
            "target_host_id": None,
            "target_device_name": "ext-switch",
            "target_ip": "172.16.0.1",
            "target_platform": "cisco WS-C2960",
            "source_interface": "Gi0/1",
            "target_interface": "Gi0/2",
            "protocol": "cdp",
        },
    ]
    fake_hosts = [
        {
            "id": 10,
            "hostname": "core-sw",
            "ip_address": "10.0.0.1/24",
            "device_type": "cisco_ios",
            "group_id": 1,
            "status": "online",
        },
    ]
    fake_groups = [{"id": 1, "name": "Core"}]
    fake_ipam = {
        "subnets": [
            {
                "subnet": "10.0.0.0/24",
                "utilization_pct": 73.2,
                "source_types": ["inventory", "external"],
            },
            {
                "subnet": "172.16.0.0/24",
                "utilization_pct": 41.0,
                "source_types": ["inventory"],
            },
        ]
    }

    monkeypatch.setattr(app_module.db, "get_topology_links", AsyncMock(return_value=fake_links))
    monkeypatch.setattr(app_module.db, "get_hosts_by_ids", AsyncMock(return_value=fake_hosts))
    monkeypatch.setattr(app_module.db, "get_all_groups", AsyncMock(return_value=fake_groups))
    monkeypatch.setattr(app_module.db, "get_interface_stats_by_hosts", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_topology_changes_count", AsyncMock(return_value=0))
    monkeypatch.setattr(app_module.db, "get_ipam_overview", AsyncMock(return_value=fake_ipam))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    result = json.loads((await topology_module.get_topology(group_id=None)).body)

    inv_node = next(n for n in result["nodes"] if n["id"] == 10)
    assert inv_node["ipam_subnet"] == "10.0.0.0/24"
    assert inv_node["ipam_utilization_pct"] == 73.2
    assert "inventory" in inv_node["ipam_source_types"]

    ext_node = next(n for n in result["nodes"] if n["id"] == "ext_ext-switch")
    assert ext_node["ipam_subnet"] == "172.16.0.0/24"
    assert ext_node["ipam_utilization_pct"] == 41.0


def test_neighbor_is_end_device_by_capabilities():
    end_device = topology_module.neighbor_is_end_device
    # LLDP letters and CDP words; a phone bridges its PC port and is still a phone.
    assert end_device("B,T") and end_device("T") and end_device("Host Phone Two-port Mac Relay")
    assert end_device("S") and end_device("Host") and end_device("S,O")
    assert not end_device("B,R") and not end_device("B,W") and not end_device("Router Switch IGMP")
    assert not end_device("Trans-Bridge Source-Route-Bridge IGMP") and not end_device("B")
    # Not read: the map draws what it cannot classify.
    assert not end_device("") and not end_device(None)
    assert not end_device("", platform="cisco WS-C2960X", ip="", protocol="lldp")
    assert not end_device("", platform="", ip="10.0.0.5", protocol="lldp")
    assert not end_device("", platform="", ip="", protocol="cdp")
    # A name and nothing else over LLDP: a workstation or server's host agent.
    assert end_device("", platform="", ip="", protocol="lldp")
    assert end_device(None, platform=None, ip=None, protocol="lldp")
    assert topology_module._mac_digits("a846.9d22.8c9e") == "a8469d228c9e"
    assert topology_module._mac_digits("A8:46:9D:22:8C:9E") == "a8469d228c9e"
    assert topology_module._mac_digits("deadbeefcafe") == "deadbeefcafe"
    assert topology_module._mac_digits("abc-def-012345") == "" and topology_module._mac_digits("LABSW01-TEST-4") == ""


@pytest.mark.asyncio
async def test_get_topology_one_node_per_address_for_a_shared_name_and_end_devices(monkeypatch):
    """A neighbor name several addresses print is one node per address, not
    one node cabling every switch that sees it; CDP / LLDP capabilities mark
    the end devices the map leaves out by default."""

    def link(link_id, src, name, ip, capabilities, src_iface, tgt_iface, platform=""):
        return {
            "id": link_id,
            "source_host_id": src,
            "target_host_id": None,
            "target_device_name": name,
            "target_ip": ip,
            "target_platform": platform,
            "target_capabilities": capabilities,
            "source_interface": src_iface,
            "target_interface": tgt_iface,
            "protocol": "lldp",
        }

    fake_links = [
        link(1, 10, "Polycom VVX 250", "10.0.5.1", "B,T", "Gi1/0/1", "1"),
        link(2, 10, "Polycom VVX 250", "10.0.5.2", "B,T", "Gi1/0/2", "1"),
        link(3, 20, "Polycom VVX 250", "10.0.5.3", "B,T", "Gi1/0/3", "1"),
        # One address: one shared node, as before.
        link(4, 10, "core-rtr", "10.0.0.254", "Router Switch IGMP", "Te1/1/1", "Te1/0/1", "cisco ISR4451"),
        link(5, 20, "core-rtr", "10.0.0.254", "Router Switch IGMP", "Te1/1/1", "Te1/0/2", "cisco ISR4451"),
        link(6, 10, "cam-7", "", "S", "Gi1/0/7", "eth0"),
        # Capabilities not read (SNMP discovery): drawn as before.
        link(7, 20, "legacy-sw", "10.0.9.9", "", "Gi1/0/9", "Gi0/1"),
        # A workstation's LLDP agent: a name and nothing else.
        link(8, 20, "DESKTOP-A5G1FQS", "", "", "Gi1/0/10", "b42e.9900.0001"),
    ]
    fake_hosts = [
        {
            "id": 10,
            "hostname": "acc-1",
            "ip_address": "10.0.0.1",
            "device_type": "cisco_ios",
            "group_id": 1,
            "status": "online",
        },
        {
            "id": 20,
            "hostname": "acc-2",
            "ip_address": "10.0.0.2",
            "device_type": "cisco_ios",
            "group_id": 1,
            "status": "online",
        },
    ]
    monkeypatch.setattr(app_module.db, "get_topology_links", AsyncMock(return_value=fake_links))
    monkeypatch.setattr(app_module.db, "get_hosts_by_ids", AsyncMock(return_value=fake_hosts))
    monkeypatch.setattr(app_module.db, "get_all_groups", AsyncMock(return_value=[{"id": 1, "name": "Access"}]))
    monkeypatch.setattr(app_module.db, "get_interface_stats_by_hosts", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_topology_changes_count", AsyncMock(return_value=0))
    monkeypatch.setattr(app_module.db, "get_ipam_overview", AsyncMock(return_value={"subnets": []}))
    monkeypatch.setattr(topology_module, "db", app_module.db)
    topology_module.invalidate_topology_cache()

    result = json.loads((await topology_module.get_topology(group_id=None)).body)
    nodes = {n["id"]: n for n in result["nodes"]}
    phones = sorted(k for k in nodes if str(k).startswith("ext_polycom vvx 250"))
    assert phones == [f"ext_polycom vvx 250@10.0.5.{i}" for i in (1, 2, 3)]
    assert all(nodes[k]["end_device"] is True and nodes[k]["device_category"] == "phone" for k in phones)
    assert nodes["ext_core-rtr"]["end_device"] is False and nodes["ext_core-rtr"]["device_category"] == "router"
    assert nodes["ext_cam-7"]["end_device"] is True and nodes["ext_cam-7"]["device_category"] == ""
    assert nodes["ext_legacy-sw"]["end_device"] is False
    assert nodes["ext_desktop-a5g1fqs"]["end_device"] is True
    assert len(result["edges"]) == 8
    assert {e["to"] for e in result["edges"] if e["id"] in (4, 5)} == {"ext_core-rtr"}


@pytest.mark.asyncio
async def test_get_topology_draws_one_link_for_a_meraki_ap_seen_by_cdp_and_lldp(monkeypatch):
    """A Catalyst hears a Meraki access point over CDP (named by its MAC) and
    LLDP (named by its name), with two port names: one cable, one link."""
    import netcontrol.routes.meraki_topology as meraki_module

    def link(link_id, name, src_iface, tgt_iface, protocol):
        return {
            "id": link_id,
            "source_host_id": 10,
            "target_host_id": None,
            "target_device_name": name,
            "target_ip": "",
            "source_interface": src_iface,
            "target_interface": tgt_iface,
            "protocol": protocol,
        }

    fake_links = [
        link(1, "lobby-ap", "Gi1/0/5", "0", "lldp"),
        link(2, "00005e005301", "GigabitEthernet1/0/5", "Port 0", "cdp"),
        # The access point's second port is a second cable.
        link(3, "lobby-ap", "Gi1/0/6", "1", "lldp"),
        # A phone and the PC behind it share a port and stay two links.
        link(4, "phone-1", "Gi1/0/7", "Port 1", "cdp"),
        link(5, "pc-1", "Gi1/0/7", "eth0", "lldp"),
    ]
    switch = {
        "id": 10,
        "hostname": "acc-1",
        "ip_address": "192.0.2.1",
        "device_type": "cisco_ios",
        "group_id": 1,
        "status": "online",
    }
    ap = {"id": "d:Q2XX-0000-0001", "kind": "wireless", "label": "lobby-ap", "mac": "00:00:5e:00:53:01", "site": "N1"}
    snapshot = {"provider": "meraki", "sites": [{"id": "N1", "name": "HQ"}], "nodes": [ap], "edges": []}
    monkeypatch.setattr(meraki_module, "latest_snapshots", AsyncMock(return_value=[(3, snapshot)]))
    monkeypatch.setattr(app_module.db, "get_topology_links", AsyncMock(return_value=fake_links))
    monkeypatch.setattr(app_module.db, "get_hosts_by_ids", AsyncMock(return_value=[switch]))
    monkeypatch.setattr(app_module.db, "get_all_groups", AsyncMock(return_value=[{"id": 1, "name": "Access"}]))
    monkeypatch.setattr(app_module.db, "get_interface_stats_by_hosts", AsyncMock(return_value=[]))
    monkeypatch.setattr(app_module.db, "get_topology_changes_count", AsyncMock(return_value=0))
    monkeypatch.setattr(app_module.db, "get_ipam_overview", AsyncMock(return_value={"subnets": []}))

    result = json.loads((await topology_module.get_topology(group_id=None)).body)
    ap_id = "meraki:3:d:Q2XX-0000-0001"
    assert ap_id in {n["id"] for n in result["nodes"]}
    # CDP's row is the one kept.
    assert sorted(e["id"] for e in result["edges"] if e["to"] == ap_id) == [2, 3]
    assert sorted(e["id"] for e in result["edges"] if e["to"] != ap_id) == [4, 5]


def test_one_link_per_neighbor_keeps_what_may_be_separate_cables():
    edges = [
        {"id": 1, "from": 1, "to": 2, "protocol": "cdp", "source_interface": "Gi1/0/1", "target_interface": "uplink"},
        {"id": 2, "from": 1, "to": 2, "protocol": "cdp", "source_interface": "Gi1/0/2", "target_interface": "uplink"},
        {"id": 3, "from": 1, "to": 2, "protocol": "ospf", "source_interface": "Gi1/0/1"},
        {"id": 4, "from": 1, "to": 2, "protocol": "lldp", "source_interface": ""},
        {"id": 5, "from": 1, "to": 2, "protocol": "lldp", "source_interface": ""},
        {"id": 6, "from": 1, "to": 2, "protocol": "lldp", "source_interface": "Gi1/0/1", "source": "meraki"},
    ]
    assert topology_module._one_link_per_neighbor(edges) == edges


# ═════════════════════════════════════════════════════════════════════════════
# 6. POST /api/topology/discover/{group_id}
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_discover_topology_for_group_serializes_writes(monkeypatch):
    """Discovery should do concurrent SNMP walks then sequential DB writes."""
    fake_group = {"id": 1, "name": "core"}
    fake_hosts = [
        {
            "id": 100,
            "hostname": "sw1",
            "ip_address": "10.0.0.1",
            "device_type": "cisco_ios",
            "status": "online",
            "address_confirmed": 1,
        },
        {
            "id": 200,
            "hostname": "sw2",
            "ip_address": "10.0.0.2",
            "device_type": "cisco_ios",
            "status": "online",
            "address_confirmed": 1,
        },
    ]

    monkeypatch.setattr(app_module.db, "get_group", AsyncMock(return_value=fake_group))
    monkeypatch.setattr(app_module.db, "get_hosts_for_group", AsyncMock(return_value=fake_hosts))

    def resolve_snmp_fn(gid):
        return {"enabled": True, "version": "2c", "community": "public"}

    monkeypatch.setattr(app_module, "_resolve_snmp_discovery_config", resolve_snmp_fn)
    monkeypatch.setattr(state_module, "_resolve_snmp_discovery_config", resolve_snmp_fn)

    # Track call order to verify sequential DB writes
    call_log = []

    async def fake_discover(host_id, ip, cfg, timeout_seconds=5.0):
        call_log.append(("discover", host_id))
        neighbors = [
            {
                "source_host_id": host_id,
                "source_ip": ip,
                "local_interface": "Gi0/1",
                "remote_device_name": f"peer-{host_id}",
                "remote_ip": "",
                "remote_interface": "eth0",
                "protocol": "cdp",
                "remote_platform": "",
            }
        ]
        return neighbors, []  # (neighbors, if_stats)

    async def fake_replace(host_id, links):
        call_log.append(("replace", host_id, len(links)))
        return len(links)

    async def fake_resolve():
        call_log.append(("resolve",))
        return 0

    monkeypatch.setattr(app_module, "_discover_neighbors", fake_discover)
    monkeypatch.setattr(topology_module, "_discover_neighbors", fake_discover)
    monkeypatch.setattr(app_module.db, "replace_topology_links_for_host", fake_replace)
    monkeypatch.setattr(app_module.db, "resolve_topology_target_host_ids", fake_resolve)
    monkeypatch.setattr(app_module.db, "get_topology_links_for_host", AsyncMock(return_value=[]))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    result = await topology_module.discover_topology_for_group(1)

    assert result["hosts_scanned"] == 2
    assert result["links_discovered"] == 2
    assert result["errors"] == 0

    # DB writes (batched replace per host) should come AFTER all discovers
    discover_indices = [i for i, entry in enumerate(call_log) if entry[0] == "discover"]
    db_write_indices = [i for i, entry in enumerate(call_log) if entry[0] == "replace"]
    assert len(db_write_indices) == 2  # one batched write per host
    assert max(discover_indices) < min(db_write_indices), "All SNMP walks should complete before any DB writes"


@pytest.mark.asyncio
async def test_discover_topology_for_group_handles_snmp_errors(monkeypatch):
    """Hosts that fail SNMP should be counted as errors, not crash."""
    monkeypatch.setattr(app_module.db, "get_group", AsyncMock(return_value={"id": 1, "name": "core"}))
    monkeypatch.setattr(
        app_module.db,
        "get_hosts_for_group",
        AsyncMock(
            return_value=[
                {
                    "id": 100,
                    "hostname": "sw1",
                    "ip_address": "10.0.0.1",
                    "device_type": "cisco_ios",
                    "status": "online",
                    "address_confirmed": 1,
                },
            ]
        ),
    )

    def resolve_snmp_fn(gid):
        return {"enabled": True, "version": "2c", "community": "public"}

    monkeypatch.setattr(app_module, "_resolve_snmp_discovery_config", resolve_snmp_fn)
    monkeypatch.setattr(state_module, "_resolve_snmp_discovery_config", resolve_snmp_fn)

    async def failing_discover(*args, **kwargs):
        raise TimeoutError("SNMP timeout")

    monkeypatch.setattr(app_module, "_discover_neighbors", failing_discover)
    monkeypatch.setattr(topology_module, "_discover_neighbors", failing_discover)
    monkeypatch.setattr(app_module.db, "resolve_topology_target_host_ids", AsyncMock(return_value=0))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    result = await topology_module.discover_topology_for_group(1)
    assert result["errors"] == 1
    assert result["links_discovered"] == 0


# ═════════════════════════════════════════════════════════════════════════════
# 7. GET /api/topology/host/{host_id}
# ═════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_get_host_topology(monkeypatch):
    fake_host = {"id": 100, "hostname": "sw1", "ip_address": "10.0.0.1"}
    fake_links = [
        {
            "id": 1,
            "source_host_id": 100,
            "target_device_name": "peer",
            "source_interface": "Gi0/1",
            "target_interface": "eth0",
            "protocol": "cdp",
        },
    ]

    monkeypatch.setattr(app_module.db, "get_host", AsyncMock(return_value=fake_host))
    monkeypatch.setattr(app_module.db, "get_topology_links_for_host", AsyncMock(return_value=fake_links))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    result = await topology_module.get_host_topology(100)
    assert result["host"]["hostname"] == "sw1"
    assert len(result["links"]) == 1


@pytest.mark.asyncio
async def test_get_host_topology_not_found(monkeypatch):
    monkeypatch.setattr(app_module.db, "get_host", AsyncMock(return_value=None))
    monkeypatch.setattr(topology_module, "db", app_module.db)

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await topology_module.get_host_topology(999)
    assert exc.value.status_code == 404


# ═════════════════════════════════════════════════════════════════════════════
# _correlate_fdb_topology - inferred (FDB+ARP) link discovery
# ═════════════════════════════════════════════════════════════════════════════
#
# Three hosts:
#   id=1 sw-a (10.0.0.1, MAC aa:aa:aa:aa:aa:01 on Gi1/0/1)
#   id=2 sw-b (10.0.0.2, MAC bb:bb:bb:bb:bb:02 on Gi1/0/2)
#   id=3 sw-c (10.0.0.3) - ifPhysAddress not yet collected; only known via ARP
#
# Each test sets up the DB stubs the correlator reads:
#   db.list_snmp_data_sources(host_id, "interface") -> ifPhysAddress per host
#   db.get_arp_table_for_host(host_id) -> ARP entries
#   db.get_mac_table_for_host(host_id) -> FDB entries

import json as _json


def _make_hosts():
    return [
        {"id": 1, "hostname": "sw-a", "ip_address": "10.0.0.1"},
        {"id": 2, "hostname": "sw-b", "ip_address": "10.0.0.2"},
        {"id": 3, "hostname": "sw-c", "ip_address": "10.0.0.3"},
    ]


def _iface_source(idx, name, mac):
    return {
        "instance_key": str(idx),
        "name": name,
        "instance_label": name,
        "oids_json": _json.dumps({"mac": mac}),
    }


def _patch_db(monkeypatch, *, sources_by_host, mac_by_host, arp_by_host):
    async def _list_sources(host_id, ds_type):
        assert ds_type == "interface"
        return list(sources_by_host.get(host_id, []))

    async def _get_macs(host_id):
        return list(mac_by_host.get(host_id, []))

    async def _get_arps(host_id):
        return list(arp_by_host.get(host_id, []))

    monkeypatch.setattr(topology_module.db, "list_snmp_data_sources", _list_sources)
    monkeypatch.setattr(topology_module.db, "get_mac_table_for_host", _get_macs)
    monkeypatch.setattr(topology_module.db, "get_arp_table_for_host", _get_arps)


@pytest.mark.asyncio
async def test_correlate_fdb_single_owner_emits_inferred_edge(monkeypatch):
    """Port that learns exactly one inventory device's MAC → one inferred edge."""
    hosts = _make_hosts()
    _patch_db(
        monkeypatch,
        sources_by_host={
            1: [_iface_source(1, "Gi1/0/1", "aa:aa:aa:aa:aa:01")],
            2: [_iface_source(2, "Gi1/0/2", "bb:bb:bb:bb:bb:02")],
            3: [],
        },
        mac_by_host={
            # sw-a's port Gi1/0/24 sees only sw-b's interface MAC
            1: [{"mac_address": "bb:bb:bb:bb:bb:02", "port_name": "Gi1/0/24"}],
            2: [],
            3: [],
        },
        arp_by_host={1: [], 2: [], 3: []},
    )

    out = await topology_module._correlate_fdb_topology(hosts, existing_neighbors_by_host={})
    assert 1 in out and len(out[1]) == 1
    edge = out[1][0]
    assert edge["protocol"] == "inferred-fdb"
    assert edge["local_interface"] == "Gi1/0/24"
    assert edge["remote_device_name"] == "sw-b"
    assert edge["remote_interface"] == "Gi1/0/2"


@pytest.mark.asyncio
async def test_correlate_fdb_multi_owner_port_skipped(monkeypatch):
    """Trunk/uplink port (sees MACs of multiple inventory devices) → no edge."""
    hosts = _make_hosts()
    _patch_db(
        monkeypatch,
        sources_by_host={
            1: [_iface_source(1, "Gi1/0/1", "aa:aa:aa:aa:aa:01")],
            2: [_iface_source(2, "Gi1/0/2", "bb:bb:bb:bb:bb:02")],
            3: [_iface_source(3, "Gi1/0/3", "cc:cc:cc:cc:cc:03")],
        },
        mac_by_host={
            1: [
                {"mac_address": "bb:bb:bb:bb:bb:02", "port_name": "Gi1/0/24"},
                {"mac_address": "cc:cc:cc:cc:cc:03", "port_name": "Gi1/0/24"},
            ],
            2: [],
            3: [],
        },
        arp_by_host={1: [], 2: [], 3: []},
    )

    out = await topology_module._correlate_fdb_topology(hosts, existing_neighbors_by_host={})
    assert out == {}


@pytest.mark.asyncio
async def test_correlate_fdb_self_mac_ignored(monkeypatch):
    """A device's own interface MAC seen on its own FDB must not produce a self-loop."""
    hosts = _make_hosts()
    _patch_db(
        monkeypatch,
        sources_by_host={
            1: [_iface_source(1, "Gi1/0/1", "aa:aa:aa:aa:aa:01")],
            2: [_iface_source(2, "Gi1/0/2", "bb:bb:bb:bb:bb:02")],
            3: [],
        },
        mac_by_host={
            # sw-a's FDB shows its own MAC on Gi1/0/1 (typical "self" entry)
            1: [{"mac_address": "aa:aa:aa:aa:aa:01", "port_name": "Gi1/0/1"}],
            2: [],
            3: [],
        },
        arp_by_host={1: [], 2: [], 3: []},
    )

    out = await topology_module._correlate_fdb_topology(hosts, existing_neighbors_by_host={})
    assert out == {}


@pytest.mark.asyncio
async def test_correlate_fdb_skips_cdp_lldp_covered_interfaces(monkeypatch):
    """Don't emit inferred edges where a CDP or LLDP edge already exists."""
    hosts = _make_hosts()
    _patch_db(
        monkeypatch,
        sources_by_host={
            1: [_iface_source(1, "Gi1/0/1", "aa:aa:aa:aa:aa:01")],
            2: [_iface_source(2, "Gi1/0/2", "bb:bb:bb:bb:bb:02")],
            3: [],
        },
        mac_by_host={
            1: [{"mac_address": "bb:bb:bb:bb:bb:02", "port_name": "Gi1/0/24"}],
            2: [],
            3: [],
        },
        arp_by_host={1: [], 2: [], 3: []},
    )

    existing = {
        1: [
            {
                "local_interface": "Gi1/0/24",
                "remote_device_name": "sw-b",
                "remote_interface": "Gi1/0/2",
                "protocol": "cdp",
            }
        ],
    }
    out = await topology_module._correlate_fdb_topology(hosts, existing_neighbors_by_host=existing)
    assert out == {}


@pytest.mark.asyncio
async def test_correlate_fdb_arp_fallback_when_iface_mac_missing(monkeypatch):
    """When ifPhysAddress for sw-c is unknown but ARP shows its IP→MAC, an inferred edge to sw-c is still produced."""
    hosts = _make_hosts()
    _patch_db(
        monkeypatch,
        sources_by_host={
            1: [_iface_source(1, "Gi1/0/1", "aa:aa:aa:aa:aa:01")],
            2: [_iface_source(2, "Gi1/0/2", "bb:bb:bb:bb:bb:02")],
            3: [],  # no ifPhysAddress collected for sw-c yet
        },
        mac_by_host={
            # sw-a sees an unknown MAC on Gi1/0/30; ARP on sw-a will tell us that
            # MAC belongs to 10.0.0.3 (== sw-c).
            1: [{"mac_address": "cc:cc:cc:cc:cc:99", "port_name": "Gi1/0/30"}],
            2: [],
            3: [],
        },
        arp_by_host={
            1: [{"ip_address": "10.0.0.3", "mac_address": "cc:cc:cc:cc:cc:99"}],
            2: [],
            3: [],
        },
    )

    out = await topology_module._correlate_fdb_topology(hosts, existing_neighbors_by_host={})
    assert 1 in out and len(out[1]) == 1
    edge = out[1][0]
    assert edge["remote_device_name"] == "sw-c"
    assert edge["remote_ip"] == "10.0.0.3"
    assert edge["protocol"] == "inferred-fdb"
    # interface unknown via ARP-only path
    assert edge["remote_interface"] == ""
