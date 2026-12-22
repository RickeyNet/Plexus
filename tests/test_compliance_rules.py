"""Unit tests for compliance rule evaluation (netcontrol.routes.compliance).

Regression coverage for the ``must_contain`` / ``must_not_contain`` false-pass:
a naive substring check reports a device with a hardening feature *disabled*
(``no service password-encryption``) as compliant, because the disabled line
still contains the bare directive text. Evaluation is now line-anchored and
negation-aware.
"""

from __future__ import annotations

from netcontrol.routes.compliance import _config_has_directive, _evaluate_rule

# A config where the affirmative directive is present.
CONFIG_ENABLED = """
hostname sw1
service password-encryption
ip ssh version 2
"""

# A config where the same feature is explicitly disabled.
CONFIG_DISABLED = """
hostname sw1
no service password-encryption
ip ssh version 2
"""


def test_must_contain_passes_when_feature_enabled():
    rule = {"type": "must_contain", "pattern": "service password-encryption"}
    assert _evaluate_rule(rule, CONFIG_ENABLED)["passed"] is True


def test_must_contain_fails_when_feature_disabled():
    # The disabled line contains the substring but must NOT count as present.
    rule = {"type": "must_contain", "pattern": "service password-encryption"}
    result = _evaluate_rule(rule, CONFIG_DISABLED)
    assert result["passed"] is False
    assert "Missing" in result["detail"]


def test_must_contain_missing_entirely():
    rule = {"type": "must_contain", "pattern": "service password-encryption"}
    assert _evaluate_rule(rule, "hostname sw1\n")["passed"] is False


def test_must_not_contain_passes_when_disabled():
    # "ip http server" is prohibited; "no ip http server" means it's off → pass.
    rule = {"type": "must_not_contain", "pattern": "ip http server"}
    cfg = "hostname sw1\nno ip http server\n"
    assert _evaluate_rule(rule, cfg)["passed"] is True


def test_must_not_contain_fails_when_present():
    rule = {"type": "must_not_contain", "pattern": "ip http server"}
    cfg = "hostname sw1\nip http server\n"
    assert _evaluate_rule(rule, cfg)["passed"] is False


def test_negation_pattern_matches_negation_line():
    # An operator can require the "no ..." form to be present.
    rule = {"type": "must_contain", "pattern": "no ip http server"}
    assert _evaluate_rule(rule, "no ip http server\n")["passed"] is True
    assert _evaluate_rule(rule, "ip http server\n")["passed"] is False


def test_directive_helper_ignores_leading_whitespace():
    # Nested/indented config lines still match after stripping.
    assert _config_has_directive("  service password-encryption\n", "service password-encryption") is True
    assert _config_has_directive("  no service password-encryption\n", "service password-encryption") is False


def test_empty_pattern_auto_passes():
    assert _evaluate_rule({"type": "must_contain", "pattern": ""}, "")["passed"] is True


def test_regex_match_and_invalid_regex():
    ok = _evaluate_rule({"type": "regex_match", "pattern": r"ssh version \d"}, CONFIG_ENABLED)
    assert ok["passed"] is True
    bad = _evaluate_rule({"type": "regex_match", "pattern": "("}, CONFIG_ENABLED)
    assert bad["passed"] is False
    assert "Invalid regex" in bad["detail"]


def test_regex_match_runs_on_re2():
    """Rule patterns are RE2: lookarounds are reported as invalid, and a
    polynomial-backtracking pattern over a long line finishes at once."""
    import time

    look = _evaluate_rule({"type": "regex_match", "pattern": r"hostname (?!sw)\S+"}, CONFIG_ENABLED)
    assert look["passed"] is False
    assert "Invalid regex" in look["detail"] and "lookarounds" in look["detail"]

    start = time.monotonic()
    slow = _evaluate_rule({"type": "regex_match", "pattern": "a*a*a*a*a*a*b"}, "a" * 5000)
    assert slow["passed"] is False
    assert time.monotonic() - start < 1.0

    # Multiline: ^ anchors at each line, as with re.MULTILINE before.
    assert _evaluate_rule({"type": "regex_match", "pattern": r"^ip ssh version 2$"}, CONFIG_ENABLED)["passed"]


def test_validate_regex_rules():
    from netcontrol.routes.compliance import validate_regex_rules

    assert validate_regex_rules([{"type": "regex_match", "pattern": r"ip ssh time-out\s+\d+"}]) is None
    assert validate_regex_rules([{"type": "must_contain", "pattern": "("}]) is None
    err = validate_regex_rules([{"name": "No default", "type": "regex_match", "pattern": r"(?!x)y"}])
    assert err is not None and err.startswith("Rule No default: invalid regex")


def test_builtin_regex_rules_compile_on_re2():
    from netcontrol.routes.compliance import validate_regex_rules
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    for name, _description, _severity, rules in BUILTIN_PROFILES:
        assert validate_regex_rules(rules) is None, name


def test_builtin_native_vlan_and_hostname_rules():
    """The RE2 rewrites of the two built-in lookahead rules keep their meaning."""
    from routes.builtin_compliance_profiles import HOSTNAME_NOT_DEFAULT, NATIVE_VLAN_NOT_1

    def passes(pattern: str, config: str) -> bool:
        return _evaluate_rule({"type": "regex_match", "pattern": pattern}, config)["passed"]

    for vlan, ok in (("1", False), ("10", True), ("2", True), ("100", True), ("999", True)):
        assert passes(NATIVE_VLAN_NOT_1, f" switchport trunk native vlan {vlan}\n") is ok, vlan

    for host, ok in (
        ("Router", False),
        ("switch", False),
        ("Router1", False),
        ("Switch-01", False),
        ("core-sw1", True),
        ("Rout", True),
        ("Swatch", True),
        ("s1", True),
        ("r-edge-01", True),
    ):
        assert passes(HOSTNAME_NOT_DEFAULT, f"version 17\nhostname {host}\n") is ok, host


def test_migration_0080_rewrites_only_builtin_patterns():
    import importlib
    import json

    from routes.builtin_compliance_profiles import HOSTNAME_NOT_DEFAULT, NATIVE_VLAN_NOT_1

    mod = importlib.import_module("routes.migrations.0080_compliance_builtin_patterns_re2")
    stored = json.dumps(
        [
            {"name": "a", "type": "regex_match", "pattern": r"hostname\s+(?!Router|Switch)\S+"},
            {"name": "b", "type": "regex_match", "pattern": r"switchport trunk native vlan\s+(?!1\b)\d+"},
            {"name": "c", "type": "regex_match", "pattern": r"hostname (?!lab)\S+"},
            {"name": "d", "type": "must_contain", "pattern": r"hostname\s+(?!Router|Switch)\S+"},
        ]
    )
    rules = json.loads(mod._rewrite(stored))
    assert [r["pattern"] for r in rules] == [
        HOSTNAME_NOT_DEFAULT,
        NATIVE_VLAN_NOT_1,
        r"hostname (?!lab)\S+",
        r"hostname\s+(?!Router|Switch)\S+",
    ]
    assert mod._rewrite(json.dumps([{"type": "regex_match", "pattern": "x"}])) is None
    assert mod._rewrite("not json") is None


def test_unknown_rule_type_fails_closed():
    result = _evaluate_rule({"type": "sorcery", "pattern": "x"}, "x")
    assert result["passed"] is False
    assert "Unknown rule type" in result["detail"]


def _console_login_rule() -> dict:
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    for _name, _desc, _sev, rules in BUILTIN_PROFILES:
        for rule in rules:
            if rule["name"] == "Login local for console fallback":
                return rule
    raise AssertionError("builtin console login rule not found")


def test_console_login_rule_matches_login_inside_con_block():
    rule = _console_login_rule()
    cfg = "line con 0\n exec-timeout 5 0\n login authentication default\nline vty 0 4\n login local\n"
    assert _evaluate_rule(rule, cfg)["passed"] is True
    assert _evaluate_rule(rule, cfg.replace("\n", "\r\n"))["passed"] is True


def test_console_login_rule_ignores_login_in_later_sections():
    # The vty block's "login local" must not satisfy the console check when
    # the con 0 block itself has no login directive.
    rule = _console_login_rule()
    cfg = "line con 0\n exec-timeout 5 0\nline vty 0 4\n login local\n"
    assert _evaluate_rule(rule, cfg)["passed"] is False


# ── Fix guidance (netcontrol.compliance_guidance) ────────────────────────────


def _builtin_fixable_rules() -> list[tuple[str, dict]]:
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    return [(name, rule) for name, _d, _s, rules in BUILTIN_PROFILES for rule in rules if rule.get("remediation")]


def test_every_builtin_fix_has_description_impact_and_risk():
    from routes.builtin_compliance_guidance import REMEDIATION_GUIDANCE, RISK_LEVELS

    fixable = _builtin_fixable_rules()
    assert fixable
    for profile_name, rule in fixable:
        where = f"{profile_name} / {rule['name']}"
        assert len(rule.get("remediation_description") or "") > 20, where
        assert len(rule.get("remediation_impact") or "") > 20, where
        assert rule.get("remediation_risk") in RISK_LEVELS, where
    # No guidance entry is left without a rule to describe.
    assert set(REMEDIATION_GUIDANCE) == {rule["name"] for _p, rule in fixable}


def test_builtin_fixes_that_can_cut_access_are_high_risk():
    risk = {rule["name"]: rule["remediation_risk"] for _p, rule in _builtin_fixable_rules()}
    for name in (
        "VTY requires SSH",
        "No Telnet on VTY lines",
        "AAA new-model enabled",
        "AAA authentication login defined",
        "BPDU guard enabled",
        "Dynamic ARP inspection enabled",
        "No default OSPF passive interface",
        "CDP disabled globally (or per-interface)",
    ):
        assert risk[name] == "high", name
    assert risk["SSH timeout configured"] == "low"


def test_builtin_fixes_with_example_addresses_need_editing():
    from netcontrol.compliance_guidance import remediation_placeholders, with_guidance

    for _p, rule in _builtin_fixable_rules():
        if remediation_placeholders(rule["remediation"]):
            assert rule.get("remediation_needs_edit") is True, rule["name"]
            assert with_guidance(rule)["remediation_needs_edit"] is True


def test_guidance_fallback_fills_a_stored_copy_of_a_builtin_rule():
    from netcontrol.compliance_guidance import with_guidance

    stored = {
        "name": "NTP server configured",
        "type": "regex_match",
        "pattern": r"ntp server\s+\S+",
        "remediation": ["ntp server 192.0.2.50 prefer"],
    }
    out = with_guidance(stored, "CIS IOS Hardening - Control Plane")
    assert out["remediation_risk"] == "low"
    assert "example address" in out["remediation_impact"]
    assert out["remediation_needs_edit"] is True
    assert out["remediation_placeholders"] == ["192.0.2.50"]
    # The stored rule is not changed in place.
    assert "remediation_risk" not in stored


def test_guidance_fallback_keeps_the_rules_own_fields_and_edited_commands():
    from netcontrol.compliance_guidance import with_guidance

    stored = {
        "name": "SNMP contact set",
        "remediation": ["snmp-server contact noc-team"],
        "remediation_risk": "medium",
    }
    out = with_guidance(stored, "Some custom profile")
    assert out["remediation_risk"] == "medium"
    assert out["remediation_description"]  # filled by rule name
    # Edited commands no longer hold the built-in example value.
    assert out["remediation_needs_edit"] is False
    # computed=False fills stored fields only (what the rule editor saves).
    plain = with_guidance(stored, "Some custom profile", computed=False)
    assert "remediation_placeholders" not in plain and "remediation_needs_edit" not in plain


def test_custom_rule_without_guidance_gets_placeholder_detection_only():
    from netcontrol.compliance_guidance import with_guidance

    out = with_guidance({"name": "custom-dns", "remediation": ["ip name-server <dns-server>", "ip host a 203.0.113.9"]})
    assert "remediation_risk" not in out and "remediation_description" not in out
    assert out["remediation_placeholders"] == ["<dns-server>", "203.0.113.9"]
    assert out["remediation_needs_edit"] is True
    assert with_guidance({"name": "no-fix"}) == {"name": "no-fix"}


def test_validate_remediation_fields():
    from netcontrol.compliance_guidance import validate_remediation_fields

    ok = [
        {"name": "a", "remediation": ["no ip http server"], "remediation_risk": "low", "remediation_needs_edit": False}
    ]
    assert validate_remediation_fields(ok) is None
    assert "remediation_risk" in validate_remediation_fields([{"name": "a", "remediation_risk": "severe"}])
    assert "line break" in validate_remediation_fields([{"name": "a", "remediation": ["a\nb"]}])
    assert "true or false" in validate_remediation_fields([{"name": "a", "remediation_needs_edit": "yes"}])
    assert "at most" in validate_remediation_fields([{"name": "a", "remediation_impact": "x" * 5000}])


def test_related_config_lines_returns_section_headers_and_matching_lines():
    from netcontrol.compliance_guidance import related_config_lines

    cfg = (
        "hostname sw1\n!\nline con 0\n exec-timeout 0 0\nline vty 0 4\n exec-timeout 5 0\n"
        " transport input telnet\nline vty 5 15\n transport input all\n"
        "snmp-server community public RO\n"
    )
    rule = {"remediation": ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"]}
    assert related_config_lines(rule, cfg) == [
        "line vty 0 4",
        " transport input telnet",
        "line vty 5 15",
        " transport input all",
    ]
    snmp = {
        "type": "must_not_contain",
        "pattern": "snmp-server community public",
        "remediation": ["no snmp-server community public"],
    }
    assert related_config_lines(snmp, cfg) == ["snmp-server community public RO"]
    assert related_config_lines(rule, cfg, limit=1) == ["line vty 0 4"]


# ── Rules that only concern some devices ─────────────────────────────────


def _builtin_host_rules() -> dict[str, dict]:
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    return {rule["name"]: rule for _n, _d, _s, rules in BUILTIN_PROFILES for rule in rules if rule["type"] != "meraki"}


# A router that runs none of the optional features, and one line (or more)
# that makes each kind of rule apply without satisfying it.
PLAIN_ROUTER = "hostname r1\ninterface Loopback0\n ip address 192.0.2.1 255.255.255.255\nline vty 0 4\n"
APPLIES = {
    "OSPF authentication configured": "router ospf 10\n",
    "No default OSPF passive interface": "router ospf 10\n",
    "EIGRP authentication configured": "router eigrp 1\n",
    "BGP neighbor password set": "router bgp 65001\n",
    "Prefix lists or route maps on BGP": "router bgp 65001\n",
    "AES-256 or AES-GCM in use": "crypto isakmp policy 10\n",
    "IKEv2 preferred over IKEv1": "crypto map VPN 10 ipsec-isakmp\n",
    "SHA-256 or higher hash": "crypto ikev1 policy 10\n",
    "DH group 14 or higher": "crypto ipsec transform-set T esp-3des\n",
    "IPsec lifetime reasonable": "crypto ikev2 policy P\n",
    "STP portfast on access ports": "interface Gi1/0/1\n switchport mode access\n",
    "BPDU guard enabled": "interface Gi1/0/1\n switchport access vlan 10\n",
    "STP root guard or loop guard": "spanning-tree mode rapid-pvst\n",
    "DHCP snooping enabled": "interface Gi1/0/1\n switchport mode access\n",
    "Dynamic ARP inspection enabled": "spanning-tree mode pvst\n",
    "Storm control configured": "interface Gi1/0/1\n switchport mode access\n",
    "Unused ports shutdown": "spanning-tree mode pvst\ninterface GigabitEthernet1/0/1\n!\n",
    "VTP mode transparent or off": "spanning-tree mode pvst\n",
    "Port security enabled on access ports": "interface Gi1/0/1\n switchport access vlan 10\n",
    "Native VLAN is not VLAN 1": "interface Gi1/0/1\n switchport mode trunk\n",
    "SNMPv3 configured": "snmp-server community x RO\n",
    "SNMPv3 auth-priv group": "snmp-server community x RO\n",
    "SNMPv3 user configured": "snmp-server user u g v3 auth md5 x\n",
    "SNMP trap host configured": "snmp-server community x RO\n",
    "SNMP contact set": "snmp-server community x RO\n",
    "SNMP location set": "snmp-server community x RO\n",
    "SNMP community with ACL restriction": "snmp-server community x RO\n",
    "NTP authentication enabled": "ntp server 192.0.2.5\n",
    "SSH auth retries limited": "ip ssh authentication-retries 5\n",
    "HTTPS server disabled (or secured)": "ip http secure-server\n",
    "LLDP disabled globally (or per-interface)": "lldp run\n",
    "uRPF configured on untrusted interfaces": (
        "interface GigabitEthernet0/0\n description wan\n ip address 198.51.100.1 255.255.255.0\n"
    ),
}


def test_every_builtin_condition_is_covered():
    from netcontrol.compliance_guidance import validate_remediation_fields

    conditional = {name for name, rule in _builtin_host_rules().items() if rule.get("applies_if")}
    assert conditional == set(APPLIES)
    assert all(_builtin_host_rules()[name]["applies_when"] for name in APPLIES)
    # A profile editor saves them back.
    assert validate_remediation_fields(list(_builtin_host_rules().values())) is None


def test_builtin_rules_fail_only_where_they_apply():
    rules = _builtin_host_rules()
    for name, lines in APPLIES.items():
        absent = _evaluate_rule(rules[name], PLAIN_ROUTER)
        assert absent["passed"] is True and absent["not_applicable"] is True, name
        assert absent["detail"].startswith("Not applicable: only checked when"), name
        present = _evaluate_rule(rules[name], PLAIN_ROUTER + lines)
        assert present["passed"] is False and "not_applicable" not in present, name
        crlf = _evaluate_rule(rules[name], (PLAIN_ROUTER + lines).replace("\n", "\r\n"))
        assert crlf["passed"] is False, name


def test_lookalike_config_lines_do_not_make_a_rule_apply():
    rules = _builtin_host_rules()
    config = PLAIN_ROUTER + (
        "crypto pki trustpoint TP\nspanning-tree extend system-id\nno snmp-server community x\nrouter ospfv3 1\n"
    )
    for name in (
        "AES-256 or AES-GCM in use",
        "BPDU guard enabled",
        "Unused ports shutdown",
        "SNMP contact set",
        "OSPF authentication configured",
    ):
        assert _evaluate_rule(rules[name], config).get("not_applicable") is True, name
    # A switch managed on an SVI does not route.
    svi = "spanning-tree mode pvst\ninterface Vlan1\n ip address 192.0.2.9 255.255.255.0\n"
    assert _evaluate_rule(rules["uRPF configured on untrusted interfaces"], svi).get("not_applicable") is True


def test_a_condition_never_hides_a_pass_or_a_doubtful_failure():
    rule = {"name": "x", "type": "must_contain", "pattern": "feature x", "applies_if": "^feature y"}
    assert _evaluate_rule(rule, "feature x\n").get("not_applicable") is None
    assert _evaluate_rule(rule, "hostname a\n")["detail"].endswith("the configuration matches ^feature y")
    # No config, a condition that does not compile, and one turned off: still a failure.
    assert _evaluate_rule(rule, "\n")["passed"] is False
    assert _evaluate_rule({**rule, "applies_if": "("}, "hostname a\n")["passed"] is False
    assert _evaluate_rule({**rule, "applies_if": ""}, "hostname a\n")["passed"] is False


def test_stored_copies_of_builtin_rules_get_the_condition():
    from netcontrol.compliance_guidance import rule_condition, with_guidance

    name = "No default OSPF passive interface"
    full = _builtin_host_rules()[name]
    stored = {k: full[k] for k in ("name", "type", "pattern", "remediation")}
    assert _evaluate_rule(stored, PLAIN_ROUTER)["not_applicable"] is True
    assert with_guidance(stored)["applies_if"] == full["applies_if"]
    # An edited pattern is the user's own rule; an empty condition opts out.
    assert rule_condition({**stored, "pattern": "passive-interface default"}) == ("", "")
    assert rule_condition({**stored, "applies_if": ""}) == ("", "")


def test_validate_condition_fields():
    from netcontrol.compliance_guidance import validate_remediation_fields
    from netcontrol.routes.compliance import validate_regex_rules

    rule = {"name": "a", "type": "must_contain", "pattern": "b"}
    assert validate_regex_rules([{**rule, "applies_if": "^router ospf"}]) is None
    assert "invalid regex" in validate_regex_rules([{**rule, "applies_if": "(?!x)y"}])
    assert "applies_if must be text" in validate_regex_rules([{**rule, "applies_if": 3}])
    assert "applies_when" in validate_remediation_fields([{**rule, "applies_when": "x" * 600}])


def test_missing_router_sections():
    from netcontrol.compliance_guidance import missing_router_sections

    commands = ["router ospf 1", "passive-interface default"]
    assert missing_router_sections(commands, "router ospf 10\n") == ["router ospf 1"]
    assert missing_router_sections(commands, "router ospf 1 vrf BLUE\n") == []
    assert missing_router_sections(["ip routing"], "") == []


async def test_not_applicable_rules_are_left_out_of_the_score(monkeypatch):
    import json
    from types import SimpleNamespace

    import netcontrol.routes.compliance as compliance

    async def fake_config(*_a, **_kw):
        return SimpleNamespace(config_text=PLAIN_ROUTER)

    monkeypatch.setattr(compliance, "get_device_config", fake_config)
    rules = [
        _builtin_host_rules()["OSPF authentication configured"],
        {"name": "Hostname", "type": "must_contain", "pattern": "hostname r1"},
    ]
    result = await compliance._evaluate_host_compliance({"id": 1}, {"rules": json.dumps(rules)}, {})
    assert (result["status"], result["total_rules"], result["passed_rules"], result["failed_rules"]) == (
        "compliant",
        1,
        1,
        0,
    )
    assert [f.get("not_applicable") for f in json.loads(result["findings"])] == [True, None]


# ── Built-in patterns, defaults and fixes ─────────────────────────────────


def test_settings_at_their_safe_default_do_not_fail():
    rules = _builtin_host_rules()
    for name in (
        "SSH auth retries limited",
        "Console timeout set",
        "VTY timeout set",
        "HTTPS server disabled (or secured)",
        "LLDP disabled globally (or per-interface)",
        "CEF enabled",
        "No IP directed broadcast",
    ):
        assert _evaluate_rule(rules[name], PLAIN_ROUTER)["passed"] is True, name


STRONG_IKEV1 = "crypto isakmp policy 10\n encr aes 256\n hash sha256\n authentication pre-share\n group 14\n"
BUILTIN_PATTERN_CASES = [
    ("CEF enabled", "no ip cef\n", False),
    ("CEF enabled", "ip cef\n", True),
    ("No IP directed broadcast", "interface Vlan10\n ip directed-broadcast\n", False),
    ("No IP directed broadcast", "interface Vlan10\n no ip directed-broadcast\n", True),
    ("No IP proxy ARP (global or interface)", "ip arp proxy disable\n", True),
    ("No IP proxy ARP (global or interface)", "no ip arp proxy disable\n", False),
    ("Console timeout set", "line con 0\n exec-timeout 5 0\n", True),
    ("Console timeout set", "line con 0\n exec-timeout 0 30\n", True),
    ("Console timeout set", "line con 0\n exec-timeout 0 0\nline vty 0 4\n exec-timeout 5 0\n", False),
    ("VTY timeout set", "line vty 0 4\n exec-timeout 5 0\nline vty 5 15\n exec-timeout 0 0\n", False),
    ("VTY timeout set", "line con 0\n exec-timeout 0 0\nline vty 0 4\n exec-timeout 0 30\n", True),
    ("No Telnet on VTY lines", "line vty 0 4\n transport input ssh\nline vty 5 15\n transport input all\n", False),
    ("No Telnet on VTY lines", "line vty 0 4\n transport input ssh telnet\n", False),
    ("No Telnet on VTY lines", "line aux 0\n transport input all\nline vty 0 4\n transport input ssh\n", True),
    ("VTY requires SSH", "line vty 0 4\n transport input ssh\nline vty 5 15\n transport input ssh\n", True),
    ("VTY requires SSH", "line vty 0 4\n transport input ssh\nline vty 5 15\n login local\n", False),
    ("VTY requires SSH", "line vty 0 4\n transport input ssh\nline vty 5 15\n transport input none\n", True),
    ("VTY requires SSH", "line vty 0 4\n transport input telnet ssh\n", False),
    ("VTY requires SSH", "line vty 0 4\nline aux 0\n transport input ssh\n", False),
    ("VTY requires SSH", "hostname r1\n", False),
    (
        "VTY access-class applied",
        "ip access-list standard MGMT\nline vty 0 4\n access-class MGMT in\nline vty 5 15\n access-class MGMT in\n",
        True,
    ),
    ("VTY access-class applied", "line vty 0 4\n access-class MGMT in\nline vty 5 15\n transport input ssh\n", False),
    (
        "VTY access-class applied",
        "ip access-list standard MGMT\nipv6 access-list V6\n"
        "line vty 0 4\n access-class MGMT in vrf-also\nline vty 5 15\n ipv6 access-class V6 in\n",
        True,
    ),
    ("VTY access-class applied", "line vty 0 4\n access-class MGMT out\n", False),
    ("VTY access-class applied", "line vty 0 4\nline aux 0\n access-class MGMT in\n", False),
    ("VTY access-class applied", "hostname r1\n", False),
    ("Control-plane policing applied", "control-plane\n service-policy input COPP-POLICY\n", True),
    ("Control-plane policing applied", "control-plane\n service-policy output COPP-POLICY\n", False),
    ("Control-plane policing applied", "control-plane\n!\nhostname r1\n", False),
    ("Control-plane policing applied", "hostname r1\n", False),
    (
        "Control-plane policing applied",
        "control-plane\n service-policy input COPP-POLICY\ncontrol-plane host\n management-interface Vlan1 allow ssh\n",
        True,
    ),
    ("Control-plane policing applied", "control-plane host\n service-policy input COPP-POLICY\n", False),
    ("HTTPS server disabled (or secured)", "ip http secure-server\n", False),
    ("HTTPS server disabled (or secured)", "ip http secure-server\nip http access-class ipv4 MGMT\n", True),
    ("HTTPS server disabled (or secured)", "no ip http secure-server\n", True),
    ("No DES encryption policies", "crypto isakmp policy 10\n encr des\n", False),
    ("No DES encryption policies", "crypto ipsec transform-set T esp-des esp-sha-hmac\n", False),
    ("No DES encryption policies", "crypto isakmp policy 10\n encr 3des\n", True),
    ("No DES encryption policies", "crypto ikev2 policy 1\n encryption aes-256\n no encryption des\n", True),
    ("No DES encryption policies", "crypto ikev2 policy 1\n encryption aes-256 des\n", False),
    # An IKEv1 policy with no encryption line runs DES, and the config does not say so.
    ("No DES encryption policies", "crypto isakmp policy 10\n", False),
    ("No DES encryption policies", "crypto isakmp policy 10\n hash sha256\n group 14\n!\nhostname r1\n", False),
    ("No DES encryption policies", f"{STRONG_IKEV1}crypto isakmp policy 20\n group 14\n\ninterface Vlan1\n", False),
    ("No DES encryption policies", f"{STRONG_IKEV1}crypto isakmp key x address 192.0.2.1\n", True),
    ("No DES encryption policies", "crypto isakmp policy 10\n hash md5\n encryption aes\ninterface Vlan1\n", True),
    ("No DES encryption policies", "crypto isakmp profile P\n match identity group G\n", True),
    # Nor the SHA-1 or DH group 1 it runs with no hash or group line.
    ("No default hash or DH group in IKEv1", STRONG_IKEV1, True),
    ("No default hash or DH group in IKEv1", "crypto isakmp policy 10\n encr aes 256\n group 14\n", False),
    ("No default hash or DH group in IKEv1", "crypto isakmp policy 10\n encr aes 256\n hash sha256\n", False),
    ("No default hash or DH group in IKEv1", f"{STRONG_IKEV1}crypto isakmp policy 20\n encr aes\n!\n", False),
    ("No default hash or DH group in IKEv1", "crypto ikev2 proposal P\n encryption aes-gcm-256\n", True),
    # Every IKE policy, and every choice a policy allows.
    ("SHA-256 or higher hash", STRONG_IKEV1, True),
    ("SHA-256 or higher hash", f"{STRONG_IKEV1}crypto isakmp policy 20\n hash md5\n", False),
    ("SHA-256 or higher hash", f"{STRONG_IKEV1}crypto isakmp policy 20\n encr aes\n group 14\n", False),
    ("SHA-256 or higher hash", "crypto ikev2 proposal P\n integrity sha512 sha256\n", True),
    ("SHA-256 or higher hash", "crypto ikev2 proposal P\n integrity sha256 sha1\n", False),
    ("SHA-256 or higher hash", "crypto ikev2 proposal P\n encryption aes-gcm-256\n prf sha384\n", True),
    ("SHA-256 or higher hash", "crypto ikev2 proposal P\n encryption aes-gcm-256\n prf sha1\n", False),
    ("SHA-256 or higher hash", "crypto ikev2 proposal P\n integrity sha1\n prf sha256\n", False),
    ("SHA-256 or higher hash", "crypto ikev2 policy 1\n encryption aes-gcm-256\n integrity null\n prf sha256\n", True),
    ("SHA-256 or higher hash", "crypto ikev2 policy 1\n encryption aes-256\n integrity sha\n", False),
    (
        "SHA-256 or higher hash",
        "crypto ikev2 proposal P\n integrity sha256\ncrypto ikev2 policy 10\n proposal P\n",
        True,
    ),
    ("SHA-256 or higher hash", "crypto ikev2 policy 10\n proposal default\n", False),
    ("SHA-256 or higher hash", "crypto ipsec transform-set T esp-aes 256 esp-sha256-hmac\n", False),
    ("DH group 14 or higher", STRONG_IKEV1, True),
    ("DH group 14 or higher", f"{STRONG_IKEV1}crypto isakmp policy 20\n group 2\n", False),
    ("DH group 14 or higher", f"{STRONG_IKEV1}crypto isakmp policy 20\n hash sha256\n", False),
    ("DH group 14 or higher", "crypto ikev2 proposal P\n group 19 14\ncrypto ikev2 policy Q\n proposal P\n", True),
    ("DH group 14 or higher", "crypto ikev2 policy 1\n group 21 20 5\n", False),
    ("DH group 14 or higher", "crypto ikev2 policy 1\n group 31\ncrypto ikev1 policy 1\n group 2\n", False),
    ("No 3DES-only crypto maps", "crypto isakmp policy 10\n encr 3des\n", False),
    ("No 3DES-only crypto maps", "crypto ipsec ikev1 transform-set T esp-3des esp-sha-hmac\n", False),
    ("No 3DES-only crypto maps", "crypto ipsec transform-set T esp-aes 256 esp-sha256-hmac\n", True),
    ("No MD5 authentication", "crypto isakmp policy 10\n hash md5\n", False),
    ("No MD5 authentication", "crypto ikev2 proposal P\n integrity sha256 md5\n", False),
    ("No MD5 authentication", "crypto ipsec transform-set T esp-aes esp-md5-hmac\n", False),
    ("No MD5 authentication", "interface Vlan1\n standby 1 authentication md5 key-string x\n", False),
    ("No MD5 authentication", "ntp authentication-key 1 md5 x 7\ncrypto isakmp policy 1\n hash sha256\n", True),
    ("BPDU guard enabled", "spanning-tree portfast edge bpduguard default\n", True),
    ("STP root guard or loop guard", "spanning-tree loopguard default\n", True),
    ("uRPF configured on untrusted interfaces", "interface Gi0/0\n ip verify unicast reverse-path\n", True),
    ("DNS server configured", "ip name-server vrf Mgmt 192.0.2.53\n", True),
    ("SNMPv3 user configured", "snmp-server user u g auth sha x\n", True),
    ("AES-256 or AES-GCM in use", "crypto isakmp policy 10\n encr aes 256\n", True),
    ("AES-256 or AES-GCM in use", "crypto isakmp policy 10\n encr aes\n", False),
    ("AES-256 or AES-GCM in use", "crypto isakmp policy 10\n encr aes 192\n", False),
    ("AES-256 or AES-GCM in use", "crypto ikev2 proposal P\n encryption aes-cbc-128 aes-cbc-256\n", True),
    ("AES-256 or AES-GCM in use", "crypto ikev2 proposal P\n encryption aes-gcm-256\n", True),
    ("AES-256 or AES-GCM in use", "crypto ikev2 policy 1\n encryption aes-256\n", True),
    ("AES-256 or AES-GCM in use", "crypto ipsec transform-set T esp-aes 256 esp-sha256-hmac\n", True),
    ("No default OSPF passive interface", "router ospf 1\n passive-interface default\n", True),
    ("No default OSPF passive interface", "router ospf 1\n no passive-interface Vlan10\n", False),
    ("No default OSPF passive interface", "router ospf 1\nrouter eigrp 1\n passive-interface default\n", False),
    ("Crypto key generated", "ip ssh version 2\n", True),
    ("Crypto key generated", "line vty 0 4\n transport input ssh\n", True),
    ("Crypto key generated", "line vty 0 4\n transport input telnet\n", False),
]


def test_builtin_patterns_read_valid_syntax():
    rules = _builtin_host_rules()
    for name, config, ok in BUILTIN_PATTERN_CASES:
        for text in (config, config.replace("\n", "\r\n")):
            result = _evaluate_rule(rules[name], text)
            assert (result["passed"], "not_applicable" in result) == (ok, False), (name, text)


PORT_SECURITY, STORM_CONTROL = "Port security enabled on access ports", "Storm control configured"
PORT_RULE_LINES = {
    PORT_SECURITY: " switchport port-security\n",
    STORM_CONTROL: " storm-control broadcast level pps 1k\n",
}
ACCESS_PORT = " switchport access vlan 10\n switchport mode access\n"


def _port_result(name: str, *ports: tuple[str, str], extra: str = "") -> dict:
    """The result of a built-in rule on a switch with these ports, the same with either line ending."""
    config = extra + "".join(f"interface {port}\n{lines}!\n" for port, lines in ports)
    result = _evaluate_rule(_builtin_host_rules()[name], config)
    assert _evaluate_rule(_builtin_host_rules()[name], config.replace("\n", "\r\n")) == result
    return result


def test_port_rules_check_every_access_port():
    for name, line in PORT_RULE_LINES.items():
        good = ("GigabitEthernet1/0/1", ACCESS_PORT + line)
        assert _port_result(name, good)["passed"] is True, name
        for bad in (
            ACCESS_PORT,
            " switchport mode access\n",
            " switchport access vlan 10\n",  # no mode: an access port unless the neighbour trunks
            " switchport voice vlan 20\n",
            f"{ACCESS_PORT} no{line}",
            f"{ACCESS_PORT} description was{line}",
            f"{ACCESS_PORT} switchport port-security maximum 2\n",  # a limit, not the switch that turns it on
        ):
            result = _port_result(name, good, ("GigabitEthernet1/0/2", bad), ("GigabitEthernet1/0/3", bad))
            assert result["passed"] is False, (name, bad)
            assert result["detail"] == "Fails in interface GigabitEthernet1/0/2, interface GigabitEthernet1/0/3"


def test_port_rules_leave_other_ports_out():
    others = (
        ACCESS_PORT + " shutdown\n",
        ACCESS_PORT + " channel-group 1 mode active\n",
        " switchport access vlan 10\n switchport mode trunk\n",
        " switchport access vlan 10\n switchport mode dot1q-tunnel\n",
        " switchport access vlan 10\n no switchport\n ip address 192.0.2.1 255.255.255.0\n",
        " description uplink\n",
        "",
    )
    ports = [(f"GigabitEthernet1/0/{n}", lines) for n, lines in enumerate(others, 2)]
    for name, line in PORT_RULE_LINES.items():
        assert _port_result(name, ("GigabitEthernet1/0/1", ACCESS_PORT + line), *ports)["passed"] is True, name
        # None in use: nothing to check, and nothing proved either.
        unused = _port_result(name, *ports[:5])
        assert (unused["passed"], unused["not_applicable"]) == (True, True), name
        assert unused["detail"] == "Not applicable: every section the rule is about (5) is exempt"
        trunks = _port_result(name, ("Gi1/0/1", " switchport mode trunk\n"), extra="spanning-tree mode mst\n")
        assert trunks["detail"] == "Not applicable: only checked when an access port is configured", name
        # A port with no settings may be an access port: in doubt, a failure.
        for config in (
            "spanning-tree mode mst\ninterface TwentyFiveGigE1/0/1\n!\n",
            "interface GigabitEthernet1/0/1\n!\ninterface GigabitEthernet1/0/2\n switchport mode trunk\n",
        ):
            doubt = _port_result(name, extra=config)
            assert doubt["passed"] is False and doubt["detail"].startswith("No section of the config matches"), name
    channel = ("Port-channel1", ACCESS_PORT)
    assert _port_result(PORT_SECURITY, channel)["not_applicable"] is True
    assert _port_result(STORM_CONTROL, channel)["detail"] == "Fails in interface Port-channel1"


def test_port_security_takes_dot1x_in_its_place():
    for feature in ("authentication", "access-session", "dot1x"):
        port = f"{ACCESS_PORT} {feature} port-control "
        assert _port_result(PORT_SECURITY, ("Gi1/0/1", port + "auto\n"))["passed"] is True, feature
        assert _port_result(PORT_SECURITY, ("Gi1/0/1", port + "force-authorized\n"))["passed"] is False, feature


PORTFAST, BPDU_GUARD = "STP portfast on access ports", "BPDU guard enabled"
ROOT_GUARD, NATIVE_VLAN = "STP root guard or loop guard", "Native VLAN is not VLAN 1"
TRUNK_PORT = " switchport mode trunk\n"


def test_spanning_tree_rules_check_every_access_port():
    for name, lines, bad_lines in (
        (
            PORTFAST,
            ("portfast", "portfast edge", "portfast edge trunk", "port type edge"),
            ("portfast disable", "portfast network", "port type normal", "bpduguard enable"),
        ),
        (BPDU_GUARD, ("bpduguard enable",), ("bpduguard disable", "portfast", "guard root")),
    ):
        for line in lines:
            good = ("Gi1/0/1", f"{ACCESS_PORT} spanning-tree {line}\n")
            assert _port_result(name, good)["passed"] is True, line
            for bad in ("", *(f" spanning-tree {other}\n" for other in bad_lines), f" no spanning-tree {line}\n"):
                result = _port_result(name, good, ("Gi1/0/2", ACCESS_PORT + bad), ("Gi1/0/3", TRUNK_PORT))
                assert (result["passed"], result["detail"]) == (False, "Fails in interface Gi1/0/2"), (name, bad)
        # A switch with no access port in use.
        off = _port_result(name, ("Gi1/0/1", ACCESS_PORT + " shutdown\n"), ("Gi1/0/2", TRUNK_PORT))
        assert (off["passed"], off["not_applicable"]) == (True, True), name


def test_a_global_command_passes_a_spanning_tree_rule():
    access, trunk = ("Gi1/0/1", ACCESS_PORT), ("Gi1/0/1", TRUNK_PORT)
    for name, port, command, override in (
        (PORTFAST, access, "spanning-tree portfast default", "spanning-tree portfast disable"),
        (PORTFAST, access, "spanning-tree portfast edge default", "spanning-tree portfast network"),
        (PORTFAST, access, "spanning-tree port type edge default", "spanning-tree port type normal"),
        (BPDU_GUARD, access, "spanning-tree portfast bpduguard default", "spanning-tree bpduguard disable"),
        (BPDU_GUARD, access, "spanning-tree portfast edge bpduguard default", "spanning-tree bpduguard disable"),
        (BPDU_GUARD, access, "spanning-tree port type edge bpduguard default", "spanning-tree bpduguard disable"),
        (ROOT_GUARD, trunk, "spanning-tree loopguard default", "spanning-tree guard none"),
    ):
        assert _port_result(name, port)["passed"] is False, name
        result = _port_result(name, port, extra=f"{command}\n")
        assert result["passed"] is True and "not_applicable" not in result, command
        off = (port[0].replace("/1", "/2"), f"{port[1]} {override}\n")
        found = _port_result(name, port, off, extra=f"{command}\n")
        assert (found["passed"], found["detail"]) == (False, f"Fails in interface {off[0]}"), command
        for other in (f"no {command}", "spanning-tree mode rapid-pvst", f"! {command}"):
            assert _port_result(name, port, extra=f"{other}\n")["passed"] is False, (name, other)
        # The command's words on a port are not the command.
        assert _port_result(name, (port[0], f"{port[1]} description {command}\n"))["passed"] is False, command


def test_trunk_rules_check_every_trunk_port():
    for name, good_lines, bad_lines in (
        (
            ROOT_GUARD,
            (" spanning-tree guard root\n", " spanning-tree guard loop\n", " spanning-tree port type network\n"),
            ("", " spanning-tree guard none\n", " spanning-tree bpduguard enable\n"),
        ),
        (
            NATIVE_VLAN,
            (" switchport trunk native vlan 999\n", " switchport trunk native vlan 10\n"),
            ("", " switchport trunk native vlan 1\n", " description was switchport trunk native vlan 9\n"),
        ),
    ):
        left_out = (
            ("Gi1/0/5", TRUNK_PORT + " shutdown\n"),
            ("Gi1/0/6", TRUNK_PORT + " channel-group 1 mode active\n"),
            # A port that keeps the trunk settings it once had.
            ("Gi1/0/7", " switchport trunk allowed vlan 10\n switchport mode access\n"),
            ("Gi1/0/8", ACCESS_PORT),
        )
        for line in good_lines:
            good = ("Gi1/0/1", TRUNK_PORT + line)
            assert _port_result(name, good, *left_out)["passed"] is True, (name, line)
            for bad in bad_lines:
                for port in ("Gi1/0/2", "Port-channel1"):
                    result = _port_result(name, good, (port, TRUNK_PORT + bad), *left_out)
                    assert (result["passed"], result["detail"]) == (False, f"Fails in interface {port}"), (name, bad)
        # A port that may become a trunk.
        assert _port_result(name, ("Gi1/0/1", " switchport mode dynamic desirable\n"))["passed"] is False, name
    # No trunk: guard set on the ports that have it, and none at all.
    uplink = ("Gi1/0/1", ACCESS_PORT + " spanning-tree guard loop\n")
    assert _port_result(ROOT_GUARD, uplink, ("Gi1/0/2", ACCESS_PORT))["passed"] is True
    assert _port_result(ROOT_GUARD, ("Gi1/0/2", ACCESS_PORT))["passed"] is False
    assert _port_result(NATIVE_VLAN, ("Gi1/0/2", ACCESS_PORT))["not_applicable"] is True


def test_unused_ports_rule_checks_every_port_that_shows_no_use():
    name = "Unused ports shutdown"
    used, off = ("Gi1/0/1", ACCESS_PORT), ("GigabitEthernet1/0/2", " shutdown\n")
    switch = "spanning-tree mode rapid-pvst\n"
    assert _port_result(name, used, off, extra=switch)["passed"] is True
    for port, lines in (
        ("GigabitEthernet1/0/3", ""),
        ("TwentyFiveGigE1/0/3", ""),
        ("Ethernet1/3", ""),
        ("GigabitEthernet1/0/3", " description UNUSED\n switchport access vlan 999\n"),
        ("GigabitEthernet1/0/3", " description ** not in use **\n"),
        ("GigabitEthernet1/0/3", " description floor-2_spare_port\n"),
        ("GigabitEthernet1/0/3", " description unused\n no shutdown\n"),
    ):
        result = _port_result(name, used, off, (port, lines), extra=switch)
        assert (result["passed"], result["detail"]) == (False, f"Fails in interface {port}"), lines
        assert _port_result(name, used, (port, lines.replace(" no shutdown\n", "") + " shutdown\n"))["passed"] is True
    for port, lines in (
        ("GigabitEthernet1/0/3", " description transparent proxy, reused\n"),
        ("GigabitEthernet1/0/3", " switchport access vlan 10\n"),
        ("AppGigabitEthernet1/0/1", ""),
        ("Port-channel1", ""),
        ("Vlan20", ""),
        ("TenGigabitEthernet1/1/1", TRUNK_PORT),
    ):
        assert _port_result(name, used, off, (port, lines), extra=switch)["passed"] is True, (port, lines)
        none = _port_result(name, used, (port, lines), extra=switch)
        assert none["not_applicable"] is True, (port, lines)
    # A router's port is not a switch port.
    assert _port_result(name, ("GigabitEthernet0/1", ""))["not_applicable"] is True
    # NX-OS: ports stay off until one is turned on.
    nexus = [("Ethernet1/1", ACCESS_PORT + " no shutdown\n"), ("Ethernet1/2", "")]
    default = "system default switchport shutdown\n"
    assert _port_result(name, *nexus)["passed"] is False
    assert _port_result(name, *nexus, extra=default)["passed"] is True
    on = ("Ethernet1/3", " description unused\n no shutdown\n")
    assert _port_result(name, *nexus, on, extra=default)["detail"] == "Fails in interface Ethernet1/3"


def test_urpf_rule_checks_every_untrusted_interface():
    name = "uRPF configured on untrusted interfaces"
    address, check = " ip address 198.51.100.1 255.255.255.0\n", " ip verify unicast source reachable-via rx\n"
    good = ("GigabitEthernet0/0", f" description ISP\n{address}{check}")
    inside = ("GigabitEthernet0/1", " description LAN\n ip address 192.0.2.1 255.255.255.0\n ip nat inside\n")
    assert _port_result(name, good, inside)["passed"] is True
    for port, lines in (
        ("GigabitEthernet0/2", f"{address} ip nat outside\n"),
        ("GigabitEthernet0/2", f"{address} crypto map VPN\n"),
        ("GigabitEthernet0/2", f"{address} zone-member security Z_OUTSIDE\n"),
        ("GigabitEthernet0/2", f" description backup-internet\n{address}"),
        ("GigabitEthernet0/2", f" description WAN2\n{address} no ip verify unicast source reachable-via rx\n"),
        ("Dialer1", " ip address negotiated\n ip nat outside\n"),
        ("Vlan99", f" description to the ISP\n{address}"),
    ):
        result = _port_result(name, good, inside, (port, lines))
        assert (result["passed"], result["detail"]) == (False, f"Fails in interface {port}"), lines
        assert _port_result(name, (port, lines + check))["passed"] is True, lines
    for port, lines in (
        ("GigabitEthernet0/2", f" description ISP\n{address} shutdown\n"),
        ("GigabitEthernet0/2", " description internet uplink\n switchport mode trunk\n"),  # no address of its own
        ("GigabitEthernet0/2", " description WAN\n no ip address\n pppoe-client dial-pool-number 1\n"),
        ("GigabitEthernet0/2", f" description wander\n{address}"),
        ("Tunnel1", f" description WAN to site 2\n{address}"),
    ):
        assert _port_result(name, good, inside, (port, lines))["passed"] is True, (port, lines)
    # Nothing says which interface is untrusted: one that has it passes, none fails.
    assert _port_result(name, ("GigabitEthernet0/0", address + check), inside)["passed"] is True
    none = _port_result(name, inside)
    assert none["passed"] is False and none["detail"].startswith("No section of the config matches")
    assert len(none["detail"]) < 200


def test_port_rules_read_the_template_of_a_port():
    for source, header in (
        (" source template EDGE\n", "template EDGE\n"),
        (" inherit port-profile EDGE\n", "port-profile type ethernet EDGE\n"),
    ):
        for name, line in PORT_RULE_LINES.items():
            # The template may come after the ports, or before them.
            for before in (True, False):

                def result(template: str, port: str, name: str = name, before: bool = before) -> dict:
                    section = f"{header}{template}!\n" + header.replace("EDGE", "OTHER") + f"{line}!\n"
                    config = f"interface Gi1/0/1\n{source}{port}!\n"
                    return _evaluate_rule(_builtin_host_rules()[name], section + config if before else config + section)

                assert result(ACCESS_PORT + line, "")["passed"] is True, (name, source)
                assert result(line, ACCESS_PORT)["passed"] is True, (name, source)
                assert result(ACCESS_PORT, "")["detail"] == "Fails in interface Gi1/0/1", (name, source)


# Lines a device does not show after the fix: they set the default.
HIDDEN_DEFAULTS = {"exec-timeout 10 0", "ip ssh authentication-retries 3", "no lldp run"}
SECTION_STARTS = ("interface ", "line ", "router ", "archive")


def test_regex_not_match_fails_on_any_match_and_when_in_doubt(monkeypatch):
    import netcontrol.routes.compliance as compliance

    rule = {"name": "x", "type": "regex_not_match", "pattern": r"^ exec-timeout 0 0"}
    assert _evaluate_rule(rule, "line vty 0 4\n exec-timeout 5 0\n")["passed"] is True
    found = _evaluate_rule(rule, "line vty 0 4\n exec-timeout 0 0\n")
    assert found["passed"] is False and found["detail"].startswith("Prohibited regex matched")
    assert "Invalid regex" in _evaluate_rule({**rule, "pattern": "("}, "x")["detail"]
    assert "invalid regex" in compliance.validate_regex_rules([{**rule, "pattern": "(?!x)y"}])
    monkeypatch.setattr(compliance, "_MAX_SEARCH", 10)
    cut = _evaluate_rule(rule, "line vty 0 4\n exec-timeout 0 0\n")
    assert cut["passed"] is False and cut["detail"].startswith("Only the first")


def test_findings_name_the_sections_that_fail(monkeypatch):
    import netcontrol.routes.compliance as compliance

    rules = _builtin_host_rules()
    vty = "line vty 0 4\n transport input ssh\nline vty 5 15\n transport input all\n!\nline vty 16 31\n login\n"
    ike = (
        "crypto isakmp policy 10\n group 14\ncrypto isakmp policy 20\n hash sha256\n!\n"
        f"{STRONG_IKEV1.replace('10', '30')}crypto isakmp policy 40\n encr des\n"
    )
    for name, config, detail in (
        ("VTY requires SSH", vty, "Fails in line vty 5 15, line vty 16 31"),
        ("No Telnet on VTY lines", vty, "Prohibited regex matched in line vty 5 15"),
        ("DH group 14 or higher", ike, "Fails in crypto isakmp policy 20, crypto isakmp policy 40"),
        (
            # Policies next to each other, with no line of their own to point at.
            "No DES encryption policies",
            ike,
            "Prohibited regex matched in crypto isakmp policy 10, crypto isakmp policy 20, crypto isakmp policy 40",
        ),
        (
            "No IP directed broadcast",
            "interface Vlan10\n ip directed-broadcast\ninterface Vlan20\n no ip directed-broadcast\n",
            "Prohibited pattern found in interface Vlan10: ip directed-broadcast",
        ),
        ("CEF enabled", "interface Vlan10\n!\nno ip cef\n", "Prohibited pattern found: no ip cef"),
    ):
        for text in (config, config.replace("\n", "\r\n")):
            assert _evaluate_rule(rules[name], text)["detail"] == detail, name

    rule = {"name": "x", "type": "regex_not_match", "pattern": "telnet"}
    # A line outside a section is named itself, its secrets masked.
    assert _evaluate_rule(rule, "a\n!\nip telnet source-interface Vlan1\n")["detail"].endswith(
        " in ip telnet source-interface Vlan1"
    )
    secret = _evaluate_rule(rule, "snmp-server community telnetS3cret RO\n")["detail"]
    assert " in snmp-server community " in secret and "S3cret" not in secret
    # A pattern that runs over several sections: the one its match ends in.
    spans = {**rule, "pattern": r"^line vty[\s\S]*?transport input all"}
    assert _evaluate_rule(spans, vty)["detail"].endswith(" in line vty 5 15")
    many = "".join(f"interface Vlan{n}\n telnet\n telnet\n" for n in range(9))
    assert _evaluate_rule(rule, many)["detail"].endswith("Vlan3, interface Vlan4 and more")
    for odd in ("", " \n telnet", "é\n telnet\n\n", "!\n telnet\n!"):
        list(compliance._matched_sections(compliance._compile_rule_regex("$|telnet"), odd))  # ends


def test_section_match_needs_every_section(monkeypatch):
    import netcontrol.routes.compliance as compliance

    rule = {"name": "x", "type": "section_match", "section": "^interface Gi", "pattern": r"^ +switchport\b"}
    good = _evaluate_rule(rule, "interface Gi0/1\n switchport\n!\ninterface Vlan1\n ip address dhcp\n")
    assert good["passed"] is True and good["detail"] == "Regex matched in every section (1)"
    assert good["section"] == "^interface Gi"
    assert _evaluate_rule(rule, "interface Gi0/1\n switchport\ninterface Gi0/2\n")["passed"] is False
    none = _evaluate_rule(rule, "interface Vlan1\n switchport\n")
    assert none["passed"] is False and none["detail"] == "No section of the config matches: ^interface Gi"
    for bad in ({"section": "("}, {"pattern": "("}):
        assert "Invalid regex" in _evaluate_rule({**rule, **bad}, "x")["detail"]
        assert "invalid regex" in compliance.validate_regex_rules([{**rule, **bad}])
    assert _evaluate_rule({**rule, "section": ""}, "switchport\n")["passed"] is False
    assert compliance.validate_regex_rules([rule]) is None
    assert "needs a section" in compliance.validate_regex_rules([{**rule, "section": ""}])
    # Which of those sections: by what else they hold, and what exempts one.
    some = {**rule, "section_if": r"^ +description user", "section_unless": r"^ +shutdown$"}
    user, off = "interface Gi0/1\n description user\n", "interface Gi0/2\n description user\n shutdown\n"
    other = "interface Gi0/3\n description uplink\n"
    assert _evaluate_rule(some, user + " switchport\n" + off + other)["detail"] == "Regex matched in every section (1)"
    found = _evaluate_rule(some, user + off + other)
    assert found["passed"] is False and found["detail"] == "Fails in interface Gi0/1"
    assert (found["section_if"], found["section_unless"]) == (some["section_if"], some["section_unless"])
    assert _evaluate_rule(some, off + other)["not_applicable"] is True
    none = _evaluate_rule(some, other)
    assert none["passed"] is False and none["detail"].endswith(" ^interface Gi and holds: ^ +description user")
    for field in ("section_if", "section_unless"):
        assert "Invalid regex" in _evaluate_rule({**some, field: "("}, user)["detail"]
        assert "invalid regex" in compliance.validate_regex_rules([{**some, field: "(?!x)y"}])
        assert f"{field} must be text" in compliance.validate_regex_rules([{**some, field: 3}])
    assert compliance.validate_regex_rules([some]) is None
    # A line outside the sections that sets it for all of them, and a section that overrides it.
    by_default = {**rule, "default_if": "^switchport default$", "default_unless": r"^ +switchport off$"}
    on, plain, opted_out = (
        "switchport default\n",
        "interface Gi0/1\n",
        "interface Gi0/2\n no routing\n switchport off\n",
    )
    by_default["pattern"] = r"^ +switchport on$"
    assert _evaluate_rule(by_default, plain)["detail"] == "Fails in interface Gi0/1"
    for config in (on + plain, plain + on, on):
        result = _evaluate_rule(by_default, config.replace("\n", "\r\n"))
        assert (result["passed"], "not_applicable" in result) == (True, False), config
        assert result["detail"] == "Set by default, and no section overrides it"
    assert (result["default_if"], result["default_unless"]) == (by_default["default_if"], by_default["default_unless"])
    assert _evaluate_rule(by_default, on + plain + opted_out)["detail"] == "Fails in interface Gi0/2"
    assert _evaluate_rule(by_default, on + opted_out + " switchport on\n")["passed"] is True
    assert _evaluate_rule(by_default, plain + " switchport default\n")["passed"] is False  # inside a section
    for field in ("default_if", "default_unless"):
        assert "Invalid regex" in _evaluate_rule({**by_default, field: "("}, on)["detail"]
        assert "invalid regex" in compliance.validate_regex_rules([{**by_default, field: "(?!x)y"}])
    monkeypatch.setattr(compliance, "_MAX_SEARCH", 30)
    cut = _evaluate_rule(rule, "interface Gi0/1\n switchport\ninterface Gi0/2\n")
    assert cut["passed"] is False and cut["detail"].startswith("Only the first")


def test_every_builtin_fix_makes_its_rule_pass():
    for profile, rule in _builtin_fixable_rules():
        nested = False
        lines = []
        for command in rule["remediation"]:
            if command.startswith(SECTION_STARTS):
                nested = True
                lines.append(command)
            elif command not in HIDDEN_DEFAULTS:
                lines.append(f" {command}" if nested else command)
        # Whatever makes the rule apply, without its failing lines.
        context = "spanning-tree mode rapid-pvst\nntp server 192.0.2.5\nsnmp-server community x RO\n"
        result = _evaluate_rule(rule, context + "\n".join(lines) + "\n")
        assert result["passed"] is True, (profile, rule["name"])


def test_interface_fixes_name_an_interface_and_wait_for_an_edit():
    from netcontrol.compliance_guidance import with_guidance

    for name in ("No IP directed broadcast", "uRPF configured on untrusted interfaces"):
        rule = with_guidance(_builtin_host_rules()[name])
        assert rule["remediation"][0].startswith("interface <"), name
        assert rule["remediation_needs_edit"] is True and rule["remediation_placeholders"], name
    assert (
        with_guidance(_builtin_host_rules()["No IP proxy ARP (global or interface)"])["remediation_needs_edit"] is False
    )


def test_vty_fixes_go_to_every_vty_block_of_the_device():
    from netcontrol.compliance_guidance import commands_for_every_vty as fitted, every_vty_settings

    config = (
        "hostname sw1\nline con 0\n exec-timeout 0 0\nline vty 0 4\n transport input telnet\n"
        "line vty 5 15\n transport input ssh\nline vty 16 31\n transport input all\n!\nend\n"
    )
    for name in ("No Telnet on VTY lines", "VTY requires SSH", "VTY timeout set"):
        commands = _builtin_host_rules()[name]["remediation"]
        setting = commands[1]
        assert every_vty_settings(commands) == [setting], name
        want = [line for block in ("0 4", "5 15", "16 31") for line in (f"line vty {block}", setting)]
        for text in (config, config.replace("\n", "\r\n")):
            assert fitted(commands, text) == want, name
        # Only lines the device has, so a push never creates any; no block read: as written.
        assert fitted(commands, "line vty 0 4\n login local\n") == ["line vty 0 4", setting], name
        assert fitted(commands, "line vty 0\nline vty 1 4\n") == ["line vty 0", setting, "line vty 1 4", setting]
        assert fitted(commands, "hostname sw1\n") == commands, name

    # A fix for chosen lines, or one that is about more than VTY lines, is sent as written.
    for own in (
        ["line vty 0 4", "transport input ssh"],
        ["line vty 5 15", "transport input ssh"],
        ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input none"],
        ["ip ssh version 2", "line vty 0 15", "transport input ssh"],
        ["line vty 0 15"],
        ["no ip http server"],
    ):
        assert every_vty_settings(own) == [] and fitted(own, config) == own
    assert fitted(["line vty 0 15", "login local"], config)[-2:] == ["line vty 16 31", "login local"]


def test_vty_fixes_do_not_loosen_a_stricter_block():
    from netcontrol.compliance_guidance import commands_for_every_vty as fitted

    ssh = ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"]
    closed = "line vty 0 4\n transport input telnet\nline vty 5 98\n transport input none\n"
    assert fitted(ssh, closed) == ["line vty 0 4", "transport input ssh"]
    idle = ["line vty 0 15", "exec-timeout 10 0"]
    config = "".join(
        f"line vty {n}\n exec-timeout {value}\n" for n, value in enumerate(("0 0", "5 0", "10 1", "0 30", "10"))
    )
    assert fitted(idle, config) == ["line vty 0", "exec-timeout 10 0", "line vty 2", "exec-timeout 10 0"]
    both = [*idle, "transport input ssh"]
    assert fitted(both, "line vty 0 4\n exec-timeout 5 0\n") == ["line vty 0 4", "transport input ssh"]


def test_migration_0187_brings_stored_copies_to_the_builtin_rules():
    import importlib
    import json

    mod = importlib.import_module("routes.migrations.0187_compliance_builtin_rule_fixes")
    builtin = _builtin_host_rules()
    stored = []
    # The port rules, which checked a line anywhere.
    port_rules = {PORTFAST, BPDU_GUARD, ROOT_GUARD, NATIVE_VLAN, PORT_SECURITY, STORM_CONTROL}
    port_rules |= {"Unused ports shutdown", "uRPF configured on untrusted interfaces"}
    assert port_rules <= {name for name, _type, _pattern in mod._REWRITES}
    for (name, rule_type, pattern), change in mod._REWRITES.items():
        stored.append({"name": name, "type": rule_type, "pattern": pattern, "remediation": change.get("old_fix")})
    rewritten = {r["name"]: r for r in json.loads(mod._rewrite(json.dumps(stored)))}
    # 0189 takes one of them further.
    later = importlib.import_module("routes.migrations.0189_compliance_config_checks")
    now = {r["name"]: r for r in json.loads(later._rewrite(json.dumps(list(rewritten.values()))))}
    for name, rule in now.items():
        fields = ("type", "section", "section_if", "section_unless", "default_if", "default_unless", "pattern", "check")
        assert all(rule.get(key) == builtin[name].get(key) for key in fields), name
        if rule["remediation"]:
            assert rule["remediation"] == builtin[name]["remediation"], name
    assert mod._rewrite(json.dumps(list(rewritten.values()))) is None  # idempotent

    # Edited rules and commands are the user's own.
    proxy = {"name": "No IP proxy ARP (global or interface)", "type": "regex_match", "pattern": r"no ip proxy-arp"}
    edited = {**proxy, "remediation": ["interface Vlan10", "no ip proxy-arp"], "remediation_needs_edit": True}
    out = json.loads(mod._rewrite(json.dumps([edited])))[0]
    assert out["remediation"] == edited["remediation"] and out["remediation_needs_edit"] is True
    assert mod._rewrite(json.dumps([{**proxy, "pattern": "no ip proxy"}, {**proxy, "name": "Mine"}])) is None
    # Guidance about the old commands goes with them.
    old = {
        **proxy,
        "remediation": ["no ip proxy-arp"],
        "remediation_impact": "'no ip proxy-arp' is an interface command (the global form ...",
        "remediation_needs_edit": True,
    }
    out = json.loads(mod._rewrite(json.dumps([old])))[0]
    assert "remediation_impact" not in out and "remediation_needs_edit" not in out
    assert mod._rewrite("not json") is None
    # Text that says a VTY fix stops at line 15 is read from the built-in instead; the user's own stays.
    vty = {k: builtin["VTY timeout set"][k] for k in ("name", "type", "pattern", "remediation")}
    old = {**vty, "remediation_description": "Logs idle SSH/Telnet sessions out after 10 minutes on VTY lines 0-15."}
    assert "remediation_description" not in json.loads(mod._rewrite(json.dumps([old])))[0]
    assert mod._rewrite(json.dumps([{**old, "remediation": ["line vty 0 4", "exec-timeout 5 0"]}])) is None
    assert mod._rewrite(json.dumps([{**vty, "remediation_description": "Ours."}])) is None
