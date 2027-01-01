#!/usr/bin/env python3
"""Check that a change is done: run the CI steps that cover only the files it touched.

Changed files are what ``git status`` lists (modified, added, renamed, untracked;
deleted files are skipped), plus ``git diff <base>`` with ``--base``, or only
the paths given on the command line. For them it runs, with CI's commands:

- Python: ``ruff check`` and ``ruff format --check`` on the changed files (never
  a directory), ``mypy netcontrol templates`` when backend code changed (CI's
  exact command; with a warm ``.mypy_cache`` it takes seconds, and mypy follows
  imports, so a per-file run would not be cheaper or match CI), and ``pytest``
  on the test files that cover the change (see ``select_tests``);
- frontend: ``npm run lint``, ``npm run typecheck`` and ``vitest related --run``
  on the changed sources (``npm test`` when ``package.json``, the lock or a
  Vite/TS config changed; ``--full`` adds ``npm run build``), with a warning
  when ``node_modules`` no longer matches ``package-lock.json``;
- always: the wiki check, ``tools/build_agent_index.py`` (it rewrites
  ``agent-index/generated/``, which Git does not track, so a missing or old copy
  is made right; CI builds it too), and ``tools/check_rules.py`` when it exists.

Before the plan it lists, for information only, each hand-written doc line
(agent-index guides, ``CLAUDE.md`` files, skills, ``AGENTS.md``) whose
backticked path names a changed file, so the agent checks that line is still true.
Changed Markdown files are left out: a doc naming another doc is a link, and the
``doc-name`` rule already checks that it resolves.

Every step runs even after a failure. Exit 1 for failures, or with ``--strict``
for failures or skipped planned steps. This is a targeted plan, not all of CI.

Usage:
    python tools/verify.py                  # verify the working tree changes
    python tools/verify.py --list           # print the plan only
    python tools/verify.py --base origin/main
    python tools/verify.py netcontrol/routes/jobs.py tests/test_jobs.py
    npm run verify -- --list              # from netcontrol/static/frontend
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from agent_index_features import explicit_backend_tests

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = "netcontrol/static/frontend/"
FRONTEND_DIRS = (FRONTEND, "netcontrol/static/css/")
MYPY_DIRS = ("netcontrol/", "templates/", "routes/")
# A module imported by more test files than this (``routes.database``,
# ``netcontrol.app``) is cross-cutting: its tests are the full suite, CI's job.
MAX_TESTS_PER_MODULE = 25
DOC_TESTS = ["tests/test_build_wiki.py", "tests/test_help_docs.py", "tests/test_aws_services.py"]
CONFTEST = "tests/conftest.py"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def changed_files(base: str | None) -> list[str]:
    files: set[str] = set()
    entries = git("status", "--porcelain=v1", "-z", "--untracked-files=all").split("\0")
    skip_next = False
    for entry in entries:
        if skip_next or not entry:
            skip_next = False
            continue
        status, path = entry[:2], entry[3:]
        skip_next = "R" in status or "C" in status  # the next field is the old name
        if "D" not in status:
            files.add(path)
    if base:
        files.update(git("diff", "--name-only", "--diff-filter=d", base).splitlines())
    return sorted(f for f in files if (ROOT / f).is_file())


def repo_path(arg: str) -> str:
    path = Path(arg).resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else arg.replace("\\", "/")


def tool(name: str) -> str | None:
    """A console script from the active interpreter, the repo venv, or PATH."""
    dirs = [Path(sys.executable).parent]
    dirs += [ROOT / v / s for v in (".venv", "venv") for s in ("Scripts", "bin")]
    for d in dirs:
        for candidate in (d / f"{name}.exe", d / name):
            if candidate.is_file():
                return str(candidate)
    return shutil.which(name)


# ── Test selection ─────────────────────────────────────────────────────────


def module_patterns(path: str) -> list[re.Pattern[str]]:
    """Regexes that find a test importing or patching the module at ``path``."""
    dotted = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    if path.startswith("tests/"):  # a helper module, imported by its bare name
        name = re.escape(dotted.removeprefix("tests."))
        return [re.compile(rf"^\s*(?:from|import)\s+{name}\b", re.MULTILINE)]
    parent, _, leaf = dotted.rpartition(".")
    pats = [re.compile(rf"\b{re.escape(dotted)}\b")]
    if parent:
        pats.append(re.compile(rf"from\s+{re.escape(parent)}\s+import\s+(?:\([^)]*|[^\n]*)\b{re.escape(leaf)}\b"))
    return pats


def select_tests(changed: list[str]) -> tuple[list[str], list[str]]:
    """(test files to run, notes on how they were chosen)."""
    tests = {p: (ROOT / p).read_text(encoding="utf-8", errors="replace") for p in git_tests()}
    chosen: dict[str, str] = {}
    notes: list[str] = []
    for path in changed:
        if path == CONFTEST:
            notes.append(f"{path}: changes every test; the full suite is CI's job")
        elif path in tests:
            chosen[path] = "changed test"
        elif path.endswith(".py") and not path.startswith(FRONTEND):
            explicit = explicit_backend_tests(path)
            for test in sorted(explicit):
                if test in tests:
                    chosen.setdefault(test, f"{path} (explicit feature lookup)")
                else:
                    notes.append(f"{path}: explicit test is missing: {test} (update the feature lookup)")
            patterns = module_patterns(path)
            hits = [t for t, text in tests.items() if any(p.search(text) for p in patterns)]
            cross_cutting = len(hits) > MAX_TESTS_PER_MODULE
            if cross_cutting:
                notes.append(f"{path}: referenced by {len(hits)} test files (cross-cutting, CI runs them all)")
                hits = []
            for test in hits:
                chosen.setdefault(test, f"{path} (module reference)")
            stem = Path(path).stem
            # routes/db modules are reached through the routes.database facade,
            # so their tests rarely import them: match on the name as well.
            named = []
            if (not hits or path.startswith("routes/db/")) and stem not in ("__init__", "app"):
                named = [t for t in tests if stem in Path(t).stem]
                for test in named:
                    chosen.setdefault(test, f"{path} (filename)")
            if not (hits or named or explicit or cross_cutting):
                notes.append(f"{path}: no test references it or is named after it")
        elif not path.startswith(FRONTEND):
            if path.endswith(".md") and (path.startswith("docs/") or "/" not in path):
                for t in DOC_TESTS:
                    chosen.setdefault(t, "docs")
            # Tests that name the file: by its last two path parts
            # (``css/style.css``), or its quoted name for a top-level file.
            tail = "/".join(path.split("/")[-2:])
            ref = re.compile(rf"(?<![\w.-]){re.escape(tail)}\b" if "/" in tail else rf"[\"']{re.escape(tail)}[\"']")
            for t, text in tests.items():
                if ref.search(text):
                    chosen.setdefault(t, f"{path} (path reference)")
    selected = sorted(chosen)
    notes += [f"{t}  <- {chosen[t]}" for t in selected]
    return selected, notes


def git_tests() -> list[str]:
    out = git("ls-files", "--cached", "--others", "--exclude-standard", "--", "tests/*.py")
    return sorted(p for p in out.splitlines() if (ROOT / p).is_file() and Path(p).name.startswith("test_"))


# ── Frontend ───────────────────────────────────────────────────────────────


def node_modules_warning() -> str | None:
    """Why ``node_modules`` does not match ``package-lock.json``, or None."""
    fe = ROOT / FRONTEND
    hidden = fe / "node_modules" / ".package-lock.json"
    if not hidden.is_file():
        return "node_modules is missing"
    want = json.loads((fe / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    have = json.loads(hidden.read_text(encoding="utf-8"))["packages"]
    stale = [k for k, v in have.items() if k in want and want[k].get("version") != v.get("version")]
    missing = [
        k
        for k, v in want.items()
        if k.startswith("node_modules/") and k not in have and not (v.get("optional") or v.get("devOptional"))
    ]
    if stale or missing:
        sample = ", ".join(k.removeprefix("node_modules/") for k in (stale + missing)[:3])
        return f"node_modules differs from package-lock.json ({len(stale)} changed, {len(missing)} missing: {sample})"
    return None


# ── Runner ─────────────────────────────────────────────────────────────────


class Plan:
    def __init__(self) -> None:
        self.steps: list[tuple[str, list[str] | str, Path]] = []  # (name, argv or skip reason, cwd)

    def add(self, name: str, argv: list[str | None] | str, cwd: Path = ROOT) -> None:
        if isinstance(argv, str):
            self.steps.append((name, argv, cwd))
        elif argv[0] is None:
            self.steps.append((name, f"SKIPPED: {name.split()[0]} not found (requirements-dev.txt / Node)", cwd))
        else:
            self.steps.append((name, [str(a) for a in argv], cwd))


def build_plan(changed: list[str], args: argparse.Namespace) -> tuple[Plan, list[str]]:
    plan, info = Plan(), []
    py = [p for p in changed if p.endswith(".py") and not p.startswith(FRONTEND)]
    if py:
        plan.add("ruff check", [tool("ruff"), "check", "--force-exclude", *py])
        plan.add("ruff format --check", [tool("ruff"), "format", "--check", "--force-exclude", *py])
    if any(p.startswith(MYPY_DIRS) for p in py):
        plan.add("mypy netcontrol templates", [tool("mypy"), "netcontrol", "templates"])
    tests, notes = select_tests(changed)
    info += notes
    if tests:
        if not os.environ.get("PLEXUS_TEST_PG_URL"):
            plan.add("pytest", "SKIPPED: set PLEXUS_TEST_PG_URL (a Postgres database ending in _test)")
        else:
            plan.add("pytest", [tool("pytest"), *tests])
    fe = [p for p in changed if p.startswith(FRONTEND_DIRS)]
    if fe:
        fe_dir = ROOT / FRONTEND
        npm, npx = shutil.which("npm"), shutil.which("npx")
        warning = node_modules_warning()
        if warning:
            info.append(f"WARNING: {warning}. Run `npm ci` in {FRONTEND}")
        plan.add("npm run lint", [npm, "run", "lint"], fe_dir)
        plan.add("npm run typecheck", [npm, "run", "typecheck"], fe_dir)
        src = [p.removeprefix(FRONTEND) for p in fe if re.search(r"^" + FRONTEND + r"src/.*\.(ts|tsx)$", p)]
        # A change to what every test runs on (packages, Vite/TS config) runs them all.
        if any(re.fullmatch(FRONTEND + r"(package(-lock)?\.json|vite[\w.]*\.ts|tsconfig[\w.]*\.json)", p) for p in fe):
            plan.add("npm test", [npm, "test"], fe_dir)
        elif src:
            plan.add("vitest related", [npx, "vitest", "related", "--run", *src], fe_dir)
        if args.full:
            plan.add("npm run build", [npm, "run", "build"], fe_dir)
    plan.add("wiki check", [sys.executable, "tools/build_wiki.py", "--check"])
    if (ROOT / "tools" / "device_definitions_guide.py").is_file():
        plan.add("device definitions guide", [sys.executable, "tools/device_definitions_guide.py", "--check"])
    # Git does not track the folder: build this checkout's copy, before check_rules,
    # which checks the docs' links into it.
    plan.add("agent index rebuild", [sys.executable, "tools/build_agent_index.py"])
    if (ROOT / "tools" / "check_rules.py").is_file():
        plan.add("check_rules", [sys.executable, "tools/check_rules.py"])
    return plan, info


# ── Docs ───────────────────────────────────────────────────────────────────


def docs_naming(changed: list[str]) -> list[str]:
    """``doc:line: token`` for each hand-written doc line whose backticked path names a changed file.

    Uses the doc list and the backtick tokenizer of ``tools/check_rules.py``
    (the ``doc-name`` rule), so both read the docs the same way.
    """
    sys.path.insert(0, str(ROOT / "tools"))
    from check_rules import backtick_tokens, doc_files, token_targets

    files = git("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    # A doc naming a doc is a link, checked by ``doc-name``.
    changed = [p for p in changed if not p.endswith(".md")]
    out: list[str] = []
    for doc in doc_files(p for p in files if (ROOT / p).is_file()):
        text = (ROOT / doc).read_text(encoding="utf-8", errors="replace")
        for token in backtick_tokens(text):
            targets = token_targets(doc, token.text)
            named = [p for p in changed if p != doc and any(fnmatch.fnmatchcase(p, t) for t in targets)]
            if named and not token.struck:
                out.append(f"{doc}:{token.line}: `{token.text}`" + (f" ({named[0]})" if named[0] != token.text else ""))
    return out


def show(argv: list[str]) -> str:
    return " ".join(Path(argv[0]).stem if i == 0 else a for i, a in enumerate(argv))


def summarize(results: list[tuple[str, str, float]], *, strict: bool) -> int:
    print("\nSummary")
    width = max((len(n) for n, _, _ in results), default=0)
    for name, status, secs in results:
        print(f"  {name:<{width}}  {status:<9} {secs:6.1f}s")
    failed = [n for n, s, _ in results if s.startswith("FAIL")]
    skipped = [n for n, s, _ in results if s == "SKIP"]
    if failed:
        print(f"\nFAILED: {', '.join(failed)}")
    if skipped:
        print(f"\nINCOMPLETE: not run: {', '.join(skipped)}" + (" (--strict)" if strict else ""))
    if not failed and not skipped:
        print("\nAll planned steps passed")
    return 1 if failed or (strict and skipped) else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("paths", nargs="*", help="verify only these files (default: git status)")
    parser.add_argument("--base", help="also include files changed since this git ref")
    parser.add_argument("--list", action="store_true", help="print the plan without running it")
    parser.add_argument("--full", action="store_true", help="also run npm run build")
    parser.add_argument("--strict", action="store_true", help="fail if a planned step was skipped")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]  # keep order with child output
    # Paths are taken from the current directory (``npm run verify -- src/x.tsx`` works too).
    changed = sorted(repo_path(p) for p in args.paths) if args.paths else changed_files(args.base)
    print(f"{len(changed)} changed file(s)")
    for p in changed:
        print(f"  {p}")
    named = docs_naming(changed)
    print("\nDocs that name the changed files (check they are still true; informational):")
    for line in named or ["none"]:
        print(f"  {line}")
    plan, info = build_plan(changed, args)
    if info:
        print("\nTest selection and notes:")
        for line in info:
            print(f"  {line}")
    results: list[tuple[str, str, float]] = []
    for name, argv, cwd in plan.steps:
        print(f"\n=== {name} ===")
        if isinstance(argv, str):
            print(argv)
            results.append((name, "SKIP", 0.0))
            continue
        where = "" if cwd == ROOT else f"  (in {cwd.relative_to(ROOT).as_posix()})"
        print(f"$ {show(argv)}{where}")
        if args.list:
            continue
        start = time.monotonic()
        code = subprocess.run(argv, cwd=cwd).returncode
        status = "PASS" if code == 0 else f"FAIL ({code})"
        print(f"--- {name}: {status}")
        results.append((name, status, time.monotonic() - start))
    if args.list:
        return 0
    return summarize(results, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
