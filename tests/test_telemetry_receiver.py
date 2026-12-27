"""Streaming telemetry receiver (netcontrol/telemetry_receiver.py): the
protobuf decode of Cisco IOS XE key-value GPB, the samples it maps, their
storage in the poll's tables, the listener source guard on a live gRPC
dial-out stream, and the receiver settings.

The messages are built here field by field (no protobuf package); the live
stream binds a free loopback port.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import time

import netcontrol.routes.metrics_engine as me
import netcontrol.routes.state as state
import pytest
import routes.database as db
from netcontrol import interface_choices, listener_sources, telemetry_receiver as tr

import pg_raw
from mcp_helpers import admin_client

CONFIG = "/api/admin/metrics/receivers/config"

# ── Protobuf encoding (test side) ────────────────────────────────────────────


def _varint(value: int) -> bytes:
    out = bytearray()
    value &= (1 << 64) - 1
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _key(number: int, wire: int) -> bytes:
    return _varint(number << 3 | wire)


def _bytes(number: int, data: bytes) -> bytes:
    return _key(number, 2) + _varint(len(data)) + data


def _uint(number: int, value: int) -> bytes:
    return _key(number, 0) + _varint(value)


def leaf(name: str, value) -> bytes:
    """A ``TelemetryField`` leaf."""
    body = _bytes(2, name.encode())
    if isinstance(value, bool):
        body += _uint(6, int(value))
    elif isinstance(value, int):
        body += _uint(8, value)
    elif isinstance(value, float):
        body += _key(11, 1) + struct.pack("<d", value)
    else:
        body += _bytes(5, str(value).encode())
    return body


def node(name: str, *children: bytes) -> bytes:
    """A ``TelemetryField`` container."""
    return _bytes(2, name.encode()) + b"".join(_bytes(15, child) for child in children)


def kv_row(keys: list[bytes], content: list[bytes]) -> bytes:
    return node("", node("keys", *keys), node("content", *content))


def telemetry(path: str, rows: list[bytes], *, ts_ms: int | None = None, node_id: str = "edge-1") -> bytes:
    ts_ms = int(time.time() * 1000) if ts_ms is None else ts_ms
    body = _bytes(1, node_id.encode()) + _bytes(3, b"101") + _bytes(6, path.encode()) + _uint(10, ts_ms)
    return body + b"".join(_bytes(11, row) for row in rows)


def dialout(payload: bytes, req_id: int = 7) -> bytes:
    return _uint(1, req_id) + _bytes(2, payload)


IF_PATH = "Cisco-IOS-XE-interfaces-oper:interfaces/interface"


def interface_msg(in_octets: int, out_octets: int, *, ts_ms: int | None = None, errors: int = 0) -> bytes:
    row = kv_row(
        [leaf("name", "GigabitEthernet1/0/1")],
        [
            leaf("interface-type", "iana-iftype-ethernet-csmacd"),
            leaf("admin-status", "if-state-up"),
            leaf("oper-status", "if-oper-state-ready"),
            leaf("if-index", 8),
            leaf("speed", 1_000_000_000),
            leaf("description", "uplink"),
            node(
                "statistics",
                leaf("in-octets", in_octets),
                leaf("out-octets", out_octets),
                leaf("in-errors", errors),
                leaf("out-errors", 0),
                leaf("in-discards", 0),
                leaf("out-discards", 0),
            ),
        ],
    )
    loopback = kv_row(
        [leaf("name", "Loopback0")],
        [
            leaf("interface-type", "iana-iftype-sw-loopback"),
            leaf("oper-status", "if-oper-state-ready"),
            leaf("if-index", 20),
            node("statistics", leaf("in-octets", 5), leaf("out-octets", 5)),
        ],
    )
    return telemetry(IF_PATH, [row, loopback], ts_ms=ts_ms)


# ── Decode ───────────────────────────────────────────────────────────────────


def test_a_dialout_message_decodes_to_interface_rows():
    req_id, payload, errors = tr.decode_dialout_args(dialout(interface_msg(1000, 2000)))
    assert (req_id, errors) == (7, "")
    msg = tr.decode_telemetry(payload)
    assert msg.node_id == "edge-1" and msg.encoding_path == IF_PATH and len(msg.rows) == 2
    samples = tr.samples_from_message(msg)
    assert samples is not None and samples.metrics == []
    first = samples.interfaces[0]
    assert first == {
        "if_index": 8,
        "name": "GigabitEthernet1/0/1",
        "speed_mbps": 1000,
        "status": "up",
        "alias": "uplink",
        "if_type": 6,
        "in_octets": 1000,
        "out_octets": 2000,
        "in_errors": 0,
        "out_errors": 0,
        "in_discards": 0,
        "out_discards": 0,
        # Not sent: None, never 0.
        "in_crc_errors": None,
        "in_broadcast_pkts": None,
        "out_broadcast_pkts": None,
        "in_multicast_pkts": None,
        "out_multicast_pkts": None,
    }
    assert samples.interfaces[1]["if_type"] == 24


def test_cpu_and_memory_paths_map_to_the_poll_metrics():
    cpu = telemetry(
        "Cisco-IOS-XE-process-cpu-oper:cpu-usage/cpu-utilization",
        [node("", leaf("five-seconds", 9), leaf("one-minute", 7), leaf("five-minutes", 5))],
    )
    assert tr.samples_from_message(tr.decode_telemetry(cpu)).metrics == [("cpu_percent", 5.0)]
    memory = telemetry(
        "Cisco-IOS-XE-memory-oper:memory-statistics/memory-statistic",
        [
            kv_row([leaf("name", "lsmpi_io")], [leaf("total-memory", 100), leaf("used-memory", 99)]),
            kv_row(
                [leaf("name", "Processor")],
                [leaf("total-memory", 4 * 1024 * 1024 * 1024), leaf("used-memory", 1024 * 1024 * 1024)],
            ),
        ],
    )
    assert tr.samples_from_message(tr.decode_telemetry(memory)).metrics == [
        ("memory_percent", 25.0),
        ("memory_used_mb", 1024.0),
        ("memory_total_mb", 4096.0),
    ]


def test_the_statistics_path_and_unknown_paths():
    stats = telemetry(
        "/interfaces-ios-xe-oper:interfaces/interface/statistics",
        [kv_row([leaf("name", "Gi1")], [leaf("in-octets", 10), leaf("out-octets", 20)])],
    )
    samples = tr.samples_from_message(tr.decode_telemetry(stats))
    assert samples.interfaces == [
        {"if_index": None, "name": "Gi1", **{key: None for key in tr._STAT_FIELDS.values()}}
        | {"in_octets": 10, "out_octets": 20}
    ]
    other = telemetry("Cisco-IOS-XR-infra-statsd-oper:infra-statistics/interfaces", [node("", leaf("x", 1))])
    assert tr.samples_from_message(tr.decode_telemetry(other)) is None


@pytest.mark.parametrize("data", [b"\x08", b"\x0a\x05ab", b"\x0f", b"\x00\x01"])
def test_malformed_protobuf_is_refused(data):
    with pytest.raises(tr.DecodeError):
        tr.decode_telemetry(data)


def test_nesting_past_the_limit_is_refused():
    deep = leaf("x", 1)
    for _ in range(tr.MAX_DEPTH + 2):
        deep = node("n", deep)
    with pytest.raises(tr.DecodeError):
        tr.decode_telemetry(_bytes(11, deep))


def test_paths_peers_and_clock_skew():
    assert tr.normalize_path("/Cisco-IOS-XE-interfaces-oper:interfaces/interface") == "interfaces/interface"
    assert tr.normalize_path("interfaces-ios-xe-oper:interfaces/interface[name='Gi1']") == "interfaces/interface"
    assert tr.peer_address("ipv4:192.0.2.5:51000") == "192.0.2.5"
    assert tr.peer_address("ipv6:[2001:db8::5]:51000") == "2001:db8::5"
    assert tr.peer_address("ipv6:%5B::ffff:192.0.2.6%5D:1") == "192.0.2.6"
    assert tr.peer_address("unix:/tmp/x") == ""
    now = 1_800_000_000.0
    assert tr.read_time(int((now - 10) * 1000), now).timestamp() == pytest.approx(now - 10)
    assert tr.read_time(int((now - 3600) * 1000), now).timestamp() == pytest.approx(now)
    assert tr.read_time(0, now).timestamp() == pytest.approx(now)


# ── Storage ──────────────────────────────────────────────────────────────────


async def _host(ip: str = "192.0.2.40") -> int:
    gid = await db.create_group("telemetry-group")
    return await db.add_host(gid, "edge-1.example.com", ip)


async def test_samples_land_in_the_poll_tables_with_rates(monkeypatch):
    host_id = await _host()
    interface_choices.clear_settings_cache()
    # Loopbacks skipped, as the poll would.
    monkeypatch.setitem(state.MONITORING_CONFIG, "interface_skip_types", [24])
    now = time.time()
    first = tr.samples_from_message(
        tr.decode_telemetry(interface_msg(1_000_000, 2_000_000, ts_ms=int((now - 30) * 1000)))
    )
    second = tr.samples_from_message(tr.decode_telemetry(interface_msg(1_375_000, 2_750_000, ts_ms=int(now * 1000))))
    await tr.store_samples(host_id, first, tr.read_time(int((now - 30) * 1000)))
    await tr.store_samples(host_id, second, tr.read_time(int(now * 1000)))

    rows = await pg_raw.fetch(
        "SELECT if_index, if_name, in_rate_bps, out_rate_bps FROM interface_ts WHERE host_id = $1 ORDER BY sampled_at",
        host_id,
    )
    # The loopback is left out by the skip rule: only Gi1/0/1.
    assert [r["if_index"] for r in rows] == [8, 8]
    assert rows[0]["in_rate_bps"] is None
    assert rows[1]["in_rate_bps"] == pytest.approx(375_000 * 8 / 30, rel=0.01)
    assert rows[1]["out_rate_bps"] == pytest.approx(750_000 * 8 / 30, rel=0.01)
    stat = (
        await pg_raw.fetch(
            "SELECT in_octets, counter_source FROM interface_stats WHERE host_id = $1 AND if_index = 8", host_id
        )
    )[0]
    # The poll's counter source: telemetry and the SNMP poll share the baseline.
    assert stat["in_octets"] == 1_375_000 and stat["counter_source"] == me.poll_counter_source({})

    cpu = tr.Samples(metrics=[("cpu_percent", 12.0)])
    when = tr.read_time(int((now - 5) * 1000))
    await tr.store_samples(host_id, cpu, when)
    sample = (
        await pg_raw.fetch(
            "SELECT value, sampled_at FROM metric_samples WHERE host_id = $1 AND metric_name = 'cpu_percent'", host_id
        )
    )[0]
    assert sample["value"] == 12.0
    assert sample["sampled_at"].timestamp() == pytest.approx(when.timestamp(), abs=1)


async def test_the_statistics_path_takes_the_polled_if_index():
    host_id = await _host("192.0.2.41")
    await db.upsert_interface_stats_batch([(host_id, 3, "Gi2", 100, 10, 10, me.db_time_text(tr.read_time(0)), "poll")])
    samples = tr.Samples(interfaces=[{"if_index": None, "name": "Gi2", "in_octets": 50, "out_octets": 60}])
    await tr.store_samples(host_id, samples, tr.read_time(0))
    rows = await pg_raw.fetch("SELECT if_index, if_speed_mbps FROM interface_ts WHERE host_id = $1", host_id)
    assert [(r["if_index"], r["if_speed_mbps"]) for r in rows] == [(3, 100)]
    # A name the poll never stored: left out.
    await tr.store_samples(host_id, tr.Samples(interfaces=[{"if_index": None, "name": "Gi9"}]), tr.read_time(0))
    assert len(await pg_raw.fetch("SELECT 1 FROM interface_ts WHERE host_id = $1", host_id)) == 1


# ── The live receiver and the source guard ───────────────────────────────────


@pytest.fixture
def receiver(monkeypatch):
    pytest.importorskip("grpc")
    rec = tr.TelemetryReceiver()
    monkeypatch.setitem(listener_sources.CONFIG, "policy", "inventory")
    listener_sources.guard("telemetry").reset()
    yield rec
    listener_sources.guard("telemetry").reset()


async def _send(port: int, messages: list[bytes]):
    import grpc

    async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
        call = channel.stream_stream(f"/{tr.SERVICE}/{tr.METHOD}")

        async def requests():
            for message in messages:
                yield message

        stream = call(requests())
        async for _reply in stream:
            pass


async def test_an_inventory_host_streams_samples_in(receiver):
    host_id = await _host("127.0.0.1")
    assert await receiver.start(0, host="127.0.0.1")
    try:
        assert listener_sources.inventory_host_id("127.0.0.1") == host_id
        cpu = telemetry("Cisco-IOS-XE-process-cpu-oper:cpu-usage/cpu-utilization", [node("", leaf("five-minutes", 42))])
        await _send(receiver.port, [dialout(cpu), dialout(b"\x0f"), dialout(telemetry("other:x/y", []))])
        await receiver.drain()
        snap = receiver.snapshot()
        assert snap["telemetry_running"] and snap["telemetry_received"] == 3
        assert snap["telemetry_errors"] == 1 and snap["telemetry_unknown_path"] == 1
        assert snap["telemetry_samples_stored"] == 1
        values = await pg_raw.fetch(
            "SELECT value FROM metric_samples WHERE host_id = $1 AND metric_name = 'cpu_percent'", host_id
        )
        assert [r["value"] for r in values] == [42.0]
    finally:
        assert await receiver.stop()
    assert not receiver.running and receiver.snapshot()["telemetry_listening_port"] is None


async def test_a_source_that_is_no_inventory_host_is_refused(receiver):
    import grpc

    assert await receiver.start(0, host="127.0.0.1")
    try:
        assert listener_sources.inventory_host_id("127.0.0.1") is None
        cpu = telemetry("Cisco-IOS-XE-process-cpu-oper:cpu-usage/cpu-utilization", [node("", leaf("five-minutes", 1))])
        # The server refuses without reading, so a client still writing can get
        # INTERNAL instead of the refusal: send only once the call is over.
        over = asyncio.Event()

        async def requests():
            await over.wait()
            yield dialout(cpu)

        async with grpc.aio.insecure_channel(f"127.0.0.1:{receiver.port}") as channel:
            call = channel.stream_stream(f"/{tr.SERVICE}/{tr.METHOD}")(requests())
            with pytest.raises(grpc.aio.AioRpcError) as err:
                async for _reply in call:
                    pass
            over.set()
        assert err.value.code() == grpc.StatusCode.PERMISSION_DENIED
        snap = receiver.snapshot()
        assert snap["telemetry_streams_refused"] == 1 and snap["telemetry_received"] == 0
        assert snap["telemetry_dropped_source"] == 1
    finally:
        await receiver.stop()


def test_the_rate_limit_drops_messages_per_source(monkeypatch):
    rec = tr.TelemetryReceiver()
    monkeypatch.setitem(listener_sources.CONFIG, "policy", "any")
    monkeypatch.setitem(listener_sources.CONFIG, "telemetry_rate_limit", 1)
    listener_sources.guard("telemetry").reset()
    try:
        for _ in range(5):
            rec.handle_message(dialout(b"\x0f"), "198.51.100.9")
        # A burst of BURST_SECONDS x 1 message, the rest dropped.
        assert rec.stats.received == 2
        assert listener_sources.guard("telemetry").stats()["dropped_rate"] == 3
        # An allowed source that is no inventory host: decoded, not stored.
        monkeypatch.setitem(listener_sources.CONFIG, "telemetry_rate_limit", 0)
        cpu = telemetry("Cisco-IOS-XE-process-cpu-oper:cpu-usage/cpu-utilization", [node("", leaf("five-minutes", 1))])
        rec.handle_message(dialout(cpu), "198.51.100.9")
        assert rec.stats.unknown_host == 1
    finally:
        listener_sources.guard("telemetry").reset()


# ── Settings ─────────────────────────────────────────────────────────────────


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_apply_config_starts_rebinds_and_stops(monkeypatch):
    pytest.importorskip("grpc")
    monkeypatch.setattr(tr, "BIND_HOST", "127.0.0.1")
    p1, p2 = _free_tcp_port(), _free_tcp_port()
    try:
        await tr.apply_config({"telemetry_enabled": False, "telemetry_port": p1})
        assert not tr.RECEIVER.running
        await tr.apply_config({"telemetry_enabled": True, "telemetry_port": p1})
        assert tr.RECEIVER.running and tr.RECEIVER.port == p1
        await tr.apply_config({"telemetry_enabled": True, "telemetry_port": p2})
        assert tr.RECEIVER.running and tr.RECEIVER.port == p2
        await tr.apply_config({"telemetry_enabled": False, "telemetry_port": p2})
        assert not tr.RECEIVER.running
    finally:
        await tr.RECEIVER.stop()


def test_the_receiver_settings_api(monkeypatch, request):
    started: list[int] = []

    async def fake_apply(cfg):
        if cfg.get("telemetry_enabled"):
            started.append(cfg["telemetry_port"])

    monkeypatch.setattr(tr, "apply_config", fake_apply)
    state.EVENT_RECEIVER_CONFIG.update(state.EVENT_RECEIVER_DEFAULTS)
    request.addfinalizer(lambda: state.EVENT_RECEIVER_CONFIG.update(state.EVENT_RECEIVER_DEFAULTS))
    admin = admin_client(monkeypatch, request)
    body = admin.get(CONFIG).json()
    assert body["telemetry_enabled"] is False and body["telemetry_port"] == 57500
    assert body["telemetry_running"] is False and "telemetry_received" in body

    resp = admin.put(CONFIG, json={"telemetry_enabled": True, "telemetry_port": 57501})
    assert resp.status_code == 200, resp.text
    assert started == [57501] and state.EVENT_RECEIVER_CONFIG["telemetry_port"] == 57501
    # The TCP port of a syslog receiver: refused, nothing saved.
    clash = admin.put(CONFIG, json={"syslog_tcp_enabled": True, "syslog_tcp_port": 57501})
    assert clash.status_code == 400
    assert state.EVENT_RECEIVER_CONFIG["syslog_tcp_enabled"] is False
    assert admin.put(CONFIG, json={"telemetry_port": 0}).status_code == 422
