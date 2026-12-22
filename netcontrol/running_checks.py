"""Checks of running state: a reading of a device compared with an expected
value (docs/monitoring.md "Running state checks").

A check names what is read (``READS``), an operator and an expected number:

* ``command``: one show command of the driver's allow list; the value is how
  many lines of its output match a text or regular expression.
* ``neighbors``: how many routing neighbors are up, of one protocol or all.
* ``gateway``: for how many HSRP / VRRP groups the device is the active
  gateway; with a virtual address, 1 or 0 for that one.
* ``route``: 1 when a prefix is in the route table (by a next hop, when one
  is named), else 0.
* ``metric``: the newest polled value of a metric; nothing is sent.

The first four are read live over SSH (``LIVE_READS``): ``commands_for`` and
``more_commands`` say what is sent, ``measure`` reads the answer with the
parsers of the state captures (``netcontrol/device_state.py``). What could
not be read is a ``Reading`` with no value: it neither passes nor fails.

Pure (no I/O). Running, storing and alerting:
``netcontrol/routes/running_checks.py``.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from routes.user_regex import compile_user_regex

from netcontrol import device_state
from netcontrol.alert_rule_conditions import check_threshold
from netcontrol.drivers import get_driver
from netcontrol.drivers.show_commands import command_rejected, normalise_command
from netcontrol.route_monitor import clean_prefix

ALERT_TYPE = "running_check"
METRIC_PREFIX = "running_check_"

PASS, FAIL, UNREAD = "pass", "fail", "unread"

# The polled values every device has, beside the health checks' and the
# custom OID profiles' (``netcontrol.routes.running_checks.known_metric``).
POLL_METRICS: tuple[str, ...] = (
    "cpu_percent",
    "memory_percent",
    "response_time_ms",
    "packet_loss_pct",
    "uptime_seconds",
    "if_up_count",
    "if_down_count",
    "vpn_tunnels_up",
    "vpn_tunnels_down",
    "route_count",
)
# A poll stores 0 for these also when it did not read them. A 0 counts only
# when the poll read the other half of the pair (None: there is none).
ZERO_MAY_BE_UNREAD: dict[str, str | None] = {
    "if_up_count": "if_down_count",
    "if_down_count": "if_up_count",
    "vpn_tunnels_up": "vpn_tunnels_down",
    "vpn_tunnels_down": "vpn_tunnels_up",
    "route_count": None,
}

OPERATORS: dict[str, str] = {
    ">=": "at least",
    "<=": "at most",
    "==": "exactly",
    "!=": "other than",
    ">": "more than",
    "<": "less than",
}
PROTOCOLS: dict[str, str] = {"bgp": "BGP", "ospf": "OSPF", "isis": "IS-IS", "eigrp": "EIGRP"}


def _address(text: str) -> str:
    """``text`` as an address, or empty."""
    try:
        return str(ipaddress.ip_address(text.strip()))
    except ValueError:
        return ""


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CommandParams(_Params):
    command: str = Field(max_length=200)
    pattern: str = Field(min_length=1, max_length=200)
    regex: bool = False

    @field_validator("command")
    @classmethod
    def _plain(cls, value: str) -> str:
        command = normalise_command(value)
        if command is None:
            raise ValueError("Not a plain show command: pipes, redirection and special characters are not accepted")
        return command

    @model_validator(mode="after")
    def _compiles(self) -> CommandParams:
        if not self.pattern.strip():
            raise ValueError("Type the text to look for")
        if self.regex:
            try:
                compile_user_regex(self.pattern)
            except ValueError as exc:
                raise ValueError(f"Not a valid regular expression: {exc}") from exc
        return self


class NeighborParams(_Params):
    protocol: str = ""

    @field_validator("protocol")
    @classmethod
    def _known(cls, value: str) -> str:
        if value and value not in PROTOCOLS:
            raise ValueError("Unknown routing protocol")
        return value


class GatewayParams(_Params):
    virtual_ip: str = Field(default="", max_length=64)

    @field_validator("virtual_ip")
    @classmethod
    def _is_address(cls, value: str) -> str:
        if value.strip() and not _address(value):
            raise ValueError("The virtual address is not an IP address")
        return _address(value)


class RouteParams(_Params):
    prefix: str = Field(max_length=64)
    vrf: str = Field(default="", max_length=64)
    next_hop: str = Field(default="", max_length=64)

    @field_validator("prefix")
    @classmethod
    def _is_prefix(cls, value: str) -> str:
        return clean_prefix(value)

    @field_validator("vrf")
    @classmethod
    def _tidy(cls, value: str) -> str:
        return value.strip()

    @field_validator("next_hop")
    @classmethod
    def _is_address(cls, value: str) -> str:
        if value.strip() and not _address(value):
            raise ValueError("The next hop is not an IP address")
        return _address(value)


class MetricParams(_Params):
    metric: str = Field(min_length=1, max_length=100)


READS: dict[str, type[_Params]] = {
    "command": CommandParams,
    "neighbors": NeighborParams,
    "gateway": GatewayParams,
    "route": RouteParams,
    "metric": MetricParams,
}
LIVE_READS: tuple[str, ...] = ("command", "neighbors", "gateway", "route")


def clean_params(read: str, params: Any) -> dict[str, Any]:
    """``params`` of a check that reads ``read``, checked and tidied.
    ``ValueError`` with a text for the user."""
    model = READS.get(read)
    if model is None:
        raise ValueError("Unknown reading: " + str(read)[:40])
    try:
        return model.model_validate(params or {}).model_dump()
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        text = str(first["msg"]).removeprefix("Value error, ")
        raise ValueError(f"{field}: {text}" if field else text) from exc


def yes_or_no(read: str, params: Mapping[str, Any]) -> bool:
    """Whether the value is 1 (it is there) or 0 (it is not), not a count."""
    return read == "route" or (read == "gateway" and bool(params.get("virtual_ip")))


def clean_expected(read: str, params: Mapping[str, Any], operator: str, expected: float) -> None:
    """``ValueError`` for a comparison that cannot say anything."""
    if operator not in OPERATORS:
        raise ValueError("Unknown operator")
    if yes_or_no(read, params) and (operator != "==" or expected not in (0, 1)):
        raise ValueError("This check is either true or false: the operator must be == and the expected value 1 or 0")


# ── What to send ─────────────────────────────────────────────────────────────


def applies(check: Mapping[str, Any], device_type: str | None) -> bool:
    """Whether a device of this type can be read for the check."""
    read, params = check["read"], check["params"]
    if read == "metric":
        return True
    if read == "command":
        return get_driver(device_type).show_commands.allows(params["command"])
    if read == "route":
        return bool(more_commands(check, device_type, {}))
    return bool(commands_for(check, device_type))


def commands_for(check: Mapping[str, Any], device_type: str | None) -> tuple[str, ...]:
    """The first commands a check sends to a device of this type, each on
    its allow list."""
    allowed = get_driver(device_type).show_commands
    read = check["read"]
    if read == "command":
        commands: tuple[str, ...] = (check["params"]["command"],)
    elif read == "neighbors":
        commands = device_state.neighbor_commands(device_type, check["params"]["protocol"])
    elif read == "gateway":
        commands = allowed.topics.get("gateway", ())
    elif read == "route":
        commands = (device_state.route_summary_command(device_type),)
    else:
        commands = ()
    return tuple(command for command in commands if command and allowed.allows(command))


def more_commands(
    check: Mapping[str, Any], device_type: str | None, outputs: dict[str, tuple[str, str]]
) -> tuple[str, ...]:
    """What to send next, given the first answers: a route check the table
    itself, unless it is too large to print."""
    if check["read"] != "route":
        return ()
    allowed = get_driver(device_type).show_commands
    return tuple(c for c in device_state.route_commands(device_type, outputs) if allowed.allows(c))


# ── Reading the answers ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Reading:
    """``value``, or None with the ``error`` that says why."""

    value: float | None
    error: str = ""


def _answer(outputs: Mapping[str, tuple[str, str]], command: str) -> tuple[str, str]:
    """A command's output and why it cannot be used (empty: it can)."""
    text, error = outputs.get(command, ("", "NotRead"))
    if error:
        late = "timeout" in error.lower()
        return "", "The device did not finish answering in time" if late else f"Not read ({error})"
    if command_rejected(text):
        return "", "The device does not accept this command"
    return text.replace("\r", ""), ""


def _command(params: Mapping[str, Any], outputs: Mapping[str, tuple[str, str]]) -> Reading:
    text, error = _answer(outputs, params["command"])
    if error:
        return Reading(None, error)
    if params["regex"]:
        search = compile_user_regex(params["pattern"]).search
        return Reading(sum(1 for line in text.splitlines() if search(line)))
    wanted = params["pattern"].lower()
    return Reading(sum(1 for line in text.splitlines() if wanted in line.lower()))


_GATEWAY_STATE = re.compile(
    r"\b(active|master|standby|backup|listen|speak|learn|init|initial|initialize|disabled|down)\b", re.IGNORECASE
)
_HOLDS_GATEWAY = ("active", "master")


def gateway_groups(text: str) -> list[tuple[str, bool]]:
    """``(virtual address, whether this device holds it)`` of each line of a
    brief HSRP, VRRP or virtual router table: the first state word, and the
    last address. Junos prints the address on a ``vip`` line of its own."""
    groups: list[tuple[str, bool]] = []
    last: bool | None = None
    for line in text.splitlines():
        words = [word for word in re.split(r"[\s(),]+", line) if word]
        addresses = [found for found in (_address(word.split("/")[0]) for word in words) if found]
        if not addresses:
            continue
        if words[0].lower() == "vip":
            if last is not None:
                groups.append((addresses[-1], last))
            continue
        said = _GATEWAY_STATE.search(line)
        if said is None:
            continue
        last = said.group(1).lower() in _HOLDS_GATEWAY
        if "lcl" not in (word.lower() for word in words):
            groups.append((addresses[-1], last))
    return groups


def _gateway(params: Mapping[str, Any], commands: tuple[str, ...], outputs: Mapping[str, tuple[str, str]]) -> Reading:
    groups: list[tuple[str, bool]] = []
    answered = False
    for command in commands:
        text, error = outputs.get(command, ("", "NotRead"))
        if error:
            return Reading(None, _answer(outputs, command)[1])
        if command_rejected(text):  # the device runs the other protocol, or neither
            continue
        answered = True
        found = gateway_groups(text)
        if not found and re.search(r"\b\d+\.\d+\.\d+\.\d+\b", text):
            return Reading(None, "The device's gateway table is not in a known format")
        groups += found
    if not answered:
        return Reading(None, "The device does not accept the gateway commands")
    wanted = params["virtual_ip"]
    if wanted:
        return Reading(float(any(holds for address, holds in groups if address == wanted)))
    return Reading(sum(1 for _address_, holds in groups if holds))


def _neighbors(area: Mapping[str, Any]) -> Reading:
    if area["status"] != "ok":
        return Reading(None, area["error"] or "Routing neighbors are not read on this device type")
    return Reading(sum(1 for said in area["items"].values() if device_state.neighbor_is_up(said)))


def _route(params: Mapping[str, Any], area: Mapping[str, Any]) -> Reading:
    if area["status"] != "ok":
        return Reading(None, area["error"] or "The route table is not read on this device type")
    items = area["items"]
    if items is None:
        return Reading(
            None, f"The route table has more than {device_state.MAX_ROUTES} routes: check it with a show command"
        )
    prefix, vrf = params["prefix"], params["vrf"]
    if ":" in prefix and not any(":" in name.split(" ")[0] for name in items):
        return Reading(None, "No IPv6 route was read: check it with a show command")
    found = items.get(f"{prefix} ({vrf})" if vrf else prefix)
    if found is None:
        return Reading(0)
    hops = [hop.strip() for hop in found.partition(" via ")[2].split(",")]
    return Reading(float(not params["next_hop"] or params["next_hop"] in hops))


def measure(check: Mapping[str, Any], device_type: str | None, outputs: dict[str, tuple[str, str]]) -> Reading:
    """The value of a live check from ``{command: (output, error type)}``."""
    read, params = check["read"], check["params"]
    if read == "command":
        return _command(params, outputs)
    if read == "gateway":
        return _gateway(params, commands_for(check, device_type), outputs)
    if read == "neighbors":
        return _neighbors(device_state.read_neighbors(device_type, outputs, params["protocol"]))
    return _route(params, device_state.parse_state(device_type, outputs)["routes"])


# ── What it says ─────────────────────────────────────────────────────────────


def verdict(check: Mapping[str, Any], reading: Reading) -> str:
    """``pass``, ``fail`` or ``unread``."""
    if reading.value is None:
        return UNREAD
    return PASS if check_threshold(reading.value, check["operator"], float(check["expected"])) else FAIL


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}".rstrip("0").rstrip(".")


def describe(check: Mapping[str, Any], reading: Reading) -> str:
    """What was found, for the results and the alert: the value, and what
    was expected. Never text the device printed."""
    if reading.value is None:
        return reading.error
    read, params, value = check["read"], check["params"], reading.value
    if read == "route":
        via = f" via {params['next_hop']}" if params["next_hop"] else ""
        vrf = f" (VRF {params['vrf']})" if params["vrf"] else ""
        return f"Route {params['prefix']}{vrf}{via} is {'' if value else 'not '}in the route table"
    if yes_or_no(read, params):
        return f"This device is {'' if value else 'not '}the active gateway for {params['virtual_ip']}"
    count = _number(value)
    one = value == 1
    if read == "command":
        found = f'{count} {"line matches" if one else "lines match"} "{params["pattern"]}" in {params["command"]}'
    elif read == "neighbors":
        protocol = PROTOCOLS.get(params["protocol"], "routing")
        found = f"{count} {protocol} {'neighbor' if one else 'neighbors'} up"
    elif read == "gateway":
        found = f"Active gateway of {count} {'group' if one else 'groups'}"
    else:
        found = f"{params['metric']} is {count}"
    return f"{found}, expected {OPERATORS[check['operator']]} {_number(float(check['expected']))}"


# ── Alerts ───────────────────────────────────────────────────────────────────


def alert_metric(check_id: int) -> str:
    return f"{METRIC_PREFIX}{int(check_id)}"


def alert_key(check_id: int, host_id: int) -> str:
    return f"{ALERT_TYPE}:{int(check_id)}:{int(host_id)}"


def check_id_of_alert(alert: Mapping[str, Any]) -> int | None:
    """The check an alert row is a failure of, or None."""
    ident = str(alert.get("metric") or "").removeprefix(METRIC_PREFIX)
    return int(ident) if alert.get("alert_type") == ALERT_TYPE and ident.isdigit() else None


def clean_alert_names(names: list[str]) -> list[str]:
    """The names of the alerts a check runs on, tidied, each once."""
    tidy = (" ".join(str(name).split())[:100] for name in names)
    return list({name.lower(): name for name in tidy if name}.values())


def runs_on(check: Mapping[str, Any], names: set[str]) -> bool:
    """Whether an alert that goes by ``names`` (lower case: its metric, its
    type, its rule's name) is one the check runs on."""
    return any(name.lower() in names for name in check["on_alerts"])
