"""How an inventory host is monitored: its *monitoring mode*.

The inventory holds every device; the mode says which of them the monitoring
poller works on, and how (docs/monitoring.md, "Monitoring mode per group and
host"):

- ``full``: pinged, read over SNMP when an SNMP profile applies and over SSH
  when a credential does. What every host did before modes existed, and the
  default of every group.
- ``ping``: pinged only (ICMP), whatever SNMP profile or credential applies:
  the poll of a host whose device type is ``icmp_only``.
- ``source``: not polled. Its up/down comes from the topology source device
  it was imported from (``hosts.source_provider`` / ``source_org_ref`` /
  ``source_device_id``: a ``topology_entity_state`` device row of any
  provider, Meraki, Cato, FMC, Panorama, Appgate, OPNsense, AWS, Azure or
  GCP). A ``source`` host with no such link is treated as ``off`` and the
  UI says "no source link".
- ``off``: an inventory record only: never polled, never reported down, no
  alert, not counted on the dashboard or in availability.

A group stores its mode (``inventory_groups.monitoring_mode``, migration
0167, ``full`` on existing groups); a host stores its own or NULL to use its
group's. A sub-group does not inherit its parent's mode (the rule of the
poll interval, ``netcontrol.poll_schedule``).

A standing choice not to monitor a kind of device (``monitoring_kind_rules``,
``routes.db.monitoring_kinds``) makes every host of that kind ``off``,
whatever its own or its group's mode, until the choice is turned off.

Pure: no database and no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netcontrol.poll_schedule import SOURCE_GROUP, SOURCE_HOST

MODE_FULL = "full"
MODE_PING = "ping"
MODE_SOURCE = "source"
MODE_OFF = "off"
MODES: tuple[str, ...] = (MODE_FULL, MODE_PING, MODE_SOURCE, MODE_OFF)
DEFAULT_MODE = MODE_FULL

# A ``ping`` host is polled as a host of this device type (ICMP only: no
# SNMP walk, no SSH session, a failed ping fails the poll).
PING_ONLY_DEVICE_TYPE = "icmp_only"

# What the Devices tab says monitors a host (``monitored_by``).
BY_POLL = "poll"  # the central poller
BY_REMOTE = "remote"  # a remote poller
BY_PING = "ping"  # the central poller, ping only
BY_SOURCE = "source"  # the topology source it was imported from
BY_OFF = "off"  # nothing
# The mode's source when a standing choice for the host's kind sets it.
SOURCE_KIND = "kind"
MONITORED_BY: tuple[str, ...] = (BY_POLL, BY_REMOTE, BY_PING, BY_SOURCE, BY_OFF)

# The topology entity state of a ``source`` host as its poll status on the
# dashboard: ``degraded`` is up (the availability tracker counts it as
# available), ``unknown`` (not collected, missing from the last collection)
# is neither up nor down.
_ENTITY_POLL_STATUS = {"up": "ok", "degraded": "ok", "down": "error"}

_MODE_ERROR = "Monitoring mode must be one of: " + ", ".join(MODES)


def stored_mode(value: object) -> str | None:
    """A stored mode as one of ``MODES``; None for NULL, empty or unknown
    text (an unknown stored value is treated as unset, never as ``off``)."""
    text = str(value or "").strip().lower()
    return text if text in MODES else None


def validate_mode(value: object, *, allow_inherit: bool) -> str | None:
    """A mode from the API: one of ``MODES``, or None (inherit the group's)
    for null or an empty string when ``allow_inherit`` (a host). Raises
    ``ValueError`` with the message to show otherwise."""
    if value is None or value == "":
        if allow_inherit:
            return None
        raise ValueError(_MODE_ERROR)
    if not isinstance(value, str) or value.strip().lower() not in MODES:
        raise ValueError(_MODE_ERROR)
    return value.strip().lower()


def effective_mode(host_mode: object, group_mode: object, kind_off: object = False) -> tuple[str, str]:
    """The mode a host is monitored in and where it comes from (``kind``, a
    standing choice for its kind, ``kind_off``; else ``host`` or ``group``,
    the sources of ``poll_schedule.effective_interval``)."""
    if kind_off:
        return MODE_OFF, SOURCE_KIND
    own = stored_mode(host_mode)
    if own is not None:
        return own, SOURCE_HOST
    return stored_mode(group_mode) or DEFAULT_MODE, SOURCE_GROUP


def is_polled(mode: str) -> bool:
    """Whether a host in ``mode`` is polled (centrally or by a remote poller)."""
    return mode in (MODE_FULL, MODE_PING)


def has_source_link(host: Mapping[str, Any]) -> bool:
    """Whether a host row carries a topology source link."""
    return bool(str(host.get("source_provider") or "").strip()) and bool(
        str(host.get("source_device_id") or "").strip() and host.get("source_org_ref") is not None
    )


def source_key(host: Mapping[str, Any]) -> tuple[str, int, str] | None:
    """``(provider, org_ref, device id)`` of a host's source link, or None."""
    if not has_source_link(host):
        return None
    try:
        org_ref = int(host["source_org_ref"])
    except TypeError, ValueError:
        return None
    return str(host["source_provider"]).strip(), org_ref, str(host["source_device_id"]).strip()


def monitored_by(mode: str, *, remote: bool) -> str:
    """What monitors a host in ``mode`` (``MONITORED_BY``); ``remote``: an
    enabled remote poller is assigned to it."""
    if mode == MODE_OFF:
        return BY_OFF
    if mode == MODE_SOURCE:
        return BY_SOURCE
    if remote:
        return BY_REMOTE
    return BY_PING if mode == MODE_PING else BY_POLL


def entity_poll_status(state: object) -> str:
    """The poll status a ``source`` host shows for its entity's state:
    ``ok`` (up or degraded), ``error`` (down) or ``unknown``."""
    return _ENTITY_POLL_STATUS.get(str(state or ""), "unknown")


def ping_only_target(host: dict, snmp_cfg: Mapping[str, Any]) -> tuple[dict, dict]:
    """The poll target of a ``ping`` host: polled as an ``icmp_only``
    device (no SNMP, no SSH; a failed ping fails the poll) with SNMP off.
    The host's own device type is kept under ``inventory_device_type``."""
    target = {**host, "inventory_device_type": host.get("device_type"), "device_type": PING_ONLY_DEVICE_TYPE}
    return target, {**snmp_cfg, "enabled": False}
