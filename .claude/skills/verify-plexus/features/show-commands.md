# Show commands: run on devices, compare two runs

**Change > Delegator > Show Commands** (`/show-commands`) reads allow-listed
show commands from devices and keeps the output. User guide:
`docs/command-runner.md`. Source: `src/pages/Jobs/` (`CommandsTab.tsx`,
`RunCommandsModal.tsx`, `CommandRunView.tsx`, `CommandRunCompare.tsx`),
backend `netcontrol/routes/command_runs.py`.

## Sub-features

- Run list: a checkbox per run (`[aria-label="Select <run name>"]`),
  **Compare Runs** (exactly two ticked), **+ Run Commands**, **View Run**.
- "Run Show Commands" dialog: device picker, command sets, "Other commands",
  credential, name. A refusal is a `.callout-danger` scrolled into view.
- One run `?run=<id>`: a row per device, **View Output**.
- Two runs `?run=<earlier>&compare=<later>`: **View Differences** per device.

## A device to answer

The demo hosts do not answer SSH, so every device ends as failed. A sweep
database has one that does, with a fixed answer: `inv-cli-1`, when the
backend runs through `seeded_app.py backend --port <api>` (its docstring). To prove
output and comparison (the answer must change between runs), in your scratch folder:

1. A small `paramiko` server on a free loopback port that accepts any
   password, prints a `demo-sw#` prompt, answers `show ip interface brief`
   (Vlan10, Vlan20) and `show version` with invented text, any other show
   command with `% Invalid input detected`, and logs each line it gets. The
   first answer must be changeable between runs.
2. A launcher that wraps `netmiko.ConnectHandler` to set `host` to
   `127.0.0.1` and `port` to that server, then starts `templates/run.py`
   with `runpy`.

After the journey the log holds only show commands and the terminal setup.

## Journey

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name show-commands \
  --goto /show-commands --click-text "+ Run Commands" --wait-text "Distribution Layer" --wait-text "Default SSH" \
  --eval "[...document.querySelectorAll('[role=dialog] label')].find(l=>l.textContent.startsWith('Distribution Layer')).querySelector('input').click()" \
  --fill "[role=dialog] textarea=reload" --click-text "Run commands" --wait-for "[role=dialog] .callout-danger" --shot refused \
  --fill "[role=dialog] textarea=show ip interface brief" --fill-label "Name (optional)=Before change" --fill-label "Credential=Default SSH" \
  --eval "[...document.querySelectorAll('[role=dialog] label')].find(l=>l.textContent.trim()==='System').querySelector('input').click()" \
  --click-text "Run commands" --wait-url "run=" --wait-text "3 partly read" --shot run \
  --click-text "View Output" --wait-text "Vlan20" --shot output
```

Change the device's answer, run it again with the name "After change", then:

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name show-commands-compare \
  --goto /show-commands --wait-text "After change" \
  --click '[aria-label="Select Before change"]' --click '[aria-label="Select After change"]' \
  --click-text "Compare Runs" --wait-url "compare=" --wait-text "Output changed on 3 devices" --shot compare \
  --click-text "View Differences" --wait-text "Vlan20" --shot diff
```

## Gotchas

- A fresh database has the credential "Default SSH" without an owner, so the
  admin does not see it. Give it one first:
  `update credentials set owner_id=(select id from users where username='admin')`.
- `result.json` counts one HTTP error: the 400 for `reload`.
