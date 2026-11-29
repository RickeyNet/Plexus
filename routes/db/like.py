"""Case-insensitive substring search with ``LIKE``.

Not star re-exported by ``routes.database``: these build fragments and
parameters for the domain modules' queries, not part of the facade.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

__all__: list[str] = []


def like_contains(search: str) -> str:
    """The ``LIKE`` pattern that matches ``search`` anywhere in a lowered
    column: trimmed, lowered, with ``\\``, ``%`` and ``_`` escaped by a
    backslash so they match themselves (PostgreSQL's default ``LIKE``
    escape; ``ESCAPE '\\'`` says so explicitly)."""
    escaped = search.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def search_clause(columns: Iterable[str], search: str | None, params: list[Any]) -> str:
    """Case-insensitive substring match of ``search`` on any of ``columns``
    (trusted SQL fragments); appends one parameter per column. Empty when
    ``search`` is blank."""
    text = str(search or "").strip()
    if not text:
        return ""
    pattern = like_contains(text)
    parts = []
    for column in columns:
        parts.append(f"LOWER(COALESCE({column}, '')) LIKE ? ESCAPE '\\'")
        params.append(pattern)
    return "(" + " OR ".join(parts) + ")"
