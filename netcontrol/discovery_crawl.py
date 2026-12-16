"""The discovery crawl: from seed devices out along CDP / LLDP neighbors.

Address scans (Inventory > Discover) find devices in ranges someone names;
a neighbor outside those ranges, or outside the inventory, used to be added
by hand. The crawl walks the CDP and LLDP neighbor tables of the seed
devices over SNMP (``snmp.walk_cdp_lldp_neighbors``), then those of the
neighbors it reaches, hop by hop, and lists every device it saw that the
inventory does not have for an admin to review (``discovery_crawl_finds``,
``routes/db/discovery_crawl.py``). Nothing is added until an admin adds it
(``POST /api/admin/discovery-crawl/finds/add``, into the group they pick).

Setting (auth setting ``discovery_crawl``, ``state.DISCOVERY_CRAWL_CONFIG``,
``GET`` / ``PUT /api/admin/discovery-crawl``; docs/discovery-crawl.md):

- ``seed_host_ids`` / ``seed_group_ids``: where the crawl starts (hop 0).
  A seed needs SNMP (its own profile or its group's) and a confirmed
  address (``managed_targets``).
- ``max_hops``: how far out. A device ``max_hops`` neighbors away from a
  seed is listed but not walked.
- ``address_ranges``: the bounds. Past the seeds only an address inside a
  range is listed or walked; a crawl with no range walks nothing past
  its seeds and lists nothing.
- ``max_devices``: at most this many devices walked in one crawl.
- ``enabled`` / ``interval_hours``: the schedule (``discovery_crawl_loop``,
  once per interval across the app servers that share the database,
  ``db.claim_scheduled_run``). ``POST /api/admin/discovery-crawl/run-now``
  starts one at once.

Credentials: a device outside the inventory is walked with the SNMP config
of the device it was seen from (its seed's, hop by hop); an inventory device
the crawl reaches, with its own. That config goes only to addresses inside
the ranges, which is why a crawl needs them.

A crawl keeps the first sighting of each address (the fewest hops). A
``new`` find the inventory has since gained, or that no crawl has seen for
``FIND_MAX_AGE_DAYS``, is dropped; added and dismissed finds stay, and a
later crawl never brings a dismissed one back as new. One crawl runs at a
time in a process (``RUN_LOCK``); its summary is the auth setting
``discovery_crawl_status``.
"""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol.managed_targets import split_by_confirmation
from netcontrol.schedule_wake import ScheduleWake, run_on_schedule
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.discovery_crawl")

RUN_NAME = "discovery_crawl"
STATUS_KEY = "discovery_crawl_status"
# How often the loop looks whether a crawl is due, and how much earlier than
# a full interval a claim may come.
CHECK_SECONDS = 900
CLAIM_SLACK_SECONDS = 60
# A new find no crawl has seen for this long is dropped.
FIND_MAX_AGE_DAYS = 30
# The SNMP timeout of one walk when the device's config names none.
DEFAULT_TIMEOUT_SECONDS = 3.0

CRAWL_WAKE = ScheduleWake()
RUN_LOCK = asyncio.Lock()

# The heartbeat name of the loop (System health).
LOOP_NAME = "Discovery crawl"

Walker = Callable[[str, dict, float], Awaitable[list[dict] | None]]


def wake_discovery_crawl() -> None:
    """Ask the crawl loop to look at its setting again now."""
    CRAWL_WAKE.wake()


def interval_seconds(cfg: dict | None = None) -> int:
    cfg = state.DISCOVERY_CRAWL_CONFIG if cfg is None else cfg
    return int(cfg.get("interval_hours") or state.DISCOVERY_CRAWL_DEFAULTS["interval_hours"]) * 3600


def neighbor_address(raw: object) -> str:
    """The address of a neighbor as one form (``""``: none, or not an IP
    address, as a CDP address of another family comes as hex)."""
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


def in_ranges(address: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip.version == n.version and ip in n for n in networks)


async def _default_walk(address: str, snmp_config: dict, timeout_seconds: float) -> list[dict] | None:
    from netcontrol.routes.snmp import walk_cdp_lldp_neighbors

    return await walk_cdp_lldp_neighbors(address, snmp_config, timeout_seconds)


def _timeout(snmp_config: dict) -> float:
    try:
        return max(1.0, float(snmp_config.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS))
    except TypeError, ValueError:
        return DEFAULT_TIMEOUT_SECONDS


async def _seed_hosts(cfg: dict) -> list[dict]:
    """The seed hosts of the setting, each once, in the order named."""
    hosts: dict[int, dict] = {}
    for host in await db.get_hosts_by_ids(list(cfg.get("seed_host_ids") or [])):
        hosts.setdefault(int(host["id"]), host)
    for group_id in cfg.get("seed_group_ids") or []:
        for host in await db.get_hosts_for_group(int(group_id)):
            hosts.setdefault(int(host["id"]), host)
    return list(hosts.values())


async def crawl(cfg: dict, *, walk: Walker | None = None) -> dict:
    """One crawl of the setting ``cfg``: ``finds`` (dicts for
    ``db.upsert_discovery_crawl_finds``) and the counts of what it saw.
    ``walk``: ``(address, snmp config, timeout) -> neighbors or None`` (tests
    pass a fake network)."""
    walk = walk or _default_walk
    networks = [ipaddress.ip_network(r, strict=False) for r in cfg.get("address_ranges") or []]
    max_hops = int(cfg.get("max_hops") or 1)
    budget = int(cfg.get("max_devices") or 1)

    inventory_addresses = await db.get_inventory_addresses()
    inventory_hosts = await db.get_all_hosts()
    host_by_address = {str(h.get("ip_address") or "").strip(): h for h in inventory_hosts}

    seeds, _awaiting = split_by_confirmation(await _seed_hosts(cfg))
    seed_pairs = state._hosts_with_snmp_config(seeds)
    counts = {
        "seeds": len(seed_pairs),
        "seeds_without_snmp": len(seeds) - len(seed_pairs) + len(_awaiting),
        "walked": 0,
        "no_answer": 0,
        "in_inventory": 0,
        "out_of_range": 0,
        "no_address": 0,
        "device_limit_reached": False,
    }

    # One level of the crawl: (address, name, host id or None, SNMP config).
    level: list[tuple[str, str, int | None, dict]] = [
        (str(h["ip_address"]).strip(), str(h.get("hostname") or ""), int(h["id"]), cfg_) for h, cfg_ in seed_pairs
    ]
    queued = {a for a, *_ in level}
    finds: dict[str, dict] = {}
    sem = state.device_op_semaphore()

    async def _walk_one(address: str, snmp_config: dict) -> list[dict] | None:
        async with sem:
            try:
                return await walk(address, snmp_config, _timeout(snmp_config))
            except Exception as exc:  # noqa: BLE001 - one device never stops the crawl
                LOGGER.info("discovery crawl: walk of %s failed: %s", address, type(exc).__name__)
                return None

    hop = 0
    while level and hop < max_hops:
        if counts["walked"] + len(level) > budget:
            level = level[: max(0, budget - counts["walked"])]
            counts["device_limit_reached"] = True
        if not level:
            break
        results = await asyncio.gather(*(_walk_one(address, snmp_config) for address, _, _, snmp_config in level))
        counts["walked"] += len(level)
        hop += 1
        next_level: list[tuple[str, str, int | None, dict]] = []
        for (address, name, host_id, snmp_config), neighbors in zip(level, results):
            if neighbors is None:
                counts["no_answer"] += 1
                if address in finds:
                    finds[address]["snmp_answered"] = 0
                continue
            if address in finds:
                finds[address]["snmp_answered"] = 1
            for nbr in neighbors:
                nbr_address = neighbor_address(nbr.get("remote_ip"))
                if not nbr_address:
                    counts["no_address"] += 1
                    continue
                if nbr_address in queued:
                    continue
                if not in_ranges(nbr_address, networks):
                    counts["out_of_range"] += 1
                    continue
                queued.add(nbr_address)
                if nbr_address in inventory_addresses:
                    counts["in_inventory"] += 1
                    known = host_by_address.get(nbr_address)
                    if known is None or not split_by_confirmation([known])[0]:
                        continue
                    pairs = state._hosts_with_snmp_config([known])
                    if pairs:
                        next_level.append(
                            (nbr_address, str(known.get("hostname") or ""), int(known["id"]), pairs[0][1])
                        )
                    continue
                finds[nbr_address] = {
                    "ip_address": nbr_address,
                    "hostname": str(nbr.get("remote_device_name") or "")[:255],
                    "platform": str(nbr.get("remote_platform") or "")[:255],
                    "protocol": str(nbr.get("protocol") or ""),
                    "seen_from_host_id": host_id,
                    "seen_from_name": name[:255],
                    "seen_from_ip": address,
                    "local_interface": str(nbr.get("local_interface") or "")[:255],
                    "remote_interface": str(nbr.get("remote_interface") or "")[:255],
                    "hops": hop,
                    # -1: not walked (past the hop or device limit), 0: no
                    # answer, 1: answered (set when its level is walked).
                    "snmp_answered": -1,
                }
                # Walked with the config of the device it was seen from.
                next_level.append((nbr_address, finds[nbr_address]["hostname"], None, snmp_config))
        level = next_level
    return {"finds": list(finds.values()), "inventory_addresses": inventory_addresses, **counts}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def get_status() -> dict:
    """The summary of the last crawl, and whether one is running here."""
    status = await db.get_auth_setting(STATUS_KEY) or {}
    return {**status, "running": RUN_LOCK.locked()}


async def run_crawl(cfg: dict | None = None, *, walk: Walker | None = None) -> dict:
    """Crawl now, store the finds and the summary; the summary. Raises
    ``RuntimeError`` when a crawl is already running in this process."""
    if RUN_LOCK.locked():
        raise RuntimeError("a discovery crawl is already running")
    async with RUN_LOCK:
        cfg = dict(state.DISCOVERY_CRAWL_CONFIG if cfg is None else cfg)
        started = _now()
        try:
            result = await crawl(cfg, walk=walk)
            new = await db.upsert_discovery_crawl_finds(result["finds"])
            await db.prune_discovery_crawl_finds(result["inventory_addresses"], FIND_MAX_AGE_DAYS)
            summary: dict[str, Any] = {k: v for k, v in result.items() if k not in ("finds", "inventory_addresses")}
            summary.update(
                {
                    "ok": True,
                    "found": len(result["finds"]),
                    "new": new,
                    "no_ranges": not cfg.get("address_ranges"),
                }
            )
        except Exception as exc:  # noqa: BLE001 - the summary says it failed
            LOGGER.warning("discovery crawl failed: %s", type(exc).__name__)
            summary = {"ok": False, "error": "The crawl failed; the server log has the details."}
        summary.update({"started_at": started, "finished_at": _now()})
        try:
            await db.set_auth_setting(STATUS_KEY, summary)
        except Exception as exc:  # noqa: BLE001 - the finds are stored already
            LOGGER.warning("discovery crawl: summary not saved: %s", type(exc).__name__)
        LOGGER.info(
            "discovery crawl: walked %s, found %s (%s new)",
            summary.get("walked", 0),
            summary.get("found", 0),
            summary.get("new", 0),
        )
        return summary


async def scheduled_pass() -> dict | None:
    """A crawl when the interval has passed since the last one of any app
    process (``None``: not due, or one is running)."""
    if RUN_LOCK.locked():
        return None
    gap = max(CLAIM_SLACK_SECONDS, interval_seconds() - CLAIM_SLACK_SECONDS)
    if not await db.claim_scheduled_run(RUN_NAME, gap):
        return None
    return await run_crawl()


async def discovery_crawl_loop() -> None:
    """Crawl once per ``interval_hours`` while the setting is enabled
    (``scheduled_pass``, looked at every ``CHECK_SECONDS`` and at once when
    the setting changes)."""
    await run_on_schedule(
        CRAWL_WAKE,
        lambda: CHECK_SECONDS,
        lambda: bool(state.DISCOVERY_CRAWL_CONFIG.get("enabled")),
        lambda: scheduled_pass(),
        name=LOOP_NAME,
        pass_on_wake=True,
    )
