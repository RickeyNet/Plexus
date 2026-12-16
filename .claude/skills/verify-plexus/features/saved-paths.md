# Saved paths, a trace as of a past date, two runs compared

**Path Mode** saves a traced leg under a name (`/topology?saved_path=<id>`),
runs it on a schedule and alerts when its verdict or hops change. **As of**
traces with the data kept from a past date. User guide: `docs/path-trace.md`
"Saved paths" and "A trace as of a past date". Source:
`src/pages/Topology/{SavedPathsModal,SavedPathFormModal,TraceComparison}.tsx`,
backend `netcontrol/routes/{saved_paths,past_paths}.py`.

Seed: [saved-paths.sql](saved-paths.sql) on a fresh demo database: an access
list that stops web traffic was bound five days ago.

## Journeys

```bash
WEEK_AGO=$(date -d '7 days ago' +%Y-%m-%dT%H:%M)
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name saved-path \
  --goto '/topology?trace_src=10.91.10.20&trace_dst=10.92.0.10&trace_traffic=tcp/443' \
  --wait-text 'Request, 10.91.10.20' --wait-text 'Blocked' --shot today \
  --fill "input[type=datetime-local]=$WEEK_AGO" --wait-text 'those on the map today' --shot past \
  --click-text 'Save path' --wait-text 'It is traced once now' \
  --click 'button.btn-primary[type=submit]' --wait-text 'All saved paths' --wait-url 'saved_path=' --shot saved \
  --fill "form input[type=datetime-local]=$WEEK_AGO" --click-text 'Run as of this date' \
  --wait-text 'The verdict or the hops differ' --shot compared
```

The alert: take the access list off again and make the path due, then wait up
to 30 seconds for the scheduler (monitoring must be enabled, as it is on a
fresh database):

```sql
INSERT INTO config_backups (host_id, config_text, status)
SELECT host_id, replace(config_text, ' ip access-group NO-WEB in', ''), 'success'
FROM config_backups WHERE host_id = 1 ORDER BY id DESC LIMIT 1;
UPDATE saved_paths SET last_run_at = now() - interval '2 hours';
```

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name saved-alert \
  --goto '/monitoring/alerts?source=saved_path' --wait-text 'was Blocked and is now Allowed' --shot alerts \
  --goto '/topology?saved_path=1' --wait-text 'The path is not as expected' --shot changed \
  --click-text 'Accept as expected' --wait-text '(expected, newest)' --shot accepted
```

## Gotchas

- `As expected` also matches "not as expected": wait for another text after
  **Accept as expected**.
- The date box of the Path card and the one of a saved path are both
  `datetime-local`; the latter is inside a `form`.
