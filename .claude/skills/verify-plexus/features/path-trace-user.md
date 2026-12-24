# Path trace as a remote user

A user typed by name (or e-mail, device) in Path Mode or on the Reachability
tab is picked as that user, and what the user sends is traced as them, so
Cato's user-level firewall rules decide it. User guide: `docs/path-trace.md`
"User and users group criteria". Source:
`src/pages/Topology/{HostInput,HostSuggestions,UserNameOptions}.tsx`, backend
`netcontrol/integrations/pathtrace/identity.py`.

Seed: `POST /api/sources/sample?provider=cato` (in the first journey). Dana
Reyes, Sam Okafor and Lee Park are connected, Jordan Blake is not.

## Journeys

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name trace-user \
  --post '/api/sources/sample?provider=cato' --goto /topology --wait-for '.vis-network canvas' \
  --click-text 'Path Mode' --wait-for 'input[aria-label^="Add a subnet"]' \
  --fill 'input[aria-label^="Add a subnet"]=dana' --wait-text '[role=listbox] >> dana.reyes@example.com' --shot list \
  --press ArrowDown --press Enter --wait-text 'Dana Reyes (10.88.0.11) · PoP New York' \
  --fill 'input[aria-label^="Add a subnet"]=10.50.10.10' --press Enter \
  --wait-text 'as user Dana Reyes: Allowed' --shot trace
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name reach-user \
  --goto /network-tools/reachability --wait-text 'Traffic' --click-text 'Reachability' \
  --fill-label 'Source=dana' --wait-for '[role=listbox] [role=option]' --press ArrowDown --press Enter \
  --fill-label 'Destination=10.50.10.0/24' --click-text 'Run' \
  --wait-text '1 trace from 10.88.0.11 (Dana Reyes' --shot sweep
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name saved-as-user \
  --goto '/topology?trace_src=10.50.10.10&trace_dst=203.0.113.9' --wait-for 'input[aria-label^="User name (optional)"]' \
  --fill 'input[aria-label^="User name (optional)"]=dana' --wait-text 'No user collected from' --shot unknown \
  --fill 'input[aria-label^="User name (optional)"]=Dana Reyes' --wait-text 'as user Dana Reyes:' \
  --click-text 'Save path' --fill-label 'Name=As Dana' --click '[role=dialog] button[type=submit]' \
  --wait-text 'Saved path: As Dana' --goto /topology --wait-for '.vis-network canvas' --click-text 'Path Mode' \
  --click-text 'Saved paths' --click '[role=dialog] tr.row-clickable' --click-text 'Open on map' \
  --wait-text 'as user Dana Reyes:' --shot opened
```

## Gotchas

- The list of the box opens while the box has the focus, which a headless
  page has only after a click: click something before the first `--fill`.
- Wait for the drawn map before **Path Mode**: the subnets come with it.
- `saved-as-user` clicks the first saved path: run it once per database.
- No firewall rule of the sample is decided by a user (the members of **VPN
  Users** are not in it): the trace says "Rule 3 may also apply". Rules for
  users, groups and system groups are tested in `tests/test_path_trace_identity.py`.
