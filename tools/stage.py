#!/usr/bin/env python3
"""Stage a pile of unstaged work as one commit batch at a time, safely (stdlib only).

Used by the commit-staging skill. It writes the git index only, never a working
file, and never commits. Commands (each takes ``--repo``, default: the repo of
the current directory, and ``--lock-timeout`` seconds, default 30):

- ``survey``: staged, modified, deleted and untracked files with mtime, +/-
  lines and hunk count, grouped by mtime cluster (``--gap`` minutes) and top
  folder; the numbered new ``CHANGELOG.md`` bullets; warnings for an
  ``index.lock`` and for files changed in the last 5 minutes. ``--symbols``
  adds, per file, what changed: Python defs, classes (``Class.method``) and
  UPPER_CASE constants by ``ast``; TS/JS exports and components, Markdown
  headings, CSS selectors by regex; as ``~changed +added -removed``, ``(top)``
  for code outside them, or ``line endings only``. ``survey [paths]`` limits it.
- ``add <paths>``: whole files, deletions and untracked included
  (``git add -A``); secrets (``.env``, ``*.pem``, ``*.key``, ``credentials.json``,
  ``settings.local.json``...) are refused unless ``--force``.
- ``hunks <file>``: the file's unstaged hunks, numbered.
- ``add-hunks <file> --hunks 1,3 | --match RE | --exclude RE``: stage those
  hunks from a full-context patch (``git apply --cached``, never
  ``--unidiff-zero``); when git refuses it (or with ``--blob``), the blob is
  built in memory from the index text plus the chosen hunks.
- ``changelog --list | --keep PREFIX-OR-RE-OR-NUMBERS...``: stage ``CHANGELOG.md``
  as the index text plus only the chosen new bullets, in working-file order.
- ``index-sync``: rebuild ``agent-index/generated/`` from the staged tree (an
  export of the index, never the working tree) and stage the files that differ.
- ``verify``: on an export of the index: the index builder ``--check``,
  ``tools/check_rules.py``, a parse of each staged ``.py``, ruff, and
  first-party imports that resolve to nothing staged; then live-data
  warnings on the staged diff and what stays unstaged.
- ``batch <paths> [--hunks-from FILE:SPEC] [--changelog KEEP]``: add,
  add-hunks, changelog, index-sync and verify in one go. SPEC is ``1,3-4``,
  ``/REGEX`` (match) or ``!REGEX`` (exclude).

Every index write first waits while ``index.lock`` exists (another session may
be running git) and fails with a message after the timeout.
"""

from __future__ import annotations

import argparse
import ast
import copy
import difflib
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

CHANGELOG = "CHANGELOG.md"
GENERATED = "agent-index/generated/"
BUILDER = "tools/build_agent_index.py"
RULES = "tools/check_rules.py"
FIRST_PARTY = ("netcontrol", "routes", "templates")
RECENT_SECONDS = 300

# Never let an inherited GIT_DIR / GIT_INDEX_FILE (a hook, another tool) point a
# command at the wrong repo or index; no optional locks, so a read never takes
# index.lock from another session.
_GIT_ENV_DROP = {
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_PREFIX",
}
ENV = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
ENV["GIT_OPTIONAL_LOCKS"] = "0"

SECRET_NAMES = {".env", "credentials.json", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", ".pgpass"}
SECRET_PATHS = {".claude/settings.local.json"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}

PRIVATE_IPV4 = re.compile(
    r"(?<![\d.])(?:10\.\d{1,3}\.|172\.(?:1[6-9]|2\d|3[01])\.|192\.168\.)\d{1,3}\.\d{1,3}(?![\d.])"
)
HOME_PATH = re.compile(r"(?:\b[A-Za-z]:[\\/]+Users[\\/]+|(?<![\w.])/Users/|(?<![\w.])/home/)[\w.-]+")
HUNK_RE = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


class StageError(Exception):
    pass


# ── git ─────────────────────────────────────────────────────────────────────


def run_git(
    cwd: Path, *args: str, input: bytes | None = None, check: bool = True
) -> subprocess.CompletedProcess[bytes]:
    cmd = ["git", "-c", "core.quotepath=false", *args]
    proc = subprocess.run(cmd, cwd=cwd, input=input, capture_output=True, env=ENV)
    if check and proc.returncode:
        err = proc.stderr.decode("utf-8", "replace").strip() or proc.stdout.decode("utf-8", "replace").strip()
        raise StageError(f"git {' '.join(args[:2])} failed: {err}")
    return proc


class Repo:
    def __init__(self, root: Path, lock_timeout: float = 30.0) -> None:
        self.root = root
        self.lock_timeout = lock_timeout

    def run(self, *args: str, input: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        return run_git(self.root, *args, input=input, check=check)

    def out(self, *args: str) -> str:
        return self.run(*args).stdout.decode("utf-8", "replace")

    def lock_path(self) -> Path:
        return self.root / self.out("rev-parse", "--git-path", "index.lock").strip()

    def wait_lock(self) -> None:
        lock = self.lock_path()
        deadline = time.monotonic() + self.lock_timeout
        while lock.exists():
            if time.monotonic() >= deadline:
                raise StageError(
                    f"{lock} still exists after {self.lock_timeout:g}s: another git process or session is "
                    "writing the index. Retry when it is done; delete the lock only if no git process runs."
                )
            time.sleep(0.1)

    def index_entry(self, path: str) -> tuple[str, str] | None:
        """(mode, sha) of a stage-0 index entry, or None."""
        line = self.out("ls-files", "-s", "--", path).splitlines()
        if not line:
            return None
        mode, sha, _rest = line[0].split(" ", 2)
        return mode, sha

    def index_blob(self, path: str) -> bytes:
        entry = self.index_entry(path)
        return self.run("cat-file", "blob", entry[1]).stdout if entry else b""

    def update_index(self, entries: list[tuple[str, str, str]]) -> None:
        """Stage (mode, sha, path) entries in one ``update-index --index-info`` call; mode "0" removes."""
        if not entries:
            return
        body = "".join(f"{mode} {sha}\t{path}\n" for mode, sha, path in entries).encode("utf-8")
        self.wait_lock()
        self.run("update-index", "--index-info", input=body)

    def store_blob(self, data: bytes) -> str:
        return self.run("hash-object", "-w", "--no-filters", "--stdin", input=data).stdout.decode().strip()

    def rel(self, arg: str) -> str:
        """A path argument (relative to the cwd, or absolute) as a repo path."""
        path = Path(arg)
        full = (path if path.is_absolute() else Path.cwd() / path).resolve()
        try:
            return full.relative_to(self.root.resolve()).as_posix() or "."
        except ValueError:
            return arg.replace("\\", "/")


def open_repo(arg: str | None, lock_timeout: float) -> Repo:
    start = Path(arg) if arg else Path.cwd()
    proc = run_git(start, "rev-parse", "--show-toplevel", check=False)
    if proc.returncode:
        raise StageError(f"{start} is not inside a git repository")
    return Repo(Path(proc.stdout.decode().strip()), lock_timeout)


def git_hash(data: bytes, algo: str = "sha1") -> str:
    return hashlib.new(algo, b"blob %d\0" % len(data) + data).hexdigest()


# ── diffs ───────────────────────────────────────────────────────────────────


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    tail: bytes  # text after the second @@ (the function context)
    body: list[bytes] = field(default_factory=list)

    def header(self, new_start: int | None = None) -> bytes:
        start = self.new_start if new_start is None else new_start
        return b"@@ -%d,%d +%d,%d @@%s" % (self.old_start, self.old_count, start, self.new_count, self.tail)

    def changed(self) -> list[str]:
        return [ln.decode("utf-8", "replace") for ln in self.body if ln[:1] in (b"+", b"-")]

    def text(self) -> str:
        return "\n".join([self.tail.decode("utf-8", "replace"), *self.changed()])


@dataclass
class FileDiff:
    path: str
    head: list[bytes] = field(default_factory=list)
    hunks: list[Hunk] = field(default_factory=list)
    binary: bool = False


# Fixed prefixes and context whatever the user's diff config says.
DIFF_BASE = (
    "diff",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
DIFF_ARGS = (*DIFF_BASE, "-U3")


def parse_diff(data: bytes) -> list[FileDiff]:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    for line in lines:
        if line.startswith(b"diff --git "):
            cur = FileDiff(path="", head=[line])
            files.append(cur)
            continue
        if cur is None:
            continue
        if cur.hunks and line[:1] in (b" ", b"+", b"-", b"\\"):
            cur.hunks[-1].body.append(line)
            continue
        m = HUNK_RE.match(line)
        if m:
            o, oc, n, nc, tail = m.groups()
            cur.hunks.append(Hunk(int(o), int(oc or b"1"), int(n), int(nc or b"1"), tail))
            continue
        cur.head.append(line)
        if line.startswith(b"--- a/") and not cur.path:
            cur.path = line[6:].decode("utf-8", "replace")
        elif line.startswith(b"+++ b/"):
            cur.path = line[6:].decode("utf-8", "replace")
        elif line.startswith(b"Binary files") or line.startswith(b"GIT binary patch"):
            cur.binary = True
    for fd in files:
        if not fd.path:  # mode-only or binary change: take the name from the diff --git line
            fd.path = fd.head[0].decode("utf-8", "replace").split(" b/", 1)[-1]
    return files


def file_diff(repo: Repo, path: str) -> FileDiff:
    diffs = parse_diff(repo.run(*DIFF_ARGS, "--", path).stdout)
    if not diffs:
        tracked = repo.index_entry(path)
        if tracked is None:
            raise StageError(f"{path}: not in the index (untracked?); stage it whole with `add`")
        raise StageError(f"{path}: no unstaged changes")
    fd = diffs[0]
    if fd.binary:
        raise StageError(f"{path}: binary change; stage it whole with `add`")
    if not fd.hunks:
        raise StageError(f"{path}: no hunks (a mode-only change?); use `add`")
    return fd


def build_patch(fd: FileDiff, keep: list[int]) -> bytes:
    """A full-context patch of only the kept hunks, with new-side line numbers
    corrected for the hunks left out (so ``git apply`` checks the right place)."""
    out = list(fd.head)
    shift = 0
    for i, hunk in enumerate(fd.hunks):
        if i in keep:
            out.append(hunk.header(hunk.new_start - shift))
            out.extend(hunk.body)
        else:
            shift += hunk.new_count - hunk.old_count
    return b"\n".join(out) + b"\n"


def split_lines(data: bytes) -> list[bytes]:
    parts = data.split(b"\n")
    lines = [p + b"\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def apply_in_memory(base: bytes, hunks: list[Hunk], path: str = "") -> bytes:
    """Apply hunks of a diff made against ``base`` (the index text) to it."""
    lines = split_lines(base)
    for hunk in sorted(hunks, key=lambda h: h.old_start, reverse=True):
        old: list[bytes] = []
        new: list[bytes] = []
        last: list[list[bytes]] = []
        for raw in hunk.body:
            tag, text = raw[:1], raw[1:] + b"\n"
            if tag == b"\\":  # "\ No newline at end of file" for the line before
                for side in last:
                    side[-1] = side[-1][:-1]
                continue
            last = {b" ": [old, new], b"-": [old], b"+": [new]}[tag]
            for side in last:
                side.append(text)
        pos = hunk.old_start - 1 if hunk.old_count else hunk.old_start
        if lines[pos : pos + len(old)] != old:
            raise StageError(f"{path}: hunk {hunk.header().decode('utf-8', 'replace')} does not match the index text")
        lines[pos : pos + len(old)] = new
    return b"".join(lines)


def parse_numbers(spec: str, count: int, what: str) -> list[int]:
    picked: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        lo, _, hi = part.partition("-")
        if not lo.isdigit() or (hi and not hi.isdigit()):
            raise StageError(f"bad {what} number list: {spec!r}")
        for n in range(int(lo), int(hi or lo) + 1):
            if not 1 <= n <= count:
                raise StageError(f"{what} {n} does not exist (there are {count})")
            picked.append(n - 1)
    return sorted(set(picked))


def select_hunks(hunks: list[Hunk], numbers: str | None, match: str | None, exclude: str | None) -> list[int]:
    if numbers:
        return parse_numbers(numbers, len(hunks), "hunk")
    if match:
        rx = re.compile(match)
        return [i for i, h in enumerate(hunks) if rx.search(h.text())]
    if exclude:
        rx = re.compile(exclude)
        return [i for i, h in enumerate(hunks) if not rx.search(h.text())]
    raise StageError("choose hunks with --hunks, --match or --exclude")


def stage_hunks(repo: Repo, path: str, keep: list[int], fd: FileDiff | None = None, force_blob: bool = False) -> None:
    fd = fd or file_diff(repo, path)
    if not keep:
        raise StageError(f"{path}: no hunk selected")
    nums = ",".join(str(i + 1) for i in keep)
    if not force_blob:
        repo.wait_lock()
        proc = repo.run("apply", "--cached", "--whitespace=nowarn", "-", input=build_patch(fd, keep), check=False)
        if proc.returncode == 0:
            print(f"staged hunk(s) {nums} of {len(fd.hunks)}: {path}")
            return
        reason = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        print(f"note: git apply --cached refused {path} ({reason[0] if reason else 'no reason'}); building the blob")
    entry = repo.index_entry(path)
    if entry is None:
        raise StageError(f"{path}: not in the index")
    data = apply_in_memory(repo.index_blob(path), [fd.hunks[i] for i in keep], path)
    repo.update_index([(entry[0], repo.store_blob(data), path)])
    print(f"staged hunk(s) {nums} of {len(fd.hunks)} (blob): {path}")


# ── whole files and secrets ────────────────────────────────────────────────


def is_secret(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if path in SECRET_PATHS or name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES):
        return True
    return name.startswith(".env.") and name not in ENV_TEMPLATES


def status_entries(repo: Repo, *paths: str) -> list[tuple[str, str]]:
    """(XY, path) from ``git status``, untracked files listed one by one."""
    raw = repo.run("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths).stdout
    fields = raw.decode("utf-8", "replace").split("\0")
    entries: list[tuple[str, str]] = []
    i = 0
    while i < len(fields):
        item = fields[i]
        i += 1
        if not item:
            continue
        xy, path = item[:2], item[3:]
        if "R" in xy or "C" in xy:
            i += 1  # the next field is the old name
        entries.append((xy, path))
    return entries


def add_paths(repo: Repo, paths: list[str], force: bool = False) -> list[str]:
    rels = [repo.rel(p) for p in paths]
    changed = [p for xy, p in status_entries(repo, *rels) if xy[1] != " "]
    secrets = [p for p in changed if is_secret(p)]
    if secrets and not force:
        raise StageError("refusing to stage what looks like a secret (use --force if it is not): " + ", ".join(secrets))
    if not changed:
        print("add: nothing to stage in " + " ".join(rels))
        return []
    repo.wait_lock()
    repo.run("add", "-A", "--", *rels)
    print(f"staged {len(changed)} file(s): " + ", ".join(changed))
    return changed


# ── CHANGELOG.md ───────────────────────────────────────────────────────────


@dataclass
class Item:
    number: int
    lines: list[str]
    edits: bool  # added inside a block that also replaces index lines

    @property
    def text(self) -> str:
        return next((ln for ln in self.lines if ln.strip()), "")


def _normalise(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape").replace("\r\n", "\n")


def changelog_plan(index: bytes, work: bytes) -> tuple[list[str], list[tuple[str, int, int, list[Item]]], bool]:
    """(index lines, opcode blocks with the items each adds, ends with newline)."""
    a_text, b_text = _normalise(index), _normalise(work)
    a = a_text.split("\n")
    b = b_text.split("\n")
    if a and a[-1] == "":
        a.pop()
    if b and b[-1] == "":
        b.pop()
    blocks: list[tuple[str, int, int, list[Item]]] = []
    number = 0
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        items: list[Item] = []
        pending_blank: list[str] = []
        for line in b[j1:j2] if tag in ("insert", "replace") else []:
            if not line.strip():
                (items[-1].lines if items else pending_blank).append(line)
            elif line[:1] in (" ", "\t") and items:
                items[-1].lines.append(line)
            else:
                number += 1
                items.append(Item(number, [*pending_blank, line], tag == "replace"))
                pending_blank = []
        blocks.append((tag, i1, i2, items))
    return a, blocks, (a_text or b_text).endswith("\n")


def changelog_items(blocks: list[tuple[str, int, int, list[Item]]]) -> list[Item]:
    return [item for *_rest, items in blocks for item in items]


def pick_items(items: list[Item], keeps: list[str]) -> set[int]:
    chosen: set[int] = set()
    for keep in keeps:
        if re.fullmatch(r"[\d,\s-]+", keep):
            chosen.update(i + 1 for i in parse_numbers(keep, len(items), "bullet"))
            continue
        hits = [it.number for it in items if it.text.startswith(keep) or it.text.lstrip("-* ").startswith(keep)]
        if not hits:
            try:
                rx = re.compile(keep)
            except re.error:
                rx = None
            hits = [it.number for it in items if rx and rx.search(it.text)]
        if not hits:
            raise StageError(f"changelog: no new bullet matches {keep!r} (see `changelog --list`)")
        chosen.update(hits)
    return chosen


def stage_changelog(repo: Repo, keeps: list[str]) -> None:
    path = repo.root / CHANGELOG
    if not path.is_file():
        raise StageError(f"{CHANGELOG} not found")
    index = repo.index_blob(CHANGELOG)
    a, blocks, newline = changelog_plan(index, path.read_bytes())
    chosen = pick_items(changelog_items(blocks), keeps)
    out: list[str] = []
    for tag, i1, i2, items in blocks:
        kept = [ln for it in items if it.number in chosen for ln in it.lines]
        # A replace block: the new lines go first (new entries sit on top), the
        # index lines stay as they are (edits of old lines are not staged).
        out += kept + a[i1:i2] if tag == "replace" else (kept if tag == "insert" else a[i1:i2])
    eol = "\r\n" if b"\r\n" in index else "\n"
    text = eol.join(out) + (eol if newline and out else "")
    entry = repo.index_entry(CHANGELOG)
    repo.update_index(
        [(entry[0] if entry else "100644", repo.store_blob(text.encode("utf-8", "surrogateescape")), CHANGELOG)]
    )
    print(f"staged {CHANGELOG} with bullet(s) {', '.join(str(n) for n in sorted(chosen))}")


def print_changelog_items(repo: Repo, indent: str = "  ") -> None:
    path = repo.root / CHANGELOG
    if not path.is_file():
        return
    _a, blocks, _nl = changelog_plan(repo.index_blob(CHANGELOG), path.read_bytes())
    items = changelog_items(blocks)
    print(f"{CHANGELOG} new bullets ({len(items)}):")
    for it in items:
        mark = "~" if it.edits else " "
        print(f"{indent}{it.number:>3}.{mark}{it.text[:100]}")
    if any(it.edits for it in items):
        print(f"{indent}(~ = beside an edited index line; the edit itself is not staged)")


# ── staged-tree export, index-sync, verify ─────────────────────────────────


def _rm_readonly(func, path, _exc) -> None:  # type: ignore[no-untyped-def]
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_tree(path: Path) -> None:
    shutil.rmtree(path, onexc=_rm_readonly)


def export_index(repo: Repo) -> Path:
    """The staged tree, byte for byte (autocrlf off), as a fresh git repo in a temp dir.

    Its index is the real index's entries (one ``update-index --index-info``,
    objects read through an alternates file), so ``git ls-files`` there lists
    the staged files without rehashing them all as ``git add -A`` would.
    """
    tmp = Path(tempfile.mkdtemp(prefix="stage-export-"))
    try:
        repo.run("-c", "core.autocrlf=false", "checkout-index", "-a", "-f", f"--prefix={tmp.as_posix()}/")
        objects = (repo.root / repo.out("rev-parse", "--git-path", "objects").strip()).resolve()
        run_git(tmp, "init", "-q")
        run_git(tmp, "config", "core.autocrlf", "false")
        (tmp / ".git" / "objects" / "info" / "alternates").write_text(objects.as_posix() + "\n", encoding="utf-8")
        run_git(tmp, "update-index", "-z", "--index-info", input=repo.run("ls-files", "-s", "-z").stdout)
    except BaseException:
        remove_tree(tmp)
        raise
    return tmp


def run_python(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args], cwd=cwd, capture_output=True, text=True, env=ENV, encoding="utf-8", errors="replace"
    )


def index_sync(repo: Repo, export: Path | None = None) -> None:
    if repo.index_entry(BUILDER) is None:
        print(f"index-sync: no {BUILDER} in the index; nothing to rebuild")
        return
    tmp = export or export_index(repo)
    try:
        proc = run_python(tmp, BUILDER)
        if proc.returncode:
            raise StageError(f"index-sync: {BUILDER} failed on the staged tree:\n{proc.stdout}{proc.stderr}".rstrip())
        algo = repo.out("rev-parse", "--show-object-format").strip() or "sha1"
        current = {}
        for line in repo.out("ls-files", "-s", "--", GENERATED).splitlines():
            meta, path = line.split("\t", 1)
            mode, sha, _stage = meta.split(" ")
            current[path] = (mode, sha)
        built = {p.relative_to(tmp).as_posix(): p for p in (tmp / GENERATED).rglob("*") if p.is_file()}
        changed = []
        for path, file in sorted(built.items()):
            mode, sha = current.get(path, ("100644", ""))
            if git_hash(file.read_bytes(), algo) != sha:
                changed.append((mode, path, file))
        removed = sorted(set(current) - set(built))
        if changed:
            shas = (
                repo.run(
                    "hash-object",
                    "-w",
                    "--no-filters",
                    "--stdin-paths",
                    input="".join(f"{f.as_posix()}\n" for _m, _p, f in changed).encode("utf-8"),
                )
                .stdout.decode()
                .split()
            )
            entries = [(m, sha, p) for (m, p, _f), sha in zip(changed, shas, strict=True)]
        else:
            entries = []
        zero = "0" * (64 if algo == "sha256" else 40)
        entries += [("0", zero, p) for p in removed]
        repo.update_index(entries)
        if entries:
            print(f"index-sync: staged {len(changed)} changed and {len(removed)} removed file(s) in {GENERATED}")
            for _m, _s, p in entries:
                print(f"  {p}")
        else:
            print(f"index-sync: {GENERATED} in the index already matches the staged tree")
    finally:
        if export is None:
            remove_tree(tmp)


def find_ruff(repo: Repo) -> list[str] | None:
    for rel in (".venv/Scripts/ruff.exe", ".venv/bin/ruff", "venv/Scripts/ruff.exe", "venv/bin/ruff"):
        if (repo.root / rel).is_file():
            return [str(repo.root / rel)]
    probe = subprocess.run([sys.executable, "-m", "ruff", "--version"], capture_output=True, env=ENV)
    if probe.returncode == 0:
        return [sys.executable, "-m", "ruff"]
    found = shutil.which("ruff")
    return [found] if found else None


def _module_file(root: Path, dotted: str) -> Path | None:
    base = root.joinpath(*dotted.split("."))
    for cand in (base.with_suffix(".py"), base / "__init__.py"):
        if cand.is_file():
            return cand
    return base if base.is_dir() else None  # a namespace package


def unresolved_imports(root: Path, rel: str, tree: ast.AST) -> list[str]:
    """First-party imports in ``rel`` that name a module or name missing from ``root``."""
    package = rel.split("/")[:-1]
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FIRST_PARTY and _module_file(root, alias.name) is None:
                    problems.append(f"{rel}:{node.lineno}: import {alias.name}: no such module staged")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
                module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            else:
                module = node.module or ""
            if module.split(".")[0] not in FIRST_PARTY:
                continue
            target = _module_file(root, module)
            if target is None:
                problems.append(f"{rel}:{node.lineno}: from {module} import ...: no such module staged")
                continue
            source = target.read_text("utf-8", "replace") if target.is_file() else ""
            for alias in node.names:
                if alias.name == "*" or _module_file(root, f"{module}.{alias.name}") is not None:
                    continue
                if not re.search(rf"\b{re.escape(alias.name)}\b", source):
                    problems.append(f"{rel}:{node.lineno}: from {module} import {alias.name}: not staged")
    return problems


def staged_changes(repo: Repo) -> list[tuple[str, str]]:
    """(status letter, path) of every staged change, renames split into D + A."""
    raw = repo.run("diff", "--cached", "--name-status", "-z", "--no-renames").stdout.decode("utf-8", "replace")
    fields = [f for f in raw.split("\0") if f]
    return [(fields[i][0], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]


def live_data_warnings(repo: Repo) -> list[str]:
    diff = repo.run(*DIFF_BASE, "-U0", "--cached").stdout
    warnings: list[str] = []
    for fd in parse_diff(diff):
        for hunk in fd.hunks:
            line_no = hunk.new_start
            for raw in hunk.body:
                if raw[:1] == b"+":
                    text = raw[1:].decode("utf-8", "replace")
                    for rx, what in ((PRIVATE_IPV4, "private IPv4"), (HOME_PATH, "home path")):
                        for m in rx.finditer(text):
                            warnings.append(f"{fd.path}:{line_no}: {what} {m.group(0)}")
                    line_no += 1
    return warnings


def verify(repo: Repo, export: Path | None = None, synced: bool = False) -> int:
    """Check the staged tree; ``synced``: index-sync just ran on ``export``, so skip the builder check."""
    staged = staged_changes(repo)
    if not staged:
        print("verify: nothing staged")
        return 0
    errors: list[str] = []
    notes: list[str] = []
    errors += [f"{p}: looks like a secret" for s, p in staged if s != "D" and is_secret(p)]
    tmp = export or export_index(repo)
    try:
        for tool, args in ((BUILDER, ["--check"]), (RULES, [])):
            if not (tmp / tool).is_file():
                notes.append(f"{tool} not staged: skipped")
                continue
            if tool == BUILDER and synced:
                print(f"{tool} --check: ok (index-sync just rebuilt it)")
                continue
            proc = run_python(tmp, tool, *args)
            name = " ".join([tool, *args])
            print(f"{name}: {'ok' if proc.returncode == 0 else 'FAILED'}")
            if proc.returncode:
                errors.append(f"{name}:\n{(proc.stdout + proc.stderr).rstrip()}")
        py = [p for s, p in staged if s != "D" and p.endswith(".py")]
        for rel in py:
            try:
                tree = ast.parse((tmp / rel).read_bytes(), filename=rel)
            except SyntaxError as exc:
                errors.append(f"{rel}:{exc.lineno}: syntax error: {exc.msg}")
                continue
            errors += unresolved_imports(tmp, rel, tree)
        if any(s == "D" and p.endswith(".py") for s, p in staged):
            # A removed module: every staged first-party file must still resolve its imports.
            for file in sorted(f for top in FIRST_PARTY for f in (tmp / top).rglob("*.py")):
                rel = file.relative_to(tmp).as_posix()
                if rel in py:
                    continue
                try:
                    errors += unresolved_imports(tmp, rel, ast.parse(file.read_bytes(), filename=rel))
                except SyntaxError:
                    pass
        print(f"parse + first-party imports: {len(py)} staged .py file(s)")
        if py:
            ruff = find_ruff(repo)
            if ruff is None:
                notes.append("ruff not found: lint skipped")
            else:
                proc = subprocess.run(
                    [*ruff, "check", "--no-cache", "--force-exclude", *py],
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                    env=ENV,
                    encoding="utf-8",
                    errors="replace",
                )
                print(f"ruff check: {'ok' if proc.returncode == 0 else 'FAILED'}")
                if proc.returncode:
                    errors.append("ruff check:\n" + (proc.stdout + proc.stderr).rstrip())
    finally:
        if export is None:
            remove_tree(tmp)
    for w in live_data_warnings(repo):
        print(f"warning: {w} (live data? sample data may hold it on purpose)")
    unstaged = [(xy, p) for xy, p in status_entries(repo) if xy == "??" or xy[1] != " "]
    print(f"staged: {len(staged)} file(s); stays unstaged: {len(unstaged)}")
    for xy, p in unstaged:
        print(f"  {xy} {p}")
    for n in notes:
        print(f"note: {n}")
    for e in errors:
        print(f"ERROR {e}")
    print("verify: " + ("FAILED" if errors else "ok"))
    return 1 if errors else 0


# ── symbols (survey --symbols) ─────────────────────────────────────────────

TOP = "(top)"  # text outside any named block: imports, module code, a preamble
SYMBOL_MAX_NAMES = 8
SYMBOL_NAME_WIDTH = 40
SYMBOL_LINE_WIDTH = 100
SYMBOL_MAX_LINES = 3
SYMBOL_MAX_BYTES = 2_000_000
_PY_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_PY_CONST = re.compile(r"[A-Z][A-Z0-9_]*")
_PY_HUNK_NAME = re.compile(r"\b(?:def|class)\s+(\w+)")
_TS_NAME = r"([\w$]+)"
_TS_DECL = re.compile(
    r"export\s+(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    rf"(?:function\*?\s*{_TS_NAME}|(?:const|let|var)\s+{_TS_NAME}|(?:interface|type|enum|class|namespace)\s+{_TS_NAME})"
    rf"|(?:async\s+)?function\*?\s*{_TS_NAME}|(?:abstract\s+)?class\s+{_TS_NAME}|(?:interface|type|enum)\s+{_TS_NAME}"
    rf"|const\s+{_TS_NAME}\s*(?::[^=]*)?=\s*(?:async\s*)?(?:\(|function\b|<|[\w$]+\s*=>)"
)
_TS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_MD_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*$")


def index_blobs(repo: Repo, paths: list[str]) -> dict[str, bytes | None]:
    """The stage-0 index text of each path (None: not in the index), in one ``cat-file --batch``."""
    if not paths:
        return {}
    data = repo.run("cat-file", "--batch", input="".join(f":{p}\n" for p in paths).encode("utf-8")).stdout
    out: dict[str, bytes | None] = {}
    pos = 0
    for path in paths:
        end = data.index(b"\n", pos)
        header = data[pos:end]
        pos = end + 1
        if header.endswith(b" missing") or header.endswith(b" ambiguous"):
            out[path] = None
            continue
        size = int(header.rsplit(b" ", 1)[1])
        out[path] = data[pos : pos + size]
        pos += size + 1
    return out


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()


def _add(out: dict[str, str], name: str, text: str) -> None:
    # A name defined twice (a property setter, an overload) keeps both bodies.
    out[name] = out[name] + _digest(text) if name in out else _digest(text)


def py_symbols(text: str) -> dict[str, str] | None:
    """Qualified def/class names and UPPER_CASE module constants -> a digest of
    their own code (nested defs left out, so a changed method does not mark its
    class); TOP holds the rest of the module. None: the text does not parse."""
    try:
        tree = ast.parse(text)
    except SyntaxError, ValueError:
        return None
    out: dict[str, str] = {}
    top: list[ast.stmt] = []

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, _PY_DEFS):
                name = prefix + node.name
                shell = copy.copy(node)
                shell.body = [n for n in node.body if not isinstance(n, _PY_DEFS)]
                _add(out, name, ast.dump(shell))
                visit(node.body, name + ".")
            elif not prefix:
                targets = node.targets if isinstance(node, ast.Assign) else []
                if isinstance(node, ast.AnnAssign):
                    targets = [node.target]
                names = [t.id for t in targets if isinstance(t, ast.Name) and _PY_CONST.fullmatch(t.id)]
                for name in names:
                    _add(out, name, ast.dump(node))
                if not names:
                    top.append(node)

    visit(tree.body, "")
    out[TOP] = _digest("\n".join(ast.dump(n) for n in top))
    return out


def _blocks(lines: list[str], starts: list[tuple[int, str]]) -> dict[str, str]:
    """name -> digest of its lines up to the next name; TOP: the lines before the first."""
    if not starts:  # a .ts of statements only, a .md without headings: one TOP block
        return {TOP: _digest("\n".join(lines))}
    out = {TOP: _digest("\n".join(lines[: starts[0][0]]))}
    for (i, name), (j, _next) in zip(starts, [*starts[1:], (len(lines), "")], strict=True):
        key, n = name, 2
        while key in out:  # a repeated heading or selector: number the later ones
            key, n = f"{name} ({n})", n + 1
        out[key] = _digest("\n".join(lines[i:j]))
    return out


def ts_symbols(text: str) -> dict[str, str]:
    lines = text.split("\n")
    starts = []
    for i, line in enumerate(lines):
        m = _TS_DECL.match(line)
        name = next((g for g in m.groups() if g), None) if m else None
        if name:
            starts.append((i, name))
    return _blocks(lines, starts)


def md_symbols(text: str) -> dict[str, str]:
    lines = text.split("\n")
    starts = []
    fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else _MD_HEADING.match(line)
        if m:
            starts.append((i, f"{m.group(1)} {m.group(2)}"))
    return _blocks(lines, starts)


def css_symbols(text: str) -> dict[str, str]:
    lines = text.split("\n")
    starts = [(i, ln.strip()[:-1].strip()) for i, ln in enumerate(lines) if ln.rstrip().endswith("{")]
    return _blocks(lines, starts)


def compare_symbols(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """``~changed``, ``+added``, ``-removed`` names (changed first: capped output keeps them), in file order."""
    added = [f"+{k}" for k in new if k not in old and k != TOP]
    changed = [f"~{k}" for k in new if k in old and old[k] != new[k]]
    removed = [f"-{k}" for k in old if k not in new and k != TOP]
    return changed + added + removed


def pack_symbols(tokens: list[str]) -> list[str]:
    """At most SYMBOL_MAX_NAMES short names on at most SYMBOL_MAX_LINES lines; the rest as ``+N more``."""
    names = [t if len(t) <= SYMBOL_NAME_WIDTH else t[: SYMBOL_NAME_WIDTH - 3] + "..." for t in tokens]
    lines: list[str] = []
    shown = 0
    for name in names[:SYMBOL_MAX_NAMES]:
        if lines and len(lines[-1]) + 2 + len(name) <= SYMBOL_LINE_WIDTH:
            lines[-1] += ", " + name
        elif len(lines) < SYMBOL_MAX_LINES:
            lines.append(name)
        else:
            break
        shown += 1
    if shown < len(names):
        lines[-1] += f", +{len(names) - shown} more"
    return lines


def _hunk_names(repo: Repo, path: str) -> list[str]:
    """Function and class names from the file's hunk headers and changed def lines."""
    names: list[str] = []
    for fd in parse_diff(repo.run(*DIFF_ARGS, "--", path).stdout):
        for hunk in fd.hunks:
            for text in (hunk.tail.decode("utf-8", "replace"), *hunk.changed()):
                names += [n for n in _PY_HUNK_NAME.findall(text) if n not in names]
    return [f"~{n}" for n in names]


def file_symbols(repo: Repo, path: str, status: str, index: bytes | None) -> list[str]:
    """One to three lines saying what changed in ``path`` (empty: nothing to add to the counts)."""
    if status == "D":
        return ["deleted"]
    file = repo.root / path
    try:
        work = file.read_bytes() if file.is_file() else None
    except OSError:
        work = None
    if work is None:
        return []
    old_raw = index or b""
    if b"\0" in work[:8000] or b"\0" in old_raw[:8000]:
        return ["binary"]
    if max(len(work), len(old_raw)) > SYMBOL_MAX_BYTES:
        return ["large file: not parsed"]
    old, new = (
        old_raw.decode("utf-8", "replace").replace("\r\n", "\n"),
        work.decode("utf-8", "replace").replace("\r\n", "\n"),
    )
    if index is not None and old == new:
        return ["line endings only" if old_raw != work else "no text change"]
    name = path.rsplit("/", 1)[-1].lower()
    tokens: list[str] = []
    if name.endswith((".py", ".pyi")):
        new_syms = py_symbols(new)
        old_syms = py_symbols(old) if index is not None else {}
        if new_syms is None or old_syms is None:
            side = "working" if new_syms is None else "index"
            fallback = _hunk_names(repo, path) if index is not None else []
            if not fallback:
                return [f"{side} text does not parse"]
            return [f"{side} text does not parse; hunk names:", *pack_symbols(fallback)]
        tokens = compare_symbols(old_syms, new_syms)
    elif name.endswith(_TS_SUFFIXES):
        tokens = compare_symbols(ts_symbols(old) if index is not None else {}, ts_symbols(new))
    elif name.endswith((".md", ".markdown")):
        tokens = compare_symbols(md_symbols(old) if index is not None else {}, md_symbols(new))
        if path == CHANGELOG:
            count = len(changelog_items(changelog_plan(old_raw, work)[1]))
            tokens.insert(0, f"{count} new bullet(s), listed below")
    elif name.endswith(".css"):
        tokens = compare_symbols(css_symbols(old) if index is not None else {}, css_symbols(new))
    return pack_symbols(tokens) if tokens else []


# ── survey ─────────────────────────────────────────────────────────────────


def numstat(repo: Repo, *args: str) -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for line in repo.out("diff", "--numstat", "--no-renames", *args).splitlines():
        added, removed, path = line.split("\t", 2)
        out[path] = (added, removed)
    return out


def survey(repo: Repo, gap_minutes: float, symbols: bool = False, paths: list[str] | None = None) -> None:
    lock = repo.lock_path()
    if lock.exists():
        print(f"warning: {lock} exists: another git process or session is writing the index")
    limit = ["--", *(repo.rel(p) for p in paths)] if paths else []
    entries = status_entries(repo, *limit[1:])
    staged_stat = numstat(repo, "--cached", *limit)
    work_stat = numstat(repo, *limit)
    hunks = {fd.path: len(fd.hunks) for fd in parse_diff(repo.run(*DIFF_ARGS, *limit).stdout)}
    staged = [(xy[0], p) for xy, p in entries if xy[0] not in " ?"]
    print(f"staged ({len(staged)}):")
    for x, p in staged:
        a, r = staged_stat.get(p, ("?", "?"))
        print(f"  {x} {p}  +{a} -{r}")
    rows: list[tuple[float | None, str, str]] = []
    for xy, p in entries:
        if xy == "??":
            rows.append((_mtime(repo.root / p), "?", p))
        elif xy[1] != " ":
            rows.append((_mtime(repo.root / p), xy[1], p))
    now = time.time()
    recent = [p for t, _s, p in rows if t and now - t < RECENT_SECONDS]
    dated = sorted((r for r in rows if r[0] is not None), key=lambda r: r[0] or 0)
    groups: list[list[tuple[float | None, str, str]]] = []
    for row in dated:
        if groups and (row[0] or 0) - (groups[-1][-1][0] or 0) <= gap_minutes * 60:
            groups[-1].append(row)
        else:
            groups.append([row])
    undated = [r for r in rows if r[0] is None]
    if undated:
        groups.append(undated)
    index = index_blobs(repo, [p for _t, s, p in rows if s != "D"]) if symbols else {}
    print(f"unstaged ({len(rows)}) in {len(groups)} group(s), gap > {gap_minutes:g} min:")
    for n, group in enumerate(groups, 1):
        times = [t for t, _s, _p in group if t]
        span = f"{_clock(min(times))} - {_clock(max(times))}" if times else "deleted (no mtime)"
        print(f"group {n}: {span} ({len(group)} files)")
        by_top: dict[str, list[tuple[float | None, str, str]]] = {}
        for row in group:
            top = row[2].split("/", 1)[0] + "/" if "/" in row[2] else "./"
            by_top.setdefault(top, []).append(row)
        for top in sorted(by_top):
            print(f"  {top}")
            for t, s, p in sorted(by_top[top], key=lambda r: r[2]):
                if s == "?":
                    file = repo.root / p
                    size = file.read_bytes().count(b"\n") if file.is_file() else 0
                    detail = f"+{size} new"
                else:
                    a, r = work_stat.get(p, ("?", "?"))
                    detail = f"+{a} -{r}" + (f"  {hunks[p]} hunks" if hunks.get(p) else "")
                print(f"    {s} {p}  {detail}" + (f"  {_clock(t)}" if t else ""))
                if symbols:
                    for line in file_symbols(repo, p, s, index.get(p)):
                        print(f"        {line}")
    if not paths or any(p == CHANGELOG for _xy, p in entries):
        print_changelog_items(repo)
    if recent:
        print(f"warning: changed in the last {RECENT_SECONDS // 60} min (another session may be working):")
        for p in recent:
            print(f"  {p}")


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _clock(t: float) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(t))


def print_hunks(repo: Repo, path: str) -> None:
    fd = file_diff(repo, path)
    print(f"{path}: {len(fd.hunks)} hunk(s)")
    for i, hunk in enumerate(fd.hunks, 1):
        print(f"[{i}] {hunk.header().decode('utf-8', 'replace')}")
        for line in hunk.changed()[:3]:
            print(f"      {line[:100]}")


# ── CLI ─────────────────────────────────────────────────────────────────────


def parse_hunks_from(value: str) -> tuple[str, str | None, str | None, str | None]:
    """``FILE:SPEC`` -> (file, numbers, match, exclude)."""
    path, sep, spec = value.partition(":")
    if not sep or not spec:
        raise StageError(f"--hunks-from wants FILE:SPEC (1,3 or /REGEX or !REGEX), got {value!r}")
    if spec.startswith("/"):
        return path, None, spec[1:], None
    if spec.startswith("!"):
        return path, None, None, spec[1:]
    return path, spec, None, None


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", help="repository (default: the one holding the current directory)")
    common.add_argument("--lock-timeout", type=float, default=30.0, help="seconds to wait for index.lock")
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("survey", parents=[common], help="list the work to split")
    p.add_argument("--gap", type=float, default=30.0, help="minutes between mtime groups")
    p.add_argument(
        "--symbols", action="store_true", help="per file: functions, classes, exports, headings added/changed/removed"
    )
    p.add_argument("paths", nargs="*", help="survey only these paths")
    p = sub.add_parser("add", parents=[common], help="stage whole files")
    p.add_argument("paths", nargs="+")
    p.add_argument("--force", action="store_true", help="stage paths that look like secrets")
    p = sub.add_parser("hunks", parents=[common], help="list a file's unstaged hunks")
    p.add_argument("file")
    p = sub.add_parser("add-hunks", parents=[common], help="stage chosen hunks of a file")
    p.add_argument("file")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--hunks", help="numbers from `hunks`, e.g. 1,3-4")
    group.add_argument("--match", help="hunks whose changed lines match this regex")
    group.add_argument("--exclude", help="hunks whose changed lines do not match this regex")
    p.add_argument("--blob", action="store_true", help="build the blob in memory instead of git apply")
    p = sub.add_parser("changelog", parents=[common], help="stage chosen new CHANGELOG.md bullets")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="number the new bullets")
    group.add_argument("--keep", nargs="+", help="bullet numbers, text prefixes or regexes")
    sub.add_parser("index-sync", parents=[common], help="rebuild agent-index/generated from the staged tree")
    sub.add_parser("verify", parents=[common], help="check the staged tree on its own")
    p = sub.add_parser("batch", parents=[common], help="add + add-hunks + changelog + index-sync + verify")
    p.add_argument("paths", nargs="*")
    p.add_argument("--hunks-from", action="append", default=[], metavar="FILE:SPEC")
    p.add_argument("--changelog", nargs="+", default=[], metavar="KEEP")
    p.add_argument("--force", action="store_true", help="stage paths that look like secrets")
    p.add_argument("--blob", action="store_true", help="build hunk blobs in memory")
    return parser


def run(args: argparse.Namespace) -> int:
    repo = open_repo(args.repo, args.lock_timeout)
    if args.cmd == "survey":
        survey(repo, args.gap, args.symbols, args.paths)
    elif args.cmd == "add":
        add_paths(repo, args.paths, args.force)
    elif args.cmd == "hunks":
        print_hunks(repo, repo.rel(args.file))
    elif args.cmd == "add-hunks":
        path = repo.rel(args.file)
        fd = file_diff(repo, path)
        stage_hunks(repo, path, select_hunks(fd.hunks, args.hunks, args.match, args.exclude), fd, args.blob)
    elif args.cmd == "changelog":
        if args.list:
            print_changelog_items(repo)
        else:
            stage_changelog(repo, args.keep)
    elif args.cmd == "index-sync":
        index_sync(repo)
    elif args.cmd == "verify":
        return verify(repo)
    elif args.cmd == "batch":
        specs = [parse_hunks_from(v) for v in args.hunks_from]
        if not (args.paths or specs or args.changelog):
            raise StageError("batch: give paths, --hunks-from or --changelog")
        if args.paths:
            add_paths(repo, args.paths, args.force)
        for file, numbers, match, exclude in specs:
            path = repo.rel(file)
            fd = file_diff(repo, path)
            stage_hunks(repo, path, select_hunks(fd.hunks, numbers, match, exclude), fd, args.blob)
        if args.changelog:
            stage_changelog(repo, args.changelog)
        export = export_index(repo) if repo.index_entry(BUILDER) else None
        try:
            index_sync(repo, export)
            return verify(repo, export, synced=export is not None)
        finally:
            if export is not None:
                remove_tree(export)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except StageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
