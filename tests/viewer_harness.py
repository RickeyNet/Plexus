"""Runs the scripts of an exported topology file (the offline viewer) in Node
against a stand-in page (``viewer_harness.js``, which lists the steps)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def run_viewer(html: str, tmp_path: Path, steps: list[dict], users: dict[str, str] | None = None) -> dict:
    """What a person who does ``steps`` in Path Mode of the file ``html`` gets:
    ``asked``, the requests the file hands its path tracer, and ``seen``, what
    each ``{"look": True}`` step saw. With ``users`` (the name of the connected
    user of each address) the tracer also answers, every flow as allowed."""
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("Node.js is needed to run the exported viewer's scripts")
        pytest.skip("Node.js is not installed; the exported viewer's scripts were not run")
    page = tmp_path / "exported.html"
    page.write_text(html, encoding="utf-8")
    harness = Path(__file__).with_name("viewer_harness.js")
    asked = [json.dumps(each) for each in (steps, users) if each is not None]
    ran = subprocess.run(  # noqa: S603 - a fixed command on files the test wrote
        [node, str(harness), str(page), *asked],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    return json.loads(ran.stdout)
