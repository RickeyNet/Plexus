"""
upgrades.py -- IOS-XE Staged Upgrade Tool

Campaign-based upgrade manager with per-device phase tracking,
image management, and real-time WebSocket streaming.

Ported from standalone iosxe_upgrade.py into the Plexus platform.

Object scope: images are a shared catalogue (changed by unrestricted callers
only). An account limited to selected inventory groups sees a campaign when
every device in it is a readable inventory host, and edits or runs it when
every device is writable; ad-hoc addresses and the prestage backup files
(named by hostname, not tied to a host) are kept from such accounts.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import math
import os
import re
import socket
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, NamedTuple, TypeGuard
from weakref import WeakValueDictionary

import routes.database as db
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

import netcontrol.routes.state as state
from netcontrol.account_rules import API_TOKEN_USER, UNKNOWN_USER, former_user_name
from netcontrol.design_change import (
    NEWLY_FAILED,
    DesignCheckRule,
    reasons as design_check_reasons,
    said as design_checks_said,
    stored_rule as design_rule,
)
from netcontrol.device_state import (
    AREAS,
    UPGRADE_STATE_RULE,
    StateRule,
    compare_states,
    judge,
    parse_state,
    without_peer,
)
from netcontrol.drivers import DriverCapabilityError, DriverInputError, get_driver
from netcontrol.drivers.base import (
    DEFAULT_IMAGE_PLATFORM,
    Driver,
    ImageUploadError,
    UpgradeAnswer,
    flash_free_bytes,
    image_file_driver,
    image_fits_device,
    registered_device_types,
    upgrade_image_platform,
    upgrade_refusal,
    upgrade_steps,
)
from netcontrol.drivers.cisco_ios import parse_ios_image_name
from netcontrol.drivers.cisco_xe import parse_stack_members
from netcontrol.drivers.show_commands import command_rejected
from netcontrol.drivers.show_version import classify_show_version_os, parse_show_version
from netcontrol.integrations.apc import upgrade as apc_upgrade
from netcontrol.integrations.software.versions import compare_versions, version_tokens
from netcontrol.managed_targets import (
    ADDRESS_AWAITING_CONFIRMATION,
    credential_is_shared,
    recorded_address_refusal,
    session_owns_credential,
)
from netcontrol.object_scope import (
    READ_ONLY_DETAIL,
    WRITE_SCOPE_DETAIL,
    ObjectScope,
    group_filter,
    refuse_scoped,
    request_scope,
    require_host_ids,
    require_model_write,
    scope_exempt,
    scoped,
    ws_scope,
)
from netcontrol.routes import change_checks
from netcontrol.routes.auth import _get_user_features
from netcontrol.routes.device_config import store_device_config
from netcontrol.routes.shared import (
    FILE_UPLOAD_OPENAPI,
    LIVE_STREAMS,
    _audit,
    _corr_id,
    _get_session,
    _read_device_configs,
    caller_is_admin,
    credential_session,
    device_login,
    limit_websocket,
    require_credential_access,
    require_owner_or_admin,
    resolve_state_root,
    service_credential,
    unattended_refusal,
    uploaded_file,
    verify_ws_session,
)
from netcontrol.routes.state_captures import capture_for_upgrade, compare_hosts
from netcontrol.scp_push import scp_put
from netcontrol.telemetry import configure_logging

try:
    from netmiko import ConnectHandler, file_transfer
    from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

    NETMIKO_AVAILABLE = True
except ImportError:
    NETMIKO_AVAILABLE = False

router = APIRouter()
ws_router = APIRouter()
LOGGER = configure_logging("plexus.upgrades")


async def _resolve_campaign_credential(
    cred_id,
    created_by,
    session: dict | None = None,
) -> dict:
    """Resolve the credential a campaign should run with.

    If the campaign has an explicit ``credential_id`` it's validated against
    the campaign's creator (with a live-session fallback for legacy campaigns,
    and ``allow_service`` since scheduled upgrades are unattended work). When
    no credential was set, fall back to the configured service/default
    credential, but only for a campaign an admin created (or the API token,
    which records the creator as ``unknown``). Anyone else's campaign must
    pass the same per-user check as an explicit credential, so a non-admin
    cannot point the service credential at addresses of their choosing.

    Raises HTTPException(400/403/404) on any failure.
    """
    if cred_id:
        created_by = (created_by or "").strip()
        if created_by and created_by.lower() != UNKNOWN_USER:
            return await require_credential_access(
                cred_id,
                submitter_username=created_by,
                allow_service=True,
            )
        return await require_credential_access(
            cred_id,
            session=session,
            allow_service=True,
        )

    cred = await service_credential()
    if not cred:
        # Legacy deployments that never set a service credential fall back to the
        # job-launch default. AUTH_CONFIG is a heterogeneous dict; the loader
        # coerces these ids to int.
        fallback_id = state.AUTH_CONFIG.get("default_credential_id")
        if not isinstance(fallback_id, int) or not fallback_id:
            raise HTTPException(
                400,
                "No credential set on the campaign and no service credential "
                "configured. Select a credential on the campaign, or choose the "
                "Service Credential in Settings > Authentication.",
            )
        cred = await db.get_credential_raw(fallback_id)
        if not cred:
            raise HTTPException(400, f"Configured default credential {fallback_id} no longer exists")

    # The fallback follows the creator's rights. An admin's (or the API
    # token's) campaign uses the Plexus service credential directly: it is
    # the system's own. Everything else goes through the per-user check an
    # explicit credential gets, so a default credential that is somebody's
    # personal one serves only its owner, admins included, and a non-admin
    # never gets the service credential.
    creator = (created_by or "").strip()
    creator_user = await db.get_user_by_username(creator) if creator else None
    creator_is_admin = bool(
        creator_user and creator_user.get("role") == "admin" and not unattended_refusal(creator_user)
    )
    if creator_is_admin and cred.get("is_service"):
        return cred
    try:
        if creator_user or (creator and creator.lower() != UNKNOWN_USER):
            return await require_credential_access(cred["id"], submitter_username=creator, allow_service=True)
        if session is not None:
            return await require_credential_access(cred["id"], session=session, allow_service=True)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        if creator_is_admin:
            raise HTTPException(
                403,
                "This campaign has no credential set, and the default credential "
                "in Settings belongs to another user. Select a credential on the "
                "campaign, or choose the Service Credential in Settings > Authentication.",
            ) from exc
        raise HTTPException(
            403,
            "This campaign has no credential set, and only a campaign an admin "
            "created may run with the Plexus service credential. Edit the "
            "campaign and select one of your own credentials.",
        ) from exc
    # Created by the API token (admin-equivalent) and run with no request,
    # e.g. a scheduled activate rehydrated after a restart.
    return cred


async def _scheduled_run_credential(options: dict, created_by, scheduled_by: str | None = None) -> dict:
    """The campaign's credential, resolved as a scheduled phase starts.

    Decided on the accounts and the credential as they are now, with no
    request session: the session of the request that scheduled the phase
    says nothing about the account by the time the phase runs. The run is
    for the campaign's creator; a campaign the API token created (recorded
    as ``unknown``) runs for the user who scheduled the phase
    (``scheduled_by``), or as the token's when the token scheduled it.

    Raises HTTPException like ``_resolve_campaign_credential``.
    """
    run_for = (created_by or "").strip()
    if not run_for or run_for.lower() == UNKNOWN_USER:
        run_for = (scheduled_by or "").strip() or run_for
    return await _resolve_campaign_credential(options.get("credential_id"), run_for)


async def _start_scheduled_phase(
    campaign_id: int,
    phase: str,
    devices: list[dict],
    image_map,
    options: dict,
    operation_id: int,
    *,
    created_by,
    scheduled_by: str | None = None,
    scheduled_by_id: int | None = None,
    started_message: str,
) -> None:
    """Run a phase whose scheduled time has come.

    The credential is resolved now, not when the phase was scheduled
    (``_scheduled_run_credential``), and its values are decrypted only now.
    When the account the campaign runs for has been disabled or deleted, has
    lost the admin role a service credential needs, or no longer owns the
    credential, the phase is recorded as failed with the reason and no
    device is contacted. A scheduled run is deferred use of the credential
    (``_run_phase``).

    Who the run is for is read now as well. ``created_by`` and
    ``scheduled_by`` are names held in memory since the phase was scheduled,
    and a name can pass to another account in that time: the campaign's
    stored owner is used when the campaign still exists, and the scheduling
    user is looked up by ``scheduled_by_id``.
    """
    campaign = await db.get_upgrade_campaign(campaign_id)
    if campaign is not None:
        created_by = campaign.get("created_by")
    if scheduled_by and scheduled_by_id is not None:
        scheduler = await db.get_user_by_id(int(scheduled_by_id))
        scheduled_by = scheduler["username"] if scheduler else former_user_name(scheduled_by, scheduled_by_id)
    try:
        cred = await _scheduled_run_credential(options, created_by, scheduled_by)
    except HTTPException as exc:
        LOGGER.warning("Scheduled %s of campaign %s not started: %s", phase, campaign_id, exc.detail)
        await _audit(
            "upgrades",
            "phase_execute_refused",
            user=str(created_by or scheduled_by or UNKNOWN_USER),
            detail=f"Scheduled {phase} on campaign {campaign_id} not started: {exc.detail}",
        )
        await _mark_upgrade_operation_failed(
            campaign_id,
            operation_id,
            phase,
            f"Scheduled {phase} did not run: the campaign's credential can no longer be used "
            f"({exc.detail}). No device was contacted. Check the campaign's credential and reschedule.",
        )
        return
    await db.update_upgrade_campaign(campaign_id, status=f"running_{phase}", scheduled_at=None)
    await db.update_upgrade_operation(operation_id, status="running", started_at=_utc_now_iso())
    await _emit(campaign_id, None, "info", started_message)
    await _run_phase(
        campaign_id,
        phase,
        devices,
        device_login(cred),
        image_map,
        options,
        operation_id=operation_id,
        credential_row=cred,
        deferred=True,
    )


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _resolve_software_images_dir() -> str:
    override = os.getenv("PLEXUS_SOFTWARE_IMAGES_DIR", "").strip()
    if override:
        return override
    state_root = resolve_state_root()
    if state_root:
        return os.path.join(state_root, "software_images")
    return os.path.join(_REPO_ROOT, "software_images")


SOFTWARE_IMAGES_DIR = _resolve_software_images_dir()

BACKUPS_DIR = os.path.join(
    _REPO_ROOT,
    "backups",
    "upgrades",
)

# Stored filenames must stay safe for IOS-XE CLI interpolation (_SAFE_IMAGE_NAME_RE).
_UPLOAD_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")


def _software_images_root() -> str:
    return os.path.realpath(SOFTWARE_IMAGES_DIR)


def _image_file_path(filename: str) -> str:
    """Resolve a stored image filename to an absolute path under SOFTWARE_IMAGES_DIR."""
    safe_name = os.path.basename(filename)
    root = _software_images_root()
    fpath = os.path.realpath(os.path.join(SOFTWARE_IMAGES_DIR, safe_name))
    prefix = root if root.endswith(os.sep) else root + os.sep
    if fpath != root and not fpath.startswith(prefix):
        raise HTTPException(400, "Invalid image filename")
    return fpath


def _candidate_image_dirs() -> list[str]:
    """Directories that may hold stored images, primary (SOFTWARE_IMAGES_DIR) first.

    The image directory resolution gained an env-driven state-root location
    (PLEXUS_STATE_DIR / APP_SESSION_KEY_FILE), so deployments that set a state
    dir now read from <state>/software_images while images uploaded under the
    older scheme still live in <repo_root>/software_images. Reads search every
    candidate so a file in the legacy location is still found.
    """
    dirs = [SOFTWARE_IMAGES_DIR, os.path.join(_REPO_ROOT, "software_images")]
    seen: set[str] = set()
    ordered: list[str] = []
    for d in dirs:
        key = os.path.realpath(d)
        if key not in seen:
            seen.add(key)
            ordered.append(d)
    return ordered


def _safe_path_in(directory: str, filename: str) -> str | None:
    """The path of the file named filename directly under directory, or None
    when it would not be inside that directory."""
    safe_name = os.path.basename(filename)
    root = os.path.realpath(directory)
    fpath = os.path.realpath(os.path.join(directory, safe_name))
    prefix = root if root.endswith(os.sep) else root + os.sep
    if not fpath.startswith(prefix):
        return None
    return fpath


def _find_existing_image_path(filename: str) -> str | None:
    """Return the first candidate directory that actually holds filename, else None."""
    for directory in _candidate_image_dirs():
        fpath = _safe_path_in(directory, filename)
        if fpath and os.path.isfile(fpath):
            return fpath
    return None


def _local_image_path(filename: str) -> str | None:
    """Path of the stored image on this server: primary location, else a legacy one.

    Raises HTTPException for an unsafe filename; returns None when no
    candidate directory holds the file.
    """
    image_path = _image_file_path(filename)
    if os.path.isfile(image_path):
        return image_path
    return _find_existing_image_path(filename)


def _ensure_software_images_dir() -> None:
    os.makedirs(SOFTWARE_IMAGES_DIR, exist_ok=True)


def _storage_unavailable_detail(action: str = "store") -> str:
    return (
        f"Unable to {action} image files at {SOFTWARE_IMAGES_DIR}. "
        "Check disk space and directory permissions. "
        "On Docker deployments, run: sudo chown -R 1000:1000 ./software_images "
        "then restart the plexus container."
    )


def _verify_software_images_writable() -> None:
    """Raise OSError when the image directory cannot be written."""
    _ensure_software_images_dir()
    probe = os.path.join(SOFTWARE_IMAGES_DIR, ".write_probe")
    with open(probe, "wb") as f:
        f.write(b"")
    os.remove(probe)


# Validation patterns for values interpolated into device CLI commands
_SAFE_IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9._\-]+$")
_SAFE_DEST_PATH_RE = re.compile(r"^[a-z]+[0-9]*:/?$")  # flash: bootflash:/ slot0: etc.


def _validate_cli_inputs(image_name: str, dest_path: str) -> str | None:
    """Return an error message if image_name or dest_path contain unsafe characters.

    These values are interpolated into device CLI commands (dir, verify /md5,
    install add) so they must be restricted to safe characters to prevent
    command injection via Netmiko.
    """
    if not _SAFE_IMAGE_NAME_RE.match(image_name):
        return f"Image name contains invalid characters: {image_name!r}"
    if not _SAFE_DEST_PATH_RE.match(dest_path):
        return f"Destination path contains invalid characters: {dest_path!r}"
    return None


def init_upgrades():
    """Called by app.py at start: make the software images folder."""
    try:
        _ensure_software_images_dir()
    except OSError:
        LOGGER.warning(
            "Software images directory is not available: %s",
            SOFTWARE_IMAGES_DIR,
            exc_info=True,
        )


def _token_requester(operation: dict | None) -> str | None:
    """The server API token's name when the token asked for ``operation``
    (a stored scheduled phase), else None. The row holds a name, not an
    account: only the token's reserved name cannot have passed to another
    account since, so a user's name is never taken from it."""
    if operation and operation.get("requested_by") == API_TOKEN_USER:
        return API_TOKEN_USER
    return None


async def _recover_interrupted_commits() -> None:
    """At start-up: a device left ``committing`` by a stopped server waits
    for Commit again. Nothing is read from the switch here; the next
    Commit's first check finds out whether the commit went through."""
    try:
        rows = await db.reset_interrupted_upgrade_commits()
    except Exception:
        LOGGER.exception("upgrades: could not reset interrupted commits")
        return
    for row in rows:
        await _emit(
            row["campaign_id"],
            row["id"],
            "warn",
            "Commit interrupted by a restart of Plexus; check the install state. The next Commit reads it first",
            host=row.get("ip_address") or "",
        )


async def _warn_interrupted_boot_changes() -> None:
    """At start-up: a device whose Activate was cut off may boot the new image
    at any reload. Nothing is sent to it; the log says once how to point back,
    or to run Verify when the reload had been sent."""
    try:
        rows = await db.get_interrupted_boot_changes()
    except Exception:
        LOGGER.exception("upgrades: could not look for interrupted boot changes")
        return
    for row in rows:
        try:
            driver = get_driver(await _resolve_device_type(row))
            if not driver.implements("upgrade_boot_image_commands"):
                continue
            commands = _point_back_commands(driver, row["previous_image"])
            setting = _boot_setting(driver)
            look = "" if _has_backup_slot(driver) else f"Check status shows what {setting} names, and "
            image = os.path.basename(row.get("target_image") or "") or "the new image"
            if row.get("restart_note") == "reload_sent":
                message = (
                    "Activate was cut off by a restart of Plexus after the reload was sent: the switch may still "
                    f"be restarting into {image}. Run Verify when it answers"
                )
            else:
                message = (
                    f"Activate was cut off by a restart of Plexus: {setting} may name {image}, so a reload "
                    f"could boot it. The image before was {row['previous_image']}; to point back: "
                    f"{', '.join(commands)}. {look}Activate can be run again"
                )
            await _emit(row["campaign_id"], row["id"], "warn", message, host=row.get("ip_address") or "")
            await db.update_upgrade_device(row["id"], restart_note="told")
        except Exception as exc:
            LOGGER.warning("upgrades: device %s not told of its boot setting: %s", row["id"], type(exc).__name__)


async def rehydrate_scheduled_upgrades():
    """Re-create asyncio tasks for scheduled campaigns after a server restart.

    Queries for any campaign with status='scheduled_activate' and a persisted
    scheduled_at time.  If scheduled_at is still in the future the task sleeps
    until that time; if it has already passed the campaign is marked missed so
    the operator can reschedule instead of triggering an out-of-window reload.
    Devices held for Commit need nothing: their state and the auto-abort
    deadline are stored. A Commit cut off by the restart waits again
    (``_recover_interrupted_commits``). An Activate cut off on a switch whose
    boot setting it may have changed is named in the device log.
    """
    await _recover_interrupted_commits()
    await _warn_interrupted_boot_changes()
    try:
        campaigns = await db.get_all_upgrade_campaigns()
    except Exception:
        LOGGER.exception("rehydrate_scheduled_upgrades: failed to query campaigns")
        return

    for campaign in campaigns:
        if campaign.get("status") != "scheduled_activate":
            continue
        scheduled_at_raw = campaign.get("scheduled_at")
        if not scheduled_at_raw:
            # No persisted time - mark failed so operator knows to reschedule
            LOGGER.warning(
                "Campaign %s is scheduled_activate but has no scheduled_at; marking failed",
                campaign["id"],
            )
            try:
                await db.update_upgrade_campaign(campaign["id"], status="activate_failed")
                op = await db.get_latest_upgrade_operation(
                    campaign["id"], phase="activate", statuses=("scheduled", "running")
                )
                if op:
                    await db.update_upgrade_operation(
                        op["id"],
                        status="activate_failed",
                        completed_at=_utc_now_iso(),
                        error_message="Scheduled activate had no persisted run time; reschedule required.",
                    )
            except Exception as exc:
                LOGGER.warning("Failed to record activate_failed for campaign %s: %s", campaign["id"], exc)
            continue

        try:
            scheduled_at_utc = datetime.fromisoformat(scheduled_at_raw)
            if scheduled_at_utc.tzinfo is None:
                scheduled_at_utc = scheduled_at_utc.replace(tzinfo=UTC)
            else:
                scheduled_at_utc = scheduled_at_utc.astimezone(UTC)
        except ValueError:
            LOGGER.warning(
                "Campaign %s has unparseable scheduled_at %r; marking failed",
                campaign["id"],
                scheduled_at_raw,
            )
            try:
                await db.update_upgrade_campaign(campaign["id"], status="activate_failed")
            except Exception as exc:
                LOGGER.warning("Failed to record activate_failed for campaign %s: %s", campaign["id"], exc)
            continue

        campaign_id = campaign["id"]
        if campaign_id in _running_campaigns:
            continue  # already running (shouldn't happen on startup)

        # Check the credential and load the devices
        try:
            options = json.loads(campaign["options"]) if isinstance(campaign["options"], str) else campaign["options"]
            # Rehydrating a scheduled activate after restart: an early check
            # against the campaign creator (no live session here), falling
            # back to the configured service credential when the campaign has
            # none set. The credential the run signs in with is resolved again
            # when the time comes (_start_scheduled_phase). A phase the API
            # token scheduled runs as the token's, as before the restart.
            scheduled_by = _token_requester(
                await db.get_latest_upgrade_operation(campaign_id, phase="activate", statuses=("scheduled", "running"))
            )
            await _scheduled_run_credential(options, campaign.get("created_by"), scheduled_by)
            devices = await db.get_upgrade_devices(campaign_id)
            image_map_raw = (
                json.loads(campaign["image_map"]) if isinstance(campaign["image_map"], str) else campaign["image_map"]
            )
            image_map = sorted(image_map_raw.items(), key=lambda x: len(x[0]), reverse=True)
        except Exception:
            LOGGER.exception("Campaign %s rehydration failed resolving credentials/devices", campaign_id)
            try:
                await db.update_upgrade_campaign(campaign_id, status="activate_failed")
                op = await db.get_latest_upgrade_operation(
                    campaign_id, phase="activate", statuses=("scheduled", "running")
                )
                if op:
                    await db.update_upgrade_operation(
                        op["id"],
                        status="activate_failed",
                        completed_at=_utc_now_iso(),
                        error_message=(
                            "Scheduled activate could not be rehydrated; check credentials/devices and reschedule."
                        ),
                    )
            except Exception as exc:
                LOGGER.warning("Failed to record rehydration failure for campaign %s: %s", campaign_id, exc)
            continue

        # If the scheduled window has already passed, do not run automatically -
        # require the operator to reschedule to avoid an unintended out-of-window reload.
        if scheduled_at_utc <= datetime.now(UTC):
            LOGGER.warning(
                "Campaign %s scheduled_at %s has already passed; marking missed so operator can reschedule",
                campaign_id,
                scheduled_at_utc.isoformat(),
            )
            try:
                await db.update_upgrade_campaign(
                    campaign_id,
                    status="activate_missed",
                    scheduled_at=None,
                )
                op = await db.get_latest_upgrade_operation(
                    campaign_id, phase="activate", statuses=("scheduled", "running")
                )
                if op:
                    await db.update_upgrade_operation(
                        op["id"],
                        status="activate_missed",
                        scheduled_at=scheduled_at_utc.isoformat(),
                        completed_at=_utc_now_iso(),
                        error_message=(
                            "Scheduled activate window was missed due to a server restart; reschedule required."
                        ),
                    )
                await _emit(
                    campaign_id,
                    None,
                    "warn",
                    f"Scheduled activate window ({scheduled_at_utc.isoformat()}) was missed due to a server restart. "
                    "Please reschedule the activate phase.",
                )
            except Exception as exc:
                LOGGER.warning("Failed to record missed activate window for campaign %s: %s", campaign_id, exc)
            continue

        LOGGER.info(
            "Rehydrating scheduled activate for campaign %s (scheduled_at=%s)",
            campaign_id,
            scheduled_at_utc.isoformat(),
        )
        op = await db.get_latest_upgrade_operation(campaign_id, phase="activate", statuses=("scheduled", "running"))
        if op:
            operation_id = op["id"]
        else:
            operation_id = await db.create_upgrade_operation(
                campaign_id,
                "activate",
                "scheduled",
                device_count=len(devices),
                scheduled_at=scheduled_at_utc.isoformat(),
            )

        async def _run_rehydrated(
            _cid=campaign_id,
            _sat=scheduled_at_utc,
            _devs=devices,
            _imap=image_map,
            _opts=options,
            _opid=operation_id,
            _created_by=campaign.get("created_by"),
            _scheduled_by=scheduled_by,
        ):
            try:
                delay_seconds = (_sat - datetime.now(UTC)).total_seconds()
                if delay_seconds > 0:
                    await _emit(
                        _cid,
                        None,
                        "info",
                        f"Resuming scheduled activate (rehydrated after restart); fires at {_sat.isoformat()}",
                    )
                    await asyncio.sleep(delay_seconds)
                await _start_scheduled_phase(
                    _cid,
                    "activate",
                    _devs,
                    _imap,
                    _opts,
                    _opid,
                    created_by=_created_by,
                    scheduled_by=_scheduled_by,
                    started_message="Starting activate phase now",
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Scheduled activate failed for campaign %s", _cid)
                await _mark_upgrade_operation_failed(
                    _cid,
                    _opid,
                    "activate",
                    "Scheduled activate failed before completion; check backend logs.",
                )

        task = asyncio.create_task(_run_rehydrated())
        _running_campaigns[campaign_id] = task
        _running_campaign_operations[campaign_id] = operation_id

        def _on_done(t, _cid=campaign_id):
            _running_campaigns.pop(_cid, None)
            _running_campaign_operations.pop(_cid, None)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    LOGGER.error("Scheduled activate task crashed for campaign %s", _cid, exc_info=exc)

        task.add_done_callback(_on_done)


class ImageUpdate(BaseModel):
    model_pattern: str = ""
    version: str = ""
    # Left out, null or empty keeps the stored platform.
    platform: str | None = None
    notes: str = ""


class CampaignCreate(BaseModel):
    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)
    # image_map keys are model/version patterns and values are image filenames;
    # bound the entry count so a create call can't carry an unbounded dict.
    image_map: dict = Field(default_factory=dict, max_length=1000)
    options: dict = Field(default_factory=dict, max_length=200)
    host_ids: list[int] = Field(default_factory=list, max_length=100000)
    ad_hoc_ips: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=100000)
    # Optional: when omitted the campaign runs with the configured service
    # credential (the system account used for unattended work), which only
    # an admin's campaign may do (_resolve_campaign_credential).
    credential_id: int | None = None


class CampaignUpdate(BaseModel):
    name: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)
    image_map: dict = Field(default_factory=dict, max_length=1000)
    options: dict = Field(default_factory=dict, max_length=200)
    host_ids: list[int] = Field(default_factory=list, max_length=100000)
    ad_hoc_ips: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=100000)
    credential_id: int | None = None


class CampaignPhaseRequest(BaseModel):
    # "prestage", "transfer", "activate", "verify", "verify_prestage" (check
    # status), "cpld" (Firmware (CPLD)) or "epld" (Upgrade EPLD). The last two
    # come after Verify and run now only.
    phase: str
    device_ids: list[int] = []  # empty = all devices in campaign
    scheduled_at: datetime | None = None  # optional future UTC/offset datetime (activate only)
    # Verify only: accepts a failed state comparison on the listed devices
    # (``_state_override_open``); checked again after trimming.
    override_reason: str | None = Field(default=None, max_length=2000)


class CampaignDeviceCancelRequest(BaseModel):
    device_ids: list[int]
    phase: str | None = None


class CampaignCommitRequest(BaseModel):
    # Empty: every device of the campaign that waits for Commit.
    device_ids: list[int] = Field(default_factory=list, max_length=500)
    # Commits over a failed state comparison; checked again after trimming.
    override_reason: str | None = Field(default=None, max_length=2000)


# ── Module-level state ───────────────────────────────────────────────────────

_campaign_sockets: dict[int, list[WebSocket]] = {}
_campaign_sockets_lock = asyncio.Lock()
_running_campaigns: dict[int, asyncio.Task] = {}
_running_campaign_operations: dict[int, int] = {}

_SUPPORTED_PHASES = ("prestage", "transfer", "activate", "verify", "verify_prestage", "cpld", "epld", "commit")
_PHASE_STATUS_KEY = {
    "prestage": "prestage_status",
    "transfer": "transfer_status",
    "activate": "activate_status",
    "verify": "verify_status",
    # "Check status" (phase key kept as verify_prestage for stored history):
    # a read-only check whose verdict lands in the transfer column, or in
    # every column when the device already runs the target version.
    "verify_prestage": "transfer_status",
    "cpld": "cpld_status",
    "epld": "epld_status",
    # Commit of a device held by Activate (``commit_devices``): its verdict
    # is the verify column.
    "commit": "verify_status",
}
_PHASE_LABEL = {
    "prestage": "Prestage",
    "transfer": "Transfer",
    "activate": "Activate",
    "verify": "Verify",
    "verify_prestage": "Check Status",
    "cpld": "Firmware (CPLD)",
    "epld": "Upgrade EPLD",
    "commit": "Commit",
}
# A device Activate held before ``install commit``: ``awaiting_commit``
# until Commit claims it (``committing``). Only Commit and Check status run
# on it; Cancel lets the switch roll back.
_HELD_PHASES = ("awaiting_commit", "committing")
_HOLD_SAFE_PHASES = ("commit", "verify_prestage")
_WAITING_FOR_COMMIT = "This device is waiting for Commit; use Commit"


def _phase_status_key(phase: str) -> str:
    return _PHASE_STATUS_KEY.get(phase, f"{phase}_status")


def _phase_label(phase: str) -> str:
    return _PHASE_LABEL.get(phase, phase.replace("_", " ").title())


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _hold_before_commit(options: dict | None) -> bool:
    """Whether Activate stops before ``install commit`` and waits for
    Commit: the one reader of the option. A campaign saved before the
    option existed with 'Verify upgrade after reboot' (``verify_upgrade``)
    off is held: Plexus did not commit it by itself then and does not now,
    though it is verified."""
    options = options or {}
    if "hold_before_commit" in options:
        return bool(options["hold_before_commit"])
    return options.get("verify_upgrade") is False


def _saved_without_verify(options: dict | None) -> bool:
    """A campaign stored with the retired 'Verify upgrade after reboot' off."""
    options = options or {}
    return "hold_before_commit" not in options and options.get("verify_upgrade") is False


def _normalise_options(options: dict) -> dict:
    """Campaign options as they are stored: ``hold_before_commit`` written
    by ``_hold_before_commit`` and the retired ``verify_upgrade`` dropped,
    so an older caller that still sends it keeps its meaning. A
    ``state_rule`` must be one ``StateRule`` accepts, ``design_checks`` one
    ``DesignCheckRule`` accepts, and ``epld_image_map`` name a file for each
    model pattern (400 otherwise)."""
    epld_images = options.get("epld_image_map")
    if epld_images is not None and not (
        isinstance(epld_images, dict)
        and len(epld_images) <= 1000
        and all(pattern.strip() and isinstance(name, str) and name for pattern, name in epld_images.items())
    ):
        raise HTTPException(400, "Invalid epld_image_map: it maps model patterns to EPLD image names")
    if options.get("state_rule") is not None:
        try:
            StateRule.model_validate(options["state_rule"])
        except ValueError as exc:
            raise HTTPException(400, f"Invalid state_rule: {exc}") from exc
    if options.get("design_checks") is not None:
        try:
            DesignCheckRule.model_validate(options["design_checks"])
        except ValueError as exc:
            raise HTTPException(400, f"Invalid design_checks: {exc}") from exc
    stored = {k: v for k, v in options.items() if k != "verify_upgrade"}
    stored["hold_before_commit"] = _hold_before_commit(options)
    return stored


def _install_commit_output_failed(output: str | None) -> bool:
    if not output:
        return False
    text = output.lower()
    failure_markers = (
        "not responding or is otherwise unavailable",
        "failed",
        "failure",
        "error",
        "rollback",
        "aborted",
    )
    return any(marker in text for marker in failure_markers)


async def _mark_upgrade_operation_failed(
    campaign_id: int,
    operation_id: int | None,
    phase: str,
    message: str,
) -> None:
    await db.update_upgrade_campaign(
        campaign_id,
        status=f"{phase}_failed",
        scheduled_at=None,
    )
    if operation_id is not None:
        await db.update_upgrade_operation(
            operation_id,
            status=f"{phase}_failed",
            completed_at=_utc_now_iso(),
            error_message=message,
        )
    await _emit(campaign_id, None, "error", message)


# ── Helper: broadcast event to WebSocket subscribers ─────────────────────────


async def _broadcast_upgrade_event(campaign_id: int, event: dict):
    """Send event to all connected WebSocket clients for a campaign.

    Serialized once and fanned out concurrently, so one slow viewer only
    delays itself (bounded by the per-socket timeout), not the other
    subscribers or the device workflow emitting the event.
    """
    async with _campaign_sockets_lock:
        sockets = list(_campaign_sockets.get(campaign_id, []))
    if not sockets:
        return
    text = json.dumps(event)

    async def _send(ws):
        try:
            await asyncio.wait_for(ws.send_text(text), timeout=5)
            return None
        except Exception:
            LOGGER.debug("upgrade broadcast: dropping dead WS for campaign %s", campaign_id)
            return ws

    results = await asyncio.gather(*(_send(ws) for ws in sockets))
    dead = [ws for ws in results if ws is not None]
    if dead:
        async with _campaign_sockets_lock:
            for ws in dead:
                try:
                    _campaign_sockets[campaign_id].remove(ws)
                except (ValueError, KeyError) as exc:
                    LOGGER.debug("upgrade broadcast: dead WS already removed for campaign %s: %s", campaign_id, exc)


# ── Buffered event persistence ────────────────────────────────────────────────
#
# Eight concurrent device workflows each emit hundreds of log lines per
# phase; persisting one transaction per line gated device progress on the
# global writer lock. Events queue here and a single writer task flushes
# them with executemany on a size/time trigger.

_UPGRADE_EVENT_BATCH_SIZE = 50
_UPGRADE_EVENT_FLUSH_SECONDS = 0.1
_upgrade_event_queue: asyncio.Queue = asyncio.Queue()
_upgrade_event_writer_task: asyncio.Task | None = None


async def _upgrade_event_writer_loop() -> None:
    while True:
        batch = [await _upgrade_event_queue.get()]
        while len(batch) < _UPGRADE_EVENT_BATCH_SIZE:
            try:
                batch.append(await asyncio.wait_for(_upgrade_event_queue.get(), timeout=_UPGRADE_EVENT_FLUSH_SECONDS))
            except TimeoutError:
                break
        try:
            await db.add_upgrade_events(batch)
        except Exception as exc:
            LOGGER.warning(
                "upgrade events: batch write failed (%s); retrying once for %d events",
                type(exc).__name__,
                len(batch),
            )
            try:
                await asyncio.sleep(0.5)
                await db.add_upgrade_events(batch)
            except Exception:
                LOGGER.exception("upgrade events: dropping %d events after retry", len(batch))


def _enqueue_upgrade_event(campaign_id: int, device_id: int | None, level: str, message: str, host: str) -> None:
    global _upgrade_event_writer_task
    if _upgrade_event_writer_task is None or _upgrade_event_writer_task.done():
        _upgrade_event_writer_task = asyncio.create_task(_upgrade_event_writer_loop())
    _upgrade_event_queue.put_nowait((campaign_id, device_id, level, message, host))


async def _emit(campaign_id: int, device_id: int | None, level: str, message: str, host: str = ""):
    """Queue event for batched persistence and broadcast to WebSocket clients."""
    _enqueue_upgrade_event(campaign_id, device_id, level, message, host)
    event = {
        "type": "upgrade_event",
        "campaign_id": campaign_id,
        "device_id": device_id,
        "level": level,
        "message": message,
        "host": host,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    await _broadcast_upgrade_event(campaign_id, event)


async def _emit_device_status(campaign_id: int, device_id: int, **statuses):
    """Broadcast a device status change so the UI can update checkmarks live."""
    event = {
        "type": "device_status",
        "campaign_id": campaign_id,
        "device_id": device_id,
        **statuses,
    }
    await _broadcast_upgrade_event(campaign_id, event)


async def _start_device_phase(
    campaign_id: int, device_id: int, status_key: str, *, error_message: str = "", **fields
) -> None:
    """Mark one device's phase as running and clear the error left by an earlier run.

    ``error_message`` is a single per-device field shared by every phase,
    so a phase that starts without clearing it would finish with a green
    check beside the previous failure's text. ``error_message`` is what a
    phase that leaves a failed result standing keeps there.
    """
    await db.update_upgrade_device(device_id, **{status_key: "running"}, error_message=error_message, **fields)
    await _emit_device_status(campaign_id, device_id, **{status_key: "running"}, error_message=error_message)


# Between the error of a later step and the reason Activate or Verify failed.
_STILL_FAILED = " | The upgrade is still failed: "


def _result_kept(dev: dict) -> tuple[str, str]:
    """``(phase, error)`` of the last Activate or Verify of ``dev``, as read
    before this run, for a step that only finds it on the target again. The
    phase is ``""`` when there is no result to keep."""
    if dev.get("verify_status") == "failed":
        return "failed", (dev.get("error_message") or "").split(_STILL_FAILED)[-1]
    if dev.get("verify_status") == "completed":
        return "verified", ""
    return ("not_compared" if dev.get("phase") == "not_compared" else ""), ""


async def _mark_device_on_target_version(campaign_id: int, device_id: int, running_version: str) -> None:
    """Record a device that is already running the target version: every step done."""
    statuses = {
        "prestage_status": "completed",
        "transfer_status": "completed",
        "activate_status": "completed",
        "verify_status": "completed",
    }
    await db.update_upgrade_device(
        device_id,
        **statuses,
        phase="verified",
        current_version=running_version,
        error_message="",
        completed_at=datetime.now(UTC).isoformat(),
    )
    await _emit_device_status(campaign_id, device_id, **statuses, error_message="")
    await _share_running_version(campaign_id, device_id, running_version)


async def _share_running_version(campaign_id: int, device_id: int, running_version: str) -> None:
    """A device passed its upgrade: hand the version it runs to the rest of
    Plexus, so nothing waits for the next discovery sync.

    The campaign row keeps its own copy, but the record the Inventory page,
    the software tracker and its alerts read is the inventory host, so the
    host is written through the tracker's own write path. An APC UPS is
    polled instead: its host carries the card's firmware, and the UPS
    firmware this tool installs is read by the monitoring poll. A device
    added by address has no host. Viewers of the campaign get an
    ``inventory_updated`` event once the shared record changed. Best
    effort: the upgrade is already recorded and must not fail here.
    """
    try:
        dev = await db.get_upgrade_device(device_id) or {}
        host_id = dev.get("host_id")
        if not host_id:
            return
        if await apc_upgrade.is_ups_device(dev):
            from netcontrol.routes.monitoring import poll_host_now
            from netcontrol.routes.software import refresh_after_collection

            changed = bool((await poll_host_now(int(host_id))).get("hosts_polled"))
            if changed:
                await refresh_after_collection()
        else:
            from netcontrol.routes.software import record_host_version

            changed = await record_host_version(int(host_id), running_version)
    except Exception as exc:
        LOGGER.warning(
            "upgrade: device %s is verified but sharing its version failed: %s",
            device_id,
            type(exc).__name__,
            exc_info=True,
        )
        return
    if not changed:
        return
    await _emit(
        campaign_id,
        device_id,
        "info",
        f"Inventory and software alerts updated: running {running_version}",
        host=dev.get("ip_address") or "",
    )
    await _broadcast_upgrade_event(
        campaign_id,
        {"type": "inventory_updated", "campaign_id": campaign_id, "device_id": device_id, "host_id": host_id},
    )


def _derive_stale_phase_status(phase: str, devices: list[dict]) -> str:
    """Derive a terminal campaign status for a stale running phase."""
    key = _phase_status_key(phase)
    total = len(devices)
    if total == 0:
        return f"{phase}_failed"

    # A device the phase does not apply to ("skipped") counts as done, and
    # so does one Activate held for Commit ("held"): the run is over. One that
    # waits in Upgrade EPLD needs that step again.
    done = ("completed", "skipped") if phase == "epld" else ("completed", "skipped", "held")
    completed = sum(1 for d in devices if d.get(key) in done)
    failed = sum(1 for d in devices if d.get(key) == "failed")
    cancelled = sum(1 for d in devices if d.get(key) == "cancelled")

    if completed == total:
        return f"{phase}_complete"
    if failed == total:
        return f"{phase}_failed"
    if cancelled == total:
        return "cancelled"
    if completed + failed + cancelled == total and (completed > 0 or failed > 0):
        return f"{phase}_partial"
    return f"{phase}_partial"


async def _fail_interrupted_steps(phase: str, devices: list[dict]) -> None:
    """Fail the devices a stopped server left ``running`` in ``phase``, on a
    platform that boots a default slot: nothing holds such a device, so its
    row says what to do. Elsewhere the next Activate reads ``running``."""
    if phase not in ("prestage", "transfer", "activate", "verify"):
        return  # Check status changes no phase, so it must not fail one
    status_key = _phase_status_key(phase)
    for dev in devices:
        if dev.get(status_key) != "running" or not _boots_default_slot(get_driver(await _resolve_device_type(dev))):
            continue
        message = f"Interrupted during {_phase_label(phase)}; run it again."
        if phase == "activate":
            message = (
                "Interrupted during Activate; the state was not compared. Default Boot may already name the new "
                "release, so a power cycle or reload would boot it. Run Verify."
            )
        if await db.fail_interrupted_upgrade_step(dev["id"], status_key, message):
            dev.update({status_key: "failed", "phase": "failed", "error_message": message})


async def _repair_stale_running_campaign(campaign: dict) -> dict:
    """Normalize stale running_* DB state when no in-memory task is active."""
    status = campaign.get("status") or ""
    campaign_id = campaign.get("id")
    if not isinstance(campaign_id, int):
        return campaign
    if campaign_id in _running_campaigns:
        return campaign
    if not status.startswith("running_"):
        return campaign

    phase = status.split("running_", 1)[1].strip()
    if phase not in _SUPPORTED_PHASES:
        return campaign

    devices = await db.get_upgrade_devices(campaign_id)
    await _fail_interrupted_steps(phase, devices)
    recovered_status = _derive_stale_phase_status(phase, devices)
    await db.update_upgrade_campaign(campaign_id, status=recovered_status)
    campaign["status"] = recovered_status
    return campaign


# ═════════════════════════════════════════════════════════════════════════════
# IMAGE MANAGEMENT API
# ═════════════════════════════════════════════════════════════════════════════


# ── Object scope ─────────────────────────────────────────────────────────────

_CAMPAIGN_NOT_FOUND = "Campaign not found"


async def _campaign_visible(scope: ObjectScope, campaign_id: int, *, write: bool = False) -> bool:
    """Whether a caller with ``scope`` may see (``write``: edit or run) a
    campaign: it has devices and every one is an inventory host the caller
    may read (change). The SQL form of the read rule is the ``group_ids``
    filter of ``routes.db.baselines.get_all_upgrade_campaigns``."""
    if scope.unrestricted:
        return True
    host_ids = {d.get("host_id") for d in await db.get_upgrade_devices(campaign_id)}
    if not host_ids or None in host_ids:
        return False
    reach = await scope.reach()
    return {int(h) for h in host_ids if h is not None} <= (reach.write_hosts if write else reach.read_hosts)


def _campaign_owner(campaign: dict) -> str | None:
    """The campaign creator's username, or None for one the API token created
    (recorded as ``unknown``), which only an admin may then act on."""
    created_by = (campaign.get("created_by") or "").strip()
    return created_by if created_by and created_by.lower() != UNKNOWN_USER else None


async def _require_campaign(request: Request, campaign_id: int, *, write: bool = False) -> dict:
    """The campaign; 404 when unknown or (scoped caller) not visible. Reading
    it is open to every holder of the feature who may read its devices: a
    campaign is the team's event, and they follow its progress. ``write``
    (edit, run, cancel, delete) is 403 when a device is not writable, and 403
    unless the caller created the campaign or is an admin: it runs with its
    creator's credential."""
    campaign = await db.get_upgrade_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, _CAMPAIGN_NOT_FOUND)
    scope = await request_scope(request)
    if scope.restricted:
        if not await _campaign_visible(scope, campaign_id):
            raise HTTPException(404, _CAMPAIGN_NOT_FOUND)
        if write and not await _campaign_visible(scope, campaign_id, write=True):
            raise HTTPException(403, READ_ONLY_DETAIL)
    if write:
        await require_owner_or_admin(request, _campaign_owner(campaign))
    return campaign


async def _flag_can_manage(request: Request, campaigns: list[dict]) -> None:
    """Set ``can_manage`` on each campaign: whether the caller created it or
    is an admin, the rule ``_require_campaign`` applies to a write. The page
    shows the others read-only."""
    session = _get_session(request)
    user = session.get("user") if session else None
    admin = await caller_is_admin(request)
    for campaign in campaigns:
        campaign["can_manage"] = admin or (user is not None and user == _campaign_owner(campaign))


async def _require_scp_server_off(campaign_id: int, keep_ips: set[str] | None = None) -> None:
    """409 when removing a campaign's devices (all but ``keep_ips``) would drop
    the only record that Plexus left a switch's SCP server on."""
    left_on = [
        f"{d['hostname']} ({d['ip_address']})" if d.get("hostname") else d["ip_address"]
        for d in await db.get_upgrade_devices(campaign_id)
        if d.get("scp_server_enabled") and d["ip_address"] not in (keep_ips or ())
    ]
    if left_on:
        raise HTTPException(
            409,
            f"The SCP server Plexus turned on may still be on: {', '.join(left_on)}. "
            "Run Transfer again for these devices to turn it off, then try again",
        )


async def _require_campaign_targets(request: Request, host_ids: list[int], ad_hoc_ips: list[str]) -> None:
    """For a scoped caller: a campaign's devices must be writable inventory
    hosts (at least one; no ad-hoc addresses, which are outside the scope)."""
    if (await request_scope(request)).unrestricted:
        return
    if any(ip.strip() for ip in ad_hoc_ips):
        await refuse_scoped(request)
    if not host_ids:
        raise HTTPException(403, WRITE_SCOPE_DETAIL)
    await require_host_ids(request, host_ids, write=True)


# Maximum upload size: 2 GiB (IOS-XE images are typically 400-900 MB)
_MAX_IMAGE_UPLOAD_BYTES = int(os.getenv("PLEXUS_MAX_IMAGE_UPLOAD_MB", "2048")) * 1024 * 1024


@router.post("/api/upgrades/images", openapi_extra=FILE_UPLOAD_OPENAPI)
@scoped("catalog")
async def upload_image(request: Request):
    """Upload a software image file (multipart form field ``file``). The
    body can be 2 GB, so it is read only after the caller is checked
    (``shared.uploaded_file``)."""
    await require_model_write(request)
    async with uploaded_file(request) as file:
        return await _store_uploaded_image(request, file)


def _remove_partial_upload(path: str) -> None:
    """Remove a temporary upload file, logging (not raising) a failure."""
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError as exc:
            LOGGER.warning("Failed to remove partial upload %s: %s", path, exc)


def _image_name_version(filename: str) -> str:
    """The release an image file name spells, dotted (``17.15.05``) or classic
    IOS (``15.2(7)E8``); ``""`` when it names none."""
    classic = parse_ios_image_name(filename)
    return classic.release if classic else _extract_version(filename) or ""


def _with_version(image: dict) -> dict:
    """``image`` with the version its file name spells when none is stored, as
    the platform that claims the name reads it: a classic IOS image uploaded
    before its name could be read. An image stored with the default platform
    before its own platform claimed the name
    (``Driver.upgrade_adopts_default_images``) gets that platform too."""
    filename = image["filename"]
    owner = image_file_driver(filename)
    version = image.get("version")
    if not version:
        version = (owner.upgrade_image_version(filename) if owner else None) or _image_name_version(filename)
        image = {**image, "version": version}
    stored = image.get("platform") or DEFAULT_IMAGE_PLATFORM
    if owner is not None and (
        (owner.upgrade_adopts_default_images and stored == DEFAULT_IMAGE_PLATFORM)
        or stored in owner.upgrade_adopted_platforms
    ):
        image = {**image, "platform": owner.image_platform}
    return image


async def _store_uploaded_image(request: Request, file: UploadFile) -> dict:
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    try:
        _verify_software_images_writable()
    except OSError:
        LOGGER.exception("Software images directory is not writable: %s", SOFTWARE_IMAGES_DIR)
        raise HTTPException(503, _storage_unavailable_detail("store"))

    filename = os.path.basename(file.filename or "unknown.bin")
    if not _UPLOAD_FILENAME_RE.fullmatch(filename):
        raise HTTPException(
            400,
            "Invalid image filename - use only letters, numbers, dot, hyphen, and underscore",
        )

    existing = await db.get_upgrade_image_by_filename(filename)
    if existing:
        raise HTTPException(
            409,
            f'An image named "{filename}" already exists. Delete it first or rename the file.',
        )

    # A platform that knows its own file names refuses what it cannot install
    # before the file is stored, and names the release itself.
    owner = image_file_driver(filename)
    epld_release = (
        owner.upgrade_epld_image_version(filename)
        if owner is not None and owner.implements("upgrade_epld_image_version")
        else None
    )
    if owner is not None and not epld_release and (problem := owner.upgrade_image_problem(filename)):
        raise HTTPException(400, problem)

    # Stream to disk and compute MD5, enforcing size limit.  MD5 is the
    # checksum IOS-XE's `verify /md5` reports, so it must be MD5; it is an
    # integrity check against the vendor image, not a security primitive.
    #
    # Each request writes its own temporary file in the images directory
    # and moves it to the final name only after its row insert succeeds, so
    # a concurrent upload of the same name never truncates or deletes the
    # file a stored image row points to.
    md5 = hashlib.md5(usedforsecurity=False)
    sha256 = hashlib.sha256()
    sha512 = hashlib.sha512()
    size = 0
    try:
        handle, upload_path = tempfile.mkstemp(prefix=".upload-", suffix=".partial", dir=SOFTWARE_IMAGES_DIR)
    except OSError:
        LOGGER.exception("Failed to create a temporary file for image %s", filename)
        raise HTTPException(503, _storage_unavailable_detail("store"))
    try:
        with os.fdopen(handle, "wb") as f:
            while True:
                chunk = await file.read(8 * 1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > _MAX_IMAGE_UPLOAD_BYTES:
                    raise HTTPException(
                        413,
                        f"Image exceeds maximum upload size of {_MAX_IMAGE_UPLOAD_BYTES // (1024 * 1024)} MB",
                    )
                f.write(chunk)
                md5.update(chunk)
                sha256.update(chunk)
                sha512.update(chunk)
    except HTTPException:
        _remove_partial_upload(upload_path)
        raise
    except OSError:
        _remove_partial_upload(upload_path)
        LOGGER.exception("Failed to write image file %s", filename)
        raise HTTPException(503, _storage_unavailable_detail("store"))
    # The file that becomes the stored image once the row is recorded.
    stored_from = upload_path

    md5_hash = md5.hexdigest()
    sha256_hash = sha256.hexdigest()
    sha512_hash = sha512.hexdigest()
    original_name = filename

    # Auto-detect version from filename
    if filename.lower().endswith(".tgz"):  # a Junos package
        version = get_driver("juniper_junos").upgrade_image_version(filename) or ""
    else:
        version = _image_name_version(filename)

    # Auto-detect model pattern from filename
    model_pattern = ""
    if "lite" in filename.lower():
        model_pattern = "9200"
    elif "cat9k" in filename.lower():
        model_pattern = "9300"
    platform, notes = DEFAULT_IMAGE_PLATFORM, ""
    if owner is not None:
        platform, version = owner.image_platform, owner.upgrade_image_version(filename) or ""
        model_pattern = owner.upgrade_image_model_pattern(filename) or model_pattern
        if epld_release:
            platform, version = owner.epld_image_platform, epld_release

    # APC Smart-UPS firmware: an .enc file, or a vendor .zip holding one
    # (extracted here). Its UPS ID is the model pattern a UPS matches on.
    try:
        ups = await asyncio.to_thread(apc_upgrade.prepare_uploaded_image, upload_path, filename, SOFTWARE_IMAGES_DIR)
    except (ValueError, OSError) as exc:
        _remove_partial_upload(upload_path)
        raise HTTPException(400, str(exc)) from exc
    if ups is not None:
        if ups.filename != filename and await db.get_upgrade_image_by_filename(ups.filename):
            ups.discard()
            _remove_partial_upload(upload_path)
            raise HTTPException(
                409, f'An image named "{ups.filename}" already exists. Delete it first or rename the file.'
            )
        if ups.staged_path:
            # A zip upload: the .enc extracted from it is stored, not the zip.
            _remove_partial_upload(upload_path)
            stored_from = ups.staged_path
        filename, size, md5_hash = ups.filename, ups.size, ups.md5_hash
        sha256_hash = sha512_hash = ""  # of the upload, not of the file extracted from it
        version, model_pattern = ups.image.version, ups.image.ups_id
        platform, notes = apc_upgrade.IMAGE_PLATFORM, ups.notes
    dest = os.path.join(SOFTWARE_IMAGES_DIR, filename)

    try:
        image_id = await db.create_upgrade_image(
            filename=filename,
            original_name=original_name,
            file_size=size,
            md5_hash=md5_hash,
            model_pattern=model_pattern,
            version=version,
            platform=platform,
            notes=notes,
            uploaded_by=user,
            sha256_hash=sha256_hash,
            sha512_hash=sha512_hash,
        )
    except Exception as exc:
        # Only this request's own temporary file is removed: when another
        # upload of the same name won the insert, its file stays in place.
        _remove_partial_upload(stored_from)
        if db._is_unique_violation(exc):
            raise HTTPException(
                409,
                f'An image named "{filename}" already exists. Delete it first or rename the file.',
            )
        LOGGER.exception("Failed to record uploaded image %s", filename)
        raise HTTPException(500, "Image upload failed")
    try:
        os.replace(stored_from, dest)
    except OSError:
        _remove_partial_upload(stored_from)
        await db.delete_upgrade_image(image_id)
        LOGGER.exception("Failed to move uploaded image %s into place", filename)
        raise HTTPException(503, _storage_unavailable_detail("store"))

    await _audit("upgrades", "image_upload", user=user, detail=f"Uploaded {filename} ({size} bytes, md5={md5_hash})")
    LOGGER.info("Image uploaded: %s (%s bytes) by %s", filename, size, user)

    return {
        "id": image_id,
        "filename": filename,
        "file_size": size,
        "md5_hash": md5_hash,
        "version": version,
        "model_pattern": model_pattern,
        "platform": platform,
    }


@router.get("/api/upgrades/device-types")
@scope_exempt("driver capabilities only: no host or inventory group data")
async def list_upgrade_device_types():
    """What each device type supports in an upgrade campaign. A type that is
    not listed has no driver, so it supports nothing."""

    def support(device_type: str) -> dict:
        return {
            "steps": sorted(upgrade_steps(device_type)),
            "image_platform": upgrade_image_platform(device_type),
            "refusal": upgrade_refusal(device_type),
        }

    return {
        # What a host with no device type, or an address typed in, is taken as.
        "default_device_type": _DEFAULT_DEVICE_TYPE,
        "device_types": {t: support(t) for t in registered_device_types()},
    }


@router.get("/api/upgrades/images")
@scope_exempt("shared software image catalogue: no host or inventory group data")
async def list_images():
    return [_with_version(img) for img in await db.get_all_upgrade_images()]


@router.get("/api/upgrades/images/{image_id}")
@scope_exempt("shared software image catalogue: no host or inventory group data")
async def get_image(image_id: int):
    img = await db.get_upgrade_image(image_id)
    if not img:
        raise HTTPException(404, "Image not found")
    return _with_version(img)


@router.patch("/api/upgrades/images/{image_id}")
@scoped("catalog")
async def update_image(image_id: int, body: ImageUpdate, request: Request):
    await require_model_write(request)
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    fields = {"model_pattern": body.model_pattern, "version": body.version, "notes": body.notes}
    if body.platform:
        fields["platform"] = body.platform
    updated = await db.update_upgrade_image(image_id, **fields)
    if not updated:
        raise HTTPException(404, "Image not found")

    await _audit("upgrades", "image_update", user=user, detail=f"Updated image {image_id}")
    return {"ok": True}


@router.delete("/api/upgrades/images/{image_id}")
@scoped("catalog")
async def delete_image(image_id: int, request: Request):
    await require_model_write(request)
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    img = await db.get_upgrade_image(image_id)
    if not img:
        raise HTTPException(404, "Image not found")

    # Remove the on-disk file from wherever it actually lives (primary or a
    # legacy directory), not just the primary location, to avoid orphaned files.
    fpath = _find_existing_image_path(img["filename"]) or _image_file_path(img["filename"])
    if os.path.isfile(fpath):
        try:
            os.remove(fpath)
        except OSError:
            LOGGER.exception("Failed to delete image file %s", fpath)
            raise HTTPException(503, _storage_unavailable_detail("delete"))

    await db.delete_upgrade_image(image_id)
    await _audit("upgrades", "image_delete", user=user, detail=f"Deleted image {img['filename']}")
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════════════
# CAMPAIGN MANAGEMENT API
# ═════════════════════════════════════════════════════════════════════════════


@router.post("/api/upgrades/campaigns")
@scoped("create")
async def create_campaign(body: CampaignCreate, request: Request):
    """Create a new upgrade campaign with target devices."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER
    await _require_campaign_targets(request, body.host_ids, body.ad_hoc_ips)
    mix_error = await apc_upgrade.campaign_mix_error(body.host_ids, body.ad_hoc_ips)
    if mix_error:
        raise HTTPException(400, mix_error)
    _normalise_options(body.options)

    # Bind-time IDOR gate: if a credential is specified, the creator must own
    # it (or be an admin for a service credential). When omitted, the campaign
    # runs with the configured service credential at execution time, if its
    # creator is an admin (_resolve_campaign_credential).
    if body.credential_id is not None:
        await require_credential_access(body.credential_id, session=credential_session(request), allow_service=True)

    campaign_id = await db.create_upgrade_campaign(
        name=body.name,
        description=body.description,
        image_map=body.image_map,
        options=_normalise_options({**body.options, "credential_id": body.credential_id}),
        created_by=user,
    )

    # Add devices from host_ids (inventory). Track what could not be added so
    # the caller isn't silently handed a smaller campaign than they asked for
    # (an unknown host id or a duplicate previously vanished with only a debug
    # log).
    added = 0
    not_found_host_ids: list[int] = []
    skipped_host_ids: list[int] = []
    for hid in body.host_ids:
        host = await db.get_host(hid)
        if not host:
            not_found_host_ids.append(hid)
            continue
        try:
            await db.add_upgrade_device(
                campaign_id,
                hid,
                host["ip_address"],
                host.get("hostname", ""),
            )
            added += 1
        except Exception as exc:
            skipped_host_ids.append(hid)
            LOGGER.debug("create_campaign: skipping duplicate device %s: %s", host["ip_address"], exc)

    # Add ad-hoc IPs
    skipped_ips: list[str] = []
    for ip in body.ad_hoc_ips:
        ip = ip.strip()
        if ip:
            try:
                await db.add_upgrade_device(campaign_id, None, ip, "")
                added += 1
            except Exception as exc:
                skipped_ips.append(ip)
                LOGGER.debug("create_campaign: skipping ad-hoc device %s: %s", ip, exc)

    if not_found_host_ids or skipped_host_ids or skipped_ips:
        LOGGER.warning(
            "Campaign '%s': %d devices added; not-found host ids=%s, duplicate/skipped host ids=%s, skipped ips=%s",
            body.name,
            added,
            not_found_host_ids,
            skipped_host_ids,
            skipped_ips,
        )

    await _audit(
        "upgrades", "campaign_create", user=user, detail=f"Created campaign '{body.name}' with {added} devices"
    )
    LOGGER.info("Campaign created: %s (%d devices) by %s", body.name, added, user)

    return {
        "id": campaign_id,
        "devices_added": added,
        "requested": len(body.host_ids) + len([i for i in body.ad_hoc_ips if i.strip()]),
        "not_found_host_ids": not_found_host_ids,
        "skipped_host_ids": skipped_host_ids,
        "skipped_ips": skipped_ips,
    }


@router.get("/api/upgrades/campaigns")
@scoped("list")
async def list_campaigns(request: Request):
    campaigns = await db.get_all_upgrade_campaigns(**await group_filter(request))
    # Enrich with device counts. One grouped query for all campaigns instead of
    # one get_upgrade_devices() per campaign (the old N+1).
    counts = await db.get_upgrade_device_counts()
    for c in campaigns:
        c = await _repair_stale_running_campaign(c)
        c["is_actively_running"] = c["id"] in _running_campaigns
        tally = counts.get(c["id"])
        c["device_count"] = tally["device_count"] if tally else 0
        c["devices_completed"] = tally["devices_completed"] if tally else 0
        c["devices_failed"] = tally["devices_failed"] if tally else 0
    await _flag_can_manage(request, campaigns)
    return campaigns


@router.get("/api/upgrades/campaigns/{campaign_id}")
@scoped("campaign")
async def get_campaign(campaign_id: int, request: Request):
    # Read-only for the team (see _require_campaign); ``can_manage`` tells
    # the page whether the caller may also change or run it.
    campaign = await _require_campaign(request, campaign_id)
    campaign = await _repair_stale_running_campaign(campaign)
    campaign["is_actively_running"] = campaign_id in _running_campaigns
    campaign["devices"] = await db.get_upgrade_devices(campaign_id)
    # One query for every device's host instead of one read per device.
    device_types = await _device_types_by_host(campaign["devices"])
    for dev in campaign["devices"]:
        dev_type = device_types.get(dev.get("host_id"), _DEFAULT_DEVICE_TYPE)
        dev["cpld_applies"] = _cpld_applies(dev_type, dev.get("model"))
        dev["upgrade_steps"] = sorted(upgrade_steps(dev_type))
        dev["state_override"] = await _state_override_open(dev, dev_type)
    campaign["operations"] = await db.get_upgrade_operations(campaign_id)
    await _flag_can_manage(request, [campaign])
    return campaign


@router.patch("/api/upgrades/campaigns/{campaign_id}")
@scoped("campaign")
async def update_campaign(campaign_id: int, body: CampaignUpdate, request: Request):
    """Update an existing campaign's settings and device list."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    await _require_campaign(request, campaign_id, write=True)
    await _require_campaign_targets(request, body.host_ids, body.ad_hoc_ips)

    if campaign_id in _running_campaigns:
        raise HTTPException(409, "Cannot edit a running campaign")
    mix_error = await apc_upgrade.campaign_mix_error(body.host_ids, body.ad_hoc_ips)
    if mix_error:
        raise HTTPException(400, mix_error)

    # Bind-time IDOR gate (see create_campaign). Omitting the credential keeps
    # the campaign on the configured service-credential default (admins only).
    if body.credential_id is not None:
        await require_credential_access(body.credential_id, session=credential_session(request), allow_service=True)

    selected_hosts = []
    for hid in body.host_ids:
        host = await db.get_host(hid)
        if host:
            selected_hosts.append((hid, host))
    selected_ad_hoc = [ip.strip() for ip in body.ad_hoc_ips if ip.strip()]
    keep_ips = {host["ip_address"] for _, host in selected_hosts} | set(selected_ad_hoc)
    await _require_scp_server_off(campaign_id, keep_ips)

    # Update campaign metadata
    await db.update_upgrade_campaign(
        campaign_id,
        name=body.name,
        description=body.description,
        image_map=body.image_map,
        options=_normalise_options({**body.options, "credential_id": body.credential_id}),
    )

    # Sync the device list as a diff, not a rebuild: devices still selected
    # keep their rows, so per-phase progress (prestage/transfer checkmarks)
    # and event history survive the edit. Only deselected devices that are
    # neither running nor waiting for Commit are removed; new ones are added.
    await db.delete_upgrade_devices_by_campaign(campaign_id, keep_ips=keep_ips)

    # Existing rows: kept selections plus running and held devices
    remaining = await db.get_upgrade_devices(campaign_id)
    existing_ips = {d["ip_address"] for d in remaining}

    added = 0
    for hid, host in selected_hosts:
        if host["ip_address"] not in existing_ips:
            try:
                await db.add_upgrade_device(
                    campaign_id,
                    hid,
                    host["ip_address"],
                    host.get("hostname", ""),
                )
                existing_ips.add(host["ip_address"])
                added += 1
            except Exception as exc:
                LOGGER.debug("update_campaign: skipping duplicate device %s: %s", host["ip_address"], exc)

    for ip in selected_ad_hoc:
        if ip not in existing_ips:
            try:
                await db.add_upgrade_device(campaign_id, None, ip, "")
                existing_ips.add(ip)
                added += 1
            except Exception as exc:
                LOGGER.debug("update_campaign: skipping ad-hoc device %s: %s", ip, exc)

    total_devices = len(await db.get_upgrade_devices(campaign_id))
    await _audit(
        "upgrades",
        "campaign_update",
        user=user,
        detail=f"Updated campaign '{body.name}' - {total_devices} devices ({added} new)",
    )
    LOGGER.info("Campaign updated: %s (%d total devices, %d new) by %s", body.name, total_devices, added, user)

    return {"ok": True, "total_devices": total_devices, "devices_added": added}


@router.delete("/api/upgrades/campaigns/{campaign_id}")
@scoped("campaign")
async def delete_campaign(campaign_id: int, request: Request):
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    await _require_campaign(request, campaign_id, write=True)

    # Don't delete running campaigns
    if campaign_id in _running_campaigns:
        raise HTTPException(409, "Campaign is currently running")
    await _require_scp_server_off(campaign_id)

    await db.delete_upgrade_campaign(campaign_id)
    await _audit("upgrades", "campaign_delete", user=user, detail=f"Deleted campaign {campaign_id}")
    return {"ok": True}


@router.get("/api/upgrades/campaigns/{campaign_id}/events")
@scoped("campaign")
async def get_campaign_events(
    campaign_id: int,
    request: Request,
    device_id: int | None = None,
    limit: int = Query(default=1000, ge=1, le=10000),
):
    # Readable by the team, as get_campaign.
    await _require_campaign(request, campaign_id)
    return await db.get_upgrade_events(campaign_id, device_id=device_id, limit=limit)


# ═════════════════════════════════════════════════════════════════════════════
# BACKUP MANAGEMENT API
# ═════════════════════════════════════════════════════════════════════════════


_BACKUP_CAMPAIGN_RE = re.compile(r"_\d{8}_\d{6}_campaign(\d+)\.txt$")


def _backup_campaign_id(filename: str) -> int | None:
    """The campaign whose prestage wrote a backup file
    (``backup_<host>_<YYYYmmdd>_<HHMMSS>_campaign<id>.txt``), or None for a
    file written before the id was part of the name."""
    match = _BACKUP_CAMPAIGN_RE.search(filename)
    return int(match.group(1)) if match else None


async def _require_backup_owner(request: Request, filename: str) -> None:
    """403 unless the caller created the backup's campaign or is an admin.
    A file with no campaign id, or of a deleted campaign, is admin-only."""
    campaign_id = _backup_campaign_id(filename)
    campaign = await db.get_upgrade_campaign(campaign_id) if campaign_id is not None else None
    await require_owner_or_admin(request, _campaign_owner(campaign) if campaign else None)


@router.get("/api/upgrades/backups")
@scoped("hidden")
async def list_backups(request: Request):
    """List all config backup files from upgrade prestage (none for a scoped
    caller: the files are named by hostname, not tied to an inventory host;
    inventory hosts' copies are in Config Backups)."""
    if not os.path.isdir(BACKUPS_DIR) or (await request_scope(request)).restricted:
        return []

    # An admin (or the API token) sees every file; anyone else only those of
    # campaigns they created, as with the campaign's events.
    allowed: dict[int | None, bool] | None = None if await caller_is_admin(request) else {None: False}

    backups = []
    for fname in sorted(os.listdir(BACKUPS_DIR), reverse=True):
        fpath = os.path.join(BACKUPS_DIR, fname)
        if not os.path.isfile(fpath):
            continue
        if allowed is not None:
            campaign_id = _backup_campaign_id(fname)
            if campaign_id not in allowed:
                try:
                    await _require_backup_owner(request, fname)
                    allowed[campaign_id] = True
                except HTTPException:
                    allowed[campaign_id] = False
            if not allowed[campaign_id]:
                continue
        stat = os.stat(fpath)
        backups.append(
            {
                "filename": fname,
                "size": stat.st_size,
                "modified": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
            }
        )
    return backups


@router.get("/api/upgrades/backups/{filename}")
@scoped("hidden")
async def download_backup(filename: str, request: Request):
    """Download a specific backup file (not found for a scoped caller)."""
    # Prevent path traversal (CWE-22)
    safe = os.path.basename(filename)
    fpath = os.path.realpath(os.path.join(BACKUPS_DIR, safe))
    if not fpath.startswith(os.path.realpath(BACKUPS_DIR) + os.sep):
        raise HTTPException(400, "Invalid filename")

    if not os.path.isfile(fpath) or (await request_scope(request)).restricted:
        raise HTTPException(404, "Backup file not found")
    await _require_backup_owner(request, safe)

    return FileResponse(fpath, filename=safe, media_type="text/plain")


@router.delete("/api/upgrades/backups/{filename}")
@scoped("refused")
async def delete_backup(filename: str, request: Request):
    """Delete a specific backup file."""
    await refuse_scoped(request)
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    safe = os.path.basename(filename)
    fpath = os.path.realpath(os.path.join(BACKUPS_DIR, safe))
    if not fpath.startswith(os.path.realpath(BACKUPS_DIR) + os.sep):
        raise HTTPException(400, "Invalid filename")

    if not os.path.isfile(fpath):
        raise HTTPException(404, "Backup file not found")
    await _require_backup_owner(request, safe)

    os.remove(fpath)
    await _audit("upgrades", "backup_delete", user=user, detail=f"Deleted backup {safe}")
    return {"ok": True}


# ═════════════════════════════════════════════════════════════════════════════
# PHASE EXECUTION API
# ═════════════════════════════════════════════════════════════════════════════


def _track_campaign_task(campaign_id: int, task: asyncio.Task, operation_id: int) -> None:
    """Record the campaign's running phase task until it ends."""
    _running_campaigns[campaign_id] = task
    _running_campaign_operations[campaign_id] = operation_id

    def _on_done(t):
        _running_campaigns.pop(campaign_id, None)
        _running_campaign_operations.pop(campaign_id, None)
        if not t.cancelled():
            exc = t.exception()
            if exc is not None:
                LOGGER.error("Upgrade task crashed for campaign %s", campaign_id, exc_info=exc)

    task.add_done_callback(_on_done)


@router.post("/api/upgrades/campaigns/{campaign_id}/execute")
@scoped("campaign")
async def execute_phase(campaign_id: int, body: CampaignPhaseRequest, request: Request):
    """Execute a specific phase for a campaign."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER
    # Who asked for the run, as the operation records it: the token under
    # its own name, not ``unknown``. A scheduled phase of the token's
    # campaign then runs as the token's when its time comes, also after a
    # restart (``_token_requester``).
    requester = user if session else API_TOKEN_USER

    if not NETMIKO_AVAILABLE:
        raise HTTPException(500, "netmiko is not installed")

    campaign = await _require_campaign(request, campaign_id, write=True)

    if body.phase not in _SUPPORTED_PHASES:
        raise HTTPException(400, f"Invalid phase: {body.phase}")
    if body.phase == "commit":
        raise HTTPException(400, "Use POST /api/upgrades/campaigns/{campaign_id}/commit to commit")

    if campaign_id in _running_campaigns:
        raise HTTPException(409, "Campaign is already running a phase")

    scheduled_at_utc: datetime | None = None
    if body.scheduled_at is not None:
        if body.phase != "activate":
            raise HTTPException(400, "Scheduling is only supported for activate phase")
        scheduled_at_utc = body.scheduled_at
        if scheduled_at_utc.tzinfo is None:
            scheduled_at_utc = scheduled_at_utc.replace(tzinfo=UTC)
        scheduled_at_utc = scheduled_at_utc.astimezone(UTC)
        if scheduled_at_utc <= datetime.now(UTC):
            raise HTTPException(400, "scheduled_at must be in the future")

    # Resolve the credential. An explicit campaign credential is validated
    # against the creator (see helper); when none is set the configured service
    # credential is used as the default for this unattended work.
    options = json.loads(campaign["options"]) if isinstance(campaign["options"], str) else campaign["options"]
    cred = await _resolve_campaign_credential(
        options.get("credential_id"),
        campaign.get("created_by"),
        session=credential_session(request),
    )

    # A run started by anyone but the credential's owner is deferred use: a
    # personal credential then goes only to an address its owner set or an
    # admin confirmed (managed_targets). So is a scheduled run, which also
    # resolves the credential again when its time comes
    # (_start_scheduled_phase): what is resolved here only checks the request.
    deferred = not session_owns_credential(session, cred)

    reason = (body.override_reason or "").strip() or None
    if reason is not None:
        if body.phase != "verify" or not body.device_ids:
            raise HTTPException(400, "An override reason applies only to Verify of listed devices")
        if not 10 <= len(reason) <= 500:
            raise HTTPException(400, "The override reason must be 10 to 500 characters")

    # Get devices
    all_devices = await db.get_upgrade_devices(campaign_id)
    if body.device_ids:
        devices = [d for d in all_devices if d["id"] in body.device_ids]
    else:
        devices = all_devices

    if not devices:
        raise HTTPException(400, "No devices to process")

    if reason is not None:
        closed = [d["ip_address"] for d in devices if not await _state_override_open(d, await _resolve_device_type(d))]
        if closed:
            raise HTTPException(409, f"Device has no failed state comparison to accept: {', '.join(closed)}")

    # A device cancelled in a prior attempt keeps its per-phase status pinned to
    # "cancelled", which _run_phase treats as a permanent skip. Re-executing the
    # phase for a device is an explicit operator request to run it again, so clear
    # that stale "cancelled" status (on the selected devices only) before the run.
    # Update both the DB and the in-memory snapshot the scheduled task closes over,
    # since _process_device checks the snapshot before re-reading the DB.
    phase_status_key = _phase_status_key(body.phase)
    for dev in devices:
        if dev.get(phase_status_key) == "cancelled":
            await db.update_upgrade_device(dev["id"], **{phase_status_key: "pending", "error_message": ""})
            dev[phase_status_key] = "pending"
            dev["error_message"] = ""

    # Parse image map
    image_map_raw = (
        json.loads(campaign["image_map"]) if isinstance(campaign["image_map"], str) else campaign["image_map"]
    )
    # image_map: {"pattern": "image_filename", ...}
    # Sort by pattern length descending for specificity matching
    image_map = sorted(image_map_raw.items(), key=lambda x: len(x[0]), reverse=True)
    operation_id = await db.create_upgrade_operation(
        campaign_id,
        body.phase,
        "scheduled" if scheduled_at_utc is not None else "running",
        requested_by=requester,
        device_count=len(devices),
        scheduled_at=(scheduled_at_utc.isoformat() if scheduled_at_utc is not None else None),
        started_at=None if scheduled_at_utc is not None else _utc_now_iso(),
    )

    if scheduled_at_utc is not None:
        await db.update_upgrade_campaign(
            campaign_id,
            status=f"scheduled_{body.phase}",
            scheduled_at=scheduled_at_utc.isoformat(),
        )
        await _audit(
            "upgrades",
            "phase_execute",
            user=user,
            detail=(
                f"Scheduled {body.phase} on campaign {campaign_id} "
                f"for {scheduled_at_utc.isoformat()} ({len(devices)} devices)"
            ),
        )

        async def _run_scheduled_phase():
            try:
                await _emit(
                    campaign_id,
                    None,
                    "info",
                    f"{body.phase.title()} phase scheduled for {scheduled_at_utc.isoformat()} ({len(devices)} devices)",
                )
                delay_seconds = (scheduled_at_utc - datetime.now(UTC)).total_seconds()
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
                await _start_scheduled_phase(
                    campaign_id,
                    body.phase,
                    devices,
                    image_map,
                    options,
                    operation_id,
                    created_by=campaign.get("created_by"),
                    scheduled_by=requester,
                    scheduled_by_id=session.get("user_id") if session else None,
                    started_message=f"Starting scheduled {body.phase} phase now",
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Scheduled %s failed for campaign %s", body.phase, campaign_id)
                await _mark_upgrade_operation_failed(
                    campaign_id,
                    operation_id,
                    body.phase,
                    f"Scheduled {body.phase} failed before completion; check backend logs.",
                )

        task = asyncio.create_task(_run_scheduled_phase())
    else:
        await db.update_upgrade_campaign(campaign_id, status=f"running_{body.phase}")
        await _audit(
            "upgrades",
            "phase_execute",
            user=user,
            detail=f"Executing {body.phase} on campaign {campaign_id} ({len(devices)} devices)"
            + (f", accepting a failed state comparison: {reason}" if reason else ""),
        )
        task = asyncio.create_task(
            _run_phase(
                campaign_id,
                body.phase,
                devices,
                device_login(cred),
                image_map,
                options,
                operation_id=operation_id,
                credential_row=cred,
                deferred=deferred,
                override_reason=reason,
                requested_by=requester,
            )
        )
    _track_campaign_task(campaign_id, task, operation_id)

    return {
        "ok": True,
        "phase": body.phase,
        "device_count": len(devices),
        "scheduled": scheduled_at_utc is not None,
        "scheduled_at": scheduled_at_utc.isoformat() if scheduled_at_utc is not None else None,
    }


@router.post("/api/upgrades/campaigns/{campaign_id}/cancel")
@scoped("campaign")
async def cancel_campaign(campaign_id: int, request: Request):
    """Cancel a running campaign phase."""
    await _require_campaign(request, campaign_id, write=True)
    task = _running_campaigns.get(campaign_id)
    if not task:
        raise HTTPException(404, "No running phase for this campaign")

    task.cancel()
    _running_campaigns.pop(campaign_id, None)
    operation_id = _running_campaign_operations.pop(campaign_id, None)
    await db.update_upgrade_campaign(campaign_id, status="cancelled")
    if operation_id is not None:
        await db.update_upgrade_operation(
            operation_id,
            status="cancelled",
            completed_at=_utc_now_iso(),
            error_message="Campaign phase cancelled by user",
        )
    await _emit(campaign_id, None, "warn", "Campaign phase cancelled by user")

    # Notify WebSocket
    await _broadcast_upgrade_event(
        campaign_id,
        {
            "type": "campaign_complete",
            "campaign_id": campaign_id,
            "status": "cancelled",
        },
    )

    return {"ok": True}


@router.post("/api/upgrades/campaigns/{campaign_id}/devices/cancel")
@scoped("campaign")
async def cancel_campaign_devices(
    campaign_id: int,
    body: CampaignDeviceCancelRequest,
    request: Request,
):
    """Mark selected campaign devices cancelled for the active/stale phase."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    campaign = await _require_campaign(request, campaign_id, write=True)

    requested_ids = {int(did) for did in body.device_ids}
    if not requested_ids:
        raise HTTPException(400, "No devices selected")

    phase = body.phase
    if phase is None:
        status = campaign.get("status") or ""
        if status.startswith("running_"):
            phase = status.split("running_", 1)[1].strip()
        elif status.startswith("scheduled_"):
            phase = status.split("scheduled_", 1)[1].strip()
    if phase not in _SUPPORTED_PHASES:
        raise HTTPException(400, "Cannot determine phase to cancel")

    status_key = _phase_status_key(phase)
    devices = await db.get_upgrade_devices(campaign_id)
    by_id = {d["id"]: d for d in devices}
    missing = sorted(requested_ids - set(by_id))
    if missing:
        raise HTTPException(404, "One or more devices were not found in this campaign")

    cancelled = 0
    skipped_completed = 0
    for device_id in sorted(requested_ids):
        dev = by_id[device_id]
        if dev.get(status_key) == "completed":
            skipped_completed += 1
            continue
        await db.update_upgrade_device(
            device_id,
            **{
                status_key: "cancelled",
                "phase": "cancelled",
                "error_message": f"Cancelled by {user} during {phase} phase",
            },
        )
        await _emit_device_status(
            campaign_id,
            device_id,
            **{
                status_key: "cancelled",
                "error_message": f"Cancelled by {user} during {phase} phase",
            },
        )
        await _emit(
            campaign_id,
            device_id,
            "warn",
            (
                "Not upgraded: the vPC pair stays on two releases"
                if _waits_for_peer(dev)
                else await _cancelled_hold_text(dev)
                if dev.get("phase") in _HELD_PHASES
                else f"Device cancelled during {phase} phase by user"
            ),
            host=dev.get("ip_address", ""),
        )
        cancelled += 1

    if cancelled == 0:
        raise HTTPException(400, "Selected devices are already completed")

    updated_devices = await db.get_upgrade_devices(campaign_id)
    current_status = campaign.get("status") or ""
    current_phase = None
    if current_status.startswith("running_"):
        current_phase = current_status.split("running_", 1)[1].strip()
    elif current_status.startswith(f"{phase}_"):
        current_phase = phase
    same_phase_status = current_phase == phase or current_status == "cancelled"
    if campaign_id not in _running_campaigns and same_phase_status:
        await db.update_upgrade_campaign(
            campaign_id,
            status=_derive_stale_phase_status(phase, updated_devices),
        )

    await _audit(
        "upgrades",
        "devices_cancel",
        user=user,
        detail=(f"Cancelled {cancelled} device(s) in {phase} phase for campaign {campaign_id}"),
        correlation_id=_corr_id(request),
    )

    return {
        "ok": True,
        "phase": phase,
        "cancelled": cancelled,
        "skipped_completed": skipped_completed,
    }


@router.post("/api/upgrades/campaigns/{campaign_id}/commit", status_code=202)
@scoped("campaign")
async def commit_devices(campaign_id: int, body: CampaignCommitRequest, request: Request):
    """Commit devices Activate held for it: the listed ones, or with no
    ``device_ids`` every device of the campaign that waits. Gated like
    Activate (the campaign's creator or an admin, writable devices); a
    device whose state comparison did not pass needs ``override_reason``.
    A vPC pair's second switch that waits is upgraded by it, which reloads
    the switch: it always needs a reason and has to be listed.
    Runs as the phase ``commit`` (``_device_commit``)."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER
    requester = user if session else API_TOKEN_USER

    campaign = await _require_campaign(request, campaign_id, write=True)
    if not NETMIKO_AVAILABLE:
        raise HTTPException(500, "netmiko is not installed")
    if campaign_id in _running_campaigns:
        raise HTTPException(409, "Campaign is already running a phase")

    all_devices = await db.get_upgrade_devices(campaign_id)
    by_id = {d["id"]: d for d in all_devices}
    if body.device_ids:
        if any(did not in by_id for did in body.device_ids):
            raise HTTPException(404, "One or more devices were not found in this campaign")
        devices = [by_id[did] for did in dict.fromkeys(body.device_ids)]
        idle = [d["ip_address"] for d in devices if d.get("phase") != "awaiting_commit"]
        if idle:
            raise HTTPException(409, f"Device is not waiting for Commit: {', '.join(idle)}")
    else:
        devices = [d for d in all_devices if d.get("phase") == "awaiting_commit" and not _waits_for_peer(d)]
        if not devices:
            raise HTTPException(409, "No device is waiting for Commit")

    options = json.loads(campaign["options"]) if isinstance(campaign["options"], str) else campaign["options"]
    cred = await _resolve_campaign_credential(
        options.get("credential_id"),
        campaign.get("created_by"),
        session=credential_session(request),
    )
    deferred = not session_owns_credential(session, cred)

    reason = (body.override_reason or "").strip() or None
    if reason is not None and not 10 <= len(reason) <= 500:
        raise HTTPException(400, "The override reason must be 10 to 500 characters")
    not_passed = [d for d in devices if d.get("state_verdict") != "passed"]
    if not_passed and reason is None:
        listed = "; ".join(
            f"{d['ip_address']}: {', '.join(json.loads(d.get('state_reasons') or '[]')) or 'state not compared'}"
            for d in not_passed
        )
        if any(_waits_for_peer(d) for d in not_passed):
            raise HTTPException(409, f"The vPC pair is not healthy ({listed}). Give a reason to upgrade it anyway")
        raise HTTPException(
            409, f"The state comparison did not pass ({listed}). Give an override reason to commit anyway"
        )

    # Two clicks or two servers: only one moves a device to ``committing``.
    claimed = [d for d in devices if await db.claim_upgrade_device_commit(d["id"])]
    if not claimed:
        raise HTTPException(409, "Device is not waiting for Commit")

    image_map_raw = (
        json.loads(campaign["image_map"]) if isinstance(campaign["image_map"], str) else campaign["image_map"]
    )
    image_map = sorted(image_map_raw.items(), key=lambda x: len(x[0]), reverse=True)
    operation_id = await db.create_upgrade_operation(
        campaign_id,
        "commit",
        "running",
        requested_by=requester,
        device_count=len(claimed),
        scheduled_at=None,
        started_at=_utc_now_iso(),
    )
    await db.update_upgrade_campaign(campaign_id, status="running_commit")
    await _audit(
        "upgrades",
        "phase_execute",
        user=user,
        detail=f"Executing commit on campaign {campaign_id} ({len(claimed)} devices)"
        + (f", overriding the state comparison: {reason}" if reason and not_passed else ""),
        correlation_id=_corr_id(request),
    )
    task = asyncio.create_task(
        _run_phase(
            campaign_id,
            "commit",
            claimed,
            device_login(cred),
            image_map,
            options,
            operation_id=operation_id,
            credential_row=cred,
            deferred=deferred,
            override_reason=reason,
            requested_by=requester,
        )
    )
    _track_campaign_task(campaign_id, task, operation_id)
    return {
        "ok": True,
        "phase": "commit",
        "device_count": len(claimed),
        "skipped": [d["id"] for d in devices if d not in claimed],
    }


async def _require_campaign_device(campaign_id: int, device_id: int) -> dict:
    device = await db.get_upgrade_device(device_id)
    if not device or device.get("campaign_id") != campaign_id:
        raise HTTPException(404, "Device not found in this campaign")
    return device


@router.get("/api/upgrades/campaigns/{campaign_id}/devices/{device_id}/state")
@scoped("campaign")
async def get_device_state(campaign_id: int, device_id: int, request: Request):
    """The device's state before its newest reload and after it, what differs,
    the verdict and any override. Readable by whoever may read the campaign;
    that check covers its captures, also of a device added by address only."""
    await _require_campaign(request, campaign_id)
    device = await _require_campaign_device(campaign_id, device_id)

    before, after = await db.get_upgrade_state_captures(device_id)
    before_rows = await db.get_state_capture_states(before["id"], include_address_only=True) if before else []
    after_rows = await db.get_state_capture_states(after["id"], include_address_only=True) if after else []
    if not after_rows:
        after = None  # replaced by a newer read between the two queries
    hosts: list[dict] = []
    if before_rows and after and after["status"] != "running":
        # One device per capture: paired even if its inventory host was
        # deleted between the two.
        paired = [{**after_rows[0], "host_id": before_rows[0]["host_id"]}]
        hosts = await asyncio.to_thread(compare_hosts, before_rows[:1], paired)
        for host in hosts:
            host["hostname"] = host["hostname"] or device.get("hostname") or device.get("ip_address", "")

    override_by = device.get("commit_override_by") or ""
    return {
        "before": before,
        "after": after,
        "hosts": hosts,
        "verdict": device.get("state_verdict") or "",
        "reasons": json.loads(device.get("state_reasons") or "[]"),
        "commit_deadline": device.get("commit_deadline"),
        "override": {"by": override_by, "reason": device.get("commit_override_reason") or ""} if override_by else None,
        # What the design checks covering the device said before and after; null: not compared.
        "design_checks": await change_checks.shown(request, upgrade_device_id=device_id),
        "before_backup_id": before_rows[0]["config_backup_id"] if before_rows else None,
        "after_backup_id": after_rows[0]["config_backup_id"] if after and after_rows else None,
    }


@router.post("/api/upgrades/campaigns/{campaign_id}/devices/{device_id}/install-state")
@scoped("campaign")
async def read_device_install_state(campaign_id: int, device_id: int, request: Request):
    """Read a held device's auto-abort timer again and store when it ends.
    Nothing changes on the switch. Gated like Commit, because it signs in with
    the campaign's credential."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    campaign = await _require_campaign(request, campaign_id, write=True)
    if not NETMIKO_AVAILABLE:
        raise HTTPException(500, "netmiko is not installed")
    if campaign_id in _running_campaigns:
        raise HTTPException(409, "Campaign is already running a phase")
    device = await _require_campaign_device(campaign_id, device_id)
    if device.get("phase") != "awaiting_commit" or _waits_for_peer(device):
        raise HTTPException(409, "Device is not waiting for Commit")

    options = json.loads(campaign["options"]) if isinstance(campaign["options"], str) else campaign["options"]
    cred = await _resolve_campaign_credential(
        options.get("credential_id"),
        campaign.get("created_by"),
        session=credential_session(request),
    )
    ip = device["ip_address"]
    # The same rule as a phase run: the credential goes only to the address
    # the inventory records for the device.
    if device.get("host_id") is not None or device.get("from_inventory"):
        refusal = await recorded_address_refusal(
            device.get("host_id"), ip, cred, deferred=not session_owns_credential(session, cred)
        )
        if refusal:
            raise HTTPException(409, f"Not signed in to {ip}: {refusal}")

    device_type = await _resolve_device_type(device)
    try:
        conn = await _connect_device(ip, device_login(cred), options, device_type=device_type)
    except Exception as exc:
        LOGGER.warning("upgrade %s: timer not read, connection failed: %s", device_id, type(exc).__name__)
        raise HTTPException(502, "Could not connect to the device") from None
    try:
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, device)
        state, note = await _read_install_state(conn, device_type)
    except AssumedTypeError:
        raise HTTPException(409, "The device does not report IOS XE, so its timer was not read") from None
    finally:
        try:
            await asyncio.to_thread(conn.disconnect)
        except Exception as exc:
            LOGGER.debug("Disconnect failed for %s: %s", ip, exc)
    if state is None:
        LOGGER.warning("upgrade %s: install state not read: %s", device_id, note or "not reported by the platform")
        raise HTTPException(502, "The install state could not be read from the device")

    now = datetime.now(UTC)
    deadline, timer = _commit_timer(state, now, get_driver(device_type), device.get("model"))
    if not await db.set_upgrade_commit_timer(device_id, deadline, timer, now.isoformat()):
        raise HTTPException(409, "Device is not waiting for Commit")
    await _emit_device_status(campaign_id, device_id, commit_deadline=deadline)
    await _emit(campaign_id, device_id, "info", f"Timer read by {user}: {timer}", host=ip)
    await _audit(
        "upgrades",
        "upgrade_timer_read",
        user=user,
        detail=f"Read the auto-abort timer of {ip} in campaign {campaign_id}",
        correlation_id=_corr_id(request),
    )
    return {"commit_deadline": deadline, "phase_detail": timer}


@router.post("/api/upgrades/campaigns/{campaign_id}/devices/{device_id}/logic-reset-confirm")
@scoped("campaign")
async def confirm_device_logic_reset(campaign_id: int, device_id: int, request: Request):
    """Record that the manual Logic Reset a Smart-UPS Ultra (UPS ID 1226 /
    1227) needs was done, so Transfer and Activate may run on it."""
    session = _get_session(request)
    user = session.get("user", UNKNOWN_USER) if session else UNKNOWN_USER

    await _require_campaign(request, campaign_id, write=True)
    if campaign_id in _running_campaigns:
        raise HTTPException(409, "Wait for the running step to finish before confirming a Logic Reset")
    device = await db.get_upgrade_device(device_id)
    if not device or device.get("campaign_id") != campaign_id:
        raise HTTPException(404, "Device not found in this campaign")
    try:
        result = await apc_upgrade.confirm_logic_reset(campaign_id, device, user)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    await _audit(
        "upgrades",
        "logic_reset_confirm",
        user=user,
        detail=f"Confirmed the UPS Logic Reset for {device.get('ip_address', '')} in campaign {campaign_id}",
        correlation_id=_corr_id(request),
    )
    return {"ok": True, **result}


# ═════════════════════════════════════════════════════════════════════════════
# WEBSOCKET - Real-time upgrade streaming
# ═════════════════════════════════════════════════════════════════════════════


@ws_router.websocket("/ws/upgrades/{campaign_id}")
@scoped("campaign")
@limit_websocket(LIVE_STREAMS)
async def upgrade_websocket(ws: WebSocket, campaign_id: int):
    """Stream upgrade events to the browser in real-time."""
    # Verify auth before accepting the connection. The token comes from the
    # session cookie only - never a query-string param, which would leak the
    # token into proxy/access logs and browser history. Enforce the same
    # idle/absolute-lifetime, user-existence, and feature checks the other WS
    # endpoints use (fail closed rather than fail open).
    token = ws.cookies.get("session")
    if not token:
        await ws.close(code=4001, reason="Unauthorized")
        return
    session = await verify_ws_session(token, ws)
    if not session:
        await ws.close(code=4001, reason="Unauthorized")
        return
    user = await db.get_user_by_id(session["user_id"])
    if not user:
        await ws.close(code=4001, reason="Unauthorized")
        return
    features = await _get_user_features(user)
    if user.get("role") != "admin" and "upgrades" not in features:
        await ws.close(code=4001, reason="Unauthorized")
        return

    # As the REST get_campaign: the stream is read-only, so every holder of
    # the feature who may read the campaign's devices may follow it.
    if not await db.get_upgrade_campaign(campaign_id):
        await ws.close(code=4001, reason="Unauthorized")
        return
    # Object scope: every device of the campaign must be readable.
    if not await _campaign_visible(await ws_scope(session), campaign_id):
        await ws.close(code=4001, reason="Unauthorized")
        return

    await ws.accept()

    # Send recent historical events as a single batch to avoid keepalive
    # timeouts. The tail is capped (newest-first internally, returned oldest-
    # first); live events stream in afterward, so this is just catch-up context.
    events = await db.get_upgrade_events(campaign_id, limit=1000)
    last_id = events[-1]["id"] if events else 0
    try:
        await ws.send_json(
            {
                "type": "replay_batch",
                "campaign_id": campaign_id,
                "last_event_id": last_id,
                "events": [
                    {
                        "type": "upgrade_event",
                        "campaign_id": campaign_id,
                        "device_id": ev.get("device_id"),
                        "level": ev["level"],
                        "message": ev["message"],
                        "host": ev.get("host", ""),
                        "timestamp": ev["timestamp"],
                        "event_id": ev["id"],
                    }
                    for ev in events
                ],
            }
        )
    except Exception:
        return

    # Subscribe to live events
    async with _campaign_sockets_lock:
        if campaign_id not in _campaign_sockets:
            _campaign_sockets[campaign_id] = []
        _campaign_sockets[campaign_id].append(ws)

    try:
        while True:
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=120)
            except TimeoutError:
                # Send ping to detect dead connections
                try:
                    await ws.send_json({"type": "ping"})
                except Exception:
                    break
    except WebSocketDisconnect as exc:
        LOGGER.debug("upgrade WS disconnected for campaign %s: %s", campaign_id, exc)
    finally:
        async with _campaign_sockets_lock:
            sockets = _campaign_sockets.get(campaign_id, [])
            if ws in sockets:
                sockets.remove(ws)


# ═════════════════════════════════════════════════════════════════════════════
# UPGRADE ENGINE - Core Netmiko logic ported from iosxe_upgrade.py
# ═════════════════════════════════════════════════════════════════════════════


async def _run_phase(
    campaign_id,
    phase,
    devices,
    credentials,
    image_map,
    options,
    operation_id=None,
    *,
    credential_row: dict | None = None,
    deferred: bool = False,
    override_reason: str | None = None,
    requested_by: str = "",
):
    """Orchestrate a phase across all devices with concurrency control.

    ``credential_row``: the stored credential ``credentials`` came from.
    When it is shared (the service or default credential), a device of an
    inventory host is signed in to only when the host's stored row, read
    as the device's turn comes, holds its address as confirmed
    (``managed_targets.recorded_address_refusal``); otherwise the device
    fails with the reason and the others continue. ``deferred``: the run
    is scheduled or was started by someone other than the credential's
    owner; a user's own credential is then checked the same way, and the
    host's address must be confirmed or set by the credential's owner. A
    device added from inventory whose host was deleted since
    (``from_inventory``) fails the same way. An address typed into the
    campaign is not checked: only the owner of a campaign's personal
    credential can type one into it (an admin's edit that keeps the
    credential is refused), and a campaign that runs with a service
    credential is an admin's. ``override_reason`` and ``requested_by`` are
    for Commit (``commit_devices``) and for a Verify that accepts a failed
    state comparison."""
    max_workers = min(options.get("parallel", 4), 8)
    status_key = _phase_status_key(phase)
    phase_name = _phase_label(phase)

    await _emit(
        campaign_id,
        None,
        "info",
        f"Starting {phase_name} phase for {len(devices)} device(s) (max {max_workers} concurrent)",
    )

    if phase == "activate" and _saved_without_verify(options):
        await _emit(
            campaign_id,
            None,
            "info",
            "This campaign was saved with 'Verify upgrade after reboot' off. "
            "It is now verified, and held before commit on a platform that has a commit to hold.",
        )

    async def _sign_in_refusal(dev) -> str:
        """Why the credential must not go to the device's address, or ``""``."""
        # A device added as an inventory host stays one when the host is
        # deleted (host_id NULL); only an address typed into the campaign is
        # exempt.
        if dev.get("host_id") is None and not dev.get("from_inventory"):
            return ""
        refusal = await recorded_address_refusal(
            dev.get("host_id"), dev["ip_address"], credential_row, deferred=deferred
        )
        if not refusal:
            return ""
        hint = (
            "An admin confirms the address on the Inventory page."
            if ADDRESS_AWAITING_CONFIRMATION in refusal
            else "Edit the campaign so its devices match the inventory."
        )
        which = "the shared credential" if credential_is_shared(credential_row) else "the owner's personal credential"
        return f"Not signed in with {which}: {refusal}. {hint}"

    semaphore = asyncio.Semaphore(max_workers)
    image_platforms = {i["filename"]: _with_version(i).get("platform") for i in await db.get_all_upgrade_images()}

    async def _process_device(dev):
        if dev.get(status_key) == "cancelled":
            await _emit(
                campaign_id,
                dev["id"],
                "warn",
                f"Skipping {phase_name} phase; device was cancelled",
                host=dev["ip_address"],
            )
            return
        async with semaphore:
            try:
                latest = await db.get_upgrade_device(dev["id"])
                if latest and latest.get(status_key) == "cancelled":
                    await _emit(
                        campaign_id,
                        dev["id"],
                        "warn",
                        f"Skipping {phase_name} phase; device was cancelled",
                        host=dev["ip_address"],
                    )
                    return
                # A device held for Commit: only Commit and Check status run
                # on it, so nothing commits it past its comparison (or
                # reinstalls under it).
                # A vPC pair's second switch was not touched: Activate looks at
                # the pair again, and starts only when it is healthy now.
                waits_for_peer = _waits_for_peer(latest or dev)
                if (
                    phase not in _HOLD_SAFE_PHASES
                    and (latest or dev).get("phase") in _HELD_PHASES
                    and not (waits_for_peer and phase == "activate")
                ):
                    text = _PAIR_WAITS if waits_for_peer else _WAITING_FOR_COMMIT
                    await _emit(campaign_id, dev["id"], "warn", text, host=dev["ip_address"])
                    return
                refusal = await _sign_in_refusal(dev)
                if refusal:
                    await _fail_upgrade_device(
                        campaign_id, dev["id"], dev["ip_address"], refusal, status_keys=(status_key,)
                    )
                    return
                device_images = image_map
                if phase not in ("commit", "cpld", "epld"):
                    device_type = await _resolve_device_type(dev)
                    refusal = upgrade_refusal(device_type)
                    if refusal:
                        await _fail_upgrade_device(
                            campaign_id, dev["id"], dev["ip_address"], refusal, status_keys=(status_key,)
                        )
                        return
                    device_images = _images_for_device(image_map, image_platforms, device_type)
                if phase == "commit":
                    await _device_commit(
                        campaign_id, dev, credentials, options, override_reason=override_reason, user=requested_by
                    )
                elif phase == "epld":
                    await _device_epld(campaign_id, dev, credentials, options, _sign_in_refusal)
                elif phase == "cpld":
                    # Supervisor CPLD: never handed to the UPS flow.
                    if await apc_upgrade.is_ups_device(dev):
                        await _cpld_finish(
                            campaign_id,
                            dev["id"],
                            dev["ip_address"],
                            "skipped",
                            "Skipped - not applicable: a UPS has no supervisor CPLD",
                            "info",
                            "cpld_not_applicable",
                        )
                    else:
                        await _device_cpld(campaign_id, dev, credentials, image_map, options)
                elif await apc_upgrade.is_ups_device(dev):
                    # APC Smart-UPS: same phases through the NMC CLI + SCP.
                    await apc_upgrade.run_device_phase(phase, campaign_id, dev, credentials, device_images, options)
                elif phase == "prestage":
                    await _device_prestage(campaign_id, dev, credentials, device_images, options)
                elif phase == "transfer":
                    await _device_transfer(campaign_id, dev, credentials, device_images, options)
                elif phase == "activate":
                    await _device_activate(campaign_id, dev, credentials, device_images, options)
                elif phase == "verify":
                    await _device_verify(
                        campaign_id,
                        dev,
                        credentials,
                        device_images,
                        options,
                        override_reason=override_reason,
                        user=requested_by,
                    )
                elif phase == "verify_prestage":
                    await _device_verify_prestage(campaign_id, dev, credentials, device_images, options)
            except asyncio.CancelledError:
                if phase == "commit" and dev.get("pair_state") == PAIR_WAITING:
                    await db.update_upgrade_device(
                        dev["id"], activate_status="cancelled", verify_status="cancelled", phase="cancelled"
                    )
                elif phase == "commit":
                    # Not known whether the commit went out: the device waits
                    # again, and the next Commit reads the switch first.
                    await db.update_upgrade_device(dev["id"], verify_status="pending", phase="awaiting_commit")
                else:
                    await db.update_upgrade_device(dev["id"], **{status_key: "cancelled", "phase": "cancelled"})
                raise
            except Exception as e:
                LOGGER.error("Unhandled error on device %s: %s", dev["ip_address"], e, exc_info=True)
                await db.update_upgrade_device(
                    dev["id"],
                    **{
                        status_key: "failed",
                        "phase": "failed",
                        "error_message": str(e)[:1000],
                    },
                )
                await _emit(campaign_id, dev["id"], "error", f"Unhandled error: {str(e)[:500]}", host=dev["ip_address"])

    async def _compare_first_peer(dev) -> None:
        """The pair's second switch now runs the target: the first one, which
        waited for that, gets its full comparison."""
        row = await db.get_upgrade_device(dev["id"]) or {}
        if row.get("pair_state") not in (PAIR_PASSED, PAIR_LOST):
            return
        for first in await db.get_upgrade_devices(campaign_id):
            if first["pair_key"] != row["pair_key"] or first["pair_state"] != PAIR_PENDING:
                continue
            async with semaphore:
                refusal = await _sign_in_refusal(first)
                if refusal:
                    await _emit(campaign_id, first["id"], "warn", refusal, host=first["ip_address"])
                else:
                    await _device_verify(campaign_id, first, credentials, [], options)

    async def _process_unit(unit) -> None:
        pair_key = unit[0].get("pair_key") if phase in ("activate", "commit", "epld") else ""
        # Commit answers for its second switch with the verify column, but the
        # step that fails there is Activate.
        failed_step = "epld_status" if phase == "epld" else "activate_status"
        if not pair_key:
            for dev in unit:
                await _process_device(dev)
            return

        async def tell_waiting() -> None:
            for dev in unit:
                await _emit(
                    campaign_id, dev["id"], "info", "Waiting: its vPC pair is being upgraded", host=dev["ip_address"]
                )

        async def not_locked(devs) -> None:
            for dev in devs:
                await _fail_upgrade_device(
                    campaign_id, dev["id"], dev["ip_address"], _PAIR_NOT_LOCKED, status_keys=(failed_step,)
                )

        async with _pair_held(pair_key, tell_waiting) as hold:
            if hold is None:
                await not_locked(unit)
                return
            if len(unit) > 2:
                for dev in unit:
                    await _fail_upgrade_device(
                        campaign_id,
                        dev["id"],
                        dev["ip_address"],
                        "More than two devices report this vPC domain, so its peers cannot be told apart. "
                        "Upgrade each pair in a campaign of its own",
                        status_keys=(failed_step,),
                    )
                return
            if unit[0].get("pair_untouched") and not await _read_state_before_pair(
                campaign_id, unit, credentials, options, semaphore
            ):
                return
            first, *later = unit
            await _process_device(first)
            for dev in later:
                row = await db.get_upgrade_device(first["id"]) or first
                if row[failed_step] == "failed":
                    await _fail_upgrade_device(
                        campaign_id,
                        dev["id"],
                        dev["ip_address"],
                        _epld_peer_failed(row)
                        if phase == "epld"
                        else f"Its vPC peer {_device_name(row)} did not upgrade cleanly",
                        status_keys=(failed_step,),
                    )
                    return
                if phase == "epld" and row["epld_status"] not in ("completed", "skipped"):
                    lacks = [f"{_device_name(row)} goes first and has not passed Upgrade EPLD"]
                    await _hold_epld(campaign_id, dev["id"], dev["ip_address"], lacks)
                    return
                # The first switch took long enough to lose the lock. Taken
                # again here, all that this switch's step reads is read under it.
                if not await hold.held() and not await _take_pair_lock(hold, tell_waiting):
                    await not_locked([dev])
                    return
                await _process_device(dev)
            if phase != "epld":
                await _compare_first_peer(unit[-1])

    async def _usable(dev) -> bool:
        """Whether this run may sign in to the device at all."""
        latest = await db.get_upgrade_device(dev["id"]) or dev
        return latest.get(status_key) != "cancelled" and not await _sign_in_refusal(dev)

    units = [[d] for d in devices]
    if phase in ("activate", "epld"):
        units = await _plan_pairs(campaign_id, devices, credentials, options, _usable, semaphore, phase)
    tasks = [asyncio.create_task(_process_unit(unit)) for unit in units]

    try:
        await asyncio.gather(*tasks, return_exceptions=True)
    except asyncio.CancelledError:
        for t in tasks:
            t.cancel()
        if operation_id is not None:
            await db.update_upgrade_operation(
                operation_id,
                status="cancelled",
                completed_at=_utc_now_iso(),
                error_message=f"{phase_name} phase cancelled",
            )
        raise

    # Update campaign status
    all_devs = await db.get_upgrade_devices(campaign_id)
    final_status = _derive_stale_phase_status(phase, all_devs)
    failed = sum(1 for d in all_devs if d.get(status_key) == "failed")
    cancelled = sum(1 for d in all_devs if d.get(status_key) == "cancelled")
    completed = sum(1 for d in all_devs if d.get(status_key) == "completed")
    skipped = sum(1 for d in all_devs if d.get(status_key) == "skipped")
    total = len(all_devs)

    await db.update_upgrade_campaign(campaign_id, status=final_status)
    if operation_id is not None:
        error_message = ""
        if failed or cancelled:
            error_message = f"{phase_name} phase completed with {failed} failed and {cancelled} cancelled device(s)."
        await db.update_upgrade_operation(
            operation_id,
            status=final_status,
            device_count=total,
            succeeded=completed,
            failed=failed,
            cancelled=cancelled,
            completed_at=_utc_now_iso(),
            error_message=error_message,
        )
    level = "success" if failed == 0 and cancelled == 0 else "warn"
    await _emit(
        campaign_id,
        None,
        level,
        f"{phase_name} phase complete: {completed}/{total} succeeded, {failed} failed, {cancelled} cancelled"
        + (f", {skipped} not applicable" if skipped else ""),
    )

    # Small delay to ensure all _emit() DB writes are flushed before the
    # frontend reloads and replays history
    await asyncio.sleep(0.5)

    # Notify WebSocket clients
    await _broadcast_upgrade_event(
        campaign_id,
        {
            "type": "campaign_complete",
            "campaign_id": campaign_id,
            "status": final_status,
            "phase": phase,
        },
    )


# Prompt-return budget for ``install add``.  A standalone Cat9k unpacks
# a ~1.2 GB image in 5-10 minutes; a dual-sup chassis also copies every
# package to the standby's bootflash inside the same command, which
# roughly doubles it on a loaded 9410R.
DEFAULT_INSTALL_ADD_TIMEOUT = 1200
REDUNDANT_INSTALL_ADD_TIMEOUT = 2400

# Reboot windows for a plain (non-ISSU) ``install activate``.  A
# fully-populated 9400/9600 with two sups reloads both sups and every
# linecard together and can take 15-20 minutes to answer SSH again,
# versus ~5-10 for a fixed-config 9300.
DEFAULT_VERIFY_WAIT = 1200
REDUNDANT_VERIFY_WAIT = 2400
DEFAULT_DOWN_TIMEOUT = 300
REDUNDANT_DOWN_TIMEOUT = 600

# A stack runs the package checks and provisioning of ``install activate``
# on every member before it reloads, with the SSH session still open: about
# 3 minutes a member was seen on a 4-member 9300 stack (11 to 12 minutes in
# all).  The budget is several times that, so a slow member, slow flash or
# a full stack of 8 is still read to its end: 4 members get 42 minutes, 8
# get 74.  A failure line or the session closing ends the wait at once, so
# the width only costs time when the switch is silent and still connected.
STACK_DOWN_TIMEOUT_BASE = 600
STACK_MEMBER_DOWN_TIMEOUT = 480

# ISSU: standby reloads onto the new image, SSO switchover drops our
# session, then the old active reloads as the new standby.
ISSU_VERIFY_WAIT = 3600
ISSU_DOWN_TIMEOUT = 1800
# After the switchover ``install commit`` must not run until the former
# active is back as STANDBY HOT - committing mid-ISSU aborts the
# operation and the chassis rolls back.
ISSU_STANDBY_WAIT = 1800
ISSU_STANDBY_CHECK_INTERVAL = 30

# After the reload answers SSH, how long the activate waits for every line
# card and supervisor (and stack member) to come back healthy before it
# gives up without sending ``install commit``.  A chassis with line cards
# or a second supervisor takes longer: line card firmware upgrades on the
# first boot of a new release run after the supervisor is up.
CHASSIS_HEALTH_WAIT = 1200
REDUNDANT_CHASSIS_HEALTH_WAIT = 1800
CHASSIS_HEALTH_CHECK_INTERVAL = 30

# An install that runs on in the background (IOS-XR): how often it is asked
# after, how long the campaign may give it, and how many answers in a row
# without a running install mean that no reload is coming.
INSTALL_POLL_INTERVAL = 60
INSTALL_TIMEOUT_MIN = 60
INSTALL_TIMEOUT_MAX = 7200
INSTALL_QUIET_POLLS = 5
# Its ``install commit`` runs in the background too.
COMMIT_SETTLE_WAIT = 600
COMMIT_SETTLE_INTERVAL = 10

# For a switch that boots what boot-config names: no ROMMON or CPLD there.
_DO_NOT_POWER_CYCLE_BOOT_IMAGE = (
    "Do not power cycle the switch while it reloads: the first boot on a new release takes longer and "
    "must not be interrupted. Watch progress on the console."
)

_DO_NOT_POWER_CYCLE = (
    "Do not power cycle the switch while it reloads: the first boot on a new release can upgrade "
    "ROMMON/CPLD and line card firmware, which takes extra minutes and must not be interrupted. "
    "Watch progress on the console."
)

# How long the activate command waits for its prompt, and how often the
# channel is read afterwards while the switch is still working on it.
ACTIVATE_READ_TIMEOUT = 120
ACTIVATE_REPLY_POLL_INTERVAL = 3
# How long the output must have stopped before its last line can be a question.
ACTIVATE_QUESTION_QUIET = 120
# How long an install that was given its go-ahead may run before it reloads
# the switch or ends (NX-OS copies the image to the standby, and upgrades BIOS
# and EPLD, in that time). Cisco states no figure.
PROMPTED_INSTALL_TIMEOUT = 3600


def _activate_down_timeouts(issu: bool, redundant: bool, stack_members: int) -> tuple[int, int]:
    """``(down_timeout, offline_cap)`` for an activate.

    ``down_timeout`` bounds reading a still-running activate plus the wait
    for the switch to go offline; a stack of two or more members widens it
    by its member count (``STACK_MEMBER_DOWN_TIMEOUT``).  ``offline_cap`` is
    the most of it the offline wait alone may use: the window without the
    stack allowance, so a stack that never reloads is not waited on for the
    whole widened budget.
    """
    if issu:
        base = ISSU_DOWN_TIMEOUT
    elif redundant:
        base = REDUNDANT_DOWN_TIMEOUT
    else:
        base = DEFAULT_DOWN_TIMEOUT
    if stack_members > 1:
        return max(base, STACK_DOWN_TIMEOUT_BASE + STACK_MEMBER_DOWN_TIMEOUT * stack_members), base
    return base, base


def _install_add_timeout(options: dict, redundant: bool) -> int:
    """Resolve the ``install add`` prompt budget for this device."""
    explicit = options.get("install_add_timeout")
    if explicit:
        return int(explicit)
    return REDUNDANT_INSTALL_ADD_TIMEOUT if redundant else DEFAULT_INSTALL_ADD_TIMEOUT


async def _probe_redundancy(conn, device_type: str) -> dict | None:
    """Best-effort ``show redundancy`` read for the transfer phase.

    Returns the parsed dict, or ``None`` when the platform has no
    redundancy concept *or* the read failed - a flaky ``show
    redundancy`` must never block a transfer on its own.  Callers use
    it to widen timeouts and to run ``_transfer_standby_gate``.
    """
    try:
        return await _check_redundancy(conn, device_type)
    except Exception:
        return None


async def _transfer_standby_gate(campaign_id, dev_id, ip, device_type, red, options) -> str | None:
    """Refuse ``install add`` on a redundant chassis whose standby isn't HOT.

    In install mode the add step copies every unpacked package to the
    standby's bootflash.  With the peer STANDBY COLD / absent that
    sync silently doesn't happen, the transfer phase reports success,
    and the operator only finds out at activate time (which the
    redundancy gate there refuses).  Catching it here saves the 30-60
    minute SCP + unpack.  Only meaningful on platforms with a discrete
    prestage step.  Only ``allow_degraded_chassis`` downgrades it to a
    warning; ``skip_health_check`` skips the Prestage health check and
    nothing else.  Returns an error string to abort on, else None.
    """
    if not red or not red.get("redundant") or red.get("standby_hot"):
        return None
    if not get_driver(device_type).upgrade_has_discrete_prestage():
        return None
    peer = red.get("peer_state") or "unknown"
    problem = (
        f"Standby is {peer}, not STANDBY HOT - install add would not sync packages to it and activate would be refused"
    )
    if options.get("allow_degraded_chassis"):
        await _emit(campaign_id, dev_id, "warn", f"Proceeding despite: {problem} (allow_degraded_chassis set)", host=ip)
        return None
    return problem


async def _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type) -> str | None:
    """Refuse install-mode verbs on a BUNDLE-mode IOS-XE box.

    ``install add`` / ``install activate`` only work when the switch
    booted from ``packages.conf`` (INSTALL mode).  A chassis still
    booting the monolithic .bin (BUNDLE mode) errors out with an
    unhelpful message part-way through the transfer phase, so this
    reads the mode column of ``show version`` first.  Returns an error
    string to abort on, or None to proceed.  Platforms whose driver
    has no boot-mode concept, and an unparseable mode, both proceed -
    only a positive BUNDLE reading blocks.

    Every caller runs it before work the mode decides (prestage, before
    the transfer copy, activate, the status check), and the mode read is
    recorded on the device (``boot_mode``) for the campaign table.
    """
    driver = get_driver(device_type)
    try:
        show_cmd = driver.upgrade_boot_mode_show_command()
    except DriverCapabilityError:
        return None
    try:
        output = await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=60)
        mode = driver.parse_boot_mode(output or "")
    except DriverCapabilityError:
        return None
    except Exception as exc:
        await _emit(campaign_id, dev_id, "warn", f"Boot mode check failed ({exc}) - continuing", host=ip)
        return None
    await db.update_upgrade_device(dev_id, boot_mode=mode or "")
    await _emit_device_status(campaign_id, dev_id, boot_mode=mode or "")
    if mode == "bundle":
        return (
            "Device is booted in BUNDLE mode - install-mode upgrade verbs will fail. "
            "Convert to INSTALL mode first (install add file <image> activate commit "
            "from a bundle boot, or boot flash:packages.conf) and re-run."
        )
    if mode == "install":
        await _emit(campaign_id, dev_id, "info", "Boot mode: INSTALL", host=ip)
    else:
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            "Boot mode could not be determined from show version - assuming INSTALL mode",
            host=ip,
        )
    return None


# ── Chassis checks (``show boot``, ``show module``, environment) ────────────
#
# Same pattern as the boot-mode gate: the driver names the command and
# parses it; a platform without the capability skips the check, a failed
# read or an unrecognised reply proceeds with a warning, and only a
# positively bad reading blocks.


async def _read_upgrade_show(conn, device_type, show_name: str, parse_name: str) -> tuple[dict | None, str]:
    """Run a driver show command and parse it.

    Returns ``(parsed, "")`` when recognised, ``(None, "")`` when the
    platform has no such capability, and ``(None, reason)`` when the read
    failed or the reply was not recognised.
    """
    driver = get_driver(device_type)
    try:
        show_cmd = getattr(driver, show_name)()
    except DriverCapabilityError:
        return None, ""
    try:
        output = await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=60)
        parsed = getattr(driver, parse_name)(output or "")
    except DriverCapabilityError:
        return None, ""
    except Exception as exc:
        return None, f"{show_cmd} failed ({exc})"
    if not parsed:
        return None, f"{show_cmd} reply not recognised"
    return parsed, ""


def _boot_scope_label(scope: str) -> str:
    if scope == "active":
        return "Active supervisor"
    if scope == "standby":
        return "Standby supervisor"
    return scope[:1].upper() + scope[1:]


def _boot_var_problems(state: dict, *, install_mode: bool = True) -> tuple[list[str], list[str]]:
    """Blocking problems and warnings in parsed boot variables.

    The activated packages are only booted when the BOOT variable names
    the provisioning file (``packages.conf``), manual boot is off, and the
    config register neither stops at ROMMON (boot field 0) nor ignores
    the startup configuration (bit 0x40).  A platform without install mode
    (classic IOS) boots an image file, so the file is not judged there.
    """
    problems: list[str] = []
    warnings: list[str] = []
    for entry in state.get("entries") or []:
        label = _boot_scope_label(str(entry.get("scope") or "switch"))
        boot = str(entry.get("boot") or "")
        if not install_mode:
            pass
        elif not boot:
            problems.append(f"{label}: BOOT variable is empty, so the reload would not boot the activated packages")
        elif not boot.lower().endswith(".conf"):
            problems.append(
                f"{label}: BOOT variable is {boot}, not a .conf file, so the reload would boot that image and "
                "ignore the activated packages (set 'boot system' to packages.conf)"
            )
        elif not boot.lower().rsplit(":", 1)[-1].lstrip("/").endswith("packages.conf"):
            warnings.append(
                f"{label}: BOOT variable is {boot}, not packages.conf; check it is the file install updates"
            )
        if entry.get("manual_boot") is True:
            problems.append(
                f"{label}: manual boot is enabled, so the switch would stop at ROMMON after the reload "
                "(configure 'no boot manual')"
            )
        creg = entry.get("config_register")
        if creg:
            try:
                value = int(str(creg), 16)
            except ValueError:
                continue
            if value & 0xF == 0:
                problems.append(f"{label}: configuration register {creg} boots to ROMMON (boot field 0)")
            if value & 0x40:
                problems.append(f"{label}: configuration register {creg} ignores the startup configuration (0x40 set)")
    return problems, warnings


async def _boot_vars_gate(conn, campaign_id, dev_id, ip, device_type, upgrade_state=None) -> str | None:
    """Refuse work that ends in a reload when the boot variables would not
    boot the activated packages.  No option overrides it: a switch that
    stops at ROMMON or boots the old .bin is an outage, not a degraded
    chassis.  ``upgrade_state`` (``_read_image_file_state``) already holds
    them.  Returns an error string to abort on, else None."""
    if upgrade_state is not None:
        state, note = upgrade_state.boot or None, "the boot variable reply was not recognised"
    else:
        state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    if state is None:
        if note:
            await _emit(campaign_id, dev_id, "warn", f"Boot variable check skipped: {note} - continuing", host=ip)
        return None
    problems, warnings = _boot_var_problems(state, install_mode=get_driver(device_type).upgrade_has_discrete_prestage())
    for warning in warnings:
        await _emit(campaign_id, dev_id, "warn", warning, host=ip)
    if problems:
        return "Boot variables would not boot the new release: " + "; ".join(problems)
    shown = ", ".join(
        f"{_boot_scope_label(str(e.get('scope') or 'switch'))} {e.get('boot') or 'not set'}"
        for e in state.get("entries") or []
    )
    await _emit(campaign_id, dev_id, "info", f"Boot variables OK ({shown})", host=ip)
    return None


# A module software column that is a dotted release (``17.15.05``), as
# opposed to a build stamp a provisioned in-chassis standby can show.
_MODULE_RELEASE = re.compile(r"^\d+\.\d+\.\d+")


def _module_on_other_release(sw: str, expected: str, device_type: str) -> bool:
    """Whether a module positively shows another release than the target."""
    if get_driver(device_type).implements("upgrade_running_version"):
        return bool(sw) and not _runs_release(sw, expected, device_type)
    return bool(_MODULE_RELEASE.match(sw)) and not _same_release(sw, expected)


def _module_key(mod: dict) -> tuple:
    return (mod.get("chassis"), mod.get("slot"))


def _module_label(mod: dict, modular: bool) -> str:
    model = f" ({mod['model']})" if mod.get("model") else ""
    if mod.get("chassis") is not None:
        return f"Switch {mod['chassis']} slot {mod.get('slot')}{model}"
    if modular:
        return f"Slot {mod.get('slot')}{model}"
    return f"Switch {mod.get('slot')}{model}"


def _module_status_ok(mod: dict) -> bool:
    status = str(mod.get("status") or "").strip().lower()
    if status == "ok":
        return True
    # The fourth supervisor of a quad-sup pair idles as Provisioned.
    return status == "provisioned" and str(mod.get("role") or "").startswith("inchassis")


def _module_unhealthy(mod: dict) -> bool:
    return mod.get("status") is not None and not _module_status_ok(mod)


def _supervisors_without_standby(modules: list[dict]) -> int:
    """The supervisor count when two or more are installed and none has
    the standby role, else 0."""
    supervisors = sum(1 for m in modules if m.get("supervisor"))
    if supervisors >= 2 and not any(m.get("role") == "standby" for m in modules):
        return supervisors
    return 0


def _single_supervisor_problem(state: dict | None, baseline: dict | None = None) -> str | None:
    """The problem text when a modular chassis shows only one supervisor.

    A 9400/9600 chassis is deployed with two supervisors; with one,
    ``show redundancy`` reports Simplex and the chassis would otherwise
    pass as a healthy standalone.  A StackWise Virtual pair (modules
    carry a chassis number) normally has one supervisor per chassis and
    is not flagged.  With ``baseline``: a chassis that already had one
    supervisor then is not flagged again.
    """

    def _lone_supervisor(st: dict | None) -> dict | None:
        if not st or not st.get("modular"):
            return None
        modules = st.get("modules") or []
        if any(m.get("chassis") is not None for m in modules):
            return None
        supervisors = [m for m in modules if m.get("supervisor")]
        return supervisors[0] if len(supervisors) == 1 else None

    sup = _lone_supervisor(state)
    if sup is None or _lone_supervisor(baseline) is not None:
        return None
    chassis = (state or {}).get("chassis_type") or "modular chassis"
    return (
        f"Only one supervisor detected (slot {sup.get('slot')}); a {chassis} needs two for redundancy - "
        "the second supervisor slot is empty or not recognised"
    )


def _module_problems(
    state: dict | None,
    expected_version: str | None = None,
    baseline: dict | None = None,
    device_type: str = "cisco_xe",
) -> list[str]:
    """What is wrong with the modules in a parsed ``show module``.

    - a module whose status is shown and is not ``ok``;
    - two or more supervisors but none in the standby role (a dead second
      supervisor makes ``show redundancy`` report Simplex, so the chassis
      would otherwise pass as standalone);
    - a modular chassis (not a StackWise Virtual pair) with only one
      supervisor (``_single_supervisor_problem``);
    - with ``expected_version``: a module on another release, as
      ``device_type`` spells and compares releases;
    - with ``baseline`` (the state before the reload): a module present
      then and missing now.  A module already unhealthy in the baseline
      is exempt from the status and version checks, and a chassis that
      had no standby supervisor then is not failed for having none now,
      so a chassis knowingly activated degraded is not failed for the
      same fault.
    """
    if not state:
        return []
    modular = bool(state.get("modular"))
    modules = state.get("modules") or []
    base_modules = (baseline or {}).get("modules") or []
    exempt = {_module_key(m) for m in base_modules if _module_unhealthy(m)}
    problems: list[str] = []
    for mod in modules:
        if _module_key(mod) in exempt:
            continue
        label = _module_label(mod, modular)
        if _module_unhealthy(mod):
            problems.append(f"{label} is {mod.get('status')}")
        sw = str(mod.get("sw") or "")
        if expected_version and _module_on_other_release(sw, expected_version, device_type):
            problems.append(f"{label} runs {sw}, not {expected_version}")
    # Already without a standby before the reload: the same exemption.
    supervisors = _supervisors_without_standby(modules)
    if supervisors and not _supervisors_without_standby(base_modules):
        problems.append(f"{supervisors} supervisors installed but none is in the standby role")
    single = _single_supervisor_problem(state, baseline)
    if single:
        problems.append(single)
    present = {_module_key(m) for m in modules}
    for mod in base_modules:
        if _module_key(mod) not in present:
            problems.append(f"{_module_label(mod, modular)} was present before the reload and is missing now")
    return problems


async def _module_gate(conn, campaign_id, dev_id, ip, device_type, issu, options) -> tuple[str | None, dict | None]:
    """Pre-activate ``show module`` check.

    Returns ``(error, state)``; ``state`` is kept as the baseline the
    post-reload wait compares against.  ``allow_degraded_chassis``
    downgrades the problems to a warning, except for ISSU, which needs
    every module healthy.
    """
    state, note = await _read_upgrade_show(conn, device_type, "upgrade_module_show_command", "parse_module_state")
    if state is None:
        if note and get_driver(device_type).implements("upgrade_impact_problem"):
            return f"Module check failed: {note}", None
        if note:
            await _emit(campaign_id, dev_id, "warn", f"Module check skipped: {note} - continuing", host=ip)
        return None, None
    if state.get("refusal"):
        return state["refusal"], state
    problems = _module_problems(state)
    if not problems:
        await _emit(campaign_id, dev_id, "info", f"Modules: {len(state.get('modules') or [])} ok", host=ip)
        return None, state
    if options.get("allow_degraded_chassis") and not issu:
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"Proceeding despite: {'; '.join(problems)} (allow_degraded_chassis set; "
            "these modules are not checked again after the reload)",
            host=ip,
        )
        return None, state
    return (
        f"Module check failed: {'; '.join(problems)}. Fix the chassis before activating, or turn on "
        "'Allow a degraded chassis' in the campaign to activate anyway",
        state,
    )


async def _read_stack_members(conn) -> dict[str, str] | None:
    """``show switch`` member states; None when the read failed."""
    try:
        output = await asyncio.to_thread(conn.send_command, "show switch", read_timeout=30)
    except Exception as exc:
        LOGGER.debug("show switch failed: %s", exc)
        return None
    return parse_stack_members(output)


def _members_in(state: dict | None) -> dict[str, str]:
    """The stack members in a state read from a VSF stack, by number."""
    items = ((state or {}).get("stack") or {}).get("items") or {}
    return {name.removeprefix("member "): value for name, value in items.items() if name.startswith("member ")}


async def _read_vsf_members(conn, device_type) -> tuple[str, dict[str, str] | None]:
    """``(show vsx status, members)`` read as the state snapshots read them;
    the members are None when a read failed or a ``show vsf`` answer names
    none, and ``{}`` on a switch without VSF."""
    outputs: dict[str, tuple[str, str]] = {}
    for command in get_driver(device_type).show_commands.state["stack"]:
        try:
            outputs[command] = (await asyncio.to_thread(conn.send_command, command, read_timeout=60) or "", "")
        except Exception as exc:
            LOGGER.debug("%s failed: %s", command, exc)
            return "", None
    vsf = outputs["show vsf"][0]
    vsx = outputs.get("show vsx status", ("", ""))[0]  # AOS-Switch has no VSX
    members = _members_in(parse_state(device_type, outputs, ["stack"]))
    if not members and vsf.strip() and not command_rejected(vsf) and not _NO_VSF.search(vsf):
        return vsx, None
    return vsx, members


_NO_VSF = re.compile(r"\bnot (?:configured|enabled|supported|present)\b", re.IGNORECASE)


async def _environment_problems(conn, device_type, *, strict: bool = False) -> list[str]:
    """Power supply / fan readings that are positively bad ([] when none or
    no capability). ``strict``: a read that fails raises."""
    driver = get_driver(device_type)
    try:
        commands = driver.upgrade_environment_show_commands()
    except DriverCapabilityError:
        return []
    outputs: dict[str, str] = {}
    for command in commands:
        try:
            outputs[command] = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
        except Exception as exc:
            if strict:
                raise
            LOGGER.debug("%s failed: %s", command, exc)
    try:
        return list(driver.parse_environment_state(outputs).get("problems") or [])
    except DriverCapabilityError:
        return []


def _standby_name(modules: dict | None, stack_members: int = 0) -> str:
    """What the redundancy peer is called in a message: ``standby switch``
    on a stack (its standby member also reports STANDBY HOT, but it has no
    supervisor), ``standby supervisor`` when ``show module`` lists one,
    else plain ``standby``."""
    if stack_members > 1:
        return "standby switch"
    if any(m.get("supervisor") for m in (modules or {}).get("modules") or []):
        return "standby supervisor"
    return "standby"


class _PackageBaseline(NamedTuple):
    """What a device with the package checks must be again after its reload."""

    driver: Driver
    members: int = 1
    problems: tuple[str, ...] = ()  # bad supplies, fans and alarms accepted before it
    rollback: str = ""  # how to go back by hand, for a failure message


async def _package_members_problem(conn, package: Driver, members: int, expected_version: str) -> str:
    """The members that are missing or on another release, or ``""``."""
    outputs = {
        command: str(await asyncio.to_thread(conn.send_command, command, read_timeout=60) or "")
        for command in package.upgrade_members_commands(members=members)
    }
    return package.upgrade_members_problem(outputs, expected_version, members=members)


async def _package_outstanding(conn, device_type, package: _PackageBaseline, expected_version: str) -> list[str]:
    """Members that are missing or on another release, and supplies, fans or
    major alarms that were not bad before the reload."""
    try:
        problem = await _package_members_problem(conn, package.driver, package.members, expected_version)
        environment = await _environment_problems(conn, device_type, strict=True)
    except Exception as exc:
        return [f"the device did not answer ({exc})"]
    return ([problem] if problem else []) + [p for p in environment if p not in package.problems]


async def _chassis_outstanding(
    conn,
    device_type,
    *,
    expected_version: str | None,
    standby: str,
    baseline_modules: dict | None = None,
    baseline_stack: dict[str, str] | None = None,
    package: _PackageBaseline | None = None,
) -> tuple[list[str], dict | None, dict | None]:
    """One read of the chassis after a reload: ``(problems, modules, red)``.

    ``standby`` is ``"required"`` (it was STANDBY HOT before the reload,
    so anything else, including a failed read, is outstanding),
    ``"if_redundant"`` (only a redundant chassis' peer must be HOT) or
    ``"skip"``.  A module or stack read that fails is outstanding only
    when the same read worked before the reload.
    """
    problems: list[str] = []
    red: dict | None = None
    standby_peer = ""  # the peer's state when it is not STANDBY HOT and must be
    if standby != "skip":
        try:
            red = await _check_redundancy(conn, device_type)
        except Exception as exc:
            if standby == "required":
                problems.append(f"show redundancy did not answer ({exc})")
        else:
            if red is not None and not red.get("standby_hot"):
                if standby == "required" or red.get("redundant"):
                    standby_peer = (red or {}).get("peer_state") or "not reporting"
    modules, note = await _read_upgrade_show(conn, device_type, "upgrade_module_show_command", "parse_module_state")
    if standby_peer:
        name = _standby_name(modules, len(baseline_stack or {}))
        problems.append(f"{name} is {standby_peer}, not STANDBY HOT")
    if modules is not None:
        problems.extend(_module_problems(modules, expected_version, baseline_modules, device_type))
    elif baseline_modules is not None:
        problems.append(note or "show module not readable")
    ready_before = [n for n, s in (baseline_stack or {}).items() if s == "Ready"]
    if _has_backup_slot(get_driver(device_type)):
        # The unit numbers are the switch's own business: as many as before,
        # each on the target and set to boot it again.
        problems.extend(await _slot_units_outstanding(conn, device_type, expected_version, len(ready_before) or 1))
    elif ready_before:
        if _has_slots(get_driver(device_type)):
            _, members = await _read_vsf_members(conn, device_type)
        else:
            members = await _read_stack_members(conn)
        if members is None:
            problems.append(f"show {'vsf' if _has_slots(get_driver(device_type)) else 'switch'} did not answer")
        else:
            for number in ready_before:
                if members.get(number) != "Ready":
                    problems.append(f"stack member {number} is {members.get(number) or 'missing'}")
    if package is not None:
        problems.extend(await _package_outstanding(conn, device_type, package, expected_version or ""))
    return problems, modules, red


def _chassis_summary(
    modules: dict | None, red: dict | None, expected_version: str | None, stack_members: int = 0
) -> str:
    """``Modules: 7 ok, all on 17.15.05; standby supervisor STANDBY HOT``
    (``standby switch`` on a stack, ``_standby_name``)."""
    parts = []
    if modules:
        text = f"Modules: {len(modules.get('modules') or [])} ok"
        if expected_version:
            text += f", all on {expected_version}"
        parts.append(text)
    if red and red.get("standby_hot"):
        parts.append(f"{_standby_name(modules, stack_members)} STANDBY HOT")
    return "; ".join(parts)


async def _wait_for_chassis_health(
    conn,
    campaign_id,
    dev_id,
    ip,
    device_type,
    *,
    expected_version,
    standby: str,
    baseline_modules,
    baseline_stack,
    max_wait: int,
    package: _PackageBaseline | None = None,
) -> list[str]:
    """Poll the chassis after the reload until it is healthy; the problems
    still outstanding when ``max_wait`` runs out ([] once healthy)."""
    start = time.monotonic()
    while True:
        problems, modules, red = await _chassis_outstanding(
            conn,
            device_type,
            expected_version=expected_version,
            standby=standby,
            baseline_modules=baseline_modules,
            baseline_stack=baseline_stack,
            package=package,
        )
        if not problems:
            summary = _chassis_summary(modules, red, expected_version, len(baseline_stack or {}))
            if summary:
                await _emit(campaign_id, dev_id, "success", f"Chassis healthy after the reload - {summary}", host=ip)
            return []
        elapsed = int(time.monotonic() - start)
        if elapsed >= max_wait:
            return problems
        await _emit(
            campaign_id,
            dev_id,
            "dim",
            f"Waiting for the chassis to settle ({elapsed}s of {max_wait}s): {'; '.join(problems)}",
            host=ip,
        )
        await asyncio.sleep(CHASSIS_HEALTH_CHECK_INTERVAL)


async def _post_reload_chassis_gate(
    conn,
    campaign_id,
    dev_id,
    ip,
    device_type,
    options,
    *,
    expected_version,
    running_version,
    standby: str,
    baseline_modules,
    baseline_stack,
    wide: bool,
    package: _PackageBaseline | None = None,
) -> str | None:
    """Wait for the chassis to settle after the reload, before ``install commit``.

    Returns the failure message when it does not settle within the budget
    (``chassis_health_wait``, else 20 minutes, 30 on a redundant or
    modular chassis); the message names what is outstanding, says the
    commit was not sent and how long the auto-abort timer leaves.
    """
    default_wait = REDUNDANT_CHASSIS_HEALTH_WAIT if wide else CHASSIS_HEALTH_WAIT
    max_wait = int(options.get("chassis_health_wait", default_wait))
    problems = await _wait_for_chassis_health(
        conn,
        campaign_id,
        dev_id,
        ip,
        device_type,
        expected_version=expected_version,
        standby=standby,
        baseline_modules=baseline_modules,
        baseline_stack=baseline_stack,
        max_wait=max_wait,
        package=package,
    )
    if not problems:
        return None
    if package is not None:
        return (
            f"Chassis not healthy {max_wait // 60} min after the reload: {'; '.join(problems)}. This platform "
            f"committed {running_version} during the activate. Fix the chassis, then run Verify again. "
            f"{package.rollback}"
        )
    state, _ = await _read_install_state(conn, device_type)
    timer = _abort_timer_text(state) if state is not None else "auto-abort timer state unknown"
    advice = get_driver(device_type).upgrade_unsettled_advice(running_version, timer)
    return f"Chassis not healthy {max_wait // 60} min after the reload: {'; '.join(problems)}. {advice}"


def _flash_space_needed(image_size: int, image_on_flash: bool, unpacks: bool = True) -> int:
    """Free bytes the transfer needs.  Where ``install add`` unpacks the
    image (``unpacks``): room for the copy plus the unpacked packages
    (about the image size again), or only the packages when the image is
    already there.  A platform that installs straight from the file needs
    room for the copy only."""
    return int(image_size * (2.2 if unpacks and not image_on_flash else 1.1))


async def _standby_flash_gate(conn, campaign_id, dev_id, ip, device_type, image_path, image_name) -> str | None:
    """Refuse ``install add`` when the standby supervisor's flash is too full.

    ``install add`` copies the unpacked packages to the standby too, and
    running out there fails late (or leaves the standby without the new
    release).  The first filesystem in the driver's list that reports a
    ``bytes free`` figure is used; none readable is logged and allowed.
    """
    try:
        filesystems = get_driver(device_type).upgrade_standby_flash_filesystems()
    except DriverCapabilityError:
        return None
    for fs in filesystems:
        try:
            output = await asyncio.to_thread(conn.send_command, f"dir {fs} | include bytes", read_timeout=60)
        except Exception as exc:
            LOGGER.debug("dir %s failed on %s: %s", fs, ip, exc)
            continue
        free = flash_free_bytes(output)
        if free is None:
            continue
        try:
            on_standby = await asyncio.to_thread(_check_image_exists, conn, image_name, fs)
        except Exception:
            on_standby = False
        needed = _flash_space_needed(os.path.getsize(image_path), on_standby)
        if free <= needed:
            return (
                f"Not enough free space on the standby ({fs}): {free / 1024 / 1024:.0f} MB free, "
                f"{needed / 1024 / 1024:.0f} MB needed. install add copies the unpacked packages to the standby; "
                "free space there first (for example 'install remove inactive')"
            )
        await _emit(
            campaign_id, dev_id, "info", f"Standby flash space OK ({fs} {free / 1024 / 1024:.0f} MB free)", host=ip
        )
        return None
    await _emit(
        campaign_id,
        dev_id,
        "warn",
        f"Standby flash space could not be read ({', '.join(filesystems)}) - continuing",
        host=ip,
    )
    return None


# ── Install state (IOS-XE ``show install summary`` / ``show install log``) ──
#
# An activate left uncommitted by an earlier upgrade keeps the install
# transaction open, and IOS-XE then refuses the next ``install activate``.
# These helpers read the state through the driver so the route can refuse
# (or, when asked, commit) before sending an activate, and can explain a
# switch that did not reload.  A platform whose driver has no such command,
# a failed read and an unrecognised reply all mean "no check": the route
# carries on exactly as it did before.


def _same_release(a: str | None, b: str | None) -> bool:
    """Whether two spellings name the same release.

    Compares the numeric and letter parts, so leading zeros do not matter
    (``17.9.4a`` matches ``17.09.04a.0.6``), and the shorter one only has
    to be a prefix of the longer one, as the ``expected in running`` check
    elsewhere in this file does.  At least three parts are required.
    """
    ka, kb = version_tokens(a), version_tokens(b)
    n = min(len(ka), len(kb))
    return n >= 3 and ka[:n] == kb[:n]


# An install-summary package entry that is a dotted release, not a file name.
_INSTALL_RELEASE = re.compile(r"^\d+\.\d+\.\d+")


def _install_versions_comparable(state: dict, expected_version: str | None) -> bool:
    """Whether the target can be safely looked up in ``state``'s package list."""
    if not expected_version or len(version_tokens(expected_version)) < 3:
        return False
    images = [p for p in state.get("packages") or [] if p.get("type") == "IMG"]
    return bool(images) and all(_INSTALL_RELEASE.match(str(p.get("version") or "")) for p in images)


async def _read_install_state(conn, device_type) -> tuple[dict | None, str]:
    """Read and parse the install state.

    Returns ``(state, "")`` when recognised, ``(None, "")`` when the
    platform has no install-state command, and ``(None, reason)`` when the
    read failed or the reply was not recognised.
    """
    driver = get_driver(device_type)
    commands = driver.upgrade_install_state_show_commands()
    try:
        show_cmd = " / ".join(commands) or driver.upgrade_install_state_show_command()
    except DriverCapabilityError:
        show_cmd = ""
    if not show_cmd:
        return None, ""
    try:
        if commands:
            outputs = {
                command: await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
                for command in commands
            }
            state = driver.parse_install_state_replies(outputs)
        else:
            output = await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=60)
            state = driver.parse_install_state(output or "")
    except Exception as exc:
        return None, f"{show_cmd} failed ({exc})"
    if not state or not state.get("packages"):
        return None, f"{show_cmd} reply not recognised"
    return state, ""


async def _read_install_log(conn, device_type) -> dict:
    """The driver's summary of the last install operation ({} when none)."""
    driver = get_driver(device_type)
    try:
        show_cmd = driver.upgrade_install_log_show_command()
        if not show_cmd:
            return {}
        output = await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=60)
        return driver.parse_install_log(output or "") or {}
    except Exception as exc:
        LOGGER.debug("install log read failed: %s", exc)
        return {}


def _install_state_text(state: dict) -> str:
    """``17.09.04a.0.6 (C), 17.12.03.0.3740 (I)``."""
    return ", ".join(f"{p['version']} ({p['state']})" for p in state.get("packages") or []) or "no packages"


def _abort_timer_text(state: dict) -> str:
    timer = state.get("auto_abort_timer")
    if timer == "active":
        rollback = state.get("rollback_in")
        return f"auto-abort timer active ({rollback} before rollback)" if rollback else "auto-abort timer active"
    if timer == "inactive":
        return "auto-abort timer inactive"
    if timer == "none":
        return "no auto-rollback timer"
    return "auto-abort timer state not shown"


def _install_pending(state: dict | None) -> bool:
    return bool(state and (state.get("uncommitted") or state.get("deactivated")))


def _can_commit_pending(state: dict, running_version: str | None) -> bool:
    """The open install is only the running version, activated and uncommitted."""
    uncommitted = state.get("uncommitted") or []
    return (
        bool(uncommitted and running_version)
        and not state.get("deactivated")
        and all(_same_release(v, running_version) for v in uncommitted)
    )


def _pending_install_message(
    state: dict, running_version: str | None = None, outcome: str = "Activate was not sent."
) -> str:
    """Operator-facing text for an install left open on the switch.

    ``outcome`` says what Plexus did about it (refused the activate, or
    only warns ahead of it)."""
    pending = []
    for version in state.get("uncommitted") or []:
        running = " (the running version)" if _same_release(version, running_version) else ""
        pending.append(f"{version}{running} is activated but not committed")
    for version in state.get("deactivated") or []:
        pending.append(f"{version} is deactivated but not committed")
    option = (
        "Or turn on the campaign option 'Commit a pending install before activating' to have Plexus run "
        "install commit when the uncommitted version is the one running."
    )
    if state.get("auto_abort_timer") == "none":
        return (
            f"An install is left open on the router: {'; '.join(pending)}. {outcome} Commit it on the router "
            f"('install commit' keeps the running version) or reload first. {option}"
        )
    return (
        f"An earlier install is still open on the switch: {'; '.join(pending)}, {_abort_timer_text(state)}. "
        f"{outcome} Close it on the switch first: 'install commit' keeps the running version "
        f"(no reload), 'install abort' rolls back to the last committed version (reloads). {option}"
    )


_ACTIVATE_WILL_BE_REFUSED = "Activate will be refused until it is closed."


def _install_state_summary(state: dict, running_version: str | None, expected_version: str | None) -> str:
    """Short plain description of an install state for a failure message."""
    parts = []
    for version in state.get("uncommitted") or []:
        running = " (running)" if _same_release(version, running_version) else ""
        parts.append(f"{version}{running} activated but not committed")
    for version in state.get("deactivated") or []:
        parts.append(f"{version} deactivated but not committed")
    for version in state.get("committed") or []:
        running = " (running)" if _same_release(version, running_version) else ""
        parts.append(f"{version}{running} committed")
    if _install_versions_comparable(state, expected_version):
        if any(_same_release(v, expected_version) for v in state.get("inactive") or []):
            parts.append(f"target {expected_version} added but inactive")
        elif not any(_same_release(p["version"], expected_version) for p in state.get("packages") or []):
            parts.append(f"target {expected_version} not added")
    parts.append(_abort_timer_text(state))
    return ", ".join(parts)


def _post_commit_install_problem(state: dict | None, expected_version: str | None) -> str | None:
    """What is still wrong with the install state after ``install commit``.

    None when the state was not recognised (the version check stands) or
    the target is committed with nothing left open.
    """
    if state is None:
        return None
    if _install_pending(state):
        return f"install commit ran but the switch still lists an open install: {_install_state_text(state)}"
    if _install_versions_comparable(state, expected_version) and not any(
        _same_release(v, expected_version) for v in state.get("committed") or []
    ):
        return (
            f"install commit ran but target {expected_version} is not committed "
            f"(show install summary lists: {_install_state_text(state)})"
        )
    return None


def _release_committed(state: dict | None, running_version: str | None) -> bool:
    """The install state was read, nothing is open and the running release is
    the committed one."""
    return (
        state is not None
        and not _install_pending(state)
        and any(_same_release(v, running_version) for v in state.get("committed") or [])
    )


async def _install_diagnosis(conn, device_type, expected_version, running_version, *, reloaded: bool) -> str:
    """Why an activate did not land, from the install state and log.

    Empty when the platform has neither hook or neither reply is
    recognised, so the caller keeps its plain message.
    """
    state, _ = await _read_install_state(conn, device_type)
    log = await _read_install_log(conn, device_type)
    if state is None and not log:
        return ""
    parts = [] if reloaded else ["Switch did not reload."]
    if state is not None:
        parts.append(f"Install state: {_install_state_summary(state, running_version, expected_version)}.")
    if log:
        text = f"Last install operation: {log.get('operation') or 'unknown'} {log.get('result') or 'did not finish'}"
        reasons = log.get("reasons") or []
        if reasons and log.get("result") != "SUCCESS":
            text += ": " + "; ".join(reasons[-3:])
        parts.append(text + ".")
    return " ".join(parts)[:700]


async def _fail_upgrade_device(campaign_id, dev_id, ip, message, *, status_keys=("activate_status",), **fields):
    """Record and announce a device failure: the db / status / emit triple."""
    statuses = dict.fromkeys(status_keys, "failed")
    await db.update_upgrade_device(dev_id, **statuses, phase="failed", error_message=message, **fields)
    await _emit_device_status(campaign_id, dev_id, **statuses, error_message=message)
    await _emit(campaign_id, dev_id, "error", message, host=ip)


async def _install_request(conn, driver: Driver) -> tuple[str, str]:
    """How the device's last install request stands (``_read_install_status``)
    and its text without the clock line, so that two reads can be compared:
    a request that ended long ago is still listed."""
    command = driver.upgrade_install_status_show_command()
    try:
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
    except Exception as exc:
        LOGGER.debug("%s failed: %s", command, exc)
        return "lost", ""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    text = " ".join(line for line in lines if not _CLOCK_LINE.match(line))
    return driver.parse_install_status(output), text[-500:]


_CLOCK_LINE = re.compile(r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) \w{3} +\d+ \d+:\d+:\d+")


async def _install_state_after_commit(conn, device_type) -> tuple[dict | None, str]:
    """``_read_install_state`` after ``install commit``. Where the commit runs
    in the background it is waited for: the last read counts."""
    driver = get_driver(device_type)
    waits = COMMIT_SETTLE_WAIT // COMMIT_SETTLE_INTERVAL if driver.implements("upgrade_self_commit") else 0
    while True:
        state, note = await _read_install_state(conn, device_type)
        if waits <= 0 or (state is not None and not _install_pending(state)):
            return state, note
        waits -= 1
        await asyncio.sleep(COMMIT_SETTLE_INTERVAL)


async def _watch_background_install(
    conn, campaign_id, dev_id, ip, driver: Driver, earlier: str, budget: float
) -> tuple[str, str]:
    """Ask after an install that runs on by itself until the session drops
    (``dropped``: the reload started), the device says it failed
    (``failed``, with its text), it is no longer running and no reload comes
    (``ended``) or ``budget`` seconds are over (``timeout``). ``earlier`` is
    the request listed before this one was sent, which says nothing about it."""
    start = time.monotonic()
    polls = quiet = lost = 0
    while True:
        waited = max(time.monotonic() - start, polls * INSTALL_POLL_INTERVAL)
        if waited >= budget:
            return "timeout", ""
        await asyncio.sleep(min(INSTALL_POLL_INTERVAL, budget - waited))
        polls += 1
        status, text = await _install_request(conn, driver)
        if status == "lost":
            # A router that went down can leave the session looking open.
            lost += 1
            if lost > 1 or not await _session_alive(conn):
                return "dropped", ""
            continue
        lost = 0
        if status == "failed" and text != earlier:
            return "failed", text
        quiet = 0 if status == "running" else quiet + 1
        if quiet >= INSTALL_QUIET_POLLS:
            return "ended", text
        minutes = int(max(time.monotonic() - start, polls * INSTALL_POLL_INTERVAL)) // 60
        stands = "still runs" if status == "running" else "is not listed as running"
        await _emit(campaign_id, dev_id, "dim", f"The install {stands} ({minutes} min)...", host=ip)


async def _log_install_reply(conn, campaign_id, dev_id, ip, command: str) -> None:
    """Put the end of the device's own install record in the device log."""
    if not command:
        return
    try:
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
    except Exception as exc:
        output = f"not read ({exc})"
    await _emit(campaign_id, dev_id, "info", f"{command}:\n{output.strip()[-2000:] or '(no reply)'}", host=ip)


async def _send_install_commit(conn, device_type) -> str | None:
    """Run the driver's commit command; the error text, or None on success."""
    try:
        commit_cmd = get_driver(device_type).upgrade_commit_command()
    except DriverCapabilityError as exc:
        return str(exc)
    if not commit_cmd:
        return "this platform has no commit command"
    try:
        output = await asyncio.to_thread(conn.send_command, commit_cmd, read_timeout=300)
    except Exception as exc:
        return str(exc)
    if _install_commit_output_failed(output):
        return output.strip()[:500]
    return None


async def _commit_open_install(conn, campaign_id, dev_id, ip, device_type, reason) -> tuple[str | None, dict | None]:
    """Commit an install left open, then confirm nothing is left uncommitted.

    Returns ``(error, state_after)``.  A state that cannot be re-read
    after a commit the switch accepted is logged and allowed through.
    """
    await _emit(campaign_id, dev_id, "info", f"{reason} - running install commit (no reload)", host=ip)
    err = await _send_install_commit(conn, device_type)
    if err:
        return f"install commit failed: {err}", None
    await _emit(campaign_id, dev_id, "success", "Install committed", host=ip)
    state, note = await _install_state_after_commit(conn, device_type)
    if state is None:
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"Could not re-read the install state after commit ({note or 'no reply'}) - continuing",
            host=ip,
        )
        return None, None
    if _install_pending(state):
        return f"install commit ran but the switch still lists an open install: {_install_state_text(state)}", state
    return None, state


async def _install_state_gate(
    conn, campaign_id, dev_id, ip, device_type, expected_version, running_version, options
) -> str | None:
    """Pre-activate install-state check.  Returns an error to abort on, or None.

    - an install left open (a version activated or deactivated but not
      committed) refuses the activate, unless ``commit_pending_install``
      is set and the open install is only the running version, which is
      then committed first;
    - a target that ``install add`` never added refuses the activate;
    - no check on the platform, a failed read or an unrecognised reply
      proceed as before.
    """
    state, note = await _read_install_state(conn, device_type)
    if state is None:
        if note:
            await _emit(campaign_id, dev_id, "warn", f"Install state check skipped: {note} - continuing", host=ip)
        return None
    await _emit(
        campaign_id, dev_id, "info", f"Install state: {_install_state_text(state)}; {_abort_timer_text(state)}", host=ip
    )
    if _install_pending(state):
        if not (options.get("commit_pending_install") and _can_commit_pending(state, running_version)):
            return _pending_install_message(state, running_version)
        err, state_after = await _commit_open_install(
            conn,
            campaign_id,
            dev_id,
            ip,
            device_type,
            f"Running version {running_version} was activated but never committed "
            "and 'Commit a pending install before activating' is on",
        )
        if err:
            return err
        state = state_after or state
    if expected_version and get_driver(device_type).upgrade_has_discrete_prestage():
        if not _install_versions_comparable(state, expected_version):
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"Cannot match target {expected_version} against show install summary - continuing",
                host=ip,
            )
        elif not any(_same_release(p["version"], expected_version) for p in state["packages"]):
            return (
                f"Target {expected_version} is not added on the switch (show install summary lists: "
                f"{_install_state_text(state)}); run the Transfer phase again to add it"
            )
    return None


async def _self_commit_gate(
    conn, campaign_id, dev_id, ip, device_type, image_name, model, running_version, options
) -> str | None:
    """Before an install that may commit by itself: why it is refused (Hold
    before commit is on and it cannot be held), else None with what the
    operator must know logged. None too on a platform without the question."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_self_commit"):
        return None
    target = driver.upgrade_image_version(image_name)
    hold = _hold_before_commit(options)
    verdict = driver.upgrade_self_commit(running_version, target, model)
    if verdict.case and hold:
        return (
            f"This upgrade commits itself and cannot be held: {verdict.case}. Turn off Hold before commit to run "
            "it, knowing a reload will not undo it. Nothing was sent"
        )
    warnings = driver.upgrade_release_warnings(running_version, target, image_name, model)
    if verdict.case:
        warnings.append(f"This upgrade commits itself ({verdict.case}); a reload will not undo it")
    elif verdict.note and hold:
        warnings.append(verdict.note)
    for warning in warnings:
        await _emit(campaign_id, dev_id, "warn", warning, host=ip)
    text = driver.upgrade_reload_rollback_text(running_version, target, model)
    await _emit(campaign_id, dev_id, "info", f"Before install commit: {text}", host=ip)
    return None


# Lines in an install command's reply that mean it failed.  ``FAILED`` is
# matched in capitals only (``FAILED: install_activate ...``); ``% `` starts
# an IOS CLI error.
_INSTALL_REPLY_FAILED = re.compile(r"\bFAILED\b|^\s*% ", re.MULTILINE)
_INSTALL_REPLY_REFUSED = re.compile(r"not allowed|no inactive package|operation aborted", re.IGNORECASE)


def _install_reply_failure(output: str | None) -> str:
    """The switch's own text (bounded) when an install reply says it failed, else ''."""
    text = output or ""
    if _INSTALL_REPLY_FAILED.search(text) or _INSTALL_REPLY_REFUSED.search(text):
        return text.strip()[-500:]
    return ""


def _is_read_timeout(exc: Exception) -> bool:
    """Netmiko gave up waiting for the prompt (``ReadTimeout``), as opposed
    to the session failing."""
    text = str(exc).lower()
    return type(exc).__name__ == "ReadTimeout" or "pattern not detected" in text or "timed out" in text


async def _session_alive(conn) -> bool:
    is_alive = getattr(conn, "is_alive", None)
    if is_alive is None:
        return True
    try:
        return bool(await asyncio.to_thread(is_alive))
    except Exception:
        return False


def _prompt_returned(text: str, prompt: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(prompt and lines and lines[-1].startswith(prompt) and lines[-1][-1] in "#>")


async def _send_package_activate(
    conn, campaign_id, dev_id, ip, package: Driver, command: str, budget: float
) -> tuple[str, str]:
    """Send an install that reloads the device by itself and read it to its
    end (``_read_activate_reply``). The output is read from the first line:
    a question or a failure in it must not be lost to a prompt timeout."""
    try:
        await asyncio.to_thread(conn.write_channel, f"{command}\n")
    except Exception as exc:
        return "dropped", str(exc)
    return await _read_activate_reply(conn, campaign_id, dev_id, ip, budget, package=package)


async def _read_activate_reply(
    conn,
    campaign_id,
    dev_id,
    ip,
    budget: float,
    judge_reply: Callable[[str], Awaitable[tuple[str, str] | None]] | None = None,
    package: Driver | None = None,
) -> tuple[str, str]:
    """Keep reading an activate whose prompt did not come back in time.

    Returns ``(outcome, text)``: ``failed`` (a failure marker appeared),
    ``dropped`` (the session closed: the reload started), ``prompt`` (the
    command finished without dropping the session) or ``timeout`` (the
    budget ran out with the session still open).

    With ``judge_reply`` the platform reads its own output: it gets the
    whole text each time the switch has nothing more to say, so that no half
    a line is judged, and what it returns is the outcome.

    With ``package`` the driver knows the failure texts, and ``question``
    means the device waits for an answer (the text is the reason): none is
    ever typed.
    """
    reply_failure = package.upgrade_activate_failure if package else _install_reply_failure
    quiet = 0  # polls in a row that read nothing
    start = time.monotonic()
    prompt = str(getattr(conn, "base_prompt", "") or "")
    text = ""
    last_note = 0
    while True:
        try:
            chunk = await asyncio.to_thread(conn.read_channel)
        except Exception:
            return "dropped", text
        quiet = 0 if chunk else quiet + 1
        if judge_reply is not None:
            text += chunk or ""
            if not chunk:
                judged = await judge_reply(text)
                if judged:
                    return judged
                if _prompt_returned(text, prompt):
                    return "prompt", text
        elif chunk:
            text = (text + chunk)[-20000:]
            if reply_failure(text):
                return "failed", text
            if _prompt_returned(text, prompt):
                return "prompt", text
        if not await _session_alive(conn):
            return "dropped", text
        # Only once the output has stopped for long: a line still being
        # printed can look like a question.
        if package and quiet * ACTIVATE_REPLY_POLL_INTERVAL >= ACTIVATE_QUESTION_QUIET:
            asked = package.upgrade_activate_prompt(text)
            if asked:
                return "question", asked.reason or "The device asked a question Plexus does not answer"
        elapsed = time.monotonic() - start
        if elapsed >= budget:
            return "timeout", text
        if elapsed - last_note >= 60:
            last_note = int(elapsed)
            await _emit(campaign_id, dev_id, "dim", f"Still running on the switch ({last_note}s)...", host=ip)
        await asyncio.sleep(ACTIVATE_REPLY_POLL_INTERVAL)


async def _run_prompted_install(
    conn,
    campaign_id,
    dev_id,
    ip,
    command: str,
    failure_in: Callable[[str], str],
    reply_to: Callable[[str], UpgradeAnswer | None],
) -> tuple[str, str]:
    """Send an install that asks before it starts, on a platform whose driver
    reads the question: ``reply_to`` is its ``upgrade_activate_prompt`` or
    ``upgrade_epld_prompt``, ``failure_in`` its ``upgrade_activate_failure``.

    Returns ``(outcome, text)`` as ``_read_activate_reply`` does, where
    ``refused`` means that the switch never got a go-ahead, so nothing
    changed. The go-ahead is typed once; no question in time is a refusal,
    not a wait. One question may come before it (``UpgradeAnswer.more``)."""
    shown = ""
    answered = 0  # how much of the output that earlier question ended

    async def answer(text: str) -> tuple[str, str] | None:
        nonlocal answered
        failure = failure_in(text)
        if failure:
            return "refused", failure
        if answered and not text[answered:].strip():
            return None
        reply = reply_to(text)
        if reply is None:
            return None
        if reply.more:
            if answered:
                return "refused", "The switch asked again after its question was answered"
            answered = len(text)
            await asyncio.to_thread(conn.write_channel, f"{reply.answer}\n")
            return None
        if reply.answer:
            await asyncio.to_thread(conn.write_channel, f"{reply.answer}\n")
        return ("refused", reply.reason) if reply.reason else ("confirmed", text)

    async def watch(text: str) -> tuple[str, str] | None:
        failure = failure_in(shown + text)
        if failure:
            return "failed", failure
        # The echo of the go-ahead ends the question's line. Only a question
        # after it is a new one, and that never gets a second go-ahead.
        reply = reply_to(shown + text) if text.strip() else None
        if reply is None or not reply.reason:
            return None
        if reply.answer:
            await asyncio.to_thread(conn.write_channel, f"{reply.answer}\n")
        return "failed", reply.reason

    await asyncio.to_thread(conn.read_channel)  # what an earlier command left behind
    await asyncio.to_thread(conn.write_channel, f"{command}\n")
    outcome, text = await _read_activate_reply(conn, campaign_id, dev_id, ip, IMAGE_CHECK_READ_TIMEOUT, answer)
    if outcome in ("dropped", "prompt", "timeout"):
        why = {
            "dropped": "The session closed before the switch asked whether to go on",
            "prompt": "The switch ended the install without asking whether to go on",
            "timeout": f"The switch did not ask whether to go on within {IMAGE_CHECK_READ_TIMEOUT // 60} minutes",
        }[outcome]
        return "refused", f"{why}: {text.strip()[-300:] or 'no reply'}"
    if outcome == "refused":
        return outcome, text
    shown = text
    await _emit(campaign_id, dev_id, "info", text.strip()[-4000:], host=ip)
    await _emit(campaign_id, dev_id, "info", "The switch asked whether to go on; answered y", host=ip)
    return await _read_activate_reply(conn, campaign_id, dev_id, ip, PROMPTED_INSTALL_TIMEOUT, watch)


async def _failed_install_message(conn, device_type, failure: str) -> str:
    """Why an install the switch had started failed, and what runs now."""
    message = f"Activate failed on the switch: {failure}"
    reasons = (await _read_install_log(conn, device_type)).get("reasons") or []
    if reasons:
        message += f". Reason: {'; '.join(reasons[-3:])}"
    try:
        _, running = await _detect_release(conn, "", device_type)
    except Exception as exc:
        LOGGER.debug("release not read after a failed install: %s", exc)
        running = None
    return f"{message}. The switch runs {running or 'an unknown release'} now; a late failure can still reload it"


async def _read_install_status(conn, device_type) -> str:
    """How the switch says its install stands (``parse_install_status``),
    ``""`` where the platform does not say, or ``"lost"`` when the session
    failed while it was asked."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_install_status_show_command"):
        return ""
    command = driver.upgrade_install_status_show_command()
    try:
        return driver.parse_install_status(await asyncio.to_thread(conn.send_command, command, read_timeout=60) or "")
    except Exception as exc:
        LOGGER.debug("%s failed: %s", command, exc)
        return "lost"


async def _transfer_window_check(conn, campaign_id, dev_id, ip, device_type) -> None:
    """Warn before the copy when the device's receive windows will throttle it.

    SCP throughput is capped at roughly the receiver's window divided by
    the round-trip time, so a switch on default windows copies an image
    at tens of KB/s over a WAN path however fast the link is.  Advisory
    only: it logs the settings and the commands that fix them, never
    blocks the transfer, and never changes device config.  Platforms
    whose driver has no window knobs, and a failed read, both proceed.
    """
    driver = get_driver(device_type)
    try:
        show_cmd = driver.upgrade_transfer_window_show_command()
        output = await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=120)
        window = driver.parse_transfer_window(output or "")
    except DriverCapabilityError:
        return
    except Exception as exc:
        await _emit(campaign_id, dev_id, "warn", f"Transfer window check failed ({exc}) - continuing", host=ip)
        return
    if not window["problems"]:
        ssh_state = "SSH bulk mode on" if window["ssh_bulk_mode"] else f"SSH window {window['ssh_window']} bytes"
        await _emit(
            campaign_id,
            dev_id,
            "info",
            f"Transfer windows OK (TCP window {window['tcp_window']} bytes, {ssh_state})",
            host=ip,
        )
        return
    await _emit(
        campaign_id,
        dev_id,
        "warn",
        f"Small receive window on the switch ({', '.join(window['problems'])}) - the copy will be slow "
        f"over a high-latency path. To speed up later transfers, configure: {'; '.join(window['recommended'])} "
        "(applies to new SSH sessions)",
        host=ip,
    )


async def _wait_for_standby_hot(conn, campaign_id, dev_id, ip, device_type, max_wait, check_interval):
    """Poll ``show redundancy`` until the peer reports STANDBY HOT.

    After an ISSU switchover the SSH session lands on the new active
    while the old active is still reloading onto the new image.
    ``install commit`` sent in that window is rejected (or worse,
    aborts the ISSU and rolls the chassis back), so the activate
    phase blocks here first.  Returns ``(True, red)`` once hot,
    ``(False, last_red)`` on timeout.  A driver with no redundancy
    concept returns ``(True, None)`` immediately.
    """
    start = time.time()
    last_red: dict | None = None
    while True:
        try:
            last_red = await _check_redundancy(conn, device_type)
        except Exception as exc:
            LOGGER.debug("show redundancy failed on %s while waiting for standby: %s", ip, exc)
        else:
            if last_red is None:
                # Platform has no redundancy concept - nothing to wait for.
                return True, None
        if last_red and last_red.get("standby_hot"):
            return True, last_red
        elapsed = int(time.time() - start)
        if elapsed >= max_wait:
            return False, last_red
        if elapsed % 120 < check_interval:
            await _emit(
                campaign_id,
                dev_id,
                "dim",
                f"Standby is {(last_red or {}).get('peer_state') or 'unknown'} - waiting for STANDBY HOT "
                f"({elapsed}s elapsed)...",
                host=ip,
            )
        await asyncio.sleep(check_interval)


_DEFAULT_DEVICE_TYPE = "cisco_xe"


async def _device_types_by_host(devs) -> dict:
    """Map host_id -> stored device_type for many devices with one read.

    Same fallbacks as ``_resolve_device_type``: ad-hoc devices (no host_id),
    unknown hosts, a blank type or a failed read are left out, so callers use
    ``cisco_xe`` for them.
    """
    host_ids = sorted({d["host_id"] for d in devs if d.get("host_id")})
    if not host_ids:
        return {}
    try:
        hosts = await db.get_hosts_by_ids(host_ids)
    except Exception:
        return {}
    return {h["id"]: h["device_type"] for h in hosts if h.get("device_type")}


async def _resolve_device_type(dev) -> str:
    """Look up the host's stored device_type, falling back to ``cisco_xe``.

    ``upgrade_devices`` rows can be ad-hoc IPs (host_id is NULL) for
    campaigns that target unmanaged hardware, so the fallback keeps
    those flows working.  When ``host_id`` is set we read the device
    type off the ``hosts`` row, which is also the value Netmiko needs
    to open the session with the right CLI handler.

    ``dev["device_type_assumed"]`` says that the type is the fallback:
    ``_upgrade_device_type`` then has the switch confirm it.
    """
    stored = ""
    if dev.get("host_id"):
        try:
            stored = (await db.get_host(dev["host_id"]) or {}).get("device_type") or ""
        except Exception as exc:
            LOGGER.warning("upgrade %s: device type not read: %s", dev.get("id"), type(exc).__name__)
    dev["device_type_assumed"] = not stored
    return stored or _DEFAULT_DEVICE_TYPE


class AssumedTypeError(Exception):
    """A device taken as ``_DEFAULT_DEVICE_TYPE`` did not say that it is one."""


def _is_classic_ios(reported: str | None) -> TypeGuard[str]:
    """Whether ``show version`` named the platform that is taken as the
    default one until it answers (``Driver.upgrade_as``)."""
    return bool(reported) and get_driver(reported).upgrade_as == _DEFAULT_DEVICE_TYPE


async def _confirm_assumed_type(conn, dev) -> str:
    """The type of a device nobody recorded one for: IOS XE or classic IOS, as
    ``show version`` says. Any other is refused: it would get the wrong commands."""
    try:
        output = await asyncio.to_thread(conn.send_command, "show version", read_timeout=60)
    except Exception as exc:
        LOGGER.warning("upgrade %s: show version failed: %s", dev["id"], type(exc).__name__)
        output = ""
    reported = classify_show_version_os(output)
    if reported == _DEFAULT_DEVICE_TYPE:
        return _DEFAULT_DEVICE_TYPE
    if _is_classic_ios(reported):
        return reported
    if dev.get("host_id"):
        why = "Its device type could not be read from the inventory"
    else:
        why = "It is not in the inventory"
    if not reported:
        raise AssumedTypeError(
            f"{why}, and its show version does not say that it runs IOS XE or classic IOS. Nothing was changed on it. "
            "Run the step again, or select it from the inventory with its device type"
        )
    message = f"{why}, so it was taken as an IOS-XE switch, but it reports {reported}. Nothing was changed on it. "
    if not upgrade_steps(reported):
        advice = "Plexus cannot upgrade that platform"
    elif dev.get("host_id"):
        advice = f"Check that its device type in the inventory is {reported}, then run the step again"
    else:
        advice = f"Add it to the inventory with device type {reported} and select it there in the campaign"
    raise AssumedTypeError(message + advice)


async def _upgrade_device_type(conn, device_type: str, campaign_id: int, dev: dict) -> str:
    """Pick the upgrade driver from what the device reports, not just inventory.

    The install workflow (install add / activate / commit) comes from the
    driver. A Catalyst running IOS XE is often inventoried as ``cisco_ios``,
    whose driver has no install-mode workflow: transfer would silently skip
    ``install add`` and activate could not run. When the inventory says
    ``cisco_ios`` and ``show version`` reports IOS XE, use ``cisco_xe``.
    The other way round too: install-mode commands are wrong for a device
    listed as ``cisco_xe`` that reports classic IOS. Any other type is
    unchanged, and so is a device whose answer names neither.

    A type that was only assumed (``_resolve_device_type``) must be confirmed
    by the device, else ``AssumedTypeError``. Call it before anything
    that changes the device.
    """
    ip = dev["ip_address"]
    reported: str | None
    if dev.get("device_type_assumed"):
        reported = await _confirm_assumed_type(conn, dev)
    else:
        upgrade_as = get_driver(device_type).upgrade_as
        if not upgrade_as and device_type != _DEFAULT_DEVICE_TYPE:
            return device_type
        # The lines that name the OS are enough to confirm the default.
        command = "show version" if upgrade_as else "show version | include IOS"
        try:
            output = await asyncio.to_thread(conn.send_command, command, read_timeout=60)
        except Exception as exc:
            LOGGER.debug("show version for upgrade driver selection failed on %s: %s", ip, exc)
            return device_type
        reported = classify_show_version_os(output)
        if reported and reported == upgrade_as:
            message = (
                f"Inventory lists this device as {device_type}, but it runs IOS XE - using the IOS-XE install workflow"
            )
            await _emit(campaign_id, dev["id"], "info", message, host=ip)
            return reported
    if device_type != _DEFAULT_DEVICE_TYPE or not _is_classic_ios(reported):
        return device_type
    message = (
        f"This device was taken as {device_type}, but it runs {get_driver(reported).display_name} - "
        "using the steps for that platform"
    )
    await _emit(campaign_id, dev["id"], "info", message, host=ip)
    return reported


def _build_device_params(ip, credentials, options, device_type="cisco_xe"):
    """Build Netmiko device parameters.

    ``device_type`` defaults to ``cisco_xe`` for backwards compatibility
    with ad-hoc IP campaigns (no host record, no known device_type) but
    callers that resolve the host's real device_type should pass it
    through so non-Cisco-XE platforms (when their drivers gain upgrade
    capabilities) open the SSH session with the right Netmiko handler.
    """
    return {
        "device_type": device_type or "cisco_xe",
        "host": ip,
        "username": credentials["username"],
        "password": credentials["password"],
        "secret": credentials.get("secret", credentials["password"]),
        "port": options.get("port", 22),
        "timeout": options.get("timeout", 120),
        "session_timeout": options.get("timeout", 120),
        "auth_timeout": 30,
    }


async def _connect_device(ip, credentials, options, retries=1, device_type="cisco_xe"):
    """Connect to a device via SSH with retry support."""
    device = _build_device_params(ip, credentials, options, device_type=device_type)
    last_err = None

    for attempt in range(1, retries + 1):
        try:
            conn = await asyncio.to_thread(ConnectHandler, **device)
            await asyncio.to_thread(conn.enable)
            return conn
        except Exception as e:
            last_err = e
            if attempt < retries:
                await asyncio.sleep(min(15 * (2 ** (attempt - 1)), 120))

    error = f"Failed to connect to {ip} after {retries} attempts: {last_err}"
    problem = get_driver(device["device_type"]).upgrade_refused_session_problem(str(last_err))
    raise ConnectionError(f"{problem} ({error})" if problem else error) from last_err


async def _disconnect_quietly(conn, ip) -> None:
    """Close a device session if one is open; a failed logout is logged only."""
    if conn is None:
        return
    try:
        await asyncio.to_thread(conn.disconnect)
    except Exception as exc:
        LOGGER.debug("Disconnect failed for %s: %s", ip, exc)


def _resolve_image(model, image_map):
    """Match a model string against the image map patterns."""
    if not model:
        return None
    model_upper = model.upper()
    for pattern, image_file in image_map:
        if pattern.upper() in model_upper:
            return image_file
    return None


def _images_for_device(image_map, image_platforms: dict, device_type: str) -> list:
    """The campaign's ``(pattern, image)`` pairs whose image is for this
    device type, longest pattern first. A file the library does not list
    keeps its place: the phase reports it as missing.

    Last come the ``.swi`` files no platform's names claim, still stored with
    the default platform, on a platform that takes over such rows: one is
    matched only where no other image is, so the phase can refuse its name."""
    items = image_map.items() if isinstance(image_map, dict) else image_map or []
    items = sorted(items, key=lambda x: len(x[0]), reverse=True)
    fitting = [
        (pattern, name)
        for pattern, name in items
        if name not in image_platforms or image_fits_device(image_platforms[name], device_type)
    ]
    if not get_driver(device_type).upgrade_adopts_default_images:
        return fitting
    misnamed = [
        (pattern, name)
        for pattern, name in items
        if name.lower().endswith(".swi")
        and name in image_platforms
        and (image_platforms[name] or DEFAULT_IMAGE_PLATFORM) == DEFAULT_IMAGE_PLATFORM
        and image_file_driver(name) is None
    ]
    return fitting + misnamed


async def _run_install_add_prestage(
    conn,
    campaign_id,
    dev_id,
    ip,
    image_name,
    dest_path,
    device_type="cisco_xe",
    install_add_timeout=DEFAULT_INSTALL_ADD_TIMEOUT,
    *,
    boot_mode_checked=False,
):
    """Pre-stage packages so activate can run without a new add.

    Delegates the actual install-add verb to the driver so non-Cisco-XE
    platforms (when their drivers gain ``upgrade_install_add_command``)
    surface the right syntax.  Platforms whose driver reports
    ``upgrade_has_discrete_prestage() == False`` (Junos, NX-OS, classic
    IOS) bypass the install-add entirely - their upgrade model
    combines staging and activation into a single later step, so
    running an install-add at this point would either error
    out (Junos has no equivalent command) or pre-stage redundantly.
    The function returns ``(True, None)`` in that case so the transfer
    phase can complete and the activate phase can do both halves of
    the operation at once.

    ``install_add_timeout`` bounds the wait for the CLI prompt to
    return.  A dual-sup chassis (9400/9600) syncs every unpacked
    package to the standby's bootflash inside the same command, so
    callers pass a wider window there.
    """
    driver = get_driver(device_type)
    if not driver.upgrade_has_discrete_prestage():
        await _emit(
            campaign_id,
            dev_id,
            "info",
            "Platform combines add+activate; deferring stage until activate phase",
            host=ip,
        )
        return True, None
    # Transfer reads the mode before its copy and passes boot_mode_checked;
    # any other caller still gets the check here, before install add.
    if not boot_mode_checked:
        boot_err = await _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type)
        if boot_err:
            await _emit(campaign_id, dev_id, "error", boot_err, host=ip)
            return False, boot_err
    full_path = f"{dest_path}{image_name}"
    try:
        install_add_cmd = driver.upgrade_install_add_command(full_path)
    except DriverCapabilityError as e:
        await _emit(campaign_id, dev_id, "error", f"Pre-stage not supported on this platform: {e}", host=ip)
        return False, str(e)
    # An install left open by an earlier upgrade does not stop install add,
    # but it will stop the activate: say so now, while there is time.
    install_state, _ = await _read_install_state(conn, device_type)
    if _install_pending(install_state):
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            _pending_install_message(install_state or {}, outcome=_ACTIVATE_WILL_BE_REFUSED),
            host=ip,
        )
    await _emit(campaign_id, dev_id, "info", f"Pre-staging image: {install_add_cmd}", host=ip)
    await _emit(campaign_id, dev_id, "info", "This may take several minutes...", host=ip)

    install_output = ""
    try:
        install_output = await asyncio.to_thread(
            conn.send_command,
            install_add_cmd,
            expect_string=r"#|>|proceed|y/n|\[yes/no\]|\[y/n\]",
            read_timeout=install_add_timeout,
        )
        if any(x in install_output.lower() for x in ["proceed", "y/n", "yes/no"]):
            install_output += await asyncio.to_thread(
                conn.send_command,
                "y",
                expect_string=r"#|>",
                read_timeout=install_add_timeout,
            )
    except Exception as e:
        err_text = str(e).lower()
        if any(x in err_text for x in ["pattern not detected", "timed out", "read_timeout"]):
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                "Prompt detection failed during install add, retrying with timing mode...",
                host=ip,
            )
            try:
                install_output = await asyncio.to_thread(
                    conn.send_command_timing,
                    install_add_cmd,
                    read_timeout=install_add_timeout,
                    strip_prompt=False,
                    strip_command=False,
                )
                if any(x in install_output.lower() for x in ["proceed", "y/n", "yes/no"]):
                    install_output += await asyncio.to_thread(
                        conn.send_command_timing,
                        "y",
                        read_timeout=install_add_timeout,
                        strip_prompt=False,
                        strip_command=False,
                    )
            except Exception as timing_err:
                timing_text = str(timing_err).lower()
                if any(tok in timing_text for tok in ("already added", "already present", "already installed")):
                    await _emit(campaign_id, dev_id, "info", "Image already pre-staged", host=ip)
                    verify_ok, verify_err = await _verify_install_add_unpacked_files(
                        conn, campaign_id, dev_id, ip, image_name, dest_path
                    )
                    if not verify_ok:
                        return False, verify_err
                    return True, None
                return False, str(timing_err)

        # Some platforms report an already-added state via an exception string.
        if any(tok in err_text for tok in ("already added", "already present", "already installed")):
            await _emit(campaign_id, dev_id, "info", "Image already pre-staged", host=ip)
            verify_ok, verify_err = await _verify_install_add_unpacked_files(
                conn, campaign_id, dev_id, ip, image_name, dest_path
            )
            if not verify_ok:
                return False, verify_err
            return True, None
        if not install_output:
            return False, str(e)

    output_text = (install_output or "").lower()
    if any(tok in output_text for tok in ("already added", "already present", "already installed")):
        await _emit(campaign_id, dev_id, "info", "Image already pre-staged", host=ip)
    else:
        await _emit(campaign_id, dev_id, "success", "Image pre-staged successfully", host=ip)

    if install_output:
        await _emit(campaign_id, dev_id, "info", install_output[-500:], host=ip)

    verify_ok, verify_err = await _verify_install_add_unpacked_files(
        conn, campaign_id, dev_id, ip, image_name, dest_path
    )
    if not verify_ok:
        return False, verify_err

    return True, None


async def _verify_install_add_unpacked_files(conn, campaign_id, dev_id, ip, image_name, dest_path):
    """Verify install-add unpackaging by checking for non-.bin artifacts of target version."""
    expected_version = _extract_version(image_name)
    if not expected_version:
        return False, f"Cannot extract version from image filename: {image_name}"

    if not re.fullmatch(r"[0-9.]+", expected_version):
        return False, f"Extracted version is invalid for verification: {expected_version!r}"

    # Use plain "dir" for compatibility across platforms that return empty
    # output when a filesystem prefix is provided.
    verify_cmd = f"dir | include {expected_version}"
    await _emit(campaign_id, dev_id, "info", f"Verifying install-add artifacts: {verify_cmd}", host=ip)

    try:
        output = await asyncio.to_thread(conn.send_command, verify_cmd, read_timeout=180)
    except Exception as e:
        return False, f"Install add verification command failed: {e}"

    version_lines = []
    unpacked_lines = []
    bin_lines = []
    for raw in (output or "").splitlines():
        line = raw.strip()
        lower = line.lower()
        if not line:
            continue
        # Ignore echoed command and directory summary noise.
        if lower.startswith("dir ") or "| include" in lower or "directory of" in lower:
            continue
        if "bytes free" in lower or "bytes total" in lower:
            continue
        if expected_version not in line:
            continue
        version_lines.append(line)
        if ".bin" in lower:
            bin_lines.append(line)
            continue
        unpacked_lines.append(line)

    if unpacked_lines:
        await _emit(
            campaign_id,
            dev_id,
            "success",
            f"Install add verified - found {len(unpacked_lines)} unpackaged entries for {expected_version}",
            host=ip,
        )
        preview_lines = unpacked_lines[:10]
        for pkg_line in preview_lines:
            await _emit(campaign_id, dev_id, "info", pkg_line[:500], host=ip)
        omitted = len(unpacked_lines) - len(preview_lines)
        if omitted > 0:
            await _emit(
                campaign_id,
                dev_id,
                "info",
                f"... {omitted} additional unpackaged entries omitted",
                host=ip,
            )
        return True, None

    if bin_lines and version_lines:
        return (
            False,
            f"Install add verification failed for {expected_version}: only .bin entries found (no unpackaged artifacts)",
        )

    return False, f"Install add verification failed for {expected_version}: no matching unpackaged files found"


async def _detect_model(conn, ip):
    """Detect switch model from show version output."""
    output = await asyncio.to_thread(conn.send_command, "show version", read_timeout=60)
    if not output:
        return None, None

    facts = parse_show_version(output)
    model = facts.model.upper() if facts.model else None
    # The upgrade workflow compares dotted releases (17.9.4a); a classic IOS
    # train such as 15.2(7)E8 stays unknown here, as it always has.
    version = facts.software_version
    if not version or not _DOTTED_RELEASE.match(version):
        version = None
    return model, version


_DOTTED_RELEASE = re.compile(r"\d+\.\d+\.\d+")


# ── Platforms that check the image themselves ──
#
# NX-OS installs straight from the file and says itself whether an image
# fits. A driver with those methods (``Driver.implements``) gets stricter
# steps: a reply that cannot be read stops the step. Every other driver
# keeps the IOS-XE steps.

# How long the switch takes to check a whole image is not documented.
IMAGE_CHECK_READ_TIMEOUT = 1800
SAVE_CONFIG_READ_TIMEOUT = 300


def _image_filesystem(options: dict, device_type: str) -> str:
    """Where the image goes. ``flash:`` is the option's default, so it stands
    for the platform's own filesystem."""
    package = _package_driver(device_type)
    if package:
        return _package_dest_path(package, options)
    chosen = options.get("dest_path") or Driver.image_filesystem
    return get_driver(device_type).image_filesystem if chosen == Driver.image_filesystem else chosen


def _image_release(image_name: str, device_type: str) -> str | None:
    """The release an image file name carries, spelled as ``_detect_release``
    spells the running one."""
    driver = get_driver(device_type)
    if driver.implements("upgrade_image_version"):
        return driver.upgrade_image_version(image_name)
    return _extract_version(image_name)


async def _detect_release(conn, ip, device_type) -> tuple[str | None, str | None]:
    """``(model, running release)`` as ``_detect_model`` reads them, the
    release through the driver when it reads its own."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_running_version"):
        return await _detect_model(conn, ip)
    output = await asyncio.to_thread(conn.send_command, driver.show_version_command(), read_timeout=60) or ""
    if driver.implements("upgrade_model"):
        # A platform whose show version does not name the model.
        command = driver.upgrade_model_show_command()
        model = driver.upgrade_model(await asyncio.to_thread(conn.send_command, command, read_timeout=60) or "")
    else:
        model = parse_show_version(output).model
    return (model.upper() if model else None), driver.upgrade_running_version(output)


def _runs_release(running: str | None, expected: str | None, device_type: str) -> bool:
    """Whether the device runs the target. Where the driver reads the release
    the two must be equal, ``10.6(3)`` is not ``10.6(3s)``, unless the driver
    has its own ``upgrade_release_matches``."""
    if not running or not expected:
        return False
    driver = get_driver(device_type)
    if driver.implements("upgrade_release_matches"):
        return driver.upgrade_release_matches(running, expected)
    if driver.implements("upgrade_running_version"):
        return running == expected
    return expected in running


async def _runs_image(conn, image_name: str, running, expected, device_type) -> tuple[bool, str]:
    """Whether the device runs the target image, and the label it shows. The
    release decides, and the label too on a platform where the same release
    comes with other fixes (an IOS-XR golden ISO)."""
    if not _runs_release(running, expected, device_type):
        return False, ""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_running_label"):
        return True, ""
    output = await asyncio.to_thread(conn.send_command, driver.show_version_command(), read_timeout=60) or ""
    return driver.upgrade_on_target(image_name, output), driver.upgrade_running_label(output)


def _wrong_label(label: str) -> str:
    """Added to a version mismatch when only the label is wrong."""
    return f" with the label of the golden ISO (the running label is {label or 'not shown'})"


async def _read_problem(conn, command: str, parse, read_timeout: int = 60) -> str:
    """Send ``command`` and return what ``parse`` finds wrong with the reply.
    A reply that does not come is a problem too."""
    try:
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=read_timeout)
    except Exception as exc:
        return f"{command} failed ({exc})"
    return parse(output or "")


async def _open_change_gate(conn, device_type) -> str:
    """Why a change already under way on the device (an open configuration
    session, a running install) rules an upgrade out, or ``""``."""
    driver = get_driver(device_type)
    problem = ""
    if driver.implements("upgrade_session_show_command"):
        problem = await _read_problem(conn, driver.upgrade_session_show_command(), driver.parse_session_problem)
    if not problem and driver.implements("upgrade_install_status_show_command"):

        def running(output: str) -> str:
            busy = driver.parse_install_status(output) == "running"
            return "An install is already running on the switch; wait for it to end" if busy else ""

        problem = await _read_problem(conn, driver.upgrade_install_status_show_command(), running)
    return problem


async def _boot_image_missing(conn, device_type) -> str:
    """Why the image the device boots is not shown to be on it, or ``""``,
    where the driver can tell."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_boot_image_missing"):
        return ""
    state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    if state is None:
        return f"The boot settings could not be read ({note})"
    listing = driver.upgrade_storage_commands()[0]
    return await _read_problem(conn, listing, functools.partial(driver.upgrade_boot_image_missing, state))


async def _emit_upgrade_advisories(conn, campaign_id, dev_id, ip, device_type) -> None:
    """Log what the driver only warns about. A command that fails is a warning
    too, never a stop."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_advisory_show_commands"):
        return
    outputs = {}
    for command in driver.upgrade_advisory_show_commands():
        try:
            outputs[command] = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
        except Exception as exc:
            await _emit(campaign_id, dev_id, "warn", f"{command} failed ({exc})", host=ip)
            await _require_session(conn)
    for warning in driver.parse_upgrade_advisories(outputs):
        await _emit(campaign_id, dev_id, "warn", warning, host=ip)


async def _boot_overwrite_refusal(conn, device_type, path: str) -> str:
    """Why the file at ``path``, which is not the server's copy, must not be
    copied over, or ``""``."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_overwrite_refusal"):
        return ""
    state, _note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    refusal = driver.upgrade_overwrite_refusal(path, state)
    return refusal and f"{refusal}. The {os.path.basename(path.replace(':', '/'))} on flash is not the server's copy"


async def _server_checksum(image_path: str, algorithm: str) -> str:
    """The server copy's SHA-256 or SHA-512 as recorded for the image. One stored
    before that was kept is computed from the file and recorded now."""
    image = await db.get_upgrade_image_by_filename(os.path.basename(image_path))
    stored = (image or {}).get(f"{algorithm}_hash")
    if stored:
        return stored
    digest = await asyncio.to_thread(_compute_checksum, image_path, algorithm)
    if image:
        await db.update_upgrade_image(image["id"], **{f"{algorithm}_hash": digest})
    return digest


async def _save_running_config(conn, device_type) -> str:
    """Save the running configuration. Returns why the reply does not show it
    was saved, where the driver can tell, else ``""``; raises when the
    command failed on a platform whose reply is not read."""
    driver = get_driver(device_type)
    if not _needs_config_save(device_type):
        return ""
    if not driver.implements("parse_save_problem"):
        await asyncio.to_thread(conn.send_command, "write memory", read_timeout=SAVE_CONFIG_READ_TIMEOUT)
        return ""
    for command in driver.save_config_commands():
        problem = await _read_problem(conn, command, driver.parse_save_problem, SAVE_CONFIG_READ_TIMEOUT)
        if problem:
            return problem
    return ""


def _image_refusal(image_name, dest_path, model, running, device_type, *, issu: bool = False) -> str:
    """Why this image must not be copied to or installed on this device, or
    ``""``: its name, the model, the release step or the filesystem.
    ``_package_gate`` decides that for a platform with the package checks."""
    driver = get_driver(device_type)
    if _package_driver(device_type) or not driver.implements("upgrade_image_problem"):
        return ""
    problem = driver.upgrade_image_problem(image_name, model) or driver.upgrade_release_problem(
        running, driver.upgrade_image_version(image_name), issu=issu
    )
    if problem or _has_slots(driver) or _has_backup_slot(driver):
        return problem
    try:
        driver.upgrade_checksum_show_command(f"{dest_path}{image_name}")
    except DriverInputError as exc:
        return str(exc)
    return ""


async def _read_image_file_state(conn, device_type):
    """What a device that boots an image file reports (the driver's own state),
    or None for a platform without that capability.  Raises ``ValueError``
    when the device does not answer as that platform."""

    def send(command: str) -> str:
        return conn.send_command(command, read_timeout=60) or ""

    try:
        state = await asyncio.to_thread(get_driver(device_type).read_upgrade_state, send)
    except DriverCapabilityError:
        return None
    if not state.kind:
        raise ValueError(f"show version was not recognised as {get_driver(device_type).display_name}")
    return state


async def _record_detected(dev_id, model, version, state, *, keep_members: bool = False) -> None:
    """Keep what a device was just read as. ``stack_members`` is what the
    Activate dialog says will reload; without a ``state`` (a platform with an
    install step) it is 0, not known, so no count of an earlier read stays.
    ``keep_members``: a switch with a backup slot, whose own steps record the
    count and whose Check status needs it to find a missing unit."""
    fields = {} if keep_members else {"stack_members": state.stack_size if state else 0}
    if model:
        fields.update(model=model, current_version=version or "")
    if fields:
        await db.update_upgrade_device(dev_id, **fields)


def _image_on_flash(conn, driver, image_name, dest_path) -> bool:
    path = f"{dest_path}{image_name}"
    try:
        command = driver.upgrade_file_show_command(path)
    except DriverCapabilityError:
        return _check_image_exists(conn, image_name, dest_path)
    return bool(driver.parse_file_size(path, conn.send_command(command, read_timeout=60)))


async def _image_matches(conn, driver, image_name, dest_path, image_path, local_md5) -> bool:
    """Whether the image on flash is the server's copy, on a platform that
    boots an image file: by MD5, or by size when the hash is skipped
    (``local_md5`` None). A lost session raises, so it is never taken for
    a file that differs."""
    path = f"{dest_path}{image_name}"
    if local_md5:
        output = await asyncio.to_thread(conn.send_command, driver.upgrade_md5_command(path), read_timeout=900)
        return driver.parse_md5(output) == local_md5.lower()
    output = await asyncio.to_thread(conn.send_command, driver.upgrade_file_show_command(path), read_timeout=60)
    return driver.parse_file_size(path, output) == os.path.getsize(image_path)


async def _image_file_storage_gate(
    conn, campaign_id, dev_id, ip, driver, state, image_path, image_name, dest_path, on_flash
) -> str:
    """Why flash has no room for the image, or ``""``.  Free space that cannot
    be read refuses: a full flash invites someone to delete the only good image."""
    needed = driver.upgrade_storage_plan(
        image_name, os.path.getsize(image_path), image_on_flash=on_flash, stack_members=list(state.members)
    )
    for name, size in needed.items():
        if not size:
            continue
        filesystem = name or dest_path
        command = driver.upgrade_storage_show_command(filesystem)
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=60)
        refusal = driver.upgrade_storage_refusal(filesystem, output, size)
        if refusal:
            return refusal
        await _emit(campaign_id, dev_id, "info", f"Flash space OK on {filesystem} ({size} bytes needed)", host=ip)
    await _emit(
        campaign_id,
        dev_id,
        "info",
        "Plexus does not check DRAM: confirm in the release notes that the device has enough for this release",
        host=ip,
    )
    return ""


async def _copied_image_problem(
    conn,
    image_name,
    dest_path,
    image_path,
    local_md5,
    device_type,
    *,
    command: str = "",
    recorded: set[str] | frozenset[str] = frozenset(),
) -> str:
    """Why the image on the device is not the server's copy, or ``""``.
    ``command`` shows its checksum when it is not a software image.
    ``recorded``: other checksums that are accepted (``_flash_image_problem``).

    Compares the MD5. Without ``local_md5`` (``skip_md5``) a driver that can
    read the file's size has that compared, so a copy that was cut off is
    still found. Raises when such a driver's reply cannot be read.
    """
    driver = get_driver(device_type)
    if driver.implements("upgrade_file_show_command"):
        if await _image_matches(conn, driver, image_name, dest_path, image_path, local_md5):
            return ""
        return f"{'MD5' if local_md5 else 'Size'} mismatch after transfer"
    if not driver.implements("upgrade_checksum_show_command"):
        if local_md5 and not await _verify_md5_on_switch(conn, image_name, dest_path, local_md5):
            return "MD5 mismatch after transfer"
        return ""
    if not local_md5 and not driver.implements("parse_image_size"):
        return ""
    if not local_md5:
        listing = await asyncio.to_thread(conn.send_command, f"dir {dest_path}{image_name}", read_timeout=60) or ""
        size, expected = driver.parse_image_size(listing, image_name), os.path.getsize(image_path)
        if size is None:
            raise ValueError(f"The size of {image_name} on {dest_path} could not be read")
        return "" if size == expected else f"Image size mismatch: {size} bytes on {dest_path}, {expected} expected"
    command = command or driver.upgrade_checksum_show_command(f"{dest_path}{image_name}")
    wanted = local_md5.lower()
    if driver.image_checksum != "md5":
        wanted = await _server_checksum(image_path, driver.image_checksum)
    digest = await _device_checksum(conn, driver, image_name, command)
    return "" if digest == wanted or digest in recorded else f"{_checksum_name(driver)} mismatch after transfer"


async def _device_checksum(conn, driver: Driver, image_name: str, command: str) -> str:
    """The checksum the device computes; raises when it shows none."""
    output = await asyncio.to_thread(conn.send_command, command, read_timeout=900) or ""
    digest = driver.parse_checksum(output)
    if digest is None:
        raise ValueError(
            f"The {_checksum_name(driver)} of {image_name} could not be read: {output.strip()[:300] or 'no reply'}"
        )
    return digest


async def _flash_image_problem(
    conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
) -> str:
    """``_copied_image_problem`` for a file that was on the device already. A
    switch can rewrite an image when it reloads, so the checksum recorded while
    this switch ran the file is as good as the server's."""
    driver = get_driver(device_type)
    recorded: set[str] = set()
    if local_md5 and driver.implements("upgrade_boot_image_commands"):
        recorded = await db.get_recorded_boot_checksums(dev_id, f"{dest_path}{image_name}")
    problem = await _copied_image_problem(
        conn, image_name, dest_path, image_path, local_md5, device_type, recorded=recorded
    )
    if recorded and not problem:
        await _emit(
            campaign_id,
            dev_id,
            "info",
            f"The {_checksum_name(driver)} is the server copy's or the one recorded while this switch ran the image",
            host=ip,
        )
    return problem


def _checksum_name(driver: Driver) -> str:
    return {"md5": "MD5", "sha512": "SHA-512"}[driver.image_checksum]


def _compute_checksum(path: str, algorithm: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


async def _storage_gate(
    conn, device_type, red, image_name, image_size: int, *, image_ready: bool, warnings: list[str] | None = None
) -> str:
    """Why the device has no room for the image, or ``""``, on a platform that
    installs from the file. Every supervisor needs room for the image and a
    tenth more; a supervisor that holds the image already needs that tenth
    only. A standby gets its copy from the switch during the install."""
    driver = get_driver(device_type)
    dual = bool(red and red.get("redundant"))
    if not dual and driver.implements("upgrade_module_show_command"):
        # A standby that is down is not in the redundancy reply.
        modules, note = await _read_upgrade_show(conn, device_type, "upgrade_module_show_command", "parse_module_state")
        if modules is None:
            return f"Whether the switch has a second supervisor could not be read ({note})"
        dual = sum(1 for module in modules.get("modules") or [] if module.get("supervisor")) > 1
    # A platform with its own figures; a damaged copy is replaced, so its
    # room counts as free.
    own_figures = driver.implements("upgrade_storage_needed")
    full = _flash_space_needed(image_size, False, unpacks=False)
    problems = []
    for index, command in enumerate(driver.upgrade_storage_commands(dual_supervisor=dual)):

        def no_room(output: str, active: bool = index == 0, command: str = command) -> str:
            held = image_ready if active else driver.parse_image_size(output, image_name) == image_size
            needed = full - image_size if held else full
            if own_figures:
                needed = driver.upgrade_storage_needed(image_size, on_device=held)
                needed -= 0 if held else driver.parse_image_size(output, image_name) or 0
            if warnings is not None and (unread := driver.upgrade_storage_warning({command: output})):
                warnings.append(unread)
            check = driver.upgrade_held_storage_problem if held else driver.upgrade_storage_problem
            return check({command: output}, needed)

        problems.append(await _read_problem(conn, command, no_room))
    return "; ".join(problem for problem in problems if problem)


async def _accepted_image_gate(
    conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options, *, activating: bool = False
) -> str:
    """Ask the device itself whether it takes the image, or ``""`` on a
    platform with no such check. Changes nothing on the device. Both replies
    go to the device's log in full, and a reply that is not a clear yes, or no
    reply because the session dropped, is returned as the reason.
    ``activating``: with the ISSU option, a module that would be disrupted is
    a reason too."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_compatibility_show_command"):
        return ""
    path = f"{dest_path}{image_name}"
    issu = bool(options.get("issu"))

    async def ask(command: str) -> str:
        await _emit(campaign_id, dev_id, "info", f"Checking the image on the switch: {command}", host=ip)
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=IMAGE_CHECK_READ_TIMEOUT) or ""
        await _emit(campaign_id, dev_id, "info", output.strip() or "(no reply)", host=ip)
        return output

    try:
        problem = driver.parse_compatibility_problem(await ask(driver.upgrade_compatibility_show_command(path)))
        if problem:
            return problem
        impact = await ask(driver.upgrade_impact_show_command(path, issu=issu))
        problem = driver.upgrade_impact_problem(impact)
    except Exception as exc:
        return f"The switch could not be asked whether it takes the image: {exc}"
    if problem:
        return problem
    modules = driver.parse_upgrade_impact(impact)["modules"]
    summary = ", ".join(f"module {module['module']} {module['impact']}" for module in modules)
    await _emit(campaign_id, dev_id, "success", f"The switch accepts the image ({summary})", host=ip)
    not_in_service = driver.upgrade_impact_problem(impact, issu=True) if issu else ""
    if not_in_service and activating:
        return f"{not_in_service}. Turn the ISSU option off for a disruptive upgrade"
    # The copy is good for a disruptive upgrade too, so this does not fail it.
    if not_in_service:
        await _emit(campaign_id, dev_id, "warn", f"The ISSU option is on, but: {not_in_service}", host=ip)
    return ""


async def _own_checks_before_activate(
    conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options
) -> str:
    """What a platform that checks the image itself is asked before it is
    activated, or ``""`` on any other: the copy on the device against the
    server's, a change under way, the rest of Prestage's health check
    (``skip_health_check`` skips it here too) and what rules an in-service
    upgrade out. A reply that cannot be read is a reason to stop. A platform
    with the package checks has its own (``_package_gate``)."""
    driver = get_driver(device_type)
    slots = _has_slots(driver)  # ``_slot_gate`` compared the image
    if _package_driver(device_type) or not (slots or driver.implements("upgrade_checksum_show_command")):
        return ""
    try:
        local_image = None if slots else _local_image_path(image_name)
    except HTTPException:
        local_image = None
    local_md5 = None
    if not slots and not options.get("skip_md5"):
        if local_image is None:
            return f"Image {image_name} is not stored on the server, so the copy on the switch cannot be checked"
        await _emit(campaign_id, dev_id, "info", "Comparing the image on the switch with the server copy...", host=ip)
        local_md5 = await asyncio.to_thread(_compute_md5, local_image)
    if local_image is not None:
        try:
            problem = await _flash_image_problem(
                conn, campaign_id, dev_id, ip, image_name, dest_path, local_image, local_md5, device_type
            )
        except Exception as exc:
            return f"The image on the switch could not be checked: {exc}"
        if problem:
            return f"{problem.replace(' after transfer', '')}: run Transfer again"
    problem = await _open_change_gate(conn, device_type)
    if problem:
        return problem
    if not options.get("skip_health_check"):
        warnings, critical = await _resource_problems(conn, device_type)
        environment = await _environment_problems(conn, device_type)
        if critical or environment:
            return f"Health check failed: {'; '.join([*warnings, *environment])}"
        for warning in warnings:
            await _emit(campaign_id, dev_id, "warn", warning, host=ip)
    if not options.get("issu"):
        return ""
    outputs = {}
    for command in driver.upgrade_issu_show_commands():
        try:
            outputs[command] = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
        except Exception as exc:
            return f"ISSU: {command} failed ({exc})"
        await _emit(campaign_id, dev_id, "info", f"{command}\n{outputs[command].strip() or '(no reply)'}", host=ip)
    problems = driver.parse_issu_problems(outputs)
    return f"ISSU is not possible: {'; '.join(problems)}" if problems else ""


# ── PRESTAGE ─────────────────────────────────────────────────────────────────


# ── Platforms that install from the package file ────────────────────────────
#
# Prestage and Transfer are the same for every platform but for the steps
# below, which a driver that installs from the package file (Junos) brings
# itself: see "Checks of a platform that installs from the package file" in
# ``netcontrol/drivers/base.py``.

_COPY_TO_ALTERNATE = "copy_to_alternate"  # campaign option: Copy to alternate partition first
_CHECKSUM_READ_TIMEOUT = 900
_VALIDATE_READ_TIMEOUT = 1800
_CLEANUP_READ_TIMEOUT = 300
_ALTERNATE_COPY_READ_TIMEOUT = 3600


def _package_driver(device_type: str) -> Driver | None:
    """The driver of a platform with the package checks, else None."""
    driver = get_driver(device_type)
    try:
        driver.upgrade_refusal_commands()
    except DriverCapabilityError:
        return None
    return driver


def _needs_config_save(device_type: str) -> bool:
    """False on a platform whose committed configuration is already the
    startup one (its driver lists no save command)."""
    driver = get_driver(device_type)
    if not driver.upgrade_saves_config:
        return False
    try:
        return bool(driver.save_config_commands())
    except DriverCapabilityError:
        return True


def _package_dest_path(package: Driver, options: dict) -> str:
    """The folder a package is copied to: the campaign's, unless that names a
    flash file system, which is the campaign form's default and not a folder
    of this platform."""
    chosen = str(options.get("dest_path") or "")
    if not chosen or _SAFE_DEST_PATH_RE.match(chosen):
        return package.upgrade_default_dest_path()
    return chosen


def _package_move_problem(package: Driver, image_name, dest_path, model, running, issu: bool) -> str:
    """Why ``model`` may not go from ``running`` to the release of ``image_name``, or ``""``."""
    problem = (
        package.upgrade_image_problem(image_name, model)
        or package.upgrade_dest_path_problem(dest_path)
        or package.upgrade_release_problem(running, package.upgrade_image_version(image_name), issu=issu, model=model)
    )
    if problem:
        return problem
    try:
        # The driver refuses here what depends on the command itself. Nothing is sent.
        package.upgrade_activate_commands_from(f"{dest_path}{image_name}", running=running, model=model)
    except DriverInputError as exc:
        return str(exc)
    return ""


class _PackageGate(NamedTuple):
    problem: str
    members: int
    configs: tuple[str, str]  # as ``_read_device_configs`` returns them


async def _package_refusal_replies(conn, package: Driver) -> dict[str, str]:
    """The replies the driver reads refusals and the member count from."""
    return {
        command: str(await asyncio.to_thread(conn.send_command, command, read_timeout=60) or "")
        for command in package.upgrade_refusal_commands()
    }


async def _package_gate(conn, package: Driver, device_type, image_name, dest_path, model, running, options):
    """The refusals no campaign option lifts, read before anything changes.
    A read that fails raises, which fails the device too."""
    outputs = await _package_refusal_replies(conn, package)
    configs = await asyncio.to_thread(_read_device_configs, conn, device_type)
    problems = package.upgrade_refusals(outputs, configs[0])
    issu = bool(options.get("issu"))
    if image_name:
        problems.append(_package_move_problem(package, image_name, dest_path, model, running, issu))
    elif issu:
        problems.append(package.upgrade_release_problem(running, None, issu=True, model=model))
    problem = "; ".join(dict.fromkeys(p for p in problems if p))
    return _PackageGate(problem, package.upgrade_member_count(outputs), configs)


async def _require_session(conn) -> None:
    """Raise when the session is gone: the best-effort steps of Prestage log
    a failed read and go on, which must not pass a device nobody reached."""
    if not await _session_alive(conn):
        raise ConnectionError("The session to the device closed")


async def _package_storage_problem(conn, package: Driver, needed: int, members: int) -> str:
    outputs = {
        command: str(await asyncio.to_thread(conn.send_command, command, read_timeout=60) or "")
        for command in package.upgrade_storage_commands(members=members)
    }
    return package.upgrade_storage_problem(outputs, needed, members=members)


async def _package_md5(conn, package: Driver, image_path: str) -> str | None:
    """The MD5 the device computes for ``image_path``; None when it is not there."""
    command = package.upgrade_checksum_show_command(image_path)
    output = await asyncio.to_thread(conn.send_command, command, read_timeout=_CHECKSUM_READ_TIMEOUT)
    return package.parse_checksum(output or "")


async def _validate_package(conn, campaign_id, dev_id, ip, package: Driver, image_path, running, target, model) -> str:
    """Have the device check its configuration against the package; installs
    nothing. Returns the device's reason to stop, or ``""``."""
    unchecked = package.upgrade_unvalidated_reason(running, target, model)
    if unchecked:
        await _emit(campaign_id, dev_id, "warn", unchecked, host=ip)
        return ""
    await _emit(campaign_id, dev_id, "info", f"Checking the configuration against {target}...", host=ip)
    command = package.upgrade_validate_command(image_path)
    output = await asyncio.to_thread(conn.send_command, command, read_timeout=_VALIDATE_READ_TIMEOUT)
    problem = package.parse_validate_problem(output or "")
    if problem:
        return f"The device did not accept the package: {problem}"
    await _emit(campaign_id, dev_id, "success", "The device accepted the package for its configuration", host=ip)
    return ""


async def _clean_package_storage(conn, campaign_id, dev_id, ip, package: Driver, image_path, running, members) -> None:
    """Free storage by deleting the files the device lists, unless the list
    holds one the upgrade or a rollback needs. Never fails the device."""

    async def skipped(why: str) -> None:
        await _emit(campaign_id, dev_id, "warn", f"Storage cleanup skipped: {why}", host=ip)

    if not image_path:
        await skipped("no target image, so what must be kept is not known")
        return
    try:
        command = package.upgrade_cleanup_preview_command()
        listing = await asyncio.to_thread(conn.send_command, command, read_timeout=_CLEANUP_READ_TIMEOUT)
        problem = package.upgrade_cleanup_problem(listing or "", image_path, running)
        if problem:
            await skipped(problem)
            return
        paths = package.parse_cleanup_preview(listing or "") or []
        if not paths:
            await _emit(campaign_id, dev_id, "info", "Storage cleanup: nothing to delete", host=ip)
            return
        where = " on the primary member only" if members > 1 else ""
        shown = ", ".join(paths[:20]) + (f" and {len(paths) - 20} more" if len(paths) > 20 else "")
        await _emit(campaign_id, dev_id, "info", f"Deleting {len(paths)} file(s){where}: {shown}", host=ip)
        command = package.upgrade_cleanup_command()
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=_CLEANUP_READ_TIMEOUT)
        if command_rejected(output or ""):
            await skipped("the device rejected the command")
            return
        await _emit(campaign_id, dev_id, "success", "Storage cleaned", host=ip)
    except Exception as exc:
        await _emit(campaign_id, dev_id, "warn", f"Storage cleanup failed: {exc}", host=ip)


async def _copy_to_alternate(conn, campaign_id, dev_id, ip, package: Driver, model, members) -> str:
    """Copy the running release to the alternate partition as a fallback.
    Returns why it failed, or ``""``; a model without one is only a warning."""
    try:
        command = package.upgrade_alternate_copy_command(model or "", members=members)
    except DriverCapabilityError as exc:
        await _emit(campaign_id, dev_id, "warn", f"Copy to alternate partition skipped: {exc}", host=ip)
        return ""
    await _emit(
        campaign_id,
        dev_id,
        "info",
        "Copying the running release to the alternate partition, over what it holds. This can take many minutes...",
        host=ip,
    )
    for step in (command, package.upgrade_alternate_copy_show_command()):
        output = await asyncio.to_thread(conn.send_command, step, read_timeout=_ALTERNATE_COPY_READ_TIMEOUT)
        problem = package.parse_alternate_copy_problem(output or "")
        if problem:
            return f"Copy to alternate partition failed: {problem}"
    await _emit(campaign_id, dev_id, "success", "The running release is on the alternate partition", host=ip)
    return ""


async def _open_install_gate(conn, campaign_id, dev_id, ip, device_type, running_version, options) -> str | None:
    """Why Prestage stops at an install left open on the device, or None.
    A state that cannot be read is a warning, a lost session raises."""
    state, note = await _read_install_state(conn, device_type)
    if state is None:
        await _require_session(conn)
        if note:
            await _emit(campaign_id, dev_id, "warn", f"Install state check skipped: {note} - continuing", host=ip)
        return None
    await _emit(campaign_id, dev_id, "info", f"Install state: {_install_state_text(state)}", host=ip)
    if not _install_pending(state):
        return None
    if options.get("commit_pending_install") and _can_commit_pending(state, running_version):
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"Running version {running_version} is not committed; Activate commits it first",
            host=ip,
        )
        return None
    return (
        f"An install is left open on the device ({_install_state_text(state)}); commit it or reload first. "
        "Nothing was changed"
    )


async def _report_upgrade_path(conn, campaign_id, dev_id, ip, driver, image_name, dest_path, model) -> None:
    """Log what the device says about moving to an image it already holds.
    Nothing is refused on it."""
    if not image_name or driver.upgrade_image_problem(image_name, model):
        return
    try:
        command = driver.upgrade_path_show_command(f"{dest_path}{image_name}")
        if not await asyncio.to_thread(_image_on_flash, conn, driver, image_name, dest_path):
            await _emit(
                campaign_id,
                dev_id,
                "info",
                f"{image_name} is not on the device yet: the upgrade path is not checked",
                host=ip,
            )
            return
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=300)
        answer = driver.parse_upgrade_path(output or "")
    except Exception as exc:
        await _emit(campaign_id, dev_id, "warn", f"The upgrade path could not be checked: {exc}", host=ip)
        return
    if answer:
        await _emit(campaign_id, dev_id, "info", f"{command}:\n{answer[:2000]}", host=ip)
    else:
        await _emit(campaign_id, dev_id, "warn", "The upgrade path could not be read", host=ip)


async def _report_firmware(conn, campaign_id, dev_id, ip, device_type) -> None:
    """Warn about hardware firmware that is not current."""
    state, note = await _read_upgrade_show(conn, device_type, "upgrade_firmware_show_command", "parse_firmware_state")
    if state is None:
        if note:
            await _emit(campaign_id, dev_id, "warn", f"Firmware state could not be read: {note}", host=ip)
    elif state["not_current"]:
        await _emit(
            campaign_id, dev_id, "warn", f"Firmware not current: {'; '.join(state['not_current'][:10])}", host=ip
        )


async def _device_prestage(campaign_id, dev, credentials, image_map, options):
    """Prestage (``_run_prestage``), leaving a failed Activate or Verify of
    ``dev`` as it was: the phase stays ``failed`` with its reason. A Prestage
    that fails shows its own error ahead of that reason."""
    phase, reason = _result_kept(dev)
    failed_reason = reason if phase == "failed" else None
    await _run_prestage(campaign_id, dev, credentials, image_map, options, failed_reason)
    if not failed_reason:
        return
    row = await db.get_upgrade_device(dev["id"]) or {}
    if row.get("prestage_status") == "failed":
        message = f"{row.get('error_message') or 'Prestage failed'}{_STILL_FAILED}{failed_reason}"
        await db.update_upgrade_device(dev["id"], error_message=message)
        await _emit_device_status(campaign_id, dev["id"], error_message=message)


async def _run_prestage(campaign_id, dev, credentials, image_map, options, failed_reason):
    """Prestage: health check, backup config, save it, and where ``install add``
    is a step of its own, remove inactive packages.

    A backup (unless ``skip_backup``) or a save that fails, a lost session
    included, fails the device before anything is removed from it."""
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)
    earlier = await _earlier_activate(_package_driver(device_type), dev, options)

    await _start_device_phase(
        campaign_id,
        dev_id,
        "prestage_status",
        phase="prestage",
        error_message=failed_reason or "",
        started_at=earlier.started_at or datetime.now(UTC).isoformat(),
    )
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip}...", host=ip)

    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await db.update_upgrade_device(
            dev_id, prestage_status="failed", phase="failed", error_message=f"Connection failed: {e}"
        )
        await _emit_device_status(
            campaign_id, dev_id, prestage_status="failed", error_message=f"Connection failed: {e}"
        )
        await _emit(campaign_id, dev_id, "error", f"Connection failed: {e}", host=ip)
        return

    try:
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)
        package = _package_driver(device_type)

        # Detect model and current version
        state = await _read_image_file_state(conn, device_type)
        if state is None:
            model, current_version = await _detect_release(conn, ip, device_type)
        else:
            model, current_version = state.model, state.release
            details = [f"Running image: {state.running_image or 'not read'}"]
            if state.config_register:
                details.append(f"configuration register {state.config_register}")
            if state.members:
                details.append("stack " + ", ".join(f"{n} {value}" for n, value in state.members.items()))
            await _emit(campaign_id, dev_id, "info", "; ".join(details), host=ip)
        keep = _has_backup_slot(get_driver(device_type))
        await _record_detected(dev_id, model, current_version, state, keep_members=keep)
        target_image = None
        if model:
            await _emit(campaign_id, dev_id, "info", f"Model: {model}, Version: {current_version}", host=ip)

            # Resolve target image from image map
            target_image = _resolve_image(model, image_map)
            if target_image:
                await db.update_upgrade_device(dev_id, target_image=target_image)
                await _emit(campaign_id, dev_id, "info", f"Target image: {target_image}", host=ip)
            else:
                await _emit(campaign_id, dev_id, "warn", f"No image map match for model {model}", host=ip)

        # Boot mode: install-mode upgrades (and ISSU) cannot run on a
        # BUNDLE-mode switch, so say so now rather than after the copy.
        # The boot variables decide whether the reload boots the activated
        # packages at all; no option overrides either check.
        driver = get_driver(device_type)
        boot_err = await _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type)
        # A backup slot has its own reading of them (``_backup_slot_gate``).
        if not boot_err and not _has_backup_slot(driver):
            boot_err = await _boot_vars_gate(conn, campaign_id, dev_id, ip, device_type, state)
        if not boot_err and not package and driver.implements("upgrade_running_version") and not current_version:
            boot_err = f"show version does not show a {driver.display_name} release, so the device is not upgraded"
        if not boot_err:
            boot_err = await _open_change_gate(conn, device_type)
        if not boot_err and driver.upgrade_install_state_show_commands():
            boot_err = await _open_install_gate(conn, campaign_id, dev_id, ip, device_type, current_version, options)
        if not boot_err:
            boot_err = await _boot_image_missing(conn, device_type)
        if boot_err:
            await _fail_upgrade_device(campaign_id, dev_id, ip, boot_err, status_keys=("prestage_status",))
            return

        # A ``.swi`` under another name (``_images_for_device``): say so here,
        # not only at Transfer.
        if target_image and driver.upgrade_adopts_default_images:
            name = os.path.basename(target_image)
            problem = driver.upgrade_image_problem(name)
            if problem:
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, f"{name}: {problem}", status_keys=("prestage_status",)
                )
                return

        if _has_backup_slot(driver) and await _backup_slot_prestage(
            conn, campaign_id, dev, device_type, target_image, model, current_version, failed_reason
        ):
            return

        # What the platform refuses whatever the campaign's options.
        gate = None
        image_name = os.path.basename(target_image or "")
        dest_path = _image_filesystem(options, device_type)
        on_target = bool(package) and _runs_release(
            current_version, _image_release(image_name, device_type), device_type
        )
        if package:
            if earlier.install_until and not on_target:
                await _fail_upgrade_device(
                    campaign_id,
                    dev_id,
                    ip,
                    f"{_MAY_STILL_INSTALL}. Nothing was changed; run Activate again, which waits for it",
                    status_keys=("prestage_status",),
                )
                return
            gate = await _package_gate(
                conn, package, device_type, image_name, dest_path, model, current_version, options
            )
            if gate.problem:
                await _fail_upgrade_device(campaign_id, dev_id, ip, gate.problem, status_keys=("prestage_status",))
                return

        # Health check (``skip_health_check`` skips only this)
        if not options.get("skip_health_check"):
            await _emit(campaign_id, dev_id, "info", "Running pre-flight health check...", host=ip)
            passed, warnings = await _health_check(
                conn, ip, device_type=device_type, issu=bool(options.get("issu")), upgrade_state=state, model=model
            )
            if package:
                await _require_session(conn)
            health = "passed" if passed else "failed"
            await db.update_upgrade_device(dev_id, health_status=health)

            if not passed:
                await _emit(campaign_id, dev_id, "error", f"Health check FAILED: {'; '.join(warnings)}", host=ip)
                await db.update_upgrade_device(
                    dev_id, prestage_status="failed", phase="failed", error_message="Health check failed"
                )
                await _emit_device_status(
                    campaign_id, dev_id, prestage_status="failed", error_message="Health check failed"
                )
                await asyncio.to_thread(conn.disconnect)
                return
            else:
                status_msg = "Health check passed"
                if warnings:
                    status_msg += f" (warnings: {'; '.join(warnings)})"
                await _emit(campaign_id, dev_id, "success", status_msg, host=ip)

        if not driver.upgrade_prestage_copies:  # else the copy step logs them
            await _emit_upgrade_advisories(conn, campaign_id, dev_id, ip, device_type)

        # Backup config
        if not options.get("skip_backup"):
            await _emit(campaign_id, dev_id, "info", "Backing up running-config...", host=ip)
            try:
                if gate:
                    config, config_full = gate.configs
                else:
                    config, config_full = await asyncio.to_thread(_read_device_configs, conn, device_type)
                if not config.strip():
                    raise ValueError("the device returned no configuration")
                if dev.get("host_id"):
                    # The same record every other feature reads (Config Backups).
                    await store_device_config(int(dev["host_id"]), config, config_full, capture_method="upgrade")
                os.makedirs(BACKUPS_DIR, exist_ok=True)
                hostname = dev.get("hostname") or ip
                clean = re.sub(r"[^\w\-.]", "_", hostname)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                # The campaign id names the owner (see _backup_campaign_id).
                backup_file = _safe_path_in(BACKUPS_DIR, f"backup_{clean}_{ts}_campaign{int(campaign_id)}.txt")
                if backup_file is None:
                    raise ValueError("backup file name is not inside the backups directory")
                with open(backup_file, "w", encoding="utf-8") as f:
                    f.write(config)
                await _emit(campaign_id, dev_id, "success", f"Config backed up to {backup_file}", host=ip)
            except Exception as e:
                await _fail_upgrade_device(
                    campaign_id,
                    dev_id,
                    ip,
                    f"Config backup failed, run Prestage again: {str(e) or type(e).__name__}",
                    status_keys=("prestage_status",),
                )
                return

        # Save the configuration. Prestage changes nothing on a switch with a
        # backup slot, or one it copies the image to: its Activate saves.
        if _needs_config_save(device_type) and not (_has_backup_slot(driver) or driver.upgrade_prestage_copies):
            await _emit(campaign_id, dev_id, "info", "Saving the running configuration...", host=ip)
            try:
                save_err = await _save_running_config(conn, device_type)
            except Exception as e:
                save_err = f"Configuration not saved (write memory), run Prestage again: {str(e) or type(e).__name__}"
            if save_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, save_err, status_keys=("prestage_status",))
                return
            await _emit(campaign_id, dev_id, "success", "Configuration saved", host=ip)

        # Read only, and only where the driver names the commands.
        if driver.implements("upgrade_path_show_command"):
            await _report_upgrade_path(conn, campaign_id, dev_id, ip, driver, image_name, dest_path, model)
            await _require_session(conn)
        if driver.implements("upgrade_firmware_show_command"):
            await _report_firmware(conn, campaign_id, dev_id, ip, device_type)
            await _require_session(conn)

        # Free storage: the platform's own cleanup, or the inactive packages,
        # which only install add leaves behind.
        if package:
            image_path = f"{dest_path}{image_name}" if image_name else ""
            members = gate.members if gate else 1
            await _clean_package_storage(conn, campaign_id, dev_id, ip, package, image_path, current_version, members)
            await _require_session(conn)
            if options.get(_COPY_TO_ALTERNATE) and on_target:
                # It would replace the old release, the way back, with the new one.
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    "Copy to alternate partition skipped: the device already runs the target release",
                    host=ip,
                )
            elif options.get(_COPY_TO_ALTERNATE):
                copy_err = await _copy_to_alternate(conn, campaign_id, dev_id, ip, package, model, members)
                if copy_err:
                    await _fail_upgrade_device(campaign_id, dev_id, ip, copy_err, status_keys=("prestage_status",))
                    return
        elif driver.upgrade_has_discrete_prestage():
            await _emit(campaign_id, dev_id, "info", "Removing inactive packages...", host=ip)
            try:
                output = await asyncio.to_thread(
                    conn.send_command,
                    "install remove inactive",
                    expect_string=r"#|proceed|y/n|\[yes/no\]|\[y/n\]",
                    read_timeout=300,
                )
                if any(x in output.lower() for x in ["proceed", "y/n", "yes/no"]):
                    output += await asyncio.to_thread(
                        conn.send_command,
                        "y",
                        expect_string=r"#",
                        read_timeout=600,
                    )
                await _emit(campaign_id, dev_id, "success", "Inactive packages removed", host=ip)
            except Exception as e:
                await _emit(campaign_id, dev_id, "warn", f"Install remove inactive: {e}", host=ip)

        if driver.upgrade_prestage_copies and not await _prestage_copy(
            conn, campaign_id, dev_id, ip, credentials, options, device_type, target_image, model, current_version
        ):
            return

        await db.update_upgrade_device(
            dev_id,
            prestage_status="completed",
            phase="prestage_done" if failed_reason is None else "failed",
            phase_detail="Prestage completed successfully",
        )
        await _emit_device_status(campaign_id, dev_id, prestage_status="completed")
        await _emit(campaign_id, dev_id, "success", "Prestage complete", host=ip)

    except Exception as e:
        await db.update_upgrade_device(dev_id, prestage_status="failed", phase="failed", error_message=str(e))
        await _emit_device_status(campaign_id, dev_id, prestage_status="failed", error_message=str(e))
        await _emit(campaign_id, dev_id, "error", f"Prestage failed: {e}", host=ip)
    finally:
        try:
            await asyncio.to_thread(conn.disconnect)
        except Exception as exc:
            LOGGER.debug("Disconnect failed for %s: %s", ip, exc)


# ── TRANSFER ─────────────────────────────────────────────────────────────────


async def _existing_image_matches(
    conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
) -> bool:
    """Whether the image already on the device can be used as it is."""
    await _emit(campaign_id, dev_id, "info", f"Image {image_name} already on flash", host=ip)
    driver = get_driver(device_type)
    by_size = driver.implements("parse_image_size") or driver.implements("upgrade_file_show_command")
    if not local_md5 and not by_size:
        await _emit(campaign_id, dev_id, "success", "Image already on flash - skipping transfer", host=ip)
        return True
    await _emit(campaign_id, dev_id, "info", "Verifying existing image integrity...", host=ip)
    if await _flash_image_problem(
        conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
    ):
        await _emit(campaign_id, dev_id, "warn", "Existing image does NOT match - will re-transfer", host=ip)
        return False
    await _emit(campaign_id, dev_id, "success", "Existing image matches - no transfer needed", host=ip)
    return True


_IMAGE_VERIFIED = {
    "MD5": "MD5 verified - image integrity confirmed",
    "SHA-512": "SHA-512 verified - image integrity confirmed",
    "Size": "Size matches the server copy (MD5 check skipped)",
}


async def _verify_transferred_image(
    conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
) -> bool:
    """Compare the copy on the device with the server's; a difference, or a
    reply that cannot be read, fails the device and returns False."""
    by_size = get_driver(device_type).implements("upgrade_file_show_command")
    name = _checksum_name(get_driver(device_type))
    check = name if local_md5 else "Size" if by_size else ""  # "" when nothing is said about it
    if check:
        await _emit(campaign_id, dev_id, "info", f"Verifying {check} on switch...", host=ip)
    try:
        problem = await _copied_image_problem(conn, image_name, dest_path, image_path, local_md5, device_type)
    except Exception as exc:
        problem = f"The copied image could not be checked: {exc}"
    if problem:
        await _fail_upgrade_device(campaign_id, dev_id, ip, problem, status_keys=("transfer_status",))
        return False
    if check:
        await _emit(campaign_id, dev_id, "success", _IMAGE_VERIFIED[check], host=ip)
    return True


async def _finish_transfer(
    conn,
    campaign_id,
    dev_id,
    ip,
    image_name,
    dest_path,
    device_type,
    options,
    install_add_timeout,
    *,
    copied: bool,
    running=None,
    model=None,
) -> None:
    """What follows once the image on the device is the right one: save the
    configuration after a copy, the device's own image checks, install add.
    ``running`` and ``model`` are read by the package checks only."""
    if copied:
        try:
            save_err = await _save_running_config(conn, device_type)
        except Exception as exc:
            LOGGER.debug("write memory failed after transfer for %s: %s", ip, exc)
        else:
            if save_err:
                await _emit(campaign_id, dev_id, "warn", save_err, host=ip)
    package = _package_driver(device_type)
    if package:
        target = _image_release(image_name, device_type)
        path = f"{dest_path}{image_name}"
        image_err = await _validate_package(conn, campaign_id, dev_id, ip, package, path, running, target, model)
    else:
        image_err = await _accepted_image_gate(
            conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options
        )
    if image_err:
        await _fail_upgrade_device(campaign_id, dev_id, ip, image_err, status_keys=("transfer_status",))
        return
    prestage_ok, prestage_err = await _run_install_add_prestage(
        conn,
        campaign_id,
        dev_id,
        ip,
        image_name,
        dest_path,
        device_type=device_type,
        install_add_timeout=install_add_timeout,
        boot_mode_checked=True,
    )
    if not prestage_ok:
        await db.update_upgrade_device(dev_id, transfer_status="failed", phase="failed", error_message=prestage_err)
        await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message=prestage_err)
        await _emit(campaign_id, dev_id, "error", f"Pre-stage (install add) failed: {prestage_err}", host=ip)
        return
    await db.update_upgrade_device(dev_id, transfer_status="completed", phase="transfer_done")
    await _emit_device_status(campaign_id, dev_id, transfer_status="completed")
    await _emit(campaign_id, dev_id, "success", "Transfer phase complete", host=ip)


# ── Platforms that take the image into a slot over their own API ────────────

_SKIP_TLS_VERIFY = "skip_tls_verify"  # campaign option: Skip HTTPS certificate check


def _has_slots(driver: Driver) -> bool:
    """Whether the platform boots one of two image slots (AOS-CX)."""
    return driver.implements("upgrade_slot_problem")


def _boots_default_slot(driver: Driver) -> bool:
    """Whether the slot to boot is a setting of its own (AOS-Switch ``Default
    Boot``), changed and read back before the reload is sent."""
    return _has_slots(driver) and driver.implements("upgrade_boot_image_commands")


async def _booted_slot(conn, driver: Driver) -> str:
    """The slot the switch runs from, ``""`` when that is not shown."""
    output = await asyncio.to_thread(conn.send_command, driver.show_version_command(), read_timeout=60) or ""
    return driver.upgrade_booted_slot(output)


async def _slot_stack_problem(conn, driver: Driver, *, before_reload: bool) -> str:
    """``upgrade_stack_problem`` of a platform that has it, else ``""``. No
    campaign option lifts it, nor a read that fails."""
    if not driver.implements("upgrade_stack_problem"):
        return ""
    outputs = {}
    for command in driver.show_commands.state["stack"]:
        try:
            outputs[command] = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
        except Exception as exc:
            return f"The stack members could not be read ({command}: {exc})"
    return driver.upgrade_stack_problem(outputs, before_reload=before_reload)


async def _pick_slot(conn, driver, image_name: str, needed_bytes: int = 0) -> tuple[str, str, str]:
    """``(problem, path, booted slot)``: the slot the image belongs in is the
    one the device is not booted from."""

    async def read(command: str) -> str:
        return await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""

    version_output = await read(driver.show_version_command())
    problem = driver.upgrade_series_problem(image_name, version_output, await read(driver.upgrade_model_show_command()))
    if not problem:
        outputs = {command: await read(command) for command in driver.upgrade_storage_commands()}
        problem = driver.upgrade_storage_problem(outputs, needed_bytes)
    if problem:
        return problem, "", ""
    booted = driver.upgrade_booted_slot(version_output)
    path = f"{driver.upgrade_target_slot(version_output)}:{image_name}"
    if driver.upgrade_overwrite_reads_boot:  # asked before each copy instead
        return "", path, booted
    return driver.upgrade_overwrite_refusal(path, {"booted": booted}), path, booted


async def _copy_refusal(conn, driver, device_type, path: str, booted: str) -> str:
    """Why the slot of ``path`` must not be written now, or ``""``, on a platform
    that reads its boot settings for that. A lost session raises."""
    if not driver.upgrade_overwrite_reads_boot:
        return ""
    state, _note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    await _require_session(conn)
    return driver.upgrade_overwrite_refusal(path, {**(state or {}), "booted": booted})


async def _slot_copy_problem(conn, campaign_id, dev_id, ip, driver, path: str, options) -> str:
    """Why the slot does not hold the server's copy of the image, or ``""``."""
    # The switch checks the image itself, so no hash is compared or skipped.
    switch_checks = driver.implements("upgrade_image_verify_command")
    if options.get("skip_md5") and not switch_checks:
        await _emit(campaign_id, dev_id, "warn", "SHA-256 check skipped by campaign options", host=ip)
        return await _slot_image_problem(conn, driver, path, "", True)
    image_name = path.partition(":")[2]
    try:
        local_image = _local_image_path(image_name)
    except HTTPException:
        local_image = None
    if local_image is None:
        check = "size" if switch_checks else "SHA-256"
        return f"Image {image_name} is not stored on the server, so its {check} cannot be compared"
    if switch_checks:
        answers: dict[str, str] = {}
        problem = await _slot_image_problem(
            conn, driver, path, "", False, image_size=os.path.getsize(local_image), answers=answers
        )
        for warning in driver.parse_upgrade_advisories(answers):
            await _emit(campaign_id, dev_id, "warn", warning, host=ip)
        return problem
    sha256 = await _server_checksum(local_image, "sha256")
    return await _slot_image_problem(conn, driver, path, sha256, False)


class _SlotGate(NamedTuple):
    """What Activate goes by on a platform with two image slots."""

    problem: str
    path: str = ""
    previous: str = ""  # the booted slot and its release: ``primary:10.12.0006``
    members: dict[str, str] = {}  # the VSF members before the reload
    unsafe: bool = False  # parts need ``allow-unsafe-updates``, and the campaign allows it


_ALLOW_UNSAFE_UPDATES = "allow_unsafe_updates"  # campaign option: Allow non-failsafe component updates


async def _slot_gate(conn, campaign_id, dev_id, ip, device_type, image_name, running: str, options) -> _SlotGate:
    """What must hold before the other slot is booted. Changes nothing."""
    driver = get_driver(device_type)
    problem, path, booted = await _pick_slot(conn, driver, image_name)
    if problem:
        return _SlotGate(problem)
    problem = await _slot_copy_problem(conn, campaign_id, dev_id, ip, driver, path, options)
    if problem:
        return _SlotGate(f"{problem}. Run Transfer first")
    if driver.implements("upgrade_stack_problem"):
        problem = await _slot_stack_problem(conn, driver, before_reload=True)
        return _SlotGate(problem) if problem else _SlotGate("", path, f"{booted}:{running}")
    await _emit_upgrade_advisories(conn, campaign_id, dev_id, ip, device_type)

    vsx, members = await _read_vsf_members(conn, device_type)
    problem = driver.upgrade_pair_refusal(vsx)
    if problem:
        return _SlotGate(problem)
    # Whether it is one of a VSX pair is not known then either, so no option
    # lifts a failed read.
    if members is None:
        return _SlotGate("The VSF members or the VSX state could not be read (show vsf, show vsx status)")
    bad = [f"stack member {number} is {state}" for number, state in members.items() if state != "Ready"]
    if bad and not options.get("allow_degraded_chassis"):
        return _SlotGate(
            f"Stack not healthy: {'; '.join(bad)}. Fix it before activating, or turn on 'Allow a degraded chassis' "
            "in the campaign to activate anyway"
        )
    if bad:
        await _emit(
            campaign_id, dev_id, "warn", f"Proceeding despite: {'; '.join(bad)} (allow_degraded_chassis set)", host=ip
        )

    command = driver.upgrade_impact_show_command(path)
    unsafe: list[str] = []
    try:
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=IMAGE_CHECK_READ_TIMEOUT) or ""
    except Exception as exc:
        return _SlotGate(f"{command} failed ({exc})")
    if command_rejected(output):
        # Not on every model. ``boot system`` names such parts too, and is
        # then answered no.
        await _emit(campaign_id, dev_id, "warn", f"The switch does not accept {command}", host=ip)
    else:
        unsafe = driver.upgrade_unsafe_updates(output)
    if unsafe and not options.get(_ALLOW_UNSAFE_UPDATES):
        return _SlotGate(
            f"Parts of the switch need an update they cannot recover from if it is cut off: {'; '.join(unsafe)[:500]}. "
            "Turn on 'Allow non-failsafe component updates' in the campaign when the power is safe"
        )
    return _SlotGate("", path, f"{booted}:{running}", members, bool(unsafe))


async def _permit_unsafe_updates(conn, campaign_id, dev_id, ip, driver) -> str:
    """Let the next reload update the parts that cannot recover from a cut-off
    update. Why the switch did not accept that, or ``""``."""
    command = driver.upgrade_allow_unsafe_command()
    await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
    # The prompt changes in configuration mode, so it is not the one to wait for.
    prompt = {"expect_string": r"#\s*$", "read_timeout": 60}
    await asyncio.to_thread(conn.send_command, "configure terminal", **prompt)
    outcome, output = await _run_prompted_install(
        conn, campaign_id, dev_id, ip, command, driver.upgrade_activate_failure, driver.upgrade_activate_prompt
    )
    if outcome != "prompt":
        return f"{command}: {output.strip()[-300:] or outcome}"
    await asyncio.to_thread(conn.send_command, "end", **prompt)
    return ""


async def _default_slot_note(campaign_id, dev_id, ip, credentials, options, device_type, path: str) -> str:
    """After a ``boot system`` that did not reload: which slot the next
    restart boots. The command sets the default before it asks. Read on a
    session of its own: the old one may stand at a question."""
    slot = path.partition(":")[0]
    conn = None
    try:
        conn = await _connect_device(ip, credentials, options, retries=1, device_type=device_type)
        state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    except Exception as exc:
        state, note = None, str(exc) or type(exc).__name__
    finally:
        await _disconnect_quietly(conn, ip)
    if state is None:
        return (
            f"The default slot could not be read ({note}), so the switch may be reloading or may boot the {slot} slot "
            "at its next restart. Run Verify when it answers"
        )
    if state["entries"][0]["boot"] != slot:
        return "The switch did not reload and its default slot is unchanged"
    return (
        f"The {slot} slot is the default now, so any restart boots the new release. Run Activate again, or set the "
        "default slot back on the switch"
    )


# A slot may still be written when the session that sent the image ends.
SLOT_SETTLE_INTERVAL = 10
SLOT_SETTLE_READS = 30


async def _slot_image_problem(
    conn,
    driver,
    path: str,
    sha256: str,
    skip_checksum: bool,
    *,
    image_size: int = 0,
    settle: bool = False,
    answers: dict[str, str] | None = None,
) -> str:
    """Why the slot of ``path`` does not hold the image, or ``""``.

    Where the switch checks the image itself (``upgrade_image_verify_command``)
    that reply is read too, and kept in ``answers``; ``image_size`` is that of
    the server's file. ``settle``: read until two replies are the same."""

    async def read(command: str) -> str:
        return await asyncio.to_thread(conn.send_command, command, read_timeout=IMAGE_CHECK_READ_TIMEOUT) or ""

    async def listing() -> list[str]:
        return [await read(command) for command in driver.upgrade_slot_show_commands()]

    outputs = await listing()
    if settle and driver.implements("upgrade_image_verify_command"):
        for _ in range(SLOT_SETTLE_READS):
            await asyncio.sleep(SLOT_SETTLE_INTERVAL)
            previous, outputs = outputs, await listing()
            if outputs == previous:
                break
        else:
            return "The image slots were still changing"
    extra: dict[str, int] = {}
    if driver.implements("upgrade_image_verify_command"):
        command = driver.upgrade_image_verify_command(path.partition(":")[0], "")
        outputs.append(await read(command))
        extra["image_size"] = image_size
        if answers is not None:
            answers[command] = outputs[-1]
    return driver.upgrade_slot_problem(path, *outputs, sha256, skip_checksum=skip_checksum, **extra)


async def _upload_image(
    session, driver, campaign_id, dev_id, ip, credentials, options, path: str, file_path: str, attempt: int
) -> None:
    """One upload, with live progress. A cancelled campaign stops it."""
    stop = threading.Event()
    progress = _TransferProgressReporter(asyncio.get_running_loop(), campaign_id, dev_id, attempt)
    try:
        await asyncio.to_thread(
            driver.upgrade_upload_image,
            ip,
            credentials["username"],
            credentials["password"],
            path,
            file_path,
            verify=not options.get(_SKIP_TLS_VERIFY),
            progress=progress,
            stop=stop,
            session=session,
        )
    except asyncio.CancelledError:
        stop.set()  # the thread runs on until the upload sees this
        raise


async def _transfer_to_slot(
    conn,
    campaign_id,
    dev_id,
    ip,
    credentials,
    options,
    device_type,
    image_name,
    file_path,
    model,
    running,
    *,
    status_key: str = "transfer_status",
) -> bool:
    """Transfer where the image goes to the slot the device is not booted from:
    the refusals and storage check, the upload, then the image check on a new
    SSH session. A slot that already holds the image is left as it is.

    ``status_key``: the step that fails with it (``prestage_status`` where
    Prestage copies too). Returns whether the slot holds the image."""
    driver = get_driver(device_type)
    # The switch checks the image itself, so no hash is compared.
    switch_checks = driver.implements("upgrade_image_verify_command")

    async def fail(message: str) -> bool:
        await _fail_upgrade_device(campaign_id, dev_id, ip, message, status_keys=(status_key,))
        return False

    async def finish(session, answers) -> bool:
        await _finish_slot_transfer(session, driver, campaign_id, dev_id, ip, path, answers, status_key)
        return True

    # ISSU refuses only Activate where Prestage copies.
    issu = bool(options.get("issu")) and not driver.upgrade_prestage_copies
    problem = driver.upgrade_image_problem(image_name, model) or driver.upgrade_release_problem(
        running, driver.upgrade_image_version(image_name), issu=issu, model=model
    )
    if not problem and file_path is None:
        problem = f"Image file not found on server: {image_name} (searched: {', '.join(_candidate_image_dirs())})"
    if problem:
        return await fail(problem)

    await _emit(campaign_id, dev_id, "info", "Checking the image slots...", host=ip)
    image_size = os.path.getsize(file_path)
    problem, path, booted = await _pick_slot(conn, driver, image_name, image_size)
    if problem:
        return await fail(problem)
    slot = path.partition(":")[0]
    await _emit(campaign_id, dev_id, "info", f"Booted from {booted}; the image goes to {slot}", host=ip)
    await _emit_upgrade_advisories(conn, campaign_id, dev_id, ip, device_type)

    skip_checksum = bool(options.get("skip_md5")) and not switch_checks
    sha256 = ""
    if skip_checksum:
        await _emit(campaign_id, dev_id, "warn", "SHA-256 check skipped by campaign options", host=ip)
    elif not switch_checks:
        sha256 = await _server_checksum(file_path, "sha256")
        await _emit(campaign_id, dev_id, "info", f"Server SHA-256: {sha256}", host=ip)

    # Without the checksum, a slot that shows the release may hold a copy that
    # was cut off, so the image is sent again.
    answers: dict[str, str] = {}
    if not skip_checksum and not await _slot_image_problem(
        conn, driver, path, sha256, False, image_size=image_size, answers=answers
    ):
        await _emit(campaign_id, dev_id, "success", f"The {slot} slot already holds the image", host=ip)
        return await finish(conn, answers)

    attempts = 1 + options.get("retries", 0)
    check_conn = None
    try:
        for attempt in range(1, attempts + 1):
            refusal = await _copy_refusal(check_conn or conn, driver, device_type, path, booted)
            if refusal:
                return await fail(refusal)
            await _emit(campaign_id, dev_id, "info", f"Uploading {image_name} to the {slot} slot...", host=ip)
            upload_error = None
            try:
                await _upload_image(
                    check_conn or conn, driver, campaign_id, dev_id, ip, credentials, options, path, file_path, attempt
                )
            except ImageUploadError as exc:
                upload_error = exc
                await _emit(campaign_id, dev_id, "warn", str(exc), host=ip)
            # A long upload can outlast the SSH session, so the slot is read on
            # a new one.
            await _disconnect_quietly(check_conn or conn, ip)
            check_conn = None
            try:
                check_conn = await _connect_device(
                    ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
                )
            except Exception as exc:
                return await fail(
                    f"{upload_error or 'The image was sent'}. The {slot} slot could not be checked ({exc}); "
                    f"run {_phase_label(status_key.removesuffix('_status'))} again"
                )
            problem = await _slot_image_problem(
                check_conn, driver, path, sha256, skip_checksum, image_size=image_size, settle=True, answers=answers
            )
            # After an upload that failed, only a matching checksum (or the
            # switch's own check) shows the whole image arrived.
            if not problem and (upload_error is None or not skip_checksum):
                return await finish(check_conn, answers)
            if upload_error is None:
                return await fail(f"{problem}. The image is not staged")
            if not upload_error.retry or attempt == attempts:
                return await fail(f"Upload failed: {upload_error}")
            conn = check_conn
            await asyncio.sleep(min(30 * (2 ** (attempt - 1)), 300))
    finally:
        await _disconnect_quietly(check_conn, ip)
    return False


async def _finish_slot_transfer(
    conn, driver, campaign_id, dev_id, ip, path: str, answers: dict[str, str], status_key: str
) -> None:
    """The image check passed: log what it could not check, and what the switch
    says the update will do."""
    if answers:
        for warning in driver.parse_upgrade_advisories(answers):
            await _emit(campaign_id, dev_id, "warn", warning, host=ip)
    await _emit(campaign_id, dev_id, "success", "Image check passed", host=ip)
    if driver.implements("upgrade_impact_show_command"):
        command = driver.upgrade_impact_show_command(path)
        try:
            output = await asyncio.to_thread(conn.send_command, command, read_timeout=IMAGE_CHECK_READ_TIMEOUT) or ""
        except Exception as exc:
            await _emit(campaign_id, dev_id, "warn", f"{command} failed ({exc})", host=ip)
        else:
            await _emit(campaign_id, dev_id, "info", f"{command}\n{output.strip() or '(no reply)'}", host=ip)
    if status_key != "transfer_status":
        return  # Prestage records its own result
    await db.update_upgrade_device(dev_id, transfer_status="completed", phase="transfer_done")
    await _emit_device_status(campaign_id, dev_id, transfer_status="completed")
    await _emit(campaign_id, dev_id, "success", "Transfer phase complete", host=ip)


async def _prestage_copy(
    conn, campaign_id, dev_id, ip, credentials, options, device_type, target_image, model, running
) -> bool:
    """The image copy of a Prestage (``upgrade_prestage_copies``). False when
    it failed the device."""
    driver = get_driver(device_type)

    async def fail(message: str) -> bool:
        await _fail_upgrade_device(campaign_id, dev_id, ip, message, status_keys=("prestage_status",))
        return False

    if not target_image:
        return await fail(
            f"No target image resolved for model {model}" if model else "Cannot determine target image: no model read"
        )
    image_name = os.path.basename(target_image)
    if _runs_release(running, driver.upgrade_image_version(image_name), device_type):
        # The other slot holds the way back, so nothing is copied over it.
        open_reason = await _uncompared_upgrade(dev_id, running)
        if open_reason:
            await _emit(campaign_id, dev_id, "warn", open_reason, host=ip)
        await _emit(
            campaign_id, dev_id, "success", f"Already running target version {running} - nothing to copy", host=ip
        )
        return True
    try:
        local_image = _local_image_path(image_name)
    except HTTPException:
        return await fail("Invalid image path - possible path traversal")
    return await _transfer_to_slot(
        conn,
        campaign_id,
        dev_id,
        ip,
        credentials,
        options,
        device_type,
        image_name,
        local_image,
        model,
        running,
        status_key="prestage_status",
    )


# ── Platforms with an active and a backup image slot (Netgear ProSAFE) ───────
#
# See docs/superpowers/specs/2026-12-21-upgrade-netgear-prosafe-design.md.
# Only the slot that is neither running nor selected is ever written.

# A switch's prompt, in privileged or configuration mode: "(name) (Config)#".
_SLOT_PROMPT = r"\)\s*#\s*$"
_SLOT_QUESTION = rf"\(y/n\)\s*$|{_SLOT_PROMPT}"
_SCP_PUSH_TIMEOUT = 1800
_PULL_COPY_TIMEOUT = 3600
_BOOTCODE_TIMEOUT = 900  # "about three minutes" in the manual
_IMAGE_SERVER_URL = "image_server_url"  # campaign option: the TFTP server a switch pulls from
# Campaign option: I have checked that sign-in passwords survive this upgrade.
_ACCEPT_PASSWORD_RESET = "accept_password_reset"


def _has_backup_slot(driver: Driver) -> bool:
    return driver.implements("upgrade_backup_slot")


class _BackupSlotGate(NamedTuple):
    problem: str
    slot: str = ""
    held: bool = False  # the slot already shows the target on every unit
    members: int = 1
    selected: bool = False  # Activate: the slot is set to boot next already


async def _slot_show(conn, command: str, read_timeout: int = 60) -> str:
    return await asyncio.to_thread(conn.send_command, command, read_timeout=read_timeout) or ""


def _boot_setting(driver: Driver) -> str:
    """Where a switch that boots a named image shows which one is next."""
    if _has_slots(driver):
        return "Default Boot"
    return driver.upgrade_boot_vars_show_command() if _has_backup_slot(driver) else "boot-config"


def _point_back_commands(driver: Driver, previous: str) -> list[str]:
    """What an operator types to boot ``previous`` again at the next reload."""
    commands = driver.upgrade_restore_boot_commands(previous, router=False, stacked=False)
    return [*commands, driver.upgrade_bootcode_command()] if _has_backup_slot(driver) else commands


def _previous_image_text(driver: Driver, previous: str) -> str:
    """The recorded way back, for a failure message. A two-slot platform
    stores ``slot:release``, which would read like a file path."""
    if not _has_slots(driver):
        return previous
    slot, _, release = previous.partition(":")
    return f"{slot} slot, release {release}" if release else f"{slot} slot"


async def _slot_units_outstanding(conn, device_type, expected_version, members: int) -> list[str]:
    """What is not back on a switch with a backup slot after its reload."""
    driver = get_driver(device_type)
    try:
        outputs = {command: await _slot_show(conn, command) for command in driver.upgrade_members_commands()}
    except Exception as exc:
        return [f"the switch did not answer ({exc})"]
    problem = driver.upgrade_members_problem(outputs, expected_version or "", members=members)
    return [problem] if problem else []


async def _backup_slot_gate(
    conn, driver, image_name: str, image_path: str | None, model, running, *, activating: bool = False
) -> _BackupSlotGate:
    """The refusals and the storage check. Reads only. Without an image (no
    image map match) what depends on one is left out. ``activating``: nothing
    is copied, so there is no storage check, and the slot an earlier Activate
    selected before it was cut off is taken as it is."""
    if not model:
        return _BackupSlotGate("The model could not be read (show version)")
    target = driver.upgrade_image_version(image_name) if image_name else None
    problem = driver.upgrade_image_problem(image_name, model) if image_name else ""
    problem = problem or driver.upgrade_release_problem(running, target or running, model=model)
    if not problem and image_name and image_path is None and not activating:
        problem = f"Image file not found on server: {image_name} (searched: {', '.join(_candidate_image_dirs())})"
    if problem:
        return _BackupSlotGate(problem)

    storage = [] if activating else driver.upgrade_storage_commands()
    commands = dict.fromkeys([*storage, *driver.upgrade_members_commands()])
    outputs = {command: await _slot_show(conn, command) for command in commands}
    state = driver.parse_boot_vars(outputs.get(driver.upgrade_boot_vars_show_command(), ""))
    if not state:
        return _BackupSlotGate("The boot images could not be read (show bootvar)")
    problem = "; ".join(driver.upgrade_reload_blockers(outputs, model=model))
    members = driver.upgrade_member_count(outputs)
    if not problem and len(state["units"]) < members:
        problem = f"show bootvar lists {len(state['units'])} of {members} units"
    slot = driver.upgrade_backup_slot(state)
    selected = bool(
        activating and not slot and target and not driver.upgrade_unit_slot_problem(state, state["next"], target)
    )
    if selected:
        slot = state["next"]
    if not problem and not slot:
        problem = (
            f"show bootvar reports {state['current']} running and {state['next']} selected for the next boot, "
            "so neither slot is free to write"
        )
    held = False
    if not problem and target and image_path:
        held = not driver.upgrade_unit_slot_problem(state, slot, target)
        needed = driver.upgrade_storage_needed(os.path.getsize(image_path), on_device=held)
        problem = driver.upgrade_storage_problem(outputs, needed, members=members)
    return _BackupSlotGate(problem, slot, held, members, selected)


async def _activate_slot_gate(
    conn, campaign_id, dev_id, ip, driver, image_name: str, model, running, options
) -> _BackupSlotGate:
    """The refusals again, right before Activate changes anything, with the
    sign-in check and the image check on every unit."""
    gate = await _backup_slot_gate(conn, driver, image_name, None, model, running, activating=True)
    target = driver.upgrade_image_version(image_name) or ""
    problem = gate.problem
    if not problem and not options.get(_ACCEPT_PASSWORD_RESET):
        problem = driver.upgrade_sign_in_problem(running, target, model)
        problem = problem and f"{problem} ({_ACCEPT_PASSWORD_RESET})"
    if not problem:
        for warning in driver.upgrade_release_warnings(running, target, image_name, model):
            await _emit(campaign_id, dev_id, "warn", warning, host=ip)
        problem = await _backup_slot_problem(
            conn, campaign_id, dev_id, ip, driver, gate.slot, image_name, model, gate.members
        )
    if gate.selected:
        left = f"{gate.slot} is set to boot next already, so any restart boots the new release"
        if problem:
            problem = f"{problem}. {left}"
        else:
            await _emit(campaign_id, dev_id, "warn", f"An earlier Activate stopped before the reload: {left}", host=ip)
    return gate._replace(problem=problem)


async def _backup_slot_prestage(
    conn, campaign_id, dev, device_type, target_image, model, running, failed_reason
) -> bool:
    """What Prestage checks on a switch with a backup slot, ahead of the steps
    every platform shares. Returns True when Prestage is over: it failed, or
    the switch runs the target already."""
    ip, dev_id = dev["ip_address"], dev["id"]
    driver = get_driver(device_type)
    if await _scp_server_left_on(dev_id):
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            "An earlier run left the SCP server on; Transfer turns it off. Prestage changes nothing",
            host=ip,
        )
    image_name = os.path.basename(target_image or "")
    if image_name and _runs_release(running, driver.upgrade_image_version(image_name), device_type):
        # Running the target says nothing about the comparison after Activate.
        open_reason = await _uncompared_upgrade(dev_id, running or "")
        if open_reason:
            await _emit(campaign_id, dev_id, "warn", open_reason, host=ip)
        await db.update_upgrade_device(
            dev_id, prestage_status="completed", phase="prestage_done" if failed_reason is None else "failed"
        )
        await _emit_device_status(campaign_id, dev_id, prestage_status="completed")
        await _emit(campaign_id, dev_id, "success", f"Already running target version {running}", host=ip)
        return True
    try:
        image_path = _local_image_path(image_name) if image_name else None
    except HTTPException:
        image_path = None
    gate = await _backup_slot_gate(conn, driver, image_name, image_path, model, running)
    if gate.problem:
        await _fail_upgrade_device(campaign_id, dev_id, ip, gate.problem, status_keys=("prestage_status",))
        return True
    # What the Activate dialog says will reload.
    await db.update_upgrade_device(dev_id, stack_members=gate.members)
    target = driver.upgrade_image_version(image_name) if image_name else None
    for warning in driver.upgrade_release_warnings(running, target, image_name, model):
        await _emit(campaign_id, dev_id, "warn", warning, host=ip)
    await _emit(campaign_id, dev_id, "success", f"Storage check passed: an image goes to {gate.slot}", host=ip)
    return False


async def _check_backup_slot_status(
    conn, campaign_id, dev, device_type, image_name: str, model, running, options, finish
) -> None:
    """Check status of a switch with a backup slot. Sends only reads.

    On the target it is marked done only when no Activate run here is still to
    be compared (Activate and Verify do that) and every unit runs the release
    and is set to boot it. Otherwise: what the slot to be booted next holds."""
    ip, dev_id = dev["ip_address"], dev["id"]
    driver = get_driver(device_type)
    if await _scp_server_left_on(dev_id):
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            "An earlier run left the SCP server on; Transfer turns it off. Check status changes nothing",
            host=ip,
        )
    target = driver.upgrade_image_version(image_name) or ""
    if target and _runs_release(running, target, device_type):
        open_reason = await _uncompared_upgrade(dev_id, running or "")
        if open_reason:
            await _emit(campaign_id, dev_id, "warn", open_reason, host=ip)
            detail = f"Already running target version {running} - nothing to copy"
            await finish("completed", "success", detail, detail, _result_kept(dev)[1])
            return
        outputs = {command: await _slot_show(conn, command) for command in driver.upgrade_members_commands()}
        # As many units as an earlier step counted: a missing one is not a pass.
        members = max(driver.upgrade_member_count(outputs), dev.get("stack_members") or 0)
        problem = driver.upgrade_members_problem(outputs, target, members=members)
        if problem:
            message = f"Running target {running}, but not on the whole device: {problem}"
            await finish("failed", "error", message, "Not every member is on the target", message)
            return
        await db.update_upgrade_device(dev_id, stack_members=members)
        await _mark_device_on_target_version(campaign_id, dev_id, running)
        await _emit(campaign_id, dev_id, "success", f"Already running target version {running} - upgrade done", host=ip)
        return

    # ``activating``: nothing is copied, and a slot selected already is taken as it is.
    gate = await _backup_slot_gate(conn, driver, image_name, None, model, running, activating=True)
    if gate.problem:
        await finish("failed", "error", gate.problem, "Upgrade refused", gate.problem)
        return
    await db.update_upgrade_device(dev_id, stack_members=gate.members)
    state = driver.parse_boot_vars(await _slot_show(conn, driver.upgrade_boot_vars_show_command()))
    if state and driver.upgrade_unit_slot_problem(state, gate.slot, target):
        detail = f"The {gate.slot} slot does not hold {target}"
        await finish("pending", "warn", f"{detail} - run Transfer", detail)
        return
    problem = await _backup_slot_problem(
        conn, campaign_id, dev_id, ip, driver, gate.slot, image_name, model, gate.members
    )
    if problem:
        await finish("failed", "error", f"{problem}. Run Transfer", "Image check failed", problem)
        return
    if gate.selected:
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"{gate.slot} is set to boot next already, so any restart boots the new release",
            host=ip,
        )
    detail = f"The {gate.slot} slot holds {target}"
    await finish("completed", "success", f"{detail} - ready to activate", detail)


async def _stored_image_problem(image_name: str, image_path: str, options) -> str:
    """Why the server's own copy is not the one that was uploaded, or ``""``."""
    if options.get("skip_md5"):
        return ""
    image = await db.get_upgrade_image_by_filename(image_name)
    recorded = str((image or {}).get("md5_hash") or "").lower()
    if recorded and await asyncio.to_thread(_compute_md5, image_path) != recorded:
        return f"The stored {image_name} does not match its recorded MD5; upload it again"
    return ""


async def _backup_slot_problem(
    conn, campaign_id, dev_id, ip, driver, slot: str, image_name: str, model: str, members: int
) -> str:
    """Why ``slot`` does not hold the image on every unit, or ``""``: by the
    release it shows and, where the switch can, by ``image verify``. A lost
    session raises."""
    state = driver.parse_boot_vars(await _slot_show(conn, driver.upgrade_boot_vars_show_command()))
    if not state:
        return "The boot images could not be read (show bootvar)"
    if len(state["units"]) < members:
        return f"show bootvar lists {len(state['units'])} of {members} units"
    if problem := driver.upgrade_unit_slot_problem(state, slot, driver.upgrade_image_version(image_name)):
        return problem
    if driver.upgrade_transfer_method(model) == "tftp":
        await _emit(campaign_id, dev_id, "warn", "The image on the switch is checked by version only", host=ip)
        return ""
    command = driver.upgrade_image_verify_command(slot, model)
    await _emit(campaign_id, dev_id, "info", f"Checking the image on the switch: {command}", host=ip)
    output = await asyncio.to_thread(
        conn.send_command, command, expect_string=_SLOT_PROMPT, read_timeout=IMAGE_CHECK_READ_TIMEOUT
    )
    problem = driver.parse_image_verify_problem(output or "")
    return f"{slot}: {problem}" if problem else ""


async def _scp_server_left_on(dev_id: int) -> bool:
    return bool((await db.get_upgrade_device(dev_id) or {}).get("scp_server_enabled"))


async def _set_scp_server(conn, driver, *, enable: bool) -> str:
    """Turn the SCP server on or off and read it back. Why it did not change, or ``""``."""
    lines = driver.upgrade_scp_server_commands(enable=enable)
    for number, line in enumerate(lines):
        output = await asyncio.to_thread(conn.send_command, line, expect_string=_SLOT_PROMPT, read_timeout=60)
        if command_rejected(output or ""):
            # Past the first line the session is in configuration mode: leave it.
            if 0 < number < len(lines) - 1:
                await asyncio.to_thread(conn.send_command, lines[-1], expect_string=_SLOT_PROMPT, read_timeout=60)
            return f"The switch did not accept '{line}'"
    config = await _slot_show(conn, driver.upgrade_transfer_show_command(), 120)
    if not config.strip() or command_rejected(config):
        return driver.parse_transfer_problem(config)
    if (not driver.parse_transfer_problem(config)) != enable:
        return f"The SCP server is still {'off' if enable else 'on'}"
    return ""


async def _turn_scp_server_off(conn, campaign_id, dev_id, ip, credentials, options, device_type) -> None:
    """Undo the ``ip scp server enable`` Plexus sent, on ``conn`` or else on a
    new session. Never raises: the record stays until the server is off."""
    driver = get_driver(device_type)
    reason = "no session to the switch"
    for session in (conn, None):
        own = None
        try:
            if session is None:
                own = session = await _connect_device(
                    ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
                )
            reason = await _set_scp_server(session, driver, enable=False)
            if not reason:
                await db.update_upgrade_device(dev_id, scp_server_enabled=0)
                await _emit(campaign_id, dev_id, "info", "SCP server turned off again", host=ip)
                return
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
        finally:
            await _disconnect_quietly(own, ip)
    await _emit(
        campaign_id,
        dev_id,
        "warn",
        f"The SCP server Plexus turned on could not be turned off ({reason}). Run Transfer again, or "
        "'no ip scp server enable' on the switch",
        host=ip,
    )


async def _push_once(conn, campaign_id, dev_id, credentials, file_path: str, attempt: int) -> None:
    """One SCP push to the backup slot, with live progress. A cancelled
    campaign stops it and waits for that, so the switch takes commands again."""
    stop = threading.Event()
    report = _TransferProgressReporter(asyncio.get_running_loop(), campaign_id, dev_id, attempt)

    def progress(*args) -> None:
        if stop.is_set():
            raise ConnectionAbortedError("The transfer was cancelled")
        report(*args)

    push = asyncio.ensure_future(asyncio.to_thread(scp_put, conn, file_path, "backup", progress, _SCP_PUSH_TIMEOUT))
    try:
        await asyncio.shield(push)
    except asyncio.CancelledError:
        stop.set()
        with contextlib.suppress(Exception):
            await push
        raise


async def _pull_copy(conn, campaign_id, dev_id, ip, driver, command: str) -> str:
    """Have the switch fetch the image. Why that did not report success, or ``""``."""
    await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
    output = await asyncio.to_thread(
        conn.send_command, command, expect_string=_SLOT_QUESTION, read_timeout=_PULL_COPY_TIMEOUT
    )
    asked = driver.upgrade_pull_copy_prompt(output or "")
    if asked:
        if not asked.answer:
            return asked.reason
        output = await asyncio.to_thread(
            conn.send_command, asked.answer, expect_string=_SLOT_PROMPT, read_timeout=_PULL_COPY_TIMEOUT
        )
    return driver.parse_pull_copy_problem(output or "")


async def _transfer_to_backup_slot(
    conn, campaign_id, dev_id, ip, credentials, options, device_type, image_name, file_path, model, running
) -> None:
    """Transfer into the backup slot: the refusals and storage check, the copy
    (SCP push or the switch's own TFTP pull), then the image check on a new
    session. A slot that already shows the target is checked, not written."""
    driver = get_driver(device_type)

    async def fail(message: str) -> None:
        await _fail_upgrade_device(campaign_id, dev_id, ip, message, status_keys=("transfer_status",))

    async def done() -> None:
        await db.update_upgrade_device(dev_id, transfer_status="completed", phase="transfer_done")
        await _emit_device_status(campaign_id, dev_id, transfer_status="completed")
        await _emit(campaign_id, dev_id, "success", "Transfer phase complete", host=ip)

    if not model:
        model, running = await _detect_release(conn, ip, device_type)
    await _emit(campaign_id, dev_id, "info", "Checking the image slots and flash space...", host=ip)
    gate = await _backup_slot_gate(conn, driver, image_name, file_path, model, running)
    problem = gate.problem or await _stored_image_problem(image_name, file_path, options)
    if problem:
        await fail(problem)
        return
    slot, members = gate.slot, gate.members
    await db.update_upgrade_device(dev_id, stack_members=members)
    await _emit_upgrade_advisories(conn, campaign_id, dev_id, ip, device_type)

    async def check(session) -> str:
        return await _backup_slot_problem(session, campaign_id, dev_id, ip, driver, slot, image_name, model, members)

    if gate.held:
        await _emit(campaign_id, dev_id, "info", f"The {slot} slot already shows the target release", host=ip)
        if problem := await check(conn):
            await fail(problem)
            return
        await done()
        return

    method = driver.upgrade_transfer_method(model)
    command = ""
    if method == "tftp":
        url = str(options.get(_IMAGE_SERVER_URL) or "").strip()
        if not url:
            await fail(
                f"This model copies the image itself: set the campaign's image server ({_IMAGE_SERVER_URL}) "
                f"or copy {image_name} to {slot} by hand"
            )
            return
        try:
            command = driver.upgrade_pull_copy_command(url, image_name, slot)
        except DriverInputError as exc:
            await fail(str(exc))
            return
    state = driver.parse_boot_vars(await _slot_show(conn, driver.upgrade_boot_vars_show_command()))
    if problem := driver.upgrade_overwrite_refusal(slot, state):
        await fail(problem)
        return

    check_conn = None

    async def reconnect():
        return await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )

    copy_error = ""
    start = time.time()
    try:
        if method == "tftp":
            try:
                copy_error = await _pull_copy(conn, campaign_id, dev_id, ip, driver, command)
            except Exception as exc:
                copy_error = str(exc) or type(exc).__name__
            if copy_error:
                # Without ``image verify`` a release shown is no proof of a whole copy.
                await fail(f"TFTP copy to {slot} failed: {copy_error}. Run Transfer again")
                return
            await _disconnect_quietly(conn, ip)
        else:
            config = await _slot_show(conn, driver.upgrade_transfer_show_command(), 120)
            if not config.strip() or command_rejected(config):
                await fail(driver.parse_transfer_problem(config))
                return
            turn_on = bool(driver.parse_transfer_problem(config))
            try:
                if turn_on:
                    # Recorded first: a restart from here on must still turn it off.
                    await db.update_upgrade_device(dev_id, scp_server_enabled=1)
                    await _emit(campaign_id, dev_id, "info", "Turning the SCP server on for the transfer", host=ip)
                    if problem := await _set_scp_server(conn, driver, enable=True):
                        await fail(problem)
                        return
                attempts = 1 + options.get("retries", 0)
                for attempt in range(1, attempts + 1):
                    await _emit(campaign_id, dev_id, "info", f"Sending {image_name} to {slot} by SCP...", host=ip)
                    copy_error = ""
                    try:
                        await _push_once(check_conn or conn, campaign_id, dev_id, credentials, file_path, attempt)
                    except Exception as exc:
                        copy_error = str(exc) or type(exc).__name__
                        await _emit(campaign_id, dev_id, "warn", f"SCP reported an error: {copy_error}", host=ip)
                    # A long push can outlast the session.
                    await _disconnect_quietly(check_conn or conn, ip)
                    check_conn = None
                    try:
                        check_conn = await reconnect()
                        state = driver.parse_boot_vars(
                            await _slot_show(check_conn, driver.upgrade_boot_vars_show_command())
                        )
                    except Exception as exc:
                        await fail(
                            f"{copy_error or 'The image was sent'}. The {slot} slot could not be checked ({exc}); "
                            "run Transfer again"
                        )
                        return
                    target = driver.upgrade_image_version(image_name) or ""
                    arrived = state and not driver.upgrade_unit_slot_problem(state, slot, target)
                    if not copy_error or arrived or attempt == attempts:
                        break
                    await asyncio.sleep(min(30 * (2 ** (attempt - 1)), 300))
            finally:
                if await _scp_server_left_on(dev_id):
                    await _turn_scp_server_off(
                        check_conn or conn, campaign_id, dev_id, ip, credentials, options, device_type
                    )
        check_conn = check_conn or await reconnect()
        problem = await check(check_conn)
        if problem:
            await fail(f"SCP transfer failed: {copy_error}. {problem}" if copy_error else problem)
            return
        await _emit(
            campaign_id,
            dev_id,
            "success",
            f"Image check passed after {(time.time() - start) / 60:.1f} minutes",
            host=ip,
        )
        await done()
    finally:
        await _disconnect_quietly(check_conn, ip)


async def _device_transfer(campaign_id, dev, credentials, image_map, options):
    """Transfer: check space, SCP image, verify MD5, install add, and verify unpackaging.
    A platform that installs from the file has the switch check the image
    instead of the last two (``_accepted_image_gate``)."""
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)
    # Widened once we learn the box has a standby sup (see
    # ``_install_add_timeout``); resolved after connect.
    install_add_timeout = _install_add_timeout(options, redundant=False)
    earlier = await _earlier_activate(_package_driver(device_type), dev, options)

    await _start_device_phase(
        campaign_id,
        dev_id,
        "transfer_status",
        phase="transfer",
        started_at=earlier.started_at or datetime.now(UTC).isoformat(),
    )
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip}...", host=ip)

    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await db.update_upgrade_device(
            dev_id, transfer_status="failed", phase="failed", error_message=f"Connection failed: {e}"
        )
        await _emit_device_status(
            campaign_id, dev_id, transfer_status="failed", error_message=f"Connection failed: {e}"
        )
        await _emit(campaign_id, dev_id, "error", f"Connection failed: {e}", host=ip)
        return

    try:
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)
        driver = get_driver(device_type)
        package = _package_driver(device_type)
        dest_path = _image_filesystem(options, device_type)
        if _has_backup_slot(driver) and await _scp_server_left_on(dev_id):
            # A run that was cut off left it on.
            await _turn_scp_server_off(conn, campaign_id, dev_id, ip, credentials, options, device_type)
        state = await _read_image_file_state(conn, device_type)
        if state is not None:
            await _record_detected(dev_id, state.model, state.release, state)
        # Only a platform whose install add unpacks the image needs room
        # for the packages as well.
        unpacks = driver.upgrade_has_discrete_prestage()
        red = await _probe_redundancy(conn, device_type)
        chassis_redundant = bool(red and red.get("redundant"))
        install_add_timeout = _install_add_timeout(options, redundant=chassis_redundant)
        if chassis_redundant:
            await _emit(
                campaign_id,
                dev_id,
                "info",
                f"Redundant chassis detected (peer {red.get('peer_state') or 'unknown'})"
                + (f" - install add budget {install_add_timeout // 60} min" if unpacks else ""),
                host=ip,
            )

        # Resolve target image
        target_image = dev.get("target_image", "")
        if not target_image:
            model, _ = await _detect_release(conn, ip, device_type)
            if model:
                target_image = _resolve_image(model, image_map)
                if target_image:
                    await db.update_upgrade_device(dev_id, model=model, target_image=target_image)
            if not target_image:
                await db.update_upgrade_device(
                    dev_id, transfer_status="failed", phase="failed", error_message="No target image resolved"
                )
                await _emit_device_status(
                    campaign_id, dev_id, transfer_status="failed", error_message="No target image resolved"
                )
                await _emit(campaign_id, dev_id, "error", "Cannot determine target image", host=ip)
                return

        image_name = os.path.basename(target_image)

        # Check if device is already running the target version - skip transfer
        if state is not None:
            if driver.upgrade_on_target(image_name, state):
                open_reason = await _uncompared_upgrade(dev_id, state.release)
                if open_reason:
                    await _fail_upgrade_device(campaign_id, dev_id, ip, open_reason, status_keys=("transfer_status",))
                    return
                await _emit(
                    campaign_id,
                    dev_id,
                    "success",
                    f"Already running target version {state.release} - skipping transfer",
                    host=ip,
                )
                await _mark_device_on_target_version(campaign_id, dev_id, state.release)
                return
            # What Activate would refuse anyway, before the long copy.
            refusals = [driver.upgrade_file_type_refusal(image_name, state)]
            if state.stack_size > 1:
                refusals.append(state.stack_problem)
            refusal = "; ".join(filter(None, refusals))
            if refusal:
                await _fail_upgrade_device(campaign_id, dev_id, ip, refusal, status_keys=("transfer_status",))
                return
        expected_version = _image_release(image_name, device_type) if state is None else None
        det_model = running_version = None
        if expected_version or package:
            det_model, running_version = await _detect_release(conn, ip, device_type)
            if det_model:
                await db.update_upgrade_device(dev_id, model=det_model, current_version=running_version or "")
            on_target, _ = await _runs_image(conn, image_name, running_version, expected_version, device_type)
            if earlier.install_until and not on_target:
                await _fail_upgrade_device(
                    campaign_id,
                    dev_id,
                    ip,
                    f"{_MAY_STILL_INSTALL}. Nothing was copied; run Activate again, which waits for it",
                    status_keys=("transfer_status",),
                )
                return
            if on_target and package and _package_unverified(earlier.stored, earlier.before):
                # An Activate run here put it on the target, and its state
                # was never found good: there is nothing left to copy, but
                # that does not verify it.
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    f"Already running target version {running_version} - nothing to transfer. "
                    "Its state after the activate was not verified",
                    host=ip,
                )
                await db.update_upgrade_device(dev_id, transfer_status="completed", phase="transfer_done")
                await _emit_device_status(campaign_id, dev_id, transfer_status="completed")
                return
            if on_target:
                await _emit(
                    campaign_id,
                    dev_id,
                    "success",
                    f"Already running target version {running_version} - skipping transfer",
                    host=ip,
                )
                if not package and driver.implements("upgrade_running_version"):
                    # The switch commits while it activates, so running the
                    # target does not say that the upgrade passed its checks:
                    # Activate and Verify keep their own results.
                    phase, error = _result_kept(dev)
                    compared = _has_slots(driver) or _has_backup_slot(driver)
                    open_reason = await _uncompared_upgrade(dev_id, running_version or "") if compared else ""
                    if open_reason:
                        await _emit(campaign_id, dev_id, "warn", open_reason, host=ip)
                    await db.update_upgrade_device(
                        dev_id, transfer_status="completed", phase=phase or "transfer_done", error_message=error
                    )
                    await _emit_device_status(campaign_id, dev_id, transfer_status="completed", error_message=error)
                    return
                await _mark_device_on_target_version(campaign_id, dev_id, running_version)
                return

        # Boot mode before the copy: a BUNDLE-mode switch cannot run install
        # add, so refuse now instead of after a 30-60 minute SCP.
        boot_err = await _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type)
        if boot_err:
            await db.update_upgrade_device(dev_id, transfer_status="failed", phase="failed", error_message=boot_err)
            await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message=boot_err)
            await _emit(campaign_id, dev_id, "error", boot_err, host=ip)
            return

        # Standby must be HOT before install add on a dual-sup chassis -
        # otherwise the package sync to the peer silently doesn't happen.
        standby_err = await _transfer_standby_gate(campaign_id, dev_id, ip, device_type, red, options)
        if standby_err:
            await db.update_upgrade_device(dev_id, transfer_status="failed", phase="failed", error_message=standby_err)
            await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message=standby_err)
            await _emit(campaign_id, dev_id, "error", standby_err, host=ip)
            return

        # What the platform refuses whatever the campaign's options.
        members = 1
        if package:
            gate = await _package_gate(
                conn, package, device_type, image_name, dest_path, det_model, running_version, options
            )
            if gate.problem:
                await _fail_upgrade_device(campaign_id, dev_id, ip, gate.problem, status_keys=("transfer_status",))
                return
            members = gate.members

        try:
            local_image = _local_image_path(image_name)
        except HTTPException:
            await db.update_upgrade_device(
                dev_id, transfer_status="failed", phase="failed", error_message="Invalid image path"
            )
            await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message="Invalid image path")
            await _emit(campaign_id, dev_id, "error", "Invalid image path - possible path traversal", host=ip)
            return

        # A platform that keeps a backup image slot, filled by SCP or TFTP.
        if _has_backup_slot(driver):
            await _transfer_to_backup_slot(
                conn,
                campaign_id,
                dev_id,
                ip,
                credentials,
                options,
                device_type,
                image_name,
                local_image,
                det_model,
                running_version,
            )
            return

        # A platform that takes the image over its own API into a slot.
        if driver.implements("upgrade_upload_image"):
            await _transfer_to_slot(
                conn,
                campaign_id,
                dev_id,
                ip,
                credentials,
                options,
                device_type,
                image_name,
                local_image,
                det_model,
                running_version,
            )
            return

        # Validate image_name and dest_path before using in device CLI commands
        # (the gate above checked a package's)
        cli_err = None if package else _validate_cli_inputs(image_name, dest_path)
        if cli_err:
            await db.update_upgrade_device(dev_id, transfer_status="failed", phase="failed", error_message=cli_err)
            await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message=cli_err)
            await _emit(campaign_id, dev_id, "error", cli_err, host=ip)
            return

        refusal = _image_refusal(image_name, dest_path, det_model or dev.get("model"), running_version, device_type)
        if refusal:
            await _fail_upgrade_device(campaign_id, dev_id, ip, refusal, status_keys=("transfer_status",))
            return

        if local_image is None:
            searched = ", ".join(_candidate_image_dirs())
            await db.update_upgrade_device(
                dev_id,
                transfer_status="failed",
                phase="failed",
                error_message=f"Image file not found in: {searched}",
            )
            await _emit_device_status(
                campaign_id, dev_id, transfer_status="failed", error_message=f"Image file not found in: {searched}"
            )
            await _emit(
                campaign_id,
                dev_id,
                "error",
                f"Image file not found on server: {target_image} (searched: {searched})",
                host=ip,
            )
            return
        image_path = local_image

        await _emit_upgrade_advisories(conn, campaign_id, dev_id, ip, device_type)

        # Compute local MD5 (or the hash this platform compares instead)
        local_md5 = None
        if not options.get("skip_md5") and driver.image_checksum != "md5":
            name = _checksum_name(driver)
            local_md5 = await _server_checksum(image_path, driver.image_checksum)
            await _emit(campaign_id, dev_id, "info", f"Server {name}: {local_md5}", host=ip)
        elif not options.get("skip_md5"):
            await _emit(campaign_id, dev_id, "info", "Computing local MD5 hash...", host=ip)
            local_md5 = await asyncio.to_thread(_compute_md5, image_path)
            await _emit(campaign_id, dev_id, "info", f"Local MD5: {local_md5}", host=ip)
        elif state is not None or driver.image_checksum != "md5":
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"{_checksum_name(driver)} check skipped by campaign options - comparing only the file size with the server copy",
                host=ip,
            )

        # Check if image already exists: it decides how much room the
        # flash needs (the unpacked packages only, or the copy as well).
        # A package counts only when its MD5 matches, also with skip_md5: a copy
        # cut off earlier is copied again and needs the room of a whole one.
        if package:
            device_md5 = await _package_md5(conn, package, f"{dest_path}{image_name}")
            exists = False
            if device_md5:
                exists = device_md5 == (local_md5 or await asyncio.to_thread(_compute_md5, image_path))
                if not exists:
                    await _emit(
                        campaign_id, dev_id, "warn", "Existing image does NOT match - will re-transfer", host=ip
                    )
        else:
            exists = await asyncio.to_thread(_image_on_flash, conn, driver, image_name, dest_path)

        # Check flash space
        if package:
            await _emit(campaign_id, dev_id, "info", f"Checking free space for {dest_path}...", host=ip)
            needed = package.upgrade_storage_needed(os.path.getsize(image_path), on_device=exists)
            space_err = await _package_storage_problem(conn, package, needed, members)
            if space_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, space_err, status_keys=("transfer_status",))
                return
            await _emit(campaign_id, dev_id, "info", f"Free space OK ({needed / 1024 / 1024:.0f} MB needed)", host=ip)
            image_ready = exists
            if exists:
                await _emit(
                    campaign_id,
                    dev_id,
                    "success",
                    f"Image {image_name} already on flash"
                    + (" and matches - no transfer needed" if local_md5 else " - skipping transfer"),
                    host=ip,
                )
        elif state is not None:
            # A damaged copy saves no room, so it is compared first.
            image_ready = exists and await _existing_image_matches(
                conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
            )
            refusal = "" if image_ready else driver.upgrade_overwrite_refusal(f"{dest_path}{image_name}", state)
            await _emit(campaign_id, dev_id, "info", "Checking flash space...", host=ip)
            refusal = refusal or await _image_file_storage_gate(
                conn, campaign_id, dev_id, ip, driver, state, image_path, image_name, dest_path, image_ready
            )
            if refusal and exists and not image_ready:
                refusal += f". The {image_name} on flash is not the server's copy"
            if refusal:
                await _fail_upgrade_device(campaign_id, dev_id, ip, refusal, status_keys=("transfer_status",))
                return
        elif driver.implements("upgrade_storage_commands"):
            await _emit(campaign_id, dev_id, "info", "Checking flash space...", host=ip)
            # How much room is needed, and whether the switch has to accept a
            # copy at all, depends on whether the image there is good.
            image_ready = exists and await _existing_image_matches(
                conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
            )
            unread: list[str] = []
            copy_err = await _storage_gate(
                conn,
                device_type,
                red,
                image_name,
                os.path.getsize(image_path),
                image_ready=image_ready,
                warnings=unread,
            )
            for warning in unread:
                await _emit(campaign_id, dev_id, "warn", f"{warning} - continuing", host=ip)
            if not copy_err and exists and not image_ready:
                copy_err = await _boot_overwrite_refusal(conn, device_type, f"{dest_path}{image_name}")
            if not copy_err and not image_ready and driver.implements("upgrade_transfer_show_command"):
                copy_err = await _read_problem(
                    conn, driver.upgrade_transfer_show_command(), driver.parse_transfer_problem
                )
            if copy_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, copy_err, status_keys=("transfer_status",))
                return
            if not unread:
                await _emit(campaign_id, dev_id, "info", "Flash space OK", host=ip)
        else:
            await _emit(campaign_id, dev_id, "info", "Checking flash space...", host=ip)
            has_space, free_bytes = await _check_flash_space(
                conn, image_path, dest_path, image_on_flash=exists, unpacks=unpacks
            )
            if not has_space:
                needed = _flash_space_needed(os.path.getsize(image_path), exists, unpacks)
                space_err = (
                    f"Insufficient flash space on {dest_path}: {(free_bytes or 0) / 1024 / 1024:.0f} MB free, "
                    f"{needed / 1024 / 1024:.0f} MB needed for the image"
                    + (" and its unpacked packages" if unpacks else "")
                )
                await _fail_upgrade_device(campaign_id, dev_id, ip, space_err, status_keys=("transfer_status",))
                return
            await _emit(
                campaign_id, dev_id, "info", f"Flash space OK ({(free_bytes or 0) / 1024 / 1024:.0f} MB free)", host=ip
            )
            if chassis_redundant and unpacks:
                standby_space_err = await _standby_flash_gate(
                    conn, campaign_id, dev_id, ip, device_type, image_path, image_name
                )
                if standby_space_err:
                    await _fail_upgrade_device(
                        campaign_id, dev_id, ip, standby_space_err, status_keys=("transfer_status",)
                    )
                    return
            image_ready = exists and await _existing_image_matches(
                conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
            )

        if image_ready:
            await _finish_transfer(
                conn,
                campaign_id,
                dev_id,
                ip,
                image_name,
                dest_path,
                device_type,
                options,
                install_add_timeout,
                copied=False,
                running=running_version,
                model=det_model,
            )
            return

        # Transfer via SCP
        await _transfer_window_check(conn, campaign_id, dev_id, ip, device_type)
        await _emit(campaign_id, dev_id, "info", f"Starting SCP transfer of {image_name}...", host=ip)
        await _emit(campaign_id, dev_id, "info", "This may take 10-30 minutes for large images", host=ip)

        start_time = time.time()
        transfer_ok, transfer_err = await _transfer_image(
            conn,
            image_path,
            image_name,
            dest_path,
            options,
            campaign_id=campaign_id,
            dev_id=dev_id,
            find_on_device=package is None and not driver.transfer_filesystem,
            driver=driver,
        )
        elapsed = time.time() - start_time

        if transfer_ok:
            await _emit(campaign_id, dev_id, "success", f"Transfer completed in {elapsed / 60:.1f} minutes", host=ip)
            # A copy that broke off can still leave a file: name the SCP error,
            # and leave the verdict to the check below.
            if transfer_err:
                await _emit(campaign_id, dev_id, "warn", f"SCP reported an error: {transfer_err}", host=ip)

            if await _verify_transferred_image(
                conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
            ):
                await _finish_transfer(
                    conn,
                    campaign_id,
                    dev_id,
                    ip,
                    image_name,
                    dest_path,
                    device_type,
                    options,
                    install_add_timeout,
                    copied=True,
                    running=running_version,
                    model=det_model,
                )
        else:
            # SCP reported failure, but file may have transferred before connection dropped.
            # Reconnect and check flash before marking as failed.
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"SCP error after {elapsed / 60:.1f} minutes: {transfer_err or 'unknown'} - verifying flash...",
                host=ip,
            )
            verify_conn = None
            try:
                verify_conn = await _connect_device(ip, credentials, options, retries=1, device_type=device_type)
                if package:
                    # A copy that was cut off leaves part of the file, so
                    # only a matching MD5 counts, also with skip_md5.
                    whole = local_md5 or await asyncio.to_thread(_compute_md5, image_path)
                    exists = await _package_md5(verify_conn, package, f"{dest_path}{image_name}") == whole
                else:
                    exists = await asyncio.to_thread(_image_on_flash, verify_conn, driver, image_name, dest_path)
                if exists:
                    await _emit(
                        campaign_id,
                        dev_id,
                        "success",
                        "Image found on flash despite SCP error - checking it",
                        host=ip,
                    )
                    if package or await _verify_transferred_image(
                        verify_conn, campaign_id, dev_id, ip, image_name, dest_path, image_path, local_md5, device_type
                    ):
                        await _finish_transfer(
                            verify_conn,
                            campaign_id,
                            dev_id,
                            ip,
                            image_name,
                            dest_path,
                            device_type,
                            options,
                            install_add_timeout,
                            copied=True,
                            running=running_version,
                            model=det_model,
                        )
                    return
            except Exception:
                await _emit(campaign_id, dev_id, "warn", "Could not reconnect to verify flash", host=ip)
            finally:
                # The verification session is closed on every path, also
                # when a step above raised.
                await _disconnect_quietly(verify_conn, ip)

            err_detail = f"SCP transfer failed: {transfer_err}" if transfer_err else "SCP transfer failed"
            if package and "pattern not detected" in str(transfer_err).lower():
                err_detail += ". The copy opens a shell on the device: check that this account may use it"
            elif driver.transfer_filesystem:
                err_detail += ". Check that the switch allows SCP and that this account may enter its shell (bash)"
            await db.update_upgrade_device(dev_id, transfer_status="failed", phase="failed", error_message=err_detail)
            await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message=err_detail)
            await _emit(
                campaign_id,
                dev_id,
                "error",
                f"Transfer failed after {elapsed / 60:.1f} minutes - {transfer_err or 'unknown error'}",
                host=ip,
            )

    except Exception as e:
        await db.update_upgrade_device(dev_id, transfer_status="failed", phase="failed", error_message=str(e))
        await _emit_device_status(campaign_id, dev_id, transfer_status="failed", error_message=str(e))
        await _emit(campaign_id, dev_id, "error", f"Transfer failed: {e}", host=ip)
    finally:
        try:
            await asyncio.to_thread(conn.disconnect)
        except Exception as exc:
            LOGGER.debug("Disconnect failed for %s: %s", ip, exc)


# ── ACTIVATE ─────────────────────────────────────────────────────────────────


# The state snapshots around an Activate (see
# docs/superpowers/specs/2026-12-21-upgrade-state-verification-design.md).
STATE_SETTLE_WAIT = 300
STATE_SETTLE_MAX = 1800
STATE_SETTLE_INTERVAL = 60


async def _take_state_snapshot(campaign_id, dev, conn, device_type, ip, phase, backup_id=None):
    """Store the device's state ``phase`` (``before`` or ``after``) on the
    session ``conn``, with the configuration saved beside it.

    Returns ``(capture, backup_id)``: the capture ``status``, ``error`` and
    ``state``, and the config backup both snapshots link to (``None`` for a
    device that is not in the inventory, or whose config could not be read:
    that is a warning, the state is still compared). An unchanged config adds
    no backup row (``store_device_config``). Pass ``backup_id`` to reuse the
    backup when the state is read again."""
    host_id = dev.get("host_id")
    if host_id and backup_id is None:
        try:
            config, config_full = await asyncio.to_thread(_read_device_configs, conn, device_type)
            stored = await store_device_config(
                int(host_id), config, config_full, capture_method="upgrade", device_type=device_type
            )
            backup_id = stored.backup_id
        except Exception as exc:
            await _emit(campaign_id, dev["id"], "warn", f"Config backup with the {phase} state failed: {exc}", host=ip)
    host_row = {"id": host_id, "hostname": dev.get("hostname") or "", "ip_address": ip}
    capture = await capture_for_upgrade(int(dev["id"]), phase, conn, device_type, host_row, config_backup_id=backup_id)
    if phase == "before":
        await _design_checks_before(campaign_id, dev, conn, device_type, ip)
    return capture, backup_id


async def _design_checks_before(campaign_id, dev, conn, device_type, ip) -> None:
    """With the campaign's ``design_checks`` on, read the device once more on
    the session held and keep what the design checks that cover it say
    before its reload (``netcontrol/routes/change_checks.py``). A device that
    is not in the inventory is covered by no check. It never stops the
    upgrade."""
    host_id = dev.get("host_id")
    try:
        campaign = await db.get_upgrade_campaign(campaign_id) or {}
        options = campaign.get("options") or {}
        rule = design_rule((json.loads(options) if isinstance(options, str) else options).get("design_checks"))
    except Exception as exc:  # noqa: BLE001 - options that cannot be read run no check
        LOGGER.warning("upgrade %s: design check option not read: %s", dev["id"], type(exc).__name__)
        return
    if not rule.enabled or not host_id:
        return
    await _emit(campaign_id, dev["id"], "info", "Running the design checks that cover this device...", host=ip)
    since = datetime.now(UTC)
    problem = await change_checks.refresh_on_session(int(host_id), conn, device_type)
    if problem:
        await _emit(campaign_id, dev["id"], "warn", f"Not read for the design checks: {problem}", host=ip)
    before = await change_checks.before_change([int(host_id)], since, upgrade_device_id=int(dev["id"]))
    if before is None:
        note = "The design checks could not be run; they will not be compared"
        await _emit(campaign_id, dev["id"], "warn", note, host=ip)


async def _design_checks_after(campaign_id, dev, conn, device_type, ip, options) -> list[str]:
    """With the campaign's ``design_checks`` on, read the device once more,
    run the design checks again and compare them with the run before the
    reload. Returns why that fails the comparison of the state: the checks
    that newly fail, when the campaign asks for that; a check that failed
    before, one that is not read and a run that could not be made give
    none."""
    host_id = dev.get("host_id")
    rule = design_rule((options or {}).get("design_checks"))
    if not rule.enabled or not host_id:
        return []
    problem = await change_checks.refresh_on_session(int(host_id), conn, device_type)
    if problem:
        await _emit(campaign_id, dev["id"], "warn", f"Not read for the design checks: {problem}", host=ip)
    # ``since`` left out: a reading from before the run kept before the reload is not accepted.
    result = await change_checks.after_change([int(host_id)], None, rule, upgrade_device_id=int(dev["id"]))
    if result is None:
        await _emit(campaign_id, dev["id"], "warn", "The design checks could not be run; not compared", host=ip)
        return []
    level = "warn" if result["counts"][NEWLY_FAILED] else "info"
    await _emit(campaign_id, dev["id"], level, f"Design checks: {design_checks_said(result)}", host=ip)
    return design_check_reasons(result)


def _judge_upgrade_state(before, after, options) -> tuple[list[dict], list[str]]:
    """The differences between two snapshots and why they break the upgrade's
    rule (``UPGRADE_STATE_RULE``, or the campaign's ``state_rule``)."""
    rule = UPGRADE_STATE_RULE
    if options.get("state_rule"):
        try:
            rule = StateRule.model_validate(options["state_rule"])
        except ValueError:
            pass  # a rule the form could not have saved: keep the default
    rows = compare_states(before, after)
    return rows, judge(rows, rule)


async def _judge_state_at_commit(
    campaign_id, dev, conn, device_type, ip, before_state, options
) -> tuple[str, list[str]]:
    """The verdict and reasons Commit judges a held device by: the state
    read now against ``before_state``, and the design checks run again
    (``_design_checks_after``), so a device held because a check newly
    failed still needs a reason to be committed while the check fails."""
    capture, _ = await _take_state_snapshot(campaign_id, dev, conn, device_type, ip, "after")
    rows, reasons = _judge_upgrade_state(before_state, capture["state"], options)
    await _emit_state_differences(campaign_id, dev["id"], ip, rows)
    if capture["status"] == "failed" and not reasons:
        reasons = [f"The state after the reload could not be read: {capture['error']}"]
    reasons = reasons + await _design_checks_after(campaign_id, dev, conn, device_type, ip, options)
    verdict = "unread" if capture["status"] == "failed" else ("failed" if reasons else "passed")
    return verdict, reasons


def _unread_areas(state: dict | None) -> list[str]:
    return [AREAS.get(area, area) for area, read in (state or {}).items() if read.get("status") != "ok"]


def _timer_seconds(state: dict | None) -> int | None:
    """Seconds left on the auto-abort timer (``rollback_in`` as HH:MM:SS)."""
    parts = str((state or {}).get("rollback_in") or "").split(":")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])


def _seconds_option(options: dict, key: str, default: int) -> int:
    """A whole-seconds campaign option, or ``default`` when it is missing,
    null or not a number: options saved through the API are not checked."""
    try:
        return int(options.get(key, default))
    except TypeError, ValueError, OverflowError:
        return default


async def _state_after_reload(campaign_id, dev, conn, device_type, ip, before_state, options, more_problems=None):
    """Read the state after the reload and judge it against ``before_state``.

    Routing, CDP, LACP, spanning tree and PoE take minutes to come back, so
    a failing comparison is read again every ``state_settle_interval``
    seconds for up to ``state_settle_wait`` (at most half of what the
    auto-abort timer has left: the operator keeps time to commit). Returns
    ``(capture, rows, reasons)`` of the last read; the newest stored ``after``
    capture is the one judged. ``more_problems`` is asked with each read for
    reasons of its own (a vPC pair's health). The design checks
    (``_design_checks_after``) are run once the state is back, and at the
    last read: a check that newly fails is read again like a difference."""
    wait = min(max(_seconds_option(options, "state_settle_wait", STATE_SETTLE_WAIT), 0), STATE_SETTLE_MAX)
    interval = max(_seconds_option(options, "state_settle_interval", STATE_SETTLE_INTERVAL), 0)
    install, _ = await _read_install_state(conn, device_type)
    left = _timer_seconds(install)
    if left is not None:
        wait = min(wait, left // 2)
    give_up = time.monotonic() + wait
    backup_id = None
    previous_id = None
    while True:
        capture, backup_id = await _take_state_snapshot(campaign_id, dev, conn, device_type, ip, "after", backup_id)
        if previous_id is not None:
            # Each try replaces the last: one stored "after" per Activate.
            # Deleted only once the new one is stored, so a restart between
            # the two leaves the older read, never none.
            try:
                await db.delete_upgrade_state_capture(previous_id, int(dev["id"]))
            except Exception as exc:  # noqa: BLE001 - a stale extra row must not stop the upgrade
                LOGGER.warning("upgrade %s: older after capture not removed: %s", dev["id"], type(exc).__name__)
        previous_id = capture.get("capture_id")
        rows, reasons = _judge_upgrade_state(before_state, capture["state"], options)
        if capture["status"] == "failed" and not reasons:
            reasons = [f"The state after the reload could not be read: {capture['error']}"]
        if more_problems is not None:
            reasons = reasons + await more_problems()
        last = time.monotonic() + interval > give_up
        if not reasons or last:
            reasons = reasons + await _design_checks_after(campaign_id, dev, conn, device_type, ip, options)
        if not reasons or last:
            return capture, rows, reasons
        await _emit(
            campaign_id,
            dev["id"],
            "info",
            f"State not back yet ({len(reasons)} difference(s)); reading it again in {interval} s...",
            host=ip,
        )
        await asyncio.sleep(interval)


async def _emit_state_differences(campaign_id, dev_id, ip, rows) -> None:
    """One campaign event per area that differs: losses as warnings."""
    for row in rows:
        if row["result"] == "unread":
            await _emit(
                campaign_id, dev_id, "warn", f"{row['label']}: not read after the reload ({row['error']})", host=ip
            )
        elif row["total"]:
            shown = "; ".join(
                f"{c['item']}: {c['before'] or 'absent'} -> {c['after'] or 'absent'}" for c in row["items"][:3]
            )
            more = f" and {row['total'] - 3} more" if row["total"] > 3 else ""
            await _emit(
                campaign_id,
                dev_id,
                "warn" if row["lost"] else "info",
                f"{row['label']}: {row['total']} changed, {row['lost']} lost ({shown}{more})",
                host=ip,
            )


def _commit_timer(state: dict | None, now: datetime, driver: Driver, model=None) -> tuple[str | None, str]:
    """When a held device's auto-abort timer ends (UTC; ``None`` when no time
    is shown, none is guessed) and the timer's text; on a platform without
    one, what a reload does instead."""
    if driver.implements("upgrade_reload_rollback_text"):
        if state is not None and not _install_pending(state):
            return None, "No auto-rollback timer. Already committed: a reload will not undo it"
        before = next(iter((state or {}).get("committed") or []), None)
        target = next(iter((state or {}).get("uncommitted") or []), None)
        text = driver.upgrade_reload_rollback_text(before, target, model, still_open=True)
        told = "Not committed" if state is not None else "Whether the release is committed could not be read"
        return None, f"No auto-rollback timer. {told}: {text[0].lower()}{text[1:]}"
    left = _timer_seconds(state)
    deadline = (now + timedelta(seconds=left)).isoformat() if left is not None else None
    return deadline, _abort_timer_text(state) if state is not None else "auto-abort timer state unknown"


async def _cancelled_hold_text(dev: dict) -> str:
    """What becomes of a held device whose Commit is given up."""
    if get_driver(await _resolve_device_type(dev)).implements("upgrade_reload_rollback_text"):
        # Stored when it was held: the text for its change of release.
        return f"Nothing was sent to the router. {dev.get('phase_detail') or 'Not committed'}"
    return "Not committed: the switch rolls back when its auto-abort timer runs out"


async def _hold_for_commit(
    campaign_id,
    dev_id,
    ip,
    conn,
    device_type,
    running_version,
    *,
    verdict: str,
    reasons: list[str] | None = None,
    why: str = "",
) -> None:
    """Stop before ``install commit``: the device waits for Commit.

    The auto-abort timer is read from the switch and its end stored as a
    time (``commit_deadline``), so the wait survives a restart of Plexus
    and needs no loop. With no time shown the deadline stays empty and the
    timer text is kept in ``phase_detail``; no length is guessed."""
    state, _ = await _read_install_state(conn, device_type)
    now = datetime.now(UTC)
    driver = get_driver(device_type)
    has_timer = not driver.implements("upgrade_reload_rollback_text")
    model = None if has_timer else (await db.get_upgrade_device(dev_id) or {}).get("model")
    deadline, timer = _commit_timer(state, now, driver, model)
    message = ""
    if why and not has_timer:
        message = (
            f"{why} Plexus did not send install commit. {timer}. Check the router, then use Commit with a reason "
            f"to keep {running_version}."
        )
    elif why:
        message = (
            f"{why} install commit was NOT sent ({timer}). Check the switch, then use Commit with a reason "
            f"to keep {running_version}, or let the auto-abort timer roll it back (or run 'install abort')."
        )
    await db.update_upgrade_device(
        dev_id,
        activate_status="held",
        verify_status="pending",
        phase="awaiting_commit",
        phase_detail=timer,
        held_at=now.isoformat(),
        commit_deadline=deadline,
        current_version=running_version or "",
        error_message=message,
        state_verdict=verdict,
        state_reasons=json.dumps(reasons or []),
    )
    await _emit_device_status(
        campaign_id,
        dev_id,
        activate_status="held",
        verify_status="pending",
        error_message=message,
        commit_deadline=deadline,
    )
    if message:
        await _emit(campaign_id, dev_id, "error", message, host=ip)
    await _emit(campaign_id, dev_id, "warn" if message else "success", f"Waiting for Commit: {timer}", host=ip)


async def _commit_and_confirm(
    conn, campaign_id, dev_id, ip, device_type, expected_version, running_version
) -> tuple[str | None, str | None]:
    """Send the platform's commit command and confirm it held: the version
    read again and the install state with the target committed and nothing
    open. Activate and Commit both finish through it.

    Returns ``(error, running_version)``. A platform with no commit command
    (NX-OS, Junos and others commit during the activate) sends nothing."""
    try:
        commit_cmd = get_driver(device_type).upgrade_commit_command()
    except DriverCapabilityError as e:
        await _emit(campaign_id, dev_id, "warn", f"Skipping commit: {e}", host=ip)
        commit_cmd = ""
    if not commit_cmd:
        return None, running_version
    background = get_driver(device_type).implements("upgrade_self_commit")
    undone = "the release is not committed" if background else "device will roll back to the old version"
    await _emit(campaign_id, dev_id, "info", f"Running {commit_cmd} to lock in new version...", host=ip)
    try:
        commit_output = await asyncio.to_thread(conn.send_command, commit_cmd, read_timeout=300)
        if _install_commit_output_failed(commit_output):
            raise RuntimeError(commit_output.strip()[:500])
    except Exception as e:
        # The activated image stays uncommitted and the auto-abort timer
        # reverts it: a hard failure, never a verified device.
        told = undone if background else "switch will roll back!"
        await _emit(campaign_id, dev_id, "error", f"{commit_cmd} failed: {e} - {told}", host=ip)
        return f"Commit failed: {e} - {undone}", running_version
    if not background:
        await _emit(campaign_id, dev_id, "success", "Install committed", host=ip)
    if commit_output:
        await _emit(campaign_id, dev_id, "info", commit_output[-500:], host=ip)

    # A "successful" commit can still leave the old version running (the
    # rollback already fired, a partial commit): read the version again.
    await _emit(campaign_id, dev_id, "info", "Confirming version after commit...", host=ip)
    state_after, note = await _install_state_after_commit(conn, device_type) if background else (None, "")
    _, post_commit_version = await _detect_release(conn, ip, device_type)
    if not _runs_release(post_commit_version, expected_version, device_type):
        return (
            f"Post-commit version mismatch: running {post_commit_version}, expected {expected_version}",
            post_commit_version or running_version,
        )
    # The install state must agree; an unrecognised reply keeps the
    # version check above as the verdict, except where the commit only
    # starts with the command: there it has to be seen.
    if background:
        if state_after is None:
            return f"{commit_cmd} was sent, but it could not be confirmed ({note}). Run Verify", post_commit_version
        if not _release_committed(state_after, post_commit_version):
            return (
                f"{commit_cmd} was sent, but the release is not committed ({_install_state_text(state_after)}). "
                "Check the router, then run Verify",
                post_commit_version,
            )
        await _emit(campaign_id, dev_id, "success", "Install committed", host=ip)
        return None, post_commit_version
    state_after, _ = await _read_install_state(conn, device_type)
    return _post_commit_install_problem(state_after, expected_version), post_commit_version


async def _mark_committed(campaign_id, dev_id, ip, running_version, how: str = "verified and committed") -> None:
    """Record a device whose upgrade is committed and verified."""
    await _emit(campaign_id, dev_id, "success", f"Upgrade {how} - running {running_version}", host=ip)
    await db.update_upgrade_device(
        dev_id,
        activate_status="completed",
        verify_status="completed",
        phase="verified",
        current_version=running_version,
        error_message="",
        commit_deadline=None,
        completed_at=datetime.now(UTC).isoformat(),
    )
    await _emit_device_status(
        campaign_id, dev_id, activate_status="completed", verify_status="completed", error_message=""
    )
    await _share_running_version(campaign_id, dev_id, running_version)


def _accepts_state(device_type) -> bool:
    """Whether Verify takes the reason to accept a failed comparison: a
    platform that installs from a package file or boots a default slot has no
    Commit that could take it."""
    return _package_driver(device_type) is not None or _boots_default_slot(get_driver(device_type))


async def _state_override_open(dev: dict, device_type: str) -> bool:
    """Whether a Verify with a reason may accept this device's failed state
    comparison: its platform allows it (``_accepts_state``), and a state from
    before Activate is stored."""
    return (
        dev.get("state_verdict") in ("failed", "unread")
        and dev.get("verify_status") == "failed"
        and dev.get("phase") not in _HELD_PHASES
        and _accepts_state(device_type)
        and await db.get_upgrade_before_state(dev["id"]) is not None
    )


# ── Pairs (NX-OS vPC) ──
#
# Two switches that carry each other's traffic are upgraded one at a time,
# the primary first (docs/superpowers/specs/2026-12-21-upgrade-cisco-nxos-design.md,
# "Stacks and HA pairs"). ``upgrade_devices.pair_key`` names the pair and
# ``pair_state`` how far the device is, so the order is read from what is
# stored and survives a restart. Only a driver with
# ``upgrade_pair_show_commands`` gets here.

PAIR_WAITING = "waiting"  # the second switch, held until someone confirms
PAIR_TOUCHED = "touched"  # its install was sent; nothing said it went well
PAIR_PENDING = "pending"  # upgraded, its own checks passed, not yet compared with the peer upgraded too
PAIR_PASSED = "passed"  # that comparison passed
PAIR_LOST = "lost"  # that comparison failed
PAIR_FAILED = "failed"  # its own checks failed
PAIR_RECHECK = "recheck"  # was upgraded, but its peer has left that release since: read it before relying on it
_PAIR_UPGRADED = (PAIR_PENDING, PAIR_PASSED, PAIR_LOST)
_PAIR_WAITS = "This device waits for its vPC peer; confirm it, or run Activate once the pair is healthy"

_PAIR_LOCK_SPACE = 0x76504350  # "vPCP"
_PAIR_NOT_LOCKED = (
    "Plexus could not make sure that nothing else upgrades its vPC peer now (the database did not answer). "
    "Nothing was sent to this switch; run the step again"
)
# Orders the runs of this process; ``_pair_held`` is what keeps a pair to one
# campaign, in every process.
_pair_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_pair_holds: dict[str, db.SessionLock] = {}


def _pair_lock(pair_key: str) -> asyncio.Lock:
    lock = _pair_locks.get(pair_key)
    if lock is None:
        lock = _pair_locks[pair_key] = asyncio.Lock()
    return lock


async def _take_pair_lock(hold: db.SessionLock, on_wait: Callable[[], Awaitable[None]]) -> bool:
    try:
        await hold.acquire(on_wait)
    except Exception as exc:
        LOGGER.warning("upgrades: a pair could not be locked: %s", type(exc).__name__)
        return False
    return True


@contextlib.asynccontextmanager
async def _pair_held(pair_key: str, on_wait: Callable[[], Awaitable[None]]):
    """Hold the pair while it is worked on, across campaigns and across the
    Plexus processes on this database. Gives the database lock, or ``None``
    when it could not be taken: the pair must then be left alone."""
    lock = _pair_lock(pair_key)
    if lock.locked():
        await on_wait()
    async with lock:
        hold = _pair_holds[pair_key] = db.SessionLock(_PAIR_LOCK_SPACE, pair_key)
        try:
            yield hold if await _take_pair_lock(hold, on_wait) else None
        finally:
            del _pair_holds[pair_key]
            await hold.release()


async def _pair_lock_lost(dev: dict) -> bool:
    """Asked right before the command that reloads a switch: whether the pair
    may have been free since the checks began."""
    pair_key = dev.get("pair_key")
    if not pair_key:
        return False
    hold = _pair_holds.get(pair_key)
    return hold is None or not await hold.held()


def _waits_for_peer(dev: dict) -> bool:
    """Whether a held device is a pair's second switch, not yet upgraded, as
    opposed to one that waits for ``install commit``."""
    return dev.get("phase") in _HELD_PHASES and dev.get("pair_state") == PAIR_WAITING


def _device_name(dev: dict) -> str:
    return dev.get("hostname") or dev.get("ip_address") or "unknown"


async def _read_pair(conn, device_type, stored_key: str = "") -> dict:
    """The device's side of its pair, as ``parse_pair_state`` gives it, with
    its ``key``; ``{}`` when it is not in one. Raises when a read fails.

    The group the two show can be the same on another pair (a vPC system MAC
    follows from the domain number), so the key also holds what tells the two
    switches apart. While the peer is not seen that part is not shown; the key
    stored for this device, or for its peer, then has it."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_pair_show_commands"):
        return {}
    outputs = {}
    for command in driver.upgrade_pair_show_commands():
        outputs[command] = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
    pair = driver.parse_pair_state(outputs)
    if pair["on"] is False:
        return {}
    group, local = pair["group"], pair["local"]
    key = group
    if group and local and pair["peer"]:
        key = f"{group}/{'-'.join(sorted((local, pair['peer'])))}"
    elif group:
        known = [stored_key] + [row["pair_key"] for row in await db.get_upgrade_pair_devices(group)]
        ours = (k for k in known if k.startswith(f"{group}/") and local and local in k.rsplit("/", 1)[-1].split("-"))
        key = next(ours, group)
    return {**pair, "key": key}


async def _forget_moved_back(ip: str, running: str | None, device_type: str) -> None:
    """The switch was just read running ``running``. A campaign row, of any
    campaign, that says it was upgraded to another release no longer tells
    where it stands (it was moved back outside Plexus, say).

    Its peer was probably moved back too, but nobody read it: its rows for
    that release become ``PAIR_RECHECK``. They are written first, so a stop in
    between loses nothing."""
    if not running:
        return
    # One at a time: the two switches of a pair are read side by side.
    async with _pair_lock("moved back"):
        for row in await db.get_upgrade_pair_rows_of(ip):
            left = _image_release(os.path.basename(row.get("target_image") or ""), device_type)
            if row["pair_state"] not in (*_PAIR_UPGRADED, PAIR_RECHECK) or not left or left == running:
                continue
            others = await db.get_upgrade_pair_devices(row["pair_key"]) if row["pair_state"] != PAIR_RECHECK else []
            for other in others:
                if (
                    other["ip_address"] != ip
                    and other["pair_key"] == row["pair_key"]
                    and other["pair_state"] in _PAIR_UPGRADED
                    and _image_release(os.path.basename(other.get("target_image") or ""), device_type) == left
                ):
                    await db.update_upgrade_device(other["id"], pair_state=PAIR_RECHECK)
            await db.update_upgrade_device(row["id"], pair_state="")


async def _seen_on_another_release(row: dict, expected: str | None) -> bool:
    """Whether the inventory shows another release than ``expected`` for a
    switch whose upgrade was verified, which wrote that release there."""
    if row["pair_state"] != PAIR_PASSED or row["verify_status"] != "completed" or not row.get("host_id"):
        return False
    version = (await db.get_host(int(row["host_id"])) or {}).get("software_version")
    return bool(version and expected) and compare_versions(version, expected) != 0


async def _pair_peer(pair_key: str, dev: dict, expected: str | None, device_type: str) -> dict | None:
    """The newest campaign row of the pair's other switch, when it is for
    the same release; ``None`` when Plexus knows of no such upgrade."""
    rows = await db.get_upgrade_pair_devices(pair_key) if pair_key else []
    peer = next((row for row in rows if row["ip_address"] != dev["ip_address"]), None)
    if peer is None or not expected:
        return None
    target = _image_release(os.path.basename(peer.get("target_image") or ""), device_type)
    return peer if target == expected else None


async def _known_pair(conn, dev, device_type) -> tuple[dict, str]:
    """``(pair, refusal)``: the device's side of its pair (``{}`` when it is
    in none), or why it cannot be told. ``pair_key`` was stored, and the pair
    locked, when the phase began (``_plan_pairs``)."""
    try:
        pair = await _read_pair(conn, device_type, dev.get("pair_key") or "")
    except Exception as exc:
        return {}, f"The vPC state could not be read: {exc}"
    if not pair:
        return {}, ""
    if pair["on"] is None:
        return {}, "Whether vPC is on could not be read (show feature)"
    if not pair["key"] or pair["primary"] is None:
        return {}, "vPC is on, but the domain or the role of this switch could not be read"
    if pair["key"] != dev.get("pair_key"):
        return {}, "The vPC pair was not known when the step began; run the step again"
    return pair, ""


def _peer_not_finished(peer: dict) -> str:
    name = _device_name(peer)
    if peer["activate_status"] == "running":
        return f"The upgrade of its vPC peer {name} was cut off; run Activate or Verify on it first"
    return f"Its vPC peer {name} did not upgrade cleanly"


async def _pair_gate(conn, campaign_id, dev, ip, device_type, expected, confirmed: bool) -> tuple[str, list[str], bool]:
    """Whether this switch of a pair may be upgraded now.

    Returns ``(refusal, waiting_for, peer_upgraded)``: why not, or what the
    pair still lacks after its first switch (someone has to confirm;
    ``confirmed`` lifts only that), and whether the peer already runs the
    target."""
    if not get_driver(device_type).implements("upgrade_pair_show_commands"):
        return "", [], False
    dev_id = dev["id"]
    pair, refusal = await _known_pair(conn, dev, device_type)
    if refusal:
        return refusal, [], False
    if not pair:
        await db.update_upgrade_device(dev_id, pair_key="", pair_state="")
        return "", [], False
    # A peer cut off while its EPLDs were upgraded may still be reloading.
    others = [row for row in await db.get_upgrade_pair_devices(pair["key"]) if row["ip_address"] != dev["ip_address"]]
    if others and pair["problems"] and _epld_state(others[0]).get("step") == EPLD_SENT:
        return _epld_peer_cut_off(others[0]), [], False
    # An install that was sent, for whatever release, and not checked since: a
    # stop of Plexus freed the pair, and the peer may still be reloading.
    if others and others[0]["pair_state"] == PAIR_TOUCHED:
        return _peer_not_finished(others[0]), [], False

    peer = await _pair_peer(pair["key"], dev, expected, device_type)
    # A peer whose install was never sent does not stand in the way: this
    # switch is then the first of the pair. (In one run it does, see _run_phase.)
    if peer is None or peer["pair_state"] in ("", PAIR_WAITING):
        for problem in pair["problems"]:
            await _emit(campaign_id, dev_id, "warn", f"The pair is not healthy before the upgrade: {problem}", host=ip)
        await db.update_upgrade_device(dev_id, pair_state="")
        return "", [], False
    name = _device_name(peer)
    if peer["pair_state"] == PAIR_RECHECK or await _seen_on_another_release(peer, expected):
        refusal = (
            f"Its vPC peer {name} was upgraded to {expected} earlier, but may have been moved back since. "
            "Run Verify on it, or Activate on both switches in one campaign"
        )
        return refusal, [], False
    if peer["pair_state"] not in _PAIR_UPGRADED:
        return _peer_not_finished(peer), [], False
    missing = json.loads(peer.get("state_reasons") or "[]") if peer["pair_state"] != PAIR_PASSED else []
    missing = list(dict.fromkeys([*missing, *pair["problems"]]))
    if missing and confirmed:
        await _emit(campaign_id, dev_id, "warn", f"Going on although the pair shows: {'; '.join(missing)}", host=ip)
        missing = []
    return "", missing, True


async def _hold_second_peer(campaign_id, dev_id, ip, missing: list[str]) -> None:
    """Leave the pair's second switch alone until someone confirms it
    (``commit_devices``) or the pair is healthy again."""
    message = (
        f"Waiting for confirmation: the vPC pair is not healthy after its first switch ({'; '.join(missing)}). "
        "Hosts may lose connectivity when this switch reloads if the first one is not forwarding for them. "
        "Nothing was changed on this switch. Confirm it, or run Activate on both switches again once the pair "
        "is healthy."
    )
    now = _utc_now_iso()
    fields = {"activate_status": "held", "verify_status": "pending", "error_message": message}
    await db.update_upgrade_device(
        dev_id,
        **fields,
        phase="awaiting_commit",
        phase_detail="Waiting for confirmation",
        pair_state=PAIR_WAITING,
        held_at=now,
        commit_deadline=None,
        state_verdict="",
        state_reasons=json.dumps(missing),
    )
    await _emit_device_status(campaign_id, dev_id, **fields)
    await _emit(campaign_id, dev_id, "warn", message, host=ip)


async def _plan_pairs(
    campaign_id, devices, credentials, options, usable, semaphore, phase="activate"
) -> list[list[dict]]:
    """The devices of an Activate or Upgrade EPLD in the units they run in: a
    device on its own, or the two switches of a pair in their order: one that
    already runs the target, then one whose earlier install did not end well
    (it blocks the other until it does), then, for the EPLDs, one that passed,
    then the primary. Reads each switch that can be in a pair,
    and stores its ``pair_key``. A switch that cannot be read here is left to
    its own Activate, which says why."""

    async def read(dev) -> dict:
        device_type = await _resolve_device_type(dev)
        if not get_driver(device_type).implements("upgrade_pair_show_commands"):
            return {}
        async with semaphore:
            conn = None
            try:
                if not await usable(dev):
                    return {}
                conn = await _connect_device(dev["ip_address"], credentials, options, device_type=device_type)
                pair = await _read_pair(conn, device_type, dev.get("pair_key") or "")
                if not pair or not pair["key"]:
                    return {}
                _, running = await _detect_release(conn, dev["ip_address"], device_type)
                await db.update_upgrade_device(dev["id"], pair_key=pair["key"])
                await _forget_moved_back(dev["ip_address"], running, device_type)
            except Exception as exc:
                LOGGER.info("upgrade %s: pair not read: %s", dev["id"], type(exc).__name__)
                return {}
            finally:
                await _disconnect_quietly(conn, dev["ip_address"])
        target = _image_release(os.path.basename(dev.get("target_image") or ""), device_type)
        dev["pair_key"] = pair["key"]
        return {**pair, "on_target": _runs_release(running, target, device_type)}

    pairs = dict(zip((d["id"] for d in devices), await asyncio.gather(*(read(d) for d in devices)), strict=True))
    units: dict[str, list[dict]] = {}
    for dev in devices:
        units.setdefault(pairs[dev["id"]].get("key") or f"device {dev['id']}", []).append(dev)

    def unfinished(dev: dict) -> bool:
        if phase == "epld":
            return _epld_state(dev).get("step") in (EPLD_SENT, EPLD_FAILED)
        return dev.get("pair_state") in (PAIR_TOUCHED, PAIR_FAILED)

    for unit in units.values():
        unit.sort(
            key=lambda d: (
                not pairs[d["id"]].get("on_target"),
                not unfinished(d),
                phase == "epld" and _epld_state(d).get("step") != EPLD_PASSED,
                not pairs[d["id"]].get("primary"),
            )
        )
        for dev in unit:
            dev["pair_untouched"] = (
                phase == "activate" and len(unit) > 1 and not any(pairs[d["id"]]["on_target"] for d in unit)
            )
    return list(units.values())


async def _read_state_before_pair(campaign_id, unit, credentials, options, semaphore) -> bool:
    """Store the state of the pair's later switch before the first one is
    touched: the healthy pair is what both are compared with. Without it
    neither is upgraded (``False``)."""
    first, *later = unit
    for dev in later:
        ip = dev["ip_address"]
        async with semaphore:
            conn = None
            try:
                device_type = await _resolve_device_type(dev)
                conn = await _connect_device(ip, credentials, options, device_type=device_type)
                await db.update_upgrade_device(dev["id"], pair_state="", state_verdict="", state_reasons="[]")
                await _emit(
                    campaign_id, dev["id"], "info", "Reading the switch state before the pair is upgraded...", host=ip
                )
                before, _ = await _take_state_snapshot(campaign_id, dev, conn, device_type, ip, "before")
                error = before["error"] if before["status"] == "failed" else ""
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            finally:
                await _disconnect_quietly(conn, ip)
        if error:
            await _fail_upgrade_device(
                campaign_id, dev["id"], ip, f"The state before Activate could not be read: {error}. Nothing was changed"
            )
            await _fail_upgrade_device(
                campaign_id,
                first["id"],
                first["ip_address"],
                f"The state of its vPC peer {_device_name(dev)} could not be read, so neither is upgraded",
            )
            return False
    return True


# ── The checks after the reload ──


def _commit_command(device_type) -> str:
    """The platform's commit command; ``""`` when it commits by itself."""
    try:
        return get_driver(device_type).upgrade_commit_command()
    except DriverCapabilityError:
        return ""


async def _finish_on_target(
    campaign_id,
    dev,
    conn,
    device_type,
    ip,
    options,
    running_version,
    expected_version,
    before_state,
    *,
    standby: str,
    baseline_modules=None,
    baseline_stack=None,
    wide: bool = False,
    recheck: str = "",
    package: _PackageBaseline | None = None,
    override_reason: str | None = None,
    user: str = "",
) -> bool:
    """A device that runs the target after its reload: wait for the chassis,
    compare the state with ``before_state``, then hold or commit it.

    Activate ends here, and so do Activate and Verify on a device found on
    the target (``recheck`` names the step), where the platform commits by
    itself: running the target says nothing about how the upgrade went there,
    so only a passed comparison makes it verified. Returns whether the device
    is verified; every other end is recorded on it. ``package`` is what a
    platform with the package checks must be again. Where ``_accepts_state``
    allows it, a Verify with ``override_reason`` accepts the differences (audited, stored on the device
    with ``user``, logged as a ``warn`` event)."""
    dev_id = dev["id"]
    driver = get_driver(device_type)
    commit_cmd = _commit_command(device_type)
    both = ("activate_status", "verify_status")
    boots_image = driver.implements("upgrade_boot_image_commands")
    slots = _has_slots(driver)
    backup_slot = _has_backup_slot(driver)
    accepts = _accepts_state(device_type)
    row = dev
    if boots_image or slots or driver.implements("upgrade_pair_show_commands"):
        row = await db.get_upgrade_device(dev_id) or dev
    pair_key = row.get("pair_key") or ""
    previous_image = (row.get("previous_image") or "") if boots_image or slots else ""

    async def fail(message: str, pair_state: str = PAIR_FAILED, **fields) -> bool:
        if pair_key:
            fields["pair_state"] = pair_state
        if previous_image:
            message = f"{message} Previous image: {_previous_image_text(driver, previous_image)}"
        if previous_image and _boots_default_slot(driver):
            steps = driver.upgrade_rollback_steps(previous_image, router=False, stacked=False)
            message = f"{message}. To go back: {'. '.join(steps)}"
        await _fail_upgrade_device(
            campaign_id, dev_id, ip, message, status_keys=both, current_version=running_version, **fields
        )
        if previous_image:
            await _emit_rollback_steps(campaign_id, dev_id, ip, driver, None, previous_image)
        return False

    # Such a platform can have committed by itself, or not: it is read.
    reads_commit = driver.implements("upgrade_self_commit")

    async def finish_committed(note: str) -> bool:
        await _emit(campaign_id, dev_id, "warn", note, host=ip)
        await _mark_committed(campaign_id, dev_id, ip, running_version)
        return True

    async def hold(verdict: str, reasons: list[str] | None = None, why: str = "") -> bool:
        await _hold_for_commit(
            campaign_id, dev_id, ip, conn, device_type, running_version, verdict=verdict, reasons=reasons, why=why
        )
        return False

    async def commit_state() -> tuple[bool, str]:
        """Whether the running release is committed, and why that is not known."""
        state, note = await _read_install_state(conn, device_type)
        if state is not None:
            await _emit(campaign_id, dev_id, "info", f"Install state: {_install_state_text(state)}", host=ip)
        if _release_committed(state, running_version):
            return True, ""
        if state is not None and _can_commit_pending(state, running_version):
            return False, ""
        told = note or f"not the running release: {_install_state_text(state or {})}"
        return False, f"The install state could not be matched to {running_version} ({told}), so it may be uncommitted"

    await _log_install_reply(conn, campaign_id, dev_id, ip, driver.upgrade_install_history_show_command())
    status = await _wait_for_install_request(conn, campaign_id, dev_id, ip, device_type, options)
    if status in ("failed", "running"):
        reasons = (await _read_install_log(conn, device_type)).get("reasons") or [] if status == "failed" else []
        why = f": {'; '.join(reasons[-3:])}" if reasons else ""
        told = "failed" if status == "failed" else "is still running"
        return await fail(f"Running {running_version}, but the switch says its install {told}{why}")

    if slots:
        if previous_image:
            booted = await _booted_slot(conn, driver)
            if not booted:
                return await fail(f"Running {running_version}, but the booted slot could not be read.")
            if booted == previous_image.partition(":")[0]:
                return await fail(
                    f"The switch booted the {booted} slot, the one it ran before Activate: the upgrade did not take."
                )
        if recheck:
            # The list Activate held is gone: the state before it has it.
            baseline_stack = _members_in(before_state)
            wide = len(baseline_stack) > 1

    if backup_slot and recheck:
        # Every stack unit seen before, as in the state read then.
        units = ((before_state or {}).get("stack") or {}).get("items") or {}
        baseline_stack = dict.fromkeys(units, "Ready")
        wide = len(units) > 1

    # A module that was already down before the upgrade is not known on a
    # recheck, so the option that let it through lifts it again; one that was
    # healthy then is still found by the comparison. A stack unit that is not
    # on the target is never lifted.
    degraded = bool(recheck and options.get("allow_degraded_chassis")) and not backup_slot
    health_err = await _post_reload_chassis_gate(
        conn,
        campaign_id,
        dev_id,
        ip,
        device_type,
        {**options, "chassis_health_wait": 0} if degraded else options,
        expected_version=expected_version,
        running_version=running_version,
        standby=standby,
        baseline_modules=baseline_modules,
        baseline_stack=baseline_stack,
        wide=wide,
        package=package,
    )
    if health_err and not degraded:
        return await fail(health_err)
    if health_err:
        await _emit(
            campaign_id, dev_id, "warn", f"Proceeding despite: {health_err} (allow_degraded_chassis set)", host=ip
        )

    if reads_commit:
        firmware_err = await _wait_for_firmware(conn, campaign_id, dev_id, ip, device_type, options)
        if firmware_err:
            return await fail(f"{firmware_err}. {driver.upgrade_unsettled_advice(running_version, '')}")

    if recheck and reads_commit:
        # Found on the target: it is never committed from here.
        overridden = bool(
            dev.get("verify_status") == "completed" and dev.get("state_verdict") and dev.get("commit_override_reason")
        )
        verdict = str(row.get("state_verdict") or "")
        if verdict == "passed" or overridden or before_state is None:
            committed, unknown = await commit_state()
            if not committed and (unknown or before_state is None):
                why = unknown or "The router already runs the target uncommitted, and its state was not compared"
                return await hold("unread", [why], f"{why}.")
            if not committed:
                return await hold(verdict)
            if overridden and verdict != "passed":
                return await finish_committed("Committed earlier over a failed state comparison, with a reason")
    if boots_image and not backup_slot:  # there the gate above read it
        image_name = os.path.basename(row.get("target_image") or dev.get("target_image") or "")
        path = f"{_image_filesystem(options, device_type)}{image_name}"
        not_back = await _boot_image_not_back(conn, device_type, path)
        if not_back:
            return await fail(f"Running {running_version}, but {not_back}. Fix it, then run Verify.")

    if recheck and row.get("state_verdict") == "passed" and row.get("pair_state") in ("", None, PAIR_PASSED):
        await _emit(campaign_id, dev_id, "info", "The state was compared after the upgrade and passed", host=ip)
        await _mark_verified(campaign_id, dev_id, ip, device_type, options, running_version, expected_version)
        return True
    if recheck and accepts and not package and row.get("commit_override_reason") and not override_reason:
        note = f"The state comparison was accepted by {row.get('commit_override_by') or 'a user'}, with a reason"
        await _emit(campaign_id, dev_id, "info", note, host=ip)
        await _mark_verified(campaign_id, dev_id, ip, device_type, options, running_version, expected_version)
        return True
    if before_state is None and (slots or backup_slot) and previous_image:
        reason = "The reload was not compared: the state before Activate is no longer stored"
        return await fail(f"{reason}. Check the switch.", state_verdict="unread", state_reasons=json.dumps([reason]))
    if before_state is None:
        # Its peer still has to know that this one is upgraded.
        await _mark_not_compared(
            campaign_id, dev_id, ip, running_version, **({"pair_state": PAIR_PENDING} if pair_key else {})
        )
        return False

    peer = await _pair_peer(pair_key, dev, expected_version, device_type)
    peer_upgraded = peer is not None and peer["pair_state"] in _PAIR_UPGRADED

    async def pair_problems() -> list[str]:
        try:
            pair = await _read_pair(conn, device_type, pair_key)
        except Exception as exc:
            return [f"The vPC state could not be read ({exc})"]
        return pair["problems"] if pair else ["vPC is no longer on"]

    after, state_rows, state_reasons = await _state_after_reload(
        campaign_id,
        dev,
        conn,
        device_type,
        ip,
        before_state,
        options,
        more_problems=pair_problems if pair_key else None,
    )
    await _emit_state_differences(campaign_id, dev_id, ip, state_rows)
    if _hold_before_commit(options) and not commit_cmd and not recheck:
        await _emit(
            campaign_id, dev_id, "warn", "This platform commits during the activate; there is nothing to hold", host=ip
        )

    if pair_key and not peer_upgraded and not (recheck == "verify" and peer is None and not state_reasons):
        # The first switch of the pair. What depends on its peer cannot be
        # judged while the two run different releases; its own state can.
        _, own_reasons = _judge_upgrade_state(without_peer(before_state), without_peer(after["state"]), options)
        if after["status"] == "failed" or own_reasons:
            reasons = own_reasons or state_reasons
            return await fail(
                f"The state after the reload differs from the state before Activate: {'; '.join(reasons)}. "
                f"This platform committed {running_version} during the activate; check the switch.",
                state_verdict="unread" if after["status"] == "failed" else "failed",
                state_reasons=json.dumps(reasons),
            )
        await _mark_pair_pending(campaign_id, dev_id, ip, running_version, state_reasons)
        return False

    # A loss holds the device before the commit (the switch rolls back when
    # its auto-abort timer runs out unless someone commits it); so does Hold
    # before commit.
    verdict = "unread" if after["status"] == "failed" else "failed"
    differs = f"The state after the reload differs from the state before Activate: {'; '.join(state_reasons)}."
    committed = False
    if reads_commit:
        committed, unknown = await commit_state()
        if committed and state_reasons:
            return await fail(
                f"{differs} Already committed: go back with a second install replace of the previous image",
                state_verdict=verdict,
                state_reasons=json.dumps(state_reasons),
                commit_deadline=None,
            )
        if unknown and not state_reasons:
            state_reasons, verdict, differs = [unknown], "unread", f"{unknown}."
        elif unknown:
            state_reasons = [*state_reasons, unknown]
    if state_reasons:
        if accepts and override_reason:
            await _audit(
                "upgrades",
                "upgrade_state_override",
                user=user,
                detail=f"campaign {campaign_id} device {ip}: {override_reason}; failed: {'; '.join(state_reasons)}"[
                    :2000
                ],
            )
            judged = {"state_verdict": verdict, "state_reasons": json.dumps(state_reasons)}
            await db.update_upgrade_device(
                dev_id, **judged, commit_override_by=user, commit_override_reason=override_reason
            )
            await _emit_device_status(campaign_id, dev_id, **judged)
            await _emit(campaign_id, dev_id, "warn", f"{differs} Accepted by {user}: {override_reason}", host=ip)
            await _mark_verified(campaign_id, dev_id, ip, device_type, options, running_version, expected_version)
            return True
        if not commit_cmd:
            # Nothing is left to hold back on this platform.
            accept = " If the difference is expected, use Accept state and give a reason." if accepts else ""
            return await fail(
                f"{differs} This platform committed {running_version} during the activate; check the switch. "
                f"{package.rollback if package else ''}".strip()
                + accept,
                pair_state=PAIR_LOST,
                state_verdict=verdict,
                state_reasons=json.dumps(state_reasons),
            )
        return await hold(verdict, state_reasons, differs)
    passed = {"state_verdict": "passed", "state_reasons": "[]"}
    await db.update_upgrade_device(dev_id, **passed, **({"pair_state": PAIR_PASSED} if pair_key else {}))
    await _emit_device_status(campaign_id, dev_id, **passed)
    await _emit(campaign_id, dev_id, "success", "State matches the snapshot before Activate", host=ip)

    if committed:
        return await finish_committed(
            "The release is already committed; there is nothing to hold"
            if recheck
            else "The router committed the new release itself; there was nothing to hold"
        )
    if reads_commit and recheck:
        return await hold("passed")
    if _hold_before_commit(options) and commit_cmd:
        if driver.upgrade_supports_commit_hold():
            return await hold("passed")
        await _emit(
            campaign_id, dev_id, "warn", "Hold before commit is for IOS-XE install mode only; committing", host=ip
        )

    # Commit the install to make the new version permanent, then confirm it
    # held (Commit finishes the same way).
    commit_err, running_version = await _commit_and_confirm(
        conn, campaign_id, dev_id, ip, device_type, expected_version, running_version
    )
    if commit_err:
        return await fail(commit_err)
    await _mark_verified(campaign_id, dev_id, ip, device_type, options, running_version, expected_version)
    return True


async def _wait_for_install_request(conn, campaign_id, dev_id, ip, device_type, options) -> str:
    """``_read_install_status`` after the reload, read again while the install
    still runs, for as long as the nodes are waited for. A read that fails
    during that wait does not end it."""
    max_wait = max(_seconds_option(options, "chassis_health_wait", REDUNDANT_CHASSIS_HEALTH_WAIT), 0)
    waited = 0
    status = await _read_install_status(conn, device_type)
    while status == "running" and waited < max_wait:
        await _emit(campaign_id, dev_id, "dim", f"The install still runs ({waited // 60} min)...", host=ip)
        await asyncio.sleep(CHASSIS_HEALTH_CHECK_INTERVAL)
        waited += CHASSIS_HEALTH_CHECK_INTERVAL
        status = await _read_install_status(conn, device_type)
        if status == "lost":
            status = "running"
    return status


async def _wait_for_firmware(conn, campaign_id, dev_id, ip, device_type, options) -> str:
    """Wait while the hardware firmware upgrades itself after the reload; why
    it is not done, or ``""``. Firmware that is not current is a warning:
    Plexus never upgrades it and never reloads for it."""
    max_wait = max(_seconds_option(options, "chassis_health_wait", REDUNDANT_CHASSIS_HEALTH_WAIT), 0)
    waited = 0
    while True:
        state, _ = await _read_upgrade_show(conn, device_type, "upgrade_firmware_show_command", "parse_firmware_state")
        busy = (state or {}).get("upgrading") or []
        if not busy:
            await _report_firmware(conn, campaign_id, dev_id, ip, device_type)
            return ""
        if waited >= max_wait:
            return f"Firmware is still being upgraded after {max_wait // 60} min: {'; '.join(busy[:10])}"
        await _emit(campaign_id, dev_id, "dim", f"Firmware is being upgraded: {'; '.join(busy[:3])}", host=ip)
        await asyncio.sleep(CHASSIS_HEALTH_CHECK_INTERVAL)
        waited += CHASSIS_HEALTH_CHECK_INTERVAL


async def _mark_verified(campaign_id, dev_id, ip, device_type, options, running_version, expected_version) -> None:
    """Record a verified device, and say so when an in-service upgrade left
    something that takes effect only at the next reload."""
    how = "verified and committed" if _commit_command(device_type) else "verified"
    await _mark_committed(campaign_id, dev_id, ip, running_version, how)
    if options.get("issu"):
        reload = get_driver(device_type).upgrade_reload_still_needed(
            expected_version, skip_epld=bool(options.get("skip_epld"))
        )
        if reload:
            await _emit(campaign_id, dev_id, "warn", reload, host=ip)


async def _mark_not_compared(campaign_id, dev_id, ip, running_version, **fields) -> None:
    """A device found on the target with no state from before its upgrade
    (upgraded outside Plexus): it runs the target, and nothing says how the
    upgrade went, so it is not verified."""
    statuses = {"activate_status": "completed", "verify_status": "pending", "error_message": ""}
    await db.update_upgrade_device(
        dev_id,
        **statuses,
        phase="not_compared",
        phase_detail="On target, not compared",
        current_version=running_version,
        **fields,
    )
    await _emit_device_status(campaign_id, dev_id, **statuses)
    await _emit(
        campaign_id,
        dev_id,
        "warn",
        f"On target, not compared: runs {running_version}, but no state was read before the upgrade",
        host=ip,
    )


async def _mark_pair_pending(campaign_id, dev_id, ip, running_version, reasons: list[str]) -> None:
    """The first switch of a pair: upgraded, its own checks passed."""
    statuses = {"activate_status": "completed", "verify_status": "pending", "error_message": ""}
    await db.update_upgrade_device(
        dev_id,
        **statuses,
        phase="pair_check_pending",
        phase_detail="Upgraded, pair check pending",
        pair_state=PAIR_PENDING,
        state_verdict="",
        state_reasons=json.dumps(reasons),
        current_version=running_version,
    )
    await _emit_device_status(campaign_id, dev_id, **statuses)
    shown = f" Still different while its peer runs the old release: {'; '.join(reasons)}." if reasons else ""
    await _emit(
        campaign_id,
        dev_id,
        "warn" if reasons else "success",
        f"Upgraded to {running_version}, pair check pending.{shown} It is compared in full once its vPC peer "
        "runs the target too (Verify does it again)",
        host=ip,
    )


def _members_before(before_state: dict | None) -> int:
    """The stack members in the state stored before Activate, which runs
    only with all of them present; 0 when it does not say."""
    return len(((before_state or {}).get("stack") or {}).get("items") or {})


def _package_unjudged(stored: dict, before_state: dict | None) -> bool:
    """Whether an Activate run here may have put the device on its release
    without its state having been found good since. A state stored before
    Activate counts whatever the status says: the next run clears a
    cancelled one."""
    if stored.get("verify_status") == "completed" or stored.get("state_verdict") == "passed":
        return False
    return before_state is not None or stored.get("activate_status") in ("running", "failed", "cancelled")


def _package_unverified(stored: dict, before_state: dict | None) -> bool:
    """Whether an Activate run here put the device on its release without a
    Verify that passed since: also when its state was found good but a later
    Verify failed. Running the target does not make such a device done."""
    if stored.get("verify_status") == "completed":
        return False
    return before_state is not None or stored.get("activate_status") not in (None, "", "pending")


def _package_cut_off(stored: dict, before_state: dict | None) -> bool:
    """Whether the last Activate was cut off: Plexus restarted, or the run was cancelled."""
    status = stored.get("activate_status")
    return status == "running" or (status in ("pending", "cancelled") and _package_unjudged(stored, before_state))


def _package_install_until(package: Driver, stored: dict, before_state: dict | None, options: dict) -> datetime | None:
    """Until when an Activate that was cut off may still be installing on
    the device: no command shows that. None when none was cut off."""
    if not _package_cut_off(stored, before_state):
        return None
    now = datetime.now(UTC)
    try:
        started = datetime.fromisoformat(str(stored.get("started_at")))
    except ValueError:
        started = now  # not known: the whole time
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    members = _members_before(before_state) or 2  # not known: the longer wait
    wait = max(package.upgrade_reboot_wait(members=members), _seconds_option(options, "verify_wait", 0))
    until = min(started, now) + timedelta(seconds=wait)
    return until if until > now else None


_MAY_STILL_INSTALL = "An Activate of this device was cut off and may still be installing"


class _EarlierActivate(NamedTuple):
    """What an earlier Activate left on a device with the package checks."""

    stored: dict  # the campaign's row
    before: dict | None = None  # the state stored before it
    install_until: datetime | None = None  # it may still be installing until then
    started_at: str = ""  # when a cut-off one started


async def _earlier_activate(package: Driver | None, dev: dict, options: dict) -> _EarlierActivate:
    """Read before a phase starts, which overwrites the row. A phase other
    than Activate keeps ``started_at``: the wait for a cut-off install
    counts from it."""
    if package is None:
        return _EarlierActivate(dev)
    stored = await db.get_upgrade_device(dev["id"]) or dev
    before = await db.get_upgrade_before_state(dev["id"])
    return _EarlierActivate(
        stored,
        before,
        _package_install_until(package, stored, before, options),
        str(stored.get("started_at") or "") if _package_cut_off(stored, before) else "",
    )


def _package_rollback_text(package: Driver, model, release, members: int, stored: dict, options: dict) -> str:
    """How to go back to the previous release by hand, for a failure message."""
    copied = False
    if options.get(_COPY_TO_ALTERNATE) and stored.get("prestage_status") == "completed":
        try:
            copied = bool(package.upgrade_alternate_copy_command(model or "", members=members))
        except DriverCapabilityError:
            pass  # Prestage skipped it
    steps = package.upgrade_rollback_advice(model, release, members=members, alternate_copied=copied)
    return f"Plexus sent no rollback. To go back by hand: {'; '.join(steps)}."


async def _package_file_problem(conn, package: Driver, image_path: str, image_name: str, options) -> str:
    """Why the package on the device cannot be installed: it is not there,
    or is not the server's copy."""
    on_device = await _package_md5(conn, package, image_path)
    if on_device is None:
        return f"Image {image_name} not found at {image_path} on the device. Run Transfer first"
    if options.get("skip_md5"):
        return ""
    try:
        local_image = _local_image_path(image_name)
    except HTTPException:
        local_image = None
    if local_image is None:
        return f"Image {image_name} is not stored on the server, so its MD5 cannot be compared"
    if on_device != await asyncio.to_thread(_compute_md5, local_image):
        return "The image on the device does not match the server copy (incomplete or corrupt). Run Transfer again"
    return ""


async def _package_environment_gate(conn, campaign_id, dev_id, ip, device_type, options) -> tuple[str, list[str]]:
    """Power supplies, fans and major alarms before the reload: ``(error,
    problems)``. ``allow_degraded_chassis`` accepts the problems, which are
    then not counted after it either."""
    problems = await _environment_problems(conn, device_type, strict=True)
    if not problems:
        return "", []
    if options.get("allow_degraded_chassis"):
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"Proceeding despite: {'; '.join(problems)} (allow_degraded_chassis set)",
            host=ip,
        )
        return "", problems
    return (
        f"Health check failed: {'; '.join(problems)}. Fix it before activating, or turn on "
        "'Allow a degraded chassis' in the campaign to activate anyway",
        problems,
    )


async def _verify_package_upgrade(
    campaign_id,
    dev,
    stored,
    conn,
    device_type,
    package: Driver,
    ip,
    model,
    running_version,
    before_state,
    options,
    *,
    override_reason: str | None = None,
    user: str = "",
) -> None:
    """Finish an upgrade whose reload was not followed to its end (Plexus
    restarted, the run was cancelled, or a check failed): the device runs
    the target, so its chassis and its state are judged now against the
    state stored before Activate. Never sends an install."""
    dev_id = dev["id"]
    both = ("activate_status", "verify_status")
    replies = await _package_refusal_replies(conn, package)
    members = max(_members_before(before_state), package.upgrade_member_count(replies))
    rollback = _package_rollback_text(package, model, running_version, members, stored, options)
    if before_state is None:
        await _fail_upgrade_device(
            campaign_id,
            dev_id,
            ip,
            f"The device runs the target {running_version}, but its state was not compared: no state was stored "
            f"before Activate. Check the device by hand. {rollback}",
            status_keys=both,
            current_version=running_version,
            state_verdict="unread",
            state_reasons=json.dumps(["No state was stored before Activate to compare against"]),
        )
        return
    await _emit(
        campaign_id,
        dev_id,
        "info",
        f"Already running target version {running_version}; comparing its state with the one before Activate...",
        host=ip,
    )
    accepted: list[str] = []
    modules = None
    if options.get("allow_degraded_chassis"):
        # What is bad now is accepted, as at Activate. A member that is
        # missing or on another release is not, nor is a loss since then.
        _, accepted = await _package_environment_gate(conn, campaign_id, dev_id, ip, device_type, options)
        _, modules = await _module_gate(conn, campaign_id, dev_id, ip, device_type, False, options)
    await _finish_on_target(
        campaign_id,
        dev,
        conn,
        device_type,
        ip,
        options,
        running_version,
        running_version,
        before_state,
        standby="skip",
        baseline_modules=modules,
        wide=members > 1,
        package=_PackageBaseline(package, members, tuple(accepted), rollback),
        override_reason=override_reason,
        user=user,
    )


def _down_window(down_timeout: int, offline_cap: int, reply_wait: int, session_dropped: bool) -> int:
    """Seconds to wait for the switch to go offline. Time already spent
    reading a still-running activate comes off this budget; a session that
    dropped still gets a short window for the port to close.  A stack's wider
    budget is for that reading: the offline wait itself keeps the usual window."""
    return max(min(down_timeout - reply_wait, offline_cap), 60 if session_dropped else 0)


async def _wait_for_reload(
    campaign_id,
    dev_id,
    ip,
    credentials,
    options,
    device_type,
    *,
    verify_wait: int,
    down_window: int,
    in_service: bool = False,
    not_down: str = "",
    advice: str = "",
) -> tuple[bool, Any]:
    """Wait for the switch to go offline and answer SSH again: ``(went_down,
    connection)``. The connection is None when it did not come back in
    ``verify_wait`` seconds; the device is then failed, with ``advice`` added.
    ``in_service``: the install ended without a reload. ``not_down`` fails a
    device that never goes offline with that text; without it, its version
    is checked anyway."""
    check_interval = options.get("check_interval", 30)
    await _emit(
        campaign_id,
        dev_id,
        "info",
        f"Waiting for switch to reboot (up to {verify_wait // 60} minutes)...",
        host=ip,
    )

    # First: wait for switch to go DOWN (confirm reboot started)
    await _emit(campaign_id, dev_id, "info", "Waiting for switch to go offline...", host=ip)
    went_down = not in_service and await _wait_for_down(
        ip, timeout=down_window, check_interval=10, campaign_id=campaign_id, dev_id=dev_id
    )
    if in_service:
        await _emit(campaign_id, dev_id, "info", "The install ended without a reload", host=ip)
    elif went_down:
        await _emit(campaign_id, dev_id, "info", "Switch is offline - reboot in progress", host=ip)
    elif not_down:
        await _fail_upgrade_device(campaign_id, dev_id, ip, not_down)
        return went_down, None
    else:
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            "Switch never went offline - it may not have reloaded. Checking version anyway...",
            host=ip,
        )

    # Then: wait for switch to come BACK online
    try:
        new_conn = await _wait_for_upgraded_switch(
            ip, credentials, options, verify_wait, check_interval, campaign_id, dev_id, device_type=device_type
        )
    except _SignInRefusedError as exc:
        await _fail_upgrade_device(campaign_id, dev_id, ip, str(exc), status_keys=("activate_status", "verify_status"))
        return went_down, None
    if new_conn:
        await _emit(campaign_id, dev_id, "success", "Switch is back online!", host=ip)
        return went_down, new_conn

    # A switch that is slow to answer is usually still booting
    # or upgrading firmware; a power cycle then is what corrupts
    # a supervisor.
    unreachable = (
        f"Switch unreachable after reboot: no SSH within {verify_wait // 60} minutes. Do not power "
        "cycle it - check the console first; it may still be booting or upgrading firmware"
    ) + (f". {advice}" if advice else "")
    await _fail_upgrade_device(campaign_id, dev_id, ip, unreachable, status_keys=("activate_status", "verify_status"))
    return went_down, None


async def _warn_unread(campaign_id, dev_id, ip, before_state: dict) -> None:
    """Name the areas that were not read before Activate."""
    unread = _unread_areas(before_state)
    if unread:
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"Not read before Activate, so not compared afterwards: {', '.join(unread)}",
            host=ip,
        )


async def _store_state_before(campaign_id, dev, conn, device_type, ip) -> dict | None:
    """Store the state before Activate; None when it could not be read (the
    device is then failed, before anything was sent)."""
    dev_id = dev["id"]
    # The state before the change, with the config saved beside it. Without
    # it there is nothing to compare, so the switch is not touched.
    await _emit(campaign_id, dev_id, "info", "Reading the switch state before Activate...", host=ip)
    before, _ = await _take_state_snapshot(campaign_id, dev, conn, device_type, ip, "before")
    if before["status"] == "failed":
        await _fail_upgrade_device(
            campaign_id,
            dev_id,
            ip,
            f"The state before Activate could not be read: {before['error']}. "
            "Activate was NOT sent; nothing was changed on the switch.",
        )
        return None
    before_state = before["state"]
    await _warn_unread(campaign_id, dev_id, ip, before_state)
    await _emit(campaign_id, dev_id, "success", "State before Activate stored", host=ip)
    return before_state


# ── Platforms that boot an image file ───────────────────────────────────────
#
# Classic IOS has no install step: Activate points the boot variable at the
# image and reloads. ``Driver.read_upgrade_state`` marks such a platform.


async def _files_on_flash(conn, driver, paths: list[str]) -> bool:
    """Whether every file is on the device; False when there is none to look for."""
    for path in paths:
        output = await asyncio.to_thread(conn.send_command, driver.upgrade_file_show_command(path), read_timeout=60)
        if not driver.parse_file_size(path, output or ""):
            return False
    return bool(paths)


async def _uncompared_upgrade(dev_id: int, release: str) -> str:
    """Why a device on its target is not finished, or ``""``: this campaign
    began its Activate, and the comparison has neither passed nor been accepted
    with a reason. A device Plexus
    never activated here has nothing to compare."""
    row = await db.get_upgrade_device(dev_id) or {}
    if row.get("state_verdict") == "passed" or row.get("commit_override_reason"):
        return ""
    if not row.get("previous_image") and await db.get_upgrade_before_state(dev_id) is None:
        return ""
    reasons = "; ".join(json.loads(row.get("state_reasons") or "[]")) or "not compared yet"
    return (
        f"Running target {release}, but it has not passed the comparison with the state before Activate "
        f"({reasons}). Run Activate or Verify to compare again (no reload)"
    )


async def _image_file_refusal(
    conn, campaign_id, dev_id, ip, driver, state, image_name, dest_path, options, *, extracted: bool
) -> str:
    """Why the image must not be activated, or ``""``. Read before any change.
    ``extracted``: an interrupted run already unpacked the archive."""
    previous_on_flash = await _files_on_flash(conn, driver, driver.upgrade_member_files(state.running_image, state))
    config = await asyncio.to_thread(conn.send_command, driver.capture_running_config_command(), read_timeout=120)
    refusals = driver.upgrade_image_file_refusals(
        image_name,
        state,
        previous_on_flash=previous_on_flash,
        running_config=config or "",
        issu=bool(options.get("issu")),
    )
    if refusals:
        return "; ".join(refusals)
    if not await _files_on_flash(conn, driver, [f"{dest_path}{image_name}"]):
        return f"Image {image_name} not found on flash. Run Transfer first"
    image_path = _local_image_path(image_name)
    if image_path is None:
        return f"Image {image_name} is not stored on the server, so the copy on flash cannot be checked"
    local_md5 = None
    if options.get("skip_md5"):
        await _emit(
            campaign_id, dev_id, "warn", "MD5 check skipped by campaign options - comparing only the file size", host=ip
        )
    else:
        await _emit(campaign_id, dev_id, "info", "Comparing MD5 with the server copy...", host=ip)
        local_md5 = await asyncio.to_thread(_compute_md5, image_path)
    if not await _image_matches(conn, driver, image_name, dest_path, image_path, local_md5):
        return "Image on flash does not match the server copy. Run Transfer"
    if extracted:
        return ""
    return await _image_file_storage_gate(
        conn, campaign_id, dev_id, ip, driver, state, image_path, image_name, dest_path, True
    )


async def _warn_shared_virtual_ips(campaign_id, dev_id, ip, before_state) -> None:
    """Warn when another device of the campaign, not verified yet, has the same
    HSRP or VRRP address: a pair is upgraded one device at a time."""

    def virtual_ips(state: dict | None) -> set[str]:
        items = ((state or {}).get("fhrp") or {}).get("items") or {}
        return {str(value).split()[-1] for value in items.values() if value}

    own = virtual_ips(before_state)
    if not own:
        return
    for other in await db.get_upgrade_devices(campaign_id):
        if other["id"] == dev_id or other.get("verify_status") == "completed":
            continue
        shared = own & virtual_ips(await db.get_upgrade_before_state(other["id"]))
        if shared:
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"Shares the virtual IP {', '.join(sorted(shared))} with {other['ip_address']}, which is not verified "
                "yet. Activate the two in separate runs and check the first before the second",
                host=ip,
            )


_CLI_ERROR = re.compile(r"^\s*%(?!\s*warning|[A-Z0-9_]+-\d-).*$", re.IGNORECASE | re.MULTILINE)


BOOT_COMMAND_READ_TIMEOUT = 3600


async def _send_boot_commands(conn, campaign_id, dev_id, ip, commands: list[str]) -> None:
    """Send the driver's boot commands, configuration mode included. Raises
    ``RuntimeError`` with the device's text at the first one it rejects."""
    configuring = False
    for command in commands:
        await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
        configuring = configuring or command == "configure terminal"
        # The prompt changes in configuration mode, so it is not the one to wait for.
        prompt = {"expect_string": r"#\s*$"} if configuring else {}
        output = await asyncio.to_thread(
            conn.send_command, command, read_timeout=BOOT_COMMAND_READ_TIMEOUT if not configuring else 60, **prompt
        )
        error = _CLI_ERROR.search(output or "")
        if error:
            if configuring and command != "end":
                await asyncio.to_thread(conn.send_command, "end", read_timeout=60, **prompt)
            raise RuntimeError(f"{command}: {error[0].strip()[:300]}")
        if command == "end":
            configuring = False


async def _set_next_boot(conn, campaign_id, dev_id, ip, driver, commands: list[str]) -> None:
    """``_send_boot_commands``, or on a platform that asks before it changes
    the setting, each command with its question answered by the driver."""
    if not driver.asks_before_install:
        await _send_boot_commands(conn, campaign_id, dev_id, ip, commands)
        return
    for command in commands:
        await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
        outcome, text = await _run_prompted_install(
            conn, campaign_id, dev_id, ip, command, driver.upgrade_activate_failure, driver.upgrade_activate_prompt
        )
        if outcome != "prompt":
            raise RuntimeError(f"{command}: {text.strip()[-300:] or outcome}")


async def _keep_configuration_copy(conn, campaign_id, dev_id, ip, driver) -> str:
    """Copy the saved configuration to a file the old release can boot with,
    where the platform has such a file. Why that failed, or ``""``."""
    if not driver.implements("upgrade_keep_config_command"):
        return ""
    try:
        listing = await asyncio.to_thread(
            conn.send_command, driver.upgrade_config_files_show_command(), read_timeout=60
        )
        command = driver.upgrade_keep_config_command(listing or "")
        await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=SAVE_CONFIG_READ_TIMEOUT) or ""
    except Exception as exc:
        return f"No configuration was kept for the old release: {exc}"
    problem = driver.upgrade_activate_failure(output)
    if not problem and command_rejected(output):
        problem = output.strip()[-200:]
    return f"No configuration was kept for the old release: {command}: {problem}" if problem else ""


async def _restore_previous_boot(
    conn, campaign_id, dev_id, ip, device_type, state, previous_image, previous_boot
) -> str:
    """Put the recorded boot variable back and read it back; what to tell the
    operator."""
    driver = get_driver(device_type)
    try:
        await _send_boot_commands(
            conn,
            campaign_id,
            dev_id,
            ip,
            driver.upgrade_restore_boot_commands(
                previous_image, previous_boot, router=state.kind == "router", stacked=state.stack_size > 1
            ),
        )
        now = await _read_image_file_state(conn, device_type)
        if driver.upgrade_boot_restored(now, previous_image, previous_boot):
            return "The previous boot variable was put back. Run Activate again"
        why = "it does not read back as recorded"
    except Exception as exc:
        why = str(exc)
    return (
        f"The previous boot variable ({previous_boot or previous_image}) could NOT be put back ({why}): "
        "correct it before the device restarts, then run Activate again"
    )


_OPEN_QUESTION = re.compile(r"\[(?:confirm|yes/no[^\]]*)\]:?\s*$", re.IGNORECASE)


async def _send_reload(conn, campaign_id, dev_id, ip, driver) -> str:
    """Send the reload and answer only its own confirmation. Why it was not
    sent, or ``""``; a session that closes is the reload starting."""
    command = driver.upgrade_reload_command()
    await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
    try:
        output = await asyncio.to_thread(
            conn.send_command,
            command,
            expect_string=r"\[confirm\]|\[yes/no[^\]]*\]|\(y/n\)\s*$|#\s*$",
            read_timeout=60,
        )
    except Exception as exc:
        if driver.upgrade_reload_confirms and _is_read_timeout(exc) and await _session_alive(conn):
            return "it did not ask to confirm the reload"
        return ""
    reply = driver.upgrade_reload_reply(output)
    if reply is None and not driver.upgrade_reload_confirms and not _OPEN_QUESTION.search(output or ""):
        return driver.upgrade_activate_failure(output)
    if reply is None:
        return f"its reply is not the reload confirmation: {(output or '').strip()[-300:] or 'empty'}"
    try:
        await asyncio.to_thread(conn.write_channel, reply)
    except Exception as exc:
        LOGGER.debug("session closed on the reload confirmation on %s: %s", ip, exc)
    return ""


async def _emit_rollback_steps(campaign_id, dev_id, ip, driver, state, previous_image: str) -> None:
    """The way back for the operator: Plexus does not roll back by itself.
    ``state`` is what a classic IOS device reported, None elsewhere."""
    router, stacked = (state.kind == "router", state.stack_size > 1) if state else (False, False)
    steps = driver.upgrade_rollback_steps(previous_image, router=router, stacked=stacked)
    await _emit(campaign_id, dev_id, "warn", "Plexus does not roll back by itself. To go back by hand:", host=ip)
    for number, step in enumerate(steps, 1):
        await _emit(campaign_id, dev_id, "warn", f"{number}. {step}", host=ip)


async def _verify_image_file(
    campaign_id, dev, conn, device_type, path, options, *, stack_before=None, went_down=True, stack_wait=0
) -> None:
    """Judge a device after its restart, and again on Verify or an Activate
    that finds the target running: the release and the file it booted, every
    stack member, the boot variable, then the state against the one stored
    before Activate. Reads only. Nothing else marks such a device verified."""
    ip, dev_id = dev["ip_address"], dev["id"]
    driver = get_driver(device_type)
    state = await _read_image_file_state(conn, device_type)
    row = await db.get_upgrade_device(dev_id) or dev
    previous_image = row.get("previous_image") or ""
    before_state = await db.get_upgrade_before_state(dev_id)
    started = bool(previous_image or before_state)
    # Verify on a device no Activate ran on: that step did not fail. During
    # Activate the status is "running", and a "completed" one is cleared.
    activated = started or (row.get("activate_status") or "pending") not in ("pending", "cancelled")

    async def fail(message: str, **fields) -> None:
        await _fail_upgrade_device(
            campaign_id,
            dev_id,
            ip,
            message,
            status_keys=("activate_status", "verify_status") if activated else ("verify_status",),
            current_version=state.release,
            **fields,
        )
        if previous_image:
            await _emit_rollback_steps(campaign_id, dev_id, ip, driver, state, previous_image)

    problem = driver.upgrade_run_problem(path, state)
    if not driver.upgrade_on_target(os.path.basename(path.replace(":", "/")), state):
        if previous_image and driver.upgrade_record_holds(previous_image, state):
            what = "The switch booted the previous release" if went_down else "The device did not reload"
            boots = ", ".join(f"{e['scope']} {e['boot'] or 'not set'}" for e in state.boot.get("entries") or [])
            problem = f"{what}. {problem}. Boot variable: {boots or 'not read'}"
        # A verdict of an earlier restart says nothing about the next one.
        await fail(problem, state_verdict="", state_reasons="[]")
        return
    if not started:
        if state.stack_size > 1 and state.stack_problem:
            await fail(f"Running {state.release}, but {state.stack_problem}")
            return
        await _emit(campaign_id, dev_id, "success", f"Already running target version {state.release}", host=ip)
        await _mark_device_on_target_version(campaign_id, dev_id, state.release)
        return
    if problem:
        await fail(problem)
        return
    await _emit(campaign_id, dev_id, "success", f"Version verified: {state.release}", host=ip)

    outstanding = await _wait_for_chassis_health(
        conn,
        campaign_id,
        dev_id,
        ip,
        device_type,
        expected_version=None,
        standby="skip",
        baseline_modules=None,
        baseline_stack=stack_before or dict.fromkeys(state.members, "Ready"),
        max_wait=stack_wait,
    )
    # The boot variable of a member is only listed once it has joined.
    state = await _read_image_file_state(conn, device_type)
    problem = "; ".join(outstanding) or state.stack_problem or driver.upgrade_boot_problem(path, state)
    if problem:
        await fail(f"Running {state.release}, but the device is not healthy: {problem}")
        return
    if row.get("state_verdict") == "passed":
        await _mark_committed(campaign_id, dev_id, ip, state.release, "verified")
        return
    if before_state is None:
        reason = "No state was stored before Activate to compare against"
        await fail(reason, state_verdict="unread", state_reasons=json.dumps([reason]))
        return
    if not await _finish_on_target(
        campaign_id,
        dev,
        conn,
        device_type,
        ip,
        options,
        state.release,
        state.release,
        before_state,
        standby="skip",
    ):
        if previous_image:
            await _emit_rollback_steps(campaign_id, dev_id, ip, driver, state, previous_image)


async def _activate_image_file(campaign_id, dev, credentials, conn, device_type, state, image_name, options) -> None:
    """Activate by boot variable: the gates, the state before, the recorded
    way back, the boot variable read back, the reload, then
    ``_verify_image_file``. What an interrupted run left is read from the
    device first (``upgrade_resume_step``)."""
    ip, dev_id = dev["ip_address"], dev["id"]
    dest_path = _image_filesystem(options, device_type)
    driver = get_driver(device_type)
    path = f"{dest_path}{image_name}"
    router, stacked = state.kind == "router", state.stack_size > 1
    await _record_detected(dev_id, state.model, state.release, state)
    # The row as it is now: a scheduled run holds the one of its planning.
    row = await db.get_upgrade_device(dev_id) or dev
    previous_image, previous_boot = row.get("previous_image") or "", row.get("previous_boot") or ""
    if not driver.upgrade_record_holds(previous_image, state):
        previous_image = previous_boot = ""  # of another upgrade

    step = driver.upgrade_resume_step(
        path,
        state,
        previous_image=previous_image,
        previous_boot=previous_boot,
        boot_files_present=await _files_on_flash(conn, driver, driver.upgrade_boot_files(state)),
    )
    if step == "compare":
        await _emit(campaign_id, dev_id, "info", f"Running {state.release} already - nothing to reload", host=ip)
        await _verify_image_file(
            campaign_id,
            dev,
            conn,
            device_type,
            path,
            options,
            stack_wait=_seconds_option(options, "chassis_health_wait", CHASSIS_HEALTH_WAIT),
        )
        return
    if step == "restore":
        told = await _restore_previous_boot(
            conn, campaign_id, dev_id, ip, device_type, state, previous_image, previous_boot
        )
        await _fail_upgrade_device(
            campaign_id,
            dev_id,
            ip,
            f"The boot variable is neither the new image nor the recorded one; nothing was reloaded. {told}",
        )
        return
    resumed = step == "reload"
    if resumed:
        await _emit(
            campaign_id,
            dev_id,
            "info",
            "An earlier Activate stopped before the reload; its boot variable is in place. Repeating the checks...",
            host=ip,
        )

    refusal = await _image_file_refusal(
        conn, campaign_id, dev_id, ip, driver, state, image_name, dest_path, options, extracted=resumed
    )
    if refusal:
        left = " The boot variable still names the new image, so any restart would boot it" if resumed else ""
        await _fail_upgrade_device(campaign_id, dev_id, ip, f"Activate was NOT sent: {refusal}.{left}")
        return

    before_state = await db.get_upgrade_before_state(dev_id) if resumed else None
    if before_state is None:
        before_state = await _store_state_before(campaign_id, dev, conn, device_type, ip)
        if before_state is None:
            return
    await _warn_shared_virtual_ips(campaign_id, dev_id, ip, before_state)

    if not previous_image:
        previous_image, previous_boot = state.running_image, state.previous_boot
        if previous_boot and not driver.upgrade_record_holds(previous_boot.split(";")[0], state):
            # Someone chose another image for the next restart.
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"The boot variable was {previous_boot}, not the running image; Activate replaces it",
                host=ip,
            )
    # Before the first change, so that a restart of Plexus cannot lose it. An
    # earlier verdict was of an earlier reload.
    await db.update_upgrade_device(
        dev_id, previous_image=previous_image, previous_boot=previous_boot, state_verdict="", state_reasons="[]"
    )
    await _emit(
        campaign_id, dev_id, "info", f"Way back: {previous_image} (boot variable {previous_boot or 'not set'})", host=ip
    )

    try:
        await _send_boot_commands(
            conn,
            campaign_id,
            dev_id,
            ip,
            driver.save_config_commands()
            if resumed
            else driver.upgrade_boot_commands(path, previous_image=previous_image, router=router, stacked=stacked),
        )
        after = await _read_image_file_state(conn, device_type)
        problem = after.stack_problem or driver.upgrade_boot_problem(path, after)
        if not problem and not await _files_on_flash(conn, driver, driver.upgrade_boot_files(after)):
            problem = "The file the boot variable names is not on flash"
    except Exception as exc:
        problem = str(exc)
    if problem:
        told = await _restore_previous_boot(
            conn, campaign_id, dev_id, ip, device_type, state, previous_image, previous_boot
        )
        await _fail_upgrade_device(
            campaign_id, dev_id, ip, f"The new image was not set to boot: {problem}. Nothing was reloaded. {told}"
        )
        return
    await _emit(campaign_id, dev_id, "success", "The boot variable names the new image and is saved", host=ip)

    down_window = _down_window(*_activate_down_timeouts(False, False, len(state.members)), 0, True)
    verify_wait = _seconds_option(options, "verify_wait", DEFAULT_VERIFY_WAIT)
    reloads = f"all {state.stack_size} stack members reload" if stacked else "the device reloads"
    await _emit(
        campaign_id,
        dev_id,
        "info",
        f"This will trigger a reload: {reloads}. Allowing up to {verify_wait // 60} minutes for SSH to answer again...",
        host=ip,
    )
    await _emit(campaign_id, dev_id, "warn", _DO_NOT_POWER_CYCLE, host=ip)
    unsent = await _send_reload(conn, campaign_id, dev_id, ip, driver)
    if unsent:
        await _fail_upgrade_device(
            campaign_id,
            dev_id,
            ip,
            f"The device was not reloaded: {unsent}. The boot variable names the new image, so any restart boots it. "
            "Run Activate again",
        )
        return
    went_down, new_conn = await _wait_for_reload(
        campaign_id,
        dev_id,
        ip,
        credentials,
        options,
        device_type,
        verify_wait=verify_wait,
        down_window=down_window,
    )
    if new_conn is None:
        await _emit_rollback_steps(campaign_id, dev_id, ip, driver, state, previous_image)
        return
    try:
        await _verify_image_file(
            campaign_id,
            dev,
            new_conn,
            device_type,
            path,
            options,
            stack_before=state.members,
            went_down=went_down,
            stack_wait=_seconds_option(options, "chassis_health_wait", CHASSIS_HEALTH_WAIT),
        )
    finally:
        await _disconnect_quietly(new_conn, ip)


# ── Platforms that name the image in boot-config ────────────────────────────
#
# EOS (docs/superpowers/specs/2026-12-21-upgrade-arista-eos-design.md):
# ``_device_activate`` runs its shared gates, the state before and the checks
# after; only the step from boot-config to the reload is its own. Any stop
# after the first boot command and before the reload puts the previous image
# back, or a later, unrelated reload would boot the new release.

# One boot change per switch at a time: an Activate started right after a
# cancel waits until the cancelled one has put the previous image back.
_boot_change_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def _uninterrupted[T](work: Coroutine[Any, Any, T]) -> tuple[T, bool]:
    """Run ``work`` to its end although this task is cancelled meanwhile:
    ``(its result, whether that happened)``. A command cannot be taken back
    halfway, and nothing else may be sent on its session."""
    task = asyncio.create_task(work)
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
    return task.result(), cancelled


async def _reload_facts(conn, driver: Driver) -> dict[str, str]:
    """The replies ``upgrade_reload_blockers`` and
    ``upgrade_after_reload_problem`` read; a command that fails is left out."""
    outputs = {}
    for command in driver.upgrade_advisory_show_commands():
        try:
            outputs[command] = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
        except Exception as exc:
            LOGGER.info("upgrades: %s failed: %s", command, type(exc).__name__)
    return outputs


async def _boot_image_gate(conn, device_type, image_name) -> str:
    """Why a switch that boots by boot-config must not be reloaded, or ``""``:
    a pair, a chassis, an unreadable boot-config, no room for the copy the
    boot process makes. No campaign option lifts any of it."""
    driver = get_driver(device_type)
    if not driver.implements("upgrade_boot_image_commands"):
        return ""
    blockers = driver.upgrade_reload_blockers(await _reload_facts(conn, driver))
    if blockers:
        return f"{'; '.join(blockers)}. Nothing was changed or reloaded"
    state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    if state is None:
        return f"boot-config could not be read ({note}). Nothing was changed or reloaded"
    try:
        driver.upgrade_named_boot_image(state)
    except DriverInputError as exc:
        return f"{exc}. Nothing was changed or reloaded"

    def no_room(listing: str) -> str:
        size = driver.parse_image_size(listing, image_name)
        if size is None:
            return f"The size of {image_name} on flash could not be read"
        needed = driver.upgrade_storage_needed(size, on_device=True)
        return driver.upgrade_storage_problem({command: listing}, needed)

    command = driver.upgrade_storage_commands()[0]
    return await _read_problem(conn, command, no_room)


async def _boot_image_not_back(conn, device_type, path: str) -> str:
    """What is wrong on a switch that runs the target, or ``""``: its boot
    setting must still name the image, and an MLAG pair must have formed again
    or the stack be whole."""
    driver = get_driver(device_type)
    state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
    if state is None:
        return f"{_boot_setting(driver)} could not be read ({note})"
    if _boots_default_slot(driver):
        # The image is in the slot that runs, wherever ``path`` has it.
        booted = await _booted_slot(conn, driver)
        if not booted:
            return "the booted slot could not be read"
        problem = driver.upgrade_boot_problem(f"{booted}:{path.rpartition(':')[2]}", state)
        return problem or await _slot_stack_problem(conn, driver, before_reload=False)
    return driver.upgrade_boot_problem(path, state) or driver.upgrade_after_reload_problem(
        await _reload_facts(conn, driver)
    )


async def _record_previous_boot(conn, campaign_id, dev_id, ip, driver, path, state, running: str) -> str:
    """Store the image boot-config names, and its checksum, before it is
    changed. Returns that image, or ``""`` when none is known: boot-config
    names the target already and no earlier Activate recorded one."""
    row = await db.get_upgrade_device(dev_id) or {}
    recorded = row.get("previous_image") or ""
    if not driver.upgrade_boot_problem(path, state):
        # An earlier Activate stopped before the reload, or someone set it. The
        # target is never recorded; a record of another upgrade does not count.
        release = driver.upgrade_image_version(os.path.basename(recorded.replace(":", "/")))
        if recorded and release and release != running:
            recorded = ""
            await db.update_upgrade_device(dev_id, previous_image="", previous_boot="", previous_boot_sha512="")
        await _emit(
            campaign_id,
            dev_id,
            "info" if recorded else "warn",
            f"boot-config names the new image already. Previous image: {recorded or 'not recorded'}",
            host=ip,
        )
        return recorded
    previous = driver.upgrade_named_boot_image(state)
    name = previous.rsplit(":", 1)[-1]
    # Kept when this read fails: it is the same file, on the same switch.
    digest = (row.get("previous_boot_sha512") or "") if recorded == previous else ""
    why = ""
    if driver.upgrade_image_version(name) != running:
        digest, why = "", f"the switch runs {running}, not the release in that file's name"
    else:
        try:
            digest = await _device_checksum(conn, driver, name, driver.upgrade_checksum_show_command(previous))
        except Exception as exc:
            why = str(exc)
    if why:
        await _emit(campaign_id, dev_id, "warn", f"The checksum of {previous} was not recorded: {why}", host=ip)
    await db.update_upgrade_device(dev_id, previous_image=previous, previous_boot=previous, previous_boot_sha512=digest)
    await _emit(campaign_id, dev_id, "info", f"Previous image recorded: {previous}", host=ip)
    return previous


async def _put_back_boot_image(campaign_id, dev, credentials, options, device_type, path, previous: str) -> str:
    """Point boot-config at the previous image again, on a session of its own:
    the old one may be lost or stand at a question. What to tell the operator."""
    ip, dev_id = dev["ip_address"], dev["id"]
    driver = get_driver(device_type)
    setting = _boot_setting(driver)
    left = f"{setting} may still name {path}: a reload would boot the new release"
    if not previous:
        return f"{left}. No previous image is recorded: choose one and point {setting} at it"
    commands = driver.upgrade_restore_boot_commands(previous, router=False, stacked=False)
    conn = None
    try:
        conn = await _connect_device(ip, credentials, options, retries=2, device_type=device_type)
        await _set_next_boot(conn, campaign_id, dev_id, ip, driver, commands)
        state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
        if driver.upgrade_boot_restored(state, previous, ""):
            return f"Boot image put back to {previous}"
        why = note or "it does not read back"
    except Exception as exc:
        why = str(exc) or type(exc).__name__
    finally:
        await _disconnect_quietly(conn, ip)
    return f"{left}. Putting {previous} back failed ({why}). To point back: {', '.join(commands)}"


async def _boot_image_and_reload(
    campaign_id,
    dev,
    credentials,
    conn,
    device_type,
    path,
    running: str,
    options,
    *,
    target: str = "",
    members: int = 1,
    running_slot: str = "",
) -> bool:
    """Name the new image in boot-config, read it back, save and reload.
    Returns whether the reload was sent; every other end is recorded.

    On a switch that boots a default slot ``path`` is in that slot and
    ``running_slot`` the one it runs, stored already; the setting is no part of
    the configuration, so nothing is saved after it.

    On a switch with a backup slot ``path`` is the slot with ``target`` on all
    ``members`` units. Nothing is saved after it is selected; its boot code is
    updated before the reload, and once that has begun the slot stays
    selected: another Activate goes on from there."""
    ip, dev_id = dev["ip_address"], dev["id"]
    driver = get_driver(device_type)
    backup_slot = _has_backup_slot(driver)
    default_slot = _boots_default_slot(driver)
    setting = _boot_setting(driver)

    async def cancelled_by_user() -> bool:
        return ((await db.get_upgrade_device(dev_id)) or {}).get("activate_status") == "cancelled"

    async def point_and_save() -> str:
        try:
            if not selected:
                if default_slot:
                    commands = driver.upgrade_boot_image_commands(path).commands
                else:
                    commands = driver.upgrade_boot_commands(path, previous_image=previous, router=False, stacked=False)
                await _set_next_boot(conn, campaign_id, dev_id, ip, driver, commands)
            named, note = await _read_upgrade_show(
                conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars"
            )
            problem = driver.upgrade_boot_problem(path, named)
            if backup_slot and named and not problem:
                problem = driver.upgrade_unit_slot_problem(named, path, target)
                if len(named["units"]) < members:
                    problem = f"{setting} lists {len(named['units'])} of {members} units"
            if problem:
                return f"The new image was not set to boot: {problem}" + (f" ({note})" if note else "")
            await _emit(campaign_id, dev_id, "success", f"{setting} names {path}", host=ip)
            if backup_slot or default_slot:
                return ""
            problem = await _save_running_config(conn, device_type)
            return f"The running configuration was not saved: {problem}" if problem else ""
        except Exception as exc:
            return f"The new image was not set to boot: {str(exc) or type(exc).__name__}"

    async def update_boot_code() -> str:
        command = driver.upgrade_bootcode_command()
        await _emit(
            campaign_id,
            dev_id,
            "cmd",
            f"Executing: {command} (about three minutes; do not power the switch off)",
            host=ip,
        )
        try:
            output = await asyncio.to_thread(
                conn.send_command, command, expect_string=_SLOT_QUESTION, read_timeout=_BOOTCODE_TIMEOUT
            )
        except Exception as exc:
            return f"{command} did not finish: {str(exc) or type(exc).__name__}"
        return driver.parse_bootcode_problem(output or "")

    async def step(work: Coroutine[Any, Any, str]) -> tuple[str, bool, bool]:
        """Run ``work`` to its end: why it failed, whether the user cancelled
        meanwhile, and whether this task was."""
        problem, interrupted = await _uninterrupted(work)
        stopped = interrupted
        if not problem and not interrupted:
            # A cancel during this read must not skip the put back below.
            stopped, interrupted = await _uninterrupted(cancelled_by_user())
            stopped = stopped or interrupted
        return problem, stopped, interrupted

    async def send_reload() -> str:
        if not default_slot:
            return await _send_reload(conn, campaign_id, dev_id, ip, driver)
        command = driver.upgrade_activate_commands(path)[0]
        await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
        outcome, text = await _run_prompted_install(
            conn, campaign_id, dev_id, ip, command, driver.upgrade_activate_failure, driver.upgrade_activate_prompt
        )
        # A session that closed before the question was read may be the reload:
        # the release that answers next decides.
        refused = outcome in ("refused", "failed") and await _session_alive(conn)
        return (text.strip()[-300:] or outcome) if refused else ""

    async def reload() -> str:
        # Asked first: a session that closes on the command is the reload.
        if not await _session_alive(conn):
            return "The session was lost before the reload was sent"
        # Before the send: a restart during it must not advise pointing back.
        await db.update_upgrade_device(dev_id, restart_note="reload_sent")
        refused = await send_reload()
        if not refused:
            return ""
        await db.update_upgrade_device(dev_id, restart_note="")
        return f"The switch did not accept the reload: {refused}"

    lock = _boot_change_locks.setdefault(ip, asyncio.Lock())
    async with lock:
        # Read under the lock: a cancelled run may just have put it back.
        state, note = await _read_upgrade_show(conn, device_type, "upgrade_boot_vars_show_command", "parse_boot_vars")
        if state is None:
            await _fail_upgrade_device(
                campaign_id, dev_id, ip, f"{setting} could not be read ({note}). Nothing was changed or reloaded"
            )
            return False
        # By an Activate that stopped before the reload.
        selected = (backup_slot and state["next"] == path) or (
            default_slot and not driver.upgrade_boot_problem(path, state)
        )
        if backup_slot:
            # The slot that runs, before the first change: the way back.
            previous = state["current"]
            if previous == path:
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, f"The switch runs {path} by now. Nothing was reloaded; run Verify"
                )
                return False
            await db.update_upgrade_device(dev_id, previous_image=previous, previous_boot=previous)
            await _emit(campaign_id, dev_id, "info", f"Previous image recorded: {previous} ({running})", host=ip)
        elif default_slot:
            previous = running_slot
        else:
            previous = await _record_previous_boot(conn, campaign_id, dev_id, ip, driver, path, state, running)
        if await cancelled_by_user():
            return False
        # boot-config changes again: what an earlier restart found is over.
        await db.update_upgrade_device(dev_id, restart_note="")
        problem, stopped, interrupted = await step(point_and_save())
        keeps_selection = False
        if backup_slot and not problem and not stopped:
            keeps_selection = True
            problem, stopped, interrupted = await step(update_boot_code())
        if not problem and not stopped:
            problem, interrupted = await _uninterrupted(reload())
            if not problem:
                if interrupted:
                    await _emit(
                        campaign_id,
                        dev_id,
                        "warn",
                        "Cancelled after the reload was sent: the switch boots the new release. Run Verify when it "
                        "answers",
                        host=ip,
                    )
                    raise asyncio.CancelledError
                return True
        if keeps_selection:
            told = (
                f"{path} is set to boot next, so any restart boots the new release. Run Activate again to go on, or go "
                f"back with: {', '.join(_point_back_commands(driver, previous))}"
            )
        else:
            told, late = await _uninterrupted(
                _put_back_boot_image(campaign_id, dev, credentials, options, device_type, path, previous)
            )
            interrupted = interrupted or late
        message = f"{problem or 'Cancelled before the reload'}. Nothing was reloaded. {told}"
        if interrupted or stopped:
            await db.update_upgrade_device(dev_id, error_message=message)
            await _emit(campaign_id, dev_id, "warn", message, host=ip)
        else:
            await _fail_upgrade_device(campaign_id, dev_id, ip, message)
        if interrupted:
            raise asyncio.CancelledError
        return False


async def _device_activate(campaign_id, dev, credentials, image_map, options, *, confirmed: bool = False):
    """Activate: start the install (IOS-XE: the image was already pre-staged during transfer), wait for the
    reload, verify, compare, commit. ``confirmed``: someone accepted that the vPC pair is not healthy after
    its first switch; it lifts nothing else."""
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)

    # What an earlier Activate left, read before this one overwrites it.
    package = _package_driver(device_type)
    earlier = await _earlier_activate(package, dev, options)
    stored, stored_before, install_until = earlier.stored, earlier.before, earlier.install_until
    started_at = datetime.now(UTC).isoformat()
    if install_until:
        # Kept, so another restart does not lose or extend the wait.
        started_at = earlier.started_at or started_at

    def install_seconds_left() -> float:
        return max((install_until - datetime.now(UTC)).total_seconds(), 0) if install_until else 0

    await _start_device_phase(campaign_id, dev_id, "activate_status", phase="activate", started_at=started_at)
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip}...", host=ip)

    try:
        conn = None
        if install_until:
            # The device may be reloading into the release right now.
            conn = await _wait_for_reboot(
                ip,
                credentials,
                options,
                install_seconds_left(),
                options.get("check_interval", 30),
                campaign_id,
                dev_id,
                device_type=device_type,
            )
        conn = conn or await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await db.update_upgrade_device(
            dev_id, activate_status="failed", phase="failed", error_message=f"Connection failed: {e}"
        )
        await _emit_device_status(
            campaign_id, dev_id, activate_status="failed", error_message=f"Connection failed: {e}"
        )
        await _emit(campaign_id, dev_id, "error", f"Connection failed: {e}", host=ip)
        return

    # The session opened after the reload, closed in ``finally`` below.
    new_conn = None
    try:
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)
        driver = get_driver(device_type)
        dest_path = _image_filesystem(options, device_type)
        issu = bool(options.get("issu"))
        # A platform that reads its own release also commits by itself: its
        # checks refuse what they cannot read.
        own_checks = package is None and driver.implements("upgrade_running_version")
        boots_image = driver.implements("upgrade_boot_image_commands")
        slots = _has_slots(driver)
        slot_gate = _SlotGate("")
        backup_slot = _has_backup_slot(driver)
        backup = _BackupSlotGate("")
        if backup_slot and await _scp_server_left_on(dev_id):
            # A Transfer that was cut off left it on.
            await _turn_scp_server_off(conn, campaign_id, dev_id, ip, credentials, options, device_type)
        # Both record what to boot to go back.
        keeps_previous = boots_image or slots

        # Resolve image name
        target_image = dev.get("target_image", "")
        if not target_image:
            model, _ = await _detect_release(conn, ip, device_type)
            if model:
                target_image = _resolve_image(model, image_map)
                if target_image:
                    await db.update_upgrade_device(dev_id, target_image=target_image)
            if not target_image:
                await db.update_upgrade_device(
                    dev_id, activate_status="failed", phase="failed", error_message="No target image resolved"
                )
                await _emit_device_status(
                    campaign_id, dev_id, activate_status="failed", error_message="No target image resolved"
                )
                await _emit(campaign_id, dev_id, "error", "Cannot determine target image", host=ip)
                return

        image_name = os.path.basename(target_image)

        image_file_state = await _read_image_file_state(conn, device_type)
        if image_file_state is not None:
            cli_err = _validate_cli_inputs(image_name, dest_path)
            if cli_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, cli_err)
                return
            await _activate_image_file(
                campaign_id, dev, credentials, conn, device_type, image_file_state, image_name, options
            )
            return

        # Check if device is already running the target version - skip activate
        expected_version = _image_release(image_name, device_type)
        det_model = running_version = None
        if expected_version or own_checks or package:
            det_model, running_version = await _detect_release(conn, ip, device_type)
            if install_seconds_left() and not _runs_release(running_version, expected_version, device_type):
                # The earlier install may still be running: send nothing
                # until it has had its time, then look again.
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    "An earlier Activate of this device was cut off and may still be installing. "
                    f"Waiting {math.ceil(install_seconds_left() / 60)} minutes before anything is sent...",
                    host=ip,
                )
                await _disconnect_quietly(conn, ip)
                await asyncio.sleep(install_seconds_left())
                conn = await _connect_device(
                    ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
                )
                det_model, running_version = await _detect_release(conn, ip, device_type)
            if det_model:
                await db.update_upgrade_device(dev_id, model=det_model, current_version=running_version or "")
            on_target, _ = await _runs_image(conn, image_name, running_version, expected_version, device_type)
            if own_checks and on_target:
                # A restart of Plexus during the reload, or a rerun: nothing
                # is installed, and only the comparison verifies it.
                await _emit(campaign_id, dev_id, "info", f"Already running target version {running_version}", host=ip)
                await _finish_on_target(
                    campaign_id,
                    dev,
                    conn,
                    device_type,
                    ip,
                    options,
                    running_version,
                    expected_version,
                    await db.get_upgrade_before_state(dev_id),
                    standby="if_redundant",
                    recheck="activate",
                )
                return
            if running_version and on_target:
                if package and _package_unverified(stored, stored_before):
                    await _verify_package_upgrade(
                        campaign_id,
                        dev,
                        stored,
                        conn,
                        device_type,
                        package,
                        ip,
                        det_model,
                        running_version,
                        stored_before,
                        options,
                    )
                    return
                # Running the target is not enough when it was never
                # committed. Nothing here compared its state (an activate
                # cut off, cancelled or failed after the reload, or one run
                # outside Plexus), so it waits for Commit. So does a switch
                # whose install state could not be read, unless it booted
                # in BUNDLE mode, which has nothing to commit.
                state, note = await _read_install_state(conn, device_type)
                why = ""
                if state and any(_same_release(v, expected_version) for v in state.get("uncommitted") or []):
                    why = "The switch already runs the target uncommitted; the state was not compared."
                elif note and await _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type) is None:
                    why = (
                        f"The switch already runs the target, but its install state could not be read ({note}), "
                        "so it may be uncommitted."
                    )
                if why:
                    await _hold_for_commit(
                        campaign_id,
                        dev_id,
                        ip,
                        conn,
                        device_type,
                        running_version,
                        verdict="unread",
                        reasons=[why],
                        why=why,
                    )
                    return
                await _emit(
                    campaign_id,
                    dev_id,
                    "success",
                    f"Already running target version {running_version} - skipping activate",
                    host=ip,
                )
                await _mark_device_on_target_version(campaign_id, dev_id, running_version)
                return

        # What the platform refuses whatever the campaign's options.
        members = 1
        if package:
            gate = await _package_gate(
                conn, package, device_type, image_name, dest_path, det_model, running_version, options
            )
            if gate.problem:
                await _fail_upgrade_device(campaign_id, dev_id, ip, gate.problem)
                return
            members = gate.members

        # Validate inputs before using in device CLI commands (the gate
        # above checked a package's)
        cli_err = None if package else _validate_cli_inputs(image_name, dest_path)
        if cli_err:
            await db.update_upgrade_device(dev_id, activate_status="failed", phase="failed", error_message=cli_err)
            await _emit_device_status(campaign_id, dev_id, activate_status="failed", error_message=cli_err)
            await _emit(campaign_id, dev_id, "error", cli_err, host=ip)
            return

        refusal = _image_refusal(
            image_name, dest_path, det_model or dev.get("model"), running_version, device_type, issu=issu
        )
        if own_checks and not running_version:
            refusal = f"show version does not show a {driver.display_name} release, so the device is not upgraded"
        if refusal:
            await _fail_upgrade_device(campaign_id, dev_id, ip, refusal)
            return

        # Verify image exists on flash
        if package:
            file_err = await _package_file_problem(conn, package, f"{dest_path}{image_name}", image_name, options)
            if file_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, file_err)
                return
        elif slots:
            slot_gate = await _slot_gate(
                conn, campaign_id, dev_id, ip, device_type, image_name, running_version or "", options
            )
            if slot_gate.problem:
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, f"{slot_gate.problem}. Nothing was changed or reloaded"
                )
                return
            dest_path = f"{slot_gate.path.partition(':')[0]}:"
        elif backup_slot:
            backup = await _activate_slot_gate(
                conn, campaign_id, dev_id, ip, driver, image_name, det_model, running_version, options
            )
            if backup.problem:
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, f"{backup.problem}. Nothing was changed or reloaded"
                )
                return
        elif not await asyncio.to_thread(_check_image_exists, conn, image_name, dest_path):
            await db.update_upgrade_device(
                dev_id, activate_status="failed", phase="failed", error_message=f"Image {image_name} not found on flash"
            )
            await _emit_device_status(
                campaign_id, dev_id, activate_status="failed", error_message=f"Image {image_name} not found on flash"
            )
            await _emit(campaign_id, dev_id, "error", f"Image {image_name} not on flash. Run transfer first.", host=ip)
            return

        full_path = backup.slot or f"{dest_path}{image_name}"
        await _emit(campaign_id, dev_id, "info", f"Image verified on flash: {full_path}", host=ip)

        # Redundancy gate.  On a dual-sup chassis / SVL pair the standby
        # must be STANDBY HOT before any activate: install-mode syncs
        # packages to the standby, and activating with a cold/absent
        # standby leaves the chassis one failure away from a hard down
        # (or, for ISSU, simply fails mid-way).  ISSU additionally
        # requires SSO and a driver that implements the in-service
        # verb - refuse rather than silently fall back to a disruptive
        # reload the operator didn't ask for.
        if issu and not driver.upgrade_supports_issu():
            msg = f"ISSU not supported on {device_type}; disable the ISSU option or use a full reload"
            await db.update_upgrade_device(dev_id, activate_status="failed", phase="failed", error_message=msg)
            await _emit_device_status(campaign_id, dev_id, activate_status="failed", error_message=msg)
            await _emit(campaign_id, dev_id, "error", msg, host=ip)
            return
        boot_err = await _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type)
        if not boot_err and not backup_slot:  # its own gate read the slots
            boot_err = await _boot_vars_gate(conn, campaign_id, dev_id, ip, device_type)
        if not boot_err and not backup_slot and not slots:
            boot_err = await _boot_image_gate(conn, device_type, image_name)
        if not boot_err:
            boot_err = await _own_checks_before_activate(
                conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options
            )
        if boot_err:
            await _fail_upgrade_device(campaign_id, dev_id, ip, boot_err)
            return
        red_err, red = await _redundancy_gate(conn, campaign_id, dev_id, ip, device_type, issu, options)
        chassis_redundant = bool(red and red.get("redundant"))
        if red_err:
            await _fail_upgrade_device(campaign_id, dev_id, ip, red_err)
            return
        # Modules: refuse a chassis with a line card or supervisor already
        # down, and keep the reading as the baseline the post-reload wait
        # compares against.  The stack table is kept for the same reason.
        module_err, baseline_modules = await _module_gate(conn, campaign_id, dev_id, ip, device_type, issu, options)
        if module_err:
            await _fail_upgrade_device(campaign_id, dev_id, ip, module_err)
            return
        chassis_modular = bool(baseline_modules and baseline_modules.get("modular"))
        # The package gate counted the members of its platforms.
        baseline_stack = slot_gate.members if own_checks or package else await _read_stack_members(conn) or {}
        if backup_slot:
            baseline_stack = {f"unit {number}": "Ready" for number in range(1, backup.members + 1)}
            await db.update_upgrade_device(dev_id, stack_members=backup.members)
        baseline_package = None
        if package:
            env_err, env_problems = await _package_environment_gate(conn, campaign_id, dev_id, ip, device_type, options)
            if env_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, env_err)
                return
            rollback = _package_rollback_text(package, det_model, expected_version, members, stored, options)
            baseline_package = _PackageBaseline(package, members, tuple(env_problems), rollback)
        # Install state: an install left open by an earlier upgrade makes
        # the switch refuse the activate, and a target that was never
        # added cannot be activated.  Refuse here, before any reload.
        install_err = await _install_state_gate(
            conn, campaign_id, dev_id, ip, device_type, expected_version, running_version, options
        )
        if install_err:
            await _fail_upgrade_device(campaign_id, dev_id, ip, install_err)
            return

        held_refusal = await _self_commit_gate(
            conn, campaign_id, dev_id, ip, device_type, image_name, det_model, running_version, options
        )
        if held_refusal:
            await _fail_upgrade_device(campaign_id, dev_id, ip, held_refusal)
            return

        # A pair's switches one at a time, then the device's own word on the
        # image once more: the last gates before anything is changed.
        refusal, pair_lacks, peer_upgraded = await _pair_gate(
            conn, campaign_id, dev, ip, device_type, expected_version, confirmed
        )
        if refusal:
            await _fail_upgrade_device(campaign_id, dev_id, ip, refusal)
            return
        if pair_lacks:
            await _hold_second_peer(campaign_id, dev_id, ip, pair_lacks)
            return
        refusal = await _accepted_image_gate(
            conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options, activating=True
        )
        if refusal:
            await _fail_upgrade_device(campaign_id, dev_id, ip, refusal)
            return

        # The state before the change, with the config saved beside it. Without
        # it there is nothing to compare, so the switch is not touched. The
        # second switch of a pair is compared with the state read before the
        # first one was touched.
        # An earlier run's verdict is not this one's.
        # The package checks read the old verdict until the install is sent.
        if not package:
            accepted = {"commit_override_by": "", "commit_override_reason": ""} if _accepts_state(device_type) else {}
            await db.update_upgrade_device(dev_id, state_verdict="", state_reasons="[]", **accepted)
        before_state = await db.get_upgrade_before_state(dev_id) if peer_upgraded else None
        if before_state is not None:
            await _emit(
                campaign_id, dev_id, "info", "Comparing with the state read before its peer was upgraded", host=ip
            )
            await _warn_unread(campaign_id, dev_id, ip, before_state)
        else:
            if peer_upgraded:
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    "No state was read before its vPC peer was upgraded; what that changed is not found",
                    host=ip,
                )
            before_state = await _store_state_before(campaign_id, dev, conn, device_type, ip)
            if before_state is None:
                return
        background = bool(driver.install_reload_window)
        if background:
            await _warn_shared_virtual_ips(campaign_id, dev_id, ip, before_state)
        # Where boot-config is changed, the save comes after that.
        if own_checks and (backup_slot or slots or not boots_image):
            if backup_slot:
                await _emit(
                    campaign_id, dev_id, "info", "Saving the running configuration, unsaved changes included", host=ip
                )
            try:
                save_err = await _save_running_config(conn, device_type)
            except Exception as exc:
                save_err = f"The running configuration was not saved: {exc}"
            save_err = save_err or await _keep_configuration_copy(conn, campaign_id, dev_id, ip, driver)
            if save_err:
                await _fail_upgrade_device(campaign_id, dev_id, ip, f"{save_err}. Activate was NOT sent.")
                return

        # Reboot windows.  ISSU takes far longer to reach the SSH-drop
        # point (the standby has to fully reload before the switchover
        # kills our session) and longer overall, so both windows are
        # widened when the in-service path is used.  ``down_timeout`` also
        # bounds how long a still-running activate is read below.
        # A modular chassis reloads every line card even with one
        # supervisor, so it gets the redundant chassis' windows.  A stack
        # gets more of ``down_timeout`` per member
        # (``_activate_down_timeouts``).
        if issu:
            default_verify_wait = ISSU_VERIFY_WAIT
        elif chassis_redundant or chassis_modular:
            default_verify_wait = REDUNDANT_VERIFY_WAIT
        else:
            default_verify_wait = DEFAULT_VERIFY_WAIT
        down_timeout, offline_cap = _activate_down_timeouts(
            issu, chassis_redundant or chassis_modular, len(baseline_stack)
        )
        if package:
            # The install itself runs inside the reply; its window is as wide.
            default_verify_wait = package.upgrade_reboot_wait(members=members)
            down_timeout = default_verify_wait
        elif slots:
            default_verify_wait = driver.upgrade_reboot_wait(members=len(baseline_stack) or 1)
        if background:
            window = _seconds_option(options, "xr_install_timeout", driver.install_reload_window)
            down_timeout = offline_cap = min(max(window, INSTALL_TIMEOUT_MIN), INSTALL_TIMEOUT_MAX)
        verify_wait = int(options.get("verify_wait", default_verify_wait))
        # A stack with a standby member also reports as redundant, so the
        # stack table is asked before the supervisor wording is used.
        if package:
            chassis_kind = f"all {members} Virtual Chassis members reload" if members > 1 else "the device reloads"
        elif chassis_redundant and chassis_modular:
            chassis_kind = "both supervisors and every line card reload"
        elif chassis_modular:
            chassis_kind = "the supervisor and every line card reload"
        elif len(baseline_stack) > 1:
            chassis_kind = f"all {len(baseline_stack)} stack members reload"
        elif chassis_redundant:
            chassis_kind = "both supervisors reload"
        else:
            chassis_kind = "the switch reloads"

        # Image already pre-staged during transfer (install add), just activate.
        # The driver supplies the platform-specific activate verb(s); for
        # IOS-XE that's a single "install activate prompt-level none" line,
        # but multi-command sequences (e.g. Junos: software-add + reboot)
        # are also supported - they're sent one at a time and the last one
        # is expected to drop the SSH session.
        try:
            choices = {"issu": True} if issu else {}
            if options.get("skip_epld") and driver.implements("upgrade_epld_command"):
                choices["skip_epld"] = True
            if package:
                activate_commands = package.upgrade_activate_commands_from(
                    full_path, running=running_version, model=det_model
                )
            else:
                activate_commands = driver.upgrade_activate_commands(full_path, **choices)
        except DriverCapabilityError as e:
            await db.update_upgrade_device(dev_id, activate_status="failed", phase="failed", error_message=str(e))
            await _emit_device_status(campaign_id, dev_id, activate_status="failed", error_message=str(e))
            await _emit(campaign_id, dev_id, "error", f"Activate not supported on this platform: {e}", host=ip)
            return
        session_dropped = False
        # Seconds spent reading a still-running activate; they count
        # against the same ``down_timeout`` the offline wait uses.
        reply_wait = 0
        ended_in_service = False
        if issu:
            await _emit(
                campaign_id,
                dev_id,
                "info",
                "ISSU: standby reloads first, then switchover, then old active reloads "
                f"(allowing up to {verify_wait // 60} minutes)...",
                host=ip,
            )
        else:
            await _emit(
                campaign_id,
                dev_id,
                "info",
                f"This will trigger a reload: {chassis_kind}. Allowing up to {verify_wait // 60} minutes "
                "for SSH to answer again...",
                host=ip,
            )
        warning = _DO_NOT_POWER_CYCLE_BOOT_IMAGE if keeps_previous else _DO_NOT_POWER_CYCLE
        await _emit(campaign_id, dev_id, "warn", warning, host=ip)
        # The driver that reads the reply of an install nothing is typed at.
        reader = package
        if not reader and driver.implements("upgrade_activate_prompt") and not driver.asks_before_install:
            reader = driver
        reply_failure = reader.upgrade_activate_failure if reader else _install_reply_failure
        if package:
            unchecked = package.upgrade_unvalidated_reason(running_version, expected_version, det_model)
            if unchecked:
                await _emit(campaign_id, dev_id, "warn", unchecked, host=ip)
            await _require_session(conn)
            # From here on the device can end up on the target: an older
            # verdict no longer speaks for it, and an interrupted run counts
            # its wait from now.
            await db.update_upgrade_device(
                dev_id,
                verify_status="pending",
                state_verdict="",
                state_reasons="[]",
                commit_override_by="",
                commit_override_reason="",
                started_at=datetime.now(UTC).isoformat(),
            )
        earlier_request = ""
        if background:
            # The snapshot took a while: someone may have started another one.
            status, earlier_request = await _install_request(conn, driver)
            await _require_session(conn)
            if status == "running":
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, "Another install is running on the router. Activate was NOT sent."
                )
                return
        outcome = ""
        if slots:
            # In one write, before anything that reboots is sent: from here on
            # a switch that runs the target is verified by a comparison only.
            await db.update_upgrade_device(
                dev_id,
                verify_status="pending",
                previous_image=slot_gate.previous,
                state_verdict="",
                state_reasons="[]",
            )
            await _emit(campaign_id, dev_id, "info", f"Previous image recorded: {slot_gate.previous}", host=ip)
            if slot_gate.unsafe:
                refusal = await _permit_unsafe_updates(conn, campaign_id, dev_id, ip, driver)
                if refusal:
                    await _fail_upgrade_device(
                        campaign_id, dev_id, ip, f"The component updates were not allowed: {refusal}. Nothing reloaded"
                    )
                    return
        if boots_image:
            if not await _boot_image_and_reload(
                campaign_id,
                dev,
                credentials,
                conn,
                device_type,
                full_path,
                running_version or "",
                options,
                target=expected_version or "",
                members=backup.members,
                running_slot=slot_gate.previous,
            ):
                return
            session_dropped = True
            activate_commands = []
        for command in activate_commands:
            await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)

            if not package and driver.asks_before_install:
                if await _pair_lock_lost(dev):
                    await _fail_upgrade_device(campaign_id, dev_id, ip, _PAIR_NOT_LOCKED)
                    return
                if dev.get("pair_key"):
                    await db.update_upgrade_device(dev_id, pair_state=PAIR_TOUCHED)
                if driver.implements("upgrade_epld_command"):
                    # What an earlier Upgrade EPLD found was for the old release.
                    await db.update_upgrade_device(dev_id, epld_status="pending", epld_state="{}")
                    await _emit_device_status(campaign_id, dev_id, epld_status="pending")
                outcome, output = await _run_prompted_install(
                    conn,
                    campaign_id,
                    dev_id,
                    ip,
                    command,
                    driver.upgrade_activate_failure,
                    functools.partial(driver.upgrade_activate_prompt, issu=issu),
                )
                if slots and outcome in ("refused", "failed"):
                    left = await _default_slot_note(
                        campaign_id, dev_id, ip, credentials, options, device_type, full_path
                    )
                    await _fail_upgrade_device(
                        campaign_id, dev_id, ip, f"The switch did not accept the reload: {output}. {left}"
                    )
                    return
                if outcome == "refused":
                    untouched = {"pair_state": ""} if dev.get("pair_key") else {}
                    await _fail_upgrade_device(
                        campaign_id, dev_id, ip, f"Activate not started, nothing was changed: {output}", **untouched
                    )
                    return
                if outcome == "failed":
                    message = await _failed_install_message(conn, device_type, output)
                    await _fail_upgrade_device(campaign_id, dev_id, ip, message)
                    return
                await _emit(campaign_id, dev_id, "info", output.strip()[-500:] or "(no more output)", host=ip)
                session_dropped = outcome == "dropped"
                ended_in_service = issu and outcome == "prompt"
                if outcome == "timeout":
                    await _emit(
                        campaign_id,
                        dev_id,
                        "warn",
                        f"The install did not end within {PROMPTED_INSTALL_TIMEOUT // 60} minutes",
                        host=ip,
                    )
                break

            # Read the reply.  A dropped session is the reload starting;
            # a reply (or late output) that says the activate failed
            # fails the device now instead of waiting for a reload that
            # will not come; a prompt timeout with the session still
            # open means the switch is still working on it, so its output
            # is read for up to the rest of ``down_timeout``.
            outcome = "replied"
            try:
                if reader:
                    read_start = time.monotonic()
                    outcome, output = await _send_package_activate(
                        conn, campaign_id, dev_id, ip, reader, command, down_timeout
                    )
                    reply_wait += int(time.monotonic() - read_start)
                else:
                    output = await asyncio.to_thread(
                        conn.send_command,
                        command,
                        read_timeout=ACTIVATE_READ_TIMEOUT,
                    )
            except Exception as e:
                if not (_is_read_timeout(e) and await _session_alive(conn)):
                    session_dropped = True
                    await _emit(
                        campaign_id, dev_id, "info", f"SSH session closed (expected during reload): {e}", host=ip
                    )
                    break
                budget = max(down_timeout - reply_wait, 0)
                await _emit(
                    campaign_id,
                    dev_id,
                    "info",
                    f"The switch has not finished the activate yet (no prompt after {ACTIVATE_READ_TIMEOUT}s, "
                    f"SSH session still open) - reading its output for up to {budget // 60} minutes...",
                    host=ip,
                )
                read_start = time.monotonic()
                outcome, output = await _read_activate_reply(conn, campaign_id, dev_id, ip, budget)
                reply_wait += int(time.monotonic() - read_start)
            failure = reply_failure(output) if outcome in ("replied", "failed") else ""
            if failure:
                await _fail_upgrade_device(campaign_id, dev_id, ip, f"Activate failed on the switch: {failure}")
                return
            if outcome == "question":
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, f"{output}. Nothing was answered and the session was closed"
                )
                return
            if (output or "").strip():
                await _emit(campaign_id, dev_id, "info", output.strip()[-500:], host=ip)
            if outcome == "dropped":
                session_dropped = True
                await _emit(campaign_id, dev_id, "info", "SSH session closed - the switch is reloading", host=ip)
                break
            if outcome == "timeout":
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    "The activate neither finished nor dropped the session within the wait budget",
                    host=ip,
                )
                break

        if background and not session_dropped and outcome != "timeout":
            # The command returned at once and the install runs on: the
            # reload comes when it is ready, or never when it fails.
            await _emit(
                campaign_id,
                dev_id,
                "info",
                f"The router installs by itself; following it for up to {down_timeout // 60} minutes...",
                host=ip,
            )
            watch_start = time.monotonic()
            outcome, text = await _watch_background_install(
                conn, campaign_id, dev_id, ip, driver, earlier_request, down_timeout - reply_wait
            )
            reply_wait += int(time.monotonic() - watch_start)
            session_dropped = outcome == "dropped"
            if outcome == "failed":
                await _log_install_reply(conn, campaign_id, dev_id, ip, "show install log detail")
                await _fail_upgrade_device(
                    campaign_id, dev_id, ip, f"Activate failed on the router: {text}. See 'show install log detail'"
                )
                return
            if outcome == "ended":
                _, now_running = await _detect_release(conn, ip, device_type)
                ended_in_service, _ = await _runs_image(conn, image_name, now_running, expected_version, device_type)
                if not ended_in_service:
                    await _log_install_reply(conn, campaign_id, dev_id, ip, "show install log detail")
                    await _fail_upgrade_device(
                        campaign_id,
                        dev_id,
                        ip,
                        f"The install is no longer running, the router did not reload and it runs "
                        f"{now_running or 'an unknown release'}, not {expected_version}. See 'show install log detail'",
                        current_version=now_running or "",
                    )
                    return

        if session_dropped:
            await _emit(campaign_id, dev_id, "success", "Activate sent - switch is rebooting", host=ip)
        else:
            await _emit(campaign_id, dev_id, "success", "Activate sent - waiting for the switch to reload", host=ip)

        # Wait for the switch to come back, then verify it. Every campaign
        # does: one saved with 'Verify upgrade after reboot' off is verified
        # too, and held before the commit (``_hold_before_commit``).
        down_window = _down_window(down_timeout, offline_cap, reply_wait, session_dropped)
        not_down = ""
        if background:
            not_down = (
                f"The device did not go offline within {down_timeout // 60} minutes. The install may still be "
                "running: check it with 'show install request' before running Activate again"
            )
        if package:
            # A closed session need not be the reload: the install can still
            # be running, for as long as it was given.
            down_window = max(down_timeout - reply_wait, 60) if session_dropped else offline_cap
            if not session_dropped:
                not_down = (
                    f"The install did not end within {down_timeout // 60} minutes and the device did not go offline. "
                    "It may still be running: check the device before running Activate again"
                    if outcome == "timeout"
                    else "The install command ended but the device did not go offline, so it was not upgraded. "
                    "Read its output in the device log and check the device before running Activate again"
                )
        went_down, new_conn = await _wait_for_reload(
            campaign_id,
            dev_id,
            ip,
            credentials,
            options,
            device_type,
            verify_wait=verify_wait,
            down_window=down_window,
            in_service=ended_in_service,
            not_down=not_down,
            advice=f"When it answers, run Verify. {baseline_package.rollback}"
            if baseline_package
            else "When it answers, run Verify"
            if keeps_previous
            else driver.upgrade_no_return_advice(running_version, expected_version),
        )
        # The record this run made; ``dev`` is older.
        previous_image = ((await db.get_upgrade_device(dev_id)) or {}).get("previous_image") if keeps_previous else ""
        if new_conn:
            # Verify version
            if expected_version:
                old_version = running_version
                _, running_version = await _detect_release(new_conn, ip, device_type)
                on_target, label = await _runs_image(
                    new_conn, image_name, running_version, expected_version, device_type
                )
                if on_target:
                    await _emit(
                        campaign_id,
                        dev_id,
                        "success",
                        f"Version verified: {running_version} (expected {expected_version})",
                        host=ip,
                    )

                    # ISSU: we're now on the *new* active while the old
                    # one is still reloading as standby.  ``install
                    # commit`` in that window aborts the ISSU, so hold
                    # until the peer is STANDBY HOT again.
                    commits = bool(_commit_command(device_type))
                    if issu and commits:
                        standby_wait = int(options.get("standby_wait", ISSU_STANDBY_WAIT))
                        await _emit(
                            campaign_id,
                            dev_id,
                            "info",
                            f"ISSU: waiting for former active to return as STANDBY HOT "
                            f"(up to {standby_wait // 60} minutes) before commit...",
                            host=ip,
                        )
                        hot, red_after = await _wait_for_standby_hot(
                            new_conn,
                            campaign_id,
                            dev_id,
                            ip,
                            device_type,
                            standby_wait,
                            ISSU_STANDBY_CHECK_INTERVAL,
                        )
                        if not hot:
                            peer = (red_after or {}).get("peer_state") or "unknown"
                            msg = (
                                f"ISSU standby never reached STANDBY HOT within {standby_wait // 60} min "
                                f"(peer state: {peer}). install commit NOT sent - check the chassis and "
                                "run 'install commit' manually before the ISSU auto-abort timer expires"
                            )
                            await _emit(campaign_id, dev_id, "error", msg, host=ip)
                            await db.update_upgrade_device(
                                dev_id,
                                activate_status="failed",
                                verify_status="failed",
                                phase="failed",
                                current_version=running_version,
                                error_message=msg,
                            )
                            await _emit_device_status(
                                campaign_id,
                                dev_id,
                                activate_status="failed",
                                verify_status="failed",
                                error_message=msg,
                            )
                            return
                        await _emit(campaign_id, dev_id, "success", "Standby is STANDBY HOT - safe to commit", host=ip)

                    # Answering SSH on the new release is not the whole
                    # chassis being back: a standby supervisor or line
                    # card can still be booting, upgrading firmware or
                    # failed.  Commit only once everything that was up
                    # before the reload is up again on the target.
                    needs_standby = bool(red and red.get("standby_hot")) and not (issu and commits)
                    if not await _finish_on_target(
                        campaign_id,
                        dev,
                        new_conn,
                        device_type,
                        ip,
                        options,
                        running_version,
                        expected_version,
                        before_state,
                        standby="required" if needs_standby else "skip",
                        baseline_modules=baseline_modules,
                        baseline_stack=baseline_stack,
                        wide=members > 1
                        if package
                        else chassis_redundant
                        or chassis_modular
                        or bool((slots or backup_slot) and len(baseline_stack) > 1),
                        package=baseline_package,
                    ):
                        return
                else:
                    # Say why: the install state and the last install
                    # operation, read from the switch (IOS-XE).
                    diagnosis = await _install_diagnosis(
                        new_conn, device_type, expected_version, running_version, reloaded=went_down
                    )
                    if package:
                        diagnosis = (
                            "The device came back on the release it ran before. Read its output in the device log "
                            "and check that no install is still running before Activate is run again"
                            if running_version and running_version == old_version
                            else "Check the device (every Virtual Chassis member) before anything else is installed"
                        )
                    await _log_install_reply(
                        new_conn, campaign_id, dev_id, ip, driver.upgrade_install_history_show_command()
                    )
                    if keeps_previous:
                        back = "The switch came back on the release it ran before"
                        if not went_down:
                            setting = _boot_setting(driver)
                            back = f"The switch did not reload. {setting} names {full_path}, so any reload boots it"
                            if slots:
                                back = f"The switch did not reload. Any reload may boot {full_path}"
                        diagnosis = back if running_version == old_version else "Check the switch"
                        if _boots_default_slot(driver):
                            booted = await _booted_slot(new_conn, driver)
                            diagnosis += f". It runs from the {booted or 'unknown'} slot"
                        if previous_image:
                            diagnosis += f". Previous image: {_previous_image_text(driver, previous_image)}"
                    suffix = f". {diagnosis}" if diagnosis else ""
                    if _runs_release(running_version, expected_version, device_type):
                        suffix = f", not{_wrong_label(label)}{suffix}"
                    await _emit(
                        campaign_id,
                        dev_id,
                        "error",
                        f"Version mismatch! Running: {running_version}, Expected: {expected_version}{suffix}",
                        host=ip,
                    )
                    await db.update_upgrade_device(
                        dev_id,
                        activate_status="failed",
                        verify_status="failed",
                        phase="failed",
                        current_version=running_version or "",
                        error_message=f"Version mismatch: {running_version}{suffix}",
                    )
                    await _emit_device_status(
                        campaign_id,
                        dev_id,
                        activate_status="failed",
                        verify_status="failed",
                        error_message=f"Version mismatch: {running_version}{suffix}",
                    )
                    if previous_image:
                        await _emit_rollback_steps(campaign_id, dev_id, ip, driver, None, previous_image)
                    return

        else:
            if previous_image:
                await _emit_rollback_steps(campaign_id, dev_id, ip, driver, None, previous_image)
            return

        await db.update_upgrade_device(
            dev_id, activate_status="completed", phase="completed", completed_at=datetime.now(UTC).isoformat()
        )
        await _emit_device_status(campaign_id, dev_id, activate_status="completed")
        await _emit(campaign_id, dev_id, "success", "Activate phase complete", host=ip)

    except Exception as e:
        await db.update_upgrade_device(dev_id, activate_status="failed", phase="failed", error_message=str(e))
        await _emit_device_status(campaign_id, dev_id, activate_status="failed", error_message=str(e))
        await _emit(campaign_id, dev_id, "error", f"Activate failed: {e}", host=ip)
    finally:
        try:
            await asyncio.to_thread(conn.disconnect)
        except Exception as exc:
            LOGGER.debug("Disconnect failed for %s: %s", ip, exc)
        await _disconnect_quietly(new_conn, ip)


# ── COMMIT ──────────────────────────────────────────────────────────────────


async def _device_commit(campaign_id, dev, credentials, options, *, override_reason=None, user=""):
    """Commit a device Activate held (Hold before commit, or a failed state
    comparison), after checking on a fresh session, before anything is sent:

    * an install is still open (no: the timer rolled the switch back, or
      someone committed it on the switch; Plexus reads which);
    * the switch runs the target and only that release is open;
    * the chassis is healthy now (one read, ``allow_degraded_chassis``
      applies);
    * a fresh ``after`` state matches the one stored before Activate.

    Only the state comparison is lifted by ``override_reason`` (audited,
    stored on the device, logged as a ``warn`` event); the other checks
    protect the switch itself. ``commit_devices`` moved the device to
    ``committing``; a refusal puts it back to ``awaiting_commit``.

    A vPC pair's second switch that waits has nothing to commit: Commit of it
    is the go-ahead for its upgrade (``_upgrade_confirmed_peer``)."""
    if dev.get("pair_state") == PAIR_WAITING:
        await _upgrade_confirmed_peer(campaign_id, dev, credentials, options, override_reason or "", user)
        return
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)
    image_name = os.path.basename(dev.get("target_image") or "")
    expected_version = _image_release(image_name, device_type)

    async def refuse(message: str) -> None:
        await db.update_upgrade_device(dev_id, phase="awaiting_commit", verify_status="pending", error_message=message)
        await _emit_device_status(campaign_id, dev_id, verify_status="pending", error_message=message)
        await _emit(campaign_id, dev_id, "error", f"Commit not sent: {message}", host=ip)

    await _start_device_phase(campaign_id, dev_id, "verify_status")
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip} to commit...", host=ip)
    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await refuse(f"Connection failed: {e}")
        return
    try:
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)
        _, running_version = await _detect_release(conn, ip, device_type)
        on_target, label = await _runs_image(conn, image_name, running_version, expected_version, device_type)
        if await _read_install_status(conn, device_type) == "running":
            await refuse("An install is running on the device; wait for it to end")
            return
        state, note = await _read_install_state(conn, device_type)
        if state is None:
            await refuse(f"The install state could not be read ({note or 'not reported by this platform'})")
            return
        # Committed already, by the device itself or by someone on it. Where
        # that can happen by itself, the comparison below still decides.
        committed = (
            on_target
            and get_driver(device_type).implements("upgrade_self_commit")
            and _release_committed(state, running_version)
        )
        if not _install_pending(state) and not committed:
            if on_target and any(_same_release(v, expected_version) for v in state.get("committed") or []):
                await _emit(
                    campaign_id, dev_id, "warn", "Nothing to commit: the target was committed outside Plexus", host=ip
                )
                await _mark_committed(campaign_id, dev_id, ip, running_version, "committed outside Plexus")
                return
            await _fail_upgrade_device(
                campaign_id,
                dev_id,
                ip,
                "Nothing to commit: the switch already rolled back or was committed outside Plexus (running "
                f"{running_version or 'an unknown version'}; {_install_state_summary(state, running_version, expected_version)})",
                status_keys=("activate_status", "verify_status"),
                current_version=running_version or "",
                commit_deadline=None,
            )
            return
        if not on_target:
            await _fail_upgrade_device(
                campaign_id,
                dev_id,
                ip,
                f"The switch runs {running_version or 'an unknown version'}, not the target {expected_version}"
                f"{_wrong_label(label) if label else ''} "
                f"({_install_state_summary(state, running_version, expected_version)}); nothing was committed",
                status_keys=("activate_status", "verify_status"),
                current_version=running_version or "",
            )
            return
        if not committed and not _can_commit_pending(state, running_version):
            await refuse(
                f"Something other than the running release is open on the switch ({_install_state_text(state)}). "
                "Close it on the switch first"
            )
            return

        problems, _, _ = await _chassis_outstanding(
            conn, device_type, expected_version=expected_version, standby="if_redundant"
        )
        if problems and options.get("allow_degraded_chassis"):
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"Proceeding despite: {'; '.join(problems)} (allow_degraded_chassis set)",
                host=ip,
            )
        elif problems:
            await refuse(f"Chassis not healthy: {'; '.join(problems)}")
            return

        before_state = await db.get_upgrade_before_state(dev_id)
        if before_state is None:
            verdict = "unread"
            reasons = ["No state was stored before Activate to compare against"]
        else:
            verdict, reasons = await _judge_state_at_commit(
                campaign_id, dev, conn, device_type, ip, before_state, options
            )
        await db.update_upgrade_device(dev_id, state_verdict=verdict, state_reasons=json.dumps(reasons))
        if reasons:
            if not override_reason:
                await refuse(
                    f"The state differs from the state before Activate: {'; '.join(reasons)}. "
                    "Commit with a reason to commit anyway"
                )
                return
            await _audit(
                "upgrades",
                "upgrade_commit_override",
                user=user,
                detail=f"campaign {campaign_id} device {ip}: {override_reason}; failed: {'; '.join(reasons)}"[:2000],
            )
            await db.update_upgrade_device(dev_id, commit_override_by=user, commit_override_reason=override_reason)
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                f"Committed over a failed state comparison by {user}: {override_reason}",
                host=ip,
            )
        else:
            await _emit(campaign_id, dev_id, "success", "State matches the snapshot before Activate", host=ip)

        if committed:
            await _emit(
                campaign_id, dev_id, "warn", "Nothing to commit: the target was committed outside Plexus", host=ip
            )
            await _mark_committed(campaign_id, dev_id, ip, running_version, "committed outside Plexus")
            return
        commit_err, running_version = await _commit_and_confirm(
            conn, campaign_id, dev_id, ip, device_type, expected_version, running_version
        )
        if commit_err:
            await _fail_upgrade_device(
                campaign_id,
                dev_id,
                ip,
                commit_err,
                status_keys=("activate_status", "verify_status"),
                current_version=running_version or "",
            )
            return
        if not reasons:
            await _audit("upgrades", "upgrade_commit", user=user, detail=f"campaign {campaign_id} device {ip}")
        await _mark_committed(campaign_id, dev_id, ip, running_version)
    except Exception as e:
        # Whether the commit went out is not known: wait again; the next
        # Commit reads the switch first.
        LOGGER.warning("upgrade commit: device %s stopped: %s", dev_id, type(e).__name__, exc_info=True)
        await refuse(f"Commit stopped: {e}")
    finally:
        await _disconnect_quietly(conn, ip)


async def _upgrade_confirmed_peer(campaign_id, dev, credentials, options, reason: str, user: str) -> None:
    """Upgrade a vPC pair's second switch although the pair is not healthy
    after the first: who said so and why is recorded before anything is sent.
    Every other gate of Activate still applies."""
    dev_id, ip = dev["id"], dev["ip_address"]
    lacks = "; ".join(json.loads(dev.get("state_reasons") or "[]"))
    await _audit(
        "upgrades",
        "upgrade_pair_override",
        user=user,
        detail=f"campaign {campaign_id} device {ip}: {reason}; vPC pair not healthy: {lacks}"[:2000],
    )
    await db.update_upgrade_device(dev_id, commit_override_by=user, commit_override_reason=reason)
    await _emit(campaign_id, dev_id, "warn", f"Upgrade of the second vPC peer confirmed by {user}: {reason}", host=ip)
    await _device_activate(campaign_id, dev, credentials, [], options, confirmed=True)
    # The phase Commit answers for reads the verify column.
    row = await db.get_upgrade_device(dev_id) or {}
    if row.get("activate_status") == "failed" and row.get("verify_status") != "failed":
        await db.update_upgrade_device(dev_id, verify_status="failed")
        await _emit_device_status(campaign_id, dev_id, verify_status="failed")


# ── VERIFY ──────────────────────────────────────────────────────────────────


async def _device_verify(campaign_id, dev, credentials, image_map, options, *, override_reason=None, user=""):
    """Verify: connect to switch and check running version against target image."""
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)
    package = _package_driver(device_type)
    # What Activate left, read before this run overwrites it.
    earlier = await _earlier_activate(package, dev, options)
    stored, stored_before = earlier.stored, earlier.before

    await _start_device_phase(campaign_id, dev_id, "verify_status", phase="verify")
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip}...", host=ip)

    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await db.update_upgrade_device(
            dev_id, verify_status="failed", phase="failed", error_message=f"Connection failed: {e}"
        )
        await _emit_device_status(campaign_id, dev_id, verify_status="failed", error_message=f"Connection failed: {e}")
        await _emit(campaign_id, dev_id, "error", f"Connection failed: {e}", host=ip)
        return

    try:
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)

        # Detect current running version
        state = await _read_image_file_state(conn, device_type)
        model, running_version = (state.model, state.release) if state else await _detect_release(conn, ip, device_type)
        keep = _has_backup_slot(get_driver(device_type))
        await _record_detected(dev_id, model, running_version, state, keep_members=keep)

        if not running_version:
            await db.update_upgrade_device(
                dev_id, verify_status="failed", phase="failed", error_message="Could not detect running version"
            )
            await _emit_device_status(
                campaign_id, dev_id, verify_status="failed", error_message="Could not detect running version"
            )
            await _emit(campaign_id, dev_id, "error", "Could not detect running version", host=ip)
            return

        await _emit(campaign_id, dev_id, "info", f"Running version: {running_version}", host=ip)

        # Resolve expected version from target image
        target_image = dev.get("target_image", "")
        if not target_image and model:
            image_map_items = (
                image_map
                if isinstance(image_map, list)
                else sorted(image_map.items(), key=lambda x: len(x[0]), reverse=True)
            )
            target_image = _resolve_image(model, image_map_items)
            if target_image:
                await db.update_upgrade_device(dev_id, target_image=target_image)

        if not target_image:
            await db.update_upgrade_device(
                dev_id, verify_status="failed", phase="failed", error_message="No target image to verify against"
            )
            await _emit_device_status(
                campaign_id, dev_id, verify_status="failed", error_message="No target image to verify against"
            )
            await _emit(campaign_id, dev_id, "error", "No target image to verify against", host=ip)
            return

        image_name = os.path.basename(target_image)
        if state is not None:
            path = f"{_image_filesystem(options, device_type)}{image_name}"
            await _verify_image_file(campaign_id, dev, conn, device_type, path, options)
            return
        expected_version = _image_release(image_name, device_type)

        if not expected_version:
            await db.update_upgrade_device(
                dev_id,
                verify_status="failed",
                phase="failed",
                error_message=f"Cannot extract version from {image_name}",
            )
            await _emit_device_status(
                campaign_id, dev_id, verify_status="failed", error_message=f"Cannot extract version from {image_name}"
            )
            await _emit(campaign_id, dev_id, "error", f"Cannot extract version from image name: {image_name}", host=ip)
            return

        await _emit(campaign_id, dev_id, "info", f"Expected version: {expected_version}", host=ip)

        # Compare versions
        on_target, label = await _runs_image(conn, image_name, running_version, expected_version, device_type)
        if label:
            await _emit(campaign_id, dev_id, "info", f"Running label: {label}", host=ip)
        if on_target and not package and get_driver(device_type).implements("upgrade_running_version"):
            await _finish_on_target(
                campaign_id,
                dev,
                conn,
                device_type,
                ip,
                options,
                running_version,
                expected_version,
                await db.get_upgrade_before_state(dev_id),
                standby="if_redundant",
                recheck="verify",
                override_reason=override_reason,
                user=user,
            )
        elif on_target:
            if package and _package_unjudged(stored, stored_before):
                await _verify_package_upgrade(
                    campaign_id,
                    dev,
                    stored,
                    conn,
                    device_type,
                    package,
                    ip,
                    model,
                    running_version,
                    stored_before,
                    options,
                    override_reason=override_reason,
                    user=user,
                )
                return
            # The running release is not the whole chassis: a line card or
            # the standby supervisor can be down or on another release.
            baseline = None
            if package:
                members = package.upgrade_member_count(await _package_refusal_replies(conn, package))
                baseline = _PackageBaseline(package, members)
            problems, modules, red = await _chassis_outstanding(
                conn, device_type, expected_version=expected_version, standby="if_redundant", package=baseline
            )
            # A lone supervisor is a deployment gap, not an upgrade fault:
            # the Activate gate already decided on it, so only warn here.
            single = _single_supervisor_problem(modules)
            if single and single in problems:
                problems.remove(single)
                await _emit(campaign_id, dev_id, "warn", f"Module check: {single}", host=ip)
            if problems:
                await _fail_upgrade_device(
                    campaign_id,
                    dev_id,
                    ip,
                    f"Running {running_version}, but the chassis is not healthy: {'; '.join(problems)}",
                    status_keys=("verify_status",),
                    current_version=running_version,
                )
                return
            summary = _chassis_summary(modules, red, expected_version)
            if summary:
                await _emit(campaign_id, dev_id, "info", summary, host=ip)
            # Device is fully upgraded - mark all steps completed
            await _mark_device_on_target_version(campaign_id, dev_id, running_version)
            await _emit(
                campaign_id,
                dev_id,
                "success",
                f"Upgrade verified - running {running_version} (matches {expected_version})",
                host=ip,
            )
        elif package and _package_install_until(package, stored, stored_before, options):
            # Not a verdict on the activate: it may still be installing, and
            # the next Activate has to know that.
            await _fail_upgrade_device(
                campaign_id,
                dev_id,
                ip,
                f"Running {running_version}, expected {expected_version}. {_MAY_STILL_INSTALL}. "
                "Run Verify again once the device has reloaded",
                status_keys=("verify_status",),
                current_version=running_version,
            )
        else:
            # Only an install that was sent went wrong. A switch Activate never
            # touched, or one moved back since, must not count as its pair's
            # failed first switch.
            if get_driver(device_type).implements("upgrade_pair_show_commands"):
                await _forget_moved_back(ip, running_version, device_type)
            latest = (await db.get_upgrade_device(dev_id)) or dev
            touched = latest.get("pair_state") == PAIR_TOUCHED
            verify_driver = get_driver(device_type)
            keeps_previous = verify_driver.implements("upgrade_boot_image_commands") or _has_slots(verify_driver)
            wanted = str(expected_version) + (_wrong_label(label) if label else "")
            # A boot that fell back shows by the slot it came up from.
            slot_note = ""
            if _boots_default_slot(verify_driver):
                booted = await _booted_slot(conn, verify_driver)
                slot_note = f". It runs from the {booted or 'unknown'} slot"
            mismatch = f"running {running_version}, expected {wanted}{slot_note}"
            await db.update_upgrade_device(
                dev_id,
                activate_status="failed",
                verify_status="failed",
                phase="failed",
                error_message=f"Version mismatch: {mismatch}",
                current_version=running_version,
                **({"pair_state": PAIR_FAILED} if touched else {}),
                # A verdict of an earlier reload says nothing about the next one.
                **({"state_verdict": "", "state_reasons": "[]"} if keeps_previous else {}),
                **(
                    {"commit_override_by": "", "commit_override_reason": ""}
                    if _boots_default_slot(verify_driver)
                    else {}
                ),
            )
            await _emit_device_status(
                campaign_id,
                dev_id,
                activate_status="failed",
                verify_status="failed",
                error_message=f"Version mismatch: {mismatch}",
            )
            await _emit(campaign_id, dev_id, "error", f"Version mismatch - {mismatch}", host=ip)
            if keeps_previous and latest.get("previous_image"):
                await _emit_rollback_steps(campaign_id, dev_id, ip, verify_driver, None, latest["previous_image"])

    except Exception as e:
        await db.update_upgrade_device(dev_id, verify_status="failed", phase="failed", error_message=str(e))
        await _emit_device_status(campaign_id, dev_id, verify_status="failed", error_message=str(e))
        await _emit(campaign_id, dev_id, "error", f"Verify failed: {e}", host=ip)
    finally:
        try:
            await asyncio.to_thread(conn.disconnect)
        except Exception as exc:
            LOGGER.debug("Disconnect failed for %s: %s", ip, exc)


async def _check_package_status(
    campaign_id,
    dev_id,
    ip,
    conn,
    device_type,
    package: Driver,
    earlier: _EarlierActivate,
    image_name,
    model,
    running_version,
    options,
    finish,
    inconclusive,
) -> None:
    """Check status of a device with the package checks. Sends only reads.

    A device on the target is marked done only when no Activate run here
    is still to be verified (Verify does that) and every member runs it."""
    dest_path = _image_filesystem(options, device_type)
    target = package.upgrade_image_version(image_name)
    if _runs_release(running_version, target, device_type):
        if _package_unverified(earlier.stored, earlier.before):
            message = f"Running target {running_version}, but the upgrade was not verified: run Verify"
            await finish("completed", "warn", message, "On the target, not verified", message)
            return
        members = package.upgrade_member_count(await _package_refusal_replies(conn, package))
        members = max(members, _members_before(earlier.before))
        problem = await _package_members_problem(conn, package, members, running_version)
        if problem:
            message = f"Running target {running_version}, but not on the whole device: {problem}"
            await finish("failed", "error", message, "Not every member is on the target", message)
            return
        await _mark_device_on_target_version(campaign_id, dev_id, running_version)
        await _emit(
            campaign_id,
            dev_id,
            "success",
            f"Already running target version {running_version} - upgrade done",
            host=ip,
        )
        return
    if earlier.install_until:
        await inconclusive(f"{_MAY_STILL_INSTALL}. Check again once the device has reloaded")
        return
    gate = await _package_gate(conn, package, device_type, image_name, dest_path, model, running_version, options)
    if gate.problem:
        await finish("failed", "error", gate.problem, "Upgrade refused", gate.problem)
        return
    # Reported, never blocking: the Activate gate decides.
    for problem in await _environment_problems(conn, device_type):
        await _emit(campaign_id, dev_id, "warn", f"Health check: {problem}", host=ip)

    await _emit(
        campaign_id,
        dev_id,
        "info",
        f"Running {running_version}; target {target} - checking the package in {dest_path}",
        host=ip,
    )
    device_md5 = await _package_md5(conn, package, f"{dest_path}{image_name}")
    if device_md5 is None:
        await finish(
            "pending", "warn", f"Image {image_name} is not in {dest_path} - run Transfer", "Image not on the device"
        )
        return
    if options.get("skip_md5"):
        await _emit(campaign_id, dev_id, "warn", "MD5 check skipped by campaign options", host=ip)
    else:
        try:
            local_image = _local_image_path(image_name)
        except HTTPException:
            local_image = None
        if local_image is None:
            await inconclusive(f"Image {image_name} is not stored on the server, so its MD5 cannot be compared")
            return
        if device_md5 != await asyncio.to_thread(_compute_md5, local_image):
            message = "The image on the device does not match the server copy (incomplete or corrupt) - run Transfer"
            await finish("failed", "error", message, "Image MD5 mismatch", message)
            return
        await _emit(campaign_id, dev_id, "success", "The image on the device is complete (MD5 matches)", host=ip)
    if earlier.stored.get("transfer_status") != "completed" and not package.upgrade_unvalidated_reason(
        running_version, target, model
    ):
        # The end of Transfer has the device check its configuration. That
        # is not a plain read, so it is left to Transfer.
        await finish(
            "pending",
            "warn",
            "The image is on the device, but the device has not accepted it for its configuration yet - "
            "run Transfer to finish; the image will not be copied again",
            "Image not checked by the device",
        )
        return
    detail = f"Image transferred for {target}"
    await finish("completed", "success", f"{detail} - ready to activate", detail)


async def _report_booted_checksum(conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options) -> None:
    """Log how the image of a switch that runs the target compares with the
    server's. Information only: the reload may have changed the file."""
    if options.get("skip_md5"):
        return
    try:
        local = _local_image_path(image_name)
        if local is None:
            return
        driver = get_driver(device_type)
        command = driver.upgrade_checksum_show_command(f"{dest_path}{image_name}")
        same = await _device_checksum(conn, driver, image_name, command) == await _server_checksum(
            local, driver.image_checksum
        )
    except Exception as exc:
        await _emit(campaign_id, dev_id, "info", f"The image on flash was not compared: {exc}", host=ip)
        return
    text = (
        "The image on flash matches the server copy"
        if same
        else "The image on flash differs from the server copy. The switch can optimize an image when it reloads, "
        "so this alone is not a fault"
    )
    await _emit(campaign_id, dev_id, "info", text, host=ip)


async def _device_verify_prestage(campaign_id, dev, credentials, image_map, options):
    """Check status: re-derive a device's checkmarks from what is on the switch.

    Read-only - nothing is copied, installed or reloaded:

    * already running the target version -> every step completed;
    * otherwise the transfer column reflects the image on flash: completed
      when it is present, its MD5 matches the server copy and install add
      has expanded it; failed (with the reason) when it is partial/corrupt
      or not yet expanded; pending when it is not on flash at all;
    * on a platform that checks the image itself, a check of the image that
      gets no answer is failed too: completed there means the image matches
      and the switch accepted it.

    Otherwise, when the check itself cannot reach a verdict (connection or unexpected
    error) the previous transfer status is restored, so a check never wipes
    a checkmark it could not disprove.
    """
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)
    previous_transfer = dev.get("transfer_status") or "pending"
    package = _package_driver(device_type)
    earlier = await _earlier_activate(package, dev, options)

    async def _finish(status: str, level: str, message: str, detail: str, error: str = "") -> None:
        fields = {"transfer_status": status, "phase_detail": detail, "error_message": error}
        if status == "completed":
            fields["completed_at"] = datetime.now(UTC).isoformat()
        await db.update_upgrade_device(dev_id, **fields)
        await _emit_device_status(campaign_id, dev_id, transfer_status=status, error_message=error)
        await _emit(campaign_id, dev_id, level, message, host=ip)

    async def _inconclusive(err_msg: str) -> None:
        await _finish(
            previous_transfer, "error", f"Status check could not complete: {err_msg}", "Status check failed", err_msg
        )

    await _start_device_phase(
        campaign_id,
        dev_id,
        "transfer_status",
        phase_detail="Checking image and running version",
        started_at=earlier.started_at or datetime.now(UTC).isoformat(),
    )
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip} to check status...", host=ip)

    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await _inconclusive(f"Connection failed: {e}")
        return

    try:
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)
        driver = get_driver(device_type)
        dest_path = _image_filesystem(options, device_type)
        boots_image = driver.implements("upgrade_boot_image_commands")

        state = await _read_image_file_state(conn, device_type)
        model, running_version = (state.model, state.release) if state else await _detect_release(conn, ip, device_type)
        keep = _has_backup_slot(get_driver(device_type))
        await _record_detected(dev_id, model, running_version, state, keep_members=keep)

        # Read (and record) the boot mode for every device; it only blocks
        # below, once the device is known not to be on the target already.
        # The boot variables get the same treatment.
        boot_err = await _boot_mode_gate(conn, campaign_id, dev_id, ip, device_type)
        boot_detail = "BUNDLE boot mode"
        # A backup slot has its own reading of them (``_backup_slot_gate``).
        if not boot_err and not _has_backup_slot(driver):
            boot_err = await _boot_vars_gate(conn, campaign_id, dev_id, ip, device_type, state)
            boot_detail = "Boot variables"
        # Modules are reported, never blocking: the Activate gate decides.
        modules, _ = await _read_upgrade_show(conn, device_type, "upgrade_module_show_command", "parse_module_state")
        for problem in _module_problems(modules):
            await _emit(campaign_id, dev_id, "warn", f"Module check: {problem}", host=ip)

        target_image = dev.get("target_image", "")
        if not target_image and (model or dev.get("model")):
            image_map_items = (
                image_map
                if isinstance(image_map, list)
                else sorted(image_map.items(), key=lambda x: len(x[0]), reverse=True)
            )
            target_image = _resolve_image(model or dev.get("model"), image_map_items)
            if target_image:
                await db.update_upgrade_device(dev_id, target_image=target_image)
        if not target_image:
            await _inconclusive("No target image to check against")
            return

        image_name = os.path.basename(target_image)
        if _has_backup_slot(driver):
            await _check_backup_slot_status(
                conn, campaign_id, dev, device_type, image_name, model, running_version, options, _finish
            )
            return
        if package:
            await _check_package_status(
                campaign_id,
                dev_id,
                ip,
                conn,
                device_type,
                package,
                earlier,
                image_name,
                model,
                running_version,
                options,
                _finish,
                _inconclusive,
            )
            return
        expected_version = _image_release(image_name, device_type)
        # An install left open blocks the next activate; report it with the
        # same wording the activate gate uses.  Read-only: nothing is
        # committed here.
        install_state, _ = await _read_install_state(conn, device_type)
        if state is not None and get_driver(device_type).upgrade_on_target(image_name, state):
            open_reason = await _uncompared_upgrade(dev_id, state.release)
            if open_reason:
                await _finish("failed", "error", open_reason, "State not compared", open_reason)
                return
            expected_version = state.release
        if (await _runs_image(conn, image_name, running_version, expected_version, device_type))[0]:
            if driver.implements("upgrade_running_version"):
                if boots_image:
                    not_back = await _boot_image_not_back(conn, device_type, f"{dest_path}{image_name}")
                    if not_back:
                        err_msg = f"Running target {running_version}, but {not_back}"
                        await _finish("failed", "error", err_msg, "Switch not as expected", err_msg)
                        return
                    if not _has_slots(driver):  # no slot's checksum can be read
                        await _report_booted_checksum(
                            conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options
                        )
                if _has_slots(driver):
                    open_reason = await _uncompared_upgrade(dev_id, running_version)
                    if open_reason:
                        await _emit(campaign_id, dev_id, "warn", open_reason, host=ip)
                # As in Transfer: this does not say the upgrade passed.
                detail = f"Already running target version {running_version} - nothing to copy"
                await _finish("completed", "success", detail, detail, _result_kept(dev)[1])
                return
            if install_state and any(
                _same_release(v, expected_version) for v in install_state.get("uncommitted") or []
            ):
                how = (
                    "Use Commit"
                    if dev.get("phase") in _HELD_PHASES
                    else "Run Activate, then use Commit (no reload), or run 'install commit' on the switch"
                )
                err_msg = (
                    f"Running target {running_version} but it is not committed "
                    f"({_abort_timer_text(install_state)}). {how}"
                )
                await _finish("failed", "error", err_msg, "Target not committed", err_msg)
                return
            await _mark_device_on_target_version(campaign_id, dev_id, running_version)
            await _emit(
                campaign_id,
                dev_id,
                "success",
                f"Already running target version {running_version} - upgrade done",
                host=ip,
            )
            return
        if boot_err:
            await _finish("failed", "error", boot_err, boot_detail, boot_err)
            return
        pending_msg = ""
        if _install_pending(install_state):
            pending_msg = _pending_install_message(
                install_state or {}, running_version, outcome=_ACTIVATE_WILL_BE_REFUSED
            )
            if options.get("commit_pending_install") and _can_commit_pending(install_state or {}, running_version):
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    f"{pending_msg} (Commit a pending install is on: Activate will commit it first)",
                    host=ip,
                )
                pending_msg = ""
            else:
                await _emit(campaign_id, dev_id, "error", pending_msg, host=ip)
        await _emit(
            campaign_id,
            dev_id,
            "info",
            f"Running {running_version or 'unknown'}; target {expected_version or image_name} - checking image on flash",
            host=ip,
        )

        cli_err = _validate_cli_inputs(image_name, dest_path)
        if cli_err:
            await _inconclusive(cli_err)
            return

        if _has_slots(driver):
            problem, path, _ = await _pick_slot(conn, driver, image_name)
            if problem:
                await _finish("failed", "error", problem, "Image slots", problem)
                return
            command = driver.upgrade_boot_vars_show_command()
            images = await asyncio.to_thread(conn.send_command, command, read_timeout=60) or ""
            slot = path.partition(":")[0]
            if driver.upgrade_slot_release(path, images) != expected_version:
                detail = f"The {slot} slot does not hold {expected_version}"
                await _finish("pending", "warn", f"{detail} - run Transfer", detail)
                return
            problem = await _slot_copy_problem(conn, campaign_id, dev_id, ip, driver, path, options)
            if problem:
                await _finish("failed", "error", f"{problem}. Run Transfer", "Image check failed", problem)
                return
            detail = f"The {slot} slot holds {expected_version}"
            await _finish("completed", "success", f"{detail} - ready to activate", detail)
            return

        # A platform that boots an image file is asked with its driver's own
        # commands: a lost session raises, so it is not read as a bad copy.
        if not await asyncio.to_thread(_image_on_flash, conn, driver, image_name, dest_path):
            await _finish(
                "pending",
                "warn",
                f"Image {image_name} is not on {dest_path} - run Transfer",
                "Image not on flash",
            )
            return

        by_size = bool(options.get("skip_md5"))
        if by_size:
            how = " - comparing only the file size with the server copy" if state is not None else ""
            await _emit(campaign_id, dev_id, "warn", f"MD5 check skipped by campaign options{how}", host=ip)
        if not by_size or state is not None:
            check = "size" if by_size else _checksum_name(driver)
            try:
                local_image = _local_image_path(image_name)
            except HTTPException:
                local_image = None
            if local_image is None:
                await _inconclusive(
                    f"Image {image_name} is not stored on the server, so its {check} cannot be compared"
                )
                return
            await _emit(campaign_id, dev_id, "info", f"Comparing {check} with the server copy...", host=ip)
            local_md5 = None if by_size else await asyncio.to_thread(_compute_md5, local_image)
            try:
                mismatch = await _flash_image_problem(
                    conn, campaign_id, dev_id, ip, image_name, dest_path, local_image, local_md5, device_type
                )
            except Exception as exc:
                if not driver.implements("upgrade_compatibility_show_command"):
                    raise
                err_msg = f"The image on the switch could not be checked: {exc}"
                await _finish("failed", "error", err_msg, "Image not checked", err_msg)
                return
            if mismatch:
                err_msg = "Image on flash does not match the server copy (incomplete or corrupt) - run Transfer"
                if boots_image:
                    err_msg = (
                        "The image on flash does not match the server copy: it is incomplete, damaged, or was "
                        "optimized by the switch. Run Transfer"
                    )
                    named = await _boot_overwrite_refusal(conn, device_type, f"{dest_path}{image_name}")
                    err_msg += f". First: {named}" if named else ""
                await _finish("failed", "error", err_msg, f"Image {check} mismatch", err_msg)
                return
            await _emit(campaign_id, dev_id, "success", f"Image on flash is complete ({check} matches)", host=ip)

        if driver.implements("upgrade_compatibility_show_command"):
            image_err = await _accepted_image_gate(
                conn, campaign_id, dev_id, ip, image_name, dest_path, device_type, options
            )
            if image_err:
                await _finish("failed", "error", image_err, "Image not accepted", image_err)
                return
            detail = f"Image for {expected_version} transferred and accepted by the switch"
            await _finish("completed", "success", f"{detail} - ready to activate", detail)
            return

        # Only an install add leaves unpacked files to look for.
        expands = driver.upgrade_has_discrete_prestage()
        expanded_ok, expanded_err = True, None
        if expands:
            expanded_ok, expanded_err = await _verify_install_add_unpacked_files(
                conn, campaign_id, dev_id, ip, image_name, dest_path
            )
        if not expanded_ok:
            err_msg = (
                f"Image is on flash but not expanded (install add): {expanded_err or 'artifacts missing'} - "
                "run Transfer to finish; the image will not be re-copied"
            )
            await _finish("failed", "warn", err_msg, "Image not expanded", err_msg)
            return

        detail = "Image transferred"
        if expands and expected_version:
            detail = f"Image transferred and expanded for {expected_version}"
        if pending_msg:
            # The image is ready, but the activate would be refused.
            await _finish("failed", "error", pending_msg, f"{detail}; earlier install still open", pending_msg)
            return
        await _finish("completed", "success", f"{detail} - ready to activate", detail)

    except Exception as e:
        LOGGER.debug("Status check failed for %s", ip, exc_info=True)
        await _inconclusive(str(e))
    finally:
        try:
            await asyncio.to_thread(conn.disconnect)
        except Exception as exc:
            LOGGER.debug("Disconnect failed for %s: %s", ip, exc)


# ═════════════════════════════════════════════════════════════════════════════
# Firmware (CPLD) phase - supervisor CPLD after the release is verified
# ═════════════════════════════════════════════════════════════════════════════
#
# Cisco's Catalyst 9400 release notes ("Upgrading the CPLD Version"): the
# CPLD is not upgraded with the image; it is upgraded by hand afterwards
# with ``service internal`` configured.  Dual supervisor: ``upgrade
# hw-programmable cpld filename bootflash: rp standby`` reloads the standby,
# which power cycles (about 5 minutes inactive) and comes back to STANDBY
# HOT; then ``redundancy force-switchover`` and the same command for the
# other supervisor.  Single supervisor: ``... rp active``, which reloads it.
#
# Plexus upgrades the standby, and the single supervisor, itself.  It does
# not send the switchover: it stops with "manual" status and the operator
# runs ``redundancy force-switchover`` in a window, then runs the phase
# again, which then finds the former active as the standby.  A StackWise
# Virtual pair (a different documented procedure) is refused.

# How long the standby may take to leave STANDBY HOT once the command is
# sent, and to come back HOT (Cisco: about 5 minutes inactive, about 17
# to reach SSO HOT).
CPLD_STANDBY_RELOAD_WAIT = 900
CPLD_STANDBY_HOT_WAIT = 2400
# Single supervisor: the reload and power cycle take the chassis down.
CPLD_DOWN_TIMEOUT = 600
CPLD_RELOAD_WAIT = 2400
CPLD_CHECK_INTERVAL = 30
CPLD_COMMAND_READ_TIMEOUT = 120

_CPLD_KEYS = ("cpld_status",)
_CPLD_VERSION = re.compile(r"^\d{8}$")
_CPLD_CHASSIS = re.compile(r"^C94\d\dR\b", re.IGNORECASE)
# The confirmation Cisco documents for this command family
# ("... Do you want to proceed?(y/n)").
_CPLD_YN_PROMPT = re.compile(r"\(y/n\)\s*[?:]?\s*$", re.IGNORECASE)
# Any other question left open on the last line is not answered.
_CPLD_OTHER_PROMPT = re.compile(r"\[confirm\]|\[yes/no\]|\[y/n\]|\(yes/no\)|\?\s*$", re.IGNORECASE)
_CPLD_REPLY_ERROR = re.compile(r"\b(?:error|failed|failure|invalid|not supported|aborted)\b", re.IGNORECASE)
_CPLD_DO_NOT_POWER_CYCLE = (
    "Do not power cycle or remove the supervisor while its CPLD is programmed: Cisco documents about "
    "5 minutes inactive while it power cycles itself. Watch progress on the console."
)


def _cpld_assess(state: dict, driver, release: str) -> tuple[list[dict], list[dict], str]:
    """Split the supervisors of a parsed CPLD state into ``(outdated,
    current, refusal)``; a refusal names what could not be told."""
    sups = [s for s in state.get("slots") or [] if s.get("supervisor")]
    if not sups:
        return [], [], "show platform lists no supervisor CPLD version"
    outdated: list[dict] = []
    current: list[dict] = []
    for sup in sups:
        card = sup.get("type") or ""
        required = driver.upgrade_cpld_required_version(card, release)
        if not required:
            return (
                [],
                [],
                f"Cisco's CPLD table lists no version for {card or 'an unrecognised supervisor'} on {release}; "
                "check the release notes and upgrade it by hand",
            )
        have = str(sup.get("cpld") or "")
        if not (_CPLD_VERSION.match(have) and _CPLD_VERSION.match(required)):
            return (
                [],
                [],
                f"slot {sup.get('slot')} reports CPLD {have or 'blank'}, which cannot be compared with {required}",
            )
        entry = {**sup, "required": required}
        (outdated if int(have) < int(required) else current).append(entry)
    return outdated, current, ""


def _cpld_text(entries: list[dict], *, needs: bool = False) -> str:
    parts = []
    for e in sorted(entries, key=lambda x: x.get("slot") or 0):
        card = f" {e['type']}" if e.get("type") else ""
        suffix = f" (needs {e['required']})" if needs else ""
        parts.append(f"slot {e.get('slot')}{card} CPLD {e.get('cpld')}{suffix}")
    return ", ".join(parts)


async def _cpld_finish(campaign_id, dev_id, ip, status: str, message: str, level: str, phase: str) -> None:
    """Record a Firmware (CPLD) outcome that is not a failure."""
    error = message if status == "manual" else ""
    await db.update_upgrade_device(dev_id, cpld_status=status, phase=phase, error_message=error)
    await _emit_device_status(campaign_id, dev_id, cpld_status=status, error_message=error)
    await _emit(campaign_id, dev_id, level, message, host=ip)


async def _send_cpld_upgrade(conn, campaign_id, dev_id, ip, command: str) -> tuple[str, str]:
    """Send the CPLD upgrade command and answer only Cisco's documented
    ``(y/n)`` confirmation.  Returns ``(outcome, text)``: ``sent``,
    ``dropped`` (the session closed), ``failed`` (the switch said so) or
    ``prompt`` (another question, left unanswered)."""
    await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
    text = ""
    for reply in (command, "y"):
        if reply == "y":
            if not _CPLD_YN_PROMPT.search(text.strip()):
                break
            await _emit(campaign_id, dev_id, "info", "Answering the switch's (y/n) confirmation with y", host=ip)
        try:
            text += await asyncio.to_thread(
                conn.send_command_timing,
                reply,
                read_timeout=CPLD_COMMAND_READ_TIMEOUT,
                strip_prompt=False,
                strip_command=False,
            )
        except Exception as exc:
            if await _session_alive(conn):
                return "failed", str(exc)[:500]
            return "dropped", text
    if _install_reply_failure(text) or _CPLD_REPLY_ERROR.search(text):
        return "failed", text.strip()[-500:]
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if (
        lines
        and _CPLD_OTHER_PROMPT.search(lines[-1])
        and not _prompt_returned(text, str(getattr(conn, "base_prompt", "") or ""))
    ):
        return "prompt", text.strip()[-500:]
    if not await _session_alive(conn):
        return "dropped", text
    return "sent", text


async def _wait_for_standby_reload(conn, device_type, max_wait: int) -> bool:
    """Whether the standby left STANDBY HOT (its reload started) within ``max_wait``."""
    start = time.monotonic()
    while True:
        try:
            red = await _check_redundancy(conn, device_type)
        except Exception as exc:
            LOGGER.debug("show redundancy failed while waiting for the standby CPLD reload: %s", exc)
        else:
            if red is not None and not red.get("standby_hot"):
                return True
        if time.monotonic() - start >= max_wait:
            return False
        await asyncio.sleep(CPLD_CHECK_INTERVAL)


def _cpld_driver_supports(device_type: str) -> bool:
    """True when the driver for ``device_type`` can read supervisor CPLD versions."""
    try:
        get_driver(device_type).upgrade_cpld_show_command()
    except DriverCapabilityError:
        return False
    return True


def _cpld_model_is_9400(model: str | None) -> bool:
    """True for a Catalyst 9400 model string (``C94xx``)."""
    return str(model or "").strip().upper().startswith("C94")


def _cpld_applies(device_type: str, model: str | None = None) -> bool | None:
    """Whether Firmware (CPLD) does anything for a device, or skips it as not applicable.

    Shared by ``_device_cpld`` and the campaign API so they cannot disagree.
    The chassis model is only known once the switch has been read, so this
    goes by the model stored on the device when there is one; without one it
    falls back to the driver capability alone.  A stored 9400 model on a
    ``cisco_ios`` inventory entry counts as IOS XE, the driver the run
    switches to once the switch reports IOS XE (``_upgrade_device_type``).
    A ``cisco_ios`` entry with no stored model returns ``None`` (not known yet).
    """
    upgrade_as = get_driver(device_type).upgrade_as
    if upgrade_as and not model:
        # Unknown until prechecks store the model: the run may switch this
        # entry to IOS XE and apply the step if it is a 9400.
        return None
    if upgrade_as and _cpld_model_is_9400(model):
        device_type = upgrade_as
    if not _cpld_driver_supports(device_type):
        return False
    return _cpld_model_is_9400(model) if model else True


async def _device_cpld(campaign_id, dev, credentials, image_map, options):
    """Firmware (CPLD): bring the supervisor CPLD up to the version the running release documents.

    Runs only on a device whose Verify succeeded and that still runs the
    target.  Read-only until every gate passes: a device that is not a
    Catalyst 9400 chassis is skipped, a CPLD already current sends
    nothing, and anything that cannot be read refuses.
    """
    ip = dev["ip_address"]
    dev_id = dev["id"]

    async def _fail(message: str) -> None:
        await _fail_upgrade_device(campaign_id, dev_id, ip, message, status_keys=_CPLD_KEYS)

    if dev.get("verify_status") != "completed":
        await _start_device_phase(campaign_id, dev_id, "cpld_status", phase="cpld")
        await _fail("Firmware (CPLD) runs only after Verify succeeded on this device: run Verify first")
        return
    device_type = await _resolve_device_type(dev)
    await _start_device_phase(campaign_id, dev_id, "cpld_status", phase="cpld")
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip}...", host=ip)
    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
    except Exception as e:
        await _fail(f"Connection failed: {e}")
        return

    # ``service internal`` added by this run, and whether the session can
    # still take configuration (not after an unanswered question).
    config_added = False
    conn_usable = True
    try:
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        device_type = await _upgrade_device_type(conn, device_type, campaign_id, dev)
        driver = get_driver(device_type)
        if not _cpld_driver_supports(device_type):
            await _cpld_finish(
                campaign_id,
                dev_id,
                ip,
                "skipped",
                f"Skipped - not applicable: {device_type} has no supervisor CPLD upgrade",
                "info",
                "cpld_not_applicable",
            )
            return

        model, running_version = await _detect_model(conn, ip)
        expected_version = _extract_version(os.path.basename(dev.get("target_image") or ""))
        if not running_version or not expected_version or expected_version not in running_version:
            await _fail(
                f"Not on the target release (running {running_version or 'unknown'}, target "
                f"{expected_version or 'unknown'}): run Activate and Verify first; nothing was sent"
            )
            return

        state, note = await _read_upgrade_show(conn, device_type, "upgrade_cpld_show_command", "parse_cpld_state")
        chassis = str((state or {}).get("chassis_type") or "")
        if state is None or not chassis:
            if model and not _cpld_model_is_9400(model):
                await _cpld_finish(
                    campaign_id,
                    dev_id,
                    ip,
                    "skipped",
                    f"Skipped - not applicable: {model} is not a Catalyst 9400 chassis",
                    "info",
                    "cpld_not_applicable",
                )
            else:
                await _fail(
                    f"Cannot read the supervisor CPLD versions ({note or 'show platform names no chassis type'}); "
                    "nothing was sent"
                )
            return
        if not _CPLD_CHASSIS.match(chassis):
            await _cpld_finish(
                campaign_id,
                dev_id,
                ip,
                "skipped",
                f"Skipped - not applicable: {chassis} has no manual supervisor CPLD upgrade in Plexus "
                "(Cisco documents it for Catalyst 9400 supervisors)",
                "info",
                "cpld_not_applicable",
            )
            return
        if state.get("svl"):
            await _fail(
                "StackWise Virtual pair: Plexus does not run Cisco's StackWise Virtual CPLD procedure "
                "(upgrade hw-programmable cpld ... switch standby r0|r1, then redundancy reload peer); "
                "follow it by hand. Nothing was sent"
            )
            return
        outdated, current, refusal = _cpld_assess(state, driver, running_version)
        if refusal:
            await _fail(f"{refusal}; nothing was sent")
            return
        if not outdated:
            await _cpld_finish(
                campaign_id,
                dev_id,
                ip,
                "completed",
                f"Supervisor CPLD up to date ({_cpld_text(current)}) - nothing to upgrade",
                "success",
                "cpld_current",
            )
            return
        await _emit(
            campaign_id,
            dev_id,
            "info",
            f"Supervisor CPLD behind {running_version}: {_cpld_text(outdated, needs=True)}",
            host=ip,
        )

        # Gates, before any configuration or upgrade command.
        install_state, install_note = await _read_install_state(conn, device_type)
        if install_state is None:
            await _fail(
                f"Cannot read the install state ({install_note or 'no install-state command'}): a reload with an "
                "open install can roll the release back. The CPLD upgrade was not sent"
            )
            return
        if _install_pending(install_state):
            await _fail(_pending_install_message(install_state, running_version, "The CPLD upgrade was not sent."))
            return
        boot_err = await _boot_vars_gate(conn, campaign_id, dev_id, ip, device_type)
        if boot_err:
            await _fail(boot_err)
            return
        # Nothing lifts the redundancy gate here: the CPLD upgrade reloads a
        # supervisor, so a cold standby would leave the chassis without one.
        red_err, red = await _redundancy_gate(conn, campaign_id, dev_id, ip, device_type, False, {})
        if red_err:
            await _fail(f"{red_err}. The CPLD upgrade was not sent")
            return
        module_err, modules = await _module_gate(conn, campaign_id, dev_id, ip, device_type, False, options)
        if module_err:
            await _fail(
                module_err.replace("before activating", "before the CPLD upgrade").replace(
                    "to activate anyway", "to go ahead anyway"
                )
            )
            return
        sups = outdated + current
        redundant = bool(red and red.get("redundant"))
        if redundant:
            if (red or {}).get("operating_mode") != "sso":
                await _fail(
                    f"Redundancy mode is {(red or {}).get('operating_mode') or 'unknown'}, not SSO: Cisco's dual "
                    "supervisor CPLD procedure needs SSO. The CPLD upgrade was not sent"
                )
                return
            roles = {
                m.get("slot"): m.get("role")
                for m in (modules or {}).get("modules") or []
                if m.get("supervisor") and m.get("chassis") is None
            }
            standby_slots = [s for s, r in roles.items() if r == "standby"]
            if len(sups) != 2 or len(standby_slots) != 1 or set(roles) != {s.get("slot") for s in sups}:
                await _fail(
                    "Cannot tell which supervisor is the standby (show module and show platform do not agree); "
                    "the CPLD upgrade was not sent"
                )
                return
            standby_slot = standby_slots[0]
        elif len(sups) != 1:
            await _fail(
                f"show platform lists {len(sups)} supervisors but show redundancy reports no standby; "
                "the CPLD upgrade was not sent"
            )
            return
        else:
            standby_slot = None

        # ``service internal`` (Cisco's procedure configures it first); put
        # back to how it was afterwards.
        try:
            show_cmd = driver.upgrade_cpld_config_show_command()
            enabled = driver.parse_cpld_config_enabled(
                await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=60) or ""
            )
        except Exception as exc:
            LOGGER.debug("service internal read failed on %s: %s", ip, exc)
            enabled = None
        if enabled is None:
            await _fail("Cannot read whether 'service internal' is configured; the CPLD upgrade was not sent")
            return
        if not enabled:
            commands = driver.upgrade_cpld_config_commands(True)
            await _emit(campaign_id, dev_id, "cmd", f"Configuring: {'; '.join(commands)}", host=ip)
            reply = await asyncio.to_thread(conn.send_config_set, commands)
            config_added = True
            if re.search(r"^\s*%", reply or "", re.MULTILINE):
                await _fail(f"Configuring {'; '.join(commands)} failed: {(reply or '').strip()[-300:]}")
                return

        if redundant:
            standby = next(s for s in sups if s.get("slot") == standby_slot)
            if standby in outdated:
                await _emit(
                    campaign_id,
                    dev_id,
                    "warn",
                    f"The standby supervisor (slot {standby_slot}) reloads and power cycles to program its CPLD; "
                    f"the active keeps forwarding. Allowing {CPLD_STANDBY_HOT_WAIT // 60} minutes for STANDBY HOT. "
                    f"{_CPLD_DO_NOT_POWER_CYCLE}",
                    host=ip,
                )
                outcome, text = await _send_cpld_upgrade(
                    conn, campaign_id, dev_id, ip, driver.upgrade_cpld_command("standby")
                )
                if outcome == "prompt":
                    conn_usable = False
                    await _fail(
                        f"The switch asked a question Plexus does not answer, so it was left unanswered: {text}"
                    )
                    return
                if outcome == "failed":
                    await _fail(f"The switch did not accept the CPLD upgrade: {text}")
                    return
                if outcome == "dropped":
                    conn_usable = False
                    await _fail(
                        "The SSH session closed after the standby CPLD command; only the standby should reload. "
                        "Check the chassis on the console"
                    )
                    return
                if (text or "").strip():
                    await _emit(campaign_id, dev_id, "info", text.strip()[-500:], host=ip)
                if not await _wait_for_standby_reload(conn, device_type, CPLD_STANDBY_RELOAD_WAIT):
                    await _fail(
                        f"The standby supervisor did not reload within {CPLD_STANDBY_RELOAD_WAIT // 60} min of the "
                        "CPLD upgrade command; check show platform and the console"
                    )
                    return
                await _emit(campaign_id, dev_id, "info", "Standby supervisor is reloading to program its CPLD", host=ip)
                hot, red_after = await _wait_for_standby_hot(
                    conn, campaign_id, dev_id, ip, device_type, CPLD_STANDBY_HOT_WAIT, CPLD_CHECK_INTERVAL
                )
                if not hot:
                    peer = (red_after or {}).get("peer_state") or "unknown"
                    await _fail(
                        f"The standby supervisor is {peer}, not STANDBY HOT, {CPLD_STANDBY_HOT_WAIT // 60} min after "
                        f"its CPLD upgrade. {_CPLD_DO_NOT_POWER_CYCLE}"
                    )
                    return
                problems = await _wait_for_chassis_health(
                    conn,
                    campaign_id,
                    dev_id,
                    ip,
                    device_type,
                    expected_version=expected_version,
                    standby="required",
                    baseline_modules=modules,
                    baseline_stack=None,
                    max_wait=int(options.get("chassis_health_wait", REDUNDANT_CHASSIS_HEALTH_WAIT)),
                )
                if problems:
                    await _fail(f"Chassis not healthy after the standby CPLD upgrade: {'; '.join(problems)}")
                    return
                state, note = await _read_upgrade_show(
                    conn, device_type, "upgrade_cpld_show_command", "parse_cpld_state"
                )
                outdated, current, refusal = _cpld_assess(state or {}, driver, running_version)
                if state is None or refusal:
                    await _fail(f"Cannot read the CPLD versions after the upgrade ({note or refusal})")
                    return
                if any(s.get("slot") == standby_slot for s in outdated):
                    await _fail(
                        f"The standby supervisor's CPLD did not change: {_cpld_text(outdated, needs=True)}. "
                        "Check the console log of the standby"
                    )
                    return
                await _emit(
                    campaign_id, dev_id, "success", f"Standby supervisor CPLD upgraded: {_cpld_text(current)}", host=ip
                )
            if outdated:
                await _cpld_finish(
                    campaign_id,
                    dev_id,
                    ip,
                    "manual",
                    f"Standby supervisor CPLD is current; the active still has {_cpld_text(outdated, needs=True)}. "
                    "Cisco's procedure continues with a switchover, which Plexus does not send: in a maintenance "
                    "window run 'redundancy force-switchover' on the switch, wait for STANDBY HOT, then run "
                    "Firmware (CPLD) again to upgrade the former active",
                    "warn",
                    "cpld_switchover_needed",
                )
                return
        else:
            await _emit(
                campaign_id,
                dev_id,
                "warn",
                "The only supervisor reloads and power cycles to program its CPLD: the chassis stops forwarding "
                f"until it is back. Allowing up to {CPLD_RELOAD_WAIT // 60} minutes. {_CPLD_DO_NOT_POWER_CYCLE}",
                host=ip,
            )
            outcome, text = await _send_cpld_upgrade(
                conn, campaign_id, dev_id, ip, driver.upgrade_cpld_command("active")
            )
            if outcome == "prompt":
                conn_usable = False
                await _fail(f"The switch asked a question Plexus does not answer, so it was left unanswered: {text}")
                return
            if outcome == "failed":
                await _fail(f"The switch did not accept the CPLD upgrade: {text}")
                return
            if (text or "").strip():
                await _emit(campaign_id, dev_id, "info", text.strip()[-500:], host=ip)
            conn_usable = False
            went_down = await _wait_for_down(
                ip, timeout=CPLD_DOWN_TIMEOUT, check_interval=10, campaign_id=campaign_id, dev_id=dev_id
            )
            if not went_down:
                await _fail(
                    f"The switch did not go offline within {CPLD_DOWN_TIMEOUT // 60} min of the CPLD upgrade "
                    "command; check it on the console"
                )
                return
            await _emit(campaign_id, dev_id, "info", "Switch is offline - the supervisor is reloading", host=ip)
            await _disconnect_quietly(conn, ip)
            conn = await _wait_for_reboot(
                ip,
                credentials,
                options,
                CPLD_RELOAD_WAIT,
                CPLD_CHECK_INTERVAL,
                campaign_id,
                dev_id,
                device_type=device_type,
            )
            if conn is None:
                await _fail(
                    f"The switch did not answer SSH within {CPLD_RELOAD_WAIT // 60} min of the CPLD reload. "
                    f"{_CPLD_DO_NOT_POWER_CYCLE}"
                )
                return
            conn_usable = True
            await _emit(campaign_id, dev_id, "success", "Switch is back online", host=ip)
            problems = await _wait_for_chassis_health(
                conn,
                campaign_id,
                dev_id,
                ip,
                device_type,
                expected_version=expected_version,
                standby="skip",
                baseline_modules=modules,
                baseline_stack=None,
                max_wait=int(options.get("chassis_health_wait", REDUNDANT_CHASSIS_HEALTH_WAIT)),
            )
            if problems:
                await _fail(f"Chassis not healthy after the CPLD reload: {'; '.join(problems)}")
                return
            state, note = await _read_upgrade_show(conn, device_type, "upgrade_cpld_show_command", "parse_cpld_state")
            outdated, current, refusal = _cpld_assess(state or {}, driver, running_version)
            if state is None or refusal:
                await _fail(f"Cannot read the CPLD versions after the reload ({note or refusal})")
                return
            if outdated:
                await _fail(
                    f"The supervisor CPLD did not change: {_cpld_text(outdated, needs=True)}. Check the console log"
                )
                return
        await _cpld_finish(
            campaign_id,
            dev_id,
            ip,
            "completed",
            f"Supervisor CPLD upgraded: {_cpld_text(current)}",
            "success",
            "cpld_upgraded",
        )
    except AssumedTypeError as e:
        await _fail(str(e))
    finally:
        if config_added:
            await _restore_cpld_config(conn if conn_usable else None, campaign_id, dev_id, ip, device_type)
        await _disconnect_quietly(conn, ip)


async def _restore_cpld_config(conn, campaign_id, dev_id, ip, device_type) -> None:
    """Remove the configuration this run added, if it is still there.

    A reload drops it on its own (the running configuration is not
    saved).  Without a usable session the operator is told to remove it."""
    driver = get_driver(device_type)
    undo = driver.upgrade_cpld_config_commands(False)
    if conn is not None:
        try:
            output = await asyncio.to_thread(
                conn.send_command, driver.upgrade_cpld_config_show_command(), read_timeout=60
            )
            enabled = driver.parse_cpld_config_enabled(output or "")
            if enabled is False:
                return
            if enabled:
                await _emit(campaign_id, dev_id, "cmd", f"Configuring: {'; '.join(undo)}", host=ip)
                await asyncio.to_thread(conn.send_config_set, undo)
                return
        except Exception as exc:
            LOGGER.debug("service internal restore failed on %s: %s", ip, exc)
    await _emit(
        campaign_id,
        dev_id,
        "warn",
        f"Plexus configured 'service internal' for the CPLD upgrade and could not remove it: run "
        f"'{'; '.join(undo)}' in configuration mode if it is still there",
        host=ip,
    )


# ── UPGRADE EPLD (NX-OS) ─────────────────────────────────────────────────────
#
# Optional, after Verify: ``install epld`` for the EPLDs that the release did
# not upgrade itself (docs/superpowers/specs/2026-12-21-upgrade-cisco-nxos-design.md,
# "EPLD images" and "EPLD on a vPC pair"). ``upgrade_devices.epld_state`` holds
# what the order of a pair needs, so that it survives a restart: ``step``, and
# the vPCs that were up on this switch (``vpcs``) and on its peer
# (``peer_vpcs``) before the first of the two was reloaded.

EPLD_SENT = "sent"  # the go-ahead was given; nothing said it went well
EPLD_PASSED = "passed"  # the versions on the switch were checked
EPLD_FAILED = "failed"  # sent, and it did not go well
# How long the second switch of a pair waits for the pair after the first one.
EPLD_PAIR_WAIT = 1800
EPLD_PAIR_CHECK_INTERVAL = 30
_EPLD_KEYS = ("epld_status",)
_EPLD_DO_NOT_POWER_CYCLE = (
    "Do not power cycle the switch while its EPLDs are programmed: that can leave a module unusable. "
    "It reloads by itself at the end. Watch progress on the console."
)


def _epld_state(dev: dict) -> dict:
    return json.loads(dev.get("epld_state") or "{}")


def _epld_peer_cut_off(peer: dict) -> str:
    return f"The EPLD upgrade of its vPC peer {_device_name(peer)} was cut off; run Upgrade EPLD on it first"


def _epld_peer_failed(peer: dict) -> str:
    return f"Its vPC peer {_device_name(peer)} did not pass Upgrade EPLD, so this switch is not touched"


async def _epld_finish(campaign_id, dev_id, ip, status: str, message: str, **fields) -> None:
    """Record an Upgrade EPLD outcome that is not a failure."""
    phase = "epld_not_applicable" if status == "skipped" else "epld_done"
    await db.update_upgrade_device(dev_id, epld_status=status, phase=phase, error_message="", **fields)
    await _emit_device_status(campaign_id, dev_id, epld_status=status, error_message="")
    await _emit(campaign_id, dev_id, "info" if status == "skipped" else "success", message, host=ip)


async def _hold_epld(campaign_id, dev_id, ip, lacks: list[str]) -> None:
    """Leave the switch alone until its pair is healthy. Nobody can confirm it
    away: the two run the same release, so the pair is expected back."""
    message = (
        f"Waiting for the vPC pair: {'; '.join(lacks)}. Nothing was changed on this switch. "
        "Run Upgrade EPLD again once the pair is healthy."
    )
    await db.update_upgrade_device(dev_id, epld_status="held", phase="epld_waiting", error_message=message)
    await _emit_device_status(campaign_id, dev_id, epld_status="held", error_message=message)
    await _emit(campaign_id, dev_id, "warn", message, host=ip)


async def _epld_pair_gate(conn, dev, device_type, credentials, options, sign_in_refusal) -> tuple[str, list[str], dict]:
    """Whether this switch of a pair may be reloaded for its EPLDs now.

    Returns ``(refusal, lacks, up)``: why not, what the pair still lacks, and
    the vPCs that are up now, as ``epld_state`` stores them. The peer is read
    too when this campaign holds it; ``sign_in_refusal`` says why Plexus must
    not sign in to it."""
    pair, refusal = await _known_pair(conn, dev, device_type)
    if refusal or not pair:
        return refusal, [], {}
    lacks = list(pair["problems"])
    up = {"vpcs": pair["up"], "peer_vpcs": []}
    peers = [row for row in await db.get_upgrade_pair_devices(pair["key"]) if row["ip_address"] != dev["ip_address"]]
    if not peers:
        return "", lacks, up
    newest = peers[0]
    name = _device_name(newest)
    if newest["activate_status"] == "running":
        return f"The upgrade of its vPC peer {name} was cut off; run Activate or Verify on it first", [], {}
    first = _epld_state(newest)
    if first.get("step") == EPLD_SENT:
        return _epld_peer_cut_off(newest), [], {}
    if first.get("step") == EPLD_FAILED:
        return _epld_peer_failed(newest), [], {}
    # The peer went first: what was up before it reloaded has to be up again.
    before = first if first.get("step") == EPLD_PASSED else {}
    lacks += [f"{vpc} is not up again on this switch" for vpc in before.get("peer_vpcs") or [] if vpc not in pair["up"]]
    held_here = next((row for row in peers if row["campaign_id"] == dev["campaign_id"]), None)
    if held_here is None:
        return "", lacks, up
    peer_conn = None
    try:
        problem = await sign_in_refusal(held_here)
        other: dict = {}
        if not problem:
            peer_conn = await _connect_device(held_here["ip_address"], credentials, options, device_type=device_type)
            other = await _read_pair(peer_conn, device_type, pair["key"])
            problem = "" if other else "vPC is off"
    except Exception as exc:
        problem = f"the vPC state could not be read ({exc})"
    finally:
        await _disconnect_quietly(peer_conn, held_here["ip_address"])
    if problem:
        return "", [*lacks, f"{name}: {problem}"], up
    up["peer_vpcs"] = other["up"]
    lacks += [f"{name}: {found}" for found in other["problems"]]
    lacks += [f"{vpc} is not up again on {name}" for vpc in before.get("vpcs") or [] if vpc not in other["up"]]
    return "", lacks, up


def _epld_file(model, image_name: str, device_type, options) -> tuple[str, str]:
    """``(file, refusal)``: what the EPLDs are installed from. The software
    image itself where it holds them, else the EPLD image the campaign maps to
    the model."""
    driver = get_driver(device_type)
    if driver.upgrade_image_holds_epld(image_name):
        return image_name, ""
    mapped = sorted((options.get("epld_image_map") or {}).items(), key=lambda pair: len(pair[0]), reverse=True)
    name = os.path.basename(_resolve_image(model, mapped) or "")
    if not name:
        return "", (
            f"{image_name} does not hold the EPLDs, and the campaign has no EPLD image for {model or 'this model'}. "
            "Upload the EPLD image of the release and add it to the campaign under EPLD images"
        )
    if not driver.upgrade_epld_image_version(name):
        return "", f"{name} is not the name of an EPLD image, such as n9000-epld.10.5.2.F.img"
    return name, ""


async def _epld_file_problem(conn, campaign_id, dev_id, ip, name, dest_path, device_type, options) -> str:
    """Have ``name`` on the switch, checked against the server's copy: it is
    copied when it is missing or differs. Returns why it is not there."""
    driver = get_driver(device_type)
    command = driver.upgrade_epld_checksum_show_command(f"{dest_path}{name}")
    exists = await asyncio.to_thread(_check_image_exists, conn, name, dest_path)
    try:
        local = _local_image_path(name)
    except HTTPException:
        local = None
    if local is None:
        if exists and options.get("skip_md5"):
            return ""
        return f"{name} is not stored on the server, so it cannot be copied or checked"
    local_md5 = None if options.get("skip_md5") else await asyncio.to_thread(_compute_md5, local)

    async def differs() -> str:
        return await _copied_image_problem(conn, name, dest_path, local, local_md5, device_type, command=command)

    if exists and not await differs():
        await _emit(campaign_id, dev_id, "success", f"{name} is on the switch and matches", host=ip)
        return ""
    problem = await _storage_gate(conn, device_type, None, name, os.path.getsize(local), image_ready=False)
    if not problem:
        problem = await _read_problem(conn, driver.upgrade_transfer_show_command(), driver.parse_transfer_problem)
    if problem:
        return problem
    await _emit(campaign_id, dev_id, "info", f"Copying {name} to the switch...", host=ip)
    copied, error = await _transfer_image(conn, local, name, dest_path, options, campaign_id=campaign_id, dev_id=dev_id)
    if not copied:
        return f"{name} could not be copied: {error}"
    return await differs()


def _same_epld_version(shown: str, wanted: str) -> bool:
    """``0x5`` and ``0x05`` are the same version."""
    try:
        return int(shown, 16) == int(wanted, 16)
    except ValueError:
        return shown.lower() == wanted.lower()


async def _epld_versions_problem(conn, driver, versions: list[dict]) -> str:
    """Compare what each module shows with the table of the preview: the new
    version where an upgrade was needed, else the one that ran."""
    problems = []
    for module in sorted({entry["module"] for entry in versions}):
        command = driver.upgrade_epld_version_show_command(module)
        output = await asyncio.to_thread(conn.send_command, command, read_timeout=120) or ""
        shown = driver.parse_epld_versions(output)
        for entry in versions:
            if entry["module"] != module:
                continue
            wanted, found = entry["new"] if entry["required"] else entry["running"], shown.get(entry["epld"])
            if found is None:
                problems.append(f"module {module}: the version of {entry['epld']} could not be read")
            elif not _same_epld_version(found, wanted):
                problems.append(f"module {module}: {entry['epld']} is {found}, not {wanted}")
    return "; ".join(problems)


async def _device_epld(campaign_id, dev, credentials, options, sign_in_refusal) -> None:
    """Upgrade EPLD: install the EPLDs of the release that Verify passed.

    Asks the switch first which ones need it, and sends nothing when none
    does. The install reloads the switch, so the switches of a vPC pair go one
    at a time (``_epld_pair_gate``). Done only when the switch shows the new
    versions."""
    ip = dev["ip_address"]
    dev_id = dev["id"]
    device_type = await _resolve_device_type(dev)
    driver = get_driver(device_type)
    if not driver.implements("upgrade_epld_command"):
        await _epld_finish(
            campaign_id, dev_id, ip, "skipped", f"Skipped - not applicable: {device_type} has no EPLD upgrade"
        )
        return
    await _start_device_phase(campaign_id, dev_id, "epld_status", phase="epld")
    state = _epld_state(await db.get_upgrade_device(dev_id) or dev)
    sent = False

    async def fail(message: str) -> None:
        fields = {"epld_state": json.dumps({**state, "step": EPLD_FAILED})} if sent else {}
        await _fail_upgrade_device(campaign_id, dev_id, ip, message, status_keys=_EPLD_KEYS, **fields)

    if dev.get("verify_status") != "completed":
        await fail("Upgrade EPLD runs only after Verify succeeded on this device: run Verify first")
        return
    await _emit(campaign_id, dev_id, "info", f"Connecting to {ip}...", host=ip)
    conn = new_conn = None
    try:
        conn = await _connect_device(
            ip, credentials, options, retries=options.get("retries", 2), device_type=device_type
        )
        await _emit(campaign_id, dev_id, "success", "Connected", host=ip)
        image_name = os.path.basename(dev.get("target_image") or "")
        target = _image_release(image_name, device_type)
        model, running = await _detect_release(conn, ip, device_type)
        if not _runs_release(running, target, device_type):
            await fail(
                f"Not on the target release (running {running or 'unknown'}, target {target or 'unknown'}): "
                "run Activate and Verify first; nothing was sent"
            )
            return

        # Gates that read only.
        problem = await _open_change_gate(conn, device_type)
        if problem:
            await fail(problem)
            return
        module_err, modules = await _module_gate(conn, campaign_id, dev_id, ip, device_type, False, options)
        if module_err:
            await fail(module_err)
            return
        if sum(1 for module in (modules or {}).get("modules") or [] if module.get("supervisor")) > 1:
            await fail(
                "A chassis with two supervisors needs its EPLDs upgraded by hand, the standby first; nothing was sent"
            )
            return
        file_name, problem = _epld_file(model, image_name, device_type, options)
        if problem:
            await fail(problem)
            return
        dest_path = _image_filesystem(options, device_type)
        file_release = driver.upgrade_epld_image_version(file_name)
        if file_release and file_release != target:
            await _emit(
                campaign_id, dev_id, "warn", f"The EPLD image is of {file_release}, the switch runs {target}", host=ip
            )
        problem = await _epld_file_problem(conn, campaign_id, dev_id, ip, file_name, dest_path, device_type, options)
        if problem:
            await fail(problem)
            return

        path = f"{dest_path}{file_name}"
        preview = driver.upgrade_epld_impact_show_command(path)
        await _emit(campaign_id, dev_id, "info", f"Asking the switch which EPLDs need it: {preview}", host=ip)
        output = await asyncio.to_thread(conn.send_command, preview, read_timeout=IMAGE_CHECK_READ_TIMEOUT) or ""
        await _emit(campaign_id, dev_id, "info", output.strip() or "(no reply)", host=ip)
        impact = driver.parse_epld_impact(output)
        versions = impact["versions"]
        if versions and not impact["unread"] and not any(entry["required"] for entry in versions):
            # One that was cut off, or that its peer waits for, is done only
            # when the versions say so.
            if state.get("step") or dev.get("pair_key"):
                problem = await _epld_versions_problem(conn, driver, versions)
                if problem:
                    await fail(f"The EPLD versions do not match: {problem}")
                    return
            passed = json.dumps({**state, "step": EPLD_PASSED})
            await _epld_finish(
                campaign_id, dev_id, ip, "completed", "No EPLD needs an upgrade - nothing was sent", epld_state=passed
            )
            if options.get("issu"):
                reload = driver.upgrade_reload_still_needed(target, skip_epld=bool(options.get("skip_epld")))
                if reload:
                    await _emit(campaign_id, dev_id, "warn", reload, host=ip)
            return
        problem = driver.upgrade_epld_problem(output)
        if problem:
            await fail(f"{problem}; nothing was sent")
            return

        # The pair: after its first switch it gets time to come back.
        rows = await db.get_upgrade_pair_devices(dev["pair_key"]) if dev.get("pair_key") else []
        first_done = any(row["ip_address"] != ip and _epld_state(row).get("step") == EPLD_PASSED for row in rows)
        give_up = time.monotonic() + (EPLD_PAIR_WAIT if first_done else 0)
        told: list[str] = []
        while True:
            problem, lacks, up = await _epld_pair_gate(conn, dev, device_type, credentials, options, sign_in_refusal)
            if ((await db.get_upgrade_device(dev_id)) or {}).get("epld_status") == "cancelled":
                await _emit(campaign_id, dev_id, "warn", "Cancelled; nothing was sent", host=ip)
                return
            if problem:
                await fail(problem)
                return
            if not lacks or time.monotonic() >= give_up:
                break
            if lacks != told:
                told = lacks
                await _emit(campaign_id, dev_id, "info", f"Waiting for the vPC pair: {'; '.join(lacks)}", host=ip)
            await asyncio.sleep(EPLD_PAIR_CHECK_INTERVAL)
        if lacks:
            await _hold_epld(campaign_id, dev_id, ip, lacks)
            return

        problem = await _save_running_config(conn, device_type)
        if problem:
            await fail(f"{problem}. The EPLD upgrade was not sent")
            return
        if await _pair_lock_lost(dev):
            await fail(_PAIR_NOT_LOCKED)
            return
        # Run again after a cut-off or a failure, what was up before the first
        # try still counts.
        earlier = dict(state)
        state = {**up, **(state if state.get("step") in (EPLD_SENT, EPLD_FAILED) else {})}
        await db.update_upgrade_device(dev_id, epld_state=json.dumps({**state, "step": EPLD_SENT}))
        command = driver.upgrade_epld_command(path)
        await _emit(campaign_id, dev_id, "warn", _EPLD_DO_NOT_POWER_CYCLE, host=ip)
        await _emit(campaign_id, dev_id, "cmd", f"Executing: {command}", host=ip)
        outcome, output = await _run_prompted_install(
            conn, campaign_id, dev_id, ip, command, driver.upgrade_activate_failure, driver.upgrade_epld_prompt
        )
        if outcome == "refused":
            await db.update_upgrade_device(dev_id, epld_state=json.dumps(earlier))
            await fail(f"EPLD upgrade not started, nothing was changed: {output}")
            return
        sent = True
        await _emit(campaign_id, dev_id, "info", output.strip()[-2000:] or "(no more output)", host=ip)
        if outcome == "failed":
            await fail(f"The EPLD upgrade failed on the switch: {output}")
            return
        result = driver.parse_epld_result_problem(output)

        verify_wait = int(options.get("verify_wait", REDUNDANT_VERIFY_WAIT))
        await _emit(
            campaign_id, dev_id, "info", f"Waiting for the reload (up to {verify_wait // 60} minutes)...", host=ip
        )
        if not await _wait_for_down(ip, timeout=DEFAULT_DOWN_TIMEOUT, campaign_id=campaign_id, dev_id=dev_id):
            await _emit(campaign_id, dev_id, "warn", "The switch never went offline; checking it anyway", host=ip)
        new_conn = await _wait_for_upgraded_switch(
            ip,
            credentials,
            options,
            verify_wait,
            options.get("check_interval", 30),
            campaign_id,
            dev_id,
            device_type=device_type,
        )
        if new_conn is None:
            await fail(
                f"No SSH within {verify_wait // 60} minutes after the EPLD upgrade. Do not power cycle the switch - "
                "check the console first; it may still be programming"
            )
            return
        await _emit(campaign_id, dev_id, "success", "Switch is back online!", host=ip)
        if result:
            await fail(result)
            return
        _, running = await _detect_release(new_conn, ip, device_type)
        if not _runs_release(running, target, device_type):
            await fail(f"The switch runs {running or 'an unknown release'} after the EPLD upgrade, not {target}")
            return
        outstanding = await _wait_for_chassis_health(
            new_conn,
            campaign_id,
            dev_id,
            ip,
            device_type,
            expected_version=target,
            standby="skip",
            baseline_modules=modules,
            baseline_stack=None,
            max_wait=int(options.get("chassis_health_wait", CHASSIS_HEALTH_WAIT)),
        )
        if outstanding:
            await fail(f"The modules are not healthy after the EPLD upgrade: {'; '.join(outstanding)}")
            return
        problem = await _epld_versions_problem(new_conn, driver, versions)
        if problem:
            await fail(f"The EPLD versions are not the new ones: {problem}")
            return
        upgraded = ", ".join(
            f"module {entry['module']} {entry['epld']} {entry['new']}" for entry in versions if entry["required"]
        )
        passed = json.dumps({**state, "step": EPLD_PASSED})
        await _epld_finish(campaign_id, dev_id, ip, "completed", f"EPLD upgraded: {upgraded}", epld_state=passed)
    except Exception as exc:
        await fail(f"Upgrade EPLD failed: {exc}")
    finally:
        await _disconnect_quietly(conn, ip)
        await _disconnect_quietly(new_conn, ip)


# ═════════════════════════════════════════════════════════════════════════════
# Low-level helpers (sync, run via asyncio.to_thread)
# ═════════════════════════════════════════════════════════════════════════════


async def _check_redundancy(conn, device_type="cisco_xe"):
    """Read supervisor/SVL redundancy state via the driver.

    Returns the driver's parsed dict, or ``None`` when the platform has
    no redundancy concept (driver raises ``DriverCapabilityError``) -
    callers treat ``None`` as "standalone, nothing to gate on".
    """
    driver = get_driver(device_type)
    try:
        show_cmd = driver.upgrade_redundancy_show_command()
    except DriverCapabilityError:
        return None
    output = await asyncio.to_thread(conn.send_command, show_cmd, read_timeout=30)
    return driver.parse_redundancy_state(output or "")


def _redundancy_problems(red: dict | None, issu: bool) -> list[str]:
    """Translate a redundancy dict into blocking problems for an activate.

    Shared by the prestage health check and the activate gate so both
    apply the same policy:

    - redundant chassis whose standby isn't STANDBY HOT: always blocks
    - ISSU requested on a non-redundant / non-SSO / unknown platform: blocks
    """
    problems: list[str] = []
    if red is None:
        if issu:
            problems.append("ISSU requested but platform has no redundancy state to verify")
        return problems
    if not red.get("redundant"):
        if issu:
            problems.append(
                f"ISSU requested but device is not redundant (hardware mode: {red.get('hardware_mode') or 'unknown'})"
            )
        return problems
    if not red.get("standby_hot"):
        problems.append(f"Standby supervisor/member not STANDBY HOT (state: {red.get('peer_state') or 'unknown'})")
    if issu and (red.get("operating_mode") or "") != "sso":
        problems.append(f"ISSU requires SSO (operating mode: {red.get('operating_mode') or 'unknown'})")
    return problems


async def _redundancy_gate(conn, campaign_id, dev_id, ip, device_type, issu, options) -> tuple[str | None, dict | None]:
    """Pre-activate redundancy check.

    Returns ``(error, red)``: ``error`` is a string to abort on (else
    None) and ``red`` is the parsed redundancy dict (None when the
    platform has no redundancy concept) so the caller can size its
    reboot windows for a dual-sup chassis.

    ISSU ignores every override - an ISSU on a non-SSO box fails
    on-device anyway, so the check only turns a confusing mid-install
    error into a clear pre-flight one.  Without ISSU,
    ``allow_degraded_chassis`` downgrades a cold standby to a warning so
    an operator can knowingly push through; ``skip_health_check`` does
    not.
    """
    await _emit(campaign_id, dev_id, "info", "Checking redundancy state...", host=ip)
    own_reads = get_driver(device_type).implements("upgrade_impact_problem")
    try:
        red = await _check_redundancy(conn, device_type)
    except Exception as e:
        if issu:
            return f"ISSU requested but redundancy check failed: {e}", None
        if own_reads:
            return f"Redundancy check failed: {e}", None
        await _emit(campaign_id, dev_id, "warn", f"Redundancy check failed: {e}", host=ip)
        return None, None
    if red is None:
        await _emit(
            campaign_id, dev_id, "info", "Platform reports no redundancy state - treating as standalone", host=ip
        )
    elif red.get("redundant"):
        await _emit(
            campaign_id,
            dev_id,
            "info",
            f"Redundancy: {red.get('hardware_mode') or '?'} / {red.get('operating_mode') or '?'}, "
            f"peer {red.get('peer_state') or 'unknown'}",
            host=ip,
        )
    else:
        await _emit(campaign_id, dev_id, "info", "Standalone (no standby supervisor/member)", host=ip)
    if red and red.get("nsr_ready") is False:
        await _emit(campaign_id, dev_id, "warn", "NSR is not ready on the standby", host=ip)
    # A platform that says itself whether it can upgrade in service does not
    # need a standby for it (as in the Prestage health check).
    problems = _redundancy_problems(red, issu and not own_reads)
    if not problems:
        if issu:
            await _emit(campaign_id, dev_id, "success", "Redundancy OK - ISSU permitted", host=ip)
        return None, red
    if not issu and options.get("allow_degraded_chassis"):
        await _emit(
            campaign_id,
            dev_id,
            "warn",
            f"Proceeding despite: {'; '.join(problems)} (allow_degraded_chassis set)",
            host=ip,
        )
        return None, red
    return "Redundancy check failed: " + "; ".join(problems), red


async def _resource_use(
    conn, device_type, *, memory_known: bool = True
) -> tuple[float | None, float | None, list[str]]:
    """``(CPU %, memory %, what could not be read)``, through the driver when
    it names a command for it, else with the IOS-XE commands."""
    if get_driver(device_type).implements("upgrade_resources_show_command"):
        usage, note = await _read_upgrade_show(conn, device_type, "upgrade_resources_show_command", "parse_resources")
        cpu, memory = (usage or {}).get("cpu_pct"), (usage or {}).get("memory_pct")
        if not note and (cpu is None or memory is None):
            note = "CPU and memory use could not be read"
        return cpu, memory, [note] if note else []
    cpu = memory = None
    notes = []
    try:
        cpu_output = await asyncio.to_thread(conn.send_command, "show processes cpu | include CPU", read_timeout=30)
        cpu_match = re.search(r"five minutes:\s*(\d+)%", cpu_output)
        cpu = int(cpu_match.group(1)) if cpu_match else None
    except Exception as e:
        notes.append(f"CPU check failed: {e}")
    if not memory_known:
        return cpu, None, notes
    try:
        mem_output = await asyncio.to_thread(conn.send_command, "show platform resources", read_timeout=30)
        mem_match = re.search(r"Used:\s*\d+\s*kB\s*\((\d+)%\)", mem_output)
        memory = int(mem_match.group(1)) if mem_match else None
    except Exception as e:
        notes.append(f"Memory check failed: {e}")
    return cpu, memory, notes


async def _resource_problems(conn, device_type, *, memory_known: bool = True) -> tuple[list[str], bool]:
    """High CPU and memory use, and whether any of it is critical.
    ``memory_known=False``: the platform has no command for its memory."""
    cpu, memory, warnings = await _resource_use(conn, device_type, memory_known=memory_known)
    critical = False
    for name, used, elevated, limit in (("CPU", cpu, 60, 80), ("Memory", memory, 80, 90)):
        if used is not None and used > limit:
            warnings.append(f"{name} {used}% (critical)")
            critical = True
        elif used is not None and used > elevated:
            warnings.append(f"{name} {used}% (elevated)")
    return warnings, critical


async def _health_check(conn, hostname, device_type="cisco_xe", issu=False, upgrade_state=None, model=None):
    """Run CPU, memory, stack, and redundancy health checks. Returns (passed, warnings).

    ``upgrade_state`` (``_read_image_file_state``) holds the stack as already
    read; such a platform has no ``show platform resources`` to ask."""
    driver = get_driver(device_type)
    if _has_backup_slot(driver):
        # The IOS-XE commands below mean nothing here. A read that fails raises.
        output = await asyncio.to_thread(conn.send_command, "show switch", read_timeout=60) or ""
        problems = driver.upgrade_reload_blockers({"show switch": output}, model=model)
        return not problems, [*problems, "CPU and memory use are not checked on this platform"]
    # A platform with its own health reads: one that fails is not a pass.
    package = _package_driver(device_type)
    own_reads = package is None and driver.implements("upgrade_resources_show_command")

    warnings, critical = await _resource_problems(conn, device_type, memory_known=upgrade_state is None)

    # Stack health (the package gate checks the members of its platforms)
    if upgrade_state is not None:
        if upgrade_state.stack_problem:
            warnings.append(upgrade_state.stack_problem)
            # A lone switch that lists no member has no stack to be unhealthy.
            critical = critical or bool(upgrade_state.members) or upgrade_state.stack_size > 1
    elif not own_reads and not package:
        for number, member_state in ((await _read_stack_members(conn)) or {}).items():
            if member_state != "Ready":
                warnings.append(f"Stack member {number}: {member_state}")
                critical = True

    # Supervisor / StackWise Virtual redundancy.  ``show switch`` above
    # covers stack members, but a 9400/9600 chassis has no stack table -
    # its standby sup only shows up in ``show redundancy``.
    try:
        red = await _check_redundancy(conn, device_type)
        # Where the switch says itself whether it can upgrade in service, a
        # fixed switch can do it without a standby.
        for problem in _redundancy_problems(red, issu and not driver.implements("upgrade_impact_problem")):
            warnings.append(problem)
            critical = True
        if red and red.get("nsr_ready") is False:
            warnings.append("NSR is not ready on the standby")
    except Exception as exc:
        if issu:
            warnings.append(f"Redundancy check failed (required for ISSU): {exc}")
            critical = True
        elif own_reads:
            warnings.append(f"Redundancy check failed: {exc}")
            critical = True
        else:
            LOGGER.debug("Redundancy check skipped on %s: %s", hostname, exc)

    # Line cards and supervisors: ``show redundancy`` cannot see a second
    # supervisor that never booted, and a line card that is not ``ok`` now
    # will not be after the reload either.  A lone supervisor is only a
    # warning here: the Activate gate blocks it (``allow_degraded_chassis``
    # lets it through), and prestage should not stop on it.
    modules, note = await _read_upgrade_show(conn, device_type, "upgrade_module_show_command", "parse_module_state")
    if note and own_reads:
        warnings.append(f"Module check failed: {note}")
        critical = True
    elif note:
        LOGGER.debug("Module check skipped on %s: %s", hostname, note)
    if modules and modules.get("refusal"):
        warnings.append(modules["refusal"])
        critical = True
    single = _single_supervisor_problem(modules)
    for problem in _module_problems(modules):
        warnings.append(problem)
        if problem != single:
            critical = True

    # Power supplies and fans, and the alarms of a platform that lists them.
    for problem in await _environment_problems(conn, device_type):
        warnings.append(problem if "alarm" in problem.lower() else f"Power/fan: {problem}")
        critical = True

    return not critical, warnings


def _compute_md5(filepath):
    """Compute MD5 of a local file in chunks (matches `verify /md5` on the switch)."""
    md5 = hashlib.md5(usedforsecurity=False)
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(8 * 1024 * 1024)
            if not chunk:
                break
            md5.update(chunk)
    return md5.hexdigest()


async def _check_flash_space(conn, image_path, dest_path, image_on_flash=False, unpacks=True):
    """Check if flash has room for the image and its unpacked packages
    (see ``_flash_space_needed``).  Returns ``(ok, free_bytes)``."""
    image_size = os.path.getsize(image_path)
    output = await asyncio.to_thread(
        conn.send_command,
        f"dir {dest_path} | include bytes",
    )
    free = flash_free_bytes(output)
    if free is not None:
        return free > _flash_space_needed(image_size, image_on_flash, unpacks), free
    return True, None  # Can't determine - proceed with warning


def _check_image_exists(conn, image_name, dest_path):
    """Check if image file already exists on flash."""
    output = conn.send_command(f"dir {dest_path}{image_name}")
    lower = output.lower()
    if "no such file" in lower or "not found" in lower or "%error" in lower or "invalid" in lower:
        return False
    return image_name in output


async def _verify_md5_on_switch(conn, image_name, dest_path, expected_md5):
    """Verify MD5 hash on the switch matches local."""
    try:
        output = await asyncio.to_thread(
            conn.send_command,
            f"verify /md5 {dest_path}{image_name}",
            read_timeout=900,
        )
        md5_match = re.search(r"=\s*([a-fA-F0-9]{32})", output)
        if not md5_match:
            md5_match = re.search(r"\b([a-fA-F0-9]{32})\b", output)
        if md5_match:
            return md5_match.group(1).lower() == expected_md5.lower()
        return False
    except Exception:
        return False


_TRANSFER_PROGRESS_MIN_INTERVAL = 0.5  # seconds between progress broadcasts


class _TransferProgressReporter:
    """Bridge netmiko's SCP ``progress4`` callback to campaign WebSocket viewers.

    netmiko invokes the callback from the worker thread running the SCP put
    after every chunk, so updates are throttled (at most one per
    ``_TRANSFER_PROGRESS_MIN_INTERVAL``, always including the final chunk)
    and handed to the event loop thread-safely. Progress is live-only: it is
    broadcast as ``transfer_progress`` events and never persisted.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, campaign_id: int, device_id: int, attempt: int = 1):
        self._loop = loop
        self._campaign_id = campaign_id
        self._device_id = device_id
        self._attempt = attempt
        self._start = time.monotonic()
        self._last_emit = 0.0

    def build_event(self, size: int, sent: int, now: float) -> dict:
        elapsed = max(now - self._start, 1e-6)
        rate = sent / elapsed
        remaining = max(size - sent, 0)
        return {
            "type": "transfer_progress",
            "campaign_id": self._campaign_id,
            "device_id": self._device_id,
            "sent": sent,
            "total": size,
            "percent": round(sent * 100 / size, 1) if size else 0.0,
            "rate_bps": round(rate),
            "eta_seconds": round(remaining / rate) if rate > 0 else None,
            "elapsed_seconds": round(elapsed),
            "attempt": self._attempt,
        }

    def __call__(self, filename, size, sent, peername=None) -> None:
        now = time.monotonic()
        done = bool(size) and sent >= size
        if not done and now - self._last_emit < _TRANSFER_PROGRESS_MIN_INTERVAL:
            return
        self._last_emit = now
        event = self.build_event(int(size or 0), int(sent or 0), now)
        try:
            asyncio.run_coroutine_threadsafe(_broadcast_upgrade_event(self._campaign_id, event), self._loop)
        except RuntimeError as exc:  # loop closed during shutdown
            LOGGER.debug("transfer progress: loop unavailable for device %s: %s", self._device_id, exc)


async def _transfer_image(
    conn, image_path, image_name, dest_path, options, campaign_id=None, dev_id=None, *, find_on_device=True, driver=None
):
    """Transfer image via SCP with retry support.

    When ``campaign_id``/``dev_id`` are given, live SCP progress is
    broadcast to campaign viewers as ``transfer_progress`` events.

    ``find_on_device=False``: a copy that raised is a failed one, and the
    caller looks for the file on a new session. For a platform whose copy
    opens a shell on this session, which an error can leave it in.

    Returns ``(True, error)`` when the file is on flash (``error`` is None
    unless the copy raised, so the file may be cut short), or
    ``(False, error_message)`` on failure.
    """
    driver = driver or get_driver(_DEFAULT_DEVICE_TYPE)
    loop = asyncio.get_running_loop()
    retries = options.get("retries", 0)
    max_attempts = 1 + retries
    last_error = None
    # A folder is named as it is; a file system ends in one colon.
    file_system = dest_path.rstrip("/") if dest_path.startswith("/") else dest_path.rstrip("/:") + ":"
    file_system = driver.transfer_filesystem or file_system

    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            backoff = min(30 * (2 ** (attempt - 2)), 300)
            await asyncio.sleep(backoff)

        progress = (
            _TransferProgressReporter(loop, campaign_id, dev_id, attempt)
            if campaign_id is not None and dev_id is not None
            else None
        )
        last_error = None
        try:
            await asyncio.to_thread(
                file_transfer,
                conn,
                source_file=str(image_path),
                dest_file=image_name,
                file_system=file_system,
                direction="put",
                overwrite_file=True,
                # The caller verifies the on-device MD5 itself (and honours
                # skip_md5); netmiko's own check would hash the image on the
                # switch a second time.
                verify_file=False,
                progress4=progress,
            )
            if not find_on_device:
                return True, None
        except Exception as e:
            last_error = str(e)
        if not find_on_device:
            continue

        # Always verify file exists on flash - SCP can throw exceptions
        # (timeout, socket close) even when the file transferred successfully
        try:
            exists = await asyncio.to_thread(_image_on_flash, conn, driver, image_name, dest_path)
            if exists:
                return True, last_error
        except Exception as exc:
            LOGGER.debug("Flash check failed after transfer attempt %d of %s: %s", attempt, image_name, exc)

        if last_error and attempt >= max_attempts:
            return False, last_error

    return False, last_error or "File not found on flash after transfer"


async def _wait_for_down(ip, timeout=300, check_interval=10, campaign_id=None, dev_id=None):  # noqa: ASYNC109 - polling-loop deadline, not a wait-for budget
    """Wait for switch to become unreachable, confirming reboot has started."""
    start = time.time()
    while (time.time() - start) < timeout:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(5)
            result = await asyncio.to_thread(sock.connect_ex, (ip, 22))
            sock.close()
            if result != 0:
                return True  # Port closed - switch is down
        except Exception:
            return True  # Connection error - switch is down

        elapsed = int(time.time() - start)
        if campaign_id is not None and elapsed % 30 < check_interval:
            await _emit(campaign_id, dev_id, "dim", f"Switch still up... ({elapsed}s elapsed)", host=ip)
        await asyncio.sleep(check_interval)

    return False  # Never went down within timeout


_SIGN_IN_TRIES = 3


class _SignInRefusedError(Exception):
    """The switch answers after its reload and refuses the campaign's sign-in."""

    def __init__(self) -> None:
        super().__init__(
            "The switch answers SSH but refuses the sign-in. The new release may require a new password: sign in on "
            "the console, set it, update the credential and run Verify."
        )


async def _wait_for_reboot(
    ip, credentials, options, max_wait, check_interval, campaign_id, dev_id, device_type="cisco_xe"
):
    """Wait for switch to come back online after reboot. Where a release can
    drop the passwords (a switch with a backup slot), ``_SignInRefusedError``
    after a few refused sign-ins in a row: more could lock the account."""
    start = time.time()
    counts_refusals = _has_backup_slot(get_driver(device_type))
    refused, last_error = 0, ""

    while (time.time() - start) < max_wait:
        elapsed = int(time.time() - start)
        if elapsed % 60 < check_interval:
            await _emit(campaign_id, dev_id, "dim", f"Waiting for reboot... ({elapsed}s elapsed)", host=ip)

        try:
            conn = await _connect_device(ip, credentials, options, retries=1, device_type=device_type)
            return conn
        except Exception as exc:
            last_error = str(exc)
            if counts_refusals:
                refused = refused + 1 if isinstance(exc.__cause__, NetmikoAuthenticationException) else 0
                if refused >= _SIGN_IN_TRIES:
                    raise _SignInRefusedError from exc
            await asyncio.sleep(check_interval)

    if counts_refusals and last_error:
        await _emit(campaign_id, dev_id, "warn", f"The last try to sign in: {last_error}", host=ip)
    return None


SECOND_BOOT_READ_INTERVAL = 30


async def _stays_up(conn, driver: Driver) -> bool:
    """Whether the switch answered on this one session for the whole of
    ``upgrade_second_boot_wait``: a restart ends the session, so no uptime has
    to be read. Reading also keeps the session from idling out."""
    for _ in range(math.ceil(driver.upgrade_second_boot_wait / SECOND_BOOT_READ_INTERVAL)):
        await asyncio.sleep(SECOND_BOOT_READ_INTERVAL)
        try:
            await asyncio.to_thread(conn.send_command, driver.show_version_command(), read_timeout=60)
        except Exception as exc:
            LOGGER.info("upgrades: session lost after the reload: %s", type(exc).__name__)
            return False
    return True


async def _wait_for_second_boot(
    conn, ip, credentials, options, give_up: float, check_interval, campaign_id, dev_id, device_type
):
    """``conn``, or the session opened after the switch restarted once more,
    when it stayed up on it; None when it did not until ``give_up``."""
    driver = get_driver(device_type)
    minutes = math.ceil(driver.upgrade_second_boot_wait / 60)
    text = f"The switch answers. It may restart once more by itself, so it is watched for {minutes} minutes..."
    await _emit(campaign_id, dev_id, "info", text, host=ip)
    while not await _stays_up(conn, driver):
        await _disconnect_quietly(conn, ip)
        await _emit(campaign_id, dev_id, "info", "The session closed: waiting for the switch again...", host=ip)
        conn = await _wait_for_reboot(
            ip,
            credentials,
            options,
            give_up - time.time(),
            check_interval,
            campaign_id,
            dev_id,
            device_type=device_type,
        )
        if conn is None:
            return None
    return conn


async def _wait_for_upgraded_switch(
    ip, credentials, options, max_wait, check_interval, campaign_id, dev_id, device_type="cisco_xe"
):
    """``_wait_for_reboot``, and where the switch says how its install stands,
    until that no longer runs: it can answer on the old release first. One that
    may restart twice has to stay up as well (``_wait_for_second_boot``)."""
    give_up = time.time() + max_wait
    left = max_wait
    while True:
        conn = await _wait_for_reboot(
            ip, credentials, options, left, check_interval, campaign_id, dev_id, device_type=device_type
        )
        if conn is not None and get_driver(device_type).upgrade_second_boot_wait:
            return await _wait_for_second_boot(
                conn, ip, credentials, options, give_up, check_interval, campaign_id, dev_id, device_type
            )
        if conn is None or await _read_install_status(conn, device_type) not in ("running", "lost"):
            return conn
        left = give_up - time.time()
        if left <= check_interval:
            return conn
        await _emit(campaign_id, dev_id, "dim", "The switch answers, but its install still runs - waiting...", host=ip)
        await _disconnect_quietly(conn, ip)
        await asyncio.sleep(check_interval)


def _extract_version(image_name):
    """Extract version from image filename. e.g. cat9k_iosxe.17.15.05.SPA.bin -> 17.15.05"""
    match = re.search(r"(\d+\.\d+\.\d+)", image_name)
    return match.group(1) if match else None
