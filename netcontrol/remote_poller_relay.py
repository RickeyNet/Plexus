"""The remote poller's site listeners: syslog, SNMP traps and flow exports
received at the site and relayed to central (docs/remote-pollers.md).

Each listener is a UDP socket the agent opens when its port is given
(``--syslog-port``, ``--trap-port``, ``--netflow-port``, ``--sflow-port``;
none by default). A datagram is admitted only from the address of a host
the poller polls (the work's hosts: ``Relay.set_sources``), as central's
own listeners admit only inventory hosts by default; anything else is
dropped and counted.

* **Syslog and traps** are kept as received (the datagram) and sent to
  central in the next results POST (``events``); central parses and stores
  them, runs its syslog and trap rules on them, and decodes SNMPv3 traps
  with the source host's keys, exactly as for a datagram its own receiver
  took. Nothing answers an inform: send traps, not informs, to a poller.
* **Flow exports** (NetFlow v5 / v9, IPFIX on the NetFlow port, sFlow v5 on
  the sFlow port) are decoded here with the flow collector's own parsers
  (``netcontrol.routes.flow_collector``: the v9 / IPFIX templates are kept
  in this process) and only the records are sent (``flows``): the
  datagrams never cross the WAN.

The buffer is bounded (``MAX_EVENTS`` datagrams, ``MAX_EVENT_BYTES_TOTAL``
bytes, ``MAX_FLOW_RECORDS`` records): while central cannot be reached the
newest are dropped and counted, and what is kept goes when it answers.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from netcontrol.listener_sources import canonical_address
from netcontrol.remote_poller_protocol import (
    MAX_EVENT_BYTES,
    MAX_EVENTS_PER_BATCH,
    MAX_FLOW_RECORDS_PER_BATCH,
)
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.remote_poller")

KINDS = ("syslog", "trap", "netflow", "sflow")
MAX_EVENTS = 20_000
MAX_EVENT_BYTES_TOTAL = 32 * 1024 * 1024
MAX_FLOW_RECORDS = 200_000
# The records of one export kept together in a POST at most.
_FLOW_CHUNK = 2000


@dataclass
class _Export:
    exporter: str
    flow_type: str
    sampling_rate: int
    records: list[dict] = field(default_factory=list)
    datagrams: int = 1


class Relay:
    """What the listeners received and central has not taken yet."""

    def __init__(self) -> None:
        self.sources: frozenset[str] = frozenset()
        self.events: list[tuple[str, str, bytes]] = []
        self.event_bytes = 0
        self.exports: list[_Export] = []
        self.flow_records = 0
        self.counts = {"relay_received": 0, "relay_refused_source": 0, "relay_dropped": 0, "relay_undecoded": 0}
        self.transports: list[asyncio.BaseTransport] = []

    def set_sources(self, addresses: Iterable[str]) -> None:
        self.sources = frozenset(canonical_address(a) for a in addresses if a)

    def __len__(self) -> int:
        return len(self.events) + self.flow_records

    # Receiving -------------------------------------------------------------

    def admit(self, address: str) -> str | None:
        source = canonical_address(address)
        if source not in self.sources:
            self.counts["relay_refused_source"] += 1
            return None
        self.counts["relay_received"] += 1
        return source

    def add_event(self, kind: str, source: str, data: bytes) -> None:
        if (
            len(data) > MAX_EVENT_BYTES
            or len(self.events) >= MAX_EVENTS
            or self.event_bytes + len(data) > MAX_EVENT_BYTES_TOTAL
        ):
            self.counts["relay_dropped"] += 1
            return
        self.events.append((kind, source, bytes(data)))
        self.event_bytes += len(data)

    def add_flow(self, mode: str, source: str, data: bytes) -> None:
        # Imported here: the flow collector is large, and only a poller
        # with a flow port needs it.
        from netcontrol.routes import flow_collector

        decoded = flow_collector._decode_batch(mode, [(data, (source, 0))])
        if not decoded:
            self.counts["relay_undecoded"] += 1
            return
        for _addr, records, sampling_rate in decoded:
            if self.flow_records + len(records) > MAX_FLOW_RECORDS:
                self.counts["relay_dropped"] += 1
                continue
            self.exports.append(_Export(source, str(records[0]["flow_type"]), int(sampling_rate or 0), records))
            self.flow_records += len(records)

    # Sending ---------------------------------------------------------------

    def take(self) -> tuple[list[dict], list[dict]]:
        """``(events, flows)`` for one results POST (at most
        ``MAX_EVENTS_PER_BATCH`` events and ``MAX_FLOW_RECORDS_PER_BATCH``
        records); the rest stays for the next one."""
        events_out = [
            {"kind": kind, "source": source, "data": base64.b64encode(data).decode("ascii")}
            for kind, source, data in self.events[:MAX_EVENTS_PER_BATCH]
        ]
        sent = self.events[:MAX_EVENTS_PER_BATCH]
        self.events = self.events[MAX_EVENTS_PER_BATCH:]
        self.event_bytes -= sum(len(d) for _k, _s, d in sent)
        flows_out: list[dict] = []
        budget = MAX_FLOW_RECORDS_PER_BATCH
        while self.exports and budget > 0:
            export = self.exports[0]
            chunk = export.records[: min(_FLOW_CHUNK, budget)]
            export.records = export.records[len(chunk) :]
            if not export.records:
                self.exports.pop(0)
            flows_out.append(
                {
                    "exporter": export.exporter,
                    "flow_type": export.flow_type,
                    "sampling_rate": export.sampling_rate,
                    # One datagram is counted with its first chunk.
                    "packets": export.datagrams,
                    "records": chunk,
                }
            )
            export.datagrams = 0
            budget -= len(chunk)
            self.flow_records -= len(chunk)
        return events_out, flows_out

    def put_back(self, events: list[dict], flows: list[dict]) -> None:
        """Keep what a failed POST carried (within the bounds)."""
        kept_events = []
        for event in events:
            data = base64.b64decode(event["data"])
            kept_events.append((event["kind"], event["source"], data))
        self.events = kept_events + self.events
        self.event_bytes += sum(len(d) for _k, _s, d in kept_events)
        kept_exports = [
            _Export(f["exporter"], f["flow_type"], f["sampling_rate"], list(f["records"]), int(f["packets"]))
            for f in flows
        ]
        self.exports = kept_exports + self.exports
        self.flow_records += sum(len(e.records) for e in kept_exports)
        self._trim()

    def _trim(self) -> None:
        while len(self.events) > MAX_EVENTS or self.event_bytes > MAX_EVENT_BYTES_TOTAL:
            _k, _s, data = self.events.pop()
            self.event_bytes -= len(data)
            self.counts["relay_dropped"] += 1
        while self.flow_records > MAX_FLOW_RECORDS and self.exports:
            export = self.exports.pop()
            self.flow_records -= len(export.records)
            self.counts["relay_dropped"] += 1

    # Listeners -------------------------------------------------------------

    async def start(self, ports: dict[str, int], host: str = "0.0.0.0") -> list[str]:  # nosec B104 - devices at the site send here
        """Open a UDP listener for each kind with a port. Returns what
        listens (``kind:port``); a failed bind is logged and skipped."""
        loop = asyncio.get_running_loop()
        started = []
        for kind in KINDS:
            port = int(ports.get(kind) or 0)
            if port <= 0:
                continue
            try:
                transport, _ = await loop.create_datagram_endpoint(
                    functools.partial(_Listener, self, kind), local_addr=(host, port)
                )
            except OSError as exc:
                LOGGER.warning("remote poller: %s listener on UDP port %d failed: %s", kind, port, exc)
                continue
            self.transports.append(transport)
            started.append(f"{kind}:{port}")
            LOGGER.info("remote poller: %s listener on UDP port %d", kind, port)
        return started

    def close(self) -> None:
        for transport in self.transports:
            transport.close()
        self.transports = []


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, relay: Relay, kind: str) -> None:
        self.relay = relay
        self.kind = kind

    def datagram_received(self, data: bytes, addr: Any) -> None:
        source = self.relay.admit(str(addr[0]))
        if source is None or not data:
            return
        if self.kind in ("syslog", "trap"):
            self.relay.add_event(self.kind, source, data)
            return
        if self.kind == "netflow" and (len(data) < 4 or struct.unpack("!H", data[:2])[0] not in (5, 9, 10)):
            self.relay.counts["relay_undecoded"] += 1
            return
        try:
            self.relay.add_flow("sflow" if self.kind == "sflow" else "netflow", source, data)
        except Exception as exc:  # noqa: BLE001 - one bad datagram never stops the listener
            self.relay.counts["relay_undecoded"] += 1
            LOGGER.debug("remote poller: flow datagram from %s not decoded: %s", source, type(exc).__name__)
