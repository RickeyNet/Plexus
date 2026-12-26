"""The state snapshot of an HPE Aruba AOS-CX switch. Every value is
invented, and no output was captured from a switch."""

from __future__ import annotations

import pytest
from netcontrol import device_state as ds
from netcontrol.drivers import get_driver

REFUSED = "Invalid input: detail"
ALLOWED = get_driver("aruba_aoscx").show_commands

ANSWERS = {
    "show ip route": """Displaying ipv4 routes selected for forwarding

'[x/y]' denotes [distance/metric]

0.0.0.0/0, vrf default
        via  192.0.2.1,  [1/0],  static
198.51.100.0/24, vrf default
        via  vlan10,  [0/0],  connected
""",
    "show bgp all-vrfs all summary": """VRF : default
BGP Summary
-----------
 Local AS : 65001            BGP Router Identifier  : 192.0.2.2

 Address-family : IPv4 Unicast
 -----------------------------
 Neighbor        Remote-AS MsgRcvd MsgSent   Up/Down Time State        AdminStatus
 192.0.2.9       65002     120     121       00h:10m:00s  Established  Up
""",
    "show ip ospf neighbors all-vrfs": """Neighbor ID      Priority  State             Nbr Address       Interface
-------------------------------------------------------------------------
198.51.100.1     1         FULL/DR           192.0.2.9         vlan10
""",
    "show interface brief": """Port      Native  Mode   Type     Enabled Status  Reason             Speed
1/1/1     1       trunk  1GbT     yes     up                         1000
1/1/2     10      access 1GbT     yes     down    Waiting for link   --
""",
    "show mac-address-table": """MAC Address          VLAN     Type      Port
00:00:5e:00:53:a1    10       dynamic   1/1/1
00:00:5e:00:53:a2    10       dynamic   1/1/2
""",
    "show arp all-vrfs": """IPv4 Address     MAC                Port      Physical Port  State
192.0.2.9        00:00:5e:00:53:01  vlan10    1/1/1          reachable
""",
    "show spanning-tree": """Spanning tree status           : Enabled Protocol: MSTP
MST0
  Root ID    Priority   : 4096
             MAC-Address: 00:00:5e:00:53:10
             Hello time(in seconds):2  Max Age(in seconds):20

  Bridge ID  Priority  : 32768
             MAC-Address: 00:00:5e:00:53:20

Port         Role           State      Cost           Priority   Type
------------ -------------- ---------- -------------- ---------- ----------
1/1/1        Root           Forwarding 20000          128        P2P
1/1/2        Designated     Forwarding 20000          128        P2P Edge
1/1/3        Alternate      Blocking   20000          128        P2P
""",
    "show interface": """
Interface 1/1/1 is up
 Admin state is up
 Link state: up for 3 days
 VLAN Mode: native-untagged
 Native VLAN: 1
 Allowed VLAN List: 10,20-22,
                    30
 Rx
              100 total packets              6400 total bytes

Interface 1/1/2 is down
 Admin state is up
 VLAN Mode: access
 Access VLAN: 10

Aggregate lag1 is up
 Admin state is up
 Aggregated-interfaces : 1/1/49 1/1/50
 VLAN Mode: native-untagged
 Native VLAN: 1
 Allowed VLAN List: all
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
    "show module": """Management Modules
==================
       Product                                              Serial
Name   Number  Description                                  Number      Status
------ ------- -------------------------------------------- ----------- ----------------
1/1    XX001A  Example Management Module                    SN00000001  Active (this)
1/2    XX001A  Example Management Module                    SN00000002  Standby

Line Modules
============
1/3    XX002A  Example 48p PoE Module                       SN00000003  Ready
1/4                                                                     Empty
1/5    XX003A  Example 24p SFP Module                       SN00000005  Down
""",
    "show vsf": """MAC Address                : 00:00:5e:00:53:20
Secondary                  : 2

Mbr Mac Address         type           Status
ID
--- ------------------- -------------- ---------------
1   00:00:5e:00:53:21   XX001A         Conductor
2   00:00:5e:00:53:22   XX001A         Standby
3   00:00:5e:00:53:23   XX001A         Member
4                                      Not Present
5   00:00:5e:00:53:25   XX001A         Booting
""",
    "show vsx status": """VSX Operational State
---------------------
  ISL channel             : In-Sync
  Config Sync Status      : In-Sync

Attribute           Local               Peer
Device Role         primary             secondary
""",
    "show vsx brief": """ISL State                              : In-Sync
Device State                           : Sync-Primary
Keepalive State                        : Keepalive-Established
Device Role                            : primary
""",
    "show environment power-supply": """         Product  Serial      PSU          Input  Voltage    Wattage
Mbr/PSU  Number   Number      Status       Type   Range      Maximum
--------------------------------------------------------------------
1/1      XX100A   SN00000006  OK           AC     100V-240V  680
1/2      N/A      N/A         Input Fault  --     --         --
""",
    "show environment fan": """Fan information
------------------------------------------------------------------
Mbr/Fan  Product  Serial      Status  Direction      Speed   RPM
------------------------------------------------------------------
1/1/1    N/A      N/A         ok      front-to-back  normal  5000
1/1/2    N/A      N/A         fault   front-to-back  normal  0
""",
    "show lldp neighbor-info": """LLDP Neighbor Information

Total Neighbor Entries          : 2

LOCAL-PORT  CHASSIS-ID         PORT-ID     PORT-DESC           TTL  SYS-NAME
----------------------------------------------------------------------------
1/1/1       00:00:5e:00:53:10  1/1/24      uplink floor 2      120  core-sw-01.example.com
1/1/2       00:00:5e:00:53:11  1/1/3                           97
""",
    "show cdp neighbor-info": """CDP Neighbor Information

Port      Device-ID                 Port-ID             Platform
--------------------------------------------------------------------
1/1/5     phone-101.example.com     Port1               Example Phone
""",
    "show vrrp brief": """Interface  Grp  A-F   Pri  Time  Own  Pre  State   Master addr/Group addr
vlan10     1    IPv4  100  3609  N    Y    Master  192.0.2.254
vlan20     2    IPv4  90   3648  N    Y    Backup  198.51.100.254
""",
    "show vlan": """VLAN  Name             Status  Reason          Type     Interfaces
------------------------------------------------------------------
1     DEFAULT_VLAN_1   up      ok              default  1/1/1
10    USERS            down    no_member_port  static
40    QUARANTINE       down    admin_down      static
""",
    "show power-over-ethernet brief": """PoE       Power   Power     PD Power  PoE Port     PD
Port      Enable  Priority  Draw      Status       Class
----------------------------------------------------------
1/1/1     Yes     low       4.2 W     delivering   4
1/1/2     Yes     low       0.0 W     searching    --
1/1/3     Yes     high      0.0 W     fault        --
""",
}

EXPECTED = {
    "stp": {
        "MST0 root": "4096 00:00:5e:00:53:10 via 1/1/1",
        "MST0 1/1/1": "Root FWD",
        "MST0 1/1/2": "Desg FWD",
        "MST0 1/1/3": "Altn BLK",
    },
    "trunks": {
        "1/1/1": "native-untagged trunking native 1 allowed 10,20-22,30",
        "lag1": "native-untagged trunking native 1 allowed 1-4094",
    },
    "port_channels": {"lag1": "U LACP 1/1/49(P) 1/1/50(D)"},
    "modules": {"slot 1/1": "XX001A ok", "slot 1/2": "XX001A ok", "slot 1/3": "XX002A ok", "slot 1/5": "XX003A down"},
    "stack": {
        "member 1": "Ready",
        "member 2": "Ready",
        "member 3": "Ready",
        "member 4": "Not Present",
        "member 5": "Progressing",
        "vsx isl": "In-Sync",
        "vsx keepalive": "Keepalive-Established",
    },
    "environment": {"PS 1/1": "ok", "PS 1/2": "input fault", "fan 1/1/1": "ok", "fan 1/1/2": "fault"},
    "cdp_lldp": {
        "lldp 1/1/1": "core-sw-01 1/1/24",
        "lldp 1/1/2": "00:00:5e:00:53:11 1/1/3",
        "cdp 1/1/5": "phone-101 Port1",
    },
    "fhrp": {"vrrp vlan10 1": "Master 192.0.2.254", "vrrp vlan20 2": "Backup 198.51.100.254"},
    "vlans": {"1": "DEFAULT_VLAN_1 active", "10": "USERS active", "40": "QUARANTINE suspended"},
    "poe": {"1/1/1": "on 4", "1/1/2": "searching n/a", "1/1/3": "fault n/a"},
}


def _state(changes: dict[str, str] | None = None) -> dict:
    answers = {**ANSWERS, **(changes or {})}
    return ds.parse_state("aruba_aoscx", {command: (text, "") for command, text in answers.items()})


def _changed(command: str, old: str, new: str) -> dict:
    assert old in ANSWERS[command]
    rows = ds.compare_states(_state(), _state({command: ANSWERS[command].replace(old, new)}))
    return {row["area"]: row for row in rows}


def test_every_command_sent_is_on_the_allow_list_and_answered_here():
    sent = ds.first_commands("aruba_aoscx")
    assert all(ALLOWED.allows(command) for command in (*sent, *ds.route_commands("aruba_aoscx", {})))
    assert set(sent) <= set(ANSWERS)
    assert "err_disabled" not in ALLOWED.state


@pytest.mark.parametrize("area", EXPECTED)
def test_each_switching_area_keeps_what_can_be_compared(area):
    read = _state()[area]
    assert (read["status"], read["items"]) == ("ok", EXPECTED[area])


LLDP_ROW = "1/1/2       00:00:5e:00:53:11  1/1/3                           97\n"


def _lldp(name: str, description: str = "") -> str:
    """The LLDP table with a third neighbor, its columns under the headings."""
    row = f"{'1/1/3':<12}{'00:00:5e:00:53:12':<19}{'1/1/9':<12}{description:<20}{'120':<5}{name}\n"
    return ANSWERS["show lldp neighbor-info"].replace(LLDP_ROW, LLDP_ROW + row)


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("2f-access-sw01", "2f-access-sw01"),
        ("3850-core.example.com", "3850-core"),
        ("Example Printer", "example printer"),
        ("101", "101"),
        ("", "00:00:5e:00:53:12"),
    ],
)
def test_an_lldp_neighbor_is_kept_whatever_its_name_is(name, kept):
    # The digits of the port description are not the TTL.
    for description in ("", "floor 2 room 14"):
        items = _state({"show lldp neighbor-info": _lldp(name, description)})["cdp_lldp"]["items"]
        assert items["lldp 1/1/3"] == f"{kept} 1/1/9"
    rows = ds.compare_states(_state({"show lldp neighbor-info": _lldp(name)}), _state())
    assert {row["area"]: row["lost"] for row in rows}["cdp_lldp"] == 1


def test_an_lldp_row_out_of_line_with_the_headings_is_kept():
    shifted = _lldp("2f-access-sw01").replace("1/1/9    ", "1/1/9-with-a-long-port-id    ")
    items = _state({"show lldp neighbor-info": shifted})["cdp_lldp"]["items"]
    assert items["lldp 1/1/3"] == "00:00:5e:00:53:12 1/1/9-with-a-long-port-id"


def test_the_base_areas():
    state = _state()
    assert set(state["routes"]["items"]) == {"0.0.0.0/0", "198.51.100.0/24"}
    assert state["neighbors"]["items"] == {"BGP 192.0.2.9": "Established", "OSPF 198.51.100.1 / 192.0.2.9": "Full"}
    assert state["interfaces"]["items"] == {"1/1/1": "up", "1/1/2": "down"}
    assert (state["mac"]["count"], state["arp"]["count"]) == (2, 1)
    assert state["err_disabled"]["status"] == "absent"


def test_an_empty_answer_is_no_items():
    state = _state(dict.fromkeys(ANSWERS, ""))
    assert {a: (state[a]["status"], state[a]["count"]) for a in EXPECTED} == dict.fromkeys(EXPECTED, ("ok", 0))
    # No route table and no interface list at all is a failed read, not an empty one.
    assert (state["routes"]["status"], state["interfaces"]["status"]) == ("failed", "failed")


def test_a_rejected_command_is_absent():
    state = _state(dict.fromkeys(ANSWERS, REFUSED))
    assert {state[a]["status"] for a in (*EXPECTED, "mac", "arp", "err_disabled")} == {"absent"}
    assert state["routes"]["status"] == "failed"
    assert state["neighbors"]["items"] == {}
    # A model without one of an area's commands still reads the others.
    half = _state({"show cdp neighbor-info": REFUSED, "show vsf": REFUSED, "show environment fan": REFUSED})
    assert list(half["cdp_lldp"]["items"]) == ["lldp 1/1/1", "lldp 1/1/2"]
    assert list(half["stack"]["items"]) == ["vsx isl", "vsx keepalive"]
    assert list(half["environment"]["items"]) == ["PS 1/1", "PS 1/2"]


def test_a_command_that_timed_out_fails_its_area():
    late = ds.parse_state("aruba_aoscx", {"show module": ("", "ReadTimeout")})
    assert late["modules"]["status"] == "failed"


def test_the_same_answers_lose_nothing():
    rows = ds.compare_states(_state(), _state())
    assert ds.judge(rows, ds.UPGRADE_STATE_RULE) == []


@pytest.mark.parametrize(
    ("area", "command", "old", "new"),
    [
        ("stp", "show spanning-tree", "Designated     Forwarding", "Alternate      Blocking"),
        ("trunks", "show interface", "10,20-22,\n", "10,20,\n"),
        ("trunks", "show interface", "VLAN Mode: native-untagged\n Native VLAN: 1\n Allowed VLAN List: all", ""),
        ("port_channels", "show lacp interfaces", "65534  1    up", "65534  1    lacp-block"),
        ("modules", "show module", "SN00000003  Ready", "SN00000003  Down"),
        ("stack", "show vsf", "XX001A         Member", "               Not Present"),
        ("stack", "show vsx brief", "Keepalive-Established", "Keepalive-Failed"),
        ("environment", "show environment fan", "ok      front", "fault   front"),
        ("cdp_lldp", "show lldp neighbor-info", "core-sw-01.example.com", "core-sw-02.example.com"),
        ("fhrp", "show vrrp brief", "Master  192.0.2.254", "Init    192.0.2.254"),
        ("vlans", "show vlan", "down    no_member_port", "down    admin_down"),
        ("poe", "show power-over-ethernet brief", "delivering", "fault"),
    ],
)
def test_a_loss_is_found(area, command, old, new):
    assert _changed(command, old, new)[area]["lost"] == 1


@pytest.mark.parametrize(
    ("command", "old", "new"),
    [
        ("show vsf", "XX001A         Conductor", "XX001A         Member"),
        ("show module", "Active (this)", "Standby"),
        ("show interface", "100 total packets", "900 total packets"),
        ("show environment fan", "5000", "6200"),
        ("show lldp neighbor-info", "120  core", "101  core"),
        ("show power-over-ethernet brief", "4.2 W", "6.0 W"),
    ],
)
def test_noise_is_not_a_change(command, old, new):
    assert {row["total"] for row in _changed(command, old, new).values()} == {0}


# The tests below use the column layouts HPE and its users have published, with
# invented values.


@pytest.mark.parametrize(
    ("table", "units"),
    [
        (
            """Fan information
------------------------------------------------------------------------------
Location-      Product  Serial Number  Speed   Direction      Status  RPM
Mbr/Slot/Fan   Name
------------------------------------------------------------------------------
System-1/1/1   N/A      N/A            slow    left-to-back   ok      4104
System-1/1/3   N/A      N/A            N/A     left-to-back   ok      N/A
""",
            ("System-1/1/1", "System-1/1/3"),
        ),
        (
            """Fan           Serial Number  Speed   Direction      Status        RPM
------------------------------------------------------------------------
LC1-1L        N/A            normal  front-to-back  ok            9600
LC1-1R        N/A            normal  front-to-back  ok            8100
""",
            ("LC1-1L", "LC1-1R"),
        ),
    ],
)
def test_a_fan_named_by_its_location_is_read(table, units):
    state = _state({"show environment fan": table})
    assert state["environment"]["items"] == {
        "PS 1/1": "ok",
        "PS 1/2": "input fault",
        **{f"fan {unit}": "ok" for unit in units},
    }
    failed = _state({"show environment fan": table.replace("ok ", "fault ", 1)})
    rows = {row["area"]: row for row in ds.compare_states(state, failed)}
    assert rows["environment"]["lost"] == 1


def test_a_vrrp_group_address_under_its_row_is_the_virtual_ip():
    table = """Interface  Grp  A-F   Pri  Time  Owner  Pre  State   Active addr/Group addr
---------------------------------------------------------------------------------
1/1/1      1    IPv4  100  0     N      Y    ACTIVE  192.0.2.2(local)
                                                     192.0.2.254
1/1/2      2    IPv4  100  0     N      Y    INIT
                                                     198.51.100.254
"""
    assert _state({"show vrrp brief": table})["fhrp"]["items"] == {
        "vrrp 1/1/1 1": "Active 192.0.2.254",
        "vrrp 1/1/2 2": "Init 198.51.100.254",
    }


def test_the_published_poe_columns_are_read():
    table = """          PoE   Pwr      Pre-std Alloc  Alloc  PSE Pwr PD Pwr  PoE Port    PD    PD
Port      Enab  Priority Detect  Cfg    Actual Rsrvd   Draw    Status      Class Type
------------------------------------------------------------------------------------
1/1/1     Yes   low      off     usage  usage  0.0 W   0.0 W   Searching   0     -
1/1/2     Yes   low      off     usage  class  25.5 W  12.1 W  Delivering  4     2
"""
    assert _state({"show power-over-ethernet brief": table})["poe"]["items"] == {
        "1/1/1": "searching 0",
        "1/1/2": "on 4",
    }


def test_a_cdp_table_without_a_port_column_keeps_the_device():
    table = """Port      Device ID               Platform               Capability
----------------------------------------------------------------------
1/1/5     phone-101.example.com   Example Phone          H P
"""
    assert _state({"show cdp neighbor-info": table})["cdp_lldp"]["items"]["cdp 1/1/5"] == "phone-101"
