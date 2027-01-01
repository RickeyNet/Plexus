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
* **Probes and path tests.** The work also lists the synthetic probes and
  path tests central gave this poller (``poller_id``). The agent runs each
  on its interval with central's own check code
  (``netcontrol.synthetic_probes.run_check``, ``netcontrol.path_tests.trace``,
  behind this machine's outbound address check), in tasks of their own so
  a slow traceroute never delays a poll, and sends the results with the
  next results POST (``probe_results``, ``path_runs``); central stores and
  alerts on them as its own checks.
* **Syslog, traps and flows.** With a listener port given, the agent
  receives them at the site from its hosts and relays them
  (``netcontrol.remote_poller_relay``).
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
from netcontrol import (
    custom_oids,
    device_definitions,
    health_checks,
    ipsec_health,
    path_tests,
    poll_schedule,
    synthetic_probes,
)
from netcontrol.remote_poller_protocol import (
    ALLOW_HTTP_ENV,
    MAX_BUFFER_PER_HOST,
    MAX_RESULTS_BODY_BYTES,
    MAX_RESULTS_PER_BATCH,
    RESULTS_PATH,
    TOKEN_PREFIX,
    VERSION_HEADER,
    WORK_PATH,
    clean_settings,
    truthy,
)
from netcontrol.remote_poller_relay import KINDS as RELAY_KINDS, Relay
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
REQUEST_TIMEOUT_SECONDS = 30.0
# Error lines kept for the next report.
_ERRORS_KEPT = 5
# Probe checks and path test runs waiting to be sent, at most (the oldest
# are dropped past it), and probe checks running at once.
MAX_PENDING_CHECKS = 2000
CHECK_CONCURRENCY = 20
# While relayed events or check results wait, the agent sends at least this
# often.
RELAY_FLUSH_SECONDS = 10.0
MAX_RELAY_POSTS_PER_CYCLE = 10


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

    async def post_results(self, entries: list[dict], report: dict, extras: dict | None = None) -> dict:
        """``extras``: ``probe_results``, ``path_runs``, ``events``, ``flows``."""
        body = json.dumps({"agent": report, "results": entries, **(extras or {})}, default=str).encode("utf-8")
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


def _custom_entries(raw: Any) -> list:
    """The custom OID entries central sent for a host (``custom_oids``
    entries as stored); none when they do not validate."""
    if raw is None:
        return []
    try:
        return custom_oids.parse_entries(raw, most=custom_oids.MAX_OIDS_PER_HOST)
    except ValueError:
        return []


def _health_plans(raw: Any) -> dict[str, tuple]:
    """The health plan central sent for each device type that has a device
    definition (the work's ``health_tables``), compiled with the validator
    a definition file goes through. One that is refused (a reader this
    version does not have, a limit, a wrong value) is logged and left out:
    its hosts read the plan this version has for their device type."""
    plans: dict[str, tuple] = {}
    if not isinstance(raw, dict):
        return plans
    for device_type, plan in list(raw.items())[: device_definitions.MAX_DEFINITIONS]:
        try:
            plans[str(device_type)] = device_definitions.compile_remote_plan(plan)
        except device_definitions.DefinitionError as exc:
            LOGGER.warning("remote poller: health plan of device type %s refused: %s", str(device_type)[:64], exc)
        except Exception as exc:  # a plan must never stop the work of the other hosts
            LOGGER.warning(
                "remote poller: health plan of device type %s not read: %s", str(device_type)[:64], type(exc).__name__
            )
    return plans


def parse_work(data: dict) -> tuple[dict[str, Any], list[tuple[dict, dict]], set[int]]:
    """``(settings, [(host, snmp config)], poll-now host ids)`` of a work
    answer. A host entry of the wrong shape is skipped."""
    settings = clean_settings(data.get("settings"))
    maps_raw = data.get("oid_maps")
    oid_maps: dict = maps_raw if isinstance(maps_raw, dict) else {}
    health_plans = _health_plans(data.get("health_tables"))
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
            custom_oids.REMOTE_ENTRIES_KEY: _custom_entries(raw.get("custom_oids")),
        }
        if device_type in health_plans:
            host[health_checks.REMOTE_PLAN_KEY] = health_plans[device_type]
        snmp_raw = raw.get("snmp")
        snmp: dict = snmp_raw if isinstance(snmp_raw, dict) else {"enabled": False}
        hosts.append((host, snmp))
    now_raw = data.get("poll_now")
    raw_now: list = now_raw if isinstance(now_raw, list) else []
    poll_now = {int(h) for h in raw_now if isinstance(h, int) and not isinstance(h, bool)}
    return settings, hosts, poll_now


_PROBE_KEYS = ("probe_type", "target", "port", "interval_seconds", "timeout_seconds", "options", "credential")
_TEST_KEYS = ("protocol", "target", "port", "max_hops", "interval_seconds")


def parse_checks(data: dict) -> tuple[list[dict], list[dict]]:
    """``(probes, path tests)`` of a work answer; an entry of the wrong
    shape is skipped."""

    def entries(key: str, fields: tuple[str, ...], kinds: tuple[str, ...]) -> list[dict]:
        raw = data.get(key)
        out = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            check_id, interval = item.get("id"), item.get("interval_seconds")
            if not isinstance(check_id, int) or isinstance(check_id, bool):
                continue
            if not isinstance(interval, int) or isinstance(interval, bool) or interval <= 0:
                continue
            kind = item.get(fields[0])
            if kind not in kinds or not isinstance(item.get("target"), str):
                continue
            entry = {"id": check_id, "name": str(item.get("name") or check_id)}
            entry.update({k: item.get(k) for k in fields})
            out.append(entry)
        return out

    probes = entries("probes", _PROBE_KEYS, synthetic_probes.PROBE_TYPES)
    for probe in probes:
        probe["options"] = probe.get("options") if isinstance(probe.get("options"), dict) else {}
        timeout = probe.get("timeout_seconds")
        probe["timeout_seconds"] = timeout if isinstance(timeout, int) and not isinstance(timeout, bool) else 5
    tests = [
        {**t, "max_hops": t["max_hops"] if isinstance(t.get("max_hops"), int) else 30}
        for t in entries("path_tests", _TEST_KEYS, path_tests.PROTOCOLS)
    ]
    return probes, tests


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
        relay: Relay | None = None,
    ) -> None:
        self.client = client
        self.relay = relay
        self.probes: list[dict] = []
        self.path_tests: list[dict] = []
        # (kind, id) -> when its last check started.
        self.check_started: dict[tuple[str, int], float] = {}
        self.probe_results: list[dict] = []
        self.path_runs: list[dict] = []
        self.check_tasks: set[asyncio.Task] = set()
        self._check_slots: asyncio.Semaphore | None = None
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
        self.counts = {"polled": 0, "poll_errors": 0, "sent": 0, "too_large": 0, "checks_run": 0, "checks_dropped": 0}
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
        self.probes, self.path_tests = parse_checks(data)
        self.poll_now |= poll_now
        if self.relay is not None:
            self.relay.set_sources(str(h["ip_address"]) for h, _snmp in self.hosts)
        self.have_work = True
        apply_settings(self.settings)
        self._succeeded()
        return True

    def report(self) -> dict:
        counts = {**self.counts, "buffered": len(self.buffer), "dropped": self.buffer.dropped, "hosts": len(self.hosts)}
        counts["checks"] = len(self.probes) + len(self.path_tests)
        if self.relay is not None:
            counts.update(self.relay.counts)
        return {"counts": counts, "errors": list(self.errors)}

    def _take_extras(self) -> dict:
        """What a POST carries besides the poll results; emptied here."""
        extras: dict[str, list] = {}
        if self.probe_results:
            extras["probe_results"], self.probe_results = self.probe_results, []
        if self.path_runs:
            extras["path_runs"], self.path_runs = self.path_runs, []
        if self.relay is not None and len(self.relay):
            events, flows = self.relay.take()
            if events:
                extras["events"] = events
            if flows:
                extras["flows"] = flows
        return extras

    def _put_back_extras(self, extras: dict) -> None:
        self.probe_results = extras.get("probe_results", []) + self.probe_results
        self.path_runs = extras.get("path_runs", []) + self.path_runs
        self._trim_checks()
        if self.relay is not None and (extras.get("events") or extras.get("flows")):
            self.relay.put_back(extras.get("events", []), extras.get("flows", []))

    def _trim_checks(self) -> None:
        for name in ("probe_results", "path_runs"):
            pending = getattr(self, name)
            if len(pending) > MAX_PENDING_CHECKS:
                self.counts["checks_dropped"] += len(pending) - MAX_PENDING_CHECKS
                setattr(self, name, pending[-MAX_PENDING_CHECKS:])

    async def send(self, now: float) -> bool:
        """Send the buffer (an empty POST is the heartbeat), the check
        results and the relayed events and flows. On a failure the unsent
        entries go back to their buffers."""
        entries = self.buffer.take()
        groups, too_large = batches(entries)
        self.counts["too_large"] += too_large
        for index, group in enumerate(groups or [[]]):
            extras = self._take_extras()
            try:
                await self.client.post_results(group, self.report(), extras)
            except CentralError as exc:
                self.buffer.put_back([e for rest in groups[index:] for e in rest])
                self._put_back_extras(extras)
                self._failed(exc, now)
                return False
            self.counts["sent"] += len(group)
        # Relayed data left over a full POST goes in POSTs of its own (a few
        # per cycle: what keeps arriving waits for the next one).
        for _ in range(MAX_RELAY_POSTS_PER_CYCLE):
            if self.relay is None or not len(self.relay):
                break
            extras = self._take_extras()
            try:
                await self.client.post_results([], self.report(), extras)
            except CentralError as exc:
                self._put_back_extras(extras)
                self._failed(exc, now)
                return False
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
            elif host_id in due:
                if not monitoring._poll_backoff_should_skip(host_id):
                    chosen.append((host, snmp))
                else:
                    # Skipped by the backoff: sent as a failed poll, as central stores one.
                    self._buffer_failed(host_id, monitoring._backoff_skip_text(host_id), now)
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
                # The poll did not happen: sent as a failed poll, so central
                # counts it towards down detection and SLA.
                text = monitoring.poll_failure_text(error) if error is not None else "Poll failed (no result)"
                self._buffer_failed(int(host["id"]), text, now)
                continue
            monitoring._poll_backoff_record(int(host["id"]), ok=True)
            self.counts["polled"] += 1
            self.buffer.add({"host_id": int(host["id"]), "polled_at": now, "result": result})

    # Probes and path tests ----------------------------------------------

    def due_checks(self, now: float) -> list[tuple[str, dict]]:
        """The probes and path tests due on their interval (each marked
        started now); a check still running is not started again."""
        running = {task.get_name() for task in self.check_tasks}
        live = {("probe", int(p["id"])) for p in self.probes} | {("path", int(t["id"])) for t in self.path_tests}
        for key in list(self.check_started):
            if key not in live:
                del self.check_started[key]
        due = []
        for kind, checks in (("probe", self.probes), ("path", self.path_tests)):
            for check in checks:
                key = (kind, int(check["id"]))
                last = self.check_started.get(key)
                if f"{kind}-{key[1]}" in running:
                    continue
                if last is None or now - last >= float(check["interval_seconds"]):
                    self.check_started[key] = now
                    due.append((kind, check))
        return due

    def start_checks(self, now: float) -> list[asyncio.Task]:
        """Start a task for each due check; returns the tasks."""
        if self._check_slots is None:
            self._check_slots = asyncio.Semaphore(CHECK_CONCURRENCY)
        started = []
        for kind, check in self.due_checks(now):
            run = self._run_probe(check) if kind == "probe" else self._run_path_test(check)
            task = asyncio.create_task(run, name=f"{kind}-{check['id']}")
            self.check_tasks.add(task)
            task.add_done_callback(self.check_tasks.discard)
            started.append(task)
        return started

    async def _run_probe(self, probe: dict) -> None:
        slots = self._check_slots or asyncio.Semaphore(CHECK_CONCURRENCY)
        async with slots:
            result = await synthetic_probes.run_check(
                probe, icmp_privileged=bool(self.settings.get("icmp_privileged", False))
            )
        expires = result.get("cert_expires_at")
        result = {**result, "cert_expires_at": expires.isoformat() if expires is not None else None}
        self.probe_results.append({"probe_id": int(probe["id"]), "checked_at": self.clock(), "result": result})
        self.counts["checks_run"] += 1
        self._trim_checks()

    async def _run_path_test(self, test: dict) -> None:
        # Imported here: the path test routes import the API's modules.
        from netcontrol.routes.net_guard import OutboundRequestError
        from netcontrol.routes.path_tests import _resolve_target

        started = self.clock()
        try:
            address = await asyncio.to_thread(_resolve_target, str(test["target"]))
        except OutboundRequestError as exc:
            result = path_tests.TraceResult(error=f"Target refused by the outbound address check: {exc}")
        else:
            port = test.get("port")
            result = await path_tests.trace(
                path_tests.TraceRequest(
                    address=address,
                    protocol=str(test["protocol"]),
                    port=int(port) if isinstance(port, int) else None,
                    max_hops=int(test["max_hops"]),
                )
            )
        self.path_runs.append(
            {
                "test_id": int(test["id"]),
                "started_at": started,
                "hops": result.hops,
                "reached": result.reached,
                "error": result.error,
            }
        )
        self.counts["checks_run"] += 1
        self._trim_checks()

    async def wait_checks(self) -> None:
        """Wait for the running checks (tests, and the end of ``--once``)."""
        if self.check_tasks:
            await asyncio.gather(*list(self.check_tasks), return_exceptions=True)

    def _buffer_failed(self, host_id: int, error: str, now: float) -> None:
        self.buffer.add({"host_id": host_id, "polled_at": now, "result": monitoring.failed_poll_result(host_id, error)})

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
        to_check = self._seconds_to_next_check(now)
        if to_check is not None:
            sleep = min(sleep, max(1.0, to_check))
        if self.probe_results or self.path_runs or (self.relay is not None and len(self.relay)):
            sleep = min(sleep, RELAY_FLUSH_SECONDS)
        elif self.relay is not None and self.relay.transports:
            # Listening: what arrives waits at most this long.
            sleep = min(sleep, RELAY_FLUSH_SECONDS)
        if self.failures:
            sleep = min(sleep, max(float(poll_schedule.MIN_WAKE_SECONDS), self.next_contact - now))
        return sleep

    def _seconds_to_next_check(self, now: float) -> float | None:
        waits = []
        for kind, checks in (("probe", self.probes), ("path", self.path_tests)):
            for check in checks:
                last = self.check_started.get((kind, int(check["id"])))
                waits.append(0.0 if last is None else last + float(check["interval_seconds"]) - now)
        return max(0.0, min(waits)) if waits else None

    async def run_cycle(self) -> float:
        now = self.clock()
        if now >= self.next_contact:
            await self.fetch_work(now)
        if self.have_work and self.settings.get("enabled", True):
            self.start_checks(now)
            await self.poll(self.due_hosts(now), now)
        if now >= self.next_contact:
            await self.send(now)
        return self.sleep_seconds(self.clock())

    async def run_forever(self, relay_ports: dict[str, int] | None = None) -> None:
        LOGGER.info("remote poller %s: central %s", APP_VERSION, self.client.base)
        if self.relay is not None and relay_ports:
            await self.relay.start(relay_ports)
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
    for kind in RELAY_KINDS:
        variable = f"PLEXUS_POLLER_{kind.upper()}_PORT"
        parser.add_argument(
            f"--{kind}-port",
            type=int,
            default=int(env.get(variable, 0) or 0),
            help=f"UDP port to receive {kind} from the poller's hosts and relay to central (0: off; {variable})",
        )
    parser.add_argument("--job-certificate", help="public certificate for this run's job key (default: jobs off)")
    parser.add_argument("--once", action="store_true", help="run one cycle and exit")
    return parser


async def _once(agent: Agent) -> None:
    """One cycle, then the checks it started, then their results sent."""
    await agent.run_cycle()
    if agent.check_tasks:
        await agent.wait_checks()
        await agent.send(agent.clock())


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    url = check_url(args.central_url, truthy(os.getenv(ALLOW_HTTP_ENV)))
    token = read_token(args.token_file, os.getenv("PLEXUS_POLLER_TOKEN", ""))
    ca_pem = ""
    if args.ca_bundle:
        with open(args.ca_bundle, encoding="utf-8") as handle:
            ca_pem = handle.read()
    prepare_process()
    relay_ports = {kind: int(getattr(args, f"{kind}_port") or 0) for kind in RELAY_KINDS}
    agent = Agent(
        CentralClient(url, token, ca_pem=ca_pem),
        buffer_per_host=args.buffer_per_host,
        relay=Relay() if any(relay_ports.values()) else None,
    )
    if args.once:
        asyncio.run(_once(agent))
        return 0 if not agent.failures else 1
    async def run():
        jobs = None
        if args.job_certificate:
            from netcontrol.job_channel import job_loop

            jobs = asyncio.create_task(job_loop(url, token, args.job_certificate, ca_pem))
        try:
            await agent.run_forever(relay_ports)
        finally:
            if jobs:
                jobs.cancel()
                await asyncio.gather(jobs, return_exceptions=True)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
