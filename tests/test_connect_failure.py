"""What a source says when its API host does not answer: the reason, and a
refused TLS certificate told apart from a device that cannot be reached.

The certificate cases run each client against a real TLS server on loopback
with a self-signed certificate.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from netcontrol.integrations.appgate.client import AppgateClient
from netcontrol.integrations.fmc.client import FmcApiError, FmcClient
from netcontrol.integrations.http_common import certificate_refusal, connect_failure
from netcontrol.integrations.opnsense.client import OpnsenseClient
from netcontrol.integrations.panorama.client import PanoramaClient
from netcontrol.routes import meraki_topology

OPTION = "Verify the FMC certificate"


def _raised_from(cause: BaseException) -> httpx.ConnectError:
    exc = httpx.ConnectError("failed")
    exc.__cause__ = cause
    return exc


@pytest.fixture
def self_signed(tmp_path) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "device.pem"
    pem.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    return context


async def _answer_401(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
    except OSError, asyncio.IncompleteReadError:
        pass
    finally:
        writer.close()


_MESSAGES = {
    "fmc": meraki_topology._fmc_error_message,
    "panorama": meraki_topology._panorama_error_message,
    "appgate": meraki_topology._appgate_error_message,
    "opnsense": meraki_topology._opnsense_error_message,
}


async def _first_call_message(vendor: str, url: str, **kwargs) -> str:
    """What the operator reads when the first call of ``vendor`` fails."""
    kwargs.update(max_retries=0, timeout=5.0)
    if vendor == "fmc":
        client, call = (c := FmcClient(url, "u", "p", **kwargs)), lambda: c.login()
    elif vendor == "panorama":
        client, call = (c := PanoramaClient(url, api_key="k", **kwargs)), lambda: c.login()
    elif vendor == "appgate":
        client, call = (c := AppgateClient(url, "u", "p", **kwargs)), lambda: c.login()
    else:
        client, call = (c := OpnsenseClient(url, "k", "s", **kwargs)), lambda: c.get("core/firmware/status")
    async with client:
        with pytest.raises(RuntimeError) as raised:
            await call()
    return _MESSAGES[vendor](raised.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("vendor", "option"),
    [
        ("fmc", "Verify the FMC certificate"),
        ("panorama", "Verify the Panorama certificate"),
        ("appgate", "Verify the Controller certificate"),
        ("opnsense", "Verify the TLS certificate"),
    ],
)
async def test_a_self_signed_certificate_is_named_with_the_checkbox(vendor, option, self_signed, monkeypatch):
    monkeypatch.setenv("APP_SSRF_ALLOW", "localhost,127.0.0.1")
    server = await asyncio.start_server(_answer_401, "127.0.0.1", 0, ssl=self_signed)
    async with server:
        url = f"https://localhost:{server.sockets[0].getsockname()[1]}"
        message = await _first_call_message(vendor, url)
        unchecked = await _first_call_message(vendor, url, verify_tls=False)
    assert "does not trust its TLS certificate (self-signed certificate)" in message
    assert f"untick '{option}'" in message
    assert "Could not reach" not in message
    # With the check off the request gets through to the 401.
    assert "HTTP 401" in unchecked


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (_raised_from(socket.gaierror(socket.EAI_NONAME, "x")), "the host name does not resolve"),
        (_raised_from(ConnectionRefusedError(111, "refused")), "the connection was refused"),
        (httpx.ConnectTimeout("slow"), "no answer in time (the connection was not accepted)"),
        (_raised_from(ssl.SSLError(1, "wrong version")), "the TLS handshake failed"),
        (httpx.ConnectError("no route"), "could not connect (check the address"),
    ],
)
def test_connect_failure_gives_the_reason(exc, reason):
    message = connect_failure(exc, "the FMC", OPTION)
    assert message.startswith(f"Could not reach the FMC: {reason}")
    # Only a refused certificate points at the checkbox.
    assert OPTION not in message and certificate_refusal(exc) is None


@pytest.mark.asyncio
async def test_a_failure_after_the_login_gives_the_reason_too():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(204, headers={"X-auth-access-token": "t"})
        raise httpx.ReadTimeout("slow")

    client = FmcClient(
        "https://fmc.example.com",
        "u",
        "p",
        transport=httpx.MockTransport(handler),
        requests_per_second=1000,
        max_retries=0,
    )
    async with client:
        with pytest.raises(FmcApiError, match=r"^Could not reach the FMC: no answer in time \(GET /x\)$"):
            await client.get("/x")
