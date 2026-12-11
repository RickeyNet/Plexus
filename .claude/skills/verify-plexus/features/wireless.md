# Wireless access points

**Observe > Monitoring > Devices > Wireless** lists the wireless controllers
(Cisco, Aruba) and Meraki organizations with their access points, clients and
radios. User guide: `docs/monitoring.md`, "Wireless access points". Source:
`src/pages/Monitoring/` (`WirelessTab.tsx`, `AccessPointTable.tsx`,
`AccessPointHistoryModal.tsx`), backend `netcontrol/wireless_health.py`.

## Sub-features

- Table `[aria-label="Wireless controllers"]`; a row filters the APs.
- Filters: **Controller** select, state badges ("Joined (40)"), search
  `[aria-label="Search access points"]`.
- Table `[aria-label="Access points"]`: a badge per radio, "5 GHz: 25%", or
  "2.4 GHz: off" in gray for a radio that is off. A row opens the AP's history.

## Driving it with drive.py

Seed: the demo Meraki organization (44 APs, 4 of them down).
HQ-DataCenter-AP2 has its 2.4 GHz radio set to Off; Branch-Atlanta-AP1 has it
turned off by its RF profile; HQ-DataCenter-AP3 has its 5 GHz radio down by
its radio status (as the third AP of every network).

```
D='[role=dialog]'; Q='[aria-label="Search access points"]'; T='[aria-label="Access points"]'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name wireless \
  --post /api/sources/sample --goto /monitoring/devices/wireless \
  --wait-text '[aria-label="Wireless controllers"] >> Sample Organization' --shot 01-all \
  --fill "$Q=HQ-DataCenter-AP2" --count "$T tbody tr=1" --wait-text "$T >> 2.4 GHz: off" --shot 02-radio-set-off \
  --fill "$Q=Branch-Atlanta-AP2" --count "$T tbody tr=1" --wait-text "$T >> 2.4 GHz: 33%" \
  --fill "$Q=Branch-Atlanta-AP1" --count "$T tbody tr=1" --wait-text "$T >> 2.4 GHz: off" --shot 03-rf-profile-off \
  --click "$T tbody tr td strong" --wait-text "$D >> Branch-Atlanta-AP1" --shot 04-history \
  --fetch /api/monitoring/wireless
```

Proof: the two APs read "2.4 GHz: off" and their neighbour a percentage; the
API gives those radios `enabled` false and `utilization` null.

## Gotchas

- An AP row is clickable but not a button: `--click-text` does not find it.
- After one collection the history charts show one point each, not a line.
