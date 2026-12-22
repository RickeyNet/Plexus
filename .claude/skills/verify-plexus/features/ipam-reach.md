# IPAM: reach of a subnet (routed or local)

**Assets > IPAM** lists every subnet; a range a site or cloud network holds
says whether the rest of the network routes to it. User guide: `docs/ipam.md`,
"Reach rules" and "Filter the list". Source: `src/pages/Ipam/` (`Ipam.tsx`,
`helpers.ts`), backend `routes/db/ipam.py` (`reach_counts`),
`netcontrol/ipam_reach.py`, `netcontrol/integrations/meraki/subnets.py`
(`VpnLocalSubnets`).

## Sub-features

- Badge under the subnet: **Routed**, **Local** or **VPN NAT** for a range
  one site holds; counts ("local at 38 · routed at 2") for a range several hold.
- `select[aria-label="Reach"]` beside the search box: "Any reach", then a
  choice per reach with its number of subnets.

## Driving it with drive.py

Seed: the demo Meraki organization. Each network has VLAN 10 and 20 in the
site-to-site VPN, VLAN 30 excluded from it and VLAN 99 on no row of its VPN
settings. Network 2 (Branch-Atlanta) holds `10.2.x.0/24`.

```
R='select[aria-label="Reach"]'; Q='[aria-label="Search subnets"]'; T='table.data-table'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name ipam-reach \
  --post /api/sources/sample --goto /ipam --wait-for "$R" --wait-text "$T >> Routed" \
  --fill "$Q=10.2." --count "$T tbody tr=4" --wait-text "$T >> 10.2.30.0/24" --shot 01-one-site \
  --fill "$R=local" --count "$T tbody tr=2" --absent-text "$T >> 10.2.10.0/24" --shot 02-local-only \
  --fill "$R=routed" --count "$T tbody tr=2" --absent-text "$T >> 10.2.30.0/24" --shot 03-routed-only
```

Proof: of the four subnets of the site, `10.2.10.0/24` and `10.2.20.0/24`
read Routed, `10.2.0.0/24` and `10.2.30.0/24` Local; each Reach choice keeps
its two.

## Gotchas

- **Clear search and filter** shows only when no subnet matches; with rows
  listed, pick "Any reach" to drop the filter.
- The Reach select is absent while no site or cloud network holds a subnet
  (a fresh database before the seed).
