"""The checks of ``config_check`` compliance rules (netcontrol.compliance_checks).

Each case is a whole configuration and what the rule says about it. Every
name, address and AS number here is invented.
"""

from __future__ import annotations

import importlib
import json
import re

import pytest
from netcontrol.compliance_checks import CHECKS, RULE_TYPE
from netcontrol.routes.compliance import _evaluate_rule, validate_regex_rules

PASS, NOT_APPLICABLE, NOTHING = "passes", "not applicable", "nothing to check"


def _result(check: str, config: str) -> dict:
    """The result of a check, the same with either line ending."""
    rule = {"name": "x", "type": RULE_TYPE, "check": check}
    result = _evaluate_rule(rule, config)
    assert _evaluate_rule(rule, config.replace("\n", "\r\n")) == result
    assert (result["type"], result["check"], result["pattern"]) == (RULE_TYPE, check, "")
    return result


def _outcome(check: str, config: str) -> str:
    """What a check says of a config: PASS, NOT_APPLICABLE, NOTHING, or the items that fail."""
    result = _result(check, config)
    if result["passed"]:
        return NOT_APPLICABLE if result.get("not_applicable") else PASS
    if result["detail"].startswith("Found no "):
        return NOTHING
    found = re.fullmatch(r"Fails(?: in (.+))? \(\d+ of \d+ checked\)", result["detail"])
    assert found, result["detail"]
    return found[1] or ""


def _cases(check: str, cases: dict[str, tuple[str, str]]) -> pytest.MarkDecorator:
    """The cases of a check as test parameters: (check, config, outcome)."""
    params = [(check, config, outcome) for config, outcome in cases.values()]
    return pytest.mark.parametrize(("check", "config", "outcome"), params, ids=list(cases))


# ── BGP neighbor passwords ────────────────────────────────────────────────

IOS_BGP = "router bgp 65001\n neighbor 192.0.2.1 remote-as 65002\n neighbor 192.0.2.1 password 7 x\n"
NXOS_BGP = (
    "router bgp 65001\n  template peer-session BASE\n    password 3 x\n"
    "  template peer SPINE\n    inherit peer-session BASE\n    address-family ipv4 unicast\n"
    "      inherit peer-policy FILTER 10\n"
    "  template peer-policy FILTER\n    route-map RM in\n"
)
XR_BGP = (
    "router bgp 65001\n session-group SECURE\n  password encrypted x\n !\n"
    " af-group FILTER address-family ipv4 unicast\n  route-policy RP in\n !\n"
    " neighbor-group EDGE\n  remote-as 65002\n  use session-group SECURE\n"
    "  address-family ipv4 unicast\n   use af-group FILTER\n  !\n !\n"
)


@_cases(
    "bgp_neighbor_password",
    {
        "ios": (IOS_BGP, PASS),
        "ios, one bad": (
            IOS_BGP + " neighbor 192.0.2.2 remote-as 65003\n neighbor 2001:db8::2 remote-as 65001\n",
            "neighbor 192.0.2.2, neighbor 2001:db8::2",
        ),
        "a setting in an address family": (
            IOS_BGP + " neighbor 192.0.2.2 remote-as 65003\n !\n address-family ipv4\n"
            "  neighbor 192.0.2.2 activate\n  neighbor 192.0.2.2 password x\n",
            PASS,
        ),
        "tcp-ao": ("router bgp 65001\n neighbor 192.0.2.1 remote-as 65002\n neighbor 192.0.2.1 ao KC\n", PASS),
        "no password": (
            "router bgp 65001\n neighbor 192.0.2.1 remote-as 65002\n no neighbor 192.0.2.1 password x\n",
            "neighbor 192.0.2.1",
        ),
        "the word in a description": (
            "router bgp 65001\n neighbor 192.0.2.1 remote-as 65002\n neighbor 192.0.2.1 description needs password x\n",
            "neighbor 192.0.2.1",
        ),
        "ios peer group": (
            "router bgp 65001\n neighbor SECURE peer-group\n neighbor SECURE password x\n neighbor OPEN peer-group\n"
            " neighbor 192.0.2.1 peer-group SECURE\n neighbor 192.0.2.2 peer-group OPEN\n"
            " neighbor 192.0.2.3 peer-group MISSING\n",
            "neighbor 192.0.2.2, neighbor 192.0.2.3",
        ),
        "a vrf's own peer group": (
            "router bgp 65001\n neighbor PEERS peer-group\n neighbor PEERS password x\n !\n"
            " address-family ipv4 vrf BLUE\n  neighbor PEERS peer-group\n  neighbor 192.0.2.1 peer-group PEERS\n",
            "neighbor 192.0.2.1 vrf BLUE",
        ),
        "a peer group of nobody": (IOS_BGP + " neighbor OPEN peer-group\n neighbor OPEN remote-as 65009\n", PASS),
        "a listen range": (
            IOS_BGP + " bgp listen range 198.51.100.0/24 peer-group OPEN\n neighbor OPEN peer-group\n",
            "bgp listen range 198.51.100.0/24",
        ),
        "ios peer sessions": (
            "router bgp 65001\n template peer-session BASE\n  password x\n exit-peer-session\n !\n"
            " template peer-session EDGE\n  inherit peer-session BASE\n  remote-as 65002\n exit-peer-session\n !\n"
            " template peer-session LOOP\n  inherit peer-session LOOP\n exit-peer-session\n !\n"
            " neighbor 192.0.2.1 inherit peer-session EDGE\n neighbor 192.0.2.2 inherit peer-session LOOP\n",
            "neighbor 192.0.2.2",
        ),
        "one address in two vrfs": (
            IOS_BGP + " !\n address-family ipv4 vrf BLUE\n  neighbor 192.0.2.1 remote-as 65002\n"
            "  neighbor 192.0.2.1 activate\n exit-address-family\n",
            "neighbor 192.0.2.1 vrf BLUE",
        ),
        "a vrf's own password": (
            IOS_BGP + " !\n address-family ipv4 vrf BLUE\n  neighbor 192.0.2.9 remote-as 65002\n"
            "  neighbor 192.0.2.9 password x\n exit-address-family\n",
            PASS,
        ),
        "shut down": (IOS_BGP + " neighbor 192.0.2.2 remote-as 65003\n neighbor 192.0.2.2 shutdown\n", PASS),
        "all shut down": (
            "router bgp 65001\n neighbor 192.0.2.2 remote-as 65003\n neighbor 192.0.2.2 shutdown\n",
            NOT_APPLICABLE,
        ),
        "no neighbor": ("router bgp 65001\n bgp log-neighbor-changes\n", NOTHING),
        "no bgp": ("interface Vlan10\n description neighbor 192.0.2.1 password x\n", NOTHING),
        "another dialect": ("protocols {\n  bgp {\n    neighbor 192.0.2.1;\n  }\n}\n", NOTHING),
        "nxos": (
            NXOS_BGP + "  neighbor 192.0.2.1\n    remote-as 65002\n    password 3 x\n"
            "  neighbor 192.0.2.2 remote-as 65003\n    inherit peer-session BASE\n"
            "  vrf BLUE\n    neighbor 192.0.2.3\n      inherit peer SPINE\n",
            PASS,
        ),
        "nxos, one bad": (
            NXOS_BGP + "  neighbor 192.0.2.1 remote-as 65002\n    password 3 x\n"
            "  vrf BLUE\n    neighbor 192.0.2.1\n      remote-as 65002\n      address-family ipv4 unicast\n",
            "neighbor 192.0.2.1 vrf BLUE",
        ),
        "nxos, turned on again": (
            "router bgp 65001\n  template peer OFF\n    shutdown\n  neighbor 192.0.2.1\n    inherit peer OFF\n"
            "    no shutdown\n  neighbor 192.0.2.2\n    inherit peer OFF\n",
            "neighbor 192.0.2.1",
        ),
        "iosxr": (
            XR_BGP + " neighbor 192.0.2.1\n  use neighbor-group EDGE\n !\n neighbor 192.0.2.2\n  remote-as 65003\n"
            "  keychain KC\n !\n vrf BLUE\n  neighbor 192.0.2.3\n   ao KC include-tcp-options enable\n  !\n !\n",
            PASS,
        ),
        "iosxr, a group is no neighbor": (
            "router bgp 65001\n neighbor-group OPEN\n  remote-as 65002\n !\n neighbor 192.0.2.1\n  password x\n !\n",
            PASS,
        ),
        "iosxr, one bad": (
            XR_BGP + " neighbor 192.0.2.1\n  use neighbor-group EDGE\n !\n neighbor 192.0.2.2\n  remote-as 65003\n"
            "  address-family ipv4 unicast\n   use af-group FILTER\n  !\n !\n"
            " neighbor 192.0.2.3\n  use neighbor-group EDGE\n  password inheritance-disable\n !\n",
            "neighbor 192.0.2.2, neighbor 192.0.2.3",
        ),
        "eos": (
            "router bgp 65001\n   neighbor SECURE peer group\n   neighbor SECURE password 7 x\n"
            "   neighbor 192.0.2.1 peer group SECURE\n   neighbor interface Et1-2 peer-group SECURE\n"
            "   address-family evpn\n      neighbor default encapsulation vxlan\n"
            "   vrf BLUE\n      neighbor 192.0.2.2 peer group SECURE\n",
            PASS,
        ),
        "eos, one bad": (
            "router bgp 65001\n   neighbor OPEN peer group\n   neighbor SECURE peer group\n"
            "   neighbor SECURE password 7 x\n   neighbor 192.0.2.1 peer group SECURE\n"
            "   bgp listen range 198.51.100.0/24 peer-group OPEN remote-as 65002\n"
            "   vrf BLUE\n      neighbor 192.0.2.1 remote-as 65002\n",
            "bgp listen range 198.51.100.0/24, neighbor 192.0.2.1 vrf BLUE",
        ),
        "asa": (
            "router bgp 65001\n address-family ipv4 unicast\n  neighbor 192.0.2.1 remote-as 65002\n"
            "  neighbor 192.0.2.1 password x\n  neighbor 192.0.2.2 remote-as 65002\n",
            "neighbor 192.0.2.2",
        ),
    },
)
def test_bgp_neighbor_password(check, config, outcome):
    assert _outcome(check, config) == outcome


# ── BGP neighbor filters ──────────────────────────────────────────────────

IOS_FILTERED = (
    "router bgp 65001\n neighbor 192.0.2.1 remote-as 65002\n !\n address-family ipv4\n"
    "  neighbor 192.0.2.1 prefix-list PL in\n exit-address-family\n !\n"
)


@_cases(
    "bgp_neighbor_policy",
    {
        "ios": (IOS_FILTERED + " neighbor 192.0.2.2 remote-as 65003\n neighbor 192.0.2.2 route-map RM out\n", PASS),
        "ios, one bad": (
            IOS_FILTERED + " neighbor 192.0.2.2 remote-as 65003\n neighbor 192.0.2.2 description route-map RM in\n",
            "neighbor 192.0.2.2",
        ),
        "a default route is no filter": (
            IOS_FILTERED + " neighbor 192.0.2.2 remote-as 65003\n neighbor 192.0.2.2 default-originate route-map RM\n",
            "neighbor 192.0.2.2",
        ),
        "ibgp": (IOS_FILTERED + " neighbor 192.0.2.2 remote-as 65001\n", PASS),
        "ibgp by peer group": (
            IOS_FILTERED + " neighbor RR peer-group\n neighbor RR remote-as 65001\n neighbor 192.0.2.2 peer-group RR\n",
            PASS,
        ),
        "ibgp only": ("router bgp 65001\n neighbor 192.0.2.2 remote-as 65001\n", NOT_APPLICABLE),
        "unknown as": (IOS_FILTERED + " neighbor 192.0.2.2 activate\n", "neighbor 192.0.2.2"),
        "a local as of the vrf": (
            "router bgp 65001\n  vrf BLUE\n    local-as 65100\n    neighbor 192.0.2.1\n      remote-as 65001\n"
            "    neighbor 192.0.2.2\n      remote-as 65100\n",
            "neighbor 192.0.2.1 vrf BLUE",
        ),
        "shut down": (IOS_FILTERED + " neighbor 192.0.2.2 remote-as 65003\n neighbor 192.0.2.2 shutdown\n", PASS),
        "ios peer group and peer policy": (
            IOS_FILTERED + " template peer-policy BASE\n  route-map RM in\n exit-peer-policy\n !\n"
            " template peer-policy EDGE\n  inherit peer-policy BASE 10\n exit-peer-policy\n !\n"
            " neighbor PEERS peer-group\n neighbor PEERS prefix-list PL in\n neighbor 192.0.2.2 remote-as 65003\n"
            " neighbor 192.0.2.2 peer-group PEERS\n neighbor 192.0.2.3 remote-as 65003\n !\n"
            " address-family ipv4\n  neighbor 192.0.2.3 inherit peer-policy EDGE\n exit-address-family\n",
            PASS,
        ),
        "one address in two vrfs": (
            IOS_FILTERED + " address-family ipv4 vrf BLUE\n  neighbor 192.0.2.1 remote-as 65002\n",
            "neighbor 192.0.2.1 vrf BLUE",
        ),
        "nxos": (
            NXOS_BGP + "  neighbor 192.0.2.1\n    remote-as 65002\n    address-family ipv4 unicast\n"
            "      prefix-list PL in\n  neighbor 192.0.2.2\n    remote-as 65003\n    inherit peer SPINE\n",
            PASS,
        ),
        "nxos, one bad": (
            NXOS_BGP + "  neighbor 192.0.2.1\n    remote-as 65002\n    inherit peer-session BASE\n"
            "    address-family ipv4 unicast\n      send-community\n",
            "neighbor 192.0.2.1",
        ),
        "iosxr": (
            XR_BGP + " neighbor 192.0.2.1\n  use neighbor-group EDGE\n !\n neighbor 192.0.2.2\n  remote-as 65003\n"
            "  address-family ipv4 unicast\n   route-policy RP in\n  !\n !\n",
            PASS,
        ),
        "iosxr, one bad": (
            XR_BGP + " neighbor 192.0.2.2\n  remote-as 65003\n  use session-group SECURE\n"
            "  address-family ipv4 unicast\n  !\n !\n",
            "neighbor 192.0.2.2",
        ),
        "eos": (
            "router bgp 65001\n   neighbor EDGE peer group\n   neighbor EDGE route-map RM in\n"
            "   bgp listen range 198.51.100.0/24 peer-group RR remote-as 65001\n"
            "   neighbor 192.0.2.1 peer group EDGE\n   neighbor 192.0.2.1 remote-as 65002\n",
            PASS,
        ),
    },
)
def test_bgp_neighbor_policy(check, config, outcome):
    assert _outcome(check, config) == outcome


# ── OSPF authentication ───────────────────────────────────────────────────


def _port(name: str, number: int, *lines: str) -> str:
    """An interface with an address in 192.0.2.0/24 and more lines."""
    body = "".join(f" {line}\n" for line in lines)
    return f"interface {name}\n ip address 192.0.2.{number} 255.255.255.252\n{body}!\n"


MD5 = "ip ospf authentication message-digest"
OSPF_NETWORK = "router ospf 1\n network 192.0.2.0 0.0.0.255 area 0\n"


@_cases(
    "ospf_authentication",
    {
        "ios": (
            _port("Vlan10", 1, MD5) + _port("Vlan20", 5, "ip ospf authentication key-chain K") + OSPF_NETWORK,
            PASS,
        ),
        "ios, one bad": (_port("Vlan10", 1, MD5) + _port("Vlan20", 5) + OSPF_NETWORK, "interface Vlan20"),
        "a key alone": (
            _port("Vlan10", 1, "ip ospf message-digest-key 1 md5 x", "ip ospf authentication-key x") + OSPF_NETWORK,
            "interface Vlan10",
        ),
        "on the interface": (
            _port("Vlan10", 1, "ip ospf 1 area 0")
            + _port("Vlan20", 5, "ip ospf 1 area 0 secondaries none", MD5)
            + "router ospf 1\n router-id 192.0.2.1\n",
            "interface Vlan10",
        ),
        "a secondary address": (
            "interface Vlan10\n ip address 198.51.100.1 255.255.255.0\n"
            " ip address 192.0.2.1 255.255.255.0 secondary\n!\n" + OSPF_NETWORK,
            "interface Vlan10",
        ),
        "a borrowed address": (
            _port("Loopback0", 1) + "interface Tunnel1\n ip unnumbered Loopback0\n!\n" + OSPF_NETWORK,
            "interface Tunnel1",
        ),
        "an address outside": (
            _port("Vlan10", 1, MD5) + "interface Vlan20\n ip address 198.51.100.1 255.255.255.0\n!\n" + OSPF_NETWORK,
            PASS,
        ),
        "an address the config does not hold": (
            _port("Vlan10", 1, MD5)
            + "interface GigabitEthernet0/0\n ip address dhcp\n!\n"
            + "router ospf 1\n network 0.0.0.0 255.255.255.255 area 0\n",
            "interface GigabitEthernet0/0",
        ),
        "nor the network statements": (
            _port("Vlan10", 1, MD5) + "interface GigabitEthernet0/0\n ip address dhcp\n!\n" + OSPF_NETWORK,
            PASS,
        ),
        "a wildcard that is no mask": (
            _port("Vlan10", 1) + "router ospf 1\n network 192.0.2.1 0.0.0.252 area 0\n",
            "interface Vlan10",
        ),
        "for the area": (
            _port("Vlan10", 1) + _port("Vlan20", 5) + OSPF_NETWORK + " area 0.0.0.0 authentication message-digest\n",
            PASS,
        ),
        "for another area": (
            _port("Vlan10", 1)
            + _port("Vlan20", 5)
            + "router ospf 1\n area 1 authentication\n network 192.0.2.0 0.0.0.3 area 1\n"
            " network 192.0.2.0 0.0.0.255 area 0\n",
            "interface Vlan20",
        ),
        "for another process": (
            _port("Vlan10", 1) + OSPF_NETWORK + "router ospf 2\n area 0 authentication\n",
            "interface Vlan10",
        ),
        "null overrides the area": (
            _port("Vlan10", 1, "ip ospf authentication null")
            + _port("Vlan20", 5)
            + OSPF_NETWORK
            + " area 0 authentication\n",
            "interface Vlan10",
        ),
        "no for the area": (
            _port("Vlan10", 1) + OSPF_NETWORK + " no area 0 authentication\n",
            "interface Vlan10",
        ),
        "left out": (
            _port("Vlan10", 1, MD5)
            + _port("Loopback0", 9)
            + _port("Vlan20", 5, "shutdown")
            + _port("Vlan30", 13)
            + OSPF_NETWORK
            + " passive-interface Vlan30\n",
            PASS,
        ),
        "all left out": (
            _port("Loopback0", 9) + _port("Vlan30", 13) + OSPF_NETWORK + " passive-interface default\n",
            NOT_APPLICABLE,
        ),
        "passive but for some": (
            _port("Vlan10", 1)
            + _port("Vlan20", 5)
            + OSPF_NETWORK
            + " passive-interface default\n no passive-interface Vlan20\n",
            "interface Vlan20",
        ),
        "nothing in ospf": (_port("Vlan10", 1) + "router ospf 1\n", NOTHING),
        "no ospf": (_port("Vlan10", 1, MD5), NOTHING),
        "ios vrf": (
            _port("Vlan10", 1, "vrf forwarding BLUE")
            + _port("Vlan20", 5, MD5)
            + "router ospf 1 vrf BLUE\n network 192.0.2.0 0.0.0.255 area 0\n"
            + OSPF_NETWORK.replace("ospf 1", "ospf 2")
            + " area 0 authentication message-digest\n",
            "interface Vlan10",
        ),
        "no process in the vrf": (
            _port("Vlan10", 1, MD5) + _port("Vlan20", 1, "vrf forwarding RED") + OSPF_NETWORK,
            PASS,
        ),
        "nxos": (
            _port("Vlan10", 1, "ip router ospf LAB area 0.0.0.0", MD5)
            + _port("Vlan20", 5, "vrf member BLUE", "ip router ospf LAB area 0")
            + _port("Vlan30", 9, "ip router ospf LAB area 0.0.0.0", "ip ospf passive-interface")
            + "router ospf LAB\n  router-id 192.0.2.1\n  vrf BLUE\n    area 0.0.0.0 authentication message-digest\n",
            PASS,
        ),
        "nxos, one bad": (
            _port("Vlan10", 1, "ip router ospf LAB area 0.0.0.0")
            + _port("Vlan20", 5, "vrf member BLUE", "ip router ospf LAB area 0.0.0.0", "no ip ospf passive-interface")
            + "router ospf LAB\n  area 0.0.0.0 authentication\n  vrf BLUE\n    passive-interface default\n",
            "interface Vlan20",
        ),
        "eos": (
            _port("Vlan10", 1, "ip ospf area 0.0.0.0", "ip ospf authentication message-digest")
            + "interface Ethernet1\n   vrf BLUE\n   ip address 192.0.2.5/30\n!\n"
            + "router ospf 1\n   network 192.0.2.0/24 area 0.0.0.0\n"
            + "router ospf 2 vrf BLUE\n   network 192.0.2.0/24 area 0.0.0.0\n",
            "interface Ethernet1",
        ),
        "eos, its process": (
            _port("Vlan10", 1, "ip ospf area 0.0.0.0")
            + _port("Vlan20", 5, "ip ospf area 0.0.0.0")
            + "router ospf 1\n   passive-interface default\n   no passive-interface Vlan20\n",
            "interface Vlan20",
        ),
        "asa": (
            "interface GigabitEthernet0/0\n nameif outside\n ip address 192.0.2.1 255.255.255.0\n!\n"
            "interface GigabitEthernet0/1\n nameif inside\n ip address 198.51.100.1 255.255.255.0\n"
            " ospf authentication message-digest\n!\n"
            "interface GigabitEthernet0/2\n nameif dmz\n ip address 203.0.113.1 255.255.255.0\n!\n"
            "router ospf 1\n network 192.0.2.0 255.255.255.0 area 0\n network 198.51.100.0 255.255.255.0 area 0\n"
            " network 203.0.113.0 255.255.255.0 area 0\n passive-interface dmz\n",
            "interface GigabitEthernet0/0",
        ),
        "asa, every address": (
            "interface GigabitEthernet0/0\n nameif outside\n ip address 192.0.2.1 255.255.255.0\n!\n"
            "router ospf 1\n network 0.0.0.0 0.0.0.0 area 0\n",
            "interface GigabitEthernet0/0",
        ),
        "iosxr": (
            "interface Loopback0\n ipv4 address 192.0.2.1 255.255.255.255\n!\n"
            "interface GigabitEthernet0/0/0/3\n shutdown\n!\n"
            "router ospf CORE\n area 0\n  interface Loopback0\n  !\n"
            "  interface GigabitEthernet0/0/0/0\n   authentication message-digest\n  !\n"
            "  interface GigabitEthernet0/0/0/3\n  !\n  interface GigabitEthernet0/0/0/4\n   passive enable\n  !\n !\n"
            " area 1\n  authentication message-digest\n  interface GigabitEthernet0/0/0/1\n   cost 10\n  !\n !\n"
            " vrf BLUE\n  area 0\n   interface GigabitEthernet0/0/0/2\n    authentication\n   !\n  !\n !\n",
            PASS,
        ),
        "iosxr, by process": (
            "router ospf CORE\n authentication message-digest\n area 0\n  interface GigabitEthernet0/0/0/0\n  !\n !\n"
            " vrf BLUE\n  area 0\n   interface GigabitEthernet0/0/0/1\n   !\n  !\n !\n",
            "interface GigabitEthernet0/0/0/1",
        ),
        "iosxr, some bad": (
            "router ospf CORE\n area 0\n  interface GigabitEthernet0/0/0/0\n  !\n  passive enable\n"
            "  interface GigabitEthernet0/0/0/1\n   passive disable\n  !\n !\n"
            " area 1\n  authentication message-digest\n  interface GigabitEthernet0/0/0/2\n   authentication null\n"
            "  !\n  interface GigabitEthernet0/0/0/3\n  !\n !\n"
            " vrf BLUE\n  area 1\n   interface GigabitEthernet0/0/0/4\n   !\n  !\n !\n",
            "interface GigabitEthernet0/0/0/1, interface GigabitEthernet0/0/0/2, interface GigabitEthernet0/0/0/4",
        ),
        "virtual links": (
            _port("Vlan10", 1, MD5)
            + OSPF_NETWORK
            + " area 1 virtual-link 198.51.100.1\n area 1 virtual-link 198.51.100.1 authentication message-digest\n"
            " area 1 virtual-link 198.51.100.2\n area 1 virtual-link 198.51.100.2 message-digest-key 1 md5 x\n",
            "area 0.0.0.1 virtual-link 198.51.100.2",
        ),
        "virtual links of an area with authentication": (
            _port("Vlan10", 1) + OSPF_NETWORK + " area 0 authentication\n area 1 virtual-link 198.51.100.1\n"
            " area 1 virtual-link 198.51.100.2 authentication null\n",
            "area 0.0.0.1 virtual-link 198.51.100.2",
        ),
        "nxos virtual link": (
            _port("Vlan10", 1, "ip router ospf 1 area 0.0.0.0", MD5)
            + "router ospf 1\n  area 0.0.0.1 virtual-link 198.51.100.1\n    authentication message-digest\n",
            PASS,
        ),
    },
)
def test_ospf_authentication(check, config, outcome):
    assert _outcome(check, config) == outcome


# ── EIGRP authentication ──────────────────────────────────────────────────


def _md5(number: int | str, family: str = "ip") -> tuple[str, str]:
    """The two lines that turn EIGRP authentication on for an interface."""
    return (f"{family} authentication mode eigrp {number} md5", f"{family} authentication key-chain eigrp {number} K")


EIGRP_NETWORK = "router eigrp 1\n network 192.0.2.0\n"
NAMED = "router eigrp LAB\n !\n address-family ipv4 unicast autonomous-system 1\n  !\n"
NAMED_V6 = NAMED.replace("ipv4", "ipv6")
ALL_SECURE = (
    "  af-interface default\n   authentication mode md5\n   authentication key-chain K\n  exit-af-interface\n  !\n"
)
NAMED_NETWORK = "  topology base\n  exit-af-topology\n  network 192.0.2.0 0.0.0.255\n exit-address-family\n"


@_cases(
    "eigrp_authentication",
    {
        "ios": (_port("Vlan10", 1, *_md5(1)) + _port("Vlan20", 5, *_md5(1)) + EIGRP_NETWORK, PASS),
        "ios, one bad": (_port("Vlan10", 1, *_md5(1)) + _port("Vlan20", 5) + EIGRP_NETWORK, "interface Vlan20"),
        "half of it": (
            _port("Vlan10", 1, _md5(1)[0]) + _port("Vlan20", 5, _md5(1)[1]) + EIGRP_NETWORK,
            "interface Vlan10, interface Vlan20",
        ),
        "for another as": (_port("Vlan10", 1, *_md5(2)) + EIGRP_NETWORK, "interface Vlan10"),
        "turned off": (
            _port("Vlan10", 1, *(f"no {line}" for line in _md5(1))) + EIGRP_NETWORK,
            "interface Vlan10",
        ),
        "a wildcard": (
            _port("Vlan10", 1, *_md5(1)) + _port("Vlan20", 5) + "router eigrp 1\n network 192.0.2.0 0.0.0.3\n",
            PASS,
        ),
        "every address": (_port("Vlan10", 1) + "router eigrp 1\n network 0.0.0.0\n", "interface Vlan10"),
        "left out": (
            _port("Vlan10", 1, *_md5(1))
            + _port("Vlan20", 5, "shutdown")
            + _port("Vlan30", 9)
            + _port("Loopback0", 13)
            + EIGRP_NETWORK
            + " passive-interface Vlan30\n",
            PASS,
        ),
        "all passive": (_port("Vlan10", 1) + EIGRP_NETWORK + " passive-interface default\n", NOT_APPLICABLE),
        "passive but for some": (
            _port("Vlan10", 1)
            + _port("Vlan20", 5)
            + EIGRP_NETWORK
            + " passive-interface default\n no passive-interface Vlan20\n",
            "interface Vlan20",
        ),
        "nothing in eigrp": (_port("Vlan10", 1, *_md5(1)) + "router eigrp 1\n", NOTHING),
        "ios vrf": (
            _port("Vlan10", 1, "vrf forwarding BLUE", *_md5(2))
            + _port("Vlan20", 5, "ip vrf forwarding BLUE", *_md5(1))
            + "router eigrp 1\n !\n address-family ipv4 vrf BLUE\n  network 192.0.2.0\n  autonomous-system 2\n",
            "interface Vlan20",
        ),
        "ios vrf in the header": (
            _port("Vlan10", 1, "vrf forwarding BLUE", *_md5(2))
            + _port("Vlan20", 5)
            + "router eigrp 1\n !\n address-family ipv4 vrf BLUE autonomous-system 2\n  network 192.0.2.0\n",
            PASS,
        ),
        "named": (_port("Vlan10", 1) + _port("Vlan20", 5) + NAMED + ALL_SECURE + NAMED_NETWORK, PASS),
        "named, hmac": (
            _port("Vlan10", 1)
            + NAMED
            + "  af-interface Vlan10\n   authentication mode hmac-sha-256 7 x\n  exit-af-interface\n  !\n"
            + NAMED_NETWORK,
            PASS,
        ),
        "named, half of it": (
            _port("Vlan10", 1)
            + NAMED
            + "  af-interface default\n   authentication mode md5\n  exit-af-interface\n  !\n"
            + NAMED_NETWORK,
            "interface Vlan10",
        ),
        "named, not on the interface": (_port("Vlan10", 1, *_md5(1)) + NAMED + NAMED_NETWORK, "interface Vlan10"),
        "named, one interface overrides": (
            _port("Vlan10", 1)
            + _port("Vlan20", 5)
            + NAMED
            + ALL_SECURE
            + "  af-interface Vlan20\n   no authentication mode\n  exit-af-interface\n  !\n"
            + NAMED_NETWORK,
            "interface Vlan20",
        ),
        "named, left out": (
            _port("Vlan10", 1)
            + _port("Vlan20", 5)
            + _port("Vlan30", 9)
            + NAMED
            + "  af-interface default\n   passive-interface\n  exit-af-interface\n  !\n"
            + "  af-interface Vlan20\n   no passive-interface\n   shutdown\n  exit-af-interface\n  !\n"
            + "  af-interface Vlan30\n   no passive-interface\n  exit-af-interface\n  !\n"
            + NAMED_NETWORK,
            "interface Vlan30",
        ),
        "named, vrf": (
            _port("Vlan10", 1, "vrf forwarding BLUE")
            + _port("Vlan20", 5)
            + NAMED.replace("unicast", "unicast vrf BLUE")
            + NAMED_NETWORK
            + NAMED.replace("router eigrp LAB\n", "")
            + ALL_SECURE
            + NAMED_NETWORK,
            "interface Vlan10",
        ),
        "named, ipv6": (
            _port("Vlan10", 1) + _port("Vlan20", 5, "ipv6 address 2001:db8::1/64") + NAMED_V6,
            "interface Vlan20",
        ),
        "named, ipv6 with authentication": (_port("Vlan20", 5, "ipv6 enable") + NAMED_V6 + ALL_SECURE, PASS),
        "ipv6": (
            _port("Vlan10", 1, "ipv6 eigrp 1", *_md5(1, "ipv6"))
            + _port("Vlan20", 5, "ipv6 eigrp 1", *_md5(1))
            + _port("Vlan30", 9, "ipv6 eigrp 1")
            + "ipv6 router eigrp 1\n passive-interface Vlan30\n",
            "interface Vlan20",
        ),
        "nxos": (
            _port("Vlan10", 1, "ip router eigrp LAB", *_md5("LAB"))
            + _port("Vlan20", 5, "ip router eigrp LAB", "ip passive-interface eigrp LAB")
            + _port("Vlan30", 9, "vrf member BLUE", "ip router eigrp LAB")
            + "router eigrp LAB\n  autonomous-system 65001\n"
            "  vrf BLUE\n    authentication mode md5\n    authentication key-chain K\n",
            PASS,
        ),
        "nxos, one bad": (
            _port("Vlan10", 1, "ip router eigrp LAB", *_md5("LAB"))
            + _port("Vlan20", 5, "ip router eigrp LAB", "no ip passive-interface eigrp LAB")
            + "router eigrp LAB\n  passive-interface default\n",
            "interface Vlan20",
        ),
        "nxos, no such vrf": (
            _port("Vlan10", 1, "vrf member BLUE", "ip router eigrp 1")
            + "router eigrp 1\n  authentication mode md5\n  authentication key-chain K\n",
            "interface Vlan10",
        ),
        "asa": (
            "interface GigabitEthernet0/0\n nameif outside\n ip address 192.0.2.1 255.255.255.0\n!\n"
            "interface GigabitEthernet0/1\n nameif inside\n ip address 198.51.100.1 255.255.255.0\n"
            " authentication key eigrp 1 x key-id 1\n authentication mode eigrp 1 md5\n!\n"
            "router eigrp 1\n network 192.0.2.0 255.255.255.0\n network 198.51.100.0\n",
            "interface GigabitEthernet0/0",
        ),
        "iosxr": ("router eigrp 1\n address-family ipv4\n  interface GigabitEthernet0/0/0/0\n  !\n !\n", NOTHING),
    },
)
def test_eigrp_authentication(check, config, outcome):
    assert _outcome(check, config) == outcome


# ── SNMP communities ──────────────────────────────────────────────────────

COMMUNITY = "Zq9commonword"
LIMITED = f"snmp-server community {COMMUNITY}1 RO 10\n"


def _communities(*endings: str) -> str:
    return "".join(f"snmp-server community {COMMUNITY}{n} {text}\n" for n, text in enumerate(endings, 2))


@_cases(
    "snmp_community_acl",
    {
        "ios": (
            LIMITED
            + _communities("RO MGMT", "view V RO MGMT", "RW ipv6 MGMT6", "view V1 RW ipv6 MGMT6 MGMT", "RO ipv6 A 10"),
            PASS,
        ),
        "ios, one bad": (LIMITED + _communities("RO") + "snmp-server location here\n", ""),
        "only a view": (LIMITED + _communities("view RESTRICTED RO"), ""),
        "no access word": (LIMITED + _communities(""), ""),
        # What the pattern did: the next line passed for an access list.
        "another line after it": (_communities("RO") + "snmp-server location here\n", ""),
        "eos": (_communities("ro MGMT", "view V rw MGMT", "ro ipv6 MGMT6"), PASS),
        "eos, one bad": (_communities("ro MGMT", "rw"), ""),
        "nxos": (
            _communities("group network-operator", "use-ipv4acl MGMT", "group network-admin")
            + _communities("use-acl MGMT", "group network-admin", "use-ipv6acl MGMT6"),
            PASS,
        ),
        "nxos, one bad": (
            _communities("group network-operator", "group network-operator") + _communities("use-acl MGMT"),
            "",
        ),
        "iosxr": (
            f"snmp-server community clear {COMMUNITY}1 RO SystemOwner IPv4 MGMT\n"
            f"snmp-server community encrypted {COMMUNITY}2 RO LROwner MGMT\n"
            + _communities("RW SystemOwner IPv6 MGMT6", "view V RO MGMT"),
            PASS,
        ),
        "iosxr, one bad": (LIMITED + _communities("RO SystemOwner"), ""),
        "iosxr, one bad in clear text": (LIMITED + f"snmp-server community clear {COMMUNITY}2 RO LROwner\n", ""),
        "a community map": (LIMITED + f"snmp-server community-map {COMMUNITY}9 context C\n", PASS),
        "removed": (LIMITED + f"no snmp-server community {COMMUNITY}9\n", PASS),
        "a dialect not read": (f'snmp-server community "{COMMUNITY}" operator unrestricted\n', ""),
        "asa": (f"snmp-server community {COMMUNITY}\n", ""),
        "none": ("snmp-server location here\n", NOTHING),
    },
)
def test_snmp_community_acl(check, config, outcome):
    assert _outcome(check, config) == outcome
    # A community name is a secret.
    assert COMMUNITY not in json.dumps(_result(check, config))


def test_snmp_finding_says_how_many_communities_fail():
    result = _result("snmp_community_acl", LIMITED + _communities("RO", "RW"))
    assert result["detail"] == "Fails (2 of 3 checked)"


# ── VTY access-class ──────────────────────────────────────────────────────


@_cases(
    "vty_access_class",
    {
        "named acl defined": (
            "ip access-list standard MGMT\n permit 192.0.2.0 0.0.0.255\nline vty 0 4\n access-class MGMT in\n",
            PASS,
        ),
        "extended acl defined": (
            "ip access-list extended MGMT\n permit ip any any\nline vty 0 4\n access-class MGMT in vrf-also\n",
            PASS,
        ),
        "numbered acl defined": (
            "access-list 10 permit 192.0.2.0 0.0.0.255\nline vty 0 4\n access-class 10 in\n",
            PASS,
        ),
        "ipv6 acl defined": ("ipv6 access-list V6\n permit any any\nline vty 0 4\n ipv6 access-class V6 in\n", PASS),
        "missing named acl": (
            "line vty 0 4\n access-class MGMT in\n",
            "line vty 0 4 (access list MGMT is not defined)",
        ),
        "missing numbered acl": (
            "access-list 11 permit any\nline vty 0 4\n access-class 10 in\n",
            "line vty 0 4 (access list 10 is not defined)",
        ),
        "v4 acl does not satisfy ipv6": (
            "ip access-list standard V6\nline vty 0 4\n ipv6 access-class V6 in\n",
            "line vty 0 4 (access list V6 is not defined)",
        ),
        "acl name case differs": (
            "ip access-list standard MGMT\nline vty 0 4\n access-class mgmt in\n",
            "line vty 0 4 (access list mgmt is not defined)",
        ),
        "no access-class": ("line vty 0 4\n transport input ssh\n", "line vty 0 4"),
        "out only": ("ip access-list standard MGMT\nline vty 0 4\n access-class MGMT out\n", "line vty 0 4"),
        "one of two lines": (
            "ip access-list standard MGMT\nline vty 0 4\n access-class MGMT in\nline vty 5 15\n login local\n",
            "line vty 5 15",
        ),
        "no vty": ("hostname r1\n", NOTHING),
    },
)
def test_vty_access_class(check, config, outcome):
    assert _outcome(check, config) == outcome


# ── The rule type ─────────────────────────────────────────────────────────


def test_findings_say_what_passed_and_name_the_first_few_that_fail():
    assert _result("bgp_neighbor_password", IOS_BGP)["detail"] == "Every BGP neighbor checked passes (1)"
    result = _result("bgp_neighbor_policy", "router bgp 65001\n neighbor 192.0.2.2 remote-as 65001\n")
    assert result["detail"] == "Not applicable: every BGP neighbor is exempt (1)"
    many = IOS_BGP + "".join(f" neighbor 198.51.100.{n} remote-as 65002\n" for n in range(1, 9))
    detail = _result("bgp_neighbor_password", many)["detail"]
    assert detail.startswith("Fails in neighbor 198.51.100.1, ")
    assert detail.endswith("neighbor 198.51.100.5 and more (8 of 9 checked)")
    assert _result("bgp_neighbor_password", "hostname r1\n")["detail"] == "Found no BGP neighbor to check"


def test_a_rule_that_cannot_be_checked_fails(monkeypatch):
    import netcontrol.routes.compliance as compliance

    for check in ("nope", "", None, ["bgp_neighbor_password"]):
        result = _evaluate_rule({"name": "x", "type": RULE_TYPE, "check": check}, IOS_BGP)
        assert result["passed"] is False and "nknown check" in result["detail"], check
    monkeypatch.setattr(compliance, "_MAX_SEARCH", 10)
    result = _evaluate_rule({"name": "x", "type": RULE_TYPE, "check": "bgp_neighbor_password"}, IOS_BGP)
    assert result["passed"] is False and "too long" in result["detail"]


def test_odd_configs_do_not_raise():
    odd = (
        "",
        "\n \n!",
        "interface\ninterface Vlan1\n ip address\n ip address 192.0.2.999 255.0.0.0\n ip unnumbered\n"
        " ip ospf 1 area x.y\n ip router eigrp\n ip unnumbered Vlan1\n vrf\n",
        "router bgp\n neighbor\n neighbor 192.0.2.1\n  inherit peer\n vrf\n  neighbor\n address-family ipv4 vrf\n",
        "router ospf\nrouter ospf 1 vrf\n vrf\n  area\n area 999.1.1.1 authentication\n area 99999999999 interface\n"
        " network x y area z\n network 192.0.2.0 area 0\ninterface Vlan1\n ip address 192.0.2.1 255.255.255.0\n",
        "router eigrp\nrouter eigrp 1\n network\n network x\n network 2001:db8::\n network 192.0.2.0 x\n"
        " address-family\n  af-interface\n   authentication\ninterface Vlan1\n ip address 192.0.2.1 255.255.255.0\n",
        "snmp-server community\nsnmp-server community clear\n snmp-server community x\n",
    )
    for check in CHECKS:
        for config in odd:
            assert _result(check, config)["passed"] is False, (check, config)


def test_a_config_check_rule_needs_a_check_that_exists():
    rule = {"name": "Passwords", "type": RULE_TYPE, "check": "bgp_neighbor_password"}
    assert validate_regex_rules([rule]) is None
    for check in (None, "", "nope", 3, ["bgp_neighbor_password"]):
        error = validate_regex_rules([{**rule, "check": check}])
        assert error is not None and error.startswith("Rule Passwords: "), check
        assert "bgp_neighbor_password" in error
    assert "invalid regex" in validate_regex_rules([{**rule, "applies_if": "("}])
    # A Meraki rule's check is another thing.
    assert validate_regex_rules([{"name": "m", "type": "meraki", "check": "nope"}]) is None


BUILTIN_CHECKS = {
    "BGP neighbor password set": "bgp_neighbor_password",
    "Prefix lists or route maps on BGP": "bgp_neighbor_policy",
    "OSPF authentication configured": "ospf_authentication",
    "EIGRP authentication configured": "eigrp_authentication",
    "SNMP community with ACL restriction": "snmp_community_acl",
}

# Not in migration 0189 or conditional: it applies to every device.
VTY_RULE = ("VTY access-class applied", "vty_access_class")


def _builtin_rules() -> dict[str, dict]:
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    return {rule["name"]: rule for _n, _d, _s, rules in BUILTIN_PROFILES for rule in rules}


def test_the_builtin_rules_use_every_check():
    found = {name: rule["check"] for name, rule in _builtin_rules().items() if rule["type"] == RULE_TYPE}
    assert found == {**BUILTIN_CHECKS, VTY_RULE[0]: VTY_RULE[1]}
    assert {*BUILTIN_CHECKS.values(), VTY_RULE[1]} == set(CHECKS)


def test_a_stored_copy_of_a_builtin_check_gets_its_condition():
    from netcontrol.compliance_guidance import rule_condition

    for name, check in BUILTIN_CHECKS.items():
        builtin = _builtin_rules()[name]
        stored = {"name": name, "type": RULE_TYPE, "check": check}
        assert rule_condition(stored) == (builtin["applies_if"], builtin["applies_when"]), name
        assert _evaluate_rule(stored, "hostname r1\n")["not_applicable"] is True, name
        assert rule_condition({**stored, "check": "another"}) == ("", ""), name


def test_migration_0189_rewrites_only_the_builtin_rules():
    mod = importlib.import_module("routes.migrations.0189_compliance_config_checks")
    assert mod.VERSION == 189
    stored = [
        {"name": name, "type": rule_type, "pattern": pattern, "remediation": None, "applies_when": "kept"}
        for name, rule_type, pattern in mod._REWRITES
    ]
    rewritten = json.loads(mod._rewrite(json.dumps(stored)))
    assert {rule["name"]: rule["check"] for rule in rewritten} == BUILTIN_CHECKS
    for rule in rewritten:
        assert rule["type"] == RULE_TYPE and "pattern" not in rule and rule["applies_when"] == "kept"
    assert mod._rewrite(json.dumps(rewritten)) is None
    # A rule the user edited, and one that is not a built-in's.
    for change in ({"pattern": "neighbor"}, {"type": "must_contain"}, {"name": "Ours"}, {"pattern": ["x"]}):
        assert mod._rewrite(json.dumps([{**rule, **change} for rule in stored])) is None, change
    # The other rules of the profile stay as they are.
    other = {"name": "Ours", "type": "must_contain", "pattern": "x"}
    assert json.loads(mod._rewrite(json.dumps([other, stored[0]])))[0] == other
    for bad in ("not json", "{}", "", "[1, null]"):
        assert mod._rewrite(bad) is None


async def test_migration_0189_rewrites_stored_profiles():
    import routes.database as db

    mod = importlib.import_module("routes.migrations.0189_compliance_config_checks")
    (name, rule_type, pattern), check = next(iter(mod._REWRITES.items()))
    rules = [{"name": name, "type": rule_type, "pattern": pattern}, {"name": "Ours", "type": "x", "pattern": "y"}]
    profile_id = await db.create_compliance_profile("Checks 0189", rules=json.dumps(rules))
    plain_id = await db.create_compliance_profile("Checks 0189 other", rules=json.dumps(rules[1:]))
    conn = await db.get_db()
    try:
        await mod.up(conn)
        await mod.up(conn)
    finally:
        await conn.close()
    stored = json.loads((await db.get_compliance_profile(profile_id))["rules"])
    assert stored == [{"name": name, "type": RULE_TYPE, "check": check}, rules[1]]
    assert json.loads((await db.get_compliance_profile(plain_id))["rules"]) == rules[1:]


def test_the_export_says_what_a_check_asks():
    from netcontrol.compliance_report import FINDING_COLUMNS, build_report

    old = {"name": "Passwords", "type": "regex_match", "pattern": "neighbor .* password", "passed": False}
    new = {"name": "Passwords", "type": RULE_TYPE, "check": "bgp_neighbor_password", "pattern": "", "passed": False}
    want = f"Config check: {CHECKS['bgp_neighbor_password'].description}"
    for finding, rules in (
        (new, [{"name": "Passwords", "type": RULE_TYPE, "check": "bgp_neighbor_password"}]),
        (new, []),  # no longer in the profile
        (old, [{"name": "Passwords", "type": RULE_TYPE, "check": "bgp_neighbor_password"}]),  # scanned before
    ):
        report = build_report(
            [{"profile_id": 1, "profile_name": "P", "host_id": 1, "findings": [finding]}],
            [{"id": 1, "name": "P", "rules": rules}],
            generated_at="",
        )
        assert report.findings["P"][0][FINDING_COLUMNS.index("Requirement")] == want, finding
    assert all(check.description for check in CHECKS.values())
