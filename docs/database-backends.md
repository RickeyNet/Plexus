# Database Backends

PostgreSQL 16 is the only supported runtime backend for Plexus. The compose
stack (`docker-compose.yml`) runs it as the `postgres` service with its data in
the `plexus-postgres` volume, and the development loops in
[DEVSETUP.md](../DEVSETUP.md) (Windows with Docker Desktop, and WSL2) run the
same container with the app from source.

Environment variables:

- `APP_DB_ENGINE=postgres`
- `APP_DATABASE_URL=postgresql://<user>:<pass>@<host>:5432/<db>`. Compose uses
  the host `postgres` (the compose network name) and sets both variables
  itself; when running from source against the dev container the host is
  `127.0.0.1` (`scripts/dev-env.ps1` and `scripts/dev-env.sh` build the URL
  from `.env`).
- `APP_DB_POOL_MAX` (default `30`, clamped to 1-80), `APP_DB_POOL_MIN`
  (default `2`), `APP_DB_POOL_ACQUIRE_TIMEOUT` (seconds, default `30`) and
  `APP_DB_STATEMENT_CACHE_SIZE` (default `500`) size the connection pool. Keep
  the maximum below Postgres's `max_connections` (default 100). Each Plexus server also keeps one
  connection outside the pool that shows the other servers it is running.

The `asyncpg` driver is part of `requirements.txt` and the hashed
`requirements-lock.txt`, and installs from prebuilt wheels on Linux and
Windows.

`APP_DB_ENGINE` defaults to `postgres`, and the app refuses to start with any
other value; the error points at the migration tool below. Queries and
migrations are still written in a portable SQLite-style dialect (`?`
placeholders, `datetime('now', ...)`, `INSERT OR IGNORE`), which the Postgres
connection layer in `routes/database.py` translates at execution time.

## Schema changes and updates

Every start runs the base schema (`routes.database.SCHEMA`) and then the
pending migrations (`routes/migrations/`). On an installed database the
tables exist already, and `CREATE TABLE IF NOT EXISTS` leaves them as they
are. So:

- A new table goes into the base schema (and a migration, when it needs
  data moved into it).
- A new column of an existing table goes into the base schema, for new
  databases, and into a migration (`ALTER TABLE ... ADD COLUMN IF NOT
  EXISTS`), for installed ones.
- An index, constraint or view that needs such a column goes into the
  migration only. In the base schema it runs before the migration that
  adds the column, fails with `UndefinedColumnError` and stops the app at
  its first start after the update. A new database gets it from the same
  migration.

The test suite builds every database from nothing, so it cannot see this.
Two checks do:

- `tests/test_schema_index_order.py` reads the base schema for an index
  on a column that a migration adds.
- `tools/upgrade_check.py` does what an update does: the code of an
  earlier commit makes a database, the working tree starts on it twice,
  and the result must have every table and column of a database the
  working tree makes from nothing. The database holds the built-in
  compliance profiles of the earlier commit, and after the start their rules
  must be those of the working tree: a built-in rule changed without a
  migration that rewrites it fails the check, because an installed profile
  would keep the old rule. CI runs it against the newest commit
  whose CI run passed, the build the edge channel installs. A failed run
  publishes nothing, so that commit stays the starting point until the
  update works again.

```bash
# needs PLEXUS_TEST_PG_URL, as the test suite does; it drops and creates
# <name>_upgrade_test and <name>_upgrade_fresh_test on that server
python tools/upgrade_check.py --from-ref origin/main
```

## Migrating a legacy SQLite install

The SQLite engine has been removed from the app, but installs that still have
a SQLite database (`netcontrol.db`) can move their data to PostgreSQL with the
migration utility, which reads the file with Python's built-in `sqlite3`
module and verifies row counts and optionally per-table checksums. Without
`--sqlite-path` it reads `APP_DB_PATH` (the app itself no longer reads this
variable), falling back to `netcontrol.db`. Older compose installs kept the
file in the `plexus-db` volume at `/app/state/netcontrol.db`; compose no
longer sets `APP_DB_PATH`, so pass that path explicitly. Back up that file
before upgrading: `deploy/upgrade.sh` stops when `.env` still sets
`APP_DB_ENGINE=sqlite`.

```bash
# verify source and show source row counts only
python tools/migrate_sqlite_to_postgres.py --dry-run

# migrate and verify row-count parity
python tools/migrate_sqlite_to_postgres.py \
  --sqlite-path netcontrol.db \
  --postgres-url postgresql://plexus:plexus@localhost:5432/plexus

# migrate and verify row counts + per-table checksums
python tools/migrate_sqlite_to_postgres.py \
  --sqlite-path netcontrol.db \
  --postgres-url postgresql://plexus:plexus@localhost:5432/plexus \
  --with-checksums
```
