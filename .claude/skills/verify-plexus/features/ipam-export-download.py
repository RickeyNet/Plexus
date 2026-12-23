"""Download check of ipam-overlaps-export-fill.md: sign in, open Assets > IPAM,
click **Export to Excel** as a user would, keep the file the browser
downloads and read it. ``drive.py`` does not keep downloads, so this runs its
own headless browser through the same helpers.

    .venv/Scripts/python.exe .claude/skills/verify-plexus/features/ipam-export-download.py <ui port> <folder> [text ...]

``<folder>`` (outside the repo, made when missing) gets the workbook. Each
``text`` must be a cell value of the workbook, or of one sheet when written
``Sheet name=text`` (``Subnets=192.0.2.0/29``). Prints the sheets with their
row counts and ends ``EXPORT OK``; exit 1 when the download does not come, is
no workbook or a text is missing.
"""

from __future__ import annotations

import re
import sys
import time
import zipfile
from html import unescape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drive  # noqa: E402 - the skill's driver, one folder up

EXPORT_LINK = "first('a[download][href^=\"/api/ipam/export\"]')"


def download(ui: str, folder: Path) -> Path:
    """Click Export to Excel in a signed-in page; the file the browser saved."""
    base = drive.base_url(ui)
    before = {p.name: p.stat().st_mtime for p in folder.iterdir()}
    browser = drive.Browser(None, None, (1440, 900), False)
    try:
        with drive.connect(browser.page_ws, max_size=None, open_timeout=15) as ws:
            page = drive.Page(ws, 30)
            print(drive.sign_in(page, base, drive.DEFAULT_USER, drive.DEFAULT_PASSWORD))
            page.call(
                "Browser.setDownloadBehavior",
                {"behavior": "allow", "downloadPath": str(folder), "eventsEnabled": True},
            )
            page.navigate(base + "/ipam")
            href = page.wait(
                f"const a = {EXPORT_LINK}; return a ? a.getAttribute('href') : null;", "the Export to Excel link"
            )
            print(f"link: {href}")
            # The toolbar moves while the subnet list loads: a click sent then misses the link.
            page.wait("return first('table.data-table tbody tr') ? 1 : null;", "the subnet list")
            page.settle()
            page.click(EXPORT_LINK, "Export to Excel")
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
    finally:
        browser.close()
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


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    folder = Path(sys.argv[2]).resolve()
    if folder == drive.REPO or drive.REPO in folder.parents:
        print(f"FAIL {folder} is inside the repo: use a folder outside it")
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    path = download(sys.argv[1], folder)
    book = sheets(path)
    print(f"file: {path} ({path.stat().st_size} bytes)")
    for title, rows in book.items():
        print(f"sheet {title!r}: {len(rows)} rows, header {rows[0][:6] if rows else []}")
    ok = True
    for wanted in sys.argv[3:]:
        title, _, text = wanted.partition("=") if "=" in wanted else ("", "", wanted)
        if title and title not in book:
            print(f"MISSING sheet {title!r}")
            ok = False
            continue
        where = [title] if title else list(book)
        hits = [(name, row) for name in where for row in book[name] if text in row]
        print(f"{'found  ' if hits else 'MISSING'} {wanted}" + (f": {hits[0][1][:8]}" if hits else ""))
        ok = ok and bool(hits)
    print("EXPORT OK" if ok else "EXPORT FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
