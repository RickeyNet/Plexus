"""Change-impact map: what else moves when a database table changes (``generated/impact/``).

For each table created in the base schema or a migration (the builder's
``table_origins``) the map lists, first order only:

- the query functions that name it: top-level functions of ``routes/db/*.py``
  and ``routes/database.py`` whose own body (not the module) has the table
  after a table keyword (the builder's ``TABLE_REF``) or as a string argument
  (``_insert("circuits", ...)``), or uses a module-level constant that does;
  a ``CREATE TABLE`` constant such as ``SCHEMA`` is not followed, as it is
  where tables are created, not a query;
- the direct callers of each function in ``netcontrol/``, ``templates/`` and
  ``routes/`` outside the database layer: the imports are resolved with
  ``ast`` (``import routes.database as db``, ``import routes.db.<m> as x``,
  ``from routes.db import <m>``, ``from routes.database`` or
  ``routes.db.<m> import <name>``, at module level or in a function, through
  the facade's star imports and each module's ``__all__``), then the
  references (``db.<name>``, an imported ``<name>``) are found in the source
  text outside comments, docstrings and imports, and named after the enclosing
  top-level function or method (``path:function``); a caller's own callers are
  not followed;
- for a caller that is a registered route handler, its ``METHOD /path``, the
  ``src/api/`` hooks and other ``src/`` code that request it (the
  ``agent_index_hooks`` scan) and the files importing each hook;
- candidate tests: ``tests/`` files whose SQL names the table, that name one
  of its query functions, or whose ``/api/`` literals match a caller's route
  (the index tools' own tests, ``TOOL_TESTS``, left out).

An entry past ``ENTRY_LIMIT`` bytes is collapsed step by step: the importing
files are dropped, then callers and query functions are counted per file
with the first few names, then only the files with the most are listed.
Query functions and collapsed callers take one line per file, so a grep with
context lines returns each in full. ``full_entry`` renders an entry with
nothing left out (``tools/build_agent_index.py --impact <table>``).
``tools/build_agent_index.py`` collects with ``impact_entries`` (from the table
origins, routes, file lists, ``read`` and ``TABLE_REF``), then renders with
``impact_maps`` or ``full_entry``, which also take the hook scan.
"""

from __future__ import annotations

import ast
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import NamedTuple

from agent_index_hooks import CONSUMERS_SHOWN, RouteIndex, Scan, short
from agent_index_routes import Route, dotted, import_source, parse
from check_rules import DATABASE_PY
from outline import line_starts

Read = Callable[[str], str]
SplitMap = Callable[..., dict[str, str]]  # ``split_map(folder, title, intro, blocks, areas)``
Block = tuple[str, list[str]]  # a ``##`` heading and its lines
Function = tuple[str, str]  # file, top-level function (``Class.method`` for a method)
Served = Mapping[tuple[str, str], set[Function]]  # (method, ``file:handler``) -> ``src/`` requesters

DB_DIR = "routes/db/"
CALLER_ROOTS = ("netcontrol/", "templates/", "routes/")
FOLDER = "impact"
ENTRY_LIMIT = 2048  # bytes of one rendered entry before it is collapsed
NAMES_SHOWN = 3  # names per file in a collapsed entry
FILES_SHOWN = 6  # files per line once even the per-file counts are too long
HOOKS_SHOWN = 3  # requesters per route once importing files are dropped
LISTED = 6  # routes, hooks and candidate tests in a collapsed list
CREATED_SHOWN = 3  # places a table is created
FULL = -1  # the ``render`` level that leaves nothing out
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
# Tests of the index tools themselves: they name routes and tables as fixtures, not as coverage.
TOOL_TESTS = re.compile(r"tests/test_(agent_index_\w+|build_agent_index|check_rules|verify|stage_tool)\.py")
DDL = re.compile(r"\bCREATE\s+TABLE\b", re.IGNORECASE)
# A string in an argument list, tuple or list: ``_insert("circuits", data)``, ``("a", "b")``.
TABLE_ARGUMENT = re.compile(r"[(,\[]\s*(['\"])(\w+)\1\s*[,)\]]")
# A file that may import the database layer (every absolute form names the package).
LAYER_IMPORT = re.compile(r"\broutes\.(?:database|db)\b|\bfrom\s+routes\s+import\b")
LOCAL_IMPORT = re.compile(r"^[ \t]+(?:from[ \t]+(?:routes\b|\.)|import[ \t]+routes\b)", re.MULTILINE)
# An ``/api/`` path in a test: literal segments and ``{...}`` f-string fields.
API_LITERAL = re.compile(r"/api/(?:[\w.~-]+|\{[^{}\n]*\}|/)*")
FIELD = re.compile(r"\{[^{}]*\}")
WORD = re.compile(r"\w+")

AREAS = {
    "a-c": "Tables from a to c",
    "d-h": "Tables from d to h",
    "i-l": "Tables from i to l",
    "m-o": "Tables from m to o",
    "p-r": "Tables from p to r",
    "s-z": "Tables from s to z",
}

INTRO = (
    "**Discovery only:** indirect callers and dynamic SQL can be missed; tests are candidates, not coverage."
    " Per table, what a change to it moves, first order: where it is created (`base schema` is"
    " `routes.database.SCHEMA`); the `routes/db/` and `routes/database.py` functions that name it (after a"
    " table keyword or as a string argument, in their own body or a module constant they use; dynamically"
    " composed SQL can be missed); their direct callers in `netcontrol/`, `templates/` and `routes/`"
    " (`path:function`, with the query functions each uses; a caller's own callers are not listed); for a"
    " route handler its route, the `src/` code requesting it (as in `hook-endpoints/`) and up to three"
    " files importing each hook. Candidate tests name the table in SQL, a query function or a caller's"
    " route path: a discovery aid, not coverage. An entry past 2 KB drops the importing files, then lists"
    " callers and queries as counts per file (a line each) with the first names and `(+N)`, and its routes"
    " and requesting code on lines of their own. Grep ``^## `<table>`$`` with `-A40`; in"
    " full: `python tools/build_agent_index.py --impact <table>`. For one column, grep it in `routes/db/` and"
    " match the functions."
)


def in_layer(path: str) -> bool:
    return path == DATABASE_PY or path.startswith(DB_DIR)


def area_of(table: str) -> str:
    return next((area for area in AREAS if table[:1] <= area[-1]), list(AREAS)[-1])


def alternatives(names: Iterable[str]) -> str:
    """A regex alternation of ``names``, longest first so a name never stops at a shorter one's end;
    ``(?!)``, which matches nothing, when there are none."""
    return "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n))) or "(?!)"


def first_line(node: ast.stmt) -> int:
    return min([d.lineno for d in getattr(node, "decorator_list", ())] + [node.lineno])


# ── The database layer ────────────────────────────────────────────────────


def function_tables(text: str, tree: ast.Module, table_ref: re.Pattern[str], tables: set[str]) -> dict[str, set[str]]:
    """Top-level function -> the known ``tables`` it names, itself or in a module constant it uses."""
    starts = line_starts(text)
    firsts = [stmt.lineno for stmt in tree.body]

    def statement_at(offset: int) -> int | None:
        line = bisect_right(starts, offset)  # 1-based, as ``outline.line_of``
        index = bisect_right(firsts, line) - 1
        return index if index >= 0 and line <= (tree.body[index].end_lineno or line) else None

    # Top-level statement -> the known tables it names in SQL, and as a string argument.
    sql: dict[int, set[str]] = defaultdict(set)
    words: dict[int, set[str]] = defaultdict(set)
    for pattern, found in ((table_ref, sql), (TABLE_ARGUMENT, words)):
        for match in pattern.finditer(text):
            name = match.group(match.lastindex or 0).lower()
            if name in tables and (index := statement_at(match.start())) is not None:
                found[index].add(name)
    # A constant counts for its SQL only: a set of bare names is a registry (``_INSERT_ID_TABLES``), not a query.
    constants: dict[str, set[str]] = {}
    for index, stmt in enumerate(tree.body):
        if index in sql and isinstance(stmt, ast.Assign | ast.AnnAssign):
            end = stmt.end_lineno or stmt.lineno
            if DDL.search(text, starts[stmt.lineno - 1], starts[end] if end < len(starts) else len(text)):
                continue
            for target in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                if isinstance(target, ast.Name):
                    constants[target.id] = sql[index]
    for index, named in sql.items():
        words[index] = words[index] | named
    if constants:
        for match in re.finditer(rf"(?<![\w.])({alternatives(constants)})\b", text):
            index = statement_at(match.start())
            if index is not None and isinstance(tree.body[index], DEFS):
                words[index] = words[index] | constants[match.group(1)]
    return {stmt.name: words[i] for i, stmt in enumerate(tree.body) if isinstance(stmt, DEFS) and words.get(i)}


def exported(tree: ast.Module) -> list[str] | None:
    """A module's ``__all__`` when it is a literal list or tuple of names."""
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets)
            and isinstance(stmt.value, ast.List | ast.Tuple)
        ):
            return [e.value for e in stmt.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return None


class Layer(NamedTuple):
    """The database layer: what each module's names resolve to, and the tables each function names."""

    modules: dict[str, str]  # dotted module -> file
    names: dict[str, dict[str, Function]]  # dotted module -> name it binds -> the function it is
    tables: dict[Function, set[str]]


def layer(paths: Iterable[str], read: Read, table_ref: re.Pattern[str], tables: set[str]) -> Layer:
    modules = {dotted(p): p for p in paths if in_layer(p)}
    trees = {path: parse(read(path), path, keep=False) for path in modules.values()}
    found: dict[Function, set[str]] = {}
    for path, tree in trees.items():
        for name, named in function_tables(read(path), tree, table_ref, tables).items():
            found[path, name] = named
    names: dict[str, dict[str, Function]] = {}

    def bound(module: str, seen: frozenset[str]) -> dict[str, Function]:
        """The functions ``module`` defines or imports from the layer, by the name it binds (in order)."""
        if module in names:
            return names[module]
        path = modules[module]
        out: dict[str, Function] = {}
        for stmt in trees[path].body:
            if isinstance(stmt, DEFS):
                out[stmt.name] = (path, stmt.name)
            elif isinstance(stmt, ast.ImportFrom) and (source := import_source(stmt, path)) in modules:
                if source in seen:  # a cycle: a domain module importing the facade's own helpers
                    continue
                other = bound(source, seen | {module})
                for alias in stmt.names:
                    if alias.name == "*":
                        public = exported(trees[modules[source]])
                        out.update(
                            (n, f)
                            for n, f in other.items()
                            if (n in public if public is not None else not n.startswith("_"))
                        )
                    elif alias.name in other:
                        out[alias.asname or alias.name] = other[alias.name]
        names[module] = out
        return out

    for module in sorted(modules):
        bound(module, frozenset({module}))
    return Layer(modules, names, found)


# ── Callers ───────────────────────────────────────────────────────────────


class Aliases(NamedTuple):
    modules: dict[str, str]  # local name or dotted chain -> layer module
    functions: dict[str, Function]  # local name -> the layer function it is


def aliases(imports: Iterable[ast.stmt], path: str, db: Layer, base: Aliases | None = None) -> Aliases:
    """The layer modules and functions ``imports`` bind in ``path``, added to a copy of ``base``."""
    out = Aliases(dict(base.modules), dict(base.functions)) if base else Aliases({}, {})
    for stmt in imports:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name in db.modules:
                    out.modules[alias.asname or alias.name] = alias.name
        elif isinstance(stmt, ast.ImportFrom):
            source = import_source(stmt, path)
            for alias in stmt.names:
                local = alias.asname or alias.name
                if f"{source}.{alias.name}" in db.modules:
                    out.modules[local] = f"{source}.{alias.name}"
                elif source in db.modules and alias.name in db.names[source]:
                    out.functions[local] = db.names[source][alias.name]
    return out


def module_imports(tree: ast.Module) -> Iterator[ast.stmt]:
    """Import statements outside functions and classes (``if`` and ``try`` blocks included)."""
    stack: list[ast.stmt] = list(tree.body)
    while stack:
        stmt = stack.pop()
        if isinstance(stmt, ast.Import | ast.ImportFrom):
            yield stmt
        elif not isinstance(stmt, (*DEFS, ast.ClassDef)):
            for field in ("body", "orelse", "finalbody"):
                stack += getattr(stmt, field, [])
            for handler in getattr(stmt, "handlers", []):
                stack += handler.body


def docstring_lines(nodes: Iterable[ast.AST]) -> Iterator[int]:
    """The lines of the docstring each of ``nodes`` (a module, class or function) opens with."""
    for node in nodes:
        body = getattr(node, "body", None)
        if body and isinstance(doc := body[0], ast.Expr) and isinstance(doc.value, ast.Constant):
            if isinstance(doc.value.value, str):
                yield from range(doc.lineno, (doc.end_lineno or doc.lineno) + 1)


class Units:
    """The top-level functions and methods of a module, found by line."""

    def __init__(self, tree: ast.Module):
        self.spans: list[tuple[int, int, str, ast.AST]] = []  # first line, last line, name, node
        self.classes: list[tuple[int, int, str]] = []
        for stmt in tree.body:
            if isinstance(stmt, DEFS):
                self.spans.append((first_line(stmt), stmt.end_lineno or stmt.lineno, stmt.name, stmt))
            elif isinstance(stmt, ast.ClassDef):
                self.classes.append((first_line(stmt), stmt.end_lineno or stmt.lineno, stmt.name))
                for item in stmt.body:
                    if isinstance(item, DEFS):
                        name = f"{stmt.name}.{item.name}"
                        self.spans.append((first_line(item), item.end_lineno or item.lineno, name, item))
        self.spans.sort(key=lambda span: span[0])
        self.firsts = [span[0] for span in self.spans]

    def at(self, line: int) -> tuple[str, ast.AST | None]:
        """The function or method around ``line``; else its class, or ``(module)``."""
        index = bisect_right(self.firsts, line) - 1
        if index >= 0 and line <= self.spans[index][1]:
            return self.spans[index][2], self.spans[index][3]
        return next((name for first, last, name in self.classes if first <= line <= last), "(module)"), None


def file_calls(path: str, text: str, tree: ast.Module, db: Layer) -> dict[str, set[Function]]:
    """Function or method -> the layer functions it references (called or passed)."""
    imports = list(module_imports(tree))
    top = aliases(imports, path, db)
    units = Units(tree)
    starts = line_starts(text)
    local: dict[str, Aliases] = {}
    for match in LOCAL_IMPORT.finditer(text):
        name, node = units.at(bisect_right(starts, match.start()))
        if node is not None and name not in local:
            found = [n for n in ast.walk(node) if isinstance(n, ast.Import | ast.ImportFrom)]
            imports += found
            local[name] = aliases(found, path, db, top)
    modules = set(top.modules).union(*(a.modules for a in local.values()))
    functions = set(top.functions).union(*(a.functions for a in local.values()))
    if not modules and not functions:
        return {}
    skip = {line for stmt in imports for line in range(stmt.lineno, (stmt.end_lineno or stmt.lineno) + 1)}
    skip.update(docstring_lines([tree, *(span[3] for span in units.spans), *ast.iter_child_nodes(tree)]))
    # Both groups always exist; a name list that is empty matches nothing (``(?!)``). The name must not
    # follow a word character or a dot, checked below: a leading lookbehind makes the scan twice as slow.
    pattern = rf"(?P<module>{alternatives(modules)})\s*\.\s*(?P<attr>\w+)|(?P<function>{alternatives(functions)})\b"
    out: dict[str, set[Function]] = defaultdict(set)
    for match in re.finditer(pattern, text):
        start = match.start()
        if start and (text[start - 1].isalnum() or text[start - 1] in "_."):
            continue
        line = bisect_right(starts, start)  # 1-based, as ``outline.line_of``
        if line in skip or "#" in text[starts[line - 1] : start]:
            continue
        name, _ = units.at(line)
        names = local.get(name, top)
        if match["module"] is not None:
            module = names.modules.get(match["module"])
            target = db.names[module].get(match["attr"]) if module else None
        else:
            target = names.functions.get(match["function"])
        if target is not None:
            out[name].add(target)
    return out


def callers(paths: Iterable[str], read: Read, db: Layer) -> dict[Function, set[Function]]:
    """Layer function -> the (file, function) outside the layer that reference it."""
    out: dict[Function, set[Function]] = defaultdict(set)
    for path in paths:
        if not path.endswith(".py") or not path.startswith(CALLER_ROOTS) or in_layer(path):
            continue
        text = read(path)
        if "routes" not in text or not LAYER_IMPORT.search(text):
            continue
        try:
            tree = parse(text, path, keep=False)
        except SyntaxError:
            continue
        for unit, targets in file_calls(path, text, tree, db).items():
            for target in targets:
                out[target].add((path, unit))
    return out


# ── Routes, hooks and tests ───────────────────────────────────────────────


def requesters(hooks: Scan) -> dict[tuple[str, str], set[Function]]:
    """(method, ``file:handler``) -> the ``src/`` functions whose requests it serves."""
    out: dict[tuple[str, str], set[Function]] = defaultdict(set)
    for row in [*hooks.rows, *hooks.outside]:
        for request in row.requests:
            for handler in request.handlers:
                method, _, target = handler.rpartition(" ")  # a link no GET serves: "METHOD file:function"
                out[method or request.method or "GET", target].add((row.module, row.name or "(module)"))
    return out


class Mentions(NamedTuple):
    """The test files that name each thing."""

    tables: dict[str, set[str]]  # table (lower case) after a table keyword
    names: dict[str, set[str]]  # a query function's name, as an identifier
    handlers: dict[str, set[str]]  # ``file:function`` of a route an ``/api/`` literal matches (any method)


def mentions(
    paths: Iterable[str], read: Read, table_ref: re.Pattern[str], index: RouteIndex, names: set[str]
) -> Mentions:
    out = Mentions(defaultdict(set), defaultdict(set), defaultdict(set))
    served: dict[str, list[str]] = {}
    for path in paths:
        text = read(path)
        for literal in set(API_LITERAL.findall(text)):
            url = FIELD.sub("{x}", literal)
            if url not in served:
                served[url] = [h for method in index.by_method for h in index.match(method, url, loose=False)]
            for handler in served[url]:
                out.handlers[handler].add(path)
        for table in table_ref.findall(text):
            out.tables[table.lower()].add(path)
        for name in names.intersection(WORD.findall(text)):
            out.names[name].add(path)
    return out


# ── Output ────────────────────────────────────────────────────────────────


class Entry(NamedTuple):
    table: str
    created: list[str]
    queries: list[Function]
    callers: dict[Function, list[str]]  # caller -> the query functions it uses
    routes: dict[Function, list[Route]]  # caller -> its registered routes
    tests: list[str]  # most matches first


def listed(items: list[str], shown: int | None = None) -> str:
    shown = len(items) if shown is None else shown
    more = f" (+{len(items) - shown})" if len(items) > shown else ""
    return ", ".join(items[:shown]) + more


def per_file(items: Iterable[Function], shown: int | None, files: int | None = None) -> list[str]:
    """One ``  - file: names`` line per file. With ``shown``, ``file`` (count): the first names (+N);
    with ``files``, the files with the most names only, then a (+N files) line."""
    by_file: dict[str, list[str]] = defaultdict(list)
    for path, name in items:
        by_file[path].append(name)
    order = sorted(by_file, key=lambda p: (-len(by_file[p]), p)) if files else sorted(by_file)
    out = []
    for path in order[:files]:
        names = sorted(set(by_file[path]))
        count = f" ({len(names)})" if shown is not None and len(names) > shown else ""
        out.append(f"  - `{path}`{count}: {listed([f'`{n}`' for n in names], shown)}")
    if files and len(order) > files:
        out.append(f"  - (+{len(order) - files} files)")
    return out


def requested(route: Route, caller: Function, served: Served, hooks: Scan, importers: int | None) -> str:
    """``METHOD /path``, then the ``src/`` code requesting it, with up to ``importers`` files importing
    each hook (``None``: all of them; 0: none, and only the first requesters)."""
    found = sorted(served.get((route.method, f"{caller[0]}:{caller[1]}"), ()))
    text = f"`{route.method} {route.path}`"
    if not found:
        return text
    items = []
    for module, name in found:
        users = [] if importers == 0 else hooks.consumers.get((module, name.split(".")[0]), [])
        shown = [f"`{short(u)}`" for u in users]
        items.append(f"`{short(module)}:{name}`" + (f" (used by {listed(shown, importers)})" if users else ""))
    return f"{text} ← " + listed(items, HOOKS_SHOWN if importers == 0 else None)


def render(entry: Entry, served: Served, hooks: Scan, level: int) -> list[str]:
    """Level ``FULL`` with nothing left out and a line per test; 0 with the long lists cut; 1 without
    importing files; 2 counted per file; 3 only the files with the most."""
    created = entry.created if level == FULL else entry.created[:CREATED_SHOWN]
    lines = [f"- Created in: {', '.join(created)}" + (" …" if len(created) < len(entry.created) else "")]
    shown, files = (NAMES_SHOWN if level >= 2 else None), (FILES_SHOWN if level >= 3 else None)
    if entry.queries:
        lines += [f"- Queries ({len(entry.queries)}):", *per_file(entry.queries, shown, files)]
    else:
        lines.append("- Queries: none found (its SQL may be composed at run time)")
    if not entry.callers:
        lines.append("- Callers: none outside the database layer" if entry.queries else "- Callers: none")
    elif level < 2:
        lines.append(f"- Callers ({len(entry.callers)}):")
        importers = {FULL: None, 0: CONSUMERS_SHOWN}.get(level, 0)
        for caller, used in sorted(entry.callers.items()):
            line = f"  - `{caller[0]}:{caller[1]}` uses " + ", ".join(f"`{n}`" for n in used)
            routes = [requested(r, caller, served, hooks, importers) for r in entry.routes.get(caller, [])]
            lines.append(line + (" · " + "; ".join(routes) if routes else ""))
    else:
        routes = sorted({(r.path, r.method) for c in entry.callers for r in entry.routes.get(c, [])})
        count = len({path for path, _ in entry.callers})
        lines += [f"- Callers ({len(entry.callers)} in {count} files):", *per_file(entry.callers, shown, files)]
        if routes:
            lines.append(f"- Routes ({len(routes)}): {listed([f'`{m} {p}`' for p, m in routes], LISTED)}")
        found = sorted(
            {
                f"`{short(module)}:{name}`"
                for caller, caller_routes in entry.routes.items()
                for route in caller_routes
                for module, name in served.get((route.method, f"{caller[0]}:{caller[1]}"), ())
            }
        )
        if found:
            lines.append(f"- Requested by ({len(found)}): {listed(found, LISTED)}")
    if entry.tests and level == FULL:
        lines += [f"- Candidate tests ({len(entry.tests)}):", *(f"  - `{test}`" for test in entry.tests)]
    elif entry.tests:
        lines.append(f"- Candidate tests: {listed([f'`{t}`' for t in entry.tests], LISTED)}")
    return lines


def entry_lines(entry: Entry, served: Served, hooks: Scan) -> list[str]:
    """The fullest rendering within ``ENTRY_LIMIT`` bytes, else the most collapsed one."""
    for level in range(3):
        lines = render(entry, served, hooks, level)
        if len("\n".join(lines).encode()) <= ENTRY_LIMIT:
            return lines
    return render(entry, served, hooks, 3)


def full_entry(entry: Entry, hooks: Scan) -> list[str]:
    """The entry with nothing left out, however long."""
    return render(entry, requesters(hooks), hooks, FULL)


def impact_entries(
    created: Mapping[str, list[str]],
    routes: Iterable[tuple[str, Route]],
    python: Iterable[str],
    tests: Iterable[str],
    read: Read,
    table_ref: re.Pattern[str],
) -> list[Entry]:
    """An entry per table in ``created`` (one table is enough), from the Python sources and ``tests``."""
    routes = list(routes)
    python = sorted(python)
    tables = {name.lower(): name for name in created}
    db = layer(python, read, table_ref, set(tables))
    used_by = callers(python, read, db)
    handlers: dict[Function, list[Route]] = defaultdict(list)
    for module, route in routes:
        handlers[module, route.handler].append(route)
    tests = [t for t in tests if not TOOL_TESTS.fullmatch(t)]
    tested = mentions(tests, read, table_ref, RouteIndex(routes), {name for _, name in db.tables})
    queries: dict[str, list[Function]] = defaultdict(list)
    for function, named in db.tables.items():
        for table in named:
            queries[tables[table]].append(function)
    out: list[Entry] = []
    for table in sorted(created):
        functions = sorted(queries[table])
        by_caller: dict[Function, set[str]] = defaultdict(set)
        for function in functions:
            for caller in used_by.get(function, ()):
                by_caller[caller].add(function[1])
        caller_routes = {
            caller: sorted(handlers[caller], key=lambda r: (r.path, r.method))
            for caller in by_caller
            if caller in handlers
        }
        # A test scores one per thing it names: the table, each query function, each caller's route.
        score: Counter[str] = Counter(tested.tables.get(table.lower(), ()))
        for name in {name for _, name in functions}:
            score.update(tested.names.get(name, ()))
        for path, name in caller_routes:
            score.update(tested.handlers.get(f"{path}:{name}", ()))
        # A file named after the table first, then the most things named.
        ranked = sorted(score, key=lambda test: (table.lower() not in test.rsplit("/", 1)[-1], -score[test], test))
        used = {caller: sorted(names) for caller, names in by_caller.items()}
        out.append(Entry(table, created[table], functions, used, caller_routes, ranked))
    return out


def impact_maps(found: Iterable[Entry], hooks: Scan, split_map: SplitMap) -> dict[str, str]:
    """The ``impact/`` files for the entries ``found``, long ones collapsed."""
    served = requesters(hooks)
    blocks: list[tuple[str, Block]] = [
        (area_of(entry.table), (f"`{entry.table}`", entry_lines(entry, served, hooks))) for entry in found
    ]
    return split_map(FOLDER, "Change impact", INTRO, blocks, AREAS)
