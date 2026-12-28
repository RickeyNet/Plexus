"""A Meraki site's WAN facts (``netcontrol.wan_facts``) from a stored topology
snapshot.

Nothing is asked of Meraki or of the site: uplinks, tunnels, loss and latency
are read as the alert diagnostics read them (``wan_diagnostics``). A snapshot
stored before the site carried its address has it only as the device's
"Address" detail, and has no coordinates.
"""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol.integrations.availability import EDGE_STATES, node_state
from netcontrol.integrations.meraki.wan_diagnostics import norm_iface, parse_snapshot
from netcontrol.port_links import meraki_device_of
from netcontrol.wan_facts import SiteWan, WanTunnel, WanUplink, add_networks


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


def site_wan_facts(snapshot: dict, site_id: str) -> SiteWan | None:
    """What ``snapshot`` holds about the WAN of the site ``site_id``;
    ``None`` when it has no such site. ``asn`` is not filled in here."""
    site = next(
        (s for s in snapshot.get("sites") or [] if s.get("id") == site_id and not site_id.startswith("__")), None
    )
    if site is None:
        return None
    members = [n for n in snapshot.get("nodes") or [] if n.get("site") == site_id and str(n.get("id")).startswith("d:")]
    views = parse_snapshot(snapshot)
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
        edges.add(node_state(node.get("status")))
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


async def _circuit_isps(org_ref: int, site: SiteWan) -> dict[tuple[str, str], str]:
    """The provider of the active circuit that ends on each uplink: its
    termination names the appliance's inventory host and the uplink as the
    interface. An uplink two providers claim gets none."""
    ends = [
        (int(t["host_id"]), norm_iface(t.get("interface_name")), str(circuit.get("provider_name") or ""))
        for circuit in await db.list_circuits(status="active")
        for t in circuit.get("terminations") or []
        if t.get("host_id") is not None
    ]
    if not ends:
        return {}
    linked = {h["id"]: meraki_device_of(h) for h in await db.get_hosts_by_ids(sorted({e[0] for e in ends}))}
    found: dict[tuple[str, str], set[str]] = {}
    for host_id, iface, provider in ends:
        for uplink in site.uplinks:
            if iface == uplink.name and provider:
                if host_id == uplink.host_id or linked.get(host_id) == (org_ref, uplink.device):
                    found.setdefault((uplink.device, uplink.name), set()).add(provider)
    return {key: names.pop() for key, names in found.items() if len(names) == 1}


async def read_site_wan_facts(org_ref: int, snapshot: dict, site_id: str) -> SiteWan | None:
    """The whole WAN record of one site of the Meraki source ``org_ref``."""
    site = site_wan_facts(snapshot, site_id)
    if site is None:
        return None
    return await add_networks(site, await _circuit_isps(org_ref, site))
