"""Correlation rules: alert A and alert B, raised within N minutes of each
other on the same device, on linked devices or at the same site, belong in
one incident with a title the user chose.

``clean_rule`` checks and tidies a rule before it is stored;
``partner_names`` says what a new alert has to be paired with; ``replay``
plays a rule over past alerts and says what it would have grouped. Pure (no
I/O). Storing: ``routes/db/correlation_rules.py``; grouping new alerts:
``netcontrol/incidents.py``; the API:
``netcontrol/routes/correlation_rules.py``.

``replay`` follows the live grouping (``routes/db/incidents.py``
``_rule_partners``): change both together. It plays the one rule on its own,
with today's links and sites.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from routes.database import CORRELATION_RELATIONS

from netcontrol.flapping import parse_time
from netcontrol.routes.state import ALERT_SEVERITY_RANK
from netcontrol.running_checks import clean_alert_names

MAX_TITLE = 200
MAX_WINDOW_MINUTES = 1440
# Every new alert is checked against each rule that is on.
MAX_RULES = 100


def clean_rule(values: Mapping[str, Any]) -> dict[str, Any]:
    """``values`` as a rule stores them (``title``, ``alert_a``, ``alert_b``,
    ``relation``, ``window_minutes``); ``ValueError``, with a message for the
    user, when no rule can be made of them."""
    title = " ".join(str(values.get("title") or "").split())
    if not title:
        raise ValueError("Give the incident a title")
    if len(title) > MAX_TITLE:
        raise ValueError(f"The title can have at most {MAX_TITLE} characters")
    clean: dict[str, Any] = {"title": title}
    for key, label in (("alert_a", "first"), ("alert_b", "second")):
        names = clean_alert_names([str(values.get(key) or "")])
        if not names:
            raise ValueError(f"Name the {label} alert: its metric, its type or its alert rule")
        clean[key] = names[0]
    relation = str(values.get("relation") or "")
    if relation not in CORRELATION_RELATIONS:
        raise ValueError(f"relation must be one of: {', '.join(CORRELATION_RELATIONS)}")
    window = int(values.get("window_minutes") or 0)
    if not 1 <= window <= MAX_WINDOW_MINUTES:
        raise ValueError(f"window_minutes must be 1 to {MAX_WINDOW_MINUTES}")
    return {**clean, "relation": relation, "window_minutes": window}


def partner_names(rule: Mapping[str, Any], names: Collection[str]) -> set[str]:
    """What the other alert has to go by for one that goes by ``names``
    (lower case): alert B for alert A and the other way round, both when it
    is both, nothing when it is neither."""
    a, b = str(rule["alert_a"]).lower(), str(rule["alert_b"]).lower()
    return ({b} if a in names else set()) | ({a} if b in names else set())


@dataclass
class _Group:
    opened_at: str
    alerts: list[_Raised] = field(default_factory=list)
    # When its last alert was resolved; None with ``lasting``: one never was.
    ended: datetime | None = None
    lasting: bool = False

    def add(self, one: _Raised) -> None:
        one.group = self
        self.alerts.append(one)
        if one.ended is None:
            self.lasting = True
        elif self.ended is None or one.ended > self.ended:
            self.ended = one.ended

    def open_at(self, moment: datetime) -> bool:
        """Whether one of its alerts is not resolved yet at ``moment``."""
        return self.lasting or (self.ended is not None and self.ended > moment)


@dataclass
class _Raised:
    row: Mapping[str, Any]
    at: datetime
    ended: datetime | None
    names: set[str]
    group: _Group | None = None


def _names(row: Mapping[str, Any]) -> set[str]:
    named = (row.get("metric"), row.get("alert_type"), " ".join(str(row.get("rule_name") or "").split()))
    return {str(name).lower() for name in named if name}


def _worst(rows: Iterable[Mapping[str, Any]]) -> str:
    severities = [str(row.get("severity") or "warning") for row in rows]
    return max(severities, key=lambda severity: ALERT_SEVERITY_RANK.get(severity, 1))


def replay(
    rule: Mapping[str, Any], alerts: Iterable[Mapping[str, Any]], neighbors: Mapping[int, Collection[int]]
) -> dict[str, Any]:
    """The incidents ``rule`` would have made of past ``alerts``
    (``db.list_correlation_rule_alerts``), newest first. ``neighbors``: the
    hosts linked to each host.

    Returns ``alerts_a`` and ``alerts_b`` (how many alerts go by each name),
    ``alert_count`` (how many would have been grouped) and ``groups``, each
    ``{"opened_at", "severity", "hosts", "alerts": [row, ...]}``."""
    window = timedelta(minutes=int(rule["window_minutes"]))
    relation = str(rule["relation"])
    by_site = relation == "same_site"
    raised = []
    for row in alerts:
        at = parse_time(row.get("created_at"))
        if at is not None and row.get("host_id") is not None:
            ended = parse_time(row["ended_at"]) if row.get("ended_at") else None
            raised.append(_Raised(row, at, ended, _names(row)))
    raised.sort(key=lambda one: (one.at, int(one.row["id"])))

    # The alerts so far by where they are (device or site), oldest first.
    seen: dict[int, list[_Raised]] = {}
    groups: list[_Group] = []
    for one in raised:
        wanted = partner_names(rule, one.names)
        place = one.row.get("site_id") if by_site else one.row["host_id"]
        if not wanted or place is None:
            continue
        place = int(place)
        partners: list[_Raised] = []
        for near in neighbors.get(place, ()) if relation == "linked_devices" else (place,):
            for other in reversed(seen.get(near, [])):
                if one.at - other.at > window:
                    break
                if wanted & other.names and (other.group is None or other.group.open_at(one.at)):
                    partners.append(other)
        seen.setdefault(place, []).append(one)
        if not partners:
            continue
        partners.sort(key=lambda other: int(other.row["id"]), reverse=True)
        group = next((other.group for other in partners if other.group is not None), None)
        if group is None:
            group = _Group(opened_at=str(one.row["created_at"]))
            groups.append(group)
        for member in (one, *partners):
            if member.group is None:
                group.add(member)

    a, b = str(rule["alert_a"]).lower(), str(rule["alert_b"]).lower()
    found: list[dict[str, Any]] = []
    for group in reversed(groups):
        rows = [member.row for member in sorted(group.alerts, key=lambda member: (member.at, int(member.row["id"])))]
        found.append(
            {
                "opened_at": group.opened_at,
                "severity": _worst(rows),
                "hosts": len({int(row["host_id"]) for row in rows}),
                "alerts": rows,
            }
        )
    return {
        "alerts_a": sum(1 for one in raised if a in one.names),
        "alerts_b": sum(1 for one in raised if b in one.names),
        "alert_count": sum(len(group["alerts"]) for group in found),
        "groups": found,
    }
