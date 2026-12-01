from __future__ import annotations

import json

import netcontrol.app as app_module
import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def token_protected_client(monkeypatch):
    """Create a real FastAPI test client with API token requirement enabled."""

    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "true")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "week6-secret-token")

    with TestClient(app_module.app) as client:
        yield client


def test_protected_endpoint_rejects_missing_token(token_protected_client):
    response = token_protected_client.get("/api/admin/capabilities")
    assert response.status_code == 401
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "http_error"
    assert "invalid API token" in payload["error"]["message"]


def test_protected_endpoint_rejects_invalid_token(token_protected_client):
    response = token_protected_client.get(
        "/api/admin/capabilities",
        headers={"X-API-Token": "wrong-token"},
    )
    assert response.status_code == 401
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "http_error"


def test_protected_endpoint_accepts_x_api_token(token_protected_client):
    response = token_protected_client.get(
        "/api/admin/capabilities",
        headers={"X-API-Token": "week6-secret-token"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert "feature_flags" in payload
    assert "auth_providers" in payload


def test_protected_endpoint_accepts_bearer_token(token_protected_client):
    response = token_protected_client.get(
        "/api/admin/capabilities",
        headers={"Authorization": "Bearer week6-secret-token"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert "feature_flags" in payload


TOKEN = {"X-API-Token": "week6-secret-token"}


def test_api_token_reaches_the_credential_routes(token_protected_client):
    """The token is no user: it lists every credential, and what it creates
    has no owner."""
    created = token_protected_client.post(
        "/api/credentials",
        json={"name": "token-made", "username": "svc-example", "password": "example-pass"},
        headers=TOKEN,
    )
    assert created.status_code == 201, created.text
    cred_id = created.json()["id"]
    listed = token_protected_client.get("/api/credentials", headers=TOKEN)
    assert listed.status_code == 200, listed.text
    (row,) = [c for c in listed.json() if c["id"] == cred_id]
    assert row.get("owner_id") is None
    assert token_protected_client.delete(f"/api/credentials/{cred_id}", headers=TOKEN).status_code == 200


def test_api_token_is_an_admin_for_service_credentials_and_secret_variables(token_protected_client):
    assert token_protected_client.get("/api/credentials/service", headers=TOKEN).status_code == 200
    assert token_protected_client.get("/api/credentials/secrets-providers", headers=TOKEN).status_code == 200
    assert token_protected_client.get("/api/secret-variables", headers=TOKEN).status_code == 200


def test_credential_routes_refuse_a_request_without_the_token(token_protected_client):
    assert token_protected_client.get("/api/credentials").status_code == 401
    assert token_protected_client.get("/api/credentials/service").status_code == 401
    assert token_protected_client.get("/api/secret-variables").status_code == 401


def test_token_requirement_overrides_valid_session_cookie(token_protected_client):
    session_token = app_module.create_session_token("admin", 1)
    response = token_protected_client.get(
        "/api/admin/capabilities",
        cookies={"session": session_token},
    )
    assert response.status_code == 401
    assert "invalid API token" in response.json()["error"]["message"]


def test_public_health_endpoint_remains_accessible_without_token(token_protected_client):
    response = token_protected_client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["status"] == "healthy"


def test_health_details_need_the_api_token(token_protected_client):
    anonymous = token_protected_client.get("/api/health")
    assert anonymous.status_code == 200
    assert anonymous.json() == {"ok": True, "status": "healthy"}
    assert token_protected_client.get("/api/health?probe=live").json() == {"ok": True, "status": "healthy"}
    full = token_protected_client.get("/api/health", headers={"X-API-Token": "week6-secret-token"}).json()
    assert full["ok"] is True and full["db"] == "ok"
    assert "metrics" in full and "uptime_seconds" in full
    # With the token required, a session cookie alone does not unlock them.
    cookie = {"session": app_module.create_session_token("admin", 1)}
    assert set(token_protected_client.get("/api/health", cookies=cookie).json()) == {"ok", "status"}


def test_version_sha_needs_the_api_token(token_protected_client):
    from netcontrol.version import APP_VERSION

    assert token_protected_client.get("/api/version").json() == {"version": APP_VERSION}
    wrong = token_protected_client.get("/api/version", headers={"X-API-Token": "wrong-token"})
    assert wrong.json() == {"version": APP_VERSION}
    full = token_protected_client.get("/api/version", headers={"Authorization": "Bearer week6-secret-token"})
    assert set(full.json()) == {"version", "git_sha"}


def test_degraded_health_keeps_503_without_the_details(token_protected_client, monkeypatch):
    async def _down(*args, **kwargs):
        raise ConnectionRefusedError("database down")

    monkeypatch.setattr(app_module.db, "get_db", _down)
    anonymous = token_protected_client.get("/api/health")
    assert anonymous.status_code == 503
    assert anonymous.json() == {"ok": False, "status": "degraded"}
    full = token_protected_client.get("/api/health", headers={"X-API-Token": "week6-secret-token"})
    assert full.status_code == 503
    assert full.json()["db"] == "error: ConnectionRefusedError"


def test_health_callers_share_one_database_probe(token_protected_client, monkeypatch):
    """Anonymous callers cannot make the app open a connection per request."""
    from netcontrol.routes import state

    real_probe = app_module._db_probe
    probes = []

    async def _counted():
        probes.append(1)
        await real_probe()

    monkeypatch.setattr(app_module, "_db_probe", _counted)
    # Longer than these calls can take on a slow runner.
    monkeypatch.setattr(app_module, "_HEALTH_PROBE_TTL_SECONDS", 600.0)
    for _ in range(5):
        assert token_protected_client.get("/api/health").json() == {"ok": True, "status": "healthy"}
    assert len(probes) == 1
    # Past the window the next caller probes again, and a failure is shared too.
    state.HEALTH_PROBE["expires"] = 0.0

    async def _down():
        probes.append(1)
        raise ConnectionRefusedError("database down")

    monkeypatch.setattr(app_module, "_db_probe", _down)
    for _ in range(3):
        assert token_protected_client.get("/api/health").status_code == 503
    assert len(probes) == 2
    # Liveness never touches the database.
    assert token_protected_client.get("/api/health?probe=live").status_code == 200
    assert len(probes) == 2


@pytest.mark.asyncio
async def test_a_health_caller_does_not_wait_for_a_running_probe(monkeypatch):
    """While one probe runs, other callers get the result before it and open
    no connection: not ready before the first probe has answered."""
    import asyncio

    from netcontrol.routes import state

    started = asyncio.Event()
    release = asyncio.Event()
    probes = []

    class _Conn:
        async def execute(self, _sql):
            return self

        async def fetchone(self):
            return (1,)

        async def close(self):
            return None

    async def _slow(*args, **kwargs):
        probes.append(1)
        started.set()
        await release.wait()
        return _Conn()

    monkeypatch.setattr(app_module.db, "get_db", _slow)
    first = asyncio.create_task(app_module._db_probe_error())
    await started.wait()
    assert await app_module._db_probe_error() == "NotProbed"
    release.set()
    assert await first is None
    assert await app_module._db_probe_error() is None
    assert len(probes) == 1
    assert state.HEALTH_PROBE["error"] is None


@pytest.fixture
def session_client(monkeypatch, request):
    """A client of the app in its usual mode (sessions, no token required)."""
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")
    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    return client


def test_health_and_version_details_need_a_session(session_client):
    assert session_client.get("/api/health").json() == {"ok": True, "status": "healthy"}
    assert set(session_client.get("/api/version").json()) == {"version"}
    # A forged or stale cookie is not a session.
    session_client.cookies.set("session", "not-a-valid-session")
    assert set(session_client.get("/api/health").json()) == {"ok", "status"}
    session_client.cookies.clear()

    resp = session_client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert resp.status_code == 200, resp.text
    health = session_client.get("/api/health").json()
    assert {"metrics", "uptime_seconds", "db"} <= set(health)
    assert set(session_client.get("/api/version").json()) == {"version", "git_sha"}


def test_version_tells_a_session_about_a_running_update(session_client, monkeypatch, tmp_path):
    """Every open page asks ``/api/version`` whether a restart is coming."""
    monkeypatch.setenv("PLEXUS_UPDATES_DIR", str(tmp_path))
    monkeypatch.setenv("PLEXUS_UPDATE_STATUS_DIR", str(tmp_path / "no-status-dir"))
    queued = {"id": "x", "action": "upgrade", "target_version": "v9.9.9"}
    (tmp_path / "request.json").write_text(json.dumps(queued), encoding="utf-8")

    # Not without a session: that an update runs is not public.
    assert set(session_client.get("/api/version").json()) == {"version"}
    resp = session_client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    assert resp.status_code == 200, resp.text
    assert session_client.get("/api/version").json()["update"] == {"action": "upgrade", "target_version": "v9.9.9"}

    (tmp_path / "request.json").unlink()
    assert set(session_client.get("/api/version").json()) == {"version", "git_sha"}


def test_startup_validation_fails_when_required_token_missing(monkeypatch):
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "true")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    with pytest.raises(RuntimeError, match="APP_REQUIRE_API_TOKEN"):
        app_module._validate_startup_config()


def test_startup_validation_passes_when_required_token_present(monkeypatch):
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "true")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "configured-token")

    app_module._validate_startup_config()


@pytest.fixture(autouse=True)
def clear_require_api_token_env(monkeypatch):
    """Prevent env leakage between token tests and the rest of the suite."""
    yield
    monkeypatch.delenv("APP_REQUIRE_API_TOKEN", raising=False)
