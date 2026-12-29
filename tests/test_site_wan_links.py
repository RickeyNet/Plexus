"""Regional ISP outages through the availability tracker: the ISP and area
kept for each site, the cause on the alerts of every source, and its cost."""

from __future__ import annotations

import asyncio
import json

import netcontrol.alert_outage_cause as outage_cause
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol import site_wan_links, wan_facts
from netcontrol.integrations.availability import extract_entity_states
from netcontrol.integrations.cato.normalize import build_snapshot as build_cato
from netcontrol.integrations.cato.sample import _iface, _site, _socket
from netcontrol.integrations.meraki.normalize import build_snapshot
from routes.db import monitoring as db_monitoring

from mcp_helpers import admin_client, user_client
from query_counter import statements_counted

FIBRE = "Example Fibre"
REGIONAL = "regional_isp_outage"
CITY = (10.0, 20.0)
FAR = (40.0, 60.0)
# The inventory host of each site's appliance.
HOSTS = {"alpha": 9501, "bravo": 9502, "charlie": 9503, "delta": 9504}
GROUPS = {"alpha": 951, "bravo": 952, "charlie": 953, "delta": 954}


def _at(minutes: int) -> str:
    return f"2026-01-01 {12 + minutes // 60:02d}:{minutes % 60:02d}:00"


def _meraki(sites: dict[str, str], *, isp: str = FIBRE) -> dict:
    """An organization with one appliance and WAN link a site, "up" or
    "dark" (Meraki then gives no uplinks), and a working site elsewhere on
    another ISP."""
    where = {name: (state, isp, CITY) for name, state in sites.items()}
    where["elsewhere"] = ("up", "Example Cable", FAR)
    devices, statuses, uplinks = [], [], []
    for name, (state, provider, (lat, lng)) in where.items():
        ids = {"serial": f"Q2-{name}", "networkId": f"N_{name}"}
        devices.append({**ids, "name": f"{name}-mx", "productType": "appliance", "lat": lat, "lng": lng})
        statuses.append({**ids, "status": "offline" if state == "dark" else "online"})
        if state == "up":
            link = {"interface": "wan1", "status": "active", "publicIp": "198.51.100.10", "provider": provider}
            uplinks.append({**ids, "uplinks": [link]})
    snapshot = build_snapshot(
        {
            "organization": {"id": "1", "name": "Example"},
            "networks": [{"id": f"N_{name}", "name": f"{name}-site"} for name in where],
            "devices": devices,
            "org": {"device_statuses": statuses, "uplink_statuses": uplinks},
        }
    )
    for node in snapshot["nodes"]:
        name = str(node["id"]).removeprefix("d:Q2-")
        if name in HOSTS:
            node["inventory"] = {"host_id": HOSTS[name]}
    return snapshot


def _cato(state: str) -> dict:
    """An account with the site "delta", and a working one elsewhere."""

    def site(ident: str, name: str, city: str, provider: str, up: bool) -> dict:
        pop = "Example PoP" if up else ""
        wan = _iface("1", "WAN 01", pop=pop, ip="203.0.113.10", provider=provider, role="wan_1", up=100, down=100)
        socket = _socket(ident, f"{name}-socket", f"S-{ident}", "X1500", connected=up, pop=pop, wans=[wan])
        status = "connected" if up else "disconnected"
        return _site(ident, f"{name}-site", status=status, pop=pop or None, city=city, devices=[socket])

    return build_cato(
        {
            "account": {"id": "1", "name": "Example"},
            "timestamp": "",
            "sites": [
                site("71", "delta", "Example City", f"{FIBRE}, Inc.", state == "up"),
                site("72", "faraway", "Other City", "Example Cable", True),
            ],
            "errors": [],
            "options": {"include_users": False},
        }
    )


async def _add_hosts() -> None:
    """The hosts, and "delta" (a Cato site, which has no position of its own)
    placed at a Geolocation site near the others."""
    db = await db_module.get_db()
    try:
        for n, (name, host_id) in enumerate(HOSTS.items()):
            await db.execute("INSERT INTO inventory_groups (id, name) VALUES (?, ?)", (GROUPS[name], f"{name} group"))
            await db.execute(
                "INSERT INTO hosts (id, group_id, hostname, ip_address) VALUES (?, ?, ?, ?)",
                (host_id, GROUPS[name], f"{name}-host", f"192.0.2.{n + 1}"),
            )
        await db.execute(
            "UPDATE hosts SET source_provider = 'cato', source_org_ref = 43, source_device_id = 'd:71' WHERE id = ?",
            (HOSTS["delta"],),
        )
        await db.execute("INSERT INTO geo_sites (id, name, lat, lng) VALUES (951, 'Place', 10.1, 20.1)")
        await db.execute("INSERT INTO geo_floors (id, site_id, name) VALUES (951, 951, 'Ground')")
        await db.execute("INSERT INTO geo_placements (floor_id, host_id) VALUES (951, ?)", (HOSTS["delta"],))
        await db.commit()
    finally:
        await db.close()


@pytest.mark.parametrize("column", ["site_id", "rack_id"])
async def test_a_site_or_rack_places_a_device_and_its_ups_without_a_pin(column):
    """An integration device and a UPS with only their Site (or rack) set."""
    await _add_hosts()
    device, ups = HOSTS["delta"], 9499
    db = await db_module.get_db()
    try:
        await db.execute("DELETE FROM geo_placements")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, device_type) "
            f"VALUES ({ups}, {GROUPS['delta']}, 'delta-ups', '192.0.2.99', 'apc_ups')"
        )
        await db.execute("INSERT INTO racks (id, site_id, name) VALUES (951, 951, 'R1')")
        await db.execute(f"UPDATE hosts SET {column} = 951 WHERE id IN ({device}, {ups})")
        await db.commit()
    finally:
        await db.close()

    positions = await db_module.list_host_positions([device, ups])
    assert set(positions) == {device, ups}
    assert positions[device] == positions[ups] == pytest.approx((10.1, 20.1))
    together = {(r["host_id"], r["other_id"]) for r in await db_module.list_hosts_placed_with([device])}
    assert together == {(device, device), (device, ups)}

    await _read(43, _cato("up"), 0, "cato")
    (link,) = [r for r in await db_module.list_site_wan_links("cato", 43) if r["device_id"] == "d:71"]
    assert (float(link["lat"]), float(link["lng"])) == pytest.approx((10.1, 20.1))


async def _read(org: int, snapshot: dict, minutes: int, provider: str = "meraki", **more) -> None:
    await tracking.record_snapshot_states(provider, org, snapshot, now=_at(minutes), **more)


async def _all_up() -> None:
    await _read(41, _meraki({"alpha": "up", "bravo": "up"}), 0)
    await _read(42, _meraki({"charlie": "up", "spared": "up"}), 0)
    await _read(43, _cato("up"), 0, "cato")


async def _stored(name: str) -> dict:
    alerts = await db_module.get_monitoring_alerts(host_id=HOSTS[name])
    (alert,) = [a for a in alerts if a["metric"] == "topology device"]
    return alert


async def _cause(name: str) -> dict:
    return json.loads((await _stored(name))["outage_cause"])


@pytest.fixture
def notices(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


async def test_open_alerts_of_every_source_are_updated_as_sites_join(notices):
    await _add_hosts()
    await _all_up()
    await _read(41, _meraki({"alpha": "dark", "bravo": "dark"}), 5)
    assert (await _cause("alpha"))["cause"] != REGIONAL  # two sites are too few

    await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 10)
    for name in ("alpha", "bravo", "charlie"):
        cause = await _cause(name)
        assert cause["cause"] == REGIONAL
        assert f"3 of 5 comparable sites lost {FIBRE}" in cause["evidence"][0]
    (notice,) = [n for n in notices if n["dedup_key"] == "topo:meraki:42:device:d:Q2-charlie"]
    assert notice["outage_cause"]["cause"] == REGIONAL
    sent = len([n for n in notices if "alpha" in n["dedup_key"]])

    await _read(43, _cato("dark"), 15, "cato")
    assert "4 of 5 comparable sites" in (await _cause("alpha"))["evidence"][0]
    cato = [n for n in notices if n["dedup_key"].startswith("topo:cato:43:")]
    assert any((n.get("outage_cause") or {}).get("cause") == REGIONAL for n in cato)
    # An update sends no notice, and a site that comes back takes nothing away.
    assert len([n for n in notices if "alpha" in n["dedup_key"]]) == sent
    await _read(42, _meraki({"charlie": "up", "spared": "up"}), 20)
    assert "4 of 5 comparable sites" in (await _cause("alpha"))["evidence"][0]


@pytest.mark.parametrize("had_cause", [True, False])
async def test_an_updated_alert_keeps_what_was_thought_first(notices, had_cause):
    """The change to a regional outage keeps the earlier cause, or that there
    was none; a later rise in the count leaves that as it is."""
    await _add_hosts()
    await _all_up()
    await _read(41, _meraki({"alpha": "dark", "bravo": "dark"}), 5)
    before = await _cause("alpha") if had_cause else None
    if before is None:
        await db_module.set_alert_causes({int((await _stored("alpha"))["id"]): None})
    else:
        assert before["cause"] != REGIONAL

    await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 10)
    changed = await _cause("alpha")
    assert changed["cause"] == REGIONAL
    assert changed["thought_at_the_time"] == before
    # An alert that said so from the start was never changed.
    assert "thought_at_the_time" not in await _cause("charlie")

    await _read(43, _cato("dark"), 15, "cato")
    grown = await _cause("alpha")
    assert "4 of 5 comparable sites" in grown["evidence"][0]
    assert grown["thought_at_the_time"] == before
    assert "thought_at_the_time" not in await _cause("charlie")


async def test_a_restart_before_the_update_is_made_up_for_by_the_next_read(notices, monkeypatch):
    await _add_hosts()
    await _all_up()
    await _read(41, _meraki({"alpha": "dark", "bravo": "dark"}), 5)

    async def _stopped(*_args, **_kwargs):
        return 0

    with monkeypatch.context() as patch:
        patch.setattr(site_wan_links, "refresh_alerts", _stopped)
        await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 10)
    assert (await _cause("alpha"))["cause"] != REGIONAL
    await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 15, status_read=True)
    assert (await _cause("alpha"))["cause"] == REGIONAL


async def test_nothing_regional_after_a_long_time_without_a_read(notices):
    """Plexus was off for hours: when each site went down is not known."""
    await _add_hosts()
    names = ("alpha", "bravo", "charlie")
    await _read(41, _meraki(dict.fromkeys(names, "up")), 0)
    await _read(41, _meraki(dict.fromkeys(names, "dark")), 300)
    assert (await _cause("alpha"))["cause"] != REGIONAL


async def test_sites_of_an_unknown_isp_get_the_cause_of_the_site_alone(notices):
    await _add_hosts()
    names = ("alpha", "bravo", "charlie")
    await _read(41, _meraki(dict.fromkeys(names, "up"), isp=""), 0)
    await _read(41, _meraki(dict.fromkeys(names, "dark"), isp=""), 5)
    assert (await _cause("alpha"))["cause"] == "unknown"


async def test_a_source_stored_before_links_were_kept_alerts_as_before(notices):
    await _add_hosts()
    names = ("alpha", "bravo", "charlie")
    await _read(41, _meraki(dict.fromkeys(names, "up")), 0)
    db = await db_module.get_db()
    try:
        await db.execute("DELETE FROM site_wan_links")
        await db.commit()
    finally:
        await db.close()
    await _read(41, _meraki(dict.fromkeys(names, "dark")), 5)
    assert (await _cause("alpha"))["cause"] == "unknown"


async def test_links_go_with_their_device_and_stay_while_it_is_offline():
    await _read(41, _meraki({"alpha": "up", "bravo": "up"}), 0)
    await _read(41, _meraki({"alpha": "dark"}), 5)
    links = {r["device_id"]: r["isp"] for r in await db_module.list_site_wan_links("meraki", 41)}
    assert links == {"d:Q2-alpha": FIBRE, "d:Q2-elsewhere": "Example Cable"}


def _two_links(total: int, *, failed=(), reconnecting=(), offline=(), one_link=(), vendor_named=()) -> dict:
    """An organization whose sites have wan1 on one ISP and, except those in
    ``one_link``, wan2 on another. The wan1 of ``failed`` sites is down with
    no public address, that of ``reconnecting`` sites is connecting without
    one, and ``offline`` sites report no uplinks, as Meraki
    does. The device of site n is the inventory host 9600 + n."""
    devices, statuses, uplinks = [], [], []
    for n in range(total):
        ids = {"serial": f"Q2-s{n}", "networkId": f"N_{n}"}
        devices.append({**ids, "name": f"mx-{n}", "productType": "appliance", "lat": CITY[0], "lng": CITY[1]})
        statuses.append({**ids, "status": "offline" if n in offline else "online"})
        if n in offline:
            continue
        links = [{"interface": "wan1", "status": "active", "publicIp": f"198.51.100.{n + 1}"}]
        if n in failed:
            links = [{"interface": "wan1", "status": "failed"}]
        if n in reconnecting:
            links = [{"interface": "wan1", "status": "connecting"}]
        if n in vendor_named:
            links[0]["provider"] = FIBRE
        if n not in one_link:
            links.append({"interface": "wan2", "status": "active", "publicIp": f"203.0.113.{n + 1}"})
        uplinks.append({**ids, "uplinks": links})
    snapshot = build_snapshot(
        {
            "organization": {"id": "1", "name": "Example"},
            "networks": [{"id": f"N_{n}", "name": f"site-{n}"} for n in range(total)],
            "devices": devices,
            "org": {"device_statuses": statuses, "uplink_statuses": uplinks},
        }
    )
    for node in snapshot["nodes"]:
        if str(node["id"]).startswith("d:Q2-s"):
            node["inventory"] = {"host_id": 9600 + int(node["id"].removeprefix("d:Q2-s"))}
    return snapshot


@pytest.fixture
def networks(monkeypatch):
    """An ASN database in which wan1 and wan2 are on two networks, and which,
    like a real one, knows no private address."""

    async def lookup(ips):
        carrier = {"asn": 64500, "asn_organization": "Example Carrier"}
        cable = {"asn": 64501, "asn_organization": "Example Cable"}
        known = {"198.51.100": carrier, "203.0.113": cable}
        return {ip: known[net] for ip in ips if (net := ip.rsplit(".", 1)[0]) in known}

    monkeypatch.setattr(wan_facts, "lookup_flow_asns", lookup)


@pytest.fixture
def circuits(monkeypatch):
    """A circuit record of one provider on the wan1 of every site."""

    async def listed(**_kwargs):
        ends = [{"host_id": 9600 + n, "interface_name": "WAN 1"} for n in range(30)]
        return [{"provider_name": FIBRE, "terminations": ends}]

    monkeypatch.setattr(db_module, "list_circuits", listed)


def _regional(notices: list[dict]) -> list[list[str]]:
    """The evidence of each notice that names a regional outage."""
    causes = [n.get("outage_cause") or {} for n in notices]
    return [cause["evidence"] for cause in causes if cause.get("cause") == REGIONAL]


@pytest.mark.parametrize(
    "drop",
    [{"failed": (0, 1, 2)}, {"failed": (0, 1), "offline": (2,)}],
    ids=["links failed", "one site offline"],
)
async def test_failed_links_named_by_a_circuit_are_counted_with_all_of_their_isp(notices, networks, circuits, drop):
    await _read(41, _two_links(10, one_link=(2,)), 0)
    await _read(41, _two_links(10, one_link=(2,), **drop), 5)
    found = _regional(notices)
    assert len(found) == 3
    for evidence in found:
        assert f"3 of 10 comparable sites lost {FIBRE}" in evidence[0]
        assert "other ISPs" not in " ".join(evidence)


async def test_failed_links_named_by_a_circuit_at_few_of_many_sites_are_no_outage(notices, networks, circuits):
    await _read(41, _two_links(30), 0)
    await _read(41, _two_links(30, failed=(0, 1, 2)), 5)
    assert len([n for n in notices if n["metric"] == "topology uplink"]) == 3
    assert _regional(notices) == []


async def test_failed_links_named_by_the_vendor_are_counted_with_links_known_by_number(notices, networks):
    named = (0, 1, 2)
    await _read(41, _two_links(10, vendor_named=named), 0)
    await _read(41, _two_links(10, vendor_named=named, failed=named), 5)
    found = _regional(notices)
    assert len(found) == 3
    assert all(f"3 of 10 comparable sites lost {FIBRE}" in evidence[0] for evidence in found)


async def test_a_failed_link_keeps_its_network_number_over_later_collections(networks, circuits):
    await _read(41, _two_links(3), 0)
    for minutes in (5, 10):
        await _read(41, _two_links(3, failed=(0,)), minutes)
    links = await db_module.list_site_wan_links("meraki", 41)
    assert {(r["isp"], r["asn"]) for r in links if r["name"] == "wan1"} == {(FIBRE, 64500)}

@pytest.mark.parametrize("private", [None, "10.0.0.5"], ids=["no address", "private address only"])
async def test_a_reconnecting_link_keeps_its_network_number_until_it_fails(networks, private):
    reconnecting = _two_links(3, reconnecting=(0,))
    if private:
        (node,) = [n for n in reconnecting["nodes"] if n["id"] == "w:Q2-s0:wan1"]
        node["ip"] = private
    collections = (_two_links(3), reconnecting, _two_links(3, failed=(0,)))
    for minutes, snapshot in zip((0, 5, 10), collections, strict=True):
        await _read(41, snapshot, minutes)
        links = await db_module.list_site_wan_links("meraki", 41)
        (link,) = [r for r in links if r["device_id"] == "d:Q2-s0" and r["name"] == "wan1"]
        assert (link["isp"], link["asn"]) == ("Example Carrier", 64500), minutes


def test_a_user_limited_to_some_devices_is_told_counts_and_no_names(monkeypatch, request):
    admin = admin_client(monkeypatch, request)

    async def _outage() -> dict[str, int]:
        await _add_hosts()
        await _all_up()
        await _read(41, _meraki({"alpha": "dark", "bravo": "dark"}), 5)
        await _read(42, _meraki({"charlie": "dark", "spared": "up"}), 10)
        return {name: int((await _stored(name))["id"]) for name in ("alpha", "charlie")}

    ids = asyncio.run(_outage())
    reader = user_client(admin, "alpha-reader", features=["monitoring"], read_groups=[GROUPS["alpha"]])
    shown = reader.get(f"/api/monitoring/alerts/{ids['alpha']}")
    assert shown.status_code == 200
    assert "3 of 5 comparable sites" in shown.text
    for hidden in ("bravo-", "charlie-", "spared-", "delta-"):
        assert hidden not in shown.text
    assert reader.get(f"/api/monitoring/alerts/{ids['charlie']}").status_code == 404


def _large(down: bool) -> dict:
    """5,000 sites in 100 cities, half of them on an ISP whose links are
    ``down`` everywhere."""
    snapshot: dict = {"nodes": [], "sites": [], "edges": [], "org": {"name": "Example"}}
    for n in range(5000):
        city, fibre = n // 50, n % 2 == 0
        rows = [["Provider", FIBRE if fibre else "Example Cable"]]
        snapshot["sites"].append(
            {"id": f"N_{n}", "name": f"site-{n}", "lat": -40 + city // 10 * 5, "lng": city % 10 * 10 + 1}
        )
        snapshot["nodes"] += [
            {"id": f"d:{n}", "kind": "appliance", "label": f"mx-{n}", "site": f"N_{n}", "status": "online"},
            {
                "id": f"w:{n}",
                "kind": "wan",
                "label": "wan1",
                "site": f"N_{n}",
                "sections": [{"title": "WAN uplink", "kind": "kv", "rows": rows}],
            },
        ]
        status = "failed" if down and fibre else "active"
        snapshot["edges"].append(
            {"id": f"e{n}", "a": f"w:{n}", "b": f"d:{n}", "kind": "uplink", "b_port": "wan1", "status": status}
        )
    return snapshot


async def test_five_thousand_sites_take_no_query_per_site(monkeypatch):
    before, after = (
        (snapshot, [e.as_dict() for e in extract_entity_states("meraki", 41, snapshot)])
        for snapshot in (_large(False), _large(True))
    )
    await db_module.apply_topology_entity_states("meraki", 41, before[1], now=_at(0))
    await site_wan_links.record("meraki", 41, *before)
    applied = await db_module.apply_topology_entity_states("meraki", 41, after[1], now=_at(5))
    down = applied["alerts"]
    assert len(down) == 2500
    db = await db_module.get_db()
    try:
        await db.executemany(
            """INSERT INTO monitoring_alerts (alert_type, metric, message, dedup_key, subject_kind, subject_ref)
               VALUES ('topology_availability', 'topology uplink', 'down', ?, 'entity', ?)""",
            [(tracking.dedup_key(t), t["entity_id"]) for t in down],
        )
        await db.commit()
    finally:
        await db.close()

    with statements_counted(monkeypatch, executemany=True) as statements:
        await site_wan_links.note_read("meraki", 41, _at(5))
        await site_wan_links.record("meraki", 41, *after)
        regional = await site_wan_links.outages("meraki", 41, down, now=_at(5))
        causes = await outage_cause.causes(down, after[0], now=_at(5), regional=regional)
        updated = await site_wan_links.refresh_alerts("meraki", 41, now=_at(5))
    assert updated == 2500
    assert len(statements) <= 25
    assert len(regional) == 2500
    assert {(o.affected, o.comparable) for o in regional.values()} == {(25, 25)}
    assert {cause["cause"] for cause in causes.values()} == {REGIONAL} and len(causes) == 2500


async def test_a_cato_site_and_meraki_sites_on_one_isp_are_counted_together(notices):
    """Two Meraki sites are too few: the Cato site is what makes them three."""
    await _add_hosts()
    await _all_up()
    await _read(41, _meraki({"alpha": "dark", "bravo": "dark"}), 5)
    assert (await _cause("alpha"))["cause"] != REGIONAL
    await _read(43, _cato("dark"), 10, "cato")
    cause = await _cause("alpha")
    assert cause["cause"] == REGIONAL
    assert f"3 of 5 comparable sites lost {FIBRE}" in cause["evidence"][0]
    cato = [n.get("outage_cause") or {} for n in notices if n["dedup_key"].startswith("topo:cato:43:")]
    assert any(c.get("cause") == REGIONAL for c in cato)
