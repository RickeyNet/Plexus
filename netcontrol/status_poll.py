"""The status poll: a short read of every host between its full polls.

A full poll (``netcontrol.routes.monitoring._poll_host_monitoring``) reads
status and counters together on the host's poll interval, so a host that
goes down is reported only after ``host_down_after_polls`` full intervals.
The status poll runs on its own, shorter interval
(``status_poll_interval_seconds``, default 60 s, 0 off) and reads only:

- a ping of the host (when ICMP is on), and
- its interfaces' oper status (one walk of ``ifOperStatus``) when it has SNMP.

It stores nothing itself. When what it reads changes against its previous
read (the host stops or starts answering, an interface goes up or down), it
asks for a full poll of the host at once (``monitoring_repoll``), which
stores the state, the availability transition and the alerts through the
normal path. While a host stays silent it asks again on each status poll
until the host has failed ``host_down_after_polls`` polls in a row, so a
host down is reported within that many status intervals instead of full
ones.

Hosts in mode ``source`` or ``off``, awaiting address confirmation or on a
remote poller are not read (the targets are the central sweep's). The pass
is claimed (``claim_scheduled_run``): of the app servers sharing the
database, one runs it per interval. Its memory of the last read is per
process; the first pass after a start only records it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import routes.database as db

import netcontrol.routes.state as state
from netcontrol import monitoring_repoll, schedule_wake

LOGGER = logging.getLogger(__name__)

INTERVAL_KEY = "status_poll_interval_seconds"
LOOP_NAME = "Status poll"
IF_OPER_STATUS_OID = "1.3.6.1.2.1.2.2.1.8"
# One status read's SNMP walk timeout (seconds).
_SNMP_TIMEOUT = 3.0

WAKE = schedule_wake.ScheduleWake()


@dataclass
class HostStatus:
    """One status read of a host: whether it answered (None: nothing could
    tell, such as no ICMP and no SNMP), and each interface's oper status by
    ifIndex (empty when SNMP was not read)."""

    alive: bool | None
    oper: dict[str, str] = field(default_factory=dict)


# host_id -> its previous status read (this process).
_LAST: dict[int, HostStatus] = {}
# host_id -> full polls asked for since it went silent.
_DOWN_REPOLLS: dict[int, int] = {}


def interval_seconds() -> int:
    """The status poll interval; 0 when it is off."""
    value: Any = state.MONITORING_CONFIG.get(INTERVAL_KEY, state.MONITORING_DEFAULTS[INTERVAL_KEY])
    return max(0, int(value or 0))


def forget() -> None:
    """Drop the memory of the last reads (tests; a restart does it too)."""
    _LAST.clear()
    _DOWN_REPOLLS.clear()


def needs_full_poll(host_id: int, current: HostStatus, down_after: int) -> bool:
    """Whether ``current`` asks for a full poll of the host now, against
    its previous status read, and remember it. A first read only records.
    The host stopped or started answering, or an interface read both times
    changed its oper status: yes. The host stays silent: yes until
    ``down_after`` full polls were asked for since it went silent."""
    previous = _LAST.get(host_id)
    _LAST[host_id] = current
    if previous is None:
        # Already silent at the first read: its full polls report it.
        if current.alive is False:
            _DOWN_REPOLLS[host_id] = down_after
        return False
    if current.alive is not None and previous.alive is not None and current.alive != previous.alive:
        _DOWN_REPOLLS[host_id] = 1 if current.alive is False else 0
        return True
    if current.alive is False:
        asked = _DOWN_REPOLLS.get(host_id, 0)
        if asked < down_after:
            _DOWN_REPOLLS[host_id] = asked + 1
            return True
        return False
    return any(previous.oper.get(idx) not in (None, status) for idx, status in current.oper.items())


def shares_engine(snmp_cfg: dict) -> bool:
    """Whether a device's SNMP reads may go through an engine shared with other
    devices: SNMPv1 and v2c keep nothing per remote device in the engine (the
    community travels with each request). An SNMPv3 engine keeps what it
    learnt of the remote engine (ID, boots, time), so v3 never shares."""
    return bool(snmp_cfg.get("enabled")) and str(snmp_cfg.get("version", "2c")) != "3"


async def read_status(host: dict, snmp_cfg: dict, engine: Any = None) -> HostStatus:
    """Ping the host and walk its interfaces' oper status, at once.

    ``engine``: a pysnmp engine the caller shares between devices and closes
    itself (``run_pass``); used for v1/v2c devices only. Without one, each
    read builds and closes its own (about 0.1 s of CPU on the event loop)."""
    from netcontrol.routes.icmp import ICMP_AVAILABLE, ping_host
    from netcontrol.routes.snmp import PYSMNP_AVAILABLE, SnmpEngine, _resolve_snmp_secrets, _snmp_walk, by_last_index

    config: dict[str, Any] = dict(state.MONITORING_CONFIG)
    ping_task = None
    if ICMP_AVAILABLE and config.get("icmp_enabled", True):
        ping_task = asyncio.create_task(
            ping_host(
                host["ip_address"],
                count=1,
                timeout=float(config.get("icmp_timeout_seconds", 2.0)),
                privileged=bool(config.get("icmp_privileged", False)),
            )
        )
    oper: dict[str, str] = {}
    snmp_read = PYSMNP_AVAILABLE and bool(snmp_cfg.get("enabled")) and host.get("device_type") != "icmp_only"
    snmp_answered = False
    if snmp_read:
        own_engine = engine is None or not shares_engine(snmp_cfg)
        if own_engine:
            engine = SnmpEngine()
        try:
            resolved = await _resolve_snmp_secrets(snmp_cfg)
            rows, error = await _snmp_walk(
                host["ip_address"],
                _SNMP_TIMEOUT,
                resolved,
                IF_OPER_STATUS_OID,
                max_rows=4096,
                return_errors=True,
                engine=engine,
            )
            snmp_answered = bool(rows) and not error
            for idx, value in by_last_index(rows).items():
                oper[str(idx)] = "up" if str(value) == "1" else "down"
        except Exception as exc:  # noqa: BLE001 - a status read never raises
            LOGGER.debug("status poll: SNMP read of host %s failed: %s", host.get("id"), type(exc).__name__)
        finally:
            if own_engine:
                engine.close_dispatcher()
    pinged: bool | None = None
    if ping_task is not None:
        try:
            outcome = await ping_task
            # A ping that could not be sent says nothing about the host.
            pinged = None if outcome.get("error") and not outcome.get("alive") else bool(outcome.get("alive"))
        except Exception as exc:  # noqa: BLE001
            LOGGER.debug("status poll: ping of host %s failed: %s", host.get("id"), type(exc).__name__)
    if pinged or snmp_answered:
        alive: bool | None = True
    elif pinged is False or snmp_read:
        alive = False
    else:
        alive = None
    return HostStatus(alive=alive, oper=oper)


async def run_pass() -> dict:
    """Read every central target's status and ask for the full polls the
    changes call for. Returns ``{"hosts": read, "repolls": asked}``."""
    from netcontrol import remote_pollers
    from netcontrol.routes import monitoring

    if not state.MONITORING_CONFIG.get("enabled") or interval_seconds() <= 0:
        return {"hosts": 0, "repolls": 0}
    targets = await monitoring._build_poll_targets()
    targets, _remote = await remote_pollers.split_remote_targets(targets, queue_poll_now=False)
    concurrency, _timeout = monitoring._poll_settings()
    sem = asyncio.Semaphore(concurrency)
    down_after = monitoring._host_down_after_polls()
    min_gap = interval_seconds() / 2

    # One engine for every SNMPv1/v2c device of the pass: building one per
    # device cost about 0.1 s of CPU each on the one core, which stopped a
    # round ending in time from a few hundred devices. v3 devices keep their own.
    shared = None
    if any(shares_engine(cfg) for _h, _c, cfg in targets):
        from netcontrol.routes.snmp import PYSMNP_AVAILABLE, SnmpEngine

        if PYSMNP_AVAILABLE and SnmpEngine is not None:
            shared = SnmpEngine()

    async def _one(host: dict, snmp_cfg: dict) -> bool:
        async with sem:
            if shared is None:
                status = await read_status(host, snmp_cfg)
            else:
                status = await read_status(host, snmp_cfg, engine=shared)
        if not needs_full_poll(int(host["id"]), status, down_after):
            return False
        return monitoring_repoll.schedule_repoll(int(host["id"]), 0.0, min_interval=min_gap)

    try:
        asked = await asyncio.gather(*(_one(h, cfg) for h, _cred, cfg in targets))
    finally:
        if shared is not None:
            shared.close_dispatcher()
    seen = {int(h["id"]) for h, _c, _s in targets}
    for host_id in [h for h in _LAST if h not in seen]:
        _LAST.pop(host_id, None)
        _DOWN_REPOLLS.pop(host_id, None)
    return {"hosts": len(targets), "repolls": sum(1 for a in asked if a)}


async def _claimed_pass() -> dict | None:
    """``run_pass`` when this server claims this interval's pass."""
    gap = schedule_wake.claim_gap(interval_seconds(), margin_seconds=5)
    if not await db.claim_scheduled_run("status_poll", gap):
        return None
    return await run_pass()


async def status_poll_loop() -> None:
    """Run the status poll every ``status_poll_interval_seconds`` while
    monitoring is on and the interval is above 0 (read at each pass; a
    settings change wakes it)."""
    await schedule_wake.run_on_schedule(
        WAKE,
        lambda: max(10, interval_seconds()),
        lambda: bool(state.MONITORING_CONFIG.get("enabled")) and interval_seconds() > 0,
        _claimed_pass,
        name=LOOP_NAME,
    )
