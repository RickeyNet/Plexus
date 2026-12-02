"""The remote polling agent (docs/remote-pollers.md).

Runs at a remote site from the same code base and image as Plexus::

    python -m netcontrol.remote_poller --central-url https://plexus.example.com \\
        --token-file /run/secrets/poller_token

It has no database and keeps nothing about the inventory: each cycle it
asks central for its work (``GET /api/poller/v1/work``: its hosts, their
SNMP settings, the collection settings), polls the hosts due on their
effective interval (``netcontrol.poll_schedule``) and the hosts a manual
poll asked for, with the central poll's own collection
(``netcontrol.routes.monitoring._poll_target`` and ``_poll_host_monitoring``,
SNMP and ping, never SSH), and posts the results back
(``POST /api/poller/v1/results``). Central stores and evaluates them as its
own polls. Nothing connects to the agent.

* **Trust.** Every request goes through ``outbound_http.send_request``
  (no redirect, the address checked and pinned) and verifies central's
  certificate against the system CAs, or only against ``--ca-bundle``. There
  is no switch that turns verification off. An ``http://`` URL is refused
  unless ``PLEXUS_POLLER_ALLOW_HTTP`` is set (a lab). The token and the
  credentials are never logged.
* **Central unreachable.** The agent keeps polling with the last work it
  received and keeps the newest ``--buffer-per-host`` results of each host
  (older ones are dropped and counted). It tries central again after an
  exponential backoff with jitter and sends the buffer when it answers.
  Central stores only the newest result of each host, at the time it gets
  it.
* **Health memory.** The state-change checks (BGP peers seen established,
  neighbors seen up, HA roles, IPsec peers seen up, LACP members, spanning
  tree root) keep their memory in this process only; a restart of the agent
  forgets it, as a restart of central would without ``health_memory``.
  Central never evaluates these checks for the hosts a poller polls.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

import netcontrol.routes.monitoring as monitoring
import netcontrol.routes.state as state
from netcontrol import ipsec_health, poll_schedule
from netcontrol.remote_poller_protocol import (
    ALLOW_HTTP_ENV,
    MAX_RESULTS_BODY_BYTES,
    MAX_RESULTS_PER_BATCH,
    RESULTS_PATH,
    TOKEN_PREFIX,
    VERSION_HEADER,
    WORK_PATH,
    clean_settings,
    truthy,
)
from netcontrol.routes.outbound_http import delivery_error_text, send_request, tls_verify
from netcontrol.routes.vendor_alerts import backoff_delay
from netcontrol.telemetry import configure_logging
from netcontrol.version import APP_VERSION

LOGGER = configure_logging("plexus.remote_poller")

# Backoff after a failed contact with central: BACKOFF_BASE_SECONDS doubled
# per failure, at most BACKOFF_CAP_SECONDS, times a random 0.5 to 1.
BACKOFF_BASE_SECONDS = 5
BACKOFF_CAP_SECONDS = 300
# The largest work answer read.
MAX_WORK_BYTES = 32 * 1024 * 1024
# Room left in a results body for the envelope around the entries.
_BODY_MARGIN = 64 * 1024
DEFAULT_BUFFER_PER_HOST = 1
MAX_BUFFER_PER_HOST = 20
REQUEST_TIMEOUT_SECONDS = 30.0
# Error lines kept for the next report.
_ERRORS_KEPT = 5


class CentralError(Exception):
    """Central could not be reached or refused the request."""


class CentralRefusedError(CentralError):
    """401 / 403: a wrong or rotated token, a disabled poller, or plain HTTP."""


# ── Central client ───────────────────────────────────────────────────────────


Sender = Callable[..., Awaitable[httpx.Response]]


class CentralClient:
    """The two calls of the poller API, over ``outbound_http.send_request``."""

    def __init__(self, central_url: str, token: str, *, ca_pem: str = "", send: Sender = send_request) -> None:
        self.base = central_url.rstrip("/")
        self._token = token
        self._verify = tls_verify(True, ca_pem)
        self._send = send

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", VERSION_HEADER: APP_VERSION, "Accept": "application/json"}

    async def _request(self, method: str, path: str, *, body: bytes | None = None, max_bytes: int) -> dict:
        headers = self._headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self._send(
                method,
                self.base + path,
                content=body,
                headers=headers,
                verify=self._verify,
                timeout_s=REQUEST_TIMEOUT_SECONDS,
                max_bytes=max_bytes,
            )
        except Exception as exc:  # noqa: BLE001 - every transport failure is "unreachable"
            raise CentralError(delivery_error_text(exc, [self._token])) from None
        if response.status_code in (401, 403):
            raise CentralRefusedError(f"central refused the request ({response.status_code}): {_detail(response)}")
        if response.status_code >= 300:
            raise CentralError(f"central answered {response.status_code}: {_detail(response)}")
        try:
            data = response.json()
        except ValueError:
            raise CentralError("central answered something that is not JSON") from None
        if not isinstance(data, dict):
            raise CentralError("central answered something that is not a JSON object")
        return data

    async def get_work(self) -> dict:
        return await self._request("GET", WORK_PATH, max_bytes=MAX_WORK_BYTES)

    async def post_results(self, entries: list[dict], report: dict) -> dict:
        body = json.dumps({"agent": report, "results": entries}, default=str).encode("utf-8")
        return await self._request("POST", RESULTS_PATH, body=body, max_bytes=1024 * 1024)


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except Exception:  # noqa: BLE001 - only for the log line
        return ""
    if isinstance(detail, dict):
        detail = detail.get("message")
    return str(detail or "")[:200]


# ── Result buffer ────────────────────────────────────────────────────────────


class ResultBuffer:
    """The results not yet sent: the newest ``per_host`` of each host. An
    older one pushed out is dropped and counted."""

    def __init__(self, per_host: int = DEFAULT_BUFFER_PER_HOST) -> None:
        self.per_host = max(1, min(MAX_BUFFER_PER_HOST, int(per_host)))
        self._entries: dict[int, list[dict]] = {}
        self.dropped = 0

    def __len__(self) -> int:
        return sum(len(rows) for rows in self._entries.values())

    def add(self, entry: dict) -> None:
        rows = self._entries.setdefault(int(entry["host_id"]), [])
        rows.append(entry)
        rows.sort(key=lambda e: float(e["polled_at"]))
        while len(rows) > self.per_host:
            rows.pop(0)
            self.dropped += 1

    def take(self) -> list[dict]:
        """Every buffered entry, oldest first; the buffer is emptied."""
        entries = sorted((e for rows in self._entries.values() for e in rows), key=lambda e: float(e["polled_at"]))
        self._entries.clear()
        return entries

    def put_back(self, entries: list[dict]) -> None:
        for entry in entries:
            self.add(entry)


def batches(entries: list[dict], max_count: int = MAX_RESULTS_PER_BATCH, max_bytes: int = MAX_RESULTS_BODY_BYTES):
    """``(batches, too large)``: the entries in POSTs of at most
    ``max_count`` entries and ``max_bytes`` of body, and how many entries
    were dropped because one alone is larger than a body may be."""
    limit = max_bytes - _BODY_MARGIN
    out: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    too_large = 0
    for entry in entries:
        entry_size = len(json.dumps(entry, default=str).encode("utf-8")) + 1
        if entry_size > limit:
            too_large += 1
            continue
        if current and (len(current) >= max_count or size + entry_size > limit):
            out.append(current)
            current, size = [], 0
        current.append(entry)
        size += entry_size
    if current:
        out.append(current)
    return out, too_large


# ── Work ─────────────────────────────────────────────────────────────────────


def parse_work(data: dict) -> tuple[dict[str, Any], list[tuple[dict, dict]], set[int]]:
    """``(settings, [(host, snmp config)], poll-now host ids)`` of a work
    answer. A host entry of the wrong shape is skipped."""
    settings = clean_settings(data.get("settings"))
    maps_raw = data.get("oid_maps")
    oid_maps: dict = maps_raw if isinstance(maps_raw, dict) else {}
    hosts: list[tuple[dict, dict]] = []
    hosts_raw = data.get("hosts")
    raw_hosts: list = hosts_raw if isinstance(hosts_raw, list) else []
    for raw in raw_hosts:
        if not isinstance(raw, dict):
            continue
        host_id, address, interval = raw.get("id"), raw.get("ip_address"), raw.get("poll_interval_seconds")
        if not isinstance(host_id, int) or isinstance(host_id, bool) or not isinstance(address, str) or not address:
            continue
        if not isinstance(interval, int) or isinstance(interval, bool) or interval <= 0:
            continue
        device_type = str(raw.get("device_type") or "cisco_ios")
        map_raw = oid_maps.get(device_type)
        oid_map: dict = map_raw if isinstance(map_raw, dict) else {}
        host = {
            "id": host_id,
            "hostname": str(raw.get("hostname") or address),
            "ip_address": address,
            "device_type": device_type,
            "fdm_api_enabled": bool(raw.get("fdm_api_enabled")),
            monitoring._EFFECTIVE_INTERVAL_KEY: poll_schedule.clamp_interval(
                interval, poll_schedule.floor_of(settings)
            ),
            monitoring._REMOTE_OID_MAP_KEY: {str(k): str(v) for k, v in oid_map.items() if isinstance(v, str)},
        }
        snmp_raw = raw.get("snmp")
        snmp: dict = snmp_raw if isinstance(snmp_raw, dict) else {"enabled": False}
        hosts.append((host, snmp))
    now_raw = data.get("poll_now")
    raw_now: list = now_raw if isinstance(now_raw, list) else []
    poll_now = {int(h) for h in raw_now if isinstance(h, int) and not isinstance(h, bool)}
    return settings, hosts, poll_now


def apply_settings(settings: dict[str, Any]) -> None:
    """The collection settings central sent become this process's monitoring
    settings (the collection reads ``state.MONITORING_CONFIG``)."""
    state.MONITORING_CONFIG = {**state.MONITORING_DEFAULTS, **settings}


# ── The agent ────────────────────────────────────────────────────────────────


class Agent:
    """One remote poller. ``run_cycle`` contacts central when its backoff
    allows, polls the hosts due and sends the results; it returns how long
    to sleep before the next cycle."""

    def __init__(
        self,
        client: CentralClient,
        *,
        buffer_per_host: int = DEFAULT_BUFFER_PER_HOST,
        clock: Callable[[], float] = time.time,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.client = client
        self.buffer = ResultBuffer(buffer_per_host)
        self.schedule = poll_schedule.PollSchedule()
        self.clock = clock
        self.jitter = jitter
        self.settings: dict[str, Any] = {}
        self.hosts: list[tuple[dict, dict]] = []
        self.poll_now: set[int] = set()
        self.have_work = False
        self.failures = 0
        self.next_contact = float("-inf")
        self.counts = {"polled": 0, "poll_errors": 0, "sent": 0, "too_large": 0}
        self.errors: list[str] = []

    # Central ---------------------------------------------------------------

    def _failed(self, exc: Exception, now: float) -> None:
        self.failures += 1
        delay = backoff_delay(self.failures, BACKOFF_BASE_SECONDS, BACKOFF_CAP_SECONDS) * (0.5 + self.jitter() / 2)
        self.next_contact = now + delay
        text = str(exc)
        self.errors = [*self.errors, text][-_ERRORS_KEPT:]
        level = logging.ERROR if isinstance(exc, CentralRefusedError) else logging.WARNING
        LOGGER.log(level, "remote poller: %s; trying again in %.0f s", text, delay)

    def _succeeded(self) -> None:
        if self.failures:
            LOGGER.info("remote poller: central answers again after %d failed attempts", self.failures)
        self.failures = 0
        self.next_contact = float("-inf")

    async def fetch_work(self, now: float) -> bool:
        try:
            data = await self.client.get_work()
        except CentralError as exc:
            self._failed(exc, now)
            return False
        self.settings, self.hosts, poll_now = parse_work(data)
        self.poll_now |= poll_now
        self.have_work = True
        apply_settings(self.settings)
        self._succeeded()
        return True

    def report(self) -> dict:
        counts = {**self.counts, "buffered": len(self.buffer), "dropped": self.buffer.dropped, "hosts": len(self.hosts)}
        return {"counts": counts, "errors": list(self.errors)}

    async def send(self, now: float) -> bool:
        """Send the buffer (an empty POST is the heartbeat). On a failure
        the unsent entries go back to the buffer."""
        entries = self.buffer.take()
        groups, too_large = batches(entries)
        self.counts["too_large"] += too_large
        for index, group in enumerate(groups or [[]]):
            try:
                await self.client.post_results(group, self.report())
            except CentralError as exc:
                self.buffer.put_back([e for rest in groups[index:] for e in rest])
                self._failed(exc, now)
                return False
            self.counts["sent"] += len(group)
        self.errors = []
        self._succeeded()
        return True

    # Polling ---------------------------------------------------------------

    def due_hosts(self, now: float) -> list[tuple[dict, dict]]:
        """The hosts due on their effective interval, and the hosts a manual
        poll asked for (polled now whatever their schedule)."""
        intervals = {int(h["id"]): float(h[monitoring._EFFECTIVE_INTERVAL_KEY]) for h, _snmp in self.hosts}
        self.schedule.forget(intervals)
        due = set(poll_schedule.due_host_ids(intervals, self.schedule.last_polled, now))
        asked = self.poll_now & set(intervals)
        self.poll_now -= asked
        chosen = []
        for host, snmp in self.hosts:
            host_id = int(host["id"])
            if host_id in asked:
                chosen.append((host, snmp))
            elif host_id in due and not monitoring._poll_backoff_should_skip(host_id):
                chosen.append((host, snmp))
        # Polled now, or skipped by the backoff: next due one interval later.
        self.schedule.mark(due | asked, now)
        return chosen

    async def poll(self, targets: list[tuple[dict, dict]], now: float) -> None:
        """Poll the targets as the central sweep does (``_poll_target``) and
        buffer each result with its poll time."""
        if not targets:
            return
        sem = asyncio.Semaphore(int(self.settings.get("poll_concurrency") or 16))
        timeout = float(self.settings.get("per_host_timeout_seconds") or 90)
        tasks = [monitoring._poll_target(host, {}, snmp, sem, timeout) for host, snmp in targets]
        for host, result, error, _joined in await asyncio.gather(*tasks):
            if error is not None or result is None:
                self.counts["poll_errors"] += 1
                monitoring._poll_backoff_record(int(host["id"]), ok=False)
                reason = delivery_error_text(error) if error is not None else "no result"
                LOGGER.warning("remote poller: poll of %s failed: %s", host.get("hostname"), reason)
                continue
            monitoring._poll_backoff_record(int(host["id"]), ok=True)
            self.counts["polled"] += 1
            self.buffer.add({"host_id": int(host["id"]), "polled_at": now, "result": result})

    def sleep_seconds(self, now: float) -> float:
        """Until the first host is due (``poll_schedule``), or until central
        may be tried again; at least ``poll_schedule.MIN_WAKE_SECONDS``."""
        if not self.have_work:
            wait = max(0.0, self.next_contact - now)
            return max(float(poll_schedule.MIN_WAKE_SECONDS), min(wait, float(BACKOFF_CAP_SECONDS)))
        global_interval = float(self.settings.get("interval_seconds") or 300)
        floor = poll_schedule.floor_of(self.settings)
        intervals = {int(h["id"]): float(h[monitoring._EFFECTIVE_INTERVAL_KEY]) for h, _snmp in self.hosts}
        shortest = poll_schedule.wake_interval(global_interval, intervals.values(), floor)
        to_next = poll_schedule.seconds_to_next_due(intervals, self.schedule.last_polled, now)
        sleep = poll_schedule.sleep_before_sweep(shortest, to_next)
        if self.failures:
            sleep = min(sleep, max(float(poll_schedule.MIN_WAKE_SECONDS), self.next_contact - now))
        return sleep

    async def run_cycle(self) -> float:
        now = self.clock()
        if now >= self.next_contact:
            await self.fetch_work(now)
        if self.have_work and self.settings.get("enabled", True):
            await self.poll(self.due_hosts(now), now)
        if now >= self.next_contact:
            await self.send(now)
        return self.sleep_seconds(self.clock())

    async def run_forever(self) -> None:
        LOGGER.info("remote poller %s: central %s", APP_VERSION, self.client.base)
        while True:
            try:
                sleep = await self.run_cycle()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one bad cycle must not stop the agent
                LOGGER.warning("remote poller: cycle failed: %s", delivery_error_text(exc))
                sleep = float(BACKOFF_BASE_SECONDS)
            await asyncio.sleep(sleep)


# ── Entry point ──────────────────────────────────────────────────────────────


async def _no_configured_peers(_host_id: int) -> dict:
    """The agent has no configuration backups: no IPsec peer is known from
    a configuration (``ipsec_health.CONFIGURED_PEERS``)."""
    return {}


def prepare_process() -> None:
    """This process has no database: every database call fails at once
    (and the reads that need one are skipped by the collection)."""
    import routes.database as db

    db.APP_DATABASE_URL = ""
    ipsec_health.CONFIGURED_PEERS = _no_configured_peers


def read_token(token_file: str, env_token: str) -> str:
    """The token from ``token_file``, else from the environment variable."""
    if token_file:
        with open(token_file, encoding="utf-8") as handle:
            token = handle.read().strip()
    else:
        token = (env_token or "").strip()
    if not token.startswith(TOKEN_PREFIX):
        raise SystemExit("remote poller: no poller token (expected one starting with plx_poller_)")
    return token


def check_url(url: str, allow_http: bool) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise SystemExit("remote poller: --central-url must be an https:// URL")
    if parts.scheme == "http" and not allow_http:
        raise SystemExit(f"remote poller: an http:// central URL is refused unless {ALLOW_HTTP_ENV}=1 (labs only)")
    return url.strip()


def build_parser() -> argparse.ArgumentParser:
    env = os.environ
    parser = argparse.ArgumentParser(prog="python -m netcontrol.remote_poller", description=__doc__.split("\n\n")[0])
    parser.add_argument("--central-url", default=env.get("PLEXUS_CENTRAL_URL", ""), help="https://… of central")
    parser.add_argument(
        "--token-file",
        default=env.get("PLEXUS_POLLER_TOKEN_FILE", ""),
        help="file holding the poller token (else PLEXUS_POLLER_TOKEN)",
    )
    parser.add_argument(
        "--ca-bundle",
        default=env.get("PLEXUS_POLLER_CA_BUNDLE", ""),
        help="PEM file of the CA(s) to trust for central instead of the system CAs",
    )
    parser.add_argument(
        "--buffer-per-host",
        type=int,
        default=int(env.get("PLEXUS_POLLER_BUFFER_PER_HOST", DEFAULT_BUFFER_PER_HOST)),
        help=f"results kept per host while central is unreachable (1 to {MAX_BUFFER_PER_HOST})",
    )
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    url = check_url(args.central_url, truthy(os.getenv(ALLOW_HTTP_ENV)))
    token = read_token(args.token_file, os.getenv("PLEXUS_POLLER_TOKEN", ""))
    ca_pem = ""
    if args.ca_bundle:
        with open(args.ca_bundle, encoding="utf-8") as handle:
            ca_pem = handle.read()
    prepare_process()
    agent = Agent(CentralClient(url, token, ca_pem=ca_pem), buffer_per_host=args.buffer_per_host)
    if args.once:
        asyncio.run(agent.run_cycle())
        return 0 if not agent.failures else 1
    try:
        asyncio.run(agent.run_forever())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
