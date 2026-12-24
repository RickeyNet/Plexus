"""What an Azure Backup failure alert says, for the alert page
(``backup_failure`` of ``GET /api/monitoring/alerts/{id}``): the stored
vendor alert row an Azure vendor alert was raised for, shaped by
``azure.alerts.backup_evidence``. Read-only."""

from __future__ import annotations

from typing import Any

import routes.database as db

from netcontrol.integrations.azure import alerts as azure_alerts
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.azure_backup_evidence")

_VENDOR_TYPE = "vendor_alert"
_KEY_PREFIX = "vendor_alert:azure:"


async def alert_evidence(alert: dict, readable_hosts: frozenset[int] | None = None) -> dict[str, Any] | None:
    """The backup failure detail of an Azure vendor alert; ``None`` for any
    other alert, a row no longer stored, one that is not a backup failure, or
    one on a host the caller cannot read."""
    key = str(alert.get("dedup_key") or "")
    if alert.get("alert_type") != _VENDOR_TYPE or not key.startswith(_KEY_PREFIX):
        return None
    try:
        row = await db.get_vendor_alert("azure", key.removeprefix("vendor_alert:"))
    except Exception as exc:  # noqa: BLE001 - the page shows the alert without it
        LOGGER.warning("azure backup evidence: alert row not read: %s", type(exc).__name__)
        return None
    if row is None:
        return None
    if readable_hosts is not None and (row.get("host_id") is None or int(row["host_id"]) not in readable_hosts):
        return None
    return azure_alerts.backup_evidence(row.get("detail"), str(row.get("started_at") or ""))
