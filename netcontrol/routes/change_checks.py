"""Design checks around a change: run the checks that cover a deployment's
or an upgrade campaign device's hosts before and after it, keep both runs
and say what newly fails (``netcontrol/design_change.py`` decides that).

Used by ``netcontrol/routes/deployments.py`` and
``netcontrol/routes/upgrades.py``; it has no route of its own. The two show
the comparison through ``shown``.

A design check reads stored data, so each run first reads the changed
devices once more (``refresh_hosts`` with the change's credential, or
``refresh_on_session`` on the session an upgrade holds: the read of the
"All other devices (SSH)" collection) and then evaluates
(``design_checks.evaluate_covering``). A reading of a changed device that is
older than the run is not that run's: its subject is *not read*. Nothing of
the check itself is written: its results, history and alert stay the
schedule's.

Neither run ever stops the change or raises: one that fails is logged, and
the comparison then says that nothing was compared. The run before a change
is stored before the change starts, so a server that restarts partway leaves
either that run (the comparison is made when the change is verified again)
or none (nothing is compared, and nothing is blamed).

Who reads it: whoever may read the deployment or the campaign. A caller
limited to some inventory groups gets only the subjects whose devices are
all theirs; one without the ``monitoring`` feature (the design checks') gets
the counts and no check.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import routes.database as db
from fastapi import Request

from netcontrol import design_change as change
from netcontrol.object_scope import request_scope
from netcontrol.routes.shared import caller_features
from netcontrol.service_status import parse_utc
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.change_checks")

FEATURE = "monitoring"


async def refresh_hosts(host_ids: list[int], credential: dict, *, deferred: bool) -> dict[int, str | None]:
    """Read the inventory hosts once more and store what was read. Host id
    -> why it was not read (None: read). The hosts are read again from the
    inventory: time has passed since the change was started."""
    # Imported here: the collection pulls in the topology and its routes.
    from netcontrol.routes.inventory_collection import collect_for_change

    hosts = await db.get_hosts_by_ids(host_ids)
    login = {**credential, "secret": credential.get("secret") or ""}
    return await collect_for_change(hosts, login, deferred=deferred)


async def refresh_on_session(host_id: int, conn: Any, device_type: str) -> str | None:
    """Read one inventory host once more on a session the caller holds and
    keeps. Why it was not read, or None. The host is read from the
    inventory, whole: what is stored may rename it, and a row made up from
    a campaign device would write its gaps over the inventory's values."""
    from netcontrol.routes.inventory_collection import collect_on_session

    hosts = await db.get_hosts_by_ids([int(host_id)])
    if not hosts:
        return "The device is no longer in the inventory"
    return await collect_on_session(hosts[0], conn, device_type)


async def run(host_ids: list[int], since: datetime, *, keep: dict[int, set[str]] | None = None) -> dict[str, Any]:
    """One run, as a snapshot: the checks that cover ``host_ids`` on the
    stored data, where a reading of one of those hosts taken before
    ``since`` is not accepted."""
    # Imported here: the design check routes pull in the topology.
    from netcontrol.routes.design_checks import evaluate_covering

    changed = {int(host_id) for host_id in host_ids}
    now = datetime.now(UTC)
    found, names = await evaluate_covering(changed, now, keep=keep)
    checks = {
        check_id: {
            "name": entry["check"]["name"],
            "revision": entry["check"]["revision"],
            "subjects": {
                str(result["subject_key"]): change.subject(
                    result, accepted=entry["accepted"], changed=changed, since=since, names=names
                )
                for result in entry["results"]
            },
        }
        for check_id, entry in found.items()
    }
    return change.snapshot(checks, now)


def _subject(deployment_id: int | None, upgrade_device_id: int | None) -> dict[str, int | None]:
    return {"deployment_id": deployment_id, "upgrade_device_id": upgrade_device_id}


async def before_change(
    host_ids: list[int], since: datetime, *, deployment_id: int | None = None, upgrade_device_id: int | None = None
) -> dict[str, Any] | None:
    """Run the checks before the change and keep the run in place of the
    change's earlier one. ``since``: when the read of the devices for this
    run began. None, keeping nothing, when it failed: the change goes on and
    nothing will be compared. Never raises."""
    subject = _subject(deployment_id, upgrade_device_id)
    try:
        before = await run(host_ids, since)
        await db.store_change_design_before(before, datetime.now(UTC), **subject)
        return before
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the checks never stop a change
        LOGGER.warning("design checks before a change (%s) failed: %s", subject, type(exc).__name__)
        return None


async def after_change(
    host_ids: list[int],
    since: datetime | None,
    rule: change.DesignCheckRule,
    *,
    deployment_id: int | None = None,
    upgrade_device_id: int | None = None,
) -> dict[str, Any] | None:
    """Run the checks after the change, compare the run with the one kept
    before it and keep the comparison. ``since``: when the change began; a
    reading of a changed device from before it is not accepted. Left out, it
    is when the run before the change was kept (a caller that may come back
    after a restart: an upgrade's Verify), or now without one. None when it
    failed: nothing is judged. Never raises."""
    subject = _subject(deployment_id, upgrade_device_id)
    try:
        stored = await db.get_change_design_checks(**subject)
        before = (stored or {}).get("before")
        began = since or parse_utc((stored or {}).get("before_at")) or datetime.now(UTC)
        after = await run(host_ids, began, keep=change.kept_subjects(before))
        result = change.compare(before, after, rule)
        await db.store_change_design_result(result, datetime.now(UTC), **subject)
        return result
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the checks never stop a change
        LOGGER.warning("design checks after a change (%s) failed: %s", subject, type(exc).__name__)
        return None


async def shown(
    request: Request, *, deployment_id: int | None = None, upgrade_device_id: int | None = None
) -> dict[str, Any] | None:
    """The change's comparison as the caller may read it (module
    docstring); None when the change has none yet."""
    stored = await db.get_change_design_checks(**_subject(deployment_id, upgrade_device_id))
    result = (stored or {}).get("result")
    if result is None:
        return None
    scope = await request_scope(request)
    readable = None if scope.unrestricted else (await scope.reach()).read_hosts
    features = await caller_features(request)
    return change.visible(result, readable=readable, details=features is None or FEATURE in features)
