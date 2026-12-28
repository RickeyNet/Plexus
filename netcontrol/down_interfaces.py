"""The down interfaces of every device in one list, and setting many at once.

The rows come from each polled host's newest poll
(``db.list_down_interface_rows``), classified with the port memory
(``netcontrol.port_links``) and the critical interfaces. A choice applies from
the host's next poll, so the list reads the stored choices itself: an
interface just set to never monitored is in the ``never`` view at once, and
one set back is in the main view again.

Each row has one ``kind``: ``critical``, else ``network`` (a link between
network devices, a port-channel or a member of one), ``end_device`` or
``unclassified``. ``counted`` says whether the interface down alert scope
counts it (the Dashboard's and Alerts > Right now's number).

Setting a choice returns, per interface changed, what it was before and after
(``monitored`` and the critical flags), which ``undo_changes`` takes back.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

import routes.database as db

from netcontrol import interface_choices, interface_rules, port_links

KINDS: Final = ("network", "end_device", "unclassified", "critical")
SHOW_MONITORED: Final = "monitored"
SHOW_NEVER: Final = "never"
ACTION_NEVER: Final = "never"
ACTION_RULES: Final = "rules"
ACTION_CRITICAL: Final = "critical"
ACTION_ALWAYS: Final = "always"
MAX_CHANGES: Final = 20_000


@dataclass(frozen=True)
class Filters:
    q: str = ""
    kind: str | None = None
    counted: bool = False
    show: str = SHOW_MONITORED


def _kind(verdict: port_links.Verdict) -> str:
    if verdict.reason == port_links.CRITICAL:
        return "critical"
    if verdict.counts:
        return "network"
    return "end_device" if verdict.reason == port_links.END_DEVICE else "unclassified"


def _monitored(stored: Mapping[str, Any] | None) -> bool | None:
    value = stored.get("monitored") if stored else None
    return None if value is None else bool(value)


async def list_rows(
    filters: Filters,
    *,
    alert_scope: str,
    critical: Mapping[int, interface_rules.CriticalSet],
    group_id: int | None = None,
    group_ids: Any = None,
) -> list[dict]:
    """Every row matching ``filters``, by device name and ifIndex.
    ``group_ids``: the caller's readable groups (None: all)."""
    found = await db.list_down_interface_rows(group_id, group_ids)
    if not found:
        return []
    settings = await db.get_all_interface_settings()
    index = await port_links.load()
    needle = filters.q.strip().lower()
    rows: list[dict] = []
    seen: set[tuple[int, str]] = set()
    for raw in found:
        host_id = int(raw["host_id"])
        name = str(raw.get("if_name") or "")
        if not name or (host_id, name) in seen:
            continue
        seen.add((host_id, name))
        alias = str(raw.get("alias") or "")
        monitored = _monitored(settings.get(host_id, {}).get(name))
        never = monitored is False
        if never != (filters.show == SHOW_NEVER):
            continue
        if raw["skipped"] and monitored is None:
            # Set back to the rules since the last poll; they may still leave it out.
            iface = {"name": name, "alias": alias, "if_type": raw.get("if_type")}
            if interface_choices.rule_skips(iface):
                continue
        hostname = str(raw.get("hostname") or "")
        if needle and not any(needle in text.lower() for text in (hostname, name, alias)):
            continue
        crit = critical.get(host_id)
        verdict = index.verdict(host_id, name, crit)
        kind = _kind(verdict)
        if filters.kind and kind != filters.kind:
            continue
        if alert_scope == interface_rules.SCOPE_CRITICAL:
            counted = kind == "critical"
        elif alert_scope == interface_rules.SCOPE_NETWORK_LINKS:
            counted = verdict.counts
        else:
            counted = True
        if filters.counted and not counted:
            continue
        rows.append(
            {
                "host_id": host_id,
                "hostname": hostname,
                "group_id": raw.get("group_id"),
                "group_name": raw.get("group_name"),
                "if_index": raw.get("if_index"),
                "if_name": name,
                "alias": alias,
                "kind": kind,
                "neighbor": verdict.neighbor,
                "counted": counted,
                "never_monitored": never,
                "flagged": bool(_flags_of(crit, name)),
            }
        )
    return rows


async def add_since(rows: list[dict]) -> None:
    """Give each row ``since``, when it went down (None: not known). Never
    known for a never monitored one: the polls that leave it out record no
    transition, so it may have come up and gone down since the last one."""
    since = await db.get_interface_down_since(row["host_id"] for row in rows if not row["never_monitored"])
    for row in rows:
        key = (row["host_id"], str(row.get("if_index") or ""))
        row["since"] = None if row["never_monitored"] else since.get(key)


def _flags_of(critical: interface_rules.CriticalSet | None, if_name: str) -> list[str]:
    """The flagged names that stand for this interface, however spelled."""
    if critical is None:
        return []
    key = interface_rules.normalize_interface_name(if_name)
    return sorted(n for n in critical.manual if interface_rules.normalize_interface_name(n) == key)


async def _current() -> tuple[dict, dict[int, interface_rules.CriticalSet]]:
    settings = await db.get_all_interface_settings()
    return settings, interface_rules.build_critical_sets(await db.list_critical_interfaces())


def _change(host_id: int, name: str, before: dict, after: dict) -> tuple[dict, dict]:
    """The write and the undo entry of one interface."""
    write = {
        "host_id": host_id,
        "if_name": name,
        "monitored": after["monitored"],
        "add_flags": [n for n in after["flags"] if n not in before["flags"]],
        "remove_flags": [n for n in before["flags"] if n not in after["flags"]],
    }
    return write, {"host_id": host_id, "if_name": name, "before": before, "after": after}


def _check_flag_limit(writes: list[dict], critical: Mapping[int, interface_rules.CriticalSet]) -> None:
    totals: dict[int, int] = {}
    for write in writes:
        host_id = write["host_id"]
        if host_id not in totals:
            totals[host_id] = len(critical[host_id].manual) if host_id in critical else 0
        totals[host_id] += len(write["add_flags"]) - len(write["remove_flags"])
    added = {w["host_id"] for w in writes if w["add_flags"]}
    if any(totals[h] > interface_rules.MAX_CRITICAL_PER_HOST for h in added):
        raise ValueError(f"A device can have at most {interface_rules.MAX_CRITICAL_PER_HOST} critical interfaces")


async def set_choice(action: str, targets: list[tuple[int, str]], *, updated_by: str) -> list[dict]:
    """Set ``action`` on each ``(host_id, if_name)`` and return the undo
    entries of those it changed. ValueError when a device would have too
    many critical interfaces (nothing is written)."""
    settings, critical = await _current()
    writes: list[dict] = []
    undo: list[dict] = []
    for host_id, name in dict.fromkeys(targets):
        monitored = _monitored(settings.get(host_id, {}).get(name))
        before = {"monitored": monitored, "flags": _flags_of(critical.get(host_id), name)}
        if action == ACTION_NEVER:
            # A flag would still alert when the interface leaves the table.
            after = {"monitored": False, "flags": []}
        elif action == ACTION_RULES:
            after = {"monitored": None, "flags": []}
        elif action == ACTION_ALWAYS:
            after = {"monitored": True, "flags": before["flags"]}
        else:
            # A flagged interface the rules left out would alert as missing.
            keep = None if monitored is None else True
            after = {"monitored": keep, "flags": before["flags"] or [name]}
        if after != before:
            write, entry = _change(host_id, name, before, after)
            writes.append(write)
            undo.append(entry)
    _check_flag_limit(writes, critical)
    await db.apply_interface_choices(writes, updated_by=updated_by)
    return undo


async def undo_changes(entries: list[dict], *, updated_by: str) -> tuple[int, int]:
    """Put back what ``set_choice`` changed, where the interface is still as
    that change left it; one changed again since is left alone. Returns how
    many were put back and how many left."""
    settings, critical = await _current()
    writes: list[dict] = []
    left = 0
    for entry in entries:
        host_id, name = int(entry["host_id"]), str(entry["if_name"])
        now = {
            "monitored": _monitored(settings.get(host_id, {}).get(name)),
            "flags": _flags_of(critical.get(host_id), name),
        }
        after = {"monitored": entry["after"]["monitored"], "flags": sorted(entry["after"]["flags"])}
        if now != after:
            left += 1
            continue
        key = interface_rules.normalize_interface_name(name)
        flags = [n for n in entry["before"]["flags"] if interface_rules.normalize_interface_name(n) == key]
        write, _ = _change(host_id, name, now, {"monitored": entry["before"]["monitored"], "flags": flags})
        writes.append(write)
    _check_flag_limit(writes, critical)
    await db.apply_interface_choices(writes, updated_by=updated_by)
    return len(writes), left
