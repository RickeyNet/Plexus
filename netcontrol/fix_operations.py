"""Server-reviewed fix contracts. A filename or a user-editable schema cannot opt a job in."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass

from routes.runner import get_playbook_class
from templates.playbooks import netflow_enable

from netcontrol import interface_rules, job_inputs
from netcontrol.drivers import registered_device_types


class InvalidOperation(ValueError):
    """An operator-facing reason, without input values."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class FixOperation:
    device_types: frozenset[str]
    alerts: frozenset[tuple[str, str]]
    bindings: dict[str, str]
    check: str
    success: str
    validate_fixed: Callable[[dict], None]


def canonical_port(port: str) -> bool:
    match = re.fullmatch(r"(GigabitEthernet|TenGigabitEthernet)([0-9]{1,3}(?:/[0-9]{1,3}){1,2})", port)
    if not match:
        return False
    parts = [int(n) for n in match[2].split("/")]
    return max(parts) <= 255 and port == match[1] + "/".join(map(str, parts))


def _netflow(inputs: dict) -> None:
    """Only a fixed collector and canonical IOS port list. No ambient settings,
    arbitrary interface syntax, session transcripts or relaxed command matching."""
    try:
        ipaddress.IPv4Address(inputs.get("collector_ip", ""))
    except ValueError:
        raise InvalidOperation("Save an IPv4 collector address in the job.") from None
    if inputs.get("session_log") or inputs.get("relaxed_matching") or inputs.get("sampling_rate") != 1:
        raise InvalidOperation("Use strict matching, no session log and a sampling rate of one.")
    ports = inputs.get("interfaces")
    if not isinstance(ports, list) or not 1 <= len(ports) <= 64:
        raise InvalidOperation("Save the exact list of interfaces in the job.")
    for port in ports:
        if not canonical_port(port):
            raise InvalidOperation("Use full, canonical IOS interface names with numeric components from 0 to 255.")
    if not netflow_enable.NETMIKO_AVAILABLE:
        raise InvalidOperation("The live device session library is unavailable.")


# Key by runner identity, never by an editable job name, tag or filename.
# This host operation takes all settings from the job. Only its target varies.
OPERATIONS: dict[type, FixOperation] = {
    netflow_enable.NetflowEnabler: FixOperation(
        device_types=frozenset({"cisco_ios", "cisco_xe"}),
        alerts=frozenset(("threshold", metric) for metric in interface_rules.TRAFFIC_METRICS),
        bindings={"device_id": "host_id"},
        check="netflow_export",
        success="exporting",
        validate_fixed=_netflow,
    ),
}


def reviewed_operation(playbook: dict, schema: list[dict], device_types: list[str]) -> FixOperation:
    runner = get_playbook_class(playbook.get("filename", ""))
    op = OPERATIONS.get(runner)
    if not op or playbook.get("type") != "python" or runner.filename != playbook["filename"]:
        raise InvalidOperation("The saved job does not use a reviewed fix operation.")
    if not set(device_types) <= op.device_types.intersection(registered_device_types()):
        raise InvalidOperation("The operation does not support every selected device type.")
    if not schema or schema != job_inputs.normalize_schema(runner.parameters_schema):
        raise InvalidOperation("The task inputs do not match the reviewed operation.")
    kinds = {field["name"]: field["type"] for field in schema}
    if any(kinds.get(name) != "integer" for name in op.bindings):
        raise InvalidOperation("A bound input must be a declared integer.")
    return op


def bind_inputs(op: FixOperation, *, host_id: int, interface_index: int | None = None) -> dict[str, int]:
    """Only structured, already resolved IDs. Never coerce alert or inventory text."""
    values = {"host_id": host_id, "interface_index": interface_index}
    result = {}
    for name, source in op.bindings.items():
        value = values.get(source)
        if type(value) is not int or not 0 < value < 2**31:
            raise InvalidOperation("The fix requires a positive inventory identifier for every binding.")
        result[name] = value
    return result
