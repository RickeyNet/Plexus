---
name: change-ipam
description: Use when changing Plexus IPAM - which subnets it lists and who holds them (used_by), a new subnet source or VPN pool, overlap detection or badges, VRF and VLAN records or IP-to-interface binding, external IPAM sync (NetBox, phpIPAM, Infoblox), DHCP scopes, utilisation and fill alerts, or Excel export.
---

# Change IPAM

## Inputs
- `agent-index/backend/other-subsystems.md`: "Key files", "Gotchas, one per
  subsystem" (`agent-index/generated/sections/backend-other-subsystems.md`).
- Rules: `netcontrol/routes/CLAUDE.md`, `routes/db/CLAUDE.md`,
  `netcontrol/integrations/CLAUDE.md`, `netcontrol/static/frontend/CLAUDE.md`.
- Code: `netcontrol/routes/ipam.py`, `routes/db/ipam.py`,
  `netcontrol/routes/meraki_topology.py`, `netcontrol/ipam_export.py`.

## Steps
1. Overview (`get_ipam_overview`): on-prem subnets from
   `interface_addresses`, keyed (subnet, VRF); cloud VPCs, VNets, subnets;
   topology `ipam_subnets`; Plexus and external IPAM prefixes; never a /32 or
   /128. Aggregate usage, `/api/ipam/next-prefix` and the snapshots count one
   set, `list_ipam_known_subnets`; a define reuses `define_local_prefix`.
2. New topology source or VPN pool: emit a `subnet_index` row (meraki
   `subnets.py`) of a kind in `IPAM_SUBNET_KINDS` (`netcontrol/ipam_model.py`); "VPN address
   pools" row is kind `pool`. A range only presented sets
   `configured` False (out of IPAM, map, Path Mode). Pool use:
   `netcontrol/routes/lease_feed.py`.
3. Holders: `used_by` names them (`PROVIDER_LABELS`,
   `get_ipam_provider_catalog`); badge: holders table in `docs/ipam.md`.
4. Overlaps (`find_subnet_overlaps`): VPCs/VNets, GCP subnets,
   `OVERLAP_CHECKED_KINDS`, classed by reach (`netcontrol/ipam_reach.py`;
   rules: `routes/db/ipam_reach.py`): `range_groups`, nested `overlaps`,
   `cloud_ranges`. New owners: `reach_rule_sites` too. UI: `pages/Ipam/OverlapsCard.tsx`, `helpers.ts`.
5. VRF/VLAN: `bindings_from_config` parses, `sync_host_bindings` stores;
   records: `routes/db/network_objects.py`; `docs/vrfs-and-vlans.md`.
6. External sync: adapters `netcontrol/routes/ipam_adapters.py`, HTTP
   `netcontrol/sync/transport.py`, Sync Scope `netcontrol/ipam_scope.py`.
   DHCP: `netcontrol/routes/dhcp.py`; OPNsense feeds two servers (DHCP
   leases, OpenVPN): `opnsense/address_use.py`.
7. Address math: only `ipaddress`, `netcontrol/prefix_index.py`
   (`PrefixIndex`, `free_prefixes`); frontend `lib/ipNetwork.ts`.
8. Export: new field: `SUBNET_COLUMNS` and `subnet_rows`; list cells:
   `xlsx.capped`.
9. Utilisation: `_utilization_counts` counts one subnet or all
   (`capture_subnet_utilization`); schedule, forecast, fill alerts:
   `netcontrol/ipam_snapshots.py`.
10. Access: routes take the `ipam` feature and `@scoped`; writes
    admin only; MACs/ports need `mac-tracking` too. UI: `change-existing-ui`.
11. Tests: `tests/test_ipam*.py` (`tests/xlsx_reader.py`),
    `tests/test_network_objects_api.py`, vendor topology test
    (`ipam_subnets` rows), `pages/Ipam/helpers.test.ts`.

Finish: `python tools/verify.py`.
