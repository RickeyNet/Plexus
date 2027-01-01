"""Host health: what state an inventory host is in, and why.

The one answer behind ``GET /api/monitoring/hosts/{host_id}/health``, the
``health`` summary on each row of ``GET /api/monitoring/polls`` and of the
Dashboard's ``device_health``, and the ``reason`` of each alert of
``GET /api/monitoring/alerts`` (docs/monitoring.md, "Health reasons").

A host's **reasons** are its open problems, worst first:

- ``host_down`` (a root cause) or ``host_unreachable`` (behind the named
  down hosts): the reachability evaluation of the monitoring module
  (``annotate_host_reachability`` over ``netcontrol.host_reachability``);
- ``vendor``: a UPS, NAS or Cato Socket state in fault, judged from its
  stored state by the vendor's own alert checks;
- ``interface_down``: a critical interface the newest poll reads down
  (``netcontrol.interface_rules``), or its open alert;
- ``alert``: any other open monitoring alert, with its measured value,
  threshold, rule and start (a failed running state check is one, its
  subject the check);
- ``sla_missed``: an SLA target at warning level or breached;
- ``certificate``: a certificate on the host expiring, critical or expired;
- ``probe``: a synthetic probe of the host that is down or over its latency
  or certificate limit;
- ``service``: a service down or degraded that the host (one of its
  interfaces, one of its probes) is a member of.

A reason that has an open alert carries its facts (``alert_id``, metric,
value, threshold, rule, acknowledged); an open alert of a thing that has its
own reason kind (the host down alert, a probe's, a certificate's, an SLA
target's, a vendor state's, a critical interface's) is merged into it, so
each problem is listed once. Every reason has the same keys (``reason_fields``);
``subject`` names what is behind it (``{"type", "id", "name"}``).

The **state**: ``down``, ``unreachable``, else ``critical`` or ``warning``
by the worst reason, else ``ok`` (an ``info`` reason is listed and leaves
the host ``ok``). With it: the open alert counts (unacknowledged and
acknowledged-but-held, as the topology status overlay counts them), the
suppressions and the maintenance windows that cover the host.

Nothing is evaluated a second way: reachability, critical interfaces,
suppression matching and maintenance come from the monitoring module and
``netcontrol.routes.topology_monitoring`` (the status overlay). The reads are
a fixed handful of set-based queries for any number of hosts
(``health_for_hosts``), never one per host.

Scope: the caller's readable hosts (``readable``, None for every host). A
host outside them gets no health; the names of hosts behind which a host is
unreachable are those of the caller's groups only (``annotate_host_reachability``),
and a service is a reason only when the caller may read the service
(``netcontrol.routes.services.service_readable``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol import (
    alert_guidance,
    cert_inventory as ci,
    host_reachability,
    interface_rules,
    power_units,
    running_checks,
    synthetic_probes as probes,
)
from netcontrol.integrations.apc import snmp as apc_snmp
from netcontrol.integrations.availability import CERTIFICATE_TIER_SEVERITY
from netcontrol.integrations.cato import snmp as cato_snmp
from netcontrol.integrations.synology import snmp as synology_snmp
from netcontrol.routes.monitoring import annotate_host_reachability, critical_interface_sets
from netcontrol.routes.services import service_readable
from netcontrol.routes.topology_monitoring import (
    SEVERITY_RANK,
    active_windows,
    add_alert_counts,
    interface_of_alert,
    maintenance_of,
    suppression_of,
)
from netcontrol.service_status import parse_utc

# The reason kinds, in the order they are listed at one severity.
KINDS: tuple[str, ...] = (
    "host_down",
    "host_unreachable",
    "vendor",
    "interface_down",
    "alert",
    "sla_missed",
    "certificate",
    "probe",
    "service",
)
_KIND_RANK = {kind: index for index, kind in enumerate(KINDS)}
_REACHABILITY_KINDS = frozenset({"host_down", "host_unreachable"})
# The host states, worst first.
STATES: tuple[str, ...] = ("down", "unreachable", "critical", "warning", "ok")

# The vendor states with their alert checks: (host_vendor_status kind, the
# checks of a stored state, the alert metrics the checks raise).
_VENDOR_CHECKS = (
    (apc_snmp.STATUS_KIND, power_units.alert_checks, (*power_units.ALERT_METRICS, apc_snmp.ALERT_COMMUNICATION)),
    (synology_snmp.STATUS_KIND, synology_snmp.alert_checks, synology_snmp.ALERT_METRICS),
    (cato_snmp.STATUS_KIND, cato_snmp.alert_checks, (cato_snmp.ALERT_WAN_DOWN,)),
)
VENDOR_METRICS: frozenset[str] = frozenset(m for _kind, _checks, metrics in _VENDOR_CHECKS for m in metrics)
_SLA_ALERT_TYPE = "sla_breach"
# The probe states that are a reason, and the probe alert flags.
_PROBE_FLAGS = (("alert_down", "down"), ("alert_latency", "latency"), ("alert_cert", "cert"))
# The service states that are a reason, and their severity.
_SERVICE_SEVERITY = {"down": "critical", "degraded": "warning"}
_SLA_SEVERITY = {"breach": "critical", "warn": "warning"}
# A host list longer than this is read for every host and filtered here
# (one statement either way; no IN list of thousands of values).
_ID_LIST_MAX = 1000


def reason_fields() -> dict[str, Any]:
    """The keys every reason has, empty."""
    return {
        "kind": "alert",
        "severity": "info",
        "since": None,
        "message": "",
        "subject": None,
        "alert_id": None,
        "alert_type": "",
        "metric": "",
        "value": None,
        "threshold": None,
        "rule_id": None,
        "rule_name": "",
        "acknowledged": False,
    }


def _text_time(value: Any) -> str | None:
    """A stored time as ISO text (None: none)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _id_after(prefix: str, dedup_key: str) -> int | None:
    """The id in ``<prefix>:<id>:...`` (a probe's, a certificate's, an SLA
    target's alert key), else None."""
    head, _, rest = dedup_key.partition(":")
    ident = rest.partition(":")[0]
    return int(ident) if head == prefix and ident.isdigit() else None


def alert_subject(alert: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """The reason kind of an alert row and what is behind it (from its
    metric, type and dedup key): ``("interface_down", {"type":
    "interface", "name": ...})``, ``("probe", {"type": "probe", "id": 3})``,
    ``("alert", None)``..."""
    metric = str(alert.get("metric") or "")
    alert_type = str(alert.get("alert_type") or "")
    key = str(alert.get("dedup_key") or "")
    if metric == host_reachability.METRIC_DOWN:
        return "host_down", None
    if metric == host_reachability.METRIC_UNREACHABLE:
        return "host_unreachable", None
    port = interface_of_alert(key)
    if port is not None:
        kind = "interface_down" if metric == interface_rules.CRITICAL_DOWN_METRIC else "alert"
        return kind, {"type": "interface", "id": None, "name": port[1]}
    if metric in VENDOR_METRICS:
        name = key.partition(":")[2] if metric == cato_snmp.ALERT_WAN_DOWN else metric
        return "vendor", {"type": "vendor", "id": None, "name": name}
    if alert_type == _SLA_ALERT_TYPE and (target := _id_after("sla", key)) is not None:
        return "sla_missed", {"type": "sla_target", "id": target, "name": ""}
    if alert_type == ci.ALERT_TYPE and (cert := _id_after("tlscert", key)) is not None:
        # The expiry alert is the certificate's reason; a weak key or a
        # replaced certificate is an alert about it.
        kind = "certificate" if ":expiry:" in key else "alert"
        return kind, {"type": "certificate", "id": cert, "name": ""}
    if alert_type == probes.ALERT_TYPE and (probe := _id_after("probe", key)) is not None:
        return "probe", {"type": "probe", "id": probe, "name": ""}
    if (check := running_checks.check_id_of_alert(alert)) is not None:
        return "alert", {"type": "running_check", "id": check, "name": ""}
    return "alert", None


def _alert_facts(alert: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "alert_id": alert.get("id"),
        "alert_type": str(alert.get("alert_type") or ""),
        "metric": str(alert.get("metric") or ""),
        "value": _number(alert.get("value")),
        "threshold": _number(alert.get("threshold")),
        "rule_id": alert.get("rule_id"),
        "rule_name": str(alert.get("rule_name") or ""),
        "acknowledged": bool(alert.get("acknowledged")),
    }


def alert_reason(alert: Mapping[str, Any]) -> dict[str, Any]:
    """The reason one alert row stands for: the facts of its reason line
    (what was measured, against what, since when, what raised it)."""
    kind, subject = alert_subject(alert)
    return {
        **reason_fields(),
        "kind": kind,
        "severity": str(alert.get("severity") or "info"),
        "since": _text_time(alert.get("created_at")),
        "message": str(alert.get("message") or ""),
        "subject": subject,
        **_alert_facts(alert),
    }


def _reason_key(reason: Mapping[str, Any]) -> tuple:
    subject = reason.get("subject") or {}
    # A thing with an id is that id (an alert names it by id only); an
    # interface or a vendor condition is its name.
    name = "" if subject.get("id") is not None else _norm(subject.get("name"))
    return (reason["kind"], subject.get("type"), subject.get("id"), name)


def _norm(name: Any) -> str:
    return interface_rules.normalize_interface_name(str(name or "")) if name else ""


def _merge_alert(reasons: dict[tuple, dict[str, Any]], alert: Mapping[str, Any]) -> None:
    """Add an open alert to a host's reasons: onto the reason of the same
    thing when there is one (its facts, its start when the reason has none,
    the worse severity), else as a reason of its own."""
    found = alert_reason(alert)
    key = _reason_key(found)
    if found["kind"] in _REACHABILITY_KINDS:
        key = (found["kind"], None, None, "")
    reason = reasons.get(key)
    if reason is None:
        reasons[key] = found
        return
    if reason.get("alert_id") is not None:
        # A second alert of the same thing (a probe's down and latency):
        # listed on its own.
        reasons[(*key, found["alert_id"])] = found
        return
    reason.update(_alert_facts(alert))
    reason["since"] = reason.get("since") or found["since"]
    reason["message"] = reason.get("message") or found["message"]
    if SEVERITY_RANK.get(found["severity"], 99) < SEVERITY_RANK.get(reason["severity"], 99):
        reason["severity"] = found["severity"]


def _order(reason: Mapping[str, Any]) -> tuple:
    subject = reason.get("subject") or {}
    return (
        reason["kind"] not in _REACHABILITY_KINDS,
        SEVERITY_RANK.get(str(reason.get("severity")), 99),
        _KIND_RANK.get(str(reason["kind"]), 99),
        str(reason.get("since") or ""),
        str(subject.get("name") or ""),
    )


def state_of(reachability: str, reasons: Iterable[Mapping[str, Any]]) -> str:
    """The host state from its reachability and its reasons."""
    if reachability in ("down", "unreachable"):
        return reachability
    worst = min((SEVERITY_RANK.get(str(r.get("severity")), 99) for r in reasons), default=99)
    if worst == SEVERITY_RANK["critical"]:
        return "critical"
    if worst == SEVERITY_RANK["warning"]:
        return "warning"
    return "ok"


# ── The reasons of one host from the rows read for every host ────────────────


def _reachability_reason(row: Mapping[str, Any]) -> dict[str, Any] | None:
    reach = str(row.get("reachability") or "")
    if reach == "down":
        return {
            **reason_fields(),
            "kind": "host_down",
            "severity": "critical",
            "since": _text_time(row.get("down_since")),
            "message": "Host is down",
        }
    if reach == "unreachable":
        behind = [str(n) for n in row.get("unreachable_behind") or [] if n]
        return {
            **reason_fields(),
            "kind": "host_unreachable",
            "severity": "info",
            "since": _text_time(row.get("down_since")),
            "message": "Unreachable behind " + (", ".join(behind) if behind else "a down host"),
            "behind": behind,
        }
    return None


def _vendor_reasons(status_row: Mapping[str, Any]) -> list[dict[str, Any]]:
    kind = str(status_row.get("kind") or "")
    for status_kind, checks_of, _metrics in _VENDOR_CHECKS:
        if kind != status_kind:
            continue
        return [
            {
                **reason_fields(),
                "kind": "vendor",
                "severity": str(check.get("severity") or "warning"),
                "message": str(check.get("message") or ""),
                "subject": {
                    "type": "vendor",
                    "id": None,
                    "name": f"{check['metric']}:{check['instance']}" if "instance" in check else check["metric"],
                },
                "alert_type": str(check.get("alert_type") or ""),
                "metric": str(check.get("metric") or ""),
                "value": _number(check.get("value")),
                "threshold": _number(check.get("threshold")),
                "vendor": kind,
                "polled_at": _text_time(status_row.get("polled_at")),
            }
            for check in checks_of(dict(status_row.get("status") or {}))
        ]
    return []


def _interface_reason(if_name: str) -> dict[str, Any]:
    return {
        **reason_fields(),
        "kind": "interface_down",
        "severity": interface_rules.CRITICAL_DOWN_SEVERITY,
        "message": f"Critical interface {if_name} is down",
        "subject": {"type": "interface", "id": None, "name": if_name},
        "metric": interface_rules.CRITICAL_DOWN_METRIC,
    }


def _sla_reason(row: Mapping[str, Any]) -> dict[str, Any]:
    status = str(row.get("status") or "")
    breach = status == "breach"
    return {
        **reason_fields(),
        "kind": "sla_missed",
        "severity": _SLA_SEVERITY.get(status, "warning"),
        "since": _text_time(row.get("status_since")) or _text_time(row.get("evaluated_at")),
        "message": f"SLA target {row.get('target_name') or row.get('target_id')} "
        + ("breached" if breach else "at warning level"),
        "subject": {"type": "sla_target", "id": int(row["target_id"]), "name": str(row.get("target_name") or "")},
        "alert_type": _SLA_ALERT_TYPE,
        "metric": f"sla_{row.get('metric') or ''}",
        "value": _number(row.get("value")),
        "threshold": _number(row.get("warning_value") if breach else row.get("target_value")),
        "status": status,
        "target_value": _number(row.get("target_value")),
        "warning_value": _number(row.get("warning_value")),
        "window_days": row.get("window_days"),
    }


def certificate_key(row: Mapping[str, Any]) -> str:
    """A checked or manual certificate's key (``scan:12``, ``manual:3``):
    what its detail opens by (``?cert=``)."""
    return f"{row.get('source') or 'scan'}:{int(row['id'])}"


def _certificate_reason(row: Mapping[str, Any], settings: dict, now: datetime) -> dict[str, Any] | None:
    if row.get("status") == "missing":
        return None
    not_after = parse_utc(row.get("not_after"))
    tier = ci.expiry_tier(not_after, now, settings)
    if tier not in CERTIFICATE_TIER_SEVERITY:
        return None
    left = ci.days_left(not_after, now)
    name = str(row.get("name") or row.get("common_name") or f"port {row.get('port')}")
    when = not_after.strftime("%Y-%m-%d") if not_after else ""
    message = f"Certificate {name} " + (f"expired on {when}" if tier == "expired" else f"expires on {when}")
    return {
        **reason_fields(),
        "kind": "certificate",
        "severity": CERTIFICATE_TIER_SEVERITY[tier],
        "since": None,
        "message": message,
        "subject": {"type": "certificate", "id": int(row["id"]), "name": name, "key": certificate_key(row)},
        "metric": ci.metric_of("expiry"),
        "value": float(left) if left is not None else None,
        "threshold": float(settings["warning_days"] if tier == "expiring" else settings["critical_days"]),
        "tier": tier,
        "days_left": left,
        "not_after": not_after.isoformat() if not_after else None,
        "port": row.get("port"),
    }


def _probe_reason(probe: Mapping[str, Any]) -> dict[str, Any] | None:
    failing = [kind for flag, kind in _PROBE_FLAGS if probe.get(flag)]
    if probe.get("status") == "down" and "down" not in failing:
        failing.insert(0, "down")
    if not failing or not probe.get("enabled", True):
        return None
    down = "down" in failing
    name = str(probe.get("name") or "")
    what = "down" if down else ("slow" if "latency" in failing else "certificate expiring")
    return {
        **reason_fields(),
        "kind": "probe",
        "severity": str(probe.get("severity") or "critical") if down else "warning",
        "since": _text_time(probe.get("status_since")) if down else None,
        "message": f"Probe {name} is {what}" + (f": {probe['last_detail']}" if probe.get("last_detail") else ""),
        "subject": {"type": "probe", "id": int(probe["id"]), "name": name},
        "metric": probes.METRICS[failing[0]],
        "value": _number(probe.get("last_latency_ms")) if "latency" in failing and not down else None,
        "threshold": _number(probe.get("latency_warn_ms")) if "latency" in failing and not down else None,
        "status": str(probe.get("status") or ""),
        "failing": failing,
    }


def _service_members_of(service: Mapping[str, Any], probe_hosts: Mapping[int, int]) -> dict[int, list[dict]]:
    """The members of a service by the host they are placed on (a probe
    member: its probe's host)."""
    out: dict[int, list[dict]] = {}
    for member in service.get("members") or []:
        host = member.get("host_id")
        if member.get("member_type") == "probe":
            host = member.get("probe_host_id")
            if host is None and member.get("probe_id") is not None:
                host = probe_hosts.get(int(member["probe_id"]))
        if host is not None:
            out.setdefault(int(host), []).append(member)
    return out


def _service_reason(service: Mapping[str, Any], members: list[dict]) -> dict[str, Any]:
    status = str(service.get("status") or "")
    name = str(service.get("name") or "")
    return {
        **reason_fields(),
        "kind": "service",
        "severity": _SERVICE_SEVERITY[status],
        "since": _text_time(service.get("status_since")),
        "message": f"Service {name} is {status}",
        "subject": {"type": "service", "id": int(service["id"]), "name": name},
        "status": status,
        "members": [
            {
                "member_type": str(m.get("member_type") or ""),
                "if_name": str(m.get("if_name") or ""),
                "probe_id": m.get("probe_id"),
                "state": str(m.get("state") or ""),
            }
            for m in members
        ],
    }


def _empty_health(host_id: int) -> dict[str, Any]:
    return {
        "host_id": host_id,
        "state": "ok",
        "reachability": "up",
        "reasons": [],
        "alerts_open": 0,
        "alerts_open_worst": None,
        "alerts_acked": 0,
        "alerts_acked_worst": None,
        "suppressed": False,
        "suppressed_metrics": [],
        "maintenance": [],
    }


async def _reads(host_ids: list[int]) -> dict[str, Any]:
    """Every row the reasons of these hosts come from: a fixed set of
    statements, run at once."""
    ids: list[int] | None = host_ids if len(host_ids) <= _ID_LIST_MAX else None
    critical = await critical_interface_sets()
    critical_hosts = [h for h in host_ids if h in critical]
    # Two gathers: the typed overloads of ``asyncio.gather`` stop at six.
    alerts, sla, certs, vendor, probe_rows = await asyncio.gather(
        db.list_open_alerts_for_hosts(ids),
        db.list_sla_misses_for_hosts(ids),
        db.list_certificates_for_hosts(ids),
        db.list_host_vendor_status(None, ids),
        db.list_synthetic_probes(enabled_only=True),
    )
    services, suppressions, windows, down_ifs, cert_setting = await asyncio.gather(
        db.list_services(enabled_only=True),
        db.get_active_alert_suppressions(),
        db.list_maintenance_windows(),
        db.list_down_interfaces(critical_hosts) if critical_hosts else _nothing(),
        db.get_auth_setting(ci.SETTINGS_KEY),
    )
    return {
        "critical": critical,
        "alerts": alerts,
        "sla": sla,
        "certs": certs,
        "vendor": vendor,
        "probes": probe_rows,
        "services": [s for s in services if s.get("status") in _SERVICE_SEVERITY],
        "suppressions": suppressions,
        "windows": active_windows(windows),
        "down_ifs": down_ifs,
        "cert_settings": ci.load_settings(cert_setting),
    }


async def _nothing() -> list[tuple[int, str]]:
    return []


def _by_host(rows: Iterable[Mapping[str, Any]], wanted: set[int]) -> dict[int, list]:
    out: dict[int, list] = {}
    for row in rows:
        host = row.get("host_id")
        if host is not None and int(host) in wanted:
            out.setdefault(int(host), []).append(row)
    return out


async def health_for_hosts(
    rows: list[dict], readable: frozenset[int] | None, *, now: datetime | None = None, problems_only: bool = False
) -> dict[int, dict[str, Any]]:
    """The health of every host of ``rows`` (rows with ``host_id`` and
    ``group_id``, and the reachability fields ``annotate_host_reachability``
    adds), by host id. ``readable``: the hosts the caller reads (None:
    every host); a row of another host is left out. ``problems_only`` also
    leaves out OK hosts, without building empty health for the whole fleet."""
    now = now or datetime.now(UTC)
    hosts = {
        int(r["host_id"]): r
        for r in rows
        if r.get("host_id") is not None and (readable is None or int(r["host_id"]) in readable)
    }
    if not hosts:
        return {}
    wanted = set(hosts)
    data = await _reads(sorted(wanted))
    alerts = _by_host(data["alerts"], wanted)
    sla = _by_host(data["sla"], wanted)
    certs = _by_host(data["certs"], wanted)
    vendor = _by_host(data["vendor"], wanted)
    host_probes = _by_host(data["probes"], wanted)
    probe_hosts = {int(p["id"]): int(p["host_id"]) for p in data["probes"] if p.get("host_id") is not None}
    service_members: dict[int, list[tuple[dict, list[dict]]]] = {}
    for service in data["services"]:
        if not service_readable(service, readable):
            continue
        for host, members in _service_members_of(service, probe_hosts).items():
            if host in wanted:
                service_members.setdefault(host, []).append((service, members))
    down_ifs: dict[int, list[str]] = {}
    for host, if_name in data["down_ifs"]:
        crit = data["critical"].get(host)
        if host in wanted and crit is not None and crit.is_critical(if_name):
            down_ifs.setdefault(host, []).append(if_name)

    # A suppression or maintenance window alone cannot change state. Keep
    # every possible reason source here, including ones without an alert;
    # the usual merge and state_of still decide whether it is a problem.
    if problems_only:
        candidates = alerts.keys() | sla.keys() | certs.keys() | vendor.keys() | host_probes.keys()
        candidates.update(service_members)
        candidates.update(down_ifs)

    result: dict[int, dict[str, Any]] = {}
    for host_id, row in hosts.items():
        if problems_only and host_id not in candidates and not row.get("reachability"):
            continue
        health = _empty_health(host_id)
        reasons: dict[tuple, dict[str, Any]] = {}

        def add(reason: dict[str, Any] | None) -> None:
            if reason is not None:
                reasons.setdefault(_reason_key(reason), reason)

        reach = _reachability_reason(row)
        if reach is not None:
            health["reachability"] = "down" if reach["kind"] == "host_down" else "unreachable"
            reasons[(reach["kind"], None, None, "")] = reach
        for status_row in vendor.get(host_id, ()):
            for reason in _vendor_reasons(status_row):
                add(reason)
        for if_name in down_ifs.get(host_id, ()):
            add(_interface_reason(if_name))
        for sla_row in sla.get(host_id, ()):
            add(_sla_reason(sla_row))
        for cert in certs.get(host_id, ()):
            add(_certificate_reason(cert, data["cert_settings"], now))
        for probe in host_probes.get(host_id, ()):
            add(_probe_reason(probe))
        for service, members in service_members.get(host_id, ()):
            add(_service_reason(service, members))
        for alert in alerts.get(host_id, ()):
            add_alert_counts(health, bool(alert["held"]), str(alert.get("severity") or ""), 1)
            kind = alert_subject(alert)[0]
            if kind in _REACHABILITY_KINDS and (reach is None or reach["kind"] != kind):
                # The host answers again, or its class changed: the alert is
                # resolved by the next sweep.
                continue
            _merge_alert(reasons, alert)
        _add_certificate_keys(reasons.values(), certs.get(host_id, ()))
        health["reasons"] = sorted(reasons.values(), key=_order)
        health["state"] = state_of(health["reachability"], health["reasons"])
        if problems_only and health["state"] == "ok":
            continue
        group_id = row.get("group_id")
        health["suppressed"], health["suppressed_metrics"] = suppression_of(data["suppressions"], host_id, group_id)
        health["maintenance"] = maintenance_of(data["windows"], group_id)
        result[host_id] = health
    return result


def _add_certificate_keys(reasons: Iterable[dict[str, Any]], certs: Iterable[Mapping[str, Any]]) -> None:
    """Give a certificate subject an alert named by id only its key
    (``certificate_key``), from the host's certificates, so its link opens
    that certificate's detail."""
    keys = {int(c["id"]): certificate_key(c) for c in certs}
    for reason in reasons:
        subject = reason.get("subject")
        if subject and subject.get("type") == "certificate" and not subject.get("key"):
            found = keys.get(subject.get("id")) if isinstance(subject.get("id"), int) else None
            if found:
                subject["key"] = found


def summary(health: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a list row carries: the state, the top reason, the open alert
    counts, and whether the host is suppressed or in maintenance."""
    if not health:
        return {
            "state": "ok",
            "top_reason": None,
            "reason_count": 0,
            "alerts_open": 0,
            "alerts_acked": 0,
            "suppressed": False,
            "maintenance": False,
        }
    reasons = health.get("reasons") or []
    return {
        "state": health["state"],
        "top_reason": reasons[0] if reasons else None,
        "reason_count": len(reasons),
        "alerts_open": int(health.get("alerts_open") or 0),
        "alerts_acked": int(health.get("alerts_acked") or 0),
        "suppressed": bool(health.get("suppressed")),
        "maintenance": bool(health.get("maintenance")),
    }


async def annotate_rows(rows: list[dict], readable: frozenset[int] | None) -> None:
    """Give each row (a latest-poll row the reachability fields were added
    to) its ``health`` summary. A fixed number of statements for any number
    of rows."""
    if not rows:
        return
    found = await health_for_hosts(rows, readable)
    for row in rows:
        host_id = row.get("host_id")
        row["health"] = summary(found.get(int(host_id)) if host_id is not None else None)


async def host_health(host: Mapping[str, Any], scope: dict, readable: frozenset[int] | None) -> dict[str, Any]:
    """The whole health of one host (``id``, ``group_id``, ``ip_address`` and
    ``device_type``; the answer repeats the last two: a host not polled yet has
    no others) for a caller with the object scope ``scope`` (``group_filter``)
    who reads ``readable`` hosts."""
    row: dict[str, Any] = {"host_id": int(host["id"]), "group_id": host.get("group_id")}
    await annotate_host_reachability([row], scope)
    found = await health_for_hosts([row], readable)
    health = found.get(int(host["id"])) or _empty_health(int(host["id"]))
    # What each reason means and what to check next (the device page
    # health header); the list rows' summaries do not carry it.
    for reason in health.get("reasons") or []:
        reason["guidance"] = alert_guidance.alert_guidance(reason)
    return {**health, "ip_address": host.get("ip_address") or "", "device_type": host.get("device_type") or ""}
