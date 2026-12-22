"""The alert a stored syslog message or SNMP trap raised, and its decoded form.

Monitoring > Events lists the rows of ``trap_syslog_events``. A message or
trap of an inventory host that a syslog or trap rule matched raised (or
counted again on) a monitoring alert of ``alert_type`` ``syslog`` or
``trap`` under the rule's dedup key (``syslog_rules.dedup_key``: rule,
host, instance). The event row does not store that alert, so it is found
again here: the rules whose alerts were open on the event's host around
the time it arrived are evaluated on the event, and the alert with the
dedup key of a raise match whose open span (raised .. last seen) covers the
event's arrival is the one it raised.

``attach_alerts`` adds to each event ``in_inventory`` (its source is an
inventory host) and ``alert`` (``{id, rule_key, rule_name, rule_source,
severity, acknowledged}`` or None). It reads the alerts of the listed hosts
in one statement and evaluates only the rules those alerts name, so an
event list costs one query more however long it is.

``attach_security_alerts`` does the same for the security (IDS) events of
``routes.db.security_events``: an event of an inventory host at an alerting
severity counted on the alert of its source and signature.

``event_detail`` is one event with its decoded fields: for a syslog message
the priority's facility and severity, the tag, program and text the rule
engine parses (``syslog_rules.explain_message``), for a trap the trap name,
OID and named varbinds (``trap_rules.explain_trap``; an SNMPv3 trap or one
cut at 1000 bytes cannot be decoded again), the rules it raises or clears,
and its alert. A trap's ``raw_data`` (the datagram, community included) is
never returned.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol import syslog_rules as engine, trap_rules
from netcontrol.snmp_traps import NamedTrap, name_trap

LOGGER = logging.getLogger(__name__)

# The receiver stores an event before its batch is matched against the rules,
# so the alert's timestamps can trail the event's by the batch delay.
SLACK_SECONDS = 120

# RFC 5424 facility names, by code.
FACILITIES = (
    "kern",
    "user",
    "mail",
    "daemon",
    "auth",
    "syslog",
    "lpr",
    "news",
    "uucp",
    "cron",
    "authpriv",
    "ftp",
    "ntp",
    "audit",
    "alert",
    "clock",
    *(f"local{n}" for n in range(8)),
)

_STAMP = "%Y-%m-%d %H:%M:%S"
RULE_ALERT_TYPES = (engine.ALERT_TYPE, trap_rules.SOURCE)


def _when(value: object) -> datetime | None:
    """A stored timestamp as an aware UTC datetime (None when unreadable)."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def facility_name(code: object) -> str:
    """``local7`` for a stored facility code ``23``; the code itself when unknown."""
    text = str(code or "").strip()
    if text.isdigit() and int(text) < len(FACILITIES):
        return FACILITIES[int(text)]
    return text


def _stored_trap(event: dict) -> NamedTrap | None:
    trap = trap_rules.decode_stored_trap(event.get("raw_data"))
    return name_trap(trap) if trap is not None else None


def _parsed_forms(event: dict) -> list[tuple[str, Any]]:
    """What the rules of each source see of ``event``: ``(source, parsed)``.
    A trap is matched by the trap rules and, for a ``clogMessageGenerated``
    trap, its syslog line by the syslog rules."""
    if event.get("event_type") == "trap":
        named = _stored_trap(event)
        if named is None:
            return []
        forms: list[tuple[str, Any]] = [(trap_rules.SOURCE, named)]
        line = trap_rules.clog_syslog_line(named)
        if line is not None:
            forms.append((engine.ALERT_TYPE, engine.parse_syslog_message(line)))
        return forms
    return [(engine.ALERT_TYPE, engine.parse_syslog_message(str(event.get("message") or "")))]


def _alert_payload(alert: dict, rule: engine.Rule) -> dict:
    return {
        "id": int(alert["id"]),
        "rule_key": rule.key,
        "rule_name": rule.name,
        "rule_source": rule.source,
        "severity": alert.get("severity") or rule.severity,
        "acknowledged": bool(alert.get("acknowledged")),
    }


def _covers(alert: dict, at: datetime) -> bool:
    raised, seen = _when(alert.get("created_at")), _when(alert.get("last_seen_at"))
    if raised is None or seen is None:
        return False
    slack = timedelta(seconds=SLACK_SECONDS)
    return raised - slack <= at <= seen + slack


def _alert_of(event: dict, candidates: list[dict], rules: dict[str, engine.Rule]) -> dict | None:
    at = _when(event.get("received_at"))
    if at is None:
        return None
    host_id = int(event["host_id"])
    open_then = [a for a in candidates if _covers(a, at)]
    if not open_then:
        return None
    for source, parsed in _parsed_forms(event):
        for alert in open_then:
            rule = rules.get(str(alert.get("metric") or ""))
            if rule is None or rule.source != source:
                continue
            found = engine.evaluate_rule(rule, parsed)
            if not found or found["action"] != "raise":
                continue
            if engine.dedup_key(rule.key, host_id, found["instance"], rule.source) == alert.get("dedup_key"):
                return _alert_payload(alert, rule)
    return None


async def _rules_by_metric() -> dict[str, engine.Rule]:
    rules = [*await engine.get_rules(), *await trap_rules.get_rules()]
    return {rule.metric: rule for rule in rules}


async def attach_alerts(events: Iterable[dict]) -> list[dict]:
    """Add ``in_inventory`` and ``alert`` to each event (in place) and
    return them as a list. Never raises: a failure leaves ``alert`` None."""
    rows = list(events)
    for row in rows:
        row["in_inventory"] = row.get("host_id") is not None
        row["alert"] = None
    hosted = [r for r in rows if r["in_inventory"] and r.get("event_type") in ("syslog", "trap")]
    stamps = [t for t in (_when(r.get("received_at")) for r in hosted) if t is not None]
    if not stamps:
        return rows
    slack = timedelta(seconds=SLACK_SECONDS)
    try:
        alerts = await db.list_event_rule_alerts(
            RULE_ALERT_TYPES,
            (min(stamps) - slack).strftime(_STAMP),
            (max(stamps) + slack).strftime(_STAMP),
            host_ids={int(r["host_id"]) for r in hosted},
        )
        if not alerts:
            return rows
        by_host: dict[int, list[dict]] = {}
        for alert in alerts:
            by_host.setdefault(int(alert["host_id"]), []).append(alert)
        rules = await _rules_by_metric()
        for row in hosted:
            candidates = by_host.get(int(row["host_id"]))
            if candidates:
                row["alert"] = _alert_of(row, candidates, rules)
    except Exception:
        LOGGER.exception("event alerts: could not match the events to their alerts")
    return rows


async def event_detail(event: dict) -> dict:
    """One stored event (``db.get_event_with_host``) with its decoded fields,
    the rules it raises or clears and the alert it raised."""
    await attach_alerts([event])
    out = {k: v for k, v in event.items() if k != "raw_data"}
    out["facility_name"] = facility_name(event.get("facility"))
    decoded: dict | None
    if event.get("event_type") == "trap":
        named = _stored_trap(event)
        decoded = await trap_rules.explain_trap(named) if named is not None else None
    else:
        decoded = await engine.explain_message(str(event.get("message") or ""))
        out["raw"] = str(event.get("raw_data") or "")
    out["decoded"] = decoded
    return out


async def attach_security_alerts(events: Iterable[dict], readable: frozenset[int] | None = None) -> list[dict]:
    """Add ``in_inventory`` and ``alert`` to each security event
    (``routes.db.security_events`` rows, in place) and return them as a
    list. An event at an alerting severity of an inventory host counted on
    the monitoring alert of its source and signature
    (``security_events.dedup_key``) that was open when it was received;
    ``alert.rule_name`` names that alerting (``IDS alert per signature``).
    Another device's alert went to the notification channels only, so it
    has none here. The key is the source's, not the device's, so an event
    can count on an alert another device of the source raised: with
    ``readable`` (the hosts the caller reads; None: every host) an alert of
    a host outside them is left out. Never raises."""
    from netcontrol.routes import security_events as sec

    rows = list(events)
    for row in rows:
        row["in_inventory"] = row.get("host_id") is not None
        row["alert"] = None
    keyed: list[tuple[dict, str, datetime]] = []
    for row in rows:
        at = _when(row.get("received_at"))
        if not row["in_inventory"] or at is None or row.get("severity") not in sec.ALERT_SEVERITIES:
            continue
        if row.get("signature_id") is None:
            continue
        key = sec.dedup_key(str(row.get("provider") or ""), int(row["org_ref"]), str(row["kind"]), row["signature_id"])
        keyed.append((row, key, at))
    if not keyed:
        return rows
    slack = timedelta(seconds=SLACK_SECONDS)
    try:
        alerts = await db.list_event_rule_alerts(
            (sec.ALERT_TYPE,),
            (min(at for _r, _k, at in keyed) - slack).strftime(_STAMP),
            (max(at for _r, _k, at in keyed) + slack).strftime(_STAMP),
            dedup_keys={key for _r, key, _at in keyed},
        )
        by_key: dict[str, list[dict]] = {}
        for alert in alerts:
            by_key.setdefault(str(alert["dedup_key"]), []).append(alert)
        for row, key, at in keyed:
            open_then = [
                a
                for a in by_key.get(key, [])
                if _covers(a, at)
                and (readable is None or (a.get("host_id") is not None and int(a["host_id"]) in readable))
            ]
            if open_then:
                alert = open_then[0]
                kind = str(row["kind"])
                row["alert"] = {
                    "id": int(alert["id"]),
                    "rule_key": sec.metric_of(kind),
                    "rule_name": f"{sec.KIND_LABELS.get(kind, kind)} per signature",
                    "rule_source": sec.ALERT_TYPE,
                    "severity": alert.get("severity") or row.get("severity"),
                    "acknowledged": bool(alert.get("acknowledged")),
                }
    except Exception:
        LOGGER.exception("event alerts: could not match the security events to their alerts")
    return rows
