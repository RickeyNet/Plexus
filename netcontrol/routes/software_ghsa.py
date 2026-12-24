"""The GitHub security advisory sync of the software tracker
(docs/software-versions.md, docs/app-monitoring.md).

Turned on with the software setting ``ghsa_enabled`` (off by default, like
the Cisco PSIRT sync), it lists the published repository security
advisories of the applications Plexus monitors over their own API
(``netcontrol.integrations.apps.advisories``: Home Assistant, Jellyfin),
without a token, once every ``RUN_INTERVAL_SECONDS`` from the software
refresh loop or on demand (``POST /api/software/ghsa/sync``, admin).

Each mapped advisory is upserted by its id (source ``github-ghsa``). An
advisory of the source that a repository listed successfully no longer
reports (withdrawn, deleted, or no longer mappable) keeps its record but
matches nothing any more (its affected versions are emptied), so its
alerts resolve, as the OPNsense audit's do. A repository that could not be
listed changes nothing. The alerts are then evaluated the normal way.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol.integrations.apps import advisories as ghsa
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.software")

RUN_INTERVAL_SECONDS = 24 * 60 * 60
SETTING_DEFAULTS = {"ghsa_enabled": "false"}
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_lock = asyncio.Lock()
# Injectable for tests (httpx.MockTransport).
TRANSPORT: Any = None

Evaluate = Callable[..., Awaitable[dict[str, Any]]]


def _enabled(raw: dict[str, str]) -> bool:
    return str(raw.get("ghsa_enabled") or "").strip().lower() in ("1", "true", "yes", "on")


def public_settings(raw: dict[str, str]) -> dict[str, Any]:
    """The GitHub advisory part of the software settings view."""
    return {
        "ghsa_enabled": _enabled(raw),
        "ghsa_repositories": ghsa.repositories(),
        "ghsa_last_sync_at": raw.get("ghsa_last_sync_at") or "",
        "ghsa_last_sync_status": raw.get("ghsa_last_sync_status") or "",
        "ghsa_last_sync_message": raw.get("ghsa_last_sync_message") or "",
        "ghsa_running": _lock.locked(),
    }


ADVISORY_SOURCE = ghsa.ADVISORY_SOURCE
LAST_SUCCESS = "ghsa_last_success_at"


def platforms() -> frozenset[str]:
    """The tracker platforms the listed repositories feed."""
    return frozenset(platform for repo in ghsa.repositories() for platform in ghsa.platforms_of(repo))


def last_success_at(raw: dict[str, str]) -> str:
    """When the last sync that listed a repository started, or ``""``. A
    sync stored before that time was kept counts when it did not fail."""
    if raw.get(LAST_SUCCESS):
        return raw[LAST_SUCCESS]
    listed = raw.get("ghsa_last_sync_status") in ("completed", "partial")
    return (raw.get("ghsa_last_sync_at") or "") if listed else ""


def settings_update(enabled: bool | None) -> dict[str, str]:
    return {} if enabled is None else {"ghsa_enabled": "true" if enabled else "false"}


def scheduled_run_due(raw: dict[str, str], now: datetime | None = None) -> bool:
    """Turned on, not running, and never synced or synced
    ``RUN_INTERVAL_SECONDS`` ago."""
    if not _enabled(raw) or _lock.locked():
        return False
    last = raw.get("ghsa_last_sync_at") or ""
    try:
        last_at = datetime.strptime(last, _TIME_FORMAT).replace(tzinfo=UTC) if last else None
    except ValueError:
        last_at = None
    return last_at is None or ((now or datetime.now(UTC)) - last_at).total_seconds() >= RUN_INTERVAL_SECONDS


async def _withdraw(repo: str, current: set[str]) -> int:
    """Empty the affected versions of the stored advisories of ``repo``'s
    platforms that its listing no longer gives."""
    platforms = ghsa.platforms_of(repo)
    withdrawn = 0
    for existing in await db.list_software_advisories():
        if (
            existing.get("source") != ghsa.ADVISORY_SOURCE
            or existing.get("platform") not in platforms
            or existing["advisory_id"] in current
            or not existing.get("affected_versions")
        ):
            continue
        await db.upsert_software_advisory({**existing, "affected_versions": []})
        withdrawn += 1
    return withdrawn


async def sync(evaluate: Evaluate) -> dict[str, Any]:
    """List and store the advisories of every repository, then evaluate the
    alerts. Raises ``RuntimeError`` when a sync is already running."""
    if _lock.locked():
        raise RuntimeError("A GitHub advisory sync is already running")
    async with _lock:
        started = datetime.now(UTC).strftime(_TIME_FORMAT)
        upserted = withdrawn = skipped = 0
        errors: list[str] = []
        for repo in ghsa.repositories():
            try:
                listed = await ghsa.fetch_repository_advisories(repo, transport=TRANSPORT)
            except ghsa.GithubAdvisoryError as exc:
                errors.append(str(exc))
                continue
            mapped, unmapped = ghsa.map_advisories(repo, listed)
            skipped += unmapped
            for advisory in mapped:
                existing = await db.get_software_advisory(advisory["advisory_id"])
                # An administrator's switch is kept; the feed decides the rest.
                enabled = existing.get("enabled", True) if existing else True
                await db.upsert_software_advisory({**advisory, "enabled": enabled})
                upserted += 1
            withdrawn += await _withdraw(repo, {a["advisory_id"] for a in mapped})
        alerts = await evaluate(notify=True) if upserted or withdrawn else None
        if not errors:
            status = "completed"
        else:
            status = "failed" if len(errors) == len(ghsa.repositories()) else "partial"
        message = f"{upserted} advisory(ies) stored, {withdrawn} withdrawn, {skipped} range(s) not mappable"
        if errors:
            message += "; " + "; ".join(errors[:3])
        await db.set_software_settings(
            {
                "ghsa_last_sync_at": started,
                "ghsa_last_sync_status": status,
                "ghsa_last_sync_message": message[:500],
                **({LAST_SUCCESS: started} if status != "failed" else {}),
            }
        )
        if errors:
            LOGGER.warning("software: GitHub advisory sync %s: %s", status, "; ".join(errors[:3]))
        return {
            "status": status,
            "upserted": upserted,
            "withdrawn": withdrawn,
            "unmapped": skipped,
            "errors": errors,
            "alerts": alerts,
            "message": message,
        }
