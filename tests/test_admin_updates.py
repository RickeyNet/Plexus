"""Tests for the in-app update apply/rollback/progress routes.

The app only writes request.json into the handoff directory; the host
updater (deploy/plexus-updater.sh) does the work. These tests point
PLEXUS_UPDATES_DIR at tmp_path and call the route functions directly with
the config + audit layers monkeypatched, so they need no Docker host.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import netcontrol.routes.admin_updates as au
import pytest
from fastapi import HTTPException


class _FakeRequest:
    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}
        self.state = SimpleNamespace(correlation_id="corr-1")


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Handoff dir in tmp_path, in-memory config, captured audit events."""
    monkeypatch.setenv("PLEXUS_UPDATES_DIR", str(tmp_path))
    # No status dir: the pre-split layout, status files beside request.json.
    monkeypatch.setenv("PLEXUS_UPDATE_STATUS_DIR", str(tmp_path / "no-status-dir"))
    store: dict[str, Any] = {}
    audits: list[tuple[str, str, str]] = []

    async def _get(key):
        return store.get(key)

    async def _set(key, value):
        store[key] = value

    async def _audit(category, action, user="", detail="", correlation_id=""):
        audits.append((category, action, detail))

    monkeypatch.setattr(au.db, "get_auth_setting", _get)
    monkeypatch.setattr(au.db, "set_auth_setting", _set)
    monkeypatch.setattr(au, "_audit", _audit)
    monkeypatch.setattr(au, "_get_session", lambda request: {"user": "alice"})
    monkeypatch.setattr(au, "_session_user", lambda request: "alice")
    au._forget_checks()
    yield SimpleNamespace(dir=tmp_path, store=store, audits=audits)
    au._forget_checks()


def _configure(env, **overrides):
    cfg = dict(au._DEFAULT_CONFIG)
    cfg.update(overrides)
    env.store[au._SETTING_KEY] = cfg
    return cfg


def _install_agent(env):
    (env.dir / ".agent-installed").write_text("", encoding="utf-8")


def _seed_check(channel: str, latest: str, newer: bool = True, ok: bool = True):
    au._remember_check(channel, {"ok": ok, "is_newer": newer, "latest_version": latest, "channel": channel})


def _status(exc_info) -> int:
    return exc_info.value.status_code


# ── _sanitize_config ─────────────────────────────────────────────────────


def test_sanitize_accepts_edge_and_normalizes_image_repo():
    out = au._sanitize_config({"channel": "EDGE", "image_repo": "GHCR.io/RickeyNet/Plexus"})
    assert out["channel"] == "edge"
    assert out["image_repo"] == "ghcr.io/rickeynet/plexus"


def test_sanitize_defaults_image_repo():
    out = au._sanitize_config({"channel": "release"})
    assert out["image_repo"] == "ghcr.io/rickeynet/plexus"


@pytest.mark.parametrize(
    "bad",
    [
        "plexus",  # no registry/owner
        "ghcr.io/rickeynet/plexus:latest",  # tag not allowed
        "ghcr.io/rickeynet/plexus;rm -rf /",
        "ghcr.io/ rickeynet/plexus",
        "ghcr.io/rickeynet/plexus/",
        "",
    ],
)
def test_sanitize_rejects_bad_image_repo(bad):
    with pytest.raises(HTTPException) as exc:
        au._sanitize_config({"channel": "release", "image_repo": bad})
    assert _status(exc) == 400


def test_sanitize_rejects_unknown_channel():
    with pytest.raises(HTTPException):
        au._sanitize_config({"channel": "nightly"})


@pytest.mark.parametrize("field", ["git_remote", "git_branch"])
@pytest.mark.parametrize("bad", ["--upload-pack=touch /tmp/x", "-c", "--all", "main branch", "main;id", ""])
def test_sanitize_rejects_git_names_that_read_as_options(field, bad):
    # The remote and branch are passed to git as arguments.
    with pytest.raises(HTTPException) as exc:
        au._sanitize_config({"channel": "git", field: bad})
    assert _status(exc) == 400


def test_sanitize_accepts_ordinary_git_names():
    out = au._sanitize_config({"channel": "git", "git_remote": "upstream", "git_branch": "release/1.2-hotfix"})
    assert out["git_remote"] == "upstream"
    assert out["git_branch"] == "release/1.2-hotfix"


# ── stored configuration ─────────────────────────────────────────────────


def test_stored_config_is_filled_from_the_defaults(env):
    env.store[au._SETTING_KEY] = {"channel": "edge", "git_branch": "release/1.2"}

    cfg = asyncio.run(au._load_config())

    assert cfg == {**au._DEFAULT_CONFIG, "channel": "edge", "git_branch": "release/1.2"}


def test_the_environment_picks_the_channel_until_one_is_saved(env, monkeypatch):
    """The air-gapped installer sets PLEXUS_UPDATE_CHANNEL=disabled: such a
    host has nothing to check. A saved configuration still wins."""
    monkeypatch.setenv("PLEXUS_UPDATE_CHANNEL", " Disabled ")

    assert asyncio.run(au._load_config()) == {**au._DEFAULT_CONFIG, "channel": "disabled"}

    env.store[au._SETTING_KEY] = {"channel": "edge"}
    assert asyncio.run(au._load_config())["channel"] == "edge"


def test_an_unknown_channel_in_the_environment_is_ignored(env, monkeypatch):
    monkeypatch.setenv("PLEXUS_UPDATE_CHANNEL", "nightly")

    assert asyncio.run(au._load_config()) == dict(au._DEFAULT_CONFIG)


@pytest.mark.parametrize(
    "stored",
    [
        {"channel": "git", "git_remote": "--upload-pack=touch /tmp/x"},
        {"channel": "git", "git_branch": "-c"},
        {"channel": "release", "image_repo": "registry.example.com/plexus:latest"},
        {"channel": "nightly"},
        "git",
    ],
)
def test_stored_config_that_fails_the_checks_turns_updates_off(env, stored):
    """A value an older release or a database edit stored is checked like a
    saved one: its names never reach git or the registry."""
    env.store[au._SETTING_KEY] = stored
    _install_agent(env)
    _seed_check("git", "main")

    assert asyncio.run(au._load_config()) == {**au._DEFAULT_CONFIG, "channel": "disabled"}
    with pytest.raises(HTTPException):
        asyncio.run(au.apply_update({"target": "main"}, _FakeRequest()))
    assert not (env.dir / "request.json").exists()


# ── apply guards ─────────────────────────────────────────────────────────


def test_apply_requires_prior_check(env):
    _configure(env, channel="release")
    _install_agent(env)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409
    assert not (env.dir / "request.json").exists()


def test_apply_rejects_target_mismatch_and_not_newer(env):
    _configure(env, channel="release")
    _install_agent(env)
    _seed_check("release", "v9.9.9")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.8"}, _FakeRequest()))
    assert _status(exc) == 409

    _seed_check("release", "v9.9.9", newer=False)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409


def test_apply_refuses_a_check_that_is_too_old(env):
    """A version a check reported long ago is not installed, and the status
    page no longer offers it; a new check makes it installable again."""
    _configure(env, channel="release")
    _install_agent(env)
    _seed_check("release", "v9.9.9")
    au._last_check_time["release"] -= au._CHECK_MAX_AGE_SECONDS + 1

    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409 and "too old" in exc.value.detail
    assert not (env.dir / "request.json").exists()
    assert asyncio.run(au.get_status())["last_check"] is None

    _seed_check("release", "v9.9.9")
    assert asyncio.run(au.get_status())["last_check"]["latest_version"] == "v9.9.9"
    asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert (env.dir / "request.json").exists()


def test_apply_refuses_a_check_with_no_recorded_time(env):
    _configure(env, channel="release")
    _install_agent(env)
    au._last_check_cache["release"] = {"ok": True, "is_newer": True, "latest_version": "v9.9.9"}

    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409
    assert not (env.dir / "request.json").exists()


@pytest.mark.parametrize("target", ["", "v1.2.3;rm", "../etc", "a" * 129, "v1 2"])
def test_apply_rejects_invalid_target(env, target):
    _configure(env, channel="release")
    _install_agent(env)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": target}, _FakeRequest()))
    assert _status(exc) == 400


def test_apply_requires_agent(env):
    _configure(env, channel="release")
    _seed_check("release", "v9.9.9")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409
    assert "bootstrap" in exc.value.detail


def test_apply_refused_when_disabled(env):
    _configure(env, channel="disabled")
    _install_agent(env)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409


@pytest.mark.parametrize(
    "existing",
    [
        ("request.json", "{}"),
        ("request.inprogress.json", "{}"),
        ("result.json", json.dumps({"status": "running"})),
    ],
)
def test_apply_refused_while_busy(env, existing):
    _configure(env, channel="release")
    _install_agent(env)
    _seed_check("release", "v9.9.9")
    name, body = existing
    (env.dir / name).write_text(body, encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409
    assert env.audits == []


def test_apply_release_writes_request(env):
    _configure(env, channel="release", image_repo="ghcr.io/rickeynet/plexus")
    _install_agent(env)
    (env.dir / "result.json").write_text(json.dumps({"status": "success"}), encoding="utf-8")
    _seed_check("release", "v9.9.9")

    req = asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))

    on_disk = json.loads((env.dir / "request.json").read_text(encoding="utf-8"))
    assert on_disk == req
    assert req["action"] == "upgrade"
    assert req["mode"] == "image"
    assert req["image"] == "ghcr.io/rickeynet/plexus:v9.9.9"
    assert req["channel"] == "release"
    assert req["target_version"] == "v9.9.9"
    assert req["requested_by"] == "alice"
    assert req["id"] and req["requested_at"]
    # No temp files left behind for the PathExists watcher to trip on.
    assert sorted(p.name for p in env.dir.iterdir()) == [".agent-installed", "request.json", "result.json"]
    assert env.audits and env.audits[0][:2] == ("admin_updates", "apply.requested")


def test_apply_edge_and_git_plans(env):
    _configure(env, channel="edge")
    _install_agent(env)
    _seed_check("edge", "abcdef123456")
    req = asyncio.run(au.apply_update({"target": "abcdef123456"}, _FakeRequest()))
    assert req["mode"] == "image"
    # The image of the commit that was offered, not the moving edge tag.
    assert req["image"] == "ghcr.io/rickeynet/plexus:sha-abcdef123456"

    (env.dir / "request.json").unlink()
    _configure(env, channel="git", git_branch="main")
    _seed_check("git", "0123456789ab")
    req = asyncio.run(au.apply_update({"target": "0123456789ab"}, _FakeRequest()))
    assert req["mode"] == "git"
    assert req["ref"] == "main"
    assert "image" not in req


# ── rollback ─────────────────────────────────────────────────────────────


def test_rollback_requires_target(env):
    _configure(env, channel="release")
    _install_agent(env)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.rollback_update(_FakeRequest()))
    assert _status(exc) == 409

    (env.dir / "rollback.json").write_text(json.dumps({"available": False}), encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.rollback_update(_FakeRequest()))
    assert _status(exc) == 409


def test_rollback_requires_agent(env):
    _configure(env, channel="release")
    (env.dir / "rollback.json").write_text(json.dumps({"available": True}), encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.rollback_update(_FakeRequest()))
    assert _status(exc) == 409


def test_rollback_writes_request(env):
    _configure(env, channel="release")
    _install_agent(env)
    (env.dir / "rollback.json").write_text(
        json.dumps({"available": True, "mode": "image", "target": "ghcr.io/rickeynet/plexus:v1.0.0"}),
        encoding="utf-8",
    )
    req = asyncio.run(au.rollback_update(_FakeRequest()))
    on_disk = json.loads((env.dir / "request.json").read_text(encoding="utf-8"))
    assert on_disk["action"] == "rollback"
    assert on_disk["mode"] == "image"
    assert on_disk["target_version"] == "ghcr.io/rickeynet/plexus:v1.0.0"
    assert req["id"] == on_disk["id"]
    assert env.audits[-1][:2] == ("admin_updates", "rollback.requested")

    # A second click while the first is queued is refused.
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.rollback_update(_FakeRequest()))
    assert _status(exc) == 409


# ── progress ─────────────────────────────────────────────────────────────


def test_progress_with_no_files(env):
    snap = asyncio.run(au.get_progress())
    assert snap["agent_installed"] is False
    assert snap["pending"] is None
    assert snap["in_progress"] is None
    assert snap["result"] is None
    assert snap["log_tail"] == ""
    assert snap["stage"] is None
    assert snap["rollback_available"] is False
    assert set(snap["current"]) == {"version", "git_sha"}


def test_progress_missing_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("PLEXUS_UPDATES_DIR", str(tmp_path / "does-not-exist"))
    snap = asyncio.run(au.get_progress())
    assert snap["agent_installed"] is False
    assert snap["result"] is None


def test_progress_tolerates_corrupt_json(env):
    _install_agent(env)
    (env.dir / "request.json").write_text("{not json", encoding="utf-8")
    (env.dir / "result.json").write_text("[1, 2, 3]", encoding="utf-8")
    (env.dir / "rollback.json").write_bytes(b"\xff\xfe\x00garbage")
    snap = asyncio.run(au.get_progress())
    assert snap["agent_installed"] is True
    assert snap["pending"] is None
    assert snap["result"] is None
    assert snap["rollback_available"] is False


def test_progress_reports_state(env):
    _install_agent(env)
    (env.dir / "request.inprogress.json").write_text(json.dumps({"id": "x", "action": "upgrade"}), encoding="utf-8")
    (env.dir / "result.json").write_text(json.dumps({"id": "x", "status": "running"}), encoding="utf-8")
    (env.dir / "rollback.json").write_text(json.dumps({"available": True, "target": "abc"}), encoding="utf-8")
    snap = asyncio.run(au.get_progress())
    assert snap["in_progress"]["id"] == "x"
    assert snap["result"]["status"] == "running"
    assert snap["rollback_available"] is True


def test_progress_log_tail_is_capped(env):
    lines = [f"line {i:06d} " + "x" * 100 for i in range(5000)]
    (env.dir / "upgrade.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    tail = asyncio.run(au.get_progress())["log_tail"]
    out = tail.splitlines()
    assert len(out) == au._LOG_TAIL_LINES
    assert out[-1] == lines[-1]
    assert len(tail.encode("utf-8")) <= au._LOG_TAIL_BYTES

    # Lines longer than the byte cap: the partial first line is dropped.
    (env.dir / "upgrade.log").write_text("a" * (au._LOG_TAIL_BYTES * 2) + "\nlast\n", encoding="utf-8")
    assert asyncio.run(au.get_progress())["log_tail"] == "last"


# ── steps of a run ───────────────────────────────────────────────────────


def _log(env, *lines: str) -> None:
    (env.dir / "upgrade.log").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def _stage(env):
    return asyncio.run(au.get_progress())["stage"]


_T = "[2030-01-02T03:04:05+00:00]"


def test_stage_of_a_running_upgrade(env):
    _log(
        env,
        "[plexus-updater 2030-01-02T03:04:05+00:00] request accepted",
        f"{_T} STAGES: snapshot download host_files restart health",
        f"{_T} STAGE: snapshot",
        f"{_T} Snapshotting the database",
        f"{_T} STAGE: download",
        "sha256:0000 Pulling fs layer",
    )
    assert _stage(env) == {
        "steps": ["snapshot", "download", "host_files", "restart", "health"],
        "current": "download",
        "rolling_back": False,
    }


def test_stage_before_the_first_step_and_without_a_plan(env):
    assert _stage(env) is None
    _log(env, f"{_T} Upgrade complete")
    assert _stage(env) is None  # an upgrade.sh without markers
    _log(env, f"{_T} STAGES: restore restart health")
    assert _stage(env) == {"steps": ["restore", "restart", "health"], "current": None, "rolling_back": False}


def test_stage_keeps_the_failed_step_while_rolling_back(env):
    _log(
        env,
        f"{_T} STAGES: download build restart health",
        f"{_T} STAGE: download",
        f"{_T} STAGE: build",
        f"{_T} STAGE: restart",
        f"{_T} STAGE: health",
        f"{_T} STAGE: rollback",
        # Not written by upgrade.sh on the way back; ignored if it were.
        f"{_T} STAGE: restart",
    )
    assert _stage(env) == {
        "steps": ["download", "build", "restart", "health"],
        "current": "health",
        "rolling_back": True,
    }


def test_stage_takes_only_marker_lines_and_known_names(env):
    _log(
        env,
        # A plan line with anything but step names is not a plan line.
        f"{_T} STAGES: restore <b>markup</b> health",
        f"{_T} STAGES: snapshot download unknown_step download health",
        # The new container's log is copied in indented; other output may
        # name a step in the middle of a line.
        f"    {_T} STAGE: health",
        f"note {_T} STAGE: health",
        f"{_T} STAGE: unknown_step",
        f"{_T} STAGE: snapshot download",
        f"{_T} STAGES: restore",
        f"{_T} STAGE: snapshot",
    )
    assert _stage(env) == {"steps": ["snapshot", "download", "health"], "current": "snapshot", "rolling_back": False}


def test_stage_is_read_from_both_ends_of_a_long_log(env):
    filler = ("x" * 199 + "\n") * (3 * au._STAGE_SCAN_BYTES // 200)
    (env.dir / "upgrade.log").write_text(
        f"{_T} STAGES: download build restart health\n{_T} STAGE: build\n{filler}{_T} STAGE: restart\n",
        encoding="utf-8",
    )
    assert _stage(env)["current"] == "restart"


def test_stage_is_not_the_previous_run_while_a_request_waits(env):
    _log(env, f"{_T} STAGES: download restart health", f"{_T} STAGE: health")
    (env.dir / "request.json").write_text(json.dumps({"id": "y", "action": "upgrade"}), encoding="utf-8")
    assert _stage(env) is None


# ── what every signed-in user is told ────────────────────────────────────


def _request(**fields):
    return json.dumps({"id": "x", "action": "upgrade", "requested_at": au._now_iso(), **fields})


def test_notice_only_while_an_update_is_queued_or_running(env):
    assert au.read_update_notice() is None

    (env.dir / "request.json").write_text(_request(target_version="v1.2.3"), encoding="utf-8")
    assert au.read_update_notice() == {"action": "upgrade", "target_version": "v1.2.3"}
    (env.dir / "request.json").unlink()

    (env.dir / "request.inprogress.json").write_text(
        _request(action="rollback", target_version="registry.example.com/acme/plexus:edge"), encoding="utf-8"
    )
    assert au.read_update_notice() == {"action": "rollback", "target_version": None}
    (env.dir / "request.inprogress.json").unlink()

    running = {"id": "x", "status": "running", "request": json.loads(_request(target_version="abcdef123456"))}
    (env.dir / "result.json").write_text(json.dumps(running), encoding="utf-8")
    assert au.read_update_notice() == {"action": "upgrade", "target_version": "abcdef123456"}

    (env.dir / "result.json").write_text(json.dumps({**running, "status": "success"}), encoding="utf-8")
    assert au.read_update_notice() is None


def test_notice_names_no_version_it_cannot_show(env):
    (env.dir / "request.json").write_text(_request(target_version="<img src=x>"), encoding="utf-8")
    assert au.read_update_notice() == {"action": "upgrade", "target_version": None}
    (env.dir / "request.json").write_text("{not json", encoding="utf-8")
    assert au.read_update_notice() == {"action": "upgrade", "target_version": None}


def test_notice_ends_for_a_request_a_reboot_interrupted(env):
    old = (datetime.now(UTC) - timedelta(seconds=au._NOTICE_MAX_AGE_SECONDS + 60)).isoformat(timespec="seconds")
    (env.dir / "request.inprogress.json").write_text(
        _request(target_version="v1.2.3", requested_at=old), encoding="utf-8"
    )
    assert au.read_update_notice() is None
    # Settings > System still shows it.
    assert asyncio.run(au.get_progress())["in_progress"]["id"] == "x"


# ── split layout: requests dir (app writes) + status dir (host writes) ──


@pytest.fixture
def split(env, monkeypatch, tmp_path):
    """The current layout: status files live only in a separate directory."""
    status = tmp_path / "status"
    status.mkdir()
    monkeypatch.setenv("PLEXUS_UPDATE_STATUS_DIR", str(status))
    env.status = status
    return env


def test_split_reads_status_from_the_status_dir(split):
    (split.status / ".agent-installed").write_text("", encoding="utf-8")
    (split.status / "result.json").write_text(json.dumps({"id": "x", "status": "success"}), encoding="utf-8")
    (split.status / "upgrade.log").write_text("done\n", encoding="utf-8")
    (split.status / "rollback.json").write_text(json.dumps({"available": True, "target": "abc"}), encoding="utf-8")
    # A stale copy in the container-writable dir must not win.
    (split.dir / "result.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    snap = asyncio.run(au.get_progress())
    assert snap["agent_installed"] is True
    assert snap["result"]["status"] == "success"
    assert snap["log_tail"] == "done"
    assert snap["rollback_available"] is True


def test_split_apply_writes_request_only_to_the_updates_dir(split):
    _configure(split, channel="release")
    (split.status / ".agent-installed").write_text("", encoding="utf-8")
    _seed_check("release", "v9.9.9")
    asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert (split.dir / "request.json").is_file()
    assert sorted(p.name for p in split.status.iterdir()) == [".agent-installed"]


def test_split_busy_while_status_dir_shows_a_run(split):
    _configure(split, channel="release")
    (split.status / ".agent-installed").write_text("", encoding="utf-8")
    _seed_check("release", "v9.9.9")
    (split.status / "request.inprogress.json").write_text("{}", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(au.apply_update({"target": "v9.9.9"}, _FakeRequest()))
    assert _status(exc) == 409


def test_split_rollback_reads_target_from_the_status_dir(split):
    _configure(split, channel="release")
    (split.status / ".agent-installed").write_text("", encoding="utf-8")
    (split.status / "rollback.json").write_text(
        json.dumps({"available": True, "mode": "image", "target": "ghcr.io/rickeynet/plexus:v1.0.0"}),
        encoding="utf-8",
    )
    req = asyncio.run(au.rollback_update(_FakeRequest()))
    assert req["mode"] == "image"
    assert (split.dir / "request.json").is_file()


def test_split_falls_back_to_pre_split_files(split):
    # Upgraded app, host updater not yet run: its files are still in the
    # updates dir and the Install button must stay available.
    _install_agent(split)
    (split.dir / "result.json").write_text(json.dumps({"status": "success"}), encoding="utf-8")
    snap = asyncio.run(au.get_progress())
    assert snap["agent_installed"] is True
    assert snap["result"]["status"] == "success"


# ── edge channel ─────────────────────────────────────────────────────────


def _fake_github(monkeypatch, payload, status=200):
    async def _get(url, not_found):
        _get.url = url
        if status != 200:
            return None, {"ok": False, "error": not_found}
        return payload, None

    monkeypatch.setattr(au, "_github_get", _get)
    return _get


_EDGE_SHA = "abcdef1234567890abcdef1234567890abcdef12"


def _passed_run(sha=_EDGE_SHA, **head_commit):
    """GitHub's answer for the newest passed CI run of a branch."""
    return {"total_count": 1, "workflow_runs": [{"head_sha": sha, "head_commit": head_commit}]}


def test_edge_offers_the_newest_commit_ci_published(monkeypatch):
    # The head of the branch is not asked for: a commit whose CI run failed
    # or is still going has no image to pull.
    monkeypatch.setattr(au, "APP_GIT_SHA", "111111111111")
    payload = _passed_run(message="feat: thing")
    payload["workflow_runs"][0]["updated_at"] = "2026-10-01T00:20:00Z"
    fake = _fake_github(monkeypatch, payload)
    cfg = dict(au._DEFAULT_CONFIG, channel="edge", git_branch="release/1.2")
    res = asyncio.run(au._check_edge_channel(cfg))
    assert fake.url == (
        "https://api.github.com/repos/RickeyNet/Plexus/actions/workflows/ci.yml/runs"
        "?branch=release%2F1.2&event=push&status=success&per_page=1"
    )
    assert res["ok"] is True
    assert res["is_newer"] is True
    assert res["latest_version"] == "abcdef123456"
    assert res["latest_name"] == "release/1.2 (abcdef123456)"
    assert res["release_notes"] == "feat: thing"
    assert res["published_at"] == "2026-10-01T00:20:00Z"
    assert res["html_url"] == f"https://github.com/RickeyNet/Plexus/commit/{_EDGE_SHA}"


@pytest.mark.parametrize("local", ["abcdef123456", "ABCDEF1", _EDGE_SHA])
def test_edge_not_newer_when_sha_matches(monkeypatch, local):
    monkeypatch.setattr(au, "APP_GIT_SHA", local)
    _fake_github(monkeypatch, _passed_run())
    res = asyncio.run(au._check_edge_channel(dict(au._DEFAULT_CONFIG, channel="edge")))
    assert res["is_newer"] is False


def test_edge_rejects_missing_sha(monkeypatch):
    _fake_github(monkeypatch, _passed_run(sha="not-a-sha"))
    res = asyncio.run(au._check_edge_channel(dict(au._DEFAULT_CONFIG, channel="edge")))
    assert res["ok"] is False


@pytest.mark.parametrize("payload", [{"total_count": 0, "workflow_runs": []}, {}, {"workflow_runs": ["x"]}])
def test_edge_without_a_passed_run_offers_nothing(monkeypatch, payload):
    _fake_github(monkeypatch, payload)
    res = asyncio.run(au._check_edge_channel(dict(au._DEFAULT_CONFIG, channel="edge")))
    assert res["ok"] is False
    assert "has no edge build" in res["error"]


def test_edge_propagates_github_error(monkeypatch):
    _fake_github(monkeypatch, None, status=404)
    res = asyncio.run(au._check_edge_channel(dict(au._DEFAULT_CONFIG, channel="edge")))
    assert res["ok"] is False
    assert "not found" in res["error"]


def test_check_route_caches_edge_result(env, monkeypatch):
    _configure(env, channel="edge")
    monkeypatch.setattr(au, "APP_GIT_SHA", "")
    _fake_github(monkeypatch, _passed_run())
    res = asyncio.run(au.check_for_updates(_FakeRequest()))
    assert res["channel"] == "edge"
    assert au._last_check_cache["edge"]["latest_version"] == "abcdef123456"
