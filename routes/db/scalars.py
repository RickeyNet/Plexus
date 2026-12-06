"""Read one value from a statement's first row.

Not star re-exported by ``routes.database``: these read cursors for the
domain modules, they are not part of the facade.
"""

from __future__ import annotations

from typing import Any, Protocol

__all__: list[str] = []


class _Cursor(Protocol):
    async def fetchone(self) -> Any: ...


class MissingRowError(RuntimeError):
    """A statement that always returns a row returned none."""


async def fetch_scalar(cursor: _Cursor, default: Any = None) -> Any:
    """The first column of ``cursor``'s next row, or ``default`` when there
    is no row. For ``COUNT(*)``, ``EXISTS``, ``MAX`` and the like."""
    row = await cursor.fetchone()
    if row is None:
        return default
    return row[0]


async def fetch_required_scalar(cursor: _Cursor, what: str) -> Any:
    """The first column of ``cursor``'s next row, e.g. the id of an
    ``INSERT ... RETURNING id``. Raises ``MissingRowError`` naming ``what``
    when there is no row."""
    row = await cursor.fetchone()
    if row is None:
        raise MissingRowError(f"{what}: the statement returned no row")
    return row[0]
