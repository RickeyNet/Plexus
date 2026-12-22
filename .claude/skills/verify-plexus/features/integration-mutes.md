# Mute what integrations report (one row or many)

**Observe > Monitoring > Availability & SLA > Integrations**
(`/monitoring/availability/integrations`): the sites, devices, uplinks and
tunnels the vendor sources report, with a mute per row or per site. Many rows
are muted or unmuted in one action.
Source, under `netcontrol/static/frontend/src/`:
`pages/Monitoring/TopologyAvailabilityPanel.tsx` (period, filters, the state
table with the outages under it), `TopologyEntitiesView.tsx` (selection, mute,
unmute), `EntitySelectionBar.tsx`, `TopologyOutagesTable.tsx`,
`TopologyEntityDetail.tsx` (the entity view, `?entity=`, its own Mute /
Unmute), `components/MuteEntityModal.tsx`. Routes:
`/api/availability/topology/mutes`, `/mutes/bulk`, `/mutes/bulk-delete`,
`/outages?include_muted=` in `netcontrol/routes/monitoring.py`.

## Sub-features

- One page, no table tabs: the state table, then "Outages in the last N
  days" with **Show muted**. A row (or its name) opens the entity view.
- State table: **Search** (`#topo-avail-search`), a checkbox per row
  (`aria-label` "Select <name>"), the header checkbox ("Select every row
  listed"), a bar with **Mute selected (N)**, **Unmute selected (N)** and
  **Clear selection**; with nothing ticked the bar reads "Tick rows to mute
  or unmute many at once."
- Outages: the outages of what is muted are hidden until **Show muted** is
  ticked; then each carries a Muted badge.

## How to get to it (user POV)

Open **Monitoring > Availability & SLA > Integrations**. Pick **Type**, type in **Search**, tick the header checkbox, click **Mute
selected**, give a reason, click **Mute**.

## Driving it with drive.py

Seed: `--post /api/sources/sample` (the demo Meraki organization: 23
tunnels, the two to Branch-Dallas down). The journey mutes those two, checks
the Outages table, then unmutes them, so it leaves no mute behind:

```
A="[...document.querySelectorAll('section[aria-labelledby=topo-avail-outages] tbody tr')].filter(r=>/Dallas/.test(r.textContent)&&/Muted/i.test(r.textContent)).length===2"
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name integration-mutes --viewport 1500x1400 \
  --post /api/sources/sample \
  --goto /monitoring/availability/integrations --wait-for '#topo-avail-search' \
  --fill '#topo-avail-type=tunnel' --fill '#topo-avail-search=dallas' \
  --count "tbody input[aria-label^=\"Select \"]=2" --shot 1-searched \
  --click 'input[aria-label="Select every row listed"]' --wait-text "Mute selected (2)" --shot 2-selected \
  --click-text "Mute selected" --wait-text "[role=dialog] >> 2 tunnels" \
  --fill-label "[role=dialog] >> Reason=Down on purpose" --shot 3-dialog \
  --click-text "[role=dialog] >> Mute" --count 'button[aria-label^="Unmute "]=2' \
  --wait-text "Tick rows to mute or unmute many at once." --shot 4-muted \
  --wait-text "leaving out the" --shot 5-outages-hidden \
  --click-text "Show muted" --assert "$A" --shot 6-outages-shown \
  --click 'input[aria-label="Select every row listed"]' --wait-text "Unmute selected (2)" \
  --click-text "Unmute selected" --wait-text "Unmute 2 tunnels?" --shot 7-confirm \
  --click-text "[role=dialog] >> Unmute" --count 'button[aria-label^="Mute "]=2' --shot 8-unmuted \
  --fetch /api/availability/topology/mutes
```

Side effects to check: the last `--fetch` returns `"mutes": []`; `psql`:
`select action, count(*) from audit_events where action like 'topology.%' group by 1`
gives two `topology.muted` and two `topology.unmuted`.

## Gotchas

- `--count CSS=0` timed out here twice with no matching element left on the
  page (the dialog after **Mute**, the Unmute buttons after the bulk unmute).
  Prove absence with the count of what replaced it, as above.
- The sub-tab holds a second table (the sources' read times): scope
  selectors to the checkbox or button labels. `"CSS >> TEXT"` looks in the
  first match of CSS only (here the read-times table), so the Muted badges of
  the outage rows are checked with `--assert` (a read-times row names no
  Dallas tunnel). The Meraki alerts panel, with its own **Show muted**, is on
  **Alerts** with the Source filter on Meraki (`?source=meraki`) now, not on this page.
- A journey that stops between the mute and the unmute leaves two mutes; the
  next run then shows "Mute selected (0)". Unmute them first.
- The selection survives Show muted (same page); the search text is kept.
