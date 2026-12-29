"""An OPNsense firewall's WAN facts (``netcontrol.wan_facts``) from a stored
topology snapshot.

Nothing is asked of the firewall or of an outside service. Each gateway is a
WAN link with its monitor's state, loss and latency at the collection, and the
gateway's address. Earlier readings are those Plexus stored at its
collections. OPNsense gives
no ISP, position or power signal: the ISP comes from a circuit record (else
the address), the position from the Geolocation site the firewall is placed at.
"""

from __future__ import annotations

from collections.abc import Collection

import routes.database as db

from netcontrol.integrations.availability import EDGE_STATES, entity_metrics, node_state
from netcontrol.site_wan_links import CircuitIsps
from netcontrol.wan_facts import (
    SiteWan,
    WanSample,
    WanTunnel,
    WanUplink,
    add_stored_samples,
    name_networks,
)


def sites_wan_facts(snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """What ``snapshot`` holds about the WAN of each of ``site_ids`` it has,
    by site. ``asn``, position and address are not filled in here."""
    nodes = {str(n.get("id")): n for n in snapshot.get("nodes") or []}
    observed = str(snapshot.get("generated_at") or "") or None
    wanted = set(site_ids)
    found = {
        str(site["id"]): SiteWan(
            site_id=str(site["id"]),
            name=str(site.get("name") or site["id"]),
            uplinks=[],
            tunnels=[],
            observed_at=observed,
        )
        for site in snapshot.get("sites") or []
        if str(site.get("id")) in wanted
    }
    for node in nodes.values():
        if node.get("kind") == "appliance" and node.get("site") in found:
            reported = node_state(node.get("status"))
            if reported != "unknown":
                found[node["site"]].edge_online = reported != "down"

    for edge in snapshot.get("edges") or []:
        kind = edge.get("kind")
        # A gateway's link runs from its address node to the firewall, a
        # tunnel from the firewall to the far end.
        uplink = kind == "uplink"
        end = str(edge.get("b" if uplink else "a"))
        node = nodes.get(end)
        if kind not in ("uplink", "vpn3p") or not node or node.get("site") not in found:
            continue
        site = found[node["site"]]
        state = EDGE_STATES.get(str(edge.get("status") or "").lower())
        other = nodes.get(str(edge.get("a" if uplink else "b"))) or {}
        if not uplink:
            name = str(other.get("label") or edge.get("b"))
            if edge.get("label"):
                name = f"{name} ({edge['label']})"
            site.tunnels.append(WanTunnel(device=end, peer=name, state=state, third_party=True))
            continue
        metrics = entity_metrics(edge)
        loss, latency = metrics.get("loss_pct"), metrics.get("latency_ms")
        measured = observed if loss is not None or latency is not None else None
        site.uplinks.append(
            WanUplink(
                device=end,
                name=str(edge.get("b_port") or edge.get("a")),
                state=state,
                public_ip=str(other.get("ip") or "") or None,
                loss_pct=loss,
                latency_ms=latency,
                measured_at=measured,
                samples=[WanSample(at=measured, loss_pct=loss, latency_ms=latency)] if measured else [],
                host_id=(node.get("inventory") or {}).get("host_id"),
                device_offline=node_state(node.get("status")) == "down",
            )
        )
    return found


async def read_sites_wan_facts(org_ref: int, snapshot: dict, site_ids: Collection[str]) -> dict[str, SiteWan]:
    """The whole WAN record of these sites of the OPNsense source ``org_ref``,
    by site.

    A circuit names the ISP of a gateway when its termination has the
    firewall's inventory host and, as the interface, the gateway or the
    interface the gateway is on."""
    sites = sites_wan_facts(snapshot, site_ids)
    await add_stored_samples("opnsense", org_ref, snapshot, sites.values())
    imported: dict[str, set[int]] = {}
    for host in await db.list_source_hosts("opnsense", org_ref):
        imported.setdefault(str(host.get("source_device_id") or ""), set()).add(int(host["id"]))
    # The inventory hosts that are each site's firewall.
    hosts: dict[str, set[int]] = {}
    for node in snapshot.get("nodes") or []:
        site_id = str(node.get("site"))
        if node.get("kind") != "appliance" or site_id not in sites:
            continue
        own = set(imported.get(str(node.get("id")), ()))
        if matched := (node.get("inventory") or {}).get("host_id"):
            own.add(int(matched))
        hosts[str(node.get("id"))] = own

    placed = await db.list_host_sites({h for own in hosts.values() for h in own})
    nodes = {str(n.get("id")): n for n in snapshot.get("nodes") or []}
    for device, own in hosts.items():
        record = next((placed[h] for h in sorted(own) if h in placed), None)
        if record:
            site = sites[str(nodes[device]["site"])]
            site.address = record["address"] or None
            site.lat, site.lng = record["lat"], record["lng"]

    circuits = await CircuitIsps.load()
    interfaces = {
        (str(e.get("b")), str(e.get("b_port"))): e.get("interfaces") or []
        for e in snapshot.get("edges") or []
        if e.get("kind") == "uplink"
    }

    def circuit_isp(uplink: WanUplink) -> str | None:
        return circuits.isp(hosts.get(uplink.device, ()), uplink.name, *interfaces.get((uplink.device, uplink.name), ()))

    await name_networks([u for site in sites.values() for u in site.uplinks], circuit_isp)
    return sites
