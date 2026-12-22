"""An OPNsense firewall's OpenVPN clients as addresses in use in IPAM.

The connected clients' tunnel addresses are the leases, and the OpenVPN
tunnel networks the scopes, of a DHCP server of the firewall's own
(``netcontrol.integrations.opnsense.address_use``, the lease feed's
``OPNSENSE``), next to the server that holds its DHCP leases
(``opnsense_collection.sync_clients``). Each is replaced only when its own
read answered: every combination of failed reads is covered here.
"""

from __future__ import annotations

import copy

import pytest
import routes.database as db
from netcontrol.integrations.opnsense import address_use as opnsense_use
from netcontrol.integrations.opnsense.normalize import build_snapshot
from netcontrol.integrations.opnsense.sample import build_sample_raw
from netcontrol.routes import lease_feed, opnsense_collection, state
from netcontrol.routes.dhcp_adapters import is_collection_fed
from netcontrol.routes.lease_feed import SECTION_ADDRESS_USE

from test_opnsense_topology import FIREWALL, _kv, _node

URL = "https://fw-ovpn.example.com"
DHCP_KEY = URL
OPENVPN_KEY = "opnsense:openvpn:fw-ovpn.example.com"
USER = "192.0.2.226"
SECOND_USER = "203.0.113.100"


def _raw() -> dict:
    raw = build_sample_raw()
    raw["firewall"]["base_url"] = URL
    raw["firewall"]["name"] = "Edge firewall"
    return raw


def _client(address: str, user: str, ident: str = "1") -> dict:
    return {
        "id": f"{ident}_198.51.100.60:40000",
        "service_id": f"openvpn/{ident}",
        "type": "server",
        "description": "Legacy server" if ident == "3" else "Road warrior",
        "status": "ok",
        "is_client": True,
        "common_name": f"{user}.example",
        "username": user,
        "real_address": "198.51.100.60:40000",
        "virtual_address": address,
    }


# ── The pure builder ─────────────────────────────────────────────────────────


def test_connected_openvpn_clients_hold_their_tunnel_addresses():
    raw = _raw()
    raw["openvpn"].append({**_client(SECOND_USER, "bo", "3"), "virtual_ipv6_address": "2001:db8:30::7"})
    snapshot = build_snapshot(raw)
    found = opnsense_use.address_use(raw, snapshot)
    leases = {lease["address"]: lease for lease in found["leases"]}
    # The OpenVPN client instance (the firewall dials out, 192.0.2.250) is no user.
    assert set(leases) == {USER, SECOND_USER, "2001:db8:30::7"}
    lease = leases[USER]
    assert lease["state"] == "active" and lease["scope_subnet"] == "192.0.2.224/28"
    assert lease["client_id"] == "ana" and lease["hostname"] == "ana.example"
    assert lease["metadata"] == {
        "source": "remote_user",
        "user_id": "",
        "server": "Road warrior",
        "pool": "Road warrior",
    }
    assert leases["2001:db8:30::7"]["scope_subnet"] == "2001:db8:30::/64"
    # Only the IPv4 OpenVPN networks are scopes: no WireGuard, no IPsec mobile pool.
    scopes = {scope["subnet"]: scope for scope in found["scopes"]}
    assert set(scopes) == {"192.0.2.224/28", "203.0.113.96/27"}
    assert scopes["192.0.2.224/28"]["used_addresses"] == 1 and scopes["192.0.2.224/28"]["total_addresses"] == 14
    assert scopes["203.0.113.96/27"]["used_addresses"] == 1
    assert found["counts"] == {"remote_users": 3, "in_pools": 3, "outside_pools": 0, "vpn_pools": 2}
    assert found["panels"][0]["node_id"] == FIREWALL
    assert opnsense_use.source_key(raw, snapshot) == OPENVPN_KEY
    assert opnsense_use.source_key({"firewall": {}}, snapshot) == ""


def test_the_builder_says_what_was_not_read():
    raw = _raw()
    # The OpenVPN status was not read (refused, or VPN tunnels off): nothing to change.
    for missing in (None, "absent"):
        unread = copy.deepcopy(raw)
        if missing is None:
            unread["openvpn"] = None
        else:
            unread.pop("openvpn")
        assert opnsense_use.address_use(unread, build_snapshot(unread)) is None
    # No config.xml: the clients are stored, the pools are not known.
    no_config = copy.deepcopy(raw)
    no_config["vpn_pools"] = None
    found = opnsense_use.address_use(no_config, build_snapshot(no_config))
    assert found["scopes"] is None and [lease["scope_subnet"] for lease in found["leases"]] == [""]
    assert dict(found["panels"][0]["rows"])["VPN pools tracked"] == opnsense_use.POOLS_NOT_READ
    # An OpenVPN server with nobody connected and no config.xml still empties its leases.
    no_config["openvpn"] = [r for r in no_config["openvpn"] if not r.get("is_client")]
    assert opnsense_use.address_use(no_config, build_snapshot(no_config))["leases"] == []
    # A firewall with no OpenVPN server, pool or client gets no server; one it has is emptied.
    none = _no_openvpn(raw)
    found = opnsense_use.address_use(none, build_snapshot(none))
    assert found["new_server"] is False and found["leases"] == [] and found["scopes"] == []
    none["vpn_pools"] = None
    found = opnsense_use.address_use(none, build_snapshot(none))
    assert found["new_server"] is False and found["leases"] == [] and found["scopes"] is None
    assert opnsense_use.address_use(raw, build_snapshot(raw))["new_server"] is True


# ── Stored: two servers, each replaced by its own read only ──────────────────


async def _servers() -> dict[str, dict]:
    keys = (DHCP_KEY, OPENVPN_KEY)
    return {s["base_url"]: s for s in await db.list_dhcp_servers() if s["base_url"] in keys}


async def _forget() -> None:
    for server in (await _servers()).values():
        await db.delete_dhcp_server(int(server["id"]))


async def _addresses(key: str) -> set[str]:
    server = (await _servers())[key]
    return {lease["address"] for lease in await db.list_dhcp_leases(server_id=int(server["id"]))}


async def _collect(raw: dict) -> dict:
    """The two steps of ``after_collection`` that feed IPAM, in its order."""
    snapshot = build_snapshot(raw)
    await opnsense_collection.sync_clients(raw, snapshot)
    await opnsense_collection.feed_openvpn_clients(raw, snapshot, 901)
    return snapshot


@pytest.fixture
async def stored(monkeypatch):
    """Both servers filled by a collection that read everything."""

    async def no_host(_snapshot):
        return None

    monkeypatch.setattr(opnsense_collection, "matching_host", no_host)
    monkeypatch.setattr(state, "MONITORING_CONFIG", {**state.MONITORING_CONFIG, "collect_dhcp_pools": True})
    await _forget()
    raw = _raw()
    snapshot = await _collect(raw)
    yield raw, snapshot
    await _forget()


def _no_openvpn(raw: dict) -> dict:
    """The next collection: every OpenVPN server and pool was removed."""
    none = copy.deepcopy(raw)
    none["openvpn"], none["vpn_pools"] = [], [p for p in raw["vpn_pools"] if p["type"] != "OpenVPN"]
    return none


def _changed(raw: dict) -> dict:
    """The next collection: one DHCP lease gone, another OpenVPN client."""
    changed = copy.deepcopy(raw)
    changed["clients"]["leases"]["dnsmasq"] = []
    changed["openvpn"] = [_client(SECOND_USER, "bo", "3")]
    return changed


@pytest.mark.asyncio
async def test_both_read_each_server_holds_its_own_rows(stored):
    raw, snapshot = stored
    servers = await _servers()
    dhcp, openvpn = servers[DHCP_KEY], servers[OPENVPN_KEY]
    assert dhcp["name"] == "Edge firewall (OPNsense)" and openvpn["name"] == "Edge firewall (OPNsense OpenVPN)"
    assert dhcp["provider"] == openvpn["provider"] == "opnsense" and is_collection_fed(openvpn["provider"])
    assert len(await _addresses(DHCP_KEY)) == 6 and USER not in await _addresses(DHCP_KEY)
    assert await _addresses(OPENVPN_KEY) == {USER}
    scopes = {s["subnet"]: s for s in await db.list_dhcp_scopes(server_id=int(openvpn["id"]))}
    assert set(scopes) == {"192.0.2.224/28", "203.0.113.96/27"} and scopes["192.0.2.224/28"]["used_addresses"] == 1
    pools = await db.list_dhcp_pools(source_ref=f"dhcp_server:{openvpn['id']}")
    assert len(pools) == 2 and {p["source"] for p in pools} == {"opnsense"}
    section = _kv(_node(snapshot, FIREWALL), SECTION_ADDRESS_USE)
    assert section["IPAM DHCP server"] == ("1 addresses and 2 ranges in DHCP server 'Edge firewall (OPNsense OpenVPN)'")
    assert section["Connected users' tunnel addresses"] == "1"

    # The next collection replaces both, and makes no third server.
    await _collect(_changed(raw))
    assert len(await _addresses(DHCP_KEY)) == 5 and await _addresses(OPENVPN_KEY) == {SECOND_USER}
    assert len(await _servers()) == 2
    # The same collection again (a restart partway repeats it): the same rows.
    await _collect(_changed(raw))
    assert len(await _addresses(DHCP_KEY)) == 5 and await _addresses(OPENVPN_KEY) == {SECOND_USER}
    assert len(await _servers()) == 2


@pytest.mark.asyncio
async def test_dhcp_leases_not_read_the_openvpn_clients_are_still_replaced(stored):
    raw, _ = stored
    for unread in ("leases", "clients"):
        changed = _changed(raw)
        if unread == "leases":
            changed["clients"]["leases"] = None
        else:
            # The whole clients part is off or failed.
            changed["clients"] = None
        await _collect(changed)
        assert len(await _addresses(DHCP_KEY)) == 6, "the stored DHCP leases stay"
        assert await _addresses(OPENVPN_KEY) == {SECOND_USER}


@pytest.mark.asyncio
async def test_openvpn_status_not_read_the_dhcp_leases_are_still_replaced(stored):
    raw, _ = stored
    changed = _changed(raw)
    changed["openvpn"] = None
    snapshot = await _collect(changed)
    assert len(await _addresses(DHCP_KEY)) == 5
    assert await _addresses(OPENVPN_KEY) == {USER}, "the stored OpenVPN clients stay"
    server = (await _servers())[OPENVPN_KEY]
    assert len(await db.list_dhcp_scopes(server_id=int(server["id"]))) == 2
    assert not any(s["title"] == SECTION_ADDRESS_USE for s in _node(snapshot, FIREWALL)["sections"])


@pytest.mark.asyncio
async def test_neither_read_both_servers_keep_their_rows(stored):
    raw, _ = stored
    changed = _changed(raw)
    changed["openvpn"], changed["clients"]["leases"] = None, None
    await _collect(changed)
    assert len(await _addresses(DHCP_KEY)) == 6 and await _addresses(OPENVPN_KEY) == {USER}


@pytest.mark.asyncio
async def test_a_first_collection_with_one_read_failed_makes_only_the_other_server(stored):
    raw, _ = stored
    await _forget()
    no_leases = copy.deepcopy(raw)
    no_leases["clients"]["leases"] = None
    await _collect(no_leases)
    assert set(await _servers()) == {OPENVPN_KEY} and await _addresses(OPENVPN_KEY) == {USER}
    await _forget()
    no_openvpn = copy.deepcopy(raw)
    no_openvpn["openvpn"] = None
    await _collect(no_openvpn)
    assert set(await _servers()) == {DHCP_KEY} and len(await _addresses(DHCP_KEY)) == 6


@pytest.mark.asyncio
async def test_every_openvpn_server_and_pool_removed_the_stored_leases_are_emptied(stored):
    raw, _ = stored
    none = _no_openvpn(raw)
    for _ in range(2):  # a restart partway repeats the collection: the same rows
        snapshot = await _collect(none)
        server = (await _servers())[OPENVPN_KEY]
        assert await _addresses(OPENVPN_KEY) == set()
        assert await db.list_dhcp_scopes(server_id=int(server["id"])) == []
        assert await db.list_dhcp_pools(source_ref=f"dhcp_server:{server['id']}") == []
        assert len(await _addresses(DHCP_KEY)) == 6, "the DHCP leases are the other server's"
        section = _kv(_node(snapshot, FIREWALL), SECTION_ADDRESS_USE)
        assert section["IPAM DHCP server"].startswith("0 addresses and 0 ranges")
    detail = await db.get_ipam_subnet_detail("192.0.2.224/28")
    assert not [a for a in (detail or {}).get("allocations", []) if a["ip_address"] == USER]

    # Without config.xml the pools are not known: the clients go, the stored pools stay.
    await _collect(raw)
    none["vpn_pools"] = None
    await _collect(none)
    server = (await _servers())[OPENVPN_KEY]
    assert await _addresses(OPENVPN_KEY) == set()
    scopes = await db.list_dhcp_scopes(server_id=int(server["id"]))
    assert len(scopes) == 2 and {s["used_addresses"] for s in scopes} == {0}

    # The status not read: nothing changes.
    await _collect(raw)
    none["openvpn"] = None
    await _collect(none)
    assert await _addresses(OPENVPN_KEY) == {USER}

    # A disabled server keeps its rows.
    await db.update_dhcp_server(int(server["id"]), enabled=False)
    await _collect(_no_openvpn(raw))
    assert await _addresses(OPENVPN_KEY) == {USER}


@pytest.mark.asyncio
async def test_a_firewall_without_openvpn_gets_no_openvpn_server(stored):
    raw, _ = stored
    await _forget()
    for pools_read in (True, False):
        none = _no_openvpn(raw)
        if not pools_read:
            none["vpn_pools"] = None
        snapshot = await _collect(none)
        assert set(await _servers()) == {DHCP_KEY}
        assert not any(s["title"] == SECTION_ADDRESS_USE for s in _node(snapshot, FIREWALL)["sections"])


@pytest.mark.asyncio
async def test_without_config_xml_the_stored_pools_are_kept_and_counted_again(stored):
    raw, _ = stored
    changed = _changed(raw)
    changed["vpn_pools"] = None
    snapshot = await _collect(changed)
    server = (await _servers())[OPENVPN_KEY]
    scopes = {s["subnet"]: s for s in await db.list_dhcp_scopes(server_id=int(server["id"]))}
    assert set(scopes) == {"192.0.2.224/28", "203.0.113.96/27"}
    assert scopes["192.0.2.224/28"]["used_addresses"] == 0 and scopes["203.0.113.96/27"]["used_addresses"] == 1
    assert scopes["203.0.113.96/27"]["name"] == "VPN pool Legacy server"
    (lease,) = await db.list_dhcp_leases(server_id=int(server["id"]))
    assert lease["address"] == SECOND_USER and lease["scope_subnet"] == "203.0.113.96/27"
    section = _kv(_node(snapshot, FIREWALL), SECTION_ADDRESS_USE)
    assert section["VPN pools tracked"] == opnsense_use.POOLS_NOT_READ
    assert section["IPAM DHCP server"].startswith("1 addresses and 2 ranges")


@pytest.mark.asyncio
async def test_disabling_one_server_stops_only_its_rows(stored):
    raw, _ = stored
    server = (await _servers())[OPENVPN_KEY]
    await db.update_dhcp_server(int(server["id"]), enabled=False)
    snapshot = await _collect(_changed(raw))
    assert await _addresses(OPENVPN_KEY) == {USER} and len(await _addresses(DHCP_KEY)) == 5
    assert "disabled in IPAM" in _kv(_node(snapshot, FIREWALL), SECTION_ADDRESS_USE)["IPAM DHCP server"]


@pytest.mark.asyncio
async def test_a_failure_storing_the_dhcp_leases_does_not_stop_the_openvpn_feed(stored, monkeypatch):
    raw, _ = stored

    async def broken(_raw, _snapshot):
        raise RuntimeError("boom")

    monkeypatch.setattr(opnsense_collection, "sync_clients", broken)
    changed = _changed(raw)
    await opnsense_collection.after_collection(changed, build_snapshot(changed), 901)
    assert await _addresses(OPENVPN_KEY) == {SECOND_USER} and len(await _addresses(DHCP_KEY)) == 6


@pytest.mark.asyncio
async def test_ipam_counts_a_connected_client_as_seen(stored):
    detail = await db.get_ipam_subnet_detail("192.0.2.224/28")
    assert detail["summary"]["seen_address_count"] == 1 and detail["summary"]["in_use_address_count"] == 1
    (row,) = [a for a in detail["allocations"] if a["ip_address"] == USER]
    assert row["source_type"] == "seen" and row["seen_via"] == ["dhcp"]
    assert row["lease"] == {
        "provider": "opnsense",
        "server_name": "Edge firewall (OPNsense OpenVPN)",
        "source": "remote_user",
        "client_id": "ana",
    }


def test_the_feed_is_registered_for_the_firewall_provider():
    assert lease_feed.FEEDS["opnsense"] is lease_feed.OPNSENSE
