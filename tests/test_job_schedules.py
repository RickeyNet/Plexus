"""Job schedules API (``/api/job-schedules``): preview, create, read, edit,
pause, resume, delete.

A schedule belongs to the person who made it. Covered with second users: one
who only reads jobs, one without the jobs feature, one who may launch the
same shared saved job but did not make the schedule, and an admin. The
calendar itself (every repeat kind, the end of a month, refused
expressions) is covered without a database in
``test_job_schedule_calendar.py``; here both clock changes are checked
through the API with the database clock set to a fixed instant.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
import routes.database as db
from routes.crypto import encrypt
from routes.runner import BasePlaybook, LogEvent, register_playbook

from mcp_helpers import admin_client, user_client

API = "/api/job-schedules"
SAVED = "/api/saved-jobs"
WRITE = ["jobs", "jobs.write"]
NEW_YORK = "America/New_York"
DAILY = {"kind": "daily", "time": "09:15"}


@register_playbook
class _ScheduleEcho(BasePlaybook):
    filename = "job_schedules_echo_test.py"
    display_name = "Job schedules echo (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env(monkeypatch, request):
    import netcontrol.app as app_module
    import netcontrol.routes.state as state

    async def _idle_loop():
        await asyncio.Event().wait()

    # These tests move the clock: no pass may start a job behind their back
    # (``test_job_schedule_dispatch.py`` covers the pass).
    monkeypatch.setattr(app_module, "job_schedule_loop", _idle_loop)
    admin = admin_client(monkeypatch, request)
    monkeypatch.setitem(state.AUTH_CONFIG, "default_credential_id", None)
    ctx: dict = {"admin": admin}
    ctx["owner"] = user_client(admin, "js-owner", features=WRITE)
    ctx["mate"] = user_client(admin, "js-mate", features=WRITE)
    ctx["viewer"] = user_client(admin, "js-viewer", features=["jobs"])
    ctx["outsider"] = user_client(admin, "js-outsider", features=["inventory"])

    async def _seed():
        out = {}
        group = await db.create_group("js-core")
        await db.add_host(group, "js-sw1", "192.0.2.41", address_confirmed=True)
        out["group"] = group
        for name in ("owner", "mate"):
            user = await db.get_user_by_username(f"js-{name}")
            out[f"{name}_id"] = int(user["id"])
            out[f"{name}_cred"] = await db.create_credential(
                f"js-{name}-cred", "dev", encrypt("pw"), owner_id=int(user["id"])
            )
        out["echo"] = await db.create_playbook("js-echo", _ScheduleEcho.filename)
        return out

    ctx.update(_run(_seed()))
    return ctx


def _saved_job(client, env, **over) -> int:
    body = {"name": "Nightly check", "playbook_id": env["echo"], "inventory_group_id": env["group"]}
    body.update(over)
    r = client.post(SAVED, json=body)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _body(env, saved_job_id: int, **over) -> dict:
    body = {
        "name": "Every morning",
        "saved_job_id": saved_job_id,
        "saved_job_version": 1,
        "credential_id": env["owner_cred"],
        "time_zone": NEW_YORK,
        "rule": DAILY,
    }
    body.update(over)
    return body


def _new(client, env, saved_job_id: int, **over) -> dict:
    r = client.post(API, json=_body(env, saved_job_id, **over))
    assert r.status_code == 201, r.text
    return r.json()


def _edit(env, revision: int, **over) -> dict:
    body = _body(env, 0, revision=revision, **over)
    del body["saved_job_id"]
    return body


def _fields(r) -> dict:
    return r.json()["detail"]["fields"]


def _stored(schedule_id: int) -> dict:
    return _run(db.get_job_schedule(schedule_id))


def _count() -> int:
    return len(_run(db.list_job_schedules()))


def _clock(monkeypatch, text: str) -> None:
    """Set the database clock the schedules count from."""
    instant = datetime.fromisoformat(text).replace(tzinfo=UTC)

    async def _fixed():
        return instant

    monkeypatch.setattr(db, "database_utc_now", _fixed)


# ── Create and read ──────────────────────────────────────────────────────────


def test_create_shows_the_next_runs_in_the_schedule_zone(env, monkeypatch):
    _clock(monkeypatch, "2027-01-01T00:00:00")
    sid = _saved_job(env["owner"], env)
    made = _new(env["owner"], env, sid)

    assert made["state"] == "enabled" and made["revision"] == 1
    assert made["creator_name"] == "js-owner"
    assert made["saved_job_id"] == sid and made["saved_job_version"] == 1
    assert made["time_zone"] == NEW_YORK and made["rule"] == DAILY
    assert made["credential"] == {"id": env["owner_cred"], "name": "js-owner-cred"}
    assert made["can_edit"] is True and made["problems"] == [] and made["needs_review"] is False
    assert [run["utc"] for run in made["next_runs"]] == [f"2027-01-0{day}T14:15:00Z" for day in range(1, 6)]
    assert {run["local"][-5:] for run in made["next_runs"]} == {"09:15"}
    assert {run["offset"] for run in made["next_runs"]} == {"-05:00"}
    assert datetime.fromisoformat(made["next_due_utc"]) == datetime(2027, 1, 1, 14, 15, tzinfo=UTC)

    read = env["owner"].get(f"{API}/{made['id']}")
    assert read.status_code == 200 and read.json()["next_runs"] == made["next_runs"]
    assert [row["id"] for row in env["owner"].get(API).json()] == [made["id"]]


def test_a_one_time_schedule_has_one_run(env, monkeypatch):
    _clock(monkeypatch, "2027-01-01T00:00:00")
    sid = _saved_job(env["owner"], env)
    rule = {"kind": "once", "date": "2027-04-05", "time": "09:15"}
    made = _new(env["owner"], env, sid, rule=rule)
    assert made["next_runs"] == [{"local": "2027-04-05T09:15", "offset": "-04:00", "utc": "2027-04-05T13:15:00Z"}]


def test_preview_across_both_clock_changes_and_stores_nothing(env, monkeypatch):
    owner = env["owner"]
    # 14 March 2027, New York: 02:30 does not exist.
    _clock(monkeypatch, "2027-03-12T12:00:00")
    body = {"time_zone": NEW_YORK, "rule": {"kind": "daily", "time": "02:30"}}
    spring = owner.post(f"{API}/preview", json=body)
    assert spring.status_code == 200, spring.text
    assert [run["utc"] for run in spring.json()["next_runs"]][:2] == ["2027-03-13T07:30:00Z", "2027-03-15T06:30:00Z"]
    assert [skip["local"] for skip in spring.json()["skipped"]] == ["2027-03-14T02:30"]

    # 7 November 2027, New York: 01:30 comes twice and runs the first time only.
    _clock(monkeypatch, "2027-11-06T12:00:00")
    body = {"time_zone": NEW_YORK, "rule": {"kind": "daily", "time": "01:30"}}
    autumn = owner.post(f"{API}/preview", json=body).json()
    assert [run["utc"] for run in autumn["next_runs"]][:2] == ["2027-11-07T05:30:00Z", "2027-11-08T06:30:00Z"]
    assert "twice" in autumn["next_runs"][0]["note"]
    assert len(autumn["next_runs"]) == 5 and autumn["skipped"] == []

    # The end of a month: the 31st skips the months without one.
    _clock(monkeypatch, "2027-02-01T00:00:00")
    body = {"time_zone": "UTC", "rule": {"kind": "monthly", "day": 31, "time": "09:15"}}
    monthly = owner.post(f"{API}/preview", json=body).json()
    assert [run["local"][:10] for run in monthly["next_runs"]][:3] == ["2027-03-31", "2027-05-31", "2027-07-31"]
    assert _count() == 0


# ── Refused ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("change", "field", "words"),
    [
        ({"rule": {"kind": "cron", "expression": "0 9 31 2 *"}}, "expression", "never run"),
        ({"rule": {"kind": "cron", "expression": "0 9 * * MON"}}, "expression", "weekday"),
        ({"rule": {"kind": "cron", "expression": "0 0 9 * * *"}}, "expression", "Seconds"),
        ({"rule": {"kind": "once", "date": "2026-12-31", "time": "09:15"}}, "date", "future"),
        ({"rule": {"kind": "once", "date": "2027-03-14", "time": "02:30"}}, "time", "does not exist"),
        ({"rule": {"kind": "monthly", "day": 32, "time": "09:15"}}, "day", "1 to 31"),
        ({"time_zone": "Mars/Olympus"}, "time_zone", "time zone"),
        ({"time_zone": " "}, "time_zone", "time zone"),
        ({"name": ""}, "name", "letters"),
    ],
)
def test_a_schedule_that_could_never_run_is_refused_with_the_reason(env, monkeypatch, change, field, words):
    _clock(monkeypatch, "2027-01-01T00:00:00")
    sid = _saved_job(env["owner"], env)
    r = env["owner"].post(API, json=_body(env, sid, **change))
    assert r.status_code == 422, r.text
    assert list(_fields(r)) == [field]
    assert words in _fields(r)[field]
    assert _count() == 0
    if field != "name":
        preview = env["owner"].post(
            f"{API}/preview", json={"time_zone": change.get("time_zone", NEW_YORK), "rule": change.get("rule", DAILY)}
        )
        assert preview.status_code == 422 and list(_fields(preview)) == [field]


def test_a_saved_job_that_asks_at_launch_or_commits_unconfirmed_is_refused(env):
    owner = env["owner"]
    asks = _saved_job(owner, env, name="asks", prompt={"targets": True, "priority": True})
    r = owner.post(API, json=_body(env, asks))
    assert r.status_code == 422, r.text
    assert sorted(_fields(r)) == ["priority", "targets"]

    live = _saved_job(owner, env, name="live", commit=True)
    r = owner.post(API, json=_body(env, live))
    assert r.status_code == 422 and list(_fields(r)) == ["confirm_commit"]
    assert _count() == 0
    made = _new(owner, env, live, confirm_commit=True)
    assert made["commit"] is True

    # The version the creator was shown must be the current one.
    plain = _saved_job(owner, env, name="plain")
    assert owner.post(API, json=_body(env, plain, saved_job_version=2)).status_code == 409
    assert owner.post(API, json=_body(env, 999999)).status_code == 404


# ── Change, pause, resume, delete ────────────────────────────────────────────


def test_edit_pause_resume_and_delete(env, monkeypatch):
    _clock(monkeypatch, "2027-01-01T00:00:00")
    owner = env["owner"]
    sid = _saved_job(owner, env)
    made = _new(owner, env, sid)
    url = f"{API}/{made['id']}"

    edited = owner.put(
        url, json=_edit(env, 1, name="Every hour", time_zone="UTC", rule={"kind": "hourly", "minute": 5})
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] == 2 and edited.json()["name"] == "Every hour"
    assert edited.json()["rule"] == {"kind": "hourly", "minute": 5}
    assert [run["utc"] for run in edited.json()["next_runs"]][:2] == ["2027-01-01T00:05:00Z", "2027-01-01T01:05:00Z"]
    assert datetime.fromisoformat(_stored(made["id"])["next_due_utc"]) == datetime(2027, 1, 1, 0, 5, tzinfo=UTC)

    # An edit made from the old revision changes nothing and shows the winner.
    stale = owner.put(url, json=_edit(env, 1, name="Lost"))
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["schedule"]["revision"] == 2
    assert _stored(made["id"])["name"] == "Every hour"
    # A rule that could never run is not stored by an edit either.
    bad = owner.put(url, json=_edit(env, 2, rule={"kind": "cron", "expression": "0 9 31 2 *"}))
    assert bad.status_code == 422 and _stored(made["id"])["rule"] == {"kind": "hourly", "minute": 5}

    paused = owner.post(f"{url}/pause")
    assert paused.status_code == 200, paused.text
    assert paused.json()["state"] == "paused" and paused.json()["reason"] == "paused_by_creator"
    assert paused.json()["next_runs"] == [] and paused.json()["next_due_utc"] is None
    assert paused.json()["revision"] == 3
    # Pausing again changes nothing.
    assert owner.post(f"{url}/pause").json()["revision"] == 3
    # A paused schedule stays paused through an edit.
    kept = owner.put(url, json=_edit(env, 3, name="Every hour", time_zone="UTC", rule={"kind": "hourly", "minute": 6}))
    assert kept.status_code == 200 and kept.json()["state"] == "paused" and kept.json()["next_due_utc"] is None

    # Resumed later: the next run comes after now, nothing from the pause is made up.
    _clock(monkeypatch, "2027-01-02T10:30:00")
    assert owner.post(f"{url}/resume", json={"revision": 3, "saved_job_version": 1}).status_code == 409
    resumed = owner.post(f"{url}/resume", json={"revision": 4, "saved_job_version": 1})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["state"] == "enabled" and resumed.json()["reason"] == ""
    assert resumed.json()["revision"] == 5
    assert resumed.json()["next_runs"][0]["utc"] == "2027-01-02T11:06:00Z"
    assert owner.post(f"{url}/resume", json={"revision": 5, "saved_job_version": 1}).status_code == 409

    assert owner.delete(url).json() == {"ok": True}
    assert owner.get(API).json() == []
    gone = owner.get(url).json()
    assert gone["state"] == "archived" and gone["next_runs"] == [] and gone["can_edit"] is False
    assert _stored(made["id"])["next_due_utc"] is None
    assert owner.put(url, json=_edit(env, gone["revision"])).status_code == 409
    assert owner.post(f"{url}/pause").status_code == 409
    assert owner.post(f"{url}/resume", json={"revision": gone["revision"], "saved_job_version": 1}).status_code == 409
    assert owner.delete(url).json() == {"ok": True}


def test_resume_reviews_the_saved_job_again(env):
    owner = env["owner"]
    sid = _saved_job(owner, env)
    made = _new(owner, env, sid)
    url = f"{API}/{made['id']}"
    assert owner.post(f"{url}/pause").status_code == 200

    changed = owner.put(
        f"{SAVED}/{sid}",
        json={
            "version": 1,
            "name": "Nightly check",
            "playbook_id": env["echo"],
            "inventory_group_id": env["group"],
            "description": "changed",
        },
    )
    assert changed.status_code == 200, changed.text
    shown = owner.get(url).json()
    assert shown["needs_review"] is True and [p["field"] for p in shown["problems"]] == ["saved_job_version"]
    # Resuming with the version reviewed before the change is refused.
    assert owner.post(f"{url}/resume", json={"revision": 2, "saved_job_version": 1}).status_code == 409
    assert _stored(made["id"])["state"] == "paused"
    resumed = owner.post(f"{url}/resume", json={"revision": 2, "saved_job_version": 2})
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["saved_job_version"] == 2 and resumed.json()["needs_review"] is False


def test_deleting_the_saved_job_archives_its_schedules(env):
    owner = env["owner"]
    sid = _saved_job(owner, env)
    made = _new(owner, env, sid)
    assert owner.delete(f"{SAVED}/{sid}").status_code == 200
    stored = _stored(made["id"])
    assert stored["state"] == "archived" and stored["reason"] == "saved_job_deleted"
    assert stored["next_due_utc"] is None and stored["saved_job_id"] is None
    assert owner.get(API).json() == []
    assert owner.get(f"{API}/{made['id']}").json()["state"] == "archived"


# ── Permissions ──────────────────────────────────────────────────────────────


def test_reading_needs_jobs_and_changing_needs_modify(env):
    sid = _saved_job(env["owner"], env, visibility="everyone")
    made = _new(env["owner"], env, sid)
    url = f"{API}/{made['id']}"

    outsider = env["outsider"]
    assert outsider.get(API).status_code == 403
    assert outsider.get(url).status_code == 403

    viewer = env["viewer"]
    assert viewer.get(API).status_code == 200 and viewer.get(API).json() == []
    assert viewer.post(API, json=_body(env, sid)).status_code == 403
    assert viewer.post(f"{API}/preview", json={"time_zone": "UTC", "rule": DAILY}).status_code == 403
    assert viewer.put(url, json=_edit(env, 1)).status_code == 403
    assert viewer.post(f"{url}/pause").status_code == 403
    assert viewer.post(f"{url}/resume", json={"revision": 1, "saved_job_version": 1}).status_code == 403
    assert viewer.delete(url).status_code == 403
    assert _stored(made["id"])["state"] == "enabled" and _stored(made["id"])["revision"] == 1


def test_another_user_cannot_see_or_change_a_schedule_of_a_shared_saved_job(env):
    owner, mate = env["owner"], env["mate"]
    private = _saved_job(owner, env, name="private")
    # A saved job that is not shared with them cannot be scheduled: the unknown-id answer.
    refused = mate.post(API, json=_body(env, private, credential_id=env["mate_cred"]))
    assert refused.status_code == 404

    shared = _saved_job(owner, env, name="shared", visibility="everyone")
    made = _new(owner, env, shared)
    url = f"{API}/{made['id']}"

    # Sharing the saved job shares none of its schedules.
    assert mate.get(API).json() == []
    assert mate.get(url).status_code == 404
    assert mate.put(url, json=_edit(env, 1, credential_id=env["mate_cred"])).status_code == 404
    assert mate.post(f"{url}/pause").status_code == 404
    assert mate.post(f"{url}/resume", json={"revision": 1, "saved_job_version": 1}).status_code == 404
    assert mate.delete(url).status_code == 404
    assert mate.get(f"{API}/999999").status_code == 404
    stored = _stored(made["id"])
    assert stored["state"] == "enabled" and stored["revision"] == 1 and stored["creator_id"] == env["owner_id"]

    # They may schedule the shared saved job themselves, as themselves.
    own = _new(mate, env, shared, credential_id=env["mate_cred"])
    assert own["creator_name"] == "js-mate"
    assert [row["id"] for row in mate.get(API).json()] == [own["id"]]
    assert [row["id"] for row in owner.get(API).json()] == [made["id"]]


def test_only_your_own_credential_can_be_chosen(env):
    owner = env["owner"]
    sid = _saved_job(owner, env)
    r = owner.post(API, json=_body(env, sid, credential_id=env["mate_cred"]))
    assert r.status_code in (403, 404), r.text
    assert "js-mate-cred" not in r.text
    assert _count() == 0


def test_an_admin_reads_pauses_and_deletes_but_does_not_edit_or_resume(env):
    owner, admin = env["owner"], env["admin"]
    sid = _saved_job(owner, env)
    made = _new(owner, env, sid)
    url = f"{API}/{made['id']}"

    assert [row["id"] for row in admin.get(API).json()] == [made["id"]]
    seen = admin.get(url)
    assert seen.status_code == 200
    # The creator's credential is theirs alone to see.
    assert seen.json()["credential"] is None and seen.json()["can_edit"] is False

    assert admin.put(url, json=_edit(env, 1)).status_code == 403
    paused = admin.post(f"{url}/pause")
    assert paused.status_code == 200 and paused.json()["reason"] == "paused_by_admin"
    assert admin.post(f"{url}/resume", json={"revision": 2, "saved_job_version": 1}).status_code == 403
    assert _stored(made["id"])["state"] == "paused"
    # The creator resumes it.
    assert owner.post(f"{url}/resume", json={"revision": 2, "saved_job_version": 1}).status_code == 200

    assert admin.delete(url).json() == {"ok": True}
    assert _stored(made["id"])["reason"] == "deleted_by_admin"
    assert owner.get(API).json() == []
