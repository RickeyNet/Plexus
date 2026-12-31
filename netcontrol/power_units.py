"""UPSs and rack power strips of other makers, read into the APC UPS state.

An Eaton or Vertiv (Liebert) UPS card, a Raritan PX power strip and a Server
Technology PRO power strip are recognised by their device definitions
(``netcontrol/device_definitions/<type>.yaml``, which also cite every object
below). The monitoring poll reads their power state here, in the shape
``netcontrol.integrations.apc.snmp.parse_ups_status`` gives an APC UPS, so
the same code stores it (``host_vendor_status``, kind ``apc_ups``: "a power
unit's state", whatever the maker), emits the ``ups_*`` metric samples and
raises and clears the built-in UPS alerts (on battery, battery, output,
overload, battery temperature).

Three readers, one per MIB:

* ``rfc1628``: the standard UPS-MIB (RFC 1628, mib-2 33), which both the
  Eaton Network-M2 guide and the Liebert IntelliSlot Unity guide list as
  supported. ``upsOutputSource`` and ``upsBatteryStatus`` are translated to
  the APC codes the checks read; the active well-known alarms set the
  battery-replace flag, the overload flag and the ``faults`` list.
* ``sentry4``: Server Technology's Sentry4-MIB (enterprise 1718.4). The
  status of its input cords, temperature sensors and fans is read by the
  definition's own state tables (power supply, temperature and fan alerts).
* ``pdu2``: Raritan's PDU2-MIB (enterprise 13742.6).

What this module adds to the APC state: ``unit`` ("ups" or "pdu"),
``reader``, ``input_power_w``, ``outlets`` (name, watts, on / off),
``outlet_power_max_w``, ``overloaded`` (the unit's own overload alarm, for
a unit that gives no load percentage) and ``faults`` (the unit's own
hardware alarms, raised as the ``ups_fault`` alert). An APC state has none
of them and reads exactly as before.

A reading the unit did not answer is None, never 0. Sentry4 objects whose
range starts at -1 give a negative number for "no reading".
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from netcontrol.integrations.apc import snmp as apc
from netcontrol.routes.snmp import _snmp_str, oid_sort_key, snmp_int

Get = Callable[[tuple[str, ...]], Awaitable[dict]]
WalkTable = Callable[..., Awaitable[tuple[dict, bool]]]

# The vendor status row these states are kept in: the APC UPS's kind, read
# by the device page, the host health reasons and the alert checks alike.
STATUS_KIND = apc.STATUS_KIND
UNIT_UPS, UNIT_PDU = "ups", "pdu"
# Rows asked of one table: a power strip has at most a few hundred outlets
# and several sensors per outlet.
WALK_ROWS = 4000
MAX_OUTLETS = 256
MAX_FAULTS = 20

# The unit's own hardware alarms: raised and cleared by the poll only.
ALERT_FAULT = "ups_fault"
ALERT_METRICS: tuple[str, ...] = (*apc.ALERT_METRICS, ALERT_FAULT)

# Whole-host metrics added to the APC ones, and the labelled per-outlet one.
EXTRA_METRICS: dict[str, str] = {
    "ups_input_power_w": "input_power_w",
    "ups_outlet_power_max_w": "outlet_power_max_w",
}
UPS_METRICS: dict[str, str] = {**apc.UPS_METRICS, **EXTRA_METRICS}
OUTLET_POWER_METRIC = "ups_outlet_power_w"

# ── UPS-MIB (RFC 1628) ───────────────────────────────────────────────────────

_UPS = "1.3.6.1.2.1.33.1"
RFC1628_SCALARS: dict[str, str] = {
    "model": f"{_UPS}.1.2",  # upsIdentModel
    "firmware": f"{_UPS}.1.3",  # upsIdentUPSSoftwareVersion
    "agent": f"{_UPS}.1.4",  # upsIdentAgentSoftwareVersion
    "battery_status": f"{_UPS}.2.1",  # upsBatteryStatus
    "runtime": f"{_UPS}.2.3",  # upsEstimatedMinutesRemaining, minutes
    "battery_capacity": f"{_UPS}.2.4",  # upsEstimatedChargeRemaining, percent
    "battery_temperature": f"{_UPS}.2.7",  # upsBatteryTemperature, degrees Centigrade
    "output_source": f"{_UPS}.4.1",  # upsOutputSource
}
UPS_INPUT_FREQUENCY = f"{_UPS}.3.3.1.2"  # upsInputFrequency, 0.1 Hertz
UPS_INPUT_VOLTAGE = f"{_UPS}.3.3.1.3"  # upsInputVoltage, RMS Volts
UPS_OUTPUT_VOLTAGE = f"{_UPS}.4.4.1.2"  # upsOutputVoltage, RMS Volts
UPS_OUTPUT_LOAD = f"{_UPS}.4.4.1.5"  # upsOutputPercentLoad, percent
UPS_ALARM_DESCR = f"{_UPS}.6.2.1.2"  # upsAlarmDescr: the OID of an active alarm
UPS_WELL_KNOWN_ALARMS = f"{_UPS}.6.3"  # upsWellKnownAlarms

# upsOutputSource -> (the APC upsBasicOutputStatus code the checks read, label).
_OUTPUT_SOURCE: dict[int, tuple[int, str]] = {
    1: (1, "Other"),
    2: (7, "No output"),
    3: (2, "Normal"),
    4: (9, "Bypass"),
    5: (3, "On battery"),
    6: (4, "Booster"),
    7: (12, "Reducer"),
}
# upsBatteryStatus -> (the APC upsBasicBatteryStatus code, label). A
# depleted battery cannot carry the load: it reads as low.
_BATTERY_STATUS: dict[int, tuple[int, str]] = {
    1: (1, "Unknown"),
    2: (2, "Normal"),
    3: (3, "Low"),
    4: (3, "Depleted"),
}
_ALARM_BATTERY_BAD, _ALARM_OVERLOAD = 1, 8
# The well-known alarms that are a hardware fault of the UPS. The others
# are states the checks already read (on battery, low battery, on bypass,
# output off) or notices (test in progress, shutdown pending).
_FAULT_ALARMS: dict[int, str] = {
    5: "temperature out of tolerance",
    6: "input out of tolerance",
    7: "output out of tolerance",
    10: "bypass out of tolerance",
    13: "charger failed",
    16: "fan failure",
    17: "fuse failure",
    18: "general fault",
    19: "diagnostic test failed",
    20: "communication with the UPS lost",
}

# ── Sentry4-MIB (Server Technology) ──────────────────────────────────────────

_ST4 = "1.3.6.1.4.1.1718.4.1"
ST4_FIRMWARE = f"{_ST4}.1.1.3"  # st4SystemFirmwareVersion
ST4_UNIT_SERIAL = f"{_ST4}.2.2.1.4"  # st4UnitProductSN
ST4_UNIT_MODEL = f"{_ST4}.2.2.1.5"  # st4UnitModel
ST4_CORD_STATE = f"{_ST4}.3.3.1.1"  # st4InputCordState: DeviceState
ST4_CORD_POWER = f"{_ST4}.3.3.1.3"  # st4InputCordActivePower, Watts
ST4_CORD_UTILIZED = f"{_ST4}.3.3.1.7"  # st4InputCordPowerUtilized, tenth percent
ST4_CORD_FREQUENCY = f"{_ST4}.3.3.1.11"  # st4InputCordFrequency, tenth Hertz
ST4_PHASE_VOLTAGE = f"{_ST4}.5.3.1.3"  # st4PhaseVoltage, tenth Volts
ST4_OUTLET_NAME = f"{_ST4}.8.2.1.3"  # st4OutletName
ST4_OUTLET_STATE = f"{_ST4}.8.3.1.1"  # st4OutletState: DeviceState
ST4_OUTLET_POWER = f"{_ST4}.8.3.1.7"  # st4OutletActivePower, Watts
_ST4_ON, _ST4_OFF = 1, 2  # DeviceState
# ── PDU2-MIB (Raritan) ───────────────────────────────────────────────────────

_PDU2 = "1.3.6.1.4.1.13742.6"
PDU2_MODEL = f"{_PDU2}.3.2.1.1.3"  # pduModel
PDU2_SERIAL = f"{_PDU2}.3.2.1.1.4"  # pduSerialNumber
PDU2_FIRMWARE = f"{_PDU2}.3.2.3.1.6"  # boardFirmwareVersion { pduId, boardType, boardIndex }
PDU2_INLET_DIGITS = f"{_PDU2}.3.3.4.1.7"  # inletSensorDecimalDigits
PDU2_OUTLET_NAME = f"{_PDU2}.3.5.3.1.3"  # outletName { pduId, outletId }
PDU2_OUTLET_DIGITS = f"{_PDU2}.3.5.4.1.7"  # outletSensorDecimalDigits
PDU2_INLET_STATE = f"{_PDU2}.5.2.3.1.3"  # measurementsInletSensorState
PDU2_INLET_VALUE = f"{_PDU2}.5.2.3.1.4"  # measurementsInletSensorValue { pduId, inletId, sensorType }
PDU2_OUTLET_STATE = f"{_PDU2}.5.4.3.1.3"  # measurementsOutletSensorState
PDU2_OUTLET_VALUE = f"{_PDU2}.5.4.3.1.4"  # measurementsOutletSensorValue { pduId, outletId, sensorType }
# SensorTypeEnumeration.
_RMS_CURRENT, _RMS_VOLTAGE, _ACTIVE_POWER, _ON_OFF, _FREQUENCY = 1, 4, 5, 14, 23
# SensorStateEnumeration.
_BELOW_LOWER_CRITICAL, _ABOVE_UPPER_CRITICAL, _STATE_ON, _STATE_OFF = 2, 6, 7, 8
_MAIN_CONTROLLER = 1  # BoardTypeEnumeration
_PDU2_SENSOR_NAMES = {_RMS_VOLTAGE: "voltage", _ACTIVE_POWER: "active power", _FREQUENCY: "frequency"}


def _text(raw: Any) -> str:
    return _snmp_str(raw) if raw is not None else ""


def _rows(column: dict | None, base: str) -> dict[str, Any]:
    """``{index: value}`` of a walked column, in MIB order."""
    prefix = base + "."
    found = {}
    for oid, value in (column or {}).items():
        oid = str(oid).lstrip(".")
        if oid.startswith(prefix):
            found[oid[len(prefix) :]] = value
    return {index: found[index] for index in sorted(found, key=oid_sort_key)}


def _numbers(rows: dict[str, Any]) -> dict[str, int]:
    """The rows that hold a reading: a whole number that is not negative."""
    out = {}
    for index, raw in rows.items():
        value = snmp_int(raw)
        if value is not None and value >= 0:
            out[index] = value
    return out


def _first(values: dict[str, Any]) -> Any:
    return next(iter(values.values()), None)


def _first_text(rows: dict[str, Any]) -> str:
    return next((text for text in (_text(raw) for raw in rows.values()) if text), "")


def _state(unit: str, reader: str, **fields: Any) -> dict[str, Any]:
    """A power unit's state: every key of an APC UPS state (``None`` or
    empty when the unit has no such reading) and this module's own."""
    output = fields.get("output_status")
    battery = fields.get("battery_status")
    status: dict[str, Any] = {
        "unit": unit,
        "reader": reader,
        "model": "",
        "firmware": "",
        # Not tracked apart from the host's own version: see ``software``.
        "firmware_version": "",
        "serial": "",
        "output_status": None,
        "output_status_label": apc.OUTPUT_STATUS_LABELS.get(output or 0, "Unknown"),
        "battery_status": None,
        "battery_status_label": apc.BATTERY_STATUS_LABELS.get(battery or 0, "") if unit == UNIT_UPS else "",
        "battery_capacity_pct": None,
        "runtime_minutes": None,
        "output_load_pct": None,
        "battery_needs_replacing": False,
        "input_voltage_v": None,
        "input_frequency_hz": None,
        "output_voltage_v": None,
        "last_transfer_cause": None,
        "last_transfer_cause_label": "",
        "battery_temperature_c": None,
        "probe_temperature_c": None,
        "nmc_model": "",
        "nmc_firmware": "",
        "input_power_w": None,
        "outlets": [],
        "outlet_power_max_w": None,
        "overloaded": False,
        "faults": [],
    }
    status.update(fields)
    status["faults"] = list(status["faults"])[:MAX_FAULTS]
    powers = [outlet["power_w"] for outlet in status["outlets"] if outlet.get("power_w") is not None]
    if powers:
        status["outlet_power_max_w"] = max(powers)
    return status


def _tenths(value: int | None) -> float | None:
    return round(value / 10, 1) if value is not None else None


async def _column(walk_table: WalkTable, oid: str) -> dict[str, Any]:
    """A table column by index; no rows for a walk cut short."""
    rows, complete = await walk_table(oid, WALK_ROWS)
    return _rows(rows, oid) if complete else {}


async def read_rfc1628(get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """A UPS's state from the standard UPS-MIB; ``{}`` when it answers none."""
    keys = list(RFC1628_SCALARS)
    answers = await get(tuple(f"{RFC1628_SCALARS[key]}.0" for key in keys)) or {}
    values = {key: answers.get(f"{RFC1628_SCALARS[key]}.0") for key in keys}
    if not any(_text(value) for value in values.values()):
        return {}
    source = snmp_int(values["output_source"])
    battery = snmp_int(values["battery_status"])
    output_code, output_label = _OUTPUT_SOURCE.get(source or 0, (None, "Unknown"))
    battery_code, battery_label = _BATTERY_STATUS.get(battery or 0, (None, "Unknown"))
    alarms = set()
    for raw in (await _column(walk_table, UPS_ALARM_DESCR)).values():
        oid = _text(raw).lstrip(".")
        if oid.startswith(UPS_WELL_KNOWN_ALARMS + "."):
            number = snmp_int(oid[len(UPS_WELL_KNOWN_ALARMS) + 1 :])
            if number is not None:
                alarms.add(number)
    minutes = snmp_int(values["runtime"])
    capacity = snmp_int(values["battery_capacity"])
    temperature = snmp_int(values["battery_temperature"])
    frequency = _first(_numbers(await _column(walk_table, UPS_INPUT_FREQUENCY)))
    loads = _numbers(await _column(walk_table, UPS_OUTPUT_LOAD))
    in_volts = _first(_numbers(await _column(walk_table, UPS_INPUT_VOLTAGE)))
    out_volts = _first(_numbers(await _column(walk_table, UPS_OUTPUT_VOLTAGE)))
    agent = _text(values["agent"])
    return _state(
        UNIT_UPS,
        "rfc1628",
        model=_text(values["model"]),
        firmware=_text(values["firmware"]),
        nmc_firmware=agent,
        output_status=output_code,
        output_status_label=output_label,
        battery_status=battery_code,
        battery_status_label=battery_label,
        battery_capacity_pct=capacity if capacity is not None and 0 <= capacity <= 100 else None,
        runtime_minutes=float(minutes) if minutes is not None and minutes >= 0 else None,
        # The most loaded output line.
        output_load_pct=max(loads.values()) if loads else None,
        battery_needs_replacing=_ALARM_BATTERY_BAD in alarms,
        input_voltage_v=float(in_volts) if in_volts is not None else None,
        input_frequency_hz=_tenths(frequency),
        output_voltage_v=float(out_volts) if out_volts is not None else None,
        battery_temperature_c=float(temperature) if temperature is not None else None,
        overloaded=_ALARM_OVERLOAD in alarms,
        faults=[label for number, label in _FAULT_ALARMS.items() if number in alarms],
    )


def _outlets(names: dict[str, Any], powers: dict[str, float], states: dict[str, str]) -> list[dict[str, Any]]:
    """The outlets with a name, a power reading or a state, in MIB order."""
    indexes = sorted({*powers, *states}, key=oid_sort_key)[:MAX_OUTLETS]
    return [
        {
            "name": _text(names.get(index)) or f"Outlet {index}",
            "power_w": powers.get(index),
            "state": states.get(index, ""),
        }
        for index in indexes
    ]


async def read_sentry4(get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """A Server Technology power strip's state (Sentry4-MIB); ``{}`` when
    it answers none of it."""
    firmware_oid = f"{ST4_FIRMWARE}.0"
    firmware = _text((await get((firmware_oid,)) or {}).get(firmware_oid))
    cord_states = {index: snmp_int(raw) for index, raw in (await _column(walk_table, ST4_CORD_STATE)).items()}
    if not firmware and not cord_states:
        return {}
    known = [state for state in cord_states.values() if state in (_ST4_ON, _ST4_OFF)]
    output: int | None = 7 if known else None
    if any(state == _ST4_ON for state in known):
        output = 2  # at least one input cord is live
    powers = _numbers(await _column(walk_table, ST4_CORD_POWER))
    utilized = _numbers(await _column(walk_table, ST4_CORD_UTILIZED))
    outlet_states = {
        index: {_ST4_ON: "on", _ST4_OFF: "off"}.get(snmp_int(raw) or 0, "")
        for index, raw in (await _column(walk_table, ST4_OUTLET_STATE)).items()
    }
    outlet_powers = {
        index: float(value) for index, value in _numbers(await _column(walk_table, ST4_OUTLET_POWER)).items()
    }
    return _state(
        UNIT_PDU,
        "sentry4",
        model=_first_text(await _column(walk_table, ST4_UNIT_MODEL)),
        serial=_first_text(await _column(walk_table, ST4_UNIT_SERIAL)),
        nmc_firmware=firmware,
        output_status=output,
        output_status_label={2: "On", 7: "Off"}.get(output or 0, "Unknown"),
        # The most used input cord, of its power capacity.
        output_load_pct=_tenths(max(utilized.values())) if utilized else None,
        input_voltage_v=_tenths(_first(_numbers(await _column(walk_table, ST4_PHASE_VOLTAGE)))),
        input_frequency_hz=_tenths(_first(_numbers(await _column(walk_table, ST4_CORD_FREQUENCY)))),
        input_power_w=float(sum(powers.values())) if powers else None,
        outlets=_outlets(
            await _column(walk_table, ST4_OUTLET_NAME),
            outlet_powers,
            {index: state for index, state in outlet_states.items() if state},
        ),
    )


def _by_sensor(rows: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """PDU2 sensor rows (index ``pduId.item.sensorType``) of the first PDU,
    as ``{sensorType: {item: value}}``."""
    out: dict[int, dict[str, Any]] = {}
    first_pdu = None
    for index, value in rows.items():
        parts = index.split(".")
        if len(parts) != 3:
            continue
        first_pdu = parts[0] if first_pdu is None else first_pdu
        if parts[0] == first_pdu and parts[2].isdigit():
            out.setdefault(int(parts[2]), {})[f"{parts[0]}.{parts[1]}"] = value
    return out


def _scaled(values: dict[str, Any], digits: dict[str, Any]) -> dict[str, float]:
    """PDU2 readings divided by ten to the sensor's decimal digits. A
    sensor whose digits were not read is left out, never guessed."""
    out = {}
    for item, raw in values.items():
        value, places = snmp_int(raw), snmp_int(digits.get(item))
        if value is not None and value >= 0 and places is not None and 0 <= places <= 9:
            out[item] = round(value / 10**places, places)
    return out


async def read_pdu2(_get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """A Raritan power strip's state (PDU2-MIB); ``{}`` when it answers
    none of it. A linked chain's first PDU only."""
    model = _first_text(await _column(walk_table, PDU2_MODEL))
    inlet_values = _by_sensor(await _column(walk_table, PDU2_INLET_VALUE))
    if not model and not inlet_values:
        return {}
    inlet_digits = _by_sensor(await _column(walk_table, PDU2_INLET_DIGITS))
    inlet_states = _by_sensor(await _column(walk_table, PDU2_INLET_STATE))

    def inlet(sensor: int) -> dict[str, float]:
        return _scaled(inlet_values.get(sensor, {}), inlet_digits.get(sensor, {}))

    faults = []
    for sensor, name in _PDU2_SENSOR_NAMES.items():
        for item, raw in inlet_states.get(sensor, {}).items():
            state = snmp_int(raw)
            if state in (_BELOW_LOWER_CRITICAL, _ABOVE_UPPER_CRITICAL):
                side = "below its lower" if state == _BELOW_LOWER_CRITICAL else "above its upper"
                faults.append(f"inlet {item.split('.')[1]} {name} {side} critical threshold")
    current_states = [snmp_int(raw) for raw in inlet_states.get(_RMS_CURRENT, {}).values()]
    firmware = ""
    for index, raw in (await _column(walk_table, PDU2_FIRMWARE)).items():
        parts = index.split(".")
        if len(parts) == 3 and parts[1] == str(_MAIN_CONTROLLER) and _text(raw):
            firmware = _text(raw)
            break
    outlet_values = _by_sensor(await _column(walk_table, PDU2_OUTLET_VALUE))
    outlet_digits = _by_sensor(await _column(walk_table, PDU2_OUTLET_DIGITS))
    outlet_states = _by_sensor(await _column(walk_table, PDU2_OUTLET_STATE)).get(_ON_OFF, {})
    switch = {_STATE_ON: "on", _STATE_OFF: "off"}
    powers = inlet(_ACTIVE_POWER)
    return _state(
        UNIT_PDU,
        "pdu2",
        model=model,
        serial=_first_text(await _column(walk_table, PDU2_SERIAL)),
        nmc_firmware=firmware,
        input_voltage_v=_first(inlet(_RMS_VOLTAGE)),
        input_frequency_hz=_first(inlet(_FREQUENCY)),
        input_power_w=round(sum(powers.values()), 3) if powers else None,
        outlets=_outlets(
            await _column(walk_table, PDU2_OUTLET_NAME),
            _scaled(outlet_values.get(_ACTIVE_POWER, {}), outlet_digits.get(_ACTIVE_POWER, {})),
            {item: switch[state] for item, raw in outlet_states.items() if (state := snmp_int(raw)) in switch},
        ),
        # No load percentage in PDU2-MIB: the inlet current sensor's own
        # upper critical threshold is the overload.
        overloaded=_ABOVE_UPPER_CRITICAL in current_states,
        faults=faults,
    )


# Device type -> its reader. The types are the device definitions' own.
READERS: dict[str, Callable[[Get, WalkTable], Awaitable[dict[str, Any]]]] = {
    "eaton_ups": read_rfc1628,
    "vertiv_ups": read_rfc1628,
    "servertech_pdu": read_sentry4,
    "raritan_pdu": read_pdu2,
}
DEVICE_TYPES: frozenset[str] = frozenset(READERS)


async def read_status(device_type: str, get: Get, walk_table: WalkTable) -> dict[str, Any]:
    """The power state of a host of one of ``DEVICE_TYPES`` with the poll's
    ``get`` and ``walk_table``; ``{}`` when the unit answered nothing."""
    return await READERS[device_type](get, walk_table)


def _noun(status: dict[str, Any]) -> str:
    return "PDU" if status.get("unit") == UNIT_PDU else "UPS"


def alert_type(metric: str) -> str:
    return "status" if metric == ALERT_FAULT else apc.alert_type(metric)


def alert_dedup_key(host_id: int, metric: str) -> str:
    """The dedup key of a built-in power alert (``host:metric:alert_type``)."""
    return f"{host_id}:{metric}:{alert_type(metric)}"


def alert_checks(status: dict[str, Any]) -> list[dict[str, Any]]:
    """The built-in alerts of a power unit's state: the APC UPS checks, the
    overload a unit reports as an alarm and not as a percentage, and its own
    hardware alarms. An APC state raises what it raised before."""
    checks = apc.ups_alert_checks(status)
    if not status:
        return checks
    noun = _noun(status)
    if status.get("overloaded") and not any(check["metric"] == apc.ALERT_OVERLOAD for check in checks):
        checks.append(
            {
                "metric": apc.ALERT_OVERLOAD,
                "alert_type": apc.alert_type(apc.ALERT_OVERLOAD),
                "message": f"{noun} overloaded: the unit reports an overload alarm",
                "severity": "critical",
                "value": float(status.get("output_load_pct") or 0),
                "threshold": float(apc.OUTPUT_OVERLOAD_PCT),
            }
        )
    faults = [str(fault) for fault in status.get("faults") or []]
    if faults:
        checks.append(
            {
                "metric": ALERT_FAULT,
                "alert_type": alert_type(ALERT_FAULT),
                "message": f"{noun} reports: {', '.join(faults)}",
                "severity": "critical",
                "value": float(len(faults)),
                "threshold": None,
            }
        )
    if noun != "UPS":
        for check in checks:
            if check["message"].startswith("UPS "):
                check["message"] = noun + check["message"][3:]
    return checks


def cleared_alerts(status: dict[str, Any], checks: list[dict[str, Any]]) -> list[str]:
    """The built-in alerts a poll's state clears (``apc.ups_cleared_alerts``)
    and, for a unit read here, the hardware alarm it no longer reports. An
    APC state never raised that alert, so it is not asked to clear it."""
    cleared = apc.ups_cleared_alerts(status, checks)
    if status.get("reader") and ALERT_FAULT not in {check["metric"] for check in checks}:
        cleared.append(ALERT_FAULT)
    return cleared


def metric_samples(host_id: int, status: dict[str, Any]) -> list[tuple]:
    """The ``metric_samples`` rows of one poll's power state: the APC UPS
    ones, the whole-host ones added here and a row per outlet (label
    ``outlet``)."""
    rows = apc.ups_metric_samples(host_id, status)
    for metric, key in EXTRA_METRICS.items():
        value = status.get(key)
        if value is not None:
            rows.append((host_id, metric, "{}", float(value)))
    for outlet in status.get("outlets") or []:
        if outlet.get("power_w") is not None:
            rows.append(
                (host_id, OUTLET_POWER_METRIC, json.dumps({"outlet": str(outlet["name"])}), float(outlet["power_w"]))
            )
    return rows


def metric_value(status: dict[str, Any] | None, metric: str) -> float | None:
    """The value of one ``UPS_METRICS`` metric in a poll's power state."""
    key = UPS_METRICS.get(metric)
    value = (status or {}).get(key) if key else None
    return float(value) if value is not None else None
