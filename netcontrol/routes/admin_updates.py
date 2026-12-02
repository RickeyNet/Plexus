"""Admin self-update routes.

Exposes:

  GET  /api/admin/updates/status   - current version + channel config
  POST /api/admin/updates/check    - poll the configured channel for a newer
                                     release; returns availability + notes
  GET  /api/admin/updates/config   - channel + repo settings
  PUT  /api/admin/updates/config   - update channel + repo settings
  POST /api/admin/updates/apply    - queue an upgrade to the version the last
                                     successful check reported
  POST /api/admin/updates/rollback - queue a rollback to the previous version
  GET  /api/admin/updates/progress - host updater state (polled by the UI)

Channels:
  release   - GitHub Releases API (api.github.com/repos/<owner>/<repo>/releases/latest).
              Apply pulls the image ``<image_repo>:<tag>``.
  edge      - GitHub Actions API: the newest push of the tracked branch
              whose CI run passed, compared to the running build's git SHA.
              CI publishes ``<image_repo>:edge`` and ``:sha-<12 characters>``
              at the end of such a run only, so a commit whose run failed
              or is still going is not offered. Apply pulls the ``sha-`` tag
              of the commit the check reported.
  git       - git fetch on the configured remote/branch; reports how many
              commits HEAD is behind. Apply runs upgrade.sh in git mode
              (fetch + local image build on the host).
  disabled  - check is a no-op; status returns the local version only.
              Air-gapped installs start here (the installer sets
              PLEXUS_UPDATE_CHANNEL=disabled in .env) and update from a
              new bundle (deploy/airgap/README.md, "Updates").

Apply never shells out from the app. The app (unprivileged, no Docker
socket) only writes a JSON request into the handoff directory
(PLEXUS_UPDATES_DIR, bind-mounted from <install>/state/updates on the
host). A systemd path unit on the host (deploy/systemd/plexus-updater.*)
picks it up and runs deploy/plexus-updater.sh (as root), which validates
the request and runs deploy/upgrade.sh (DB snapshot, health gate, rollback
record). The updater writes its status only into a second, root-owned
directory that the container mounts read-only (PLEXUS_UPDATE_STATUS_DIR,
from <install>/state/update-status), so the app can never point a root
write at a file of its choosing.

  updates dir (app writes):
    request.json             - written by the app, consumed by the updater
  status dir (app reads only):
    request.inprogress.json  - the request while the updater runs it
    result.json              - last run's status (running/success/failed)
    upgrade.log              - upgrade.sh output of the last run
    rollback.json            - rollback target mirrored from state/.upgrade-previous
    .agent-installed         - created by deploy/bootstrap.sh / the updater unit

Before the split, the updater wrote the status files into the updates dir.
A status file missing from the status dir is still read from there, so an
install whose host updater has not run since the upgrade keeps working.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import routes.database as db
from fastapi import APIRouter, HTTPException, Request

from netcontrol.routes.shared import _audit, _corr_id, _get_session, _session_user
from netcontrol.telemetry import configure_logging
from netcontrol.version import APP_GIT_SHA, APP_VERSION, parse_semver as _parse_semver

router = APIRouter()
LOGGER = configure_logging("plexus.admin_updates")

# ── Late-binding auth deps (not used directly; admin gate is applied at
#    router-include time, matching the monitoring/admin pattern). ───────────


# ── Config ────────────────────────────────────────────────────────────────

# Stored as a JSON blob in auth_settings under key "updates".
_SETTING_KEY = "updates"

_DEFAULT_CONFIG: dict[str, Any] = {
    "channel": "release",  # release | edge | git | disabled
    "repo": "RickeyNet/Plexus",  # owner/name for release + edge channels
    "git_remote": "origin",  # remote name for git channel
    "git_branch": "main",  # branch tracked by edge + git channels
    "image_repo": "ghcr.io/rickeynet/plexus",  # registry image for release + edge
}

_VALID_CHANNELS = {"release", "edge", "git", "disabled"}
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
# A git remote or branch name. No leading "-": the value is passed to git as
# an argument and must never be read as an option (--upload-pack=...).
_REF_RE = re.compile(r"^[A-Za-z0-9._/][A-Za-z0-9._/-]*$")
_IMAGE_REPO_RE = re.compile(r"^[a-z0-9.-]+(/[a-z0-9._-]+)+$")
# A tag / short SHA accepted by /apply. deploy/plexus-updater.sh re-validates
# the resulting image ref against the same character set on the host.
_TARGET_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")

# How long a check result stands. The status page shows and the install
# gate accepts only a check this recent, so a version a check reported long
# ago, and that has been withdrawn or replaced since, is not installed
# without a new check.
_CHECK_MAX_AGE_SECONDS = 3600

_HTTP_TIMEOUT = 10.0

# The workflow whose passed push run has published the edge image
# (.github/workflows/ci.yml, job publish-edge), and how many characters of
# the commit SHA that job puts in the image tag ``sha-<short>``.
_EDGE_WORKFLOW = "ci.yml"
_EDGE_SHA_LENGTH = 12


async def _load_config() -> dict[str, Any]:
    """The stored update configuration, checked like one being saved.

    A stored value that fails the checks (written by an older release or
    straight into the database) is not used: its names would reach git and
    the registry unchecked. The configuration then reads as the defaults
    with the channel disabled, until an admin saves one."""
    stored = await db.get_auth_setting(_SETTING_KEY)
    if not stored:
        return _default_config()
    reason = "it is not an object"
    if isinstance(stored, dict):
        try:
            return _sanitize_config(stored)
        except HTTPException as exc:
            reason = str(exc.detail)
    LOGGER.warning("updates: the stored configuration is refused (%s); updates are off until it is saved again", reason)
    return {**_DEFAULT_CONFIG, "channel": "disabled"}


def _default_config() -> dict[str, Any]:
    """The configuration until an admin saves one.

    PLEXUS_UPDATE_CHANNEL (set in .env) picks its channel. The air-gapped
    installer sets it to ``disabled``: such a host cannot reach GitHub or a
    registry, so a check could only fail."""
    out = dict(_DEFAULT_CONFIG)
    channel = os.environ.get("PLEXUS_UPDATE_CHANNEL", "").strip().lower()
    if channel in _VALID_CHANNELS:
        out["channel"] = channel
    elif channel:
        LOGGER.warning(
            "updates: PLEXUS_UPDATE_CHANNEL=%r is not one of %s; using %s",
            channel,
            sorted(_VALID_CHANNELS),
            out["channel"],
        )
    return out


def _sanitize_config(body: dict[str, Any]) -> dict[str, Any]:
    out = _default_config()
    channel = str(body.get("channel", out["channel"])).strip().lower()
    if channel not in _VALID_CHANNELS:
        raise HTTPException(
            status_code=400,
            detail=f"channel must be one of {sorted(_VALID_CHANNELS)}",
        )
    out["channel"] = channel

    repo = str(body.get("repo", out["repo"])).strip()
    if not _REPO_RE.match(repo):
        raise HTTPException(
            status_code=400,
            detail="repo must be 'owner/name' with alphanumerics, dots, dashes, underscores",
        )
    out["repo"] = repo

    remote = str(body.get("git_remote", out["git_remote"])).strip()
    if not _REF_RE.match(remote):
        raise HTTPException(status_code=400, detail="git_remote contains invalid characters")
    out["git_remote"] = remote

    branch = str(body.get("git_branch", out["git_branch"])).strip()
    if not _REF_RE.match(branch):
        raise HTTPException(status_code=400, detail="git_branch contains invalid characters")
    out["git_branch"] = branch

    # Registry refs are lowercase; normalize a pasted "ghcr.io/Owner/Name".
    image_repo = str(body.get("image_repo", out["image_repo"])).strip().lower()
    if len(image_repo) > 255 or not _IMAGE_REPO_RE.match(image_repo):
        raise HTTPException(
            status_code=400,
            detail="image_repo must look like 'registry/owner/name' (lowercase, no tag)",
        )
    out["image_repo"] = image_repo

    return out


# ── Version helpers ───────────────────────────────────────────────────────


def _is_newer(remote: str, local: str) -> bool:
    rt = _parse_semver(remote)
    lt = _parse_semver(local)
    if rt is None or lt is None:
        # Fall back to string inequality; better than reporting "no update"
        # when versions don't parse but clearly differ.
        return remote.strip().lstrip("vV") != local.strip().lstrip("vV")
    return rt > lt


def _sha_matches(remote_sha: str, local_sha: str) -> bool:
    """True when two git SHAs name the same commit (either may be abbreviated)."""
    r = remote_sha.strip().lower()
    loc = local_sha.strip().lower()
    if not r or not loc:
        return False
    return r.startswith(loc) or loc.startswith(r)


# ── Channel implementations ───────────────────────────────────────────────


async def _github_get(url: str, not_found: str) -> tuple[Any, dict[str, Any] | None]:
    """GET a GitHub API URL. Returns (json, None) or (None, error result)."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "plexus-update-check",
    }
    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            resp = await client.get(url, headers=headers)
    except httpx.TimeoutException:
        return None, {"ok": False, "error": "timeout contacting api.github.com"}
    except httpx.HTTPError as exc:
        return None, {"ok": False, "error": f"network error: {exc}"}

    if resp.status_code in (404, 422):
        return None, {"ok": False, "error": not_found}
    if resp.status_code == 403:
        # GH rate-limits unauthenticated callers to 60/hr per IP.
        return None, {"ok": False, "error": "github API rate-limited; try again later"}
    if resp.status_code != 200:
        return None, {"ok": False, "error": f"github API returned {resp.status_code}"}
    try:
        data = resp.json()
    except ValueError:
        return None, {"ok": False, "error": "github API returned invalid JSON"}
    if not isinstance(data, dict):
        return None, {"ok": False, "error": "unexpected github API response"}
    return data, None


async def _check_release_channel(cfg: dict[str, Any]) -> dict[str, Any]:
    url = f"https://api.github.com/repos/{cfg['repo']}/releases/latest"
    data, err = await _github_get(url, f"repo {cfg['repo']!r} has no releases or is private")
    if err is not None:
        return err

    tag = str(data.get("tag_name", "")).strip()
    if not tag:
        return {"ok": False, "error": "release has no tag_name"}

    return {
        "ok": True,
        "latest_version": tag,
        "latest_name": data.get("name") or tag,
        "release_notes": data.get("body") or "",
        "published_at": data.get("published_at"),
        "html_url": data.get("html_url"),
        "is_newer": _is_newer(tag, APP_VERSION),
    }


async def _check_edge_channel(cfg: dict[str, Any]) -> dict[str, Any]:
    """The newest commit of the tracked branch that has a published image.

    The head of the branch is not asked for: its CI run may have failed or
    may still be going, and then no image of it exists. A push run of the
    CI workflow passes only after its publish job has pushed the image, so
    the newest passed run names the newest image.
    """
    repo, branch = cfg["repo"], cfg["git_branch"]
    url = (
        f"https://api.github.com/repos/{repo}/actions/workflows/{_EDGE_WORKFLOW}/runs"
        f"?branch={quote(branch, safe='')}&event=push&status=success&per_page=1"
    )
    data, err = await _github_get(url, f"CI workflow {_EDGE_WORKFLOW!r} not found in {repo!r}, or the repo is private")
    if err is not None:
        return err

    runs = data.get("workflow_runs")
    run = runs[0] if isinstance(runs, list) and runs and isinstance(runs[0], dict) else None
    if run is None:
        return {"ok": False, "error": f"no CI run of branch {branch!r} in {repo!r} has passed, so it has no edge build"}
    sha = str(run.get("head_sha") or "").strip().lower()
    if not _SHA_RE.match(sha):
        return {"ok": False, "error": "workflow run has no valid head_sha"}
    commit = run.get("head_commit")
    commit = commit if isinstance(commit, dict) else {}
    short = sha[:_EDGE_SHA_LENGTH]
    # An unknown local SHA (dev checkout without git) cannot be compared;
    # report newer so the operator can still move onto a known edge build.
    newer = not _sha_matches(sha, APP_GIT_SHA)
    return {
        "ok": True,
        "latest_version": short,
        "latest_name": f"{branch} ({short})",
        "release_notes": str(commit.get("message") or ""),
        # The end of the run: when the image was there to pull.
        "published_at": run.get("updated_at"),
        "html_url": f"https://github.com/{repo}/commit/{sha}",
        "is_newer": newer,
    }


def _run_git(args: list[str], cwd: Path, timeout: float = 10.0) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


async def _check_git_channel(cfg: dict[str, Any]) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parent.parent.parent
    if not (repo_root / ".git").exists():
        return {
            "ok": False,
            "error": "not a git checkout; switch to 'release' channel or install via image",
        }

    remote = cfg["git_remote"]
    branch = cfg["git_branch"]
    ref = f"{remote}/{branch}"

    def _do() -> dict[str, Any]:
        rc, _, err = _run_git(["fetch", "--quiet", remote, branch], repo_root, timeout=15.0)
        if rc != 0:
            return {"ok": False, "error": f"git fetch failed: {err or 'unknown error'}"}
        rc, head, err = _run_git(["rev-parse", "--short=12", "HEAD"], repo_root)
        if rc != 0:
            return {"ok": False, "error": f"git rev-parse HEAD failed: {err}"}
        rc, remote_sha, err = _run_git(["rev-parse", "--short=12", ref], repo_root)
        if rc != 0:
            return {"ok": False, "error": f"git rev-parse {ref} failed: {err}"}
        rc, count, err = _run_git(["rev-list", "--count", f"HEAD..{ref}"], repo_root)
        if rc != 0:
            return {"ok": False, "error": f"git rev-list failed: {err}"}
        rc, log, _ = _run_git(["log", "--oneline", f"HEAD..{ref}", "-n", "20"], repo_root)
        try:
            ahead = int(count)
        except ValueError:
            ahead = 0
        return {
            "ok": True,
            "latest_version": remote_sha,
            "latest_name": f"{ref} ({remote_sha})",
            "release_notes": log if ahead > 0 else "Already at the latest commit.",
            "is_newer": ahead > 0,
            "commits_behind": ahead,
            "local_sha": head,
        }

    return await asyncio.to_thread(_do)


# ── Status + history ──────────────────────────────────────────────────────


# In-memory cache of the last check, per channel. Cleared on config change.
# We don't persist this; a process restart drops it, which is fine - it just
# means the first /status after restart is a freshly-rendered local snapshot.
_last_check_cache: dict[str, dict[str, Any]] = {}
# When each cached check was made (time.monotonic()).
_last_check_time: dict[str, float] = {}


def _remember_check(channel: str, result: dict[str, Any]) -> None:
    _last_check_cache[channel] = result
    _last_check_time[channel] = time.monotonic()


def _forget_checks() -> None:
    _last_check_cache.clear()
    _last_check_time.clear()


def _recent_check(channel: str) -> dict[str, Any] | None:
    """The last check of ``channel``, or None when there is none or it is
    older than ``_CHECK_MAX_AGE_SECONDS`` (a check with no recorded time
    counts as too old)."""
    result = _last_check_cache.get(channel)
    made = _last_check_time.get(channel)
    if result is None or made is None or time.monotonic() - made > _CHECK_MAX_AGE_SECONDS:
        return None
    return result


def _local_version_payload() -> dict[str, Any]:
    return {
        "version": APP_VERSION,
        "git_sha": APP_GIT_SHA or None,
    }


@router.get("/api/admin/updates/status")
async def get_status() -> dict[str, Any]:
    cfg = await _load_config()
    return {
        "current": _local_version_payload(),
        "channel": cfg["channel"],
        "repo": cfg["repo"],
        "last_check": _recent_check(cfg["channel"]),
    }


@router.get("/api/admin/updates/config")
async def get_config() -> dict[str, Any]:
    return await _load_config()


@router.put("/api/admin/updates/config")
async def update_config(body: dict[str, Any], request: Request) -> dict[str, Any]:
    new_cfg = _sanitize_config(body)
    await db.set_auth_setting(_SETTING_KEY, new_cfg)
    # Different channel/repo means previous check result is meaningless.
    _forget_checks()
    session = _get_session(request)
    await _audit(
        "admin_updates",
        "config.updated",
        user=session["user"] if session else "",
        detail=f"channel={new_cfg['channel']} repo={new_cfg['repo']} image_repo={new_cfg['image_repo']}",
        correlation_id=_corr_id(request),
    )
    return new_cfg


@router.post("/api/admin/updates/check")
async def check_for_updates(request: Request) -> dict[str, Any]:
    cfg = await _load_config()
    channel = cfg["channel"]

    if channel == "disabled":
        result: dict[str, Any] = {
            "ok": True,
            "is_newer": False,
            "latest_version": APP_VERSION,
            "release_notes": "Update check disabled for this instance.",
        }
    elif channel == "release":
        result = await _check_release_channel(cfg)
    elif channel == "edge":
        result = await _check_edge_channel(cfg)
    elif channel == "git":
        result = await _check_git_channel(cfg)
    else:
        # _sanitize_config blocks anything else from being stored, but guard
        # against a stale row from an earlier schema.
        raise HTTPException(status_code=500, detail=f"unknown channel {channel!r}")

    result["channel"] = channel
    result["current"] = _local_version_payload()
    _remember_check(channel, result)

    session = _get_session(request)
    await _audit(
        "admin_updates",
        "check",
        user=session["user"] if session else "",
        detail=(
            f"channel={channel} ok={result.get('ok')} "
            f"newer={result.get('is_newer')} latest={result.get('latest_version', '')}"
        ),
        correlation_id=_corr_id(request),
    )
    return result


# ── Apply / rollback / progress ───────────────────────────────────────────

_REQUEST_FILE = "request.json"
_INPROGRESS_FILE = "request.inprogress.json"
_RESULT_FILE = "result.json"
_LOG_FILE = "upgrade.log"
_ROLLBACK_FILE = "rollback.json"
_AGENT_MARKER = ".agent-installed"

_LOG_TAIL_LINES = 200
_LOG_TAIL_BYTES = 64 * 1024

# Serializes the busy check + write so two concurrent clicks cannot both
# queue a request (the host updater handles one at a time).
_apply_lock = asyncio.Lock()


def _updates_dir() -> Path:
    return Path(os.environ.get("PLEXUS_UPDATES_DIR", "/app/state/updates"))


def _status_dir() -> Path:
    return Path(os.environ.get("PLEXUS_UPDATE_STATUS_DIR", "/app/state/update-status"))


def _status_file(d: Path, name: str) -> Path:
    """A status file in the status dir, or its pre-split copy in ``d``."""
    path = _status_dir() / name
    if path.exists():
        return path
    return d / name


def _read_json(path: Path) -> dict[str, Any] | None:
    """Read a JSON object; None when missing, unreadable, or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return data if isinstance(data, dict) else None


def _read_log_tail(path: Path) -> str:
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            start = max(0, size - _LOG_TAIL_BYTES)
            fh.seek(start)
            raw = fh.read(_LOG_TAIL_BYTES)
    except OSError:
        return ""
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if start > 0 and lines:
        # The byte cap cut into the first line; drop the partial line.
        lines = lines[1:]
    return "\n".join(lines[-_LOG_TAIL_LINES:])


# The steps of a run. deploy/upgrade.sh writes "[time] STAGES: a b c" once
# (the steps of this run, in order) and "[time] STAGE: a" when a step
# starts; "STAGE: rollback" says that a failed upgrade is being undone. The
# log also holds the output of docker and of the new container, so only
# these names are taken from it and the page shows its own text for each.
_STAGE_KEYS = frozenset({"snapshot", "download", "host_files", "build", "restart", "health", "restore"})
_STAGE_ROLLBACK = "rollback"
_STAGE_LINE_RE = re.compile(rb"^\[[^\]\r\n]{1,40}\] (STAGES|STAGE): ([a-z_ ]{1,120})\r?$", re.MULTILINE)
# Read from each end of the log: the first markers are at its start, the
# last at its end, and a local image build in between can be long.
_STAGE_SCAN_BYTES = 1024 * 1024


def _read_stage(path: Path) -> dict[str, Any] | None:
    """The steps of the run the log belongs to and the one it is at, or
    None when the log has no plan (an upgrade.sh without markers)."""
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(0)
            raw = fh.read(_STAGE_SCAN_BYTES)
            if size > _STAGE_SCAN_BYTES:
                fh.seek(max(_STAGE_SCAN_BYTES, size - _STAGE_SCAN_BYTES))
                raw += b"\n" + fh.read(_STAGE_SCAN_BYTES)
    except OSError:
        return None
    steps: list[str] = []
    current: str | None = None
    rolling_back = False
    for kind, value in _STAGE_LINE_RE.findall(raw):
        names = value.decode("ascii").split()
        if kind == b"STAGES":
            if not steps:
                steps = list(dict.fromkeys(name for name in names if name in _STAGE_KEYS))
        elif names == [_STAGE_ROLLBACK]:
            rolling_back = True
        elif len(names) == 1 and names[0] in steps and not rolling_back:
            current = names[0]
    if not steps:
        return None
    return {"steps": steps, "current": current, "rolling_back": rolling_back}


def _empty_progress() -> dict[str, Any]:
    return {
        "agent_installed": False,
        "pending": None,
        "in_progress": None,
        "result": None,
        "stage": None,
        "log_tail": "",
        "rollback_available": False,
        "rollback": None,
    }


def _read_progress(d: Path) -> dict[str, Any]:
    rollback = _read_json(_status_file(d, _ROLLBACK_FILE))
    pending = _read_json(d / _REQUEST_FILE)
    return {
        "agent_installed": _status_file(d, _AGENT_MARKER).is_file(),
        "pending": pending,
        "in_progress": _read_json(_status_file(d, _INPROGRESS_FILE)),
        "result": _read_json(_status_file(d, _RESULT_FILE)),
        # The updater empties the log when it starts a request: until then
        # the log is the one of the run before.
        "stage": None if pending else _read_stage(_status_file(d, _LOG_FILE)),
        "log_tail": _read_log_tail(_status_file(d, _LOG_FILE)),
        "rollback_available": bool(rollback and rollback.get("available") is True),
        "rollback": rollback,
    }


def _busy_reason(d: Path) -> str | None:
    if (d / _REQUEST_FILE).exists():
        return "An update request is already queued"
    if _status_file(d, _INPROGRESS_FILE).exists():
        return "An update is already in progress"
    result = _read_json(_status_file(d, _RESULT_FILE))
    if result and result.get("status") == "running":
        return "An update is already in progress"
    return None


_NOTICE_VERSION_RE = re.compile(r"^[A-Za-z0-9._+-]{1,64}$")
# The updater's service stops a run after an hour (TimeoutStartSec). A
# request older than this is one a reboot interrupted: Settings > System
# still shows it, but it is no reason to tell every user about a restart.
_NOTICE_MAX_AGE_SECONDS = 2 * 3600


def read_update_notice() -> dict[str, Any] | None:
    """What every signed-in user is told about a queued or running update
    (``/api/version``): that there is one, whether it is a rollback, and
    the version it installs. None when there is none."""
    d = _updates_dir()
    try:
        if _busy_reason(d) is None:
            return None
        req = _read_json(d / _REQUEST_FILE) or _read_json(_status_file(d, _INPROGRESS_FILE))
        if req is None:
            result = _read_json(_status_file(d, _RESULT_FILE)) or {}
            req = result.get("request")
    except OSError:
        return None
    if not isinstance(req, dict):
        req = {}
    try:
        requested = datetime.fromisoformat(str(req.get("requested_at") or ""))
        if requested.tzinfo is None:
            requested = requested.replace(tzinfo=UTC)
        if (datetime.now(UTC) - requested).total_seconds() > _NOTICE_MAX_AGE_SECONDS:
            return None
    except ValueError:
        pass
    if req.get("action") == "rollback":
        return {"action": "rollback", "target_version": None}
    target = req.get("target_version")
    named = isinstance(target, str) and _NOTICE_VERSION_RE.match(target) is not None
    return {"action": "upgrade", "target_version": target if named else None}


def _write_request(d: Path, req: dict[str, Any]) -> None:
    # Write-then-rename so the host's PathExists watcher never sees a
    # half-written request.json.
    tmp = d / f".{_REQUEST_FILE}.{req['id']}.tmp"
    tmp.write_text(json.dumps(req, indent=2), encoding="utf-8")
    os.replace(tmp, d / _REQUEST_FILE)


def _plan_for(cfg: dict[str, Any], channel: str, target: str) -> dict[str, Any]:
    """Map a channel + checked version to an upgrade.sh mode."""
    if channel == "release":
        return {"mode": "image", "image": f"{cfg['image_repo']}:{target}"}
    if channel == "edge":
        # The image of the commit the check reported, not the moving
        # ``edge`` tag: what is installed is what was offered, and the
        # rollback record names an image that stays the same.
        return {"mode": "image", "image": f"{cfg['image_repo']}:sha-{target}"}
    if channel == "git":
        return {"mode": "git", "ref": cfg["git_branch"]}
    raise HTTPException(status_code=409, detail=f"channel {channel!r} cannot apply updates")


async def _preflight(cfg: dict[str, Any]) -> Path:
    """Guards shared by apply + rollback. Returns the handoff directory."""
    if cfg["channel"] == "disabled":
        raise HTTPException(
            status_code=409,
            detail="Updates are disabled for this instance; choose a channel first",
        )
    d = _updates_dir()
    installed = await asyncio.to_thread(lambda: _status_file(d, _AGENT_MARKER).is_file())
    if not installed:
        raise HTTPException(
            status_code=409,
            detail="Host updater not installed - run deploy/bootstrap.sh on the server",
        )
    return d


async def _queue_request(d: Path, req: dict[str, Any], request: Request, action: str, detail: str) -> dict[str, Any]:
    async with _apply_lock:
        reason = await asyncio.to_thread(_busy_reason, d)
        if reason:
            raise HTTPException(status_code=409, detail=reason)
        try:
            await asyncio.to_thread(_write_request, d, req)
        except OSError as exc:
            LOGGER.error("admin_updates: cannot write update request: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="Could not write the update request") from None
    await _audit(
        "admin_updates",
        action,
        user=req["requested_by"],
        detail=detail,
        correlation_id=_corr_id(request),
    )
    return req


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@router.post("/api/admin/updates/apply", status_code=202)
async def apply_update(body: dict[str, Any], request: Request) -> dict[str, Any]:
    target = str(body.get("target", "")).strip()
    if not _TARGET_RE.match(target):
        raise HTTPException(status_code=400, detail="target must be a tag or commit SHA")

    cfg = await _load_config()
    d = await _preflight(cfg)
    channel = cfg["channel"]

    # Only the version the last check reported can be installed, so a
    # crafted request cannot point the host at an arbitrary ref. The check
    # must be recent: an old answer may name a version that is gone.
    last = _recent_check(channel)
    if last is None and channel in _last_check_cache:
        raise HTTPException(status_code=409, detail="The last update check is too old; check again")
    if not last or not last.get("ok"):
        raise HTTPException(status_code=409, detail="Run a successful update check first")
    if not last.get("is_newer"):
        raise HTTPException(status_code=409, detail="The last check found no newer version")
    if str(last.get("latest_version", "")) != target:
        raise HTTPException(
            status_code=409,
            detail="target does not match the version from the last check; check again",
        )

    req: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "action": "upgrade",
        **_plan_for(cfg, channel, target),
        "channel": channel,
        "target_version": target,
        "requested_by": _session_user(request),
        "requested_at": _now_iso(),
    }
    where = req.get("image") or f"ref={req.get('ref')}"
    return await _queue_request(d, req, request, "apply.requested", f"channel={channel} target={target} {where}")


@router.post("/api/admin/updates/rollback", status_code=202)
async def rollback_update(request: Request) -> dict[str, Any]:
    cfg = await _load_config()
    d = await _preflight(cfg)
    rollback = await asyncio.to_thread(lambda: _read_json(_status_file(d, _ROLLBACK_FILE)))
    if not rollback or rollback.get("available") is not True:
        raise HTTPException(status_code=409, detail="No rollback target recorded on the host")

    mode = rollback.get("mode")
    req: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "action": "rollback",
        "mode": mode if mode in ("image", "git") else "",
        "channel": cfg["channel"],
        "target_version": str(rollback.get("target") or ""),
        "requested_by": _session_user(request),
        "requested_at": _now_iso(),
    }
    return await _queue_request(d, req, request, "rollback.requested", f"target={req['target_version']}")


@router.get("/api/admin/updates/progress")
async def get_progress() -> dict[str, Any]:
    try:
        snap = await asyncio.to_thread(_read_progress, _updates_dir())
    except OSError:
        snap = _empty_progress()
    snap["current"] = _local_version_payload()
    return snap
