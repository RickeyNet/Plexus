"""Application checks: Home Assistant and Jellyfin read over their own API
(netcontrol/integrations/apps, the ``app`` probe type of
netcontrol/synthetic_probes.py, the software tracker and its GitHub
advisory sync, docs/app-monitoring.md).

* checks     - every request through an ``httpx.MockTransport`` answering
               the invented payloads of ``netcontrol.integrations.apps.sample``
               (shaped as the projects' documentation defines them): the
               facts read, the header forms, down verdicts, and that no
               credential or body reaches the result
* validation - the ``app`` type, its options, the base URL, the credential
* tracker    - tracked devices and the update available of a probe's facts
* advisories - the faithful range mapping, the products, the GitHub
               listing (pagination, refusal) and the sync with withdrawal
* API        - the write-only credential (stored encrypted, the reuse rule,
               required for Home Assistant), test with a stored credential,
               a run storing facts and feeding the software tracker
* migration  - 0173 is idempotent

No test sends network traffic. Invented names and documentation
addresses only.
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import synthetic_probes as sp
from netcontrol.integrations import apps
from netcontrol.integrations.apps import advisories as ghsa, sample
from netcontrol.integrations.apps.base import JSON_MAX_BYTES, AppContext, clean_version, parse_json, read_object
from netcontrol.integrations.software.versions import compare_versions, version_matches
from netcontrol.routes import software_ghsa, synthetic_probes as probe_routes, topology_availability

from mcp_helpers import admin_client

HA_URL = "https://ha.example.com:8123"
JF_URL = "http://media.example.com:8096"


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def _ignore(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _ignore)
    monkeypatch.setattr(topology_availability.notification_channels, "on_alert_created", _ignore)


def _json(data, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=json.dumps(data).encode(), headers={"content-type": "application/json"})


def ha_handler(seen: list[httpx.Request], *, states: dict | None = None, config: dict | None = None, root=None):
    states = sample.HA_STATES if states is None else states

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if request.headers.get("authorization") != f"Bearer {sample.HA_TOKEN}":
            return httpx.Response(401, text="401: Unauthorized")
        if path == "/api/":
            return _json(sample.HA_API_ROOT) if root is None else root
        if path == "/api/config":
            return _json(sample.HA_CONFIG if config is None else config)
        if path.startswith("/api/states/"):
            entity = path.rsplit("/", 1)[1]
            return _json(states[entity]) if entity in states else _json({"message": "Entity not found."}, 404)
        return httpx.Response(404)

    return handler


def jf_handler(seen: list[httpx.Request], *, health: int = 200, info: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        authorized = request.headers.get("authorization") == f'MediaBrowser Token="{sample.JELLYFIN_API_KEY}"'
        if path == "/health":
            return httpx.Response(health, text="Healthy")
        if path == "/System/Info/Public":
            return _json(sample.JELLYFIN_PUBLIC_INFO)
        if path == "/System/Info":
            return _json(info or sample.JELLYFIN_SYSTEM_INFO) if authorized else httpx.Response(401)
        if path == "/Sessions":
            return _json(sample.JELLYFIN_SESSIONS) if authorized else httpx.Response(401)
        return httpx.Response(404)

    return handler


def _probe(app: str, target: str, credential: str | None, **options) -> dict:
    return {
        "probe_type": "app",
        "target": target,
        "timeout_seconds": 5,
        "options": {"app": app, **options},
        "credential": credential,
    }


# ── Checks: Home Assistant ───────────────────────────────────────────────────


async def test_home_assistant_os_install():
    seen: list[httpx.Request] = []
    result = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN), transport=httpx.MockTransport(ha_handler(seen))
    )
    assert result["status"] == "up" and result["detail"] == "Home Assistant 2026.11.3"
    assert result["latency_ms"] is not None
    facts = result["app"]
    assert facts["app"] == "home_assistant" and facts["version"] == "2026.11.3"
    assert facts["update_available"] is True
    by_key = {c["key"]: c for c in facts["components"]}
    assert by_key["core"] == {
        "key": "core",
        "label": "Home Assistant Core",
        "installed": "2026.11.3",
        "latest": "2026.12.0",
        "update_available": True,
        "skipped": "",
    }
    assert by_key["os"]["installed"] == "16.3" and by_key["os"]["update_available"] is False
    assert by_key["supervisor"]["latest"] == "2026.11.2"
    assert {"label": "Install type", "value": "Home Assistant OS"} in facts["facts"]
    assert {"label": "State", "value": "RUNNING"} in facts["facts"]
    # Only the documented paths, one entity at a time; never the whole state list.
    assert [r.url.path for r in seen] == [
        "/api/",
        "/api/config",
        "/api/states/update.home_assistant_core_update",
        "/api/states/update.home_assistant_operating_system_update",
        "/api/states/update.home_assistant_supervisor_update",
    ]
    assert all(r.method == "GET" and r.headers["user-agent"].startswith("Plexus-Probe") for r in seen)
    assert sample.HA_TOKEN not in json.dumps(result, default=str)
    assert "Example Home" not in json.dumps(result, default=str)  # nothing of the body but the fields read


async def test_home_assistant_container_install_has_no_update_entities():
    seen: list[httpx.Request] = []
    result = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN),
        transport=httpx.MockTransport(ha_handler(seen, states={})),
    )
    facts = result["app"]
    assert result["status"] == "up" and facts["update_available"] is None and facts["warnings"] == []
    assert facts["components"] == [
        {
            "key": "core",
            "label": "Home Assistant Core",
            "installed": "2026.11.3",
            "latest": "",
            "update_available": None,
            "skipped": "",
        }
    ]
    assert {"label": "Install type", "value": "No Supervisor (Container or Core install)"} in facts["facts"]


async def test_home_assistant_skipped_update_is_not_offered():
    states = {
        "update.home_assistant_core_update": sample.ha_update_entity(
            "update.home_assistant_core_update", "Home Assistant Core", "2026.11.3", "2026.12.0", skipped="2026.12.0"
        )
    }
    result = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN),
        transport=httpx.MockTransport(ha_handler([], states=states)),
    )
    core = result["app"]["components"][0]
    assert core["update_available"] is False and core["skipped"] == "2026.12.0"


async def test_home_assistant_down_verdicts():
    refused = await sp.check_app(
        _probe("home_assistant", HA_URL, "wrong-token-value"), transport=httpx.MockTransport(ha_handler([]))
    )
    assert refused["status"] == "down" and refused["detail"] == "the access token was refused (HTTP 401)"
    assert refused["app"] is None and "wrong-token-value" not in json.dumps(refused, default=str)
    stopping = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN),
        transport=httpx.MockTransport(ha_handler([], config={**sample.HA_CONFIG, "state": "STOPPING"})),
    )
    assert stopping["status"] == "down" and stopping["detail"] == "Home Assistant state STOPPING"
    assert stopping["app"]["version"] == "2026.11.3"
    not_ha = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN),
        transport=httpx.MockTransport(ha_handler([], root=httpx.Response(200, text="<html>login</html>"))),
    )
    assert not_ha["status"] == "down" and "not a Home Assistant API answer" in not_ha["detail"]
    no_token = await sp.check_app(_probe("home_assistant", HA_URL, ""), transport=httpx.MockTransport(ha_handler([])))
    assert no_token["status"] == "down" and no_token["detail"] == "no long-lived access token is set"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"[Errno 111] Connection refused {sample.HA_TOKEN}")

    failed = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN), transport=httpx.MockTransport(refuse)
    )
    assert failed["status"] == "down" and failed["detail"] == "connection refused"


async def test_home_assistant_untrusted_bodies(monkeypatch):
    big_config = {**sample.HA_CONFIG, "padding": "x" * (300 * 1024)}
    weird = {**sample.HA_STATES}
    weird["update.home_assistant_core_update"] = {
        "entity_id": "update.home_assistant_core_update",
        "state": "on",
        "attributes": {"installed_version": "<script>", "latest_version": ["2026.12.0"]},
    }
    result = await sp.check_app(
        _probe("home_assistant", HA_URL, sample.HA_TOKEN),
        transport=httpx.MockTransport(ha_handler([], config=big_config, states=weird)),
    )
    facts = result["app"]
    assert result["status"] == "up" and facts["version"] == ""
    assert any("configuration not read: answer too large" in w for w in facts["warnings"])
    core = next(c for c in facts["components"] if c["key"] == "core")
    assert core["installed"] == "" and core["latest"] == "" and core["update_available"] is True


# ── Checks: Jellyfin ─────────────────────────────────────────────────────────


async def test_jellyfin_without_an_api_key():
    seen: list[httpx.Request] = []
    result = await sp.check_app(_probe("jellyfin", JF_URL, ""), transport=httpx.MockTransport(jf_handler(seen)))
    assert result["status"] == "up" and result["detail"] == "Jellyfin 10.11.10"
    assert [r.url.path for r in seen] == ["/health", "/System/Info/Public"]
    assert all("authorization" not in r.headers for r in seen)
    facts = result["app"]
    assert facts["components"][0]["installed"] == "10.11.10" and facts["update_available"] is None
    assert {"label": "Startup wizard completed", "value": "yes"} in facts["facts"]
    assert facts["warnings"] == ["No API key: the pending restart and the active sessions are not read"]
    assert "media-example" not in json.dumps(result)  # the server name is not read


async def test_jellyfin_with_an_api_key():
    seen: list[httpx.Request] = []
    result = await sp.check_app(
        _probe("jellyfin", JF_URL, sample.JELLYFIN_API_KEY), transport=httpx.MockTransport(jf_handler(seen))
    )
    assert [r.url.path for r in seen] == ["/health", "/System/Info/Public", "/System/Info", "/Sessions"]
    assert seen[3].url.params["activeWithinSeconds"] == "600"
    assert "authorization" not in seen[0].headers and "authorization" not in seen[1].headers
    facts = {f["label"]: f["value"] for f in result["app"]["facts"]}
    assert facts["Restart pending"] == "yes" and facts["Shutting down"] == "no"
    assert facts["Active sessions (10 min)"] == "2"
    assert "viewer-a" not in json.dumps(result)
    shutting = await sp.check_app(
        _probe("jellyfin", JF_URL, sample.JELLYFIN_API_KEY),
        transport=httpx.MockTransport(jf_handler([], info={**sample.JELLYFIN_SYSTEM_INFO, "IsShuttingDown": True})),
    )
    assert shutting["status"] == "down" and shutting["detail"] == "Jellyfin is shutting down"
    refused = await sp.check_app(
        _probe("jellyfin", JF_URL, "another-key"), transport=httpx.MockTransport(jf_handler([]))
    )
    assert refused["status"] == "up"
    assert any("API key was refused (HTTP 401)" in w for w in refused["app"]["warnings"])
    starting = await sp.check_app(
        _probe("jellyfin", JF_URL, ""), transport=httpx.MockTransport(jf_handler([], health=503))
    )
    assert starting["status"] == "down" and starting["detail"] == "HTTP 503 (starting or unavailable)"


def test_auth_header_forms():
    assert apps.APPS["home_assistant"].auth_headers("abc") == {"Authorization": "Bearer abc"}
    assert apps.APPS["jellyfin"].auth_headers("a b") == {"Authorization": 'MediaBrowser Token="a%20b"'}


def test_base_helpers():
    assert clean_version("2026.11.3") == "2026.11.3" and clean_version("v<1>") == "" and clean_version(True) == ""
    assert parse_json(httpx.Response(200, text="not json")) is None
    assert parse_json(httpx.Response(200, text='"text"')) is None
    ctx = AppContext(base_url="https://a.example.com/", credential="secret-1")
    assert ctx.url("/api/") == "https://a.example.com/api/"
    assert ctx.clean("line\nbreak secret-1") == "linebreak [redacted]"
    assert ctx.clean({"a": 1}) == ""
    for _ in range(12):
        ctx.warn("w")
    assert len(ctx.warnings) == 10


async def test_read_object_warns_and_never_raises():
    """The optional read the application modules share: every failure is a
    warning and ``None``; a status in ``absent`` is ``None`` without one."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/slow":
            raise httpx.ReadTimeout("slow")
        if path == "/big":
            return httpx.Response(200, content=b"x" * (JSON_MAX_BYTES + 1))
        if path == "/list":
            return _json([1])
        status = {"/absent": 404, "/refused": 401, "/broken": 500}.get(path, 200)
        return _json({"ok": True}, status)

    ctx = AppContext(base_url=HA_URL, transport=httpx.MockTransport(handler))
    assert await read_object(ctx, "/fine", "thing") == {"ok": True}
    assert await read_object(ctx, "/absent", "thing", absent=(404,)) is None
    assert ctx.warnings == []
    for path, refused in (
        ("/refused", "the key was refused"),
        ("/refused", ""),
        ("/broken", ""),
        ("/list", ""),
        ("/slow", ""),
        ("/big", ""),
    ):
        assert await read_object(ctx, path, "thing", refused=refused) is None
    assert ctx.warnings == [
        "thing not read: the key was refused (HTTP 401)",
        "thing not read (HTTP 401)",
        "thing not read (HTTP 500)",
        "thing not read: the answer is not a JSON object",
        "thing not read: timeout",
        "thing not read: answer too large",
    ]
    spent = AppContext(base_url=HA_URL, budget_s=0.0, transport=httpx.MockTransport(handler))
    assert await read_object(spent, "/fine", "thing") is None
    assert spent.warnings == ["thing not read: the check's time is used up"]


async def test_run_check_routes_app_probes_and_has_a_wider_limit(monkeypatch):
    probe = _probe("home_assistant", HA_URL, sample.HA_TOKEN)
    assert sp.hard_limit_seconds(probe) == 11.0
    assert sp.hard_limit_seconds({"probe_type": "http", "timeout_seconds": 5}) == 6.0
    meta = await sp.run_check(_probe("jellyfin", "http://169.254.169.254", ""))
    assert meta["status"] == "down" and meta["detail"].startswith("refused by the outbound address guard")
    sealed = {**probe, "credential": None, "credential_enc": "not-a-ciphertext"}
    broken = await sp.run_check(sealed)
    assert broken["detail"] == "the stored credential cannot be decrypted: enter it again"


# ── Validation ───────────────────────────────────────────────────────────────


def test_validate_app_probes():
    out = sp.validate_probe(
        {"name": "Home", "probe_type": "app", "target": HA_URL + "/", "options": {"app": "home_assistant"}}
    )
    assert out["target"] == HA_URL and out["options"] == {"app": "home_assistant"} and out["port"] is None
    assert sp.effective_options(out) == {"app": "home_assistant", "verify_tls": True, "cert_warn_days": 21}
    for body, reason in (
        ({"target": HA_URL}, "options.app is required"),
        ({"target": HA_URL, "options": {"app": "plex"}}, "options.app must be one of"),
        ({"target": HA_URL + "/?x=1", "options": {"app": "jellyfin"}}, "without a query"),
        ({"target": "ftp://ha.example.com", "options": {"app": "jellyfin"}}, "http:// or https://"),
        ({"target": HA_URL, "options": {"app": "jellyfin", "method": "GET"}}, "unknown"),
    ):
        with pytest.raises(sp.ProbeValidationError, match=reason):
            sp.validate_probe({"name": "p", "probe_type": "app", **body})
    assert sp.validate_credential("  abc  ") == "abc"
    for bad in ("a b", "line\nbreak", 5, "x" * 5000):
        with pytest.raises(sp.ProbeValidationError) as info:
            sp.validate_credential(bad)
        assert "line" not in str(info.value)


def test_state_keeps_app_facts_and_certificate_window():
    now = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    probe = {"probe_type": "app", "target": HA_URL, "options": {"app": "home_assistant"}, "name": "Home"}
    result = {**sp.check_result("up", "Home Assistant 2026.11.3", latency_ms=12.0), "app": {"version": "2026.11.3"}}
    new_state, _actions = sp.evaluate_check(probe, result, now)
    assert json.loads(new_state["app_json"]) == {"version": "2026.11.3", "checked_at": now.isoformat()}
    down_state, _ = sp.evaluate_check(probe, {**sp.check_result("down", "timeout"), "app": None}, now)
    assert "app_json" not in down_state  # the last facts read are kept
    assert sp._cert_window(probe, now + timedelta(days=3), now) is True
    plain = {**probe, "target": "http://ha.example.com:8123"}
    assert sp._cert_window(plain, now + timedelta(days=3), now) is None


# ── Software tracker ─────────────────────────────────────────────────────────


def _stored_probe(**over) -> dict:
    facts = {
        "app": "home_assistant",
        "version": "2026.11.3",
        "update_available": True,
        "components": [
            {
                "key": "core",
                "label": "Home Assistant Core",
                "installed": "2026.11.3",
                "latest": "2026.12.0",
                "update_available": True,
                "skipped": "",
            },
            {
                "key": "os",
                "label": "Home Assistant OS",
                "installed": "16.3",
                "latest": "16.3",
                "update_available": False,
                "skipped": "",
            },
            {"key": "unknown", "label": "?", "installed": "1.0", "latest": "", "update_available": True},
        ],
    }
    return {"id": 7, "name": "Home", "probe_type": "app", "host_id": None, "hostname": None, "app": facts, **over}


def test_tracked_devices_and_updates():
    devices = apps.tracked_devices(_stored_probe())
    assert [(d["device_key"], d["platform"], d["version"], d["name"]) for d in devices] == [
        ("probe:7", "home-assistant", "2026.11.3", "Home"),
        ("probe:7:os", "home-assistant-os", "16.3", "Home (Home Assistant OS)"),
    ]
    assert all(d["source"] == "probe" and d["host_id"] is None for d in devices)
    linked = apps.tracked_devices(_stored_probe(host_id=3, hostname="ha-box"))
    assert linked[0]["host_id"] == 3 and linked[0]["site"] == "ha-box"
    assert apps.tracked_devices(_stored_probe(probe_type="http")) == []
    assert apps.tracked_devices(_stored_probe(app=None)) == []
    assert apps.update_versions([_stored_probe(), _stored_probe(id=8, probe_type="tcp")]) == {"probe:7": "2026.12.0"}
    # Calendar versions order as numbers, zero padding or not.
    assert compare_versions("2026.11.3", "2026.9.10") == 1 and compare_versions("2026.03.1", "2026.3.1") == 0


# ── Advisories ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, spec",
    [
        ("< 2026.6.0", "<2026.6.0"),
        ("<10.11.10", "<10.11.10"),
        ("< 10.11.10, > 10.9.0", "<10.11.10,>10.9.0"),
        (">= 10.9.0, <=10.10.6", ">=10.9.0,<=10.10.6"),
        ("≤ 2026.5.2", "<=2026.5.2"),
        ("= 10.8.1", "==10.8.1"),
        ("10.8.1", "==10.8.1"),
        (">=10.8.0", None),
        ("2025.02 to 2026.01", None),
        ("2025.1.4<", None),
        ("<= 12.0-RC5", None),
        ("< September 5, 2023", None),
        ("", None),
        (None, None),
    ],
)
def test_map_range(text, spec):
    assert ghsa.map_range(text) == spec


def test_map_advisories_is_faithful():
    mapped, skipped = ghsa.map_advisories("home-assistant/core", sample.HA_ADVISORIES)
    by_id = {a["advisory_id"]: a for a in mapped}
    assert sorted(by_id) == ["GHSA-aaaa-bbbb-cccc", "GHSA-dddd-eeee-ffff:os", "GHSA-dddd-eeee-ffff:supervisor"]
    core = by_id["GHSA-aaaa-bbbb-cccc"]
    assert core["platform"] == "home-assistant" and core["affected_versions"] == ["<2026.12.0"]
    assert core["fixed_versions"] == ["2026.12.0"] and core["cves"] == ["CVE-2099-0001"]
    assert core["severity"] == "high" and core["severity_source"] == "vendor" and core["source"] == "github-ghsa"
    assert core["url"].startswith("https://github.com/") and core["published"] == "2026-10-01"
    assert by_id["GHSA-dddd-eeee-ffff:os"]["cvss"] == 9.6
    assert by_id["GHSA-dddd-eeee-ffff:supervisor"]["affected_versions"] == ["<=2026.11.1"]
    assert skipped == 2  # the free-text and the open-ended ranges; the companion app is not counted
    assert version_matches("2026.11.3", core["affected_versions"][0])
    assert not version_matches("2026.12.0", core["affected_versions"][0])
    mapped, skipped = ghsa.map_advisories("jellyfin/jellyfin", sample.JELLYFIN_ADVISORIES)
    assert {a["advisory_id"]: a["affected_versions"] for a in mapped} == {
        "GHSA-ssss-tttt-vvvv": ["<10.11.11,>10.9.0"],
        "GHSA-wwww-xxxx-yyyy": ["<=10.10.6"],
    }
    assert skipped == 1
    withdrawn = sample.github_advisory("GHSA-aaaa-aaaa-aaaa", [("", "", "<1.0", "1.0")], withdrawn=True)
    contradiction = sample.github_advisory("GHSA-bbbb-bbbb-bbbb", [("", "", "<=10.10.7", "10.10.7")])
    assert ghsa.map_advisories("jellyfin/jellyfin", [withdrawn, contradiction, "x", {"ghsa_id": "bad"}]) == ([], 1)


def _github(pages: dict[str, list], seen: list[httpx.Request], *, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        repo = "/".join(request.url.path.split("/")[2:4])
        if status != 200:
            return httpx.Response(status, text="rate limited")
        items = pages.get(repo, [])
        if request.url.params.get("after") is None and len(items) > 1:
            link = f'<https://api.github.com/repos/{repo}/security-advisories?after=c1>; rel="next"'
            return httpx.Response(200, json=items[:1], headers={"link": link})
        return httpx.Response(200, json=items[1:] if request.url.params.get("after") else items)

    return httpx.MockTransport(handler)


async def test_fetch_follows_pages_and_reports_refusals():
    seen: list[httpx.Request] = []
    found = await ghsa.fetch_repository_advisories(
        "jellyfin/jellyfin", transport=_github({"jellyfin/jellyfin": sample.JELLYFIN_ADVISORIES}, seen)
    )
    assert [a["ghsa_id"] for a in found] == [a["ghsa_id"] for a in sample.JELLYFIN_ADVISORIES]
    assert len(seen) == 2 and seen[0].url.params["state"] == "published" and seen[0].url.params["per_page"] == "100"
    assert seen[0].headers["x-github-api-version"] == "2022-11-28" and "authorization" not in seen[0].headers
    with pytest.raises(ghsa.GithubAdvisoryError, match="60 requests an hour"):
        await ghsa.fetch_repository_advisories("jellyfin/jellyfin", transport=_github({}, [], status=403))
    assert ghsa.repositories() == ["home-assistant/core", "jellyfin/jellyfin"]


# ── Stored path and API ──────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


HA_BODY = {
    "name": "Home Assistant",
    "probe_type": "app",
    "target": HA_URL,
    "options": {"app": "home_assistant", "verify_tls": False},
    "credential": sample.HA_TOKEN,
}


def _stored_credential(admin, monkeypatch, probe_id: int) -> str | None:
    """The credential a test of the stored probe would use (the stored one
    decrypted), seen by a stand-in check."""
    used: list[str | None] = []

    async def fake(probe, *, icmp_privileged=False):
        used.append(probe.get("credential"))
        return sp.check_result("up", "ok")

    monkeypatch.setattr(sp, "run_check", fake)
    stored = admin.get("/api/monitoring/probes").json()["probes"]
    probe = next(p for p in stored if p["id"] == probe_id)
    body = {k: probe[k] for k in ("name", "probe_type", "target", "options")}
    resp = admin.post("/api/monitoring/probes/test", json={**body, "probe_id": probe_id})
    assert resp.status_code == 200, resp.text
    return used[0]


def test_app_probe_credential_is_write_only(admin, monkeypatch):
    missing = admin.post("/api/monitoring/probes", json={k: v for k, v in HA_BODY.items() if k != "credential"})
    assert missing.status_code == 400 and "long-lived access token" in missing.text
    created = admin.post("/api/monitoring/probes", json=HA_BODY)
    assert created.status_code == 201, created.text
    probe = created.json()
    assert probe["has_credential"] is True and probe["app"] is None and "credential" not in probe
    assert sample.HA_TOKEN not in created.text
    assert sample.HA_TOKEN not in admin.get("/api/monitoring/probes").text
    assert _stored_credential(admin, monkeypatch, probe["id"]) == sample.HA_TOKEN
    # Kept when not sent; the reuse rule on a new address.
    kept = admin.put(f"/api/monitoring/probes/{probe['id']}", json={"interval_seconds": 120})
    assert kept.status_code == 200 and kept.json()["has_credential"] is True
    moved = admin.put(f"/api/monitoring/probes/{probe['id']}", json={"target": "https://other.example.com"})
    assert moved.status_code == 400 and "enter credential again" in moved.text
    resent = admin.put(
        f"/api/monitoring/probes/{probe['id']}",
        json={"target": "https://other.example.com", "credential": "replacement-token"},
    )
    assert resent.status_code == 200 and resent.json()["status"] == "unknown"
    assert _stored_credential(admin, monkeypatch, probe["id"]) == "replacement-token"
    cleared = admin.put(f"/api/monitoring/probes/{probe['id']}", json={"credential": ""})
    assert cleared.status_code == 400  # Home Assistant needs one
    # Jellyfin: optional; "" clears it; another type drops it.
    jf = admin.post(
        "/api/monitoring/probes",
        json={"name": "Media", "probe_type": "app", "target": JF_URL, "options": {"app": "jellyfin"}},
    ).json()
    assert jf["has_credential"] is False
    with_key = admin.put(f"/api/monitoring/probes/{jf['id']}", json={"credential": sample.JELLYFIN_API_KEY})
    assert with_key.json()["has_credential"] is True
    assert admin.put(f"/api/monitoring/probes/{jf['id']}", json={"credential": ""}).json()["has_credential"] is False
    admin.put(f"/api/monitoring/probes/{jf['id']}", json={"credential": sample.JELLYFIN_API_KEY})
    retyped = admin.put(f"/api/monitoring/probes/{jf['id']}", json={"probe_type": "http", "target": JF_URL + "/health"})
    assert retyped.status_code == 200 and retyped.json()["has_credential"] is False
    bad = admin.post("/api/monitoring/probes", json={**HA_BODY, "name": "Bad", "credential": "two words"})
    assert bad.status_code == 400 and "two words" not in bad.text


def test_test_uses_the_stored_credential(admin, monkeypatch):
    created = admin.post("/api/monitoring/probes", json=HA_BODY).json()
    used: list[str | None] = []

    async def fake(probe, *, icmp_privileged=False):
        used.append(probe.get("credential"))
        return {**sp.check_result("up", "Home Assistant 2026.11.3", latency_ms=5.0), "app": {"version": "2026.11.3"}}

    monkeypatch.setattr(sp, "run_check", fake)
    body = {k: v for k, v in HA_BODY.items() if k != "credential"}
    tested = admin.post("/api/monitoring/probes/test", json={**body, "probe_id": created["id"]})
    assert tested.status_code == 200 and tested.json()["app"] == {"version": "2026.11.3"}
    assert used == [sample.HA_TOKEN]
    elsewhere = admin.post(
        "/api/monitoring/probes/test",
        json={**body, "target": "https://other.example.com", "probe_id": created["id"]},
    )
    assert elsewhere.status_code == 400
    assert admin.post("/api/monitoring/probes/test", json=body).status_code == 400  # no token at all
    assert admin.post("/api/monitoring/probes/test", json={**body, "probe_id": "x"}).status_code == 400


def _ha_result(version: str = "2026.11.3", latest: str = "2026.12.0") -> dict:
    facts = {
        "app": "home_assistant",
        "version": version,
        "update_available": latest != version,
        "components": [
            {
                "key": "core",
                "label": "Home Assistant Core",
                "installed": version,
                "latest": latest,
                "update_available": latest != version,
                "skipped": "",
            },
        ],
        "facts": [{"label": "State", "value": "RUNNING"}],
        "warnings": [],
    }
    return {**sp.check_result("up", f"Home Assistant {version}", latency_ms=12.5), "app": facts}


def test_a_run_stores_facts_and_feeds_the_tracker_and_advisories(admin, monkeypatch):
    created = admin.post("/api/monitoring/probes", json=HA_BODY).json()
    monkeypatch.setattr(sp, "run_check", lambda probe, **_kw: _async(_ha_result()))
    ran = admin.post(f"/api/monitoring/probes/{created['id']}/run").json()
    assert ran["status"] == "up" and ran["app"]["version"] == "2026.11.3"
    assert ran["app"]["components"][0]["latest"] == "2026.12.0" and ran["app"]["checked_at"]
    results = admin.get(f"/api/monitoring/probes/{created['id']}/results").json()
    assert results["summary"]["checks"] == 1 and results["results"][0]["latency_ms"] == 12.5

    overview = admin.get("/api/software/overview").json()
    device = next(d for d in overview["devices"] if d["device_key"] == f"probe:{created['id']}")
    assert device["platform"] == "home-assistant" and device["version"] == "2026.11.3"
    assert device["source"] == "probe" and device["update_available"] == "2026.12.0"

    # The GitHub sync: off by default; on, it stores the mapped advisories and alerts.
    assert admin.post("/api/software/ghsa/sync").status_code == 400
    assert admin.put("/api/software/settings", json={"ghsa_enabled": True}).json()["settings"]["ghsa_enabled"]
    pages = {"home-assistant/core": sample.HA_ADVISORIES, "jellyfin/jellyfin": sample.JELLYFIN_ADVISORIES}
    monkeypatch.setattr(software_ghsa, "TRANSPORT", _github(pages, []))
    synced = admin.post("/api/software/ghsa/sync")
    assert synced.status_code == 200, synced.text
    assert synced.json()["status"] == "completed" and synced.json()["upserted"] == 5
    assert synced.json()["unmapped"] == 3
    alerts = admin.get("/api/software/alerts").json()
    keys = {(a["device_key"], a["advisory_id"]) for a in alerts.get("alerts", alerts)}
    assert (f"probe:{created['id']}", "GHSA-aaaa-bbbb-cccc") in keys
    settings = admin.get("/api/software/settings").json()["settings"]
    assert settings["ghsa_last_sync_status"] == "completed"
    # Withdrawn from the feed: kept, matches nothing, its alert resolves.
    monkeypatch.setattr(software_ghsa, "TRANSPORT", _github({"home-assistant/core": [], "jellyfin/jellyfin": []}, []))
    again = admin.post("/api/software/ghsa/sync").json()
    assert again["withdrawn"] == 5 and again["upserted"] == 0
    stored = {a["advisory_id"]: a for a in admin.get("/api/software/advisories").json()["advisories"]}
    assert stored["GHSA-aaaa-bbbb-cccc"]["affected_versions"] == []
    open_alerts = admin.get("/api/software/alerts").json()
    assert not [a for a in open_alerts.get("alerts", open_alerts) if a["advisory_id"] == "GHSA-aaaa-bbbb-cccc"]
    # A refused listing changes nothing.
    monkeypatch.setattr(software_ghsa, "TRANSPORT", _github({}, [], status=403))
    failed = admin.post("/api/software/ghsa/sync").json()
    assert failed["status"] == "failed" and failed["withdrawn"] == 0


async def _async(value):
    return value


def test_ghsa_schedule():
    now = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    assert not software_ghsa.scheduled_run_due({"ghsa_enabled": "false"}, now)
    assert software_ghsa.scheduled_run_due({"ghsa_enabled": "true"}, now)
    recent = {"ghsa_enabled": "true", "ghsa_last_sync_at": "2026-11-30 09:00:00"}
    assert not software_ghsa.scheduled_run_due(recent, now)
    assert software_ghsa.scheduled_run_due({**recent, "ghsa_last_sync_at": "2026-11-29 09:00:00"}, now)
    assert software_ghsa.scheduled_run_due({**recent, "ghsa_last_sync_at": "garbage"}, now)
    assert software_ghsa.settings_update(None) == {} and software_ghsa.settings_update(True) == {"ghsa_enabled": "true"}


async def test_migration_0173_is_idempotent():
    migration = importlib.import_module("routes.migrations.0173_app_probes")
    await db.init_db()
    conn = await db.get_db()
    try:
        await migration.up(conn)
        await migration.up(conn)
        cursor = await conn.execute(
            """SELECT column_name FROM information_schema.columns
               WHERE table_name = 'synthetic_probes' AND column_name IN ('credential_enc', 'app_json')"""
        )
        assert len(await cursor.fetchall()) == 2
    finally:
        await conn.close()
    assert migration.VERSION == 173


async def test_probe_storage_round_trip():
    from routes.crypto import decrypt

    await db.init_db()
    fields = sp.validate_probe({"name": "Media", "probe_type": "app", "target": JF_URL, "options": {"app": "jellyfin"}})
    probe_id = await db.create_synthetic_probe(fields, created_by="tester", credential_enc="sealed-value")
    stored = await db.get_synthetic_probe(probe_id)
    assert stored["credential_enc"] == "sealed-value" and stored["app"] is None
    payload = probe_routes.probe_payload(stored)
    assert payload["has_credential"] is True and "sealed-value" not in json.dumps(payload)
    await db.record_synthetic_probe_check(
        probe_id, _ha_result(), {"status": "up", "app_json": '{"version": "1"}'}, datetime.now(UTC)
    )
    assert (await db.get_synthetic_probe(probe_id))["app"] == {"version": "1"}
    await db.update_synthetic_probe(probe_id, fields, reset_state=True)
    reset = await db.get_synthetic_probe(probe_id)
    assert reset["app"] is None and reset["credential_enc"] == "sealed-value"
    # The routes seal what they store; the clear value is never in the row.
    sealed = probe_routes._sealed(sample.JELLYFIN_API_KEY)
    await db.update_synthetic_probe(probe_id, fields, credential_enc=sealed)
    row = await db.get_synthetic_probe(probe_id)
    assert (
        sample.JELLYFIN_API_KEY not in row["credential_enc"]
        and decrypt(row["credential_enc"]) == sample.JELLYFIN_API_KEY
    )
    assert sp.probe_credential(row) == sample.JELLYFIN_API_KEY and probe_routes._sealed("") == ""
