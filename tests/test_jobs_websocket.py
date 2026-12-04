"""/ws/jobs/{id}: replay, subscription and the live stream of a job.

A queued job streams instead of reporting itself complete. A job this
process runs has a live backlog: a viewer replays it and subscribes in one
step, so a line broadcast at any moment reaches the viewer exactly once and
in order. Invented data only.
"""

from __future__ import annotations

from collections import deque

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from netcontrol.routes import jobs


def _event(event_id: int, message: str) -> dict:
    return {"id": event_id, "level": "info", "message": message, "host": "", "timestamp": "2026-11-04T17:53:41Z"}


@pytest.fixture
def ws_client(monkeypatch: pytest.MonkeyPatch):
    """App with only the jobs WS router; auth and job storage stubbed.

    ``state["statuses"]`` is consumed one per ``get_job`` call (the last
    repeats); ``state["events"]`` is a list of event lists, one per
    ``get_job_events`` call (the last repeats).
    """
    state: dict = {"statuses": ["success"], "events": [[]]}

    async def verify(token, websocket=None):
        # The handler passes its socket so the Origin header is checked.
        assert websocket is not None
        return {"user_id": 1, "user": "admin"}

    async def get_user(user_id):
        return {"id": 1, "role": "admin"}

    async def features(user):
        return ["jobs"]

    async def get_job(job_id):
        status = state["statuses"].pop(0) if len(state["statuses"]) > 1 else state["statuses"][0]
        return {"id": job_id, "status": status, "launched_by": "admin"}

    async def get_events(job_id, limit=10000):
        return state["events"].pop(0) if len(state["events"]) > 1 else state["events"][0]

    monkeypatch.setattr(jobs, "verify_ws_session", verify)
    monkeypatch.setattr(jobs, "_get_user_features", features)
    monkeypatch.setattr(jobs.db, "get_user_by_id", get_user)
    monkeypatch.setattr(jobs.db, "get_job", get_job)
    monkeypatch.setattr(jobs.db, "get_job_events", get_events)

    app = FastAPI()
    app.include_router(jobs.ws_router)
    try:
        with TestClient(app) as client:
            client.cookies.set("session", "x")
            yield client, state
    finally:
        for registry in (jobs._job_live_backlogs, jobs._job_sockets, jobs._job_output_maskers):
            registry.pop(7, None)


def test_finished_job_replays_and_completes(ws_client) -> None:
    client, state = ws_client
    state["statuses"] = ["success"]
    state["events"] = [[_event(1, "PLAY [all]")]]
    with client.websocket_connect("/ws/jobs/7") as ws:
        assert ws.receive_json()["message"] == "PLAY [all]"
        assert ws.receive_json() == {"type": "job_complete", "job_id": 7, "status": "success"}


def test_queued_job_is_not_reported_complete(ws_client) -> None:
    """A queued job subscribes; when it then finishes before the subscription
    took effect, the viewer still gets the late lines and the real status."""
    client, state = ws_client
    # Status read on connect: queued. Re-check after subscribing: success.
    state["statuses"] = ["queued", "success"]
    state["events"] = [[_event(1, "Job queued")], [_event(1, "Job queued"), _event(2, "ok: [sw1]")]]
    with client.websocket_connect("/ws/jobs/7") as ws:
        assert ws.receive_json()["message"] == "Job queued"
        # Only the line logged after the replay - no duplicate of event 1.
        assert ws.receive_json()["message"] == "ok: [sw1]"
        done = ws.receive_json()
    assert done == {"type": "job_complete", "job_id": 7, "status": "success"}
    assert 7 not in jobs._job_sockets or not jobs._job_sockets[7]


def _line(message: str, host: str = "") -> dict:
    """A log line as the runner broadcasts it (no id: not stored yet)."""
    return {"level": "info", "message": message, "host": host, "timestamp": "2026-11-04T17:53:42Z"}


def _messages(frames: list[dict]) -> list[str | None]:
    return [f.get("message") for f in frames]


def test_running_job_replays_its_backlog_then_streams(ws_client) -> None:
    """No database read: the backlog is the replay. A line broadcast after
    the viewer subscribed arrives once, after the replay and job_status."""
    client, state = ws_client
    state["statuses"] = ["running"]
    state["events"] = [[_event(99, "must not be replayed")]]
    jobs._job_live_backlogs[7] = deque([_event(1, "Job mode: DRY-RUN"), _line("Connecting to sw1 ...", "sw1")])
    with client.websocket_connect("/ws/jobs/7") as ws:
        frames = [ws.receive_json() for _ in range(3)]
        assert _messages(frames[:2]) == ["Job mode: DRY-RUN", "Connecting to sw1 ..."]
        assert frames[2] == {"type": "job_status", "job_id": 7, "status": "running"}
        client.portal.call(jobs._broadcast_to_job_sockets, 7, _line("ok: [sw1]", "sw1"))
        assert ws.receive_json()["message"] == "ok: [sw1]"
        client.portal.call(jobs._complete_job_stream, 7, "success")
        assert ws.receive_json() == {"type": "job_complete", "job_id": 7, "status": "success"}
    assert 7 not in jobs._job_sockets
    assert 7 not in jobs._job_live_backlogs


def test_a_line_broadcast_while_the_viewer_reads_the_log_is_delivered_once(ws_client, monkeypatch) -> None:
    """The queue picks the job and broadcasts its first line while the viewer
    reads the stored log: the backlog that appeared replaces the rows read,
    so the stored row is sent once and the broadcast line is not lost."""
    client, state = ws_client
    state["statuses"] = ["queued"]

    async def get_events(job_id, limit=10000):
        # The queue opens the backlog (seeded with the stored row) and emits
        # the first line before this read returns.
        jobs._job_live_backlogs[job_id] = deque([_event(1, "Job queued")])
        await jobs._broadcast_to_job_sockets(job_id, _line("Job mode: DRY-RUN"))
        return [_event(1, "Job queued")]

    monkeypatch.setattr(jobs.db, "get_job_events", get_events)
    with client.websocket_connect("/ws/jobs/7") as ws:
        frames = [ws.receive_json() for _ in range(3)]
    assert _messages(frames[:2]) == ["Job queued", "Job mode: DRY-RUN"]
    assert frames[2] == {"type": "job_status", "job_id": 7, "status": "queued"}


def test_a_line_broadcast_during_the_replay_is_held_until_after_it(ws_client, monkeypatch) -> None:
    """Frames that reach a viewer still replaying wait, in order, behind the
    replay and the job_status frame."""
    client, state = ws_client
    jobs._job_live_backlogs[7] = deque([_event(1, "Job mode: DRY-RUN")])
    reads = {"n": 0}

    async def get_job(job_id):
        reads["n"] += 1
        if reads["n"] == 2:
            # Re-read after subscribing: the job starts and logs meanwhile.
            await jobs._broadcast_to_job_sockets(job_id, {"type": "job_status", "job_id": job_id, "status": "running"})
            await jobs._broadcast_to_job_sockets(job_id, _line("Connecting to sw1 ...", "sw1"))
        return {"id": job_id, "status": "running" if reads["n"] > 1 else "queued", "launched_by": "admin"}

    monkeypatch.setattr(jobs.db, "get_job", get_job)
    with client.websocket_connect("/ws/jobs/7") as ws:
        frames = [ws.receive_json() for _ in range(4)]
    assert frames[0]["message"] == "Job mode: DRY-RUN"
    assert frames[1] == {"type": "job_status", "job_id": 7, "status": "running"}
    assert frames[2] == {"type": "job_status", "job_id": 7, "status": "running"}
    assert frames[3]["message"] == "Connecting to sw1 ..."


def test_a_viewer_without_the_raw_right_gets_the_backlog_masked(ws_client, monkeypatch) -> None:
    from netcontrol.mcp.redact import MASK

    client, state = ws_client
    state["statuses"] = ["running"]

    async def masked_reader(*_args):
        return False

    monkeypatch.setattr(jobs, "_reads_raw_output", masked_reader)
    community = "example-ws-secret-0001"
    jobs._job_live_backlogs[7] = deque(
        [_event(1, "Device output:"), _line(f"snmp-server community {community} RO", "sw1")]
    )
    with client.websocket_connect("/ws/jobs/7") as ws:
        frames = [ws.receive_json() for _ in range(3)]
    assert _messages(frames[:2]) == ["Device output:", f"snmp-server community {MASK} RO"]
    assert community not in str(frames)
    assert jobs._job_live_backlogs[7][1]["message"].endswith(f"{community} RO"), "the backlog itself was changed"
