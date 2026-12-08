"""Config backups hold device secrets. A read-only ``config-backups`` user
gets the view, diff and search with the secrets masked
(``netcontrol.mcp.redact``) and no raw download; ``config-backups.write``
or an admin sees and downloads the backup as captured. Invented data only."""

from __future__ import annotations

import io
import threading
import zipfile

import netcontrol.routes.config_backups as config_backups
import pytest
import routes.database as db
from netcontrol.routes.config_visibility import MASK_IN_THREAD_CHARS

from mcp_helpers import admin_client, user_client

SECRET = "Sup3rS3cret-community"
OLD = f"hostname edge-sw1\nsnmp-server community {SECRET} RO\nusername netops secret 0 OldPass-123\n"
NEW = f"hostname edge-sw1\nsnmp-server community {SECRET} RO\nusername netops secret 0 NewPass-456\n"


@pytest.fixture
def setup(monkeypatch, request):
    admin = admin_client(monkeypatch, request)
    group = admin.post("/api/inventory", json={"name": "lab"})
    assert group.status_code == 201, group.text
    host = admin.post(
        f"/api/inventory/{group.json()['id']}/hosts",
        json={"hostname": "edge-sw1", "ip_address": "192.0.2.40", "device_type": "cisco_ios"},
    )
    assert host.status_code == 201, host.text
    host_id = int(host.json()["id"])
    reader = user_client(admin, "backup-reader", features=["config-backups"])
    writer = user_client(admin, "backup-writer", features=["config-backups", "config-backups.write"])
    return admin, reader, writer, host_id


async def _backups(host_id: int) -> tuple[int, int]:
    first = await db.create_config_backup(None, host_id, OLD, capture_method="manual")
    second = await db.create_config_backup(None, host_id, NEW, capture_method="manual")
    return first, second


def _no_secret(text: str) -> None:
    assert SECRET not in text and "OldPass-123" not in text and "NewPass-456" not in text


@pytest.mark.asyncio
async def test_read_only_user_sees_masked_text_and_cannot_download(setup):
    admin, reader, _writer, host_id = setup
    _first, second = await _backups(host_id)

    detail = reader.get(f"/api/config-backups/{second}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["secrets_masked"] is True
    assert "snmp-server community ******** RO" in body["config_text"]
    assert "hostname edge-sw1" in body["config_text"]
    _no_secret(detail.text)

    diff = reader.get(f"/api/config-backups/{second}/diff")
    assert diff.status_code == 200, diff.text
    assert diff.json()["secrets_masked"] is True
    _no_secret(diff.text)
    # Only the password changed: both sides mask it the same way, so a
    # read-only user sees no change (and never either value).
    assert diff.json()["diff_lines_added"] == 0

    found = reader.get("/api/config-backups/search", params={"q": "community", "mode": "substring"})
    assert found.status_code == 200, found.text
    assert found.json()["results"] and all(r["secrets_masked"] for r in found.json()["results"])
    _no_secret(found.text)
    # A search that only matched the secret value is dropped.
    guess = reader.get("/api/config-backups/search", params={"q": SECRET, "mode": "substring"})
    assert guess.json()["results"] == []

    for url in (f"/api/config-backups/{second}/download", "/api/config-backups/download"):
        resp = reader.get(url)
        assert resp.status_code == 403, url
        assert "config-backups.write" in resp.json()["error"]["message"]
        _no_secret(resp.text)


@pytest.mark.asyncio
async def test_writer_and_admin_see_and_download_the_raw_backup(setup):
    admin, _reader, writer, host_id = setup
    _first, second = await _backups(host_id)

    for client in (writer, admin):
        detail = client.get(f"/api/config-backups/{second}").json()
        assert SECRET in detail["config_text"] and not detail.get("secrets_masked")
        assert "NewPass-456" in client.get(f"/api/config-backups/{second}/diff").text
        single = client.get(f"/api/config-backups/{second}/download")
        assert single.status_code == 200 and SECRET in single.text
        bulk = client.get("/api/config-backups/download")
        assert bulk.status_code == 200, bulk.text
        with zipfile.ZipFile(io.BytesIO(bulk.content)) as zf:
            assert any(SECRET in zf.read(name).decode() for name in zf.namelist())
        hits = client.get("/api/config-backups/search", params={"q": SECRET, "mode": "substring"}).json()
        assert hits["results"] and not any(r.get("secrets_masked") for r in hits["results"])


# Five long lines of context before the matched line: the hit holds more
# text than ``MASK_IN_THREAD_CHARS``, so it is masked in a worker thread.
LONG = "".join(f" description long-line-{i} {'x' * 2000}\n" for i in range(5)) + OLD


def _record_threads(monkeypatch) -> dict[str, list[int]]:
    """Thread of the hit masking and of the loop that serves the search."""
    seen: dict[str, list[int]] = {"loop": [], "mask": []}
    real_rows, real_mask = config_backups._search_rows_to_mask, config_backups._mask_search_results

    async def rows_to_mask(*args, **kwargs):
        seen["loop"].append(threading.get_ident())
        return await real_rows(*args, **kwargs)

    def mask(*args, **kwargs):
        seen["mask"].append(threading.get_ident())
        return real_mask(*args, **kwargs)

    monkeypatch.setattr(config_backups, "_search_rows_to_mask", rows_to_mask)
    monkeypatch.setattr(config_backups, "_mask_search_results", mask)
    return seen


@pytest.mark.parametrize(("text", "threaded"), [(LONG, True), (OLD, False)])
@pytest.mark.asyncio
async def test_search_masks_large_hits_in_a_thread_and_small_ones_inline(setup, monkeypatch, text, threaded):
    _admin, reader, writer, host_id = setup
    await db.create_config_backup(None, host_id, text, capture_method="manual")
    seen = _record_threads(monkeypatch)
    params = {"q": "community", "mode": "substring", "context_lines": 5}

    found = reader.get("/api/config-backups/search", params=params)
    assert found.status_code == 200, found.text
    hits = found.json()["results"]
    assert hits and all(r["secrets_masked"] for r in hits)
    _no_secret(found.text)
    assert (config_backups._search_text_size(found.json()) >= MASK_IN_THREAD_CHARS) is threaded
    raw = writer.get("/api/config-backups/search", params=params).json()["results"]
    assert raw and SECRET in raw[0]["match_line"] and not raw[0].get("secrets_masked")

    assert len(seen["mask"]) == len(seen["loop"]) == 2
    for loop_thread, mask_thread in zip(seen["loop"], seen["mask"], strict=True):
        assert (mask_thread != loop_thread) is threaded


@pytest.mark.parametrize("text", [LONG, OLD])
@pytest.mark.asyncio
async def test_search_masking_error_fails_the_request_instead_of_unmasking(setup, monkeypatch, text):
    _admin, reader, _writer, host_id = setup
    await db.create_config_backup(None, host_id, text, capture_method="manual")

    def broken(_text: str, **_kwargs) -> str:
        raise RuntimeError("masking failed")

    monkeypatch.setattr(config_backups, "redact_config_text", broken)
    found = reader.get("/api/config-backups/search", params={"q": "community", "mode": "substring", "context_lines": 5})
    assert found.status_code == 500
    _no_secret(found.text)


@pytest.mark.asyncio
async def test_search_lists_masked_match_lines_without_those_that_matched_only_a_secret(setup):
    """Every matching line of a hit is masked for a read-only user, and a
    line that matched only in a secret is left out of ``matches`` and its
    count; the writer sees every line as captured."""
    _admin, reader, writer, host_id = setup
    text = "hostname edge-sw1\ninterface Gi1/0/1\n description uplink NewPass\nusername netops secret 0 NewPass-456\n"
    await db.create_config_backup(None, host_id, text, capture_method="manual")
    params = {"q": "NewPass", "mode": "substring", "max_matches": 10, "latest_only": True}

    masked = reader.get("/api/config-backups/search", params=params)
    assert masked.status_code == 200, masked.text
    [hit] = masked.json()["results"]
    assert hit["secrets_masked"] is True
    assert hit["matches"] == [{"line_number": 3, "line": " description uplink NewPass"}]
    assert hit["match_count"] == 1
    _no_secret(masked.text)

    [raw] = writer.get("/api/config-backups/search", params=params).json()["results"]
    assert [m["line_number"] for m in raw["matches"]] == [3, 4]
    assert raw["match_count"] == 2
