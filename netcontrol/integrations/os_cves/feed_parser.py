"""Parse one downloaded vendor security feed into plain records.

Run only as a short-lived child process of the Plexus server
(``netcontrol.integrations.os_cves.sandbox``), never imported by the web
process for parsing: ``python -I feed_parser.py --limits=... --confine
<format> <file> [codename]`` with the feed's private directory as the
working directory. It lowers its resource limits (``limit``) and, on Linux,
confines itself with Landlock (``confine``) before it reads a feed byte;
``--probe`` confines and reports the level reached. It imports only the
standard library and ``defusedxml``, reads the one file it is named, and
writes records to standard output; the parent checks every
field again before anything is stored (``records.py``). Exit codes: 0 the
records are complete, 2 the feed is malformed or too large, anything else
a failure. Nothing it reads is ever printed outside a record field.

Formats (docs/os-cve-feeds.md):

- ``ubuntu-oval``: Canonical's CVE OVAL feed for one release, bzip2
  compressed. Evaluated by a restricted reading of OVAL: only the
  constructs Canonical's generator uses (dpkg package tests, the running
  kernel's ``uname`` release and its version) are understood; a test of
  any other shape is an ``unknown`` test, which makes every definition
  that needs it undecided (counted ``incomplete``), never not-vulnerable.
- ``debian-tracker``: the Debian Security Tracker JSON, for one release.
- ``arch-json``: the Arch Linux Security Tracker advisory groups.
- ``msrc-cvrf``: Microsoft's monthly security update documents (CVRF 1.1
  XML), several in one file, oldest first, each after a line that gives
  its length in bytes. A ``pending`` prefix permits the last document
  to list only other products before the Windows Server release.

Records, one per line, fields separated by a tab:

- ``T test kind name version extra``: one alternative of test ``test``
  (a test is true when any of its rows is). Kinds: ``dpkg_lt`` / ``dpkg_any``
  (binary package installed below ``version`` / at all), ``src_lt`` /
  ``src_any`` / ``src_unknown`` (the same for a Debian source package,
  ``src_unknown``: undecided when installed), ``pacman_range`` (installed at
  or above ``version`` and below ``extra``, or no fix when ``extra`` is
  empty), ``uname`` (the running kernel's release matches version prefix
  ``version`` with a flavour of ``extra``, on machine class ``name`` when
  one is given), ``kernel_lt`` (the running
  kernel's version is below ``version``), ``true`` and ``unknown``.
  Windows (``name`` is the build family, ``10.0.20348``): ``win_lt`` (the
  server's build is below ``version``, and update ``extra`` is not
  installed), ``win_alt`` (the same for a fix that has a later alternative:
  a build at or above ``version`` is undecided without the update),
  ``win_kb`` (undecided unless update ``extra`` is installed), ``win_any``
  (no fix) and ``win_floor`` (in no clause: the oldest build of the family
  the documents judge completely).
- ``C clause test``: clause ``clause`` is the AND of its tests.
- ``S set clause``: set ``set`` is the OR of its clauses.
- ``D cve severity set package``: a vulnerability, present when its set is.
- ``E definitions tests``: the end; the output is incomplete without it.
"""

from __future__ import annotations

import bz2
import ctypes
import io
import json
import os
import re
import struct
import sys
from collections.abc import Iterator
from typing import TextIO

MAX_XML_BYTES = 1024 * 1024 * 1024  # decompressed OVAL
MAX_JSON_BYTES = 256 * 1024 * 1024
MAX_CLAUSES = 512  # per definition, after expanding to OR-of-ANDs
MAX_CLAUSE_TESTS = 16
UNKNOWN_TEST = 0
TRUE_TEST = 1
_FIELD = re.compile(r"[\x21-\x7e]{1,200}")
_JSON_SPACE = re.compile(r"[ \t\n\r]*")
_OVAL = "{http://oval.mitre.org/XMLSchema/oval-definitions-5}"
_LINUX = "{http://oval.mitre.org/XMLSchema/oval-definitions-5#linux}"
_UNIX = "{http://oval.mitre.org/XMLSchema/oval-definitions-5#unix}"
_IND = "{http://oval.mitre.org/XMLSchema/oval-definitions-5#independent}"
_TABLES = ("definitions", "tests", "objects", "states", "variables")
# The one local variable Canonical's kernel tests read: "0:" and the
# version part of the running kernel's release (``uname -r``).
KERNEL_CAPTURE = r"^([\d|\.]+-\d+)[-|\w]+$"
# A kernel release pattern: version prefix, ABI number, flavours.
_UNAME_PATTERN = re.compile(r"((?:[0-9]+\\\.){1,4}[0-9]+)\\-\\d\+\(((?:\\-[a-z0-9]+)+(?:\|(?:\\-[a-z0-9]+)+)*)\)")


class FeedError(ValueError):
    """The feed is malformed or exceeds a limit."""


class _Unsupported(Exception):
    """A construct the restricted OVAL reading does not understand."""


def field(value: object) -> str:
    """A record field: printable ASCII without spaces, else ``?`` (which
    no field pattern of the parent accepts)."""
    text = str(value)
    return text if _FIELD.fullmatch(text) else "?"


def label(value: object) -> str:
    """A severity or urgency label reduced to lowercase letters and ``*``."""
    return "".join(c for c in str(value).lower() if "a" <= c <= "z" or c == "*")[:20] or "unknown"


class Writer:
    """Numbers tests, clauses and sets and writes the records."""

    def __init__(self, out) -> None:
        self.out = out
        self.tests: dict[tuple, int] = {}
        self.clauses: dict[tuple[int, ...], int] = {}
        self.sets: dict[tuple[int, ...], int] = {}
        self.definitions = 0
        self._emitted_special: set[int] = set()

    def line(self, *fields: object) -> None:
        self.out.write("\t".join(str(f) for f in fields) + "\n")

    def special(self, number: int) -> int:
        if number not in self._emitted_special:
            self._emitted_special.add(number)
            self.line("T", number, "unknown" if number == UNKNOWN_TEST else "true", "", "", "")
        return number

    def test(self, rows: list[tuple[str, str, str, str]]) -> int:
        """The number of the test whose alternatives are ``rows`` of
        ``(kind, name, version, extra)``."""
        key = tuple(sorted(set(rows)))
        number = self.tests.get(key)
        if number is None:
            number = self.tests[key] = len(self.tests) + 2
            for kind, name, version, extra in key:
                self.line("T", number, kind, name, version, extra)
        return number

    def clause(self, tests: tuple[int, ...]) -> int:
        key = tuple(sorted(set(tests)))
        number = self.clauses.get(key)
        if number is None:
            number = self.clauses[key] = len(self.clauses) + 1
            for test in key:
                self.line("C", number, test)
        return number

    def definition(self, cve: str, severity: str, dnf: list[tuple[int, ...]], package: str = "") -> None:
        if not dnf:
            return  # never true
        clauses = tuple(sorted({self.clause(c or (self.special(TRUE_TEST),)) for c in dnf}))
        number = self.sets.get(clauses)
        if number is None:
            number = self.sets[clauses] = len(self.sets) + 1
            for clause in clauses:
                self.line("S", number, clause)
        self.definitions += 1
        self.line("D", field(cve), label(severity), number, field(package) if package else "")

    def end(self) -> None:
        self.line("E", self.definitions, len(self.tests))


class _CappedReader:
    """A file-like reader that refuses to give more than ``limit`` bytes
    (a decompression bomb stops here)."""

    def __init__(self, raw, limit: int) -> None:
        self._raw = raw
        self._left = limit

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = 1024 * 1024
        chunk = self._raw.read(min(size, self._left + 1))
        self._left -= len(chunk)
        if self._left < 0:
            raise FeedError("feed exceeds the decompressed size limit")
        return chunk


# ── Canonical OVAL ──────────────────────────────────────────────────────────


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _dnf(element, inventory: str, intern) -> list[tuple[str, ...]]:
    """``element`` (criteria, criterion, extend_definition) as an OR of
    ANDs of test ids. Raises ``_Unsupported`` for negation, other
    operators, other extended definitions and past the size caps."""
    if element.get("negate", "false") != "false":
        raise _Unsupported
    tag = element.tag
    if tag == _OVAL + "criterion":
        ref = element.get("test_ref") or ""
        if not ref:
            raise _Unsupported
        return [(intern(ref),)]
    if tag == _OVAL + "extend_definition":
        if element.get("definition_ref") != inventory:
            raise _Unsupported
        return [()]  # the release check: the feed is chosen by release
    if tag != _OVAL + "criteria":
        raise _Unsupported
    operator = element.get("operator", "AND")
    parts = [_dnf(child, inventory, intern) for child in element]
    if not parts:
        raise _Unsupported
    if operator == "OR":
        result = [clause for part in parts for clause in part]
    elif operator == "AND":
        result = [()]
        for part in parts:
            result = [a + b for a in result for b in part]
            if len(result) > MAX_CLAUSES:
                raise _Unsupported
    else:
        raise _Unsupported
    if len(result) > MAX_CLAUSES or any(len(c) > MAX_CLAUSE_TESTS for c in result):
        raise _Unsupported
    return result


def _children(element) -> list:
    return list(element)


def _read_oval(source, codename: str):
    """Collect definitions, tests, objects, states and variables in one
    streaming pass, dropping each table entry once it is read."""
    from defusedxml.ElementTree import iterparse  # stdlib-only sandbox: defusedxml is the one extra

    inventory = f"oval:com.ubuntu.{codename}:def:100"
    test_ids: dict[str, int] = {}

    def intern(ref: str) -> str:
        test_ids.setdefault(ref, len(test_ids))
        return ref

    definitions: list[tuple[str, str, list[tuple[str, ...]] | None]] = []
    tests: dict[str, dict] = {}
    objects: dict[str, dict] = {}
    states: dict[str, dict] = {}
    variables: dict[str, dict] = {}
    release_seen = False
    stack: list = []
    for event, element in iterparse(source, events=("start", "end"), forbid_dtd=True):
        if event == "start":
            stack.append(element)
            continue
        parent = _local(stack[-2].tag) if len(stack) > 1 else ""
        tag = element.tag
        if parent == "definitions" and tag == _OVAL + "definition":
            if element.get("id") == inventory:
                release_seen = True
            elif element.get("class") == "vulnerability":
                cve = ""
                for ref in element.iterfind(f"{_OVAL}metadata/{_OVAL}reference"):
                    if ref.get("source") == "CVE":
                        cve = ref.get("ref_id") or ""
                        break
                if cve:
                    rating = element.findtext(f"{_OVAL}metadata/{_OVAL}advisory/{_OVAL}severity") or ""
                    criteria = element.find(_OVAL + "criteria")
                    try:
                        dnf = _dnf(criteria, inventory, intern) if criteria is not None else None
                    except _Unsupported, RecursionError:
                        dnf = None
                    definitions.append((cve, rating, dnf))
        elif parent == "tests":
            tests[element.get("id") or ""] = {
                "type": tag,
                "check": element.get("check"),
                "existence": element.get("check_existence", "at_least_one_exists"),
                "operator": element.get("state_operator", "AND"),
                "objects": [c.get("object_ref") for c in element if _local(c.tag) == "object"],
                "states": [c.get("state_ref") for c in element if _local(c.tag) == "state"],
                "other": [c for c in element if _local(c.tag) not in ("object", "state", "notes")],
            }
        elif parent == "objects":
            objects[element.get("id") or ""] = _object(element)
        elif parent == "states":
            states[element.get("id") or ""] = _state(element)
        elif parent == "variables":
            variables[element.get("id") or ""] = _variable(element)
        if len(stack) > 1 and parent in _TABLES:
            stack[-2].remove(element)
        stack.pop()
    if not release_seen or not definitions:
        raise FeedError("the OVAL feed does not describe this release")
    return definitions, tests, objects, states, variables


def _object(element) -> dict:
    tag = element.tag
    children = [c for c in element if _local(c.tag) != "notes"]
    if tag == _LINUX + "dpkginfo_object":
        if len(children) != 1 or children[0].tag != _LINUX + "name":
            return {"type": "unsupported"}
        name = children[0]
        if name.get("operation", "equals") != "equals" or name.get("datatype", "string") != "string":
            return {"type": "unsupported"}
        if name.get("var_ref"):
            return {"type": "dpkg", "var": name.get("var_ref"), "var_check": name.get("var_check", "all")}
        return {"type": "dpkg", "names": [name.text or ""]}
    if tag == _UNIX + "uname_object":
        return {"type": "uname"} if not children else {"type": "unsupported"}
    if tag == _IND + "variable_object":
        if len(children) == 1 and children[0].tag == _IND + "var_ref":
            return {"type": "variable", "var": (children[0].text or "").strip()}
    return {"type": "unsupported"}


def _state(element) -> dict:
    tag = element.tag
    children = [c for c in element if _local(c.tag) != "notes"]
    if element.get("operator", "AND") != "AND" or any(
        c.get("var_ref") or c.get("entity_check", "all") != "all" for c in children
    ):
        return {"type": "unsupported"}
    if tag == _UNIX + "uname_state":
        # os_release, and optionally the machine class (riscv64-only kernels).
        release = [c for c in children if c.tag == _UNIX + "os_release"]
        machine = [c for c in children if c.tag == _UNIX + "machine_class"]
        if len(release) != 1 or len(machine) > 1 or len(children) != len(release) + len(machine):
            return {"type": "unsupported"}
        if machine and machine[0].get("operation", "equals") != "equals":
            return {"type": "unsupported"}
        match = _UNAME_PATTERN.fullmatch((release[0].text or "").strip())
        if release[0].get("operation") != "pattern match" or not match:
            return {"type": "unsupported"}
        return {
            "type": "uname",
            "machine": (machine[0].text or "").strip() if machine else "",
            "prefix": match[1].replace("\\.", "."),
            "flavours": match[2].replace("\\-", "-"),
        }
    if len(children) != 1:
        return {"type": "unsupported"}
    child = children[0]
    if tag == _LINUX + "dpkginfo_state" and child.tag == _LINUX + "evr":
        if child.get("datatype") == "debian_evr_string" and child.get("operation") == "less than":
            return {"type": "evr_lt", "value": (child.text or "").strip()}
    elif tag == _IND + "variable_state" and child.tag == _IND + "value":
        if child.get("datatype") == "debian_evr_string" and child.get("operation") == "less than":
            return {"type": "value_lt", "value": (child.text or "").strip()}
    return {"type": "unsupported"}


def _variable(element) -> dict:
    tag = element.tag
    if tag == _OVAL + "constant_variable":
        values = [(v.text or "").strip() for v in element if v.tag == _OVAL + "value"]
        return {"type": "constant", "values": values}
    if tag == _OVAL + "local_variable" and element.get("datatype") == "debian_evr_string":
        # concat( literal "0:", regex_capture(KERNEL_CAPTURE, uname os_release) )
        parts = [c for c in element if _local(c.tag) != "notes"]
        if len(parts) == 1 and parts[0].tag == _OVAL + "concat":
            items = list(parts[0])
            if (
                len(items) == 2
                and items[0].tag == _OVAL + "literal_component"
                and (items[0].text or "") == "0:"
                and items[1].tag == _OVAL + "regex_capture"
                and items[1].get("pattern") == KERNEL_CAPTURE
                and len(items[1]) == 1
                and items[1][0].tag == _OVAL + "object_component"
                and items[1][0].get("item_field") == "os_release"
            ):
                return {"type": "kernel_evr", "object": items[1][0].get("object_ref")}
    return {"type": "unsupported"}


def _test_rows(ref: str, tests, objects, states, variables) -> list[tuple[str, str, str, str]] | None:
    """The alternatives of test ``ref``, or ``None`` when it is not of a
    shape this reading understands."""
    test = tests.get(ref)
    if test is None or test["other"] or len(test["objects"]) != 1 or len(test["states"]) > 1:
        return None
    obj = objects.get(test["objects"][0] or "") or {"type": "unsupported"}
    state = states.get(test["states"][0] or "") if test["states"] else None
    if state is not None and state["type"] == "unsupported":
        return None
    kind = test["type"]
    if kind == _LINUX + "dpkginfo_test" and obj["type"] == "dpkg":
        if test["check"] != "at least one" or test["existence"] != "at_least_one_exists":
            return None
        if "var" in obj:
            var = variables.get(obj["var"]) or {}
            # "at least one": the object is every installed package of any
            # of the names; a single name means the same under any check.
            if var.get("type") != "constant" or not var["values"]:
                return None
            if obj["var_check"] != "at least one" and len(var["values"]) != 1:
                return None
            names = var["values"]
        else:
            names = obj["names"]
        if state is None:
            return [("dpkg_any", field(n), "", "") for n in names]
        if state["type"] != "evr_lt":
            return None
        return [("dpkg_lt", field(n), field(state["value"]), "") for n in names]
    if kind == _UNIX + "uname_test" and obj["type"] == "uname" and state is not None and state["type"] == "uname":
        if test["check"] != "at least one" or test["existence"] != "at_least_one_exists":
            return None
        machine = field(state["machine"]) if state["machine"] else ""
        return [("uname", machine, field(state["prefix"]), field(state["flavours"]))]
    if kind == _IND + "variable_test" and obj["type"] == "variable" and state is not None:
        if state["type"] != "value_lt" or test["check"] not in ("all", "at least one"):
            return None
        if test["existence"] not in ("all_exist", "at_least_one_exists"):
            return None
        var = variables.get(obj["var"]) or {}
        if var.get("type") != "kernel_evr" or (objects.get(var["object"] or "") or {}).get("type") != "uname":
            return None
        return [("kernel_lt", "", field(state["value"]), "")]
    return None


def ubuntu_oval(path: str, codename: str, out) -> None:
    with open(path, "rb") as raw, bz2.open(raw, "rb") as unpacked:
        definitions, tests, objects, states, variables = _read_oval(_CappedReader(unpacked, MAX_XML_BYTES), codename)
    writer = Writer(out)
    numbers: dict[str, int] = {}
    for cve, rating, dnf in definitions:
        if dnf is None:
            writer.definition(cve, rating, [(writer.special(UNKNOWN_TEST),)])
            continue
        clauses = []
        for clause in dnf:
            mapped = []
            for ref in clause:
                if ref not in numbers:
                    rows = _test_rows(ref, tests, objects, states, variables)
                    numbers[ref] = writer.special(UNKNOWN_TEST) if rows is None else writer.test(rows)
                mapped.append(numbers[ref])
            clauses.append(tuple(mapped))
        writer.definition(cve, rating, clauses)
    writer.end()


# ── Debian Security Tracker ─────────────────────────────────────────────────


def tracker_packages(text: str) -> Iterator[tuple[str, dict]]:
    """Decode the tracker one source package at a time, so only one
    package's issues are objects in memory at once."""
    decoder = json.JSONDecoder()

    def skip(position: int) -> int:
        return _JSON_SPACE.match(text, position).end()  # type: ignore[union-attr]

    position = skip(0)
    if text[position : position + 1] != "{":
        raise FeedError("invalid Debian Security Tracker feed")
    position = skip(position + 1)
    if text[position : position + 1] == "}":
        return
    while True:
        name, position = decoder.raw_decode(text, position)
        position = skip(position)
        if not isinstance(name, str) or text[position : position + 1] != ":":
            raise FeedError("invalid Debian Security Tracker feed")
        value, position = decoder.raw_decode(text, skip(position + 1))
        if not isinstance(value, dict):
            raise FeedError("invalid Debian Security Tracker feed")
        yield name, value
        position = skip(position)
        separator = text[position : position + 1]
        position = skip(position + 1)
        if separator == "}":
            return
        if separator != ",":
            raise FeedError("invalid Debian Security Tracker feed")


def debian_tracker(path: str, codename: str, out) -> None:
    with open(path, "rb") as stream:
        data = stream.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise FeedError("feed exceeds the size limit")
    text = data.decode("utf-8")
    del data
    writer = Writer(out)
    for package, issues in tracker_packages(text):
        name = field(package)
        for cve, issue in issues.items():
            releases = issue.get("releases") if isinstance(issue, dict) else None
            state = releases.get(codename) if isinstance(releases, dict) else None
            if not isinstance(state, dict):
                continue
            status = state.get("status")
            fixed = state.get("fixed_version")
            if status == "undetermined":
                row = ("src_unknown", name, "", "")
            elif status == "open":
                row = ("src_any", name, "", "")
            elif status == "resolved" and isinstance(fixed, str):
                row = ("src_lt", name, field(fixed), "")
            else:
                continue
            test = writer.test([row])
            writer.definition(cve, str(state.get("urgency") or ""), [(test,)], package)
    writer.end()


# ── Arch Linux Security Tracker ─────────────────────────────────────────────


def arch_json(path: str, out) -> None:
    with open(path, "rb") as stream:
        data = stream.read(MAX_JSON_BYTES + 1)
    if len(data) > MAX_JSON_BYTES:
        raise FeedError("feed exceeds the size limit")
    groups = json.loads(data)
    if not isinstance(groups, list) or not groups:
        raise FeedError("invalid Arch Security Tracker feed")
    writer = Writer(out)
    for group in groups:
        if not isinstance(group, dict):
            raise FeedError("invalid Arch Security Tracker feed")
        affected, fixed = group.get("affected"), group.get("fixed")
        if (
            group.get("status") not in ("Vulnerable", "Fixed", "Testing")
            or not affected
            or not isinstance(affected, str)
        ):
            continue
        packages, issues = group.get("packages"), group.get("issues")
        if not isinstance(packages, list) or not isinstance(issues, list):
            raise FeedError("invalid Arch Security Tracker feed")
        for package in sorted({p for p in packages if isinstance(p, str)}):
            test = writer.test([("pacman_range", field(package), field(affected), field(fixed) if fixed else "")])
            for cve in sorted({i for i in issues if isinstance(i, str)}):
                writer.definition(cve, str(group.get("severity") or ""), [(test,)], package)
    writer.end()


# ── Microsoft security update documents (CVRF) ──────────────────────────────

_CVRF = "{http://www.icasi.org/CVRF/schema/cvrf/1.1}"
_PROD = "{http://www.icasi.org/CVRF/schema/prod/1.1}"
_VULN = "{http://www.icasi.org/CVRF/schema/vuln/1.1}"
MAX_CVRF_DOCUMENTS = 24
_WINDOWS_SERVER = "Windows Server "
_WINDOWS_BUILD = re.compile(r"(10\.0\.[0-9]{1,6})\.([0-9]{1,6})")
_WINDOWS_UPDATE = re.compile(r"[0-9]{4,9}")
# The fixes that raise the build of the server itself. A fix of any other
# kind (a servicing stack update has a build of its own) is known only by
# its update number.
_CUMULATIVE = "Security Update"
_BUILD_FIXES = (_CUMULATIVE, "Security Hotpatch Update")
_MSRC_SEVERITY = {"critical": "critical", "important": "high", "moderate": "medium", "low": "low"}
_SEVERITY_ORDER = ("unknown", "low", "medium", "high", "critical")


class _Slice:
    """The next ``length`` bytes of ``raw`` as a file of their own."""

    def __init__(self, raw, length: int) -> None:
        self._raw = raw
        self.left = length

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = 1024 * 1024
        chunk = self._raw.read(min(size, self.left))
        self.left -= len(chunk)
        return chunk


def _product_ids(element) -> set[str]:
    return {(child.text or "").strip() for child in element.iterfind(_VULN + "ProductID")}


def _cvrf_vulnerability(
    element,
) -> tuple[str, set[str], list[tuple[str, set[str]]], list[tuple[str, str, str, set[str]]]]:
    """One vulnerability: its CVE, the affected product ids, the severity
    per product and the vendor fixes ``(kind, update, build, products)``."""
    affected: set[str] = set()
    for status in element.iterfind(f"{_VULN}ProductStatuses/{_VULN}Status"):
        if status.get("Type") == "Known Affected":
            affected |= _product_ids(status)
    severities = [
        ((threat.findtext(_VULN + "Description") or "").strip().lower(), _product_ids(threat))
        for threat in element.iterfind(f"{_VULN}Threats/{_VULN}Threat")
        if threat.get("Type") == "Severity"
    ]
    fixes = []
    for remediation in element.iterfind(f"{_VULN}Remediations/{_VULN}Remediation"):
        if remediation.get("Type") != "Vendor Fix":
            continue
        products = _product_ids(remediation)
        affected |= products
        fixes.append(
            (
                (remediation.findtext(_VULN + "SubType") or "").strip(),
                (remediation.findtext(_VULN + "Description") or "").strip(),
                (remediation.findtext(_VULN + "FixedBuild") or "").strip(),
                products,
            )
        )
    return (element.findtext(_VULN + "CVE") or "").strip(), affected, severities, fixes


def _read_cvrf(source) -> tuple[set[str], list[tuple]]:
    """The Windows Server product ids and the vulnerabilities of one
    document, in one streaming pass that drops each part once it is read."""
    from defusedxml.ElementTree import iterparse  # stdlib-only sandbox: defusedxml is the one extra

    servers: set[str] = set()
    has_other_products = False
    names_server = False
    vulnerabilities: list[tuple] = []
    stack: list = []
    for event, element in iterparse(source, events=("start", "end"), forbid_dtd=True):
        if event == "start":
            if not stack and element.tag != _CVRF + "cvrfdoc":
                raise FeedError("not a security update document")
            stack.append(element)
            continue
        if element.tag == _PROD + "FullProductName":
            name = (element.text or "").strip()
            product_id = element.get("ProductID")
            if name.startswith(_WINDOWS_SERVER):
                names_server = True
                if product_id:
                    servers.add(product_id)
            elif name and product_id:
                has_other_products = True
        elif element.tag == _VULN + "Vulnerability" and len(stack) == 2:
            vulnerabilities.append(_cvrf_vulnerability(element))
        if len(stack) == 2:
            stack[0].remove(element)
        stack.pop()
    if names_server and not servers:
        raise FeedError("missing Windows Server product ids")
    if not (servers or has_other_products) or not vulnerabilities:
        raise FeedError("the document lacks products or vulnerabilities")
    return servers, vulnerabilities


def _cvrf_documents(path: str) -> list[tuple[set[str], list[tuple]]]:
    documents: list[tuple[set[str], list[tuple]]] = []
    total = 0
    with open(path, "rb") as stream:
        while True:
            header = stream.readline(32)
            if not header:
                break
            pending = header.startswith(b"pending ")
            header = header.removeprefix(b"pending ")
            if not header.endswith(b"\n") or not header[:-1].isdigit():
                raise FeedError("invalid document length")
            length = int(header)
            total += length
            if total > MAX_XML_BYTES or len(documents) >= MAX_CVRF_DOCUMENTS:
                raise FeedError("feed exceeds the size limit")
            part = _Slice(stream, length)
            servers, vulnerabilities = _read_cvrf(part)
            if part.left:
                raise FeedError("a document ended early")
            if not servers:
                if pending and documents and not stream.peek(1):
                    break
                raise FeedError("the document names no Windows Server product")
            documents.append((servers, vulnerabilities))
    if not documents:
        raise FeedError("no security update document")
    return documents


def msrc_cvrf(path: str, out) -> None:
    documents = _cvrf_documents(path)
    # The build family (one per release) of each product, from its fixes.
    families: dict[str, set[str]] = {}
    for servers, vulnerabilities in documents:
        for _cve, _affected, _severities, fixes in vulnerabilities:
            for kind, _update, build, products in fixes:
                match = _WINDOWS_BUILD.fullmatch(build) if kind in _BUILD_FIXES else None
                if match:
                    for product in products & servers:
                        families.setdefault(product, set()).add(match[1])

    def of(products: set[str], servers: set[str]) -> set[str]:
        return {family for product in products & servers for family in families.get(product, ())}

    entries: dict[tuple[str, str], tuple[str, list[tuple[str, str, str, str]], str]] = {}
    floors: dict[str, str] = {}
    for servers, vulnerabilities in documents:  # oldest first: a later document replaces an earlier entry
        newest: dict[str, tuple[int, str]] = {}
        for cve, affected, severities, fixes in vulnerabilities:
            builds: dict[str, set[tuple[int, str, str]]] = {}
            loose: dict[str, set[str]] = {}
            fixed: set[str] = set()
            for kind, update, build, products in fixes:
                products = products & servers
                if not products:
                    continue
                fixed |= products
                update = update if _WINDOWS_UPDATE.fullmatch(update) else ""
                match = _WINDOWS_BUILD.fullmatch(build) if kind in _BUILD_FIXES else None
                if match is None:
                    for family in of(products, servers):
                        loose.setdefault(family, set()).add(update)
                    continue
                revision = int(match[2])
                builds.setdefault(match[1], set()).add((revision, build, update))
                if kind == _CUMULATIVE and revision > newest.get(match[1], (-1, ""))[0]:
                    newest[match[1]] = (revision, build)
            unfixed = of(affected - fixed, servers)
            rating: dict[str, str] = {}
            for text, products in severities:
                level = _MSRC_SEVERITY.get(text, "unknown")
                for family in of(products, servers):
                    if _SEVERITY_ORDER.index(level) > _SEVERITY_ORDER.index(rating.get(family, "unknown")):
                        rating[family] = level
            for family in builds.keys() | loose.keys() | unfixed:
                ranked = sorted(builds.get(family, ()))
                rows = [
                    ("win_lt" if index == len(ranked) - 1 else "win_alt", family, build, update)
                    for index, (_revision, build, update) in enumerate(ranked)
                ]
                rows += [("win_kb", family, "", update) for update in sorted(loose.get(family, ()))]
                if not rows:
                    rows = [("win_any", family, "", "")]  # affected, and no fix is published
                update = ranked[-1][2] if ranked else next((u for u in sorted(loose.get(family, ())) if u), "")
                entries[(cve, family)] = (rating.get(family, "unknown"), rows, f"KB{update}" if update else "windows")
        for family, (_revision, build) in newest.items():
            # The cumulative update of the oldest month that has the family:
            # a server at or above it has every earlier fix.
            floors.setdefault(family, build)
    writer = Writer(out)
    for family in sorted(floors):
        writer.test([("win_floor", family, floors[family], "")])
    for (cve, _family), (level, rows, package) in sorted(entries.items()):
        writer.definition(cve, level, [tuple(writer.test([row]) for row in rows)], package)
    writer.end()


# ── Landlock confinement (Linux) ────────────────────────────────────────────
# Constants and layouts from the kernel's include/uapi/linux/landlock.h and
# Documentation/userspace-api/landlock.rst. The three system calls have the
# same numbers on every architecture that has them (the unified table).
_SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT_SELF = 444, 445, 446
_PR_SET_NO_NEW_PRIVS = 38
_CREATE_RULESET_VERSION = 1 << 0
_RULE_PATH_BENEATH = 1
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
# Every filesystem right by the ABI version that introduced it: bits 0-12
# (execute .. make_sym) in 1, refer 2, truncate 3, ioctl_dev 5, resolve_unix 9.
_FS_RIGHTS = ((1, (1 << 13) - 1), (2, 1 << 13), (3, 1 << 14), (5, 1 << 15), (9, 1 << 16))
# Network: bind and connect TCP in 4; bind and connect/send UDP in 10.
_NET_RIGHTS = ((4, (1 << 0) | (1 << 1)), (10, (1 << 2) | (1 << 3)))
# Scopes in 6: abstract unix sockets and signals.
_SCOPES = ((6, (1 << 0) | (1 << 1)),)
LEVELS = {
    "network": "files and network confined",
    "files": "files confined",
    "limits": "resource limits only",
    "none": "deadline only (Windows)",
}


def _rights(table: tuple[tuple[int, int], ...], abi: int) -> int:
    return sum(bits for version, bits in table if abi >= version)


def _app_dir() -> str:
    """The directory of the Plexus application (holding ``netcontrol``)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))


def python_dirs() -> list[str]:
    """Read-only directories Python may need for a lazy import: its
    prefixes, the standard library, the site-packages directories and the
    directory ``defusedxml`` loads from; never one that holds the
    application directory (a virtual environment inside it is allowed as
    itself, its parent is not)."""
    import sysconfig

    candidates = [sys.base_prefix, sys.prefix, sys.base_exec_prefix, sys.exec_prefix]
    paths = sysconfig.get_paths()
    candidates += [paths[key] for key in ("stdlib", "platstdlib", "purelib", "platlib") if key in paths]
    try:
        import defusedxml

        candidates.append(os.path.dirname(os.path.realpath(defusedxml.__file__ or "")))
    except ImportError:  # pragma: no cover - defusedxml is a requirement
        pass
    app = _app_dir()
    allowed: list[str] = []
    for candidate in candidates:
        real = os.path.realpath(candidate) if candidate else ""
        if not real or not os.path.isdir(real) or real in allowed:
            continue
        if os.path.commonpath([real, app]) == real:  # the application directory or above it
            continue
        allowed.append(real)
    # A directory under another allowed one needs no rule of its own.
    return [path for path in allowed if not any(o != path and os.path.commonpath([o, path]) == o for o in allowed)]


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


def landlock_abi(libc) -> int:
    abi = libc.syscall(
        ctypes.c_long(_SYS_CREATE_RULESET), None, ctypes.c_size_t(0), ctypes.c_uint32(_CREATE_RULESET_VERSION)
    )
    return max(int(abi), 0)


def confine(input_path: str | None) -> tuple[str, int]:
    """Restrict this process with Landlock, before any feed byte is read:
    read of ``input_path`` and read-only access to Python's own directories
    (``python_dirs``) are the only filesystem access left; on ABI 4 and
    later TCP bind and connect are denied, on 6 and later abstract unix
    sockets and signals are scoped to this process, on 9 unix sockets by
    path and on 10 UDP are denied too. Returns the level
    applied (a key of ``LEVELS``) and the ABI version. Where Landlock is
    missing or refused it changes nothing and returns ``limits`` (or
    ``none`` where there are no resource limits either)."""
    if sys.platform == "win32":
        return "none", 0
    if not sys.platform.startswith("linux"):
        return "limits", 0
    # Load now what a later import would need from outside the allowed set
    # (shared libraries of the expat module), while it is still readable.
    import pyexpat  # noqa: F401
    import xml.etree.ElementTree  # noqa: F401

    try:
        import defusedxml.ElementTree  # noqa: F401
    except ImportError:  # pragma: no cover - defusedxml is a requirement
        pass
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        abi = landlock_abi(libc)
        if abi < 1:
            return "limits", 0
        attr = _RulesetAttr(_rights(_FS_RIGHTS, abi), _rights(_NET_RIGHTS, abi), _rights(_SCOPES, abi))
        size = 24 if abi >= 6 else 16 if abi >= 4 else 8
        ruleset = libc.syscall(
            ctypes.c_long(_SYS_CREATE_RULESET), ctypes.byref(attr), ctypes.c_size_t(size), ctypes.c_uint32(0)
        )
        if ruleset < 0:
            return "limits", abi
        try:
            rules = [(path, FS_READ_FILE | FS_READ_DIR) for path in python_dirs()]
            if input_path is not None:
                rules.append((input_path, FS_READ_FILE))
            for path, access in rules:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
                try:
                    # struct landlock_path_beneath_attr is packed: __u64 then __s32, 12 bytes.
                    rule = ctypes.create_string_buffer(struct.pack("=Qi", access, fd), 12)
                    if (
                        libc.syscall(
                            ctypes.c_long(_SYS_ADD_RULE),
                            ctypes.c_int(ruleset),
                            ctypes.c_int(_RULE_PATH_BENEATH),
                            rule,
                            ctypes.c_uint32(0),
                        )
                        != 0
                    ):
                        return "limits", abi
                finally:
                    os.close(fd)
            if (
                libc.prctl(
                    ctypes.c_int(_PR_SET_NO_NEW_PRIVS),
                    ctypes.c_ulong(1),
                    ctypes.c_ulong(0),
                    ctypes.c_ulong(0),
                    ctypes.c_ulong(0),
                )
                != 0
            ):
                return "limits", abi
            if libc.syscall(ctypes.c_long(_SYS_RESTRICT_SELF), ctypes.c_int(ruleset), ctypes.c_uint32(0)) != 0:
                return "limits", abi
        finally:
            os.close(ruleset)
    except OSError, AttributeError, ValueError:
        return "limits", 0
    return ("network" if abi >= 4 else "files"), abi


def probe() -> tuple[str, int]:
    """Confine as a parse would, then check from inside that it holds: the
    file system root cannot be opened and (at the network level) a TCP
    connection is refused by the kernel before it leaves. A check that does
    not hold lowers the level reported."""
    level, abi = confine(None)
    if level not in ("files", "network") or not sys.platform.startswith("linux"):
        return level, abi
    try:
        os.close(os.open("/", os.O_RDONLY | os.O_DIRECTORY))
        return "limits", abi
    except PermissionError:
        pass
    if level == "network":
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            try:
                sock.connect(("127.0.0.1", 9))
                return "files", abi
            except PermissionError:
                pass
            except OSError:  # refused or unreachable: it left the process
                return "files", abi
    return level, abi


def limit(spec: str) -> None:
    """Lower this process's own hard resource limits before any feed byte
    is read: address space, CPU seconds, written file size, open files,
    and no core file. POSIX only; Windows has no ``resource`` module."""
    if sys.platform == "win32":  # pragma: no cover - Windows development machines
        return
    import resource

    address_space, cpu, output, files = (int(v) for v in spec.split(","))
    for name, value in (
        ("RLIMIT_AS", address_space),
        ("RLIMIT_CPU", cpu),
        ("RLIMIT_FSIZE", output),
        ("RLIMIT_NOFILE", files),
        ("RLIMIT_CORE", 0),
    ):
        number = getattr(resource, name, None)
        if number is not None:
            hard = resource.getrlimit(number)[1]
            value = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(number, (value, value))


def main(argv: list[str], out: TextIO) -> int:
    if argv and argv[0].startswith("--limits="):
        limit(argv[0].removeprefix("--limits="))
        argv = argv[1:]
    if argv == ["--probe"]:
        level, abi = probe()
        out.write(f"{level} {abi}\n")
        out.flush()
        return 0
    if argv and argv[0] == "--confine":
        argv = argv[1:]
        confine(argv[1] if len(argv) >= 2 else None)
    try:
        if len(argv) == 3 and argv[0] == "ubuntu-oval":
            ubuntu_oval(argv[1], argv[2], out)
        elif len(argv) == 3 and argv[0] == "debian-tracker":
            debian_tracker(argv[1], argv[2], out)
        elif len(argv) == 2 and argv[0] == "arch-json":
            arch_json(argv[1], out)
        elif len(argv) == 2 and argv[0] == "msrc-cvrf":
            msrc_cvrf(argv[1], out)
        else:
            return 64
        out.flush()
    except (FeedError, ValueError, UnicodeError, RecursionError, OSError, EOFError, MemoryError) as exc:
        # Malformed or over a limit (a bad bzip2 stream is an OSError or
        # EOFError). The type only: the feed's own text never leaves the sandbox.
        sys.stderr.write(type(exc).__name__ + "\n")
        return 2
    except Exception as exc:  # noqa: BLE001 - expat and defusedxml errors among others
        sys.stderr.write(type(exc).__name__ + "\n")
        return 2 if type(exc).__module__.startswith(("xml", "defusedxml", "pyexpat")) else 1
    return 0


if __name__ == "__main__":
    # ASCII and "\n" line ends on every platform (the parent reads bytes).
    sys.exit(main(sys.argv[1:], io.TextIOWrapper(sys.stdout.buffer, encoding="ascii", errors="replace", newline="\n")))
