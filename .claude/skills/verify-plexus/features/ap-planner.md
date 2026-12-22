# AP planner on floor plans

**Observe > Network Tools > AP Planner** puts Wi-Fi access points on the
floors of floor-plan sites: imported from a Meraki network (floor images, AP
positions, radios) or added by hand. User guide: `docs/ap-planner.md`.
Source: `src/pages/NetworkTools/ApPlanner/` (`ApPlanner.tsx`,
`MerakiImportModal.tsx`, `ApLists.tsx`), backend `netcontrol/ap_planner.py`.

## Sub-features

- First toolbar: **Site** and **Floor** selects (`aria-label`; floor options
  read "Ground Floor (6 APs)"), **Add floor**, **Upload floor image**,
  **Import from Meraki**, **Sync**, **Meraki sync**, **Export CSV**,
  **Export map**.
- Second toolbar: **Add AP**, **Set scale**, **Auto-place**, the Band
  (2.4 / 5 / 6 GHz) and View (Pins, Coverage, Channels) controls, the
  Environment select (Coverage and Channels), "Scale: ..." readout.
- Side panel `[aria-label="APs on this floor"]`: "APs on this floor (N)",
  "Needs a location (N)" and "Other APs (N)" tables; a row opens the AP editor.
- "Not placed: N APs" tray under the plan (`[aria-label="APs not placed"]`).
- Empty states: "No sites or floors yet" (Import from Meraki, Add site),
  "<site> has no floors", "No floor plan image", "No APs on this floor".
- Import dialog "Import from Meraki": Source, Network ("<name> · N APs"),
  Site (Automatic), "Floor for APs without a Meraki floor plan", Read radio
  channel and power, Keep in sync; **Start import**, then a progress view and
  a summary ("Imported" or "Imported with gaps", Floors, APs placed, ...).

## How to get to it (user POV)

Sidebar **Observe > Network Tools**, tab **AP Planner** (tab bar
`[aria-label="Network tools"]`), URL `/network-tools/ap-planner`; the page
keeps `?site=&floor=&ap=` in the URL. Needs the `floor-plan` feature; the
Meraki import also needs `topology`.

## Driving it with drive.py

Seed: the demo Meraki organization, "Sample Organization (demo data)", the
same as Topology > Sources > Load Sample > Meraki. Only its network
HQ-DataCenter (`N_1000`) has floor plans: Ground Floor and First Floor.

```
D='[role=dialog]'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name ap-planner \
  --post /api/sources/sample \
  --goto /network-tools/ap-planner --wait-text '[aria-label="Network tools"] [aria-selected=true] >> AP Planner' \
  --wait-text "No sites or floors yet" --shot 01-empty \
  --click-text "Import from Meraki" --wait-text "$D >> Sample Organization (demo data)" \
  --fill-label "$D >> Network=HQ-DataCenter" --shot 02-import-form \
  --click-text "$D >> Start import" --wait-text "$D >> The floors and APs are on the plan." --wait-text "$D >> Ground Floor" --shot 03-imported \
  --click-text "$D >> Done" --wait-text '[aria-label="APs on this floor"] >> HQ-DataCenter-AP1' --shot 04-ground-floor \
  --fill-label "Floor=First Floor" --wait-text '[aria-label="APs on this floor"] >> HQ-DataCenter-AP4' --shot 05-first-floor \
  --fetch /api/geo/sites
```

Proof: the empty planner, the import summary (Imported; floors Ground Floor
and First Floor, with image), Ground Floor drawn with its APs (AP1 to AP3 on
the plan, AP7 to AP9 under "Needs a location" and in the Not placed tray),
First Floor with AP4 to AP6, and `/api/geo/sites` listing the HQ-DataCenter
site.

A radio that is off: on Ground Floor, **2.4 GHz** shows AP2 with an **off**
badge and **5 GHz** AP3, on the drawing, in the list and in **Export map**.
Off by its RF profile: import **Branch-Atlanta** with **Site** set to
HQ-DataCenter; the editor of Branch-Atlanta-AP1 reads "Meraki: off" at 2.4 GHz.

## Gotchas

- The dialog's Network defaults to the first network by name
  (Branch-Atlanta, no floor plans): left alone, the import ends "Imported with
  gaps", makes an empty Branch-Atlanta site and "Not on any floor (4)". Always
  choose HQ-DataCenter with `--fill-label`.
- "No sites or floors yet" shows only on a database without sites; on a used
  one drop that step (the toolbar has Import from Meraki too). A re-import of
  HQ-DataCenter keeps APs moved by hand.
- The annex APs (AP7 to AP9) have no Meraki floor plan and lie outside Ground
  Floor's corners, so they wait in Not placed. That is the sample data, not a
  failed import.
- Dragging an AP needs pointer drag events: `drive.py` clicks and types but
  does not drag yet.

## Export map

**Export map** (first toolbar, after **Export CSV**) opens the "Export map"
dialog: Floors radios (**This floor (<floor>)**, **Every floor of <site>**,
**Every site**; one without an image is off with its reason under it),
Format **PNG** / **PDF**, Band, View, Environment (Coverage and Channels),
**Export**. Then "Drawing <site · floor> · i of N" with a progress bar and
**Cancel**, and a summary: "Saved <file>: N floors, M skipped", "Skipped (M)"
with each floor's reason, or "Cancelled ... Nothing was saved."

After the import run above (Ground Floor has an image):

```
D='[role=dialog]'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name ap-export \
  --goto /network-tools/ap-planner --wait-text '[aria-label="APs on this floor"] >> HQ-DataCenter-AP1' \
  --click-text "Export map" --wait-text "$D >> Floors" --click-text "$D >> Coverage" --shot 01-export-dialog \
  --click-text "$D >> Export" --wait-text "$D >> Saved" --shot 02-saved-floor --click-text "$D >> Done" \
  --click-text "Export map" --click-text "$D >> Every floor of" --click-text "$D >> PDF" \
  --click-text "$D >> Export" --wait-text "$D >> Saved" --shot 03-saved-site-pdf --click-text "$D >> Done"
```

**Cancel** needs a run long enough to click it. On seed data with four
floors or more, add `--click-text "Export map" --click-text "$D >> Every site"
--click-text "$D >> PDF" --click-text "$D >> Export" --click-text "$D >> Cancel"
--wait-text "$D >> Cancelled"` ("Stopped after 1 floor of 4").

`drive.py` does not keep downloads. To check the files, write a short script
that imports `drive` (`Browser`, `Page`, `sign_in`, `run_step`), calls
`page.call("Browser.setDownloadBehavior", {"behavior": "allow",
"downloadPath": <dir>, "eventsEnabled": True})` after signing in, and runs the
same steps. Then, outside the browser: decode each PNG and read its size,
`zipfile.ZipFile(...).testzip()` and the `<site>/<floor>.png` names, and the
PDF's `startxref`, xref offsets and one `/DCTDecode` image per page.
Navigating headless Edge to the PDF's `file:` URI renders it in the built-in
viewer for a screenshot.

Seed without Meraki (the API, CSRF header from the sign-in): `POST
/api/geo/sites`, `POST /api/geo/sites/{id}/floors`, `POST
/api/geo/floors/{id}/image` (multipart `file`, PNG or SVG), `PUT
/api/geo/floors/{id}` with `width_m` and `height_m` for a scale, `POST
/api/geo/floors/{id}/aps` with `name`, `x_pct`, `y_pct` and `radios`. Give
one floor no image and leave one AP unplaced: both show in the export.

Proof: the dialog, each summary, and the files: one PNG per view (header,
markers with channel badges and names, legend; Coverage paints, Channels
draws dashed conflicts), a floor without a scale in Coverage drawn as pins
with the note, a zip with a folder per site, a PDF with a page per floor.

Gotchas:

- A repeat download of the same file name overwrites the earlier one in the
  download folder; watch the file's time, not only new names.
- The images are same-origin, so the canvas is not tainted; an image from
  another origin would fail the export with "could not be drawn or saved".
