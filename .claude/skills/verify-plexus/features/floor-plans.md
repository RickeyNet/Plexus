# Floor plans: several plans per floor

**Observe > Floor Plans** (`/floor-plan`, title "Floor Plan Mapping") pins
inventory hosts on drawings. A floor holds up to 50 plans, each with its own
image and pins; the first is the main plan, the one the AP planner draws.
User guide: `docs/floor-plan.md`. Source: `src/pages/FloorPlan/`
(`FloorPlan.tsx`, `PlanStrip.tsx`, `planModals.tsx`, `FloorCanvas.tsx`),
backend `netcontrol/routes/geolocation.py`, `netcontrol/floor_images.py`.

## Sub-features

- Left panel: sites, and under the open one its floors ("Main Floor (2)" =
  pins). Toolbar: **+ Add Floor**, **Upload Floor Plans**, **Edit Floor**,
  **Delete Floor**, **Edit pins**.
- Plan strip `[aria-label="Plans of this floor"]`: a `[role=tab]` per plan,
  "Main" badge on the main plan, then **Rename**, **Replace Image**,
  **Make Main** (not on the main plan) and **Delete Plan** for the open plan.
- "Upload Floor Plans" dialog: one multi-file input "Image files",
  "Uploading 2 of 4…", and on a partial failure "N file was not uploaded"
  with each file and reason, the footer button reading **Close**.
- Canvas: `img[alt="Floor plan <plan name>"]`, a pin per host
  (`[data-host-id]`); with **Edit pins** ticked, UNPLACED DEVICES chips
  (`[draggable=true]`) for the hosts not on the open plan.

## Driving it with drive.py

No seed: a fresh database has the 16 demo hosts. `drive.py` has no file
chooser and no drag step, so two `--eval` helpers stand in: one fills the
dialog's file input through a `DataTransfer`, one fires `dragstart` on the
first chip and `dragover` + `drop` on the layer over the image
(`img.nextElementSibling`). Save them in your scratch folder:

```js
// files.js: three PNG plans drawn on a canvas (names become plan names)
(() => {
  const mk = (name, color) => {
    const c = document.createElement('canvas'); c.width = 900; c.height = 500;
    const g = c.getContext('2d'); g.fillStyle = color; g.fillRect(0, 0, 900, 500);
    const bin = atob(c.toDataURL('image/png').split(',')[1]);
    return new File([Uint8Array.from(bin, (ch) => ch.charCodeAt(0))], name, { type: 'image/png' });
  };
  const input = document.querySelector('[role=dialog] input[type=file]');
  const dt = new DataTransfer();
  for (const [n, col] of [['Overview.png', '#e8f0fe'], ['Dock.png', '#fef7e0'], ['Mezzanine.png', '#e6f4ea']]) dt.items.add(mk(n, col));
  input.files = dt.files;
  input.dispatchEvent(new Event('change', { bubbles: true }));
  return input.files.length;
})()
```

```js
// drop.js: pin the first unplaced host on the open plan
(() => {
  const chip = document.querySelector('[draggable=true]');
  const img = document.querySelector('img[alt^="Floor plan"]');
  const r = img.getBoundingClientRect(), dt = new DataTransfer();
  chip.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer: dt }));
  const at = { bubbles: true, cancelable: true, clientX: r.left + r.width * 0.3, clientY: r.top + r.height * 0.6, dataTransfer: dt };
  img.nextElementSibling.dispatchEvent(new DragEvent('dragover', at));
  img.nextElementSibling.dispatchEvent(new DragEvent('drop', at));
  return dt.getData('text/plain');
})()
```

```
D='[role=dialog]'; T='[aria-label="Plans of this floor"]'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name floor-plans \
  --goto /floor-plan --wait-text "h2.page-title >> Floor Plan Mapping" \
  --click-text "+ Add Site" --fill-label "$D >> Name *=Warehouse" --click-text "$D >> Create Site" \
  --click-text "Warehouse" --click-text "+ Add Floor" --fill-label "$D >> Floor Name *=Main Floor" --click-text "$D >> Add Floor" \
  --click-text "Main Floor" --wait-text 'Use "Upload Floor Plans" to add one or more.' --shot 01-no-plan \
  --click-text "Upload Floor Plans" --eval "$(cat <scratch>/files.js)" --click-text "$D >> Upload" \
  --count "$T [role=tab]=3" --wait-text "$T [aria-selected=true] >> Overview" --shot 02-three-plans \
  --click-text "$T >> Dock" --wait-for 'img[alt="Floor plan Dock"]' --click-text "Edit pins" --wait-for '[draggable=true]' \
  --eval "$(cat <scratch>/drop.js)" --count '[data-host-id]=1' --shot 03-pin-on-dock \
  --click-text "$T >> Overview" --wait-for 'img[alt="Floor plan Overview"]' --count '[data-host-id]=0' \
  --click-text "$T >> Dock" --click-text "Make Main" --click-text "$D >> Make Main" --wait-text "$T [aria-selected=true] >> Main" \
  --click-text "Rename" --fill-label "$D >> Plan name=Overview" --click-text "$D >> Rename" --wait-text "$D >> already has a plan named" \
  --fill-label "$D >> Plan name=Dock East" --click-text "$D >> Rename" --wait-text "$T [aria-selected=true] >> Dock East" \
  --click-text "Delete Plan" --wait-text "$D >> and its 1 device pin?" --click-text "$D >> Delete Plan" --count "$T [role=tab]=2" --shot 04-after-delete \
  --fetch /api/geo/floors/1 \
  --goto "/network-tools/ap-planner?site=1&floor=1" --wait-for 'img[src*="/api/geo/floors/1/image"]' --shot 05-ap-planner-main-plan
```

Proof: the empty floor, three tabs after one upload (Overview marked Main),
a pin on Dock that Overview does not show, Dock made main, a taken name
refused in the dialog, the plan and its pin deleted, `/api/geo/floors/1`
with the remaining `plans` (main first) and `image_filename` equal to the
main plan's file, and the AP planner drawing that image.

## Gotchas

- The run reports 1 HTTP error and 1 console error: the 409 of the taken
  name. A refused file (add a `text/plain` File to `files.js`) adds a 400.
- Ids in the paths (`floors/1`) are those of a fresh database.
- Plan and site names must be new: run on a fresh database, or rename.
- The same bytes uploaded twice make two plans that share one stored file;
  deleting one keeps the file.
