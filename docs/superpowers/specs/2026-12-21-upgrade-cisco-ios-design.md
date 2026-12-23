# Upgrading classic Cisco IOS devices (`cisco_ios`)

Status: the driver methods are built (`netcontrol/drivers/cisco_ios.py`,
`tests/test_upgrade_driver_cisco_ios.py`), and every phase of a campaign uses them
(`tests/test_upgrades_cisco_ios.py`). Not tried on lab hardware yet: every
**unconfirmed** item below is still open. The design calls were made by the assistant under the
"fewer questions, just build" rule and have not been reviewed by the owner.
The snapshot, comparison and Hold before commit rules are those of
[upgrade state verification](2026-12-21-upgrade-state-verification-design.md).

## Scope and sources

Classic IOS in **bundle mode**: one `.bin` (or, on switches, a `.tar`) on flash,
chosen by `boot system`. There is no `install` workflow and no commit.

A device inventoried as `cisco_ios` whose `show version` reports IOS XE keeps
going to the `cisco_xe` driver (`_upgrade_device_type`). Nothing below applies
to it. The reverse holds too: an address typed into a campaign, or a host
inventoried as `cisco_xe`, that reports classic IOS gets the `cisco_ios` driver.

Vendor pages used (read 2026-12-21):

| Key | Page |
|---|---|
| RN | [Catalyst 2960-X and 2960-XR release notes, 15.2(7)Ex](https://www.cisco.com/c/dam/en/us/td/docs/switches/lan/catalyst2960x/software/15-2_7_e/release_notes/Release_notes_2960x_2960xr_1527E.pdf) |
| SYS | [2960-X 15.2(7)E command reference, system management](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst2960x/software/15-2_7_e/command_reference/b_1527_2960x_cr/system_management_commands.html) |
| ENV | [2960-X 15.2(7)E command reference, interface and hardware](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst2960x/software/15-2_7_e/command_reference/b_1527_2960x_cr/interface_and_hardware_commands.html) |
| STK | [2960-X 15.2(6)E, Managing Switch Stacks](https://www.cisco.com/c/en/us/td/docs/switches/lan/catalyst2960x/software/15_2_6_e/configuration_guide/b_1526e_consolidated_2960x_cg/m_stck_cg.html) |
| RTR | [Upgrade Access Routers Software](https://www.cisco.com/c/en/us/support/docs/routers/3800-series-integrated-services-routers/49044-sw-upgrade-proc-ram.html) (an older document) |
| BOOT | [Configuration Fundamentals command reference, A through B](https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/fundamentals/command/cf_command_ref/A_through_B.html) |
| RLD | [Configuration Fundamentals command reference, R through setup](https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/fundamentals/command/cf_command_ref/R_through_setup.html) |

**Unconfirmed** below means no vendor page that states the step could be read.
Confirm it on a lab device before the code relies on it. Not read at all: the
2960-X `copy`, `dir`, `verify` and `reload` command pages, any ISR 15.9M upgrade
guide, and any classic dual-supervisor procedure.

## Platforms and image names

| Platform | Release line read | Image forms | Method |
|---|---|---|---|
| Catalyst 2960-X, 2960-XR, standalone | 15.2(7)E (RN) | `c2960x-universalk9-mz.152-7E.bin`, `c2960x-universalk9-tar.152-7E.tar`, `c2960xr-` likewise | `.bin` with `boot system`, or `.tar` with `archive download-sw` |
| The same, stacked | 15.2(7)E | `.tar` only | `archive download-sw` (SYS) |
| Classic IOS routers (ISR G2 and similar) | 15.9(3)M | `<platform>-universalk9-mz.SPA.159-3.M<n>.bin` | `.bin` with `boot system` |

Other classic switches (3560-CX, 2960-L and so on) follow the switch rows only
after their own release notes are checked: **unconfirmed**.

**Version from the file name.** `_extract_version` and `_detect_model` know only
`x.y.z` releases, so classic names and releases have their own parser
(`parse_ios_image_name` in `netcontrol/drivers/cisco_ios.py`):

- Match `.<major><minor>-<maintenance>[.]<train>` just before `.bin` or `.tar`:
  `\.(\d{2})(\d)-(\d+[a-z]?)\.?([A-Z]+\d*[a-z]?)\.(?:bin|tar)$`.
- `152-7.E8` gives `15.2(7)E8`, `152-7E` gives `15.2(7)E`, `159-3.M3` gives
  `15.9(3)M3`.
- The digit mapping is read from matching Cisco file names and release titles
  (RN). No page stating the naming rule was read: **unconfirmed**.

**Version from `show version`.** The `Version` field of the `Cisco IOS Software`
line (already read by `show_version.py`), and the file on the
`System image file is` line (RTR). Releases are compared for **equality** after
parsing, never by substring: `15.2(7)E` is a prefix of `15.2(7)E8` and is not the
same release.

A classic image is stored with the parsed version and, like an IOS XE one, with
platform `iosxe`. A platform of its own would not help: whether a `cisco_ios`
entry or a typed address runs classic IOS is only known once it answers, so the
image list must offer both, and the refusals below stop a wrong pairing. An
image uploaded before this change keeps its row, and its version is parsed from
the name when it is read.

## Storage check

- `dir flash: | include bytes` (routers may use `flash0:`; the campaign's
  `dest_path`). RTR uses `show file system` and `dir <filesystem>`.
- A `.bin` needs its own size plus 10 percent. The old image is **never**
  deleted or overwritten: it is the rollback.
- A `.tar` needs the archive plus its extracted files, on top of the old image:
  require 2.2 times the file size on `flash:`. The factor is Plexus's own margin,
  not a Cisco figure.
- On a stack, every member's `flash<n>:` needs room for the extracted files.
  SYS warns that `/leave-old-sw` fails when flash is too small.
- Unreadable free space **refuses** a classic transfer (on IOS XE it proceeds): a
  full flash invites someone to delete the only good image.
- DRAM: RTR says flash and DRAM must both fit the new image. No figures for the
  current releases were read, so Plexus shows a reminder and does not check DRAM.

## Transfer and image check

A `.bin` for a stack, a `.tar` for a router and an unhealthy stack are refused
before the copy, with the messages under Refusals.

1. SCP the file to `dest_path` (the existing `_transfer_image`). The device
   needs its SCP server on; the command for that is **unconfirmed**, so Plexus
   does not configure it and reports the transfer error.
2. `verify /md5 <dest_path><file>` and compare with the server's MD5 (existing
   `_verify_md5_on_switch`). `verify /md5` hashes an image in storage
   ([image verification](https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/sec_usr_cfg/configuration/15-mt/sec-usr-cfg-15-mt-book/sec-image-verifctn.html));
   its exact output on 2960-X is **unconfirmed**. No hash in the reply counts as
   a failed check.
3. The server's MD5 proves only that the copy is intact. The upload form reminds
   the operator to compare it with the hash on Cisco's download page.

A file already on flash with a matching MD5 is not copied again. A partial or
mismatched file of the target's name is overwritten, unless it is the running
image or the running image could not be read. No other file is touched.

With `skip_md5` the file size is compared with the server's copy instead. A session
lost during the check fails the transfer; it is not read as a mismatch. Check
status compares the file the same way, and a lost session leaves its checkmark.

## Prestage

Nothing here changes what the next reload boots.

- Health check. Its memory read is `show platform resources`, which classic IOS
  is not expected to know; the CPU and stack reads stay.
- Read `show version` (model, release, running image file, configuration
  register on routers), the boot variable (`show boot` on switches, SYS;
  `show bootvar` on routers, BOOT, read only as a search excerpt) and
  `show switch`.
- Back up the configuration, then `write memory` (RTR).
- No clean-up of old images.

Extraction of a `.tar` is **not** part of Prestage: `archive download-sw` also
points the boot variable at the new image unless told not to (SYS), and the
extracted directory's name would then have to be guessed for a later
`boot system`.

## Activate and reload

Gates, all before any change: the image is on flash with a matching MD5; the
refusals below; the "before" snapshot and configuration backup of the state
verification design. Then record the **previous boot**: the running image file
and the boot variable as read, in new columns `upgrade_devices.previous_image`
and `previous_boot` (`TEXT NOT NULL DEFAULT ''`), written **before** the first
change so a restart cannot lose them.

**Router, `.bin`** (BOOT, RTR):

```
configure terminal
 no boot system
 boot system flash:<new>.bin
 boot system flash:<previous>.bin
 end
write memory
```

The router tries `boot system` lines in the order entered (BOOT), so the second
line boots the old image if the new one cannot be loaded. It does not help when
the new release boots and misbehaves. The configuration register must be
`0x2102` or `0x102` (RTR).

**Standalone switch, `.bin`:** `boot system flash:<new>.bin` (SYS), then
`write memory`. A fallback list in one variable is **unconfirmed** and not used.

**Switch or stack, `.tar`:** `archive download-sw /leave-old-sw flash:<file>.tar`
(SYS lists `flash:` as a source and the option). It extracts the image, on a
stack for the members, and sets the boot variable. Not used: `/overwrite` (removes
the rollback), `/reload` (the boot variable must be read back first; SYS also
says it skips the reload when the configuration is unsaved) and
`/no-version-check`. Then `write memory`. The command's success and failure text
is **unconfirmed**, so success is judged by reading the boot variable back.

**Read back before reloading.** The boot variable on every member must name the
new image, and that file must exist. Otherwise restore `previous_boot`, save and
fail the device without reloading.

**Reload:** `reload` (RLD). `reload /verify` is documented for IOS (RLD) but
**unconfirmed** on 2960-X, so the MD5 check above stands in. The prompt texts are
**unconfirmed**: Plexus confirms only a prompt it recognises as the reload
confirmation, and never answers "save?" blind (it has just saved). Then wait
offline and wait for SSH with the existing `verify_wait` options. No Cisco reboot
duration was read; a release can also upgrade microcode (**unconfirmed**), so a
timeout says "still not reachable", not "failed to boot".

**Interrupted runs.** On the next Activate, Plexus reads the switch before acting:

| Found | Action |
|---|---|
| Running the target | Compare against the stored "before" if there is one; never reload again |
| Running the old release, boot variable names the new image | Keep the stored previous boot and "before" snapshot, repeat the gates, `write memory` again (the interruption may have come before the save), read the boot variable back as above, reload |
| Running the old release, boot variable as recorded in `previous_boot` (restored, or never changed), or naming only `previous_image` (rolled back by hand) | Keep the stored previous boot, start again with all the gates |
| Running the old release, any other boot variable, or its file is missing | Restore `previous_boot`, save, fail with "run Activate again" |

The stored previous boot is not overwritten by a later attempt while the device
still runs the release it names.

## Verify

After SSH returns:

1. `show version`: release equals the parsed target, and `System image file is`
   names the new image (RTR).
2. Boot variable still names it.
3. Every stack member that was `Ready` is `Ready` (`show switch`, STK). Wait with
   the existing post-reload retries.
4. The "after" snapshot, compared and judged with `UPGRADE_STATE_RULE`, with the
   settle retries.

Back on the old release means **failed**: "The switch booted the previous
release", with the boot variable as read. The Verify and Check status actions
stay read-only.

## Commit, or verify and finish

Classic IOS has nothing to commit: after `write memory` and the reload, the new
release is permanent. So, as the state verification design says for platforms
that commit by themselves:

- `upgrade_commit_command()` returns `""` and `upgrade_supports_commit_hold()`
  returns False.
- **Hold before commit** is ignored. A `warn` event says "This platform commits
  during the activate; there is nothing to hold". No Commit button and no
  `awaiting_commit` state.
- A passed comparison marks the device verified.
- A failed or unreadable comparison marks it failed (`verify_status`), with the
  reasons and the rollback steps. It is never reported as verified.

A campaign saved with "Verify upgrade after reboot" off is verified all the same
and, having no commit to hold, finishes by the comparison.

The campaign form shows the option as "IOS-XE install mode only". A hold that
could not undo anything on its own would suggest a safety net that is not there.

## Rollback

Plexus does not roll back by itself and has no Roll back button in this slice. A
failed device's log gives these steps with the recorded values filled in:

1. Check that the previous image is still on flash (`dir`).
2. Router: `no boot system`, `boot system flash:<previous>.bin` (BOOT). Switch:
   `boot system <previous path>` (SYS).
3. Stack: `boot system <previous path> switch all`. SYS gives this argument
   order; confirm it with `?` on the device, **unconfirmed**.
4. `write memory`, then check `show boot` / `show bootvar` for every member.
5. `reload`, then check `show version` and compare with the "before" snapshot.

If the device does not boot at all, RTR's route is booting the kept image from
ROMmon at the console. Plexus cannot do that.

RN limits both directions on the 2960-X and 2960-XR: "You can upgrade to a fixed
release only from version 15.2(3)E3 and later. After upgrading to a fixed
release, downgrading to versions earlier than 15.2(3)E3 is no longer supported."
Type 6 TACACS keys must also be removed before going below 15.2(7)E3.

**Which releases are "fixed".** RN does not define it, and no page that does was
read: **unconfirmed**. Until it is confirmed, Plexus treats every release later
than 15.2(3)E3 as fixed. Releases are ordered by major, minor, maintenance and
then rebuild number, so 15.0(2)EX and 15.2(3)E are earlier than 15.2(3)E3. The
ordering across train letters is also **unconfirmed**.

**Effect on rollback.** The two refusals below keep the steps above inside this
rule: a device can move past 15.2(3)E3 only from 15.2(3)E3 or later, so its
previous image is one RN still allows. An older device first upgrades to
15.2(3)E3 itself, in a separate run; going back from that step to the old image
is not covered by the rule. Whether every older release can go straight to
15.2(3)E3, and whether that image is still offered, is **unconfirmed**.

## Stacks and HA pairs

- A stack is one device in a campaign and all members reload together. The
  confirmation dialog and the device log say how many. The dialog uses
  `upgrade_devices.stack_members`, stored each time a step reads the device; 0
  means not read yet, and the dialog says so.
- `.tar` with `archive download-sw` only. A `.bin` on a stack is refused: copying
  it to each member and `boot system switch all` is **unconfirmed**.
- Before Activate every member is `Ready`. A member in `VERSION_MISMATCH` (STK)
  refuses. Auto-upgrade (`boot auto-copy-sw`, on by default, STK) is not relied
  on to fix a member.
- After the reload another member may be the active switch (STK); that is not a
  loss. A missing or not `Ready` member is.
- HSRP or VRRP pairs are two devices. Activate them in separate runs and check
  the first before the second; the `fhrp` area shows the groups. Plexus only
  warns when two campaign devices share a virtual IP in their snapshots. No
  vendor procedure for this was read: **unconfirmed**.
- Chassis with two supervisors on classic IOS (4500, 6500) are refused. ISSU is
  refused: `upgrade_supports_issu()` stays False.

## Snapshot commands

The maps already in `netcontrol/drivers/show_commands.py` (`_IOS_STATE`,
`CISCO_IOS`); the output forms were not re-read against vendor pages. A command
the platform rejects leaves the area out (`absent`), as routers do with the
switch areas.

| Area | Command(s) |
|---|---|
| `routes` | `show ip route summary`, `show ip route` (the driver's `route_table_commands`) |
| `neighbors` | `show bgp all summary`, `show ip ospf neighbor`, `show isis neighbors`, `show ip eigrp neighbors` |
| `interfaces` | `show interfaces description` |
| `mac`, `arp` | `show mac address-table`, `show ip arp` |
| `stp` | `show spanning-tree root`, `show spanning-tree` |
| `trunks`, `port_channels` | `show interfaces trunk`, `show etherchannel summary` |
| `stack` | `show switch`, `show redundancy` |
| `environment` | `show environment all` on switches (ENV: `show env` needs a keyword), then the bare `show environment` for a router that rejects it, **unconfirmed** |
| `cdp_lldp` | `show cdp neighbors`, `show lldp neighbors` |
| `fhrp` | `show standby brief`, `show vrrp brief` |
| `vlans`, `poe`, `err_disabled` | `show vlan brief`, `show power inline`, `show interfaces status err-disabled` |
| `modules` | None. Not filled on classic IOS |

`show environment all` output for 2960-X was not readable, so the existing
`_environment` parser must be checked against it: **unconfirmed**. An
environment area that cannot be parsed is "not read", never "all healthy".

## Refusals

Each stops the device before any change. None is lifted by a campaign option
unless stated.

| Condition | Message |
|---|---|
| Image is for another platform or is IOS XE, or the model has no image map match | "Image does not match this model" |
| Release cannot be parsed from the file name | "The release could not be read from the image name" |
| Already on the target (exact match) | Not a refusal: verified, no reload |
| `.bin` on a stack, or `.tar` on a router | "Use the .tar image for a stack" / "Routers take a .bin image" |
| A stack member not `Ready`, or `show switch` unreadable on a switch that had members | "Stack is not healthy" |
| Two supervisors, or the ISSU option | "Not supported on classic IOS" |
| Manual boot on (`show boot`), or a register other than `0x2102`/`0x102` on a router | "The device would not boot the new image by itself" |
| Boot variable or running image unreadable | "No way back could be recorded" |
| Previous image file not on flash | "No way back: the running image is not on flash" |
| Not enough flash, or free space unreadable | With the figures |
| MD5 missing or different (the campaign's `skip_md5` skips this check, with a `warn`) | "Image on flash does not match the server copy" |
| 2960-X or 2960-XR, target 15.2(7)E3 or later, and the configuration has `tacacs-server` lines (RN) | "Move to the `tacacs server` form first" |
| The same target, and a TACACS+ server group (`aaa group server tacacs+`) has `server-private` lines (RN) | "Replace `server-private` with a public server and `server name` first" |
| 2960-X or 2960-XR, target earlier than 15.2(7)E3, and the configuration has a Type 6 TACACS+ key (RN) | "Remove Type 6 encryption from the TACACS+ keys first" |
| 2960-X or 2960-XR running a release earlier than 15.2(3)E3, target later than 15.2(3)E3 (RN) | "Upgrade to 15.2(3)E3 first, then to this release" |
| 2960-X or 2960-XR running a release later than 15.2(3)E3, target earlier than 15.2(3)E3 (RN) | "This downgrade is not supported" |
| "Before" snapshot reads nothing | As in the state verification design |

The TACACS checks read the running configuration that Prestage already backs
up, and Activate reads it again. A configuration that cannot be read refuses.
`server-private` under a RADIUS group does not count. A Type 6 TACACS+ key is
`key 6` in a `tacacs server` block, on a `tacacs-server` line, or on a
`server-private` line in a TACACS+ group; how these lines read in the running
configuration is **unconfirmed**. A `key 6` under RADIUS does not count. Plexus
does not edit the configuration.

A change of feature set (LAN Lite to LAN Base and the like) is out of scope.

## Test plan

Local runs cover only these files; the full suite and coverage gate are CI's.
All output is invented (`lab-sw-01`, `lab-rtr-01`, `192.0.2.0/24`).

- `tests/test_upgrade_driver_cisco_ios.py`: the file-name parser (the three forms
  above, a `.M3a` name, an IOS XE name giving nothing); equality, so `15.2(7)E`
  does not match `15.2(7)E8`; boot-variable and register parsers; command lists
  for router, standalone `.bin` and `.tar`; no commit command and no hold.
- `tests/test_upgrade_driver_cisco_ios.py`, RN limits: 15.0(2)EX and 15.2(3)E to
  15.2(7)E8 are refused; 15.0(2)EX to 15.2(3)E3 and 15.2(3)E3 to 15.2(7)E8 pass;
  15.2(7)E8 to 15.0(2)EX is refused. For a 15.2(7)E3 or later target, a
  `tacacs-server` line and a `server-private` line in a TACACS+ group each
  refuse; `server-private` in a RADIUS group does not.
- `tests/test_upgrade_driver_cisco_ios.py`, Type 6 keys: from 15.2(7)E8 to 15.2(7)E2,
  `key 6` in a `tacacs server` block, on a `tacacs-server` line and on a
  `server-private` line in a TACACS+ group each refuse; a type 7 key and a RADIUS
  `key 6` do not; a 15.2(7)E3 target with `key 6` in a `tacacs server` block
  passes.
- `tests/test_upgrades_cisco_ios.py` (fake connection): every phase of one
  campaign with a switch, a stack and a router in the real database; previous boot
  stored before the first change; a wrong read-back restores it and sends no
  reload; each refusal sends no configuration command; back on the old release
  fails; a failed comparison fails the device; hold on only warns; each row of
  the interrupted-runs table.
- Upload and migration tests: a classic name stored with its version
  (`tests/test_upgrades_images.py`); an old row with an empty version still
  resolves; the new
  columns default to empty.
- `tests/test_device_state.py`: the switch environment command passes `allows`
  and its parser reads an invented sample.
- CI commands: `pytest` on those files with its own `PLEXUS_TEST_PG_URL`
  database, `ruff check`, `mypy netcontrol templates`, the frontend lint,
  typecheck and related tests, `python tools/verify.py --strict` on the changed
  paths, and `docs/upgrade-tool-guide.md` updated.
- Before release, on lab hardware: a standalone switch, a two-member stack and a
  router, confirming every **unconfirmed** item above.
