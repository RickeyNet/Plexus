"""The largest list and graph responses go through FastAPI's direct-to-JSON
path: a handler with a return annotation is serialized by pydantic's core in
one step, while one without is walked by ``jsonable_encoder`` and then by
``json.dumps`` (about 17 times slower on a 2 MB list). A custom
``response_class`` (or a global ``default_response_class``) turns the direct
path off again, so both are checked here.
"""

from __future__ import annotations

import json

import netcontrol.app as app_module
import pytest
import routes.database as db
from fastapi import routing
from fastapi.datastructures import DefaultPlaceholder
from netcontrol.payload_cache import encoded_json
from starlette.responses import Response

# Whole tables or long lists, polled by their pages: path -> the JSON type
# of its body. Each body is checked to be the JSON the handler wrote before
# it had an annotation (``jsonable_encoder``).
LIST_HANDLERS = {
    "/api/config-backups": list,
    "/api/config-backups/latest-per-host": list,
    "/api/compliance/results": list,
    "/api/compliance/status": list,
    "/api/mac-tracking/by-host": list,
    "/api/mac-tracking/moves": list,
    "/api/cloud/resources": dict,
    "/api/cloud/connections": dict,
    "/api/cloud/hybrid-links": dict,
    "/api/cloud/policies/rules": dict,
    "/api/config-drift/events": list,
    "/api/dhcp/leases": dict,
    "/api/ipam/utilization": dict,
    "/api/monitoring/vendor-alerts": dict,
    "/api/interface-error-events": list,
}

# path -> the JSON type of its body.
HOT_HANDLERS = {
    "/api/inventory": list,
    "/api/topology": dict,
    "/api/cloud/topology": dict,
    "/api/metrics/query": dict,
    "/api/mac-tracking/search": list,
    "/api/dashboard": dict,
    **LIST_HANDLERS,
}


def _route(path: str):
    """The route as FastAPI serves it: routes of an included router are not
    in ``app.routes`` themselves, so walk the contexts the OpenAPI build uses."""
    return next(
        ctx
        for ctx in routing.iter_route_contexts(app_module.app.routes)
        if ctx.path == path and "GET" in (ctx.methods or ())
    )


@pytest.mark.parametrize("path", sorted(HOT_HANDLERS))
def test_hot_handler_is_on_the_direct_json_path(path):
    route = _route(path)
    assert route.response_field is not None, f"{path} lost its return annotation"
    assert isinstance(route.response_class, DefaultPlaceholder), f"{path} sets a response class"


def _auth_client(monkeypatch, request):
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-json-path")
    monkeypatch.setenv("APP_API_TOKEN", "")
    monkeypatch.setenv("APP_REQUIRE_API_TOKEN", "false")
    monkeypatch.setenv("PLEXUS_DEV_BOOTSTRAP", "1")
    monkeypatch.setattr(app_module, "APP_API_TOKEN", "")

    from starlette.testclient import TestClient

    client = TestClient(app_module.app, raise_server_exceptions=False)
    client.__enter__()
    request.addfinalizer(lambda: client.__exit__(None, None, None))
    client.post("/api/auth/login", json={"username": "admin", "password": "netcontrol"})
    return client


def test_hot_handlers_answer_json_of_the_annotated_type(monkeypatch, request):
    """Every return path of each handler fits its annotation: a value that
    did not would be a 500 (``ResponseValidationError``), not a body."""
    client = _auth_client(monkeypatch, request)
    urls = {
        "/api/inventory": ["/api/inventory", "/api/inventory?include_hosts=true"],
        "/api/topology": ["/api/topology"],
        "/api/cloud/topology": ["/api/cloud/topology", "/api/cloud/topology?provider=aws"],
        "/api/metrics/query": [
            "/api/metrics/query?metric=cpu_percent",
            "/api/metrics/query?metric=cpu_percent&range=7d&step=hourly",
            "/api/metrics/query?metric=cpu_percent&range=1h&step=raw&host=1",
        ],
        "/api/mac-tracking/search": ["/api/mac-tracking/search", "/api/mac-tracking/search?query=aa:bb"],
        "/api/dashboard": ["/api/dashboard"],
        **{path: [path] for path in LIST_HANDLERS},
    }
    for path, expected in HOT_HANDLERS.items():
        for url in urls[path]:
            resp = client.get(url)
            assert resp.status_code == 200, f"{url}: {resp.status_code} {resp.text[:200]}"
            assert resp.headers["content-type"].startswith("application/json"), url
            assert isinstance(resp.json(), expected), url


def _seed(client) -> None:
    """One host with a backup, a compliance result, a drift event, an
    interface error event and a subnet utilization snapshot (invented data)."""

    async def seed() -> None:
        host_id = await db.add_host(await db.create_group("json-path-site"), "edge-json", "192.0.2.40")
        await db.create_config_backup(None, host_id, "hostname edge-json\n!\nend\n")
        profile = await db.create_compliance_profile("json-path profile", rules="[]")
        await db.create_compliance_scan_result(
            None, profile, host_id, status="non-compliant", total_rules=3, passed_rules=2, failed_rules=1
        )
        snapshot = await db.create_config_snapshot(host_id, "hostname edge-json\n")
        await db.create_config_drift_event(host_id, snapshot, None, "+ip route 0.0.0.0 0.0.0.0 192.0.2.1", 1, 0)
        await db.create_interface_error_event(
            host_id, 3, "Gi0/3", "spike", "if_in_errors_rate", "warning", 12.5, 0.25, 50.0, "cabling", "physical"
        )
        await db.snapshot_subnet_utilization("198.51.100.0/24")

    client.portal.call(seed)


def test_list_handlers_write_what_the_encoder_wrote(monkeypatch, request):
    client = _auth_client(monkeypatch, request)
    _seed(client)
    returned: list = []
    real = routing.run_endpoint_function

    async def capture(**kwargs):
        value = await real(**kwargs)
        returned.append(value)
        return value

    monkeypatch.setattr(routing, "run_endpoint_function", capture)
    seeded = 0
    for path in LIST_HANDLERS:
        returned.clear()
        resp = client.get(path)
        assert resp.status_code == 200, f"{path}: {resp.status_code} {resp.text[:200]}"
        assert len(returned) == 1 and not isinstance(returned[0], Response), path
        assert resp.json() == json.loads(encoded_json(returned[0])), path
        seeded += bool(resp.json()) if isinstance(resp.json(), list) else 0
    # The seeded rows were in the bodies compared.
    assert seeded >= 6
