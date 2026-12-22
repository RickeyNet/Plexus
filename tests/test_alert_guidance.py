"""The "what to check" catalog (netcontrol/alert_guidance.py): every alert
type the code raises and every built-in syslog and trap rule has an entry.

The alert types are found in the source: an ``ALERT_TYPE`` constant, an
``alert_type="..."`` argument or an ``"alert_type": "..."`` key. A new type
without a catalog entry fails here. DB-free: runs with ``--noconftest``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from netcontrol import alert_guidance as ag, host_health, syslog_rules, trap_rules

ROOT = Path(__file__).resolve().parents[1]
_SOURCE_DIRS = ("netcontrol", "routes", "templates")
_TYPE_RE = re.compile(
    r"""(?:\b[A-Z_]*ALERT_TYPE[A-Z_]*\s*(?::[^=\n]*)?=\s*|\balert_type\s*=\s*|["']alert_type["']\s*:\s*)["']([a-z0-9_]+)["']"""
)
# These notices use the channel payload shape but are never stored as
# alerts. Exempt one occurrence each, only in the module that sends it:
# a stored alert with the same name still needs guidance.
_CHANNEL_NOTICES = {
    ROOT / "netcontrol/routes/notification_channels.py": ("test", "digest"),
    ROOT / "netcontrol/routes/reporting.py": ("report",),  # _report_notice
}


def _source_alert_types() -> set[str]:
    found: set[str] = set()
    for folder in _SOURCE_DIRS:
        for path in (ROOT / folder).rglob("*.py"):
            if "sample" in path.name or "__pycache__" in path.parts:
                continue
            types = _TYPE_RE.findall(path.read_text(encoding="utf-8"))
            for notice in _CHANNEL_NOTICES.get(path, ()):
                types.remove(notice)
            found.update(types)
    return found


def test_the_scan_finds_alert_types():
    found = _source_alert_types()
    # The scan is not vacuous: the poll's, the syslog engine's and an integration's types.
    assert {"threshold", "status", "syslog", "vendor_alert", "topology_availability"} <= found


def test_every_alert_type_in_the_code_has_an_entry():
    missing = sorted(_source_alert_types() - set(ag.ALERT_TYPE_ENTRIES))
    assert not missing, f"add these alert types to netcontrol/alert_guidance.py ALERT_TYPE_ENTRIES: {missing}"


def test_the_rule_sources_are_alert_types():
    assert syslog_rules.ALERT_TYPE in ag.ALERT_TYPE_ENTRIES
    assert trap_rules.SOURCE in ag.ALERT_TYPE_ENTRIES
    assert set(ag.RULE_SOURCES) == {syslog_rules.ALERT_TYPE, trap_rules.SOURCE}


@pytest.mark.parametrize(
    ("source", "key"),
    [(syslog_rules.ALERT_TYPE, r.key) for r in syslog_rules.BUILTIN_RULES]
    + [(trap_rules.SOURCE, r.key) for r in trap_rules.TRAP_RULES],
)
def test_every_built_in_rule_has_its_own_entry(source, key):
    assert key in ag.RULE_ENTRIES, f"add the built-in {source} rule {key!r} to RULE_ENTRIES"
    guidance = ag.guidance_for(source, syslog_rules.metric_name(key, source))
    assert guidance["key"] == f"rule:{key}"


def test_every_health_reason_kind_has_an_entry():
    assert set(host_health.KINDS) <= set(ag.KIND_ENTRIES)


def test_every_entry_is_complete():
    for key, entry in ag.catalog().items():
        assert entry["key"] == key
        assert entry["title"].strip() and entry["description"].strip(), key
        assert entry["causes"] and all(c.strip() for c in entry["causes"]), key
        assert entry["checks"] and all(c.strip() for c in entry["checks"]), key
        assert entry["tab"] is None or entry["tab"] in ag.DEVICE_TABS, key


def test_the_device_tabs_match_the_frontend():
    text = (ROOT / "netcontrol/static/frontend/src/lib/devicePath.ts").read_text(encoding="utf-8")
    block = text.split("export const DEVICE_TABS", 1)[1].split("] as const", 1)[0]
    assert tuple(re.findall(r"id: '([a-z]+)'", block)) == ag.DEVICE_TABS


def test_lookup_order():
    # A built-in poll check's metric before its generic type.
    assert ag.guidance_key("threshold", "cpu") == "metric:cpu"
    assert ag.guidance_key("status", "host_down") == "metric:host_down"
    # A custom rule's alert falls back to its source.
    assert ag.guidance_key("syslog", "syslog_custom_7") == "type:syslog"
    assert ag.guidance_key("trap", "trap_link_down") == "rule:link_down"
    # A rule-looking metric of another type is not a rule.
    assert ag.guidance_key("threshold", "syslog_fan") == "type:threshold"
    # A health reason with no alert, by its kind.
    assert ag.guidance_key("", "", "service") == "kind:service"
    assert ag.alert_guidance({"kind": "sla_missed", "alert_type": "sla_breach"})["key"] == "type:sla_breach"
    # Unknown: the general entry.
    unknown = ag.guidance_for("never_raised", "x")
    assert unknown["key"] == ag.GENERAL_KEY and unknown["checks"]


def test_entry_of_every_key_round_trips():
    for key in ag.catalog():
        assert ag.entry_of(key)["key"] == key
    assert ag.entry_of("type:never_raised") is None
    assert ag.entry_of("nonsense") is None
