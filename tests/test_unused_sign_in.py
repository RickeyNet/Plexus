"""Accounts of an external sign-in that is no longer in use (another
password provider chosen, or the provider switched off): saving the
settings ends their sessions, their AI access tokens and the work that
runs in their name without a session are refused while it lasts, and the
security check names them. Every name is invented.
"""

from __future__ import annotations

import copy

import netcontrol.routes.admin as admin_module
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
from fastapi import HTTPException
from netcontrol.chatops import dispatcher
from netcontrol.mcp import auth as mcp_auth
from netcontrol.routes import jobs as jobs_module
from netcontrol.routes.auth import sign_in_in_use
from netcontrol.routes.shared import require_credential_access, session_rejection
from routes.crypto import encrypt

from mcp_helpers import CsrfClient, admin_client, user_client

AUTH_CONFIG = "/api/admin/auth-config"


def _config(provider: str = "local", **enabled: bool) -> dict:
    cfg = copy.deepcopy(state.AUTH_CONFIG_DEFAULTS)
    cfg["provider"] = provider
    for block, on in enabled.items():
        cfg[block] = {**cfg[block], "enabled": on}
    return cfg


@pytest.fixture
def admin(monkeypatch, request) -> CsrfClient:
    client = admin_client(monkeypatch, request)
    # The route rebinds it; put the original back afterwards.
    monkeypatch.setattr(state, "AUTH_CONFIG", _config("radius", radius=True))
    return client


def _call(admin: CsrfClient, func, *args, **kwargs):
    return admin.raw.portal.call(lambda: func(*args, **kwargs))


def _account(admin: CsrfClient, name: str, provider: str = "") -> int:
    return _call(admin, db_module.create_user, name, "hash", "salt", auth_provider=provider)


def _epoch(admin: CsrfClient, user_id: int) -> int:
    return int(_call(admin, db_module.get_user_by_id, user_id)["session_epoch"])


def _events(admin: CsrfClient) -> list[dict]:
    return [e for e in _call(admin, db_module.get_audit_events, 100) if e["action"] == "sign_in.sessions_ended"]


def _save(admin: CsrfClient, **changes) -> None:
    cfg = admin.get(AUTH_CONFIG).json()
    for key, value in changes.items():
        cfg[key] = {**cfg[key], **value} if isinstance(value, dict) else value
    resp = admin.put(AUTH_CONFIG, json=cfg)
    assert resp.status_code == 200, resp.text


# ── which sign-ins are in use ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("provider", "config", "in_use"),
    [
        ("", _config("radius", radius=True), True),
        ("local", _config("ldap", ldap=True), True),
        ("radius", _config("radius", radius=True), True),
        # Chosen but switched off, or switched on but not the one chosen.
        ("radius", _config("radius"), False),
        ("radius", _config("ldap", radius=True, ldap=True), False),
        ("tacacs", _config("tacacs", tacacs=True), True),
        ("ldap", _config("ldap", ldap=True), True),
        ("ldap", _config("local", ldap=True), False),
        # Single sign-on runs beside whatever password provider is chosen.
        ("oidc", _config("ldap", ldap=True, oidc=True), True),
        ("oidc", _config("local"), False),
        ("saml", _config("local", saml=True), True),
        ("saml", _config("local", oidc=True), False),
        ("kerberos", _config("local"), False),
    ],
)
def test_which_sign_ins_are_in_use(provider, config, in_use):
    assert sign_in_in_use(provider, config) is in_use


# ── sessions ─────────────────────────────────────────────────────────────────


def test_choosing_another_provider_ends_the_sessions_of_the_old_one(admin):
    radius = [_account(admin, name, "radius") for name in ("rita", "ravi")]
    others = [_account(admin, "lena"), _account(admin, "omar", "oidc")]

    _save(admin, provider="local")

    assert [_epoch(admin, uid) for uid in radius] == [1, 1]
    assert [_epoch(admin, uid) for uid in others] == [0, 0]
    (event,) = _events(admin)
    assert event["category"] == "auth" and event["user"] == "admin"
    assert "radius" in event["detail"] and "2 account(s)" in event["detail"]
    # The admin who saved is still signed in.
    assert admin.get(AUTH_CONFIG).status_code == 200


def test_switching_a_provider_off_ends_its_sessions(admin):
    user_id = _account(admin, "rita", "radius")
    _save(admin, radius={"enabled": False})
    assert _epoch(admin, user_id) == 1


def test_a_save_that_keeps_the_sign_in_ends_nothing(admin):
    user_id = _account(admin, "rita", "radius")
    _save(admin, radius={"fallback_on_reject": True})
    assert _epoch(admin, user_id) == 0 and _events(admin) == []


def test_a_sign_in_that_was_not_in_use_before_ends_nothing(admin):
    # LDAP was not in use before the save and is not after it.
    user_id = _account(admin, "lars", "ldap")
    _save(admin, provider="local")
    assert _epoch(admin, user_id) == 0 and _events(admin) == []


def test_the_admin_who_saves_keeps_their_session(admin):
    me = _call(admin, db_module.get_user_by_username, "admin")
    _call(admin, db_module.set_user_auth_provider, int(me["id"]), "radius")
    other = _account(admin, "rita", "radius")

    _save(admin, provider="local")

    assert _epoch(admin, other) == 1
    assert _epoch(admin, int(me["id"])) == int(me["session_epoch"])
    assert admin.get(AUTH_CONFIG).status_code == 200


# ── a session is refused while its sign-in is not in use ─────────────────────


@pytest.mark.parametrize(
    ("provider", "role", "config", "refused"),
    [
        ("radius", "user", _config("radius", radius=True), False),
        ("radius", "user", _config("local", radius=True), True),
        ("oidc", "user", _config("local"), True),
        ("", "user", _config("ldap", ldap=True), False),
        # One of the admins has to be able to put the settings back.
        ("radius", "admin", _config("local"), False),
    ],
)
def test_which_sessions_are_refused(monkeypatch, provider, role, config, refused):
    monkeypatch.setattr(state, "AUTH_CONFIG", config)
    user = {"id": 7, "role": role, "auth_provider": provider, "session_epoch": 3, "session_never_expires": 1}
    assert session_rejection({"session_epoch": 3}, user) == ("revoked" if refused else None)


def test_a_session_is_refused_without_a_save_of_the_settings(admin, monkeypatch):
    """The settings changed another way (a restored database, another app
    process): no session epoch moved, the session is refused all the same."""
    rita = user_client(admin, "rita")
    user_id = int(_call(admin, db_module.get_user_by_username, "rita")["id"])
    _call(admin, db_module.set_user_auth_provider, user_id, "radius")
    assert rita.get("/api/auth/status").json()["authenticated"] is True

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("local", radius=True))

    assert rita.get("/api/auth/status").json()["authenticated"] is False
    assert _epoch(admin, user_id) == 0
    assert admin.get(AUTH_CONFIG).status_code == 200


# ── AI access tokens ─────────────────────────────────────────────────────────


async def _token(owner: int) -> str:
    plaintext, token_hash, prefix = mcp_auth.generate_token()
    await db_module.create_mcp_token(
        name=f"bot-{owner}",
        token_hash=token_hash,
        token_prefix=prefix,
        owner_user_id=owner,
        categories=["inventory"],
        expires_at="",
        created_by="admin",
    )
    return plaintext


async def test_a_token_is_refused_while_its_owners_sign_in_is_not_in_use(monkeypatch):
    ldap_owner = await db_module.create_user("lars", "hash", "salt", auth_provider="ldap")
    local_owner = await db_module.create_user("lena", "hash", "salt")
    ldap_token, local_token = await _token(ldap_owner), await _token(local_owner)

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("ldap", ldap=True))
    assert (await mcp_auth.resolve_token(ldap_token)).owner_username == "lars"

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("radius", radius=True, ldap=True))
    assert await mcp_auth.resolve_token(ldap_token) is None
    assert (await mcp_auth.resolve_token(local_token)).owner_username == "lena"

    # Using the sign-in again brings the token back.
    monkeypatch.setattr(state, "AUTH_CONFIG", _config("ldap", ldap=True))
    assert await mcp_auth.resolve_token(ldap_token) is not None


# ── work that runs without a session ─────────────────────────────────────────


async def _owned_credential(owner: int, name: str) -> int:
    return await db_module.create_credential(name, "netops", encrypt("Owner-Only-Pw-1"), owner_id=owner)


async def test_queued_and_scheduled_work_is_refused_while_the_sign_in_is_not_in_use(monkeypatch):
    lars = await db_module.create_user("lars", "hash", "salt", auth_provider="ldap")
    lena = await db_module.create_user("lena", "hash", "salt")
    ldap_cred, local_cred = await _owned_credential(lars, "lars-ssh"), await _owned_credential(lena, "lena-ssh")

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("ldap", ldap=True))
    assert (await require_credential_access(ldap_cred, submitter_username="lars"))["id"] == ldap_cred

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("radius", radius=True, ldap=True))
    with pytest.raises(HTTPException) as exc:
        await require_credential_access(ldap_cred, submitter_username="lars")
    assert exc.value.status_code == 403
    assert exc.value.detail == "Submitter account belongs to a sign-in that is not in use"
    assert (await require_credential_access(local_cred, submitter_username="lena"))["id"] == local_cred

    # Using the sign-in again lets the work run again.
    monkeypatch.setattr(state, "AUTH_CONFIG", _config("ldap", ldap=True))
    assert (await require_credential_access(ldap_cred, submitter_username="lars"))["id"] == ldap_cred


async def test_an_admins_unattended_work_is_refused_too(monkeypatch):
    """The session of an admin is left (to put the settings back); work
    that runs without one is not."""
    await db_module.create_user("ada", "hash", "salt", role="admin", auth_provider="ldap")
    service = await db_module.create_credential("svc", "svc-login", encrypt("Svc-Pw-1"), is_service=True)

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("ldap", ldap=True))
    assert await jobs_module._launcher_is_admin("ada") is True
    assert await require_credential_access(service, submitter_username="ada", allow_service=True)

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("local", ldap=True))
    assert await jobs_module._launcher_is_admin("ada") is False
    with pytest.raises(HTTPException) as exc:
        await require_credential_access(service, submitter_username="ada", allow_service=True)
    assert exc.value.status_code == 403


async def test_a_chat_identity_is_unmapped_while_the_sign_in_is_not_in_use(monkeypatch):
    tess = await db_module.create_user("tess", "hash", "salt", auth_provider="tacacs")
    await db_module.create_chatops_user_mapping(
        platform="slack", chat_user_id="U0EXAMPLE7", chat_label="", user_id=tess, created_by="admin"
    )

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("tacacs", tacacs=True))
    assert (await dispatcher.resolve_user("slack", ["U0EXAMPLE7"])).user is not None

    monkeypatch.setattr(state, "AUTH_CONFIG", _config("local", tacacs=True))
    assert (await dispatcher.resolve_user("slack", ["U0EXAMPLE7"])).user is None


# ── security check ───────────────────────────────────────────────────────────


async def test_the_security_check_names_the_accounts_of_a_sign_in_not_in_use():
    for name in ("rita", "ravi"):
        await db_module.create_user(name, "hash", "salt", auth_provider="radius")
    gone = await db_module.create_user("rolf", "hash", "salt", auth_provider="radius")
    await db_module.update_user_admin(gone, disabled=True)
    await db_module.create_user("tess", "hash", "salt", auth_provider="tacacs")
    await db_module.create_user("lena", "hash", "salt")
    await db_module.create_user("lars", "hash", "salt", auth_provider="ldap")

    radius, tacacs = await admin_module._unused_sign_in_warnings(_config("ldap", ldap=True))
    assert radius.startswith("2 enabled account(s) belong to the RADIUS sign-in, which is not in use: ravi, rita.")
    assert "AI access tokens are refused" in radius
    assert "jobs, schedules and chat commands in their name do not run" in radius
    assert tacacs.startswith("1 enabled account(s) belong to the TACACS+ sign-in, which is not in use: tess.")

    assert await admin_module._unused_sign_in_warnings(_config("radius", radius=True, tacacs=True)) == [
        tacacs.replace("TACACS+", "LDAP").replace("tess", "lars"),
        tacacs,
    ]
