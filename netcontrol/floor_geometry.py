"""Floor plan geometry: where a GPS position lies on a floor plan image.

Vendor neutral pure functions (no I/O), used by the AP planner
(``netcontrol/ap_planner.py``). Positions on an image are fractions
``(x_pct, y_pct)`` from 0 to 1 across and down, as floor plan pins are
stored (``geo_placements``, ``geo_ap_placements``).

- ``latlng_to_pct``: a floor whose four corners are georeferenced (a Meraki
  floor plan carries them): the point in local equirectangular meters
  around the top left corner, solved as ``p = a*u + b*v`` with ``u`` the top
  edge and ``v`` the left edge. Rotated and skewed floors work; the bottom
  right corner is not needed.
- ``fit_similarity`` and ``apply_similarity``: a floor with no corners but
  two or more anchors (APs a person placed by hand that also carry a GPS
  position): a least-squares 2D similarity (Helmert) transform, rotation,
  one scale and translation, from local meters to image pixels. Pixels use
  the image's own width and height so the scale is the same across and
  down.

A point up to ``CLAMP_MARGIN`` outside the image is clamped onto its edge
(GPS positions of APs on an outer wall scatter a little); further out it
is no position (``None``).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# Mean Earth radius (IUGG), meters.
EARTH_RADIUS_M = 6_371_008.8
# How far outside [0, 1] a point is still clamped onto the image.
CLAMP_MARGIN = 0.05
CORNER_KEYS = ("top_left", "top_right", "bottom_left", "bottom_right")
# Two anchors closer than this (meters, or pixels on the image) give no fit.
_MIN_SPREAD = 0.5


def _finite(value: Any) -> float | None:
    """A finite float from a number or a numeric string, else ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def valid_latlng(lat: Any, lng: Any) -> tuple[float, float] | None:
    """``(lat, lng)`` as floats when both are finite and in range (0, 0 is
    taken as no position: an unplaced device often reports it)."""
    la, lo = _finite(lat), _finite(lng)
    if la is None or lo is None or not -90.0 <= la <= 90.0 or not -180.0 <= lo <= 180.0:
        return None
    if la == 0.0 and lo == 0.0:
        return None
    return la, lo


def parse_corners(value: Any) -> dict[str, dict[str, float]] | None:
    """The four corners ``{top_left, top_right, bottom_left, bottom_right}``
    each ``{lat, lng}``, from a dict or its JSON text; ``None`` when any is
    missing or not a valid position."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, Mapping):
        return None
    out: dict[str, dict[str, float]] = {}
    for key in CORNER_KEYS:
        corner = value.get(key)
        point = valid_latlng(corner.get("lat"), corner.get("lng")) if isinstance(corner, Mapping) else None
        if point is None:
            return None
        out[key] = {"lat": point[0], "lng": point[1]}
    return out


def _local_m(lat: float, lng: float, lat0: float, lng0: float) -> tuple[float, float]:
    """East and north meters of ``(lat, lng)`` from ``(lat0, lng0)``
    (equirectangular: exact enough over a building)."""
    dlng = (lng - lng0 + 180.0) % 360.0 - 180.0
    east = math.radians(dlng) * EARTH_RADIUS_M * math.cos(math.radians(lat0))
    north = math.radians(lat - lat0) * EARTH_RADIUS_M
    return east, north


def _clamp(a: float, b: float) -> tuple[float, float] | None:
    low, high = -CLAMP_MARGIN, 1.0 + CLAMP_MARGIN
    if not (low <= a <= high and low <= b <= high):
        return None
    return min(max(a, 0.0), 1.0), min(max(b, 0.0), 1.0)


def latlng_to_pct(lat: Any, lng: Any, corners: Any) -> tuple[float, float] | None:
    """``(x_pct, y_pct)`` of a GPS position on a floor with georeferenced
    ``corners`` (``parse_corners`` input); ``None`` when the position or the
    corners are not valid, the corners are degenerate, or the point lies
    more than ``CLAMP_MARGIN`` outside the floor."""
    point = valid_latlng(lat, lng)
    c = parse_corners(corners)
    if point is None or c is None:
        return None
    lat0, lng0 = c["top_left"]["lat"], c["top_left"]["lng"]
    ux, uy = _local_m(c["top_right"]["lat"], c["top_right"]["lng"], lat0, lng0)
    vx, vy = _local_m(c["bottom_left"]["lat"], c["bottom_left"]["lng"], lat0, lng0)
    px, py = _local_m(point[0], point[1], lat0, lng0)
    det = ux * vy - uy * vx
    # The two edges must span an area (in square meters).
    if abs(det) < _MIN_SPREAD:
        return None
    a = (px * vy - py * vx) / det
    b = (ux * py - uy * px) / det
    return _clamp(a, b)


def pct_to_latlng(x_pct: float, y_pct: float, corners: Any) -> tuple[float, float] | None:
    """The inverse of ``latlng_to_pct`` (no clamping): the GPS position of a
    point of the image. For invented sample data and tests."""
    c = parse_corners(corners)
    if c is None:
        return None
    lat0, lng0 = c["top_left"]["lat"], c["top_left"]["lng"]
    ux, uy = _local_m(c["top_right"]["lat"], c["top_right"]["lng"], lat0, lng0)
    vx, vy = _local_m(c["bottom_left"]["lat"], c["bottom_left"]["lng"], lat0, lng0)
    east = x_pct * ux + y_pct * vx
    north = x_pct * uy + y_pct * vy
    lat = lat0 + math.degrees(north / EARTH_RADIUS_M)
    lng = lng0 + math.degrees(east / (EARTH_RADIUS_M * math.cos(math.radians(lat0))))
    return lat, lng


@dataclass(frozen=True)
class Similarity:
    """A fitted transform from local meters around ``(lat0, lng0)`` to
    image pixels with y up: ``X = a*e - b*n + tx``, ``Y = b*e + a*n + ty``
    (pixel y down is ``-Y``)."""

    lat0: float
    lng0: float
    a: float
    b: float
    tx: float
    ty: float
    width: float
    height: float
    anchors: int

    @property
    def meters_per_pixel(self) -> float:
        return 1.0 / math.hypot(self.a, self.b)


def fit_similarity(
    anchors: Iterable[tuple[float, float, float, float]], width: float, height: float
) -> Similarity | None:
    """Least-squares similarity fit from anchors ``(lat, lng, x_pct,
    y_pct)`` on an image of ``width`` x ``height`` pixels. ``None`` with
    fewer than two valid anchors, a non-positive image size, or anchors
    that do not spread (all at one GPS position or one image point)."""
    w, h = _finite(width), _finite(height)
    if w is None or h is None or w <= 0 or h <= 0:
        return None
    points: list[tuple[float, float, float, float]] = []
    for lat, lng, x_pct, y_pct in anchors:
        position = valid_latlng(lat, lng)
        x, y = _finite(x_pct), _finite(y_pct)
        if position is None or x is None or y is None:
            continue
        points.append((position[0], position[1], x * w, -y * h))
    if len(points) < 2:
        return None
    lat0 = sum(p[0] for p in points) / len(points)
    lng0 = sum(p[1] for p in points) / len(points)
    local = [(*_local_m(p[0], p[1], lat0, lng0), p[2], p[3]) for p in points]
    me = sum(p[0] for p in local) / len(local)
    mn = sum(p[1] for p in local) / len(local)
    mx = sum(p[2] for p in local) / len(local)
    my = sum(p[3] for p in local) / len(local)
    spread = sum((e - me) ** 2 + (n - mn) ** 2 for e, n, _x, _y in local)
    image_spread = sum((x - mx) ** 2 + (y - my) ** 2 for _e, _n, x, y in local)
    if spread < _MIN_SPREAD**2 or image_spread < _MIN_SPREAD**2:
        return None
    a = sum((e - me) * (x - mx) + (n - mn) * (y - my) for e, n, x, y in local) / spread
    b = sum((e - me) * (y - my) - (n - mn) * (x - mx) for e, n, x, y in local) / spread
    if math.hypot(a, b) < 1e-9:
        return None
    tx = mx - a * me + b * mn
    ty = my - b * me - a * mn
    return Similarity(lat0, lng0, a, b, tx, ty, w, h, len(points))


def apply_similarity(fit: Similarity, lat: Any, lng: Any) -> tuple[float, float] | None:
    """``(x_pct, y_pct)`` of a GPS position through a fitted transform;
    ``None`` for an invalid position or one more than ``CLAMP_MARGIN``
    outside the image."""
    point = valid_latlng(lat, lng)
    if point is None:
        return None
    e, n = _local_m(point[0], point[1], fit.lat0, fit.lng0)
    x = fit.a * e - fit.b * n + fit.tx
    y = fit.b * e + fit.a * n + fit.ty
    return _clamp(x / fit.width, -y / fit.height)
