"""Cisco IPsec tunnel state in the monitoring poll
(netcontrol/ipsec_health.py: CISCO-IPSEC-FLOW-MONITOR-MIB plus the peers
that should be up).

Invented walks in the MIB's shape (cipSecTunnelTable and cikeTunnelTable
rows indexed by tunnel index, IPSIpAddress values of 4 or 16 octets),
invented configurations and documentation addresses only. No device.
"""

from __future__ import annotations

import json

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
import pytest
import routes.db.monitoring as db_monitoring
from netcontrol import health_checks, health_memory, ipsec_health as ih, snmp_health as sh

from mcp_helpers import admin_client, user_client
from snmp_health_fakes import Agent, add_host, evaluate, open_alerts, res

PEER_A = "198.51.100.1"
PEER_B = "198.51.100.2"
PEER_V6 = "2001:db8::7"
VTI_PEER = "203.0.113.9"


def _addr(text: str) -> bytes:
    import ipaddress

    return ipaddress.ip_address(text).packed


def _tunnel(index: int, peer: str, in_octets: int = 0, out_octets: int = 0, drops: int = 0) -> dict:
    """One cipSecTunnelTable row: remote address and counters."""
    return {
        f"{ih.TUN_REMOTE_ADDR}.{index}": _addr(peer),
        f"{ih.TUN_HC_IN_OCTETS}.{index}": in_octets,
        f"{ih.TUN_HC_OUT_OCTETS}.{index}": out_octets,
        f"{ih.TUN_IN_DROPS}.{index}": drops,
        f"{ih.TUN_OUT_DROPS}.{index}": 0,
    }


def _ike(index: int, peer: str) -> dict:
    return {f"{ih.IKE_REMOTE_ADDR}.{index}": _addr(peer)}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    ih.forget_all()
    configured: dict[int, dict] = {}

    async def _configured(host_id: int):
        return configured.get(host_id, {})

    monkeypatch.setattr(ih, "CONFIGURED_PEERS", _configured)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)

    async def _hook(alert: dict) -> None:
        return None

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    yield configured
    ih.forget_all()


async def _read(agent: Agent, host_id: int = 1) -> dict:
    return sh.select(ih.CHECK, await ih.IPSEC_TUNNELS.read(agent.get, agent.walk, host_id))


def _by_peer(state: dict) -> dict[str, tuple[str, str]]:
    return {i["peer"]: (i["class"], i["status"]) for i in state["items"]}


# ── Configuration ────────────────────────────────────────────────────────────

IOS_CONFIG = """\
hostname edge-01
!
crypto ikev2 profile BRANCH
 match identity remote address 198.51.100.30 255.255.255.255
 match identity remote address 0.0.0.0
!
crypto map WAN 10 ipsec-isakmp
 set peer 198.51.100.1
 set peer 198.51.100.11
 set peer vpn.example.com dynamic
 match address SITE-A
!
interface Tunnel10
 ip address 192.0.2.1 255.255.255.252
 tunnel source GigabitEthernet0/0
 tunnel destination 203.0.113.9
 tunnel mode ipsec ipv4
 tunnel protection ipsec profile VTI
!
interface Tunnel20
 tunnel destination 203.0.113.20
 tunnel protection ipsec profile VTI
 shutdown
!
interface Tunnel30
 tunnel destination 203.0.113.30
!
interface Tunnel40
 tunnel destination 198.51.100.1
 tunnel protection ipsec profile VTI
"""

ASA_CONFIG = """\
hostname fw-01
crypto map OUTSIDE_MAP 10 set peer 198.51.100.2 198.51.100.12
crypto map OUTSIDE_MAP interface outside
tunnel-group 198.51.100.2 type ipsec-l2l
tunnel-group 198.51.100.40 type ipsec-l2l
tunnel-group RA-USERS type remote-access
interface Tunnel1
 nameif vti-branch
 tunnel destination 2001:db8::7
 tunnel mode ipsec ipv6
 tunnel protection ipsec profile VTI-PROFILE
"""


def test_ios_configuration_peers():
    peers = {c.address: (c.always_on, c.where) for c in ih.configured_peers_of(IOS_CONFIG).values()}
    assert peers == {
        # A crypto map peer that is also a VTI's destination is always on.
        "198.51.100.1": (True, "interface Tunnel40"),
        "198.51.100.11": (False, "crypto map WAN 10"),
        "198.51.100.30": (False, "IKEv2 profile BRANCH"),
        "203.0.113.9": (True, "interface Tunnel10"),
    }


def test_asa_configuration_peers():
    peers = {c.address: (c.always_on, c.where) for c in ih.configured_peers_of(ASA_CONFIG).values()}
    assert peers == {
        "198.51.100.2": (False, "crypto map OUTSIDE_MAP 10"),
        "198.51.100.12": (False, "crypto map OUTSIDE_MAP 10"),
        "198.51.100.40": (False, "tunnel-group 198.51.100.40"),
        "2001:db8::7": (True, "interface Tunnel1"),
    }
    assert ih.configured_peers_of("") == {}


def test_peer_indexes():
    assert ih.peer_index(PEER_A) == PEER_A
    assert ih.peer_index("vpn.example.com") == ""
    index = ih.peer_index(PEER_V6)
    assert len(index.split(".")) == 16 and ih.address_of_index(index) == PEER_V6
    assert ih.address_of_octets(b"\x01\x02") == "" and ih.address_of_octets(None) == ""
    assert ih.alert_key(5, PEER_A) == f"5:vpn_down:{PEER_A}"


def test_the_plans_of_the_platforms_with_the_mib():
    for device_type in ("cisco_ios", "cisco_xe", "cisco_asa", "cisco_ftd"):
        assert any(ih.KIND in c.kinds for c in health_checks.plan_for_device(device_type)), device_type
    for device_type in ("cisco_nxos", "cisco_xr", "juniper", "fortinet"):
        assert not any(ih.KIND in c.kinds for c in health_checks.plan_for_device(device_type)), device_type
    # The state rides on the read, but the metric stays the CLI's vpn_down.
    assert "vpn_down" not in health_checks.METRICS


# ── The read ─────────────────────────────────────────────────────────────────


async def test_active_tunnels_with_rates(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(ih.time, "monotonic", lambda: clock[0])
    agent = Agent(
        {
            **_tunnel(11, PEER_A, 1000, 2000),
            **_tunnel(12, PEER_A, 500, 0),  # a second phase-2 tunnel to the same peer
            **_tunnel(13, PEER_V6, 0, 0),
            **_ike(1, PEER_A),
            **_ike(2, PEER_V6),
        }
    )
    first = await _read(agent)
    assert _by_peer(first) == {PEER_A: (sh.OK, "up"), PEER_V6: (sh.OK, "up")}
    first_a = next(i for i in first["items"] if i["peer"] == PEER_A)
    assert first_a["tunnels"] == 2 and first_a["in_bps"] is None
    assert ih.metric_sample_rows({"host_id": 1, ih.RESULT_KEY: first}) == []

    clock[0] = 1060.0
    agent.rows.update(_tunnel(11, PEER_A, 1000 + 6000, 2000 + 600, drops=30))
    second = await _read(agent)
    peer_a = next(i for i in second["items"] if i["peer"] == PEER_A)
    assert peer_a["in_bps"] == pytest.approx(800.0) and peer_a["out_bps"] == pytest.approx(80.0)
    assert peer_a["in_drops_ps"] == pytest.approx(0.5)
    rows = ih.metric_sample_rows({"host_id": 1, ih.RESULT_KEY: second})
    assert (1, "vpn_tunnel_in_bps", json.dumps({"peer": PEER_A}), pytest.approx(800.0)) in rows
    assert {r[2] for r in rows} == {json.dumps({"peer": PEER_A}), json.dumps({"peer": PEER_V6})}


async def test_32_bit_counters_when_no_hc_column(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ih.time, "monotonic", lambda: clock[0])
    agent = Agent({f"{ih.TUN_REMOTE_ADDR}.4": _addr(PEER_B), f"{ih.TUN_IN_OCTETS}.4": 100, f"{ih.TUN_OUT_OCTETS}.4": 0})
    await _read(agent)
    clock[0] = 10.0
    agent.rows[f"{ih.TUN_IN_OCTETS}.4"] = 1100
    assert (await _read(agent))["items"][0]["in_bps"] == pytest.approx(800.0)


async def test_a_vanished_peer_carrying_traffic_is_down_at_the_second_poll(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ih.time, "monotonic", lambda: clock[0])
    agent = Agent({**_tunnel(1, PEER_A, 100, 100), **_tunnel(2, PEER_B, 100, 100)})
    await _read(agent)
    clock[0] = 60.0
    agent.rows.update(_tunnel(1, PEER_A, 900, 900))  # in use
    await _read(agent)
    for key in [k for k in agent.rows if k.endswith(".1")]:
        del agent.rows[key]
    agent.rows.update(_ike(3, PEER_A))
    clock[0] = 120.0
    state = await _read(agent)
    assert _by_peer(state)[PEER_A] == (sh.TRANSITIONAL, ih.STATUS_GONE + ih.IKE_ONLY)
    assert sh.alert_checks(ih.CHECK, 1, state) == []
    clock[0] = 180.0
    state = await _read(agent)
    checks = sh.alert_checks(ih.CHECK, 1, state)
    assert [(c["message"], c["dedup_key"], c["severity"]) for c in checks] == [
        (f"IPsec peer {PEER_A} is {ih.STATUS_GONE}{ih.IKE_ONLY}", f"1:vpn_down:{PEER_A}", "warning")
    ]
    # Peer B carried no traffic since the first poll: when it goes, it is idle.
    for key in [k for k in agent.rows if k.endswith(".2")]:
        del agent.rows[key]
    clock[0] = 240.0
    assert _by_peer(await _read(agent))[PEER_B] == (sh.OK, ih.STATUS_IDLE)
    # Back up: healthy again.
    agent.rows.update(_tunnel(7, PEER_A, 5, 5))
    clock[0] = 300.0
    assert _by_peer(await _read(agent))[PEER_A] == (sh.OK, "up")


async def test_an_idle_on_demand_peer_never_alerts(_fresh, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ih.time, "monotonic", lambda: clock[0])
    _fresh[1] = ih.configured_peers_of(IOS_CONFIG)
    agent = Agent({**_tunnel(1, VTI_PEER, 10, 10), **_tunnel(2, PEER_A, 10, 10)})
    states = [await _read(agent) for _ in range(3)]
    by_peer = _by_peer(states[-1])
    # Configured on demand, never seen up: idle, not an alert.
    assert by_peer["198.51.100.11"] == (sh.OK, ih.STATUS_IDLE_ON_DEMAND)
    assert by_peer["198.51.100.30"] == (sh.OK, ih.STATUS_IDLE_ON_DEMAND)
    assert sh.alert_checks(ih.CHECK, 1, states[-1]) == []
    # The VTI peer goes without traffic: always on, so down anyway.
    for key in [k for k in agent.rows if k.endswith(".1")]:
        del agent.rows[key]
    await _read(agent)
    state = await _read(agent)
    assert _by_peer(state)[VTI_PEER] == (sh.DOWN, ih.STATUS_GONE)
    assert [c["message"] for c in sh.alert_checks(ih.CHECK, 1, state)] == [
        f"IPsec peer {VTI_PEER} (interface Tunnel10) is {ih.STATUS_GONE}"
    ]


async def test_a_configured_vti_never_up_alerts_only_with_the_mib(_fresh):
    _fresh[1] = ih.configured_peers_of(IOS_CONFIG)
    no_mib = Agent({})
    assert await ih.IPSEC_TUNNELS.read(no_mib.get, no_mib.walk, 1) is None
    # Not asked again within the hour.
    asked = len(no_mib.gets)
    assert await ih.IPSEC_TUNNELS.read(no_mib.get, no_mib.walk, 1) is None
    assert len(no_mib.gets) == asked

    _fresh[2] = ih.configured_peers_of(IOS_CONFIG)
    agent = Agent({}, {ih.IPSEC_ACTIVE_TUNNELS: 0})
    await _read(agent, host_id=2)
    state = await _read(agent, host_id=2)
    down = {i["peer"]: i["status"] for i in state["items"] if i["class"] == sh.DOWN}
    assert down == {VTI_PEER: ih.STATUS_NOT_ESTABLISHED, PEER_A: ih.STATUS_NOT_ESTABLISHED}


async def test_nothing_expected_is_an_empty_table_and_a_cut_walk_is_not_read(_fresh):
    assert sh.is_empty(await ih.IPSEC_TUNNELS.read(Agent({}).get, Agent({}).walk, 3))
    _fresh[3] = ih.configured_peers_of(
        ASA_CONFIG.replace("tunnel protection", "! no protection").replace("tunnel mode ipsec ipv6", "")
    )
    # On-demand peers only, none seen: nothing is expected.
    assert sh.is_empty(await ih.IPSEC_TUNNELS.read(Agent({}).get, Agent({}).walk, 3))
    cut = Agent(_tunnel(1, PEER_A), cut={ih.TUN_REMOTE_ADDR})
    assert await ih.IPSEC_TUNNELS.read(cut.get, cut.walk, 3) is None
    cut_counters = Agent(_tunnel(1, PEER_A), cut={ih.TUN_HC_IN_OCTETS})
    assert await ih.IPSEC_TUNNELS.read(cut_counters.get, cut_counters.walk, 3) is None


async def test_an_asa_sample(_fresh, monkeypatch):
    """An ASA: crypto map peers on one line, tunnel groups, an IPv6 VTI."""
    clock = [0.0]
    monkeypatch.setattr(ih.time, "monotonic", lambda: clock[0])
    _fresh[4] = ih.configured_peers_of(ASA_CONFIG)
    agent = Agent({**_tunnel(4096, PEER_B, 10, 10), **_ike(8192, PEER_B)}, {ih.IPSEC_ACTIVE_TUNNELS: 1})
    await _read(agent, host_id=4)
    state = await _read(agent, host_id=4)
    by_peer = _by_peer(state)
    assert by_peer[PEER_B] == (sh.OK, "up")
    assert by_peer["198.51.100.12"] == (sh.OK, ih.STATUS_IDLE_ON_DEMAND)  # a backup peer
    assert by_peer[PEER_V6] == (sh.DOWN, ih.STATUS_NOT_ESTABLISHED)
    assert next(i for i in state["items"] if i["peer"] == PEER_B)["model"] == "crypto map OUTSIDE_MAP 10"


async def test_a_peer_removed_on_purpose(_fresh, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(ih.time, "monotonic", lambda: clock[0])
    _fresh[5] = ih.configured_peers_of(IOS_CONFIG)
    agent = Agent(_tunnel(1, VTI_PEER, 10, 10), {ih.IPSEC_ACTIVE_TUNNELS: 0})
    await _read(agent, host_id=5)
    agent.rows.clear()
    await _read(agent, host_id=5)
    assert _by_peer(await _read(agent, host_id=5))[VTI_PEER][0] == sh.DOWN
    assert not ih.forget_peer(5, "not-an-address")
    assert ih.forget_peer(5, VTI_PEER)
    state = await _read(agent, host_id=5)
    assert VTI_PEER not in _by_peer(state)  # ignored, though still configured
    assert sh.cleared_keys(ih.CHECK, 5, state, [f"5:vpn_down:{VTI_PEER}"]) == [f"5:vpn_down:{VTI_PEER}"]
    listing = {p["peer"]: p for p in ih.peers_listing(5, _fresh[5])}
    assert listing[VTI_PEER]["tracked"] is False and listing[VTI_PEER]["always_on"] is True
    # Seen up again: tracked again.
    agent.rows.update(_tunnel(2, VTI_PEER, 1, 1))
    assert _by_peer(await _read(agent, host_id=5))[VTI_PEER] == (sh.OK, "up")
    assert ih.peers_listing(5, _fresh[5])[-1]["tracked"] is True


def test_memory_dump_and_restore(monkeypatch):
    monkeypatch.setattr(ih.time, "monotonic", lambda: 10_000.0)
    # The first read of the process sets no traffic; a rekeyed row (new
    # index) with octets at a later read does.
    ih.settle(6, {"1": PEER_A}, set(), {}, {"1": (5, 5, 0, 0)}, now=8_000.0)
    assert ih.MEMORY.dump(6)[("seen", PEER_A)][0][1] is False
    ih.settle(6, {"2": PEER_A}, set(), {}, {"2": (5, 5, 0, 0)}, now=9_000.0)
    ih.forget_peer(6, PEER_B)
    rows = ih.MEMORY.dump(6)
    assert rows[("seen", PEER_A)] == ([f"IPsec peer {PEER_A}", True], 9_000.0)
    assert rows[("ignored", PEER_B)] == (None, None)
    ih.forget_all()
    for (kind, key), (value, at) in rows.items():
        assert ih.MEMORY.restore(6, kind, key, value, at)
    assert ih.MEMORY.dump(6) == rows
    # Expired, or not a row of this memory.
    assert not ih.MEMORY.restore(7, "seen", PEER_A, ["x", True], 10_000.0 - ih.IPSEC_MEMORY_SECONDS - 1)
    assert not ih.MEMORY.restore(7, "other", PEER_A, None, None)
    assert "ipsec_tunnel" in health_memory.PARTS
    # After a restart the first read keeps the saved traffic flag.
    ih.settle(6, {"3": PEER_A}, set(), {}, {"3": (9, 9, 0, 0)}, now=9_500.0)
    assert ih.MEMORY.dump(6)[("seen", PEER_A)] == ([f"IPsec peer {PEER_A}", True], 9_500.0)


# ── The poll result and the alerts ──────────────────────────────────────────


def _state_with(items: list[dict]) -> dict:
    return {"source": "cisco_ipsec_flow", "vendor": "Cisco", "items": items, "down_count": 0}


def _peer_item(peer: str, state: int, klass: str, status: str) -> dict:
    return {
        "index": ih.peer_index(peer),
        "name": f"IPsec peer {peer}",
        "model": "",
        "status": status,
        "state": state,
        "class": klass,
        "severity": None,
        "peer": peer,
    }


def test_the_snmp_read_wins_over_the_cli():
    result = {
        "vpn_tunnels_up": 1,
        "vpn_tunnels_down": 3,
        "vpn_details": [{"peer": "x", "status": "down", "raw": "x"}],
        "vpn_read": False,
        ih.RESULT_KEY: _state_with(
            [
                _peer_item(PEER_A, ih.STATE_UP, sh.OK, "up"),
                _peer_item(PEER_B, ih.STATE_DOWN, sh.DOWN, ih.STATUS_GONE),
                _peer_item(VTI_PEER, ih.STATE_IDLE, sh.OK, ih.STATUS_IDLE),
            ]
        ),
    }
    assert ih.apply_to_result(result)
    assert (result["vpn_tunnels_up"], result["vpn_tunnels_down"], result["vpn_read"]) == (1, 1, True)
    assert [d["status"] for d in result["vpn_details"]] == ["up", "down", "idle"]
    assert result["vpn_source"] == ih.SOURCE
    # No state (not read, or the MIB empty): the CLI fields stand.
    cli = {"vpn_tunnels_up": 2, ih.RESULT_KEY: {"items": [], "empty": True}}
    assert not ih.apply_to_result(cli) and cli["vpn_tunnels_up"] == 2
    # VPN collection off: the state is dropped.
    off = {ih.RESULT_KEY: _state_with([])}
    assert not ih.apply_to_result(off, collect_vpn=False) and ih.RESULT_KEY not in off


async def test_per_peer_alerts_raise_and_clear(monkeypatch):
    group_id, host_id = await add_host("cisco_xe", "192.0.2.150")
    cli_key = f"{host_id}:vpn_down:status"
    # An open CLI alert from before the SNMP read had the host.
    await evaluate(
        host_id,
        group_id,
        res(host_id, vpn_tunnels_down=1, vpn_details=[{"peer": PEER_A, "status": "down"}], vpn_read=True),
    )
    assert cli_key in await open_alerts(host_id)

    down = res(host_id, **{ih.RESULT_KEY: _state_with([_peer_item(PEER_B, ih.STATE_DOWN, sh.DOWN, ih.STATUS_GONE)])})
    ih.apply_to_result(down)
    await evaluate(host_id, group_id, down)
    alerts = await open_alerts(host_id)
    peer_key = f"{host_id}:vpn_down:{PEER_B}"
    assert peer_key in alerts and cli_key not in alerts
    assert alerts[peer_key]["message"] == f"IPsec peer {PEER_B} is {ih.STATUS_GONE}"
    assert alerts[peer_key]["metric"] == "vpn_down"

    up = res(host_id, **{ih.RESULT_KEY: _state_with([_peer_item(PEER_B, ih.STATE_UP, sh.OK, "up")])})
    ih.apply_to_result(up)
    await evaluate(host_id, group_id, up)
    assert peer_key not in await open_alerts(host_id)


# ── API ──────────────────────────────────────────────────────────────────────


def test_ipsec_peer_endpoints(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    gid = admin.post("/api/inventory", json={"name": "ipsec-east"})
    group_id = int(gid.json()["id"])
    host = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": "edge-a", "ip_address": "192.0.2.151"})
    host_id = int(host.json()["id"])
    ih.settle(host_id, {"1": PEER_A}, set(), {}, {"1": (10, 20, 0, 0)}, now=100.0)
    ih.settle(host_id, {"1": PEER_A}, set(), {}, {"1": (110, 20, 0, 0)}, now=110.0)
    path = f"/api/monitoring/hosts/{host_id}/ipsec-peers"

    listed = admin.get(path)
    assert listed.status_code == 200, listed.text
    assert listed.json()["applies"] is True
    (peer,) = listed.json()["peers"]
    assert (peer["peer"], peer["status"], peer["detail"], peer["tunnels"], peer["tracked"]) == (
        PEER_A,
        "up",
        "up",
        1,
        True,
    )
    assert peer["in_bps"] == pytest.approx(80.0) and peer["out_bps"] == 0

    # A platform the read does not apply to: nothing listed.
    other = admin.post(
        f"/api/inventory/{group_id}/hosts",
        json={"hostname": "edge-j", "ip_address": "192.0.2.152", "device_type": "juniper_junos"},
    )
    ih.settle(int(other.json()["id"]), {"1": PEER_B}, set(), {})
    assert admin.get(f"/api/monitoring/hosts/{other.json()['id']}/ipsec-peers").json() == {
        "host_id": int(other.json()["id"]),
        "applies": False,
        "peers": [],
    }

    assert admin.delete(f"{path}/not-an-address").status_code == 400
    forgotten = admin.delete(f"{path}/{PEER_A}")
    assert forgotten.status_code == 200, forgotten.text
    assert forgotten.json() == {"host_id": host_id, "peer": PEER_A, "alerts_resolved": 0}
    after = admin.get(path).json()["peers"][0]
    assert after["tracked"] is False and after["status"] is None
    assert admin.get("/api/monitoring/hosts/999999/ipsec-peers").status_code == 404

    events = [e for e in admin.get("/api/admin/audit-events").json() if e["action"] == "ipsec_peer.forgotten"]
    assert events and events[0]["detail"] == f"host_id={host_id} peer={PEER_A}"

    reader = user_client(admin, "ipsec-reader", features=["monitoring", "monitoring.write"], read_groups=[group_id])
    assert reader.get(path).status_code == 200
    assert reader.delete(f"{path}/{PEER_A}").status_code == 403
    plain = user_client(admin, "ipsec-plain", features=["monitoring"])
    assert plain.delete(f"{path}/{PEER_A}").status_code == 403
