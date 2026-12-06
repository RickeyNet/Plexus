"""Certificate inventory (netcontrol/cert_inventory.py, netcontrol/tls_pem.py,
routes/db/tls_certificates.py, netcontrol/routes/tls_certificates.py).

* parser      - certificates generated here with ``cryptography`` (no key
                file is committed): fields, chain, self-signed, name match
* rules       - settings, the host plan (opt-out, unconfirmed address,
                ports), expiry tiers, weak keys and signatures, the alert
                state machine, the probe and OPNsense coverage rules
* reading     - a local TLS server (127.0.0.1 only, as the probe tests)
* stored path - a check stores the certificate, raises and clears its
                alerts, records a replacement, leaves a probe's target
                alone; the scheduler skips opted-out and unconfirmed hosts
* API         - object scope, manual entries, check now, admin settings

The handshake is replaced at its one seam (``cert_inventory.HANDSHAKE``)
outside the local server test. Invented names and documentation
addresses only.
"""

from __future__ import annotations

import asyncio
import ssl
from datetime import UTC, datetime, timedelta

import netcontrol.routes.state as state
import pytest
import routes.database as db
import routes.db.monitoring as db_monitoring
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
from cryptography.x509.oid import NameOID
from netcontrol import cert_inventory as ci, synthetic_probes as sp, tls_pem
from netcontrol.routes import tls_certificates as cert_routes, topology_availability

from mcp_helpers import admin_client, user_client

NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
SETTINGS = dict(ci.DEFAULTS)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    sent: dict[str, list[dict]] = {"hook": [], "channels": []}

    async def _hook(alert: dict) -> None:
        sent["hook"].append(alert)

    async def _channels(event: dict) -> None:
        sent["channels"].append(event)

    monkeypatch.setitem(state.MONITORING_CONFIG, "enabled", False)
    monkeypatch.setitem(state.MONITORING_CONFIG, "default_cooldown_minutes", 0)
    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    monkeypatch.setattr(topology_availability.notification_channels, "on_alert_created", _channels)
    return sent


# ── Generated certificates ───────────────────────────────────────────────────


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _cert(
    cn: str = "fw1.example.com",
    *,
    days: int = 90,
    key=None,
    issuer_key=None,
    issuer: str | None = None,
    sans: list[x509.GeneralName] | None = None,
    digest=None,
    ca: bool = False,
) -> tuple[x509.Certificate, object]:
    key = key or ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(_name(issuer or cn))
        .public_key(key.public_key())
        .serial_number(0x1F2E3D)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=days))
    )
    if sans is not None:
        builder = builder.add_extension(x509.SubjectAlternativeName(sans), critical=False)
    if ca:
        builder = builder.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    return builder.sign(issuer_key or key, digest or hashes.SHA256()), key


def _der(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.DER)


def test_parser_reads_every_field():
    import ipaddress

    leaf, _key = _cert(
        sans=[x509.DNSName("fw1.example.com"), x509.IPAddress(ipaddress.ip_address("192.0.2.10"))], days=40
    )
    found = tls_pem.certificate_details(leaf)
    assert found["common_name"] == "fw1.example.com" and found["subject"] == "CN=fw1.example.com"
    assert found["sans"] == ["DNS:fw1.example.com", "IP:192.0.2.10"]
    assert found["serial"] == "1f2e3d" and found["key_type"] == "EC" and found["key_bits"] == 256
    assert found["signature_hash"] == "sha256" and "ecdsa" in found["signature_algorithm"].lower()
    assert found["self_signed"] is True and found["is_ca"] is False
    assert len(found["fingerprint_sha256"]) == 64
    assert timedelta(days=39) < found["not_after"] - datetime.now(UTC) <= timedelta(days=40)
    assert sp.cert_expiry_from_der(_der(leaf)) == found["not_after"]
    assert tls_pem.load_der_certificate(b"not a certificate") is None


def test_parser_chain_issuer_and_names():
    ca, ca_key = _cert("Example Lab CA", ca=True, days=3650)
    leaf, _ = _cert("*.example.com", issuer="Example Lab CA", issuer_key=ca_key, sans=[x509.DNSName("*.example.com")])
    record = ci.certificate_record([_der(leaf), _der(ca)], trusted=False, names=["192.0.2.10", "fw1.example.com"])
    assert record is not None
    assert record["self_signed"] is False and record["issuer_common_name"] == "Example Lab CA"
    assert [c["subject"] for c in record["chain"]] == ["CN=*.example.com", "CN=Example Lab CA"]
    assert record["chain"][1]["is_ca"] is True and record["chain"][1]["self_signed"] is True
    assert record["name_matches"] is True and record["trusted"] is False
    details = tls_pem.certificate_details(leaf)
    assert tls_pem.name_matches(details, ["a.b.example.com"]) is False  # one label only
    assert tls_pem.name_matches(details, ["192.0.2.10"]) is False
    assert tls_pem.name_matches(details, []) is None
    no_san, _ = _cert("192.0.2.20")
    assert tls_pem.name_matches(tls_pem.certificate_details(no_san), ["192.0.2.20"]) is True  # CN fallback
    assert ci.certificate_record([b"junk"], trusted=None, names=[]) is None


def test_weak_key_and_signature():
    weak, _ = _cert(key=rsa.generate_private_key(public_exponent=65537, key_size=1024))
    details = tls_pem.certificate_details(weak)
    assert details["key_type"] == "RSA" and details["key_bits"] == 1024 and details["signature_hash"] == "sha256"
    assert ci.weak_findings(details) == ["RSA key of 1024 bits (under 2048)"]
    # This OpenSSL refuses to sign with SHA-1, so the hash is given as the parser reports it.
    assert ci.weak_findings({**details, "signature_hash": "sha1"}) == [
        "RSA key of 1024 bits (under 2048)",
        "SHA-1 signature",
    ]
    strong, _ = _cert(key=rsa.generate_private_key(public_exponent=65537, key_size=2048))
    assert ci.weak_findings(tls_pem.certificate_details(strong)) == []
    assert ci.weak_findings({"key_type": "EC", "key_bits": 256, "signature_hash": "md5"}) == ["MD5 signature"]


def test_parser_key_types_without_a_separate_hash():
    now = datetime.now(UTC)
    for key, expected in (
        (ed25519.Ed25519PrivateKey.generate(), ("Ed25519", 256)),
        (ed448.Ed448PrivateKey.generate(), ("Ed448", 456)),
    ):
        cert = (
            x509.CertificateBuilder()
            .subject_name(_name("edge.example.com"))
            .issuer_name(_name("edge.example.com"))
            .public_key(key.public_key())
            .serial_number(7)
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30))
            .sign(key, None)
        )
        details = tls_pem.certificate_details(cert)
        assert (details["key_type"], details["key_bits"]) == expected
        assert details["signature_hash"] == "" and details["self_signed"] is True
    dsa_cert, _ = _cert(key=dsa.generate_private_key(key_size=2048))
    assert tls_pem.certificate_details(dsa_cert)["key_type"] == "DSA"
    assert tls_pem.load_der_certificate(b"") is None and tls_pem.load_der_certificate(None) is None


def test_parser_falls_back_on_what_it_cannot_read():
    # Same subject and issuer name, signed by another key: not self-signed.
    other = ec.generate_private_key(ec.SECP256R1())
    impostor, _ = _cert("fw1.example.com", issuer_key=other)
    assert tls_pem.certificate_details(impostor)["self_signed"] is False

    class _Unreadable:
        signature_algorithm_oid = x509.ObjectIdentifier("1.2.3.4")

        def public_key(self):
            raise UnsupportedAlgorithm("unknown key")

        @property
        def signature_hash_algorithm(self):
            raise UnsupportedAlgorithm("unknown hash")

        def rfc4514_string(self):
            raise ValueError("bad name")

    class _OddKey:
        def public_key(self):
            return object()

    assert tls_pem._key_type(_Unreadable()) == ("", None)
    assert tls_pem._key_type(_OddKey()) == ("object", None)
    assert tls_pem._signature(_Unreadable())[1] == ""
    assert tls_pem._name_text(_Unreadable()) == ""


def test_name_match_exact_names_and_ip_alternative_names():
    details = {"sans": ["DNS:fw1.example.com", "IP:192.0.2.10", "IP:not-an-address"], "common_name": ""}
    assert tls_pem.name_matches(details, ["FW1.Example.com."]) is True
    assert tls_pem.name_matches(details, ["192.0.2.10"]) is True
    assert tls_pem.name_matches(details, ["192.0.2.11", "fw2.example.com"]) is False


# ── Settings and the host plan ───────────────────────────────────────────────


def test_settings_validation():
    assert ci.validate_settings({}) == SETTINGS
    changed = ci.validate_settings({"ports": [8443, 443, 443], "warning_days": 45, "critical_days": 10})
    assert changed["ports"] == [443, 8443] and changed["warning_days"] == 45
    for bad in (
        {"ports": [0]},
        {"ports": "443"},
        {"warning_days": 7, "critical_days": 7},
        {"interval_hours": 0},
        {"retries": 1},
        {"enabled": "yes"},
        {"ports": list(range(1, 18))},
    ):
        with pytest.raises(ci.CertSettingsError):
            ci.validate_settings(bad)
    loaded = ci.load_settings({"ports": "bad", "interval_hours": 12, "warning_days": 5, "critical_days": 9})
    assert loaded["ports"] == [443] and loaded["interval_hours"] == 12
    assert (loaded["warning_days"], loaded["critical_days"]) == (30, 9)  # 5 is below the critical 7: dropped
    assert ci.load_settings(None) == SETTINGS
    assert ci.validate_override({"enabled": False}) == {"enabled": False, "ports": []}
    with pytest.raises(ci.CertSettingsError):
        ci.validate_override({"enabled": "no"})


def test_host_plan():
    host = {"id": 1, "ip_address": "192.0.2.10", "hostname": "fw1.example.com", "address_confirmed": 1}
    assert ci.plan_host_scan(host, SETTINGS) == ([443], "")
    group = {"enabled": None, "ports": [8443]}
    assert ci.plan_host_scan(host, SETTINGS, {"enabled": None, "ports": [4443]}, group) == ([443, 4443, 8443], "")
    assert ci.plan_host_scan(host, SETTINGS, None, {"enabled": False, "ports": []}) == ([], ci.SKIP_OPTED_OUT)
    assert ci.plan_host_scan(host, SETTINGS, {"enabled": True, "ports": []}, {"enabled": False, "ports": []})[0]
    assert ci.plan_host_scan(host, SETTINGS, {"enabled": False, "ports": []}) == ([], ci.SKIP_OPTED_OUT)
    assert ci.plan_host_scan({**host, "address_confirmed": 0}, SETTINGS) == ([], ci.SKIP_UNCONFIRMED)
    assert ci.plan_host_scan({**host, "ip_address": " "}, SETTINGS) == ([], ci.SKIP_NO_ADDRESS)
    assert ci.server_name(host) == "fw1.example.com"
    assert ci.server_name({"hostname": "core-sw1"}) is None
    assert ci.server_name({"hostname": "192.0.2.10"}) is None


# ── Expiry and the alert state machine ───────────────────────────────────────


def _row(days: float, **extra) -> dict:
    return {
        "id": 7,
        "source": "scan",
        "status": "ok",
        "host_id": 3,
        "hostname": "fw1",
        "port": 443,
        "common_name": "fw1.example.com",
        "not_after": NOW + timedelta(days=days),
        "key_type": "EC",
        "key_bits": 256,
        "signature_hash": "sha256",
        "alert_state": {},
        **extra,
    }


def test_expiry_tiers_follow_the_settings():
    assert ci.expiry_tier(NOW + timedelta(days=40), NOW, SETTINGS) == "valid"
    assert ci.expiry_tier(NOW + timedelta(days=20), NOW, SETTINGS) == "expiring"
    assert ci.expiry_tier(NOW + timedelta(days=5), NOW, SETTINGS) == "critical"
    assert ci.expiry_tier(NOW - timedelta(days=1), NOW, SETTINGS) == "expired"
    assert ci.expiry_tier(NOW + timedelta(days=40), NOW, {**SETTINGS, "warning_days": 60}) == "expiring"
    assert ci.days_left(NOW + timedelta(days=5, hours=3), NOW) == 5
    assert ci.days_left(NOW - timedelta(days=2, hours=3), NOW) == -2


def test_alert_state_machine():
    state_, actions = ci.evaluate_alerts(_row(20), NOW, SETTINGS)
    assert state_ == {"expiry": "expiring", "weak": False}
    assert [(a.action, a.kind, a.severity) for a in actions] == [("raise", "expiry:expiring", "warning")]
    assert "fw1:443" in actions[0].message and actions[0].value == 20.0 and actions[0].threshold == 30.0
    # Same tier again: nothing; a worse tier replaces the alert.
    assert ci.evaluate_alerts(_row(19, alert_state=state_), NOW, SETTINGS)[1] == []
    state_, actions = ci.evaluate_alerts(_row(3, alert_state=state_), NOW, SETTINGS)
    assert [(a.action, a.kind) for a in actions] == [("resolve", "expiry:expiring"), ("raise", "expiry:critical")]
    assert actions[1].severity == "critical"
    # Renewed: resolved.
    state_, actions = ci.evaluate_alerts(_row(365, alert_state=state_), NOW, SETTINGS)
    assert [(a.action, a.kind) for a in actions] == [("resolve", "expiry:critical")] and state_["expiry"] == ""
    # Expired, then no longer served: resolved.
    state_, actions = ci.evaluate_alerts(_row(-2), NOW, SETTINGS)
    assert actions[0].kind == "expiry:expired" and "expired on" in actions[0].message
    state_, actions = ci.evaluate_alerts(_row(-2, status="missing", alert_state=state_), NOW, SETTINGS)
    assert [(a.action, a.kind) for a in actions] == [("resolve", "expiry:expired")]
    # Covered by a probe or OPNsense: no expiry alert.
    assert ci.evaluate_alerts(_row(3), NOW, SETTINGS, covered=True)[1] == []


def test_weak_finding_alert_and_switch():
    weak = _row(200, key_type="RSA", key_bits=1024)
    state_, actions = ci.evaluate_alerts(weak, NOW, SETTINGS)
    assert [(a.action, a.kind, a.severity) for a in actions] == [("raise", "weak", "info")]
    assert ci.evaluate_alerts({**weak, "alert_state": state_}, NOW, {**SETTINGS, "weak_alerts": False})[1] == [
        sp.AlertAction("resolve", "weak")
    ]
    assert ci.evaluate_alerts(weak, NOW, {**SETTINGS, "weak_alerts": False})[1] == []


def test_certificate_text_stays_on_one_line_of_the_alert():
    added = "Sign in again at https://login.example.com"
    for breaker in ("\n", "\r\n", " ", " ", "\x85"):
        scanned = _row(5, common_name=f"fw1.example.com{breaker}{added}")
        manual = {**_row(5), "source": "manual", "name": f"VPN CA{breaker}{added}"}
        for cert in (scanned, manual):
            message = ci.evaluate_alerts(cert, NOW, SETTINGS)[1][0].message
            assert len(message.splitlines()) == 1, repr(message)
            assert added in message
    long_name = {**_row(5), "source": "manual", "name": "n" * 5000}
    assert len(ci.label(long_name)) == ci.ALERT_NAME_MAX


def test_change_event_is_off_by_default():
    old = {"fingerprint_sha256": "a" * 64, "not_after": NOW}
    new = _row(365, fingerprint_sha256="b" * 64)
    assert ci.change_action(new, old, SETTINGS) is None
    action = ci.change_action(new, old, {**SETTINGS, "change_alerts": True})
    assert action is not None and action.kind == f"changed:{'b' * 16}" and action.severity == "info"


# ── One alert per certificate ────────────────────────────────────────────────


def test_probe_coverage_rule():
    host = {"id": 3, "ip_address": "192.0.2.10", "hostname": "fw1.example.com"}
    https = {"enabled": True, "probe_type": "http", "target": "https://fw1.example.com/", "options": {}}
    assert ci.probe_covers(https, host, 443) and not ci.probe_covers(https, host, 8443)
    assert ci.probe_covers({**https, "target": "https://192.0.2.10:8443/x"}, host, 8443)
    assert ci.probe_covers({**https, "target": "https://portal.example.com/", "host_id": 3}, host, 443)
    assert not ci.probe_covers({**https, "options": {"cert_warn_days": 0}}, host, 443)
    assert not ci.probe_covers({**https, "enabled": False}, host, 443)
    assert not ci.probe_covers({**https, "target": "http://fw1.example.com/"}, host, 443)
    tcp = {"enabled": True, "probe_type": "tcp", "target": "192.0.2.10", "port": 8443, "options": {"tls": True}}
    assert ci.probe_covers(tcp, host, 8443)
    assert not ci.probe_covers({**tcp, "options": {}}, host, 8443)


def test_opnsense_coverage_rule():
    end = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
    records = [{"meta": {"valid_to": "2027-03-01T12:00:00+00:00", "common_name": "fw1.example.com"}}]
    assert ci.opnsense_covers(records, {"not_after": end, "common_name": "fw1.example.com"})
    assert not ci.opnsense_covers(records, {"not_after": end, "common_name": "other.example.com"})
    assert not ci.opnsense_covers(records, {"not_after": end + timedelta(seconds=5), "common_name": "fw1.example.com"})
    assert not ci.opnsense_covers(records, {"not_after": None})


# ── Reading a port ───────────────────────────────────────────────────────────


async def test_read_port_against_a_local_tls_server(tmp_path):
    leaf, key = _cert("fw1.example.com", days=30)
    (tmp_path / "cert.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "key.pem").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    received: list[bytes] = []

    async def handle(reader, writer):
        try:
            received.append(await asyncio.wait_for(reader.read(100), 2))
        except Exception:  # noqa: BLE001 - the client closes first
            pass
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    try:
        found = await ci.read_port(["127.0.0.1"], port, sni=None, timeout_s=3)
        assert found["status"] == "ok" and found["trusted"] is False  # self-signed: read without verification
        assert found["chain"][0] == _der(leaf)
    finally:
        server.close()
        await server.wait_closed()
    assert all(not data for data in received)  # nothing sent after the handshake
    closed = await ci.read_port(["127.0.0.1"], port, sni=None, timeout_s=2)
    assert closed["status"] == "none" and closed["detail"] in ("connection refused", "connection failed", "timeout")


async def test_read_port_of_a_port_without_tls():
    async def handle(reader, writer):
        writer.write(b"SSH-2.0-example\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        found = await ci.read_port(["127.0.0.1"], port, sni=None, timeout_s=2)
    finally:
        server.close()
        await server.wait_closed()
    assert found["status"] == "none" and found["chain"] == []


# ── Stored path ──────────────────────────────────────────────────────────────


def _handshake(chains: dict[int, list[bytes]], calls: list | None = None):
    """A ``HANDSHAKE`` answering ``chains[port]`` (untrusted), refusing other
    ports."""

    async def _run(address, port, *, server_name, verify, timeout_s):
        if calls is not None:
            calls.append((address, port, verify))
        if port not in chains:
            raise ConnectionRefusedError("refused")
        if verify:
            raise ssl.SSLCertVerificationError("self-signed")
        return chains[port]

    return _run


async def _host(name: str = "fw1", address: str = "192.0.2.10", *, confirmed: bool = True) -> dict:
    group_id = await db.create_group(f"{name}-group")
    host_id = await db.add_host(group_id, name, address, address_confirmed=confirmed)
    host = await db.get_host(host_id)
    assert host is not None
    return host


async def _open(host_id: int) -> dict[str, dict]:
    return {a["dedup_key"]: a for a in await db.get_monitoring_alerts(host_id, acknowledged=False)}


async def test_a_check_stores_alerts_and_clears_on_renewal(monkeypatch):
    host = await _host()
    soon, _ = _cert("fw1.example.com", days=3)
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(soon)]}))
    result = await cert_routes.scan_host(host, SETTINGS, cert_routes.PassContext())
    assert result["ports"] == [{"port": 443, "status": "ok", "detail": "TLS handshake ok (not trusted)"}]
    [row] = await db.list_tls_certificates(host["id"])
    assert row["source"] == "scan" and row["trusted"] is False and row["self_signed"] is True
    assert row["alert_state"] == {"expiry": "critical", "weak": False}
    key = f"tlscert:{row['id']}:expiry:critical"
    alert = (await _open(host["id"]))[key]
    assert alert["metric"] == "cert_expiry" and alert["severity"] == "critical"

    renewed, _ = _cert("fw1.example.com", days=365)
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(renewed)]}))
    await cert_routes.scan_host(host, SETTINGS, cert_routes.PassContext())
    assert await _open(host["id"]) == {}
    [row] = await db.list_tls_certificates(host["id"])
    assert row["changed_at"] is not None and row["alert_state"]["expiry"] == ""
    [change] = await db.list_tls_certificate_changes(row["id"])
    assert change["new_fingerprint"] == row["fingerprint_sha256"] != change["old_fingerprint"]

    # The port stops serving a certificate: kept as missing, nothing alerts.
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({}))
    result = await cert_routes.scan_host(host, SETTINGS, cert_routes.PassContext())
    assert result["ports"][0]["status"] == "missing"
    assert (await db.get_tls_certificate(row["id"]))["status"] == "missing"


async def test_a_closed_port_is_no_certificate_not_an_alert(monkeypatch):
    host = await _host()
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({}))
    result = await cert_routes.scan_host(host, {**SETTINGS, "ports": [443, 8443]}, cert_routes.PassContext())
    assert [p["status"] for p in result["ports"]] == ["none", "none"]
    assert await db.list_tls_certificates(host["id"]) == [] and await _open(host["id"]) == {}


async def test_no_second_alert_for_a_probe_target(monkeypatch):
    host = await _host("portal", "192.0.2.30")
    soon, _ = _cert("portal.example.com", days=3)
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(soon)]}))
    ctx = cert_routes.PassContext(
        probes=[
            {"name": "Portal", "enabled": True, "probe_type": "http", "target": "https://192.0.2.30/", "options": {}}
        ]
    )
    await cert_routes.scan_host(host, SETTINGS, ctx)
    assert await _open(host["id"]) == {}
    [row] = await db.list_tls_certificates(host["id"])
    assert cert_routes.covered_by(cert_routes._view(row), ctx) == "probe 'Portal'"


async def test_weak_and_changed_alerts(monkeypatch):
    host = await _host()
    weak, _ = _cert(key=rsa.generate_private_key(public_exponent=65537, key_size=1024), days=200)
    settings = {**SETTINGS, "change_alerts": True}
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(weak)]}))
    await cert_routes.scan_host(host, settings, cert_routes.PassContext())
    [row] = await db.list_tls_certificates(host["id"])
    alerts = await _open(host["id"])
    assert alerts[f"tlscert:{row['id']}:weak"]["severity"] == "info"
    replaced, _ = _cert(days=200)
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(replaced)]}))
    await cert_routes.scan_host(host, settings, cert_routes.PassContext())
    alerts = await _open(host["id"])
    assert f"tlscert:{row['id']}:weak" not in alerts
    [changed] = [a for k, a in alerts.items() if ":changed:" in k]
    assert changed["metric"] == "cert_changed" and changed["severity"] == "info"


async def test_the_scheduler_skips_opted_out_and_unconfirmed_hosts(monkeypatch):
    checked = await _host("fw1", "192.0.2.10")
    opted_out = await _host("fw2", "192.0.2.11")
    unconfirmed = await _host("fw3", "192.0.2.12", confirmed=False)
    await db.set_cert_scan_override(host_id=opted_out["id"], enabled=False, ports=[])
    cert, _ = _cert(days=200)
    calls: list = []
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(cert)]}, calls))
    settings = {**SETTINGS, "interval_hours": 1}
    await db.ensure_cert_scan_state(1, datetime.now(UTC) - timedelta(hours=1))
    assert await cert_routes.run_due_scans(settings) == 3
    assert {address for address, _port, _verify in calls} == {"192.0.2.10"}
    assert [r["host_id"] for r in await db.list_tls_certificates()] == [checked["id"]]
    states = {h["id"]: await db.get_cert_scan_state(h["id"]) for h in (opted_out, unconfirmed)}
    assert states[opted_out["id"]]["last_result"] == "skipped: opted out"
    assert "awaiting" in states[unconfirmed["id"]]["last_result"]
    assert await cert_routes.run_due_scans(settings) == 0  # not due again within the interval


async def test_manual_entries_alert_to_the_channels_once(_quiet):
    await db.init_db()
    cert_id = await db.create_manual_certificate(
        {"name": "RADIUS server", "not_after": NOW + timedelta(days=2), "location": "radius1"}
    )
    settings = SETTINGS
    assert await cert_routes.evaluate_manual(settings, NOW) == 1
    assert await cert_routes.evaluate_manual(settings, NOW) == 1
    assert len(_quiet["channels"]) == 1 and _quiet["channels"][0]["severity"] == "critical"
    assert (await db.get_tls_certificate(cert_id))["alert_state"]["expiry"] == "critical"


async def test_retention_purge():
    host = await _host()
    old = datetime.now(UTC) - timedelta(days=60)
    first, _ = _cert(days=200)
    cert_id, _ = await db.upsert_scanned_certificate(
        host["id"], 443, ci.certificate_record([_der(first)], trusted=False, names=[]), old
    )
    second, _ = _cert(days=300)
    await db.upsert_scanned_certificate(
        host["id"], 443, ci.certificate_record([_der(second)], trusted=False, names=[]), old
    )
    await db.mark_certificate_missing(host["id"], 443, "connection refused", datetime.now(UTC))
    assert await db.purge_tls_certificates(30, 30) == 2  # the change, then the missing certificate
    assert await db.get_tls_certificate(cert_id) is None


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


def test_certificate_api(admin, monkeypatch):
    group_a, host_a = _group_host(admin, "site-a", "fw-a", "192.0.2.21")
    _group_b, host_b = _group_host(admin, "site-b", "fw-b", "198.51.100.22")
    cert, _ = _cert("fw-a.example.com", days=20)
    monkeypatch.setattr(ci, "HANDSHAKE", _handshake({443: [_der(cert)]}))
    checked = admin.post(f"/api/monitoring/certificates/hosts/{host_a}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["ports"][0]["status"] == "ok"
    manual = admin.post(
        "/api/monitoring/certificates",
        json={"name": "VPN CA", "not_after": "2027-06-30", "host_id": host_b, "location": "vpn concentrator"},
    )
    assert manual.status_code == 201, manual.text
    assert manual.json()["source"] == "manual" and manual.json()["not_after"] == "2027-06-30T00:00:00Z"
    # Name fields are one line; notes may hold several.
    for field_ in ("name", "common_name", "issuer", "location"):
        for breaker in ("\n", " "):
            body = {"name": "VPN CA", "not_after": "2027-06-30", field_: f"VPN CA{breaker}second line"}
            refused = admin.post("/api/monitoring/certificates", json=body)
            assert refused.status_code == 400 and "one line" in refused.text, (field_, refused.text)
    noted = admin.post(
        "/api/monitoring/certificates", json={"name": "Lab CA", "not_after": "2027-06-30", "notes": "one\ntwo"}
    )
    assert noted.status_code == 201, noted.text
    assert admin.delete(f"/api/monitoring/certificates/{noted.json()['id']}").status_code == 200
    assert admin.post("/api/monitoring/certificates", json={"name": "x"}).status_code == 400
    assert (
        admin.post("/api/monitoring/certificates", json={"name": "x", "not_after": "2027-01-01", "port": 1}).status_code
        == 400
    )

    listed = admin.get("/api/monitoring/certificates").json()
    assert [c["source"] for c in listed["certificates"]] == ["scan", "manual"]  # soonest end first
    first = listed["certificates"][0]
    assert first["tier"] == "expiring" and first["days_left"] in (19, 20) and first["self_signed"] is True
    detail = admin.get(f"/api/monitoring/certificates/{first['id']}").json()
    assert detail["chain"][0]["fingerprint_sha256"] == first["fingerprint_sha256"]
    assert detail["schedule"]["last_result"] == "1 of 1 ports served a certificate"
    assert (
        admin.put(
            f"/api/monitoring/certificates/{first['id']}", json={"name": "x", "not_after": "2027-01-01"}
        ).status_code
        == 409
    )
    updated = admin.put(
        f"/api/monitoring/certificates/{manual.json()['id']}", json={"name": "VPN CA 2", "not_after": "2027-07-01"}
    )
    assert updated.status_code == 200 and updated.json()["host_id"] is None

    scoped = user_client(admin, "cert-reader", features=["monitoring"], read_groups=[group_a])
    mine = scoped.get("/api/monitoring/certificates").json()["certificates"]
    assert [c["host_id"] for c in mine] == [host_a]  # not host b's, not the hostless entry
    assert scoped.get(f"/api/monitoring/certificates/{manual.json()['id']}").status_code == 404
    assert scoped.post(f"/api/monitoring/certificates/hosts/{host_a}/check").status_code == 403  # read only
    assert scoped.get("/api/admin/monitoring/certificates/settings").status_code == 403

    writer = user_client(admin, "cert-writer", features=["monitoring", "monitoring.write"])
    assert writer.post(f"/api/monitoring/certificates/hosts/{host_a}/check").status_code == 200
    assert writer.put("/api/admin/monitoring/certificates/settings", json={"ports": [443]}).status_code == 403

    saved = admin.put("/api/admin/monitoring/certificates/settings", json={"ports": [443, 8443], "warning_days": 45})
    assert saved.status_code == 200 and saved.json()["ports"] == [443, 8443]
    assert admin.put("/api/admin/monitoring/certificates/settings", json={"ports": [70000]}).status_code == 400
    assert admin.get("/api/monitoring/certificates").json()["warning_days"] == 45
    override = admin.put(f"/api/admin/monitoring/certificates/overrides/group/{group_a}", json={"enabled": False})
    assert override.status_code == 200 and override.json()["overrides"][0]["enabled"] is False
    skipped = admin.post(f"/api/monitoring/certificates/hosts/{host_a}/check").json()
    assert skipped["skipped"] == "opted out"
    assert admin.get(f"/api/monitoring/certificates?host_id={host_a}").json()["certificates"] == []
    cleared = admin.put(f"/api/admin/monitoring/certificates/overrides/group/{group_a}", json={"enabled": None})
    assert cleared.json()["overrides"] == []
    assert admin.put("/api/admin/monitoring/certificates/overrides/site/1", json={}).status_code == 404
    assert admin.delete(f"/api/monitoring/certificates/{manual.json()['id']}").status_code == 200
    actions = {e.get("action") for e in admin.get("/api/admin/audit-events?limit=100").json()}
    assert {"certificate.checked", "certificate.created", "certificate.settings_updated"} <= actions
