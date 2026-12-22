"""Cato Socket private MIB reader (netcontrol/integrations/cato/snmp.py)."""

import asyncio

from netcontrol.integrations.cato import snmp as cato

# Invented OIDs under a documentation enterprise number.
BASE = "1.3.6.1.4.1.99999.1"
SCALARS = {"version": f"{BASE}.1", "serial": f"{BASE}.2", "ha_role": f"{BASE}.3", "cloud_tunnel_state": f"{BASE}.4"}
ENTRY = f"{BASE}.10.1"
COLUMNS = {"name": 1, "state": 2}


def _run(coro):
    return asyncio.run(coro)


def _fakes(scalars, rows=None, complete=True):
    calls = {"get": [], "walk": []}

    async def get(oids):
        calls["get"].append(oids)
        return {o: scalars[o] for o in oids if o in scalars}

    async def walk_table(oid, cap):
        calls["walk"].append(oid)
        return (rows or {}), complete

    return get, walk_table, calls


def test_reads_scalars_and_wan_link_walk():
    scalars = {
        f"{SCALARS['version']}.0": "v30.0.1",
        f"{SCALARS['serial']}.0": "SN-EXAMPLE-1",
        f"{SCALARS['ha_role']}.0": "primary",
        f"{SCALARS['cloud_tunnel_state']}.0": "connected",
    }
    rows = {f"{ENTRY}.1.2": "wan-b", f"{ENTRY}.2.2": "up", f"{ENTRY}.1.1": "wan-a", f"{ENTRY}.2.1": "down"}
    get, walk, _ = _fakes(scalars, rows)
    status = _run(cato.read_socket_status(get, walk, scalar_oids=SCALARS, entry_oid=ENTRY, columns=COLUMNS))
    assert status["version"] == "v30.0.1"
    assert status["serial"] == "SN-EXAMPLE-1"
    assert status["ha_role"] == "primary"
    assert status["wan_links"] == [
        {"index": "1", "name": "wan-a", "state": "down"},
        {"index": "2", "name": "wan-b", "state": "up"},
    ]
    assert cato.host_identity(status) == ("", "v30.0.1", "SN-EXAMPLE-1")


def test_missing_oid_is_left_out_not_zero():
    scalars = {f"{SCALARS['version']}.0": "v28.0.25303"}  # an older Socket answers fewer objects
    get, walk, _ = _fakes(scalars)
    status = _run(cato.read_socket_status(get, walk, scalar_oids=SCALARS))
    assert status == {"version": "v28.0.25303"}


def test_placeholder_serial_is_dropped():
    assert cato.parse_socket_status({"serial": "N/A", "version": "v1"}) == {"version": "v1"}


def test_no_answer_returns_empty_and_skips_table():
    get, walk, calls = _fakes({})
    status = _run(cato.read_socket_status(get, walk, scalar_oids=SCALARS, entry_oid=ENTRY, columns=COLUMNS))
    assert status == {}
    assert calls["walk"] == []


def test_empty_table_gives_no_wan_links():
    get, walk, _ = _fakes({f"{SCALARS['version']}.0": "v30"}, rows={})
    status = _run(cato.read_socket_status(get, walk, scalar_oids=SCALARS, entry_oid=ENTRY, columns=COLUMNS))
    assert status == {"version": "v30"}
    assert "wan_links" not in status


def test_partial_table_walk_is_not_used():
    rows = {f"{ENTRY}.1.1": "wan-a"}
    get, walk, _ = _fakes({f"{SCALARS['version']}.0": "v30"}, rows, complete=False)
    status = _run(cato.read_socket_status(get, walk, scalar_oids=SCALARS, entry_oid=ENTRY, columns=COLUMNS))
    assert "wan_links" not in status


def test_nothing_confirmed_asks_the_socket_for_nothing():
    get, walk, calls = _fakes({"anything": "x"})
    assert _run(cato.read_socket_status(get, walk)) == {}
    assert calls == {"get": [], "walk": []}
