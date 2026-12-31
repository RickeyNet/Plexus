"""Linux package and Windows Server CVE assessment on the server (docs/os-cve-feeds.md).

Plexus downloads the distributions' security feeds; the host collectors
(``netcontrol.ubuntu_host_monitor``, ``netcontrol.server_health_agent``)
download nothing and report only what is installed. This module is the
whole interface between the two halves:

- ``want``: a collector of this distribution reports here, so its feed is
  one to keep downloaded. Cheap; called on every report that carries an
  inventory.
- ``assess``: the CVE check of one reported inventory against the stored
  feed.

The inventory (``packages``) is what a collector reports and the report
models validate (``netcontrol.routes.host_monitor.PackagesCheck``)::

    {"status": "ok", "manager": "dpkg", "total": 2,
     "rows": [["libssl3", "3.0.13-0ubuntu3.5", "openssl", "3.0.13-0ubuntu3.5"],
              ["zlib1g", "1:1.3.dfsg-3.1ubuntu2.1", "zlib", "1:1.3.dfsg-3.1ubuntu2.1"]]}

``manager`` ``dpkg``: one row per installed binary package, ``[name,
version, source package, source version]``. ``manager`` ``pacman``: one row
per native package, ``[name, version]``. ``total`` is the number installed;
more than ``len(rows)`` means the collector cut the list, and an assessment
of a cut list is never a clean result. ``manager`` ``windows``: one row per
installed update, ``[KB number]``; the server is judged by its exact build,
which it reports as ``kernel`` (``10.0.20348.2227``), with Microsoft's
security update data.

``assess`` answers a dictionary that validates as
``netcontrol.routes.host_monitor.CveCheck``: ``status`` ``ok`` with
``total``, ``counts``, ``findings`` (the first 100 by severity),
``feed_fetched_at`` and ``incomplete``; ``unsupported`` when no feed covers
the distribution and release; ``unavailable`` when there is no inventory or
the feed is not downloaded yet; ``disabled`` when the feed downloads are
turned off; ``error`` when the feed is too old to trust, the inventory is
cut, or (Windows) the build is not exact or not one the data covers.

The implementation is in the sibling modules: ``feeds`` (the feed
catalogue), ``sync`` (download, sandboxed parse and store; the scheduled
loop), ``sandbox`` and ``feed_parser`` (the parser child process),
``records`` (the check of its output), ``assessment`` (matching) and
``versions`` (dpkg and pacman version ordering).
"""

from __future__ import annotations

import time
from typing import Any

from routes.db import os_cves as store

from netcontrol.bounded_map import BoundedDict
from netcontrol.integrations.os_cves import sync
from netcontrol.integrations.os_cves.assessment import assess_feed
from netcontrol.integrations.os_cves.feeds import feed_for
from netcontrol.telemetry import configure_logging

LOGGER = configure_logging("plexus.os_cves")
# How often one feed's "wanted" time is written while hosts keep reporting.
WANT_WRITE_SECONDS = 3600
_wanted_written: BoundedDict = BoundedDict(64)


async def want(distro: str, release: str, codename: str) -> None:
    """Note that a host of this distribution (``ID``, ``VERSION_ID`` and
    ``VERSION_CODENAME`` of its os-release) reports an inventory."""
    feed = feed_for(distro, release, codename)
    if feed is None:
        return
    now = time.monotonic()
    last = _wanted_written.get(feed.key)
    if last is not None and now - last < WANT_WRITE_SECONDS:
        return
    _wanted_written[feed.key] = now
    try:
        await store.note_wanted(feed.key)
    except Exception as exc:  # noqa: BLE001 - a report must not fail on this
        _wanted_written.pop(feed.key, None)
        LOGGER.warning("os_cves: could not note feed %s as wanted: %s", feed.key, type(exc).__name__)


async def assess(
    *,
    distro: str,
    release: str,
    codename: str,
    kernel: str,
    packages: dict[str, Any] | None,
) -> dict[str, Any]:
    """The CVE check of one inventory (see the module text)."""
    feed = feed_for(distro, release, codename)
    if feed is None:
        return {"status": "unsupported"}
    if not await sync.enabled():
        return {"status": "disabled"}
    return await assess_feed(feed, kernel, packages)
