"""Meraki hardware end of support, as generated advisories, with no I/O.

A device whose Meraki ``hardware_eox`` status is ``end_of_support``
(``netcontrol.integrations.meraki.eox``) gets one advisory of the source
``hardware`` scoped to that device, so the software tracker alerts on it like
any advisory. It names every version: a firmware change neither closes the
alert nor raises it again.
"""

from __future__ import annotations

import re
from typing import Any

from netcontrol.integrations.software.versions import EVERY_VERSION

__all__ = ["ADVISORY_PREFIX", "ADVISORY_SOURCE", "hardware_advisories", "hardware_advisory_id"]

ADVISORY_SOURCE = "hardware"
ADVISORY_PREFIX = f"{ADVISORY_SOURCE}:"
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")


def hardware_advisory_id(device_key: str) -> str:
    return f"{ADVISORY_PREFIX}end_of_support:{_ID_UNSAFE.sub('-', device_key)}"[:120]


def hardware_advisories(devices: list[dict]) -> list[dict[str, Any]]:
    """The advisories of the devices (``device_key``, ``name``, ``model``,
    ``platform``, ``hardware_eox``) that have reached end of support."""
    advisories: list[dict[str, Any]] = []
    for device in devices:
        eox = device.get("hardware_eox")
        if not isinstance(eox, dict) or eox.get("status") != "end_of_support" or not device.get("device_key"):
            continue
        name = device.get("name") or device["device_key"]
        model = device.get("model") or "unknown model"
        ended = str(eox.get("end_of_support") or "")
        advisories.append(
            {
                "advisory_id": hardware_advisory_id(str(device["device_key"])),
                "source": ADVISORY_SOURCE,
                "title": f"Hardware end of support: {name}",
                "severity": "high",
                "cvss": None,
                "platform": device.get("platform") or "",
                "product_match": "",
                "affected_versions": [EVERY_VERSION],
                "fixed_versions": [],
                "cves": [],
                "device_keys": [str(device["device_key"])],
                "url": "",
                "published": ended,
                "summary": f"{name} ({model}) has reached end of hardware support"
                + (f" ({ended})" if ended else "")
                + ", as the Meraki Dashboard reports it.",
                "enabled": True,
            }
        )
    return advisories
