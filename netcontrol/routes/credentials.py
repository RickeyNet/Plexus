"""
credentials.py -- Credential CRUD routes.

A credential holds its password and enable secret encrypted, or an external
reference (``external``: secrets provider, path, key, optional key of the
enable secret) resolved when the credential is used
(netcontrol/secrets_providers, docs/secrets-providers.md). Admins may point
a credential at any provider; other users only at providers that allow
personal credentials. Neither the stored nor the resolved values are ever
returned.

``/usage`` reports where a credential is used and what deleting it does
(``routes.db.credentials.credential_usage`` plus the two settings that name
a credential). A delete is refused with 409 and that report while a job that
uses the credential is not finished. The report names hosts, inventory
groups and records bound to them only when the caller's object scope lets
them read the record; the others are counted (``hidden``), not named.
"""

from __future__ import annotations

import routes.database as db
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from routes.crypto import encrypt

from netcontrol.db_errors import REFERENCE, client_error_for
from netcontrol.object_scope import ObjectScope, can_access, request_scope, scope_exempt, scoped
from netcontrol.routes import state
from netcontrol.routes.shared import _audit, _corr_id, admin_session, request_session
from netcontrol.secrets_providers.base import check_reference
from netcontrol.secrets_providers.service import reference_provider

router = APIRouter()


def _can_modify(cred: dict, session: dict | None) -> bool:
    """Return True if the session user may modify/delete *cred* via the
    per-user endpoints.

    User credentials are strictly per-owner: only the creator may view,
    modify, delete, or use them. The admin role does not grant access to
    other users' credentials. API-token callers (server-level auth)
    bypass the check by design.

    Service credentials (is_service=1) are explicitly excluded - they
    have their own admin-only endpoints under /api/credentials/service.
    """
    if not session:
        return False
    if cred.get("is_service"):
        return False
    if session.get("auth_mode") == "token":
        return True
    owner = cred.get("owner_id")
    if owner is None:
        return False
    return owner == session["user_id"]


class ExternalReference(BaseModel):
    """Where the password (``key``) and enable secret (``secret_key``,
    empty: the password) live in a secrets provider."""

    provider_id: int
    path: str
    key: str = ""
    secret_key: str = ""


class CredentialCreate(BaseModel):
    name: str
    username: str
    password: str = ""
    secret: str = ""
    external: ExternalReference | None = None


class CredentialUpdate(BaseModel):
    """A new ``password`` replaces an external reference with a stored
    value; ``external`` replaces stored values with a reference."""

    name: str | None = None
    username: str | None = None
    password: str | None = None
    secret: str | None = None
    external: ExternalReference | None = None


async def _is_admin(session: dict) -> bool:
    if session.get("auth_mode") == "token":
        return True
    user = await db.get_user_by_id(session["user_id"])
    return bool(user and user.get("role") == "admin")


async def _checked_reference(ref: ExternalReference, session: dict) -> dict:
    """The reference as stored. 400 for a bad path or key, 404 for an
    unknown provider, 403 when a non-admin names a provider that does not
    allow personal credentials."""
    try:
        check_reference(ref.path, ref.key)
        check_reference(ref.path, ref.secret_key)
        await reference_provider(ref.provider_id, personal=not await _is_admin(session))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "provider_id": ref.provider_id,
        "path": ref.path.strip(),
        "key": ref.key.strip(),
        "secret_key": ref.secret_key.strip(),
    }


async def _create_fields(body: CredentialCreate, session: dict) -> dict:
    """The keyword arguments of ``db.create_credential`` for ``body``."""
    if body.external is not None:
        return {"enc_password": "", "enc_secret": "", "external": await _checked_reference(body.external, session)}
    if not body.password:
        raise HTTPException(400, "Enter a password or an external reference")
    return {
        "enc_password": encrypt(body.password),
        "enc_secret": encrypt(body.secret) if body.secret else encrypt(body.password),
    }


async def _update_fields(cred: dict, body: CredentialUpdate, session: dict) -> dict:
    """The keyword arguments of ``db.update_credential`` for ``body``."""
    updates: dict = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.username is not None:
        updates["username"] = body.username
    if body.external is not None:
        updates["external"] = await _checked_reference(body.external, session)
        return updates
    if body.password is not None and body.password != "":
        updates["enc_password"] = encrypt(body.password)
        if cred.get("ext_provider_id"):
            # Switching to a stored value: the secret follows the password
            # unless one is given.
            updates["clear_external"] = True
            updates["enc_secret"] = encrypt(body.secret or body.password)
    if body.secret is not None and body.secret != "" and not cred.get("ext_provider_id"):
        updates["enc_secret"] = encrypt(body.secret)
    return updates


def _what_changed(updates: dict) -> str:
    if "external" in updates:
        ref = updates["external"]
        return f" (external reference: provider {ref['provider_id']}, path '{ref['path']}')"
    if updates.get("clear_external"):
        return " (external reference replaced by a stored value)"
    return ""


# ── Where a credential is used ──────────────────────────────────────────────

# The settings (state.AUTH_CONFIG) that name a credential: (key, kind, label).
_SETTING_USAGE = (
    ("default_credential_id", "default_credential", "Default job credential setting"),
    ("service_credential_id", "service_credential", "Plexus service credential setting"),
)
# Kinds whose records name no host or inventory group: named to every caller.
_UNSCOPED_KINDS = frozenset({"git_sources", "sync_connections", "default_credential", "service_credential"})
# Kinds placed in the object scope by the inventory group of the record.
_GROUP_KINDS = frozenset({"backup_policies", "compliance_assignments", "inventory_groups", "fdm_hosts"})


async def _item_visible(kind: str, item: dict, scope: ObjectScope, username: str | None) -> bool:
    """Whether a caller with ``scope`` may read the usage ``item`` of
    ``kind``, by the rule of the module that owns the record. Unknown kinds
    are not named (fail closed)."""
    if scope.unrestricted or kind in _UNSCOPED_KINDS:
        return True
    if kind in _GROUP_KINDS:
        return scope.can_read_group(item.get("group_id"))
    if kind == "active_jobs":
        from netcontrol.routes.jobs import job_visible

        return await job_visible(scope, item, username)
    if kind == "deployments":
        from netcontrol.routes.deployments import _deployment_visible

        return await _deployment_visible(scope, item)
    if kind == "upgrade_campaigns":
        from netcontrol.routes.upgrades import _campaign_visible

        return await _campaign_visible(scope, int(item["id"]))
    if kind == "lab_devices":
        # Importing the lab routes registers the ``lab_device`` scope model.
        import netcontrol.routes.lab  # noqa: F401

        return await can_access(scope, "lab_device", item)
    return False


async def _usage_report(cred_id: int, request: Request, session: dict) -> list[dict]:
    """Where credential ``cred_id`` is used, as the API answers it: per kind
    ``kind``, ``label``, ``count``, ``effect``, ``items`` (``id``, ``name``)
    and ``hidden``, the listed records the caller may not read (counted,
    not named)."""
    usage = await db.credential_usage(cred_id)
    for key, kind, label in _SETTING_USAGE:
        value = state.AUTH_CONFIG.get(key)
        if value is not None and str(value) == str(cred_id):
            usage.append({"kind": kind, "label": label, "count": 1, "effect": "breaks", "items": []})
    scope = await request_scope(request)
    username = None if session.get("auth_mode") == "token" else session.get("user")
    report = []
    for entry in usage:
        items, hidden = [], 0
        for item in entry["items"]:
            if await _item_visible(entry["kind"], item, scope, username):
                items.append({"id": item["id"], "name": str(item.get("name") or "")})
            else:
                hidden += 1
        report.append({**entry, "items": items, "hidden": hidden})
    return report


def _blocked(cred: dict, usage: list[dict]) -> HTTPException | None:
    """The 409 for a delete that ``usage`` blocks (jobs not finished), naming
    the jobs the caller may read and what to do; ``None`` when nothing blocks."""
    blocking = [u for u in usage if u["effect"] == "blocks"]
    if not blocking:
        return None
    count = sum(int(u["count"]) for u in blocking)
    ids = ", ".join(f"#{item['id']}" for u in blocking for item in u["items"])
    jobs = "queued or running job" if count == 1 else "queued or running jobs"
    what = "the job or wait for it" if count == 1 else "the jobs or wait for them"
    message = (
        f'Credential "{cred.get("name") or cred.get("id")}" is used by {count} {jobs}'
        f"{f' ({ids})' if ids else ''}. Cancel {what} to finish, then delete it."
    )
    return HTTPException(status_code=409, detail={"message": message, "affected": count, "usage": usage})


def _usage_audit(usage: list[dict]) -> str:
    """The counts of what a delete changed, for its audit line (no names)."""
    parts = [f"{u['kind']}={u['count']} {u['effect']}" for u in usage if u["effect"] != "blocks"]
    return f" (affected: {', '.join(parts)})" if parts else ""


async def _delete_with_usage(cred: dict, request: Request, session: dict) -> str:
    """Delete ``cred`` unless a job that is not finished uses it (409 with
    the usage). Returns the audit suffix of what the delete affected."""
    cred_id = int(cred["id"])
    usage = await _usage_report(cred_id, request, session)
    refusal = _blocked(cred, usage)
    if refusal is not None:
        raise refusal
    try:
        await db.delete_credential(cred_id)
    except Exception as exc:
        # A job queued since the check still holds the credential.
        if client_error_for(exc) is not REFERENCE:
            raise
        refusal = _blocked(cred, await _usage_report(cred_id, request, session))
        raise refusal or HTTPException(status_code=409, detail=REFERENCE.message) from exc
    return _usage_audit(usage)


# ── Service credentials ─────────────────────────────────────────────────────
#
# Service credentials are owned by Plexus itself, not by any user. They are
# used for monitoring polls, scheduled SNMP discovery, and other background
# work where there is no interactive user submitter. Admin-only on read and
# write so a regular user can never select one through the UI.
#
# Registered before the per-user /{cred_id} routes so the literal `service`
# path segment is matched first; otherwise FastAPI tries the int-typed
# {cred_id} route first, fails Pydantic validation on the string, and
# returns 422 instead of falling through.


@router.get("/api/credentials/service")
@scope_exempt("service credentials: admin only, no host or inventory group data")
async def list_service_credentials(request: Request):
    await admin_session(request)
    return await db.get_service_credentials()


@router.post("/api/credentials/service", status_code=201)
@scope_exempt("service credentials: admin only, no host or inventory group data")
async def create_service_credential(body: CredentialCreate, request: Request):
    session = await admin_session(request)
    fields = await _create_fields(body, session)
    cid = await db.create_credential(body.name, body.username, owner_id=None, is_service=True, **fields)
    await _audit(
        "config",
        "service_credential.create",
        user=session["user"],
        detail=f"created service credential '{body.name}'" + _what_changed(fields),
        correlation_id=_corr_id(request),
    )
    return {"id": cid}


@router.put("/api/credentials/service/{cred_id}")
@scope_exempt("service credentials: admin only, no host or inventory group data")
async def update_service_credential(cred_id: int, body: CredentialUpdate, request: Request):
    session = await admin_session(request)
    cred = await db.get_credential_raw(cred_id, resolve_external=False)
    if not cred or not cred.get("is_service"):
        raise HTTPException(404, "Service credential not found")
    updates = await _update_fields(cred, body, session)
    if not updates:
        return {"ok": True}
    await db.update_credential(cred_id, **updates)
    await _audit(
        "config",
        "service_credential.update",
        user=session["user"],
        detail=f"updated service credential {cred_id}" + _what_changed(updates),
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.get("/api/credentials/service/{cred_id}/usage")
@scoped("admin")
async def service_credential_usage(cred_id: int, request: Request):
    """Where a service credential is used and what deleting it does."""
    session = await admin_session(request)
    cred = await db.get_credential_raw(cred_id, resolve_external=False)
    if not cred or not cred.get("is_service"):
        raise HTTPException(404, "Service credential not found")
    return await _usage_report(cred_id, request, session)


@router.delete("/api/credentials/service/{cred_id}")
@scoped("admin")
async def delete_service_credential(cred_id: int, request: Request):
    session = await admin_session(request)
    cred = await db.get_credential_raw(cred_id, resolve_external=False)
    if not cred or not cred.get("is_service"):
        raise HTTPException(404, "Service credential not found")
    affected = await _delete_with_usage(cred, request, session)
    await _audit(
        "config",
        "service_credential.delete",
        user=session["user"],
        detail=f"deleted service credential {cred_id}{affected}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


# ── Secrets providers a credential may reference ────────────────────────────


@router.get("/api/credentials/secrets-providers")
@scope_exempt("secrets providers: names and types only, no host or inventory group data")
async def list_reference_providers(request: Request):
    """The enabled providers the caller may point a credential at (admins:
    all; others: those allowing personal credentials). Names and types
    only; settings are managed under /api/secrets-providers."""
    session = request_session(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    admin = await _is_admin(session)
    return [
        {"id": p["id"], "name": p["name"], "provider_type": p["provider_type"]}
        for p in await db.list_secrets_providers()
        if p.get("enabled") and (admin or p.get("allow_user_credentials"))
    ]


# ── User credentials ────────────────────────────────────────────────────────


@router.get("/api/credentials")
@scope_exempt("credentials are per owner: no host or inventory group data")
async def list_credentials(request: Request):
    session = request_session(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    # Credentials are strictly per-owner: every user (including admins)
    # sees only the credentials they created. API-token callers see all.
    if session.get("auth_mode") == "token":
        return await db.get_all_credentials(owner_id=None)
    return await db.get_all_credentials(owner_id=session["user_id"])


@router.post("/api/credentials", status_code=201)
@scope_exempt("credentials are per owner: no host or inventory group data")
async def create_credential(body: CredentialCreate, request: Request):
    session = request_session(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    # The API token is no user: what it creates has no owner, and only
    # the token can list, change or use it.
    owner_id = None if session.get("auth_mode") == "token" else session["user_id"]
    fields = await _create_fields(body, session)
    cid = await db.create_credential(body.name, body.username, owner_id=owner_id, **fields)
    await _audit(
        "config",
        "credential.create",
        user=session["user"],
        detail=f"created credential '{body.name}'" + _what_changed(fields),
        correlation_id=_corr_id(request),
    )
    return {"id": cid}


@router.get("/api/credentials/{cred_id}/usage")
@scoped("list")
async def credential_usage(cred_id: int, request: Request):
    """Where one of the caller's credentials is used and what deleting it
    does; records outside the caller's object scope are counted, not named."""
    session = request_session(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    cred = await db.get_credential_raw(cred_id, resolve_external=False)
    if not cred:
        raise HTTPException(404, "Credential not found")
    if not _can_modify(cred, session):
        raise HTTPException(403, "You can only view your own credentials")
    return await _usage_report(cred_id, request, session)


@router.delete("/api/credentials/{cred_id}")
@scoped("list")
async def delete_credential(cred_id: int, request: Request):
    session = request_session(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    cred = await db.get_credential_raw(cred_id, resolve_external=False)
    if not cred:
        raise HTTPException(404, "Credential not found")
    if not _can_modify(cred, session):
        raise HTTPException(403, "You can only delete your own credentials")
    affected = await _delete_with_usage(cred, request, session)
    await _audit(
        "config",
        "credential.delete",
        user=session["user"],
        detail=f"deleted credential {cred_id}{affected}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True}


@router.put("/api/credentials/{cred_id}")
@scope_exempt("credentials are per owner: no host or inventory group data")
async def update_credential(cred_id: int, body: CredentialUpdate, request: Request):
    session = request_session(request)
    if not session:
        raise HTTPException(401, "Not authenticated")
    cred = await db.get_credential_raw(cred_id, resolve_external=False)
    if not cred:
        raise HTTPException(404, "Credential not found")
    if not _can_modify(cred, session):
        raise HTTPException(403, "You can only edit your own credentials")
    updates = await _update_fields(cred, body, session)
    if not updates:
        return {"ok": True}
    await db.update_credential(cred_id, **updates)
    await _audit(
        "config",
        "credential.update",
        user=session["user"],
        detail=f"updated credential {cred_id}" + _what_changed(updates),
        correlation_id=_corr_id(request),
    )
    return {"ok": True}
