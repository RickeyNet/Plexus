"""tools/upgrade_check.py: the comparison of stored compliance rules with the built-in ones.

No database: runs DB-free with ``pytest --noconftest tests/test_upgrade_check.py``.
CI runs the tool itself (the "Update check" step).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("upgrade_check", REPO_ROOT / "tools" / "upgrade_check.py")
assert _spec is not None and _spec.loader is not None
upgrade_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(upgrade_check)

NTP = {"name": "NTP", "type": "regex_match", "pattern": "^ntp server", "remediation": ["ntp server 192.0.2.5"]}
VTY = {"name": "VTY", "type": "section_match", "section": "^line vty", "pattern": "ssh"}


def _stale(stored: list[dict], builtin: list[dict], profile: str = "Baseline") -> list[str]:
    return upgrade_check.stale_rules({profile: json.dumps(stored)}, [("Baseline", "", "high", builtin)])


def test_rules_that_match_the_builtin_ones_are_not_stale():
    assert _stale([NTP, VTY], [NTP, VTY]) == []


def test_a_changed_rule_is_named_with_what_differs():
    assert _stale([NTP, VTY], [{**NTP, "pattern": "^ntp (server|peer)"}, VTY]) == ["Baseline / NTP: pattern"]
    new = {**VTY, "type": "regex_match", "section_if": "x"}
    assert _stale([VTY], [new]) == ["Baseline / VTY: section_if, type"]
    assert _stale([NTP], [{**NTP, "remediation": ["ntp server 192.0.2.6"]}]) == ["Baseline / NTP: remediation"]
    # A field the built-in rule no longer has.
    assert _stale([VTY], [{k: v for k, v in VTY.items() if k != "section"}]) == ["Baseline / VTY: section"]


def test_what_is_read_from_the_builtin_rule_is_not_stale():
    guided = {
        **NTP,
        "remediation_impact": "None.",
        "remediation_risk": "low",
        "applies_if": "^ntp",
        "applies_when": "x",
    }
    assert _stale([NTP], [guided]) == []
    assert _stale([{**guided, "remediation_impact": "Old text.", "applies_when": "y"}], [guided]) == []
    # A stored condition is used as it is, so an old one stays old.
    assert _stale([{**guided, "applies_if": "^ntp peer"}], [guided]) == ["Baseline / NTP: applies_if"]


def test_rules_and_profiles_on_one_side_only_are_not_stale():
    assert _stale([NTP], [NTP, VTY]) == []
    assert _stale([NTP, VTY], [NTP]) == []
    assert _stale([NTP], [{**NTP, "pattern": "x"}], profile="Retired") == []


def test_the_profiles_a_build_stores_match_that_build():
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    stored = {name: json.dumps(rules) for name, _description, _severity, rules in BUILTIN_PROFILES}
    assert upgrade_check.stale_rules(stored, BUILTIN_PROFILES) == []
