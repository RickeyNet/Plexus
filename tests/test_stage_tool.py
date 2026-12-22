"""tools/stage.py: batch staging on throwaway git repos (never the real one).

No database: runs DB-free with ``pytest --noconftest tests/test_stage_tool.py``.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("stage_tool", REPO_ROOT / "tools" / "stage.py")
assert _spec is not None and _spec.loader is not None
stage = importlib.util.module_from_spec(_spec)
sys.modules["stage_tool"] = stage
_spec.loader.exec_module(stage)


def git(root: Path, *args: str, input: bytes | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=root, input=input, capture_output=True, env=stage.ENV)
    assert proc.returncode == 0, proc.stderr.decode()
    return proc.stdout.decode("utf-8", "replace")


def indexed(root: Path, path: str) -> bytes:
    return subprocess.run(["git", "show", f":{path}"], cwd=root, capture_output=True, env=stage.ENV).stdout


def staged_names(root: Path) -> list[str]:
    return sorted(git(root, "diff", "--cached", "--name-only").split())


def write(root: Path, path: str, text: str, crlf: bool = False) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    data = text.replace("\n", "\r\n") if crlf else text
    file.write_bytes(data.encode("utf-8"))


def make_repo(tmp_path: Path, files: dict[str, str], autocrlf: str = "false", crlf: bool = False) -> Path:
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    git(root, "init", "-q")
    for key, value in (
        ("user.name", "Test"),
        ("user.email", "test@example.com"),
        ("core.autocrlf", autocrlf),
        ("commit.gpgsign", "false"),
    ):
        git(root, "config", key, value)
    for path, text in files.items():
        write(root, path, text, crlf)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def tool(root: Path, *args: str) -> int:
    cmd, *rest = args
    return stage.main([cmd, "--repo", str(root), "--lock-timeout", "1", *rest])


def numbered(n: int) -> str:
    # Many identical "value = 0" lines: a hunk placed by line number alone,
    # without its context, lands in the wrong block (the --unidiff-zero bug).
    return "".join(f"def block_{i}():\n    value = 0\n    return value\n\n\n" for i in range(n))


# ── add-hunks ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("autocrlf", "crlf"), [("false", False), ("true", True)])
def test_later_hunk_lands_in_its_place_when_an_earlier_hunk_stays_unstaged(tmp_path, autocrlf, crlf):
    base = numbered(12)
    root = make_repo(tmp_path, {"app.py": base}, autocrlf, crlf)
    # Hunk 1 adds lines near the top (shifts everything below); hunk 2 edits block 9.
    work = base.replace("def block_1():\n", "def block_1():\n    extra = 1\n    extra = 2\n    extra = 3\n", 1)
    work = work.replace("def block_9():\n    value = 0", "def block_9():\n    value = 9", 1)
    write(root, "app.py", work, crlf)

    assert tool(root, "add-hunks", "app.py", "--hunks", "2") == 0

    expected = base.replace("def block_9():\n    value = 0", "def block_9():\n    value = 9", 1)
    assert indexed(root, "app.py").decode() == expected
    assert (root / "app.py").read_bytes() == work.replace("\n", "\r\n" if crlf else "\n").encode()


def test_match_and_exclude_pick_hunks(tmp_path):
    base = numbered(12)
    root = make_repo(tmp_path, {"app.py": base})
    work = base.replace("def block_1():\n    value = 0", "def block_1():\n    value = 'first'", 1)
    work = work.replace("def block_9():\n    value = 0", "def block_9():\n    value = 'second'", 1)
    write(root, "app.py", work)

    assert tool(root, "add-hunks", "app.py", "--exclude", "first") == 0
    assert "'second'" in indexed(root, "app.py").decode()
    assert "'first'" not in indexed(root, "app.py").decode()
    assert tool(root, "add-hunks", "app.py", "--match", "first") == 0
    assert indexed(root, "app.py").decode() == work


def test_blob_fallback_when_git_apply_refuses(tmp_path, monkeypatch, capsys):
    base = numbered(12) + "tail = 1"  # no newline at end of file
    root = make_repo(tmp_path, {"app.py": base})
    work = base.replace("def block_2():\n    value = 0", "def block_2():\n    value = 2", 1)
    work = work.replace("def block_7():\n", "def block_7():\n    added = True\n", 1).replace("tail = 1", "tail = 2")
    write(root, "app.py", work)

    real_run = stage.Repo.run

    def refuse_apply(self, *args, **kwargs):
        if args and args[0] == "apply":
            return subprocess.CompletedProcess(args, 1, b"", b"error: patch does not apply")
        return real_run(self, *args, **kwargs)

    monkeypatch.setattr(stage.Repo, "run", refuse_apply)
    assert tool(root, "add-hunks", "app.py", "--hunks", "2,3") == 0
    assert "building the blob" in capsys.readouterr().out

    expected = base.replace("def block_7():\n", "def block_7():\n    added = True\n", 1).replace("tail = 1", "tail = 2")
    assert indexed(root, "app.py").decode() == expected


def test_forced_blob_matches_git_apply(tmp_path):
    base = numbered(10)
    work = base.replace("def block_3():\n    value = 0", "def block_3():\n    value = 3", 1)
    work = work.replace("def block_8():\n    value = 0", "def block_8():\n    value = 8", 1)
    results = []
    for blob in (False, True):
        root = make_repo(tmp_path / str(blob), {"app.py": base})
        write(root, "app.py", work)
        assert tool(root, "add-hunks", "app.py", "--hunks", "2", *(["--blob"] if blob else [])) == 0
        results.append(indexed(root, "app.py"))
    assert results[0] == results[1]
    assert b"value = 8" in results[0] and b"value = 3" not in results[0]


def test_hunks_lists_and_rejects_untracked(tmp_path, capsys):
    root = make_repo(tmp_path, {"app.py": numbered(10)})
    write(root, "app.py", numbered(10).replace("value = 0", "value = 5", 1))
    write(root, "new.py", "x = 1\n")
    assert tool(root, "hunks", "app.py") == 0
    out = capsys.readouterr().out
    assert "[1] @@ -1," in out and "+    value = 5" in out
    assert tool(root, "add-hunks", "new.py", "--hunks", "1") == 1
    assert "untracked" in capsys.readouterr().err


# ── CHANGELOG.md ───────────────────────────────────────────────────────────

CHANGELOG_BASE = "# Changelog\n\n## Unreleased\n\n- Old entry.\n\n## 1.0.0\n\n- First release.\n"


@pytest.mark.parametrize(("autocrlf", "crlf"), [("false", False), ("true", True)])
def test_changelog_keeps_only_chosen_bullets_in_working_order(tmp_path, autocrlf, crlf, capsys):
    root = make_repo(tmp_path, {"CHANGELOG.md": CHANGELOG_BASE}, autocrlf, crlf)
    work = CHANGELOG_BASE.replace(
        "- Old entry.\n",
        "- Alpha: one.\n- Beta: two.\n  More about beta.\n- Gamma: three.\n- Old entry.\n",
    )
    write(root, "CHANGELOG.md", work, crlf)

    assert tool(root, "changelog", "--list") == 0
    listing = capsys.readouterr().out
    assert "1. - Alpha: one." in listing and "3. - Gamma: three." in listing

    assert tool(root, "changelog", "--keep", "Gamma", "- Beta") == 0
    staged = indexed(root, "CHANGELOG.md")
    assert b"\r" not in staged
    assert staged.decode() == CHANGELOG_BASE.replace(
        "- Old entry.\n", "- Beta: two.\n  More about beta.\n- Gamma: three.\n- Old entry.\n"
    )
    # Alpha is still new against the index; numbers restart from it.
    assert tool(root, "changelog", "--keep", "1") == 0
    assert indexed(root, "CHANGELOG.md").decode() == work


def test_changelog_keep_that_matches_nothing_fails(tmp_path, capsys):
    root = make_repo(tmp_path, {"CHANGELOG.md": CHANGELOG_BASE})
    write(root, "CHANGELOG.md", CHANGELOG_BASE.replace("- Old entry.\n", "- New.\n- Old entry.\n"))
    assert tool(root, "changelog", "--keep", "Nothing") == 1
    assert "no new bullet matches" in capsys.readouterr().err
    assert staged_names(root) == []


# ── index-sync ─────────────────────────────────────────────────────────────

# A stand-in for tools/build_agent_index.py: one map per source file, holding
# that file's first line, from the files git lists in the tree it runs in.
FAKE_BUILDER = textwrap.dedent(
    '''
    """Fake index builder."""
    import subprocess, sys
    from pathlib import Path

    ROOT = Path(__file__).resolve().parent.parent
    OUT = ROOT / "agent-index" / "generated"
    files = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "src"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    want = {}
    for f in files:
        if (ROOT / f).is_file():
            want[Path(f).stem + ".md"] = (ROOT / f).read_text().splitlines()[0] + "\\n"
    have = {p.name: p.read_text() for p in OUT.glob("*.md")} if OUT.is_dir() else {}
    if "--check" in sys.argv:
        sys.exit(0 if want == have else 1)
    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.glob("*.md"):
        if p.name not in want:
            p.unlink()
    for name, body in want.items():
        (OUT / name).write_bytes(body.encode())
    '''
).lstrip()


def test_index_sync_builds_from_the_staged_tree_and_stages_only_differences(tmp_path, capsys):
    root = make_repo(
        tmp_path,
        {
            "tools/build_agent_index.py": FAKE_BUILDER,
            "src/a.py": "# a v1\n",
            "src/b.py": "# b v1\n",
            "src/gone.py": "# gone\n",
            "agent-index/generated/a.md": "# a v1\n",
            "agent-index/generated/b.md": "# b v1\n",
            "agent-index/generated/gone.md": "# gone\n",
        },
    )
    write(root, "src/a.py", "# a v2 staged\n")
    git(root, "add", "src/a.py")
    git(root, "rm", "-q", "src/gone.py")
    write(root, "src/a.py", "# a v3 working only\n")  # unstaged edit on top
    write(root, "src/b.py", "# b v2 working only\n")
    write(root, "src/c.py", "# c untracked\n")
    before = (root / "agent-index/generated/a.md").read_bytes()

    assert tool(root, "index-sync") == 0
    out = capsys.readouterr().out
    assert "staged 1 changed and 1 removed" in out

    assert indexed(root, "agent-index/generated/a.md") == b"# a v2 staged\n"
    assert indexed(root, "agent-index/generated/b.md") == b"# b v1\n"
    assert staged_names(root) == [
        "agent-index/generated/a.md",
        "agent-index/generated/gone.md",
        "src/a.py",
        "src/gone.py",
    ]
    assert git(root, "ls-files", "agent-index/generated/c.md") == ""
    assert (root / "agent-index/generated/a.md").read_bytes() == before  # working tree untouched

    assert tool(root, "index-sync") == 0
    assert "already matches" in capsys.readouterr().out


def test_index_sync_without_builder_is_a_no_op(tmp_path, capsys):
    root = make_repo(tmp_path, {"a.txt": "a\n"})
    assert tool(root, "index-sync") == 0
    assert "nothing to rebuild" in capsys.readouterr().out


# ── verify ─────────────────────────────────────────────────────────────────


def test_verify_catches_a_staged_syntax_error_not_the_working_one(tmp_path, capsys):
    root = make_repo(tmp_path, {"netcontrol/__init__.py": "", "netcontrol/mod.py": "x = 1\n"})
    write(root, "netcontrol/mod.py", "def broken(:\n")
    git(root, "add", "netcontrol/mod.py")
    write(root, "netcontrol/mod.py", "x = 2\n")  # the working copy is fine
    assert tool(root, "verify") == 1
    out = capsys.readouterr().out
    assert "netcontrol/mod.py:1: syntax error" in out
    assert "verify: FAILED" in out


def test_verify_catches_an_import_of_an_unstaged_module(tmp_path, capsys):
    root = make_repo(tmp_path, {"netcontrol/__init__.py": "", "netcontrol/app.py": "x = 1\n"})
    write(root, "netcontrol/helper.py", "def thing():\n    return 1\n")
    write(root, "netcontrol/app.py", "from netcontrol.helper import thing\n\nx = thing()\n")
    git(root, "add", "netcontrol/app.py")

    assert tool(root, "verify") == 1
    out = capsys.readouterr().out
    assert "netcontrol/app.py:1: from netcontrol.helper import ...: no such module staged" in out
    assert "?? netcontrol/helper.py" in out  # listed as staying unstaged

    git(root, "add", "netcontrol/helper.py")
    assert tool(root, "verify") == 0
    assert "verify: ok" in capsys.readouterr().out


def test_verify_catches_a_name_missing_from_a_staged_package(tmp_path, capsys):
    root = make_repo(tmp_path, {"routes/__init__.py": "", "routes/db.py": "def old():\n    return 1\n"})
    write(root, "routes/use.py", "from routes import db, newmod\nfrom routes.db import old, new_name\n")
    git(root, "add", "routes/use.py")
    assert tool(root, "verify") == 1
    out = capsys.readouterr().out
    errors = [line for line in out.splitlines() if line.startswith("ERROR routes/use.py")]
    assert errors == [
        "ERROR routes/use.py:1: from routes import newmod: not staged",
        "ERROR routes/use.py:2: from routes.db import new_name: not staged",
    ]


def test_verify_warns_on_live_data(tmp_path, capsys):
    root = make_repo(tmp_path, {"notes.txt": "base\n"})
    home = "/ho" + "me/someone/project"
    private = "10.20." + "30.40"  # split so this file does not trip the check itself
    write(root, "notes.txt", f"base\nhost {private} ok\ndocs 192.0.2.10 fine\npath {home}\n")
    git(root, "add", "notes.txt")
    assert tool(root, "verify") == 0
    out = capsys.readouterr().out
    assert f"notes.txt:2: private IPv4 {private}" in out
    assert "notes.txt:4: home path" in out
    assert "192.0.2.10" not in out


# ── add, secrets, lock ─────────────────────────────────────────────────────


def test_add_refuses_secrets_unless_forced(tmp_path, capsys):
    root = make_repo(tmp_path, {"a.txt": "a\n"})
    write(root, ".env", "TOKEN=x\n")
    write(root, ".env.example", "TOKEN=\n")
    write(root, "certs/server.pem", "x\n")

    assert tool(root, "add", ".env") == 1
    assert tool(root, "add", "certs") == 1
    assert "looks like a secret" in capsys.readouterr().err
    assert staged_names(root) == []

    assert tool(root, "add", ".env.example") == 0
    assert tool(root, "add", ".env", "--force") == 0
    assert staged_names(root) == [".env", ".env.example"]
    assert stage.is_secret(".claude/settings.local.json") and stage.is_secret("deploy/tls/site.key")
    assert stage.is_secret(".env.prod") and not stage.is_secret(".env.example")


def test_add_stages_deletions_and_untracked(tmp_path):
    root = make_repo(tmp_path, {"old.txt": "x\n", "keep.txt": "k\n"})
    (root / "old.txt").unlink()
    write(root, "dir/new.txt", "n\n")
    assert tool(root, "add", "old.txt", "dir") == 0
    assert staged_names(root) == ["dir/new.txt", "old.txt"]


def test_index_write_times_out_on_a_held_lock(tmp_path, capsys):
    root = make_repo(tmp_path, {"a.txt": "a\n"})
    write(root, "a.txt", "b\n")
    lock = root / ".git" / "index.lock"
    lock.write_text("")
    assert stage.main(["add", "--repo", str(root), "--lock-timeout", "0.3", "a.txt"]) == 1
    err = capsys.readouterr().err
    assert "index.lock still exists after 0.3s" in err
    lock.unlink()
    assert staged_names(root) == []


def test_index_write_waits_for_a_lock_to_go(tmp_path):
    root = make_repo(tmp_path, {"a.txt": "a\n"})
    write(root, "a.txt", "b\n")
    lock = root / ".git" / "index.lock"
    lock.write_text("")
    timer = threading.Timer(0.3, lock.unlink)
    timer.start()
    try:
        assert stage.main(["add", "--repo", str(root), "--lock-timeout", "5", "a.txt"]) == 0
    finally:
        timer.join()
    assert staged_names(root) == ["a.txt"]


# ── survey and batch ───────────────────────────────────────────────────────


def test_survey_lists_groups_and_changelog_bullets(tmp_path, capsys):
    root = make_repo(tmp_path, {"CHANGELOG.md": CHANGELOG_BASE, "src/a.py": numbered(10), "gone.txt": "g\n"})
    write(root, "CHANGELOG.md", CHANGELOG_BASE.replace("- Old entry.\n", "- New thing.\n- Old entry.\n"))
    write(root, "src/a.py", numbered(10).replace("value = 0", "value = 1", 1))
    write(root, "src/b.py", "x = 1\n")
    (root / "gone.txt").unlink()
    assert tool(root, "survey") == 0
    out = capsys.readouterr().out
    assert "staged (0):" in out
    assert "M src/a.py  +1 -1  1 hunks" in out
    assert "? src/b.py  +1 new" in out
    assert "D gone.txt" in out
    assert "1. - New thing." in out
    assert "changed in the last 5 min" in out


def test_batch_runs_every_step(tmp_path, capsys):
    root = make_repo(
        tmp_path,
        {
            "CHANGELOG.md": CHANGELOG_BASE,
            "tools/build_agent_index.py": FAKE_BUILDER,
            "src/a.py": "# a v1\n" + numbered(10),
            "src/b.py": numbered(10),
            "agent-index/generated/a.md": "# a v1\n",
            "agent-index/generated/b.md": numbered(10).splitlines()[0] + "\n",
        },
    )
    write(root, "src/a.py", "# a v2\n" + numbered(10))
    write(
        root,
        "src/b.py",
        numbered(10).replace("value = 0", "value = 'x'", 1).replace("return value", "return value * 2", 1),
    )
    write(root, "CHANGELOG.md", CHANGELOG_BASE.replace("- Old entry.\n", "- One.\n- Two.\n- Old entry.\n"))

    assert tool(root, "batch", "src/a.py", "--hunks-from", "src/b.py:/'x'", "--changelog", "Two") == 0
    out = capsys.readouterr().out
    assert "verify: ok" in out
    assert staged_names(root) == ["CHANGELOG.md", "agent-index/generated/a.md", "src/a.py", "src/b.py"]
    assert indexed(root, "agent-index/generated/a.md") == b"# a v2\n"
    assert b"- One." not in indexed(root, "CHANGELOG.md")


# ── survey --symbols ───────────────────────────────────────────────────────

PY_BASE = textwrap.dedent(
    """
    import os

    LIMIT = 5


    def keep():
        return 1


    def gone():
        return 2


    class Box:
        def size(self):
            return 1

        def same(self):
            return 2
    """
).lstrip()


def symbol_lines(out: str, path: str) -> list[str]:
    """The indented --symbols lines printed under ``path``'s survey row."""
    lines = out.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip().split("  ")[0].endswith(f" {path}"))
    found = []
    for line in lines[start + 1 :]:
        if not line.startswith("        "):
            break
        found.append(line.strip())
    return found


def test_survey_symbols_python_added_removed_changed(tmp_path, capsys):
    root = make_repo(tmp_path, {"src/app.py": PY_BASE, "other.py": "x = 1\n"})
    work = PY_BASE.replace("def gone():\n    return 2\n", "def fresh():\n    return 3\n").replace(
        "return 1\n\n    def same", "return 9\n\n    def same"
    )
    write(root, "src/app.py", work)
    write(root, "other.py", "x = 2\n")
    assert tool(root, "survey", "--symbols") == 0
    out = capsys.readouterr().out
    assert symbol_lines(out, "src/app.py") == ["~Box.size, +fresh, -gone"]
    assert symbol_lines(out, "other.py") == ["~(top)"]


def test_survey_symbols_new_python_file_lists_every_name(tmp_path, capsys):
    root = make_repo(tmp_path, {"a.txt": "a\n"})
    write(root, "pkg/new.py", PY_BASE)
    assert tool(root, "survey", "--symbols") == 0
    assert symbol_lines(capsys.readouterr().out, "pkg/new.py") == ["+LIMIT, +keep, +gone, +Box, +Box.size, +Box.same"]


def test_survey_symbols_tsx_new_exported_component(tmp_path, capsys):
    base = "import React from 'react';\n\nexport function Old() {\n  return null;\n}\n"
    root = make_repo(tmp_path, {"web/Page.tsx": base})
    write(root, "web/Page.tsx", base + "\nexport const Fresh = () => {\n  return <div />;\n};\n")
    assert tool(root, "survey", "--symbols") == 0
    assert symbol_lines(capsys.readouterr().out, "web/Page.tsx") == ["+Fresh"]


def test_survey_symbols_markdown_headings(tmp_path, capsys):
    base = "# Guide\n\nIntro.\n\n## Setup\n\nOld steps.\n\n## Legacy\n\nGone soon.\n"
    root = make_repo(tmp_path, {"docs/guide.md": base})
    work = base.replace("Old steps.", "New steps.").replace("## Legacy\n\nGone soon.\n", "## Usage\n\nRun it.\n")
    write(root, "docs/guide.md", work)
    assert tool(root, "survey", "--symbols") == 0
    assert symbol_lines(capsys.readouterr().out, "docs/guide.md") == ["~## Setup, +## Usage, -## Legacy"]


def test_survey_symbols_file_without_declarations_or_headings(tmp_path, capsys):
    """A .ts of statements only and a .md without headings are one (top) block."""
    root = make_repo(tmp_path, {"web/setup.ts": "start(1);\n", "notes.md": "Plain text.\n"})
    write(root, "web/setup.ts", "start(2);\n")
    write(root, "notes.md", "Other text.\n")
    write(root, "web/fresh.ts", "start(3);\n")
    assert tool(root, "survey", "--symbols") == 0
    out = capsys.readouterr().out
    assert symbol_lines(out, "web/setup.ts") == ["~(top)"]
    assert symbol_lines(out, "notes.md") == ["~(top)"]
    assert symbol_lines(out, "web/fresh.ts") == []


def test_survey_symbols_line_endings_only_and_deleted(tmp_path, capsys):
    root = make_repo(tmp_path, {"a.py": PY_BASE, "b.txt": "b\n"})
    write(root, "a.py", PY_BASE, crlf=True)
    (root / "b.txt").unlink()
    assert tool(root, "survey", "--symbols") == 0
    out = capsys.readouterr().out
    assert symbol_lines(out, "a.py") == ["line endings only"]
    assert symbol_lines(out, "b.txt") == ["deleted"]


def test_survey_symbols_unparsable_python_falls_back_to_hunk_names(tmp_path, capsys):
    base = "def alpha():\n" + "    x = 1\n" * 10
    root = make_repo(tmp_path, {"bad.py": base})
    lines = base.splitlines(keepends=True)
    lines[8] = "    x = (\n"
    write(root, "bad.py", "".join(lines))
    assert tool(root, "survey", "--symbols") == 0
    assert symbol_lines(capsys.readouterr().out, "bad.py") == ["working text does not parse; hunk names:", "~alpha"]


def test_survey_paths_limit_and_plain_survey_has_no_symbols(tmp_path, capsys):
    root = make_repo(tmp_path, {"a.py": "def a():\n    return 1\n", "b.py": "def b():\n    return 1\n"})
    write(root, "a.py", "def a():\n    return 2\n")
    write(root, "b.py", "def b():\n    return 2\n")
    assert tool(root, "survey", "--symbols", "a.py") == 0
    out = capsys.readouterr().out
    assert symbol_lines(out, "a.py") == ["~a"]
    assert "b.py" not in out
    assert tool(root, "survey") == 0
    assert symbol_lines(capsys.readouterr().out, "a.py") == []


def test_pack_symbols_caps_names_and_width():
    names = [f"+name_{i}" for i in range(12)] + ["~" + "x" * 80]
    lines = stage.pack_symbols(names)
    assert len(lines) <= stage.SYMBOL_MAX_LINES
    assert lines[-1].endswith("+5 more")
    assert all(len(ln) <= stage.SYMBOL_LINE_WIDTH + len(", +5 more") for ln in lines)
