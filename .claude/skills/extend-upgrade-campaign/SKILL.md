---
name: extend-upgrade-campaign
description: Use when changing the Plexus firmware upgrade tool (IOS-XE upgrade campaigns) - a phase, a safety gate, a health check, a campaign option, scheduled reloads, who may view or run a campaign, or the Upgrades page.
---

# Extend an upgrade campaign

A mistake here reloads a real switch. Refuse rather than guess.

## Inputs

- `agent-index/backend/jobs-and-playbooks.md`: "Device drivers"
  (`agent-index/generated/sections/backend-jobs-and-playbooks.md`).
- Operator contract: `docs/upgrade-tool-guide.md` ("Work" steps, Appendix E,
  F, G); read it with `python tools/outline.py`.
- Folder rules: `netcontrol/drivers/CLAUDE.md`, `netcontrol/routes/CLAUDE.md`.
- Code: `netcontrol/routes/upgrades.py` (outline it), `netcontrol/drivers/base.py`,
  `netcontrol/drivers/cisco_xe.py`, frontend `src/pages/Upgrades/`.
- Driver work: the `add-playbook-or-driver` skill.
- Upgradable: `upgrade_steps`.

## Steps

1. Phases run from `_run_phase`: `_device_prestage`, `_device_transfer`,
   `_device_verify_prestage` (Check status), `_device_activate`,
   `_device_verify`. Optional after it (else `skipped`): `_device_cpld`
   (Catalyst 9400; never sends the switchover), `_device_epld` (NX-OS,
   reloads; `_epld_pair_gate`).
2. Device commands and parsers live in the driver (`upgrade_*_show_command`,
   `parse_*`). The base class raises `DriverCapabilityError`; the gate then
   skips; `driver.implements("<method>")` picks a platform's path. A parser returns empty on unknown text, no guess.
3. A gate reads through `_read_upgrade_show` and runs before any config,
   install or reload command. An unreadable reply logs "skipped ... - continuing";
   only a positive bad reading blocks. A new gate that cannot tell must refuse.
4. Overrides: `allow_degraded_chassis` lifts a cold standby and module
   problems, never with ISSU. `skip_health_check` skips only the Prestage
   health check. Nothing lifts `_boot_vars_gate`. After the reload
   `_post_reload_chassis_gate` withholds `install commit` until the chassis is whole.
   `_finish_on_target` compares first.
   A typed address has no known type: `_upgrade_device_type` runs right after
   the connect of a phase and refuses it unless it reports IOS XE.
5. Access: `_require_campaign` with `write=True` for edit, run, cancel, delete
   (creator or admin); the team reads. Keep `can_manage` and
   `AUTHORIZATION_MATRIX.md` in step.
6. Scheduled phases go through `_start_scheduled_phase`, which resolves the
   credential at run time. Keep it for new unattended paths.
7. A new gate or message changes the guide too: the Step 3 list, the
   Appendix E troubleshooting row, and the campaign form option.
8. Tests: parsers in `tests/test_cisco_xe_chassis_parsers.py`; gates in
   `tests/test_upgrades_chassis_health.py` (`_ChassisConn` scripts invented
   replies; assert on `conn.commands` that no activate or commit was sent);
   access in `tests/test_upgrades_owner_access.py`. Addresses `192.0.2.0/24`.
9. CHANGELOG under Unreleased: "Upgrade campaigns: ...", the operator-visible
   message and what lifts it.

Finish: `python tools/verify.py` (it rebuilds the agent index).
