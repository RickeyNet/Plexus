"""Fire-and-forget tasks (``netcontrol.task_supervision.supervise_task``)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest
from netcontrol import task_supervision
from netcontrol.routes import shared

ROOT = Path(__file__).resolve().parent.parent


class _Log:
    def __init__(self) -> None:
        self.errors: list[tuple] = []

    def error(self, *args, **kwargs) -> None:
        self.errors.append((args, kwargs))


@pytest.fixture
def log(monkeypatch) -> _Log:
    stub = _Log()
    monkeypatch.setattr(task_supervision, "LOGGER", stub)
    return stub


def test_route_modules_get_the_same_helper():
    assert shared.supervise_task is task_supervision.supervise_task


async def test_task_is_held_until_done_and_returned(log):
    release = asyncio.Event()

    async def work() -> str:
        await release.wait()
        return "done"

    task = asyncio.create_task(work())
    assert task_supervision.supervise_task(task, "test work") is task
    assert task in task_supervision._supervised_tasks

    release.set()
    assert await task == "done"
    await asyncio.sleep(0)
    assert task not in task_supervision._supervised_tasks
    assert log.errors == []


async def test_an_escaping_exception_is_logged_with_the_label(log):
    async def work() -> None:
        raise RuntimeError("boom")

    task = task_supervision.supervise_task(asyncio.create_task(work()), "test crash")
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)

    assert len(log.errors) == 1
    args, kwargs = log.errors[0]
    assert args[1] == "test crash"
    assert isinstance(kwargs["exc_info"], RuntimeError)
    assert task not in task_supervision._supervised_tasks


async def test_a_cancelled_task_is_not_logged(log):
    task = task_supervision.supervise_task(asyncio.create_task(asyncio.sleep(60)), "test cancel")
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)

    assert log.errors == []
    assert task not in task_supervision._supervised_tasks


async def test_a_group_holds_the_reference_instead(log):
    group: set[asyncio.Future] = set()
    release = asyncio.Event()

    task = task_supervision.supervise_task(asyncio.create_task(release.wait()), "test group", group=group)
    assert task in group
    assert task not in task_supervision._supervised_tasks

    release.set()
    await task
    await asyncio.sleep(0)
    assert group == set()


# ── No unsupervised fire-and-forget task ─────────────────────────────────────

# Bare calls that may stay, as "path:line" with the reason. Empty: every task
# started and not kept goes through supervise_task.
_ALLOWED_BARE_CALLS: dict[str, str] = {}


def _task_group_names(tree: ast.AST) -> set[str]:
    """Names bound by ``async with ... as name``: a TaskGroup holds its own
    tasks, so ``name.create_task(...)`` as a statement is fine."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncWith):
            for item in node.items:
                if isinstance(item.optional_vars, ast.Name):
                    names.add(item.optional_vars.id)
    return names


def _is_bare_spawn(node: ast.AST, task_groups: set[str]) -> bool:
    if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)):
        return False
    func = node.value.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "ensure_future":
        return isinstance(func.value, ast.Name) and func.value.id == "asyncio"
    if func.attr == "create_task":
        return not (isinstance(func.value, ast.Name) and func.value.id in task_groups)
    return False


def test_no_bare_create_task_or_ensure_future():
    """A task started as a bare statement has no strong reference and its
    exception is never logged: wrap it in ``supervise_task``."""
    found = []
    for folder in ("netcontrol", "routes", "templates"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            if "node_modules" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            groups = _task_group_names(tree)
            for node in ast.walk(tree):
                if _is_bare_spawn(node, groups):
                    where = f"{path.relative_to(ROOT).as_posix()}:{node.lineno}"
                    if where not in _ALLOWED_BARE_CALLS:
                        found.append(where)
    assert found == []


def test_the_guard_sees_each_bare_form():
    source = (
        "async def f(loop):\n"
        "    asyncio.create_task(g())\n"
        "    asyncio.ensure_future(g())\n"
        "    loop.create_task(g())\n"
        "    asyncio.get_running_loop().create_task(g())\n"
        "    kept = asyncio.create_task(g())\n"
        "    supervise_task(asyncio.create_task(g()), 'g')\n"
        "    async with asyncio.TaskGroup() as tg:\n"
        "        tg.create_task(g())\n"
    )
    tree = ast.parse(source)
    groups = _task_group_names(tree)
    lines = sorted(node.lineno for node in ast.walk(tree) if _is_bare_spawn(node, groups))
    assert lines == [2, 3, 4, 5]
