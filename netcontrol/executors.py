"""Dedicated thread pools for long blocking work, and process pools for
CPU-bound work.

``asyncio.to_thread`` runs on the loop's default executor, which also serves
password hashing and every short blocking call (file reads, DNS, the SSRF
guard). Work that holds a thread for seconds to minutes (an SSH poll, a whole
Ansible run, a CloudWatch Logs Insights wait) gets a pool of its own here, so
a burst of it queues behind itself instead of delaying a login.

``await run_long_blocking(pool, fn, *args, **kwargs)`` is ``to_thread`` on the
named pool: the caller's ``contextvars`` (correlation id, request context)
are copied into the thread the same way. Pools are created on first use and
closed by ``shutdown_pools`` in the app lifespan; a pool used after that is
created again (tests start several app lifespans in one process).

CPU-bound pure-Python work gains nothing from a thread (it holds the GIL).
``await run_in_process(pool, fn, *args)`` runs it in a worker process of
its own (``ProcessPool``), started with ``spawn`` on every platform (no
fork of a process with threads and an event loop); ``fn`` and its
arguments and result must pickle, and ``fn`` should live in a module that
imports little, since each worker imports it. A process pool is also
created on first use, closed by ``shutdown_process_pool`` (or
``shutdown_pools``), and dropped when a worker dies, to be created again
on next use.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import multiprocessing
import threading
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Literal

__all__ = [
    "LongPool",
    "ProcessPool",
    "configure_pool",
    "pool_size",
    "process_pool_running",
    "run_in_process",
    "run_long_blocking",
    "shutdown_pools",
    "shutdown_process_pool",
]

LongPool = Literal["ssh", "ansible", "cloud"]
ProcessPool = Literal["trap_decode"]

# Workers per pool until ``configure_pool`` sets another size:
# - ssh: one per concurrent device poll (the lifespan sets it to the
#   monitoring ``poll_concurrency``).
# - ansible: one per running playbook (the lifespan sets it to the job
#   concurrency limit, ``APP_MAX_CONCURRENT_JOBS``).
# - cloud: the CloudWatch Insights waits; the flow puller runs at most four
#   accounts at once, and a manual pull may overlap the scheduled one.
_DEFAULT_SIZES: dict[str, int] = {"ssh": 16, "ansible": 4, "cloud": 8}
_MAX_WORKERS = 256

_sizes: dict[str, int] = dict(_DEFAULT_SIZES)
_pools: dict[str, ThreadPoolExecutor] = {}
_lock = threading.Lock()


def configure_pool(pool: LongPool, max_workers: int) -> None:
    """Size ``pool`` (1 to 256 workers). Takes effect when the pool is next
    created: call it before first use, as the lifespan does."""
    if pool not in _DEFAULT_SIZES:
        raise ValueError(f"unknown executor pool: {pool}")
    with _lock:
        _sizes[pool] = max(1, min(_MAX_WORKERS, int(max_workers)))


def pool_size(pool: LongPool) -> int:
    """The worker count ``pool`` has, or will have when it is created."""
    return _sizes[pool]


def _executor(pool: LongPool) -> ThreadPoolExecutor:
    with _lock:
        executor = _pools.get(pool)
        if executor is None:
            if pool not in _DEFAULT_SIZES:
                raise ValueError(f"unknown executor pool: {pool}")
            executor = ThreadPoolExecutor(max_workers=_sizes[pool], thread_name_prefix=f"plexus-{pool}")
            _pools[pool] = executor
        return executor


async def run_long_blocking[**P, R](pool: LongPool, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
    """Run ``fn(*args, **kwargs)`` on the dedicated ``pool`` and return its
    result, like ``asyncio.to_thread`` (context variables included)."""
    loop = asyncio.get_running_loop()
    ctx = contextvars.copy_context()
    call = functools.partial(ctx.run, fn, *args, **kwargs)
    return await loop.run_in_executor(_executor(pool), call)


def shutdown_pools() -> None:
    """Close every pool without waiting: queued work is cancelled, and a
    thread still running (an Ansible run past the shutdown grace) finishes on
    its own. Sizes set by ``configure_pool`` are kept. The process pools are
    closed too."""
    with _lock:
        pools = list(_pools.values())
        _pools.clear()
    for executor in pools:
        executor.shutdown(wait=False, cancel_futures=True)
    for name in list(_process_pools):
        shutdown_process_pool(name)


# ── Process pools ────────────────────────────────────────────────────────────

# Worker processes per process pool:
# - trap_decode: the SNMP trap receiver's BER decode past its event loop
#   budget (netcontrol.routes.metrics_engine). One process decodes about
#   1,000 small v2c traps a second, which is more than the per-source rate
#   limits admit from a handful of sources, and costs one interpreter's
#   memory; more would only move the bottleneck to the loop's own share.
_PROCESS_SIZES: dict[str, int] = {"trap_decode": 1}
_process_pools: dict[str, ProcessPoolExecutor] = {}


def _new_process_pool(pool: str) -> ProcessPoolExecutor:
    """A new ``pool`` with its worker processes started. The first submit
    starts them (tens of milliseconds on Windows), so this runs on a
    thread, not the event loop."""
    executor = ProcessPoolExecutor(max_workers=_PROCESS_SIZES[pool], mp_context=multiprocessing.get_context("spawn"))
    executor.submit(int)
    return executor


def _close_new_pool(started: asyncio.Future) -> None:
    if not started.cancelled() and started.exception() is None:
        started.result().shutdown(wait=False, cancel_futures=True)


async def _process_executor(pool: ProcessPool) -> ProcessPoolExecutor:
    """The open ``pool``, started on a thread when there is none. A caller
    cancelled while it starts leaves no pool behind."""
    executor = _process_pools.get(pool)
    if executor is not None:
        return executor
    if pool not in _PROCESS_SIZES:
        raise ValueError(f"unknown process pool: {pool}")
    started = asyncio.ensure_future(asyncio.to_thread(_new_process_pool, pool))
    try:
        executor = await asyncio.shield(started)
    except asyncio.CancelledError:
        started.add_done_callback(_close_new_pool)
        raise
    with _lock:
        current = _process_pools.setdefault(pool, executor)
    if current is not executor:
        executor.shutdown(wait=False, cancel_futures=True)
    return current


async def run_in_process[**P, R](pool: ProcessPool, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs) -> R:
    """Run ``fn(*args, **kwargs)`` in a worker process of ``pool`` and
    return its result. A pool whose worker died (``BrokenProcessPool``,
    raised to the caller) is dropped, so the next call starts a new one."""
    executor = await _process_executor(pool)
    try:
        return await asyncio.get_running_loop().run_in_executor(executor, functools.partial(fn, *args, **kwargs))
    except BrokenProcessPool:
        with _lock:
            if _process_pools.get(pool) is executor:
                del _process_pools[pool]
        executor.shutdown(wait=False, cancel_futures=True)
        raise


def process_pool_running(pool: ProcessPool) -> bool:
    """Whether ``pool`` has been created and not closed since."""
    return pool in _process_pools


def shutdown_process_pool(pool: str) -> bool:
    """Close ``pool`` without waiting: queued work is cancelled and its
    worker exits after the call it is running. True when it was open."""
    with _lock:
        executor = _process_pools.pop(pool, None)
    if executor is None:
        return False
    executor.shutdown(wait=False, cancel_futures=True)
    return True
