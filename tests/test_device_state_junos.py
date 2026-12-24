"""The switching areas of a Junos state capture: what is sent, how the answers
are read and what counts as a loss. Every output is invented."""

from __future__ import annotations

import pytest
from netcontrol import device_state as ds
from netcontrol.drivers import get_driver

AREAS = ("stp", "trunks", "port_channels", "modules", "stack", "environment", "cdp_lldp", "fhrp", "vlans", "poe")

BRIDGE = """STP bridge parameters
Routing instance name               : GLOBAL
Context ID                          : 0
Enabled protocol                    : RSTP
  Root ID                           : 4096.00:00:5e:00:53:01
  Root cost                         : 20000
  Root port                         : ge-0/0/47
  Hello time                        : 2 seconds
  Local parameters
    Bridge ID                       : 32768.00:00:5e:00:53:02

STP bridge parameters for MSTI 1
  MSTI regional root                : 8193.00:00:5e:00:53:02
  Hello time                        : 2 seconds
"""

STP_PORTS = """
Spanning tree interface parameters for instance 0

Interface       Port ID    Designated      Designated         Port    State  Role
                            port ID        bridge ID          Cost
ge-0/0/0            128:513      128:513  32768.00005e005302     20000  FWD    DESG
ge-0/0/47           128:560      128:490  4096.00005e005301      20000  FWD    ROOT

Spanning tree interface parameters for instance 1

ge-0/0/1            128:514      128:514  32768.00005e005302     20000  BLK    ALT
"""

TRUNKS = """Routing Instance Name : default-switch
Logical Interface flags (DL - disable learning, DN - interface down)

Logical          Vlan          TAG     MAC         STP           Logical          Tagging
interface        members               limit       state         interface flags
ge-0/0/0.0                             294912                                     untagged
                 users         10      294912      Forwarding                     untagged
ge-0/0/47.0                            294912                                     tagged
                 users         10      294912      Forwarding                     tagged
                 voice         20      294912      Forwarding                     tagged
                 mgmt          99      294912      Discarding                     untagged
"""

OLDER_TRUNKS = """Interface    State  VLAN members        Tag   Tagging  Blocking
ge-0/0/0.0   up     users               10    untagged unblocked
ge-0/0/47.0  up     users               10    tagged   unblocked
                    voice               20    tagged   unblocked
                    mgmt                99    untagged blocked - blocked by STP
"""

LACP = """Aggregated interface: ae0
    LACP state:       Role   Exp   Def  Dist  Col  Syn  Aggr  Timeout  Activity
      ge-0/0/10      Actor    No    No   Yes  Yes  Yes   Yes     Fast    Active
      ge-0/0/10    Partner    No    No   Yes  Yes  Yes   Yes     Fast    Active
    LACP protocol:        Receive State  Transmit State          Mux State
      ge-0/0/10                 Current   Fast periodic Collecting distributing
      ge-0/0/11                Defaulted   Fast periodic           Detached
"""

FPC = """                     Temp  CPU Utilization (%)   Memory    Utilization (%)
Slot State            (C)  Total  Interrupt      DRAM (MB) Heap     Buffer
  0  Online            40      8          0      2048       20         30
  1  Online            41      9          0      2048       21         31
  2  Empty
"""

VC = """Virtual Chassis ID: 0000.5e00.5300
Virtual Chassis Mode: Enabled
                                                Mstr           Mixed Route Neighbor List
Member ID  Status   Serial No    Model          prio  Role     Mode  Mode ID  Interface
0 (FPC 0)  Prsnt    XX0000000001 ex4300-48t     128   Master*     N  VC   1  vcp-255/0/0
                                                                          1  vcp-255/0/1
1 (FPC 1)  Prsnt    XX0000000002 ex4300-48t     128   Backup      N  VC   0  vcp-255/0/0
"""

ENVIRONMENT = """Class Item                           Status     Measurement
Power FPC 0 Power Supply 0           OK
      FPC 0 Power Supply 1           Absent
Temp  FPC 0 CPU                      OK         40 degrees C / 104 degrees F
Fans  FPC 0 Fan Tray 0 Fan 0         OK         Spinning at normal speed
      FPC 0 Fan Tray 0 Fan 1         Check
"""

LLDP = """Local Interface    Parent Interface    Chassis Id          Port info          System Name
ge-0/0/47          ae0                 00:00:5e:00:53:01   xe-0/0/1           dist-sw-01.example.com
ge-0/0/5           -                   00:00:5e:00:53:77   port 1
"""

VRRP = """Interface     State       Group   VR state VR Mode    Type   Address
irb.10        up             10   master   Active     lcl    192.0.2.2
                                                      vip    192.0.2.1
irb.20        up             20   backup   Active     lcl    198.51.100.2
                                                      vip    198.51.100.1
"""

VLANS = """
Routing instance        VLAN name             Tag          Interfaces
default-switch          default               1
                                                           ge-0/0/0.0*
default-switch          users                 10
                                                           ge-0/0/47.0*
guest-vs                users                 10
"""

OLDER_VLANS = """Name           Tag     Interfaces
default
                       ge-0/0/0.0*
users          10
                       ge-0/0/1.0*
"""

POE = """Interface    Admin       Oper     Max        Priority   Power         Class
             status      status   power                 consumption
ge-0/0/0     Enabled      ON      15.4W      Low        6.2W          3
ge-0/0/1     Enabled      OFF     15.4W      Low        0.0W          not-applicable
ge-0/0/2     Enabled      FAULT   15.4W      Low        0.0W          not-applicable
"""

ANSWERS = {
    "show spanning-tree bridge": BRIDGE,
    "show spanning-tree interface": STP_PORTS,
    "show ethernet-switching interfaces": "                  ^\nsyntax error, expecting <command>.\n",
    "show ethernet-switching interface": TRUNKS,
    "show lacp interfaces": LACP,
    "show chassis fpc": FPC,
    "show virtual-chassis": VC,
    "show chassis environment": ENVIRONMENT,
    "show lldp neighbors": LLDP,
    "show vrrp summary": VRRP,
    "show vlans": VLANS,
    "show poe interface": POE,
}


def _state(changes: dict[str, str] | None = None) -> dict:
    answers = {**ANSWERS, **(changes or {})}
    return ds.parse_state("juniper_junos", {c: (t, "") for c, t in answers.items()}, AREAS)


def test_every_command_is_sent_and_allowed():
    show = get_driver("juniper_junos").show_commands
    sent = ds.first_commands("juniper_junos")
    assert set(ANSWERS) <= set(sent)
    assert all(show.allows(command) for command in sent)
    assert "err_disabled" not in show.state


def test_each_area_is_read_without_noise():
    state = _state()
    assert {a: state[a]["status"] for a in AREAS} == dict.fromkeys(AREAS, "ok")
    assert {a: state[a]["items"] for a in AREAS} == {
        "stp": {
            "CIST root": "4096 00:00:5e:00:53:01 via ge-0/0/47",
            "MSTI 1 root": "8193 00:00:5e:00:53:02 via -",
            "CIST ge-0/0/0": "Desg FWD",
            "CIST ge-0/0/47": "Root FWD",
            "MSTI 1 ge-0/0/1": "Alt BLK",
        },
        "trunks": {"ge-0/0/47.0": "trunk trunking native 99 allowed 10,20,99 active 10,20,99 fwd 10,20"},
        "port_channels": {"ae0 ge-0/0/10": "Collecting distributing", "ae0 ge-0/0/11": "Detached"},
        "modules": {"fpc 0": "Online", "fpc 1": "Online"},
        "stack": {"member 0": "Prsnt Master", "member 1": "Prsnt Backup"},
        "environment": {
            "FPC 0 Power Supply 0": "ok",
            "FPC 0 Power Supply 1": "absent",
            "FPC 0 Fan Tray 0 Fan 0": "ok",
            "FPC 0 Fan Tray 0 Fan 1": "check",
        },
        "cdp_lldp": {"lldp ge-0/0/47": "dist-sw-01 xe-0/0/1", "lldp ge-0/0/5": "00:00:5e:00:53:77 port 1"},
        "fhrp": {"vrrp irb.10 10": "Master 192.0.2.1", "vrrp irb.20 20": "Backup 198.51.100.1"},
        "vlans": {"1": "default", "10": "users", "10 (guest-vs)": "users"},
        "poe": {"ge-0/0/0": "on 3", "ge-0/0/1": "off not-applicable", "ge-0/0/2": "fault not-applicable"},
    }
    assert ds.parse_state("juniper_junos", {})["err_disabled"]["status"] == "absent"


def test_the_older_layouts_read_the_same():
    state = _state({"show ethernet-switching interface": OLDER_TRUNKS, "show vlans": OLDER_VLANS})
    assert state["trunks"]["items"] == _state()["trunks"]["items"]
    assert state["vlans"]["items"] == {"default": "default", "10": "users"}


@pytest.mark.parametrize("area", AREAS)
def test_an_empty_answer_is_no_items_and_a_rejected_command_is_absent(area):
    commands = get_driver("juniper_junos").show_commands.state[area]
    empty = _state(dict.fromkeys(commands, ""))[area]
    assert (empty["status"], empty["items"]) == ("ok", {})
    for rejected in ("error: unknown command.\n", "          ^\nsyntax error.\n"):
        assert _state(dict.fromkeys(commands, rejected))[area]["status"] == "absent"


@pytest.mark.parametrize(
    ("area", "command", "old", "new", "lost"),
    [
        ("stp", "show spanning-tree bridge", "Root port                         : ge-0/0/47", "Root port : ge-0/0/46", 1),
        ("stp", "show spanning-tree interface", "20000  FWD    DESG", "20000  BLK    ALT", 1),
        ("trunks", "show ethernet-switching interface", "Forwarding                     tagged\n                 mgmt",
         "Discarding                     tagged\n                 mgmt", 1),
        ("port_channels", "show lacp interfaces", "Fast periodic Collecting distributing", "Fast periodic Detached", 1),
        *(("port_channels", "show lacp interfaces", "Fast periodic Collecting distributing", f"Fast periodic {mux}", 0)
          for mux in ("Waiting", "Attached", "Collecting")),
        ("port_channels", "show lacp interfaces", "Fast periodic           Detached", "Fast periodic  Waiting", 0),
        ("modules", "show chassis fpc", "1  Online", "1  Offline", 1),
        ("modules", "show chassis fpc", "1  Online", "1  Onlining", 0),
        ("modules", "show chassis fpc", "1  Online", "1  Present", 1),
        ("stack", "show virtual-chassis", "1 (FPC 1)  Prsnt   ", "1 (FPC 1)  NotPrsnt", 1),
        ("stack", "show virtual-chassis", "Master*", "Backup ", 0),
        ("environment", "show chassis environment", "Power Supply 0           OK", "Power Supply 0           Check", 1),
        ("cdp_lldp", "show lldp neighbors", "xe-0/0/1", "xe-0/0/2", 1),
        ("fhrp", "show vrrp summary", "master   Active", "init     Active", 1),
        ("fhrp", "show vrrp summary", "master   Active", "backup   Active", 0),
        ("vlans", "show vlans", "default-switch          users", "default-switch          staff", 0),
        ("vlans", "show vlans", "guest-vs                users                 10", "", 1),
        ("poe", "show poe interface", " ON ", " OFF", 1),
    ],
)  # fmt: skip
def test_what_is_a_loss(area, command, old, new, lost):
    assert old in ANSWERS[command]
    after = _state({command: ANSWERS[command].replace(old, new)})
    row = next(r for r in ds.compare_states(_state(), after) if r["area"] == area)
    assert (row["result"], row["lost"]) == ("changed", lost)
    assert bool(ds.judge([row], ds.UPGRADE_STATE_RULE)) == bool(lost)


def test_a_snapshot_stored_before_these_areas_were_read_is_not_judged():
    # An upgrade resumed after an update compares with a snapshot that says "absent".
    stored = {a: {"status": "absent", "error": "", "count": 0, "items": None} for a in AREAS}
    for before in (stored, {}):
        rows = [r for r in ds.compare_states(before or {"routes": stored["stp"]}, _state()) if r["area"] in AREAS]
        assert {r["result"] for r in rows} == {"not_compared"}
        assert ds.judge(rows, ds.UPGRADE_STATE_RULE) == []


# VLAN names that end in digits, or are all digits: (name, tag, tagging).
NAMED = (("floor1", 10, "tagged"), ("voice1", 20, "tagged"), ("300", 30, "tagged"), ("floor2", 99, "untagged"))
NEWER_NAMED = "ge-0/0/47.0                            294912                                     tagged\n" + "".join(
    f"                 {name:<13} {tag:<7} 294912      Forwarding                     {tagging}\n"
    for name, tag, tagging in NAMED
)
OLDER_NAMED = "".join(
    f"{'ge-0/0/47.0  up' if not at else '':<18} {name:<19} {tag:<5} {tagging:<8} unblocked\n"
    for at, (name, tag, tagging) in enumerate(NAMED)
)


@pytest.mark.parametrize(
    ("text", "forwarding", "blocked"),
    [
        (NEWER_NAMED, "20      294912      Forwarding", "20      294912      Discarding"),
        (OLDER_NAMED, "20    tagged   unblocked", "20    tagged   blocked"),
    ],
    ids=("newer", "older"),
)
def test_a_vlan_name_with_digits_is_not_read_as_its_tag(text, forwarding, blocked):
    command = "show ethernet-switching interface"
    before = _state({command: text})
    assert before["trunks"]["items"] == {
        "ge-0/0/47.0": "trunk trunking native 99 allowed 10,20,30,99 active 10,20,30,99 fwd 10,20,30,99"
    }
    assert forwarding in text
    after = _state({command: text.replace(forwarding, blocked)})
    row = next(r for r in ds.compare_states(before, after) if r["area"] == "trunks")
    assert (row["result"], row["lost"]) == ("changed", 1)
    assert ds.judge([row], ds.UPGRADE_STATE_RULE)
