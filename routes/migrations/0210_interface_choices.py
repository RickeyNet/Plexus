"""
Migration 0210: interface polling choices and the added interface counters.

- ``interface_settings``: per interface (host and name) whether it is
  monitored (NULL: the skip rules of the monitoring settings decide) and a
  bandwidth in and out that replaces its speed for utilization.
- ``host_skipped_interfaces``: the interfaces a host's last poll left out,
  one row per host, so the device page can list them.
- ``interface_error_stats``: the CRC / FCS error counter and the broadcast
  and multicast packet counters, with their previous values; NULL on rows
  written before (the next two reads start their rates).

New tables and columns only; running it again changes nothing.
"""

from __future__ import annotations

VERSION = 210
DESCRIPTION = "Keep interface polling choices and the CRC, broadcast and multicast counters"

_COUNTER_COLUMNS = (
    "in_crc_errors",
    "in_broadcast_pkts",
    "out_broadcast_pkts",
    "in_multicast_pkts",
    "out_multicast_pkts",
    "prev_in_crc_errors",
    "prev_in_broadcast_pkts",
    "prev_out_broadcast_pkts",
    "prev_in_multicast_pkts",
    "prev_out_multicast_pkts",
)


async def up(db) -> None:
    await db.execute(
        """CREATE TABLE IF NOT EXISTS interface_settings (
               host_id             INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
               if_name             TEXT    NOT NULL,
               monitored           INTEGER DEFAULT NULL,
               in_bandwidth_mbps   REAL    DEFAULT NULL,
               out_bandwidth_mbps  REAL    DEFAULT NULL,
               updated_by          TEXT    NOT NULL DEFAULT '',
               updated_at          TEXT    NOT NULL DEFAULT (datetime('now')),
               PRIMARY KEY (host_id, if_name)
           )"""
    )
    await db.execute(
        """CREATE TABLE IF NOT EXISTS host_skipped_interfaces (
               host_id             INTEGER PRIMARY KEY REFERENCES hosts(id) ON DELETE CASCADE,
               interfaces          TEXT    NOT NULL DEFAULT '[]',
               updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
           )"""
    )
    for column in _COUNTER_COLUMNS:
        await db.execute(
            f"ALTER TABLE interface_error_stats ADD COLUMN IF NOT EXISTS {column} BIGINT DEFAULT NULL"  # nosec B608 - fixed names
        )
    await db.commit()
