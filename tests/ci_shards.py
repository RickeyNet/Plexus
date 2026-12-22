"""Split the suite into shards for CI (``PLEXUS_TEST_SHARD``, e.g. ``2/4``).

CI runs the full suite as several jobs side by side (``test-shard`` in
``.github/workflows/ci.yml``), each with ``PLEXUS_TEST_SHARD=<k>/<n>``. The
hook in ``conftest.py`` keeps the tests of shard ``k`` and deselects the rest.
A test file is never split: its tests stay on one shard. The files are dealt
out by test count, largest first, each to the shard with the fewest tests so
far, so every shard works out the same split from the same collection and
each test runs on exactly one of them. Unset: the whole suite, as before.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable


def parse_shard(value: str) -> tuple[int, int] | None:
    """``"2/4"`` as ``(2, 4)``; ``None`` for an empty value. Raises
    ``ValueError`` for anything else, so a typo cannot run the wrong tests."""
    text = (value or "").strip()
    if not text:
        return None
    index, sep, total = text.partition("/")
    if not sep or not index.strip().isdigit() or not total.strip().isdigit():
        raise ValueError(f"PLEXUS_TEST_SHARD must look like 2/4, not {value!r}")
    k, n = int(index), int(total)
    if n < 1 or not 1 <= k <= n:
        raise ValueError(
            f"PLEXUS_TEST_SHARD must name a shard from 1/{max(n, 1)} to {max(n, 1)}/{max(n, 1)}, not {value!r}"
        )
    return k, n


def assign_files(files: Iterable[str], total: int) -> dict[str, int]:
    """The shard (1 to ``total``) of each test file. ``files`` holds one entry
    per collected test, so a file's weight is its number of tests."""
    counts = Counter(files)
    load = [0] * total
    shard_of: dict[str, int] = {}
    for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        lightest = min(range(total), key=lambda i: (load[i], i))
        load[lightest] += count
        shard_of[name] = lightest + 1
    return shard_of
