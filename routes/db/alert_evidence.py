"""Merge the evidence two deliveries of one alert carry.

A vendor alert reaches Plexus more than once (a poll and a webhook, a retry,
a later poll). Each delivery has a ``detail`` of what it knew; this module
combines the details of one *occurrence* so complementary evidence from both
survives, whichever came first:

  - a key an update leaves out, or leaves empty (``None``, ``""``, ``[]``,
    ``{}``), keeps the stored value;
  - objects merge key by key; lists merge as a set (affected resources are
    matched by serial, MAC, id or name, and merged when they match), so a
    retry changes nothing and a distinct resource is added;
  - a size or truncation marker never replaces real evidence, and real
    evidence replaces a stored marker (old rows hold markers);
  - a ``*_count`` is the larger of the two; any other value is the newest
    non-empty one (or the stored one with ``prefer_old``, for a closing event).

A new occurrence (a reopened row) starts from its own detail and never calls
this, so evidence is not carried across occurrences.

Pure: no I/O, so it is tested without a database.
"""

from __future__ import annotations

import json
from typing import Any

__all__ = ["MARKER_KEYS", "merge_detail", "parse_detail"]

# Shared with the readers of a stored detail (the Meraki incident view).
MARKER_KEYS = frozenset({"truncated", "size", "truncated_items", "truncated_keys", "truncated_ids"})
_IDENTITY_KEYS = ("serial", "deviceSerial", "mac", "deviceMac", "id", "deviceId", "name", "deviceName")
# Bounds so repeated merges never grow a row without limit.
_MAX_ITEMS = 25
_MAX_KEYS = 60
# Identities of cut items remembered so a retry naming one is not counted again.
_MAX_CUT_IDS = 100
_MAX_CHARS = 16000


def parse_detail(raw: Any) -> dict[str, Any]:
    """A stored ``detail_json`` as a dict; anything else (NULL, empty text,
    damaged JSON, a JSON list or number) is an empty detail."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) and raw else {}
    except TypeError, ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, tuple, dict)) and not value)


def _marker(value: Any) -> bool:
    """A size or truncation marker (an object with only marker keys)."""
    return isinstance(value, dict) and bool(value) and set(value) <= MARKER_KEYS


def _identity(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for key in _IDENTITY_KEYS:
        value = item.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return f"{key.removeprefix('device').lower() or key}:{str(value).strip().lower()}"
    return None


def _canon(item: Any) -> str:
    return json.dumps(item, sort_keys=True, default=str)


def _merge_lists(old: list, new: list, prefer_old: bool) -> list:
    out: list[Any] = []
    index: dict[str, int] = {}
    markers: list[Any] = []
    for item in [*old, *new]:
        if _marker(item):
            markers.append(item)
            continue
        ident = _identity(item) or _canon(item)
        if ident in index:
            out[index[ident]] = _merge(out[index[ident]], item, prefer_old)
        else:
            index[ident] = len(out)
            out.append(item)
    cut = max(
        (int(m.get("truncated_items") or 0) for m in markers if isinstance(m.get("truncated_items"), int)),
        default=0,
    )
    cut_ids: list[str] = []
    for m in markers:
        ids = m.get("truncated_ids")
        for cid in ids if isinstance(ids, list) else []:
            if isinstance(cid, str) and cid not in cut_ids:
                cut_ids.append(cid)
    # An item cut by an earlier delivery was already counted: a retry naming it
    # is not a new cut.
    known = set(cut_ids)
    keys = list(index)
    kept = [i for i, k in enumerate(keys) if k[:80] not in known or i < _MAX_ITEMS]
    out = [out[i] for i in kept]
    keys = [keys[i] for i in kept]
    if len(out) > _MAX_ITEMS:
        for k in keys[_MAX_ITEMS:]:
            if k[:80] not in known:
                cut += 1
                cut_ids.append(k[:80])
                known.add(k[:80])
        out = out[:_MAX_ITEMS]
    if not cut:
        return out
    marker: dict[str, Any] = {"truncated_items": cut}
    if cut_ids:
        marker["truncated_ids"] = cut_ids[-_MAX_CUT_IDS:]
    return [*out, marker]


def _merge_dicts(old: dict, new: dict, prefer_old: bool) -> dict:
    out = dict(old)
    for key, value in new.items():
        if key in out:
            out[key] = _merge(out[key], value, prefer_old, key=str(key))
        elif not _empty(value) and len(out) < _MAX_KEYS:
            out[key] = value
    return out


def _merge(old: Any, new: Any, prefer_old: bool, key: str = "") -> Any:
    if _empty(new) or _marker(new) and not _empty(old):
        return old
    if _empty(old) or _marker(old):
        return new
    if isinstance(old, dict) and isinstance(new, dict):
        return _merge_dicts(old, new, prefer_old)
    if isinstance(old, list) and isinstance(new, list):
        return _merge_lists(old, new, prefer_old)
    if isinstance(old, (int, float)) and isinstance(new, (int, float)) and not isinstance(old, bool):
        if key.endswith("count") or key.endswith("_count"):
            return max(old, new)
    return old if prefer_old else new


def merge_detail(stored: Any, incoming: Any, *, prefer_old: bool = False) -> dict[str, Any]:
    """``stored`` (a dict, or its JSON text) combined with ``incoming``.

    The result is a new dict; neither argument is changed. Merging the same
    ``incoming`` again changes nothing. A result that outgrows the bound
    trims the largest entry from the inside (its last list items, then its
    largest nested part) and only drops a whole entry once nothing inside it
    can go, naming each dropped entry under ``truncated``."""
    merged = _merge_dicts(parse_detail(stored), parse_detail(incoming), prefer_old)
    dropped: list[str] = []
    while merged and len(_canon({**merged, "truncated": dropped})) > _MAX_CHARS:
        biggest = max(merged, key=lambda k: len(_canon(merged[k])))
        shrunk = _shrink(merged[biggest], str(biggest), dropped)
        if shrunk is None:
            del merged[biggest]
            dropped.append(str(biggest))
        else:
            merged[biggest] = shrunk
    return {**merged, "truncated": dropped} if dropped else merged


def _shrink(value: Any, path: str, dropped: list[str]) -> Any:
    """``value`` made a little smaller, keeping its richest parts; ``None`` when
    nothing inside it can go and the whole entry must be dropped."""
    if isinstance(value, list):
        items = [i for i in value if not _marker(i)]
        marker = next((m for m in value if _marker(m)), {})
        if not items:
            return None
        if len(items) == 1:
            inner = _shrink(items[0], path, dropped)
            return None if inner is None else [inner, *([marker] if marker else [])]
        cut = items.pop()
        cid = (_identity(cut) or _canon(cut))[:80]
        ids = [c for c in marker.get("truncated_ids") or [] if isinstance(c, str)]
        count = marker.get("truncated_items") if isinstance(marker.get("truncated_items"), int) else 0
        if cid not in ids:  # a retry naming an already cut item is not a new cut
            ids.append(cid)
            count += 1
        return [*items, {"truncated_items": count, "truncated_ids": ids[-_MAX_CUT_IDS:]}]
    if isinstance(value, dict):
        keys = [k for k in value if not _marker(value[k])] or list(value)
        if not keys:
            return None
        biggest = max(keys, key=lambda k: len(_canon(value[k])))
        inner = _shrink(value[biggest], f"{path}.{biggest}", dropped)
        out = dict(value)
        if inner is None:
            if len(out) <= 1:
                return None
            del out[biggest]
            dropped.append(f"{path}.{biggest}")
        else:
            out[biggest] = inner
        return out
    return None
