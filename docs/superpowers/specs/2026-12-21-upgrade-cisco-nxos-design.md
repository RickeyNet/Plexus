# Upgrading Cisco NX-OS with the upgrade tool

Status: built, except the lab checks. The design calls were made by the assistant under
the "fewer questions, just build" rule and have not been reviewed by the owner.

Device types: `cisco_nxos`, `cisco_nxos_ssh`. It follows
`2026-12-21-upgrade-state-verification-design.md` (snapshot before Activate,
comparison after the reload, Hold before commit).

Text marked **Unconfirmed** was not found in a vendor page that could be read.
Check it on a lab switch before building on it.

## Sources

Cisco Nexus 9000 documentation, read for releases 10.6(x):

- NX-OS Software Upgrade and Downgrade Guide, Release 10.6(x), updated
  23 August 2026:
  <https://www.cisco.com/c/en/us/td/docs/dcn/nx-os/nexus9000/106x/upgrade/cisco-nexus-9000-series-nx-os-software-upgrade-and-downgrade-guide-106x.pdf>
- Troubleshooting Guide 10.6(x), "Troubleshooting Installations, Upgrades, and
  Reboots".
- FPGA/EPLD Upgrade Release Notes, 10.6(1):
  <https://www.cisco.com/c/en/us/td/docs/dcn/nx-os/nexus9000/106x/epld/nxos-n9k-epld-1061.html>
- "Install Upgrade on Nexus Switches in vPC with NX-OS":
  <https://www.cisco.com/c/en/us/support/docs/switches/nexus-9000-series-switches/221034-install-upgrade-on-nexus-switches-in-vpc.html>

The per-release Upgrade and ISSU Matrix and the release notes were not read:
**Unconfirmed** which source releases may go to which target. Plexus does not
encode upgrade paths; `show install all impact` on the switch decides.

## What exists today

`netcontrol/drivers/cisco_nxos.py` has `upgrade_activate_commands`
(`install all nxos <path>`, ISSU refused), an empty `upgrade_commit_command`,
no separate prestage step, `copy running-config startup-config` as the save
command, and the route table, MAC, VLAN, neighbor and serial reads. It has no
module, redundancy, environment or boot reads for upgrades.

The shared upgrade flow (`netcontrol/routes/upgrades.py`) was written for
IOS-XE. By reading the code, these stop it working on NX-OS, and the build must
fix each one:

| Today | On NX-OS |
|---|---|
| Activate sends `install all` and waits for the switch prompt | `install all` stops at `Do you want to continue with the installation (y/n)?  [n]`. Nothing answers it, so no upgrade starts |
| `_detect_model` keeps only dotted versions (`17.9.4a`) | `10.6(2)` is dropped, so the running version reads as unknown and verification cannot pass |
| `_extract_version` takes the first `N.N.N` in the file name | `nxos64-s1.10.5.3.bin` gives `1.10.5` |
| `dest_path` defaults to `flash:` | The filesystem is `bootflash:` |
| Checksum read with `verify /md5` | `show file bootflash:<file> md5sum` |
| Prestage sends `write memory` and `install remove inactive` | `copy running-config startup-config`; nothing is removed |
| The health check reads `show platform resources` and `show switch` | Neither is the NX-OS command |
| An uploaded image is stored with platform `iosxe` | `nxos` |

## Platforms and image names

In scope: Nexus 9000 switches in standalone NX-OS mode on releases 10.4 to
10.6, upgrading from older releases that the switch's own impact check accepts.
A switch in ACI mode is not NX-OS and is refused (how
it is told apart over SSH is **Unconfirmed**). Nexus 3000 and other Nexus
families are **Unconfirmed** (only the 9000 guide was read): Plexus warns and
relies on the impact check.

| Image prefix | Example | Platforms |
|---|---|---|
| `nxos64-cs` | `nxos64-cs.10.6.2.F.bin` | Most Nexus 9000 |
| `nxos64-msll` | `nxos64-msll.10.5.3.F.bin` | 9500 -R and -R2 modular |
| `nxos64-s1` | `nxos64-s1.10.5.3.bin` | 9800 and N9364E-SG2 |
| `nxos64-s1-dpu` | `nxos64-s1-dpu.10.6.2.F.bin` | N9324C-SE1U, N9348Y2C6D-SE1U smart switches |
| `nxos64-msx` | `nxos64-msx.10.6.2n.F.bin` | N9164E-NS4-O |
| `nxos` (older releases) | `nxos.9.3.16.bin`, `nxos.7.0.3.I7.9.bin` | Pre-64-bit naming. Release 10.6 ships 64-bit images only |

Loading an unsupported image on a 9800 can leave it stuck until a power cycle,
so Plexus refuses a prefix that does not fit a model it knows (9800 and
N9364E-SG2 need `nxos64-s1`; 9500 -R/-R2 need `nxos64-msll`). An SMU file or
an EPLD image (`n9000-epld...img`) is never accepted as the NX-OS image.

**Version from the file name.** A new driver method
`upgrade_image_version(filename)` reads the numbers after the prefix and writes
them as the switch does: `10.6.2.F` gives `10.6(2)`, `10.6.3s.F` gives
`10.6(3s)`, `9.3.16` gives `9.3(16)`, `7.0.3.I7.9` gives `7.0(3)I7(9)`. The
`F`/`M` train letter is not part of the version. A name it cannot read is
refused at upload for an `nxos` image. The image upload, `_extract_version`
callers and the image map all use this one method.

**Version from `show version`.** `parse_show_version` already reads
`NXOS: version 10.6(2)` (and the older `system: version`) and the model. The
exact 10.6 output lines are **Unconfirmed**. The NX-OS upgrade path uses that
value as it is, and compares with `version_tokens` for **equality**, not
substring or prefix: `10.6(3)` and `10.6(3s)` are different releases.

## Storage check

- `dir bootflash:` and the `N bytes free` line (the existing `_free_bytes`
  reads it). On a chassis with a standby supervisor, also
  `dir bootflash://sup-standby/`.
- Needed: image size times 1.1 on each (the existing figure for a platform
  that installs from the file). Cisco states no figure: **Unconfirmed**
  headroom. A figure that cannot be read refuses the transfer.
- Plexus deletes nothing. Cisco advises keeping at least one earlier image on
  the switch for recovery, so the message names the free and needed space and
  asks the operator to delete files.

## Transfer and image check

- Copy with netmiko's SCP transfer to `bootflash:` (the existing
  `_transfer_image`; netmiko has an NX-OS file transfer class). The switch
  needs `feature scp-server`, which is off by default. Plexus does not turn it
  on; it refuses with the command to run.
- The `compact` copy option is not used (deprecated, and only for some
  platforms).
- Check: `show file bootflash:<image> md5sum` against the server copy's MD5
  (already stored at upload). The reply is the bare hex digest. `sha256sum`
  and `sha512sum` also exist. The help text tells the operator to compare the
  uploaded image with the checksum Cisco publishes.
- On a dual-supervisor chassis, `install all` on the active supervisor copies
  the image to the standby (`Syncing image bootflash:/<image> to standby.` in
  the 10.6(x) guide's sample of a disruptive upgrade), so Plexus copies it to
  the active only. The standby still needs room: the space check covers it.

## Prestage

There is no add step. Prestage and Transfer together must leave the switch
ready, and both only read, apart from the copy and saving the configuration.

Prestage:

1. Health: `show module` (every module `ok`, `active` or `ha-standby`;
   the other status strings are **Unconfirmed**), `show system resources`, and
   on a dual-supervisor chassis `show system redundancy status`.
2. `show configuration session summary`: an open session is a failure (the
   supervisors cannot switch over with one). Output layout **Unconfirmed**.
3. Config backup through `store_device_config`, then
   `copy running-config startup-config`.

At the end of Transfer, once the checksum matches, two read-only pre-checks:

1. `show incompatibility-all nxos bootflash:<image>`: a clean reply is
   `No incompatible configurations` under each heading. Anything else is shown
   in full and fails the device. In Cisco's bug reports CSCvx02717 and
   CSCwh29075 (9.3 releases) the headings are `Checking incompatible
   configuration(s) for vdc '<name>':` and `Checking dynamic
   incompatibilities:`; both are also accepted without the colon. The layout on
   10.4 to 10.6 is **Unconfirmed**.
2. `show install all impact nxos bootflash:<image>`: compares and changes
   nothing. Plexus stores the whole output on the campaign device and reads the
   compatibility table (`Module bootable Impact Install-type Reason`): per
   module `disruptive` or `non-disruptive`, and the reason (for example
   `default upgrade is not hitless`, `Incompatible image for ISSU`). A module
   that is not bootable, no table, or `Pre-upgrade check failed` fails the
   device.

Both commands go through `send_command` with a long read timeout (their
duration is **Unconfirmed**; start with 1800 s).

## Activate and reload

Order, all on one session:

1. Gates, nothing changed yet: already on the target (see below), image and
   checksum, no install in progress (`show install all status`; how a running
   install reads is **Unconfirmed**), health as in Prestage, vPC rules (below),
   the impact check again.
2. Snapshot BEFORE and config backup.
3. `copy running-config startup-config` (failure stops here).
4. `install all nxos bootflash:<image>`; with the ISSU option,
   `install all nxos bootflash:<image> non-disruptive`.
5. Read until the compatibility table and the question
   `Do you want to continue with the installation (y/n)?` appear. Answer `y`
   only when the table matches what was asked: with ISSU every module is
   `non-disruptive`; otherwise any impact. Else answer `n` and fail with the
   reason. A new driver method `upgrade_activate_prompt(output)` returns the
   answer, so the route holds no NX-OS strings.
6. Read the progress until the session closes or a failure line appears
   (`Install has failed. Return code 0x...`; then
   `show install all failure-reason` is added to the device log). A closed
   session is the reload. A disruptive install ends with
   `Switch will be reloaded for disruptive upgrade` and
   `Finishing the upgrade, switch will reboot in 10 seconds.`
7. Wait for SSH, then Verify. If SSH answers on the old release while
   `show install all status` shows the install still running, keep waiting.

Never sent: `non-interruptive` (it skips all error and sanity checks),
`no-reload`, `serial`, `skip-bios-upgrade`, `skip-kernel-upgrade`, a bare
`install all`, or changing boot variables and reloading (it bypasses the
compatibility checks and BIOS upgrade).

**Disruptive upgrade** is the default: control and data plane stop while the
switch, and any attached FEX, reload.

**ISSU** (`upgrade_supports_issu()` becomes True) is for the platforms and
releases the impact check accepts. Extra checks before it: no `boot poap
enable`, `show feature | include onep` shows onePK off, no topology change
under way, `show spanning-tree issu-impact` clean, and both vPC peers in the
same boot mode (`show boot mode`). How the last three read is
**Unconfirmed**, so their output is shown to the operator and the impact table
decides. A downgrade is never ISSU. Cisco warns that a failure after an ISSU
is under way makes the switch reboot disruptively; the option's help text says
so. `min-disruptive` (N9364E-SG2 only) is not offered. Whether SSH drops
during ISSU is **Unconfirmed**: success is decided by the version and install
status, never by the switch having gone offline. The guide gives under 120 s of
control-plane downtime for standard ISSU on top-of-rack switches.

**Reload still needed after ISSU.** The 10.6(x) guide says, of `install all`
with `non-disruptive`: from 10.5(3)F the new BIOS and EPLD are programmed, but
a switch reload is required for them to take effect. So when an ISSU to
10.5(3)F or later is verified, the device is marked verified with a `warn`
event: "Reload still needed: the new BIOS and EPLD take effect only after the
switch is reloaded" (BIOS only when `skip-epld` was on). Plexus does not reload
the switch for it; the operator picks the time. The ISSU option's help text
says this before the campaign starts. Verify takes it from the campaign's
stored ISSU option and target, so a Plexus restart does not lose it. An
**Upgrade EPLD** step that sends nothing does not withdraw the warning; how
its preview and `show version module <slot> epld` read between the ISSU and
the reload is **Unconfirmed**.

**EPLD images.** From 10.5(3)F the EPLD image is inside the NX-OS image.

- From 10.5(3)F onward, `install all` upgrades NX-OS and EPLD together,
  except in the two cases below.
  Plexus never adds `epld <file>` to `install all`, and `skip-epld` is a
  campaign option (off by default).
- Coming from before 10.5(3)F, NX-OS is upgraded first and EPLD afterwards
  with `install epld`.
- On switches affected by the secure boot vulnerability, `install all` may
  leave the IO FPGA alone; `install epld` is needed.
- Releases through 10.5(2)F have separate EPLD images.

A separate step, **Upgrade EPLD** (off by default, run after NX-OS is
verified). The file it installs from is the NX-OS image itself from 10.5(3)F,
and a separate EPLD image picked per model for releases through 10.5(2)F.

1. Preview: `show install all impact epld bootflash:<file>`. Nothing with
   `Upg-Required` `Yes` means the step is done and nothing is sent.
2. Run: `install epld bootflash:<file> module all`. The switch prints a
   compatibility table (`Module Type Upgradable Impact Reason`) and the version
   table, warns `The switch will be reloaded at the end of the upgrade.` and
   asks `Do you want to continue (y/n) ? [n]` (the 10.6(1) notes' example).
3. A new driver method `upgrade_epld_prompt(output)` answers `y` once, only
   when every module needing an upgrade is `Upgradable` `Yes`; otherwise `n`,
   and the step fails with the table. No question within the read timeout is a
   failure, not a wait.
4. Read until the session closes (`Reload in 10 seconds`), wait for SSH, then
   check `show version module <slot> epld`. A module result other than
   `Success` fails the step.

As built: the step copies its file when it is not on the switch (Transfer
copies only the NX-OS image), a two-supervisor chassis is refused before the
preview, and a session that closes before the result table is judged by the
versions alone. The EPLD images are the campaign option `epld_image_map`.

The `golden` form is never sent. A modular chassis with two supervisors needs
a standby-first order with a switchover and is refused for EPLD. The step
reloads the switch, so on a vPC pair it also follows "EPLD on a vPC pair"
below.

## Verify

1. `show version`: the release equals the target.
2. `show install all status` reports success (`Install has been successful.`;
   what it shows after a disruptive reload is **Unconfirmed**, so only an
   explicit failure line fails the device).
3. `show module`: every module that was healthy before is healthy again and,
   where its `Sw` column shows a release, that release equals the target; on a
   chassis with the standby in `ha-standby`. Wait and retry within the
   existing `chassis_health_wait`.
4. Dual supervisor: `show system redundancy status`, active with a standby in
   HA standby.
5. vPC: `show vpc`: `peer adjacency formed ok`, `peer is alive`, configuration
   consistency `success`, peer-link and the vPCs that were up before are up.
   While the two peers run different releases this does not fail the device:
   see "Between the two peers" below.
6. State comparison against the BEFORE snapshot, with the settle wait.
7. `show version module <slot> epld` when an EPLD step ran.

The existing post-reload messages name `install commit` and `install abort`;
the driver supplies the wording so NX-OS messages name neither.

A restart between Activate and Verify: re-running Activate finds the target
version. If a BEFORE snapshot exists with no verdict, it takes the AFTER
snapshot and compares before marking the device verified, instead of skipping.
A switch found on the target with no BEFORE snapshot is marked "on target, not
compared".

## Commit or confirm

NX-OS has no commit: `install all` sets the boot variables and reloads. So:

- `upgrade_commit_command()` stays empty and `upgrade_supports_commit_hold()`
  False. No Commit button, no timer, no automatic rollback.
- **Hold before commit is ignored**, with the `warn` event "This platform
  commits during the activate; there is nothing to hold". The campaign form
  says the option is for IOS-XE only.
- The snapshot comparison still runs. A failed or unreadable comparison fails
  the device with the reasons; the operator decides whether to roll back.
- For a vPC pair, the operator gets a pause between the peers when the pair is
  not healthy there (see "Between the two peers"), and a failed first peer
  stops the second.
- `no-reload` is not used as a stand-in for a hold: saving configuration in
  that state can corrupt the startup configuration.

## Rollback

- **During the install.** A service that refuses before the upgrade starts
  aborts it (`show install all failure-reason`) and the switch stays on the old
  release. A failure after it is under way makes the switch reboot
  disruptively; changes cannot be rolled back. Either way Plexus reads the
  version and reports what is running.
- **After the upgrade** there is no abort. Going back is a downgrade, which is
  always disruptive (ISSU downgrade is not supported): put the old image on
  `bootflash:`, `show incompatibility-all nxos bootflash:<old>`, disable what
  it lists, `show install all impact nxos bootflash:<old>`,
  `copy running-config startup-config`, `install all nxos bootflash:<old>`.
  In Plexus this is a new campaign with the old image; it is the same flow.
- Downgrading from 10.5(1)F, (2)F or (3)F to 10.4(6)F or later 10.4 is not
  supported (go to 10.5(4)M or later first), and Plexus refuses it. Likewise
  10.4(6)F to 10.5(1)F-(3)F. For 10.4(6)M or (7)M to 10.6, Cisco recommends
  going by 10.5(4)M to avoid a known defect, so Plexus refuses the direct jump.
- EPLD does not have to be downgraded with NX-OS.
- A switch at the `loader>` prompt needs the console; Plexus only reports that
  it did not come back.
- A configuration backup is taken before every change; Plexus does not restore
  it by itself.

## Stacks and HA pairs

**Stacks.** NX-OS has no switch stacks. FEX units reload with their parent in a
disruptive upgrade; the snapshot's interface and module reads cover them.

**Dual supervisors.** One `install all` on the active supervisor. Before it:
the standby is in `ha-standby`, both bootflashes have room, no configuration
session is open. The order in which the supervisors reload and switch over is
**Unconfirmed**; Verify waits for both, and the longer redundant-chassis
timeouts apply. Cisco asks for console access to both supervisors, and the
campaign help says so. The `allow_degraded_chassis` option applies as for
IOS-XE, never with ISSU.

**vPC pairs.** The peers are separate devices and are upgraded one at a time.

- Detect: `show vpc role` and `show vpc brief`. Two devices are peers when they
  report the same vPC domain ID and vPC system MAC (that field's exact name is
  **Unconfirmed**).
- Plexus never runs Activate on both peers at once, whatever the campaign's
  `parallel` setting, across campaigns and across Plexus processes on one
  database (a database lock). The second peer waits.
- Order: the primary (or operational primary) first, then the secondary, as
  Cisco's vPC article does. A campaign holding only one peer is allowed.
- Before the first peer is touched, Plexus takes the BEFORE snapshot of every
  peer in the campaign. That is the healthy pair, and both final comparisons
  use it.
- The second peer is blocked only when the first failed its own checks (below):
  it fails with "Its vPC peer <name> did not upgrade cleanly" and is not
  touched.
- A device whose role cannot be read while `feature vpc` is on is refused.
- After a Plexus restart the wait is rebuilt from stored results, not memory:
  each device stores its vPC domain key, verdict and pair-check state.
- A stored result counts only while the switch runs that release. When Activate
  or Verify reads another one, its results for the release it left are dropped,
  in every campaign, and its peer's are kept as "recheck": alone, the switch is
  refused until Verify has read the peer. So is it when the inventory shows
  another release for a verified peer. Verify fails the pair only for a switch
  whose install was sent.

**Between the two peers.** While the releases differ, the keep-alive, the
peer-link or both may not be up, and Cisco's vPC article calls this expected:
it goes on to the second switch once `show module` on the first is active.
Losses on the peer-link and the vPCs can also show in the interface, trunk,
port-channel, spanning tree, neighbor and HSRP/VRRP areas. So:

- The first peer's own checks are those that do not depend on its peer:
  version, install status, modules, supervisor redundancy and environment. A
  failure there fails it.
- Its other areas, including the `show vpc` lines, are compared after the
  settle wait and reported, but do not fail it. It is marked "upgraded, pair
  check pending".
- If `show vpc` is healthy on both peers and the comparison passes, the second
  peer starts by itself.
- Otherwise the second peer waits ("Waiting for confirmation"). The campaign
  viewer lists the differences and warns that hosts may lose connectivity when
  this switch reloads if the first peer is not forwarding for them. **Upgrade
  second peer** continues; **Cancel** leaves the pair on mixed releases. The
  confirmation has the permission checks of Commit (the campaign's creator or
  an admin) and is audited. It skips only this wait, not the second peer's
  other gates.
- After the second peer is on the target, the full comparison runs for **both**
  peers, with `show vpc` healthy required, against the snapshots taken before
  either was touched. Losses then fail the peer that shows them; a passing one
  is verified.
- A campaign holding only one peer leaves it "pair check pending". **Verify**,
  run once the other peer is on the target, does the full comparison.

- Unsupported: pairs that need both peers upgraded together (very old -R series
  releases) are refused by the release check.

**EPLD on a vPC pair.** **Upgrade EPLD** reloads the switch too, so it also runs
on one peer at a time.

- Plexus never runs it on both peers at once, or on one peer while the other is
  in Activate, whatever the campaign's `parallel` setting and across campaigns.
  Order as for Activate: primary first.
- Before `install epld` is sent to either peer, `show vpc` is healthy on that
  switch, and on its peer when the campaign holds it.
- The second peer starts only when the first passed its `show version module`
  check and `show vpc` is healthy on both, with the vPCs up that were up before
  the first reloaded. Until then it waits. No confirmation skips this wait: the
  releases match here, so the pair is expected to come back healthy.
- A first peer that failed the step blocks the second, which is not touched.
- The second waits in the step for up to 30 minutes (`EPLD_PAIR_WAIT`), then
  is left `held` until the step is run again. A pair that is unhealthy before
  the first is touched leaves the first `held` at once.
- Each device stores its EPLD result and the vPCs that were up, so the wait
  survives a Plexus restart. A rerun that finds nothing to upgrade does not
  count as passed until the `show version module` check passes.

## Snapshot commands

`ShowCommands.state` of `CISCO_NXOS` gains these. The first five exist today.
Every command must pass `allows`; `show system redundancy` and
`show power inline` are added to the NX-OS allow list. A command the switch
rejects (feature off, no PoE, fixed switch) leaves the area `absent` and not
compared. Each area needs an NX-OS parser; the output layouts are
**Unconfirmed** until captured in a lab, and test fixtures are invented.

| Area | Commands | Item -> text | A loss |
|---|---|---|---|
| `routes` | `show ip route summary`, `show ip route` (existing) | as today | as today |
| `neighbors` | the existing OSPF, BGP, IS-IS and EIGRP reads | as today | as today |
| `interfaces` | `show interface status` | as today | as today |
| `mac` | `show mac address-table` | counts | not judged |
| `arp` | `show ip arp vrf all` | counts | not judged |
| `stp` | `show spanning-tree root`, `show spanning-tree` | VLAN root; VLAN and port -> role and state | root changed, forwarding port lost |
| `trunks` | `show interface trunk` | port -> status, native VLAN, forwarding VLANs | trunk or VLAN lost |
| `port_channels` | `show port-channel summary` | `Po1` -> flags and members | channel down, member unbundled |
| `modules` | `show module` | `slot 1` -> model, status | module not healthy or gone |
| `stack` | `show system redundancy status`, `show vpc brief` | `redundancy` -> mode and standby state; `vpc peer`, `vpc 50` -> status | standby lost, adjacency or a vPC down |
| `environment` | `show environment` | supply, fan -> status | was ok, is not |
| `cdp_lldp` | `show cdp neighbors`, `show lldp neighbors` | port -> neighbor and port | neighbor gone or moved |
| `fhrp` | `show hsrp brief`, `show vrrp` | group -> state, virtual IP | group gone or not forwarding, address changed |
| `vlans` | `show vlan brief` | VLAN -> name, status | active VLAN no longer active |
| `poe` | `show power inline` (PoE models) | port -> state, class | powered port off or faulty |
| `err_disabled` | `show interface status err-disabled` | port -> reason | newly err-disabled |

`UPGRADE_STATE_RULE` applies unchanged, except that a first vPC peer's
comparison is deferred as described under "Between the two peers". During a vPC upgrade, FHRP roles move
to the peer; a move from active to standby is a change, not a loss.

## Refusals

Each is checked before anything that reloads, with the reason on the device.

| Condition | When |
|---|---|
| The switch is in ACI mode | Prestage, Activate |
| File name not an NX-OS image, or the prefix does not fit the model | Upload, Transfer |
| Unsupported release jump listed under Rollback | Transfer, Activate |
| Not enough bootflash space, or it cannot be read (either supervisor) | Transfer |
| `feature scp-server` off and the image is not already there | Transfer |
| Image missing or checksum differs | Transfer, Activate (`skip_md5` skips only the compare) |
| Incompatible configuration, or the impact check fails | Transfer, Activate |
| ISSU asked and any module is disruptive, onePK or POAP boot is on, or it is a downgrade | Activate |
| An install is already running, or a configuration session is open | Prestage, Activate |
| A module not healthy, or the standby not in `ha-standby` | Prestage, Activate |
| The vPC peer is being upgraded, or failed its own checks | Activate (waits for the first, fails for the second) |
| The vPC pair is not healthy after the first peer, and nobody confirmed | Activate of the second peer (waits) |
| vPC is on and the role cannot be read | Activate, EPLD |
| The vPC peer is in Activate or EPLD, or failed its EPLD step | EPLD (waits for the first, fails for the second) |
| `show vpc` is not healthy before an EPLD reload | EPLD (waits) |
| The BEFORE snapshot reads nothing | Activate |
| EPLD step on a dual-supervisor chassis, or a module needing it is not `Upgradable` | EPLD |

## Test plan

Local runs cover only these files; the full suite is CI's. All switch output is
invented, with names such as `lab-nx-01` and `192.0.2.0/24` addresses.

- `tests/test_upgrades_cisco_nxos.py` (fake connection):
  - version from each file name form, `10.6(3)` not equal to `10.6(3s)`, and
    a running `10.6(2)` recognised;
  - `bootflash:` default, checksum command, standby space, scp-server refusal;
  - impact table parsing: disruptive, non-disruptive, not bootable, failure;
  - the install question: `y` sent once; `n` when ISSU was asked and the table
    says disruptive; no `non-interruptive`; no prompt means failure, not a wait;
  - a failure line adds the failure reason; a dropped session goes to Verify;
  - hold option ignored with the `warn`; a failed comparison fails the device;
  - restart after the reload: compares instead of skipping;
  - ISSU to 10.5(3)F or later warns that a reload is still needed, also after a
    restart; `skip-epld` names BIOS only; no such warning after a disruptive
    upgrade or for an older target;
  - EPLD: nothing sent when nothing needs it; `y` sent once to the `[n]`
    question; `n` for a module not upgradable; no question means failure;
  - peer-link and keep-alive down after the first peer: it is not failed, the
    second waits, confirming (creator or admin only) upgrades it, and the wait
    survives a restart;
  - a pair healthy after the first peer goes on by itself; both peers get the
    full comparison against the snapshots from before the first, and a vPC
    still down then fails it;
  - vPC: peers never run together, primary first, a failed first peer blocks
    the second, the rule survives a restart;
  - EPLD on a vPC pair: peers never run together, nor while the other is in
    Activate, across campaigns too; primary first; nothing sent while `show vpc`
    is unhealthy; the second waits for the first's module check and a healthy
    pair, with no confirm to skip it; a failed first peer blocks the second; the
    wait survives a restart.
- `tests/test_device_state.py`: each NX-OS parser; every `CISCO_NXOS.state`
  command passes `allows`; a rejected command gives `absent`; stored
  five-area states still compare.
- `tests/test_upgrades_activate_commit.py`: the IOS-XE flow is unchanged.
- Existing campaigns and images: an `nxos` image stored earlier with platform
  `iosxe` or an empty version has its version read from the file name.
- On a lab switch before release, to settle every **Unconfirmed** item: a
  disruptive upgrade, an ISSU, a vPC pair, a downgrade, and the EPLD prompt.
