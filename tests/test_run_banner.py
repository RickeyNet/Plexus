"""templates/run.py: the startup banner on a console with and without box-drawing characters.

No database: runs DB-free with ``pytest --noconftest tests/test_run_banner.py``.
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("plexus_run", REPO_ROOT / "templates" / "run.py")
assert _spec is not None and _spec.loader is not None
run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run)


def _banner(**changes) -> str:
    fields = {"protocol": "http", "port": 8080, "bind_host": "127.0.0.1", "https": False, "dev_bootstrap": False}
    return run.startup_banner(**{**fields, **changes})


def test_banner_is_an_even_box_with_the_addresses():
    banner = _banner()
    lines = banner.strip("\n").split("\n")
    assert len({len(line) for line in lines}) == 1
    assert lines[0].startswith("╔") and lines[-1].startswith("╚")
    assert "URL:     http://localhost:8080" in banner and "Docs:    http://localhost:8080/docs" in banner
    assert "Bind:    127.0.0.1 (localhost only)" in banner and "Disabled (use --https)" in banner
    assert "First boot: admin password printed to stderr" in banner
    exposed = _banner(protocol="https", port=18443, bind_host="0.0.0.0", https=True, dev_bootstrap=True)
    assert "https://localhost:18443/docs" in exposed and "0.0.0.0 (network)" in exposed
    assert "HTTPS:   Enabled" in exposed and "Default login:  admin / netcontrol" in exposed
    assert len({len(line) for line in exposed.strip("\n").split("\n")}) == 1


def test_banner_is_unchanged_where_the_console_can_write_it():
    banner = _banner()
    assert run.console_safe(banner, "utf-8") == banner


@pytest.mark.parametrize("encoding", ["cp1252", "ascii", None, "no-such-codec"])
def test_banner_is_ascii_where_the_console_cannot_write_it(encoding):
    banner = _banner()
    safe = run.console_safe(banner, encoding)
    assert safe.isascii() and safe != banner
    lines = safe.strip("\n").split("\n")
    assert lines[0] == lines[-1] == "+" + "=" * 54 + "+"
    assert all(line.startswith("|") and line.endswith("|") for line in lines[1:-1])
    assert "URL:     http://localhost:8080" in safe
    if encoding == "cp1252":
        # What output redirected on Windows is: a strict stream of the ANSI code page.
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        with pytest.raises(UnicodeEncodeError):
            print(banner, file=stream)
        print(safe, file=stream)


def test_other_characters_the_console_lacks_become_question_marks():
    assert run.console_safe("Bind: Ω", "cp1252") == "Bind: ?"
