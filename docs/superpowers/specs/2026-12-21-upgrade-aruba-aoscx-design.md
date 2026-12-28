# Upgrading Aruba AOS-CX with the upgrade tool

Status: campaigns run Prestage, Transfer, Activate, Verify and Check status,
with the REST upload in `netcontrol/drivers/aoscx_rest.py`. VSX pairs are
refused. The SHA-256 is stored at upload (`upgrade_images.sha256_hash`); an
image stored without one gets it at its first Transfer or Activate. A device
added by address is refused, as for every other platform. The health check reads CPU
and memory only, and a certificate check can be skipped per campaign
(`skip_tls_verify`). The image path is `<slot>:<file>`, and the prompts
are answered by `upgrade_activate_prompt` (no `upgrade_activate_dialogue`).
The previous slot and release are one value, `primary:10.12.0006`, in the
existing column `previous_image` (no `previous_slot` or `previous_release`).
The design calls were made by the assistant under the
"fewer questions, just build" rule and have not been reviewed by the owner.

Device type: `aruba_aoscx`. AOS-Switch (`aruba_osswitch`, `aruba_procurve`,
`hp_procurve`) and Instant On are not covered.

The snapshot before Activate, the comparison after the reboot and Hold before
commit follow
[the state verification design](2026-12-21-upgrade-state-verification-design.md).
This file says only what is different on AOS-CX.

## Sources and what is unconfirmed

The vendor's documentation site refused direct page reads (HTTP 403) while this
was written. "Excerpt" below means the text was seen only as a search engine's
excerpt of the vendor page, not on the page itself. Anything marked
**unconfirmed** must be checked on the page or on a lab switch before the code
that depends on it is written.

| Ref | Vendor page | How it was read |
|---|---|---|
| S1 | [AOS-CX 10.16 upgrade information](https://arubanetworking.hpe.com/techdocs/AOS-CX/Consolidated_RNs/HTML-10000/Content/10_16/1010/upg-inf.htm) | Excerpt |
| S2 | [boot system, 10.16](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.16/HTML/monitoring_4100i-6000-6100/Content/Chp_Cfg_FW_mgt/Boot_cmds/boo-sys.htm) | Excerpt |
| S3 | [copy commands, 10.13 Fundamentals Guide for 6200](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.13/PDF/fundamentals_6200.pdf) | Excerpt |
| S4 | [vsx update-software boot-bank, 10.17](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.17/HTML/vsx/Content/VSX_cmds/vsx-upd-sof-10.htm) | Excerpt |
| S5 | [VSF Guide, 10.16](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.16/PDF/vsf.pdf) | Excerpt |
| S6 | [Firmware upgrade with the REST API, 10.13](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.13/HTML/rest_v10-0x/Content/Chp_Use_curl/ex-fir-upg-usi-res.htm) | Excerpt |
| S7 | [show images, 10.15](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.15/HTML/fundamentals_6300-6400/Content/SysHW_cmds/sho-ima-10.htm) | Excerpt |
| S8 | [Firmware validation, 10.14 hardening guide](https://arubanetworking.hpe.com/techdocs/AOS-CX/10.14/HTML/hardening/Content/Chp_hard-mgmt/firmw-valid.htm) | Excerpt |
| S9 | [ISSU upgrade, developer site](https://developer.arubanetworks.com/aoscx/docs/issu-upgrade) | Page read |
| S10 | [Network maintenance, developer site](https://developer.arubanetworks.com/aoscx/docs/network-maintenance) | Page read |

## What the code has today

- `ArubaAOSCXDriver` (`netcontrol/drivers/aruba.py`) reads tables, routes,
  neighbors, serial number and `show version`, and saves the config with
  `write memory`. It implements no `upgrade_*` method.
- Netmiko has no file transfer class for `aruba_aoscx`, so the SCP push that
  `_device_transfer` uses cannot be used.
- The AOS-CX state capture fills Routes, Routing neighbors, Interfaces, MAC
  addresses and ARP entries. Its allow list is in `ARUBA_AOSCX`
  (`netcontrol/drivers/show_commands.py`).
- A device added by address only is treated as `cisco_xe`
  (`_resolve_device_type`), and the image upload stores every file that is not
  UPS firmware as platform `iosxe`.

## Platforms and image names

The vendor's image files end in `.swi`. One file serves a family of models, and
its release starts with a two-letter platform code.

| Code | Series |
|---|---|
| `FL` | 6300, 6400 |
| `ML` | 6200 |
| `PL` | 6100 |
| `LL` | 8360 |
| `GL` | 8325 |
| `TL` | 8320 |
| `XL` | 8400 |

The table comes from an excerpt of the vendor's
[release documentation list](https://arubanetworking.hpe.com/techdocs/AOS-CX/aos-cx_releases.pdf),
which uses the 10.04 releases as its examples. Codes for the other series (4100i,
6000, 8100, 9300, 10000, 5420) are **unconfirmed**. The code therefore does not
carry a table of codes: it compares the image's code with the code of the
release the switch runs.

**Version from the file.** Two name forms are accepted:

- `FL_10_13_1000.swi`: code, then release (form seen in S3);
- `ArubaOS-CX_6400-6300_10_13_1000.swi`: family, then release (**unconfirmed**
  as the current download name).

A new helper in the AOS-CX driver reads `(\d{2})_(\d{2})_(\d{4})` and returns
`10.13.1000`. `_extract_version` reads only dotted releases and returns nothing
for these names, so the driver gets a method `upgrade_image_version(filename)`
whose default is `_extract_version`'s rule, and every caller in
`upgrades.py` goes through it. A renamed file with no release in its name is
refused.

**Version from the switch.** `show version` prints `Version : FL.10.13.1000`
(the field `parse_show_version` already reads) and `Active Image : primary` or
`secondary` (excerpt of the vendor's `show version` pages). The driver splits the
version into code (`FL`) and release (`10.13.1000`). `_detect_model` must use
the release: its `_DOTTED_RELEASE.match` rejects the leading code today and
leaves the version empty. Releases are compared as whole strings after the
split, never with `in`. A letter suffix after the release (for example `BJ`)
is ignored.

**Model.** The image map matches on the model. `show version` is not relied on
for it. The driver reads it from `show system` (the field label
`Product Name` is **unconfirmed**).

**Upload.** An upload with one of the two name forms is stored with platform
`aos-cx`, the release from the name, and the family from the name as its model
pattern (empty for the short form, for the operator to fill in). Any other
`.swi` name (Arista's images end in `.swi` too) is left as `iosxe`. A row with an
AOS-CX name stored earlier as `iosxe` is read as `aos-cx` with its release, so
it still works without a new upload. The SHA-256 is computed during the upload
and stored in `upgrade_images.sha256_hash`. For an image stored before that, it
is computed from the file when first needed and recorded then.

## Storage check

AOS-CX has two fixed image slots, `primary` and `secondary`. A copy replaces
the slot's image (S3: "The primary image will be deleted").

1. Read `show version` (the booted slot) and `show images` (release and SHA-256
   of each slot; columns per S7).
2. The **target slot is the one the switch is not booted from**. Plexus never
   writes to the booted slot, so the way back stays on the switch.
3. If the target slot is already the configured default, a `warn` says so (a
   power cut before Activate would boot it). If the booted slot cannot be told,
   the device is refused.

A command that reports the free space available to an image copy is
**unconfirmed**, so none is sent. A copy that runs out of room must be reported
by the upload's own error. `skip` options do not turn off the booted-slot rule.

## Transfer and image check

**How the image gets there.** The vendor documents two ways:

| Way | Commands | Needs |
|---|---|---|
| The switch pulls it (S3) | `copy sftp://USER@HOST/FILE.swi primary\|secondary vrf VRF`, or the `tftp://` form | An SFTP or TFTP server that the switch can reach |
| Plexus sends it (S6, S10) | `POST /rest/v10.xx/firmware?image=primary\|secondary` with the file in the form field `fileupload` | The switch's HTTPS REST API, with write access |

Plexus uses the **REST upload**. It runs no SFTP or TFTP server, and adding one
is a larger attack surface than one HTTPS call. The login and logout calls, the
`ssh`/`https-server` settings the upload needs, and the REST version per release
are **unconfirmed**. The upload uses the campaign credential, checks the
switch's certificate the way the other Plexus HTTPS clients for devices do, and
never writes the credential to an event. Everything except the upload stays on
the SSH session.

**Image check, in order.** All must pass before the device is marked staged.

1. The release and platform code of the file match what the target needs (see
   Refusals). Checked before anything is sent.
2. After the upload, `show images` reports the new release in the target slot.
3. The SHA-256 `show images` prints for that slot equals the SHA-256 of the
   local file. That the two are computed over the same bytes is
   **unconfirmed**: confirm it on a switch before the check is built. A
   mismatch fails the device.
4. `show images verify` reports the slot's image as signed and compatible (S8;
   exact output **unconfirmed**).

`skip_md5` skips step 3 only. A slot that already holds the release with the
right SHA-256 is not uploaded again. A server restart or a dropped upload leaves
a slot that fails step 2 or 3, and the next run uploads it again.

## Prestage

`upgrade_has_discrete_prestage()` stays False: the copy installs the image into
a slot, and there is no later add step. So:

- **Prestage** runs the health check, detects model and release, resolves the
  image, backs up the config (`store_device_config`,
  `capture_method="upgrade"`) and runs `write memory`. There are no inactive
  packages to remove.
- **Transfer** does the storage check, the upload and the image check, then runs
  the read-only update preview:
  `show needed-updates next-boot primary|secondary` (named in the vendor's 10.13 release
  notes for 6300 and 6400; its output and its presence on other series are
  **unconfirmed**). What it lists is written to the device log.

Nothing in either phase changes which slot boots.

## Activate and reload

Steps on the session `_device_activate` holds:

1. Repeat the storage and image check for the target slot.
2. Run the gates: VSF members, VSX (see Stacks and HA pairs) and the health
   check.
3. Take the **before** snapshot and config backup. As in the state design, a
   snapshot that reads nothing fails the device before any reload.
4. `write memory`.
5. Record `previous_slot` and `previous_release` on the device row and clear
   `state_verdict`, all in one write, before anything that reboots is sent (see
   A reload with no verdict).
6. `boot system primary|secondary` (S2). It makes that slot the default and
   reboots. It first offers to save the config if it has changed, then asks
   `Continue (y/n)?`. The driver answers only these two prompts. Any other
   prompt gets `n` or no answer, and the device fails with the prompt text.
   The exact wording of the save prompt is **unconfirmed**.
7. Wait for the switch to go offline and come back, as today.

`upgrade_activate_commands` returns commands, not dialogues, so the driver gets
`upgrade_activate_dialogue()` returning the command and its expected
(prompt, answer) pairs. The default is empty and the current behaviour.

**Component updates.** An upgrade may also update parts of the hardware (boot
ROM and others). That takes longer, and power must not be cut (excerpt of
release notes; S1). Parts that cannot recover from a failure are only updated
after the config command `allow-unsafe-updates MINUTES` (seen in excerpts of
10.13 and earlier notes; **unconfirmed** for 10.16). Plexus sends it only when
the campaign turns on a new option, `allow_unsafe_updates` (off by default),
and `show needed-updates` listed such a part. The reload wait for AOS-CX
defaults to 30 minutes, and 60 for a VSX pair (S1 says a pair takes about twice
as long; the numbers are Plexus's own).

ISSU (`issu update-software`, S9) is not in this slice:
`upgrade_supports_issu()` stays False.

## Verify

After the switch answers again:

1. `show version`: the release equals the target and `Active Image` is the
   target slot. The old slot booted means the upgrade did not take: the device
   fails and says so.
2. VSF members and VSX are back as they were (next sections).
3. The **after** snapshot is taken, compared with `UPGRADE_STATE_RULE` and
   retried while settling, as in the state design.

**Verify** and **Check status** stay read-only.

### A reload with no verdict

If Plexus restarts during Activate, after `boot system` was sent, nothing has
compared the state. The row may still say `running`, or `failed` or `cancelled`
after a later run or a cancel. The switch has no uncommitted install to show
it, so the already-on-target shortcut would mark it verified.

So the rule reads the row, not its status: an AOS-CX device with a
`previous_slot` and a `state_verdict` other than `passed` is **never** marked
done just because it runs the target. This also covers a failed comparison.
When such a switch runs the target:

| Run | What happens |
|---|---|
| **Activate** | No `boot system`, no reboot and no new before snapshot. It runs the Verify steps above against the stored **before** snapshot (`get_upgrade_before_state`), with the same settle retries. A pass marks the device verified; a failure is handled as in Commit or confirm |
| **Verify** | The same comparison and result |
| **Check status**, **Transfer** | `activate_status` and `verify_status` are not marked completed; a `warn` says to run Verify |

- The slot to expect is the one that is not `previous_slot`. VSF members are
  judged from the `stack` area of the stored snapshot, since the member list
  Activate held in memory is gone.
- If the before snapshot is gone (retention) or cannot be read, the device
  fails with "The reload was not compared: the state before Activate is no
  longer stored. Check the switch".
- A switch that does not run the target (the command never took, or it was
  rolled back) gets an ordinary Activate, with a new before snapshot.
- A restart between step 5 and `boot system` leaves the old release running, so
  it is that ordinary case.

## Commit or confirm

A full reload on AOS-CX has **no commit**: `boot system` makes the slot the
default, and no timer rolls it back. So:

- `upgrade_commit_command()` returns `""`.
- `upgrade_supports_commit_hold()` returns False.
- **Hold before commit** is ignored, with the state design's `warn` event "This
  platform commits during the activate; there is nothing to hold". The campaign
  form says so under the option. No Commit button and no countdown are shown.
- A comparison that passes marks the device verified.
- A comparison that fails, or cannot be read, marks `activate_status` and
  `verify_status` failed with the reasons and `state_verdict`, keeps both
  snapshots, and adds the rollback instruction below. No override applies,
  because nothing is waiting to be committed.

This is the state design's row for platforms with no commit, and the branch in
`_device_activate` already does it. The only confirm step on AOS-CX is
`issu update-software confirm` (S9), which goes with ISSU and is out of scope.

## Rollback

The way back is to boot the other slot, which Plexus left untouched:
`boot system primary|secondary` with the slot that was booted before.

In this slice Plexus **does not reboot by itself and has no Roll back button**.
On a failed Verify it logs: "To go back to RELEASE, run `boot system SLOT` on
the switch", with the values it recorded before Activate (new columns
`upgrade_devices.previous_slot` and `previous_release`).

- A config saved by the newer release may not load on the older one. Keep the
  pre-upgrade config backup at hand. For one downgrade path the vendor says to
  answer no when asked to save the config (10.06 notes, excerpt). General
  downgrade rules are **unconfirmed**: read the release notes of both releases.
- Component updates are not undone by booting the old slot (**unconfirmed**).
- Do not run `copy primary secondary` or `copy secondary primary` until the new
  release is accepted: it overwrites the way back. Plexus never runs it.

## Stacks and HA pairs

### VSF stacks

A stack is one campaign device.

- The image goes to the conductor and is synchronised to the members by the
  switch (excerpt of the vendor's copy documentation; S5).
- `boot system` reboots the whole stack. The outage is the whole stack's.
- Before: `show vsf` must show every member healthy, and the list is kept as the
  baseline. `allow_degraded_chassis` lifts this as it does on IOS-XE.
- After: wait until every baseline member is back. Members are not rebooted or
  added while the upgrade runs (S5).

### VSX pairs

A pair is two switches with two addresses. `vsx update-software boot-bank
primary|secondary` (S4) upgrades both from the image already in that slot on
each: the secondary reboots first, then the primary. It checks that both slots
hold the same release, and offers to save the config first. If it stops part
way, the secondary can be left on the new release and the primary on the old
one.

- **Both members must be in the campaign.** Plexus reads roles and peer with
  `show vsx status` (the field names are **unconfirmed**) and pairs the two
  rows. One member alone is refused.
- Transfer and the image check run on **each** member, into the **same** slot.
  If the two boot from different slots, the pair is refused.
- Before: the ISL is in sync, the keepalive is established and both releases
  match (`show vsx status`, `show vsx brief`). A before snapshot is taken of
  **both**.
- Activate runs the command **once, on the primary**. Both rows move together,
  and neither can be activated alone. The other devices of the campaign never
  run at the same time as a pair.
- After: both on the target release, ISL in sync, keepalive established, and an
  after snapshot of each. One member failing fails both rows.
- The confirmation prompts of this command are **unconfirmed**. Capture them on
  a lab pair before building this part. Until then VSX members are refused.
- Rolling a pair back: **unconfirmed**. The log names each member's previous
  slot and says to follow the vendor's VSX guide.

A server restart during the pair's Activate leaves both rows running. The stale
repair fails both with "Interrupted during the VSX update; check `show vsx
status` and both releases". Running Activate again refuses a pair whose
releases differ. When both already run the target, A reload with no verdict
applies to each row (step 5 is written on both before the command): each is
compared with its own before snapshot, ISL and keepalive must be up, and one
failing fails both.

## Snapshot commands

All commands below pass the AOS-CX allow list. The new areas are added
to `ARUBA_AOSCX.state`. The existing parsers in `device_state.py` read other
vendors' layouts, so **every AOS-CX parser needs real output first**: the
columns are **unconfirmed** for all the new areas.

| Area | Command(s) | Items | Note |
|---|---|---|---|
| `routes` | `show ip route` | As today | Already read |
| `neighbors` | `show bgp all-vrfs all summary`, `show ip ospf neighbors all-vrfs` | As today | Already read |
| `interfaces` | `show interface brief` | As today | Already read |
| `mac` | `show mac-address-table` | As today | Shown, not judged |
| `arp` | `show arp all-vrfs` | As today | Shown, not judged |
| `stp` | `show spanning-tree` | Root and root port; port role and state | |
| `trunks` | `show interface` | Port: trunk mode, native and allowed VLANs | Parsed like `parse_interfaces`; forwarding VLANs are not known |
| `port_channels` | `show lacp interfaces` | LAG: members and their state | Static LAGs are not listed |
| `modules` | `show module` | Slot: model and status | |
| `stack` | `show vsf`, `show vsx status`, `show vsx brief` | Member: status; VSX: ISL and keepalive state | Which member is conductor is noise |
| `environment` | `show environment power-supply`, `show environment fan` | Power supply and fan: status | |
| `cdp_lldp` | `show lldp neighbor-info`, `show cdp neighbor-info` | Local port: neighbor and port | |
| `fhrp` | `show vrrp brief` | VRRP group: state and address | No HSRP on AOS-CX |
| `vlans` | `show vlan` | VLAN: name and status | `admin_down` is suspended, as `parse_vlans` reads it |
| `poe` | `show power-over-ethernet brief` | Port: state and class | |
| `err_disabled` | none | none | No confirmed command: the area is `absent` and not compared |

A command the model does not have gives `absent`. `VSX` and `VSF` lines settle
like any other item while the pair or stack is still joining.

## Refusals

Each stops before anything is changed. None has an override unless it names one.

| Refused | Message says |
|---|---|
| File is not `.swi`, or has no release in its name | The image name is not an AOS-CX image name |
| The file's platform code, or its family, does not match the switch | The image is for another series |
| The release the switch runs cannot be read | The current release is unknown |
| The booted slot cannot be told | The booted slot is unknown |
| The switch already runs the target | Marked on target; nothing is done |
| The target slot does not hold the target release with a passing image check at Activate | Run Transfer first |
| The REST API cannot be reached, refuses the login or is read-only | The upload cannot be done; names the setting to check |
| The target release is older than the running one | Downgrades are done by hand (see Rollback) |
| A VSF member is missing or unhealthy | Stack not healthy (`allow_degraded_chassis` lifts it) |
| Any VSX member, until the `vsx update-software` prompts are captured on a lab pair (see VSX pairs) | VSX pairs cannot be upgraded yet |
| One VSX member without the other, different slots, ISL out of sync, or releases that differ | The pair is not ready |
| ISSU option on | ISSU not supported on this platform |
| Parts need a non-failsafe update and `allow_unsafe_updates` is off | Names the parts and the option |
| The before snapshot reads nothing | The state before Activate could not be read |
| A device added by address that does not report IOS-XE or classic IOS | It is not in the inventory; nothing is changed |

A device added by address only is taken as IOS-XE until its `show version` says
otherwise. One that reports AOS-CX is refused before anything is changed, with
the advice to add it to the inventory as `aruba_aoscx`. This is the rule for
every platform, added after this design; it replaces the reconnect as
`aruba_aoscx` that was planned here.

## Test plan

Local runs cover only the files listed. The full suite and the coverage gate are
CI's. All test data uses invented names and `192.0.2.0/24`.

**`tests/test_upgrades_aruba_aoscx.py`** (fake SSH session and fake REST client; it covers Prestage and Transfer so far)
- Release and code from both file name forms and from `show version`; a name
  with no release is refused; `10.13.100` does not equal `10.13.1000`.
- The target slot is never the booted one.
- Image check: wrong release, wrong SHA-256, failed `show images verify`; a slot
  already right is not uploaded again; a cut-off upload is uploaded again.
- Activate: no `boot system` when the before snapshot reads nothing; the two
  prompts are answered; an unknown prompt fails the device.
- Verify: target release in the target slot passes; the old slot fails.
- No commit is sent; Hold before commit logs the `warn`; a failed comparison
  fails the device and logs the previous slot.
- Restart during Activate: for a row left `running`, `failed` or `cancelled`
  on the target with no passing verdict, Activate sends no `boot system` and
  Activate and Verify compare with the stored before snapshot (pass and fail);
  Check status and Transfer do not mark it done; no stored snapshot fails it; a
  switch on the old release is activated as usual. A second Activate after a
  failed comparison does not just mark it done.
- VSF: a missing member fails; `allow_degraded_chassis` lifts it.
- VSX: one member alone, different slots and differing releases are refused; the
  command goes once, to the primary; one member failing fails both.
- Stale repair of an interrupted pair.
- A device added by address that reports AOS-CX is refused.
- An `iosxe` row for a `.swi` file still works.

**`tests/test_device_state.py`**: each new AOS-CX area from captured and
sanitised lab output, settling states, `err_disabled` absent, and every command
in `ARUBA_AOSCX.state` passes `allows`.

**Existing `tests/test_upgrades_activate_commit.py`**: IOS-XE behaviour is
unchanged.

**Frontend**: the Hold before commit help text, and the new
`allow_unsafe_updates` option.

**Docs in the same change**: `docs/upgrade-tool-guide.md`,
`docs/aruba-switches.md` (the upgrade tool row) and the module docstring of
`netcontrol/drivers/aruba.py`.

**On a lab switch, before release** (closes the **unconfirmed** marks): the REST
login and upload on a standalone switch; `show images` SHA-256 against the
file's; the `boot system` prompts; `show needed-updates`; the output of each
snapshot command; a VSF stack; and a VSX pair's `vsx update-software` prompts.
