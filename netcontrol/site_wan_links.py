"""Each site's WAN links and their ISP, and the regional outages among them.

The part of ``netcontrol.regional_outage`` that reads and writes. The
availability tracker (``netcontrol.routes.topology_availability``) calls it
for every source of any vendor, in this order:

- ``note_read``: before a read is applied, whether the source went long
  without one;
- ``record``: after a full collection, the ISP and position of each WAN link;
- ``outages``: when alerts are due, the regional outage each down entity is
  part of;
- ``refresh_alerts``: once the alerts are stored, the open ones of every
  source whose outage has grown since.

A link's ISP is named as in the WAN record (``wan_facts.name_networks``). Its
position is that of the Geolocation site its device is placed at, else what
the vendor gives; with neither, the city the vendor names is its area. Nothing
here raises: without it an alert goes out as it would have.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Collection
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

import routes.database as db

from netcontrol import inventory_sites
from netcontrol.floor_geometry import valid_latlng
from netcontrol.integrations.meraki.forwarding import is_public_address
from netcontrol.integrations.meraki.wan_diagnostics import norm_iface
from netcontrol.integrations.traffic import parse_time, store_time
from netcontrol.outage_cause import POWER, REGIONAL, keep_earlier, keep_outside, regional_cause
from netcontrol.regional_outage import MAX_READ_GAP, MIN_SITES, WINDOW, Ident, SiteLink, regional_outages
from netcontrol.telemetry import configure_logging
from netcontrol.wan_facts import RegionalOutage, WanUplink, name_networks

LOGGER = configure_logging("plexus.site_wan_links")

# An alert does not wait longer than this for the comparison.
BUDGET_SECONDS = 5.0
# One refresh at a time: a slower one must not write an older count.
REFRESH_LOCK = asyncio.Lock()


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _moment(now: str | None) -> datetime:
    return parse_time(now) or datetime.now(UTC)


def iface_key(name: Any) -> str:
    """An interface name for comparison ("WAN 1" and "wan1" are one)."""
    return norm_iface(name) or re.sub(r"[\W_]+", "", _text(name)).lower()


class CircuitIsps:
    """The provider of the active circuit that ends on each interface: its
    termination names the inventory host and the interface."""

    def __init__(self) -> None:
        self._by_host: dict[tuple[int, str], set[str]] = {}

    @classmethod
    async def load(cls) -> CircuitIsps:
        found = cls()
        for circuit in await db.list_circuits(status="active"):
            provider = _text(circuit.get("provider_name"))
            for end in circuit.get("terminations") or []:
                if provider and end.get("host_id") is not None:
                    key = (int(end["host_id"]), iface_key(end.get("interface_name")))
                    found._by_host.setdefault(key, set()).add(provider)
        return found

    @property
    def host_ids(self) -> list[int]:
        return sorted({host_id for host_id, _ in self._by_host})

    def isp(self, host_ids: Collection[int], *interfaces: str) -> str | None:
        """The provider on a link of a device that is any of these hosts;
        ``interfaces`` are the names the link goes by. ``None`` when there is
        none, or two claim it."""
        names: set[str] = set()
        for host_id in host_ids:
            for interface in interfaces:
                names |= self._by_host.get((host_id, iface_key(interface)), set())
        return names.pop() if len(names) == 1 else None


def section_values(item: dict, *wanted: str) -> dict[str, str]:
    """The first value of each wanted row in the detail sections of a site or node."""
    found: dict[str, str] = {}
    for section in item.get("sections") or []:
        if isinstance(section, dict) and section.get("kind") == "kv":
            for row in section.get("rows") or []:
                if len(row) >= 2 and row[0] in wanted and _text(row[1]):
                    found.setdefault(str(row[0]), _text(row[1]))
    return found


def _place(site: dict) -> str:
    """The city a vendor names for a site, with its state and country."""
    rows = section_values(site, "City", "State", "Country")
    if not rows.get("City"):
        return ""
    return "|".join(rows.get(key, "").lower() for key in ("City", "State", "Country"))


async def _read_links(provider: str, org_ref: int, snapshot: dict, entities: list[dict]) -> list[dict]:
    """The rows of ``site_wan_links`` a collection gives."""
    nodes = {_text(n.get("id")): n for n in snapshot.get("nodes") or [] if isinstance(n, dict)}
    sites = {_text(s.get("id")): s for s in snapshot.get("sites") or [] if isinstance(s, dict)}
    ports = {
        (_text(e.get("a")), _text(e.get("b"))): _text(e.get("b_port"))
        for e in snapshot.get("edges") or []
        if isinstance(e, dict) and e.get("kind") == "uplink"
    }
    # Other names a link goes by (the interface an OPNsense gateway is on).
    aliases = {
        (_text(e.get("b")), _text(e.get("b_port"))): e.get("interfaces") or []
        for e in snapshot.get("edges") or []
        if isinstance(e, dict) and e.get("kind") == "uplink"
    }
    hosts: dict[str, set[int]] = {}
    for host in await db.list_source_hosts(provider, org_ref):
        hosts.setdefault(_text(host.get("source_device_id")), set()).add(int(host["id"]))
    for entity in entities:
        if entity["entity_type"] == "device" and entity.get("host_id"):
            hosts.setdefault(str(entity["entity_id"]), set()).add(int(entity["host_id"]))

    rows: list[dict] = []
    uplinks: list[WanUplink] = []
    for entity in entities:
        if entity["entity_type"] != "uplink":
            continue
        meta = entity.get("meta") or {}
        wan, device_id = nodes.get(_text(meta.get("a"))) or {}, _text(meta.get("b"))
        site_id = _text((nodes.get(device_id) or {}).get("site"))
        if not site_id:
            continue
        told = section_values(wan, "Provider", "Public IP")
        name = ports.get((_text(meta.get("a")), device_id)) or str(entity["entity_id"])
        isp = told.get("Provider") or None
        uplinks.append(
            WanUplink(
                device=device_id,
                name=name,
                state=entity.get("state"),
                public_ip=told.get("Public IP") or _text(wan.get("ip")) or None,
                isp=isp,
                isp_source="vendor" if isp else None,
            )
        )
        rows.append(
            {
                "provider": provider,
                "org_ref": int(org_ref),
                "entity_id": str(entity["entity_id"]),
                "device_id": device_id,
                "site_id": site_id,
                "name": name,
            }
        )
    circuits = await CircuitIsps.load() if uplinks else CircuitIsps()
    await name_networks(
        uplinks, lambda u: circuits.isp(hosts.get(u.device, ()), u.name, *aliases.get((u.device, u.name), ()))
    )
    placed = await db.list_host_positions({h for u in uplinks for h in hosts.get(u.device, ())})
    for row, uplink in zip(rows, uplinks, strict=True):
        site = sites.get(row["site_id"]) or {}
        own = next((placed[h] for h in sorted(hosts.get(uplink.device, ())) if h in placed), None)
        position = own or valid_latlng(site.get("lat"), site.get("lng"))
        row.update(
            isp=uplink.isp or "",
            isp_source=uplink.isp_source or "",
            asn=uplink.asn,
            lat=position[0] if position else None,
            lng=position[1] if position else None,
            place=_place(site),
            country=_text(site.get("country_code")).upper(),
            up=uplink.state in ("up", "degraded"),
            # Not stored: whether this read could tell the network number.
            addressed=is_public_address(uplink.public_ip),
        )
    return rows


def _same(row: dict, old: dict) -> bool:
    def value(item: dict, column: str) -> Any:
        found = item.get(column)
        # The database keeps a position with fewer digits.
        return round(float(found), 4) if column in ("lat", "lng") and found is not None else found

    return all(value(row, c) == value(old, c) for c in db.SITE_WAN_LINK_COLUMNS)


async def note_read(provider: str, org_ref: int, now: str) -> None:
    """The source is being read at ``now``, and the states are not applied
    yet: when it was not read for long before, what it now finds down is
    marked as gone down at an unknown time."""
    try:
        reads = await _status_reads()
        times = [parse_time(await db.last_source_seen(provider, org_ref)), reads.get((provider, int(org_ref)))]
        last = max((t for t in times if t is not None), default=None)
        if last is not None and _moment(now) - last > MAX_READ_GAP:
            await db.mark_source_read_gap(provider, org_ref, now)
    except Exception as exc:  # noqa: BLE001 - tracking goes on without it
        LOGGER.warning("site WAN links: last read of %s %s not checked: %s", provider, org_ref, type(exc).__name__)


async def _status_reads() -> dict[tuple[str, int], datetime | None]:
    """When each source's last status read that worked was."""
    return {
        (str(r["provider"]), int(r["org_ref"])): parse_time(r.get("last_ok_at"))
        for r in await db.list_source_status_reads()
    }


async def record(
    provider: str, org_ref: int, snapshot: dict, entities: list[dict], *, clean: Collection[str] = ()
) -> None:
    """Store the links of a full collection. A link that is down, or up (also
    reconnecting) with no public address, keeps the network number it had, and
    its ISP when nothing names one now: vendors leave the address of such a
    link out, and without its number it would not be compared with the links
    of its ISP that work. A link the collection does not report is forgotten
    only when that proves it is gone (``clean``, see ``clean_entity_types``) and
    its device works: an offline device reports no links."""
    try:
        old = {str(r["entity_id"]): r for r in await db.list_site_wan_links(provider, org_ref)}
        rows = await _read_links(provider, org_ref, snapshot, entities)
        changed = []
        for row in rows:
            before = old.get(row["entity_id"])
            if (
                before
                and row["asn"] is None
                and (not row["up"] or (not row["addressed"] and before["asn"] is not None))
            ):
                row["asn"] = before["asn"]
                if not row["isp"]:
                    row.update(isp=before["isp"], isp_source=before["isp_source"])
            if before is None or not _same(row, before):
                changed.append(row)
        devices = {str(e["entity_id"]): e.get("state") for e in entities if e["entity_type"] == "device"}
        reported = {row["entity_id"] for row in rows}
        gone = [
            row
            for key, row in old.items()
            if key not in reported
            and "uplink" in clean
            and devices.get(str(row["device_id"]), "up") in ("up", "degraded")
        ]
        await db.save_site_wan_links(changed, gone)
    except Exception as exc:  # noqa: BLE001 - the states are already stored
        LOGGER.warning("site WAN links: %s %s not recorded: %s", provider, org_ref, type(exc).__name__)


async def _compare(
    provider: str, org_ref: int, moment: datetime, *, since: datetime | None, idents: Collection[Ident]
) -> dict[Ident, RegionalOutage]:
    rows = await db.load_site_links()
    reads = await _status_reads()
    links = []
    for row in rows:
        source = (str(row["provider"]), int(row["org_ref"]))
        times = [t for t in (parse_time(row["last_seen"]), reads.get(source)) if t is not None]
        links.append(
            SiteLink(
                **{column: row[column] for column in db.SITE_WAN_LINK_COLUMNS},
                state=str(row["state"] or ""),
                down_since=parse_time(row["down_since"]),
                device_state=str(row["device_state"] or ""),
                device_down_since=parse_time(row["device_down_since"]),
                # The read being tracked now is noted as done only afterwards.
                read_at=moment if source == (provider, int(org_ref)) else max(times, default=None),
                gap_at=parse_time(row["gap_at"]),
            )
        )
    # The sites inventory hosts make up are compared with them.
    try:
        links += inventory_sites.links(await inventory_sites.load(), moment)
    except Exception as exc:  # noqa: BLE001 - the integrations are compared all the same
        LOGGER.warning("site WAN links: inventory sites not compared: %s", type(exc).__name__)
    return await asyncio.to_thread(regional_outages, links, since=since, idents=idents)


async def outages_of(idents: Collection[Ident], moment: datetime) -> dict[Ident, RegionalOutage]:
    """The regional outages these entities, of any source, are part of."""
    if not idents:
        return {}
    return await _compare(inventory_sites.PROVIDER, 0, moment, since=None, idents=idents)


async def outages(
    provider: str, org_ref: int, down: Collection[dict], *, now: str | None = None
) -> dict[Ident, RegionalOutage]:
    """The regional outages the entities ``down`` (transitions about to
    alert) are part of, by entity; empty when it cannot be told in time."""
    idents = {(provider, int(org_ref), str(t["entity_type"]), str(t["entity_id"])) for t in down}
    if not idents:
        return {}
    try:
        return await asyncio.wait_for(
            _compare(provider, org_ref, _moment(now), since=None, idents=idents), BUDGET_SECONDS
        )
    except Exception as exc:  # noqa: BLE001 - the alerts go out without it
        LOGGER.warning("site WAN links: regional outages not compared: %s", type(exc).__name__)
        return {}


def grown(stored: str | None, outage: RegionalOutage) -> bool:
    """Whether an alert that carries ``stored`` should say ``outage`` instead.
    A power problem stays, and a count does not shrink as sites come back."""
    try:
        cause = json.loads(stored or "{}")
        if cause.get("cause") == POWER:
            return False
        if cause.get("cause") != REGIONAL:
            return True
        said = cause["regional"]
        return (outage.affected, outage.comparable) > (int(said["affected"]), int(said["comparable"]))
    except AttributeError, KeyError, TypeError, ValueError:
        return True


async def refresh_alerts(provider: str, org_ref: int, *, now: str | None = None) -> int:
    """Bring the open alerts of every source up to date with the regional
    outages of the last hour, after a read of one source: sites that joined
    are counted, and an alert raised before there were enough of them says so
    now. Sends no notice. Returns how many alerts changed.

    It looks at what is stored, not at what this read changed, so a restart
    in between is made up for by the next read."""
    try:
        moment = _moment(now)
        since = moment - WINDOW
        if await db.count_recent_drops(store_time(since)) < MIN_SITES:
            return 0
        async with REFRESH_LOCK:
            found = await _compare(provider, org_ref, moment, since=since, idents=())
            by_key = {"topo:" + ":".join(str(part) for part in ident): outage for ident, outage in found.items()}
            changed = {}
            for alert in await db.list_open_alert_causes(by_key):
                stored, outage = alert.get("outage_cause"), by_key[str(alert["dedup_key"])]
                if grown(stored, outage):
                    cause = keep_outside(stored, asdict(regional_cause(outage)))
                    changed[int(alert["id"])] = json.dumps(keep_earlier(stored, cause))
            await db.set_alert_causes(changed)
        return len(changed)
    except Exception as exc:  # noqa: BLE001 - the alerts stay as they are
        LOGGER.warning("site WAN links: open alerts not updated: %s", type(exc).__name__)
        return 0
