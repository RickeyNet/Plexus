"""Feature-key and background-loop maps for the agent index.

``feature_keys`` answers "what does feature key X gate, and where is it
enforced?": the registry in ``netcontrol/routes/state.py`` (``_FEATURE_CATALOG``,
the ``FEATURE_FLAGS`` rule, ``DEFAULT_HIDDEN_FEATURES``), the router modules
whose declared dependencies require each key (the ``Route`` objects of
``agent_index_routes``), other backend checks of the key string, and the
frontend nav entries, tabs and helpers that gate on it. A closing "Check"
area lists mechanical mismatches between the registry and those uses.

``background_loops`` lists every long-running background coroutine: each
``async def *_loop`` under ``netcontrol/`` and ``routes/``, plus other
coroutines with a sleeping ``while True`` that are started as tasks; where
each is started; and the source text of its sleep or timeout.

Both read source with ``ast`` and ``re`` only (nothing from ``netcontrol`` is
imported); each file is read and parsed at most once for both maps, and
only the parts of it on lines that can matter are visited.
``tools/build_agent_index.py`` calls ``runtime_maps`` with its file lists,
``read``, ``one_line`` and ``split_map``.
"""

from __future__ import annotations

import ast
import re
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from typing import NamedTuple

from agent_index_features import FRONTEND
from agent_index_routes import Route, Sources, keyword
from outline import line_of, line_starts, mask

Read = Callable[[str], str]
Summary = Callable[..., str]  # ``one_line(text, limit)``
SplitMap = Callable[..., dict[str, str]]  # ``split_map(folder, title, intro, blocks, areas)``
Block = tuple[str, list[str]]  # a ``##`` heading and its lines

BACKEND_ROOTS = ("netcontrol/", "routes/")
STATE_PY = "netcontrol/routes/state.py"
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
# A declared route dependency as the route map renders it.
ROUTE_GATE = re.compile(r"_?(require_feature(?:_method)?)\((['\"])([^'\"]+)\2\)")
# What a feature key or ``<key>.<name>`` permission looks like.
KEY_LIKE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*(?:\.[a-z]+)?")


class Use(NamedTuple):
    """One place a permission string gates something."""

    perm: str  # as written: ``jobs`` or ``jobs.approve``
    path: str
    where: str  # backend: the enclosing function or constant; frontend: the nav entry, tab or helper


# ── Source helpers ────────────────────────────────────────────────────────


def callee(call: ast.Call) -> str:
    """The called name: ``f`` for ``f()`` and for ``x.y.f()``."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def segment(text: str, node: ast.AST) -> str:
    """``node``'s source text on one line; a line break next to a bracket leaves no space."""
    source = (ast.get_source_segment(text, node) or ast.unparse(node)).strip()
    source = re.sub(r"(?<=[(\[{])\s*\n\s*|\s*\n\s*(?=[)\]}])", "", source)
    return " ".join(source.split())


def load(sources: Sources, path: str) -> ast.Module | None:
    try:
        return sources.load(path)
    except SyntaxError, ValueError, ImportError:
        return None


def lines_matching(text: str, pattern: re.Pattern[str]) -> list[int]:
    starts = line_starts(text)
    return sorted({line_of(starts, match.start()) for match in pattern.finditer(text)})


class Python(NamedTuple):
    """The backend Python files' text and one ``Sources`` (parse cache, constants, imports) over them."""

    texts: dict[str, str]
    sources: Sources


def python_files(paths: Iterable[str], read: Read) -> Python:
    python = [p for p in paths if p.endswith(".py") and p.startswith(BACKEND_ROOTS)]
    texts = {p: read(p) for p in python}
    return Python(texts, Sources(python, texts.__getitem__))


def statements(body: list[ast.stmt], scope: str = "") -> Iterator[tuple[str, ast.stmt]]:
    """Every statement with its enclosing function or class, dotted as ``py_spans`` names it."""
    for stmt in body:
        yield scope, stmt
        inner = (f"{scope}.{stmt.name}" if scope else stmt.name) if isinstance(stmt, DEFS) else scope
        for field in ("body", "orelse", "finalbody"):
            yield from statements(getattr(stmt, field, []), inner)
        for block in [*getattr(stmt, "handlers", []), *getattr(stmt, "cases", [])]:
            yield from statements(block.body, inner)


Visit = tuple[ast.AST, str, bool, tuple[ast.AST, ...]]


def visit(tree: ast.Module, lines: list[int]) -> Iterator[Visit]:
    """Each node that spans one of ``lines`` (sorted): (node, enclosing function or class dotted as
    ``py_spans`` names it, "" at module level; whether it is inside a function; its ancestors from
    its statement down). Subtrees on no wanted line are skipped, so a file costs what its matches do."""
    stack: list[Visit] = [(tree, "", False, ())]
    while stack:
        node, scope, local, chain = stack.pop()
        yield node, scope, local, chain
        if isinstance(node, DEFS):
            scope = f"{scope}.{node.name}" if scope else node.name
            local = local or not isinstance(node, ast.ClassDef)
        for child in ast.iter_child_nodes(node):
            first = getattr(child, "lineno", None)
            if first is not None:
                first = min([d.lineno for d in getattr(child, "decorator_list", ())], default=first)
                index = bisect_left(lines, first)
                if index == len(lines) or lines[index] > (getattr(child, "end_lineno", None) or first):
                    continue
            stack.append((child, scope, local, () if isinstance(child, ast.stmt) else (*chain, node)))


def listed(items: list[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f" +{len(items) - limit} more" if len(items) > limit else "")


# ── Feature registry ──────────────────────────────────────────────────────


class FeatureKey(NamedTuple):
    key: str
    label: str
    gateable: bool
    writable: bool
    in_nav: bool
    extras: tuple[str, ...]
    note: str  # the comment above the catalog entry

    @property
    def permissions(self) -> tuple[str, ...]:
        """This key's part of ``FEATURE_FLAGS`` (the rule written in ``state.py``)."""
        if not self.gateable:
            return ()
        write = (f"{self.key}.write",) if self.writable else ()
        return (self.key, *write, *(f"{self.key}.{extra}" for extra in self.extras))


def feature_registry(py: Python) -> tuple[list[FeatureKey], list[str]]:
    """The ``_FEATURE_CATALOG`` entries and ``DEFAULT_HIDDEN_FEATURES`` of ``state.py``."""
    if STATE_PY not in py.texts:
        raise ValueError(f"{STATE_PY} is missing: the feature registry lives there")
    text = py.texts[STATE_PY]
    py.sources.load(STATE_PY)
    values = py.sources.values[STATE_PY]
    catalog, hidden = values.get("_FEATURE_CATALOG"), values.get("DEFAULT_HIDDEN_FEATURES")
    if not isinstance(catalog, ast.List) or hidden is None:
        raise ValueError(f"{STATE_PY}: cannot find _FEATURE_CATALOG and DEFAULT_HIDDEN_FEATURES")
    lines = text.splitlines()
    keys = []
    for node in catalog.elts:
        entry = ast.literal_eval(node)
        above: list[str] = []
        line = node.lineno - 2
        while line >= 0 and lines[line].lstrip().startswith("#"):
            above.insert(0, lines[line].strip().lstrip("#").strip())
            line -= 1
        keys.append(
            FeatureKey(
                entry["key"],
                entry["label"],
                bool(entry["gateable"]),
                bool(entry["writable"]),
                bool(entry["visible_in_nav"]),
                tuple(entry.get("extra_keys", ())),
                " ".join(above),
            )
        )
    return keys, list(ast.literal_eval(hidden))


# ── Backend checks ────────────────────────────────────────────────────────


def strings(sources: Sources, path: str, node: ast.expr, depth: int = 0) -> list[str]:
    """The string constants ``node`` holds, through module constants and collections.

    A value read from the registry module itself (``state.DEFAULT_HIDDEN_FEATURES``) is not a gate.
    """
    value: ast.expr = node
    if isinstance(node, ast.Name | ast.Attribute):
        ref = sources.ref(path, node)
        if ref is not None and ref[0] == STATE_PY:
            return []
        value = sources.expression(path, node)
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return [value.value]
    if depth > 3:
        return []
    if isinstance(value, ast.Tuple | ast.List | ast.Set):
        items = value.elts
    elif isinstance(value, ast.Dict):
        items = [v for v in value.values if v is not None]
    else:
        return []
    return [s for item in items for s in strings(sources, path, item, depth + 1)]


# A ``def`` with a parameter named ``*feature*`` (on lower-cased text; a cheap screen before the AST).
FEATURE_PARAMETER = re.compile(r"\bdef\s+\w+\s*\([^)]*feature")


def feature_parameters(trees: Iterable[ast.Module]) -> dict[str, set[int]]:
    """Function name -> call positions bound to a parameter named ``*feature*``."""
    positions: dict[str, set[int]] = defaultdict(set)
    for tree in trees:
        for _, node in statements(tree.body):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                names = [a.arg for a in [*node.args.posonlyargs, *node.args.args]]
                method = int(bool(names) and names[0] in ("self", "cls"))
                for index, name in enumerate(names):
                    if "feature" in name.lower() and index >= method:
                        positions[node.name].add(index - method)
    return positions


def gate_values(
    node: ast.AST, parent: ast.AST | None, local: bool, params: dict[str, set[int]]
) -> Iterator[tuple[ast.expr, str]]:
    """The expressions ``node`` uses as a feature key, each with a symbol override ("" for none).

    A key passed to a function named ``*feature*`` (``_has_feature``) or to a
    parameter named ``*feature*`` (``ctx.require``), a ``*feature*=`` keyword
    or dict entry, the left side of ``in`` a ``*feature*`` collection, and a
    ``*FEATURE*`` module or class constant. Route dependencies
    (``Depends(require_feature(...))``) are left to the route counts.
    """
    if isinstance(node, ast.Call):
        if isinstance(parent, ast.Call) and callee(parent) in {"Depends", "Security"}:
            return
        name = callee(node)
        if "feature" in name.lower():
            yield from ((arg, "") for arg in [*node.args, *(kw.value for kw in node.keywords)])
            return
        yield from ((arg, "") for index, arg in enumerate(node.args) if index in params.get(name, ()))
        yield from ((kw.value, "") for kw in node.keywords if kw.arg and "feature" in kw.arg.lower())
    elif isinstance(node, ast.Compare):
        if (
            len(node.ops) == 1
            and isinstance(node.ops[0], ast.In | ast.NotIn)
            and "feature" in ast.unparse(node.comparators[0]).lower()
        ):
            yield node.left, ""
    elif isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and isinstance(key.value, str) and "feature" in key.value.lower():
                yield value, ""
    elif isinstance(node, ast.Assign | ast.AnnAssign) and not local and node.value is not None:
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Name) and "feature" in target.id.lower():
                yield node.value, target.id


def backend_checks(py: Python) -> list[Use]:
    """Feature strings in gate positions in backend code, outside the registry and route dependencies."""
    texts, sources = py
    # Lower-cased once: a case-blind match without ``re.IGNORECASE`` (line numbers come from this text).
    lowered = {p: low for p, text in texts.items() if p != STATE_PY and "feature" in (low := text.lower())}
    trees = {p: tree for p in lowered if (tree := load(sources, p)) is not None}
    params = feature_parameters(trees[p] for p in trees if FEATURE_PARAMETER.search(lowered[p]))
    names = "|".join(re.escape(name.lower()) for name in sorted(params))
    wanted = re.compile("feature" + (rf"|\b(?:{names})\s*\(" if names else ""))
    uses: set[Use] = set()
    for path, tree in trees.items():
        for node, scope, local, chain in visit(tree, lines_matching(lowered[path], wanted)):
            for value, symbol in gate_values(node, chain[-1] if chain else None, local, params):
                for perm in strings(sources, path, value):
                    if KEY_LIKE.fullmatch(perm):
                        uses.add(Use(perm, path, symbol or scope or "(module)"))
    return sorted(uses)


# ── Frontend gates ────────────────────────────────────────────────────────

FRONTEND_FIELD = re.compile(r"\b(feature|altFeature|visKey)\s*:\s*('[^'\n]*'|\"[^\"\n]*\"|\[[^\]]*\])")
FRONTEND_HELPER = re.compile(r"\b(canUseFeature|canWriteFeature)\(\s*(['\"])([^'\"]+)\2")
FRONTEND_ACCESS = re.compile(r"\bfeature_access\b[^;]*?\.includes\(\s*(['\"])([^'\"]+)\1")
FRONTEND_HINT = re.compile(r"\b(?:feature|altFeature|visKey)\s*:\s*['\"\[]|can(?:Use|Write)Feature\(|feature_access\b")
QUOTED = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"")
# ``const NAME = ['a', 'b']``, ``{}`` standing for the name a ``...NAME`` spread in a gate uses.
STRING_ARRAY = r"\bconst\s+{}(?:\s*:\s*[^=\n]+)?\s*=\s*\[([^\]]*)\]"
SPREAD = re.compile(r"\.\.\.(\w+)")


def without_comments(text: str) -> tuple[str, str]:
    """``text`` with comments blanked (strings kept), and with strings blanked too (``outline.mask``)."""
    offsets: list[tuple[int, int]] = []
    masked = mask(text, offsets)
    chars = list(text)
    for start, end in offsets:
        for i in range(start, end):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars), masked


def object_around(masked: str, pos: int) -> tuple[int, int]:
    """The ``{...}`` literal that contains offset ``pos`` (the whole text when none)."""
    depth, start = 0, 0
    for i in range(pos - 1, -1, -1):
        if masked[i] == "}":
            depth += 1
        elif masked[i] == "{":
            if depth == 0:
                start = i
                break
            depth -= 1
    depth, end = 0, len(masked)
    for i in range(pos, len(masked)):
        if masked[i] == "{":
            depth += 1
        elif masked[i] == "}":
            if depth == 0:
                end = i
                break
            depth -= 1
    return start, end


def quoted(text: str) -> list[str]:
    return [a or b for a, b in QUOTED.findall(text)]


def frontend_gates(paths: list[str], read: Read) -> list[Use]:
    """Nav entries and tabs gated with ``feature``/``altFeature``/``visKey``, and the gating helpers."""
    raw = {path: read(path) for path in paths}
    texts = {
        path: without_comments(text)
        for path, text in raw.items()
        if ("eature" in text or "visKey" in text) and FRONTEND_HINT.search(text)
    }
    # ``feature: [...CHANGE_LOG_FEATURES]``: the array of strings that name stands for, wherever it is.
    spreads = {
        name
        for code, _ in texts.values()
        for _, value in FRONTEND_FIELD.findall(code)
        for name in SPREAD.findall(value)
    }
    arrays: dict[str, list[str]] = {}
    for name in sorted(spreads):
        pattern = re.compile(STRING_ARRAY.format(re.escape(name)))
        for path in sorted(p for p, text in raw.items() if name in text):
            match = pattern.search(raw[path])
            if match and not QUOTED.sub("", match[1]).replace(",", "").strip():
                arrays[name] = quoted(match[1])
                break
    uses: set[Use] = set()
    for path, (code, masked) in texts.items():
        rel = path.removeprefix(FRONTEND)
        for match in FRONTEND_FIELD.finditer(code):
            field, value = match.groups()
            perms = quoted(value) + [s for name in SPREAD.findall(value) for s in arrays.get(name, [])]
            start, end = object_around(masked, match.start())
            item = code[start:end]
            target = re.search(r"\bto\s*:\s*'([^']+)'", item)
            tab = re.search(r"\bkey\s*:\s*'([^']+)'", item)
            where = f"tab `{tab[1]}`" if tab else f"nav `{target[1]}`" if target else f"`{field}`"
            if field == "visKey":
                where += " visibility"
            uses.update(Use(perm, rel, where) for perm in perms if perm)
        for match in FRONTEND_HELPER.finditer(code):
            helper, _, key = match.groups()
            uses.add(Use(f"{key}.write" if helper == "canWriteFeature" else key, rel, f"`{helper}`"))
        for match in FRONTEND_ACCESS.finditer(code):
            uses.add(Use(match[2], rel, "`feature_access`"))
    return sorted(uses)


# ── Feature-key map ───────────────────────────────────────────────────────

# The feature-key map is a folder: keys by first letter, then the checks.
FEATURE_AREAS = {
    "a-c": "Keys from a to c",
    "d-k": "Keys from d to k",
    "l-o": "Keys from l to o",
    "p-z": "Keys from p to z",
    "check": "Mismatches between the registry and the places that check it",
}

RouteGates = dict[str, dict[str, tuple[set[str], set[str], set[str]]]]


def path_prefix(path: str) -> str:
    """The first two literal segments of a URL path: ``/api/dcim`` for ``/api/dcim/racks/{id}``."""
    parts = []
    for part in [p for p in path.split("/") if p][:2]:
        if part.startswith("{"):
            break
        parts.append(part)
    return "/" + "/".join(parts)


def route_gates(routes: Iterable[tuple[str, Route]]) -> RouteGates:
    """Permission -> router module -> (routes as "METHOD path", gate functions, path prefixes)."""
    out: RouteGates = defaultdict(dict)
    for module, route in routes:
        for dep in route.dependencies:
            match = ROUTE_GATE.fullmatch(dep)
            if match:
                found, gates, prefixes = out[match[3]].setdefault(module, (set(), set(), set()))
                found.add(f"{route.method} {route.path}")
                gates.add(match[1])
                prefixes.add(path_prefix(route.path))
    return out


def by_file(uses: list[Use], key: str, limit: int) -> str:
    """``path``: each place, with its permissions when they are not just ``key``; ..."""
    places: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for use in uses:
        where = use.where if use.where.startswith("`") or " " in use.where else f"`{use.where}`"
        places[use.path][where].append(use.perm)
    out = []
    for path in sorted(places):
        items = [
            where + ("" if perms == [key] else " (" + ", ".join(f"`{p}`" for p in sorted(perms)) + ")")
            for where, perms in sorted(places[path].items())
        ]
        out.append(f"`{path}`: {listed(items, limit)}")
    return "; ".join(out)


def feature_area(key: str) -> str:
    return next(area for area in FEATURE_AREAS if area == "check" or key[0] <= area[-1])


def feature_keys(
    routes: Iterable[tuple[str, Route]],
    py: Python,
    frontend: list[str],
    read: Read,
    summary: Summary,
    split: SplitMap,
) -> dict[str, str]:
    """``feature-keys/``: a block per registry key, then the mismatches found."""
    keys, hidden = feature_registry(py)
    gates = route_gates(routes)
    checks = backend_checks(py)
    ui = frontend_gates(frontend, read)
    blocks: list[tuple[str, Block]] = []
    for entry in sorted(keys):
        key = entry.key
        kind = (
            ("gateable, writable" if entry.writable else "gateable, read only (no `.write`)")
            if entry.gateable
            else "not gateable (nav visibility only)"
        )
        nav = ("in nav" if entry.in_nav else "not in nav") + (", hidden by default" if key in hidden else "")
        perms = ", ".join(f"`{p}`" for p in entry.permissions) or "none"
        lines = [f"- Registry: {kind}; {nav}. Permissions: {perms}."]
        if entry.note:
            lines.append(f"- Note: {summary(entry.note, 160)}")
        rows = []
        for perm in sorted(p for p in gates if p.split(".")[0] == key):
            for module, (found, names, prefixes) in sorted(gates[perm].items()):
                rows.append(
                    f"`{module}` {len(found)} route{'' if len(found) == 1 else 's'}"
                    f" {listed(sorted(f'`{p}`' for p in prefixes), 3)}"
                    f" ({', '.join(f'`{g}`' for g in sorted(names))}{f' `{perm}`' if perm != key else ''})"
                )
        if rows:
            lines.append("- Routes: " + "; ".join(rows))
        if mine := [u for u in checks if u.perm.split(".")[0] == key]:
            lines.append("- Checks: " + by_file(mine, key, 4))
        if mine := [u for u in ui if u.perm.split(".")[0] == key]:
            lines.append("- Frontend: " + by_file(mine, key, 6))
        blocks.append((feature_area(key), (f"`{key}` ({entry.label})", lines)))
    blocks.append(("check", ("Check", feature_mismatches(keys, hidden, gates, checks, ui))))
    return split(
        "feature-keys",
        "Feature keys",
        "What each feature key gates and where it is enforced; grep ``^## `<key>` `` with `-A6`. Registry:"
        f" `_FEATURE_CATALOG` in `{STATE_PY}`. Gateable keys, `<key>.write` when writable and any `extra_keys`"
        " form `FEATURE_FLAGS` (what an access group grants); admins hide nav keys, `DEFAULT_HIDDEN_FEATURES`"
        " on a fresh install; admins and the API token pass every check. **Routes**: router modules whose"
        " declared dependencies (as in `api-routes/`) require the key, with route count and path prefixes;"
        " `require_feature_method` also needs `<key>.write` to change. **Checks**: other backend code testing"
        " the key (a call or parameter named `*feature*`, a `features=` keyword or dict entry, `in` a feature"
        " collection, a `*FEATURE*` constant), by enclosing function. **Frontend**: files under `src/` gating"
        " a nav entry, tab or control on it; the UI only hides, the server enforces.",
        blocks,
        FEATURE_AREAS,
    )


def feature_mismatches(
    keys: list[FeatureKey], hidden: list[str], gates: RouteGates, checks: list[Use], ui: list[Use]
) -> list[str]:
    """Mechanical mismatches between the registry and the places that check it."""
    flags = {perm for entry in keys for perm in entry.permissions}
    nav_keys = {entry.key for entry in keys if entry.in_nav}
    out = [
        f"- `DEFAULT_HIDDEN_FEATURES` names `{key}`, not a nav key of the catalog."
        for key in hidden
        if key not in nav_keys
    ]
    for perm in sorted(set(gates) - flags):
        modules = ", ".join(f"`{m}`" for m in sorted(gates[perm]))
        out.append(f"- Route dependencies require `{perm}`, which is not in `FEATURE_FLAGS`: {modules}.")
    for use in [*checks, *ui]:
        visibility = use.where.endswith(" visibility")
        if use.perm not in (nav_keys if visibility else flags):
            known = "a nav key of the catalog" if visibility else "in `FEATURE_FLAGS`"
            out.append(f"- `{use.perm}` is checked in `{use.path}` ({use.where}) but is not {known}.")
    enforced = set(gates) | {use.perm for use in checks}
    method = {
        perm for perm, modules in gates.items() if any("require_feature_method" in g for _, g, _ in modules.values())
    }
    for entry in keys:
        for perm in entry.permissions:
            if perm not in enforced and not (perm == f"{entry.key}.write" and entry.key in method):
                out.append(f"- `{perm}` is in `FEATURE_FLAGS` but no route dependency or backend check uses it.")
    return out or ["No mismatches found."]


# ── Background loops ──────────────────────────────────────────────────────

LOOP_DEF = re.compile(r"async\s+def\s+\w+_loop\s*\(")
ASYNC_DEF = re.compile(r"async\s+def\s+(\w+)\s*\(")
TASK_STARTERS = {"create_task", "ensure_future", "supervise_task"}
# A coroutine started as a task: the name called inside ``create_task(...)`` and the like.
STARTED = re.compile(r"\b(?:create_task|ensure_future|supervise_task|asyncio\.run)\(\s*(?:[\w.]+\.)?(\w+)\(")
STARTER_TEXT = ("create_task(", "ensure_future(", "supervise_task(", "asyncio.run(")


class Loop(NamedTuple):
    path: str
    name: str  # the function name
    qualname: str  # dotted, as ``py_spans`` names it
    node: ast.AsyncFunctionDef


def body_nodes(func: ast.AST) -> Iterator[ast.AST]:
    """Every node inside ``func`` but outside the functions, classes and lambdas nested in it."""
    stack = list(ast.iter_child_nodes(func))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            stack.extend(ast.iter_child_nodes(node))


def waits(text: str, func: ast.AST) -> list[str]:
    """Source text of each ``sleep(...)`` argument and ``wait_for``/``wait`` timeout in ``func``, in source order."""
    found: list[tuple[int, int, str]] = []
    for node in body_nodes(func):
        if not isinstance(node, ast.Call):
            continue
        name = callee(node)
        value: ast.expr | None = None
        if name == "sleep" or name.endswith("_sleep"):
            value = node.args[0] if node.args else keyword(node, "delay")
        elif name in ("wait_for", "wait"):
            value = keyword(node, "timeout")
            if value is None and name == "wait_for" and len(node.args) > 1:
                value = node.args[1]
        if value is not None:
            found.append((node.lineno, node.col_offset, segment(text, value)))
    return list(dict.fromkeys(expr for _, _, expr in sorted(found)))


def sleeps_forever(func: ast.AST) -> bool:
    """A ``while True:`` in ``func`` whose body awaits a sleep or a timed wait."""
    return any(
        isinstance(node, ast.While)
        and isinstance(node.test, ast.Constant)
        and node.test.value is True
        and any(isinstance(inner, ast.Call) and callee(inner) in ("sleep", "wait_for") for inner in body_nodes(node))
        for node in body_nodes(func)
    )


def started_as_task(ref: ast.AST, chain: tuple[ast.AST, ...]) -> bool:
    """``ref`` is called as the first argument of ``create_task``, ``supervise_task``, ``asyncio.run``..."""
    if len(chain) < 2 or not isinstance(call := chain[-1], ast.Call) or call.func is not ref:
        return False
    starter = chain[-2]
    return (
        isinstance(starter, ast.Call)
        and bool(starter.args)
        and starter.args[0] is call
        and (callee(starter) in TASK_STARTERS or ast.unparse(starter.func) == "asyncio.run")
    )


def start_note(ref: ast.AST, chain: tuple[ast.AST, ...]) -> str:
    """``awaited`` for a direct call, else a literal ``supervise_task`` label or task ``name=``."""
    if (
        len(chain) > 1
        and isinstance(chain[-1], ast.Call)
        and chain[-1].func is ref
        and isinstance(chain[-2], ast.Await)
    ):
        return "awaited"
    for node in reversed(chain):
        if not isinstance(node, ast.Call):
            continue
        if callee(node) == "supervise_task" and len(node.args) > 1:
            label = node.args[1]
            if isinstance(label, ast.Constant) and isinstance(label.value, str):
                return f"supervise_task `{label.value}`"
        name = keyword(node, "name") if callee(node) in TASK_STARTERS else None
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            return f"task name `{name.value}`"
    return ""


def find_loops(texts: dict[str, str], sources: Sources) -> list[Loop]:
    """Every ``async def *_loop``, and each coroutine with a sleeping ``while True`` that some code starts as a task."""
    started = {
        name
        for text in texts.values()
        if any(starter in text for starter in STARTER_TEXT)
        for name in STARTED.findall(text)
    }
    loops = []
    for path in sorted(texts):
        text = texts[path]
        loop_def = "_loop" in text and LOOP_DEF.search(text)
        if not loop_def and not ("while True" in text and started & set(ASYNC_DEF.findall(text))):
            continue
        tree = load(sources, path)
        for scope, node in statements(tree.body if tree else []):
            if isinstance(node, ast.AsyncFunctionDef) and (
                node.name.endswith("_loop") or (node.name in started and sleeps_forever(node))
            ):
                loops.append(Loop(path, node.name, f"{scope}.{node.name}" if scope else node.name, node))
    return loops


References = dict[str, list[tuple[str, ast.AST, str, tuple[ast.AST, ...]]]]


def loop_references(loops: list[Loop], texts: dict[str, str], sources: Sources) -> References:
    """Loop name -> each Name or Attribute naming it: (file, node, enclosing function, ancestors)."""
    names = {loop.name for loop in loops}
    if not names:
        return {}
    pattern = re.compile(r"\b(?:" + "|".join(re.escape(name) for name in sorted(names)) + r")\b")
    # A substring test first: every ``*_loop`` name contains ``_loop``.
    needles = {"_loop"} | {name for name in names if "_loop" not in name}
    refs: References = defaultdict(list)
    for path in sorted(p for p, text in texts.items() if any(n in text for n in needles) and pattern.search(text)):
        tree = load(sources, path)
        if tree is None:
            continue
        for node, scope, _, chain in visit(tree, lines_matching(texts[path], pattern)):
            name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
            if name in names:
                refs[name].append((path, node, scope, chain))
    return refs


def resolves_to(loop: Loop, path: str, node: ast.AST, sources: Sources, owners: set[str]) -> bool:
    """Whether a reference in ``path`` names this loop (not another function of the same name)."""
    imports = sources.imports.get(path, {})
    if isinstance(node, ast.Attribute):
        module = node.value.id if isinstance(node.value, ast.Name) else ""
        return path == loop.path or imports.get(module) == (loop.path, "")
    if path == loop.path or imports.get(loop.name) == (loop.path, loop.name):
        return True
    # A function-local import: a name only one file defines.
    return owners == {loop.path} and path not in owners


def background_loops(py: Python, summary: Summary) -> str:
    texts, sources = py
    loops = find_loops(texts, sources)
    refs = loop_references(loops, texts, sources)
    owners: dict[str, set[str]] = defaultdict(set)
    for loop in loops:
        owners[loop.name].add(loop.path)
    rows: dict[str, list[str]] = defaultdict(list)
    for loop in loops:
        starts = [
            (path, node, scope, chain)
            for path, node, scope, chain in refs[loop.name]
            if resolves_to(loop, path, node, sources, owners[loop.name])
            and not (path == loop.path and (scope == loop.qualname or scope.startswith(loop.qualname + ".")))
        ]
        if not loop.name.endswith("_loop") and not any(started_as_task(n, c) for _, n, _, c in starts):
            continue  # a retry loop, not a background task
        started: list[str] = []
        for path, node, scope, chain in starts:
            note = start_note(node, chain)
            entry = f"`{path}:{scope or '(module)'}`" + (f" ({note})" if note else "")
            if entry not in started:
                started.append(entry)
        doc = ast.get_docstring(loop.node)
        intervals = waits(texts[loop.path], loop.node)
        rows[loop.path].append(
            f"- `{loop.qualname}`"
            + (f": {summary(doc, 100)}" if doc else "")
            + f" · started: {', '.join(sorted(started)) or 'no reference found'}"
            + f" · sleeps: {', '.join(f'`{i}`' for i in intervals) or '—'}"
        )
    parts = [
        "# Background loops\n",
        "One row per long-running background coroutine under `netcontrol/` and `routes/`: every"
        " `async def *_loop`, plus other coroutines with a sleeping `while True` that code starts as a task."
        " Each row: the function (dotted for a method), its docstring's first sentence, where it is started"
        " (`file:function` of each reference outside its own body; `awaited` for a direct call; a literal task"
        " name or `supervise_task` label), and what it sleeps. App-start loops are started by `lifespan` in"
        " `netcontrol/app.py`, most after a random delay (`_start_jittered`).\n",
        "**Sleeps are source expressions, not resolved values**: each `sleep(...)` argument and"
        " `wait_for`/`wait` timeout in the function's own body, in source order (`—`: none there; it waits in"
        " a helper or on a queue).\n",
    ]
    parts += [f"## {path}\n\n" + "\n".join(sorted(rows[path])) + "\n" for path in sorted(rows)]
    return "\n".join(parts)


# ── Entry point ───────────────────────────────────────────────────────────


def runtime_maps(
    routes: Iterable[tuple[str, Route]],
    backend: list[str],
    frontend: list[str],
    read: Read,
    summary: Summary,
    split: SplitMap,
) -> dict[str, str]:
    """``background-loops.md`` and the ``feature-keys/`` folder, from one read and parse of the backend."""
    py = python_files(backend, read)
    return {"background-loops.md": background_loops(py, summary)} | feature_keys(
        routes, py, frontend, read, summary, split
    )
