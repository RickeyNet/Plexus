"""
Migration 0189: the built-in compliance rules about every item, in stored profiles.

Five built-in rules are about every BGP neighbor, routing interface or SNMP
community, but their pattern passed the whole device for one good one. They
are ``config_check`` rules now (``netcontrol.compliance_checks``). Rewrites a
stored rule whose name, type and pattern are still the built-in's; a rule a
user edited is left alone.

The patterns are copied here, not imported, so the migration keeps doing the
same thing if the built-in profiles change later.
"""

from __future__ import annotations

import json

VERSION = 189
DESCRIPTION = "Compliance rules about every neighbor, interface or community check each one"

_TYPE = "config_check"
# (name, type, pattern) -> the check that takes the pattern's place.
_REWRITES: dict[tuple[str, str, str], str] = {
    (
        "OSPF authentication configured",
        "regex_match",
        r"ip ospf (message-digest-key|authentication)",
    ): "ospf_authentication",
    (
        "EIGRP authentication configured",
        "regex_match",
        r"ip(v6)? authentication (mode|key-chain) eigrp"
        r"|^router eigrp [^\r\n]*(?:\r?\n[ \t][^\r\n]*)*?\r?\n[ \t]+"
        r"authentication (mode (md5|hmac-sha-256)|key-chain)\b",
    ): "eigrp_authentication",
    ("BGP neighbor password set", "regex_match", r"neighbor\s+\S+\s+password"): "bgp_neighbor_password",
    (
        "Prefix lists or route maps on BGP",
        "regex_match",
        r"neighbor\s+\S+\s+(prefix-list|route-map)",
    ): "bgp_neighbor_policy",
    (
        "SNMP community with ACL restriction",
        "regex_match",
        r"snmp-server community\s+\S+\s+(RO|RW)\s+\S+",
    ): "snmp_community_acl",
}


def _rewrite_rule(rule: dict) -> bool:
    """Turn one stored rule into its check in place; False when it is not a built-in's."""
    try:
        check = _REWRITES.get((rule.get("name"), rule.get("type"), rule.get("pattern")))
    except TypeError:  # a value that is not text
        return False
    if check is None:
        return False
    rule.update(type=_TYPE, check=check)
    del rule["pattern"]
    return True


def _rewrite(rules_text: str) -> str | None:
    """The rules JSON with those rules changed, or None when nothing
    changes (or the stored value is not a JSON rule list)."""
    try:
        rules = json.loads(rules_text or "[]")
    except ValueError:
        return None
    if not isinstance(rules, list):
        return None
    # A list, not a generator: every rule is rewritten.
    changed = [_rewrite_rule(rule) for rule in rules if isinstance(rule, dict)]
    return json.dumps(rules) if any(changed) else None


async def up(db) -> None:
    cursor = await db.execute("SELECT id, rules FROM compliance_profiles")
    for row in await cursor.fetchall():
        new_text = _rewrite(row[1])
        if new_text is not None:
            await db.execute("UPDATE compliance_profiles SET rules = ? WHERE id = ?", (new_text, row[0]))
    await db.commit()
