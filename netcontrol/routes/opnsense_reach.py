"""An OPNsense firewall that was read before and can no longer be connected to.

OPNsense has no controller that reports a site as down, so the outcome of the
collections themselves says it (no ping, no extra read). At the second
collection in a row, at least ``CONFIRM_AFTER`` apart, that could not connect,
the firewall's tracked state turns ``down`` through the availability tracker:
one alert with the cause the shared logic picks, closed by the next collection
that reads the firewall.

No alert is raised:

- for a refused key, a certificate error, a refused connection, a name that
  does not resolve or an answer that cannot be read
  (``OpnsenseApiError.unreachable`` is false);
- for an address that was never read (``address_unread``);
- while Plexus cannot show that its own network works (``_network_works``);
- for a firewall whose inventory host Plexus monitors: its host down alert
  stands for it, and while it answers its polls the site is not down.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import routes.database as db

from netcontrol.integrations.availability import CLOUD_PROVIDERS, EDGE_STATES
from netcontrol.integrations.meraki.forwarding import is_public_address
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.routes import state
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.opnsense_reach")

PROVIDER = "opnsense"
CONFIRM_AFTER = timedelta(minutes=5)
# How a host is monitored when Plexus itself raises its host down alert.
_HOST_DOWN_MODES = frozenset({"poll", "remote", "ping"})
# The sources read from their vendor's cloud.
_CLOUD_SOURCES = frozenset({"meraki", "cato"})


def offline_snapshot(snapshot: dict, lost_at: str, note: str = "") -> dict:
    """``snapshot``, the last collection, as it reads now that the firewall
    cannot be connected to: the firewall offline, everything else as last
    read. ``lost_at``: when the first failed collection was, so that the
    outage cause knows the readings are from before it."""
    return {
        **snapshot,
        "nodes": [
            {**node, "status": "offline"} if node.get("kind") == "appliance" else node
            for node in snapshot.get("nodes") or []
        ],
        "lost_at": lost_at,
        "lost_note": note,
    }


async def last_collection(org_ref: int) -> dict:
    """The snapshot of the last collection that worked; empty when none."""
    snapshot_id = dict(await db.get_latest_meraki_snapshot_ids()).get(int(org_ref))
    stored = await db.get_meraki_snapshot(snapshot_id) if snapshot_id else None
    return (stored or {}).get("snapshot") or {}


async def _linked_hosts(org_ref: int, snapshot: dict) -> set[int]:
    """The inventory hosts that are the firewall."""
    hosts = {int(h["id"]) for h in await db.list_source_hosts(PROVIDER, org_ref)}
    for node in snapshot.get("nodes") or []:
        if node.get("kind") == "appliance" and (host_id := (node.get("inventory") or {}).get("host_id")):
            hosts.add(int(host_id))
    return hosts


async def _monitored(host_ids: set[int]) -> bool:
    """Whether Plexus raises a host down alert for one of these hosts."""
    if not host_ids or not state.MONITORING_CONFIG.get("enabled", state.MONITORING_DEFAULTS["enabled"]):
        return False
    rows = await db.get_latest_monitoring_polls(host_ids=host_ids, all_hosts=True, limit=None)
    return any(row["monitored_by"] in _HOST_DOWN_MODES for row in rows)


async def _public(host: str) -> bool:
    """Whether ``host``, an address or a name, is on public addresses only."""
    if not host:
        return False
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return False
    return bool(found) and all(is_public_address(entry[4][0]) for entry in found)


async def _beyond_uplink(source: dict) -> bool:
    """Whether reading ``source`` shows that Plexus's uplink works: it is read
    from a cloud, or at a public address. A source on a private address or
    name may be on Plexus's own LAN. A firewall whose gateways all last read
    as down may be the one Plexus is behind, read from inside."""
    if source.get("provider") in _CLOUD_SOURCES:
        return True
    if not await _public(urlsplit(str(source.get("base_url") or "")).hostname or ""):
        return False
    if source.get("provider") != PROVIDER:
        return True
    edges = (await last_collection(source["id"])).get("edges") or []
    states = [EDGE_STATES.get(str(e.get("status") or "").lower()) for e in edges if e.get("kind") == "uplink"]
    return not states or any(s != "down" for s in states)


async def _cloud_reads(since: datetime) -> tuple[bool, bool]:
    """Whether a cloud account was read since ``since``, and whether Plexus
    has cloud accounts that count as another source: one read on a schedule
    (discovery, or status reads), or one with a read since. A read that worked
    shows nothing once the other kind of read of that cloud has failed."""
    # Imported here: it imports the topology routes, which import this module.
    from netcontrol.routes.source_status import global_interval

    accounts = [a for a in await db.list_cloud_accounts(enabled_only=True) if a.get("auth_type") != "sample"]
    rows = [r for r in await db.list_source_status_reads() if r["provider"] in CLOUD_PROVIDERS]
    discovery = state.CLOUD_DISCOVERY_SYNC_CONFIG.get("enabled")
    status_read = {r["provider"] for r in rows} if global_interval() else set()
    scheduled = any(discovery or a["provider"] in status_read for a in accounts)
    # (kind of read, provider, when, whether it worked)
    reads = [
        (
            "status",
            r["provider"],
            parse_time(r.get("last_read_at")) or since,
            # A failed read keeps the time of the last one that worked.
            not r.get("last_error") and (parse_time(r.get("last_ok_at")) or since) > since,
        )
        for r in rows
    ]
    reads += [
        ("discovery", a["provider"], parse_time(a.get("last_sync_at")) or since, a.get("last_sync_status") == "success")
        for a in accounts
    ]
    reads = [read for read in reads if read[2] > since]
    answered = any(
        ok and not any(p == provider and k != kind and not other and t > at for k, p, t, other in reads)
        for kind, provider, at, ok in reads
    )
    return answered, scheduled or bool(reads)


async def _network_works(org_ref: int, since: datetime) -> tuple[bool, str]:
    """Whether Plexus has read something else since ``since``, and what the
    alert says about that. Only the latest read of a source counts: one that
    answered and has failed since shows nothing. When Plexus has other
    sources, something beyond its uplink must have answered
    (``_beyond_uplink``, or a cloud account, ``_cloud_reads``): what is on its
    own LAN still answers when the uplink is gone. Without another source, a
    monitored host must have answered; one on a private address is
    taken, and the alert says what that leaves open. With nothing else to read,
    the alert goes out and says so."""

    def after(value: object) -> bool:
        at = parse_time(value)
        return at is not None and at > since

    beyond = "Plexus read something beyond its own network since, so its uplink works."
    orgs = await db.list_meraki_orgs()
    others = {o["id"]: o for o in orgs if o["id"] != org_ref and o.get("has_api_key") and o.get("auto_collect", True)}
    # Per source: when it was last read, by a collection or a status read, and
    # whether that read worked.
    latest = {
        ref: (at, o.get("last_build_status") in ("success", "partial"))
        for ref, o in others.items()
        if (at := parse_time(o.get("last_build_at"))) is not None
    }
    cloud_answered, cloud = await _cloud_reads(since)  # a cloud account is another source too
    if cloud_answered:
        return True, beyond
    for read in await db.list_source_status_reads():
        at = parse_time(read.get("last_read_at"))
        if read["provider"] in CLOUD_PROVIDERS or at is None or at <= since:
            continue
        # A failed read keeps the time of the last one that worked.
        ok = not read.get("last_error") and after(read.get("last_ok_at"))
        ref = int(read["org_ref"])
        if ref not in latest or at > latest[ref][0]:
            latest[ref] = (at, ok)
    answered = {ref for ref, (at, ok) in latest.items() if ok and at > since}
    for ref in sorted(answered & others.keys()):
        if await _beyond_uplink(others[ref]):
            return True, beyond
    if others or cloud:
        return False, ""
    polls = [p for p in await db.get_latest_monitoring_polls(limit=None) if p["monitored_by"] in _HOST_DOWN_MODES]
    if not polls:
        return True, "Plexus reads nothing else, so trouble with its own network cannot be ruled out."
    up = [
        p
        for p in polls
        if after(p.get("polled_at"))
        and (p.get("icmp_alive") or (p.get("poll_status") == "ok" and p.get("host_status") != "down"))
    ]
    if not up:
        return False, ""
    if any(is_public_address(p.get("ip_address")) for p in up):
        return True, beyond
    return True, (
        "Only hosts on private addresses answered since, so trouble with Plexus's own uplink cannot be ruled out."
    )


async def _failed(org_ref: int, unreachable: bool, moment: datetime) -> None:
    org = await db.get_meraki_org(org_ref)
    if not org:
        return
    since = parse_time(org.get("unreachable_since"))
    if not unreachable or org.get("address_unread"):
        if since is not None:
            await db.update_meraki_org(org_ref, unreachable_since="")
        return
    if since is None:
        await db.update_meraki_org(org_ref, unreachable_since=store_time(moment))
        return
    if moment - since < CONFIRM_AFTER:
        return
    snapshot = await last_collection(org_ref)
    if not snapshot:
        return  # never read
    hosts = await _linked_hosts(org_ref, snapshot)
    if await _monitored(hosts):
        return
    works, words = await _network_works(org_ref, since)
    if not works:
        LOGGER.info("opnsense: %s unreachable, held: nothing shows that Plexus's uplink works", org["name"])
        return
    lost_at = store_time(since)
    note = f"Plexus could not connect to the firewall at two collections in a row, first at {lost_at} UTC. {words}"
    # Imported here: the tracker's cause reader imports this module.
    from netcontrol.routes.topology_availability import record_snapshot_states

    # A read of state only, dated when the connection was first found lost.
    await record_snapshot_states(
        PROVIDER, org_ref, offline_snapshot(snapshot, lost_at, note), now=lost_at, status_read=True
    )


async def failed(org_ref: int, *, unreachable: bool) -> None:
    """A collection of an OPNsense source failed; ``unreachable``: the
    firewall could not be connected to. Never raises."""
    try:
        await _failed(org_ref, unreachable, datetime.now(UTC))
    except Exception as exc:  # noqa: BLE001 - the collection job must end
        LOGGER.warning("opnsense: reachability of source %s not judged: %s", org_ref, type(exc).__name__)


async def answered(org_ref: int) -> None:
    """A collection of an OPNsense source worked. Never raises."""
    try:
        await db.update_meraki_org(org_ref, unreachable_since="", address_unread=False)
    except Exception as exc:  # noqa: BLE001 - the collection is already stored
        LOGGER.warning("opnsense: reachability of source %s not cleared: %s", org_ref, type(exc).__name__)
