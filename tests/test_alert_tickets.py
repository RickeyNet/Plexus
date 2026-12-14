"""Tickets and paging (``netcontrol.alert_tickets``), the inbound acknowledge /
resolve route (``netcontrol.routes.alert_inbound``) and alerts sent to SIEM
sinks (``siem_forwarder.enqueue_alert``).

* config    - ServiceNow, Jira and Opsgenie channels need their fields; the
              inbound secret is kept for PagerDuty, ServiceNow and Jira only,
              masked on read; a stored key is not moved to another type
* servicenow, jira - an alert opens a ticket, later notices update it, the
              recovery closes it, each request answered by a local sink
* opsgenie  - create, note and priority, close, by the dedup key alias
* inbound   - PagerDuty, ServiceNow and Jira messages signed with the
              channel's inbound secret acknowledge or resolve the alert;
              unsigned, unknown, repeated and guarded-source messages do not
* siem      - a sink takes audit events, alerts or both; an alert notice
              reaches an alerts sink as CEF and JSON

Every name, address and key below is invented test data.
"""

from __future__ import annotations

import asyncio
import json

import netcontrol.app as app_module
import pytest
from netcontrol import alert_tickets
from netcontrol.routes import alert_inbound, notification_channels as nc, siem_forwarder
from starlette.testclient import TestClient

from mcp_helpers import admin_client


@pytest.fixture(autouse=True)
async def _clean():
    await nc.stop_dispatcher()
    await siem_forwarder.stop_dispatcher()
    alert_inbound.reset_replay_guard()
    yield
    await nc.stop_dispatcher()
    await siem_forwarder.stop_dispatcher()


# ── A local ticketing / paging sink ──────────────────────────────────────────


class _Sink:
    """A minimal HTTP/1.1 server: records each request (method, path,
    headers, JSON body) and answers with ``answer(method, path)``:
    ``(status, json)``."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda method, path: (200, {}))
        self.requests: list[dict] = []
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
        return f"http://127.0.0.1:{self.port}"

    def calls(self) -> list[tuple[str, str]]:
        return [(r["method"], r["path"]) for r in self.requests]

    async def _handle(self, reader, writer):
        status, answer = 500, {}
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5)
            lines = head.decode().split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    name, value = line.split(":", 1)
                    headers[name.strip().lower()] = value.strip()
            size = int(headers.get("content-length") or 0)
            body = await reader.readexactly(size) if size else b""
            self.requests.append(
                {"method": method, "path": path, "headers": headers, "body": json.loads(body) if body else None}
            )
            status, answer = self.answer(method, path)
        finally:
            data = json.dumps(answer).encode()
            writer.write(
                f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n"
                f"Connection: close\r\n\r\n".encode()
                + data
            )
            try:
                await writer.drain()
            except Exception:
                pass
            writer.close()


async def _stored_alert(metric: str = "cpu", severity: str = "warning", dedup_key: str = "") -> int:
    from routes import database as db

    await db.init_db()
    hosts = await db.get_all_hosts()
    if hosts:
        host_id = int(hosts[0]["id"])
    else:
        host_id = await db.add_host(await db.create_group("ticket-grp"), "ticket-sw1", "192.0.2.40")
    return await db.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric=metric,
        message=f"{metric} high on ticket-sw1",
        severity=severity,
        value=95.0,
        threshold=90.0,
        dedup_key=dedup_key,
    )


def _notice(alert_id: int, event: str = "", severity: str = "warning", **extra) -> dict:
    notice = {
        "alert_id": alert_id,
        "host_id": 1,
        "hostname": "ticket-sw1",
        "severity": severity,
        "metric": "cpu",
        "alert_type": "threshold",
        "message": "CPU at 95% (threshold: 90%)",
        "value": 95.0,
        "threshold": 90.0,
        "dedup_key": f"1:cpu:{alert_id}",
        "timestamp": "2026-12-01T00:00:00Z",
        **extra,
    }
    if event:
        notice["event"] = event
    return notice


def _servicenow(url: str, **kw):
    return nc.sanitize_channel(
        {
            "id": "sn",
            "name": "Service desk",
            "type": "servicenow",
            "ticket_url": url,
            "ticket_username": "plexus-svc",
            "ticket_token": "sn-pass-1",
            "ticket_project": "Network Operations",
            **kw,
        }
    )


def _jira(url: str, **kw):
    return nc.sanitize_channel(
        {
            "id": "jr",
            "name": "Network board",
            "type": "jira",
            "ticket_url": url,
            "ticket_username": "noc@example.com",
            "ticket_token": "jira-token-1",
            "ticket_project": "NET",
            **kw,
        }
    )


# ── Config ───────────────────────────────────────────────────────────────────


def test_ticket_and_paging_channels_need_their_fields():
    assert nc.sanitize_channel({"id": "a", "type": "servicenow", "ticket_url": "https://sn.example.com"}) is None
    assert _servicenow("ftp://sn.example.com") is None
    assert _servicenow("https://sn.example.com") is not None
    assert _jira("https://jira.example.com", ticket_project="") is None
    assert _jira("https://jira.example.com") is not None
    assert nc.sanitize_channel({"id": "o", "type": "opsgenie"}) is None
    assert nc.sanitize_channel({"id": "o", "type": "opsgenie", "routing_key": "k", "opsgenie_region": "mars"}) is None
    genie = nc.sanitize_channel({"id": "o", "type": "opsgenie", "routing_key": "k", "opsgenie_region": "EU"})
    assert genie is not None and genie.opsgenie_region == "eu"


def test_the_inbound_secret_is_kept_for_inbound_types_only_and_masked():
    hook = nc.sanitize_channel(
        {"id": "w", "type": "webhook", "webhook_url": "https://example.com/h", "inbound_secret": "s3cret-in"}
    )
    assert hook is not None and hook.inbound_secret == ""
    pd = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "rk", "inbound_secret": "s3cret-in"})
    assert pd is not None and pd.inbound_secret == "s3cret-in"
    shown = nc.channel_config_to_dict(_servicenow("https://sn.example.com", inbound_secret="s3cret-in"))
    assert shown["ticket_token"] == nc.REDACTION_MASK and shown["inbound_secret"] == nc.REDACTION_MASK


def test_a_stored_key_is_not_moved_to_another_type_or_address():
    pd = nc.sanitize_channel({"id": "p", "type": "pagerduty", "routing_key": "rk-1", "inbound_secret": "in-1"})
    edit = {"id": "p", "type": "opsgenie", "routing_key": nc.REDACTION_MASK}
    reused = nc.reused_secrets(edit, pd)
    moved = nc.sanitize_channel(nc.merge_secrets(edit, pd))
    with pytest.raises(ValueError, match="routing_key"):
        nc.refuse_moved_secrets(pd, moved, reused)
    sn = _servicenow("https://sn.example.com", inbound_secret="in-1")
    edit = {**nc.channel_config_to_dict(sn), "ticket_url": "https://other.example.com"}
    with pytest.raises(ValueError, match="ticket_token"):
        nc.refuse_moved_secrets(sn, nc.sanitize_channel(nc.merge_secrets(dict(edit), sn)), nc.reused_secrets(edit, sn))
    # The inbound secret is never sent anywhere: it may stay.
    edit = {**nc.channel_config_to_dict(sn), "ticket_token": "new-pass", "ticket_url": "https://other.example.com"}
    nc.refuse_moved_secrets(sn, nc.sanitize_channel(nc.merge_secrets(dict(edit), sn)), nc.reused_secrets(edit, sn))


# ── ServiceNow and Jira ──────────────────────────────────────────────────────


async def test_a_servicenow_incident_opens_updates_and_closes_with_the_alert():
    from routes import database as db

    def answer(method, path):
        if method == "POST":
            return 201, {"result": {"sys_id": "a1b2c3", "number": "INC0010001"}}
        return 200, {"result": {}}

    alert_id = await _stored_alert("cpu")
    async with _Sink(answer) as sink:
        cfg = _servicenow(sink.url)
        await nc.deliver(cfg, _notice(alert_id))
        await nc.deliver(cfg, _notice(alert_id, "escalated", "critical", previous_severity="warning"))
        await nc.deliver(cfg, _notice(alert_id, "resolved"))
        await nc.deliver(cfg, _notice(alert_id, "resolved"))  # already closed: nothing sent
    assert sink.calls() == [
        ("POST", "/api/now/table/incident"),
        ("PATCH", "/api/now/table/incident/a1b2c3"),
        ("PATCH", "/api/now/table/incident/a1b2c3"),
    ]
    opened, escalated, closed = (r["body"] for r in sink.requests)
    assert opened["short_description"].startswith("[Plexus][WARNING] ticket-sw1")
    assert opened["assignment_group"] == "Network Operations" and opened["urgency"] == "2"
    assert "Plexus alert id" in opened["description"]
    assert sink.requests[0]["headers"]["authorization"].startswith("Basic ")
    assert escalated["urgency"] == "1" and "escalated from warning" in escalated["work_notes"]
    assert closed["state"] == "6" and closed["close_code"] == "Solved (Permanently)"
    ticket = await db.get_alert_ticket(alert_id, "sn")
    assert ticket["external_key"] == "INC0010001" and ticket["status"] == "closed"


async def test_a_jira_issue_opens_takes_comments_and_moves_to_done():
    from routes import database as db

    def answer(method, path):
        if path == "/rest/api/2/issue":
            return 201, {"id": "10042", "key": "NET-42"}
        if path.endswith("/transitions") and method == "GET":
            return 200, {"transitions": [{"id": "11", "name": "Start"}, {"id": "31", "name": "Done"}]}
        return 204, {}

    alert_id = await _stored_alert("memory")
    async with _Sink(answer) as sink:
        cfg = _jira(sink.url)
        await nc.deliver(cfg, _notice(alert_id))
        await nc.deliver(cfg, _notice(alert_id, "policy_step", policy_name="NOC", step_number=2))
        await nc.deliver(cfg, _notice(alert_id, "resolved"))
    assert sink.calls() == [
        ("POST", "/rest/api/2/issue"),
        ("POST", "/rest/api/2/issue/NET-42/comment"),
        ("POST", "/rest/api/2/issue/NET-42/comment"),
        ("GET", "/rest/api/2/issue/NET-42/transitions"),
        ("POST", "/rest/api/2/issue/NET-42/transitions"),
    ]
    fields = sink.requests[0]["body"]["fields"]
    assert fields["project"] == {"key": "NET"} and fields["issuetype"] == {"name": "Task"}
    assert "plexus" in fields["labels"]
    assert "UNACKNOWLEDGED" in sink.requests[1]["body"]["body"]
    assert sink.requests[4]["body"] == {"transition": {"id": "31"}}
    assert (await db.get_alert_ticket(alert_id, "jr"))["status"] == "closed"


async def test_a_jira_issue_with_no_such_transition_fails_and_stays_open():
    from routes import database as db

    def answer(method, path):
        if path == "/rest/api/2/issue":
            return 201, {"id": "10043", "key": "NET-43"}
        if path.endswith("/transitions"):
            return 200, {"transitions": [{"id": "11", "name": "Start"}]}
        return 204, {}

    alert_id = await _stored_alert("temperature")
    async with _Sink(answer) as sink:
        cfg = _jira(sink.url, ticket_resolve_as="Closed")
        await nc.deliver(cfg, _notice(alert_id))
        with pytest.raises(RuntimeError, match="no transition named Closed"):
            await nc.deliver(cfg, _notice(alert_id, "resolved"))
    assert (await db.get_alert_ticket(alert_id, "jr"))["status"] == "open"


async def test_a_ticket_channel_through_the_dispatcher_and_its_errors():
    async with _Sink(lambda m, p: (201, {"result": {"sys_id": "d4", "number": "INC0010002"}})) as sink:
        cfg = _servicenow(sink.url)
        await nc.start_dispatcher([cfg], default_channel_ids=["sn"])
        alert_id = await _stored_alert("disk")
        await nc.on_alert_created(_notice(alert_id))
        for _ in range(150):
            if sink.requests:
                break
            await asyncio.sleep(0.02)
        assert sink.calls() == [("POST", "/api/now/table/incident")]
    async with _Sink(lambda m, p: (401, {"error": "sn-pass-1 refused"})) as sink:
        with pytest.raises(RuntimeError, match="servicenow HTTP 401"):
            await nc.deliver(_servicenow(sink.url), _notice(0))
    # A guarded address is refused before any request.
    with pytest.raises(RuntimeError, match="target rejected"):
        await nc.deliver(_servicenow("http://169.254.169.254"), _notice(0))


# ── Opsgenie ─────────────────────────────────────────────────────────────────


async def test_an_opsgenie_alert_opens_takes_notes_and_closes_by_alias(monkeypatch):
    async with _Sink(lambda m, p: (202, {"result": "Request will be processed"})) as sink:
        monkeypatch.setitem(alert_tickets.OPSGENIE_API, "eu", sink.url)
        cfg = nc.sanitize_channel({"id": "o", "type": "opsgenie", "routing_key": "genie-1", "opsgenie_region": "eu"})
        notice = _notice(9, severity="critical", dedup_key="3:cpu:threshold")
        await nc.deliver(cfg, notice)
        await nc.deliver(cfg, {**notice, "event": "escalated", "previous_severity": "warning"})
        await nc.deliver(cfg, {**notice, "event": "resolved"})
    alias = "3%3Acpu%3Athreshold"
    assert sink.calls() == [
        ("POST", "/v2/alerts"),
        ("POST", f"/v2/alerts/{alias}/notes?identifierType=alias"),
        ("PUT", f"/v2/alerts/{alias}/priority?identifierType=alias"),
        ("POST", f"/v2/alerts/{alias}/close?identifierType=alias"),
    ]
    created = sink.requests[0]["body"]
    assert created["alias"] == "3:cpu:threshold" and created["priority"] == "P1" and created["source"] == "Plexus"
    assert sink.requests[0]["headers"]["authorization"] == "GenieKey genie-1"
    assert sink.requests[2]["body"] == {"priority": "P1"}


# ── Inbound acknowledge / resolve ────────────────────────────────────────────

_PD = "/api/notifications/inbound/pagerduty"
_SN = "/api/notifications/inbound/servicenow"
_JIRA = "/api/notifications/inbound/jira"
_CHANNELS = "/api/admin/notification-channels"


def _signed(secret: str, payload: dict, header: str = "X-Plexus-Signature") -> tuple[bytes, dict]:
    body = json.dumps(payload).encode()
    signature = alert_tickets.sign_body(secret, body)
    if header == "X-PagerDuty-Signature":
        signature = "v1=0000," + signature.replace("sha256=", "v1=")
    return body, {header: signature, "Content-Type": "application/json"}


def _pd_event(kind: str, key: str) -> dict:
    return {
        "event": {
            "id": f"ev-{kind}",
            "event_type": kind,
            "agent": {"summary": "Alex Doe"},
            "data": {"incident_key": key},
        }
    }


def test_inbound_messages_acknowledge_and_resolve_alerts(monkeypatch, request):
    from routes import database as db

    admin = admin_client(monkeypatch, request)
    sender = TestClient(app_module.app, raise_server_exceptions=False, client=("198.51.100.7", 50000))
    request.addfinalizer(sender.close)

    # No channel keeps an inbound secret yet: nothing is listening.
    assert sender.post(_PD, content=b"{}").status_code == 404
    made = admin.post(
        _CHANNELS, json={"id": "pd", "type": "pagerduty", "routing_key": "rk-1", "inbound_secret": "pd-in-1"}
    )
    assert made.status_code == 200 and made.json()["inbound_secret"] == nc.REDACTION_MASK
    for cid, ctype, extra in (
        ("sn", "servicenow", {"ticket_url": "https://sn.example.com", "ticket_token": "t"}),
        ("jr", "jira", {"ticket_url": "https://jira.example.com", "ticket_token": "t", "ticket_project": "NET"}),
    ):
        body = {"id": cid, "type": ctype, "inbound_secret": f"{cid}-in-1", "enabled": False, **extra}
        assert admin.post(_CHANNELS, json=body).status_code == 200

    async def _setup() -> tuple[int, int, int]:
        pd_alert = await _stored_alert("cpu", dedup_key="9:cpu:threshold")
        sn_alert = await _stored_alert("memory", dedup_key="9:memory:threshold")
        jira_alert = await _stored_alert("temperature", dedup_key="9:temperature:threshold")
        await db.save_alert_ticket(sn_alert, "sn", "servicenow", "a1b2c3", "INC0010001")
        await db.save_alert_ticket(jira_alert, "jr", "jira", "10042", "NET-42")
        return pd_alert, sn_alert, jira_alert

    pd_alert, sn_alert, jira_alert = asyncio.run(_setup())

    # PagerDuty: a bad signature, then an acknowledgement, a repeat, a resolve.
    body, headers = _signed(
        "wrong-secret", _pd_event("incident.acknowledged", "9:cpu:threshold"), "X-PagerDuty-Signature"
    )
    assert sender.post(_PD, content=body, headers=headers).status_code == 401
    body, headers = _signed("pd-in-1", _pd_event("incident.acknowledged", "9:cpu:threshold"), "X-PagerDuty-Signature")
    ack = sender.post(_PD, content=body, headers=headers)
    assert ack.status_code == 200 and ack.json() == {"ok": True, "action": "acknowledge", "alert_id": pd_alert}
    assert sender.post(_PD, content=body, headers=headers).json()["action"] == "duplicate"
    row = asyncio.run(db.get_monitoring_alert(pd_alert))
    assert row["state"] == "acknowledged" and row["acknowledged_by"] == "PagerDuty (Alex Doe)"
    body, headers = _signed("pd-in-1", _pd_event("incident.resolved", "9:cpu:threshold"), "X-PagerDuty-Signature")
    assert sender.post(_PD, content=body, headers=headers).json()["action"] == "resolve"
    assert asyncio.run(db.get_monitoring_alert(pd_alert))["state"] == "resolved"
    # An event Plexus does not act on, and an unknown alert, are answered and ignored.
    body, headers = _signed("pd-in-1", _pd_event("incident.priority_updated", "9:cpu:threshold"))
    assert sender.post(_PD, content=body, headers=headers).json() == {"ok": True, "action": "ignored"}
    body, headers = _signed("pd-in-1", _pd_event("incident.acknowledged", "9:nope"))
    assert sender.post(_PD, content=body, headers=headers).json() == {"ok": True, "action": "ignored"}
    body, headers = _signed("pd-in-1", {"x": 1})
    assert sender.post(_PD, content=body + b"{", headers=headers).status_code == 401
    bad = b"not json"
    assert (
        sender.post(
            _PD, content=bad, headers={"X-Plexus-Signature": alert_tickets.sign_body("pd-in-1", bad)}
        ).status_code
        == 400
    )

    # ServiceNow: In Progress acknowledges; signed with another channel's secret is refused.
    message = {"sys_id": "a1b2c3", "number": "INC0010001", "state": "2", "user": "Sam Roe"}
    body, headers = _signed("jr-in-1", message)
    assert sender.post(_SN, content=body, headers=headers).status_code == 401
    body, headers = _signed("sn-in-1", message)
    assert sender.post(_SN, content=body, headers=headers).json()["action"] == "acknowledge"
    row = asyncio.run(db.get_monitoring_alert(sn_alert))
    assert row["state"] == "acknowledged" and row["acknowledged_by"] == "ServiceNow (Sam Roe)"
    notes = asyncio.run(db.list_alert_notes(sn_alert))
    assert notes[-1]["body"] == "Acknowledged in ServiceNow INC0010001 by Sam Roe"

    # Jira: a Done status resolves the issue's alert and closes the kept ticket.
    message = {
        "webhookEvent": "jira:issue_updated",
        "user": {"displayName": "Kim Poe"},
        "issue": {
            "id": "10042",
            "key": "NET-42",
            "fields": {"status": {"name": "Done", "statusCategory": {"key": "done"}}},
        },
    }
    body, headers = _signed("jr-in-1", message, "X-Hub-Signature")
    assert sender.post(_JIRA, content=body, headers=headers).json()["action"] == "resolve"
    assert asyncio.run(db.get_monitoring_alert(jira_alert))["resolved_by"] == "Jira (Kim Poe)"
    assert asyncio.run(db.get_alert_ticket(jira_alert, "jr"))["status"] == "closed"

    # A source the outbound address guard refuses is refused before anything else.
    metadata = TestClient(app_module.app, raise_server_exceptions=False, client=("169.254.169.254", 50000))
    request.addfinalizer(metadata.close)
    body, headers = _signed("pd-in-1", _pd_event("incident.acknowledged", "9:memory:threshold"))
    assert metadata.post(_PD, content=body, headers=headers).status_code == 403


def test_inbound_parsers_read_each_provider():
    assert alert_tickets.parse_inbound("pagerduty", _pd_event("incident.resolved", "k")) == ("resolve", "k", "Alex Doe")
    assert alert_tickets.parse_inbound("servicenow", {"number": "INC1", "state": "Closed"}) == ("resolve", "INC1", "")
    assert alert_tickets.parse_inbound("servicenow", {"sys_id": "x", "state": "1"})[0] == ""
    jira = {"issue": {"key": "NET-1", "fields": {"status": {"statusCategory": {"key": "indeterminate"}}}}}
    assert alert_tickets.parse_inbound("jira", jira) == ("acknowledge", "NET-1", "")
    assert alert_tickets.parse_inbound("jira", []) == ("", "", "")


# ── SIEM ─────────────────────────────────────────────────────────────────────


def test_siem_sink_sources_default_to_audit():
    base = {"id": "s", "protocol": "udp", "host": "siem.example.com"}
    assert siem_forwarder.sanitize_sink(base).sources == ("audit",)
    assert siem_forwarder.sanitize_sink({**base, "sources": ["alerts", "bogus"]}).sources == ("alerts",)
    both = siem_forwarder.sanitize_sink({**base, "sources": ["alerts", "audit"]})
    assert both.sources == ("audit", "alerts")
    assert siem_forwarder.sink_config_to_dict(both)["sources"] == ["audit", "alerts"]


def test_an_alert_event_formats_as_cef_and_json():
    event = siem_forwarder.alert_event(_notice(5, "escalated", "critical", previous_severity="warning"))
    assert event["severity"] == "critical" and event["action"] == "escalated"
    cef = siem_forwarder.format_cef(event)
    assert cef.startswith("CEF:0|Plexus|NMS|1.0|alert.escalated|cpu|10|")
    assert "dhost=ticket-sw1" in cef and "cs1=1:cpu:5" in cef
    doc = json.loads(siem_forwarder.format_json(event))
    assert doc["event"]["kind"] == "alert" and doc["event"]["dataset"] == "plexus.alert"
    assert doc["plexus"]["alert"]["previous_severity"] == "warning"
    assert siem_forwarder.wrap_syslog(event, cef).split(" ")[5] == "alert"
    resolved = siem_forwarder.alert_event(_notice(5, "resolved"))
    assert resolved["severity"] == "notice" and resolved["action"] == "resolved"


async def test_alert_notices_reach_the_sinks_that_take_alerts():
    async with _Sink() as alerts_sink, _Sink() as audit_sink:
        sinks = [
            siem_forwarder.sanitize_sink(
                {"id": "a", "protocol": "https", "url": f"{alerts_sink.url}/in", "sources": ["alerts"]}
            ),
            siem_forwarder.sanitize_sink({"id": "b", "protocol": "https", "url": f"{audit_sink.url}/in"}),
        ]
        await siem_forwarder.start_dispatcher(sinks)
        await nc.on_alert_created(_notice(5))
        await siem_forwarder.enqueue_event({"id": 1, "category": "auth", "action": "login", "timestamp": "t"})
        for _ in range(150):
            if alerts_sink.requests and audit_sink.requests:
                break
            await asyncio.sleep(0.02)
    assert [r["body"]["event"]["dataset"] for r in alerts_sink.requests] == ["plexus.alert"]
    assert [r["body"]["event"]["dataset"] for r in audit_sink.requests] == ["plexus.audit"]


async def test_migration_0208_makes_the_ticket_table_once():
    import importlib

    from routes import database as db

    await db.init_db()
    conn = await db.get_db()
    try:
        await conn.execute("DROP TABLE IF EXISTS alert_external_tickets")
        await conn.commit()
        migration = importlib.import_module("routes.migrations.0208_alert_external_tickets")
        await migration.up(conn)
        await migration.up(conn)
        cursor = await conn.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'alert_external_tickets' ORDER BY indexname"
        )
        names = [r[0] for r in await cursor.fetchall()]
    finally:
        await conn.close()
    assert {"idx_alert_external_tickets_alert_channel", "idx_alert_external_tickets_external"} <= set(names)
