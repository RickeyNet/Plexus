"""WAN evidence for an SD-WAN outage, from the local edge's point of view."""

from collections.abc import Collection

import routes.database as db

from netcontrol.integrations.availability import edge_state, node_state
from netcontrol.site_wan_links import CircuitIsps
from netcontrol.wan_facts import SiteWan, WanTunnel, WanUplink, name_networks

from .source import PROVIDER


async def read_sites_wan_facts(org_ref: int, snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """Use source-local device identities, never a fabric IP as an ISP address.
    Tunnel measurements describe the whole path, not either transport."""
    sites = {
        s["id"]: SiteWan(s["id"], s["name"], [], [], observed_at=snapshot.get("generated_at"))
        for s in snapshot.get("sites") or [] if s["id"] in site_ids
    }
    nodes = {n["id"]: n for n in snapshot.get("nodes") or []}
    states: dict[str, set[str]] = {}
    for node in nodes.values():
        if node.get("sdwan_role") == "vedge" and node["site"] in sites:
            states.setdefault(node["site"], set()).add(node_state(node.get("status")))
    for site_id, readings in states.items():
        if readings & {"up", "degraded"}:
            sites[site_id].edge_online = True
        elif readings == {"down"}:
            sites[site_id].edge_online = False

    for edge in snapshot.get("edges") or []:
        uplink = edge["kind"] == "uplink"
        device = edge["b" if uplink else "a"]
        local = nodes.get(device, {})
        site = sites.get(local.get("site", ""))
        if not site:
            continue
        state = edge_state(edge.get("status"))
        if uplink:
            site.uplinks.append(WanUplink(
                device=device, name=edge["b_port"], device_name=local.get("label"),
                state=None if state == "unknown" else state,
                device_offline=node_state(local.get("status")) == "down",
            ))
        elif edge["kind"] == "vpn":
            peer = nodes.get(edge["b"], {})
            site.tunnels.append(WanTunnel(
                device=device, peer=peer.get("label") or edge["b"], state=None if state == "unknown" else state,
            ))

    hosts: dict[str, set[int]] = {}
    for host in await db.list_source_hosts(PROVIDER, org_ref):
        hosts.setdefault(host["source_device_id"], set()).add(int(host["id"]))
    if hosts:
        circuits = await CircuitIsps.load()
        await name_networks(
            [u for site in sites.values() for u in site.uplinks],
            lambda u: circuits.isp(hosts.get(u.device, ()), u.name),
        )
    return sites
