"""
rest_pollers.py -- REST pollers API (``netcontrol/rest_pollers.py``).

A REST poller is a user-defined poll of a JSON endpoint whose values are
custom metrics (``custom_<metric_name>``) for alert rules and charts, as a
custom OID profile's are. Read with ``monitoring`` (the secret masked: only
``has_secret`` says one is stored; a caller limited by object scope sees the
pollers of the devices and groups in it); creating, changing, deleting and testing
one is admin-only (``admin_router``): the poll sends the stored secret to the
URL. A change that moves where the secret goes (the URL's scheme, host or
port, TLS verification, the header, or the devices of a URL with
``{address}`` / ``{hostname}``) must send the secret again.
"""

from __future__ import annotations

import json
from typing import Any

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from routes.crypto import encrypt

from netcontrol import custom_oids, rest_pollers
from netcontrol.object_scope import scoped
from netcontrol.routes.reporting import _checked_ids, confine_assignments
from netcontrol.routes.shared import _audit, _corr_id, _session_user
from netcontrol.secret_fields import SECRET_MASK, compared_tls_verify, refuse_secret_reuse, url_origin

router = APIRouter()
admin_router = APIRouter()


class RestPollerBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None
    url: str | None = None
    auth_header: str | None = None
    # None or the mask keeps the stored secret; "" clears it.
    secret: str | None = Field(default=None, max_length=rest_pollers.MAX_SECRET_LENGTH)
    verify_tls: bool | None = None
    timeout_seconds: int | None = None
    entries_json: str | None = None
    host_ids: list[int] | None = None
    group_ids: list[int] | None = None


class RestPollerTest(BaseModel):
    host_id: int


def _out(row: dict) -> dict[str, Any]:
    """A stored poller as the API returns it: the secret masked, the
    assignment as lists, and the last outcome of its fetches."""
    out = {k: v for k, v in row.items() if k != "secret_enc"}
    out["has_secret"] = bool(row.get("secret_enc"))
    out["secret"] = SECRET_MASK if row.get("secret_enc") else ""
    out["enabled"] = bool(row.get("enabled"))
    out["verify_tls"] = bool(row.get("verify_tls"))
    for column, key in (("host_ids_json", "host_ids"), ("group_ids_json", "group_ids")):
        try:
            out[key] = json.loads(out.pop(column, None) or "[]")
        except ValueError:
            out[key] = []
    out["last_status"] = rest_pollers.last_status(int(row["id"]))
    return out


async def _fields(body: RestPollerBody, existing: dict | None) -> dict[str, Any]:
    """The columns a create or update stores; HTTP 400 with the reason for
    a value that is not valid."""
    fields: dict[str, Any] = {}
    try:
        if body.name is not None or existing is None:
            name = (body.name or "").strip()
            if not name:
                raise ValueError("Name is required")
            fields["name"] = name
        if body.description is not None:
            fields["description"] = body.description.strip()
        if body.enabled is not None:
            fields["enabled"] = 1 if body.enabled else 0
        if body.url is not None or existing is None:
            fields["url"] = rest_pollers.check_url(body.url)
        if body.auth_header is not None or existing is None:
            fields["auth_header"] = rest_pollers.check_header(body.auth_header)
        if body.verify_tls is not None:
            fields["verify_tls"] = 1 if body.verify_tls else 0
        if body.timeout_seconds is not None:
            fields["timeout_seconds"] = rest_pollers.check_timeout(body.timeout_seconds)
        if body.entries_json is not None or existing is None:
            fields["entries_json"] = rest_pollers.entries_json(rest_pollers.parse_entries(body.entries_json or "[]"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    for key, what in (("host_ids", "host_ids"), ("group_ids", "group_ids")):
        stored = await _checked_ids(getattr(body, key), what)
        if stored is not None:
            fields[f"{key}_json"] = stored
        elif existing is None:
            fields[f"{key}_json"] = "[]"
    merged = {**(existing or {}), **fields}
    if not custom_oids._ids(merged.get("host_ids_json")) and not custom_oids._ids(merged.get("group_ids_json")):
        raise HTTPException(status_code=400, detail="Assign the REST poller to at least one device or group")

    kept: list[str] = []
    resent: list[str] = []
    if body.secret is None or body.secret == SECRET_MASK:
        if existing and existing.get("secret_enc"):
            kept.append("secret")
    else:
        fields["secret_enc"] = encrypt(body.secret) if body.secret else ""
        resent.append("secret")
    if existing is not None:
        old_url = str(existing.get("url") or "")
        new_url = str(merged.get("url") or "")
        templated = rest_pollers.uses_placeholders(old_url) or rest_pollers.uses_placeholders(new_url)
        old_verify = bool(existing.get("verify_tls"))

        def destination(row: dict, url: str, verify: bool) -> dict[str, Any]:
            out = {
                "url": url_origin(url),
                "verify_tls": verify,
                "auth_header": str(row.get("auth_header") or "").lower(),
            }
            if templated:
                # {address} / {hostname} send the secret to each assigned device.
                out["devices"] = sorted(custom_oids._ids(row.get("host_ids_json")))
                out["groups"] = sorted(custom_oids._ids(row.get("group_ids_json")))
            return out

        try:
            refuse_secret_reuse(
                destination(existing, old_url, old_verify),
                destination(
                    merged,
                    new_url,
                    compared_tls_verify(old_verify, body.verify_tls) if body.verify_tls is not None else old_verify,
                ),
                ("url", "verify_tls", "auth_header", "devices", "groups"),
                stored=kept,
                resent=resent,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    return fields


@router.get("/api/rest-pollers")
@scoped("list")
async def list_rest_pollers_api(request: Request):
    return {"pollers": await confine_assignments([_out(row) for row in await db.list_rest_pollers()], request)}


@router.get("/api/rest-pollers/{poller_id}")
@scoped("assignment")
async def get_rest_poller_api(poller_id: int, request: Request):
    row = await db.get_rest_poller(poller_id)
    visible = await confine_assignments([_out(row)], request) if row else []
    if not visible:
        raise HTTPException(status_code=404, detail="REST poller not found")
    return visible[0]


@admin_router.post("/api/rest-pollers", status_code=201)
async def create_rest_poller_api(body: RestPollerBody, request: Request):
    fields = await _fields(body, None)
    owner = _session_user(request)
    row = await db.create_rest_poller(fields, created_by=owner)
    rest_pollers.clear_cache()
    await _audit(
        "monitoring",
        "rest_poller.created",
        user=owner,
        detail=f"id={row.get('id')} name={fields['name']}",
        correlation_id=_corr_id(request),
    )
    return _out(row)


@admin_router.put("/api/rest-pollers/{poller_id}")
async def update_rest_poller_api(poller_id: int, body: RestPollerBody, request: Request):
    existing = await db.get_rest_poller(poller_id)
    if not existing:
        raise HTTPException(status_code=404, detail="REST poller not found")
    fields = await _fields(body, existing)
    row = await db.update_rest_poller(poller_id, fields)
    if not row:
        raise HTTPException(status_code=404, detail="REST poller not found")
    await custom_oids.prune_values()
    await _audit(
        "monitoring",
        "rest_poller.updated",
        user=_session_user(request),
        detail=f"id={poller_id}" + (" secret changed" if "secret_enc" in fields else ""),
        correlation_id=_corr_id(request),
    )
    return _out(row)


@admin_router.delete("/api/rest-pollers/{poller_id}")
async def delete_rest_poller_api(poller_id: int, request: Request):
    if not await db.delete_rest_poller(poller_id):
        raise HTTPException(status_code=404, detail="REST poller not found")
    await custom_oids.prune_values()
    await _audit(
        "monitoring",
        "rest_poller.deleted",
        user=_session_user(request),
        detail=f"id={poller_id}",
        correlation_id=_corr_id(request),
    )
    return {"status": "deleted"}


@admin_router.post("/api/rest-pollers/{poller_id}/test")
async def test_rest_poller_api(poller_id: int, body: RestPollerTest, request: Request):
    """Fetch a saved poller's URL once for a device and show what each
    path finds; nothing is stored and no counter rate is kept."""
    row = await db.get_rest_poller(poller_id)
    if not row:
        raise HTTPException(status_code=404, detail="REST poller not found")
    host = await db.get_host(body.host_id)
    if not host:
        raise HTTPException(status_code=404, detail="Device not found")
    try:
        poller = rest_pollers.poller_from_row(row)
    except ValueError, TypeError:
        raise HTTPException(status_code=400, detail="The stored REST poller is not valid: edit and save it") from None
    await _audit(
        "monitoring",
        "rest_poller.tested",
        user=_session_user(request),
        detail=f"id={poller_id} host_id={body.host_id}",
        correlation_id=_corr_id(request),
    )
    return await rest_pollers.test_poller(poller, host)
