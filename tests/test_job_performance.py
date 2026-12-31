from __future__ import annotations

import asyncio

import pytest
import routes.database as db_module
from netcontrol.routes import jobs
from routes.runner import BasePlaybook, LogEvent, PlaybookResult


@pytest.mark.asyncio
async def test_job_event_writer_batches_and_preserves_order(monkeypatch):
    calls: list[tuple[int, list[tuple[str, str, str]]]] = []

    async def add_job_events(job_id, events):
        calls.append((job_id, list(events)))

    monkeypatch.setattr(jobs.db, "add_job_events", add_job_events)

    writer = jobs._JobEventWriter(42, batch_size=3, flush_seconds=10)
    for i in range(5):
        writer.enqueue(LogEvent(level="info", message=f"event-{i}", host="sw1"))
    await writer.close()

    assert [len(events) for _, events in calls] == [3, 2]
    assert [event[1] for _, events in calls for event in events] == [
        "event-0",
        "event-1",
        "event-2",
        "event-3",
        "event-4",
    ]


@pytest.mark.asyncio
async def test_add_job_events_uses_one_ordered_transaction(monkeypatch):
    calls = []

    class FakeDb:
        async def executemany(self, query, params):
            calls.append(("executemany", query, list(params)))

        async def commit(self):
            calls.append(("commit",))

        async def close(self):
            calls.append(("close",))

    async def get_db():
        return FakeDb()

    monkeypatch.setattr(db_module, "get_db", get_db)

    await db_module.add_job_events(
        17,
        [
            ("info", "first", "sw1"),
            ("success", "second", "sw1"),
            ("warning", "third", "sw2"),
        ],
    )

    assert calls[0][0] == "executemany"
    assert calls[0][2] == [
        (17, "info", "sw1", "first"),
        (17, "success", "sw1", "second"),
        (17, "warning", "sw2", "third"),
    ]
    assert calls[1:] == [("commit",), ("close",)]


@pytest.mark.asyncio
async def test_postgres_compat_executemany_converts_parameters():
    calls = []

    class FakeTx:
        async def start(self):
            pass

        async def commit(self):
            pass

        async def rollback(self):
            pass

    class FakePgConnection:
        def transaction(self):
            # executemany is a write, so the compat layer opens an implicit
            # transaction (and a per-statement savepoint) around it.
            return FakeTx()

        async def executemany(self, query, params):
            calls.append((query, params))

    compat = db_module._PostgresConnectionCompat(FakePgConnection())
    cursor = await compat.executemany(
        "INSERT INTO job_events (job_id, level, message) VALUES (?,?,?)",
        [(1, "info", "first"), (1, "info", "second")],
    )

    assert calls == [
        (
            "INSERT INTO job_events (job_id, level, message) VALUES ($1,$2,$3)",
            [(1, "info", "first"), (1, "info", "second")],
        )
    ]
    assert cursor.rowcount == 2


@pytest.mark.asyncio
async def test_run_job_flushes_events_before_marking_complete(monkeypatch):
    timeline = []

    async def add_job_events(job_id, events):
        timeline.append(("persist", job_id, [event[1] for event in events]))

    async def finish_job(job_id, **kwargs):
        timeline.append(("finish", job_id, kwargs["status"]))

    async def execute_playbook(*args, **kwargs):
        callback = args[5]
        await callback(LogEvent(level="info", message="first", host="sw1"))
        await callback(
            LogEvent(
                level="success",
                message="Finished processing sw1.",
                host="sw1",
            )
        )
        return PlaybookResult(status="success", hosts_ok=1, hosts_failed=0, hosts_skipped=0)

    monkeypatch.setattr(jobs.db, "add_job_events", add_job_events)
    monkeypatch.setattr(jobs.db, "finish_job", finish_job)
    monkeypatch.setattr(jobs, "execute_playbook", execute_playbook)

    await jobs._run_job(
        23,
        object,
        [{"hostname": "sw1"}],
        {},
        [],
        True,
    )

    assert timeline == [
        ("persist", 23, ["first", "Finished processing sw1."]),
        ("finish", 23, "success"),
    ]


@pytest.mark.asyncio
async def test_run_job_records_cancellation_after_writer_already_closed(monkeypatch):
    timeline = []

    async def execute_playbook(*args, **kwargs):
        return PlaybookResult(status="success", hosts_ok=0, hosts_failed=0, hosts_skipped=0)

    async def finish_job(job_id, **kwargs):
        raise asyncio.CancelledError

    async def add_job_event(job_id, level, message, host):
        timeline.append(("event", job_id, level, message))

    async def cancel_job(job_id, cancelled_by):
        timeline.append(("cancel", job_id, cancelled_by))

    monkeypatch.setattr(jobs, "execute_playbook", execute_playbook)
    monkeypatch.setattr(jobs.db, "finish_job", finish_job)
    monkeypatch.setattr(jobs.db, "add_job_event", add_job_event)
    monkeypatch.setattr(jobs.db, "cancel_job", cancel_job)

    await jobs._run_job(24, object, [], {}, [], True)

    assert timeline == [
        ("event", 24, "warning", "Job cancelled by user"),
        ("cancel", 24, "system"),
    ]


@pytest.mark.asyncio
async def test_host_runner_bounds_concurrency_and_preserves_host_order():
    playbook = BasePlaybook()
    playbook.host_concurrency = 2
    active = 0
    max_active = 0

    async def worker(host):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            yield LogEvent(level="info", message="start", host=host["hostname"])
            await asyncio.sleep(0.02)
            yield LogEvent(level="success", message="finish", host=host["hostname"])
        finally:
            active -= 1

    hosts = [{"hostname": f"sw{i}"} for i in range(5)]
    events = [event async for event in playbook.run_hosts_concurrently(hosts, worker)]

    assert max_active == 2
    for host in hosts:
        messages = [event.message for event in events if event.host == host["hostname"]]
        assert messages == ["start", "finish"]


def _flaky_worker(failing: set[str], error: BaseException):
    """A host worker that starts every host, then raises ``error`` on the
    ``failing`` ones while the others are still at work."""

    async def worker(host):
        name = host["hostname"]
        yield LogEvent(level="info", message="start", host=name)
        if name in failing:
            raise error
        await asyncio.sleep(0.02)
        yield LogEvent(level="success", message=f"Finished processing {name}.", host=name)

    return worker


@pytest.mark.asyncio
async def test_host_runner_keeps_the_other_hosts_running_when_one_fails():
    playbook = BasePlaybook()
    playbook.host_concurrency = 3
    hosts = [{"hostname": f"sw{i}"} for i in range(1, 4)]
    worker = _flaky_worker({"sw2"}, TimeoutError("Pattern not detected: 'sw2#'"))

    events = [event async for event in playbook.run_hosts_concurrently(hosts, worker)]

    finished = {event.host for event in events if event.level == "success"}
    assert finished == {"sw1", "sw3"}
    errors = [event for event in events if event.level == "error"]
    assert [event.host for event in errors] == ["sw2"]
    assert "TimeoutError" in errors[0].message
    assert "Pattern not detected: 'sw2#'" in errors[0].message


@pytest.mark.asyncio
async def test_host_runner_names_a_failed_host_without_a_hostname():
    playbook = BasePlaybook()
    hosts = [{"ip_address": "192.0.2.10"}, {}]

    async def worker(host):
        raise RuntimeError("boom")
        yield  # pragma: no cover - makes this an async generator

    events = [event async for event in playbook.run_hosts_concurrently(hosts, worker)]

    assert sorted(event.host for event in events) == ["192.0.2.10", "unknown"]
    assert {event.level for event in events} == {"error"}


@pytest.mark.asyncio
async def test_host_runner_still_stops_on_cancellation():
    playbook = BasePlaybook()
    hosts = [{"hostname": "sw1"}, {"hostname": "sw2"}]
    worker = _flaky_worker({"sw1"}, asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        async for _ in playbook.run_hosts_concurrently(hosts, worker):
            pass


class _Flaky(BasePlaybook):
    """Three switches at once; the ones named in ``failing`` time out."""

    failing: set[str] = set()

    async def run(self, hosts, credentials, template_commands=None, dry_run=True):
        worker = _flaky_worker(self.failing, TimeoutError("Pattern not detected"))
        async for event in self.run_hosts_concurrently(hosts, worker):
            yield event


async def _run_flaky(failing: set[str], playbook: type = _Flaky):
    """``(result, events)`` of a run over sw1..sw3."""
    from routes.runner import execute_playbook

    events: list[LogEvent] = []

    async def collect(event):
        events.append(event)

    cls = type("Flaky", (playbook,), {"failing": failing})
    hosts = [{"hostname": f"sw{i}"} for i in range(1, 4)]
    return await execute_playbook(cls, hosts, {}, event_callback=collect), events


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failing", "status", "ok", "failed"),
    [
        (set(), "success", 3, 0),
        ({"sw2"}, "partial", 2, 1),
        ({"sw1", "sw2", "sw3"}, "failed", 0, 3),
    ],
)
async def test_job_status_tells_a_partial_run_from_a_failed_one(failing, status, ok, failed):
    result, _ = await _run_flaky(failing)

    assert (result.status, result.hosts_ok, result.hosts_failed) == (status, ok, failed)


@pytest.mark.asyncio
async def test_a_run_ends_with_a_summary_of_the_failed_devices():
    _, events = await _run_flaky({"sw2", "sw3"})

    tail = events[-4:]
    assert [(e.level, e.host) for e in tail] == [("sep", ""), ("warn", ""), ("error", "sw2"), ("error", "sw3")]
    assert tail[1].message == "Summary: 1 of 3 devices finished, 2 failed. Failed devices:"
    for event in tail[2:]:
        # The error itself, on one line: the traceback stays in the log above.
        assert "TimeoutError: Pattern not detected" in event.message
        assert "\n" not in event.message and "Traceback" not in event.message


@pytest.mark.asyncio
async def test_summary_of_a_run_without_failures_is_one_line():
    _, events = await _run_flaky(set())

    assert [(e.level, e.message) for e in events[-2:]] == [
        ("sep", "=" * 60),
        ("success", "Summary: 3 of 3 devices finished."),
    ]


@pytest.mark.asyncio
async def test_summary_when_no_device_finished_is_an_error():
    result, events = await _run_flaky({"sw1", "sw2", "sw3"})

    summary = next(e for e in events if e.message.startswith("Summary:"))
    assert (summary.level, summary.host) == ("error", "")
    assert summary.message == "Summary: 0 of 3 devices finished, 3 failed. Failed devices:"
    # The summary repeats each device's error; it does not count them again.
    assert result.hosts_failed == 3


@pytest.mark.asyncio
async def test_summary_counts_a_device_once_and_lists_its_errors():
    class Chatty(BasePlaybook):
        async def run(self, hosts, credentials, template_commands=None, dry_run=True):
            yield self.log_error("TIMEOUT connecting to 192.0.2.12 - skipping.", host="sw2")
            yield self.log_error("TIMEOUT connecting to 192.0.2.12 - skipping.", host="sw2")
            yield self.log_error("Could not save.\nmore detail", host="sw2")
            yield self.log_success("Finished processing sw1.", host="sw1")
            # A device that reported an error did not finish cleanly.
            yield self.log_error("Verify failed.", host="sw3")
            yield self.log_success("Finished processing sw3.", host="sw3")

    result, events = await _run_flaky(set(), Chatty)

    assert (result.status, result.hosts_ok, result.hosts_failed) == ("partial", 1, 2)
    failed = {e.host: e.message for e in events[-2:]}
    assert failed == {
        "sw2": "TIMEOUT connecting to 192.0.2.12 - skipping. | Could not save.",
        "sw3": "Verify failed.",
    }


@pytest.mark.asyncio
async def test_summary_says_when_devices_reported_nothing():
    class Quiet(BasePlaybook):
        async def run(self, hosts, credentials, template_commands=None, dry_run=True):
            yield self.log_success("Finished processing sw1.", host="sw1")

    _, events = await _run_flaky(set(), Quiet)

    assert events[-1].message == "Summary: 1 of 3 devices finished, 2 reported no result."
    assert events[-1].level == "warn"


@pytest.mark.asyncio
async def test_no_summary_for_a_task_that_reports_no_device_results():
    class Silent(BasePlaybook):
        async def run(self, hosts, credentials, template_commands=None, dry_run=True):
            yield self.log_info("checked the lot")

    result, events = await _run_flaky(set(), Silent)

    assert [e.message for e in events] == ["checked the lot"]
    assert result.status == "success"


@pytest.mark.asyncio
async def test_a_task_that_raises_fails_the_job_and_still_summarises():
    class Broken(BasePlaybook):
        async def run(self, hosts, credentials, template_commands=None, dry_run=True):
            yield self.log_success("Finished processing sw1.", host="sw1")
            raise RuntimeError("boom")

    result, events = await _run_flaky(set(), Broken)

    assert result.status == "failed"
    assert "Playbook execution failed: boom" in events[-3].message
    assert events[-1].message == "Summary: 1 of 3 devices finished, 2 reported no result."


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "reprobed"), [("success", True), ("partial", True), ("failed", False)])
async def test_run_job_stores_and_announces_the_final_status(monkeypatch, status, reprobed):
    seen: dict = {"frames": [], "reprobe": False}

    async def execute_playbook(*args, **kwargs):
        return PlaybookResult(status=status, hosts_ok=2, hosts_failed=1, hosts_skipped=0)

    async def finish_job(job_id, **kwargs):
        seen["finish"] = kwargs

    async def broadcast(job_id, frame):
        seen["frames"].append(frame)

    async def reprobe(*args):
        seen["reprobe"] = True

    monkeypatch.setattr(jobs, "execute_playbook", execute_playbook)
    monkeypatch.setattr(jobs.db, "finish_job", finish_job)
    monkeypatch.setattr(jobs, "_broadcast_to_job_sockets", broadcast)
    monkeypatch.setattr(jobs, "_reprobe_hosts_after_job", reprobe)

    await jobs._run_job(31, object, [{"hostname": "sw1"}], {}, [], False)
    await asyncio.sleep(0)

    assert seen["finish"] == {
        "status": status,
        "hosts_ok": 2,
        "hosts_failed": 1,
        "hosts_skipped": 0,
        "outputs": {"values": {}},
    }
    assert seen["frames"][-1] == {"type": "job_complete", "job_id": 31, "status": status}
    assert seen["reprobe"] is reprobed
