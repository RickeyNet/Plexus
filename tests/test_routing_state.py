"""The routing state a backup path is worked out from
(``netcontrol/routing_state.py``, ``netcontrol/routes/routing_state_capture.py``):
the commands each platform is sent, what its answers are parsed into, what a
platform that cannot be read is recorded as, and how a capture is stored.

Every command output here is invented.
"""

from __future__ import annotations

import pytest
import routes.database as db
from netcontrol import routing_state as rs
from netcontrol.drivers import get_driver
from netcontrol.routes import routing_state_capture as capture


class _Session:
    """An open session that answers from a table; a command it has no
    answer for prints nothing, and one in ``fail`` times out."""

    def __init__(self, answers: dict[str, str], fail: tuple[str, ...] = ()) -> None:
        self.answers = answers
        self.fail = fail
        self.sent: list[str] = []

    def send_command(self, command: str, read_timeout: float = 0) -> str:
        self.sent.append(command)
        if command in self.fail:
            raise TimeoutError(command)
        return self.answers.get(command, "")


def _read(device_type: str, answers: dict[str, str], fail: tuple[str, ...] = ()) -> tuple[dict, list[str]]:
    session = _Session(answers, fail)
    outputs = capture.read_routing_state(session, device_type, 30)
    assert outputs is not None
    return rs.parse(device_type, outputs), session.sent


def _bgp_row(status: str, network: str, hop: str, metric: str, pref: str, weight: str, path: str) -> str:
    """One line of a BGP table, in the columns ``BGP_HEAD`` names."""
    return f"{status:<5}{network:<17}{hop:<20}{metric:>6} {pref:>6} {weight:>6} {path}"


BGP_HEAD = _bgp_row("", "Network", "Next Hop", "Metric", "LocPrf", "Weight", "Path")

# ── Cisco IOS / IOS-XE ───────────────────────────────────────────────────────

OSPF_BRIEF_HEAD = "Interface    PID   Area            IP Address/Mask    Cost  State Nbrs F/C\n"
OSPF_INTERFACES = OSPF_BRIEF_HEAD + """\
Gi0/0/0      1     0               198.51.100.1/24    10    DR    1/1
Lo0          1     0               192.0.2.1/32       1     LOOP  0/0
"""

OSPF_NEIGHBORS = """Neighbor ID     Pri   State           Dead Time   Address         Interface
192.0.2.2         1   FULL/BDR        00:00:33    198.51.100.2    GigabitEthernet0/0/0
192.0.2.4         0   FULL/  -        00:00:31    198.51.100.6    Serial0/1/0
"""

OSPF_PROCESS = "            OSPF Router with ID (192.0.2.1) (Process ID 1)\n\n"

OSPF_ROUTERS = (
    OSPF_PROCESS
    + """                Router Link States (Area 0)

  LS age: 512
  Options: (No TOS-capability, DC)
  LS Type: Router Links
  Link State ID: 192.0.2.1
  Advertising Router: 192.0.2.1
  LS Seq Number: 80000005
  Checksum: 0x1A2B
  Length: 60
  Area Border Router
  Number of Links: 3

    Link connected to: a Transit Network
     (Link ID) Designated Router address: 198.51.100.1
     (Link Data) Router Interface address: 198.51.100.1
      Number of MTID metrics: 0
       TOS 0 Metrics: 10

    Link connected to: another Router (point-to-point)
     (Link ID) Neighboring Router ID: 192.0.2.4
     (Link Data) Router Interface address: 198.51.100.5
      Number of MTID metrics: 0
       TOS 0 Metrics: 64

    Link connected to: a Stub Network
     (Link ID) Network/subnet number: 192.0.2.1
     (Link Data) Network Mask: 255.255.255.255
      Number of MTID metrics: 0
       TOS 0 Metrics: 1

  LS age: MAXAGE(3601)
  Options: (No TOS-capability, DC)
  LS Type: Router Links
  Link State ID: 192.0.2.99
  Advertising Router: 192.0.2.99
  Number of Links: 0
"""
)

OSPF_NETWORKS = (
    OSPF_PROCESS
    + """                Net Link States (Area 0)

  LS age: 100
  Options: (No TOS-capability, DC)
  LS Type: Network Links
  Link State ID: 198.51.100.1 (address of Designated Router)
  Advertising Router: 192.0.2.1
  LS Seq Number: 80000002
  Checksum: 0x3C4D
  Length: 32
  Network Mask: /24
        Attached Router: 192.0.2.2
        Attached Router: 192.0.2.1
"""
)

OSPF_SUMMARIES = (
    OSPF_PROCESS
    + """                Summary Net Link States (Area 0)

  LS age: 200
  Options: (No TOS-capability, DC, Upward)
  LS Type: Summary Links(Network)
  Link State ID: 203.0.113.0 (summary Network Number)
  Advertising Router: 192.0.2.3
  LS Seq Number: 80000001
  Checksum: 0x5E6F
  Length: 28
  Network Mask: /24
        MTID: 0         Metric: 20
"""
)

OSPF_EXTERNALS = (
    OSPF_PROCESS
    + """                Type-5 AS External Link States

  LS age: 300
  Options: (No TOS-capability, DC, Upward)
  LS Type: AS External Link
  Link State ID: 0.0.0.0 (External Network Number )
  Advertising Router: 192.0.2.9
  LS Seq Number: 80000003
  Checksum: 0x7A8B
  Length: 36
  Network Mask: /0
        Metric Type: 2 (Larger than any link state path)
        MTID: 0
        Metric: 1
        Forward Address: 0.0.0.0
        External Route Tag: 1
"""
)

BGP_SUMMARY = """BGP router identifier 192.0.2.1, local AS number 64496
BGP table version is 12, main routing table version 12
4 network entries using 992 bytes of memory
5 path entries using 680 bytes of memory

Neighbor        V           AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd
192.0.2.2       4        64496      50      51       12    0    0 00:40:00        2
198.51.100.1    4        64500     120     118       12    0    0 01:02:03        2
203.0.113.9     4        64510       0       0        1    0    0 never    Idle
"""

BGP_NEIGHBORS = """BGP neighbor is 192.0.2.2,  remote AS 64496, internal link
  BGP version 4, remote router ID 192.0.2.2
  BGP state = Established, up for 00:40:00
Local host: 192.0.2.1, Local port: 179
Foreign host: 192.0.2.2, Foreign port: 40112

BGP neighbor is 198.51.100.1,  remote AS 64500, external link
  BGP version 4, remote router ID 198.51.100.1
  BGP state = Established, up for 01:02:03
Local host: 198.51.100.2, Local port: 40211
Foreign host: 198.51.100.1, Foreign port: 179

BGP neighbor is 203.0.113.9,  remote AS 64510, external link
  BGP version 4, remote router ID 0.0.0.0
  BGP state = Idle
"""

BGP_TABLE = "\n".join(
    [
        "BGP table version is 12, local router ID is 192.0.2.1",
        "Status codes: s suppressed, d damped, h history, * valid, > best, i - internal,",
        "Origin codes: i - IGP, e - EGP, ? - incomplete",
        "",
        BGP_HEAD,
        _bgp_row(" *>", "0.0.0.0", "198.51.100.1", "0", "200", "0", "64500 i"),
        _bgp_row(" * i", "", "192.0.2.2", "0", "100", "0", "64501 i"),
        _bgp_row(" *>", "8.8.8.0/24", "198.51.100.1", "", "", "0", "64500 64999 i"),
        _bgp_row(" *>", "192.0.2.0/24", "0.0.0.0", "0", "", "32768", "i"),
        " *>i 198.51.100.128/25",
        _bgp_row("", "", "192.0.2.2", "0", "100", "0", "?"),
        "",
    ]
)

BGP_ADVERTISED = "\n".join(
    [
        "BGP table version is 12, local router ID is 192.0.2.1",
        "",
        BGP_HEAD,
        _bgp_row(" *>", "192.0.2.0/24", "0.0.0.0", "0", "", "32768", "i"),
        "",
        "Total number of prefixes 1",
    ]
)

HSRP = """Vlan20 - Group 20 (version 2)
  State is Active
    2 state changes, last state change 1w2d
  Virtual IP address is 192.0.2.1
  Active virtual MAC address is 0000.0c9f.f014 (MAC In Use)
  Hello time 3 sec, hold time 10 sec
  Preemption enabled
  Active router is local
  Standby router is 192.0.2.3, priority 100 (expires in 9.6 sec)
  Priority 110 (configured 110)
    Track object 1 state Up decrement 20
  Group name is "hsrp-Vl20-20" (default)
"""

VRRP = """Vlan30 - Group 30
  State is Master
  Virtual IP address is 192.0.2.129
  Virtual MAC address is 0000.5e00.011e
  Advertisement interval is 1.000 sec
  Preemption disabled
  Priority is 120
  Master Router is 192.0.2.130 (local), priority is 120
"""

ETHERCHANNEL = """Number of channel-groups in use: 1
Number of aggregators:           1

Group  Port-channel  Protocol    Ports
------+-------------+-----------+-----------------------------------------------
1      Po1(SU)         LACP      Te1/1(P)    Te1/2(D)
"""

STP_DETAIL = """ VLAN0020 is executing the rstp compatible Spanning Tree protocol
  Bridge Identifier has priority 32768, sysid 20, address 0000.5e00.5301
  Configured hello time 2, max age 20, forward delay 15, transmit hold-count 6
  Current root has priority 24596, address 0000.5e00.5302
  Root port is 49 (GigabitEthernet1/0/49), cost of root path is 4
  Topology change flag not set, detected flag not set

 Port 49 (GigabitEthernet1/0/49) of VLAN0020 is root forwarding
   Port path cost 4, Port priority 128, Port Identifier 128.49.
   Designated root has priority 24596, address 0000.5e00.5302

 Port 50 (GigabitEthernet1/0/50) of VLAN0020 is alternate blocking
   Port path cost 4, Port priority 128, Port Identifier 128.50.
   Bpdu filter is enabled

 Port 3 (GigabitEthernet1/0/3) of VLAN0020 is broken  (Root Inconsistent)
   Port path cost 19, Port priority 128, Port Identifier 128.3.
"""

STP_INCONSISTENT = """Name                 Interface                Inconsistency
-------------------- ------------------------ ------------------
VLAN0020             GigabitEthernet1/0/3     Root Inconsistent

Number of inconsistent ports (segments) in the system : 1
"""

ERR_DISABLED = """Port      Name               Status       Reason               Err-disabled Vlans
Gi1/0/7   uplink to lab      err-disabled bpduguard
"""

IOS_ANSWERS = {
    "show ip ospf interface brief": OSPF_INTERFACES,
    "show ip ospf neighbor": OSPF_NEIGHBORS,
    "show ip ospf database router": OSPF_ROUTERS,
    "show ip ospf database network": OSPF_NETWORKS,
    "show ip ospf database summary": OSPF_SUMMARIES,
    "show ip ospf database external": OSPF_EXTERNALS,
    "show bgp ipv4 unicast summary": BGP_SUMMARY,
    "show bgp ipv4 unicast neighbors": BGP_NEIGHBORS,
    "show bgp ipv4 unicast": BGP_TABLE,
    "show bgp ipv4 unicast neighbors 198.51.100.1 advertised-routes": BGP_ADVERTISED,
    "show standby": HSRP,
    "show vrrp": VRRP,
    "show etherchannel summary": ETHERCHANNEL,
    "show spanning-tree detail": STP_DETAIL,
    "show spanning-tree inconsistentports": STP_INCONSISTENT,
    "show interfaces status err-disabled": ERR_DISABLED,
}


@pytest.mark.parametrize("device_type", ["cisco_ios", "cisco_xe"])
def test_ios_is_sent_allow_listed_commands_only(device_type):
    _state, sent = _read(device_type, IOS_ANSWERS)
    allowed = get_driver(device_type).show_commands
    assert all(allowed.allows(command) for command in sent)
    assert len(sent) == len(set(sent))
    # The database is read because OSPF runs, the table because it is small,
    # and the advertised routes of the one established outside peer.
    assert {
        "show ip ospf database router",
        "show ip ospf database nssa-external",
        "show bgp ipv4 unicast",
        "show bgp ipv4 unicast neighbors 198.51.100.1 advertised-routes",
        "show spanning-tree inconsistentports",
    } <= set(sent)
    assert not any("203.0.113.9" in command or "192.0.2.2 advertised" in command for command in sent)


def test_ios_without_ospf_or_bgp_is_not_asked_for_their_tables():
    state, sent = _read("cisco_xe", {"show bgp ipv4 unicast summary": "% BGP not active\n"})
    assert not any("database" in command for command in sent)
    assert "show bgp ipv4 unicast" not in sent and "show bgp ipv4 unicast neighbors" not in sent
    assert state["ospf"]["status"] == "ok" and state["ospf"]["data"]["running"] is False
    assert state["bgp"]["status"] == "ok" and state["bgp"]["data"]["running"] is False
    assert state["gateway"]["data"] == {"groups": []}
    assert state["port_channel"]["data"] == {"channels": []}
    assert state["spanning_tree"]["data"]["running"] is False


def test_ios_ospf_database_interfaces_and_neighbors():
    state, _sent = _read("cisco_xe", IOS_ANSWERS)
    ospf = state["ospf"]
    assert (ospf["status"], ospf["truncated"]) == ("ok", False)
    data = ospf["data"]
    assert data["interfaces"][0] == {
        "name": "Gi0/0/0",
        "process": "1",
        "area": "0.0.0.0",
        "address": "198.51.100.1/24",
        "cost": 10,
        "state": "DR",
    }
    assert data["neighbors"] == [
        {"id": "192.0.2.2", "state": "FULL", "address": "198.51.100.2", "interface": "GigabitEthernet0/0/0"},
        {"id": "192.0.2.4", "state": "FULL", "address": "198.51.100.6", "interface": "Serial0/1/0"},
    ]
    (process,) = data["processes"]
    assert (process["process"], process["router_id"]) == ("1", "192.0.2.1")
    area = process["areas"]["0.0.0.0"]
    # The entry that has aged out is not a router of the area.
    (router,) = area["routers"]
    assert (router["id"], router["abr"], router["asbr"]) == ("192.0.2.1", True, False)
    assert router["links"] == [
        {"type": "transit", "id": "198.51.100.1", "data": "198.51.100.1", "metric": 10},
        {"type": "point-to-point", "id": "192.0.2.4", "data": "198.51.100.5", "metric": 64},
        {"type": "stub", "id": "192.0.2.1", "data": "255.255.255.255", "metric": 1},
    ]
    assert area["networks"] == [
        {
            "id": "198.51.100.1",
            "adv_router": "192.0.2.1",
            "prefix": "198.51.100.0/24",
            "attached": ["192.0.2.1", "192.0.2.2"],
        }
    ]
    assert area["summaries"] == [
        {"id": "203.0.113.0", "adv_router": "192.0.2.3", "prefix": "203.0.113.0/24", "metric": 20}
    ]
    assert process["externals"] == [
        {
            "id": "0.0.0.0",
            "adv_router": "192.0.2.9",
            "prefix": "0.0.0.0/0",
            "metric": 1,
            "metric_type": 2,
            "forward": "0.0.0.0",
        }
    ]


def test_ios_bgp_keeps_every_path_of_the_prefixes_that_matter():
    state, _sent = _read("cisco_xe", IOS_ANSWERS)
    bgp = state["bgp"]
    assert (bgp["status"], bgp["truncated"]) == ("ok", False)
    data = bgp["data"]
    assert (data["router_id"], data["local_as"]) == ("192.0.2.1", "64496")
    sessions = {row["peer"]: row for row in data["sessions"]}
    assert sessions["198.51.100.1"] == {
        "peer": "198.51.100.1",
        "remote_as": "64500",
        "state": "Established",
        "established": True,
        "external": True,
        "update_source": "",
        "local_address": "198.51.100.2",
    }
    assert (sessions["192.0.2.2"]["external"], sessions["192.0.2.2"]["local_address"]) == (False, "192.0.2.1")
    assert (sessions["203.0.113.9"]["state"], sessions["203.0.113.9"]["established"]) == ("Idle", False)
    table = data["table"]
    assert (table["read"], table["prefixes_seen"]) == (True, 4)
    # The internet prefix is not stored; both paths of the default route are.
    assert [(path["prefix"], path["next_hop"], path["best"]) for path in table["paths"]] == [
        ("0.0.0.0/0", "198.51.100.1", True),
        ("0.0.0.0/0", "192.0.2.2", False),
        ("192.0.2.0/24", "0.0.0.0", True),
        ("198.51.100.128/25", "192.0.2.2", True),
    ]
    assert table["paths"][0] == {
        "prefix": "0.0.0.0/0",
        "next_hop": "198.51.100.1",
        "metric": 0,
        "local_pref": 200,
        "weight": 0,
        "as_path": "64500",
        "origin": "i",
        "status": "*>",
        "valid": True,
        "best": True,
        "internal": False,
    }
    second, own, wrapped = table["paths"][1:]
    assert (second["local_pref"], second["as_path"], second["internal"]) == (100, "64501", True)
    assert (own["metric"], own["local_pref"], own["weight"], own["as_path"]) == (0, None, 32768, "")
    assert (wrapped["internal"], wrapped["origin"], wrapped["local_pref"]) == (True, "?", 100)
    assert data["advertised"] == {"198.51.100.1": {"read": True, "prefixes": ["192.0.2.0/24"]}}


def test_a_bgp_table_too_large_to_read_is_not_read_and_says_so():
    big = BGP_SUMMARY.replace("4 network entries", f"{rs.BGP_READ_LIMIT + 1} network entries")
    state, sent = _read("cisco_xe", {**IOS_ANSWERS, "show bgp ipv4 unicast summary": big})
    assert "show bgp ipv4 unicast" not in sent
    assert not any("advertised-routes" in command for command in sent)
    bgp = state["bgp"]
    assert (bgp["status"], bgp["truncated"]) == ("ok", True)
    assert bgp["data"]["table"]["read"] is False and bgp["data"]["table"]["paths"] == []
    assert len(bgp["data"]["sessions"]) == 3


def test_ios_gateway_groups_with_priority_preempt_and_tracking():
    state, _sent = _read("cisco_xe", IOS_ANSWERS)
    assert state["gateway"]["status"] == "ok"
    assert state["gateway"]["data"]["groups"] == [
        {
            "protocol": "hsrp",
            "interface": "Vlan20",
            "group": "20",
            "state": "Active",
            "virtual_ip": "192.0.2.1",
            "priority": 110,
            "preempt": True,
            "tracking": [{"kind": "object", "name": "1", "state": "Up", "decrement": 20}],
        },
        {
            "protocol": "vrrp",
            "interface": "Vlan30",
            "group": "30",
            "state": "Master",
            "virtual_ip": "192.0.2.129",
            "priority": 120,
            "preempt": False,
            "tracking": [],
        },
    ]


def test_ios_port_channel_members_and_spanning_tree():
    state, _sent = _read("cisco_xe", IOS_ANSWERS)
    assert state["port_channel"]["data"]["channels"] == [
        {
            "name": "Po1",
            "flags": "SU",
            "protocol": "LACP",
            "up": True,
            "members": [
                {"port": "Te1/1", "flag": "P", "bundled": True},
                {"port": "Te1/2", "flag": "D", "bundled": False},
            ],
        }
    ]
    tree = state["spanning_tree"]["data"]
    (instance,) = tree["instances"]
    assert {key: instance[key] for key in ("name", "mode", "priority", "address", "is_root")} == {
        "name": "VLAN0020",
        "mode": "rstp",
        "priority": 32788,
        "address": "0000.5e00.5301",
        "is_root": False,
    }
    assert (instance["root_priority"], instance["root_address"]) == (24596, "0000.5e00.5302")
    assert instance["ports"] == [
        {
            "port": "GigabitEthernet1/0/49",
            "role": "root",
            "state": "forwarding",
            "inconsistent": "",
            "cost": 4,
            "priority": 128,
            "bpdu_filter": False,
        },
        {
            "port": "GigabitEthernet1/0/50",
            "role": "alternate",
            "state": "blocking",
            "inconsistent": "",
            "cost": 4,
            "priority": 128,
            "bpdu_filter": True,
        },
        {
            "port": "GigabitEthernet1/0/3",
            "role": "",
            "state": "broken",
            "inconsistent": "Root Inconsistent",
            "cost": 19,
            "priority": 128,
            "bpdu_filter": False,
        },
    ]
    assert tree["inconsistent"] == [
        {"instance": "VLAN0020", "port": "GigabitEthernet1/0/3", "reason": "Root Inconsistent"}
    ]
    assert tree["err_disabled"] == {"Gi1/0/7": "bpduguard"}
    # A router is not a firewall pair: not read, so not known.
    assert state["pair"] == {"status": "unknown", "reason": rs.NOT_ON_PLATFORM, "truncated": False, "data": {}}


# ── Fortinet FortiOS ─────────────────────────────────────────────────────────

FORTIOS_OSPF_INTERFACES = """port1 is up, line protocol is up
  Internet Address 198.51.100.1/24, Area 0.0.0.0, MTU 1500
  Process ID 0, VRF 0, Router ID 192.0.2.1, Network Type BROADCAST, Cost: 10
  Transmit Delay is 1 sec, State DR, Priority 1
port2 is down, line protocol is down
  OSPF not enabled on this interface
"""

FORTIOS_OSPF_NEIGHBORS = """OSPF process 0, VRF 0:
Neighbor ID     Pri   State           Dead Time   Address         Interface
192.0.2.2         1   Full/Backup     00:00:38    198.51.100.2    port1
"""

FORTIOS_OSPF_ROUTERS = """       OSPF Router with ID (192.0.2.1)

                Router Link States (Area 0.0.0.0)

  LS age: 120
  Options: 0x2  : *|-|-|-|-|-|E|-
  LS Flags: 0x3
  Flags: 0x2 : ASBR
  LS Type: router-LSA
  Link State ID: 192.0.2.1
  Advertising Router: 192.0.2.1
  LS Seq Number: 80000004
  Checksum: 0x5e6f
  Length: 36
   Number of Links: 1

    Link connected to: a Transit Network
     (Link ID) Designated Router address: 198.51.100.1
     (Link Data) Router Interface address: 198.51.100.1
      Number of TOS metrics: 0
       TOS 0 Metric: 10
"""

FORTIOS_BGP_SUMMARY = """BGP router identifier 192.0.2.1, local AS number 64496
BGP table version is 5
2 BGP AS-PATH entries
0 BGP community entries

Neighbor        V         AS MsgRcvd MsgSent   TblVer  InQ OutQ Up/Down  State/PfxRcd
198.51.100.1    4      64500     120     118        5    0    0 01:02:03        1

Total number of neighbors 1
"""

FORTIOS_BGP_NEIGHBORS = """BGP neighbor is 198.51.100.1, remote AS 64500, local AS 64496, external link
  BGP version 4, remote router ID 198.51.100.1
  BGP state = Established, up for 01:02:03
  Update source is port1
Local host: 198.51.100.2, Local port: 179
"""

FORTIOS_BGP_TABLE = "\n".join(
    [
        "BGP table version is 5, local router ID is 192.0.2.1",
        "Status codes: s suppressed, d damped, h history, * valid, > best, i - internal",
        "",
        BGP_HEAD,
        _bgp_row("*>", "0.0.0.0/0", "198.51.100.1", "0", "", "0", "64500 i"),
        "",
        "Total number of prefixes 1",
    ]
)

FORTIOS_HA = """HA Health Status: OK
Model: FortiGate-100F
Mode: HA A-P
Group: 0
Debug: 0
Cluster Uptime: 10 days 1:2:3
Primary selected using:
    <2026/01/01 00:00:00> FG100FTK00000001 is selected as the primary because it has the largest value of uptime.
ses_pickup: enable, ses_pickup_delay=disable
override: disable
Configuration Status:
    FG100FTK00000001(updated 3 seconds ago): in-sync
    FG100FTK00000002(updated 2 seconds ago): in-sync
System Usage stats:
    FG100FTK00000001(updated 3 seconds ago):
        sessions=12, average-cpu-user/nice/system/idle=0%/0%/0%/100%, memory=30%
MONDEV stats:
    FG100FTK00000001(updated 3 seconds ago):
        port1: physical/1000auto, up, rx-bytes/packets/dropped/errors=100/10/0/0, tx=100/10/0/0
    FG100FTK00000002(updated 2 seconds ago):
        port1: physical/1000auto, down, rx-bytes/packets/dropped/errors=0/0/0/0, tx=0/0/0/0
Primary     : fw-01a          , FG100FTK00000001, HA cluster index = 0
Secondary   : fw-01b          , FG100FTK00000002, HA cluster index = 1
number of vcluster: 1
vcluster 1: work 169.254.0.1
Primary: FG100FTK00000001, HA operating index = 0
Secondary: FG100FTK00000002, HA operating index = 1
"""

FORTIOS_ANSWERS = {
    "get router info ospf interface": FORTIOS_OSPF_INTERFACES,
    "get router info ospf neighbor": FORTIOS_OSPF_NEIGHBORS,
    "get router info ospf database router lsa": FORTIOS_OSPF_ROUTERS,
    "get router info bgp summary": FORTIOS_BGP_SUMMARY,
    "get router info bgp neighbors": FORTIOS_BGP_NEIGHBORS,
    "get router info bgp network": FORTIOS_BGP_TABLE,
    "get system ha status": FORTIOS_HA,
}


def test_fortios_routing_state_and_firewall_pair():
    state, sent = _read("fortinet", FORTIOS_ANSWERS)
    allowed = get_driver("fortinet").show_commands
    assert all(allowed.allows(command) for command in sent)
    assert "get router info ospf database network lsa" in sent

    ospf = state["ospf"]["data"]
    assert ospf["interfaces"] == [
        {"name": "port1", "process": "0", "area": "0.0.0.0", "address": "198.51.100.1/24", "cost": 10, "state": "DR"}
    ]
    assert ospf["neighbors"] == [{"id": "192.0.2.2", "state": "FULL", "address": "198.51.100.2", "interface": "port1"}]
    (router,) = ospf["processes"][0]["areas"]["0.0.0.0"]["routers"]
    assert (router["abr"], router["asbr"]) == (False, True)
    assert router["links"] == [{"type": "transit", "id": "198.51.100.1", "data": "198.51.100.1", "metric": 10}]

    bgp = state["bgp"]["data"]
    (session,) = bgp["sessions"]
    assert (session["external"], session["update_source"], session["local_address"]) == (
        True,
        "port1",
        "198.51.100.2",
    )
    assert [(path["prefix"], path["next_hop"], path["as_path"]) for path in bgp["table"]["paths"]] == [
        ("0.0.0.0/0", "198.51.100.1", "64500")
    ]

    assert state["pair"]["status"] == "ok"
    assert state["pair"]["data"] == {
        "paired": True,
        "mode": "active-passive",
        "health": "OK",
        "units": [
            {"name": "fw-01a", "serial": "FG100FTK00000001", "role": "primary", "in_sync": True},
            {"name": "fw-01b", "serial": "FG100FTK00000002", "role": "secondary", "in_sync": True},
        ],
        "standby_ready": True,
        "in_sync": True,
        "monitored": [
            {"unit": "FG100FTK00000001", "interface": "port1", "up": True},
            {"unit": "FG100FTK00000002", "interface": "port1", "up": False},
        ],
    }
    # FortiOS has no reader for these: recorded as not known, never as "none".
    for kind in ("gateway", "port_channel", "spanning_tree"):
        assert state[kind] == {"status": "unknown", "reason": rs.NOT_ON_PLATFORM, "truncated": False, "data": {}}


def test_fortios_pair_out_of_sync_and_standalone():
    apart = FORTIOS_HA.replace(
        "FG100FTK00000002(updated 2 seconds ago): in-sync", "FG100FTK00000002(updated 2 seconds ago): out-of-sync"
    )
    state, _sent = _read("fortinet", {"get system ha status": apart})
    assert state["pair"]["data"]["in_sync"] is False
    assert state["pair"]["data"]["units"][1]["in_sync"] is False

    alone = "HA Health Status: OK\nModel: FortiGate-100F\nMode: Standalone\nGroup: 0\n"
    state, _sent = _read("fortinet", {"get system ha status": alone})
    assert state["pair"]["status"] == "ok"
    assert (state["pair"]["data"]["paired"], state["pair"]["data"]["standby_ready"]) == (False, False)


def test_a_refused_or_unreadable_answer_is_unknown_not_empty():
    refused = "Unknown action 0\nCommand fail. Return code -1\n"
    state, _sent = _read(
        "fortinet",
        {
            "get system ha status": "something else entirely\n",
            "get router info bgp summary": refused,
            "get router info ospf interface": refused,
        },
    )
    assert state["pair"]["status"] == "unknown" and "not recognised" in state["pair"]["reason"]
    assert state["bgp"]["status"] == "unknown" and "refused" in state["bgp"]["reason"]
    assert state["ospf"]["status"] == "unknown" and "refused" in state["ospf"]["reason"]

    state, _sent = _read("cisco_xe", {"show spanning-tree detail": "a layout nobody has seen\n"})
    assert state["spanning_tree"]["status"] == "unknown"
    assert state["spanning_tree"]["data"] == {}


@pytest.mark.parametrize(
    ("kind", "command"),
    [
        ("gateway", "show standby"),
        ("gateway", "show vrrp"),
        ("spanning_tree", "show spanning-tree detail"),
        ("spanning_tree", "show spanning-tree inconsistentports"),
    ],
)
@pytest.mark.parametrize("answer", ["% Invalid input detected at '^' marker.\n", "Command authorization failed.\n"])
def test_ios_denied_command_makes_the_whole_kind_unknown(kind, command, answer):
    # A valid answer to the companion command does not make the capture complete.
    state, _sent = _read("cisco_xe", {**IOS_ANSWERS, command: answer})
    assert (state[kind]["status"], state[kind]["data"]) == ("unknown", {})
    assert command in state[kind]["reason"]


@pytest.mark.parametrize(
    ("kind", "command", "answer", "word"),
    [
        ("ospf", "show ip ospf interface brief", "% Invalid input detected at '^' marker.\n", "refused"),
        ("ospf", "show ip ospf interface brief", "Command authorization failed.\n", "not recognised"),
        (
            "ospf",
            "show ip ospf interface brief",
            OSPF_BRIEF_HEAD + "Tu0 1 0 Unnumbered Lo0 1000 P2P 1/1\n",
            "not recognised",
        ),
        (
            "ospf",
            "show ip ospf interface brief",
            "Interface  Process  Zone  Address\nGi0/0/0  one  0  n/a\n",
            "not recognised",
        ),
        ("bgp", "show bgp ipv4 unicast summary", "% Invalid input detected at '^' marker.\n", "refused"),
        ("bgp", "show bgp ipv4 unicast summary", "Command authorization failed.\n", "not recognised"),
        ("bgp", "show bgp ipv4 unicast summary", "Router 192.0.2.1 speaks to 2 peers\n", "not recognised"),
    ],
)
def test_on_ios_an_answer_that_is_not_understood_is_not_a_protocol_that_does_not_run(kind, command, answer, word):
    state, sent = _read("cisco_xe", {command: answer})
    assert (state[kind]["status"], state[kind]["data"]) == ("unknown", {})
    assert word in state[kind]["reason"] and command in state[kind]["reason"]
    # Nothing more is asked of a protocol whose first answer was not read.
    assert not any("database" in sent_command for sent_command in sent)
    assert "show bgp ipv4 unicast" not in sent


@pytest.mark.parametrize(
    ("kind", "command", "answer"),
    [
        ("ospf", "show ip ospf interface brief", ""),
        ("ospf", "show ip ospf interface brief", "%OSPF: No router process is configured\n"),
        ("ospf", "show ip ospf interface brief", OSPF_BRIEF_HEAD),
        ("ospf", "show ip ospf interface brief", OSPF_BRIEF_HEAD + " \t\n"),
        ("bgp", "show bgp ipv4 unicast summary", ""),
        ("bgp", "show bgp ipv4 unicast summary", "% BGP not active\n"),
    ],
)
def test_on_ios_only_an_empty_answer_or_the_devices_own_word_means_not_running(kind, command, answer):
    state, _sent = _read("cisco_xe", {command: answer})
    assert state[kind]["status"] == "ok" and state[kind]["data"]["running"] is False


# ── Arista EOS and Aruba AOS-CX ──────────────────────────────────────────────

EOS_ANSWERS = {
    "show vrrp brief": """Interface   Id  Ver  Pri Time  State   VR IP addresses
Vlan10      10  2    100 3609  Master  192.0.2.1
Vlan20      20  2    90  3609  Backup  198.51.100.1
""",
    "show ip virtual-router": """IP virtual router is configured with MAC address: 001c.7300.0099
MAC address advertisement interval: 30 seconds

Interface       Vrf           Virtual IP Address       Protocol       State
--------------- ------------- ------------------------ -------------- ------
Vl30            default       203.0.113.1              U              active
""",
    "show port-channel dense": """                 Flags
------------------------ -------------------------
  U - In Use               D - Down
  P - bundled in Po        s - suspended

Number of channels in use: 2

   Port-Channel       Protocol    Ports
------------------ -------------- -------------------------
   Po1(U)             LACP(a)     Et49(PG+) Et50(PG+)
   Po2(D)             Static      Et3(D)
""",
}


def test_eos_gateway_groups_virtual_router_and_port_channels():
    state, sent = _read("arista_eos", EOS_ANSWERS)
    assert sorted(sent) == ["show ip virtual-router", "show port-channel dense", "show vrrp brief"]
    assert all(get_driver("arista_eos").show_commands.allows(command) for command in sent)
    groups = state["gateway"]["data"]["groups"]
    assert [(g["protocol"], g["interface"], g["group"], g["state"], g["virtual_ip"]) for g in groups] == [
        ("vrrp", "Vlan10", "10", "Master", "192.0.2.1"),
        ("vrrp", "Vlan20", "20", "Backup", "198.51.100.1"),
        ("varp", "Vl30", "", "Active", "203.0.113.1"),
    ]
    # The brief table is read for state only: these are not collected.
    assert {(g["priority"], g["preempt"], g["tracking"]) for g in groups} == {(None, None, None)}
    assert state["port_channel"]["data"]["channels"] == [
        {
            "name": "Po1",
            "flags": "U",
            "protocol": "LACP",
            "up": True,
            "members": [
                {"port": "Et49", "flag": "P", "bundled": True},
                {"port": "Et50", "flag": "P", "bundled": True},
            ],
        },
        {
            "name": "Po2",
            "flags": "D",
            "protocol": "Static",
            "up": False,
            "members": [{"port": "Et3", "flag": "D", "bundled": False}],
        },
    ]
    for kind in ("ospf", "bgp", "spanning_tree", "pair"):
        assert (state[kind]["status"], state[kind]["reason"]) == ("unknown", rs.NOT_ON_PLATFORM)


AOSCX_ANSWERS = {
    "show vrrp brief": """Interface  Grp  A-F   Pri  Time  Own  Pre  State   Master addr/Group addr
vlan10     1    IPv4  100  3609  N    Y    Master  192.0.2.254
vlan20     2    IPv4  90   3648  N    N    Backup  198.51.100.254
""",
    "show lacp interfaces": """State abbreviations :
A - Active        P - Passive      F - Aggregable I - Individual

Actor details of all interfaces:
----------------------------------------------------------------------
Intf       Aggregate  Port  Port   State    System-ID         System Aggr Forwarding
           name       id    Pri                               Pri    Key  State
----------------------------------------------------------------------
1/1/49     lag1       49    1      ALFNCD   00:00:5e:00:53:20 65534  1    up
1/1/50     lag1       50    1      ALFOE    00:00:5e:00:53:20 65534  1    lacp-block

Partner details of all interfaces:
----------------------------------------------------------------------
1/1/49     lag1       49    1      PLFNCD   00:00:5e:00:53:10 65534  1
""",
}


def test_aoscx_gateway_groups_with_priority_and_port_channels():
    state, sent = _read("aruba_aoscx", AOSCX_ANSWERS)
    assert sorted(sent) == ["show lacp interfaces", "show vrrp brief"]
    assert state["gateway"]["data"]["groups"] == [
        {
            "protocol": "vrrp",
            "interface": "vlan10",
            "group": "1",
            "state": "Master",
            "virtual_ip": "192.0.2.254",
            "priority": 100,
            "preempt": True,
            "tracking": None,
        },
        {
            "protocol": "vrrp",
            "interface": "vlan20",
            "group": "2",
            "state": "Backup",
            "virtual_ip": "198.51.100.254",
            "priority": 90,
            "preempt": False,
            "tracking": None,
        },
    ]
    assert state["port_channel"]["data"]["channels"] == [
        {
            "name": "lag1",
            "flags": "U",
            "protocol": "LACP",
            "up": True,
            "members": [
                {"port": "1/1/49", "flag": "P", "bundled": True},
                {"port": "1/1/50", "flag": "D", "bundled": False},
            ],
        }
    ]
    for kind in ("ospf", "bgp", "spanning_tree", "pair"):
        assert state[kind]["status"] == "unknown"


# ── A platform that cannot be read, and a device that does not answer ────────


@pytest.mark.parametrize("device_type", ["paloalto_panos", "linux", "", None])
def test_a_platform_with_no_reader_is_sent_nothing_and_recorded_as_unknown(device_type):
    state, sent = _read(device_type, {})
    assert sent == []
    assert set(state) == set(rs.KINDS)
    for record in state.values():
        assert record == {"status": "unknown", "reason": rs.NOT_ON_PLATFORM, "truncated": False, "data": {}}


def test_a_read_that_fails_stores_nothing_for_its_kind_and_stops_the_session():
    state, sent = _read("cisco_xe", IOS_ANSWERS, fail=("show standby",))
    # Nothing is sent on a session that is mid answer.
    assert sent[-1] == "show standby"
    assert state["gateway"] is None
    # What was read whole before it is still parsed.
    assert state["ospf"] is None  # its database was due after the failure
    first = rs.next_commands("cisco_xe", {})
    assert first.index("show ip ospf interface brief") < first.index("show standby")


def test_the_budget_and_the_size_limit_bound_a_read():
    session = _Session(IOS_ANSWERS)
    # Too little time to start: nothing asked, and nothing to store (None,
    # not the empty read of a platform with nothing to read).
    assert capture.read_routing_state(session, "cisco_xe", 30, budget_seconds=1) is None
    assert session.sent == []
    assert capture.read_routing_state(_Session({}), "paloalto_panos", 30, budget_seconds=1) is None
    assert capture.read_routing_state(_Session({}), "paloalto_panos", 30) == {}

    session = _Session(IOS_ANSWERS)
    outputs = capture.read_routing_state(session, "cisco_xe", 30, max_chars=1)
    assert outputs is not None
    assert session.sent == ["show ip ospf interface brief"]
    assert all(error == "NotRead" for command, (_text, error) in outputs.items() if command not in session.sent)
    assert rs.parse("cisco_xe", outputs)["bgp"] is None


def test_equal_states_share_a_hash_and_ages_do_not_change_it():
    first, _sent = _read("cisco_xe", IOS_ANSWERS)
    later = {
        **IOS_ANSWERS,
        "show ip ospf neighbor": OSPF_NEIGHBORS.replace("00:00:33", "00:00:39"),
        "show ip ospf database router": OSPF_ROUTERS.replace("LS age: 512", "LS age: 1024"),
        "show bgp ipv4 unicast summary": BGP_SUMMARY.replace("01:02:03", "01:07:44").replace(
            "120     118", "131     129"
        ),
    }
    second, _sent = _read("cisco_xe", later)
    for kind in rs.KINDS:
        assert rs.state_hash(first[kind]) == rs.state_hash(second[kind]), kind
    moved, _sent = _read(
        "cisco_xe", {**IOS_ANSWERS, "show standby": HSRP.replace("State is Active", "State is Standby")}
    )
    assert rs.state_hash(moved["gateway"]) != rs.state_hash(first["gateway"])
    assert rs.state_hash(moved["ospf"]) == rs.state_hash(first["ospf"])


# ── Storage ──────────────────────────────────────────────────────────────────


async def _host(name: str, device_type: str) -> dict:
    await db.init_db()
    group = await db.create_group(f"{name}-group")
    return await db.get_host(await db.add_host(group, name, "192.0.2.250", device_type))


def _outputs(device_type: str, answers: dict[str, str]) -> dict:
    return capture.read_routing_state(_Session(answers), device_type, 30) or {}


async def test_a_capture_is_stored_once_and_again_only_when_it_changed():
    host = await _host("dist-sw-01", "cisco_xe")
    first = await capture.store_routing_state(host["id"], "cisco_xe", _outputs("cisco_xe", IOS_ANSWERS))
    assert first == dict.fromkeys(rs.KINDS, "written")
    latest = await db.get_latest_routing_state(host["id"])
    assert set(latest) == set(rs.KINDS)
    assert (latest["pair"]["status"], latest["pair"]["reason"]) == ("unknown", rs.NOT_ON_PLATFORM)
    assert latest["gateway"]["status"] == "ok" and '"virtual_ip":"192.0.2.1"' in latest["gateway"]["state_json"]

    again = await capture.store_routing_state(host["id"], "cisco_xe", _outputs("cisco_xe", IOS_ANSWERS))
    assert again == dict.fromkeys(rs.KINDS, "unchanged")
    assert {kind: row["id"] for kind, row in (await db.get_latest_routing_state(host["id"])).items()} == {
        kind: row["id"] for kind, row in latest.items()
    }

    moved = {**IOS_ANSWERS, "show standby": HSRP.replace("State is Active", "State is Standby")}
    changed = await capture.store_routing_state(host["id"], "cisco_xe", _outputs("cisco_xe", moved))
    assert changed == {**dict.fromkeys(rs.KINDS, "unchanged"), "gateway": "written"}
    newest = await db.get_latest_routing_state(host["id"])
    assert newest["gateway"]["id"] > latest["gateway"]["id"]
    assert '"state":"Standby"' in newest["gateway"]["state_json"]


async def test_a_read_that_failed_keeps_the_last_capture():
    host = await _host("dist-sw-02", "cisco_xe")
    await capture.store_routing_state(host["id"], "cisco_xe", _outputs("cisco_xe", IOS_ANSWERS))
    before = await db.get_latest_routing_state(host["id"])
    failed = capture.read_routing_state(_Session(IOS_ANSWERS, fail=("show standby",)), "cisco_xe", 30) or {}
    outcome = await capture.store_routing_state(host["id"], "cisco_xe", failed)
    assert outcome["gateway"] == "not_read"
    after = await db.get_latest_routing_state(host["id"])
    assert after["gateway"]["id"] == before["gateway"]["id"]
    assert after["gateway"]["status"] == "ok"


async def test_a_platform_that_cannot_be_read_is_stored_as_unknown_and_hosts_are_kept_apart():
    firewall = await _host("fw-01", "paloalto_panos")
    switch = await _host("dist-sw-03", "cisco_xe")
    await capture.store_routing_state(firewall["id"], "paloalto_panos", {})
    await capture.store_routing_state(switch["id"], "cisco_xe", _outputs("cisco_xe", IOS_ANSWERS))
    found = await db.get_latest_routing_state_for_hosts([firewall["id"], switch["id"]], kinds=["ospf", "pair"])
    assert set(found) == {firewall["id"], switch["id"]}
    assert set(found[firewall["id"]]) == {"ospf", "pair"}
    assert {row["status"] for row in found[firewall["id"]].values()} == {"unknown"}
    assert found[switch["id"]]["ospf"]["status"] == "ok"
    assert await db.get_latest_routing_state_for_hosts([]) == {}
    assert await db.delete_old_routing_state_captures(30) == 0
