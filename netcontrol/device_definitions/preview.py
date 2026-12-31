"""Read a draft directly over SNMP, outside the stateful monitoring poll."""

from dataclasses import replace
from typing import Any

from netcontrol import cpu_memory, custom_oids, device_recognition, health_checks, snmp_health as sh
from netcontrol.device_definitions import MAX_TEXT, Definition, IdentitySource
from netcontrol.routes import snmp
from netcontrol.routes.host_identity import configured_device_name

_DESCRIPTION = "1.3.6.1.2.1.1.1.0"


def _identity(field: str, source: IdentitySource, raw: Any) -> str:
    text = snmp._snmp_str(raw) if raw is not None else ""
    if source.after:
        text = text.partition(source.after)[2]
    if source.until:
        text, found, _ = text.partition(source.until)
        if not found:
            return ""
    if source.word:
        words = text.split()
        text = words[source.word - 1] if source.word <= len(words) else ""
    text = text.strip(source.strip or None).strip()
    if not text or len(text) > MAX_TEXT:
        return ""
    if field == "serial":
        return snmp.real_serial(text)
    return configured_device_name(text) if field == "name" else text


def readers(address: str, config: dict, engine: Any) -> tuple[sh.Get, custom_oids.WalkTable]:
    """A GET and a capped walk of one device on one engine."""

    async def get(oids: tuple[str, ...]) -> dict:
        answers, _ = await snmp._snmp_get_values(address, 5.0, config, oids, engine=engine)
        return answers

    async def table(oid: str, cap: int) -> tuple[dict, bool]:
        rows, error = await snmp._snmp_walk(address, 5.0, config, oid, max_rows=cap, return_errors=True, engine=engine)
        return rows, health_checks.walk_complete(rows, error, cap)

    return get, table


async def read(definition: Definition, address: str, config: dict) -> dict:
    async with snmp.device_snmp_engine() as engine:
        return await readings(definition, *readers(address, config, engine))


async def readings(definition: Definition, get: sh.Get, table: custom_oids.WalkTable) -> dict:
    """Use only stateless decoders. Never install the draft, warm a counter,
    advance alert state, or write a poll sample."""
    system = await get((_DESCRIPTION, device_recognition.SYS_OBJECT_ID_OID))
    if not system:
        raise ConnectionError("No SNMP response")
    oid = snmp._snmp_str(system.get(device_recognition.SYS_OBJECT_ID_OID, ""))
    description = snmp._snmp_str(system.get(_DESCRIPTION, ""))
    answers = await sh.get_all(get, list(definition.match.answers)) or {}
    match = device_recognition.recognise(
        oid, description, [key for key, value in answers.items() if snmp._snmp_str(value)], [definition]
    )
    identity: dict[str, dict[str, str] | None] = {}
    sources = [s.oid for group in definition.identity.values() for s in group]
    values = await sh.get_all(get, list(dict.fromkeys(sources))) or {}
    for field, group in definition.identity.items():
        identity[field] = None
        for source in group:
            value = _identity(field, source, values.get(source.oid))
            if value:
                identity[field] = {"value": value, "oid": source.oid}
                break

    async def walk(column: str) -> dict | None:
        if not column:
            return {}
        rows, complete = await table(column, health_checks.WALK_MAX_ROWS)
        return rows if complete else None

    mapping = definition.oid_map()
    extra = {column: await walk(column) or {} for column in cpu_memory.extra_walks(mapping)}
    cpu = cpu_memory.walk_oid(mapping["cpu_oid"])
    percent, _ = cpu_memory.read_cpu(cpu, await walk(cpu) or {}, extra)
    if percent is None:
        legacy = "1.3.6.1.4.1.9.2.1.58"
        percent, _ = cpu_memory.read_cpu(legacy, await walk(legacy) or {}, extra)
    used, free, total = [
        await walk(cpu_memory.walk_oid(mapping[f"mem_{part}_oid"])) or {} for part in ("used", "free", "total")
    ]
    memory = cpu_memory.read_memory(mapping, used, free, total, extra)
    uptime = await walk(cpu_memory.walk_oid(mapping["uptime_oid"])) or {}
    ticks = snmp.snmp_int(next(iter(uptime.values()), None))

    # A named reader may keep per-host state (HA, peers, spanning tree).
    # Only TableSource is a pure table decoder, including all declared tables.
    tables: dict[str, list | None] = {}
    skipped = []
    for chain in definition.plan or ():
        for reader in chain.sources:
            if not isinstance(reader, sh.TableSource):
                skipped.append(reader.key)
                continue
            result = await sh.read_table(reader, get, walk)
            tables[reader.key] = result.get("items", []) if result is not None else None
            if tables[reader.key]:
                break

    # A single read cannot measure a rate. Show the raw count instead.
    entries = [replace(e, type="gauge", transform="") if e.type == "counter" else e for e in definition.readings]
    custom = await custom_oids.read_entries(0, entries, get, table)
    return {
        "matched": match.definition is not None,
        "reason": match.why,
        "identity": identity,
        "cpu_percent": percent,
        "memory": memory,
        "uptime_seconds": ticks // 100 if ticks is not None else None,
        "tables": tables,
        "poll_only_readers": skipped,
        "readings": [
            {
                "metric": entry.metric,
                "raw_counter": entry.type == "counter",
                "values": [v[1:] for v in custom.get("custom_values", []) if v[0] == entry.metric],
            }
            for entry in definition.readings
        ],
    }
