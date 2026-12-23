"""IPAM tools: the next free subnet of a range or an aggregate, what
IPAM knows about one address, and the subnets by how full they are.

``ipam_next_prefix`` gives the answer of ``GET /api/ipam/next-prefix``
through the same function (``netcontrol.routes.ipam_model.find_next_prefixes``),
with the owner's object scope in place of the route's request: an
aggregate the owner may not read is "not found", as on the route. The
route's errors come back as tool errors with the route's message.

Defining the block stays with ``POST /api/ipam/next-prefix`` (admin):
MCP tools are read-only.

``ipam_address_lookup`` gives the answer of ``GET /api/ipam/address/{ip}``
the same way (``netcontrol.routes.ipam.find_address_context``): the subnets,
interfaces and sightings of the owner's scope only. The MAC address and
switch port of a seen address need the ``mac-tracking`` feature on the
owner, as on the route.

``ipam_subnets`` lists the subnets of ``GET /api/ipam/overview`` through
the same function (``netcontrol.routes.ipam.read_overview``) with the
route's defaults: cloud, topology and external subnets are in it, guessed
ones are not, and an owner limited by object scope gets the subnets of its
inventory groups and tenants only (no cloud or topology subnet), as on the
route. The filters, the order and the limit are the tool's own.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from netcontrol.ipam_model import NEXT_PREFIX_COUNT_MAX
from netcontrol.mcp.auth import McpContext, owner_scope
from netcontrol.mcp.registry import Tool, ToolError, register
from netcontrol.mcp.tools._common import schema

# A record id: a positive 32-bit integer, as the database stores it.
_ID: dict[str, Any] = {"type": "integer", "minimum": 1, "maximum": 2_147_483_647}


def _route_error(exc: HTTPException) -> ToolError:
    """A route's refusal as a tool error: its message, then the message of
    each field it names when that adds something."""
    detail = exc.detail
    if not isinstance(detail, dict):
        return ToolError(str(detail))
    parts = [str(detail.get("message") or "")]
    fields = detail.get("fields") if isinstance(detail.get("fields"), dict) else {}
    parts += [str(text) for text in fields.values() if str(text) not in parts]
    return ToolError(" ".join(part for part in parts if part) or "The request was refused.")


async def ipam_next_prefix(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    # Imported here: the route module imports the topology routes, which
    # import half the application.
    from netcontrol.routes.ipam_model import find_next_prefixes

    # JSON Schema takes 26.0 as an integer; the database does not.
    aggregate_id, namespace_id = args.get("aggregate_id"), args.get("namespace_id")
    try:
        return await find_next_prefixes(
            await owner_scope(ctx),
            length=int(args["length"]),
            parent=str(args.get("parent") or ""),
            aggregate_id=None if aggregate_id is None else int(aggregate_id),
            vrf=str(args.get("vrf") or ""),
            namespace_id=None if namespace_id is None else int(namespace_id),
            count=int(args.get("count") or 1),
        )
    except HTTPException as exc:
        raise _route_error(exc) from None


async def ipam_address_lookup(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    from netcontrol.routes.ipam import MAC_TRACKING_FEATURE, find_address_context

    try:
        return await find_address_context(
            await owner_scope(ctx),
            str(args["ip"]).strip(),
            # No vrf: every VRF, as the route without ``?vrf=``.
            None if args.get("vrf") is None else str(args["vrf"]),
            # An admin owner has every feature (``registry.is_visible``).
            mac_details=ctx.owner_is_admin or MAC_TRACKING_FEATURE in ctx.features,
        )
    except HTTPException as exc:
        raise _route_error(exc) from None


SUBNETS_LIMIT_DEFAULT = 25
SUBNETS_LIMIT_MAX = 100


def _subnet_row(row: dict[str, Any]) -> dict[str, Any]:
    """One overview subnet as the tool lists it: ``used`` is the addresses
    in use (hosts, allocations, device interfaces and seen addresses, each
    once), ``free`` the
    usable addresses neither in use nor reserved, ``percent`` the share of
    the usable addresses in use."""
    return {
        "subnet": row.get("subnet") or "",
        "vrf": row.get("vrf_name") or "",
        "holders": list(row.get("used_by") or []),
        "used": int(row.get("in_use_address_count") or 0),
        "free": int(row.get("available_address_count") or 0),
        "usable": int(row.get("total_count") or 0),
        "percent": float(row.get("utilization_pct") or 0.0),
    }


async def ipam_subnets(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    from netcontrol.routes.ipam import read_overview

    try:
        overview, _cloud, _topology = await read_overview(
            await owner_scope(ctx),
            None,
            include_cloud=True,
            include_external=True,
            include_topology=True,
            include_inferred=False,
        )
    except HTTPException as exc:
        raise _route_error(exc) from None
    rows = [_subnet_row(row) for row in overview.get("subnets", [])]

    text = str(args.get("text") or "").strip().casefold()
    if text:
        rows = [r for r in rows if any(text in part.casefold() for part in (r["subnet"], r["vrf"], *r["holders"]))]
    holder = str(args.get("holder") or "").strip().casefold()
    if holder:
        rows = [r for r in rows if any(holder == name.casefold() for name in r["holders"])]
    min_percent = float(args.get("min_percent") or 0)
    if min_percent > 0:
        rows = [r for r in rows if r["percent"] >= min_percent]

    # Fullest first; the overview's own order (by address) breaks a tie.
    rows.sort(key=lambda r: -r["percent"])
    limit = min(SUBNETS_LIMIT_MAX, max(1, int(args.get("limit") or SUBNETS_LIMIT_DEFAULT)))
    return {"total": len(rows), "limit": limit, "subnets": rows[:limit]}


register(
    Tool(
        name="ipam_next_prefix",
        description=(
            "Finds the next free subnets of a prefix length in an address range (parent, in CIDR form) "
            "or in an IPAM aggregate (aggregate_id): the first count free blocks, lowest first, each "
            "aligned to its length, and empty when none is left. Every subnet Plexus IPAM knows takes "
            "space: device interface subnets, Plexus and external IPAM prefixes, vendor topology and "
            "cloud subnets. In a parent only the subnets of the given VRF and namespace count; in an "
            "aggregate every subnet inside it does. The answer names the parent, VRF and namespace used. "
            "It does not reserve or define the block."
        ),
        category="ipam",
        input_schema=schema(
            {
                "parent": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "The range to take blocks from, in CIDR form (198.51.100.0/22). "
                    "Give parent or aggregate_id.",
                },
                "aggregate_id": {**_ID, "description": "The id of an IPAM aggregate to take blocks from."},
                "length": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 128,
                    "description": "Prefix length of each block, longer than the range's: 26 for /26 blocks.",
                },
                "vrf": {
                    "type": "string",
                    "maxLength": 120,
                    "description": "With parent: only subnets in this VRF take space. Default: no VRF.",
                },
                "namespace_id": {
                    **_ID,
                    "description": "With parent: only subnets in this IPAM namespace take space. "
                    "Default: the VRF's namespace, else Global.",
                },
                "count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": NEXT_PREFIX_COUNT_MAX,
                    "description": "How many free blocks to list. Default 1.",
                },
            },
            required=("length",),
        ),
        handler=ipam_next_prefix,
    )
)

register(
    Tool(
        name="ipam_address_lookup",
        description=(
            "Looks up one IPv4 or IPv6 address in Plexus IPAM: matched_subnet, the smallest subnet that "
            "holds it with its utilisation (null when no known subnet does); interfaces, the device "
            "interfaces that carry it; seen, when it was last seen live (an ARP or NDP table, a DHCP "
            "lease, a Meraki client or a cloud resource) and by what name, null when not seen in the "
            "last seen_window_days days; and is_conflict with conflict_groups when two inventory hosts "
            "have the address. With vrf, a subnet of that VRF is preferred and only that VRF's "
            "interfaces, sightings and conflicts count. The MAC address and switch port of a seen "
            "address are filled only when the token's owner has MAC Tracking."
        ),
        category="ipam",
        input_schema=schema(
            {
                "ip": {
                    "type": "string",
                    "maxLength": 64,
                    "description": "The address to look up, without a prefix length: 192.0.2.10 or 2001:db8::10.",
                },
                "vrf": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Look in this VRF. Default: every VRF.",
                },
            },
            required=("ip",),
        ),
        handler=ipam_address_lookup,
    )
)

register(
    Tool(
        name="ipam_subnets",
        description=(
            "Lists the subnets Plexus IPAM knows, fullest first: subnet, vrf (empty for the global "
            "table), holders (who holds it: On-prem, a cloud or vendor such as AWS or Meraki, Plexus, "
            "an external IPAM system), used (addresses in use), free (usable addresses neither in use "
            "nor reserved), usable and percent (the share of the usable addresses in use). text keeps "
            "the subnets whose subnet, VRF or a holder contains it; holder those a holder of exactly "
            "that name holds; min_percent those at least that full. total counts every matching "
            "subnet, subnets holds the first limit of them."
        ),
        category="ipam",
        input_schema=schema(
            {
                "text": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Part of a subnet (198.51.100.), a VRF name or a holder name. Case is ignored.",
                },
                "holder": {
                    "type": "string",
                    "maxLength": 120,
                    "description": "A holder by its whole name, as holders gives it: On-prem, Plexus, Meraki. "
                    "Case is ignored.",
                },
                "min_percent": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 100,
                    "description": "Only subnets at least this percent full: 80 for 80% and above.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": SUBNETS_LIMIT_MAX,
                    "description": f"How many subnets to list. Default {SUBNETS_LIMIT_DEFAULT}.",
                },
            },
        ),
        handler=ipam_subnets,
    )
)
