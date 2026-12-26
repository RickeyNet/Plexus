"""The standing "do not monitor this kind of device" choices of inventory
hosts, as the SQL that matches them (storage and writes:
``routes.db.monitoring_modes``).

A choice (table ``monitoring_kind_rules``, migration 0247) names a device
type, a device category, a model, or several of them; a host matches when it
has every one the choice sets (``''`` is not set; the model in any case).
Matching is done on every read, so a host added later matches and nothing is
stored on the host.

This module imports no other ``routes.db`` module, so any of them can use it.
"""

from __future__ import annotations


def kind_match_sql(rule: str) -> str:
    """Whether host ``h`` is of the kind of the choice row aliased ``rule``."""
    return (
        f"({rule}.device_type = '' OR {rule}.device_type = h.device_type) "
        f"AND ({rule}.device_category = '' OR {rule}.device_category = h.device_category) "
        f"AND ({rule}.model = '' OR LOWER({rule}.model) = LOWER(h.model))"
    )


# Host ``h`` is of a kind a choice that is on leaves unmonitored.
KIND_OFF_SQL = (
    "EXISTS (SELECT 1 FROM monitoring_kind_rules mm_k WHERE mm_k.enabled <> 0 "
    f"AND {kind_match_sql('mm_k')})"
)
