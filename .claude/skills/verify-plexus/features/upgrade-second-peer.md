# Upgrade campaign: confirm the second switch of a vPC pair

A campaign's vPC pair whose first switch was upgraded and whose second one waits,
because the pair is not healthy. User guide: `docs/upgrade-tool-guide.md`, "vPC
pairs". Source: `HeldDevice` and the Commit dialog in
`src/pages/Upgrades/CampaignViewerModal.tsx`; backend `commit_devices`,
`_pair_held` in `netcontrol/routes/upgrades.py`.

## How to get to it (user POV)

**Software > Upgrades**, open the campaign. The second switch's row shows
**Waiting for confirmation** and **Upgrade second peer**. The dialog lists what is
wrong and asks for a reason of at least 10 characters.

## Journey

Seed (once per run, each adds a campaign; use a fresh database or delete the old one):

```bash
<psql> -h 127.0.0.1 -p <pg> -U plexus -d <db> -v ON_ERROR_STOP=1 -f .claude/skills/verify-plexus/features/upgrade-second-peer.sql
D='[role=dialog]'; C='[role=dialog]:has(#commit-override-reason)'
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-plexus/drive.py run --ui <ui> --name second-peer --viewport 1400x1000 \
  --goto /software/upgrades --click-text "Lab vPC pair" --wait-text "$D >> Upgrade second peer" --shot 01-held \
  --click-text "$D >> Upgrade second peer" --wait-text "Reason for upgrading it anyway" --shot 02-dialog \
  --click "$C .btn-danger" --wait-text "Give a reason of at least 10 characters" --shot 03-no-reason \
  --fill "#commit-override-reason=Hosts are dual homed, checked by hand" --click "$C .btn-danger" \
  --wait-text "Upgrade of the second vPC peer confirmed by admin" --assert "!document.querySelector('#commit-override-reason')" --shot 04-started
```

The audit log then has `upgrade_pair_override` with the reason. Nothing answers at
192.0.2.12, so the switch ends as failed ("Connection failed") after about 35 s.

## Another process works on the pair

Before the last click, hold the pair from a second process and keep it open:

```sql
SELECT pg_advisory_lock(1984971600, hashtext('10/00005e00530a/00005e005311-00005e005312'));
```

The live output then says "Waiting: its vPC pair is being upgraded" and nothing else,
until that session ends. The number is `_PAIR_LOCK_SPACE`.

## Gotchas

- `.btn-danger` alone matches **Activate now (reload)** behind the dialog; scope it
  to the dialog with the reason field, as above.
