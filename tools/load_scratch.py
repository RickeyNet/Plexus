#!/usr/bin/env python3
"""Fill a scratch Plexus database with an invented company of any size and keep load on it.

It adds the devices asked for, then stores poll results, syslog messages,
flow records, a vendor API's collections and cloud discoveries with the code
a running Plexus stores them with. Only the reading of a device is invented:

- polls: the monitoring sweep itself (``_run_monitoring_poll_once``), with
  the SNMP / SSH / ping read of one device replaced by ``poll_reading``;
- syslog and NetFlow: datagrams handed to the receivers' own protocol
  objects (source allowlist, rate limit, queue, decoder, batch writer), with
  no socket opened;
- API devices: raw Meraki collections, normalized and stored as a collection
  is, their devices imported as hosts monitored from the source;
- cloud resources: AWS discoveries stored as the scheduled discovery does.

The database comes from ``PLEXUS_LOAD_PG_URL`` and never from
``APP_DATABASE_URL``. Its name must have the word ``scratch`` in it
(``plexus_scratch``), and it must hold no host this tool did not make. A run
that was stopped continues when it is started again: devices already there are
kept and the missing ones added. Nothing is ever deleted.

Not run: the app's flow roll-up and retention loops (and, without
``--simulate``, the metric and history roll-ups). Rows are only added, never
rolled up or expired, so over a long run ``database_mb`` is larger than a real
server's, which trims old rows. Use it for the rate of growth, not for the
size after a retention period. ``--simulate`` runs the metric and history
roll-ups, the SLA pass and the baselines, but still no flow roll-up or retention.

The app writes its session key file (``APP_SESSION_KEY_FILE``, default in the
repository root; git ignores it) when this runs from a checkout. Point that
variable somewhere else, or delete the file afterwards.

    PLEXUS_LOAD_PG_URL=postgresql://plexus@127.0.0.1:5432/plexus_scratch \\
        python tools/load_scratch.py --switches 40 --routers 5 --firewalls 5 \\
        --access-points 20 --ping-only 10 --api-devices 10 --cloud-resources 10 \\
        --syslog-rate 50 --flow-rate 200 --duration 60

Prints a JSON report. Exit codes: 0 ran, 2 refused or could not run.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import json
import logging
import math
import os
import re
import struct
import sys
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

URL_VARIABLE = "PLEXUS_LOAD_PG_URL"
HOST_PREFIX = "load-"
# 198.18.0.0/15 is reserved for testing network devices (RFC 2544), so no
# real device answers there. Polled devices count up, API devices down.
NETWORK = ipaddress.ip_network("198.18.0.0/15")
MAX_HOSTS = NETWORK.num_addresses - 2
HOSTS_PER_GROUP = 250
DEVICES_PER_ORG = 1000
DEVICES_PER_SITE = 20
RESOURCES_PER_ACCOUNT = 1000
RESOURCES_PER_VPC = 100
CREATE_CONCURRENCY = 8
FLOWS_PER_DATAGRAM = 30  # the most a NetFlow v5 datagram holds
# The counters start here, so they keep rising over a restart of the tool.
COUNTERS_SINCE = 1_767_225_600  # 2026-01-01T00:00:00Z
STATE_SECONDS = 900  # how long an invented outage or port flap lasts
LOAD_USER = "load test"  # created_by of the sources this tool makes
LOCK_KEY = 0x504C4F4144  # one run per database at a time


class LoadError(Exception):
    """The tool refuses to run, or cannot (exit code 2)."""


@dataclass(frozen=True)
class Kind:
    """A polled device type: its hostname part, group name, Plexus device
    type, its interfaces as ``(name, count, speed in Mbit/s)``, and how many
    of them are unused (shut down)."""

    key: str
    label: str
    device_type: str
    ports: tuple[tuple[str, int, int], ...] = ()
    unused: int = 0


KINDS = {
    "switches": Kind(
        "sw48", "Switches", "cisco_ios", (("GigabitEthernet1/0/", 48, 1000), ("TenGigabitEthernet1/1/", 4, 10_000)), 14
    ),
    "routers": Kind("rtr", "Routers", "cisco_xe", (("GigabitEthernet0/0/", 8, 1000),), 2),
    "firewalls": Kind("fw", "Firewalls", "cisco_ftd", (("Ethernet1/", 12, 10_000),), 3),
    "access_points": Kind(
        "ap", "Access points", "cisco_ios", (("Dot11Radio", 2, 1200), ("GigabitEthernet0/", 1, 1000))
    ),
    "ping_only": Kind("ping", "Ping only", "icmp_only"),
}
API_KEY = "api"
_KIND_OF = {kind.key: kind for kind in KINDS.values()}


@dataclass(frozen=True)
class Plan:
    """What one run makes: the devices, the rates per second and the times."""

    switches: int = 0
    routers: int = 0
    firewalls: int = 0
    access_points: int = 0
    ping_only: int = 0
    api_devices: int = 0
    cloud_resources: int = 0
    syslog_rate: float = 0.0
    flow_rate: float = 0.0
    duration: float = 60.0
    poll_interval: float = 300.0
    collect_interval: float = 3600.0
    simulate: float = 0.0

    def check(self) -> None:
        for name, value in vars(self).items():
            if not math.isfinite(value) or value < 0:
                raise LoadError(f"{name} must be a number, 0 or more")
        if self.poll_interval <= 0 or self.collect_interval <= 0:
            raise LoadError("the poll and collect intervals must be more than 0 seconds")
        hosts = sum(getattr(self, name) for name in KINDS) + self.api_devices
        if hosts > MAX_HOSTS:
            raise LoadError(f"{hosts} devices do not fit in {NETWORK}, which holds {MAX_HOSTS}")
        if self.syslog_rate and not self.switches + self.routers + self.firewalls + self.access_points:
            raise LoadError("syslog messages need a switch, router, firewall or access point to come from")
        if self.flow_rate and not self.routers + self.firewalls:
            raise LoadError("flow records need a router or firewall to come from")


# ── Which database ───────────────────────────────────────────────────────────


def check_name(name: str) -> None:
    """Refuse a database whose name lacks the word ``scratch``."""
    if "scratch" not in re.split(r"[^a-z0-9]+", name.lower()):
        raise LoadError(
            f"refusing to run against database {name!r}: its name must have the word 'scratch' in it, "
            "such as plexus_scratch"
        )


def scratch_url() -> str:
    url = os.environ.get(URL_VARIABLE, "").strip()
    if not url:
        raise LoadError(f"set {URL_VARIABLE} to postgresql://user:pw@host:port/<name>_scratch")
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres"):
        raise LoadError(f"{URL_VARIABLE} must be a postgresql:// URL")
    check_name(unquote(parts.path.lstrip("/")))
    return url


@contextlib.asynccontextmanager
async def scratch_lock(url: str) -> AsyncIterator[None]:
    """Hold the database for this run. The server is asked for the name too:
    it decides which database an unusual URL really opens."""
    try:
        import asyncpg
    except ImportError as exc:
        raise LoadError("asyncpg is not installed; run this with the Plexus virtual environment's Python") from exc
    try:
        conn = await asyncpg.connect(url, timeout=15)
    except asyncpg.InvalidCatalogNameError as exc:
        raise LoadError("the scratch database does not exist; make an empty one with createdb first") from exc
    except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
        raise LoadError(f"cannot connect to PostgreSQL ({type(exc).__name__}); is the server running?") from exc
    try:
        check_name(await conn.fetchval("SELECT current_database()"))
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_KEY):
            raise LoadError("another run of this tool is using this database")
        yield
    finally:
        await conn.close()


async def _value(sql: str, *params: Any) -> Any:
    import routes.database as db

    conn = await db.get_db(read_only=True)
    try:
        row = await (await conn.execute(sql, params)).fetchone()
        return row[0]
    finally:
        await conn.close()


# ── Inventory ────────────────────────────────────────────────────────────────


def _name(key: str, number: int) -> str:
    return f"{HOST_PREFIX}{key}-{number:06d}"


def _parse_name(hostname: str) -> tuple[str, int]:
    _, key, number = hostname.split("-")
    return key, int(number)


async def existing_hosts() -> dict[str, dict]:
    """The hosts by name. Refuses a database holding any other host, or a
    notification channel, webhook, or vendor or cloud source this tool did not
    make: a copy of a real Plexus would raise real notifications from the
    invented alerts, whatever its name or whether its hosts were removed."""
    import routes.database as db

    hosts = {str(h["hostname"]): h for h in await db.get_all_hosts()}
    foreign = [name for name in hosts if not re.fullmatch(rf"{HOST_PREFIX}[a-z0-9]+-\d{{6}}", name)]
    if foreign:
        raise LoadError(f"this database holds {len(foreign)} host(s) this tool did not make; use an empty one")
    channels = await db.get_auth_setting("notification_channels")
    sinks = await db.get_auth_setting("siem_sinks")
    others = {
        "notification channel(s)": len((channels or {}).get("channels") or []) if isinstance(channels, dict) else 0,
        "log forwarding sink(s)": len((sinks or {}).get("sinks") or []) if isinstance(sinks, dict) else 0,
        "webhook(s)": await _value("SELECT COUNT(*) FROM webhooks"),
        "vendor source(s)": await _value("SELECT COUNT(*) FROM meraki_orgs WHERE created_by <> ?", LOAD_USER),
        "cloud account(s)": await _value("SELECT COUNT(*) FROM cloud_accounts WHERE created_by <> ?", LOAD_USER),
    }
    held = [f"{int(n)} {what}" for what, n in others.items() if n]
    if held:
        raise LoadError(f"this database holds {', '.join(held)} this tool did not make; use an empty one")
    return hosts


def _count(hosts: dict[str, dict], key: str) -> int:
    return sum(1 for name in hosts if _parse_name(name)[0] == key)


async def _check_not_smaller(plan: Plan, hosts: dict[str, dict]) -> None:
    """A smaller company than the stored one is refused: nothing is deleted,
    so the figures would be those of the larger one."""
    asked = {kind.key: getattr(plan, name) for name, kind in KINDS.items()} | {API_KEY: plan.api_devices}
    held = {key: _count(hosts, key) for key in asked}
    asked["cloud"], held["cloud"] = plan.cloud_resources, int(await _value("SELECT COUNT(*) FROM cloud_resources"))
    larger = [f"{held[key]} {key} (asked for {asked[key]})" for key in asked if held[key] > asked[key]]
    if larger:
        raise LoadError(f"this database already holds {', '.join(larger)}; use a new one for a smaller company")


async def _gather(jobs: list[Callable[[], Awaitable[Any]]]) -> None:
    limit = asyncio.Semaphore(CREATE_CONCURRENCY)

    async def run(job: Callable[[], Awaitable[Any]]) -> None:
        async with limit:
            await job()

    async with asyncio.TaskGroup() as group:
        for job in jobs:
            group.create_task(run(job))


async def add_polled_hosts(plan: Plan, hosts: dict[str, dict]) -> None:
    import routes.database as db

    used = [int(ipaddress.ip_address(h["ip_address"])) for n, h in hosts.items() if _parse_name(n)[0] != API_KEY]
    address = max(used, default=int(NETWORK.network_address))
    jobs: list[Callable[[], Awaitable[Any]]] = []
    for field, kind in KINDS.items():
        group_id = 0
        group_number = -1
        for number in range(1, getattr(plan, field) + 1):
            name = _name(kind.key, number)
            if name in hosts:
                continue
            if (number - 1) // HOSTS_PER_GROUP != group_number:
                group_number = (number - 1) // HOSTS_PER_GROUP
                path = ["Load test", f"{kind.label} {group_number + 1:03d}"]
                group_id = (await db.get_or_create_group_path(path, "Invented devices"))[-1]["id"]
            address += 1

            async def add(group=group_id, name=name, ip=str(ipaddress.ip_address(address)), kind=kind) -> None:
                await db.add_host(group, name, ip, kind.device_type, address_confirmed=True)

            jobs.append(add)
    await _gather(jobs)


# ── Vendor API and cloud collections ─────────────────────────────────────────


def meraki_raw(org_number: int, count: int) -> dict[str, Any]:
    """The raw collection of one invented organization: ``count`` devices in
    sites of one appliance, nine switches and ten access points. The shape
    is ``netcontrol.integrations.meraki.collector``'s."""
    devices: list[dict] = []
    statuses: list[dict] = []
    uplinks: list[dict] = []
    switch_ports: list[dict] = []
    links: dict[str, list[dict]] = {}
    networks: list[dict] = []
    for index in range(count):
        number = (org_number - 1) * DEVICES_PER_ORG + index + 1
        site, unit = divmod(index, DEVICES_PER_SITE)
        net_id = f"N_load_{org_number}_{site}"
        if unit == 0:
            networks.append(
                {"id": net_id, "name": f"Load site {org_number}-{site + 1}", "productTypes": ["appliance", "switch"]}
            )
            links[net_id] = []
        model, product, firmware = (
            ("MX250", "appliance", "wired-18-2-11")
            if unit == 0
            else ("MS120-24P", "switch", "switch-17-1-4")
            if unit < 10
            else ("MR46", "wireless", "wireless-31-1-4")
        )
        serial = f"Q2LT-{number:08d}"
        ip = str(NETWORK.broadcast_address - number)
        devices.append(
            {
                "serial": serial,
                "name": _name(API_KEY, number),
                "model": model,
                # 02: a locally administered address, so no real vendor's.
                "mac": ":".join(f"{b:02x}" for b in (2, 0, *number.to_bytes(4, "big"))),
                "networkId": net_id,
                "productType": product,
                "firmware": firmware,
                "lanIp": ip,
            }
        )
        offline = unit != 0 and _roll(number, "api-down") < 0.005
        statuses.append({"serial": serial, "status": "offline" if offline else "online", "lanIp": ip})
        if unit:
            parent = f"Q2LT-{number - unit + (0 if unit < 10 else unit - 9):08d}"
            links[net_id].append(
                {
                    "ends": [
                        {"device": {"serial": parent}, "discovered": {"lldp": {"portId": str(unit)}}},
                        {"device": {"serial": serial}, "discovered": {"lldp": {"portId": "24"}}},
                    ]
                }
            )
        if product == "appliance":
            uplinks.append(
                {
                    "serial": serial,
                    "networkId": net_id,
                    "uplinks": [
                        {"interface": "wan1", "status": "active", "ip": "192.0.2.10", "publicIp": "192.0.2.10"}
                    ],
                }
            )
        if product == "switch":
            ports = [
                {"portId": str(p), "name": "", "enabled": True, "type": "access", "vlan": 10} for p in range(1, 25)
            ]
            switch_ports.append({"serial": serial, "ports": ports})
    return {
        "organization": {"id": f"load-{org_number}", "name": f"Load test organization {org_number:03d}"},
        "networks": networks,
        "devices": devices,
        "org": {"device_statuses": statuses, "uplink_statuses": uplinks, "switch_ports": switch_ports},
        "networks_detail": {net: {"link_layer": {"nodes": [], "links": rows}} for net, rows in links.items()},
        "devices_detail": {},
        "errors": [],
        "stats": {},
        "options": {},
    }


async def collect_api(plan: Plan) -> None:
    """One collection of every invented organization, stored as a live one,
    and its devices imported as hosts monitored from the source."""
    import routes.database as db
    from netcontrol import monitoring_mode
    from netcontrol.integrations.inventory_import import importable_devices
    from netcontrol.integrations.meraki.normalize import build_snapshot
    from netcontrol.routes.meraki_topology import _store_snapshot
    from netcontrol.routes.source_import import _link_hosts

    for org_number in range(1, _parts(plan.api_devices, DEVICES_PER_ORG) + 1):
        started = time.monotonic()
        count = min(DEVICES_PER_ORG, plan.api_devices - (org_number - 1) * DEVICES_PER_ORG)
        raw = meraki_raw(org_number, count)
        name = raw["organization"]["name"]
        # No API key and no automatic collection: a Plexus on this database
        # never calls the vendor for it.
        org = await db.get_meraki_org_by_name(name) or await db.create_meraki_org(
            name, org_id=raw["organization"]["id"], auto_collect=False, created_by=LOAD_USER
        )
        if org is None:
            raise LoadError(f"could not add {name}")
        snapshot = await asyncio.to_thread(build_snapshot, raw)
        await _store_snapshot(org, snapshot, user=LOAD_USER, started=started)

        group = (await db.get_or_create_group_path(["Load test", name], f"Imported from {name}"))[-1]
        await db.set_group_monitoring_mode(group["id"], monitoring_mode.MODE_SOURCE)
        hosts = {h["hostname"]: int(h["id"]) for h in await db.get_hosts_for_group(group["id"])}
        links: dict[int, str | None] = {}

        async def add(device: dict, group_id: int = group["id"], known=hosts, found=links) -> None:
            host_id = known.get(device["name"]) or await db.add_host(
                group_id, device["name"], device["ip"], device["device_type"], address_confirmed=True
            )
            found[host_id] = device["key"]

        devices = importable_devices(snapshot, "meraki")["devices"]
        await _gather([partial(add, device) for device in devices])
        await _link_hosts("meraki", org["id"], links, set())


def cloud_discovery(account_number: int, count: int) -> tuple[list[dict], list[dict]]:
    """``count`` AWS resources of one account and their connections: of every
    100, a VPC, four subnets, a security group and 94 instances."""
    from netcontrol.integrations.aws.sample import _conn, _group, _instance, _res, _subnet

    resources: list[dict] = []
    connections: list[dict] = []
    for index in range(count):
        number, position = divmod(index, RESOURCES_PER_VPC)
        vpc_index = ((account_number - 1) * (RESOURCES_PER_ACCOUNT // RESOURCES_PER_VPC) + number) % 65_536
        tag = f"{account_number:05d}{number:03d}"
        vpc = f"vpc-{tag}"
        net = f"10.{vpc_index // 256}.{vpc_index % 256}"
        group = (f"sg-{tag}", f"load-servers-{tag}")
        if position == 0:
            resources.append(
                _res(
                    f"vpc:{vpc}", "vpc", f"load-vpc-{tag}", "us-east-1", cidr=f"{net}.0/24", cidr_blocks=[f"{net}.0/24"]
                )
            )
        elif position < 5:
            subnet = f"subnet-{tag}{position}"
            cidr = f"{net}.{(position - 1) * 64}/26"
            resources.append(_subnet(subnet, f"load-subnet-{tag}-{position}", vpc, cidr, "us-east-1a"))
            connections.append(_conn(f"vpc:{vpc}", f"subnet:{subnet}", "contains"))
        elif position == 5:
            resources.append(_group(group, vpc, [("tcp", "443", "10.0.0.0/8"), ("tcp", "22", "10.0.0.0/8")]))
        else:
            side, unit = divmod(position - 6, 4)[::-1]
            subnet = f"subnet-{tag}{side + 1}"
            instance = f"i-{tag}{position:03d}"
            address = f"{net}.{side * 64 + 4 + unit}"
            resources.append(
                _instance(
                    instance,
                    f"load-server-{tag}-{position:03d}",
                    vpc,
                    [(subnet, address, "")],
                    kind="m6i.large",
                    forwards=False,
                    zone="us-east-1a",
                    group=group,
                )
            )
            connections.append(_conn(f"subnet:{subnet}", f"instance:{instance}", "contains"))
    return resources, connections


async def collect_cloud(plan: Plan) -> None:
    """One discovery of every invented account, stored as
    ``cloud_visibility.run_scheduled_discovery`` stores a live one."""
    import routes.database as db
    from netcontrol.routes import cloud_visibility
    from netcontrol.routes.meraki_topology import SAMPLE_AWS_AUTH_TYPE

    accounts = {a["name"]: a for a in await db.list_cloud_accounts(provider="aws")}
    for account_number in range(1, _parts(plan.cloud_resources, RESOURCES_PER_ACCOUNT) + 1):
        name = f"Load test cloud account {account_number:03d}"
        # The sample sign-in type: a Plexus on this database never tries to
        # discover the account live.
        account = accounts.get(name) or await db.create_cloud_account(
            "aws", name, account_identifier="sample", auth_type=SAMPLE_AWS_AUTH_TYPE, created_by=LOAD_USER
        )
        if account is None:
            raise LoadError(f"could not add {name}")
        count = min(RESOURCES_PER_ACCOUNT, plan.cloud_resources - (account_number - 1) * RESOURCES_PER_ACCOUNT)
        resources, connections = cloud_discovery(account_number, count)
        await db.replace_cloud_discovery_snapshot(
            account["id"], resources=resources, connections=connections, sync_message="Load test discovery"
        )
        await cloud_visibility._availability_changed("aws")
        await cloud_visibility._virtualization_changed(account["id"])


def _parts(count: int, size: int) -> int:
    return -(-count // size)


# ── The invented reading of a polled device ──────────────────────────────────


def _roll(*parts: object) -> float:
    """A fixed value from 0 to 1 for ``parts``: the same on every run."""
    return zlib.crc32(":".join(map(str, parts)).encode()) / 2**32


def _total(rate: float, now: float, phase: float) -> int:
    """A counter rising by ``rate`` a second on average, faster by day than
    by night. It only depends on the clock, so it never goes back."""
    age = max(0.0, now - COUNTERS_SINCE)
    day = 86_400 / (2 * math.pi)
    return int(rate * (age + 0.6 * day * (1 + math.sin(age / day + phase))))


def _interfaces(kind: Kind, number: int, now: float) -> list[dict]:
    from netcontrol.interface_choices import extra_fields

    total = sum(count for _prefix, count, _speed in kind.ports)
    slot = int(now // STATE_SECONDS)
    flapping = int(_roll(number, slot, "which") * total) + 1 if _roll(number, slot, "port") < 0.02 else 0
    rows: list[dict] = []
    for prefix, count, speed in kind.ports:
        for position in range(1, count + 1):
            index = len(rows) + 1
            # The unused ports are the last ones of the first kind of port.
            unused = len(rows) < kind.ports[0][1] and position > kind.ports[0][1] - kind.unused
            size = 0.0 if unused else _roll(number, index, "rate") ** 3 * speed * 1_000_000 / 8 * 0.3
            phase = _roll(number, index, "phase")
            packets = size / 700
            rows.append(
                {
                    "if_index": index,
                    "name": f"{prefix}{position}",
                    "status": "admin_down" if unused else "down" if index == flapping else "up",
                    "speed_mbps": speed,
                    "in_octets": _total(size, now, phase),
                    "out_octets": _total(size * 0.6, now, phase),
                    "in_errors": _total(0.0001 * phase, now, phase),
                    "out_errors": 0,
                    "in_discards": 0,
                    "out_discards": _total(0.001 * phase, now, phase),
                    **extra_fields(
                        {
                            "ifAlias": "" if unused else f"port {position}",
                            "ifType": 6,
                            "dot3StatsFCSErrors": 0,
                            "ifHCInBroadcastPkts": _total(packets * 0.01, now, phase),
                            "ifHCOutBroadcastPkts": _total(packets * 0.01, now, phase),
                            "ifHCInMulticastPkts": _total(packets * 0.02, now, phase),
                            "ifHCOutMulticastPkts": _total(packets * 0.02, now, phase),
                        },
                        64,
                    ),
                }
            )
    return rows


def poll_reading(host: dict, now: float) -> dict:
    """What a poll of ``host`` at ``now`` reads, in the shape of
    ``monitoring._poll_host_monitoring``. One device in 200 does not answer
    and one in 50 has a port down, changing every ``STATE_SECONDS``."""
    from netcontrol.routes.monitoring import _blank_poll_result

    key, number = _parse_name(host["hostname"])
    kind = _KIND_OF[key]
    number = number * 10 + list(_KIND_OF).index(key)
    slot = int(now // STATE_SECONDS)
    result = _blank_poll_result(host["id"])
    if _roll(number, slot, "down") < 0.005:
        result.update(
            poll_status="error", poll_error="host did not respond to ICMP", icmp_alive=False, packet_loss_pct=100.0
        )
        return result
    rtt = round(1 + 30 * _roll(number, "rtt") + 3 * _roll(number, int(now), "jitter"), 2)
    result.update(icmp_alive=True, icmp_rtt_ms=rtt, response_time_ms=rtt, packet_loss_pct=0.0)
    if not kind.ports:
        return result
    wave = math.sin(now / 3600 + number)
    memory_total = 4096.0
    memory = 40 + 25 * _roll(number, "memory") + 2 * wave
    interfaces = _interfaces(kind, number, now)
    states = [row["status"] for row in interfaces]
    result.update(
        read_at=datetime.fromtimestamp(now, UTC).isoformat(),
        cpu_percent=round(10 + 35 * _roll(number, "cpu") + 8 * wave, 1),
        memory_percent=round(memory, 1),
        memory_total_mb=memory_total,
        memory_used_mb=round(memory_total * memory / 100, 1),
        uptime_seconds=int(now - COUNTERS_SINCE + 86_400 * 200 * _roll(number, "boot")),
        if_details=interfaces,
        if_up_count=states.count("up"),
        if_down_count=states.count("down"),
        if_admin_down=states.count("admin_down"),
    )
    if kind.key == "rtr":
        routes = [f"O    10.{i // 256}.{i % 256}.0/24 [110/20] via 192.0.2.1, GigabitEthernet0/0/1" for i in range(200)]
        result.update(route_count=len(routes), route_snapshot="\n".join(routes), routes_read=True)
    if kind.key == "fw":
        peers = [f"203.0.113.{i}" for i in range(1, 11)]
        result.update(
            vpn_tunnels_up=len(peers),
            vpn_details=[{"peer": p, "status": "up", "raw": f"{p} 192.0.2.10 UP-ACTIVE"} for p in peers],
            vpn_read=True,
        )
    return result


# ── Syslog messages and flow records ─────────────────────────────────────────


def syslog_datagram(hostname: str, sequence: int) -> bytes:
    """An everyday message. None of them reports a configuration change or a
    state that makes Plexus contact the device (there is none to contact)."""
    client = f"10.{sequence // 65_536 % 256}.{sequence // 256 % 256}.{sequence % 254 + 1}"
    if _parse_name(hostname)[0] == "fw":
        priority = 166
        text = (
            f"%FTD-6-302013: Built outbound TCP connection {sequence} for outside:203.0.113.20/443 "
            f"(203.0.113.20/443) to inside:{client}/{20_000 + sequence % 40_000}"
        )
    else:
        priority = 189
        text = (
            f"%SEC_LOGIN-5-LOGIN_SUCCESS: Login Success [user: example] [Source: {client}] [localport: 22]",
            f"%SYS-6-LOGOUT: User example has exited tty session 1({client})",
            f"%SEC-6-IPACCESSLOGP: list 101 denied tcp {client}(50000) -> 192.0.2.20(23), 1 packet",
        )[sequence % 3]
    stamp = time.strftime("%b %d %H:%M:%S", time.gmtime())
    return f"<{priority}>{stamp} {hostname} {text}".encode()


def flow_datagram(sequence: int, count: int) -> bytes:
    """A NetFlow v5 datagram with ``count`` records (the layout
    ``flow_collector.parse_netflow_v5`` reads)."""
    now = time.time()
    uptime = 3_600_000
    header = struct.pack("!HHIIIIBBH", 5, count, uptime, int(now), 0, sequence & 0xFFFFFFFF, 0, 0, 0)
    records = []
    for number in range(sequence, sequence + count):
        size = 200 + int(_roll(number, "size") ** 4 * 1_000_000)
        client = 0x0A000000 + int(_roll(number, "client") * 60_000) + 1
        server = 0xCB007100 + number % 254 + 1  # 203.0.113.0/24
        port, protocol = ((443, 6), (53, 17), (22, 6), (445, 6))[number % 4]
        records.append(
            struct.pack(
                "!IIIHHIIIIHHBBBBHHBBH",
                *(client, server, 0, 1, 2, size // 700 + 1, size, uptime - 5000, uptime - 100),
                *(20_000 + number % 40_000, port, 0, 0x18, protocol, 0, 0, 0, 24, 24, 0),
            )
        )
    return header + b"".join(records)


async def _feed(rate: float, duration: float, send: Callable[[int, int], None]) -> int:
    """Call ``send(sequence, count)`` so that ``rate`` items a second go out
    for ``duration`` seconds. Returns how many did."""
    total = round(rate * duration)
    tick = 0.1 if rate > 300 else 1.0
    started = time.monotonic()
    sent = 0
    while sent < total:
        await asyncio.sleep(min(tick, duration))
        elapsed = time.monotonic() - started
        due = total if elapsed >= duration else min(total, int(rate * elapsed))
        if due > sent:
            send(sent, due - sent)
            sent = due
    return sent


async def feed_syslog(plan: Plan, senders: list[tuple[str, str]]) -> dict[str, int]:
    from netcontrol.routes import metrics_engine

    newest = int(await _value("SELECT COALESCE(MAX(id), 0) FROM trap_syslog_events"))
    receiver = metrics_engine._TrapSyslogProtocol("syslog")

    def send(sequence: int, count: int) -> None:
        for number in range(sequence, sequence + count):
            hostname, ip = senders[number % len(senders)]
            receiver.datagram_received(syslog_datagram(hostname, number), (ip, 514))

    sent = await _feed(plan.syslog_rate, plan.duration, send)
    # The batch writer empties its queue once a second: wait until every
    # message is stored, or the count has stopped rising (messages dropped).
    stored, unchanged = -1, 0
    while stored < sent and unchanged < 10:
        await asyncio.sleep(0.5)
        before = stored
        stored = int(
            await _value("SELECT COUNT(*) FROM trap_syslog_events WHERE id > ? AND event_type = 'syslog'", newest)
        )
        waiting = bool(metrics_engine._syslog_event_buffer)
        unchanged = unchanged + 1 if stored == before and not waiting else 0
    if metrics_engine._trap_event_writer_task is not None:
        metrics_engine._trap_event_writer_task.cancel()
    return {"sent": sent, "stored": stored, "lost": sent - stored}


async def feed_flows(plan: Plan, exporters: list[str]) -> dict[str, int]:
    from netcontrol.routes import flow_collector

    newest = int(await _value("SELECT COALESCE(MAX(id), 0) FROM flow_records"))
    receiver = flow_collector._FlowCollectorProtocol("netflow")
    receiver.connection_made(None)

    def send(sequence: int, count: int) -> None:
        for first in range(sequence, sequence + count, FLOWS_PER_DATAGRAM):
            size = min(FLOWS_PER_DATAGRAM, sequence + count - first)
            exporter = exporters[first // FLOWS_PER_DATAGRAM % len(exporters)]
            receiver.datagram_received(flow_datagram(first, size), (exporter, 2055))

    try:
        sent = await _feed(plan.flow_rate, plan.duration, send)
    finally:
        await receiver.close()
    await flow_collector._flush_exporter_stats()
    stored = int(await _value("SELECT COUNT(*) FROM flow_records WHERE id > ?", newest))
    return {"sent": sent, "stored": stored, "lost": sent - stored}


# ── The run ──────────────────────────────────────────────────────────────────


async def _every(interval: float, duration: float, work: Callable[[], Awaitable[Any]], *, first: bool) -> None:
    """Run ``work`` every ``interval`` seconds, counted from the start of the
    last one, for ``duration`` seconds; at once too when ``first``."""
    started = due = time.monotonic()
    if first:
        await work()
    while (due := max(due + interval, time.monotonic())) - started < duration:
        await asyncio.sleep(max(0.0, due - time.monotonic()))
        await work()


class SimClock:
    """The time of a simulated run: ``value`` is seconds since the epoch, and
    ``set`` moves what the app and the database read as now."""

    def __init__(self, value: float, conn: Any = None) -> None:
        self.value = value
        self.conn = conn

    async def set(self, value: float) -> None:
        self.value = value
        if self.conn is not None:
            await self.conn.execute("UPDATE simclock.state SET t = $1", datetime.fromtimestamp(value, UTC))


@contextlib.asynccontextmanager
async def simulated_clock(start: float) -> AsyncIterator[SimClock]:
    """Make the app and the database read ``SimClock.value`` as now.

    Python: ``time.time`` and the ``datetime`` class every loaded module holds
    answer with the simulated time. The database: ``now()`` is shadowed by
    ``simclock.now()``, found before pg_catalog through the database's ``search_path``,
    so ``NOW()`` in a query (and in a column default made while this runs)
    reads the simulated time. On the way out the real clock and the original
    ``search_path`` come back; ``simclock.now()`` then gives the real time too.
    """
    import asyncpg
    import routes.database as db

    real_time, real_datetime = time.time, datetime
    clock = SimClock(start)

    class _Meta(type):
        def __instancecheck__(cls, obj: object) -> bool:
            return isinstance(obj, real_datetime)

    class _Datetime(real_datetime, metaclass=_Meta):
        @classmethod
        def now(cls, tz=None):
            return real_datetime.fromtimestamp(clock.value, tz)

        @classmethod
        def utcnow(cls):
            return real_datetime.fromtimestamp(clock.value, UTC).replace(tzinfo=None)

        @classmethod
        def today(cls):
            return real_datetime.fromtimestamp(clock.value)

    conn = await asyncpg.connect(db.APP_DATABASE_URL, timeout=15)
    patched: list[tuple[Any, str]] = []
    try:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS simclock")
        await conn.execute("CREATE TABLE IF NOT EXISTS simclock.state (t timestamptz)")
        await conn.execute("DELETE FROM simclock.state")
        await conn.execute("INSERT INTO simclock.state VALUES ($1)", real_datetime.fromtimestamp(start, UTC))
        await conn.execute(
            "CREATE OR REPLACE FUNCTION simclock.now() RETURNS timestamptz LANGUAGE sql STABLE AS "
            "'SELECT COALESCE((SELECT t FROM simclock.state LIMIT 1), pg_catalog.now())'"
        )
        alter = await conn.fetchval(
            "SELECT format('ALTER DATABASE %I SET search_path = public, simclock, pg_catalog', current_database())"
        )
        await conn.execute(alter)
        await db.close_db_pool()  # the new pool opens with the search_path
        clock.conn = conn
        for module in list(sys.modules.values()):
            holder = getattr(module, "__dict__", None)
            if not isinstance(holder, dict):
                continue
            for name, value in list(holder.items()):
                if value is real_datetime:
                    patched.append((module, name))
                    holder[name] = _Datetime
        import datetime as datetime_module

        patched.append((datetime_module, "datetime"))
        datetime_module.datetime = _Datetime  # type: ignore[misc]
        time.time = lambda: clock.value  # type: ignore[assignment]
        yield clock
    finally:
        time.time = real_time  # type: ignore[assignment]
        for module, name in patched:
            setattr(module, name, real_datetime)
        clock.conn = None
        with contextlib.suppress(Exception):
            await db.close_db_pool()
        await conn.execute("DELETE FROM simclock.state")
        await conn.execute(
            await conn.fetchval("SELECT format('ALTER DATABASE %I RESET search_path', current_database())")
        )
        await conn.close()
        await db.close_db_pool()


async def table_sizes() -> dict[str, tuple[int, int]]:
    """``VACUUM (ANALYZE)``, then the size in bytes of every table and of its
    indexes (TOAST included; partitions added to their parent)."""
    import asyncpg
    import routes.database as db

    conn = await asyncpg.connect(db.APP_DATABASE_URL, timeout=15)
    try:
        await conn.execute("VACUUM (ANALYZE)")
        rows = await conn.fetch(
            "SELECT COALESCE(p.relname, c.relname) AS name, SUM(pg_table_size(c.oid))::bigint AS table_bytes, "
            "SUM(pg_indexes_size(c.oid))::bigint AS index_bytes FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_inherits i ON i.inhrelid = c.oid LEFT JOIN pg_class p ON p.oid = i.inhparent "
            "WHERE n.nspname = 'public' AND c.relkind = 'r' GROUP BY 1"
        )
    finally:
        await conn.close()
    return {r["name"]: (int(r["table_bytes"]), int(r["index_bytes"])) for r in rows}


async def _simulated(
    plan: Plan,
    clock: SimClock,
    sweep: Callable[[], Awaitable[Any]],
    collect: Callable[[], Awaitable[Any]],
    sizes: list[dict[str, tuple[int, int]]],
) -> None:
    """Step the clock ``poll_interval`` seconds at a time for ``simulate``
    seconds without waiting. Each step runs the poll sweep and the roll-up
    pass (hourly, daily, interface, tier); every ``collect_interval`` the
    collections and the SLA pass; every 6 hours the baselines. Retention does
    not run, so nothing is deleted while growth is measured. The table sizes
    are read at the start and at the end of every simulated day (and at the
    end), so the growth per day can be read off."""
    from netcontrol import interface_history
    from netcontrol.routes import baseline_alerting, metrics_engine, monitoring

    start = clock.value
    steps = max(1, math.ceil(plan.simulate / plan.poll_interval))
    next_collect, next_baseline, next_size = plan.collect_interval, 6 * 3600.0, 86400.0
    sizes.append(await table_sizes())
    sized_at = 0
    for number in range(steps):
        await clock.set(start + number * plan.poll_interval)
        elapsed = clock.value - start
        await sweep()
        await metrics_engine.run_hourly_rollup()
        await metrics_engine.run_daily_rollup()
        await metrics_engine.run_interface_rollup()
        await interface_history.run_tier_rollup()
        if elapsed >= next_collect:
            await collect()
            await monitoring.run_sla_cycle()
            next_collect += plan.collect_interval
        if elapsed >= next_baseline:
            await baseline_alerting.run_baseline_computation_cycle()
            next_baseline += 6 * 3600.0
        if elapsed + plan.poll_interval >= next_size:
            sizes.append(await table_sizes())
            sized_at = number + 1
            next_size += 86400.0
    if sized_at < steps:
        sizes.append(await table_sizes())


def _growth(sizes: list[dict[str, tuple[int, int]]], plan: Plan) -> dict[str, Any]:
    """Per table: KiB (table with TOAST, indexes) at each reading, and the
    growth in KiB per simulated day between the first and the last reading."""
    if len(sizes) < 2:
        return {}
    days = plan.simulate / 86400
    names = sorted(set().union(*sizes))
    readings = {n: [[round(s.get(n, (0, 0))[k] / 1024, 1) for k in (0, 1)] for s in sizes] for n in names}
    per_day = {n: (sum(readings[n][-1]) - sum(readings[n][0])) / days for n in names}
    return {
        "kib_readings": readings,
        "kib_growth_per_day": {n: round(v, 1) for n, v in sorted(per_day.items(), key=lambda kv: -kv[1]) if v},
    }


async def run_load(plan: Plan) -> dict[str, Any]:
    """Fill the database ``routes.database`` is set to and put ``plan``'s
    load on it. The caller has checked which database that is."""
    plan.check()
    if not plan.simulate:
        return await _run_load(plan, None)
    import routes.database as db

    await db.init_db()
    # The simulated run ends now, so it starts ``simulate`` seconds ago.
    async with simulated_clock(time.time() - plan.simulate) as clock:
        return await _run_load(plan, clock)


async def _run_load(plan: Plan, clock: SimClock | None) -> dict[str, Any]:
    import netcontrol.routes.state as state
    import routes.database as db
    from netcontrol import listener_sources
    from netcontrol.routes import monitoring

    await db.init_db()
    hosts = await existing_hosts()
    await _check_not_smaller(plan, hosts)
    collections: list[float] = []
    sweeps: list[dict[str, Any]] = []

    async def collect() -> None:
        started = time.monotonic()
        await collect_api(plan)
        await collect_cloud(plan)
        collections.append(round(time.monotonic() - started, 2))

    async def sweep() -> None:
        started = time.monotonic()
        result = await monitoring._run_monitoring_poll_once(force=True)
        sweeps.append(
            {"seconds": round(time.monotonic() - started, 2)}
            | {key: result[key] for key in ("hosts_polled", "errors", "alerts_created")}
        )

    sizes: list[dict[str, tuple[int, int]]] = []

    async def read_device(host: dict, cred: dict, snmp_cfg: dict) -> dict:
        return poll_reading(host, clock.value if clock else time.time())

    started = time.monotonic()
    await add_polled_hosts(plan, hosts)
    await collect()
    fill_seconds = round(time.monotonic() - started, 2)
    await listener_sources.refresh_inventory()
    hosts = await existing_hosts()
    senders = [(n, h["ip_address"]) for n, h in sorted(hosts.items()) if _parse_name(n)[0] not in (API_KEY, "ping")]
    exporters = [ip for name, ip in senders if _parse_name(name)[0] in ("rtr", "fw")]

    real_read, real_config = monitoring._poll_host_monitoring, dict(state.MONITORING_CONFIG)
    monitoring._poll_host_monitoring = read_device
    state.MONITORING_CONFIG.update(enabled=True, interval_seconds=max(1, int(plan.poll_interval)))
    polls_before = int(await _value("SELECT COUNT(*) FROM monitoring_polls"))
    try:
        async with asyncio.TaskGroup() as group:
            if clock is not None:
                group.create_task(_simulated(plan, clock, sweep, collect, sizes))
            else:
                group.create_task(_every(plan.poll_interval, plan.duration, sweep, first=True))
                group.create_task(_every(plan.collect_interval, plan.duration, collect, first=False))
            syslog = group.create_task(feed_syslog(plan, senders)) if plan.syslog_rate else None
            flows = group.create_task(feed_flows(plan, exporters)) if plan.flow_rate else None
    finally:
        monitoring._poll_host_monitoring = real_read
        state.MONITORING_CONFIG.clear()
        state.MONITORING_CONFIG.update(real_config)

    nothing = {"sent": 0, "stored": 0, "lost": 0}
    return {
        "devices": {name: _count(hosts, kind.key) for name, kind in KINDS.items()}
        | {
            "api_devices": _count(hosts, API_KEY),
            "cloud_resources": int(await _value("SELECT COUNT(*) FROM cloud_resources")),
        },
        "fill_seconds": fill_seconds,
        "collection_seconds": collections,
        "sweeps": sweeps,
        "polls_stored": int(await _value("SELECT COUNT(*) FROM monitoring_polls")) - polls_before,
        "syslog": syslog.result() if syslog else nothing,
        "flows": flows.result() if flows else nothing,
        "growth": _growth(sizes, plan),
        "database_mb": round(int(await _value("SELECT pg_database_size(current_database())")) / 1_048_576, 1),
    }


async def _main(url: str, plan: Plan) -> dict[str, Any]:
    async with scratch_lock(url):
        # Read by routes.database when run_load first imports it.
        os.environ["APP_DB_ENGINE"] = "postgres"
        os.environ["APP_DATABASE_URL"] = url
        import netcontrol.routes.monitoring  # noqa: F401 - sets up the app's logging
        import routes.database as db

        # One line per device otherwise.
        logging.getLogger("plexus").setLevel(logging.WARNING)
        try:
            return await run_load(plan)
        finally:
            await db.close_db_pool()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n", 1)[0],
        epilog=(
            "The flow roll-up and retention loops never run (and without --simulate no roll-ups run either), so "
            "database_mb over a long run is larger than a real server's: use it for the rate of growth, not for "
            "the size after a retention period. Run from a checkout, the app also writes its session key file "
            "(APP_SESSION_KEY_FILE, default in the repository root, ignored by git): point that variable "
            "elsewhere, or delete the file afterwards."
        ),
    )
    counts = {
        "switches": "48-port switches",
        "routers": "routers",
        "firewalls": "firewalls",
        "access-points": "wireless access points",
        "ping-only": "devices that are only pinged",
        "api-devices": "devices imported from a vendor API (Meraki)",
        "cloud-resources": "cloud resources (AWS)",
    }
    for name, text in counts.items():
        parser.add_argument(f"--{name}", type=int, default=0, metavar="N", help=f"how many {text}")
    rates = {
        "syslog-rate": (0.0, "syslog messages a second, all devices together"),
        "flow-rate": (0.0, "flow records a second, all devices together"),
        "duration": (60.0, "seconds to keep the load on (default 60; 0: fill and poll once)"),
        "poll-interval": (300.0, "seconds between polls of every device (default 300)"),
        "collect-interval": (3600.0, "seconds between vendor API and cloud collections (default 3600)"),
        "simulate": (
            0.0,
            "simulated seconds to cover without waiting (86400: a day of 300 s polls in 288 sweeps), instead of "
            "--duration for the polls; the clock of the app and database is moved, roll-ups, SLA and baselines run, "
            "and the report holds table sizes per simulated day",
        ),
    }
    for name, (default, text) in rates.items():
        parser.add_argument(f"--{name}", type=float, default=default, metavar="N", help=text)
    return parser


def main(argv: list[str] | None = None) -> int:
    plan = Plan(**vars(_parser().parse_args(argv)))
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        plan.check()
        report = asyncio.run(_main(scratch_url(), plan))
    except LoadError as exc:
        print(f"load_scratch: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("load_scratch: stopped; run it again with the same counts to continue", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
