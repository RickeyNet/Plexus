"""The transform expression of custom OIDs (netcontrol/safe_expr.py): only
arithmetic on x is accepted, and evaluating never raises."""

from __future__ import annotations

import pytest
from netcontrol import safe_expr


@pytest.mark.parametrize(
    ("text", "x", "value"),
    [
        ("x", 5, 5.0),
        ("x / 100", 1250, 12.5),
        ("x * 8 / 1000000", 125000, 1.0),
        ("(x - 32) * 5 / 9", 212, 100.0),
        ("-x + 1", 3, -2.0),
        ("x // 10 % 7", 95, 2.0),
        ("x ** 2", 3, 9.0),
        ("abs(x)", -4, 4.0),
        ("min(x, 100)", 250, 100.0),
        ("max(x, 0)", -1, 0.0),
        ("round(x / 3, 2)", 10, 3.33),
        ("round(x)", 2.6, 3.0),
        ("1e3 * x", 2, 2000.0),
    ],
)
def test_arithmetic(text, x, value):
    assert safe_expr.compile_expr(text).evaluate(x) == pytest.approx(value)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "empty"),
        ("x +", "not valid"),
        ("y * 2", "only name"),
        ("__import__('os').system('id')", "functions"),
        ("x.real", "only arithmetic"),
        ("x[0]", "only arithmetic"),
        ("'a' * x", "only numbers"),
        ("True + x", "only numbers"),
        ("x if x else 1", "only arithmetic"),
        ("x < 2", "only arithmetic"),
        ("lambda: 1", "only arithmetic"),
        ("x ** x", "exponent"),
        ("2 ** 1000", "exponent"),
        ("not x", "before a value"),
        ("x << 2", "only \\+"),
        ("abs(x, 1)", "takes 1"),
        ("min(x)", "takes 2"),
        ("round(x, ndigits=1)", "functions"),
        ("x+" * 40 + "x", "too long"),
        ("x" * 201, "longer than"),
    ],
)
def test_refused(text, reason):
    with pytest.raises(safe_expr.ExprError, match=reason):
        safe_expr.compile_expr(text)


@pytest.mark.parametrize(("text", "x"), [("x / 0", 1), ("x % 0", 1), ("x ** 64", 1e300), ("x * 1e308 * 10", 1e10)])
def test_a_value_that_cannot_be_computed_is_none(text, x):
    assert safe_expr.compile_expr(text).evaluate(x) is None
