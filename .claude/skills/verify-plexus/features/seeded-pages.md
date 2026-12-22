# Seeded pages: the invented rows of a sweep database

`seeded_app.py start` (SKILL.md, Launch step 1) fills a scratch database and
its `extras` step adds one invented row set per page. These journeys prove
those rows show on their pages; a page sweep
(`agent-index/frontend/new-ui.md`, "Sweeping a page") starts from them.
Source of the rows: `seeded_app.py` (`add_page_rows`). Pages:
`src/pages/{Ipam,Software,Sync,ChangeManagement,Jobs,Monitoring}/`,
`src/pages/Lab.tsx`, `Monitoring/DhcpPoolsPanel.tsx`.

## Sub-features

| Page | URL | Tab bar (`aria-label`) | Seeded row |
|------|-----|------------------------|------------|
| IPAM | `/ipam` | "IPAM sections" | subnets `198.51.100.0/24` and `203.0.113.0/24`; DHCP Servers card: Invented DHCP, lease `inv-client-1` |
| Software | `/software` | "Software sections" | `load-rtr-000001`, model Invented-48, version 15.2(1) |
| Sync | `/sync`, `/sync/connections` | "Sync sections" | job Invented import, connection Invented NetBox |
| Changes | `/change-management`, `/change-management/deployments` | "Change management sections" | a risk analysis of `load-rtr-000001`, deployment Invented NTP change |
| Delegator | `/jobs`, `/tasks` | "Delegator sections" | a finished job (success) of Invented playbook, the task itself |
| Lab | `/lab` | none | environment Invented lab, device `inv-lab-1` (`192.0.2.50`) |
| Monitoring > Capacity | `/monitoring/capacity`, `?pool=<id>` | "Monitoring sections" | DHCP pool Invented users (`198.51.100.0/24`), 40 / 191, 21.0%, OK |

- Lab shows "Select an environment" until an environment button on the left
  is clicked; the selection is not in the URL, the button gets
  `aria-pressed=true`.
- A DHCP pool row opens its history under the table (`?pool=`), not a dialog.

## Driving it with drive.py

Seed: `seeded_app.py start` before the backend's first start; nothing else.
Both journeys turn the new interface on first (`$NEXT`: the switch and theme
are read from the browser's storage when a page loads, so the `--goto` after
it applies them). For a sweep, run each with `THEME=astral` and `THEME=light`,
at `--viewport 1280x900` and `375x812`. Drop the `--eval "$NEXT"` and the
`dataset.ui` assert to run in the old interface.

### Page sweep: every seeded page, its tab clicks, the lab environment

```
THEME=astral; SEL='[aria-selected=true]'
NEXT="(localStorage.setItem('plexus-new-ui','on'),localStorage.setItem('plexus-theme','$THEME'),true)"
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name seeded-pages --viewport 1280x900 --timeout 30 \
  --eval "$NEXT" --goto /ipam --assert "document.documentElement.dataset.ui==='next'" \
  --wait-text "[aria-label=\"IPAM sections\"] $SEL >> Subnets" --wait-text "198.51.100.0/24" --wait-text "203.0.113.0/24" \
  --wait-text "+ Add DHCP Server" --wait-text "Invented DHCP" --wait-text "inv-client-1" --shot 01-ipam \
  --goto /software --wait-text "[aria-label=\"Software sections\"] $SEL >> Versions" --wait-text "load-rtr-000001" --wait-text "Invented-48" --wait-text "15.2(1)" --shot 02-software \
  --goto /sync --wait-text '[aria-label="Sync jobs"] >> Invented import' --shot 03-sync-jobs \
  --click-text '[aria-label="Sync sections"] >> Connections' --wait-url /sync/connections --wait-text '[aria-label="Sync connections"] >> Invented NetBox' --shot 04-sync-connections \
  --goto /change-management --wait-text "[aria-label=\"Change management sections\"] $SEL >> Risk Analysis" --wait-text "load-rtr-000001" --shot 05-risk-analysis \
  --click-text '[aria-label="Change management sections"] >> Deployments' --wait-url /change-management/deployments --wait-text "Invented NTP change" --shot 06-deployments \
  --goto /jobs --wait-text "h2.page-title >> Delegator" --wait-text "Invented playbook" --shot 07-assignments \
  --click-text '[aria-label="Delegator sections"] >> Tasks' --wait-url /tasks --wait-text "Invented playbook" --shot 08-tasks \
  --goto /lab --wait-text "Select an environment" --shot 09-lab \
  --click-text "Invented lab" --wait-for 'button[aria-pressed=true]' --wait-text "Devices (1)" --wait-text "inv-lab-1" --wait-text "192.0.2.50" --shot 10-lab-environment
```

Proof: each page lists its invented row; Connections, Deployments and Tasks
open by a tab click and change the URL; the lab device table shows only after
the environment is selected.

### Monitoring > Capacity: the DHCP scope

```
THEME=astral; T='[aria-label="Monitoring sections"]'; P='table[aria-label="DHCP pools"]'
NEXT="(localStorage.setItem('plexus-new-ui','on'),localStorage.setItem('plexus-theme','$THEME'),true)"
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name seeded-capacity --viewport 1280x900 --timeout 30 \
  --eval "$NEXT" --goto /monitoring --assert "document.documentElement.dataset.ui==='next'" --wait-text "$T [aria-selected=true] >> Devices" \
  --click-text "$T >> Capacity" --wait-url /monitoring/capacity --wait-text "$T [aria-selected=true] >> Capacity" \
  --wait-text "$P >> Invented users" --wait-text "$P >> 198.51.100.0/24" --wait-text "$P >> 21.0%" --count "$P tbody tr=1" --shot 01-capacity \
  --click "$P tbody tr" --wait-url 'pool=' --wait-text 'Invented users (198.51.100.0/24) on invented-dhcp' --wait-text 'History:' --shot 02-pool
```

Proof: the Capacity tab, reached by its tab click, lists the one seeded pool
at 21.0%; its row opens the pool's history with `?pool=` in the URL.

## Gotchas

- The rows exist only in a database `seeded_app.py start` filled. On the
  default demo database (16 demo hosts) every "Invented" wait times out: that
  is the missing seed, not a broken page.
- `"CSS >> TEXT"` reads the first element the CSS matches. The IPAM page has
  several `h3` cards, so the DHCP Servers card is found by its
  "+ Add DHCP Server" button text, not by `h3 >> DHCP Servers`.
- The Capacity table shows the utilization as "21.0%", one decimal.
- The pool the Capacity tab lists and the scope of the IPAM DHCP Servers card
  are two row sets (`save_dhcp_pools`, `replace_dhcp_server_snapshot`) with
  the same subnet; removing one does not empty the other page.
- A worktree has no `.venv`: run `seeded_app.py` and `drive.py` with the
  Python of the main checkout's `.venv`.
- One `net::ERR_NO_BUFFER_SPACE` console error on Vite's own reload socket
  (`ws://127.0.0.1:<ui>/?token=`) can show in `result.json` when many
  sessions run; it is not from the app.
