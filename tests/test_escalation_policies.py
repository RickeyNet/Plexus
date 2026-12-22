"""Escalation policies, repeats and on-call rotations
(``netcontrol.escalation_policies``, ``netcontrol/routes/escalation_policies.py``).

* timing   - ``next_step``: step waits from the raise, a repeat after the
             last step, the end after the last repeat
* on call  - ``oncall_member``: turns of ``shift_hours`` from ``starts_at``
* checks   - steps, repeats and members are refused with the field named
* pass     - an open, unacknowledged alert gets each due step once, on the
             step's channels plus the on-call member's, as a
             ``policy_step`` notice; acknowledged, it gets no more; the
             rule's policy wins over the default; an alert raised before
             the policy is left alone; a repeat goes round again
* timeline - each step is kept on the alert (``GET /api/monitoring/alerts/{id}``)
             and its notices as ``policy_step``
* api      - admins change policies and rotations; a monitoring user reads
             them; a rule names a policy (an unknown one is a 400)
* format   - the title, the webhook event and the email say which step

Every name and address below is invented test data.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import netcontrol.app as app_module
import netcontrol.escalation_policies as engine
import netcontrol.routes.notification_channels as nc
import netcontrol.routes.state as state
import pytest
import routes.database as db_module
import routes.db.monitoring as db_monitoring

import pg_raw
from mcp_helpers import admin_client, user_client

CHANNELS = [
    {"id": "noc-mail", "name": "NOC mail", "type": "webhook", "webhook_url": "https://hooks.example.com/noc"},
    {"id": "lead-page", "name": "Lead pager", "type": "webhook", "webhook_url": "https://hooks.example.com/lead"},
    {"id": "alex-phone", "name": "Alex", "type": "webhook", "webhook_url": "https://hooks.example.com/alex"},
    {"id": "sam-phone", "name": "Sam", "type": "webhook", "webhook_url": "https://hooks.example.com/sam"},
]
KNOWN = {c["id"] for c in CHANNELS}
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@pytest.fixture
def channels(monkeypatch):
    configs = [nc.sanitize_channel(c) for c in CHANNELS]
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", configs)
    return configs


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    """The events handed to the alert-created hook."""
    events: list[dict] = []

    async def _hook(alert: dict) -> None:
        events.append(alert)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _hook)
    return events


def _steps(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("event") == engine.POLICY_STEP_EVENT]


async def _host(name: str = "edge-pol-1", ip: str = "192.0.2.40") -> int:
    await db_module.init_db()
    group_id = await db_module.create_group(f"grp-{name}")
    return await db_module.add_host(group_id, name, ip)


async def _alert(host_id: int, **kw) -> int:
    return await db_module.create_monitoring_alert(
        host_id=host_id,
        poll_id=None,
        alert_type="threshold",
        metric=kw.pop("metric", "cpu"),
        message="CPU 95% on edge-pol-1",
        severity="critical",
        value=95.0,
        threshold=90.0,
        **kw,
    )


async def _raised_at(alert_id: int) -> datetime:
    row = await db_module.get_monitoring_alert(alert_id)
    return engine._parse_db_time(str(row["created_at"]))


async def _policy(name="Network", *, steps, repeat_count=0, repeat_after=0, default=True, created_by="admin") -> int:
    return await db_module.create_escalation_policy(
        name=name,
        description="",
        steps=steps,
        repeat_after_minutes=repeat_after,
        repeat_count=repeat_count,
        is_default=default,
        enabled=True,
        created_by=created_by,
    )


async def _backdate_policy(policy_id: int, minutes: int = 5) -> None:
    """The policy existed before the alerts of the test were raised."""
    await pg_raw.execute(
        "UPDATE escalation_policies SET created_at = to_char((NOW() AT TIME ZONE 'UTC')"
        " - make_interval(mins => $1), 'YYYY-MM-DD HH24:MI:SS') WHERE id = $2",
        minutes,
        policy_id,
    )


# ── timing ──────────────────────────────────────────────────────────────────

POLICY = {
    "steps": [
        {"after_minutes": 5, "channel_ids": ["noc-mail"]},
        {"after_minutes": 20, "channel_ids": ["lead-page"]},
    ],
    "repeat_count": 1,
    "repeat_after_minutes": 30,
}


def test_next_step_walks_the_steps_then_repeats_then_ends():
    first = engine.next_step(POLICY, T0, None)
    assert (first.cycle, first.step, first.due_at) == (0, 0, T0 + timedelta(minutes=5))

    last = {"cycle": 0, "step": 0, "cycle_started_at": "2026-12-01 08:05:00", "fired_at": "2026-12-01 08:06:00"}
    second = engine.next_step(POLICY, T0, last)
    assert (second.cycle, second.step, second.due_at) == (0, 1, T0 + timedelta(minutes=20))

    # The repeat goes round again 30 minutes after the last step was sent.
    last = {"cycle": 0, "step": 1, "cycle_started_at": "2026-12-01 08:05:00", "fired_at": "2026-12-01 08:21:00"}
    again = engine.next_step(POLICY, T0, last)
    assert (again.cycle, again.step, again.due_at) == (1, 0, datetime(2026, 12, 1, 8, 51, tzinfo=UTC))
    last = {"cycle": 1, "step": 0, "cycle_started_at": "2026-12-01 08:51:00", "fired_at": "2026-12-01 08:51:00"}
    assert engine.next_step(POLICY, T0, last).due_at == datetime(2026, 12, 1, 9, 6, tzinfo=UTC)

    last = {"cycle": 1, "step": 1, "cycle_started_at": "2026-12-01 08:51:00", "fired_at": "2026-12-01 09:06:00"}
    assert engine.next_step(POLICY, T0, last) is None  # one repeat only


def test_a_removed_step_ends_the_round():
    last = {"cycle": 0, "step": 4, "cycle_started_at": "2026-12-01 08:05:00", "fired_at": "2026-12-01 08:30:00"}
    assert engine.next_step({**POLICY, "repeat_count": 0}, T0, last) is None


# ── on call ─────────────────────────────────────────────────────────────────

ROTATION = {
    "members": [{"name": "Alex", "channel_id": "alex-phone"}, {"name": "Sam", "channel_id": "sam-phone"}],
    "shift_hours": 12,
    "starts_at": "2026-12-01 08:00:00",
}


def test_the_rotation_takes_turns():
    member, handover = engine.oncall_member(ROTATION, T0 + timedelta(hours=1))
    assert member["name"] == "Alex" and handover == T0 + timedelta(hours=12)
    member, handover = engine.oncall_member(ROTATION, T0 + timedelta(hours=13))
    assert member["name"] == "Sam" and handover == T0 + timedelta(hours=24)
    assert engine.oncall_member(ROTATION, T0 + timedelta(hours=25))[0]["name"] == "Alex"
    # Before it starts, the first member.
    assert engine.oncall_member(ROTATION, T0 - timedelta(hours=3)) == (ROTATION["members"][0], T0)
    assert engine.oncall_member({**ROTATION, "members": []}, T0) == (None, None)


# ── checks ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ([], "at least one step"),
        ([{"after_minutes": 0}], "name a channel or an on-call rotation"),
        ([{"after_minutes": 0, "channel_ids": ["nope"]}], "no notification channel nope"),
        ([{"after_minutes": 0, "rotation_id": 99}], "no on-call rotation 99"),
        (
            [{"after_minutes": 10, "channel_ids": ["noc-mail"]}, {"after_minutes": 10, "channel_ids": ["noc-mail"]}],
            "later than step 1",
        ),
        ([{"after_minutes": -1, "channel_ids": ["noc-mail"]}], "between 0 and"),
        ([{"after_minutes": "soon", "channel_ids": ["noc-mail"]}], "whole number"),
    ],
)
def test_bad_steps_are_refused(steps, message):
    with pytest.raises(ValueError, match=message):
        engine.check_steps(steps, KNOWN, {1})


def test_checks_accept_good_input():
    steps = engine.check_steps(
        [{"after_minutes": 0, "channel_ids": ["noc-mail", "noc-mail"]}, {"after_minutes": 15, "rotation_id": 1}],
        KNOWN,
        {1},
    )
    assert steps == [
        {"after_minutes": 0, "channel_ids": ["noc-mail"], "rotation_id": None},
        {"after_minutes": 15, "channel_ids": [], "rotation_id": 1},
    ]
    assert engine.check_repeat(0, 999999) == (0, 0)
    assert engine.check_repeat(3, 60) == (3, 60)
    with pytest.raises(ValueError, match="repeat_after_minutes"):
        engine.check_repeat(2, 0)
    with pytest.raises(ValueError, match="member 2"):
        engine.check_members([{"name": "Alex", "channel_id": "alex-phone"}, {"name": "", "channel_id": "x"}], KNOWN)
    assert engine.check_starts_at("2026-12-01T09:30:00Z") == "2026-12-01 09:30:00"
    with pytest.raises(ValueError, match="starts_at"):
        engine.check_starts_at("tomorrow")


# ── pass ────────────────────────────────────────────────────────────────────


async def test_each_due_step_is_sent_once_to_its_channels_and_the_oncall(channels, sent):
    host_id = await _host()
    rotation_id = await db_module.create_oncall_rotation(
        name="Network on call",
        description="",
        members=ROTATION["members"],
        shift_hours=24 * 7,
        starts_at="2026-01-01 00:00:00",
        created_by="admin",
    )
    policy_id = await _policy(
        steps=[
            {"after_minutes": 5, "channel_ids": ["noc-mail"], "rotation_id": None},
            {"after_minutes": 20, "channel_ids": ["lead-page"], "rotation_id": rotation_id},
        ]
    )
    await _backdate_policy(policy_id)
    alert_id = await _alert(host_id)
    raised = await _raised_at(alert_id)

    assert await engine.run_policy_pass(raised + timedelta(minutes=4)) == 0
    assert await engine.run_policy_pass(raised + timedelta(minutes=6)) == 1
    [first] = _steps(sent)
    assert first["alert_id"] == alert_id and first["hostname"] == "edge-pol-1"
    assert first["channel_ids"] == '["noc-mail"]'
    assert (first["step_number"], first["repeat"], first["policy_name"]) == (1, 0, "Network")

    # The same moment again: nothing more.
    assert await engine.run_policy_pass(raised + timedelta(minutes=6)) == 0

    assert await engine.run_policy_pass(raised + timedelta(minutes=21)) == 1
    second = _steps(sent)[1]
    on_call = engine.oncall_member(await db_module.get_oncall_rotation(rotation_id), raised + timedelta(minutes=21))
    assert second["oncall_name"] == on_call[0]["name"]
    assert set(nc.parse_channel_ids(second["channel_ids"])) == {"lead-page", on_call[0]["channel_id"]}

    timeline = await db_module.list_alert_escalation_steps(alert_id)
    assert [(s["cycle"], s["step"], s["policy_name"]) for s in timeline] == [(0, 0, "Network"), (0, 1, "Network")]
    assert timeline[1]["rotation_name"] == "Network on call"
    assert timeline[1]["oncall_name"] == on_call[0]["name"]

    # No repeat: done.
    assert await engine.run_policy_pass(raised + timedelta(hours=5)) == 0


async def test_an_acknowledged_alert_hears_no_more(channels, sent):
    host_id = await _host("edge-pol-2", "192.0.2.41")
    policy_id = await _policy(
        steps=[
            {"after_minutes": 0, "channel_ids": ["noc-mail"], "rotation_id": None},
            {"after_minutes": 10, "channel_ids": ["lead-page"], "rotation_id": None},
        ]
    )
    await _backdate_policy(policy_id)
    alert_id = await _alert(host_id)
    raised = await _raised_at(alert_id)
    assert await engine.run_policy_pass(raised + timedelta(minutes=1)) == 1
    await db_module.acknowledge_monitoring_alert(alert_id, "noc-operator")
    assert await engine.run_policy_pass(raised + timedelta(minutes=30)) == 0
    assert len(_steps(sent)) == 1


async def test_a_late_pass_sends_every_step_due_and_the_repeat(channels, sent):
    host_id = await _host("edge-pol-3", "192.0.2.42")
    policy_id = await _policy(
        steps=[{"after_minutes": 1, "channel_ids": ["noc-mail"], "rotation_id": None}],
        repeat_count=2,
        repeat_after=15,
    )
    await _backdate_policy(policy_id)
    alert_id = await _alert(host_id)
    raised = await _raised_at(alert_id)

    assert await engine.run_policy_pass(raised + timedelta(minutes=2)) == 1
    # The repeat is due 15 minutes after the step was sent.
    assert await engine.run_policy_pass(raised + timedelta(minutes=10)) == 0
    assert await engine.run_policy_pass(raised + timedelta(minutes=18)) == 1
    assert await engine.run_policy_pass(raised + timedelta(minutes=34)) == 1
    assert await engine.run_policy_pass(raised + timedelta(hours=3)) == 0  # two repeats only
    assert [e["repeat"] for e in _steps(sent)] == [0, 1, 2]


async def test_the_rule_policy_wins_and_old_alerts_are_left_alone(channels, sent):
    host_id = await _host("edge-pol-4", "192.0.2.43")
    default_id = await _policy(
        "Default", steps=[{"after_minutes": 0, "channel_ids": ["noc-mail"], "rotation_id": None}]
    )
    own_id = await _policy(
        "Core", steps=[{"after_minutes": 0, "channel_ids": ["lead-page"], "rotation_id": None}], default=False
    )
    rule_id = await db_module.create_alert_rule(name="CPU high", metric="cpu", escalation_policy_id=own_id)
    # Raised before either policy existed: no policy pages for it.
    old_id = await _alert(host_id, metric="memory")
    await _backdate_policy(default_id, minutes=-5)
    await _backdate_policy(own_id, minutes=5)

    alert_id = await _alert(host_id, rule_id=rule_id, dedup_key=f"rule:{rule_id}:{host_id}")
    raised = await _raised_at(alert_id)
    assert await engine.run_policy_pass(raised + timedelta(minutes=1)) == 1
    [notice] = _steps(sent)
    assert notice["alert_id"] == alert_id and notice["channel_ids"] == '["lead-page"]'
    assert await db_module.list_alert_escalation_steps(old_id) == []


async def test_only_one_policy_is_the_default():
    await db_module.init_db()
    first = await _policy("One", steps=[{"after_minutes": 0, "channel_ids": ["noc-mail"], "rotation_id": None}])
    second = await _policy("Two", steps=[{"after_minutes": 0, "channel_ids": ["noc-mail"], "rotation_id": None}])
    assert (await db_module.get_escalation_policy(first))["is_default"] is False
    assert (await db_module.get_escalation_policy(second))["is_default"] is True


# ── timeline of notices ─────────────────────────────────────────────────────


async def test_a_step_notice_is_kept_as_policy_step(channels):
    host_id = await _host("edge-pol-5", "192.0.2.44")
    alert_id = await _alert(host_id)
    await nc._record_delivery(
        ("noc-mail", "NOC mail", "webhook"), {"alert_id": alert_id, "event": "policy_step"}, ok=True, attempts=1
    )
    [row] = await db_module.list_alert_notifications(alert_id)
    assert row["event"] == "policy_step"


# ── format ──────────────────────────────────────────────────────────────────


def test_the_notice_says_which_step():
    alert = {
        "event": "policy_step",
        "severity": "critical",
        "hostname": "edge-pol-1",
        "metric": "cpu",
        "policy_name": "Network",
        "step_number": 2,
        "repeat": 1,
        "oncall_name": "Sam",
        "host_id": 1,
    }
    assert (
        nc.alert_summary(alert) == "[Plexus][CRITICAL, UNACKNOWLEDGED STEP 2, REPEAT 1, ON CALL: SAM] edge-pol-1: cpu"
    )
    body = nc.format_webhook(alert)
    assert body["event"] == "monitoring.alert.policy_step"
    assert (body["policy_name"], body["step_number"], body["repeat"], body["oncall_name"]) == ("Network", 2, 1, "Sam")
    cfg = nc.sanitize_channel(
        {
            "id": "m",
            "type": "email",
            "smtp_host": "mail.example.com",
            "mail_from": "a@example.com",
            "mail_to": "b@example.com",
        }
    )
    text = nc.build_email(alert, cfg).get_content()
    assert "unacknowledged: step 2, repeat 1, on call: Sam of Network" in text
    assert ("State", "Unacknowledged (Network, step 2, repeat 1, on call: Sam)") in nc.alert_facts(alert)


# ── api ─────────────────────────────────────────────────────────────────────


async def _never(_loop_fn) -> None:
    """Stands in for ``_start_jittered``: no background loop starts."""
    return None


@pytest.fixture
def admin(monkeypatch, request, channels):
    monkeypatch.setattr(state, "API_RATE_LIMIT_TRACKER", {})
    monkeypatch.setattr(app_module, "_start_jittered", _never)
    client = admin_client(monkeypatch, request)
    monkeypatch.setattr(state, "NOTIFICATION_CHANNELS", channels)
    return client


def test_admins_manage_policies_and_rotations_and_rules_name_them(admin):
    resp = admin.post(
        "/api/oncall-rotations",
        json={
            "name": "Network on call",
            "members": ROTATION["members"],
            "shift_hours": 12,
            "starts_at": "2026-01-01T00:00:00Z",
        },
    )
    assert resp.status_code == 201, resp.text
    rotation = resp.json()
    assert rotation["oncall"]["name"] in {"Alex", "Sam"} and rotation["next_handover_at"]

    bad = admin.post("/api/escalation-policies", json={"name": "Bad", "steps": [{"after_minutes": 0}]})
    assert bad.status_code == 400 and "step 1" in bad.text

    resp = admin.post(
        "/api/escalation-policies",
        json={
            "name": "Network",
            "steps": [
                {"after_minutes": 5, "channel_ids": ["noc-mail"]},
                {"after_minutes": 20, "rotation_id": rotation["id"]},
            ],
            "repeat_count": 2,
            "repeat_after_minutes": 30,
            "is_default": True,
        },
    )
    assert resp.status_code == 201, resp.text
    policy = resp.json()
    assert policy["is_default"] is True and len(policy["steps"]) == 2

    resp = admin.put(f"/api/escalation-policies/{policy['id']}", json={"repeat_count": 0})
    assert resp.status_code == 200 and resp.json()["repeat_count"] == 0

    # A rotation a step names is not removed.
    assert admin.delete(f"/api/oncall-rotations/{rotation['id']}").status_code == 409

    rule = admin.post(
        "/api/monitoring/rules",
        json={"name": "CPU high", "metric": "cpu", "value": 90, "escalation_policy_id": policy["id"]},
    )
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]
    assert admin.get(f"/api/monitoring/rules/{rule_id}").json()["escalation_policy_id"] == policy["id"]
    assert admin.put(f"/api/monitoring/rules/{rule_id}", json={"escalation_policy_id": 9999}).status_code == 400

    listed = admin.get("/api/escalation-policies").json()
    assert listed["policies"][0]["rule_count"] == 1 and listed["rotations"][0]["name"] == "Network on call"

    # Removing the policy sends its rules back to the default.
    resp = admin.delete(f"/api/escalation-policies/{policy['id']}")
    assert resp.status_code == 200 and resp.json()["rules_reset"] == 1
    assert admin.get(f"/api/monitoring/rules/{rule_id}").json()["escalation_policy_id"] is None
    assert admin.delete(f"/api/oncall-rotations/{rotation['id']}").status_code == 200


def test_a_monitoring_user_reads_but_does_not_change(admin):
    viewer = user_client(admin, "noc-viewer", features=["monitoring"])
    assert viewer.get("/api/escalation-policies").status_code == 200
    resp = viewer.post(
        "/api/escalation-policies", json={"name": "Mine", "steps": [{"after_minutes": 0, "channel_ids": ["noc-mail"]}]}
    )
    assert resp.status_code == 403
    outsider = user_client(admin, "no-monitoring", features=["inventory"])
    assert outsider.get("/api/escalation-policies").status_code == 403


def test_the_alert_page_lists_its_steps(admin):
    import asyncio  # noqa: PLC0415

    async def _setup() -> int:
        host_id = await db_module.add_host(await db_module.create_group("grp-pol-api"), "edge-pol-6", "192.0.2.45")
        policy_id = await _policy(steps=[{"after_minutes": 0, "channel_ids": ["noc-mail"], "rotation_id": None}])
        await _backdate_policy(policy_id)
        alert_id = await _alert(host_id)
        await engine.run_policy_pass(await _raised_at(alert_id) + timedelta(minutes=1))
        return alert_id

    alert_id = asyncio.run(_setup())
    detail = admin.get(f"/api/monitoring/alerts/{alert_id}").json()
    [step] = detail["escalation_steps"]
    assert (step["policy_name"], step["step"], step["channel_ids"]) == ("Network", 0, ["noc-mail"])
