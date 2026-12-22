"""Tests for the alert notification channel engine
(netcontrol.routes.notification_channels).

Covers:
  * sanitize_channel rejects incomplete configs and accepts valid ones
  * secret redaction + merge_secrets keep-on-mask behaviour
  * parse_channel_ids accepts JSON lists, comma strings, and real lists
  * formatters (pagerduty / webhook / teams / email) produce stable output
  * severity floor filters alerts below the per-channel threshold
  * dispatcher fans out to assigned channels and falls back to defaults
  * per-rule channel assignment overrides the default set
  * the stored outbox: a full channel drops its lowest-severity oldest
    notice onto the alert's timeline, the highest severity is sent first,
    a dead endpoint or a retry does not hold the channel, a restart
    mid-delivery sends each notice once, an edit keeps the notices
  * retry/backoff stops after max_retries
  * webhook/teams deliver real JSON to a local HTTP listener
  * email delivery builds a MIME message and calls the SMTP path
  * send_test_event delivers a synthetic probe
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from netcontrol.routes import notification_channels as nc


@pytest.fixture(autouse=True)
async def _clean_dispatcher():
    """Ensure no channels leak between tests."""
    await nc.stop_dispatcher()
    yield
    await nc.stop_dispatcher()


# ── Local HTTP capture listener ──────────────────────────────────────────────


class _HttpCapture:
    """Minimal HTTP/1.1 server that captures one JSON body per request and
    replies 200 (or a configurable status). Avoids an aiohttp dependency."""

    def __init__(self, status: int = 200):
        self.status = status
        self.bodies: list[dict] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/hook"

    async def _handle(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            clen = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    clen = int(line.split(b":", 1)[1].strip())
            body = await reader.readexactly(clen) if clen else b""
            try:
                self.bodies.append(json.loads(body.decode() or "{}"))
            except ValueError:
                self.bodies.append({"_raw": body.decode(errors="replace")})
        except Exception as exc:  # pragma: no cover - defensive
            self.bodies.append({"_err": str(exc)})
        finally:
            writer.write(f"HTTP/1.1 {self.status} OK\r\nContent-Length: 1\r\nConnection: close\r\n\r\n1".encode())
            try:
                await writer.drain()
            except Exception:
                pass
            writer.close()


_ALERT = {
    "alert_id": 7,
    "host_id": 3,
    "hostname": "core-sw1",
    "severity": "critical",
    "metric": "cpu",
    "alert_type": "threshold",
    "message": "CPU utilization at 99% (threshold: 90%)",
    "value": 99.0,
    "threshold": 90.0,
    "rule_id": 2,
    "dedup_key": "3:cpu:threshold",
    "timestamp": "2026-06-08T00:00:00Z",
}


async def _wait(predicate, timeout_s: float = 3.0) -> bool:
    for _ in range(int(timeout_s / 0.02)):
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


# ── Validation / sanitization ────────────────────────────────────────────────


def test_sanitize_rejects_unknown_type():
    assert nc.sanitize_channel({"id": "x", "type": "carrier-pigeon"}) is None


def test_sanitize_rejects_webhook_without_url():
    assert nc.sanitize_channel({"id": "x", "type": "webhook"}) is None


def test_sanitize_rejects_pagerduty_without_key():
    assert nc.sanitize_channel({"id": "x", "type": "pagerduty", "routing_key": ""}) is None


def test_sanitize_rejects_email_without_recipients():
    assert (
        nc.sanitize_channel({"id": "x", "type": "email", "smtp_host": "h", "mail_from": "a@b.c", "mail_to": ""}) is None
    )


def test_sanitize_rejects_teams_without_url():
    assert nc.sanitize_channel({"id": "x", "type": "teams", "teams_webhook_url": "notaurl"}) is None


def test_sanitize_accepts_each_type():
    assert nc.sanitize_channel({"id": "w", "type": "webhook", "webhook_url": "https://x/h"})
    assert nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "k"})
    assert nc.sanitize_channel({"id": "t", "type": "teams", "teams_webhook_url": "https://t/h"})
    assert nc.sanitize_channel({"id": "e", "type": "email", "smtp_host": "h", "mail_from": "a@b.c", "mail_to": "x@y.z"})


@pytest.mark.parametrize("platform,destination", [("matrix", "!opaque"), ("session", "05" + "a" * 64)])
def test_relay_requires_verified_https_recipient_and_secret(platform, destination):
    channel = {
        "id": "x",
        "type": platform,
        "chat_channel": destination,
        "relay_url": "https://relay.example.org/alert",
        "relay_token": "aa" * 32,
    }
    assert nc.sanitize_channel(channel)
    for change in (
        {"chat_channel": "display name"},
        {"verify_tls": False},
        {"relay_url": "http://relay.example.org/alert"},
        {"relay_url": "https://user@relay.example.org/alert"},
        {"relay_url": "https://relay.example.org/alert?secret=not-allowed"},
        {"relay_url": "https://[not-a-host/alert"},
        {"relay_token": nc.REDACTION_MASK},
    ):
        assert nc.sanitize_channel({**channel, **change}) is None


async def test_relay_redirect_fails_without_exposing_response_body(monkeypatch):
    cfg = nc.sanitize_channel(
        {
            "id": "x",
            "type": "matrix",
            "chat_channel": "!abc:example.org",
            "relay_url": "https://relay.example.org/alert",
            "relay_token": "aa" * 32,
        }
    )
    assert cfg is not None

    async def redirect(*args, **kwargs):
        return httpx.Response(302, text="private relay response")

    monkeypatch.setattr(nc, "send_request", redirect)
    with pytest.raises(RuntimeError, match=r"^matrix relay HTTP 302$"):
        await nc.deliver(cfg, _ALERT)


def test_sanitize_clamps_numeric_ranges():
    cfg = nc.sanitize_channel(
        {
            "id": "w",
            "type": "webhook",
            "webhook_url": "https://x/h",
            "queue_size": 1,
            "max_retries": 999,
            "backoff_base": 0.001,
        }
    )
    assert cfg.queue_size == 10
    assert cfg.max_retries == 20
    assert cfg.backoff_base == 0.1


def test_sanitize_falls_back_on_bad_severity():
    cfg = nc.sanitize_channel(
        {"id": "w", "type": "webhook", "webhook_url": "https://x/h", "severity_floor": "ALARMING"}
    )
    assert cfg.severity_floor == "warning"


def test_sanitize_channels_dedupes_ids():
    out = nc.sanitize_channels(
        [
            {"id": "w", "type": "webhook", "webhook_url": "https://x/h"},
            {"id": "w", "type": "webhook", "webhook_url": "https://y/h"},
            {"id": "bad", "type": "webhook"},
        ]
    )
    assert [c.id for c in out] == ["w"]


# ── Secret handling ──────────────────────────────────────────────────────────


def test_redaction_masks_secrets():
    cfg = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "supersecret"})
    redacted = nc.channel_config_to_dict(cfg)
    assert redacted["routing_key"] == nc.REDACTION_MASK
    clear = nc.channel_config_to_dict(cfg, redact_secrets=False)
    assert clear["routing_key"] == "supersecret"


def test_merge_secrets_keeps_existing_on_mask():
    existing = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "keepme"})
    incoming = {"id": "p", "type": "pagerduty", "routing_key": nc.REDACTION_MASK}
    merged = nc.merge_secrets(incoming, existing)
    assert merged["routing_key"] == "keepme"


def test_merge_secrets_overwrites_when_provided():
    existing = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "old"})
    merged = nc.merge_secrets({"id": "p", "type": "pagerduty", "routing_key": "new"}, existing)
    assert merged["routing_key"] == "new"


# ── parse_channel_ids ────────────────────────────────────────────────────────


def test_parse_channel_ids_variants():
    assert nc.parse_channel_ids('["a","b"]') == ["a", "b"]
    assert nc.parse_channel_ids("a, b ,c") == ["a", "b", "c"]
    assert nc.parse_channel_ids(["a", "b"]) == ["a", "b"]
    assert nc.parse_channel_ids("") == []
    assert nc.parse_channel_ids(None) == []


# ── Formatters ───────────────────────────────────────────────────────────────


def test_format_pagerduty_shape():
    cfg = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "rk"})
    body = nc.format_pagerduty(_ALERT, cfg)
    assert body["routing_key"] == "rk"
    assert body["event_action"] == "trigger"
    assert body["dedup_key"] == "3:cpu:threshold"
    assert body["payload"]["severity"] == "critical"
    assert body["payload"]["source"] == "core-sw1"
    assert body["payload"]["custom_details"]["value"] == 99.0


def test_format_pagerduty_maps_warning():
    cfg = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "rk"})
    body = nc.format_pagerduty({**_ALERT, "severity": "warning"}, cfg)
    assert body["payload"]["severity"] == "warning"


def test_format_webhook_shape():
    body = nc.format_webhook(_ALERT)
    assert body["source"] == "plexus"
    assert body["event"] == "monitoring.alert"
    assert body["hostname"] == "core-sw1"
    assert body["severity"] == "critical"
    assert body["value"] == 99.0


def test_format_teams_shape():
    body = nc.format_teams(_ALERT)
    assert body["@type"] == "MessageCard"
    assert body["themeColor"] == nc._TEAMS_COLOR["critical"]
    facts = {f["name"]: f["value"] for f in body["sections"][0]["facts"]}
    assert facts["Host"] == "core-sw1"
    assert facts["Severity"] == "CRITICAL"


def test_build_email_headers_and_body():
    cfg = nc.sanitize_channel(
        {
            "id": "e",
            "type": "email",
            "smtp_host": "h",
            "mail_from": "alerts@x.com",
            "mail_to": "a@y.com, b@y.com",
        }
    )
    msg = nc.build_email(_ALERT, cfg)
    assert "CRITICAL" in msg["Subject"]
    assert "core-sw1" in msg["Subject"]
    assert msg["From"] == "alerts@x.com"
    assert msg["To"] == "a@y.com, b@y.com"
    assert "CPU utilization at 99%" in msg.get_content()
    assert f"Host:      core-sw1 (id {_ALERT['host_id']})" in msg.get_content()


def test_build_email_of_an_alert_without_a_host_names_no_id():
    cfg = nc.sanitize_channel(
        {"id": "e", "type": "email", "smtp_host": "h", "mail_from": "plexus@example.com", "mail_to": "noc@example.com"}
    )
    msg = nc.build_email({**_ALERT, "host_id": None, "hostname": "Site-A"}, cfg)
    assert "Host:      Site-A\n" in msg.get_content()
    assert "(id" not in msg.get_content()


# ── Severity floor ───────────────────────────────────────────────────────────


async def test_severity_floor_drops_below_threshold():
    async with _HttpCapture() as cap:
        cfg = nc.sanitize_channel(
            {
                "id": "w",
                "type": "webhook",
                "webhook_url": cap.url,
                "severity_floor": "critical",
            }
        )
        await nc.start_dispatcher([cfg], default_channel_ids=["w"])
        # warning < critical floor -> dropped, never enqueued
        await nc.on_alert_created({**_ALERT, "severity": "warning", "channel_ids": ""})
        await asyncio.sleep(0.2)
        stats = {s["id"]: s for s in nc.get_stats()}
        assert stats["w"]["dropped_below_severity"] == 1
        assert stats["w"]["delivered"] == 0


# ── Dispatcher fan-out + defaults + per-rule selection ───────────────────────


async def test_default_channels_used_when_no_rule_assignment():
    async with _HttpCapture() as cap:
        w = nc.sanitize_channel({"id": "w", "type": "webhook", "webhook_url": cap.url})
        await nc.start_dispatcher([w], default_channel_ids=["w"])
        await nc.on_alert_created({**_ALERT, "channel_ids": ""})
        assert await _wait(lambda: len(cap.bodies) >= 1)
        assert cap.bodies[0]["source"] == "plexus"


async def test_per_rule_assignment_overrides_defaults():
    async with _HttpCapture() as cap_a, _HttpCapture() as cap_b:
        a = nc.sanitize_channel({"id": "a", "type": "webhook", "webhook_url": cap_a.url})
        b = nc.sanitize_channel({"id": "b", "type": "webhook", "webhook_url": cap_b.url})
        # default is channel b, but the alert's rule assigns only channel a
        await nc.start_dispatcher([a, b], default_channel_ids=["b"])
        await nc.on_alert_created({**_ALERT, "channel_ids": '["a"]'})
        assert await _wait(lambda: len(cap_a.bodies) >= 1)
        await asyncio.sleep(0.2)
        assert len(cap_a.bodies) == 1
        assert len(cap_b.bodies) == 0


async def test_disabled_channel_not_delivered():
    async with _HttpCapture() as cap:
        w = nc.sanitize_channel({"id": "w", "type": "webhook", "webhook_url": cap.url, "enabled": False})
        await nc.start_dispatcher([w], default_channel_ids=["w"])
        await nc.on_alert_created({**_ALERT, "channel_ids": ""})
        await asyncio.sleep(0.2)
        assert len(cap.bodies) == 0


async def test_teams_delivers_messagecard():
    async with _HttpCapture() as cap:
        t = nc.sanitize_channel({"id": "t", "type": "teams", "teams_webhook_url": cap.url})
        await nc.start_dispatcher([t], default_channel_ids=["t"])
        await nc.on_alert_created({**_ALERT, "channel_ids": ""})
        assert await _wait(lambda: len(cap.bodies) >= 1)
        assert cap.bodies[0]["@type"] == "MessageCard"


# ── Stored outbox (bounded, highest severity first, survives a restart) ──────


def _idle(cfg) -> nc.ChannelRuntime:
    """A running channel whose sender is not started: notices stay stored."""
    rt = nc.ChannelRuntime(config=cfg)
    nc._channels[cfg.id] = rt
    nc._default_channel_ids[:] = [cfg.id]
    return rt


def _start(rt: nc.ChannelRuntime) -> None:
    rt.task = asyncio.create_task(nc._channel_loop(rt))


async def _stored_alert(metric: str, severity: str = "warning") -> int:
    from routes import database as db

    await db.init_db()
    hosts = await db.get_all_hosts()
    if hosts:
        host_id = int(hosts[0]["id"])
    else:
        host_id = await db.add_host(await db.create_group("outbox-grp"), "outbox-sw1", "192.0.2.30")
    return await db.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric=metric,
        message=f"{metric} high on outbox-sw1",
        severity=severity,
        value=95.0,
        threshold=90.0,
    )


async def _outbox(channel_id: str) -> int:
    from routes import database as db

    return await db.count_notification_outbox(channel_id)


async def _notices(alert_id: int) -> list[dict]:
    from routes import database as db

    return await db.list_alert_notifications(alert_id)


def _webhook(cid: str = "w", **kw):
    return nc.sanitize_channel(
        {"id": cid, "name": "NOC hook", "type": "webhook", "webhook_url": "https://example.com/h", **kw}
    )


async def test_a_full_channel_drops_its_lowest_severity_oldest_notice_onto_the_timeline():
    rt = _idle(_webhook(queue_size=10, severity_floor="info"))
    oldest = await _stored_alert("cpu")
    await nc.on_alert_created({**_ALERT, "alert_id": oldest, "severity": "warning", "channel_ids": ""})
    for i in range(9):
        await nc.on_alert_created({**_ALERT, "alert_id": 900_000 + i, "severity": "warning", "channel_ids": ""})
    assert await _outbox("w") == 10
    # A critical notice pushes out the oldest warning, not itself.
    await nc.on_alert_created({**_ALERT, "alert_id": 900_100, "severity": "critical", "channel_ids": ""})
    # An info notice ranks lowest: it is the one dropped.
    info = await _stored_alert("memory", "info")
    await nc.on_alert_created({**_ALERT, "alert_id": info, "severity": "info", "channel_ids": ""})
    assert await _outbox("w") == 10
    assert rt.dropped_queue_full == 2
    for alert_id in (oldest, info):
        [row] = await _notices(alert_id)
        assert (row["channel_id"], row["ok"], row["attempts"]) == ("w", 0, 0)
        assert row["error"] == "Dropped: the channel's queue was full"


async def test_the_highest_severity_notice_is_sent_first(monkeypatch):
    sent: list[int] = []

    async def _deliver(cfg, alert):
        sent.append(alert["alert_id"])

    monkeypatch.setattr(nc, "deliver", _deliver)
    rt = _idle(_webhook(severity_floor="info", concurrency=1))
    for alert_id, severity in ((1, "warning"), (2, "info"), (3, "critical"), (4, "warning")):
        await nc.on_alert_created({**_ALERT, "alert_id": alert_id, "severity": severity, "channel_ids": ""})
    _start(rt)
    assert await _wait(lambda: len(sent) == 4)
    assert sent == [3, 1, 4, 2]
    # The last send deletes its stored notice after deliver() returns.
    await asyncio.gather(*rt.sending)
    assert await _outbox("w") == 0


async def test_a_dead_endpoint_does_not_hold_the_channel(monkeypatch):
    sent: list[int] = []
    hung = asyncio.Event()

    async def _deliver(cfg, alert):
        if alert["alert_id"] == 1:
            await hung.wait()  # an endpoint that never answers
        sent.append(alert["alert_id"])

    monkeypatch.setattr(nc, "deliver", _deliver)
    await nc.start_dispatcher([_webhook(concurrency=2)], default_channel_ids=["w"])
    for alert_id in (1, 2, 3):
        await nc.on_alert_created({**_ALERT, "alert_id": alert_id, "channel_ids": ""})
    # Alert 1 still hangs in its slot; the other slot sent 2 and 3.
    assert await _wait(lambda: sent == [2, 3] and nc.get_stats()[0]["sending"] == 1)


async def test_a_failed_send_waits_for_its_retry_without_holding_the_others(monkeypatch):
    sent: list[int] = []
    tries = {"n": 0}

    async def _deliver(cfg, alert):
        if alert["alert_id"] == 1:
            tries["n"] += 1
            if tries["n"] == 1:
                raise RuntimeError("HTTP 503")
        sent.append(alert["alert_id"])

    monkeypatch.setattr(nc, "deliver", _deliver)
    rt = _idle(_webhook(concurrency=1, max_retries=2, backoff_base=0.5, backoff_cap=1.0))
    for alert_id in (1, 2, 3):
        await nc.on_alert_created({**_ALERT, "alert_id": alert_id, "channel_ids": ""})
    _start(rt)
    assert await _wait(lambda: len(sent) == 3)
    assert sent == [2, 3, 1]
    assert tries["n"] == 2


async def test_a_restart_mid_delivery_sends_each_notice_once(monkeypatch):
    stored = await _stored_alert("cpu")
    started: list[int] = []

    async def _hang(cfg, alert):
        started.append(alert["alert_id"])
        await asyncio.Event().wait()  # cut off by the stop

    monkeypatch.setattr(nc, "deliver", _hang)
    await nc.start_dispatcher([_webhook(concurrency=2)], default_channel_ids=["w"])
    for alert_id in (stored, 900_001, 900_002):
        await nc.on_alert_created({**_ALERT, "alert_id": alert_id, "channel_ids": ""})
    assert await _wait(lambda: len(started) == 2)
    await nc.stop_dispatcher()  # the restart
    assert await _outbox("w") == 3

    sent: list[int] = []

    async def _deliver(cfg, alert):
        sent.append(alert["alert_id"])

    monkeypatch.setattr(nc, "deliver", _deliver)
    await nc.start_dispatcher([_webhook(concurrency=2)], default_channel_ids=["w"])
    assert await _wait(lambda: len(sent) == 3)
    await asyncio.sleep(0.2)
    assert sorted(sent) == sorted([stored, 900_001, 900_002])
    assert await _outbox("w") == 0
    assert [(r["ok"], r["attempts"]) for r in await _notices(stored)] == [(1, 1)]


async def test_an_edited_channel_keeps_its_notices(monkeypatch):
    sent: list[int] = []

    async def _deliver(cfg, alert):
        sent.append((cfg.name, alert["alert_id"]))

    monkeypatch.setattr(nc, "deliver", _deliver)
    _idle(_webhook())
    for alert_id in (1, 2):
        await nc.on_alert_created({**_ALERT, "alert_id": alert_id, "channel_ids": ""})
    await nc.apply_channels([_webhook(name="NOC hook renamed")])
    assert await _wait(lambda: len(sent) == 2)
    assert sorted(sent) == [("NOC hook renamed", 1), ("NOC hook renamed", 2)]


async def test_a_removed_channel_drops_its_notices_onto_the_timeline():
    _idle(_webhook("gone"))
    stored = await _stored_alert("cpu")
    await nc.on_alert_created({**_ALERT, "alert_id": stored, "channel_ids": ""})
    await nc.apply_channels([])
    assert await _outbox("gone") == 0
    [row] = await _notices(stored)
    assert (row["channel_id"], row["channel_name"], row["ok"], row["attempts"]) == ("gone", "NOC hook", 0, 0)
    assert row["error"] == "Dropped: the channel was removed"


def test_concurrency_is_kept_within_bounds():
    assert _webhook().concurrency == nc.DEFAULT_CONCURRENCY
    assert _webhook(concurrency=0).concurrency == 1
    assert _webhook(concurrency=500).concurrency == nc.MAX_CONCURRENCY
    assert nc.channel_config_to_dict(_webhook(concurrency=3))["concurrency"] == 3


async def test_migration_0197_makes_the_outbox_once():
    import importlib

    from routes import database as db

    await db.init_db()
    conn = await db.get_db()
    try:
        await conn.execute("DROP TABLE IF EXISTS notification_outbox")
        await conn.commit()
        migration = importlib.import_module("routes.migrations.0197_notification_outbox")
        await migration.up(conn)
        await migration.up(conn)
        cursor = await conn.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'notification_outbox' ORDER BY indexname"
        )
        names = [r[0] for r in await cursor.fetchall()]
    finally:
        await conn.close()
    assert "idx_notification_outbox_channel" in names


# ── Retry / backoff exhaustion ───────────────────────────────────────────────


async def test_retry_gives_up_after_max_retries(monkeypatch):
    attempts = {"n": 0}

    async def always_fail(cfg, alert):
        attempts["n"] += 1
        raise RuntimeError("boom")

    monkeypatch.setattr(nc, "deliver", always_fail)
    cfg = nc.sanitize_channel(
        {
            "id": "w",
            "type": "webhook",
            "webhook_url": "http://127.0.0.1:1/x",
            "max_retries": 2,
            "backoff_base": 0.1,
            "backoff_cap": 0.1,
        }
    )
    await nc.start_dispatcher([cfg], default_channel_ids=["w"])
    await nc.on_alert_created({**_ALERT, "channel_ids": ""})
    # 1 initial attempt + 2 retries = 3 total
    assert await _wait(lambda: attempts["n"] >= 3, timeout_s=3.0)
    await asyncio.sleep(0.2)
    assert attempts["n"] == 3
    stats = {s["id"]: s for s in nc.get_stats()}
    assert stats["w"]["delivered"] == 0
    assert stats["w"]["delivery_failures"] >= 3


# ── Email delivery path ──────────────────────────────────────────────────────


async def test_email_delivery_calls_smtp(monkeypatch):
    sent: list = []

    def fake_send(cfg, msg):
        sent.append((cfg.id, msg["To"], msg["Subject"]))

    monkeypatch.setattr(nc, "_send_email_blocking", fake_send)
    cfg = nc.sanitize_channel(
        {
            "id": "e",
            "type": "email",
            "smtp_host": "mail",
            "mail_from": "a@b.c",
            "mail_to": "oncall@x.com",
        }
    )
    await nc.start_dispatcher([cfg], default_channel_ids=["e"])
    await nc.on_alert_created({**_ALERT, "channel_ids": ""})
    assert await _wait(lambda: len(sent) >= 1)
    assert sent[0][0] == "e"
    assert sent[0][1] == "oncall@x.com"
    assert "CRITICAL" in sent[0][2]


def _email_channel(host: str):
    return nc.sanitize_channel(
        {"id": "e", "type": "email", "smtp_host": host, "mail_from": "a@example.com", "mail_to": "b@example.com"}
    )


async def test_email_delivery_refuses_a_guarded_smtp_host(monkeypatch):
    sent: list = []
    monkeypatch.setattr(nc, "_send_email_blocking", lambda cfg, msg: sent.append(cfg.id))
    with pytest.raises(nc.OutboundRequestError, match="SMTP server refused by the outbound address guard"):
        await nc.deliver(_email_channel("169.254.169.254"), _ALERT)
    monkeypatch.setenv("APP_SSRF_BLOCK_PRIVATE", "true")
    with pytest.raises(nc.OutboundRequestError, match="disallowed address"):
        await nc.deliver(_email_channel("10.0.0.25"), _ALERT)
    assert sent == []


async def test_admin_channel_save_refuses_a_guarded_smtp_host():
    from fastapi import HTTPException
    from netcontrol.routes import admin

    good = _email_channel("smtp.example.com")
    await admin._refuse_guarded_smtp_host(good)
    bad = _email_channel("169.254.169.254")
    with pytest.raises(HTTPException) as raised:
        await admin._refuse_guarded_smtp_host(bad)
    assert raised.value.status_code == 400 and "outbound address guard" in raised.value.detail
    # A save that keeps the stored server does not check it again.
    await admin._refuse_guarded_smtp_host(bad, bad)
    with pytest.raises(HTTPException):
        await admin._refuse_guarded_smtp_host(bad, good)


# ── Reconcile + test event ───────────────────────────────────────────────────


async def test_apply_channels_reconciles():
    async with _HttpCapture() as cap:
        a = nc.sanitize_channel({"id": "a", "type": "webhook", "webhook_url": cap.url})
        b = nc.sanitize_channel({"id": "b", "type": "webhook", "webhook_url": cap.url})
        await nc.start_dispatcher([a, b])
        assert set(nc._channels.keys()) == {"a", "b"}
        await nc.apply_channels([a])  # drop b
        assert set(nc._channels.keys()) == {"a"}


async def test_send_test_event_delivers_probe():
    async with _HttpCapture() as cap:
        w = nc.sanitize_channel({"id": "w", "type": "webhook", "webhook_url": cap.url})
        await nc.start_dispatcher([w])
        res = await nc.send_test_event("w")
        assert res["ok"] is True
        assert len(cap.bodies) == 1
        assert cap.bodies[0]["metric"] == "notification.test"


async def test_send_test_event_unknown_channel():
    res = await nc.send_test_event("nope")
    assert res["ok"] is False


# ── Stored error text ────────────────────────────────────────────────────────

# Invented values: what the channel is configured to send, and a credential
# the receiver names in its reply.
_AUTH_VALUE = "example-header-value-0001"
_ROUTING_KEY = "example-routing-key-0002"
_REPLY_TOKEN = "exampleReplyToken0003"


def _echoing_failure(cfg, alert):
    """A receiver that answers an error and quotes what it was sent."""
    raise RuntimeError(
        f"webhook HTTP 401: denied header {_AUTH_VALUE} routing {_ROUTING_KEY} "
        f"Authorization: Bearer {_REPLY_TOKEN} " + "x" * 2000
    )


def _secret_channel():
    return nc.sanitize_channel(
        {
            "id": "w",
            "type": "webhook",
            "webhook_url": "http://127.0.0.1:1/x",
            "webhook_auth_header": "X-Api-Key",
            "webhook_auth_value": _AUTH_VALUE,
            "routing_key": _ROUTING_KEY,
            "max_retries": 0,
        }
    )


def _assert_error_is_clean(text: str) -> None:
    assert "webhook HTTP 401" in text, "the error no longer says what failed"
    for secret in (_AUTH_VALUE, _ROUTING_KEY, _REPLY_TOKEN):
        assert secret not in text, "a failed delivery kept a secret in its error text"
    assert len(text) <= 500


async def test_last_error_keeps_no_secret_the_receiver_echoed(monkeypatch):
    async def fail(cfg, alert):
        _echoing_failure(cfg, alert)

    monkeypatch.setattr(nc, "deliver", fail)
    await nc.start_dispatcher([_secret_channel()], default_channel_ids=["w"])
    await nc.on_alert_created({**_ALERT, "channel_ids": ""})
    assert await _wait(lambda: nc.get_stats()[0]["delivery_failures"] >= 1)
    _assert_error_is_clean(nc.get_stats()[0]["last_error"])


async def test_send_test_event_error_keeps_no_secret_the_receiver_echoed(monkeypatch):
    async def fail(cfg, alert):
        _echoing_failure(cfg, alert)

    monkeypatch.setattr(nc, "deliver", fail)
    await nc.start_dispatcher([_secret_channel()])
    res = await nc.send_test_event("w")
    assert res["ok"] is False
    _assert_error_is_clean(res["error"])


# ── Notice templates ─────────────────────────────────────────────────────────


def test_a_template_names_only_known_variables():
    assert nc.template_problem("{severity} on {hostname}: {message}") == ""
    assert nc.template_problem("plain text and {} braces") == ""
    problem = nc.template_problem("{hostname} {__class__} {password}")
    assert "{__class__}" in problem and "{password}" in problem and "hostname" not in problem.split("Known")[0]


def test_render_template_fills_the_variables_and_nothing_else():
    text = nc.render_template("[{state}] {severity} {hostname}/{metric} {value} {unknown} {summary}", _ALERT)
    assert text == "[Raised] critical core-sw1/cpu 99.0 {unknown} [Plexus][CRITICAL] core-sw1: cpu"
    resolved = nc.render_template("{state} {threshold}", {**_ALERT, "event": "resolved", "threshold": None})
    assert resolved == "Resolved "
    # A value is put in as text: braces in it are not expanded again.
    assert nc.render_template("{message}", {**_ALERT, "message": "{hostname}"}) == "{hostname}"


async def test_a_channel_template_sets_the_title_and_text_of_its_notices():
    async with _HttpCapture() as cap:
        t = nc.sanitize_channel(
            {
                "id": "t",
                "type": "teams",
                "teams_webhook_url": cap.url,
                "title_template": "{severity}:\n {hostname}",
                "body_template": "Check {hostname} ({metric} = {value})",
            }
        )
        await nc.start_dispatcher([t], default_channel_ids=["t"])
        await nc.on_alert_created({**_ALERT, "channel_ids": ""})
        assert await _wait(lambda: len(cap.bodies) >= 1)
        card = cap.bodies[0]
        # The title is one line.
        assert card["title"] == card["summary"] == "critical: core-sw1"
        assert card["sections"][0]["text"] == "Check core-sw1 (cpu = 99.0)"
    msg = nc.build_email(nc.templated_notice(_email_channel("smtp.example.com"), _ALERT), _email_channel("x"))
    assert msg["Subject"] == "[Plexus][CRITICAL] core-sw1: cpu"  # no template: the built-in wording
    cfg = nc.sanitize_channel(
        {
            **nc.channel_config_to_dict(_email_channel("smtp.example.com"), redact_secrets=False),
            "title_template": "{state} {hostname}",
        }
    )
    assert nc.build_email(nc.templated_notice(cfg, _ALERT), cfg)["Subject"] == "Raised core-sw1"


async def test_admin_channel_save_refuses_an_unknown_template_variable():
    from fastapi import HTTPException
    from netcontrol.routes import admin

    good = _webhook(title_template="{hostname}", body_template="{message}")
    admin._refuse_bad_templates(good)
    with pytest.raises(HTTPException) as raised:
        admin._refuse_bad_templates(_webhook(body_template="{secret}"))
    assert raised.value.status_code == 400 and "{secret}" in raised.value.detail


# ── Routing rules ────────────────────────────────────────────────────────────


def test_routes_are_sanitized_and_checked():
    assert nc.route_problem({"channel_ids": []}, {"a"}) == "A routing rule needs at least one channel."
    assert "Unknown channel" in nc.route_problem({"channel_ids": ["zz"]}, {"a"})
    assert "severities" in nc.route_problem({"channel_ids": ["a"], "severities": ["major"]}, {"a"})
    assert "alert type" in nc.route_problem({"channel_ids": ["a"], "sources": ["Bad Source"]}, {"a"})
    assert nc.route_problem({"channel_ids": ["a"], "severities": ["critical"], "sources": ["syslog"]}, {"a"}) == ""
    routes = nc.sanitize_routes(
        [
            {"id": "r1", "channel_ids": ["a", "gone"], "group_ids": [3, "3", -1], "severities": ["CRITICAL"]},
            {"id": "r1", "channel_ids": ["a"]},  # a repeated id
            {"id": "r2", "channel_ids": ["gone"]},  # no channel left
            "not a rule",
        ],
        {"a"},
    )
    assert [nc.route_to_dict(r) for r in routes] == [
        {
            "id": "r1",
            "name": "r1",
            "enabled": True,
            "channel_ids": ["a"],
            "group_ids": [3],
            "site_ids": [],
            "severities": ["critical"],
            "sources": [],
            "stop": False,
        }
    ]


def test_routed_channels_follow_the_conditions_and_stop():
    routes = nc.sanitize_routes(
        [
            {"id": "crit-site", "channel_ids": ["pager"], "site_ids": [7], "severities": ["critical"], "stop": True},
            {"id": "syslog", "channel_ids": ["noc"], "sources": ["syslog", "trap"]},
            {"id": "group", "channel_ids": ["team"], "group_ids": [4]},
            {"id": "off", "channel_ids": ["never"], "enabled": False},
        ]
    )
    host = {"id": 3, "group_id": 4, "site_id": 7}
    assert nc.routed_channel_ids(routes, _ALERT, host) == ["pager"]  # critical at site 7, then stop
    warning = {**_ALERT, "severity": "warning"}
    assert nc.routed_channel_ids(routes, warning, host) == ["team"]
    assert nc.routed_channel_ids(routes, {**warning, "alert_type": "syslog"}, host) == ["noc", "team"]
    # An alert of no inventory host matches no group or site condition.
    assert nc.routed_channel_ids(routes, {**_ALERT, "host_id": None}, None) == []


async def test_routing_rules_add_channels_and_the_defaults_stay_the_fallback():
    from routes import database as db

    await db.init_db()
    group_id = await db.create_group("route-grp")
    host_id = await db.add_host(group_id, "route-sw1", "192.0.2.41")
    async with _HttpCapture() as cap_a, _HttpCapture() as cap_b, _HttpCapture() as cap_d:
        a = nc.sanitize_channel({"id": "a", "type": "webhook", "webhook_url": cap_a.url})
        b = nc.sanitize_channel({"id": "b", "type": "webhook", "webhook_url": cap_b.url})
        d = nc.sanitize_channel({"id": "d", "type": "webhook", "webhook_url": cap_d.url})
        routes = nc.sanitize_routes([{"id": "g", "channel_ids": ["a"], "group_ids": [group_id]}])
        await nc.start_dispatcher([a, b, d], default_channel_ids=["d"], routes=routes)
        # The host's group routes to a; the rule's own channel b too; no default.
        await nc.on_alert_created({**_ALERT, "host_id": host_id, "channel_ids": '["b"]'})
        assert await _wait(lambda: len(cap_a.bodies) == 1 and len(cap_b.bodies) == 1)
        # A route matched: the defaults are not added.
        await nc.on_alert_created({**_ALERT, "host_id": host_id, "channel_ids": ""})
        assert await _wait(lambda: len(cap_a.bodies) == 2)
        # Another host matches no route: the defaults.
        await nc.on_alert_created({**_ALERT, "host_id": host_id + 1000, "channel_ids": ""})
        assert await _wait(lambda: len(cap_d.bodies) == 1)
        # A policy step names its own channels: no routing.
        await nc.on_alert_created({**_ALERT, "host_id": host_id, "event": "policy_step", "channel_ids": '["b"]'})
        assert await _wait(lambda: len(cap_b.bodies) == 2)
        await asyncio.sleep(0.2)
        assert (len(cap_a.bodies), len(cap_d.bodies)) == (2, 1)


async def test_a_syslog_alert_goes_to_its_rules_channels(monkeypatch):
    from netcontrol import syslog_rules

    asked: list[str] = []

    async def _channels(metric):
        asked.append(metric)
        return ["b"]

    monkeypatch.setattr(syslog_rules, "rule_channel_ids", _channels)
    nc._default_channel_ids[:] = ["d"]
    syslog = {**_ALERT, "alert_type": "syslog", "metric": "syslog_custom_4", "channel_ids": ""}
    assert await nc.target_channel_ids(syslog) == ["b"]
    assert await nc.target_channel_ids({**syslog, "event": "resolved"}) == ["b"]
    assert await nc.target_channel_ids({**_ALERT, "channel_ids": ""}) == ["d"]
    assert asked == ["syslog_custom_4", "syslog_custom_4"]


# ── Rate limit and digest ────────────────────────────────────────────────────


async def test_a_storm_past_the_rate_limit_goes_as_one_digest(monkeypatch):
    sent: list[dict] = []

    async def _deliver(cfg, alert):
        sent.append(alert)

    monkeypatch.setattr(nc, "deliver", _deliver)
    rt = _idle(_webhook(severity_floor="info", rate_limit_count=2, rate_limit_window_seconds=60, concurrency=8))
    ids = [await _stored_alert(f"storm{i}", "critical" if i == 3 else "warning") for i in range(6)]
    for alert_id in ids:
        await nc.on_alert_created({**_ALERT, "alert_id": alert_id, "severity": "warning", "channel_ids": ""})
    await nc._claim_pass(rt)
    assert await _wait(lambda: len(sent) == 2)
    await asyncio.gather(*rt.sending)
    # At the limit: the other four wait, held for a digest.
    await nc._claim_pass(rt)
    assert rt.storm and await _outbox("w") == 4 and len(sent) == 2
    # The window ends: one digest of the four.
    rt.sent_at = type(rt.sent_at)(t - 61 for t in rt.sent_at)
    await nc._claim_pass(rt)
    assert await _wait(lambda: len(sent) == 3)
    await asyncio.gather(*rt.sending)
    digest = sent[2]
    assert nc.is_digest(digest) and digest["digest_count"] == 4
    assert nc.alert_summary(digest) == "[Plexus][WARNING DIGEST] 4 notices held by the rate limit"
    assert digest["message"].startswith("4 notices arrived while this channel was at its limit of 2 in 60 seconds:")
    assert len(digest["digest_items"]) == 4
    assert await _outbox("w") == 0 and not rt.storm
    assert (rt.digests_sent, rt.folded) == (1, 4)
    [row] = await _notices(ids[-1])
    assert (row["ok"], row["error"]) == (1, "In a digest of 4 notices")
    # The digest counts as one notice in the new window: one more goes alone.
    await nc.on_alert_created({**_ALERT, "alert_id": ids[0], "severity": "warning", "channel_ids": ""})
    await nc._claim_pass(rt)
    assert await _wait(lambda: len(sent) == 4)
    assert not nc.is_digest(sent[3])


async def test_a_failed_digest_is_retried_as_a_digest(monkeypatch):
    calls: list[dict] = []

    async def _deliver(cfg, alert):
        calls.append(alert)
        raise RuntimeError("down")

    monkeypatch.setattr(nc, "deliver", _deliver)
    rt = _idle(_webhook(severity_floor="info", rate_limit_count=1, rate_limit_window_seconds=60, max_retries=0))
    for i in range(3):
        await nc.on_alert_created({**_ALERT, "alert_id": 800_000 + i, "severity": "warning", "channel_ids": ""})
    rt.sent_at.append(nc.time.monotonic())
    await nc._claim_pass(rt)
    assert rt.storm
    rt.sent_at.clear()
    await nc._claim_pass(rt)
    await asyncio.gather(*rt.sending)
    # No retries left: every held notice is given up on, none sent alone.
    assert len(calls) == 1 and nc.is_digest(calls[0]) and calls[0]["digest_count"] == 3
    assert await _outbox("w") == 0


def test_digest_formats():
    cfg = _webhook(rate_limit_count=5)
    digest = nc.build_digest(cfg, [_ALERT, {**_ALERT, "severity": "info", "event": "resolved"}])
    assert digest["severity"] == "critical"
    assert nc.format_webhook(digest)["event"] == "monitoring.digest"
    assert nc.format_webhook(digest)["digest_count"] == 2
    assert [i["state"] for i in digest["digest_items"]] == ["Raised", "Resolved"]
    assert dict(nc.alert_facts(digest))["Notices"] == "2"
    assert "Resolved: core-sw1: cpu" in nc.build_email(digest, _email_channel("smtp.example.com")).get_content()
    # A template does not change a digest.
    templated = _webhook(rate_limit_count=5, title_template="{hostname}")
    assert nc.templated_notice(templated, digest) is digest


def test_rate_limit_settings_are_kept_within_bounds():
    cfg = _webhook(rate_limit_count=-3, rate_limit_window_seconds=1)
    assert (cfg.rate_limit_count, cfg.rate_limit_window_seconds) == (0, nc.RATE_WINDOW_MIN)
    cfg = _webhook(rate_limit_count="20", rate_limit_window_seconds=10**9)
    assert (cfg.rate_limit_count, cfg.rate_limit_window_seconds) == (20, nc.RATE_WINDOW_MAX)
    assert nc.channel_config_to_dict(cfg)["rate_limit_count"] == 20
