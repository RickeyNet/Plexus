"""Availability tracking of topology (API-collected) entities.

Star re-exported by routes/database.py so the ``routes.database`` facade
keeps its full public surface.

Tables (migration 0075): ``topology_entity_state`` (the current state of
every device, site, uplink, tunnel, VPN connection, circuit, peering, HA
link and cloud managed service an integration's collection reported) and
``topology_availability_transitions`` (every state change). Migration 0084:
``topology_mutes`` (an entity or a whole site an operator muted; matched to
the state rows by ``TopologyMuteIndex``, as are the rules that mark entities
as not monitored: ``routes.db.topology_rules``).

Collections are sparse (an hourly cloud discovery, an on-demand Meraki build),
so uptime is time-weighted from the transitions, never counted per sample.
Time in ``unknown`` (not collected, pending, not in the last collection) is
left out of the uptime ratio; ``degraded`` counts as available.

Migration 0091: ``topology_entity_metrics`` and
``topology_entity_metric_daily`` (the latency / jitter / loss a vendor
reports for an entity, raw and per day) and ``topology_sla_target_status``
with its history (SLA targets of topology entities).

Timestamps are UTC ``YYYY-MM-DD HH:MM:SS`` text.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Collection, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from netcontrol.alert_rule_conditions import HoldState
from netcontrol.integrations.availability import METRIC_KEYS

import routes.database as _dbcore
from routes.database import rows_to_list
from routes.db.host_dependencies import parse_behind
from routes.db.inventory import group_ids_condition
from routes.db.like import like_prefix, search_clause
from routes.db.meraki import MerakiOrgChanged, _lock_org
from routes.db.metrics import time_weighted_uptime
from routes.db.monitoring import _OPEN_OR_HELD_SQL, record_target_statuses
from routes.db.site_wan_links import delete_orphaned_site_wan_links
from routes.db.topology_rules import list_topology_monitoring_rules, topology_rule_matches

__all__ = [
    "search_topology_entities",
    "MUTE_SCOPES",
    "TopologyMuteIndex",
    "apply_topology_entity_states",
    "count_topology_entity_states",
    "create_topology_mute",
    "create_topology_mutes",
    "delete_topology_mute",
    "delete_topology_mutes",
    "get_topology_mute",
    "list_topology_entity_states",
    "list_topology_mutes",
    "load_topology_mute_index",
    "remove_topology_entities",
    "delete_topology_site_mutes_except",
    "get_topology_availability_summary",
    "get_topology_outages",
    "get_topology_transitions",
    "purge_topology_availability",
    "topology_uptime",
    "TOPOLOGY_SLA_STATUS_COLUMNS",
    "record_topology_entity_metrics",
    "latest_topology_entity_metric_times",
    "list_topology_entity_quality_samples",
    "get_topology_entity_metric_values",
    "get_topology_entity_metric_history",
    "purge_topology_entity_metrics",
    "record_topology_entity_values",
    "topology_rule_holds",
    "get_topology_entity_value_history",
    "list_topology_entities_with_values",
    "latest_topology_entity_values",
    "record_topology_sla_target_statuses",
    "get_topology_sla_compliance",
    "get_topology_sla_compliance_history",
]

_FMT = "%Y-%m-%d %H:%M:%S"
# Alert severity of a state: an alert is raised when an entity gets worse
# than the alert already open for it.
_ALERT_RANK = {"degraded": 1, "down": 2}
_STATE_FIELDS = ("name", "site", "model", "host_id", "raw_status")
_STATES = ("up", "degraded", "down", "unknown")


def _now() -> str:
    return datetime.now(UTC).strftime(_FMT)


def _parse(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    try:
        return datetime.strptime(str(stamp)[:19].replace("T", " "), _FMT)
    except ValueError:
        return None


def _fmt(moment: datetime) -> str:
    return moment.strftime(_FMT)


def _filters(
    alias: str,
    provider: str | None,
    org_ref: int | None,
    entity_type: str | None,
    entity_id: str | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("provider", provider),
        ("org_ref", org_ref),
        ("entity_type", entity_type),
        ("entity_id", entity_id),
    ):
        if value is not None and value != "":
            clauses.append(f"{alias}.{column} = ?")
            params.append(value)
    return clauses, params


def _key(row: dict) -> tuple[str, int, str, str]:
    return (str(row["provider"]), int(row["org_ref"]), str(row["entity_type"]), str(row["entity_id"]))


def _state_row(row: dict) -> dict:
    item = dict(row)
    try:
        item["meta"] = json.loads(item.pop("meta_json", None) or "{}")
    except TypeError, ValueError:
        item["meta"] = {}
    item["missing"] = bool(item.get("missing"))
    return item


# ── Mutes ────────────────────────────────────────────────────────────────────

MUTE_SCOPES = ("entity", "site")
# Edge entities, and services and certificates that belong to a device (an
# OPNsense firewall's): muting the device at either end (meta ``a`` / ``b``)
# mutes them, as removing that device removes them.
_EDGE_TYPES = ("uplink", "tunnel", "link", "service", "certificate", "peering")
# What an entity of the availability summary carries of the mute covering it,
# besides ``through_device`` and ``device_name`` (see ``_entity_mute``).
_ENTITY_MUTE_FIELDS = ("id", "scope", "site", "reason", "created_by", "created_at")
_MUTE_COLUMNS = "id, provider, org_ref, scope, entity_type, entity_id, site, reason, created_by, created_at"


def _behind(text: Any) -> dict | None:
    """What a state row's ``behind_json`` says the entity is down behind
    (``keys``, ``names``, ``hosts``: see ``routes.db.host_dependencies``),
    or ``None`` when nothing (or not readable)."""
    value = parse_behind(text)
    if not (value.get("keys") or value.get("hosts")):
        return None
    return {k: list(value.get(k) or []) for k in ("keys", "names", "hosts")}


def _mute_row(row: dict) -> dict:
    item = {k: row.get(k) for k in _MUTE_COLUMNS.split(", ")}
    item["id"], item["org_ref"] = int(item["id"]), int(item["org_ref"])
    return item


def _meta(entity: dict) -> dict:
    """The meta of an entity dict or of a state row read with ``meta_json``."""
    meta = entity.get("meta")
    if isinstance(meta, dict):
        return meta
    return _state_row({"meta_json": entity.get("meta_json")})["meta"]


async def create_topology_mute(
    provider: str,
    org_ref: int,
    scope: str,
    *,
    entity_type: str = "",
    entity_id: str = "",
    site: str = "",
    reason: str,
    created_by: str,
) -> dict:
    """Mute one entity (``entity`` scope) or every entity at one site
    (``site`` scope) of one source. A mute of the same target already there
    keeps its id and ``created_at`` and takes the new reason and author."""
    target = {
        "provider": provider,
        "org_ref": org_ref,
        "scope": scope,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "site": site,
    }
    (mute,) = await create_topology_mutes([target], reason=reason, created_by=created_by)
    return mute


def _mute_key(target: dict) -> tuple[str, int, str, str, str, str]:
    """The unique key of a mute of ``target``: the fields of the other
    scope are blank (an entity mute has no site, a site mute no entity)."""
    scope = str(target.get("scope") or "")
    if scope not in MUTE_SCOPES:
        raise ValueError(f"scope must be one of {MUTE_SCOPES}")
    entity_type, entity_id, site = (str(target.get(k) or "") for k in ("entity_type", "entity_id", "site"))
    if scope == "entity":
        site = ""
    else:
        entity_type = entity_id = ""
    return (str(target["provider"]), int(target["org_ref"]), scope, entity_type, entity_id, site)


async def create_topology_mutes(
    targets: Iterable[dict], *, reason: str, created_by: str, keep_existing: bool = False
) -> list[dict]:
    """Mute several targets, each as ``create_topology_mute`` mutes one, in
    one transaction: all are stored or none. A target is a dict with
    ``provider``, ``org_ref``, ``scope`` and, for ``entity``,
    ``entity_type`` and ``entity_id``, or for ``site``, ``site``. A target
    given twice is stored once. Returns the mutes in the order of their
    first target. With ``keep_existing`` a mute already there is left as it
    is (id, reason, author and time), so a repeated request changes nothing;
    each returned mute then carries ``created``, False for one skipped."""
    keys = list(dict.fromkeys(_mute_key(t) for t in targets))
    if not keys:
        return []
    now = _now()
    stored: dict[tuple[str, int, str, str, str, str], dict] = {}
    created: set[tuple[str, int, str, str, str, str]] = set()
    on_conflict = (
        "DO NOTHING"
        if keep_existing
        else "DO UPDATE SET reason = excluded.reason, created_by = excluded.created_by"
    )
    db = await _dbcore.get_db()
    try:
        try:
            async with db.atomic():
                insert_sql = f"""INSERT INTO topology_mutes
                       (provider, org_ref, scope, entity_type, entity_id, site, reason, created_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (provider, org_ref, scope, entity_type, entity_id, site)
                       {on_conflict}"""  # nosec B608 - a fixed clause chosen above
                if keep_existing:
                    # The insert itself says what it stored: DO NOTHING returns
                    # no row for a mute already there, so two requests racing
                    # for one mute cannot both count it as created.
                    for key in keys:
                        cursor = await db.execute(
                            insert_sql + " RETURNING id", (*key, str(reason), str(created_by), now)
                        )
                        if await cursor.fetchone() is not None:
                            created.add(key)
                else:
                    await db.executemany(
                        insert_sql, [(*key, str(reason), str(created_by), now) for key in keys]
                    )
                # Read back in the same transaction: one query per source.
                for provider, org_ref in dict.fromkeys(key[:2] for key in keys):
                    cursor = await db.execute(
                        f"SELECT {_MUTE_COLUMNS} FROM topology_mutes WHERE provider = ? AND org_ref = ?",
                        (provider, org_ref),
                    )
                    for row in rows_to_list(await cursor.fetchall()):
                        scope, entity_type, entity_id, site = (
                            str(row[k]) for k in ("scope", "entity_type", "entity_id", "site")
                        )
                        stored[(provider, org_ref, scope, entity_type, entity_id, site)] = _mute_row(row)
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
    finally:
        await db.close()
    if keep_existing:
        return [{**stored[key], "created": key in created} for key in keys]
    return [stored[key] for key in keys]


async def list_topology_mutes(
    provider: str | None = None, org_ref: int | None = None, *, ids: Iterable[int] | None = None
) -> list[dict]:
    """The mutes, of one source or provider when given, oldest first.
    ``ids`` keeps the mutes with those ids (an id that is gone is left
    out)."""
    clauses, params = _filters("m", provider, org_ref, None)
    if ids is not None:
        wanted = list(dict.fromkeys(int(i) for i in ids))
        if not wanted:
            return []
        clauses.append(f"m.id IN ({', '.join('?' for _ in wanted)})")  # nosec B608 - placeholders only
        params.extend(wanted)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT {_MUTE_COLUMNS} FROM topology_mutes m {where} ORDER BY m.id",
            tuple(params),
        )
        return [_mute_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def get_topology_mute(mute_id: int) -> dict | None:
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(f"SELECT {_MUTE_COLUMNS} FROM topology_mutes WHERE id = ?", (int(mute_id),))
        rows = rows_to_list(await cursor.fetchall())
        return _mute_row(rows[0]) if rows else None
    finally:
        await db.close()


async def delete_topology_mute(mute_id: int) -> bool:
    return bool(await delete_topology_mutes([mute_id]))


async def delete_topology_mutes(mute_ids: Iterable[int]) -> list[int]:
    """Delete several mutes in one statement. Returns the ids deleted, in
    the order given; an id that is already gone is skipped."""
    wanted = list(dict.fromkeys(int(i) for i in mute_ids))
    if not wanted:
        return []
    marks = ", ".join("?" for _ in wanted)
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            f"DELETE FROM topology_mutes WHERE id IN ({marks}) RETURNING id",  # nosec B608 - placeholders only
            tuple(wanted),
        )
        deleted = {int(r["id"]) for r in rows_to_list(await cursor.fetchall())}
        await db.commit()
    finally:
        await db.close()
    return [i for i in wanted if i in deleted]


class TopologyMuteIndex:
    """Which mute, if any, covers an entity. First hit wins:

    1. an ``entity`` mute of the entity itself;
    2. for an uplink, tunnel, link or service: an ``entity`` mute of the
       device at either end (meta ``a`` / ``b``; a service names the device
       it runs on as ``a``);
    3. a ``site`` mute of the entity's site;
    4. for an uplink, tunnel or link: a ``site`` mute of the site of the
       device at either end (a hub-to-branch tunnel is stored under the hub's
       site and is still covered by muting the branch).

    Next to the mutes it holds the not monitored rules
    (``routes.db.topology_rules``): ``match_rule`` gives the oldest rule an
    entity meets. A rule covers only what meets its own conditions, not the
    uplinks and tunnels of a device it matches. ``covered`` asks for either.

    ``states`` are ``topology_entity_state`` rows: the devices' sites are
    used for the mutes (rule 4), every row for the rules, which judge an
    entity by its stored row, at ``now``."""

    def __init__(
        self, mutes: list[dict], states: list[dict], rules: Sequence[dict] = (), now: str | None = None
    ) -> None:
        self._rules = list(rules)
        self._now = _parse(now) or datetime.now(UTC).replace(tzinfo=None)
        self._rows = {_key(s): s for s in states} if self._rules else {}
        self._site_rows = {
            (str(s["provider"]), int(s["org_ref"]), str(s.get("name") or "")): s
            for s in self._rows.values()
            if s.get("entity_type") == "site"
        }
        self._ruled: dict[tuple[str, int, str, str], dict | None] = {}
        self._entity: dict[tuple[str, int, str, str], dict] = {}
        self._site: dict[tuple[str, int, str], dict] = {}
        for mute in mutes:
            source = (str(mute["provider"]), int(mute["org_ref"]))
            if mute["scope"] == "entity":
                self._entity[(*source, str(mute["entity_type"]), str(mute["entity_id"]))] = mute
            elif mute["scope"] == "site" and mute.get("site"):
                self._site[(*source, str(mute["site"]))] = mute
        self._device_site: dict[tuple[str, int, str], str] = {
            (str(s["provider"]), int(s["org_ref"]), str(s["entity_id"])): str(s.get("site") or "")
            for s in states
            if s.get("entity_type") == "device"
        }

    def __bool__(self) -> bool:
        return bool(self._entity or self._site or self._rules)

    @property
    def has_rules(self) -> bool:
        return bool(self._rules)

    def _first_rule(self, entity: dict) -> dict | None:
        return next((r for r in self._rules if topology_rule_matches(r, entity, self._now)), None)

    def match_rule(self, entity: dict) -> dict | None:
        """The rule that marks an entity as not monitored. An entity that is
        not tracked is judged by what ``entity`` says of it."""
        if not self._rules:
            return None
        key = _key(entity)
        row = self._rows.get(key)
        if row is None and entity.get("entity_type") == "site":
            row = self._site_rows.get((key[0], key[1], str(entity.get("name") or "")))
        if row is None:
            return self._first_rule(entity)
        key = _key(row)  # a site found by its name has no id in ``entity``
        if key not in self._ruled:
            self._ruled[key] = self._first_rule(row)
        return self._ruled[key]

    def match_rule_site(self, provider: str, org_ref: int, site: str) -> dict | None:
        """The rule that marks a site, known by its name only, as not
        monitored."""
        if not site:
            return None
        return self.match_rule(
            {
                "provider": provider,
                "org_ref": org_ref,
                "entity_type": "site",
                "entity_id": "",
                "name": site,
                "site": site,
            }
        )

    def not_monitored(self) -> list[dict]:
        """The state rows a rule marks as not monitored."""
        return [row for row in self._rows.values() if self.match_rule(row)]

    def covered(self, entity: dict) -> bool:
        """Whether a mute or a rule covers an entity: it raises nothing."""
        return self.match(entity) is not None or self.match_rule(entity) is not None

    def match_site(self, provider: str, org_ref: int, site: str) -> dict | None:
        if not site:
            return None
        return self._site.get((str(provider), int(org_ref), str(site)))

    def match(self, entity: dict) -> dict | None:
        if not self:
            return None
        provider, org_ref = str(entity["provider"]), int(entity["org_ref"])
        hit = self._entity.get(_key(entity))
        if hit:
            return hit
        ends: list[str] = []
        if entity.get("entity_type") in _EDGE_TYPES:
            meta = _meta(entity)
            ends = [str(meta[end]) for end in ("a", "b") if meta.get(end)]
        for end in ends:
            hit = self._entity.get((provider, org_ref, "device", end))
            if hit:
                return hit
        hit = self.match_site(provider, org_ref, str(entity.get("site") or ""))
        if hit:
            return hit
        for end in ends:
            hit = self.match_site(provider, org_ref, self._device_site.get((provider, org_ref, end), ""))
            if hit:
                return hit
        return None


def _through_device(row: dict, mute: dict | None) -> bool:
    """Whether ``mute`` covers ``row`` as the mute of the device at one of
    its ends (rule 2 of ``TopologyMuteIndex``), not as its own or a site's."""
    return mute is not None and mute["scope"] == "entity" and _key(mute) != _key(row)


async def _muting_device_names(
    db: Any, matched: list[tuple[dict, dict | None]], host_ids: Iterable[int] | None
) -> dict[tuple[str, int, str, str], str]:
    """The names of the devices whose mute covers another row of ``matched``
    (state row, its mute), by entity key. Taken from the rows themselves
    where they hold the device, else read in one query, which keeps to
    ``host_ids`` (object scope): a device outside it stays unnamed."""
    wanted = {_key(mute) for row, mute in matched if mute and _through_device(row, mute)}
    if not wanted:
        return {}
    names = {key: str(row.get("name") or "") for row, _mute in matched if (key := _key(row)) in wanted}
    missing = wanted - names.keys()
    if missing:
        ids = sorted({key[3] for key in missing})
        clauses = ["entity_type = 'device'", f"entity_id IN ({', '.join('?' for _ in ids)})"]
        params: list[Any] = list(ids)
        scope_sql, scope_params = group_ids_condition("host_id", host_ids)
        if scope_sql:
            clauses.append(scope_sql)
            params.extend(scope_params)
        cursor = await db.execute(
            f"""SELECT provider, org_ref, entity_type, entity_id, name
                FROM topology_entity_state WHERE {" AND ".join(clauses)}""",  # nosec B608 - placeholders only
            tuple(params),
        )
        for found in rows_to_list(await cursor.fetchall()):
            if (key := _key(found)) in missing:
                names[key] = str(found.get("name") or "")
    return names


def _entity_mute(row: dict, mute: dict, device_names: dict[tuple[str, int, str, str], str]) -> dict:
    """What the summary says of the mute covering ``row``. ``through_device``
    is true when it is the mute of the device at one of the row's ends, so
    that deleting it unmutes that device and all it covers; ``device_name``
    then names the device (blank when unknown)."""
    through = _through_device(row, mute)
    return {
        **{k: mute[k] for k in _ENTITY_MUTE_FIELDS},
        "through_device": through,
        "device_name": device_names.get(_key(mute), "") if through else "",
    }


async def load_topology_mute_index(
    provider: str | None = None, org_ref: int | None = None, *, now: str | None = None
) -> TopologyMuteIndex:
    """The mutes of every source (or of one) and the not monitored rules,
    ready to match state rows (the rules as of ``now``). The states are read
    only when a site mute or a rule needs them."""
    mutes = await list_topology_mutes(provider, org_ref)
    rules = [r for r in await list_topology_monitoring_rules() if r["enabled"]]
    states: list[dict] = []
    if rules:
        states = await list_topology_entity_states(provider, org_ref)
    elif any(m["scope"] == "site" for m in mutes):
        states = await list_topology_entity_states(provider, org_ref, "device")
    return TopologyMuteIndex(mutes, states, rules, now)


# ── Recording ────────────────────────────────────────────────────────────────


async def list_topology_entity_states(
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    *,
    entity_id: str | None = None,
    states: Sequence[str] | None = None,
    worst_first: bool = False,
    limit: int | None = None,
) -> list[dict]:
    """The stored state of the tracked entities. ``entity_id`` keeps one
    entity; ``states`` keeps only the entities currently in one of those
    states; ``worst_first`` orders down, then degraded, then the rest, the
    most recent change first within each; ``limit`` caps the rows returned."""
    clauses, params = _filters("s", provider, org_ref, entity_type, entity_id)
    if states is not None:
        wanted = list(dict.fromkeys(str(state) for state in states))
        if not wanted:
            return []
        clauses.append(f"s.state IN ({', '.join('?' for _ in wanted)})")
        params.extend(wanted)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order = "s.provider, s.org_ref, s.entity_type, s.name"
    if worst_first:
        order = f"CASE s.state WHEN 'down' THEN 0 WHEN 'degraded' THEN 1 ELSE 2 END, s.state_since DESC, {order}"
    tail = ""
    if limit is not None:
        tail = " LIMIT ?"
        params.append(max(0, int(limit)))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"SELECT s.* FROM topology_entity_state s {where} ORDER BY {order}{tail}",
            tuple(params),
        )
        return [_state_row(r) for r in rows_to_list(await cursor.fetchall())]
    finally:
        await db.close()


async def search_topology_entities(search: str, *, host_ids: Iterable[int] | None = None, limit: int = 8) -> list[dict]:
    """Tracked integration entities (``topology_entity_state``) whose name,
    site, model or entity id contains ``search`` (any case), not those the
    collection no longer reports (``missing``), best match first (a name that
    starts with the text). ``host_ids`` keeps only the entities matched to
    those inventory hosts (object scope; an empty set matches nothing, as does
    an entity matched to no host; ``None``: every entity). Rows of ``id``,
    ``provider``, ``org_ref``, ``entity_type``, ``entity_id``, ``name``,
    ``site`` and ``state``."""
    text = str(search or "").strip().lower()
    if not text:
        return []
    params: list[Any] = []
    clauses = ["s.missing = 0", search_clause(("s.name", "s.site", "s.model", "s.entity_id"), text, params)]
    cond, cond_params = group_ids_condition("s.host_id", host_ids)
    if cond:
        clauses.append(cond)
        params.extend(cond_params)
    params.append(like_prefix(text))
    params.append(max(1, int(limit)))
    sql = (  # nosec B608 - fixed columns and clauses, placeholders only
        "SELECT s.id, s.provider, s.org_ref, s.entity_type, s.entity_id, s.name, s.site, s.state"
        " FROM topology_entity_state s WHERE "
        + " AND ".join(clauses)
        + " ORDER BY (LOWER(s.name) LIKE ? ESCAPE '\\') DESC, s.name, s.id LIMIT ?"
    )
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(sql, tuple(params))
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


async def count_topology_entity_states() -> list[dict]:
    """How many tracked entities of each type each source (provider and
    org_ref) has in each state, as ``[{"provider", "org_ref", "entity_type",
    "state", "count"}]`` rows."""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT provider, org_ref, entity_type, state, COUNT(*) AS count
               FROM topology_entity_state
               GROUP BY provider, org_ref, entity_type, state
               ORDER BY provider, org_ref, entity_type, state"""
        )
        return [
            {
                "provider": str(r["provider"]),
                "org_ref": int(r["org_ref"]),
                "entity_type": str(r["entity_type"]),
                "state": str(r["state"]),
                "count": int(r["count"]),
            }
            for r in rows_to_list(await cursor.fetchall())
        ]
    finally:
        await db.close()


def _down_since(row: dict | None, state: str, now: str) -> str:
    """Since when an entity now in ``state`` has been down, from its stored
    ``row``: kept through ``unknown``, ended by ``up`` or ``degraded``."""
    since = ""
    if row is not None:
        since = str(row.get("down_since") or "")
        if not since and row.get("state") == "down":
            since = str(row.get("state_since") or "")
    if state == "down":
        return since or now
    return since if state == "unknown" else ""


async def apply_topology_entity_states(
    provider: str,
    org_ref: int,
    entities: list[dict],
    *,
    org_name: str = "",
    snapshot_ref: str = "",
    now: str | None = None,
    clean_types: Collection[str] = (),
    status_read: bool = False,
    preserve_unseen: bool = False,
    access_revision: int = 0,
) -> dict[str, Any]:
    """Bring the stored state of one organization / account up to date with
    the entities of its latest collection.

    ``status_read``: the entities come from a status-only read
    (``netcontrol.routes.source_status``), not a collection. Only the state
    of entities already stored changes (state, raw status, since, alert
    state; transitions and alerts as for a collection); a new entity is not
    added, a stored one it does not report is left as it is, and nothing
    else of a row (name, site, metadata, last seen) is touched.

    ``entities`` are ``EntityState.as_dict()`` rows. A new entity is recorded
    with a transition from ``unknown`` (its baseline: it raises no alert). A
    stored entity absent from the collection is deleted, with its
    entity-scope mute and no transition, when its type is in ``clean_types``
    (the collection proves it is gone; see ``clean_entity_types``); otherwise
    it turns ``unknown`` and is flagged ``missing``. With ``preserve_unseen``
    an incomplete collection leaves unseen rows of types outside ``clean_types``
    and their last-seen times alone. Returns ``{"tracked",
    "new", "missing", "removed", "transitions", "alerts", "recoveries"}``:
    ``removed`` are the deleted state rows as they were, ``alerts`` the
    transitions that need an alert (to ``degraded`` or ``down``, worse than
    the alert already open), ``recoveries`` the transitions back to ``up`` of
    an entity with one open.
    """
    clean = frozenset(str(t) for t in clean_types)
    now = now or _now()
    db = await _dbcore.get_db()
    try:
        if provider == "cisco_aci":
            # A login edit can commit between snapshot storage and this
            # projection. Serialize with it through the commit below.
            async with db.atomic():
                org = await _lock_org(db, org_ref)
                if not org or org["provider"] != provider or org["options"].get("_access_revision", 0) != access_revision:
                    raise MerakiOrgChanged
        cursor = await db.execute(
            "SELECT * FROM topology_entity_state WHERE provider = ? AND org_ref = ?",
            (provider, org_ref),
        )
        stored = {_key(r): r for r in rows_to_list(await cursor.fetchall())}
        if provider == "cisco_aci" and any(
            max(row["last_seen"], row["state_since"]) > now for row in stored.values()
        ):
            # A newer collection (or a failure that ended known time) won
            # the source lock. Do not replay older states or score rules.
            raise MerakiOrgChanged
        inserts: list[tuple] = []
        updates: list[tuple] = []
        transitions: list[dict] = []
        alerts: list[dict] = []
        recoveries: list[dict] = []
        seen: set[tuple[str, int, str, str]] = set()
        state_updates: list[tuple] = []
        unknown_to_tracker = 0

        def transition(entity: dict, old: str, new: str, alert_state: str, *, baseline: bool) -> str:
            item = {
                "provider": provider,
                "org_ref": org_ref,
                "org_name": org_name,
                "entity_type": entity["entity_type"],
                "entity_id": entity["entity_id"],
                "name": entity.get("name") or "",
                "site": entity.get("site") or "",
                "model": entity.get("model") or "",
                "host_id": entity.get("host_id"),
                "raw_status": str(entity.get("raw_status") or ""),
                "old_state": old,
                "new_state": new,
                "transition_at": now,
                "snapshot_ref": snapshot_ref,
                "baseline": baseline,
            }
            transitions.append(item)
            rank = _ALERT_RANK.get(new, 0)
            if rank:
                if not baseline and rank > _ALERT_RANK.get(alert_state, 0):
                    alerts.append(item)
                return new if rank > _ALERT_RANK.get(alert_state, 0) else alert_state
            if new == "up":
                if alert_state:
                    recoveries.append({**item, "alert_state": alert_state})
                return ""
            return alert_state  # unknown: neither raised nor cleared

        for entity in entities:
            key = (provider, org_ref, str(entity["entity_type"]), str(entity["entity_id"]))
            if key in seen:
                continue
            seen.add(key)
            state = str(entity.get("state") or "unknown")
            meta = json.dumps(entity.get("meta") or {}, sort_keys=True, default=str)
            row = stored.get(key)
            if row is None and status_read:
                unknown_to_tracker += 1
                continue  # adding entities is the collection's job
            if row is None:
                alert_state = transition(entity, "unknown", state, "", baseline=True) if state != "unknown" else ""
                inserts.append(
                    (
                        provider,
                        org_ref,
                        org_name,
                        key[2],
                        key[3],
                        *(entity.get(f) if f == "host_id" else str(entity.get(f) or "") for f in _STATE_FIELDS),
                        state,
                        now,
                        now,
                        now,
                        alert_state,
                        meta,
                        _down_since(None, state, now),
                    )
                )
                continue
            alert_state = str(row.get("alert_state") or "")
            since = row.get("state_since") or now
            if state != row["state"]:
                alert_state = transition(entity, str(row["state"]), state, alert_state, baseline=False)
                since = now
            down_since = _down_since(row, state, now)
            if status_read:
                raw = str(entity.get("raw_status") or "")
                if state != row["state"] or raw != str(row.get("raw_status") or "") or row.get("missing"):
                    state_updates.append((raw, state, since, down_since, alert_state, row["id"]))
                continue
            updates.append(
                (
                    org_name,
                    *(entity.get(f) if f == "host_id" else str(entity.get(f) or "") for f in _STATE_FIELDS),
                    state,
                    since,
                    now,
                    alert_state,
                    meta,
                    down_since,
                    row["id"],
                )
            )

        missing: list[tuple] = []
        removed: list[dict] = []
        for key, row in stored.items():
            if key in seen or status_read:
                continue
            if row["entity_type"] in clean:
                removed.append(row)
                continue
            if preserve_unseen or row.get("missing"):
                continue
            since = row.get("state_since") or now
            alert_state = str(row.get("alert_state") or "")
            if row["state"] != "unknown":
                alert_state = transition(row, str(row["state"]), "unknown", alert_state, baseline=False)
                since = now
            missing.append((since, _down_since(row, "unknown", now), alert_state, row["id"]))

        if inserts:
            await db.executemany(
                """INSERT INTO topology_entity_state
                   (provider, org_ref, org_name, entity_type, entity_id, name, site, model, host_id,
                    raw_status, state, state_since, first_seen, last_seen, alert_state, meta_json, down_since)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                inserts,
            )
        if updates:
            await db.executemany(
                """UPDATE topology_entity_state
                   SET org_name = ?, name = ?, site = ?, model = ?, host_id = ?, raw_status = ?,
                       state = ?, state_since = ?, last_seen = ?, missing = 0, alert_state = ?, meta_json = ?,
                       down_since = ?
                   WHERE id = ?""",
                updates,
            )
        if state_updates:
            await db.executemany(
                """UPDATE topology_entity_state
                   SET raw_status = ?, state = ?, state_since = ?, down_since = ?, missing = 0, alert_state = ?
                   WHERE id = ?""",
                state_updates,
            )
        if missing:
            await db.executemany(
                """UPDATE topology_entity_state
                   SET state = 'unknown', raw_status = '', state_since = ?, down_since = ?, missing = 1,
                       alert_state = ?
                   WHERE id = ?""",
                missing,
            )
        await _delete_state_rows(db, removed)
        if provider == "bigip" and not status_read and entities:
            # An import can change visibility without a transition or a
            # new alert occurrence. Move only active alerts on this exact
            # source and entity, in the same transaction as the new match.
            await db.execute(
                f"""UPDATE monitoring_alerts AS a SET host_id = s.host_id
                    FROM topology_entity_state AS s
                    WHERE s.provider = ? AND s.org_ref = ?
                      AND a.subject_kind = 'entity'
                      AND a.subject_ref = ? || s.entity_type || ':' || s.entity_id
                      AND a.host_id IS DISTINCT FROM s.host_id
                      AND {_OPEN_OR_HELD_SQL}""",  # nosec B608 - constant alert state predicate
                (provider, org_ref, f"{provider}:{org_ref}:"),
            )
        if transitions:
            await db.executemany(
                """INSERT INTO topology_availability_transitions
                   (provider, org_ref, entity_type, entity_id, name, site, host_id,
                    old_state, new_state, transition_at, snapshot_ref)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        t["provider"],
                        t["org_ref"],
                        t["entity_type"],
                        t["entity_id"],
                        t["name"],
                        t["site"],
                        t["host_id"],
                        t["old_state"],
                        t["new_state"],
                        t["transition_at"],
                        t["snapshot_ref"],
                    )
                    for t in transitions
                ],
            )
        if provider == "cisco_aci" and not status_read:
            # Keep the source lock through both projections: a narrower
            # login must not inherit a late write of the old account's scores.
            scores = [e for e in entities if e.get("values")]
            # A missed read breaks the chart, without judging a rule or
            # adding a zero to the daily rollup.
            for key, row in stored.items():
                if key not in seen and row["entity_type"] == "health" and (metric := _meta(row).get("metric")):
                    scores.append({"entity_type": "health", "entity_id": row["entity_id"], "values": {metric: None}})
            await _insert_entity_values(db, provider, org_ref, scores, now)
        await db.commit()
    finally:
        await db.close()
    return {
        "tracked": len(seen) - unknown_to_tracker,
        "new": len(inserts),
        "missing": len(missing),
        "removed": [_state_row(r) for r in removed],
        "transitions": transitions,
        "alerts": alerts,
        "recoveries": recoveries,
    }


async def _delete_state_rows(db, rows: list[dict]) -> None:
    """Delete state rows and their entity-scope mutes (in ``db``'s
    transaction; the caller commits). Their transitions stay until the
    retention purge."""
    if not rows:
        return
    await db.executemany("DELETE FROM topology_entity_state WHERE id = ?", [(r["id"],) for r in rows])
    await db.executemany(
        """DELETE FROM topology_mutes
           WHERE scope = 'entity' AND provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?""",
        [_key(r) for r in rows],
    )


async def remove_topology_entities(provider: str, org_ref: int, device_ids: Collection[str]) -> list[dict]:
    """Delete devices the vendor no longer has (``device_ids``: their entity
    ids), the uplinks, tunnels and links ending at one of them, and their
    entity-scope mutes. Returns the deleted state rows as they were."""
    ids = {str(i) for i in device_ids if i}
    if not ids:
        return []
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT * FROM topology_entity_state WHERE provider = ? AND org_ref = ?",
            (provider, int(org_ref)),
        )
        rows = [
            r
            for r in rows_to_list(await cursor.fetchall())
            if (r["entity_type"] == "device" and str(r["entity_id"]) in ids)
            or (r["entity_type"] in _EDGE_TYPES and ids & {str(_meta(r).get(end) or "") for end in ("a", "b")})
        ]
        await _delete_state_rows(db, rows)
        await db.commit()
    finally:
        await db.close()
    return [_state_row(r) for r in rows]


async def delete_topology_site_mutes_except(provider: str, org_ref: int, site_names: Collection[str]) -> int:
    """Delete the site-scope mutes of one source whose site is not in
    ``site_names`` (the site itself is gone; a site with no devices left
    keeps its mute). Returns how many were deleted."""
    keep = {str(n) for n in site_names}
    db = await _dbcore.get_db()
    try:
        cursor = await db.execute(
            "SELECT id, site FROM topology_mutes WHERE scope = 'site' AND provider = ? AND org_ref = ?",
            (provider, int(org_ref)),
        )
        gone = [(r["id"],) for r in rows_to_list(await cursor.fetchall()) if str(r["site"]) not in keep]
        if gone:
            await db.executemany("DELETE FROM topology_mutes WHERE id = ?", gone)
            await db.commit()
        return len(gone)
    finally:
        await db.close()


async def purge_topology_availability(retention_days: int, sla_retention_days: int | None = None) -> int:
    """Delete transitions older than ``sla_retention_days`` (default
    ``retention_days``) and the state of entities no collection has
    reported for ``retention_days`` (a deleted organization or account, a
    decommissioned device), with the WAN links of its devices. The transitions are the availability record the
    SLA reports compute from, so they live as long as a host's
    (``delete_old_availability_transitions``). Returns the number of rows
    deleted."""
    today = datetime.now(UTC).replace(tzinfo=None)
    cutoff = _fmt(today - timedelta(days=max(1, int(retention_days))))
    sla_days = retention_days if sla_retention_days is None else sla_retention_days
    sla_cutoff = _fmt(today - timedelta(days=max(1, int(sla_days))))
    deleted = await _dbcore.chunked_delete("topology_availability_transitions", "transition_at < ?", (sla_cutoff,))
    deleted += await _dbcore.chunked_delete("topology_entity_state", "last_seen < ?", (cutoff,))
    await delete_orphaned_site_wan_links()
    return deleted


# ── Uptime ───────────────────────────────────────────────────────────────────


# One time-weighted uptime for every entity: the inventory host's
# (``get_host_uptime``) and the topology entity's are the same function.
topology_uptime = time_weighted_uptime


async def _window_history(
    db,
    clauses: list[str],
    params: list[Any],
    window_start: str,
) -> tuple[dict[tuple, str], dict[tuple, list[tuple[str, str]]]]:
    """For the entities the filter keeps: the state each was in at the window
    start (its last transition before it) and its transitions inside it."""
    where = " AND ".join(["t.transition_at < ?", *clauses])
    cursor = await db.execute(
        f"""SELECT t.provider, t.org_ref, t.entity_type, t.entity_id, t.new_state
            FROM topology_availability_transitions t
            INNER JOIN (
                SELECT MAX(t.id) AS max_id
                FROM topology_availability_transitions t
                WHERE {where}
                GROUP BY t.provider, t.org_ref, t.entity_type, t.entity_id
            ) latest ON t.id = latest.max_id""",
        (window_start, *params),
    )
    before = {_key(r): str(r["new_state"]) for r in rows_to_list(await cursor.fetchall())}
    where = " AND ".join(["t.transition_at >= ?", *clauses])
    cursor = await db.execute(
        f"""SELECT t.provider, t.org_ref, t.entity_type, t.entity_id, t.transition_at, t.new_state
            FROM topology_availability_transitions t
            WHERE {where}
            ORDER BY t.transition_at, t.id""",
        (window_start, *params),
    )
    inside: dict[tuple, list[tuple[str, str]]] = {}
    for r in rows_to_list(await cursor.fetchall()):
        inside.setdefault(_key(r), []).append((str(r["transition_at"]), str(r["new_state"])))
    return before, inside


def _window(days: int, now: str | None) -> tuple[str, str]:
    now = now or _now()
    end = _parse(now) or datetime.now(UTC).replace(tzinfo=None)
    return _fmt(end - timedelta(days=max(1, int(days)))), _fmt(end)


# ── Reading ──────────────────────────────────────────────────────────────────


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        return text


async def _add_read_times(db, orgs: list[dict]) -> None:
    """Add to each organization / account row of the summary when its
    state was last read: ``last_collection_at`` (the last full collection
    of the source; for a cloud, the newest discovery of its enabled
    accounts), ``last_status_read_at`` / ``last_status_ok_at`` and
    ``status_read_error`` (its status-only reads, ``source_status_reads``;
    ``None`` / ``""`` when it has none)."""
    if not orgs:
        return
    cursor = await db.execute("SELECT provider, org_ref, last_read_at, last_ok_at, last_error FROM source_status_reads")
    reads = {(str(r["provider"]), int(r["org_ref"])): r for r in rows_to_list(await cursor.fetchall())}
    cursor = await db.execute("SELECT id, last_build_at FROM meraki_orgs")
    builds = {int(r["id"]): r.get("last_build_at") for r in rows_to_list(await cursor.fetchall())}
    cursor = await db.execute(
        "SELECT provider, MAX(last_sync_at) AS last_sync_at FROM cloud_accounts WHERE enabled = 1 GROUP BY provider"
    )
    syncs = {str(r["provider"]): r.get("last_sync_at") for r in rows_to_list(await cursor.fetchall())}
    for org in orgs:
        org_ref = int(org["org_ref"])
        read = reads.get((str(org["provider"]), org_ref)) or {}
        org["last_collection_at"] = _iso(syncs.get(str(org["provider"])) if org_ref < 0 else builds.get(org_ref))
        org["last_status_read_at"] = _iso(read.get("last_read_at"))
        org["last_status_ok_at"] = _iso(read.get("last_ok_at"))
        org["status_read_error"] = str(read.get("last_error") or "")


async def get_topology_availability_summary(
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    days: int = 30,
    *,
    now: str | None = None,
    host_ids: Iterable[int] | None = None,
    entity_id: str | None = None,
) -> dict[str, Any]:
    """Per-entity uptime over the last ``days``, with current state, last
    change and outage count, plus the totals and the organizations /
    accounts tracked (unfiltered, for the filter). A muted entity carries
    its ``mute`` (see ``_entity_mute``) and is left out of the state counts, the average uptime
    and the outage total (``muted`` counts it; ``entity_count`` still does).
    So is one a rule marks as not monitored: it carries the rule in
    ``not_monitored`` and, when no mute covers it too, is counted there.
    Each entity carries ``behind``: what it is down behind (the root
    causes' ``keys``, ``names`` and inventory ``hosts``), else ``None``.
    ``host_ids`` keeps only the entities matched to those inventory hosts,
    for the entities, the totals and the organizations (object scope);
    ``entity_id`` (with the other filters) only that entity."""
    window_start, now = _window(days, now)
    index = await load_topology_mute_index(provider, org_ref, now=now)
    scope_sql, scope_params = group_ids_condition("host_id", host_ids)
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses, params = _filters("s", provider, org_ref, entity_type, entity_id)
        state_sql, state_params = group_ids_condition("s.host_id", host_ids)
        if state_sql:
            clauses.append(state_sql)
            params.extend(state_params)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        cursor = await db.execute(
            f"""SELECT s.* FROM topology_entity_state s {where}
                ORDER BY s.provider, s.org_ref, s.entity_type, s.name""",
            tuple(params),
        )
        states = [_state_row(r) for r in rows_to_list(await cursor.fetchall())]
        matched = [(row, index.match(row)) for row in states]
        device_names = await _muting_device_names(db, matched, host_ids)
        t_clauses, t_params = _filters("t", provider, org_ref, entity_type, entity_id)
        before, inside = await _window_history(db, t_clauses, t_params, window_start)
        cursor = await db.execute(
            f"""SELECT provider, org_ref, MAX(org_name) AS org_name, COUNT(*) AS entity_count
               FROM topology_entity_state {"WHERE " + scope_sql if scope_sql else ""}
               GROUP BY provider, org_ref ORDER BY provider, org_ref""",
            scope_params,
        )
        orgs = rows_to_list(await cursor.fetchall())
        await _add_read_times(db, orgs)
    finally:
        await db.close()

    entities: list[dict] = []
    counts = {"up": 0, "degraded": 0, "down": 0, "unknown": 0, "muted": 0, "not_monitored": 0}
    for row, mute in matched:
        key = _key(row)
        rule = index.match_rule(row)
        stats = topology_uptime(before.get(key, "unknown"), inside.get(key, []), window_start=window_start, now=now)
        outages = stats.pop("outages")
        if mute:
            counts["muted"] += 1
        elif rule:
            counts["not_monitored"] += 1
        else:
            counts[row["state"] if row["state"] in _STATES else "unknown"] += 1
        entities.append(
            {
                **{k: row.get(k) for k in ("provider", "org_ref", "org_name", "entity_type", "entity_id")},
                **{k: row.get(k) for k in ("name", "site", "model", "host_id", "raw_status", "missing")},
                "current_state": row["state"],
                "last_change": row.get("state_since") or None,
                "first_seen": row.get("first_seen") or None,
                "last_seen": row.get("last_seen") or None,
                "outage_count": len(outages),
                **stats,
                "muted": mute is not None,
                "mute": _entity_mute(row, mute, device_names) if mute else None,
                "not_monitored": rule,
                "behind": _behind(row.get("behind_json")),
            }
        )
    counted = [e for e in entities if not e["muted"] and not e["not_monitored"]]
    rated = [e["uptime_pct"] for e in counted if e["uptime_pct"] is not None]
    return {
        "period_days": int(days),
        "window_start": window_start,
        "window_end": now,
        "entity_count": len(entities),
        "up": counts["up"],
        "degraded": counts["degraded"],
        "down": counts["down"],
        "unknown": counts["unknown"],
        "muted": counts["muted"],
        "not_monitored": counts["not_monitored"],
        "avg_uptime_pct": round(sum(rated) / len(rated), 3) if rated else None,
        "total_outages": sum(e["outage_count"] for e in counted),
        "orgs": orgs,
        "entities": entities,
    }


async def get_topology_outages(
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    days: int = 30,
    limit: int = 200,
    *,
    now: str | None = None,
    host_ids: Iterable[int] | None = None,
    include_muted: bool = True,
) -> list[dict]:
    """The down intervals inside the last ``days``, newest first. An outage
    still under way has no ``ended_at``. ``host_ids`` keeps the entities
    matched to those inventory hosts (object scope). Each outage says
    whether a mute covers its entity now (``muted``) and whether a rule
    marks it as not monitored (``not_monitored``); ``include_muted`` False
    leaves both out before ``limit`` is applied."""
    window_start, now = _window(days, now)
    index = await load_topology_mute_index(provider, org_ref, now=now)
    db = await _dbcore.get_db(read_only=True)
    try:
        clauses, params = _filters("s", provider, org_ref, entity_type, entity_id)
        scope_sql, scope_params = group_ids_condition("s.host_id", host_ids)
        if scope_sql:
            clauses.append(scope_sql)
            params.extend(scope_params)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        cursor = await db.execute(f"SELECT s.* FROM topology_entity_state s {where}", tuple(params))
        states = {_key(r): r for r in rows_to_list(await cursor.fetchall())}
        t_clauses, t_params = _filters("t", provider, org_ref, entity_type, entity_id)
        before, inside = await _window_history(db, t_clauses, t_params, window_start)
    finally:
        await db.close()
    end = _parse(now)
    outages: list[dict] = []
    for key, row in states.items():
        muted = index.match(row) is not None
        not_monitored = index.match_rule(row) is not None
        if (muted or not_monitored) and not include_muted:
            continue
        stats = topology_uptime(before.get(key, "unknown"), inside.get(key, []), window_start=window_start, now=now)
        for started, ended in stats["outages"]:
            began = _parse(started)
            stop = _parse(ended) if ended else end
            outages.append(
                {
                    **{k: row.get(k) for k in ("provider", "org_ref", "org_name", "entity_type", "entity_id")},
                    **{k: row.get(k) for k in ("name", "site", "host_id")},
                    "started_at": started,
                    "ended_at": ended,
                    "ongoing": ended is None,
                    "duration_seconds": round((stop - began).total_seconds()) if began and stop else None,
                    "muted": muted,
                    "not_monitored": not_monitored,
                }
            )
    outages.sort(key=lambda o: o["started_at"], reverse=True)
    return outages[: max(1, int(limit))]


async def get_topology_transitions(
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    days: int = 30,
    limit: int = 500,
    *,
    host_ids: Iterable[int] | None = None,
) -> list[dict]:
    """State changes inside the last ``days``, newest first; ``host_ids``
    keeps the changes of entities matched to those inventory hosts (object
    scope)."""
    window_start, _now_text = _window(days, None)
    clauses, params = _filters("t", provider, org_ref, entity_type, entity_id)
    scope_sql, scope_params = group_ids_condition("t.host_id", host_ids)
    if scope_sql:
        clauses.append(scope_sql)
        params.extend(scope_params)
    where = " AND ".join(["t.transition_at >= ?", *clauses])
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT t.* FROM topology_availability_transitions t
                WHERE {where}
                ORDER BY t.transition_at DESC, t.id DESC LIMIT ?""",
            (window_start, *params, max(1, int(limit))),
        )
        return rows_to_list(await cursor.fetchall())
    finally:
        await db.close()


# ── Metrics (latency / jitter / loss) ────────────────────────────────────────
#
# Migration 0091. A vendor that reports a measurement of an entity (an
# OPNsense gateway's dpinger loss, RTT and RTT deviation) puts it on the
# snapshot edge or node as ``metrics`` (``METRIC_KEYS``). Each collection
# writes one raw ``topology_entity_metrics`` row per entity with a value,
# and adds the values to that entity's ``topology_entity_metric_daily`` row
# of the day (count, sum, sum of squares, min, max). Raw rows are purged
# with the monitoring retention, daily rows with the SLA retention, so a
# window longer than the raw retention is read from the daily rows.
# Migration 0124 adds the traffic rate of a tunnel (``in_bps`` /
# ``out_bps``, daily metrics ``traffic_in`` / ``traffic_out``), computed
# from byte counters when a collection is stored
# (``netcontrol.integrations.traffic``).


def _metric_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


async def record_topology_entity_metrics(
    provider: str,
    org_ref: int,
    samples: list[dict],
    *,
    now: str | None = None,
) -> int:
    """Store one collection's measurements: ``samples`` are ``{"entity_type",
    "entity_id", "metrics": {"latency_ms", "jitter_ms", "loss_pct",
    "in_bps", "out_bps"}}`` (``METRIC_KEYS``; a missing or non-numeric value
    is skipped), stored at ``now``, or at the sample's own ``sampled_at``
    (UTC text) when it has one (a bucket of a vendor's history,
    ``netcontrol.integrations.link_metrics``). Returns the raw rows
    written."""
    now = now or _now()
    raw: list[tuple] = []
    daily: list[tuple] = []
    for sample in samples:
        metrics = sample.get("metrics") or {}
        values = {key: _metric_value(metrics.get(key)) for key in METRIC_KEYS}
        if all(v is None for v in values.values()):
            continue
        at = str(sample.get("sampled_at") or now)[:19].replace("T", " ")
        day = at[:10]
        key = (str(provider), int(org_ref), str(sample["entity_type"]), str(sample["entity_id"]))
        raw.append(
            (
                *key,
                at,
                values["latency_ms"],
                values["jitter_ms"],
                values["loss_pct"],
                values["in_bps"],
                values["out_bps"],
            )
        )
        for metric_key, metric in METRIC_KEYS.items():
            value = values[metric_key]
            if value is not None:
                daily.append((*key, day, metric, 1, value, value * value, value, value))
    if not raw:
        return 0
    db = await _dbcore.get_db()
    try:
        await db.executemany(
            """INSERT INTO topology_entity_metrics
               (provider, org_ref, entity_type, entity_id, sampled_at, latency_ms, jitter_ms, loss_pct,
                in_bps, out_bps)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            raw,
        )
        await db.executemany(
            """INSERT INTO topology_entity_metric_daily
               (provider, org_ref, entity_type, entity_id, day, metric,
                sample_count, sum_value, sum_sq, min_value, max_value)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (provider, org_ref, entity_type, entity_id, day, metric) DO UPDATE SET
                   sample_count = topology_entity_metric_daily.sample_count + excluded.sample_count,
                   sum_value = topology_entity_metric_daily.sum_value + excluded.sum_value,
                   sum_sq = topology_entity_metric_daily.sum_sq + excluded.sum_sq,
                   min_value = LEAST(topology_entity_metric_daily.min_value, excluded.min_value),
                   max_value = GREATEST(topology_entity_metric_daily.max_value, excluded.max_value)""",
            daily,
        )
        await db.commit()
    finally:
        await db.close()
    return len(raw)


async def latest_topology_entity_metric_times(
    provider: str, org_ref: int, entity_type: str | None = None
) -> dict[tuple[str, str], str]:
    """``{(entity_type, entity_id): sampled_at}``: the newest raw sample with
    a latency, jitter, loss or traffic rate of every entity of one source
    (of ``entity_type`` only, when given). A collection that reads a
    vendor's bucketed history stores only the buckets after it."""
    clauses = [
        "provider = ?",
        "org_ref = ?",
        "(latency_ms IS NOT NULL OR jitter_ms IS NOT NULL OR loss_pct IS NOT NULL"
        " OR in_bps IS NOT NULL OR out_bps IS NOT NULL)",
    ]
    params: list[Any] = [str(provider), int(org_ref)]
    if entity_type:
        clauses.append("entity_type = ?")
        params.append(str(entity_type))
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT entity_type, entity_id, MAX(sampled_at) AS newest FROM topology_entity_metrics
                WHERE {" AND ".join(clauses)}
                GROUP BY entity_type, entity_id""",
            tuple(params),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {(str(r["entity_type"]), str(r["entity_id"])): str(r["newest"]) for r in rows if r.get("newest")}


async def list_topology_entity_quality_samples(
    provider: str, org_ref: int, entity_type: str, entity_ids: Collection[str], *, since: str, until: str
) -> dict[str, list[dict[str, Any]]]:
    """``{entity_id: [{"sampled_at", "latency_ms", "loss_pct"}, ...]}`` (oldest
    first): the raw samples with a latency or loss of these entities of one
    source, taken from ``since`` to ``until``. One query for up to 500
    entities."""
    ids = sorted({str(i) for i in entity_ids})
    found: dict[str, list[dict[str, Any]]] = {}
    if not ids:
        return found
    db = await _dbcore.get_db(read_only=True)
    try:
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            cursor = await db.execute(
                f"""SELECT entity_id, sampled_at, latency_ms, loss_pct FROM topology_entity_metrics
                    WHERE provider = ? AND org_ref = ? AND entity_type = ?
                      AND entity_id IN ({",".join("?" * len(chunk))})
                      AND sampled_at >= ? AND sampled_at <= ?
                      AND (latency_ms IS NOT NULL OR loss_pct IS NOT NULL)
                    ORDER BY sampled_at, id""",
                (str(provider), int(org_ref), str(entity_type), *chunk, since, until),
            )
            for row in rows_to_list(await cursor.fetchall()):
                found.setdefault(str(row.pop("entity_id")), []).append(row)
    finally:
        await db.close()
    return found


def _metric_window(days: int, now: str | None) -> tuple[str, str, str]:
    """``(window_start, first_whole_day, window_end)`` of the last ``days``:
    the raw samples cover the partial first day, the daily rows every day
    from ``first_whole_day`` on (today's row is kept up to date as samples
    arrive)."""
    window_start, window_end = _window(days, now)
    start = _parse(window_start) or datetime.now(UTC).replace(tzinfo=None)
    floor = start.replace(hour=0, minute=0, second=0, microsecond=0)
    first_day = floor if floor == start else floor + timedelta(days=1)
    return window_start, first_day.strftime("%Y-%m-%d"), window_end


def _metric_stats(sums: dict[str, list[float]]) -> dict[str, Any]:
    """Mean latency, mean jitter, mean loss and mean traffic in / out (bits
    per second) with their sample counts from ``{metric: [count, sum]}``."""

    def mean(metric: str) -> float | None:
        count, total = sums.get(metric, [0, 0.0])
        return round(total / count, 2) if count else None

    return {
        "avg_latency_ms": mean("latency"),
        "jitter_ms": mean("jitter"),
        "avg_packet_loss_pct": mean("packet_loss"),
        "avg_in_bps": mean("traffic_in"),
        "avg_out_bps": mean("traffic_out"),
        "latency_samples": int(sums.get("latency", [0, 0.0])[0]),
        "jitter_samples": int(sums.get("jitter", [0, 0.0])[0]),
        "packet_loss_samples": int(sums.get("packet_loss", [0, 0.0])[0]),
        "traffic_in_samples": int(sums.get("traffic_in", [0, 0.0])[0]),
        "traffic_out_samples": int(sums.get("traffic_out", [0, 0.0])[0]),
    }


async def get_topology_entity_metric_values(
    days: int = 30,
    *,
    now: str | None = None,
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
) -> dict[str, Any]:
    """Per entity with a measurement in the last ``days``: mean latency, mean
    jitter (the mean of the jitter the vendor reported per sample, e.g.
    dpinger's RTT deviation) and mean packet loss, with sample counts.
    ``{"window_start", "window_end", "entities": {(provider, org_ref,
    entity_type, entity_id): values}}``."""
    window_start, first_day, window_end = _metric_window(days, now)
    clauses, params = _filters("m", provider, org_ref, entity_type, entity_id)
    extra = "".join(f" AND {c}" for c in clauses)
    sums: dict[tuple, dict[str, list[float]]] = {}
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT m.provider, m.org_ref, m.entity_type, m.entity_id,
                       COUNT(m.latency_ms) AS latency_n, COALESCE(SUM(m.latency_ms), 0) AS latency_sum,
                       COUNT(m.jitter_ms) AS jitter_n, COALESCE(SUM(m.jitter_ms), 0) AS jitter_sum,
                       COUNT(m.loss_pct) AS loss_n, COALESCE(SUM(m.loss_pct), 0) AS loss_sum,
                       COUNT(m.in_bps) AS in_n, COALESCE(SUM(m.in_bps), 0) AS in_sum,
                       COUNT(m.out_bps) AS out_n, COALESCE(SUM(m.out_bps), 0) AS out_sum
                FROM topology_entity_metrics m
                WHERE m.sampled_at >= ? AND m.sampled_at < ? AND m.sampled_at <= ?{extra}
                GROUP BY m.provider, m.org_ref, m.entity_type, m.entity_id""",
            (window_start, f"{first_day} 00:00:00", window_end, *params),
        )
        for r in rows_to_list(await cursor.fetchall()):
            entry = sums.setdefault(_key(r), {})
            for metric, prefix in (
                ("latency", "latency"),
                ("jitter", "jitter"),
                ("packet_loss", "loss"),
                ("traffic_in", "in"),
                ("traffic_out", "out"),
            ):
                entry[metric] = [int(r[f"{prefix}_n"] or 0), float(r[f"{prefix}_sum"] or 0)]
        cursor = await db.execute(
            f"""SELECT m.provider, m.org_ref, m.entity_type, m.entity_id, m.metric,
                       SUM(m.sample_count) AS n, SUM(m.sum_value) AS s
                FROM topology_entity_metric_daily m
                WHERE m.day >= ? AND m.day <= ?{extra}
                GROUP BY m.provider, m.org_ref, m.entity_type, m.entity_id, m.metric""",
            (first_day, window_end[:10], *params),
        )
        for r in rows_to_list(await cursor.fetchall()):
            entry = sums.setdefault(_key(r), {})
            count, total = entry.get(str(r["metric"]), [0, 0.0])
            entry[str(r["metric"])] = [count + int(r["n"] or 0), total + float(r["s"] or 0)]
    finally:
        await db.close()
    return {
        "window_start": window_start,
        "window_end": window_end,
        "entities": {key: _metric_stats(entry) for key, entry in sums.items()},
    }


async def get_topology_entity_metric_history(
    provider: str,
    org_ref: int,
    entity_type: str,
    entity_id: str,
    days: int = 7,
    *,
    now: str | None = None,
    limit: int = 5000,
) -> dict[str, Any]:
    """The measurements of one entity: the raw samples of the last ``days``
    still retained (oldest first, at most ``limit``), one row per day from
    the daily rollups (mean, min and max per metric), and the window
    averages (``summary``)."""
    window_start, window_end = _window(days, now)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT sampled_at, latency_ms, jitter_ms, loss_pct, in_bps, out_bps FROM topology_entity_metrics
               WHERE provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?
                 AND sampled_at >= ? AND sampled_at <= ?
               ORDER BY sampled_at, id LIMIT ?""",
            (provider, int(org_ref), entity_type, entity_id, window_start, window_end, max(1, int(limit))),
        )
        samples = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            """SELECT day, metric, sample_count, sum_value, min_value, max_value FROM topology_entity_metric_daily
               WHERE provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?
                 AND day >= ? AND day <= ?
               ORDER BY day, metric""",
            (provider, int(org_ref), entity_type, entity_id, window_start[:10], window_end[:10]),
        )
        rollups = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    by_day: dict[str, dict[str, Any]] = {}
    for r in rollups:
        count = int(r["sample_count"] or 0)
        by_day.setdefault(str(r["day"]), {"day": str(r["day"])})[str(r["metric"])] = {
            "avg": round(float(r["sum_value"] or 0) / count, 2) if count else None,
            "min": r["min_value"],
            "max": r["max_value"],
            "samples": count,
        }
    values = await get_topology_entity_metric_values(
        days, now=window_end, provider=provider, org_ref=org_ref, entity_type=entity_type, entity_id=entity_id
    )
    return {
        "provider": provider,
        "org_ref": int(org_ref),
        "entity_type": entity_type,
        "entity_id": entity_id,
        "period_days": int(days),
        "window_start": window_start,
        "window_end": window_end,
        "summary": values["entities"].get((provider, int(org_ref), entity_type, entity_id)) or _metric_stats({}),
        "samples": samples,
        "daily": list(by_day.values()),
    }


async def purge_topology_entity_metrics(raw_retention_days: int, rollup_retention_days: int) -> int:
    """Delete raw samples older than ``raw_retention_days``, and daily rows
    and topology SLA status history older than ``rollup_retention_days``.
    Returns the number of metric rows deleted."""
    now = datetime.now(UTC).replace(tzinfo=None)
    raw_cutoff = _fmt(now - timedelta(days=max(1, int(raw_retention_days))))
    rollup_cutoff = _fmt(now - timedelta(days=max(1, int(rollup_retention_days))))
    deleted = await _dbcore.chunked_delete("topology_entity_metrics", "sampled_at < ?", (raw_cutoff,))
    deleted += await _dbcore.chunked_delete("topology_entity_metric_daily", "day < ?", (rollup_cutoff[:10],))
    # The measured values by metric name (migration 0278): the same two ages.
    deleted += await _dbcore.chunked_delete("topology_entity_values", "sampled_at < ?", (raw_cutoff,))
    deleted += await _dbcore.chunked_delete("topology_entity_value_daily", "day < ?", (rollup_cutoff[:10],))
    # Counter readings of keys no longer read (migration 0125): far past
    # ``MAX_RATE_GAP_SECONDS``, so they could not give a rate anyway.
    await _dbcore.chunked_delete("topology_traffic_counters", "read_at < ?", (raw_cutoff,))
    await _dbcore.chunked_delete("topology_sla_target_status_history", "evaluated_at < ?", (rollup_cutoff,))
    return deleted


# ── Measured values by metric name ───────────────────────────────────────────
#
# Migration 0278. A source that reads how much of something an entity uses
# (a vSphere host's CPU, memory, storage, disk latency and traffic;
# ``netcontrol.integrations.vsphere.metrics``) stores one raw
# ``topology_entity_values`` row per entity, metric and collection, and adds
# each value read to the entity's ``topology_entity_value_daily`` row of the
# day (count, sum, lowest, highest). A metric the collection did not read is
# stored as a raw row with no value: a gap in the history. Raw rows are
# purged with the monitoring retention, daily rows with the SLA retention
# (``purge_topology_entity_metrics``).


@asynccontextmanager
async def topology_rule_holds(
    provider: str,
    org_ref: int,
) -> AsyncIterator[dict[tuple[str, int], tuple[datetime, HoldState]]]:
    """Edit one source's holds in a short transaction, before delivering alerts.

    Serialize collectors even on the first reading, when there are no rows
    to lock. Each changed entry carries its collection time, including for
    rate rules whose previous reading can be older than that collection.
    """
    db = await _dbcore.get_db()
    try:
        async with db.atomic():
            await db.execute("SELECT pg_advisory_xact_lock(?, hashtext(?))", (0x484F4C44, f"{provider}:{org_ref}"))
            cursor = await db.execute(
                "SELECT * FROM topology_rule_holds WHERE provider = ? AND org_ref = ? FOR UPDATE", (provider, org_ref)
            )
            holds = {}
            for row in await cursor.fetchall():
                previous = None
                if row["previous_at"]:
                    previous = (row["previous_value"], datetime.fromisoformat(row["previous_at"]))
                since = datetime.fromisoformat(row["since"]) if row["since"] else None
                holds[row["entity_key"], row["rule_id"]] = (
                    datetime.fromisoformat(row["sampled_at"]),
                    HoldState(row["streak"], since, previous),
                )
            original = {key: at for key, (at, _) in holds.items()}
            yield holds
            removed = original.keys() - holds.keys()
            if removed:
                await db.executemany(
                    """DELETE FROM topology_rule_holds
                       WHERE provider = ? AND org_ref = ? AND entity_key = ? AND rule_id = ?""",
                    [(provider, org_ref, *key) for key in removed],
                )
            changed = [
                (
                    provider,
                    org_ref,
                    *key,
                    at.isoformat(),
                    held.streak,
                    held.since.isoformat() if held.since else None,
                    held.previous[0] if held.previous else None,
                    held.previous[1].isoformat() if held.previous else None,
                )
                for key, (at, held) in holds.items()
                if at != original.get(key)
            ]
            if changed:
                await db.executemany(
                    """INSERT INTO topology_rule_holds
                       (provider, org_ref, entity_key, rule_id, sampled_at, streak, since, previous_value, previous_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (provider, org_ref, entity_key, rule_id) DO UPDATE SET
                           sampled_at = excluded.sampled_at, streak = excluded.streak, since = excluded.since,
                           previous_value = excluded.previous_value, previous_at = excluded.previous_at""",
                    changed,
                )
        await db.commit()
    finally:
        await db.close()


async def record_topology_entity_values(
    provider: str,
    org_ref: int,
    samples: list[dict],
    *,
    now: str | None = None,
) -> int:
    """Store one collection's values: ``samples`` are ``{"entity_type",
    "entity_id", "values": {metric: number or None}}``, all stored at
    ``now``. ``None`` is kept as a raw row without a value (the metric was
    not read) and adds nothing to the daily row. A collection already
    stored at the same time for the source is not stored again, so one
    recorded twice does not count twice. Returns the raw rows written."""
    db = await _dbcore.get_db()
    try:
        count = await _insert_entity_values(db, provider, org_ref, samples, now)
        await db.commit()
        return count
    finally:
        await db.close()


async def _insert_entity_values(db, provider: str, org_ref: int, samples: list[dict], now: str | None) -> int:
    at = str(now or _now())[:19].replace("T", " ")
    day = at[:10]
    raw: list[tuple] = []
    daily: list[tuple] = []
    for sample in samples:
        key = (str(provider), int(org_ref), str(sample["entity_type"]), str(sample["entity_id"]))
        for metric, found in (sample.get("values") or {}).items():
            value = _metric_value(found)
            raw.append((*key, str(metric), at, value))
            if value is not None:
                daily.append((*key, day, str(metric), 1, value, value, value))
    if not raw:
        return 0
    cursor = await db.execute(
        "SELECT 1 AS found FROM topology_entity_values WHERE sampled_at = ? AND provider = ? AND org_ref = ? LIMIT 1",
        (at, str(provider), int(org_ref)),
    )
    if await cursor.fetchone():
        return 0
    await db.executemany(
        """INSERT INTO topology_entity_values
           (provider, org_ref, entity_type, entity_id, metric, sampled_at, value)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        raw,
    )
    if daily:
        await db.executemany(
            """INSERT INTO topology_entity_value_daily
               (provider, org_ref, entity_type, entity_id, day, metric,
                sample_count, sum_value, min_value, max_value)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (provider, org_ref, entity_type, entity_id, day, metric) DO UPDATE SET
                   sample_count = topology_entity_value_daily.sample_count + excluded.sample_count,
                   sum_value = topology_entity_value_daily.sum_value + excluded.sum_value,
                   min_value = LEAST(topology_entity_value_daily.min_value, excluded.min_value),
                   max_value = GREATEST(topology_entity_value_daily.max_value, excluded.max_value)""",
            daily,
        )
    return len(raw)


async def get_topology_entity_value_history(
    provider: str,
    org_ref: int,
    entity_type: str,
    entity_id: str,
    days: int = 7,
    *,
    now: str | None = None,
    limit: int = 5000,
) -> dict[str, dict[str, list[dict]]]:
    """The values of one entity by metric: ``{metric: {"samples": [...],
    "daily": [...]}}``. ``samples`` are the raw rows of the last ``days``
    still retained, oldest first (``sampled_at``, ``value``; ``value`` is
    ``None`` where the collection did not read the metric), at most
    ``limit`` rows over all metrics, the newest kept. ``daily`` is one row
    per day from the daily rollups (``day``, ``avg``, ``min``, ``max``,
    ``samples``), which outlive the raw rows."""
    window_start, window_end = _window(days, now)
    key = (provider, int(org_ref), entity_type, entity_id)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            """SELECT metric, sampled_at, value FROM topology_entity_values
               WHERE provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?
                 AND sampled_at >= ? AND sampled_at <= ?
               ORDER BY sampled_at DESC, id DESC LIMIT ?""",
            (*key, window_start, window_end, max(1, int(limit))),
        )
        samples = rows_to_list(await cursor.fetchall())
        cursor = await db.execute(
            """SELECT day, metric, sample_count, sum_value, min_value, max_value FROM topology_entity_value_daily
               WHERE provider = ? AND org_ref = ? AND entity_type = ? AND entity_id = ?
                 AND day >= ? AND day <= ?
               ORDER BY day, metric""",
            (*key, window_start[:10], window_end[:10]),
        )
        rollups = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    out: dict[str, dict[str, list[dict]]] = {}
    for row in reversed(samples):
        value = row["value"]
        out.setdefault(str(row["metric"]), {"samples": [], "daily": []})["samples"].append(
            {"sampled_at": str(row["sampled_at"]), "value": None if value is None else float(value)}
        )
    for row in rollups:
        count = int(row["sample_count"] or 0)
        out.setdefault(str(row["metric"]), {"samples": [], "daily": []})["daily"].append(
            {
                "day": str(row["day"]),
                "avg": float(row["sum_value"] or 0) / count if count else None,
                "min": row["min_value"],
                "max": row["max_value"],
                "samples": count,
            }
        )
    return out


async def list_topology_entities_with_values(
    days: int = 30,
    *,
    now: str | None = None,
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
) -> set[tuple[str, int, str, str]]:
    """The keys ``(provider, org_ref, entity_type, entity_id)`` of the
    entities with a measured value on a day of the last ``days``."""
    window_start, window_end = _window(days, now)
    clauses, params = _filters("m", provider, org_ref, entity_type, entity_id)
    extra = "".join(f" AND {c}" for c in clauses)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            # nosec B608 - the clauses are fixed column comparisons; every value is bound
            f"""SELECT DISTINCT m.provider, m.org_ref, m.entity_type, m.entity_id
                FROM topology_entity_value_daily m
                WHERE m.day >= ? AND m.day <= ?{extra}""",
            (window_start[:10], window_end[:10], *params),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    return {_key(r) for r in rows}


async def latest_topology_entity_values(
    providers: Sequence[str],
    days: int = 7,
    *,
    now: str | None = None,
) -> dict[tuple[str, int, str, str], dict[str, Any]]:
    """The newest stored values of every tracked entity of ``providers``, by
    entity key: ``{"sampled_at", "values": {metric: number or None}}``, the
    rows of the entity's last collection within ``days``. ``None`` is a
    metric that collection did not read. An entity with no collection in the
    window is left out."""
    wanted = list(dict.fromkeys(str(p) for p in providers))
    if not wanted:
        return {}
    window_start, _ = _window(days, now)
    marks = ", ".join("?" for _ in wanted)
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            # nosec B608 - the placeholders of the provider list only; every value is bound
            f"""SELECT v.provider, v.org_ref, v.entity_type, v.entity_id, v.metric, v.sampled_at, v.value
                FROM topology_entity_state s
                JOIN topology_entity_values v
                  ON v.provider = s.provider AND v.org_ref = s.org_ref
                 AND v.entity_type = s.entity_type AND v.entity_id = s.entity_id
                 AND v.sampled_at = (
                     SELECT MAX(x.sampled_at) FROM topology_entity_values x
                     WHERE x.provider = s.provider AND x.org_ref = s.org_ref
                       AND x.entity_type = s.entity_type AND x.entity_id = s.entity_id
                       AND x.sampled_at >= ?)
                WHERE s.provider IN ({marks})
                ORDER BY v.id""",
            (window_start, *wanted),
        )
        rows = rows_to_list(await cursor.fetchall())
    finally:
        await db.close()
    out: dict[tuple[str, int, str, str], dict[str, Any]] = {}
    for row in rows:
        entry = out.setdefault(_key(row), {"sampled_at": str(row["sampled_at"]), "values": {}})
        value = row["value"]
        entry["values"][str(row["metric"])] = None if value is None else float(value)
    return out


# ── SLA targets of topology entities ─────────────────────────────────────────
#
# A row of ``sla_targets`` with a ``provider`` (migration 0091) applies to
# the tracked entities of that provider (``org_ref``, ``entity_type`` and
# ``entity_id`` narrow it when set). It is evaluated with the host targets
# by the scheduled SLA pass (``netcontrol.routes.topology_sla``); the
# results are kept here.

TOPOLOGY_SLA_STATUS_COLUMNS = (
    "target_id",
    "provider",
    "org_ref",
    "entity_type",
    "entity_id",
    "name",
    "site",
    "metric",
    "value",
    "target_value",
    "warning_value",
    "status",
    "sample_count",
    "window_days",
    "window_start",
    "window_end",
)
_TOPOLOGY_SLA_KEY = ("target_id", "provider", "org_ref", "entity_type", "entity_id")


async def record_topology_sla_target_statuses(
    results: list[dict], evaluated_at: str, *, preserve_sources: frozenset[tuple[str, int]] = frozenset(),
) -> list[dict]:
    """Store one evaluation pass of the topology targets (see
    ``record_target_statuses``): the latest status per (target, entity), a
    history row per change, the rows not evaluated this pass dropped."""
    return await record_target_statuses(
        results,
        evaluated_at,
        table="topology_sla_target_status",
        history_table="topology_sla_target_status_history",
        key_columns=_TOPOLOGY_SLA_KEY,
        status_columns=TOPOLOGY_SLA_STATUS_COLUMNS,
        preserve_sources=preserve_sources,
    )


async def get_topology_sla_compliance(
    provider: str | None = None,
    org_ref: int | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    target_id: int | None = None,
) -> list[dict]:
    """The latest evaluation of every (topology target, entity), worst
    first. An entity a rule marks as not monitored has none."""
    index = await load_topology_mute_index(provider, org_ref)
    clauses, params = _filters("s", provider, org_ref, entity_type, entity_id)
    if target_id is not None:
        clauses.append("s.target_id = ?")
        params.append(int(target_id))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    db = await _dbcore.get_db(read_only=True)
    try:
        cursor = await db.execute(
            f"""SELECT s.*, t.name AS target_name FROM topology_sla_target_status s
                JOIN sla_targets t ON t.id = s.target_id
                {where}
                ORDER BY CASE s.status WHEN 'breach' THEN 0 WHEN 'warn' THEN 1 WHEN 'met' THEN 2 ELSE 3 END,
                         s.provider, s.org_ref, s.name, t.name""",
            tuple(params),
        )
        return [r for r in rows_to_list(await cursor.fetchall()) if not index.match_rule(r)]
    finally:
        await db.close()


async def get_topology_sla_compliance_history(
    target_id: int | None = None,
    provider: str | None = None,
    org_ref: int | None = None,
    entity_id: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Status changes of the topology targets, newest first. Those of an
    entity a rule marks as not monitored are left out, before ``limit``."""
    index = await load_topology_mute_index(provider, org_ref)
    limit = max(1, int(limit))
    # Read in pages: rows left out must not use up the limit.
    page = max(limit, 1000)
    clauses, params = _filters("x", provider, org_ref, None, entity_id)
    if target_id is not None:
        clauses.append("x.target_id = ?")
        params.append(int(target_id))
    found: list[dict] = []
    before: list[int] = []  # the id the next page starts under
    db = await _dbcore.get_db(read_only=True)
    try:
        while len(found) < limit:
            wanted = clauses + ["x.id < ?" for _ in before]
            where = ("WHERE " + " AND ".join(wanted)) if wanted else ""
            cursor = await db.execute(
                f"""SELECT x.*, t.name AS target_name FROM topology_sla_target_status_history x
                    JOIN sla_targets t ON t.id = x.target_id
                    {where}
                    ORDER BY x.id DESC LIMIT ?""",  # nosec B608 - fixed clauses, placeholders only
                (*params, *before, page),
            )
            rows = rows_to_list(await cursor.fetchall())
            found.extend(r for r in rows if not index.match_rule(r))
            if len(rows) < page:
                break
            before = [rows[-1]["id"]]
        return found[:limit]
    finally:
        await db.close()
