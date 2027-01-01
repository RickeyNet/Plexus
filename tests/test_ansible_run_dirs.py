"""Ansible run directories.

Each Ansible run writes its playbook and an inventory holding the device
password into a private run directory (mode 0700) that is removed when the
run ends. A run killed hard leaves it behind, so starting a run first removes
earlier run directories: only this code's (its name prefix), owned by the
service user, not in use by this process and older than any run can be.

Also here: the output of a run reaching the job log while the playbook runs
(in order, each line once, secrets masked), and what a run that fails
partway or is cut off leaves in the log.

``ansible_runner`` does not import on every platform (it needs ``fcntl``),
so the backend module is loaded with a stand-in when the real one fails.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import stat
import sys
import types

import pytest

_BACKEND = pathlib.Path(__file__).resolve().parent.parent / "routes" / "ansible_runner_backend.py"


@pytest.fixture
def backend(monkeypatch):
    try:
        import ansible_runner  # noqa: F401
    except Exception:
        monkeypatch.setitem(sys.modules, "ansible_runner", types.ModuleType("ansible_runner"))
    spec = importlib.util.spec_from_file_location("ansible_backend_under_test", _BACKEND)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_run_dir(parent: pathlib.Path, name: str, age_seconds: float, now: float) -> pathlib.Path:
    path = parent / name
    (path / "inventory").mkdir(parents=True)
    (path / "inventory" / "hosts.json").write_text('{"all": {}}', encoding="utf-8")
    os.utime(path, (now - age_seconds, now - age_seconds))
    return path


def test_sweep_removes_only_old_run_directories_of_this_code(backend, tmp_path):
    now = 1_900_000_000.0
    stale = _make_run_dir(tmp_path, backend.RUN_DIR_PREFIX + "old", backend.STALE_RUN_DIR_SECONDS + 60, now)
    fresh = _make_run_dir(tmp_path, backend.RUN_DIR_PREFIX + "new", 60, now)
    other = _make_run_dir(tmp_path, "someone_else_old", backend.STALE_RUN_DIR_SECONDS + 60, now)
    plain_file = tmp_path / (backend.RUN_DIR_PREFIX + "file")
    plain_file.write_text("not a directory", encoding="utf-8")
    os.utime(plain_file, (now - backend.STALE_RUN_DIR_SECONDS - 60,) * 2)

    removed = backend.sweep_stale_run_dirs(str(tmp_path), now=now)

    assert removed == [str(stale)]
    assert not stale.exists()
    assert fresh.exists() and other.exists() and plain_file.exists()


def test_sweep_skips_a_run_directory_in_use(backend, tmp_path, monkeypatch):
    now = 1_900_000_000.0
    running = _make_run_dir(tmp_path, backend.RUN_DIR_PREFIX + "running", backend.STALE_RUN_DIR_SECONDS + 60, now)
    monkeypatch.setattr(backend, "_ACTIVE_RUN_DIRS", {os.path.abspath(str(running))})
    assert backend.sweep_stale_run_dirs(str(tmp_path), now=now) == []
    assert running.exists()


def test_new_run_dir_is_private_swept_first_and_released(backend, tmp_path, monkeypatch):
    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    now = backend.time.time()
    stale = _make_run_dir(tmp_path, backend.RUN_DIR_PREFIX + "crashed", backend.STALE_RUN_DIR_SECONDS + 60, now)

    path = backend.new_run_dir()
    try:
        assert not stale.exists()
        assert os.path.basename(path).startswith(backend.RUN_DIR_PREFIX)
        assert path in backend._ACTIVE_RUN_DIRS
        if os.name == "posix":
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o700
            assert os.stat(path).st_uid == os.getuid()
    finally:
        backend.remove_run_dir(path)
    assert not os.path.exists(path)
    assert path not in backend._ACTIVE_RUN_DIRS


async def test_a_run_reads_its_events_and_files_off_the_event_loop(backend, tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    loop_thread = threading.get_ident()
    event_threads: list[int] = []

    class _Runner:
        status = "successful"

        @property
        def events(self):
            event_threads.append(threading.get_ident())
            yield {"event": "runner_on_ok", "event_data": {"host": "sw-a", "task": "t", "res": {}}}

    def fake_run(**kwargs):
        assert os.path.exists(os.path.join(kwargs["private_data_dir"], "project", "playbook.yml"))
        return _Runner()

    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    result = await backend.execute_ansible_playbook(
        "- hosts: all\n", [{"ip_address": "192.0.2.5", "hostname": "sw-a"}], {"username": "u", "password": "p"}
    )
    assert result.status == "success" and result.hosts_ok == 1
    assert event_threads and event_threads[0] != loop_thread
    assert not backend._ACTIVE_RUN_DIRS
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(backend.RUN_DIR_PREFIX)]


async def test_the_run_itself_holds_a_thread_of_the_ansible_pool(backend, tmp_path, monkeypatch):
    """A whole run takes minutes: it runs on the dedicated pool
    (``netcontrol.executors``), not the default one logins share."""
    import threading

    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    run_threads: list[str] = []

    class _Runner:
        status = "successful"
        events: list[dict] = []

    def fake_run(**kwargs):
        run_threads.append(threading.current_thread().name)
        return _Runner()

    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    await backend.execute_ansible_playbook("- hosts: all\n", [], {"username": "u", "password": "p"})
    assert len(run_threads) == 1 and run_threads[0].startswith("plexus-ansible")


# ── Output while the playbook runs ───────────────────────────────────────────
#
# ansible-runner calls ``event_handler`` in the run's thread for every event.
# The backend hands each one to the event loop at once, so a line is in the
# job log while the playbook still runs. The fakes below stand in for the run
# and call that handler the way the real run does.

_WAIT = 10  # seconds a fake run waits for the event loop before it gives up


def _ok(uuid: str, task: str, stdout: str = "") -> dict:
    return {
        "uuid": uuid,
        "event": "runner_on_ok",
        "event_data": {"host": "sw-a", "task": task, "res": {"stdout": stdout}},
    }


def _task_start(uuid: str, task: str) -> dict:
    return {"uuid": uuid, "event": "playbook_on_task_start", "event_data": {"task": task}}


_CREDENTIALS = {"username": "u", "password": "p"}
_HOSTS = [{"ip_address": "192.0.2.5", "hostname": "sw-a"}]


async def test_an_event_is_delivered_while_the_playbook_still_runs(backend, tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    loop_thread = threading.get_ident()
    emitted = [_ok("u1", "one"), _ok("u2", "two"), _ok("u3", "three")]
    first_delivered = threading.Event()
    delivered_before_the_run_ended: list[bool] = []
    handler_threads: list[int] = []
    kept: list[object] = []

    class _Runner:
        status = "successful"
        # The run's artifacts hold the same events: none may show twice.
        events = list(emitted)

    def fake_run(**kwargs):
        emit = kwargs["event_handler"]
        handler_threads.append(threading.get_ident())
        kept.append(emit(emitted[0]))
        # The run is still going: the first line must already be delivered.
        delivered_before_the_run_ended.append(first_delivered.wait(_WAIT))
        kept.append(emit(emitted[1]))
        kept.append(emit(emitted[2]))
        return _Runner()

    delivered: list[str] = []

    async def on_event(event):
        delivered.append(event.message)
        if event.message == "OK: one":
            first_delivered.set()

    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    result = await backend.execute_ansible_playbook("- hosts: all\n", _HOSTS, _CREDENTIALS, event_callback=on_event)

    assert delivered_before_the_run_ended == [True]
    assert handler_threads and handler_threads[0] != loop_thread
    # ansible-runner keeps an event in its artifacts only when told True.
    assert kept == [True, True, True]
    # In order, each once, between the start line and the summary.
    assert [m for m in delivered if m.startswith("OK: ")] == ["OK: one", "OK: two", "OK: three"]
    assert delivered[0].startswith("Launching Ansible playbook")
    assert delivered[-1].startswith("Playbook finished: successful (ok=1 failed=0")
    assert result.status == "success" and result.hosts_ok == 1


async def test_an_event_only_in_the_artifacts_is_still_delivered_once(backend, tmp_path, monkeypatch):
    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    streamed, missed = _ok("u1", "one"), _ok("u2", "two")

    class _Runner:
        status = "successful"
        events = [streamed, missed]

    def fake_run(**kwargs):
        kwargs["event_handler"](streamed)
        return _Runner()

    delivered: list[str] = []

    async def on_event(event):
        delivered.append(event.message)

    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    await backend.execute_ansible_playbook("- hosts: all\n", _HOSTS, _CREDENTIALS, event_callback=on_event)
    assert [m for m in delivered if m.startswith("OK: ")] == ["OK: one", "OK: two"]


async def test_a_run_that_fails_partway_keeps_the_lines_it_had(backend, tmp_path, monkeypatch):
    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))

    def fake_run(**kwargs):
        kwargs["event_handler"](_ok("u1", "one"))
        kwargs["event_handler"](_ok("u2", "two"))
        raise RuntimeError("the run broke")

    delivered: list[str] = []

    async def on_event(event):
        delivered.append(event.message)

    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    result = await backend.execute_ansible_playbook("- hosts: all\n", _HOSTS, _CREDENTIALS, event_callback=on_event)

    assert result.status == "failed" and result.hosts_failed == 1
    assert delivered[1:] == ["OK: one", "OK: two", "Ansible execution failed: the run broke"]
    assert not backend._ACTIVE_RUN_DIRS


@pytest.mark.parametrize("callback_fails", [False, True], ids=["healthy-log", "first-event-raises"])
async def test_a_run_cut_off_keeps_the_lines_it_had_and_takes_no_later_one(
    backend, tmp_path, monkeypatch, callback_fails
):
    import asyncio
    import threading

    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    release = threading.Event()
    cleaned = threading.Event()
    remove_run_dir = backend.remove_run_dir
    cancel_requested = None
    runner_saw_stop: list[bool] = []

    def record_cleanup(path):
        remove_run_dir(path)
        cleaned.set()

    monkeypatch.setattr(backend, "remove_run_dir", record_cleanup)

    def fake_run(**kwargs):
        nonlocal cancel_requested
        cancel_requested = kwargs["cancel_callback"]
        kwargs["event_handler"](_ok("u1", "one"))
        if release.wait(_WAIT):
            runner_saw_stop.append(cancel_requested())
            # The job is gone by now: this line belongs to no log.
            kwargs["event_handler"](_ok("u2", "late"))
        return types.SimpleNamespace(status="canceled", events=[])

    delivered: list[str] = []
    first_delivered = asyncio.Event()

    async def on_event(event):
        delivered.append(event.message)
        if event.message == "OK: one":
            first_delivered.set()
            if callback_fails:
                raise RuntimeError("log unavailable")

    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    task = asyncio.create_task(
        backend.execute_ansible_playbook("- hosts: all\n", _HOSTS, _CREDENTIALS, event_callback=on_event)
    )
    try:
        await asyncio.wait_for(first_delivered.wait(), _WAIT)
        # The first streamed event follows the launch notice. A broken log
        # should already be asking the runner to stop, before the user does.
        stop_before_cancel = cancel_requested and cancel_requested()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stop_before_cancel is callback_fails
        assert cancel_requested() is True
        assert delivered[1:] == ["OK: one"]
        # The runner has not yet polled the callback or released its files.
        (run_dir,) = tmp_path.glob(backend.RUN_DIR_PREFIX + "*")
        assert str(run_dir) in backend._ACTIVE_RUN_DIRS
        assert (run_dir / "inventory" / "hosts.json").is_file()
    finally:
        release.set()
        assert await asyncio.to_thread(cleaned.wait, _WAIT)
    assert runner_saw_stop == [True]
    assert "OK: late" not in delivered
    assert not backend._ACTIVE_RUN_DIRS
    assert not run_dir.exists()


# ── The job log of an Ansible job (database) ─────────────────────────────────

_SPLIT_SECRET = "Invented-TASK [rotate"
_WHOLE_SECRET = "Invented-Device-Pass-77"


async def _ansible_job(monkeypatch, backend, tmp_path, fake_run) -> tuple[dict, list[str]]:
    """Run one Ansible job through the job runner with ``fake_run`` as the
    playbook run; returns the job row and its stored log lines."""
    import routes.database as db
    from netcontrol.routes import jobs

    monkeypatch.setattr(backend.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(backend.ansible_runner, "run", fake_run, raising=False)
    monkeypatch.setattr(jobs, "execute_ansible_playbook", backend.execute_ansible_playbook, raising=False)
    await db.init_db()
    playbook_id = await db.create_playbook("stream-test", "stream-test.yml", content="- hosts: all\n", type="ansible")
    job_id = await db.create_job(playbook_id, None)
    await jobs._run_ansible_job(
        job_id,
        "- hosts: all\n",
        _HOSTS,
        {"username": "u", "password": _WHOLE_SECRET},
        "plexus_targets",
        True,
        secret_redact_values={_SPLIT_SECRET, _WHOLE_SECRET},
    )
    job = await db.get_job(job_id)
    assert job is not None
    return job, [e["message"] for e in await db.get_job_events(job_id)]


async def test_streamed_job_log_masks_secrets_also_one_split_across_two_events(backend, tmp_path, monkeypatch):
    class _Runner:
        status = "successful"
        events: list[dict] = []

    def fake_run(**kwargs):
        emit = kwargs["event_handler"]
        # The first event ends in the start of a secret value and the next
        # event's line begins with the rest of it.
        emit(_ok("u1", "show key", stdout="new key Invented-"))
        emit(_task_start("u2", "rotate key"))
        emit(_ok("u3", "show login", stdout=f"password {_WHOLE_SECRET} set"))
        emit(_ok("u4", "last"))
        return _Runner()

    job, messages = await _ansible_job(monkeypatch, backend, tmp_path, fake_run)
    log = "\n".join(messages)

    assert job["status"] == "success"
    assert _WHOLE_SECRET not in log and f"password {'*' * 8} set" in log
    assert "Invented-" not in log and _SPLIT_SECRET not in "".join(messages)
    # The split value is masked where it stood, and the lines keep their order.
    joined = "".join(messages)
    assert joined.index("new key ********") < joined.index("OK: show login") < joined.index("OK: last")
    assert sum(m.startswith("OK: last") for m in messages) == 1


async def test_job_whose_playbook_fails_partway_keeps_its_streamed_lines(backend, tmp_path, monkeypatch):
    def fake_run(**kwargs):
        kwargs["event_handler"](_ok("u1", "one", stdout=f"password {_WHOLE_SECRET}"))
        raise RuntimeError("the run broke")

    job, messages = await _ansible_job(monkeypatch, backend, tmp_path, fake_run)

    assert job["status"] == "failed"
    kept = [m for m in messages if m.startswith("OK: one")]
    assert kept == [f"OK: one\npassword {'*' * 8}"]
    assert messages.index(kept[0]) < messages.index("Ansible execution failed: the run broke")
