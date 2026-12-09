"""IPAM tools: the next free subnet of a range or an aggregate.

``ipam_next_prefix`` gives the answer of ``GET /api/ipam/next-prefix``
through the same function (``netcontrol.routes.ipam_model.find_next_prefixes``),
with the owner's object scope in place of the route's request: an
aggregate the owner may not read is "not found", as on the route. The
route's errors come back as tool errors with the route's message.

Defining the block stays with ``POST /api/ipam/next-prefix`` (admin):
MCP tools are read-only.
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
