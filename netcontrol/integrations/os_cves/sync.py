"""Download, parse and store the wanted vendor security feeds.

A feed is downloaded only while a host of its distribution reports
(``want`` notes it, ``WANTED_FOR``), at most every ``REFRESH_INTERVAL``,
and retried after ``RETRY_AFTER`` when a sync failed. The scheduled loop
(``os_cve_feed_loop``, started by ``netcontrol.app``) checks every
``CHECK_INTERVAL``; an administrator can sync now. One setting
(``enabled``) turns every download off.

Each download goes to a new private directory (``tempfile.mkdtemp``, mode
0700 on POSIX) through ``outbound_http.download_to_file`` (the outbound
address guard, a pinned address, TLS verification, no redirects, a byte
cap and a deadline). The parser runs in a child process
(``sandbox.run_parser``); its output is read twice in a worker thread:
once to check all of it (``records.read_records``), then in batches into
one transaction that replaces the feed's rows. Any failure keeps the
stored rows and records a short message of this module's own. The
directory is removed afterwards.

A feed made of monthly documents (``Feed.documents``, the Windows feed) is
downloaded one document at a time, each appended to the parser's one input
file after a line with its length, oldest first. Every document must
arrive: a month left out would hide its vulnerabilities, so one failed
download fails the sync and keeps the stored feed. Until the Windows
release deadline, the current month may be missing or list only other
products. Mark that month in the length header for the sandboxed parser.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from routes.db import os_cves as store

from netcontrol.integrations.os_cves import sandbox
from netcontrol.integrations.os_cves.assessment import MAX_FEED_AGE
from netcontrol.integrations.os_cves.feeds import FEEDS, MIB, WINDOWS_RELEASED_BY_DAY, Feed, document_ids
from netcontrol.integrations.os_cves.records import RecordError, Summary, read_records
from netcontrol.routes.net_guard import OutboundRequestError
from netcontrol.routes.outbound_http import DownloadError, ResponseTooLargeError, download_to_file
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.os_cves")

REFRESH_INTERVAL = timedelta(hours=12)
RETRY_AFTER = timedelta(hours=1)
WANTED_FOR = timedelta(days=14)
CHECK_INTERVAL_SECONDS = 600
INITIAL_DELAY_SECONDS = 90
DOWNLOAD_SECONDS = 900.0
BATCH_ROWS = 5000
INPUT_NAME = "feed.download"
PART_NAME = "document.download"
COPY_BYTES = 1024 * 1024
_lock = asyncio.Lock()
# Injectable for tests (httpx.MockTransport).
TRANSPORT: Any = None


def _true(value: str | None) -> bool:
    return str(value if value is not None else "true").strip().lower() in ("1", "true", "yes", "on")


async def enabled() -> bool:
    """Whether Plexus downloads the feeds (on unless an administrator turned it off)."""
    return _true((await store.get_settings()).get("enabled"))


async def set_enabled(value: bool) -> None:
    await store.set_setting("enabled", "true" if value else "false")


def running() -> bool:
    return _lock.locked()


def _time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _wanted(row: dict, now: datetime) -> bool:
    wanted_at = _time(row.get("wanted_at"))
    return wanted_at is not None and now - wanted_at <= WANTED_FOR


def due(row: dict, now: datetime, force: bool = False) -> bool:
    """Wanted, and (forced, or) stored longer ago than ``REFRESH_INTERVAL``
    with no attempt in the last ``RETRY_AFTER``."""
    if not _wanted(row, now):
        return False
    if force:
        return True
    fetched, attempted = _time(row.get("fetched_at")), _time(row.get("attempted_at"))
    stale = fetched is None or now - fetched >= REFRESH_INTERVAL
    return stale and (attempted is None or now - attempted >= RETRY_AFTER)


def download_error(exc: BaseException, feed: Feed) -> str:
    """A short message for a failed download, never the remote's own text."""
    if isinstance(exc, OutboundRequestError):
        return "the outbound address guard refused the feed host"
    if isinstance(exc, ResponseTooLargeError):
        return f"the download is larger than its limit of {feed.max_bytes // MIB} MB"
    if isinstance(exc, DownloadError):
        return str(exc)[:120]  # this module's own text with the status number
    if isinstance(exc, httpx.TimeoutException):
        return "the download did not finish in time"
    if isinstance(exc, httpx.HTTPError):
        return f"the download failed ({type(exc).__name__})"
    if isinstance(exc, OSError):
        return "the download could not be written to disk"
    return f"the download failed ({type(exc).__name__})"


def _check(path: Path, family: str) -> Summary:
    summary = Summary()
    for _ in read_records(str(path), family, summary):
        pass
    return summary


async def _batches(path: Path, family: str) -> AsyncIterator[tuple[str, list[tuple]]]:
    records = read_records(str(path), family)

    def take() -> dict[str, list[tuple]]:
        pending: dict[str, list[tuple]] = {}
        count = 0
        for record in records:
            pending.setdefault(record[0], []).append(record[1:])
            count += 1
            if count >= BATCH_ROWS:
                break
        return pending

    while True:
        pending = await asyncio.to_thread(take)
        if not pending:
            return
        for kind, rows in pending.items():
            yield kind, rows


async def _store(workdir: Path, feed: Feed, index: int, fetched_at: str) -> str:
    output = await sandbox.run_parser(
        workdir, feed.format, INPUT_NAME, feed.argument, output_name=f"records-{index}.tsv"
    )
    summary = await asyncio.to_thread(_check, output, feed.family)
    await store.replace_feed(
        feed.key,
        fetched_at,
        _batches(output, feed.family),
        definitions=summary.definitions,
        tests=summary.tests,
        rejected=summary.rejected,
    )
    await asyncio.to_thread(output.unlink)
    return "ok"


async def _store_checked(workdir: Path, feed: Feed, index: int, fetched_at: str) -> str:
    """``_store``, with every failure as the feed's outcome text."""
    try:
        return await _store(workdir, feed, index, fetched_at)
    except (sandbox.ParserError, RecordError) as exc:
        return str(exc)[:200]  # messages of those modules' own
    except Exception as exc:  # noqa: BLE001 - the stored feed stays as it was
        LOGGER.warning("os_cves: storing %s failed: %s", feed.key, type(exc).__name__)
        return f"storing the feed failed ({type(exc).__name__})"


def _append(part: Path, target: Path, *, pending: bool) -> None:
    """Add the document ``part`` to the parser input ``target`` after a
    line with its length, and remove it. The bytes are copied, never read."""
    with open(part, "rb") as source, open(target, "ab") as output:
        if pending:
            output.write(b"pending ")
        output.write(f"{part.stat().st_size}\n".encode("ascii"))
        shutil.copyfileobj(source, output, COPY_BYTES)
    part.unlink()


def _not_released_yet(name: str, names: list[str], now: datetime) -> bool:
    """Only the current month's Windows fixes may still be pending."""
    return len(names) > 1 and name == names[-1] and now.day <= WINDOWS_RELEASED_BY_DAY


async def _sync_documents(feed: Feed, now: datetime) -> dict[str, str]:
    workdir = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="plexus-os-cve-"))
    try:
        fetched_at = datetime.now(UTC).isoformat()
        names = document_ids(now, feed.documents)
        part = workdir / PART_NAME
        for name in names:
            pending = _not_released_yet(name, names, now)
            try:
                await download_to_file(
                    feed.url + name,
                    str(part),
                    max_bytes=feed.max_bytes,
                    total_timeout_s=DOWNLOAD_SECONDS,
                    transport=TRANSPORT,
                )
            except Exception as exc:  # noqa: BLE001 - every failure becomes a feed status
                if not (pending and isinstance(exc, DownloadError) and "HTTP 404," in str(exc)):
                    return {feed.key: download_error(exc, feed)}
                await asyncio.to_thread(part.unlink, True)
                continue
            try:
                await asyncio.to_thread(_append, part, workdir / INPUT_NAME, pending=pending)
            except OSError as exc:
                return {feed.key: download_error(exc, feed)}
        return {feed.key: await _store_checked(workdir, feed, 0, fetched_at)}
    finally:
        await asyncio.to_thread(shutil.rmtree, workdir, True)


async def _sync_url(url: str, group: list[Feed]) -> dict[str, str]:
    results: dict[str, str] = {}
    workdir = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="plexus-os-cve-"))
    try:
        fetched_at = datetime.now(UTC).isoformat()
        try:
            await download_to_file(
                url,
                str(workdir / INPUT_NAME),
                max_bytes=max(feed.max_bytes for feed in group),
                total_timeout_s=DOWNLOAD_SECONDS,
                transport=TRANSPORT,
            )
        except Exception as exc:  # noqa: BLE001 - every failure becomes a feed status
            for feed in group:
                results[feed.key] = download_error(exc, feed)
            return results
        for index, feed in enumerate(group):
            results[feed.key] = await _store_checked(workdir, feed, index, fetched_at)
        return results
    finally:
        await asyncio.to_thread(shutil.rmtree, workdir, True)


async def sync(force: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """Download and store every due feed (with ``force``, every wanted
    feed). Raises ``RuntimeError`` when a sync is already running."""
    if _lock.locked():
        raise RuntimeError("A feed sync is already running")
    async with _lock:
        if not await enabled():
            return {"status": "disabled", "feeds": {}}
        now = now or datetime.now(UTC)
        groups: dict[str, list[Feed]] = {}
        monthly: list[Feed] = []
        for row in await store.list_feeds():
            feed = FEEDS.get(row["feed"])
            if feed is None or not due(row, now, force):
                continue
            if feed.documents:
                monthly.append(feed)
            else:
                groups.setdefault(feed.url, []).append(feed)
        results: dict[str, str] = {}
        for url, group in groups.items():
            results.update(await _sync_url(url, group))
        for feed in monthly:
            results.update(await _sync_documents(feed, now))
        for key, outcome in results.items():
            if outcome != "ok":
                await store.record_failure(key, outcome)
                LOGGER.warning("os_cves: feed %s not updated: %s", key, outcome)
        failed = sum(outcome != "ok" for outcome in results.values())
        status = "completed" if not failed else ("failed" if failed == len(results) else "partial")
        return {"status": status, "feeds": results}


async def status(now: datetime | None = None) -> dict[str, Any]:
    """Every known feed with its download state, for the admin view."""
    now = now or datetime.now(UTC)
    rows = {row["feed"]: row for row in await store.list_feeds()}
    feeds = []
    for key, feed in FEEDS.items():
        row = rows.get(key) or {}
        fetched = _time(row.get("fetched_at"))
        feeds.append(
            {
                "feed": key,
                "label": feed.label,
                "url": feed.url,
                "wanted": _wanted(row, now),
                "wanted_at": row.get("wanted_at"),
                "fetched_at": row.get("fetched_at"),
                "attempted_at": row.get("attempted_at"),
                "state": row.get("state") or "pending",
                "error": row.get("error") or "",
                "stale": fetched is not None and now - fetched > MAX_FEED_AGE,
                "definitions": int(row.get("definitions") or 0),
                "tests": int(row.get("tests") or 0),
                "rejected": int(row.get("rejected") or 0),
            }
        )
    return {
        "enabled": await enabled(),
        "running": running(),
        "refresh_hours": int(REFRESH_INTERVAL.total_seconds() // 3600),
        "max_age_hours": int(MAX_FEED_AGE.total_seconds() // 3600),
        "sandbox": await sandbox.confinement(),
        "feeds": feeds,
    }


async def os_cve_feed_loop() -> None:
    """Sync the due feeds every ``CHECK_INTERVAL_SECONDS`` while turned on."""
    await asyncio.sleep(INITIAL_DELAY_SECONDS)
    while True:
        try:
            await sync()
        except RuntimeError:
            pass  # an on-demand sync is running
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            LOGGER.warning("os_cves: scheduled feed sync failed: %s", type(exc).__name__, exc_info=True)
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
