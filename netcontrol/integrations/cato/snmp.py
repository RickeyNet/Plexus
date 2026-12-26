"""Cato Socket state over SNMP (the Cato private MIB).

The monitoring poll calls ``read_socket_status`` for a host of type
``cato_socket`` (``netcontrol/routes/monitoring.py``) and stores the result as
the host's vendor status (``host_vendor_status``, shown on the device page),
the way ``netcontrol/integrations/apc/snmp.py`` does for a UPS. CPU, memory,
uptime and interfaces come from the standard MIBs through the ``cato_socket``
metrics profile, not from here.

Only OIDs confirmed from Cato's own page or a live walk may be listed in
``SCALAR_OIDS`` and ``WAN_LINK_COLUMNS``. None is confirmed yet (the page
"SNMP MIB files and supported OIDs" was not readable; see
``docs/superpowers/specs/2026-12-21-cato-socket-snmp-design.md``), so both are
empty and the reader asks the Socket for nothing and returns ``{}``. The
parser and reader are table-driven: confirming an OID is one dict entry
(``key -> OID``, with its type and unit in a comment) and no other change.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from netcontrol.routes.snmp import _snmp_str, real_serial
from netcontrol.snmp_health import get_all

STATUS_KIND = "cato_socket"
RESULT_KEY = "cato_socket"

# Scalar objects: key -> OID without the ".0" instance. Recognised keys:
# "version", "serial", "ha_role", "ha_state", "cloud_tunnel_state".
SCALAR_OIDS: dict[str, str] = {}
# The WAN link table: the entry OID and its columns (key -> column number).
WAN_LINK_ENTRY_OID = ""
WAN_LINK_COLUMNS: dict[str, int] = {}
TABLE_MAX_ROWS = 256

_TEXT_KEYS = ("version", "ha_role", "ha_state", "cloud_tunnel_state")

WalkTable = Callable[..., Awaitable[tuple[dict, bool]]]


def _text(raw: Any) -> str:
    return _snmp_str(raw).strip() if raw is not None else ""


def _wan_links(rows: dict[str, Any], entry_oid: str, columns: dict[str, int]) -> list[dict[str, Any]]:
    """The walked WAN link rows as one dict per row index, in index order."""
    by_column = {f"{entry_oid}.{number}.": key for key, number in columns.items()}
    links: dict[str, dict[str, Any]] = {}
    for oid, value in rows.items():
        oid = str(oid).lstrip(".")
        for prefix, key in by_column.items():
            if oid.startswith(prefix):
                links.setdefault(oid[len(prefix) :], {"index": oid[len(prefix) :]})[key] = _text(value)
    return [links[index] for index in sorted(links, key=lambda i: [int(p) if p.isdigit() else 0 for p in i.split(".")])]


def parse_socket_status(
    values: dict[str, Any],
    wan_rows: dict[str, Any] | None = None,
    *,
    entry_oid: str = WAN_LINK_ENTRY_OID,
    columns: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The Socket state from the read scalars (key -> raw value) and the
    walked WAN link table (``{oid: value}``). ``{}`` when the Socket answered
    none of the objects. An object it did not answer is left out, never 0 or
    a guess: an older Socket answers fewer objects."""
    status: dict[str, Any] = {}
    for key in _TEXT_KEYS:
        text = _text(values.get(key))
        if text:
            status[key] = text
    serial = real_serial(values.get("serial"))
    if serial:
        status["serial"] = serial
    links = _wan_links(wan_rows, entry_oid, columns or WAN_LINK_COLUMNS) if wan_rows and entry_oid else []
    if links:
        status["wan_links"] = links
    return status


async def read_socket_status(
    get: Callable[[tuple[str, ...]], Awaitable[dict]],
    walk_table: WalkTable,
    *,
    scalar_oids: dict[str, str] | None = None,
    entry_oid: str = WAN_LINK_ENTRY_OID,
    columns: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Read and parse the Socket state with the poll's SNMP requests:
    ``get(instance oids) -> {oid: value}`` and ``walk_table(oid, cap) ->
    ({oid: value}, ran to its end)``. ``{}`` when no OID is confirmed, or the
    scalar GET went unanswered (the table is then not asked for)."""
    oids = SCALAR_OIDS if scalar_oids is None else scalar_oids
    cols = WAN_LINK_COLUMNS if columns is None else columns
    values: dict[str, Any] = {}
    if oids:
        keys = list(oids)
        answers = await get_all(get, [f"{oids[key]}.0" for key in keys])
        if not answers:
            return {}
        values = {key: answers.get(f"{oids[key]}.0") for key in keys}
    rows: dict[str, Any] | None = None
    if entry_oid and cols:
        walked, complete = await walk_table(entry_oid, TABLE_MAX_ROWS)
        rows = walked if complete else None
    return parse_socket_status(values, rows, entry_oid=entry_oid, columns=cols)


def host_identity(status: dict[str, Any]) -> tuple[str, str, str]:
    """The (model, software version, serial) a Socket state gives its host.
    The private MIB names no model, so the model stays as it was."""
    return "", str(status.get("version") or ""), str(status.get("serial") or "")
