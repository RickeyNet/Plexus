"""Sensor diagnostics added to the Meraki evidence of an availability alert.

``attach`` adds ``sensor`` to each matched MT alert of
``meraki_incident_evidence.alert_evidence``: the sensor, its reading, unit,
threshold and observation time as the Meraki alert carries them
(``sensor_diagnostics``). Nothing is called live and nothing is cached.
Nothing here raises or changes whether an alert is raised, muted or notified.
"""

from __future__ import annotations

from netcontrol.integrations.meraki import sensor_diagnostics as sd
from netcontrol.integrations.meraki.incident_match import product_family
from netcontrol.routes.meraki_wireless_diagnostics import _serial_of
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.meraki_sensor_diagnostics")


def _is_sensor(match: dict, entity: dict) -> bool:
    return product_family(match.get("product_type"), match.get("device_model"), entity.get("model")) == "sensor"


async def attach(entity: dict, result: dict, org_ref: int) -> dict:
    """Add ``sensor`` to each MT match of ``result``; returns ``result``.
    Never raises."""
    try:
        for match in result.get("matches") or []:
            if _is_sensor(match, entity) and (serial := _serial_of(match, entity)):
                match["sensor"] = sd.diagnosis(match, serial)
    except Exception as exc:  # noqa: BLE001 - the evidence goes out without diagnostics
        LOGGER.warning("meraki sensor diagnostics: not added: %s", type(exc).__name__)
    return result
