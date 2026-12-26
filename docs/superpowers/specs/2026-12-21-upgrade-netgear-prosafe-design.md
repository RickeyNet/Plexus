# Upgrade tool: Netgear ProSAFE (`netgear_prosafe`)

Status: the driver's commands and parsers are built, and so are the Prestage,
Transfer, Activate and Verify steps. Check status, the campaign form's options
and the user guides are not, so the upgrade tool stays off for these switches. Nothing here has been run against a Netgear
switch. The design calls were made by the assistant under the "fewer questions,
just build" rule and have not been reviewed by the owner.

It builds on `2026-12-21-upgrade-state-verification-design.md` (snapshot before
Activate, comparison after the reboot, Hold before commit) and on the driver in
`netcontrol/drivers/netgear.py`.

**Unconfirmed** below means: no Netgear page that was read states it. The build
must confirm it on a switch (or a newer manual) before relying on it, and must
refuse instead of guessing when the output is not what it expects.

## Sources read

| Page | Used for |
|---|---|
| [M4250 / M4350 CLI manual](https://www.downloads.netgear.com/files/GDC/M4350/M4350_CLI_Manual_EN.pdf) (202-12994-01, November 2026), also the [M4250 copy](https://www.downloads.netgear.com/files/GDC/M4250/M4250_CLI_Manual_EN.pdf) | `copy`, SCP push, dual images, `image verify`, `boot system`, `show bootvar`, `update bootcode`, stacks, `reload` |
| [M4300 CLI manual](https://www.downloads.netgear.com/files/GDC/M4300/M4300-M4300-96X_CLI_EN.pdf) (software 12.0.15 and earlier) | The same for M4300 |
| [M4500 CLI manual](https://www.downloads.netgear.com/files/GDC/M4500/M4500_CLI_EN.pdf) (software 7.0.0 and later) | Why M4500 is refused |
| Release notes: [M4350 14.0.6.19](https://kb.netgear.com/000070700/M4350-Firmware-Version-14-0-6-19), [M4350 14.0.9.10](https://kb.netgear.com/000070891/M4350-Firmware-Version-14-0-9-10), [M4250 13.0.7.6](https://kb.netgear.com/000070972/M4250-Firmware-Version-13-0-7-6), [M4300 12.0.19.24](https://kb.netgear.com/000070974/M4300-Firmware-Version-12-0-19-24), [M4300 12.0.7.9](https://kb.netgear.com/000060350/M4300-Firmware-Version-12-0-7-9) | File names, `update bootcode`, upgrade and downgrade warnings, the TFTP copy and reload steps |
| Release notes: [M4500 7.0.3.21](https://kb.netgear.com/000066229/M4500-32C-M4500-48XF8C-Firmware-Version-7-0-3-21), [7.0.4.12](https://kb.netgear.com/000066364/M4500-32C-M4500-48XF8C-Firmware-Version-7-0-4-12), [7.0.4.30](https://kb.netgear.com/000070324/M4500-32C-M4500-48XF8C-Firmware-Version-7-0-4-30) | M4500 image types and staged upgrade paths |

Newer releases than the ones above may exist. The manuals of the older lines
(M4100, M5300, M6100, M7100, GSM72xx) were not read.

## Platforms and image names

| Models | Current release line read | Image file | In this design |
|---|---|---|---|
| M4350 | 14.0.x | `M4350-v14.0.9.10.stk` (inside `M4350_V14.0.9.10.zip` style downloads) | Supported |
| M4250, 16 ports or fewer | 13.0.x | `M4250L-v13.0.7.6.stk` | Supported |
| M4250, 24 ports or more | 13.0.x | File name unconfirmed | Supported once the name is confirmed |
| M4300 | 12.0.x | `M4300-v12.0.19.24.stk` | Supported, pull transfer only |
| M4500-32C, M4500-48XF8C | 7.0.x | `.deb` or an `onie-installer-...` file | Refused |
| M4100, M5300, M6100, M7100, GSM72xx | not read | not read | Refused |

The download is a `.zip`. The operator uploads the `.stk` inside it to Software
Images. The image map matches on `show version`'s *Machine Model* (`M4350-`,
`M4300-`, `M4250-`), as other platforms do.

**Version from the file name:** `^(?P<family>M4[0-9]{3}L?)-v(?P<version>\d+\.\d+\.\d+\.\d+)\.stk$`,
all four parts. The shared `_extract_version` in `netcontrol/routes/upgrades.py`
keeps only three (`14.0.9` from `14.0.9.10`), which would call two different
releases the same. The version parse therefore becomes a driver capability,
with today's expression as the default. A file name that does not match is
refused.

**Version from the switch:** `show version`, *Software Version*, already read by
`netcontrol/drivers/show_version.py` for `netgear_prosafe`; the model is
*Machine Model*. Versions compare as four integers.

## Storage check

The switch keeps two images, `image1` and `image2`. One is **active** (boots at
the next reload), the other is the **backup**. An upgrade writes the backup
only, so the running release is never touched.

1. `show bootvar`: which slot is active, which is backup, the version in each,
   for every stack unit. The manual defines the command but prints **no sample
   output**, so the layout is **unconfirmed**. If the parser cannot name exactly
   one active and one backup slot on every unit, the device is refused.
2. `dir`: lists the files in flash with their sizes, `image1` and `image2`
   among them. A free-space line for internal flash is **unconfirmed**. When
   `dir` prints one, it must cover the new image minus the backup image being
   replaced, plus 10%. When it does not, the step logs a `warn` that free space
   could not be read and relies on the switch rejecting a copy that does not
   fit, followed by the image check below.
3. The image file name is at most 31 characters (the manual's limit for `copy`).

Plexus never sends `delete image1` / `delete image2`.

## Transfer and image check

The destination is always the backup slot found above.

**M4250 and M4350: SCP push.** The manual documents pushing from a host once
`ip scp server enable` is set:
`scp <image file> user@<switch>:backup`.

1. Read whether the SCP server is on (the command that shows it is
   **unconfirmed**; the configuration line `ip scp server enable` in
   `show running-config` is used).
2. If it was off, send `ip scp server enable`, and send
   `no ip scp server enable` after the transfer, also when it fails. The device
   records that Plexus turned it on, so a run interrupted by a restart turns it
   off on the next Transfer or Activate.
3. Push with the `scp` library over the campaign credential (netmiko's
   `file_transfer` has no Netgear support). Management operations on the switch
   are blocked during the transfer, so nothing else is sent until it ends.

**M4300: the switch pulls.** Its manual documents no SCP server. The documented
form is `copy tftp://<server>/<file> image2` (or `image1`), which asks
`Are you sure you want to start? (y/n)` and reports
`File transfer operation completed successfully.` The campaign gets one option,
`image_server_url` (`tftp://192.0.2.20/`), naming a server the operator runs;
Plexus runs none. The manual also lists `scp://` and `sftp://` sources, but how
their password prompt looks is **unconfirmed**, so the first build accepts
`tftp://` only. TFTP is unencrypted and unauthenticated; the form says so.
Without the option, Transfer passes only when the backup slot already holds the
target version (copied by hand).

**In a stack** a download to `image1` / `image2` is distributed to the members
(manual, `copy`). Whether an SCP push to `backup` is distributed too is
**unconfirmed**, so the per-unit check below decides.

**Image check.** No command that prints a hash of an image on the switch was
found. The M4250 / M4350 manual documents `image verify {image1 | image2}`
(Privileged EXEC): the switch calculates a digest of the image in that slot and
compares it with the digest from the digital signature extracted when the image
was downloaded. The M4300 manual does not list it. The `verify` keyword of
`copy` checks a signature during the download only when that feature is enabled
(`file verify`), and is not sent. The check is therefore:

- before the transfer, Plexus verifies the stored image's own checksum, as it
  does today;
- after it, `show bootvar` must show the target version in the backup slot on
  **every** unit. A missing or different version fails the device, and the
  active slot is unchanged;
- on M4250 and M4350, `image verify` on that slot must then report success. A
  failure or unrecognised output fails the device with what the switch printed.

Transfer runs both switch checks, also when the copy is skipped because the
backup slot already holds the target on every unit. Activate repeats them before
`boot system`, so an image left by an interrupted Transfer is not booted
unchecked.

The manual prints no output for `image verify`, so its success and failure
text and how long it takes are **unconfirmed**. So is whether an image pushed
over SCP, or downloaded with `file verify` off, has a signature to compare, and
whether the command checks stack members other than the management unit.

`skip_md5` has no effect on these switch checks. On M4300 a `warn` says the
image on the switch is checked by version only.

## Prestage

Read-only: `upgrade_has_discrete_prestage()` stays False, as there is no
"add" step. Prestage runs `show version`, `show bootvar`, `dir`,
`show switch` (M4300, M4350), the model and image match, the storage check and
the config backup that Prestage already takes. It changes nothing on the switch.

Selecting the boot image (`boot system`) is **not** part of Prestage or
Transfer. It belongs to Activate, so a power cut before the maintenance window
boots the release that was running.

## Activate and reload

In order, on the campaign's SSH session in privileged mode:

1. Gates again: model, `show bootvar` (target version in the backup slot on all
   units), `image verify` on that slot (M4250, M4350), stack health, not already
   running the target.
2. The snapshot before, with the config backup (the shared step).
3. `write memory confirm` (the driver's existing save command). This saves any
   unsaved running configuration, and the event log says so.
4. `boot system image1` or `boot system image2`, without a unit number, so it
   applies to every stack member.
5. `show bootvar`: the slot with the target must now be active on every unit.
   If not, stop before the reload and try to set the previous slot active again.
6. `update bootcode`, without a unit number. The release notes of all three
   families say to apply it, and the manual says it reads the boot code from
   the image that is active for the next boot, hence after `boot system`.
   It takes about three minutes; the switch must not be powered off. Its prompt
   and success text are **unconfirmed**: an error or unknown output stops the
   run before the reload and reports that the new image is already selected.
7. `reload`, answering its confirmation. The exact prompts, including any about
   unsaved changes, are **unconfirmed**.
8. Wait for the switch to go offline and answer SSH again, with the existing
   wait and timeout.

A restart of Plexus before the reload is safe to run again: every step starts
from what `show version` and `show bootvar` report. A target already active but
not running (interrupted between 4 and 7) continues from step 6, after
`image verify` on that slot (M4250, M4350).

A restart does not mark the device failed by itself:
`_repair_stale_running_campaign` only updates the campaign's status, and the
device's `activate_status` stays `running`. Nothing reloads it without a new
Activate.

### A re-run after the reload

The switch may already run the target while no comparison has passed: Plexus
restarted after the reload, the wait for SSH gave up, or the comparison failed.
Today's "already running target" branch of `_device_activate` holds such a
device only when `_target_uncommitted` is true, which reads an install state
these switches do not have, so it would be marked verified without any
comparison. The Verify phase does the same. For a platform without a commit:

- The test is: this device has a `before` snapshot and its `state_verdict` is
  not `passed`. Taking a new `before` snapshot clears the verdict.
- **Activate** and **Verify** then run the Verify section below: checks 1 to 3,
  a new `after` snapshot, the comparison against the stored `before` and the
  settle retries. `passed` marks the device verified. `failed`, or an after
  snapshot that cannot be read, fails it with the reasons. Activate takes no
  new `before` and sends no `boot system`, `update bootcode` or `reload`.
- Prestage, Transfer and **Check status** also skip a device that runs the
  target. They apply the same test and must not mark it verified; they leave
  it unverified with the message "Run Verify to compare the state".
- A device with no `before` snapshot (upgraded outside Plexus) is handled as
  today.

The driver returns False for ISSU. These switches have no in-service upgrade in
this design.

## Verify

After the reload:

1. `show version`: *Software Version* equals the target, all four parts.
2. `show bootvar`: the target is current and active on every unit.
3. `show switch` (stacks): every member seen before is `OK`, none is
   `Code Mismatch`, `Config Mismatch` or `Not Present`, and each detected code
   version is the target.
4. The snapshot after, compared with `UPGRADE_STATE_RULE` and the settle
   retries, as the state verification design says.

The **Verify** phase runs 1 to 3, and also 4 when a `before` snapshot has no
passed verdict ("A re-run after the reload"). **Check status** runs 1 to 3.
Neither changes anything on the switch.

## Commit or confirm

These switches have **no commit, confirm or auto-rollback timer**: once
`boot system` has selected an image, every later reload boots it.

Following the state verification design for platforms without a commit:

- `upgrade_commit_command()` returns an empty string and
  `upgrade_supports_commit_hold()` stays False.
- **Hold before commit is ignored.** A `warn` event says "This platform commits
  during the activate; there is nothing to hold". No Commit button is shown.
- The snapshot is still taken and judged. A failed comparison, or an after
  snapshot that cannot be read, fails the device (`verify_status` failed, with
  the reasons). The switch stays on the new release until an operator rolls it
  back by hand.
- The planned form help text says "IOS-XE install mode only". An operator who
  needs to look before the change sticks has no option on this platform, and
  the upgrade tool guide must say so.

## Rollback

The previous release stays in the other slot. Manual, per the manual and the
release notes:

1. `show bootvar` to name the slot holding the previous version.
2. `boot system image1` (or `image2`).
3. `update bootcode`, so the boot code matches the selected image. Whether a
   downgrade needs it is **unconfirmed**.
4. `reload`.

Plexus sends none of this automatically and has no Roll back button in the
first build. The failed device's message names the slot and the commands.

Warnings from the release notes, to show in the upgrade tool guide:

- Netgear does not recommend going from M4350 14.0.9.x to 14.0.6.x or earlier;
  restoring a backup made before the upgrade needs a downgrade to 14.0.6.x
  first.
- M4250 13.0.5.x and later no longer takes SNTP settings.
- The configuration saved by the newer release may not load fully on the older
  one. Keep the backup taken before Activate.

**Older targets.** Today nothing in `netcontrol/routes/upgrades.py` or the
Upgrades page compares version order for switches, and there is no option to
allow a downgrade: an older image would be copied and activated like any other.
(Only the UPS flow refuses one.) For these switches Prestage, Transfer and
Activate refuse a target whose four-part version is lower than the running one.
There is no override in the first build; going back is the manual rollback
above.

## Sign-in after the upgrade

A release can leave Plexus and the operator unable to sign in, and then the
after snapshot and Verify cannot run.

- **M4300, from 12.0.15.7 or earlier to 12.0.17.6 or later:** user, line and
  enable passwords stored as salted MD5 are not migrated, and neither are
  SNMPv3 MD5 and SHA passwords; they must be set by hand (release notes). AES
  passwords are migrated. Plexus does not try to tell the stored forms apart.
  Activate refuses a running version below 12.0.17.6 with a target of 12.0.17.6
  or above unless the campaign option `accept_password_reset` ("I have checked
  that sign-in passwords survive this upgrade") is set. The form says to have
  console access, and that SNMPv3 monitoring may stop until its passwords are
  set again.
- **M4350 and M4250:** a password that does not meet the policy must be
  replaced at first sign-in (M4350 14.0.6.9 and later, M4250 13.0.5.16 and
  later). Prestage and Activate log a `warn` when the upgrade crosses that
  version. This is not a refusal.

**When sign-in fails after the reload**, `_wait_for_reboot` today swallows every
error and only reports that the switch did not come back. For these switches it
keeps the last error. After three authentication failures in a row it stops, so
that retries do not lock the account, and fails the device with "The switch
answers SSH but refuses the sign-in. The new release may require a new password:
sign in on the console, set it, update the credential and run Verify." The
verdict stays empty, so that Verify compares the state.

## Stacks and HA pairs

**Stacks** (M4300, M4350; the manual says M4250 is non-stack):

- One campaign device per stack, at the stack's management address.
- A download is distributed to the members; `boot system` and
  `update bootcode` without a unit apply to all; `reload` resets the **whole
  stack**. There is no rolling upgrade: the form and the event log say the
  whole stack goes down.
- Stack firmware synchronization (`boot auto-copy-sw`, off by default on
  M4350) is left as configured. Plexus does not rely on it and does not send
  `copy image ... unit`.
- Gates before Activate: every member `OK` in `show switch`, and both slots
  read for every member.

**HA pairs.** There is no HA pair with a shared image. Two switches in MLAG
(the manual's `show vpc` commands) are two campaign devices: upgrade one,
let it verify, then the other. The first build does not detect MLAG, so the
guide tells the operator to put the two in separate Activate runs. Stacking the
same pair is not MLAG and reloads both at once.

**Campaign parallelism:** Plexus cannot tell which switch carries the path to
another. The same ordering advice as for other platforms applies.

## Snapshot commands

The parsers in `netcontrol/device_state.py` were written for other platforms,
so each new area below needs a Netgear parser and invented sample output. Table
layouts not printed in the manual are unconfirmed. Every command is added to
`NETGEAR.state` and must pass `allows`.

| Area | Command | Notes |
|---|---|---|
| `routes` | `show ip route` | Existing route collection; no summary command |
| `neighbors` | `show ip ospf neighbor` | OSPF only. A BGP summary command is unconfirmed, so BGP peers are not compared |
| `interfaces` | `show port all` | Existing parser; already on the allow list |
| `mac` | `show mac-addr-table` | Already in the state map |
| `arp` | `show arp` | Already in the state map |
| `stp` | `show spanning-tree active`; `show spanning-tree vlan <list>` under per-VLAN spanning tree | The VLAN list comes from the VLAN read. Root and port role/state |
| `trunks` | `show interfaces switchport trunk` | Add `show interfaces switchport` to the allow list |
| `port_channels` | `show port-channel brief` | Members and active ports per LAG |
| `modules` | none for fixed switches | M4300-96X is modular and has `show slot`; its columns are unconfirmed, so the area is `absent` in the first build |
| `stack` | `show switch` | M4300, M4350. `switch N` -> status. Which unit manages is noise. M4250: absent |
| `environment` | `show environment` | Power modules and fans per unit; temperatures and speeds are noise |
| `cdp_lldp` | `show isdp neighbors`, `show lldp remote-device all` | ISDP is stored as CDP, as today |
| `fhrp` | `show ip vrrp interface brief` (M4300, M4350); `show vrrp brief` (M4350 only, VRRPv3) | See "VRRP" below. M4250 has no VRRP. No HSRP. Add `show ip vrrp` and `show vrrp` to the allow list |
| `vlans` | `show vlan brief` | What the driver sends today; the current manuals do not list the `brief` form, so it is unconfirmed |
| `poe` | `show poe port info all` | Status `Delivering Power` -> anything else is a loss; `Searching` is settling; watts are noise |
| `err_disabled` | `show interfaces status err-disabled` | Interface and reason |

**VRRP.** `show ip vrrp interface brief` lists interface, VRID, virtual
address, mode and state (`Master`/`backup` in the M4300 manual,
`primary`/`backup` in the M4350 one). `show vrrp brief` lists the VRRPv3
groups of an M4350 (`Init`, `Backup`, `Master`). Both are in `NETGEAR.state`,
their items are kept apart (`vrrp` and `vrrp3` prefixes), and states compare
without regard to case. A group that is gone, disabled or in `Init`, or a
changed virtual address, is a loss; master to backup is a change.

A rejected command is skipped, and an area whose every command the switch
rejects is `absent` (not compared). The
judge's words for "good" and "lost" (`Operational`, `OK`, `Master`,
`Delivering Power`) are added per platform, not by loosening the IOS ones.

## Refusals

Each fails the device with a message before anything changes, unless noted.

| Refused when | Message says |
|---|---|
| Model is M4500, or an older line | This model is not supported by the upgrade tool |
| `netgear_smart` or `netgear_ap` | No command line (the driver's existing refusal) |
| The image name does not match the pattern, is over 31 characters, or its family does not fit the model | Which name or family was expected |
| `show bootvar` cannot be parsed, or the units disagree on the active slot | The boot images could not be read |
| The target version is lower than the running one | Both versions; the upgrade tool does not downgrade |
| M4300 from below 12.0.17.6 to it or above, without the password option (Activate) | Which passwords are lost and which option to set |
| A stack member is not `OK` | Which unit and its status |
| `dir` shows too little free space | Needed and free |
| M4300 copy needed and no `image_server_url` | Set the image server or copy the image by hand |
| The backup slot does not hold the target on every unit at Activate | Run Transfer |
| `image verify` does not report success (M4250, M4350; Transfer, or Activate before `boot system` or `update bootcode`) | Which slot, and what the switch printed |
| The before snapshot reads nothing | The state before Activate could not be read |
| After `boot system`, the target is not active (stops before `reload`) | What `show bootvar` reported |
| `update bootcode` errors (stops before `reload`) | The new image is selected; how to set the old one back |

Already running the target is not a refusal. With a `before` snapshot and no
passed verdict it is compared first ("A re-run after the reload"); it is never
marked verified without that.

**M4500.** Its CLI manual has no `copy` destination for a switch image and no
command that selects the next image, although `show bootvar` lists `active` and
`backup`. Release notes give a different image type per release and a staged
path (for example 7.0.3.21, then 7.0.4.12, then later). Supporting it needs a
separate design.

## Test plan

All fixtures are invented output, with invented names and `192.0.2.0/24`
addresses.

- `tests/test_netgear_drivers.py`: four-part version from each family's file
  name, three-part and wrong-family names rejected; `show bootvar` parser
  (standalone, stack, disagreeing units, unknown layout refused); `dir` with and
  without a free line; commit command empty, no ISSU, no commit hold; M4500
  refused.
- New `tests/test_upgrades_netgear.py` (fake connection): the command order of
  Prestage, Transfer and Activate; nothing but reads in Prestage; the SCP server
  turned off again after a failed push and after an interrupted run; TFTP copy
  with its prompt; backup slot already holding the target skips the copy; each
  refusal sends no `boot system` or `reload`; `image verify` after a copy and
  after a skipped copy, its failure and unrecognised output refused at Transfer
  and Activate, and never sent to an M4300; a failed `update bootcode` sends
  no `reload`; re-running Activate after an interruption between `boot system`
  and `reload`; Hold before commit ignored with the `warn`; a failed comparison
  fails the device; a stored campaign with `verify_upgrade: false` is verified.
- Also in `tests/test_upgrades_netgear.py`: a device on the target with a
  `before` snapshot and no verdict (Plexus restarted after the reload) is
  compared by Activate and by Verify, verified on a pass and failed on a failed
  or unreadable comparison; a failed verdict is judged again, not marked
  verified; Prestage, Transfer and Check status do not mark it verified; a
  lower target is refused; the M4300 password gate with and without the option;
  the M4350 / M4250 policy `warn`; repeated authentication failures stop the
  wait with the sign-in message, and a later Verify compares.
- `tests/test_device_state.py`: VRRP from both commands, with one rejected,
  and both state spellings.
- `tests/test_device_state.py`: each Netgear area parsed, noise ignored,
  settling and losses judged; every `NETGEAR.state` command passes `allows`.
- Frontend: the image server field's validation and the password option in
  the campaign form.
- Docs in the same change: `docs/netgear.md`, `docs/upgrade-tool-guide.md`,
  `docs/vendor-monitoring-coverage.md`, and the driver's module docstring.

**Before release, on real switches** (one M4250, one M4300 stack, one M4350):
record the output and prompts of `show bootvar`, `dir`, `image verify` (after
an SCP push with `file verify` off, and on a stack), `boot system`,
`update bootcode`, `reload`, the SCP push and each snapshot command; confirm a
pushed image reaches every stack member; and roll one back. Keep the captured
output out of the repository.
