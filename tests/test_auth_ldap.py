"""LDAP provider tests: fallback matrix, role re-sync, and bind-flow guards.

Mirrors the RADIUS matrix in test_auth_radius.py, plus regression coverage for
the deep-review findings: directory role changes now re-sync on every login
(promotion AND demotion), ambiguous user searches fail closed, an empty
service-account password is refused (RFC 4513 unauthenticated bind), and the
custom group search merges with memberOf instead of being skipped by it.
"""

from __future__ import annotations

import netcontrol.app as app_module
import netcontrol.routes.auth as auth
import pytest
import routes.database as db_module

from ldap_fakes import FakeConn, FakeLdapModule, install_fake_ldap as _install_fake_ldap

# ── authenticate_login_identity fallback matrix ──────────────────────────────


def _ldap_auth_config(**overrides):
    ldap = {
        "enabled": True,
        "fallback_to_local": True,
        "fallback_on_reject": False,
    }
    ldap.update(overrides)
    return {"provider": "ldap", "ldap": ldap, "radius": {"enabled": False}}


@pytest.mark.asyncio
async def test_ldap_accept(monkeypatch):
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", _ldap_auth_config())

    async def fake_verify_ldap_user(username, password):
        return True, "accept", {"display_name": "LDAP User", "groups": []}

    async def fake_upsert_ldap_user(username, ldap_attrs):
        return {"id": 2, "username": username, "display_name": "LDAP User", "role": "user"}

    async def fake_verify_user(username, password):
        return None

    monkeypatch.setattr(app_module, "verify_ldap_user", fake_verify_ldap_user)
    monkeypatch.setattr(app_module, "upsert_ldap_user", fake_upsert_ldap_user)
    monkeypatch.setattr(app_module, "verify_user", fake_verify_user)

    user, source, error = await app_module.authenticate_login_identity("ldap-user", "pass")

    assert user is not None
    assert source == "ldap"
    assert error is None


@pytest.mark.asyncio
async def test_ldap_reject_no_fallback(monkeypatch):
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", _ldap_auth_config())

    async def fake_verify_ldap_user(username, password):
        return False, "reject", {}

    async def fake_verify_user(username, password):
        return {"id": 3, "username": username, "display_name": username, "role": "user"}

    monkeypatch.setattr(app_module, "verify_ldap_user", fake_verify_ldap_user)
    monkeypatch.setattr(app_module, "verify_user", fake_verify_user)

    user, source, error = await app_module.authenticate_login_identity("user", "bad")

    assert user is None
    assert source is None
    assert error == "Invalid username or password"


@pytest.mark.asyncio
async def test_ldap_error_with_local_fallback(monkeypatch):
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", _ldap_auth_config())

    async def fake_verify_ldap_user(username, password):
        return False, "error", {}

    async def fake_verify_user(username, password):
        return {"id": 4, "username": username, "display_name": username, "role": "user"}

    monkeypatch.setattr(app_module, "verify_ldap_user", fake_verify_ldap_user)
    monkeypatch.setattr(app_module, "verify_user", fake_verify_user)

    user, source, error = await app_module.authenticate_login_identity("fallback-user", "good")

    assert user is not None
    assert source == "local-fallback"
    assert error is None


@pytest.mark.asyncio
async def test_ldap_reject_with_override_fallback(monkeypatch):
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", _ldap_auth_config(fallback_on_reject=True))

    async def fake_verify_ldap_user(username, password):
        return False, "reject", {}

    async def fake_verify_user(username, password):
        return {"id": 5, "username": username, "display_name": username, "role": "user"}

    monkeypatch.setattr(app_module, "verify_ldap_user", fake_verify_ldap_user)
    monkeypatch.setattr(app_module, "verify_user", fake_verify_user)

    user, source, error = await app_module.authenticate_login_identity("fallback-reject", "good")

    assert user is not None
    assert source == "local-fallback"
    assert error is None


# ── Role re-sync / provenance ────────────────────────────────────────────────


async def _fresh_db():
    await db_module.init_db()


def _ldap_state_config(monkeypatch, **overrides):
    ldap = {
        "enabled": True,
        "server": "ldap.local",
        "admin_group_dn": "CN=Plexus Admins,OU=Groups,DC=corp,DC=local",
        "default_role": "user",
        "default_group_ids": [],
    }
    ldap.update(overrides)
    cfg = dict(app_module.state.AUTH_CONFIG_DEFAULTS)
    cfg["ldap"] = {**app_module.state.AUTH_CONFIG_DEFAULTS["ldap"], **ldap}
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", cfg)
    return cfg


_ADMIN_GROUPS = {"groups": ["CN=Plexus Admins,OU=Groups,DC=corp,DC=local"]}
_NO_GROUPS = {"groups": []}


@pytest.mark.asyncio
async def test_ldap_role_resyncs_on_every_login(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    user = await app_module.upsert_ldap_user("jdoe", _ADMIN_GROUPS)
    assert user["role"] == "admin"

    # Removed from the directory admin group -> demoted on next login.
    user = await app_module.upsert_ldap_user("jdoe", _NO_GROUPS)
    assert user["role"] == "user"

    # Re-added -> promoted again.
    user = await app_module.upsert_ldap_user("jdoe", _ADMIN_GROUPS)
    assert user["role"] == "admin"


@pytest.mark.asyncio
async def test_ldap_admin_group_dn_matches_spacing_and_case_variants(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    attrs = {"groups": ["cn=plexus admins, ou=groups, dc=corp, dc=local"]}
    user = await app_module.upsert_ldap_user("jdoe", attrs)
    assert user["role"] == "admin"


@pytest.mark.asyncio
async def test_ldap_refuses_local_admin_collision(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    await db_module.create_user("admin", "hash", "salt", role="admin")

    # Directory account named like the local admin, without admin mapping.
    user = await app_module.upsert_ldap_user("admin", _NO_GROUPS)
    assert user is None
    # The local account is untouched.
    local = await db_module.get_user_by_username("admin")
    assert local["role"] == "admin"
    assert (local.get("auth_provider") or "") == ""


@pytest.mark.asyncio
async def test_ldap_claims_preexisting_shadow_user_then_resyncs(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    # An existing LDAP-managed account (a local or unmanaged one is never
    # adopted: tests/test_external_account_adoption.py).
    await db_module.create_user("legacy", "hash", "salt", role="user", auth_provider="ldap")

    user = await app_module.upsert_ldap_user("legacy", _ADMIN_GROUPS)
    assert user["role"] == "admin"
    assert (await db_module.get_user_by_username("legacy"))["auth_provider"] == "ldap"


@pytest.mark.asyncio
async def test_ldap_display_name_refreshes(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    user = await app_module.upsert_ldap_user("jdoe", {"display_name": "Jo Doe", "groups": []})
    assert user["display_name"] == "Jo Doe"
    user = await app_module.upsert_ldap_user("jdoe", {"display_name": "Jo Doe-Smith", "groups": []})
    assert user["display_name"] == "Jo Doe-Smith"


@pytest.mark.asyncio
async def test_ldap_shadow_user_gets_default_access_groups(monkeypatch):
    await _fresh_db()
    group_id = await db_module.create_access_group("LDAP Operators", "Default LDAP access", ["dashboard"])
    _ldap_state_config(monkeypatch, default_group_ids=[group_id])

    user = await app_module.upsert_ldap_user("ldap-user", _NO_GROUPS)

    assert user is not None
    assert await db_module.get_user_group_ids(user["id"]) == [group_id]


@pytest.mark.asyncio
async def test_radius_never_resyncs_role(monkeypatch):
    # RADIUS asserts no role, so a manual promotion in the Plexus UI must
    # survive subsequent RADIUS logins.
    await _fresh_db()
    cfg = app_module._sanitize_auth_config(
        {"provider": "radius", "radius": {"enabled": True, "server": "r.local", "secret": "s"}}
    )
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", cfg)

    user = await app_module.upsert_radius_user("ops")
    assert user["role"] == "user"
    await db_module.update_user_admin(int(user["id"]), role="admin")

    user = await app_module.upsert_radius_user("ops")
    assert user["role"] == "admin"


@pytest.mark.asyncio
async def test_radius_refuses_local_admin_collision(monkeypatch):
    # A RADIUS identity named like a local admin must not sign in as that
    # admin: RADIUS asserts no role, so it can never grant admin.
    await _fresh_db()
    cfg = app_module._sanitize_auth_config(
        {"provider": "radius", "radius": {"enabled": True, "server": "r.local", "secret": "s"}}
    )
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", cfg)

    await db_module.create_user("admin", "hash", "salt", role="admin")

    assert await app_module.upsert_radius_user("admin") is None
    local = await db_module.get_user_by_username("admin")
    assert local["role"] == "admin"
    assert (local.get("auth_provider") or "") == ""


@pytest.mark.asyncio
async def test_radius_claims_preexisting_non_admin_without_default_groups(monkeypatch):
    # An existing non-admin account is adopted (stamped as radius-managed)
    # but default access groups go to newly created accounts only.
    await _fresh_db()
    group_id = await db_module.create_access_group("RADIUS Operators", "Default RADIUS access", ["dashboard"])
    cfg = app_module._sanitize_auth_config(
        {
            "provider": "radius",
            "radius": {"enabled": True, "server": "r.local", "secret": "s", "default_group_ids": [group_id]},
        }
    )
    monkeypatch.setattr(app_module.state, "AUTH_CONFIG", cfg)

    await db_module.create_user("legacy", "hash", "salt", role="user", auth_provider="radius")

    user = await app_module.upsert_radius_user("legacy")
    assert user is not None
    assert (await db_module.get_user_by_username("legacy"))["auth_provider"] == "radius"
    assert await db_module.get_user_group_ids(user["id"]) == []


# ── Sanitizer ────────────────────────────────────────────────────────────────


def test_sanitize_ldap_tls_and_role_fields():
    cfg = app_module._sanitize_auth_config(
        {
            "provider": "ldap",
            "ldap": {
                "use_starttls": 1,
                "tls_verify": "Allow",
                "ca_cert_file": " /etc/ssl/corp-ca.pem ",
                "default_role": "Admin",
                "default_group_ids": [3, "4", -1, "bad"],
            },
        }
    )["ldap"]
    assert cfg["use_starttls"] is True
    assert cfg["tls_verify"] == "allow"
    assert cfg["ca_cert_file"] == "/etc/ssl/corp-ca.pem"
    assert cfg["default_role"] == "admin"
    assert cfg["default_group_ids"] == [3, 4]


def test_sanitize_ldap_rejects_bogus_tls_and_role_values():
    cfg = app_module._sanitize_auth_config(
        {"provider": "ldap", "ldap": {"tls_verify": "yolo", "default_role": "operator"}}
    )["ldap"]
    assert cfg["tls_verify"] == "demand"
    assert cfg["default_role"] == "user"


# ── Outbound address guard on the directory servers ─────────────────────────


def test_ldap_and_radius_refuse_a_guarded_server_before_connecting(monkeypatch):
    import types

    opened: list = []
    monkeypatch.setattr(auth, "LDAP_AVAILABLE", True)
    monkeypatch.setattr(auth, "python_ldap", types.SimpleNamespace(initialize=lambda uri: opened.append(uri)))
    monkeypatch.setattr(auth, "PYRAD_AVAILABLE", True)
    monkeypatch.setattr(auth, "RadiusClient", lambda **kw: opened.append(kw))
    monkeypatch.setattr(auth, "RadiusDictionary", object)
    monkeypatch.setattr(auth, "radius_packet", object())
    ldap_cfg = {
        "server": "169.254.169.254",
        "user_dn_template": "CN={username},DC=example,DC=com",
        "allow_cleartext": True,
    }
    assert auth._ldap_authenticate_sync("jdoe", "pw", ldap_cfg) == (False, "error", {})
    radius_cfg = {"server": "169.254.169.254", "secret": "s"}
    assert auth._radius_authenticate_sync("jdoe", "pw", radius_cfg) == (False, "error")
    monkeypatch.setenv("APP_SSRF_BLOCK_PRIVATE", "true")
    assert auth._ldap_authenticate_sync("jdoe", "pw", {**ldap_cfg, "server": "10.0.0.8"})[1] == "error"
    assert auth._radius_authenticate_sync("jdoe", "pw", {**radius_cfg, "server": "10.0.0.8"})[1] == "error"
    assert opened == []


@pytest.mark.asyncio
async def test_auth_settings_save_refuses_a_guarded_directory_server():
    from fastapi import HTTPException
    from netcontrol.routes import admin

    old = {"radius": {"enabled": True, "server": "169.254.169.254"}, "ldap": {"enabled": False}}
    # An unchanged server is not checked again; a disabled block is not checked.
    await admin._refuse_guarded_auth_servers(old, {**old, "ldap": {"enabled": False, "server": "169.254.169.254"}})
    for block, label in (("radius", "RADIUS"), ("tacacs", "TACACS+"), ("ldap", "LDAP")):
        new = {block: {"enabled": True, "server": "169.254.169.254"}}
        with pytest.raises(HTTPException) as raised:
            await admin._refuse_guarded_auth_servers({}, new)
        assert raised.value.status_code == 400
        assert f"{label} server refused by the outbound address guard" in raised.value.detail
    await admin._refuse_guarded_auth_servers({}, {"ldap": {"enabled": True, "server": "dc1.example.com"}})


# ── DN / UPN helpers ─────────────────────────────────────────────────────────


def test_normalize_dn_spacing_case_and_escaped_commas():
    assert auth._normalize_dn("CN=Admins, OU=IT, DC=Corp, DC=Local") == "cn=admins,ou=it,dc=corp,dc=local"
    # An escaped comma inside a CN is not a component separator.
    assert auth._normalize_dn(r"CN=Doe\, Jane,OU=Users") == r"cn=doe\, jane,ou=users"


def test_upn_domain_from_base_dn():
    assert auth._upn_domain_from_base_dn("DC=corp,DC=local") == "corp.local"
    assert auth._upn_domain_from_base_dn("OU=Users, DC=corp, DC=example, DC=com") == "corp.example.com"
    assert auth._upn_domain_from_base_dn("OU=Users") == ""
    assert auth._upn_domain_from_base_dn("") == ""


# ── Sync bind flow (fake python_ldap) ────────────────────────────────────────


class WhoamiConn(FakeConn):
    """A server that answers the "Who am I?" operation."""

    def whoami_s(self):
        return self.module.whoami

    def search_s(self, base, scope, flt, attrs=None):
        self.module.searches.append((base, scope, flt))
        return self.module.search_hook(base, flt)


_SEARCH_CFG = {
    "server": "dc1.corp.local",
    "port": 389,
    "allow_cleartext": True,
    "bind_dn": "CN=svc,DC=corp,DC=local",
    "bind_password": "svc-pass",
    "base_dn": "DC=corp,DC=local",
    "user_search_filter": "(sAMAccountName={username})",
}


def _user_entry(dn="CN=jdoe,OU=Users,DC=corp,DC=local", groups=(b"CN=Team,DC=corp,DC=local",)):
    return (dn, {"displayName": [b"J Doe"], "mail": [b"jdoe@corp.local"], "memberOf": list(groups)})


def test_ambiguous_user_search_fails_closed(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [_user_entry(), _user_entry("CN=jdoe2,OU=X,DC=corp,DC=local")])
    _install_fake_ldap(monkeypatch, fake)

    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", dict(_SEARCH_CFG))

    assert (ok, status, attrs) == (False, "reject", {})
    # Only the service bind happened - the user's password never left Plexus.
    assert all(dn == _SEARCH_CFG["bind_dn"] for conn in fake.connections for dn, _ in conn.binds)


def test_empty_service_bind_password_is_refused(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [_user_entry()])
    _install_fake_ldap(monkeypatch, fake)

    cfg = {**_SEARCH_CFG, "bind_password": ""}
    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", cfg)

    assert (ok, status) == (False, "error")
    # No connection was even opened.
    assert fake.connections == []


def test_search_bind_happy_path_and_connection_cleanup(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [_user_entry()])
    _install_fake_ldap(monkeypatch, fake)

    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "user-pass", dict(_SEARCH_CFG))

    assert (ok, status) == (True, "accept")
    assert attrs["display_name"] == "J Doe"
    assert attrs["groups"] == ["CN=Team,DC=corp,DC=local"]
    # Service conn + user conn, both released.
    assert len(fake.connections) == 2
    assert all(conn.unbound for conn in fake.connections)
    assert fake.connections[1].binds == [("CN=jdoe,OU=Users,DC=corp,DC=local", "user-pass")]


def test_group_search_merges_with_memberof(monkeypatch):
    def search_hook(base, flt):
        if base == "OU=Groups,DC=corp,DC=local":
            return [("CN=Nested Admins,OU=Groups,DC=corp,DC=local", {})]
        return [_user_entry()]

    fake = FakeLdapModule(search_hook=search_hook)
    _install_fake_ldap(monkeypatch, fake)

    cfg = {
        **_SEARCH_CFG,
        "group_search_base": "OU=Groups,DC=corp,DC=local",
        "group_search_filter": "(member:1.2.840.113556.1.4.1941:={user_dn})",
    }
    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", cfg)

    assert (ok, status) == (True, "accept")
    # Direct memberOf groups AND the chased nested group are both present.
    assert attrs["groups"] == [
        "CN=Team,DC=corp,DC=local",
        "CN=Nested Admins,OU=Groups,DC=corp,DC=local",
    ]


def test_starttls_and_tls_options_applied(monkeypatch):
    fake = FakeLdapModule()
    _install_fake_ldap(monkeypatch, fake)

    cfg = {
        "server": "dc1.corp.local",
        "port": 389,
        "use_starttls": True,
        "tls_verify": "demand",
        "ca_cert_file": "/etc/ssl/corp-ca.pem",
        "user_dn_template": "CN={username},OU=Users,DC=corp,DC=local",
        "base_dn": "",
    }
    ok, status, _ = auth._ldap_authenticate_sync("jdoe", "pw", cfg)

    assert (ok, status) == (True, "accept")
    (conn,) = fake.connections
    assert conn.started_tls is True
    assert conn.uri == "ldap://dc1.corp.local:389"
    assert conn.options[FakeLdapModule.OPT_X_TLS_REQUIRE_CERT] == FakeLdapModule.OPT_X_TLS_DEMAND
    assert conn.options[FakeLdapModule.OPT_X_TLS_CACERTFILE] == "/etc/ssl/corp-ca.pem"
    assert FakeLdapModule.OPT_X_TLS_NEWCTX in conn.options


def test_upn_fallback_uses_dc_derived_domain(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [])
    _install_fake_ldap(monkeypatch, fake)

    cfg = {"server": "dc1.corp.local", "port": 389, "allow_cleartext": True, "base_dn": "OU=Users,DC=corp,DC=local"}
    ok, status, _ = auth._ldap_authenticate_sync("jdoe", "pw", cfg)

    assert (ok, status) == (True, "accept")
    assert fake.connections[0].binds[0][0] == "jdoe@corp.local"


def test_a_clear_text_connection_needs_the_opt_in(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [_user_entry()])
    _install_fake_ldap(monkeypatch, fake)

    refused = {**_SEARCH_CFG, "allow_cleartext": False}
    assert auth._ldap_authenticate_sync("jdoe", "user-pass", refused) == (False, "error", {})
    # Neither the bind password nor the user's left Plexus.
    assert fake.connections == []

    for tls in ({"use_ssl": True}, {"use_starttls": True}):
        ok, status, _ = auth._ldap_authenticate_sync("jdoe", "user-pass", {**refused, **tls})
        assert (ok, status) == (True, "accept")


def test_invalid_user_credentials_reject(monkeypatch):
    def bind_hook(dn, password):
        if dn != _SEARCH_CFG["bind_dn"]:
            raise FakeLdapModule.INVALID_CREDENTIALS()

    fake = FakeLdapModule(search_hook=lambda base, flt: [_user_entry()], bind_hook=bind_hook)
    _install_fake_ldap(monkeypatch, fake)

    ok, status, _ = auth._ldap_authenticate_sync("jdoe", "wrong", dict(_SEARCH_CFG))
    assert (ok, status) == (False, "reject")


# ── Direct bind: the entry read after the bind is the bound user's ───────────

_UPN_CFG = {
    "server": "ldap.example.com",
    "port": 389,
    "allow_cleartext": True,
    "base_dn": "OU=Users,DC=example,DC=com",
}


class WhoamiLdapModule(FakeLdapModule):
    def __init__(self, whoami, search_hook=None):
        super().__init__(search_hook=search_hook)
        self.whoami = whoami
        self.searches: list[tuple] = []

    def initialize(self, uri):
        conn = WhoamiConn(uri, self)
        self.connections.append(conn)
        return conn


def _account_entry(account: str, group: str = "CN=Team,DC=example,DC=com"):
    return (
        f"CN={account},OU=Users,DC=example,DC=com",
        {"displayName": [account.encode()], "sAMAccountName": [account.encode()], "memberOf": [group.encode()]},
    )


def test_direct_bind_refuses_an_ambiguous_attribute_lookup(monkeypatch):
    """Two entries match the filter after a direct bind: the first one's
    groups used to decide the role."""
    fake = FakeLdapModule(
        search_hook=lambda base, flt: [_account_entry("jdoe", "CN=Admins,DC=example,DC=com"), _account_entry("jdoe2")]
    )
    _install_fake_ldap(monkeypatch, fake)

    assert auth._ldap_authenticate_sync("jdoe", "pw", dict(_UPN_CFG)) == (False, "reject", {})


def test_direct_bind_refuses_an_entry_of_another_account(monkeypatch):
    """The server says the bind was as ``jdoe``; the filter matched the
    entry of ``admin`` (its attribute equals the typed name)."""
    fake = WhoamiLdapModule(
        "u:EXAMPLE\\jdoe", search_hook=lambda base, flt: [_account_entry("admin", "CN=Admins,DC=example,DC=com")]
    )
    _install_fake_ldap(monkeypatch, fake)

    assert auth._ldap_authenticate_sync("jdoe", "pw", dict(_UPN_CFG)) == (False, "reject", {})


def test_direct_bind_accepts_the_bound_accounts_entry(monkeypatch):
    fake = WhoamiLdapModule("u:EXAMPLE\\JDoe", search_hook=lambda base, flt: [_account_entry("jdoe")])
    _install_fake_ldap(monkeypatch, fake)

    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", dict(_UPN_CFG))

    assert (ok, status) == (True, "accept")
    assert attrs["groups"] == ["CN=Team,DC=example,DC=com"]


def test_direct_bind_reads_the_bound_dn_when_the_server_reports_one(monkeypatch):
    """A ``dn:`` answer is read directly (base scope): the search filter and
    the typed name choose nothing."""
    bound = "uid=jdoe,ou=people,dc=example,dc=com"
    fake = WhoamiLdapModule(f"dn:{bound}", search_hook=lambda base, flt: [_account_entry("jdoe")])
    _install_fake_ldap(monkeypatch, fake)

    cfg = {**_UPN_CFG, "user_dn_template": "uid={username},ou=people,dc=example,dc=com"}
    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", cfg)

    assert (ok, status) == (True, "accept")
    assert fake.searches == [(bound, FakeLdapModule.SCOPE_BASE, "(objectClass=*)")]
    assert attrs["display_name"] == "jdoe"


def test_without_a_whoami_answer_the_found_entry_must_accept_the_password(monkeypatch):
    """The server does not say who is bound, so the entry the filter found
    is tied to the sign-in by a bind as that entry with the same password."""
    fake = WhoamiLdapModule("", search_hook=lambda base, flt: [_account_entry("jdoe")])
    _install_fake_ldap(monkeypatch, fake)

    def refuse(self):
        raise RuntimeError("extended operation not supported")

    monkeypatch.setattr(WhoamiConn, "whoami_s", refuse)
    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", dict(_UPN_CFG))

    assert (ok, status) == (True, "accept")
    assert attrs["groups"] == ["CN=Team,DC=example,DC=com"]
    assert [conn.binds for conn in fake.connections] == [
        [("jdoe@example.com", "pw")],
        [("CN=jdoe,OU=Users,DC=example,DC=com", "pw")],
    ]
    assert all(conn.unbound for conn in fake.connections)


def test_without_a_whoami_answer_an_entry_of_another_account_is_refused(monkeypatch):
    """The bind was as ``jdoe``; the filter found the entry of ``admin`` (its
    attribute equals the typed name), whose password this is not."""
    admin_dn = "CN=admin,OU=Users,DC=example,DC=com"

    def bind_hook(dn, password):
        if dn == admin_dn:
            raise FakeLdapModule.INVALID_CREDENTIALS()

    fake = FakeLdapModule(
        search_hook=lambda base, flt: [_account_entry("admin", "CN=Admins,DC=example,DC=com")], bind_hook=bind_hook
    )
    _install_fake_ldap(monkeypatch, fake)

    assert auth._ldap_authenticate_sync("jdoe", "pw", dict(_UPN_CFG)) == (False, "reject", {})
    assert fake.connections[1].binds == [(admin_dn, "pw")]
    assert all(conn.unbound for conn in fake.connections)


@pytest.mark.parametrize("whoami", ["", "u:EXAMPLE\\jdoe"])
def test_a_bind_as_a_dn_reads_that_entry_whatever_the_filter_matches(monkeypatch, whoami):
    """A User DN Template binds as exactly one entry. That entry is read
    (base scope), with or without a "Who am I?" answer: the search filter
    would have found the entry of ``admin``."""
    bound = "uid=jdoe,ou=people,dc=example,dc=com"

    def search_hook(base, flt):
        return [_account_entry("jdoe")] if base == bound else [_account_entry("admin", "CN=Admins,DC=example,DC=com")]

    fake = WhoamiLdapModule(whoami, search_hook=search_hook)
    _install_fake_ldap(monkeypatch, fake)

    cfg = {**_UPN_CFG, "user_dn_template": "uid={username},ou=people,dc=example,dc=com"}
    ok, status, attrs = auth._ldap_authenticate_sync("jdoe", "pw", cfg)

    assert (ok, status) == (True, "accept")
    assert fake.searches == [(bound, FakeLdapModule.SCOPE_BASE, "(objectClass=*)")]
    assert attrs["groups"] == ["CN=Team,DC=example,DC=com"]
    assert len(fake.connections) == 1


@pytest.mark.parametrize("base_dn", [_UPN_CFG["base_dn"], "OU=Users", ""])
def test_a_name_the_directory_bound_as_another_account_is_refused(monkeypatch, base_dn):
    """Active Directory also binds a display name, or a logon name whose
    left half is not the account name. No entry ties such a sign-in to the
    person, so the typed name would name a second account for them."""
    fake = WhoamiLdapModule("u:EXAMPLE\\jdoe", search_hook=lambda base, flt: [])
    _install_fake_ldap(monkeypatch, fake)
    cfg = {**_UPN_CFG, "base_dn": base_dn}

    assert auth._ldap_authenticate_sync("jane.doe", "pw", cfg) == (False, "reject", {})
    # The account name, in any letter case, is the person's one name.
    ok, status, _ = auth._ldap_authenticate_sync("JDoe", "pw", cfg)
    assert (ok, status) == (True, "accept")
    if not base_dn:
        assert fake.searches == []


def test_an_entry_that_cannot_be_read_does_not_skip_the_name_check(monkeypatch):
    def search_hook(base, flt):
        raise RuntimeError("insufficient access")

    fake = WhoamiLdapModule("u:EXAMPLE\\jdoe", search_hook=search_hook)
    _install_fake_ldap(monkeypatch, fake)

    assert auth._ldap_authenticate_sync("jane.doe", "pw", dict(_UPN_CFG)) == (False, "reject", {})
    ok, status, _ = auth._ldap_authenticate_sync("jdoe", "pw", dict(_UPN_CFG))
    assert (ok, status) == (True, "accept")


def test_bind_names_that_are_distinguished_names():
    for name in ("CN=J Doe,OU=Users,DC=example,DC=com", "uid=jdoe,dc=example,dc=com", " cn = x", "2.5.4.3=x"):
        assert auth._ldap_is_dn(name), name
    for name in ("jdoe", "jdoe@example.com", "EXAMPLE\\jdoe", "J Doe", "=x", ""):
        assert not auth._ldap_is_dn(name), name


@pytest.mark.parametrize("name", ["jdoe@other.example.com", "OTHER\\jdoe", " jdoe", "jdoe "])
def test_upn_bind_refuses_a_name_that_is_not_a_plain_account_name(monkeypatch, name):
    fake = FakeLdapModule()
    _install_fake_ldap(monkeypatch, fake)

    assert auth._ldap_authenticate_sync(name, "pw", dict(_UPN_CFG)) == (False, "reject", {})
    # The password was not sent anywhere.
    assert all(not conn.binds for conn in fake.connections)


# ── the account name comes from the directory entry ──────────────────────────

_TWO_ATTRIBUTE_FILTER = "(|(sAMAccountName={username})(mail={username}))"


def _named_entry(**more):
    attrs = {"displayName": [b"J Doe"], "sAMAccountName": [b"jdoe"], "mail": [b"jdoe@example.com"], "memberOf": []}
    return ("CN=J Doe,OU=Users,DC=corp,DC=local", {**attrs, **more})


def test_account_name_is_read_from_the_username_attribute(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [_named_entry()])
    _install_fake_ldap(monkeypatch, fake)
    # Attribute names are not case sensitive in a directory.
    cfg = {**_SEARCH_CFG, "user_search_filter": _TWO_ATTRIBUTE_FILTER, "username_attribute": "samaccountname"}

    for typed in ("jdoe", "jdoe@example.com"):
        ok, status, attrs = auth._ldap_authenticate_sync(typed, "user-pass", cfg)
        assert (ok, status) == (True, "accept")
        assert attrs["account_name"] == "jdoe"

    # No attribute configured: the account keeps the name as typed.
    cfg["username_attribute"] = ""
    ok, _status, attrs = auth._ldap_authenticate_sync("jdoe@example.com", "user-pass", cfg)
    assert ok and attrs["account_name"] == ""


@pytest.mark.parametrize("value", [None, [b""], [b"jdoe\nadmin"], [b"j" * 151]])
def test_entry_without_a_usable_username_attribute_is_refused(monkeypatch, value):
    more = {} if value is None else {"uid": value}
    fake = FakeLdapModule(search_hook=lambda base, flt: [_named_entry(**more)])
    _install_fake_ldap(monkeypatch, fake)
    cfg = {**_SEARCH_CFG, "username_attribute": "uid"}

    assert auth._ldap_authenticate_sync("jdoe", "user-pass", cfg) == (False, "reject", {})


def test_user_search_asks_for_the_username_attribute():
    assert auth._ldap_user_attr_names({}) == auth._LDAP_USER_ATTRS
    assert auth._ldap_user_attr_names({"username_attribute": "SAMAccountName"}) == auth._LDAP_USER_ATTRS
    assert auth._ldap_user_attr_names({"username_attribute": "uid"}) == [*auth._LDAP_USER_ATTRS, "uid"]


@pytest.mark.asyncio
async def test_one_directory_person_is_one_account(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    first = await app_module.upsert_ldap_user("jdoe", {"account_name": "jdoe", **_NO_GROUPS})
    second = await app_module.upsert_ldap_user("jdoe@example.com", {"account_name": "jdoe", **_NO_GROUPS})
    assert second["id"] == first["id"] and second["username"] == "jdoe"
    assert await db_module.get_user_by_username("jdoe@example.com") is None

    # A sign-in that read no entry keeps the typed name.
    typed = await app_module.upsert_ldap_user("asmith", _NO_GROUPS)
    assert typed["username"] == "asmith"


def test_username_attribute_setting_is_an_attribute_name():
    def saved(value):
        return app_module.state._sanitize_auth_config({"ldap": {"username_attribute": value}})["ldap"][
            "username_attribute"
        ]

    assert saved(" sAMAccountName ") == "sAMAccountName"
    assert saved("uid") == "uid"
    assert saved("uid)(objectClass=*") == ""
    assert saved("") == ""


# ── the account is bound to the directory entry ──────────────────────────────

_GUID_A = bytes(range(16))
_ENTRY_A = "objectGUID:" + _GUID_A.hex()
_ENTRY_B = "objectGUID:" + bytes(range(16, 32)).hex()


async def _bound_entry(username: str) -> str:
    return (await db_module.get_user_by_username(username))["external_id"] or ""


@pytest.fixture
def audits(monkeypatch):
    events: list[tuple[str, str, str]] = []

    async def fake_audit(category, action, user="", detail="", correlation_id=""):
        events.append((action, user, detail))

    monkeypatch.setattr(auth, "_audit", fake_audit)
    return events


def test_the_entry_identifier_is_read_from_either_directory_kind():
    assert auth._ldap_entry_id({"objectGUID": [_GUID_A]}) == _ENTRY_A
    # Attribute names are not case sensitive, and a UUID is compared in one case.
    uuid = "6F9619FF-8B86-D011-B42D-00C04FC964FF"
    assert auth._ldap_entry_id({"entryuuid": [uuid.encode()]}) == "entryUUID:" + uuid.lower()
    assert auth._ldap_entry_id({"objectGUID": [b""], "entryUUID": []}) == ""
    assert auth._ldap_entry_id({}) == ""
    assert set(auth._LDAP_ENTRY_ID_ATTRS) <= set(auth._ldap_user_attr_names({}))


def test_a_sign_in_reports_the_entry_it_read(monkeypatch):
    fake = FakeLdapModule(search_hook=lambda base, flt: [_named_entry(objectGUID=[_GUID_A])])
    _install_fake_ldap(monkeypatch, fake)

    ok, _status, attrs = auth._ldap_authenticate_sync("jdoe", "user-pass", dict(_SEARCH_CFG))
    assert ok and attrs["entry_id"] == _ENTRY_A

    fake = FakeLdapModule(search_hook=lambda base, flt: [_named_entry()])
    _install_fake_ldap(monkeypatch, fake)
    ok, _status, attrs = auth._ldap_authenticate_sync("jdoe", "user-pass", dict(_SEARCH_CFG))
    assert ok and attrs["entry_id"] == ""


@pytest.mark.asyncio
async def test_a_reused_login_name_does_not_reach_the_previous_persons_account(monkeypatch, audits):
    await _fresh_db()
    _ldap_state_config(monkeypatch)

    first = await app_module.upsert_ldap_user("jdoe", {"entry_id": _ENTRY_A, "display_name": "Jo Doe", **_NO_GROUPS})
    assert await _bound_entry("jdoe") == _ENTRY_A
    again = await app_module.upsert_ldap_user("JDOE", {"entry_id": _ENTRY_A, "display_name": "Jo Doe", **_NO_GROUPS})
    assert again["id"] == first["id"]

    # The directory gave the name to a new entry, which is in the admin group.
    other = {"entry_id": _ENTRY_B, "display_name": "Jay Doe", **_ADMIN_GROUPS}
    assert await app_module.upsert_ldap_user("jdoe", other) is None
    stored = await db_module.get_user_by_username("jdoe")
    assert (stored["role"], stored["display_name"], stored["external_id"]) == ("user", "Jo Doe", _ENTRY_A)
    ((action, user, detail),) = audits
    assert (action, user) == ("login.adopt_refused", "jdoe")
    assert "directory entry does not match the bound entry" in detail


@pytest.mark.asyncio
async def test_an_account_from_before_is_bound_at_its_next_sign_in(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)
    await db_module.create_user("legacy", "hash", "salt", role="user", auth_provider="ldap")

    # A sign-in that reads no identifier is let in and binds nothing.
    assert await app_module.upsert_ldap_user("legacy", _NO_GROUPS) is not None
    assert await _bound_entry("legacy") == ""

    assert await app_module.upsert_ldap_user("legacy", {"entry_id": _ENTRY_A, **_NO_GROUPS}) is not None
    assert await _bound_entry("legacy") == _ENTRY_A
    # Without an identifier there is nothing to compare; the binding stays.
    assert await app_module.upsert_ldap_user("legacy", _NO_GROUPS) is not None
    assert await _bound_entry("legacy") == _ENTRY_A


@pytest.mark.asyncio
async def test_a_disabled_account_is_not_bound(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)
    user_id = await db_module.create_user("gone", "hash", "salt", role="user", auth_provider="ldap")
    await db_module.update_user_admin(user_id, disabled=True)

    user = await app_module.upsert_ldap_user("gone", {"entry_id": _ENTRY_A, **_NO_GROUPS})
    assert user["disabled"]
    assert await _bound_entry("gone") == ""


# ── the directory entry finds the account ────────────────────────────────────


@pytest.mark.asyncio
async def test_a_person_renamed_in_the_directory_keeps_their_account(monkeypatch, audits):
    await _fresh_db()
    _ldap_state_config(monkeypatch)
    first = await app_module.upsert_ldap_user("jdoe", {"entry_id": _ENTRY_A, **_NO_GROUPS})

    # The same entry under a new login name, now in the admin group.
    again = await app_module.upsert_ldap_user("jroe", {"entry_id": _ENTRY_A, **_ADMIN_GROUPS})

    assert (again["id"], again["username"], again["role"]) == (first["id"], "jdoe", "admin")
    assert await db_module.get_user_by_username("jroe") is None
    ((action, user, detail),) = audits
    assert (action, user) == ("login.ldap_username_changed", "jdoe")
    assert detail == "source=ldap name at the provider='jroe' account='jdoe'"


@pytest.mark.asyncio
async def test_another_form_of_the_name_is_no_way_around_a_disabled_account(monkeypatch):
    await _fresh_db()
    _ldap_state_config(monkeypatch)
    first = await app_module.upsert_ldap_user("jdoe", {"entry_id": _ENTRY_A, **_NO_GROUPS})
    await db_module.update_user_admin(int(first["id"]), disabled=True)

    # A search filter that accepts several forms of a name: the entry is the same.
    user = await app_module.upsert_ldap_user("jdoe@example.com", {"entry_id": _ENTRY_A, **_ADMIN_GROUPS})

    assert user["id"] == first["id"] and user["disabled"] and user["role"] == "user"
    assert await db_module.get_user_by_username("jdoe@example.com") is None


@pytest.mark.asyncio
async def test_several_accounts_bound_to_one_entry(monkeypatch, audits):
    """Accounts from before the entry found the account: one per form of
    the name. The form typed picks its own; an unknown form is refused."""
    await _fresh_db()
    _ldap_state_config(monkeypatch)
    ids = {}
    for name in ("jdoe", "jdoe@example.com"):
        ids[name] = await db_module.create_user(name, "hash", "salt", auth_provider="ldap")
        await db_module.set_user_external_id(ids[name], _ENTRY_A)

    user = await app_module.upsert_ldap_user("JDOE@example.com", {"entry_id": _ENTRY_A, **_NO_GROUPS})
    assert user["id"] == ids["jdoe@example.com"] and audits == []

    assert await app_module.upsert_ldap_user("jroe", {"entry_id": _ENTRY_A, **_NO_GROUPS}) is None
    assert await db_module.get_user_by_username("jroe") is None
    ((action, user, detail),) = audits
    assert (action, user) == ("login.adopt_refused", "jroe")
    assert "several accounts are bound to this directory entry" in detail
