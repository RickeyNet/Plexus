"""``outbound_http.send_request`` connects to the address the SSRF guard
approved (``PinnedTransport``): the Host header, TLS server name and
certificate check keep the name, and a later DNS answer cannot move the
request. A client that keeps its own ``httpx`` client (the integration API
clients, a sync connection, the IPAM / DHCP adapters) gets the same from
``GuardedTransport`` and ``pinned_transport``. No socket is opened and no
real DNS is asked: the resolver and the network layer are fakes."""

from __future__ import annotations

import asyncio
import gzip
import socket
import zlib

import httpx
import pytest
from netcontrol import saml, sso
from netcontrol.integrations.appgate.client import AppgateClient
from netcontrol.integrations.cato.client import CatoClient
from netcontrol.integrations.cisco_fdm.client import FdmClient
from netcontrol.integrations.fmc.client import FmcClient
from netcontrol.integrations.meraki.client import MerakiClient
from netcontrol.integrations.opnsense.client import OpnsenseClient
from netcontrol.integrations.panorama.client import PanoramaClient
from netcontrol.integrations.software import cve_enrichment
from netcontrol.routes import net_guard, outbound_http
from netcontrol.routes.outbound_http import (
    DEFAULT_MAX_RESPONSE_BYTES,
    ExchangeTimeoutError,
    GuardedTransport,
    GuardRefusedError,
    OutboundRequestError,
    PinnedTransport,
    ResponseTooLargeError,
    guarded_transport,
    pinned_transport,
    send_request,
)
from netcontrol.sync.transport import HttpJsonClient, request_json


class _Recorder(httpx.AsyncBaseTransport):
    """Stands in for the network: records each request, answers 204."""

    def __init__(self, *args, **kwargs):
        self.requests: list[httpx.Request] = []
        self.kwargs = kwargs

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(204)


def _rebinding_resolver(answers: list[str]):
    """Each lookup returns the next answer: a name that rebinds."""
    calls = {"n": 0}

    def fake(host):
        address = answers[min(calls["n"], len(answers) - 1)]
        calls["n"] += 1
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, 0))]

    fake.calls = calls
    return fake


@pytest.fixture
def network(monkeypatch):
    """The transports ``send_request`` builds, with no real network."""
    built: list[_Recorder] = []

    def factory(*args, **kwargs):
        rec = _Recorder(*args, **kwargs)
        built.append(rec)
        return rec

    monkeypatch.setattr(outbound_http.httpx, "AsyncHTTPTransport", factory)
    monkeypatch.setattr(outbound_http, "_env_proxy_applies", lambda url: False)
    # Pools are reused across requests: start and end each test without one.
    outbound_http._POOLED_TRANSPORTS.discard()
    yield built
    outbound_http._POOLED_TRANSPORTS.discard()


@pytest.mark.asyncio
async def test_request_goes_to_the_checked_address_with_the_name_kept(monkeypatch, network):
    resolver = _rebinding_resolver(["192.0.2.10", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    resp = await send_request("POST", "https://hooks.example.com:8443/in?x=1", json={"a": 1}, verify=False)

    assert resp.status_code == 204
    assert resp.request.url.host == "hooks.example.com"  # the caller sees its own URL
    sent = network[0].requests[0]
    assert sent.url.host == "192.0.2.10" and sent.url.port == 8443 and sent.url.path == "/in"
    assert sent.headers["host"] == "hooks.example.com:8443"
    assert sent.extensions["sni_hostname"] == "hooks.example.com"
    assert network[0].kwargs["verify"] is False
    # The name was resolved once, by the guard; the rebinding answer was never used.
    assert resolver.calls["n"] == 1


@pytest.mark.asyncio
async def test_ipv6_answer_is_pinned_and_plain_http_sets_no_sni(monkeypatch, network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["2001:db8::10"]))
    await send_request("GET", "http://hooks.example.com/status")
    sent = network[0].requests[0]
    assert sent.url.host == "2001:db8::10"
    assert sent.headers["host"] == "hooks.example.com"
    assert "sni_hostname" not in sent.extensions


@pytest.mark.asyncio
async def test_a_refused_target_never_reaches_the_network(monkeypatch, network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["fd00:ec2::254"]))
    with pytest.raises(OutboundRequestError, match="cloud metadata"):
        await send_request("GET", "https://imds.example.com/")
    assert network == []


@pytest.mark.asyncio
async def test_a_name_that_does_not_resolve_is_not_sent(monkeypatch, network):
    def fail(host):
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    monkeypatch.setattr(net_guard, "_getaddrinfo", fail)
    with pytest.raises(OutboundRequestError, match="does not resolve"):
        await send_request("GET", "https://gone.example.com/")
    assert network == []


@pytest.mark.asyncio
async def test_pinned_transport_refuses_another_host():
    inner = _Recorder()
    pinned = PinnedTransport("hooks.example.com", [net_guard.ipaddress.ip_address("192.0.2.10")], inner)
    with pytest.raises(OutboundRequestError, match="does not match"):
        await pinned.handle_async_request(httpx.Request("GET", "https://other.example.com/"))
    assert inner.requests == []


class _SomeAddressesDown(_Recorder):
    """Fails with ``error`` for every address in ``down``."""

    def __init__(self, down: set[str], error: type[Exception] = httpx.ConnectError):
        super().__init__()
        self.down = down
        self.error = error
        self.tried: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.tried.append(request.url.host)
        if request.url.host in self.down:
            raise self.error("connect failed")
        return await super().handle_async_request(request)


def _addresses(*texts: str):
    return [net_guard.ipaddress.ip_address(text) for text in texts]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_an_unreachable_address_falls_back_to_the_next_approved_one(error):
    inner = _SomeAddressesDown({"2001:db8::10"}, error)
    pinned = PinnedTransport("hooks.example.com", _addresses("2001:db8::10", "192.0.2.10"), inner)
    resp = await pinned.handle_async_request(httpx.Request("POST", "https://hooks.example.com/in", content=b"x"))
    assert resp.status_code == 204
    assert inner.tried == ["2001:db8::10", "192.0.2.10"]
    assert inner.requests[0].headers["host"] == "hooks.example.com"
    assert inner.requests[0].extensions["sni_hostname"] == "hooks.example.com"


@pytest.mark.asyncio
async def test_all_addresses_down_raises_the_connect_error_after_a_bounded_number_of_tries():
    many = [f"192.0.2.{n}" for n in range(1, 9)]
    inner = _SomeAddressesDown(set(many))
    pinned = PinnedTransport("hooks.example.com", _addresses(*many), inner)
    with pytest.raises(httpx.ConnectError):
        await pinned.handle_async_request(httpx.Request("GET", "http://hooks.example.com/"))
    assert inner.tried == many[: outbound_http.MAX_PINNED_ADDRESSES]


@pytest.mark.asyncio
async def test_an_error_after_connecting_is_not_retried_on_another_address():
    inner = _SomeAddressesDown({"192.0.2.10"}, httpx.ReadTimeout)
    pinned = PinnedTransport("hooks.example.com", _addresses("192.0.2.10", "192.0.2.11"), inner)
    with pytest.raises(httpx.ReadTimeout):
        await pinned.handle_async_request(httpx.Request("POST", "http://hooks.example.com/", content=b"x"))
    assert inner.tried == ["192.0.2.10"]


def test_pinned_transport_needs_an_address():
    with pytest.raises(ValueError):
        PinnedTransport("hooks.example.com", [], _Recorder())


@pytest.mark.asyncio
async def test_a_supplied_transport_is_used_as_it_is(network):
    seen: list[httpx.Request] = []
    mock = httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200))
    await send_request("GET", "https://hooks.example.com/x", transport=mock)
    assert seen[0].url.host == "hooks.example.com"
    assert network == []


def test_environment_proxy_detection(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(outbound_http.urllib.request, "getproxies", lambda: {})
    assert outbound_http._env_proxy_applies("https://hooks.example.com/") is False
    proxies = {"https": "http://proxy.example.com:3128", "no": "skip.example.com"}
    monkeypatch.setattr(outbound_http.urllib.request, "getproxies", lambda: proxies)
    monkeypatch.setenv("no_proxy", "skip.example.com")
    assert outbound_http._env_proxy_applies("https://hooks.example.com/") is True
    assert outbound_http._env_proxy_applies("https://skip.example.com/") is False
    assert outbound_http._env_proxy_applies("http://hooks.example.com/") is False


# ── Identity providers (SAML metadata import, every OIDC request) ────────────


@pytest.mark.asyncio
async def test_an_identity_provider_request_goes_to_the_checked_address(monkeypatch, network):
    resolver = _rebinding_resolver(["192.0.2.20", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    await sso.provider_request("POST", "https://idp.example.com/token", data={"grant_type": "authorization_code"})

    sent = network[0].requests[0]
    assert sent.url.host == "192.0.2.20" and sent.url.path == "/token"
    assert sent.headers["host"] == "idp.example.com"
    assert sent.extensions["sni_hostname"] == "idp.example.com"
    assert sent.headers["content-type"] == "application/x-www-form-urlencoded"
    # The system trust, as a context built once rather than per request.
    assert network[0].kwargs["verify"] is outbound_http._system_trust_context()
    assert resolver.calls["n"] == 1


@pytest.mark.asyncio
async def test_saml_metadata_import_is_pinned(monkeypatch, network):
    resolver = _rebinding_resolver(["192.0.2.21", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    # The stand-in network answers 204, which the import refuses after sending.
    with pytest.raises(saml.SamlError, match="HTTP 204"):
        await saml.fetch_metadata("https://idp.example.com/metadata")

    assert [r.url.host for r in network[0].requests] == ["192.0.2.21"]
    assert resolver.calls["n"] == 1


@pytest.mark.asyncio
async def test_a_refused_identity_provider_address_is_not_sent(monkeypatch, network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["169.254.169.254"]))
    with pytest.raises(sso.SsoError, match="not allowed") as refused:
        await sso.provider_request("GET", "https://idp.example.com/userinfo", code="claims")
    assert refused.value.code == "claims"
    assert network == []


# ── Bounded responses (max_bytes, total_timeout_s) ───────────────────────────


def _answering(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_bounded_response_within_the_limit_reads_like_a_normal_one(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    transport = _answering(lambda request: httpx.Response(200, json={"version": "1.2.3"}))

    resp = await send_request("GET", "https://peer.example.com/api", transport=transport, max_bytes=1024)

    assert resp.status_code == 200
    assert resp.json() == {"version": "1.2.3"}
    assert resp.request.url.host == "peer.example.com"


@pytest.mark.asyncio
async def test_bounded_response_past_the_limit_is_refused_before_it_is_all_read(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    sent = {"chunks": 0}

    async def endless():
        while True:
            sent["chunks"] += 1
            yield b"x" * 1024

    transport = _answering(lambda request: httpx.Response(200, content=endless()))

    with pytest.raises(ResponseTooLargeError):
        await send_request("GET", "https://peer.example.com/api", transport=transport, max_bytes=4096)
    assert sent["chunks"] <= 6
    # It is an httpx error, so a caller's transport-failure handling covers it.
    assert issubclass(ResponseTooLargeError, httpx.HTTPError)


@pytest.mark.asyncio
async def test_bounded_response_counts_decoded_bytes(monkeypatch):
    """A small compressed body that inflates past the limit is refused, and
    one within it is returned decoded once."""
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))

    def gz(payload: bytes):
        return lambda request: httpx.Response(200, content=gzip.compress(payload), headers={"content-encoding": "gzip"})

    with pytest.raises(ResponseTooLargeError):
        await send_request(
            "GET", "https://peer.example.com/api", transport=_answering(gz(b"0" * 500_000)), max_bytes=10_000
        )
    resp = await send_request(
        "GET", "https://peer.example.com/api", transport=_answering(gz(b'{"ok": true}')), max_bytes=10_000
    )
    assert resp.json() == {"ok": True}


@pytest.mark.asyncio
async def test_bounded_request_asks_for_an_uncompressed_answer_unless_the_caller_chose(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    seen: list[str] = []

    def handler(request):
        seen.append(request.headers.get("accept-encoding", ""))
        return httpx.Response(200, text="ok")

    await send_request("GET", "https://peer.example.com/api", transport=_answering(handler))
    await send_request(
        "GET", "https://peer.example.com/api", transport=_answering(handler), headers={"accept-encoding": "gzip"}
    )
    assert seen == ["identity", "gzip"]


@pytest.mark.asyncio
@pytest.mark.parametrize("truncate", [False, True])
async def test_a_compressed_answer_is_never_expanded_past_the_limit(monkeypatch, truncate):
    """A server that compresses anyway: a small gzip body that expands far
    past the limit is decoded no more than the limit at a time."""
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    bomb = gzip.compress(b"\0" * (32 * 1024 * 1024))
    largest = {"n": 0}
    real = outbound_http.zlib.decompressobj

    class Recording:
        def __init__(self, *args):
            self._inner = real(*args)

        def decompress(self, data, max_length=0):
            out = self._inner.decompress(data, max_length)
            largest["n"] = max(largest["n"], len(out))
            return out

        @property
        def unconsumed_tail(self):
            return self._inner.unconsumed_tail

    monkeypatch.setattr(outbound_http.zlib, "decompressobj", Recording)

    async def streamed():
        # Streamed, as from a network, so httpx does not read it up front.
        for start in range(0, len(bomb), 4096):
            yield bomb[start : start + 4096]

    transport = _answering(
        lambda request: httpx.Response(200, content=streamed(), headers={"content-encoding": "gzip"})
    )

    if truncate:
        resp = await send_request(
            "GET", "https://peer.example.com/api", transport=transport, max_bytes=10_000, truncate=True
        )
        assert len(resp.content) == 10_000
    else:
        with pytest.raises(ResponseTooLargeError):
            await send_request("GET", "https://peer.example.com/api", transport=transport, max_bytes=10_000)
    assert 0 < largest["n"] <= 10_001


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("encoding", "compress"), [("gzip", gzip.compress), ("deflate", zlib.compress)]
)
async def test_a_streamed_compressed_answer_within_the_limit_is_decoded_once(monkeypatch, encoding, compress):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    packed = compress(b'{"ok": true}')

    async def streamed():
        yield packed[:5]
        yield packed[5:]

    transport = _answering(
        lambda request: httpx.Response(200, content=streamed(), headers={"content-encoding": encoding})
    )

    resp = await send_request("GET", "https://peer.example.com/api", transport=transport, max_bytes=10_000)
    assert resp.json() == {"ok": True}
    assert "content-encoding" not in resp.headers


@pytest.mark.asyncio
async def test_an_answer_in_an_encoding_that_is_not_read_is_refused(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    async def streamed():
        yield b"\x8b\x00"

    transport = _answering(
        lambda request: httpx.Response(200, content=streamed(), headers={"content-encoding": "br"})
    )

    with pytest.raises(httpx.DecodingError):
        await send_request("GET", "https://peer.example.com/api", transport=transport, max_bytes=10_000)


@pytest.mark.asyncio
async def test_total_timeout_ends_a_response_that_trickles(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))

    async def trickle():
        while True:
            await asyncio.sleep(0.01)
            yield b"x"

    transport = _answering(lambda request: httpx.Response(200, content=trickle()))

    with pytest.raises(TimeoutError) as ended:
        await send_request(
            "GET", "https://peer.example.com/api", transport=transport, max_bytes=1_000_000, total_timeout_s=0.2
        )
    # Also an httpx timeout, so a caller's transport-failure handling covers it.
    assert isinstance(ended.value, ExchangeTimeoutError)
    assert isinstance(ended.value, httpx.TimeoutException)
    assert ended.value.request.url.host == "peer.example.com"


def _endless(sent: dict, chunk: int = 1024):
    async def body():
        while True:
            sent["chunks"] += 1
            yield b"x" * chunk

    return _answering(lambda request: httpx.Response(200, content=body()))


@pytest.mark.asyncio
async def test_a_caller_that_names_no_limit_gets_the_default_one(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    sent = {"chunks": 0}
    chunk = 64 * 1024

    with pytest.raises(ResponseTooLargeError):
        await send_request("POST", "https://hooks.example.com/in", transport=_endless(sent, chunk))

    assert sent["chunks"] <= DEFAULT_MAX_RESPONSE_BYTES // chunk + 2


@pytest.mark.asyncio
async def test_truncate_cuts_a_long_answer_and_keeps_the_status(monkeypatch):
    """A sender that only delivers does not fail a delivered message over
    the size of the answer; it stops reading at the limit."""
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    sent = {"chunks": 0}

    resp = await send_request(
        "POST", "https://hooks.example.com/in", transport=_endless(sent), max_bytes=4096, truncate=True
    )

    assert resp.status_code == 200
    assert resp.content == b"x" * 4096
    assert sent["chunks"] <= 6


@pytest.mark.asyncio
async def test_an_exchange_without_a_deadline_of_its_own_still_ends(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    monkeypatch.setattr(outbound_http, "MIN_TOTAL_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(outbound_http, "TOTAL_TIMEOUT_FACTOR", 2)

    async def trickle():
        while True:
            await asyncio.sleep(0.01)
            yield b"x"

    transport = _answering(lambda request: httpx.Response(200, content=trickle()))

    with pytest.raises(ExchangeTimeoutError, match="0.2 seconds"):
        await send_request("GET", "https://hooks.example.com/in", transport=transport, timeout_s=0.1)


@pytest.mark.asyncio
async def test_an_identity_provider_answer_past_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.21"]))
    big = _answering(lambda request: httpx.Response(200, content=b"x" * (sso.MAX_RESPONSE_BYTES + 1)))

    with pytest.raises(sso.SsoError, match="too large") as refused:
        await sso.provider_request("GET", "https://idp.example.com/jwks", transport=big, code="token")
    assert refused.value.code == "token"


# ── Reused TLS contexts and connection pools ─────────────────────────────────


class _ClosableRecorder(_Recorder):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


@pytest.fixture
def pooled_network(monkeypatch):
    """Like ``network``, with transports that count their closes."""
    built: list[_ClosableRecorder] = []

    def factory(*args, **kwargs):
        rec = _ClosableRecorder(*args, **kwargs)
        built.append(rec)
        return rec

    monkeypatch.setattr(outbound_http.httpx, "AsyncHTTPTransport", factory)
    monkeypatch.setattr(outbound_http, "_env_proxy_applies", lambda url: False)
    outbound_http._POOLED_TRANSPORTS.discard()
    yield built
    outbound_http._POOLED_TRANSPORTS.discard()


@pytest.mark.asyncio
async def test_two_requests_with_the_same_settings_share_one_pool(monkeypatch, pooled_network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))

    await send_request("POST", "https://hooks.example.com/in", content=b"a")
    await send_request("POST", "https://hooks.example.com/in", content=b"b")

    assert len(pooled_network) == 1
    assert [r.url.host for r in pooled_network[0].requests] == ["192.0.2.10", "192.0.2.10"]
    # The request's client closing does not close the shared pool.
    assert pooled_network[0].closed == 0


@pytest.mark.asyncio
async def test_different_tls_settings_or_hosts_never_share_a_pool(monkeypatch, pooled_network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))

    await send_request("GET", "https://hooks.example.com/x")
    await send_request("GET", "https://hooks.example.com/x", verify=False)
    # Same address, another name: its own pool (the TLS name differs).
    await send_request("GET", "https://other.example.com/x")
    await send_request("GET", "http://hooks.example.com/x")
    await send_request("GET", "https://hooks.example.com:8443/x")

    assert len(pooled_network) == 5
    assert pooled_network[1].kwargs["verify"] is False
    assert all(len(rec.requests) == 1 for rec in pooled_network)


@pytest.mark.asyncio
async def test_a_new_dns_answer_gets_a_new_pool_and_a_refused_one_is_never_sent(monkeypatch, pooled_network):
    resolver = _rebinding_resolver(["192.0.2.10", "192.0.2.11", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    await send_request("GET", "https://hooks.example.com/x")
    await send_request("GET", "https://hooks.example.com/x")
    with pytest.raises(OutboundRequestError):
        await send_request("GET", "https://hooks.example.com/x")

    # Each request was checked on its own; the pool opened to the first
    # answer never served the second, and the refused one reached nothing.
    assert resolver.calls["n"] == 3
    assert [[r.url.host for r in rec.requests] for rec in pooled_network] == [["192.0.2.10"], ["192.0.2.11"]]


@pytest.mark.asyncio
async def test_a_context_the_caller_built_is_not_pooled(monkeypatch, pooled_network):
    import ssl

    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    own = ssl.create_default_context()

    await send_request("GET", "https://hooks.example.com/x", verify=own)
    await send_request("GET", "https://hooks.example.com/x", verify=own)

    assert len(pooled_network) == 2
    # Each request's own transport is closed with it.
    assert [rec.closed for rec in pooled_network] == [1, 1]


@pytest.mark.asyncio
async def test_a_dropped_pool_stays_open_until_its_request_ends(monkeypatch, pooled_network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    monkeypatch.setattr(outbound_http._POOLED_TRANSPORTS, "max_entries", 1)
    started, finish = asyncio.Event(), asyncio.Event()

    async def handle(self, request):
        self.requests.append(request)
        if request.headers.get("host", "").startswith("slow."):
            started.set()
            await finish.wait()
        return httpx.Response(204)

    monkeypatch.setattr(_ClosableRecorder, "handle_async_request", handle)
    in_flight = asyncio.create_task(send_request("GET", "https://slow.example.com/x"))
    await asyncio.wait_for(started.wait(), 30)
    # Another target pushes the slow request's pool out of the cache.
    await send_request("GET", "https://other.example.com/x")
    await asyncio.sleep(0)
    assert len(outbound_http._POOLED_TRANSPORTS) == 1
    assert pooled_network[0].closed == 0

    finish.set()
    assert (await in_flight).status_code == 204
    assert pooled_network[0].closed == 1


def test_tls_verify_builds_one_context_per_bundle(monkeypatch):
    import ssl

    built: list[str] = []

    def fake_context(*, cadata):
        built.append(cadata)
        return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

    monkeypatch.setattr(outbound_http.ssl, "create_default_context", fake_context)
    outbound_http._SSL_CONTEXTS.clear()
    try:
        first = outbound_http.tls_verify(True, "-----BEGIN CERTIFICATE-----\nAAAA\n")
        again = outbound_http.tls_verify(True, "-----BEGIN CERTIFICATE-----\nAAAA\n")
        other = outbound_http.tls_verify(True, "-----BEGIN CERTIFICATE-----\nBBBB\n")
    finally:
        outbound_http._SSL_CONTEXTS.clear()

    assert first is again
    assert other is not first
    assert len(built) == 2
    assert outbound_http.tls_verify(False, "-----BEGIN CERTIFICATE-----\nAAAA\n") is False
    assert outbound_http.tls_verify(True, "") is True


def test_a_bundle_that_does_not_parse_still_raises_and_is_not_cached():
    import ssl

    with pytest.raises(ssl.SSLError):
        outbound_http.tls_verify(True, "-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n")
    with pytest.raises(ssl.SSLError):
        outbound_http.tls_verify(True, "-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n")


@pytest.mark.asyncio
async def test_the_pool_is_bounded_and_closes_what_it_drops(monkeypatch, pooled_network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.10"]))
    monkeypatch.setattr(outbound_http._POOLED_TRANSPORTS, "max_entries", 2)

    for name in ("a", "b", "c"):
        await send_request("GET", f"https://{name}.example.com/x")
    await asyncio.sleep(0)  # the drop's close runs as a task

    assert len(outbound_http._POOLED_TRANSPORTS) == 2
    assert [rec.closed for rec in pooled_network] == [1, 0, 0]


# ── Clients that keep their own httpx client (GuardedTransport) ──────────────


def _resolver_rounds(*rounds: list[str]):
    """Each lookup returns the next list of addresses (the last one again)."""
    calls = {"n": 0}

    def fake(host):
        answer = rounds[min(calls["n"], len(rounds) - 1)]
        calls["n"] += 1
        return [
            (socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))
            for address in answer
        ]

    fake.calls = calls
    return fake


@pytest.mark.asyncio
async def test_a_kept_client_sends_every_request_to_a_checked_address(monkeypatch, network):
    resolver = _rebinding_resolver(["192.0.2.30", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    async with httpx.AsyncClient(transport=GuardedTransport(verify=False)) as client:
        for _ in range(3):
            resp = await client.get("https://api.example.com:8443/v1/items")
            assert resp.status_code == 204
            assert resp.request.url.host == "api.example.com"

    assert len(network) == 1  # one connection pool for the one host
    assert len(network[0].requests) == 3
    for sent in network[0].requests:
        assert sent.url.host == "192.0.2.30" and sent.url.port == 8443
        assert sent.headers["host"] == "api.example.com:8443"
        assert sent.extensions["sni_hostname"] == "api.example.com"
    assert network[0].kwargs["verify"] is False
    # One lookup, by the guard. Its answer is reused and httpx resolves nothing.
    assert resolver.calls["n"] == 1


@pytest.mark.asyncio
async def test_a_kept_client_checks_the_host_again_and_refuses_a_rebound_name(monkeypatch, network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.30", "169.254.169.254"]))
    monkeypatch.setattr(outbound_http, "GUARD_REUSE_SECONDS", 0.0)

    async with httpx.AsyncClient(transport=GuardedTransport()) as client:
        await client.get("https://api.example.com/v1")
        with pytest.raises(GuardRefusedError, match="cloud metadata") as refused:
            await client.get("https://api.example.com/v1")

    # A client's handling of a host it cannot reach covers the refusal.
    assert isinstance(refused.value, httpx.ConnectError)
    assert isinstance(refused.value, OutboundRequestError)
    assert [sent.url.host for sent in network[0].requests] == ["192.0.2.30"]


@pytest.mark.asyncio
async def test_a_kept_client_stays_on_its_address_while_the_guard_approves_it(monkeypatch, network):
    resolver = _resolver_rounds(
        ["192.0.2.31", "192.0.2.32"],
        ["192.0.2.33", "192.0.2.32", "192.0.2.31"],  # the same addresses in a new order, and one more
        ["192.0.2.33", "192.0.2.32"],  # the address in use is gone
    )
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)
    monkeypatch.setattr(outbound_http, "GUARD_REUSE_SECONDS", 0.0)

    async with httpx.AsyncClient(transport=GuardedTransport()) as client:
        for _ in range(3):
            await client.get("https://api.example.com/v1")

    assert [sent.url.host for sent in network[0].requests] == ["192.0.2.31", "192.0.2.31", "192.0.2.32"]
    assert resolver.calls["n"] == 3


@pytest.mark.asyncio
async def test_a_kept_client_does_not_send_to_a_name_without_an_address(monkeypatch, network):
    def fail(host):
        raise socket.gaierror(socket.EAI_NONAME, "unknown")

    monkeypatch.setattr(net_guard, "_getaddrinfo", fail)
    monkeypatch.setenv("APP_SSRF_ALLOW", "quiet.example.com")  # the guard lets the name through

    async with httpx.AsyncClient(transport=GuardedTransport()) as client:
        with pytest.raises(GuardRefusedError, match="does not resolve"):
            await client.get("https://quiet.example.com/v1")
    assert network == []


@pytest.mark.asyncio
async def test_a_kept_client_has_one_pool_per_host_name_and_closes_them(monkeypatch, pooled_network):
    monkeypatch.setattr(net_guard, "_getaddrinfo", _rebinding_resolver(["192.0.2.30"]))

    async with httpx.AsyncClient(transport=GuardedTransport()) as client:
        for name in ("a", "b", "a"):
            await client.get(f"https://{name}.example.com/v1")

    # Both names share an address; neither request reuses the other's connections.
    assert [len(rec.requests) for rec in pooled_network] == [2, 1]
    assert [rec.closed for rec in pooled_network] == [1, 1]


def test_guarded_transport_leaves_a_proxied_client_to_httpx(monkeypatch):
    monkeypatch.setattr(outbound_http, "_env_proxy_applies", lambda url: True)
    assert guarded_transport("https://api.example.com") is None
    assert pinned_transport("https://api.example.com/x", _addresses("192.0.2.30")) is None
    monkeypatch.setattr(outbound_http, "_env_proxy_applies", lambda url: False)
    assert isinstance(guarded_transport("https://api.example.com", False), GuardedTransport)
    assert pinned_transport("https://api.example.com/x", []) is None


@pytest.mark.asyncio
async def test_the_shared_json_request_goes_to_the_checked_address(monkeypatch, network):
    resolver = _rebinding_resolver(["192.0.2.40", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    body = await request_json("GET", "https://ipam.example.com/api/prefixes", params={"limit": 5}, verify=False)

    assert body == {}
    sent = network[0].requests[0]
    assert sent.url.host == "192.0.2.40" and sent.url.params["limit"] == "5"
    assert sent.headers["host"] == "ipam.example.com"
    assert resolver.calls["n"] == 1


@pytest.mark.asyncio
async def test_a_sync_connection_sends_to_the_checked_address(monkeypatch, network):
    resolver = _rebinding_resolver(["192.0.2.41", "169.254.169.254"])
    monkeypatch.setattr(net_guard, "_getaddrinfo", resolver)

    async with HttpJsonClient("https://netbox.example.com", verify=False, guard=_accept) as client:
        assert await client.get("api/status") == {}

    assert network[0].requests[0].url.host == "192.0.2.41"
    assert resolver.calls["n"] == 1


async def _accept(url: str) -> None:
    return None


_KEPT_CLIENTS = {
    "appgate": lambda: AppgateClient("https://sdp.example.com", "svc-plexus", "example-password"),
    "cato": lambda: CatoClient("example-key"),
    "cisco_fdm": lambda: FdmClient("fw.example.com", "svc-plexus", "example-password"),
    "fmc": lambda: FmcClient("https://fmc.example.com", "svc-plexus", "example-password"),
    "meraki": lambda: MerakiClient("example-key"),
    "opnsense": lambda: OpnsenseClient("https://opn.example.com", "example-key", "example-secret"),
    "panorama": lambda: PanoramaClient("https://pano.example.com", api_key="example-key"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_KEPT_CLIENTS))
async def test_an_integration_client_sends_through_the_guarded_transport(name, network):
    client = _KEPT_CLIENTS[name]()
    try:
        http = await client._ensure_client()
        assert isinstance(http._transport, GuardedTransport)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_the_cve_feed_client_sends_through_the_guarded_transport(network):
    client = cve_enrichment._client(5.0, None, "https://nvd.example.com/rest/json/cves/2.0")
    try:
        assert isinstance(client._transport, GuardedTransport)
    finally:
        await client.aclose()
