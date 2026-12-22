# Endpoint tracking: schedule, watch list, new addresses, free ports

**Network Tools > MAC Tracking** (`/network-tools/mac`, `?mac=<address>`
searches, `?view=watch|new|ports` opens a tab) and **Settings > Discovery >
MAC tracking** (the schedule). User guide: `docs/network-tools.md`. Source:
`src/pages/NetworkTools/{MacWatchList,NewAddressRules,FreePorts}.tsx`,
`src/pages/Settings/DiscoveryTab.tsx`, backend
`netcontrol/routes/endpoint_tracking.py`, `netcontrol/endpoint_watch.py`.

Seed: [endpoint-tracking.sql](endpoint-tracking.sql) on a fresh demo database:
the MAC tables and ports of two switches.

## Journeys

A watched address starts from where it is, a rule, and the ports:

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name mac-watch \
  --goto '/network-tools/mac' --click-text 'Watch List' --wait-text 'No address is watched yet' \
  --click-text 'Watch address' --fill-label 'MAC address=0000.5e00.5301' --fill-label 'Name=Lobby printer' \
  --click-text 'Save watch' --wait-text 'CORE-SW1 port Gi1/0/3' --shot watched
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name mac-rule \
  --goto '/network-tools/mac?view=new' --click-text 'Add rule' --fill-label 'Name=Any new device' \
  --fill-label 'Learn without alerting for (hours)=0' --click-text 'Save rule' --wait-text 'Alerting' --shot rule \
  --click-text 'Free Ports' --wait-text 'Show ports' --shot ports \
  --click-text 'Show ports' --wait-text 'Ports of' --shot switch
```

The alerts: load [endpoint-tracking-next-read.sql](endpoint-tracking-next-read.sql)
(the printer moved, one address is new), then switch the schedule on. Saving it
starts a run at once; the demo hosts have no SNMP, so it reads nothing and
judges the stored tables:

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name mac-schedule \
  --goto '/settings/discovery' --click-text 'Collect MAC and ARP tables on a schedule' \
  --click '.settings-section:nth-child(2) button[type=submit]' --wait-text 'MAC tracking schedule saved' --shot saved \
  --goto '/monitoring/alerts?source=endpoint' --wait-text 'moved from CORE-SW1 port Gi1/0/3 to CORE-SW2 port Gi1/0/7' \
  --wait-text 'New address 00:00:5e:00:53:99' --shot alerts
```

## Gotchas

- A table older than 2 hours (24 with no schedule on) is no place: load the
  seed and the next read within that time of the journey.
- One run per interval: to run again, set `mac_tracking`'s claim back or wait.
