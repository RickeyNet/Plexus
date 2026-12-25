"""The module, stack, power, neighbor, first-hop redundancy, VLAN, PoE and
err-disabled areas of a state capture: what is sent, how the answers are read
and what counts as a loss. Every output is invented."""

from __future__ import annotations

import pytest
from netcontrol import device_state as ds
from netcontrol.drivers import get_driver
from netcontrol.drivers.show_commands import STATE_READS

REFUSED = "% Invalid input detected at '^' marker."
NEW_AREAS = ("modules", "stack", "environment", "cdp_lldp", "fhrp", "vlans", "poe", "err_disabled")

STACK = """Switch/Stack Mac Address : 0000.5e00.5344 - Local Mac Address
                                           H/W   Current
Switch#  Role    Mac Address     Priority Version  State
-------------------------------------------------------------
*1       Active  0000.5e00.5344     15     V02     Ready
 2       Standby 0000.5e00.5345     14     V02     Ready
 3       Member  0000.5e00.5346     1      V02     Ready
"""

SINGLE_SWITCH = """                                           H/W   Current
Switch#  Role    Mac Address     Priority Version  State
-------------------------------------------------------------
*1       Active  0000.5e00.5344     15     V02     Ready
"""

DUAL_SUPERVISOR = """Chassis Type: C9407R

Mod Ports Card Type                              Model          Serial No.
---+-----+--------------------------------------+--------------+--------------
1   48   48-Port 10/100/1000 (RJ-45)             C9400-LC-48T   JAE00000001
3   10   Supervisor 1 Module                     C9400-SUP-1    JAE00000003
4   10   Supervisor 1 Module                     C9400-SUP-1    JAE00000004

Mod MAC addresses                    Hw   Fw           Sw                 Status
---+--------------------------------+----+------------+------------------+--------
1   0000.5e00.5301 to 0000.5e00.532f 1.0  17.15.1r     17.15.05           ok
3   0000.5e00.5330 to 0000.5e00.5339 1.0  17.15.1r     17.15.05           ok
4   0000.5e00.533a to 0000.5e00.5343 1.0  17.15.1r     17.15.05           ok

Mod Redundancy Role     Operating Redundancy Mode Configured Redundancy Mode
---+-------------------+-------------------------+---------------------------
3   Active              sso                       sso
4   Standby             sso                       sso
"""

REDUNDANCY = """Redundant System Information :
------------------------------
       Available system uptime = 2 weeks, 1 day
Switchovers system experienced = 0
              Hardware Mode = Duplex
   Configured Redundancy Mode = sso
    Operating Redundancy Mode = sso
            Maintenance Mode = Disabled

Current Processor Information :
-------------------------------
               Active Location = slot 3
        Current Software state = ACTIVE

Peer Processor Information :
----------------------------
              Standby Location = slot 4
        Current Software state = STANDBY HOT
"""

STATUS = """Power                                                       Fan States
Supply  Model No              Type  Capacity  Status        0     1
------  --------------------  ----  --------  ------------  -----------
PS1     C9400-PWR-3200AC      ac    3200 W    active        good  good
PS2     C9400-PWR-3200AC      ac    3200 W    faulty        bad   good
PS3     n.a.                  n.a.  n.a.      n.a.          n.a.  n.a.

Fan Tray Status
---------------
Slot  Fan Status
FM1   ok
"""

ENV_ALL = """Switch 1 FAN 1 is OK
Switch 1 FAN 2 is OK
FAN PS-1 is OK
FAN PS-2 is NOT PRESENT
SW  PID                 Serial#     Status           Sys Pwr  PoE Pwr  Watts
--  ------------------  ----------  ---------------  -------  -------  -----
1A  PWR-C1-715WAC       DCB0000X01  OK               Good     Good     715
1B  PWR-C1-715WAC       DCB0000X02  No Input Power   Bad      Bad      715
"""

CDP = """Capability Codes: R - Router, T - Trans Bridge, B - Source Route Bridge
                  S - Switch, H - Host, I - IGMP, r - Repeater

Device ID        Local Intrfce     Holdtme    Capability  Platform  Port ID
dist-sw-01.example.com
                 Gig 1/0/48        149        R S I     WS-C3850  Ten 1/1/1
access-02        Gig 1/0/2         120        S I       C9200     Gig 0/1

Total cdp entries displayed : 2
"""

LLDP = """Capability codes:
    (R) Router, (B) Bridge, (T) Telephone, (W) WLAN Access Point, (S) Station
Device ID           Local Intf     Hold-time  Capability      Port ID
phone-77            Gi1/0/5        120        T               0000.5e00.5377
dist-sw-01          Gi1/0/48       120        B,R             Te1/1/1

Total entries displayed: 2
"""

HSRP = """                     P indicates configured to preempt.
                     |
Interface   Grp  Pri P State   Active          Standby         Virtual IP
Vl10        10   110 P Active  local           192.0.2.3       192.0.2.1
Gi0/1       1    100   Standby 192.0.2.4       local           192.0.2.9
"""

VRRP = """Interface          Grp  Pri Time  Own Pre State   Master addr/Group addr
Vl20               20   100 3609       Y  Master  192.0.2.2       192.0.2.2
"""

VLANS = """VLAN Name                             Status    Ports
---- -------------------------------- --------- -------------------------------
1    default                          active    Gi1/0/1, Gi1/0/2
10   users                            active    Gi1/0/3
20   lab network                      act/lshut Gi1/0/4
                                                Gi1/0/9
1002 fddi-default                     act/unsup
"""

POE = """Available:370.0(w)  Used:15.4(w)  Remaining:354.6(w)

Interface Admin  Oper       Power   Device              Class Max
                            (Watts)
--------- ------ ---------- ------- ------------------- ----- ----
Gi1/0/5   auto   on         15.4    IP Phone 7960       3     30.0
Gi1/0/6   auto   off        0.0     n/a                 n/a   30.0
Gi1/0/7   auto   faulty     0.0     n/a                 n/a   30.0
"""

ERR_DISABLED = """Port      Name               Status       Reason               Err-disabled Vlans
Gi1/0/7   uplink to lab      err-disabled bpduguard
Gi1/0/9                      err-disabled psecure-violation
"""

ANSWERS = {
    "show switch": STACK,
    "show redundancy": REDUNDANCY,
    "show module": DUAL_SUPERVISOR,
    "show environment status": STATUS,
    "show environment all": ENV_ALL,
    "show cdp neighbors": CDP,
    "show lldp neighbors": LLDP,
    "show standby brief": HSRP,
    "show vrrp brief": VRRP,
    "show vlan brief": VLANS,
    "show power inline": POE,
    "show interfaces status err-disabled": ERR_DISABLED,
}


def _state(device_type: str = "cisco_xe", **change: str) -> dict:
    answers = {**ANSWERS, **{command.replace("_", " "): text for command, text in change.items()}}
    return ds.parse_state(device_type, {command: (text, "") for command, text in answers.items()})


def _rows(before: dict, after: dict) -> dict[str, dict]:
    return {row["area"]: row for row in ds.compare_states(before, after)}


def test_the_new_areas_are_known_and_every_command_is_allowed():
    assert set(NEW_AREAS) <= set(STATE_READS) and set(NEW_AREAS) <= set(ds.AREAS)
    for device_type in ("cisco_ios", "cisco_xe"):
        allowed = get_driver(device_type).show_commands
        sent = ds.first_commands(device_type)
        assert all(allowed.allows(command) for command in sent), device_type
    assert "show module" in ds.first_commands("cisco_xe") and "show environment status" in ds.first_commands("cisco_xe")
    assert "show module" not in ds.first_commands("cisco_ios")
    assert {"show environment all", "show environment"} <= set(ds.first_commands("cisco_ios"))


def test_a_capture_of_the_base_areas_sends_and_keeps_only_those():
    assert ds.BASE_AREAS == ("routes", "neighbors", "interfaces", "mac", "arp")
    assert set(ds.BASE_AREAS) | set(ds.UPGRADE_AREAS) == set(ds.AREAS)
    assert not set(ds.BASE_AREAS) & set(ds.UPGRADE_AREAS)
    for device_type in ("cisco_ios", "cisco_xe"):
        base = ds.first_commands(device_type, ds.BASE_AREAS)
        assert base and set(base) < set(ds.first_commands(device_type))
        assert "show interfaces trunk" not in base and "show vlan brief" not in base
        assert "show ip interface brief" in base or "show interfaces" in base or "show ip arp" in base
    state = ds.parse_state("cisco_xe", {c: (t, "") for c, t in ANSWERS.items()}, ds.BASE_AREAS)
    assert list(state) == list(ds.BASE_AREAS)
    assert list(ds.parse_state("cisco_xe", {})) == list(ds.AREAS)
    assert ds.first_commands("cisco_xe", ()) == ()
    from netcontrol.routes.state_captures import _read_plan

    assert set(_read_plan("cisco_xe", ds.BASE_AREAS)[0]) == set(ds.first_commands("cisco_xe", ds.BASE_AREAS))
    assert _read_plan("cisco_xe", ("vlans",))[1]({}) == ()
    assert {r["area"] for r in ds.compare_states(state, state)} <= set(ds.BASE_AREAS)


def test_a_stack_and_a_dual_supervisor_chassis_are_read_without_noise():
    state = _state()
    assert state["stack"]["items"] == {
        "switch 1": "Ready",
        "switch 2": "Ready",
        "switch 3": "Ready",
        "redundancy": "sso STANDBY HOT",
    }
    assert state["modules"]["items"] == {
        "slot 1": "C9400-LC-48T ok",
        "slot 3": "C9400-SUP-1 ok",
        "slot 4": "C9400-SUP-1 ok",
    }
    assert state["environment"]["items"] == {
        "PS1": "active",
        "PS2": "faulty",
        "fan FM1": "ok",
        "switch 1 fan 1": "ok",
        "switch 1 fan 2": "ok",
        "fan ps-1": "ok",
        "fan ps-2": "not present",
        "PS 1A": "ok",
        "PS 1B": "no input power",
    }
    assert {a: state[a]["status"] for a in NEW_AREAS} == dict.fromkeys(NEW_AREAS, "ok")


def test_neighbors_groups_vlans_poe_and_err_disabled_are_read_without_noise():
    state = _state()
    assert state["cdp_lldp"]["items"] == {
        "cdp Gi1/0/48": "dist-sw-01 Te1/1/1",
        "cdp Gi1/0/2": "access-02 Gi0/1",
        "lldp Gi1/0/5": "phone-77 0000.5e00.5377",
        "lldp Gi1/0/48": "dist-sw-01 Te1/1/1",
    }
    assert state["fhrp"]["items"] == {
        "hsrp Vl10 10": "Active 192.0.2.1",
        "hsrp Gi0/1 1": "Standby 192.0.2.9",
        "vrrp Vl20 20": "Master 192.0.2.2",
    }
    assert state["vlans"]["items"] == {
        "1": "default active",
        "10": "users active",
        "20": "lab network act/lshut",
        "1002": "fddi-default act/unsup",
    }
    assert state["poe"]["items"] == {"Gi1/0/5": "on 3", "Gi1/0/6": "off n/a", "Gi1/0/7": "faulty n/a"}
    assert state["err_disabled"]["items"] == {"Gi1/0/7": "bpduguard", "Gi1/0/9": "psecure-violation"}


def test_a_single_fixed_switch_has_no_module_area():
    state = _state(show_switch=SINGLE_SWITCH, show_module=REFUSED, show_redundancy=REFUSED)
    assert state["modules"]["status"] == "absent"
    assert state["stack"]["items"] == {"switch 1": "Ready"}
    # Classic IOS reads no modules at all.
    assert _state("cisco_ios")["modules"]["status"] == "absent"
    rows = _rows(state, state)
    assert rows["modules"]["result"] == "not_compared"


def test_other_platforms_report_the_new_areas_as_absent():
    state = ds.parse_state("cisco_asa", {})
    assert {state[a]["status"] for a in NEW_AREAS} == {"absent"}
    rows = _rows(state, state)
    assert {rows[a]["result"] for a in NEW_AREAS} == {"not_compared"}


def test_an_empty_answer_is_no_items_and_a_refused_command_is_absent():
    empty = _state(**{command.replace(" ", "_"): "" for command in ANSWERS})
    assert {a: (empty[a]["status"], empty[a]["count"]) for a in NEW_AREAS} == dict.fromkeys(NEW_AREAS, ("ok", 0))
    refused = _state(**{command.replace(" ", "_"): REFUSED for command in ANSWERS})
    assert {refused[a]["status"] for a in NEW_AREAS} == {"absent"}
    # One command refused, the other read.
    half = _state(show_standby_brief=REFUSED)
    assert half["fhrp"]["status"] == "ok" and list(half["fhrp"]["items"]) == ["vrrp Vl20 20"]
    late = ds.parse_state("cisco_xe", {"show vlan brief": ("", "ReadTimeout")})
    assert late["vlans"]["status"] == "failed"


def test_a_state_with_other_text_in_it_does_not_break_the_readers():
    junk = "Total entries displayed: 0\n% Something else\n\n   \n"
    state = _state(**{command.replace(" ", "_"): junk for command in ANSWERS})
    assert all(state[a]["items"] == {} for a in NEW_AREAS if state[a]["status"] == "ok")


def test_noise_does_not_change_the_new_areas():
    noisy = _state(
        show_switch=STACK.replace("*1       Active", " 1       Standby").replace(" 2       Standby", "*2       Active"),
        show_module=DUAL_SUPERVISOR.replace("17.15.05", "17.18.01"),
        show_cdp_neighbors=CDP.replace("149", "101"),
        show_standby_brief=HSRP.replace("110 P", "90  P"),
        show_power_inline=POE.replace("15.4    IP Phone 7960", "7.9     IP Phone 7960"),
        show_environment_status=STATUS.replace("3200 W", "3000 W"),
    )
    rows = _rows(_state(), noisy)
    assert {a: rows[a]["result"] for a in NEW_AREAS} == dict.fromkeys(NEW_AREAS, "same")


def test_losses_in_the_new_areas():
    before = _state()
    after = _state(
        show_switch=STACK.replace("*1       Active  0000.5e00.5344     15     V02     Ready", "").replace(
            "Standby 0000.5e00.5345     14     V02     Ready", "Standby 0000.5e00.5345     14     V02     Removed"
        ),
        show_redundancy=REDUNDANCY.replace("STANDBY HOT", "DISABLED"),
        show_module=DUAL_SUPERVISOR.replace("17.15.05           ok\n4", "17.15.05           faulty\n4"),
        show_environment_status=STATUS.replace("active  ", "faulty  "),
        show_cdp_neighbors=CDP.replace("access-02        Gig 1/0/2 ", "access-09        Gig 1/0/2 "),
        show_lldp_neighbors=LLDP.replace(
            "phone-77            Gi1/0/5        120        T               0000.5e00.5377", ""
        ),
        show_standby_brief=HSRP.replace("Active  local", "Init    local").replace("192.0.2.9", "192.0.2.8"),
        show_vlan_brief=VLANS.replace(
            "users                            active", "users                            suspended"
        ),
        show_power_inline=POE.replace("on         15.4", "off        0.0 "),
        **{
            "show_interfaces_status_err-disabled": ERR_DISABLED + "Gi1/0/11  new-port           err-disabled loopback\n"
        },
    )
    rows = _rows(before, after)
    assert {a: rows[a]["lost"] for a in NEW_AREAS} == {
        "modules": 1,
        "stack": 3,  # switch 1 gone, switch 2 removed, redundancy lost its hot standby
        "environment": 1,
        "cdp_lldp": 2,
        "fhrp": 2,
        "vlans": 1,
        "poe": 1,
        "err_disabled": 1,
    }
    assert ds.judge(list(rows.values()), ds.StateRule()) == []  # shown, not judged


def test_settling_and_gains_are_not_losses():
    before = _state()
    after = _state(
        show_switch=STACK.replace(
            "Member  0000.5e00.5346     1      V02     Ready", "Member  0000.5e00.5346     1      V02     Syncing"
        ),
        show_redundancy=REDUNDANCY.replace("STANDBY HOT", "STANDBY COLD-BULK"),
        show_module=DUAL_SUPERVISOR.replace("17.15.05           ok\n4", "17.15.05           booting\n4"),
        show_standby_brief=HSRP.replace("Active  local", "Standby local"),
        show_power_inline=POE.replace("Gi1/0/6   auto   off ", "Gi1/0/6   auto   on  "),
        **{"show_interfaces_status_err-disabled": ""},
    )
    rows = _rows(before, after)
    assert {a: rows[a]["lost"] for a in NEW_AREAS} == dict.fromkeys(NEW_AREAS, 0)
    assert rows["fhrp"]["total"] == 1 and rows["stack"]["total"] == 2  # a change, not a loss


@pytest.mark.parametrize("before", ["Master", "Active"])
@pytest.mark.parametrize(("after", "lost"), [("Stopped", True), ("Initial", True), ("Backup", False)])
def test_a_group_that_stops_running_is_a_loss(before, after, lost):
    # Arista EOS says Stopped, Cisco NX-OS says Initial; the address is kept.
    assert ds._worse("fhrp", f"{before} 192.0.2.1", f"{after} 192.0.2.1") is lost


def test_a_state_stored_before_the_areas_existed_still_compares():
    old = {k: v for k, v in _state().items() if k not in NEW_AREAS}
    assert [r["area"] for r in ds.compare_states(old, old)] == [a for a in ds.AREAS if a not in NEW_AREAS and a in old]
    mixed = _rows(old, _state())
    assert {mixed[a]["result"] for a in NEW_AREAS} == {"not_compared"}


@pytest.mark.parametrize("text", ["", REFUSED, "garbage\n"])
def test_a_module_reader_gives_nothing_for_text_that_is_not_a_module_table(text):
    assert ds.parse_state("cisco_xe", {"show module": (text, "")})["modules"]["items"] in ({}, None)


def test_stack_members_parsed_by_one_shared_function():
    from netcontrol.drivers.cisco_xe import parse_stack_members

    text = "*1  Active  0000.5e00.5344  15  V02  Ready\n 2  Standby 0000.5e00.5345  14  V02  Version Mismatch\n"
    assert parse_stack_members(text) == {"1": "Ready", "2": "Version Mismatch"}
    assert parse_stack_members("") == {}


def test_module_loss_counts_idle_in_chassis_standby_as_healthy():
    worse = ds._module_worse
    # A quad-supervisor standby idling as Provisioned is flagged when it goes.
    assert worse("C9400-SUP-1 Provisioned inchassis-standby", None)
    assert worse("C9400-SUP-1 Provisioned inchassis-standby", "C9400-SUP-1 Faulty")
    assert not worse("C9400-SUP-1 Provisioned inchassis-standby", "C9400-SUP-1 Provisioned inchassis-standby")
    # Without the role (older captures, other modules) Provisioned is not healthy.
    assert not worse("C9400-SUP-1 Provisioned", None)
    assert worse("C9400-LC-48 ok", None)
    assert not worse("C9400-LC-48 ok", "C9400-LC-48 booting")
    assert not worse("C9400-LC-48 ok", "C9400-LC-48 ok")
