"""The header search: one box that finds things by name.

``GET /api/search?q=<text>&limit=<n>`` (``router``, behind ``require_auth``)
answers ``{"query", "results": [{"kind", "id", "title", "detail", "path"}]}``.
It finds devices (inventory hosts by name, address or model), interfaces (by
name; ``monitoring``), device addresses (interface addresses and ARP entries
by IP; ``inventory`` and ``mac-tracking``) and MAC addresses (forwarding table
entries; ``mac-tracking``), alerts (``monitoring``), sites (``organization``) and
integration entities (the entities integrations track, such as Meraki, Cato and OPNsense devices,
sites and uplinks, from ``monitoring``; cloud accounts and the resources
discovered in them from ``cloud-visibility``).
Each kind is a case of ``search`` with the feature
that reads it.

Access follows the REST routes of each kind, not one feature: a caller gets a
kind only when they hold its feature, and a caller limited to selected
inventory groups (``netcontrol.object_scope``) gets only the rows of hosts they
may read (every kind is a row of one host, tested against that host; an alert
with no host, such as one about a service, only for an unrestricted caller), so a
result never names an object the caller could not open. Sites are tested
against the caller's readable sites and carry no counts or tenant; a tracked
entity is found only when it is matched to a host the caller may read (tested
in SQL, as the availability routes do); cloud
accounts are hidden from a caller limited to selected inventory groups, as
the cloud REST routes hide them. A query shorter than
two characters answers no results. A MAC kind is searched only for text that
can be part of a MAC address (hex digits and ``:``, ``-``, ``.``, not an IPv4
fragment), so an address query does not list unrelated MACs.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

import routes.database as db
from fastapi import APIRouter, Query, Request

from netcontrol.object_scope import readable_host_ids, request_scope, scoped
from netcontrol.routes.organization import readable_site_ids
from netcontrol.routes.shared import caller_features
from netcontrol.routes.topology_availability import PROVIDER_LABELS

router = APIRouter()

MIN_QUERY_LENGTH = 2
MAX_LIMIT = 20
MIN_MAC_DIGITS = 4
_MAC_TEXT = re.compile(r"^[0-9a-f:.\-]+$", re.IGNORECASE)
# An IPv4 fragment: octets 0-255 without leading zeros (so ``001.122`` or
# ``300.123`` are dotted MAC fragments, not addresses); the last group may be
# partly typed or empty.
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4_TEXT = re.compile(rf"^{_OCTET}(?:\.{_OCTET}){{0,2}}(?:\.\d{{0,3}})?$")


def _looks_like_mac(text: str) -> bool:
    """Whether ``text`` can be (part of) a MAC address: at least four hex
    digits, only hex digits and ``:``, ``-``, ``.``, and no IPv4 fragment."""
    if not _MAC_TEXT.match(text) or _IPV4_TEXT.match(text):
        return False
    return len(re.sub(r"[:.\-]", "", text)) >= MIN_MAC_DIGITS


def _interface_result(row: dict) -> dict:
    host = int(row["host_id"])
    name = str(row["if_name"])
    return {
        "kind": "interface",
        "id": int(row["if_index"]),
        "title": name,
        "detail": str(row.get("hostname") or row.get("ip_address") or f"Device {host}"),
        "path": f"/devices/{host}/interfaces?{urlencode({'if': name})}",
    }


def _address_result(row: dict, *, arp: bool) -> dict:
    host = int(row["host_id"])
    where = str(row.get("hostname") or f"Device {host}")
    mac = str(row.get("mac_address") or "")
    # MAC Tracking lists forwarding-table rows only: an ARP entry whose MAC is
    # in none (of the caller's hosts) opens the device that saw the address
    # instead of an empty list; the device page does not show the ARP entry.
    if arp and mac and row.get("in_mac_table"):
        path = f"/network-tools/mac?{urlencode({'mac': mac})}"
    else:
        path = f"/devices/{host}"
    return {
        "kind": "address",
        "id": int(row["id"]),
        "title": str(row["ip_address"]),
        "detail": f"{mac} · seen by {where}" if arp and mac else where,
        "path": path,
    }


def _mac_result(row: dict) -> dict:
    host = int(row["host_id"])
    where = str(row.get("hostname") or f"Device {host}")
    port = str(row.get("port_name") or "").strip()
    vlan = int(row.get("vlan") or 0)
    detail = " · ".join(part for part in (where, port, f"VLAN {vlan}" if vlan else "") if part)
    return {
        "kind": "mac",
        "id": int(row["id"]),
        "title": str(row["mac_address"]),
        "detail": detail,
        "path": f"/network-tools/mac?{urlencode({'mac': row['mac_address']})}",
    }


def _site_result(row: dict) -> dict:
    return {
        "kind": "site",
        "id": int(row["id"]),
        "title": str(row["name"]),
        "detail": " · ".join(
            part for part in (str(row.get("region_name") or "").strip(), str(row.get("address") or "").strip()) if part
        ),
        "path": f"/organization/sites?{urlencode({'site': int(row['id'])})}",
    }


def _integration_result(row: dict) -> dict:
    account = row["entity"] == "account"
    provider = str(row.get("provider") or "").upper()
    kind = str(row.get("resource_type") or "").replace("_", " ").strip()
    parts = (provider, "account") if account else (provider, kind, str(row.get("account_name") or ""))
    return {
        "kind": "integration",
        "id": int(row["id"]),
        "title": str(row["name"]),
        "detail": " · ".join(p for p in parts if p),
        "path": (
            "/cloud-visibility/accounts"
            if account
            else f"/cloud-visibility/topology?{urlencode({'resource': int(row['id'])})}"
        ),
    }


def _entity_result(row: dict) -> dict:
    key = f"{row['provider']}:{int(row['org_ref'])}:{row['entity_type']}:{row['entity_id']}"
    parts = (PROVIDER_LABELS.get(str(row["provider"]), str(row["provider"]).capitalize()), str(row["entity_type"]).replace("_", " "), str(row.get("site") or ""))
    return {
        "kind": "integration",
        "id": int(row["id"]),
        "title": str(row["name"] or row["entity_id"]),
        "detail": " · ".join(p for p in parts if p),
        "path": f"/monitoring/availability/integrations?{urlencode({'entity': key})}",
    }


def _alert_result(row: dict) -> dict:
    where = str(row.get("hostname") or row.get("ip_address") or "").strip()
    state = str(row.get("state") or "")
    title = str(row.get("message") or "").strip() or str(row.get("metric") or row.get("alert_type") or "Alert")
    parts = (str(row.get("severity") or "").capitalize(), state if state in ("acknowledged", "resolved") else "", where)
    return {
        "kind": "alert",
        "id": int(row["id"]),
        "title": title,
        "detail": " · ".join(p for p in parts if p),
        "path": f"/monitoring/alerts/{int(row['id'])}",
    }


def _device_result(row: dict) -> dict:
    name = str(row.get("hostname") or "").strip()
    address = str(row.get("ip_address") or "").strip()
    detail = " · ".join(part for part in (address if name else "", str(row.get("model") or "").strip()) if part)
    return {
        "kind": "device",
        "id": int(row["id"]),
        "title": name or address or f"Device {row['id']}",
        "detail": detail,
        "path": f"/devices/{int(row['id'])}",
    }


@router.get("/api/search")
@scoped("list")
async def search(
    request: Request, q: str = Query(default="", max_length=100), limit: int = Query(default=8, ge=1)
) -> dict:
    """Matches of ``q`` across the kinds the caller may read."""
    text = q.strip()
    results: list[dict] = []
    if len(text) >= MIN_QUERY_LENGTH:
        features = await caller_features(request)
        hosts = await readable_host_ids(request)
        cap = min(limit, MAX_LIMIT)

        def allowed(feature: str) -> bool:
            return features is None or feature in features

        if allowed("inventory"):
            results.extend(_device_result(h) for h in await db.search_hosts(text, host_ids=hosts, limit=cap))
        if allowed("monitoring"):
            results.extend(_interface_result(r) for r in await db.search_interfaces(text, host_ids=hosts, limit=cap))
        if allowed("inventory"):
            results.extend(
                _address_result(r, arp=False) for r in await db.search_host_addresses(text, host_ids=hosts, limit=cap)
            )
        if allowed("mac-tracking"):
            results.extend(
                _address_result(r, arp=True) for r in await db.search_arp_addresses(text, host_ids=hosts, limit=cap)
            )
            if _looks_like_mac(text):
                results.extend(_mac_result(r) for r in await db.search_mac_addresses(text, host_ids=hosts, limit=cap))
        if allowed("monitoring"):
            results.extend(
                _entity_result(r) for r in await db.search_topology_entities(text, host_ids=hosts, limit=cap)
            )
        if allowed("monitoring"):
            results.extend(_alert_result(r) for r in await db.search_monitoring_alerts(text, host_ids=hosts, limit=cap))
        if allowed("organization"):
            sites = await readable_site_ids(request)
            results.extend(_site_result(r) for r in await db.search_geo_sites(text, site_ids=sites, limit=cap))
        if allowed("cloud-visibility") and not (await request_scope(request)).restricted:
            results.extend(_integration_result(r) for r in await db.search_cloud_entities(text, limit=cap))
    return {"query": text, "results": results}
