"""Uploaded MIB modules: their objects by name, so a custom OID is picked by
name (``IF-MIB::ifHCInOctets``) and a walk names what it read.

``parse_mib`` reads the text of one SMIv1 / SMIv2 module (no compiler, no
network): the module name, every object assignment (``OBJECT-TYPE``,
``OBJECT IDENTIFIER``, ``MODULE-IDENTITY``, ``OBJECT-IDENTITY``,
``NOTIFICATION-TYPE`` and the group and compliance macros) and its parent
and arc, the ``SYNTAX`` of an object type with its named numbers
(``INTEGER { up(1), down(2) }``, also through a textual convention of the
same module or a common one), and whether it is a table, a row, a column
or a scalar. A parent another module defines is looked up in the standard
roots (``BASE_OIDS``) and in the MIBs uploaded before: an object whose
parent is in neither is left out and named in ``unresolved`` (upload the
module that defines it first, then this one again).

The objects of every uploaded module are cached (``objects``) and the cache
is cleared on an upload or a delete.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import routes.database as db

from netcontrol.payload_cache import PayloadCache

MAX_MIB_BYTES = 2 * 1024 * 1024
MAX_OBJECTS = 20_000

# The standard roots (RFC 1155, RFC 2578) and MIB-2 groups most vendor and
# standard modules hang from, so one module uploads on its own.
BASE_OIDS: dict[str, str] = {
    "ccitt": "0",
    "iso": "1",
    "joint-iso-ccitt": "2",
    "org": "1.3",
    "dod": "1.3.6",
    "internet": "1.3.6.1",
    "directory": "1.3.6.1.1",
    "mgmt": "1.3.6.1.2",
    "mib-2": "1.3.6.1.2.1",
    "system": "1.3.6.1.2.1.1",
    "interfaces": "1.3.6.1.2.1.2",
    "at": "1.3.6.1.2.1.3",
    "ip": "1.3.6.1.2.1.4",
    "icmp": "1.3.6.1.2.1.5",
    "tcp": "1.3.6.1.2.1.6",
    "udp": "1.3.6.1.2.1.7",
    "transmission": "1.3.6.1.2.1.10",
    "snmp": "1.3.6.1.2.1.11",
    "experimental": "1.3.6.1.3",
    "private": "1.3.6.1.4",
    "enterprises": "1.3.6.1.4.1",
    "security": "1.3.6.1.5",
    "snmpV2": "1.3.6.1.6",
    "snmpDomains": "1.3.6.1.6.1",
    "snmpProxys": "1.3.6.1.6.2",
    "snmpModules": "1.3.6.1.6.3",
    "zeroDotZero": "0.0",
}
# Named numbers of common textual conventions (SNMPv2-TC).
BASE_ENUMS: dict[str, dict[str, str]] = {
    "TruthValue": {"1": "true", "2": "false"},
    "RowStatus": {
        "1": "active",
        "2": "notInService",
        "3": "notReady",
        "4": "createAndGo",
        "5": "createAndWait",
        "6": "destroy",
    },
    "StorageType": {"1": "other", "2": "volatile", "3": "nonVolatile", "4": "permanent", "5": "readOnly"},
}

KINDS = ("scalar", "table", "row", "column", "node", "notification")

_TOKENS = re.compile(r'"[^"]*"|--.*?(?:--|$)', re.MULTILINE | re.DOTALL)
_IMPORTS = re.compile(r"\bIMPORTS\b")
_MODULE = re.compile(r"^\s*([A-Za-z][\w-]*)\s+(?:PIB-)?DEFINITIONS\s*(?:[A-Z ]*)::=\s*BEGIN", re.MULTILINE)
_MACROS = (
    "OBJECT-TYPE",
    "OBJECT IDENTIFIER",
    "MODULE-IDENTITY",
    "OBJECT-IDENTITY",
    "NOTIFICATION-TYPE",
    "TRAP-TYPE",
    "OBJECT-GROUP",
    "NOTIFICATION-GROUP",
    "MODULE-COMPLIANCE",
    "AGENT-CAPABILITIES",
)
# The head of an assignment (``ifInOctets OBJECT-TYPE``) and its value
# (``::= { ifEntry 10 }``), which must come before the next head: a member
# of a SEQUENCE (``ifSpecific OBJECT IDENTIFIER,``) has none of its own.
_HEAD = re.compile(r"(?<![\w-])([a-z][\w-]*)\s+(" + "|".join(m.replace(" ", r"\s+") for m in _MACROS) + r")\b")
_VALUE = re.compile(r"::=\s*\{([^}]*)\}")
# A type assignment (``FanState ::= TEXTUAL-CONVENTION`` or ``Foo ::=
# INTEGER {...}``) and the named numbers of its own SYNTAX clause: the first
# SYNTAX before the next assignment, read where it stands (``_type_enums``).
_TYPE_HEAD = re.compile(r"(?<![\w-])([A-Z][\w-]*)\s*::=\s*(TEXTUAL-CONVENTION\b)?")
_INTEGER_ENUM = re.compile(r"(?:INTEGER|Integer32)\s*\{([^}]*)\}")
_SYNTAX_WORD = re.compile(r"\bSYNTAX\s+")
_SYNTAX = re.compile(
    r"\bSYNTAX\s+(SEQUENCE\s+OF\s+[\w-]+|OBJECT\s+IDENTIFIER|OCTET\s+STRING|BITS|[\w-]+)\s*(\{[^}]*\})?", re.DOTALL
)
_NAMED_NUMBER = re.compile(r"([a-zA-Z][\w-]*)\s*\(\s*(-?\d+)\s*\)")
_ARC = re.compile(r"^(?:([a-zA-Z][\w-]*)\s*\(\s*(\d+)\s*\)|([a-zA-Z][\w-]*)|(\d+))$")
_NAME = re.compile(r"^[A-Za-z][\w-]*$")
_NUMERIC_OID = re.compile(r"^\.?[0-2](?:\.\d+)*$")


class MibError(ValueError):
    """An upload that is not a MIB module this parser reads."""


@dataclass
class MibObject:
    name: str
    oid: str
    kind: str
    syntax: str = ""
    enums: dict[str, str] = field(default_factory=dict)


@dataclass
class ParsedMib:
    module: str
    objects: list[MibObject]
    unresolved: list[str]


def _clean(text: str) -> str:
    """The text without comments and with every string emptied."""

    def repl(match: re.Match[str]) -> str:
        return '""' if match.group(0).startswith('"') else " "

    return _TOKENS.sub(repl, text)


def _enum_map(body: str) -> dict[str, str]:
    return {number: name for name, number in _NAMED_NUMBER.findall(body)}


def _arcs(value: str) -> tuple[str | None, list[str]] | None:
    """``(parent name or None, [arcs])`` of an OID value ``{ parent 1 2 }``
    / ``{ iso(1) org(3) 6 }``; None when it cannot be read."""
    parts = re.findall(r"[a-zA-Z][\w-]*\s*\(\s*\d+\s*\)|[a-zA-Z][\w-]*|\d+", value)
    if not parts:
        return None
    parent: str | None = None
    arcs: list[str] = []
    for n, part in enumerate(parts):
        match = _ARC.match(part.replace(" ", ""))
        if match is None:
            return None
        named, named_number, bare_name, number = match.groups()
        if named_number is not None:
            if n == 0 and named in BASE_OIDS:
                parent = named
                continue
            arcs.append(named_number)
        elif bare_name is not None:
            if n != 0:
                return None
            parent = bare_name
        else:
            arcs.append(number)
    return parent, arcs


def _without_imports(body: str) -> str:
    """The module body without its IMPORTS clause (up to the first ``;``
    after it). One search each: a regex ``IMPORTS.*?;`` retried at every
    ``IMPORTS`` of a file without ``;`` would read it quadratically."""
    head = _IMPORTS.search(body)
    if head is None:
        return body
    end = body.find(";", head.end())
    if end < 0:
        return body[: head.start()]
    return body[: head.start()] + " " + body[end + 1 :]


def _type_enums(body: str) -> dict[str, dict[str, str]]:
    """The named numbers of the module's integer types, each read from its
    own definition only (never from a later one): one pass over the text."""
    out: dict[str, dict[str, str]] = {}
    for head in _TYPE_HEAD.finditer(body):
        end = body.find("::=", head.end())
        if end < 0:
            end = len(body)
        start = head.end()
        if head.group(2):
            syntax = _SYNTAX_WORD.search(body, start, end)
            if syntax is None:
                continue
            start = syntax.end()
        else:
            while start < end and body[start].isspace():
                start += 1
        match = _INTEGER_ENUM.match(body, start, end)
        if match is not None:
            out[head.group(1)] = _enum_map(match.group(1))
    return out


def parse_mib(text: str, known: Mapping[str, str] | None = None) -> ParsedMib:
    """The module name and resolved objects of one MIB module's text.
    ``known``: names already resolved elsewhere (uploaded modules), looked
    up after this module's own and ``BASE_OIDS``."""
    if len(text.encode("utf-8", "replace")) > MAX_MIB_BYTES:
        raise MibError(f"A MIB file holds at most {MAX_MIB_BYTES // (1024 * 1024)} MB")
    cleaned = _clean(text)
    module_match = _MODULE.search(cleaned)
    if module_match is None:
        raise MibError("The file is not a MIB module (no '<NAME> DEFINITIONS ::= BEGIN')")
    module = module_match.group(1)
    body = _without_imports(cleaned[module_match.end() :])
    tc_enums: dict[str, dict[str, str]] = dict(BASE_ENUMS)
    tc_enums.update(_type_enums(body))

    # name -> (parent, arcs, macro, macro body)
    raw: dict[str, tuple[str | None, list[str], str, str]] = {}
    heads = list(_HEAD.finditer(body))
    for n, head in enumerate(heads):
        limit = heads[n + 1].start() if n + 1 < len(heads) else len(body)
        value_match = _VALUE.search(body, head.end(), limit)
        if value_match is None:
            continue
        name, macro = head.group(1), head.group(2)
        macro_body = body[head.end() : value_match.start()]
        parsed = _arcs(value_match.group(1))
        if parsed is None:
            continue
        raw[name] = (parsed[0], parsed[1], re.sub(r"\s+", " ", macro), macro_body)
        if len(raw) > MAX_OBJECTS:
            raise MibError(f"A MIB module holds at most {MAX_OBJECTS} objects")

    lookup = {**BASE_OIDS, **(known or {})}
    resolved: dict[str, str] = {}

    def resolve(name: str, depth: int = 0) -> str | None:
        if name in resolved:
            return resolved[name]
        if name not in raw:
            return lookup.get(name)
        if depth > 128:
            return None
        parent, arcs, _macro, _body = raw[name]
        base = resolve(parent, depth + 1) if parent is not None else ""
        if base is None:
            return None
        oid = ".".join(p for p in (base, *arcs) if p)
        resolved[name] = oid
        return oid

    rows_with_index = {
        name
        for name, (_p, _a, macro, mbody) in raw.items()
        if macro == "OBJECT-TYPE" and re.search(r"\b(INDEX|AUGMENTS)\b", mbody)
    }
    objects: list[MibObject] = []
    unresolved: list[str] = []
    for name, (parent, _arcs_list, macro, mbody) in raw.items():
        oid = resolve(name)
        if oid is None or not _NUMERIC_OID.match(oid):
            unresolved.append(parent or name)
            continue
        syntax, enums = "", {}
        syntax_match = _SYNTAX.search(mbody) if macro == "OBJECT-TYPE" else None
        if syntax_match is not None:
            syntax = re.sub(r"\s+", " ", syntax_match.group(1))
            if syntax_match.group(2):
                enums = _enum_map(syntax_match.group(2))
            elif syntax in tc_enums:
                enums = dict(tc_enums[syntax])
        if macro == "OBJECT-TYPE":
            if syntax.startswith("SEQUENCE OF"):
                kind = "table"
            elif name in rows_with_index:
                kind = "row"
            elif parent in rows_with_index:
                kind = "column"
            else:
                kind = "scalar"
        elif macro in ("NOTIFICATION-TYPE", "TRAP-TYPE"):
            kind = "notification"
        else:
            kind = "node"
        objects.append(MibObject(name=name, oid=oid, kind=kind, syntax=syntax[:64], enums=enums))
    if not objects:
        raise MibError("No object of the module could be read")
    return ParsedMib(module=module, objects=objects, unresolved=sorted(set(unresolved)))


def object_rows(parsed: ParsedMib) -> list[tuple[str, str, str, str, str]]:
    """The objects as ``db.save_snmp_mib`` stores them."""
    return [(o.name, o.oid, o.kind, o.syntax, json.dumps(o.enums, sort_keys=True)) for o in parsed.objects]


# ── Lookups over every uploaded module ──────────────────────────────────────


@dataclass(frozen=True)
class Catalog:
    by_name: dict[str, dict]  # "name" and "MODULE::name" -> object row
    by_oid: dict[str, dict]


_CACHE: PayloadCache[Catalog] = PayloadCache("snmp-mib-objects", ttl=300.0, max_entries=1)


def clear_cache() -> None:
    _CACHE.clear()


async def _build() -> Catalog:
    by_name: dict[str, dict] = {}
    by_oid: dict[str, dict] = {}
    for row in await db.get_snmp_mib_objects():
        try:
            row["enums"] = json.loads(row.get("enum_json") or "{}")
        except ValueError:
            row["enums"] = {}
        by_name.setdefault(row["name"], row)
        by_name[f"{row['module']}::{row['name']}"] = row
        by_oid.setdefault(row["oid"], row)
    return Catalog(by_name=by_name, by_oid=by_oid)


async def catalog() -> Catalog:
    return await _CACHE.get_or_build("all", _build)


async def known_names() -> dict[str, str]:
    """``{name: oid}`` of every uploaded object, for ``parse_mib``."""
    return {name: row["oid"] for name, row in (await catalog()).by_name.items() if "::" not in name}


async def resolve_name(text: str) -> dict | None:
    """The object a name stands for, with the instance suffix it was given:
    ``ifHCInOctets``, ``IF-MIB::ifHCInOctets`` or ``sysUpTime.0`` give
    ``{"oid", "name", "module", "kind", "enums", ...}`` (the ``oid`` with
    the suffix); None for an unknown name."""
    text = (text or "").strip()
    name, _, suffix = text.partition(".")
    if not _NAME.match(name.split("::")[-1]) or (suffix and not re.fullmatch(r"\d+(?:\.\d+)*", suffix)):
        return None
    row = (await catalog()).by_name.get(name)
    if row is None:
        return None
    return {**row, "oid": f"{row['oid']}.{suffix}" if suffix else row["oid"]}


def name_of(oid: str, cat: Catalog) -> str:
    """``MODULE::name.<instance>`` of the uploaded object that is the longest
    prefix of ``oid``; '' when none is."""
    parts = oid.strip().lstrip(".").split(".")
    for end in range(len(parts), 0, -1):
        row = cat.by_oid.get(".".join(parts[:end]))
        if row is not None:
            rest = ".".join(parts[end:])
            return f"{row['module']}::{row['name']}" + (f".{rest}" if rest else "")
    return ""


def enums_of(oid: str, cat: Catalog) -> Mapping[str, str]:
    """The named numbers of the uploaded column or scalar ``oid`` is (or is
    an instance of); {} when none."""
    parts = oid.strip().lstrip(".").split(".")
    for end in range(len(parts), 0, -1):
        row = cat.by_oid.get(".".join(parts[:end]))
        if row is not None:
            return row.get("enums") or {}
    return {}


def search_rows(rows: Iterable[dict]) -> list[dict]:
    """Search results as the API returns them."""
    out = []
    for row in rows:
        try:
            enums = json.loads(row.get("enum_json") or "{}")
        except ValueError:
            enums = {}
        out.append(
            {
                "module": row["module"],
                "name": row["name"],
                "oid": row["oid"],
                "kind": row["kind"],
                "syntax": row["syntax"],
                "enums": enums,
            }
        )
    return out
