---
name: extend-topology-or-pathtrace
description: Use when adding a device or data source to the Plexus topology map or Path Mode (path trace), adding a config or route table parser for a vendor's inventory hosts, or changing how a trace walks routes, rules, NAT or zones.
---

# Extend the topology map or the path trace

## Inputs

- `agent-index/backend/integrations.md`: "Key files", "Data flow: one
  collection", "Gotchas" (`agent-index/generated/sections/backend-integrations.md`).
- `agent-index/backend/other-subsystems.md`: path trace rows of "Key files"
  and "Gotchas, one per subsystem".
- Rules: `netcontrol/integrations/CLAUDE.md`. Doc: `docs/path-trace.md`.
- Code: `netcontrol/integrations/pathtrace/` (`engine.py`, `inventory.py`,
  `platforms.py`, `offline.py`), `netcontrol/routes/meraki_topology.py`.

## The wiring

1. `_trace_sources` feeds the path API, the sweep and the HTML export: the
   graph, each source's latest snapshot, cloud engines (org_ref -1/-2/-3) and
   the inventory host blocks. Past date:
   `netcontrol/routes/past_paths.py`.
2. Each pick resolves to a node by `Tracer.graph_of[(org_ref, node_id)]`; in
   the frontend by `merakiNodeKey` (`src/pages/Topology/helpers.ts`).
   Inventory hosts use `INVENTORY_ORG_REF` (-4) and the host id.
3. `_inventory_forwarding` calls `forwarding_for_host` with the latest route
   capture (`route_capture.py`: poll and inventory collection), interfaces,
   IP aliases and the latest config backup. `_HOST_FORWARDING` is keyed by
   capture id, backup id, group and OPNsense alias table version.

## A vendor parser for inventory hosts

1. Add `pathtrace/<vendor>_config.py`; `parse_config` returns
   `RunningConfig` (`device_config.py`), the only model `inventory.py`
   reads. Routes: its `parse_routes` or a parser in `route_tables.py`.
2. Add a `Platform` to `PLATFORMS`, before any entry whose `matches` words
   contain its own; `stateful=True` for a firewall.
3. Capture commands come from the driver's `route_table_commands()`.
4. Per-interface ACLs set `src_zones`/`dst_zones`; the engine matches
   interface zones.
5. Policy-based routing: fill `policy_map` and `route_maps`.

## A topology source

Its normaliser writes a node `forwarding` block (schema:
`netcontrol/integrations/meraki/forwarding.py`); without one the tracer sees
a black box. Steps: the `add-vendor-integration` skill.

## Engine changes

1. Trace-time code is pure, stdlib only. `MODULES` in `offline.py` must equal
   what it imports (a test checks); the export ships them to Pyodide.
2. Tests assert the private addresses in `*/sample.py` and the `SAMPLE_*`
   constants; change both or neither.
3. Storage, in `routes/db/`: runs `saved_paths.py`, snapshots `meraki.py`,
   captures `monitoring.py`, backups `topology.py`.

## Tests

`tests/test_path_trace_<vendor>.py` like `test_path_trace_fortios.py`:
parser, `platform_of`, `forwarding_for_host`, then a trace with `_tracer`
from `test_path_trace.py`. Sources: `tests/test_<vendor>_topology.py`.
Invented data.

Finish: `python tools/verify.py`.
