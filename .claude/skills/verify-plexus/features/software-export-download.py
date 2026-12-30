"""Follow Software > Versions > Source > Export to Excel on a seeded scratch app."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drive
from workbook_download import download, sheets, signed_in

SOURCE = "byLabel(null, 'Source')"
EXPORT_LINK = "byText(null, 'Export to Excel')"


def capture(page: drive.Page, folder: Path, name: str, source: str) -> None:
    """Keep the visible selection and the actual link address together."""
    page.wait("return byText(null, 'load-rtr-000001') !== null;", "the seeded router on Versions")
    page.shot(folder, name)
    selected = page.js(f"return {SOURCE}?.value;")
    href = page.wait(
        f"const link = {EXPORT_LINK}; return link?.matches('a[download]') && link.getAttribute('href');",
        "the Export to Excel download link",
    )
    evidence = f"Source: {selected or 'All sources'}\nExport to Excel: {href}\n"
    print(evidence, end="")
    (folder / f"{name}-link.txt").write_text(evidence, encoding="utf-8")
    url = urlsplit(href)
    sources = parse_qs(url.query, keep_blank_values=True).get("source", [])
    expected = [source] if source else []
    if selected != source or url.path != "/api/software/export" or sources != expected:
        raise SystemExit("FAIL the Versions selection and export link do not match the requested source")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui", type=int, required=True, help="local Vite port")
    args = parser.parse_args()
    folder = drive.evidence_folder(None, f"software-export-{args.ui}")
    print(f"Evidence: {folder}")
    with signed_in(str(args.ui)) as (page, base):
        page.js("localStorage.setItem('plexus-new-ui', 'on');")
        page.navigate(base + "/software")
        page.wait(
            """return document.documentElement.dataset.ui === 'next' &&
               low(first('[aria-label="Software sections"] [aria-selected=true]')?.innerText) === 'versions';""",
            "Software > Versions in the new interface",
        )
        capture(page, folder, "01-all", "")
        page.fill(SOURCE, "Source", "inventory")
        capture(page, folder, "02-inventory", "inventory")
        path = download(page, folder, EXPORT_LINK)

    book = sheets(path)
    print(f"file: {path} ({path.stat().st_size} bytes)")
    if ["Source", "Inventory"] not in book["Summary"]:
        raise SystemExit("FAIL the workbook summary does not show the Inventory filter")
    devices = book["Devices"][1:]
    if not any(row[:2] == ["load-rtr-000001", "Inventory"] for row in devices):
        raise SystemExit("FAIL the inventory router is missing from the download")
    if any(row[1] != "Inventory" for row in devices):
        raise SystemExit("FAIL the download includes another source")
    print(f"EXPORT OK: {len(devices)} Inventory rows")


if __name__ == "__main__":
    main()
