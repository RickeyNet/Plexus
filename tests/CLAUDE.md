# Backend tests: rules for this folder

Guide: `agent-index/testing-and-ci.md` ("Test style and reusable helpers",
"Finding the tests that cover a module"). Running them: the `run-tests-locally` skill.

- **Real Postgres only.** `tests/conftest.py` reads `PLEXUS_TEST_PG_URL` (the
  database name must end in `_test`), drops and re-clones that database, so
  concurrent runs (agents, worktrees) need distinct names. Do not mock the
  database to test SQL.
- **Extend the feature's test file** (grep `agent-index/generated/test-files/`)
  before adding a new one.
- **DB-free tool tests** say so in the docstring and run with `--noconftest`
  (`tests/test_build_agent_index.py`, `tests/test_check_rules.py`).
- **Reuse the helpers here** before writing a fake; extend one rather than copy it:
  - `mcp_helpers.py`: `admin_client`, `user_client`, `create_user` (a logged-in
    `CsrfClient` that sends CSRF), `scope_rule_client` (a user limited by access
    group scope rules), `create_token`, `db_ctx` and `call` for MCP tools.
  - `pg_raw.py`: raw asyncpg on the per-test database, past the facade.
  - `query_counter.py`: `count_statements`, `statements_counted` (fixture `count_queries`).
  - `snmp_health_fakes.py`: a fake SNMP `Agent`, `poll`, `evaluate`, `open_alerts`.
  - `ldap_fakes.py` (`install_fake_ldap`), `oidc_fake.py` (`FakeIdP`),
    `saml_fake.py` (`FakeSamlIdP`): sign-in providers with no network.
  - `shell_harness.py`: `bash_path()`, `write_script()` to run `deploy/*.sh`.
  - `xlsx_reader.py`: `sheets()` reads a workbook.
  - `viewer_harness.py`: `run_viewer()`, an HTML map.
- **CI shards by file** (`ci_shards.py`): never depend on another file's test.
- **Background loops:** test one pass, not the loop; an entered `TestClient`
  runs the app lifespan and starts the loops (the `add-background-loop` skill).
- **Invented data only:** `192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`,
  `2001:db8::/32`, `example.com` and made-up host, user, site and company
  names. Nothing from a real network, tenant or account.
