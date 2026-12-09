---
name: add-mcp-or-chatops-tool
description: Use when adding or changing a Plexus MCP tool (AI access), a ChatOps command, or a GraphQL type, field or resolver.
---

# Add an MCP tool, ChatOps command or GraphQL field

## Inputs

- `agent-index/backend/other-subsystems.md`: "Key files", "Gotchas, one per
  subsystem", "Reuse, don't rewrite"
  (`agent-index/generated/sections/backend-other-subsystems.md`).
- Code: `netcontrol/mcp/registry.py`, `netcontrol/mcp/dispatch.py` (`page_args`),
  `netcontrol/mcp/auth.py`, `netcontrol/mcp/tools/_common.py` (`schema`),
  `netcontrol/chatops/commands.py`, `netcontrol/graphql_api/models.py`,
  `netcontrol/graphql_api/limits.py`, `netcontrol/object_scope.py`.
- REST routes: the `add-api-endpoint` skill.

## Steps

1. MCP: add a `Tool` with `register` in a module of `netcontrol/mcp/tools/`.
   Pick a `category` from `CATEGORIES`; extra feature keys go in `features`,
   admin-only data sets `admin_only`. Build the schema with `schema`
   (closed), page with `page_args`, raise `ToolError` for safe messages.
   Return plain data: `call_tool` masks secrets, caps size and audits.
   A new category goes in `CATEGORIES` (`auth.py`), `CATEGORY_FEATURES`
   (`registry.py`) and `CATEGORY_HELP` (`pages/Settings/aiAccess.ts`). Reuse a route's read
   through a function taking a request or an `ObjectScope`, and pass
   `owner_scope(ctx)` (`ipam.py` calls `find_next_prefixes`).
2. Every MCP tool is read-only: call no `db` write function. Device text
   (alerts, descriptions, configs) goes out verbatim and may carry prompt
   injection. After review, add the name to `READ_ONLY_TOOLS` in
   `tests/test_mcp_protocol.py`; that test fails until you do. A tool that
   writes needs device text in a marked untrusted field and new `INSTRUCTIONS`
   first.
3. ChatOps: `register` a `Command` with its `features`; set `write=True` for
   a change. Read data through `run_tool` and an MCP tool, not new queries.
   `refusal` checks feature, bot allow-list and scope; the dispatcher logs
   and audits every command. Audit a write with `_audit`.
4. GraphQL: add the type and field in `netcontrol/graphql_api/models.py`
   (root fields on `ModelQuery`; inventory ones on `InventoryQuery` in
   `netcontrol/graphql_api/schema.py`). Read rows through
   `_row`, `_rows` or `_table` with the REST feature key, page lists with
   `_page`, and add a costly field to `FIELD_WEIGHTS`. A field a scoped user
   may read needs scope-filtered rows and its feature in
   `GRAPHQL_SCOPED_FEATURES`. Queries only.
5. Tests, invented data only: `tests/test_mcp_tools_inventory.py` and its
   siblings, `tests/test_mcp_dispatch.py`, `tests/test_chatops.py`,
   `tests/test_graphql_api.py`, `tests/test_graphql_limits.py`. Cover the
   missing-feature refusal and a scoped caller.
6. Docs with the `write-user-docs` skill: `docs/ai-access.md` (Tool
   reference), `docs/chatops.md` (Commands), `docs/graphql-api.md` (Schema).
   A `CHANGELOG.md` line under Unreleased.

Finish: `python tools/verify.py` (it rebuilds the agent index).
