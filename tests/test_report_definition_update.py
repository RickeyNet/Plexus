"""A saved report definition's name, parameters and schedule are changed (and
the schedule disabled) only by the user who saved it or by an admin.

Every name below is invented test data.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from netcontrol.routes.reporting import _is_report_definition_due

from mcp_helpers import admin_client, user_client


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def _save(client, name: str, schedule: str = "@daily") -> dict:
    resp = client.post(
        "/api/reports",
        json={"name": name, "report_type": "availability", "parameters_json": '{"days": 7}', "schedule": schedule},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _get(client, report_id: int) -> dict:
    return next(r for r in client.get("/api/reports").json()["reports"] if r["id"] == report_id)


def test_creator_edits_and_disables_a_schedule(admin):
    owner = user_client(admin, "report-editor", features=["reports"])
    saved = _save(owner, "weekly availability")

    resp = owner.put(
        f"/api/reports/{saved['id']}",
        json={"name": "monthly availability", "parameters_json": '{"days": 30}', "schedule": "@monthly"},
    )
    assert resp.status_code == 200, resp.text
    edited = _get(owner, saved["id"])
    assert edited["name"] == "monthly availability"
    assert edited["schedule"] == "@monthly"
    assert json.loads(edited["parameters_json"]) == {"days": 30}
    assert edited["report_type"] == "availability"

    resp = owner.put(
        f"/api/reports/{saved['id']}",
        json={"name": "monthly availability", "parameters_json": '{"days": 30}', "schedule": "off"},
    )
    assert resp.status_code == 200, resp.text
    assert not _is_report_definition_due(_get(owner, saved["id"]), datetime.now(UTC))


def test_other_user_cannot_edit_but_admin_can(admin):
    owner = user_client(admin, "report-owner-2", features=["reports"])
    other = user_client(admin, "report-reader-2", features=["reports", "reports.write"])
    saved = _save(owner, "daily availability")
    body = {"name": "renamed", "parameters_json": "{}", "schedule": "@weekly"}

    assert other.put(f"/api/reports/{saved['id']}", json=body).status_code == 403
    assert _get(owner, saved["id"])["name"] == "daily availability"
    assert admin.put(f"/api/reports/{saved['id']}", json=body).status_code == 200
    assert _get(owner, saved["id"])["name"] == "renamed"


def test_bad_edits_are_refused(admin):
    saved = _save(admin, "checked availability")
    url = f"/api/reports/{saved['id']}"
    assert admin.put(url, json={"name": "  ", "parameters_json": "{}"}).status_code == 422
    assert admin.put(url, json={"name": "x", "parameters_json": '{"days": 99999}'}).status_code == 422
    assert admin.put("/api/reports/999999", json={"name": "x"}).status_code == 404
    assert _get(admin, saved["id"])["name"] == "checked availability"
