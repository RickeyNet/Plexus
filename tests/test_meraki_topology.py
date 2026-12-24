"""Tests for the Meraki topology integration.

Covers the whole pipeline with no network access:
  * MerakiClient - pagination, 429 retry, redirect/base-URL trust rules
  * collector    - best-effort endpoints, secret scrubbing, network filters
  * normalize    - nodes/links/VPN/sections/layout from the sample organization
  * html_export  - self-contained document with safely embedded JSON
  * unified      - merge into the Topology graph, node details, deep search,
                   whole-topology export snapshot
  * HTTP API     - org CRUD (write-only key), sample build, merged /api/topology,
                   node details, deep search, HTML export
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import netcontrol.app as app_module
import pytest
import routes.database as db_module
from netcontrol.integrations.meraki.client import MerakiApiError, MerakiClient, pacer_for_org, validate_base_url
from netcontrol.integrations.meraki.clients import client_records, search_entry
from netcontrol.integrations.meraki.collector import collect_organization, sanitize_options, scrub_secrets
from netcontrol.integrations.meraki.enrich import enrich_snapshot, load_inventory_index, show_commands_for
from netcontrol.integrations.meraki.forwarding import UPLINK_NAT_MODE, appliance_block, meraki_addresses
from netcontrol.integrations.meraki.html_export import export_filename, render_topology_html
from netcontrol.integrations.meraki.normalize import VPN_PEER_SITE_ID, InventoryIndex, build_snapshot
from netcontrol.integrations.meraki.sample import build_sample_raw
from netcontrol.integrations.meraki.subnets import site_gateways, subnet_index, subnets_containing
from netcontrol.integrations.meraki.unified import (
    build_search_index,
    external_key,
    graph_to_snapshot,
    meraki_graph_id,
    merge_meraki_into_graph,
    node_details,
    search_index,
)
from netcontrol.integrations.remote_users import directory_entry, directory_section

import pg_raw
from viewer_harness import run_viewer

# ── Client ───────────────────────────────────────────────────────────────────


def _client(handler, **kwargs) -> MerakiClient:
    kwargs.setdefault("requests_per_second", 10)
    return MerakiClient("test-key", transport=httpx.MockTransport(handler), **kwargs)


@pytest.mark.asyncio
async def test_client_sends_bearer_and_follows_pagination():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["Authorization"] == "Bearer test-key"
        if "startingAfter" not in str(request.url):
            link = '<https://api.meraki.com/api/v1/organizations/1/networks?perPage=2&startingAfter=b>; rel="next"'
            return httpx.Response(200, json=[{"id": "a"}, {"id": "b"}], headers={"Link": link})
        return httpx.Response(200, json=[{"id": "c"}])

    async with _client(handler) as client:
        items = await client.get_all("organizations/1/networks", per_page=2)
    assert [i["id"] for i in items] == ["a", "b", "c"]
    assert len(seen) == 2 and "perPage=2" in seen[0]


@pytest.mark.asyncio
async def test_client_retries_rate_limit_then_succeeds(monkeypatch):
    import netcontrol.integrations.meraki.client as client_module

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(client_module.asyncio, "sleep", _no_sleep)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"ok": True})

    async with _client(handler) as client:
        assert await client.get("organizations/1") == {"ok": True}
        assert client.stats["rate_limited"] == 2


@pytest.mark.asyncio
async def test_clients_of_one_organization_share_the_request_schedule(monkeypatch):
    """A collection and a scan of one organization pace themselves on one
    schedule, and the Retry-After of a 429 holds both."""
    import netcontrol.integrations.meraki.client as client_module

    sleeps: list[float] = []

    async def _record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(client_module.asyncio, "sleep", _record_sleep)
    monkeypatch.setattr(client_module.time, "monotonic", lambda: 100.0)
    org = {"id": 7, "org_id": "1", "base_url": ""}
    assert pacer_for_org(org) is not pacer_for_org({"id": 8, "org_id": "2", "base_url": ""})
    answers = [httpx.Response(200, json={}), httpx.Response(200, json={})]

    def handler(_request: httpx.Request) -> httpx.Response:
        return answers.pop(0)

    async with (
        _client(handler, requests_per_second=8, pacer=pacer_for_org(org)) as collection,
        _client(handler, requests_per_second=8, pacer=pacer_for_org(org)) as scan,
    ):
        await collection.get("organizations/1")
        await scan.get("organizations/1")
        # The second client waits for the slot after the first one's.
        assert sleeps == [0.125]

        del sleeps[:]
        answers.extend([httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json={})])
        await collection.get("organizations/1")
        answers.append(httpx.Response(200, json={}))
        await scan.get("organizations/1")
    # collection: its slot, Retry-After, then the first slot after the hold;
    # scan: the slot after that one, not its own schedule.
    assert sleeps == pytest.approx([0.25, 2.0, 2.0, 2.125])

    async with _client(handler, requests_per_second=8) as alone:
        answers.append(httpx.Response(200, json={}))
        del sleeps[:]
        await alone.get("organizations/1")
    assert sleeps == []


@pytest.mark.asyncio
async def test_client_raises_with_status_and_does_not_retry_4xx():
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(404, json={"errors": ["not found"]})

    async with _client(handler) as client:
        with pytest.raises(MerakiApiError) as excinfo:
            await client.get("networks/x/appliance/vlans")
    assert excinfo.value.status_code == 404
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_client_follows_meraki_redirect_but_refuses_foreign_host():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.meraki.com" and request.url.path.endswith("/shard"):
            return httpx.Response(302, headers={"Location": "https://n123.meraki.com/api/v1/shard"})
        if request.url.host == "n123.meraki.com":
            # The API key must survive a same-domain redirect.
            assert request.headers["Authorization"] == "Bearer test-key"
            return httpx.Response(200, json={"shard": True})
        return httpx.Response(302, headers={"Location": "https://evil.example.com/steal"})

    async with _client(handler) as client:
        assert await client.get("shard") == {"shard": True}
        with pytest.raises(MerakiApiError, match="untrusted host"):
            await client.get("elsewhere")


def test_base_url_must_be_https_meraki():
    assert validate_base_url("") == "https://api.meraki.com/api/v1"
    assert validate_base_url("https://api.meraki.cn/api/v1/") == "https://api.meraki.cn/api/v1"
    for bad in ("http://api.meraki.com/api/v1", "https://evil.example.com/api/v1", "https://notmeraki.com.evil.io"):
        with pytest.raises(ValueError):
            validate_base_url(bad)


# ── Collector ────────────────────────────────────────────────────────────────


def test_scrub_secrets_removes_nested_secret_keys():
    payload = {
        "name": "Guest",
        "psk": "hunter2",
        "radiusServers": [{"host": "10.0.0.1", "secret": "s3cret"}],
        "peers": [{"name": "aws", "secret": "ipsec-shared", "publicIp": "192.0.2.1"}],
    }
    cleaned = scrub_secrets(payload)
    assert "hunter2" not in json.dumps(cleaned) and "s3cret" not in json.dumps(cleaned)
    assert cleaned["peers"][0] == {"name": "aws", "publicIp": "192.0.2.1"}


def test_scrub_secrets_uses_the_shared_secret_key_names():
    """The key rules of netcontrol.secret_keys: separators and case do not
    matter, a reference to a secret (an id, a flag) is kept."""
    payload = {
        "communityString": "example-community",
        "private_key": "example-key",
        "api-key": "example-api-key",
        "pskGroupId": "12",
        "passwordEnabled": True,
        "users": [{"username": "monitor", "passphrase": "example-phrase"}],
    }
    assert scrub_secrets(payload) == {
        "pskGroupId": "12",
        "passwordEnabled": True,
        "users": [{"username": "monitor"}],
    }


def test_sanitize_options_clamps_and_defaults():
    opts = sanitize_options({"requests_per_second": 500, "max_concurrency": 0, "network_tags": "a, b ,", "bogus": 1})
    assert opts["requests_per_second"] == 10.0
    assert opts["max_concurrency"] == 1
    assert opts["network_tags"] == ["a", "b"]
    assert "bogus" not in opts
    assert sanitize_options(None)["include_lldp_cdp"] is True


@pytest.mark.asyncio
async def test_collect_organization_is_best_effort_and_filters_networks():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        routes = {
            "organizations/1": {"id": "1", "name": "Acme"},
            "organizations/1/networks": [
                {"id": "N1", "name": "HQ", "productTypes": ["appliance", "switch"], "tags": ["prod"]},
                {"id": "N2", "name": "Lab", "productTypes": ["appliance"], "tags": ["lab"]},
            ],
            "organizations/1/devices": [
                {"serial": "S1", "name": "hq-mx", "model": "MX68", "networkId": "N1", "productType": "appliance"},
                {"serial": "S2", "name": "lab-mx", "model": "MX68", "networkId": "N2", "productType": "appliance"},
            ],
            "organizations/1/appliance/vpn/thirdPartyVPNPeers": {"peers": [{"name": "aws", "secret": "shh"}]},
            "networks/N1/appliance/vlans": [{"id": 10, "name": "Data", "subnet": "10.0.10.0/24"}],
            "networks/N1/clients": [{"mac": "aa:bb:cc:00:00:01", "ip": "10.0.10.50", "recentDeviceSerial": "S1"}],
        }
        if path == "networks/N1/clients":
            assert request.url.params["timespan"] == "86400" and request.url.params["perPage"] == "1000"
        if path in routes:
            return httpx.Response(200, json=routes[path])
        if path == "networks/N1/appliance/staticRoutes":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        return httpx.Response(404, json={"errors": ["n/a"]})

    progress: list[dict] = []
    async with _client(handler, max_retries=0) as client:
        raw = await collect_organization(client, "1", {"network_tags": ["prod"]}, progress.append)

    assert [n["id"] for n in raw["networks"]] == ["N1"]
    assert [d["serial"] for d in raw["devices"]] == ["S1"]
    assert raw["networks_detail"]["N1"]["vlans"][0]["subnet"] == "10.0.10.0/24"
    assert raw["networks_detail"]["N1"]["clients"][0]["mac"] == "aa:bb:cc:00:00:01"
    # 404s are "not applicable" and silent; the 403 is a recorded warning.
    assert [e["status"] for e in raw["errors"]] == [403]
    assert "shh" not in json.dumps(raw)
    assert progress and progress[-1]["phase"] == "collected"


@pytest.mark.asyncio
async def test_collect_organization_fails_when_inventory_unreadable():
    async with _client(lambda _r: httpx.Response(401), max_retries=0) as client:
        with pytest.raises(MerakiApiError) as excinfo:
            await collect_organization(client, "1")
    assert excinfo.value.status_code == 401


# ── Snapshot builder ─────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def snapshot() -> dict:
    inventory = InventoryIndex(
        [{"id": 7, "hostname": "core-sw1", "ip_address": "10.0.0.2", "device_type": "cisco_xe", "serial_number": ""}],
        [],
    )
    return build_snapshot(build_sample_raw(branches=6), inventory)


def _section(entity: dict, title: str) -> dict:
    return next(s for s in entity["sections"] if s["title"] == title)


def test_snapshot_counts_and_kinds(snapshot):
    summary = snapshot["summary"]
    assert summary["sites"] == 8
    assert summary["devices_by_kind"]["appliance"] == 8
    assert summary["external_neighbors"] == 1
    assert summary["inventory_matches"] == 1
    assert summary["vpn_tunnels"] > 0 and summary["lan_links"] > 0 and summary["wan_uplinks"] > 0


def test_snapshot_links_reference_known_nodes_and_are_positioned(snapshot):
    ids = {n["id"] for n in snapshot["nodes"]}
    assert all(e["a"] in ids and e["b"] in ids for e in snapshot["edges"])
    sites = {s["id"]: s for s in snapshot["sites"]}
    positions = set()
    for node in snapshot["nodes"]:
        site = sites[node["site"]]
        assert site["x"] <= node["x"] <= site["x"] + site["w"]
        assert site["y"] <= node["y"] <= site["y"] + site["h"]
        positions.add((node["x"], node["y"]))
    assert len(positions) == len(snapshot["nodes"]), "two nodes share a position"


def test_snapshot_vpn_tunnels_are_deduplicated_and_peers_grouped(snapshot):
    vpn_pairs = [frozenset((e["a"], e["b"])) for e in snapshot["edges"] if e["kind"] == "vpn"]
    assert len(vpn_pairs) == len(set(vpn_pairs))
    peer = next(n for n in snapshot["nodes"] if n["kind"] == "vpn_peer")
    assert peer["site"] == VPN_PEER_SITE_ID and peer["label"] == "AWS-Transit"
    assert any(e["kind"] == "vpn3p" and peer["id"] in (e["a"], e["b"]) for e in snapshot["edges"])
    # An unreachable peer on either side marks the tunnel unreachable.
    assert any(e["kind"] == "vpn" and e["status"] == "unreachable" for e in snapshot["edges"])


def test_snapshot_site_sections_cover_vlans_vpn_and_routes(snapshot):
    site = next(s for s in snapshot["sites"] if s["name"] == "Branch-Atlanta")
    assert site["vpn_mode"] == "spoke"
    vlans = _section(site, "VLANs")
    assert ["10", "Data"] == vlans["rows"][0][:2]
    routes = _section(site, "Effective routes (derived)")
    types = {row[1] for row in routes["rows"]}
    assert {"Connected", "Static", "AutoVPN", "Default"} <= types
    assert _section(site, "VPN peers")["rows"]
    assert _section(site, "Layer 3 firewall rules")["rows"][0][-1] == "Guest isolation"


def test_snapshot_external_neighbor_matches_inventory(snapshot):
    external = next(n for n in snapshot["nodes"] if n["kind"] == "external")
    assert external["label"] == "core-sw1.example.net"
    assert external["inventory"]["host_id"] == 7
    assert any(e["kind"] == "lan" and external["id"] in (e["a"], e["b"]) for e in snapshot["edges"])
    assert "_info" not in external


def test_snapshot_switch_has_ports_and_appliance_inherits_site(snapshot):
    switch = next(n for n in snapshot["nodes"] if n["kind"] == "switch")
    assert len(_section(switch, "Switch ports")["rows"]) == 24
    appliance = next(n for n in snapshot["nodes"] if n["kind"] == "appliance")
    assert appliance["site_sections"] is True
    assert _section(appliance, "WAN uplinks")["rows"]


def test_snapshot_has_clients_and_port_vlans(snapshot):
    switch = next(n for n in snapshot["nodes"] if n["kind"] == "switch")
    clients = _section(switch, "Clients (MAC/ARP)")
    assert clients["columns"][:4] == ["MAC", "IP", "VLAN", "Port"]
    assert len(clients["rows"]) == 3 and all(row[0].startswith("3c:22:fb:") for row in clients["rows"])
    port_vlans = _section(switch, "VLANs on ports")
    assert port_vlans["columns"] == ["VLAN", "Access ports", "Voice ports", "Native on trunks"]
    assert port_vlans["rows"] and all(row[0].isdigit() for row in port_vlans["rows"])
    # Every port lands under the VLAN it is configured for.
    listed = {p for row in port_vlans["rows"] for p in (row[1] + ", " + row[3]).split(", ") if p}
    assert listed == {row[0] for row in _section(switch, "Switch ports")["rows"]}
    wireless = next(n for n in snapshot["nodes"] if n["kind"] == "wireless")
    assert _section(wireless, "Clients (MAC/ARP)")["rows"][0][6] == "Guest"
    # The site (shown on its appliance) lists every client with where it was seen.
    site = next(s for s in snapshot["sites"] if s["id"] == switch["site"])
    network_clients = _section(site, "Network clients (MAC/ARP)")
    assert network_clients["columns"][-1] == "Seen on"
    assert any(row[-1] == switch["label"] for row in network_clients["rows"])


# ── Client records (MAC tracking) ────────────────────────────────────────────


def test_client_records_normalize_and_deduplicate():
    raw = {
        "networks": [{"id": "N1", "name": "Branch"}],
        "devices": [{"serial": "Q2-SW", "name": "branch-sw1"}],
        "networks_detail": {
            "N1": {
                "clients": [
                    {
                        "mac": "AA-BB-CC-00-00-01",
                        "ip": "10.1.1.5",
                        "vlan": "20",
                        "switchport": "7",
                        "user": "jdoe",
                        "recentDeviceSerial": "Q2-SW",
                        "firstSeen": 1767225600,
                        "lastSeen": "2026-01-02T03:04:05Z",
                    },
                    # The same MAC again, seen earlier: the later sighting wins.
                    {"mac": "aabb.cc00.0001", "ip": "10.1.1.9", "lastSeen": "2026-01-01T00:00:00Z"},
                    {"mac": "aa:bb:cc:00:00:02", "vlan": None, "ssid": "Guest", "lastSeen": "not a time"},
                    {"mac": "not-a-mac"},
                    "junk",
                ]
            },
            "N2": {},
        },
    }
    records = client_records(raw)
    assert [r["mac_address"] for r in records] == ["aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"]
    wired, wireless = records
    assert (wired["ip_address"], wired["vlan"], wired["port_name"]) == ("10.1.1.5", 20, "7")
    assert (wired["network_name"], wired["device_name"], wired["description"]) == ("Branch", "branch-sw1", "jdoe")
    assert (wired["first_seen"], wired["last_seen"]) == ("2026-01-01 00:00:00", "2026-01-02 03:04:05")
    # No usable time from Meraki: the collection time stands in.
    assert wireless["vlan"] == 0 and len(wireless["last_seen"]) == 19 and wireless["last_seen"] > "2026-01-02"
    assert client_records({}) == []


def _one_client(**client) -> dict:
    """The record ``client_records`` makes of one client of network N1."""
    (record,) = client_records({"networks_detail": {"N1": {"clients": [{"mac": "aa:bb:cc:00:00:03", **client}]}}})
    return record


def test_client_records_keep_the_global_ipv6_address_only():
    # Meraki's ip6, in canonical text; ip6Local (link-local) is never stored.
    dual = _one_client(ip="192.0.2.15", ip6="2001:DB8:0:0:0:0:0:15", ip6Local="fe80::aabb:ccff:fe00:3")
    assert (dual["ip_address"], dual["ip6_address"]) == ("192.0.2.15", "2001:db8::15")
    assert search_entry(dual)["ip6_address"] == "2001:db8::15"
    only_v6 = _one_client(ip=None, ip6="2001:db8::16")
    assert (only_v6["ip_address"], only_v6["ip6_address"]) == ("", "2001:db8::16")
    # No global IPv6 address: none stored.
    for not_global in (None, "", "fe80::1", "fe80::1%eth0", "::", "192.0.2.15", "not an address"):
        assert _one_client(ip6=not_global, ip6Local="fe80::2")["ip6_address"] == "", not_global
    assert search_entry({})["ip6_address"] == ""


@pytest.mark.asyncio
async def test_stored_clients_keep_their_ipv6_address_and_are_found_by_it():
    await db_module.init_db()
    org = await db_module.create_meraki_org("Example Dual Stack", org_id="example-dual-stack")

    async def collect(last_seen: str, **client) -> dict:
        seen = {"mac": "aa:bb:cc:00:00:04", "description": "cam-04", "lastSeen": last_seen, **client}
        assert await db_module.upsert_meraki_clients(
            org["id"], client_records({"networks_detail": {"N1": {"clients": [seen]}}})
        )
        (row,) = await db_module.search_meraki_clients("cam-04")
        return row

    row = await collect("2026-01-01T00:00:00Z", ip="192.0.2.40", ip6="2001:db8::40")
    assert (row["ip_address"], row["ip6_address"]) == ("192.0.2.40", "2001:db8::40")
    # A collection that saw no IPv6 address keeps the stored one, as for IPv4.
    row = await collect("2026-01-02T00:00:00Z", ip="192.0.2.41", ip6=None)
    assert (row["ip_address"], row["ip6_address"]) == ("192.0.2.41", "2001:db8::40")
    # A new one replaces it.
    row = await collect("2026-01-03T00:00:00Z", ip6="2001:db8::41")
    assert (row["ip_address"], row["ip6_address"]) == ("192.0.2.41", "2001:db8::41")
    # Found by its IPv6 address, in any spelling, or by a part of it.
    for query in ("2001:db8::41", "2001:DB8:0:0:0:0:0:41", "db8::4"):
        assert [r["mac_address"] for r in await db_module.search_meraki_clients(query)] == ["aa:bb:cc:00:00:04"]
    assert await db_module.search_meraki_clients("2001:db8::40") == []


@pytest.mark.asyncio
async def test_migration_0188_is_idempotent():
    import importlib

    migration = importlib.import_module("routes.migrations.0188_meraki_client_ip6")
    await db_module.init_db()
    conn = await db_module.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)
        cursor = await conn.execute(
            """SELECT column_name FROM information_schema.columns
               WHERE table_name = 'meraki_clients' AND column_name = 'ip6_address'"""
        )
        assert len(await cursor.fetchall()) == 1
    finally:
        await conn.close()
    assert migration.VERSION == 188


def test_empty_organization_builds_an_empty_snapshot():
    snap = build_snapshot({"organization": {"id": "1", "name": "Empty"}, "networks": [], "devices": []})
    assert snap["nodes"] == [] and snap["edges"] == [] and snap["sites"] == []


# ── Inventory / SSH enrichment ───────────────────────────────────────────────


def test_show_commands_are_chosen_by_device_type():
    assert "show ip route" in show_commands_for("cisco_xe")
    assert "show route" in show_commands_for("cisco_asa")
    assert show_commands_for("juniper_junos")[0] == "show route terse"
    assert show_commands_for("linux") == ()


@pytest.mark.asyncio
async def test_enrich_attaches_collected_inventory_data(monkeypatch):
    import netcontrol.routes.state as state

    await db_module.init_db()
    monkeypatch.setitem(state.AUTH_CONFIG, "service_credential_id", None)
    conn = await db_module.get_db()
    try:
        cur = await conn.execute("INSERT INTO inventory_groups (name) VALUES (?)", ("core",))
        cur = await conn.execute(
            "INSERT INTO hosts (group_id, hostname, ip_address, device_type) VALUES (?, ?, ?, ?)",
            (cur.lastrowid, "core-sw1", "10.0.0.2", "cisco_xe"),
        )
        host_id = cur.lastrowid
        await conn.commit()
    finally:
        await conn.close()
    await db_module.upsert_vlan_definition(host_id, 100, "Servers", "active")

    snap = build_snapshot(build_sample_raw(branches=1), await load_inventory_index())
    await enrich_snapshot(snap, ssh=True)

    external = next(n for n in snap["nodes"] if n["kind"] == "external")
    assert external["inventory"]["host_id"] == host_id
    assert _section(external, "VLANs (Plexus)")["rows"] == [["100", "Servers", "active"]]
    assert "Plexus inventory (SNMP/SSH-collected data)" in snap["collection"]["sources"]
    # Live SSH was requested but no service credential exists: skipped, and said so.
    assert any("service credential" in e["message"] for e in snap["collection"]["errors"])
    assert not any(s["title"].startswith("CLI (live SSH)") for s in external["sections"])


# ── HTML export ──────────────────────────────────────────────────────────────


def test_export_is_self_contained_and_embeds_valid_json(snapshot):
    html = render_topology_html(snapshot)
    assert html.startswith("<!DOCTYPE html>")
    # No external resources: the file must work offline / air-gapped.
    assert not re.search(r"""(src|href)\s*=\s*["']https?://""", html)
    assert not re.search(r"<link|<img|<iframe|<script[^>]*src=|@import|url\(", html)
    assert not re.search(r"(fetch|XMLHttpRequest|WebSocket|sendBeacon|EventSource)", html)
    # The saved file enforces that itself, without the response header.
    assert """http-equiv="Content-Security-Policy" content="default-src 'none';""" in html
    embedded = re.search(r'<script type="application/json" id="topology-data">(.*?)</script>', html, re.S).group(1)
    assert json.loads(embedded)["summary"] == snapshot["summary"]
    assert export_filename(snapshot).startswith("topology-sample-organization-demo-data-")


def test_export_embeds_the_subnet_index(snapshot):
    html = render_topology_html(snapshot)
    embedded = re.search(r'<script type="application/json" id="topology-data">(.*?)</script>', html, re.S).group(1)
    assert json.loads(embedded)["subnets"] == subnet_index(snapshot)
    assert "subnets" not in snapshot


# ── Subnet index (path mode) ─────────────────────────────────────────────────


def test_subnet_index_places_each_subnet_on_its_owner(snapshot):
    index = subnet_index(snapshot)
    nodes = {n["id"]: n for n in snapshot["nodes"]}
    assert index and all(e["node_id"] in nodes for e in index)
    assert len({(e["cidr"], e["node_id"]) for e in index}) == len(index)
    assert not any(e["cidr"] == "0.0.0.0/0" for e in index)

    # A VLAN belongs to its site's appliance and knows whether it is in the VPN.
    hq = next(s for s in snapshot["sites"] if s["name"] == "HQ-DataCenter")
    by_cidr = {e["cidr"]: e for e in index if e["site_id"] == hq["id"]}
    data, guest = by_cidr["10.0.10.0/24"], by_cidr["10.0.30.0/24"]
    assert nodes[data["node_id"]]["kind"] == "appliance" and nodes[data["node_id"]]["site"] == hq["id"]
    assert (data["kind"], data["name"], data["in_vpn"]) == ("vlan", "VLAN 10 Data", True)
    assert guest["in_vpn"] is False
    # An SVI belongs to the L3 switch that routes it, a static route to the appliance.
    assert nodes[by_cidr["10.0.100.0/24"]["node_id"]]["kind"] == "switch"
    assert by_cidr["172.16.0.0/24"]["kind"] == "static"
    # A subnet behind a non-Meraki VPN peer belongs to the peer, once.
    behind = [e for e in index if e["kind"] == "peer"]
    assert [nodes[e["node_id"]]["kind"] for e in behind] == ["vpn_peer"]


def test_subnet_index_ignores_text_that_is_not_a_network():
    snapshot = {
        "sites": [
            {
                "id": "N1",
                "name": "One",
                "sections": [
                    {
                        "title": "VLANs",
                        "kind": "table",
                        "columns": ["VLAN", "Name", "Subnet"],
                        "rows": [["10", "Data", "10.9.10.1/24"], ["20", "Broken", "not a subnet"], ["30", "Short"]],
                    },
                    {
                        "title": "Single LAN",
                        "kind": "kv",
                        "rows": [["Subnet", "192.168.9.0/24"], ["Appliance IP", "192.168.9.1"]],
                    },
                ],
            }
        ],
        "nodes": [
            {"id": "ap", "kind": "wireless", "site": "N1", "label": "ap"},
            {"id": "sw", "kind": "switch", "site": "N1", "label": "sw"},
        ],
    }
    index = subnet_index(snapshot)
    # Host bits are dropped; with no appliance the switch stands for the site.
    assert [(e["cidr"], e["node_id"], e["in_vpn"]) for e in index] == [
        ("10.9.10.0/24", "sw", None),
        ("192.168.9.0/24", "sw", None),
    ]
    assert subnet_index({}) == []


def test_subnet_index_places_a_vlan_on_the_primary_of_a_warm_spare_pair():
    # The spare is listed first; the primary is the appliance the snapshot
    # marks as the site's own (it holds the AutoVPN tunnels), so the VLAN
    # starts and ends there.
    snapshot = {
        "sites": [
            {
                "id": "N1",
                "name": "HQ",
                "sections": [
                    {
                        "title": "VLANs",
                        "kind": "table",
                        "columns": ["VLAN", "Name", "Subnet"],
                        "rows": [["1", "Data", "10.175.14.0/24"]],
                    }
                ],
            }
        ],
        "nodes": [
            {"id": "d:spare", "kind": "appliance", "site": "N1", "label": "HQ Backup MX450"},
            {"id": "d:primary", "kind": "appliance", "site": "N1", "label": "HQ Primary MX450", "site_sections": True},
            {"id": "sw", "kind": "switch", "site": "N1", "label": "sw", "site_sections": True},
        ],
    }
    assert [(e["cidr"], e["node_id"]) for e in subnet_index(snapshot)] == [("10.175.14.0/24", "d:primary")]
    assert site_gateways(snapshot["nodes"]) == {"N1": "d:primary"}
    # Without the mark, the first appliance listed stands for the site, as before.
    for node in snapshot["nodes"]:
        node.pop("site_sections", None)
    assert site_gateways(snapshot["nodes"]) == {"N1": "d:spare"}


def test_subnet_index_lists_the_local_networks_a_site_advertises_into_the_vpn():
    # An MX in VPN concentrator mode: its local networks are given on the VPN
    # page, not as VLANs or static routes.
    snapshot = {
        "sites": [
            {
                "id": "N1",
                "name": "DC",
                "sections": [
                    {
                        "title": "VLANs",
                        "kind": "table",
                        "columns": ["VLAN", "Name", "Subnet"],
                        "rows": [["10", "Data", "10.9.10.0/24"]],
                    },
                    {
                        "title": "VPN local subnets",
                        "kind": "table",
                        "columns": ["Subnet", "In VPN", "Name"],
                        "rows": [
                            ["10.9.10.0/24", "Yes", "Data"],
                            ["10.70.0.0/16", "Yes", "Core"],
                            ["192.168.5.0/24", "No", ""],
                        ],
                    },
                ],
            }
        ],
        "nodes": [{"id": "mx", "kind": "appliance", "site": "N1", "label": "dc-mx"}],
    }
    index = subnet_index(snapshot)
    # The VLAN keeps its own entry; the other local networks get one, with
    # whether the site advertises them.
    assert [(e["cidr"], e["kind"], e["name"], e["in_vpn"]) for e in index] == [
        ("10.9.10.0/24", "vlan", "VLAN 10 Data", True),
        ("10.70.0.0/16", "vpn", "VPN local network Core", True),
        ("192.168.5.0/24", "vpn", "VPN local network", False),
    ]
    assert all(e["node_id"] == "mx" for e in index)
    # An address or a network typed into the search finds the subnets that hold it.
    assert [e["cidr"] for e in subnets_containing(index, "10.70.1.5")] == ["10.70.0.0/16"]
    assert [e["cidr"] for e in subnets_containing(index, " 10.9.10.0/25 ")] == ["10.9.10.0/24"]
    assert subnets_containing(index, "10.1.1.1") == [] and subnets_containing(index, "guest") == []


def _vpn_reach_snapshot() -> dict:
    """Three sites whose ranges take their reach from the VPN settings: a
    campus whose MX advertises a static route to its L3 switch, a branch
    whose site-to-site VPN is off, and a site whose VPN settings were not
    collected."""

    def table(title: str, columns: list[str], rows: list[list[str]]) -> dict:
        return {"title": title, "kind": "table", "columns": columns, "rows": rows}

    def vlans(*rows: list[str]) -> dict:
        return table("VLANs", ["VLAN", "Name", "Subnet"], list(rows))

    def routes(*rows: list[str]) -> dict:
        return table("Static routes", ["Name", "Subnet", "Gateway IP", "Enabled", "In VPN"], list(rows))

    def svis(*rows: list[str]) -> dict:
        return table("Layer 3 interfaces (SVIs)", ["Name", "VLAN", "Subnet"], list(rows))

    def local_subnets(*rows: list[str]) -> dict:
        return table("VPN local subnets", ["Subnet", "In VPN", "Name"], list(rows))

    return {
        "sites": [
            {
                "id": "N1",
                "name": "Campus",
                "sections": [
                    {"title": "Site-to-site VPN", "kind": "kv", "rows": [["Mode", "spoke"]]},
                    vlans(["10", "Data", "198.51.100.128/26"], ["30", "Lab", "198.51.100.192/26"]),
                    routes(
                        ["Core", "198.51.100.0/24", "198.51.100.130", "Yes", "Yes"],
                        ["Partner", "203.0.113.0/26", "198.51.100.131", "Yes", "Yes"],
                        ["Legacy", "203.0.113.64/26", "198.51.100.132", "Yes", "No"],
                    ),
                    local_subnets(
                        ["198.51.100.0/24", "Yes", "Core"],
                        ["198.51.100.128/26", "Yes", "Data"],
                        ["198.51.100.192/26", "No", "Lab"],
                    ),
                ],
            },
            {
                "id": "N2",
                "name": "Branch",
                "sections": [
                    {"title": "Site-to-site VPN", "kind": "kv", "rows": [["Mode", "none"]]},
                    vlans(["10", "Data", "192.0.2.0/26"]),
                    {"title": "Single LAN", "kind": "kv", "rows": [["Subnet", "192.0.2.64/26"]]},
                    routes(["Lab", "192.0.2.128/26", "192.0.2.1", "Yes", "Yes"]),
                    local_subnets(["192.0.2.0/26", "Yes", "Data"], ["2001:db8:2::/64", "Yes", "Data v6"]),
                ],
            },
            {
                "id": "N3",
                "name": "Older",
                "sections": [
                    vlans(["10", "Data", "203.0.113.128/26"]),
                    routes(["Lab", "203.0.113.192/26", "203.0.113.129", "Yes", "Yes"]),
                ],
            },
        ],
        "nodes": [
            {"id": "mx-1", "kind": "appliance", "site": "N1", "label": "campus-mx"},
            {
                "id": "sw-1",
                "kind": "switch",
                "site": "N1",
                "label": "campus-core",
                "sections": [svis(["Servers", "100", "198.51.100.0/26"], ["Printers", "110", "198.51.100.64/26"])],
            },
            {
                "id": "sw-9",
                "kind": "switch",
                "site": "N1",
                "label": "campus-annex",
                "sections": [svis(["Annex", "120", "192.0.2.192/26"])],
            },
            {"id": "mx-2", "kind": "appliance", "site": "N2", "label": "branch-mx"},
            {
                "id": "sw-2",
                "kind": "switch",
                "site": "N2",
                "label": "branch-sw",
                "sections": [svis(["Voice", "20", "198.51.100.0/27"])],
            },
            {"id": "mx-3", "kind": "appliance", "site": "N3", "label": "older-mx"},
            {
                "id": "sw-3",
                "kind": "switch",
                "site": "N3",
                "label": "older-sw",
                "sections": [svis(["Voice", "20", "198.51.100.32/27"])],
            },
        ],
    }


def test_subnet_index_detects_which_ranges_a_meraki_site_routes_into_the_vpn():
    index = {(e["site_id"], e["cidr"], e["kind"]): e["in_vpn"] for e in subnet_index(_vpn_reach_snapshot())}
    assert index == {
        # The MX advertises its static route to the L3 switch: the switch's
        # SVIs inside it are routed. A VLAN excluded from the VPN by a row of
        # its own stays local under the advertised network.
        ("N1", "198.51.100.0/24", "static"): True,
        ("N1", "198.51.100.0/26", "svi"): True,
        ("N1", "198.51.100.64/26", "svi"): True,
        ("N1", "198.51.100.128/26", "vlan"): True,
        ("N1", "198.51.100.192/26", "vlan"): False,
        # An SVI no VPN local subnet holds is not advertised: local.
        ("N1", "192.0.2.192/26", "svi"): False,
        # A static route no VPN local subnet holds keeps its own column.
        ("N1", "203.0.113.0/26", "static"): True,
        ("N1", "203.0.113.64/26", "static"): False,
        # Site-to-site VPN off: every range of the site is local, whatever
        # its own settings say.
        ("N2", "192.0.2.0/26", "vlan"): False,
        ("N2", "192.0.2.64/26", "lan"): False,
        ("N2", "192.0.2.128/26", "static"): False,
        ("N2", "198.51.100.0/27", "svi"): False,
        ("N2", "2001:db8:2::/64", "vpn"): False,
        # VPN settings not collected: not known, a static route as it says.
        ("N3", "203.0.113.128/26", "vlan"): None,
        ("N3", "198.51.100.32/27", "svi"): None,
        ("N3", "203.0.113.192/26", "static"): True,
    }


def test_subnet_index_reads_a_site_whose_site_to_site_vpn_is_off():
    raw = build_sample_raw(branches=2)
    # The first branch has its site-to-site VPN turned off (it is no longer
    # in the VPN statuses); the second one's VPN settings failed to load.
    off, failed = "N_1002", "N_1003"
    raw["networks_detail"][off]["site_to_site_vpn"] = {"mode": "none", "hubs": [], "subnets": []}
    raw["networks_detail"][failed]["site_to_site_vpn"] = None
    raw["org"]["vpn_statuses"] = [s for s in raw["org"]["vpn_statuses"] if s["networkId"] not in (off, failed)]
    snap = build_snapshot(raw)
    sites = {s["id"]: s for s in snap["sites"]}
    # The settings were read and say the VPN is off; the failed fetch says nothing.
    assert _section(sites[off], "Site-to-site VPN")["rows"] == [["Mode", "none"]]
    titles = {s["title"] for s in sites[failed]["sections"]}
    assert "Site-to-site VPN" not in titles and "VPN local subnets" not in titles
    assert "Site-to-site VPN firewall rules" not in {s["title"] for s in sites[off]["sections"]}
    reach: dict[str, set] = {}
    for entry in subnet_index(snap):
        reach.setdefault(entry["site_id"], set()).add((entry["kind"], entry["in_vpn"]))
    assert reach[off] == {("vlan", False), ("static", False)}
    assert reach[failed] == {("vlan", None), ("static", False)}
    # A hub's switch SVI that no VPN local subnet holds is local, its VLANs as listed.
    hub = {(e["kind"], e["cidr"]): e["in_vpn"] for e in subnet_index(snap) if e["site_id"] == "N_1000"}
    assert hub[("svi", "10.0.100.0/24")] is False
    assert (hub[("vlan", "10.0.10.0/24")], hub[("vlan", "10.0.30.0/24")]) == (True, False)


def _vpn_nat_snapshot() -> dict:
    """A branch whose Data VLAN is advertised into the VPN under VPN subnet
    translation (and whose Guest VLAN would be, were it in the VPN), and a
    site of an older snapshot whose VLANs table has no VPN NAT column."""
    columns = ["VLAN", "Name", "Subnet", "Appliance IP", "DHCP", "DNS", "Group policy", "VPN NAT subnet"]
    return {
        "sites": [
            {
                "id": "N1",
                "name": "Branch",
                "sections": [
                    {
                        "title": "VLANs",
                        "kind": "table",
                        "columns": columns,
                        "rows": [
                            ["10", "Data", "198.51.100.0/26", "198.51.100.1", "", "", "", "203.0.113.70/26"],
                            ["20", "Voice", "198.51.100.64/26", "198.51.100.65", "", "", "", ""],
                            ["30", "Guest", "198.51.100.128/26", "198.51.100.129", "", "", "", "203.0.113.128/26"],
                        ],
                    },
                    {
                        "title": "VPN local subnets",
                        "kind": "table",
                        "columns": ["Subnet", "In VPN", "Name"],
                        "rows": [
                            ["198.51.100.0/26", "Yes", "Data"],
                            ["198.51.100.64/26", "Yes", "Voice"],
                            ["198.51.100.128/26", "No", "Guest"],
                        ],
                    },
                ],
            },
            {
                "id": "N2",
                "name": "Older",
                "sections": [
                    {
                        "title": "VLANs",
                        "kind": "table",
                        "columns": ["VLAN", "Name", "Subnet"],
                        "rows": [["10", "Data", "192.0.2.0/26"]],
                    }
                ],
            },
        ],
        "nodes": [
            {"id": "mx-1", "kind": "appliance", "site": "N1", "label": "branch-mx"},
            {"id": "mx-2", "kind": "appliance", "site": "N2", "label": "older-mx"},
        ],
    }


def test_subnet_index_gives_a_vlan_its_vpn_nat_subnet():
    index = subnet_index(_vpn_nat_snapshot())
    assert [(e["cidr"], e["kind"], e["in_vpn"], e["vpn_nat_subnet"]) for e in index] == [
        # The older snapshot has no column: no translation.
        ("192.0.2.0/26", "vlan", None, ""),
        ("198.51.100.0/26", "vlan", True, "203.0.113.64/26"),
        ("198.51.100.64/26", "vlan", True, ""),
        ("198.51.100.128/26", "vlan", False, "203.0.113.128/26"),
    ]
    # The translated range has no entry: Path Mode reads it from the appliance.
    assert not any(e["cidr"].startswith("203.0.113.") for e in index)
    # The snapshot's own VLANs table carries the column.
    raw = build_sample_raw(branches=1)
    raw["networks_detail"]["N_1002"]["vlans"][0]["vpnNatSubnet"] = "203.0.113.0/24"
    snap = build_snapshot(raw)
    translated = [e["vpn_nat_subnet"] for e in subnet_index(snap) if e["kind"] == "vlan" and e["vpn_nat_subnet"]]
    assert translated == ["203.0.113.0/24"]


async def test_ipam_lists_the_range_a_vlan_is_translated_into_the_vpn_as(monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    index = subnet_index(_vpn_nat_snapshot())

    async def entries():
        return [(5, {"snapshot": {"provider": "meraki", "org": {"name": "Example Org"}}, "subnets": index})]

    monkeypatch.setattr(routes_module, "_latest_entries", entries)
    rows = await routes_module.ipam_subnets()
    assert "vpn_nat" in routes_module.IPAM_SUBNET_KINDS
    # Every VLAN is listed; the Data VLAN, translated into the VPN, also as
    # the range the VPN carries for it. The Guest VLAN is not in the VPN.
    assert [(r["cidr"], r["kind"]) for r in rows] == [
        ("192.0.2.0/26", "vlan"),
        ("198.51.100.0/26", "vlan"),
        ("203.0.113.64/26", "vpn_nat"),
        ("198.51.100.64/26", "vlan"),
        ("198.51.100.128/26", "vlan"),
    ]
    assert rows[2] == {
        "org_ref": 5,
        "org_name": "Example Org",
        "provider": "meraki",
        "cidr": "203.0.113.64/26",
        "name": "VPN NAT of VLAN 10 Data (198.51.100.0/26)",
        "kind": "vpn_nat",
        "site_id": "N1",
        "site_name": "Branch",
        "node_id": "mx-1",
        "in_vpn": True,
        "nat_of": "198.51.100.0/26",
    }
    assert rows[1]["vpn_nat_subnet"] == "203.0.113.64/26"


def test_vpn_local_subnets_merge_the_settings_with_what_the_status_exports():
    raw = build_sample_raw(branches=1)
    status = next(s for s in raw["org"]["vpn_statuses"] if s["networkId"] == "N_1000")
    # A route the hub learned and advertises: exported by the status, absent
    # from the VPN settings.
    status["exportedSubnets"].append({"subnet": "10.70.0.0/16", "name": "Core (BGP)"})
    snap = build_snapshot(raw)
    hq = next(s for s in snap["sites"] if s["id"] == "N_1000")
    rows = _section(hq, "VPN local subnets")["rows"]
    # The settings' rows come first, named as the status names them; what the
    # status exports beyond them follows.
    assert rows[:3] == [["10.0.10.0/24", "Yes", "Data"], ["10.0.20.0/24", "Yes", "Voice"], ["10.0.30.0/24", "No", ""]]
    assert rows[-1] == ["10.70.0.0/16", "Yes", "Core (BGP)"]
    entry = next(e for e in subnet_index(snap) if e["cidr"] == "10.70.0.0/16")
    assert (entry["kind"], entry["name"], entry["in_vpn"], entry["site_id"]) == (
        "vpn",
        "VPN local network Core (BGP)",
        True,
        "N_1000",
    )
    assert _node_of(snap, entry["node_id"])["kind"] == "appliance"
    # The appliance's forwarding block advertises it too.
    block = _node_of(snap, entry["node_id"])["forwarding"]
    assert any(r["prefix"] == "10.70.0.0/16" and r["advertised"] is True for r in block["routes"])


def _client_vpn_raw() -> dict:
    """The sample with a Client VPN (IPsec) and an AnyConnect subnet on the
    hub's VPN local networks, beside its VLANs, its static route and an IPv6
    prefix."""
    raw = build_sample_raw(branches=1)
    detail = raw["networks_detail"]["N_1000"]
    route = detail["static_routes"][0]["subnet"]
    detail["site_to_site_vpn"]["subnets"] += [
        {"localSubnet": "198.51.100.0/24", "useVpn": True},
        {"localSubnet": "203.0.113.65/26", "useVpn": False},
        {"localSubnet": route, "useVpn": True},
        {"localSubnet": "2001:db8:1::/64", "useVpn": True},
        {"localSubnet": "192.0.2.0/24", "vlanId": 40, "useVpn": True},
    ]
    status = next(s for s in raw["org"]["vpn_statuses"] if s["networkId"] == "N_1000")
    status["exportedSubnets"].append({"subnet": "198.51.100.0/24", "name": "Remote staff"})
    return raw


def test_a_routed_appliance_lists_its_client_vpn_subnets_as_vpn_pools():
    raw = _client_vpn_raw()
    route = raw["networks_detail"]["N_1000"]["static_routes"][0]["subnet"]
    snap = build_snapshot(raw)
    hq = next(s for s in snap["sites"] if s["id"] == "N_1000")
    # A local network that is no VLAN, single LAN or static route is a client
    # VPN's pool: named as the VPN status names it, else "Client VPN". IPv6
    # prefixes and VLAN entries are not.
    assert _section(hq, "VPN address pools")["rows"] == [
        ["198.51.100.0/24", "Remote staff", "Yes"],
        ["203.0.113.64/26", "Client VPN", "No"],
    ]
    index = {e["cidr"]: e for e in subnet_index(snap)}
    pool = index["198.51.100.0/24"]
    assert (pool["kind"], pool["name"], pool["site_id"]) == ("pool", "VPN pool Remote staff", "N_1000")
    assert _node_of(snap, pool["node_id"])["kind"] == "appliance"
    assert index["203.0.113.64/26"]["kind"] == "pool"
    assert index[route]["kind"] == "static"
    assert index["2001:db8:1::/64"]["kind"] == "vpn"
    # The other sites have no client VPN.
    assert all(
        "VPN address pools" not in [s["title"] for s in site["sections"]]
        for site in snap["sites"]
        if site["id"] != "N_1000"
    )


def test_client_vpn_pools_need_a_routed_appliance_with_its_lan_collected():
    raw = _client_vpn_raw()
    raw["networks_detail"]["N_1000"]["appliance_settings"]["deploymentMode"] = "passthrough"
    hq = next(s for s in build_snapshot(raw)["sites"] if s["id"] == "N_1000")
    assert "VPN address pools" not in [s["title"] for s in hq["sections"]]
    for missing in ("static_routes", "appliance_settings"):
        raw = _client_vpn_raw()
        raw["networks_detail"]["N_1000"][missing] = None
        hq = next(s for s in build_snapshot(raw)["sites"] if s["id"] == "N_1000")
        assert "VPN address pools" not in [s["title"] for s in hq["sections"]], missing
    raw = _client_vpn_raw()
    raw["networks_detail"]["N_1000"]["vlans"] = None
    hq = next(s for s in build_snapshot(raw)["sites"] if s["id"] == "N_1000")
    assert "VPN address pools" not in [s["title"] for s in hq["sections"]]


def test_export_escapes_markup_in_device_names():
    raw = build_sample_raw(branches=1)
    raw["devices"][0]["name"] = '</script><script>alert("x")</script>'
    raw["organization"]["name"] = "<b>Org & Co</b>"
    html = render_topology_html(build_snapshot(raw))
    assert '<script>alert("x")' not in html
    assert "<title>&lt;b&gt;Org &amp; Co&lt;/b&gt; - Network Topology</title>" in html
    assert html.count("</script>") == 3  # data block, layout and viewer only


# Path Mode of the file for a remote user, run in Node (viewer_harness.py).


def _user_snapshot() -> dict:
    def node(node_id: str, kind: str, label: str, site: str, x: int, **fields) -> dict:
        return {"id": node_id, "kind": kind, "label": label, "site": site, "x": x, "y": 0, "status": "online", **fields}

    def user(node_id: str, label: str, ip: str, email: str, device: str) -> dict:
        facts = {"title": "Remote user", "kind": "kv", "rows": [["Email", email]]}
        return node(node_id, "user", label, "pop", 300, ip=ip, device_name=device, sections=[facts])

    vlans = {
        "title": "VLANs",
        "kind": "table",
        "columns": ["ID", "Name", "Subnet"],
        "rows": [["1", "Lee lab", "10.1.1.0/24"]],
    }

    # The users the source knows, as its collection lists them on the map.
    known = directory_section(
        [
            directory_entry(name="Lee Park", email="lee.park@example.com", connected=True, source="session"),
            directory_entry(name="Morgan Ellis", device="LT-MORGAN", connected=False, source="registry"),
            # A VPN gateway's user, who has an address and no node.
            directory_entry(name="Ana Ruiz", connected=True, source="session", address="10.95.0.7"),
        ]
    )

    def site(site_id: str, name: str, x: int, sections: list[dict]) -> dict:
        box = {"x": x, "y": 0, "w": 100, "h": 100, "status": "online", "device_count": 1, "vpn_mode": "none"}
        return {"id": site_id, "name": name, "sections": sections, **box}

    return {
        "org": {"name": "Example"},
        "generated_at": "2026-01-01T00:00:00+00:00",
        "sites": [site("hq", "Head office", 0, [vlans]), site("pop", "PoP New York", 300, [])],
        "nodes": [
            node("mx", "appliance", "hq-mx", "hq", 0, sections=[known]),
            user("u1", "Lee Park", "10.88.0.14", "lee.park@example.com", "LT-LEE"),
            user("u2", "Sam Okafor", "10.88.0.15", "sam.okafor@example.com", "LT-SAM"),
            user("u3", "Sam Okafor", "10.88.0.16", "", "PHONE-SAM"),
        ],
        "edges": [],
    }


def _run_viewer(
    tmp_path, steps: list[dict], *, tracer: bool = True, path: dict | None = None, data: dict | None = None
) -> dict:
    # A tracer with nothing in it: the harness answers in its place.
    payload = {"version": "0", "files": {}, "modules": "", "inputs": ""} if tracer else None
    html = render_topology_html(data or _user_snapshot(), tracer=payload, path=path)
    return run_viewer(html, tmp_path, steps, {"10.88.0.14": "Lee Park"})


def _picked(seen: dict) -> list[str]:
    """The first column of the panel's "Picked" table."""
    return [row[0] for row in seen["rows"] if len(row) == 3 and row != ["Pick", "Device", "Site"]]


def test_export_viewer_finds_a_remote_user_by_every_way_as_one_pick(tmp_path):
    lee = "Lee Park (10.88.0.14) - PoP New York - lee.park@example.com"
    ways = [
        {"pick": lee},
        *({"pick": text, "enter": text} for text in ("10.88.0.14", "lee park", "LEE.PARK@example.com", "lt-lee")),
    ]
    steps = [{"look": True}]
    for way in ways:
        # Clicking the user on the map removes the pick only if it is the same one.
        steps += [{**way, "look": True}, {"device": "Lee Park", "look": True}]
    seen = _run_viewer(tmp_path, steps)["seen"]

    start = seen[0]
    assert "remote user" in start["placeholder"]
    assert lee in start["options"]
    # No e-mail address, none in the label.
    assert "Sam Okafor (10.88.0.16) - PoP New York" in start["options"]
    # A row that is no user keeps its label.
    assert any(o.startswith("10.1.1.0/24 - Head office - ") for o in start["options"])
    for picked, clicked in zip(seen[1::2], seen[2::2]):
        assert _picked(picked) == ["10.88.0.14 (Remote user Lee Park)"]
        assert _picked(clicked) == []


def test_export_viewer_offers_users_for_part_of_a_name_and_every_exact_match(tmp_path):
    result = _run_viewer(
        tmp_path,
        [
            {"pick": "park", "enter": "park", "look": True},
            {"click": 0, "look": True},
            {"pick": "Sam Okafor", "enter": "Sam Okafor", "look": True},
            {"pick": "pop new", "look": True},
        ],
    )
    part, offered, both, place = result["seen"]
    assert part["offered"] == [
        ["Lee Park · 10.88.0.14", "lee.park@example.com · LT-LEE · PoP New York"],
        ["Application or domain: park", "Traced to the internet as typed"],
    ]
    assert part["offered_tags"] == ["BUTTON", "BUTTON"]
    assert 'names holding "park" - pick one below the box, or the name as typed at the end of the list' in part["text"]
    assert _picked(part) == [] and "Internet application" not in part["text"]
    assert _picked(offered) == ["10.88.0.14 (Remote user Lee Park)"]
    assert "Sam Okafor is connected at 2 addresses (10.88.0.15, 10.88.0.16)" in both["text"]
    assert both["offered_tags"] == ["BUTTON", "BUTTON"]
    # Told apart by the e-mail address and the device, as while the name is typed.
    assert both["offered"] == [
        ["Sam Okafor · 10.88.0.15", "sam.okafor@example.com · LT-SAM · PoP New York"],
        ["Sam Okafor · 10.88.0.16", "PHONE-SAM · PoP New York"],
    ]
    # No host or user holds the text: the subnet list is left to show its own entries.
    assert place["offered"] == []


def test_export_viewer_lists_other_subnets_after_users_and_still_takes_applications(tmp_path):
    offered, app = _run_viewer(
        tmp_path,
        [{"pick": "ee", "look": True}, {"pick": "zoom", "enter": "zoom", "look": True}],
    )["seen"]
    # "ee" is in Lee Park's name and in the VLAN's: the user first, then the subnet.
    assert [row[0] for row in offered["offered"]] == ["Lee Park · 10.88.0.14", "10.1.1.0/24 · VLAN 1 Lee lab"]
    assert ["Internet application: zoom", "Internet (not on the map)", ""] in app["rows"]


def test_export_viewer_names_the_device_of_subnets_that_read_alike(tmp_path):
    data = _user_snapshot()
    data["sites"].append({**data["sites"][0], "id": "hq2", "x": 600})
    data["nodes"].append({**data["nodes"][0], "id": "mx2", "label": "hq2-mx", "site": "hq2", "x": 600, "sections": []})
    offered, picked = _run_viewer(tmp_path, [{"pick": "ee", "look": True}, {"click": 2, "look": True}], data=data)[
        "seen"
    ]
    assert offered["offered"][:3] == [
        ["Lee Park · 10.88.0.14", "lee.park@example.com · LT-LEE · PoP New York"],
        ["10.1.1.0/24 · VLAN 1 Lee lab", "Head office · hq-mx"],
        ["10.1.1.0/24 · VLAN 1 Lee lab", "Head office · hq2-mx"],
    ]
    # Each row is picked at its own device.
    assert picked["rows"] == [["Pick", "Device", "Site"], ["10.1.1.0/24 (VLAN 1 Lee lab)", "hq2-mx", "Head office"]]


def test_export_viewer_leaves_the_subnets_room_and_says_how_many_more_there_are(tmp_path):
    data = _user_snapshot()
    [vlans] = data["sites"][0]["sections"]
    vlans["rows"] = [[str(n), f"Park {n}", f"10.1.{n}.0/24"] for n in range(1, 56)]
    lee = next(n for n in data["nodes"] if n["id"] == "u1")
    data["nodes"] += [{**lee, "id": f"p{n}", "label": f"Parker {n}", "ip": f"10.88.1.{n}"} for n in range(1, 14)]
    [seen] = _run_viewer(tmp_path, [{"pick": "park", "look": True}], data=data)["seen"]
    titles = [row[0] for row in seen["offered"]]
    assert sum(" · 10.88." in title for title in titles) == 12
    assert sum(title.startswith("10.1.") for title in titles) == 50
    # 14 users and 55 subnets match.
    assert titles[62:] == ["7 more - type more of the name to narrow the list"]


@pytest.mark.parametrize("tracer", [True, False])
def test_export_viewer_says_a_known_user_was_not_connected(tmp_path, tracer):
    steps = [
        {"pick": "morgan ellis", "enter": "morgan ellis", "look": True},
        {"pick": "lt-morgan", "enter": "lt-morgan"},
    ]
    result = _run_viewer(tmp_path, [*steps, {"look": True}], tracer=tracer)
    for seen in result["seen"]:
        # Not an internet application of that name.
        assert "Morgan Ellis was not connected when this file was exported" in seen["text"]
        assert _picked(seen) == [] and "Internet application" not in seen["text"]
        assert ("Pick another address as the source and type the name in the user box" in seen["text"]) is tracer
    assert result["asked"] == []


@pytest.mark.parametrize("tracer", [True, False])
def test_export_viewer_lists_a_known_user_who_was_not_connected_by_part_of_the_name(tmp_path, tracer):
    result = _run_viewer(
        tmp_path,
        [{"pick": "morg", "look": True}, {"enter": "morg", "look": True}, {"click": 0, "look": True}],
        tracer=tracer,
    )
    [typed, entered, clicked] = result["seen"]
    absent = ["Morgan Ellis · not connected", "No address to trace from: not connected when this file was exported"]
    app = ["Application or domain: morg", "Traced to the internet as typed"]
    assert typed["offered"] == ([absent, app] if tracer else [absent])
    # Listed to say why the user is not found, not to be picked.
    assert typed["offered_tags"] == (["DIV", "BUTTON"] if tracer else ["DIV"])
    # Enter does not make an internet application of the name either.
    assert 'not connected when this file was exported have names holding "morg"' in entered["text"]
    assert ("pick it at the end of the list" in entered["text"]) is tracer
    assert _picked(entered) == _picked(clicked) == [] and result["asked"] == []


def test_export_viewer_gives_the_address_of_a_connected_user_who_is_not_on_the_map(tmp_path):
    [seen] = _run_viewer(tmp_path, [{"pick": "Ana Ruiz", "enter": "Ana Ruiz", "look": True}])["seen"]
    assert "Ana Ruiz was connected with the address 10.95.0.7 when this file was exported" in seen["text"]
    assert "Pick that address as the source" in seen["text"] and _picked(seen) == []


@pytest.mark.parametrize("tracer", [True, False])
def test_export_viewer_still_traces_to_a_domain_the_users_emails_hold(tmp_path, tracer):
    [picked, emails] = _run_viewer(
        tmp_path,
        [{"pick": "example.com", "enter": "example.com", "look": True}, {"pick": "@example.com", "look": True}],
        tracer=tracer,
    )["seen"]
    # The domain of everyone's e-mail address is no reason to offer everyone.
    assert picked["offered"] == []
    # Without the tracer the file cannot trace an application, so none is picked.
    assert ("Internet application: example.com" in picked["text"]) is tracer
    # With an "@" it is part of an e-mail address.
    assert [row[0] for row in emails["offered"]][:2] == ["Lee Park · 10.88.0.14", "Sam Okafor · 10.88.0.15"]


@pytest.mark.parametrize("tracer", [True, False])
def test_export_viewer_names_the_user_of_a_leg_and_traces_from_the_address(tmp_path, tracer):
    result = _run_viewer(
        tmp_path,
        [{"pick": "Lee Park", "enter": "Lee Park"}, {"pick": "10.1.1.9", "enter": "10.1.1.9", "look": True}],
        tracer=tracer,
    )
    [seen] = result["seen"]
    assert any(h.startswith("Lee Park (10.88.0.14)  →  10.1.1.9") for h in seen["headings"]), seen["headings"]
    assert ("A connected Cato user" in seen["text"]) is tracer
    if tracer:
        assert result["asked"][0]["source"] == "10.88.0.14" and result["asked"][0]["source_user"] == ""
        assert result["asked"][1]["destination"] == "10.88.0.14"
        assert "Request, Lee Park (10.88.0.14) → 10.1.1.9 as user Lee Park" in seen["text"]


def test_export_viewer_keys_an_embedded_user_pick_as_its_own(tmp_path):
    data = _user_snapshot()
    row = next(s for s in subnet_index(data) if s["node_id"] == "u1")
    pick = {
        "key": "s:10.88.0.14:u1",
        "node": "u1",
        "label": "Lee Park (10.88.0.14) · PoP New York",
        "subnet": row,
        "address": "10.88.0.14",
    }
    path = {"traffic": {"protocol": "", "port": None}, "source_user": "", "picks": [pick], "legs": []}
    seen = _run_viewer(
        tmp_path,
        [{"look": True}, {"pick": "Lee Park", "enter": "Lee Park", "look": True}, {"device": "Lee Park", "look": True}],
        path=path,
    )["seen"]
    assert [_picked(s) for s in seen] == [["10.88.0.14 (Remote user Lee Park)"]] * 2 + [[]]


# ── Merge into the Topology graph ────────────────────────────────────────────


def _host_graph_node(host_id: int) -> dict:
    return {
        "id": host_id,
        "label": "core-sw1",
        "ip": "10.0.0.2",
        "device_type": "cisco_xe",
        "device_category": "switch",
        "model": "C9300",
        "group_id": 1,
        "group_name": "core",
        "status": "up",
        "in_inventory": True,
    }


def _merged_graph(snapshot, *, with_host: bool = True, edges: list[dict] | None = None):
    nodes_by_id: dict = {7: _host_graph_node(7)} if with_host else {}
    edges = edges if edges is not None else []
    merge_meraki_into_graph(
        nodes_by_id,
        edges,
        [(3, snapshot)],
        host_node=lambda host_id: nodes_by_id.get(host_id),
        resolve_external=lambda _name, _ip: None,
    )
    return nodes_by_id, edges


def test_merge_adds_meraki_nodes_and_collapses_inventory_match(snapshot):
    nodes, edges = _merged_graph(snapshot)
    appliance = next(n for n in snapshot["nodes"] if n["kind"] == "appliance")
    merged = nodes[meraki_graph_id(3, appliance["id"])]
    assert merged["source"] == "meraki" and merged["device_category"] == "firewall"
    assert merged["in_inventory"] is False
    assert merged["meraki"]["org_ref"] == 3 and merged["meraki"]["node_id"] == appliance["id"]
    assert merged["meraki"]["site_name"]

    # The LLDP neighbor that is inventory host 7 becomes that host's node:
    # no duplicate, still an inventory node, now carrying the Meraki reference.
    external = next(n for n in snapshot["nodes"] if n["kind"] == "external")
    host = nodes[7]
    assert host["in_inventory"] is True and "source" not in host
    assert host["meraki"]["node_id"] == external["id"]
    assert not any(str(k).startswith("ext_") for k in nodes)
    assert any(7 in (e["from"], e["to"]) and e["source"] == "meraki" for e in edges)

    # A neighbor is no device of the source: it gives the host no role.
    assert "source_category" not in host

    assert all(e["from"] in nodes and e["to"] in nodes for e in edges)
    assert {e["protocol"] for e in edges} >= {"lldp", "wan", "vpn", "vpn-ipsec"}
    assert any(e["protocol"] == "vpn" and e["status"] == "unreachable" for e in edges)
    assert len({e["id"] for e in edges}) == len(edges)


def test_merge_gives_a_device_that_is_an_inventory_host_the_role_of_its_source(snapshot):
    # A Meraki switch added to the inventory as an ICMP-only host has no role
    # of its own: its node carries the role the source gives the device, so
    # the map still draws it as a switch.
    switch = next(n for n in snapshot["nodes"] if n["kind"] == "switch")
    appliance = next(n for n in snapshot["nodes"] if n["kind"] == "appliance")
    hosts = {
        9: {**_host_graph_node(9), "device_type": "icmp_only", "device_category": ""},
        10: {**_host_graph_node(10), "device_category": "router"},
    }
    matches = {switch["id"]: 9, appliance["id"]: 10}
    nodes_by_id: dict = dict(hosts)
    merge_meraki_into_graph(
        nodes_by_id,
        [],
        [(3, snapshot)],
        host_node=lambda host_id: nodes_by_id.get(host_id),
        resolve_external=lambda _name, _ip: None,
        match_host=lambda _org_ref, node: matches.get(node["id"]),
    )
    assert nodes_by_id[9]["meraki"]["node_id"] == switch["id"]
    assert (nodes_by_id[9]["device_category"], nodes_by_id[9]["source_category"]) == ("", "switch")
    # The host's own role is left as it is; the source's is beside it.
    assert (nodes_by_id[10]["device_category"], nodes_by_id[10]["source_category"]) == ("router", "firewall")
    # The export's viewer draws the host with its own role, else the source's.
    viewer = {
        n["id"]: n for n in graph_to_snapshot({"nodes": list(nodes_by_id.values()), "edges": []}, {}, {})["nodes"]
    }
    assert (viewer["9"]["kind"], viewer["10"]["kind"]) == ("switch", "router")


def test_merge_keeps_unmatched_neighbor_as_external_and_is_stable(snapshot):
    nodes, _edges = _merged_graph(snapshot, with_host=False)
    external = next(n for n in snapshot["nodes"] if n["kind"] == "external")
    assert external_key(external["label"], external.get("ip") or "") == "ext_core-sw1"
    key = meraki_graph_id(3, external["id"])
    assert nodes[key]["in_inventory"] is False and "source" not in nodes[key]
    assert not any(str(k).startswith("ext_") for k in nodes)
    # Ids depend only on (org, node), so saved positions survive a rebuild.
    again, _ = _merged_graph(snapshot, with_host=False)
    assert set(again) == set(nodes)


def test_merge_device_takes_the_links_discovery_gave_its_unknown_neighbor(snapshot):
    """An inventory switch's CDP / LLDP saw the appliance before the Meraki
    snapshot was merged: its ``ext_`` node leaves, the appliance keeps the links."""
    appliance = next(n for n in snapshot["nodes"] if n["kind"] == "appliance")
    by_name = external_key(appliance["label"], "")
    by_mac = "ext_a8469d228c9e"  # CDP names a Meraki device by its MAC address
    nodes_by_id: dict = {
        7: _host_graph_node(7),
        by_name: {"id": by_name, "label": appliance["label"], "ip": "", "in_inventory": False},
        by_mac: {"id": by_mac, "label": "a8469d228c9e", "ip": "", "in_inventory": False},
    }
    edges = [
        {"id": 1, "from": 7, "to": by_name, "protocol": "lldp", "source_interface": "Te1/1/1"},
        {"id": 2, "from": by_mac, "to": 7, "protocol": "cdp", "source_interface": "Te1/1/2"},
    ]
    seen: list[str] = []

    def discovered(node: dict) -> list:
        seen.append(node["id"])
        return [k for k in (external_key(node.get("label") or "", ""), by_mac) if k in nodes_by_id]

    merge_meraki_into_graph(
        nodes_by_id,
        edges,
        [(3, snapshot)],
        host_node=lambda host_id: nodes_by_id.get(host_id),
        resolve_external=lambda _name, _ip: None,
        discovered=discovered,
    )
    graph_id = meraki_graph_id(3, appliance["id"])
    assert graph_id in nodes_by_id and nodes_by_id[graph_id]["source"] == "meraki"
    assert not any(str(k).startswith("ext_") for k in nodes_by_id)
    assert [(e["from"], e["to"]) for e in edges if e["id"] in (1, 2)] == [(7, graph_id), (graph_id, 7)]
    assert all(e["from"] in nodes_by_id and e["to"] in nodes_by_id for e in edges)
    # Only devices are asked about, never a WAN stub or a neighbor.
    kinds = {n["id"]: n["kind"] for n in snapshot["nodes"]}
    assert seen and all(kinds[i] not in ("external", "wan", "vpn_peer") for i in seen)


def test_merge_prefers_discovered_link_over_meraki_view(snapshot):
    external = next(n for n in snapshot["nodes"] if n["kind"] == "external")
    lan = next(e for e in snapshot["edges"] if e["kind"] == "lan" and external["id"] in (e["a"], e["b"]))
    other = lan["b"] if lan["a"] == external["id"] else lan["a"]
    discovered = {"id": 1, "from": 7, "to": meraki_graph_id(3, other), "protocol": "cdp"}
    _nodes, edges = _merged_graph(snapshot, edges=[discovered])
    between = [e for e in edges if {e["from"], e["to"]} == {7, meraki_graph_id(3, other)}]
    assert between == [discovered]


def test_merge_stacks_organizations_without_overlap(snapshot):
    nodes_by_id: dict = {}
    merge_meraki_into_graph(
        nodes_by_id,
        [],
        [(1, snapshot), (2, snapshot)],
        host_node=lambda _host_id: None,
        resolve_external=lambda name, ip: external_key(name, ip) if external_key(name, ip) in nodes_by_id else None,
    )
    first = [n["y"] for n in nodes_by_id.values() if n["meraki"]["org_ref"] == 1 and n.get("source") == "meraki"]
    second = [n["y"] for n in nodes_by_id.values() if n["meraki"]["org_ref"] == 2 and n.get("source") == "meraki"]
    assert first and second and max(first) < min(second)
    # A neighbor only Meraki knows is not shared between organizations.
    assert sum(1 for n in nodes_by_id.values() if n["meraki"]["kind"] == "external") == 2


def test_merge_keeps_same_named_neighbors_of_different_sites_apart():
    def site(n: int) -> list[dict]:
        return [
            {"id": f"sw{n}", "kind": "switch", "site": f"N{n}", "label": f"sw{n}"},
            {"id": f"x:N{n}:unknown", "kind": "external", "site": f"N{n}", "label": "Unknown neighbor"},
        ]

    snapshot = {
        "sites": [{"id": "N1", "name": "One"}, {"id": "N2", "name": "Two"}],
        "nodes": site(1) + site(2),
        "edges": [
            {"id": "e1", "kind": "lan", "a": "sw1", "b": "x:N1:unknown"},
            {"id": "e2", "kind": "lan", "a": "sw2", "b": "x:N2:unknown"},
        ],
    }
    nodes, edges = _merged_graph(snapshot, with_host=False)
    assert len(nodes) == 4
    # No node ties the two sites together.
    assert {frozenset((e["from"], e["to"])) for e in edges} == {
        frozenset((meraki_graph_id(3, "sw1"), meraki_graph_id(3, "x:N1:unknown"))),
        frozenset((meraki_graph_id(3, "sw2"), meraki_graph_id(3, "x:N2:unknown"))),
    }


def test_node_details_include_site_configuration_for_the_appliance(snapshot):
    appliance = next(n for n in snapshot["nodes"] if n["kind"] == "appliance")
    details = node_details(snapshot, appliance["id"])
    assert details["site_name"] and any(s["title"] == "VLANs" for s in details["site_sections"])
    switch = next(n for n in snapshot["nodes"] if n["kind"] == "switch")
    switch_details = node_details(snapshot, switch["id"])
    assert switch_details["site_sections"] == []
    # The site's VLANs are still offered for every managed device of the site.
    assert [s["title"] for s in switch_details["site_addressing"]] == ["VLANs"]
    external = next(n for n in snapshot["nodes"] if n["kind"] == "external")
    assert node_details(snapshot, external["id"])["site_addressing"] == []
    assert node_details(snapshot, "nope") is None


def test_deep_search_finds_site_content_and_reports_where(snapshot):
    index = build_search_index(snapshot)
    hits = search_index(index, ["guest", "isolation"], 50)
    assert hits and all(h["node_id"] for h in hits)
    assert "Layer 3 firewall rules" in hits[0]["snippet"]
    # A name match needs no snippet; nonsense matches nothing; limit is honoured.
    by_name = {h["node_id"]: h for h in search_index(index, ["aws-transit"], 50)}
    assert by_name["p:AWS-Transit"]["snippet"] == ""
    assert search_index(index, ["zz-no-such-thing"], 50) == []
    # A client's MAC leads to the device it was seen on.
    switch = next(n for n in snapshot["nodes"] if n["kind"] == "switch")
    mac = next(s for s in switch["sections"] if s["title"] == "Clients (MAC/ARP)")["rows"][0][0]
    assert switch["id"] in {h["node_id"] for h in search_index(index, [mac], 50)}
    assert len(search_index(index, ["mx"], 2)) <= 2


def test_graph_to_snapshot_covers_inventory_and_meraki(snapshot):
    nodes, edges = _merged_graph(snapshot)
    nodes["ext_legacy"] = {"id": "ext_legacy", "label": "legacy", "ip": "10.9.9.9", "in_inventory": False}
    edges.append({"id": 99, "from": 7, "to": "ext_legacy", "protocol": "cdp", "source_interface": "Gi1/0/1"})
    graph = {"nodes": list(nodes.values()), "edges": edges}
    host_sections = {7: [{"title": "VLANs (Plexus)", "kind": "table", "columns": ["ID"], "rows": [["100"]]}]}

    unified = graph_to_snapshot(graph, {3: snapshot}, host_sections, title="Plexus")
    ids = {n["id"] for n in unified["nodes"]}
    assert len(ids) == len(unified["nodes"]) == len(nodes)
    assert all(e["a"] in ids and e["b"] in ids for e in unified["edges"])
    assert all("x" in n and "y" in n for n in unified["nodes"])

    host = next(n for n in unified["nodes"] if n["id"] == "7")
    titles = [s["title"] for s in host["sections"]]
    assert titles[0] == "Overview" and "VLANs (Plexus)" in titles
    assert host["inventory"] == {"host_id": 7}
    legacy = next(n for n in unified["nodes"] if n["id"] == "ext_legacy")
    assert legacy["kind"] == "external"
    assert unified["summary"]["vpn_tunnels"] == snapshot["summary"]["vpn_tunnels"]
    assert any(s["name"] == "Branch-Atlanta" and s["sections"] for s in unified["sites"])
    # The result is a valid viewer document.
    assert "topology-data" in render_topology_html(unified)


def test_graph_to_snapshot_tags_sources_for_the_viewer_picker():
    def ref(node_id: str, provider: str) -> dict:
        return {"org_ref": 1, "node_id": node_id, "site_id": "S", "site_name": "S", "kind": "vpc", "provider": provider}

    graph = {
        "nodes": [
            {"id": 7, "label": "core", "in_inventory": True, "group_id": 1, "group_name": "HQ"},
            {"id": "m:1:hq", "label": "matched", "in_inventory": True, "meraki": ref("hq", "")},
            {"id": "m:1:v1", "label": "vpc-a", "source": "meraki", "meraki": ref("v1", "aws")},
            {"id": "m:1:v2", "label": "vpc-b", "source": "meraki", "meraki": ref("v2", "aws")},
        ],
        "edges": [
            {"from": "m:1:v1", "to": "m:1:v2", "protocol": "attach", "source": "meraki", "provider": "aws"},
            {"from": 7, "to": "m:1:hq", "protocol": "cdp"},
        ],
    }
    unified = graph_to_snapshot(graph, {}, {})
    nodes = {n["id"]: n for n in unified["nodes"]}
    # An inventory host has no provider; one matched to an integration keeps
    # it but stays in the inventory view; an integration-only node is marked.
    assert "provider" not in nodes["7"] and "integration_only" not in nodes["7"]
    assert nodes["m:1:hq"]["provider"] == "meraki" and "integration_only" not in nodes["m:1:hq"]
    assert nodes["m:1:v1"]["provider"] == "aws" and nodes["m:1:v1"]["integration_only"] is True
    assert [e.get("provider") for e in unified["edges"]] == ["aws", None]
    assert 'id="source"' in render_topology_html(unified)
    # What the page's tidy layout reads, for the viewer to lay the map out the same way.
    assert nodes["7"]["topo"] == {"group_name": "HQ", "in_inventory": True}
    assert nodes["m:1:v1"]["topo"] == {
        "source": "meraki",
        "meraki": {"provider": "aws", "node_id": "v1", "kind": "vpc", "org_ref": 1, "site_id": "S", "site_name": "S"},
    }
    assert [e["protocol"] for e in unified["edges"]] == ["attach", "cdp"]


def test_export_inlines_the_page_layout_when_the_frontend_is_built(snapshot, tmp_path, monkeypatch):
    from netcontrol.integrations.meraki import html_export

    script = tmp_path / "viewer-layout.js"
    script.write_text('var PlexusLayout=(function(e){return e})({});var s="</script>";', encoding="utf-8")
    monkeypatch.setattr(html_export, "_LAYOUT_SCRIPT_PATH", script)
    html = render_topology_html(snapshot)
    # Inlined, and unable to close its own script block early.
    assert '<script>var PlexusLayout=(function(e){return e})({});var s="<\\/script>";</script>' in html

    monkeypatch.setattr(html_export, "_LAYOUT_SCRIPT_PATH", tmp_path / "missing.js")
    # Not built: the viewer keeps the export's own layout.
    assert "<script></script>" in render_topology_html(snapshot)
    assert "__LAYOUT_JS__" not in render_topology_html(snapshot)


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
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-meraki")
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


def test_api_requires_authentication(api):
    api._c.cookies.clear()
    assert api.get("/api/sources").status_code == 401


def test_api_org_crud_never_returns_the_api_key(api):
    created = api.post("/api/sources", json={"name": "Acme", "api_key": "super-secret-key", "org_id": "123"})
    assert created.status_code == 201, created.text
    org = created.json()["org"]
    assert org["has_api_key"] is True and org["options"]["include_lldp_cdp"] is True
    assert "super-secret-key" not in created.text

    listing = api.get("/api/sources")
    assert "super-secret-key" not in listing.text and "api_key_enc" not in listing.text

    # Duplicate name and non-Meraki base URL are rejected.
    assert api.post("/api/sources", json={"name": "Acme"}).status_code == 409
    bad = api.post("/api/sources", json={"name": "Evil", "base_url": "https://evil.example.com/api/v1"})
    assert bad.status_code == 400

    # An update without api_key keeps the stored key.
    updated = api.put(f"/api/sources/{org['id']}", json={"options": {"ssh_enrich": True}})
    assert updated.status_code == 200
    assert updated.json()["org"]["has_api_key"] is True and updated.json()["org"]["options"]["ssh_enrich"] is True

    assert api.delete(f"/api/sources/{org['id']}").status_code == 200
    assert api.get("/api/sources").json()["orgs"] == []


def test_api_build_requires_api_key(api):
    org = api.post("/api/sources", json={"name": "NoKey"}).json()["org"]
    assert api.post(f"/api/sources/{org['id']}/build").status_code == 400


def test_api_sources_paths_serve_every_provider_and_the_meraki_paths_are_gone(api):
    # The provider-neutral paths are the only ones: nothing a non-Meraki
    # source does is requested from a path that says Meraki.
    created = api.post(
        "/api/sources", json={"name": "Branch FMC", "provider": "fmc", "base_url": "https://fmc.example"}
    )
    assert created.status_code == 201, created.text
    org = created.json()["org"]
    assert org["provider"] == "fmc"

    assert [o["id"] for o in api.get("/api/sources").json()["orgs"]] == [org["id"]]
    assert api.get("/api/meraki/orgs").status_code == 404

    checked = api.post(f"/api/sources/{org['id']}/validate")
    assert checked.status_code == 200 and checked.json()["ok"] is False
    assert api.post(f"/api/meraki/orgs/{org['id']}/validate").status_code == 404
    assert api.post(f"/api/sources/{org['id']}/build").status_code == 400

    updated = api.put(f"/api/sources/{org['id']}", json={"name": "HQ FMC"})
    assert updated.status_code == 200 and updated.json()["org"]["name"] == "HQ FMC"
    assert api.get("/api/sources/snapshots").status_code == 200
    assert api.get("/api/sources/subnets").status_code == 200
    assert api.post("/api/sources/999999/validate").status_code == 404

    assert api.delete(f"/api/sources/{org['id']}").status_code == 200
    assert api.get("/api/sources").json()["orgs"] == []


def _add_inventory_host(api, hostname: str, ip: str) -> int:
    group = api.post("/api/inventory", json={"name": "core", "description": ""})
    assert group.status_code in (200, 201), group.text
    host = api.post(
        f"/api/inventory/{group.json()['id']}/hosts",
        json={"hostname": hostname, "ip_address": ip, "device_type": "cisco_xe"},
    )
    assert host.status_code in (200, 201), host.text
    return host.json()["id"]


def test_api_sample_build_is_merged_into_the_topology(api):
    assert not any(n.get("meraki") for n in api.get("/api/topology").json()["nodes"])

    built = api.post("/api/sources/sample")
    assert built.status_code == 201, built.text
    snapshot_id, org_ref = built.json()["snapshot_id"], built.json()["org_ref"]

    listed = api.get("/api/sources/snapshots").json()["snapshots"]
    assert listed[0]["id"] == snapshot_id and listed[0]["summary"]["sites"] > 0
    assert "snapshot_json" not in listed[0]
    data = api.get(f"/api/sources/snapshots/{snapshot_id}/data").json()
    assert data["schema"] == 1 and data["nodes"]

    # The build shows up on the normal topology graph straight away.
    graph = api.get("/api/topology").json()
    # Every snapshot node is on the map exactly once: as a Meraki node, or
    # collapsed into the inventory host / external neighbor it matched (the
    # dev-bootstrap database seeds hosts that overlap the sample addresses).
    referenced = [n for n in graph["nodes"] if n.get("meraki")]
    assert len(referenced) == len(data["nodes"])
    assert {n["meraki"]["node_id"] for n in referenced} == {n["id"] for n in data["nodes"]}
    assert all(n["meraki"]["org_ref"] == org_ref and "x" in n and "y" in n for n in referenced)
    meraki_nodes = [n for n in referenced if n.get("source") == "meraki"]
    assert len(meraki_nodes) > 50 and not any(n["in_inventory"] for n in meraki_nodes)
    ids = {n["id"] for n in graph["nodes"]}
    assert all(e["from"] in ids and e["to"] in ids for e in graph["edges"])
    assert {"vpn", "wan"} <= {e["protocol"] for e in graph["edges"]}

    # A single-group view stays inventory-only.
    assert not any(n.get("meraki") for n in api.get("/api/topology?group_id=999").json()["nodes"])

    appliance = next(n for n in meraki_nodes if n["meraki"]["kind"] == "appliance")
    details = api.get("/api/sources/nodes", params={"org_ref": org_ref, "node_id": appliance["meraki"]["node_id"]})
    assert details.status_code == 200
    assert details.json()["sections"] and details.json()["site_sections"]
    assert api.get("/api/sources/nodes", params={"org_ref": org_ref, "node_id": "nope"}).status_code == 404

    hits = api.get("/api/topology/search/deep", params={"q": "guest isolation"}).json()["results"]
    assert hits and hits[0]["org_ref"] == org_ref
    on_map = {(n["meraki"]["org_ref"], n["meraki"]["node_id"]) for n in graph["nodes"] if n.get("meraki")}
    assert all((h["org_ref"], h["node_id"]) in on_map for h in hits)
    assert api.get("/api/topology/search/deep", params={"q": "x"}).status_code == 422

    # Deleting the snapshot takes Meraki back off the map.
    assert api.delete(f"/api/sources/snapshots/{snapshot_id}").status_code == 200
    assert api.get(f"/api/sources/snapshots/{snapshot_id}").status_code == 404
    assert not any(n.get("meraki") for n in api.get("/api/topology").json()["nodes"])
    assert api.get("/api/topology/search/deep", params={"q": "guest isolation"}).json()["results"] == []


def test_api_lists_subnets_of_the_latest_snapshots(api):
    assert api.get("/api/sources/subnets").json() == {"subnets": []}
    assert api.post("/api/sources/sample").status_code == 201

    subnets = api.get("/api/sources/subnets").json()["subnets"]
    data = next(s for s in subnets if s["cidr"] == "10.0.10.0/24")
    assert data["site_name"] == "HQ-DataCenter" and data["in_vpn"] is True
    # The owner is a node of the merged map.
    on_map = {
        (n["meraki"]["org_ref"], n["meraki"]["node_id"])
        for n in api.get("/api/topology").json()["nodes"]
        if n.get("meraki")
    }
    assert (data["org_ref"], data["node_id"]) in on_map

    # An address typed into the search box finds the device whose subnet
    # holds it, the subnet being the snippet; a network as well.
    hits = api.get("/api/topology/search/deep", params={"q": "10.0.10.25"}).json()["results"]
    assert hits and (hits[0]["org_ref"], hits[0]["node_id"]) == (data["org_ref"], data["node_id"])
    assert hits[0]["snippet"] == "HQ-DataCenter · Subnets: 10.0.10.0/24 VLAN 10 Data" and hits[0]["label"]
    assert [(h["org_ref"], h["node_id"]) for h in hits].count((data["org_ref"], data["node_id"])) == 1
    hits = api.get("/api/topology/search/deep", params={"q": "10.0.10.0/24"}).json()["results"]
    assert (hits[0]["org_ref"], hits[0]["node_id"]) == (data["org_ref"], data["node_id"])


def test_api_meraki_clients_join_mac_tracking(api):
    assert api.get("/api/mac-tracking/stats").json()["meraki_clients"] == 0
    built = api.post("/api/sources/sample")
    assert built.status_code == 201, built.text
    org_ref, tracked = built.json()["org_ref"], built.json()["clients_tracked"]
    assert tracked > 0

    stats = api.get("/api/mac-tracking/stats").json()
    assert stats["meraki_clients"] == tracked and stats["meraki_devices"] > 0
    assert stats["total_entries"] >= tracked and stats["unique_macs"] >= tracked

    # Any MAC format finds the client, with the Meraki device it was seen on.
    hits = api.get("/api/mac-tracking/search", params={"query": "3C22.FB01.0102"}).json()
    assert len(hits) == 1
    hit = hits[0]
    assert hit["source"] == "meraki" and hit["host_id"] is None and hit["org_ref"] == org_ref
    assert hit["mac_address"] == "3c:22:fb:01:01:02" and hit["vlan"] == 20 and hit["port_name"] == "2"
    assert hit["hostname"] and hit["entry_type"] == "wired"
    # The demo build stamps its clients with the time of the build, so they
    # are fresh: IPAM counts their addresses as seen.
    seen_at = datetime.strptime(hit["last_seen"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    assert timedelta(0) <= datetime.now(UTC) - seen_at < timedelta(minutes=5)
    assert api.get(f"/api/ipam/address/{hit['ip_address']}").json()["seen"]["seen_via"] == ["meraki"]
    on_map = {
        (n["meraki"]["org_ref"], n["meraki"]["node_id"])
        for n in api.get("/api/topology").json()["nodes"]
        if n.get("meraki")
    }
    assert (hit["org_ref"], hit["node_id"]) in on_map
    # IP and client name match too; wireless clients carry their SSID.
    assert any(h["mac_address"] == hit["mac_address"] for h in _mac_search(api, hit["ip_address"]))
    # A laptop is dual stack: any spelling of its IPv6 address finds it. The
    # phone has none, and no link-local address is kept.
    (laptop,) = _mac_search(api, "2001:DB8:1:10:0:0:0:61")
    assert (laptop["mac_address"], laptop["ip_address"]) == ("3c:22:fb:01:01:01", "10.1.10.61")
    assert (laptop["ip6_address"], hit["ip6_address"]) == ("2001:db8:1:10::61", "")
    assert _mac_search(api, "fe80::3e22") == []
    guest = _mac_search(api, "GUEST-1-1")
    assert [(g["ssid"], g["entry_type"]) for g in guest] == [("Guest", "wireless")]
    assert _mac_search(api, "zz-no-such-client") == []

    # A second collection refreshes the same rows instead of adding more.
    assert api.post("/api/sources/sample").json()["clients_tracked"] == tracked
    assert api.get("/api/mac-tracking/stats").json()["meraki_clients"] == tracked

    # Clients outlive their snapshot but not their organization: the cleanup
    # keeps the fresh ones and removes those not seen for its days.
    assert api.post("/api/mac-tracking/cleanup", params={"days": 1}).json()["removed"] == 0
    _age_meraki_clients(3)
    assert api.post("/api/mac-tracking/cleanup", params={"days": 1}).json()["removed"] == tracked
    assert api.post("/api/sources/sample").json()["clients_tracked"] == tracked
    assert api.delete(f"/api/sources/{org_ref}").status_code == 200
    assert api.get("/api/mac-tracking/stats").json()["meraki_clients"] == 0


def _mac_search(api, query: str) -> list[dict]:
    return api.get("/api/mac-tracking/search", params={"query": query}).json()


def _age_meraki_clients(days: int) -> None:
    """Move the ``last_seen`` of every stored Meraki client ``days`` days back."""
    stamp = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    asyncio.run(pg_raw.execute("UPDATE meraki_clients SET last_seen = $1", stamp))


def test_sample_clients_are_last_seen_at_the_build_time():
    def last_seen(raw: dict) -> set[str]:
        return {c["lastSeen"] for detail in raw["networks_detail"].values() for c in detail.get("clients") or []}

    # Without a time the payload is the same on every call.
    assert last_seen(build_sample_raw()) == {"2026-01-01T00:00:00Z"}
    assert build_sample_raw() == build_sample_raw()
    built_at = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone(timedelta(hours=2)))
    raw = build_sample_raw(now=built_at)
    assert last_seen(raw) == {"2026-03-04T03:06:07Z"}
    assert {record["last_seen"] for record in client_records(raw)} == {"2026-03-04 03:06:07"}


def test_api_meraki_neighbor_collapses_into_inventory_host(api):
    # The sample's LLDP neighbor is core-sw1 / 10.0.0.2. The host is added
    # *after* nothing has been built, and has no discovered links of its own.
    _add_inventory_host(api, "core-sw1", "10.0.0.2")
    assert api.post("/api/sources/sample").status_code == 201

    graph = api.get("/api/topology").json()
    host = next(n for n in graph["nodes"] if (n.get("meraki") or {}).get("kind") == "external")
    assert host["in_inventory"] is True and isinstance(host["id"], int)
    assert not any(str(n["id"]).startswith("ext_") for n in graph["nodes"])
    assert any(host["id"] in (e["from"], e["to"]) and e.get("source") == "meraki" for e in graph["edges"])


def test_api_topology_html_export(api):
    _add_inventory_host(api, "core-sw1", "10.0.0.2")
    assert api.post("/api/sources/sample").status_code == 201

    inline = api.get("/api/topology/export.html")
    assert inline.status_code == 200 and inline.headers["content-type"].startswith("text/html")
    csp = inline.headers["Content-Security-Policy"]
    # Sandboxed away from the Plexus origin and never framed.
    assert "sandbox allow-scripts" in csp and "allow-same-origin" not in csp
    assert "frame-ancestors 'none'" in csp
    assert inline.headers["X-Frame-Options"] == "DENY"
    assert "content-disposition" not in inline.headers

    embedded = re.search(r'<script type="application/json" id="topology-data">(.*?)</script>', inline.text, re.S)
    exported = json.loads(embedded.group(1))
    kinds = {n["kind"] for n in exported["nodes"]}
    assert {"appliance", "switch", "wan", "vpn_peer"} <= kinds
    host = next(n for n in exported["nodes"] if n.get("inventory"))
    assert host["id"] == str(host["inventory"]["host_id"]) and host["sections"][0]["title"] == "Overview"
    ids = {n["id"] for n in exported["nodes"]}
    assert all(e["a"] in ids and e["b"] in ids for e in exported["edges"])

    download = api.get("/api/topology/export.html?download=1")
    assert download.headers["content-disposition"].startswith('attachment; filename="topology-plexus-')

    # With no Meraki data the export is still a valid inventory-only map.
    group_only = api.get("/api/topology/export.html?group_id=999")
    assert group_only.status_code == 200


def _exported_nodes(client) -> list[dict]:
    page = client.get("/api/topology/export.html")
    assert page.status_code == 200, page.text
    embedded = re.search(r'<script type="application/json" id="topology-data">(.*?)</script>', page.text, re.S)
    return json.loads(embedded.group(1))["nodes"]


def _config_section(nodes: list[dict], host_id: int) -> dict | None:
    node = next(n for n in nodes if (n.get("inventory") or {}).get("host_id") == host_id)
    return next((s for s in node["sections"] if s["title"].startswith("Configuration (backup")), None)


def _back_up_a_mapped_host(portal, config: str) -> int:
    """Put a seeded inventory host on the map (the map draws hosts that have
    a neighbor link) and store a backup for it."""
    import routes.database as db
    from netcontrol.routes.topology import invalidate_topology_cache

    host = portal.call(db.get_all_hosts)[0]
    portal.call(
        db.upsert_topology_link,
        host["id"],
        host["ip_address"],
        "Gi1/0/1",
        None,
        "192.0.2.250",
        "edge-neighbor.example.com",
        "Gi0/1",
    )
    # A map assembled before the link (or by an earlier test) is not reused.
    invalidate_topology_cache()
    portal.call(db.create_config_backup, None, host["id"], config)
    return host["id"]


def test_api_topology_html_export_carries_masked_configs(api):
    config = "hostname sw1\nenable secret 5 $1$abcd$Q2xJdW1hY2hpbmU\ninterface Gi1/0/1\n description uplink\n"
    host_id = _back_up_a_mapped_host(api._c.portal, config)

    section = _config_section(_exported_nodes(api), host_id)
    assert section is not None and section["kind"] == "text"
    assert "hostname sw1" in section["text"] and " description uplink" in section["text"]
    assert "Q2xJdW1hY2hpbmU" not in section["text"]


def test_api_topology_html_export_leaves_configs_out_without_backup_access(monkeypatch, request):
    from mcp_helpers import admin_client, user_client

    admin = admin_client(monkeypatch, request)
    host_id = _back_up_a_mapped_host(admin.raw.portal, "hostname sw1\n")

    assert _config_section(_exported_nodes(admin), host_id) is not None
    viewer = user_client(admin, "map-viewer", features=["topology"])
    assert _config_section(_exported_nodes(viewer), host_id) is None


def test_api_build_job_runs_collector_and_stores_snapshot(api, monkeypatch):
    import netcontrol.routes.meraki_topology as routes_module

    async def _fake_collect(_client, org_id, _options, progress, **_kwargs):
        assert org_id == "sample"
        progress({"phase": "inventory"})
        return build_sample_raw(branches=2)

    monkeypatch.setattr(routes_module, "collect_organization", _fake_collect)
    org = api.post("/api/sources", json={"name": "Acme", "api_key": "k", "org_id": "sample"}).json()["org"]
    started = api.post(f"/api/sources/{org['id']}/build")
    assert started.status_code == 202, started.text

    # Wait on the clock, not a request count: a loaded CI runner can answer
    # hundreds of status reads before the build's background task finishes.
    deadline = time.monotonic() + 30
    job = api.get(f"/api/sources/builds/{started.json()['job_id']}").json()
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.02)
        job = api.get(f"/api/sources/builds/{started.json()['job_id']}").json()
    assert job["status"] == "completed", job
    assert job["result"]["summary"]["sites"] == 4
    refreshed = api.get("/api/sources").json()["orgs"][0]
    assert refreshed["last_build_status"] == "success" and refreshed["snapshot_count"] == 1


# ── Forwarding data (path tracing) ───────────────────────────────────────────


def _node_of(snapshot: dict, node_id: str) -> dict:
    return next(n for n in snapshot["nodes"] if n["id"] == node_id)


def _policy(block: dict, name: str) -> dict:
    return next(p for p in block["policies"] if p["name"] == name)


def test_meraki_address_syntax_is_resolved():
    vlans = {"30": "10.2.30.0/24", "10": "10.2.10.0/24"}
    assert meraki_addresses("Any", vlans) == (["any"], [])
    assert meraki_addresses("VLAN(30).*", vlans) == (["10.2.30.0/24"], [])
    assert meraki_addresses("VLAN(30).17, 10.9.0.5,192.168.1.0/24", vlans) == (
        ["10.2.30.17/32", "10.9.0.5/32", "192.168.1.0/24"],
        [],
    )
    assert meraki_addresses("10.1.2.3/16", vlans) == (["10.1.0.0/16"], [])
    assert meraki_addresses("VLAN(77).*, www.example.com", vlans) == ([], ["VLAN(77).*", "www.example.com"])
    assert meraki_addresses("10.0.0.1, any", vlans) == (["any"], [])


def test_snapshot_branch_appliance_carries_its_forwarding_block(snapshot):
    block = _node_of(snapshot, "d:Q2MX-0002-0001")["forwarding"]  # Branch-Atlanta
    assert set(block) == {"version", "interfaces", "routes", "vpn", "policies", "nat", "not_collected"}
    interfaces = {i["name"]: i for i in block["interfaces"]}
    assert interfaces["VLAN 10"] == {
        "name": "VLAN 10",
        "kind": "vlan",
        "ip": "10.2.10.1",
        "cidr": "10.2.10.0/24",
        "zone": "",
        "vrf": "",
        "enabled": True,
    }
    assert interfaces["wan1"]["kind"] == "wan" and interfaces["wan1"]["ip"] == "198.51.100.12"
    routes = {(r["prefix"], r["kind"]): r for r in block["routes"]}
    assert routes[("10.2.30.0/24", "connected")]["advertised"] is False
    static = routes[("172.16.2.0/24", "static")]
    assert (static["next_hop"], static["interface"], static["source"]) == ("10.2.0.11", "VLAN 99", "Static route Lab")
    autovpn = routes[("10.0.10.0/24", "autovpn")]
    assert autovpn["peer"] == {"site": "N_1000"} and autovpn["source"] == "AutoVPN from HQ-DataCenter"
    defaults = [r for r in block["routes"] if r["kind"] == "default"]
    assert [(r["interface"], r["next_hop"]) for r in defaults] == [("wan1", "198.51.100.1"), ("wan2", "203.0.113.1")]
    assert block["vpn"] == []
    # Policies in the order the MX applies them; Meraki syntax resolved.
    assert [(p["name"], p["kind"], p["applies"], p["default"]) for p in block["policies"]] == [
        ("Layer 3 firewall rules", "firewall", "lan_in", "allow"),
        ("Site-to-site VPN firewall rules", "vpn_firewall", "vpn_out", "allow"),
        ("Inbound firewall rules", "inbound", "wan_in", "deny"),
    ]
    guest = _policy(block, "Layer 3 firewall rules")["rules"][0]
    assert (guest["index"], guest["action"], guest["src"], guest["dst"], guest["comment"]) == (
        1,
        "deny",
        ["10.2.30.0/24"],
        ["10.0.0.0/8"],
        "Guest isolation",
    )
    # The trailing default rule of the Dashboard is kept as the last rule.
    assert _policy(block, "Layer 3 firewall rules")["rules"][-1]["comment"] == "Default rule"
    vpn_rule = _policy(block, "Site-to-site VPN firewall rules")["rules"][0]
    assert vpn_rule["src"] == ["10.1.30.0/24", "10.2.30.0/24"] and vpn_rule["action"] == "deny"
    assert [n["kind"] for n in block["nat"]] == ["interface_pat"]
    assert block["nat"][0]["translated_src"] == ["interface"]
    assert block["not_collected"] == ["Layer 7 firewall rules", "Group policies"]


def test_only_the_collected_deployment_mode_gives_an_appliance_its_uplink_nat():
    # An MX in routed mode hides sources behind its uplink address; a vMX in
    # passthrough / VPN concentrator mode (no VLAN, no single LAN, only its
    # uplink) bridges the VPC and does not. The collected deployment mode
    # says which; when the settings were not read nothing is assumed and the
    # block says so, whatever LAN data came back.
    def block(settings: dict | None, lan: dict) -> dict:
        return appliance_block(
            detail={"appliance_settings": settings, "vlans": [], "single_lan": lan, "static_routes": []},
            vpn={},
            vpn_by_net={},
            net_details={},
            net_names={},
            uplinks=[{"interface": "wan1", "ip": "10.50.1.10", "gateway": "10.50.1.1", "status": "active"}],
            peers_cfg={},
            vpn_firewall=None,
        )

    lan = {"subnet": "192.168.128.0/24", "applianceIp": "192.168.128.1"}
    concentrator = block({"deploymentMode": "passthrough"}, {})
    assert [i["kind"] for i in concentrator["interfaces"]] == ["wan"]
    assert concentrator["nat"] == [] and UPLINK_NAT_MODE not in concentrator["not_collected"]
    assert [n["kind"] for n in block({"deploymentMode": "routed"}, lan)["nat"]] == ["interface_pat"]
    unread = block(None, lan)
    assert unread["nat"] == [] and UPLINK_NAT_MODE in unread["not_collected"]


def _appliance_routes(detail: dict, uplinks: list[dict]) -> list[dict]:
    block = appliance_block(
        detail=detail,
        vpn={},
        vpn_by_net={},
        net_details={},
        net_names={},
        uplinks=uplinks,
        peers_cfg={},
        vpn_firewall=None,
    )
    return block["routes"]


def test_appliance_routes_the_networks_it_exports_by_its_uplink():
    # A vMX in concentrator mode: no VLANs, the VPC range exported into AutoVPN.
    uplinks = [
        {"interface": "wan1", "status": "failed", "ip": "10.50.9.10", "gateway": "10.50.9.1"},
        {"interface": "wan2", "status": "active", "ip": "10.50.1.10", "gateway": "10.50.1.1"},
    ]
    detail = {"site_to_site_vpn": {"subnets": [{"localSubnet": "10.50.0.0/16", "useVpn": True}]}}
    exported = [r for r in _appliance_routes(detail, uplinks) if r["prefix"] == "10.50.0.0/16"]
    assert [(r["kind"], r["next_hop"], r["interface"], r["source"], r["advertised"]) for r in exported] == [
        ("static", "10.50.1.1", "wan2", "Site-to-site VPN local network", True)
    ]
    # No live uplink: the route is kept, its next hop unknown.
    exported = [r for r in _appliance_routes(detail, uplinks[:1]) if r["prefix"] == "10.50.0.0/16"]
    assert [(r["next_hop"], r["interface"]) for r in exported] == [("", "")]
    # A network that is already a VLAN (or inside one) is not routed again.
    detail = {
        "vlans": [{"id": 10, "subnet": "10.2.10.0/24", "applianceIp": "10.2.10.1"}],
        "site_to_site_vpn": {
            "subnets": [
                {"localSubnet": "10.2.10.0/24", "useVpn": True},
                {"localSubnet": "10.2.10.128/25", "useVpn": True},
            ]
        },
    }
    routes = _appliance_routes(detail, uplinks)
    assert [(r["prefix"], r["kind"]) for r in routes if r["kind"] != "default"] == [("10.2.10.0/24", "connected")]


def test_snapshot_hub_appliance_has_nat_and_inbound_rules(snapshot):
    block = _node_of(snapshot, "d:Q2MX-0000-0001")["forwarding"]  # HQ-DataCenter
    nat = {n["kind"]: n for n in block["nat"]}
    assert list(nat) == ["one_to_one", "port_forward", "one_to_many", "interface_pat"]
    assert (nat["one_to_one"]["original_dst"], nat["one_to_one"]["translated_dst"]) == (
        ["198.51.100.150/32"],
        ["10.0.10.80/32"],
    )
    assert nat["one_to_one"]["dst_interface"] == "wan1" and nat["one_to_one"]["allowed_src"] == ["any"]
    forward = nat["port_forward"]
    assert (forward["original_dst"], forward["original_port"], forward["translated_port"]) == (
        ["interface"],
        "2222",
        "22",
    )
    assert forward["allowed_src"] == ["203.0.113.0/24"] and forward["dst_interface"] == ""
    assert nat["one_to_many"]["translated_dst"] == ["10.0.10.25/32"] and nat["one_to_many"]["protocol"] == "tcp"
    inbound = _policy(block, "Inbound firewall rules")["rules"]
    assert (inbound[0]["action"], inbound[0]["dst"], inbound[0]["dst_ports"]) == ("allow", ["10.0.10.80/32"], "443")
    assert inbound[1]["action"] == "deny"
    # AutoVPN routes back to every spoke, and the subnets of the non-Meraki peer.
    routes = {(r["prefix"], r["kind"]): r for r in block["routes"]}
    assert routes[("10.2.10.0/24", "autovpn")]["peer"] == {"site": "N_1002"}
    assert routes[("172.21.0.0/16", "vpn3p")]["peer"] == {"org_node": "p:AWS-Transit"}
    assert routes[("10.0.10.0/24", "connected")]["interface"] == "VLAN 10"
    assert "Routes learned by BGP" in block["not_collected"]


def test_snapshot_l3_switch_and_vpn_peer_carry_forwarding(snapshot):
    switch = _node_of(snapshot, "d:Q2SW-0000-0001")["forwarding"]
    assert switch["interfaces"][0]["name"] == "Servers" and switch["interfaces"][0]["kind"] == "svi"
    assert switch["interfaces"][0]["ip"] == "10.0.100.1"
    assert [(r["prefix"], r["kind"], r["next_hop"]) for r in switch["routes"]] == [
        ("10.0.100.0/24", "connected", ""),
        ("0.0.0.0/0", "static", "10.0.0.1"),
    ]
    acl = switch["policies"][0]
    assert (acl["name"], acl["kind"], acl["applies"], acl["stateful"]) == ("Switch ACL", "acl", "any", False)
    assert acl["rules"][0]["src"] == ["10.0.30.0/24"] and acl["rules"][0]["dst"] == ["10.0.100.0/24"]
    assert switch["not_collected"] == []
    # A switch with no SVI forwards nothing of its own.
    assert "forwarding" not in _node_of(snapshot, "d:Q2SW-0002-0001")
    peer = _node_of(snapshot, "p:AWS-Transit")["forwarding"]
    assert [(r["prefix"], r["kind"]) for r in peer["routes"]] == [("172.21.0.0/16", "connected")]
    assert peer["not_collected"] == ["Everything behind a non-Meraki VPN peer"]


def test_snapshot_lists_the_new_rule_sets_in_the_details(snapshot):
    hub = next(s for s in snapshot["sites"] if s["name"] == "HQ-DataCenter")
    titles = {s["title"] for s in hub["sections"]}
    assert {"Inbound firewall rules", "Site-to-site VPN firewall rules", "1:Many NAT"} <= titles
    assert _section(hub, "1:Many NAT")["rows"][0][:3] == ["198.51.100.151", "internet1", "Mail relay"]
    vpn_rules = _section(hub, "Site-to-site VPN firewall rules")
    assert vpn_rules["rows"][0][-1] == "Block guest VLANs over the VPN"
    switch = _node_of(snapshot, "d:Q2SW-0000-0001")
    assert _section(switch, "Switch ACL")["rows"][0][-1] == "Guest to servers"


def test_forwarding_of_a_capture_without_the_new_collections():
    raw = build_sample_raw(branches=1)
    raw["org"].pop("vpn_firewall")
    for detail in raw["networks_detail"].values():
        for key in ("inbound_firewall", "one_to_many_nat", "switch_acl", "l3_firewall"):
            detail.pop(key, None)
    detail = raw["networks_detail"]["N_1002"]
    detail["vlans"][0]["vpnNatSubnet"] = "172.23.10.0/24"
    # A warm spare forwards like the primary.
    primary = next(d for d in raw["devices"] if d["serial"] == "Q2MX-0002-0001")
    raw["devices"].append(dict(primary, serial="Q2MX-0002-0002", name="spare"))
    snap = build_snapshot(raw)
    block = _node_of(snap, "d:Q2MX-0002-0001")["forwarding"]
    assert block["policies"] == []
    assert block["not_collected"] == [
        "Layer 3 firewall rules",
        "Site-to-site VPN firewall rules",
        "Inbound firewall rules",
        "1:Many NAT",
        "Layer 7 firewall rules",
        "Group policies",
    ]
    vpn_nat = next(n for n in block["nat"] if n["kind"] == "vpn_nat")
    assert (vpn_nat["original_src"], vpn_nat["translated_src"]) == (["10.2.10.0/24"], ["172.23.10.0/24"])
    assert _node_of(snap, "d:Q2MX-0002-0002")["forwarding"] == block
    assert _node_of(snap, "d:Q2SW-0000-0001")["forwarding"]["not_collected"] == ["Switch ACL"]


@pytest.mark.asyncio
async def test_collect_organization_reads_the_rule_sets_best_effort():
    payloads = {
        "organizations/1": {"id": "1", "name": "Acme"},
        "organizations/1/networks": [{"id": "N1", "name": "HQ", "productTypes": ["appliance", "switch"]}],
        "organizations/1/devices": [],
        "organizations/1/appliance/vpn/vpnFirewallRules": {"rules": [{"policy": "allow", "srcCidr": "Any"}]},
        "networks/N1/appliance/firewall/oneToManyNatRules": {"rules": [{"publicIp": "198.51.100.5", "portRules": []}]},
        "networks/N1/switch/accessControlLists": {"rules": [{"policy": "deny", "srcCidr": "10.0.0.0/8"}]},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        if path in payloads:
            return httpx.Response(200, json=payloads[path])
        if path == "networks/N1/appliance/firewall/inboundFirewallRules":
            return httpx.Response(403, json={"errors": ["forbidden"]})
        return httpx.Response(404, json={"errors": ["n/a"]})

    async with _client(handler, max_retries=0) as client:
        raw = await collect_organization(client, "1")
    assert raw["org"]["vpn_firewall"]["rules"][0]["policy"] == "allow"
    detail = raw["networks_detail"]["N1"]
    assert detail["one_to_many_nat"]["rules"][0]["publicIp"] == "198.51.100.5"
    assert detail["switch_acl"]["rules"][0]["policy"] == "deny"
    # Denied: recorded, and the rest of the build goes on.
    assert "inbound_firewall" not in detail
    assert [(e["path"], e["status"]) for e in raw["errors"]] == [
        ("networks/N1/appliance/firewall/inboundFirewallRules", 403)
    ]

    # Without the firewall and switch routing options none of them is asked for.
    async with _client(handler, max_retries=0) as client:
        bare = await collect_organization(client, "1", {"include_firewall": False, "include_switch_routing": False})
    assert "vpn_firewall" not in bare["org"] and bare["errors"] == []
    assert not {"one_to_many_nat", "inbound_firewall", "switch_acl"} & set(bare["networks_detail"]["N1"])


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        # SQLite default: naive UTC text.
        ("2026-10-09 12:00:00", "2026-10-09T12:00:00+00:00"),
        # Postgres NOW()::text: hour-only offset, which browsers do not parse.
        ("2026-10-09 12:00:00.123456+00", "2026-10-09T12:00:00.123456+00:00"),
        ("2026-10-09T12:00:00Z", "2026-10-09T12:00:00+00:00"),
        ("2026-10-09T14:00:00+02:00", "2026-10-09T14:00:00+02:00"),
        ("", None),
        (None, None),
    ],
)
def test_utc_iso_normalises_both_engines_stamps(stored, expected):
    from netcontrol.routes.meraki_topology import _utc_iso

    assert _utc_iso(stored) == expected
