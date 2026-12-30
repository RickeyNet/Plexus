"""
Migration 0264: routing state captures (``netcontrol.routing_state``,
``routes.db.routing_state``, docs/path-trace.md "Routing state").

``routing_state_captures`` holds, per inventory host and kind (``ospf``,
``bgp``, ``gateway``, ``port_channel``, ``spanning_tree``, ``pair``), what
the device's route table does not show and a backup path is worked out
from, parsed when it is collected. ``status`` is ``ok`` or ``unknown`` (the
platform is not read for the kind, or the answer was not usable; ``reason``
says which). A row is written only when the state differs from the host's
latest of that kind; ``checked_at`` is the last read that found it
unchanged. Rows go with their host (``ON DELETE CASCADE``) and are pruned
at the monitoring ``retention_days``, each host's newest of a kind kept.

Idempotent.
"""

from __future__ import annotations

VERSION = 264
DESCRIPTION = "Add routing_state_captures"


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS routing_state_captures (
    id              BIGINT PRIMARY KEY AUTOINCREMENT,
    host_id         INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    kind            TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'ok',
    reason          TEXT    NOT NULL DEFAULT '',
    truncated       INTEGER NOT NULL DEFAULT 0,
    state_json      TEXT    NOT NULL DEFAULT '{}',
    state_hash      TEXT    NOT NULL DEFAULT '',
    captured_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    checked_at      TEXT    NOT NULL DEFAULT (datetime('now'))
)"""
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_routing_state_captures_host_kind ON routing_state_captures(host_id, kind, id)"
    )
    await db.commit()
