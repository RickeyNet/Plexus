"""The graph of a workflow: its canonical form and the checks made when one
is saved (``docs/superpowers/specs/2026-12-30-workflows-design.md``, "What
is checked when a workflow is saved").

Pure: no database, no request. ``check_graph`` answers the graph in
canonical form and a list of errors, each ``{"step", "code", "message"}``
with ``step`` the key of the step it is about (``None``: the whole graph).
The checks that need the database (does the saved job exist, may the caller
use it) are the caller's, ``netcontrol/routes/workflows.py``.

A graph is ``{"format": 1, "steps": [...], "links": [...]}``. A step has a
``key``, a ``name``, a ``kind`` (``job`` or ``approval``) and ``needs``
(``any`` or ``all``). A link is ``{"from": key, "to": key, "on": "success" |
"failure" | "always"}``.

A job step may read values (``inputs``: a task input from a workflow input
or from an output of an earlier step) and may run only on the devices an
earlier job step finished or failed on (``devices``:
``{"step": key, "list": "ok" | "failed"}``). The lists only narrow the
step's own devices; they are not values and fill no task input.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from functools import lru_cache
from typing import TypeGuard

from netcontrol.device_model import MAX_ID
from netcontrol.job_inputs import FIELD_NAME_RE

__all__ = [
    "ConditionsTooComplex",
    "DEVICE_LISTS",
    "FORMAT",
    "JOB_STEP_OUTPUTS",
    "MAX_GRAPH_BYTES",
    "MAX_LINKS",
    "MAX_STEPS",
    "STEP_OUTPUTS",
    "ancestors",
    "check_graph",
    "encode_graph",
    "evaluate",
    "unordered_pairs",
]

FORMAT = 1
MAX_STEPS = 50
MAX_LINKS = 200
MAX_GRAPH_BYTES = 64 * 1024
MAX_STEP_NAME = 80
MAX_NOTE = 500
MAX_TIMEOUT_MINUTES = 10080
DEFAULT_TIMEOUT_MINUTES = 1440
MAX_ACCESS_GROUPS = 200

KINDS = ("job", "approval")
NEEDS = ("any", "all")
LINK_ON = ("success", "failure", "always")

# What a later step may read from an earlier one as a value. A job step also
# gives the outputs its task declares (``check_graph``'s ``task_outputs``).
JOB_STEP_OUTPUTS = ("status", "job_id", "hosts_ok", "hosts_failed", "hosts_skipped")
STEP_OUTPUTS = {"job": JOB_STEP_OUTPUTS, "approval": ("status",)}
# The device lists of a job step, by the name a step's ``devices`` uses, and
# the key each has in the step's stored outputs. Never a value.
DEVICE_LISTS = {"ok": "devices_ok", "failed": "devices_failed"}


def _error(step: str | None, code: str, message: str) -> dict:
    return {"step": step, "code": code, "message": message}


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _binding(key: str, name: object, raw: object, errors: list[dict]) -> dict | None:
    """One entry of a job step's ``inputs`` in canonical form."""
    if not isinstance(name, str) or not FIELD_NAME_RE.match(name):
        errors.append(_error(key, "binding", f"Step '{key}': '{name}' is not the name of a task input."))
        return None
    if isinstance(raw, dict) and raw.get("from") == "input" and isinstance(raw.get("name"), str):
        return {"from": "input", "name": raw["name"]}
    if (
        isinstance(raw, dict)
        and raw.get("from") == "step"
        and isinstance(raw.get("step"), str)
        and isinstance(raw.get("output"), str)
    ):
        return {"from": "step", "step": raw["step"], "output": raw["output"]}
    errors.append(
        _error(
            key,
            "binding",
            f"Step '{key}': the value for '{name}' must come from a workflow input or from an output of a step.",
        )
    )
    return None


def _step(raw: object, index: int, seen: set[str], errors: list[dict]) -> dict | None:
    """One step in canonical form, or ``None`` when it has no usable key."""
    where = f"Step {index + 1}"
    if not isinstance(raw, dict):
        errors.append(_error(None, "step", f"{where} is not a step."))
        return None
    key = raw.get("key")
    if not isinstance(key, str) or not FIELD_NAME_RE.match(key):
        errors.append(
            _error(
                key if isinstance(key, str) else None,
                "key",
                f"{where}: its key must be 1 to 64 letters, digits or underscores and not start with a digit.",
            )
        )
        return None
    if key in seen:
        errors.append(_error(key, "key", f"Step '{key}': the key is used twice."))
        return None
    seen.add(key)

    name = raw.get("name", key)
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_STEP_NAME:
        errors.append(_error(key, "name", f"Step '{key}': its name must have 1 to {MAX_STEP_NAME} characters."))
        name = key
    kind = raw.get("kind")
    if kind not in KINDS:
        errors.append(_error(key, "kind", f"Step '{key}': its kind must be job or approval."))
        return {"key": key, "name": name.strip(), "kind": "", "needs": "any"}
    needs = raw.get("needs", "any")
    if needs not in NEEDS:
        errors.append(_error(key, "needs", f"Step '{key}': needs must be any or all."))
        needs = "any"
    step: dict = {"key": key, "name": name.strip(), "kind": kind, "needs": needs}

    if kind == "job":
        saved_job_id = raw.get("saved_job_id")
        if not _is_int(saved_job_id) or not 1 <= saved_job_id <= MAX_ID:
            errors.append(_error(key, "saved_job_missing", f"Step '{key}': choose a saved job."))
            saved_job_id = None
        step["saved_job_id"] = saved_job_id
        if "run_from" in raw:
            if raw["run_from"] not in ("central", "auto", "assigned"):
                errors.append(_error(key, "run_from", f"Step '{key}': select a valid job destination."))
            else:
                step["run_from"] = raw["run_from"]
        inputs = raw.get("inputs") or {}
        bindings: dict = {}
        if not isinstance(inputs, dict):
            errors.append(_error(key, "binding", f"Step '{key}': its inputs must be a set of named values."))
        else:
            for input_name, value in inputs.items():
                binding = _binding(key, input_name, value, errors)
                if binding is not None:
                    bindings[input_name] = binding
        step["inputs"] = bindings
        partial_ok = raw.get("partial_ok", False)
        if not isinstance(partial_ok, bool):
            errors.append(_error(key, "partial_ok", f"Step '{key}': partial_ok must be true or false."))
            partial_ok = False
        step["partial_ok"] = partial_ok
        devices = raw.get("devices")
        if devices is not None:
            if (
                isinstance(devices, dict)
                and isinstance(devices.get("step"), str)
                and devices.get("list") in DEVICE_LISTS
            ):
                step["devices"] = {"step": devices["step"], "list": devices["list"]}
            else:
                errors.append(
                    _error(
                        key,
                        "devices",
                        f"Step '{key}': its devices must name an earlier step and the list ok or failed.",
                    )
                )
        return step

    timeout = raw.get("timeout_minutes", DEFAULT_TIMEOUT_MINUTES)
    if not _is_int(timeout) or not 1 <= timeout <= MAX_TIMEOUT_MINUTES:
        errors.append(
            _error(key, "timeout_minutes", f"Step '{key}': its time limit must be 1 to {MAX_TIMEOUT_MINUTES} minutes.")
        )
        timeout = DEFAULT_TIMEOUT_MINUTES
    step["timeout_minutes"] = timeout
    groups = raw.get("access_group_ids") or []
    if not isinstance(groups, list) or len(groups) > MAX_ACCESS_GROUPS or not all(_is_int(g) and g > 0 for g in groups):
        errors.append(_error(key, "access_group_ids", f"Step '{key}': its access groups must be a list of ids."))
        groups = []
    step["access_group_ids"] = sorted(set(groups))
    note = raw.get("note", "")
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        errors.append(_error(key, "note", f"Step '{key}': its note can have at most {MAX_NOTE} characters."))
        note = ""
    step["note"] = note
    return step


def _links(raw: list, keys: set[str], errors: list[dict]) -> list[dict]:
    """The links in canonical form. A link with an unknown end, onto its own
    step or drawn twice is reported and left out."""
    links: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(raw):
        where = f"Link {index + 1}"
        if not isinstance(item, dict):
            errors.append(_error(None, "link", f"{where} is not a link."))
            continue
        source, target, on = item.get("from"), item.get("to"), item.get("on")
        bad_end = False
        for end in (source, target):
            if not isinstance(end, str) or end not in keys:
                errors.append(_error(None, "link", f"{where} names a step that does not exist: '{end}'."))
                bad_end = True
        if bad_end or not isinstance(source, str) or not isinstance(target, str):
            continue
        if on not in LINK_ON:
            errors.append(
                _error(target, "link", f"{where} from '{source}' to '{target}': on must be success, failure or always.")
            )
            continue
        if source == target:
            errors.append(
                _error(source, "cycle", f"Step '{source}' is in a loop: it follows itself. A step runs once.")
            )
            continue
        if (source, target) in seen:
            errors.append(_error(target, "link", f"Step '{target}': only one link may join it to step '{source}'."))
            continue
        seen.add((source, target))
        links.append({"from": source, "to": target, "on": on})
    return links


def _reach(order: list[str], links: list[dict]) -> dict[str, set[str]]:
    """For each step, the steps that come after it on some path."""
    after: dict[str, list[str]] = {key: [] for key in order}
    for link in links:
        after[link["from"]].append(link["to"])
    reach: dict[str, set[str]] = {}
    for key in order:
        found: set[str] = set()
        stack = list(after[key])
        while stack:
            node = stack.pop()
            if node in found:
                continue
            found.add(node)
            stack.extend(after[node])
        reach[key] = found
    return reach


def ancestors(graph: dict) -> dict[str, set[str]]:
    """For each step key, the keys of the steps that lie before it on some
    path. For a graph that passed ``check_graph``."""
    order = [step["key"] for step in graph.get("steps") or []]
    reach = _reach(order, graph.get("links") or [])
    return {key: {other for other in order if key in reach[other]} for key in order}


# A conjunction of (source, success/failure) results and (join, any)
# references to alternatives. An empty set needs no contested result.
_Requirements = frozenset[tuple[str, str]]
_MAX_CONDITION_STATES = 4096


class ConditionsTooComplex(Exception):
    """The link search ran out of work before it could give an exact answer."""


def _can_run_together(graph: dict, before: dict[str, set[str]]) -> Callable[[frozenset[str]], bool]:
    """Can all the requested steps run in one execution of this acyclic graph?

    Propagate mandatory results forwards before searching the remaining
    alternatives. Only sources with both kinds of conditional link can
    demand conflicting outcomes.
    """
    incoming: dict[str, list[dict]] = {key: [] for key in before}
    for link in graph["links"]:
        incoming[link["to"]].append(link)
    contested = {link["from"] for link in graph["links"] if link["on"] == "success"} & {
        link["from"] for link in graph["links"] if link["on"] == "failure"
    }
    if not contested:
        # One assignment fires every link in this graph.
        return lambda keys: True
    needs_all = {s["key"] for s in graph["steps"] if s["needs"] == "all"}
    # A descendant always has more ancestors. Break ties in step order so
    # the same graph hits the same limit regardless of the server's hash seed.
    rank = {key: (len(parents), -i) for i, (key, parents) in enumerate(before.items())}
    required: dict[str, _Requirements] = {}
    alternatives: dict[str, list[_Requirements]] = {}
    for key in sorted(before, key=rank.__getitem__):
        options = []
        for link in incoming[key]:
            source, on = link["from"], link["on"]
            option = required[source]  # Even an always link needs its source to run.
            if source in contested and on != "always":
                option = option | {(source, on)}
            options.append(option)
        if not options or key in needs_all:
            required[key] = _Requirements().union(*options)
            continue

        # If one path needs only what every path needs (in particular,
        # nothing), it satisfies this join without a choice.
        common = options[0].intersection(*options[1:])
        if common in options:
            required[key] = common
        else:
            alternatives[key] = [option - common for option in options]
            required[key] = common | {(key, "any")}

    # Share one budget across all steps (or pairs) in this check. Count
    # even cache hits: limiting the size of the cache alone can't bound work.
    remaining = _MAX_CONDITION_STATES

    def possible(demands: _Requirements) -> bool:
        nonlocal remaining
        if not remaining:
            raise ConditionsTooComplex
        remaining -= 1
        return search(demands)

    @lru_cache(maxsize=_MAX_CONDITION_STATES)
    def search(demands: _Requirements) -> bool:
        if any((key, "failure") in demands for key, on in demands if on == "success"):
            return False
        pending = {key for key, on in demands if on == "any"}
        if not pending:
            return True
        # Resolve descendants first so a join is expanded at most once per
        # path. Only ancestors of pending joins can still cause a conflict.
        key = max(pending, key=rank.__getitem__)
        relevant = set().union(*(before[join] for join in pending))
        rest = frozenset((src, on) for src, on in demands if on == "any" or src in relevant) - {(key, "any")}
        return any(possible(rest | option) for option in alternatives[key])

    return lambda keys: possible(_Requirements().union(*(required[key] for key in keys)))


def unordered_pairs(graph: dict, keys: list[str]) -> list[tuple[str, str]]:
    """Unordered pairs that can actually run together, excluding mutually
    exclusive branches. Raises ConditionsTooComplex if the search runs out
    of budget."""
    before = ancestors(graph)
    possible = _can_run_together(graph, before)
    return [
        (a, b)
        for i, a in enumerate(keys)
        for b in keys[i + 1 :]
        if a not in before[b] and b not in before[a] and possible(frozenset((a, b)))
    ]


def _shape_errors(order: list[str], links: list[dict], errors: list[dict]) -> bool:
    """The loop, start and reachability checks. True when the graph has no
    loop (so "before" has a meaning)."""
    reach = _reach(order, links)
    looped = [key for key in order if key in reach[key]]
    reported: set[str] = set()
    for key in looped:
        if key in reported:
            continue
        loop = [other for other in order if other == key or (other in reach[key] and key in reach[other])]
        reported.update(loop)
        for member in loop:
            errors.append(
                _error(
                    member,
                    "cycle",
                    f"Step '{member}' is in a loop ({', '.join(loop)}). A workflow cannot go back to an earlier step.",
                )
            )
    targets = {link["to"] for link in links}
    starts = [key for key in order if key not in targets]
    if order and not starts:
        errors.append(_error(None, "no_start", "No step can start the run: every step comes after another step."))
    reachable = set(starts)
    for key in starts:
        reachable |= reach[key]
    for key in order:
        if key not in reachable and key not in looped:
            errors.append(
                _error(
                    key,
                    "unreachable",
                    f"Step '{key}' can never run: no path leads to it from a step that starts the run.",
                )
            )
    return not looped and not any(e["code"] == "cycle" for e in errors)


def _binding_errors(
    steps: list[dict],
    before: dict[str, set[str]],
    input_names: set[str],
    task_outputs: Mapping[str, Collection[str]],
    errors: list[dict],
) -> None:
    kinds = {step["key"]: step["kind"] for step in steps}
    for step in steps:
        key = step["key"]
        devices = step.get("devices")
        if devices is not None:
            source = devices["step"]
            if kinds.get(source) != "job":
                errors.append(
                    _error(key, "devices", f"Step '{key}': its devices come from '{source}', which is not a job step.")
                )
            elif source not in before.get(key, set()):
                errors.append(
                    _error(
                        key,
                        "devices",
                        f"Step '{key}': its devices come from step '{source}', which does not come before it.",
                    )
                )
        for name, binding in (step.get("inputs") or {}).items():
            if binding["from"] == "input":
                if binding["name"] not in input_names:
                    errors.append(
                        _error(
                            key,
                            "binding",
                            f"Step '{key}': '{name}' reads the workflow input '{binding['name']}', "
                            "which the workflow does not have.",
                        )
                    )
                continue
            source = binding["step"]
            if source not in kinds:
                errors.append(
                    _error(key, "binding", f"Step '{key}': '{name}' reads step '{source}', which does not exist.")
                )
            elif source not in before.get(key, set()):
                errors.append(
                    _error(
                        key,
                        "binding",
                        f"Step '{key}': '{name}' reads step '{source}', which does not come before it.",
                    )
                )
            elif binding["output"] in DEVICE_LISTS.values():
                errors.append(
                    _error(
                        key,
                        "binding",
                        f"Step '{key}': '{name}' reads a list of devices. A list of devices can only choose "
                        "the devices a step runs on.",
                    )
                )
            elif binding["output"] not in STEP_OUTPUTS.get(kinds[source], ()) and binding["output"] not in (
                task_outputs.get(source) or ()
            ):
                errors.append(
                    _error(
                        key,
                        "binding",
                        f"Step '{key}': '{name}' reads '{binding['output']}', which step '{source}' does not give.",
                    )
                )


def encode_graph(graph: dict) -> str:
    """The exact text stored in graph_json and counted against the size limit."""
    return json.dumps(graph, separators=(",", ":"))


# How a step ended, as links read it ("Which step runs next" in the design).
RESULTS = ("success", "failed", "skipped")
# The results of its source a link fires on; on any other it dies.
_FIRES = {"success": ("success",), "failure": ("failed",), "always": ("success", "failed")}


def evaluate(graph: dict, results: dict[str, str]) -> dict[str, list[str]]:
    """Which steps run next and which are skipped, from how steps ended.

    ``results``: step key to ``success``, ``failed`` or ``skipped`` for the
    steps that ended; anything else (a step that waits, runs or is held)
    counts as not ended. The answer is ``{"start": [...], "skip": [...]}``
    in the order of ``graph["steps"]``: ``start`` names every step without a
    result that may run now (the caller leaves out the ones it has started
    already), ``skip`` every step that will not run in this run, skips that
    follow from skips included.

    A step is judged only when none of its incoming links is open (every
    source has ended). It runs when a link fired (``needs`` ``any``) or all
    of them did (``all``), and always when it has no incoming link. The
    answer depends only on ``results``, never on which step ended first."""
    ended = {key: value for key, value in results.items() if value in RESULTS}
    incoming: dict[str, list[dict]] = {step["key"]: [] for step in graph.get("steps") or []}
    for link in graph.get("links") or []:
        if link.get("to") in incoming and link.get("from") in incoming:
            incoming[link["to"]].append(link)
    start: list[str] = []
    skip: set[str] = set()
    changed = True
    while changed:
        changed = False
        start = []
        for step in graph.get("steps") or []:
            key = step["key"]
            if key in ended:
                continue
            links = incoming[key]
            if any(link["from"] not in ended for link in links):
                continue
            fired = [ended[link["from"]] in _FIRES.get(link.get("on") or "", ()) for link in links]
            runs = not links or (all(fired) if step.get("needs") == "all" else any(fired))
            if runs:
                start.append(key)
            else:
                ended[key] = "skipped"
                skip.add(key)
                changed = True
    return {"start": start, "skip": [step["key"] for step in graph.get("steps") or [] if step["key"] in skip]}


def check_graph(
    raw: object,
    *,
    input_names: set[str] | frozenset[str] = frozenset(),
    task_outputs: Mapping[str, Collection[str]] | None = None,
) -> tuple[dict, list[dict]]:
    """``raw`` in canonical form and what is wrong with it (an empty list: it
    may be saved). ``input_names``: the names of the workflow's own inputs,
    which a step's value may come from. ``task_outputs``: by step key, the
    outputs the task of that job step declares, which a later step may read
    beside the built-in ones. With errors the answered graph holds
    what could be read; do not store it."""
    errors: list[dict] = []
    empty: dict = {"format": FORMAT, "steps": [], "links": []}
    if not isinstance(raw, dict):
        return empty, [_error(None, "graph", "The steps and links are missing.")]
    if raw.get("format", FORMAT) != FORMAT:
        return empty, [_error(None, "format", "This workflow was made by a newer Plexus and cannot be saved here.")]
    raw_steps, raw_links = raw.get("steps"), raw.get("links", [])
    if not isinstance(raw_steps, list) or not isinstance(raw_links, list):
        return empty, [_error(None, "graph", "The steps and the links must each be a list.")]
    if not raw_steps:
        return empty, [_error(None, "no_steps", "A workflow needs at least one step.")]
    if len(raw_steps) > MAX_STEPS:
        extra = raw_steps[MAX_STEPS]
        key = extra.get("key") if isinstance(extra, dict) and isinstance(extra.get("key"), str) else None
        named = f"step '{key}'" if key else f"step {MAX_STEPS + 1}"
        return empty, [
            _error(
                key,
                "too_many_steps",
                f"A workflow can have at most {MAX_STEPS} steps; this one has {len(raw_steps)}. "
                f"The first one over the limit is {named}.",
            )
        ]
    if len(raw_links) > MAX_LINKS:
        return empty, [
            _error(
                None,
                "too_many_links",
                f"A workflow can have at most {MAX_LINKS} links; this one has {len(raw_links)}.",
            )
        ]

    seen: set[str] = set()
    steps = [step for step in (_step(item, i, seen, errors) for i, item in enumerate(raw_steps)) if step is not None]
    order = [step["key"] for step in steps]
    links = _links(raw_links, set(order), errors)
    graph = {"format": FORMAT, "steps": steps, "links": links}
    if _shape_errors(order, links, errors):
        before = ancestors(graph)
        if any(step["needs"] == "all" for step in steps):
            possible = _can_run_together(graph, before)
            for key in order:
                try:
                    reachable = possible(frozenset((key,)))
                except ConditionsTooComplex:
                    errors.append(
                        _error(key, "too_complex", f"Step '{key}': its link conditions are too complex to check.")
                    )
                    break
                if not reachable:
                    errors.append(
                        _error(key, "unreachable", f"Step '{key}' can never run: its link conditions conflict.")
                    )
        _binding_errors(steps, before, set(input_names), task_outputs or {}, errors)
    if len(encode_graph(graph).encode("utf-8")) > MAX_GRAPH_BYTES:
        errors.append(_error(None, "too_large", f"The steps and links are larger than {MAX_GRAPH_BYTES // 1024} KB."))
    return graph, errors
