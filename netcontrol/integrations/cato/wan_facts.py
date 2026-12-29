"""A Cato site's WAN facts (``netcontrol.wan_facts``) from a stored topology
snapshot.

Nothing is asked of Cato or of the site. A Socket's WAN links give their
state, public address, ISP and, after a full collection, the newest loss and
latency; earlier ones come from what Plexus stored. Cato gives no coordinates, no power signal, and no state per IPsec
tunnel: an IPsec site's tunnels are only known to be down when the whole site
is.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from datetime import timedelta

import routes.database as db

from netcontrol.integrations.availability import EDGE_STATES, node_state
from netcontrol.integrations.link_metrics import WINDOW_SECONDS, edge_samples
from netcontrol.site_wan_links import CircuitIsps, section_values
from netcontrol.wan_facts import (
    SiteWan,
    WanSample,
    WanTunnel,
    WanUplink,
    add_stored_samples,
    name_networks,
)


def _uplink(device: str, socket: dict, edge: dict, wan: dict) -> WanUplink:
    told = section_values(wan, "Public IP", "Provider")
    samples = [
        WanSample(at=s["at"], loss_pct=s.get("loss_pct"), latency_ms=s.get("latency_ms"))
        for s in edge_samples(edge)
    ]
    # The newest reading of the link itself; a sample may hold only traffic.
    latest = next((s for s in reversed(samples) if s.loss_pct is not None or s.latency_ms is not None), None)
    isp = told.get("Provider")
    return WanUplink(
        device=device,
        device_name=str(socket.get("label") or "") or None,
        name=str(edge.get("b_port") or wan.get("id")),
        state=EDGE_STATES.get(str(edge.get("status") or "").lower()),
        public_ip=told.get("Public IP"),
        isp=isp,
        isp_source="vendor" if isp else None,
        loss_pct=latest.loss_pct if latest else None,
        latency_ms=latest.latency_ms if latest else None,
        measured_at=latest.at if latest else None,
        host_id=(socket.get("inventory") or {}).get("host_id"),
        samples=samples,
    )


def sites_wan_facts(snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """What ``snapshot`` holds about the WAN of each of ``site_ids`` it has,
    by site. ``asn`` is not filled in here."""
    nodes = {str(n.get("id")): n for n in snapshot.get("nodes") or []}
    wanted = set(site_ids)
    found = {
        str(site["id"]): SiteWan(
            site_id=str(site["id"]),
            name=str(site.get("name") or site["id"]),
            uplinks=[],
            tunnels=[],
            address=section_values(site, "Address").get("Address"),
            observed_at=str(snapshot.get("generated_at") or "") or None,
        )
        for site in snapshot.get("sites") or []
        if str(site.get("id")) in wanted
    }
    # The states of each site's Sockets; a site without one has none.
    sockets: dict[str, set[str]] = defaultdict(set)
    for node_id, node in nodes.items():
        if node_id.startswith("d:") and node.get("site") in found:
            sockets[node["site"]].add(node_state(node.get("status")))
    for site_id, states in sockets.items():
        if states & {"up", "degraded"}:
            found[site_id].edge_online = True
        elif states == {"down"}:
            found[site_id].edge_online = False

    for edge in snapshot.get("edges") or []:
        kind = edge.get("kind")
        # A WAN link runs from its address node to the device, a tunnel from
        # the device to Cato.
        end = str(edge.get("b" if kind == "uplink" else "a"))
        node = nodes.get(end)
        if kind not in ("uplink", "vpn", "vpn3p") or not node or node.get("site") not in found:
            continue
        site = found[node["site"]]
        if kind == "uplink":
            found_link = _uplink(end, node, edge, nodes.get(str(edge.get("a"))) or {})
            found_link.device_offline = node_state(node.get("status")) == "down"
            site.uplinks.append(found_link)
            continue
        peer = nodes.get(str(edge.get("b"))) or {}
        state = EDGE_STATES.get(str(edge.get("status") or "").lower())
        if kind == "vpn3p" and state != "down":
            state = None  # derived from the site's state: Cato reports none per tunnel
        name = str(peer.get("label") or edge.get("b"))
        if kind == "vpn3p":
            name = f"{name} ({edge.get('label')})"
        site.tunnels.append(WanTunnel(device=end, peer=name, state=state))
    return found


async def read_sites_wan_facts(org_ref: int, snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """The whole WAN record of these sites of the Cato source ``org_ref``, by
    site. Takes the same few queries for one site as for thousands.

    A circuit names the ISP of a link when its termination has the Socket's
    inventory host and the link as the interface."""
    sites = sites_wan_facts(snapshot, site_ids)
    # Cato's buckets start where the collection asked from, so they can overlap.
    await add_stored_samples(
        "cato", org_ref, snapshot, sites.values(), bucket=timedelta(seconds=WINDOW_SECONDS)
    )
    circuits = await CircuitIsps.load()
    hosts: dict[str, set[int]] = defaultdict(set)
    for host in await db.list_source_hosts("cato", org_ref) if circuits.host_ids else []:
        hosts[str(host.get("source_device_id") or "")].add(int(host["id"]))

    def circuit_isp(uplink: WanUplink) -> str | None:
        own = {int(uplink.host_id)} if uplink.host_id else set()
        return circuits.isp(hosts.get(uplink.device, set()) | own, uplink.name)

    await name_networks([u for site in sites.values() for u in site.uplinks], circuit_isp)
    return sites
