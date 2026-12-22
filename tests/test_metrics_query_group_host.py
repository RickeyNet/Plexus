"""A group on a metrics query narrows named hosts too, not only host *."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
import routes.database as db_module

import pg_raw
from mcp_helpers import admin_client

_SAMPLE = (
    "INSERT INTO metric_samples (host_id, metric_name, labels_json, value, sampled_at) VALUES ($1, $2, $3, $4, $5)"
)


@pytest.fixture
def admin(monkeypatch, request):
    return admin_client(monkeypatch, request)


def test_group_applies_with_named_hosts(admin):
    async def seed():
        g1 = await db_module.create_group("grp-one")
        g2 = await db_module.create_group("grp-two")
        in_one = await db_module.add_host(g1, "grp-a.example.com", "192.0.2.51")
        in_two = await db_module.add_host(g2, "grp-b.example.com", "192.0.2.52")
        at = datetime.now(UTC) - timedelta(minutes=5)
        for hid in (in_one, in_two):
            await pg_raw.execute(_SAMPLE, hid, "cpu_percent", "{}", 10.0 + hid, at)
        return g1, in_one, in_two

    g1, in_one, in_two = asyncio.run(seed())

    def hosts(query: str) -> set[int]:
        got = admin.get(f"/api/metrics/query?metric=cpu_percent&range=1h&{query}")
        assert got.status_code == 200, got.text
        return {row["host_id"] for row in got.json()["data"]}

    assert hosts(f"host=*&group={g1}") == {in_one}
    assert hosts(f"host={in_one},{in_two}&group={g1}") == {in_one}
    assert hosts(f"host={in_two}&group={g1}") == set()
    assert hosts(f"host={in_two}") == {in_two}
