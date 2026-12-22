"""The switching areas of a state capture of an Arista EOS switch: what is
sent, how the answers are read and what counts as a loss. Every output is
invented."""

from __future__ import annotations

import pytest
from netcontrol import device_state as ds
from netcontrol.drivers import get_driver

REFUSED = "% Invalid input"
UNAVAILABLE = "% Unavailable command (not supported on this hardware platform)"
AREAS = ds.UPGRADE_AREAS

STP = """MST0
  Spanning tree enabled protocol mstp
  Root ID    Priority    4096
             Address     0000.5e00.5301
             Cost        0 (Ext) 2000 (Int)
             Port        100 (Port-Channel1)
             Hello Time  2.000 sec

  Bridge ID  Priority    32768  (priority 32768 sys-id-ext 0)
             Address     0000.5e00.5302

Interface        Role       State      Cost      Prio.Nbr Type
---------------- ---------- ---------- --------- -------- ----------
Po1              root       forwarding 1999      128.100  P2p
Et1              designated forwarding 20000     128.1    P2p Edge
Et2              alternate  discarding 20000     128.2    P2p
"""

TRUNKS = """Port            Mode            Status          Native vlan
Et47            trunk           trunking        1
Po1             trunk           trunking        99

Port            Vlans allowed
Et47            10,20,30
Po1             All

Port            Vlans allowed and active in management domain
Et47            10,20,30
Po1             1,10,20

Port            Vlans in spanning tree forwarding state and not pruned
Et47            10,20,30
Po1             1,10,20
"""

CHANNELS = """                 Flags
------------------------ -------------------------
  U - In Use               D - Down
  P - bundled in Po        s - suspended

Number of channels in use: 2

   Port-Channel       Protocol    Ports
------------------ -------------- -------------------------
   Po1(U)             LACP(a)     Et49(PG+) Et50(PG+)
                                  PEt49(P)
   Po2(D)             Static      Et3(D)
"""

MODULES = """Module    Ports Card Type                              Model            Serial No.
--------- ----- -------------------------------------- ---------------- -----------
Supervisor1 1   Supervisor Module                      7500-SUP2        JPE00000001
Supervisor2 1   Supervisor Module                      7500-SUP2        JPE00000002
3         36    36 port 40GbE QSFP+ Linecard           7500E-36Q-LC     JPE00000003

Module      Status          Uptime           Power off reason
----------- --------------- ---------------- -----------------
Supervisor1 Active          3 days           N/A
Supervisor2 Standby         3 days           N/A
3           Ok              3 days           N/A
"""

MLAG = """MLAG Configuration:
domain-id                          :             pair-a
local-interface                    :           Vlan4094
peer-address                       :          192.0.2.2
peer-link                          :      Port-Channel1

MLAG Status:
state                              :             Active
negotiation status                 :          Connected
peer-link status                   :                 Up
local-int status                   :                 Up

MLAG Ports:
Disabled                           :                  0
Active-partial                     :                  0
"""

MLAG_PORTS = """                                                       local/remote
   mlag       desc                 state       local       remote     status
---------- ---------------- ----------------- --------- ----------- --------
         1   server-1             active-full       Po3          Po3    up/up
         2                        active-full       Po4          Po4    up/up
"""

ENVIRONMENT = """System temperature status is: Ok

System cooling status is: Ok
Ambient temperature: 25C
                          Config Actual
Fan                Status  Speed  Speed
------------------ ------ ------ ------
1/1                Ok        34%    34%
PowerSupply1/1     Ok        34%    34%

Power                                                      Input  Output  Output
Supply Model                Capacity Current Current Power  Status
------ -------------------- -------- ------- ------- ------ -------------
1      PWR-500AC-F              500W   0.50A   8.50A 101.0W Ok
2      PWR-500AC-F              500W   0.44A   8.10A  98.0W Ok
"""

LLDP = """Last table change time   : 0:01:02 ago
Number of table inserts  : 2

Port       Neighbor Device ID               Neighbor Port ID       TTL
---------- -------------------------------- ---------------------- ---
Et49       spine-1.example.com              Ethernet1              120
Et50       0000.5e00.5309                   0000.5e00.530a         120
"""

VRRP = """Interface   Id  Ver  Pri Time  State   VR IP addresses
Vlan10      10  2    100 3609  Master  192.0.2.1
Vlan20      20  2    90  3609  Backup  198.51.100.1
"""

VLANS = """VLAN  Name                             Status    Ports
----- -------------------------------- --------- -------------------------------
1     default                          active    Et1
10    users                            active    Cpu, Po1
"""

POE = """             PSE                   Power   Power
Port   Enabled  Enabled   Limit   Granted  State      Class   Power
------ -------- ------- ------- --------- ---------- ------- ------
Et1    True     True     30.00W    30.00W  powered    class4  12.10W
Et2    True     True     30.00W     0.00W  searching  class0   0.00W
"""

ERRDISABLED = """Port         Name       Status        Reason
------------ ---------- ------------- -----------------
Et5          printer    errdisabled   link-flap
"""

ANSWERS = {
    "show spanning-tree": STP,
    "show interfaces trunk": TRUNKS,
    "show port-channel dense": CHANNELS,
    "show module": MODULES,
    "show mlag": MLAG,
    "show mlag interfaces": MLAG_PORTS,
    "show system environment all": ENVIRONMENT,
    "show lldp neighbors": LLDP,
    "show vrrp brief": VRRP,
    "show vlan brief": VLANS,
    "show poe": POE,
    "show interfaces status errdisabled": ERRDISABLED,
}


def _state(answers: dict[str, str] | None = None) -> dict:
    outputs = {command: (text, "") for command, text in {**ANSWERS, **(answers or {})}.items()}
    return ds.parse_state("arista_eos", outputs, AREAS)


def _rows(answers: dict[str, str]) -> dict[str, dict]:
    return {row["area"]: row for row in ds.compare_states(_state(), _state(answers))}


def _lost(row: dict) -> list[str]:
    return sorted(change["item"] for change in row["items"] if change["worse"])


def test_every_switching_command_is_sent_and_allowed():
    allowed = get_driver("arista_eos").show_commands
    sent = ds.first_commands("arista_eos", AREAS)
    assert set(sent) == set(ANSWERS)
    assert all(allowed.allows(command) for command in sent)


def test_each_area_is_read_without_noise():
    state = _state()
    assert {area: read["status"] for area, read in state.items()} == dict.fromkeys(AREAS, "ok")
    assert {area: read["items"] for area, read in state.items()} == {
        "stp": {
            "MST0 root": "4096 0000.5e00.5301 via Po1",
            "MST0 Po1": "Root FWD",
            "MST0 Et1": "Desg FWD",
            "MST0 Et2": "Altn BLK",
        },
        "trunks": {
            "Et47": "trunk trunking native 1 allowed 10,20,30 active 10,20,30 fwd 10,20,30",
            "Po1": "trunk trunking native 99 allowed 1-4094 active 1,10,20 fwd 1,10,20",
        },
        "port_channels": {"Po1": "U LACP Et49(P) Et50(P) PEt49(P)", "Po2": "D Static Et3(D)"},
        "modules": {
            "module Supervisor1": "7500-SUP2 ok",
            "module Supervisor2": "7500-SUP2 ok",
            "module 3": "7500E-36Q-LC ok",
        },
        "stack": dict.fromkeys(
            ("mlag state", "mlag negotiation", "mlag peer-link", "mlag local-int", "mlag port 1", "mlag port 2"),
            "Ready",
        ),
        "environment": {"fan 1/1": "ok", "fan PowerSupply1/1": "ok", "PS 1": "ok", "PS 2": "ok"},
        "cdp_lldp": {"lldp Et49": "spine-1 Et1", "lldp Et50": "0000.5e00.5309 0000.5e00.530a"},
        "fhrp": {"vrrp Vlan10 10": "Master 192.0.2.1", "vrrp Vlan20 20": "Backup 198.51.100.1"},
        "vlans": {"1": "default active", "10": "users active"},
        "poe": {"Et1": "on class4", "Et2": "searching class0"},
        "err_disabled": {"Et5": "link-flap"},
    }


def test_losses_are_judged():
    rows = _rows(
        {
            "show spanning-tree": STP.replace("designated forwarding", "designated discarding"),
            "show interfaces trunk": TRUNKS.replace("Et47            10,20,30", "Et47            10,20"),
            "show port-channel dense": CHANNELS.replace("Et50(PG+)", "Et50(s)"),
            "show module": MODULES.replace("3           Ok        ", "3           PoweredOff"),
            "show mlag": MLAG.replace("Connected", "Connecting"),
            "show mlag interfaces": MLAG_PORTS.replace("active-full       Po3", "active-partial    Po3").split(
                "         2"
            )[0],
            "show system environment all": ENVIRONMENT.replace("98.0W Ok", " 0.0W Power Loss"),
            "show lldp neighbors": LLDP.split("Et50")[0],
            "show vrrp brief": VRRP.replace("Backup", "Init  "),
            "show vlan brief": VLANS.replace("users                            active   ", "users    suspended"),
            "show poe": POE.replace("powered  ", "denied   "),
            "show interfaces status errdisabled": ERRDISABLED + "Et6                     errdisabled   bpduguard\n",
        }
    )
    assert {area: _lost(rows[area]) for area in AREAS} == {
        "stp": ["MST0 Et1"],
        "trunks": ["Et47"],
        "port_channels": ["Po1"],
        "modules": ["module 3"],
        "stack": ["mlag negotiation", "mlag port 1", "mlag port 2"],
        "environment": ["PS 2"],
        "cdp_lldp": ["lldp Et50"],
        "fhrp": ["vrrp Vlan20 20"],
        "vlans": ["10"],
        "poe": ["Et1"],
        "err_disabled": ["Et6"],
    }


def test_a_dynamic_vlan_is_read_and_judged():
    dynamic = VLANS + "20*   VLAN0020                         active    Cpu, Et1*\n"
    before = _state({"show vlan brief": dynamic})
    assert before["vlans"]["items"]["20"] == "VLAN0020 active"

    def vlans(after: dict) -> dict:
        return next(row for row in ds.compare_states(before, after) if row["area"] == "vlans")

    assert _lost(vlans(_state())) == ["20"]
    # The same VLAN configured by hand afterwards is not a loss.
    assert _lost(vlans(_state({"show vlan brief": dynamic.replace("20*  ", "20   ")}))) == []


def test_a_supervisor_switchover_and_new_counters_are_not_changes():
    modules = MODULES.replace("Active ", "Swap   ").replace("Standby", "Active ").replace("Swap   ", "Standby")
    rows = _rows(
        {
            "show module": modules,
            "show lldp neighbors": LLDP.replace("120", "97 "),
            "show system environment all": ENVIRONMENT.replace("34%", "51%").replace("101.0W", "140.0W"),
        }
    )
    assert {rows[area]["result"] for area in AREAS} == {"same"}


def test_an_unconfigured_mlag_has_no_items():
    text = "MLAG Configuration:\ndomain-id   :\n\nMLAG Status:\nstate   :   Disabled\n"
    stack = _state({"show mlag": text, "show mlag interfaces": ""})["stack"]
    assert (stack["status"], stack["items"]) == ("ok", {})


def test_an_empty_answer_is_no_items():
    state = _state(dict.fromkeys(ANSWERS, ""))
    assert {area: (read["status"], read["count"]) for area, read in state.items()} == dict.fromkeys(AREAS, ("ok", 0))


@pytest.mark.parametrize("answer", [REFUSED, UNAVAILABLE])
def test_a_rejected_command_is_an_absent_area(answer):
    state = _state(dict.fromkeys(ANSWERS, answer))
    assert {read["status"] for read in state.values()} == {"absent"}


def test_an_unknown_layout_is_not_read_as_an_empty_table():
    state = _state(dict.fromkeys(ANSWERS, "something nobody expected\n"))
    assert {read["status"] for read in state.values()} == {"failed"}
    rows = ds.compare_states(_state(), state)
    assert len(ds.judge(rows, ds.UPGRADE_STATE_RULE)) == len(AREAS)


def test_eos_answers_do_not_reach_the_ios_readers(monkeypatch):
    for area in ("stp", "port_channels", "modules", "stack", "environment", "cdp_lldp", "fhrp", "poe"):
        monkeypatch.setitem(ds._READERS, area, lambda text: pytest.fail("an IOS reader was used"))
    assert _state()["stp"]["status"] == "ok"
