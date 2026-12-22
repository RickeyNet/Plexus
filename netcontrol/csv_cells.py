"""CSV cells that are safe to open in a spreadsheet.

Kept free of other Plexus imports so any exporter (routes, integrations,
bulk import) can use it.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from typing import Any

# A cell starting with one of these is read as a formula by spreadsheet apps.
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_text_cell(value: object) -> str:
    """A user-entered text cell made safe to open in a spreadsheet: a leading
    apostrophe stops a value such as ``=cmd`` or ``@SUM(A1)`` running as a
    formula."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(CSV_FORMULA_PREFIXES) else text


def csv_text_row(row: dict[str, Any]) -> dict[str, Any]:
    """``row`` for a ``csv.DictWriter`` with every text value guarded by
    ``csv_text_cell``; numbers and other values are written as they are."""
    return {key: csv_text_cell(value) if isinstance(value, str) else value for key, value in row.items()}


def csv_cell(value: object) -> object:
    """One cell of an export: text guarded by ``csv_text_cell``, ``None`` as
    an empty cell, numbers as they are."""
    if isinstance(value, str):
        return csv_text_cell(value)
    return "" if value is None else value


def csv_document(columns: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    """A CSV file's text: the header, then each row with every cell through
    ``csv_cell``."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([csv_cell(cell) for cell in row])
    return output.getvalue()
