# HTTP routes: rules for this folder

Guide: `agent-index/backend/app-and-auth.md`. Steps: the `add-api-endpoint`
skill. Find a route's handler and auth gate in
`agent-index/generated/api-routes/` (missing? Run `python tools/build_agent_index.py`).

- **Auth is mostly set where the router is mounted** (`netcontrol/app.py`
  `include_router` dependencies), not on the handler. Check the gate in the
  route map before assuming a route is open or closed.
- **Errors:** generic messages in responses, details in the log. Never send the
  text of an unexpected exception (`tools/check_rules.py` fails on it).
- **Credentials:** changes need `_can_modify()` (owner or API token; admins do
  not get other users' personal credentials). Service credentials and secret
  variables are admin only.
- **WebSockets** validate the session cookie before `websocket.accept()`.
- **Object-level authorization:** a handler that takes an object id checks the
  caller's right to that object (`object_scope` helpers or the owner check),
  not only the login and feature. Lists are filtered on the server; out of
  scope is the unknown-id 404; a second-user test proves it (`AGENTS.md`).
- **Paths** from users: `os.path.basename()` plus an `os.path.realpath()`
  confinement check.
- **Read-only users get masked secrets.** A new endpoint returning config or
  credential text applies the same masking.
- **No SQL here.** Queries live in `routes/db/` and are called as `db.<fn>`.
- **Changing a handler's return shape:** grep for the handler's name; other
  modules and tests call some handlers in process.
- **Monitoring, SLA, software and topology routes** (`monitoring.py`,
  `topology_*.py`, `software*.py`, `meraki_topology.py`) are held to the vendor
  parity standard in `netcontrol/integrations/CLAUDE.md`.
