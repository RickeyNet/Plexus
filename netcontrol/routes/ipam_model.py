"""IPAM namespaces, route targets, VLAN groups, RIRs, aggregates, the next
free subnet and reach rules.

Two routers, registered in ``app.py`` next to the VRF and VLAN routers (and
like them before the IPAM router, whose greedy
``/api/ipam/subnets/{subnet:path}`` must never shadow these paths):

- ``router`` (signed-in user with the ``ipam`` feature): read.
- ``admin_router`` (admin): create, change and delete, like every IPAM
  write.

Object scope (``netcontrol.object_scope``, models ``namespace``, ``rir``,
``route_target``, ``aggregate``, ``vlan_group``): namespaces and RIRs are
reference data every IPAM reader sees; a route target or an aggregate is
read by a scoped caller when it is of one of their tenants or of no tenant;
a VLAN group when its site (or a site of its region) is theirs or it has no
scope. A detail lists only the VRFs, prefixes and VLANs the caller may
read. Counts, an aggregate's usage and the next free subnet are totals over
every subnet IPAM knows (``known_subnets``), like the address space they
describe. Writes are admin only. The MCP tool ``ipam_next_prefix``
(``netcontrol.mcp.tools.ipam``) reads the next free subnet through
``find_next_prefixes``, as the route does.

Reach rules (``/api/ipam/reach-rules``) say whether a range is routed
across the network or stays local at a site, for the sources that do not
report it (``netcontrol.ipam_reach``; storage ``routes.db.ipam_reach``).
A rule names a topology site (an owner key of the Topology collections), a
cloud network (a VPC or VNet) or every site; topology sites and cloud
networks belong to no inventory group or tenant, so, as in the IPAM
overview, a scoped caller reads only the rules for every site and no sites.
Errors: 404 unknown record, 409 a taken name or a record in use, 422 a value
a rule refuses (``{"message", "fields"}`` for a field), 400 an unknown
tenant or site id (the device model's contract). Every write is audited
(category ``ipam_model``) and recorded in the change log by the storage
layer. Rules: ``netcontrol.ipam_model``; storage:
``routes.db.ipam_model``; docs: ``docs/ipam.md``, ``docs/vrfs-and-vlans.md``.
"""

from __future__ import annotations

import asyncio
import ipaddress
from dataclasses import dataclass
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from netcontrol.custom_fields import CustomFieldError
from netcontrol.integrations.pathtrace.model import contains
from netcontrol.ipam_model import (
    DESCRIPTION_MAX,
    GLOBAL_NAMESPACE_ID,
    NEXT_PREFIX_COUNT_MAX,
    clean_aggregate_prefix,
    clean_date,
    clean_description,
    clean_record_name,
    clean_route_target,
    clean_vid_range,
)
from netcontrol.ipam_reach import RULE_REACHES, topology_owner_key
from netcontrol.network_objects import clean_vrf_name
from netcontrol.object_scope import ObjectScope, filter_rows, request_scope, require_row, scoped
from netcontrol.prefix_index import Network, free_prefixes
from netcontrol.routes.device_model import check_device_values
from netcontrol.routes.meraki_topology import ipam_subnets as topology_subnets
from netcontrol.routes.shared import _audit, _corr_id, _session_user

router = APIRouter()
admin_router = APIRouter()

PREFIX = "/api/ipam"
_RAW_MAX = 200
# Most route targets one side of a VRF takes.
VRF_RT_MAX = 500
# Longest site key and site name, and note, of a reach rule.
REACH_SITE_MAX = 200
# Longest site key: an Azure VNet's holds its subscription, resource group and
# name, which pass 200 characters.
REACH_SITE_KEY_MAX = 512
REACH_NOTE_MAX = 500


# ── Request bodies ───────────────────────────────────────────────────────────


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NamespaceBody(_Strict):
    name: str = Field(max_length=_RAW_MAX)
    description: str = Field(default="", max_length=DESCRIPTION_MAX)


class NamespaceUpdate(_Strict):
    name: str | None = Field(default=None, max_length=_RAW_MAX)
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)


class RouteTargetBody(_Strict):
    name: str = Field(max_length=_RAW_MAX)
    tenant_id: int | None = None
    description: str = Field(default="", max_length=DESCRIPTION_MAX)


class RouteTargetUpdate(_Strict):
    name: str | None = Field(default=None, max_length=_RAW_MAX)
    tenant_id: int | None = None
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)


class VrfRouteTargets(_Strict):
    import_ids: list[int] = Field(default_factory=list, max_length=VRF_RT_MAX)
    export_ids: list[int] = Field(default_factory=list, max_length=VRF_RT_MAX)


class VlanGroupBody(_Strict):
    name: str = Field(max_length=_RAW_MAX)
    site_id: int | None = None
    region_id: int | None = None
    min_vid: int = 1
    max_vid: int = 4094
    description: str = Field(default="", max_length=DESCRIPTION_MAX)


class VlanGroupUpdate(_Strict):
    name: str | None = Field(default=None, max_length=_RAW_MAX)
    site_id: int | None = None
    region_id: int | None = None
    min_vid: int | None = None
    max_vid: int | None = None
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)


class RirBody(_Strict):
    name: str = Field(max_length=_RAW_MAX)
    is_private: bool = False
    description: str = Field(default="", max_length=DESCRIPTION_MAX)


class RirUpdate(_Strict):
    name: str | None = Field(default=None, max_length=_RAW_MAX)
    is_private: bool | None = None
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)


class AggregateBody(_Strict):
    prefix: str = Field(max_length=_RAW_MAX)
    rir_id: int
    date_added: str = Field(default="", max_length=20)
    tenant_id: int | None = None
    description: str = Field(default="", max_length=DESCRIPTION_MAX)


class AggregateUpdate(_Strict):
    prefix: str | None = Field(default=None, max_length=_RAW_MAX)
    rir_id: int | None = None
    date_added: str | None = Field(default=None, max_length=20)
    tenant_id: int | None = None
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)


class PrefixNamespace(_Strict):
    namespace_id: int


class NextPrefixBody(_Strict):
    """Define the next free block of ``parent`` or of the aggregate; the
    other fields are those of **+ Define Subnet** (its limits)."""

    parent: str | None = Field(default=None, max_length=_RAW_MAX)
    aggregate_id: int | None = None
    length: int
    vrf: str = Field(default="", max_length=120)
    namespace_id: int | None = None
    description: str = Field(default="", max_length=255)
    tenant_id: int | None = None


class ReachRuleBody(_Strict):
    """A reach rule, whole (create and update): ``site_key`` ``""`` is
    every site, ``site_label`` the site's name to show (looked up when left
    out), ``reach`` one of ``RULE_REACHES``."""

    subnet: str = Field(max_length=_RAW_MAX)
    site_key: str = Field(default="", max_length=REACH_SITE_KEY_MAX)
    site_label: str = Field(default="", max_length=REACH_SITE_MAX)
    reach: str = Field(max_length=20)
    note: str = Field(default="", max_length=REACH_NOTE_MAX)


# ── Helpers ──────────────────────────────────────────────────────────────────


def _invalid(message: str, field: str | None = None) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message, "fields": {field: message} if field else {}})


def _clean(field: str, fn, *args):
    """Run a validator; 422 naming ``field`` with its message."""
    try:
        return fn(*args)
    except CustomFieldError as exc:
        raise _invalid(str(exc), field) from exc


def _found(record: dict | None, what: str) -> dict:
    if record is None:
        raise HTTPException(status_code=404, detail=f"{what} not found")
    return record


async def _audit_write(request: Request, action: str, detail: str) -> None:
    await _audit("ipam_model", action, user=_session_user(request), detail=detail, correlation_id=_corr_id(request))


async def _write(call):
    """Run a storage write: 409 for a taken name, 422 for a broken rule."""
    try:
        return await call
    except db.DcimRuleError as exc:
        raise _invalid(str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def _delete(kind: str, label: str, record_id: int, request: Request, describe: str) -> dict:
    usage = await db.count_dcim_usage(kind, record_id)
    if usage:
        what = ", ".join(f"{n} {name}" for name, n in usage.items())
        raise HTTPException(
            status_code=409,
            detail={"message": f"{label} is in use ({what}); it cannot be deleted.", "usage": usage},
        )
    await db.delete_dcim_record(kind, record_id)
    await _audit_write(request, f"{kind}_delete", f"id={record_id} {describe}")
    return {"ok": True}


def _sent(body: BaseModel) -> dict[str, Any]:
    return {k: getattr(body, k) for k in body.model_fields_set}


async def check_namespace(namespace_id: int) -> None:
    """400 naming ``namespace_id`` when it names no namespace."""
    if await db.get_dcim_record("namespace", namespace_id) is None:
        message = f"No record with id {namespace_id}."
        raise HTTPException(
            status_code=400, detail={"message": "Unknown id: namespace_id.", "fields": {"namespace_id": message}}
        )


async def prefix_namespace(namespace_id: int | None, vrf: str) -> tuple[int, int | None]:
    """The namespace a prefix in ``vrf`` is in, and the namespace of the
    VRF's record (``None``: no record), writing nothing: the given one (400
    when it names no namespace), else the VRF record's, else Global. A VRF
    record lives in one namespace: 422 when the given one is another."""
    vrf_namespace = await db.vrf_namespace_id(vrf.strip()) if vrf.strip() else None
    if namespace_id is None:
        return (vrf_namespace if vrf_namespace is not None else GLOBAL_NAMESPACE_ID), vrf_namespace
    await check_namespace(namespace_id)
    if vrf_namespace is not None and vrf_namespace != int(namespace_id):
        raise _invalid(f"VRF {vrf.strip()} is in another namespace.", "namespace_id")
    return int(namespace_id), vrf_namespace


async def resolve_prefix_namespace(namespace_id: int | None, vrf: str) -> int:
    """The namespace a new prefix in ``vrf`` goes to (``prefix_namespace``).
    A VRF named for the first time with a namespace other than Global gets
    its record there, not in Global."""
    resolved, vrf_namespace = await prefix_namespace(namespace_id, vrf)
    if namespace_id is not None and vrf.strip() and vrf_namespace is None and resolved != GLOBAL_NAMESPACE_ID:
        # The VRF record the prefix write would create goes to the
        # prefix's namespace, not Global.
        try:
            await db.create_vrf(name=clean_vrf_name(vrf), namespace_id=resolved)
        except CustomFieldError, ValueError:
            pass
    return resolved


async def _check_region(region_id: int | None) -> None:
    if region_id is not None and await db.get_region(region_id) is None:
        message = f"No record with id {region_id}."
        raise HTTPException(
            status_code=400, detail={"message": "Unknown id: region_id.", "fields": {"region_id": message}}
        )


# ── Namespaces ───────────────────────────────────────────────────────────────


@router.get(f"{PREFIX}/namespaces")
@scoped("list")
async def list_namespaces(request: Request, q: str = Query("", max_length=200)) -> dict:
    return {
        "namespaces": await filter_rows("namespace", await db.list_dcim_records("namespace", {}, q.strip()), request)
    }


@router.get(f"{PREFIX}/namespaces/{{namespace_id}}")
@scoped("object")
async def get_namespace(namespace_id: int, request: Request) -> dict:
    """The namespace with the VRFs and prefixes the caller may read."""
    detail = await require_row(request, "namespace", await db.get_namespace_detail(namespace_id))
    detail["vrfs"] = await filter_rows("vrf", detail["vrfs"], request)
    detail["prefixes"] = await filter_rows("ipam_prefix", detail["prefixes"], request)
    return detail


@admin_router.post(f"{PREFIX}/namespaces", status_code=201)
async def create_namespace(body: NamespaceBody, request: Request) -> dict:
    values = {
        "name": _clean("name", clean_record_name, body.name, "Namespace name"),
        "description": _clean("description", clean_description, body.description),
    }
    record = await _write(db.create_dcim_record("namespace", values, _session_user(request)))
    await _audit_write(request, "namespace_create", f"id={record['id']} name={record['name']}")
    return record


@admin_router.put(f"{PREFIX}/namespaces/{{namespace_id}}")
async def update_namespace(namespace_id: int, body: NamespaceUpdate, request: Request) -> dict:
    _found(await db.get_dcim_record("namespace", namespace_id), "Namespace")
    values: dict[str, Any] = {}
    if body.name is not None:
        values["name"] = _clean("name", clean_record_name, body.name, "Namespace name")
    if body.description is not None:
        values["description"] = _clean("description", clean_description, body.description)
    record = _found(
        await _write(db.update_dcim_record("namespace", namespace_id, values, _session_user(request))), "Namespace"
    )
    await _audit_write(request, "namespace_update", f"id={namespace_id} name={record['name']}")
    return record


@admin_router.delete(f"{PREFIX}/namespaces/{{namespace_id}}")
async def delete_namespace(namespace_id: int, request: Request) -> dict:
    record = _found(await db.get_dcim_record("namespace", namespace_id), "Namespace")
    if int(namespace_id) == GLOBAL_NAMESPACE_ID:
        raise HTTPException(status_code=409, detail="The Global namespace cannot be deleted.")
    return await _delete("namespace", f"Namespace {record['name']}", namespace_id, request, f"name={record['name']}")


@admin_router.put(f"{PREFIX}/prefixes/{{prefix_id}}/namespace")
async def set_prefix_namespace(prefix_id: int, body: PrefixNamespace, request: Request) -> dict:
    """Move a prefix to another namespace (409 when that namespace has the
    prefix in its VRF already; 422 when the prefix's VRF record lives in
    another namespace: move the VRF instead)."""
    await check_namespace(body.namespace_id)
    current = _found(await db.get_ipam_prefix(prefix_id), "IPAM prefix")
    vrf = str(current.get("vrf") or "").strip()
    vrf_namespace = await db.vrf_namespace_id(vrf) if vrf else None
    if vrf_namespace is not None and vrf_namespace != body.namespace_id:
        raise _invalid(f"VRF {vrf} is in another namespace; move the VRF instead.", "namespace_id")
    try:
        prefix = await db.set_prefix_namespace(prefix_id, body.namespace_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    prefix = _found(prefix, "IPAM prefix")
    await _audit_write(request, "prefix_namespace", f"prefix_id={prefix_id} namespace_id={body.namespace_id}")
    return {"ok": True, "prefix": prefix}


# ── Route targets ────────────────────────────────────────────────────────────


@router.get(f"{PREFIX}/route-targets")
@scoped("list")
async def list_route_targets(
    request: Request,
    tenant_id: int | None = Query(default=None),
    vrf_id: int | None = Query(default=None),
    q: str = Query("", max_length=200),
) -> dict:
    """``tenant_id``, ``vrf_id`` (imported or exported by the VRF) and ``q``
    (name or description) narrow the list."""
    rows = await db.list_dcim_records("route_target", {"tenant_id": tenant_id, "vrf_id": vrf_id}, q.strip())
    return {"route_targets": await filter_rows("route_target", rows, request)}


@router.get(f"{PREFIX}/route-targets/{{rt_id}}")
@scoped("object")
async def get_route_target(rt_id: int, request: Request) -> dict:
    """The route target with the VRFs (the caller may read) that import or export it."""
    record = await require_row(request, "route_target", await db.get_dcim_record("route_target", rt_id))
    return {**record, "vrfs": await filter_rows("vrf", await db.list_route_target_vrfs(rt_id), request)}


@admin_router.post(f"{PREFIX}/route-targets", status_code=201)
async def create_route_target(body: RouteTargetBody, request: Request) -> dict:
    values = {
        "name": _clean("name", clean_route_target, body.name),
        "tenant_id": body.tenant_id,
        "description": _clean("description", clean_description, body.description),
    }
    await check_device_values({"tenant_id": body.tenant_id})
    record = await _write(db.create_dcim_record("route_target", values, _session_user(request)))
    await _audit_write(request, "route_target_create", f"id={record['id']} name={record['name']}")
    return record


@admin_router.put(f"{PREFIX}/route-targets/{{rt_id}}")
async def update_route_target(rt_id: int, body: RouteTargetUpdate, request: Request) -> dict:
    _found(await db.get_dcim_record("route_target", rt_id), "Route target")
    values = _sent(body)
    if values.get("name") is not None:
        values["name"] = _clean("name", clean_route_target, values["name"])
    elif "name" in values:
        raise _invalid("A value is required.", "name")
    if values.get("description") is not None:
        values["description"] = _clean("description", clean_description, values["description"])
    elif "description" in values:
        values["description"] = ""
    await check_device_values({"tenant_id": values.get("tenant_id")})
    record = _found(
        await _write(db.update_dcim_record("route_target", rt_id, values, _session_user(request))), "Route target"
    )
    await _audit_write(request, "route_target_update", f"id={rt_id} name={record['name']}")
    return record


@admin_router.delete(f"{PREFIX}/route-targets/{{rt_id}}")
async def delete_route_target(rt_id: int, request: Request) -> dict:
    record = _found(await db.get_dcim_record("route_target", rt_id), "Route target")
    return await _delete("route_target", f"Route target {record['name']}", rt_id, request, f"name={record['name']}")


@router.get(f"{PREFIX}/vrfs/{{vrf_id}}/route-targets")
@scoped("object")
async def get_vrf_route_targets(vrf_id: int, request: Request) -> dict:
    await require_row(request, "vrf", await db.get_vrf(vrf_id), not_found="VRF not found")
    return {"vrf_id": vrf_id, **await readable_vrf_route_targets(vrf_id, request)}


async def readable_vrf_route_targets(vrf_id: int, request: Request) -> dict[str, list[dict]]:
    """The VRF's ``import`` and ``export`` route targets the caller may read
    (shared with the VRF detail of ``netcontrol.routes.network_objects``)."""
    found = await db.get_vrf_route_targets(vrf_id)
    return {side: await filter_rows("route_target", rows, request) for side, rows in found.items()}


@admin_router.put(f"{PREFIX}/vrfs/{{vrf_id}}/route-targets")
async def set_vrf_route_targets(vrf_id: int, body: VrfRouteTargets, request: Request) -> dict:
    """Replace the route targets the VRF imports and exports."""
    vrf = _found(await db.get_vrf(vrf_id), "VRF")
    missing = await db.set_vrf_route_targets(vrf_id, body.import_ids, body.export_ids)
    if missing:
        message = "No route target with id " + ", ".join(str(m) for m in missing) + "."
        raise HTTPException(status_code=400, detail={"message": message, "fields": {"route_target_ids": message}})
    await _audit_write(
        request,
        "vrf_route_targets",
        f"id={vrf_id} name={vrf['name']} import={sorted(set(body.import_ids))} export={sorted(set(body.export_ids))}",
    )
    return {"vrf_id": vrf_id, **await db.get_vrf_route_targets(vrf_id)}


# ── VLAN groups ──────────────────────────────────────────────────────────────


@router.get(f"{PREFIX}/vlan-groups")
@scoped("list")
async def list_vlan_groups(
    request: Request,
    site_id: int | None = Query(default=None),
    region_id: int | None = Query(default=None),
    q: str = Query("", max_length=200),
) -> dict:
    rows = await db.list_dcim_records("vlan_group", {"site_id": site_id, "region_id": region_id}, q.strip())
    return {"vlan_groups": await _readable_groups(rows, request)}


async def _readable_groups(rows: list[dict], request: Request) -> list[dict]:
    """The VLAN groups the caller may read (``scope_site_ids`` added to
    check, not answered)."""
    if (await request_scope(request)).unrestricted:
        return rows
    keyed = await filter_rows("vlan_group", await db.with_vlan_group_scope(rows), request)
    return [{k: v for k, v in g.items() if k != "scope_site_ids"} for g in keyed]


async def _require_group(vlan_group_id: int, request: Request) -> dict:
    found = await _readable_groups(
        [_found(await db.get_dcim_record("vlan_group", vlan_group_id), "VLAN group")], request
    )
    return _found(found[0] if found else None, "VLAN group")


@router.get(f"{PREFIX}/vlan-groups/{{vlan_group_id}}")
@scoped("object")
async def get_vlan_group(vlan_group_id: int, request: Request) -> dict:
    """The group with the VLANs the caller may read (``available`` and
    ``next_vid`` count every VLAN of the group: an id another tenant holds
    is still taken)."""
    await _require_group(vlan_group_id, request)
    detail = _found(await db.get_vlan_group_detail(vlan_group_id), "VLAN group")
    detail["vlans"] = await filter_rows("vlan", detail["vlans"], request)
    return detail


@router.get(f"{PREFIX}/vlan-groups/{{vlan_group_id}}/next-vid")
@scoped("object")
async def next_vlan_group_vid(vlan_group_id: int, request: Request) -> dict:
    """The lowest free VLAN id of the group (``vid`` null: the group is full)."""
    await _require_group(vlan_group_id, request)
    try:
        vid = await db.next_vlan_group_vid(vlan_group_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="VLAN group not found") from exc
    return {"vlan_group_id": vlan_group_id, "vid": vid}


async def _group_values(values: dict, current: dict | None = None) -> dict:
    if values.get("name") is not None:
        values["name"] = _clean("name", clean_record_name, values["name"], "VLAN group name")
    elif "name" in values:
        raise _invalid("A value is required.", "name")
    if "description" in values:
        values["description"] = _clean("description", clean_description, values["description"] or "")
    if "min_vid" in values or "max_vid" in values:
        merged = {**(current or {}), **values}
        if merged.get("min_vid") is None or merged.get("max_vid") is None:
            raise _invalid("A value is required.", "min_vid" if merged.get("min_vid") is None else "max_vid")
        values["min_vid"], values["max_vid"] = _clean("min_vid", clean_vid_range, merged["min_vid"], merged["max_vid"])
    merged = {**(current or {}), **values}
    if merged.get("site_id") is not None and merged.get("region_id") is not None:
        raise _invalid("Scope a VLAN group to a site or a region, not both.", "site_id")
    if values.get("site_id") is not None:
        await check_device_values({"site_id": values["site_id"]})
    await _check_region(values.get("region_id"))
    return values


@admin_router.post(f"{PREFIX}/vlan-groups", status_code=201)
async def create_vlan_group(body: VlanGroupBody, request: Request) -> dict:
    values = await _group_values(body.model_dump())
    record = await _write(db.create_dcim_record("vlan_group", values, _session_user(request)))
    await _audit_write(
        request,
        "vlan_group_create",
        f"id={record['id']} name={record['name']} vids={values['min_vid']}-{values['max_vid']}",
    )
    return record


@admin_router.put(f"{PREFIX}/vlan-groups/{{vlan_group_id}}")
async def update_vlan_group(vlan_group_id: int, body: VlanGroupUpdate, request: Request) -> dict:
    current = _found(await db.get_dcim_record("vlan_group", vlan_group_id), "VLAN group")
    values = await _group_values(_sent(body), current)
    record = _found(
        await _write(db.update_dcim_record("vlan_group", vlan_group_id, values, _session_user(request))), "VLAN group"
    )
    await _audit_write(request, "vlan_group_update", f"id={vlan_group_id} name={record['name']}")
    return record


@admin_router.delete(f"{PREFIX}/vlan-groups/{{vlan_group_id}}")
async def delete_vlan_group(vlan_group_id: int, request: Request) -> dict:
    """The group's VLANs stay, in no group."""
    record = _found(await db.get_dcim_record("vlan_group", vlan_group_id), "VLAN group")
    return await _delete("vlan_group", f"VLAN group {record['name']}", vlan_group_id, request, f"name={record['name']}")


async def check_vlan_group(group_id: int | None, vid: int, site_id: int | None) -> None:
    """For a VLAN write: 400 when ``group_id`` names no group, 422 when the
    VLAN id is outside the group's range or its site outside the group's
    scope, 409 when the group has the VLAN id already is left to the
    storage (unique per group)."""
    if group_id is None:
        return
    group = await db.get_dcim_record("vlan_group", group_id)
    if group is None:
        message = f"No record with id {group_id}."
        raise HTTPException(
            status_code=400, detail={"message": "Unknown id: vlan_group_id.", "fields": {"vlan_group_id": message}}
        )
    conn = await db.get_db(read_only=True)
    try:
        problem = await db.vlan_group_problem(conn, group, [{"vid": vid, "site_id": site_id}])
    finally:
        await conn.close()
    if problem:
        raise _invalid(problem, "vlan_group_id")


# ── RIRs ─────────────────────────────────────────────────────────────────────


@router.get(f"{PREFIX}/rirs")
@scoped("list")
async def list_rirs(
    request: Request, is_private: bool | None = Query(default=None), q: str = Query("", max_length=200)
) -> dict:
    private = None if is_private is None else int(is_private)
    return {
        "rirs": await filter_rows("rir", await db.list_dcim_records("rir", {"is_private": private}, q.strip()), request)
    }


@router.get(f"{PREFIX}/rirs/{{rir_id}}")
@scoped("object")
async def get_rir(rir_id: int, request: Request) -> dict:
    return await require_row(request, "rir", await db.get_dcim_record("rir", rir_id))


@admin_router.post(f"{PREFIX}/rirs", status_code=201)
async def create_rir(body: RirBody, request: Request) -> dict:
    values = {
        "name": _clean("name", clean_record_name, body.name, "RIR name"),
        "is_private": body.is_private,
        "description": _clean("description", clean_description, body.description),
    }
    record = await _write(db.create_dcim_record("rir", values, _session_user(request)))
    await _audit_write(request, "rir_create", f"id={record['id']} name={record['name']}")
    return record


@admin_router.put(f"{PREFIX}/rirs/{{rir_id}}")
async def update_rir(rir_id: int, body: RirUpdate, request: Request) -> dict:
    _found(await db.get_dcim_record("rir", rir_id), "RIR")
    values: dict[str, Any] = {}
    if body.name is not None:
        values["name"] = _clean("name", clean_record_name, body.name, "RIR name")
    if body.is_private is not None:
        values["is_private"] = body.is_private
    if body.description is not None:
        values["description"] = _clean("description", clean_description, body.description)
    record = _found(await _write(db.update_dcim_record("rir", rir_id, values, _session_user(request))), "RIR")
    await _audit_write(request, "rir_update", f"id={rir_id} name={record['name']}")
    return record


@admin_router.delete(f"{PREFIX}/rirs/{{rir_id}}")
async def delete_rir(rir_id: int, request: Request) -> dict:
    record = _found(await db.get_dcim_record("rir", rir_id), "RIR")
    return await _delete("rir", f"RIR {record['name']}", rir_id, request, f"name={record['name']}")


# ── Aggregates ───────────────────────────────────────────────────────────────


@router.get(f"{PREFIX}/aggregates")
@scoped("list")
async def list_aggregates(
    request: Request,
    rir_id: int | None = Query(default=None),
    tenant_id: int | None = Query(default=None),
    q: str = Query("", max_length=200),
) -> dict:
    """Each aggregate with how much of it the subnets IPAM knows cover."""
    rows = await aggregates_with_usage({"rir_id": rir_id, "tenant_id": tenant_id}, q.strip())
    return {"aggregates": await filter_rows("aggregate", rows, request)}


async def aggregates_with_usage(filters: dict | None = None, q: str = "") -> list[dict]:
    """The aggregates (narrowed by ``filters`` and ``q``) with their usage
    over every subnet IPAM knows, topology subnets included: the REST list
    and the GraphQL ``aggregate`` type read this."""
    return await db.list_aggregates_with_usage(filters, q, topology_subnets=await topology_subnets())


@router.get(f"{PREFIX}/aggregates/containing")
@scoped("object")
async def aggregate_containing(request: Request, subnet: str = Query(..., max_length=_RAW_MAX)) -> dict:
    """The aggregate that holds ``subnet`` (null: none, or one the caller may not read)."""
    holder = await db.aggregate_for_subnet(subnet.strip(), topology_subnets=await topology_subnets())
    found = await filter_rows("aggregate", [holder] if holder else [], request)
    return {"subnet": subnet, "aggregate": found[0] if found else None}


@router.get(f"{PREFIX}/aggregates/{{aggregate_id}}")
@scoped("object")
async def get_aggregate(aggregate_id: int, request: Request) -> dict:
    """The aggregate with its usage and the prefixes inside it the caller may read."""
    detail = await require_row(
        request, "aggregate", await db.get_aggregate_detail(aggregate_id, topology_subnets=await topology_subnets())
    )
    detail["prefixes"] = await filter_rows("ipam_prefix", detail["prefixes"], request)
    return detail


async def _aggregate_values(values: dict) -> dict:
    if "prefix" in values:
        if values["prefix"] is None:
            raise _invalid("A value is required.", "prefix")
        values["prefix"] = _clean("prefix", clean_aggregate_prefix, values["prefix"])
    if "date_added" in values:
        values["date_added"] = _clean("date_added", clean_date, values["date_added"] or "", "Date added")
    if "description" in values:
        values["description"] = _clean("description", clean_description, values["description"] or "")
    if "rir_id" in values:
        if values["rir_id"] is None:
            raise _invalid("A value is required.", "rir_id")
        if await db.get_dcim_record("rir", values["rir_id"]) is None:
            message = f"No record with id {values['rir_id']}."
            raise HTTPException(
                status_code=400, detail={"message": "Unknown id: rir_id.", "fields": {"rir_id": message}}
            )
    await check_device_values({"tenant_id": values.get("tenant_id")})
    return values


@admin_router.post(f"{PREFIX}/aggregates", status_code=201)
async def create_aggregate(body: AggregateBody, request: Request) -> dict:
    values = await _aggregate_values(body.model_dump())
    record = await _write(db.create_dcim_record("aggregate", values, _session_user(request)))
    await _audit_write(request, "aggregate_create", f"id={record['id']} prefix={record['prefix']}")
    return record


@admin_router.put(f"{PREFIX}/aggregates/{{aggregate_id}}")
async def update_aggregate(aggregate_id: int, body: AggregateUpdate, request: Request) -> dict:
    _found(await db.get_dcim_record("aggregate", aggregate_id), "Aggregate")
    values = await _aggregate_values(_sent(body))
    record = _found(
        await _write(db.update_dcim_record("aggregate", aggregate_id, values, _session_user(request))), "Aggregate"
    )
    await _audit_write(request, "aggregate_update", f"id={aggregate_id} prefix={record['prefix']}")
    return record


@admin_router.delete(f"{PREFIX}/aggregates/{{aggregate_id}}")
async def delete_aggregate(aggregate_id: int, request: Request) -> dict:
    record = _found(await db.get_dcim_record("aggregate", aggregate_id), "Aggregate")
    return await _delete(
        "aggregate", f"Aggregate {record['prefix']}", aggregate_id, request, f"prefix={record['prefix']}"
    )


# ── The next free subnet ─────────────────────────────────────────────────────

# Held from finding the next free block until it is defined, so two calls at
# once never define the same block (Plexus serves from one process).
_next_prefix_lock = asyncio.Lock()


@dataclass(frozen=True)
class _NextPrefixTarget:
    """Where to look for free blocks: the parent network (a CIDR, or the
    aggregate's prefix when ``aggregate_id`` is set), the block length, and
    the VRF and namespace a defined block goes to."""

    parent: Network
    aggregate_id: int | None
    length: int
    vrf: str
    namespace_id: int

    def answer(self) -> dict[str, Any]:
        return {
            "parent": str(self.parent),
            "aggregate_id": self.aggregate_id,
            "length": self.length,
            "vrf": self.vrf,
            "namespace_id": self.namespace_id,
        }


def _bad_request(message: str, field: str) -> HTTPException:
    return HTTPException(status_code=400, detail={"message": message, "fields": {field: message}})


async def _next_prefix_target(
    parent: str,
    aggregate_id: int | None,
    length: int,
    vrf: str,
    namespace_id: int | None,
    caller: ObjectScope | Request | None,
) -> _NextPrefixTarget:
    """The checked lookup: 400 for neither or both of ``parent`` and
    ``aggregate_id``, a parent that is no CIDR or a ``length`` that is not
    longer than the parent's (or is of the other address family), 404 for an
    unknown aggregate (or, with ``caller``, one the caller may not read),
    and ``prefix_namespace``'s errors for the namespace. ``caller`` is the
    request or, for a caller without one (an MCP tool), its ``ObjectScope``:
    ``require_row`` takes either."""
    text = parent.strip()
    if bool(text) == (aggregate_id is not None):
        message = "Give a parent prefix or an aggregate_id" + (", not both." if text else ".")
        raise _bad_request(message, "parent")
    if aggregate_id is not None:
        record = await db.get_dcim_record("aggregate", aggregate_id)
        if caller is not None:
            record = await require_row(caller, "aggregate", record)
        network = ipaddress.ip_network(_found(record, "Aggregate")["prefix"])
    else:
        try:
            network = ipaddress.ip_network(clean_aggregate_prefix(text))
        except CustomFieldError as exc:
            raise _bad_request(str(exc), "parent") from exc
    if not network.prefixlen < length <= network.max_prefixlen:
        if network.prefixlen == network.max_prefixlen:
            message = f"{network} is one address; it holds no smaller block."
        else:
            message = (
                f"The length must be from {network.prefixlen + 1} to {network.max_prefixlen} "
                f"for the IPv{network.version} prefix {network}."
            )
        raise _bad_request(message, "length")
    name = vrf.strip()
    namespace, _ = await prefix_namespace(namespace_id, name)
    return _NextPrefixTarget(network, aggregate_id, length, name, namespace)


async def known_subnets() -> list[dict]:
    """Every subnet IPAM knows (``db.list_ipam_known_subnets``), topology
    subnets included: what aggregate usage and the next free subnet count."""
    return await db.list_ipam_known_subnets(await topology_subnets())


async def _free_blocks(target: _NextPrefixTarget, count: int) -> list[Network]:
    """The first ``count`` free blocks of the target. In an aggregate every
    subnet inside it is taken, of any VRF and namespace, as its usage counts
    them. In a parent prefix the subnets of the target's VRF and namespace
    inside it are; the parent itself (a subnet IPAM knows, or not) and a
    larger subnet that holds it are the space the blocks are carved from.
    Reserved ranges lie inside subnets and do not matter here."""
    outer = target.parent
    occupied: list[Network] = []
    for row in await known_subnets():
        inner = ipaddress.ip_network(row["subnet"])
        if not contains(outer, inner):
            continue
        if target.aggregate_id is None and (
            inner.prefixlen == outer.prefixlen or row["vrf"] != target.vrf or row["namespace_id"] != target.namespace_id
        ):
            continue
        occupied.append(inner)
    return free_prefixes(outer, occupied, target.length, count)


async def find_next_prefixes(
    caller: ObjectScope | Request,
    *,
    length: int,
    parent: str = "",
    aggregate_id: int | None = None,
    vrf: str = "",
    namespace_id: int | None = None,
    count: int = 1,
) -> dict:
    """The answer of ``GET /api/ipam/next-prefix`` (``next_prefix``) for
    ``caller``: the request, or the ``ObjectScope`` of a caller without one
    (the MCP tool ``ipam_next_prefix``). Raises the route's
    ``HTTPException``s (``_next_prefix_target``)."""
    target = await _next_prefix_target(parent, aggregate_id, length, vrf, namespace_id, caller)
    found = await _free_blocks(target, count)
    return {**target.answer(), "prefixes": [str(block) for block in found]}


@router.get(f"{PREFIX}/next-prefix")
@scoped("object")
async def next_prefix(
    request: Request,
    length: int = Query(...),
    parent: str = Query("", max_length=_RAW_MAX),
    aggregate_id: int | None = Query(default=None),
    vrf: str = Query("", max_length=120),
    namespace_id: int | None = Query(default=None),
    count: int = Query(1, ge=1, le=NEXT_PREFIX_COUNT_MAX),
) -> dict:
    """The first ``count`` free blocks of prefix length ``length`` (lowest
    first, each aligned to its length) in ``parent`` (a CIDR) or in the
    aggregate ``aggregate_id``. ``vrf`` and ``namespace_id`` (default: the
    VRF's namespace, else Global) pick whose subnets take space in a parent
    (``_free_blocks``). ``prefixes`` is empty when the parent is full. Every
    subnet counts, also those of tenants the caller may not read."""
    return await find_next_prefixes(
        request,
        length=length,
        parent=parent,
        aggregate_id=aggregate_id,
        vrf=vrf,
        namespace_id=namespace_id,
        count=count,
    )


@admin_router.post(f"{PREFIX}/next-prefix", status_code=201)
async def define_next_prefix(body: NextPrefixBody, request: Request) -> dict:
    """Define the first free block (``next_prefix``) as a Plexus subnet,
    through the **+ Define Subnet** path (``define_local_prefix``: its
    validation rules, tenant and namespace checks). 409 when no block is
    free."""
    from netcontrol.routes.ipam import IpamPrefixCreate, define_local_prefix  # deferred: that module imports this one

    target = await _next_prefix_target(
        body.parent or "", body.aggregate_id, body.length, body.vrf, body.namespace_id, None
    )
    async with _next_prefix_lock:
        found = await _free_blocks(target, 1)
        if not found:
            raise HTTPException(status_code=409, detail=f"No free /{target.length} is left in {target.parent}.")
        prefix = await define_local_prefix(
            IpamPrefixCreate(
                subnet=str(found[0]),
                description=body.description,
                vrf=target.vrf,
                tenant_id=body.tenant_id,
                namespace_id=body.namespace_id,
            )
        )
    await _audit_write(
        request,
        "next_prefix_define",
        f"id={prefix['id']} subnet={prefix['subnet']} parent={target.parent} vrf={target.vrf or '-'}"
        f" namespace_id={prefix.get('namespace_id')}",
    )
    return {"ok": True, **target.answer(), "prefix": prefix}


# ── Reach rules ──────────────────────────────────────────────────────────────


async def reach_rule_sites() -> list[dict]:
    """What a reach rule may name, each once: the sites of the latest
    Topology collections (``ipam_subnets``) and the cloud networks of the
    latest discoveries (``list_ipam_cloud_networks``). ``site_key`` (the
    owner key, ``netcontrol.ipam_reach``; a cloud network's starts
    ``cloud:``), ``label`` (its name, else its id), ``provider`` and
    ``org_name`` (a cloud network's account), by label. A topology row with
    neither name nor id names no site."""
    sites: dict[str, dict] = {}
    for row in await topology_subnets():
        label = str(row.get("site_name") or row.get("site_id") or "").strip()
        key = topology_owner_key(row)
        if not label or key in sites:
            continue
        sites[key] = {
            "site_key": key,
            "label": label,
            "provider": str(row.get("provider") or ""),
            "org_name": str(row.get("org_name") or ""),
        }
    for network in await db.list_ipam_cloud_networks():
        key = network["owner_key"]
        sites[key] = {
            "site_key": key,
            "label": (network["name"] or key)[:REACH_SITE_MAX],
            "provider": network["provider"],
            "org_name": network["account_name"],
        }
    return sorted(sites.values(), key=lambda s: (s["label"].lower(), s["org_name"].lower(), s["site_key"]))


async def _reach_rule_values(body: ReachRuleBody) -> dict[str, str]:
    """The stored values of a rule: the subnet in canonical CIDR form (422
    for one that does not parse or is one address), the reach (422 outside
    ``RULE_REACHES``), the site's name (looked up when left out; none for
    every site) and the note, trimmed."""
    try:
        network = ipaddress.ip_network(body.subnet.strip(), strict=False)
    except ValueError as exc:
        raise _invalid("Enter a subnet in CIDR form, such as 192.0.2.0/24.", "subnet") from exc
    if network.prefixlen == network.max_prefixlen:
        raise _invalid(f"{network} is one address, not a subnet.", "subnet")
    reach = body.reach.strip().lower()
    if reach not in RULE_REACHES:
        raise _invalid("The reach must be " + " or ".join(RULE_REACHES) + ".", "reach")
    site_key = body.site_key.strip()
    site_label = body.site_label.strip() if site_key else ""
    if site_key and not site_label:
        known = {s["site_key"]: s["label"] for s in await reach_rule_sites()}
        site_label = known.get(site_key, "")
    return {
        "subnet": str(network),
        "site_key": site_key,
        "site_label": site_label,
        "reach": reach,
        "note": body.note.strip(),
    }


def _describe_rule(rule: dict) -> str:
    site = rule["site_key"] or "*"
    return f"id={rule['id']} subnet={rule['subnet']} site={site} reach={rule['reach']}"


@router.get(f"{PREFIX}/reach-rules")
@scoped("list")
async def list_reach_rules(request: Request) -> dict:
    """Every reach rule, by subnet then site. A scoped caller reads the
    rules for every site only: topology sites and cloud networks are outside
    any object scope (the overview leaves their subnets out too)."""
    rules = await db.list_ipam_reach_rules()
    if (await request_scope(request)).restricted:
        rules = [r for r in rules if not r["site_key"]]
    return {"rules": rules}


@router.get(f"{PREFIX}/reach-rules/sites")
@scoped("list")
async def list_reach_rule_sites(request: Request) -> dict:
    """The sites and cloud networks a reach rule may name
    (``reach_rule_sites``); none for a scoped caller, from whom both are
    hidden."""
    if (await request_scope(request)).restricted:
        return {"sites": []}
    return {"sites": await reach_rule_sites()}


@admin_router.post(f"{PREFIX}/reach-rules", status_code=201)
async def create_reach_rule(body: ReachRuleBody, request: Request) -> dict:
    values = await _reach_rule_values(body)
    rule = await _write(db.create_ipam_reach_rule(**values, user=_session_user(request)))
    await _audit_write(request, "reach_rule_create", _describe_rule(rule))
    return rule


@admin_router.put(f"{PREFIX}/reach-rules/{{rule_id}}")
async def update_reach_rule(rule_id: int, body: ReachRuleBody, request: Request) -> dict:
    _found(await db.get_ipam_reach_rule(rule_id), "Reach rule")
    values = await _reach_rule_values(body)
    rule = _found(await _write(db.update_ipam_reach_rule(rule_id, **values, user=_session_user(request))), "Reach rule")
    await _audit_write(request, "reach_rule_update", _describe_rule(rule))
    return rule


@admin_router.delete(f"{PREFIX}/reach-rules/{{rule_id}}")
async def delete_reach_rule(rule_id: int, request: Request) -> dict:
    rule = _found(await db.delete_ipam_reach_rule(rule_id), "Reach rule")
    await _audit_write(request, "reach_rule_delete", _describe_rule(rule))
    return {"ok": True}
