"""The ArubaOS-Switch areas of a state capture: what is sent, how each answer
is read and what counts as a loss. Every output is invented."""

from __future__ import annotations

import pytest
from netcontrol import device_state as ds
from netcontrol.drivers import aos_switch_state, get_driver

DEVICE_TYPES = ("aruba_osswitch", "aruba_procurve", "hp_procurve")
REFUSED = "Invalid input: state"

STP = """ Multiple Spanning Tree (MST) Information

  STP Enabled   : Yes
  Switch MAC Address : 00005e-005301
  CST Root MAC Address : 00005e-0053AA
  CST Root Priority    : 4096
  CST Root Path Cost   : 20000
  CST Root Port        : Trk1

                  |           Prio             | Designated    Hello
  Port  Type      | Cost      rity State       | Bridge        Time PtP Edge
  ----- --------- + --------- ---- ---------- + ------------- ---- --- ----
  1     100/1000T | 20000     128  Forwarding | 00005e-005301 2    Yes No
  2     100/1000T | Auto      128  Disabled   |
  Trk1            | 20000     64   Forwarding | 00005e-0053aa 2    Yes No
"""
TAGGED = """ Status and Counters - Port Status

  Port     Name       Status  Config-mode  Speed    Type       Tagged Untagged
  -------- ---------- ------- ------------ -------- ---------- ------ --------
  1        desk       Up      Auto         1000FDx  100/1000T  No     10
  23       to dist    Up      Auto         1000FDx  100/1000T  multi  1
  24                  Down    Auto         1000FDx  100/1000T  20     1
"""
TRUNKS = """ Load Balancing Method:  L3-based (default)

  Port  Name      Type       | Group  Type
  ----- --------  ---------  + ------ -----
  47              100/1000T  | Trk1   LACP
  48    uplink    100/1000T  | Trk1   LACP
  49              1000SX     | Trk2   Trunk
"""
LACP = """                           LACP

         LACP      Trunk     Port            LACP     LACP
  Port   Enabled   Group     Status  Partner Status
  ----   -------   -------   ------  ------- ------
  47     Active    Trk1      Up      Yes     Success
  48     Active    Trk1      Up      Yes     Success
  5      Active                      No
"""
MODULES = """ Status and Counters - Module Information

  Chassis: 5406Rzl2  J9850A

  Slot  Module Description                      Serial Number    Status
  ----- --------------------------------------- ---------------- -------
  A     HP J9986A 24p 1000BASE-T PoE+ zl2 Mod   XX00000001       Up
  B     HP J9990A 20p PoE+ 4p SFP+ zl2 Mod      XX00000002       Up
"""
STACKING = """ Stack ID         : 00005e00-53010000
 Stack Status     : Active
 Uptime           : 4d 3h 2m

  Mbr
  ID  Mac Address       Model                                 Pri Status
  --- ----------------- ------------------------------------- --- ---------------
   1  00005e-005301     Aruba JL319A 2930M-24G-PoE+ Switch    128 Commander
   2  00005e-005302     Aruba JL319A 2930M-24G-PoE+ Switch    128 Standby
   3  00005e-005303     Aruba JL319A 2930M-24G-PoE+ Switch    128 Member
"""
VSF = """ VSF Domain ID    : 1
  Mbr
  ID  Mac Address       Model                                 Pri Status
  --- ----------------- ------------------------------------- --- ---------------
 * 4  00005e-005304     Aruba JL258A 2930F-8G-PoE+ Switch     128 Commander
"""
REDUNDANCY = """ Statistics
  Failovers : 0

  Mgmt Module  Status    SW Version     Boot Image
  MM1          Active    KB.16.11.0008  Primary
  MM2          Standby   KB.16.11.0008  Primary
"""
SUPPLY = """ Power Supply Status:

  PS#  Model     Serial      State           AC/DC  + V      Wattage    Max
  ---- --------- ----------- --------------- ----------------- --------- ------
  1    J9829A    XX00000003  Powered         AC 120V             48       1100
  2                          Not Present     -- ---             0         0

  1 / 2 supply bays delivering power.
"""
FANS = """ Fan Information
  Num    | State        | Failures | Location
 -------+--------------+----------+---------
  Sys-1  | Fan OK       | 0        | Chassis
  Sys-2  | Fan Failed   | 1        | Chassis

 1 / 2 Fans in Failure State
"""
TEMPERATURE = """ System Air Temperatures
  Temp             Current  Max    Min    Threshold  Over Temp
  Sensor           Temp     Temp   Temp
  ---------------- -------- ------ ------ ---------- ---------
  Chassis          28C      35C    22C    55C        NO
"""
LLDP = """ LLDP Remote Devices Information

  LocalPort | ChassisId                 PortId PortDescr     SysName
  --------- + ------------------------- ------ ------------- ----------------------
  47        | 00 00 5e 00 53 10         1/0/1  to access     dist-sw-01.example.com
  5         | 00 00 5e 00 53 11         eth0   LAN port
"""
CDP = """ CDP neighbors information

  Port Device ID                     | Platform                     Capability
  ---- ----------------------------- + ---------------------------- -----------
  47   dist-sw-01.example.com        | cisco C9300                  R S
  5    00005e-005311                 | phone                        T
"""
VRRP = """ VRRP Virtual Router Statistics Information

  VLAN ID                            : 10
  VRID                               : 1
  State                              : Master
  Up Time                            : 2 mins
  Virtual IP Address                 : 192.0.2.1
  Adv Pkts Rx                        : 0

  VLAN ID                            : 20
  VRID                               : 2
  State                              : Backup
"""
VLANS = """ Status and Counters - VLAN Information

  Maximum VLANs to support : 256

  VLAN ID Name                             | Status     Voice Jumbo
  ------- -------------------------------- + ---------- ----- -----
  1       DEFAULT_VLAN                     | Port-based No    No
  10      user data                        | Port-based No    No
"""
POE = """  PoE   Pwr  Pwr     Pre-std Alloc Alloc  PSE Pwr PD Pwr PoE Port     PLC PLC
  Port  Enab Priority Detect  Cfg   Actual Rsrvd   Draw   Status       Cls Type
  ----- ---- -------- ------- ----- ------ ------- ------ ------------ --- ----
  1     Yes  low      off     usage usage  5.2 W   5.1 W  Delivering   3   1
  2     Yes  low      off     usage usage  0.0 W   0.0 W  Searching    0   1
  3     No   low      off     usage usage  0.0 W   0.0 W  Disabled     0   1
"""

ANSWERS = {
    "show spanning-tree": STP,
    "show interfaces status": TAGGED,
    "show trunks": TRUNKS,
    "show lacp": LACP,
    "show modules": MODULES,
    "show stacking": STACKING,
    "show vsf": VSF,
    "show redundancy": REDUNDANCY,
    "show system power-supply": SUPPLY,
    "show system fans": FANS,
    "show system temperature": TEMPERATURE,
    "show lldp info remote-device": LLDP,
    "show cdp neighbors": CDP,
    "show vrrp": VRRP,
    "show vlans": VLANS,
    "show power-over-ethernet brief": POE,
}
AREAS = tuple(a for a in ds.UPGRADE_AREAS if a != "err_disabled")

EXPECTED = {
    "stp": {"CST root": "4096 00005e-0053aa via Trk1", "CST 1": "- FWD", "CST 2": "- DIS", "CST Trk1": "- FWD"},
    "trunks": {"23": "untagged 1 tagged multi", "24": "untagged 1 tagged 20"},
    "port_channels": {"47": "Trk1 up success", "48": "Trk1 up success", "49": "Trk2 trunk"},
    "modules": {"slot A": "J9986A ok", "slot B": "J9990A ok"},
    "stack": {
        "member 1": "Ready",
        "member 2": "Ready",
        "member 3": "Ready",
        "member 4": "Ready",
        "management MM1": "Ready",
        "management MM2": "Ready",
    },
    "environment": {
        "PS 1": "ok",
        "PS 2": "not present",
        "fan Sys-1": "ok",
        "fan Sys-2": "failed",
        "temperature Chassis": "ok",
    },
    "cdp_lldp": {"lldp 47": "dist-sw-01 1/0/1", "lldp 5": "00005e005311 eth0", "cdp 47": "dist-sw-01"},
    "fhrp": {"vrrp vlan 10 vrid 1": "Master 192.0.2.1", "vrrp vlan 20 vrid 2": "Backup -"},
    "vlans": {"1": "DEFAULT_VLAN active", "10": "user data active"},
    "poe": {"1": "on delivering", "2": "searching searching", "3": "off disabled"},
}


def _state(changed: dict[str, str] | None = None, device_type: str = "aruba_osswitch") -> dict:
    answers = {**ANSWERS, **(changed or {})}
    return ds.parse_state(device_type, {command: (text, "") for command, text in answers.items()})


def _only(command: str, text: str) -> dict[str, str]:
    """``text`` as the only answer: every other command answers nothing."""
    return {**dict.fromkeys(ANSWERS, ""), command: text}


def _lost(area: str, changed: dict[str, str]) -> list[str]:
    rows = {r["area"]: r for r in ds.compare_states(_state(), _state(changed))}
    return sorted(c["item"] for c in rows[area]["items"] if c["worse"])


@pytest.mark.parametrize("device_type", DEVICE_TYPES)
def test_every_command_of_every_area_is_sent_and_allowed(device_type):
    assert get_driver(device_type).state_parsers() is aos_switch_state.PARSERS
    sent = ds.first_commands(device_type)
    assert set(ANSWERS) <= set(sent)
    assert all(get_driver(device_type).show_commands.allows(command) for command in sent)
    assert not set(ANSWERS) - {"show trunks"} & set(ds.first_commands(device_type, ds.BASE_AREAS))


@pytest.mark.parametrize("device_type", DEVICE_TYPES)
def test_each_area_is_read(device_type):
    state = _state(device_type=device_type)
    assert {area: state[area]["items"] for area in AREAS} == EXPECTED
    assert state["err_disabled"]["status"] == "absent"


def test_crlf_answers_read_the_same():
    state = _state({command: text.replace("\n", "\r\n") for command, text in ANSWERS.items()})
    assert {area: state[area]["items"] for area in AREAS} == EXPECTED


def test_empty_answers_are_no_items_and_rejected_commands_are_absent():
    empty = _state(dict.fromkeys(ANSWERS, ""))
    assert {a: (empty[a]["status"], empty[a]["items"]) for a in AREAS} == dict.fromkeys(AREAS, ("ok", {}))
    refused = _state(dict.fromkeys(ANSWERS, REFUSED))
    assert {refused[a]["status"] for a in (*AREAS, "err_disabled")} == {"absent"}
    late = ds.parse_state("aruba_osswitch", {"show vlans": ("", "ReadTimeout")})
    assert late["vlans"]["status"] == "failed"


def test_one_refused_command_leaves_the_others_of_its_area():
    state = _state({"show vsf": REFUSED, "show redundancy": REFUSED, "show lacp": REFUSED})
    assert list(state["stack"]["items"]) == ["member 1", "member 2", "member 3"]
    assert state["port_channels"]["items"]["47"] == "Trk1 lacp"


def test_noise_and_a_new_commander_are_no_change():
    changed = {
        "show stacking": STACKING.replace("128 Commander", "128 Xx")
        .replace("128 Standby", "128 Commander")
        .replace("128 Xx", "128 Standby"),
        "show spanning-tree": STP.replace("20000 ", "40000 "),
        "show system temperature": TEMPERATURE.replace("28C", "41C"),
        "show power-over-ethernet brief": POE.replace("5.1 W", "7.9 W"),
        "show system power-supply": SUPPLY.replace(" 48 ", " 97 "),
        "show vrrp": VRRP.replace("2 mins", "9 mins"),
    }
    rows = {r["area"]: r for r in ds.compare_states(_state(), _state(changed))}
    assert {a: rows[a]["result"] for a in AREAS} == dict.fromkeys(AREAS, "same")


@pytest.mark.parametrize(
    ("area", "command", "old", "new", "lost"),
    [
        ("stp", "show spanning-tree", "64   Forwarding", "64   Blocking  ", ["CST Trk1"]),
        ("trunks", "show interfaces status", "multi  1", "30     1", ["23"]),
        ("trunks", "show interfaces status", "20     1", "No     1", ["24"]),
        ("trunks", "show interfaces status", "20     1", "multi  1", []),
        ("trunks", "show interfaces status", "20     1", "20     5", ["24"]),
        ("port_channels", "show lacp", "48     Active    Trk1      Up ", "48     Active    Trk1      Down", ["48"]),
        ("port_channels", "show trunks", "Trk2   Trunk", "Trk3   Trunk", ["49"]),
        ("modules", "show modules", "XX00000002       Up", "XX00000002       Down", ["slot B"]),
        ("stack", "show stacking", "128 Member", "128 Missing", ["member 3"]),
        ("stack", "show redundancy", "Standby   KB", "Failed    KB", ["management MM2"]),
        ("environment", "show system fans", "Fan OK    ", "Fan Failed", ["fan Sys-1"]),
        ("cdp_lldp", "show cdp neighbors", "47   dist-sw-01", "46   dist-sw-01", ["cdp 47"]),
        ("fhrp", "show vrrp", ": Backup", ": Initialize", ["vrrp vlan 20 vrid 2"]),
        ("vlans", "show vlans", "10      user data", "11      user data", ["10"]),
        ("poe", "show power-over-ethernet brief", "Delivering", "Fault     ", ["1"]),
    ],
)
def test_losses(area, command, old, new, lost):
    assert ANSWERS[command].count(old) >= 1
    assert _lost(area, {command: ANSWERS[command].replace(old, new, 1)}) == lost


# The layouts of published samples (vendor guides and forum posts), with
# invented names, serials and addresses; the short layouts above are read too.
LACP_KEYS = """                                    LACP

           LACP      Trunk     Port                LACP      Admin   Oper
   Port    Enabled   Group     Status    Partner   Status    Key     Key
   -----   -------   -------   -------   -------   -------   ------  ------
   45      Active    Trk1      Up        Yes       Success   0       532
   46      Active    Dyn1      Up        Yes       Success   0       532
"""
MODULES_DUMP = """ Status and Counters - Module Information

  Chassis: 5406Rzl2 J9850A         Serial Number:   XX00000000

                                                                       Core  Mod
  Slot  Module Description                     Serial Number  Status   Dump  Ver
  ----- -------------------------------------- -------------- -------- ----- ---
  A     HP J9987A 24p 10/100/1000BASE-T v3 ... XX00000001     Up       NO    3
  MM1   HP J9827A Management Module 5400Rzl2   XX00000002     Active   YES
"""
MODULES_VSF = """  Slot  Module Description                     Serial Number  Status   Dump  Ver
  ----- -------------------------------------- -------------- -------- ----- ---
  1/MM1 HP J9827A Management Module 5400Rzl2   XX00000003     Active   YES

  1/A   HP J9987A 24p 10/100/1000BASE-T v3 ... XX00000004     Up
  2/MM1 HP J9827A Management Module 5400Rzl2   XX00000005     Standby  YES
  2/A   HP J9993A 8p 1G/10GbE SFP+ v3 zl2 Mod  XX00000006     Up
"""
FANS_VSF = """Fan Information
VSF-Member 1
Num | State           | Failures
-------+-------------+----------
Sys-1 | Fan OK        |0
0 / 1 Fans in Failure State
VSF-Member 2
Num | State           | Failures
-------+-------------+----------
Sys-1 | Fan Failed    |2
"""
SUPPLY_VSF = """Power Supply Status:
VSF                   Serial                  State          AC/DC + V     Wattage
Member PS# Model
------- ----- --------- ----------- --------------- ----------------- --------
1       1     J9828A    XX00000007  Powered         AC 120V/240V      700
2       1     J9828A    XX00000008  Permanent Failure AC 120V/240V    700
"""
POE_PIPE = """ POE | Power Power      Alloc Alloc Actual Configured Detection Power
 Port | Enable Priority By Power Power Type                         Status             Class
 ----- + ------- --------- ----- ------ ------ ----------- ----------- ----
 A1 | Yes          low  usage 17 W 0.0 W Phone1                     Delivering 1
 A2 | Yes          low  usage 17 W 0.0 W                            Searching 0
"""
VRRP_PUBLISHED = """VRRP Global Statistics Information
VRRP Enabled               : Yes
VRRP Virtual Router Statistics Information
Vlan ID                    : 220
Virtual Router ID          : 220
State                      : Master
Virtual MAC Address        : 00005e-0001dc
Master's IP Address        : 192.0.2.10
"""
STP_ROOT = """CST Root MAC Address : 00005e-005301
CST Root Priority : 8192
CST Root Port        : This switch is root
                  |          Prio              | Designated Hello
Port Type         | Cost     rity State        | Bridge         Time PtP Edge
------ --------- + --------- ---- ------------ + ------------- ---- --- ----
1        100/1000T | 20000   128 Forwarding | 00005e-005301 2 Yes No
"""
OLD_VLANS = """  VLAN ID Name                             Status     Voice Jumbo
  ------- -------------------------------- ---------- ----- -----
  1       DEFAULT_VLAN                     Port-based No    No
"""


@pytest.mark.parametrize(
    ("area", "command", "text", "expected"),
    [
        ("port_channels", "show lacp", LACP_KEYS, {"45": "Trk1 up success", "46": "Dyn1 up success"}),
        (
            "port_channels",
            "show trunks",
            "  4 | Print-Server  10/100TX | Trk1 Trunk\n  7|               10/100TX | Trk2 Trunk\n",
            {"4": "Trk1 trunk", "7": "Trk2 trunk"},
        ),
        ("modules", "show modules", MODULES_DUMP, {"slot A": "J9987A ok", "slot MM1": "J9827A ok"}),
        (
            "modules",
            "show modules",
            MODULES_VSF,
            {"slot 1/MM1": "J9827A ok", "slot 1/A": "J9987A ok", "slot 2/MM1": "J9827A ok", "slot 2/A": "J9993A ok"},
        ),
        ("environment", "show system fans", FANS_VSF, {"member 1 fan Sys-1": "ok", "member 2 fan Sys-1": "failed"}),
        (
            "environment",
            "show system power-supply",
            SUPPLY_VSF,
            {"member 1 PS 1": "ok", "member 2 PS 1": "permanent failure"},
        ),
        ("poe", "show power-over-ethernet brief", POE_PIPE, {"A1": "on delivering", "A2": "searching searching"}),
        ("fhrp", "show vrrp", VRRP_PUBLISHED, {"vrrp vlan 220 vrid 220": "Master -"}),
        ("stp", "show spanning-tree", STP_ROOT, {"CST root": "8192 00005e-005301 via -", "CST 1": "- FWD"}),
        ("vlans", "show vlans", OLD_VLANS, {"1": "DEFAULT_VLAN active"}),
        (
            "stack",
            "show vsf",
            " *1 00005e-005301 Aruba JL253A 2930F-24G-4SFP+ Switch 200 Commander\n"
            "  2 00005e-005302 Aruba JL260A 2930F-48G-4SFP Switch  150 Provisioned\n",
            {"member 1": "Ready", "member 2": "Provisioned"},
        ),
    ],
)
def test_published_layouts(area, command, text, expected):
    assert _state(_only(command, text))[area]["items"] == expected


@pytest.mark.parametrize(
    ("area", "command", "text", "old", "new", "lost"),
    [
        ("port_channels", "show lacp", LACP_KEYS, "Success   0", "Failure   0", ["45"]),
        ("port_channels", "show lacp", LACP_KEYS, "0       532", "0       600", []),
        ("modules", "show modules", MODULES_DUMP, "Up       NO", "Down     NO", ["slot A"]),
        ("modules", "show modules", MODULES_VSF, "XX00000006     Up", "XX00000006     Down", ["slot 2/A"]),
        ("modules", "show modules", MODULES_VSF, "Active   YES", "Standby  YES", []),
    ],
)
def test_losses_in_published_layouts(area, command, text, old, new, lost):
    before, after = (_state(_only(command, answer)) for answer in (text, text.replace(old, new, 1)))
    (row,) = [r for r in ds.compare_states(before, after) if r["area"] == area]
    assert sorted(c["item"] for c in row["items"] if c["worse"]) == lost
    if not lost:
        assert row["result"] == "same"
