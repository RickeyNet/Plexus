"""
Migration 0187: correct built-in compliance rules in stored profiles.

Several built-in rules failed a device for a default its configuration does
not show, passed a weak setting, missed valid syntax, or carried a fix that
could not make them pass. Rewrites a stored rule to the form shipped in
``routes.builtin_compliance_profiles`` where its name, type and pattern are
still the built-in's, and its commands where those are too. The VTY fixes
now go to every VTY block of a device, so stored text that says they stop at
line 15 is dropped (the built-in's is read instead). Rules a user edited are
left alone.

The rules are copied here, not imported, so the migration keeps doing the
same thing if the built-in profiles change later.
"""

from __future__ import annotations

import json

VERSION = 187
DESCRIPTION = "Correct built-in compliance rules in stored profiles"

_IN_SECTION = r"[^\r\n]*(?:\r?\n[ \t][^\r\n]*)*?\r?\n[ \t]+"
_TIMEOUT_OFF = r"exec-timeout 0+(?: 0+)?[ \t]*\r?$"
_NOT_NEGATED = r"^[ \t]*(?:(?:[^\sn]|n[^\so]|no\S)[^\r\n]*\s)?"
# An IKEv1 policy that names no encryption: it runs DES.
_NO_ENCR = (
    r"^crypto isakmp policy \d+[ \t]*(?:\r?\n[ \t]+(?:[^e\s]|e[^n\s]|en[^c\s]|enc[^r\s])[^\r\n]*)*"
    r"(?:(?:\r?\n)+\S|\s*\z)"
)
# Every policy that sets how an IKE peer is met; one that names a proposal is checked through it.
_IKE_POLICY = r"^crypto (isakmp policy|ikev1 policy|ikev2 policy|ikev2 proposal)\s"
_BY_PROPOSAL = r"|^\s+proposal\s+(?:[^d\s]|d[^e\s]|de[^f\s]|def[^a\s]|defa[^u\s]|defau[^l\s]|defaul[^t\s])"
_SHA2 = r"(\s+sha(256|384|512))+$"
_WEAK_CIPHER = _NOT_NEGATED + r"(?:encr(?:yption)?\s(?:[^\r\n]*\s)?CIPHER\b|esp-CIPHER\b)"

_SECTION_FIELDS = ("section", "section_if", "section_unless", "default_if", "default_unless")
# The access ports in use, then the trunks.
_ACCESS_LINE = r"^[ \t]+switchport (mode access|(access|voice) vlan)\b"
_NOT_AN_ACCESS_PORT = (
    r"^[ \t]+(shutdown|no switchport|channel-group .*"
    r"|switchport mode (trunk|dot1q-tunnel|private-vlan|fex-fabric)\b.*)$"
)
_TRUNK_LINE = r"^[ \t]+switchport (trunk|mode (trunk|dynamic))\b"
_NOT_A_TRUNK = (
    r"^[ \t]+(shutdown|no switchport|channel-group .*"
    r"|switchport mode (access|dot1q-tunnel|private-vlan|fex-fabric)\b.*)$"
)
_STP_GUARD = r"^[ \t]+spanning-tree (guard (root|loop)|(port type|portfast) network)\b"
# The interfaces the config shows to be untrusted.
_URPF = r"^[ \t]+ip verify unicast (source reachable-via|reverse-path)\b"
_ADDRESS = r"^[ \t]+ip (address (\d|dhcp|negotiated)|unnumbered)"
_OUTSIDE = (
    r"^[ \t]+(ip nat outside|crypto map \S|(zone-member security|description) "
    r"([^\r\n]*[^a-z\r\n])?(outside|untrust(ed)?|internet|isp|wan)([^a-z]|$))"
)

# (name, type, pattern) -> the new pattern and, where they change, the new
# type and section fields (_SECTION_FIELDS), the old and new commands, and the start of guidance the
# old ones had.
_REWRITES: dict[tuple[str, str, str], dict] = {
    ("Console timeout set", "regex_match", r"line con 0[\s\S]*?exec-timeout\s+\d+"): {
        "type": "regex_not_match",
        "pattern": r"^line con 0" + _IN_SECTION + _TIMEOUT_OFF,
    },
    ("VTY timeout set", "regex_match", r"line vty[\s\S]*?exec-timeout\s+\d+"): {
        "type": "regex_not_match",
        "pattern": r"^line vty " + _IN_SECTION + _TIMEOUT_OFF,
    },
    ("No Telnet on VTY lines", "must_not_contain", "transport input telnet"): {
        "type": "regex_not_match",
        "pattern": (
            r"^[ \t]*transport input telnet\b|^line vty "
            + _IN_SECTION
            + r"transport input (?:[^\r\n]*\s)?(?:all|telnet)\b"
        ),
    },
    ("VTY requires SSH", "regex_match", r"line vty[\s\S]*?transport input ssh"): {
        "type": "section_match",
        "section": r"^line vty\b",
        "pattern": r"^\s+transport input (ssh|none)$",
    },
    (
        "SHA-256 or higher hash",
        "regex_match",
        r"integrity\s+sha(256|384|512)|hash\s+sha(256|384|512)",
    ): {
        "type": "section_match",
        "section": _IKE_POLICY,
        "pattern": (
            r"^\s+(hash|integrity)"
            + _SHA2
            + r"|^\s+encryption(\s+aes-gcm(-\d+)?)+$[\s\S]*^\s+prf"
            + _SHA2
            + _BY_PROPOSAL
        ),
    },
    ("DH group 14 or higher", "regex_match", r"group\s+(1[4-9]|2[0-4])"): {
        "type": "section_match",
        "section": _IKE_POLICY,
        "pattern": r"^\s+group(\s+(1[4-9]|2[0-4]|31))+$" + _BY_PROPOSAL,
    },
    (
        "HTTPS server disabled (or secured)",
        "regex_match",
        r"no ip http secure-server|ip http secure-server",
    ): {
        "pattern": r"^no ip http secure-server|^ip http access-class\b",
        "old_fix": ["no ip http secure-server"],
        "new_fix": ["no ip http secure-server"],
        "old_impact": "The web UI over HTTPS, RESTCONF, and controllers",
    },
    ("No DES encryption policies", "must_not_contain", "encryption des"): {
        "type": "regex_not_match",
        "pattern": _WEAK_CIPHER.replace("CIPHER", "des") + "|" + _NO_ENCR,
    },
    ("No 3DES-only crypto maps", "must_not_contain", "encryption 3des"): {
        "type": "regex_not_match",
        "pattern": _WEAK_CIPHER.replace("CIPHER", "3des"),
    },
    ("No MD5 authentication", "must_not_contain", "authentication md5"): {
        "type": "regex_not_match",
        "pattern": _NOT_NEGATED
        + r"(?:authentication\s+md5\b|(?:hash|integrity|prf)\s(?:[^\r\n]*\s)?md5\b|(?:esp|ah)-md5-hmac\b)",
    },
    ("CEF enabled", "regex_match", r"ip cef|ipv6 cef"): {
        "type": "must_not_contain",
        "pattern": "no ip cef",
    },
    ("No IP directed broadcast", "must_contain", "no ip directed-broadcast"): {
        "type": "must_not_contain",
        "pattern": "ip directed-broadcast",
        "old_fix": ["no ip directed-broadcast"],
        "new_fix": ["interface <interface-name>", "no ip directed-broadcast"],
        "old_impact": "'no ip directed-broadcast' is an interface command",
    },
    ("No IP proxy ARP (global or interface)", "regex_match", r"no ip proxy-arp"): {
        "pattern": r"no ip proxy-arp|^ip arp proxy disable",
        "old_fix": ["no ip proxy-arp"],
        "new_fix": ["ip arp proxy disable"],
        "old_impact": "'no ip proxy-arp' is an interface command",
    },
    ("uRPF configured on untrusted interfaces", "regex_match", r"ip verify unicast source reachable-via"): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": rf"{_URPF}|({_ADDRESS})[\s\S]*({_OUTSIDE})|({_OUTSIDE})[\s\S]*({_ADDRESS})",
        "section_unless": r"^interface (loopback|tunnel)|^[ \t]+shutdown$",
        "pattern": _URPF,
        "old_fix": ["ip verify unicast source reachable-via rx"],
        "new_fix": ["interface <untrusted-interface>", "ip verify unicast source reachable-via rx"],
        "old_impact": "An interface command: edit the commands",
    },
    ("BPDU guard enabled", "regex_match", r"spanning-tree\s+(portfast\s+)?bpduguard\s+(enable|default)"): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": _ACCESS_LINE,
        "section_unless": _NOT_AN_ACCESS_PORT,
        "pattern": r"^[ \t]+spanning-tree bpduguard enable$",
        "default_if": r"^spanning-tree (portfast (edge )?|port type edge )bpduguard default$",
        "default_unless": r"^[ \t]+spanning-tree bpduguard disable$",
    },
    ("STP portfast on access ports", "regex_match", r"spanning-tree portfast\s*(edge)?"): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": _ACCESS_LINE,
        "section_unless": _NOT_AN_ACCESS_PORT,
        "pattern": r"^[ \t]+spanning-tree (portfast( edge)?( trunk)?|port type edge( trunk)?)$",
        "default_if": r"^spanning-tree (portfast( edge)?|port type edge) default$",
        "default_unless": r"^[ \t]+spanning-tree (portfast (disable|network)|port type (normal|network))\b",
    },
    ("Unused ports shutdown", "regex_match", r"interface.*\n(?:.*\n)*?\s+shutdown"): {
        "type": "section_match",
        "section": r"^interface (?:[^a\s]\S*)?(?:Ethernet|GigE)\d[\d/]*$",
        "section_if": (
            r"\A.*\z|^[ \t]+shutdown$"
            r"|^[ \t]+description(?:[^\r\n]*[^a-z\r\n])"
            r"(?:un-?used|not[ _-](?:in[ _-]use|used)|spare|vacant)(?:[^a-z]|$)"
        ),
        "pattern": r"^[ \t]+shutdown$",
        "default_if": r"^system default switchport shutdown$",
        "default_unless": r"^[ \t]+no shutdown$",
    },
    (
        "Native VLAN is not VLAN 1",
        "regex_match",
        r"switchport trunk native vlan\s+(?:[02-9]|1\d)\d*",
    ): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": _TRUNK_LINE,
        "section_unless": _NOT_A_TRUNK,
        "pattern": r"^[ \t]+switchport trunk native vlan\s+(?:[02-9]|1\d)\d*",
    },
    ("STP root guard or loop guard", "regex_match", r"spanning-tree guard (root|loop)"): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": r"^[ \t]+switchport mode (trunk|dynamic)\b|" + _STP_GUARD,
        "section_unless": r"^[ \t]+(shutdown|no switchport|channel-group .*)$",
        "pattern": _STP_GUARD,
        "default_if": r"^spanning-tree loopguard default$",
        "default_unless": r"^[ \t]+spanning-tree guard none$",
    },
    ("Storm control configured", "regex_match", r"storm-control broadcast level\s+\d+"): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": _ACCESS_LINE,
        "section_unless": _NOT_AN_ACCESS_PORT,
        "pattern": r"^[ \t]+storm-control broadcast level\s+((pps|bps)\s+)?\d+",
    },
    ("Port security enabled on access ports", "regex_match", r"switchport port-security"): {
        "type": "section_match",
        "section": r"^interface\s",
        "section_if": _ACCESS_LINE,
        "section_unless": r"^interface port-channel|" + _NOT_AN_ACCESS_PORT,
        "pattern": (r"^[ \t]+(switchport port-security|(authentication|access-session|dot1x) port-control auto)$"),
    },
    (
        "EIGRP authentication configured",
        "regex_match",
        r"ip authentication mode eigrp|ip authentication key-chain eigrp",
    ): {
        "pattern": (
            r"ip(v6)? authentication (mode|key-chain) eigrp"
            r"|^router eigrp " + _IN_SECTION + r"authentication (mode (md5|hmac-sha-256)|key-chain)\b"
        ),
    },
    ("No default OSPF passive interface", "regex_match", r"passive-interface (default|Vlan|Loopback)"): {
        "pattern": r"^router ospf " + _IN_SECTION + r"passive-interface (default|Vlan|Loopback)",
    },
    ("AES-256 or AES-GCM in use", "regex_match", r"encryption\s+(aes-256|aes-gcm-256|aes\s+256)"): {
        "pattern": (
            r"\bencr(yption)?\s[^\r\n]*?\baes([ -]cbc)?[ -]256\b"
            r"|\bencryption\s[^\r\n]*?\baes-gcm\b"
            r"|\besp-(aes[ -]256|256-aes|gcm)\b"
        ),
    },
    ("SNMPv3 user configured", "regex_match", r"snmp-server user\s+\S+\s+\S+\s+v3\s+auth\s+sha"): {
        "pattern": r"snmp-server user\s+\S+\s+\S+\s+(v3\s+)?(encrypted\s+)?auth\s+sha",
    },
    ("DNS server configured", "regex_match", r"ip name-server\s+\d+\.\d+\.\d+\.\d+"): {
        "pattern": r"ip name-server\s+(vrf\s+\S+\s+)?\d+\.\d+\.\d+\.\d+",
    },
    ("Crypto key generated", "regex_match", r"crypto key generate|crypto pki"): {
        "pattern": r"crypto pki|^ip ssh (version 2|rsa keypair-name)|transport input [^\r\n]*\bssh\b",
    },
}

_VTY_SSH = (
    ["line vty 0 4", "transport input ssh", "line vty 5 15", "transport input ssh"],
    {
        "remediation_description": "Sets 'transport input ssh' on VTY lines 0-4 and 5-15, so only SSH",
        "remediation_impact": "New Telnet sessions are refused at once (sessions already open stay until",
    },
)
# Rule name -> its commands, and the start of guidance that says they stop at line 15.
_VTY_TEXT: dict[str, tuple[list[str], dict[str, str]]] = {
    "No Telnet on VTY lines": _VTY_SSH,
    "VTY requires SSH": _VTY_SSH,
    "VTY timeout set": (
        ["line vty 0 4", "exec-timeout 10 0", "line vty 5 15", "exec-timeout 10 0"],
        {"remediation_description": "Logs idle SSH/Telnet sessions out after 10 minutes on VTY lines 0-15."},
    ),
}


def _drop_vty_text(rule: dict) -> bool:
    """Drop the stored guidance of an unedited VTY fix in place; False when there is none."""
    name = rule.get("name")
    commands, old_text = _VTY_TEXT.get(name, ([], {})) if isinstance(name, str) else ([], {})
    if rule.get("remediation") != commands:
        return False
    stale = [field for field, start in old_text.items() if str(rule.get(field) or "").startswith(start)]
    for field in stale:
        rule.pop(field)
    return bool(stale)


def _rewrite_rule(rule: dict) -> bool:
    """Correct one stored rule in place; False when it is not a built-in's."""
    try:
        change = _REWRITES.get((rule.get("name"), rule.get("type"), rule.get("pattern")))
    except TypeError:  # a value that is not text
        return False
    if change is None:
        return False
    rule["type"] = change.get("type", rule["type"])
    rule["pattern"] = change["pattern"]
    rule.update({field: change[field] for field in _SECTION_FIELDS if field in change})
    if "old_fix" in change and rule.get("remediation") == change["old_fix"]:
        rule["remediation"] = list(change["new_fix"])
        # The text about the old commands; the built-in's is read instead.
        if str(rule.get("remediation_impact") or "").startswith(change["old_impact"]):
            rule.pop("remediation_impact")
            rule.pop("remediation_needs_edit", None)
            rule.pop("remediation_risk", None)
    return True


def _rewrite(rules_text: str) -> str | None:
    """The rules JSON with its built-in rules corrected, or None when
    nothing changes (or the stored value is not a JSON rule list)."""
    try:
        rules = json.loads(rules_text or "[]")
    except ValueError:
        return None
    if not isinstance(rules, list):
        return None
    # Lists, not generators: every rule is rewritten.
    changed = [_rewrite_rule(rule) for rule in rules if isinstance(rule, dict)]
    changed += [_drop_vty_text(rule) for rule in rules if isinstance(rule, dict)]
    return json.dumps(rules) if any(changed) else None


async def up(db) -> None:
    cursor = await db.execute("SELECT id, rules FROM compliance_profiles")
    for row in await cursor.fetchall():
        new_text = _rewrite(row[1])
        if new_text is not None:
            await db.execute("UPDATE compliance_profiles SET rules = ? WHERE id = ?", (new_text, row[0]))
    await db.commit()
