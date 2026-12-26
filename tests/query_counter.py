"""Count the SQL statements the app sends to the database.

The one statement counter for performance and query-shape tests: it wraps
``_PostgresConnectionCompat.execute`` (and, when asked, ``executemany``), the
layer every ``get_db()`` connection runs its statements through, records each
statement in a list and runs it as before. Statements a test makes itself
(fixtures, ``pg_raw``) are counted too while the patch is on, so start
counting after the setup or ``clear()`` the list before the measured call.

- ``count_statements(monkeypatch)``: patch until the test ends (or until the
  ``monkeypatch.context()`` passed in exits); returns the live list.
- ``statements_counted(monkeypatch)``: the same as a ``with`` block that
  undoes the patch at its end, for counting several calls separately.
- The ``count_queries`` fixture in ``conftest.py``: ``count_statements`` for
  the whole test.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator
from typing import Literal

import pytest
import routes.database as db


def count_statements(
    patcher: pytest.MonkeyPatch,
    *,
    executemany: bool = False,
    record: Literal["sql", "method"] = "sql",
    only: Callable[[str], bool] | None = None,
    this_thread: bool = False,
) -> list[str]:
    """Record every statement sent through the compat layer from now on.

    ``executemany``: count ``executemany`` calls too (one entry per call, not
    per row). ``record``: what each entry holds, the SQL text (``"sql"``) or
    the method name (``"execute"`` / ``"executemany"``). ``only``: record
    just the statements whose SQL it accepts. ``this_thread``: record just
    the statements of the thread that calls this, for a function the test runs
    itself while the app's background loops run on their own thread. Returns
    the list, filled in call order.
    """
    seen: list[str] = []
    compat = db._PostgresConnectionCompat
    caller = threading.get_ident()

    def counting(name: str):
        real = getattr(compat, name)

        async def wrapper(self, query, params=()):
            if (only is None or only(query)) and (not this_thread or threading.get_ident() == caller):
                seen.append(query if record == "sql" else name)
            return await real(self, query, params)

        return wrapper

    for name in ("execute", "executemany") if executemany else ("execute",):
        patcher.setattr(compat, name, counting(name))
    return seen


@contextlib.contextmanager
def statements_counted(monkeypatch: pytest.MonkeyPatch, **options) -> Iterator[list[str]]:
    """``count_statements`` (same ``options``) for the ``with`` block only."""
    with monkeypatch.context() as patch:
        yield count_statements(patch, **options)
