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
