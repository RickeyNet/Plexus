"""Diagnosis runbooks: what a runbook may hold
(docs/superpowers/specs/2026-12-24-diagnosis-runbooks-design.md).

A runbook is up to ``MAX_STEPS`` steps, each reading one piece of evidence.
The step kinds are closed and every one only reads: ``show`` and ``check``
send nothing that is not on a driver's allow list (``show`` names commands, or
topics that stand for each device type's own), ``poll`` reads the stored
poll, ``ping`` only reaches an address the device or a stored path run has,
and ``path`` reads a stored path test run.

``clean_runbook`` checks and tidies one before it is stored; ``follow`` says
where a step's result leads. Pure (no I/O). Storing:
``routes/db/diagnosis.py``; running: ``netcontrol/diagnosis_runner.py``; the
API: ``netcontrol/routes/diagnosis.py``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from routes.secret_resolver import has_secret_references

from netcontrol import running_checks as rc
from netcontrol.drivers import get_driver, registered_device_types
from netcontrol.drivers.show_commands import TOPICS, normalise_command

STEP_KINDS: tuple[str, ...] = ("show", "check", "poll", "ping", "path")
OUTCOMES: tuple[str, ...] = ("on_pass", "on_fail", "on_not_read")
# What a step that was run ends in; ``on_<result>`` names its target.
PASS, FAIL, NOT_READ = "pass", "fail", "not_read"
# What a ping step may reach: never a typed address.
PING_TARGETS: tuple[str, ...] = ("device", "silent_hop")
# What a show step may name instead of commands; the others need an interface.
SHOW_TOPICS: tuple[str, ...] = tuple(topic for topic in TOPICS if topic not in ("interface", "optics"))

MAX_STEPS = 15
MAX_STEP_COMMANDS = 5
# Commands one run may send, as the command runner's ``MAX_COMMANDS``.
MAX_RUN_COMMANDS = 20
MAX_FINDINGS = 30
MAX_NAME = 100
MAX_DESCRIPTION = 500
MAX_LABEL = 100
MAX_SENTENCE = 300

DEFAULT_FINDING = "inconclusive"
DEFAULT_FINDING_TEXT = "The steps did not point to one cause."
# Codes a run ends with by itself; a runbook cannot give them another meaning.
RESERVED_FINDINGS: tuple[str, ...] = ("cancelled", "interrupted", "skipped")
MAX_ON_ALERTS = 20

_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_STEP_TARGET = re.compile(r"step:([1-9][0-9]{0,2})")


class RunbookError(ValueError):
    """Why a runbook is refused; ``reason`` is written for the user."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _text(value: Any, what: str, limit: int, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise RunbookError(f"{what} must be text")
    text = value.strip()
    if required and not text:
        raise RunbookError(f"{what} is required")
    if len(text) > limit:
        raise RunbookError(f"{what} is at most {limit} characters")
    if "\x00" in text:
        raise RunbookError(f"{what} holds a character that cannot be stored")
    _no_secret(text, what)
    return text


def _no_secret(text: str, what: str) -> None:
    if has_secret_references(text):
        raise RunbookError(f"{what} must not refer to a secret variable")


def _only(params: Mapping[str, Any], *names: str) -> None:
    extra = sorted(str(key) for key in params if key not in names)
    if extra:
        raise RunbookError(f"Unknown setting: {extra[0][:40]}")


def _comparison(read: str, read_params: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    operator, expected = params.get("operator"), params.get("expected")
    if not isinstance(operator, str):
        raise RunbookError("Choose an operator")
    if isinstance(expected, bool) or not isinstance(expected, int | float) or not -1e15 <= expected <= 1e15:
        raise RunbookError("The expected value must be a number")
    if not math.isfinite(expected):
        raise RunbookError("The expected value must be a number")
    try:
        rc.clean_expected(read, read_params, operator, expected)
    except ValueError as exc:
        raise RunbookError(str(exc)) from exc
    return {"operator": operator, "expected": expected}


def _not_allowed(command: str) -> RunbookError:
    return RunbookError(f"'{command[:80]}' is not on the allow list of any device type of this runbook")


def _topics(named: Any, device_types: list[str]) -> list[str]:
    if not isinstance(named, list) or not all(isinstance(topic, str) for topic in named):
        raise RunbookError("The topics must be a list of names")
    for topic in named:
        if topic not in SHOW_TOPICS:
            raise RunbookError(f"Unknown topic: {topic[:40]!r}")
        if not any(get_driver(t).show_commands.topic_commands([topic]) for t in device_types):
            raise RunbookError(f"No device type of this runbook has a command for the topic '{topic}'")
    return list(dict.fromkeys(named))


def _show(params: Mapping[str, Any], device_types: list[str]) -> tuple[dict[str, Any], int]:
    _only(params, "commands", "topics")
    topics = _topics(params.get("topics") or [], device_types)
    typed = params.get("commands") or []
    if not isinstance(typed, list) or not (typed or topics):
        raise RunbookError("Name at least one show command or topic")
    commands: list[str] = []
    for item in typed:
        if not isinstance(item, str):
            raise RunbookError("A command must be text")
        _no_secret(item, "A command")
        command = normalise_command(item)
        if command is None:
            raise RunbookError(
                f"Not a plain show command: {item.strip()[:80]!r}. Pipes, redirection and special characters "
                "are not accepted"
            )
        if not any(get_driver(t).show_commands.allows(command) for t in device_types):
            raise _not_allowed(command)
        commands.append(command)
    commands = list(dict.fromkeys(commands))
    # The most one device is sent.
    sent = max(len({*get_driver(t).show_commands.topic_commands(topics), *commands}) for t in device_types)
    if len(typed) > MAX_STEP_COMMANDS or sent > MAX_STEP_COMMANDS:
        raise RunbookError(f"A step sends at most {MAX_STEP_COMMANDS} commands")
    return ({"commands": commands, "topics": topics} if topics else {"commands": commands}), sent


def _check(params: Mapping[str, Any], device_types: list[str]) -> tuple[dict[str, Any], int]:
    _only(params, "read", "params", "operator", "expected")
    read = params.get("read")
    if read not in rc.LIVE_READS:
        raise RunbookError("A check step reads one of: " + ", ".join(rc.LIVE_READS))
    raw = params.get("params") or {}
    if not isinstance(raw, Mapping):
        raise RunbookError("The check's settings must be an object")
    for value in raw.values():
        if isinstance(value, str):
            _no_secret(value, "A check setting")
            if "\x00" in value:
                raise RunbookError("A check setting holds a character that cannot be stored")
    try:
        read_params = rc.clean_params(read, raw)
    except ValueError as exc:
        raise RunbookError(str(exc)) from exc
    check = {"read": read, "params": read_params}
    readers = [t for t in device_types if rc.applies(check, t)]
    if not readers:
        if read == "command":
            raise _not_allowed(read_params["command"])
        raise RunbookError(f"No device type of this runbook can be read for a {read} check")
    sent = max(len(rc.commands_for(check, t)) + len(rc.more_commands(check, t, {})) for t in readers)
    return {**check, **_comparison(read, read_params, params)}, sent


def _poll(params: Mapping[str, Any]) -> dict[str, Any]:
    _only(params, "metric", "operator", "expected")
    metric = params.get("metric")
    if metric not in rc.POLL_METRICS:
        raise RunbookError("A poll step reads one of: " + ", ".join(rc.POLL_METRICS))
    return {"metric": metric, **_comparison("metric", {"metric": metric}, params)}


def _step(raw: Mapping[str, Any], device_types: list[str], path_read: bool) -> tuple[dict[str, Any], int]:
    """One step without its targets, and how many commands it sends."""
    kind = raw.get("kind")
    if kind not in STEP_KINDS:
        raise RunbookError(
            f"Unknown step kind: {str(kind)[:40]!r}. A step only reads: it is one of {', '.join(STEP_KINDS)}"
        )
    label = _text(raw.get("label"), "The label", MAX_LABEL)
    params = raw.get("params") or {}
    if not isinstance(params, Mapping):
        raise RunbookError("The step's settings must be an object")
    sent = 0
    if kind == "show":
        clean, sent = _show(params, device_types)
    elif kind == "check":
        clean, sent = _check(params, device_types)
    elif kind == "poll":
        clean = _poll(params)
    elif kind == "ping":
        _only(params, "target")
        target = params.get("target")
        if target not in PING_TARGETS:
            raise RunbookError(
                "A ping step reaches the device or the first silent hop of the path test (device, silent_hop), "
                "not a typed address"
            )
        if target == "silent_hop" and not path_read:
            raise RunbookError("Pinging the first silent hop needs a path step before this one")
        clean = {"target": target}
    else:
        _only(params)
        clean = {}
    return {"kind": kind, "label": label, "params": clean}, sent


def _target(value: Any, position: int, count: int, findings: Mapping[str, str]) -> str:
    target = "next" if value is None else value
    if not isinstance(target, str):
        raise RunbookError("A target must be text")
    if target == "next":
        return target
    step = _STEP_TARGET.fullmatch(target)
    if step:
        number = int(step.group(1))
        if not position < number <= count:
            raise RunbookError(f"'{target}' must name a later step of this runbook")
        return target
    if target.startswith("finish:"):
        if target.removeprefix("finish:") not in findings:
            raise RunbookError(f"'{target[:60]}' names a finding this runbook does not list")
        return target
    raise RunbookError(f"Unknown target: {target[:60]!r}. Use next, step:N or finish:CODE")


def _findings(raw: Any, default: Any) -> tuple[dict[str, str], str]:
    if not isinstance(raw, Mapping):
        raise RunbookError("Findings must be an object of code and sentence")
    if len(raw) > MAX_FINDINGS:
        raise RunbookError(f"A runbook lists at most {MAX_FINDINGS} findings")
    findings: dict[str, str] = {}
    for code, sentence in raw.items():
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise RunbookError(f"A finding code is a short lowercase word, not {str(code)[:40]!r}")
        if code in RESERVED_FINDINGS:
            raise RunbookError(f"The finding code '{code}' is used by Plexus itself")
        findings[code] = _text(sentence, f"The sentence of finding '{code}'", MAX_SENTENCE)
    code = DEFAULT_FINDING if default is None or default == "" else default
    if code == DEFAULT_FINDING:
        findings.setdefault(DEFAULT_FINDING, DEFAULT_FINDING_TEXT)
    if not isinstance(code, str) or code not in findings:
        raise RunbookError("The default finding must be one of the runbook's findings")
    return findings, code


def clean_on_alerts(raw: Any) -> list[str]:
    """The alerts that start the runbook: an alert's metric, its type or the
    name of its alert rule. Empty: none starts it."""
    if not isinstance(raw, list) or not all(isinstance(name, str) for name in raw):
        raise RunbookError("The alerts that start a runbook must be a list of names")
    names = rc.clean_alert_names(raw)
    if len(names) > MAX_ON_ALERTS:
        raise RunbookError(f"A runbook names at most {MAX_ON_ALERTS} alerts")
    return names


def clean_runbook(data: Mapping[str, Any]) -> dict[str, Any]:
    """``data`` (``name``, ``description``, ``device_types``, ``findings``,
    ``default_finding``, ``on_alerts``, ``steps``), checked and tidied; ``RunbookError``."""
    name = _text(data.get("name"), "The name", MAX_NAME)
    description = _text(data.get("description") or "", "The description", MAX_DESCRIPTION, required=False)

    device_types = data.get("device_types")
    if not isinstance(device_types, list) or not device_types:
        raise RunbookError("Choose at least one device type")
    known = set(registered_device_types())
    for device_type in device_types:
        if not isinstance(device_type, str) or device_type not in known:
            raise RunbookError(f"Unknown device type: {str(device_type)[:40]!r}")
    device_types = list(dict.fromkeys(device_types))

    findings, default_finding = _findings(data.get("findings") or {}, data.get("default_finding"))

    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise RunbookError("A runbook needs at least one step")
    if len(raw_steps) > MAX_STEPS:
        raise RunbookError(f"A runbook has at most {MAX_STEPS} steps")

    steps: list[dict[str, Any]] = []
    total = 0
    path_read = False
    for position, raw in enumerate(raw_steps, start=1):
        try:
            if not isinstance(raw, Mapping):
                raise RunbookError("A step must be an object")
            _only(raw, "kind", "label", "params", *OUTCOMES)
            step, sent = _step(raw, device_types, path_read)
            for outcome in OUTCOMES:
                step[outcome] = _target(raw.get(outcome), position, len(raw_steps), findings)
        except RunbookError as exc:
            raise RunbookError(f"Step {position}: {exc.reason}") from exc
        total += sent
        path_read = path_read or step["kind"] == "path"
        steps.append(step)
    if total > MAX_RUN_COMMANDS:
        raise RunbookError(f"A runbook sends at most {MAX_RUN_COMMANDS} commands; this one sends {total}")

    return {
        "name": name,
        "description": description,
        "device_types": device_types,
        "findings": findings,
        "default_finding": default_finding,
        "on_alerts": clean_on_alerts(data.get("on_alerts") or []),
        "steps": steps,
    }


def follow(runbook: Mapping[str, Any], position: int, result: str) -> int | str:
    """Where ``result`` of the step at ``position`` leads: the position of a
    later step, or the code of the finding the run ends with."""
    target = runbook["steps"][position - 1][f"on_{result}"]
    if target.startswith("finish:"):
        return target.removeprefix("finish:")
    following = int(target.removeprefix("step:")) if target.startswith("step:") else position + 1
    return following if following <= len(runbook["steps"]) else runbook["default_finding"]
