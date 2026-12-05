"""Status-only reads of the topology sources.

A full collection of a source (``netcontrol.routes.meraki_topology``) or a
cloud discovery (``netcontrol.routes.cloud_visibility``) runs hourly by
default, so a Meraki device or a Cato site that goes down could take up to
an hour to show as down. Between two collections each source with a status
read gets one every ``source_status_interval_seconds`` (Settings >
Monitoring, 300 s by default, never below the monitoring
``min_interval_seconds``, 0 turns them off; a source's own
``status_interval_seconds`` overrides it, NULL keeps the global one):
the fewest vendor calls that carry the state of its devices, sites,
uplinks, tunnels and cloud connections.

==========  ==============================================================
Provider    What a status read asks
==========  ==============================================================
Meraki      ``devices/statuses``, ``uplinks/statuses``,
            ``appliance/vpn/statuses`` (three organization calls,
            ``meraki.collector.read_statuses``)
Cato        ``accountSnapshot`` sites query (one GraphQL call,
            ``cato.collector.read_sites``)
AWS         per region: instance status, VPN connections, transit gateway
            attachments, VPC peerings, Direct Connect connections and
            virtual interfaces (``cloud_status.read_aws_status``)
Azure       ExpressRoute circuits, the gateway connections and VNet
            peerings the discovery stored (``cloud_status.read_azure_status``)
==========  ==============================================================

GCP, Cisco FMC, Palo Alto Panorama, Appgate SDP and OPNsense have none yet:
their state changes with their collection only (see
docs/vendor-monitoring-coverage.md).

The fresh states are built into a snapshot with the source's own
normaliser (``status_snapshot`` of the vendor), on the source's last stored
collection, and fed to the availability tracker exactly like a collection
(``topology_availability.record_snapshot_states`` with ``status_read``):
transitions, uptime, root cause, mutes and alerts through
``monitoring_alerts`` and the notification channels. A status read never
stores a snapshot, never adds, removes or marks missing an entity, and
touches nothing of a tracked entity but its state.

Rate limits: sources are read concurrently, at most ``CONCURRENCY`` at a
time; a source whose full collection (or one of whose cloud accounts'
discovery) is running is skipped, and so is its result when a collection
started while it was read; a read that fails (HTTP 429 / throttling, a
refused key, the API unreachable) backs off (``vendor_alerts.backoff_delay``)
and is logged once. A call refused for lack of permission inside a read is
one warning (logged and kept with the read), and the rest of the read is
applied. The outcome of each read is kept in ``source_status_reads``
(``routes.db.source_status``) for Monitoring > Availability.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import routes.database as db

from netcontrol.integrations.cato.client import DEFAULT_BASE_URL as CATO_BASE_URL, CatoApiError, CatoClient
from netcontrol.integrations.cato.collector import read_sites
from netcontrol.integrations.cato.normalize import status_snapshot as cato_status_snapshot
from netcontrol.integrations.meraki.client import MerakiApiError
from netcontrol.integrations.meraki.collector import read_statuses
from netcontrol.integrations.meraki.normalize import status_snapshot as meraki_status_snapshot
from netcontrol.routes import cloud_status, meraki_topology as topo, state
from netcontrol.routes.cloud_collectors import provider_error_detail
from netcontrol.routes.vendor_alerts import backoff_delay
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.source_status")

# Sources read at once, at most.
CONCURRENCY = 4
# The longest back-off after failed reads: a refused key, and anything else.
_MAX_BACKOFF_AUTH = 3600
_MAX_BACKOFF_OTHER = 900
SNAPSHOT_REF = "status read"


@dataclass
class StatusSource:
    """One source a status read covers: a ``meraki_orgs`` entry (``org``)
    or the enabled accounts of one cloud (``accounts``, under the cloud's
    shared ``org_ref``)."""

    provider: str
    org_ref: int
    name: str
    interval: int
    busy: bool = False
    org: dict[str, Any] = field(default_factory=dict)
    accounts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, int]:
        return (self.provider, self.org_ref)


@dataclass
class StatusRead:
    """What one read gives: the snapshot to track, the source's last
    collection (for the root cause graph; ``None``: the snapshot is whole)
    and the warnings of refused calls."""

    snapshot: dict[str, Any]
    base: dict[str, Any] | None
    warnings: list[str]


class NothingToRead(Exception):
    """The source has no stored collection yet: nothing is tracked to update."""


# Last read (monotonic) and back-off of each source, by (provider, org_ref).
_LAST_READ: dict[tuple[str, int], float] = {}
_BACKOFF: dict[tuple[str, int], dict[str, float]] = {}
_RUN_LOCK = asyncio.Lock()


def global_interval() -> int:
    """The global seconds between status reads (0: off)."""
    return state.clean_source_status_interval(
        state.MONITORING_CONFIG.get(
            "source_status_interval_seconds", state.MONITORING_DEFAULTS["source_status_interval_seconds"]
        )
    )


def source_interval(org: dict) -> int:
    """Seconds between the status reads of a ``meraki_orgs`` source: its
    own ``status_interval_seconds`` (0: none), else the global one."""
    own = org.get("status_interval_seconds")
    if own is None:
        return global_interval()
    return state.clean_source_status_interval(own)


async def _org_sources() -> list[StatusSource]:
    found = []
    for org in await db.list_meraki_orgs():
        provider = topo._provider_of(org)
        if provider not in READERS or not org.get("has_api_key") or topo._is_demo(org):
            continue
        found.append(
            StatusSource(
                provider,
                int(org["id"]),
                str(org.get("name") or ""),
                source_interval(org),
                busy=int(org["id"]) in topo._running_builds,
                org=org,
            )
        )
    return found


async def _cloud_sources() -> list[StatusSource]:
    from netcontrol.routes.cloud_visibility import _DISCOVERY_PROGRESS

    found = []
    for cloud in topo.CLOUDS:
        if cloud.provider not in READERS:
            continue
        accounts = await topo._discovered_accounts(cloud)
        if not accounts:
            continue
        live = await db.list_cloud_accounts(provider=cloud.provider, enabled_only=True)
        if not any(a.get("auth_type") != "sample" for a in live):
            continue  # only the bundled demo account: nothing to read live
        found.append(
            StatusSource(
                cloud.provider,
                cloud.org_ref,
                cloud.label,
                global_interval(),
                busy=any(int(a["id"]) in _DISCOVERY_PROGRESS for a in accounts),
                accounts=accounts,
            )
        )
    return found


async def status_sources() -> list[StatusSource]:
    """Every source a status read covers, with its interval."""
    return await _org_sources() + await _cloud_sources()


def _collecting(source: StatusSource) -> bool:
    """Whether the source's collection, or a discovery of one of its cloud
    accounts, is running now."""
    if source.org:
        return source.org_ref in topo._running_builds
    from netcontrol.routes.cloud_visibility import _DISCOVERY_PROGRESS

    return any(int(a["id"]) in _DISCOVERY_PROGRESS for a in source.accounts)


def _due(source: StatusSource, now: float) -> bool:
    if source.interval <= 0 or source.busy:
        return False
    if _BACKOFF.get(source.key, {}).get("next_at", 0.0) > now:
        return False
    last = _LAST_READ.get(source.key)
    return last is None or now - last >= source.interval


# ── Readers ──────────────────────────────────────────────────────────────────


async def _base_snapshot(org_ref: int) -> dict:
    latest = await topo.latest_snapshot_of(org_ref)
    if latest is None:
        raise NothingToRead()
    return latest[1]


def _error_warnings(errors: list[dict]) -> list[str]:
    """One line per refused call of a collector's ``errors``."""
    lines = []
    for error in errors:
        if not isinstance(error, dict):
            continue
        what = str(error.get("path") or error.get("scope") or "call")
        status = error.get("status")
        detail = f"HTTP {status}" if status else str(error.get("message") or error.get("detail") or "refused")
        lines.append(f"{what}: {detail}")
    return lines


async def _read_meraki(source: StatusSource) -> StatusRead:
    # Imported here: meraki_alerts imports the tracker, which this module feeds.
    from netcontrol.routes.meraki_alerts import _poll_client

    base = await _base_snapshot(source.org_ref)
    client, org_id = await _poll_client(source.org)
    statuses = await read_statuses(client, org_id)
    snapshot = await asyncio.to_thread(meraki_status_snapshot, base, statuses)
    return StatusRead(snapshot, base, _error_warnings(statuses["errors"]))


async def _read_cato(source: StatusSource) -> StatusRead:
    base = await _base_snapshot(source.org_ref)
    account = str(source.org.get("org_id") or "").strip()
    if not account:
        raise ValueError("Set the Cato account ID on this entry")
    api_key = await db.get_meraki_org_api_key(source.org_ref)
    if not api_key:
        raise ValueError(await db.missing_source_api_key_reason(source.org_ref, "No API key is stored for this source"))
    errors: list[dict] = []
    async with CatoClient(api_key, base_url=source.org.get("base_url") or CATO_BASE_URL, max_retries=1) as client:
        sites = await read_sites(client, account, errors)
    snapshot = await asyncio.to_thread(cato_status_snapshot, base, sites, errors)
    return StatusRead(snapshot, base, _error_warnings(errors))


async def _read_cloud(source: StatusSource) -> StatusRead:
    cloud = topo._CLOUD_BY_PROVIDER[source.provider]
    resources, connections = await topo._cloud_rows(cloud, {a["id"] for a in source.accounts})
    fresh = cloud_status.StatusRows()
    for listed in source.accounts:
        account = await db.get_cloud_account(int(listed["id"]))
        if not account or account.get("auth_type") == "sample":
            continue
        if source.provider == "aws":
            fresh.extend(await asyncio.to_thread(cloud_status.read_aws_status, account))
        else:
            mine = [r for r in resources if r.get("account_id") == account["id"]]
            links = [c for c in connections if c.get("account_id") == account["id"]]
            fresh.extend(await asyncio.to_thread(cloud_status.read_azure_status, account, mine, links))
    snapshot = await asyncio.to_thread(
        cloud_status.status_snapshot, cloud.build, source.accounts, resources, connections, fresh
    )
    return StatusRead(snapshot, None, fresh.warnings)


READERS: dict[str, Callable[[StatusSource], Awaitable[StatusRead]]] = {
    topo.PROVIDER_MERAKI: _read_meraki,
    topo.PROVIDER_CATO: _read_cato,
    topo.PROVIDER_AWS: _read_cloud,
    topo.PROVIDER_AZURE: _read_cloud,
}


# ── Running ──────────────────────────────────────────────────────────────────


def error_text(exc: BaseException) -> str:
    """What failed, for the log and Monitoring > Availability (never a
    secret: the clients' messages carry none)."""
    if isinstance(exc, MerakiApiError):
        if exc.status_code == 429:
            return "Meraki Dashboard API rate limit (HTTP 429)"
        return topo._api_error_message(exc)
    if isinstance(exc, CatoApiError):
        if exc.status_code == 429:
            return "Cato API rate limit (HTTP 429)"
        return topo._cato_error_message(exc)
    if isinstance(exc, cloud_status.CloudStatusThrottled):
        return f"Throttled: {exc}"
    if isinstance(exc, ValueError):
        return str(exc)
    return provider_error_detail(exc)


def _refused(exc: BaseException) -> bool:
    # Imported here: meraki_alerts imports the tracker, which this module feeds.
    from netcontrol.routes.meraki_alerts import NO_KEY_ERRORS

    return getattr(exc, "status_code", None) in (401, 403) or str(exc) in NO_KEY_ERRORS


def _back_off(source: StatusSource, exc: BaseException, now: float) -> float:
    entry = _BACKOFF.setdefault(source.key, {"failures": 0.0, "next_at": 0.0})
    entry["failures"] += 1
    cap = _MAX_BACKOFF_AUTH if _refused(exc) else _MAX_BACKOFF_OTHER
    delay = backoff_delay(int(entry["failures"]), max(60, source.interval), cap)
    entry["next_at"] = now + delay
    return delay


async def read_source(source: StatusSource, now: float | None = None) -> dict[str, Any]:
    """Read one source's state and track it. ``now`` (monotonic): the
    clock of the pass. Never raises."""
    # Imported here: the tracker imports the topology routes.
    from netcontrol.routes.topology_availability import record_snapshot_states

    now = time.monotonic() if now is None else now
    _LAST_READ[source.key] = now
    try:
        read = await READERS[source.provider](source)
    except NothingToRead:
        return {"provider": source.provider, "org_ref": source.org_ref, "ok": True, "skipped": "never collected"}
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one source never stops the others
        delay = _back_off(source, exc, now)
        text = error_text(exc)
        LOGGER.warning(
            "source status: %s %s (%s) not read: %s; next try in %ss",
            source.provider,
            source.org_ref,
            source.name,
            text,
            int(delay),
        )
        await _record(source, ok=False, error=text)
        return {"provider": source.provider, "org_ref": source.org_ref, "ok": False, "error": text}
    _BACKOFF.pop(source.key, None)
    if _collecting(source):
        # A collection started meanwhile: it tracks its own, fuller read.
        return {"provider": source.provider, "org_ref": source.org_ref, "ok": True, "skipped": "collecting"}
    if read.warnings:
        LOGGER.warning(
            "source status: %s %s (%s): %d call(s) refused: %s",
            source.provider,
            source.org_ref,
            source.name,
            len(read.warnings),
            "; ".join(read.warnings[:5]),
        )
    result = await record_snapshot_states(
        source.provider,
        source.org_ref,
        read.snapshot,
        snapshot_ref=SNAPSHOT_REF,
        status_read=True,
        base_snapshot=read.base,
    )
    changes = sum(1 for t in result.get("transitions") or [] if not t.get("baseline"))
    await _record(
        source, ok=True, warnings=read.warnings, entity_count=int(result.get("tracked") or 0), change_count=changes
    )
    return {
        "provider": source.provider,
        "org_ref": source.org_ref,
        "ok": True,
        "tracked": int(result.get("tracked") or 0),
        "changes": changes,
        "alerted": int(result.get("alerted") or 0),
        "warnings": read.warnings,
    }


async def _record(source: StatusSource, **fields: Any) -> None:
    try:
        await db.record_source_status_read(source.provider, source.org_ref, **fields)
    except Exception as exc:  # noqa: BLE001 - the states are tracked already
        LOGGER.warning(
            "source status: %s %s outcome not stored: %s", source.provider, source.org_ref, type(exc).__name__
        )


async def run_status_reads(now: float | None = None) -> dict[str, Any]:
    """One pass: read every source that is due, at most ``CONCURRENCY`` at
    a time. ``now`` (monotonic) fixes the clock (tests). Never raises."""
    async with _RUN_LOCK:
        try:
            sources = await status_sources()
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("source status: listing sources failed: %s", type(exc).__name__)
            return {"sources": 0, "read": 0, "failed": 0, "error": type(exc).__name__}
        clock = time.monotonic() if now is None else now
        due = [s for s in sources if _due(s, clock)]
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(source: StatusSource) -> dict[str, Any]:
            async with gate:
                return await read_source(source, clock)

        results = list(await asyncio.gather(*(one(s) for s in due)))
        known = {s.key for s in sources}
        for stale in set(_LAST_READ) - known:
            _LAST_READ.pop(stale, None)
            _BACKOFF.pop(stale, None)
        return {
            "sources": len(sources),
            "due": len(due),
            "read": sum(1 for r in results if r.get("ok") and not r.get("skipped")),
            "failed": sum(1 for r in results if not r.get("ok")),
            "changes": sum(int(r.get("changes") or 0) for r in results),
            "results": results,
        }


def loop_wake_seconds() -> int:
    """How often the status read loop wakes: often enough for the shortest
    interval allowed (the monitoring floor), at most once a minute."""
    return max(15, min(60, state.clean_source_status_interval(state.poll_schedule.HARD_MIN_INTERVAL_SECONDS)))
