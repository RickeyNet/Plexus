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

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drive  # noqa: E402 - the skill's driver, one folder up
from workbook_download import download, sheets, signed_in

EXPORT_LINK = "first('a[download][href^=\"/api/ipam/export\"]')"


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    folder = Path(sys.argv[2]).resolve()
    if folder == drive.REPO or drive.REPO in folder.parents:
        print(f"FAIL {folder} is inside the repo: use a folder outside it")
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    with signed_in(sys.argv[1]) as (page, base):
        page.navigate(base + "/ipam")
        href = page.wait(
            f"const a = {EXPORT_LINK}; return a ? a.getAttribute('href') : null;", "the Export to Excel link"
        )
        print(f"link: {href}")
        # The toolbar moves while the subnet list loads: a click sent then misses the link.
        page.wait("return first('table.data-table tbody tr') ? 1 : null;", "the subnet list")
        path = download(page, folder, EXPORT_LINK)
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
