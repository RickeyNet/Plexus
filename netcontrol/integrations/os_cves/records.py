"""Check the parser child's output before any of it is stored.

The child (``feed_parser``) read a file from the internet, so what it
writes is untrusted: this module reads it line by line (each line
bounded), accepts only the record layout ``feed_parser`` documents, checks
every field against a strict pattern or enumeration, checks that every
number refers to a test, clause or set already written, and caps the
row counts. A malformed line, a dangling number or a cap rejects the whole
output (``RecordError``, with a message of this module's own, never text
from the feed). A well-formed record whose field fails its pattern is not
stored as written:

- a definition whose id is not a CVE id is dropped (the trackers also
  list ``TEMP-`` and advisory ids, which the old collectors skipped too);
- a test whose version cannot be compared becomes undecided for that
  package (``dpkg_unknown``, ``src_unknown``, ``pacman_unknown``; for a
  Windows build, ``win_kb`` naming no update), and one whose package name
  is unusable becomes undecided everywhere (``unknown``), so a bad field
  can only make a result ``incomplete``, never hide a finding.

Both are counted as ``rejected`` in the feed's status.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from netcontrol.integrations.os_cves.versions import (
    DPKG_VERSION,
    PACMAN_VERSION,
    WINDOWS_BUILD,
    WINDOWS_FAMILY,
    WINDOWS_UPDATE,
)
from netcontrol.ubuntu_host_monitor import CVE_ID, severity

MAX_OUTPUT_BYTES = 256 * 1024 * 1024
MAX_LINE = 1024
MAX_TEST_ROWS = 400_000
MAX_CLAUSE_ROWS = 600_000
MAX_SET_ROWS = 600_000
MAX_DEFINITIONS = 600_000
SPECIAL_TESTS = {0: "unknown", 1: "true"}
PACKAGE_NAME = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]{0,127}")
MACHINE = re.compile(r"[a-z0-9_]{1,16}")
KERNEL_PREFIX = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,4}")
_FLAVOUR = r"-[a-z0-9]{1,32}(?:-[a-z0-9]{1,32}){0,4}"
KERNEL_FLAVOURS = re.compile(rf"{_FLAVOUR}(?:\|{_FLAVOUR}){{0,15}}")
LABEL = re.compile(r"[a-z*]{1,20}")
NUMBER = re.compile(r"[0-9]{1,9}")
# Debian Security Tracker urgencies; anything else (``low**``, ``not yet
# assigned``, ``end-of-life``) is ``unknown``, as the old collector had it.
DEBIAN_URGENCY = {"unimportant": "negligible", "low": "low", "medium": "medium", "high": "high"}
KINDS = frozenset(
    {
        "dpkg_lt",
        "dpkg_any",
        "dpkg_unknown",
        "src_lt",
        "src_any",
        "src_unknown",
        "pacman_range",
        "pacman_unknown",
        "uname",
        "kernel_lt",
        "win_lt",
        "win_alt",
        "win_kb",
        "win_any",
        "win_floor",
        "true",
        "unknown",
    }
)
WINDOWS_KINDS = frozenset({"win_lt", "win_alt", "win_kb", "win_any", "win_floor"})
_UNDECIDED = {"dpkg_lt": "dpkg_unknown", "src_lt": "src_unknown", "pacman_range": "pacman_unknown"}


class RecordError(ValueError):
    """The parser output is not acceptable; nothing of it is stored."""


@dataclass
class Summary:
    definitions: int = 0
    tests: int = 0
    rejected: int = 0


def _test_row(kind: str, name: str, version: str, extra: str) -> tuple[tuple[str, str, str, str], bool]:
    """The row to store for a well-formed test record, and whether it had
    to be changed (see the module text)."""
    if kind in ("true", "unknown"):
        return (kind, "", "", ""), bool(name or version or extra)
    if kind in ("uname", "kernel_lt"):
        if kind == "uname":
            ok = bool(
                (not name or MACHINE.fullmatch(name))
                and KERNEL_PREFIX.fullmatch(version)
                and KERNEL_FLAVOURS.fullmatch(extra)
            )
        else:
            ok = bool(not name and DPKG_VERSION.fullmatch(version) and not extra)
        return ((kind, name, version, extra), False) if ok else (("unknown", "", "", ""), True)
    if kind in WINDOWS_KINDS:
        return _windows_row(kind, name, version, extra)
    if not PACKAGE_NAME.fullmatch(name):
        return ("unknown", "", "", ""), True
    if kind in ("dpkg_any", "src_any", "dpkg_unknown", "src_unknown", "pacman_unknown"):
        return (kind, name, "", ""), bool(version or extra)
    if kind in ("dpkg_lt", "src_lt"):
        ok = bool(DPKG_VERSION.fullmatch(version) and not extra)
    else:  # pacman_range
        ok = bool(PACMAN_VERSION.fullmatch(version) and (not extra or PACMAN_VERSION.fullmatch(extra)))
    return ((kind, name, version, extra), False) if ok else ((_UNDECIDED[kind], name, "", ""), True)


def _windows_row(kind: str, family: str, build: str, update: str) -> tuple[tuple[str, str, str, str], bool]:
    """A Windows test: ``name`` is the build family, ``version`` an exact
    build of that family, ``extra`` an update number."""
    if not WINDOWS_FAMILY.fullmatch(family):
        return ("unknown", "", "", ""), True
    if kind == "win_any":
        return (kind, family, "", ""), bool(build or update)
    known_update = not update or bool(WINDOWS_UPDATE.fullmatch(update))
    if kind == "win_kb":
        return (kind, family, "", update if known_update else ""), bool(build) or not known_update
    match = WINDOWS_BUILD.fullmatch(build)
    if match is None or match[1] != family or not known_update or (kind == "win_floor" and update):
        # Undecided on every server of this family; a floor that is lost
        # leaves the family unknown, which is never a clean result.
        return ("win_kb", family, "", ""), True
    return (kind, family, build, update), False


def _number(text: str) -> int:
    if not NUMBER.fullmatch(text):
        raise RecordError("a record number is malformed")
    return int(text)


def _sequential(number: int, last: int, what: str) -> int:
    """Rows of one test / clause / set come together, numbered 1, 2, ...
    (tests from 2; 0 and 1 are the special tests)."""
    if number != last and number != last + 1:
        raise RecordError(f"{what} numbers are out of order")
    return number


def read_records(path: str, family: str, summary: Summary | None = None) -> Iterator[tuple]:
    """Yield the checked records of the parser output at ``path``:
    ``("T", test, kind, name, version, extra)``, ``("C", clause, test)``,
    ``("S", set, clause)`` and ``("D", number, cve, severity, set, package)``.
    Raises ``RecordError`` for an output that is not acceptable; the error
    may come after records were yielded, so a caller stores nothing until
    the whole output has been read once."""
    summary = summary if summary is not None else Summary()
    last_test, specials, last_clause, last_set = 1, set(), 0, 0
    counts = {"T": 0, "C": 0, "S": 0, "D": 0}
    caps = {"T": MAX_TEST_ROWS, "C": MAX_CLAUSE_ROWS, "S": MAX_SET_ROWS, "D": MAX_DEFINITIONS}
    tests_in_output = 0
    ended = False
    size = 0
    with open(path, "rb") as stream:
        while True:
            raw = stream.readline(MAX_LINE + 1)
            if not raw:
                break
            size += len(raw)
            if size > MAX_OUTPUT_BYTES:
                raise RecordError("the parser output exceeds its size limit")
            if len(raw) > MAX_LINE or not raw.endswith(b"\n"):
                raise RecordError("a parser output line is too long or unterminated")
            if ended:
                raise RecordError("the parser output continues after its end record")
            try:
                line = raw[:-1].decode("ascii")
            except UnicodeDecodeError:
                raise RecordError("the parser output is not ASCII") from None
            fields = line.split("\t")
            kind = fields[0]
            if kind in counts:
                counts[kind] += 1
                if counts[kind] > caps[kind]:
                    raise RecordError("the feed has more rows than the limit")
            if kind == "T" and len(fields) == 6:
                number = _number(fields[1])
                if number in SPECIAL_TESTS:
                    if number in specials or fields[2] != SPECIAL_TESTS[number] or any(fields[3:]):
                        raise RecordError("a special test is malformed")
                    specials.add(number)
                else:
                    if number != last_test:
                        tests_in_output += 1
                    last_test = _sequential(number, last_test, "test")
                if fields[2] not in KINDS:
                    raise RecordError("a test kind is not known")
                row, changed = _test_row(fields[2], fields[3], fields[4], fields[5])
                summary.rejected += changed
                yield ("T", number, *row)
            elif kind == "C" and len(fields) == 3:
                clause, test = _number(fields[1]), _number(fields[2])
                last_clause = _sequential(clause, last_clause, "clause")
                if not (test in specials or 2 <= test <= last_test):
                    raise RecordError("a clause names a test that was not written")
                yield ("C", clause, test)
            elif kind == "S" and len(fields) == 3:
                number, clause = _number(fields[1]), _number(fields[2])
                last_set = _sequential(number, last_set, "set")
                if not 1 <= clause <= last_clause:
                    raise RecordError("a set names a clause that was not written")
                yield ("S", number, clause)
            elif kind == "D" and len(fields) == 5:
                cve, label, number, package = fields[1], fields[2], _number(fields[3]), fields[4]
                if not 1 <= number <= last_set:
                    raise RecordError("a definition names a set that was not written")
                if not LABEL.fullmatch(label) or (package and not PACKAGE_NAME.fullmatch(package)):
                    raise RecordError("a definition field is malformed")
                if not CVE_ID.fullmatch(cve) or len(cve) > 32:
                    summary.rejected += 1
                    continue
                # The other parsers write the feed's own label, or (Windows) a level of ours.
                rating = severity(DEBIAN_URGENCY.get(label, "unknown")) if family == "debian" else severity(label)
                summary.definitions += 1
                yield ("D", summary.definitions, cve, rating, number, package)
            elif kind == "E" and len(fields) == 3:
                if _number(fields[1]) != counts["D"] or _number(fields[2]) != tests_in_output:
                    raise RecordError("the parser output does not match its end record")
                ended = True
            else:
                raise RecordError("a parser output line is malformed")
    if not ended:
        raise RecordError("the parser output ended early")
    summary.tests = tests_in_output
