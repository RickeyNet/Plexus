"""Cato Socket identity, WAN interfaces and Cloud tunnels over SNMP.

CATO-SOCKET-MIB (revision 202611160000Z) uses IF-MIB ifIndex for interfaces,
but a separate hash for each tunnel. The agent currently returns role 3 and
health 1 for every Socket. Neither these nor the tunnel codes have a published
state mapping. Keep the codes for display; the Cato API owns availability.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any, TypeGuard

from netcontrol.routes.snmp import real_serial, snmp_int
from netcontrol.snmp_health import Get, get_all, table_rows, text

STATUS_KIND = "cato_socket"
RESULT_KEY = "cato_socket"

# Cato, SNMP MIB Files and Supported OIDs, Socket Identity and Status:
# https://knowledge.catonetworks.com/docs/ar/snmp-mib-files-and-supported-oids
# CATO-SOCKET-MIB.mib: socketInfo objects, without the scalar .0 instance.
SCALAR_OIDS = {
    "serial": "1.3.6.1.4.1.64366.1.1.3",  # socketSerial, DisplayString
    "version": "1.3.6.1.4.1.64366.1.1.4",  # socketFirmwareVersion, DisplayString
    "ha_role": "1.3.6.1.4.1.64366.1.1.6",  # socketRole, Integer32 code
    "ha_state": "1.3.6.1.4.1.64366.1.1.9",  # socketHealthState, Integer32 code
}

# CATO-SOCKET-MIB.mib, socketIfExtEntry (indexed by socketIfIndex):
# https://knowledge.catonetworks.com/docs/pt-br/snmp-mib-files-and-supported-oids
WAN_LINK_ENTRY_OID = "1.3.6.1.4.1.64366.1.2.1.1"
WAN_LINK_COLUMNS = {
    "destination": 2,  # socketIfDestination, DisplayString
    "outlet_id": 3,  # socketIfWanOutletId, DisplayString
    "state": 4,  # socketIfState, DisplayString (may be a description)
}

# CATO-SOCKET-MIB.mib, socketTunnelEntry (indexed by socketTunnelIndex).
TUNNEL_ENTRY_OID = "1.3.6.1.4.1.64366.1.3.1.1"
TUNNEL_COLUMNS = {
    "if_index": 2,  # socketTunnelIfIndex, Gauge32
    "status_code": 3,  # socketTunnelStatusCode, Integer32 (0 when absent)
}
TABLE_MAX_ROWS = 256
WalkTable = Callable[[str, int], Awaitable[tuple[dict, bool]]]

WAN_DOWN = "cato_wan_links_down"
ALERT_WAN_DOWN = "cato_wan_down"
METRICS = (WAN_DOWN,)
SERIES_METRICS = (*METRICS, "cato_wan_up")


def _decimal(value: Any, bits: int, *, allow_zero: bool = False) -> TypeGuard[str]:
    """Canonical decimal strings: one spelling per index, exact Counter64s."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= 20
        and value.isascii()
        and value.isdecimal()
        and (not value.startswith("0") or (allow_zero and value == "0"))
        and int(value) < 2**bits
    )


def _code(value: Any) -> bool:
    return type(value) is int and -(2**31) <= value < 2**31


def _display(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 255 and bool(value.strip()) and "\x00" not in value


def _is_wan(fields: dict[str, Any]) -> bool:
    # An outlet identifies a WAN port even without a destination. Never
    # infer one from a state description, or include an explicit LAN port.
    role = fields.get("destination", "").upper().split("_")
    return "LAN" not in role and bool(fields.get("outlet_id") or "WAN" in role)


def valid_status(status: Any) -> bool:
    """Check remote and previously stored data before trusting its shape."""
    if not isinstance(status, dict) or status.keys() - SCALAR_OIDS.keys() - {"wan_links", "cloud_tunnels"}:
        return False
    for field in ("version", "serial"):
        if field in status and not _display(status[field]):
            return False
    for field in ("ha_role", "ha_state"):
        if field in status and not _code(status[field]):
            return False
    for table in ("wan_links", "cloud_tunnels"):
        rows = status.get(table, [])
        if not isinstance(rows, list) or len(rows) > TABLE_MAX_ROWS:
            return False
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                return False
            index = row.get("index")
            if not _decimal(index, 31 if table == "wan_links" else 32) or index in seen:
                return False
            seen.add(index)
            if table == "cloud_tunnels":
                if row.keys() - TUNNEL_COLUMNS.keys() - {"index"} or not _code(row.get("status_code")):
                    return False
                if "if_index" in row and not _decimal(row["if_index"], 31):
                    return False
                continue
            if row.keys() - WAN_LINK_COLUMNS.keys() - {"index", "oper_state", "in_octets", "out_octets"}:
                return False
            if any(key in row and not _display(row[key]) for key in WAN_LINK_COLUMNS) or not _is_wan(row):
                return False
            if "oper_state" in row and row["oper_state"] not in ("up", "down"):
                return False
            for field in ("in_octets", "out_octets"):
                if field in row and not _decimal(row[field], 64, allow_zero=True):
                    return False
    return True


def exclude_interfaces(status: dict[str, Any], skipped: set[str]) -> None:
    """Drop only known exclusions, never treat an absent IF-MIB row as skipped."""
    for table, column in (("wan_links", "index"), ("cloud_tunnels", "if_index")):
        if table in status:
            status[table] = [row for row in status[table] if row.get(column) not in skipped]


def measured_wan_indexes(status: dict[str, Any] | None) -> set[str]:
    """Ports with enough evidence to raise or retire a WAN warning."""
    return {link["index"] for link in (status or {}).get("wan_links", []) if "oper_state" in link}


def interface_reading(admin: int, oper: int, in_octets: int | None, out_octets: int | None) -> dict[str, str]:
    """Reuse the poll's IF-MIB read. Only explicit up/down on an enabled
    interface is evidence for an alert (RFC 2863). Preserve Counter64 digits
    through JSON; the common interface pipeline handles rates and resets."""
    reading = {}
    if admin == 1 and oper in (1, 2):
        reading["oper_state"] = "up" if oper == 1 else "down"
    if in_octets is not None:
        reading["in_octets"] = str(in_octets)
    if out_octets is not None:
        reading["out_octets"] = str(out_octets)
    return reading


def parse_socket_status(
    values: dict[str, Any],
    wan_rows: dict[str, Any] | None = None,
    tunnel_rows: dict[str, Any] | None = None,
    *,
    interfaces: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Join the Socket's WAN ports to IF-MIB, leaving unread values out."""
    status: dict[str, Any] = {}
    if version := text(values.get("version")):
        status["version"] = version
    if serial := real_serial(values.get("serial")):
        status["serial"] = serial
    for key in ("ha_role", "ha_state"):
        if (code := snmp_int(values.get(key))) is not None:
            status[key] = code

    links = []
    for index, raw in table_rows(wan_rows, WAN_LINK_ENTRY_OID, WAN_LINK_COLUMNS).items():
        fields = {key: value for key, item in raw.items() if (value := text(item))}
        if not _is_wan(fields):
            continue
        links.append({"index": index, **fields, **(interfaces or {}).get(index, {})})
    if links:
        status["wan_links"] = links

    tunnels = []
    for index, raw in table_rows(tunnel_rows, TUNNEL_ENTRY_OID, TUNNEL_COLUMNS).items():
        code = snmp_int(raw.get("status_code"))
        if code is None:
            continue
        tunnel: dict[str, Any] = {"index": index, "status_code": code}
        if (parent := snmp_int(raw.get("if_index"))) is not None:
            tunnel["if_index"] = str(parent)
        tunnels.append(tunnel)
    if tunnels:
        status["cloud_tunnels"] = tunnels
    return status


async def read_socket_status(
    get: Get, walk_table: WalkTable, *, interfaces: dict[str, dict[str, str]] | None = None
) -> dict[str, Any]:
    """Skip both walks after a silent GET; discard each cut walk independently."""
    answers = await get_all(get, [f"{oid}.0" for oid in SCALAR_OIDS.values()])
    if not answers:
        return {}
    values = {key: answers.get(f"{oid}.0") for key, oid in SCALAR_OIDS.items()}
    (wan, wan_complete), (tunnels, tunnels_complete) = await asyncio.gather(
        walk_table(WAN_LINK_ENTRY_OID, TABLE_MAX_ROWS),
        walk_table(TUNNEL_ENTRY_OID, TABLE_MAX_ROWS),
    )
    status = parse_socket_status(
        values, wan if wan_complete else None, tunnels if tunnels_complete else None, interfaces=interfaces
    )
    return status if valid_status(status) else {}


def host_identity(status: dict[str, Any]) -> tuple[str, str, str]:
    """Keep the inventory model; update firmware and serial when read."""
    return "", str(status.get("version") or ""), str(status.get("serial") or "")


def metric_value(status: dict[str, Any] | None, metric: str) -> float | None:
    """A missing WAN state makes the whole-host count unknown, not zero."""
    links = (status or {}).get("wan_links")
    if metric != WAN_DOWN or not links or any(link.get("oper_state") not in ("up", "down") for link in links):
        return None
    return float(sum(link["oper_state"] == "down" for link in links))


def socket_metric_samples(host_id: int, status: dict[str, Any]) -> list[tuple]:
    """The host's down count and each measured link's state by ifIndex."""
    rows: list[tuple] = []
    if (count := metric_value(status, WAN_DOWN)) is not None:
        rows.append((host_id, WAN_DOWN, "{}", count))
    for link in status.get("wan_links") or []:
        if link.get("oper_state") in ("up", "down"):
            labels = json.dumps({"if_index": link["index"]})
            rows.append((host_id, "cato_wan_up", labels, float(link["oper_state"] == "up")))
    return rows


def alert_dedup_key(host_id: int, index: str) -> str:
    return f"{host_id}:{ALERT_WAN_DOWN}:{index}"


def alert_checks(status: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One warning per enabled WAN interface explicitly reported down."""
    # Host health also scores rows stored before remote validation was added.
    if not status or not valid_status(status):
        return []
    return [
        {
            "metric": ALERT_WAN_DOWN,
            "alert_type": "status",
            "instance": link["index"],
            "message": f"Cato Socket WAN interface {link['index']} is down",
            "severity": "warning",
            "value": 1.0,
            "threshold": None,
        }
        for link in status.get("wan_links", [])
        if link.get("oper_state") == "down"
    ]


def cleared_alerts(status: dict[str, Any] | None, checks: list[dict[str, Any]]) -> list[str]:
    """Only a positive reading for the same port clears its warning."""
    raised = {check["instance"] for check in checks}
    return [
        link["index"]
        for link in (status or {}).get("wan_links") or []
        if link.get("oper_state") == "up" and link["index"] not in raised
    ]
