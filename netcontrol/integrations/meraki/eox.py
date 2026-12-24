"""Meraki hardware end of life: the end-of-sale and end-of-support status
the Dashboard reports per device, with no I/O.

One read feeds it: ``GET /organizations/{organizationId}/inventory/devices``,
whose rows carry ``eox`` (``status``: ``endOfSale``, ``endOfSupport`` or
``nearEndOfSupport``, null when none; ``endOfSaleAt`` and ``endOfSupportAt``),
asked with the ``eoxStatuses`` filter so only devices with a status come
back (Dashboard API v1 OpenAPI specification 1.77.0, read 2026-12-22; not
checked against a live organization). The collector keeps the reduced rows
(:func:`reduce`: serial and ``eox`` only, no order numbers or addresses) as
``org["inventory_eox"]``; :func:`by_serial` gives the status stored on a
device node (``hardware_eox``), which the software tracker carries on the
tracked device.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "LABELS",
    "ORG_KEY",
    "PARAMS",
    "STATUSES",
    "by_serial",
    "org_path",
    "reduce",
]

ORG_KEY = "inventory_eox"
_ORG_SUFFIX = "inventory/devices"
# The Dashboard's status -> the status stored on a node and a tracked device.
STATUSES = {
    "endOfSale": "end_of_sale",
    "endOfSupport": "end_of_support",
    "nearEndOfSupport": "near_end_of_support",
}
LABELS = {
    "end_of_sale": "End of sale",
    "end_of_support": "End of support",
    "near_end_of_support": "Near end of support",
}
# Only devices with a status; a Dashboard that ignores the filter answers the
# whole inventory, which reads the same (rows without a status are dropped).
PARAMS: dict[str, Any] = {"eoxStatuses[]": list(STATUSES)}


def org_path(org_path_base: str) -> str:
    return f"{org_path_base}/{_ORG_SUFFIX}"


def _day(value: Any) -> str:
    """``YYYY-MM-DD`` of a Dashboard timestamp, '' when it is not one."""
    text = str(value or "").strip()[:10]
    if len(text) == 10 and text[4] == "-" and text[7] == "-" and text.replace("-", "").isdigit():
        return text
    return ""


def reduce(rows: Any) -> list[dict[str, Any]]:
    """The inventory rows that carry a known status, as ``{"serial", "eox"}``:
    nothing else of the inventory is kept in the collection."""
    kept: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("eox"), dict):
            continue
        serial = str(row.get("serial") or "")
        eox = row["eox"]
        if not serial or eox.get("status") not in STATUSES:
            continue
        kept.append(
            {
                "serial": serial,
                "eox": {
                    "status": eox["status"],
                    "endOfSaleAt": eox.get("endOfSaleAt"),
                    "endOfSupportAt": eox.get("endOfSupportAt"),
                },
            }
        )
    return kept


def by_serial(rows: Any) -> dict[str, dict[str, str]]:
    """``serial -> {"status", "end_of_sale", "end_of_support"}`` of the kept
    rows (dates as ``YYYY-MM-DD``, '' when not given). A collection made
    before the read existed has no rows: an empty map."""
    found: dict[str, dict[str, str]] = {}
    for row in reduce(rows):
        eox = row["eox"]
        found[row["serial"]] = {
            "status": STATUSES[eox["status"]],
            "end_of_sale": _day(eox.get("endOfSaleAt")),
            "end_of_support": _day(eox.get("endOfSupportAt")),
        }
    return found
