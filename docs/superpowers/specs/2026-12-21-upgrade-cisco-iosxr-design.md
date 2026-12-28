# Upgrading Cisco IOS-XR with the upgrade tool

Status: built, except the lab checks. What is not built is in
`agent-index/known-issues.md`. The design calls were made by the assistant under
the "fewer questions, just build" rule and have not been reviewed by the owner.
Nothing here has been run against a router. A step marked **Unconfirmed** could
not be read in a Cisco document. It must be checked on a lab router, with
captured output, before it ships.

Device type: `cisco_xr`. The snapshot, the comparison and **Hold before commit**
follow
[upgrade state verification](2026-12-21-upgrade-state-verification-design.md).
This file says only what differs on IOS-XR.

## Sources

| Short name | Document |
|---|---|
| 8000 guide | [IOS XR Setup and Upgrade Guide, Cisco 8000](https://www.cisco.com/c/en/us/td/docs/iosxr/cisco8000/b-setup-and-upgrade-cisco8k.pdf) |
| 8000 commands | [Setup and upgrade commands, Cisco 8000](https://www.cisco.com/c/en/us/td/docs/iosxr/cisco8000/b-setup-and-upgrade-cisco8k/setup-and-upgrade-commands.html) |
| ASR 9000 guide | [System setup and software installation guide, ASR 9000, 26.x](https://www.cisco.com/c/en/us/td/docs/routers/asr9000/software/26xx/system-setup/configuration/guide/b-system-setup-cg-asr9000-26xx.pdf) |
| NCS 5500 guide | [Install workflow, 7.11.x](https://www.cisco.com/c/en/us/td/docs/iosxr/ncs5500/system-setup/711x/configuration/guide/b-system-setup-cg-ncs5500-711x/m-install-ios-xr-software.html) and [Golden ISO, 24.x](https://www.cisco.com/c/en/us/td/docs/iosxr/ncs5500/system-setup/24xx/configuration/guide/b-system-setup-cg-ncs5500-24xx/m-golden-iso.html) |
| xrdocs | [Cisco 8000 upgrade with install replace](https://xrdocs.io/8000/tutorials/cisco-8000-software-upgrade-install-replace-golden-iso) (Cisco's technical blog, not a manual) |

## What was there before this design, and what was wrong with it

`netcontrol/drivers/cisco_xr.py` has `install add source <path>`,
`install activate synchronous`, `install commit` and
`upgrade_has_discrete_prestage() == True`. It has no install-state, redundancy,
module or environment parser. The state capture reads routes, routing
neighbors, interfaces and ARP (`CISCO_XR.state` in `show_commands.py`). The
routes in `netcontrol/routes/upgrades.py` assume IOS-XE in these places:

| Today | Why it fails on IOS-XR |
|---|---|
| `dest_path` defaults to `flash:` | IOS-XR keeps images on `harddisk:` |
| `verify /md5` | IOS-XR uses `show md5 file` |
| `install add source harddisk:x.iso` | The ASR 9000 guide writes the directory and the file as two words: `install add source /harddisk:/ <file>` |
| Bare `install activate` | The ASR 9000 guide shows it after `install prepare`. Without that it names packages or `id <operation>`. The driver comment that it activates whatever was added is not supported by the guide |
| No install-state reader | An install left open by someone else is not seen |
| `expected_version in running_version` | `7.11.2` is inside `7.11.21`, so a router on 7.11.21 would count as already on 7.11.2 |

## The design call: one workflow, `install replace`

Plexus holds one image file per model. The upgrade therefore uses
`install replace <ISO>` and no longer `install add` / `activate`:

- The 8000 guide says that from 25.2.1 a release upgrade is done **only** with
  `install replace` and an ISO or Golden ISO (GISO).
- On ASR 9000 and NCS 5500 the same command replaces all installed software with
  what one ISO holds. NCS 5500 documents it from 6.5.2.
- `install add` / `activate` / `commit` is still documented for packages and bug
  fixes. Installing single RPMs or SMUs is outside this design.
- `install package replace` then `install apply` would split staging from the
  reload, but Cisco limits it to the same release on the 8000 and says it fails
  from 25.2.1. It is not used.

So `upgrade_has_discrete_prestage()` becomes `False` on `cisco_xr`.
`upgrade_install_add_command` is removed, and `upgrade_activate_commands` returns
`["install replace /harddisk:/<file> noprompt"]`. The `commit` keyword is never
added, because it would commit before the comparison.

## Platforms and image names

| Platform family | File names seen in Cisco documents |
|---|---|
| Cisco 8000 | `8000-x64-<release>.iso`, GISO `8000-golden-x86_64-<release>-<label>.iso` (xrdocs) |
| ASR 9000 (64-bit) | `asr9k-mini-x64-<release>.iso`, GISO `asr9k-goldenk9-x64-<release>-<label>.iso` |
| NCS 5500 / 5700 | `ncs5500-x64-<release>.iso`, `ncs5500-mini-x-<release>.iso`, GISO `ncs5500-golden-x-<release>-<label>.iso` |
| NCS 540 | `ncs540l-giso-x64.iso` in one example, with no release in the name |

The names are not regular enough to tell the platform from them. The campaign's
image map (model pattern to file) stays the only way an image is chosen. Cisco
says not to rename a GISO, and Plexus keeps the uploaded name.

**Version from the file.** `_extract_version` takes the first `N.N.N` in the
name, which gives the release for all the names above that carry one. On
`cisco_xr` a file with no release, or that does not end in `.iso`, is refused.

**Version from the router.** `show version` prints
`Cisco IOS XR Software, Version 24.1.2` (with ` LNT` after it on XR7), which
`netcontrol/drivers/show_version.py` already reads. Its `Build Information`
block has `Version :` and, for a GISO, `Label :` (for example `24.1.2-1337`).

- Releases are compared exactly, as whole strings, never as substrings.
- A GISO can carry new bug fixes on the same release. "Already on target" needs
  the release **and**, when the file name ends in a label, the same `Label`.
  When the labels differ or cannot be read, the replace runs.
- Cisco says that activating a bug fix later removes the label.

## Storage check

At Transfer, before the copy:

1. `show media` (8000 commands; columns Partition, Size, Used, Percent, Avail).
2. Refuse when `rootfs:` is more than 92 % used. The 8000 guide says the install
   is blocked there.
3. Refuse when `harddisk:` cannot take the image plus 1 GB of margin, or
   `rootfs:` has less free than twice the image size (the 8000 guide's
   recommendation). The 1 GB margin is Plexus's own choice. A matching copy of the
   image already on `harddisk:` leaves only the margin to be free there.

**Unconfirmed:** the same 92 % and two-times figures on ASR 9000 and NCS 5500,
and `show media` output on eXR releases. A `show media` that cannot be parsed
gives a `warn` and the copy goes on, as `_check_flash_space` does today.

Plexus deletes no file and sends no `install remove` in this slice. The refusal
names what the operator can remove (old `.iso` and `.tar` files).

On encrypted platforms, an upgrade across the encryption boundary (from below
25.2.1) keeps only up to 1 GB of `harddisk:`, and a downgrade across it erases
it (8000 guide). Plexus emits a `warn` saying so before such an Activate.

## Transfer and image check

- `dest_path` is `harddisk:` on `cisco_xr`, whatever the campaign default says.
- Copy with the existing netmiko `file_transfer` path. The installed netmiko has
  an IOS-XR class for it. **Unconfirmed:** which router configuration the SCP
  server needs, so a failed copy reports the router's own error.
- Check: `show md5 file /harddisk:/<file>` (8000 guide), compared with the MD5
  Plexus computed at upload. The output is a timestamp line, then the hash.
  `verify /md5` is never sent. A mismatch fails the device. `skip_md5` works as
  it does today.
- Netmiko's copy compares MD5 itself, but the route's own check stays, because it
  also covers a file that was already on the router.

## Prestage

Prestage changes nothing that is installed. It runs:

1. `show version`, `show platform`, `show redundancy summary` (health).
2. The configuration backup, as today.
3. `show install request`, `show install active summary`,
   `show install committed summary`: nothing running and nothing uncommitted.
4. When the image is already on `harddisk:`,
   `show install upgrade-matrix iso /harddisk:/<file>` (8000 and ASR 9000
   guides). It says whether the path is supported and which bug fixes are needed.
   Its answer is logged. **Unconfirmed:** the output format and which releases
   have the command, so Plexus does not block on it.
5. `show hw-module fpd`: a firmware state other than `CURRENT` is a `warn`.

No `write memory`: the configuration is already committed on IOS-XR, and Plexus
sends no `commit` of configuration.

## Activate and reload

Order, inside `_device_activate`:

```
connect -> version (already on target?) -> image on harddisk: and MD5
  -> redundancy and node gate -> install state gate
  -> self-commit gate (see "When the upgrade commits itself")
  -> snapshot BEFORE + config backup
  -> install replace /harddisk:/<file> noprompt
  -> poll show install request until the session drops or the request fails
  -> wait offline -> wait for SSH -> version check -> node and redundancy gate
  -> snapshot AFTER, compare, judge, settle retries
  -> read install state -> hold or install commit
```

- `install replace` adds, applies and reloads in one operation, and the reload
  comes when the router is ready, not when Plexus says so. The campaign's
  maintenance window must cover the whole operation.
- The command is sent without `synchronous`. It returns at once, so the offline
  wait must not start its clock then. Plexus polls `show install request` every
  60 s. A request that fails ends the device as failed with the router's text
  (`show install log detail` for more), and no reload is expected. A new option
  `xr_install_timeout` (default 3600 s, at most 7200) bounds the poll.
- A request that disappears with no reload and the old release running is a
  failure.
- `noprompt` is listed in the 8000 command reference and the ASR 9000 command
  reference. **Unconfirmed:** that no other question is asked on any release.
  An unexpected prompt is not answered. The device fails with the prompt text.
- ISSU stays refused (`upgrade_supports_issu()` is `False`).
- The guides say not to reload the router during the operation.

## Verify

After SSH answers:

1. `show version`: the release equals the target (and the label, above).
2. `show platform`: every node that was `IOS XR RUN` or `OPERATIONAL` before is
   again. Line cards are slow, so this waits like the chassis gate does.
3. `show redundancy summary`: a standby that was ready is ready again.
4. `show install active summary` and `show install request`: the replace is
   complete and no request is running.
5. `show hw-module fpd`: firmware may upgrade during or after boot from 25.2.1.
   Plexus waits while an FPD is upgrading and warns when one needs a reload. It
   never sends `upgrade hw-module` and never reloads for firmware.

The **Verify** button stays read-only and reports the release, the label and
whether the install is committed.

## Commit or confirm

`install commit` makes the running software survive reloads. The documents read
give **no auto-abort timer for `install replace`**: an uncommitted install stays
that way until someone commits it or the router reloads. A held device therefore
has `commit_deadline` NULL and the viewer says "No auto-rollback timer. Not
committed: see Rollback for what a reload does". The ASR 9000 guide does
document `auto-abort-timer` on `install activate` (off by default, 60 minutes),
a command this tool no longer sends. **Unconfirmed:** that no release has a
timer on `install replace`.

### When the upgrade commits itself

The 8000 guide gives two cases in which `install replace` commits on its own.
Both are known before the command is sent, from the running release, the target
and the model. Releases are compared as numbers.

| Case on a Cisco 8000 | Source in the 8000 guide |
|---|---|
| The change crosses the disk encryption boundary: one release is below 25.2.1 and the other is 25.2.1 or later | "Transactional reimage for encrypted images": between encrypted images the transaction "remains pending until install commit"; "a transition across the encryption boundary retains auto-commit behavior" |
| A downgrade | Release-specific caveats (listed for 7.9.1 and 7.10.1 on): no `install commit` is needed, it "is automatically committed", and there is no rollback after it |

The self-commit gate runs before `install replace`:

- **Hold before commit on:** the device is refused, with nothing sent: "This
  upgrade commits itself and cannot be held: <case>. Turn off Hold before commit
  to run it, knowing a reload will not undo it."
- **Hold before commit off:** a `warn` says the same ("commits itself; a reload
  will not undo it") and the Activate goes on. The comparison still runs.
- A downgrade with both releases 25.4.1 or later is not refused: the guide's
  transactionality section covers downgrades too. The state read after the
  reload decides.

The guide names the encrypted models by ASIC, which Plexus does not read.
**Unconfirmed:** how to tell from the router that it will be encrypted, so every
Cisco 8000, and a model that cannot be read, is treated as encrypted.
**Unconfirmed:** whether ASR 9000 and NCS platforms commit by themselves in
either case. They are not refused; with hold on, a `warn` before the command
says the guide read does not cover them.

**Is there anything to commit?** For every other upgrade, and as the fallback for
these cases, it is read after the reload, not assumed. The 8000 guide also says
in one place that a plain `install replace` commits its changes, and a Cisco
xrdocs article says `install commit` does nothing after some XR7 upgrades.
`parse_install_state` compares `show install active summary` with
`show install committed summary` (package counts, `Label` and, where printed,
`Software Hash`):

| Read after the reload | Result |
|---|---|
| Active differs from committed | Open. Hold, or send `install commit`, per the option and the verdict |
| Active equals committed | Already committed by the router. There is nothing to hold or to roll back by reload |
| Cannot be read | Not treated as committed. The device is held with verdict `unread` |

**Hold before commit.** `upgrade_supports_commit_hold()` returns `True` on
`cisco_xr`, and the form option's "IOS-XE only" note is changed to name both.
With the install open, a held device behaves as on IOS-XE: the **Commit** button,
its checks and the override. With the router already committed, Plexus cannot
hold anything. It then:

- runs the comparison all the same;
- passed: marks the device verified, with a `warn` "The router committed the new
  release itself; there was nothing to hold";
- failed or unread: marks it failed with the reasons and "Already committed: go
  back with a second install replace of the previous image";
- sends no `install commit`, and shows no Commit button.

The **Commit** endpoint's first check ("no uncommitted install") also accepts a
router that is on the target and committed, as "committed outside Plexus".

After `install commit`, Plexus re-reads both summaries and the release.
Committed must equal active.

## Rollback

Plexus sends no rollback command in this slice. What a reload of an uncommitted
router does depends on the release, and the text shown to the operator must say
which case applies.

Releases are those of Cisco 8000, from the 8000 guide. The first row that fits
applies.

| Case | Reload before `install commit` | Operator text |
|---|---|---|
| The upgrade committed itself (see above) | There is nothing uncommitted | "Already committed: a reload will not undo it" |
| Both releases below 25.2.1 | Returns to the committed software (also NCS 5500 and ASR 9000 guides) | "A reload returns to the old release" |
| Disk encryption, **both** the original and the target 25.4.1 or later, `install replace` | Returns to the original image ("Transactionality for release upgrades and downgrades") | "On a router with disk encryption a reload returns to the old release and undoes this upgrade. Do not reload it unless you mean that" |
| Any other change to 25.2.1 or later | The router **tries to boot the new release**, not the old one | "A reload may not return the old release; go back with install replace of the previous image" |

- Transactional rollback was removed in 25.2.1 and is supported again from
  25.4.1, only on platforms with disk encryption. A later section of the guide,
  on encrypted images, says a reload before commit returns to the last committed
  image without naming that limit; the stricter rule is used here.
- **Unconfirmed:** how to read from the router that it has disk encryption (the
  platform part of the third row), and whether ASR 9000 and NCS 5500 follow the
  8000 rules from 25.2.1.

**A failed or unexpected reload during the install.** The router recovers to the
old software by itself only when both releases are below 25.2.1, and in the
transactional case above. The 8000 guide's caveat CSCwq98264, listed for 25.2.1
and 25.3.1, says there is "no automatic recovery back to start software if
unexpected reload occurs during install". The guide's caveat tables for those
releases list it for downgrades as well as upgrades, including downgrades to
releases below 25.2.1. For every other change from or to 25.2.1 or later,
upgrade or downgrade:

- **Back on the target:** Plexus cannot tell this reload from the planned one. It
  runs every check in Verify and the comparison, logs
  `show install history last transaction verbose` for the operator, and reads
  the install state. Anything unread holds the device (or, if already committed,
  fails it). The operator reads that history before clicking Commit.
- **Not back within the wait:** the device fails with "The router did not come
  back. After this release change it may not recover by itself: check it on the
  console". Plexus sends nothing more. The operator recovers it by hand, with
  PXE or USB if it cannot boot.
- **Back on the old release:** the device fails, as for any release.

**Going back** after a commit is a new campaign with the previous ISO. On a Cisco
8000 that downgrade commits itself and cannot be rolled back (above, except when
both releases are 25.4.1 or later), so Hold before commit cannot be used on it.
The guide also says a downgrade loses the Type 6 master key and configuration
history, needs crypto keys and certificates made again, and across the
encryption boundary erases `harddisk:`. Plexus says this in a `warn` before the
downgrade. From 25.2.1 `install rollback` is not supported for release changes.
The previous ISO should be copied somewhere off `harddisk:` as well.

**Cancel** on a held device sends nothing and logs the text for its row. There is
no timer, so the router stays on the new release until a reload.

## Stacks and HA pairs

IOS-XR has no IOS-XE style switch stack. The cases are:

- **Dual route processors.** `show platform` lists `RP(Active)` and
  `RP(Standby)`, and `show redundancy summary` lists each pair with
  `Node Ready` and the NSR state. Before Activate, a standby that is present
  must be ready. `allow_degraded_chassis` overrides, as today. After the reload
  it must be ready again before the snapshot. Which RP is active may move and is
  not a failure. `parse_redundancy_state` returns the same dict shape as
  IOS-XE's. NSR not ready is a `warn`.
- **Both RPs reload.** One `install replace` upgrades the whole router, so
  traffic stops. **Unconfirmed:** that no release upgrades the RPs in turn.
  Plexus promises no hitless upgrade.
- **Multi-chassis clusters and multi-SDR.** Refused, see below.
  **Unconfirmed:** their upgrade steps.
- **Two routers as a redundant pair** (HSRP, VRRP, multi-chassis bundles).
  Plexus does not know they are a pair. The operator puts them in separate
  campaigns or runs Activate on one at a time, and the `fhrp` area shows what
  did not come back.

## Snapshot commands

Added to `CISCO_XR.state`. Each command already passes the `CISCO_XR` allow list
by prefix. "Reads today" commands are unchanged.

| Area | Commands | Items | State |
|---|---|---|---|
| `routes` | `show route summary`, `show route`, `show route vrf all` | As today | Reads today |
| `neighbors` | `show bgp all all summary`, `show bgp vrf all summary`, `show ospf neighbor`, `show ospf vrf all neighbor`, `show isis adjacency` | As today | Reads today |
| `interfaces` | `show interfaces description` | As today | Reads today |
| `arp` | `show arp vrf all` | Count, not judged by the upgrade rule | Reads today |
| `port_channels` | `show bundle` | `Bundle-Ether1` -> state and members with their state | New parser |
| `cdp_lldp` | `show cdp neighbors`, `show lldp neighbors` | As on IOS-XE | New or extended parser |
| `fhrp` | `show hsrp brief`, `show vrrp brief` | As on IOS-XE | New parser |
| `modules` | `show platform` | `0/0/CPU0` -> type and state | New parser |
| `stack` | `show redundancy summary` | `0/RP0` pair -> ready or not (the active one is left out) | New parser |
| `environment` | `show environment` | Supplies and fans | **Unconfirmed** output |
| `mac`, `stp`, `trunks`, `vlans`, `poe`, `err_disabled` | none | `absent` | Not filled: routed platform |

`show l2vpn bridge-domain` could later fill a layer 2 area. It is not used here.
**Unconfirmed:** no parser has been checked against output captured from a router,
and the test data is hand written with invented names and `192.0.2.0/24`
addresses. They were compared with the samples and descriptions in Cisco's
command references and troubleshooting guides and with the command templates of
`ntc-templates`. An area without a parser is left out of the map and reads
`absent`, never a guessed result.

`UPGRADE_STATE_RULE` applies unchanged. If the before snapshot reads nothing, the
device fails before the reload.

## Refusals

| When | Refused with |
|---|---|
| The file is not an `.iso`, or has no release in its name | "IOS-XR upgrades need an ISO or golden ISO with the release in its name" |
| `show version` says the router is not 64-bit IOS XR, or is below 6.5.2 | "This release is too old for install replace; upgrade it by hand". **Unconfirmed:** how to tell 32-bit from 64-bit; the release check alone applies until then |
| A plain ISO (not a GISO) while the router has optional packages | "The ISO holds no optional packages; build a golden ISO". Until the package lists can be compared, a file name with `mini` or without `golden`/`giso` gives a `warn`, and the 8000 `x64` base ISO is allowed |
| Multi-chassis cluster (nodes of more than one rack in `show platform`) or more than one SDR | "Upgrade this system by hand". **Unconfirmed:** detection; multi-rack 8000 systems are included |
| A request is running (`show install request`) | "Another install is running on the router" |
| Active software differs from committed | "An install is left open on the router; commit it or reload first". `commit_pending_install` commits it only when the open software is what is running |
| `rootfs:` over 92 % or not enough space | The sizes read |
| MD5 differs | Both values |
| Hold before commit, on a Cisco 8000 change that commits itself | "This upgrade commits itself and cannot be held: ..." |
| A standby RP not ready, or a node not running | "Chassis not healthy: ..." (`allow_degraded_chassis` overrides) |
| `issu` is set | "ISSU not supported on cisco_xr; disable the ISSU option or use a full reload" |

## Cases that cut across the steps

| Case | Handling |
|---|---|
| Plexus restarts during the copy | Netmiko and the MD5 check find a partial file; it is copied again |
| Plexus restarts while the router is installing | The next Activate sees a running request and refuses; after the reload it takes the "already on target" path, which holds an open install and never commits it |
| Plexus restarts while held or committing | As in the state verification design |
| Someone else's staged or open install | Refused, never removed or committed by Plexus |
| Campaigns saved with `dest_path: flash:` or an `install add` prestage result | `cisco_xr` ignores `flash:`; an old `staged` result does not skip any check |
| A command or netmiko class is missing | The area reads `absent`; a missing install command fails the device with the router's text; without netmiko the route answers 500 as today |

## Test plan

Fake connections and canned output with invented names and `192.0.2.0/24`
addresses. Local runs cover these files; the full suite is CI's.

**`tests/test_upgrade_driver_cisco_iosxr.py`**
- The activate command is `install replace /harddisk:/<file> noprompt`, without
  `commit`; ISSU raises; prestage is not discrete; commit hold is supported.
- `parse_install_state`: active equals committed, differs, unreadable.
- `parse_redundancy_state`: ready pair, standby not ready, single RP, timestamps
  above the output.

**`tests/test_upgrades_cisco_iosxr.py`** and the driver's test file
- Releases: `7.11.2` is not on `7.11.21`; same release with another label runs.
- Storage: rootfs at 93 %, too little `harddisk:`, unreadable `show media`.
- `show md5 file` with a timestamp line: match and mismatch; no `verify /md5`.
- Each row of "Refusals", with no `install replace` sent.
- A request that fails during the poll; a reload that ends on the old release.
- Open install with hold on: held, `commit_deadline` NULL. Hold off and passed:
  `install commit`, then committed equals active.
- Router already committed: passed is verified with the `warn`; failed is failed
  with no Commit button and no `install commit`.
- Self-commit gate on a Cisco 8000 model: 24.1.2 to 25.2.1 with hold on is
  refused and no `install replace` is sent; with hold off it warns and goes on;
  a downgrade below 25.4.1 with hold on is refused; 25.2.1 to 25.3.1 passes the
  gate; an unreadable model counts as 8000.
- Rollback text for each row: 24.1.2 to 24.4.2, 24.4.2 to 25.2.1, 25.2.1 to
  25.4.1 (may not return) and 25.4.1 to a later release (returns, with the
  "do not reload" warning).
- From or to 25.2.1 or later: a router that never returns gets the console text,
  on 24.4.2 to 25.2.1 and on the downgrade 25.2.1 to 24.4.2; one back on the
  target with an unreadable install state is held.
- Interrupted activate with an open install holds.

**`tests/test_device_state.py`**: each new XR parser; `mac` and the switching
areas are `absent`; every `CISCO_XR.state` command passes `allows`.

**Lab, before release:** one single-RP and one dual-RP router, a release below
25.2.1 and one at or above it. Capture every output above, try a reload of an
uncommitted install in both, and remove each **Unconfirmed** mark or keep its
fallback.
