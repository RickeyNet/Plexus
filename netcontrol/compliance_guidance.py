"""
compliance_guidance.py -- what a compliance rule's fix does and how risky it is.

A host compliance rule may carry remediation commands and, with them:

- ``remediation_description``: what the commands change, in plain words;
- ``remediation_impact``: their effect on the device and its traffic;
- ``remediation_risk``: ``low`` | ``medium`` | ``high`` (high: can cut
  management access or traffic);
- ``remediation_needs_edit``: the commands hold example values that must be
  changed before they are pushed.

Built-in rules get these from ``routes.builtin_compliance_guidance``. Stored
copies of built-in rules made before the fields existed lack them, so
``with_guidance`` supplies them at read time from the built-in catalogue (by
profile and rule name, else rule name), and flags commands that still hold
documentation addresses or ``<placeholders>``. Nothing here touches the
database or a device.

A rule may also hold the condition it applies under: ``applies_if``, a
regular expression the configuration must match for a failure to count, and
``applies_when``, that condition in words. ``rule_condition`` reads it the
same way: from the rule, else from the built-in rule it copies unchanged.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Iterable

from routes.builtin_compliance_guidance import RISK_LEVELS

from netcontrol.integrations.pathtrace.ios_config import blocks

GUIDANCE_FIELDS = ("remediation_description", "remediation_impact", "remediation_risk")

# Limits of a rule's remediation commands (stored or edited before a push).
MAX_COMMANDS = 200
MAX_COMMAND_CHARS = 1000
_MAX_DESCRIPTION_CHARS = 2000
_MAX_IMPACT_CHARS = 4000
_MAX_CONDITION_CHARS = 500

# Example values that must never reach a device unedited: the documentation
# address ranges, example domains, and ``<placeholder>`` tokens.
_PLACEHOLDER_RE = re.compile(
    r"\b(?:192\.0\.2\.\d{1,3}|198\.51\.100\.\d{1,3}|203\.0\.113\.\d{1,3}"
    r"|2001:db8:[0-9a-f:]*"
    r"|(?:[a-z0-9-]+\.)*example\.(?:com|net|org))\b"
    r"|<[^<>\s][^<>]*>",
    re.IGNORECASE,
)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# First words of IOS commands too broad to match config lines on alone: the
# second word is part of the key ("ip ssh", "snmp-server community").
_BROAD_WORDS = frozenset(
    {
        "aaa",
        "archive",
        "banner",
        "clock",
        "crypto",
        "ip",
        "ipv6",
        "line",
        "logging",
        "login",
        "memory",
        "ntp",
        "router",
        "service",
        "snmp-server",
        "spanning-tree",
        "transport",
        "vtp",
    }
)
RELATED_LINES_MAX = 40


def parse_rules(raw: object) -> list[dict]:
    """A profile's rules (stored as JSON text or a list) as a list of dicts."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError:
            return []
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


def remediation_placeholders(commands: Iterable[str]) -> list[str]:
    """The example values in ``commands`` (documentation addresses, example
    domains, ``<placeholders>``), each once, in order."""
    found: list[str] = []
    for command in commands:
        for match in _PLACEHOLDER_RE.finditer(str(command)):
            if match.group(0) not in found:
                found.append(match.group(0))
    return found


@functools.cache
def _builtin_rules() -> dict[str, list[tuple[str, dict]]]:
    """Rule name -> ``(profile name, rule)`` of every built-in rule with remediation."""
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    index: dict[str, list[tuple[str, dict]]] = {}
    for profile_name, _description, _severity, rules in BUILTIN_PROFILES:
        for rule in rules:
            if rule.get("remediation"):
                index.setdefault(rule["name"], []).append((profile_name, rule))
    return index


def _rule_key(rule: dict) -> tuple[str, ...]:
    """What makes a rule an unchanged copy of a built-in one."""
    fields = (("name", ""), ("type", "must_contain"), ("pattern", ""), ("check", ""))
    return tuple(str(rule.get(field) or default) for field, default in fields)


@functools.cache
def _builtin_conditions() -> dict[tuple[str, ...], tuple[str, str]]:
    """``_rule_key`` -> (applies_if, applies_when) of every built-in rule with a condition."""
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    return {
        _rule_key(rule): (rule["applies_if"], rule.get("applies_when") or "")
        for _name, _description, _severity, rules in BUILTIN_PROFILES
        for rule in rules
        if rule.get("applies_if")
    }


def rule_condition(rule: dict) -> tuple[str, str]:
    """The regular expression a configuration must match for ``rule`` to
    apply, and that condition in words; two empty strings when the rule
    always applies. A rule without an ``applies_if`` key that is an unchanged
    copy of a built-in rule (name, type, pattern and check) has the built-in's; an
    empty ``applies_if`` turns it off."""
    if "applies_if" in rule:
        pattern = rule["applies_if"]
        if not isinstance(pattern, str) or not pattern:
            return "", ""
        return pattern, str(rule.get("applies_when") or "")
    return _builtin_conditions().get(_rule_key(rule), ("", ""))


def builtin_rule(profile_name: str, rule_name: str, commands: list[str] | None = None) -> dict | None:
    """The built-in rule a stored rule is a copy of: the one of the same
    profile and rule name, else one with the same name and commands, else
    the first of that name; ``None`` when no built-in rule has the name."""
    candidates = _builtin_rules().get(rule_name or "")
    if not candidates:
        return None
    for name, rule in candidates:
        if name == profile_name:
            return rule
    if commands is not None:
        for _name, rule in candidates:
            if list(rule["remediation"]) == list(commands):
                return rule
    return candidates[0][1]


def with_guidance(rule: dict, profile_name: str = "", *, computed: bool = True) -> dict:
    """A copy of ``rule`` with its fix guidance complete: fields the rule
    lacks come from the built-in rule it copies; ``remediation_placeholders``
    lists example values in its commands, and ``remediation_needs_edit`` is
    true when there are any (or the built-in says so and the commands are
    unchanged). The condition it applies under (``rule_condition``) is filled
    in too. ``computed`` False: only the stored fields are filled in
    (what a rule editor shows and saves back). A rule with no remediation
    gets its condition only."""
    out = dict(rule)
    applies_if, applies_when = rule_condition(rule)
    if applies_if and "applies_if" not in rule:
        out["applies_if"] = applies_if
        out["applies_when"] = applies_when
    commands = [str(c) for c in rule.get("remediation") or []]
    if not commands:
        return out
    builtin = builtin_rule(profile_name, str(rule.get("name") or ""), commands)
    if builtin is not None:
        for field in GUIDANCE_FIELDS:
            if not out.get(field) and builtin.get(field):
                out[field] = builtin[field]
        if (
            "remediation_needs_edit" not in rule
            and builtin.get("remediation_needs_edit")
            and list(builtin["remediation"]) == commands
        ):
            out["remediation_needs_edit"] = True
    if out.get("remediation_risk") not in RISK_LEVELS:
        out.pop("remediation_risk", None)
    if not computed:
        return out
    placeholders = remediation_placeholders(commands)
    out["remediation_placeholders"] = placeholders
    out["remediation_needs_edit"] = bool(out.get("remediation_needs_edit")) or bool(placeholders)
    return out


def rules_with_guidance(raw_rules: object, profile_name: str = "", *, computed: bool = True) -> list[dict]:
    """Every rule of a profile through ``with_guidance``."""
    return [with_guidance(rule, profile_name, computed=computed) for rule in parse_rules(raw_rules)]


def find_rule(raw_rules: object, rule_name: str, profile_name: str = "") -> dict | None:
    """The rule named ``rule_name`` with its guidance, or ``None``."""
    for rule in parse_rules(raw_rules):
        if rule.get("name") == rule_name:
            return with_guidance(rule, profile_name)
    return None


def missing_router_sections(commands: Iterable[str], config_text: str) -> list[str]:
    """The ``router <protocol> <id>`` commands whose process the
    configuration does not have: pushing one would start a new routing
    process."""
    existing = [line.split() for line in config_text.lower().splitlines() if line.startswith("router ")]
    missing: list[str] = []
    for command in commands:
        words = command.lower().split()
        if words[:1] == ["router"] and not any(line[: len(words)] == words for line in existing):
            missing.append(command.strip())
    return missing


# The VTY lines every device has, or may have: a fix that gives them all the
# same settings means every VTY line.
_DEFAULT_VTY_LINES = range(16)
_VTY_HEADER = re.compile(r"line vty (\d+)(?: (\d+))?", re.IGNORECASE)


def every_vty_settings(commands: Iterable[str]) -> list[str]:
    """The commands a fix gives every VTY line: what its ``line vty``
    sections set, when they all set the same and together hold lines 0 to
    15. Empty for any other fix (chosen lines, or more than VTY lines)."""
    sections: list[tuple[range, list[str]]] = []
    for command in (c.strip() for c in commands):
        header = _VTY_HEADER.fullmatch(command)
        if header:
            first, last = int(header[1]), int(header[2] or header[1])
            sections.append((range(first, last + 1), []))
        elif not sections:
            return []
        else:
            sections[-1][1].append(command)
    if not all(any(number in lines for lines, _ in sections) for number in _DEFAULT_VTY_LINES):
        return []
    settings = sections[0][1]
    return settings if all(other == settings for _, other in sections) else []


def _idle_seconds(words: list[str]) -> int:
    """The seconds of a split ``exec-timeout <minutes> [<seconds>]``; 0 is never."""
    minutes, seconds = ([int(w) for w in words[1:3] if w.isdecimal()] + [0, 0])[:2]
    return minutes * 60 + seconds


def _loosens(command: str, block: list[str]) -> bool:
    """Whether ``command`` would undo a stricter line of a VTY block: open a
    closed one, or lengthen its idle timeout."""
    words = command.lower().split()
    for theirs in (line.lower().split() for line in block):
        if words[:2] == ["transport", "input"] and theirs == ["transport", "input", "none"]:
            return True
        if words[:1] == theirs[:1] == ["exec-timeout"] and 0 < _idle_seconds(theirs) <= _idle_seconds(words):
            return True
    return False


def commands_for_every_vty(commands: list[str], config_text: str) -> list[str]:
    """``commands`` fitted to one device: a fix for every VTY line
    (``every_vty_settings``) names the VTY blocks its configuration has,
    rather than lines 0 to 15, and leaves a block's stricter settings. Any
    other fix, and one for a configuration with no VTY block to change,
    stays as it is."""
    settings = every_vty_settings(commands)
    fitted: list[str] = []
    for block in blocks(config_text) if settings else []:
        if not _VTY_HEADER.fullmatch(block.header):
            continue
        lines = [line for _indent, line in block.children]
        wanted = [command for command in settings if not _loosens(command, lines)]
        if wanted:
            fitted += [block.header, *wanted]
    return fitted or list(commands)


def clean_commands(commands: object) -> list[str]:
    """Remediation commands as pushed: trailing spaces and blank lines
    dropped. ``ValueError`` (a message for the API) when they are not a list
    of text, too many or too long, or hold control characters."""
    if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
        raise ValueError("Remediation commands must be a list of text lines")
    lines = [c.rstrip() for c in commands if c.strip()]
    if not lines:
        raise ValueError("Remediation commands are empty")
    if len(lines) > MAX_COMMANDS:
        raise ValueError(f"At most {MAX_COMMANDS} remediation commands")
    for line in lines:
        if len(line) > MAX_COMMAND_CHARS:
            raise ValueError(f"A remediation command is longer than {MAX_COMMAND_CHARS} characters")
        if _CONTROL_CHARS.search(line) or "\n" in line or "\r" in line:
            raise ValueError("A remediation command holds a line break or control character")
    return lines


def validate_remediation_fields(rules: object) -> str | None:
    """The first problem with the remediation and condition fields of ``rules`` as an
    error message for the API, or None when they are valid."""
    if not isinstance(rules, list):
        return None
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        name = rule.get("name") or "(unnamed)"
        if rule.get("remediation") not in (None, []):
            try:
                clean_commands(rule["remediation"])
            except ValueError as exc:
                return f"Rule {name}: {exc}"
        for field, limit in (
            ("remediation_description", _MAX_DESCRIPTION_CHARS),
            ("remediation_impact", _MAX_IMPACT_CHARS),
            ("applies_if", _MAX_CONDITION_CHARS),
            ("applies_when", _MAX_CONDITION_CHARS),
        ):
            value = rule.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                return f"Rule {name}: {field} must be text of at most {limit} characters"
        risk = rule.get("remediation_risk")
        if risk not in (None, "") and risk not in RISK_LEVELS:
            return f"Rule {name}: remediation_risk must be low, medium or high"
        needs_edit = rule.get("remediation_needs_edit")
        if needs_edit is not None and not isinstance(needs_edit, bool):
            return f"Rule {name}: remediation_needs_edit must be true or false"
    return None


def _command_key(command: str) -> str | None:
    """The leading words a config line must start with to relate to
    ``command`` (``no`` dropped); None for a line that is not a command."""
    words = command.strip().lower().split()
    if words and words[0] == "no":
        words = words[1:]
    if not words or not words[0][0].isalpha():
        return None
    if words[0] in _BROAD_WORDS and len(words) > 1 and words[1][0].isalpha():
        return f"{words[0]} {words[1]}"
    return words[0]


def _starts_with_key(line: str, key: str) -> bool:
    return line == key or line.startswith(key + " ")


def related_config_lines(rule: dict, config_text: str, *, limit: int = RELATED_LINES_MAX) -> list[str]:
    """The lines of ``config_text`` the rule's fix would touch: lines that
    start like its commands (or hold a ``must_*`` pattern), with the section
    header of an indented one. At most ``limit`` lines, unmasked."""
    keys = {k for k in (_command_key(str(c)) for c in rule.get("remediation") or []) if k}
    pattern = str(rule.get("pattern") or "").strip().lower()
    literal = pattern if rule.get("type") in ("must_contain", "must_not_contain") and pattern else ""
    if literal.startswith("no "):
        literal = literal[3:]
    out: list[str] = []
    header = ""
    header_added = False
    for raw in config_text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip() == "!":
            continue
        indented = line[0] in " \t"
        if not indented:
            header, header_added = line, False
        body = line.strip().lower()
        bare = body[3:] if body.startswith("no ") else body
        if not (any(_starts_with_key(bare, k) for k in keys) or (literal and literal in bare)):
            continue
        if indented and header and not header_added:
            out.append(header)
            header_added = True
        elif not indented:
            header_added = True
        out.append(line)
        if len(out) >= limit:
            break
    return out
