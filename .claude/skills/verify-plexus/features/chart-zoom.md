# Chart drag zoom and Reset zoom

The shared line chart (`TimeSeriesChart`, `netcontrol/static/frontend/src/lib/echart.tsx`,
range logic in `lib/chartZoom.ts`) zooms to a time range when a user drags across the
plot, shows **Reset zoom** while zoomed, and returns to the page's range on Reset. The
vitest files cannot prove the drag (no DOM, no echarts toolbox), so this journey is the
committed proof: run it after an echarts upgrade or a change to the chart's toolbox,
`takeGlobalCursor` or `datazoom` handling.

## How to get to it (user POV)

Any device page chart with samples, for example **Assets > Inventory**, a UPS host,
**Open device page**, Overview, **Battery Capacity %**. Drag across the plot; the
axis narrows and **Reset zoom** appears in the chart's button row.

## Driving it with drive.py

Seed: [device-page.sql](device-page.sql) (battery samples of WAN-RTR1, run before the
journey), and the host's Platform edited to APC Smart-UPS (first block below), as in
[device-page.md](device-page.md). `<psql>` is the one of your Postgres.

```
Q='[aria-label="Search inventory"]'; ONE='input[aria-label^="Select all hosts in"]=1'; GONE="!document.querySelector('[role=dialog]')"
row() { echo "tr:has(input[aria-label=\"Select $1\"])"; }
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/device-page.sql &&
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name chart-zoom --viewport 1500x1400 --timeout 60 \
  --goto /inventory --fill "$Q=WAN-RTR1" --count "$ONE" --click "$(row WAN-RTR1) .btn-secondary" --wait-text "[role=dialog] >> Edit Host" \
  --fill-label "[role=dialog] >> Platform=APC Smart-UPS" --click-text "[role=dialog] >> Save" --assert "$GONE" \
  --goto /monitoring --click-text "Poll Now" --wait-for '[aria-label="Dismiss poll progress"]' --click '[aria-label="Dismiss poll progress"]' \
  --goto /inventory --fill "$Q=WAN-RTR1" --count "$ONE" --click "$(row WAN-RTR1)" --click-text "Open device page" \
  --wait-text "Battery Capacity %" --wait-for canvas --absent-text "Reset zoom" --shot 01-before \
  --drag "canvas=0.7-0.95" --wait-text "Reset zoom" --shot 02-zoomed \
  --click-text "Reset zoom" --absent-text "Reset zoom" --shot 03-reset
```

`--drag CSS=A-B` presses the real mouse at fraction A of the element's width, moves in
steps to B and releases (CDP mouse events, the same path as a user's drag).

Proof: `01-before` the battery chart over the whole 6 hour range without the button,
`02-zoomed` the same chart with the x axis narrowed to the few minutes the samples
cover (about 02:00 to 02:03, not hours) and **Reset zoom** in its button row,
`03-reset` the whole range again with the button gone.

## Gotchas

- The first `canvas` on the page must be the chart you mean to drag: on this page
  the Battery chart is first. Scope the selector if the page changes.
- The samples sit at the right end of the 6 hour range, so the drag is over
  0.7-0.95 of the width; a drag over the empty left part still counts as a zoom
  but shows no line.
- A drag too small to count (a click) puts the axis back and shows no button.
- Compare the axis labels in the shots; the button alone proves the handler ran, not
  that the axis moved.
