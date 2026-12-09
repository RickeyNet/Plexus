"""Targeted verification: explain candidates and report skipped planned checks."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest


@pytest.fixture
def verify(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import verify

    return verify


def test_selects_explicit_and_heuristic_test_candidates(verify, tmp_path, monkeypatch):
    tests = {
        # End-to-end coverage reaches the route via HTTP, not a Python import.
        "tests/test_flow.py": 'api.get("/api/sample/overview")',
        "tests/test_enrichment.py": "from netcontrol.routes import sample",
        "tests/test_example.py": "# no imports",
    }
    route = "netcontrol/routes/sample.py"
    for path, text in tests.items():
        file = tmp_path / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(text, encoding="utf-8")
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "git_tests", lambda: sorted(tests))
    monkeypatch.setattr(
        verify, "explicit_backend_tests", lambda path: {"tests/test_flow.py"} if path == route else set()
    )
    selected, notes = verify.select_tests([route, "netcontrol/example.py"])
    assert selected == sorted(tests)
    assert f"tests/test_flow.py  <- {route} (explicit feature lookup)" in notes
    assert f"tests/test_enrichment.py  <- {route} (module reference)" in notes
    assert "tests/test_example.py  <- netcontrol/example.py (filename)" in notes


@pytest.mark.parametrize(("strict", "expected"), [(False, 0), (True, 1)])
def test_skipped_steps_report_incomplete(verify, strict, expected, capsys):
    assert verify.summarize([("ruff", "PASS", 0.1), ("pytest", "SKIP", 0.0)], strict=strict) == expected
    output = capsys.readouterr().out
    assert "INCOMPLETE: not run: pytest" in output
    assert "passed" not in output


def test_missing_postgres_is_a_planned_skip(verify, monkeypatch):
    monkeypatch.delenv("PLEXUS_TEST_PG_URL", raising=False)
    monkeypatch.setattr(verify, "select_tests", lambda paths: (["tests/test_verify.py"], []))
    plan, _ = verify.build_plan([], argparse.Namespace(full=False))
    assert any(
        name == "pytest" and isinstance(step, str) and "PLEXUS_TEST_PG_URL" in step for name, step, _ in plan.steps
    )
