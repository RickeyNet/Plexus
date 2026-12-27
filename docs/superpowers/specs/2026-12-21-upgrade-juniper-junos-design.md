# Upgrading Juniper Junos devices with the upgrade tool

Status: Prestage, Transfer, Check status, Activate and Verify are built. The design calls were made by the assistant under the
"fewer questions, just build" rule and have not been reviewed by the owner.

Applies to device type `juniper_junos`. It builds on
[2026-12-21-upgrade-state-verification-design.md](2026-12-21-upgrade-state-verification-design.md)
(state snapshot before Activate, comparison after the reboot, **Hold before commit**).

Vendor pages were read on 2026-12-21. The vendor's documentation now redirects
to `networkingdocs.hpe.com`. Many pages lost their syntax boxes and sample
output when read, so **unconfirmed** marks every command form, option or output
shape that no page showed. An unconfirmed item must be checked on a lab device,
and its real output saved as a test fixture, before code depends on it.

## Why

The tool cannot upgrade a Junos device today:

- `_extract_version` and `_DOTTED_RELEASE` in `netcontrol/routes/upgrades.py`
  expect `x.y.z`. A Junos release (`23.4R2.13`) matches neither, so the current
  version is stored empty and the version check after the reload is skipped.
- Transfer sends `dir`, `dir ... | include bytes` and `verify /md5`;
  `_SAFE_DEST_PATH_RE` refuses `/var/tmp/`; `_transfer_image` appends `:` to the
  destination. An unread free-space figure passes the space check.
- Prestage sends Cisco commands (`show processes cpu`, `write memory`,
  `install remove inactive`).
- `JuniperJunosDriver.upgrade_activate_commands` always sends `no-validate`.

What `netcontrol/drivers/juniper_junos.py` already has and keeps: the config
capture and serial-number commands, `show_commands.JUNIPER_JUNOS`, an empty
`upgrade_commit_command()`, `upgrade_has_discrete_prestage()` False and a refusal
of `issu=True`.

## Platforms and image names

| Platform | Package name starts with | First slice |
|---|---|---|
| EX switches, standalone or Virtual Chassis | `jinstall-ex`, `junos-install` (EX4100, EX9200), `junos-arm-32` (EX2300 and EX3400 only) | Supported |
| QFX switches, standalone or Virtual Chassis | `jinstall`, `junos-install` (exact QFX prefixes **unconfirmed**) | Supported |
| MX and other routers with one routing engine | `jinstall`, `junos-install` | Supported |
| SRX firewalls, not clustered | `junos-srxsme` (23.4R1 and earlier), `junos-install-srsxme` (24.4R1 and later, spelled so on the vendor page), `junos-install` | Supported; SRX300 series to 24.4R1 has its own rule |
| VM host platforms | `junos-vmhost-install` | Refused (needs `request vmhost software add`), by model, or by routing engine where a chassis takes either kind |
| Junos OS Evolved | `junos-evo-install-...-EVO` | Refused |

**Release format.** The vendor writes releases as `m.nZb.s`: main release,
minor release, type letter (`R`, `B`, `I`, `S`, `X`), build and spin, such as
`24.2R1.13`. Service releases are also written `23.4R2-S4.11`, and X releases
carry a `-D` part that tells one release from another, such as `15.1X49-D75.5`
and `15.1X49-D100.6` (both forms **unconfirmed**: not on the page read). One
helper, `junos_release(text)`, in the driver matches
`\d+\.\d+(X\d+-D\d+|[RBIS]\d+(-S\d+)?)(\.\d+)?(-EVO)?(?![-.]?[A-Z]?\d)`,
ignoring case. The last group stops a release being cut short: an X release with
no `-D` part, or a release followed by a further number this pattern does not
know, gives no release.

- **From the file:** `junos-install-ex-x86-64-23.4R2.13.tgz` gives `23.4R2.13`.
  The driver gets `parse_image_version(name)`; the default stays
  `_extract_version`. A Junos image whose name gives no release is refused.
- **From `show version`:** `netcontrol/drivers/show_version.py` already reads the
  `Junos:` line (older output: `JUNOS ... [release]`), plus `Model:` and
  `Hostname:`. `_detect_model` must ask the driver whether a version is a
  release instead of applying `_DOTTED_RELEASE`.
- **Matching:** whole release, case-insensitive, never a substring:
  `23.4R2` must not match `23.4R2-S4.11`.
- The image map keeps matching the model (`EX4300-48T`). A package prefix that
  cannot belong to the model (`jinstall-ex` on an SRX) is refused.

## Storage check

- Command: `show system storage`. Columns: Filesystem, Size, Used, Avail,
  Capacity, Mounted on. Take **Avail** of the file system that holds `/var/tmp`
  (which mount that is on each platform, and the unit suffixes, are
  **unconfirmed**).
- On a Virtual Chassis each member needs room. `show system storage all-members`
  is documented for EX4200 and MX only; on other switches it is **unconfirmed**.
- Room needed: 2.2 times the package size (1.1 when the file is already there).
  This is Plexus's own margin; the vendor pages give no figure.
- A free-space figure that cannot be read **fails** the device.

## Transfer and image check

1. Destination is `/var/tmp/`, from the driver (`upgrade_default_dest_path()`),
   which also validates it. Only `/var/tmp/` is accepted. The `flash:` default
   of the campaign form is ignored for Junos.
2. Copy with netmiko's `file_transfer` (SCP), with `file_system="/var/tmp"` and no
   added colon. netmiko's Junos class opens a shell (`/bin/df`, `/bin/ls`) before
   copying, so the campaign account needs shell access; if it is refused the
   device fails with that reason.
3. Checksum: `file checksum md5 /var/tmp/<package>`, compared with the image's
   stored MD5. The same command decides whether the file is already there. Its
   output shape is **unconfirmed** for MD5 (the SHA-256 form prints
   `SHA256 (path) = hex`). `skip_md5` skips the
   comparison after a copy, not the one that decides whether the file is already
   there: a cut-off copy must be copied again.
4. Configuration check: `request system software validate /var/tmp/<package>`.
   A failure fails Transfer with the device's text. Exact syntax and the success
   and failure text are **unconfirmed**. It is skipped, with a `warn`, for the
   release boundary under "Activate and reload" and for the SRX300-series move to
   24.4R1 described there.

Transfer never sends `request system software add`.

## Check status

Sends reads only: no copy, cleanup, validation or install.

- On the target: marked done only when no Activate run here is still to be
  verified and every Virtual Chassis member shows the release. Otherwise it says
  to run Verify, or names the member.
- On the old release while a cut-off Activate may still be installing: the
  checkmark is kept.
- Else the refusals, then `file checksum md5` against the server copy. The
  package counts as transferred only when Transfer finished (its last step is the
  device's configuration check) or the move has no such check.

## Prestage

In order, each on the driver's surface so the route does not branch on the type:

1. Connect, `show version`, resolve the target image.
2. Refusal checks (see "Refusals").
3. Health: `show chassis alarms`, `show system alarms`,
   `show chassis routing-engine` (CPU and memory), and on a Virtual Chassis
   `show virtual-chassis`. A major alarm or a `NotPrsnt` member fails it;
   `skip_health_check` skips only this step. Alarm output is **unconfirmed**.
4. Back up the config (`show configuration | display set`). There is no
   `write memory`: the committed configuration is already persistent.
5. Clean storage: `request system storage cleanup dry-run` (the list goes in the
   device log; a dry run still rotates logs), then
   `request system storage cleanup no-confirm` (17.3R1 and later). On a release
   without `no-confirm`, skip cleanup with a `warn`. It deletes files, so the
   event says so. On a Virtual Chassis, `all-members` cleans the primary only and
   the other members are not cleaned in this slice.
   The vendor page's sample output (7.4R1 packages) shows cleanup proposing two
   install packages in `/var/sw/pkg` and a file in `/var/tmp/` for deletion.
   The page does not say whether, on current releases, the list includes the
   package rollback needs or an install package copied to `/var/tmp/`
   (**unconfirmed**). So Plexus reads the dry-run list, files and directories,
   before it cleans. If the list would delete the target package,
   anything in `/var/sw/pkg`, or a directory holding either, `no-confirm` is not
   sent and cleanup is skipped with a `warn` that
   names the entry. It is also skipped with a `warn` if the list cannot be read.
   The sample's layout: optionally `Currently rotating log files, please wait.`
   and `This operation can take up to a minute.`, then `List of files to
   delete:`, a `Size Date Name` header and one row per file ending in its full
   path. The page also names `Directory to delete:`; how its rows look, and
   whether current releases differ from the sample, are **unconfirmed**.
6. Optional, campaign option **Copy to alternate partition first** (off by
   default), EX switches only: `request system snapshot slice alternate`, with
   `all-members` on a Virtual Chassis. This copies the running (old) release to
   the alternate slice as a fallback and overwrites what was there. The syntax
   comes from an older reference page; some platforms have no snapshot (QFX5110,
   QFX5200, QFX10000, EX4650, QFabric) and a user report says EX4600 and
   EX4300-MP lost the command in 21.4R3. A rejected command fails Prestage.
   `show system snapshot media internal` confirms the result (output
   **unconfirmed**). The command can run for many minutes (read timeout
   **unconfirmed**). A device already on the target skips it with a `warn`: the
   copy would replace the old release, which is the fallback.

## Activate and reload

Order, following the verification design: connect, gates (refusals, package
present and checksum, chassis health), **snapshot before and config backup**,
install and reboot, wait offline, wait for SSH.

The command is one line:

```
request system software add /var/tmp/<package> reboot
```

- Add and reboot stay together so Plexus never leaves a package installed and
  waiting for some later reboot.
- Validation is the vendor's default when the release changes and the vendor
  recommends it, so `no-validate` is no longer sent by default. It is added, with
  a `warn`, when the running release is below `21.2R1` and the target is `21.2R1`
  or later, where the vendor says plain `validate` cannot be used
  (which platforms this applies to is **unconfirmed**).
- A QFX crossing that boundary is sent the same
  `request system software add /var/tmp/<package> no-validate reboot`. The
  vendor's QFX syntax lists neither `validate` nor `no-validate`, and its QFX
  install guide does not cover the boundary; the choice rests on the command
  page's 21.2R1 text, which is not limited to a platform. That a QFX accepts
  `no-validate` is **unconfirmed**. If it is rejected, the device fails, and
  Plexus does not retry without it.
- `no-copy`, `unlink`, `force` and `best-effort-load` are not sent, except
  `no-copy` in the SRX300-series case below.
- Whether any confirmation prompt appears is **unconfirmed**. An unknown prompt
  is never answered: the device fails and the session is closed.
- The reply is read for up to the activate budget. The driver supplies the
  failure patterns (the IOS `_install_reply_failure` ones do not fit). The exact
  Junos failure text is **unconfirmed**, so an output that returns to the prompt
  without the device going offline is a failure whatever it says.
- Installation takes about 5 to 10 minutes on one routing engine; dual-engine
  validation about 15. Default wait for SSH: 30 minutes, 45 for a Virtual
  Chassis (Plexus's figures).
- A dropped session is expected. Never power cycle a slow device.

**SRX300, SRX320, SRX340, SRX345 and SRX380 to 24.4R1.** The model is matched
exactly (an SRX3400 or SRX3600 is not one of them). A service release of 24.4R1
counts as 24.4R1.

| Running release | Target | What Plexus does |
|---|---|---|
| exactly `23.4R2-S3` or `24.2R2` | 24.4R1 | `request system software add /var/tmp/<package> no-copy no-validate reboot`. Transfer does not run `request system software validate` and Activate emits a `warn`: the configuration is not checked against the new release, and these models cannot roll back from 24.4R1 with the rollback command |
| any other release below 24.4R1 | 24.4R1 | Refused: move to 23.4R2-S3 or 24.2R2 first. The vendor page names a command for those two only |
| any release below 24.4R1 | later than 24.4R1 | Refused: the vendor page does not say which command applies (**unconfirmed**) |
| 24.4R1 or later | later | The normal command and validation (**unconfirmed** on these models) |

The package must be the `junos-install-srsxme` one. Verify is unchanged.

**Cut off partway.** If Plexus restarts during Activate, the device is left
`activate_status="running"`. On the next Activate:

- Running the target: do **not** mark it done. Read the state now, compare it
  with the stored before snapshot and apply "Verify". With no stored snapshot,
  fail with "not compared".
- Running the old release: the install may still be running on the device, and
  no confirmed command shows that. Wait out the reboot budget from the stored
  `started_at` before anything is sent; then start again from the gates.

Prestage and Transfer on the old release fail until that budget has passed, and
send nothing that changes the device. No other phase overwrites `started_at` of
a cut-off Activate, so the wait does not start over.

## Verify

1. `show version`: the release equals the target. On a Virtual Chassis every
   member reports it (`show version all-members` is documented for EX4200 and MX;
   **unconfirmed** elsewhere).
2. Chassis: every Virtual Chassis member that was `Prsnt` is `Prsnt` again; every
   FPC, power supply and fan that was good is good; no new major alarm.
3. State comparison with `UPGRADE_STATE_RULE`, retried while anything is settling
   (up to `state_settle_wait`). There is no auto-abort timer, so the wait is not
   halved against one.

Pass: `state_verdict="passed"`, device verified. Fail: `verify_status="failed"`
with the reasons and the sentence "This platform committed the new release
during the activate". Nothing rolls back on its own.

## Commit or confirm: what Hold before commit means here

Junos has no software commit: once it boots the new package, that is the release
the device runs. `commit` and `commit confirmed` act on configuration, not
software, and must not be offered as a substitute.

So, as the verification design requires for platforms with an empty
`upgrade_commit_command()`:

- Hold before commit is ignored, with a `warn`: "This platform commits during the
  activate; there is nothing to hold".
- No device is ever `awaiting_commit`; no Commit button and no timer.
- A failed or unread comparison fails the device.
- `upgrade_supports_commit_hold()` stays False. Holding between install and
  reboot is not offered: it would leave a pending package that any reboot applies.

## Rollback

Plexus sends no rollback in this slice. A failed device's message points to the
manual steps:

1. `request system software rollback`, then `request system reboot`. It returns
   to the last successfully installed package before the latest add or delete,
   from `/var/sw/pkg`. The change takes effect at the reboot. A `reboot` option
   exists from 12.3 but not on QFX5100.
2. Variants: EX4200 and MX Virtual Chassis take `member`, `all-members` or
   `local`. A dual-root SRX switches to the other root. SRX300, 320, 340, 345 and
   380 cannot roll back from 24.4R1: install the older package as a downgrade.
   QFX3500 and QFX3600 in a mixed Virtual Chassis do not use the alternate
   partition. Evolved names an image: `show system software list`, then
   `request system software rollback <package-name>`.
3. If the device cannot run the current slice, `request system reboot slice
   alternate` boots the other one (EX and QFX). It holds the old release only if
   it was copied there before the upgrade, and it stops doing so once someone
   snapshots the new release onto it.

The vendor's dual-engine procedure ends with a snapshot and warns that the
previous release cannot be returned to afterwards. **Plexus never snapshots
after an upgrade**; that stays the operator's decision.

## Stacks and HA pairs

**GRES, NSR and nonstop bridging (refused on every platform).** The vendor's
software-add page says that with `graceful-switchover` enabled, `request system
software add` shows an error that only in-service upgrades are supported: remove
GRES first or use ISSU. It also says `validate` only works without GRES. Whether
this applies to EX and QFX Virtual Chassis, where GRES is often configured, is
**unconfirmed**, so Plexus takes the safe reading and refuses them too.

- Read before anything changes, from `show configuration | display set` (the
  command the driver already uses for backups): any `set` line holding
  `chassis redundancy graceful-switchover`, `routing-options nonstop-routing` or
  `protocols layer2-control nonstop-bridging`, including inside a configuration
  group. A line that has a matching `deactivate` line does not count. A group
  that is not applied still refuses (the safe side).
- A configuration that cannot be read refuses the device.
- `show system switchover` also reports GRES, but its output on a Virtual Chassis
  is **unconfirmed**, so it is not the gate.
- Plexus never removes these statements. The operator does, and puts them back
  after the upgrade. A lab check may later show that stacks can be allowed.

**EX and QFX Virtual Chassis (supported without GRES or NSR, full reload).** One session to the
primary; all members reload, so the whole stack is off the network. That the add
on the primary upgrades every member is **unconfirmed** (the command page
documents no `all-members` option), which is why Verify checks each member.
`show virtual-chassis` gives `Prsnt`/`NotPrsnt` and the roles Primary, Backup and
Linecard (older releases print Master). A change of primary is not a loss.

**Nonstop software upgrade (refused).** `request system software
nonstop-upgrade` needs GRES, NSR where supported and, with two members,
`no-split-detection`. It cannot downgrade or roll back, and supported
release pairs differ per platform.

**Dual routing engines (refused).** The vendor's manual procedure disables GRES,
NSR, nonstop bridging and engine redundancy, installs on the backup, switches
with `request chassis routing-engine master`, installs on the other, restores the
configuration and switches back. A plain install does not work properly with GRES
or NSR on. That sequence edits the configuration and needs both engines tracked,
which the tool does not do.

**Unified ISSU (refused).** `request system software in-service-upgrade
<package> reboot`, on two engines running the same release, with
`graceful-switchover`, `nonstop-routing` and `commit synchronize`; checked with
`show system switchover`, `show task replication` and
`request system software validate in-service-upgrade`; watched with
`show chassis in-service-upgrade`. A later slice would start from these.

**SRX chassis cluster (refused).** It has its own ISSU and in-band procedures;
one session cannot verify both nodes.

**MX Virtual Chassis, QFabric, Junos Fusion (refused).**

## Snapshot commands

Junos fills the base areas today: routes (`show route summary`, `show route`),
neighbors (`show bgp summary`, `show ospf neighbor`, `show isis adjacency`),
interfaces (`show interfaces terse`), MAC (`show ethernet-switching table`) and
ARP (`show arp no-resolve`). The new areas go into
`show_commands.JUNIPER_JUNOS.state`, each with its own Junos parser in
`netcontrol/device_state.py`; the IOS parsers are not reused on Junos text.
None of the output shapes below is confirmed.

| Area | Command | Item -> text | Allow list / command status |
|---|---|---|---|
| `stp` | `show spanning-tree bridge`, `show spanning-tree interface` | root per instance; port role and state | allowed already |
| `trunks` | `show ethernet-switching interfaces` | port -> VLANs and forwarding state | add; newer releases may use the singular `interface`, **unconfirmed** |
| `port_channels` | `show lacp interfaces` | `ae0` member -> LACP state | allowed already |
| `modules` | `show chassis fpc` | `fpc 0` -> state | add; **unconfirmed** |
| `stack` | `show virtual-chassis` | `member 1` -> status and role | allowed already |
| `environment` | `show chassis environment` | supply and fan -> status | allowed already |
| `cdp_lldp` | `show lldp neighbors` (no CDP) | `lldp ge-0/0/47` -> neighbor and port | allowed already |
| `fhrp` | `show vrrp summary` | interface and group -> state and address | under `show vrrp`; no HSRP |
| `vlans` | `show vlans` | tag -> name | allowed already |
| `poe` | `show poe interface` | port -> oper status (`ON`, `OFF`, `FAULT`) and class; watts left out | add |
| `err_disabled` | none | left `absent`, so not compared | no confirmed equivalent |

A command the device rejects leaves its area `absent`, using Junos's own
rejection text (`unknown command`, `syntax error`) in `command_rejected`. A test
asserts every `state` command passes `allows`.

## Refusals

Checked at Prestage, Transfer and again at Activate, before anything changes. No
campaign option overrides them.

| Refused | Message says |
|---|---|
| GRES, NSR or nonstop bridging configured, or a configuration that cannot be read | remove them before the upgrade, or upgrade by hand with an in-service upgrade |
| SRX300-series move to 24.4R1 or later from a release the vendor page gives no command for | upgrade to 23.4R2-S3 or 24.2R2 first, or pick 24.4R1 |
| Two routing engines (`show chassis routing-engine` lists two slots on one chassis, not one per Virtual Chassis member) | upgrade by the vendor's dual-engine procedure |
| SRX chassis cluster (`show chassis cluster status` reports a cluster) | clusters are not supported |
| Junos OS Evolved (`-EVO` release) | not supported |
| VM host package or platform | not supported |
| ISSU campaign option | in-service upgrade is not supported for Junos |
| MX Virtual Chassis, QFabric, Junos Fusion | not supported |
| Package name with no release, or a prefix that cannot fit the model | pick the right image |
| Virtual Chassis member `NotPrsnt` | restore the member first |
| Downgrade | Plexus does not downgrade Junos in this slice |

If the engine count, cluster state or platform cannot be read, the device is
refused. How each is told apart in real output is **unconfirmed**.

**Other people's work on the device** (a pending software add, uncommitted
configuration edits, a pending `commit confirmed`): no confirmed command reads
these, so the tool cannot detect them yet. A reboot can discard or apply them.
The campaign guide must say so, and lab checks should settle the commands.

## Test plan

Local runs cover only these files; the full suite is left to CI. Fixtures use
invented names (`lab-sw-01`) and `192.0.2.0/24` addresses.

- `tests/test_drivers.py`: `junos_release` and `parse_image_version` for `R`,
  `-S`, `X…-D` and `-EVO` names and a name with none; two X releases that differ
  only in the `-D` part are not the same; an X release without it gives none; exact match (`23.4R2` against
  `23.4R2-S4.11`); the activate command with and without `no-validate`; the
  destination path check; `issu=True` raises.
- `tests/test_device_state_areas.py`: each Junos area parsed from lab-captured
  output, noise ignored, a loss judged, a rejected command `absent`, every state
  command passing `allows`.
- `tests/test_upgrades_prestage.py`: Junos sends no Cisco command; the cleanup and
  snapshot commands; a rejected snapshot fails; no `cleanup no-confirm` is sent
  when the dry-run list names the target package, `/var/sw/pkg` or a directory
  holding either, or cannot be read.
- `tests/test_upgrades_transfer.py`: `/var/tmp` without a colon; MD5 match and
  mismatch; unreadable free space fails; no `software add` is sent.
- `tests/test_upgrades_activate_commit.py`: version checked and mismatched; Hold
  before commit warns and verifies; a failed comparison fails the device;
  interrupted Activate on the target is compared, on the old release waits.
- A new `tests/test_upgrades_junos_refusals.py`: every row of the refusal table,
  including unreadable output; nothing is sent after a refusal. For GRES, NSR and
  nonstop bridging: set directly, inside a group, deactivated (allowed), and a
  configuration that cannot be read; checked at Prestage, Transfer and Activate
  on a standalone device and a Virtual Chassis.
- SRX300 series to 24.4R1, in `tests/test_drivers.py` and
  `tests/test_upgrades_activate_commit.py`: from `23.4R2-S3` and `24.2R2` the
  command carries `no-copy no-validate`, Transfer skips validation and warns;
  another source release and a later target are refused; SRX3400 and other
  models get the normal command.
- `tests/test_upgrades_juniper_junos.py`: every phase on one device, Check status,
  and a whole campaign through the phase runner and the database.
- Docs in the implementation: `docs/upgrade-tool-guide.md`,
  `netcontrol/drivers/CLAUDE.md` if its rules change, and the changelog. The
  driver's comment that Junos cannot stage without activating is corrected.
- Before release, on lab devices: a standalone EX, a two-member Virtual Chassis
  with and without GRES, a QFX crossing 21.2R1, and an SRX300-series firewall,
  settling every **unconfirmed** item.

## Vendor pages read

All under `https://networkingdocs.hpe.com/documentation/us/en/software/junos/`
unless a full path is given.

- `cli-reference/topics/ref/command/`: `request-system-software-add.html`,
  `request-system-software-validate.html`, `request-system-reboot.html`,
  `request-system-storage-cleanup.html`, `show-system-storage.html`,
  `request-vmhost-software-add.html`, `show-version.html`,
  `show-chassis-hardware.html`, `show-chassis-routing-engine.html`,
  `show-virtual-chassis.html`, `show-poe-interface.html`
- `cli-reference/other-topics/other-command/request-system-software-rollback-security.html`
- `junos-install-upgrade/topics/topic-map/`: `install-software-on-routing-engines.html`,
  `software-install-and-upgrade-overview.html`, `backing-up-install-using-snapshot.html`,
  `upgrading-and-downgrading-to-upgraded-bsd.html`, `install-software-on-qfx.html`,
  `vm-host-overview.html`
- `junos-install-upgrade/junos-install-upgrade.pdf`
- `https://networkingdocs.hpe.com/documentation/us/en/hardware/mx960/mx240/topics/concept/routing-engine-m-mx-t-series-support-by-chassis.html`
- `junos-install-upgrade-evo/topics/topic-map/evo-install-software.html`,
  `junos-install-upgrade-evo/topics/task/evo-rollback-software.html`
- `high-availability/topics/topic-map/issu-performing.html`,
  `virtual-chassis-qfx/topics/concept/nssu-qfx-series.html`,
  `chassis-cluster-security-devices/topics/task/chassis-cluster-separate-device-upgrading.html`
- Older releases, under `/documentation/en_US/`:
  `junos/topics/concept/understanding-junos-freebsd-package-naming-ex2300-ex3400.html`,
  `junos12.2/.../request-system-snapshot.html`,
  `junos12.3/.../file-checksum-sha-256.html`,
  `junos12.3/.../show-system-snapshot.html`
