---
name: change-ipam
description: Use when changing Plexus IPAM - which subnets it lists and who holds them (used_by), a new subnet source or VPN pool, overlap detection or badges, VRF and VLAN records or IP-to-interface binding, external IPAM sync (NetBox, phpIPAM, Infoblox), DHCP scopes, utilisation or the Excel export.
---

# Change IPAM subnets, holders, overlaps or VRFs

## Inputs

- `agent-index/backend/other-subsystems.md`: "Key files", "Gotchas, one per
  subsystem" (`agent-index/generated/sections/backend-other-subsystems.md`).
- Folder rules: `netcontrol/routes/CLAUDE.md`, `routes/db/CLAUDE.md`,
  `netcontrol/integrations/CLAUDE.md`, `netcontrol/static/frontend/CLAUDE.md`.
- Code: `netcontrol/routes/ipam.py`, `routes/db/ipam.py`,
  `netcontrol/routes/meraki_topology.py`, `netcontrol/ipam_export.py`.

## Steps

1. Overview rows come from `get_ipam_overview`: on-prem subnets from the
   `interface_addresses` of backed-up configs, keyed (subnet, VRF); cloud
   VPCs, VNets and subnets; topology rows from `ipam_subnets`; Plexus and
   external IPAM prefixes. A /32 or /128 is no subnet.
2. New topology source or VPN pool: emit a `subnet_index` row (meraki
   `subnets.py`) of a kind in `IPAM_SUBNET_KINDS`, e.g. a "VPN address
   pools" table row becomes kind `pool`. A range the platform only presents
   sets `configured` False and stays out of IPAM, on the map and in Path Mode.
3. Holders: `used_by` names them via `PROVIDER_LABELS` and the adapter
   catalogue (`get_ipam_provider_catalog`). Add the badge to the holders
   table in `docs/ipam.md`.
4. Overlaps: `find_subnet_overlaps` pairs ranges of different owners, only
   cloud VPCs/VNets and `_TOPOLOGY_OWNED_KINDS` (firewall `connected` subnets
   are not checked). Only VRF-less rows get `overlap_count`. The badge list
   uses `overlapsOfSubnet` in `pages/Ipam/helpers.ts`.
5. VRF/VLAN: parsing is `bindings_from_config`, stored by
   `sync_host_bindings`; records live in `routes/db/network_objects.py`. See
   `docs/vrfs-and-vlans.md`. Schema changes: the add-db-table-or-query skill.
6. External sync: adapters in `netcontrol/routes/ipam_adapters.py`, HTTP
   through `netcontrol/sync/transport.py`. DHCP: `netcontrol/routes/dhcp.py`.
7. Address math: `ipaddress` and `netcontrol/prefix_index.py`
   (`PrefixIndex`); frontend `lib/ipNetwork.ts` (`parseIpNetwork`,
   `networksOverlap`). Never hand-roll CIDR math.
8. Export: a new field goes in `SUBNET_COLUMNS` and `subnet_rows`; list
   cells use `xlsx.capped`.
9. Access: routes take the `ipam` feature and `@scoped`; writes are admin
   only. Page work: the change-existing-ui skill.
10. Tests: `tests/test_ipam.py`, `tests/test_ipam_export.py`
    (`tests/xlsx_reader.py`), `tests/test_ipam_vrf.py`,
    `tests/test_network_objects_api.py`, the vendor topology test (rows of
    `ipam_subnets`), `pages/Ipam/helpers.test.ts`. Use 192.0.2.0/24,
    198.51.100.0/24, 2001:db8::/32.

Finish: `python tools/verify.py` (it rebuilds the agent index).
