"""The queue streams what it does to a job's viewers and keeps going.

A viewer that opens a job window while the job is queued is subscribed
before the queue picks the job. What the queue then logs (the mode line, a
skipped host, a failure before the job starts) reaches that viewer as it is
stored; a job that fails before it starts ends the stream with
``job_complete``, and one that starts says so with ``job_status``. A
failure before start, or an unexpected error while a job is prepared, does
not stop the queue: one kick starts every queued job the concurrency limit
allows.

A job that waits for a dependency does not hold up the jobs behind it, and
one whose dependency ended without success is failed, since it can never
start. A job cancelled while the queue prepares it stays cancelled. A
cancel tells the viewers so with a log line before ``job_complete``.

Invented data only.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from types import SimpleNamespace

import pytest
import routes.database as db
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from netcontrol.routes import jobs as jobs_module, state
from routes.crypto import encrypt
from routes.runner import BasePlaybook, LogEvent, register_playbook

HOST_IP = "192.0.2.81"
CANCELLED = "Job cancelled by user"
# The runner the ``queue`` fixture replaces with a recorder.
_REAL_RUN_JOB = jobs_module._run_job
NO_CREDENTIAL = "No credential configured - set a default credential in Settings or select one when launching the job"


@register_playbook
class _QueueStreamRecorder(BasePlaybook):
    filename = "job_queue_stream_recorder_test.py"
    display_name = "Job queue stream recorder (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="ran")


@register_playbook
class _QueueStreamBlocker(BasePlaybook):
    """Logs one line, then works until it is cancelled."""

    filename = "job_queue_stream_blocker_test.py"
    display_name = "Job queue stream blocker (test)"
    description = "test only"
    tags: list[str] = []

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        yield LogEvent(level="info", message="working")
        await asyncio.Event().wait()


class _Socket:
    """A subscriber that reads the output as written and records each frame."""

    def __init__(self) -> None:
        self.state = SimpleNamespace(raw_job_output=True)
        self.sent: list[dict] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))


@pytest.fixture
async def queue(monkeypatch):
    """A fresh database with one launcher, her credential and one inventory
    host; the runner is replaced by a recorder of the jobs it was given."""
    started: list[int] = []

    async def fake_run_job(job_id, *_args, **_kwargs):
        started.append(job_id)

    monkeypatch.setattr(jobs_module, "_run_job", fake_run_job)
    monkeypatch.setattr(jobs_module, "_shutting_down", False)
    monkeypatch.setattr(state, "AUTH_CONFIG", {})

    await db.init_db()
    await db.create_user("qs-alice", "x" * 64, "s" * 16, role="user")
    alice = await db.get_user_by_username("qs-alice")
    cred = await db.create_credential("qs-ssh", "qs-login", encrypt("Qs-Pw-1"), owner_id=alice["id"])
    gid = await db.create_group("qs-edge")
    host = await db.add_host(gid, "qs-edge1", HOST_IP, address_confirmed=True)
    playbook = await db.create_playbook("qs-recorder", _QueueStreamRecorder.filename)
    blocker = await db.create_playbook("qs-blocker", _QueueStreamBlocker.filename)

    async def make_job(
        *,
        credential: bool | int = True,
        priority: int = 2,
        blocking: bool = False,
        template_id: int | None = None,
        **extra,
    ) -> int:
        """``credential``: the launcher's own (True), none (False) or the id of another one."""
        # bool first: True == 1, so an id must not be looked up as a flag.
        own = cred if credential else None
        return await db.create_job(
            blocker if blocking else playbook,
            gid,
            own if isinstance(credential, bool) else credential,
            template_id,
            True,
            launched_by="qs-alice",
            priority=priority,
            host_ids=[host],
            **extra,
        )

    created: list[int] = []

    async def job(**kwargs) -> int:
        job_id = await make_job(**kwargs)
        created.append(job_id)
        return job_id

    yield SimpleNamespace(job=job, started=started, owner_id=alice["id"])
    # Let the runners' done-callbacks (a queue kick each) finish, then forget
    # the streams of jobs the recorder never ended.
    await asyncio.sleep(0.05)
    for job_id in created:
        await jobs_module._end_job_stream(job_id)


def _subscribe(job_id: int) -> _Socket:
    ws = _Socket()
    jobs_module._job_sockets.setdefault(job_id, []).append(ws)
    return ws


async def _status(job_id: int) -> str:
    job = await db.get_job(job_id)
    assert job
    return job["status"]


async def test_a_failure_before_start_is_streamed_and_ends_the_stream(queue):
    job_id = await queue.job(credential=False)
    viewer = _subscribe(job_id)

    await jobs_module._process_job_queue()

    assert await _status(job_id) == "failed"
    assert [(f.get("level"), f.get("message")) for f in viewer.sent[:-1]] == [("error", NO_CREDENTIAL)]
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": job_id, "status": "failed"}
    assert job_id not in jobs_module._job_sockets
    assert job_id not in jobs_module._job_live_backlogs
    assert job_id not in jobs_module._job_output_maskers
    stored = [e["message"] for e in await db.get_job_events(job_id)]
    assert stored.count(NO_CREDENTIAL) == 1


async def test_the_queue_goes_on_after_a_failure_before_start(queue):
    failing = await queue.job(credential=False, priority=4)
    runnable = await queue.job()

    await jobs_module._process_job_queue()

    assert await _status(failing) == "failed"
    assert await _status(runnable) == "running"
    assert queue.started == [runnable]


async def test_one_kick_starts_queued_jobs_up_to_the_concurrency_limit(queue, monkeypatch):
    monkeypatch.setattr(jobs_module, "_MAX_CONCURRENT_JOBS", 2)
    first, second, third = [await queue.job() for _ in range(3)]

    await jobs_module._process_job_queue()

    assert queue.started == [first, second]
    assert [await _status(j) for j in (first, second, third)] == ["running", "running", "queued"]


async def test_an_unexpected_error_fails_only_that_job_and_names_only_its_type(queue, monkeypatch):
    broken = await queue.job(priority=4)
    runnable = await queue.job()
    resolve = jobs_module._resolve_job_hosts

    async def resolve_or_raise(job: dict) -> list[dict]:
        if job["id"] == broken:
            raise RuntimeError("connection string with example-queue-secret-0001")
        return await resolve(job)

    monkeypatch.setattr(jobs_module, "_resolve_job_hosts", resolve_or_raise)
    viewer = _subscribe(broken)

    await jobs_module._process_job_queue()

    assert await _status(broken) == "failed"
    message = "The job could not be started (RuntimeError). The server log has the details."
    stored = [e["message"] for e in await db.get_job_events(broken)]
    assert stored == [message]
    assert "example-queue-secret-0001" not in json.dumps(viewer.sent)
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": broken, "status": "failed"}
    assert queue.started == [runnable]


async def test_a_started_job_streams_its_pre_start_lines_and_announces_running(queue):
    job_id = await queue.job()
    viewer = _subscribe(job_id)

    await jobs_module._process_job_queue()

    assert queue.started == [job_id]
    assert viewer.sent == [
        {
            "level": "info",
            "message": "Job mode: DRY-RUN (simulation only - no changes will be made)",
            "host": "",
            "timestamp": viewer.sent[0]["timestamp"],
        },
        {"type": "job_status", "job_id": job_id, "status": "running"},
    ]
    # The backlog a later viewer replays holds the line too, typed frames not.
    backlog = list(jobs_module._job_live_backlogs[job_id])
    assert [e["message"] for e in backlog] == ["Job mode: DRY-RUN (simulation only - no changes will be made)"]


async def test_a_job_waiting_for_a_dependency_does_not_hold_up_the_jobs_behind_it(queue):
    # The dependency awaits approval, so it neither runs nor ends.
    pending = await queue.job(approval_required=True)
    waiting = await queue.job(priority=4, depends_on=[pending])
    behind = await queue.job()

    await jobs_module._process_job_queue()

    assert queue.started == [behind]
    assert [await _status(j) for j in (pending, waiting, behind)] == ["pending_approval", "queued", "running"]


@pytest.mark.parametrize("ended_as", ["failed", "partial", "cancelled"])
async def test_a_job_whose_dependency_did_not_succeed_is_failed(queue, ended_as):
    dependency = await queue.job(approval_required=True)
    if ended_as == "cancelled":
        await db.cancel_job(dependency, "qs-alice")
    else:
        await db.finish_job(dependency, status=ended_as)
    dependent = await queue.job(priority=4, depends_on=[dependency])
    behind = await queue.job()
    viewer = _subscribe(dependent)

    await jobs_module._process_job_queue()

    message = f"Not started, because a job it depends on did not succeed: #{dependency} ({ended_as})"
    assert await _status(dependent) == "failed"
    assert [e["message"] for e in await db.get_job_events(dependent)] == [message]
    assert [f.get("message") for f in viewer.sent[:-1]] == [message]
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": dependent, "status": "failed"}
    assert queue.started == [behind]


async def test_a_failed_dependency_fails_the_whole_chain_in_one_kick(queue):
    first = await queue.job(credential=False, priority=4)
    # Examined before ``second`` has failed: the kick has to come back to it.
    second = await queue.job(depends_on=[first])
    third = await queue.job(priority=3, depends_on=[second])

    await jobs_module._process_job_queue()

    assert [await _status(j) for j in (first, second, third)] == ["failed", "failed", "failed"]
    assert queue.started == []


async def test_a_job_cancelled_while_the_queue_prepares_it_stays_cancelled(queue, monkeypatch):
    job_id = await queue.job()
    viewer = _subscribe(job_id)

    async def cancelled_meanwhile(job: dict) -> list[dict]:
        assert await db.cancel_job(job["id"], "qs-alice")
        return []  # the queue now finds no hosts and fails the job

    monkeypatch.setattr(jobs_module, "_resolve_job_hosts", cancelled_meanwhile)

    await jobs_module._process_job_queue()

    assert await _status(job_id) == "cancelled"
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": job_id, "status": "cancelled"}
    assert job_id not in jobs_module._job_sockets
    assert job_id not in jobs_module._job_live_backlogs
    assert queue.started == []


async def test_cancelling_a_queued_job_logs_it_before_the_stream_ends(queue):
    job_id = await queue.job()
    viewer = _subscribe(job_id)

    assert await jobs_module._cancel_job(job_id, "qs-alice") is True

    assert [(f.get("level"), f.get("message")) for f in viewer.sent[:-1]] == [("warning", CANCELLED)]
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": job_id, "status": "cancelled"}
    assert [e["message"] for e in await db.get_job_events(job_id)] == [CANCELLED]
    assert await jobs_module._cancel_job(job_id, "qs-alice") is False  # already cancelled


async def test_cancelling_a_running_job_sends_the_cancellation_line_then_job_complete(queue, monkeypatch):
    monkeypatch.setattr(jobs_module, "_run_job", _REAL_RUN_JOB)
    job_id = await queue.job(blocking=True)
    viewer = _subscribe(job_id)
    await jobs_module._process_job_queue()
    for _ in range(200):
        if any(f.get("message") == "working" for f in viewer.sent):
            break
        await asyncio.sleep(0.01)

    assert await jobs_module._cancel_job(job_id, "qs-alice") is True

    lines = [f["message"] for f in viewer.sent if "type" not in f]
    assert lines[-2:] == ["working", CANCELLED]
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": job_id, "status": "cancelled"}
    assert [f for f in viewer.sent if f.get("type") == "job_complete"] == [viewer.sent[-1]]
    job = await db.get_job(job_id)
    assert (job["status"], job["cancelled_by"]) == ("cancelled", "qs-alice")
    assert [e["message"] for e in await db.get_job_events(job_id)].count(CANCELLED) == 1


def _foreign_ciphertext(plaintext: bytes) -> str:
    """``plaintext`` encrypted under another key than the server's, in the
    server's format: what a database moved without its key file holds."""
    nonce = os.urandom(12)
    other_key = AESGCM(AESGCM.generate_key(bit_length=256))
    return base64.urlsafe_b64encode(b"\x02" + nonce + other_key.encrypt(nonce, plaintext, None)).decode()


async def test_a_credential_stored_under_another_key_fails_the_job_and_not_the_queue(queue):
    """A database moved to an install with a new key file: the stored
    password cannot be read. The job says so and the jobs behind it start."""
    foreign = _foreign_ciphertext(b"Qs-Pw-2")
    unreadable = await db.create_credential("qs-old-key", "qs-login", foreign, owner_id=queue.owner_id)
    stuck = await queue.job(credential=unreadable, priority=4)
    behind = await queue.job()
    viewer = _subscribe(stuck)

    await jobs_module._process_job_queue()

    message = (
        "Credential check failed: Failed to decrypt credential - the encryption key may have changed. "
        "Re-enter the credential or restore the original netcontrol.key file."
    )
    assert await _status(stuck) == "failed"
    assert [e["message"] for e in await db.get_job_events(stuck)] == [message]
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": stuck, "status": "failed"}
    assert queue.started == [behind]


async def test_a_secret_variable_stored_under_another_key_says_to_re_enter_it(queue):
    """A template's secret variable saved under another key: the job says the
    value cannot be decrypted and how to fix it (not the generic "could not
    be started"), names no secret, and the jobs behind it start."""
    await db.create_secret_variable("qs_old_key_secret", _foreign_ciphertext(b"Qs-Snmp-Key-1"))
    template = await db.create_template("qs-snmp", "snmp-server user qs-user {{secret.qs_old_key_secret}}")
    stuck = await queue.job(template_id=template, priority=4)
    behind = await queue.job()
    viewer = _subscribe(stuck)

    await jobs_module._process_job_queue()

    assert await _status(stuck) == "failed"
    assert [e["message"] for e in await db.get_job_events(stuck)] == [f"{jobs_module.SECRET_UNREADABLE}."]
    assert "qs_old_key_secret" not in json.dumps(viewer.sent)
    assert viewer.sent[-1] == {"type": "job_complete", "job_id": stuck, "status": "failed"}
    assert queue.started == [behind]
