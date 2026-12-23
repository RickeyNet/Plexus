# IPAM: overlaps badge, Export to Excel, subnet fill alert

**Assets > IPAM**: the overlaps badge of a subnet jumps to its findings in
**Overlapping Ranges**, **Export to Excel** downloads the subnet workbook, and
a nearly full subnet gets a fill alert after a scheduled snapshot. User guide:
`docs/ipam.md`, "Overlapping ranges", "Export the subnets to Excel" and
"Utilization snapshots and fill alerts". Source: `src/pages/Ipam/`
(`Ipam.tsx`, `OverlapsCard.tsx`, `SnapshotScheduleBar.tsx`,
`UtilizationTrend.tsx`), backend `netcontrol/routes/ipam.py`,
`netcontrol/ipam_snapshots.py`, `routes/db/ipam.py`.

## Sub-features

- A button badge under the subnet (**1 overlap**): shows only that subnet's
  findings in the panel ("1 finding with 10.2.10.0/24"); **Show all** lists
  everything again.
- **Export to Excel**, a download link (`a[download]`, `/api/ipam/export`):
  sheets **Subnets** and **Summary**.
- The bar `form[aria-label="Utilization snapshots and fill alerts"]` in
  **External IPAM Sources**; a subnet's **Drilldown** shows "Warning fill
  alert since ...: 83.3% in use." beside **Utilization trend**, and the alert
  is a row of **Monitoring > Alerts** on the subnet's gateway.

## Driving it with drive.py

Seed, on a fresh database, in this order: the demo Meraki organization
(`--post /api/sources/sample`, the first journey does it), then
[ipam-overlaps-export-fill.sql](ipam-overlaps-export-fill.sql) with `psql`:
a cloud subnet on the range of a demo site (the overlapping pair), a /29
with five of six addresses allocated and a demo host as its gateway (the
nearly full subnet), and the scheduled snapshot made due.

```
Q='[aria-label="Search subnets"]'; T='table.data-table'; R="$T tbody tr:nth-of-type(2)"
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name ipam-seed \
  --post /api/sources/sample --goto /ipam --wait-for "$Q" --wait-text "$T >> Routed"
psql -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/ipam-overlaps-export-fill.sql
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name ipam-overlap-badge \
  --goto /ipam --wait-for "$Q" --fill "$Q=10.2.10.0" --wait-text "2 of 52 subnets match" \
  --wait-text "$R >> 10.2.10.0/24" --wait-text "$R >> 1 overlap" --shot 01-badge \
  --click-text "$R >> 1 overlap" --wait-text "1 finding with 10.2.10.0/24" \
  --wait-text "Uses the addresses of cloud subnet journey-app" --shot 02-findings-of-subnet \
  --click-text "Show all" --absent-text "finding with" \
  --wait-text "Uses the addresses of cloud subnet journey-app" --shot 03-show-all
```

The export: [ipam-export-download.py](ipam-export-download.py) clicks the
link in its own headless browser, keeps the download and reads it (`drive.py`
keeps no downloads). Each further argument must be a cell of the workbook:

```
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/features/ipam-export-download.py <ui> <folder outside the repo> \
  "Subnets=10.2.10.0/24" "Subnets=192.0.2.0/29" "Subnets=journey-app" "Summary=Overlapping ranges"
```

The fill alert. Saving the bar wakes the snapshot loop; the seed made a pass
due, so it runs at once (in the backend log: "ipam snapshots: 55 subnets,
alerts raised 1"):

```
W='[aria-label="Warning threshold, percent in use"]'; B='form[aria-label="Utilization snapshots and fill alerts"]'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name ipam-fill-alert \
  --goto /ipam --wait-for "$Q" --fill "$Q=192.0.2.0" --wait-text "$T >> 83.3%" \
  --click-text "$T >> Drilldown" --wait-text "Utilization trend" --absent-text "Warning fill alert" \
  --fetch /api/monitoring/alerts --shot 01-before \
  --fill "$W=82" --click-text "$B >> Save" --wait-text "$B >> Save" \
  --assert "fetch('/api/ipam/utilization?subnet=192.0.2.0/29').then(r => r.json()).then(d => !!d.alert)" \
  --goto /ipam --wait-for "$Q" --fill "$Q=192.0.2.0" --click-text "$T >> Drilldown" \
  --wait-text "Warning fill alert" --shot 02-alert-badge \
  --goto /monitoring/alerts --wait-text "CORE-SW1" --wait-text "192.0.2.0/29" --shot 03-alerts-page
```

Proof: the badge on `10.2.10.0/24` narrows the panel to its one finding and
**Show all** widens it; the workbook has a **Subnets** row for both seeded
subnets (Overlaps 1 on `10.2.10.0/24`, Utilization % 83.3 on `192.0.2.0/29`)
and "Overlapping ranges 1" on **Summary**; `/api/monitoring/alerts` is empty
before the save and afterwards the drill-down shows the warning and the
Alerts page a row on CORE-SW1 ("Subnet 192.0.2.0/29 is 83.33% in use: 5 of 6
usable addresses ... against 82").

## Gotchas

- A cloud network (VPC) alone on a site's range is address space, not a
  finding: the badge needs a subnet of the network on the range, and a
  network the site does not sit in (the seed's /22 holds one of the site's
  four ranges).
- The search "10.2.10.0" lists two rows, the network `10.2.8.0/22` first:
  both ends of the finding carry the badge, so scope the click to the row.
- A fresh database: once the alert is open, `01-before` fails on a second
  run. The app's own check comes 15 minutes after it starts and every 15
  minutes after; a pass that falls between the seed and `01-before` raises
  the alert early, so run the seed and the journey together.
- **Take snapshot** in the drill-down records a snapshot and raises no alert;
  only the scheduled pass judges.
- Wait for the subnet list before clicking **Export to Excel** from a script:
  the toolbar moves while the list loads, and a click sent then misses the
  link (the download script waits).
