"""A scheduled report run is delivered through the notification channel its
report names; a failed delivery is kept on the run and never fails it.

The channel is a test webhook whose send is replaced here: nothing leaves the
machine. Every name below is invented test data.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from netcontrol.routes import notification_channels as nc, reporting as reporting_module, state

from mcp_helpers import admin_client


def _channel(**over) -> nc.ChannelConfig:
    raw = {
        "id": "noc-hook",
        "name": "NOC hook",
        "type": "webhook",
        "webhook_url": "https://hooks.example.com/report",
        "webhook_auth_header": "X-Token",
        "webhook_auth_value": "s3cret-token-value",
        **over,
    }
    cfg = nc.sanitize_channel(raw)
    assert cfg is not None
    return cfg


@pytest.fixture
def channels(monkeypatch):
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [_channel()])
    monkeypatch.setattr(nc, "_guard_url", AsyncMock(return_value=None))
    recorded = AsyncMock()
    monkeypatch.setattr(reporting_module.db, "set_report_run_delivery", recorded)
    return recorded


_DEF = {"id": 7, "name": "Weekly availability", "report_type": "availability"}
_OUTCOME = {"run_id": 41, "row_count": 12, "artifacts": [{"file_name": "availability_x.csv"}]}
_PARAMS = {"days": 7, "channel_id": "noc-hook"}


async def test_delivery_sends_a_notice_and_records_sent(monkeypatch, channels):
    sent = []

    async def fake_send(method, url, **kwargs):
        sent.append((method, url, kwargs))
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(nc, "send_request", fake_send)

    assert await reporting_module._deliver_report_run(_DEF, "availability", _PARAMS, _OUTCOME) is True

    assert len(sent) == 1
    method, url, kwargs = sent[0]
    assert (method, url) == ("POST", "https://hooks.example.com/report")
    assert kwargs["headers"]["X-Token"] == "s3cret-token-value"
    body = kwargs["json"]
    assert body["metric"] == "report"
    assert "Weekly availability" in body["message"]
    assert "Rows: 12" in body["message"]
    assert "availability_x.csv" in body["message"]
    channels.assert_awaited_once_with(41, "sent", "NOC hook")


async def test_failed_delivery_is_recorded_without_the_secret(monkeypatch, channels):
    async def refuse(method, url, **kwargs):
        return httpx.Response(500, text="boom s3cret-token-value")

    monkeypatch.setattr(nc, "send_request", refuse)

    assert await reporting_module._deliver_report_run(_DEF, "availability", _PARAMS, _OUTCOME) is False

    channels.assert_awaited_once()
    run_id, status, name, error = channels.await_args.args
    assert (run_id, status, name) == (41, "failed", "NOC hook")
    assert "500" in error
    assert "s3cret-token-value" not in error


async def test_missing_or_disabled_channel_fails_the_delivery(monkeypatch, channels):
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [_channel(enabled=False)])
    assert await reporting_module._deliver_report_run(_DEF, "availability", _PARAMS, _OUTCOME) is False
    assert channels.await_args.args[1:3] == ("failed", "NOC hook")

    channels.reset_mock()
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [])
    assert await reporting_module._deliver_report_run(_DEF, "availability", _PARAMS, _OUTCOME) is False
    assert channels.await_args.args[1:3] == ("failed", "noc-hook")


async def test_a_report_without_a_channel_sends_nothing(monkeypatch, channels):
    monkeypatch.setattr(nc, "send_request", AsyncMock(side_effect=AssertionError("sent")))
    assert await reporting_module._deliver_report_run(_DEF, "availability", {"days": 7}, _OUTCOME) is True
    channels.assert_not_awaited()


async def test_scheduler_delivers_and_counts_a_failed_delivery(monkeypatch, channels):
    now = datetime.now(UTC)
    definition = {
        **_DEF,
        "parameters_json": json.dumps(_PARAMS),
        "schedule": "1h",
        "last_run_at": (now - timedelta(hours=2)).isoformat(),
    }
    monkeypatch.setattr(reporting_module.db, "list_report_definitions", AsyncMock(return_value=[definition]))
    monkeypatch.setattr(reporting_module, "_execute_report_run", AsyncMock(return_value=_OUTCOME))
    update = AsyncMock()
    monkeypatch.setattr(reporting_module.db, "update_report_definition_last_run", update)
    monkeypatch.setattr(reporting_module.db, "delete_old_report_runs", AsyncMock(return_value=0))
    monkeypatch.setattr(nc, "send_request", AsyncMock(return_value=httpx.Response(503, text="down")))

    result = await reporting_module._run_scheduled_reports_once()

    # The run itself succeeded; only its delivery failed.
    assert (result["ran"], result["errors"], result["delivery_failed"]) == (1, 0, 1)
    update.assert_awaited_once_with(7)
    assert channels.await_args.args[1] == "failed"


def test_saving_a_report_checks_its_channel(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [_channel()])

    def save(channel_id):
        return admin.post(
            "/api/reports",
            json={
                "name": "with channel",
                "report_type": "availability",
                "parameters_json": json.dumps({"days": 7, "channel_id": channel_id}),
                "schedule": "@daily",
            },
        )

    assert save("noc-hook").status_code == 201
    assert save("").status_code == 201
    assert save("nope").status_code == 422
    assert save(5).status_code == 422


# ── Email delivery, checked against a local SMTP test sender ────────────────


class _SmtpSink:
    """A tiny SMTP server on 127.0.0.1 that keeps what it is sent."""

    def __init__(self) -> None:
        self.envelopes: list[dict] = []

    async def _handle(self, reader, writer) -> None:
        env: dict = {"to": [], "from": ""}
        writer.write(b"220 sink ready\r\n")
        while line := await reader.readline():
            cmd = line.decode().strip()
            verb = cmd.upper()
            if verb.startswith(("EHLO", "HELO")):
                writer.write(b"250 sink\r\n")
            elif verb.startswith("MAIL FROM:"):
                env["from"] = cmd[10:].strip().strip("<>")
                writer.write(b"250 ok\r\n")
            elif verb.startswith("RCPT TO:"):
                env["to"].append(cmd[8:].strip().strip("<>"))
                writer.write(b"250 ok\r\n")
            elif verb == "DATA":
                writer.write(b"354 go\r\n")
                await writer.drain()
                data = b""
                while not data.endswith(b"\r\n.\r\n"):
                    data += await reader.readline()
                env["data"] = data[:-5]
                self.envelopes.append(env)
                writer.write(b"250 queued\r\n")
            elif verb == "QUIT":
                writer.write(b"221 bye\r\n")
                await writer.drain()
                break
            else:
                writer.write(b"250 ok\r\n")
            await writer.drain()
        writer.close()


@pytest.fixture
async def smtp_sink(monkeypatch):
    import asyncio

    sink = _SmtpSink()
    server = await asyncio.start_server(sink._handle, "127.0.0.1", 0)
    sink.port = server.sockets[0].getsockname()[1]
    # The test server is on loopback, which the outbound guard refuses.
    monkeypatch.setattr(nc, "check_smtp_host", AsyncMock(return_value=None))
    yield sink
    server.close()
    await server.wait_closed()


def _email_channel(port: int) -> nc.ChannelConfig:
    cfg = nc.sanitize_channel(
        {
            "id": "noc-mail",
            "name": "NOC mail",
            "type": "email",
            "smtp_host": "127.0.0.1",
            "smtp_port": port,
            "smtp_use_tls": False,
            "mail_from": "plexus@example.com",
            "mail_to": "noc@example.com, oncall@example.com",
        }
    )
    assert cfg is not None
    return cfg


async def test_email_delivery_attaches_the_files_to_the_right_recipients(monkeypatch, smtp_sink, channels):
    from email import message_from_bytes, policy

    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [_channel(), _email_channel(smtp_sink.port)])
    monkeypatch.setattr(
        reporting_module.db,
        "get_report_artifact",
        AsyncMock(
            side_effect=[
                {"file_name": "availability_x.csv", "media_type": "text/csv", "content_text": "host,up\nr1,99.9\n"},
                {"file_name": "availability_x.pdf", "media_type": "application/pdf", "content_blob": b"%PDF-1.4 test"},
            ]
        ),
    )
    outcome = {
        "run_id": 41,
        "row_count": 1,
        "artifacts": [
            {"id": 1, "file_name": "availability_x.csv"},
            {"id": 2, "file_name": "availability_x.pdf"},
        ],
    }

    assert await reporting_module._deliver_report_run(_DEF, "availability", {"channel_id": "noc-mail"}, outcome)

    channels.assert_awaited_once_with(41, "sent", "NOC mail")
    (env,) = smtp_sink.envelopes
    assert env["from"] == "plexus@example.com"
    assert env["to"] == ["noc@example.com", "oncall@example.com"]
    msg = message_from_bytes(env["data"], policy=policy.default)
    assert msg["Subject"] == "[Plexus] Report ready: Weekly availability"
    assert "Rows: 1" in msg.get_body(("plain",)).get_content()
    assert "The files are attached." in msg.get_body(("plain",)).get_content()
    files = {p.get_filename(): p.get_content() for p in msg.iter_attachments()}
    assert files["availability_x.csv"] == "host,up\nr1,99.9\n"
    assert files["availability_x.pdf"] == b"%PDF-1.4 test"


async def test_email_delivery_leaves_off_files_that_are_too_large(monkeypatch, smtp_sink, channels):
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [_email_channel(smtp_sink.port)])
    monkeypatch.setattr(reporting_module, "_REPORT_MAIL_MAX_BYTES", 10)
    monkeypatch.setattr(
        reporting_module.db,
        "get_report_artifact",
        AsyncMock(return_value={"file_name": "big.csv", "media_type": "text/csv", "content_text": "x" * 50}),
    )
    outcome = {"run_id": 5, "row_count": 3, "artifacts": [{"id": 9, "file_name": "big.csv"}]}

    assert await reporting_module._deliver_report_run(_DEF, "availability", {"channel_id": "noc-mail"}, outcome)

    from email import message_from_bytes, policy

    msg = message_from_bytes(smtp_sink.envelopes[0]["data"], policy=policy.default)
    assert list(msg.iter_attachments()) == []
    body = msg.get_body(("plain",)).get_content()
    assert "too large to attach" in body
    assert "Reports > History" in body


async def test_a_refused_mail_server_fails_the_delivery(monkeypatch, channels):
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", [_email_channel(1)])
    monkeypatch.setattr(nc, "check_smtp_host", AsyncMock(return_value=None))
    monkeypatch.setattr(reporting_module.db, "get_report_artifact", AsyncMock(return_value=None))

    assert not await reporting_module._deliver_report_run(
        _DEF, "availability", {"channel_id": "noc-mail"}, {"run_id": 6, "artifacts": []}
    )
    assert channels.await_args.args[1:3] == ("failed", "NOC mail")
