"""The CI shard split (``ci_shards.py``, ``PLEXUS_TEST_SHARD``). No database
is read."""

from __future__ import annotations

import pytest

from ci_shards import assign_files, parse_shard


def _collected(counts: dict[str, int]) -> list[str]:
    return [name for name, count in counts.items() for _ in range(count)]


def test_every_file_is_on_exactly_one_shard_and_the_shards_are_even():
    counts = {f"tests/test_{n:03d}.py": 1 + (n * 37) % 90 for n in range(200)}
    shard_of = assign_files(_collected(counts), 4)
    assert set(shard_of) == set(counts)
    assert set(shard_of.values()) == {1, 2, 3, 4}
    load = [sum(c for name, c in counts.items() if shard_of[name] == k) for k in (1, 2, 3, 4)]
    assert sum(load) == sum(counts.values())
    assert max(load) - min(load) <= 90


def test_the_split_does_not_depend_on_collection_order():
    counts = {"tests/test_b.py": 3, "tests/test_a.py": 3, "tests/test_c.py": 7, "tests/test_d.py": 1}
    forward = _collected(counts)
    assert assign_files(forward, 3) == assign_files(list(reversed(forward)), 3)
    assert assign_files(forward, 3) == {
        "tests/test_c.py": 1,
        "tests/test_a.py": 2,
        "tests/test_b.py": 3,
        "tests/test_d.py": 2,
    }


def test_one_shard_takes_everything_and_spare_shards_stay_empty():
    files = ["tests/test_a.py", "tests/test_a.py", "tests/test_b.py"]
    assert set(assign_files(files, 1).values()) == {1}
    assert sorted(assign_files(files, 5).values()) == [1, 2]


def test_shard_setting_is_parsed_or_refused():
    assert parse_shard("") is None
    assert parse_shard("  ") is None
    assert parse_shard("2/4") == (2, 4)
    assert parse_shard(" 4 / 4 ") == (4, 4)
    for bad in ("0/4", "5/4", "2", "a/b", "2/0", "-1/4", "1/4/2"):
        with pytest.raises(ValueError, match="PLEXUS_TEST_SHARD"):
            parse_shard(bad)
