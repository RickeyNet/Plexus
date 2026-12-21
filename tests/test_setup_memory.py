"""deploy/setup.sh sizes the container and Postgres memory to the host.

DB-free: run with --noconftest.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from shell_harness import bash_path, write_script

REPO = Path(__file__).resolve().parent.parent
BASH = bash_path()

pytestmark = pytest.mark.skipif(BASH is None, reason="bash is not installed")


def _run_setup(
    tmp_path: Path,
    memory_mb: str | None,
    env_text: str | None = None,
    meminfo_kb: int | None = None,
    extra_stubs: dict[str, str] | None = None,
    meminfo_text: str | None = None,
):
    root = tmp_path / "checkout"
    (root / "deploy").mkdir(parents=True)
    shutil.copy(REPO / "deploy" / "setup.sh", root / "deploy" / "setup.sh")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    # setup.sh needs openssl and docker only for the certificate and the check.
    write_script(
        stubs / "openssl",
        "#!/bin/bash\nwhile [ $# -gt 0 ]; do case \"$1\" in -keyout|-out) : > \"$2\"; shift;; esac; shift; done\n",
    )
    write_script(stubs / "docker", "#!/bin/bash\necho 'Docker stub 1.0'\n")
    for name, body in (extra_stubs or {}).items():
        write_script(stubs / name, body)
    env_path = root / ".env"
    if env_text is not None:
        env_path.write_text(env_text, newline="\n")
    env = dict(os.environ)
    env["PATH"] = f"{stubs}{os.pathsep}{env['PATH']}"
    env.pop("PLEXUS_SETUP_MEMORY_MB", None)
    if meminfo_text is not None:
        meminfo = tmp_path / "meminfo"
        meminfo.write_text(meminfo_text, newline="\n")
        env["PLEXUS_SETUP_MEMINFO"] = meminfo.as_posix()
    elif meminfo_kb is not None:
        meminfo = tmp_path / "meminfo"
        meminfo.write_text(f"MemTotal:       {meminfo_kb} kB\nMemFree:        1000 kB\n", newline="\n")
        env["PLEXUS_SETUP_MEMINFO"] = meminfo.as_posix()
    if memory_mb is not None:
        env["PLEXUS_SETUP_MEMORY_MB"] = memory_mb
    proc = subprocess.run(
        [BASH, "deploy/setup.sh"], cwd=root, env=env, capture_output=True, text=True, encoding="utf-8"
    )
    values = {}
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                key, _, value = line.partition("=")
                values[key] = value
    return proc, values, env_path


@pytest.mark.parametrize(
    ("memory_mb", "app", "postgres", "shared", "cache", "work"),
    [
        ("8192", "3072m", "2048m", "512MB", "1024MB", "8MB"),  # smallest supported: compose defaults
        ("32768", "8192m", "8192m", "2048MB", "4096MB", "16MB"),  # medium
        ("131072", "8192m", "32768m", "8192MB", "16384MB", "32MB"),  # large
    ],
)
def test_new_env_gets_memory_settings(tmp_path, memory_mb, app, postgres, shared, cache, work):
    proc, values, _ = _run_setup(tmp_path, memory_mb)
    assert "WARNING" not in proc.stdout
    assert values["PLEXUS_APP_MEMORY_LIMIT"] == app
    assert values["POSTGRES_MEMORY_LIMIT"] == postgres
    assert values["NGINX_MEMORY_LIMIT"] == "256m"
    assert values["POSTGRES_SHARED_BUFFERS"] == shared
    assert values["POSTGRES_EFFECTIVE_CACHE_SIZE"] == cache
    assert values["POSTGRES_WORK_MEM"] == work
    # The rest of the file is still written.
    assert values["APP_DB_ENGINE"] == "postgres"
    assert values["POSTGRES_PASSWORD"]


def test_small_server_warns_and_still_sizes(tmp_path):
    proc, values, _ = _run_setup(tmp_path, "4096")
    assert "smallest supported" in proc.stdout
    assert values["PLEXUS_APP_MEMORY_LIMIT"] == "1280m"
    assert values["POSTGRES_MEMORY_LIMIT"] == "832m"
    # Room is left for the operating system.
    total = int(values["PLEXUS_APP_MEMORY_LIMIT"][:-1]) + int(values["POSTGRES_MEMORY_LIMIT"][:-1]) + 256
    assert total <= 4096 - 1024


def test_existing_env_is_never_changed(tmp_path):
    original = "APP_PORT=9999\nPOSTGRES_PASSWORD=keepme\nPOSTGRES_SHARED_BUFFERS=64MB\n"
    proc, _, env_path = _run_setup(tmp_path, "32768", env_text=original)
    assert env_path.read_text(encoding="utf-8") == original
    assert "left unchanged" in proc.stdout


def test_existing_env_with_memory_settings_is_quiet(tmp_path):
    original = "PLEXUS_APP_MEMORY_LIMIT=5g\n"
    proc, _, env_path = _run_setup(tmp_path, "32768", env_text=original)
    assert env_path.read_text(encoding="utf-8") == original
    assert "left unchanged" not in proc.stdout


def test_unreadable_memory_leaves_compose_defaults(tmp_path):
    proc, values, _ = _run_setup(tmp_path, "not-a-number")
    assert "PLEXUS_APP_MEMORY_LIMIT" not in values
    assert "compose defaults apply" in proc.stdout


def test_real_meminfo_of_an_8_gib_server_is_not_below_the_minimum(tmp_path):
    # A server sold as 8 GiB reports about 7.8 GiB in MemTotal (7,940 MiB here).
    proc, values, _ = _run_setup(tmp_path, None, meminfo_kb=7940 * 1024)
    assert "WARNING" not in proc.stdout
    assert values["PLEXUS_APP_MEMORY_LIMIT"] == "3072m"
    assert values["POSTGRES_MEMORY_LIMIT"] == "2048m"
    assert values["POSTGRES_SHARED_BUFFERS"] == "512MB"


def test_real_meminfo_of_a_7_gib_server_warns(tmp_path):
    proc, values, _ = _run_setup(tmp_path, None, meminfo_kb=6900 * 1024)
    assert "smallest supported" in proc.stdout
    assert int(values["PLEXUS_APP_MEMORY_LIMIT"][:-1]) < 3072


def test_readable_meminfo_but_silent_awk_falls_back_to_sysctl(tmp_path):
    # meminfo is readable but awk finds no MemTotal (as when awk is missing or
    # prints nothing): detection must go on to sysctl (16 GiB here).
    proc, values, _ = _run_setup(
        tmp_path,
        None,
        meminfo_text="MemFree:        1000 kB\n",
        extra_stubs={"sysctl": "#!/bin/bash\necho 17179869184\n"},
    )
    assert "compose defaults apply" not in proc.stdout
    assert values["PLEXUS_APP_MEMORY_LIMIT"] != "3072m"
    assert values["POSTGRES_MEMORY_LIMIT"] != "2048m"
