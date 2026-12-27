"""Map each frontend API hook to the backend handler that serves it (``generated/hook-endpoints/``).

Read statically, without node: every ``src/api/`` module is masked with
``outline.mask``, its top-level functions and constants are found, and the URL
and options arguments of each request are evaluated as a small subset of
TypeScript: string and template literals, ``+``, ternaries (a ternary URL is
paired with a ternary ``method`` on the same condition), local, module and
imported constants, object lookups (``PATHS[kind]``) and calls to path or
query building functions, inlined with their arguments.

``apiRequest`` gets the ``API_BASE`` prefix of ``src/api/client.ts``;
``fetch`` takes its URL as written. A function whose request URL comes from a
parameter that some caller passes a literal for (``detailRequest``, a
``useDeleteRecord(path)`` helper) is a request helper: the rows of its callers
show the URL they pass. Template parameters become ``{name}``, query strings
are dropped, and a URL whose first segment cannot be evaluated is listed as
``unresolved: <source>``. Each (method, path) is matched against the
registered routes of ``agent_index_routes``: literal segments first, then a
route parameter for a literal segment, and only when nothing else matches a
frontend parameter for a route literal (``/auth/{protocol}/login``).

Also listed: requests and ``/api/`` string literals in ``src/pages/``,
``src/components/`` and ``src/lib/``, and the requests no registered route
serves (plugin routes, ASGI mounts and framework routes are not in the route
list, so such a row is a lead to check, not proof of a dead call).
"""

from __future__ import annotations

import posixpath
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple

from agent_index_features import FRONTEND, route_handlers
from agent_index_routes import Route
from outline import TOP_DECL, mask

API_DIR = FRONTEND + "api/"
CLIENT_TS = API_DIR + "client.ts"
FETCH = ("", "fetch")
APIREQUEST = (CLIENT_TS, "apiRequest")
# Calls whose result is their argument, for a URL.
PASSTHROUGH = {"encodeURIComponent", "encodeURI", "String"}
# Directories whose files are scanned for requests and ``/api/`` literals outside ``src/api/``.
OUTSIDE_DIRS = tuple(FRONTEND + d for d in ("pages/", "components/", "lib/"))
MAX_DEPTH = 12  # nested evaluations (constants, inlined functions, helpers)
MAX_ALTS = 64  # alternatives of one value (ternaries, object lookups)
CONSUMERS_SHOWN = 3
FOLDER = "hook-endpoints"

INTRO = (
    "**Discovery only:** unresolved expressions and omitted routes can hide matches; verify in source."
    " Each exported `src/api/` function that sends a request: method, path (`${x}` as `{x}`, query"
    " strings dropped, `/api` added as `apiRequest` does) and the handler from the registered routes"
    " (`file:function`), with up to three importing files. A request helper's callers show the URL"
    " they pass; `unresolved:` is source the scanner could not evaluate. Plugin routes, ASGI mounts and"
    " framework routes are not in the route list: `no registered route` is a lead to check, not proof"
    " of a dead call."
)


# ── Expressions ───────────────────────────────────────────────────────────


class ParseError(ValueError):
    pass


TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\")|(?P<tpl>`)|(?P<num>\d[\w.]*)"
    r"|(?P<name>[A-Za-z_$][\w$]*)"
    r"|(?P<op>\.\.\.|===|!==|\?\?|\?\.(?!\d)|=>|==|!=|<=|>=|&&|\|\||[-+*/%<>!?:.,()\[\]{}=&|^~;@]))"
)
BINARY = {"+", "-", "*", "/", "%", "===", "!==", "==", "!=", "<", ">", "<=", ">=", "&&", "||", "??"}
BINARY_WORDS = {"instanceof", "in"}
TYPE_STOP = {",", ")", "]", "}", "?", ":", ";", "=", "=>", "+", "===", "!==", "==", "!=", "&&", "||", "??"}


class Tok(NamedTuple):
    kind: str  # str, tpl, num, name, op
    value: object  # the token text; a template's parts (text, or ("sub", code))
    start: int
    end: int


def unescape(body: str) -> str:
    return re.sub(r"\\(.)", r"\1", body)


def code_end(text: str, i: int) -> int:
    """Offset of the ``}`` that closes a template's ``${`` whose code starts at ``i``."""
    depth = 0
    while i < len(text):
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < len(text) and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if c == "`":
            i = template_parts(text, i + 1)[1]
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return i
            depth -= 1
        i += 1
    raise ParseError("unterminated template code")


def template_parts(text: str, i: int) -> tuple[list[object], int]:
    """A template literal's text and ``("sub", code)`` parts from ``i`` (after the backtick), and its end."""
    parts: list[object] = []
    buf: list[str] = []
    while i < len(text):
        c = text[i]
        if c == "\\":
            buf.append(text[i + 1 : i + 2])
            i += 2
        elif c == "`":
            parts.append("".join(buf))
            return parts, i + 1
        elif text.startswith("${", i):
            parts.append("".join(buf))
            buf = []
            end = code_end(text, i + 2)
            parts.append(("sub", text[i + 2 : end]))
            i = end + 1
        else:
            buf.append(c)
            i += 1
    raise ParseError("unterminated template")


def tokenize(text: str) -> list[Tok]:
    toks: list[Tok] = []
    i = 0
    while True:
        match = TOKEN.match(text, i)
        if match is None:
            if text[i:].strip():
                raise ParseError(f"cannot read {text[i : i + 20]!r}")
            return toks
        kind = match.lastgroup or ""
        start = match.start(kind)
        if kind == "tpl":
            parts, i = template_parts(text, match.end())
            toks.append(Tok(kind, parts, start, i))
        else:
            toks.append(Tok(kind, match.group(kind), start, match.end()))
            i = match.end()


class Parser:
    """A tolerant parser for the expressions a URL or request options are written in.

    Nodes are tuples: ``("str", text)``, ``("tpl", parts)``, ``("name", id)``,
    ``("member", node, prop)``, ``("index", node, key)``, ``("call", node,
    args)``, ``("cond", condition, yes, no)``, ``("add", nodes)``, ``("or",
    nodes)``, ``("obj", ((key, node) | ("...", node), ...))``, ``("spread",
    node)``, ``("lit", word)`` and ``("other",)`` for anything a URL cannot be
    read from (functions, arithmetic, ``new``).
    """

    def __init__(self, text: str):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def parse(self) -> tuple:
        node = self.expr()
        if self.i != len(self.toks):
            raise ParseError("trailing tokens")
        return node

    def peek(self, offset: int = 0) -> str | None:
        """The text of an operator or word token ahead, else None."""
        k = self.i + offset
        if k >= len(self.toks):
            return None
        tok = self.toks[k]
        return tok.value if tok.kind in ("op", "name") else None  # type: ignore[return-value]

    def take(self) -> Tok:
        if self.i >= len(self.toks):
            raise ParseError("unexpected end")
        self.i += 1
        return self.toks[self.i - 1]

    def expect(self, value: str) -> None:
        if self.peek() != value:
            raise ParseError(f"expected {value}")
        self.i += 1

    def closing(self, index: int) -> int:
        """Index of the token closing the bracket token at ``index``."""
        depth = 0
        for k in range(index, len(self.toks)):
            tok = self.toks[k]
            if tok.kind != "op":
                continue
            if tok.value in ("(", "[", "{"):
                depth += 1
            elif tok.value in (")", "]", "}"):
                depth -= 1
                if depth == 0:
                    return k
        raise ParseError("unbalanced")

    def expr(self) -> tuple:
        start = self.i
        node = self.binary()
        if self.peek() == "?":
            first, last = self.toks[start], self.toks[self.i - 1]
            condition = " ".join(self.text[first.start : last.end].split())
            self.i += 1
            yes = self.expr()
            self.expect(":")
            return ("cond", condition, yes, self.expr())
        return node

    def binary(self) -> tuple:
        nodes = [self.unary()]
        ops: list[str] = []
        while (op := self.peek()) is not None and (
            (op in BINARY and self.toks[self.i].kind == "op") or op in BINARY_WORDS
        ):
            self.i += 1
            ops.append(op)
            nodes.append(self.unary())
        if not ops:
            return nodes[0]
        if all(op == "+" for op in ops):
            return ("add", tuple(nodes))
        if all(op in ("??", "||") for op in ops):
            return ("or", tuple(nodes))
        return ("other",)

    def unary(self) -> tuple:
        if self.peek() in ("!", "-", "+", "~", "typeof", "void", "await", "new", "delete"):
            word = self.take().value
            node = self.unary()
            return node if word == "await" else ("other",)
        return self.postfix()

    def postfix(self) -> tuple:
        node = self.primary()
        while self.i < len(self.toks):
            tok = self.toks[self.i]
            value = tok.value if tok.kind in ("op", "name") else None
            if value in (".", "?."):
                self.i += 1
                if self.peek() in ("(", "["):
                    continue
                name = self.take()
                if name.kind != "name":
                    raise ParseError("expected a property")
                node = ("member", node, name.value)
            elif value == "!" and tok.kind == "op":  # a non-null assertion
                self.i += 1
            elif value == "(":
                self.i += 1
                node = ("call", node, self.items(")"))
            elif value == "[":
                self.i += 1
                key = self.expr()
                self.expect("]")
                node = ("index", node, key)
            elif value == "<" and self.generic_call():
                continue
            elif value in ("as", "satisfies"):
                self.i += 1
                self.skip_type()
            else:
                break
        return node

    def generic_call(self) -> bool:
        """Skip ``<T>`` when a call's ``(`` follows it."""
        depth, k = 0, self.i
        while k < min(len(self.toks), self.i + 200):
            value = self.toks[k].value if self.toks[k].kind == "op" else None
            if value in ("(", "[", "{") and depth > 0:  # `<{ ok: boolean; n: number }>`
                k = self.closing(k) + 1
                continue
            k += 1
            if value == "<":
                depth += 1
            elif value == ">":
                depth -= 1
                if depth == 0:  # ``k`` is past the ``>`` now
                    if k < len(self.toks) and self.toks[k].value == "(":
                        self.i = k
                        return True
                    return False
            elif value in (";", "&&", "||", "??", "===", "!=="):
                return False
        return False

    def skip_type(self) -> None:
        depth = 0
        while (value := self.peek()) is not None or self.i < len(self.toks):
            if depth == 0 and value in TYPE_STOP:
                return
            if value in ("(", "[", "{", "<"):
                depth += 1
            elif value in (")", "]", "}", ">"):
                if depth == 0:
                    return
                depth -= 1
            self.i += 1

    def skip_arrow_body(self) -> None:
        if self.peek() == "{":
            self.i = self.closing(self.i) + 1
        else:
            self.expr()

    def primary(self) -> tuple:
        tok = self.take()
        if tok.kind == "str":
            return ("str", unescape(str(tok.value)[1:-1]))
        if tok.kind == "num":
            return ("str", tok.value)
        if tok.kind == "tpl":
            return ("tpl", tuple(p if isinstance(p, str) else sub_node(p[1]) for p in tok.value))  # type: ignore[union-attr,index]
        value = tok.value
        if tok.kind == "name":
            if self.peek() == "=>":
                self.i += 1
                self.skip_arrow_body()
                return ("other",)
            if value == "async" and (self.peek() == "(" or self.peek(1) == "=>"):
                return self.primary()
            if value == "function":
                while self.peek() != "(":
                    self.take()
                self.i = self.closing(self.i) + 1
                while self.peek() != "{":
                    self.take()
                self.i = self.closing(self.i) + 1
                return ("other",)
            if value in ("true", "false", "null", "undefined"):
                return ("lit", value)
            return ("name", value)
        if value == "(":
            close = self.closing(self.i - 1)
            after = self.toks[close + 1].value if close + 1 < len(self.toks) else None
            if after in ("=>", ":"):  # an arrow function, maybe with a return type
                self.i = close + 1
                if after == ":":
                    self.i += 1
                    self.skip_type()
                self.expect("=>")
                self.skip_arrow_body()
                return ("other",)
            node = self.expr()
            self.expect(")")
            return node
        if value == "{":
            return ("obj", self.props())
        if value == "[":
            return ("arr", self.items("]"))
        raise ParseError(f"unexpected {value!r}")

    def items(self, close: str) -> tuple:
        out = []
        while self.peek() != close:
            if self.peek() == "...":
                self.i += 1
                out.append(("spread", self.expr()))
            else:
                out.append(self.expr())
            if self.peek() != close:
                self.expect(",")
        self.i += 1
        return tuple(out)

    def props(self) -> tuple:
        out: list[tuple[str, tuple]] = []
        while self.peek() != "}":
            if self.peek() == "...":
                self.i += 1
                out.append(("...", self.expr()))
            else:
                key = self.take()
                name: str | None
                if key.value == "[":
                    self.expr()
                    self.expect("]")
                    name = None
                elif key.kind in ("name", "num"):
                    name = str(key.value)
                    if name in ("async", "get", "set") and self.peek() not in (":", ",", "}", "("):
                        name = str(self.take().value)
                elif key.kind == "str":
                    name = unescape(str(key.value)[1:-1])
                else:
                    raise ParseError("bad property")
                if self.peek() == ":":
                    self.i += 1
                    value: tuple = self.expr()
                elif self.peek() == "(":  # a method
                    self.i = self.closing(self.i) + 1
                    if self.peek() == ":":
                        self.i += 1
                        self.skip_type()
                    self.i = self.closing(self.i) + 1
                    value = ("other",)
                else:
                    value = ("name", name)
                if name is not None:
                    out.append((name, value))
            if self.peek() != "}":
                self.expect(",")
        self.i += 1
        return tuple(out)


PARSED: dict[str, tuple] = {}


def sub_node(text: str) -> tuple:
    """The parsed expression ``text``, or ``("unknown", text)``."""
    if text not in PARSED:
        try:
            PARSED[text] = Parser(text).parse()
        except ParseError, IndexError:
            PARSED[text] = ("unknown", text)
    return PARSED[text]


# ── Values ────────────────────────────────────────────────────────────────


class Param(NamedTuple):
    """A value the scanner cannot know: a path parameter, or a whole URL from a caller."""

    name: str
    owner: str = ""  # "file:function" whose parameter it is
    root: str = ""  # that parameter's name


class Alt(NamedTuple):
    """One alternative of a string value, with the ternary branches it took."""

    parts: tuple  # str or Param
    picks: frozenset


EMPTY: frozenset = frozenset()
QUERY = re.compile(r"[?#&]")  # where a URL's path ends


def unknown(name: str = "?") -> list[Alt]:
    return [Alt((Param(name),), EMPTY)]


def consistent(a: frozenset, b: frozenset) -> frozenset | None:
    if not a or not b:
        return a | b
    taken = dict(a)
    if any(taken.get(key, branch) != branch for key, branch in b):
        return None
    return a | b


def closed(parts: tuple) -> bool:
    """Whether a query or fragment has started: nothing appended matters to the path."""
    return bool(parts) and isinstance(parts[-1], str) and bool(QUERY.search(parts[-1]))


def join(head: tuple, tail: tuple) -> tuple:
    """``head + tail`` with adjacent text merged, empty text dropped and a query kept to its ``?``."""
    out = list(head)
    for part in tail:
        if closed(tuple(out)):
            break
        if isinstance(part, str):
            if not part:
                continue
            query = QUERY.search(part)
            part = part[: query.end()] if query else part
            if out and isinstance(out[-1], str):
                out[-1] += part
                continue
        out.append(part)
    return tuple(out)


def concat(groups: Iterable[list[Alt]]) -> list[Alt]:
    out = [Alt((), EMPTY)]
    for group in groups:
        joined = []
        for a in out:
            if closed(a.parts):
                joined.append(a)
                continue
            for b in group:
                picks = consistent(a.picks, b.picks)
                if picks is not None:
                    joined.append(Alt(join(a.parts, b.parts), picks))
        out = unique(joined)[:MAX_ALTS]
    return out


def tagged(alts: list[Alt], pick: tuple[str, str]) -> list[Alt]:
    out = []
    for alt in alts:
        picks = consistent(alt.picks, frozenset({pick}))
        if picks is not None:
            out.append(Alt(alt.parts, picks))
    return out


def unique(items: Iterable) -> list:
    return list(dict.fromkeys(items))


def render(parts: tuple) -> tuple[str, bool]:
    """A URL's path (query cut, parameters as ``{name}``) and whether its first segment is literal."""
    merged: list = []
    for part in parts:
        if isinstance(part, str):
            cut = bool(QUERY.search(part))
            part = QUERY.split(part, maxsplit=1)[0]
            if merged and isinstance(merged[-1], str):
                merged[-1] += part
            elif part:
                merged.append(part)
            if cut:
                break
        else:
            merged.append(part)
    # A value glued to the end of a segment starts a query: `/x${qs}`, `/x${query}&${more}`.
    for k in range(1, len(merged)):
        after = merged[k + 1] if k + 1 < len(merged) else ""
        if isinstance(merged[k], Param) and isinstance(merged[k - 1], str) and not merged[k - 1].endswith("/"):
            if not (isinstance(after, str) and after.startswith("/")):
                del merged[k:]
                break
    text = "".join(p if isinstance(p, str) else "{" + (re.sub(r"[^\w]", "", p.name) or "?") + "}" for p in merged)
    if len(text) > 1:
        text = text.rstrip("/")
    first = text.split("/")[1] if text.startswith("/") and len(text) > 1 else ""
    return text, bool(first) and "{" not in first


# ── Modules ───────────────────────────────────────────────────────────────


class Decl(NamedTuple):
    name: str
    exported: bool
    start: int
    end: int
    inner: int  # where its own code starts (parameters or initialiser)
    params: tuple[str, ...] | None  # None: not a function
    body: tuple[int, int] | None  # a block body, between its braces
    value: tuple[int, int] | None  # an arrow's expression body, or a constant's initialiser


class Call(NamedTuple):
    offset: int
    name: str
    open: int
    close: int


BRACKETS = re.compile(r"[()\[\]{}]")
STATEMENT = re.compile(r"[;,()\[\]{}]")
CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?=[<(])")
NOT_CALLS = {"if", "for", "while", "switch", "catch", "return", "typeof", "function", "await", "new", "in", "of"}
ASSIGN = re.compile(r"(?<![=!<>])=(?![=>])")
LOCAL = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=;]*)?=(?![=>])")
RETURN = re.compile(r"\breturn\b")
# ``if (x)`` or ``if (!x)`` (maybe with its brace) right before a ``return``.
GUARD = re.compile(r"\bif\s*\(\s*(!?)\s*([A-Za-z_$][\w$]*)\s*\)\s*\{?\s*$")
ARROW_PARAMS = re.compile(r"\s*(?:async\s*)?(?:<[^()]*?>\s*)?\(")
IDENT_ARROW = re.compile(r"\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>")
FUNCTION_EXPR = re.compile(r"\s*(?:async\s+)?function\b[^(]*\(")
IMPORT = re.compile(r"^import\s+(?!type\s+\{[^}]*\}\s*from)([^;'\"]*?)\s*from\s*['\"]([^'\"]+)['\"]", re.MULTILINE)


def imports(clause: str, spec: str) -> list[tuple[str, tuple[str, str]]]:
    """(local name, (module specifier, imported name)) of an import clause; ``*`` for a namespace."""
    clause = clause.removeprefix("type ").strip()
    out = []
    names = re.search(r"\{([^}]*)\}", clause)
    for item in names.group(1).split(",") if names else []:
        item = item.strip().removeprefix("type ").strip()
        if item:
            imported, _, local = item.partition(" as ")
            out.append(((local or imported).strip(), (spec, imported.strip())))
    if star := re.search(r"\*\s+as\s+(\w+)", clause):
        out.append((star.group(1), (spec, "*")))
    if default := re.match(r"([A-Za-z_$][\w$]*)\s*(?:,|$)", clause):
        out.append((default.group(1), (spec, "default")))
    return out


class Module:
    def __init__(self, path: str, text: str):
        self.path = path
        self.text = text
        self.masked = masked = mask(text)
        self.match: dict[int, int] = {}
        self.bracket_at: list[int] = []
        self.depth_after: list[int] = []
        stack: list[int] = []
        for found in BRACKETS.finditer(masked):
            if found.group() in "([{":
                stack.append(found.start())
            elif stack:
                self.match[stack.pop()] = found.start()
            self.bracket_at.append(found.start())
            self.depth_after.append(len(stack))
        self.imports = {local: found for clause, spec in IMPORT.findall(text) for local, found in imports(clause, spec)}
        self.decls: dict[str, Decl] = {}
        for decl in self.declarations():
            self.decls.setdefault(decl.name, decl)
        self.order = sorted(self.decls.values(), key=lambda d: d.start)
        self.calls = sorted(self.find_calls())
        self.call_offsets = [c.offset for c in self.calls]
        self.locals: dict[int, list[tuple[int, str, int]]] = {}

    def depth(self, offset: int) -> int:
        """Bracket depth at ``offset`` (brackets before it)."""
        k = bisect_left(self.bracket_at, offset) - 1
        return self.depth_after[k] if k >= 0 else 0

    def statement_end(self, i: int, comma: bool = False) -> int:
        depth = 0
        for found in STATEMENT.finditer(self.masked, i):
            c = found.group()
            if c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    return found.start()
                depth -= 1
            elif depth == 0 and (c == ";" or (comma and c == ",")):
                return found.start()
        return len(self.masked)

    def pieces(self, open_: int, close: int) -> Iterable[tuple[str, int, int]]:
        """(name, start, end) of each parameter (name ``""`` when destructured), split on commas outside ``<>`` too."""
        start, angle, base = open_ + 1, 0, self.depth(open_) + 1
        for k in range(open_ + 1, close + 1):
            c = self.masked[k]
            if c == "<":
                angle += 1
            elif c == ">" and self.masked[k - 1] != "=":
                angle = max(0, angle - 1)
            elif (c == "," and angle == 0 and self.depth(k) == base) or k == close:
                piece = self.text[start:k].strip()
                found = re.match(r"(?:\.\.\.)?([A-Za-z_$][\w$]*)", piece)
                if piece:
                    yield (found.group(1) if found else ""), start, k
                start = k + 1

    def params(self, open_: int, close: int) -> tuple[str, ...]:
        """Parameter names (``""`` for a destructured one)."""
        return tuple(name for name, _, _ in self.pieces(open_, close))

    def default(self, decl: Decl, name: str) -> tuple[int, int] | None:
        """The span of parameter ``name``'s default value, or None without one."""
        close = self.match.get(decl.inner) if self.masked.startswith("(", decl.inner) else None
        if close is None:
            return None
        base = self.depth(decl.inner) + 1
        for found_name, start, end in self.pieces(decl.inner, close):
            if found_name == name:
                for assign in ASSIGN.finditer(self.masked, start, end):
                    if self.depth(assign.start()) == base:
                        return assign.end(), end
                return None
        return None

    def guard(self, keyword: int) -> tuple[str, bool, int] | None:
        """(name, value it needs, offset of the ``if``) when the ``return`` at
        ``keyword`` is what ``if (name)`` or ``if (!name)`` runs first."""
        found = GUARD.search(self.masked, max(0, keyword - 200), keyword)
        return (found.group(2), not found.group(1), found.start()) if found else None

    def conditions(self, decl: Decl, start: int) -> list[tuple[str, bool]]:
        """(name, value) pairs the return whose value starts at ``start`` needs:
        its own ``if (x)`` or ``if (!x)`` and, for a statement at the top of the
        body, the opposite of each earlier guarded return there (``if (x)
        return a; return b;``). Other conditions are not read: they keep every
        return."""
        if decl.body is None:
            return []
        top = self.depth(decl.body[0])
        earlier: list[tuple[str, bool]] = []
        for found in RETURN.finditer(self.masked, decl.body[0], start):
            guard = self.guard(found.start())
            at = guard[2] if guard else found.start()
            if found.end() == start:
                own = [guard[:2]] if guard else []
                return own + (earlier if self.depth(at) == top else [])
            if guard and self.depth(at) == top:
                earlier.append((guard[0], not guard[1]))
        return []

    def body_after(self, close: int) -> tuple[int, int] | None:
        """The block body of a function whose parameters end at ``close``, skipping a return type."""
        i = close + 1
        while True:
            found = STATEMENT.search(self.masked, i)
            if found is None or found.group() in ");]}":
                return None
            if found.group() == "{":
                end = self.match.get(found.start())
                if end is None:
                    return None
                eol = self.masked.find("\n", end + 1)
                if not self.masked[end + 1 : eol if eol >= 0 else None].strip(" \t\r;"):
                    return found.start() + 1, end
                i = end + 1
            elif found.group() in "([":
                i = self.match.get(found.start(), found.start()) + 1
            else:
                i = found.end()

    def declarations(self) -> Iterable[Decl]:
        masked = self.masked
        for line in re.finditer(r"^(?=\S)", masked, re.MULTILINE):
            pos = line.start()
            found = TOP_DECL.match(masked, pos)
            if found is None or self.depth(pos) != 0:
                continue
            exported = masked.startswith("export", pos)
            if found.group(1):  # function
                open_ = masked.find("(", found.end())
                close = self.match.get(open_)
                body = self.body_after(close) if close is not None else None
                if body is None or close is None:
                    continue  # an overload signature
                yield Decl(found.group(2), exported, pos, body[1] + 1, open_, self.params(open_, close), body, None)
            elif found.group(3):  # const, let, var
                assign = ASSIGN.search(masked, found.end())
                while assign is not None and self.depth(assign.start()) != 0:
                    assign = ASSIGN.search(masked, assign.end())
                if assign is None:
                    continue
                init = assign.end()
                yield self.constant(found.group(4), exported, pos, init)

    def constant(self, name: str, exported: bool, pos: int, init: int) -> Decl:
        masked = self.masked
        arrow = ARROW_PARAMS.match(masked, init) or FUNCTION_EXPR.match(masked, init)
        if arrow is not None:
            open_ = arrow.end() - 1
            close = self.match.get(open_)
            if close is not None:
                params = self.params(open_, close)
                if masked[arrow.start() : arrow.end()].strip().startswith(("function", "async function")):
                    body = self.body_after(close)
                    if body is not None:
                        return Decl(name, exported, pos, body[1] + 1, open_, params, body, None)
                to = masked.find("=>", close)
                between = masked[close + 1 : to] if to >= 0 else ""
                if to >= 0 and (not between.strip() or between.strip().startswith(":")) and "{" not in between:
                    return self.arrow(name, exported, pos, open_, params, to + 2)
        ident = IDENT_ARROW.match(masked, init)
        if ident is not None:
            return self.arrow(name, exported, pos, init, (ident.group(1),), ident.end())
        end = self.statement_end(init)
        return Decl(name, exported, pos, end, init, None, None, (init, end))

    def arrow(self, name: str, exported: bool, pos: int, inner: int, params: tuple[str, ...], after: int) -> Decl:
        start = after + len(self.masked[after:]) - len(self.masked[after:].lstrip())
        if self.masked.startswith("{", start) and start in self.match:
            return Decl(name, exported, pos, self.match[start] + 1, inner, params, (start + 1, self.match[start]), None)
        end = self.statement_end(start)
        return Decl(name, exported, pos, end, inner, params, None, (start, end))

    def find_calls(self) -> Iterable[Call]:
        masked = self.masked
        for found in CALL.finditer(masked):
            name = found.group(1)
            if name in NOT_CALLS:
                continue
            p = found.end()
            if masked[p] == "<":
                depth, k = 0, p
                while k < len(masked) and k < p + 400:
                    if masked[k] in "([{" and k in self.match:  # `<{ ok: boolean; n: number }>`
                        k = self.match[k]
                    elif masked[k] == "<":
                        depth += 1
                    elif masked[k] == ">" and masked[k - 1] != "=":
                        depth -= 1
                        if depth == 0:
                            break
                    elif masked[k] == ";":
                        break
                    k += 1
                if depth != 0:
                    continue
                p = k + 1
                while p < len(masked) and masked[p] in " \t\r\n":
                    p += 1
            if p >= len(masked) or masked[p] != "(" or p not in self.match:
                continue
            if re.search(r"\bfunction\s*\*?\s*$", masked[max(0, found.start() - 12) : found.start()]):
                continue
            yield Call(found.start(), name, p, self.match[p])

    def calls_in(self, start: int, end: int) -> list[Call]:
        return self.calls[bisect_left(self.call_offsets, start) : bisect_left(self.call_offsets, end)]

    def args(self, call: Call) -> list[tuple[int, int]]:
        spans, start, base = [], call.open + 1, self.depth(call.open) + 1
        for found in re.finditer(",", self.masked[call.open + 1 : call.close]):
            k = call.open + 1 + found.start()
            if self.depth(k) == base:
                spans.append((start, k))
                start = k + 1
        if self.text[start : call.close].strip():
            spans.append((start, call.close))
        return spans

    def decl_at(self, offset: int) -> Decl | None:
        k = bisect_right([d.start for d in self.order], offset) - 1
        if k >= 0 and self.order[k].start <= offset < self.order[k].end:
            return self.order[k]
        return None

    def local(self, name: str, decl: Decl, at: int) -> tuple[int, int] | None:
        """The initialiser of the last ``const``/``let`` named ``name`` in ``decl`` before ``at``."""
        if decl.start not in self.locals:
            self.locals[decl.start] = [
                (found.start(), found.group(1), found.end())
                for found in LOCAL.finditer(self.masked, decl.inner, decl.end)
            ]
        best = None
        for start, local_name, init in self.locals[decl.start]:
            if start >= at:
                break
            if local_name == name:
                best = init
        return None if best is None else (best, self.statement_end(best, comma=True))

    def returns(self, decl: Decl) -> list[tuple[int, int]]:
        """Spans of the values ``decl`` returns (not those of functions nested in it)."""
        if decl.value is not None and decl.params is not None:
            return [decl.value]
        if decl.body is None:
            return []
        start, end = decl.body
        nested = []
        for found in re.finditer(r"=>\s*\{|\bfunction\b", self.masked[start:end]):
            k = start + found.start()
            brace = self.masked.find("{", k)
            if found.group().startswith("function"):
                paren = self.masked.find("(", k)
                brace = self.masked.find("{", self.match.get(paren, paren))
            if brace in self.match:
                nested.append((brace, self.match[brace]))
        out = []
        for found in RETURN.finditer(self.masked, start, end):
            if any(a <= found.start() < b for a, b in nested):
                continue
            stop = self.statement_end(found.end())
            if self.text[found.end() : stop].strip():
                out.append((found.end(), stop))
        return out


class Scope(NamedTuple):
    module: Module
    decl: Decl | None  # the top-level declaration evaluated in (its parameters and locals)
    at: int  # locals declared before this offset are visible
    bound: Mapping[str, tuple[tuple, Scope]]  # parameters bound to a caller's arguments
    depth: int


# ── Evaluation ────────────────────────────────────────────────────────────


class Request(NamedTuple):
    method: str  # GET, POST, ..., "?" when unknown, "" for a link
    path: str  # normalised path, or the source when not resolved
    resolved: bool
    handlers: tuple[str, ...] = ()  # "METHOD file:function" for a link, "file:function" otherwise


class Row(NamedTuple):
    module: str
    name: str  # the exported function or constant
    requests: tuple[Request, ...]
    link: bool = False  # it builds a URL for a link or download rather than sending a request


class Program:
    def __init__(self, files: Iterable[str], read: Callable[[str], str]):
        self.texts: dict[str, str] = {}
        self.reader = read
        self.files = set(files)
        self.modules: dict[str, Module] = {}
        self.requesters: dict[tuple[str, str], str | None] = {FETCH: ""}  # key -> URL prefix (None: helper)
        client = self.module(CLIENT_TS)
        base = client.decls.get("API_BASE")
        prefix = self.literal(client, base) if base else None
        if prefix is None:
            raise ValueError(f"{CLIENT_TS}: cannot read the API_BASE prefix")
        self.requesters[APIREQUEST] = prefix

    def read(self, path: str) -> str:
        if path not in self.texts:
            self.texts[path] = self.reader(path).replace("\r\n", "\n")
        return self.texts[path]

    def module(self, path: str) -> Module:
        if path not in self.modules:
            self.modules[path] = Module(path, self.read(path))
        return self.modules[path]

    def literal(self, module: Module, decl: Decl) -> str | None:
        if decl.value is None:
            return None
        alts = self.strings(self.node(module, *decl.value), Scope(module, None, 0, {}, 0))
        if len(alts) == 1 and all(isinstance(p, str) for p in alts[0].parts):
            return "".join(alts[0].parts)
        return None

    def node(self, module: Module, start: int, end: int) -> tuple:
        return sub_node(module.text[start:end].strip())

    def resolve_import(self, path: str, spec: str) -> str | None:
        if spec.startswith("@/"):
            base = FRONTEND + spec[2:]
        elif spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        else:
            return None
        for candidate in (base + ".ts", base + ".tsx", base + "/index.ts", base + "/index.tsx", base):
            if candidate in self.files:
                return candidate
        return None

    def top(self, module: Module, name: str) -> tuple[Module, Decl] | None:
        if name in module.decls:
            return module, module.decls[name]
        if name in module.imports:
            spec, imported = module.imports[name]
            path = self.resolve_import(module.path, spec)
            if path is not None:
                other = self.module(path)
                decl = other.decls.get(imported)
                if decl is not None and decl.exported:
                    return other, decl
        return None

    def target(self, module: Module, name: str) -> tuple[str, str] | None:
        found = self.top(module, name)
        if found is not None:
            return found[0].path, found[1].name
        return FETCH if name == "fetch" else None

    def requester(self, module: Module, name: str) -> tuple[str, str] | None:
        """The request function or helper ``name`` calls in ``module``, without loading other modules."""
        if name in module.decls:
            key = (module.path, name)
        elif name in module.imports:
            spec, imported = module.imports[name]
            key = (self.resolve_import(module.path, spec) or "", imported)
        else:
            key = FETCH if name == "fetch" else ("", "")
        return key if key in self.requesters else None

    def lookup(self, name: str, scope: Scope) -> tuple:
        """("value", node, scope), ("param", Param) or ("function", module, decl)."""
        if name in scope.bound:
            node, bound_scope = scope.bound[name]
            return ("value", node, bound_scope)
        module, decl = scope.module, scope.decl
        if decl is not None:
            local = module.local(name, decl, scope.at)
            if local is not None:
                return ("value", self.node(module, *local), scope._replace(at=local[0], depth=scope.depth + 1))
            if decl.params and name in decl.params:
                return ("param", Param(name, f"{module.path}:{decl.name}", name))
        found = self.top(module, name)
        if found is not None:
            other, target = found
            if target.params is not None:
                return ("function", other, target)
            if target.value is not None:
                return ("value", self.node(other, *target.value), Scope(other, None, 0, {}, scope.depth + 1))
        return ("param", Param(name))

    def function(self, node: tuple, scope: Scope) -> tuple[Module, Decl] | None:
        """The function a callee names, following ``const alias = fn``."""
        for _ in range(4):
            if node[0] != "name":
                return None
            found = self.lookup(node[1], scope)
            if found[0] == "function":
                return found[1], found[2]
            if found[0] != "value":
                return None
            node, scope = found[1], found[2]
        return None

    def object_value(self, node: tuple, scope: Scope) -> tuple[tuple, Scope] | None:
        for _ in range(6):
            if node[0] == "obj":
                return node[1], scope
            if node[0] == "name":
                found = self.lookup(node[1], scope)
                if found[0] != "value":
                    return None
                node, scope = found[1], found[2]
            elif node[0] == "member":
                outer = self.object_value(node[1], scope)
                value = dict((k, v) for k, v in outer[0] if k != "...").get(node[2]) if outer else None
                if value is None or outer is None:
                    return None
                node, scope = value, outer[1]
            else:
                return None
        return None

    def bind(self, decl: Decl, args: Iterable[tuple], scope: Scope) -> dict[str, tuple[tuple, Scope]]:
        bound = {}
        for name, arg in zip(decl.params or (), args, strict=False):
            if arg[0] == "spread":
                break
            if name:
                bound[name] = (arg, scope)
        return bound

    def truth(self, module: Module, decl: Decl, name: str, args: list[tuple], bound: Mapping) -> bool | None:
        """Parameter ``name``'s truthiness in this call: from a literal argument
        (or a constant naming one), or for a missing argument its literal
        default (``undefined`` without one). None when it cannot be read."""
        if name in bound:
            node, scope = bound[name]
            if node[0] == "name":
                found = self.lookup(node[1], scope)
                node = found[1] if found[0] == "value" else ("unknown", "")
        elif decl.params and name in decl.params and not any(arg[0] == "spread" for arg in args):
            span = module.default(decl, name)
            node = self.node(module, *span) if span else ("lit", "undefined")
        else:
            return None
        if node[0] == "lit":
            return node[1] == "true"
        if node[0] == "str" and node[1] != "0":  # a number is a "str" node too: 0 is false
            return node[1] != ""
        return None

    def live_returns(self, module: Module, decl: Decl, args: list[tuple], bound: Mapping) -> list[tuple[int, int]]:
        """``decl``'s returns, less those an ``if`` on a parameter rules out for these arguments."""
        return [
            (start, end)
            for start, end in module.returns(decl)
            if all(
                self.truth(module, decl, name, args, bound) in (None, want)
                for name, want in module.conditions(decl, start)
            )
        ]

    def inline(self, module: Module, decl: Decl, args: Iterable[tuple], scope: Scope) -> list[Alt]:
        if scope.depth > MAX_DEPTH:
            return unknown(decl.name)
        args = list(args)
        bound = self.bind(decl, args, scope)
        out: list[Alt] = []
        for start, end in self.live_returns(module, decl, args, bound):
            out += self.strings(self.node(module, start, end), Scope(module, decl, start, bound, scope.depth + 1))
        return unique(out)[:MAX_ALTS] or unknown(decl.name)

    def owner(self, node: tuple, scope: Scope) -> Param:
        """The parameter a member chain starts from, for ``host.id``."""
        while node[0] in ("member", "index", "call"):
            node = node[1]
        if node[0] == "name":
            found = self.lookup(node[1], scope)
            if found[0] == "param":
                return found[1]
        return Param("")

    def strings(self, node: tuple, scope: Scope) -> list[Alt]:
        """The alternatives of a string-valued expression."""
        if scope.depth > MAX_DEPTH:
            return unknown()
        kind = node[0]
        if kind == "str":
            return [Alt((node[1],), EMPTY)]
        if kind == "tpl":
            return concat([Alt((p,), EMPTY)] if isinstance(p, str) else self.strings(p, scope) for p in node[1])
        if kind == "add":
            return concat(self.strings(n, scope) for n in node[1])
        if kind == "cond":
            yes = tagged(self.strings(node[2], scope), (node[1], "yes"))
            return unique(yes + tagged(self.strings(node[3], scope), (node[1], "no")))[:MAX_ALTS]
        if kind == "or":
            return self.strings(node[1][0], scope)
        if kind == "name":
            found = self.lookup(node[1], scope)
            if found[0] == "value":
                return self.strings(found[1], found[2])
            return [Alt((found[1] if found[0] == "param" else Param(node[1]),), EMPTY)]
        if kind == "member":
            obj = self.object_value(node[1], scope)
            value = dict((k, v) for k, v in obj[0] if k != "...").get(node[2]) if obj else None
            if obj is not None and value is not None:
                return self.strings(value, obj[1])
            root = self.owner(node, scope)
            return [Alt((Param(node[2], root.owner, root.root),), EMPTY)]
        if kind == "index":
            return self.lookup_index(node, scope)
        if kind == "call":
            return self.call_value(node, scope)
        if kind == "lit":  # a null or undefined URL sends no request
            return [Alt((node[1],), EMPTY)] if node[1] in ("true", "false") else []
        if kind == "unknown":
            words = re.findall(r"[A-Za-z_$][\w$]*", node[1])
            return unknown(words[-1] if words else "?")
        return unknown()

    def lookup_index(self, node: tuple, scope: Scope) -> list[Alt]:
        obj = self.object_value(node[1], scope)
        if obj is None:
            return unknown(node[2][1] if node[2][0] == "name" else "?")
        props = [(k, v) for k, v in obj[0] if k != "..."]
        keys = self.strings(node[2], scope)
        known = [a for a in keys if all(isinstance(p, str) for p in a.parts)]
        if known and len(known) == len(keys):
            wanted = {"".join(a.parts) for a in known}
            props = [(k, v) for k, v in props if k in wanted]
        out: list[Alt] = []
        for key, value in props:
            out += tagged(self.strings(value, obj[1]), (repr(node[2]), key))
        return unique(out)[:MAX_ALTS] or unknown()

    def call_value(self, node: tuple, scope: Scope) -> list[Alt]:
        callee, args = node[1], node[2]
        if callee[0] == "name" and callee[1] in PASSTHROUGH:
            return self.strings(args[0], scope) if args else [Alt(("",), EMPTY)]
        if callee[0] == "member" and callee[2] in ("toString", "trim"):
            return self.strings(callee[1], scope)
        found = self.function(callee, scope)
        if found is not None:
            return self.inline(found[0], found[1], args, scope)
        return unknown(callee[1] if callee[0] == "name" else callee[2] if callee[0] == "member" else "?")

    def methods(self, node: tuple | None, scope: Scope) -> list[tuple[str, frozenset]]:
        found = self.method_of(node, scope) if node is not None else None
        return found if found is not None else [("GET", EMPTY)]

    def method_of(self, node: tuple, scope: Scope) -> list[tuple[str, frozenset]] | None:
        """The ``method`` an options expression sets, or None when it sets none."""
        if scope.depth > MAX_DEPTH:
            return [("?", EMPTY)]
        kind = node[0]
        if kind == "obj":
            for key, value in reversed(node[1]):
                if key == "method":
                    return [(method_text(alt), alt.picks) for alt in self.strings(value, scope)]
                if key == "...":
                    found = self.method_of(value, scope)
                    if found is not None:
                        return found
            return None
        if kind == "name":
            looked = self.lookup(node[1], scope)
            return self.method_of(looked[1], looked[2]) if looked[0] == "value" else None
        if kind == "cond":
            out = []
            for branch, value in (("yes", node[2]), ("no", node[3])):
                for method, picks in self.method_of(value, scope) or [("GET", EMPTY)]:
                    merged = consistent(picks, frozenset({(node[1], branch)}))
                    if merged is not None:
                        out.append((method, merged))
            return out
        if kind == "call":
            function = self.function(node[1], scope)
            if function is None:
                return [("?", EMPTY)]
            module, decl = function
            args = list(node[2])
            bound = self.bind(decl, args, scope)
            out = []
            for start, end in self.live_returns(module, decl, args, bound):
                inner = Scope(module, decl, start, bound, scope.depth + 1)
                out += self.method_of(self.node(module, start, end), inner) or []
            return unique(out) or None
        return None

    def args(self, module: Module, call: Call) -> list[tuple]:
        return [self.node(module, start, end) for start, end in module.args(call)]

    def requester_calls(self, module: Module, start: int, end: int) -> list[Call]:
        return [c for c in module.calls_in(start, end) if self.requester(module, c.name)]

    def expand(self, module: Module, call: Call, scope: Scope) -> list[tuple[str, str, Alt]]:
        """(method, prefix, URL) of each request a call sends, through request helpers."""
        key = self.requester(module, call.name)
        if key is None or scope.depth > MAX_DEPTH:
            return []
        args = self.args(module, call)
        prefix = self.requesters[key]
        if prefix is not None:
            urls = self.strings(args[0], scope) if args else unknown()
            out = []
            for method, picks in self.methods(args[1] if len(args) > 1 else None, scope):
                for alt in urls:
                    if consistent(alt.picks, picks) is not None:
                        out.append((method, prefix, alt))
            return out
        helper_module = self.module(key[0])
        helper = helper_module.decls[key[1]]
        bound = self.bind(helper, args, scope)
        out = []
        for inner in self.requester_calls(helper_module, helper.start, helper.end):
            out += self.expand(helper_module, inner, Scope(helper_module, helper, inner.offset, bound, scope.depth + 1))
        return out


def method_text(alt: Alt) -> str:
    return "".join(alt.parts).upper() if all(isinstance(p, str) for p in alt.parts) else "?"


# ── Routes ────────────────────────────────────────────────────────────────


def segments(path: str) -> list[str]:
    return [s for s in path.rstrip("/").split("/")[1:]]


def score(route: list[str], call: list[str], loose: bool) -> int | None:
    """How well a route's segments match a call's: None when they do not."""
    if not route:
        return 0 if not call else None
    head = route[0]
    if head.startswith("{") and head.endswith(":path}"):
        best = None
        for k in range(1, len(call) - len(route) + 2):
            rest = score(route[1:], call[k:], loose)
            if rest is not None and (best is None or rest + 1 > best):
                best = rest + 1
        return best
    if not call:
        return None
    if "{" in call[0]:
        gain = 1 if head.startswith("{") else 0 if loose else None
    elif head.startswith("{"):
        gain = 1
    else:
        gain = 3 if head == call[0] else None
    if gain is None:
        return None
    rest = score(route[1:], call[1:], loose)
    return None if rest is None else rest + gain


class RouteIndex:
    def __init__(self, routes: Iterable[tuple[str, Route]]):
        self.handlers = route_handlers(routes)
        # Routes by method, then by their second segment (``*`` for a parameter): `/api/<here>/...`.
        self.by_method: dict[str, dict[str, list[tuple[list[str], str]]]] = defaultdict(lambda: defaultdict(list))
        for method, path in sorted(self.handlers):
            parts = segments(path)
            if parts and not parts[0].startswith("{"):  # not the SPA catch-all
                second = parts[1] if len(parts) > 1 and not parts[1].startswith("{") else "*"
                self.by_method[method][second].append((parts, path))

    def candidates(self, method: str, call: list[str], loose: bool) -> list[tuple[list[str], str]]:
        routes = self.by_method.get(method, {})
        if loose or len(call) < 2 or "{" in call[1]:
            return [route for group in routes.values() for route in group]
        return routes.get(call[1], []) + routes.get("*", [])

    def match(self, method: str, path: str, *, loose: bool = True) -> list[str]:
        """``file:function`` of the routes serving ``method path``, best matches only.

        ``loose=False`` skips the last resort of a ``{param}`` of ``path`` matching a route literal.
        """
        exact = self.handlers.get((method, path))
        if exact:
            return sorted(f"{module}:{handler}" for module, handler in exact)
        call = segments(path)
        for lax in (False, True) if loose else (False,):
            ranked = [(score(parts, call, lax), route) for parts, route in self.candidates(method, call, lax)]
            ranked = [(s, route) for s, route in ranked if s is not None]
            if ranked:
                best = max(s for s, _ in ranked)
                return sorted(
                    {
                        f"{module}:{handler}"
                        for s, route in ranked
                        if s == best
                        for module, handler in self.handlers[method, route]
                    }
                )
        return []

    def match_link(self, path: str) -> list[str]:
        """Handlers of a URL whose method is unknown: GET first, then any method, named."""
        found = self.match("GET", path)
        if found:
            return found
        return [
            f"{method} {handler}"
            for method in sorted(self.by_method)
            if method != "GET"
            for handler in self.match(method, path)
        ]


# ── The map ───────────────────────────────────────────────────────────────


class Scan(NamedTuple):
    rows: list[Row]  # exported hooks and link builders of ``src/api/``, in module and source order
    helpers: dict[str, list[str]]  # module -> exported request helpers (their URL comes from the caller)
    outside: list[Row]  # requests and literals elsewhere; ``name`` is the enclosing declaration
    consumers: dict[tuple[str, str], list[str]]  # (module, export) -> files importing it outside ``src/api/``


def is_api_module(path: str) -> bool:
    return path.startswith(API_DIR) and path.endswith(".ts") and not re.search(r"\.test\.tsx?$", path)


def find_helpers(program: Program, api: list[Module]) -> None:
    """Add to ``program.requesters`` each function whose request URL comes from a parameter callers pass a literal for."""
    callers: dict[tuple[str, str], list[tuple[Module, Call]]] = defaultdict(list)
    for module in api:
        for call in module.calls:
            key = program.target(module, call.name)
            if key is not None and key[0].startswith(API_DIR):
                callers[key].append((module, call))
    changed = True
    while changed:
        changed = False
        for module in api:
            for decl in module.order:
                key = (module.path, decl.name)
                if key in program.requesters or not decl.params or key not in callers:
                    continue
                used = set()
                for call in program.requester_calls(module, decl.start, decl.end):
                    for _, _, alt in program.expand(module, call, Scope(module, decl, call.offset, {}, 0)):
                        used |= {
                            p.root
                            for p in alt.parts
                            if isinstance(p, Param) and p.owner == f"{module.path}:{decl.name}"
                        }
                positions = [i for i, name in enumerate(decl.params) if name in used]
                if positions and any(passes_literal(program, m, c, positions) for m, c in callers[key]):
                    program.requesters[key] = None
                    changed = True


def passes_literal(program: Program, module: Module, call: Call, positions: list[int]) -> bool:
    args = program.args(module, call)
    scope = Scope(module, module.decl_at(call.offset), call.offset, {}, 0)
    for i in positions:
        if i < len(args):
            alts = program.strings(args[i], scope)
            if any(a.parts and isinstance(a.parts[0], str) for a in alts):
                return True
    return False


def requests(
    program: Program, routes: RouteIndex, module: Module, decl: Decl | None, calls: list[Call]
) -> list[Request]:
    out = []
    for call in calls:
        scope = Scope(module, decl, call.offset, {}, 0)
        spans = module.args(call)
        source = " ".join(module.text[spans[0][0] : spans[0][1]].split()) if spans else ""
        for method, prefix, alt in program.expand(module, call, scope):
            path, resolved = render(alt.parts)
            if resolved:
                out.append(Request(method, prefix + path, True, tuple(routes.match(method, prefix + path))))
            else:
                out.append(Request(method, source[:100], False))
    return unique(out)


def links(program: Program, routes: RouteIndex, module: Module, decl: Decl) -> list[Request]:
    """The ``/api/`` URLs an exported function or constant builds without sending them."""
    if "/api" not in module.text[decl.start : decl.end] and not any(
        name in module.text[decl.start : decl.end]
        for name, other in module.decls.items()
        if other.value is not None and other.params is None and "/api" in module.text[other.start : other.end]
    ):
        return []
    if decl.params is None:
        spans = [decl.value] if decl.value else []
    else:
        spans = module.returns(decl)
    out = []
    for start, end in spans:
        for alt in program.strings(program.node(module, start, end), Scope(module, decl, start, {}, 0)):
            path, resolved = render(alt.parts)
            if resolved and path.startswith("/api/"):
                out.append(Request("", path, True, tuple(routes.match_link(path))))
    return unique(out)


REFERENCE = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)(?:\s*\??\.\s*([A-Za-z_$][\w$]*))?")
MEMBER = re.compile(r"[{,]\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*[:(]")


def members(module: Module, decl: Decl) -> list[tuple[int, str]]:
    """(offset, key) of each property of a constant object literal (``remediationApi.hosts``)."""
    if decl.params is not None or decl.value is None:
        return []
    open_ = module.masked.find("{", decl.value[0], decl.value[1])
    if open_ < 0 or module.masked[decl.value[0] : open_].strip() or open_ not in module.match:
        return []
    base = module.depth(open_) + 1
    return [
        (found.start(1), found.group(1))
        for found in MEMBER.finditer(module.masked, open_, module.match[open_])
        if module.depth(found.start(1)) == base
    ]


class Requests(NamedTuple):
    """The requests each declaration of a module sends itself, and each member of a constant object."""

    own: dict[str, list[Request]]
    members: dict[tuple[str, str], list[Request]]  # (object, key)
    helpers: list[str]  # exported request helpers


def module_requests(program: Program, routes: RouteIndex, module: Module) -> Requests:
    found = Requests({}, {}, [])
    for decl in module.order:
        if (module.path, decl.name) in program.requesters:  # a helper: its rows are its callers'
            if decl.exported:
                found.helpers.append(decl.name)
            continue
        calls = program.requester_calls(module, decl.inner, decl.end)
        keys = members(module, decl) if calls else []
        if keys:
            offsets = [offset for offset, _ in keys]
            for call in calls:
                k = bisect_right(offsets, call.offset) - 1
                found.members.setdefault((decl.name, keys[k][1] if k >= 0 else ""), []).extend(
                    requests(program, routes, module, decl, [call])
                )
        elif calls:
            found.own[decl.name] = requests(program, routes, module, decl, calls)
    return found


def hook_rows(program: Program, routes: RouteIndex, module: Module, sent: Mapping[str, Requests]) -> list[Row]:
    """A row per exported declaration: its requests and those of the functions and object members it uses.

    Uses are references in the masked source: functions of the same module
    (followed through), exported functions of other ``src/api/`` modules (their
    own requests) and ``object.member`` functions.
    """
    mine = sent[module.path]
    rows: list[Row] = []
    reached: set[str] = set()
    for decl in module.order:
        if (module.path, decl.name) in program.requesters or not (decl.exported or decl.name in mine.own):
            continue
        if any(obj == decl.name for obj, _ in mine.members):
            rows += [
                Row(module.path, f"{obj}.{key}", tuple(unique(r)))
                for (obj, key), r in mine.members.items()
                if obj == decl.name
            ]
            continue
        if not decl.exported:
            continue
        found = list(mine.own.get(decl.name, []))
        queue, seen = [decl], {decl.name}
        while queue:
            current = queue.pop(0)
            for ref in REFERENCE.finditer(module.masked, current.inner, current.end):
                name, prop = ref.groups()
                other = module.decls.get(name)
                if other is not None and name not in seen:
                    seen.add(name)
                    reached.add(name)
                    queue.append(other)
                    found += mine.own.get(name, [])
                elif other is None and name in module.imports and name not in seen:
                    seen.add(name)
                    spec, imported = module.imports[name]
                    path = program.resolve_import(module.path, spec)
                    found += sent[path].own.get(imported, []) if path in sent else []
                if prop:
                    found += member_requests(program, module, sent, name, prop)
        if found:
            rows.append(Row(module.path, decl.name, tuple(unique(found))))
        elif built := links(program, routes, module, decl):
            rows.append(Row(module.path, decl.name, tuple(built), link=True))
    # A private function no exported one uses keeps a row of its own.
    rows += [
        Row(module.path, name, tuple(unique(r)))
        for name, r in mine.own.items()
        if not module.decls[name].exported and name not in reached
    ]
    return rows


def member_requests(
    program: Program, module: Module, sent: Mapping[str, Requests], name: str, prop: str
) -> list[Request]:
    if name in module.decls:
        path, obj = module.path, name
    elif name in module.imports:
        spec, obj = module.imports[name]
        path = program.resolve_import(module.path, spec) or ""
    else:
        return []
    return sent[path].members.get((obj, prop), []) if path in sent else []


def consumers_of(program: Program, files: list[str]) -> dict[tuple[str, str], list[str]]:
    out: dict[tuple[str, str], list[str]] = defaultdict(list)
    for path in files:
        if path.startswith(API_DIR):
            continue
        text = program.read(path)
        if "api/" not in text:
            continue
        for clause, spec in IMPORT.findall(text):
            target = program.resolve_import(path, spec)
            if target is None or not is_api_module(target):
                continue
            for local, (_, imported) in imports(clause, spec):
                if imported == "*":
                    names = set(re.findall(rf"\b{re.escape(local)}\.(\w+)", text))
                else:
                    names = {imported}
                for name in names:
                    out[target, name].append(path)
    return {key: sorted(set(paths)) for key, paths in out.items()}


def literal_requests(
    program: Program, routes: RouteIndex, module: Module, skip: list[tuple[int, int]]
) -> list[tuple[Decl | None, Request]]:
    """``/api/`` string and template literals outside the URL arguments already read."""
    out = []
    for found in re.finditer(r"(['\"`])/api/", module.text):
        start = found.start()
        if module.masked[start] != found.group(1) or any(a <= start < b for a, b in skip):
            continue
        if found.group(1) == "`":
            try:
                end = template_parts(module.text, start + 1)[1]
            except ParseError:
                continue
        else:
            end = module.text.find(found.group(1), start + 1) + 1
        decl = module.decl_at(start)
        node = sub_node(module.text[start:end])
        for alt in program.strings(node, Scope(module, decl, start, {}, 0)):
            path, resolved = render(alt.parts)
            if resolved:
                out.append((decl, Request("", path, True, tuple(routes.match_link(path)))))
    return out


def scan(routes: Iterable[tuple[str, Route]], files: Iterable[str], read: Callable[[str], str]) -> Scan:
    """Every request of the frontend's non-test sources ``files``, matched to ``routes``."""
    files = sorted(p for p in files if not re.search(r"\.test\.tsx?$", p))
    program = Program(files, read)
    index = RouteIndex(routes)
    api = [program.module(p) for p in files if is_api_module(p)]
    find_helpers(program, api)
    sent = {module.path: module_requests(program, index, module) for module in api}
    rows = [row for module in api for row in hook_rows(program, index, module, sent)]
    helpers = {path: found.helpers for path, found in sent.items() if found.helpers}
    outside: list[Row] = []
    # Only an exported helper can be called from another file: read just the files that call one.
    exported = sorted(
        name for (path, name) in program.requesters if not path or program.module(path).decls[name].exported
    )
    calling = re.compile(r"(?<![\w$.])(?:" + "|".join(map(re.escape, exported)) + r")\s*[<(]")
    for path in files:
        if not path.startswith(OUTSIDE_DIRS):
            continue
        text = program.read(path)
        if not re.search(r"['\"`]/api/", text) and not calling.search(text):
            continue
        module = program.module(path)
        calls = program.requester_calls(module, 0, len(module.text))
        found: dict[str, list[Request]] = defaultdict(list)
        for call in calls:
            decl = module.decl_at(call.offset)
            found[decl.name if decl else ""] += requests(program, index, module, decl, [call])
        for decl, request in literal_requests(program, index, module, [(c.open, c.close) for c in calls]):
            found[decl.name if decl else ""].append(request)
        for name, items in found.items():
            outside.append(Row(path, name, tuple(unique(items))))
    return Scan(rows, helpers, outside, consumers_of(program, files))


# ── Output ────────────────────────────────────────────────────────────────


def short(path: str) -> str:
    return path.removeprefix(FRONTEND)


def requests_text(requests: Iterable[Request]) -> str:
    """Requests in order; those served by the same handlers share one ``→ handler``."""
    groups: dict[object, list[Request]] = {}
    for request in requests:
        groups.setdefault(request.handlers if request.resolved and request.handlers else request, []).append(request)
    out = []
    for items in groups.values():
        first = items[0]
        if not first.resolved:
            out.append(f"`{first.method}` unresolved: `{first.path}`")
            continue
        where = ", ".join(f"`{r.method} {r.path}`" if r.method else f"`{r.path}` (link)" for r in items)
        handlers = " or ".join(f"`{h}`" for h in first.handlers) or "no registered route"
        out.append(f"{where} → {handlers}")
    return "; ".join(out)


def used_by(paths: list[str]) -> str:
    if not paths:
        return ""
    more = f" (+{len(paths) - CONSUMERS_SHOWN})" if len(paths) > CONSUMERS_SHOWN else ""
    return " · used by " + ", ".join(f"`{short(p)}`" for p in paths[:CONSUMERS_SHOWN]) + more


def stats(result: Scan) -> dict[str, int]:
    calls = [r for row in result.rows if not row.link for r in row.requests]
    return {
        "hooks": sum(1 for row in result.rows if not row.link),
        "links": sum(1 for row in result.rows if row.link),
        "calls": len(calls),
        "matched": sum(1 for r in calls if r.resolved and r.handlers),
        "unresolved": sum(1 for r in calls if not r.resolved),
        "no_route": sum(1 for r in calls if r.resolved and not r.handlers),
        "outside": sum(len(row.requests) for row in result.outside),
    }


def hook_endpoints(
    routes: Iterable[tuple[str, Route]],
    files: Iterable[str],
    read: Callable[[str], str],
    frontend_area: Callable[[str], str],
    split_map: Callable[..., dict[str, str]],
    result: Scan | None = None,
) -> dict[str, str]:
    """The ``hook-endpoints/`` files, written by the builder's ``split_map``; ``result`` is a ``scan`` of
    the same ``routes`` and ``files`` already made (the impact map reuses it)."""
    if result is None:
        result = scan(routes, files, read)
    return split_map(FOLDER, "Hook endpoints", INTRO, *hook_blocks(result, frontend_area))


def hook_blocks(
    result: Scan, frontend_area: Callable[[str], str]
) -> tuple[list[tuple[str, tuple[str, list[str]]]], dict[str, str]]:
    """Blocks and area descriptions for ``split_map``.

    A module goes to the frontend area (``frontend_area`` of the importing
    file's folder) most of its importers are in; a module only ``src/`` root
    files or no file imports goes to ``app``.
    """
    areas = {
        **{area: f"Modules imported mostly by `{area}` files" for area in AREA_ORDER},
        "app": "Modules imported only by `src/` root files, by other `src/api/` modules, or by no file",
        "outside-api": "Requests and `/api/` literals in `src/pages/`, `src/components/` and `src/lib/`",
        "no-route": "Requests no registered route serves, and totals",
    }
    by_module: dict[str, list[Row]] = defaultdict(list)
    for row in result.rows:
        by_module[row.module].append(row)
    importing: dict[str, set[str]] = defaultdict(set)  # module -> the files importing any of its exports
    for (module, _), users in result.consumers.items():
        importing[module].update(users)
    blocks: list[tuple[str, tuple[str, list[str]]]] = []
    missing: list[str] = []
    for path in sorted(set(by_module) | set(result.helpers)):
        lines = []
        if path in result.helpers:
            names = ", ".join(f"`{n}`" for n in result.helpers[path])
            lines.append(f"- Request helpers (the URL comes from the caller): {names}")
        for row in by_module[path]:
            users = result.consumers.get((path, row.name.split(".")[0]), [])
            lines.append(f"- `{row.name}`: " + requests_text(row.requests) + used_by(users))
            for request in row.requests:
                if request.resolved and not request.handlers:
                    missing.append(f"- `{short(path)}` `{row.name}`: `{request.method or 'link'} {request.path}`")
        importers = Counter(frontend_area(p.rsplit("/", 1)[0] + "/") for p in importing[path])
        importers.pop("api", None)  # `src/` root files
        ranked = sorted(
            importers.items(), key=lambda item: (-item[1], AREA_ORDER.index(item[0]) if item[0] in AREA_ORDER else 99)
        )
        blocks.append((ranked[0][0] if ranked else "app", (path, lines)))
    for row in result.outside:
        for request in row.requests:
            if request.resolved and not request.handlers:
                missing.append(
                    f"- `{short(row.module)}` `{row.name or '(module)'}`: `{request.method or 'link'} {request.path}`"
                )
    for path in sorted({row.module for row in result.outside}):
        lines = [
            f"- `{row.name or '(module)'}`: " + requests_text(row.requests)
            for row in result.outside
            if row.module == path
        ]
        blocks.append(("outside-api", (path, lines)))
    counts = stats(result)
    blocks.append(("no-route", ("No registered route", missing or ["- none"])))
    blocks.append(
        (
            "no-route",
            (
                "Totals",
                [
                    f"- {counts['hooks']} hooks and functions send {counts['calls']} requests: {counts['matched']} matched,"
                    f" {counts['no_route']} with no registered route, {counts['unresolved']} unresolved",
                    f"- {counts['links']} functions build `/api/` links; {counts['outside']} requests and literals outside `src/api/`",
                ],
            ),
        )
    )
    return blocks, areas


# Frontend areas in the order a tie is broken and the README lists them.
AREA_ORDER = [
    "pages-monitoring",
    "pages-network",
    "pages-devices",
    "pages-config",
    "pages-admin",
    "pages-other",
    "components",
    "lib",
    "other",
]
