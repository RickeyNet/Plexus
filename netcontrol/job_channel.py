"""Outbound mTLS job channel and lease supervisor, independent of monitoring."""

import asyncio
import hashlib
import json
import logging
import os
import ssl
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from uvicorn.protocols.http.h11_impl import H11Protocol

from netcontrol.job_worker import CONTRACT, EVENT_LIMIT, JOB_PATH, LINE_LIMIT, PROGRESS, available
from netcontrol.routes.outbound_http import PinnedTransport, guard_url

LOGGER = logging.getLogger(__name__)
Exchange = Callable[..., Awaitable[dict]]


def _fingerprint(key) -> str:
    return hashlib.sha256(key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()


class PairedHTTPS(H11Protocol):
    """Expose only a transport-verified TLS identity, never a forwarded header."""

    def connection_made(self, transport):
        super().connection_made(transport)
        tls = transport.get_extra_info("ssl_object")
        if not tls or tls.context.verify_mode == ssl.CERT_NONE or not tls.getpeercert():
            return
        cert = x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))
        if cert.not_valid_after_utc - cert.not_valid_before_utc > timedelta(days=1):
            return
        identity = _fingerprint(cert.public_key())
        app = self.app

        async def verified(scope, receive, send):
            if datetime.now(UTC) < cert.not_valid_after_utc:
                scope["plexus.job_peer"] = identity
            await app(scope, receive, send)

        self.app = verified


def _transient(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (408, 429, 500, 502, 503, 504)
    return isinstance(exc, (OSError, TimeoutError, httpx.TransportError))


class _Progress:
    """One in-memory resend window per attempt. The pipe carries masked frames only."""

    def __init__(self) -> None:
        self.window: deque[str | dict] = deque(maxlen=256)
        self.sequence = self.ack = 0
        self.stopped = False

    async def read(self, pipe: asyncio.StreamReader) -> None:
        while raw := await pipe.readline():
            if self.sequence == EVENT_LIMIT:
                continue
            try:
                frame = json.loads(raw)
                if isinstance(frame, dict):
                    if (set(frame) != {"level", "message"} or frame["level"] not in ("info", "success", "warn", "sep")
                            or not isinstance(frame["message"], str) or not 0 < len(frame["message"]) <= LINE_LIMIT):
                        frame = "gap"
                elif frame not in PROGRESS:
                    frame = "gap"
            except ValueError:
                frame = "gap"
            self.sequence += 1
            self.window.append("gap" if self.sequence == EVENT_LIMIT else frame)

    async def flush(self, exchange: Exchange, attempt: str) -> None:
        first = self.sequence - len(self.window) + 1
        start = self.ack + 1
        batch: list[str | dict]
        if start < first:
            start, batch = first - 1, ["gap"]
        else:
            batch = list(self.window)[start - first:start - first + 16]
        reply = await exchange("progress", attempt, sequence=start, codes=batch)
        self.stopped |= bool(reply.get("stop"))
        ack = reply["ack"]
        if type(ack) is not int or not self.ack <= ack <= self.sequence:
            raise ValueError("Invalid progress acknowledgement")
        self.ack = ack

    async def deliver(self, exchange: Exchange, attempt: str, process, reader: asyncio.Task) -> None:
        while not reader.done() or self.ack < self.sequence:
            if self.ack < self.sequence:
                try:
                    await self.flush(exchange, attempt)
                    if self.stopped and process.returncode is None:
                        process.kill()
                except Exception as exc:
                    if not _transient(exc):
                        if process.returncode is None:
                            process.kill()
                        return
            if not reader.done() or self.ack < self.sequence:
                await asyncio.sleep(0.4)


async def supervise(attempt: str, exchange: Exchange) -> None:
    """Never retry a claim or start a second process, even after a lost final acknowledgement."""
    if not await available():
        return
    claim = await exchange("claim", attempt)
    payload = claim.pop("payload", None)
    if not payload or payload["contract"] != CONTRACT:
        return
    process = None
    progress = _Progress()
    tasks: list[asyncio.Task] = []
    deadline = time.monotonic() + 25
    outcome = "unknown"
    try:
        while not progress.stopped and time.monotonic() < deadline:
            sent = time.monotonic()
            try:
                async with asyncio.timeout(min(5, deadline - sent)):
                    result = await exchange("renew", attempt)
            except Exception as exc:
                if progress.stopped:
                    break
                if not _transient(exc):
                    return
                await asyncio.sleep(min(1, max(0, deadline - time.monotonic())))
                continue
            if progress.stopped or not result.get("lease"):
                progress.stopped = True
                break
            now = time.monotonic()
            if now >= deadline:
                break
            deadline = min(sent + result["lease"] - 2, sent + 28)
            if deadline <= now:
                break
            if process is None:
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-B", "-m", "netcontrol.job_worker", env={}, stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                )
                if process.stdout is None:
                    break
                reader = asyncio.create_task(progress.read(process.stdout))
                tasks = [reader, asyncio.create_task(progress.deliver(exchange, attempt, process, reader))]
                payload["deadline"] = deadline
                line = json.dumps(payload)
                payload.clear()
            else:
                line = str(deadline)
            code = process.returncode
            if code is None:
                if process.stdin is None:
                    break
                process.stdin.write((line + "\n").encode())
                del line
                try:
                    code = await asyncio.wait_for(process.wait(), max(0, min(5, deadline - time.monotonic())))
                except TimeoutError:
                    continue
            outcome = {0: "success", 1: "failed"}.get(code, "unknown")
            if progress.stopped:
                break
            # Continue renewing after exit while a disconnected channel
            # drains. Reserve time for a final receipt at the hard limit.
            _, pending = await asyncio.wait(tasks, timeout=max(0, min(5, deadline - time.monotonic() - 5)))
            if not pending or deadline - time.monotonic() <= 5 or progress.stopped:
                break
        if progress.stopped and tasks:
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            # A stop ends device work immediately, not the resend window.
            # No more renewals: drain to EOF and the last ack within the
            # existing lease, reserving one second for the stop receipt.
            await asyncio.wait(tasks, timeout=max(0, deadline - time.monotonic() - 1))
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    while time.monotonic() < deadline:
        try:
            reply = await exchange("cancelled" if progress.stopped else outcome, attempt, sequence=progress.sequence)
            if reply.get("stop") and not progress.stopped:
                progress.stopped = True
                continue
            break
        except Exception as exc:
            if not _transient(exc):
                break
            await asyncio.sleep(1)


async def _pair(certificate: str, ca_pem: str) -> ssl.SSLContext:
    """Out-of-band CA enrollment. Only the signed public certificate comes from disk."""
    if sys.platform != "linux":
        raise RuntimeError("Memory-only pairing requires Linux")
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Plexus job poller")])
    csr = x509.CertificateSigningRequestBuilder().subject_name(name).sign(key, hashes.SHA256())
    print("Job key SHA256:", _fingerprint(key.public_key()), flush=True)
    print(csr.public_bytes(serialization.Encoding.PEM).decode(), flush=True)
    context = ssl.create_default_context(cadata=ca_pem or None)
    fd = os.memfd_create("job-identity")
    try:
        os.write(fd, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        while True:
            try:
                context.load_cert_chain(certificate, f"/proc/self/fd/{fd}")
                return context
            except OSError:
                await asyncio.sleep(5)
    finally:
        os.close(fd)


async def job_loop(url: str, token: str, certificate: str, ca_pem: str) -> None:
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.username or parts.query or parts.fragment
            or os.getenv("SSLKEYLOGFILE") or not await available()):
        LOGGER.error("Jobs unavailable: verified HTTPS, SSH support and an isolated Linux worker are required.")
        return
    endpoint = url.rstrip("/") + JOB_PATH
    addresses = await guard_url(endpoint)
    context = await _pair(str(Path(certificate).resolve()), ca_pem)
    transport = PinnedTransport(httpx.URL(endpoint).host, addresses,
                                httpx.AsyncHTTPTransport(verify=context, trust_env=False))
    async with httpx.AsyncClient(transport=transport, follow_redirects=False, trust_env=False,
                                 timeout=4, headers={"Authorization": f"Bearer {token}"}) as client:
        running: asyncio.Task | None = None

        async def exchange(action: str, attempt: str, **updates) -> dict:
            response = await client.post(endpoint, json={
                "action": action, "attempt": attempt, "contract": CONTRACT, "free": running is None, **updates,
            })
            response.raise_for_status()
            return response.json()

        try:
            while True:
                delay = 5
                try:
                    if running and running.done():
                        finished, running = running, None
                        await finished
                    if running is None and not await available():
                        LOGGER.error("Job worker no longer ready; monitoring continues.")
                        return
                    offer = await exchange("pull", "")
                    if running is None and offer.get("attempt"):
                        running = asyncio.create_task(supervise(offer["attempt"], exchange))
                except httpx.HTTPStatusError as exc:
                    if running and not _transient(exc):
                        running.cancel()
                        await asyncio.gather(running, return_exceptions=True)
                        running = None
                    if exc.response.status_code == 404:
                        delay = 60
                except Exception:
                    LOGGER.warning("Job channel unavailable; monitoring continues.")
                await asyncio.sleep(delay)
        finally:
            if running:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
