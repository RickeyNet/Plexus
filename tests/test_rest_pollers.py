"""REST pollers (netcontrol/rest_pollers.py, netcontrol/routes/rest_pollers.py):
paths, validation, values (gauge, counter, text, rows), the fetch through the
outbound guard with the stored secret, the poll's custom metrics for rules
and charts, the latest values, and the admin-only API with the secret masked.
Invented hosts, documentation addresses and example.com only."""

from __future__ import annotations

import json

import httpx
import netcontrol.routes.metrics_engine as metrics_engine
import netcontrol.routes.monitoring as monitoring
import pytest
import routes.database as db
from netcontrol import custom_oids, rest_pollers
from netcontrol.routes import rest_pollers as rest_routes
from routes.crypto import encrypt

import pg_raw
from mcp_helpers import admin_client, user_client
from snmp_health_fakes import SYS_UPTIME, Agent, poll

DOC = {
    "system": {"cpu": {"load": 37.5}, "version": "1.2.3", "healthy": True, "temp": "41.5"},
    "counters": {"requests": 1000},
    "disks": [
        {"name": "sda", "used_pct": 40, "io": 10},
        {"name": "sdb", "used_pct": 90, "io": 30},
    ],
    "queues": {"in": {"depth": 3}, "out": {"depth": 7}},
}


def _entry(path: str, name: str, kind: str = "gauge", **extra) -> dict:
    return {"path": path, "metric_name": name, "label": name.replace("_", " "), "type": kind, **extra}


def _poller(url: str = "http://192.0.2.10/api", entries=(), secret: str = "", **kw) -> rest_pollers.Poller:
    return rest_pollers.Poller(
        id=kw.get("id", 1),
        name="p",
        url=url,
        auth_header=kw.get("auth_header", "Authorization"),
        secret_enc=encrypt(secret) if secret else "",
        verify_tls=True,
        timeout_seconds=5,
        entries=tuple(rest_pollers.parse_entries(list(entries))),
        host_ids=frozenset(kw.get("host_ids", {1})),
        group_ids=frozenset(kw.get("group_ids", set())),
    )


class Endpoint:
    """A mock JSON endpoint: records each request, answers ``doc``."""

    def __init__(self, doc=DOC, status: int = 200, body: bytes | None = None):
        self.doc, self.status, self.body = doc, status, body
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.body is not None:
            return httpx.Response(self.status, content=self.body)
        return httpx.Response(self.status, json=self.doc)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


@pytest.fixture(autouse=True)
def _fresh_state():
    for clear in (rest_pollers.clear_cache, custom_oids.clear_cache):
        clear()
    rest_pollers._COUNTERS.clear()
    rest_pollers._LAST_STATUS.clear()
    yield
    rest_pollers.TRANSPORT = None
    rest_pollers.clear_cache()
    custom_oids.clear_cache()


# ── Paths and validation ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("$.system.cpu.load", 37.5),
        ("system.cpu.load", 37.5),
        ('$["system"]["version"]', "1.2.3"),
        ("$.disks[1].used_pct", 90),
        ("$.disks[-1].name", "sdb"),
    ],
)
def test_paths_find_values(path, value):
    assert rest_pollers.select(DOC, rest_pollers.parse_path(path)) == value


def test_paths_that_find_nothing_or_rows():
    for path in ("$.nope", "$.disks[5].name", "$.system.cpu.load.x", "$.disks.name"):
        assert rest_pollers.select(DOC, rest_pollers.parse_path(path)) is rest_pollers._MISSING
    rows = rest_pollers.select(DOC, rest_pollers.parse_path("$.disks[*].used_pct"))
    assert [(r, v) for r, v, _item in rows] == [("0", 40), ("1", 90)]
    members = rest_pollers.select(DOC, rest_pollers.parse_path("$.queues[*].depth"))
    assert [(r, v) for r, v, _item in members] == [("in", 3), ("out", 7)]


@pytest.mark.parametrize("path", ["", "$.", "$..a", "$.a[", "$.a[x]", "$.a[*].b[*]", "a b", "$.a]"])
def test_bad_paths_are_refused(path):
    with pytest.raises(ValueError):
        rest_pollers.parse_path(path)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("not json", "valid JSON"),
        ("[]", "at least one"),
        ([_entry("$.a", "Bad")], "metric_name"),
        ([_entry("$.a", "a"), _entry("$.b", "a")], "used twice"),
        ([_entry("$.a", "a", "enum")], "type"),
        ([_entry("$.a", "a", label_path="name")], "label_path"),
        ([_entry("$.a", "a", "text", transform="x * 2")], "transform"),
        ([_entry("$.a", "a", transform="import os")], "transform"),
        ([_entry("$.a[*]", "a", aggregate="median")], "aggregate"),
        ([_entry("$.a..b", "a")], "path"),
    ],
)
def test_invalid_entries_are_refused(raw, reason):
    with pytest.raises(ValueError, match=reason):
        rest_pollers.parse_entries(raw)


def test_entries_are_normalized():
    parsed = rest_pollers.parse_entries(
        [_entry(" $.disks[*].used_pct ", "disk_used", label_path="name", aggregate="max", transform=" x / 100 ")]
    )
    assert json.loads(rest_pollers.entries_json(parsed)) == [
        {
            "path": "$.disks[*].used_pct",
            "metric_name": "disk_used",
            "label": "disk used",
            "type": "gauge",
            "aggregate": "max",
            "label_path": "name",
            "transform": "x / 100",
        }
    ]


def test_url_header_and_timeout_checks():
    assert rest_pollers.check_url(" https://{address}:8443/api/v1 ") == "https://{address}:8443/api/v1"
    for bad in ("", "ftp://192.0.2.1/", "https://{ip}/", "https:///x", "https://u:p@192.0.2.1/", "http://a b/"):
        with pytest.raises(ValueError):
            rest_pollers.check_url(bad)
    assert rest_pollers.check_header("") == "Authorization"
    assert rest_pollers.check_header("X-API-Key") == "X-API-Key"
    for bad in ("Host", "bad header", "a\r\nb"):
        with pytest.raises(ValueError):
            rest_pollers.check_header(bad)
    with pytest.raises(ValueError):
        rest_pollers.check_timeout(31)


def test_url_placeholders_take_the_host():
    host = {"ip_address": "192.0.2.5", "hostname": "edge-a.example.com"}
    assert rest_pollers.render_url("https://{address}/s?h={hostname}", host) == (
        "https://192.0.2.5/s?h=edge-a.example.com"
    )
    assert rest_pollers.render_url("https://{address}/", {"ip_address": "2001:db8::5"}) == "https://[2001:db8::5]/"
    assert rest_pollers.render_url("https://{address}/", {"ip_address": "x/../y"}) is None
    assert rest_pollers.render_url("https://{hostname}/", {"hostname": "a/b"}) is None


# ── Values ───────────────────────────────────────────────────────────────────


def test_gauge_text_rows_and_counter_values():
    entries = rest_pollers.parse_entries(
        [
            _entry("$.system.cpu.load", "cpu_load", transform="x * 2"),
            _entry("$.system.healthy", "healthy"),
            _entry("$.system.temp", "temp"),
            _entry("$.system.version", "version", "text"),
            _entry("$.disks[*].used_pct", "disk_used", label_path="name", aggregate="max"),
            _entry("$.counters.requests", "requests", "counter"),
            _entry("$.nope", "absent"),
        ]
    )
    read = custom_oids.CustomRead()
    missing = rest_pollers.read_document(7, entries, DOC, 100.0, read)
    assert read.metrics == {
        "custom_cpu_load": 75.0,
        "custom_healthy": 1.0,
        "custom_temp": 41.5,
        "custom_disk_used": 90.0,
    }
    assert sorted(read.values, key=str) == sorted(
        [
            ["custom_cpu_load", "", 75.0, None],
            ["custom_healthy", "", 1.0, None],
            ["custom_temp", "", 41.5, None],
            ["custom_version", "", None, "1.2.3"],
            ["custom_disk_used", "sda", 40.0, None],
            ["custom_disk_used", "sdb", 90.0, None],
        ],
        key=str,
    )
    assert missing == ["custom_absent"]

    # A counter: its change per second from the second read on; a drop is a reset.
    later = {**DOC, "counters": {"requests": 1600}}
    read = custom_oids.CustomRead()
    rest_pollers.read_document(7, entries, later, 160.0, read)
    assert read.metrics["custom_requests"] == 10.0
    read = custom_oids.CustomRead()
    rest_pollers.read_document(7, entries, {**DOC, "counters": {"requests": 5}}, 220.0, read)
    assert "custom_requests" not in read.metrics


# ── The fetch ────────────────────────────────────────────────────────────────


async def test_fetch_sends_the_secret_header_and_keeps_it_out_of_errors():
    endpoint = Endpoint()
    poller = _poller(secret="Bearer s3cr3t-token", entries=[_entry("$.system.cpu.load", "cpu_load")])
    status, doc = await rest_pollers.fetch(poller, "http://192.0.2.10/api", transport=endpoint.transport())
    assert (status, doc) == (200, DOC)
    sent = endpoint.requests[0]
    assert sent.headers["Authorization"] == "Bearer s3cr3t-token"
    assert sent.headers["Accept"] == "application/json"

    def echo(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused, header was {request.headers['Authorization']}")

    with pytest.raises(rest_pollers.FetchError) as exc:
        await rest_pollers.fetch(poller, "http://192.0.2.10/api", transport=httpx.MockTransport(echo))
    assert "s3cr3t-token" not in str(exc.value)

    for bad in (Endpoint(status=500), Endpoint(body=b"<html>")):
        with pytest.raises(rest_pollers.FetchError):
            await rest_pollers.fetch(poller, "http://192.0.2.10/api", transport=bad.transport())


async def test_fetch_is_refused_by_the_outbound_guard():
    endpoint = Endpoint()
    poller = _poller(url="http://169.254.169.254/latest", entries=[_entry("$.a", "a")])
    with pytest.raises(rest_pollers.FetchError):
        await rest_pollers.fetch(poller, poller.url, transport=endpoint.transport())
    assert endpoint.requests == []


# ── In the monitoring poll ───────────────────────────────────────────────────


async def _clear() -> None:
    await db.init_db()
    await pg_raw.execute("DELETE FROM rest_pollers")
    await pg_raw.execute("DELETE FROM custom_oid_profiles")
    await pg_raw.execute("DELETE FROM custom_oid_values")


async def test_poll_reads_rest_pollers_for_rules_samples_and_latest_values(monkeypatch):
    await _clear()
    group_id = await db.create_group("rest-poller-test")
    host_id = await db.add_host(group_id, "edge-r", "192.0.2.61", "juniper")
    other_id = await db.add_host(group_id, "edge-s", "192.0.2.62", "juniper")
    # A custom OID already reads custom_cpu_load: the REST entry of that name is skipped.
    await db.create_custom_oid_profile(
        name="oid",
        oids_json=json.dumps([{"oid": "1.3.6.1.2.1.6.9.0", "metric_name": "cpu_load", "type": "gauge"}]),
        host_ids_json=json.dumps([host_id]),
    )
    await db.create_rest_poller(
        {
            "name": "api",
            "url": "http://{address}/status",
            "secret_enc": encrypt("token-1"),
            "auth_header": "X-API-Key",
            "entries_json": json.dumps(
                [
                    _entry("$.system.cpu.load", "cpu_load"),
                    _entry("$.disks[*].used_pct", "disk_used", label_path="name"),
                    _entry("$.system.version", "version", "text"),
                ]
            ),
            "host_ids_json": json.dumps([host_id]),
        }
    )
    endpoint = Endpoint()
    rest_pollers.TRANSPORT = endpoint.transport()

    result = await poll(
        monkeypatch, await db.get_host(host_id), Agent({SYS_UPTIME + ".0": 1}, {"1.3.6.1.2.1.6.9.0": 3})
    )
    assert result["custom_metrics"] == {"custom_cpu_load": 3.0, "custom_disk_used": 90.0}
    assert ["custom_version", "", None, "1.2.3"] in result["custom_values"]
    assert str(endpoint.requests[0].url) == "http://192.0.2.61/status"
    assert endpoint.requests[0].headers["X-API-Key"] == "token-1"
    assert monitoring._metric_value_from_poll(result, "custom_disk_used") == 90.0
    assert monitoring._is_rule_metric("custom_disk_used")
    statuses = [rest_pollers.last_status(int(r["id"])) for r in await db.list_rest_pollers()]
    assert statuses[0]["ok"] is True

    # The host the poller is not assigned to fetches nothing.
    other = await poll(monkeypatch, await db.get_host(other_id), Agent({SYS_UPTIME + ".0": 1}))
    assert "custom_values" not in other
    assert len(endpoint.requests) == 1

    await metrics_engine.emit_metric_samples_from_poll(result)
    samples = await pg_raw.fetch(
        "SELECT labels_json, value FROM metric_samples WHERE host_id = $1 AND metric_name = 'custom_disk_used' "
        "ORDER BY value",
        host_id,
    )
    assert [(json.loads(r["labels_json"]), r["value"]) for r in samples] == [
        ({"row": "sda"}, 40.0),
        ({"row": "sdb"}, 90.0),
    ]

    await custom_oids.store_latest(host_id, result, "2026-01-01 00:00:00")
    stored = {(r["metric"], r["row_label"]): r["label"] for r in await db.get_custom_oid_values(host_id)}
    assert stored[("custom_disk_used", "sdb")] == "disk used"
    # Deleting the poller drops the values only it named.
    await pg_raw.execute("DELETE FROM rest_pollers")
    await custom_oids.prune_values()
    assert {r["metric"] for r in await db.get_custom_oid_values(host_id)} == {"custom_cpu_load"}


async def test_a_failing_endpoint_never_fails_the_poll(monkeypatch):
    await _clear()
    group_id = await db.create_group("rest-poller-fail")
    host_id = await db.add_host(group_id, "edge-f", "192.0.2.63", "juniper")
    row = await db.create_rest_poller(
        {
            "name": "down",
            "url": "http://192.0.2.200/status",
            "entries_json": json.dumps([_entry("$.a", "a")]),
            "group_ids_json": json.dumps([group_id]),
        }
    )
    rest_pollers.TRANSPORT = Endpoint(status=503).transport()
    result = await poll(monkeypatch, await db.get_host(host_id), Agent({SYS_UPTIME + ".0": 1}))
    assert result["poll_status"] == "ok"
    assert "custom_metrics" not in result
    status = rest_pollers.last_status(int(row["id"]))
    assert status is not None and status["ok"] is False and "503" in status["error"]


async def test_a_url_without_placeholders_is_fetched_once_for_its_hosts():
    poller = _poller(entries=[_entry("$.system.cpu.load", "cpu_load")], host_ids={1, 2})
    endpoint = Endpoint()
    rest_pollers.TRANSPORT = endpoint.transport()
    monkey_pollers = (poller,)

    async def _pollers(*_a):
        return list(monkey_pollers)

    original = rest_pollers.pollers_for_host
    rest_pollers.pollers_for_host = _pollers  # type: ignore[assignment]
    try:
        for host_id in (1, 2):
            result: dict = {}
            await rest_pollers.add_to_poll({"id": host_id, "ip_address": "192.0.2.1"}, result)
            assert result["custom_metrics"] == {"custom_cpu_load": 37.5}
    finally:
        rest_pollers.pollers_for_host = original  # type: ignore[assignment]
    assert len(endpoint.requests) == 1


# ── The API ──────────────────────────────────────────────────────────────────


def test_writes_are_on_the_admin_router():
    def routes(router) -> set:
        return {(m, r.path) for r in router.routes for m in getattr(r, "methods", set()) or set()}

    admin, public = routes(rest_routes.admin_router), routes(rest_routes.router)
    for method, path in (
        ("POST", "/api/rest-pollers"),
        ("PUT", "/api/rest-pollers/{poller_id}"),
        ("DELETE", "/api/rest-pollers/{poller_id}"),
        ("POST", "/api/rest-pollers/{poller_id}/test"),
    ):
        assert (method, path) in admin
        assert (method, path) not in public
    assert ("GET", "/api/rest-pollers") in public


def test_api_validates_masks_the_secret_and_needs_admin(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group = admin.post("/api/inventory", json={"name": "rest-api-group"})
    assert group.status_code in (200, 201), group.text
    group_id = group.json()["id"]
    body = {
        "name": "api",
        "url": "https://{address}/status",
        "auth_header": "X-API-Key",
        "secret": "key-123",
        "entries_json": json.dumps([_entry("$.system.cpu.load", "cpu_load")]),
        "group_ids": [group_id],
    }
    assert admin.post("/api/rest-pollers", json={**body, "group_ids": []}).status_code == 400
    assert admin.post("/api/rest-pollers", json={**body, "url": "ftp://x/"}).status_code == 400
    assert admin.post("/api/rest-pollers", json={**body, "entries_json": "[]"}).status_code == 400
    assert admin.post("/api/rest-pollers", json={**body, "group_ids": [999999]}).status_code == 400

    created = admin.post("/api/rest-pollers", json=body)
    assert created.status_code == 201, created.text
    poller = created.json()
    assert poller["has_secret"] is True
    assert "key-123" not in created.text and "secret_enc" not in poller
    listed = admin.get("/api/rest-pollers")
    assert "key-123" not in listed.text

    reader = user_client(admin, "rest-reader", features=["monitoring", "monitoring.write"])
    assert reader.get("/api/rest-pollers").status_code == 200
    assert "key-123" not in reader.get(f"/api/rest-pollers/{poller['id']}").text
    assert reader.post("/api/rest-pollers", json=body).status_code == 403
    assert reader.put(f"/api/rest-pollers/{poller['id']}", json={"name": "x"}).status_code == 403
    assert reader.delete(f"/api/rest-pollers/{poller['id']}").status_code == 403
    assert reader.post(f"/api/rest-pollers/{poller['id']}/test", json={"host_id": 1}).status_code == 403

    # The mask keeps the secret; moving it elsewhere needs it again.
    pid = poller["id"]
    kept = admin.put(f"/api/rest-pollers/{pid}", json={"name": "api 2", "secret": poller["secret"]})
    assert kept.status_code == 200, kept.text
    assert kept.json()["has_secret"] is True
    moved = admin.put(f"/api/rest-pollers/{pid}", json={"url": "https://192.0.2.99/status"})
    assert moved.status_code == 400 and "secret" in moved.text
    regrouped = admin.put(f"/api/rest-pollers/{pid}", json={"group_ids": [], "host_ids": []})
    assert regrouped.status_code == 400
    resent = admin.put(f"/api/rest-pollers/{pid}", json={"url": "https://192.0.2.99/status", "secret": "key-456"})
    assert resent.status_code == 200, resent.text
    cleared = admin.put(f"/api/rest-pollers/{pid}", json={"secret": ""})
    assert cleared.json()["has_secret"] is False

    assert admin.delete(f"/api/rest-pollers/{pid}").status_code == 200
    assert admin.get(f"/api/rest-pollers/{pid}").status_code == 404


def test_a_scoped_reader_sees_only_the_pollers_of_its_devices(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    mine, other = (
        int(admin.post("/api/inventory", json={"name": name}).json()["id"])
        for name in ("pollers-mine", "pollers-other")
    )
    my_host, other_host = (
        int(
            admin.post(
                f"/api/inventory/{g}/hosts", json={"hostname": f"pollers-{n}", "ip_address": f"192.0.2.{n}"}
            ).json()["id"]
        )
        for g, n in ((mine, 81), (other, 82))
    )

    def create(name: str, **assigned) -> int:
        created = admin.post(
            "/api/rest-pollers",
            json={
                "name": name,
                "url": "https://{address}/s",
                "entries_json": json.dumps([_entry("$.a", "a")]),
                **assigned,
            },
        )
        assert created.status_code == 201, created.text
        return int(created.json()["id"])

    shared = create("pollers shared", group_ids=[mine, other], host_ids=[my_host, other_host])
    by_host = create("pollers by host", host_ids=[my_host])
    hidden = create("pollers hidden", group_ids=[other], host_ids=[other_host])
    for pid in (shared, by_host):
        rest_pollers._LAST_STATUS[pid] = {"at": 1.0, "ok": False, "error": "the endpoint answered HTTP 500"}

    reader = user_client(admin, "pollers-scoped", features=["monitoring"], read_groups=[mine])
    listed = {p["id"]: p for p in reader.get("/api/rest-pollers").json()["pollers"]}
    assert shared in listed and by_host in listed and hidden not in listed
    one = reader.get(f"/api/rest-pollers/{shared}").json()
    for seen in (listed[shared], one):
        assert (seen["group_ids"], seen["host_ids"]) == ([mine], [my_host])
        assert seen["last_status"] is None  # it may be about the other device
    assert listed[by_host]["last_status"]["ok"] is False
    unknown = reader.get("/api/rest-pollers/999999")
    out_of_scope = reader.get(f"/api/rest-pollers/{hidden}")
    assert out_of_scope.status_code == unknown.status_code == 404
    assert out_of_scope.json() == unknown.json()
    full = admin.get(f"/api/rest-pollers/{shared}").json()
    assert (full["group_ids"], full["host_ids"]) == ([mine, other], [my_host, other_host])
    assert full["last_status"] is not None


def test_api_test_fetch_shows_values_and_stores_nothing(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group_id = admin.post("/api/inventory", json={"name": "rest-test-group"}).json()["id"]
    host = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": "edge-t", "ip_address": "192.0.2.71"})
    assert host.status_code in (200, 201), host.text
    host_id = host.json()["id"]
    created = admin.post(
        "/api/rest-pollers",
        json={
            "name": "t",
            "url": "http://{address}/s",
            "secret": "tok-9",
            "entries_json": json.dumps(
                [_entry("$.counters.requests", "requests", "counter"), _entry("$.nope", "nope")]
            ),
            "host_ids": [host_id],
        },
    ).json()
    rest_pollers.TRANSPORT = Endpoint().transport()
    resp = admin.post(f"/api/rest-pollers/{created['id']}/test", json={"host_id": host_id})
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert out["ok"] is True and out["url"] == "http://192.0.2.71/s"
    assert out["values"] == [["custom_requests", "", 1000.0, None]]  # the count, not a rate
    assert out["missing"] == ["custom_nope"]
    assert "tok-9" not in resp.text
    assert rest_pollers._COUNTERS == {}
    assert admin.post(f"/api/rest-pollers/{created['id']}/test", json={"host_id": 999999}).status_code == 404
