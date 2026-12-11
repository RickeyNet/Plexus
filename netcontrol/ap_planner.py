"""AP planner: Wi-Fi access points on floor plans.

The logic behind ``netcontrol/routes/geo_aps.py``, callable without HTTP:

- **Radio rules** (``radio_problem``, ``sanitize_radios``): the channels and
  widths a band allows and the power range, for planned radios.
  ``follow_observed``: on a re-import, a planned radio that still says what
  Meraki last reported takes the new reading; one a person changed stays.
- **Positions** (``placement_for``, ``floor_fit``, ``auto_place``,
  ``reset_position``): an AP with a GPS position goes onto a floor through
  the floor's georeferenced corners (source ``vendor``) or, on a floor with
  none, through a similarity fit of the locked APs that carry a GPS
  position too (anchors, source ``gps``; ``netcontrol/floor_geometry.py``).
  A locked AP keeps the position a person gave it.
- **Meraki import** (``import_meraki_network``): one network of a Meraki
  source. Its floor plans become floors of a site (found or made by the
  network's name, or the site given), matched by ``vendor_ref``
  (``meraki:<source id>:<network id>:<floor plan id>``) on a re-import (a
  network imported before goes to the site its floors are in, so a renamed
  site is found again); each floor plan
  image is stored like an upload; each AP is upserted by floor and serial,
  placed from its map position unless locked; APs on no floor plan go to the
  fallback floor given, else to the site's first floor, and are listed as
  unassigned only when the site has no floor. APs that left the network are
  reported, never deleted. Every import keeps the link of the site and the
  network (``geo_ap_sources``: its Sync settings and last outcome); an AP a
  re-import adds (the link existed before the run) is marked
  ``needs_review`` until a person places it or confirms it. An AP takes its
  Meraki name until a person names it in Plexus; from then on an import
  keeps their name and only stores the Meraki one (``synced_name``). Reads:
  ``netcontrol/integrations/meraki/floor_plans.py``; the demo source uses
  the invented floor plans of ``netcontrol/integrations/meraki/sample.py``
  (one network; its other networks have APs and no floor plan).
- **Auto-sync** (``start_auto_sync``, ``auto_sync_source``): after every
  stored collection of a Meraki source (``meraki_topology._store_snapshot``,
  scheduled or by hand, the demo source too), a supervised task imports
  again each network of the source whose link has ``auto_sync`` on, one
  after the other, with the link's site, fallback floor and radio setting,
  keeping the floor images it has and without per-AP radio reads. It shares
  the one-import-per-source guard (``RUNNING_IMPORTS``: a pass is skipped
  while an import of the source runs), stores each outcome on the link,
  writes an audit line for a network it added an AP to or failed on (not
  for a pass that found nothing new), and never fails or delays the
  collection.

  **Cost of one auto-sync of one network** (Dashboard API, all GET): 3
  calls (``getNetwork``, ``getNetworkFloorPlans``,
  ``getOrganizationDevices`` filtered to the network's access points), 6
  with radios (``getOrganizationWirelessRadioStatusesByDevice``,
  ``getOrganizationWirelessRfProfilesAssignmentsByDevice`` and
  ``getOrganizationWirelessRadioOverridesByDevice``), 7 when an AP is on an
  RF profile (``getNetworkWirelessRfProfiles``), 8 when a profile picks its
  bands per SSID (``getNetworkWirelessSsids``), one more page each
  past 1000 APs (100 for the overrides); never one call per AP. A floor
  without an image costs one image download from the storage host (not the
  Dashboard API).
  The calls share the source's request budget (``pacer_for_org``).
- **Alert** (``alert_new_aps``, ``resolve_new_ap_alert``; type and metric
  ``ap_needs_location``, warning): a re-import, Sync or auto-sync that adds
  APs to a site (the result's ``reimport`` and ``aps_added``) raises one
  alert per site, with the new APs' names and the AP Planner link the
  Dashboard row uses (``planner_link``, an in-app path). With the public
  base URL set (Settings > Notifications, ``netcontrol/public_url.py``)
  the message carries that link as an absolute URL a person can click in
  an email or chat message; unset, the in-app path. A site has no
  inventory host, so like every alert without one it goes to the
  notification channels only
  (``topology_availability.deliver_alert``: the default channels and their
  severity floors; a suppression of the metric mutes it), and its open
  state is kept here (``geo_ap_alerts``). While it is open a later run that
  adds APs updates it and sends nothing, and a new AP placed, confirmed or
  deleted while others wait brings its stored count and text up to date;
  it closes when the site has no new AP left (placed, confirmed, deleted,
  its network unlinked). A first import raises nothing.

Meraki only: other wireless vendors' APs are placed by hand.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from typing import Any

import routes.database as db

from netcontrol.floor_geometry import Similarity, apply_similarity, fit_similarity, latlng_to_pct, valid_latlng
from netcontrol.floor_images import FloorImageError, save_floor_image
from netcontrol.integrations.meraki import floor_plans, sample
from netcontrol.integrations.meraki.client import DEFAULT_BASE_URL, MerakiApiError, MerakiClient, pacer_for_org
from netcontrol.integrations.meraki.collector import sanitize_options
from netcontrol.public_url import absolute_url, load_base_url
from netcontrol.routes.outbound_http import delivery_error_text
from netcontrol.routes.shared import _audit
from netcontrol.routes.topology_availability import alert_suppressed, deliver_alert
from netcontrol.task_supervision import supervise_task
from netcontrol.telemetry import configure_logging, redact_value

LOGGER = configure_logging("plexus.ap_planner")

BANDS = ("2.4", "5", "6")
# The 20 MHz channel numbers each band allows.
CHANNELS: dict[str, frozenset[int]] = {
    "2.4": frozenset(range(1, 15)),
    "5": frozenset(
        [36, 40, 44, 48, 52, 56, 60, 64] + list(range(100, 145, 4)) + [149, 153, 157, 161, 165, 169, 173, 177]
    ),
    "6": frozenset(range(1, 234, 4)),
}
WIDTHS: dict[str, frozenset[int]] = {
    "2.4": frozenset({20, 40}),
    "5": frozenset({20, 40, 80, 160}),
    "6": frozenset({20, 40, 80, 160}),
}
POWER_MIN_DBM = 0.0
POWER_MAX_DBM = 36.0
POSITION_SOURCES = ("vendor", "gps", "manual")
VENDOR_REF_PREFIX = "meraki"
# The audit user of the imports after a collection.
AUTO_SYNC_USER = "auto-sync"
# org_ref -> the job id of the import running for that source ("auto-sync"
# for an auto-sync pass): one import per source at a time.
RUNNING_IMPORTS: dict[int, str] = {}
_MESSAGE_MAX = 1000
# The alert of a site whose re-import added APs (see the module docstring).
ALERT_TYPE = "ap_needs_location"
METRIC = "ap_needs_location"
ALERT_SEVERITY = "warning"
_ALERT_NAMES = 5
PLANNER_PATH = "/network-tools/ap-planner"

ProgressFn = Callable[[dict], None]
ImageSource = Callable[[dict], Awaitable[tuple[bytes, str] | None]]


# ── Radios ────────────────────────────────────────────────────────────────────


def radio_problem(radio: dict[str, Any]) -> str | None:
    """Why a planned radio is not valid, or ``None``."""
    band = str(radio.get("band") or "")
    if band not in BANDS:
        return "band must be 2.4, 5 or 6"
    channel = radio.get("channel")
    if channel is not None and channel not in CHANNELS[band]:
        return f"channel {channel} is not a {band} GHz channel"
    width = radio.get("width_mhz")
    if width is not None and width not in WIDTHS[band]:
        allowed = ", ".join(str(w) for w in sorted(WIDTHS[band]))
        return f"a {band} GHz channel width is {allowed} MHz"
    power = radio.get("power_dbm")
    if power is not None and not POWER_MIN_DBM <= float(power) <= POWER_MAX_DBM:
        return f"power must be {POWER_MIN_DBM:g} to {POWER_MAX_DBM:g} dBm"
    return None


def radios_problem(radios: Iterable[dict[str, Any]]) -> str | None:
    """Why a list of planned radios is not valid (one per band at most), or ``None``."""
    seen: set[str] = set()
    for radio in radios:
        problem = radio_problem(radio)
        if problem:
            return problem
        if radio["band"] in seen:
            return f"more than one {radio['band']} GHz radio"
        seen.add(radio["band"])
    return None


def sanitize_radios(radios: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Radios as planned radios: one per band, a value the rules refuse
    (a 320 MHz width, an unknown channel) left out as ``None``."""
    out: dict[str, dict[str, Any]] = {}
    for radio in radios or []:
        band = str(radio.get("band") or "")
        if band not in BANDS or band in out:
            continue
        clean = {
            "band": band,
            "enabled": bool(radio.get("enabled", True)),
            "channel": radio.get("channel"),
            "width_mhz": radio.get("width_mhz"),
            "power_dbm": radio.get("power_dbm"),
        }
        for key in ("channel", "width_mhz", "power_dbm"):
            if clean[key] is not None and radio_problem({"band": band, key: clean[key]}):
                clean[key] = None
        out[band] = clean
    return [out[b] for b in BANDS if b in out]


def _radio_state(radio: dict[str, Any] | None) -> tuple[Any, ...]:
    """What a radio says, to compare two: a missing or disabled one is off,
    whatever channel, width and power it still carries."""
    if radio is None or not radio.get("enabled", True):
        return (False,)
    return (True, radio.get("channel"), radio.get("width_mhz"), radio.get("power_dbm"))


def follow_observed(
    planned: Iterable[dict[str, Any]] | None,
    previous: Iterable[dict[str, Any]] | None,
    observed: Iterable[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """The planned radios of an AP after a new Meraki reading (``observed``;
    ``previous`` is the reading before it), or ``None`` when they stay.

    A band whose planned radio still says what the previous reading said
    (as an import plans it, ``sanitize_radios``) was never changed by a
    person: it takes the new reading, so a radio turned off or moved in
    Meraki is off or moved on the map after a Sync. A band planned
    otherwise stays, and so does one the new reading lacks."""
    plan = {r["band"]: r for r in sanitize_radios(planned)}
    before = {r["band"]: r for r in sanitize_radios(previous)}
    changed = False
    for radio in sanitize_radios(observed):
        band = radio["band"]
        state = _radio_state(plan.get(band))
        if state == _radio_state(before.get(band)) and state != _radio_state(radio):
            plan[band] = radio
            changed = True
    return [plan[b] for b in BANDS if b in plan] if changed else None


# ── Positions ─────────────────────────────────────────────────────────────────


def georeferenced(floor: dict[str, Any]) -> bool:
    return isinstance(floor.get("corners"), dict)


def anchors_of(aps: Iterable[dict[str, Any]], *, exclude_id: int | None = None) -> list[tuple]:
    """``(lat, lng, x_pct, y_pct)`` of the locked, placed APs with a GPS position."""
    out = []
    for ap in aps:
        if not ap.get("locked") or ap.get("id") == exclude_id or ap.get("x_pct") is None or ap.get("y_pct") is None:
            continue
        if valid_latlng(ap.get("lat"), ap.get("lng")) is None:
            continue
        out.append((ap["lat"], ap["lng"], ap["x_pct"], ap["y_pct"]))
    return out


def floor_fit(
    floor: dict[str, Any], aps: Iterable[dict[str, Any]], *, exclude_id: int | None = None
) -> Similarity | None:
    """The anchor fit of a floor (``None`` with fewer than two usable anchors)."""
    return fit_similarity(
        anchors_of(aps, exclude_id=exclude_id),
        float(floor.get("image_width") or 0),
        float(floor.get("image_height") or 0),
    )


def placement_for(floor: dict[str, Any], lat: Any, lng: Any, fit: Similarity | None) -> dict[str, Any]:
    """``{x_pct, y_pct, position_source}`` for a GPS position on a floor:
    through the floor's corners (``vendor``), else through ``fit``
    (``gps``); all ``None`` when neither places it (no position, outside
    the floor, nothing to place by)."""
    if georeferenced(floor):
        pct = latlng_to_pct(lat, lng, floor["corners"])
        source = "vendor"
    elif fit is not None:
        pct = apply_similarity(fit, lat, lng)
        source = "gps"
    else:
        pct = None
    if pct is None:
        return {"x_pct": None, "y_pct": None, "position_source": None}
    return {"x_pct": round(pct[0], 6), "y_pct": round(pct[1], 6), "position_source": source}


def _no_method_message() -> str:
    return (
        "This floor has no georeferenced corners and fewer than two locked APs with a GPS position: "
        "drag two APs that have a GPS position to their place first"
    )


async def auto_place(floor: dict[str, Any]) -> dict[str, Any]:
    """Place every unlocked AP of the floor that has a GPS position: through
    the corners, else through the anchors. One outside the floor is left
    unplaced."""
    aps = await db.list_geo_aps(floor["id"])
    fit = None if georeferenced(floor) else floor_fit(floor, aps)
    method = "corners" if georeferenced(floor) else ("anchors" if fit is not None else None)
    unlocked = [ap for ap in aps if not ap["locked"]]
    located = [ap for ap in unlocked if valid_latlng(ap.get("lat"), ap.get("lng")) is not None]
    skipped = len(unlocked) - len(located)
    if method is None:
        return {"placed": 0, "method": None, "skipped_no_location": skipped, "message": _no_method_message()}
    placed = outside = 0
    for ap in located:
        position = placement_for(floor, ap["lat"], ap["lng"], fit)
        if position["x_pct"] is None:
            outside += 1
        else:
            placed += 1
        await db.update_geo_ap(ap["id"], **position)
    via = "the floor's corners" if method == "corners" else f"{len(anchors_of(aps))} anchor APs"
    parts = [f"Placed {placed} AP{'s' if placed != 1 else ''} through {via}"]
    if outside:
        parts.append(f"{outside} outside the floor left unplaced")
    if skipped:
        parts.append(f"{skipped} without a GPS position skipped")
    return {"placed": placed, "method": method, "skipped_no_location": skipped, "message": "; ".join(parts) + "."}


async def reset_position(floor: dict[str, Any], ap: dict[str, Any]) -> dict[str, Any] | None:
    """Unlock an AP and place it from its GPS position again (unplaced when
    that is impossible)."""
    fit = None if georeferenced(floor) else floor_fit(floor, await db.list_geo_aps(floor["id"]), exclude_id=ap["id"])
    position = placement_for(floor, ap.get("lat"), ap.get("lng"), fit)
    return await db.update_geo_ap(ap["id"], locked=False, **position)


# ── Names ─────────────────────────────────────────────────────────────────────


def synced_name(row: dict[str, Any] | None, vendor_name: str) -> dict[str, str]:
    """The name columns an import writes for an AP Meraki reports as
    ``vendor_name`` (``row``: its stored row, ``None`` for a new AP).

    A name follows Meraki while it is the last Meraki name stored
    (``row["vendor_name"]``); any other name was given in Plexus and stays:
    ``name`` is left out. It is left out as well when it would not change,
    so an import does not undo a rename made while it runs (its rows are
    read when it starts)."""
    if row is None:
        return {"name": vendor_name, "vendor_name": vendor_name}
    name = row["name"]
    if name.strip() and name not in (row["vendor_name"], vendor_name):
        return {"vendor_name": vendor_name}
    fields = {"vendor_name": vendor_name, "vendor_name_kept": ""}
    if name != vendor_name:
        fields["name"] = vendor_name
    return fields


def name_state(ap: dict[str, Any]) -> str:
    """An AP's name against the one Meraki last reported: ``same`` (equal,
    or Meraki reported none), ``differs``, or ``kept``: it differs and a
    person chose to keep theirs over this Meraki name."""
    vendor_name = ap["vendor_name"]
    if vendor_name in ("", ap["name"]):
        return "same"
    return "kept" if ap["vendor_name_kept"] == vendor_name else "differs"


# ── Meraki import ─────────────────────────────────────────────────────────────


def is_sample_source(org: dict[str, Any]) -> bool:
    """The demo Meraki source (bundled data, no API key)."""
    from netcontrol.routes.meraki_topology import _is_demo

    return str(org.get("provider") or "meraki") == "meraki" and _is_demo(org)


def vendor_ref(org_ref: int, network_id: str, floor_plan_id: str) -> str:
    """The ``vendor_ref`` of the floor of a Meraki floor plan. It names the
    source and the network too, so a floor says what to import again
    (``vendor_source`` of a floor, ``routes/db/geolocation.py``)."""
    return f"{VENDOR_REF_PREFIX}:{int(org_ref)}:{network_id}:{floor_plan_id}"


async def _read_live(
    org: dict[str, Any], network_id: str, read_radios: bool, per_ap_fallback: bool, progress: ProgressFn | None
) -> dict[str, Any]:
    api_key = await db.get_meraki_org_api_key(org["id"])
    if not api_key:
        raise ValueError(
            await db.missing_source_api_key_reason(org["id"], "No API key is stored for this organization")
        )
    options = sanitize_options(org.get("options"))
    async with MerakiClient(
        api_key,
        base_url=org.get("base_url") or DEFAULT_BASE_URL,
        max_concurrency=options["max_concurrency"],
        requests_per_second=options["requests_per_second"],
        # One budget with the source's collections, scans and alert polls.
        pacer=pacer_for_org(org),
    ) as client:
        from netcontrol.routes.meraki_topology import _resolve_org_id

        org_id = await _resolve_org_id(client, org)
        return await floor_plans.read_network(
            client, org_id, network_id, read_radios=read_radios, per_ap_fallback=per_ap_fallback, progress=progress
        )


def _read_sample(network_id: str, read_radios: bool) -> dict[str, Any]:
    data = floor_plans.network_data(sample.build_sample_floor_plan_raw(network_id), network_id)
    if not read_radios:
        data["radios"], data["rf_profiles"] = {}, {}
    data["warnings"] = []
    data["radios_read"] = sum(1 for ap in data["aps"] if ap["serial"] in data["radios"])
    return data


async def _sample_image(plan: dict) -> tuple[bytes, str] | None:
    return sample.sample_floor_image(plan["id"])


async def _download_image(plan: dict) -> tuple[bytes, str] | None:
    if not plan.get("image_url"):
        return None
    return await floor_plans.fetch_floor_image(plan["image_url"])


class ImportFailedError(Exception):
    """An import that failed; ``message`` is for the user (the details are
    logged)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def import_failure_message(exc: BaseException) -> str:
    """The user-facing text of a failed import (details logged here)."""
    if isinstance(exc, MerakiApiError):
        LOGGER.warning("ap planner: Meraki import failed: %s", redact_value(str(exc)))
        if exc.status_code in (401, 403):
            return "The Meraki API key was rejected or lacks access to this network"
        if exc.status_code == 404:
            return "The Meraki network was not found with this API key"
        if exc.status_code == 429:
            return "Meraki API rate limit exceeded; try again later"
        if exc.status_code and exc.status_code >= 500:
            return f"Meraki API error (HTTP {exc.status_code})"
        return "Could not reach the Meraki API"
    if isinstance(exc, ValueError):
        return str(exc)
    LOGGER.exception("ap planner: Meraki import crashed: %s", type(exc).__name__)
    return "The floor plan import failed; see the server log for details"


def outcome_summary(result: dict[str, Any]) -> str:
    """One line on what an import did (audit and ``last_message``)."""
    added = int(result.get("aps_added") or 0)
    text = (
        f"{f'{added} added, ' if added else ''}"
        f"{len(result['floors'])} floors, {result['aps_placed']} APs placed, {result['aps_unplaced']} unplaced, "
        f"{result['aps_kept']} kept, {len(result['aps_unassigned'])} unassigned"
    )
    warnings = result.get("warnings") or []
    if warnings:
        text += f"; {len(warnings)} warning{'s' if len(warnings) != 1 else ''}: {warnings[0]}"
    return text[:_MESSAGE_MAX]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


async def _record_failure(source_id: int, message: str) -> None:
    try:
        await db.update_geo_ap_source(
            source_id, last_synced_at=_now(), last_status="failed", last_message=message[:_MESSAGE_MAX]
        )
    except Exception as exc:  # noqa: BLE001 - the failure itself is what the caller reports
        LOGGER.warning("ap planner: could not record a failed import: %s", type(exc).__name__)


async def import_meraki_network(
    org: dict[str, Any],
    network_id: str,
    *,
    site_id: int | None = None,
    fallback_floor_id: int | None = None,
    read_radios: bool = True,
    auto_sync: bool = True,
    refresh_images: bool = True,
    per_ap_radio_fallback: bool = True,
    user: str = "",
    progress: ProgressFn | None = None,
    image_source: ImageSource | None = None,
) -> dict[str, Any]:
    """Import one network of a Meraki source (see the module docstring).
    Returns the job result: ``site_id``, ``site_name``, ``source_id`` (the
    link row), ``reimport`` (the link existed before this run: the APs it
    added are marked ``needs_review`` and alerted), ``floors`` (``floor_id``, ``name``, ``created``, ``image``:
    the floor has an image now), ``aps_placed``, ``aps_unplaced``,
    ``aps_kept`` (locked, left where they are), ``aps_added`` (APs this run
    added), ``aps_unassigned`` (names), ``radios_read`` and ``warnings``.

    The link of the network (``geo_ap_sources``) is created or updated with
    the site, the network name, ``fallback_floor_id``, ``read_radios`` and
    ``auto_sync``, and records the outcome. ``refresh_images`` False keeps
    the image a floor has (only a floor without one gets its image);
    ``per_ap_radio_fallback`` False makes no per-AP radio read. Raises
    ``ImportFailedError`` (recorded on an existing link) when the network
    cannot be read or written."""
    link: dict[str, Any] | None = None
    try:
        link = await db.get_geo_ap_source_by_network(org["id"], network_id)
        if is_sample_source(org):
            data = _read_sample(network_id, read_radios)
            image_source = image_source or _sample_image
        else:
            data = await _read_live(org, network_id, read_radios, per_ap_radio_fallback, progress)
            image_source = image_source or _download_image
        result = await apply_network(
            org,
            network_id,
            data,
            site_id=site_id,
            fallback_floor_id=fallback_floor_id,
            user=user,
            progress=progress,
            image_source=image_source,
            review_new=link is not None,
            refresh_images=refresh_images,
        )
        saved = await db.upsert_geo_ap_source(
            org["id"],
            network_id,
            site_id=result["site_id"],
            network_name=data["name"][:200],
            fallback_floor_id=fallback_floor_id,
            read_radios=read_radios,
            auto_sync=auto_sync,
            last_synced_at=_now(),
            last_status="partial" if result["warnings"] else "completed",
            last_message=outcome_summary(result),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - every failure becomes a message for the user
        message = import_failure_message(exc)
        if link is not None:
            await _record_failure(int(link["id"]), message)
        raise ImportFailedError(message) from exc
    result["source_id"] = int(saved["id"]) if saved else None
    result["reimport"] = link is not None
    if result["reimport"] and result.get("aps_added"):
        await alert_new_aps(int(result["site_id"]), int(result["aps_added"]))
    return result


# ── The alert of new APs ──────────────────────────────────────────────────────


def alert_key(site_id: int) -> str:
    return f"{ALERT_TYPE}:site:{site_id}"


def planner_link(site_id: int, floor_id: int | None = None, ap_id: int | None = None) -> str:
    """The AP Planner at a site (a floor, an AP): the Dashboard row's target."""
    link = f"{PLANNER_PATH}?site={site_id}"
    if floor_id is not None:
        link += f"&floor={floor_id}"
    if ap_id is not None:
        link += f"&ap={ap_id}"
    return link


def new_aps_message(site: dict[str, Any], base_url: str = "") -> str:
    """``2 new access points at <site> need a location: <names>`` (five
    names, then ``and N more``) and the AP Planner link. ``site``: a site
    of ``db.list_pending_geo_aps(new_only=True)``; ``base_url``: the public
    base URL the link goes under (``public_url.absolute_url``), the in-app
    path when empty."""
    count = int(site["count"])
    aps = site["aps"][:_ALERT_NAMES]
    names = ", ".join(str(ap["name"] or f"AP {ap['id']}") for ap in aps)
    if count > len(aps):
        names += f" and {count - len(aps)} more"
    one = count == 1 and len(aps) == 1
    link = absolute_url(
        base_url,
        planner_link(site["site_id"], aps[0]["floor_id"], aps[0]["id"])
        if one
        else planner_link(site["site_id"], site["floor_id"]),
    )
    what = "new access point" if count == 1 else "new access points"
    verb = "needs" if count == 1 else "need"
    return f"{count} {what} at {site['site_name']} {verb} a location: {names}. AP Planner: {link}"


async def alert_new_aps(site_id: int, added: int) -> str:
    """After a re-import that added ``added`` APs to the site: open the
    site's alert and send it to the notification channels, or update the
    open one (nothing sent). Returns ``raised``, ``updated``,
    ``suppressed``, ``none`` (no new AP at the site) or ``failed``. Never
    raises but ``CancelledError``: the import does not depend on it."""
    try:
        pending = await db.list_pending_geo_aps(per_site=_ALERT_NAMES, site_id=site_id, new_only=True)
        if not pending["sites"]:
            return "none"
        site = pending["sites"][0]
        count = int(site["count"])
        # One text for the stored row and the channels, opened or updated.
        message = new_aps_message(site, await load_base_url())
        if count <= added:
            # No new AP was waiting at the site before this run: a row left
            # (its APs deleted with their floor or their source) is over.
            await db.close_geo_ap_alert(site_id)
        elif await db.update_geo_ap_alert(site_id, count, message):
            return "updated"
        if await alert_suppressed(None, METRIC):
            return "suppressed"
        if not await db.open_geo_ap_alert(site_id, count, message):
            await db.update_geo_ap_alert(site_id, count, message)  # opened by a run meanwhile
            return "updated"
        await deliver_alert(
            host_id=None,
            name=str(site["site_name"]),
            alert_type=ALERT_TYPE,
            metric=METRIC,
            message=message,
            severity=ALERT_SEVERITY,
            dedup_key=alert_key(site_id),
            value=float(count),
        )
        return "raised"
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - an alert never fails the import
        LOGGER.warning("ap planner: alert of site %s failed: %s", site_id, type(exc).__name__)
        return "failed"


async def resolve_new_ap_alert(site_id: int) -> bool:
    """Close the site's alert when it has no new AP left (one query);
    while new APs remain, bring the open alert's stored count and text up
    to date (the APs still waiting, nothing sent). The places that clear
    ``needs_review`` or delete APs call it. Returns whether it closed the
    alert. Never raises but ``CancelledError``."""
    try:
        if await db.resolve_geo_ap_alert(site_id):
            return True
        alert = await db.get_geo_ap_alert(site_id)
        if alert is None:
            return False
        pending = await db.list_pending_geo_aps(per_site=_ALERT_NAMES, site_id=site_id, new_only=True)
        if pending["sites"]:
            site = pending["sites"][0]
            message = new_aps_message(site, await load_base_url())
            if (int(site["count"]), message) != (int(alert["ap_count"]), alert["message"]):
                await db.update_geo_ap_alert(site_id, int(site["count"]), message)
        return False
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - the change it follows is done
        LOGGER.warning("ap planner: alert of site %s not resolved: %s", site_id, type(exc).__name__)
        return False


async def unlink_network(link: dict[str, Any]) -> None:
    """Unlink a network from its site: no more Sync or auto-sync. Its floors
    and APs stay; the APs its source brought there are no longer new (unless
    another network of the source still syncs into the site), which may
    close the site's alert."""
    await db.delete_geo_ap_source(int(link["id"]))
    await db.clear_geo_ap_review_of_source(int(link["org_ref"]), int(link["site_id"]))
    await resolve_new_ap_alert(int(link["site_id"]))


def _report(progress: ProgressFn | None, phase: str, done: int, total: int) -> None:
    if progress is not None:
        progress({"phase": phase, "done": done, "total": total})


async def _site_for(name: str, site_id: int | None, user: str) -> dict[str, Any]:
    if site_id is not None:
        chosen = await db.get_geo_site(site_id)
        if not chosen:
            raise ValueError("Site not found")
        return chosen
    name = name.strip()[:200] or "Meraki network"
    existing = await db.get_geo_site_by_name(name)
    if existing:
        return existing
    try:
        return await db.create_geo_site(name=name, description="Made by the Meraki floor plan import", created_by=user)
    except ValueError:
        # Made meanwhile by another request.
        existing = await db.get_geo_site_by_name(name)
        if not existing:
            raise
        return existing


async def _new_floor(site_id: int, plan: dict[str, Any], ref: str) -> dict[str, Any]:
    """Create the floor of a floor plan, under its name, or a free variant
    of it when a floor of the site already has that name."""
    base = plan["name"]
    candidates = [base, f"{base} (Meraki)", f"{base} ({plan['id']})"]
    for name in candidates:
        try:
            return await db.create_geo_floor(
                site_id,
                name[:200],
                plan["floor_number"],
                width_m=plan["width_m"],
                height_m=plan["height_m"],
                corners=plan["corners"],
                vendor_ref=ref,
            )
        except ValueError:
            continue
    raise ValueError(f"No free floor name for floor plan '{base}' in this site")


async def _update_floor(floor: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    fields = {
        "floor_number": plan["floor_number"],
        "width_m": plan["width_m"],
        "height_m": plan["height_m"],
        "corners": plan["corners"],
    }
    if plan["name"] != floor["name"]:
        try:
            return await db.update_geo_floor(floor["id"], name=plan["name"], **fields) or floor
        except ValueError:
            pass  # the new name is taken in the site: keep the old one
    return await db.update_geo_floor(floor["id"], **fields) or floor


async def _store_image(
    floor: dict[str, Any], plan: dict[str, Any], image_source: ImageSource, warnings: list[str]
) -> bool:
    """Store the floor plan's image on the floor; whether the floor has an
    image now. A failure is a warning (an image stored before stays)."""
    try:
        got = await image_source(plan)
        if got is not None:
            await save_floor_image(floor["id"], got[0], got[1], floor.get("image_filename"))
            return True
    except floor_plans.FloorImageFetchError as exc:
        warnings.append(f"Floor '{floor['name']}': image not downloaded ({exc})")
        if exc.__cause__ is not None:
            # The transport's own words (redacted) are for the log only.
            LOGGER.warning(
                "ap planner: floor %s image not downloaded: %s", floor["id"], delivery_error_text(exc.__cause__)
            )
    except FloorImageError as exc:
        warnings.append(f"Floor '{floor['name']}': image not stored ({exc.message})")
    return bool(floor.get("image_filename"))


async def apply_network(
    org: dict[str, Any],
    network_id: str,
    data: dict[str, Any],
    *,
    site_id: int | None = None,
    fallback_floor_id: int | None = None,
    user: str = "",
    progress: ProgressFn | None = None,
    image_source: ImageSource,
    review_new: bool = False,
    refresh_images: bool = True,
) -> dict[str, Any]:
    """Write what ``floor_plans.read_network`` (or the sample) read.
    ``review_new``: an AP row this run adds is marked ``needs_review``."""
    warnings: list[str] = list(data.get("warnings") or [])
    plans = data["floor_plans"]
    refs = {plan["id"]: vendor_ref(org["id"], network_id, plan["id"]) for plan in plans}
    if site_id is None:
        # Imported before: the site its floors are in, whatever its name is now.
        for ref in refs.values():
            known = await db.get_geo_floor_by_vendor_ref(ref)
            if known:
                site_id = int(known["site_id"])
                break
    site = await _site_for(data["name"], site_id, user)
    if not plans:
        warnings.append(f"The Meraki network '{data['name']}' has no floor plans")
    floors_out: list[dict[str, Any]] = []
    floor_by_plan: dict[str, dict[str, Any]] = {}
    for i, plan in enumerate(plans):
        _report(progress, "floors", i, len(plans))
        ref = refs[plan["id"]]
        floor = await db.get_geo_floor_by_vendor_ref(ref)
        created = floor is None
        floor = await _new_floor(site["id"], plan, ref) if floor is None else await _update_floor(floor, plan)
        if refresh_images or not floor.get("image_filename"):
            image = await _store_image(floor, plan, image_source, warnings)
        else:
            image = True  # kept: not downloaded again
        floor = await db.get_geo_floor(floor["id"]) or floor
        floor_by_plan[plan["id"]] = floor
        floors_out.append({"floor_id": floor["id"], "name": floor["name"], "created": created, "image": image})
    _report(progress, "floors", len(plans), len(plans))

    site_floors = await db.list_geo_floors(site["id"])
    fallback = None
    if fallback_floor_id is not None:
        fallback = await db.get_geo_floor(fallback_floor_id)
        if not fallback:
            raise ValueError("Fallback floor not found")
    elif site_floors and any(ap["serial"] not in data["floor_of"] for ap in data["aps"]):
        # APs on no floor plan: the site's first floor (by number, then name).
        fallback = site_floors[0]
    counts = await _apply_aps(
        org,
        data,
        floor_by_plan,
        fallback,
        progress,
        warnings,
        review_new=review_new,
        site_floor_ids=[f["id"] for f in site_floors],
    )
    return {
        "site_id": site["id"],
        "site_name": site["name"],
        "floors": floors_out,
        **counts,
        "radios_read": int(data.get("radios_read") or 0),
        "warnings": warnings,
    }


async def _apply_aps(
    org: dict[str, Any],
    data: dict[str, Any],
    floor_by_plan: dict[str, dict[str, Any]],
    fallback: dict[str, Any] | None,
    progress: ProgressFn | None,
    warnings: list[str],
    *,
    review_new: bool = False,
    site_floor_ids: Iterable[int] = (),
) -> dict[str, Any]:
    aps = data["aps"]
    serials = {ap["serial"] for ap in aps}
    scope_floors = {f["id"]: f for f in floor_by_plan.values()}
    if fallback is not None:
        scope_floors.setdefault(fallback["id"], fallback)
    # An AP is found on any floor of the site: one a person moved to a
    # floor of no floor plan (locked) stays there, never added again.
    existing: dict[str, list[dict]] = {}
    for found in await db.list_geo_aps_by_serials(serials, {*scope_floors, *site_floor_ids}):
        existing.setdefault(found["serial"], []).append(found)
    # Anchor fits of floors without corners, from their locked APs.
    fits: dict[int, Similarity | None] = {}
    for floor in scope_floors.values():
        if not georeferenced(floor):
            fits[floor["id"]] = floor_fit(floor, await db.list_geo_aps(floor["id"]))
    observed_at = datetime.now(UTC).isoformat(timespec="seconds")
    placed = unplaced = kept = added = 0
    unassigned: list[str] = []
    for i, ap in enumerate(aps):
        _report(progress, "access points", i, len(aps))
        plan_id = data["floor_of"].get(ap["serial"])
        target = floor_by_plan.get(plan_id) if plan_id else fallback
        if target is None:
            unassigned.append(ap["name"])
            continue
        fields: dict[str, Any] = {
            "org_ref": org["id"],
            "model": ap["model"],
            "mac": ap["mac"],
            "lat": ap["lat"],
            "lng": ap["lng"],
        }
        if ap["serial"] in data["rf_profiles"]:
            fields["rf_profile"] = data["rf_profiles"][ap["serial"]][:200]
        rows = existing.get(ap["serial"], [])
        row: dict | None = next((r for r in rows if r["floor_id"] == target["id"]), None)
        if row is None and rows:
            row = rows[0]  # on another floor of the site: it moves here unless locked
        observed = data["radios"].get(ap["serial"])
        if observed is not None:
            if row is not None:
                unread = [mark for mark, key in floor_plans.UNREAD_KEYS.items() if ap["serial"] in data.get(key, ())]
                observed = floor_plans.keep_set_off(observed, row["observed"], unread)
            fields.update(observed=observed, observed_at=observed_at)
        if row is not None and observed is not None:
            followed = follow_observed(row["radios"], row["observed"], observed)
            if followed is not None:
                fields["radios"] = followed
        fields.update(synced_name(row, ap["name"]))
        if row is not None and row["locked"]:
            kept += 1
            await db.update_geo_ap(row["id"], **fields)
            continue
        position = placement_for(target, ap["lat"], ap["lng"], fits.get(target["id"]))
        if position["x_pct"] is None:
            unplaced += 1
        else:
            placed += 1
        if row is None:
            added += 1
            await db.create_geo_ap(
                target["id"],
                serial=ap["serial"],
                radios=sanitize_radios(observed),
                needs_review=review_new,
                **fields,
                **position,
            )
        else:
            if row["floor_id"] != target["id"]:
                fields["floor_id"] = target["id"]
            await db.update_geo_ap(row["id"], **fields, **position)
    _report(progress, "access points", len(aps), len(aps))
    for floor in floor_by_plan.values():
        for stale in await db.list_geo_aps(floor["id"]):
            # Only APs an import brought: a planned AP has no source.
            if stale.get("org_ref") == org["id"] and stale.get("serial") and stale["serial"] not in serials:
                warnings.append(
                    f"AP '{stale['name'] or stale['serial']}' ({stale['serial']}) is no longer on this Meraki network; "
                    f"it stays on floor '{floor['name']}'"
                )
    return {
        "aps_placed": placed,
        "aps_unplaced": unplaced,
        "aps_kept": kept,
        "aps_added": added,
        "aps_unassigned": unassigned,
    }


# ── Auto-sync after a collection ──────────────────────────────────────────────


def start_auto_sync(org: dict[str, Any]) -> None:
    """The hook after a stored collection of a Meraki source: run
    ``auto_sync_source`` as a supervised task. Returns at once and never
    raises, so the collection is neither delayed nor failed by it."""
    try:
        supervise_task(asyncio.create_task(auto_sync_source(int(org["id"]))), "ap-planner-auto-sync")
    except Exception as exc:  # noqa: BLE001 - the collection must not depend on it
        LOGGER.warning("ap planner: auto-sync of source %s not started: %s", org.get("id"), type(exc).__name__)


async def auto_sync_source(org_ref: int) -> dict[str, int]:
    """One auto-sync pass of a source (see the module docstring): import
    again each of its networks with ``auto_sync`` on. Returns the counts
    ``networks``, ``synced``, ``failed`` and ``skipped`` (an import of the
    source was running). Never raises but ``CancelledError``."""
    counts = {"networks": 0, "synced": 0, "failed": 0, "skipped": 0}
    try:
        # One query for a source with no network set to auto-sync.
        links = await db.list_geo_ap_sources(org_ref=org_ref, auto_sync=True)
        org = await db.get_meraki_org(org_ref) if links else None
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - a pass never raises
        LOGGER.warning("ap planner: auto-sync of source %s: %s", org_ref, type(exc).__name__)
        return counts
    if not org or not links:
        return counts
    # Check-then-set with no await in between: atomic under asyncio.
    if org_ref in RUNNING_IMPORTS:
        counts["skipped"] = len(links)
        LOGGER.info("ap planner: auto-sync of source %s skipped: an import is running", org_ref)
        return counts
    RUNNING_IMPORTS[org_ref] = AUTO_SYNC_USER
    try:
        for link in links:
            counts["networks"] += 1
            network = link["network_id"]
            try:
                result = await import_meraki_network(
                    org,
                    network,
                    site_id=int(link["site_id"]),
                    fallback_floor_id=link.get("fallback_floor_id"),
                    read_radios=bool(link["read_radios"]),
                    auto_sync=True,
                    refresh_images=False,
                    per_ap_radio_fallback=False,
                    user=AUTO_SYNC_USER,
                )
            except ImportFailedError as exc:
                counts["failed"] += 1
                LOGGER.warning(
                    "ap planner: auto-sync of network %s of source %s failed: %s",
                    network,
                    org_ref,
                    redact_value(exc.message),
                )
                detail = f"Auto-sync of Meraki network {network} of org_ref={org_ref} failed: {exc.message}"
            else:
                counts["synced"] += 1
                if not result.get("aps_added"):
                    # Nothing new: the outcome is on the link row; the audit
                    # log keeps to the passes that added an AP or failed
                    # (a pass runs after every collection, per network).
                    continue
                detail = (
                    f"Auto-synced Meraki network {network} of org_ref={org_ref} into site id={result['site_id']}: "
                    f"{outcome_summary(result)}"
                )
            await _audit("geolocation", "geo_meraki_auto_sync", user=AUTO_SYNC_USER, detail=detail)
    finally:
        RUNNING_IMPORTS.pop(org_ref, None)
    return counts
