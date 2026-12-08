#!/usr/bin/env python3
"""Print an outline of source files with line ranges, to read only the part you need.

Python files (by AST): top-level classes and functions with their decorators
(``@router.get('/api/x')``), methods indented under their class, and module
constants of ten lines or more (a SQL schema string). TypeScript / TSX (by a
brace scan that skips strings, template literals, regexes and comments):
top-level functions, components, consts, interfaces, types, enums and classes;
inside a component or custom hook, its hooks (``useEffect``, ``useMemo``,
``useQuery``...; not ``useState``/``useRef``), inner functions such as
``handleSave`` and the JSX ``return``. Markdown: every ``#`` heading outside
fenced code, nested by level, each running to the next heading of the same
or a higher level.

Each line is ``start-end  item``, ready for a ranged read. Nothing is written.

Usage:
    python tools/outline.py routes/database.py netcontrol/static/frontend/src/pages/Lab.tsx
    python tools/outline.py agent-index/testing-and-ci.md
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

BIG_CONSTANT = 10  # module-level assignments this long are listed
TRIVIAL_HOOKS = {"useState", "useRef", "useId", "useContext"}


Item = tuple[int, int, str, int]  # start line, end line, label, nesting level


def row(item: Item) -> str:
    start, end, label, indent = item
    return f"{start:>6}-{end:<6} {'  ' * indent}{label}"


# ── Python ─────────────────────────────────────────────────────────────────


def short(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def py_def(node: ast.AST, indent: int) -> list[Item]:
    assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    start = min([d.lineno for d in node.decorator_list] + [node.lineno])
    decorators = " ".join(short("@" + ast.unparse(d), 70) for d in node.decorator_list)
    kind = (
        "class" if isinstance(node, ast.ClassDef) else "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    )
    label = f"{kind} {node.name}" + (f"  {decorators}" if decorators else "")
    out = [(start, node.end_lineno or start, label, indent)]
    if isinstance(node, ast.ClassDef):
        for child in node.body:
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                out += py_def(child, indent + 1)
    return out


def outline_python(text: str) -> list[Item]:
    tree = ast.parse(text)
    out: list[Item] = []
    for node in tree.body:
        end = node.end_lineno or node.lineno
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            out += py_def(node, 0)
        elif end - node.lineno + 1 >= BIG_CONSTANT and not isinstance(node, ast.Import | ast.ImportFrom):
            if isinstance(node, ast.Assign | ast.AnnAssign):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                kind = type(value).__name__ if value is not None else ""
                if isinstance(value, ast.Constant):
                    kind = "string" if isinstance(value.value, str) else type(value.value).__name__
                label = f"{', '.join(ast.unparse(t) for t in targets)} = <{kind}>"
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                label = '"""docstring"""'
            else:
                label = short(ast.unparse(node).split("\n", 1)[0], 60)
            out.append((node.lineno, end, label, 0))
    return out


# ── TypeScript ─────────────────────────────────────────────────────────────

# A ``/`` after one of these (or at the start) opens a regex literal, not a
# division. Not after ``}``: in TSX that is ``{x} />`` far more often than a regex.
REGEX_AFTER = set("(,=:[!&|?{;+-*%~^") | {""}


def mask(text: str, comments: list[tuple[int, int]] | None = None) -> str:
    """``text`` with comments and string/template/regex contents blanked out.

    Newlines and ``${...}`` code inside template literals are kept, so line
    numbers and braces in the result are those of the code. The (start, end)
    offsets of each comment are appended to ``comments`` when it is given.
    """
    out = list(text)
    i, n = 0, len(text)
    stack: list[int] = []  # brace depth at each open ``${`` of a template
    depth = 0
    last = ""  # last significant code character

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    def template(i: int) -> int:
        """Blank a template literal's text from ``i``; stop after its end or at ``${``."""
        start = i
        while i < n:
            if text[i] == "\\":
                i += 2
            elif text[i] == "`":
                blank(start, i)
                return i + 1
            elif text.startswith("${", i):
                blank(start, i)
                stack.append(depth)
                return i + 2
            else:
                i += 1
        blank(start, n)
        return n

    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if text.startswith("//", i) and not (i and text[i - 1] == ":"):  # not ``https://`` in JSX text
            end = text.find("\n", i)
            end = n if end < 0 else end
            if comments is not None:
                comments.append((i, end))
            blank(i, end)
            i = end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            if comments is not None:
                comments.append((i, end))
            blank(i, end)
            i = end
            continue
        if c in "'\"" and not (i and (text[i - 1].isalnum())):  # ``Don't`` in JSX text is not a string
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            blank(i + 1, j)
            i, last = j + 1, c
            continue
        if c == "`":
            i, last = template(i + 1), "`"
            continue
        if c == "/" and (last in REGEX_AFTER or re.search(r"\b(return|typeof|case)\s*$", text[max(0, i - 8) : i])):
            j, in_class = i + 1, False
            while j < n and text[j] != "\n":
                if text[j] == "\\":
                    j += 1
                elif text[j] == "[":
                    in_class = True
                elif text[j] == "]":
                    in_class = False
                elif text[j] == "/" and not in_class:
                    break
                j += 1
            blank(i + 1, j)
            i, last = j + 1, "/"
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if stack and stack[-1] == depth:
                stack.pop()
                i, last = template(i + 1), "`"
                continue
            depth -= 1
        last = c
        i += 1
    return "".join(out)


TOP_DECL = re.compile(
    r"(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(?:(function)\s*\*?\s*(\w+)|(const|let|var)\s+(\w+)|(interface|type|enum|class|namespace)\s+(\w+))"
)
INNER = re.compile(
    r"(?:(?:const|let)\s+(\[[^\]]*\]|\{[^}]*\}|\w+)\s*(?::[^=]+)?=\s*(?:(use\w+)\s*[<(]|(async\s*)?(?:\(|\w+\s*=>|function))"
    r"|(use\w+)\s*\(|(?:async\s+)?function\s+(\w+)|(return)\s*\(?\s*(?:$|<))"
)


def ts_end(masked: str, lines_at: list[int], start: int, block_ends: bool) -> int:
    """Line where the statement starting at offset ``start`` ends.

    It ends at a ``;`` back at the starting depth, or (``block_ends``: a
    function, class or interface) at the ``}`` that closes its body when
    nothing but whitespace follows on that line.
    """
    depth = 0
    i = start
    while i < len(masked):
        c = masked[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth < 0:  # the enclosing block closed: a statement without ``;``
                return line_of(lines_at, i - 1)
            if depth == 0 and c == "}" and block_ends:
                eol = masked.find("\n", i + 1)
                if not masked[i + 1 : eol if eol >= 0 else None].strip():
                    return line_of(lines_at, i)
        elif c == ";" and depth == 0:
            return line_of(lines_at, i)
        i += 1
    return line_of(lines_at, len(masked) - 1)


def line_of(lines_at: list[int], offset: int) -> int:
    lo, hi = 0, len(lines_at) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if lines_at[mid] <= offset:
            lo = mid
        else:
            hi = mid - 1
    return lo + 1


def line_starts(text: str) -> list[int]:
    """The offset at which each line of ``text`` starts."""
    return [0] + [m.end() for m in re.finditer("\n", text)]


def outline_ts(text: str, masked: str | None = None) -> list[Item]:
    masked = mask(text) if masked is None else masked
    lines = masked.split("\n")
    lines_at = line_starts(masked)
    depth_at = []  # brace/paren depth at the start of each line
    depth = 0
    for line in lines:
        depth_at.append(depth)
        depth += sum(line.count(c) for c in "([{") - sum(line.count(c) for c in ")]}")
    out: list[Item] = []
    for idx, line in enumerate(lines):
        if depth_at[idx] != 0:
            continue
        m = TOP_DECL.match(line)
        if not m:
            continue
        offset = lines_at[idx] + m.start()
        kind = m.group(1) or m.group(3) or m.group(5)
        name = m.group(2) or m.group(4) or m.group(6)
        rest = line[m.end() :]
        is_fn = kind == "function" or bool(re.search(r"=\s*(async\s*)?(\(|\w+\s*=>|function)", rest))
        end = ts_end(masked, lines_at, offset, kind in ("function", "interface", "class", "enum", "namespace"))
        if kind in ("const", "let", "var") and not is_fn and end - idx < 3:
            continue  # a one-line value
        label = f"{'function' if is_fn and kind != 'function' else kind} {name}"
        out.append((idx + 1, end, label, 0))
        if is_fn and (name[:1].isupper() or name.startswith("use")):
            out += inner_items(masked, lines, lines_at, depth_at, idx + 1, end)
    return out


def inner_items(
    masked: str, lines: list[str], lines_at: list[int], depth_at: list[int], start: int, end: int
) -> list[Item]:
    """Hooks, inner functions and the JSX return at the top of a component body."""
    body = min((depth_at[i] for i in range(start, end) if depth_at[i] > 0), default=None)
    out: list[Item] = []
    for i in range(start, end - 1):
        if depth_at[i] != body:
            continue
        stripped = lines[i].lstrip()
        m = INNER.match(stripped)
        if not m:
            continue
        target, hook, is_async, bare_hook, fn, ret = m.groups()
        hook = hook or bare_hook
        if hook in TRIVIAL_HOOKS:
            continue
        if ret:
            label = "return (JSX)"
        elif hook:
            label = f"{hook}" + (f" -> {' '.join(target.split())}" if target else "")
        else:
            label = f"{'async ' if is_async else ''}{'function ' if fn else ''}{fn or target}"
        offset = lines_at[i] + len(lines[i]) - len(stripped)
        stop = ts_end(masked, lines_at, offset, bool(fn))
        out.append((i + 1, min(stop, end), label, 1))
    return out


# ── Markdown ───────────────────────────────────────────────────────────────

HEADING = re.compile(r"(#{1,6})[ \t]+(.+?)[ \t#]*$")
FENCE = re.compile(r"[ \t]{0,3}(```|~~~)")


def outline_markdown(text: str) -> list[Item]:
    """Each heading outside fenced code: (line, last line of its section, title, level - 1).

    A section runs to the line before the next heading of the same or a
    higher level, so it includes its subsections.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # the text's final newline ends the last line, it is not a line of its own
    marks: list[tuple[int, int, str]] = []  # line, level, title
    fence = ""
    for number, line in enumerate(lines, 1):
        opened = FENCE.match(line)
        if fence:
            if opened and opened.group(1) == fence:
                fence = ""
            continue
        if opened:
            fence = opened.group(1)
            continue
        heading = HEADING.match(line)
        if heading:
            marks.append((number, len(heading.group(1)), heading.group(2).strip()))
    out: list[Item] = []
    for index, (number, level, title) in enumerate(marks):
        end = next((m[0] - 1 for m in marks[index + 1 :] if m[1] <= level), len(lines))
        out.append((number, end, title, level - 1))
    return out


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0 if len(sys.argv) >= 2 else 2
    status = 0
    for arg in sys.argv[1:]:
        path = Path(arg)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"{arg}: {exc}", file=sys.stderr)
            status = 1
            continue
        print(f"== {arg} ({text.count(chr(10)) + 1} lines) ==")
        try:
            if path.suffix == ".py":
                items = outline_python(text)
            elif path.suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs"):
                items = outline_ts(text)
            elif path.suffix == ".md":
                items = outline_markdown(text.replace("\r\n", "\n"))
            else:
                print("  (unsupported file type)")
                continue
        except SyntaxError as exc:
            print(f"  (does not parse: {exc})")
            status = 1
            continue
        print("\n".join(map(row, items)) if items else "  (nothing to outline)")
    return status


if __name__ == "__main__":
    sys.exit(main())
