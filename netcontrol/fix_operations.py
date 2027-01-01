"""Server-reviewed fix contracts. A filename or a user-editable schema cannot opt a job in."""

from __future__ import annotations

import hashlib
import inspect
import ipaddress
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from routes.runner import get_playbook_class
from templates.playbooks import netflow_enable

from netcontrol import interface_rules, job_inputs
from netcontrol.drivers import NetflowConfig, get_driver, registered_device_types


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@cache
def _implementation(cls: type) -> str:
    return digest(inspect.getsource(cls))


def task_identity(playbook: dict, schema: list[dict], device_type: str) -> str:
    runner = get_playbook_class(playbook["filename"])
    if not runner:
        raise InvalidOperation("Missing fix runner.")
    driver: type = type(get_driver(device_type))
    return digest([
        playbook["filename"], playbook.get("content"), schema, _implementation(runner),
        _implementation(driver),
    ])


def trusted_keys(address: str) -> list[str]:
    """Pin only keys already trusted by the server account, never learn on use."""
    try:
        from paramiko import HostKeys

        keys = HostKeys(str(Path.home() / ".ssh" / "known_hosts")).lookup(address)
        return sorted(digest(key.get_base64()) for key in keys.values()) if keys else []
    except (ImportError, OSError, ValueError):
        return []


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


# Only implemented post-job recovery checks belong here. A declared rule
# check, preflight probe or timeout to "unknown" is not a recovery worker.
RECOVERY_CHECKS = frozenset({("netflow_export", "exporting")})
RECOVERY_UNAVAILABLE = "Live fixes are unavailable until recovery checks are installed."


def recovery_available(verification: dict | None = None) -> bool:
    if verification is None:
        return any((op.check, op.success) in RECOVERY_CHECKS for op in OPERATIONS.values())
    return (verification.get("check"), verification.get("success")) in RECOVERY_CHECKS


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


def rule_options(playbook: dict, schema: list[dict]) -> dict | None:
    """Give the editor only choices from the same contract used at save time."""
    try:
        op = reviewed_operation(playbook, schema, [])
    except InvalidOperation:
        return None
    return {
        "device_types": sorted(op.device_types.intersection(registered_device_types())),
        "alerts": sorted(op.alerts),
        "input_bindings": op.bindings,
        "verification": {"check": op.check, "success": op.success},
    }


def dry_run_commands(plan: dict) -> list[str] | None:
    """Render only reviewed, fixed inputs with the live task's driver. No session or job."""
    if plan.get("filename") != netflow_enable.NetflowEnabler.filename:
        return None
    inputs = plan["inputs"]
    return get_driver(plan["device_type"]).build_netflow_config(
        NetflowConfig(
            collector_ip=inputs["collector_ip"],
            collector_port=inputs["collector_port"],
            interfaces=list(inputs["interfaces"]),
            sampling_rate=inputs["sampling_rate"],
        )
    )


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
