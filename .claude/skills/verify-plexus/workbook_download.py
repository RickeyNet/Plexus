"""Shared headless browser and workbook reader for Export to Excel journeys."""

from __future__ import annotations

import re
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from html import unescape
from pathlib import Path

import drive


@contextmanager
def signed_in(ui: str) -> Iterator[tuple[drive.Page, str]]:
    """Open a fresh browser and sign in as the scratch database's dev admin."""
    base = drive.base_url(ui)
    browser = drive.Browser(None, None, (1440, 900), False)
    try:
        with drive.connect(browser.page_ws, max_size=None, open_timeout=15) as ws:
            page = drive.Page(ws, 30)
            print(drive.sign_in(page, base, drive.DEFAULT_USER, drive.DEFAULT_PASSWORD))
            yield page, base
    finally:
        browser.close()


def download(page: drive.Page, folder: Path, link: str) -> Path:
    """Click Export to Excel and wait for the file the browser saved."""
    before = {p.name: p.stat().st_mtime for p in folder.iterdir()}
    page.call(
        "Browser.setDownloadBehavior",
        {"behavior": "allow", "downloadPath": str(folder), "eventsEnabled": True},
    )
    page.settle()
    page.click(link, "Export to Excel")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        done = [
            p
            for p in folder.iterdir()
            if p.suffix == ".xlsx" and before.get(p.name) != p.stat().st_mtime and p.stat().st_size
        ]
        if done:
            return done[0]
        time.sleep(0.5)
        page.js("return 1;")  # keeps the browser's events read while waiting
    raise SystemExit(f"FAIL no .xlsx reached {folder} within 60 s of the click")


def sheets(path: Path) -> dict[str, list[list[str]]]:
    """Each sheet of a workbook as rows of cell texts (standard library only)."""
    with zipfile.ZipFile(path) as book:
        if book.testzip() is not None:
            raise SystemExit("FAIL the download is a damaged zip")
        names = book.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for item in re.findall(r"<si>(.*?)</si>", book.read("xl/sharedStrings.xml").decode("utf-8"), re.S):
                shared.append(unescape("".join(re.findall(r"<t[^>]*>(.*?)</t>", item, re.S))))
        titles = re.findall(r'<sheet\b[^>]*\bname="([^"]*)"', book.read("xl/workbook.xml").decode("utf-8"))
        files = sorted(
            (n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)),
            key=lambda n: int(re.findall(r"\d+", n)[-1]),
        )
        out: dict[str, list[list[str]]] = {}
        for title, name in zip(titles, files, strict=True):
            rows: list[list[str]] = []
            for row in re.findall(r"<row\b[^>]*>(.*?)</row>", book.read(name).decode("utf-8"), re.S):
                cells: list[str] = []
                for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                    value = "".join(re.findall(r"<(?:v|t)\b[^>]*>(.*?)</(?:v|t)>", body or "", re.S))
                    cells.append(shared[int(value)] if 't="s"' in attrs and value else unescape(value))
                rows.append(cells)
            out[unescape(title)] = rows
        return out
