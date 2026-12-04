"""Tests for the job queue machinery in netcontrol/routes/jobs.py.

Covers:
  * _validate_ad_hoc_ip reserved-range blocking
  * _template_lines comment/blank stripping
  * _coerce_parameters schema validation and type coercion
  * queue ordering (priority desc, FIFO within priority)
  * dependency gating (check_job_dependencies_met)
  * cancel / priority-update lifecycle rules
  * _JobEventWriter batched event persistence

The job *runner* (_run_job and the queue loop) drives real SSH sessions and
is exercised via integration paths; this file covers everything around it.
"""

from __future__ import annotations

import pytest
import routes.database as db_module
from fastapi import HTTPException
from netcontrol.routes.jobs import (
    _coerce_parameters,
    _JobEventWriter,
    _template_lines,
    _validate_ad_hoc_ip,
)
from routes.runner import LogEvent

# ── _validate_ad_hoc_ip ──────────────────────────────────────────────────────


def test_ad_hoc_ip_accepts_unicast():
    assert _validate_ad_hoc_ip("192.168.1.10") == "192.168.1.10"
    assert _validate_ad_hoc_ip("10.0.0.1") == "10.0.0.1"


def test_ad_hoc_ip_rejects_garbage():
    with pytest.raises(HTTPException) as exc:
        _validate_ad_hoc_ip("not-an-ip")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("blocked", ["127.0.0.1", "169.254.10.10", "::1"])
def test_ad_hoc_ip_rejects_reserved_ranges(blocked):
    with pytest.raises(HTTPException) as exc:
        _validate_ad_hoc_ip(blocked)
    assert exc.value.status_code == 400
    assert "reserved" in exc.value.detail


# ── _template_lines ──────────────────────────────────────────────────────────


def test_template_lines_strips_comments_and_blanks():
    content = "show version\n\n# a comment\n  show ip route  \n\t\n"
    assert _template_lines(content) == ["show version", "  show ip route"]


def test_template_lines_empty_input():
    assert _template_lines("") == []
    assert _template_lines(None) == []


# ── _coerce_parameters ───────────────────────────────────────────────────────


def test_coerce_empty_schema_returns_empty():
    assert _coerce_parameters([], {"anything": 1}) == {}


def test_coerce_required_missing_raises_422_per_field():
    schema = [{"name": "vlan", "type": "int", "required": True}]
    with pytest.raises(HTTPException) as exc:
        _coerce_parameters(schema, {})
    assert exc.value.status_code == 422
    assert "vlan" in exc.value.detail["fields"]


def test_coerce_default_applies_when_missing():
    schema = [{"name": "vlan", "type": "int", "default": "100"}]
    assert _coerce_parameters(schema, {}) == {"vlan": 100}


def test_coerce_empty_string_treated_as_missing():
    schema = [{"name": "vlan", "type": "int", "default": "7"}]
    assert _coerce_parameters(schema, {"vlan": ""}) == {"vlan": 7}


def test_coerce_int_rejects_unparseable():
    schema = [{"name": "vlan", "type": "int"}]
    with pytest.raises(HTTPException) as exc:
        _coerce_parameters(schema, {"vlan": "ten"})
    assert exc.value.status_code == 422


@pytest.mark.parametrize(
    "raw,expected",
    [
        (True, True),
        ("true", True),
        ("YES", True),
        ("1", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("off", False),
    ],
)
def test_coerce_bool_variants(raw, expected):
    schema = [{"name": "enabled", "type": "bool"}]
    assert _coerce_parameters(schema, {"enabled": raw}) == {"enabled": expected}


def test_coerce_bool_rejects_unknown_text():
    schema = [{"name": "enabled", "type": "bool"}]
    with pytest.raises(HTTPException) as exc:
        _coerce_parameters(schema, {"enabled": "anything-else"})
    assert exc.value.status_code == 422


def test_coerce_list_from_csv_and_list():
    schema = [{"name": "vlans", "type": "list"}]
    assert _coerce_parameters(schema, {"vlans": "10, 20 ,30"}) == {"vlans": ["10", "20", "30"]}
    assert _coerce_parameters(schema, {"vlans": [1, " 2 ", ""]}) == {"vlans": ["1", "2"]}


def test_coerce_ignores_keys_not_in_schema():
    schema = [{"name": "vlan", "type": "int", "default": "1"}]
    out = _coerce_parameters(schema, {"vlan": 5, "rogue": "x"})
    assert out == {"vlan": 5}


# ── DB-backed queue behavior ─────────────────────────────────────────────────


async def _init_clean_db():
    await db_module.init_db()
    playbook_id = await db_module.create_playbook("test-pb", "test_pb.txt")
    return playbook_id


async def test_queue_orders_by_priority_then_fifo():
    pb = await _init_clean_db()
    normal_first = await db_module.create_job(pb, None, priority=2)
    normal_second = await db_module.create_job(pb, None, priority=2)
    critical = await db_module.create_job(pb, None, priority=4)

    nxt = await db_module.get_next_queued_job()
    assert nxt["id"] == critical

    await db_module.cancel_job(critical)
    nxt = await db_module.get_next_queued_job()
    assert nxt["id"] == normal_first

    await db_module.cancel_job(normal_first)
    nxt = await db_module.get_next_queued_job()
    assert nxt["id"] == normal_second


async def test_start_job_wins_transition_only_once():
    """start_job must report whether it won queued→running: a second caller
    (concurrent queue kick, or a cancel racing the launch) gets False and
    must not launch a duplicate runner."""
    pb = await _init_clean_db()
    job = await db_module.create_job(pb, None)

    assert await db_module.start_job(job) is True
    assert await db_module.start_job(job) is False  # already running

    cancelled = await db_module.create_job(pb, None)
    await db_module.cancel_job(cancelled)
    assert await db_module.start_job(cancelled) is False  # cancel won first


async def test_dependencies_gate_until_success():
    pb = await _init_clean_db()
    dep = await db_module.create_job(pb, None)
    dependent = await db_module.create_job(pb, None, depends_on=[dep])

    # Dependency still queued → not met.
    assert await db_module.check_job_dependencies_met(dependent) is False

    await db_module.start_job(dep)
    await db_module.finish_job(dep, "success", hosts_ok=1)
    assert await db_module.check_job_dependencies_met(dependent) is True


async def test_failed_dependency_keeps_gate_closed():
    pb = await _init_clean_db()
    dep = await db_module.create_job(pb, None)
    dependent = await db_module.create_job(pb, None, depends_on=[dep])

    await db_module.start_job(dep)
    await db_module.finish_job(dep, "failed", hosts_failed=1)
    assert await db_module.check_job_dependencies_met(dependent) is False


async def test_partial_dependency_keeps_gate_closed():
    """Some devices of the dependency failed: what depends on it must not start."""
    pb = await _init_clean_db()
    dep = await db_module.create_job(pb, None)
    dependent = await db_module.create_job(pb, None, depends_on=[dep])

    await db_module.start_job(dep)
    await db_module.finish_job(dep, "partial", hosts_ok=2, hosts_failed=1)
    assert await db_module.check_job_dependencies_met(dependent) is False


async def test_partial_job_counts_as_finished_and_not_as_a_success():
    pb = await _init_clean_db()
    before = await db_module.get_dashboard_stats()
    for status in ("success", "partial"):
        job = await db_module.create_job(pb, None)
        await db_module.start_job(job)
        await db_module.finish_job(job, status, hosts_ok=1)

    db = await db_module.get_db()
    try:
        await db.execute("UPDATE jobs SET finished_at = '2024-01-01T00:00:00+00:00' WHERE status = 'partial'")
        await db.commit()
    finally:
        await db.close()

    if not before["total_jobs"]:
        assert (await db_module.get_dashboard_stats())["success_rate"] == 50
    # A partial job is a finished one: retention removes it like the others.
    assert await db_module.delete_expired_jobs(30) >= 1
    assert "partial" not in {job["status"] for job in await db_module.get_all_jobs(limit=200)}


async def test_no_dependencies_is_always_met():
    pb = await _init_clean_db()
    job = await db_module.create_job(pb, None)
    assert await db_module.check_job_dependencies_met(job) is True


async def test_cancel_only_hits_queued_or_running():
    pb = await _init_clean_db()
    job = await db_module.create_job(pb, None)

    assert await db_module.cancel_job(job, "tester") is True
    # Already cancelled → no row matches.
    assert await db_module.cancel_job(job, "tester") is False

    done = await db_module.create_job(pb, None)
    await db_module.start_job(done)
    await db_module.finish_job(done, "success")
    assert await db_module.cancel_job(done, "tester") is False


async def test_priority_update_only_while_queued_and_clamped():
    pb = await _init_clean_db()
    job = await db_module.create_job(pb, None, priority=2)

    assert await db_module.update_job_priority(job, 99) is True
    fetched = await db_module.get_job(job)
    assert fetched["priority"] == 4  # clamped to max

    await db_module.start_job(job)
    assert await db_module.update_job_priority(job, 1) is False


# ── _JobEventWriter ──────────────────────────────────────────────────────────


async def test_event_writer_persists_in_order():
    pb = await _init_clean_db()
    job = await db_module.create_job(pb, None)

    writer = _JobEventWriter(job, batch_size=2, flush_seconds=0.05)
    for i in range(5):
        writer.enqueue(LogEvent(level="info", message=f"line {i}", host="sw1"))
    await writer.close()

    events = await db_module.get_job_events(job)
    assert [e["message"] for e in events] == [f"line {i}" for i in range(5)]
    assert all(e["level"] == "info" and e["host"] == "sw1" for e in events)


async def test_event_writer_rejects_enqueue_after_close():
    pb = await _init_clean_db()
    job = await db_module.create_job(pb, None)

    writer = _JobEventWriter(job)
    await writer.close()
    with pytest.raises(RuntimeError):
        writer.enqueue(LogEvent(level="info", message="too late"))


async def test_unmet_dependencies_name_each_job_and_its_status():
    pb = await _init_clean_db()
    done, failed, waiting = [await db_module.create_job(pb, None) for _ in range(3)]
    await db_module.finish_job(done, "success", hosts_ok=1)
    await db_module.finish_job(failed, "failed", hosts_failed=1)
    dependent = await db_module.create_job(pb, None, depends_on=[done, failed, waiting])

    assert await db_module.get_unmet_job_dependencies(dependent) == {failed: "failed", waiting: "queued"}
    assert await db_module.get_unmet_job_dependencies(done) == {}


async def test_queued_jobs_are_listed_in_start_order():
    pb = await _init_clean_db()
    before = {job["id"] for job in await db_module.get_queued_jobs()}
    normal = await db_module.create_job(pb, None)
    urgent = await db_module.create_job(pb, None, priority=4)
    running = await db_module.create_job(pb, None)
    await db_module.start_job(running)

    mine = [job["id"] for job in await db_module.get_queued_jobs() if job["id"] not in before]
    assert mine == [urgent, normal]
    assert len(await db_module.get_queued_jobs(limit=1)) == 1


async def test_finish_only_from_keeps_a_job_that_moved_on():
    pb = await _init_clean_db()
    cancelled = await db_module.create_job(pb, None)
    await db_module.cancel_job(cancelled)
    assert await db_module.finish_job(cancelled, "failed", only_from=("queued",)) is False
    assert (await db_module.get_job(cancelled))["status"] == "cancelled"

    queued = await db_module.create_job(pb, None)
    assert await db_module.finish_job(queued, "failed", only_from=("queued",)) is True
    assert (await db_module.get_job(queued))["status"] == "failed"
