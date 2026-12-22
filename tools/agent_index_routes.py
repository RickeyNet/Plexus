"""Read Plexus's built-in FastAPI registrations without importing the application.

Only source-level patterns are evaluated: literals, names, string composition,
router includes, and the registration loops used by the SPA and DCIM. The
runtime parity test detects registration patterns this scanner does not see.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from importlib.util import resolve_name
from typing import NamedTuple

APP_PY = "netcontrol/app.py"
DCIM_PY = "netcontrol/routes/dcim.py"
ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace", "websocket", "api_route"}
Router = tuple[str, str]  # module file, variable


class Route(NamedTuple):
    method: str
    path: str
    handler: str
    router: str
    dependencies: tuple[str, ...]


_TREES: dict[tuple[str, str], ast.Module] = {}


def parse(text: str, filename: str = "<unknown>", *, keep: bool = True) -> ast.Module:
    """``ast.parse``, once per file text, for the files several maps read.

    Keyed by name and text, so a caller that reads other text (a test's stand-in
    sources) gets its own tree. Callers only read the trees. ``keep=False`` uses
    a kept tree but does not keep its own: keeping a tree of every file costs
    about 700 MB for 2 s.
    """
    key = (filename, text)
    if (tree := _TREES.get(key)) is None:
        tree = ast.parse(text, filename=filename)
        if keep:
            _TREES[key] = tree
    return tree


def keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def argument(call: ast.Call, position: int, name: str) -> ast.expr:
    value = call.args[position] if len(call.args) > position else keyword(call, name)
    if value is None:
        raise ValueError(f"missing {name} in {ast.unparse(call)}")
    return value


def assignments(body: list[ast.stmt]) -> dict[str, ast.expr]:
    values = {}
    for stmt in body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    values[target.id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            values[stmt.target.id] = stmt.value
    return values


def dotted(path: str) -> str:
    """The dotted module name of a repo-relative ``.py`` path."""
    return path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")


def import_source(stmt: ast.ImportFrom, path: str) -> str:
    """The dotted module a ``from ... import`` in ``path`` reads, a relative one resolved."""
    module = stmt.module or ""
    if stmt.level:
        return resolve_name("." * stmt.level + module, path.rsplit("/", 1)[0].replace("/", "."))
    return module


class Sources:
    def __init__(self, paths: Iterable[str], read: Callable[[str], str]):
        self.read = read
        self.modules = {dotted(p): p for p in paths}
        self.trees: dict[str, ast.Module] = {}
        self.values: dict[str, dict[str, ast.expr]] = {}
        self.imports: dict[str, dict[str, Router]] = {}

    def load(self, path: str) -> ast.Module:
        if path not in self.trees:
            tree = parse(self.read(path), path)
            self.trees[path] = tree
            self.values[path] = assignments(tree.body)
            imports = self.imports[path] = {}
            for stmt in tree.body:
                if isinstance(stmt, ast.ImportFrom):
                    module = import_source(stmt, path)
                    for name in stmt.names:
                        local = name.asname or name.name
                        if submodule := self.modules.get(f"{module}.{name.name}"):
                            imports[local] = (submodule, "")
                        elif module in self.modules:
                            imports[local] = (self.modules[module], name.name)
                elif isinstance(stmt, ast.Import):
                    for name in stmt.names:
                        if name.name in self.modules:
                            imports[name.asname or name.name] = (self.modules[name.name], "")
        return self.trees[path]

    def ref(self, path: str, node: ast.expr) -> Router | None:
        self.load(path)
        imports = self.imports[path]
        if isinstance(node, ast.Name):
            return imports.get(node.id, (path, node.id))
        if isinstance(node, ast.Attribute):
            module = imports.get(ast.unparse(node.value))
            if module is not None and not module[1]:
                return module[0], node.attr
        return None

    def expression(self, path: str, node: ast.expr) -> ast.expr:
        """Resolve module names and imported members, leaving compound expressions as AST."""
        self.load(path)
        ref = self.ref(path, node)
        if ref and ref[1]:
            self.load(ref[0])
            return self.values[ref[0]].get(ref[1], node)
        return node

    def string(self, path: str, node: ast.expr, locals_: dict[str, str] | None = None) -> str:
        locals_ = locals_ or {}

        def render(file: str, expr: ast.expr, seen: frozenset[Router]) -> str:
            if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
                return expr.value
            if isinstance(expr, ast.JoinedStr):
                return "".join(render(file, part, seen) for part in expr.values)
            if isinstance(expr, ast.FormattedValue) and expr.conversion == -1 and expr.format_spec is None:
                return render(file, expr.value, seen)
            if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
                return render(file, expr.left, seen) + render(file, expr.right, seen)
            if file == path and (key := ast.unparse(expr)) in locals_:
                return locals_[key]
            ref = self.ref(file, expr)
            if ref and ref not in seen:
                self.load(ref[0])
                if value := self.values[ref[0]].get(ref[1]):
                    return render(ref[0], value, seen | {ref})
            raise ValueError(f"{file}:{expr.lineno}: cannot resolve route string {ast.unparse(expr)}")

        return render(path, node, frozenset())

    def sequence(self, path: str, node: ast.expr) -> list[ast.expr]:
        value = self.expression(path, node)
        if isinstance(value, ast.List | ast.Tuple):
            return value.elts
        raise ValueError(f"{path}:{node.lineno}: expected a fixed sequence, got {ast.unparse(node)}")


def dependency(call: ast.AST | None) -> str | None:
    if not isinstance(call, ast.Call):
        return None
    name = ast.unparse(call.func).rsplit(".", 1)[-1]
    if name not in {"Depends", "Security"}:
        return None
    if name == "Security" or not (call.args or keyword(call, "dependency") is not None):
        return ast.unparse(call)
    return ast.unparse(argument(call, 0, "dependency"))


def dependencies(sources: Sources, path: str, call: ast.Call) -> tuple[str, ...]:
    node = keyword(call, "dependencies")
    if node is None or (isinstance(node, ast.Constant) and node.value is None):
        return ()
    return tuple(dependency(item) or ast.unparse(item) for item in sources.sequence(path, node))


def parameter_dependencies(func: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, ...]:
    args = func.args
    default_deps = [dependency(node) for node in [*args.defaults, *args.kw_defaults]]
    annotation_deps = [
        dependency(node)
        for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]
        if arg.annotation is not None
        for node in ast.walk(arg.annotation)
    ]
    return tuple(dep for dep in [*default_deps, *annotation_deps] if dep is not None)


def direct_calls(body: list[ast.stmt], method: str) -> Iterator[ast.Call]:
    for stmt in body:
        if isinstance(stmt, ast.Expr) and isinstance(call := stmt.value, ast.Call):
            if isinstance(call.func, ast.Attribute) and call.func.attr == method:
                yield call


def programmatic_routes(sources: Sources, path: str, body: list[ast.stmt]) -> Iterator[tuple[ast.Call, dict[str, str]]]:
    for call in direct_calls(body, "add_api_route"):
        yield call, {}
    for stmt in body:
        if isinstance(stmt, ast.For) and isinstance(stmt.target, ast.Name):
            calls = list(direct_calls(stmt.body, "add_api_route"))
            if calls:
                for item in sources.sequence(path, stmt.iter):
                    for call in calls:
                        yield call, {stmt.target.id: sources.string(path, item)}
    if path == DCIM_PY:
        # DCIM registers five CRUD handlers per entry in its declarative
        # _Resource(kind, path, ...) registry. Read both the entries and the
        # actual add_api_route calls, not a second list of endpoints.
        register = next(stmt for stmt in body if isinstance(stmt, ast.FunctionDef) and stmt.name == "_register")
        local = assignments(register.body)
        for resource in sources.sequence(path, sources.values[path]["_RESOURCES"]):
            if not isinstance(resource, ast.Call):
                raise ValueError("expected a DCIM _Resource declaration")
            resource_path = sources.string(path, argument(resource, 1, "path"))
            base = sources.string(path, local["base"], {"res.path": resource_path})
            for call in direct_calls(register.body, "add_api_route"):
                yield call, {"base": base}


def methods(sources: Sources, path: str, call: ast.Call, method: str) -> list[str]:
    if method not in {"api_route", "add_api_route"}:
        return ["WS" if method == "websocket" else method.upper()]
    node = keyword(call, "methods")
    if node is None or (isinstance(node, ast.Constant) and node.value is None):
        return ["GET"]
    return [sources.string(path, item).upper() for item in sources.sequence(path, node)]


def registered_routes(paths: list[str], read: Callable[[str], str]) -> Iterator[tuple[str, Route]]:
    """Yield (module file, route) for FastAPI registrations reachable from app."""
    sources = Sources(paths, read)
    routers: dict[Router, tuple[str, tuple[str, ...]]] = {}
    includes: dict[Router, list[tuple[Router, str, tuple[str, ...]]]] = defaultdict(list)
    routes: dict[Router, list[Route]] = defaultdict(list)
    for path in paths:
        if path != APP_PY and not path.startswith("netcontrol/routes/"):
            continue
        tree = sources.load(path)
        for name, node in sources.values[path].items():
            if isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] in {"APIRouter", "FastAPI"}:
                prefix = keyword(node, "prefix")
                routers[path, name] = (
                    sources.string(path, prefix) if prefix else "",
                    dependencies(sources, path, node),
                )
        for call in direct_calls(tree.body, "include_router"):
            assert isinstance(call.func, ast.Attribute)
            parent = sources.ref(path, call.func.value)
            child = sources.ref(path, argument(call, 0, "router"))
            if parent is None or child is None:
                raise ValueError(f"{path}:{call.lineno}: cannot resolve router inclusion")
            prefix = keyword(call, "prefix")
            includes[parent].append(
                (child, sources.string(path, prefix) if prefix else "", dependencies(sources, path, call))
            )
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for decorator in func.decorator_list:
                if not (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in ROUTE_METHODS
                ):
                    continue
                router = sources.ref(path, decorator.func.value)
                if router not in routers:
                    continue
                url = sources.string(path, argument(decorator, 0, "path"))
                deps = dependencies(sources, path, decorator) + parameter_dependencies(func)
                for method in methods(sources, path, decorator, decorator.func.attr):
                    routes[router].append(Route(method, url, func.name, router[1], deps))
        for call, locals_ in programmatic_routes(sources, path, tree.body):
            assert isinstance(call.func, ast.Attribute)
            receiver = call.func.value
            if path == APP_PY and isinstance(receiver, ast.Attribute) and receiver.attr == "router":
                receiver = receiver.value  # app.router.add_api_route
            router = sources.ref(path, receiver)
            if router not in routers:
                continue
            handler = ast.unparse(argument(call, 1, "endpoint"))
            url = sources.string(path, argument(call, 0, "path"), locals_)
            for method in methods(sources, path, call, "add_api_route"):
                routes[router].append(Route(method, url, handler, router[1], dependencies(sources, path, call)))

    def mounted(key: Router, mount_prefix: str, mount_deps: tuple[str, ...]) -> Iterator[tuple[str, Route]]:
        router_prefix, router_deps = routers[key]
        for route in routes[key]:
            yield (
                key[0],
                route._replace(
                    path=mount_prefix + router_prefix + route.path,
                    dependencies=mount_deps + router_deps + route.dependencies,
                ),
            )
        for child, prefix, deps in includes[key]:
            # The parent prefixes child routes and supplies its router-level deps too.
            yield from mounted(child, mount_prefix + router_prefix + prefix, mount_deps + router_deps + deps)

    yield from mounted((APP_PY, "app"), "", ())
