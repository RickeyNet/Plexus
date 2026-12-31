"""Windows log events a server agent sent: which of them are new, and how they are stored.

A Windows agent whose own configuration names events of the System,
Application or Security log adds them to its health report
(``netcontrol.routes.server_agents.EventsCheck``): per log the record number
it read to (``last``), at most ``server_agent_protocol.MAX_EVENTS`` events,
oldest first, and how many more it left out (``dropped``).

``take`` decides what to store. The agent moves its own bookmark only after
Plexus accepted a report, so after a restart, or a report Plexus answered and
the agent did not hear, it sends the same events again. Plexus keeps, per
agent and log, the record number it has read to and the time of the newest
event it took (``server_agents.events_json``): an event at or below that
record is a repeat and is not stored again. A log that was cleared starts its
record numbers again; its report then reads to a lower record than the stored
one, and its events are taken by their time instead.

Each new event becomes one row of ``trap_syslog_events`` (Monitoring > Events)
of type ``syslog`` and transport ``agent``, with the text ``message`` builds,
and goes through the syslog alert rules (``netcontrol.syslog_rules``) as a
received message does: ``WinEvent-<log>[<event id>]`` is its program, so a
custom rule matches it by text or pattern. A report that left events out
stores one more row that says how many.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from netcontrol import server_agent_protocol as protocol

# The severities Monitoring > Events filters by; a Windows "Error" is a
# warning here, as a syslog error is (``metrics_engine._SYSLOG_SEVERITY``).
_SEVERITY = {"critical": "critical", "error": "warning", "warning": "warning", "audit_failure": "warning"}


def event_time(text: str) -> datetime:
    """The time an event was logged (``2026-01-03T11:59:58.123456Z``). ValueError when it is no date."""
    return datetime.fromisoformat(text)


def _clean(text: str) -> str:
    """One line of printable text: an event's description has line breaks and tabs."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def program(log: str, event_id: int | None = None) -> str:
    return f"WinEvent-{log}" + ("" if event_id is None else f"[{event_id}]")


def message(log: str, item: dict[str, Any]) -> str:
    """The stored text of one event, which the syslog rules match."""
    text = _clean(item["message"]) or "(no description)"
    return f"{program(log, item['id'])}: {_clean(item['provider'])}: {text} (logged {item['time']})"


def dropped_message(log: str, dropped: int) -> str:
    return (
        f"{program(log)}: {dropped} chosen event(s) were not sent: "
        f"the agent sends at most {protocol.MAX_EVENTS} of one log in a report"
    )


def take(cursor: dict[str, Any], logs: list[dict[str, Any]]) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """The events of a report that Plexus has not stored yet.

    ``cursor`` is the stored ``events_json`` (``{log: {"record", "time"}}``),
    ``logs`` the report's log sections. Returns the cursor to store and the
    new rows as ``(severity, message)``, oldest first per log, the note of
    dropped events after them. A log the agent could not read (``status``
    ``error``) keeps its cursor and gives no row.
    """
    after = dict(cursor)
    rows: list[tuple[str, str]] = []
    for section in logs:
        if section["status"] != "ok":
            continue
        log = section["log"]
        seen = cursor.get(log) or {}
        record = int(seen.get("record", -1))
        newest = str(seen.get("time") or "")
        items = section.get("items") or []
        if section["last"] < record:
            # The log was cleared and numbers its records again: only the time tells a new event.
            fresh = [item for item in items if not newest or event_time(item["time"]) > event_time(newest)]
        else:
            fresh = [item for item in items if item["record"] > record]
        if not fresh and section["last"] <= record:
            continue  # nothing new: a repeated report, or a quiet minute
        rows.extend((_SEVERITY.get(item["level"], "info"), message(log, item)) for item in fresh)
        if section.get("dropped"):
            rows.append(("warning", dropped_message(log, section["dropped"])))
        times = [event_time(item["time"]) for item in fresh]
        if newest:
            times.append(event_time(newest))
        after[log] = {"record": section["last"], "time": max(times).isoformat() if times else ""}
    return after, rows


def summary(events: dict[str, Any]) -> dict[str, Any]:
    """What the agent's stored health report keeps of its events: per log the
    state of the read, the record it read to, and how many it sent and left out."""
    return {
        "logs": [
            {key: section[key] for key in ("log", "status", "last", "dropped") if key in section}
            | ({"sent": len(section.get("items") or [])} if section["status"] == "ok" else {})
            for section in events["logs"]
        ]
    }
