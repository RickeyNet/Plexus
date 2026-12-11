"""
builtin_compliance_guidance.py - what each built-in remediation does and
what it may do to the device, by rule name.

``routes.builtin_compliance_profiles`` merges these fields into its rules,
so seeding and "Load built-in profiles" store them; the compliance API
supplies them at read time for stored copies of built-in rules that lack
them (``netcontrol.compliance_guidance``).

Fields of an entry:
- ``remediation_description``: what the commands change, in plain words.
- ``remediation_impact``: the effect on the device and its traffic.
- ``remediation_risk``: ``low`` (no effect on traffic or access),
  ``medium`` (changes behaviour other systems may rely on), ``high`` (can
  cut management access or traffic).
- ``remediation_needs_edit``: the commands carry example values (addresses,
  names, process ids, or an interface command that needs its interface)
  that must be changed before they are pushed.

The text describes Cisco IOS and IOS-XE behaviour.
"""

from __future__ import annotations

# Shared text of the rules that check the same thing in two profiles.
_SNMP_PUBLIC = {
    "remediation_description": "Removes the SNMP community string 'public'.",
    "remediation_impact": (
        "Any monitoring system that polls or writes with the community 'public' (including Plexus "
        "SNMP polling if it uses it) stops getting answers at once. No effect on forwarded traffic. "
        "Set up the replacement community or SNMPv3 user on the device and in the pollers first."
    ),
    "remediation_risk": "medium",
}
_SNMP_PRIVATE = {
    "remediation_description": "Removes the read-write SNMP community string 'private'.",
    "remediation_impact": (
        "Tools that change the device over SNMP with 'private' (config copy over TFTP, port resets) "
        "stop working. No effect on forwarded traffic."
    ),
    "remediation_risk": "medium",
}
_SNMPV3_GROUP = {
    "remediation_description": "Creates the SNMPv3 group PLEXUS-RO requiring authentication and encryption (priv).",
    "remediation_impact": (
        "Only defines a group: nothing can poll with it until SNMPv3 users are added to it "
        "('snmp-server user <name> PLEXUS-RO v3 auth sha ... priv aes 128 ...'), which needs secrets "
        "and is not pushed here. Existing communities keep working. The group name is an example."
    ),
    "remediation_risk": "low",
}
_VTY_SSH_ONLY = {
    "remediation_description": (
        "Sets 'transport input ssh' on every VTY line the device's configuration lists, those above 15 "
        "included, so only SSH may open remote CLI sessions."
    ),
    "remediation_impact": (
        "New Telnet sessions are refused at once (sessions already open stay until they end). If SSH "
        "does not work on this device (no RSA key, no 'ip domain-name', no working login method) you "
        "lose remote CLI access and need the console. Lines closed with 'transport input none' stay "
        "closed. Check that an SSH login works, and that Plexus reaches the device over SSH, before "
        "applying."
    ),
    "remediation_risk": "high",
}
_PASSWORD_ENCRYPTION = {
    "remediation_description": (
        "Turns on 'service password-encryption', which stores plain-text line and user passwords as "
        "type 7 (reversible obfuscation)."
    ),
    "remediation_impact": (
        "No effect on logins or traffic; passwords keep working. Passwords in the config become type 7 "
        "and stay so even if the service is turned off later. Type 7 is weak obfuscation, so replace "
        "'password' with 'secret' (type 8/9) where you can."
    ),
    "remediation_risk": "low",
}

REMEDIATION_GUIDANCE: dict[str, dict] = {
    # ── CIS IOS Hardening - Management Plane ─────────────────────────────
    "SSH version 2 required": {
        "remediation_description": "Restricts the SSH server to protocol version 2.",
        "remediation_impact": (
            "SSHv1 clients can no longer connect; SSHv2 sessions already open are not dropped. The "
            "command is rejected if the device has no RSA key ('crypto key generate rsa modulus 2048' "
            "first, which needs a hostname and 'ip domain-name')."
        ),
        "remediation_risk": "low",
    },
    "SSH timeout configured": {
        "remediation_description": "Sets the SSH negotiation (login) timeout to 60 seconds.",
        "remediation_impact": (
            "Only limits how long a client may take to log in; idle sessions are governed by "
            "'exec-timeout', not this. No effect on traffic."
        ),
        "remediation_risk": "low",
    },
    "SSH auth retries limited": {
        "remediation_description": "Allows at most 3 authentication attempts per SSH connection.",
        "remediation_impact": (
            "A client that tries several keys or passwords may be disconnected sooner. No effect on "
            "sessions already open or on traffic."
        ),
        "remediation_risk": "low",
    },
    "No Telnet on VTY lines": _VTY_SSH_ONLY,
    "VTY requires SSH": _VTY_SSH_ONLY,
    "Console timeout set": {
        "remediation_description": "Logs idle console sessions out after 10 minutes.",
        "remediation_impact": (
            "An idle console session (including one left logged in on a terminal server) is closed "
            "after 10 minutes. No effect on remote access or traffic."
        ),
        "remediation_risk": "low",
    },
    "VTY timeout set": {
        "remediation_description": (
            "Logs idle SSH/Telnet sessions out after 10 minutes on every VTY line the device's "
            "configuration lists, those above 15 included."
        ),
        "remediation_impact": (
            "Idle remote sessions (for example one left open with 'terminal monitor') are closed after "
            "10 minutes; sessions with activity are not. Lines with a shorter timeout keep it. No effect "
            "on traffic."
        ),
        "remediation_risk": "low",
    },
    "No IP finger service": {
        "remediation_description": "Turns off the finger service (TCP 79).",
        "remediation_impact": "Nothing legitimate uses it; no effect on access or traffic.",
        "remediation_risk": "low",
    },
    "No IP identd service": {
        "remediation_description": "Turns off the ident service (TCP 113).",
        "remediation_impact": "Nothing legitimate uses it; no effect on access or traffic.",
        "remediation_risk": "low",
    },
    "No TCP small servers": {
        "remediation_description": "Turns off the TCP echo, discard, daytime and chargen services.",
        "remediation_impact": "Only removes diagnostic services; no effect on access or traffic.",
        "remediation_risk": "low",
    },
    "No UDP small servers": {
        "remediation_description": "Turns off the UDP echo, discard and chargen services.",
        "remediation_impact": (
            "Only removes diagnostic services. Some old IP SLA or test setups probing UDP echo on this "
            "device stop getting replies (IP SLA responder is separate and keeps working)."
        ),
        "remediation_risk": "low",
    },
    "No IP source routing": {
        "remediation_description": "Drops IP packets that carry the source-route option.",
        "remediation_impact": (
            "Source-routed packets are discarded instead of forwarded. Normal traffic does not use the "
            "option; no effect on management access."
        ),
        "remediation_risk": "low",
    },
    "Service password encryption": _PASSWORD_ENCRYPTION,
    "Enable secret set (not enable password)": {
        "remediation_description": "Removes the 'enable password' line (the weakly stored enable password).",
        "remediation_impact": (
            "If no 'enable secret' is configured, nothing protects privileged mode any more: from the "
            "console anyone gets enable, and from VTY lines 'enable' fails with '% No password set', "
            "so remote users without privilege 15 (local user or AAA) lose privileged access, Plexus "
            "included if it relies on enable. Configure 'enable secret' first."
        ),
        "remediation_risk": "high",
    },
    "Timestamps on log messages": {
        "remediation_description": (
            "Stamps log messages with date, time to the millisecond, the local time zone and its name."
        ),
        "remediation_impact": (
            "Only changes the format of log lines; syslog parsers that expect the old format may need "
            "adjusting. Times are local, so set the clock time zone too. No effect on traffic."
        ),
        "remediation_risk": "low",
    },
    "HTTP server disabled": {
        "remediation_description": "Turns off the plain HTTP server (TCP 80).",
        "remediation_impact": (
            "The web UI over HTTP stops at once, and features that use the HTTP server stop with it "
            "(HTTP-based web authentication redirects, some older device manager and inventory tools). "
            "The HTTPS server, if enabled, keeps running. No effect on SSH or forwarded traffic."
        ),
        "remediation_risk": "medium",
    },
    "HTTPS server disabled (or secured)": {
        "remediation_description": "Turns off the HTTPS server (TCP 443).",
        "remediation_impact": (
            "The web UI over HTTPS, RESTCONF, and controllers that manage the device over HTTPS (for "
            "example Catalyst Center) lose access at once. To keep HTTPS, edit the command to "
            "'ip http access-class ipv4 <acl>' so only your management addresses reach it. No effect "
            "on SSH or forwarded traffic."
        ),
        "remediation_risk": "high",
    },
    # ── CIS IOS Hardening - Control Plane ────────────────────────────────
    "NTP authentication enabled": {
        "remediation_description": "Turns on NTP authentication ('ntp authenticate').",
        "remediation_impact": (
            "From now on the device only synchronises to NTP servers that use a trusted key. Without "
            "'ntp authentication-key' and 'ntp trusted-key' lines and a matching 'key' on each 'ntp "
            "server', the clock stops synchronising and drifts, which in time breaks certificate "
            "checks, log correlation and time-based ACLs. Configure the keys first."
        ),
        "remediation_risk": "medium",
    },
    "NTP server configured": {
        "remediation_description": "Adds an NTP server and prefers it over other servers.",
        "remediation_impact": (
            "192.0.2.50 is an example address: replace it with your NTP server. When the device first "
            "synchronises the clock can jump, which shifts log timestamps. No effect on traffic."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "Logging buffered configured": {
        "remediation_description": "Keeps the last 64,000 bytes of log messages (informational and above) in memory.",
        "remediation_impact": (
            "Uses 64 KB of memory. Changing the buffer size clears the messages already in the buffer. "
            "No effect on traffic."
        ),
        "remediation_risk": "low",
    },
    "Logging to syslog server": {
        "remediation_description": "Sends log messages to a syslog server.",
        "remediation_impact": (
            "192.0.2.50 is an example address: replace it with your syslog server. No effect on "
            "traffic; log messages are sent over UDP 514 from the nearest interface."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "Logging console level": {
        "remediation_description": "Only sends critical (and more severe) messages to the console.",
        "remediation_impact": (
            "The console shows far fewer messages (it lowers CPU load from slow console output). "
            "Messages still reach the buffer and syslog. No effect on traffic."
        ),
        "remediation_risk": "low",
    },
    "No SNMP community 'public'": _SNMP_PUBLIC,
    "No SNMP community 'private'": _SNMP_PRIVATE,
    "SNMPv3 configured": _SNMPV3_GROUP,
    "CDP disabled globally (or per-interface)": {
        "remediation_description": "Turns off Cisco Discovery Protocol on every interface ('no cdp run').",
        "remediation_impact": (
            "Cisco IP phones lose the voice VLAN and PoE power negotiation they learn over CDP (they "
            "may fall back to LLDP if it runs), so calls can drop. Neighbour discovery stops for "
            "Plexus topology, 'show cdp neighbors', ISE device sensor and auto-QoS phone trust. "
            "Prefer 'no cdp enable' on untrusted edge ports instead of turning it off globally."
        ),
        "remediation_risk": "high",
    },
    "LLDP disabled globally (or per-interface)": {
        "remediation_description": "Turns off LLDP on every interface ('no lldp run').",
        "remediation_impact": (
            "LLDP-MED phones and other vendors' devices lose the voice VLAN and PoE negotiation they "
            "learn over LLDP, so phones can lose service. Neighbour discovery over LLDP stops for "
            "Plexus topology and other tools. Prefer 'no lldp transmit'/'no lldp receive' on "
            "untrusted edge ports."
        ),
        "remediation_risk": "high",
    },
    "Login banner present": {
        "remediation_description": "Sets a login banner warning that access is for authorised users only.",
        "remediation_impact": (
            "Shown before every login; no effect on access or traffic. The text is an example: use "
            "your organisation's approved wording. '#' is the delimiter, so the text must not contain it."
        ),
        "remediation_risk": "low",
    },
    # ── CIS IOS Hardening - Data Plane ───────────────────────────────────
    "CEF enabled": {
        "remediation_description": "Turns on Cisco Express Forwarding ('ip cef').",
        "remediation_impact": (
            "CEF is on by default on current IOS and IOS-XE, so this usually changes nothing. On a "
            "router still process-switching, the forwarding table is built and the switching path "
            "changes, with a short CPU spike."
        ),
        "remediation_risk": "low",
    },
    "No IP directed broadcast": {
        "remediation_description": "Stops the device turning directed broadcasts into link-layer broadcasts.",
        "remediation_impact": (
            "An interface command: replace the example with each interface the finding's config lines "
            "show 'ip directed-broadcast' on (repeat both commands per interface). It is the default "
            "since IOS 12.0; tools that rely on directed broadcasts (Wake-on-LAN across subnets) stop working."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "No IP proxy ARP (global or interface)": {
        "remediation_description": "Stops the device answering ARP requests on behalf of other networks.",
        "remediation_impact": (
            "'ip arp proxy disable' turns proxy ARP off on every interface; to keep it on some, edit "
            "the commands to 'no ip proxy-arp' on the others. Hosts with a wrong subnet mask or no default "
            "gateway, which only worked through proxy ARP, lose reach to other subnets at once."
        ),
        "remediation_risk": "medium",
    },
    "uRPF configured on untrusted interfaces": {
        "remediation_description": (
            "Turns on strict unicast reverse-path forwarding: packets are dropped unless their source "
            "is reachable back through the interface they came in on."
        ),
        "remediation_impact": (
            "An interface command: replace the example with the untrusted (edge or internet) "
            "interfaces. Strict mode drops legitimate traffic wherever routing is asymmetric "
            "(multihomed links, redundant paths, HSRP pairs); use 'reachable-via any' (loose) there. "
            "Never apply it to core or transit links."
        ),
        "remediation_risk": "high",
        "remediation_needs_edit": True,
    },
    "TCP keepalives in": {
        "remediation_description": "Sends keepalives on incoming TCP sessions to the device to clean up dead ones.",
        "remediation_impact": "Idle dead VTY sessions are freed; live sessions are not affected. No effect on traffic.",
        "remediation_risk": "low",
    },
    "TCP keepalives out": {
        "remediation_description": "Sends keepalives on outgoing TCP sessions from the device.",
        "remediation_impact": "Dead outgoing sessions are cleaned up; no effect on traffic or access.",
        "remediation_risk": "low",
    },
    # ── Switch Port Security Baseline ────────────────────────────────────
    "STP portfast on access ports": {
        "remediation_description": (
            "Turns on PortFast for every non-trunk port by default ('spanning-tree portfast default')."
        ),
        "remediation_impact": (
            "Access ports go straight to forwarding when they come up, skipping listening and "
            "learning. If a switch or hub is connected to an access port, a loop can form before "
            "spanning tree reacts; pair it with BPDU guard. No port is bounced and current traffic is "
            "not interrupted."
        ),
        "remediation_risk": "medium",
    },
    "BPDU guard enabled": {
        "remediation_description": (
            "Err-disables any PortFast port that receives a spanning-tree BPDU "
            "('spanning-tree portfast bpduguard default')."
        ),
        "remediation_impact": (
            "Any PortFast access port with a switch, bridging device or some virtualisation hosts "
            "behind it shuts down (err-disabled) as soon as a BPDU arrives, cutting everything behind "
            "it until the port is reset. Check access ports for downstream switches first, and "
            "consider 'errdisable recovery cause bpduguard'."
        ),
        "remediation_risk": "high",
    },
    "STP root guard or loop guard": {
        "remediation_description": "Turns on loop guard on every point-to-point port by default.",
        "remediation_impact": (
            "A blocking or root port that stops receiving BPDUs moves to loop-inconsistent "
            "(blocking) instead of forwarding. That prevents loops from unidirectional links, but a "
            "neighbour that stops sending BPDUs (for example STP turned off on it) loses that link's "
            "traffic. Do not use with root guard on the same port."
        ),
        "remediation_risk": "medium",
    },
    "DHCP snooping enabled": {
        "remediation_description": "Turns on DHCP snooping globally ('ip dhcp snooping').",
        "remediation_impact": (
            "On VLANs listed in 'ip dhcp snooping vlan', DHCP server replies arriving on untrusted "
            "ports are dropped, so uplinks towards DHCP servers or relays must be 'ip dhcp snooping "
            "trust' first or clients stop getting addresses. Option 82 insertion is on by default "
            "and makes some DHCP servers drop requests ('no ip dhcp snooping information option' "
            "avoids it). With no snooping VLANs configured it changes nothing yet."
        ),
        "remediation_risk": "high",
    },
    "Dynamic ARP inspection enabled": {
        "remediation_description": "Turns on Dynamic ARP Inspection for every VLAN (1-4094).",
        "remediation_impact": (
            "ARP packets on untrusted ports are dropped unless they match a DHCP snooping binding or "
            "an ARP ACL: hosts with static addresses, and every host if snooping is not on, lose "
            "connectivity at once. Uplinks must be 'ip arp inspection trust' first, and untrusted "
            "ports err-disable above 15 ARP packets per second. Edit the VLAN range to the access "
            "VLANs you mean."
        ),
        "remediation_risk": "high",
        "remediation_needs_edit": True,
    },
    "VTP mode transparent or off": {
        "remediation_description": "Sets VTP to transparent mode.",
        "remediation_impact": (
            "The switch keeps its current VLANs but no longer takes VLAN changes from the VTP server; "
            "if it is the VTP server, other switches stop receiving its VLAN changes. VLANs then live "
            "in the running config (save it). No traffic is interrupted."
        ),
        "remediation_risk": "medium",
    },
    # ── AAA Authentication Standard ──────────────────────────────────────
    "AAA new-model enabled": {
        "remediation_description": "Turns on the AAA access control model ('aaa new-model').",
        "remediation_impact": (
            "Takes effect on every line at once: with no 'aaa authentication login default' list, "
            "VTY and console logins use the local user database, and line passwords ('password' under "
            "'line vty') stop working. With no local username you are locked out of new sessions; "
            "Plexus included. Add a local privilege-15 user and the AAA method lists first, and keep "
            "a session open while you test."
        ),
        "remediation_risk": "high",
    },
    "AAA authentication login defined": {
        "remediation_description": "Makes every line authenticate logins against the local user database.",
        "remediation_impact": (
            "All logins (VTY and, unless it has its own list, the console) need a local username. "
            "Without one, or for users that only exist on TACACS+/RADIUS, new logins fail and you "
            "can be locked out of the console too. Needs 'aaa new-model'. Check 'show running-config "
            "| include username' first."
        ),
        "remediation_risk": "high",
    },
    "AAA authorization exec": {
        "remediation_description": "Authorises EXEC shells (and their privilege level) from the local user database.",
        "remediation_impact": (
            "Users must exist locally to get a shell; users only known to TACACS+/RADIUS are refused "
            "an EXEC session, and local users get the privilege level of their username line (level 1 "
            "if none), so they may lose enable-level access. Needs 'aaa new-model'."
        ),
        "remediation_risk": "high",
    },
    "AAA accounting commands": {
        "remediation_description": "Sends accounting records of every level-15 command to the TACACS+ servers.",
        "remediation_impact": (
            "Needs a working TACACS+ server group: without one the records go nowhere. Commands keep "
            "working when the server does not answer. Adds a little delay per command. Needs 'aaa "
            "new-model'. Change 'group tacacs+' to your server group name if it differs."
        ),
        "remediation_risk": "medium",
        "remediation_needs_edit": True,
    },
    "Login local for console fallback": {
        "remediation_description": "Makes the console line ask for a local username and password.",
        "remediation_impact": (
            "Console logins need a local username: without one the console is locked and password "
            "recovery is the only way in. On a device with 'aaa new-model' line 'login' commands are "
            "ignored and the AAA lists decide. Check a local user exists first."
        ),
        "remediation_risk": "high",
    },
    # ── Routing Protocol Authentication ──────────────────────────────────
    "No default OSPF passive interface": {
        "remediation_description": "Makes every interface of OSPF process 1 passive by default.",
        "remediation_impact": (
            "Every OSPF adjacency of the process drops at once and its routes are withdrawn, cutting "
            "traffic, unless each neighbour-facing interface gets 'no passive-interface <name>' in "
            "the same change. '1' is an example: if the process id differs a new, empty process is "
            "created. Edit the process id and add the 'no passive-interface' lines first."
        ),
        "remediation_risk": "high",
        "remediation_needs_edit": True,
    },
    # ── SNMP Hardening ───────────────────────────────────────────────────
    "No default 'public' community": _SNMP_PUBLIC,
    "No default 'private' community": _SNMP_PRIVATE,
    "SNMPv3 auth-priv group": _SNMPV3_GROUP,
    "SNMP trap host configured": {
        "remediation_description": "Sends SNMPv3 (auth and priv) traps to a trap receiver.",
        "remediation_impact": (
            "192.0.2.50 is an example address: replace it with your trap receiver. PLEXUS-RO must be "
            "an existing SNMPv3 user name. No effect on traffic."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "SNMP contact set": {
        "remediation_description": "Sets the SNMP contact (sysContact).",
        "remediation_impact": "'NetworkOps' is an example value: use your team's contact. No effect on the device.",
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "SNMP location set": {
        "remediation_description": "Sets the SNMP location (sysLocation).",
        "remediation_impact": "'DataCenter' is an example value: use the device's location. No effect on the device.",
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    # ── Network Device Hygiene ───────────────────────────────────────────
    "Domain name set": {
        "remediation_description": "Sets the device's DNS domain name.",
        "remediation_impact": (
            "'local.net' is an example: use your domain. The domain names the RSA key pair "
            "generated afterwards and is appended to unqualified DNS lookups. No effect on traffic."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "DNS server configured": {
        "remediation_description": "Adds a DNS server for the device's own lookups.",
        "remediation_impact": (
            "192.0.2.50 is an example address: replace it with your DNS server. With 'ip "
            "domain-lookup' on, a mistyped CLI command is looked up in DNS, which can stall the CLI "
            "for a few seconds ('transport preferred none' on lines avoids it)."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "Clock timezone configured": {
        "remediation_description": "Sets the clock time zone and recurring summer time.",
        "remediation_impact": (
            "'EST -5'/'EDT' are examples: use the device's zone. Displayed times and local-time log "
            "timestamps shift by the offset. No effect on traffic."
        ),
        "remediation_risk": "low",
        "remediation_needs_edit": True,
    },
    "Memory free low-watermark": {
        "remediation_description": "Logs a warning when free processor memory falls below 10,000 KB.",
        "remediation_impact": "Only adds a log message; no effect on traffic or access.",
        "remediation_risk": "low",
    },
    "Archive logging enabled": {
        "remediation_description": (
            "Turns on the configuration change log (the last 200 commands, with passwords hidden)."
        ),
        "remediation_impact": "Uses a little memory to keep the log; no effect on traffic or access.",
        "remediation_risk": "low",
    },
    "No plaintext passwords in config": _PASSWORD_ENCRYPTION,
}

RISK_LEVELS = ("low", "medium", "high")
