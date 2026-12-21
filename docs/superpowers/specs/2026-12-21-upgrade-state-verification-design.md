# Upgrade state verification and Hold before commit

Status: design, not built yet. The design calls were made by the assistant under the
"fewer questions, just build" rule and have not been reviewed by the owner.

## Why

An upgrade campaign's Activate step (`_device_activate` in
`netcontrol/routes/upgrades.py`) reloads a Cisco switch onto the new release,
waits for it to come back, checks the version and the chassis (standby
supervisor, modules, stack members) and then sends `install commit` on its own.
Two things are missing:

1. **What the switch does on the network is never compared.** A switch can come back on
   the right version with every module up while a trunk lost VLANs, a
   port-channel member is suspended, spanning tree picked another root, a CDP
   neighbor is gone or an HSRP group never came back. Plexus commits anyway, and once
   it has, the only way back is a second upgrade.
2. **An operator cannot look before the commit.** The only choice today is the
   campaign option "Verify upgrade after reboot" (`verify_upgrade`). When it is
   on, Plexus commits by itself. When it is off, Plexus walks away right after the
   activate and the switch rolls back when its auto-abort timer runs out, unless
   someone commits it by hand on the switch.

This design adds (1) a **state snapshot** taken just before Activate and again
after the reload, compared and judged before **any** commit, and (2) the
campaign option **Hold before commit**. It replaces "Verify upgrade after
reboot": every campaign now waits for the reload and checks the version, the
chassis and the snapshot comparison. With the option on, the device stops before
`install commit` and waits for an operator's **Commit**.

## What it builds on

| Existing part | Used for |
|---|---|
| `netcontrol/device_state.py`: `AREAS`, `parse_state`, `compare_states`, `judge`, `StateRule`, `summarise` | Parsing, comparing and judging the snapshots. The new state areas go into the same module. |
| `netcontrol/routes/state_captures.py`: `execute_capture`, `compare_hosts`, `capture_for_deployment` | How a capture is stored. The upgrade gets its own entry point next to `capture_for_deployment`. |
| Tables `state_captures` and `state_capture_hosts` (`routes/db/state_captures.py`) | Where the snapshots are stored. Two new columns link them to the campaign device and the config backup. |
| `store_device_config` in `netcontrol/routes/device_config.py` | The configuration saved with each snapshot. It already backs up the config at Prestage (`capture_method="upgrade"`). |
| `netcontrol/drivers/show_commands.py`: `ShowCommands.state`, `STATE_READS`, `_IOS_STATE`, `CISCO_IOS`, `CISCO_XE`, `allows` | The commands each new area sends. Every one must pass the platform's allow list. |
| The driver's upgrade parsers: `parse_module_state`, `parse_environment_state`, `parse_redundancy_state`, `parse_install_state` (`netcontrol/drivers/cisco_xe.py`) and `_stack_member_states` | Reused, not copied, for the module, power and fan, redundancy and stack areas, and for the auto-abort timer. |
| Frontend `pages/StateCaptures/` (`StateHostDiffs.tsx`, `stateCaptures.ts`) and `pages/Deployments/DeploymentStateSection.tsx` | The comparison table in the campaign viewer. `StateHostDiffs` is reused, and the new `UpgradeStateSection` follows the pattern of `DeploymentStateSection`. |

## Device types it applies to

| Device type / mode | Snapshot before and after | Hold before commit | Commit button |
|---|---|---|---|
| `cisco_xe` in INSTALL mode (Catalyst 9000 and similar: stackables, StackWise Virtual pairs, dual-supervisor chassis), full reload or ISSU | Yes, every area in "New state areas" | Yes | Yes |
| `cisco_xe` in BUNDLE mode | `_boot_mode_gate` already refuses the activate, so no snapshot is taken | n/a | n/a |
| `cisco_ios` (classic IOS) | The campaign cannot activate it today: the driver raises `DriverCapabilityError` and the device fails with "Activate not supported on this platform". That stays the same. On-demand captures do read the new areas from it. | n/a | n/a |
| Platforms whose driver returns an empty `upgrade_commit_command` (NX-OS, Junos and others that commit by themselves) | Yes, with the areas their driver lists (the existing five for most). A failed comparison fails the device (`verify_status` failed, with the reasons), because there is no commit left to hold back. | Ignored. A `warn` event says "This platform commits during the activate; there is nothing to hold". | Never shown |
| Other drivers with a commit command (IOS-XR) | Yes, with their driver's areas. A failed comparison holds the device the same way it does on IOS-XE (next row). | No: the form option says "IOS-XE only", and on these devices the comparison alone decides | Shown only for a device that was held because its comparison failed |
| APC UPS devices (`apc_upgrade`) | No, the UPS flow does not run `_device_activate` | n/a | n/a |

A new driver capability, `upgrade_supports_commit_hold()`, returns True only on
`cisco_xe`. The route checks it, not the device type string, so another platform
can join later by overriding it.

## The campaign option: Hold before commit replaces Verify upgrade after reboot

- **Form** (`CampaignFormModal.tsx`): `verify_upgrade` leaves `DEFAULT_OPTIONS`,
  `BooleanOptionKey` and `BOOLEAN_OPTIONS`. In the same place in the list comes
  `{ key: 'hold_before_commit', label: 'Hold before commit' }`, off by default,
  with the help text "After the reload and every check pass, wait for someone
  to click Commit instead of committing. The switch rolls back on its own if
  nobody commits before its auto-abort timer runs out. IOS-XE install mode
  only." `UpgradeCampaignOptions` in `src/api/upgrades.ts` swaps the key the same way.
- **Activate**: the `if options.get("verify_upgrade", True):` branch goes away.
  The reload wait, the version check, the chassis gate and the snapshot
  comparison always run.
- **Reading a stored campaign**: one helper, `_hold_before_commit(options)`, is
  the only reader. It returns `options["hold_before_commit"]` when that key is
  present. Otherwise it returns True when the stored `verify_upgrade` is
  `False`, and False in every other case. A campaign saved with verification turned off
  is therefore verified anyway, and Plexus still does not commit it by itself.
  That keeps what its owner chose then: no automatic commit. The first Activate of such a campaign
  emits an `info` event: "This campaign was saved with 'Verify upgrade after
  reboot' off. It is now verified and held before commit."
- **Dropping the key**: `create_campaign` and `update_campaign` run the stored
  options through `_normalise_options`. That function writes `hold_before_commit` from
  `_hold_before_commit` and deletes `verify_upgrade`, so the key is gone after the
  next save. No data migration rewrites stored campaigns. An API caller that still sends
  `verify_upgrade` gets it translated the same way, not a 422, so older scripts keep working.
  When the edit form opens a campaign that has only the old key, it shows "Hold
  before commit" ticked, reading the same rule through a shared helper in
  `pages/Upgrades/helpers.ts`.
- **Docs**: in `docs/upgrade-tool-guide.md`, the lines that name "Verify upgrade
  after reboot" (the timing table, the rollback notes, the campaign checklist,
  Roll Back / Backout) are rewritten for Hold before commit.

## New state areas

Each area is a new key in `AREAS`, in `STATE_READS`, and in the platform's
`ShowCommands.state`. Every command below already passes `_IOS_ALLOWED` (or
the `CISCO_XE` additions) under an existing prefix, so the allow lists keep their
entries. Only the `state` maps grow. A test asserts that every `state` command
passes `allows`.

Item names are the keys `compare_states` matches on. The item text is what is
compared, and anything listed under "noise" is stripped from it before the compare.

| Area (key, label) | IOS / IOS-XE command(s) | Items: name -> text | Noise (left out) | A loss |
|---|---|---|---|---|
| `stp` Spanning tree | `show spanning-tree root`, `show spanning-tree` | `VLAN0010 root` -> root bridge priority and MAC, root port (`24586 0000.5e00.5301 via Gi1/0/48`); `VLAN0010 Gi1/0/1` -> role and state (`Desg FWD`) | Costs, port priority, hello/max-age/forward timers, the `Type` column (`P2p Edge`), topology change counts and ages | The root bridge or root port of a VLAN changed. A port that was `FWD` is now `BLK`/`BKN`, or has gone from the VLAN |
| `trunks` Trunks | `show interfaces trunk` | `Gi1/0/48` -> mode, status, native VLAN, VLANs allowed and active, VLANs forwarding and not pruned, each list written as ranges (`on trunking native 1 fwd 10-20,30`) | The encapsulation column on platforms that only speak 802.1Q, and the order of lines | A trunk that is gone or no longer trunking, a VLAN that left the forwarding list, or a native VLAN that changed |
| `port_channels` Port-channels | `show etherchannel summary` | `Po1` -> bundle flags, protocol and members with their flags (`SU LACP Gi1/0/1(P) Gi2/0/1(P)`) | The group number column and the "Number of aggregators" lines | A channel that was up (`U`) and is not, or a member that was bundled (`P`) and is now `s`, `D`, `I`, `H` or gone |
| `modules` Modules | IOS-XE: the driver's `upgrade_module_show_command` (`show module`), parsed by `parse_module_state` | `slot 3` -> model, status (`C9400-LC-48U ok`) | Uptime, MAC ranges, the running software column (the version check covers it) | A module that was healthy (`_module_status_ok`) is not, or is gone |
| `stack` Stack members and redundancy | `show switch` (`_stack_member_states`), the driver's `upgrade_redundancy_show_command` (`show redundancy`, `parse_redundancy_state`) | `switch 2` -> role and state (`Member Ready`); `redundancy` -> operating mode and peer state (`sso STANDBY HOT`) | Which member or supervisor is Active (it moves on a reload and an ISSU switchover is meant to move it), priority, MAC, uptime, switchover counters | A member that was `Ready` is not, or is gone. The mode fell from SSO, or the peer is no longer `STANDBY HOT` |
| `environment` Power supplies and fans | IOS-XE: the driver's `upgrade_environment_show_commands` (`show environment status`, `show environment all`), parsed by `parse_environment_state`. IOS: `show environment` | `PS1` -> status (`active`); `fan tray 1` -> status (`good`) | Temperatures, watts, RPM, voltages, inlet/outlet readings | A supply or fan that was good/OK/active is not, or is gone |
| `cdp_lldp` CDP and LLDP neighbors | `show cdp neighbors`, `show lldp neighbors` | `cdp Gi1/0/48` -> neighbor device ID and port (`dist-sw-01 Te1/1/1`), and the same with an `lldp` prefix | Holdtime, capability letters, platform text (the neighbor's own software can change), and a device ID that is cut short | A neighbor that is gone from a local port, or a port now reaching another device |
| `fhrp` HSRP and VRRP | `show standby brief`, `show vrrp brief` | `hsrp Vl10 10` -> state and virtual IP (`Active 192.0.2.1`); the same with a `vrrp` prefix | Priority, the `P` preempt flag column, timers, active and standby router addresses | A group that is gone or is in `Init`/`Listen`/`Speak`, or a virtual IP that changed. Going from `Active` to `Standby` is listed as a change, not a loss: the peer may simply have kept the role |
| `vlans` VLANs | `show vlan brief` | `10` -> name and status (`users active`) | The ports column (the `trunks` and `interfaces` areas cover ports) | A VLAN that was `active` is now suspended, `act/lshut` or gone. A VTP or license change on the new release does this |
| `poe` PoE | `show power inline` | `Gi1/0/5` -> oper state and class (`on 4`) | Watts drawn, the device text, the module power-budget lines | A port that was `on` is `off`, `faulty` or `errdisable` |
| `err_disabled` Err-disabled ports | `show interfaces status err-disabled` | `Gi1/0/7` -> reason (`bpduguard`) | None | Any port that is err-disabled after the change and was not before |

The five existing areas (`routes`, `neighbors`, `interfaces`, `mac`, `arp`) keep
their commands and rules. Platforms other than IOS and IOS-XE do not get the new
areas in this slice. Their snapshots stay the five areas.

**Which captures read which areas.** `first_commands(device_type, areas)` and
`parse_state(device_type, outputs, areas)` take the set of areas to read.
`BASE_AREAS` holds the current five and `UPGRADE_AREAS` the new eleven.

- Deployment captures (`capture_for_deployment`) keep `BASE_AREAS`, so a
  deployment's timing and its stored `state_checks` rule do not change.
- On-demand captures from the State Captures page and upgrade snapshots read
  `BASE_AREAS | UPGRADE_AREAS`.
- `compare_states` skips an area that is missing from both states, so an old
  stored `state_json` with five areas compares cleanly. An area missing from only
  one side shows as `not_compared` ("not read in this capture").

**Settling.** A reload brings routing, CDP (60 s holdtime), LACP, spanning tree
and PoE back over a few minutes. An item caught mid-way, such as a spanning-tree
state of `LIS` or `LRN`, a member flagged `w` (waiting) or a PoE port that is
still negotiating, counts as **settling**, not as a loss. The post-reload
comparison retries while anything is settling or the judge fails (see "Where the
snapshots run").

## How a capture links to the campaign device and the config backup

The new columns go into both the base `SCHEMA` in `routes/database.py` and a new
numbered migration:

- `state_captures.upgrade_device_id INTEGER REFERENCES upgrade_devices(id) ON DELETE CASCADE`,
  indexed. `phase` (existing) holds `before` or `after`. A device that is
  activated again (after a failure) gets a new pair. The pair shown is the newest
  `before` and the newest `after` whose id is larger than that `before`.
- `state_capture_hosts.config_backup_id INTEGER REFERENCES config_backups(id) ON DELETE SET NULL`:
  the `config_backups` row returned by `store_device_config`, called with
  `capture_method="upgrade"` on the same session as the snapshot. If the
  config is unchanged since the newest backup, `store_device_config` re-checks
  that row (`checked_at`) and adds none, and its id is the one stored. So a quiet
  switch points both snapshots at one row, and a release that rewrote the config
  points them at two rows that Config Backups can diff.
- `upgrade_devices` gains `state_verdict TEXT NOT NULL DEFAULT ''` (`passed`,
  `failed`, `unread`, or empty when no comparison ran), `state_reasons TEXT NOT NULL DEFAULT '[]'`
  (the strings `judge` returned), `commit_deadline TEXT` (UTC, see the timer
  section), `held_at TEXT`, `commit_override_by TEXT NOT NULL DEFAULT ''` and
  `commit_override_reason TEXT NOT NULL DEFAULT ''`.
- A device added by address only (`ad_hoc_ips`, so `host_id` is NULL) still
  gets its snapshots: `state_capture_hosts.host_id` is NULL and the address and
  hostname are kept. It gets no `config_backups` row, because that table needs a
  host, and its `config_backup_id` stays NULL. The viewer then says "No config
  backup: this device is not in the inventory".
- `routes/db/state_captures.py`: `create_state_capture` takes
  `upgrade_device_id`. `list_state_captures` leaves upgrade captures out, as it
  does a deployment's for non-creators: they are reached from the campaign.
  `delete_expired_state_captures` also skips rows where
  `upgrade_device_id IS NOT NULL`, so retention never removes a held device's
  evidence. They go when the campaign is deleted (cascade).

The upgrade's entry point, `capture_for_upgrade(upgrade_device_id, phase, conn,
device_type, host_row)` in `state_captures.py`, sends the commands on the
switch session that `_device_activate` already holds (the pre-reload `conn`, or
`new_conn` after the reload) through `asyncio.to_thread(conn.send_command, ...)`
with `READ_TIMEOUT_SECONDS`. It does not open a second session, so it adds no
login and no second credential check. Each command is checked with `allows`
before it is sent. It then calls `parse_state`, stores the capture with
`finish_state_capture_host` / `finish_state_capture`, and returns the state.

## The upgrade's judge rule

`StateRule` gains one optional limit per new area (`stp_changes`,
`trunk_losses`, `port_channel_losses`, `modules_lost`, `stack_losses`,
`environment_losses`, `cdp_lldp_lost`, `fhrp_losses`, `vlans_lost`,
`poe_lost`, `err_disabled_new`), all defaulting to `None` (not judged). A stored
deployment rule therefore parses and judges exactly as before (`extra="forbid"`
still holds), and `judge` gets a branch per new area in the same "lost > limit"
form, naming the first items with `_named`.

`UPGRADE_STATE_RULE` in `device_state.py`:

| Limit | Value | Why |
|---|---|---|
| `neighbors_lost`, `interfaces_down` | 0 | A routing neighbor or a port that was up must come back |
| `routes_lost_pct` | 10, plus a lost default route always fails | As for deployments: summaries and redistributed routes take time |
| `mac_drop_pct`, `arp_drop_pct` | `None` | Every MAC and ARP entry is cleared by the reload. Quiet hosts stay out of the tables for many minutes, so a drop says nothing about the upgrade. The counts are still shown |
| `stp_changes`, `trunk_losses`, `port_channel_losses`, `modules_lost`, `stack_losses`, `environment_losses`, `cdp_lldp_lost`, `fhrp_losses`, `vlans_lost`, `poe_lost`, `err_disabled_new` | 0 | Each loss in these areas is something an upgrade breaks and the operator must see before committing |

A campaign may override the rule through `options["state_rule"]`, an object
validated by `StateRule` when the campaign is saved (400 on an unknown key or an
out-of-range value). The rule is set through the API only in this slice. The form
shows the rule in use, read-only, under Hold before commit.

An area the **before** snapshot could not read is not judged (`not_compared`),
and a `warn` event names it before the reload. An area read before and not after
fails the comparison (`unread`), as `judge` does today.

## Where the snapshots run in `_device_activate`

```
connect -> resolve image -> already-on-target shortcut
  -> image on flash -> boot mode -> boot vars -> redundancy -> modules -> stack
  -> install state gate
  -> [NEW] snapshot BEFORE + config backup          (conn)
  -> activate commands -> wait offline -> wait for SSH
  -> version check -> ISSU standby hot -> _post_reload_chassis_gate
  -> [NEW] snapshot AFTER + config backup, compare, judge, settle retries   (new_conn)
  -> [NEW] verdict failed            -> hold (verdict failed), stop
  -> [NEW] hold_before_commit        -> hold (verdict passed), stop
  -> install commit -> post-commit version and install-state checks -> verified
```

- **Before**, right after `_install_state_gate` and before the activate
  commands, when every gate has passed and nothing is changed yet. If the
  snapshot read nothing usable (status `failed`), the device fails **before any
  reload** with "The state before Activate could not be read: ...". Without a
  "before" there is nothing to compare, and Plexus would have to reload and then
  hold or commit blind. A partial read goes on, with a `warn` that names the
  unread areas.
- **After**, once `_post_reload_chassis_gate` has passed (and on ISSU once the
  standby is HOT), on `new_conn`. The comparison is retried every 60 s while
  anything is settling or the judge fails, up to `options["state_settle_wait"]`
  (default 300 s, at most 1800). Each try replaces the stored `after` capture,
  so the stored pair is the final one. The wait never runs past half the time
  left on the auto-abort timer (read with `_read_install_state` before the first
  try), so a slow network cannot use up the operator's window to commit.
- The **verdict** is written to `state_verdict` / `state_reasons`, an event
  logs it (`success` "State matches the snapshot before Activate", or `error`
  with each reason), and `_emit_device_status` sends it to open viewers.
- The tail that runs `install commit` and the checks after it (the version
  re-read and `_post_commit_install_problem`) moves out of `_device_activate`
  into `_commit_and_confirm(conn, campaign_id, dev_id, ip, device_type,
  expected_version)`. Activate and the Commit endpoint both call it, so the
  commit logic exists in one place.
- **Holding** sets `activate_status="held"`, `verify_status="pending"`,
  `phase="awaiting_commit"`, `held_at`, `commit_deadline` and
  `error_message` (the reasons when the verdict failed, else empty), and emits
  "Waiting for Commit: <timer text>". The phase run treats `held` as finished for its own
  status (`_derive_stale_phase_status` and the end of `_run_phase` count it
  with `completed`), so the campaign is not left `running_activate`. The
  campaign list shows "N waiting for Commit" beside the percentage.
  The percentage counts a held device as not completed, because it is not verified.

## The auto-abort timer while a device waits

- **Read**: `show install summary` via `_read_install_state`, which already
  gives `auto_abort_timer` (`active` / `inactive` / None) and `rollback_in`
  (`HH:MM:SS`). It is read when the device is held, when the Commit endpoint
  runs, and when the operator clicks **Read timer**.
- **Stored**: `commit_deadline` = the time of the read + `rollback_in`, in UTC.
  The time is written down instead of being kept in memory, so the timer survives a server
  restart and needs no background loop. With the timer `inactive`, or active but
  with no time shown, `commit_deadline` is NULL and the text from
  `_abort_timer_text` is kept in `phase_detail`. Plexus does not guess a
  default timer length.
- **Shown** (campaign viewer, held row): "Rolls back at 14:32 (in 1 h 52 min), read
  at 12:40", counting down in the browser from `commit_deadline`. Under 30
  minutes the text uses the warning colour token. Once the deadline has passed, it reads
  "The auto-abort time has passed: the switch has probably rolled back. Run
  Verify to read it". With no deadline it shows the stored timer text.
- **Read timer**: `POST /api/upgrades/campaigns/{campaign_id}/devices/{device_id}/install-state`.
  It opens an SSH session with the campaign credential, so it needs the same
  write checks as Commit (next section), but it changes nothing on the switch.
  It re-reads `show install summary`, updates `commit_deadline` and returns it.
- Re-running **Activate** on a held device does not commit it through
  `_commit_uncommitted_target`, and the `commit_pending_install` option does
  not either. Both refuse with "This device is waiting for Commit; use Commit",
  because a commit there would skip the comparison. **Verify** and **Check
  status** stay read-only and leave the hold in place. The wording in
  `_device_verify_prestage`, "Run Activate to commit it", becomes "Use Commit"
  for a held device.
- **Cancel** (`devices/cancel`) on a held device marks it `cancelled` and
  logs "Not committed: the switch rolls back when its auto-abort timer runs
  out". Plexus sends no `install abort` in this slice.

## Commit: API, permission checks, refusals and override

`POST /api/upgrades/campaigns/{campaign_id}/commit`, body
`{"device_ids": [int, ...], "override_reason": str | null}` (`device_ids` 1 to 500,
`override_reason` at most 500 characters after trimming).

**Permission checks, in order** (the same checks as `execute_phase`):

1. Auth and the `upgrades` feature with the method-based write level, from the
   router's `require_feature_method("upgrades")` dependency.
2. `_require_campaign(request, campaign_id, write=True)`: 404 when the
   campaign is unknown or out of the caller's object scope, 403 when one of its devices is
   read-only to the caller, and 403 unless the caller created the campaign or is
   an admin (`require_owner_or_admin`). The commit runs with the creator's
   credential.
3. `NETMIKO_AVAILABLE`, else 500, as for phases.
4. 409 when `campaign_id in _running_campaigns`.
5. Every `device_ids` entry must belong to the campaign (404 otherwise) and be
   `phase="awaiting_commit"` (409 "Device is not waiting for Commit").
6. The credential comes from `_resolve_campaign_credential`, with the same
   deferred-use rule (`session_owns_credential`) as `execute_phase`.
7. If any listed device has `state_verdict` other than `passed` and no
   `override_reason` is given: 409 listing those devices and their reasons. An
   `override_reason` shorter than 10 characters: 400.

The endpoint answers 202 and runs the work as phase `commit` through
`_run_phase`, with the device ids, so it gets the operation record, the events,
the websocket stream and Cancel like any phase. `commit` joins
`_SUPPORTED_PHASES`, and `_PHASE_STATUS_KEY["commit"]` is `verify_status`. It is
not accepted by `execute_phase`: the field it needs (`override_reason`) only exists on this
endpoint. Each device is first switched from `awaiting_commit` to `committing`
with a conditional `UPDATE ... WHERE phase='awaiting_commit'`, so two clicks or
two servers cannot both send the commit. Whoever loses that race gets 409.

**Per device, on a fresh session, before sending anything:**

| Check | Refused with | Can be overridden |
|---|---|---|
| `show install summary` has no uncommitted install | "Nothing to commit: the switch already rolled back or was committed outside Plexus". Plexus then reads the version. If the target is committed, the device is marked verified with "committed outside Plexus", otherwise it is failed | No |
| The running version is not the target, or `_can_commit_pending` is False (something other than the running release is open) | The same messages as `_install_state_gate` | No |
| The chassis is not healthy now: `_chassis_outstanding` is read once, with no waiting, against the stored baseline. The campaign's `allow_degraded_chassis` option still applies as it does for Activate | "Chassis not healthy: ..." | No |
| The comparison: a fresh `after` snapshot is taken and judged against the stored `before` | The reasons from `judge` | **Yes**, with `override_reason` |
| The fresh snapshot cannot be read at all (`unread`) | "The state after the reload could not be read" | **Yes**, with `override_reason` |

Only the state comparison can be overridden. The version, the open install and the
chassis checks protect the switch itself, so no reason lifts them.

**An override** is allowed only to callers who passed check 2 (the campaign's
creator or an admin), and only with a reason. Plexus records it:

- `_audit("upgrades", "upgrade_commit_override", user=..., detail="campaign 7
  device 192.0.2.10: <reason>; failed: <reasons>", correlation_id=...)`;
- `commit_override_by` and `commit_override_reason` on the device;
- a `warn` event "Committed over a failed state comparison by <user>: <reason>",
  so it shows in the device log and the campaign export.

When the checks pass (or are overridden), `_commit_and_confirm` runs. If it
succeeds, the device is `verify_status="completed"`, `phase="verified"`,
`_share_running_version` runs, and a normal commit is audited as
`upgrade_commit`. If it fails, the device is `failed` with the message
Activate gives today.

**What the frontend shows**: in `CampaignViewerModal.tsx`, a held row gets a
"Waiting for Commit" status, the countdown and a **Commit** button, plus
**Commit all waiting** in the toolbar. Both open a confirmation dialog that names
the devices. When a device's verdict failed, the dialog lists the reasons and asks for the
override reason in a labelled field, and the confirm button reads "Commit
anyway". The new `UpgradeStateSection.tsx` (modelled on
`DeploymentStateSection.tsx`) shows the before and after comparison with
`StateHostDiffs` and links both config backups. Its data comes from
`GET /api/upgrades/campaigns/{campaign_id}/devices/{device_id}/state`, which
`_require_campaign(request, campaign_id)` gates for reading. The answer holds the before and
after captures, the compared rows, the verdict, the reasons, the deadline and
the override. The read and Commit buttons are shown when the campaign's
`can_manage` flag (`_flag_can_manage`) is set.

## Risky cases

| Case | Handling |
|---|---|
| The server restarts while a device waits for Commit | Everything is in the database (`phase`, `held_at`, `commit_deadline`, the verdict and the captures), and the deadline is a fixed time, not a timer in memory. `_repair_stale_running_campaign` counts `held` as finished. `rehydrate_scheduled_upgrades` does not touch held devices. |
| The server restarts during the after snapshot or the settle wait | The device stays in `activate_status="running"`. The stale repair marks it failed with "Interrupted after the reload; install commit was not sent", followed by the timer text. Re-running Activate takes the "already running target" path, which now holds the device instead of committing it whenever its open install is uncommitted. Hold is the safe default here: no comparison verdict has been stored yet. |
| The server restarts during Commit | A device left in `phase="committing"` is fixed on start-up: Plexus reads nothing, sets the device back to `awaiting_commit` and logs "Commit interrupted; check the install state". The next Commit's first check finds out whether the commit went through. |
| Two operators or two servers click Commit | The conditional update to `committing` lets only one of them run it, and the other gets 409. |
| The campaign was stored with `verify_upgrade: false` | `_hold_before_commit` makes it held, and the key is dropped on the next save. See the option section. |
| Old stored captures (`state_json` with five areas) and old deployment rules | `compare_states` skips areas missing from both states, and every new `StateRule` limit defaults to `None`. |
| A device added only by address | It gets its snapshots but no config backup row. See the linking section. |
| The auto-abort timer runs out while the device waits | Commit's first check finds no open install and says so. The viewer shows that the deadline has passed. |
| A command the platform does not know (`show module` on a stackable, `show vrrp brief` with VRRP not compiled in) | `command_rejected` gives `absent`, so the area is not compared, the same as MAC on a router today. |
| Other work in this checkout | The design touches only the files listed above. The change to the Firmware (CPLD) column that is already in the tree stays as it is. |

## Not in this slice

- Plexus sending `install abort` (a Roll back button).
- Setting the auto-abort timer length from the campaign: `install activate auto-abort-timer`.
- Alerts or notifications when a held device's deadline gets close.
- The new state areas for NX-OS, EOS, Junos and the other platforms.
- Editing the campaign's state rule in the form.

## Test plan

Local runs cover only the files listed below. The full suite and the coverage
gate are left to CI.

**`tests/test_device_state.py`**
- `parse_state` reads each new area from canned IOS and IOS-XE output written
  with invented names and `192.0.2.0/24` addresses: spanning tree with a root
  port and a blocked port, a trunk with a pruned VLAN, a port-channel with a
  suspended member, a stack with a member removed, a power supply marked faulty,
  CDP lines wrapped after a long device ID, HSRP in Speak, a suspended VLAN,
  PoE off, and an err-disabled port.
- The noise columns (timers, costs, watts, holdtime, the Active member moving) do
  not cause a change, and settling states are reported as settling.
- `compare_states` on a five-area old state against a full new one gives no
  rows for areas missing from both sides.
- `judge` with `UPGRADE_STATE_RULE` and each new limit. A stored deployment rule
  without the new keys still validates and judges the same.

**`tests/test_device_state.py`**, beside its existing `STATE_READS` tests
- Every command in `CISCO_IOS.state` and `CISCO_XE.state` passes `allows`.

**`tests/test_state_captures.py`**
- `capture_for_upgrade` stores `upgrade_device_id`, the phase and
  `config_backup_id`. An unchanged config reuses the newest `config_backups` row
  (`checked_at` set, no new row). An ad-hoc device gets NULL `host_id` and NULL
  `config_backup_id`.
- `list_state_captures` leaves upgrade captures out, and
  `delete_expired_state_captures` spares them.
- On-demand captures read every area, and deployment captures still read only the base five.

**`tests/test_upgrades_activate_commit.py`** (fake connection, as the file does today)
- A before snapshot that reads nothing fails the device before any activate
  command is sent.
- Comparison passes with hold off: `install commit` is sent and the device is verified.
- Comparison passes with hold on: no commit, the device is `held` /
  `awaiting_commit`, and `commit_deadline` comes from a `time before rollback - 01:52:08` summary.
- Comparison fails with hold off: no commit, held with `state_verdict="failed"` and the reasons.
- The settle retry: a first after-read that is settling and a second that passes
  give `passed`. The wait stops at half the timer.
- A campaign stored with `verify_upgrade: false` and no new key is verified and
  held. `verify_upgrade: true` or no key commits.
- NX-OS-style empty commit command: hold ignored with the `warn`, a failed
  comparison fails the device.
- Re-running Activate on a held device refuses, and `commit_pending_install` does not commit it.

**New `tests/test_upgrades_commit.py`**
- Permissions: 401 with no session, 403 without `upgrades` write, 404 for a
  campaign outside the caller's object scope, 403 for a caller who neither created the
  campaign nor is an admin, 404 for a device of another campaign, 409 while a phase
  runs, 409 for a device that is not waiting.
- Refusals: no open install (and the "committed outside Plexus" outcome), a
  different running version, an unhealthy chassis (not lifted by an override reason),
  and a failed comparison without a reason (409) or with a 5-character reason (400).
- An override with a reason: commit sent, the `upgrade_commit_override` audit row,
  the device fields and the `warn` event.
- Two Commit calls at once: one runs and the other gets 409.
- Start-up after an interrupted commit puts a `committing` device back to `awaiting_commit`.

**`tests/test_upgrades_operations.py`**
- `_derive_stale_phase_status` and `_repair_stale_running_campaign` with held
  devices, and the campaign list's "waiting for Commit" count.

**Frontend** (`pages/Upgrades/helpers.test.ts`, a new `UpgradeStateSection.test.tsx`)
- The hold rule on stored options (old key false or true, or the new key) and the form
  writing only `hold_before_commit`.
- The countdown text (in time, under 30 minutes, passed, no deadline).
- The Commit dialog requires a reason only when a verdict failed, and its
  confirm button changes to "Commit anyway".

**CI commands** for the implementation:
- `pytest` on the files above, with a `PLEXUS_TEST_PG_URL` database of its own;
- `ruff check` and `ruff format --check` on the changed Python files, and `mypy netcontrol templates`;
- in the frontend, `npm run lint`, `npm run typecheck` and `npx vitest related --run` on the changed sources;
- `python tools/verify.py --strict` with the changed paths.

**On the running app** (`verify-plexus` skill): a seeded campaign with a fake
switch held for Commit, then the viewer screenshot of the countdown, the
comparison and the override dialog.
