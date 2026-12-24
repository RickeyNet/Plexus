"""Camera and generic diagnostics added to the Meraki evidence of an alert.

``attach`` adds ``device`` to each matched alert of a camera, a Systems
Manager device or a product type Plexus does not know yet
(``device_diagnostics``): what the Meraki alert itself carries. Nothing is
called live and nothing is cached. Nothing here raises or changes whether an
alert is raised, muted or notified.
"""

from __future__ import annotations

from netcontrol.integrations.meraki import device_diagnostics as dd
from netcontrol.routes.meraki_wireless_diagnostics import _serial_of
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki_device_diagnostics")


async def attach(entity: dict, result: dict, org_ref: int) -> dict:
    """Add ``device`` to each camera, Systems Manager or unknown-type match
    of ``result``; returns ``result``. Never raises."""
    try:
        for match in result.get("matches") or []:
            if dd.wants_device(match, entity) and (serial := _serial_of(match, entity)):
                match["device"] = dd.diagnosis(match, serial, dd.family_of(match, entity))
    except Exception as exc:  # noqa: BLE001 - the evidence goes out without diagnostics
        LOGGER.warning("meraki device diagnostics: not added: %s", type(exc).__name__)
    return result
