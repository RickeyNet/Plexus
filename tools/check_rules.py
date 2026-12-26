#!/usr/bin/env python3
"""Check repository rules that review used to catch by hand.

The rules come from ``AGENTS.md`` ("Security Rules") and
``agent-index/conventions.md``. Each hit prints as ``file:line: rule-id
message`` and the exit status is 1 when there is any. Rules:

- ``exc-in-response``: an ``except`` that catches everything (bare,
  ``Exception``, ``BaseException``) puts the exception text (``str(e)``,
  ``repr(e)``, ``f"{e}"``, ``"%s" % e``, ``.format(e)``) in an
  ``HTTPException``, a ``*Response`` or a dict a route handler returns. A
  broad catch holds driver, database and library internals; return a
  generic message and log the details. A narrow catch (``ValueError`` and
  the like) carries our own validation message and is fine.
- ``ws-accept-before-auth``: a WebSocket route calls ``.accept()`` before
  ``verify_ws_session`` checked the session cookie.
- ``migration-column-in-schema``: a migration's ``ALTER TABLE ... ADD
  COLUMN`` names a column the base ``SCHEMA`` in ``routes/database.py``
  lacks (a new column goes into both). Columns a migration later drops or
  renames are skipped.
- ``migration-number-unique``: two migration files share a number.
- ``doc-name``: a backticked token in a hand-written agent doc
  (``agent-index/`` outside ``generated/``, every ``CLAUDE.md``, the skills in
  ``.claude/skills/``, ``AGENTS.md``) names a repo path that does not exist,
  or a code name (camelCase, PascalCase, a call ``name()``, a private ``_name``
  or a dotted ``module.name``) the Python and TypeScript code never uses.
  Placeholders (``<name>``), globs, git-ignored paths, commands, flags, URLs,
  ALL_CAPS words, plain snake_case words and struck-through ~~`names`~~ pass.
  Git ignores ``agent-index/generated/``, so names and links there are checked
  against the built folder; without one they are skipped with a note (CI builds it first).
- ``device-link``: a frontend file (``netcontrol/static/frontend/src/``)
  builds a device page path by hand (`` `/devices/${...}` `` or
  ``'/devices/' + ...``). Use ``DeviceLink`` (``components/DeviceLink.tsx``)
  or ``devicePath`` (``lib/devicePath.ts``), the one place that builds it.
- ``doc-link``: a relative inline Markdown link in an agent doc names no repo path.
- ``skill-frontmatter`` / ``skill-ref``: invalid recipe metadata or a reference to a missing recipe.
- ``doc-size``: an agent doc over its byte limit (LF line endings): root
  ``CLAUDE.md`` 4096, any other ``CLAUDE.md`` 2048, a ``SKILL.md`` 3072, an
  ``agent-index`` guide 20480.

A deliberate exception carries a pragma on the reported line or the line
above it, with a reason: ``# rules: allow <rule-id> -- why`` (in Markdown,
``<!-- rules: allow <rule-id> -- why -->``; in TypeScript ``// rules: allow ...``).

Usage:
    python tools/check_rules.py
"""

from __future__ import annotations

import ast
import fnmatch
import itertools
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]  # also when this file is imported, not run

from netcontrol.docs_catalog import EXTERNAL, LINK, resolve_repo_link  # noqa: E402
from outline import mask  # noqa: E402

DATABASE_PY = "routes/database.py"
FRONTEND_SRC = "netcontrol/static/frontend/src/"
DEVICE_PATH_TS = FRONTEND_SRC + "lib/devicePath.ts"
# A device page path built by hand: `/devices/${id}` or '/devices/' + id. The
# opening quote keeps API paths (`/lab/devices/${id}`) out.
DEVICE_LINK_RE = re.compile(r"""`/devices/\$\{|['"]/devices/['"]\s*\+""")
MIGRATIONS_DIR = "routes/migrations/"

BROAD_EXCEPTIONS = {"Exception", "BaseException"}
ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route"}
WS_AUTH_CALLS = {"verify_ws_session"}
# ``# rules: allow <rule> -- why`` in code (``//`` in TypeScript), ``<!-- ... -->`` in Markdown
# (the reason is required: the comment's own ``-->`` is not one).
PRAGMA_RE = re.compile(r"(?:#|<!--|//)\s*rules:\s*allow\s+([\w-]+)\s+--(?!>)\s*(?!-->)\S")


class Hit(NamedTuple):
    path: str
    line: int
    rule: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule} {self.message}"


def tracked(*patterns: str) -> list[str]:
    """Files git tracks or would add (same approach as build_agent_index)."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", *patterns],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted(p for p in out.splitlines() if (ROOT / p).is_file())


def allowed(lines: list[str], line: int, rule: str) -> bool:
    """Whether line ``line`` (1-based) or the one above carries an allow pragma for ``rule``."""
    for number in (line, line - 1):
        if 1 <= number <= len(lines):
            match = PRAGMA_RE.search(lines[number - 1])
            if match and match.group(1) == rule:
                return True
    return False


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _walk_local(nodes: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """Walk ``nodes`` without entering nested functions, lambdas or classes."""
    nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    stack = [node for node in nodes if not isinstance(node, nested)]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(child for child in ast.iter_child_nodes(node) if not isinstance(child, nested))


# ── exc-in-response ──────────────────────────────────────────────────────────


def _is_broad(node: ast.expr | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Tuple):
        return any(_is_broad(item) for item in node.elts)
    return _name(node) in BROAD_EXCEPTIONS


def _leaks(node: ast.AST, tainted: set[str], aliases: frozenset[str] = frozenset()) -> bool:
    """Whether ``node`` renders one of the ``tainted`` names as text, or
    holds one of the ``aliases`` (names already bound to that text)."""

    def is_tainted(expr: ast.AST) -> bool:
        return isinstance(expr, ast.Name) and expr.id in tainted

    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in aliases:
            return True
        if isinstance(sub, ast.FormattedValue) and is_tainted(sub.value):
            return True
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name) and sub.func.id in ("str", "repr") and sub.args:
                if is_tainted(sub.args[0]):
                    return True
            if isinstance(sub.func, ast.Attribute) and sub.func.attr == "format":
                if any(is_tainted(arg) for arg in sub.args) or any(is_tainted(k.value) for k in sub.keywords):
                    return True
        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.Mod):
            right = sub.right
            items = right.elts if isinstance(right, ast.Tuple) else [right]
            if any(is_tainted(item) for item in items):
                return True
    return False


def _is_route(func: ast.FunctionDef | ast.AsyncFunctionDef, methods: set[str]) -> bool:
    return any(
        isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr in methods
        for dec in func.decorator_list
    )


def check_exc_in_response(path: str, source: str) -> list[Hit]:
    tree = ast.parse(source)
    hits: list[Hit] = []
    seen: set[int] = set()
    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for func in funcs:
        route = _is_route(func, ROUTE_METHODS)
        for handler in _walk_local(func.body):
            if not isinstance(handler, ast.ExceptHandler) or not handler.name or not _is_broad(handler.type):
                continue
            body = list(_walk_local(handler.body))
            # One level of aliasing: ``msg = str(e)`` / ``msg = f"...{e}"``.
            tainted = {handler.name}
            grew = True
            while grew:
                grew = False
                for node in body:
                    if isinstance(node, ast.Assign) and _leaks(node.value, tainted):
                        for target in node.targets:
                            if isinstance(target, ast.Name) and target.id not in tainted:
                                tainted.add(target.id)
                                grew = True
            aliases = frozenset(tainted - {handler.name})
            for node in body:
                sink = ""
                if not isinstance(node, (ast.Call, ast.Return)):
                    continue
                if isinstance(node, ast.Call):
                    callee = _name(node.func)
                    if callee == "HTTPException" or callee.endswith("Response"):
                        values = [*node.args, *(k.value for k in node.keywords)]
                        if any(_leaks(value, tainted, aliases) for value in values):
                            sink = callee
                elif route and isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
                    if _leaks(node.value, tainted, aliases):
                        sink = "the returned dict"
                if sink and node.lineno not in seen:
                    seen.add(node.lineno)
                    hits.append(
                        Hit(
                            path,
                            node.lineno,
                            "exc-in-response",
                            f"exception text from a broad except reaches {sink}; "
                            "return a generic message and log the details",
                        )
                    )
    return hits


# ── ws-accept-before-auth ────────────────────────────────────────────────────


def check_ws_accept(path: str, source: str) -> list[Hit]:
    tree = ast.parse(source)
    hits: list[Hit] = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) or not _is_route(func, {"websocket"}):
            continue
        calls = sorted(
            (n for n in _walk_local(func.body) if isinstance(n, ast.Call)),
            key=lambda n: (n.lineno, n.col_offset),
        )
        for call in calls:
            if _name(call.func) in WS_AUTH_CALLS:
                break
            if isinstance(call.func, ast.Attribute) and call.func.attr == "accept":
                hits.append(
                    Hit(
                        path,
                        call.lineno,
                        "ws-accept-before-auth",
                        f"{func.name} accepts the WebSocket before verify_ws_session checks the session cookie",
                    )
                )
                break
    return hits


# ── device-link ──────────────────────────────────────────────────────────────


def check_device_link(path: str, source: str) -> list[Hit]:
    if path == DEVICE_PATH_TS:
        return []
    return [
        Hit(
            path,
            number,
            "device-link",
            "builds a device page path by hand; use DeviceLink (components/DeviceLink.tsx) or devicePath (lib/devicePath.ts)",
        )
        for number, line in enumerate(source.splitlines(), 1)
        if DEVICE_LINK_RE.search(line)
    ]


# ── migrations ───────────────────────────────────────────────────────────────

_UNRESOLVED = "__unresolved__"
_ALTER_RE = re.compile(r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?\"?(\w+)\"?(.*?)(?:;|$)", re.I | re.S)
_ADD_COLUMN_RE = re.compile(r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(\w+)", re.I)
_DROP_COLUMN_RE = re.compile(r"DROP\s+COLUMN\s+(?:IF\s+EXISTS\s+)?\"?(\w+)", re.I)
_RENAME_COLUMN_RE = re.compile(r"RENAME\s+COLUMN\s+\"?(\w+)", re.I)
_DROP_TABLE_RE = re.compile(r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?\"?(\w+)", re.I)
_RENAME_TABLE_RE = re.compile(r"^\s*RENAME\s+TO\b", re.I)
_CREATE_TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(\w+)\"?\s*\(", re.I)
_CONSTRAINT_WORDS = {"PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "CONSTRAINT", "EXCLUDE"}
_MAX_RENDERINGS = 256
# Migrations 0033-0176 added about 100 columns in the migration only. That
# works (those migrations run on a fresh database too) but breaks the AGENTS.md
# rule; they predate this check and are not rechecked. Migrations 1-32 are the
# baseline the runner marks applied without running, so their columns must be
# in SCHEMA, and every migration from 0177 on follows the rule.
LEGACY_MIGRATIONS = range(33, 177)


def schema_columns(schema_sql: str) -> dict[str, set[str]]:
    """Table name -> column names of every ``CREATE TABLE`` in ``schema_sql``."""
    sql = re.sub(r"--[^\n]*", "", schema_sql)
    tables: dict[str, set[str]] = {}
    for match in _CREATE_TABLE_RE.finditer(sql):
        depth, start, items, end = 1, match.end(), [], match.end()
        for index in range(match.end(), len(sql)):
            char = sql[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    end = index
                    break
            elif char == "," and depth == 1:
                items.append(sql[start:index])
                start = index + 1
        items.append(sql[start:end])
        table = match.group(1).lower()
        if table == _UNRESOLVED:
            continue  # a migration f-string whose table name is not statically known
        columns = tables.setdefault(table, set())
        for item in items:
            words = item.split()
            if words and words[0].upper() not in _CONSTRAINT_WORDS:
                columns.add(words[0].strip('"').lower())
    return tables


def _module_constants(tree: ast.Module) -> dict[str, object]:
    consts: dict[str, object] = {}
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target, value = node.target, node.value
        if isinstance(target, ast.Name) and value is not None:
            literal = _literal(value, consts)
            if literal is not None:
                consts[target.id] = literal
    return consts


def _literal(node: ast.expr, consts: dict[str, object]) -> object:
    if isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id]
    try:
        return ast.literal_eval(node)
    except ValueError:
        # Keep static fields in a sequence even when its other fields are
        # dynamic (e.g. a table name next to f-string column definitions).
        if isinstance(node, ast.Tuple):
            return tuple(_literal(item, consts) for item in node.elts)
        if isinstance(node, ast.List):
            return [_literal(item, consts) for item in node.elts]
        return None


def _bind(target: ast.expr, value: object, name: str) -> tuple[bool, object]:
    """Value ``name`` takes when ``value`` is unpacked into ``target``."""
    if isinstance(target, ast.Name):
        return target.id == name, value
    if isinstance(target, ast.Tuple) and isinstance(value, (tuple, list)) and len(value) == len(target.elts):
        for sub_target, sub_value in zip(target.elts, value, strict=True):
            found, bound = _bind(sub_target, sub_value, name)
            if found:
                return True, bound
    return False, None


def _values_of(name: str, scope: list[ast.stmt], consts: dict[str, object]) -> list[object] | None:
    """The values ``name`` can take inside ``scope``: a loop over a literal or
    constant, an unpacked constant, or a module constant."""
    for node in _walk_local(scope):
        if isinstance(node, ast.For):
            iterable = node.iter
            if isinstance(iterable, ast.Call) and isinstance(iterable.func, ast.Attribute):
                if iterable.func.attr == "items":
                    mapping = _literal(iterable.func.value, consts)
                    items = list(mapping.items()) if isinstance(mapping, dict) else None
                else:
                    items = None
            else:
                literal = _literal(iterable, consts)
                items = list(literal) if isinstance(literal, (tuple, list, dict)) else None
            if items is None:
                continue
            values = [bound for found, bound in (_bind(node.target, item, name) for item in items) if found]
            if values:
                return values
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            found, bound = _bind(node.targets[0], _literal(node.value, consts), name)
            if found and bound is not None:
                return [bound]
    if name in consts:
        return [consts[name]]
    return None


def _render(node: ast.JoinedStr, scope: list[ast.stmt], consts: dict[str, object]) -> list[str]:
    options: list[list[str]] = []
    for part in node.values:
        if isinstance(part, ast.Constant):
            options.append([str(part.value)])
        elif isinstance(part, ast.FormattedValue):
            values = _values_of(part.value.id, scope, consts) if isinstance(part.value, ast.Name) else None
            options.append([_UNRESOLVED if v is None else str(v) for v in values] if values else [_UNRESOLVED])
    return ["".join(combo) for combo in itertools.islice(itertools.product(*options), _MAX_RENDERINGS)]


def migration_sql(source: str) -> list[tuple[int, str]]:
    """(line, SQL text) for each string in a migration, f-strings rendered
    with the loop or constant values they interpolate where that is static."""
    tree = ast.parse(source)
    consts = _module_constants(tree)
    docstrings = {
        id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    out: list[tuple[int, str]] = []
    in_fstring: set[int] = set()

    def visit(node: ast.AST, scope: list[ast.stmt]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = node.body
        if isinstance(node, ast.JoinedStr):
            in_fstring.update(id(part) for part in node.values)
            out.extend((node.lineno, text) for text in _render(node, scope, consts))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in docstrings and id(node) not in in_fstring:
                out.append((node.lineno, node.value))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, tree.body)
    return out


def _number(path: str) -> int:
    return int(Path(path).name.split("_", 1)[0])


def check_migrations(migrations: dict[str, str], schema_sql: str, legacy: range = LEGACY_MIGRATIONS) -> list[Hit]:
    """``migrations``: path -> source of each ``NNNN_name.py`` migration;
    ``legacy``: migration numbers whose added columns are not checked."""
    hits: list[Hit] = []
    numbers: dict[int, str] = {}
    for path in sorted(migrations):
        number = _number(path)
        if number in numbers:
            hits.append(Hit(path, 1, "migration-number-unique", f"shares number {number:04d} with {numbers[number]}"))
        numbers.setdefault(number, path)

    added: list[tuple[str, int, str, str]] = []
    retired_columns: set[tuple[str, str]] = set()
    retired_tables: set[str] = set()
    for path, source in sorted(migrations.items()):
        for line, sql in migration_sql(source):
            retired_tables.update(t.lower() for t in _DROP_TABLE_RE.findall(sql))
            for alter in _ALTER_RE.finditer(sql):
                table, clause = alter.group(1).lower(), alter.group(2)
                if _RENAME_TABLE_RE.match(clause):
                    retired_tables.add(table)
                for regex in (_DROP_COLUMN_RE, _RENAME_COLUMN_RE):
                    retired_columns.update((table, c.lower()) for c in regex.findall(clause))
                added.extend((path, line, table, c.lower()) for c in _ADD_COLUMN_RE.findall(clause))

    tables = schema_columns(schema_sql)
    seen: set[tuple[str, int, str, str]] = set()
    for path, line, table, column in added:
        if (path, line, table, column) in seen or _number(path) in legacy:
            continue
        seen.add((path, line, table, column))
        if _UNRESOLVED.lower() in (table, column):
            hits.append(
                Hit(
                    path,
                    line,
                    "migration-column-in-schema",
                    "ADD COLUMN with a table or column this check cannot resolve; "
                    "write it literally or loop over a module-level constant",
                )
            )
        elif table in retired_tables or (table, column) in retired_columns:
            continue
        elif column not in tables.get(table, set()):
            hits.append(
                Hit(
                    path,
                    line,
                    "migration-column-in-schema",
                    f"{table}.{column} is added here but missing from the base SCHEMA in {DATABASE_PY}",
                )
            )
    return hits


def schema_sql(source: str) -> str:
    """The database module's base SCHEMA, without importing database code."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SCHEMA" for t in node.targets):
            value = ast.literal_eval(node.value)
            if isinstance(value, str):
                return value
    raise SystemExit(f"{DATABASE_PY}: no string SCHEMA assignment found")


# ── docs: doc-name, doc-size ─────────────────────────────────────────────────

FRONTEND_DIR = "netcontrol/static/frontend/"
GENERATED_DIR = "agent-index/generated/"
BUILD_INDEX = "python tools/build_agent_index.py"
# Byte limits (LF line endings, so a Windows checkout measures the same).
ROOT_CLAUDE_LIMIT = 4096
CLAUDE_LIMIT = 2048
SKILL_LIMIT = 3072
GUIDE_LIMIT = 20480

_FENCE_RE = re.compile(r"[ \t]{0,3}(```|~~~)")
_TICK_RE = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SKILL_PATH_RE = re.compile(r"\.claude/skills/([^/]+)/SKILL\.md")
_SKILL_SLUG = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+"
_SKILL_REF_RE = re.compile(rf"(?<![\w/-])({_SKILL_SLUG})`?\s+skill\b", re.IGNORECASE)
_FILE_EXT_RE = re.compile(
    r"\.(?:py|pyi|ts|tsx|js|mjs|cjs|jsx|md|json|ya?ml|toml|txt|css|sh|ps1|ini|cfg|html|j2|sql|lock|csv|xlsx)$"
)
# A bare file name (no ``/``) is checked only for source and config files:
# ``auth.json`` or ``result.json`` are files a running system writes.
_SOURCE_EXT_RE = re.compile(r"\.(?:py|ts|tsx|js|mjs|cjs|jsx|md|css|sh|ps1|ya?ml|toml|ini|cfg|html)$")
_LINE_SUFFIX_RE = re.compile(r"(?:::\w+|:\d+(?:-\d+)?)$")  # ``file.py::test_x``, ``file.py:12``
_IDENT_TOKEN_RE = re.compile(r"@?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?:\(\))?")
_WORD_RE = re.compile(r"[A-Za-z_]\w*")
_SNAKE_RE = re.compile(r"_?[a-z][a-z0-9]*(?:_[a-z0-9]+)+|_[a-z]\w*")
# camelCase or PascalCase with an inner capital followed by a lowercase letter
# or digit: ``useConfigBackups``, ``BackupModal``; not ``useX`` or ``vX`` (placeholders).
_CAMEL_RE = re.compile(r"[a-z][a-z0-9]*[A-Z][a-z0-9]\w*|[A-Z][a-z0-9]+[A-Z][a-z0-9]\w*")
# Not names: commands and flags, URLs and URL paths, shell variables,
# key=value, quoted text, ranges, file extensions and dotfiles (``.ts``, ``.env``).
_NOT_A_NAME_RE = re.compile(r"\s|://|^[-$/~#+\\]|[=|\"',;{}]|\.\.\.|^\.[\w-]+$")


class DocToken(NamedTuple):
    line: int
    text: str
    struck: bool  # written ~~`like this`~~: a name that is gone on purpose


def doc_lines(text: str) -> Iterator[tuple[int, str]]:
    """Numbered Markdown lines, outside fences and with HTML comments blanked out."""
    text = _HTML_COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    fence = ""
    for number, line in enumerate(text.split("\n"), 1):
        opened = _FENCE_RE.match(line)
        if fence:
            if opened and opened.group(1) == fence:
                fence = ""
            continue
        if opened:
            fence = opened.group(1)
            continue
        yield number, line


def backtick_tokens(text: str) -> list[DocToken]:
    """Inline code spans, shared by ``doc-name`` and ``tools/verify.py``."""
    tokens: list[DocToken] = []
    for number, line in doc_lines(text):
        for match in _TICK_RE.finditer(line):
            token = match.group(2).strip()
            if token:
                struck = line[: match.start()].endswith("~~")
                tokens.append(DocToken(number, token, struck))
    return tokens


def doc_files(paths: Iterable[str]) -> list[str]:
    """The hand-written docs among ``paths``: agent-index guides, every ``CLAUDE.md``, skills, ``AGENTS.md``."""
    docs = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        if (
            (path.startswith("agent-index/") and path.endswith(".md") and not path.startswith(GENERATED_DIR))
            or name == "CLAUDE.md"
            or _SKILL_PATH_RE.fullmatch(path)
            or path == "AGENTS.md"
        ):
            docs.append(path)
    return sorted(docs)


class Known(NamedTuple):
    """What a doc may name: repo paths (files and their folders) and code identifiers."""

    paths: frozenset[str]
    names: frozenset[str]
    basenames: frozenset[str] = frozenset()
    ignored: Callable[[str], bool] = lambda path: False  # a git-ignored local path (``.venv/``)


_PY_DOCSTRING_RE = re.compile(r"(\"\"\"|''')[\s\S]*?\1")
_PY_COMMENT_RE = re.compile(r"#[^\n]*")


def python_names(source: str) -> set[str]:
    """Identifier-shaped words of Python code and its one-line strings.

    Comments and triple-quoted strings (docstrings, and long SQL or help text)
    are left out, so a name only prose mentions does not count. A regex, not
    the AST: walking every tree costs most of the rule check's time.
    """
    return set(_WORD_RE.findall(_PY_COMMENT_RE.sub("", _PY_DOCSTRING_RE.sub("", source))))


def script_names(source: str) -> set[str]:
    """Identifier-shaped words of TypeScript / JavaScript code and its strings (no comments)."""
    comments: list[tuple[int, int]] = []
    mask(source, comments)
    chars = list(source)
    for start, end in comments:
        chars[start:end] = " " * (end - start)
    return set(_WORD_RE.findall("".join(chars)))


def known_names(files: list[str]) -> Known:
    """Every tracked path, its folders, and the names the Python and TypeScript code uses."""
    paths: set[str] = set()
    names: set[str] = set()
    for path in files:
        parts = path.split("/")
        paths.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
        names.update(_WORD_RE.findall(parts[-1].split(".", 1)[0]))
        if path.endswith(".py"):
            names |= python_names(_read(path))
        elif re.search(r"\.(?:tsx?|m?js|jsx)$", path):
            names |= script_names(_read(path))
    built = GENERATED_DIR.rstrip("/") in paths

    def ignored(path: str) -> bool:
        # A built index is checked like tracked files, although Git ignores it.
        return not built if _in_generated(path) else _git_ignored(path)

    return Known(frozenset(paths), frozenset(names), frozenset(p.rsplit("/", 1)[-1] for p in files), ignored)


def generated_files() -> list[str]:
    """This checkout's built index maps (Git does not track them); empty before the first build."""
    return sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / GENERATED_DIR).rglob("*") if p.is_file())


def _in_generated(path: str) -> bool:
    return f"{path}/".startswith(GENERATED_DIR)


def _git_ignored(path: str) -> bool:
    result = subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT, capture_output=True)
    return result.returncode == 0


def _normalize(path: str) -> str | None:
    """``path`` with ``.`` and ``..`` folded, or None when it climbs out of the repo."""
    out: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(part)
    return "/".join(out)


def _path_pattern(token: str) -> str:
    """A path token as a glob: no ``:line`` suffix or trailing ``/``, ``<placeholder>`` as ``*``; "" if unusable."""
    pattern = re.sub(r"<[^<>/]+>", "*", _LINE_SUFFIX_RE.sub("", token).rstrip("/"))
    return "" if "<" in pattern or ">" in pattern else pattern


def token_targets(doc: str, token: str) -> list[str]:
    """The repo paths a literal path token in ``doc`` may mean, as ``fnmatch`` patterns.

    From the repo root, the doc's folder and the frontend folder; a bare file
    name (no ``/``) may be any file of that name. A glob or ``<placeholder>``
    names a kind of file, not one: none. Used by ``tools/verify.py``.
    """
    pattern = _path_pattern(token)
    if not pattern or not token.isascii() or _NOT_A_NAME_RE.search(token) or any(c in pattern for c in "*?["):
        return []
    if "/" not in pattern:
        return ["*/" + pattern, pattern] if _SOURCE_EXT_RE.search(pattern) else []
    doc_dir = doc.rsplit("/", 1)[0] if "/" in doc else ""
    out: list[str] = []
    for base in ("", doc_dir, FRONTEND_DIR.rstrip("/")):
        full = _normalize(f"{base}/{pattern}")
        if full and full not in out:
            out.append(full)
    return out


def path_exists(doc: str, token: str, known: Known) -> bool | None:
    """Whether the path ``token`` in ``doc`` exists; None when it is not a repo path.

    Tried from the repo root, the doc's folder and the frontend folder (``src/...``).
    ``<placeholder>`` parts and ``*`` / ``?`` match anything. A path whose first
    part is no tracked file or folder is not a repo path (a URL path, ``owner/repo``,
    ``read/write``). A path git ignores (``.venv/Scripts/ruff.exe``, a build
    output) is local, not stale.
    """
    pattern = _path_pattern(token)
    if not pattern:
        return None
    doc_dir = doc.rsplit("/", 1)[0] if "/" in doc else ""
    glob = any(c in pattern for c in "*?[")
    parts = pattern.split("/")
    named = next((i for i, part in enumerate(parts) if part not in ("", ".", "..")), None)
    if named is None:
        return None
    anchored: list[str] = []
    for base in ("", doc_dir, FRONTEND_DIR.rstrip("/")):
        full = _normalize(f"{base}/{pattern}")
        # The first named part must be a tracked file or folder from this base.
        anchor = _normalize(f"{base}/{'/'.join(parts[: named + 1])}")
        if full is None or anchor is None or not (anchor in known.paths or any(c in anchor for c in "*?[")):
            continue
        if glob:
            if any(fnmatch.fnmatchcase(p, full) for p in known.paths):
                return True
        elif full in known.paths:
            return True
        anchored.append(full)
    if not anchored:
        return None
    # For a glob, ask about a file it would match (``deploy/x/*.crt`` -> ``deploy/x/x.crt``).
    return any(known.ignored(re.sub(r"[*?]+|\[[^\]]*\]", "x", full)) for full in anchored)


def _looks_like_code(word: str, call: bool, qualified: bool) -> bool:
    """Whether ``word`` is checked as a code name.

    camelCase and PascalCase always; snake_case only as a call (``run_job()``),
    a private name (``_can_modify``) or part of a dotted name (``jobs.run_job``):
    a bare ``config_backups`` is as often a table, column, setting or database.
    """
    if _CAMEL_RE.fullmatch(word):
        return True
    if _SNAKE_RE.fullmatch(word):
        return call or qualified or word.startswith("_")
    return call and not word.isupper()


def unknown_name(doc: str, token: str, known: Known) -> bool:
    """Whether the backticked ``token`` in ``doc`` names a path or code name that does not exist."""
    if not token.isascii() or _NOT_A_NAME_RE.search(token):
        return False
    bare = _LINE_SUFFIX_RE.sub("", token)
    if "/" in token:
        found = path_exists(doc, token, known)
        # ``netcontrol/cloud_sdk.build_boto3_session``: a module, then a name in it.
        module = re.fullmatch(r"(.+/[^/.]+)\.([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)", bare)
        if found is False and module and not _FILE_EXT_RE.search(bare):
            if path_exists(doc, module.group(1) + ".py", known) is not True:
                return True
            # Checked as ``module.name``: a qualified snake_case name is a code name.
            return unknown_name(doc, f"{module.group(1).rsplit('/', 1)[-1]}.{module.group(2)}", known)
        return found is False
    if _FILE_EXT_RE.search(bare):
        if "<" in bare or ":" in bare or not _SOURCE_EXT_RE.search(bare):
            return False
        return not any(fnmatch.fnmatchcase(name, bare) for name in known.basenames)
    if not _IDENT_TOKEN_RE.fullmatch(token):
        return False
    call = token.endswith("()")
    parts = token.removeprefix("@").removesuffix("()").split(".")
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if _looks_like_code(part, call and last, len(parts) > 1) and part not in known.names:
            return True
    return False


def check_doc_names(path: str, text: str, known: Known) -> list[Hit]:
    hits = []
    for token in backtick_tokens(text):
        if not token.struck and unknown_name(path, token.text, known):
            hits.append(
                Hit(
                    path,
                    token.line,
                    "doc-name",
                    f"`{token.text}` names no file, folder or code name in the repo; fix it, strike it"
                    " (~~`old`~~), or drop the backticks",
                )
            )
    return hits


def check_doc_links(path: str, text: str, known: Known) -> list[Hit]:
    """Check relative inline link destinations, not external URLs or fragment IDs."""
    hits = []
    for number, line in doc_lines(text):
        for match in LINK.finditer(_TICK_RE.sub("", line)):
            # Ignore link labels; these may contain code spans. Check the destination only.
            dest = match[1].partition("#")[0]
            if not dest or EXTERNAL.match(dest):
                continue
            target = resolve_repo_link(dest, path)
            if target not in known.paths and not (_in_generated(target) and known.ignored(target)):
                hits.append(Hit(path, number, "doc-link", f"link to missing repo path {match[1]!r}"))
    return hits


def skill_name(path: str) -> str | None:
    match = _SKILL_PATH_RE.fullmatch(path)
    return match[1] if match else None


def skill_description(path: str, text: str) -> str:
    """Read the repo's flat skill frontmatter, raising on an invalid name or description."""
    name = skill_name(path)
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("expected opening and closing --- for skill frontmatter")
    fields: dict[str, str] = {}
    for line in lines[1 : lines.index("---", 1)]:
        key, sep, value = line.partition(": ")
        if not sep or key not in {"name", "description"} or key in fields:
            raise ValueError("expected one name and one single-line description")
        fields[key] = value.strip()
    if not name or not re.fullmatch(_SKILL_SLUG, name) or fields.get("name") != name:
        raise ValueError("skill name must match its lowercase kebab-case folder")
    description = fields.get("description", "")
    if not description or description[0] in "|>!&*[]{}#'\"%@`" or re.search(r"\s#|:\s|:$", description):
        raise ValueError("expected a non-empty plain single-line description")
    return description


def check_skills(path: str, text: str, names: set[str]) -> list[Hit]:
    hits = []
    if skill_name(path) is not None:
        try:
            skill_description(path, text)
        except ValueError as exc:
            hits.append(Hit(path, 1, "skill-frontmatter", str(exc)))
    for number, line in doc_lines(text):
        for match in _SKILL_REF_RE.finditer(line):
            if match[1] not in names:
                hits.append(Hit(path, number, "skill-ref", f"no recipe named {match[1]!r}"))
    return hits


def doc_size_limit(path: str) -> int | None:
    name = path.rsplit("/", 1)[-1]
    if path == "CLAUDE.md":
        return ROOT_CLAUDE_LIMIT
    if name == "CLAUDE.md":
        return CLAUDE_LIMIT
    if name == "SKILL.md":
        return SKILL_LIMIT
    if path.startswith("agent-index/") and not path.startswith(GENERATED_DIR):
        return GUIDE_LIMIT
    return None


def check_doc_size(path: str, text: str) -> list[Hit]:
    limit = doc_size_limit(path)
    size = len(text.replace("\r\n", "\n").encode("utf-8"))
    if limit is None or size <= limit:
        return []
    return [Hit(path, 1, "doc-size", f"{size} bytes, over the {limit}-byte limit; tighten the text or split it")]


# ── driver ───────────────────────────────────────────────────────────────────


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def run() -> list[Hit]:
    hits: list[Hit] = []
    sources: dict[str, str] = {}
    for path in tracked("netcontrol/*.py", "routes/*.py"):
        sources[path] = _read(path)
        hits += check_exc_in_response(path, sources[path])
        hits += check_ws_accept(path, sources[path])
    migrations = {
        path: source
        for path, source in sources.items()
        if path.startswith(MIGRATIONS_DIR) and re.match(r"\d+_", Path(path).name)
    }
    hits += check_migrations(migrations, schema_sql(sources[DATABASE_PY]))
    for path in tracked(FRONTEND_SRC + "*.ts", FRONTEND_SRC + "*.tsx"):
        sources[path] = _read(path)
        hits += check_device_link(path, sources[path])
    files = tracked()
    docs = doc_files(files)
    if docs:
        generated = generated_files()
        if not generated:
            print(f"note: {GENERATED_DIR} is not built, so names and links there are not checked; run {BUILD_INDEX}")
        known = known_names(files + generated)
        skills = {name for path in docs if (name := skill_name(path)) is not None}
        for path in docs:
            sources[path] = _read(path)
            hits += check_doc_names(path, sources[path], known)
            hits += check_doc_links(path, sources[path], known)
            hits += check_skills(path, sources[path], skills)
            hits += check_doc_size(path, sources[path])
    return [hit for hit in hits if not allowed(sources[hit.path].splitlines(), hit.line, hit.rule)]


def main(argv: list[str] | None = None) -> int:
    if argv:
        print(__doc__)
        return 2
    hits = sorted(run())
    for hit in hits:
        print(hit)
    if hits:
        print(f"{len(hits)} rule violation(s); see tools/check_rules.py for each rule and its pragma.")
        if any("generated/" in hit.message for hit in hits):
            print(f"A name under {GENERATED_DIR} may only mean an old copy: run {BUILD_INDEX} and check again.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
