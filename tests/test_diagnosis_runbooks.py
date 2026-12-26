"""Diagnosis runbooks: what a step may be. Only read-only steps on an allow
list are accepted, and a refusal says why. Pure, no database."""

from __future__ import annotations

import pytest
from netcontrol.diagnosis_runbooks import RunbookError, clean_runbook
from netcontrol.drivers import get_driver


def show(*commands, **extra):
    return {"kind": "show", "label": "Read", "params": {"commands": list(commands)}, **extra}


def check(read="command", params=None, operator=">=", expected=1, **extra):
    params = {"command": "show ip interface brief", "pattern": "up"} if params is None else params
    body = {"read": read, "params": params, "operator": operator, "expected": expected}
    return {"kind": "check", "label": "Check", "params": body, **extra}


def step(kind, params=None, **extra):
    return {"kind": kind, "label": kind, "params": params or {}, **extra}


def runbook(*steps, **extra):
    return {
        "name": "Interface down",
        "device_types": ["cisco_ios"],
        "steps": list(steps) or [show("show version")],
        **extra,
    }


def refused(data) -> str:
    with pytest.raises(RunbookError) as caught:
        clean_runbook(data)
    return caught.value.reason


def test_every_step_kind_is_accepted_and_tidied():
    clean = clean_runbook(
        runbook(
            show("show   ip interface brief", "show ip interface brief", on_fail="step:3"),
            check(),
            step("poll", {"metric": "cpu_percent", "operator": "<", "expected": 90}, on_pass="finish:busy"),
            step("path"),
            step("ping", {"target": "silent_hop"}),
            check("neighbors", {"protocol": "bgp"}),
            check("route", {"prefix": "192.0.2.0/24"}, "==", 1),
            findings={"busy": "The device is busy."},
        )
    )
    first = clean["steps"][0]
    assert first["params"] == {"commands": ["show ip interface brief"]}
    assert (first["on_pass"], first["on_fail"], first["on_not_read"]) == ("next", "step:3", "next")
    assert clean["default_finding"] == "inconclusive" and set(clean["findings"]) == {"busy", "inconclusive"}


@pytest.mark.parametrize("kind", ["configure", "config", "job", "", None])
def test_a_step_that_is_not_read_only_is_refused(kind):
    assert "only reads" in refused(runbook(step(kind)))


@pytest.mark.parametrize(
    "command",
    ["configure terminal", "show running-config", "reload", "clear counters", "write memory", "show versions"],
)
def test_a_command_off_the_allow_list_is_refused_by_name(command):
    for steps in (show(command), check(params={"command": command, "pattern": "x"})):
        reason = refused(runbook(steps))
        assert reason.startswith("Step 1:") and command in reason and "allow list" in reason


@pytest.mark.parametrize("command", ["show version | include x", "show version\nreload", "show version ; reload"])
def test_a_command_that_is_not_plain_text_is_refused(command):
    assert "Not a plain show command" in refused(runbook(show(command)))


def test_a_command_is_allowed_when_one_device_type_of_the_scope_allows_it():
    assert not get_driver("cisco_ios").show_commands.allows("show chassis alarms")
    refused(runbook(show("show chassis alarms")))
    clean_runbook(runbook(show("show chassis alarms"), device_types=["cisco_ios", "juniper_junos"]))


@pytest.mark.parametrize(
    "steps, says",
    [
        ([step("ping", {"target": "192.0.2.7"})], "not a typed address"),
        ([step("ping", {"target": "silent_hop"}), step("path")], "needs a path step before"),
        ([step("path", {"destination": "192.0.2.7"})], "Unknown setting"),
        ([{**show("show version"), "params": {"commands": ["show version"], "config": "x"}}], "Unknown setting"),
        ([{**show("show version"), "on_failure": "next"}], "Unknown setting"),
        ([check("metric", {"metric": "cpu_percent"})], "A check step reads one of"),
        ([check("route", {"prefix": "192.0.2.0/24"}, ">=", 3)], "either true or false"),
        ([check(expected="many")], "must be a number"),
        ([check(expected=float("nan"))], "must be a number"),
        ([step("poll", {"metric": "made_up", "operator": "<", "expected": 1})], "A poll step reads one of"),
        ([{**show("show version"), "label": " "}], "label is required"),
        ([show()], "at least one show command"),
        ([show(*[f"show ip route 192.0.2.{n}" for n in range(6)])], "at most 5 commands"),
        ([show("show version")] * 16, "at most 15 steps"),
        ([show(*[f"show ip route 192.0.{s}.{n}" for n in range(5)]) for s in range(5)], "at most 20 commands"),
    ],
)
def test_bad_steps_are_refused_with_the_reason(steps, says):
    assert says in refused(runbook(*steps))


@pytest.mark.parametrize(
    "target, says",
    [
        ("step:1", "later step"),
        ("step:2", "later step"),
        ("step:9", "later step"),
        ("finish:unlisted", "does not list"),
        ("back", "Unknown target"),
    ],
)
@pytest.mark.parametrize("outcome", ["on_pass", "on_fail", "on_not_read"])
def test_targets_only_go_forward_or_finish_with_a_listed_finding(outcome, target, says):
    assert says in refused(runbook(show("show version"), show("show version", **{outcome: target})))


@pytest.mark.parametrize(
    "change, says",
    [
        ({"name": ""}, "name is required"),
        ({"device_types": []}, "at least one device type"),
        ({"device_types": ["toaster"]}, "Unknown device type"),
        ({"findings": {"Bad Code": "x"}}, "short lowercase word"),
        ({"findings": {"cancelled": "x"}}, "used by Plexus"),
        ({"default_finding": "unlisted"}, "default finding"),
        ({"steps": []}, "at least one step"),
        ({"description": "a\x00b"}, "cannot be stored"),
    ],
)
def test_bad_runbooks_are_refused_with_the_reason(change, says):
    assert says in refused({**runbook(), **change})


SECRET = "{{secret.snmp_key}}"


@pytest.mark.parametrize(
    "data",
    [
        {**runbook(), "name": SECRET},
        {**runbook(), "description": SECRET},
        {**runbook(), "findings": {"down": SECRET}},
        runbook({**show("show version"), "label": SECRET}),
        runbook(show(SECRET)),
        runbook(check(params={"command": "show version", "pattern": SECRET})),
    ],
)
def test_a_secret_reference_is_refused_anywhere(data):
    assert "secret variable" in refused(data)
