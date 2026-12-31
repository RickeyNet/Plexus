"""Match one reported package inventory against a stored feed.

A stored feed is a set of tests (``feed_parser``), AND clauses of tests,
OR sets of clauses, and definitions (a CVE, a severity, a set). Matching
reads only what the inventory can touch, by index: the tests that name an
installed package plus the few kernel tests, then the clauses holding a
test that is not false, then the definitions whose set holds such a
clause. Every value is three-valued: true, false or undecided. A test the
server cannot decide (a construct the parser did not understand, a
version it cannot compare, a kernel condition on a machine class the
report does not give) is undecided, and a definition that is undecided
and not true is counted ``incomplete``, never left out silently.

A Windows server has no package list to match: its inventory is its
exact build (the reported ``kernel``, ``10.0.20348.2227``) and the numbers
of its installed updates, and the tests compare the build with the build
that fixes each vulnerability (``feed_parser``, the ``win_`` kinds). A
build Microsoft's data does not cover gives no result at all, and one
older than the stored months gives its findings and one more
``incomplete``.

Results are cached per feed version and inventory, so the page reads and
the scheduled alert evaluation of an unchanged host cost one feed status
read.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from routes.db import os_cves as store

from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations.os_cves.feeds import Feed
from netcontrol.integrations.os_cves.records import PACKAGE_NAME
from netcontrol.integrations.os_cves.versions import (
    DPKG_VERSION,
    PACMAN_VERSION,
    dpkg_compare,
    pacman_compare,
    windows_build,
)
from netcontrol.ubuntu_host_monitor import SEVERITIES, findings, severity

FALSE, UNDECIDED, TRUE = 0, 1, 2
# A feed older than this is never a clean result: the check answers error.
MAX_FEED_AGE = timedelta(days=3)
MAX_INVENTORY_ROWS = 50_000
KERNEL_RELEASE = re.compile(r"[A-Za-z0-9._+~-]{1,64}")
# The version part of a kernel release, as Canonical's OVAL captures it
# (feed_parser.KERNEL_CAPTURE, checked there to be exactly this).
_KERNEL_CAPTURE = re.compile(r"^([\d|\.]+-\d+)[-|\w]+$")
# One installed Windows update, as the agent reports it.
WINDOWS_UPDATE_ID = re.compile(r"KB([0-9]{4,9})")
_CACHE: BoundedDict = BoundedDict(512)


class InventoryError(ValueError):
    """The inventory cannot give a clean result (cut, or of the wrong manager)."""


@dataclass
class Inventory:
    binaries: dict[str, list[str]] = field(default_factory=dict)
    sources: dict[str, list[str]] = field(default_factory=dict)
    bad: int = 0
    digest: str = ""
    # Windows: the update revision of the build and the installed update numbers.
    revision: int = 0
    updates: frozenset[str] = frozenset()


def _windows_update(row: Any) -> str | None:
    if not isinstance(row, list) or len(row) != 1 or not isinstance(row[0], str):
        return None
    match = WINDOWS_UPDATE_ID.fullmatch(row[0])
    return match[1] if match else None


def _windows_inventory(packages: dict, feed: Feed, build: str | None) -> Inventory:
    """A Windows server: the exact build, in ``binaries`` under its family
    (the name the stored tests are read by), and the installed updates. No
    installed update is a list too; a build without its update revision
    cannot be judged."""
    rows, total = packages.get("rows"), packages.get("total")
    if packages.get("manager") != feed.manager:
        raise InventoryError("the inventory is of another package manager")
    if not isinstance(rows, list) or not isinstance(total, int) or isinstance(total, bool) or total > len(rows):
        raise InventoryError("the inventory is cut")
    try:
        family, revision = windows_build(build or "")
    except ValueError:
        raise InventoryError("the build is not exact") from None
    result = Inventory(binaries={family: [build or ""]}, revision=revision)
    updates = [_windows_update(row) for row in rows]
    result.bad = updates.count(None)
    result.updates = frozenset(update for update in updates if update)
    canonical = json.dumps([feed.family, build, sorted(result.updates), result.bad])
    result.digest = hashlib.sha256(canonical.encode()).hexdigest()
    return result


def inventory(packages: Any, feed: Feed, kernel: str | None = None) -> Inventory | None:
    """The checked inventory, ``None`` when there is none, or
    ``InventoryError`` when it cannot give a clean result."""
    if not isinstance(packages, dict) or packages.get("status") != "ok":
        return None
    if feed.manager == "windows":
        return _windows_inventory(packages, feed, kernel)
    rows, total = packages.get("rows"), packages.get("total")
    if not isinstance(rows, list) or not rows:
        return None
    if packages.get("manager") != feed.manager:
        raise InventoryError("the inventory is of another package manager")
    if not isinstance(total, int) or isinstance(total, bool) or total > len(rows) or len(rows) > MAX_INVENTORY_ROWS:
        raise InventoryError("the inventory is cut")
    result = Inventory()
    pattern = DPKG_VERSION if feed.manager == "dpkg" else PACMAN_VERSION
    width = 4 if feed.manager == "dpkg" else 2
    for row in rows:
        if not isinstance(row, list) or len(row) != width or not all(isinstance(v, str) for v in row):
            result.bad += 1
            continue
        name, version = row[0], row[1]
        source, source_version = (row[2], row[3]) if width == 4 else (name, version)
        if feed.family == "debian":
            name, version = source, source_version
        if not PACKAGE_NAME.fullmatch(name) or not pattern.fullmatch(version):
            result.bad += 1
            continue
        target = result.sources if feed.family == "debian" else result.binaries
        versions = target.setdefault(name, [])
        if version not in versions:
            versions.append(version)
    canonical = json.dumps([feed.key, sorted(result.binaries.items()), sorted(result.sources.items()), result.bad])
    result.digest = hashlib.sha256(canonical.encode()).hexdigest()
    return result


def _first_below(versions: Iterable[str], bound: str, compare) -> str | None | bool:
    """The first installed version (sorted) below ``bound``; ``None`` when
    none is; ``False`` when one cannot be compared."""
    undecided = False
    for version in sorted(versions):
        try:
            if compare(version, bound) < 0:
                return version
        except ValueError:
            undecided = True
    return False if undecided else None


def _windows_value(row: dict, inv: Inventory) -> tuple[int, dict | None]:
    """A ``win_`` test on a server of the test's build family."""
    kind, family, fixed, update = row["kind"], row["name"], row["version"], row["extra"]
    installed = inv.binaries.get(family)
    if not installed or kind == "win_floor":
        return FALSE, None
    if update and update in inv.updates:
        return FALSE, None  # the fix itself is installed
    if kind == "win_any":
        return TRUE, {"installed": installed[0], "fixed": None}
    if kind == "win_kb":
        return UNDECIDED, None
    try:
        below = inv.revision < windows_build(fixed)[1]
    except ValueError:
        return UNDECIDED, None
    if below:
        return TRUE, {"installed": installed[0], "fixed": fixed}
    # At or above the fix. A fix with a later alternative (a hotpatch beside
    # the cumulative update) is on another line of builds: only the later
    # build, or the update itself, shows the server has one of them.
    return (FALSE if kind == "win_lt" else UNDECIDED), None


def test_value(row: dict, inv: Inventory, kernel: str | None) -> tuple[int, dict | None]:
    """The value of one test row, and what matched (installed, fixed)."""
    kind, name, version, extra = row["kind"], row["name"], row["version"], row["extra"]
    if kind == "true":
        return TRUE, None
    if kind == "unknown":
        return UNDECIDED, None
    if kind.startswith("win_"):
        return _windows_value(row, inv)
    if kind in ("uname", "kernel_lt"):
        if kernel is None:
            return UNDECIDED, None
        if kind == "uname":
            flavours = "|".join(re.escape(f) for f in extra.split("|"))
            if not re.search(re.escape(version) + r"-\d+(?:" + flavours + ")", kernel):
                return FALSE, None
            # A condition on the machine class: the report does not give it.
            return (UNDECIDED if name else TRUE), None
        match = _KERNEL_CAPTURE.match(kernel)
        if match is None:
            return UNDECIDED, None
        try:
            below = dpkg_compare("0:" + match[1], version) < 0
        except ValueError:
            return UNDECIDED, None
        return (TRUE if below else FALSE), None
    installed = (inv.sources if kind.startswith("src_") else inv.binaries).get(name)
    if not installed:
        return FALSE, None
    if kind in ("dpkg_unknown", "src_unknown", "pacman_unknown"):
        return UNDECIDED, None
    if kind in ("dpkg_any", "src_any"):
        return TRUE, {"installed": sorted(installed)[0], "fixed": None}
    if kind in ("dpkg_lt", "src_lt"):
        found = _first_below(installed, version, dpkg_compare)
        if found is False:
            return UNDECIDED, None
        return (TRUE, {"installed": found, "fixed": version}) if found else (FALSE, None)
    if kind == "pacman_range":
        undecided = False
        for current in sorted(installed):
            try:
                if pacman_compare(current, version) >= 0 and (not extra or pacman_compare(current, extra) < 0):
                    return TRUE, {"installed": current, "fixed": extra or None}
            except ValueError:
                undecided = True
        return (UNDECIDED if undecided else FALSE), None
    return UNDECIDED, None


async def evaluate(feed: Feed, inv: Inventory, kernel: str | None) -> dict[str, Any] | None:
    """Findings of ``inv`` in the stored ``feed``: ``findings()`` plus
    ``incomplete``, or ``None`` when the feed cannot be about this host: it
    knows none of the installed Debian source packages, or (Windows) no
    build of the server's family."""
    names = sorted(inv.sources if feed.family == "debian" else inv.binaries)
    tests: dict[int, tuple[int, dict | None]] = {}
    known = False
    floors: list[int] = []
    for row in await store.tests_for(feed.key, names):
        known = known or bool(row["name"] and row["kind"].startswith("src_"))
        if row["kind"] == "win_floor":
            floors.append(windows_build(row["version"])[1])
        value, detail = test_value(row, inv, kernel)
        held = tests.get(row["test_no"], (FALSE, None))
        if value > held[0]:
            tests[row["test_no"]] = (value, detail)
    if feed.family == "debian" and not known:
        return None
    if feed.family == "windows" and not floors:
        return None
    # A build older than the stored months: its findings are those months' only.
    before = int(any(inv.revision < floor for floor in floors))
    live = [number for number, (value, _) in tests.items() if value > FALSE]
    members: dict[int, list[tuple[int, dict | None]]] = {}
    for clause, test in await store.clauses_with(feed.key, live):
        members.setdefault(clause, []).append(tests.get(test, (FALSE, None)))
    clauses: dict[int, tuple[int, dict | None]] = {
        clause: (min(value for value, _ in values), next((d for _, d in values if d), None))
        for clause, values in members.items()
    }
    live_clauses = [number for number, (value, _) in clauses.items() if value > FALSE]
    found: dict[tuple[str, str], dict] = {}
    undecided: set[tuple[str, str]] = set()
    by_definition: dict[int, tuple[int, dict]] = {}
    for row in await store.definitions_with(feed.key, live_clauses):
        value, detail = clauses[row["clause_no"]]
        best = by_definition.get(row["def_no"])
        if best is None or value > best[0]:
            by_definition[row["def_no"]] = (value, {**row, "detail": detail})
    for value, row in by_definition.values():
        key = (row["cve"], row["package"])
        if value == UNDECIDED:
            undecided.add(key)
            continue
        level = severity(row["severity"])
        current = found.get(key)
        if current is not None and SEVERITIES.index(current["severity"]) <= SEVERITIES.index(level):
            continue
        finding: dict[str, Any] = {"id": row["cve"], "severity": level}
        if row["package"]:
            detail = row["detail"] or {}
            finding.update(package=row["package"], installed=detail.get("installed"), fixed=detail.get("fixed"))
        found[key] = finding
    return {**findings(found.values()), "incomplete": len(undecided - found.keys()) + inv.bad + before}


def _fresh(fetched_at: str | None, now: datetime) -> bool:
    if not fetched_at:
        return False
    try:
        when = datetime.fromisoformat(fetched_at)
    except ValueError:
        return False
    return now - when <= MAX_FEED_AGE


async def assess_feed(feed: Feed, kernel: str, packages: Any, now: datetime | None = None) -> dict[str, Any]:
    """The ``assess`` answer for a host whose feed is ``feed`` and whose
    feed downloads are turned on."""
    try:
        inv = inventory(packages, feed, kernel.strip() if isinstance(kernel, str) else None)
    except InventoryError:
        return {"status": "error"}
    if inv is None:
        return {"status": "unavailable"}
    row = await store.get_feed(feed.key)
    if not row or not row.get("fetched_at") or not row.get("version"):
        return {"status": "unavailable"}
    if not _fresh(row["fetched_at"], now or datetime.now(UTC)):
        return {"status": "error"}
    release = kernel.strip() if isinstance(kernel, str) and KERNEL_RELEASE.fullmatch(kernel.strip()) else None
    key = (feed.key, row["version"], inv.digest, release)
    cached = _CACHE.get(key)
    if cached is None:
        result = await evaluate(feed, inv, release)
        if result is None:
            return {"status": "error"}
        cached = _CACHE[key] = result
    return {"status": "ok", **json.loads(json.dumps(cached)), "feed_fetched_at": row["fetched_at"]}
