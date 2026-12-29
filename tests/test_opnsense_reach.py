"""An OPNsense firewall that was read before and can no longer be connected to
(``netcontrol.routes.opnsense_reach``): one down alert with its cause, none
for a refused key, a single failure or a monitored inventory host, and closed
once the firewall is read again."""

from __future__ import annotations

import asyncio
import socket
import ssl
from datetime import timedelta

import httpx
import netcontrol.integrations.opnsense.client as client_module
import netcontrol.routes.meraki_topology as topo
import netcontrol.routes.opnsense_reach as reach
import netcontrol.routes.topology_availability as tracking
import pytest
import routes.database as db_module
from netcontrol.integrations.opnsense.client import OpnsenseApiError, OpnsenseClient
from routes.db import monitoring as db_monitoring

from test_opnsense_topology import BASE, KEY, SECRET, _FakeFirewall, no_sleep  # noqa: F401 - fixture


@pytest.fixture
def notices(monkeypatch):
    events: list[dict] = []

    async def _capture(event: dict) -> None:
        if event.get("metric") == "topology device":
            events.append(event)

    monkeypatch.setattr(db_monitoring, "_alert_created_hook", _capture)
    monkeypatch.setattr(db_monitoring, "_alert_grouping_hook", None)
    monkeypatch.setattr(tracking.notification_channels, "on_alert_created", _capture)
    return events


@pytest.fixture
def firewall(monkeypatch, no_sleep):  # noqa: F811
    """The fake firewall; set ``error`` to make every connection fail with it."""
    fake = _FakeFirewall()
    fake.error = None
    real = topo.OpnsenseClient

    def handler(request: httpx.Request) -> httpx.Response:
        if fake.error is not None:
            raise fake.error
        return fake.handler(request)

    def factory(base_url, key, secret, **kwargs):
        kwargs.update(transport=httpx.MockTransport(handler), requests_per_second=1000)
        return real(base_url, key, secret, **kwargs)

    monkeypatch.setattr(topo, "OpnsenseClient", factory)
    monkeypatch.setattr(reach, "CONFIRM_AFTER", timedelta(0))
    return fake


async def _source(name: str = "Edge firewall", base_url: str = BASE) -> dict:
    return await db_module.create_meraki_org(
        name, provider="opnsense", org_id="local", base_url=base_url, api_key=f"{KEY}:{SECRET}"
    )


async def _collect(org: dict) -> str | None:
    return await topo.collect_source_now(await db_module.get_meraki_org(org["id"]), "tester")


async def _alerts() -> list[dict]:
    return [a for a in await db_module.get_monitoring_alerts() if a["metric"] == "topology device"]


async def _host(org: dict) -> None:
    db = await db_module.get_db()
    try:
        await db.execute("INSERT INTO inventory_groups (id, name) VALUES (980, 'firewalls')")
        await db.execute(
            "INSERT INTO hosts (id, group_id, hostname, ip_address, monitoring_mode, source_provider,"
            " source_org_ref, source_device_id) VALUES (980, 980, 'fw', '192.0.2.1', 'full', 'opnsense', ?,"
            " 'd:fw-edge-1.example.com')",
            (org["id"],),
        )
        await db.commit()
    finally:
        await db.close()


async def test_a_firewall_that_cannot_be_connected_to_alerts_once_and_closes(notices, firewall):
    org = await _source()
    assert await _collect(org) in ("completed", "partial")

    firewall.error = httpx.ConnectTimeout("timed out")
    assert await _collect(org) == "failed"
    assert notices == [] and await _alerts() == []  # one failed read raises nothing

    await _collect(org)
    await _collect(org)
    (notice,) = notices
    cause = notice["outage_cause"]
    assert cause["cause"] and cause["evidence"]
    assert any("could not connect to the firewall" in line for line in cause["evidence"])
    (alert,) = await _alerts()
    assert alert["metric"] == "topology device" and alert["host_id"] is None

    firewall.error = None
    await _collect(org)
    assert [a for a in await _alerts() if not a["acknowledged"]] == []
    assert (await db_module.get_meraki_org(org["id"]))["unreachable_since"] == ""


def _wrapped(cause: Exception) -> httpx.ConnectError:
    error = httpx.ConnectError(str(cause))
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    "error",
    [
        _wrapped(ssl.SSLCertVerificationError("self-signed certificate")),
        _wrapped(socket.gaierror("Name or service not known")),
        _wrapped(ConnectionRefusedError("refused")),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("garbled"),
    ],
    ids=["certificate", "name", "refused", "slow answer", "unreadable"],
)
async def test_other_failures_are_no_outage(notices, firewall, error):
    org = await _source()
    await _collect(org)
    firewall.error = error
    await _collect(org)
    await _collect(org)
    assert notices == []


async def test_a_refused_key_is_no_outage(notices, firewall):
    org = await _source()
    await _collect(org)
    await db_module.update_meraki_org(org["id"], api_key=f"{KEY}:wrong")
    await _collect(org)
    await _collect(org)
    assert notices == []


async def test_a_failure_after_an_answer_is_not_unreachable(no_sleep):  # noqa: F811
    answers = [httpx.Response(200, json={})]

    def handler(request: httpx.Request) -> httpx.Response:
        if answers:
            return answers.pop()
        raise httpx.ConnectTimeout("timed out")

    async with OpnsenseClient(BASE, KEY, SECRET, transport=httpx.MockTransport(handler)) as client:
        await client.get("core/system/status")
        with pytest.raises(OpnsenseApiError) as raised:
            await client.get("core/system/status")
    assert raised.value.transport and not raised.value.unreachable


async def test_a_second_failure_right_after_the_first_waits(notices, firewall, monkeypatch):
    monkeypatch.setattr(reach, "CONFIRM_AFTER", timedelta(minutes=5))
    org = await _source()
    await _collect(org)
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    first = (await db_module.get_meraki_org(org["id"]))["unreachable_since"]
    await _collect(org)
    assert notices == []
    assert (await db_module.get_meraki_org(org["id"]))["unreachable_since"] == first


async def test_a_new_address_that_was_never_read_is_no_outage(notices, firewall):
    org = await _source()
    await _collect(org)
    await db_module.update_meraki_org(org["id"], base_url="https://fw2.example.com")
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    await _collect(org)
    assert notices == []


async def test_nothing_alerts_while_no_other_source_answers(notices, firewall):
    """Plexus may have lost its own network."""
    org = await _source()
    other = await _source("Other firewall", "https://203.0.113.10")
    await _collect(org)
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    await _collect(other)
    await _collect(org)
    assert notices == []

    # The other source, beyond the uplink, is read again: the network works.
    await db_module.update_meraki_org(
        other["id"], last_build_at="2099-01-01T00:00:00+00:00", last_build_status="success"
    )
    await _collect(org)
    assert len(notices) == 1


@pytest.mark.parametrize("provider", ["meraki", "aws"])
async def test_a_source_that_failed_since_it_answered_shows_nothing(notices, firewall, provider):
    """Plexus lost its own network after a brief failure of the firewall."""
    org = await _source()
    if provider == "meraki":
        ref = (await db_module.create_meraki_org("Cloud", provider=provider, org_id="1", api_key="key"))["id"]
    else:
        ref = 1  # a cloud account
    await _collect(org)
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    await db_module.record_source_status_read(provider, ref, ok=True)
    await db_module.record_source_status_read(provider, ref, ok=False, error="connection failed")
    await _collect(org)
    assert notices == []

    await db_module.record_source_status_read(provider, ref, ok=True)
    await _collect(org)
    assert len(notices) == 1


@pytest.mark.parametrize("provider", ["aws", "gcp"])
async def test_a_failing_cloud_account_beside_a_local_host_shows_nothing(notices, firewall, provider):
    """A host on Plexus's own network still answers when the uplink is gone."""
    org = await _source()
    account = await db_module.create_cloud_account(provider, "Cloud")
    host_group = await db_module.create_group("Local")
    host = await db_module.add_host(host_group, "local-switch", "10.0.0.5")
    await _collect(org)
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    await db_monitoring.create_monitoring_poll(host, poll_status="ok", icmp_alive=1)
    if provider == "aws":
        await db_module.record_source_status_read(provider, 1, ok=False, error="connection failed")
    else:  # read by discovery only
        await db_module.set_cloud_account_sync_status(account["id"], status="error", message="connection failed")
    await _collect(org)
    assert notices == []

    await db_module.set_cloud_account_sync_status(account["id"], status="success")
    await _collect(org)
    assert len(notices) == 1


async def test_a_local_source_does_not_show_that_the_uplink_works(notices, firewall):
    """The head office firewall is read over the LAN while its uplink is down."""
    org = await _source("Branch firewall", "https://203.0.113.20")
    local = await _source("Head office firewall", "https://10.0.0.1")
    await _collect(org)
    await _collect(local)
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    # The head office firewall still answers, over the LAN.
    await db_module.update_meraki_org(
        local["id"], last_build_at="2099-01-01T00:00:00+00:00", last_build_status="success"
    )
    await _collect(org)
    assert notices == []


@pytest.mark.parametrize("reset", [False, True], ids=["timeout", "reset"])
async def test_a_failed_tls_handshake_is_not_unreachable(monkeypatch, reset):
    async def allowed(*_args):
        return None

    async def serve(reader, writer):
        if not reset:
            await reader.read()  # says nothing until the client gives up
        writer.close()

    monkeypatch.setattr(client_module, "guard_api_host", allowed)
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        url = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        transport = httpx.AsyncHTTPTransport(verify=False)
        async with OpnsenseClient(url, KEY, SECRET, transport=transport, timeout=0.5, max_retries=0) as client:
            with pytest.raises(OpnsenseApiError) as raised:
                await client.get("core/system/status")
    assert raised.value.transport and not raised.value.unreachable


async def test_a_monitored_inventory_host_stands_for_the_firewall(notices, firewall):
    org = await _source()
    await _host(org)
    await _collect(org)
    await db_module.create_monitoring_alert(
        host_id=980, poll_id=None, alert_type="status", metric="host_down", message="Host down"
    )
    firewall.error = httpx.ConnectTimeout("timed out")
    await _collect(org)
    await _collect(org)
    assert notices == [] and await _alerts() == []
