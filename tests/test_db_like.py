"""The shared LIKE substring helpers (``routes.db.like``)."""

from __future__ import annotations

import routes.database as db_module
from routes.db.like import like_contains, search_clause


def test_like_contains_trims_lowers_and_escapes_wildcards():
    assert like_contains("  Edge-SW1 ") == "%edge-sw1%"
    assert like_contains("50%_off\\x") == "%50\\%\\_off\\\\x%"


def test_search_clause_adds_one_parameter_per_column():
    params: list = ["kept"]
    sql = search_clause(("h.hostname", "a.message"), " CPU_ ", params)
    assert (
        sql
        == "(LOWER(COALESCE(h.hostname, '')) LIKE ? ESCAPE '\\' OR LOWER(COALESCE(a.message, '')) LIKE ? ESCAPE '\\')"
    )
    assert params == ["kept", "%cpu\\_%", "%cpu\\_%"]
    assert search_clause(("h.hostname",), "   ", params) == ""
    assert search_clause(("h.hostname",), None, params) == ""
    assert len(params) == 3


async def test_wildcards_match_only_themselves():
    group = await db_module.create_group("like-group")
    names = ("core_sw.example.com", "coreXsw.example.com", "100%.example.com", "1000.example.com")
    for i, name in enumerate(names):
        await db_module.add_host(group, name, f"192.0.2.{10 + i}")
    db = await db_module.get_db(read_only=True)
    try:
        for search, expected in (("core_sw", ["core_sw.example.com"]), ("100%", ["100%.example.com"])):
            params: list = []
            where = search_clause(("hostname",), search, params)
            cursor = await db.execute(
                f"SELECT hostname FROM hosts WHERE {where} ORDER BY hostname",  # nosec B608 - test fragment
                tuple(params),
            )
            assert [r[0] for r in await cursor.fetchall()] == expected
    finally:
        await db.close()
