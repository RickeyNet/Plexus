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


# ── Cisco IOS-XR ─────────────────────────────────────────────────────────────

XR_STAMP = "Mon Dec 21 10:00:00.000 UTC\n"
XR_AREAS = ("interfaces", "neighbors", "arp", "port_channels", "modules", "stack", "environment", "cdp_lldp", "fhrp")
XR_ABSENT = ("mac", "stp", "trunks", "vlans", "poe", "err_disabled")
XR = {
    "show route summary": "Route Source    Routes\nTotal           1\n",
    "show route": "S*   0.0.0.0/0 [1/0] via 192.0.2.1, 1d00h\n",
    "show route vrf all": "",
    "show bgp all all summary": (
        "Neighbor        Spk    AS MsgRcvd MsgSent   TblVer  InQ OutQ  Up/Down  St/PfxRcd\n"
        "192.0.2.9         0 65002    100     100       12    0    0 1d02h            4\n"
    ),
    "show bgp vrf all summary": "",
    "show ospf neighbor": "198.51.100.1   1   FULL/  -   00:00:35   192.0.2.6   TenGigE0/0/0/0\n",
    "show ospf vrf all neighbor": "",
    "show isis adjacency": "core-2   Te0/0/0/1   *PtoP*   Up   23   1d02h   Yes None None\n",
    "show interfaces description": (
        "Interface          Status      Protocol    Description\n"
        "Te0/0/0/0          up          up          core\n"
        "Te0/0/0/1          admin-down  admin-down\n"
    ),
    "show arp vrf all": "192.0.2.2   00:10:00   0000.5e00.5302  Dynamic  ARPA  TenGigE0/0/0/0\n",
    "show bundle": """
Bundle-Ether1
  Status:                                    Up
  Local links <active/standby/configured>:   2 / 0 / 2
  MAC address (source):                      0000.5e00.5301 (Chassis pool)
  LACP:                                      Operational
    Flap suppression timer:                  Off

  Port                  Device           State        Port ID         B/W, kbps
  --------------------  ---------------  -----------  --------------  ----------
  Te0/0/0/2             Local            Active       0x8000, 0x0001  10000000
      Link is Active
  Te0/0/0/3             Local            Active       0x8000, 0x0002  10000000
      Link is Active

Bundle-Ether2
  Status:                                    Admin down
  LACP:                                      Not operational

  Port                  Device           State        Port ID         B/W, kbps
  Te0/0/0/4             Local            Configured   0x8000, 0x0003  10000000
  Te0/0/0/4             192.0.2.50       Active       0x8000, 0x0004  10000000
""",
    "show platform": """Node              Type                       State             Config state
--------------------------------------------------------------------------------
0/RP0/CPU0        A99-RP-SE(Active)          IOS XR RUN        PWR,NSHUT,MON
0/RP1/CPU0        A99-RP-SE(Standby)         IOS XR RUN        PWR,NSHUT,MON
0/0/CPU0          A99-8X100GE-SE             IOS XR RUN        PWR,NSHUT,MON
0/FT0             ASR-9910-FAN               OPERATIONAL       NSHUT
""",
    "show redundancy summary": """    Active Node    Standby Node
    -----------    ------------
    0/RP0/CPU0     0/RP1/CPU0 (Node Ready, NSR: Ready)
""",
    "show environment": """Power    Supply        ------Input----   ------Output---      Status
Module   Type          Volts/Phase  Amps   Volts    Amps
--------------------------------------------------------------------------------
0/PS0/M0/SP   PSU-2KW-ACPI    228.5   1.9   54.5   6.8    OK
0/PS0/M1/SP   PSU-2KW-ACPI    0.0     0.0   0.0    0.0    FAILED or NO PWR

                   Fan speed (rpm)
Location  FRU Type        FAN_0  FAN_1
--------------------------------------
0/FT0/SP  ASR-9910-FAN    5000   5100
0/FT1/SP  ASR-9910-FAN    5000   0

Location  TEMPERATURE                 Value   Crit Major Minor
0/RP0/CPU0  Inlet0                    24      -10  -5    0
""",
    "show cdp neighbors": """Capability Codes: R - Router, T - Trans Bridge, B - Source Route Bridge
                  S - Switch, H - Host, I - IGMP, r - Repeater

Device ID       Local Intrfce    Holdtme Capability Platform  Port ID
core-router-two.example.com
                Te0/0/0/0        177     R          ASR9K     Te0/0/0/1
oob-switch      Mg0/RP0/CPU0/0   150     S I        C9300     Gig 1/0/5
""",
    "show lldp neighbors": """Capability codes:
        (R) Router, (B) Bridge, (T) Telephone, (C) DOCSIS Cable Device

Device ID       Local Intf                     Hold-time  Capability      Port ID
core-router-2   TenGigE0/0/0/0                 120        R               TenGigE0/0/0/1
oob-switch      MgmtEth0/RP0/CPU0/0            120        B               Gi1/0/5

Total entries displayed: 2
""",
    "show hsrp brief": """                     P indicates configured to preempt.
                     |
Interface   Grp Pri P State    Active addr     Standby addr    Group addr
Te0/0/0/0    10 110 P Active   local           192.0.2.3       192.0.2.1
IPv6 Groups:
Interface   Grp Pri P State    Active addr     Standby addr    Group addr
Te0/0/0/0    10 100   Standby  2001:db8::2     local           2001:db8::1
""",
    "show vrrp brief": """                        A indicates IP address owner
                        | P indicates configured to preempt
                        | |
IPv4 Virtual Routers:
Interface          vrID Prio A P State      Master addr      VRouter addr
Te0/0/0/1             5  100     P Master   local            192.0.2.129
""",
}


def _xr(**change: str) -> dict:
    answers = {**XR, **{command.replace("_", " "): text for command, text in change.items()}}
    return ds.parse_state("cisco_xr", {command: (XR_STAMP + text, "") for command, text in answers.items()})


def test_an_ios_xr_device():
    allowed = get_driver("cisco_xr").show_commands
    sent = ds.first_commands("cisco_xr")
    assert all(allowed.allows(command) for command in (*sent, "show route", "show route vrf all"))
    assert set(sent) | {"show route", "show route vrf all"} == set(XR)
    state = _xr()
    assert [state[area]["status"] for area in ("routes", *XR_AREAS)] == ["ok"] * 10
    assert [state[area]["status"] for area in XR_ABSENT] == ["absent"] * 6
    assert state["neighbors"]["count"] == 3 and state["arp"]["count"] == 1
    assert state["interfaces"]["items"] == {"Te0/0/0/0": "up", "Te0/0/0/1": "disabled"}
    assert state["port_channels"]["items"] == {
        "Bundle-Ether1": "Up LACP Te0/0/0/2(Active) Te0/0/0/3(Active)",
        "Bundle-Ether2": "Admin-down - Te0/0/0/4(Configured)",
    }
    assert state["modules"]["items"] == {
        "0/RP0/CPU0": "A99-RP-SE IOS XR RUN",
        "0/RP1/CPU0": "A99-RP-SE IOS XR RUN",
        "0/0/CPU0": "A99-8X100GE-SE IOS XR RUN",
        "0/FT0": "ASR-9910-FAN OPERATIONAL",
    }
    assert state["stack"]["items"] == {"0/RP0/CPU0 and 0/RP1/CPU0": "Ready"}
    assert state["environment"]["items"] == {
        "PS 0/PS0/M0": "ok",
        "PS 0/PS0/M1": "failed or no pwr",
        "fan 0/FT0": "ok",
        "fan 0/FT1": "stopped",
    }
    assert state["cdp_lldp"]["items"] == {
        "cdp Te0/0/0/0": "core-router-two Te0/0/0/1",
        "cdp Mg0/RP0/CPU0/0": "oob-switch Gi1/0/5",
        "lldp Te0/0/0/0": "core-router-2 Te0/0/0/1",
        "lldp Mg0/RP0/CPU0/0": "oob-switch Gi1/0/5",
    }
    assert state["fhrp"]["items"] == {
        "hsrp Te0/0/0/0 10": "Active 192.0.2.1",
        "hsrp Te0/0/0/0 10 ipv6": "Standby 2001:db8::1",
        "vrrp Te0/0/0/1 5": "Master 192.0.2.129",
    }


def test_ios_xr_losses_and_what_is_not_one():
    moved = _xr(
        show_platform=XR["show platform"].replace("(Active)", "(x)").replace("(Standby)", "(Active)"),
        show_redundancy_summary="    0/RP1/CPU0(A)  0/RP0/CPU0(S) (Node Ready, NSR:Not Configured)\n",
        show_environment=XR["show environment"].replace("228.5", "229.1").replace("5100", "5600"),
    ).copy()
    rows = _rows(_xr(), moved)
    assert [rows[area]["result"] for area in ("stack", "environment")] == ["same"] * 2
    assert rows["modules"]["lost"] == 0

    after = _xr(
        show_bundle=XR["show bundle"].replace("Local            Active ", "Local            Negotiating ", 1),
        show_platform=XR["show platform"].replace("A99-8X100GE-SE             IOS XR RUN", "A99-8X100GE-SE   IN-RESET"),
        show_redundancy_summary="    0/RP0/CPU0     0/RP1/CPU0 (Node Not Ready, NSR: Not Ready)\n",
        show_environment=XR["show environment"].replace("6.8    OK", "0.0    FAILED"),
        show_cdp_neighbors="",
        show_hsrp_brief="",
    )
    rows = _rows(_xr(), after)
    lost = {area: rows[area]["lost"] for area in XR_AREAS}
    assert lost == {
        "interfaces": 0,
        "neighbors": 0,
        "arp": 0,
        "port_channels": 1,
        "modules": 1,
        "stack": 1,
        "environment": 1,
        "cdp_lldp": 2,
        "fhrp": 2,
    }
    booting = _xr(
        show_platform=XR["show platform"].replace("A99-8X100GE-SE             IOS XR RUN", "A99  MBI-BOOTING")
    )
    assert _rows(_xr(), booting)["modules"]["lost"] == 0
    # No standby at all: the pair is gone.
    alone = _xr(show_redundancy_summary="    0/RP0/CPU0     N/A\n")
    assert _rows(_xr(), alone)["stack"]["lost"] == 1


def test_ios_xr_empty_and_rejected_answers():
    empty = ds.parse_state("cisco_xr", {command: (XR_STAMP, "") for command in XR})
    for area in ("port_channels", "modules", "stack", "environment", "cdp_lldp", "fhrp"):
        assert (empty[area]["status"], empty[area]["count"]) == ("ok", 0), area
    assert empty["interfaces"]["status"] == "failed"
    refused = ds.parse_state("cisco_xr", {command: (XR_STAMP + REFUSED, "") for command in XR})
    for area in ("port_channels", "modules", "stack", "environment", "cdp_lldp", "fhrp"):
        assert refused[area]["status"] == "absent", area
    late = ds.parse_state("cisco_xr", {"show bundle": ("", "ReadTimeout")})
    assert late["port_channels"]["status"] == "failed"


def test_an_ios_xr_state_stored_before_these_areas_were_read_is_not_judged():
    old = _xr()
    for area in ("port_channels", "modules", "stack", "environment", "cdp_lldp", "fhrp"):
        old[area] = {"status": "absent", "error": "", "count": 0, "items": None}
    rows = ds.compare_states(old, _xr())
    assert ds.judge(rows, ds.UPGRADE_STATE_RULE) == []


def test_ios_xr_power_modules_in_trays_are_read():
    """An ASR 9000 names a supply by its tray and module."""
    text = (
        "0/PT0-PM0     1k6W-AC         216.0   2.4   12.0   38.1   OK\n"
        "0/PT0-PM1     1k6W-AC         215.0   2.1   12.0   33.0   OK\n"
        "0/FT0/SP      ASR-9006-FAN    5000    5000\n"
    )
    before = _xr(show_environment=text)
    assert before["environment"]["items"] == {"PS 0/PT0-PM0": "ok", "PS 0/PT0-PM1": "ok", "fan 0/FT0": "ok"}
    failed = text.replace("215.0   2.1   12.0   33.0   OK", "0.0     0.0   0.0    0.0    FAILED or NO PWR")
    rows = ds.compare_states(before, _xr(show_environment=failed))
    assert {row["area"]: row["lost"] for row in rows}["environment"] == 1
    assert ds.judge(rows, ds.UPGRADE_STATE_RULE) == ["Power supplies and fans: 1 lost (limit 0): PS 0/PT0-PM1"]


def test_ios_xr_a_fan_without_a_reading_is_stopped():
    """A failed fan may print ``-`` in place of its speed, in any column."""
    text = "0/FT0        ASR-9006-FAN-V2     7590    7560    7590\n"
    before = _xr(show_environment=text)
    for dashed in ("-    7560    7590", "7590    -    7590", "7590    7560    -"):
        after = _xr(show_environment=text.replace("7590    7560    7590", dashed))
        assert after["environment"]["items"] == {"fan 0/FT0": "stopped"}
        assert {row["area"]: row["lost"] for row in ds.compare_states(before, after)}["environment"] == 1


def test_ios_xr_fixed_supplies_without_readings_are_read():
    text = "Power Supply Status\nModule Type\n0/PM0 N540-PSU-FIXED-D OK\n0/PM1 N540-PSU-FIXED-D OFFLINE\n"
    assert _xr(show_environment=text)["environment"]["items"] == {"PS 0/PM0": "ok", "PS 0/PM1": "offline"}


def test_ios_xr_redundancy_without_the_word_node():
    text = "    0/RP0/CPU0     0/RP1/CPU0 (Ready, NSR: Ready)\n"
    assert _xr(show_redundancy_summary=text)["stack"]["items"] == {"0/RP0/CPU0 and 0/RP1/CPU0": "Ready"}


def test_ios_xr_a_wrapped_hsrp_row_keeps_the_virtual_address():
    """A long IPv6 row goes on over two more lines; the active router's
    address at the end of the first is not the virtual one."""
    head = "Interface   Grp Pri P State    Active addr     Standby addr    Group addr\nIPv6 Groups:\n"

    def rows(active: str, preempt: str = "P") -> str:
        return (
            f"{head}Te0/0/0/0    10 100 {preempt} Standby  {active}\n"
            + " " * 47
            + "local\n"
            + " " * 64
            + "2001:db8::1\n"
        )

    before = _xr(show_hsrp_brief=rows("2001:db8:0:1::aaaa"))
    key = "hsrp Te0/0/0/0 10 ipv6"
    assert before["fhrp"]["items"][key] == "Standby 2001:db8::1"
    for after in (rows("2001:db8:0:1::bbbb"), rows("2001:db8:0:1::aaaa", " ")):
        assert _xr(show_hsrp_brief=after)["fhrp"]["items"][key] == "Standby 2001:db8::1"


# ── Netgear managed switches ─────────────────────────────────────────────────

NETGEAR = "netgear_prosafe"

NETGEAR_ANSWERS = {
    "show ip route": "C        192.0.2.0/24 [0/1] directly connected, 0/1\n",
    "show ip ospf neighbor": (
        "Router ID        Priority   IP Address      Interface   State        Dead Time\n"
        "---------------- -------- --------------- ----------- ------------ ---------\n"
        "198.51.100.1     1          192.0.2.9       0/1         Full/DR      34\n"
    ),
    "show port all": "0/1              Enable    Auto       1000 Full  Up     Enable  Enable long\n",
    "show mac-addr-table": "10       00:00:5E:00:53:A1     1/0/1       1        Learned\n",
    "show arp": "192.0.2.10        00:00:5E:00:53:A1   1/0/1      Dynamic   0h 1m 2s\n",
    "show spanning-tree active": """
Spanning Tree: Enabled (BPDU Flooding: Disabled) Portfast BPDU Filtering: Disabled
Mode: rstp
CST Regional Root:  80:00:00:00:5E:00:53:01
Regional Root Path Cost: 2000

###### MST 0 Vlan Mapped: 3
ROOT ID
             Priority  32768
             Address   00:00:5E:00:53:01
             Cost      2000
             Port      49(0/49 )
             Hello Time: 2s Max Age: 20s Forward Delay: 15s

Interfaces

Name      State    Prio.Nbr  Cost      Sts           Role  RestrictedPort
--------- -------- --------- --------- ------------- ----- --------------
0/49      Enabled  128.49    2000      Forwarding    Root  No
3/1       Enabled  96.66     5000      Discarding    Altn  No
""",
    "show interfaces switchport trunk": """
Global Auto-Trunk Mode : Enabled

Intf      PVID  Allowed Vlans List   Auto-Trunk
--------- ----- -------------------- ----------
1/0/3     1     All                  Yes
1/0/15    10    10,20,30             No
                40-42
""",
    "show port-channel brief": """
Logical    Port-Channel    Link    Trap
Interface  Name            State   Flag     Type      Mbr Ports  Active Ports
---------- --------------- ------- -------- --------- ---------- ------------
lag 1      uplink          Up      Enabled  Dynamic   0/1,       0/1
                                                      0/2
lag 2      spare           Down    Enabled  Static
""",
    "show switch": """
     Management Standby   Preconfig     Plugged-in    Switch        Code
SW   Switch     Status    Model ID      Model ID      Status        Version
---  ---------- --------- ------------- ------------- ------------- -----------
1    Mgmt Sw              M4300-52G     M4300-52G     OK            12.0.19.24
2    Stack Mbr  Oper Stby M4300-52G     M4300-52G     OK            12.0.19.24
""",
    "show environment": """
Temp (C)....................................... 30
Temperature traps range: 0 to 90 degrees (Celsius)

Temperature Sensors:
Unit     Sensor  Description       Temp (C)    State           Max_Temp (C)
----     ------  ----------------  ----------  --------------  --------------
1        1       System            30          Normal          31

Fans:
Unit Fan Description    Type      Speed         Duty level    State
---- --- -------------- --------- ------------- ------------- --------------
1    1   FAN-1          Fixed     2500          25%           Operational
1    2   FAN-2          Fixed     2500          25%           Not operational

Power Modules:
Unit     Power supply  Description       Type          State
----     ------------  ----------------  ----------    --------------
1        1             PS-1              Fixed         Operational
1        2             AC-2              Removable     Not present
""",
    "show isdp neighbors": """
Capability Codes: R - Router, T - Trans Bridge, B - Source Route Bridge,
                  S - Switch, H - Host, I - IGMP, r - Repeater

Device ID                Intf      Holdtime  Capability Platform         Port ID
------------------------ --------- --------- ---------- ---------------- ---------
core-sw-01.example.com   0/49      150       S I        cisco WS-C3750X  GigabitEthernet1/0/24
""",
    "show lldp remote-device all": """
LLDP Remote Device Summary

Local
Interface RemID   Chassis ID            Port ID            System Name
--------- ------- --------------------  ------------------ ------------------
0/1       3       00:00:5E:00:53:10     Gi1/0/1            dist-sw-02.example.com
0/2
0/3       5       00:00:5E:00:53:20     00:00:5E:00:53:21
""",
    "show ip vrrp interface brief": (
        "Interface  VRID  IP Address       Mode     State\n"
        "---------- ----- ---------------- -------- --------\n"
        "vlan 10    10    192.0.2.1        Enable   Master\n"
        "vlan 20    20    198.51.100.1     Enable   backup\n"
    ),
    "show vrrp brief": (
        "Interface   VRID A-F  Pri AdvIntvl Pre Acc State  VR IP Address\n"
        "----------- ---- ---- --- -------- --- --- ------ -------------\n"
        "0/5         7    IPv6 100 200s     Y   Y   Backup 2001:db8::1\n"
    ),
    "show vlan brief": (
        "VLAN ID VLAN Name                        VLAN Type\n"
        "------- -------------------------------- -------------------\n"
        "1       default                          Default\n"
        "10      USERS                            Static\n"
        "11      LAB PRINTERS                     Static\n"
    ),
    "show poe port info all": """
                High    Max              Output  Output
                                                 Current Voltage
Intf    Power   Power   Class   Power    (mA)    (V)     Status           Fault
                (mW)                     (mW)                             Status
------  ------- ------- ------- -------  ------- ------- ---------------- --------
0/1     Yes     32000   Unknown 0        0       0       Searching        No Error
0/2     Yes     32000   4       4000     74      54      Delivering Power No Error
""",
    "show interfaces status err-disabled": (
        "Interface   Errdisable Reason  Auto-Recovery Time Left(sec)\n"
        "----------  -----------------  ------------------\n"
        "0/7         bpduguard          285\n"
    ),
}

NETGEAR_ITEMS = {
    "routes": {"192.0.2.0/24": "Connected via connected"},
    "neighbors": {"OSPF 198.51.100.1 / 192.0.2.9": "Full"},
    "interfaces": {"0/1": "up"},
    "stp": {"MST0 root": "32768 00:00:5e:00:53:01 via 0/49", "MST0 0/49": "Root FWD", "MST0 3/1": "Altn BLK"},
    "trunks": {
        "1/0/3": "trunking native 1 allowed 1-4093",
        "1/0/15": "trunking native 10 allowed 10,20,30,40-42",
    },
    "port_channels": {"lag 1": "SU Dynamic 0/1(P) 0/2(D)", "lag 2": "SD Static"},
    "stack": {"switch 1": "OK", "switch 2": "OK"},
    "environment": {
        "unit 1 fan FAN-1": "Operational",
        "unit 1 fan FAN-2": "Not operational",
        "unit 1 power PS-1": "Operational",
        "unit 1 power AC-2": "Not present",
    },
    "cdp_lldp": {
        "cdp 0/49": "core-sw-01 Gi1/0/24",
        "lldp 0/1": "dist-sw-02 Gi1/0/1",
        "lldp 0/3": "00:00:5e:00:53:20 00:00:5E:00:53:21",
    },
    "fhrp": {
        "vrrp vlan 10 10": "Master 192.0.2.1",
        "vrrp vlan 20 20": "Backup 198.51.100.1",
        "vrrp3 0/5 7 ipv6": "Backup 2001:db8::1",
    },
    "vlans": {"1": "default active", "10": "USERS active", "11": "LAB PRINTERS active"},
    "poe": {"0/1": "Searching Unknown", "0/2": "Delivering Power 4"},
    "err_disabled": {"0/7": "bpduguard"},
}
NETGEAR_REJECTED = "                        ^\n% Invalid input detected at '^' marker.\n"
NETGEAR_PER_VLAN = """
VLAN 10
  Spanning-tree enabled protocol rpvst
  RootID    Priority   32778
            Address    00:00:5E:00:53:02
            Cost       0
            Port       This switch is the root
            Hello Time 2 Sec Max Age 20 sec Forward Delay 15 sec
  BridgeID  Priority   32778 (priority 32768 sys-id-ext 10)
            Address    00:00:5E:00:53:02

Interface Role       Sts           Cost      Prio.Nbr
--------- ---------- ------------- --------- --------
1/0/1     Designated Forwarding    3000      128.1
1/0/3     Disabled   Disabled      3000      128.3
"""


def _netgear(**changed: str) -> dict:
    answers = {**NETGEAR_ANSWERS, **{command.replace("_", " "): text for command, text in changed.items()}}
    return ds.parse_state(NETGEAR, _read(answers))


def test_every_netgear_command_is_allowed_and_sent():
    allowed = get_driver(NETGEAR).show_commands
    sent = ds.first_commands(NETGEAR)
    assert {c for commands in allowed.state.values() for c in commands} <= set(sent)
    assert all(allowed.allows(command) for command in sent)
    assert set(sent) | {"show ip route"} == set(NETGEAR_ANSWERS)


def test_each_netgear_area_is_read():
    state = _netgear()
    assert {a: r["status"] for a, r in state.items()} == {a: "absent" if a == "modules" else "ok" for a in ds.AREAS}
    assert {a: state[a]["items"] for a in NETGEAR_ITEMS} == NETGEAR_ITEMS
    assert (state["mac"]["count"], state["arp"]["count"]) == (1, 1)


def test_netgear_empty_answers():
    state = ds.parse_state(NETGEAR, _read(dict.fromkeys(NETGEAR_ANSWERS, "")))
    # A switch always has ports and a route table: nothing of either is a failed read.
    assert {a for a, r in state.items() if r["status"] == "failed"} == {"routes", "interfaces"}
    assert state["modules"]["status"] == "absent"
    assert all(r["count"] == 0 for a, r in state.items() if r["status"] == "ok")


def test_netgear_rejected_commands_are_not_compared():
    state = ds.parse_state(NETGEAR, _read(dict.fromkeys(NETGEAR_ANSWERS, NETGEAR_REJECTED)))
    for area in ("modules", "mac", "arp", *(a for a in ds.UPGRADE_AREAS)):
        assert state[area]["status"] == "absent", area
    assert (state["routes"]["status"], state["interfaces"]["status"]) == ("failed", "failed")
    assert state["neighbors"]["items"] == {}


def test_netgear_vrrp_with_one_command_rejected():
    only_v2 = _netgear(show_vrrp_brief=NETGEAR_REJECTED)["fhrp"]["items"]
    assert list(only_v2) == ["vrrp vlan 10 10", "vrrp vlan 20 20"]
    only_v3 = _netgear(show_ip_vrrp_interface_brief=NETGEAR_REJECTED)["fhrp"]["items"]
    assert list(only_v3) == ["vrrp3 0/5 7 ipv6"]


def test_netgear_vrrp_state_spellings():
    newer = NETGEAR_ANSWERS["show ip vrrp interface brief"].replace("Master", "primary").replace("backup", "Backup")
    assert _netgear(**{"show_ip_vrrp_interface_brief": newer})["fhrp"] == _netgear()["fhrp"]


@pytest.mark.parametrize(
    ("command", "old", "new", "area", "lost"),
    [
        ("show spanning-tree active", "Forwarding    Root", "Discarding    Root", "stp", 1),
        ("show spanning-tree active", "49(0/49 )", "3(0/3 )", "stp", 1),
        ("show spanning-tree active", "Discarding    Altn", "Learning      Desg", "stp", 0),
        ("show interfaces switchport trunk", "40-42", "40-41", "trunks", 1),
        ("show interfaces switchport trunk", "1     All", "1     1-100", "trunks", 1),
        ("show port-channel brief", "Dynamic   0/1,       0/1", "Dynamic   0/1,", "port_channels", 1),
        ("show switch", "OK            12.0.19.24\n2", "Code Mismatch 12.0.19.24\n2", "stack", 1),
        ("show switch", "OK            12.0.19.24\n2", "Updating Code 12.0.19.24\n2", "stack", 0),
        ("show environment", "25%           Operational", "25%           Not operational", "environment", 1),
        ("show environment", "2500          25%", "9000          90%", "environment", 0),
        ("show isdp neighbors", "core-sw-01", "other-sw-09", "cdp_lldp", 1),
        ("show ip vrrp interface brief", "Enable   Master", "Enable   Initialize", "fhrp", 1),
        ("show ip vrrp interface brief", "Enable   Master", "Enable   Initialized", "fhrp", 1),
        ("show vrrp brief", "Backup 2001", "Initialize 2001", "fhrp", 1),
        ("show vrrp brief", "Backup 2001", "Initialized 2001", "fhrp", 1),
        ("show ip vrrp interface brief", "Enable   Master", "Enable   Init", "fhrp", 1),
        ("show ip vrrp interface brief", "Enable   Master", "Disable  Master", "fhrp", 1),
        ("show ip vrrp interface brief", "Enable   Master", "Enable   Backup", "fhrp", 0),
        ("show ip vrrp interface brief", "192.0.2.1 ", "192.0.2.3 ", "fhrp", 1),
        ("show vlan brief", "10      USERS ", "12      USERS ", "vlans", 1),
        ("show poe port info all", "Delivering Power", "Fault           ", "poe", 1),
        ("show poe port info all", "Delivering Power", "Searching       ", "poe", 0),
        ("show poe port info all", "74      54", "90      53", "poe", 0),
        ("show interfaces status err-disabled", "285\n", "12\n0/8         udld               9\n", "err_disabled", 1),
    ],
)
def test_netgear_losses_and_settling(command, old, new, area, lost):
    text = NETGEAR_ANSWERS[command]
    assert old in text
    rows = _rows(_netgear(), ds.parse_state(NETGEAR, _read({**NETGEAR_ANSWERS, command: text.replace(old, new, 1)})))
    assert rows[area]["lost"] == lost, rows[area]["items"]


def test_netgear_per_vlan_spanning_tree_is_read_after_the_vlan_list():
    from netcontrol.routes.state_captures import read_on_session

    active = "Spanning-tree enabled protocol rpvst\n"
    per_vlan = "show spanning-tree vlan 1,10-11"
    answers = {**NETGEAR_ANSWERS, "show spanning-tree active": active, per_vlan: NETGEAR_PER_VLAN}
    sent: list[str] = []

    class Conn:
        def send_command(self, command, **_):
            sent.append(command)
            return answers[command].replace("\n", "\r\n")

    outputs = read_on_session(Conn(), NETGEAR)
    assert sent[-1] == per_vlan
    assert ds.parse_state(NETGEAR, outputs)["stp"]["items"] == {
        "VLAN0010 root": "32778 00:00:5e:00:53:02 via -",
        "VLAN0010 1/0/1": "Desg FWD",
        "VLAN0010 1/0/3": "Dis DIS",
    }
    # Not under per-VLAN spanning tree, without the area, or without a VLAN list: not sent.
    assert ds.follow_up_commands(NETGEAR, _read(NETGEAR_ANSWERS)) == ("show ip route",)
    assert ds.follow_up_commands(NETGEAR, _read(answers), ("routes",)) == ("show ip route",)
    no_vlans = _read({**answers, "show vlan brief": NETGEAR_REJECTED})
    assert ds.follow_up_commands(NETGEAR, no_vlans) == ("show ip route",)


def test_a_long_netgear_vlan_list_is_split_into_allowed_commands():
    vlans = "".join(f"{n}  V{n}  Static\n" for n in range(2, 400, 2))
    outputs = _read({"show spanning-tree active": "Mode: rpvst\n", "show vlan brief": vlans})
    commands = ds.follow_up_commands(NETGEAR, outputs, ("stp",))
    assert len(commands) > 1 and all(get_driver(NETGEAR).show_commands.allows(c) for c in commands)
    assert ",".join(c.split()[-1] for c in commands) == ",".join(str(n) for n in range(2, 400, 2))


def test_a_netgear_state_stored_without_the_switching_areas_is_not_judged():
    new = _netgear()
    old = {a: (r if a in ds.BASE_AREAS else ds._area("absent")) for a, r in new.items()}
    rows = ds.compare_states(old, new)
    assert {r["result"] for r in rows if r["area"] in ds.UPGRADE_AREAS} == {"not_compared"}
    assert ds.judge(rows, ds.UPGRADE_STATE_RULE) == []


# ── Cisco NX-OS switching areas (all output invented) ────────────────────────

NXOS_REFUSED = "% Invalid command at '^' marker."

NXOS_OUTPUT = {
    "show spanning-tree root": (
        "                                        Root Hello Max Fwd\n"
        "Vlan                   Root ID          Cost  Time  Age Dly  Root Port\n"
        "---------------- -------------------- ------- ----- --- ---  ----------------\n"
        "VLAN0001          32769 0000.5e00.5301       0    2   20  15  This bridge is root\n"
        "VLAN0010          24586 0000.5e00.5302       4    2   20  15  port-channel1\n"
    ),
    "show spanning-tree": (
        "VLAN0010\n  Spanning tree enabled protocol rstp\n\n"
        "Interface        Role Sts Cost      Prio.Nbr Type\n"
        "---------------- ---- --- --------- -------- --------------------------------\n"
        "Po1              Root FWD 1         128.4096 (vPC peer-link) Network P2p\n"
        "Eth1/1           Desg FWD 4         128.1    P2p\n"
    ),
    "show interface trunk": (
        "--------------------------------------------------------------------------------\n"
        "Port          Native  Status        Port\n"
        "              Vlan                  Channel\n"
        "--------------------------------------------------------------------------------\n"
        "Eth1/1        1       trunking      --\n"
        "Eth1/47       1       trnk-bndl     Po1\n"
        "Po1           1       trunking      --\n\n"
        "--------------------------------------------------------------------------------\n"
        "Port          Vlans Allowed on Trunk\n"
        "--------------------------------------------------------------------------------\n"
        "Eth1/1        1-4094\nEth1/47       1,10\nPo1           1,10\n\n"
        "--------------------------------------------------------------------------------\n"
        "Port          Vlans Err-disabled on Trunk\n"
        "--------------------------------------------------------------------------------\n"
        "Eth1/1        none\n\n"
        "--------------------------------------------------------------------------------\n"
        "Port          STP Forwarding\n"
        "--------------------------------------------------------------------------------\n"
        "Eth1/1        1,10,\n              20\nEth1/47       none\nPo1           1,10\n"
    ),
    "show port-channel summary": (
        "Flags:  D - Down        P - Up in port-channel (members)\n"
        "--------------------------------------------------------------------------------\n"
        "Group Port-       Type     Protocol  Member Ports\n"
        "      Channel\n"
        "--------------------------------------------------------------------------------\n"
        "1     Po1(SU)     Eth      LACP      Eth1/47(P)   Eth1/48(P)\n"
    ),
    "show module": (
        "Mod Ports             Module-Type                       Model          Status\n"
        "--- ----- ------------------------------------- --------------------- ---------\n"
        "1    48   48x10G Ethernet Module                N9K-X9748            ok\n"
        "27   0    Supervisor Module                     N9K-SUP-A            active *\n"
        "28   0    Supervisor Module                     N9K-SUP-A            ha-standby\n\n"
        "Mod  Sw                       Hw    Slot\n"
        "---  ----------------------  ------ ----\n"
        "1    10.3(4)                  1.0    LC1\n\n"
        "Mod  Online Diag Status\n---  ------------------\n1    Pass\n\n"
        "Xbar Ports             Module-Type                       Model          Status\n"
        "---- ----- ------------------------------------- --------------------- ---------\n"
        "22   0    Fabric Module                         N9K-C9504-FM         ok\n"
    ),
    "show system redundancy status": (
        "Redundancy mode\n---------------\n      administrative:   HA\n         operational:   HA\n\n"
        "This supervisor (sup-1)\n-----------------------\n    Redundancy state:   Active\n"
        "    Supervisor state:   Active\n      Internal state:   Active with HA standby\n\n"
        "Other supervisor (sup-2)\n------------------------\n    Redundancy state:   Standby\n"
        "    Supervisor state:   HA standby\n      Internal state:   HA standby\n"
    ),
    "show vpc brief": (
        "vPC domain id                     : 10\n"
        "Peer status                       : peer adjacency formed ok\n"
        "vPC keep-alive status             : peer is alive\n"
        "Configuration consistency status  : success\n\n"
        "vPC Peer-link status\n---------------------------------------------------------------------\n"
        "id    Port   Status Active vlans\n--    ----   ------ ------------\n1     Po1    up     1,10\n\n"
        "vPC status\n----------------------------------------------------------------------------\n"
        "Id    Port          Status Consistency Reason                Active vlans\n"
        "--    ------------  ------ ----------- ------                ---------------\n"
        "50    Po50          up     success     success               1,10\n"
        "51    Po51          down*  success     success               -\n"
    ),
    "show environment": (
        "Fan:\n---------------------------------------------------------------------------\n"
        "Fan             Model                Hw     Direction       Status\n"
        "---------------------------------------------------------------------------\n"
        "Fan1(sys_fan1)  NXA-FAN-30CFM-F      --     front-to-back   Ok\n"
        "Fan2(sys_fan2)  NXA-FAN-30CFM-F      --     front-to-back   Not Ok\n"
        "Fan Zone Speed: Zone 1: 0x80\nFan Air Filter : Absent\n\n"
        "Power Supply:\nVoltage: 12 Volts\n"
        "PS  Model                Input       Output      Capacity    Status\n"
        "--  -------------------  ----------  ----------  ----------  ----------\n"
        "1   NXA-PAC-650W-PI         85 W        70 W       650 W     Ok\n"
        "2   NXA-PAC-650W-PI          0 W         0 W       650 W     Shutdown\n\n"
        "Power Usage Summary:\nPower Supply redundancy mode (configured)   PS-Redundant\n\n"
        "Temperature:\nModule   Sensor   MajorThresh  MinorThres  CurTemp  Status\n"
        "1        FRONT    70           42          30       Ok\n"
    ),
    "show cdp neighbors": (
        "Capability Codes: R - Router, T - Trans-Bridge, B - Source-Route-Bridge\n"
        "                  S - Switch, H - Host, I - IGMP, r - Repeater,\n\n"
        "Device-ID          Local Intrfce  Hldtme Capability  Platform      Port ID\n"
        "lab-nx-02(FDO00000001)\n"
        "                    Eth1/47        170    R S I s   N9K-C93180    Eth1/47\n\n"
        "Total entries displayed: 1\n"
    ),
    "show lldp neighbors": (
        "Capability codes:\n  (R) Router, (B) Bridge, (T) Telephone\n"
        "Device ID            Local Intf      Hold-time  Capability  Port ID\n"
        "lab-sw.example.com   Eth1/1          120        BR          Ethernet1/9\n"
        "Total entries displayed: 1\n"
    ),
    "show hsrp brief": (
        "*:IPv6 group   #:group belongs to a bundle\n"
        "                     P indicates configured to preempt.\n"
        " Interface   Grp  Prio P State    Active addr      Standby addr     Group addr\n"
        "  Vlan10      10   110  P Active   local            192.0.2.3        192.0.2.1       (conf)\n"
    ),
    "show vrrp": (
        "      Interface  VR IpAddress        Pri Time Pre State   VR IP addr\n"
        "---------------------------------------------------------------\n"
        "         Vlan20  20 192.0.2.2        100  1 s    Y  Master  192.0.2.129\n"
    ),
    "show vlan brief": (
        "VLAN Name                             Status    Ports\n"
        "---- -------------------------------- --------- -------------------------------\n"
        "10   users                            active    Po1, Eth1/1\n"
    ),
    "show power inline": (
        "Interface  Admin  Oper    Power   Device              Class  Max\n"
        "                          (Watts)\n"
        "Eth1/1     auto   on      15.4    IP Phone            3      30.0\n"
    ),
    "show interface status err-disabled": (
        "--------------------------------------------------------------------------------\n"
        "Port          Name               Status    Reason\n"
        "--------------------------------------------------------------------------------\n"
        "Eth1/5        link to the lab    down      BPDUGuard errDisable\n"
    ),
}

NXOS_ITEMS = {
    "stp": {
        "VLAN0001 root": "32769 0000.5e00.5301 via -",
        "VLAN0010 root": "24586 0000.5e00.5302 via port-channel1",
        "VLAN0010 Po1": "Root FWD",
        "VLAN0010 Eth1/1": "Desg FWD",
    },
    "trunks": {
        "Eth1/1": "trunking native 1 fwd 1,10,20",
        "Eth1/47": "trnk-bndl native 1 fwd none",
        "Po1": "trunking native 1 fwd 1,10",
    },
    "port_channels": {"Po1": "SU LACP Eth1/47(P) Eth1/48(P)"},
    "modules": {
        "slot 1": "N9K-X9748 ok",
        "slot 27": "N9K-SUP-A active",
        "slot 28": "N9K-SUP-A ha-standby",
        "xbar 22": "N9K-C9504-FM ok",
    },
    "stack": {
        "redundancy": "mode HA standby HA standby",
        "vpc peer": "peer adjacency formed ok, peer is alive",
        "vpc 50": "vpc up",
        "vpc 51": "vpc down",
    },
    "environment": {
        "fan Fan1(sys_fan1)": "ok",
        "fan Fan2(sys_fan2)": "not-ok",
        "PS 1": "ok",
        "PS 2": "shutdown",
    },
    "cdp_lldp": {"cdp Et1/47": "lab-nx-02 Et1/47", "lldp Et1/1": "lab-sw Et1/9"},
    "fhrp": {"hsrp Vlan10 10": "Active 192.0.2.1", "vrrp Vlan20 20": "Master 192.0.2.129"},
    "vlans": {"10": "users active"},
    "poe": {"Eth1/1": "on 3"},
    "err_disabled": {"Eth1/5": "bpduguard errdisable"},
}


def _nxos(area: str, text: str | None = None) -> dict:
    commands = get_driver("cisco_nxos").show_commands.state[area]
    outputs = {c: (NXOS_OUTPUT[c] if text is None else text, "") for c in commands}
    return ds.parse_state("cisco_nxos", outputs, (area,))[area]


@pytest.mark.parametrize("device_type", ["cisco_nxos", "cisco_nxos_ssh"])
def test_nxos_reads_every_area_with_allowed_commands(device_type):
    shown = get_driver(device_type).show_commands
    assert all(shown.allows(c) for c in ds.first_commands(device_type))
    assert set(NXOS_ITEMS) == set(ds.UPGRADE_AREAS)
    assert set(NXOS_OUTPUT) == {c for area in NXOS_ITEMS for c in shown.state[area]}


@pytest.mark.parametrize("area", NXOS_ITEMS)
def test_nxos_area_keeps_the_comparable_fields(area):
    assert _nxos(area) == {"status": "ok", "error": "", "count": len(NXOS_ITEMS[area]), "items": NXOS_ITEMS[area]}


@pytest.mark.parametrize("area", NXOS_ITEMS)
def test_nxos_area_with_an_empty_or_refused_answer(area):
    assert _nxos(area, "")["items"] == {}
    assert _nxos(area, NXOS_REFUSED)["status"] == "absent"


def test_nxos_module_with_a_blank_model_takes_no_word_of_its_type():
    text = (
        "Mod Ports             Module-Type                       Model          Status\n"
        "--- ----- ------------------------------------- --------------------- ---------\n"
        "1    0    Supervisor Module                                           ok\n"
        "2    48   Example module type filling the whole                       ok\n"
        "3    0    Module present                                              powered-dn\n"
        "4    48   48x10G Ethernet Module                N9K-X9748             ok\n"
    )
    items = ds.parse_state("cisco_nxos", {"show module": (text, "")}, ("modules",))["modules"]["items"]
    assert items == {"slot 1": "- ok", "slot 2": "- ok", "slot 3": "- powered-dn", "slot 4": "N9K-X9748 ok"}
    assert ds._worse("modules", items["slot 1"], "- powered-dn") is True
    assert ds._worse("modules", items["slot 1"], items["slot 1"]) is False
    # A capture stored with the type's word as the model still compares.
    assert ds._worse("modules", "Module ok", items["slot 1"]) is False


def test_nxos_single_supervisor_without_vpc_has_no_redundancy_item():
    single = (
        "Redundancy mode\n      administrative:   HA\n         operational:   None\n\n"
        "This supervisor (sup-1)\n    Supervisor state:   Active\n\n"
        "Other supervisor (sup-2)\n    Redundancy state:   Not present\n"
    )
    outputs = {"show system redundancy status": (single, ""), "show vpc brief": (NXOS_REFUSED, "")}
    assert ds.parse_state("cisco_nxos", outputs, ("stack",))["stack"]["items"] == {}


@pytest.mark.parametrize(
    ("area", "before", "after", "lost"),
    [
        ("trunks", "trunking native 1 fwd 1,10", "trunking native 1 fwd 1", True),
        ("trunks", "trunking native 1 fwd 1", "not-trunking native 1 fwd 1", True),
        ("trunks", "trunking native 1 fwd 1", "trunking native 9 fwd 1", True),
        ("trunks", "trunking native 1 fwd 1", "trunking native 1 fwd 1,10", False),
        ("modules", "N9K-SUP-A active", "N9K-SUP-A ha-standby", False),
        ("modules", "N9K-SC-A active", "N9K-SC-A standby", False),
        ("modules", "N9K-SC-A standby", "N9K-SC-A active", False),
        ("modules", "N9K-SC-A standby", "N9K-SC-A powered-dn", True),
        ("modules", "N9K-SC-A standby", None, True),
        ("modules", "N9K-X9748 ok", "N9K-X9748 powered-dn", True),
        ("modules", "N9K-X9748 ok", "N9K-X9748 initializing", False),
        ("stack", "mode HA standby HA standby", "mode None standby Offline", True),
        ("stack", "mode HA standby HA standby", None, True),
        ("stack", "mode HA standby HA standby", "mode HA standby HA synchronization in progress", False),
        ("stack", "peer adjacency formed ok, peer is alive", "peer link is down, peer is alive", True),
        ("stack", "vpc up", "vpc down", True),
        ("stack", "vpc down", "vpc up", False),
        ("environment", "ok", "not-ok", True),
        ("fhrp", "Active 192.0.2.1", "Initial 192.0.2.1", True),
    ],
)
def test_nxos_losses(area, before, after, lost):
    assert ds._worse(area, before, after) is lost


def test_nxos_err_disabled_keeps_a_port_whose_status_names_the_cause():
    text = (
        "Port          Name               Status    Reason\n"
        "Eth1/2        --                 linkFlapErr        linkFlapErrDisabled\n"
        "Eth1/3        uplink to the lab  linkFlapErr        linkFlapErrDisabled\n"
        "Po7           --                 err-disabled       BPDUGuard errDisable\n"
    )
    assert _nxos("err_disabled", text)["items"] == {
        "Eth1/2": "linkflaperrdisabled",
        "Eth1/3": "linkflaperrdisabled",
        "Po7": "bpduguard errdisable",
    }


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ("Eth1/2        --                 linkFlapErr linkFlapErrDisabled", "linkflaperrdisabled"),
        ("Eth1/2        uplink to the lab down BPDUGuard errDisable", "bpduguard errdisable"),
        ("Eth1/2        --                 err-disabled BPDUGuard errDisable", "bpduguard errdisable"),
        ("Eth1/2 link down to lab down BPDUGuard errDisable", "bpduguard errdisable"),
    ],
)
def test_nxos_err_disabled_reason_leaves_out_a_status_one_space_away(row, reason):
    assert _nxos("err_disabled", row + "\n")["items"] == {"Eth1/2": reason}


def test_nxos_per_module_power_does_not_overwrite_the_supplies():
    text = (
        "Power Supply:\nVoltage: 50 Volts\n"
        "1        N7K-AC-6.0KW            600 W       6000 W    Ok\n"
        "2        N7K-AC-6.0KW              0 W       6000 W    Shutdown\n"
        "Module   Model               Draw    Allocated    Status\n"
        "1        N7K-SUP2E           125 W       265 W    Powered-Up\n"
        "3        N7K-F348XP-25       300 W       450 W    Powered-Up\n"
    )
    assert _nxos("environment", text)["items"] == {"PS 1": "ok", "PS 2": "shutdown"}


def test_nxos_state_stored_with_five_areas_still_compares():
    stored = ds.parse_state("cisco_nxos", {}, ds.BASE_AREAS)
    now = ds.parse_state("cisco_nxos", {c: (t, "") for c, t in NXOS_OUTPUT.items()})
    rows = {row["area"]: row for row in ds.compare_states(stored, now)}
    assert rows["trunks"]["result"] == "not_compared"
    assert ds.judge([rows["trunks"]], ds.UPGRADE_STATE_RULE) == []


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
