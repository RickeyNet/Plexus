"""Capturing the notices of down alerts stored for their outage cause."""

from __future__ import annotations

import routes.db.monitoring as db_monitoring


def capture_stored_notices(monkeypatch, capture) -> None:
    """Hand ``capture`` the notice of a site, WAN uplink or WAN appliance alert
    with no inventory host that is stored for its outage cause: it goes through
    the alert-created hook, not ``notification_channels.on_alert_created``."""

    async def _stored(event: dict) -> None:
        if event.get("subject_kind") == "entity" and event.get("outage_cause"):
            await capture(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _stored)
