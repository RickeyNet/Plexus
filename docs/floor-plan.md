# Floor plans

The Floor Plans page shows where devices are in a building. You create a
site, add floors to it, upload one or more drawings (plans) of each floor,
and drag inventory hosts onto them. Each pin takes the color of the host's
reachability, so you can see which closet or room has a problem.

A site here is the same record as the **Site** on a host. See
[Device model](device-model.md) for how a host's site is set and used.

To put Wi-Fi access points on a floor, or to import the floor plans and AP
positions of a Meraki network, see [AP planner](ap-planner.md).

## Where it is and what you need

- Open **Observe > Floor Plans** in the sidebar. The page title is
  **Floor Plan Mapping**.
- You need the `floor-plan` feature to see the page. Every change, including
  creating sites and moving pins, also needs its Modify level
  (`floor-plan.write`).
- To place hosts you also need the `inventory` feature. The list of hosts
  you can drag comes from the inventory.
- Have the drawings of each floor ready: JPEG, PNG, GIF, WebP or SVG, 20 MB
  each at most.

The page has two tabs: **Floor plans** and **Site map** (see
[Site map](#site-map)). **Floor plans** has two panels. The left panel lists sites, and under the selected
site, its floors. The right panel shows the selected floor: its toolbar, a
strip with one tab per plan, and the open plan with its pins.

## Create a site

1. Select **+ Add Site** at the top of the page.
2. Fill in the **Add Site** dialog:

   | Field | Meaning |
   |---|---|
   | **Name \*** | Required. 200 characters at most. Must be unique. |
   | **Address** | Optional. A street address or a description. |
   | **Latitude** | Optional. -90 to 90. |
   | **Longitude** | Optional. -180 to 180. |

3. Select **Create Site**.

A name that already exists is refused with "Site name '...' already exists."

## Site map

**Observe > Floor Plans > Site map** draws every site you may see on a world
map, at its **Latitude** and **Longitude**, in the color of its health. The
health is that of the worst device in the site, as under **Monitoring >
Devices**:

| Marker color | Site state |
|---|---|
| Red | Down or Critical |
| Yellow | Warning |
| Green | OK |
| Gray | Unreachable, Unknown, or No devices |

Hover over a marker to read the site's name, state and device counts. The
lists below the map give the same for each site, worst first. A site without
both a latitude and a longitude is not drawn; it is listed under **Not on the
map**. Set both when you add the site; to change them on a site that exists,
use the API (`PUT /api/geo/sites/{site_id}`).

Select a marker, or a site's name in the lists below the map (from the
keyboard: Tab to it, then Enter), to see its flagged devices: those that are
**Down**, **Unreachable**, **Critical** or **Warning**, worst first, among the
devices you may see. With access to **Monitoring**, each row links to its
device page and says why it is flagged. Otherwise you see the device names,
health states and counts, without reasons or links. Devices that are OK or
Unknown are not listed; the counts above the list are the same as the marker's.
A site with nothing flagged says so. The page address keeps the open site
(`?site=<id>`), so **Back** from a device returns to the list.

The map zooms to fit the located sites. Its outline is a rough sketch of the
continents, meant for orientation only, and loads nothing from outside your
server.

## Add a floor

1. Select the site in the left panel.
2. Select **+ Add Floor** in the toolbar.
3. Enter a **Floor Name \*** (required, 200 characters at most) and a
   **Floor Number** (a whole number, default `0`).
4. Select **Add Floor**.

Floors are listed by floor number, then by name. A floor name must be unique
within its site.

To change a floor, select it and choose **Edit Floor**. You can change the
name and the floor number, then select **Save**.

## Upload floor plans

A floor holds any number of plans, up to 50. Each plan is one drawing with
its own image and its own pins: for example the whole warehouse, the dock and
the mezzanine.

1. Select the floor in the left panel.
2. Select **Upload Floor Plans**.
3. Choose one or more image files and select **Upload**.

Each image becomes a new plan, named after its file without the extension
(`Dock.png` becomes "Dock"). When the floor already has a plan of that name,
the new one gets ` (2)`, ` (3)` and so on. The files go one at a time, in the
order chosen, and the dialog shows how far it is ("Uploading 2 of 4…").

- When every file worked, the dialog closes and the page opens the first new
  plan.
- When some files fail, the ones that worked stay as plans and the dialog
  stays open with each failed file and the reason, for example a type that
  is not an image, a file over 20 MB, or a floor that already holds 50
  plans. Fix those files, choose them again and select **Upload**, or close
  the dialog.

Until a floor has a plan, the canvas shows "No floor plan image. Use
"Upload Floor Plans" to add one or more."

## Work with a floor's plans

Selecting a floor opens its main plan. The strip above the image has one tab
per plan; **Main** marks the main plan, and a long name is cut short on its
tab (hover for the whole name). Select a tab to open that plan. The buttons
on the right act on the open plan:

| Button | What it does |
|---|---|
| **Rename** | Changes the plan's name: 1 to 200 characters, unique on the floor. A name in use is refused with "This floor already has a plan named ...". |
| **Replace Image** | Uploads a new image for this plan. The old file is deleted. The plan's pins stay where they are, because they are stored relative to the image size (see below). |
| **Make Main** | Makes this plan the main one, after a confirmation. Shown only on a plan that is not the main one. |
| **Delete Plan** | Deletes the plan, its image and its pins, after a confirmation that names the plan and its number of pins. Hosts are not changed. |

The first plan of a floor is its main plan. The [AP planner](ap-planner.md)
and its map exports draw a floor on its main plan; the other plans are for
device pins only. When the floor has access points, the Make Main
confirmation says so: the access points keep their positions, so check them
on the new drawing in the AP planner. Deleting the main plan makes the next
plan the main one.

## Place hosts on a floor

1. Select the floor, then the plan's tab.
2. Tick **Edit pins** in the toolbar. A list named **UNPLACED DEVICES**
   opens below the image. It shows every inventory host that is not yet on
   the open plan, with a dot in its status color.
3. Drag a host from the list and drop it on the image. The pin is saved
   where you drop it.
4. To move a pin, drag it to a new place while **Edit pins** is ticked. The
   new position is saved when you release the mouse.
5. Untick **Edit pins** when you are done. Pins cannot be moved while it is
   off.

When you place a host that has no site, the host takes the site of this
floor. A host that already has a site keeps it.

## Read the map

Each pin shows the first three letters of the host name. Hover over a pin to
see the full host name and IP address.

| Pin color | Host status | Meaning |
|---|---|---|
| Green | `up` | Polling reaches the device. |
| Red | `down` | Polling does not reach the device. |
| Gray | Anything else | No status yet, or an unknown status. |

Under each site name, the left panel shows:

| Item | Meaning |
|---|---|
| `N floors` | Floors in the site. |
| `N pinned` | Pins on all plans of all floors of the site. A host pinned on two plans counts twice, here and in the dots. |
| `N hosts` | Inventory hosts whose **Site** is this site, placed or not. |
| Green dot and number | Pins whose host answers, also one with a warning or critical problem open. |
| Red dot and number | Pins whose host is down, or unreachable behind a down device. |
| Gray dot and number | Pins whose host nothing monitors (never polled, monitoring off, or no state from its source) and that has no problem open. |

The dots use the same host health as **Monitoring > Devices**, over the hosts
you may see. The pin colors on a plan use the host status (table above), so
the two can differ for a while.

A number in brackets after a floor name is the number of pins on all plans of
that floor.
Select **Refresh** to reload the site list.

## Rules worth knowing

- **Pin positions are relative.** A pin is stored as two numbers from 0 to
  1: its distance across and down the image. Pins stay in the same place on
  the drawing when the browser scales the image, and after **Replace Image**
  with an image of the same layout.
- **Pins belong to a plan.** A host has at most one pin per plan; placing
  it again on the same plan moves that pin. The same host can be placed on
  several plans of a floor and on several floors. The **UNPLACED DEVICES**
  list only checks the plan you have open.
- **At most 50 plans per floor.** Delete a plan to make room for another.
- **Status comes from monitoring.** Pin colors use the host status that
  polling sets. The floor plan does not poll devices itself.
- **Deleting a floor** asks first ("Delete floor "..." and all its device
  pins?"). It deletes the floor, all its plans with their pins and image
  files, and its access points (see [AP planner](ap-planner.md)). Hosts are
  not changed.
- **Deleting a site** deletes its floors, their plans, pins, access points
  and images, and its links to Meraki networks. Hosts
  that had this site lose it (their **Site** becomes empty). VLANs that
  belong to the site are deleted too; see [VRFs and VLANs](vrfs-and-vlans.md).
  The page has no button for this; use the API.
- **Not on the page today:** editing a site, deleting a site and removing a
  single pin. The API supports all three (see below).
- **Deleting a host** removes its pins on every plan of every floor.
- **SVG images** are served with a strict content security policy, so a
  script inside an uploaded SVG does not run.
- **Image storage.** Each plan's image is stored on the server in the
  `floor_plans` folder of the installation, or in the folder named by the
  `GEO_FLOOR_PLAN_DIR` environment variable.

## Who can do what

| Action | Needs |
|---|---|
| See sites, floors, plans and pins | The `floor-plan` feature |
| Create or change sites and floors; upload, rename, replace, make main or delete plans | `floor-plan` with Modify (`floor-plan.write`) |
| Place, move or remove pins | `floor-plan` with Modify (`floor-plan.write`) |
| See the list of hosts to place | The `inventory` feature as well |

Admins pass every feature check. Every change is written to the audit log
under the `geolocation` category.

## API

All routes are under the same session and CSRF rules as the rest of the
Plexus API. Examples use invented data. See
[API reference](api-reference.md) for the full list.

```
GET    /api/geo/overview
GET    /api/geo/sites
POST   /api/geo/sites
GET    /api/geo/sites/{site_id}
PUT    /api/geo/sites/{site_id}
DELETE /api/geo/sites/{site_id}
GET    /api/geo/sites/{site_id}/flagged-hosts
POST   /api/geo/sites/{site_id}/floors
GET    /api/geo/floors/{floor_id}
PUT    /api/geo/floors/{floor_id}
DELETE /api/geo/floors/{floor_id}
POST   /api/geo/floors/{floor_id}/plans
PUT    /api/geo/floors/{floor_id}/plans/{plan_id}
DELETE /api/geo/floors/{floor_id}/plans/{plan_id}
POST   /api/geo/floors/{floor_id}/plans/{plan_id}/image
GET    /api/geo/floors/{floor_id}/plans/{plan_id}/image
POST   /api/geo/floors/{floor_id}/image
GET    /api/geo/floors/{floor_id}/image
GET    /api/geo/floors/{floor_id}/placements?plan_id={plan_id}
PUT    /api/geo/floors/{floor_id}/placements/{host_id}
DELETE /api/geo/floors/{floor_id}/placements/{host_id}?plan_id={plan_id}
```

`GET /api/geo/overview` returns every site you may see with its health. It
covers the hosts you may see that stand in the site: hosts whose **Site** is
the site, hosts in one of its racks and hosts pinned on one of its floor
plans, each once. `health_counts` counts them by state (`down`,
`unreachable`, `critical`, `warning`, `ok`, `unknown`) and `health_state` is
the worst of those in that order (`null` for a site with no host). `unknown`
is a host that nothing monitors and that has no problem open. `online_count`,
`offline_count` and `unknown_count` count pins.

`GET /api/geo/sites/{site_id}/flagged-hosts` returns `{site_id, name,
health_counts, hosts}`: the same counts for one site, and its hosts that are
`down`, `unreachable`, `critical` or `warning`, worst first. Each host carries
`host_id`, `hostname`, `ip_address` and `state`. With the `monitoring` feature,
each also carries `monitoring: {top_reason, reason_count}`, as in the health
summary of `GET /api/monitoring/polls`. A site you may not see gives `404`.

Create a site:

```json
POST /api/geo/sites
{ "name": "HQ", "address": "1 Example Street", "lat": 51.5, "lng": -0.12 }
```

The answer is `201` with the new site. A duplicate name gives `409`.
`GET /api/geo/sites/{site_id}` returns the site with a `floors` list and
`ap_sources`, its linked Meraki networks (see
[AP planner](ap-planner.md#api)). Each floor in that list carries
`plan_count`.

`GET /api/geo/floors/{floor_id}` (and the answer of its `PUT`) adds
`plans`, the floor's plans with the main plan first. The floor's
`image_filename` is the main plan's file, `null` while the floor has no plan.
A plan:

```json
{
  "id": 12,
  "floor_id": 4,
  "name": "Dock",
  "image_filename": "floor_4_0a1b2c3d4e5f6a7b.png",
  "sort_order": 1,
  "is_main": false,
  "created_at": "2026-11-14 09:30:00",
  "updated_at": "2026-11-14 09:30:00"
}
```

Upload an image as `multipart/form-data` with the file in the `file` field.
Another file type gives `400`; a file over 20 MB gives `413`.

- `POST /api/geo/floors/{floor_id}/plans` adds a plan (`201`, the plan). The
  optional query parameter `name` (1 to 200 characters) names it; without
  it the plan is named after the file, with ` (2)`, ` (3)`... added when
  that name is taken. A floor that already holds 50 plans gives `409`.
- `PUT /api/geo/floors/{floor_id}/plans/{plan_id}` takes
  `{"name": "Dock east"}` to rename (`409` when the floor has a plan of that
  name) or `{"main": true}` to make it the main plan.
- `POST /api/geo/floors/{floor_id}/plans/{plan_id}/image` replaces the
  plan's image; its pins stay.
- `DELETE /api/geo/floors/{floor_id}/plans/{plan_id}` deletes the plan, its
  image and its pins; the next plan becomes the main one.
- `GET /api/geo/floors/{floor_id}/image` serves the main plan's image, and
  `POST /api/geo/floors/{floor_id}/image` replaces it, or adds the floor's
  first plan when it has none.

Place or move a host on a plan:

```json
PUT /api/geo/floors/4/placements/42
{ "x_pct": 0.25, "y_pct": 0.6, "plan_id": 12 }
```

```json
{
  "id": 9,
  "floor_id": 4,
  "plan_id": 12,
  "host_id": 42,
  "x_pct": 0.25,
  "y_pct": 0.6,
  "created_at": "2026-11-14 09:30:00",
  "updated_at": "2026-11-14 09:30:00"
}
```

`x_pct` and `y_pct` must be between 0 and 1. An unknown floor or host gives
`404`. `GET /api/geo/floors/{floor_id}/placements?plan_id=12` returns that
plan's pins, each with its `plan_id` and the host's `hostname`, `ip_address`
and `status`. `DELETE /api/geo/floors/{floor_id}/placements/{host_id}?plan_id=12`
removes the host's pin from that plan. In all three, a `plan_id` left out
means the floor's main plan, and one that is not a plan of the floor gives
`404`.

A floor also carries `width_m`, `height_m`, `georeferenced`, `vendor`,
`vendor_source` and `ap_count`, and `PUT /api/geo/floors/{floor_id}` takes `width_m`,
`height_m`, `image_width` and `image_height`; see
[AP planner](ap-planner.md#api). The access point routes under
`/api/geo/floors/{floor_id}/aps` are described there too.
