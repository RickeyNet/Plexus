# Path trace by URL and a path test run on the map

A trace has a URL (`/topology?trace_src=&trace_dst=&trace_traffic=`), linked
from a path test, a probe and the device page; `?path_test=&path_run=` draws
a run's hops. User guide: `docs/path-trace.md` "The URL of a trace" and "A path
test run on the map". Source: `src/lib/tracePath.ts`,
`src/pages/Topology/{traceUrl,runHops}.ts`, `RunOnMapCard.tsx`, backend
`netcontrol/trace_source.py`.

Seed: `POST /api/sources/sample`, then [path-trace-links.sql](path-trace-links.sql)
(host ids are those of a fresh demo database: 8 is ACC-A1).

## Journeys

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name trace-run \
  --goto '/monitoring/services/path-tests?path_test=1' --wait-text 'Trace path' --click-text 'Show on map' \
  --wait-text 'hops are devices of this map' --shot run \
  --click-text 'Trace path' --wait-text 'Request, 10.0.10.50' --shot trace \
  --click-text 'Path Mode' --absent-text 'Request, 10.0.10.50'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name trace-device \
  --goto /devices/8 --wait-text 'Trace to here' --click-text 'Trace to here' --wait-text 'comes from' \
  --fill 'input[aria-label^="Add a subnet"]=10.1.10.5' --press Enter --wait-url 'trace_src=10.1.10.5' \
  --wait-text 'Request, 10.1.10.5' --shot device
```

## Gotchas

- The address bar follows the open trace 0.3 seconds after a change: check it
  with `--wait-url`.
- The view moves to the path about a second after the text shows: wait
  (`--eval 'new Promise(r=>setTimeout(r,2500))'`) before a `--shot` of the map.
- Without `connectivity_source_address` a path test's trace starts at its first
  hop on an inventory device, a probe's asks for the source.
