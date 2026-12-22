"""What a state capture sends to each platform, how the answers are read, and
how two states are compared and judged. Every output is invented."""

from __future__ import annotations

import pytest
from netcontrol import device_state as ds
from netcontrol.drivers import get_driver, registered_device_types
from netcontrol.drivers.show_commands import STATE_READS

CLI_TYPES = [t for t in registered_device_types() if get_driver(t).show_commands.allowed]
REFUSED = "% Invalid input detected at '^' marker."

IOS = {
    "show ip route summary": "IP routing table name is default\nTotal           3           1           0    288\n",
    "show ip route": """Codes: L - local, C - connected, S - static, O - OSPF
Gateway of last resort is 192.0.2.1 to network 0.0.0.0

S*    0.0.0.0/0 [1/0] via 192.0.2.1
      192.0.2.0/24 is variably subnetted, 2 subnets, 2 masks
C        192.0.2.0/24 is directly connected, Vlan10
L        192.0.2.2/32 is directly connected, Vlan10
O     198.51.100.0/24 [110/20] via 192.0.2.9, 3d02h, Vlan10
""",
    "show ip route vrf *": """Routing Table: BLUE
S        203.0.113.0/24 [1/0] via 192.0.2.77
""",
    "show bgp all summary": """For address family: IPv4 Unicast
BGP router identifier 192.0.2.2, local AS number 65001
Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd
192.0.2.9       4        65002   10021   10018      412    0    0 6d22h          34
192.0.2.10      4        65003       0       0        1    0    0 never    Idle (Admin)
2001:DB8::9     4        65002      10      10        4    0    0 00:10:11        0

For address family: VPNv4 Unicast
*192.0.2.9      4        65002   10021   10018      412    0    0 01:00:00 Active
""",
    "show ip ospf neighbor": """Neighbor ID     Pri   State           Dead Time   Address         Interface
198.51.100.1      1   FULL/BDR        00:00:35    192.0.2.9       Vlan10
198.51.100.2      1   2WAY/DROTHER    00:00:31    192.0.2.8       Vlan10
198.51.100.3      1   EXSTART/DR      00:00:31    192.0.2.7       Vlan10
""",
    "show isis neighbors": """System Id      Type Interface   IP Address      State Holdtime Circuit Id
core-1         L2   Gi0/1       192.0.2.6       UP    24       core-1.01
""",
    "show ip eigrp neighbors": """EIGRP-IPv4 Neighbors for AS(100)
H   Address                 Interface              Hold Uptime   SRTT   RTO  Q  Seq
0   192.0.2.5               Gi0/2                    12 01:02:03    1   100  0  5
""",
    "show interfaces description": """Interface                      Status         Protocol Description
Vl10                           up             up       users up down
Gi0/1                          up             up
Gi0/2                          down           down     spare
Gi0/3                          admin down     down
Vi2                            up             up
""",
    "show mac address-table": """          Mac Address Table
 All    0100.0ccc.cccc    STATIC      CPU
  10    0200.0000.0001    DYNAMIC     Gi0/1
  10    0200.0000.0002    DYNAMIC     Gi0/1
Total Mac Addresses for this criterion: 3
""",
    "show ip arp": """Protocol  Address          Age (min)  Hardware Addr   Type   Interface
Internet  192.0.2.1               5   0200.0000.0001  ARPA   Vlan10
Internet  192.0.2.44              0   Incomplete      ARPA
""",
    "show spanning-tree root": """                                        Root    Hello Max Fwd
Vlan                   Root ID          Cost    Time  Age Dly  Root Port
---------------- -------------------- --------- ----- --- ---  ------------
VLAN0010         24586 0000.5e00.5301         4    2   20  15  Gi1/0/48
VLAN0020         32788 0000.5e00.5302         0    2   20  15
""",
    "show spanning-tree": """VLAN0010
  Spanning tree enabled protocol rstp
  Root ID    Priority    24586
             Address     0000.5e00.5301
Interface           Role Sts Cost      Prio.Nbr Type
------------------- ---- --- --------- -------- --------------------------------
Gi1/0/1             Desg FWD 4         128.1    P2p Edge
Gi1/0/2             Altn BLK 4         128.2    P2p
Gi1/0/48            Root FWD 4         128.48   P2p

VLAN0020
  Spanning tree enabled protocol rstp
Interface           Role Sts Cost      Prio.Nbr Type
------------------- ---- --- --------- -------- --------------------------------
Gi1/0/48            Desg FWD 4         128.48   P2p
""",
    "show interfaces trunk": """Port        Mode         Encapsulation  Status        Native vlan
Gi1/0/48    on           802.1q         trunking      1
Po1         desirable    n-802.1q       trunking      99

Port        Vlans allowed on trunk
Gi1/0/48    10-20,30
Po1         1-4094

Port        Vlans allowed and active in management domain
Gi1/0/48    10-20,30
Po1         1,10,
            20

Port        Vlans in spanning tree forwarding state and not pruned
Gi1/0/48    10-15,30
Po1         none
""",
    "show etherchannel summary": """Flags:  D - down        P - bundled in port-channel
        s - suspended   w - waiting to be aggregated
Number of channel-groups in use: 2
Number of aggregators:           2

Group  Port-channel  Protocol    Ports
------+-------------+-----------+-----------------------------------------------
1      Po1(SU)         LACP      Gi1/0/1(P)   Gi2/0/1(P)
2      Po2(SD)         -         Gi1/0/3(D)
""",
}


def _read(answers: dict[str, str]) -> dict[str, tuple[str, str]]:
    return {command: (text, "") for command, text in answers.items()}


BASE = ("routes", "neighbors", "interfaces", "mac", "arp", "stp", "trunks", "port_channels")


def _commands(area: str) -> tuple[str, ...]:
    return get_driver("cisco_xe").show_commands.state.get(area, ())


def _state(**change) -> dict:
    """The state of the IOS device, with some answers changed."""
    # The areas of the other test files read empty answers here.
    quiet = {command: ("", "") for area in ds.AREAS if area not in BASE for command in _commands(area)}
    return ds.parse_state("cisco_xe", {**quiet, **_read(IOS), **change.get("answers", {})})


# ── What is sent ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("device_type", CLI_TYPES)
def test_every_platform_reads_its_state_with_allowed_commands(device_type):
    allowed = get_driver(device_type).show_commands
    assert allowed.state["interfaces"] and allowed.state["arp"]
    assert set(allowed.state) <= set(STATE_READS)
    commands = (*ds.first_commands(device_type), *ds.route_commands(device_type, {}))
    assert all(allowed.allows(command) for command in commands), commands
    assert get_driver(device_type).route_table_commands().table in commands


def test_a_device_without_a_command_line_is_sent_nothing():
    assert ds.first_commands("apc_ups") == () and ds.first_commands(None) == ()


def test_a_large_route_table_is_not_printed():
    big = {"show ip route summary": ("Total           700000      200000      0   288", "")}
    assert ds.route_commands("cisco_xe", big) == ()
    only_size = {k: v for k, v in _read(IOS).items() if not k.startswith("show ip route")} | big
    routes = ds.parse_state("cisco_xe", only_size)["routes"]
    assert (routes["status"], routes["count"], routes["items"]) == ("ok", 900000, None)
    small = {"show ip route summary": ("Total           3     1      0   288", "")}
    assert ds.route_commands("cisco_xe", small) == ("show ip route", "show ip route vrf *")


# ── Reading ──────────────────────────────────────────────────────────────────


def test_an_ios_device():
    state = _state()
    assert {area: read["status"] for area, read in state.items()} == dict.fromkeys(ds.AREAS, "ok")
    assert state["routes"]["items"] == {
        "0.0.0.0/0": "Static route via 192.0.2.1",
        "192.0.2.0/24": "Connected via Vlan10",
        "192.0.2.2/32": "Local address via Vlan10",
        "198.51.100.0/24": "OSPF via 192.0.2.9",
        "203.0.113.0/24 (BLUE)": "Static route via 192.0.2.77",
    }
    assert state["neighbors"]["items"] == {
        "BGP 192.0.2.9": "Established",
        "BGP 192.0.2.10": "Idle",
        "BGP 2001:db8::9": "Established",
        "BGP 192.0.2.9 (VPNv4 Unicast)": "Active",
        "OSPF 198.51.100.1 / 192.0.2.9": "Full",
        "OSPF 198.51.100.2 / 192.0.2.8": "2-Way",
        "OSPF 198.51.100.3 / 192.0.2.7": "Exstart",
        "IS-IS core-1 L2 Gi0/1 192.0.2.6": "Up",
        "EIGRP 192.0.2.5 on Gi0/2": "Up",
    }
    # A dial-in session's interface comes and goes: left out.
    assert state["interfaces"]["items"] == {"Vl10": "up", "Gi0/1": "up", "Gi0/2": "down", "Gi0/3": "disabled"}
    assert (state["mac"]["count"], state["mac"]["items"]) == (2, None)
    assert state["arp"]["count"] == 1


def test_an_ipv6_peer_on_two_lines():
    text = "2001:DB8:0:1::9\n                4        65002      10      10        4    0    0 00:10:11        7\n"
    assert ds._bgp(text) == {"BGP 2001:db8:0:1::9": "Established"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Junos
        (
            "Groups: 1 Peers: 3 Down peers: 1\n"
            "Peer         AS      InPkt     OutPkt    OutQ   Flaps Last Up/Dwn State|#Active/Received/Accepted/Damped...\n"
            "192.0.2.1   65001    100        100       0       0    1d 2:03:04 Establ\n  inet.0: 3/4/4/0\n"
            "192.0.2.2   65001    100        100       0       0    2:03:04 3/4/4/0              0/0/0/0\n"
            "192.0.2.3   65001      0          0       0       2    5:01 Connect\n",
            {"BGP 192.0.2.1": "Established", "BGP 192.0.2.2": "Established", "BGP 192.0.2.3": "Connect"},
        ),
        # EOS, with a description column and a VRF
        (
            "BGP summary information for VRF default\nRouter identifier 192.0.2.9, local AS number 65001\n"
            "  Description  Neighbor V AS  MsgRcvd MsgSent InQ OutQ Up/Down State  PfxRcd PfxAcc\n"
            "  Active-core  192.0.2.1 4 65002 10 10 0 0 2d03h Estab  3 3\n"
            "BGP summary information for VRF BLUE\n"
            "               192.0.2.1 4 65002 10 10 0 0 2d03h Connect\n",
            {"BGP 192.0.2.1": "Established", "BGP 192.0.2.1 (BLUE)": "Connect"},
        ),
        # AOS-CX
        (
            "VRF : default\nBGP Summary\n-----------\n"
            " Local AS               : 65001        BGP Router Identifier  : 192.0.2.9\n\n"
            "Address-family : IPv4 Unicast\n-----------------------------\n"
            " Neighbor   Remote-AS MsgRcvd MsgSent   Up/Down Time State        AdminStatus\n"
            " 192.0.2.1  65002     100     101       01h:02m:03s  Established   Up\n",
            {"BGP 192.0.2.1": "Established"},
        ),
        # PAN-OS
        (
            "  router id:      192.0.2.9\n  peer CORE-1:   AS 65002, Established, IP 192.0.2.1\n"
            "  peer CORE-2:   AS 65003, Active, IP 192.0.2.2\n",
            {"BGP 192.0.2.1": "Established", "BGP 192.0.2.2": "Active"},
        ),
        ("% BGP not active\n", {}),
    ],
)
def test_bgp_summaries_of_the_other_platforms(text, expected):
    assert ds._bgp(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Address          Interface       State           ID               Pri  Dead\n"
            "192.0.2.1        ge-0/0/0.0      Full            198.51.100.1     128    33\n",
            {"OSPF 192.0.2.1 / 198.51.100.1": "Full"},
        ),
        (
            "  virtual router:          default\n  neighbor address:        192.0.2.1\n"
            "  local address binding:   0.0.0.0\n  status:                  full\n  neighbor router ID:      198.51.100.1\n",
            {"OSPF 192.0.2.1": "Full"},
        ),
        (
            "198.51.100.1 1 default 1 FULL/DR 00:00:35 192.0.2.1 Ethernet1\n"
            "198.51.100.2 1 Full/ - 00:00:35 192.0.2.2 port1\n",
            {"OSPF 198.51.100.1 / 192.0.2.1": "Full", "OSPF 198.51.100.2 / 192.0.2.2": "Full"},
        ),
    ],
)
def test_ospf_tables_of_the_other_platforms(text, expected):
    assert ds._ospf(text) == expected


@pytest.mark.parametrize(
    ("device_type", "text", "expected"),
    [
        (
            "cisco_nxos",
            "Port          Name               Status    Vlan      Duplex  Speed   Type\n"
            "mgmt0         --                 connected routed    full    1000    --\n"
            "Eth1/1        up to core 10      connected trunk     full    10G     10Gbase-SR\n"
            "Eth1/2        --                 disabled  1         auto    auto    10Gbase-SR\n"
            "Eth1/3        --                 xcvrAbsen 1         full    10G     --\n",
            {"mgmt0": "up", "Eth1/1": "up", "Eth1/2": "disabled", "Eth1/3": "down"},
        ),
        (
            "cisco_xr",
            "Interface          Status      Protocol    Description\n"
            "Gi0/0/0/0          up          up          core\nGi0/0/0/1          admin-down  admin-down\n",
            {"Gi0/0/0/0": "up", "Gi0/0/0/1": "disabled"},
        ),
        (
            "cisco_asa",
            "Interface                  IP-Address      OK? Method Status                Protocol\n"
            "GigabitEthernet0/0         192.0.2.1       YES CONFIG up                    up\n"
            "GigabitEthernet0/1         unassigned      YES unset  administratively down down\n",
            {"GigabitEthernet0/0": "up", "GigabitEthernet0/1": "disabled"},
        ),
        (
            "arista_eos",
            "Interface   Status         Protocol           Description\n"
            "Et1         up             up                 core\nEt2         down           lowerlayerdown\n"
            "Et3         admin down     down\n",
            {"Et1": "up", "Et2": "down", "Et3": "disabled"},
        ),
        (
            "juniper_junos",
            "Interface               Admin Link Proto    Local                 Remote\n"
            "ge-0/0/0                up    up\nge-0/0/0.0              up    up   inet     192.0.2.1/24\n"
            "                                   inet6    2001:db8::1/64\nge-0/0/1                down  down\n",
            {"ge-0/0/0": "up", "ge-0/0/0.0": "up", "ge-0/0/1": "down"},
        ),
        (
            "fortinet",
            "== [onboard]\n\t==[port1]\n\t\tmode: static\n\t\tip: 192.0.2.1 255.255.255.0\n\t\tstatus: up\n"
            "\t\tspeed: 1000Mbps (Duplex: full)\n\t==[port2]\n\t\tstatus: down\n",
            {"port1": "up", "port2": "down"},
        ),
        (
            "paloalto_panos",
            "total configured hardware interfaces: 2\n\nname      id    speed/duplex/state        mac address\n"
            "ethernet1/1   16    1000/full/up              02:00:00:00:00:01\n"
            "ethernet1/2   17    ukn/ukn/down(autoneg)     02:00:00:00:00:02\n"
            "loopback      3     [n/a]/[n/a]/up            02:00:00:00:00:03\n\n"
            "name                id    vsys zone             forwarding               tag    address\n"
            "ethernet1/1         16    1    trust            vr:default               0      192.0.2.1/24\n",
            {"ethernet1/1": "up", "ethernet1/2": "down", "loopback": "up"},
        ),
        (
            "aruba_aoscx",
            "Port      Native  Mode   Type     Enabled Status  Reason             Speed   Description\n"
            "1/1/1     1       access 1GbT     yes     up                         1000    --\n"
            "1/1/2     1       access 1GbT     yes     down    Waiting for link   --      --\n"
            "1/1/3     --      routed 1GbT     no      down    Administratively down --   --\n",
            {"1/1/1": "up", "1/1/2": "down", "1/1/3": "disabled"},
        ),
        (
            "aruba_osswitch",
            "  Port         Type       | Alert     Enabled Status Mode       Mode Ctrl\n"
            "  ------------ ---------- + --------- ------- ------ ---------- ---- ----\n"
            "  1            100/1000T  | No        Yes     Up     1000FDx    MDI  off\n"
            "  2            100/1000T  | No        No      Down   1000FDx    Auto off\n",
            {"1": "up", "2": "disabled"},
        ),
        (
            "netgear_prosafe",
            "                 Admin     Physical   Physical   Link   Link    LACP   Actor\n"
            "Intf      Type   Mode      Mode       Status     Status Trap    Mode   Timeout\n"
            "0/1              Enable    Auto       1000 Full  Up     Enable  Enable long\n"
            "0/2              Enable    Auto                  Down   Enable  Enable long\n"
            "0/3              Disable   Auto                  Down   Enable  Enable long\n",
            {"0/1": "up", "0/2": "down", "0/3": "disabled"},
        ),
    ],
)
def test_interfaces_of_the_other_platforms(device_type, text, expected):
    (command,) = get_driver(device_type).show_commands.state["interfaces"]
    assert ds.parse_state(device_type, {command: (text, "")})["interfaces"]["items"] == expected


def test_pan_os_routes():
    text = """flags: A:active, ?:loose, C:connect, H:host, S:static, ~:internal, R:rip, O:ospf, B:bgp,
VIRTUAL ROUTER: default (id 1)
  ==========
destination        nexthop         metric flags      age   interface          next-AS
0.0.0.0/0          192.0.2.1       10     A S              ethernet1/1
192.0.2.0/24       192.0.2.2       0      A C              ethernet1/1
192.0.2.2/32       0.0.0.0         0      A H
198.51.100.0/24    192.0.2.9              A B        1234  ethernet1/1        65002
198.51.100.0/24    192.0.2.8       20     Oi         99    ethernet1/1
VIRTUAL ROUTER: lab (id 2)
203.0.113.0/24     192.0.2.7       20     A Oi       99    ethernet1/2
total routes shown: 6
"""
    items = ds.parse_state("paloalto_panos", {"show routing route": (text, "")})["routes"]["items"]
    assert items["0.0.0.0/0"] == "Static route via 192.0.2.1"
    assert items["198.51.100.0/24"] == "BGP via 192.0.2.9"
    assert items["203.0.113.0/24 (lab)"] == "OSPF via 192.0.2.7"
    assert len(items) == 5


@pytest.mark.parametrize("mac", ["0200.0000.0001", "02:00:00:00:00:01", "02-00-00-00-00-01", "020000-000001"])
def test_mac_addresses_in_every_spelling(mac):
    text = f"VLAN  MAC\n10  {mac}  dynamic  1\n"
    assert ds.parse_state("aruba_osswitch", {"show mac-address": (text, "")})["mac"]["count"] == 1


def test_what_was_not_read_is_told_apart():
    state = _state(
        answers={
            "show ip route": ("", "ReadTimeout"),
            "show ip ospf neighbor": (REFUSED, ""),
            "show interfaces description": ("", ""),
            "show mac address-table": (REFUSED, ""),
            "show ip arp": ("", "OSError"),
        }
    )
    assert (state["routes"]["status"], state["routes"]["error"]) == (
        "failed",
        "The device did not finish answering in time",
    )
    # OSPF is not running: no neighbors of it, the others are read.
    assert state["neighbors"]["status"] == "ok"
    assert not any(name.startswith("OSPF") for name in state["neighbors"]["items"])
    assert state["interfaces"]["status"] == "failed"
    assert state["mac"]["status"] == "absent"
    assert state["arp"]["error"] == "Not read (OSError)"
    assert ds.parse_state("cisco_asa", {})["mac"]["status"] == "absent"


# ── Comparing and judging ────────────────────────────────────────────────────


def _rows(before: dict, after: dict) -> dict[str, dict]:
    return {row["area"]: row for row in ds.compare_states(before, after)}


def test_nothing_changed_but_timers_and_counters():
    later = IOS["show ip route"].replace("3d02h", "3d03h").replace("[110/20]", "[110/30]")
    summary = IOS["show bgp all summary"].replace("6d22h          34", "6d23h          35")
    after = _state(answers={"show ip route": (later, ""), "show bgp all summary": (summary, "")})
    rows = ds.compare_states(_state(), after)
    assert {row["result"] for row in rows} == {"same"}
    assert ds.judge(rows, ds.StateRule()) == []


def test_losses_fail_and_gains_do_not():
    after = _state(
        answers={
            "show ip route": (IOS["show ip route"].replace("S*    0.0.0.0/0 [1/0] via 192.0.2.1\n", ""), ""),
            "show ip ospf neighbor": ("198.51.100.1 1 INIT/DROTHER 00:00:35 192.0.2.9 Vlan10\n", ""),
            "show interfaces description": (
                "Vl10  up  up\nGi0/1  down  down\nGi0/2  up  up\nGi0/3  admin down  down\nGi0/4  up  up\n",
                "",
            ),
        }
    )
    rows = _rows(_state(), after)
    assert rows["routes"]["items"] == [
        {"item": "0.0.0.0/0", "before": "Static route via 192.0.2.1", "after": None, "worse": True}
    ]
    assert rows["routes"]["default_route_lost"] is True
    assert [(c["item"], c["after"], c["worse"]) for c in rows["neighbors"]["items"]] == [
        ("OSPF 198.51.100.1 / 192.0.2.9", "Init", True),
        ("OSPF 198.51.100.2 / 192.0.2.8", None, True),
        # It was not up before the change either.
        ("OSPF 198.51.100.3 / 192.0.2.7", None, False),
    ]
    assert (rows["interfaces"]["total"], rows["interfaces"]["lost"]) == (3, 1)
    assert ds.judge(list(rows.values()), ds.StateRule()) == [
        "The default route is lost",
        "Routing neighbors lost (2, limit 0): OSPF 198.51.100.1 / 192.0.2.9, OSPF 198.51.100.2 / 192.0.2.8",
        "Interfaces down (1, limit 0): Gi0/1",
    ]
    loose = ds.StateRule(neighbors_lost=2, interfaces_down=None, routes_lost_pct=100)
    # The default route fails whatever the share of routes allowed.
    assert ds.judge(list(rows.values()), loose) == ["The default route is lost"]
    assert ds.judge(list(rows.values()), ds.StateRule(neighbors_lost=2, interfaces_down=1, routes_lost_pct=None)) == []


def _counted(**counts) -> dict:
    return {area: {"status": "ok", "error": "", "count": n, "items": None} for area, n in counts.items()}


@pytest.mark.parametrize(
    ("before", "after", "fails"),
    [(100, 50, False), (100, 49, True), (100, 140, False), (9, 0, False), (10, 0, True)],
)
def test_the_mac_table_is_judged_by_its_size(before, after, fails):
    rows = ds.compare_states(_counted(mac=before), _counted(mac=after))
    reasons = ds.judge(rows, ds.StateRule())
    assert reasons == ([f"MAC addresses lost ({before - after} of {before}, limit 50%)"] if fails else [])


def test_routes_are_judged_by_share():
    def table(names):
        return {"routes": {"status": "ok", "error": "", "count": len(names), "items": dict.fromkeys(names, "x")}}

    names = [f"198.51.100.{n}/32" for n in range(20)]
    assert ds.judge(ds.compare_states(table(names), table(names[:18])), ds.StateRule()) == []
    (reason,) = ds.judge(ds.compare_states(table(names), table(names[:10])), ds.StateRule())
    assert reason.startswith("Routes lost (10 of 20, limit 10%): 198.51.100.10/32, ") and reason.endswith("and 7 more")


def test_an_area_not_read_after_the_change_fails_and_one_not_read_before_is_not_judged():
    unread = _state(answers={"show ip arp": ("", "ReadTimeout")})
    rows = _rows(_state(), unread)
    assert rows["arp"]["result"] == "unread"
    assert ds.judge(list(rows.values()), ds.StateRule()) == [
        "ARP entries could not be read after the change (The device did not finish answering in time)"
    ]
    assert ds.judge(list(rows.values()), ds.StateRule(arp_drop_pct=None)) == []
    rows = _rows(unread, _state())
    assert rows["arp"]["result"] == "not_compared" and ds.judge(list(rows.values()), ds.StateRule()) == []
    # No session at all after the change: the five areas a rule limits fail, the switching areas do not.
    assert len(ds.judge(ds.compare_states(_state(), {}), ds.StateRule())) == 5  # the five areas a rule limits


def test_a_long_list_of_differences_is_cut_with_its_totals_kept():
    before = {"interfaces": {"status": "ok", "error": "", "count": 500, "items": {f"p{n}": "up" for n in range(500)}}}
    after = {"interfaces": {"status": "ok", "error": "", "count": 500, "items": {f"p{n}": "down" for n in range(500)}}}
    row = _rows(before, after)["interfaces"]
    assert (row["total"], row["lost"], len(row["items"])) == (500, 500, ds.MAX_LISTED)


def test_a_stored_rule_falls_back_to_the_defaults():
    assert ds.stored_rule("") == ds.stored_rule(None) == ds.stored_rule("not json") == ds.StateRule()
    assert ds.stored_rule('{"enabled": false}').enabled is False


# ── Spanning tree, trunks and port-channels ──────────────────────────────────

SWITCHING = ("stp", "trunks", "port_channels")


def test_spanning_tree_trunks_and_port_channels_are_read_without_noise():
    state = _state()
    assert state["stp"]["items"] == {
        "VLAN0010 root": "24586 0000.5e00.5301 via Gi1/0/48",
        "VLAN0020 root": "32788 0000.5e00.5302 via -",
        "VLAN0010 Gi1/0/1": "Desg FWD",
        "VLAN0010 Gi1/0/2": "Altn BLK",
        "VLAN0010 Gi1/0/48": "Root FWD",
        "VLAN0020 Gi1/0/48": "Desg FWD",
    }
    assert state["trunks"]["items"] == {
        "Gi1/0/48": "on trunking native 1 allowed 10-20,30 active 10-20,30 fwd 10-15,30",
        "Po1": "desirable trunking native 99 allowed 1-4094 active 1,10,20 fwd none",
    }
    assert state["port_channels"]["items"] == {
        "Po1": "SU LACP Gi1/0/1(P) Gi2/0/1(P)",
        "Po2": "SD - Gi1/0/3(D)",
    }
    assert [state[area]["status"] for area in SWITCHING] == ["ok"] * 3


def test_the_switching_commands_are_sent_and_allowed():
    allowed = get_driver("cisco_ios").show_commands
    sent = ds.first_commands("cisco_ios")
    for command in (
        "show spanning-tree root",
        "show spanning-tree",
        "show interfaces trunk",
        "show etherchannel summary",
    ):
        assert command in sent and allowed.allows(command)
    assert all(
        ds.first_commands(t) == () or "show interfaces trunk" in ds.first_commands(t)
        for t in ("cisco_ios", "cisco_xe", "apc_ups")
    )


def test_other_platforms_report_the_switching_areas_as_absent():
    state = ds.parse_state("cisco_asa", {})
    assert [state[area]["status"] for area in SWITCHING] == ["absent"] * 3
    rows = {r["area"]: r for r in ds.compare_states(state, state)}
    assert {rows[a]["result"] for a in SWITCHING} == {"not_compared"}


def test_an_empty_answer_is_no_items_and_a_refused_command_is_absent():
    empty = _state(
        answers={"show spanning-tree root": ("", ""), "show spanning-tree": ("", ""), "show interfaces trunk": ("", "")}
    )
    assert (empty["stp"]["status"], empty["stp"]["count"]) == ("ok", 0)
    assert (empty["trunks"]["status"], empty["trunks"]["count"]) == ("ok", 0)
    refused = _state(answers={c: (REFUSED, "") for c in ("show spanning-tree root", "show spanning-tree")})
    assert refused["stp"]["status"] == "absent"
    # One command refused, the other read.
    half = _state(answers={"show spanning-tree root": (REFUSED, "")})
    assert half["stp"]["status"] == "ok" and "VLAN0010 Gi1/0/1" in half["stp"]["items"]
    late = _state(answers={"show etherchannel summary": ("", "ReadTimeout")})
    assert late["port_channels"]["status"] == "failed"


def test_a_spanning_tree_table_over_the_cap_is_kept_as_a_count_and_compared_by_size(monkeypatch):
    monkeypatch.setattr(ds, "MAX_ROUTES", 5)
    ports = "".join(f"Gi1/0/{n}  Desg FWD 4  128.{n}  P2p\n" for n in range(1, 4))
    text = "".join(f"VLAN{vlan:04d}\n{ports}" for vlan in range(10, 14))  # 12 items
    big = _state(answers={"show spanning-tree": (text, ""), "show spanning-tree root": ("", "")})["stp"]
    assert (big["status"], big["count"], big["items"]) == ("ok", 12, None)
    small = _state(
        answers={"show spanning-tree": (ports and "VLAN0010\n" + ports, ""), "show spanning-tree root": ("", "")}
    )
    assert small["stp"]["count"] == 3 and len(small["stp"]["items"]) == 3


def _after(**answers: str) -> dict[str, dict]:
    return _state(answers={command.replace("_", " "): (text, "") for command, text in answers.items()})


def test_timers_costs_and_types_do_not_change_the_switching_areas():
    stp = IOS["show spanning-tree"].replace("4         128.1    P2p Edge", "19        128.1    P2p")
    root = IOS["show spanning-tree root"].replace("   4    2   20  15", "   9    3   10   8")
    trunk = IOS["show interfaces trunk"].replace("802.1q ", "n-802.1q")
    rows = _rows(
        _state(), _after(**{"show_spanning-tree": stp, "show_spanning-tree_root": root, "show_interfaces_trunk": trunk})
    )
    assert {rows[a]["result"] for a in SWITCHING} == {"same"}


def test_losses_in_the_switching_areas():
    before = _state()
    stp = IOS["show spanning-tree"].replace("Desg FWD 4         128.1", "Desg BLK 4         128.1")
    root = IOS["show spanning-tree root"].replace("Gi1/0/48", "Gi1/0/47")
    trunk = IOS["show interfaces trunk"].replace("10-15,30", "10-12,30")
    chan = IOS["show etherchannel summary"].replace("Gi2/0/1(P)", "Gi2/0/1(s)").replace("Po1(SU)", "Po1(SD)")
    after = _state(
        answers={
            "show spanning-tree": (stp, ""),
            "show spanning-tree root": (root, ""),
            "show interfaces trunk": (trunk, ""),
            "show etherchannel summary": (chan, ""),
        }
    )
    rows = _rows(before, after)
    assert {a: rows[a]["lost"] for a in SWITCHING} == {"stp": 2, "trunks": 1, "port_channels": 1}
    assert rows["trunks"]["items"][0]["item"] == "Gi1/0/48"


def test_settling_ports_are_not_losses_and_a_gone_trunk_is():
    settling = IOS["show spanning-tree"].replace("Desg FWD 4         128.1", "Desg LRN 4         128.1")
    chan = IOS["show etherchannel summary"].replace("Gi2/0/1(P)", "Gi2/0/1(w)")
    rows = _rows(_state(), _after(**{"show_spanning-tree": settling, "show_etherchannel_summary": chan}))
    assert rows["stp"]["total"] == 1 and rows["stp"]["lost"] == 0
    assert rows["port_channels"]["total"] == 1 and rows["port_channels"]["lost"] == 0
    gone = _rows(_state(), _after(**{"show_interfaces_trunk": ""}))
    assert gone["trunks"]["lost"] == 2


def test_a_rule_is_not_failed_by_the_switching_areas():
    after = _after(**{"show_interfaces_trunk": "", "show_etherchannel_summary": "", "show_spanning-tree": ""})
    rows = ds.compare_states(_state(), after)
    assert sum(r["lost"] for r in rows if r["area"] in SWITCHING) > 0
    assert ds.judge(rows, ds.StateRule()) == []


def test_a_state_stored_with_five_areas_still_compares():
    old = {k: v for k, v in _state().items() if k in ("routes", "neighbors", "interfaces", "mac", "arp")}
    rows = ds.compare_states(old, old)
    assert [r["area"] for r in rows] == ["routes", "neighbors", "interfaces", "mac", "arp"]
    mixed = {r["area"]: r["result"] for r in ds.compare_states(old, _state())}
    assert mixed["stp"] == "not_compared"


# ── Classic IOS: every area ──────────────────────────────────────────────────

CLASSIC = {
    **IOS,
    "show switch": """Switch/Stack Mac Address : 0000.5e00.5344
                                           H/W   Current
Switch#  Role    Mac Address     Priority  Version  State
----------------------------------------------------------
*1       Master  0000.5e00.5344     15     4        Ready
 2       Member  0000.5e00.5355     14     4        Ready
""",
    "show redundancy": REFUSED,
    "show environment all": """FAN is OK
TEMPERATURE is OK
Temperature Value: 29 Degree Celsius
POWER is OK
RPS is NOT PRESENT
FAN is OK
POWER is OK
""",
    "show environment": "% Incomplete command.",
    "show cdp neighbors": """Device ID        Local Intrfce     Holdtme    Capability  Platform  Port ID
dist-sw-01.example.com
                 Gig 1/0/48        149        R S I     WS-C3850  Ten 1/1/1
""",
    "show lldp neighbors": """Device ID           Local Intf     Hold-time  Capability      Port ID
phone-77            Gi1/0/5        120        T               0000.5e00.5377
""",
    "show standby brief": """Interface   Grp  Pri P State   Active          Standby         Virtual IP
Vl10        10   110 P Active  local           192.0.2.3       192.0.2.1
""",
    "show vrrp brief": """Interface          Grp  Pri Time  Own Pre State   Master addr/Group addr
Vl20               20   100 3609       Y  Master  192.0.2.2       192.0.2.2
""",
    "show vlan brief": """VLAN Name                             Status    Ports
10   users                            active    Gi1/0/3
""",
    "show power inline": """Interface Admin  Oper       Power   Device              Class Max
Gi1/0/5   auto   on         15.4    IP Phone 7960       3     30.0
""",
    "show interfaces status err-disabled": """Port      Name    Status       Reason      Err-disabled Vlans
Gi1/0/7   lab     err-disabled bpduguard
""",
}


def test_every_area_of_a_classic_ios_switch():
    assert set(ds.first_commands("cisco_ios")) <= set(CLASSIC)
    state = ds.parse_state("cisco_ios", _read(CLASSIC))
    assert state.pop("modules")["status"] == "absent"
    assert {area: read["status"] for area, read in state.items()} == dict.fromkeys(state, "ok")
    assert all(read["count"] for read in state.values())
    assert state["stack"]["items"] == {"switch 1": "Ready", "switch 2": "Ready"}
    assert state["environment"]["items"] == {
        "fan": "ok",
        "power": "ok",
        "rps": "not present",
        "fan #2": "ok",
        "power #2": "ok",
    }


def test_a_failed_fan_of_one_stack_member_is_a_loss():
    failed = CLASSIC["show environment all"].replace("FAN is OK", "FAN is FAULTY", 1)
    after = ds.parse_state("cisco_ios", _read({**CLASSIC, "show environment all": failed}))
    row = _rows(ds.parse_state("cisco_ios", _read(CLASSIC)), after)["environment"]
    assert [(c["item"], c["worse"]) for c in row["items"]] == [("fan", True)]


def test_a_router_that_only_knows_the_bare_environment_command():
    answers = {**CLASSIC, "show environment all": REFUSED, "show environment": "FAN 1 is OK\n"}
    assert ds.parse_state("cisco_ios", _read(answers))["environment"]["items"] == {"fan 1": "ok"}


# The layouts of a 2960-X (Cisco's command reference) and of an ISR G2 router.
FIXED_SWITCH = """FAN is OK
SYSTEM TEMPERATURE is OK
SW  PID                 Serial#     Status           Sys Pwr  PoE Pwr  Watts
--  ------------------  ----------  ---------------  -------  -------  -----
 1  Built-in                                         Good
 2  Built-in                                         Good

SW  Status          RPS Name          RPS Serial#  RPS Port#
--  -------------   ----------------  -----------  ---------
1   Not Present     <>
"""
ROUTER = """SYSTEM POWER SUPPLY STATUS
==========================
 Internal Power Supply 1 Type: AC-POE
 Internal Power Supply 1 12V Output Status: Normal
 Internal Power Supply 1 POE -48V Voltage Status: Normal
 Internal Power Supply 2 Type: AC
 Internal Power Supply 2 12V Output Status: Normal
 External Redundant Power Supply is absent or powered off

SYSTEM FAN STATUS
=================
 Fan 1 OK, Low speed setting
 Fan 2 OK, Low speed setting

 Power Supply Unit 1 temperature: 24 Celsius, Normal
"""


def _environment_of(answer: str) -> dict:
    return ds.parse_state("cisco_ios", _read({**CLASSIC, "show environment all": answer}))


def test_the_built_in_supply_of_a_fixed_switch():
    before = _environment_of(FIXED_SWITCH)
    assert before["environment"]["items"] == {"fan": "ok", "PS 1": "good", "PS 2": "good"}
    after = _environment_of(FIXED_SWITCH.replace("Good", "Bad", 1))
    row = _rows(before, after)["environment"]
    assert [(c["item"], c["worse"]) for c in row["items"]] == [("PS 1", True)]


def test_the_supplies_and_fans_of_a_router():
    before = _environment_of(ROUTER)
    assert before["environment"]["items"] == {
        "PS 1": "normal",
        "PS 1 PoE": "normal",
        "PS 2": "normal",
        "fan 1": "ok",
        "fan 2": "ok",
    }
    failed = ROUTER.replace("2 12V Output Status: Normal", "2 12V Output Status: Fail")
    failed = failed.replace("Fan 2 OK, Low speed setting", "Fan 2 Low RPM    ")
    row = _rows(before, _environment_of(failed))["environment"]
    assert sorted((c["item"], c["worse"]) for c in row["items"]) == [("PS 2", True), ("fan 2", True)]
    faster = ROUTER.replace("Low speed", "Maximum speed")
    assert _environment_of(faster)["environment"]["items"] == before["environment"]["items"]


def test_the_only_supply_of_a_router_has_no_number():
    answer = " Internal Power Supply  Type: AC\n Internal Power Supply  12V Output Status: Normal\n"
    assert _environment_of(answer)["environment"]["items"] == {"PS": "normal"}


def test_empty_answers_of_a_classic_ios_device():
    state = ds.parse_state("cisco_ios", _read(dict.fromkeys(CLASSIC, "")))
    unread = ("routes", "interfaces", "environment")
    assert {a: state[a]["status"] for a in unread} == dict.fromkeys(unread, "failed")
    assert state.pop("modules")["status"] == "absent"
    assert all(read["status"] == "ok" and not read["count"] for a, read in state.items() if a not in unread)


def test_rejected_commands_of_a_classic_ios_device():
    state = ds.parse_state("cisco_ios", _read(dict.fromkeys(CLASSIC, REFUSED)))
    assert state.pop("routes")["status"] == "failed"
    assert state.pop("interfaces")["status"] == "failed"
    # A protocol whose command is refused is not running: no neighbors of it.
    assert state.pop("neighbors")["items"] == {}
    assert {read["status"] for read in state.values()} == {"absent"}
