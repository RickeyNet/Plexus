"""
builtin_compliance_profiles.py - Preloaded compliance rule sets.

Used by seed.py on first install and by the compliance API to load
built-in profiles into existing installations on demand.

Each profile is a tuple of (name, description, severity, rules).
Rules include optional 'remediation' lists of IOS commands.
Rules with remediation=None require manual/environment-specific fixes.

regex_match patterns run through RE2 (routes.user_regex), which has no
lookarounds or backreferences, so negative checks are spelled out below.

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
                "pattern": r"ip ssh authentication-retries\s+[1-3]$",
                "remediation": ["ip ssh authentication-retries 3"],
            },
            {
                "name": "No Telnet on VTY lines",
                "type": "must_not_contain",
                "pattern": "transport input telnet",
                "remediation": ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"],
            },
            {
                "name": "VTY requires SSH",
                "type": "regex_match",
                "pattern": r"line vty[\s\S]*?transport input ssh",
                "remediation": ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"],
            },
            {
                "name": "Console timeout set",
                "type": "regex_match",
                "pattern": r"line con 0[\s\S]*?exec-timeout\s+\d+",
                "remediation": ["line con 0", "exec-timeout 10 0"],
            },
            {
                "name": "VTY timeout set",
                "type": "regex_match",
                "pattern": r"line vty[\s\S]*?exec-timeout\s+\d+",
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
                "pattern": r"no ip http secure-server|ip http secure-server",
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
        ],
    ),
    (
        "CIS IOS Hardening - Data Plane",
        "CIS Cisco IOS Benchmark v4.1 - data plane security. Covers uRPF, ACLs, CEF, and anti-spoofing protections.",
        "high",
        [
            {"name": "CEF enabled", "type": "regex_match", "pattern": r"ip cef|ipv6 cef", "remediation": ["ip cef"]},
            {
                "name": "No IP directed broadcast",
                "type": "must_contain",
                "pattern": "no ip directed-broadcast",
                "remediation": ["no ip directed-broadcast"],
            },
            {
                "name": "No IP proxy ARP (global or interface)",
                "type": "regex_match",
                "pattern": r"no ip proxy-arp",
                "remediation": ["no ip proxy-arp"],
            },
            {
                "name": "uRPF configured on untrusted interfaces",
                "type": "regex_match",
                "pattern": r"ip verify unicast source reachable-via",
                "remediation": ["ip verify unicast source reachable-via rx"],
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
                "type": "regex_match",
                "pattern": r"spanning-tree portfast\s*(edge)?",
                "remediation": ["spanning-tree portfast default"],
            },
            {
                "name": "BPDU guard enabled",
                "type": "regex_match",
                "pattern": r"spanning-tree\s+(portfast\s+)?bpduguard\s+(enable|default)",
                "remediation": ["spanning-tree portfast bpduguard default"],
            },
            {
                "name": "STP root guard or loop guard",
                "type": "regex_match",
                "pattern": r"spanning-tree guard (root|loop)",
                "remediation": ["spanning-tree loopguard default"],
            },
            {
                "name": "DHCP snooping enabled",
                "type": "must_contain",
                "pattern": "ip dhcp snooping",
                "remediation": ["ip dhcp snooping"],
            },
            {
                "name": "Dynamic ARP inspection enabled",
                "type": "regex_match",
                "pattern": r"ip arp inspection vlan\s+\S+",
                "remediation": ["ip arp inspection vlan 1-4094"],
            },
            {
                "name": "Storm control configured",
                "type": "regex_match",
                "pattern": r"storm-control broadcast level\s+\d+",
                "remediation": None,
            },
            {
                "name": "Unused ports shutdown",
                "type": "regex_match",
                "pattern": r"interface.*\n(?:.*\n)*?\s+shutdown",
                "remediation": None,
            },
            {
                "name": "Native VLAN is not VLAN 1",
                "type": "regex_match",
                # RE2 (no lookarounds): a VLAN number other than exactly 1.
                "pattern": NATIVE_VLAN_NOT_1,
                "remediation": None,
            },
            {
                "name": "VTP mode transparent or off",
                "type": "regex_match",
                "pattern": r"vtp mode\s+(transparent|off)",
                "remediation": ["vtp mode transparent"],
            },
            {
                "name": "Port security enabled on access ports",
                "type": "regex_match",
                "pattern": r"switchport port-security",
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
                "type": "regex_match",
                "pattern": r"ip ospf (message-digest-key|authentication)",
                "remediation": None,
            },
            {
                "name": "EIGRP authentication configured",
                "type": "regex_match",
                "pattern": r"ip authentication mode eigrp|ip authentication key-chain eigrp",
                "remediation": None,
            },
            {
                "name": "BGP neighbor password set",
                "type": "regex_match",
                "pattern": r"neighbor\s+\S+\s+password",
                "remediation": None,
            },
            {
                "name": "No default OSPF passive interface",
                "type": "regex_match",
                "pattern": r"passive-interface (default|Vlan|Loopback)",
                "remediation": ["router ospf 1", "passive-interface default"],
            },
            {
                "name": "Prefix lists or route maps on BGP",
                "type": "regex_match",
                "pattern": r"neighbor\s+\S+\s+(prefix-list|route-map)",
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
                "type": "must_not_contain",
                "pattern": "encryption des",
                "remediation": None,
            },
            {
                "name": "No 3DES-only crypto maps",
                "type": "must_not_contain",
                "pattern": "encryption 3des",
                "remediation": None,
            },
            {
                "name": "AES-256 or AES-GCM in use",
                "type": "regex_match",
                "pattern": r"encryption\s+(aes-256|aes-gcm-256|aes\s+256)",
                "remediation": None,
            },
            {
                "name": "IKEv2 preferred over IKEv1",
                "type": "regex_match",
                "pattern": r"crypto ikev2\s+",
                "remediation": None,
            },
            {
                "name": "SHA-256 or higher hash",
                "type": "regex_match",
                "pattern": r"integrity\s+sha(256|384|512)|hash\s+sha(256|384|512)",
                "remediation": None,
            },
            {
                "name": "DH group 14 or higher",
                "type": "regex_match",
                "pattern": r"group\s+(1[4-9]|2[0-4])",
                "remediation": None,
            },
            {
                "name": "No MD5 authentication",
                "type": "must_not_contain",
                "pattern": "authentication md5",
                "remediation": None,
            },
            {
                "name": "IPsec lifetime reasonable",
                "type": "regex_match",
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
                "pattern": r"snmp-server group\s+\S+\s+v3\s+priv",
                "remediation": ["snmp-server group PLEXUS-RO v3 priv"],
            },
            {
                "name": "SNMPv3 user configured",
                "type": "regex_match",
                "pattern": r"snmp-server user\s+\S+\s+\S+\s+v3\s+auth\s+sha",
                "remediation": None,
            },
            {
                "name": "SNMP community with ACL restriction",
                "type": "regex_match",
                "pattern": r"snmp-server community\s+\S+\s+(RO|RW)\s+\S+",
                "remediation": None,
            },
            {
                "name": "SNMP trap host configured",
                "type": "regex_match",
                "pattern": r"snmp-server host\s+\S+",
                "remediation": ["snmp-server host 192.0.2.50 version 3 priv PLEXUS-RO"],
            },
            {
                "name": "SNMP contact set",
                "type": "regex_match",
                "pattern": r"snmp-server contact\s+\S+",
                "remediation": ["snmp-server contact NetworkOps"],
            },
            {
                "name": "SNMP location set",
                "type": "regex_match",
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
                "pattern": r"ip name-server\s+\d+\.\d+\.\d+\.\d+",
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
                "pattern": r"crypto key generate|crypto pki",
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
