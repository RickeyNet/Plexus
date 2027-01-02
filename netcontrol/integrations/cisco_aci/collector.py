"""Read APIC fabric identity first, then independent fabric and external connection families."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from . import config
from .client import CiscoAciApiError, CiscoAciClient, count
from .model import FIELDS, PARTITIONED, REQUIRED, project
from .source import verify_identity


async def _partition(
    client: CiscoAciClient, name: str, root: str, size: int, scan: config.Scan | None = None,
) -> list[dict]:
    """Only publish a contiguous, stable partition. Discard a torn read and retry once."""
    for attempt in range(2):
        rows: list[dict] = []
        policy = config.Partition() if scan is not None and name in config.CONFIG_FIELDS else None
        page = 0
        total = None
        try:
            while True:
                body = await client.page(name, page, size, root)
                observed_at = datetime.now(UTC).isoformat()
                current = count(body.get("totalCount"))
                if current > 100_000:
                    raise CiscoAciApiError("too_large", total=current)
                if total is None:
                    total = current
                if total != current or len(body["imdata"]) != min(size, total - len(rows)):
                    raise CiscoAciApiError("paging")
                for item in body["imdata"]:
                    try:
                        row = project(name, item, root)
                        if policy is not None:
                            policy.add(name, item[name]["attributes"])
                    except ValueError:
                        raise CiscoAciApiError("schema") from None
                    if rows and row["dn"] <= rows[-1]["dn"]:
                        raise CiscoAciApiError("paging")
                    rows.append(row)
                if policy is not None:
                    policy.pages.append((rows[-1]["dn"] if rows else "", observed_at))
                if len(rows) == total:
                    # The same retry/discard rules apply to the projection and
                    # its page times. Neither belongs in the map snapshot.
                    if scan is not None and policy is not None:
                        scan.setdefault(name, {})[root] = policy
                    return rows
                page += 1
        except CiscoAciApiError as exc:
            if attempt or exc.kind not in ("paging", "schema") or exc.stop:
                raise CiscoAciApiError(
                    exc.kind, stop=exc.stop, read=name, page=page, total=exc.total if exc.total is not None else total,
                ) from None
            client.stats["retries"] += 1
    raise AssertionError


async def collect_faults(client: CiscoAciClient, binding: dict | None) -> tuple[dict, list[dict], list[dict]]:
    """Validate the fabric in the same session as the complete fault partition."""
    if binding is not None and binding.get("address") != client.base_url:
        raise CiscoAciApiError("binding", stop=True)
    async with client.session():
        nodes = await _partition(client, "fabricNode", "", 500)
        observers = await _partition(client, "infraCont", "", 500)
        confirmed = verify_identity(client.base_url, nodes, observers, binding)
        return confirmed, nodes, await _partition(client, "faultInst", "", 500)


async def _family(client: CiscoAciClient, raw: dict, name: str, size: int, scan: config.Scan | None) -> bool:
    """Split an oversized pod by its visible nodes, keeping successful siblings."""
    children: dict[str, list[str]] = defaultdict(list)
    roots = deque([""])
    if name in PARTITIONED:
        for node in raw["fabricNode"]:
            children[node["dn"].rsplit("/", 1)[0]].append(node["dn"])
        roots = deque(sorted(set(children) | {pod["dn"] for pod in raw["fabricPod"] or []}))
    part = raw["parts"][name]
    split_totals: dict[str, int | None] = {}
    received: Counter[str] = Counter()
    rows: list[dict] = []
    successes = 0
    start = client.stats["pages"]
    stopped = False
    while roots:
        root = roots.popleft()
        try:
            batch = await _partition(client, name, root, size, scan)
        except CiscoAciApiError as exc:
            if exc.kind == "too_large" and children.get(root):
                split_totals[root] = exc.total
                roots.extend(children[root])
                continue
            if name in REQUIRED:
                raise
            part["reason"] = exc.kind
            raw["errors"].append({"class": name, "page": exc.page, "reason": exc.kind})
            if exc.stop:
                stopped = True
                break
        else:
            rows.extend(batch)
            if root:
                received[root.rsplit("/", 1)[0]] += len(batch)
            successes += 1
    # A restricted reader may see fewer nodes than the pod query covered.
    # Disjoint node DNs make their counts additive, but a missing total is
    # not proof that the visible nodes account for every result.
    for pod, expected in split_totals.items():
        if expected is None or received[pod] != expected:
            reason = "split_unverified" if expected is None else "split_count_mismatch"
            if part["reason"] == "not_tried":
                part["reason"] = reason
            raw["errors"].append({
                "class": name, "reason": reason, "expected": expected, "received": received[pod],
            })
    if successes:
        raw[name] = rows
    if part["reason"] == "not_tried":
        part.update(complete=True, reason="complete" if rows else "empty", collected_at=datetime.now(UTC).isoformat())
    part.update(items=len(rows), pages=client.stats["pages"] - start, partitions=successes)
    return stopped


async def collect_cisco_aci(
    client: CiscoAciClient, progress: Callable[[str], None] | None = None, *,
    binding: dict | None = None, page_size: int = 500,
    capture_config: bool = False, previous_config: dict | None = None,
) -> dict[str, Any]:
    """Return a private, projected scan. Pass the saved binding on subsequent reads.

    Inaccessible classes are None, successful empty reads are [], and a partially
    readable partitioned class keeps its complete partitions with complete=False.
    The caller must not replace a saved binding with a partial scan.
    """
    if not 1 <= page_size <= 500:
        raise ValueError("APIC page size must be between 1 and 500")
    if binding is not None and binding.get("address") != client.base_url:
        raise CiscoAciApiError("binding", stop=True)
    raw: dict[str, Any] = dict.fromkeys(FIELDS)
    raw["parts"] = {name: {"complete": False, "reason": "not_tried"} for name in FIELDS}
    raw["errors"] = []
    raw["stopped"] = False
    scan: config.Scan | None = {} if capture_config else None
    async with client.session():
        for name in FIELDS:
            if progress:
                progress(f"Cisco ACI: {name}")
            if await _family(client, raw, name, page_size, scan):
                raw["stopped"] = True
                break
            if name == "infraCont":
                raw["binding"] = verify_identity(client.base_url, raw["fabricNode"], raw["infraCont"], binding)
        if scan is not None and not raw["stopped"]:
            capture = await asyncio.to_thread(config.prepare, raw, previous_config, scan)
            raw["config_version"] = capture
            if capture and capture.windows:
                if progress:
                    progress("Cisco ACI: aaaModLR")
                since = min(start for start, _ in capture.windows.values())
                try:
                    rows = await _partition(client, "aaaModLR", since, page_size)
                except CiscoAciApiError as exc:
                    # The policy read succeeded. Don't lose it or infer an
                    # author from a partial log or the collecting account.
                    raw["errors"].append({"class": "aaaModLR", "page": exc.page, "reason": exc.kind})
                else:
                    await asyncio.to_thread(capture.attribute, rows)
    raw["stats"] = dict(client.stats)
    raw["complete"] = not raw["errors"]
    return raw


async def check_access(client: CiscoAciClient, *, binding: dict | None = None) -> dict:
    """Use the collection reads themselves; no test writes or inferred global visibility."""
    raw = await collect_cisco_aci(client, binding=binding)
    ok = not raw["stopped"]
    return {"ok": ok, "binding": raw["binding"] if ok else None, "parts": raw["parts"], "errors": raw["errors"]}
