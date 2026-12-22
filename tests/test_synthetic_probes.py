"""Synthetic probes (netcontrol/synthetic_probes.py, routes/db/synthetic_probes.py,
netcontrol/routes/synthetic_probes.py).

* pure logic  - field and option validation, ``expected_status``, the DNS
                packet code (compression included), the state machine
* checks      - HTTP through a mock transport, TCP and TLS against local
                sockets, DNS and ICMP with fake transports, the guard
* stored path - a check updates state, rollup and alerts; a host-linked
                probe raises after N failures and resolves on recovery; a
                hostless one goes to the notification channels; a
                suppression holds the alert; the certificate window; the
                scheduler claims due probes once
* API         - admin-only changes, monitoring reads, object scope, 400 /
                404 / 409, results and summary

No test sends real DNS, HTTP, TCP (beyond 127.0.0.1) or ICMP traffic.
Invented names and documentation addresses only.
"""

from __future__ import annotations

import asyncio
import ssl
import struct
from datetime import UTC, datetime, timedelta

import httpx
import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from netcontrol import synthetic_probes as sp
from netcontrol.routes import synthetic_probes as probe_routes, topology_availability

from mcp_helpers import admin_client, user_client

NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """Loops idle (monitoring off), no cooldown, and recorders for the
    alert-created hook and the notification channels."""
    sent: dict[str, list[dict]] = {"hook": [], "channels": [], "resolved": []}

    async def _hook(alert: dict) -> None:
        sent["hook"].append(alert)

    async def _resolved(alert: dict) -> None:
        sent["resolved"].append(alert)

    async def _channels(event: dict) -> None:
        sent["channels"].append(event)

    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(db_monitoring, "_alert_resolved_hook", _resolved)
    monkeypatch.setattr(topology_availability.notification_channels, "on_alert_created", _channels)
    return sent


def _fake_check(results: list[dict]):
    """A ``run_check`` replacement answering ``results`` in order."""
    queue = list(results)

    async def _run(probe, *, icmp_privileged=False):
        return queue.pop(0)

    return _run


def _up(latency: float = 10.0, **extra) -> dict:
    return sp.check_result("up", "HTTP 200", latency_ms=latency, **extra)


def _down(detail: str = "HTTP 503") -> dict:
    return sp.check_result("down", detail)


# ── Validation ───────────────────────────────────────────────────────────────


def test_validate_fills_defaults():
    out = sp.validate_probe({"name": " Portal ", "probe_type": "http", "target": "https://portal.example.com/health"})
    assert out["name"] == "Portal"
    assert out["interval_seconds"] == 60 and out["timeout_seconds"] == 5 and out["failures_to_alert"] == 2
    assert out["severity"] == "critical" and out["enabled"] is True and out["options"] == {}
    assert out["port"] is None and out["latency_warn_ms"] is None


@pytest.mark.parametrize(
    "body, reason",
    [
        ({"probe_type": "http", "target": "https://user:secret@portal.example.com/"}, "user name or password"),
        ({"probe_type": "http", "target": "ftp://files.example.com/"}, "http:// or https://"),
        ({"probe_type": "http", "target": "https://portal.example.com/", "options": {"follow": True}}, "unknown"),
        (
            {
                "probe_type": "http",
                "target": "https://a.example.com/",
                "options": {"method": "HEAD", "body_contains": "x"},
            },
            "method GET",
        ),
        (
            {"probe_type": "http", "target": "https://a.example.com/", "options": {"expected_status": "099"}},
            "100 to 599",
        ),
        ({"probe_type": "tcp", "target": "db.example.com"}, "port is required"),
        ({"probe_type": "tcp", "target": "db.example.com", "port": 70000}, "port"),
        ({"probe_type": "tcp", "target": "bad host!", "port": 22}, "host name"),
        ({"probe_type": "dns", "target": "example.com", "options": {"record_type": "MX"}}, "only A and AAAA"),
        ({"probe_type": "dns", "target": "example.com", "options": {"server": "dns.example.com"}}, "IP address"),
        ({"probe_type": "icmp", "target": "192.0.2.1", "options": {"count": 11}}, "count"),
        ({"probe_type": "icmp", "target": "192.0.2.1", "interval_seconds": 10}, "interval_seconds"),
        ({"probe_type": "icmp", "target": "192.0.2.1", "latency_warn_ms": 0}, "latency_warn_ms"),
        ({"probe_type": "icmp", "target": "192.0.2.1", "severity": "info"}, "severity"),
        ({"probe_type": "snmp", "target": "192.0.2.1"}, "probe_type"),
        ({"probe_type": "icmp", "target": "192.0.2.1", "enabled": "yes"}, "enabled"),
    ],
)
def test_validate_refuses(body, reason):
    with pytest.raises(sp.ProbeValidationError, match=reason):
        sp.validate_probe({"name": "p", **body})


def test_validate_update_keeps_and_resets_by_type():
    current = sp.validate_probe(
        {"name": "db", "probe_type": "tcp", "target": "db.example.com", "port": 5432, "options": {"tls": True}}
    )
    changed = sp.validate_probe({"interval_seconds": 120}, current)
    assert changed["port"] == 5432 and changed["options"] == {"tls": True} and changed["interval_seconds"] == 120
    retyped = sp.validate_probe({"probe_type": "icmp"}, current)
    assert retyped["port"] is None and retyped["options"] == {}


def test_expected_status_parsing():
    assert sp.parse_expected_status("200,301-302") == [(200, 200), (301, 302)]
    assert sp.status_expected(302, sp.parse_expected_status("200, 301 - 302"))
    assert not sp.status_expected(404, sp.parse_expected_status("200-399"))
    for bad in ("", "abc", "300-200", "2000", "200,", "600"):
        with pytest.raises(sp.ProbeValidationError):
            sp.parse_expected_status(bad)


# ── DNS packets ──────────────────────────────────────────────────────────────


def _name(*labels: str) -> bytes:
    return b"".join(bytes([len(label)]) + label.encode() for label in labels) + b"\x00"


def _record(name: bytes, rtype: int, rdata: bytes) -> bytes:
    return name + struct.pack("!HHIH", rtype, 1, 300, len(rdata)) + rdata


def _response(txid: int, qtype: int, answers: list[bytes], *, flags: int = 0x8180) -> bytes:
    header = struct.pack("!HHHHHH", txid, flags, 1, len(answers), 0, 0)
    question = _name("www", "example", "com") + struct.pack("!HH", qtype, 1)
    return header + question + b"".join(answers)


PTR_QNAME = b"\xc0\x0c"  # a pointer to the question name at offset 12


def test_build_query():
    query = sp.build_dns_query("www.example.com", "AAAA", 0x1234)
    assert query[:12] == struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    assert query[12:] == _name("www", "example", "com") + struct.pack("!HH", 28, 1)
    with pytest.raises(sp.DnsError):
        sp.build_dns_query("a" * 64 + ".example.com", "A", 1)


def test_parse_answers_with_compression():
    # The CNAME target is "edge" + a pointer to "example.com" (offset 16).
    cname = _record(PTR_QNAME, 5, b"\x04edge\xc0\x10")
    a_record = _record(b"\x04edge\xc0\x10", 1, bytes([192, 0, 2, 7]))
    aaaa = _record(PTR_QNAME, 28, bytes.fromhex("20010db8000000000000000000000001"))
    mx = _record(PTR_QNAME, 15, struct.pack("!H", 10) + b"\x04mail\xc0\x10")
    txt = _record(PTR_QNAME, 16, b"\x05hello\x06 world")
    soa = _record(
        PTR_QNAME, 6, b"\x03ns1\xc0\x10" + b"\x0ahostmaster\xc0\x10" + struct.pack("!IIIII", 7, 3600, 600, 86400, 60)
    )
    unknown = _record(PTR_QNAME, 99, b"xx")
    parsed = sp.parse_dns_response(_response(0xBEEF, 1, [cname, a_record, aaaa, mx, txt, soa, unknown]))
    assert parsed.txid == 0xBEEF and parsed.rcode == 0 and not parsed.truncated
    assert parsed.answers == [
        ("CNAME", "edge.example.com"),
        ("A", "192.0.2.7"),
        ("AAAA", "2001:db8::1"),
        ("MX", "10 mail.example.com"),
        ("TXT", "hello world"),
        ("SOA", "ns1.example.com hostmaster.example.com 7 3600 600 86400 60"),
    ]


def test_parse_refuses_malformed():
    loop = _response(1, 1, [_record(b"\xc0\x1d", 1, b"\x01\x02\x03\x04")])
    loop = loop[:29] + b"\xc0\x1d" + loop[31:]  # a pointer to itself
    for bad in (b"\x00" * 5, struct.pack("!HHHHHH", 1, 0x0100, 0, 0, 0, 0), loop, _response(1, 1, [b"\xc0\x0c\x00"])):
        with pytest.raises(sp.DnsError):
            sp.parse_dns_response(bad)
    assert sp.parse_dns_response(_response(1, 1, [], flags=0x8183)).rcode == 3
    assert sp.parse_dns_response(_response(1, 1, [], flags=0x8380)).truncated


# ── State machine ────────────────────────────────────────────────────────────


def _probe(**overrides) -> dict:
    probe = {
        "id": 7,
        "name": "Portal",
        "probe_type": "http",
        "target": "https://portal.example.com/",
        "failures_to_alert": 2,
        "severity": "critical",
        "latency_warn_ms": None,
        "options": {},
        "status": "unknown",
        "consecutive_failures": 0,
        "latency_streak": 0,
        "alert_down": False,
        "alert_latency": False,
        "alert_cert": False,
        "cert_expires_at": None,
    }
    probe.update(overrides)
    return probe


def _step(probe: dict, result: dict, now: datetime = NOW) -> tuple[dict, list]:
    new_state, actions = sp.evaluate_check(probe, result, now)
    probe.update(new_state)
    return new_state, [(a.action, a.kind) for a in actions]


def test_down_after_n_failures_and_recovery():
    probe = _probe()
    assert _step(probe, _down())[1] == [] and probe["status"] == "unknown" and probe["consecutive_failures"] == 1
    new_state, actions = _step(probe, _down())
    assert actions == [("raise", "down")] and probe["status"] == "down" and new_state["status_since"] == NOW
    assert _step(probe, _down())[1] == []  # raised once per episode
    assert _step(probe, _up())[1] == [("resolve", "down")]
    assert probe["status"] == "up" and probe["consecutive_failures"] == 0 and not probe["alert_down"]


def test_latency_streak():
    probe = _probe(latency_warn_ms=100.0, failures_to_alert=3, status="up")
    assert _step(probe, _up(150))[1] == [] and probe["latency_streak"] == 1
    assert _step(probe, _up(150))[1] == []
    assert _step(probe, _up(150))[1] == [("raise", "latency")]
    assert _step(probe, _up(150))[1] == []
    assert _step(probe, _up(50))[1] == [("resolve", "latency")]
    # A failed check clears the streak (the down alert covers it).
    _step(probe, _up(150)), _step(probe, _up(150)), _step(probe, _up(150))
    assert probe["alert_latency"]
    assert _step(probe, _down())[1] == [("resolve", "latency")]


def test_certificate_window():
    probe = _probe(status="up", options={"cert_warn_days": 21})
    far = NOW + timedelta(days=90)
    near = NOW + timedelta(days=10)
    assert _step(probe, _up(cert_expires_at=far))[1] == []
    new_state, actions = _step(probe, _up(cert_expires_at=near))
    assert actions == [("raise", "cert")] and new_state["cert_expires_at"] == near
    assert _step(probe, _up(cert_expires_at=near))[1] == []
    # A failed check reads no certificate: the stored one is kept, nothing resolves.
    new_state, actions = _step(probe, _down())
    assert actions == [] and new_state["cert_expires_at"] == near
    assert _step(probe, _up(cert_expires_at=far))[1] == [("resolve", "cert")]
    # No certificate alert at 0 days, nor on plain http.
    assert _step(_probe(options={"cert_warn_days": 0}), _up(cert_expires_at=near))[1] == []
    assert _step(_probe(target="http://portal.example.com/"), _up(cert_expires_at=near))[1] == []


def test_loss_only_for_icmp():
    result = sp.check_result("up", "0% loss", latency_ms=1.0, packet_loss_pct=0.0)
    assert sp.evaluate_check(_probe(probe_type="icmp"), result, NOW)[0]["last_packet_loss_pct"] == 0.0
    assert sp.evaluate_check(_probe(), result, NOW)[0]["last_packet_loss_pct"] is None


# ── Checks ───────────────────────────────────────────────────────────────────


def _http_probe(**options) -> dict:
    return {
        "probe_type": "http",
        "target": "https://portal.example.com/health",
        "timeout_seconds": 5,
        "options": options,
    }


async def test_http_check_status_and_body():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/missing":
            return httpx.Response(503, text="maintenance")
        return httpx.Response(200, text="status: all systems ok")

    transport = httpx.MockTransport(handler)
    up = await sp.check_http(_http_probe(), transport=transport)
    assert up["status"] == "up" and up["detail"] == "HTTP 200" and up["latency_ms"] is not None
    body_ok = await sp.check_http(_http_probe(body_contains="systems ok"), transport=transport)
    assert body_ok["status"] == "up"
    body_bad = await sp.check_http(_http_probe(body_contains="degraded"), transport=transport)
    assert body_bad == {**body_bad, "status": "down", "detail": "body does not contain the expected text"}
    missing = {**_http_probe(), "target": "https://portal.example.com/missing"}
    down = await sp.check_http(missing, transport=transport)
    assert down["status"] == "down" and down["detail"] == "HTTP 503" and "maintenance" not in str(down)
    accepted = await sp.check_http({**missing, "options": {"expected_status": "500-599"}}, transport=transport)
    assert accepted["status"] == "up"
    head = await sp.check_http(_http_probe(method="HEAD"), transport=transport)
    assert head["status"] == "up" and seen[-1].method == "HEAD"
    assert seen[0].headers["user-agent"].startswith("Plexus-Probe")


async def test_http_check_failures_are_short_and_safe():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("[Errno 111] Connection refused")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    refused = await sp.check_http(_http_probe(), transport=httpx.MockTransport(refuse))
    assert refused == {**refused, "status": "down", "detail": "connection refused", "latency_ms": None}
    timeout = await sp.check_http(_http_probe(), transport=httpx.MockTransport(slow))
    assert timeout["detail"] == "timeout"
    assert sp.error_detail(ssl.SSLCertVerificationError("certificate verify failed")) == "certificate verify failed"


async def test_the_guard_refuses_metadata_targets():
    with pytest.raises(sp.ProbeValidationError):
        sp.validate_probe({"name": "m", "probe_type": "http", "target": "http://user@169.254.169.254/"})
    meta = {"probe_type": "http", "target": "http://169.254.169.254/latest/meta-data/", "timeout_seconds": 2}
    refused = await sp.run_check(meta)
    assert refused["status"] == "down" and refused["detail"].startswith("refused by the outbound address guard")
    for probe in (
        {"probe_type": "icmp", "target": "169.254.169.254", "timeout_seconds": 1, "options": {"count": 1}},
        {"probe_type": "tcp", "target": "169.254.169.254", "port": 80, "timeout_seconds": 1, "options": {}},
        {"probe_type": "dns", "target": "example.com", "timeout_seconds": 1, "options": {"server": "169.254.169.254"}},
    ):
        result = await sp.run_check(probe)
        assert result["detail"].startswith("refused by the outbound address guard"), probe


def _self_signed(days: int) -> tuple[bytes, bytes, bytes]:
    """(cert PEM, key PEM, cert DER) of a self-signed certificate for
    portal.example.com that expires in ``days``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "portal.example.com")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("portal.example.com")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return pem, key_pem, cert.public_bytes(serialization.Encoding.DER)


def test_certificate_expiry_from_the_connection():
    _pem, _key, der = _self_signed(10)

    class _Ssl:
        def getpeercert(self, binary_form=False):
            return der

    expires = sp._cert_expiry_of_ssl_object(_Ssl())
    assert expires is not None and timedelta(days=9) < expires - datetime.now(UTC) <= timedelta(days=10)
    assert sp._cert_expiry_of_ssl_object(None) is None
    assert sp.cert_expiry_from_der(b"not a certificate") is None


async def _local_server(context: ssl.SSLContext | None = None) -> tuple[asyncio.Server, int]:
    async def handle(reader, writer):
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    return server, server.sockets[0].getsockname()[1]


async def test_tcp_check_against_local_sockets():
    server, port = await _local_server()
    try:
        up = await sp.check_tcp({"probe_type": "tcp", "target": "127.0.0.1", "port": port, "timeout_seconds": 2})
        assert up["status"] == "up" and up["detail"] == "connected" and up["cert_expires_at"] is None
    finally:
        server.close()
        await server.wait_closed()
    closed = await sp.check_tcp({"probe_type": "tcp", "target": "127.0.0.1", "port": port, "timeout_seconds": 2})
    assert closed["status"] == "down" and closed["detail"] in ("connection refused", "connection failed", "timeout")


async def test_tcp_tls_check_reads_the_certificate(tmp_path):
    pem, key_pem, _der = _self_signed(30)
    (tmp_path / "cert.pem").write_bytes(pem)
    (tmp_path / "key.pem").write_bytes(key_pem)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    server, port = await _local_server(context)
    probe = {"probe_type": "tcp", "target": "127.0.0.1", "port": port, "timeout_seconds": 3}
    try:
        unverified = await sp.check_tcp({**probe, "options": {"tls": True, "verify_tls": False}})
        assert unverified["status"] == "up" and unverified["detail"] == "TLS handshake ok"
        assert unverified["cert_expires_at"] is not None
        assert timedelta(days=29) < unverified["cert_expires_at"] - datetime.now(UTC) <= timedelta(days=30)
        verified = await sp.check_tcp({**probe, "options": {"tls": True}})
        assert verified["status"] == "down" and verified["detail"] == "certificate verify failed"
    finally:
        server.close()
        await server.wait_closed()


async def test_https_check_reads_the_certificate_from_its_connection(tmp_path):
    """A real request through ``send_request`` to a local TLS server: the
    certificate comes from the request's own connection."""
    pem, key_pem, _der = _self_signed(12)
    (tmp_path / "cert.pem").write_bytes(pem)
    (tmp_path / "key.pem").write_bytes(key_pem)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")

    async def handle(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    probe = {"probe_type": "http", "target": f"https://127.0.0.1:{port}/", "timeout_seconds": 3}
    try:
        unverified = await sp.check_http({**probe, "options": {"verify_tls": False, "body_contains": "ok"}})
        assert unverified["status"] == "up" and unverified["detail"] == "HTTP 200"
        assert unverified["cert_expires_at"] is not None
        assert timedelta(days=11) < unverified["cert_expires_at"] - datetime.now(UTC) <= timedelta(days=12)
        verified = await sp.check_http({**probe, "options": {}})
        assert verified["status"] == "down" and verified["detail"] == "certificate verify failed"
    finally:
        server.close()
        await server.wait_closed()


async def test_dns_check_with_a_server(monkeypatch):
    sent: list[tuple[str, bytes]] = []

    async def udp(server, query, txid):
        sent.append((server, query))
        a1 = _record(PTR_QNAME, 1, bytes([192, 0, 2, 7]))
        a2 = _record(PTR_QNAME, 1, bytes([192, 0, 2, 8]))
        return _response(txid, 1, [a1, a2])

    monkeypatch.setattr(sp, "DNS_UDP", udp)
    probe = {
        "probe_type": "dns",
        "target": "www.example.com",
        "timeout_seconds": 2,
        "options": {"server": "192.0.2.53"},
    }
    up = await sp.check_dns(probe)
    assert up["status"] == "up" and up["detail"] == "2 A answers"
    assert sent[0][0] == "192.0.2.53" and sent[0][1][12:] == _name("www", "example", "com") + struct.pack("!HH", 1, 1)
    expected = await sp.check_dns({**probe, "options": {"server": "192.0.2.53", "expected": "192.0.2.8"}})
    assert expected["status"] == "up"
    wrong = await sp.check_dns({**probe, "options": {"server": "192.0.2.53", "expected": "198.51.100.1"}})
    assert wrong["detail"] == "no answer contains the expected text"
    missing = await sp.check_dns({**probe, "options": {"server": "192.0.2.53", "record_type": "MX"}})
    assert missing == {**missing, "status": "down", "detail": "no MX record"}


async def test_dns_check_errors_and_truncation(monkeypatch):
    async def nxdomain(server, query, txid):
        return _response(txid, 1, [], flags=0x8183)

    async def truncated(server, query, txid):
        return _response(txid, 1, [], flags=0x8380)

    async def over_tcp(server, query):
        txid = struct.unpack("!H", query[:2])[0]
        return _response(txid, 1, [_record(PTR_QNAME, 1, bytes([192, 0, 2, 9]))])

    async def wrong_id(server, query, txid):
        return _response((txid + 1) & 0xFFFF, 1, [])

    probe = {
        "probe_type": "dns",
        "target": "www.example.com",
        "timeout_seconds": 2,
        "options": {"server": "192.0.2.53"},
    }
    monkeypatch.setattr(sp, "DNS_UDP", nxdomain)
    assert (await sp.check_dns(probe))["detail"] == "NXDOMAIN"
    monkeypatch.setattr(sp, "DNS_UDP", truncated)
    monkeypatch.setattr(sp, "DNS_TCP", over_tcp)
    assert (await sp.check_dns(probe))["detail"] == "1 A answer"
    monkeypatch.setattr(sp, "DNS_UDP", wrong_id)
    assert (await sp.check_dns(probe))["detail"] == "malformed DNS answer"


async def test_dns_check_with_the_system_resolver_and_ptr(monkeypatch):
    asked: list[tuple[str, str]] = []

    async def resolve(name, record_type):
        asked.append((name, record_type))
        return ["2001:db8::5"] if record_type == "AAAA" else []

    monkeypatch.setattr(sp, "SYSTEM_RESOLVE", resolve)
    probe = {"probe_type": "dns", "target": "www.example.com", "timeout_seconds": 2}
    assert (await sp.check_dns({**probe, "options": {"record_type": "AAAA"}}))["status"] == "up"
    assert (await sp.check_dns({**probe, "options": {}}))["detail"] == "no A record"
    assert asked == [("www.example.com", "AAAA"), ("www.example.com", "A")]
    assert sp.reverse_name("192.0.2.7") == "7.2.0.192.in-addr.arpa"


async def test_icmp_check(monkeypatch):
    calls: list[tuple] = []

    async def ping(address, *, count, timeout, privileged):  # noqa: ASYNC109 - ping_host's signature
        calls.append((address, count, privileged))
        if address == "192.0.2.1":
            return {"alive": True, "rtt_ms": 1.5, "packet_loss_pct": 33.3, "error": ""}
        return {"alive": False, "rtt_ms": None, "packet_loss_pct": 100.0, "error": ""}

    monkeypatch.setattr(sp, "ping_host", ping)
    probe = {"probe_type": "icmp", "target": "192.0.2.1", "timeout_seconds": 1, "options": {"count": 3}}
    up = await sp.run_check(probe, icmp_privileged=True)
    assert up == {**up, "status": "up", "latency_ms": 1.5, "packet_loss_pct": 33.3, "detail": "33.3% loss"}
    down = await sp.run_check({**probe, "target": "192.0.2.2"})
    assert down == {**down, "status": "down", "detail": "no reply", "packet_loss_pct": 100.0}
    assert calls == [("192.0.2.1", 3, True), ("192.0.2.2", 3, False)]


async def test_run_check_has_a_hard_limit(monkeypatch):
    async def hang(probe, *, transport=None):
        await asyncio.sleep(30)

    monkeypatch.setattr(sp, "check_http", hang)
    monkeypatch.setattr(sp, "hard_limit_seconds", lambda probe: 0.05)
    result = await sp.run_check({"probe_type": "http", "target": "https://portal.example.com/"})
    assert result["status"] == "down" and result["detail"] == "timeout"


# ── Stored path ──────────────────────────────────────────────────────────────


async def _setup_host(name: str = "edge-1") -> tuple[int, int]:
    await db.init_db()
    group_id = await db.create_group(f"{name}-group")
    host_id = await db.add_host(group_id, name, "192.0.2.10")
    return group_id, host_id


async def _create(host_id: int | None = None, **fields) -> dict:
    values = sp.validate_probe(
        {"name": "Portal", "probe_type": "http", "target": "https://portal.example.com/", "host_id": host_id, **fields}
    )
    probe_id = await db.create_synthetic_probe(values, created_by="tester")
    probe = await db.get_synthetic_probe(probe_id)
    assert probe is not None
    return probe


async def _run(monkeypatch, probe_id: int, result: dict) -> dict:
    monkeypatch.setattr(sp, "run_check", _fake_check([result]))
    probe = await db.get_synthetic_probe(probe_id)
    assert probe is not None
    await probe_routes.run_probe(probe)
    stored = await db.get_synthetic_probe(probe_id)
    assert stored is not None
    return stored


async def _open(host_id: int) -> dict[str, dict]:
    return {a["dedup_key"]: a for a in await db.get_monitoring_alerts(host_id, acknowledged=False)}


async def test_a_host_linked_probe_raises_after_n_failures_and_resolves(monkeypatch, _quiet):
    _group, host_id = await _setup_host()
    probe = await _create(host_id)
    key = f"probe:{probe['id']}:down"
    stored = await _run(monkeypatch, probe["id"], _down())
    assert stored["consecutive_failures"] == 1 and stored["status"] == "unknown" and key not in await _open(host_id)
    stored = await _run(monkeypatch, probe["id"], _down())
    alert = (await _open(host_id))[key]
    assert alert["metric"] == "probe_down" and alert["severity"] == "critical" and stored["status"] == "down"
    assert "Portal" in alert["message"] and "HTTP 503" in alert["message"]
    assert stored["alert_down"] and stored["last_detail"] == "HTTP 503"
    assert len(_quiet["hook"]) == 1 and _quiet["channels"] == []
    await _run(monkeypatch, probe["id"], _down())
    assert (await _open(host_id))[key]["occurrence_count"] == 1  # once per episode
    stored = await _run(monkeypatch, probe["id"], _up())
    assert key not in await _open(host_id) and stored["status"] == "up" and not stored["alert_down"]
    resolved = await db.get_monitoring_alert(alert["id"])
    assert resolved["acknowledged_by"].startswith("auto-resolved")
    # Results and the day's rollup were stored with each check.
    found = await db.get_synthetic_probe_results(probe["id"], datetime.now(UTC) - timedelta(hours=1))
    assert [r["status"] for r in found["results"]] == ["down", "down", "down", "up"]
    assert found["summary"] == {
        "checks": 4,
        "up_checks": 1,
        "uptime_pct": 25.0,
        "latency_avg_ms": 10.0,
        "latency_max_ms": 10.0,
        "packet_loss_avg_pct": None,
    }
    conn = await db.get_db(read_only=True)
    try:
        cursor = await conn.execute("SELECT * FROM synthetic_probe_daily WHERE probe_id = ?", (probe["id"],))
        daily = [dict(r) for r in await cursor.fetchall()]
    finally:
        await conn.close()
    assert len(daily) == 1 and daily[0]["checks"] == 4 and daily[0]["up_checks"] == 1
    assert daily[0]["latency_count"] == 1 and daily[0]["latency_sum"] == 10.0 and daily[0]["latency_sum_sq"] == 100.0


async def test_a_hostless_probe_raises_an_alert_with_no_host_and_resolves_it(monkeypatch, _quiet):
    """MC-07: the alert of a probe with no inventory host is a monitoring
    alert about the probe, listed under Alerts; recovery resolves it and
    sends a recovery notice."""
    await db.init_db()
    probe = await _create(None, failures_to_alert=1, severity="warning")
    await _run(monkeypatch, probe["id"], _down("timeout"))
    assert len(_quiet["hook"]) == 1 and _quiet["channels"] == []
    event = _quiet["hook"][0]
    assert event["host_id"] is None and event["metric"] == "probe_down" and event["severity"] == "warning"
    assert event["dedup_key"] == f"probe:{probe['id']}:down" and event["hostname"] == "Portal"
    assert event["subject_kind"] == "probe" and event["subject_ref"] == str(probe["id"])
    (row,) = await db.get_monitoring_alerts(acknowledged=False, search="Portal")
    assert row["host_id"] is None and row["hostname"] is None and row["subject_name"] == "Portal"
    await _run(monkeypatch, probe["id"], _down("timeout"))
    assert len(_quiet["hook"]) == 1  # no repeat
    await _run(monkeypatch, probe["id"], _up())
    assert await db.get_monitoring_alerts(acknowledged=False, search="Portal") == []
    (notice,) = _quiet["resolved"]
    assert notice["event"] == "resolved" and notice["dedup_key"] == f"probe:{probe['id']}:down"
    assert notice["subject_name"] == "Portal" and notice["resolved_by"].startswith("auto-resolved")


async def test_a_suppression_holds_the_alert(monkeypatch):
    group_id, host_id = await _setup_host()
    probe = await _create(host_id, failures_to_alert=1)
    now = datetime.now(UTC)
    await db.create_alert_suppression(
        name="maintenance",
        host_id=host_id,
        group_id=None,
        metric="probe_down",
        starts_at=(now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),
        ends_at=(now + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S"),
        created_by="tester",
    )
    stored = await _run(monkeypatch, probe["id"], _down())
    assert stored["status"] == "down" and not stored["alert_down"] and await _open(host_id) == {}


async def test_certificate_and_latency_alerts_on_the_host(monkeypatch):
    _group, host_id = await _setup_host()
    probe = await _create(host_id, failures_to_alert=1, latency_warn_ms=100.0, options={"cert_warn_days": 30})
    soon = datetime.now(UTC) + timedelta(days=5)
    stored = await _run(monkeypatch, probe["id"], _up(250.0, cert_expires_at=soon))
    alerts = await _open(host_id)
    assert alerts[f"probe:{probe['id']}:cert"]["metric"] == "probe_cert_expiry"
    assert alerts[f"probe:{probe['id']}:cert"]["severity"] == "warning"
    assert alerts[f"probe:{probe['id']}:latency"]["metric"] == "probe_latency"
    assert stored["cert_expires_at"] is not None
    await _run(monkeypatch, probe["id"], _up(20.0, cert_expires_at=soon + timedelta(days=365)))
    assert await _open(host_id) == {}


async def test_the_scheduler_claims_due_probes_once(monkeypatch):
    await db.init_db()
    first = await _create(None)
    second = await _create(None, name="Second")
    await db.update_synthetic_probe(second["id"], {**second, "enabled": False})
    ran: list[int] = []

    async def fake(probe, *, icmp_privileged=False):
        ran.append(int(probe.get("id") or 0))
        return _up()

    monkeypatch.setattr(sp, "run_check", fake)
    tasks = await probe_routes.run_due_probes()
    await asyncio.gather(*tasks)
    assert ran == [first["id"]]  # the disabled probe is not claimed
    stored = await db.get_synthetic_probe(first["id"])
    assert stored["status"] == "up" and stored["last_checked_at"] is not None
    assert await probe_routes.run_due_probes() == []  # not due again within its interval
    assert (await db.get_synthetic_probe(second["id"]))["status"] == "unknown"


async def test_retention_purge(monkeypatch):
    await db.init_db()
    probe = await _create(None)
    old = datetime.now(UTC) - timedelta(days=400)
    await db.record_synthetic_probe_check(probe["id"], _up(), {"status": "up"}, old)
    await db.record_synthetic_probe_check(probe["id"], _up(), {"status": "up"}, datetime.now(UTC))
    assert await db.purge_synthetic_probe_data(30, 365) == 2  # one check, one day
    found = await db.get_synthetic_probe_results(probe["id"], old - timedelta(days=1))
    assert found["summary"]["checks"] == 1


# ── API ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def admin(monkeypatch, request):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    return admin_client(monkeypatch, request)


def _group_host(admin, group: str, name: str, address: str) -> tuple[int, int]:
    resp = admin.post("/api/inventory", json={"name": group})
    assert resp.status_code == 201, resp.text
    group_id = int(resp.json()["id"])
    resp = admin.post(f"/api/inventory/{group_id}/hosts", json={"hostname": name, "ip_address": address})
    assert resp.status_code == 201, resp.text
    return group_id, int(resp.json()["id"])


BODY = {"name": "Portal health page", "probe_type": "http", "target": "https://portal.example.com/health"}


def test_probe_api_round_trip(admin, monkeypatch):
    created = admin.post("/api/monitoring/probes", json=BODY)
    assert created.status_code == 201, created.text
    probe = created.json()
    assert probe["status"] == "unknown" and probe["created_by"] == "admin" and probe["hostname"] is None
    assert probe["created_at"].endswith("Z") and probe["options"] == {} and probe["last_checked_at"] is None
    assert admin.post("/api/monitoring/probes", json={**BODY, "name": "portal HEALTH page"}).status_code == 409
    bad = admin.post("/api/monitoring/probes", json={**BODY, "name": "x", "options": {"retries": 3}})
    assert bad.status_code == 400 and "unknown" in bad.text
    meta = admin.post("/api/monitoring/probes", json={**BODY, "name": "meta", "target": "http://169.254.169.254/"})
    assert meta.status_code == 400 and "outbound address guard" in meta.text
    no_host = admin.post("/api/monitoring/probes", json={**BODY, "name": "y", "host_id": 99999})
    assert no_host.status_code == 400
    second = admin.post("/api/monitoring/probes", json={"name": "A dns", "probe_type": "dns", "target": "example.com"})
    assert second.status_code == 201
    listed = admin.get("/api/monitoring/probes").json()["probes"]
    assert [p["name"] for p in listed] == ["A dns", "Portal health page"]

    monkeypatch.setattr(sp, "run_check", _fake_check([_up(41.2), _down()]))
    ran = admin.post(f"/api/monitoring/probes/{probe['id']}/run")
    assert ran.status_code == 200, ran.text
    assert ran.json()["status"] == "up" and ran.json()["last_latency_ms"] == 41.2
    assert ran.json()["last_checked_at"].endswith("Z")
    results = admin.get(f"/api/monitoring/probes/{probe['id']}/results?hours=24").json()
    assert results["probe_id"] == probe["id"] and results["hours"] == 24
    assert results["results"][0]["status"] == "up" and results["summary"]["checks"] == 1
    assert admin.get(f"/api/monitoring/probes/{probe['id']}/results?hours=721").status_code in (400, 422)

    tested = admin.post("/api/monitoring/probes/test", json={k: v for k, v in BODY.items() if k != "name"})
    assert tested.status_code == 200
    assert tested.json() == {
        "status": "down",
        "latency_ms": None,
        "packet_loss_pct": None,
        "detail": "HTTP 503",
        "cert_expires_at": None,
    }

    updated = admin.put(f"/api/monitoring/probes/{probe['id']}", json={"interval_seconds": 300})
    assert updated.status_code == 200 and updated.json()["interval_seconds"] == 300
    assert updated.json()["status"] == "up"  # what it checks did not change
    retargeted = admin.put(f"/api/monitoring/probes/{probe['id']}", json={"target": "https://portal.example.com/x"})
    assert retargeted.json()["status"] == "unknown"
    disabled = admin.put(f"/api/monitoring/probes/{probe['id']}", json={"enabled": False})
    assert disabled.json()["enabled"] is False
    assert admin.post(f"/api/monitoring/probes/{probe['id']}/run").status_code == 409
    assert admin.put(f"/api/monitoring/probes/{probe['id']}", json={"name": "A dns"}).status_code == 409
    assert admin.put("/api/monitoring/probes/99999", json={"interval_seconds": 300}).status_code == 404
    assert admin.delete(f"/api/monitoring/probes/{probe['id']}").status_code == 200
    assert admin.delete(f"/api/monitoring/probes/{probe['id']}").status_code == 404
    assert admin.get(f"/api/monitoring/probes/{probe['id']}/results").status_code == 404
    actions = {e.get("action") for e in admin.get("/api/admin/audit-events?limit=100").json()}
    assert {"probe.created", "probe.run", "probe.tested", "probe.updated", "probe.deleted"} <= actions


def test_probe_changes_are_admin_only(admin):
    created = admin.post("/api/monitoring/probes", json=BODY).json()
    writer = user_client(admin, "probe-writer", features=["monitoring", "monitoring.write"])
    assert writer.get("/api/monitoring/probes").status_code == 200
    assert writer.post("/api/monitoring/probes", json={**BODY, "name": "mine"}).status_code == 403
    assert writer.put(f"/api/monitoring/probes/{created['id']}", json={"interval_seconds": 90}).status_code == 403
    assert writer.delete(f"/api/monitoring/probes/{created['id']}").status_code == 403
    assert writer.post(f"/api/monitoring/probes/{created['id']}/run").status_code == 403
    assert writer.post("/api/monitoring/probes/test", json=BODY).status_code == 403
    outsider = user_client(admin, "no-monitoring", features=["inventory"])
    assert outsider.get("/api/monitoring/probes").status_code == 403


def test_probe_object_scope(admin):
    group_a, host_a = _group_host(admin, "site-a", "edge-a", "192.0.2.21")
    _group_b, host_b = _group_host(admin, "site-b", "edge-b", "198.51.100.22")
    ids = {}
    for name, host in (("on-a", host_a), ("on-b", host_b), ("hostless", None)):
        resp = admin.post("/api/monitoring/probes", json={**BODY, "name": name, "host_id": host})
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    assert admin.get("/api/monitoring/probes").json()["probes"][1]["hostname"] == "edge-a"
    scoped = user_client(admin, "scoped-reader", features=["monitoring"], read_groups=[group_a])
    names = [p["name"] for p in scoped.get("/api/monitoring/probes").json()["probes"]]
    assert names == ["on-a"]
    assert scoped.get(f"/api/monitoring/probes/{ids['on-a']}/results").status_code == 200
    assert scoped.get(f"/api/monitoring/probes/{ids['on-b']}/results").status_code == 404
    assert scoped.get(f"/api/monitoring/probes/{ids['hostless']}/results").status_code == 404
