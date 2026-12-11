# Compliance scan, findings and fix preview

**Compliance** (`/compliance/:tab?`): profiles of rules, scans of a host's
configuration against one, the findings of a scan and the fix of a failed
rule. Source, under `netcontrol/static/frontend/src/pages/Compliance/`:
`Compliance.tsx` (tabs), `RunScanModal.tsx`, `FindingsModal.tsx`,
`RemediationPlan.tsx` (fix preview), `FixAcrossDevices.tsx`. Rules:
`netcontrol/routes/compliance.py`, `routes/builtin_compliance_profiles.py`.

## Sub-features

- Tabs: Profiles, Assignments, Scan Results (`/compliance/results`), Host
  Status, Meraki, CIS Audit.
- **Run Scan** dialog: Scope (All Hosts, By Group, **Single Host**, Meraki
  Organization), Host, Compliance Profile, Credential. One host: an answer
  dialog with "N violation(s) found".
- Findings dialog (**View N violation(s)** on a result): table
  `[aria-label="Findings"]` with PASS, FAIL or N/A, the rule, the detail (the
  ports or lines that fail) and **Fix options**.
- Fix preview: what the fix changes, its impact, the commands for this host;
  a high-risk fix asks for the host name.

## How to get to it (user POV)

**Compliance > Run Scan > Single Host**, pick the host, profile and
credential, **Run Scan**. Then **Scan Results > View N violation(s)**, and
**Fix options > Fix this host…** on a rule.

## Driving it with drive.py

Seed: [compliance.sql](compliance.sql), a fresh config backup for two demo
hosts, which a scan reads in place of the device. `<psql>` is the one of your
Postgres. The journey proves that a finding names every port or line that
fails (ACC-A1), that a rule about access ports is N/A on a switch with trunks
only (DIST-SW1), and that the VTY fix covers every VTY block. It cancels the
fix.

```
D='[role=dialog]'; BASE="Switch Port Security Baseline"; CIS="CIS IOS Hardening - Management Plane"
ROWS="[...document.querySelectorAll('[aria-label=Findings] tbody tr')]"
row() { echo "$ROWS.some(r=>r.cells[0].textContent==='$1'&&r.cells[1].textContent.startsWith('$2')&&r.cells[2].textContent==='$3')"; }
scan() { S=(--goto /compliance --click-text "Run Scan" --click-text "$D >> Single Host" --fill-label "$D >> Host=$1" \
  --fill-label "$D >> Compliance Profile=$2" --fill-label "$D >> Credential=Default SSH" --click-text "$D >> Run Scan" \
  --wait-text "violation(s) found" --click-text OK --goto /compliance/results --wait-text "$1" --click-text "View " \
  --wait-text "$D >> Compliance Findings - $1" --wait-text "$D >> Profile: $2"); }
scan ACC-A1 "$BASE"; ACCESS=("${S[@]}"); scan DIST-SW1 "$BASE"; TRUNKS=("${S[@]}"); scan ACC-A1 "$CIS"; VTY=("${S[@]}")
NONE='Not applicable: only checked when an access port is configured'
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/compliance.sql &&
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name compliance --viewport 1500x1400 \
  "${ACCESS[@]}" \
  --assert "$(row FAIL 'Port security enabled' 'Fails in interface GigabitEthernet1/0/2, interface GigabitEthernet1/0/3')" \
  --assert "$(row FAIL 'Storm control' 'Fails in interface GigabitEthernet1/0/2')" --shot 1-access-ports \
  "${TRUNKS[@]}" \
  --assert "$(row N/A 'Port security enabled' "$NONE")" --assert "$(row N/A 'Storm control' "$NONE")" --shot 2-trunks-only \
  "${VTY[@]}" \
  --assert "$(row FAIL 'VTY requires SSH' 'Fails in line vty 5 15')" --shot 3-vty \
  --eval "$ROWS.find(r=>r.cells[1].textContent.startsWith('VTY requires SSH')).id='vty-row'" \
  --click "#vty-row button" --wait-for "[role=menu]" --shot 4-fix-menu \
  --click-text "Fix this host" --wait-text "$D >> Commands pushed in config mode" \
  --assert "/^(line vty (0 4|5 15|16 31)\ntransport input ssh\n?){3}$/.test(document.querySelector('[role=dialog] textarea').value)" \
  --shot 5-fix-preview --click-text "$D >> Cancel" --wait-text "$D >> Fix all on this host"
```

Side effects to check: `psql`:
`select action, count(*) from audit_events where category='compliance' group by 1`
shows `scan.manual` three times per run and nothing else (no fix was pushed).

## Gotchas

- **Never click Apply fix.** It opens an SSH session to the demo host's
  address, which may be a real device on your network.
- The same goes for a scan of a host with no backup of the last 15 minutes:
  scan only the two seeded hosts, as **Single Host**, and run the seed right
  before. A scan that says "Scan failed" found no fresh backup.
- The seeded credential **Default SSH** has no owner, so the form does not
  list it; the seed gives it to the admin.
- Every **Fix options** button has the same name: the journey marks its row
  with `--eval` first.
- The commands of the preview are in a text area: the visible text does not
  hold them, `--assert` reads the value.
