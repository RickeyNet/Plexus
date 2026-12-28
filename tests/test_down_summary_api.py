"""The down summary limit saved through the admin API and read back after a
restart. In its own file: it runs the whole app, not the dispatcher fixture of
``tests/test_down_summary.py``."""

from __future__ import annotations

import netcontrol.app as app_module
from netcontrol.routes import notification_channels as nc, state

from mcp_helpers import admin_client

LIMIT_URL = "/api/admin/notification-down-summary"
CHANNELS_URL = "/api/admin/notification-channels"


def _listed_limit(admin) -> int:
    resp = admin.get(CHANNELS_URL)
    assert resp.status_code == 200, resp.text
    return resp.json()["down_summary_limit"]


def test_saved_limit_is_listed_and_survives_a_restart(monkeypatch, request):
    default = nc.DEFAULT_DOWN_SUMMARY_LIMIT
    limit = default + 15
    # Both copies of the limit live for the whole process: put them back after.
    monkeypatch.setattr(state, "NOTIFICATION_DOWN_SUMMARY_LIMIT", default)
    monkeypatch.setattr(nc, "_down_summary_limit", default)
    admin = admin_client(monkeypatch, request)

    resp = admin.put(LIMIT_URL, json={"limit": limit})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"down_summary_limit": limit}
    assert _listed_limit(admin) == limit
    assert nc.down_summary_limit() == limit

    assert admin.put(LIMIT_URL, json={"limit": -1}).status_code == 422
    assert _listed_limit(admin) == limit

    # As after a restart: memory holds the default until the stored settings load.
    state.NOTIFICATION_DOWN_SUMMARY_LIMIT = default
    admin.raw.portal.call(app_module._load_persisted_security_settings)
    assert state.NOTIFICATION_DOWN_SUMMARY_LIMIT == limit
    assert _listed_limit(admin) == limit
