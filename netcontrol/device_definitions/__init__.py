"""Device definitions: one YAML file per kind of SNMP device that says, as
data, what the monitoring poll reads from it.

Design: ``docs/superpowers/specs/2026-12-29-device-definitions-design.md``.
The built-in files live beside this module (``<key>.yaml``). A definition
gives a device type (``device_type`` and ``also_device_types``):

* its CPU, memory and uptime objects: an OID map entry, key for key what
  ``metrics_engine.VENDOR_OID_DEFAULTS`` holds (``Definition.oid_map``;
  ``metrics_engine.resolve_oids_for_device`` asks for it after an
  administrator's vendor OID entry and before the built-in map);
* its health plan (``Definition.plan``; ``health_checks.plan_for_device``):
  readers that exist in Python, by name (``use``), and state tables of
  power supplies, fans and temperature sensors it declares itself
  (``table``), compiled to ``snmp_health.TableSource``. Their rows land in
  the existing checks, metrics and alerts (``power_supply_down``,
  ``fan_down``, ``temperature_alarm``);
* its special readings: custom OID entries (``custom_oids.OidEntry``), read
  after the entries of an administrator's profiles
  (``custom_oids.entries_for_host``) and stored, charted and alerted on as
  custom metrics.

``match`` and ``identity`` (recognition and name, model, serial, version at
discovery) are validated and kept here; the poll does not use them. A poll
finds its definition by the host's device type alone (``definition_for``):
no extra request, no file read, no query.

A remote poller gets the OID map and the readings in its work as it gets
any other (``oid_maps``, ``custom_oids``). The health plan travels as the
work's optional ``health_tables`` key: per device type, the definition's
whole ``health`` list (``Definition.health_work``), which the agent checks
with this module's own validator (``compile_remote_plan``) before it reads
anything by it. The whole list, not the declared tables alone, so the plan
a poller reads is central's and not a mix of two versions.

A broken definition is refused whole with each problem, its line and its
path (``DefinitionError``); it never loads in part. ``load_folder`` skips
it, logs it and keeps it in ``Loaded.problems``; the other files load, and
the device types it served read what they read without it. Nothing here
raises into a poll: a missing folder or an unreadable file is a logged
problem and today's code paths.

No regular expression of a definition's author runs anywhere: matching is
by prefix and word, and the format has no pattern field.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from netcontrol import custom_oids, environment_health as env, health_checks, snmp_health as sh, yaml_safe
from netcontrol.device_categories import DEVICE_CATEGORIES
from netcontrol.routes import metrics_engine, snmp
from netcontrol.routes.host_identity import configured_device_name
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.device_definitions")

# The format this version reads (``schema``). A lower one is upgraded in
# memory (``_UPGRADES``); a higher one is not loaded.
SCHEMA = 1
FOLDER = Path(__file__).resolve().parent

MAX_BYTES = 64 * 1024
MAX_DEPTH = 6
MAX_DEFINITIONS = 500
MAX_TEXT = 255
MAX_NOTES = 4000
MAX_DEVICE_TYPES = 20
MAX_OBJECT_ID_PREFIXES = 50
MAX_WORDS = 20
MIN_WORD, MAX_WORD = 2, 64
MAX_ANSWERS = 2
MAX_IDENTITY_SOURCES = 20
MAX_JOINED = 3
MAX_HEALTH_ITEMS = 30
MAX_DECLARED_TABLES = 6
MAX_STATES = 64
MAX_KIND_RULES = 20
MAX_READINGS = 40
MAX_READING_TABLES = 5
MAX_CHAIN_SOURCES = 8

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_DEVICE_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TABLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_WHOLE_NUMBER_RE = re.compile(r"^-?\d{1,10}$")
_ENTRY_PREFIX_RE = re.compile(r"^OID mapping \d+:? ?")

_TOP_KEYS = (
    "schema",
    "key",
    "revision",
    "title",
    "vendor",
    "device_type",
    "also_device_types",
    "os",
    "category",
    "match",
    "identity",
    "cpu",
    "memory",
    "uptime",
    "health",
    "readings",
    "notes",
)
_MATCH_KEYS = ("sys_object_id", "sys_descr_any", "sys_descr_all", "sys_descr_none", "answers")
IDENTITY_FIELDS = ("name", "model", "serial", "version")
_IDENTITY_SOURCE_KEYS = ("oid", "join", "after", "until", "word", "strip", "prefer")
_USE_KEYS = ("use", "kinds")
_TABLE_KEYS = ("table", "kinds", "state_oid", "states", "name_oid", "kind_by_name", "severities")
_READING_KEYS = ("oid", "metric_name", "label", "type", "table", "label_oid", "aggregate", "transform", "enum")
# The kinds of item a declared table may hold.
DECLARED_KINDS = (env.KIND_POWER, env.KIND_FAN, env.KIND_TEMPERATURE)
_ABSENT = "absent"
_STATE_CLASSES = (sh.OK, sh.TRANSITIONAL, sh.ADMIN_DOWN, sh.DOWN, _ABSENT)
_SEVERITIES = ("warning", "critical")
# The prefix of a declared table's source key: it never meets a built-in key.
DECLARED_PREFIX = "def_"


# ── Problems ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Problem:
    """One thing wrong with a definition: what, where in the document
    (``health[1].states.3``) and on which line of its text (None when the
    text is not at hand: a remote poller's work)."""

    message: str
    path: str = ""
    line: int | None = None

    def __str__(self) -> str:
        where = f"{self.path}: " if self.path else ""
        return f"line {self.line}: {where}{self.message}" if self.line else f"{where}{self.message}"


class DefinitionError(ValueError):
    """A definition that is refused: every problem found, in document
    order. ``newer_schema``: it was written for a newer Plexus."""

    def __init__(self, problems: list[Problem], *, newer_schema: bool = False) -> None:
        self.problems = tuple(problems)
        self.newer_schema = newer_schema
        super().__init__("; ".join(str(p) for p in problems) or "the definition is not valid")

    @property
    def line(self) -> int | None:
        """The line of the first problem."""
        return self.problems[0].line if self.problems else None


class _Fault(Exception):
    def __init__(self, problem: Problem) -> None:
        self.problem = problem
        super().__init__(str(problem))


class _Index(int):
    """A position in a list, as a path part (a mapping key may be a number
    too: ``states.3``)."""


_Path = tuple[Any, ...]


def _path_text(path: _Path) -> str:
    out = ""
    for part in path:
        if isinstance(part, _Index):
            out += f"[{int(part)}]"
        else:
            out += f".{part}" if out else str(part)
    return out


class _Doc:
    """Where each value of a loaded document was written."""

    def __init__(self, lines: dict[_Path, int] | None = None) -> None:
        self.lines = lines or {}

    def line(self, path: _Path) -> int | None:
        while path and path not in self.lines:
            path = path[:-1]
        return self.lines.get(path)

    def fault(self, path: _Path, message: str) -> _Fault:
        return _Fault(Problem(message, _path_text(path), self.line(path)))


# ── YAML text to plain values, with lines ────────────────────────────────────


def _build(loader: yaml.SafeLoader, node: Any, path: _Path, doc: _Doc, depth: int) -> Any:
    if isinstance(node, yaml.MappingNode | yaml.SequenceNode) and depth > MAX_DEPTH:
        raise _Fault(
            Problem(f"nested more than {MAX_DEPTH} levels deep", _path_text(path), int(node.start_mark.line) + 1)
        )
    if isinstance(node, yaml.MappingNode):
        out: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            line = int(key_node.start_mark.line) + 1
            key = loader.construct_object(key_node, deep=True) if isinstance(key_node, yaml.ScalarNode) else None
            if isinstance(key, bool) or not isinstance(key, str | int):
                raise _Fault(Problem("a key must be a plain word or a whole number", _path_text(path), line))
            child = (*path, key)
            if key in out:
                raise _Fault(Problem("this key is written twice", _path_text(child), line))
            doc.lines[child] = line
            out[key] = _build(loader, value_node, child, doc, depth + 1)
        return out
    if isinstance(node, yaml.SequenceNode):
        items: list[Any] = []
        for position, item in enumerate(node.value):
            child = (*path, _Index(position))
            doc.lines[child] = int(item.start_mark.line) + 1
            items.append(_build(loader, item, child, doc, depth + 1))
        return items
    return loader.construct_object(node, deep=True)


def _load(text: str) -> tuple[Any, _Doc]:
    """The document of ``text`` as plain values, and the line of each."""
    doc = _Doc()
    loader: yaml.SafeLoader | None = None
    try:
        node, loader = yaml_safe.compose_no_alias(text)
        if node is None:
            raise _Fault(Problem("the definition is empty", "", 1))
        doc.lines[()] = int(node.start_mark.line) + 1
        return _build(loader, node, (), doc, 1), doc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
        reason = str(getattr(exc, "problem", None) or "not valid YAML")
        raise _Fault(Problem(f"YAML: {reason}", "", int(mark.line) + 1 if mark is not None else None)) from None
    finally:
        if loader is not None:
            loader.dispose()


# ── Field checks ─────────────────────────────────────────────────────────────


def _mapping(doc: _Doc, value: Any, path: _Path, allowed: tuple[str, ...], required: tuple[str, ...] = ()) -> dict:
    if not isinstance(value, dict):
        raise doc.fault(path, "must be a set of key: value lines")
    for key in value:
        if key not in allowed:
            raise doc.fault((*path, key), f"unknown key (the keys here are {', '.join(allowed)})")
    for key in required:
        if key not in value:
            raise doc.fault(path, f"{key} is required")
    return value


def _list(doc: _Doc, value: Any, path: _Path, most: int, what: str) -> list:
    if not isinstance(value, list):
        raise doc.fault(path, f"must be a list of {what}")
    if len(value) > most:
        raise doc.fault(path, f"holds at most {most} {what}")
    return value


def _text(doc: _Doc, value: Any, path: _Path, *, most: int = MAX_TEXT, least: int = 1) -> str:
    if not isinstance(value, str):
        raise doc.fault(path, "must be text (put a number or a word such as yes, no, on, off in quotes)")
    text = value.strip()
    if not least <= len(text) <= most:
        raise doc.fault(
            path, f"must be {least} to {most} characters" if least else f"must be at most {most} characters"
        )
    return text


def _whole(doc: _Doc, value: Any, path: _Path, least: int, most: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
        raise doc.fault(path, f"must be a whole number from {least} to {most}")
    return value


def _flag(doc: _Doc, value: Any, path: _Path) -> bool:
    if not isinstance(value, bool):
        raise doc.fault(path, "must be true or false")
    return value


def _oid(doc: _Doc, value: Any, path: _Path, *, may_be_empty: bool = False) -> str:
    """A dotted numeric OID without its leading dot (the form custom OID
    profiles take); ``""`` where the field may say "do not read"."""
    if not isinstance(value, str):
        raise doc.fault(path, 'must be a dotted numeric OID in quotes, such as "1.3.6.1.2.1.1.3.0"')
    oid = value.strip().removeprefix(".")
    if not oid and may_be_empty:
        return ""
    if len(oid) > custom_oids.MAX_OID_LENGTH or not custom_oids.OID_RE.match(oid):
        raise doc.fault(path, "must be a dotted numeric OID such as 1.3.6.1.2.1.1.3.0 (a MIB name is not accepted)")
    return oid


def _words(doc: _Doc, value: Any, path: _Path) -> tuple[str, ...]:
    words: list[str] = []
    for position, item in enumerate(_list(doc, value, path, MAX_WORDS, "words")):
        words.append(_text(doc, item, (*path, _Index(position)), most=MAX_WORD, least=MIN_WORD).lower())
    return tuple(words)


def _number_key(doc: _Doc, key: Any, path: _Path) -> int:
    """A state value written as a mapping key: a whole number (text of one
    in a remote poller's work, where JSON has no number keys)."""
    if isinstance(key, bool) or not isinstance(key, int | str) or not _WHOLE_NUMBER_RE.match(str(key)):
        raise doc.fault(path, "a state value must be a whole number")
    return int(key)


# ── The parts of a definition ────────────────────────────────────────────────


@dataclass(frozen=True)
class Match:
    """How a device of the kind is recognised at discovery."""

    sys_object_id: tuple[str, ...] = ()
    sys_descr_any: tuple[str, ...] = ()
    sys_descr_all: tuple[str, ...] = ()
    sys_descr_none: tuple[str, ...] = ()
    answers: tuple[str, ...] = ()


@dataclass(frozen=True)
class IdentitySource:
    """One place a name, model, serial or version is read, and how its
    text is cut."""

    oid: str
    after: str = ""
    until: str = ""
    word: int = 0
    strip: str = ""
    prefer: bool = False
    # More scalar instances whose text follows ``oid``'s, a dot between
    # each: a version its MIB gives as separate numbers.
    join: tuple[str, ...] = ()

    @property
    def oids(self) -> tuple[str, ...]:
        """Every object the source asks for."""
        return (self.oid, *self.join)

    def read_from(self, field: str, values: Mapping[str, Any]) -> str:
        """The identity from a device's answers by OID. A joined source
        needs every part: one missing gives "", never part of a value."""
        if not self.join:
            return self.read(field, values.get(self.oid))
        parts = [sh.text(values.get(oid)).strip() for oid in self.oids]
        return self.read(field, ".".join(parts)) if all(parts) else ""

    def read(self, field: str, raw: Any) -> str:
        """Decode the same bounded, usable identity in preview and discovery."""
        text = sh.text(raw)
        if self.after:
            text = text.partition(self.after)[2]
        if self.until:
            text, found, _ = text.partition(self.until)
            if not found:
                return ""
        if self.word:
            words = text.split()
            text = words[self.word - 1] if self.word <= len(words) else ""
        text = text.strip(self.strip or None).strip()
        if not text or len(text) > MAX_TEXT:
            return ""
        if field == "serial":
            return snmp.real_serial(text)
        return configured_device_name(text) if field == "name" else text


@dataclass(frozen=True)
class _NameOf:
    """A declared table row's name: the text of its ``name_oid``."""

    oid: str

    def __call__(self, values: dict[str, Any]) -> str:
        return sh.text(values.get(self.oid))[:MAX_TEXT]


@dataclass(frozen=True)
class _KindByName:
    """A declared table row's kind from its name: the kind of the first
    rule one of whose words is in the name; None: not an item."""

    oid: str
    rules: tuple[tuple[tuple[str, ...], str], ...]

    def __call__(self, values: dict[str, Any]) -> str | None:
        name = sh.text(values.get(self.oid)).lower()
        for words, kind in self.rules:
            if any(word in name for word in words):
                return kind
        return None


@dataclass(frozen=True)
class Definition:
    """One validated definition."""

    key: str
    revision: int
    title: str
    vendor: str
    device_type: str
    also_device_types: tuple[str, ...] = ()
    os: str = ""
    category: str = ""
    match: Match = field(default_factory=Match)
    identity: Mapping[str, tuple[IdentitySource, ...]] = field(default_factory=dict)
    # cpu_oid, cpu_walk, mem_used_oid, mem_free_oid, mem_total_oid, uptime_oid.
    oids: Mapping[str, Any] = field(default_factory=dict)
    # The ``health`` list as plain values (what a remote poller's work
    # carries), and the chains it compiles to; None: the definition has no
    # ``health`` section and the device type keeps its built-in plan.
    health: tuple[Mapping[str, Any], ...] | None = None
    plan: tuple[health_checks.Chain, ...] | None = None
    readings: tuple[custom_oids.OidEntry, ...] = ()
    notes: str = ""
    schema: int = SCHEMA
    custom: bool = False
    body: str = field(default="", repr=False, compare=False)

    @property
    def device_types(self) -> tuple[str, ...]:
        return (self.device_type, *self.also_device_types)

    def oid_map(self, device_type: str | None = None) -> dict[str, Any]:
        """The OID map entry of one of the definition's device types, in
        the shape of a ``VENDOR_OID_DEFAULTS`` entry."""
        return {"vendor": self.vendor, "device_type": device_type or self.device_type, **self.oids}

    def health_work(self) -> dict[str, Any] | None:
        """The plan as a remote poller's work carries it
        (``compile_remote_plan`` reads it); None without a ``health``
        section."""
        if self.health is None:
            return None
        return {"key": self.key, "vendor": self.vendor, "health": [dict(item) for item in self.health]}


def _device_type(doc: _Doc, value: Any, path: _Path) -> str:
    text = _text(doc, value, path, most=64)
    if not _DEVICE_TYPE_RE.match(text):
        raise doc.fault(path, "must be lower-case letters, digits and underscores, starting with a letter")
    return text


def _match(doc: _Doc, raw: Any, path: _Path) -> Match:
    data = _mapping(doc, raw, path, _MATCH_KEYS)

    def oids(key: str, most: int) -> tuple[str, ...]:
        here = (*path, key)
        items = _list(doc, data.get(key) or [], here, most, "OIDs")
        return tuple(_oid(doc, item, (*here, _Index(n))) for n, item in enumerate(items))

    def words(key: str) -> tuple[str, ...]:
        return _words(doc, data.get(key) or [], (*path, key))

    match = Match(
        sys_object_id=oids("sys_object_id", MAX_OBJECT_ID_PREFIXES),
        sys_descr_any=words("sys_descr_any"),
        sys_descr_all=words("sys_descr_all"),
        sys_descr_none=words("sys_descr_none"),
        answers=oids("answers", MAX_ANSWERS),
    )
    if not (match.sys_object_id or match.sys_descr_any or match.sys_descr_all or match.answers):
        raise doc.fault(path, "needs at least one of sys_object_id, sys_descr_any, sys_descr_all or answers")
    return match


def _identity(doc: _Doc, raw: Any, path: _Path) -> dict[str, tuple[IdentitySource, ...]]:
    data = _mapping(doc, raw, path, IDENTITY_FIELDS)
    out: dict[str, tuple[IdentitySource, ...]] = {}
    total = 0
    for name in IDENTITY_FIELDS:
        if name not in data:
            continue
        here = (*path, name)
        sources: list[IdentitySource] = []
        for position, item in enumerate(_list(doc, data[name], here, MAX_IDENTITY_SOURCES, "sources")):
            at = (*here, _Index(position))
            source = _mapping(doc, item, at, _IDENTITY_SOURCE_KEYS, ("oid",))
            joined = _list(doc, source.get("join") or [], (*at, "join"), MAX_JOINED, "OIDs")
            total += len(joined)
            sources.append(
                IdentitySource(
                    oid=_oid(doc, source["oid"], (*at, "oid")),
                    join=tuple(_oid(doc, one, (*at, "join", _Index(n))) for n, one in enumerate(joined)),
                    after=_text(doc, source["after"], (*at, "after")) if "after" in source else "",
                    until=_text(doc, source["until"], (*at, "until")) if "until" in source else "",
                    word=_whole(doc, source["word"], (*at, "word"), 1, 50) if "word" in source else 0,
                    strip=_text(doc, source["strip"], (*at, "strip"), most=32) if "strip" in source else "",
                    prefer=_flag(doc, source["prefer"], (*at, "prefer")) if "prefer" in source else False,
                )
            )
        total += len(sources)
        if total > MAX_IDENTITY_SOURCES:
            raise doc.fault(here, f"a definition holds at most {MAX_IDENTITY_SOURCES} identity objects in all")
        out[name] = tuple(sources)
    return out


def _oid_map(doc: _Doc, data: dict) -> dict[str, Any]:
    """The six OID map keys: each section as written, else the fallback
    entry's value (HOST-RESOURCES-MIB)."""
    fallback = metrics_engine.VENDOR_OID_DEFAULTS["_fallback"]
    out = {
        key: fallback[key]
        for key in ("cpu_oid", "cpu_walk", "mem_used_oid", "mem_free_oid", "mem_total_oid", "uptime_oid")
    }
    if "cpu" in data:
        cpu = _mapping(doc, data["cpu"], ("cpu",), ("oid", "walk"), ("oid",))
        out["cpu_oid"] = _oid(doc, cpu["oid"], ("cpu", "oid"), may_be_empty=True)
        out["cpu_walk"] = int(_flag(doc, cpu["walk"], ("cpu", "walk"))) if "walk" in cpu else 0
    if "memory" in data:
        memory = _mapping(doc, data["memory"], ("memory",), ("used", "free", "total"))
        for name in ("used", "free", "total"):
            out[f"mem_{name}_oid"] = _oid(doc, memory.get(name, ""), ("memory", name), may_be_empty=True)
    if "uptime" in data:
        uptime = _mapping(doc, data["uptime"], ("uptime",), ("oid",), ("oid",))
        out["uptime_oid"] = _oid(doc, uptime["oid"], ("uptime", "oid"), may_be_empty=True)
    return out


def _kinds(doc: _Doc, value: Any, path: _Path, allowed: tuple[str, ...]) -> tuple[str, ...]:
    kinds: list[str] = []
    for position, kind in enumerate(_list(doc, value, path, len(allowed), "kinds")):
        if kind not in allowed or kind in kinds:
            raise doc.fault((*path, _Index(position)), f"must be one of {', '.join(allowed)}, each once")
        kinds.append(kind)
    if not kinds:
        raise doc.fault(path, f"needs at least one of {', '.join(allowed)}")
    return tuple(kinds)


def _use(doc: _Doc, item: dict, path: _Path) -> tuple[dict[str, Any], tuple[health_checks.Chain, ...]]:
    """A ``use`` item: one reader, a chain of readers tried in order, or a
    named group of chains."""
    _mapping(doc, item, path, _USE_KEYS)
    here = (*path, "use")
    raw = item["use"]
    kinds = _kinds(doc, item["kinds"], (*path, "kinds"), tuple(sorted(health_checks.KINDS))) if "kinds" in item else ()
    names = [raw] if isinstance(raw, str) else _list(doc, raw, here, MAX_CHAIN_SOURCES, "readers")
    if not names:
        raise doc.fault(here, "names no reader")
    group = names[0].strip() if len(names) == 1 and isinstance(names[0], str) else ""
    if group in health_checks.GROUPS:
        if kinds:
            raise doc.fault((*path, "kinds"), "a group of readers has its own kinds")
        return {"use": [group]}, health_checks.GROUPS[group]
    sources: list[sh.Source] = []
    clean: list[str] = []
    for position, name in enumerate(names):
        at = here if isinstance(raw, str) else (*here, _Index(position))
        name = _text(doc, name, at, most=64)
        source = health_checks.SOURCES.get(name)
        if source is None:
            raise doc.fault(at, f"{name} is not a reader this version of Plexus has")
        sources.append(source)
        clean.append(name)
    plain: dict[str, Any] = {"use": clean}
    if kinds:
        plain["kinds"] = list(kinds)
    return plain, (health_checks.chain_of(tuple(sources), frozenset(kinds) if kinds else None),)


def _states(doc: _Doc, raw: Any, path: _Path) -> tuple[dict[int, tuple[str, str]], frozenset[int]]:
    if not isinstance(raw, dict) or not raw:
        raise doc.fault(path, "must list each state value with its [label, class]")
    if len(raw) > MAX_STATES:
        raise doc.fault(path, f"holds at most {MAX_STATES} states")
    states: dict[int, tuple[str, str]] = {}
    absent: set[int] = set()
    for key, value in raw.items():
        at = (*path, key)
        number = _number_key(doc, key, at)
        if number in states or number in absent:
            raise doc.fault(at, "this state value is written twice")
        if not isinstance(value, list) or len(value) != 2:
            raise doc.fault(at, "must be [label, class]")
        label = _text(doc, value[0], (*at, _Index(0)), most=64)
        klass = value[1]
        if klass not in _STATE_CLASSES:
            raise doc.fault((*at, _Index(1)), f"class must be {', '.join(_STATE_CLASSES[:-1])} or {_ABSENT}")
        if klass == _ABSENT:
            absent.add(number)
        else:
            states[number] = (label, klass)
    if not states:
        raise doc.fault(path, "needs at least one state that is not absent")
    return states, frozenset(absent)


def _table(
    doc: _Doc, item: dict, path: _Path, definition_key: str, vendor: str
) -> tuple[dict[str, Any], sh.TableSource]:
    """A declared state table, compiled to a ``TableSource``."""
    _mapping(doc, item, path, _TABLE_KEYS, ("kinds", "state_oid", "states"))
    name = _text(doc, item["table"], (*path, "table"), most=32)
    if not _TABLE_RE.match(name):
        raise doc.fault((*path, "table"), "must be lower-case letters, digits and underscores, starting with a letter")
    kinds = _kinds(doc, item["kinds"], (*path, "kinds"), DECLARED_KINDS)
    state_oid = _oid(doc, item["state_oid"], (*path, "state_oid"))
    states, absent = _states(doc, item["states"], (*path, "states"))
    plain: dict[str, Any] = {
        "table": name,
        "kinds": list(kinds),
        "state_oid": state_oid,
        "states": {
            **{str(value): [label, klass] for value, (label, klass) in states.items()},
            **{str(value): [_ABSENT, _ABSENT] for value in sorted(absent)},
        },
    }
    name_oid = _oid(doc, item["name_oid"], (*path, "name_oid")) if "name_oid" in item else ""
    if name_oid:
        plain["name_oid"] = name_oid
    kind_of: Callable[[dict[str, Any]], str | None] | None = None
    if "kind_by_name" in item:
        here = (*path, "kind_by_name")
        if not name_oid:
            raise doc.fault(here, "needs name_oid: the rules read the row's name")
        rules: list[tuple[tuple[str, ...], str]] = []
        for position, rule in enumerate(_list(doc, item["kind_by_name"], here, MAX_KIND_RULES, "rules")):
            at = (*here, _Index(position))
            _mapping(doc, rule, at, ("any", "kind"), ("any", "kind"))
            words = _words(doc, rule["any"], (*at, "any"))
            if not words:
                raise doc.fault((*at, "any"), "needs at least one word")
            if rule["kind"] not in kinds:
                raise doc.fault((*at, "kind"), f"must be one of the table's kinds ({', '.join(kinds)})")
            rules.append((words, rule["kind"]))
        if not rules:
            raise doc.fault(here, "needs at least one rule")
        plain["kind_by_name"] = [{"any": list(words), "kind": kind} for words, kind in rules]
        kind_of = _KindByName(name_oid, tuple(rules))
    elif len(kinds) > 1:
        raise doc.fault((*path, "kinds"), "a table of several kinds needs kind_by_name to tell its rows apart")
    severities: dict[int, str] = {}
    if "severities" in item:
        here = (*path, "severities")
        if env.KIND_TEMPERATURE not in kinds:
            raise doc.fault(here, "applies to a temperature table only")
        raw = item["severities"]
        if not isinstance(raw, dict) or len(raw) > MAX_STATES:
            raise doc.fault(here, f"must list at most {MAX_STATES} state values with warning or critical")
        for key, severity in raw.items():
            number = _number_key(doc, key, (*here, key))
            if number not in states:
                raise doc.fault((*here, key), "is not one of the table's states")
            if severity not in _SEVERITIES:
                raise doc.fault((*here, key), "must be warning or critical")
            severities[number] = severity
        if severities:
            plain["severities"] = {str(value): severity for value, severity in severities.items()}
    source = sh.TableSource(
        key=f"{DECLARED_PREFIX}{definition_key}_{name}",
        vendor=vendor,
        state_oid=state_oid,
        states=states,
        kinds=frozenset(kinds),
        absent=absent,
        # With rules, the name tells the kind: read for the rows not OK only
        # (an OK row raises nothing and clears either way), as the vendor
        # tables read by name do.
        filter_oids=(name_oid,) if kind_of is not None else (),
        filter_ok_rows=False,
        kind_of=kind_of,
        detail_oids=(name_oid,) if name_oid and kind_of is None else (),
        severities=severities,
        name=_NameOf(name_oid),
    )
    return plain, source


def _health(
    doc: _Doc, raw: Any, path: _Path, definition_key: str, vendor: str
) -> tuple[tuple[Mapping[str, Any], ...], tuple[health_checks.Chain, ...]]:
    """The ``health`` list as plain values and as the chains of a plan."""
    plain: list[Mapping[str, Any]] = []
    chains: list[health_checks.Chain] = []
    declared: list[tuple[_Path, sh.TableSource]] = []
    names: set[str] = set()
    for position, item in enumerate(_list(doc, raw, path, MAX_HEALTH_ITEMS, "items")):
        at = (*path, _Index(position))
        if not isinstance(item, dict) or ("use" in item) == ("table" in item):
            raise doc.fault(at, "must have either use (a reader that exists) or table (a state table declared here)")
        if "use" in item:
            values, used = _use(doc, item, at)
            chains.extend(used)
        else:
            values, source = _table(doc, item, at, definition_key, vendor)
            if values["table"] in names:
                raise doc.fault((*at, "table"), "this table name is used twice")
            names.add(values["table"])
            if len(names) > MAX_DECLARED_TABLES:
                raise doc.fault(at, f"a definition declares at most {MAX_DECLARED_TABLES} tables")
            declared.append((at, source))
            chains.append(health_checks.chain_of((source,)))
        plain.append(values)
    # A check's alerts are keyed by the row index alone, so two tables of
    # one kind on a device would close each other's alerts: a declared
    # table must be the only source of each of its kinds.
    for at, source in declared:
        for chain in chains:
            if any(other is source for other in chain.sources):
                continue
            shared = sorted(source.kinds & chain.kinds)
            if shared:
                raise doc.fault(
                    (*at, "kinds"),
                    f"{shared[0]} is already read by {chain.sources[0].key}: a declared table must be the only "
                    "source of each of its kinds",
                )
    return tuple(plain), tuple(chains)


def _readings(doc: _Doc, raw: Any, path: _Path) -> tuple[custom_oids.OidEntry, ...]:
    """Special readings: custom OID entries, checked by ``custom_oids``."""
    entries: list[custom_oids.OidEntry] = []
    seen: set[str] = set()
    tables = 0
    for position, item in enumerate(_list(doc, raw, path, MAX_READINGS, "readings")):
        at = (*path, _Index(position))
        _mapping(doc, item, at, _READING_KEYS, ("oid", "metric_name"))
        try:
            entry = custom_oids.parse_entries([item])[0]
        except ValueError as exc:
            # ``custom_oids`` names the field first ("type must be ..."):
            # point at its line when the reading has it.
            reason = _ENTRY_PREFIX_RE.sub("", str(exc))
            named = reason.split(" ", 1)[0].rstrip(":")
            raise doc.fault((*at, named) if named in item else at, reason) from None
        if entry.metric_name in seen:
            raise doc.fault((*at, "metric_name"), f"{entry.metric_name} is used twice")
        seen.add(entry.metric_name)
        tables += entry.table
        if tables > MAX_READING_TABLES:
            raise doc.fault(at, f"a definition holds at most {MAX_READING_TABLES} table readings")
        entries.append(entry)
    return tuple(entries)


# Upgrades of an older format, in memory: ``{schema: its values in the form
# of schema + 1}``. None yet: schema 1 is the first.
_UPGRADES: dict[int, Callable[[dict], dict]] = {}


def parse_definition(text: str | bytes, *, expected_key: str | None = None) -> Definition:
    """The definition written in ``text``; ``DefinitionError`` with every
    problem found, each with its line, when it is refused.
    ``expected_key``: the key it must have (a built-in file's name)."""
    try:
        raw = text if isinstance(text, bytes) else text.encode("utf-8")
    except UnicodeEncodeError:
        raise DefinitionError([Problem("the text is not UTF-8")]) from None
    if len(raw) > MAX_BYTES:
        raise DefinitionError([Problem(f"a definition is at most {MAX_BYTES // 1024} KB")])
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise DefinitionError([Problem("the text is not UTF-8")]) from None
    try:
        data, doc = _load(decoded)
        _mapping(doc, data, (), _TOP_KEYS)
        if "schema" not in data:
            raise doc.fault((), "schema is required")
        schema = _whole(doc, data["schema"], ("schema",), 1, 1_000_000)
    except _Fault as fault:
        raise DefinitionError([fault.problem]) from None
    except (ValueError, OverflowError, RecursionError, TypeError, IndexError):
        # SafeLoader can also raise for e.g. an impossible timestamp.
        raise DefinitionError([Problem("not a valid YAML document")]) from None
    if schema > SCHEMA:
        problem = doc.fault(("schema",), f"needs a newer Plexus: schema {schema}, this version reads up to {SCHEMA}")
        raise DefinitionError([problem.problem], newer_schema=True)
    for step in range(schema, SCHEMA):
        data = _UPGRADES[step](data)

    problems: list[Problem] = []

    def part(read: Callable[[], Any], default: Any = None) -> Any:
        try:
            return read()
        except _Fault as fault:
            problems.append(fault.problem)
            return default

    def required(name: str, read: Callable[[Any, _Path], Any], default: Any) -> Any:
        if name not in data:
            problems.append(doc.fault((), f"{name} is required").problem)
            return default
        return part(lambda: read(data[name], (name,)), default)

    def key_of(value: Any, path: _Path) -> str:
        key = _text(doc, value, path, most=48)
        if not _KEY_RE.match(key):
            raise doc.fault(path, "must be 2 to 48 lower-case letters, digits and underscores, starting with a letter")
        if expected_key is not None and key != expected_key:
            raise doc.fault(path, f"must equal the file name ({expected_key})")
        return key

    def also(value: Any, path: _Path) -> tuple[str, ...]:
        types: list[str] = []
        for position, item in enumerate(_list(doc, value, path, MAX_DEVICE_TYPES, "device types")):
            one = _device_type(doc, item, (*path, _Index(position)))
            if one in types or one == data.get("device_type"):
                raise doc.fault((*path, _Index(position)), f"{one} is listed twice")
            types.append(one)
        return tuple(types)

    def category(value: Any, path: _Path) -> str:
        if value not in DEVICE_CATEGORIES:
            raise doc.fault(path, f"must be one of {', '.join(DEVICE_CATEGORIES)}")
        return str(value)

    key = required("key", key_of, expected_key or "unnamed")
    revision = required("revision", lambda v, p: _whole(doc, v, p, 1, 1_000_000), 1)
    title = required("title", lambda v, p: _text(doc, v, p), "")
    vendor = required("vendor", lambda v, p: _text(doc, v, p), "")
    device_type = required("device_type", lambda v, p: _device_type(doc, v, p), "")
    match = required("match", lambda v, p: _match(doc, v, p), Match())
    also_types = (
        part(lambda: also(data["also_device_types"], ("also_device_types",)), ()) if "also_device_types" in data else ()
    )
    os_name = part(lambda: _text(doc, data["os"], ("os",), most=64), "") if "os" in data else ""
    device_category = part(lambda: category(data["category"], ("category",)), "") if "category" in data else ""
    identity = part(lambda: _identity(doc, data["identity"], ("identity",)), {}) if "identity" in data else {}
    oids = part(lambda: _oid_map(doc, data), {})
    health: tuple[Mapping[str, Any], ...] | None = None
    plan: tuple[health_checks.Chain, ...] | None = None
    if "health" in data:
        health, plan = part(lambda: _health(doc, data["health"], ("health",), key, vendor), (None, None))
    readings = part(lambda: _readings(doc, data["readings"], ("readings",)), ()) if "readings" in data else ()
    notes = part(lambda: _text(doc, data["notes"], ("notes",), most=MAX_NOTES, least=0), "") if "notes" in data else ""
    if problems:
        raise DefinitionError(sorted(problems, key=lambda p: p.line or 0))
    return Definition(
        key=key,
        revision=revision,
        title=title,
        vendor=vendor,
        device_type=device_type,
        also_device_types=also_types,
        os=os_name,
        category=device_category,
        match=match,
        identity=identity,
        oids=oids,
        health=health,
        plan=plan,
        readings=readings,
        notes=notes,
        schema=schema,
        body=decoded,
    )


def compile_remote_plan(raw: Any) -> tuple[health_checks.Chain, ...]:
    """The plan a remote poller's work gives a device type
    (``Definition.health_work``), checked as a file's ``health`` section
    is; ``DefinitionError`` when it is refused (a reader this version does
    not have, a limit, a wrong value)."""
    doc = _Doc()
    try:
        data = _mapping(doc, raw, (), ("key", "vendor", "health"), ("key", "vendor", "health"))
        if len(json.dumps(data, default=str)) > MAX_BYTES:
            raise doc.fault((), f"a plan is at most {MAX_BYTES // 1024} KB")
        key = _text(doc, data["key"], ("key",), most=48)
        if not _KEY_RE.match(key):
            raise doc.fault(("key",), "is not a definition key")
        vendor = _text(doc, data["vendor"], ("vendor",))
        return _health(doc, data["health"], ("health",), key, vendor)[1]
    except _Fault as fault:
        raise DefinitionError([fault.problem]) from None


# ── The loaded set ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LoadProblem:
    """A definition that was not loaded, and why."""

    name: str
    problems: tuple[Problem, ...]
    newer_schema: bool = False

    def __str__(self) -> str:
        return f"{self.name}: " + "; ".join(str(p) for p in self.problems)


@dataclass(frozen=True)
class Loaded:
    """Every definition in use, and the ones refused."""

    definitions: tuple[Definition, ...] = ()
    problems: tuple[LoadProblem, ...] = ()
    by_type: Mapping[str, Definition] = field(default_factory=dict)


def build(definitions: list[Definition], problems: list[LoadProblem] | None = None) -> Loaded:
    """The set of ``definitions``, one per device type: a definition that
    serves a type an earlier one already serves is refused whole."""
    refused = list(problems or [])
    kept: list[Definition] = []
    by_type: dict[str, Definition] = {}
    keys: set[str] = set()
    for definition in definitions:
        taken = next((t for t in definition.device_types if t in by_type), None)
        if definition.key in keys:
            refused.append(LoadProblem(definition.key, (Problem("this key is already loaded", "key"),)))
        elif taken is not None:
            message = f"{taken} is already served by {by_type[taken].title}"
            refused.append(LoadProblem(definition.key, (Problem(message, "device_type"),)))
        else:
            keys.add(definition.key)
            kept.append(definition)
            by_type.update(dict.fromkeys(definition.device_types, definition))
    return Loaded(tuple(kept), tuple(refused), by_type)


def load_folder(folder: Path = FOLDER) -> Loaded:
    """The built-in definitions of ``folder`` (``<key>.yaml``). Never
    raises: a file that is unreadable or refused is logged with its first
    problem and left out, and a folder that cannot be listed logs one error
    and gives no definition."""
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix == ".yaml" and p.is_file())
    except OSError as exc:
        LOGGER.error("device definitions: folder %s not read: %s", folder, redact_value(str(exc)))
        return Loaded()
    definitions: list[Definition] = []
    problems: list[LoadProblem] = []
    for path in files:
        if len(definitions) + len(problems) >= MAX_DEFINITIONS:
            problems.append(LoadProblem(path.name, (Problem(f"more than {MAX_DEFINITIONS} definitions"),)))
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                raise DefinitionError([Problem(f"a definition is at most {MAX_BYTES // 1024} KB")])
            definitions.append(parse_definition(path.read_bytes(), expected_key=path.stem))
        except DefinitionError as exc:
            problems.append(LoadProblem(path.name, exc.problems, exc.newer_schema))
        except Exception as exc:  # a file must never stop the others, or the start
            problems.append(LoadProblem(path.name, (Problem(f"not read: {type(exc).__name__}"),)))
    loaded = build(definitions, problems)
    for problem in loaded.problems:
        LOGGER.warning("device definitions: %s not loaded: %s", problem.name, redact_value(str(problem)))
    return loaded


_LOADED: Loaded | None = None
_CENTRAL: Loaded | None = None


@cache
def builtins() -> Loaded:
    """Shipped files only, independent of any database or manual install."""
    return load_folder()


def set_central(value: Loaded | None) -> None:
    global _CENTRAL
    _CENTRAL = value
    metrics_engine.clear_oid_cache()


async def refresh_if_due() -> None:
    """Only the central app has a database. A remote agent uses its work."""
    if _CENTRAL is not None and _LOADED is None:
        from . import catalogue

        await catalogue.refresh()


def loaded() -> Loaded:
    """The definitions in use, read from the built-in folder at the first
    call of the process and kept in memory."""
    return _LOADED or _CENTRAL or builtins()


def install(new: Loaded | None) -> None:
    """Put a set of definitions in use (None: read the built-in folder
    again at the next call), and drop the OID maps resolved under the old
    set."""
    global _LOADED
    _LOADED = new
    metrics_engine.clear_oid_cache()


def definition_for(device_type: str | None) -> Definition | None:
    """The definition that serves ``device_type`` (the exact type, lower
    case); None when there is none. Never raises: a poll goes on without a
    definition."""
    key = str(device_type or "").strip().lower()
    if not key:
        return None
    try:
        return loaded().by_type.get(key)
    except Exception as exc:
        LOGGER.error("device definitions: not loaded: %s", redact_value(str(exc)))
        return None
