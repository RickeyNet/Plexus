"""Availability tracking of the entities that integrations collect.

``record_snapshot_states`` is called after every stored collection (a Meraki,
Cato, Cisco Catalyst SD-WAN, FMC, Panorama, Appgate, OPNsense, BIG-IP or VMware vSphere snapshot, an AWS,
Azure or GCP discovery; see
``netcontrol.routes.meraki_topology``) and for the reports of the Microsoft
Hyper-V servers (``netcontrol.routes.hyperv_monitoring``). It extracts the state of every
tracked entity (``netcontrol.integrations.availability``), records the
changes (``routes.db.topology_availability``) and raises an alert when an
entity turns ``degraded`` or ``down``:

  - an entity matched to an inventory host (``node["inventory"]["host_id"]``)
    gets a monitoring alert on that host (``create_monitoring_alert``): it is
    listed in the Alerts tab, deduplicated while unacknowledged, and the
    alert-created hook hands it to the notification channels;
  - most other entities go straight to the notification channels
    (``notification_channels.on_alert_created``), like software alerts.
    Some keep an alert on the entity even without a host: same notice, and
    no recovery notice. These are BIG-IP, Cisco Catalyst SD-WAN and Cisco ACI
    entities (``_entity_subject``), Hyper-V volumes, and sites, WAN uplinks or
    WAN appliances with an outage cause (``_hostless_state_subject``).

No alert is raised again while the entity stays down (or degraded); one
that recovers to ``up`` can alert again. An entity down behind another down
entity or inventory host raises none; the root cause's alert names it, and
it alerts on its own once its root cause recovers while it stays down
(``netcontrol.routes.entity_root_cause``). A Meraki entity's alert names
what Meraki itself reports about it (its open Meraki alerts of the same
device, network or link end; ``netcontrol.routes.meraki_incident_evidence``);
its key, mutes and notification are unchanged. A member of a redundancy group
(``meta["role"]``: an OPNsense CARP group) whose role changes between
MASTER and BACKUP from one collection to the next raises a failover
warning the same way (``failovers``), although both roles are healthy; it
honours the same mutes. A tracked certificate (an OPNsense firewall's)
alerts on its expiry tier instead of its state (``certificate_changes``): a
warning when it expires within 30 days, critical within 7 days and once
expired, each tier once (``expiry_dedup_key``), also on first sight; a
worse tier replaces the open alert of the tier before it, and a renewal
(a better tier) acknowledges the open expiry alerts. The latency, jitter and loss a
vendor reports for an entity (``EntityState.metrics``) are stored as a time
series with daily rollups (``record_topology_entity_metrics``) for the SLA
targets of topology entities (``netcontrol.routes.topology_sla``); the
bucketed history a Meraki uplink or AutoVPN tunnel, a Cato WAN link or IPsec
tunnel, an AWS VPN or Direct Connect connection or an Azure gateway
connection or ExpressRoute circuit carries
(``EntityState.metric_samples``) is stored bucket by bucket at each
bucket's own time, only the buckets after the newest one stored
(``netcontrol.integrations.link_metrics``). An entity seen for the first time
is a baseline and raises nothing. An entity a rule marks as not monitored
(``routes.db.topology_rules``) raises nothing either, and its open alerts
are closed (``close_not_monitored``). Best-effort throughout: a failure is
logged and never fails the collection.
"""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import routes.database as db
from routes.db.host_dependencies import parse_behind

from netcontrol import alert_outage_cause, flapping, outage_review, outage_sources, site_wan_links
from netcontrol.integrations.availability import (
    CERTIFICATE_CRITICAL_DAYS,
    CERTIFICATE_TIER_RANK,
    CERTIFICATE_TIER_SEVERITY,
    CERTIFICATE_WARNING_DAYS,
    CLOUD_PROVIDERS,
    FAILOVER_ROLES,
    certificate_expiry_text,
    clean_entity_types,
    extract_entity_states,
    with_tracked_unplugged,
)
from netcontrol.integrations.bigip import metrics as bigip_metrics
from netcontrol.integrations.hyperv import metrics as hyperv_metrics
from netcontrol.integrations.hyperv.availability import KIND_DATASTORE as HYPERV_DATASTORE
from netcontrol.integrations.link_metrics import SAMPLE_KEYS, lookback_since, new_samples
from netcontrol.integrations.meraki.alerts import DEVICE_DOWN
from netcontrol.integrations.meraki.incident_match import summary_text
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.integrations.vsphere import metrics as vsphere_metrics
from netcontrol.outage_cause import keep_earlier
from netcontrol.public_url import absolute_url, load_base_url
from netcontrol.routes import (
    entity_root_cause,
    meraki_incident_evidence,
    notification_channels,
    opnsense_reach,
    siem_forwarder,
)
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.topology_availability")

ALERT_TYPE = "topology_availability"
PROVIDER_LABELS = {
    "meraki": "Meraki",
    "cato": "Cato",
    "fmc": "Cisco FMC",
    "panorama": "Panorama",
    "appgate": "Appgate SDP",
    "opnsense": "OPNsense",
    "vsphere": "VMware vSphere",
    "bigip": "F5 BIG-IP",
    "cisco_sdwan": "Cisco Catalyst SD-WAN",
    "cisco_aci": "Cisco ACI",
    "hyperv": "Microsoft Hyper-V",
    "aws": "AWS",
    "azure": "Azure",
    "gcp": "GCP",
}
TYPE_LABELS = {
    "device": "Device",
    "site": "Site",
    "uplink": "Uplink",
    "tunnel": "Tunnel",
    "vpn_connection": "VPN connection",
    "circuit": "Circuit",
    "peering": "Peering",
    "link": "Link",
    "service": "Service",
    "certificate": "Certificate",
    "health": "Health score",
}


def dedup_key(t: dict) -> str:
    return f"topo:{t['provider']}:{t['org_ref']}:{t['entity_type']}:{t['entity_id']}"


# The subject of an alert about a tracked entity (``db.ALERT_SUBJECT_KINDS``).
ENTITY_SUBJECT_KIND = "entity"


def entity_subject_ref(t: dict) -> str:
    """``<provider>:<org_ref>:<entity_type>:<entity_id>``: the subject ref of
    an alert about entity ``t``, the key its detail view opens by."""
    return f"{t['provider']}:{t['org_ref']}:{t['entity_type']}:{t['entity_id']}"


def flapping_dedup_key(t: dict) -> str:
    return f"{dedup_key(t)}:flapping"


def failover_dedup_key(t: dict, role: str) -> str:
    """The dedup key of a failover alert of entity ``t`` into ``role``: one
    per direction, so a failover is raised again once the last one into the
    same role was acknowledged, and repeated (a bump) while it is open."""
    return f"{dedup_key(t)}:failover:{role}"


def expiry_dedup_key(t: dict, tier: str) -> str:
    """The dedup key of a certificate's expiry alert of ``tier``: one per
    tier, so a certificate that gets closer to its end (expiring, critical,
    expired) alerts again, and one in the same tier does not."""
    return f"{dedup_key(t)}:expiry:{tier}"


def alert_keys(row: dict) -> list[str]:
    """Every dedup key an entity's open alerts may have: its state alert's
    and, for a role-tracked entity, its failover alerts', for a
    certificate its expiry alerts', for a vSphere, Hyper-V or BIG-IP entity
    the built-in alerts on its measured values."""
    keys = [dedup_key(row), flapping_dedup_key(row)]
    if "role" in (row.get("meta") or {}):
        keys += [failover_dedup_key(row, role) for role in FAILOVER_ROLES]
    if row.get("entity_type") == "certificate":
        keys += [expiry_dedup_key(row, tier) for tier in CERTIFICATE_TIER_SEVERITY]
    # The built-in alerts on its measured values (``entity_values``).
    for metrics in (vsphere_metrics, hyperv_metrics, bigip_metrics):
        if metrics is bigip_metrics and row.get("entity_type") != "device":
            continue
        if row.get("provider") == metrics.PROVIDER:
            keys += [vsphere_metrics.alert_dedup_key(dedup_key(row), name) for name in metrics.ALERT_NAMES]
    return keys


def certificate_changes(entities: list[dict], stored: list[dict]) -> tuple[list[dict], list[dict]]:
    """The certificate entities whose expiry tier (``raw_status``, see
    ``availability.certificate_tier``) got worse since the stored state
    (``raised``: alert them) or better (``improved``: a renewal; resolve
    their open alerts of the worse tiers), each with ``old_tier`` and
    ``new_tier``. Unlike a state alert, a certificate seen for the first
    time compares with ``valid``: a firewall added with an expired
    certificate in use alerts at once. An ``unknown`` tier (no expiry
    date) changes nothing. Pure."""
    before = {(str(r["entity_type"]), str(r["entity_id"])): str(r.get("raw_status") or "") for r in stored}
    raised, improved = [], []
    for entity in entities:
        if entity.get("entity_type") != "certificate":
            continue
        new = str(entity.get("raw_status") or "")
        if new not in CERTIFICATE_TIER_RANK or new == "unknown":
            continue
        old = before.get((str(entity["entity_type"]), str(entity["entity_id"])), "") or "valid"
        old = old if old in CERTIFICATE_TIER_RANK else "valid"
        change = {**entity, "old_tier": old, "new_tier": new}
        if CERTIFICATE_TIER_RANK[new] > CERTIFICATE_TIER_RANK[old]:
            raised.append(change)
        elif CERTIFICATE_TIER_RANK[new] < CERTIFICATE_TIER_RANK[old] or (
            entity.get("provider") == "bigip" and old == "unknown" and new == "valid"
        ):
            # A BIG-IP may omit the date between expiry and renewal.
            improved.append(change)
    return raised, improved


def failovers(entities: list[dict], stored: list[dict]) -> list[dict]:
    """The role-tracked entities (``meta["role"]``, see
    ``availability.ha_entity_states``) whose role changed between MASTER and
    BACKUP since the stored state (``raw_status`` of the state rows read
    before this collection was applied), with ``old_role`` and ``new_role``.
    A first sight, or a role coming from anything else (``init``,
    ``disabled``, missing: the stored ``raw_status`` is then empty), is no
    failover: the state transition alert covers it. Pure."""
    before = {(str(r["entity_type"]), str(r["entity_id"])): str(r.get("raw_status") or "").lower() for r in stored}
    found = []
    for entity in entities:
        role = str((entity.get("meta") or {}).get("role") or "").lower()
        if role not in FAILOVER_ROLES:
            continue
        old = before.get((str(entity["entity_type"]), str(entity["entity_id"])), "")
        if old in FAILOVER_ROLES and old != role:
            found.append({**entity, "old_role": old, "new_role": role})
    return found


def _subject(t: dict) -> str:
    """``<name> at <site> (<provider> <source>)`` of an alert message."""
    where = PROVIDER_LABELS.get(t["provider"], t["provider"])
    if t.get("org_name"):
        where = f"{where} {t['org_name']}"
    site = f" at {t['site']}" if t.get("site") and t["site"] != t.get("name") else ""
    return f"{t['name'] or t['entity_id']}{site} ({where})"


def _failover_message(t: dict) -> str:
    return f"{_subject(t)} failed over: {t['old_role'].upper()} to {t['new_role'].upper()}"


def _message(t: dict) -> str:
    label = f"{TYPE_LABELS.get(t['entity_type'], t['entity_type'])} {_subject(t)}"
    if "was_behind" in t:
        # Released by ``entity_root_cause``: its root cause came back, it did not.
        names = ", ".join(t["was_behind"]) or "another entity"
        return f"{label} is down; it was unreachable behind {names}, which is no longer down"
    state = t["new_state"]
    if state == "down" and t["provider"] == "meraki" and t.get("raw_status") == "dormant":
        state = "dormant"  # the vendor's word: not checked in for a week or more
    return f"{label} is {state} (was {t['old_state']}){t.get('behind_note') or ''}{t.get('explained') or ''}"


async def _meraki_alert_already_raised(t: dict) -> list[str]:
    """The keys of the device-down alerts the near-real-time Meraki alerts
    (``netcontrol.routes.meraki_alerts``) already raised for a Meraki device
    going down: the same condition is not notified twice. Empty when there is
    none; any failure means "not raised"."""
    entity_id = str(t.get("entity_id") or "")
    if t.get("provider") != "meraki" or t.get("entity_type") != "device" or t.get("new_state") != "down":
        return []
    if not entity_id.startswith("d:"):
        return []
    try:
        return await db.meraki_device_down_alert_keys(int(t["org_ref"]), entity_id[2:])
    except Exception as exc:  # noqa: BLE001 - fall back to alerting
        LOGGER.debug("topology availability: meraki alert lookup failed: %s", type(exc).__name__)
        return []


async def _keep_cause_on_meraki_alerts(alert_keys: list[str], outage_cause: dict) -> None:
    """Keep ``outage_cause`` on the open alerts of these Meraki alert keys,
    which were raised before the collection showed the device down and so have
    none. Sends no notice. Never raises."""
    # Imported here: it imports this module.
    from netcontrol.routes import meraki_alerts

    try:
        stored = await db.list_open_alert_causes(meraki_alerts.dedup_key(k) for k in alert_keys)
        await db.set_alert_causes(
            {int(a["id"]): json.dumps(keep_earlier(a.get("outage_cause"), outage_cause)) for a in stored}
        )
    except Exception as exc:  # noqa: BLE001 - the alert stays as it is
        LOGGER.warning("topology availability: outage cause not kept on the Meraki alert: %s", type(exc).__name__)


async def _vendor_alert_already_raised(t: dict) -> bool:
    """An entity going down or degraded whose condition an open vendor feed
    alert (``netcontrol.routes.vendor_alerts``, e.g. the Cato events feed)
    already notified: the same condition is not notified twice. Any failure
    means "not raised"."""
    if t.get("new_state") not in ("down", "degraded"):
        return False
    try:
        return await db.vendor_alert_covers_entity(
            str(t["provider"]),
            int(t["org_ref"]),
            str(t.get("entity_type") or ""),
            str(t.get("entity_id") or ""),
            str(t.get("site") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - fall back to alerting
        LOGGER.debug("topology availability: vendor alert lookup failed: %s", type(exc).__name__)
        return False


def _notice_event(
    alert_id: Any,
    name: str,
    alert_type: str,
    metric: str,
    message: str,
    severity: str,
    value: float | None,
    threshold: float | None,
    dedup_key: str,
) -> dict[str, Any]:
    """The notice of an alert that has no inventory host."""
    return {
        "alert_id": alert_id,
        "host_id": None,
        "hostname": name,
        "poll_id": None,
        "rule_id": None,
        "alert_type": alert_type,
        "metric": metric,
        "message": message,
        "severity": severity,
        "value": value,
        "threshold": threshold,
        "dedup_key": dedup_key,
        "channel_ids": "",
        "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


async def deliver_alert(
    *,
    host_id: Any,
    name: str,
    alert_type: str,
    metric: str,
    message: str,
    severity: str,
    dedup_key: str,
    value: float | None = None,
    threshold: float | None = None,
    cooldown_minutes: int = 0,
    hold_acknowledged: bool = False,
    subject_kind: str = "",
    subject_ref: str = "",
    subject_name: str = "",
    escalate: bool = False,
    notify: bool = True,
    own_notice: bool = False,
    outage_cause: dict | None = None,
) -> str:
    """Raise an alert about a topology entity: a monitoring alert on its
    inventory host when it has one, else straight to the notification
    channels. Returns how: ``monitoring`` or ``notification``.

    With ``subject_kind`` (``db.ALERT_SUBJECT_KINDS``: a probe, a path test,
    a vendor feed entry, a service, an integration entity), ``subject_ref``
    and ``subject_name`` (default ``name``) the alert is always a monitoring
    alert: on the host when there is one, else with no host. It is listed
    under Alerts, resolved through ``resolve_monitoring_alerts`` by its
    dedup key, and its resolution sends a recovery notice.

    ``cooldown_minutes`` and ``hold_acknowledged`` are passed to
    ``create_monitoring_alert`` (a source that resolves its alerts when the
    condition clears: synthetic probes). ``escalate``: when the key's alert
    is already open at a lower severity (a warning that is now critical),
    it is raised to ``severity`` with its ``escalated`` notice
    (``db.escalate_alert``) instead of only counting on it.

    ``notify=False``: the alert's notice is in a down summary; it is stored
    and goes to the SIEM sinks only. ``own_notice``: as in
    ``create_monitoring_alert``. ``outage_cause`` is kept with a monitoring
    alert and is part of the notice either way."""
    cause = {"outage_cause": outage_cause} if outage_cause else {}
    host = await db.get_host(int(host_id)) if host_id else None
    if host or subject_kind:
        alert_id = await db.create_monitoring_alert(
            host_id=int(host["id"]) if host else None,
            poll_id=None,
            alert_type=alert_type,
            metric=metric,
            message=message,
            severity=severity,
            value=value,
            threshold=threshold,
            dedup_key=dedup_key,
            hostname=name,
            cooldown_minutes=cooldown_minutes,
            hold_acknowledged=hold_acknowledged,
            subject_kind=subject_kind,
            subject_ref=str(subject_ref or "") if subject_kind else "",
            subject_name=str(subject_name or name or "") if subject_kind else "",
            notify=notify,
            own_notice=own_notice,
            outage_cause=outage_cause,
        )
        if not notify:
            event = _notice_event(alert_id, name, alert_type, metric, message, severity, value, threshold, dedup_key)
            await siem_forwarder.enqueue_alert({**event, **cause})
        if escalate and severity == "critical":
            existing = await db.get_monitoring_alert(alert_id)
            if existing and existing.get("severity") == "warning" and not existing.get("acknowledged"):
                await db.escalate_alert(alert_id, "critical", message=message, value=value)
        return "monitoring"
    event = _notice_event(dedup_key, name, alert_type, metric, message, severity, value, threshold, dedup_key)
    await notification_channels.on_alert_created({**event, **cause})
    return "notification"


async def _hostless_state_subject(row: dict, cause: dict | None) -> dict[str, Any]:
    """Keep a volume's alert on the volume, not on whichever node reported
    it. A WAN outage without an inventory host also needs its own alert page
    to show the cause and review it after recovery."""
    volume = row.get("provider") == hyperv_metrics.PROVIDER and (row.get("meta") or {}).get("kind") == HYPERV_DATASTORE
    cause_page = (
        cause
        and alert_outage_cause.has_reader(str(row.get("provider") or ""))
        and row.get("entity_type") in alert_outage_cause.ENTITY_TYPES
        and not (row.get("host_id") and await db.get_host(int(row["host_id"])))
    )
    if not (volume or cause_page):
        return {}
    return {"subject_kind": ENTITY_SUBJECT_KIND, "subject_ref": entity_subject_ref(row)}


async def alert_suppressed(host: dict | None, metric: str) -> bool:
    """Whether an alert suppression covers ``metric`` for an alert
    ``deliver_alert`` would raise: one of the inventory host (``host``:
    ``id``, ``group_id``; by host or its group), or a global one for an
    alert with no host. Any failure means not suppressed."""
    try:
        if host:
            return bool(await db.is_alert_suppressed(int(host["id"]), metric, host.get("group_id")))
        return bool(await db.is_alert_suppressed(0, metric, None))
    except Exception as exc:  # noqa: BLE001 - an alert too many beats a silenced one
        LOGGER.warning("alert suppression lookup for %s failed: %s", metric, type(exc).__name__)
        return False


# What can flap: devices, links and tunnels (not sites, services, certificates).
FLAPPING_TYPES = frozenset({"device", "uplink", "link", "tunnel", "vpn_connection", "circuit", "peering"})


async def flapping_entities(provider: str, org_ref: int, rows: list[dict]) -> set[tuple[str, str]]:
    """Of the state ``rows`` of one source, ``(entity_type, entity_id)`` of
    those with an open flapping alert: a vendor alert feed holds back what
    it would raise for them. Never raises."""
    try:
        keys = {str(a["dedup_key"]) for a in await db.list_flapping_alerts((flapping.ENTITY_METRIC,))}
    except Exception as exc:  # noqa: BLE001 - then nothing is held back
        LOGGER.warning("topology availability: flapping alerts not read: %s", type(exc).__name__)
        return set()
    return {
        (str(r["entity_type"]), str(r["entity_id"]))
        for r in rows
        if flapping_dedup_key({**r, "provider": provider, "org_ref": org_ref}) in keys
    }


async def _close_feed_down_alerts(row: dict) -> None:
    """Close, with no notice, the open vendor feed alerts that say a now
    flapping entity is down, so their clear sends no recovery notice."""
    # Imported here: they import this module.
    from netcontrol.routes import meraki_alerts, vendor_alerts

    provider, org_ref = str(row["provider"]), int(row["org_ref"])
    keys: list[str] = []
    if provider == meraki_alerts.PROVIDER_MERAKI:
        entity_id = str(row["entity_id"])
        if row["entity_type"] == "device" and entity_id.startswith("d:"):
            keys = [
                meraki_alerts.dedup_key(str(a["alert_key"]))
                for a in await db.list_meraki_alerts(org_ref=org_ref, limit=5000)
                if a.get("condition") == DEVICE_DOWN
                and str(a.get("device_serial") or "") == entity_id[2:]
            ]
    else:
        keys = [
            vendor_alerts.dedup_key(str(a["alert_key"]))
            for a in await db.list_vendor_alerts(provider=provider, org_ref=org_ref, limit=5000)
            if vendor_alerts.tracker_covered(a, [{**row, "state": "down", "alert_state": "down"}])
        ]
    for key in keys:
        await db.resolve_monitoring_alerts(key, flapping.REPLACED_BY, notify=False)


async def _last_snapshot(row: dict) -> dict:
    """The last stored collection of the source of a down site, uplink or
    device, for its outage cause; empty when there is none to use. Never raises."""
    provider = str(row.get("provider") or "")
    if not alert_outage_cause.has_reader(provider) or row.get("entity_type") not in alert_outage_cause.ENTITY_TYPES:
        return {}
    try:
        snapshot_id = dict(await db.get_latest_meraki_snapshot_ids()).get(int(row["org_ref"]))
        stored = await db.get_meraki_snapshot(snapshot_id) if snapshot_id else None
        snapshot = (stored or {}).get("snapshot") or {}
        if provider == opnsense_reach.PROVIDER and row.get("entity_type") == "device" and row.get("state") == "down":
            org = await db.get_meraki_org(int(row["org_ref"]))
            if org and org.get("unreachable_since"):
                return opnsense_reach.offline_snapshot(snapshot, org["unreachable_since"])
        return snapshot
    except Exception as exc:  # noqa: BLE001 - the alert goes out without a cause
        LOGGER.warning("topology availability: snapshot for the outage cause not read: %s", type(exc).__name__)
        return {}


async def _raise_after_flapping(row: dict) -> None:
    """The normal down (or degraded) alert, with its notice, of an entity
    whose flapping alert is over while it is not up."""
    state = str(row.get("state") or "")
    ident = (str(row["entity_type"]), str(row["entity_id"]))
    causes = await alert_outage_cause.causes([row], await _last_snapshot(row), lost_now=False)
    cause = causes.get(ident)
    await deliver_alert(
        host_id=row.get("host_id"),
        name=row["name"],
        alert_type=ALERT_TYPE,
        metric=f"topology {row['entity_type']}",
        message=_message({**row, "old_state": "up", "new_state": state}),
        severity="critical" if state == "down" else "warning",
        dedup_key=dedup_key(row),
        own_notice=True,
        outage_cause=cause,
        **(_entity_subject(row) or await _hostless_state_subject(row, cause)),
    )


def _held_behind(row: dict, behind: set[tuple[str, str]] | None) -> bool:
    ident = (str(row["entity_type"]), str(row["entity_id"]))
    return ident in (behind or set()) or any(
        parse_behind(row.get("behind_json")).get(part) for part in ("keys", "hosts")
    )


async def _flapping_resolved_by_person(prefix: str) -> dict[str, dict]:
    """By dedup key, the flapping alerts a person resolved that the check has
    not followed up yet."""
    return {
        str(a["dedup_key"]): a
        for a in await db.list_resolved_flapping_to_follow_up()
        if str(a["dedup_key"]).startswith(prefix)
        # The others are Plexus closing it: ended, gone, muted, not monitored.
        and str(a["resolved_by"] or "") not in ("", MUTED_BY)
        and not str(a["resolved_by"]).startswith(db.AUTO_RESOLVED)
    }


async def _follow_up_resolve(alert: dict, row: dict | None, muted: bool, behind: bool) -> None:
    """A person resolved the flapping alert of ``row``. Its down alert is only
    raised on a change, and the one before the flapping alert was closed: so
    one that has not been up since gets it now. Decided once, except while its
    state is unknown."""
    if row is not None:
        state = str(row.get("state") or "")
        if state == "unknown":
            return
        if state in ("down", "degraded") and not muted and not behind:
            # Always readable: the resolve wrote it.
            resolved_at = flapping.parse_time(alert["resolved_at"]) or datetime.now(UTC)
            changes = await db.get_entity_up_or_worse_changes(
                str(row["provider"]), int(row["org_ref"]), str(row["entity_type"]), str(row["entity_id"])
            )
            # A later change of these alerted or recovered by itself.
            if not any((flapping.parse_time(t) or resolved_at) > resolved_at for t in changes):
                await _raise_after_flapping(row)
    # After the alert: after a restart in between, this runs again.
    await db.mark_flapping_resolve_followed_up(alert["id"], alert["resolved_at"])


async def evaluate_flapping(
    provider: str | None = None,
    org_ref: int | None = None,
    *,
    now: str | None = None,
    behind: set[tuple[str, str]] | None = None,
) -> set[tuple[str, str]]:
    """Start, keep and end the flapping alerts of collected devices, links
    and tunnels (``netcontrol.flapping``), of one source when given. Run
    after each collection and every minute (``netcontrol.routes.
    metrics_engine``), which ends them when nothing is collected, and follow
    up those a person resolved (``_follow_up_resolve``). ``behind``:
    entities held behind another that is down; they do not start flapping.
    Returns ``(entity_type, entity_id)`` of those flapping now. Never
    raises."""
    held: set[tuple[str, str]] = set()
    try:
        prefix = f"topo:{provider}:{org_ref}:" if provider is not None else "topo:"
        open_alerts = {
            str(a["dedup_key"]): a
            for a in await db.list_flapping_alerts((flapping.ENTITY_METRIC,))
            if str(a["dedup_key"]).startswith(prefix)
        }
        resolved = await _flapping_resolved_by_person(prefix)
        threshold, window = flapping.settings()
        if not open_alerts and not resolved and threshold <= 0:
            return held
        moment = flapping.parse_time(now) or datetime.now(UTC)
        opened = {k: flapping.parse_time(a.get("created_at")) for k, a in open_alerts.items()}
        changes = await db.get_entity_state_changes(
            flapping.history_start(moment, window, opened.values()), provider, org_ref
        )
        busy = {
            key
            for key, times in changes.items()
            if threshold > 0 and len(times) >= threshold and key[2] in FLAPPING_TYPES
        }
        if not open_alerts and not resolved and not busy:
            return held
        rows = {flapping_dedup_key(r): r for r in await db.list_topology_entity_states(provider, org_ref)}
        candidates = set(open_alerts) | {
            flapping_dedup_key({"provider": p, "org_ref": o, "entity_type": t, "entity_id": i}) for p, o, t, i in busy
        }
        closed = await db.get_alert_closed_times(candidates)
        index = await _mute_index(provider, org_ref, now=now)
    except Exception as exc:  # noqa: BLE001 - a collection must not fail on it
        LOGGER.warning("topology availability: flapping not checked: %s", type(exc).__name__)
        return held
    for key in sorted(candidates):
        try:
            row, alert = rows.get(key), open_alerts.get(key)
            if row is None:  # gone at the vendor
                await db.resolve_monitoring_alerts(key, "auto-resolved", notify=False)
                continue
            ident = (str(row["entity_type"]), str(row["entity_id"]))
            times = changes.get((str(row["provider"]), int(row["org_ref"]), *ident), [])
            verdict = flapping.assess(
                filter(None, map(flapping.parse_time, times)),
                moment,
                threshold,
                window,
                opened_at=opened.get(key),
                closed_at=flapping.parse_time(closed.get(key)),
            )
            if alert is None and not verdict.starts:
                continue
            muted = bool(index and index.covered(row))
            is_behind = _held_behind(row, behind)
            if alert is not None and verdict.quiet:
                state = str(row.get("state") or "")
                # The down alert before the close: after a restart in between,
                # the flapping alert is still open and this runs again.
                if state in ("down", "degraded") and not muted and not is_behind:
                    await _raise_after_flapping(row)
                await db.resolve_monitoring_alerts(
                    key, "auto-resolved (stopped flapping)", notify=state == "up" and not muted
                )
                continue
            if alert is None and (muted or is_behind):
                continue
            held.add(ident)
            label = f"{TYPE_LABELS.get(row['entity_type'], row['entity_type'])} {_subject(row)}"
            text = flapping.message(label, verdict)
            if not muted and (alert is None or alert.get("message") != text):
                await deliver_alert(
                    host_id=row.get("host_id"),
                    name=row["name"],
                    alert_type=ALERT_TYPE,
                    metric=flapping.ENTITY_METRIC,
                    message=text,
                    severity="critical",
                    dedup_key=key,
                    value=float(verdict.count),
                    threshold=float(threshold),
                    hold_acknowledged=True,
                    subject_kind=ENTITY_SUBJECT_KIND,
                    subject_ref=entity_subject_ref(row),
                )
            if alert is None:
                await db.resolve_monitoring_alerts(dedup_key(row), flapping.REPLACED_BY, notify=False)
                await _close_feed_down_alerts(row)
        except Exception as exc:  # noqa: BLE001 - one entity must not stop the rest
            LOGGER.warning("topology availability: flapping of %s failed: %s", key, type(exc).__name__)
    for key, alert in sorted(resolved.items()):
        try:
            row = rows.get(key)
            muted = bool(row and index and index.covered(row))
            await _follow_up_resolve(alert, row, muted, bool(row and _held_behind(row, behind)))
        except Exception as exc:  # noqa: BLE001 - one entity must not stop the rest
            LOGGER.warning("topology availability: resolve of %s not followed up: %s", key, type(exc).__name__)
    return held


async def _raise_alert(t: dict, *, folded: bool = False) -> str:
    """Raise the alert of one transition. Returns how: ``monitoring``,
    ``notification``, ``meraki`` (already raised by the Meraki alerts, whose
    open alert then keeps the outage cause) or
    ``vendor_alert`` (already raised by a vendor alert feed). An entity with no
    inventory host keeps an alert on the entity for a Hyper-V volume, a WAN
    outage with a cause, or when ``folded``: its notice is in a
    down summary, whose list then has it. BIG-IP, ACI and SD-WAN state alerts also stay on
    the entity until recovery when the device has not been imported."""
    if keys := await _meraki_alert_already_raised(t):
        if cause := t.get("outage_cause"):
            await _keep_cause_on_meraki_alerts(keys, cause)
        return "meraki"
    if await _vendor_alert_already_raised(t):
        return "vendor_alert"
    if "incident_rows" in t:
        # What Meraki itself reports about the entity: named in the message
        # only; the key, mutes and notification are those of any state alert.
        t = {**t, "explained": summary_text(meraki_incident_evidence.for_transition(t, t["incident_rows"]))}
    stored = _entity_subject(t) or await _hostless_state_subject(t, t.get("outage_cause"))
    if folded:
        stored = {
            "subject_kind": ENTITY_SUBJECT_KIND,
            "subject_ref": dedup_key(t).removeprefix("topo:"),
            "notify": False,
        }
    return await deliver_alert(
        host_id=t.get("host_id"),
        name=t["name"],
        alert_type=ALERT_TYPE,
        metric=f"topology {t['entity_type']}",
        message=_message(t),
        severity="critical" if t["new_state"] == "down" else "warning",
        dedup_key=dedup_key(t),
        escalate=True,
        outage_cause=t.get("outage_cause"),
        **stored,
    )


async def _down_summary(
    provider: str, org_ref: int, org_name: str, down: list[dict]
) -> tuple[set[str], list[notification_channels.ChannelRuntime]]:
    """When ``down``, the entities of one collection that are newly down and
    due an alert, reach the down summary limit: store one summary in place
    of the notices of those with no inventory device (a critical alert on an
    inventory device keeps its own). Returns the dedup keys it stands for
    and the channels to wake once their alerts are stored; nothing below the
    limit, and nothing (one notice each) when it cannot be stored."""
    limit = notification_channels.down_summary_limit()
    if limit <= 0 or len(down) < limit:
        return set(), []
    try:
        new = []
        for t in down:
            if await _meraki_alert_already_raised(t) or await _vendor_alert_already_raised(t):
                continue
            new.append(t)
        if len(new) < limit:
            return set(), []
        alerts, folded = [], []
        for t in new:
            host = await db.get_host(int(t["host_id"])) if t.get("host_id") else None
            event = _notice_event(
                dedup_key(t),
                t["name"],
                ALERT_TYPE,
                f"topology {t['entity_type']}",
                _message(t),
                "critical",
                None,
                None,
                dedup_key(t),
            )
            event["host_id"] = int(host["id"]) if host else None
            event["site"] = t.get("site") or ""
            event["type_label"] = TYPE_LABELS.get(t["entity_type"], t["entity_type"])
            alerts.append(event)
            if not host:
                folded.append(event)
        if not folded:
            return set(), []
        label = PROVIDER_LABELS.get(provider, provider)
        source = f"{label} ({org_name})" if org_name else label
        query = urlencode(
            {
                "subject_kind": "source",
                "subject_ref": f"{provider}:{org_ref}",
                "ack": "unresolved",
                "about": source[:200],
            }
        )
        url = absolute_url(await load_base_url(), f"/monitoring/alerts?{query}")
        woken = await notification_channels.queue_down_summary(source, f"{provider}:{org_ref}", alerts, folded, url)
    except Exception as exc:  # noqa: BLE001 - then each alert sends its own
        LOGGER.warning("topology availability: %s org %s down summary: %s", provider, org_ref, type(exc).__name__)
        return set(), []
    return {a["dedup_key"] for a in folded}, woken


def _entity_subject(t: dict) -> dict[str, Any]:
    """Keep these providers' alerts on their entity even before import."""
    if t.get("provider") not in (bigip_metrics.PROVIDER, "cisco_sdwan", "cisco_aci"):
        return {}
    return {"subject_kind": ENTITY_SUBJECT_KIND, "subject_ref": entity_subject_ref(t)}


async def _raise_failover(t: dict) -> str:
    """Raise the alert of one failover (``failovers``): a warning, through
    the same path as a state alert. Returns how (see ``deliver_alert``)."""
    return await deliver_alert(
        host_id=t.get("host_id"),
        name=t["name"],
        alert_type=ALERT_TYPE,
        metric="topology failover",
        message=_failover_message(t),
        severity="warning",
        dedup_key=failover_dedup_key(t, t["new_role"]),
        **_entity_subject(t),
    )


def _expiry_message(t: dict) -> str:
    meta = t.get("meta") or {}
    noun = "CA" if meta.get("kind") == "authority" else "Certificate"
    when = certificate_expiry_text(meta.get("days_left"), t["new_tier"]) or t["new_tier"]
    until = str(meta.get("valid_to") or "")[:10]
    return f"{noun} {_subject(t)} {when}" + (f" (valid until {until})" if until else "")


async def _raise_expiry(t: dict) -> str:
    """Raise the alert of one certificate tier change (``certificate_changes``):
    a warning when it starts to expire, critical from
    ``CERTIFICATE_CRITICAL_DAYS`` and once expired, through the same path as
    a state alert. Returns how (see ``deliver_alert``)."""
    days = (t.get("meta") or {}).get("days_left")
    critical = t["new_tier"] != "expiring"
    return await deliver_alert(
        **_entity_subject(t),
        host_id=t.get("host_id"),
        name=t["name"],
        alert_type=ALERT_TYPE,
        metric="topology certificate",
        message=_expiry_message(t),
        severity=CERTIFICATE_TIER_SEVERITY[t["new_tier"]],
        dedup_key=expiry_dedup_key(t, t["new_tier"]),
        value=float(days) if isinstance(days, int) and not isinstance(days, bool) else None,
        threshold=float(CERTIFICATE_CRITICAL_DAYS if critical else CERTIFICATE_WARNING_DAYS),
    )


async def _resolve_expiry(t: dict, *, notify: bool = False) -> int:
    """After a certificate changed tier: acknowledge its open expiry alerts
    of every other tier as ``auto-resolved``, so one certificate has at most
    one open expiry alert (a worse tier replaces the older alert; a renewal
    clears the alerts of the worse tiers). ``notify``: a renewal, whose
    resolve sends the recovery notice; a worse tier sends none (its own
    alert is the news). Never raises."""
    resolved = 0
    for tier in CERTIFICATE_TIER_SEVERITY:
        if tier == t["new_tier"]:
            continue
        try:
            resolved += await db.resolve_monitoring_alerts(expiry_dedup_key(t, tier), "auto-resolved", notify=notify)
        except Exception as exc:  # noqa: BLE001 - best effort
            LOGGER.warning("topology availability: clearing %s failed: %s", dedup_key(t), type(exc).__name__)
    return resolved


async def _stored_roles(provider: str, org_ref: int, entities: list[dict]) -> list[dict]:
    """The stored state rows ``failovers`` and ``certificate_changes``
    compare with: only read when the collection reports a role-tracked
    entity or a certificate. Never raises (``[]``: no failover is detected
    this time; a certificate compares with ``valid``)."""
    if not any("role" in (e.get("meta") or {}) or e.get("entity_type") == "certificate" for e in entities):
        return []
    try:
        return await db.list_topology_entity_states(provider, org_ref)
    except Exception as exc:  # noqa: BLE001 - best effort
        LOGGER.warning("topology availability: stored roles not read: %s", type(exc).__name__)
        return []


async def _mute_index(
    provider: str | None = None, org_ref: int | None = None, *, now: str | None = None
) -> db.TopologyMuteIndex | None:
    """The mutes and not monitored rules, or ``None`` when they cannot be
    read (then nothing is treated as muted: an alert too many beats a
    silenced outage)."""
    try:
        return await db.load_topology_mute_index(provider, org_ref, now=now)
    except Exception as exc:  # noqa: BLE001 - best effort
        LOGGER.warning("topology availability: mutes not read: %s", type(exc).__name__)
        return None


async def _history_samples(provider: str, org_ref: int, entities: list[dict]) -> list[dict]:
    """The buckets of the vendor history on the snapshot
    (``EntityState.metric_samples``) that start at or after the newest
    sample stored for their entity (``link_metrics.new_samples``), each as
    a sample with its own ``sampled_at``."""
    history = [e for e in entities if e.get("metric_samples")]
    if not history:
        return []
    newest = await db.latest_topology_entity_metric_times(provider, org_ref)
    return [
        {
            "entity_type": e["entity_type"],
            "entity_id": e["entity_id"],
            "sampled_at": s["at"],
            "metrics": {key: s.get(key) for key in SAMPLE_KEYS},
        }
        for e in history
        for s in new_samples(e["metric_samples"], newest.get((str(e["entity_type"]), str(e["entity_id"]))))
    ]


async def metrics_lookback_seconds(provider: str, org_ref: int, now: datetime | None = None) -> int:
    """How far back a collection of ``provider`` reads its links' bucketed
    loss / latency / jitter history (``link_metrics.lookback_since``): the
    time since the newest uplink sample stored for the source, at most
    ``link_metrics.MAX_LOOKBACK_SECONDS``; one hour when none is stored or
    the store cannot be read. Never raises."""
    try:
        stored = await db.latest_topology_entity_metric_times(provider, org_ref, "uplink")
    except Exception as exc:  # noqa: BLE001 - read the default span instead
        LOGGER.warning(
            "topology availability: %s org %s newest sample not read: %s", provider, org_ref, type(exc).__name__
        )
        stored = {}
    return lookback_since(max(stored.values()) if stored else None, now)


async def _record_metrics(provider: str, org_ref: int, entities: list[dict], now: str | None) -> int:
    """Store the latency / jitter / loss and traffic rates the snapshot
    reported for its entities (``EntityState.metrics``; a rate was put on
    the snapshot when it was stored, ``integrations.traffic``), and the new
    buckets of a vendor's history (``EntityState.metric_samples``, each at
    its own time). Named values have their own raw and daily series. Never raises."""
    values = [e for e in entities if e.get("values")]
    if values and provider != "cisco_aci":  # ACI stores scores atomically with the access-checked states.
        try:
            await db.record_topology_entity_values(provider, org_ref, values, now=now)
        except Exception as exc:  # noqa: BLE001 - still store the traffic rates
            LOGGER.warning(
                "topology availability: %s org %s values not recorded: %s", provider, org_ref, type(exc).__name__
            )
    try:
        samples = [e for e in entities if e.get("metrics")]
        samples += await _history_samples(provider, org_ref, entities)
        if not samples:
            return 0
        return await db.record_topology_entity_metrics(provider, org_ref, samples, now=now)
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning(
            "topology availability: %s org %s metrics not recorded: %s", provider, org_ref, type(exc).__name__
        )
        return 0


async def _tracked_entities(provider: str, org_ref: int, fallback: list[dict]) -> list[dict]:
    """Every tracked entity of a source as stored (after a status read
    applied its states), for the down root cause; ``fallback`` when they
    cannot be read. Never raises."""
    try:
        return await db.list_topology_entity_states(provider, org_ref)
    except Exception as exc:  # noqa: BLE001 - the states are already stored
        LOGGER.warning("topology availability: %s org %s states not read: %s", provider, org_ref, type(exc).__name__)
        return fallback


async def check_bigip_attachments(org_ref: int, snapshot: dict) -> None:
    """Finish the profile join before saving a collection or applying it directly."""
    if "_unmatched_profiles" not in snapshot:
        return
    from netcontrol.integrations.bigip.normalize import check_ssl_attachments

    rows = await db.list_topology_entity_states("bigip", org_ref, "certificate") if snapshot["_unmatched_profiles"] else []
    check_ssl_attachments(snapshot, rows)


async def check_sdwan_quality(org_ref: int, snapshot: dict, now: str | None = None) -> dict:
    """Filter the rolling window before saving a collection or applying it directly."""
    if not snapshot.get("_pending_quality"):
        return snapshot
    from netcontrol.integrations.cisco_sdwan.normalize import qualify_history

    stored = await db.list_topology_entity_states("cisco_sdwan", org_ref)
    return qualify_history(snapshot, stored, store_time(parse_time(now) or datetime.now(UTC)))


async def record_snapshot_states(
    provider: str,
    org_ref: int,
    snapshot: dict | None,
    *,
    snapshot_ref: str = "",
    now: str | None = None,
    status_read: bool = False,
    base_snapshot: dict | None = None,
) -> dict[str, Any]:
    """Track the availability of everything ``snapshot`` reports. An entity
    the snapshot no longer reports is deleted when the collection proves it
    is gone (``clean_entity_types``). Never raises.

    ``status_read``: ``snapshot`` was built by a status-only read of the
    source (``netcontrol.routes.source_status``), not a collection: only
    the state of the entities already tracked changes (no entity is added,
    removed or marked missing; see ``apply_topology_entity_states``), no
    measurement is stored, and the down root cause is judged on every
    tracked entity of the source with the dependency graph of
    ``base_snapshot`` (its last collection; ``snapshot`` when not given).
    Alerts, mutes and recoveries work as for a collection."""
    async with AsyncExitStack() as publication:
        return await _record_snapshot_states(
            provider, org_ref, snapshot or {}, snapshot_ref, now, status_read, base_snapshot, publication
        )


async def _record_snapshot_states(
    provider: str, org_ref: int, snapshot: dict, snapshot_ref: str, now: str | None,
    status_read: bool, base_snapshot: dict | None, publication: AsyncExitStack,
) -> dict[str, Any]:
    # A cloud or ACI fabric has no sites behind an ISP.
    has_wan = provider not in CLOUD_PROVIDERS and provider != "cisco_aci"
    if provider == "cisco_aci" and not now:
        # A late or repeated projection is not a fresh APIC observation.
        now = store_time(parse_time(snapshot.get("generated_at")) or datetime.now(UTC))
    read_at = now or store_time(datetime.now(UTC))
    if has_wan:
        await site_wan_links.note_read(provider, org_ref, read_at)
    try:
        if provider == "bigip" and not status_read:
            await check_bigip_attachments(org_ref, snapshot)
        if provider == "cisco_sdwan" and not status_read:
            snapshot = await check_sdwan_quality(org_ref, snapshot, read_at)
        clean = frozenset() if status_read else clean_entity_types(provider, snapshot)
        preserve_unseen = provider == "bigip" and not {"device", "certificate"}.issubset(clean)
        # A tracked link that now reads as an empty port is down, not gone.
        # Read here: without the stored rows such a link would be deleted.
        if snapshot.get("unplugged_uplinks") or (base_snapshot or {}).get("unplugged_uplinks"):
            stored = await db.list_topology_entity_states(provider, org_ref)
            snapshot = with_tracked_unplugged(provider, snapshot, stored)
            if base_snapshot:
                base_snapshot = with_tracked_unplugged(provider, base_snapshot, stored)
        entities = [e.as_dict() for e in extract_entity_states(provider, org_ref, snapshot)]
        # The roles as they were, before this collection overwrites them.
        roles_before = await _stored_roles(provider, org_ref, entities)
        revision = (snapshot.get("collection") or {}).get("access_revision", 0)
        result = await db.apply_topology_entity_states(
            provider,
            org_ref,
            entities,
            org_name=str((snapshot.get("org") or {}).get("name") or ""),
            snapshot_ref=snapshot_ref,
            now=read_at,
            clean_types=clean,
            status_read=status_read,
            preserve_unseen=preserve_unseen,
            access_revision=revision,
        )
        if provider == "cisco_aci":
            # The projection committed and released its row lock. An edit
            # may have won since then. Fence the remaining commits, including
            # score holds, alert delivery and recovery, against another edit.
            await publication.enter_async_context(db.aci_monitoring_lock({org_ref}))
            org = await db.get_meraki_org(org_ref)
            if not org or org["provider"] != provider or org["options"].get("_access_revision", 0) != revision:
                raise db.MerakiOrgChanged
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("topology availability: %s org %s not recorded: %s", provider, org_ref, type(exc).__name__)
        return {
            "tracked": 0,
            "transitions": [],
            "alerts": [],
            "recoveries": [],
            "alerted": 0,
            "muted_alerts": 0,
            "removed": 0,
            "failovers": [],
            "expiries": [],
        }
    if not status_read:
        await _record_metrics(provider, org_ref, entities, now)
        if provider == "cisco_aci":
            from netcontrol.routes.entity_values import record_aci_values

            await record_aci_values(org_ref, snapshot, now=read_at)
        if has_wan:
            await site_wan_links.record(provider, org_ref, snapshot, entities, clean=clean)
    removed = await finish_removal(result["removed"])
    if "device" in clean:
        await _drop_site_mutes_of_gone_sites(provider, org_ref, snapshot)
    alerted = muted = held = 0
    changes = failovers(entities, roles_before)
    expiries, renewed = certificate_changes(entities, roles_before)
    # Down root cause: what is down behind another entity or inventory host.
    cause_snapshot, cause_entities = snapshot, entities
    if status_read or preserve_unseen:
        cause_snapshot, cause_entities = base_snapshot or snapshot, await _tracked_entities(provider, org_ref, entities)
    cause = await entity_root_cause.evaluate(
        provider,
        org_ref,
        cause_snapshot,
        cause_entities,
        [(t["entity_type"], t["entity_id"]) for t in result["alerts"]],
    )
    released = [{**r, "org_name": str((snapshot.get("org") or {}).get("name") or "")} for r in cause.released]
    alerts = result["alerts"] + released
    # Before the recoveries: what a rule matches from now on closes with no notice.
    try:
        await close_not_monitored(provider, org_ref, now=now)
    except Exception as exc:  # noqa: BLE001 - the next pass closes them
        LOGGER.warning("topology availability: not monitored alerts not closed: %s", type(exc).__name__)
    # Before the alerts and recoveries: a flapping entity raises neither.
    flapping_now = await evaluate_flapping(provider, org_ref, now=now, behind=cause.held)
    index = await _mute_index(provider, org_ref, now=now) if alerts or changes or expiries else None
    metas = {(e["entity_type"], e["entity_id"]): e.get("meta") or {} for e in entities}
    # The Meraki alerts that may explain a Meraki state alert, read once.
    incident_rows = (
        await meraki_incident_evidence.load_rows(org_ref, now or datetime.now(UTC))
        if provider == "meraki" and any(t["entity_type"] != "certificate" for t in alerts)
        else None
    )
    down = [
        t
        for t in alerts
        if t["entity_type"] != "certificate"
        and t["new_state"] == "down"
        and (t["entity_type"], t["entity_id"]) not in cause.held
        and (t["entity_type"], t["entity_id"]) not in flapping_now
        and not (index and index.covered({**t, "meta": metas.get((t["entity_type"], t["entity_id"]), {})}))
    ]
    org_name = str((snapshot.get("org") or {}).get("name") or "")
    # Why the sites (by their appliance) and uplinks about to alert are likely down.
    regional = await site_wan_links.outages(provider, org_ref, down, now=read_at) if has_wan else {}
    outage_causes = await alert_outage_cause.causes(down, snapshot, now=now, regional=regional)
    summed, woken = await _down_summary(
        provider,
        org_ref,
        org_name,
        [
            {
                **t,
                "behind_note": cause.notes.get((t["entity_type"], t["entity_id"]), ""),
                "meta": metas.get((t["entity_type"], t["entity_id"]), {}),
            }
            for t in down
        ],
    )
    # The summed ones first: stored before any notice wakes a sender, which
    # records the summary on their timelines.
    for t in sorted(alerts, key=lambda a: dedup_key(a) not in summed):
        if t["entity_type"] == "certificate":
            continue  # its expiry tier alerts instead (below)
        if (t["entity_type"], t["entity_id"]) in cause.held:
            held += 1  # down behind another: the root cause's alert names it
            continue
        if (t["entity_type"], t["entity_id"]) in flapping_now:
            continue  # its flapping alert stands for it
        if index and index.covered({**t, "meta": metas.get((t["entity_type"], t["entity_id"]), {})}):
            # Muted or not monitored: the transition and alert_state are stored; nothing is raised.
            muted += 1
            continue
        try:
            await _raise_alert(
                {
                    **t,
                    "behind_note": cause.notes.get((t["entity_type"], t["entity_id"]), ""),
                    "meta": metas.get((t["entity_type"], t["entity_id"]), {}),
                    **({"incident_rows": incident_rows} if provider == "meraki" else {}),
                    "outage_cause": outage_causes.get((t["entity_type"], t["entity_id"])),
                },
                folded=dedup_key(t) in summed,
            )
            alerted += 1
        except Exception as exc:  # noqa: BLE001 - delivery must never break the collection
            LOGGER.warning("topology availability: alert for %s failed: %s", dedup_key(t), type(exc).__name__)
    notification_channels.wake_channels(woken)
    for change in changes:
        LOGGER.info(
            "topology availability: %s failed over (%s -> %s)",
            dedup_key(change),
            change["old_role"],
            change["new_role"],
        )
        if index and index.covered(change):
            muted += 1
            continue
        try:
            await _raise_failover({**change, "org_name": org_name})
            alerted += 1
        except Exception as exc:  # noqa: BLE001 - delivery must never break the collection
            LOGGER.warning(
                "topology availability: failover alert for %s failed: %s", dedup_key(change), type(exc).__name__
            )
    for change in expiries:
        LOGGER.info(
            "topology availability: %s certificate %s (was %s)",
            dedup_key(change),
            change["new_tier"],
            change["old_tier"],
        )
        if index and index.covered(change):
            muted += 1
            continue
        try:
            await _raise_expiry({**change, "org_name": org_name})
            alerted += 1
            await _resolve_expiry(change)  # the alert of the tier it left
        except Exception as exc:  # noqa: BLE001 - delivery must never break the collection
            LOGGER.warning(
                "topology availability: expiry alert for %s failed: %s", dedup_key(change), type(exc).__name__
            )
    for change in renewed:
        await _resolve_expiry(change, notify=True)
    for t in result["recoveries"]:
        LOGGER.info("topology availability: %s recovered (%s -> up)", dedup_key(t), t["old_state"])
        try:
            # The state alert of an inventory host closes with a recovery
            # notice; an entity without a host alerted by notification only.
            # With no host, a stored alert (one with an outage cause, or a
            # down summary's) closes silently: no recovery notice, as for one
            # that alerted by notification only.
            await db.resolve_monitoring_alerts(dedup_key(t), "auto-resolved", notify=bool(t.get("host_id")))
        except Exception as exc:  # noqa: BLE001 - delivery must never break the collection
            LOGGER.warning("topology availability: resolving %s failed: %s", dedup_key(t), type(exc).__name__)
    if has_wan:
        # What was only learned since an outage ended: its cause may be power.
        await outage_review.review(provider, org_ref, now=read_at)
        # The open alerts of every source: this read may have added sites to an outage.
        await site_wan_links.refresh_alerts(provider, org_ref, now=read_at)
        # What outside sources report of those outages; does not wait for them.
        await outage_sources.start(now=read_at)
    if result["transitions"]:
        LOGGER.info(
            "topology availability: %s org %s: %s entities, %s change(s), %s alert(s)",
            provider,
            org_ref,
            result["tracked"],
            sum(1 for t in result["transitions"] if not t["baseline"]),
            alerted,
        )
    return {
        **result,
        "alerted": alerted,
        "muted_alerts": muted,
        "held_behind": held,
        "removed": removed,
        "failovers": changes,
        "expiries": expiries,
    }


# ── Mutes ────────────────────────────────────────────────────────────────────

MUTED_BY = "muted"


async def mute_entities(mute: dict) -> int:
    """After ``mute`` was created: acknowledge as ``muted`` the open alerts of
    every entity of its source the mutes now cover (the tracker's ``topo:``
    alerts, the security event alerts of a muted device's source and, for
    Meraki, the open Meraki alerts of those devices and networks; the open
    vendor feed alerts of the entities and sites they cover). Only the
    mute's ``provider`` and ``org_ref`` are read, so after several mutes of
    one source a single call covers them all. Returns how many monitoring
    alerts were acknowledged."""
    provider, org_ref = str(mute["provider"]), int(mute["org_ref"])
    index = await db.load_topology_mute_index(provider, org_ref)
    acknowledged = 0
    device_muted = False
    for row in await db.list_topology_entity_states(provider, org_ref):
        if index.match(row):
            device_muted = device_muted or row.get("entity_type") == "device"
            for key in alert_keys(row):
                acknowledged += await db.resolve_monitoring_alerts(key, MUTED_BY, notify=False)
    if device_muted:
        # The security event (IDS) alerts of the source's device.
        from netcontrol.routes.security_events import mute_source_alerts

        acknowledged += await mute_source_alerts(provider, org_ref)
    if provider == "meraki":
        # Imported here: meraki_alerts imports this package's routes.
        from netcontrol.routes import meraki_alerts

        async with meraki_alerts._APPLY_LOCK:
            for alert in await db.list_meraki_alerts(org_ref=org_ref, limit=5000):
                if not meraki_alerts._muted(alert, index):
                    continue
                key = str(alert["alert_key"])
                acknowledged += await db.resolve_monitoring_alerts(meraki_alerts.dedup_key(key), MUTED_BY, notify=False)
                await db.set_meraki_alert_raised(key, str(alert.get("severity") or ""), MUTED_BY, alert.get("host_id"))
    # Imported here: vendor_alerts imports this module.
    from netcontrol.routes import vendor_alerts

    acknowledged += await vendor_alerts.mute_covered(provider, org_ref, index)
    return acknowledged


# ── Not monitored ────────────────────────────────────────────────────────────

NOT_MONITORED_BY = "auto-resolved (not monitored)"
# How a vendor feed alert of something not monitored was handled (``alert_via``).
VIA_NOT_MONITORED = "not_monitored"


async def close_not_monitored(
    provider: str | None = None, org_ref: int | None = None, *, now: str | None = None
) -> int:
    """Close, with no recovery notice, the open alerts of every entity a
    rule marks as not monitored (of one source when given): the alerts
    ``mute_entities`` closes, the SLA alerts of the entities and the DHCP
    pool alerts of Meraki devices. Run after each collection and every
    minute (``netcontrol.routes.metrics_engine``): an entity can start to
    match with no collection (down for long enough) and a pass that was cut
    short is made up for. Returns how many monitoring alerts were closed."""
    index = await db.load_topology_mute_index(provider, org_ref, now=now)
    if not index.has_rules:
        return 0
    # Imported here: they import this module.
    from netcontrol import dhcp_pools
    from netcontrol.routes import meraki_alerts, security_events, topology_sla, vendor_alerts

    closed = 0
    rows = index.not_monitored()
    if rows:
        keys = {key for row in rows for key in alert_keys(row)}
        refs = {entity_subject_ref(row) for row in rows}
        open_keys = await db.list_open_monitoring_alert_keys(None, alert_type=ALERT_TYPE, include_held=True)
        found = [key for key in open_keys if key in keys]
        open_keys = await db.list_open_monitoring_alert_keys(
            None, alert_type=topology_sla.ALERT_TYPE, include_held=True
        )
        found += [key for key in open_keys if topology_sla.entity_ref_of(key) in refs]
        found += await dhcp_pools.open_device_alert_keys(rows)
        for key in sorted(found):
            closed += await db.resolve_monitoring_alerts(key, NOT_MONITORED_BY, notify=False)
        closed += await security_events.close_not_monitored(rows)
    if provider in (None, meraki_alerts.PROVIDER_MERAKI):
        closed += await meraki_alerts.close_not_monitored(index, org_ref)
    closed += await vendor_alerts.close_not_monitored(index, provider, org_ref)
    if closed:
        LOGGER.info("topology availability: closed %s alert(s) of entities not monitored", closed)
    return closed


# ── Removal ──────────────────────────────────────────────────────────────────


async def finish_removal(rows: list[dict]) -> int:
    """After entities were deleted because the vendor no longer has them:
    acknowledge their open alerts as ``auto-resolved``. Sends no
    notification. Returns the number of entities removed."""
    for row in rows:
        # The state alert is open only with an alert_state; a failover
        # alert may be open whatever the state.
        keys = alert_keys(row)[0 if row.get("alert_state") else 1 :]
        try:
            for key in keys:
                await db.resolve_monitoring_alerts(key, "auto-resolved", notify=False)
        except Exception as exc:  # noqa: BLE001 - best effort
            LOGGER.warning("topology availability: clearing %s failed: %s", dedup_key(row), type(exc).__name__)
    if rows:
        LOGGER.info("topology availability: %s entities removed (gone at the vendor)", len(rows))
    return len(rows)


async def _drop_site_mutes_of_gone_sites(provider: str, org_ref: int, snapshot: dict) -> None:
    """Delete the site mutes of sites the snapshot's site list no longer has
    (named as ``extract_entity_states`` names them: name, else id)."""
    names = [
        str(site.get("name") or "").strip() or str(site.get("id") or "").strip()
        for site in snapshot.get("sites") or []
        if isinstance(site, dict)
    ]
    try:
        await db.delete_topology_site_mutes_except(provider, org_ref, names)
    except Exception as exc:  # noqa: BLE001 - best effort
        LOGGER.warning("topology availability: site mutes not pruned: %s", type(exc).__name__)


# ── Dashboard ────────────────────────────────────────────────────────────────

# Most entities have no inventory host, so they never become a monitoring
# alert; the Dashboard lists the worst of them next to the host alerts.
DASHBOARD_PROBLEM_LIMIT = 50
_COUNTED_STATES = ("up", "degraded", "down", "unknown")
_UNCOUNTED = ("muted", "not_monitored")
_PROBLEM_STATES = ("down", "degraded")


def _state_counts() -> dict[str, int]:
    return dict.fromkeys((*_COUNTED_STATES, *_UNCOUNTED), 0)


async def dashboard_topology_summary(limit: int = DASHBOARD_PROBLEM_LIMIT) -> dict[str, Any]:
    """The current state of every tracked entity, for ``GET /api/dashboard``:
    counts in total, per provider and per source and entity type
    (``by_source``: one ``{provider, org_ref, entity_type, up, degraded,
    down, unknown, muted, not_monitored}`` row per type a source has, for the Dashboard's
    integration cards), and the down / degraded entities (down first, the
    most recent change first, at most ``limit``). A muted entity that is
    down or degraded is counted under ``muted`` instead and is no problem;
    one that is up or unknown is counted under its state. One a rule marks as
    not monitored is counted under ``not_monitored`` whatever its state, and
    is no problem. The AWS, Azure and
    GCP accounts of one cloud share one ``org_ref``: their discoveries are
    recorded as one snapshot per cloud."""
    totals = _state_counts()
    by_provider: dict[str, dict[str, int]] = {}
    by_source: dict[tuple[str, int, str], dict[str, int]] = {}
    for row in await db.count_topology_entity_states():
        state = row["state"] if row["state"] in _COUNTED_STATES else "unknown"
        totals[state] += row["count"]
        by_provider.setdefault(row["provider"], _state_counts())[state] += row["count"]
        key = (row["provider"], row["org_ref"], row["entity_type"])
        by_source.setdefault(key, _state_counts())[state] += row["count"]
    index = await _mute_index()
    if index:

        def move(row: dict, to: str) -> None:
            for counts in (
                totals,
                by_provider.setdefault(row["provider"], _state_counts()),
                by_source.setdefault((row["provider"], row["org_ref"], row["entity_type"]), _state_counts()),
            ):
                counts[row["state"] if row["state"] in _COUNTED_STATES else "unknown"] -= 1
                counts[to] += 1

        problems = []
        for row in await db.list_topology_entity_states(states=_PROBLEM_STATES, worst_first=True):
            if index.match(row):
                move(row, "muted")
            elif not index.match_rule(row):
                problems.append(row)
        for row in index.not_monitored():
            if row["state"] not in _PROBLEM_STATES or not index.match(row):
                move(row, "not_monitored")
        problems = problems[: max(0, int(limit))]
    else:
        problems = await db.list_topology_entity_states(states=_PROBLEM_STATES, worst_first=True, limit=limit)
    return {
        "entity_counts": {**totals, "total": sum(totals.values())},
        "by_provider": by_provider,
        "by_source": [
            {"provider": provider, "org_ref": org_ref, "entity_type": entity_type, **counts}
            for (provider, org_ref, entity_type), counts in sorted(by_source.items())
        ],
        "problem_count": totals["down"] + totals["degraded"],
        "problems": [
            {
                "provider": row["provider"],
                "provider_label": PROVIDER_LABELS.get(row["provider"], row["provider"]),
                "org_ref": row["org_ref"],
                "org_name": row.get("org_name") or "",
                "entity_type": row["entity_type"],
                "type_label": TYPE_LABELS.get(row["entity_type"], row["entity_type"]),
                "entity_id": row["entity_id"],
                "name": row.get("name") or row["entity_id"],
                "site": row.get("site") or "",
                "host_id": row.get("host_id"),
                "state": row["state"],
                "raw_status": row.get("raw_status") or "",
                "since": row.get("state_since") or None,
            }
            for row in problems
        ],
    }
