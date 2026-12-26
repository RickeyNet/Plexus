"""The diagnosis runbooks that ship with Plexus (docs/diagnosis-runbooks.md).

Each is an ordinary definition that passes ``clean_runbook``. They are stored
at start-up (``db.seed_built_in_diagnosis_runbooks``, which finds one by its
name, so renaming one adds another). None names an alert that starts it.

A runbook lists only the device types whose commands the drivers hold and,
for a neighbor check, whose answers ``netcontrol/device_state.py`` reads.
"""

from __future__ import annotations

from typing import Any

from netcontrol.diagnosis_runbooks import clean_runbook

_CISCO = ("cisco_ios", "cisco_xe", "cisco_xr", "cisco_nxos", "cisco_nxos_ssh", "cisco_asa", "cisco_ftd")
_ARUBA_SWITCH = ("aruba_osswitch", "aruba_procurve", "hp_procurve")
_ALL = (
    *_CISCO,
    "juniper_junos",
    "arista_eos",
    "aruba_aoscx",
    *_ARUBA_SWITCH,
    "fortinet",
    "paloalto_panos",
    "netgear_prosafe",
)
# Those with a command that prints the error counters of every interface.
_COUNTERS = (*_CISCO, "juniper_junos", "arista_eos", "aruba_aoscx")
_BGP = (*_COUNTERS, "fortinet", "paloalto_panos")
_OSPF = (*_BGP, *_ARUBA_SWITCH, "netgear_prosafe")


def _step(kind: str, label: str, params: dict[str, Any], **targets: str) -> dict[str, Any]:
    return {"kind": kind, "label": label, "params": params, **targets}


def _show(label: str, *topics: str, **targets: str) -> dict[str, Any]:
    return _step("show", label, {"topics": list(topics)}, **targets)


def _finish(code: str) -> dict[str, str]:
    """Every result of a step ends the run with the finding ``code``."""
    return {outcome: f"finish:{code}" for outcome in ("on_pass", "on_fail", "on_not_read")}


def _neighbor_lost(protocol: str, name: str, device_types: tuple[str, ...]) -> dict[str, Any]:
    return {
        "name": f"{name} neighbor lost",
        "description": f"Counts the {name} neighbors that are up, then reads neighbors, interfaces, routes and log.",
        "device_types": list(device_types),
        "findings": {
            "no_neighbor_up": f"No {name} neighbor is up. Check the interfaces and the log in the output.",
            "some_up": (
                f"At least one {name} neighbor is up. Compare the neighbors in the output with the one that was lost."
            ),
            "not_read": "The neighbors could not be read. Check that Plexus can sign in to the device.",
        },
        "default_finding": "not_read",
        "steps": [
            _step(
                "check",
                f"A {name} neighbor is up",
                {"read": "neighbors", "params": {"protocol": protocol}, "operator": ">=", "expected": 1},
                on_pass="step:3",
                on_not_read="finish:not_read",
            ),
            _show("Read what is around the neighbors", protocol, "interfaces", "routes", "log",
                  **_finish("no_neighbor_up")),
            _show("Read what is around the neighbors", protocol, "interfaces", "routes", "log",
                  **_finish("some_up")),
        ],
    }


_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "Device down",
        "description": "Pings the device and tries to sign in, to tell an outage from a monitoring problem.",
        "device_types": list(_ALL),
        "findings": {
            "answers": (
                "The device answers pings and sign-in. Check its uptime in the output for a restart, and how "
                "it is monitored."
            ),
            "no_sign_in": "The device answers pings but its commands could not be read. Check sign-in and SSH.",
            "ping_blocked": "The device does not answer pings but can be signed in to. Check what blocks ping.",
            "unreachable": "The device cannot be reached. Check its power, its uplink and the path to it.",
        },
        "default_finding": "unreachable",
        "steps": [
            _step("ping", "Ping the device", {"target": "device"}, on_fail="step:3"),
            _show("Read version, uptime and log", "system", "log", on_pass="finish:answers",
                  on_not_read="finish:no_sign_in"),
            _show("Try to sign in", "system", on_pass="finish:ping_blocked", on_not_read="finish:unreachable"),
        ],
    },
    {
        "name": "Interface errors",
        "description": "Reads the error counters of the interfaces, their state and the log.",
        "device_types": list(_COUNTERS),
        "findings": {
            "review": (
                "Find the interface in the output. Rising CRC or input errors point to the cable or optic, "
                "output drops to congestion."
            ),
            "not_read": "The counters could not be read. Check that Plexus can sign in to the device.",
        },
        "default_finding": "review",
        "steps": [
            _show("Read the error counters", "counters", on_not_read="finish:not_read"),
            _show("Read interface state and log", "interfaces", "log"),
        ],
    },
    _neighbor_lost("bgp", "BGP", _BGP),
    _neighbor_lost("ospf", "OSPF", _OSPF),
    {
        "name": "High CPU",
        "description": "Checks the newest polled CPU value, then reads the processes and the log.",
        "device_types": list(_ALL),
        "findings": {
            "busy": "CPU was high, or had no recent poll. Look for the busiest process in the output.",
            "passed": "The newest poll has CPU under 80%. The output shows what runs now.",
            "not_read": "The processes could not be read. Check that Plexus can sign in to the device.",
        },
        "default_finding": "busy",
        "steps": [
            _step("poll", "Polled CPU is 80% or more", {"metric": "cpu_percent", "operator": ">=", "expected": 80},
                  on_fail="step:3"),
            _show("Read processes and log", "cpu", "log", on_pass="finish:busy", on_not_read="finish:not_read"),
            _show("Read processes and log", "cpu", "log", on_pass="finish:passed", on_not_read="finish:not_read"),
        ],
    },
    {
        "name": "High packet loss",
        "description": "Pings the device, checks the polled packet loss, then reads interfaces and CPU.",
        "device_types": list(_ALL),
        "findings": {
            "no_answer": "The device does not answer pings now. Treat it as down.",
            "no_loss_now": "The newest poll has packet loss under 5%. The loss may have passed.",
            "review": "Look for interface errors, drops, a down link or a busy CPU in the output.",
            "not_read": "The device could not be read. Check that Plexus can sign in to it.",
        },
        "default_finding": "review",
        "steps": [
            _step("ping", "Ping the device", {"target": "device"}, on_fail="finish:no_answer"),
            _step("poll", "Polled packet loss is 5% or more",
                  {"metric": "packet_loss_pct", "operator": ">=", "expected": 5}, on_fail="finish:no_loss_now"),
            _show("Read interfaces and CPU", "counters", "interfaces", "cpu", on_not_read="finish:not_read"),
        ],
    },
    {
        "name": "Path broken",
        "description": "Reads a path test and, when it did not reach its target, pings the first silent hop.",
        "device_types": list(_ALL),
        "findings": {
            "path_reached": "The path test reached its target. The path was not broken when it last ran.",
            "hop_answers": (
                "The path test did not reach its target, but its first silent hop answers pings from Plexus. "
                "That hop may only ignore path test probes, or has recovered; check from there onwards."
            ),
            "hop_silent": (
                "The path test did not reach its target and its first silent hop does not answer pings. "
                "Check that hop, the link to it, and whether it blocks ping."
            ),
            "path_not_read": "The path test run could not be read. Run the path test, then run this again.",
            "hop_not_read": (
                "The path test did not reach its target, but the first silent hop could not be read. "
                "Check the hops of the stored run."
            ),
        },
        "default_finding": "path_not_read",
        "steps": [
            _step("path", "The path test reached its target", {}, on_pass="finish:path_reached",
                  on_not_read="finish:path_not_read"),
            _step("ping", "Ping the first silent hop", {"target": "silent_hop"}, on_pass="finish:hop_answers",
                  on_fail="finish:hop_silent", on_not_read="finish:hop_not_read"),
        ],
    },
)


def built_in_runbooks() -> list[dict[str, Any]]:
    """The built-ins, checked and tidied as a saved runbook is."""
    return [clean_runbook(definition) for definition in _DEFINITIONS]
