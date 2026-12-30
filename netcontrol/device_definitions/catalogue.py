"""Combine saved definitions with the current release, without rewriting either."""

import asyncio
from dataclasses import dataclass, replace
from functools import lru_cache

import routes.database as db

from netcontrol import device_definitions as dd
from netcontrol.payload_cache import PayloadCache

MAX_CUSTOM = 200
_CACHE: PayloadCache[dd.Loaded] = PayloadCache("device-definitions", ttl=300, max_entries=1)


@dataclass(frozen=True)
class Catalogue:
    active: dd.Loaded
    custom: dict[str, dd.Definition]
    errors: dict[str, str]


@lru_cache(maxsize=MAX_CUSTOM)
def _parse_saved(key: str, body: str) -> dd.Definition:
    return replace(dd.parse_definition(body, expected_key=key), custom=True)


def combine(rows: list[dict]) -> Catalogue:
    """A matching key replaces the whole file. Other keys supersede only
    the exact types they cover, leaving the remaining aliases in use."""
    shipped = dd.builtins()
    custom: dict[str, dd.Definition] = {}
    errors: dict[str, str] = {}
    enabled = []
    for index, row in enumerate(rows):
        key = row["def_key"]
        if index >= min(MAX_CUSTOM, dd.MAX_DEFINITIONS - len(shipped.definitions)):
            errors[key] = "Too many definitions"
            continue
        try:
            definition = _parse_saved(key, row["body"])
        except dd.DefinitionError as exc:
            errors[key] = str(exc.problems[0])
            continue
        except Exception as exc:
            errors[key] = f"Could not load definition ({type(exc).__name__})"
            continue
        custom[key] = definition
        if row["enabled"]:
            enabled.append(definition)
    own = dd.build(enabled)
    errors.update({p.name: str(p.problems[0]) for p in own.problems})
    replaced = {d.key for d in own.definitions}
    remaining = tuple(d for d in shipped.definitions if d.key not in replaced)
    by_type = {t: d for d in remaining for t in d.device_types}
    by_type.update(own.by_type)
    active = dd.Loaded(own.definitions + remaining, shipped.problems + own.problems, by_type)
    return Catalogue(active, custom, errors)


async def _load() -> dd.Loaded:
    catalogue = await asyncio.to_thread(combine, await db.get_device_definitions())
    for key, error in catalogue.errors.items():
        dd.LOGGER.warning("Skipping saved definition %s: %s", key, dd.redact_value(error))
    return catalogue.active


async def refresh(*, force: bool = False) -> None:
    """On failure keep the last good snapshot. Do not install a stale read
    that overlapped a save in this process."""
    if force:
        _CACHE.clear()
    if _CACHE.peek("active") is not None:
        return
    try:
        active = await _CACHE.get_or_build("active", _load)
        if _CACHE.peek("active") is active:
            dd.set_central(active)
    except Exception as exc:
        dd.LOGGER.error("Could not refresh saved definitions: %s", type(exc).__name__)
        if dd._CENTRAL is None:
            dd.set_central(await asyncio.to_thread(dd.builtins))


def stop() -> None:
    _CACHE.clear()
    dd.set_central(None)
