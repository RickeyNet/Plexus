"""A small arithmetic expression over one value ``x``, checked and evaluated
without ``eval``.

Used by custom OID profiles (``netcontrol/custom_oids.py``) to turn the
number a device answers into the value that is stored, such as ``x / 100``
(hundredths to units) or ``x * 8 / 1000000`` (bytes per second to
megabits per second).

The text is parsed with ``ast`` and only these nodes are accepted: number
literals, the name ``x``, ``+ - * / // %`` and ``**``, unary ``+`` and
``-``, parentheses, and calls of ``abs``, ``min``, ``max`` and ``round``
(one or two arguments). Anything else (another name, an attribute, a
subscript, a string, a comparison, a lambda...) is refused when the
expression is saved (``compile_expr``), so nothing but arithmetic ever
runs. An exponent is limited (``MAX_EXPONENT``) and a result that is not a
finite number, or a division by zero, gives None: the value is not stored.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Callable
from dataclasses import dataclass

MAX_LENGTH = 200
MAX_NODES = 64
MAX_EXPONENT = 64
VARIABLE = "x"

_BINARY: dict[type, Callable[[float, float], float]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}
_UNARY: dict[type, Callable[[float], float]] = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
}
_FUNCTIONS: dict[str, tuple[int, int]] = {"abs": (1, 1), "min": (2, 2), "max": (2, 2), "round": (1, 2)}


class ExprError(ValueError):
    """An expression that is not one ``compile_expr`` accepts."""


def _check(node: ast.AST, count: list[int]) -> None:
    count[0] += 1
    if count[0] > MAX_NODES:
        raise ExprError(f"the expression is too long (at most {MAX_NODES} parts)")
    if isinstance(node, ast.Expression):
        _check(node.body, count)
    elif isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ExprError("only numbers may be written in the expression")
    elif isinstance(node, ast.Name):
        if node.id != VARIABLE:
            raise ExprError(f"the only name allowed is {VARIABLE} (the value read)")
    elif isinstance(node, ast.BinOp):
        if type(node.op) not in _BINARY:
            raise ExprError("only + - * / // % and ** are allowed")
        if isinstance(node.op, ast.Pow) and not (
            isinstance(node.right, ast.Constant)
            and isinstance(node.right.value, (int, float))
            and not isinstance(node.right.value, bool)
            and abs(node.right.value) <= MAX_EXPONENT
        ):
            raise ExprError(f"an exponent must be a number of at most {MAX_EXPONENT}")
        _check(node.left, count)
        _check(node.right, count)
    elif isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY:
            raise ExprError("only + and - may stand before a value")
        _check(node.operand, count)
    elif isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS or node.keywords:
            raise ExprError(f"the only functions allowed are {', '.join(sorted(_FUNCTIONS))}")
        low, high = _FUNCTIONS[node.func.id]
        if not low <= len(node.args) <= high:
            raise ExprError(f"{node.func.id} takes {low if low == high else f'{low} or {high}'} values")
        for arg in node.args:
            _check(arg, count)
    else:
        raise ExprError("only arithmetic on x is allowed")


@dataclass(frozen=True)
class Expr:
    """A checked expression; ``evaluate(x)`` gives its value or None."""

    text: str
    tree: ast.Expression

    def evaluate(self, x: float) -> float | None:
        try:
            value = _eval(self.tree.body, float(x))
        except ArithmeticError, ValueError, TypeError:
            return None
        if isinstance(value, complex):
            return None
        value = float(value)
        return value if math.isfinite(value) else None


def _eval(node: ast.AST, x: float) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        return x
    if isinstance(node, ast.BinOp):
        return _BINARY[type(node.op)](_eval(node.left, x), _eval(node.right, x))
    if isinstance(node, ast.UnaryOp):
        return _UNARY[type(node.op)](_eval(node.operand, x))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        args = [_eval(arg, x) for arg in node.args]
        name = node.func.id
        if name == "abs":
            return abs(args[0])
        if name == "min":
            return min(args)
        if name == "max":
            return max(args)
        if len(args) == 2:
            return round(args[0], int(args[1]))
        return float(round(args[0]))
    raise ExprError("only arithmetic on x is allowed")  # never: compile_expr checked the tree


def compile_expr(text: str) -> Expr:
    """The checked expression of ``text``; ``ExprError`` with the reason
    when it is not one this module evaluates."""
    text = (text or "").strip()
    if not text:
        raise ExprError("the expression is empty")
    if len(text) > MAX_LENGTH:
        raise ExprError(f"the expression is longer than {MAX_LENGTH} characters")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError, ValueError:
        raise ExprError("the expression is not valid arithmetic") from None
    _check(tree, [0])
    return Expr(text=text, tree=tree)
