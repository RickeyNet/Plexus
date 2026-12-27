# Upgrading ArubaOS-Switch with the upgrade tool

Status: the driver methods (`netcontrol/drivers/aruba.py`) and the campaign's
steps (`netcontrol/routes/upgrades.py`) are built, but nothing was tried on a
switch and the campaign form and guide do not cover the platform, so the driver
stays `upgrade_ready = False` and campaigns refuse it. The design calls were made by the assistant under the
"fewer questions, just build" rule and have not been reviewed by the owner.

As built: Prestage runs the health check (CPU and memory from
`show system information`) and config backup, then copies the image; Transfer
copies it too and skips a slot that already holds it. The model for the image
map is the `Chassis:` line of `show modules`, a layout not confirmed on a
switch. The wait for stack members to hold the image is not built, as its
command and output are unconfirmed.

As built, Activate and after: the open comparison is judged by
`_finish_on_target`, the code the other platforms without a commit use. Check
status and Prestage only say that the comparison is open; Activate and Verify
run it. A device on the target with no `before` and no recorded previous slot is
shown as "On target, not compared", not as done. Accept state is the existing
Verify with an `override_reason`, not an endpoint of its own.

Applies to device types `aruba_osswitch`, `aruba_procurve` and `hp_procurve`
(AOS-S, formerly ProVision: 2530, 2540, 2930F/M, 3810M, 5400R and the HP
ProCurve switches before them). AOS-CX and Instant On are not covered. It
builds on `ArubaOSSwitchDriver` (`netcontrol/drivers/aruba.py`), which today has
no upgrade capability, and follows
[upgrade state verification and Hold before commit](2026-12-21-upgrade-state-verification-design.md).

## How far the vendor facts were checked

HPE's documentation site refused direct page reads (HTTP 403). Three levels are
used below:

- **[paper]**: read in full text in HPE's white paper *Backplane Stacking and
  VSF Best Practices on ArubaOS-Switch* (examples use 16.07).
- **[extract]**: taken from a web search's or page reader's extract of an HPE
  page or guide (16.05 to 16.11), not from its text read in full. Read the page,
  or try the command on a lab switch, before building on it.
- **UNCONFIRMED**: no vendor statement found. The build must settle it on a lab
  switch first. No command is invented for it.

Sources: the [stacking paper](https://higherlogicdownload.s3.amazonaws.com/HPE/MigratedAssets2/Backplane%20Stacking%20and%20VSF%20Best%20Practices.pdf),
the [16.11 Basic Operation Guide](https://arubanetworking.hpe.com/techdocs/AOS-Switch/16.11/Aruba%20Basic%20Operation%20Guide%20for%20AOS-S%2016.11.pdf),
[boot command](https://arubanetworking.hpe.com/techdocs/AOS-S/16.11/MCG/YC/content/kb/boo-com.htm),
[setting the default flash](https://arubanetworking.hpe.com/techdocs/AOS-S/16.11/MCG/KB/content/kb/set-def-fla-boo.htm),
[using SCP and SFTP](https://arubanetworking.hpe.com/techdocs/AOS-S/16.11/MCG/KB/content/kb/usi-scp-sft.htm),
[verifying the flash is signed](https://arubanetworking.hpe.com/techdocs/AOS-S/16.10/ASG/WC/content/common%20files/ver-fla-is-sig.htm)
and the [16.11 release notes](https://arubanetworking.hpe.com/techdocs/AOS-Switch/RN/16.11/AOS-S%20Switch%2016.11.0008%20Release%20Notes.pdf).

## Platforms and image names

A switch holds two software images, in **primary** and **secondary** flash, and
boots one of them.

**Version from the file.** The image is one `.swi` file named for its branch and
release, such as `WC_16_07_0002.swi` [paper]. The upload reads it from the name:

```
^([A-Z]{1,2})_(\d{2})_(\d{2})_(\d{4})\.swi$   ->   WC.16.07.0002
```

A renamed file is refused at upload. Whether every release (K, Q and other older
branches) follows this form, and whether the version can be read from inside the
file, are UNCONFIRMED.

**Version from `show version`.** The output has an `Image stamp:` block with the
version on an indented line of its own (`WC.16.10.0003`), and a `Boot Image:`
line saying `Primary` or `Secondary` [extract]. The version pattern already
exists in `netcontrol/drivers/show_version.py`; reuse it. A new parser reads
`Boot Image:`.

**Which switch takes which file.** The letters before the first dot are the
branch. The rule is: **the image's branch must equal the running version's
branch**. It needs no model table and stops a wrong-family file. The campaign's
model-to-image map still picks the file. Release notes pair WC with 2930F and
2930M, and KB with 3810M and 5400R [extract]; which models take YA, YB, YC and
the older branches is UNCONFIRMED and the rule does not depend on it.

**Upload.** Images get platform `aos-switch` (today an upload is `iosxe` unless
it is UPS firmware). A campaign never offers an image of one platform to a
device of another.

## Storage check

There is no file system to clean and no `dir`: each of the two flash images is a
slot, and a copy overwrites the slot it targets [extract].

1. Read `show flash`: size, date and version of both images, and `Default Boot`
   [extract].
2. Read `show version` for `Boot Image`.
3. The **target** is always the slot the switch did **not** boot from, so the
   running release stays on the switch as the way back. The option `dest_path`
   does not apply.
4. **Never copy onto the slot `Default Boot` names.** A copy cut off there could
   leave the switch set to boot a broken image. That slot can be the one not
   booted from: an Activate interrupted before its reload, a boot that fell back,
   or someone's `boot set-default flash` with no reload yet. If a copy is needed
   and `Default Boot` names the target slot, or cannot be read, the device is
   refused and nothing is sent. The message names both slots' versions and says
   to set the default to the booted slot
   (`boot set-default flash <booted>` [extract]) and run Prestage again, once the
   operator knows nobody staged that image on purpose. Plexus does not change
   `Default Boot` itself here. It reads `show flash` for this just before each
   copy attempt, retries included. A slot that needs no copy (see Prestage) is
   not refused.
5. An event names what the copy replaces: "Secondary holds WC.16.08.0001; it
   will be overwritten".

On a release whose power cycle always boots primary, whatever `Default Boot`
says (UNCONFIRMED, see Activate and reload), a copy to primary from a switch
booted from secondary carries the same risk, and step 4 does not cover it.
Settle it on a lab switch before building Prestage.

A command that reports free flash space, and the largest image each model
accepts, are UNCONFIRMED. There is no space gate: a copy the switch refuses
fails Prestage with the switch's own message.

## Transfer and image check

**Ways to copy.** The switch can pull the file:
`copy sftp flash <user>@<server> WC_16_07_0002.swi primary` [paper], or `copy
tftp flash <server> <file> [primary|secondary]` (primary when not said)
[extract]. Both need a file server the switch can reach, which Plexus is not.

**What Plexus does: push over SFTP.** The switch runs an SFTP and SCP server
once `ip ssh filetransfer` is configured, one session at a time [extract].

- Netmiko has no file transfer class for this platform, so the existing
  `file_transfer` call cannot be used. The driver needs its own SFTP put
  (paramiko) with the same progress reporting and retries. It accepts only the
  SSH host key that the open command session saw.
- The remote paths of the slots are `/os/primary` and `/os/secondary`
  [extract]: the switch's file tree under "SCP/SFTP operating notes", page 269
  of the [2530 management guide for 16.05](https://www.manualslib.com/manual/1536241/Aruba-2530.html?page=269)
  (a mirror of HPE's guide). Users cannot create or remove files there. Other
  models and releases were not checked.
- Plexus does not turn `ip ssh filetransfer` on itself: it also disables TFTP
  and auto-TFTP [extract]. Without it Prestage fails and says which command an
  operator must add.

**Check after the copy.** A switch write may still be running when the session
ends, so read until `show flash` is stable. All three must hold:

1. `show flash` shows the target version in the target slot.
2. `verify signature flash primary|secondary` answers `Signature is valid`
   [extract]. A release that does not know the command gets a `warn`; any other
   answer fails.
3. The slot's size equals the local file's size. That the two figures are
   byte-equal is UNCONFIRMED; if a lab switch shows otherwise, drop this check.

No command that prints a flash image's MD5 is confirmed, so `skip_md5` has no
effect here.

## Prestage

```
connect -> show version, show flash -> gates (see Refusals)
  -> pick the slot not booted from -> Default Boot check -> SFTP put
  -> image check
  -> stacks: wait for the members to hold the same image
```

`upgrade_has_discrete_prestage()` stays False: there is no install step, and the
copy changes nothing about what runs or boots next. A slot that already holds
the target version and passes the image check is not copied again. A copy cut
off partway (server restart, lost session) is repeated: the slot it left behind
is never trusted without the image check.

## Activate and reload

1. Connect, repeat the gates and the image check, read which slot holds the
   target.
2. Take the **before** snapshot and config backup, as the state design says.
   Storing it clears the device's `state_verdict`, `state_reasons`,
   `commit_override_by` and `commit_override_reason`, so an earlier run's
   result never stands for this one. Today nothing clears them.
3. `write memory` (already the driver's `save_config_commands`).
4. Keep a configuration the old release can read. Read the active file's name
   from `show config files` and copy it:
   `copy config <active> config plexus-pre-upgrade` [extract]. If the copy fails
   (no free configuration slot, or an older release), stop before the reload.
   The number of configuration slots per model is UNCONFIRMED. The option
   overwrites only the file of that name.
5. `boot set-default flash <target>` [extract], confirming its prompt, then read
   `show flash` again: `Default Boot` must name the target.
6. `boot system flash <target>` [paper, extract], confirming its prompt. The
   wording of the prompts differs between releases, and whether it also asks to
   save the configuration is UNCONFIRMED. An unrecognised prompt is answered
   `n`, and the device fails before the reload, with `Default Boot` put back to
   the old slot.

Step 5 makes the next boot the same whether it comes from step 6, a power cut or
a later `reload`. HPE's pages disagree on what a power cycle boots on older
releases (one says always primary), so that is UNCONFIRMED for them.

**The wait.** Some releases update the boot ROM and **boot twice by themselves**;
power must not be cut [extract]. The first SSH answer is therefore not the end:
Plexus keeps one session open and reads `show version` on it for five minutes. A
restart ends the session, so the wait then starts over on a new one; no uptime
format has to be known. The version is checked after that. The offline and online timeouts must
allow for two boots. Real boot times per model are UNCONFIRMED.

`upgrade_supports_issu()` stays False. The 5400R VSF `vsf sequenced-reboot`
[paper] is not used in this slice.

## Verify

After the wait:

1. `show version`: the running version is the target and `Boot Image` is the
   target slot. The old version means the boot fell back or never happened:
   the device fails and says which slot booted.
2. `show flash`: `Default Boot` is the target slot.
3. Stack and management module gate (see Stacks and HA pairs).
4. The **after** snapshot, compared and judged with `UPGRADE_STATE_RULE`,
   retried while settling, up to `state_settle_wait`.

The campaign's Verify and Check status phases run steps 1 to 3 and change
nothing on the switch. While the device's comparison is open (next section)
they also run step 4.

## An open comparison: no "done" without a verdict

A device's comparison is **open** when its newest `before` snapshot was read
(`get_upgrade_before_state` returns it), `state_verdict` is not `passed` and
`commit_override_by` is empty. That covers a failed comparison, an unread one,
and a reload or settle wait cut off by a restart (the verdict is still empty).

Today `_mark_device_on_target_version` marks every step completed for a device
already running the target, from four places (Prestage or Transfer, Activate,
Verify, Check status). On this platform none of them may do that while the
comparison is open. One shared helper in front of the four:

1. Runs Verify steps 1 to 3 (running version and `Boot Image`, `Default Boot`,
   stack). A failure fails the device as usual.
2. Takes a **fresh** `after` snapshot on the same session and judges it against
   the stored `before`, with the settle retries (`_state_after_reload`). It
   stores `state_verdict` and `state_reasons`. An `after` left over from an
   interrupted run is never judged.
3. `passed`: the device is marked done. `failed` or `unread`: it is failed with
   the reasons and the rollback commands. It is not marked done, and nothing is
   sent to the switch.

A device with no readable `before` (never activated by this campaign, or added
to a new one) keeps today's shortcut: there is nothing to compare with.

**Accepting a real difference.** Some differences are intended or harmless (a
neighbor removed during the window). The operator accepts them with **Accept
state**, offered on a device whose stored verdict is `failed` or `unread` (one
cut off before a verdict runs Verify first). As for Junos it is
`POST /api/upgrades/campaigns/{campaign_id}/execute` with `"phase": "verify"`,
`device_ids` and `override_reason`.

- Same permission checks, credential rule and 409 while a phase runs as the
  state design's Commit endpoint; the reason is required, 10 to 500 characters.
  A device whose comparison is not open is refused (409).
- Per device: Verify steps 1 to 3, which a reason does not lift, then a fresh
  `after` snapshot and judgement. If it passes now, the device is marked done as
  above and no override is recorded.
- Otherwise it records `commit_override_by` and `commit_override_reason`, keeps
  the `failed` or `unread` verdict and its reasons, writes the audit row
  `upgrade_state_override`, emits a `warn` event naming the user, the reason and
  the differences, and marks the device done.
- The campaign viewer's dialog lists the stored reasons and has a labelled
  reason field. It sends nothing to the switch that changes it.

## Commit or confirm

AOS-S has **no commit**: no uncommitted state and no timer that brings the old
release back. The new release is permanent, in the sense of surviving the next
boot, from the moment Activate sets the default flash. No vendor page read here
describes a trial boot.

So **Hold before commit has nothing to hold** on this platform, and follows the
state design's rule for platforms like that:

- `upgrade_supports_commit_hold()` stays False and `upgrade_commit_command()`
  returns `""` (the base method raises).
- The option is ignored with the `warn` event "This platform commits during the
  activate; there is nothing to hold". No Commit button, no held state.
- The before and after comparison still runs. A failed or unread comparison
  fails the device with the reasons, leaves it running the new release and
  points the operator to Rollback. Plexus never rolls back by itself. The
  device stays failed until a later comparison passes or an operator uses
  Accept state.
- A campaign saved with "Verify upgrade after reboot" off is verified like any
  other.

The campaign form's help text for the option already says IOS-XE only.

Not chosen: imitating a hold by leaving `Default Boot` on the old slot and
making Commit send `boot set-default flash`. It would not roll back on any
timer, and it rests on the UNCONFIRMED power-cycle behaviour.

## Rollback

The old release is still in the other slot, unless a second upgrade has written
over it. In this slice Rollback is a documented operator procedure; Plexus sends
none of it.

1. `show flash`: the other slot holds the old version.
2. `boot set-default flash <old>` [extract].
3. `boot system flash <old> config plexus-pre-upgrade` [extract]. The `config`
   form applies to this boot; to keep the pairing for later boots,
   `startup-default <old> config plexus-pre-upgrade` [extract].

The device's failure message names these commands with the slot filled in.

Limits from the release notes [extract]: going below 16.01 is not allowed with
more than 16 MSTP instances, `max-vlans` over 2048 or in a VSF stack; going
below 16.04 generates new SSH keys, so Plexus's stored host key will no longer
match. Whether the boot ROM goes back with the software is UNCONFIRMED.

## Stacks and HA pairs

One campaign device is one management address: the whole stack or chassis.

| Kind | How it is read | Upgrade |
|---|---|---|
| Backplane stack (3810M, 2930M) | `show stacking` | Copy to the Commander; the image syncs to the same slot on every member in the background; `boot system flash` reboots the whole stack [paper] |
| VSF fabric (2930F, 5400R pair) | `show vsf` | The same [paper]. `show vsf` must join the driver's allow list |
| 5400R with two management modules | `show redundancy` | A new image on the active module is copied to the standby unless redundancy is disabled; `boot system` boots both [extract] |

- **Before the reload**: every member is Commander, Standby or Member. Any of
  `Standby Booting`, `Booting`, `Missing`, `Not Joined` or `Failed` [extract]
  refuses, as does a stack whose status is a fragment.
- **Image on every member**: HPE says to check each member from its member
  context with `show flash` [extract]. How to enter it in this session and what
  the output looks like are UNCONFIRMED. Until that is settled, Activate of a
  stack or redundant chassis is **refused** (Prestage is allowed): a member
  without the image must not be rebooted blind.
- **After**: the same members, none missing, one software version. Which member
  is Commander may change and is not a loss.
- There is no member-by-member upgrade: the whole stack is down for the reboot,
  and the campaign viewer's confirmation says so.
- Two switches doing VRRP for each other are two campaign devices. Plexus does
  not detect the pair; the operator puts them in separate batches.

## Snapshot commands

Today `ARUBA_OSSWITCH.state` reads OSPF neighbors, interfaces, MAC and ARP, and
routes come from the driver's `route_table_commands` (`show ip route`). The
parsers for the eleven upgrade areas read Cisco tables, so each area below
needs an AOS-S parser chosen through the driver. The output formats are
UNCONFIRMED here: write each parser from output captured on a lab switch and
rewritten with invented data. A capture is filled only by commands already in
the driver's allow list, plus the two marked "add".

| Area | Command(s) | Items: name -> text |
|---|---|---|
| `routes` | `show ip route` | as today |
| `neighbors` | `show ip ospf neighbor` | as today (OSPF only) |
| `interfaces` | `show interfaces brief` | as today |
| `mac`, `arp` | `show mac-address`, `show arp` | as today |
| `stp` | `show spanning-tree` | instance root and root port; port state and role |
| `trunks` (tagged ports) | `show interfaces status` | port -> untagged and tagged VLANs. Releases before 16.x reject it: `absent`. A port with several tagged VLANs prints `multi`, so a VLAN lost from it is not seen here; `vlans` covers only the VLAN's existence |
| `port_channels` | `show trunks`, `show lacp` | AOS-S calls these trunks (`Trk1`): member port -> group and LACP status |
| `modules` | `show modules` | slot -> model and status |
| `stack` | `show stacking`, `show vsf` (add), `show redundancy` (add) | member -> role; not the Commander's identity |
| `environment` | `show system power-supply`, `show system fans`, `show system temperature` | supply and fan -> status; temperatures only as status, no readings |
| `cdp_lldp` | `show lldp info remote-device`, `show cdp neighbors` | local port -> neighbor, as the other platforms |
| `fhrp` | `show vrrp` | VLAN and VRID -> state and virtual address |
| `vlans` | `show vlans` | ID -> name |
| `poe` | `show power-over-ethernet brief` | port -> delivering or not; no watts |
| `err_disabled` | none | `absent`: no command listing ports disabled by a protection feature is confirmed |

`_trunk_worse` in `device_state.py` splits a Cisco trunk line by position, so the
AOS-S parser must either write the same item shape or bring its own comparison. Member and port names stay as the switch prints them
(`1/1`, `A1`, `Trk1`).

## Refusals

Each stops the device with a message, before anything on the switch changes.

| When | Refusal |
|---|---|
| The image's platform is not `aos-switch`, or its file name gives no version | Upload or campaign save |
| The image's branch differs from the running branch | Prestage, Activate |
| `show version`, `Boot Image` or `show flash` cannot be read | Prestage, Activate |
| The target version is older than the running one | Prestage, Activate: downgrades are manual in this slice (see Rollback limits) |
| Already running the target | Not a failure, nothing sent. Marked done only when the comparison is not open; otherwise compared first (see An open comparison) |
| A copy is needed and `Default Boot` names the target slot, or cannot be read | Prestage |
| `ip ssh filetransfer` off, or the SFTP session is refused | Prestage |
| The account does not reach manager level | Prestage, Activate |
| The target slot fails the image check | Prestage, Activate |
| A stack member or management module is not healthy, or per-member image check not available | Activate |
| The before snapshot reads nothing, or the config copy fails | Activate |
| `skip_md5`, `dest_path`, ISSU, Hold before commit, `commit_pending_install` | ISSU refuses Activate; the others are ignored, Hold with its `warn` |

**Restart and shared-work cases.**

- *During Prestage*: run it again.
- *After the reload command, during the wait, the after snapshot or the settle
  wait*: no verdict is stored, so the comparison is open. Verify or Activate
  takes a fresh `after` snapshot and judges it against the stored `before`. The
  device goes green only if that passes; otherwise it is failed with the
  reasons, or as unread.
- *Between setting `Default Boot` and the reload command*: `Default Boot` names
  the new slot with no reload. The next Activate continues with a new `before`.
  A Prestage that would have to copy onto that slot is refused (Storage check).
  If a power cycle boots the new release first, the comparison is open against
  the stored `before`.
- *The stale device rows*: `_repair_stale_running_campaign` today changes only
  the campaign's status; the device keeps `running` and gets no message. It
  must also, for this platform (others without a commit read `running` at the
  next Activate), set each `running` step of a
  device to `failed` (with `phase="failed"`) and write `error_message`, with a
  conditional update so a row that has moved on is left alone. For Activate:
  "Interrupted during Activate; the state was not compared. Default Boot may
  already name the new release, so a power cycle or reload would boot it. Run
  Verify." For Prestage: "Interrupted during Prestage; run it again." This runs
  when the campaign is next listed or opened. IOS-XE rows stay as they are:
  Activate there reads `activate_status="running"` to hold an interrupted
  device.

An existing campaign or stored capture needs no migration.

**Build notes.** The activate and prestage paths in
`netcontrol/routes/upgrades.py` assume IOS-XE (`dir`, `verify /md5`, netmiko
`file_transfer`, install state). Platform steps go behind driver capabilities,
not device type strings, and all three device types resolve to the same driver.

## Test plan

Fixtures use invented names (`access-sw-01`, `dist-sw-01`) and `192.0.2.0/24`
addresses, with fake connections and a fake SFTP client. No test reaches a
switch.

- `tests/test_upgrades_aruba.py` (new): version from the file name, including
  refused names; `show version` and `show flash` parsers; slot choice for each
  booted slot; branch mismatch and downgrade refusals; copy skipped when the
  slot already matches; no copy when `Default Boot` names the target slot or
  cannot be read, including when it changes between retries, and no refusal there
  when the slot already matches; a truncated copy fails the image check; a signature
  answer other than valid fails; the command order of Activate, with nothing
  sent after a failed gate; an unknown prompt puts `Default Boot` back; the
  double boot wait; a stack with a missing member; Hold ticked gives the `warn`
  and no held state; a failed comparison fails the device and names the rollback
  commands.
- Open comparison, in the same file: after a failed and after an unread
  comparison, each of Prestage, Activate, Verify and Check status leaves the
  device failed while the difference remains, and marks it done once a fresh
  snapshot passes. A new `before` clears an old `passed` verdict. A device with
  no `before` is still marked done by the shortcut.
- Restarts, same file: cut off after the reload, then Activate (and separately
  Verify) with a matching state ends `passed` and done; with a lost neighbor ends
  `failed`, not done; with an unreadable state ends `unread`, not done. Cut off
  between `Default Boot` and the reload: Activate takes a new `before` and
  reloads.
- Accept state, same file: the permission refusals as for Commit; 409 with no
  open comparison; no or a short reason refused; wrong version, boot slot or
  stack not lifted; an accepted difference ends done with the verdict still
  `failed`, the override fields, the audit row and the `warn` event.
- `tests/test_upgrades_operations.py`: the stale repair marks this platform's
  running device rows failed with the message for the step, and leaves IOS-XE
  rows untouched.
- Frontend: Accept state shows only for an open comparison and needs a reason.
- `tests/test_device_state.py`: each AOS-S area parser from canned output; noise
  does not count as a change; `err_disabled` is `absent`; every state command
  passes `allows`.
- `tests/test_upgrades_activate_commit.py`: the Cisco paths are unchanged.
- **On a lab switch, before release**: every UNCONFIRMED and [extract] item
  above, on one standalone switch, one backplane stack and one VSF fabric,
  including one rollback.
- CI commands for the implementation: `pytest` on the files above with a test
  database of its own, `ruff check`, `mypy netcontrol templates`, and
  `python tools/verify.py --strict` with the changed paths.

## Not in this slice

- A Roll back button, and any automatic rollback.
- Having the switch pull the image from a file server.
- 5400R sequenced reboot, and member-by-member reboots.
- Boot ROM updates as a step of their own.
