"""Tests for the advisory feed connectivity check of the software tracker
(``netcontrol/routes/software_connectivity.py``, ``POST /api/software/sources/check``).

No network: DNS is the outbound address guard's resolver
(``net_guard._getaddrinfo``) patched per test, the live request goes to an
``httpx.MockTransport``, and the path trace runs on a small invented map
built with the path trace test helpers.
"""

from __future__ import annotations

import socket
import ssl

import httpx
import pytest
from netcontrol.integrations.http_common import unreachable_kind
from netcontrol.integrations.meraki.forwarding import rule
from netcontrol.integrations.pathtrace.engine import Tracer
from netcontrol.integrations.pathtrace.source_user import clean_source_user
from netcontrol.routes import meraki_topology, net_guard, software_connectivity

from mcp_helpers import admin_client, user_client
from test_path_trace import _mx, _node, _snapshot, _tracer

SOURCE = "192.0.2.10"
SOURCE_USER = "svc-plexus@example.com"
FEED_ADDRESS = "203.0.113.10"
HOSTS = {
    "nvd": "services.nvd.nist.gov",
    "kev": "www.cisa.gov",
    "psirt_token": "id.cisco.com",
    "psirt_api": "apix.cisco.com",
    "meraki_csaf": "sec.cloudapps.cisco.com",
    "github": "api.github.com",
}


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("APP_SSRF_ALLOW", raising=False)


def _resolve(monkeypatch, answers: dict[str, object] | None = None) -> None:
    """Every name answers ``FEED_ADDRESS`` unless ``answers`` says otherwise
    (an address, or an exception to raise)."""
    answers = answers or {}

    def fake(host, port=None, *args, **kwargs):
        answer = answers.get(str(host).lower(), FEED_ADDRESS)
        if isinstance(answer, BaseException):
            raise answer
        family = socket.AF_INET6 if ":" in str(answer) else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (answer, port or 0))]

    monkeypatch.setattr(net_guard, "_getaddrinfo", fake)


def _map(monkeypatch, l3=()) -> None:
    """The Plexus server sits on VLAN 10 of one MX whose default route leads
    to the internet; ``l3`` adds rules to its Layer 3 firewall."""
    mx = _mx({"VLAN 10": ("192.0.2.1", "192.0.2.0/24")}, l3=list(l3), wan_ip="198.51.100.2", gateway="198.51.100.1")
    tracer = _tracer(
        {1: _snapshot("Example Org", [_node("d:HQ", "appliance", "HQ", "HQ MX", mx)], [], {"HQ": "Headquarters"})},
        subnets=[{"org_ref": 1, "node_id": "d:HQ", "cidr": "192.0.2.0/24"}],
    )

    async def path_tracer(scope=None):
        return lambda: tracer

    monkeypatch.setattr(meraki_topology, "_path_tracer", path_tracer)


class _Feeds:
    """Answers each feed host; ``answers`` maps a host to a status code or an
    exception. Records every request."""

    def __init__(self, answers: dict[str, object] | None = None) -> None:
        self.answers = answers or {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.get(request.url.host)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(int(answer or 200), json={})


def _transport(monkeypatch, feeds: _Feeds) -> None:
    monkeypatch.setattr(software_connectivity, "TRANSPORT", httpx.MockTransport(feeds.handler))


async def _check(source: str = SOURCE, raw: dict | None = None) -> dict[str, dict]:
    report = await software_connectivity.check_sources(raw or {}, source)
    assert report["source_address"] == source
    return {entry["key"]: entry for entry in report["sources"]}


def _stages(entry: dict) -> dict[str, dict]:
    return {stage["key"]: stage for stage in entry["stages"]}


async def test_every_feed_reachable_reports_every_stage_ok(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch)
    feeds = _Feeds({HOSTS["psirt_token"]: 405, HOSTS["psirt_api"]: 401, HOSTS["meraki_csaf"]: 404})
    _transport(monkeypatch, feeds)

    sources = await _check(raw={"cve_enrichment_enabled": "true"})

    assert list(sources) == ["nvd", "kev", "psirt_token", "psirt_api", "meraki_csaf", "github"]
    for key, entry in sources.items():
        stages = _stages(entry)
        assert list(stages) == ["address", "dns", "guard", "path", "request"]
        assert entry["status"] == "ok" and entry["summary"] == "Reachable", (key, entry)
        assert all(stage["status"] == "ok" for stage in stages.values()), (key, stages)
        assert stages["address"]["message"] == f"{HOSTS[key]}, TCP port 443"
        assert "Default address" in stages["address"]["detail"]
    assert sources["nvd"]["enabled"] and sources["kev"]["enabled"] and not sources["github"]["enabled"]
    # A 401 / 405 from a sign-in endpoint still proves the network works.
    assert "as expected without credentials" in _stages(sources["psirt_api"])["request"]["message"]

    path = _stages(sources["nvd"])["path"]
    trace = path["trace"]
    assert trace["source"] == SOURCE and trace["port"] == 443 and not trace["via_proxy"]
    (result,) = trace["results"]
    assert result["destination"] == FEED_ADDRESS and result["verdict"] == "allowed" and result["internet"]
    assert result["egress"] == "HQ MX out wan1"
    assert any("becomes 198.51.100.2" in text for text in result["nat"])
    assert [hop["label"] for hop in result["hops"]] == ["HQ MX", "Internet"]
    assert path["message"] == f"{FEED_ADDRESS}: reaches the internet through HQ MX out wan1"

    # One small public request per feed: no credentials, NVD asks about one public CVE.
    assert len(feeds.requests) == 6
    nvd = next(r for r in feeds.requests if r.url.host == HOSTS["nvd"])
    assert nvd.url.params["cveId"] == "CVE-2021-44228"
    for request in feeds.requests:
        assert request.method == "GET"
        assert "apikey" not in request.headers and "authorization" not in request.headers


async def test_a_name_that_does_not_resolve_fails_dns_and_skips_the_later_stages(monkeypatch):
    _resolve(monkeypatch, {HOSTS["kev"]: socket.gaierror(socket.EAI_NONAME, "not known")})
    _map(monkeypatch)
    feeds = _Feeds()
    _transport(monkeypatch, feeds)

    sources = await _check()

    kev = _stages(sources["kev"])
    assert sources["kev"]["status"] == "fail"
    assert kev["dns"]["status"] == "fail"
    assert (
        kev["dns"]["message"]
        == "www.cisa.gov does not resolve: the name does not exist, or the DNS server has no answer for it"
    )
    assert "/etc/resolv.conf" in kev["dns"]["hint"]
    for key in ("guard", "path", "request"):
        assert kev[key]["status"] == "skipped" and kev[key]["message"] == "Not run: DNS failed"
    assert sources["kev"]["summary"].startswith("DNS: www.cisa.gov does not resolve")
    assert sources["nvd"]["status"] == "ok"
    assert all(r.url.host != HOSTS["kev"] for r in feeds.requests)


async def test_the_outbound_address_guard_refusal_names_the_reason_and_the_setting(monkeypatch):
    # A name that resolves to a cloud metadata address is always refused.
    _resolve(monkeypatch, {HOSTS["github"]: "169.254.169.254"})
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())

    github = _stages((await _check())["github"])

    assert github["dns"]["status"] == "ok"
    assert github["guard"]["status"] == "fail"
    assert github["guard"]["message"].startswith("Refused: host 'api.github.com' resolves to a disallowed address")
    assert "cloud metadata" in github["guard"]["hint"]
    assert github["path"]["status"] == github["request"]["status"] == "skipped"
    assert github["request"]["message"] == "Not run: the outbound address guard refused it"


async def test_a_private_mirror_refused_by_the_guard_points_at_the_env_vars(monkeypatch):
    monkeypatch.setenv("APP_SSRF_BLOCK_PRIVATE", "true")
    _resolve(monkeypatch, {"mirror.example.com": "192.0.2.50"})
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())

    sources = await _check(raw={"kev_url": "https://mirror.example.com/kev.json"})

    kev = _stages(sources["kev"])
    assert sources["kev"]["mirror"] and "Mirror set in Settings" in kev["address"]["detail"]
    assert kev["guard"]["status"] == "fail" and "disallowed address (192.0.2.50)" in kev["guard"]["message"]
    assert "APP_SSRF_ALLOW" in kev["guard"]["hint"] and "APP_SSRF_BLOCK_PRIVATE" in kev["guard"]["hint"]


async def test_a_trace_dropped_by_a_rule_names_the_device_and_the_rule(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch, l3=[rule(1, "deny", dst=["203.0.113.0/24"], comment="Block feeds")])
    _transport(monkeypatch, _Feeds())

    sources = await _check()

    path = _stages(sources["nvd"])["path"]
    assert path["status"] == "fail" and sources["nvd"]["status"] == "fail"
    assert path["message"].startswith(f"{FEED_ADDRESS}: blocked at HQ MX: Layer 3 firewall rules: Rule 1")
    assert "Block feeds" in path["message"]
    assert path["hint"] == f"Allow TCP/443 from {SOURCE} to {FEED_ADDRESS} on HQ MX (Layer 3 firewall rules)."
    (result,) = path["trace"]["results"]
    assert result["verdict"] == "blocked" and result["stopped_at"] == "HQ MX"
    assert [hop["status"] for hop in result["hops"]] == ["blocked"]
    # The live request still runs: the trace is the map's view, the request the network's.
    assert _stages(sources["nvd"])["request"]["status"] == "ok"


async def test_a_source_the_map_does_not_know_is_a_warning(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())

    path = _stages((await _check(source="198.51.100.77"))["nvd"])["path"]

    assert path["status"] == "warn" and "The map has no data" in path["message"]
    assert "Add the network that holds the Plexus server to the map" in path["hint"]


async def test_without_a_source_address_the_trace_is_skipped_with_a_hint(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())

    sources = await _check(source="")

    for entry in sources.values():
        path = _stages(entry)["path"]
        assert path["status"] == "skipped" and path["message"] == "Not run: no source address"
        assert "Enter the Plexus server's address" in path["hint"]
        assert entry["status"] == "ok" and entry["summary"] == "Reachable (a stage was skipped)"


async def test_the_traces_are_from_the_source_user_when_one_is_set(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch, l3=[rule(1, "deny", dst=["203.0.113.0/24"], comment="Block feeds")])
    _transport(monkeypatch, _Feeds())
    asked: list[object] = []
    trace = Tracer.trace

    def recording(self, *args, **kwargs):
        asked.append(kwargs.get("source_user"))
        return trace(self, *args, **kwargs)

    monkeypatch.setattr(Tracer, "trace", recording)

    report = await software_connectivity.check_sources({}, SOURCE, source_user=SOURCE_USER)

    assert report["source_user"] == SOURCE_USER
    assert asked and set(asked) == {SOURCE_USER}
    path = _stages({e["key"]: e for e in report["sources"]}["nvd"])["path"]
    assert path["trace"]["source_user"] == SOURCE_USER
    assert path["message"].endswith(f"(as user {SOURCE_USER})")
    assert path["hint"] == (
        f"Allow TCP/443 from {SOURCE} as user {SOURCE_USER} to {FEED_ADDRESS} on HQ MX (Layer 3 firewall rules)."
    )

    # Without one, the traces ask about no user.
    asked.clear()
    plain = await software_connectivity.check_sources({}, SOURCE)
    assert plain["source_user"] == "" and set(asked) == {None}
    path = _stages({e["key"]: e for e in plain["sources"]}["nvd"])["path"]
    assert path["trace"]["source_user"] == "" and "as user" not in path["message"]

    # A user without a source address still skips the traces.
    asked.clear()
    skipped = await software_connectivity.check_sources({}, "", source_user=SOURCE_USER)
    path = _stages({e["key"]: e for e in skipped["sources"]}["nvd"])["path"]
    assert path["status"] == "skipped" and path["message"] == "Not run: no source address" and not asked


def test_the_source_user_is_trimmed_bounded_and_free_of_control_characters():
    clean = clean_source_user
    assert clean("  Plexus Service ") == "Plexus Service"
    assert clean("") == "" and clean("   ") == ""
    assert clean("x" * 128) == "x" * 128
    for bad in ("x" * 129, "svc\tplexus", "svc\x00", "svc\x85plexus"):
        with pytest.raises(ValueError):
            clean(bad)


async def test_behind_a_proxy_the_trace_goes_to_the_proxy_and_its_password_is_never_shown(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxyuser:proxy-secret-value@proxy.example.com:3128")
    _resolve(monkeypatch, {"proxy.example.com": "203.0.113.99"})
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())

    report = await software_connectivity.check_sources({}, SOURCE)
    sources = {entry["key"]: entry for entry in report["sources"]}

    path = _stages(sources["kev"])["path"]
    trace = path["trace"]
    assert trace["via_proxy"] and trace["target"] == "proxy.example.com:3128" and trace["port"] == 3128
    assert [r["destination"] for r in trace["results"]] == ["203.0.113.99"]
    assert "traced to the proxy, not to www.cisa.gov" in path["detail"]
    assert "through the proxy proxy.example.com:3128" in _stages(sources["kev"])["request"]["message"]
    assert "proxy-secret-value" not in str(report) and "proxyuser" not in str(report)


async def test_behind_a_proxy_a_name_that_does_not_resolve_here_is_only_a_warning(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
    monkeypatch.setenv("APP_SSRF_ALLOW", "api.github.com")
    _resolve(monkeypatch, {HOSTS["github"]: socket.gaierror(socket.EAI_AGAIN, "try again")})
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())

    github = _stages((await _check())["github"])

    assert github["dns"]["status"] == "warn" and "the DNS server did not answer" in github["dns"]["message"]
    assert github["guard"]["status"] == "warn" and "APP_SSRF_ALLOW" in github["guard"]["message"]
    assert github["request"]["status"] == "ok"


async def test_an_http_refusal_still_counts_as_reachable(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch)
    refused = httpx.Response(403, headers={"message": "Request forbidden by administrative rules."})
    _transport(monkeypatch, _Feeds({HOSTS["nvd"]: refused, HOSTS["psirt_api"]: 403, HOSTS["kev"]: 503}))

    sources = await _check()

    nvd = _stages(sources["nvd"])["request"]
    assert nvd["status"] == "warn" and nvd["http_status"] == 403
    assert (
        nvd["message"]
        == "Answered HTTP 403: refused (rate limit or blocked): Request forbidden by administrative rules."
    )
    assert nvd["hint"].startswith("The network works.") and "NVD API key" in nvd["hint"]
    assert _stages(sources["psirt_api"])["request"]["status"] == "ok"
    kev = _stages(sources["kev"])["request"]
    assert kev["status"] == "warn" and "the network works" in kev["message"]


async def test_a_timeout_and_a_tls_failure_are_told_apart(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch)
    try:
        raise ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    except ssl.SSLError as cause:
        tls = httpx.ConnectError("handshake")
        tls.__cause__ = cause
    _transport(
        monkeypatch,
        _Feeds({HOSTS["nvd"]: httpx.ConnectTimeout("timed out"), HOSTS["kev"]: tls}),
    )

    sources = await _check()

    nvd = _stages(sources["nvd"])["request"]
    assert nvd["status"] == "fail" and nvd["error"] == "connect_timeout"
    assert nvd["message"] == "No answer: no answer in time (the connection was not accepted)"
    assert "a firewall probably drops outbound TCP/443" in nvd["hint"]
    kev = _stages(sources["kev"])["request"]
    assert kev["error"] == "tls" and kev["message"] == "No answer: the server's TLS certificate is not trusted"
    assert f"exempt {HOSTS['kev']} from inspection" in kev["hint"] and "certs/trusted-ca/" in kev["hint"]
    assert sources["kev"]["summary"] == "Live request: No answer: the server's TLS certificate is not trusted"


def test_unreachable_kind_classifies_the_known_failures():
    def raised_from(cause: BaseException) -> httpx.ConnectError:
        exc = httpx.ConnectError("failed")
        exc.__cause__ = cause
        return exc

    assert unreachable_kind(httpx.ProxyError("407"))[0] == "proxy"
    assert unreachable_kind(raised_from(ConnectionRefusedError(111, "refused"))) == (
        "refused",
        "the connection was refused",
    )
    assert unreachable_kind(raised_from(socket.gaierror(socket.EAI_NONAME, "x")))[0] == "dns"
    assert unreachable_kind(raised_from(ssl.SSLError(1, "wrong version")))[0] == "tls"
    assert unreachable_kind(httpx.ReadTimeout("slow")) == ("timeout", "no answer in time")
    assert unreachable_kind(httpx.ConnectError("other"))[0] == "connect"
    assert unreachable_kind(net_guard.OutboundRequestError("host 'x' does not resolve"))[0] == "guard"


# ── HTTP API ─────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    _resolve(monkeypatch)
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds())
    return admin_client(monkeypatch, request)


def test_api_check_saves_the_source_address_and_sends_no_secret(admin):
    saved = admin.put(
        "/api/software/settings",
        json={
            "psirt_client_id": "client-id-value",
            "psirt_client_secret": "psirt-secret-value",
            "nvd_api_key": "nvd-api-key-value",
            "cve_enrichment_enabled": True,
        },
    )
    assert saved.status_code == 200, saved.text

    resp = admin.post("/api/software/sources/check", json={"source_address": SOURCE})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["source_address"] == SOURCE and len(body["sources"]) == 6
    assert body["counts"]["ok"] == 6
    for secret in ("psirt-secret-value", "nvd-api-key-value"):
        assert secret not in resp.text
    assert admin.get("/api/software/settings").json()["settings"]["connectivity_source_address"] == SOURCE

    # Omitted: the stored address is used. "" clears it.
    assert admin.post("/api/software/sources/check", json={}).json()["source_address"] == SOURCE
    assert admin.post("/api/software/sources/check", json={"source_address": ""}).json()["source_address"] == ""
    assert admin.get("/api/software/settings").json()["settings"]["connectivity_source_address"] == ""

    bad = admin.post("/api/software/sources/check", json={"source_address": "not-an-address"})
    assert bad.status_code == 400 and "one IPv4 or IPv6 address" in bad.text
    assert admin.put("/api/software/settings", json={"connectivity_source_address": "192.0.2.300"}).status_code == 400
    assert admin.put("/api/software/settings", json={"connectivity_source_address": SOURCE}).status_code == 200


def test_api_check_saves_the_source_user(admin):
    def stored() -> str:
        return admin.get("/api/software/settings").json()["settings"]["connectivity_source_user"]

    assert stored() == ""
    resp = admin.post("/api/software/sources/check", json={"source_address": SOURCE, "source_user": f" {SOURCE_USER} "})
    assert resp.status_code == 200, resp.text
    assert resp.json()["source_user"] == SOURCE_USER and stored() == SOURCE_USER
    # Omitted: the stored user is used. "" clears it.
    assert admin.post("/api/software/sources/check", json={}).json()["source_user"] == SOURCE_USER
    assert admin.post("/api/software/sources/check", json={"source_user": ""}).json()["source_user"] == ""
    assert stored() == ""

    # A bad user saves nothing, the address given with it included.
    bad = admin.post("/api/software/sources/check", json={"source_address": "192.0.2.20", "source_user": "a\x07b"})
    assert bad.status_code == 400 and "control characters" in bad.text
    assert admin.get("/api/software/settings").json()["settings"]["connectivity_source_address"] == SOURCE
    too_long = admin.put("/api/software/settings", json={"connectivity_source_user": "x" * 129})
    assert too_long.status_code == 400 and "at most 128 characters" in too_long.text
    assert admin.put("/api/software/settings", json={"connectivity_source_user": "Plexus Service"}).status_code == 200
    assert stored() == "Plexus Service"


def test_api_check_is_admin_only(admin):
    reader = user_client(admin, "software-reader", features=["software", "software.write"])
    assert reader.post("/api/software/sources/check", json={}).status_code == 403
    # The server's address stays out of the overview every reader gets.
    overview = reader.get("/api/software/overview")
    assert overview.status_code == 200 and "connectivity_source_address" not in overview.json()["settings"]
    assert "connectivity_source_user" not in overview.json()["settings"]


async def test_meraki_advisories_turn_on_the_cisco_hosts_and_nvd_only_with_their_settings(monkeypatch):
    _resolve(monkeypatch)
    _map(monkeypatch)
    _transport(monkeypatch, _Feeds({HOSTS["psirt_token"]: 405, HOSTS["psirt_api"]: 401, HOSTS["meraki_csaf"]: 404}))
    plain = await _check()
    assert not any(plain[key]["enabled"] for key in ("psirt_token", "psirt_api", "meraki_csaf", "nvd"))

    advisories = await _check(raw={"meraki_advisories_enabled": "true"})
    assert all(advisories[key]["enabled"] for key in ("psirt_token", "psirt_api", "meraki_csaf"))
    assert not advisories["nvd"]["enabled"]

    # The Meraki NVD source needs CVE enrichment too: without it Plexus never calls NVD.
    no_enrichment = await _check(raw={"meraki_advisories_enabled": "true", "meraki_nvd_enabled": "true"})
    assert not no_enrichment["nvd"]["enabled"]
    with_nvd = await _check(
        raw={"meraki_advisories_enabled": "true", "meraki_nvd_enabled": "true", "cve_enrichment_enabled": "true"}
    )
    assert with_nvd["nvd"]["enabled"]
    # The NVD setting alone, with the advisories off, adds no host.
    assert not (await _check(raw={"meraki_nvd_enabled": "true"}))["nvd"]["enabled"]
