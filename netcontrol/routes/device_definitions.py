"""Monitoring device definitions: scoped usage, admin-only edits, direct SNMP preview
and the support file of a device no definition fits."""

import asyncio
import difflib
from typing import Literal

import routes.database as db
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from netcontrol import device_definitions as dd
from netcontrol.device_definitions import catalogue, preview, support_file
from netcontrol.object_scope import group_filter, require_host, scope_exempt, scoped
from netcontrol.routes import snmp, state
from netcontrol.routes.shared import _audit, _corr_id, request_session

router = APIRouter(prefix="/api/device-definitions")
admin_router = APIRouter(prefix="/api/device-definitions")


class Draft(BaseModel):
    body: str = Field(min_length=1, max_length=dd.MAX_BYTES)


class Edit(Draft):
    updated_at: str = Field(min_length=1, max_length=64)


class Activation(BaseModel):
    enabled: bool
    updated_at: str = Field(min_length=1, max_length=64)


class Preview(Draft):
    host_id: int = Field(gt=0)


class SupportFile(BaseModel):
    host_id: int = Field(gt=0)


def _summary(key: str, book: catalogue.Catalogue, row: dict | None, builtin: dd.Definition | None) -> dict:
    definition = book.custom.get(key) if row else builtin
    types = definition.device_types if definition else ()
    active_types = [t for t in types if book.active.by_type.get(t) is definition]
    replacements = {
        t: book.active.by_type[t].title for t in types if t not in active_types and t in book.active.by_type
    }
    return {
        "key": key,
        "source": "custom" if row else "builtin",
        "title": row["title"] if row else builtin.title if builtin else key,
        "revision": row["revision"] if row else builtin.revision if builtin else None,
        "enabled": bool(row["enabled"]) if row else True,
        "updated_at": row["updated_at"] if row else None,
        "based_on_revision": row["based_on_revision"] if row else None,
        "builtin_revision": builtin.revision if builtin else None,
        "problem": book.errors.get(key) if row else None,
        "types": types,
        "active_types": active_types,
        "replaced_by": replacements if not row else {},
        "same_match": [
            other.title
            for other in book.active.definitions
            if definition and other.key != key and other.match == definition.match
        ],
    }


@router.get("")
@scoped("list")
async def list_definitions(request: Request):
    rows = await db.get_device_definitions()
    book = await asyncio.to_thread(catalogue.combine, rows)
    shipped = {d.key: d for d in dd.builtins().definitions}
    definitions = [_summary(r["def_key"], book, r, shipped.get(r["def_key"])) for r in rows]
    definitions.extend(_summary(k, book, None, d) for k, d in shipped.items())
    groups = await group_filter(request)
    hosts = await db.get_all_hosts(thin=True, include_device_type=True, group_ids=groups.get("group_ids"))
    return {"definitions": definitions, "hosts": hosts}


@router.get("/compare/{key}")
@scope_exempt("Compares two global definitions")
async def compare_definition(key: str):
    builtin = next((d for d in dd.builtins().definitions if d.key == key), None)
    saved = await db.get_device_definition_body(key)
    if not builtin or saved is None:
        raise HTTPException(404, "Device definition not found")

    def compare() -> str:
        return "\n".join(
            difflib.unified_diff(
                saved.splitlines(), builtin.body.splitlines(), "Custom", "Built-in", lineterm=""
            )
        )

    return {"diff": await asyncio.to_thread(compare)}


@router.get("/{source}/{key}")
@scope_exempt("Definitions are global monitoring configuration and contain no host data")
async def export_definition(source: Literal["builtin", "custom"], key: str):
    if source == "builtin":
        body = next((d.body for d in dd.builtins().definitions if d.key == key), None)
    else:
        body = await db.get_device_definition_body(key)
    if body is None:
        raise HTTPException(404, "Device definition not found")
    return Response(
        body,
        media_type="application/yaml",
        headers={"Content-Disposition": f'attachment; filename="{key}.yaml"', "Cache-Control": "no-store"},
    )


async def _parse(body: str, key: str | None = None) -> dd.Definition:
    try:
        return await asyncio.to_thread(dd.parse_definition, body, expected_key=key)
    except dd.DefinitionError as exc:
        raise HTTPException(422, "\n".join(str(p) for p in exc.problems)) from None


async def _change(
    request: Request, key: str, action: str, *, definition: dd.Definition | None = None, updated_at: str | None = None
) -> dict:
    def prepare(old: dict | None, rows: list[dict]) -> dict | None:
        shipped = dd.builtins().definitions
        if action == "created":
            if old:
                raise HTTPException(409, "A custom definition already has this key. Edit it or choose another key.")
            if len(rows) >= catalogue.MAX_CUSTOM or len(rows) + len(shipped) >= dd.MAX_DEFINITIONS:
                raise HTTPException(409, "The device definition limit has been reached.")
        elif not old:
            raise HTTPException(404, "Custom device definition not found")
        elif old["updated_at"] != updated_at:
            raise HTTPException(409, f"Changed by {old['updated_by']} since you opened it. Reopen before saving.")
        if action == "deleted":
            return None
        row = dict(old or {})
        if definition:
            row.update(
                def_key=key,
                title=definition.title,
                device_type=definition.device_type,
                schema=definition.schema,
                revision=definition.revision,
                body=definition.body,
            )
            if not old:
                row.update(enabled=False, based_on_revision=next((d.revision for d in shipped if d.key == key), None))
        else:
            row["enabled"] = action == "enabled"
        if row["enabled"]:
            # Check the candidate last so it can never displace another
            # administrator's enabled type or alias by virtue of its row id.
            check = catalogue.combine([r for r in rows if r["def_key"] != key] + [row])
            if key in check.errors:
                raise HTTPException(409, check.errors[key])
        return row

    user = (request_session(request) or {})["user"]
    await db.change_device_definition(key, user, prepare)
    await catalogue.refresh(force=True)
    await _audit(
        "monitoring", f"device_definition.{action}", user=user, detail=f"key={key}", correlation_id=_corr_id(request)
    )
    return {"key": key}


@admin_router.post("", status_code=201)
async def create_definition(payload: Draft, request: Request):
    """Pasted and imported YAML take exactly the same path."""
    definition = await _parse(payload.body)
    return await _change(request, definition.key, "created", definition=definition)


@admin_router.put("/{key}")
async def edit_definition(key: str, payload: Edit, request: Request):
    definition = await _parse(payload.body, key)
    return await _change(request, key, "updated", definition=definition, updated_at=payload.updated_at)


@admin_router.post("/{key}/enabled")
async def enable_definition(key: str, payload: Activation, request: Request):
    return await _change(request, key, "enabled" if payload.enabled else "disabled", updated_at=payload.updated_at)


@admin_router.delete("/{key}")
async def delete_definition(key: str, updated_at: str, request: Request):
    return await _change(request, key, "deleted", updated_at=updated_at)


def _snmp_config(host: dict) -> dict:
    config = state._resolve_host_snmp_config(host)
    if not snmp.PYSMNP_AVAILABLE:
        raise HTTPException(503, "SNMP support is unavailable on this server.")
    if not config.get("enabled") or not host.get("ip_address"):
        raise HTTPException(409, "Choose a device with an address and an enabled SNMP profile.")
    return config


@admin_router.post("/support-file")
@scoped("host")
async def make_support_file(payload: SupportFile, request: Request):
    """Read and answer only: the file is neither stored nor sent anywhere.
    The administrator sees the whole text and saves it from the browser."""
    host = await require_host(request, payload.host_id)
    await dd.refresh_if_due()
    fitting = dd.definition_for(host.get("device_type"))
    if fitting is not None:
        raise HTTPException(409, f"The definition {fitting.title} already covers this device type.")
    config = _snmp_config(host)
    try:
        async with asyncio.timeout(120):
            async with snmp.device_snmp_engine() as engine:
                rows, complete = await support_file.collect(preview.readers(host["ip_address"], config, engine)[1])
            used = await snmp._resolve_snmp_secrets(config)
    except Exception as exc:
        dd.LOGGER.warning("Support file read failed for host %s: %s", payload.host_id, type(exc).__name__)
        raise HTTPException(502, "SNMP read failed. Check the device profile and connectivity.") from None
    known = support_file.known_values(
        host,
        await db.get_all_hosts(thin=True),
        (used, config, state.SNMP_DISCOVERY_CONFIG, state.SNMP_PROFILES, state.SNMP_DISCOVERY_PROFILES),
    )
    result = await asyncio.to_thread(support_file.build, rows, known, complete)
    await _audit(
        "monitoring",
        "device_definition.support_file",
        user=(request_session(request) or {})["user"],
        detail=f"host_id={payload.host_id} rows={result['rows']}",
        correlation_id=_corr_id(request),
    )
    return result


@admin_router.post("/test")
@scoped("host")
async def preview_definition(payload: Preview, request: Request):
    host = await require_host(request, payload.host_id)
    definition = await _parse(payload.body)
    config = _snmp_config(host)
    try:
        async with asyncio.timeout(45):
            return await preview.read(definition, host["ip_address"], config)
    except Exception as exc:
        dd.LOGGER.warning("Definition preview failed for host %s: %s", payload.host_id, type(exc).__name__)
        raise HTTPException(502, "SNMP read failed. Check the device profile and connectivity.") from None
