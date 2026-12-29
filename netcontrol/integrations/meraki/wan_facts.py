"""A Meraki site's WAN facts (``netcontrol.wan_facts``) from a stored topology
snapshot.

Nothing is asked of Meraki or of the site: uplinks, tunnels, loss and latency
are read as the alert diagnostics read them (``wan_diagnostics``), and earlier
loss and latency from what Plexus stored. A snapshot
stored before the site carried its address has it only as the device's
"Address" detail, and has no coordinates.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from typing import Any

import routes.database as db

from netcontrol.integrations.availability import EDGE_STATES, node_state
from netcontrol.integrations.meraki.wan_diagnostics import parse_snapshot
from netcontrol.port_links import meraki_device_of
from netcontrol.site_wan_links import CircuitIsps
from netcontrol.wan_facts import SiteWan, WanTunnel, WanUplink, add_stored_samples, name_networks


def _text(value: Any) -> str | None:
    return str(value or "").strip() or None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _state(status: str) -> str | None:
    status = status.strip().lower()
    return "not_connected" if status == "not connected" else EDGE_STATES.get(status)


def _overview_address(node: dict) -> str | None:
    for section in node.get("sections") or []:
        if section.get("title") == "Overview":
            return next((_text(r[1]) for r in section.get("rows") or [] if r[0] == "Address"), None)
    return None


def _old_address(members: list[dict]) -> str | None:
    """The address of a site of an older snapshot: the one its appliances
    give or, when they give none, the one its other devices give. Devices
    that disagree leave it unknown."""
    for group in ([n for n in members if n.get("kind") == "appliance"], members):
        found = {a for n in group if (a := _overview_address(n))}
        if found:
            return found.pop() if len(found) == 1 else None
    return None


def sites_wan_facts(snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """What ``snapshot`` holds about the WAN of each of ``site_ids`` it has,
    by site. ``asn`` is not filled in here."""
    views = parse_snapshot(snapshot, tunnels_without_uplinks=True)
    members: dict[str, list[dict]] = defaultdict(list)
    for node in snapshot.get("nodes") or []:
        if str(node.get("id")).startswith("d:"):
            members[str(node.get("site") or "")].append(node)
    wanted = {i for i in site_ids if not i.startswith("__")}
    return {
        str(site["id"]): _site_facts(snapshot, site, members[str(site["id"])], views)
        for site in snapshot.get("sites") or []
        if site.get("id") in wanted
    }


def site_wan_facts(snapshot: dict, site_id: str) -> SiteWan | None:
    """``sites_wan_facts`` of one site; ``None`` when there is no such site."""
    return sites_wan_facts(snapshot, [site_id]).get(site_id)


def _site_facts(snapshot: dict, site: dict, members: list[dict], views: dict[str, dict[str, Any]]) -> SiteWan:
    site_id = str(site["id"])
    facts = SiteWan(
        site_id=site_id,
        name=str(site.get("name") or site_id),
        uplinks=[],
        tunnels=[],
        address=_text(site.get("address")) or _old_address(members),
        lat=_number(site.get("lat")),
        lng=_number(site.get("lng")),
        observed_at=_text(snapshot.get("generated_at")),
    )
    edges: set[str] = set()
    for node in members:
        device = str(node["id"])[2:].upper()
        view = views.get(device)
        if view is None:
            continue
        reported = node_state(node.get("status"))
        edges.add(reported)
        for iface, row in view["table"].items():
            entry = view["wan"].get(iface) or {}
            sample = entry.get("sample") or {}
            isp = _text((entry.get("rows") or {}).get("Provider"))
            facts.uplinks.append(
                WanUplink(
                    device=device,
                    name=iface,
                    state=_state(row.get("Status", "")),
                    public_ip=_text(row.get("Public IP")),
                    isp=isp,
                    isp_source="vendor" if isp else None,
                    loss_pct=_number(sample.get("loss_pct")),
                    latency_ms=_number(sample.get("latency_ms")),
                    measured_at=_text(sample.get("at")),
                    host_id=(node.get("inventory") or {}).get("host_id"),
                    device_offline=reported == "down",
                )
            )
        facts.tunnels += [
            WanTunnel(device=device, peer=t["label"], state=_state(t["status"]), third_party=t["third_party"])
            for t in view["tunnels"]
        ]
    if edges & {"up", "degraded"}:
        facts.edge_online = True
    elif edges == {"down"}:
        facts.edge_online = False
    return facts


async def read_sites_wan_facts(org_ref: int, snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """The whole WAN record of these sites of the Meraki source ``org_ref``,
    by site. Takes the same few queries for one site as for thousands.

    A circuit names the ISP of an uplink when its termination has the
    appliance's inventory host and the uplink as the interface."""
    sites = sites_wan_facts(snapshot, site_ids)
    await add_stored_samples("meraki", org_ref, snapshot, sites.values(), lambda node: node[2:].upper())
    circuits = await CircuitIsps.load()
    hosts: dict[str, set[int]] = defaultdict(set)
    for host in await db.get_hosts_by_ids(circuits.host_ids) if circuits.host_ids else []:
        linked = meraki_device_of(host)
        if linked and linked[0] == org_ref:
            hosts[linked[1]].add(int(host["id"]))

    def circuit_isp(uplink: WanUplink) -> str | None:
        own = {int(uplink.host_id)} if uplink.host_id else set()
        return circuits.isp(hosts.get(uplink.device, set()) | own, uplink.name)

    await name_networks([u for site in sites.values() for u in site.uplinks], circuit_isp)
    return sites


async def read_site_wan_facts(org_ref: int, snapshot: dict, site_id: str) -> SiteWan | None:
    """``read_sites_wan_facts`` of one site; ``None`` when there is no such site."""
    return (await read_sites_wan_facts(org_ref, snapshot, [site_id])).get(site_id)
