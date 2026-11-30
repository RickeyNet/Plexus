"""A fake python-ldap module for the LDAP sign-in and re-check tests: no
network, the directory answers through ``search_hook(base, filter)`` and
``bind_hook(dn, password)``."""

from __future__ import annotations

import netcontrol.routes.auth as auth


class FakeConn:
    def __init__(self, uri, module):
        self.uri = uri
        self.module = module
        self.options: dict = {}
        self.binds: list[tuple[str, str]] = []
        self.started_tls = False
        self.unbound = False
        self.protocol_version = None

    def set_option(self, key, value):
        self.options[key] = value

    def start_tls_s(self):
        self.started_tls = True

    def simple_bind_s(self, dn, password):
        self.binds.append((dn, password))
        if self.module.bind_hook:
            self.module.bind_hook(dn, password)

    def search_s(self, base, scope, flt, attrs=None):
        self.module.search_calls.append((base, scope, flt, list(attrs or [])))
        return self.module.search_hook(base, flt)

    def unbind_s(self):
        self.unbound = True


class FakeLdapModule:
    OPT_NETWORK_TIMEOUT = "network_timeout"
    OPT_TIMEOUT = "timeout"
    OPT_REFERRALS = "referrals"
    VERSION3 = 3
    OPT_X_TLS_NEVER = "tls_never"
    OPT_X_TLS_ALLOW = "tls_allow"
    OPT_X_TLS_TRY = "tls_try"
    OPT_X_TLS_DEMAND = "tls_demand"
    OPT_X_TLS_HARD = "tls_hard"
    OPT_X_TLS_REQUIRE_CERT = "tls_require_cert"
    OPT_X_TLS_CACERTFILE = "tls_cacertfile"
    OPT_X_TLS_NEWCTX = "tls_newctx"
    SCOPE_SUBTREE = 2
    SCOPE_BASE = 0

    class INVALID_CREDENTIALS(Exception):
        pass

    class SERVER_DOWN(Exception):
        pass

    class NO_SUCH_OBJECT(Exception):
        pass

    def __init__(self, search_hook=None, bind_hook=None):
        self.search_hook = search_hook or (lambda base, flt: [])
        self.bind_hook = bind_hook
        self.connections: list[FakeConn] = []
        # (base, scope, filter, attributes) of every search a FakeConn ran.
        self.search_calls: list[tuple] = []

    def initialize(self, uri):
        conn = FakeConn(uri, self)
        self.connections.append(conn)
        return conn


def install_fake_ldap(monkeypatch, fake):
    monkeypatch.setattr(auth, "LDAP_AVAILABLE", True)
    monkeypatch.setattr(auth, "python_ldap", fake)
    monkeypatch.setattr(auth, "_escape_filter_chars", lambda s: s)
    monkeypatch.setattr(auth, "_escape_dn_chars", lambda s: s)
