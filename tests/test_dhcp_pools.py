"""DHCP pool utilization monitoring (netcontrol/dhcp_pools.py).

* Sources  - the Cisco IOS / IOS XE ``show ip dhcp pool`` parser, the Meraki
             appliance DHCP subnets (collector selection and the sample
             organization's snapshot), the OPNsense config.xml ranges and
             their lease counts, IPAM DHCP server scopes.
* Levels   - thresholds, the free-address floor, small pools, hysteresis.
* Storage  - the pool table, samples, removal, retention.
* Alerts   - the poll's built-in checks and clears, the API sources' raise
             and resolve through deliver_alert, suppressions and mutes.
* API      - listing, history and object scope.
"""

from __future__ import annotations

import functools
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import dhcp_pools as dp
from netcontrol.integrations.dhcp_pools import covering_network, parse_ios_dhcp_pools, pool_record, range_size
from netcontrol.integrations.meraki import dhcp_subnets
from netcontrol.integrations.meraki.normalize import _device_kind, build_snapshot
from netcontrol.integrations.meraki.sample import build_sample_raw
from netcontrol.integrations.opnsense.dhcp_ranges import dhcp_ranges_from_config, range_scopes, ranges_of_scopes
from netcontrol.routes import monitoring, notification_channels

from mcp_helpers import admin_client, user_client

BASE = "/api/monitoring/dhcp-pools"

# ``show ip dhcp pool`` of IOS XE (the layout of Cisco's document 226237),
# invented pools: one nearly full, one with a secondary subnet, one manual
# binding host pool (no addresses).
IOS_OUTPUT = """
Pool DATA :
 Utilization mark (high/low)    : 100 / 0
 Subnet size (first/next)       : 0 / 0
 Total addresses                : 254
 Leased addresses               : 230
 Excluded addresses             : 10
 Pending event                  : none
 1 subnet is currently in the pool :
 Current index        IP address range                    Leased/Excluded/Total
 192.0.2.241          192.0.2.1        - 192.0.2.254       230   / 10    / 254

Pool VOICE :
 Utilization mark (high/low)    : 100 / 0
 Subnet size (first/next)       : 0 / 0
 Total addresses                : 508
 Leased addresses               : 20
 Excluded addresses             : 4
 Pending event                  : none
 2 subnets are currently in the pool :
 Current index        IP address range                    Leased/Excluded/Total
 198.51.100.21        198.51.100.1     - 198.51.100.254    18    / 2     / 254
 203.0.113.3          203.0.113.1      - 203.0.113.254     2     / 2     / 254

Pool PRINTER-1 :
 Utilization mark (high/low)    : 100 / 0
 Subnet size (first/next)       : 0 / 0
 Total addresses                : 0
 Leased addresses               : 0
 Pending event                  : none
 0 subnet is currently in the pool :
"""

# An older IOS release: no "Excluded addresses" line.
IOS_OUTPUT_OLD = """Pool GUEST :
 Utilization mark (high/low)    : 100 / 0
 Subnet size (first/next)       : 0 / 0
 Total addresses                : 62
 Leased addresses               : 7
 Pending event                  : none
 1 subnet is currently in the pool :
 Current index        IP address range                    Leased addresses
 192.0.2.72           192.0.2.65       - 192.0.2.126       7
"""

OPNSENSE_CONFIG = """<?xml version="1.0"?>
<opnsense>
  <interfaces>
    <lan><descr>LAN</descr><ipaddr>192.0.2.1</ipaddr><subnet>24</subnet></lan>
    <opt1><descr>GUEST</descr><ipaddr>198.51.100.1</ipaddr><subnet>24</subnet></opt1>
    <opt2><descr>LAB</descr><ipaddr>203.0.113.1</ipaddr><subnet>24</subnet></opt2>
  </interfaces>
  <dhcpd>
    <lan><enable>1</enable><range><from>192.0.2.100</from><to>192.0.2.109</to></range></lan>
    <opt2><range><from>203.0.113.100</from><to>203.0.113.199</to></range></opt2>
  </dhcpd>
  <OPNsense>
    <Kea>
      <dhcp4>
        <general><enabled>1</enabled></general>
        <subnets>
          <subnet4 uuid="0b6a3f52-0000-4000-8000-000000000001">
            <subnet>198.51.100.0/24</subnet>
            <description>GUEST</description>
            <pools>198.51.100.50-198.51.100.59
198.51.100.200 - 198.51.100.209</pools>
          </subnet4>
        </subnets>
      </dhcp4>
    </Kea>
  </OPNsense>
  <dnsmasq>
    <enable>1</enable>
    <dhcp_ranges uuid="0b6a3f52-0000-4000-8000-000000000002">
      <interface>opt2</interface><start_addr>203.0.113.10</start_addr><end_addr>203.0.113.13</end_addr>
    </dhcp_ranges>
    <dhcp_ranges uuid="0b6a3f52-0000-4000-8000-000000000003">
      <interface>opt2</interface><start_addr>2001:db8::10</start_addr><end_addr>2001:db8::ff</end_addr>
    </dhcp_ranges>
  </dnsmasq>
</opnsense>
"""

T = dp.Thresholds(warning_pct=80, critical_pct=95, min_free=5, min_size=8, hysteresis_pct=5)


@pytest.fixture(autouse=True)
def _recorders(monkeypatch):
    """Monitoring alert notifications and channel deliveries, recorded."""
    sent: dict[str, list[dict]] = {"alerts": [], "channels": []}

    async def _hook(alert: dict) -> None:
        sent["alerts"].append(alert)

    async def _channels(event: dict) -> None:
        sent["channels"].append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(notification_channels, "on_alert_created", _channels)
    for key in (
        "collect_dhcp_pools",
        "dhcp_pool_warning_pct",
        "dhcp_pool_critical_pct",
        "dhcp_pool_min_free",
        "dhcp_pool_min_size",
        "dhcp_pool_hysteresis_pct",
    ):
        monkeypatch.setitem(state.MONITORING_CONFIG, key, state.MONITORING_DEFAULTS[key])
    return sent


# ── Sources ─────────────────────────────────────────────────────────────────


def test_ios_parser_reads_size_use_and_subnet():
    pools = parse_ios_dhcp_pools(IOS_OUTPUT)
    assert [p["pool_name"] for p in pools] == ["DATA", "VOICE"]  # PRINTER-1 has no address
    data, voice = pools
    # Size: total less excluded (an excluded address is never leased).
    assert (data["size"], data["used"], data["free"], data["utilization_pct"]) == (244, 230, 14, 94.3)
    assert data["subnet"] == "192.0.2.0/24" and data["address_range"] == "192.0.2.1 - 192.0.2.254"
    assert (voice["size"], voice["used"]) == (504, 20)
    assert voice["address_range"] == "198.51.100.1 - 198.51.100.254, 203.0.113.1 - 203.0.113.254"


def test_ios_parser_older_release_and_refusals():
    (guest,) = parse_ios_dhcp_pools(IOS_OUTPUT_OLD)
    assert (guest["size"], guest["used"], guest["subnet"]) == (62, 7, "192.0.2.64/26")
    assert parse_ios_dhcp_pools("% Invalid input detected at '^' marker.") is None
    assert parse_ios_dhcp_pools("") == []  # no DHCP server: read, no pool


def test_ios_platforms():
    assert dp.ios_reads_pools("cisco_ios") and dp.ios_reads_pools("cisco_xe") and dp.ios_reads_pools(None)
    assert not dp.ios_reads_pools("cisco_nxos") and not dp.ios_reads_pools("cisco_asa")


def test_pool_record_helpers():
    assert covering_network("192.0.2.100", "192.0.2.109") == "192.0.2.96/28"
    assert covering_network("192.0.2.1", "2001:db8::1") == ""
    assert range_size("192.0.2.100", "192.0.2.109") == 10 and range_size("192.0.2.9", "192.0.2.1") == 0
    assert pool_record(name="x", size=0, used=0) is None
    assert pool_record(name="v6", size=1 << 64, used=1) is None
    assert pool_record(name="x", size=10, used=12)["used"] == 10


def test_meraki_selects_one_appliance_per_network_the_warm_spare_primary():
    devices = [
        {"serial": "Q2AA-0001", "networkId": "N_1", "model": "MX68", "productType": "appliance"},
        {"serial": "Q2AA-0002", "networkId": "N_1", "model": "MX68", "productType": "appliance"},
        {"serial": "Q2BB-0001", "networkId": "N_2", "model": "MX67", "productType": "appliance"},
        {"serial": "Q2CC-0001", "networkId": "N_2", "model": "MS120-8", "productType": "switch"},
    ]
    raw = {"networks_detail": {"N_1": {"warm_spare": {"enabled": True, "primarySerial": "Q2AA-0002"}}}}
    assert dhcp_subnets.appliance_serials(raw, devices, _device_kind) == ["Q2AA-0002", "Q2BB-0001"]


def test_meraki_sample_snapshot_carries_the_appliance_subnets():
    raw = build_sample_raw(3)
    snapshot = build_snapshot(raw)
    by_serial = {a["serial"]: a for a in snapshot["dhcp_pools"]}
    # One appliance per network of the sample (the hub and its branches).
    assert len(by_serial) == len(raw["networks"])
    full = next(a for a in snapshot["dhcp_pools"] if any(p["utilization_pct"] > 95 for p in a["pools"]))
    data = next(p for p in full["pools"] if p["vlan"] == "10")
    assert (data["size"], data["used"], data["free"]) == (253, 248, 5)
    assert full["node_id"] == f"d:{full['serial']}"
    # Nothing read: no key (the stored pools are kept).
    for detail in raw["devices_detail"].values():
        detail.pop("dhcp_subnets", None)
    assert "dhcp_pools" not in build_snapshot(raw)


def test_opnsense_ranges_from_config():
    ranges = dhcp_ranges_from_config(OPNSENSE_CONFIG)
    assert [(r["backend"], r["name"], r["subnet"], r["start"], r["end"]) for r in ranges] == [
        ("isc", "LAN", "192.0.2.0/24", "192.0.2.100", "192.0.2.109"),  # opt2's ISC is not enabled
        ("kea", "GUEST", "198.51.100.0/24", "198.51.100.50", "198.51.100.59"),
        ("kea", "GUEST", "198.51.100.0/24", "198.51.100.200", "198.51.100.209"),
        ("dnsmasq", "LAB", "203.0.113.0/24", "203.0.113.10", "203.0.113.13"),  # the IPv6 range skipped
    ]
    assert dhcp_ranges_from_config("not xml") is None


def test_opnsense_range_scopes_count_the_leases_in_use():
    ranges = dhcp_ranges_from_config(OPNSENSE_CONFIG)
    leases = [{"address": f"192.0.2.{n}", "state": "active"} for n in range(100, 109)]
    leases += [
        {"address": "192.0.2.109", "state": "expired"},
        {"address": "192.0.2.5", "state": "static"},  # outside the range
        {"address": "198.51.100.51", "state": "active"},
        {"address": "203.0.113.10", "state": "active"},
    ]
    scopes = range_scopes(ranges, leases)
    assert [(s["name"], s["total_addresses"], s["used_addresses"]) for s in scopes] == [
        ("LAN", 10, 9),
        ("GUEST", 10, 1),
        ("GUEST", 10, 0),
        ("LAB", 4, 1),
    ]
    # A collection without config.xml uses the ranges stored before.
    stored = [{**s, "metadata": None, "metadata_json": '{"backend": "isc", "interface": "LAN"}'} for s in scopes[:1]]
    assert [(r["start"], r["end"], r["backend"]) for r in ranges_of_scopes(stored)] == [
        ("192.0.2.100", "192.0.2.109", "isc")
    ]


def test_scope_pools_of_an_ipam_server():
    pools = dp.scope_pools(
        [
            {"subnet": "192.0.2.0/24", "name": "Branch", "range_start": "192.0.2.10", "range_end": "192.0.2.209"},
            {
                "subnet": "198.51.100.0/24",
                "name": "",
                "external_id": "7",
                "total_addresses": 100,
                "used_addresses": 96,
                "metadata_json": '{"vlan": 30}',
            },
        ]
    )
    # The first has no counts (size 0): left out.
    assert [(p["pool_name"], p["key"], p["vlan"], p["utilization_pct"]) for p in pools] == [
        ("198.51.100.0/24", "198.51.100.0/24:7", "30", 96.0)
    ]


# ── Levels ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("size", "used", "level"),
    [
        (100, 79, "ok"),
        (100, 80, "warning"),
        (100, 94, "warning"),
        (100, 95, "critical"),
        (1000, 996, "critical"),  # 99.6 %
        (1000, 820, "warning"),
        (200, 196, "critical"),  # 98 %
        (50, 46, "critical"),  # 92 %, only 4 free: under the floor of 5
    ],
)
def test_levels(size, used, level):
    assert dp.level_of(size, used, T) == level


def test_small_pools_alert_only_when_full():
    # A /30 pool (2 addresses): never on its percentage or the free floor.
    assert dp.level_of(2, 1, T) == "ok"
    assert dp.level_of(6, 5, T) == "ok"
    assert dp.level_of(2, 2, T) == "warning"
    assert dp.level_of(8, 7, T) == "critical"  # at the size floor: judged like any other


def test_the_free_floor_can_be_switched_off():
    loose = dp.Thresholds(warning_pct=80, critical_pct=95, min_free=0, min_size=8, hysteresis_pct=5)
    assert dp.level_of(50, 46, loose) == "warning"


def test_hysteresis_keeps_a_pool_at_the_edge_from_flapping():
    level = None
    seen = []
    for used in (80, 79, 80, 78, 76, 75, 74):
        level = dp.next_level(100, used, level, T)
        seen.append(level)
    # Entered at 80 %, held down to 75 % (the threshold less 5 points), left below it.
    assert seen == ["warning", "warning", "warning", "warning", "warning", "warning", "ok"]
    assert dp.next_level(100, 95, "warning", T) == "critical"  # a worse level at once
    assert dp.next_level(100, 92, "critical", T) == "critical"
    assert dp.next_level(100, 89, "critical", T) == "warning"
    assert dp.next_level(100, 50, "critical", T) == "ok"


def test_turning_the_read_off_clears_the_hosts_pool_alerts(monkeypatch):
    open_keys = ["dhcp_pool:host:7:DATA:critical", "dhcp_pool:host:70:VOICE:warning", "cpu:7"]
    # A poll that did not read the pools clears nothing while the read is on.
    monkeypatch.setitem(state.MONITORING_CONFIG, "collect_dhcp_pools", True)
    assert dp.cleared_keys(7, {}, open_keys) == []
    monkeypatch.setitem(state.MONITORING_CONFIG, "collect_dhcp_pools", False)
    assert dp.cleared_keys(7, {}, open_keys) == ["dhcp_pool:host:7:DATA:critical"]


def test_settings_are_sanitized():
    cfg = state._sanitize_monitoring_config(
        {"dhcp_pool_warning_pct": 99, "dhcp_pool_critical_pct": 90, "dhcp_pool_hysteresis_pct": 70}
    )
    assert cfg["dhcp_pool_critical_pct"] == 90 and cfg["dhcp_pool_warning_pct"] == 90
    assert cfg["dhcp_pool_hysteresis_pct"] == 20 and cfg["collect_dhcp_pools"] is True


# ── Storage and alerts ──────────────────────────────────────────────────────


async def _host(name: str = "branch-rtr-1", ip: str = "192.0.2.250") -> dict:
    await db.init_db()
    group = await db.create_group(f"{name}-group")
    return await db.get_host(await db.add_host(group, name, ip))


def _poll(host: dict, text: str | None) -> dict:
    res = {"host_id": host["id"], "poll_status": "ok"}
    if text is not None:
        res[dp.POOLS_KEY] = parse_ios_dhcp_pools(text)
    return res


async def _open_keys(host_id: int) -> list[str]:
    return sorted(await db.list_open_monitoring_alert_keys(host_id, include_held=True))


async def test_poll_stores_pools_and_raises_built_in_checks():
    host = await _host()
    res = _poll(host, IOS_OUTPUT)
    await dp.record_poll(host, res)
    stored = await db.list_dhcp_pools(host_id=host["id"])
    assert [(p["pool_name"], p["level"], p["source"]) for p in stored] == [
        ("DATA", "warning", "cisco_ios"),
        ("VOICE", "ok", "cisco_ios"),
    ]
    data = stored[0]
    assert data["device_name"] == "branch-rtr-1" and data["subnet"] == "192.0.2.0/24"
    checks = dp.alert_checks(host["id"], res)
    assert [(c["severity"], c["dedup_key"]) for c in checks] == [
        ("warning", f"dhcp_pool:host:{host['id']}:DATA:warning")
    ]
    assert "94.3% used" in checks[0]["message"] and "14 free" in checks[0]["message"]
    assert dp.metric_value(res, dp.MAX_UTILIZATION_METRIC) == 94.3
    assert dp.metric_value({"host_id": host["id"]}, dp.MAX_UTILIZATION_METRIC) is None
    samples = await db.list_dhcp_pool_samples(data["id"], datetime.now(UTC) - timedelta(hours=1))
    assert [(s["size"], s["used"]) for s in samples] == [(244, 230)]


async def test_the_evaluation_raises_clears_and_honours_suppressions():
    host = await _host("branch-rtr-2", "192.0.2.251")
    base = {
        "cpu_percent": None,
        "memory_percent": None,
        "if_down_count": 0,
        "if_details": [],
        "vpn_tunnels_down": 0,
        "route_count": 0,
    }

    async def evaluate(text: str | None, suppressions=None) -> dict:
        res = {**_poll(host, text), **base}
        await dp.record_poll(host, res)
        await monitoring._evaluate_alerts_for_poll(res, None, host["group_id"], [], "branch-rtr-2", suppressions)
        return res

    await evaluate(IOS_OUTPUT.replace("Leased addresses               : 230", "Leased addresses               : 240"))
    key = f"dhcp_pool:host:{host['id']}:DATA"
    assert f"{key}:critical" in await _open_keys(host["id"])
    # A poll that did not read the pools clears nothing.
    await evaluate(None)
    assert f"{key}:critical" in await _open_keys(host["id"])
    # Down to 94.3 %: held at critical by the hysteresis (critical clears below 90 %).
    await evaluate(IOS_OUTPUT)
    assert f"{key}:critical" in await _open_keys(host["id"])
    await evaluate(IOS_OUTPUT.replace(": 230", ": 200").replace("230   /", "200   /"))
    keys = await _open_keys(host["id"])
    assert f"{key}:warning" in keys and f"{key}:critical" not in keys
    # The pool is gone from the device: its alert clears, its row goes.
    await evaluate(IOS_OUTPUT_OLD)
    assert not [k for k in await _open_keys(host["id"]) if k.startswith(key)]
    assert [p["pool_name"] for p in await db.list_dhcp_pools(host_id=host["id"])] == ["GUEST"]
    # A suppression of the metric holds a new alert back.
    suppression = {"host_id": host["id"], "group_id": None, "metric": dp.METRIC}
    full = "Pool X :\n Total addresses : 100\n Leased addresses : 99\n"
    await evaluate(full, suppressions=[suppression])
    assert not [k for k in await _open_keys(host["id"]) if ":X:" in k]


async def test_api_pools_alert_once_per_level_and_resolve(_recorders):
    await db.init_db()
    ref = "meraki:1:Q2ZZ-0001"

    async def apply(used: int, **kw):
        pools = [pool_record(name="192.0.2.0/24", size=200, used=used, subnet="192.0.2.0/24", vlan=10)]
        return await dp.record_api_pools("meraki", ref, pools, device_name="branch-mx", **kw)

    assert (await apply(150))["raised"] == 0
    assert (await apply(170))["raised"] == 1  # 85 %: warning
    assert (await apply(172))["raised"] == 0  # still warning: no repeat
    counts = await apply(196)  # 98 %: critical
    assert counts["raised"] == 1 and counts["resolved"] == 1
    sent = _recorders["channels"]
    assert [(e["severity"], e["dedup_key"]) for e in sent] == [
        ("warning", f"dhcp_pool:{ref}:192.0.2.0/24:warning"),
        ("critical", f"dhcp_pool:{ref}:192.0.2.0/24:critical"),
    ]
    assert sent[0]["host_id"] is None and "VLAN 10 on branch-mx" in sent[0]["message"]
    assert (await apply(20))["resolved"] == 1
    # A muted device stores its level and raises nothing.
    assert (await apply(199, muted=True))["raised"] == 0
    assert (await db.list_dhcp_pools(source_ref=ref))[0]["level"] == "critical"


async def test_api_pools_on_an_inventory_host_open_monitoring_alerts():
    host = await _host("branch-mx-1", "192.0.2.252")
    pools = [pool_record(name="LAN", size=50, used=49)]
    counts = await dp.record_api_pools("opnsense", "dhcp_server:999", pools, host_id=host["id"], device_name="fw")
    assert counts["raised"] == 1
    assert await _open_keys(host["id"]) == ["dhcp_pool:dhcp_server:999:LAN:critical"]
    counts = await dp.record_api_pools("opnsense", "dhcp_server:999", [], host_id=host["id"])
    assert counts["resolved"] == 1 and await _open_keys(host["id"]) == []


async def test_snapshot_pools_and_server_scopes():
    await db.init_db()
    raw = build_sample_raw(3)
    snapshot = build_snapshot(raw)
    totals = await dp.record_snapshot_pools("meraki", 7, snapshot)
    # Three DHCP VLANs per appliance; branch 2's data VLAN is 98 % used.
    assert totals["stored"] == 3 * len(raw["networks"]) and totals["raised"] == 1
    assert await dp.record_snapshot_pools("cato", 7, snapshot) == {"stored": 0, "raised": 0, "resolved": 0}
    server = await db.create_dhcp_server(provider="kea", name="dhcp-core", base_url="https://dhcp.example.com")
    await db.replace_dhcp_server_snapshot(
        int(server["id"]),
        scopes=[{"subnet": "203.0.113.0/24", "name": "Lab", "total_addresses": 100, "used_addresses": 81}],
        leases=[],
    )
    totals = await dp.record_server_scopes(int(server["id"]))
    assert totals == {"stored": 1, "raised": 1, "resolved": 0}
    (pool,) = await db.list_dhcp_pools(source_ref=f"dhcp_server:{server['id']}")
    assert (pool["source"], pool["dhcp_server_id"], pool["device_name"]) == ("kea", server["id"], "dhcp-core")
    # The server goes: its pools go with it.
    await db.delete_dhcp_server(int(server["id"]))
    assert await db.list_dhcp_pools(source_ref=f"dhcp_server:{server['id']}") == []


async def test_old_samples_are_purged():
    host = await _host("branch-rtr-3", "192.0.2.253")
    await dp.apply_pools(
        "cisco_ios", f"host:{host['id']}", [pool_record(name="A", size=10, used=1)], host_id=host["id"]
    )
    (pool,) = await db.list_dhcp_pools(host_id=host["id"])
    conn = await db.get_db()
    try:
        await conn.execute(
            "INSERT INTO dhcp_pool_samples (pool_id, sampled_at, size, used) VALUES (?, ?, ?, ?)",
            (pool["id"], datetime.now(UTC) - timedelta(days=40), 10, 0),
        )
        await conn.commit()
    finally:
        await conn.close()
    assert await db.purge_dhcp_pool_samples(30) == 1
    assert len(await db.list_dhcp_pool_samples(pool["id"], datetime.now(UTC) - timedelta(days=60))) == 1


async def test_migration_0163_is_idempotent():
    import importlib

    await db.init_db()
    migration = importlib.import_module("routes.migrations.0163_dhcp_pools")
    assert migration.VERSION == 163
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)
    finally:
        await conn.close()


# ── API ─────────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _group(admin, name: str) -> int:
    resp = admin.post("/api/inventory", json={"name": name})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def _inventory_host(admin, group_id: int, name: str, ip: str) -> int:
    resp = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": ip})
    assert resp.status_code == 201, resp.text
    return int(resp.json()["id"])


def test_api_list_history_and_object_scope(admin):
    a, b = _group(admin, "dhcp-a"), _group(admin, "dhcp-b")
    host_a = _inventory_host(admin, a, "rtr-a", "192.0.2.10")
    host_b = _inventory_host(admin, b, "rtr-b", "198.51.100.20")
    call = admin.raw.portal.call
    for host_id, used in ((host_a, 60), (host_b, 97)):
        call(
            functools.partial(
                dp.apply_pools,
                "cisco_ios",
                f"host:{host_id}",
                [pool_record(name="DATA", size=100, used=used)],
                host_id=host_id,
            )
        )
    call(dp.apply_pools, "meraki", "meraki:1:Q2ZZ-0002", [pool_record(name="192.0.2.0/24", size=100, used=90)])

    body = admin.get(BASE).json()
    assert [(p["hostname"], p["utilization_pct"]) for p in body["pools"]] == [
        ("rtr-b", 97.0),
        ("", 90.0),
        ("rtr-a", 60.0),
    ]
    assert body["thresholds"]["warning_pct"] == 80 and body["thresholds"]["enabled"] is True
    assert [p["level"] for p in admin.get(f"{BASE}?level=critical").json()["pools"]] == ["critical"]
    assert admin.get(f"{BASE}?level=bad").status_code == 400
    assert [p["hostname"] for p in admin.get(f"{BASE}?host_id={host_a}").json()["pools"]] == ["rtr-a"]
    ids = {p["hostname"]: p["id"] for p in body["pools"]}
    history = admin.get(f"{BASE}/{ids['rtr-a']}/history?hours=24").json()
    assert history["pool"]["source_label"] == "Cisco IOS"
    assert [(s["size"], s["used"], s["utilization_pct"]) for s in history["samples"]] == [(100, 60, 60.0)]
    assert admin.get(f"{BASE}/{ids['rtr-a']}/history?hours=0").status_code == 400

    scoped = user_client(admin, "dhcp-scoped", features=["monitoring"], read_groups=[a])
    assert [p["hostname"] for p in scoped.get(BASE).json()["pools"]] == ["rtr-a"]
    assert scoped.get(f"{BASE}/{ids['rtr-a']}/history").status_code == 200
    assert scoped.get(f"{BASE}/{ids['rtr-b']}/history").status_code == 404
    assert scoped.get(f"{BASE}/{ids['']}/history").status_code == 404
    no_feature = user_client(admin, "dhcp-nofeature", features=["inventory"])
    assert no_feature.get(BASE).status_code == 403
