#!/usr/bin/env python3
"""Start the current code on a database that an earlier commit made.

The test suite builds every database from nothing, where the base schema
(``routes.database.SCHEMA``) creates each table with all of its columns. An
installed database is older: its tables exist already, ``CREATE TABLE IF NOT
EXISTS`` leaves them as they are, and the base schema runs before the
migrations on every start. A statement of the base schema that needs what a
migration adds therefore passes every test and stops the app at its first
start after an update.

This check does what an update does:

1. ``init_db()`` of the earlier commit (``--from-ref``) makes a database,
   and the built-in compliance profiles of that commit are stored in it, as
   its first start stores them.
2. ``init_db()`` of the working tree starts on it, twice (the update, then
   a restart).
3. The result is compared with a database the working tree makes from
   nothing: a table or column the new one has and the updated one lacks is
   one the base schema got without a migration.
4. The stored profiles are compared with the built-in ones of the working
   tree: a rule that differs was changed without a migration, and an
   installed profile keeps the old one.

Usage:
    python tools/upgrade_check.py --from-ref <commit, tag or branch>

``PLEXUS_TEST_PG_URL`` names the test database (``..._test``), as for the
suite. The check drops and creates ``<name>_upgrade_test`` and
``<name>_upgrade_fresh_test`` on the same server and leaves ``<name>_test``
alone. Exit code 0: passed, 1: the update fails, 2: the check could not run.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg

ROOT = Path(__file__).resolve().parent.parent
# What the app does first at every start (netcontrol/app.py, lifespan).
START = "import asyncio, routes.database as d; asyncio.run(d.init_db())"
# What the first start stores besides (routes/seed.py): what a migration of it has to rewrite.
STORE_PROFILES = """
import asyncio, json
import routes.database as d
from routes.builtin_compliance_profiles import BUILTIN_PROFILES

async def store():
    for name, description, severity, rules in BUILTIN_PROFILES:
        await d.create_compliance_profile(name, description, json.dumps(rules), severity, "system")

asyncio.run(store())
"""
# The fields of a compliance rule that only explain it. Plexus shows the stored text.
RULE_TEXT = frozenset(
    {
        "applies_when",
        "remediation_description",
        "remediation_impact",
        "remediation_risk",
        "remediation_needs_edit",
    }
)
# The directories init_db() imports from.
CODE_PATHS = ("routes", "netcontrol")
START_TIMEOUT = 600
COLUMNS_SQL = """SELECT table_name, column_name FROM information_schema.columns
                 WHERE table_schema = 'public'"""


class CheckError(Exception):
    """The check could not run (exit code 2)."""


def _with_db(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, parts.fragment))


def _database_urls() -> tuple[str, str, str]:
    """``(maintenance, upgrade, fresh)`` URLs from ``PLEXUS_TEST_PG_URL``."""
    url = os.environ.get("PLEXUS_TEST_PG_URL", "").strip()
    parts = urlsplit(url)
    name = parts.path.lstrip("/")
    if parts.scheme not in ("postgresql", "postgres") or not name.endswith("_test") or "/" in name:
        raise CheckError(
            "PLEXUS_TEST_PG_URL must be postgresql://user:pw@host:port/<name>_test "
            "(this check drops and creates <name>_upgrade_test and <name>_upgrade_fresh_test)"
        )
    stem = name.removesuffix("_test")
    return _with_db(url, "postgres"), _with_db(url, f"{stem}_upgrade_test"), _with_db(url, f"{stem}_upgrade_fresh_test")


def _database_name(url: str) -> str:
    return urlsplit(url).path.lstrip("/")


async def _recreate(maintenance: str, *urls: str) -> None:
    conn = await asyncpg.connect(maintenance)
    try:
        for url in urls:
            name = _database_name(url)
            await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


async def _drop(maintenance: str, *urls: str) -> None:
    conn = await asyncpg.connect(maintenance)
    try:
        for url in urls:
            await conn.execute(f'DROP DATABASE IF EXISTS "{_database_name(url)}" WITH (FORCE)')
    finally:
        await conn.close()


async def _columns(url: str) -> set[tuple[str, str]]:
    conn = await asyncpg.connect(url)
    try:
        return {(row["table_name"], row["column_name"]) for row in await conn.fetch(COLUMNS_SQL)}
    finally:
        await conn.close()


async def _stored_profiles(url: str) -> dict[str, str]:
    conn = await asyncpg.connect(url)
    try:
        return {row["name"]: row["rules"] for row in await conn.fetch("SELECT name, rules FROM compliance_profiles")}
    finally:
        await conn.close()


def stale_rules(stored: dict[str, str], builtin: list[tuple[str, str, str, list[dict]]]) -> list[str]:
    """``profile / rule: the fields that differ`` for each rule of the
    ``stored`` profiles (name -> rules JSON) that is not as the built-in rule
    of that profile and name. One without its condition (``applies_if``) is
    no such rule: Plexus reads that from the built-in rule."""
    found = []
    for profile, _description, _severity, rules in builtin:
        new_rules = {rule["name"]: rule for rule in rules}
        for old in json.loads(stored.get(profile, "[]")):
            new = new_rules.get(old["name"])
            if new is None:
                continue
            differs = {field for field in (old.keys() | new.keys()) - RULE_TEXT if old.get(field) != new.get(field)}
            if "applies_if" not in old:
                differs.discard("applies_if")
            if differs:
                found.append(f"{profile} / {old['name']}: {', '.join(sorted(differs))}")
    return found


def _git(*args: str) -> bytes:
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=False)
    if done.returncode != 0:
        raise CheckError(f"git {' '.join(args)}: {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def _checkout(ref: str, target: Path) -> str:
    """The code of ``ref`` in ``target``; returns the commit id."""
    commit = _git("rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()
    with tarfile.open(fileobj=io.BytesIO(_git("archive", "--format=tar", commit, *CODE_PATHS))) as archive:
        archive.extractall(target, filter="data")
    return commit


def _run(code_dir: Path, url: str, what: str, script: str = START) -> bool:
    """Run ``script`` (``init_db()``) with the code in ``code_dir`` on ``url``."""
    env = {**os.environ, "APP_DB_ENGINE": "postgres", "APP_DATABASE_URL": url, "PYTHONPATH": str(code_dir)}
    try:
        done = subprocess.run(
            [sys.executable, "-c", script],
            cwd=code_dir,
            env=env,
            capture_output=True,
            timeout=START_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"FAILED: {what} did not finish within {START_TIMEOUT} seconds")
        return False
    if done.returncode == 0:
        print(f"ok: {what}")
        return True
    print(f"FAILED: {what} (exit code {done.returncode}). The end of its output:")
    for line in done.stderr.decode("utf-8", "replace").splitlines()[-25:]:
        print(f"    {line}")
    return False


def _report_missing(updated: set[tuple[str, str]], fresh: set[tuple[str, str]]) -> bool:
    missing = sorted(fresh - updated)
    if not missing:
        print("ok: the updated database has every table and column of a new one")
        return True
    updated_tables = {table for table, _column in updated}
    print("FAILED: a new database has these and the updated one does not. Add a migration for each:")
    for table in sorted({table for table, _column in missing} - updated_tables):
        print(f"    table {table}")
    for table, column in missing:
        if table in updated_tables:
            print(f"    column {table}.{column}")
    return False


def _report_stale(stored: dict[str, str]) -> bool:
    sys.path.insert(0, str(ROOT))
    from routes.builtin_compliance_profiles import BUILTIN_PROFILES

    stale = stale_rules(stored, BUILTIN_PROFILES)
    if not stale:
        print(f"ok: the stored compliance profiles ({len(stored)}) have the built-in rules of the working tree")
        return True
    print("FAILED: these built-in compliance rules changed, and an installed profile keeps the old ones.")
    print("Add a migration that rewrites them (as 0187_compliance_builtin_rule_fixes.py does):")
    for line in stale:
        print(f"    {line}")
    return False


def check(ref: str) -> bool:
    maintenance, upgrade_url, fresh_url = _database_urls()
    with tempfile.TemporaryDirectory(prefix="plexus-upgrade-check-") as tmp:
        commit = _checkout(ref, Path(tmp))
        print(f"Update from {ref} ({commit[:12]}) to the working tree")
        asyncio.run(_recreate(maintenance, upgrade_url, fresh_url))
        try:
            if not _run(Path(tmp), upgrade_url, f"{ref} makes its database"):
                raise CheckError(f"the code of {ref} does not start on an empty database, so it is no starting point")
            if not _run(Path(tmp), upgrade_url, f"{ref} stores its compliance profiles", STORE_PROFILES):
                raise CheckError(f"the code of {ref} does not store its built-in compliance profiles")
            started = (
                _run(ROOT, upgrade_url, "the working tree starts on that database")
                and _run(ROOT, upgrade_url, "it starts again")
                and _run(ROOT, fresh_url, "the working tree makes a new database")
            )
            # Both reports, so that one run shows every migration that is missing.
            passed = started and all(
                [
                    _report_missing(asyncio.run(_columns(upgrade_url)), asyncio.run(_columns(fresh_url))),
                    _report_stale(asyncio.run(_stored_profiles(upgrade_url))),
                ]
            )
        finally:
            asyncio.run(_drop(maintenance, upgrade_url, fresh_url))
    return passed


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--from-ref", required=True, help="the commit, tag or branch whose database is updated")
    args = parser.parse_args()
    try:
        return 0 if check(args.from_ref) else 1
    except CheckError as exc:
        print(f"upgrade check could not run: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
