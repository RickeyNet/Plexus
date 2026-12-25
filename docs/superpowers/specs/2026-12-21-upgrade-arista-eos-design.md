# Arista EOS upgrades with the upgrade tool

Status: design. [Snapshot commands](#snapshot-commands), the driver's methods,
Prestage, Transfer, Activate and Verify are built for a switch with one supervisor
outside an MLAG pair; what is not built is in `agent-index/known-issues.md`. The
previous image is stored in the existing `upgrade_devices.previous_image` column, not
in a new `previous_boot_image`. The design calls were made by the assistant under the
"fewer questions, just build" rule and have not been reviewed by the owner.

Device type: `arista_eos`. The snapshot, comparison and **Hold before commit** rules
come from [upgrade state verification](2026-12-21-upgrade-state-verification-design.md).

## How sure each step is

The vendor's manual pages answer a direct read with a browser challenge, so they
could only be read as search-result excerpts (2026-12-21 and 2026-12-22). Nothing here
was run on a switch. Each step carries one of these marks:

| Mark | Meaning |
|---|---|
| **[vendor]** | An excerpt of the vendor's own documentation showed the command or rule |
| **[code]** | What Plexus or the SSH library it uses does today, read from source |
| **[unconfirmed]** | No vendor page read shows it. It must be checked on the manual page or a lab switch before it is built. Nothing marked so may decide that a device passed |

Pages the excerpts came from:

- [Standard Upgrades and Downgrades](https://www.arista.com/en/um-eos/eos-standard-upgrades-and-downgrades)
- [Upgrade/Downgrade Commands](https://www.arista.com/en/um-eos/eos-upgradedowngrade-commands)
- [Switch Booting Commands](https://www.arista.com/en/um-eos/eos-switch-booting-commands)
- [Smart System Upgrade](https://www.arista.com/en/um-eos/eos-smart-system-upgrade)
- [Multi-Chassis Link Aggregation](https://www.arista.com/en/um-eos/eos-multi-chassis-link-aggregation)
- [EOS Upgrade Guidebook](https://arista.my.site.com/AristaCommunity/s/article/EOS-Upgrade-Guidebook)
- [EOS Hardening Guide](https://arista.my.site.com/AristaCommunity/s/article/arista-eos-hardening-guide)
- [Community question on a checksum that changed after a reload](https://arista.my.site.com/AristaCommunity/s/question/0D5Uw00000CVB3fKAH/what-is-md5-value-of-eos4313mswi)

## What the driver had before this design was built

`netcontrol/drivers/arista_eos.py` **[code]**:

| Has | Lacks or gets wrong |
|---|---|
| `upgrade_activate_commands`: `install source <path>`, then `reload now` | No save between them, so `reload now` drops unsaved configuration. No `boot system` path. No record of the previous boot image |
| Empty `upgrade_commit_command` | No `upgrade_supports_commit_hold` override, which is right (see "Commit or confirm") |
| ISSU refused (`DriverCapabilityError`) | No Smart System Upgrade |
| No discrete prestage | No upgrade read commands (boot settings, redundancy, MLAG, modules) |
| `show version`, serial number, configuration capture and save commands, and the switching areas of the state snapshot | |

The route around it assumes Cisco in places **[code]**: the image is checked by MD5,
the release is read from the file name as three numbers, and an address-only device
(`ad_hoc_ips`) is treated as `cisco_xe`. The sections below change each of these.

## Platforms and image names

In scope: fixed switches and modular chassis with one or two supervisors, alone or in
an MLAG pair. Virtual EOS (vEOS-lab) is upgraded the same way and serves as the lab
target **[unconfirmed]**. CloudVision-managed upgrades are out of scope: Plexus talks
to the switch over SSH only.

| File name | Image | Mark |
|---|---|---|
| `EOS-<release>.swi` | Standard hardware image | **[vendor]** |
| `EOS64-<release>.swi` | 64-bit image | **[unconfirmed]** |
| `EOS-2GB-<release>.swi` | Smaller image for low-storage models | **[unconfirmed]** |
| `vEOS-lab-<release>.swi`, `vEOS64-lab-<release>.swi` | Virtual lab | **[unconfirmed]** |

A release looks like `4.33.1F` or `4.32.4.1M`: three or four numbers and
a train letter.

**Version from the file.** The release is taken from the file name with
`(\d+\.\d+\.\d+(\.\d+)?[A-Z]?)`, train letter included. A `.swi` is a zip archive
that is reported to hold a `version` member **[unconfirmed]**. Its keys are not
documented in anything read, so Plexus does not rely on it. If a lab image confirms a
release line there, the upload reads it and refuses a file whose name disagrees.
Until then a renamed file is caught only after the reload, by the version check.

**Version from the switch.** `show version`, line `Software image version:`
**[vendor]**, already parsed by `netcontrol/drivers/show_version.py` **[code]**. The
model is the `Arista <model>` line and feeds the campaign's image map.

**Matching.** For `arista_eos` the two releases must be equal as whole strings,
ignoring case and any build suffix after a `-`. The Cisco test (`expected in running`,
or `_same_release` on a prefix) is not used: `4.33.1` is inside `4.33.1.1F`, which is
another release. The rule lives in one driver method, `upgrade_release_matches`, used
by the already-on-target shortcut, the post-reload check and Verify.

## Storage check

- Command: `dir flash:`, reading the `bytes free` figure **[vendor]**.
- The vendor asks for room for two copies of the new image, because the boot process
  makes another copy, plus 240 MB for diagnostic information **[vendor]**. Required
  free space is `2 x image + 240 MB` when the file is not on flash, and
  `image + 240 MB` when it is. A file that will be copied again counts as not on
  flash, and its own size is added to the free space, because the copy replaces it.
- `_flash_space_needed` takes the figure from the driver instead of its 1.1 / 2.2
  factors.
- Free space that cannot be read **refuses** the transfer for `arista_eos`. (Cisco
  continues today. A half-copied image with no room to boot is worse than a stop.)
- Plexus deletes nothing. The refusal names the shortfall and the `.swi` files on
  flash, so the operator can choose. The running image and the recorded previous image
  are marked "keep".
- Dual supervisor: the standby's flash needs the same room. The command that lists it
  is **[unconfirmed]** (`dir supervisor-peer:` is the candidate). Until confirmed,
  Plexus logs "Standby flash space could not be read" and relies on `install source`
  failing before any reload.

## Transfer and image check

1. **Copy.** SCP from the Plexus server, as for other platforms. The library's Arista
   transfer class checks files and free space with Linux commands from the switch's
   `bash` shell **[code]**, so it is called with `file_system="/mnt/flash"`, not
   `flash:`, and the campaign account needs a privilege that may enter `bash`. Which
   switch settings SCP itself needs is **[unconfirmed]**. A refused copy fails the
   device and names SCP and shell access. Nothing on the switch is changed.
2. **Check.** `verify /sha512 flash:<image>` **[vendor]**, read as the one
   128-character hexadecimal value in the answer (layout **[unconfirmed]**). No such
   value, or a different one, fails the device. The file stays on flash and the next
   transfer overwrites it. Right after a copy only the server's own checksum passes.
   A file that was already on flash follows "When the switch changes the image".
3. **What it is compared with.** The SHA-512 of the server's copy, computed at upload
   and stored in a new `upgrade_images.sha512_hash` column (base `SCHEMA` and a
   migration). An image uploaded before the column has none, so it is computed from
   the file on first use and stored.
4. **Published checksum.** The upload takes an optional "Vendor SHA-512". A mismatch
   refuses the upload. The vendor notes that since EOS 4.28.0F a download can be
   optimized for a platform and then has another checksum **[vendor]**, so the field
   must hold the value published for that exact file.

### When the switch changes the image

Since EOS 4.28.0F the switch can optimize an image for its model. The guidebook says a
`reload` command or the boot itself may do it **[vendor]**, and a community answer
describes the file on flash, and so its checksum, changing after a reload. An image that
has been booted, or that a `reload` command was run for, can therefore differ from the
server's copy and be sound. The checksum alone cannot tell that from a damaged file.

A `.swi` found on flash is accepted without a copy when its SHA-512 is one of these.
The device log says which:

1. **The server copy's.**
2. **One the vendor publishes for an optimized form of that image.** The vendor lists
   them in a `<image>.json` file beside the download **[vendor]**. The upload takes that
   file as an optional second file, refuses one named for another image, and stores the
   SHA-512 values by optimization name in a new `upgrade_images.optimized_sha512`
   column. The file's layout is **[unconfirmed]**, so this source is not offered until
   a real file has been read.
3. **The one Plexus recorded while this switch ran that image.** Activate stores the
   previous image's SHA-512 in a new `upgrade_devices.previous_boot_sha512` column,
   together with `previous_boot_image` and under the same rules (before boot-config is
   changed, never overwritten). It is stored only when the running release equals the
   release in that file's name; otherwise, or when it cannot be read, it stays empty,
   the log says so, and Activate goes on. It is looked up by inventory host (by address
   for an address-only device) and file name, in any campaign, so a rollback campaign
   finds it.

Any other value is a mismatch:

| Where | What happens |
|---|---|
| Transfer, and boot-config names another image | The file is copied again from the server and checked |
| Transfer, and boot-config names this file or cannot be read | Refused, nothing is copied: a broken copy would leave the switch nothing to boot. The message says to point boot-config at the running image first (see "Rollback") |
| Activate | Refused before boot-config is changed: "run Transfer" |
| Check status | See "Verify" |

So a device whose reload was refused or did not happen may need Transfer again before
the next Activate. Putting the previous image back only points boot-config at it and
never compares a checksum.

`skip_md5` keeps its stored name and now means "skip the image check" on every
platform. The form label becomes "Skip image checksum".

## Prestage

Prestage changes nothing that decides what the switch boots. In order:

1. Connect, enable, `show version`: model, running release, serial.
2. `show boot-config`, line `Software image:` **[vendor]**. It is logged, and the
   image it names must exist in `dir flash:`.
3. MLAG and supervisor reads (see "Stacks and HA pairs"), reported as warnings here
   and enforced at Activate.
4. Configuration backup (`store_device_config`), as today.
5. Save: `copy running-config startup-config` **[code]**, through
   `save_config_commands()` in place of the fixed `write memory`.

`boot system` is left to Activate on purpose: once it is set, a power cut or an
unrelated reload boots the new release without anyone asking for it.

## Activate and reload

After the image, version, storage, checksum, redundancy and MLAG gates, and the
snapshot before Activate:

| Step | Single supervisor | Dual supervisor |
|---|---|---|
| Record the previous image | `show boot-config` **[vendor]** | same |
| Point at the new image | Configuration mode: `boot system flash:<image>` **[vendor]** | `install source flash:<image>`, which updates boot-config and copies the image to the standby **[vendor]** |
| Check | `show boot-config` names `<image>`, else stop: nothing is reloaded | same |
| Save | `copy running-config startup-config` **[code]** | same |
| Reload | `reload now` (`now`: no confirmation prompt) **[vendor]** | `reload all now`, both supervisors **[unconfirmed]** as one line; `reload all` is **[vendor]** |

The driver returns these as two lists, because the route sends each activate command
with `send_command` and `boot system` needs configuration mode:
`upgrade_boot_image_commands(image_path)` (sent as configuration or exec commands, as
the driver says) and `upgrade_reload_commands()`. An error line (`%`) from either
stops before the reload.

**Any stop after the first boot-image command and before the switch reloads puts the
previous image back:** a `%` line, a failed Check, a failed save, a failed SSU
precheck, a refused reload command, a cancel or a lost connection. Otherwise a later,
unrelated reload would boot the new release. Plexus reconnects if it has to, sends the
boot-image commands with the recorded previous image, and reads `show boot-config`. It
does not save first: that may be what failed, and boot-config is taken to be written
by the command itself **[unconfirmed]**. The device still fails with the original
error, followed by one of:

- "Boot image put back to `<previous>`", only when `show boot-config` names it.
- "boot-config may still name `<image>`: a reload would boot the new release", when
  putting it back failed or could not be read back, or no previous image is recorded
  (boot-config already named the target before Plexus changed it). The message gives
  the pointing command for the recorded image (see "Rollback"), or says to choose one.

The previous image is stored in a new `upgrade_devices.previous_boot_image` column
**before** boot-config is changed, and is never overwritten with the target image. So
a restart or a second Activate keeps the true rollback point.

A restart of Plexus can cut an Activate off before anything is put back. At start-up
Plexus sends nothing to the switch. For each device whose Activate was cut off with a
previous image recorded, it writes a warning to the device log: boot-config may name
the new image, with the previous image and the command to point back. Check status
shows what boot-config names, and Activate can be run again.

Then, as today: wait for the switch to go offline, wait for SSH, check the version.
The reload time budget uses the standalone window. How long a modular chassis takes
is **[unconfirmed]**, so the campaign's `verify_wait` option stays the override.
A switch that accepted the reload command but never goes offline and still runs the old
release is failed with "did not reload", and boot-config is left pointing at the new
image, which the message says.

## Verify

After SSH answers, in this order. Any failure ends the device as failed with the
reason:

1. `show version`: the release equals the target ("Matching").
2. `show boot-config`: still names the target image.
3. Dual supervisor: the standby is back (see "Stacks and HA pairs").
4. MLAG: the pair has formed again and no port is `errdisabled` with reason
   `mlag-issu`, waited for up to the MLAG wait ("The MLAG wait").
5. The state snapshot after the reload, compared with the one before, judged by
   `UPGRADE_STATE_RULE` with the settle retries. There is no abort timer, so the wait
   is not cut in half. On an MLAG peer the retries last for the MLAG wait.

After a Smart System Upgrade, also `show reload cause` (a hitless reload is named)
and `show boot stages log`, whose last message is "Hitless boot stages complete"
**[vendor]**.

The read-only **Verify** and **Check status** phases run steps 1 to 4. Check status
also reports: image on flash with its checksum, and what boot-config names.

No step here compares the image checksum, because the reload may have changed it. What
Check status does with a checksum depends on the running release:

- **The switch runs the target.** The checksum is information only. One that is not
  accepted is logged as "The image on flash differs from the server copy. The switch can
  optimize an image when it reloads, so this alone is not a fault". It fails nothing,
  clears no checkmark and never asks for Transfer. Steps 1 to 4 give the result.
- **The switch runs another release.** An accepted checksum (see "When the switch
  changes the image") marks Transfer done. Any other marks it failed: "The image on
  flash does not match the server copy: it is incomplete, damaged, or was optimized by
  the switch. Run Transfer". When boot-config names the file, the message says to point
  boot-config at the running image first. A checksum that cannot be read keeps the
  previous checkmark and shows the error.

## Commit or confirm

EOS has no commit. Once boot-config names the image and the switch reloads, that
release stays, and nothing rolls back on a timer. So, following the state
verification design:

- `upgrade_commit_command()` stays empty and `upgrade_supports_commit_hold()` stays
  False.
- **Hold before commit is ignored**, with the warning "This platform commits during
  the activate; there is nothing to hold". No device waits, and no Commit button is
  shown **[code]**.
- A failed comparison **fails the device** (`verify_status` failed, with the
  reasons), and the message names the previous image for rollback.
- The form's help text for Hold before commit says it has no effect on Arista EOS.

An operator who wants to look before going on uses the campaign order: activate one
switch, or one MLAG peer, read its comparison, then activate the next. A held state
that only records an acknowledgement is not added: it could not undo anything.

## Rollback

Rollback is another boot of the old image: point boot-config back, save, reload. The
pointing command is the same `boot system` **[vendor]**; a named vendor rollback
procedure was not read **[unconfirmed]**.

- Plexus does not roll back on its own, and this slice adds no button (the state
  verification design excludes one).
- The failure message and the device log give the steps with the recorded image, for
  example: `boot system flash:EOS-4.32.4M.swi`, then
  `copy running-config startup-config`, then `reload`. On dual supervisors:
  `install source flash:EOS-4.32.4M.swi`, then `reload all`.
- An operator can also run a second campaign that targets the old image. The same
  gates and snapshots apply. The old image has been booted, so its checksum may no
  longer be the server's. The one recorded at Activate accepts it, and nothing is
  copied. With no record (the switch was not upgraded by Plexus, or the record is from
  before the column) and no published value that matches, Transfer copies the server's
  file over it; the running image is not touched. Smart System
  Upgrade does not downgrade **[vendor]**, so
  a campaign with ISSU on refuses a lower target release.
- A switch that does not come back is recovered from the console through Aboot, the
  boot loader **[unconfirmed]**. Plexus says to use the console and sends nothing.
- A downgrade can leave configuration the old release does not parse
  **[unconfirmed]**. The configuration backup taken with the snapshot is the
  reference.

## Stacks and HA pairs

EOS has no switch stacking in this design: the stack readers are not used.

### Dual supervisors

- Both supervisors must get the image, which `install source` does **[vendor]**.
- Candidates for reading redundancy are `show redundancy status` and `show module`;
  their output is **[unconfirmed]**. Until a lab answer fixes the parser, Plexus
  cannot tell how many supervisors a modular chassis holds, so every modular chassis
  is **refused** at Activate.
- A dual-supervisor chassis stays refused, even with a healthy standby, until its
  upgrade has been seen on hardware. The "Dual supervisor" steps in this file are the
  plan for that day.
- The campaign's "Allow a degraded chassis" option lifts neither refusal: it must not
  lead to the **[unconfirmed]** `reload all now`.
- A full reload takes both supervisors down. The campaign viewer says so.

### MLAG pairs

MLAG ISSU is the vendor's way to upgrade a pair one peer at a time while the other
forwards **[vendor]**. It uses an ordinary reload, so it needs no campaign option.

Before reloading a peer:

| Check | Command | Refuse when |
|---|---|---|
| MLAG healthy | `show mlag` **[vendor]** | configured, and state, negotiation, peer link or local interface is not Active / Connected / Up, or any port is active-partial |
| Consistent configuration | `show mlag config-sanity` **[vendor]** | it lists an inconsistency |
| Upgrade warnings | `show mlag issu warnings` **[vendor]** for the check; singular or plural spelling **[unconfirmed]** | it lists a warning, or the command is rejected |
| Peer is not mid-upgrade | the campaign's own device rows | the peer is activating or failed its Verify |

Rules:

- The two peers are never reloaded at the same time. Plexus knows a pair by the MLAG
  domain ID and peer address in `show mlag`, takes a lock per pair inside a campaign,
  and refuses when another running campaign holds it.
- The second peer starts only after the first passed Verify, including MLAG formed
  again and ports out of `errdisabled` with reason `mlag-issu` once the reload delay
  has run out **[vendor]**.
- Releases must be MLAG ISSU compatible. The vendor publishes this on its support
  portal **[vendor]**, which Plexus cannot read. Activate on an MLAG peer logs a
  warning that names the two releases and asks the operator to have checked.
- `reload-delay mlag` advice differs between vendor pages (release 4.31.2 and later
  need no setting on one of them). Plexus changes no MLAG configuration, and reads
  the delay in force to size its wait.
- Dual supervisor switches in a pair upgrade the standby supervisors first
  **[vendor]**. The steps for that are **[unconfirmed]**, so such a chassis is refused
  under MLAG.

#### The MLAG wait

A reloaded peer keeps its ports `errdisabled` with reason `mlag-issu` until its
reload delay has run out **[vendor]**, so a shorter wait would fail a healthy peer.
The default depends on the platform: 300 s on fixed switches, 600, 900, 1200 or
1800 s on others, and it can be configured **[vendor]**. `state_settle_wait` (default
300 s) is therefore not enough by itself.

- **Read before the reload:** `show mlag detail` **[vendor]**. The lines that give the
  configured `reload-delay mlag` and `reload-delay non-mlag` are **[unconfirmed]**.
  The larger of the two is used and stored in a new
  `upgrade_devices.mlag_reload_delay` column, so Verify and a restart have it.
- **Not readable:** Activate of an MLAG peer is refused with "The MLAG reload delay
  could not be read". Plexus does not assume a default. So MLAG peers stay refused
  until a lab answer fixes the lines.
- **Length:** the larger of `state_settle_wait` and `delay + 300 s`, counted from when
  SSH answers. The 300 s margin is a design choice for the pair to renegotiate. The
  1800 s cap on `state_settle_wait` does not apply to it. Step 4 and the snapshot
  settle retries of step 5 share this one deadline.
- **Settling:** until the deadline, a port that is `errdisabled` with reason
  `mlag-issu` is settling, not a loss: the state is read again, and no read that
  still shows one is taken as final, whatever `judge` says. At the deadline it is
  judged like any other loss, and the message names the delay.

### Smart System Upgrade (SSU)

SSU reloads the control plane while the hardware keeps forwarding **[vendor]**. It is
offered through the campaign's ISSU option: the driver returns True from
`upgrade_supports_issu()` and sends `reload fast-boot` in place of `reload now`.

- Precheck: `show reload fast-boot` after boot-config names the new image; anything it
  lists as blocking refuses the reload **[vendor]**, and the previous boot image is put
  back (see "Activate and reload"). The exact "no
  blockers" answer is **[unconfirmed]**: until a lab answer fixes it, SSU stays off.
- `reload fast-boot` asks "Proceed with reload? [confirm]" **[vendor]**, which the
  route answers.
- Supported only on some platforms and configurations; upgrades only; not when the
  release needs an FPGA upgrade **[vendor]**. The switch's own precheck decides, not a
  model list in Plexus.
- A refused SSU never falls back to a full reload.

## Snapshot commands

Built: every area below is read on EOS, with output layouts marked
**[unconfirmed]** still to be checked on a lab switch. Until then an answer in a
layout the parser does not recognise fails the area instead of counting as an
empty table. The switching areas have EOS parsers where the layout differs:
the Cisco ones must not be fed EOS output. A parser is
chosen by platform in `netcontrol/device_state.py`, and writes the same value shape
as the IOS one, so `_worse`, `judge` and the frontend stay as they are. Every command
must pass the `ARISTA_EOS` allow list.

| Area | EOS command | Mark | Value the parser writes |
|---|---|---|---|
| `routes` | `show ip route summary`, `show ip route`, `show ip route vrf all` | **[code]** | as today |
| `neighbors` | `show ip bgp summary vrf all`, `show ip ospf neighbor`, `show isis neighbors` | **[code]** | as today |
| `interfaces` | `show interfaces description` | **[code]** | as today |
| `mac` | `show mac address-table` | **[code]** | count only |
| `arp` | `show ip arp vrf all` | **[code]** | count only |
| `stp` | `show spanning-tree` **[vendor]**; root per instance from the `Root ID` block of the same output, the port from the port with role root **[unconfirmed]** | | `Desg FWD`, root as `<priority> <mac> via <port>` |
| `trunks` | `show interfaces trunk` | **[vendor]** | `<mode> <status> native <n> allowed .. active .. fwd ..` |
| `port_channels` | `show port-channel dense` (on the list under `show port-channel`) | **[vendor]** | flags and members, a bundled member normalised to `P` |
| `modules` | `show module` | command **[code]**, output **[unconfirmed]** | `<model> ok` |
| `stack` (MLAG and redundancy) | `show mlag` | **[vendor]** | `mlag state`, `mlag negotiation`, `mlag peer-link`, `mlag local-int`: `Ready` when healthy, else the word shown. `mlag port <id>`, one item for every MLAG port, from `show mlag interfaces` (columns **[unconfirmed]**): `Ready` when active-full, else the word shown |
| `environment` | `show system environment all` | command **[code]**, output **[unconfirmed]** | a supply or fan, `ok` when healthy |
| `cdp_lldp` | `show lldp neighbors` | command **[code]**, columns **[unconfirmed]** | `lldp <port>` -> device and port. EOS has no CDP here |
| `fhrp` | `show vrrp brief` | command **[code]**, output **[unconfirmed]** | `vrrp <interface> <group>` -> state and address |
| `vlans` | `show vlan brief` | command **[code]**, columns **[unconfirmed]** | `<name> <status>`; a dynamic VLAN, printed `10*` **[vendor]**, is item `10` |
| `poe` | `show poe` (new allow-list entry) | **[vendor]** | `on <class>` for a powered port |
| `err_disabled` | `show interfaces status errdisabled` | **[vendor]** | port -> reason |

Rules:

- A rejected command (EOS also answers `% Unavailable command` where the hardware
  lacks a feature) makes the area `absent`. A non-empty answer without the expected
  column headings makes it `failed`, so nothing unconfirmed can pass a device.
- The CDP, LLDP, HSRP and VRRP and Stack labels keep their names. MLAG items are
  named `mlag ...`.
- On a pair, losses on the reloaded peer are judged after MLAG has formed again.

## Refusals

Each happens before any reload, and says that nothing was reloaded. One that happens
after boot-config was changed also says whether the previous image was put back (see
"Activate and reload").

| Refused when | Message |
|---|---|
| `show version` reports Arista and the device type is not `arista_eos` (includes address-only devices, today treated as `cisco_xe`: the driver is picked from `show version` when there is no inventory host) | "This switch runs EOS; add it to the inventory as arista_eos" |
| The target is not a `.swi`, or a `.swi` targets a non-EOS device | "This image is not for this platform" |
| The release cannot be read from the file name or from `show version` | "The release could not be read" |
| Free space is short or unreadable | the shortfall in MB |
| The image is missing from flash, or its SHA-512 is not an accepted one or cannot be read | which of these |
| Transfer would copy over a file that boot-config names, or boot-config cannot be read | "boot-config names this image; point it at the running image first", or that it could not be read |
| boot-config cannot be read, or does not name the target after it was set | the line read |
| The save fails | the switch's error, and whether the previous image was put back |
| The snapshot before Activate cannot be read | as the state verification design says |
| Modular chassis that has two supervisors, or that Plexus cannot show to have only one ("Allow a degraded chassis" does not lift this) | what was read |
| An MLAG check fails, the reload delay cannot be read, the peer is mid-upgrade, or a modular chassis is in an MLAG pair | the check |
| ISSU on and the SSU precheck lists a blocker, is unconfirmed, or the target is lower | the switch's lines |
| The switch already runs the target | not a refusal: no reload. Verified only by a passed comparison; without a state from before it is shown as not compared |

## Test plan

All output is invented, in the confirmed layouts, with names such as `leaf-a1`,
`leaf-a2` and `spine-1` and addresses in `192.0.2.0/24`. Local runs cover these files;
the full suite and coverage gate are CI's.

- **Driver** (extend the existing driver tests): boot-image commands for single and
  dual supervisor; save before reload; `reload fast-boot` only with ISSU; release
  matching (`4.33.1F` is not `4.33.1.1F` or `4.33.1M`); file-name release parsing.
- **`tests/test_device_state.py`**: each EOS parser, its value shape against `_worse`
  (a suspended port-channel member, an MLAG port `Ready` before and `active-partial`
  or missing after, a lost LLDP
  neighbor), and that EOS output never reaches a Cisco parser.
- **Show-command tests**: every `ARISTA_EOS.state` command passes `allows`.
- **`tests/test_upgrades_activate_commit.py`** (fake connection): order of boot set,
  check, save, reload; no reload when any earlier step fails; after a failed boot set,
  check, save, precheck or reload command, a cancel or a lost connection, the previous
  image is put back and read back, and the message says boot-config may still name the
  new image when that fails or none is recorded; previous image recorded
  and kept across a second Activate; Hold ignored with the warning; a failed
  comparison fails the device and names the previous image; each row of "Refusals",
  the modular chassis one also with "Allow a degraded chassis" on; two MLAG peers
  never reload together.
- **Transfer**: SHA-512 match, mismatch and unreadable; `/mnt/flash` passed to the
  transfer; an image row with no stored hash. A file already on flash: accepted by the
  server's, a published or the recorded checksum; copied again otherwise; refused when
  boot-config names it or cannot be read; a mismatch right after a copy fails even when
  the value is a published one.
- **Changed checksum**: Check status on a switch that runs the target passes with a
  different checksum and leaves the checkmarks; on another release it fails Transfer,
  and an unreadable one keeps the checkmark. A rollback campaign accepts the recorded
  checksum without a copy, and copies again with no record. The recorded checksum
  survives a restart and a second Activate, and is empty when the running release is
  not the file's or the read fails.
- **MLAG wait** (fake clock): with a 900 s reload delay, `mlag-issu` ports that clear
  after 900 s pass and the second peer may start; ports still `mlag-issu` at the
  deadline fail the device; a read that passes `judge` while one remains is read
  again; an unreadable delay refuses Activate.
- **Restart**: interrupted after boot-config changed and before the reload, then
  Activate again keeps the previous image and finishes; start-up sends nothing and
  logs the boot-config warning for that device only.
- **Migration**: an existing database gains the new columns (`tools/upgrade_check.py` in CI).
- **Lab pass before release**, on a virtual EOS pair: confirm every **[unconfirmed]**
  mark, then update this file. Read `verify /sha512` before and after a reload, on
  hardware too, since a virtual switch may not optimize.
  Hardware-only items (dual supervisor, PoE, SSU) stay
  refused or off until seen on hardware.
- **Commands**: `pytest` on the files above with a database of its own,
  `ruff check`, `mypy netcontrol templates`, `python tools/verify.py --strict`.

The implementation also updates `docs/upgrade-tool-guide.md` and
`docs/vendor-monitoring-coverage.md`.
