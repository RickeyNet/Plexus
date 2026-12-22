"""
builtin_compliance_profiles.py - Preloaded compliance rule sets.

Used by seed.py on first install and by the compliance API to load
built-in profiles into existing installations on demand.

Each profile is a tuple of (name, description, severity, rules).
Rules include optional 'remediation' lists of IOS commands.
Rules with remediation=None require manual/environment-specific fixes.
A rule about a feature a device may not use names the condition it applies
under (the _IF_* constants), so it is not a failure where it has no meaning.

Regex patterns run through RE2 (routes.user_regex), which has no
lookarounds or backreferences, so negative checks are spelled out below.
A config_check rule names a check of netcontrol.compliance_checks instead.

What each remediation does, its impact and risk live in
routes.builtin_compliance_guidance and are merged into the rules here.
"""

from routes.builtin_compliance_guidance import REMEDIATION_GUIDANCE

# A trunk native VLAN other than exactly VLAN 1.
NATIVE_VLAN_NOT_1 = r"switchport trunk native vlan\s+(?:[02-9]|1\d)\d*"

# A hostname that does not start with the IOS defaults "Router" or "Switch"
# (case-insensitive at match time). Each branch matches a prefix of one of
# the words that then ends (\b) or diverges from it.
HOSTNAME_NOT_DEFAULT = (
    r"hostname\s+(?:[^\srs]\S*"
    r"|r(?:\b|[^\so]\S*|o(?:\b|[^\su]\S*|u(?:\b|[^\st]\S*|t(?:\b|[^\se]\S*|e(?:\b|[^\sr]\S*)))))"
    r"|s(?:\b|[^\sw]\S*|w(?:\b|[^\si]\S*|i(?:\b|[^\st]\S*|t(?:\b|[^\sc]\S*|c(?:\b|[^\sh]\S*))))))"
)

# Conditions: what a device's config must hold for a rule to concern it
# (compliance_guidance.rule_condition). A rule that fails on a device without
# it is "not applicable". Only a feature whose absence the config proves
# belongs here: a missing baseline control is a finding.
_IF_OSPF = {"applies_if": r"^router ospf\b", "applies_when": "OSPF is configured"}
_IF_EIGRP = {"applies_if": r"^router eigrp\b", "applies_when": "EIGRP is configured"}
_IF_BGP = {"applies_if": r"^router bgp\b", "applies_when": "BGP is configured"}
_IF_VPN = {
    "applies_if": (
        r"^crypto (isakmp (policy|key|profile)|ikev1 (policy|enable)|ikev2 (policy|proposal|profile|keyring|enable)"
        r"|ipsec (transform-set|profile|ikev[12])|map|dynamic-map|gdoi)\b"
    ),
    "applies_when": "a VPN (IKE or IPsec) is configured",
}
_IF_SWITCH = {
    "applies_if": r"^[ \t]+switchport\b|^spanning-tree mode\b",
    "applies_when": "the device has switch ports",
}
# A port set to be an access port; or, on a switch, one with no settings at
# all: nothing rules out that it is one, so a rule about them is not waived.
# The port that only reaches the apps a switch hosts (AppGigabitEthernet) is neither.
_ACCESS_LINE = r"^[ \t]+switchport (mode access|(access|voice) vlan)\b"
_PORT = r"^interface (?:[^a\s]\S*)?(?:Ethernet|GigE)"
_BARE_PORT = _PORT + r"\S+[ \t]*\r?\n\S"
_SWITCH = _IF_SWITCH["applies_if"]
_IF_ACCESS_PORT = {
    "applies_if": rf"{_ACCESS_LINE}|({_SWITCH})[\s\S]*{_BARE_PORT}|{_BARE_PORT}[\s\S]*({_SWITCH})",
    "applies_when": "an access port is configured",
}
# A port whose description says that it is not used.
_UNUSED_LINE = (
    r"^[ \t]+description(?:[^\r\n]*[^a-z\r\n])(?:un-?used|not[ _-](?:in[ _-]use|used)|spare|vacant)(?:[^a-z]|$)"
)
_IF_UNUSED_PORT = {
    "applies_if": (rf"({_SWITCH})[\s\S]*({_BARE_PORT}|{_UNUSED_LINE})|({_BARE_PORT}|{_UNUSED_LINE})[\s\S]*({_SWITCH})"),
    "applies_when": "a switch port has no settings, or is described as unused",
}
_IF_TRUNK = {
    "applies_if": r"^[ \t]+switchport (trunk|mode (trunk|dynamic))\b",
    "applies_when": "a trunk port is configured",
}
_IF_SNMP = {"applies_if": r"^snmp-server\b", "applies_when": "SNMP is configured"}
_IF_COMMUNITY = {"applies_if": r"^snmp-server community\b", "applies_when": "an SNMP community is configured"}
_IF_NTP = {"applies_if": r"^ntp (server|peer)\b", "applies_when": "an NTP server is configured"}
# Settings at their default are absent from a plain running config, so these
# rules concern only a device that moved away from a safe default.
_IF_LLDP = {"applies_if": r"^(lldp run|feature lldp)\b", "applies_when": "LLDP is turned on"}
_IF_HTTPS = {"applies_if": r"^ip http secure-server\b", "applies_when": "the HTTPS server is turned on"}
_IF_SSH_RETRIES = {
    "applies_if": r"^ip ssh authentication-retries\b",
    "applies_when": "the SSH retry limit is changed from its default of 3",
}
_IF_SNMP_USER = {"applies_if": r"^snmp-server user\b", "applies_when": "the configuration lists SNMP users"}

# The access ports in use, and the trunks. Left out: a port that is off, a
# member of a port channel (the port channel is checked instead), and one that
# some other line makes no such port (a trunk may keep the access VLAN it once
# had, an access port its trunk settings).
_NOT_IN_USE = r"^[ \t]+(shutdown|no switchport|channel-group .*)$"
_NOT_AN_ACCESS_PORT = (
    r"^[ \t]+(shutdown|no switchport|channel-group .*"
    r"|switchport mode (trunk|dot1q-tunnel|private-vlan|fex-fabric)\b.*)$"
)
_NOT_A_TRUNK = (
    r"^[ \t]+(shutdown|no switchport|channel-group .*"
    r"|switchport mode (access|dot1q-tunnel|private-vlan|fex-fabric)\b.*)$"
)
_EVERY_ACCESS_PORT = {
    "type": "section_match",
    "section": r"^interface\s",
    "section_if": _ACCESS_LINE,
    "section_unless": _NOT_AN_ACCESS_PORT,
}
_EVERY_TRUNK = {
    "type": "section_match",
    "section": r"^interface\s",
    "section_if": _IF_TRUNK["applies_if"],
    "section_unless": _NOT_A_TRUNK,
}
# Root guard, loop guard, or the bridge assurance that takes the place of loop guard.
_STP_GUARD = r"^[ \t]+spanning-tree (guard (root|loop)|(port type|portfast) network)\b"

# The interfaces the config shows to be untrusted: one with an address that
# does outside NAT, takes a crypto map, or has a zone or description that says
# so. One that already checks sources is among them, so that a device whose
# config shows none passes with one and fails without.
_URPF = r"^[ \t]+ip verify unicast (source reachable-via|reverse-path)\b"
_ADDRESS = r"^[ \t]+ip (address (\d|dhcp|negotiated)|unnumbered)"
_OUTSIDE = (
    r"^[ \t]+(ip nat outside|crypto map \S|(zone-member security|description) "
    r"([^\r\n]*[^a-z\r\n])?(outside|untrust(ed)?|internet|isp|wan)([^a-z]|$))"
)
_EVERY_UNTRUSTED_INTERFACE = {
    "type": "section_match",
    "section": r"^interface\s",
    "section_if": rf"{_URPF}|({_ADDRESS})[\s\S]*({_OUTSIDE})|({_OUTSIDE})[\s\S]*({_ADDRESS})",
    # A tunnel's traffic comes from its other end.
    "section_unless": r"^interface (loopback|tunnel)|^[ \t]+shutdown$",
}

# The lines of one section up to a nested line: only indented lines lie between.
_IN_SECTION = r"[^\r\n]*(?:\r?\n[ \t][^\r\n]*)*?\r?\n[ \t]+"
# An idle timeout of "never" (one left out of the config is 10 minutes).
_TIMEOUT_OFF = r"exec-timeout 0+(?: 0+)?[ \t]*\r?$"
# An indented or top-level line up to a word, unless it starts with "no ".
_NOT_NEGATED = r"^[ \t]*(?:(?:[^\sn]|n[^\so]|no\S)[^\r\n]*\s)?"


def _weak_cipher(name: str) -> str:
    """A pattern for the IKE and IPsec lines that use the cipher ``name``."""
    return _NOT_NEGATED + rf"(?:encr(?:yption)?\s(?:[^\r\n]*\s)?{name}\b|esp-{name}\b)"


def _unlike(word: str) -> str:
    """A pattern for the start of a word that departs from ``word`` at some
    letter: RE2 has no lookarounds."""
    return "(?:" + "|".join(rf"{word[:i]}[^{letter}\s]" for i, letter in enumerate(word)) + ")"


def _ikev1_policy_without(word: str) -> str:
    """A pattern for an IKEv1 policy with no line that starts with ``word``:
    IOS runs its default for that setting and does not show it."""
    return rf"^crypto isakmp policy \d+[ \t]*(?:\r?\n[ \t]+{_unlike(word)}[^\r\n]*)*(?:(?:\r?\n)+\S|\s*\z)"


_DES = _weak_cipher("des") + "|" + _ikev1_policy_without("encr")
_IKEV1_DEFAULTS = _ikev1_policy_without("hash") + "|" + _ikev1_policy_without("group")
_MD5 = _NOT_NEGATED + r"(?:authentication\s+md5\b|(?:hash|integrity|prf)\s(?:[^\r\n]*\s)?md5\b|(?:esp|ah)-md5-hmac\b)"
# Every policy that sets how an IKE peer is met. An IOS IKEv2 policy names
# proposals, which are checked themselves (its default one is not shown).
_IKE_POLICY = {"section": r"^crypto (isakmp policy|ikev1 policy|ikev2 policy|ikev2 proposal)\s"}
_BY_PROPOSAL = r"|^\s+proposal\s+" + _unlike("default")
# A line that lists strong choices only; a GCM cipher has a PRF, not a hash.
_SHA2 = r"(\s+sha(256|384|512))+$"
_STRONG_HASH = (
    r"^\s+(hash|integrity)" + _SHA2 + r"|^\s+encryption(\s+aes-gcm(-\d+)?)+$[\s\S]*^\s+prf" + _SHA2 + _BY_PROPOSAL
)
_STRONG_GROUP = r"^\s+group(\s+(1[4-9]|2[0-4]|31))+$" + _BY_PROPOSAL
_TELNET = (
    r"^[ \t]*transport input telnet\b|^line vty " + _IN_SECTION + r"transport input (?:[^\r\n]*\s)?(?:all|telnet)\b"
)

_IF_ROUTED = {
    "applies_if": (
        r"^ip routing\b|^router \S|^[ \t]+no switchport\b"
        r"|^interface (Gig|Fast|Ten|Twe|Forty|Fifty|Hundred|App|Eth|Port-channel|Serial|Dialer|Tunnel|Cellular|ATM|BDI|BVI)"
        r"\S*(\r?\n[ \t][^\r\n]*)*?\r?\n[ \t]+ip address (\d|dhcp|negotiated)"
    ),
    "applies_when": "the device routes traffic",
}

BUILTIN_PROFILES: list[tuple[str, str, str, list[dict]]] = [
    # ── CIS Cisco IOS Benchmark (essential subset) ───────────────
    (
        "CIS IOS Hardening - Management Plane",
        "CIS Cisco IOS Benchmark v4.1 - management plane controls. "
        "Covers SSH, console, VTY, and service hardening. "
        "Based on Section 1 (Management Plane) of the CIS benchmark.",
        "critical",
        [
            {
                "name": "SSH version 2 required",
                "type": "must_contain",
                "pattern": "ip ssh version 2",
                "remediation": ["ip ssh version 2"],
            },
            {
                "name": "SSH timeout configured",
                "type": "regex_match",
                "pattern": r"ip ssh time-out\s+\d+",
                "remediation": ["ip ssh time-out 60"],
            },
            {
                "name": "SSH auth retries limited",
                "type": "regex_match",
                **_IF_SSH_RETRIES,
                "pattern": r"ip ssh authentication-retries\s+[1-3]$",
                "remediation": ["ip ssh authentication-retries 3"],
            },
            {
                "name": "No Telnet on VTY lines",
                "type": "regex_not_match",
                "pattern": _TELNET,
                "remediation": ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"],
            },
            {
                "name": "VTY requires SSH",
                "type": "section_match",
                "section": r"^line vty\b",
                "pattern": r"^\s+transport input (ssh|none)$",
                "remediation": ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"],
            },
            {
                # No remediation: the ACL name differs on every network.
                "name": "VTY access-class applied",
                "type": "config_check",
                "check": "vty_access_class",
                "remediation": None,
            },
            {
                "name": "Console timeout set",
                "type": "regex_not_match",
                "pattern": r"^line con 0" + _IN_SECTION + _TIMEOUT_OFF,
                "remediation": ["line con 0", "exec-timeout 10 0"],
            },
            {
                "name": "VTY timeout set",
                "type": "regex_not_match",
                "pattern": r"^line vty " + _IN_SECTION + _TIMEOUT_OFF,
                "remediation": ["line vty 0 4", "exec-timeout 10 0", "line vty 5 15", "exec-timeout 10 0"],
            },
            {
                "name": "No IP finger service",
                "type": "must_not_contain",
                "pattern": "ip finger",
                "remediation": ["no ip finger"],
            },
            {
                "name": "No IP identd service",
                "type": "must_not_contain",
                "pattern": "ip identd",
                "remediation": ["no ip identd"],
            },
            {
                "name": "No TCP small servers",
                "type": "must_not_contain",
                "pattern": "service tcp-small-servers",
                "remediation": ["no service tcp-small-servers"],
            },
            {
                "name": "No UDP small servers",
                "type": "must_not_contain",
                "pattern": "service udp-small-servers",
                "remediation": ["no service udp-small-servers"],
            },
            {
                "name": "No IP source routing",
                "type": "must_contain",
                "pattern": "no ip source-route",
                "remediation": ["no ip source-route"],
            },
            {
                "name": "Service password encryption",
                "type": "must_contain",
                "pattern": "service password-encryption",
                "remediation": ["service password-encryption"],
            },
            {
                "name": "Enable secret set (not enable password)",
                "type": "must_not_contain",
                "pattern": "enable password",
                "remediation": ["no enable password"],
            },
            {
                "name": "Timestamps on log messages",
                "type": "must_contain",
                "pattern": "service timestamps log datetime",
                "remediation": ["service timestamps log datetime msec localtime show-timezone"],
            },
            {
                "name": "HTTP server disabled",
                "type": "must_contain",
                "pattern": "no ip http server",
                "remediation": ["no ip http server"],
            },
            {
                "name": "HTTPS server disabled (or secured)",
                "type": "regex_match",
                **_IF_HTTPS,
                "pattern": r"^no ip http secure-server|^ip http access-class\b",
                "remediation": ["no ip http secure-server"],
            },
        ],
    ),
    (
        "CIS IOS Hardening - Control Plane",
        "CIS Cisco IOS Benchmark v4.1 - control plane protections. "
        "Covers NTP authentication, logging, SNMP hardening, and CDP restrictions.",
        "critical",
        [
            {
                "name": "NTP authentication enabled",
                "type": "must_contain",
                **_IF_NTP,
                "pattern": "ntp authenticate",
                "remediation": ["ntp authenticate"],
            },
            {
                "name": "NTP server configured",
                "type": "regex_match",
                "pattern": r"ntp server\s+\S+",
                "remediation": ["ntp server 192.0.2.50 prefer"],
            },
            {
                "name": "Logging buffered configured",
                "type": "regex_match",
                "pattern": r"logging buffered\s+\d+",
                "remediation": ["logging buffered 64000 informational"],
            },
            {
                "name": "Logging to syslog server",
                "type": "regex_match",
                "pattern": r"logging\s+(host\s+)?\d+\.\d+\.\d+\.\d+",
                "remediation": ["logging host 192.0.2.50"],
            },
            {
                "name": "Logging console level",
                "type": "regex_match",
                "pattern": r"logging console\s+(critical|alerts|emergencies)",
                "remediation": ["logging console critical"],
            },
            {
                "name": "No SNMP community 'public'",
                "type": "must_not_contain",
                "pattern": "snmp-server community public",
                "remediation": ["no snmp-server community public"],
            },
            {
                "name": "No SNMP community 'private'",
                "type": "must_not_contain",
                "pattern": "snmp-server community private",
                "remediation": ["no snmp-server community private"],
            },
            {
                "name": "SNMPv3 configured",
                "type": "regex_match",
                **_IF_SNMP,
                "pattern": r"snmp-server group\s+\S+\s+v3\s+(auth|priv)",
                "remediation": ["snmp-server group PLEXUS-RO v3 priv"],
            },
            {
                "name": "CDP disabled globally (or per-interface)",
                "type": "regex_match",
                "pattern": r"no cdp run|no cdp enable",
                "remediation": ["no cdp run"],
            },
            {
                "name": "LLDP disabled globally (or per-interface)",
                "type": "regex_match",
                **_IF_LLDP,
                "pattern": r"no lldp run|no lldp transmit",
                "remediation": ["no lldp run"],
            },
            {
                "name": "Login banner present",
                "type": "regex_match",
                "pattern": r"banner (login|motd)\s+",
                "remediation": [
                    "banner login #",
                    "*** AUTHORIZED ACCESS ONLY ***",
                    "All activity is monitored and logged.",
                    "Disconnect immediately if you are not authorized.",
                    "#",
                ],
            },
            {
                # No remediation: the policy-map differs on every network.
                "name": "Control-plane policing applied",
                "type": "section_match",
                # Bare header only: 'control-plane host' and similar sub-blocks hold no policy.
                "section": r"^control-plane\s*$",
                "pattern": r"^\s+service-policy input \S+",
            },
        ],
    ),
    (
        "CIS IOS Hardening - Data Plane",
        "CIS Cisco IOS Benchmark v4.1 - data plane security. Covers uRPF, ACLs, CEF, and anti-spoofing protections.",
        "high",
        [
            # On by default: the config shows only that it was turned off.
            {"name": "CEF enabled", "type": "must_not_contain", "pattern": "no ip cef", "remediation": ["ip cef"]},
            {
                "name": "No IP directed broadcast",
                # Off by default: the config shows only where it is on.
                "type": "must_not_contain",
                "pattern": "ip directed-broadcast",
                "remediation": ["interface <interface-name>", "no ip directed-broadcast"],
            },
            {
                "name": "No IP proxy ARP (global or interface)",
                "type": "regex_match",
                "pattern": r"no ip proxy-arp|^ip arp proxy disable",
                "remediation": ["ip arp proxy disable"],
            },
            {
                "name": "uRPF configured on untrusted interfaces",
                **_EVERY_UNTRUSTED_INTERFACE,
                **_IF_ROUTED,
                "pattern": _URPF,
                "remediation": ["interface <untrusted-interface>", "ip verify unicast source reachable-via rx"],
            },
            {
                "name": "TCP keepalives in",
                "type": "must_contain",
                "pattern": "service tcp-keepalives-in",
                "remediation": ["service tcp-keepalives-in"],
            },
            {
                "name": "TCP keepalives out",
                "type": "must_contain",
                "pattern": "service tcp-keepalives-out",
                "remediation": ["service tcp-keepalives-out"],
            },
        ],
    ),
    # ── Switch-Specific Port Security ────────────────────────────────
    (
        "Switch Port Security Baseline",
        "Essential L2 switch hardening - port security, STP protections, "
        "DHCP snooping, and storm control. Applicable to all access-layer switches.",
        "high",
        [
            {
                "name": "STP portfast on access ports",
                **_EVERY_ACCESS_PORT,
                **_IF_ACCESS_PORT,
                "pattern": r"^[ \t]+spanning-tree (portfast( edge)?( trunk)?|port type edge( trunk)?)$",
                "default_if": r"^spanning-tree (portfast( edge)?|port type edge) default$",
                "default_unless": r"^[ \t]+spanning-tree (portfast (disable|network)|port type (normal|network))\b",
                "remediation": ["spanning-tree portfast default"],
            },
            {
                "name": "BPDU guard enabled",
                **_EVERY_ACCESS_PORT,
                **_IF_ACCESS_PORT,
                "pattern": r"^[ \t]+spanning-tree bpduguard enable$",
                # It guards the ports with PortFast, which a rule of its own checks.
                "default_if": r"^spanning-tree (portfast (edge )?|port type edge )bpduguard default$",
                "default_unless": r"^[ \t]+spanning-tree bpduguard disable$",
                "remediation": ["spanning-tree portfast bpduguard default"],
            },
            {
                "name": "STP root guard or loop guard",
                **_EVERY_TRUNK,
                # The ports set to trunk, and any other that has it.
                "section_if": r"^[ \t]+switchport mode (trunk|dynamic)\b|" + _STP_GUARD,
                "section_unless": _NOT_IN_USE,
                **_IF_SWITCH,
                "pattern": _STP_GUARD,
                "default_if": r"^spanning-tree loopguard default$",
                "default_unless": r"^[ \t]+spanning-tree guard none$",
                "remediation": ["spanning-tree loopguard default"],
            },
            {
                "name": "DHCP snooping enabled",
                "type": "must_contain",
                **_IF_SWITCH,
                "pattern": "ip dhcp snooping",
                "remediation": ["ip dhcp snooping"],
            },
            {
                "name": "Dynamic ARP inspection enabled",
                "type": "regex_match",
                **_IF_SWITCH,
                "pattern": r"ip arp inspection vlan\s+\S+",
                "remediation": ["ip arp inspection vlan 1-4094"],
            },
            {
                "name": "Storm control configured",
                **_EVERY_ACCESS_PORT,
                **_IF_ACCESS_PORT,
                "pattern": r"^[ \t]+storm-control broadcast level\s+((pps|bps)\s+)?\d+",
                "remediation": None,
            },
            {
                "name": "Unused ports shutdown",
                # A config shows no link: a port with no settings, one described
                # as unused, and those that are off.
                "type": "section_match",
                "section": _PORT + r"\d[\d/]*$",
                "section_if": r"\A.*\z|^[ \t]+shutdown$|" + _UNUSED_LINE,
                **_IF_UNUSED_PORT,
                "pattern": r"^[ \t]+shutdown$",
                # NX-OS: every port is off until a line of its own turns it on.
                "default_if": r"^system default switchport shutdown$",
                "default_unless": r"^[ \t]+no shutdown$",
                "remediation": None,
            },
            {
                "name": "Native VLAN is not VLAN 1",
                **_EVERY_TRUNK,
                **_IF_TRUNK,
                # RE2 (no lookarounds): a VLAN number other than exactly 1.
                "pattern": r"^[ \t]+" + NATIVE_VLAN_NOT_1,
                "remediation": None,
            },
            {
                "name": "VTP mode transparent or off",
                "type": "regex_match",
                **_IF_SWITCH,
                "pattern": r"vtp mode\s+(transparent|off)",
                "remediation": ["vtp mode transparent"],
            },
            {
                "name": "Port security enabled on access ports",
                **_EVERY_ACCESS_PORT,
                # A port channel takes no port security.
                "section_unless": r"^interface port-channel|" + _NOT_AN_ACCESS_PORT,
                **_IF_ACCESS_PORT,
                # The line that turns it on (the others only set limits), or 802.1X in its place.
                "pattern": (
                    r"^[ \t]+(switchport port-security|(authentication|access-session|dot1x) port-control auto)$"
                ),
                "remediation": None,
            },
        ],
    ),
    # ── AAA / Authentication ─────────────────────────────────────────
    (
        "AAA Authentication Standard",
        "Authentication, authorization, and accounting configuration. "
        "Verifies TACACS+/RADIUS is configured with local fallback "
        "and that AAA is the primary auth mechanism.",
        "critical",
        [
            {
                "name": "AAA new-model enabled",
                "type": "must_contain",
                "pattern": "aaa new-model",
                "remediation": ["aaa new-model"],
            },
            {
                "name": "AAA authentication login defined",
                "type": "regex_match",
                "pattern": r"aaa authentication login\s+\S+",
                "remediation": ["aaa authentication login default local"],
            },
            {
                "name": "AAA authorization exec",
                "type": "regex_match",
                "pattern": r"aaa authorization exec\s+",
                "remediation": ["aaa authorization exec default local"],
            },
            {
                "name": "AAA accounting commands",
                "type": "regex_match",
                "pattern": r"aaa accounting commands\s+",
                "remediation": ["aaa accounting commands 15 default start-stop group tacacs+"],
            },
            {
                "name": "TACACS or RADIUS server configured",
                "type": "regex_match",
                "pattern": r"(tacacs\s+server\s+\S+|tacacs-server\s+host\s+\S+|radius\s+server\s+\S+|radius-server\s+host\s+\S+)",
                "remediation": None,
            },
            {
                "name": "Local fallback user exists",
                "type": "regex_match",
                "pattern": r"username\s+\S+\s+privilege\s+15\s+secret",
                "remediation": None,
            },
            {
                "name": "Login local for console fallback",
                "type": "regex_match",
                # Only indented continuation lines may sit between "line con 0"
                # and the login directive - crossing into the next top-level
                # section (e.g. "line vty 0 4") must not count as console auth.
                "pattern": r"line con 0(?:\r?\n[ \t][^\r\n]*)*?\r?\n[ \t]+login\s+(authentication|local)",
                "remediation": ["line con 0", "login local"],
            },
        ],
    ),
    # ── Routing Protocol Security ────────────────────────────────────
    (
        "Routing Protocol Authentication",
        "Verifies routing protocols (OSPF, EIGRP, BGP) use authentication "
        "to prevent route injection and peer spoofing attacks.",
        "high",
        [
            {
                "name": "OSPF authentication configured",
                "type": "config_check",
                **_IF_OSPF,
                "check": "ospf_authentication",
                "remediation": None,
            },
            {
                "name": "EIGRP authentication configured",
                "type": "config_check",
                **_IF_EIGRP,
                "check": "eigrp_authentication",
                "remediation": None,
            },
            {
                "name": "BGP neighbor password set",
                "type": "config_check",
                **_IF_BGP,
                "check": "bgp_neighbor_password",
                "remediation": None,
            },
            {
                "name": "No default OSPF passive interface",
                "type": "regex_match",
                **_IF_OSPF,
                "pattern": r"^router ospf " + _IN_SECTION + r"passive-interface (default|Vlan|Loopback)",
                "remediation": ["router ospf 1", "passive-interface default"],
            },
            {
                "name": "Prefix lists or route maps on BGP",
                "type": "config_check",
                **_IF_BGP,
                "check": "bgp_neighbor_policy",
                "remediation": None,
            },
        ],
    ),
    # ── Encryption & VPN Standards ───────────────────────────────────
    (
        "Encryption & VPN Standards",
        "Ensures VPN and cryptographic configurations use modern, "
        "secure algorithms. Flags weak ciphers and deprecated protocols.",
        "high",
        [
            {
                "name": "No DES encryption policies",
                "type": "regex_not_match",
                # A policy that names no cipher runs DES.
                "pattern": _DES,
                "remediation": None,
            },
            {
                # SHA-1 and group 1, which the config does not show.
                "name": "No default hash or DH group in IKEv1",
                "type": "regex_not_match",
                "pattern": _IKEV1_DEFAULTS,
                "remediation": None,
            },
            {
                "name": "No 3DES-only crypto maps",
                "type": "regex_not_match",
                "pattern": _weak_cipher("3des"),
                "remediation": None,
            },
            {
                "name": "AES-256 or AES-GCM in use",
                "type": "regex_match",
                **_IF_VPN,
                "pattern": (
                    r"\bencr(yption)?\s[^\r\n]*?\baes([ -]cbc)?[ -]256\b"
                    r"|\bencryption\s[^\r\n]*?\baes-gcm\b"
                    r"|\besp-(aes[ -]256|256-aes|gcm)\b"
                ),
                "remediation": None,
            },
            {
                "name": "IKEv2 preferred over IKEv1",
                "type": "regex_match",
                **_IF_VPN,
                "pattern": r"crypto ikev2\s+",
                "remediation": None,
            },
            {
                "name": "SHA-256 or higher hash",
                "type": "section_match",
                **_IF_VPN,
                **_IKE_POLICY,
                "pattern": _STRONG_HASH,
                "remediation": None,
            },
            {
                "name": "DH group 14 or higher",
                "type": "section_match",
                **_IF_VPN,
                **_IKE_POLICY,
                "pattern": _STRONG_GROUP,
                "remediation": None,
            },
            {
                "name": "No MD5 authentication",
                "type": "regex_not_match",
                "pattern": _MD5,
                "remediation": None,
            },
            {
                "name": "IPsec lifetime reasonable",
                "type": "regex_match",
                **_IF_VPN,
                "pattern": r"set security-association lifetime seconds\s+\d+",
                "remediation": None,
            },
        ],
    ),
    # ── SNMP Hardening ───────────────────────────────────────────────
    (
        "SNMP Hardening",
        "SNMP-specific security profile. Ensures SNMPv3 with auth+priv, "
        "restricts community strings, and verifies ACLs on SNMP access.",
        "high",
        [
            {
                "name": "No default 'public' community",
                "type": "must_not_contain",
                "pattern": "snmp-server community public",
                "remediation": ["no snmp-server community public"],
            },
            {
                "name": "No default 'private' community",
                "type": "must_not_contain",
                "pattern": "snmp-server community private",
                "remediation": ["no snmp-server community private"],
            },
            {
                "name": "SNMPv3 auth-priv group",
                "type": "regex_match",
                **_IF_SNMP,
                "pattern": r"snmp-server group\s+\S+\s+v3\s+priv",
                "remediation": ["snmp-server group PLEXUS-RO v3 priv"],
            },
            {
                "name": "SNMPv3 user configured",
                "type": "regex_match",
                # IOS keeps v3 users out of the running config.
                **_IF_SNMP_USER,
                "pattern": r"snmp-server user\s+\S+\s+\S+\s+(v3\s+)?(encrypted\s+)?auth\s+sha",
                "remediation": None,
            },
            {
                "name": "SNMP community with ACL restriction",
                "type": "config_check",
                **_IF_COMMUNITY,
                "check": "snmp_community_acl",
                "remediation": None,
            },
            {
                "name": "SNMP trap host configured",
                "type": "regex_match",
                **_IF_SNMP,
                "pattern": r"snmp-server host\s+\S+",
                "remediation": ["snmp-server host 192.0.2.50 version 3 priv PLEXUS-RO"],
            },
            {
                "name": "SNMP contact set",
                "type": "regex_match",
                **_IF_SNMP,
                "pattern": r"snmp-server contact\s+\S+",
                "remediation": ["snmp-server contact NetworkOps"],
            },
            {
                "name": "SNMP location set",
                "type": "regex_match",
                **_IF_SNMP,
                "pattern": r"snmp-server location\s+\S+",
                "remediation": ["snmp-server location DataCenter"],
            },
        ],
    ),
    # ── Quick Wins / Essential Hygiene ───────────────────────────────
    (
        "Network Device Hygiene",
        "Lightweight baseline check for universal device hygiene - "
        "DNS, domain name, timezone, memory thresholds. "
        "Low severity, good for first-pass audits.",
        "low",
        [
            {
                "name": "Hostname configured (not default)",
                "type": "regex_match",
                "pattern": HOSTNAME_NOT_DEFAULT,
                "remediation": None,
            },
            {
                "name": "Domain name set",
                "type": "regex_match",
                "pattern": r"ip domain[ -]name\s+\S+",
                "remediation": ["ip domain-name local.net"],
            },
            {
                "name": "DNS server configured",
                "type": "regex_match",
                "pattern": r"ip name-server\s+(vrf\s+\S+\s+)?\d+\.\d+\.\d+\.\d+",
                "remediation": ["ip name-server 192.0.2.50"],
            },
            {
                "name": "Clock timezone configured",
                "type": "regex_match",
                "pattern": r"clock timezone\s+\S+",
                "remediation": ["clock timezone EST -5", "clock summer-time EDT recurring"],
            },
            {
                "name": "Memory free low-watermark",
                "type": "regex_match",
                "pattern": r"memory free low-watermark",
                "remediation": ["memory free low-watermark processor 10000"],
            },
            {
                "name": "Archive logging enabled",
                "type": "regex_match",
                "pattern": r"archive[\s\S]*?log config",
                "remediation": ["archive", "log config", "logging enable", "logging size 200", "hidekeys"],
            },
            {
                "name": "No plaintext passwords in config",
                "type": "must_not_contain",
                "pattern": "password 0 ",
                "remediation": ["service password-encryption"],
            },
            {
                "name": "Crypto key generated",
                "type": "regex_match",
                # The running config never shows the key itself, only its use.
                "pattern": r"crypto pki|^ip ssh (version 2|rsa keypair-name)|transport input [^\r\n]*\bssh\b",
                "remediation": None,
            },
        ],
    ),
    # ── Meraki (Dashboard API configuration, no running config) ──────
    # Rules of type "meraki" name a check from
    # netcontrol.integrations.meraki.compliance; they are evaluated by a Meraki
    # compliance scan of an organization and ignored by host (SSH) scans. There
    # is no remediation: Plexus reads the Dashboard API only.
    (
        "Meraki Switch Security Baseline",
        "Meraki MS equivalents of the Switch Port Security Baseline - DHCP server "
        "policy (DHCP snooping) and ARP inspection, rogue DHCP alerting, RSTP and a "
        "pinned root bridge, storm control, and per-port access policies (port "
        "security), BPDU/root/loop guard, native VLAN and trunk pruning.",
        "high",
        [
            {
                "name": "DHCP server policy blocks unknown servers (DHCP snooping)",
                "type": "meraki",
                "check": "switch_dhcp_server_policy",
            },
            {"name": "Rogue DHCP server alerting enabled", "type": "meraki", "check": "switch_dhcp_rogue_alert"},
            {"name": "Dynamic ARP inspection enabled", "type": "meraki", "check": "switch_arp_inspection"},
            {"name": "Rapid spanning tree enabled", "type": "meraki", "check": "switch_rstp_enabled"},
            {
                "name": "Spanning tree root bridge pinned",
                "type": "meraki",
                "check": "switch_stp_root_pinned",
                "params": {"max_priority": 32767},
            },
            {
                "name": "Storm control thresholds configured",
                "type": "meraki",
                "check": "switch_storm_control",
                "params": {"max_broadcast_percent": 99, "require_multicast": False, "require_unknown_unicast": False},
            },
            {
                "name": "Access ports use an access policy (port security)",
                "type": "meraki",
                "check": "switch_port_access_policy",
                "params": {
                    "allowed_types": ["Sticky MAC allow list", "MAC allow list", "Custom access policy"],
                    "exempt_tags": [],
                    "exempt_name_pattern": "",
                },
            },
            {
                "name": "Sticky MAC limit bounded",
                "type": "meraki",
                "check": "switch_port_mac_limit",
                "params": {"max_addresses": 5, "exempt_tags": [], "exempt_name_pattern": ""},
            },
            {
                "name": "BPDU guard on access ports",
                "type": "meraki",
                "check": "switch_port_bpdu_guard",
                "params": {"accepted": ["bpdu guard"], "exempt_tags": [], "exempt_name_pattern": ""},
            },
            {
                "name": "Root or loop guard on trunk ports",
                "type": "meraki",
                "check": "switch_port_uplink_guard",
                "params": {"accepted": ["root guard", "loop guard"], "exempt_tags": [], "exempt_name_pattern": ""},
            },
            {
                "name": "Native VLAN is not VLAN 1",
                "type": "meraki",
                "check": "switch_port_native_vlan",
                "params": {"forbidden_vlans": [1], "exempt_tags": [], "exempt_name_pattern": ""},
            },
            {
                "name": "Trunk ports restrict allowed VLANs",
                "type": "meraki",
                "check": "switch_port_trunk_pruned",
                "params": {"exempt_tags": [], "exempt_name_pattern": ""},
            },
            {
                "name": "Only trunk ports are ARP-inspection trusted",
                "type": "meraki",
                "check": "switch_port_dai_trusted",
                "params": {"exempt_tags": [], "exempt_name_pattern": ""},
            },
        ],
    ),
    (
        "Meraki Security Appliance Baseline",
        "Meraki MX hardening - IP source guard (anti-spoofing), intrusion prevention, "
        "advanced malware protection, appliance services blocked from the WAN, "
        "port forwarding and 1:1 NAT restricted to known sources, logged default "
        "firewall rule, plus syslog, SNMPv3-or-off and alert destinations for the network.",
        "high",
        [
            {"name": "IP source guard blocks spoofed traffic", "type": "meraki", "check": "mx_ip_source_guard"},
            {
                "name": "Intrusion prevention enabled",
                "type": "meraki",
                "check": "mx_ids_prevention",
                "params": {"min_ruleset": "balanced"},
            },
            {"name": "Advanced malware protection enabled", "type": "meraki", "check": "mx_amp_enabled"},
            {
                "name": "Appliance services blocked from the WAN",
                "type": "meraki",
                "check": "mx_firewalled_services",
                "params": {"services": ["web", "SNMP"], "allow_restricted": True},
            },
            {
                "name": "Port forwarding rules restrict source addresses",
                "type": "meraki",
                "check": "mx_port_forwarding_restricted",
                "params": {"allow_any_for_ports": []},
            },
            {
                "name": "1:1 NAT rules restrict inbound sources",
                "type": "meraki",
                "check": "mx_one_to_one_nat_restricted",
                "params": {"allow_any_for_ports": ["80", "443"]},
            },
            {
                "name": "Outbound firewall default rule is logged",
                "type": "meraki",
                "check": "mx_l3_firewall_logging",
                "params": {"every_rule": False},
            },
            {
                "name": "Syslog server configured",
                "type": "meraki",
                "check": "net_syslog_configured",
                "params": {"min_servers": 1},
            },
            {
                "name": "Device SNMP access is not community-based",
                "type": "meraki",
                "check": "net_snmp_no_v2c",
                "params": {"allowed_access": ["none", "users"]},
            },
            {"name": "Alert destinations configured", "type": "meraki", "check": "net_alerts_destination"},
        ],
    ),
    (
        "Meraki Wireless Security Baseline",
        "Meraki MR SSID hardening, evaluated per SSID - no open SSIDs (and a splash "
        "page where one is open), WPA2 or stronger, 802.1X with redundant RADIUS on "
        "corporate SSIDs, 802.11w, and for guest SSIDs LAN isolation, an SSID firewall "
        "denying the LAN, mandatory DHCP and a per-client bandwidth cap.",
        "high",
        [
            {
                "name": "SSID requires authentication (not open)",
                "type": "meraki",
                "check": "ssid_requires_auth",
                "params": {"exempt_name_pattern": ""},
            },
            {
                "name": "WPA2 or stronger encryption",
                "type": "meraki",
                "check": "ssid_wpa2_or_better",
                "params": {"minimum": "WPA2 only"},
            },
            {
                "name": "Corporate SSID uses 802.1X",
                "type": "meraki",
                "check": "ssid_enterprise_auth",
                "params": {"guest_name_pattern": "guest|visitor|public"},
            },
            {
                "name": "802.1X SSID has redundant RADIUS servers",
                "type": "meraki",
                "check": "ssid_radius_redundancy",
                "params": {"min_servers": 2, "require_accounting": False},
            },
            {
                "name": "Management frame protection (802.11w) enabled",
                "type": "meraki",
                "check": "ssid_pmf_enabled",
                "params": {"require_mandatory": False},
            },
            {"name": "Open SSID has a splash page", "type": "meraki", "check": "ssid_splash_on_open"},
            {
                "name": "Guest SSID isolated from the LAN",
                "type": "meraki",
                "check": "ssid_guest_isolated",
                "params": {"guest_name_pattern": "guest|visitor|public"},
            },
            {
                "name": "Guest SSID firewall denies the LAN",
                "type": "meraki",
                "check": "ssid_guest_lan_firewall",
                "params": {"guest_name_pattern": "guest|visitor|public"},
            },
            {
                "name": "Mandatory DHCP enabled",
                "type": "meraki",
                "check": "ssid_mandatory_dhcp",
                "params": {"guest_only": True, "guest_name_pattern": "guest|visitor|public"},
            },
            {
                "name": "Guest SSID has a per-client bandwidth limit",
                "type": "meraki",
                "check": "ssid_guest_bandwidth_limit",
                "params": {"guest_name_pattern": "guest|visitor|public", "require_upload_limit": False},
            },
        ],
    ),
    (
        "Meraki Dashboard Access Hardening",
        "Meraki organization login security - two-factor authentication on every "
        "administrator and enforced for the organization, strong passwords, idle "
        "timeout, account lockout, password expiration and reuse, no dormant "
        "administrators, and SNMPv3-only polling of the Meraki cloud.",
        "critical",
        [
            {
                "name": "All dashboard administrators use two-factor authentication",
                "type": "meraki",
                "check": "org_admins_2fa",
                "params": {"exempt_emails": []},
            },
            {"name": "Two-factor authentication enforced", "type": "meraki", "check": "org_login_2fa_enforced"},
            {"name": "Strong passwords enforced", "type": "meraki", "check": "org_login_strong_passwords"},
            {
                "name": "Idle session timeout enforced",
                "type": "meraki",
                "check": "org_login_idle_timeout",
                "params": {"max_minutes": 30},
            },
            {
                "name": "Account lockout enforced",
                "type": "meraki",
                "check": "org_login_lockout",
                "params": {"max_attempts": 10},
            },
            {
                "name": "Password expiration enforced",
                "type": "meraki",
                "check": "org_login_password_expiration",
                "params": {"max_days": 90},
            },
            {"name": "Password reuse prevented", "type": "meraki", "check": "org_login_password_reuse"},
            {
                "name": "No dormant administrator accounts",
                "type": "meraki",
                "check": "org_admins_active",
                "params": {"max_inactive_days": 90, "exempt_emails": []},
            },
            {"name": "Organization SNMP is v3 only", "type": "meraki", "check": "org_snmp_v3_only"},
        ],
    ),
]


def _merge_remediation_guidance() -> None:
    """Give every rule with remediation commands its description, impact
    and risk from ``REMEDIATION_GUIDANCE`` (by rule name)."""
    for _name, _description, _severity, rules in BUILTIN_PROFILES:
        for rule in rules:
            guidance = REMEDIATION_GUIDANCE.get(rule["name"]) if rule.get("remediation") else None
            if guidance:
                rule.update(guidance)


_merge_remediation_guidance()
