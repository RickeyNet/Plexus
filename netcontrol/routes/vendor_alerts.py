"""Vendor alert feeds: near-real-time alerts read from a vendor's API feed.

A vendor-neutral pipeline over one store (``routes.db.vendor_alerts``,
migration 0132). A *provider* (:class:`FeedProvider`, registered with
:func:`register`) knows how to list its sources and read one page of its
feed from a cursor; everything else is shared:

  - **Poll.** ``_vendor_alert_poll_loop`` in ``netcontrol.app`` calls
    :func:`run_due_cycles` every ``TICK_SECONDS``; each provider whose
    interval (default 60 s, 30 to 3600) has passed and whose polling is on
    gets :func:`run_poll_cycle`. Each source of the provider not opted out
    is polled in turn: cursor feeds read at most ``MAX_PAGES_PER_POLL`` pages per cycle, the
    cursor stored after every page once its events are stored (a restart
    neither replays nor skips; a replayed page is deduplicated anyway). A
    source is polled by one app worker at a time (a lease on its feed row,
    ``lease_seconds``) and once per interval whichever worker does it (its
    stored ``last_poll_at``); a failure backs it off exponentially (an access or
    feed refusal up to hourly, anything else up to ten minutes), stored on
    the feed row so every worker sees it; it never stops the other sources.
    A refusal is logged once when it starts, not every cycle.
  - **Alerts.** :func:`ingest` stores the alert events and raises each new
    warning or critical alert once, server-side: on the inventory host the
    entity matches (by Socket / device serial, else the host the topology
    availability tracker matched to the entity or to a device of its site)
    as a monitoring alert (alert type ``vendor_alert``), otherwise as a
    monitoring alert with no host (``topology_availability.deliver_alert``);
    either way its subject is the feed entry (``subject_kind``
    ``vendor_alert``, ``subject_ref`` ``<provider>:<alert key>``), and
    clearing it sends a recovery notice. It is cleared (acknowledged ``auto-resolved``) when its row resolves: a
    recovery event or the condition clearing in the tracker
    (:func:`resolve_cleared`). A one-shot event's open TTL
    (``open_ttl_hours``) or its source no longer being polled closes it
    without a recovery notice, resolved by Plexus, not the source.
  - **No double notification with the availability tracker.** An alert
    whose ``tracker_scope`` is ``entity`` stands for that tracker entity
    (a Cato site); ``site_links`` for the uplinks, tunnels and links of its
    site. Such an alert is recorded without a notification (``alert_via``
    ``topology``) when the tracker already alerted on what it stands for
    (the entity down or degraded with an alert raised), and the tracker
    does not alert on an entity an open vendor alert already notified
    (``vendor_alert_covers_entity``). The same rule as the Meraki feed's
    device-down alerts.
  - **No second alert on a host reported down.** Such an alert whose
    inventory host Plexus polls and already reports down (a Cato Socket
    polled over SNMP, say) is the same outage as that host's down alert,
    also when the event arrives before any collection has seen the entity
    down: it is recorded without an alert or a notification (``alert_via``
    ``host_down``). Once the host answers again, the tracker alerts on the
    entity if a collection still shows it down (no open vendor alert
    notified it).
  - **Mutes.** A topology mute of the entity or its site covers the alert:
    stored with ``alert_via`` ``muted`` and not raised; creating a mute
    acknowledges the open ones (:func:`mute_covered`).
  - **Security events.** A provider may return security events too; they go
    to the vendor-neutral security event store (``security_events.
    record_events``), grouped per site so each gets its inventory host and
    its own mute.

What a new provider implements (in its own module, which calls
:func:`register` at import and is imported by :func:`providers`; see
``netcontrol.routes.cato_alerts``): a :class:`FeedProvider` with ``provider``
(the topology provider key), ``label``, ``feed`` (the cursor's name),
``list_sources`` (the sources: ``id``, ``name``, ``has_api_key``),
``read_pages(source, cursor, max_pages)`` (an async iterator of
:class:`FeedPage`: the new cursor, the alert events, the security events,
how many records were read) and ``describe_error(exc)`` (a
:class:`FeedError`: the text shown to the administrator, a short
``feed_status`` and whether it is an access problem backed off hourly).
Each alert event carries ``key`` (unique per provider; build it from the
source, the entity and the condition), ``state`` (``open`` /
``resolved``), ``org_ref``, ``org_name``, ``entity_type`` / ``entity_id``
(as the tracker names the entity, when it tracks it), ``entity_name``,
``site``, ``serial``, ``condition``, ``event_type``, ``event_sub_type``,
``title``, ``message``, ``severity`` (``critical`` / ``warning`` /
``info``: info is stored and listed only), ``started_at`` or
``resolved_at`` (UTC text), ``auto_expire`` (no recovery event exists),
``tracker_scope`` (``""``, ``entity`` or ``site_links``),
``vendor_event_id`` and a small ``detail``.

Current-state providers (``current_state=True``: AWS and Azure, see
``netcontrol.routes.aws_alerts`` and ``azure_alerts``) read what is wrong *now* rather than a
stream of events. Their pages declare ``complete_scopes``: key prefixes
whose open set the page holds in full (one region's CloudWatch alarms, one
subscription's fired alerts). After the page is stored, every open alert of
the provider whose key starts with such a prefix and that the page neither
reports open nor lists in ``unknown_keys`` (state not determined: left as
it is) is resolved (:func:`resolve_absent`). A scope whose read failed, or
was cut short by a page bound, is not declared complete, so a failed or
partial read never resolves anything. A page's ``notes`` (a part refused,
a region that failed) are shown as the source's status
(``feed_status`` ``partial``) without backing the source off. Such a
provider may also declare ``parts`` (each can be switched off in its
settings, ``disabled_parts``) and its own ``defaults`` (a longer interval).
Its events are ``observed`` (open now, whenever they began): a resolved
row the read reports again opens again, whatever its start time. Its keys
start with ``<provider>:<source id>:``, so the open alerts of a source that
is no longer polled (an account removed, disabled or opted out) are
resolved at the next cycle (:func:`resolve_orphaned`).

APIC also reads current state, but publishes batches only after the whole
partition passes validation. It declares no complete scopes, never infers
recovery from the tracker or an opt-out, and uses its scan ID as the cursor.

Object scope: a caller limited to selected inventory groups lists only the
alerts raised on an inventory host it may read (a monitoring alert with no
host is for unrestricted callers only).
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from netcontrol.integrations.azure import alerts as azure_alerts
from netcontrol.integrations.meraki.enrich import load_inventory_index
from netcontrol.integrations.meraki.normalize import InventoryIndex
from netcontrol.integrations.provider_keys import FABRIC_PROVIDERS
from netcontrol.maintenance_schedule import suppression_matches
from netcontrol.object_scope import readable_host_ids, scoped
from netcontrol.routes.entity_root_cause import reported_down_hosts
from netcontrol.routes.shared import _audit, _corr_id, _session_user, admin_session
from netcontrol.routes.topology_availability import (
    NOT_MONITORED_BY,
    PROVIDER_LABELS,
    VIA_NOT_MONITORED,
    _mute_index,
    deliver_alert,
    entity_subject_ref,
    flapping_entities,
)
from netcontrol.telemetry import configure_logging

router = APIRouter()
admin_router = APIRouter()
LOGGER = configure_logging("plexus.vendor_alerts")

ALERT_TYPE = "vendor_alert"
CONFIG_SETTING = "vendor_alert_feeds"
MUTED_BY = "muted"
# How an alert about an inventory host already reported down was handled
# (``alert_via``): that host's own down alert stands for it.
VIA_HOST_DOWN = "host_down"
# Closed without a recovery: no notice, and the page does not say the source cleared it.
ORPHANED_BY = "auto-resolved (source no longer polled)"
EXPIRED_BY = "auto-resolved (expired)"
TICK_SECONDS = 15
MIN_INTERVAL, MAX_INTERVAL = 30, 3600
MAX_PAGES_PER_POLL = 5
LEASE_SECONDS = 300
# Back-off caps: an access or feed refusal is retried at most hourly,
# anything else (unreachable, rate limited) every ten minutes.
MAX_BACKOFF_AUTH = 3600
MAX_BACKOFF_OTHER = 600
# The ``severity`` filter of the alert lists (this feed's and Meraki's): one
# severity, or empty for all.
SEVERITY_FILTER_RE = r"^(critical|warning|info)?$"
DEFAULTS: dict[str, Any] = {
    "poll_enabled": True,
    "interval_seconds": 60,
    "excluded_sources": [],
    # A one-shot alert (no recovery event exists) is closed after this long.
    "open_ttl_hours": 24,
    # Store the feed's security events (Cato IPS) as security events.
    "security_events": True,
}
_FMT = "%Y-%m-%d %H:%M:%S"
_LINK_TYPES = ("uplink", "tunnel", "link")
_PROBLEM_STATES = ("down", "degraded")

# One owner name per app process: the feed lease is taken in its name.
OWNER = f"{socket.gethostname()[:40]}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
# One writer of the alert rows at a time in this process.
_APPLY_LOCK = asyncio.Lock()
_CYCLE_LOCKS: dict[str, asyncio.Lock] = {}
_LAST_CYCLE: dict[str, float] = {}
_CONFIG: dict[str, dict[str, Any]] = {}


@dataclass
class FeedPage:
    """One page a provider read: the cursor after it, the alert events, the
    security events and how many records it held."""

    cursor: str
    alerts: list[dict] = field(default_factory=list)
    security: list[dict] = field(default_factory=list)
    records: int = 0
    last_event_at: str = ""
    # Current-state providers: key prefixes whose complete open set this
    # page holds, keys whose state could not be determined (neither opened
    # nor resolved) and what to show the administrator about the read.
    complete_scopes: list[str] = field(default_factory=list)
    unknown_keys: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    aci_source: dict | None = None


class FeedError(Exception):
    """A read that failed: ``text`` for the administrator, ``feed_status``
    (``no_access``, ``refused``, ``rate_limited``, ``unreachable``,
    ``error``), ``access`` (back off hourly)."""

    def __init__(self, text: str, feed_status: str = "error", *, access: bool = False) -> None:
        super().__init__(text)
        self.text = text
        self.feed_status = feed_status
        self.access = access


@dataclass(frozen=True)
class FeedProvider:
    provider: str
    label: str
    feed: str
    list_sources: Callable[[], Awaitable[list[dict]]]
    read_pages: Callable[[dict, str, int], AsyncIterator[FeedPage]]
    describe_error: Callable[[Exception], FeedError]
    description: str = ""
    # A current-state read (see the module docstring): no cursor to position.
    current_state: bool = False
    # Settings that differ from ``DEFAULTS`` for this provider.
    defaults: dict[str, Any] = field(default_factory=dict)
    # ``(key, label)`` of the parts of the feed that can be switched off.
    parts: tuple[tuple[str, str], ...] = ()
    # Some feeds share outage notifications with the tracker, but only a
    # vendor revision can clear their alarms.
    tracker_recovery: bool = True
    # A historical window can already report events on its first read.
    backfills: bool = False
    lease_seconds: int = LEASE_SECONDS


_PROVIDERS: dict[str, FeedProvider] = {}


def register(provider: FeedProvider) -> None:
    _PROVIDERS[provider.provider] = provider


def providers() -> dict[str, FeedProvider]:
    """The registered providers (the built-in ones are imported here)."""
    # Imported here: each provider module imports this one.
    from netcontrol.routes import aws_alerts, azure_alerts, cato_alerts, cisco_aci_alerts, cisco_sdwan_alerts  # noqa: F401

    return _PROVIDERS


def _provider_or_404(name: str) -> FeedProvider:
    found = providers().get(str(name))
    if found is None:
        raise HTTPException(status_code=404, detail="Unknown alert feed")
    return found


def _now() -> str:
    return datetime.now(UTC).strftime(_FMT)


def dedup_key(alert_key: str) -> str:
    return f"{ALERT_TYPE}:{alert_key}"


def backoff_delay(failures: int, interval: int, cap: int) -> float:
    """Seconds to wait after ``failures`` failures in a row: the interval
    doubled per failure (at most 2^10), at most ``cap``. Shared with the
    Meraki alert poll."""
    return float(min(cap, int(interval) * 2 ** int(min(max(1, failures), 10))))


async def clear_monitoring_alerts(
    keys: list[str], resolved_by: str = "auto-resolved", *, notify: bool = True
) -> int:
    """Acknowledge the open monitoring alerts with these dedup keys (their
    condition cleared). ``notify=False`` for a close that is not a recovery
    (no recovery notice). Never raises; returns how many were open. Shared
    with the Meraki alert feed."""
    cleared = 0
    for key in keys:
        try:
            cleared += await db.resolve_monitoring_alerts(key, resolved_by, notify=notify)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("alert feeds: clearing an alert failed: %s", type(exc).__name__)
    return cleared


# ── Settings ─────────────────────────────────────────────────────────────────


def defaults_for(feed: FeedProvider | None) -> dict[str, Any]:
    """The default settings of a provider: ``DEFAULTS`` with its own
    ``defaults``, and ``disabled_parts`` when it has parts."""
    cfg = dict(DEFAULTS)
    if feed is not None:
        cfg.update(feed.defaults)
        if feed.parts:
            cfg["disabled_parts"] = []
    return cfg


def sanitize_config(data: dict | None, feed: FeedProvider | None = None) -> dict[str, Any]:
    cfg = defaults_for(feed)
    if not isinstance(data, dict):
        return cfg
    if feed is not None and feed.parts:
        known = [key for key, _label in feed.parts]
        wanted = {str(p) for p in data.get("disabled_parts") or [] if isinstance(p, str)}
        cfg["disabled_parts"] = [key for key in known if key in wanted]
    for flag in ("poll_enabled", "security_events"):
        if flag in data:
            cfg[flag] = bool(data[flag])
    for name, low, high in (("interval_seconds", MIN_INTERVAL, MAX_INTERVAL), ("open_ttl_hours", 1, 24 * 30)):
        try:
            cfg[name] = max(low, min(high, int(data.get(name, cfg[name]))))
        except TypeError, ValueError:
            pass
    refs: list[int] = []
    for ref in data.get("excluded_sources") or []:
        try:
            value = int(ref)
        except TypeError, ValueError:
            continue
        if value > 0 and value not in refs:
            refs.append(value)
    cfg["excluded_sources"] = sorted(refs)
    return cfg


def config(provider: str) -> dict[str, Any]:
    return _CONFIG.get(provider) or defaults_for(_PROVIDERS.get(provider))


def part_enabled(provider: str, part: str) -> bool:
    """Whether a part of a provider's feed is switched on."""
    return part not in (config(provider).get("disabled_parts") or [])


async def load_settings() -> None:
    """Load the stored settings of every provider at startup."""
    stored = await db.get_auth_setting(CONFIG_SETTING)
    known = providers()
    _CONFIG.clear()
    if isinstance(stored, dict):
        for name, cfg in stored.items():
            _CONFIG[str(name)] = sanitize_config(cfg, known.get(str(name)))


async def _save_settings() -> None:
    await db.set_auth_setting(CONFIG_SETTING, {k: dict(v) for k, v in _CONFIG.items()})


# ── Raising alerts ───────────────────────────────────────────────────────────


def _entity(row: dict) -> dict:
    return {
        "provider": str(row.get("provider") or ""),
        "org_ref": int(row.get("org_ref") or 0),
        "entity_type": str(row.get("entity_type") or ""),
        "entity_id": str(row.get("entity_id") or ""),
        "site": str(row.get("site") or ""),
        "meta": {},
    }


def entity_key(row: dict) -> str:
    """The key of the tracked entity a feed entry is about
    (``<provider>:<org_ref>:<entity_type>:<entity_id>``, its detail view
    ``?entity=``), or '' when the provider does not name one."""
    if not row.get("entity_type") or not row.get("entity_id"):
        return ""
    return entity_subject_ref(_entity(row))


def muted(row: dict, index: db.TopologyMuteIndex | None) -> dict | None:
    """The topology mute covering an alert row: a mute of its entity, or of
    its site."""
    if not index:
        return None
    entity = _entity(row)
    return index.match(entity) or index.match_site(entity["provider"], entity["org_ref"], entity["site"])


def not_monitored(row: dict, index: db.TopologyMuteIndex | None) -> dict | None:
    """The rule marking what an alert row is about as not monitored: its
    entity, or its site when it names no entity. An alert of the whole
    account is about neither."""
    if not index or not index.has_rules:
        return None
    entity = _entity(row)
    if not entity["entity_type"] or not entity["entity_id"]:
        return index.match_rule_site(entity["provider"], entity["org_ref"], entity["site"])
    return index.match_rule({**entity, "name": str(row.get("entity_name") or "")})


def tracker_covered(row: dict, tracked: list[dict]) -> bool:
    """Whether the availability tracker already alerted on what this alert
    stands for (its ``tracker_scope``). Pure."""
    scope = str(row.get("tracker_scope") or "")
    if not scope:
        return False
    for t in tracked:
        if not t.get("outage_open", t.get("state") in _PROBLEM_STATES and t.get("alert_state")):
            continue
        if scope == "entity" and (t.get("entity_type"), t.get("entity_id")) == (
            row.get("entity_type"),
            row.get("entity_id"),
        ):
            return True
        if scope == "site_links" and t.get("entity_type") in _LINK_TYPES and t.get("site") == row.get("site"):
            return True
    return False


def host_id_for(row: dict, index: InventoryIndex | None, tracked: list[dict]) -> int | None:
    """The inventory host of an alert: by serial, else the host the tracker
    matched to its entity, else to a device of its site. Pure."""
    if row.get("provider") in FABRIC_PROVIDERS:
        # Only the explicit import link. The fabric-local IP or a host at
        # the same site would give unrelated readers access to this alarm.
        if index is None or row.get("entity_type") != "device":
            return None
        host = index.match_source(row["provider"], int(row["org_ref"]), str(row["entity_id"]))
        return int(host["id"]) if host else None
    serial = str(row.get("serial") or "")
    if serial and index is not None:
        host = index.match(serial=serial)
        if host:
            return int(host["id"])
    for t in tracked:
        if (t.get("entity_type"), t.get("entity_id")) == (row.get("entity_type"), row.get("entity_id")):
            if t.get("host_id"):
                return int(t["host_id"])
    site = str(row.get("site") or "")
    devices = sorted(
        (
            t
            for t in tracked
            if t.get("entity_type") == "device" and t.get("host_id") and site and t.get("site") == site
        ),
        key=lambda t: str(t.get("entity_id") or ""),
    )
    return int(devices[0]["host_id"]) if devices else None


def message_of(row: dict) -> str:
    provider = str(row.get("provider") or "")
    where = PROVIDER_LABELS.get(provider, provider)
    if row.get("org_name"):
        where = f"{where} {row['org_name']}"
    text = f"{where}: {row.get('title') or row.get('condition')}"
    if row.get("entity_name"):
        text += f" on {row['entity_name']}"
    notice = azure_alerts.backup_notice(row.get("detail")) if row.get("provider") == "azure" else ""
    if notice:
        # What Azure reported of a failed backup, or that it gave no reason:
        # before the rule's own description, which a long one could cut off.
        text += f" ({notice})"
    if row.get("message") and row.get("message") != row.get("title"):
        # After the Azure notice a bare ": ..." would read as more of what
        # Azure said about the failure, so the rule's text is labelled.
        text += f". Rule description: {row['message']}" if notice else f": {row['message']}"
    return text[:1000]


async def _tracked(provider: str, org_ref: int, cache: dict[int, list[dict]]) -> list[dict]:
    if org_ref not in cache:
        try:
            tracked = await db.list_topology_entity_states(provider, org_ref)
            if provider in FABRIC_PROVIDERS:
                # These providers persist even hostless outages. A baseline
                # down can have alert_state without any alert, and a lost
                # Manager can leave an actual alert open in unknown state.
                open_keys = {a["dedup_key"] for a in await db.list_unresolved_entity_alerts([provider])}
                for entity in tracked:
                    entity["outage_open"] = f"topo:{entity_subject_ref(entity)}" in open_keys
            cache[org_ref] = tracked
        except Exception as exc:  # noqa: BLE001 - match without the tracker
            if provider == "cisco_aci":
                raise
            LOGGER.warning("alert feeds: tracked entities not read: %s", type(exc).__name__)
            cache[org_ref] = []
    return cache[org_ref]


@dataclass
class _FaultCoverage:
    outages: set[tuple[str, str]]
    down_hosts: dict[int, str]
    suppressions: list[dict]


async def _fault_coverage(alerts: list[dict]) -> _FaultCoverage:
    """Index once per APIC batch instead of scanning the fabric for each fault."""
    coverage = _FaultCoverage(set(), {}, await db.get_active_alert_suppressions())
    if any(a["tracker_scope"] for a in alerts):
        ref = int(alerts[0]["org_ref"])
        tracked = await _tracked("cisco_aci", ref, {})
        coverage.outages = await flapping_entities("cisco_aci", ref, tracked)
        coverage.outages.update((t["entity_type"], t["entity_id"]) for t in tracked if t["outage_open"])
        coverage.down_hosts = await reported_down_hosts()
    return coverage


async def _raise(
    row: dict, index: InventoryIndex | None, tracked: list[dict], *, coverage: _FaultCoverage | None = None,
) -> tuple[str, int | None]:
    """Raise one alert. Returns how (``monitoring``, ``notification``,
    ``topology`` or ``host_down``) and the host it was raised on, or the
    host whose down alert stands for it."""
    if coverage and row.get("tracker_scope") and (row["entity_type"], row["entity_id"]) in coverage.outages:
        return "topology", None
    if tracker_covered(row, tracked):
        return "topology", None
    if tracked and row.get("tracker_scope"):
        held = await flapping_entities(str(row.get("provider")), int(row.get("org_ref") or 0), tracked)
        flapping_rows = [
            {**t, "outage_open": True}
            for t in tracked
            if (t.get("entity_type"), t.get("entity_id")) in held
        ]
        if tracker_covered(row, flapping_rows):
            return "topology", None  # its flapping alert stands for it
    host_id = host_id_for(row, index, tracked)
    host = await db.get_host(host_id) if host_id else None
    if host and row.get("tracker_scope") and int(host["id"]) in (
        coverage.down_hosts if coverage else await reported_down_hosts()
    ):
        # The same outage as the host's own down alert, whether or not a
        # collection has seen the entity down yet.
        return VIA_HOST_DOWN, int(host["id"])
    name = str(row.get("entity_name") or row.get("site") or row.get("org_name") or "")
    metric = f"{row.get('provider')} {row.get('condition') or 'alert'}"
    if coverage and suppression_matches(
        coverage.suppressions, int(host["id"]) if host else 0, metric, host.get("group_id") if host else None,
    ):
        return "suppressed", None
    via = await deliver_alert(
        host_id=int(host["id"]) if host else None,
        name=str(host.get("hostname") or name) if host else name,
        alert_type=ALERT_TYPE,
        metric=metric,
        message=message_of(row),
        severity=str(row.get("severity") or "warning"),
        dedup_key=dedup_key(str(row["alert_key"])),
        subject_kind="vendor_alert",
        subject_ref=f"{row.get('provider')}:{row['alert_key']}",
        subject_name=name,
        escalate=True,
        hold_acknowledged=coverage is not None,
    )
    return via, (int(host["id"]) if host and via == "monitoring" else None)


async def ingest(provider: str, events: list[dict]) -> dict[str, Any]:
    """Store normalised alert events of one provider and raise / clear
    their alerts (see the module docstring)."""
    async with _APPLY_LOCK:
        result = await db.apply_vendor_alert_events(provider, events)
        raised = muted_count = 0
        index: InventoryIndex | None = None
        mutes = await _mute_index(provider) if result["alerts"] else None
        cache: dict[int, list[dict]] = {}
        coverage = await _fault_coverage(result["alerts"]) if provider == "cisco_aci" and result["alerts"] else None
        for row in result["alerts"]:
            row = {**row, "provider": provider}
            key, severity = str(row["alert_key"]), str(row.get("severity") or "")
            try:
                if row.get("vendor_suppressed"):
                    if not row.get("alert_state"):
                        await db.set_vendor_alert_raised(provider, key, "", "suppressed", None)
                    continue
                if muted(row, mutes):
                    # Stored and counted as raised, so unmuting does not notify it.
                    await db.set_vendor_alert_raised(provider, key, severity, MUTED_BY, None)
                    muted_count += 1
                    continue
                if not_monitored(row, mutes):
                    await db.set_vendor_alert_raised(provider, key, severity, VIA_NOT_MONITORED, None)
                    muted_count += 1
                    continue
                if index is None:
                    index = await load_inventory_index()
                tracked = [] if coverage else await _tracked(provider, int(row.get("org_ref") or 0), cache)
                via, host_id = await _raise(row, index, tracked, coverage=coverage)
                await db.set_vendor_alert_raised(provider, key, severity, via, host_id)
                if provider != "cisco_aci" or via == "monitoring":
                    raised += 1
            except Exception as exc:  # noqa: BLE001 - delivery must never break ingestion
                LOGGER.warning("alert feeds: raising a %s alert failed: %s", provider, type(exc).__name__)
        cleared = await clear_monitoring_alerts([dedup_key(str(r["alert_key"])) for r in result["clears"]])
    return {
        "new": result["new"],
        "updated": result["updated"],
        "reopened": result["reopened"],
        "resolved": result["resolved"],
        "alerted": raised,
        "muted": muted_count,
        "alerts_cleared": cleared,
    }


def cleared_keys(rows: list[dict], tracked: list[dict]) -> list[str]:
    """The open alerts whose condition the tracker shows cleared: a
    collection newer than the alert's last event reports its entity
    (``entity``) up, or every uplink, tunnel and link of its site
    (``site_links``) up. One-shot alerts and alerts with no tracker scope
    are left to their recovery event or TTL. Pure."""
    keys: list[str] = []
    for row in rows:
        scope = str(row.get("tracker_scope") or "")
        seen = str(row.get("last_seen") or "")
        if row.get("status") != "open" or row.get("auto_expire") or not scope:
            continue
        if scope == "entity":
            found = [
                t
                for t in tracked
                if (t.get("entity_type"), t.get("entity_id")) == (row.get("entity_type"), row.get("entity_id"))
            ]
        else:
            found = [t for t in tracked if t.get("entity_type") in _LINK_TYPES and t.get("site") == row.get("site")]
        if found and all(t.get("state") == "up" and str(t.get("last_seen") or "") > seen for t in found):
            keys.append(str(row["alert_key"]))
    return keys


async def resolve_cleared(provider: str, org_ref: int) -> int:
    """Resolve the open alerts of a source whose condition cleared in the
    availability tracker (``cleared_keys``) and clear their alerts."""
    feed = providers().get(provider)
    if feed and not feed.tracker_recovery:
        return 0
    async with _APPLY_LOCK:
        rows = await db.list_vendor_alerts(provider=provider, org_ref=org_ref, limit=5000)
        if not any(r.get("tracker_scope") for r in rows):
            return 0
        keys = cleared_keys(rows, await db.list_topology_entity_states(provider, org_ref))
        done = await db.resolve_vendor_alerts(provider, keys)
        await clear_monitoring_alerts([dedup_key(str(r["alert_key"])) for r in done if r.get("alert_state")])
    return len(done)


def absent_keys(stored_open: list[str], scopes: list[str], seen: set[str]) -> list[str]:
    """The stored open keys a complete read of ``scopes`` (key prefixes)
    no longer reports: in one of the scopes, not in ``seen``. Pure."""
    return sorted(
        key for key in stored_open if key not in seen and any(key.startswith(scope) for scope in scopes if scope)
    )


async def resolve_absent(provider: str, scopes: list[str], seen: set[str]) -> int:
    """Resolve the open alerts of the complete ``scopes`` (key prefixes)
    that the read did not report open (``seen``: the keys reported open
    and those whose state was not determined) and clear their alerts."""
    scopes = [s for s in scopes if s]
    if not scopes:
        return 0
    async with _APPLY_LOCK:
        stored: list[str] = []
        for scope in scopes:
            stored += await db.list_open_vendor_alert_keys(provider, scope)
        done = await db.resolve_vendor_alerts(provider, absent_keys(stored, scopes, seen))
        await clear_monitoring_alerts([dedup_key(str(r["alert_key"])) for r in done if r.get("alert_state")])
    return len(done)


def orphaned_keys(provider: str, stored_open: list[str], source_ids: set[int]) -> list[str]:
    """The stored open keys of a current-state provider
    (``<provider>:<source id>:...``) whose source is not in ``source_ids``.
    A key of another shape is left alone. Pure."""
    found = []
    for key in stored_open:
        head, _, rest = key.partition(":")
        source = rest.partition(":")[0]
        if head == provider and source.isdigit() and int(source) not in source_ids:
            found.append(key)
    return sorted(found)


async def resolve_orphaned(provider: str, source_ids: set[int]) -> int:
    """Resolve the open alerts of a current-state provider whose source is
    no longer polled (an account removed, disabled or opted out: nothing
    would ever read them clear) and clear their alerts."""
    async with _APPLY_LOCK:
        stored = await db.list_open_vendor_alert_keys(provider, f"{provider}:")
        done = await db.resolve_vendor_alerts(provider, orphaned_keys(provider, stored, source_ids))
        await clear_monitoring_alerts(
            [dedup_key(str(r["alert_key"])) for r in done if r.get("alert_state")], ORPHANED_BY, notify=False
        )
    return len(done)


async def expire(provider: str) -> int:
    """Close the one-shot alerts older than the provider's open TTL."""
    async with _APPLY_LOCK:
        rows = await db.expire_vendor_alerts(provider, int(config(provider)["open_ttl_hours"]))
        await clear_monitoring_alerts(
            [dedup_key(str(r["alert_key"])) for r in rows if r.get("alert_state")], EXPIRED_BY, notify=False
        )
    return len(rows)


async def mute_covered(provider: str, org_ref: int, index: db.TopologyMuteIndex) -> int:
    """After a mute was created: acknowledge as ``muted`` the open alerts of
    the source the mutes now cover. Returns how many monitoring alerts."""
    acknowledged = 0
    async with _APPLY_LOCK:
        for row in await db.list_vendor_alerts(provider=provider, org_ref=org_ref, limit=5000):
            if not muted(row, index):
                continue
            key = str(row["alert_key"])
            acknowledged += await db.resolve_monitoring_alerts(dedup_key(key), MUTED_BY, notify=False)
            await db.set_vendor_alert_raised(
                provider, key, str(row.get("severity") or ""), MUTED_BY, row.get("host_id")
            )
    return acknowledged


async def close_not_monitored(
    index: db.TopologyMuteIndex, provider: str | None = None, org_ref: int | None = None
) -> int:
    """Close, with no recovery notice, the open alerts about what the rules
    of ``index`` mark as not monitored. Returns how many monitoring alerts
    were open."""
    closed = 0
    async with _APPLY_LOCK:
        for row in await db.list_vendor_alerts(provider=provider, org_ref=org_ref, limit=5000):
            if row.get("alert_via") in (MUTED_BY, VIA_NOT_MONITORED) or not not_monitored(row, index):
                continue
            key = str(row["alert_key"])
            closed += await db.resolve_monitoring_alerts(dedup_key(key), NOT_MONITORED_BY, notify=False)
            await db.set_vendor_alert_raised(
                str(row["provider"]), key, str(row.get("severity") or ""), VIA_NOT_MONITORED, row.get("host_id")
            )
    return closed


# ── Security events ──────────────────────────────────────────────────────────


async def record_security(provider: str, source: dict, events: list[dict]) -> dict[str, int]:
    """Store a page's security events, per site: each site's events with its
    inventory host and its own mute (a mute of the site or of the Socket the
    tracker knows there). The unmuted sites go first: a site with no
    inventory host is notified once per account and signature while the
    signature stays active (``security_events.record_events``), and a muted
    site's events must not stand in for that notification. Never raises."""
    # Imported here: security_events imports topology_availability too.
    from netcontrol.routes import security_events

    totals = {"stored": 0, "alerted": 0, "muted": 0}
    if not events:
        return totals
    org_ref = int(source["id"])
    org_name = str(source.get("name") or "")
    try:
        index = await load_inventory_index()
        mutes = await _mute_index(provider, org_ref)
        tracked = await db.list_topology_entity_states(provider, org_ref)
    except Exception as exc:  # noqa: BLE001 - stored without host or mutes
        LOGGER.warning("alert feeds: security event context not read: %s", type(exc).__name__)
        index, mutes, tracked = None, None, []
    groups: list[tuple[bool, str, dict, list[dict]]] = []
    by_site: dict[str, list[dict]] = {}
    for event in events:
        by_site.setdefault(str(event.get("site_name") or ""), []).append(event)
    for site, found in by_site.items():
        row = {
            "provider": provider,
            "org_ref": org_ref,
            "entity_type": "site",
            "entity_id": str(found[0].get("site_id") or site),
            "entity_name": site,
            "site": site,
            "serial": str(found[0].get("serial") or ""),
        }
        groups.append((bool(muted(row, mutes) or not_monitored(row, mutes)), site, row, found))
    for is_muted, site, row, found in sorted(groups, key=lambda g: (g[0], g[1])):
        host_id = host_id_for(row, index, tracked)
        try:
            host = await db.get_host(host_id) if host_id else None
            outcome = await security_events.record_events(
                provider,
                org_ref,
                found,
                host=host,
                source_name=f"{org_name} / {site}" if site else org_name,
                muted=is_muted,
            )
        except Exception as exc:  # noqa: BLE001 - the feed goes on
            LOGGER.warning("alert feeds: %s security events not stored: %s", provider, type(exc).__name__)
            continue
        totals["stored"] += len(outcome["stored"])
        totals["alerted"] += int(outcome["alerted"])
        totals["muted"] += int(outcome["muted"])
    return totals


# ── Poll ─────────────────────────────────────────────────────────────────────


def _later(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime(_FMT)


async def poll_source(feed: FeedProvider, source: dict, *, force: bool = False) -> dict[str, Any]:
    """Poll one source's feed once (see the module docstring). Never raises."""
    org_ref = int(source["id"])
    out: dict[str, Any] = {"org_ref": org_ref, "ok": True}
    try:
        row = await db.claim_vendor_alert_feed(feed.provider, org_ref, feed.feed, OWNER, feed.lease_seconds)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("alert feeds: %s source %s not claimed: %s", feed.provider, org_ref, type(exc).__name__)
        return {**out, "ok": False, "error": type(exc).__name__}
    if row is None:
        return {**out, "skipped": "polled by another worker"}
    try:
        if not force and str(row.get("next_poll_at") or "") > _now():
            return {**out, "skipped": "backing off"}
        # Another app worker polled it within this interval: not again.
        recent = _later(-0.8 * int(config(feed.provider)["interval_seconds"]))
        if not force and str(row.get("last_poll_at") or "") > recent:
            return {**out, "skipped": "polled recently"}
        async with AsyncExitStack() as publication:
            return {**out, **await _read(feed, source, row, publication)}
    finally:
        try:
            await db.release_vendor_alert_feed(feed.provider, org_ref, feed.feed, OWNER)
        except Exception as exc:  # noqa: BLE001 - the lease runs out on its own
            LOGGER.debug("alert feeds: lease not released: %s", type(exc).__name__)


async def _begin_aci_publication(publication: AsyncExitStack, org: dict) -> None:
    # APIC has finished reading before the first batch. Exclude topology
    # publication until both the final scan cursor and poll status are saved:
    # only then can it recognise an outage delivered in an earlier batch.
    ref = int(org["id"])
    await publication.enter_async_context(db.aci_monitoring_lock({ref}, editing=True))
    current = await db.get_meraki_org(ref)
    if not current or any(current[k] != org[k] for k in ("provider", "base_url", "options")):
        raise FeedError("The Cisco ACI source changed. Retry the fault read.")


async def _read(feed: FeedProvider, source: dict, row: dict, publication: AsyncExitStack) -> dict[str, Any]:
    org_ref = int(source["id"])
    cursor = str(row.get("feed_cursor") or "")
    totals: dict[str, Any] = {"pages": 0, "records": 0, "new": 0, "resolved": 0, "alerted": 0, "security": 0}
    notes: list[str] = []
    deadline = asyncio.get_running_loop().time() + feed.lease_seconds - 5
    try:
        async for page in feed.read_pages(source, cursor, MAX_PAGES_PER_POLL):
            if page.aci_source is not None:
                async with asyncio.timeout_at(deadline):
                    if not totals["pages"]:
                        await _begin_aci_publication(publication, page.aci_source)
                    result = await ingest(feed.provider, page.alerts)
            else:
                result = await ingest(feed.provider, page.alerts)
            if page.complete_scopes:
                seen = {str(a["key"]) for a in page.alerts if a.get("state", "open") == "open"}
                totals["resolved"] += await resolve_absent(
                    feed.provider, page.complete_scopes, seen | {str(k) for k in page.unknown_keys}
                )
            notes += [n for n in page.notes if n and n not in notes]
            if page.security and config(feed.provider)["security_events"]:
                totals["security"] += (await record_security(feed.provider, source, page.security))["stored"]
            await db.save_vendor_alert_feed_cursor(
                feed.provider,
                org_ref,
                feed.feed,
                OWNER,
                page.cursor,
                events=page.records,
                last_event_at=page.last_event_at,
            )
            totals["pages"] += 1
            totals["records"] += page.records
            for name in ("new", "resolved", "alerted"):
                totals[name] += int(result[name])
        if feed.provider == "cisco_aci":
            await db.resolve_cleared_vendor_alerts(feed.provider, org_ref)
        else:
            totals["resolved"] += await resolve_cleared(feed.provider, org_ref)
    except Exception as exc:  # noqa: BLE001 - one source never stops the others
        error = exc if isinstance(exc, FeedError) else feed.describe_error(exc)
        failures = int(row.get("failures") or 0) + 1
        cap = MAX_BACKOFF_AUTH if error.access else MAX_BACKOFF_OTHER
        delay = backoff_delay(failures, int(config(feed.provider)["interval_seconds"]), cap)
        if error.text != str(row.get("last_error") or ""):
            LOGGER.warning(
                "alert feeds: %s source %s: %s; retried in %ss", feed.provider, org_ref, error.text, int(delay)
            )
        await db.record_vendor_alert_feed_poll(
            feed.provider,
            org_ref,
            feed.feed,
            ok=False,
            error=error.text,
            feed_status=error.feed_status,
            failures=failures,
            next_poll_at=_later(delay),
        )
        return {**totals, "ok": False, "error": error.text, "feed_status": error.feed_status}
    status = "positioned" if not cursor and totals["pages"] and not (feed.current_state or feed.backfills) else "ok"
    note = "; ".join(notes)
    if note:
        # Read, with a part refused or a region / subscription failed: shown,
        # not backed off (the parts that answered are current).
        status = "partial"
        if note != str(row.get("last_error") or ""):
            LOGGER.warning("alert feeds: %s source %s: %s", feed.provider, org_ref, note[:300])
    await db.record_vendor_alert_feed_poll(feed.provider, org_ref, feed.feed, ok=True, error=note, feed_status=status)
    return {**totals, "feed_status": status, **({"note": note} if note else {})}


async def run_poll_cycle(provider: str, trigger: str = "scheduled", *, force: bool = False) -> dict[str, Any]:
    """Poll every source of one provider once and close stale one-shot
    alerts. ``force`` (Poll Now) polls even when polling is off and ignores
    back-off. Never raises."""
    feed = providers().get(provider)
    if feed is None:
        return {"ok": False, "trigger": trigger, "polled": 0, "error": "unknown provider"}
    lock = _CYCLE_LOCKS.setdefault(provider, asyncio.Lock())
    async with lock:
        _LAST_CYCLE[provider] = time.monotonic()
        try:
            expired = await expire(provider)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("alert feeds: expiring %s alerts failed: %s", provider, type(exc).__name__)
            expired = 0
        cfg = config(provider)
        if not cfg["poll_enabled"] and not force:
            return {"ok": True, "trigger": trigger, "polled": 0, "skipped": "polling is off", "expired": expired}
        try:
            sources = [s for s in await feed.list_sources() if int(s["id"]) not in cfg["excluded_sources"]]
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("alert feeds: listing %s sources failed: %s", provider, type(exc).__name__)
            return {"ok": False, "trigger": trigger, "polled": 0, "error": type(exc).__name__}
        sources = [s for s in sources if s.get("has_api_key")]
        orphaned = 0
        if feed.current_state and feed.tracker_recovery:
            try:
                orphaned = await resolve_orphaned(provider, {int(s["id"]) for s in sources})
            except Exception as exc:  # noqa: BLE001 - tried again at the next cycle
                LOGGER.warning("alert feeds: resolving orphaned %s alerts failed: %s", provider, type(exc).__name__)
        results = [await poll_source(feed, s, force=force) for s in sources]
        polled = [r for r in results if not r.get("skipped")]
        failed = [r for r in polled if not r["ok"]]
        summary = {
            name: sum(int(r.get(name) or 0) for r in polled) for name in ("new", "resolved", "alerted", "security")
        }
        summary["resolved"] += orphaned
        if summary["new"] or summary["resolved"] or summary["security"]:
            LOGGER.info(
                "alert feeds (%s, %s): %s source(s) polled, %s failed, %s new, %s resolved, %s alert(s), "
                "%s security event(s)",
                provider,
                trigger,
                len(polled),
                len(failed),
                summary["new"],
                summary["resolved"],
                summary["alerted"],
                summary["security"],
            )
        return {
            "ok": not failed,
            "trigger": trigger,
            "polled": len(polled),
            "failed": len(failed),
            "skipped": len(results) - len(polled),
            **summary,
            "expired": expired,
            "sources": results,
        }


async def run_due_cycles() -> None:
    """Run the poll cycle of every provider whose interval has passed."""
    now = time.monotonic()
    for name in sorted(providers()):
        interval = int(config(name)["interval_seconds"])
        if now - _LAST_CYCLE.get(name, 0.0) < interval:
            continue
        try:
            await run_poll_cycle(name)
        except Exception as exc:  # noqa: BLE001 - one provider never stops the others
            LOGGER.warning("alert feeds: %s cycle failed: %s", name, type(exc).__name__)


# ── API ──────────────────────────────────────────────────────────────────────


class FeedSettingsUpdate(BaseModel):
    poll_enabled: bool | None = None
    interval_seconds: int | None = None
    excluded_sources: list[int] | None = None
    open_ttl_hours: int | None = None
    security_events: bool | None = None
    disabled_parts: list[str] | None = None


async def settings_payload(feed: FeedProvider) -> dict[str, Any]:
    cfg = config(feed.provider)
    try:
        sources = await feed.list_sources()
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("alert feeds: listing %s sources failed: %s", feed.provider, type(exc).__name__)
        sources = []
    try:
        rows = {int(r["org_ref"]): r for r in await db.list_vendor_alert_feeds(feed.provider, feed.feed)}
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("alert feeds: %s feed status not read: %s", feed.provider, type(exc).__name__)
        rows = {}
    listed = []
    for source in sources:
        row = rows.get(int(source["id"])) or {}
        listed.append(
            {
                "id": int(source["id"]),
                "name": str(source.get("name") or ""),
                "has_api_key": bool(source.get("has_api_key")),
                "excluded": int(source["id"]) in cfg["excluded_sources"],
                "last_poll_at": str(row.get("last_poll_at") or ""),
                "last_ok_at": str(row.get("last_ok_at") or ""),
                "last_error": str(row.get("last_error") or ""),
                "feed_status": str(row.get("feed_status") or ""),
                "cursor_set": bool(row.get("feed_cursor")),
                "last_event_at": str(row.get("last_event_at") or ""),
                "events_read": int(row.get("events_read") or 0),
                "next_poll_at": str(row.get("next_poll_at") or ""),
            }
        )
    polled = [s for s in listed if s["last_poll_at"]]
    # A partial read (a part refused, a region failed) is not a failed poll.
    failed = [s for s in polled if s["last_error"] and s["feed_status"] != "partial"]
    disabled = set(cfg.get("disabled_parts") or [])
    return {
        "provider": feed.provider,
        "label": feed.label,
        "description": feed.description,
        "current_state": feed.current_state,
        "parts": [{"key": key, "label": label, "enabled": key not in disabled} for key, label in feed.parts],
        "config": dict(cfg),
        "min_interval_seconds": MIN_INTERVAL,
        "max_interval_seconds": MAX_INTERVAL,
        "status": {
            "last_poll_at": max((str(s["last_poll_at"]) for s in polled), default=""),
            "last_poll_ok": (not failed) if polled else None,
            "last_poll_error": f"{len(failed)} of {len(polled)} source(s) failed" if failed else "",
        },
        "sources": listed,
    }


@router.get("/api/monitoring/vendor-alerts")
@scoped("list")
async def list_vendor_alerts_api(
    request: Request = None,  # type: ignore[assignment]  # None: called directly (unrestricted)
    provider: str | None = Query(default=None, max_length=32, pattern=r"^[a-z0-9_-]+$"),
    include_resolved: bool = Query(default=False),
    org_ref: int | None = Query(default=None, ge=1),
    limit: int = Query(default=500, ge=1, le=5000),
    q: Annotated[str, Query(max_length=200)] = "",
    severity: Annotated[str, Query(pattern=SEVERITY_FILTER_RE)] = "",
) -> dict:
    """The alerts of the vendor alert feeds; ``muted`` marks the alerts of a
    muted entity or site. ``q`` searches the name, message, entity, site,
    source and event type; ``total`` is how many match before ``limit``;
    ``sources`` the sources with alerts (any ``org_ref``, ``q`` or
    ``severity`` aside). ``entity_key`` names the tracked entity an
    alert is about ('' for none), for its detail view."""
    host_ids = await readable_host_ids(request)
    rows = await db.list_vendor_alerts(
        provider=provider,
        include_resolved=include_resolved,
        org_ref=org_ref,
        limit=limit,
        host_ids=host_ids,
        search=q,
        severity=severity,
    )
    # Fewer rows than the limit: they are all that match.
    total = (
        len(rows)
        if len(rows) < limit
        else await db.count_vendor_alerts(
            provider=provider,
            include_resolved=include_resolved,
            org_ref=org_ref,
            host_ids=host_ids,
            search=q,
            severity=severity,
        )
    )
    indexes: dict[str, Any] = {}
    for row in rows:
        name = str(row["provider"])
        if name not in indexes:
            indexes[name] = await _mute_index(name, org_ref)
        row["muted"] = bool(muted(row, indexes[name]))
        row["entity_key"] = entity_key(row)
    sources = await db.list_vendor_alert_sources(
        provider=provider, include_resolved=include_resolved, host_ids=host_ids
    )
    return {"alerts": rows, "total": total, "sources": sources}


@admin_router.get("/api/monitoring/vendor-alerts/{provider}/settings", dependencies=[Depends(admin_session)])
async def get_vendor_alert_settings_api(provider: str):
    """The feed's settings and the poll status of each source."""
    return await settings_payload(_provider_or_404(provider))


@admin_router.put("/api/monitoring/vendor-alerts/{provider}/settings", dependencies=[Depends(admin_session)])
async def update_vendor_alert_settings_api(provider: str, body: FeedSettingsUpdate, request: Request):
    feed = _provider_or_404(provider)
    current = dict(config(feed.provider))
    for name, value in body.model_dump(exclude_none=True).items():
        current[name] = value
    sanitized = sanitize_config(current, feed)
    _CONFIG[feed.provider] = sanitized
    await _save_settings()
    parts = f" disabled_parts={','.join(sanitized['disabled_parts']) or '-'}" if feed.parts else ""
    await _audit(
        "monitoring",
        "vendor_alerts.settings_updated",
        user=_session_user(request),
        detail=(
            f"provider={feed.provider} poll={sanitized['poll_enabled']} interval={sanitized['interval_seconds']}s "
            f"excluded={len(sanitized['excluded_sources'])} security_events={sanitized['security_events']} "
            f"open_ttl={sanitized['open_ttl_hours']}h{parts}"
        ),
        correlation_id=_corr_id(request),
    )
    return await settings_payload(feed)


@admin_router.post("/api/monitoring/vendor-alerts/{provider}/poll", dependencies=[Depends(admin_session)])
async def poll_vendor_alerts_now_api(provider: str, request: Request):
    """Poll every source of the feed now, ignoring back-off and the poll
    switch (a source another worker is polling is skipped)."""
    feed = _provider_or_404(provider)
    result = await run_poll_cycle(feed.provider, "manual", force=True)
    await _audit(
        "monitoring",
        "vendor_alerts.polled",
        user=_session_user(request),
        detail=(
            f"provider={feed.provider} polled={result.get('polled')} failed={result.get('failed')} "
            f"new={result.get('new')}"
        ),
        correlation_id=_corr_id(request),
    )
    return result
