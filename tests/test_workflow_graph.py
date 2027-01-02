"""The checks of a workflow's steps and links (``netcontrol/workflow_graph.py``).

Pure: no database. Every refusal names the step it is about.
"""

from __future__ import annotations

from functools import lru_cache
from itertools import product

import pytest
from netcontrol import workflow_graph as wg


def _job(key: str, saved_job_id: int = 1, **extra) -> dict:
    return {"key": key, "name": key, "kind": "job", "saved_job_id": saved_job_id, **extra}


def _approval(key: str, **extra) -> dict:
    return {"key": key, "kind": "approval", **extra}


def _link(source: str, target: str, on: str = "success") -> dict:
    return {"from": source, "to": target, "on": on}


def _graph(steps: list[dict], links: list[dict] | None = None) -> dict:
    return {"format": 1, "steps": steps, "links": links or []}


def _codes(errors: list[dict]) -> set[tuple[str | None, str]]:
    return {(e["step"], e["code"]) for e in errors}


EXAMPLE = _graph(
    [
        _job("pre_check", 1, inputs={"vlan_id": {"from": "input", "name": "vlan_id"}}),
        _job("change", 2),
        _job(
            "post_check",
            3,
            inputs={"expected": {"from": "step", "step": "pre_check", "output": "hosts_ok"}},
        ),
        _job("rollback", 4),
    ],
    [
        _link("pre_check", "change"),
        _link("change", "post_check"),
        _link("post_check", "rollback", "failure"),
        _link("change", "rollback", "failure"),
    ],
)


def test_the_design_example_passes_in_canonical_form():
    graph, errors = wg.check_graph(EXAMPLE, input_names={"vlan_id"})
    assert errors == []
    assert graph["format"] == 1 and [s["key"] for s in graph["steps"]] == [
        "pre_check",
        "change",
        "post_check",
        "rollback",
    ]
    change = graph["steps"][1]
    assert change == {
        "key": "change",
        "name": "change",
        "kind": "job",
        "needs": "any",
        "saved_job_id": 2,
        "inputs": {},
        "partial_ok": False,
    }
    assert graph["links"] == EXAMPLE["links"]
    assert wg.ancestors(graph)["rollback"] == {"pre_check", "change", "post_check"}
    assert wg.ancestors(graph)["pre_check"] == set()


def test_an_approval_step_gets_its_defaults_and_unknown_fields_are_dropped():
    graph, errors = wg.check_graph(_graph([_approval("ok", colour="red", access_group_ids=[3, 3, 1])]))
    assert errors == []
    assert graph["steps"] == [
        {
            "key": "ok",
            "name": "ok",
            "kind": "approval",
            "needs": "any",
            "timeout_minutes": 1440,
            "access_group_ids": [1, 3],
            "note": "",
        }
    ]


def test_a_loop_is_refused_and_names_each_step_in_it():
    graph = _graph(
        [_job("first"), _job("a"), _job("b"), _job("c")],
        [_link("first", "a"), _link("a", "b"), _link("b", "c"), _link("c", "a", "failure")],
    )
    _, errors = wg.check_graph(graph)
    assert _codes(errors) == {("a", "cycle"), ("b", "cycle"), ("c", "cycle")}
    assert all("a, b, c" in e["message"] and f"'{e['step']}'" in e["message"] for e in errors)


def test_a_step_that_follows_itself_is_a_loop():
    _, errors = wg.check_graph(_graph([_job("a")], [_link("a", "a", "always")]))
    assert _codes(errors) == {("a", "cycle")}
    assert "'a'" in errors[0]["message"]


def test_a_step_no_path_leads_to_is_refused_by_name():
    # ``tail`` hangs off a loop: no step that starts the run reaches it.
    graph = _graph(
        [_job("first"), _job("c"), _job("d"), _job("tail")],
        [_link("c", "d"), _link("d", "c"), _link("d", "tail")],
    )
    _, errors = wg.check_graph(graph)
    assert _codes(errors) == {("c", "cycle"), ("d", "cycle"), ("tail", "unreachable")}
    unreachable = next(e for e in errors if e["code"] == "unreachable")
    assert "'tail'" in unreachable["message"] and "can never run" in unreachable["message"]


def test_reachability_requires_one_consistent_set_of_results():
    # Each of x and y can succeed separately, but not together. A join
    # that accepts either may still feed another join requiring y.
    steps = [
        _job("end", needs="all"),
        _job("join"),
        _job("x"),
        _job("y"),
        _approval("gate"),
    ]
    links = [
        _link("gate", "x"),
        _link("gate", "y", "failure"),
        _link("x", "join", "always"),
        _link("y", "join", "always"),
        _link("join", "end"),
        _link("y", "end"),
    ]
    graph, errors = wg.check_graph(_graph(steps, links))
    assert errors == []
    assert wg.unordered_pairs(graph, ["x", "y"]) == []
    steps[1]["needs"] = "all"
    assert _codes(wg.check_graph(_graph(steps, links))[1]) == {("join", "unreachable"), ("end", "unreachable")}


def test_multiple_alternatives_cannot_satisfy_a_contradictory_join():
    # Each pair of these three requirements can hold, but not all three.
    graph = _graph(
        [_job("a"), _job("b"), _job("either"), _job("end", needs="all")],
        [
            _link("a", "either"),
            _link("b", "either"),
            _link("a", "end", "failure"),
            _link("b", "end", "failure"),
            _link("either", "end", "always"),
        ],
    )
    assert _codes(wg.check_graph(graph)[1]) == {("end", "unreachable")}


def _count_search_states(monkeypatch, limit):
    # Stop a regression during the search. Count visits including cache hits.
    states = 0

    def bounded_cache(**kwargs):
        def decorate(search):
            cached = lru_cache(**kwargs)(search)

            def counted(*args):
                nonlocal states
                states += 1
                assert states <= limit
                return cached(*args)

            return counted

        return decorate

    monkeypatch.setattr(wg, "lru_cache", bounded_cache)
    return lambda: states


@pytest.mark.parametrize("sources", [("F", "C"), ("C", "F"), ("F",)])
def test_independent_joins_do_not_multiply_the_gate_search(monkeypatch, sources):
    states = _count_search_states(monkeypatch, 2 * wg.MAX_STEPS)
    steps = [_approval("gate"), _job("S"), _job("F"), _job("C"), _job("K"), _job("end", needs="all")]
    links = [
        _link("gate", "S"),
        _link("gate", "F", "failure"),
        *(_link(source, "K", "always") for source in sources),
        _link("S", "end", "always"),
        _link("K", "end", "always"),
    ]
    for i in range(22):
        start, join = f"R{i}", f"J{i}"
        steps.extend([_job(start), _job(join)])
        links.extend([_link(start, join, "always"), _link("C", join, "always"), _link(join, "end", "always")])

    assert len(steps) == 50
    _, errors = wg.check_graph(_graph(steps, links))
    assert states() > 0
    if "C" in sources:
        assert errors == []
    else:
        assert _codes(errors) == {("end", "unreachable")}
        assert "'end'" in errors[0]["message"]


def test_crossed_gate_conditions_have_one_bounded_search(monkeypatch):
    states = _count_search_states(monkeypatch, 4096)
    steps = [_approval(f"gate{i}") for i in range(12)]
    links = []

    def join(*conditions):
        key = f"join{len(steps)}"
        steps.append(_job(key, needs="any"))
        links.extend(_link(f"gate{i}", key, on) for i, on in conditions)
        links.append(_link(key, "end", "always"))

    # For each of nine gates the first two joins can require success,
    # failure or neither. Later joins keep all 3**9 choices relevant.
    for i in range(9):
        for on in ("success", "failure"):
            join((i, on), (9, "success"), (10, "failure"))
    for i in range(11):
        join((i, "success"), ((i + 1) % 12, "failure"), ((i + 2) % 12, "success"))

    # Every result of the last three gates leaves one of these eight
    # joins without a firing link, so the final step can never run.
    for outcomes in product(("success", "failure"), repeat=3):
        join(*enumerate(outcomes, start=9))
    steps.append(_job("end", needs="all"))
    assert len(steps) == 50
    _, errors = wg.check_graph(_graph(steps, links))
    assert states() == 4096
    assert _codes(errors) == {("end", "too_complex")}
    assert "conditions are too complex" in errors[0]["message"]


def test_a_graph_where_no_step_can_start():
    _, errors = wg.check_graph(_graph([_job("a"), _job("b")], [_link("a", "b"), _link("b", "a")]))
    assert _codes(errors) == {("a", "cycle"), ("b", "cycle"), (None, "no_start")}


def test_too_many_steps_names_the_first_one_over_the_limit():
    steps = [_approval(f"s{i}") for i in range(wg.MAX_STEPS)]
    assert wg.check_graph(_graph(steps))[1] == []
    _, errors = wg.check_graph(_graph([*steps, _approval("one_more")]))
    assert _codes(errors) == {("one_more", "too_many_steps")}
    assert "at most 50 steps" in errors[0]["message"] and "'one_more'" in errors[0]["message"]


def test_too_many_links_and_too_large():
    steps = [_approval(f"s{i}") for i in range(21)]
    links = [_link(f"s{a}", f"s{b}") for a in range(21) for b in range(a + 1, 21)]
    assert len(links) == 210
    assert wg.check_graph(_graph(steps, links[: wg.MAX_LINKS]))[1] == []
    assert _codes(wg.check_graph(_graph(steps, links))[1]) == {(None, "too_many_links")}

    wide = {f"input_{n}": {"from": "input", "name": "a_workflow_input_with_a_long_name"} for n in range(60)}
    big = _graph([_job(f"s{i}", inputs=wide) for i in range(wg.MAX_STEPS)])
    _, errors = wg.check_graph(big, input_names={"a_workflow_input_with_a_long_name"})
    assert _codes(errors) == {(None, "too_large")}


def test_no_steps_and_wrong_shapes():
    assert _codes(wg.check_graph(None)[1]) == {(None, "graph")}
    assert _codes(wg.check_graph({"steps": "x"})[1]) == {(None, "graph")}
    assert _codes(wg.check_graph(_graph([]))[1]) == {(None, "no_steps")}
    assert _codes(wg.check_graph({"format": 2, "steps": [_job("a")]})[1]) == {(None, "format")}


def test_step_fields_are_checked_with_the_step_named():
    steps = [
        _job("a"),
        _job("a"),
        {"key": "9bad", "kind": "job", "saved_job_id": 1},
        {"key": "odd", "kind": "loop"},
        {"key": "nojob", "kind": "job"},
        _job("flag", partial_ok="yes"),
        _job("need", needs="first"),
        _approval("slow", timeout_minutes=10081),
        _approval("note", note="x" * 501),
        _approval("who", access_group_ids=["admins"]),
    ]
    _, errors = wg.check_graph(_graph(steps))
    assert _codes(errors) == {
        ("a", "key"),
        ("9bad", "key"),
        ("odd", "kind"),
        ("nojob", "saved_job_missing"),
        ("flag", "partial_ok"),
        ("need", "needs"),
        ("slow", "timeout_minutes"),
        ("note", "note"),
        ("who", "access_group_ids"),
    }


def test_links_are_checked():
    steps = [_job("a"), _job("b")]
    _, errors = wg.check_graph(_graph(steps, [_link("a", "ghost")]))
    assert _codes(errors) == {(None, "link")} and "'ghost'" in errors[0]["message"]
    _, errors = wg.check_graph(_graph(steps, [_link("a", "b", "maybe")]))
    assert _codes(errors) == {("b", "link")}
    _, errors = wg.check_graph(_graph(steps, [_link("a", "b"), _link("a", "b", "failure")]))
    assert _codes(errors) == {("b", "link")} and "only one link" in errors[0]["message"]


def test_a_value_comes_from_a_workflow_input_or_an_earlier_step():
    def check(binding, **kw):
        graph = _graph(
            [_job("a"), _job("b", inputs={"vlan": binding}), _job("side"), _approval("gate")],
            [_link("a", "b"), _link("gate", "b")],
        )
        return wg.check_graph(graph, **kw)[1]

    assert check({"from": "input", "name": "vlan_id"}, input_names={"vlan_id"}) == []
    assert check({"from": "step", "step": "a", "output": "hosts_failed"}) == []
    assert check({"from": "step", "step": "gate", "output": "status"}) == []
    for binding, part in (
        ({"from": "input", "name": "vlan_id"}, "does not have"),
        ({"from": "step", "step": "ghost", "output": "status"}, "does not exist"),
        ({"from": "step", "step": "side", "output": "status"}, "does not come before"),
        ({"from": "step", "step": "b", "output": "status"}, "does not come before"),
        ({"from": "step", "step": "a", "output": "uplink_count"}, "does not give"),
        ({"from": "step", "step": "gate", "output": "job_id"}, "does not give"),
        ({"from": "nowhere"}, "must come from"),
        ("120", "must come from"),
    ):
        errors = check(binding)
        assert _codes(errors) == {("b", "binding")}, binding
        assert part in errors[0]["message"] and "'b'" in errors[0]["message"]


def test_steps_that_can_run_at_the_same_time():
    graph, errors = wg.check_graph(
        _graph(
            [_job("a"), _job("left"), _job("right"), _job("end")],
            [_link("a", "left"), _link("a", "right"), _link("left", "end"), _link("right", "end")],
        )
    )
    assert errors == []
    assert wg.unordered_pairs(graph, ["a", "left", "right", "end"]) == [("left", "right")]


# ── Which step runs next (``evaluate``) ──────────────────────────────────────


def _fan(on: str) -> dict:
    return _graph([_job("source"), _job("target")], [_link("source", "target", on)])


@pytest.mark.parametrize(
    ("ended", "on", "target"),
    [
        ("success", "success", "start"),
        ("success", "failure", "skip"),
        ("success", "always", "start"),
        ("failed", "success", "skip"),
        ("failed", "failure", "start"),
        ("failed", "always", "start"),
        # A step that never ran has no result to follow: its links die, "always" too.
        ("skipped", "success", "skip"),
        ("skipped", "failure", "skip"),
        ("skipped", "always", "skip"),
    ],
)
def test_a_link_fires_or_dies_with_how_its_source_ended(ended, on, target):
    verdict = wg.evaluate(_fan(on), {"source": ended})
    assert verdict == {"start": ["target"] if target == "start" else [], "skip": ["target"] if target == "skip" else []}


def test_steps_without_an_incoming_link_start_together_and_nothing_else_does():
    graph = _graph([_job("a"), _job("b"), _job("c")], [_link("a", "c"), _link("b", "c")])
    assert wg.evaluate(graph, {}) == {"start": ["a", "b"], "skip": []}
    # A step that waits, runs or is held has not ended: its links stay open.
    assert wg.evaluate(graph, {"a": "queued", "b": "blocked"}) == {"start": ["a", "b"], "skip": []}


@pytest.mark.parametrize(
    ("needs", "left", "right", "runs"),
    [
        ("any", "failed", "failed", True),
        ("any", "failed", "success", True),
        ("any", "success", "success", False),
        ("all", "failed", "failed", True),
        ("all", "failed", "success", False),
        ("all", "success", "success", False),
    ],
)
def test_a_join_is_judged_only_when_every_source_has_ended(needs, left, right, runs):
    graph = _graph(
        [_job("left"), _job("right"), _job("join", needs=needs)],
        [_link("left", "join", "failure"), _link("right", "join", "failure")],
    )
    # One source still runs: the join neither starts nor is skipped, whatever the other did.
    assert wg.evaluate(graph, {"left": left}) == {"start": ["right"], "skip": []}
    assert wg.evaluate(graph, {"right": right}) == {"start": ["left"], "skip": []}
    verdict = wg.evaluate(graph, {"left": left, "right": right})
    assert verdict == ({"start": ["join"], "skip": []} if runs else {"start": [], "skip": ["join"]})


def test_the_answer_does_not_depend_on_which_step_ended_first():
    graph = _graph(
        [_job("left"), _job("right"), _job("join"), _job("after")],
        [_link("left", "join"), _link("right", "join", "failure"), _link("join", "after", "always")],
    )
    results = {"left": "failed", "right": "success"}
    forward = wg.evaluate(graph, results)
    backward = wg.evaluate(graph, dict(reversed(list(results.items()))))
    # Both links died, so the join is skipped, and the skip spreads through its "always" link.
    assert forward == backward == {"start": [], "skip": ["join", "after"]}


@pytest.mark.parametrize(
    ("results", "start", "skip"),
    [
        ({}, ["pre_check"], []),
        ({"pre_check": "success"}, ["change"], []),
        ({"pre_check": "failed"}, [], ["change", "post_check", "rollback"]),
        ({"pre_check": "success", "change": "success"}, ["post_check"], []),
        # The change failed: the post-check is skipped and the rollback runs on the link from the change.
        ({"pre_check": "success", "change": "failed"}, ["rollback"], ["post_check"]),
        ({"pre_check": "success", "change": "success", "post_check": "success"}, [], ["rollback"]),
        ({"pre_check": "success", "change": "success", "post_check": "failed"}, ["rollback"], []),
        # Held at the change (a restart): nothing starts, and nothing is skipped.
        ({"pre_check": "success", "change": "interrupted"}, ["change"], []),
    ],
)
def test_the_design_example_runs_as_its_table_says(results, start, skip):
    graph, errors = wg.check_graph(EXAMPLE, input_names={"vlan_id"})
    assert errors == []
    assert wg.evaluate(graph, results) == {"start": start, "skip": skip}


def test_a_step_reads_an_output_its_source_steps_task_declares():
    def check(output, **kw):
        graph = _graph(
            [_job("a"), _job("b", inputs={"vlan": {"from": "step", "step": "a", "output": output}}), _approval("gate")],
            [_link("a", "b"), _link("gate", "b")],
        )
        return wg.check_graph(graph, **kw)[1]

    assert check("new_vlan", task_outputs={"a": {"new_vlan": "integer"}}) == []
    # Declared by another step's task, or by none: not given.
    for declared in ({"b": {"new_vlan": "integer"}}, {"a": {}}, {}, None):
        errors = check("new_vlan", task_outputs=declared)
        assert _codes(errors) == {("b", "binding")} and "does not give" in errors[0]["message"]


@pytest.mark.parametrize("name", ["ok", "failed"])
def test_a_step_may_run_only_on_the_devices_an_earlier_job_step_finished_or_failed_on(name):
    def check(devices, links=None):
        graph = _graph(
            [_job("a"), _job("b", devices=devices), _job("side"), _approval("gate")],
            links if links is not None else [_link("a", "b", "always"), _link("gate", "b")],
        )
        return wg.check_graph(graph)

    graph, errors = check({"step": "a", "list": name, "extra": 1})
    assert errors == []
    # Canonical: nothing but the step and the list is kept.
    assert graph["steps"][1]["devices"] == {"step": "a", "list": name}
    assert "devices" not in graph["steps"][0]
    for devices, part in (
        ({"step": "a", "list": "skipped"}, "ok or failed"),
        ({"step": "a"}, "ok or failed"),
        ("a", "ok or failed"),
        ({"step": "ghost", "list": name}, "not a job step"),
        ({"step": "gate", "list": name}, "not a job step"),
        ({"step": "side", "list": name}, "does not come before"),
        ({"step": "b", "list": name}, "does not come before"),
    ):
        errors = check(devices)[1]
        assert _codes(errors) == {("b", "devices")}, devices
        assert part in errors[0]["message"]


@pytest.mark.parametrize("output", ["devices_ok", "devices_failed"])
def test_a_list_of_devices_is_never_a_value_for_a_task_input(output):
    graph = _graph(
        [_job("a"), _job("b", inputs={"note": {"from": "step", "step": "a", "output": output}})], [_link("a", "b")]
    )
    # Not even when a task claims the name as an output of its own.
    for declared in (None, {"a": {output: "string"}}):
        errors = wg.check_graph(graph, task_outputs=declared)[1]
        assert _codes(errors) == {("b", "binding")} and "list of devices" in errors[0]["message"]
