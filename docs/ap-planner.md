# AP planner

The AP planner puts Wi-Fi access points on floor plans. Each floor of a
[floor plan](floor-plan.md) site holds its APs: where each one hangs, its
planned radios (band, channel, width and power) and, for an AP read from a
Meraki organization, the radios it runs now and its live state.

You can place APs by hand on any floor, or import a Meraki network: its
floor plans become floors with their images, and its APs land where the
Meraki Dashboard has them on the map.

**Meraki only, by design.** The import reads Meraki organizations. The APs
of other wireless vendors (Cisco and Aruba controllers, and the rest) are
placed by hand as planned APs. Plexus stays read-only toward Meraki: the
import sends only `GET` requests and never writes positions or radio
settings back to the Dashboard.

## Where it is and what you need

- Open **Observe > Network Tools** and select the **AP Planner** tab.
- You need the `floor-plan` feature to see floors and their APs, and
  `floor-plan.write` to add, move, change or remove APs.
- The Meraki import also needs the `topology` feature, since it reads a
  Meraki source. So does the live state of an AP (status, clients and
  channel utilization), which comes from the source's newest collection.
- A Meraki source with an API key (see
  [Meraki topology](meraki-topology.md#api-key)), or the demo organization.

## Using the planner

The page has two toolbars above the floor drawing, the **Not placed** tray
under the drawing, and a side panel. The side panel lists the floor's APs,
or shows the editor of the AP you select.

### Open the planner

1. Open **Observe > Network Tools** and select the **AP Planner** tab.
2. Choose the site in the **Site** list and the floor in the **Floor** list
   (the first toolbar). Each floor shows its AP count, as in
   `Level 1 (3 APs)`. Without a choice the page opens the first site and
   its first floor.

The sites and floors are the ones of [Floor plans](floor-plan.md): a floor
added here shows there too, and the other way round.

With no site yet, the page shows "No sites or floors yet" with
**Import from Meraki** and **Add site**. A site without floors shows
"... has no floors" with **Import from Meraki** and **Add floor**.

### Import a network

1. Select **Import from Meraki** in the first toolbar.
2. Fill in the **Import from Meraki** dialog:

   | Field | Meaning |
   |---|---|
   | **Source** | The Meraki source, with the time of its newest collection, as in `Example Org (collected ...)`, or "not collected yet". |
   | **Network** | A network of that collection with its AP count, as in `Branch North · 12 APs`. Collect the source again to see a network added since. |
   | **Site** | **Automatic** (the default): the site this network was imported into before, even renamed, else the site named like the network, made when there is none. Or pick a site. |
   | **Floor for APs without a Meraki floor plan** | **Automatic (the site's first floor)** (the default): the site's first floor, by floor number, then name. With a site picked you can choose one of its floors instead. Those APs are placed from their Meraki location when the floor can place them, else they wait in its **Not placed** tray. Only a site with no floor lists them as not assigned. |
   | **Read radio channel and power** | On by default. Reads the channel, width, power and on/off state of each radio and the RF profile of each AP, with the bands it turns off: three Meraki API calls for the whole organization and up to two for the network. Each of the three that Meraki refuses takes a call per AP instead, so a large network takes longer. Off: the Meraki readings stay as the last import left them. |
   | **Keep in sync after each collection** | On by default. Imports the network again after every collection of its source ([auto-sync](#auto-sync)). Change it later under [Meraki sync](#meraki-sync). |

3. Select **Start import**.

Without a Meraki source the dialog shows "No Meraki source yet", with
**Add source** and **Open Sources**. Add the organization as a source and
collect it once; its networks then show here.

The dialog then follows the import: what it is doing, a progress bar and a
count, as in "Reading radios · 12 of 30".

| Shown | Step |
|---|---|
| **Starting** | The import is queued. |
| **Reading the network, floor plans and APs from Meraki** | The three reads of the network (counted 1 to 3). |
| **Reading radios** | The radio and RF profile reads, when **Read radio channel and power** is on. |
| **Saving floors and images** | One floor per Meraki floor plan. |
| **Placing access points** | One AP after the other. |

You can **Close** the dialog at any time; the import keeps running on the
server. When it ends, the dialog shows:

- **Imported**, or **Imported with gaps** when part of the network could
  not be read (status `partial`; see the warnings).
- **Site** and **Floors**, each floor "created" or "updated", "with image"
  or "no image".
- **New APs**, when the run added any. When the network was imported
  before (a **Sync**, or an import of a network the site is linked to), it
  says "marked New: they need a location" (see
  [APs that need a location](#aps-that-need-a-location)); after the first
  import of a network it says "first import of this network: none is marked
  New".
- **APs placed**, **APs not placed** (in the tray),
  **Positions kept (moved by hand)** and **Radios read**.
- **Not on any floor (N)**: the APs on no Meraki floor plan, by name, when
  the site has no floor to put them on. Add a floor and import again.
- **Warnings (N)**, one line each.
- **The import failed** with the reason, when nothing was imported.

Select **Done**: the page opens the site of the import on the floor you had
open, when the import updated it, else on the first floor of the import.
What the import does with each floor and AP is in
[Import from Meraki](#import-from-meraki).

### Sync

**Sync** shows in the first toolbar on a site linked to a Meraki network,
and on a floor a Meraki import made. It imports the network again now,
with the settings of its link (see [Meraki sync](#meraki-sync)), and the
dialog shows its progress and summary as above. Sync:

- adds the APs new to the network, marked **New** (see
  [APs that need a location](#aps-that-need-a-location)),
- moves each AP not moved by hand to its current Meraki location, onto
  another floor when Meraki moved it to another floor plan,
- replaces the Meraki readings of the radios (with **Read radio channel and
  power**) and refreshes models, Meraki locations and the names you have
  not changed (see [AP names](#ap-names)),
- downloads the floor images again,
- leaves the APs you moved by hand where you put them (counted under
  **Positions kept (moved by hand)**) and the planned radios you changed
  as they are; a planned radio you never changed takes the new reading
  (see [Radios](#radios)).

The network is the one the open floor came from; else the only network
linked to the site. With several and none of them the open floor's,
**Meraki sync** opens with "This site is linked to several Meraki networks.
Choose the one to sync."; select **Sync now** on one. A site linked to no
network opens the import dialog on the network the open floor came from,
else the one named like the site. The settings are kept on the server, so
Sync works the same in any browser.

### Meraki sync

Every import of a Meraki network into a site links the two. **Meraki sync**
(first toolbar) shows when the site has a link, and lists the site's
networks, each with its name and source and its last run: "Last synced"
with the time and **Completed**, **Completed with warnings** or **Failed**,
or "Not synced yet", and a line on what it did, as in
`1 added, 2 floors, 7 APs placed, 3 unplaced, 0 kept, 0 unassigned`.

| Control | Meaning |
|---|---|
| **Auto-sync after each collection** | Imports the network again after every collection of its source; see [Auto-sync](#auto-sync). |
| **Floor for APs without a Meraki floor plan** | **Automatic (the site's first floor)** or a floor of the site, for **Sync** and auto-sync. |
| **Read radio channel and power** | Whether **Sync** and auto-sync read the radios. |
| **Sync now** | Imports the network now with these settings; the import dialog shows its progress. |
| **Unlink** | Asks first, then ends **Sync** and auto-sync of the network. Its floors and APs stay on the site; the APs its Meraki source brought there are no longer **New** (unless another network of the source still syncs into the site). Importing the network again links it again, as a first import: the APs it finds then are not marked **New**. |

A change is saved at once ("Not saved: ..." when it fails). An import from
the **Import from Meraki** dialog also writes its choices to the link: an
import with **Automatic (the site's first floor)** clears the floor chosen
here. Without the right to change them, the dialog shows the settings as
text.

### APs that need a location

An imported AP needs a location when:

- **it is new**: a re-import, a **Sync** or an [auto-sync](#auto-sync) of
  its network added it. The first import of a network marks none; or
- **it is not placed** and not locked: Meraki gave it no position its floor
  can use.

A planned AP (no Meraki source) never needs one. A locked AP without a
place (moved to another floor, or taken off the drawing through the API)
does not count as not placed.

On the page:

- A new AP has a dashed amber ring and a **New** mark on the drawing, and
  **New** in the list and the tray. Hovering says "New from Meraki: check
  its location".
- **APs on this floor (N)** lists the APs that need a location first, under
  **Needs a location (N)**, then the rest under **Other APs (N)**.
- When APs on other floors of the site need a location, a note above the
  drawing says so and links to those floors, as in
  "2 access points on other floors need a location: Level 1, Level 2."
- The editor of a new AP shows **New from Meraki**, "Check where it is (drag
  it or move it to its floor), then confirm.", and **Confirm location**.

An AP stops being new when you place or move it on the drawing (drag, the
arrow keys, the tray, **Place on plan**) or select **Confirm location**.
Moving it to another floor with **Floor** keeps it new until you place it
there.

Each site with APs that need a location also gets a row under **Needs
attention** on the [Dashboard](dashboard.md#needs-attention-rows), as in
"**3** new access points at HQ-DataCenter need a location". It names up to
five APs with their floor; **Open AP Planner** opens the site on the floor
that holds most of them, or the AP itself when there is one.

#### Alert to the notification channels

When a re-import, a **Sync** or an auto-sync adds APs to a site, Plexus
also sends an alert to the [notification
channels](alert-notification-channels.md), so you hear about a new AP
without opening the Dashboard:

- Alert type and metric `ap_needs_location`, severity warning, one per
  site. The message names the new APs (five, then "and N more") and the
  AP Planner link the Dashboard row opens, as in "2 new access points at
  HQ-DataCenter need a location: HQ-DataCenter-AP10, HQ-DataCenter-AP11.
  AP Planner: /network-tools/ap-planner?site=3&floor=4" (with `&ap=` for a
  single AP). With a [public base
  URL](alert-notification-channels.md#public-base-url) set, the link is
  absolute, so it opens from an email or chat message: "AP Planner:
  https://plexus.example.com/network-tools/ap-planner?site=3&floor=4".
- The first import of a network sends nothing, and neither does a run
  that adds no AP.
- While the alert is open, a later run that adds more APs updates it and
  sends nothing more. It closes when the site has no **New** AP left (each
  placed, confirmed, deleted, its floor deleted, or its network unlinked);
  the next new AP after that sends a new alert.
- A site is not an inventory device, so the alert goes to the
  notification channels only, like the other alerts without a device: the
  default channel set with each channel's severity floor. It is not listed
  under **Monitoring > Alerts**; the Dashboard row is where you see it. A
  suppression of the metric **AP Needs a Location (AP Planner)** (global,
  as for any alert without a device) mutes it; maintenance windows do not
  silence alerts.
- Meraki only, as the import is.

### Add a floor and its image

- **Add floor** opens the **Add Floor** dialog of Floor Plans:
  **Floor Name \*** and **Floor Number**, then **Add Floor**. The page
  opens the new floor.
- **Upload floor image** opens **Upload Floor Plan Image**: choose a JPEG,
  PNG, GIF, WebP or SVG file of 20 MB at most and select **Upload**.
  Uploading again replaces the image; AP positions stay, since they are
  stored relative to the image.

A floor can hold several plans, uploaded and managed on the Floor Plans page
([Work with a floor's plans](floor-plan.md#work-with-a-floors-plans)). The AP
planner, its scale, **Auto-place** and **Export map** use the floor's main
plan only: **Upload floor image** here replaces the main plan's image, or adds
the floor's first plan, and a Meraki import stores each floor's image as its
main plan.

A floor without an image shows "No floor plan image" with
**Upload floor image**. You can add APs to it; they wait in the tray.

When the image loads, the page stores its size in pixels on the floor for a
user who may change the floor. [Auto-place](#auto-place-and-calibration)
needs it for anchors.

### Add a planned AP

1. Select **Add AP** in the second toolbar.
2. Click on the drawing where the AP goes. A note above the drawing says
   "Click on the plan where the new AP goes."; **Use the center** puts it
   in the middle of the drawing (for the keyboard), **Cancel** stops.
3. In the **Add AP** dialog, enter the **Name \*** (1 to 200 characters)
   and, if you know it, the **Serial**.
4. Select **Add AP**. The editor of the new AP opens.

A new AP has 2.4 GHz on at 20 MHz, 5 GHz on at 40 MHz and 6 GHz off, with
automatic channels and power. It is locked where you put it. On a floor
without an image, **Add AP** opens the dialog at once and the AP waits in
the tray.

With the serial of a real Meraki AP, the planned AP shows that AP's status
and clients, and an import of its network onto this floor updates this AP
(its model and Meraki readings then come from Meraki; it keeps the name
you gave it, see [AP names](#ap-names)) instead of adding a second one. A
serial already on the floor is refused:
"An AP with this serial is already on this floor."

### Move an AP

Each AP is a circle with its full name under it; a long name takes several
lines, and one near the side of the drawing shifts inward. The ring shows the status:
green online, red offline, amber alerting, gray dormant or unknown (a
planned AP has no status). A badge shows the planned channel of the band
you selected, or **off** when the AP's radio for that band is off; an AP on
an automatic channel, or with no radio set for the band, has no badge. A
lock mark shows the AP is locked, and hovering shows its name, serial, model, status, clients and the band's planned radio.

- **Drag** an AP to its true place. The place is saved when you release it.
- **Keyboard:** move to an AP with Tab. The arrow keys move it by a small
  step (a quarter of a percent of the drawing), Shift with an arrow key by
  2%; the place is saved when you release the key. Enter opens the editor;
  Delete asks to delete the AP.
- **From the tray:** **Not placed: N APs** lists the APs without a place.
  Drag one onto the drawing, or select it, choose **Place on plan** in the
  editor and click on the drawing (or **Use the center**).

A move that fails shows "... was not moved: ..." and the AP goes back.

**The lock.** An AP you place or move by hand is locked: it shows the lock
mark, its editor shows **Locked**, and imports, **Sync** and **Auto-place**
leave its place alone. For a locked AP with a Meraki location, the editor
offers **Reset to Meraki location**: it unlocks the AP and puts it back
where Meraki places it, or in the tray when that is impossible. See
[Locked and automatic positions](#locked-and-automatic-positions).

### Move an AP to another floor

In the editor, **Floor** lists the other floors of the site (shown when the
site has more than one floor). Choosing one moves the AP there, not placed
yet and locked, and the page follows it: place it from the tray. An AP
marked **New** stays new until you place it. The move fails with "An AP
with this serial is already on that floor." when one is, and with "You may
not change that floor." on a floor you may only read.

An import finds an AP on any floor of the site, so an AP you moved to
another floor is not added again; being locked, it stays where you put it.

### Edit an AP

Select an AP on the drawing, in the list or in the tray. The side panel
shows its editor; **Back to list** returns to the list.

| Item | Meaning |
|---|---|
| **Serial** | The serial, or "Planned (no serial)". |
| **Model**, **MAC** | From Meraki. |
| **Status**, **Clients** | From the newest collection of the AP's Meraki source: **Online**, **Offline**, **Alerting**, **Dormant**, or **Unknown**. |
| **RF profile** | The Meraki RF profile, read with the radios. |
| **Position** | **Meraki floor plan** (placed through the floor's corners), **Meraki location (GPS)** (placed through anchors), **Placed by hand** or **Not placed**, with **Locked**, **Reset to Meraki location** and **Place on plan** when they apply. |
| **Read from Meraki** | When an import last read the AP's radios, or **Never**. |

The form:

- **Name** (1 to 200 characters; see [AP names](#ap-names)) and **Notes**.
- **Radios**, one row per band (**2.4 GHz**, **5 GHz**, **6 GHz**): the
  check box turns the radio on or off; **Channel** is **Auto** or a channel
  of the band; **Width** is **-** (automatic) or a width the band allows;
  **Power (dBm)** is 0 to 36, empty for automatic. The allowed values are
  in [Radios](#radios). A wrong value is named on its field, as in
  "Not a 5 GHz channel."
- Under each row, what Meraki last reported for the band:
  "Meraki: ch 36 · 40 MHz · 14 dBm", "Meraki: off", or "Meraki: not read"
  when no import read it. A radio set to **Off** on the Meraki dashboard
  (**Wireless > Radio settings**), or turned off by the RF profile of the
  AP, reads "Meraki: off". **Use Meraki values**
  copies the reading into the row. **Differs from Meraki** marks a row whose radio is on or off
  unlike the reading, or on with another channel, width or power (an
  automatic value differs from a reported one).
- **Save** saves the name, the notes and the three radios, and says
  "Saved.". The delete button deletes the AP after asking, by name.

### AP names

An AP the import adds has its Meraki name, and follows it: when Meraki
renames the AP, the next import, **Sync** or auto-sync renames it here.
Change the name in the editor and it stays as you wrote it: no import
changes it. A planned AP whose serial an import finds keeps its name too.

When the two names differ:

- the list marks the AP **Name differs**, and hovering over the AP on the
  drawing shows its "Meraki name";
- the editor shows **Name differs from Meraki** with both names, and asks
  which to use (a read-only user sees the names without the choice):

| Choice | Effect |
|---|---|
| **Use Meraki name** | The AP takes its Meraki name and follows it again. So it does when you enter that name under **Name**. |
| **Keep Plexus name** | The AP keeps its name and the question goes away. The editor shows the Meraki name under **Name**, with **Use Meraki name** in case you change your mind. |

When Meraki renames the AP after that, the list marks it and the editor
asks again. An AP with no name in Meraki has its MAC address as its Meraki
name. Nothing is written to Meraki.

### Set the scale

Coverage and the distance check of channel conflicts need the floor's size
in meters. A floor a Meraki import made has it. For another floor:

1. Select **Set scale** in the second toolbar.
2. Click one end of a distance you know (a wall, a corridor), then the
   other end.
3. In the **Set scale** dialog, enter the
   **Distance between the two points (m)**. The dialog shows the result, as
   in "The drawing is 40.5 m wide and 27 m tall."
4. Select **Set scale**.

Meters per pixel are the distance divided by the length of the line in
image pixels; the floor's width and height in meters are the image's width
and height times that. The end of the second toolbar shows the scale, as
in `Scale: 40.5 × 27.0 m · 0.034 m/px`, or **No scale set**. Two points on
top of each other are refused.

### Auto-place

**Auto-place** (second toolbar, on a floor with an image) places every AP
that is not locked and has a Meraki location: through the floor's corners
on an imported floor, else through at least two locked APs with a Meraki
location (anchors). The page then says what it did, as in "Placed 5 APs
through the floor's corners; 1 without a GPS position skipped." How it fits
the drawing is in [Auto-place and calibration](#auto-place-and-calibration).

### Bands and views

The band buttons **2.4 GHz**, **5 GHz** (the default) and **6 GHz** choose
the band the drawing, the list and the views show: the channel badge, the
hover text, the band column of the list, coverage and conflicts all use
that band's planned radio.

The view buttons:

| View | Shows |
|---|---|
| **Pins** | The APs with their status rings. |
| **Coverage** | The estimated signal of the planned radios over the floor. |
| **Channels** | The APs colored by planned channel, and the channel conflicts. |

With **Coverage** and **Channels**, the **Environment** list sets how fast
the signal fades: **Open** (exponent 2.5), **Office** (3.0, the default) or
**Dense** (3.5).

#### Coverage

Each placed AP whose planned radio for the band is on sends a signal that
weakens with distance (a log-distance model):

```
signal (dBm) = P + G - PL(1 m) - 10 × n × log10(d)
PL(1 m)      = 20 × log10(f) - 27.55
```

- `P`: the planned power, else the power Meraki reported, else 15 dBm.
- `G`: 4 dBi of antenna gain.
- `f`: the center of the planned channel in MHz, else 2437, 5500 or 6500
  MHz for automatic channels on 2.4, 5 and 6 GHz.
- `n`: the exponent of the **Environment**.
- `d`: the distance in meters (1 m at least), from the floor's scale.

Each spot of the drawing takes the strongest AP and is colored by band:

| Color | Signal |
|---|---|
| Green | -60 dBm or better |
| Green to amber | -60 to -67 dBm |
| Amber | -67 to -72 dBm |
| Red | -72 to -75 dBm |
| None | Weaker than -75 dBm |

The legend under the drawing repeats the model and its terms. Coverage is
an estimate, not a site survey: walls, materials, antenna patterns and
other floors are not modeled. Without a scale, the view shows
"Coverage needs the floor's scale" with **Set scale**.

#### Channels

Each AP is filled with the color of its planned channel, and the legend
lists the channels. APs on the same channel share a color; no two channels
do. APs on an automatic channel stay uncolored, and so do APs whose radio
for the band is off (badge **off**). Each conflict is
a dashed line between two APs, and the side panel lists them under
"5 GHz conflicts (N)" (per band), as in
`AP-Lobby-01 ch 36 ↔ ch 40 AP-Hall-02 (-58 / -61 dBm)`. Select a name to
open that AP.

Two APs conflict when both are placed, both have the band's radio on with
a planned channel (not **Auto**), and:

- **with a scale:** the frequencies their channels take overlap, and each
  hears the other above -82 dBm by the coverage model (the two values in
  brackets);
- **without a scale:** they have the same channel. The list says
  "No scale set: only APs on the same channel are flagged."

The frequencies a channel takes depend on its width:

| Band | Width |
|---|---|
| 2.4 GHz | 20 MHz around the channel: channels less than 4 apart overlap (1, 6 and 11 do not). 40 MHz bonds upward from channels 1 to 7 and downward from 8 to 13; 14 stays 20 MHz. |
| 5 GHz | 40 MHz: the pairs 36-40, 44-48 ... 173-177. 80 MHz: 36-48, 52-64, 100-112, 116-128, 132-144, 149-161, 165-177. 160 MHz: 36-64, 100-128, 149-177. A channel with no block of its width counts with the next narrower one (140 at 160 MHz as 132-144). |
| 6 GHz | Blocks of 2, 4 or 8 channels counted from channel 1. |

### Export CSV

**Export CSV** (first toolbar) downloads the floor's APs as
`<site>-<floor>-aps.csv`, made in the browser from what the page shows. It
is off when the floor has no AP.

| Column | Value |
|---|---|
| `name`, `serial`, `model`, `status` | As on the page; the status as a word (`online`). |
| `x %`, `y %` | The place across and down the drawing, 0 to 100 with one decimal; empty when not placed. |
| `position source` | `vendor`, `gps`, `manual`, or empty. |
| `2.4 GHz planned enabled`, `2.4 GHz planned channel`, `2.4 GHz planned width MHz`, `2.4 GHz planned power dBm` | The planned radio; `yes` or `no`, empty for automatic. |
| `2.4 GHz Meraki channel`, `2.4 GHz Meraki width MHz`, `2.4 GHz Meraki power dBm` | What Meraki last reported; empty when not read. |
| The same seven for `5 GHz` and `6 GHz` | |

A text cell that starts with `=`, `+`, `-` or `@` gets a leading `'`, so a
spreadsheet does not run it as a formula.

### Export the map

**Export map** (first toolbar, beside **Export CSV**) saves the floor
drawing with its APs as a picture or a PDF, made in the browser. The
dialog asks:

| Choice | Options |
|---|---|
| **Floors** | **This floor**, **Every floor of** the site, or **Every site**. A choice with no floor plan image to draw is off, with the reason under it. |
| **Format** | **PNG**: a picture of the floor; for more than one floor, a zip of pictures in a folder per site. **PDF**: one document with a page per floor. |
| **Band**, **View** | Those of the page at first. |
| **Environment** | Shown for **Coverage** and **Channels**; that of the page at first. |

Each map is a white page:

- The header names the site and floor, then the band, the view, the
  environment (when the floor has a scale and the view uses the model),
  the scale, how many APs are on the plan, how many are not placed, and
  the export date. APs that are not placed are not drawn.
- The APs are drawn as on the page: the status ring (**Pins** and
  **Coverage**) or the channel color (**Channels**), the planned channel of
  the band (or **off**) in a badge, and the full name on a white label (a long name
  takes several lines).
- **Coverage** paints the same estimate as the page; **Channels** draws
  the conflicts as dashed lines. A legend under the drawing explains the
  colors, with the model's note.
- A floor without a scale exported in **Coverage** is drawn as pins, and
  its header says why.
- The drawing's long edge is 1600 to 4000 pixels: a smaller floor image is
  scaled up, a larger one down. A PDF page is 842 points (A4) on its long
  edge.

Floors are drawn one at a time while the dialog shows the progress.
**Cancel** stops after the floor being drawn and saves nothing. The
summary lists every floor that was skipped, with the reason: no floor plan
image, an image that did not load, or APs that could not be read.

| Floors | File |
|---|---|
| This floor | `<site>-<floor>-ap-map-<band>-<view>.png` or `.pdf` |
| Every floor of a site | `<site>-ap-maps-<band>-<view>.zip` or `.pdf` |
| Every site | `ap-maps-<band>-<view>-<yyyy-mm-dd>.zip` or `.pdf` |

For example `Example-HQ-Level-1-ap-map-5GHz-coverage.png`. A zip holds
`<site>/<floor>.png`; two floors whose names give the same file name get
`-2`, `-3`.

### Read-only access

Without `floor-plan.write`, you see the sites, floors, drawings, APs, the
tray, the views, the conflicts and the editor, and can use **Export CSV**
and **Export map**.
**Add floor**, **Upload floor image**, **Import from Meraki**, **Sync**,
**Add AP**, **Set scale** and **Auto-place** are not shown, APs do not move
by drag or keys, and the editor's fields are read-only, without **Save**,
the delete button, **Use Meraki values**, **Use Meraki name**, **Keep
Plexus name**, **Reset to Meraki location**, **Place on plan**, **Confirm
location** and **Floor**. **Meraki sync** shows
each network's settings as text, without **Sync now** and **Unlink**.

Without the `topology` feature, **Import from Meraki**, **Sync** and
**Meraki sync** are not shown, and the status and clients of every AP are empty (**Unknown**, gray
ring). A user limited by object scope sees no status and clients either.

### Links to a floor or an AP

The address keeps the site, the floor and the open AP:

```
/network-tools/ap-planner?site=3&floor=4&ap=17
```

`site`, `floor` and `ap` are IDs. An unknown site or floor opens the first
one; an AP not on the floor opens the list. The band, the view and the
environment are not in the address.

## Import from Meraki

The import takes one network of a Meraki source and fills one site:

1. **The site.** The site you pick. Else the site the network's floors
   are in from an earlier import, even after you renamed it; else the site
   named like the Meraki network, made when there is none.
2. **The floors.** Each Meraki floor plan becomes a floor of the site with
   its name, floor number, size in meters and its four corners on the map.
   A floor keeps its source, network and floor plan
   (`vendor_ref`, `meraki:<source id>:<network id>:<floor plan id>`), so
   the next import of the network updates the same floor even after you
   rename it or move it to another site, and **Sync** knows what to import
   again. When the site already has a floor of that name, the new floor
   gets the name `<name> (Meraki)`.
3. **The images.** Each floor plan image is downloaded and stored like an
   upload. A failed download is a warning; an image stored before stays.
4. **The APs.** Each access point of the network (MR and CW models) on a
   floor plan goes onto that floor. An AP already on a floor of the site
   (same serial) is updated, not added again. An AP with a map position
   gets a place on the floor (see
   [How positions are computed](#how-positions-are-computed)).
5. **The radios.** With **Read radio channel and power** (on by default),
   the channel, width, power and on/off state of each radio, and the RF
   profile of each AP.
6. **The link.** The import makes or updates the link of the network and
   the site with its **Floor for APs without a Meraki floor plan**,
   **Read radio channel and power** and **Keep in sync after each
   collection** choices and its outcome (see [Meraki sync](#meraki-sync)).
   A first import that fails makes no link.

The import runs in the background. Its result lists the floors (made or
updated, with or without an image), the APs placed, left unplaced, kept
where you put them and added, and the APs on no floor. An import that
finished with warnings has the status `partial`.

**APs on no floor plan** go to the **Floor for APs without a Meraki floor
plan**; with **Automatic**, to the site's first floor (by floor number,
then name). They are placed there when the floor can place them (by its
corners or by anchors, see
[Auto-place and calibration](#auto-place-and-calibration)), else they wait
in its tray. Only a site with no floor lists them as unassigned, by name.

**APs that left the network** are reported as warnings ("AP '...' is no
longer on this Meraki network; it stays on floor '...'") and are never
deleted. Remove them yourself when they are gone for good.

One import runs per source at a time; a second one answers `409` until the
first ends.

### Dashboard API reads

Per network imported, each an organization or network call unless noted.
The endpoints were checked against the published Dashboard API v1
reference, not against a live organization.

| Read | Endpoint (operation) | API key scope | Fields used |
|---|---|---|---|
| Network name | `GET /networks/{networkId}` (`getNetwork`) | `dashboard:general:config:read` | `name` |
| Floor plans | `GET /networks/{networkId}/floorPlans` (`getNetworkFloorPlans`) | `dashboard:general:config:read` | `floorPlanId`, `name`, `floorNumber`, `width`, `height`, `imageUrl`, `imageExtension`, the four corners (`lat`, `lng`), `devices` |
| Access points | `GET /organizations/{organizationId}/devices` (`getOrganizationDevices`, `networkIds[]`, `productTypes[]=wireless`) | `dashboard:general:config:read` | `serial`, `name`, `mac`, `model`, `networkId`, `lat`, `lng` |
| Radios | `GET /organizations/{organizationId}/wireless/radio/statuses/byDevice` (`getOrganizationWirelessRadioStatusesByDevice`, beta) | `wireless:telemetry:read` | per radio `band`, `channel.value`, `channel.width`, `power.transmit`, `status` |
| Radios, when the beta call is refused | `GET /devices/{serial}/wireless/status` (`getDeviceWirelessStatus`), one per AP | `wireless:telemetry:read` | `basicServiceSets` `band`, `channel`, `channelWidth`, `power`, `enabled`, `broadcasting` |
| Radios set to Off | `GET /organizations/{organizationId}/wireless/radio/overrides/byDevice` (`getOrganizationWirelessRadioOverridesByDevice`, `networkIds[]`) | not named in the reference | `serial`, per radio `band`, `enabled` |
| Radios set to Off, when refused | `GET /devices/{serial}/wireless/radio/overrides` (`getDeviceWirelessRadioOverrides`), one per AP | not named in the reference | per radio `band`, `enabled` |
| RF profile | `GET /organizations/{organizationId}/wireless/rfProfiles/assignments/byDevice` (`getOrganizationWirelessRfProfilesAssignmentsByDevice`) | `wireless:config:read` | `serial`, `rfProfile.name` |
| RF profile, when refused | `GET /devices/{serial}/wireless/radio/settings` (`getDeviceWirelessRadioSettings`), one per AP | `wireless:config:read` | `rfProfileId` |
| Bands an RF profile turns off, when an AP is on one | `GET /networks/{networkId}/wireless/rfProfiles` (`getNetworkWirelessRfProfiles`, `includeTemplateProfiles`) | `wireless:config:read` | `id`, `bandSelectionType`, `apBandSettings`, `perSsidSettings`, `transmission.enabled` |
| SSIDs, when such a profile picks its bands per SSID | `GET /networks/{networkId}/wireless/ssids` (`getNetworkWirelessSsids`) | `wireless:config:read` | `number`, `enabled` |

A read-only organization administrator key has all of these scopes. The
radio status call is a beta endpoint: an organization without early API
access refuses it, and the import then reads each AP on its own. A failed
radio or RF profile read of one AP is a warning, never a failed import.
The calls share the source's request budget with its collections.

**Radios set to Off.** A radio a person set to **Off** on the Meraki
dashboard (**Wireless > Radio settings**, the target power of one AP) is an
override of that AP. The per-AP status read lists the SSIDs of the band
with a channel and a power all the same, so the import reads the
overrides and marks a band off when every override radio of the AP on that
band has `enabled` false. When Meraki refuses the organization-wide read,
an import or **Sync** reads the overrides of each AP on its own; an AP
whose read fails too is named in the warning "Radios set to Off not read
for ...". An [auto-sync](#auto-sync) makes no call per AP and warns "The
radios set to Off in Meraki were not read ...". Either way, a radio last
read as turned off stays off until a run can read it again, and another
one turned off since may show as on.

**Bands an RF profile turns off.** A band the AP's RF profile leaves out
is off in the reading too, marked by the same rules as in
[a collection](meraki-topology.md#wireless-access-points). A band Meraki
reports no radio for is not added: a profile also leaves out the bands an
AP does not have. When Meraki refuses the profiles, the run warns "The
bands the RF profiles turn off were not read ...": a radio last read as
off stays off, and another one may show as on.

**Calls per run.** An import or **Sync** makes 3 calls for the network
(network, floor plans, access points), 6 with radios, 7 when an AP is on
an RF profile and 8 when a profile picks its bands per SSID, one more page
each past 1000 APs (100 for the overrides), plus one to three per AP only
when Meraki refuses the organization-wide radio reads. An
[auto-sync](#auto-sync) makes the same 3 to 8 and never one per AP. Each floor plan image is one download from the
storage host, not a Dashboard API call; an auto-sync downloads only the
image of a floor that has none.

The floor plan image link (`imageUrl`) is a pre-signed link to a storage
host, not to the Dashboard API. Plexus downloads it **without the API key**,
over `https` only, through the
[outbound address check](webhooks.md#outbound-address-check), without
following redirects, and stops past 20 MB. A download that is not a JPEG,
PNG, GIF, WebP or SVG image is refused.

The Plexus server needs outbound HTTPS to that storage host as well as to
the Dashboard API: an import that reads the floors and APs but warns
"image not downloaded" reached the API and not the storage host. The
warning names the host and the reason:

| Warning | What to do |
|---|---|
| `could not connect to the image host <host> on port 443` | Allow outbound HTTPS from the Plexus server to that host on the firewall or proxy. |
| `does not trust the certificate of the image host <host>` | A firewall or proxy that inspects HTTPS re-signs the host's traffic: exempt the host from inspection, or put the inspecting certificate authority's certificate in `certs/trusted-ca/` on the Plexus server and restart Plexus (see the firewall guide). The reason of the check follows the host in brackets, for example `(unable to get local issuer certificate)`. |
| `the image host <host> did not answer in time` | The connection is dropped or too slow: check the same firewall or proxy. |
| `the image host answered HTTP 403` | The link expired or was refused: run **Sync** again. |

The firewall guide has the rule and the steps for an inspecting firewall
([deploy/FIREWALL.md](../deploy/FIREWALL.md), sections 7c and 7d). The server log has the
transport's own error for each failed download (logger
`plexus.ap_planner`). Until the host is reachable, upload the
same drawing by hand with **Upload floor image** (the same one, so the
imported AP positions line up). It stays while the download fails; once
the host answers, the next import or **Sync** replaces it with Meraki's.

### How positions are computed

Meraki gives each AP a map position (latitude and longitude) and each floor
plan its four corners on the map. Plexus turns the AP's position into its
place on the floor drawing: across the top edge and down the left edge of
the floor plan, as the two numbers `x_pct` and `y_pct` from 0 to 1. A
floor plan turned on the map works the same way.

An AP up to 5% outside the floor is put on the nearest edge. One farther
out, or with no map position, stays on the floor unplaced, in the tray.

### Locked and automatic positions

An AP placed from its map position is **automatic** (source `vendor` from
the corners, `gps` from anchors): the next import or auto-place moves it
when its map position changes.

An AP you add, drag, move with the arrow keys or place from the tray, or
take off the drawing through the API, is **locked** (source `manual`):
imports, **Sync** and auto-place leave its place alone and only refresh its
model, map position and observed radios, and its name unless you changed it
(see [AP names](#ap-names)). **Reset to Meraki location**
unlocks it and places it from its map position again, or leaves it
unplaced when that is impossible.

### Re-import

Import the same network again at any time, or select **Sync**. Floors are
matched by their source, network and Meraki floor plan, APs by serial on
every floor of the site, so nothing is duplicated. An automatic AP moves
with its map position; a locked one stays, even on another floor you moved
it to. An AP that moved to another floor plan moves to that floor. Planned
radios and [names](#ap-names) that you changed stay; the observed radios
are replaced by the new read, and a planned radio you never changed
follows it (see [Radios](#radios)). An AP the run adds is marked **New** (see
[APs that need a location](#aps-that-need-a-location)), except on the
first import of the network, or the first after **Unlink**.

### Auto-sync

After every stored collection of a Meraki source (scheduled, by hand, and
of the demo organization too), each network of the source linked with
**Auto-sync after each collection** on is imported again in the
background, one after the other, with its link's site, **Floor for APs
without a Meraki floor plan** and **Read radio channel and power**. It
works like **Sync**, with two savings:

- it keeps the floor images (it downloads one only for a floor without
  one), and
- it reads radios only through the three organization-wide calls, never one
  call per AP. When the organization refuses them, the run warns; a
  **Sync** or an import reads those radios AP by AP.

That is 3 Dashboard API `GET`s per network, 6 with radios (see
[Dashboard API reads](#dashboard-api-reads)). An auto-sync never fails or
delays the collection, and a pass is skipped while an import of the same
source runs.

Each run's outcome is kept on the link: the time, the status and the line
shown in [Meraki sync](#meraki-sync), which starts with "N added," when
the run added APs (a first import counts every AP as added; only a later
run marks them **New**). The audit log gets one `geo_meraki_auto_sync`
line, by the user `auto-sync`, only for a network the run added an AP to
or failed on; a run that found nothing new is on the link only.

### Demo organization

The demo organization (**Sources > Load sample data**, no API key) has two
invented floor plans on its `HQ-DataCenter` network: **Ground Floor** and
**First Floor**, each with three APs and a drawing, plus three APs in an
annex with no floor plan, which go to **Ground Floor** and wait in its
tray. `HQ-DataCenter-AP2` has its 2.4 GHz radio set to Off in Meraki and
`HQ-DataCenter-AP3` its 5 GHz radio down; the RF profile of
`Branch-Atlanta-AP1` turns its 2.4 GHz radio off. The network list counts all nine. Its import needs no network
access, so you can try the planner without a Meraki key.

Its other networks (`DR-DataCenter` and the branches) have access points
and no floor plan, as a live network without floor plans does: the import
brings the number of APs the network list shows and ends **partial**,
with a warning that the network has no floor plans. Into a site with a
floor the APs go to the fallback floor, else the site's first floor, and
wait in its tray; into a new site, which has no floor, they are listed as
unassigned. Each of these APs has an invented map position on a building
30 m by 15 m, so you can try anchors on such a floor: drag two APs to
their place and select **Auto-place** (see below). A branch has two to
four APs; `Branch-Atlanta` has four, two to anchor and two to place.

## Auto-place and calibration

**Auto-place** places every unlocked AP of a floor that has a map position:

- On a floor with corners (an imported Meraki floor plan), through the
  corners.
- On any other floor, through **anchors**: the locked APs that have a map
  position, at least two. Drag two such APs to their true place on the
  drawing; Plexus fits the drawing to the map from them (scale, turn and
  shift, a least-squares fit when there are more than two) and places the
  rest. Set the floor's image size in pixels (`image_width`,
  `image_height`) for anchors to work; the page sets it from the image.
  Anchors far apart on the drawing give the best fit.

With neither, auto-place places nothing and says so. APs without a map
position are skipped and counted.

## Radios

Each AP has **planned** radios (`radios`, yours to change) and **observed**
radios (`observed`, what the last Meraki import read, with `observed_at`).
An imported AP starts with its planned radios equal to the observed ones.

On a re-import, **Sync** or auto-sync that reads the radios, each band is
compared on its own. A planned radio that still says what Meraki reported
before (on with the same channel, width and power, or off) takes the new
reading: a radio turned off, moved to another channel or set to another
power in Meraki is so on the map, in **Coverage** and in **Channels**. A
planned radio you changed stays, and its row is marked **Differs from
Meraki**; **Use Meraki values** makes it follow again. A band the new read
does not report stays as planned.

| Value | Rule |
|---|---|
| `band` | `2.4`, `5` or `6`; one radio per band |
| `channel` | 2.4 GHz: 1 to 14. 5 GHz: the 20 MHz channels 36 to 64, 100 to 144 and 149 to 177 (36, 40 ... 177). 6 GHz: 1 to 233 in steps of 4. `null`: automatic |
| `width_mhz` | 2.4 GHz: 20 or 40. 5 and 6 GHz: 20, 40, 80 or 160. `null`: automatic |
| `power_dbm` | 0 to 36. `null`: automatic |
| `enabled` | The radio is on |

An observed value the rules do not allow (a 320 MHz width) is kept in
`observed` and left automatic in the planned radios.

## Rules worth knowing

- **Status comes from collection.** `status`, `clients` and `utilization`
  are read from the newest collection of the AP's Meraki source; the
  planner does not call Meraki for them. A planned AP with a serial gets
  the state of the AP with that serial. Callers without the `topology`
  feature, or limited by object scope, see them empty.
- **One AP per serial per floor.** A second AP with the same serial on a
  floor is refused (`409`). Planned APs without a serial are not limited.
- **Deleting a floor** deletes its APs; a link that used it as its
  **Floor for APs without a Meraki floor plan** goes back to **Automatic**.
  Deleting a Meraki source keeps the APs it brought, without their source,
  and removes its links.
- **A deleted AP comes back.** Delete an imported AP that is still on the
  Meraki network and the next import, **Sync** or auto-sync adds it again,
  marked **New**.
- **One link per network.** Each import writes its choices to the link,
  so an import with **Automatic (the site's first floor)** clears a floor
  chosen in **Meraki sync**. **Unlink** keeps the floors and APs, but the
  APs that network's Meraki source brought to the site are no longer
  **New** (unless another network of the same source still syncs into the
  site); the next import of the network is a first import and marks no AP
  **New**.
- **New APs alert once per site.** A run that adds APs to a site sends one
  `ap_needs_location` alert to the notification channels; later runs
  update it until the site has no **New** AP left (see [Alert to the
  notification channels](#alert-to-the-notification-channels)).
- **Import jobs are kept in memory**, for five minutes after they end. A
  restart loses a running import; start it again.

## Limits

- Meraki only. Other vendors' APs are placed by hand; their live state is
  under Monitoring > [Wireless](monitoring.md#wireless-access-points).
- Nothing is written back to Meraki.
- Coverage and channel conflicts are estimates from a distance model
  (see [Coverage](#coverage)), not RF prediction or a site survey: walls,
  materials, antenna patterns and other floors are not modeled.
- The planner does not suggest channels or power; you set them.
- An exported PDF page is a picture of the map: its text cannot be
  selected or searched. A bulk export keeps every page in the browser's
  memory until it is saved; for very many floors, export one site at a
  time.
- Auto-sync follows the collections: an AP added in Meraki shows after the
  next collection of its source, not before. It keeps the floor images, so
  a floor plan image changed in Meraki arrives with the next **Sync** or
  import.
- The floor plan `width` and `height` are taken as meters; the Dashboard
  API reference does not name the unit.

## Who can do what

| Action | Needs |
|---|---|
| See floors and their APs, the views and conflicts, the APs that need a location; export CSV and the map | The `floor-plan` feature |
| Add, move, change, remove APs; **Confirm location**; auto-place; reset a position | `floor-plan.write` |
| Move an AP to another floor | `floor-plan.write`, with write access to both floors |
| Add floors, upload floor images, set the scale | `floor-plan.write` |
| See an AP's live status, clients and utilization | The `topology` feature as well, unrestricted |
| See the linked networks and their settings (**Meraki sync**) | The `floor-plan` and `topology` features, unrestricted |
| List Meraki networks, import a network, **Sync**, change the **Meraki sync** settings, **Sync now**, **Unlink** | `floor-plan.write` (all but the list) and `topology`, unrestricted |

Floors follow the floor object scope: a caller limited to some sites sees
and changes the APs of those sites' floors only (changes need write
scope); another floor answers `404`. A Meraki source is no inventory
object, so a caller limited by object scope sees no Meraki networks or
links and cannot import or sync. Admins pass every check. Every change and import is written
to the audit log under the `geolocation` category.

## API

Same session and CSRF rules as the rest of the Plexus API. Examples use
invented data. See [API reference](api-reference.md#ap-planner).

```
GET    /api/geo/floors/{floor_id}/aps
POST   /api/geo/floors/{floor_id}/aps
PUT    /api/geo/floors/{floor_id}/aps/{ap_id}
DELETE /api/geo/floors/{floor_id}/aps/{ap_id}
POST   /api/geo/floors/{floor_id}/aps/{ap_id}/reset-position
POST   /api/geo/floors/{floor_id}/aps/auto-place
GET    /api/geo/aps/pending
GET    /api/geo/meraki/networks
POST   /api/geo/meraki/import
GET    /api/geo/meraki/import/{job_id}
PUT    /api/geo/ap-sources/{source_id}
DELETE /api/geo/ap-sources/{source_id}
POST   /api/geo/ap-sources/{source_id}/sync
```

Add a planned AP:

```json
POST /api/geo/floors/4/aps
{
  "name": "Lobby AP",
  "x_pct": 0.42,
  "y_pct": 0.18,
  "radios": [
    { "band": "2.4", "enabled": true, "channel": 6, "width_mhz": 20, "power_dbm": 14 },
    { "band": "5", "enabled": true, "channel": 36, "width_mhz": 80, "power_dbm": null }
  ],
  "notes": "Ceiling, above the front desk"
}
```

The answer is `201` with the AP, locked, source `manual`. Without `x_pct`
and `y_pct` it waits in the tray. Every AP looks like this:

```json
{
  "id": 17,
  "floor_id": 4,
  "org_ref": 2,
  "serial": "Q2XX-AAAA-0001",
  "name": "Lobby AP",
  "vendor_name": "HQ-DataCenter-AP1",
  "name_state": "kept",
  "model": "MR46",
  "mac": "e0:55:3d:00:00:01",
  "x_pct": 0.42,
  "y_pct": 0.18,
  "position_source": "vendor",
  "locked": false,
  "lat": 40.00012,
  "lng": -100.00034,
  "radios": [{ "band": "5", "enabled": true, "channel": 36, "width_mhz": 80, "power_dbm": 18.0 }],
  "observed": [{ "band": "5", "enabled": true, "channel": 36, "width_mhz": 80, "power_dbm": 18.0 }],
  "observed_at": "2026-11-14T09:30:00+00:00",
  "rf_profile": "Office high density",
  "notes": "",
  "needs_review": false,
  "status": "online",
  "clients": 12,
  "utilization": [{ "band": "5", "label": "5 GHz", "utilization": 21.5 }],
  "created_at": "2026-11-14T09:30:00",
  "updated_at": "2026-11-14T09:30:00"
}
```

`vendor_name` is the name Meraki last reported (`""` for none), and
`name_state` how the AP's name compares: `same` (or no Meraki name),
`differs`, or `kept` (it differs, and you chose to keep it over this Meraki
name). See [AP names](#ap-names).

`PUT` changes the keys sent: `name`, `notes`, `radios`, `locked`, and
`x_pct` with `y_pct` together (numbers place the AP, locked and
`manual`, and clear `needs_review`; `null` for both takes it off the
drawing, locked). `"needs_review": false` confirms the location (`true` is
refused). `floor_id` moves the AP to another floor of the same site,
unplaced and locked, `needs_review` unchanged; with numbers for `x_pct` and
`y_pct` in the same request it is placed there. `name_choice` settles a
name that differs from Meraki: `"meraki"` takes the Meraki name, `"plexus"`
keeps the AP's own until Meraki renames it; with `name` in the same request,
or for an AP without a `vendor_name`, it is refused. Bad values give `422`, an
unknown floor or AP `404`, a serial already on the floor `409`. A move
needs write access to both floors: a target floor you cannot see is `404`,
one you may only read `403`, a floor of another site `422`.

```json
PUT /api/geo/floors/4/aps/21
{ "floor_id": 5, "x_pct": 0.3, "y_pct": 0.6 }
```

The APs that need a location, per site (the Dashboard rows):

```json
GET /api/geo/aps/pending
{
  "total": 4,
  "sites": [
    {
      "site_id": 3,
      "site_name": "HQ-DataCenter",
      "count": 4,
      "floor_id": 4,
      "aps": [
        { "id": 21, "floor_id": 4, "floor_name": "Ground Floor", "name": "HQ-DataCenter-AP10", "reason": "new" },
        { "id": 18, "floor_id": 4, "floor_name": "Ground Floor", "name": "HQ-DataCenter-AP7", "reason": "unplaced" },
        { "id": 19, "floor_id": 4, "floor_name": "Ground Floor", "name": "HQ-DataCenter-AP8", "reason": "unplaced" },
        { "id": 20, "floor_id": 4, "floor_name": "Ground Floor", "name": "HQ-DataCenter-AP9", "reason": "unplaced" }
      ]
    }
  ]
}
```

It covers imported APs only, on the floors you may read: `reason` is `new`
(`needs_review`) or `unplaced` (no position and not locked). `floor_id` is
the floor holding most of them; `aps` lists at most 5 a site, new first.

Auto-place answers
`{"placed": 5, "method": "corners", "skipped_no_location": 1, "message": "..."}`
(`method` is `corners`, `anchors` or `null`).

Import a network, then poll the job:

```json
POST /api/geo/meraki/import
{ "org_ref": 2, "network_id": "N_1000", "site_id": null, "fallback_floor_id": null, "read_radios": true, "auto_sync": true }
```

```json
GET /api/geo/meraki/import/3f9c...
{
  "job_id": "3f9c...",
  "status": "completed",
  "progress": { "phase": "access points", "done": 9, "total": 9 },
  "started_at": "2026-11-14T09:30:00.412907+00:00",
  "finished_at": "2026-11-14T09:30:01.118220+00:00",
  "result": {
    "site_id": 3,
    "site_name": "HQ-DataCenter",
    "floors": [
      { "floor_id": 4, "name": "Ground Floor", "created": true, "image": true },
      { "floor_id": 5, "name": "First Floor", "created": true, "image": true }
    ],
    "aps_placed": 6,
    "aps_unplaced": 3,
    "aps_kept": 0,
    "aps_added": 9,
    "aps_unassigned": [],
    "radios_read": 9,
    "warnings": [],
    "source_id": 1,
    "reimport": false
  }
}
```

`aps_added` counts the APs the run added; `reimport` is `true` when the
network was linked before the run, so the APs it added are marked
`needs_review` (and alerted: see [Alert to the notification
channels](#alert-to-the-notification-channels)); `source_id` is the link
the import made or updated.

Change a link's settings, the ones **Sync** and auto-sync use (keys left
out keep their value; `"fallback_floor_id": null` is **Automatic**):

```json
PUT /api/geo/ap-sources/1
{ "auto_sync": false, "fallback_floor_id": 5 }
```

The answer is the link, as in a site's `ap_sources`:

```json
{
  "id": 1,
  "org_ref": 2,
  "org_name": "Example Org",
  "network_id": "N_1000",
  "network_name": "HQ-DataCenter",
  "fallback_floor_id": 5,
  "read_radios": true,
  "auto_sync": false,
  "last_synced_at": "2026-11-14T10:05:00+00:00",
  "last_status": "completed",
  "last_message": "1 added, 2 floors, 7 APs placed, 3 unplaced, 0 kept, 0 unassigned"
}
```

An unknown link or floor is `404`. `DELETE /api/geo/ap-sources/{source_id}`
unlinks (`204`); the floors and APs stay, and the APs its source brought
to the site are no longer `needs_review` (unless another network of the
source still syncs into the site). `POST
/api/geo/ap-sources/{source_id}/sync` imports the network again now with
the link's settings and answers `202 {"job_id": "..."}`, polled like an
import; `400` without an API key, `409` while an import of the source runs.

`GET /api/geo/meraki/networks` lists the Meraki sources you can import
from and their networks, from each source's newest collection (no Meraki
call): `[{"org_ref", "org_name", "snapshot_at", "demo", "networks": [{"id",
"name", "ap_count"}]}]`. Collect a source first to see its networks.

Floors (`GET /api/geo/floors/{floor_id}` and the `floors` of a site) carry
`width_m`, `height_m` (meters, or `null`), `georeferenced` (the floor has
map corners), `vendor` (`meraki` for an imported floor, else `null`),
`vendor_source` (`{"org_ref", "network_id"}`: the Meraki source and network
an imported floor came from, which **Sync** imports again; else `null`) and
`ap_count`. A site (`GET /api/geo/sites/{site_id}`) carries `ap_sources`,
its links (`[]` without the `topology` feature or under object scope). `PUT /api/geo/floors/{floor_id}` takes `width_m` and `height_m`
(positive, `null` clears) and `image_width` and `image_height` (positive
whole pixels).
