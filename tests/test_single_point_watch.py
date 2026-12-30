"""Tests for the watch over the single points of failure
(``netcontrol.routes.single_point_watch``), the scheduled run
(``netcontrol.routes.single_points.scheduled_pass``) and the schedule and
acceptance routes under ``/api/topology/failure/single-points``: a backup
that is lost, one that is back, a single point accepted with a reason, and
runs with missing data, which raise and resolve nothing they cannot show.
Every network here is invented; the map is that of
``tests/test_path_trace_failure.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db
from netcontrol import single_points
from netcontrol.routes import meraki_topology, single_point_watch as watch, single_points as runs, state
from netcontrol.service_status import service_status

from mcp_helpers import admin_client, user_client
from test_path_trace_failure import _map, _member, _service, _square
from test_single_points import _survey

API = "/api/topology/failure/single-points"
NOW = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
SINGLE, REDUNDANT = single_points.SINGLE_POINT, single_points.REDUNDANT
UNDECIDED, NOT_CHECKED = single_points.UNDECIDED, single_points.NOT_CHECKED
CUTS = "Its loss alone would take down or cut off: 1 saved path."


def _verdict(ref: str, status: str, kind: str = "link") -> dict:
    return {
        "kind": kind,
        "ref": ref,
        "label": f"Link {ref}",
        "status": status,
        "summary": CUTS if status == SINGLE else "Its loss alone cuts nothing off.",
        "host_id": None,
    }


def _known(ref: str, state_: str, **more) -> dict:
    row = {
        "kind": "link",
        "ref": ref,
        "label": f"Link {ref}",
        "state": state_,
        "lost": False,
        "suspect": False,
        "alerted": False,
        "host_id": None,
        "summary": "",
        "changed_at": "2026-12-01T00:00:00Z",
        "absent_since": None,
        "accepted_reason": "",
        "accepted_by": "",
        "accepted_at": None,
    }
    row.update(more)
    return row


def _decide(known: list[dict], verdicts: list[dict], *, restores: bool = True, now: datetime = NOW):
    held = {(row["kind"], row["ref"]): row for row in known}
    return {step.row["ref"]: step for step in watch.decide(held, verdicts, now=now, restores=restores)}


# ── What a run changes (no database) ─────────────────────────────────────────


def test_a_single_point_seen_for_the_first_time_is_known_and_raises_nothing():
    steps = _decide([], [_verdict("a", SINGLE), _verdict("b", REDUNDANT), _verdict("c", UNDECIDED)])
    assert set(steps) == {"a", "b"}  # what could not be decided is not kept as anything
    assert (steps["a"].row["state"], steps["a"].row["lost"], steps["a"].action) == (SINGLE, False, "")
    assert (steps["b"].row["state"], steps["b"].action) == (REDUNDANT, "")


def test_lost_what_had_a_backup_and_is_a_single_point_now_raises_one_alert():
    steps = _decide([_known("a", REDUNDANT)], [_verdict("a", SINGLE)])
    row = steps["a"].row
    assert steps["a"].action == watch.RAISE
    assert (row["state"], row["lost"], row["summary"], row["changed_at"]) == (SINGLE, True, CUTS, NOW)
    # Its alert is open: the next run that still finds it alone raises nothing more.
    again = _decide([{**row, "alerted": True, "changed_at": "2026-12-30T09:00:00Z"}], [_verdict("a", SINGLE)])
    assert again == {}


def test_an_alert_that_was_held_back_is_raised_by_the_next_run():
    lost = _known("a", SINGLE, lost=True, alerted=False, summary=CUTS)
    assert _decide([lost], [_verdict("a", SINGLE)])["a"].action == watch.RAISE


def test_restored_what_has_its_backup_again_resolves_its_alert_and_ends_its_acceptance():
    lost = _known("a", SINGLE, lost=True, alerted=True, summary=CUTS)
    step = _decide([lost], [_verdict("a", REDUNDANT)])["a"]
    assert step.action == watch.RESOLVE and step.restored
    assert (step.row["state"], step.row["lost"], step.row["summary"]) == (REDUNDANT, False, "")
    # A known single point that gets a backup had no alert: its state changes, nothing is resolved.
    quiet = _decide([_known("b", SINGLE)], [_verdict("b", REDUNDANT)])["b"]
    assert quiet.action == "" and quiet.restored and quiet.row["state"] == REDUNDANT


def test_accepted_a_single_point_accepted_with_a_reason_raises_no_alert():
    accepted = {
        "accepted_reason": "One uplink by design",
        "accepted_by": "admin",
        "accepted_at": "2026-12-29T00:00:00Z",
    }
    lost = _known("a", SINGLE, lost=True, summary=CUTS, **accepted)
    assert _decide([lost], [_verdict("a", SINGLE)]) == {}
    # An alert left open when it was accepted is closed with no notice.
    assert _decide([{**lost, "alerted": True}], [_verdict("a", SINGLE)])["a"].action == watch.CLOSE


@pytest.mark.parametrize("status", [UNDECIDED, NOT_CHECKED])
def test_missing_data_what_a_run_could_not_decide_keeps_its_state_and_its_alert(status):
    lost = _known("a", SINGLE, lost=True, alerted=True, summary=CUTS)
    backed = _known("b", REDUNDANT)
    assert _decide([lost, backed], [_verdict("a", status), _verdict("b", status)]) == {}


def test_missing_data_a_run_that_cannot_show_a_backup_is_back_resolves_nothing():
    # It was cancelled or met its time limit, or a saved path could not be traced.
    lost = _known("a", SINGLE, lost=True, alerted=True, summary=CUTS)
    assert _decide([lost], [_verdict("a", REDUNDANT)], restores=False) == {}


def test_missing_data_what_a_run_no_longer_lists_keeps_its_alert_and_is_forgotten_later():
    lost = _known("a", SINGLE, lost=True, alerted=True, summary=CUTS)
    step = _decide([lost], [])["a"]
    assert step.action == "" and not step.forget
    assert (step.row["state"], step.row["alerted"], step.row["absent_since"]) == (SINGLE, True, NOW)
    gone = {**lost, "absent_since": "2026-12-30T09:00:00Z"}
    assert _decide([gone], [], now=NOW + timedelta(days=watch.FORGET_DAYS - 1)) == {}
    late = NOW + timedelta(days=watch.FORGET_DAYS + 1)
    assert _decide([gone], [], now=late, restores=False) == {}
    last = _decide([gone], [], now=late)["a"]
    assert last.forget and last.action == watch.CLOSE
    # It is listed again before that: it is back, as it was.
    back = _decide([gone], [_verdict("a", SINGLE)])["a"]
    assert back.row["absent_since"] is None and back.action == ""


def test_missing_data_a_loss_seen_while_part_of_the_map_went_missing_is_held_for_one_run():
    # Link b is not on the map any more: it may be down, or only unread. Link a looks alone.
    first = _decide([_known("a", REDUNDANT), _known("b", REDUNDANT)], [_verdict("a", SINGLE)])
    assert first["a"].action == ""
    assert (first["a"].row["state"], first["a"].row["suspect"], first["a"].row["lost"]) == (REDUNDANT, True, False)
    held = [{**first["a"].row}, {**first["b"].row, "absent_since": "2026-12-30T09:00:00Z"}]
    # The next run reads link b again: nothing was lost.
    cleared = _decide(held, [_verdict("a", REDUNDANT), _verdict("b", REDUNDANT)])
    assert cleared["a"].row["suspect"] is False and cleared["a"].action == ""
    # Or it shows the same again: the loss is real.
    confirmed = _decide(held, [_verdict("a", SINGLE)])["a"]
    assert confirmed.action == watch.RAISE and confirmed.row["lost"] and not confirmed.row["suspect"]


def test_the_verdicts_of_a_run_name_every_candidate_redundant_ones_too():
    body, ended = _survey(_map())
    assert ended == runs.DONE and body["saved_paths"]["untraced"] == 0
    found = {(v["kind"], v["ref"]): v for v in body["verdicts"]}
    assert len(found) == body["counts"]["candidates"] == 10
    assert found[("device", "4")]["status"] == SINGLE and found[("device", "4")]["host_id"] == 4
    assert found[("device", "1")]["status"] == REDUNDANT
    assert found[("link", "r4-b1")]["status"] == SINGLE and found[("link", "r4-b1")]["host_id"] is None


# ── With the database: the alerts, the acceptance, the schedule ──────────────


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


@pytest.fixture
def held(admin, monkeypatch) -> list:
    """The branch map as what the check reads, and the runs that were
    started, held back: a test runs one with ``asyncio.run``."""

    async def _fake_sources(scope=None) -> dict:
        return _map()

    started: list = []
    monkeypatch.setattr(meraki_topology, "_trace_sources", _fake_sources)
    monkeypatch.setattr(runs, "_launch", started.append)
    monkeypatch.setattr(state, "SINGLE_POINT_SCHEDULE_CONFIG", dict(state.SINGLE_POINT_SCHEDULE_DEFAULTS))
    yield started
    for run in started:
        run.close()


def _open_alerts() -> dict[str, dict]:
    rows = asyncio.run(db.list_open_monitoring_alerts_by_metric([watch.METRIC]))
    return {row["dedup_key"]: row for row in rows}


def _states() -> dict[tuple[str, str], dict]:
    return {(row["kind"], row["ref"]): row for row in asyncio.run(db.list_single_point_states())}


def _judge(verdicts: list[dict], **more) -> dict[str, int]:
    more.setdefault("restores", True)
    return asyncio.run(watch.judge(verdicts, **more))


def test_lost_and_restored_the_alert_is_raised_once_and_resolved(admin):
    key = watch.dedup_key("link", "a")
    assert _judge([_verdict("a", REDUNDANT), _verdict("b", SINGLE)]) == {"raised": 0, "resolved": 0, "held": 0}
    assert _open_alerts() == {}
    assert _judge([_verdict("a", SINGLE), _verdict("b", SINGLE)]) == {"raised": 1, "resolved": 0, "held": 0}
    alerts = _open_alerts()
    assert list(alerts) == [key]  # link b never had a backup: no alert for it
    assert alerts[key]["message"] == f"Link Link a no longer has a backup. {CUTS}"
    row = _states()[("link", "a")]
    assert (row["state"], row["lost"], row["alerted"]) == (SINGLE, True, True)
    # Still alone at the next run: the same alert, no second one.
    assert _judge([_verdict("a", SINGLE), _verdict("b", SINGLE)])["raised"] == 0
    assert list(_open_alerts()) == [key]
    # A run that could not decide it, and one that cannot show a backup is back, leave the alert open.
    _judge([_verdict("a", UNDECIDED), _verdict("b", SINGLE)])
    _judge([_verdict("a", REDUNDANT), _verdict("b", SINGLE)], restores=False)
    assert list(_open_alerts()) == [key]
    assert _judge([_verdict("a", REDUNDANT), _verdict("b", SINGLE)])["resolved"] == 1
    assert _open_alerts() == {}
    row = _states()[("link", "a")]
    assert (row["state"], row["lost"], row["alerted"]) == (REDUNDANT, False, False)


def _core_verdicts(members: list[dict], expected: str, r3: str = "") -> list[dict]:
    """The verdicts of the square map with one service on ``members``, its
    status as the service rule stores it. ``expected``: R2's; ``r3``: R3's."""
    service = _service(1, "Core", members)
    service["status"] = service_status((m["state"], m["group_name"]) for m in members)
    body, ended = _survey(_square(back_through=3), services=[service])
    assert ended == runs.DONE
    found = {v["ref"]: v["status"] for v in body["verdicts"] if v["kind"] == "device"}
    assert found["2"] == expected
    assert not r3 or found["3"] == r3
    return body["verdicts"]


@pytest.mark.parametrize("accepted", [False, True])
def test_missing_backup_reading_preserves_the_alert_or_acceptance_until_confirmed_up(admin, accepted):
    def check(r3: str, expected: str):
        members = [_member(2, "R2", "core"), _member(3, "R3", "core", state=r3)]
        return _judge(_core_verdicts(members, expected))

    key = watch.dedup_key("device", "2")
    quiet = {"raised": 0, "resolved": 0, "held": 0}
    assert check("up", REDUNDANT) == quiet
    assert check("down", SINGLE)["raised"] == 1
    alert_id = _open_alerts()[key]["id"]
    if accepted:
        response = admin.post(f"{API}/accepted", json={"kind": "device", "id": "2", "reason": "Planned outage"})
        assert response.status_code == 200
    original = _states()["device", "2"]

    for reading, verdict in (("unknown", UNDECIDED), ("down", SINGLE)):
        assert check(reading, verdict) == quiet
        assert _states()["device", "2"] == original
        if accepted:
            assert _open_alerts() == {}
        else:
            assert _open_alerts()[key]["id"] == alert_id

    assert check("up", REDUNDANT)["resolved"] == (0 if accepted else 1)
    assert _open_alerts() == {}
    assert _states()["device", "2"]["accepted_reason"] == ""


@pytest.mark.parametrize("accepted", [False, True])
def test_missing_reading_during_an_outage_decides_nothing_for_either_device(admin, accepted):
    # R2 and R3 back each other up. Both go down, then R3's reading goes missing:
    # the stored status reads "degraded", but the service may still be down.
    def check(r2: str, r3: str, expected: str, other: str):
        members = [_member(2, "R2", "core", state=r2), _member(3, "R3", "core", state=r3)]
        return _judge(_core_verdicts(members, expected, other))

    key = watch.dedup_key("device", "2")
    quiet = {"raised": 0, "resolved": 0, "held": 0}
    assert check("up", "up", REDUNDANT, REDUNDANT) == quiet
    assert check("up", "down", SINGLE, REDUNDANT) == {**quiet, "raised": 1}
    alert_id = _open_alerts()[key]["id"]
    if accepted:
        response = admin.post(f"{API}/accepted", json={"kind": "device", "id": "2", "reason": "Planned outage"})
        assert response.status_code == 200
    original = _states()

    # The outage, the gap in R3's readings during it, and R2 alone again.
    for r2, r3, expected, other in (
        ("down", "down", UNDECIDED, UNDECIDED),
        ("down", "unknown", UNDECIDED, UNDECIDED),
        ("up", "down", SINGLE, REDUNDANT),
    ):
        assert check(r2, r3, expected, other) == quiet
        assert _states() == original
        assert _states()["device", "3"]["lost"] is False
        if accepted:
            assert _open_alerts() == {}
        else:
            assert {k: row["id"] for k, row in _open_alerts().items()} == {key: alert_id}


def test_missing_member_cannot_hide_a_required_device_or_a_confirmed_backup():
    others = [_member(1, "R1", "core"), _member(3, "R3", "core", state="unknown")]
    _core_verdicts([_member(2, "R2"), *others], SINGLE)
    _core_verdicts([_member(2, "R2", "core"), *others], REDUNDANT)


@pytest.mark.parametrize(
    ("impact", "before", "working", "after"),
    [
        ("paths", "unreachable", "allowed", "lost"),
        ("paths", "blocked", "partial", "blocked"),
        ("services", "down", "up", "down"),
        ("services", "unknown", "degraded", "down"),
    ],
)
def test_outage_preserves_alert_and_acceptance_and_recovery_is_not_a_loss(admin, impact, before, working, after):
    def verdicts(baseline):
        tallies = []
        for ref in ("open", "accepted", "known", "new"):
            candidate = single_points.Candidate("link", ref, f"Link {ref}", ())
            tally = single_points.Tally(candidate, reached=True)
            getattr(tally, impact).append({"before": baseline, "after": after})
            tallies.append(tally)
        return single_points.verdicts(tallies)

    _judge([_verdict("open", REDUNDANT), _verdict("accepted", REDUNDANT), _verdict("known", SINGLE)])
    assert _judge(verdicts(working)[:3])["raised"] == 2
    reason = "One uplink by design"
    accepted = admin.post(f"{API}/accepted", json={"kind": "link", "id": "accepted", "reason": reason})
    assert accepted.status_code == 200
    original = _states()
    key = watch.dedup_key("link", "open")
    quiet = {"raised": 0, "resolved": 0, "held": 0}

    # Nothing shows a backup, even for a link first seen during the outage.
    assert _judge(verdicts(before)) == quiet
    assert _states() == original
    assert list(_open_alerts()) == [key]
    assert _judge(verdicts(working)) == quiet
    assert list(_open_alerts()) == [key]
    states = _states()
    assert states["link", "accepted"]["accepted_reason"] == reason
    assert states["link", "known"]["lost"] is False
    assert states["link", "new"]["lost"] is False


def test_failed_resolution_waits_for_the_next_confirmed_recovery(admin, monkeypatch):
    async def unavailable(*args, **kwargs):
        raise RuntimeError("Unavailable")

    backed = [_verdict("a", REDUNDANT)]
    _judge(backed)
    _judge([_verdict("a", SINGLE)])
    with monkeypatch.context() as patch:
        patch.setattr(db, "resolve_monitoring_alerts", unavailable)
        assert _judge(backed)["resolved"] == 0
    assert _judge([_verdict("a", UNDECIDED)])["resolved"] == 0
    assert list(_open_alerts()) == [watch.dedup_key("link", "a")]
    assert _judge(backed)["resolved"] == 1
    assert _open_alerts() == {}


def test_missing_data_a_loss_beside_a_link_that_went_missing_alerts_only_when_seen_again(admin):
    _judge([_verdict("a", REDUNDANT), _verdict("b", REDUNDANT)])
    assert _judge([_verdict("a", SINGLE)]) == {"raised": 0, "resolved": 0, "held": 1}
    assert _open_alerts() == {} and _states()[("link", "a")]["suspect"] is True
    assert _states()[("link", "b")]["absent_since"] is not None
    assert _judge([_verdict("a", SINGLE)])["raised"] == 1
    assert list(_open_alerts()) == [watch.dedup_key("link", "a")]


def test_accepted_through_the_api_with_a_reason_and_taken_back(admin, held):
    assert admin.post(API).status_code == 202
    asyncio.run(held.pop())
    listed = admin.get(API).json()["report"]["single_points"]
    assert [(row["kind"], row["id"]) for row in listed] == [("device", 4), ("link", "r4-b1")]
    # Found by the first run: known single points, with no alert and nobody's acceptance.
    assert listed[0]["watch"] == {
        "lost_backup": False,
        "since": listed[0]["watch"]["since"],
        "alerted": False,
        "accepted": None,
    }
    assert _open_alerts() == {}

    assert admin.post(f"{API}/accepted", json={"kind": "device", "id": 4, "reason": "  "}).status_code == 422
    assert admin.post(f"{API}/accepted", json={"kind": "device", "id": 4}).status_code == 422
    # R1 has a backup and link "nope" is not on the map: neither is a single point to accept.
    assert admin.post(f"{API}/accepted", json={"kind": "device", "id": 1, "reason": "x"}).status_code == 404
    assert admin.post(f"{API}/accepted", json={"kind": "link", "id": "nope", "reason": "x"}).status_code == 404
    done = admin.post(f"{API}/accepted", json={"kind": "device", "id": 4, "reason": "One router  by design"})
    assert done.status_code == 200, done.text
    assert done.json()["accepted"]["reason"] == "One router by design" and done.json()["accepted"]["by"] == "admin"
    shown = admin.get(API).json()["report"]["single_points"]
    assert shown[0]["watch"]["accepted"]["reason"] == "One router by design"
    assert shown[1]["watch"]["accepted"] is None

    reader = user_client(admin, "spw-reader", features=["topology"])
    assert reader.get(API).json()["report"]["single_points"][0]["watch"]["accepted"]["by"] == "admin"
    assert reader.post(f"{API}/accepted", json={"kind": "link", "id": "r4-b1", "reason": "x"}).status_code == 403
    assert reader.delete(f"{API}/accepted", params={"kind": "device", "id": "4"}).status_code == 403

    back = admin.delete(f"{API}/accepted", params={"kind": "device", "id": "4"})
    assert back.status_code == 200, back.text
    assert back.json()["accepted"] is None
    assert admin.delete(f"{API}/accepted", params={"kind": "device", "id": "4"}).status_code == 404


def test_accepted_closes_the_open_alert_and_holds_the_next_one_back(admin):
    key = watch.dedup_key("link", "a")
    _judge([_verdict("a", REDUNDANT)])
    _judge([_verdict("a", SINGLE)])
    assert list(_open_alerts()) == [key]
    accepted = admin.post(f"{API}/accepted", json={"kind": "link", "id": "a", "reason": "Second fibre due in March"})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["lost_backup"] is True
    assert _open_alerts() == {}
    assert _judge([_verdict("a", SINGLE)])["raised"] == 0
    assert _open_alerts() == {}
    # Its backup comes back: the acceptance ends, so the next loss alerts again.
    _judge([_verdict("a", REDUNDANT)])
    assert _states()[("link", "a")]["accepted_reason"] == ""
    assert _judge([_verdict("a", SINGLE)])["raised"] == 1
    # Taking an acceptance back lets the next run raise the alert again.
    assert admin.post(f"{API}/accepted", json={"kind": "link", "id": "a", "reason": "Planned"}).status_code == 200
    assert _open_alerts() == {}
    assert admin.delete(f"{API}/accepted", params={"kind": "link", "id": "a"}).status_code == 200
    assert _judge([_verdict("a", SINGLE)])["raised"] == 1
    assert list(_open_alerts()) == [key]


def test_a_run_started_without_monitoring_or_circuits_is_not_judged(admin, held):
    writer = user_client(admin, "spw-writer", features=["topology", "topology.write"])
    assert writer.post(API).status_code == 202
    asyncio.run(held.pop())
    assert admin.get(API).json()["report"]["status"] == "done"
    assert _states() == {}


def test_the_schedule_is_set_by_an_administrator_and_kept(admin, held):
    writer = user_client(admin, "spw-sched", features=["topology", "topology.write"])
    assert writer.put(f"{API}/schedule", json={"enabled": True}).status_code == 403
    assert admin.put(f"{API}/schedule", json={"interval_hours": 0}).status_code == 422
    saved = admin.put(f"{API}/schedule", json={"enabled": True, "interval_hours": 6})
    assert saved.status_code == 200, saved.text
    assert saved.json()["schedule"] == {"enabled": True, "interval_hours": 6}
    assert admin.get(API).json()["schedule"] == {"enabled": True, "interval_hours": 6}
    assert asyncio.run(db.get_auth_setting("single_point_schedule")) == {"enabled": True, "interval_hours": 6}
    assert state._sanitize_single_point_schedule_config({"enabled": 1, "interval_hours": "many"}) == {
        "enabled": True,
        "interval_hours": 24,
    }


def test_the_scheduled_run_starts_once_an_interval_checks_everything_and_is_judged(admin, held):
    first = asyncio.run(runs.scheduled_pass())
    assert first is not None and len(held) == 1
    running = admin.get(API).json()["running"]
    assert (running["id"], running["started_by"]) == (first, runs.SCHEDULED_BY)
    # While it runs, and after it within the interval, no second one starts, on this server or another.
    assert asyncio.run(runs.scheduled_pass()) is None
    refused = admin.post(API)
    assert refused.status_code == 409 and "started by the schedule" in refused.json()["error"]["message"]
    asyncio.run(held.pop())
    assert admin.get(API).json()["last"]["status"] == "done"
    assert asyncio.run(runs.scheduled_pass()) is None and held == []
    assert _states()[("device", "4")]["state"] == SINGLE and _open_alerts() == {}


def test_a_scheduled_run_that_died_with_its_server_is_started_again_once(admin, held):
    assert asyncio.run(runs.scheduled_pass()) is not None
    held.pop().close()
    long_ago = datetime.now(UTC) - timedelta(seconds=runs.STALE_SECONDS + 60)
    asyncio.run(db.beat_single_point_run(admin.get(API).json()["running"]["id"], 0, 0, "", long_ago))
    assert admin.get(API).json()["last"]["status"] == "interrupted"
    # Not a whole interval later: at the next look.
    again = asyncio.run(runs.scheduled_pass())
    assert again is not None and len(held) == 1
    # It dies too: the schedule waits for its interval now.
    held.pop().close()
    asyncio.run(db.beat_single_point_run(again, 0, 0, "", long_ago))
    assert admin.get(API).json()["last"]["status"] == "interrupted"
    assert asyncio.run(runs.scheduled_pass()) is None and held == []
