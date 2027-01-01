import datetime as _dt
import sys

# Python 3.11 added datetime.UTC as a convenience alias.  Polyfill it for
# older interpreters so the production code (which uses ``from datetime import
# UTC``) can be imported without modification during tests.
if sys.version_info < (3, 11) and not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.UTC

import asyncio
import os
import tempfile
import threading
from urllib.parse import unquote, urlsplit, urlunsplit

import pytest

# ── Test database (PostgreSQL only) ─────────────────────────────────────────
#
# Plexus runs on PostgreSQL only, and so does the suite.  PLEXUS_TEST_PG_URL
# is REQUIRED and names a throwaway database, e.g.
#
#     postgresql://plexus:<password>@127.0.0.1:5432/plexus_test
#
# The database named in the URL is DESTROYED and recreated over and over, so
# the name must end in ``_test`` and must not be ``plexus`` (the dev
# database); otherwise pytest refuses to start.  The suite never falls back to
# APP_DATABASE_URL: scripts/dev-env.ps1 / dev-env.sh export that for the
# developer's live database, and the suite DROPs whatever it is pointed at.
#
# At session start the schema is built once (init_db) into
# ``<name>_template``; before each test that follows a test which touched the
# database, ``<name>`` is dropped and re-cloned from that template (CREATE
# DATABASE ... TEMPLATE), so every test starts from the post-init_db state.
# Under pytest-xdist each worker gets its own ``<name>_<worker>`` database.
# See DEVSETUP.md.
_PG_TEST_URL_RAW = os.environ.get("PLEXUS_TEST_PG_URL", "").strip()
_PG_MODE_ERROR = ""
_PG_TEST_URL = ""  # URL of the per-test database (what the app connects to)
_PG_TEMPLATE_URL = ""
_PG_MAINT_URL = ""  # the "postgres" maintenance database, for DROP/CREATE
_PG_DB_NAME = ""
_PG_TEMPLATE_NAME = ""


def _pg_url_with_db(parts, name: str) -> str:
    return urlunsplit((parts.scheme, parts.netloc, "/" + name, parts.query, parts.fragment))


if not _PG_TEST_URL_RAW:
    _PG_MODE_ERROR = (
        "PLEXUS_TEST_PG_URL is not set. The test suite runs on PostgreSQL only and needs a "
        "throwaway database it may DROP and recreate, e.g. "
        "PLEXUS_TEST_PG_URL=postgresql://plexus:<password>@127.0.0.1:5432/plexus_test "
        "(the name must end in '_test'). It never falls back to APP_DATABASE_URL. See DEVSETUP.md."
    )
else:
    _parts = urlsplit(_PG_TEST_URL_RAW)
    _configured_name = unquote(_parts.path.lstrip("/"))
    if _parts.scheme not in ("postgresql", "postgres"):
        _PG_MODE_ERROR = f"PLEXUS_TEST_PG_URL must be a postgresql:// URL (got scheme {_parts.scheme!r})"
    elif not _configured_name:
        _PG_MODE_ERROR = "PLEXUS_TEST_PG_URL must name a database (postgresql://user:pw@host:port/<name>_test)"
    elif _configured_name == "plexus" or not _configured_name.endswith("_test"):
        _PG_MODE_ERROR = (
            f"PLEXUS_TEST_PG_URL names database {_configured_name!r}; the suite DROPS and "
            "recreates that database, so its name must end in '_test' and must not be "
            "'plexus' (the dev database). Refusing to run."
        )
    else:
        _worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
        _PG_DB_NAME = f"{_configured_name}_{_worker}" if _worker else _configured_name
        _PG_TEMPLATE_NAME = f"{_PG_DB_NAME}_template"
        _PG_TEST_URL = _pg_url_with_db(_parts, _PG_DB_NAME)
        _PG_TEMPLATE_URL = _pg_url_with_db(_parts, _PG_TEMPLATE_NAME)
        _PG_MAINT_URL = _pg_url_with_db(_parts, "postgres")

if _PG_MODE_ERROR:
    # Fail fast, before anything imports routes.* with whatever
    # APP_DATABASE_URL the shell happens to carry.
    raise pytest.UsageError(_PG_MODE_ERROR)

# Pin the app to the per-test database before anything imports routes.*.
os.environ["APP_DB_ENGINE"] = "postgres"
os.environ["APP_DATABASE_URL"] = _PG_TEST_URL

import routes.database as _db  # noqa: E402
import routes.db.audit as _db_audit  # noqa: E402
import starlette.testclient as _stc  # noqa: E402

# Belt and braces: routes.database may already have been imported (pytest
# plugins, rootdir conftest, ...) before the environment was pinned above.
_db.APP_DATABASE_URL = _PG_TEST_URL


def pytest_configure(config):
    # Normally unreachable (the import-time check above raises first); kept so
    # the guard holds even if this module is ever loaded as a plain plugin.
    if _PG_MODE_ERROR or not _PG_TEST_URL:
        raise pytest.UsageError(_PG_MODE_ERROR or "PLEXUS_TEST_PG_URL is required")

    # Workers import the app concurrently during collection. Racing to create
    # session.key (or replace its empty stub) can lose a whole module on one
    # worker, changing the file counts used to assign every shard.
    if _worker:
        keys = tempfile.TemporaryDirectory(prefix="plexus-session-")
        config.add_cleanup(keys.cleanup)
        patch = pytest.MonkeyPatch()
        config.add_cleanup(patch.undo)
        patch.setenv("APP_SESSION_KEY_FILE", os.path.join(keys.name, "session.key"))


def pytest_collection_modifyitems(config, items):
    """Keep only this shard's tests when ``PLEXUS_TEST_SHARD`` is set (CI's
    ``test-shard`` jobs; see ``ci_shards.py``)."""
    from ci_shards import assign_files, parse_shard

    try:
        shard = parse_shard(os.environ.get("PLEXUS_TEST_SHARD", ""))
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc
    if shard is None:
        return
    index, total = shard
    files = [item.nodeid.split("::", 1)[0] for item in items]
    shard_of = assign_files(files, total)
    kept = [item for item, name in zip(items, files, strict=True) if shard_of[name] == index]
    dropped = [item for item, name in zip(items, files, strict=True) if shard_of[name] != index]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept


# ── Per-loop pools and per-test database reset ──────────────────────────────
#
# The app keeps ONE module-global asyncpg pool, created on whichever loop
# first calls get_db().  Production has a single loop; the suite does not:
# pytest-asyncio gives every test its own loop, sync tests call asyncio.run()
# repeatedly, and TestClient runs the app on a portal-thread loop that can be
# live at the same time as the test's own loop.  An asyncpg pool is bound to
# its loop, so get_db()'s pool lookup is replaced with one that keeps a pool
# per running loop, and close_db_pool() closes the calling loop's pool.
# After each test every remaining pool is closed (or, if its loop is already
# gone, terminated) so nothing survives into the next test.

_pg_pools: dict = {}  # loop -> asyncpg pool
_pg_pool_locks: dict = {}  # loop -> asyncio.Lock
_pg_registry_lock = threading.Lock()
_pg_dirty = True  # the per-test DB must be (re)cloned before the next test


async def _pg_get_pool_per_loop():
    global _pg_dirty
    _pg_dirty = True
    loop = asyncio.get_running_loop()
    with _pg_registry_lock:
        pool = _pg_pools.get(loop)
        lock = _pg_pool_locks.setdefault(loop, asyncio.Lock())
    if pool is not None and not pool._closed:
        _db._pg_pool = pool
        return pool
    async with lock:
        with _pg_registry_lock:
            pool = _pg_pools.get(loop)
        if pool is None or pool._closed:
            # Mirror routes.database._get_pg_pool, which pins the session
            # time zone so TEXT timestamps cast to timestamptz compare to NOW(),
            # and uses the same connection class (the trimmed pool reset).
            pool = await _db.asyncpg.create_pool(
                _db.APP_DATABASE_URL,
                min_size=1,
                max_size=10,
                server_settings={"timezone": "UTC"},
                **_db._pool_connection_options(),
            )
            with _pg_registry_lock:
                _pg_pools[loop] = pool
    _db._pg_pool = pool
    return pool


_orig_close_db_pool = _db.close_db_pool


async def _pg_close_db_pool_per_loop():
    loop = asyncio.get_running_loop()
    with _pg_registry_lock:
        pool = _pg_pools.pop(loop, None)
        _pg_pool_locks.pop(loop, None)
    # The original closes whatever _db._pg_pool holds.
    _db._pg_pool = pool
    await _orig_close_db_pool()


_db._get_pg_pool = _pg_get_pool_per_loop
_db.close_db_pool = _pg_close_db_pool_per_loop


def _pg_dispose_pools_sync() -> None:
    """Close every per-loop pool from synchronous teardown."""
    with _pg_registry_lock:
        items = list(_pg_pools.items())
        _pg_pools.clear()
        _pg_pool_locks.clear()
    _db._pg_pool = None
    for loop, pool in items:
        try:
            if not loop.is_closed() and not loop.is_running():
                loop.run_until_complete(asyncio.wait_for(pool.close(), timeout=5))
                continue
        except Exception:
            pass
        try:
            pool.terminate()
        except Exception:
            # The loop is closed, so the transports cannot be aborted
            # cleanly; the server side is reaped by DROP DATABASE ... FORCE.
            pass


def _pg_run(coro):
    """Run admin coroutines on a private loop (never touches the test's loop)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _pg_admin(*statements: str) -> None:
    conn = await _db.asyncpg.connect(_PG_MAINT_URL)
    try:
        for stmt in statements:
            await conn.execute(stmt)
    finally:
        await conn.close()


def _pg_clone_test_db() -> None:
    _pg_run(
        _pg_admin(
            f'DROP DATABASE IF EXISTS "{_PG_DB_NAME}" WITH (FORCE)',
            f'CREATE DATABASE "{_PG_DB_NAME}" TEMPLATE "{_PG_TEMPLATE_NAME}"',
        )
    )


async def _pg_forget_new_install_settings() -> None:
    """Drop the settings migration 0245 stores on a new install, so a test
    that starts the app gets the defaults of ``MONITORING_DEFAULTS`` (what an
    updated install has). ``tests/test_port_links.py`` covers the migration."""
    conn = await _db.get_db()
    try:
        await conn.execute("DELETE FROM auth_settings WHERE key = 'monitoring'")
        await conn.commit()
    finally:
        await conn.close()


# The build runs outside every test, so pytest-timeout does not cover it.
_PG_TEMPLATE_BUILD_LIMIT_S = 600


def _pg_build_template() -> None:
    _pg_run(
        _pg_admin(
            f'DROP DATABASE IF EXISTS "{_PG_TEMPLATE_NAME}" WITH (FORCE)',
            f'CREATE DATABASE "{_PG_TEMPLATE_NAME}"',
        )
    )
    saved_url = _db.APP_DATABASE_URL
    _db.APP_DATABASE_URL = _PG_TEMPLATE_URL
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(asyncio.wait_for(_db.init_db(), _PG_TEMPLATE_BUILD_LIMIT_S))
        loop.run_until_complete(_pg_forget_new_install_settings())
        loop.run_until_complete(_pg_close_db_pool_per_loop())
    finally:
        loop.close()
        _pg_dispose_pools_sync()
        _db._held.set(None)
        _db.APP_DATABASE_URL = saved_url


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    """Build the template before the first test, not inside it: a session
    fixture counts against that test's ``timeout``, and building the schema on
    a fresh server takes most of it."""
    option = session.config.option
    # Nothing will run: --collect-only, no tests, or collection errors.
    if option.collectonly or not session.items:
        return
    if session.testsfailed and not option.continue_on_collection_errors:
        return
    _pg_build_template()


@pytest.fixture(autouse=True)
def _pg_fresh_database():
    """Give the test a pristine clone of the template DB."""
    global _pg_dirty
    if _pg_dirty:
        _pg_dispose_pools_sync()
        _pg_clone_test_db()
        _pg_dirty = False
    # Row ids restart with the database, so rate-limit windows keyed by them
    # (an MCP token id, a user id) must restart too, or a run of fast tests
    # that each create "token 1" shares one window and gets throttled.
    from netcontrol.routes import state as _state

    _state.API_RATE_LIMIT_TRACKER.clear()
    # Failed sign-ins of one test must not delay the next test's logins.
    _state.LOGIN_USERNAME_FAILURES.clear()
    # /api/health serves one database probe to every caller for a short time;
    # a test must not get the result of the test before it.
    _state.HEALTH_PROBE.update(error="NotProbed", expires=0.0)
    # The poll's SNMP health memory (tables a host answered empty, BGP peers
    # and OSPF neighbors seen up) is keyed by host id.
    from netcontrol import health_checks as _health_checks

    _health_checks.forget_all()
    # Readers with a cadence of their own, also keyed by host id: a sensor
    # table a host answered empty is skipped for an hour, and a QoS read is
    # due only some polls. Left alone, "host 1" of an earlier test decides
    # what the poll of this test's "host 1" walks.
    from netcontrol import measured_values as _measured_values, qos_health as _qos_health

    _measured_values.forget_all()
    _qos_health.forget_all()
    # Hardware component reads: hosts marked stale by an event, reads being stored.
    from netcontrol import hardware_components as _hardware_components

    _hardware_components.forget_all()
    # The dashboard, topology, cloud topology and software overview serve a
    # cached payload for a short time (``netcontrol.payload_cache``); a test
    # must not get the payload of the test before it.
    from netcontrol import payload_cache as _payload_cache

    _payload_cache.clear_all()
    # Parsed topology snapshots, keyed by snapshot id (and a cloud's org_ref):
    # ids restart with the database, so a test would read the snapshot an
    # earlier test cached under the same id.
    from netcontrol.routes import meraki_topology as _meraki_topology

    _meraki_topology._SNAPSHOT_CACHE.clear()
    # The auth path keeps user rows, features and object scopes across
    # requests, keyed by ids that restart with the database.
    from netcontrol import authz_cache as _authz_cache

    _authz_cache.invalidate()
    yield


# ── Leaked TestClient tracking ───────────────────────────────────────────────
#
# Several test files call ``client.__enter__()`` in a plain helper and never
# exit the client.  Each leak leaves the app's portal thread, event loop and
# ~24 background loop tasks running for the rest of the pytest process.  Those
# zombie loops keep doing DB work against the *current* module-level state
# (the pool registry, asyncio locks) from a foreign thread, which corrupts
# later tests: asyncio primitives are not thread-safe, so a leaked loop
# contending on a lock can leave the active test's waiter unwoken forever —
# order-dependent hangs and flaky failures.
#
# Wrap __enter__/__exit__ to keep a registry of live clients, and force-close
# any leftovers after each test.

_live_clients: list = []
_orig_enter = _stc.TestClient.__enter__
_orig_exit = _stc.TestClient.__exit__


def _tracking_enter(self):
    result = _orig_enter(self)
    _live_clients.append(self)
    return result


def _tracking_exit(self, *exc):
    # Idempotent: tests/fixtures may close explicitly while a helper-registered
    # finalizer (or this conftest's safety net) also fires. The second exit of
    # an already-shut-down client must be a no-op, not an error.
    if getattr(self, "_plexus_exited", False):
        return None
    self._plexus_exited = True
    try:
        return _orig_exit(self, *exc)
    finally:
        try:
            _live_clients.remove(self)
        except ValueError:
            pass


_stc.TestClient.__enter__ = _tracking_enter
_stc.TestClient.__exit__ = _tracking_exit


@pytest.fixture(autouse=True)
def _reset_db_singleton():
    """Close leaked TestClients and dispose shared DB state after every test.

    pytest-asyncio gives each test its own event loop, and many sync tests
    call asyncio.run() repeatedly (a fresh, then-closed loop each time).  The
    asyncpg pools are owned by the loops that built them, so without teardown
    a pool would leak into the next test and make failures depend on run
    order.  Tearing them down here keeps each test isolated; the helper is
    loop-independent, so it is safe whether or not a loop is still live.
    """
    yield
    # Shut down leaked clients first: their lifespan shutdown needs the DB
    # machinery still intact, and nothing they hold may survive into the
    # next test.
    while _live_clients:
        client = _live_clients.pop()
        client._plexus_exited = True
        try:
            _orig_exit(client, None, None)
        except Exception:
            pass
    # A test that failed mid-section must not leave a held connection behind.
    _db._held.set(None)
    # Pools are bound to (now mostly closed) per-test loops.
    _pg_dispose_pools_sync()
    # A test (or leaked client) that repointed the app must not leave the
    # next test aimed at another database.
    _db.APP_DATABASE_URL = _PG_TEST_URL
    # Same hazard for the audit chain lock: if a test's loop closes while a
    # task is suspended inside add_audit_event's critical section, the task
    # is abandoned mid-`async with` and the lock stays held forever.  The
    # next acquire (e.g. app-lifespan audit writes) would then wait on a
    # release that never comes — an order-dependent hang, not a failure.
    _db_audit._audit_chain_lock = asyncio.Lock()
    # The address -> host id maps of the syslog, trap and flow listeners are
    # loaded from the database (host add / edit / remove reloads the first
    # one) and live for the whole process, while every test gets a fresh
    # database: an entry left by one test would name a host id of a database
    # that is gone, and the next test's messages from that address would
    # belong to no host, depending on run order.
    listener_sources = sys.modules.get("netcontrol.listener_sources")
    if listener_sources is not None:
        # Cleared in place: the flow collector's exporter cache is this dict.
        listener_sources.INVENTORY_ADDRESSES.clear()
        listener_sources.INVENTORY_HOSTNAMES.clear()
    metrics_engine = sys.modules.get("netcontrol.routes.metrics_engine")
    if metrics_engine is not None:
        metrics_engine._host_ip_cache.clear()


@pytest.fixture(autouse=True)
def _trap_decode_stays_inline(monkeypatch):
    """Decode every trap on the loop, however slow the machine is.

    The trap receiver defers a datagram to its decode process once inline
    decoding has used its share of the current second
    (``metrics_engine._TRAP_DECODE_BUDGET_SECONDS``), and that share is
    counted for the whole process. Trap tests read the event buffer right
    after a datagram, so under coverage on a slow runner a few of them in
    one second would find it empty. The decode budget tests set their own
    budget (the ``budget`` fixture of tests/test_snmp_traps.py).
    """
    metrics_engine = sys.modules.get("netcontrol.routes.metrics_engine")
    if metrics_engine is not None:
        monkeypatch.setattr(metrics_engine, "_TRAP_DECODE_BUDGET_SECONDS", float("inf"))
    yield


@pytest.fixture
def count_queries(monkeypatch):
    """The SQL of every statement sent through the database layer during the
    test, in order (``query_counter.count_statements``; ``clear()`` it before
    the measured call)."""
    import query_counter

    return query_counter.count_statements(monkeypatch)


# ── Outbound name resolution ─────────────────────────────────────────────────
#
# The outbound SSRF guard (netcontrol/routes/net_guard.py) resolves every
# host name it checks and refuses a name that does not resolve. Tests name
# invented hosts (``*.example.com``), so the suite answers every name with a
# documentation address instead of asking a real DNS server: no lookup leaves
# the machine and the result does not depend on the network. ``localhost``
# keeps its loopback answer. A test that needs another answer (a failed
# lookup, a metadata address) patches ``net_guard._getaddrinfo`` itself.
FAKE_RESOLVED_ADDRESS = "198.51.100.80"


def _fake_getaddrinfo(host, port=None, *args, **kwargs):
    import socket as _socket

    name = str(host or "").strip().lower().rstrip(".")
    if name in ("localhost", "localhost.localdomain"):
        return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("127.0.0.1", port or 0))]
    return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", (FAKE_RESOLVED_ADDRESS, port or 0))]


@pytest.fixture(autouse=True)
def _fake_outbound_dns(monkeypatch):
    from netcontrol.routes import net_guard

    monkeypatch.setattr(net_guard, "_getaddrinfo", _fake_getaddrinfo)
