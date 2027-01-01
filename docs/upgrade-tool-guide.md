# Method of Procedure: Cisco Catalyst IOS-XE Software Upgrade (Plexus Upgrade Tool)

## Table of Contents

- [General Guidelines](#general-guidelines)
- [Introduction](#introduction)
- [Schedule & Key Resources](#schedule--key-resources)
- [Expected Time to Complete](#expected-time-to-complete)
- [Expected Impact](#expected-impact)
- [Self-Assessed Risk Level](#self-assessed-risk-level)
- [Glossary](#glossary)
- [Completed Pre-Work](#completed-pre-work)
  - [Document and Save Configurations - Before Change](#document-and-save-configurations---before-change)
- [Lab, Testing, Proof of Concept](#lab-testing-proof-of-concept)
- [Work](#work)
- [Roll Back / Backout](#roll-back--backout)
- [Diagrams](#diagrams)
  - [Logical Drawings](#logical-drawings)
  - [Physical System Drawings](#physical-system-drawings)
  - [Detailed Technical Drawings](#detailed-technical-drawings)
- [Appendices](#appendices)
- [Cisco NX-OS](#cisco-nx-os)
- [Cisco IOS-XR](#cisco-ios-xr)
- [Juniper Junos](#juniper-junos)
- [Cisco IOS](#cisco-ios)
- [Arista EOS](#arista-eos)
- [Aruba AOS-CX](#aruba-aos-cx)
- [Aruba AOS-Switch](#aruba-aos-switch)
- [Netgear ProSAFE](#netgear-prosafe)
- [APC Smart-UPS (Network Management Card)](#apc-smart-ups-network-management-card)
- [External Documentation](#external-documentation)

---

## General Guidelines

--- Do not remove or update this section. ---

This document is intended to explain complicated, technical changes that need to be made to the network environment. It is intended to share with non-technical users, or other personnel who need to be informed, but may not have a technical Networking skillset. Furthermore, this document is intended to be used by you during the change, in the middle of the night, when you're tired and not necessarily at the top of your game - so that you do not have to think too hard about what you're doing, how you're doing it, or what to do when it doesn't work.

Additionally - this document should be written in such a way, that anyone - from outside the team - could pick it up, grasp a general understanding of what we are doing, why we are doing it, and how to do it themselves.

Sections and instructions and examples on how to complete follow.

---

## Introduction

Cisco Catalyst switches run an operating system called IOS-XE. Like any software, it must be kept current to receive security fixes, bug fixes, and new features. Running outdated switch software exposes the business to known vulnerabilities and unsupported configurations.

This procedure upgrades the IOS-XE software on one or more Cisco Catalyst switches (9200, 9300, 9400, and 9600 series, including dual-supervisor chassis and StackWise Virtual pairs) using the staged upgrade tool built into Plexus. The tool uses Cisco's recommended install mode upgrade method and performs the same steps an engineer would do by hand, but consistently and with built-in safety checks.

The tool runs upgrades as **campaigns**: you pick a set of devices, map each hardware model to a software image, and then run four phases in order. The disruptive part is kept as small and as late as possible:

| Phase | What it does | Causes an outage? |
|---|---|---|
| Prestage | Backs up the config, saves it, and frees up flash storage | No |
| Transfer | Copies the new software image to the switch and unpacks it | No |
| Activate | Installs the new software and reboots the switch | Yes (switch reload) |
| Verify | Reconnects and confirms the new version is running | No |

Phases 1 and 2 can be run during business hours with no impact. Only Phase 3 needs a maintenance window. After Phase 3, the tool waits for the switch to come back, confirms the new version is running, and commits the install so it becomes permanent.

### Participants

| Name | Phone | Role | Note |
|---|---|---|---|
| | | Network Engineer | |
| | | | |

### Escalations

| Name | Phone | Role | Note |
|---|---|---|---|
| | | Manager, IT Networking | |
| | | | |
| Cisco TAC | 1-800-553-2447 | Vendor Support | Have the switch serial number and Smart Account ready |

---

## Schedule & Key Resources

| Resource | Location / Value |
|---|---|
| Upgrade tool | Plexus web UI: **Network → Software → Upgrades** |
| Software images | **Network → Software → Upgrades → Images** tab |
| Campaigns | **Network → Software → Upgrades → Campaigns** tab |
| Config backups | **Backups** tab inside the campaign (`backup_<hostname>_<timestamp>_campaign<id>.txt`) |
| Per-device logs | Click a device in the campaign's device table |
| Operation history | **Operation history** table inside the campaign |
| Device credential | A credential you own, or (admins only) the site-wide service credential in Settings |
| Jump host / workstation | |
| Console / OOB access | |
| Cisco Software Download | https://software.cisco.com/download/home |
| Maintenance window | |

---

## Expected Time to Complete

Times are per switch. Prestage and Transfer run against several devices at once (the **Parallel Workers** option, default 4, maximum 8). Activate also honours the worker count, so set it to 1 if only one device should be rebooting at any moment.

| Phase | Typical Duration | Notes |
|---|---|---|
| Pre-flight health check | Under a few minutes | Automatic during Prestage |
| Prestage | Varies | `install remove inactive` can be slow on switches with many old packages |
| Transfer (SCP) | 30 - 60 minutes | Depends on link speed and image size (roughly 400 - 900 MB) |
| MD5 verification and `install add` | Several minutes | Automatic after transfer |
| Activate (normal reload), fixed switch or stack | 5 - 15 minutes | Switch is down for this period |
| Activate (normal reload), 9400 / 9600 chassis | 15 - 40 minutes | Supervisors and every line card reload together. The first boot on a new release can also upgrade ROMMON, CPLD and line card firmware, which adds time. Chassis is down for this period. **Do not power cycle it** (see Step 3) |
| Activate (ISSU) | 20 - 45 minutes | Dual-sup / StackWise Virtual only. The chassis keeps forwarding |
| Post-upgrade verification and commit | Several minutes, up to 30 on a chassis | Always runs. The tool waits for the standby supervisor and every module, compares the switch state with the one before Activate, then commits, or waits for **Commit** when "Hold before commit" is on or the state differs |
| Total per switch (all phases) | Roughly 1 - 2 hours | Mostly transfer time |
| Total for this change | | Fill in based on switch count and strategy |

Recommended strategy: Run Prestage and Transfer during business hours the day before. Run Activate only during the maintenance window. This reduces the maintenance-window time to roughly 10 - 25 minutes per switch for a normal reload.

---

## Expected Impact

**Phases 1, 2, and 4 (Prestage, Transfer, Verify):** No user impact. The switch keeps running its current software. Network traffic is unaffected. The only observable effect is slightly higher CPU on the switch during the file copy, MD5 check, and package unpack.

**Phase 3 (Activate):** Full outage for every device connected to that switch while it reloads, typically 5 - 15 minutes for a fixed switch or stack and 15 - 40 minutes for a 9400 / 9600 chassis. This includes:

- All wired users, printers, phones, and cameras on that switch
- Wireless access points powered by or uplinked through that switch (and therefore the Wi-Fi they provide)
- Any downstream switches uplinked through it

For a switch stack, the entire stack reloads together. All members go down at once.

For a dual-supervisor chassis or StackWise Virtual pair with the **ISSU** option enabled, the standby reloads first, a switchover occurs, then the old active reloads. The chassis keeps forwarding throughout, but expect a brief interruption at switchover.

Sites / users affected by this change:

| Switch | Location | Users / Services Affected |
|---|---|---|
| | | |
| | | |
| | | |

After the reload, the switch returns with its exact prior configuration. No manual reconfiguration is expected.

---

## Self-Assessed Risk Level

**Risk Level:** ☐ Low ☐ Medium ☐ High (select one; default is Medium)

The procedure is well understood and Cisco's install-mode upgrade is the vendor-recommended method. The risk is rated Medium rather than Low because Phase 3 requires a reboot, which is inherently disruptive, and because a switch that fails to boot cannot be recovered remotely without console access.

Risk mitigations built into this procedure:

- Pre-flight health check fails the device and stops it there on any switch that is not healthy enough to upgrade.
- Running configuration is backed up before any change is made and is downloadable from the Backups tab. Prestage fails on a switch whose configuration could not be backed up or saved.
- The software image is MD5-verified after transfer, so a corrupt image is never installed.
- The unpacked packages are verified on flash after `install add`, and can be re-verified any time before the reload window.
- On redundant chassis, the standby supervisor must be STANDBY HOT before both Transfer and Activate. A cold or absent standby blocks the operation. "Skip health check" does not lift this; only the explicit **Allow a degraded chassis** option does.
- The boot variables are read with `show boot` in Prestage, in Check status and again in Activate, for every supervisor and stack member. The switch is not reloaded when the BOOT variable does not point at a `.conf` provisioning file, when manual boot is on, or when the configuration register would stop it at ROMMON or skip the startup-config.
- Every module is read with `show module` before the reload. A line card or supervisor that is not `ok`, a second supervisor that is installed but not acting as standby, or a 9400 / 9600 chassis with only one supervisor blocks Activate. A StackWise Virtual pair, with one supervisor in each chassis, is not counted as short of one.
- After the reload the tool does not commit until the chassis is whole again: the standby supervisor is back to STANDBY HOT, every module that was there before is back and `ok`, and every module runs the target version. If that does not happen in time, the commit is withheld and the device is marked failed with what is missing.
- Power supplies and fans are read in the pre-flight health check. A failed one fails the check.
- Free space is checked on the standby supervisor's flash as well as the active's, for the image plus its unpacked packages.
- Each switch's boot mode (INSTALL or BUNDLE) is read from `show version` in Prestage, before the Transfer copy, in Check status and in Activate, and shown in the campaign's **Mode** column. Stackable switches report it in the `show version` Mode table; a modular chassis (9400, 9600) has no such table, so the mode is taken from the `System image file` line (`packages.conf` is INSTALL, a `.bin` file is BUNDLE). A bundle-mode switch is stopped before any image is copied. Install mode is required for every upgrade the tool runs, ISSU included.
- The switch is not rebooted until the image is re-verified on flash and the boot-mode, redundancy and install-state gates pass. The install-state gate (IOS-XE) refuses to activate while an earlier install is left uncommitted, and when the target was never added. See Appendix F.
- Post-upgrade verification confirms the running version, then runs `install commit`, then re-reads the version to confirm nothing rolled back.
- Interactive confirmation is required before an immediate Activate.
- The previous software version remains on the switch and can be restored with a single command.

Residual risks (not mitigated by the tool):

- A switch that does not return after reload requires console or on-site access. The tool only sees SSH. It cannot tell a chassis that is still upgrading firmware from one that is hung, so the console is the only place to check before anyone touches power.
- Power cycling a switch while it boots a new release can corrupt a supervisor or line card. Nothing in the tool can prevent that.
- Hardware faults exposed by a reboot (failed power supply, bad flash) are outside the tool's control.
- If "Hold before commit" is on, or the switch state after the reload differs from the state before, the install is left uncommitted and the device shows "Waiting for Commit". The switch rolls back on its own timer unless someone clicks **Commit** (or commits on the switch) before it runs out. A Commit over a state difference needs a reason, which is logged.
- If the Plexus server is down when a scheduled reload window arrives, the reload does not run. The campaign is marked "Reload missed - reschedule" and nothing reloads out-of-window.

---

## Glossary

Try not to be too technical. However, as this is a technical MOP, sometimes acronyms are just too handy vs. typing out the words all the time, repetitively. If you use an acronym that anyone outside your team might not understand, include it below (in alphabetical order).

| Term | Meaning |
|---|---|
| Activate | The upgrade phase that installs the new software and reboots the switch. |
| Bundle Mode | The older IOS-XE upgrade method that boots from a single large file. The tool refuses to activate on devices in this mode. |
| Campaign | A named set of devices, an image map, a credential, and options that the tool upgrades together. |
| Commit | Making the newly installed software permanent. Until commit, the switch will roll back on its own timer. |
| Dual-sup | A chassis switch with two supervisor modules, one active and one standby. |
| Flash | The switch's internal storage where software images are kept. |
| Image Map | One row per hardware family: a model pattern and the image to install on devices matching it. |
| Install Mode | Cisco's recommended IOS-XE upgrade method. Software is unpacked into individual packages on flash. Supports rollback. |
| IOS-XE | The operating system that runs on Cisco Catalyst switches. |
| ISSU | In-Service Software Upgrade. Upgrades a dual-sup or StackWise Virtual pair one supervisor at a time so the chassis keeps forwarding. |
| MD5 | A checksum used to confirm a file was not corrupted during copy. |
| MOP | Method of Procedure. This document. |
| Prestage | The upgrade phase that backs up and saves the config and frees up flash space. No outage. |
| RFC | Request for Change. The formal change-control ticket. |
| SCP | Secure Copy Protocol. Used to copy the software image to the switch over SSH. |
| Service Credential | The site-wide device credential configured in Settings, used automatically when a campaign an admin created has no credential set. Another user's campaign must select one of that user's own credentials. Required for scheduled, unattended reloads. It signs in only to an inventory host whose address an admin set or confirmed (see [Shared credentials and confirmed addresses](#shared-credentials-and-confirmed-addresses)). |
| SSH | Secure Shell. Encrypted remote command-line access to the switch. |
| SSO | Stateful Switchover. The redundancy mode that lets the standby supervisor take over without dropping traffic. |
| Stack | Two or more physical switches joined to act as one logical switch. They upgrade and reboot together. |
| StackWise Virtual | Two chassis switches joined to act as one logical switch, similar to a stack but for larger platforms. |
| STANDBY HOT | The state a standby supervisor, or the standby switch of a stack, must be in for it to take over. A stack reports it in `show redundancy` too; the log then says "standby switch". The tool requires this before Transfer and Activate on redundant chassis. |
| TAC | Cisco Technical Assistance Center. Cisco's support organization. |
| Transfer | The upgrade phase that copies the new image to the switch and unpacks it. No outage. |
| Verify | The upgrade phase that reconnects to each device and confirms the running version matches the target. |

---

## Completed Pre-Work

Check each item off as it is completed. All items must be done before the maintenance window.

- ☐ Completed and submitted RFC for change in the change-control system: ______________________________
- ☐ Communicated upcoming upgrade and expected interruption to the appropriate team chat channels and site contacts.
- ☐ Confirmed you have a Plexus account with access to the **Network → Software → Upgrades** page (the `upgrades` feature).
- ☐ Confirmed a device credential with privileged EXEC access to every target switch, either one you own or the site-wide service credential in Settings.
- ☐ Downloaded the target IOS-XE image(s) from https://software.cisco.com/download/home (typically 400 - 900 MB; uploads are capped at 2 GB by default).
- ☐ Uploaded each image on the **Images** tab, keeping Cisco's original filename (see Appendix A).
- ☐ Recorded the Cisco-published MD5 for each image and confirmed it matches the MD5 shown in the Images table.
- ☐ Confirmed the auto-detected **Version** and **Model Pattern** on each image row are correct (9200 images match `9200`, 9300 and above match `9300`, and so on).
- ☐ Confirmed the target version is compatible with all hardware in scope (Cisco release notes).
- ☐ Confirmed every switch in scope is running in install mode. **Check status** (or Prestage) fills the campaign's **Mode** column; any switch showing BUNDLE must be converted before it can be upgraded.
- ☐ Confirmed SSH (port 22) and SCP are enabled on every switch (see Appendix B).
- ☐ Confirmed there is enough free space on `flash:` for the image plus its unpacked packages (about 2.2 times the image size), on the standby supervisor too.
- ☐ Confirmed with `show boot` that the BOOT variable is `packages.conf` and manual boot is `no` on every supervisor and stack member. Prestage and Check status report this.
- ☐ For a 9400 / 9600 chassis: confirmed with `show module` that every module is `ok` and both supervisors are listed.
- ☐ Created the campaign with only the in-scope devices, the correct image map, and reviewed options (see Appendix C).
- ☐ For dual-sup / StackWise Virtual: confirmed the standby is STANDBY HOT with `show redundancy`.
- ☐ Ran the Prestage phase during business hours and confirmed every device shows success.
- ☐ Ran the Transfer phase during business hours and reviewed each device log for MD5 verified and packages verified.
- ☐ Confirmed console or out-of-band access is available for every switch in scope, or that an on-site contact is available.
- ☐ Confirmed nobody else has a change scheduled on the same switches or sites during the window.
- ☐ If scheduling the reload: confirmed the campaign uses the service credential, or a credential that does not require an interactive session.

### Document and Save Configurations - Before Change

The Prestage phase does this automatically. For each switch it:

1. Retrieves the full `show running-config` and saves it under the campaign's **Backups** tab as `backup_<hostname>_<timestamp>_campaign<id>.txt`. For a switch that is in the inventory, the same capture (with `show running-config all`) is also stored in **Config Backups**, where backup search finds it
2. Runs `write memory` so the startup-config on the switch matches the running-config

Confirm a backup file exists for every switch before proceeding by opening the **Backups** tab in the campaign.

If Prestage was skipped, or you want a manual copy, run the following on each switch and save the output:

```
show running-config
show version
show install summary
show boot
show module
show switch          ! stacks only
show redundancy      ! dual-sup / StackWise Virtual only
show inventory
```

Record the current version for each switch so you know what "rolled back" looks like:

| Switch | Current Version (before) | Target Version (after) |
|---|---|---|
| | | |
| | | |
| | | |

---

## Lab, Testing, Proof of Concept

The tool supports the following platforms:

- Cisco Catalyst 9200 / 9200L
- Cisco Catalyst 9300 / 9300L
- Cisco Catalyst 9400 (including dual-supervisor chassis)
- Cisco Catalyst 9600 (including dual-supervisor chassis and StackWise Virtual pairs)
- Cisco Nexus 9000 in NX-OS mode, with steps of its own (see [Cisco NX-OS](#cisco-nx-os))

Before using a new target version or a new switch model in production, upgrade one lab or non-critical switch first. Create a separate campaign containing only that device and run all four phases. Confirm the lab switch returns on the expected version, that its configuration is intact, and that attached devices work normally. Record the result:

| Lab Switch | Model | From Version | To Version | Result | Date | Tested By |
|---|---|---|---|---|---|---|
| | | | | ☐ Pass ☐ Fail | | |

Cisco also publishes release notes and known-caveat lists for every IOS-XE release. Review them for the target version before the change.

---

## Work

All steps below are performed in the Plexus web UI under **Network → Software → Upgrades**. Open the campaign to see the **Upgrade steps** panel and the device table. Each step runs against **all campaign devices**, or only the devices you select in the table ("Steps apply to" shows the current target). Progress streams live into the per-device logs; click a device to see its full log.

### Step 0. Open the session and confirm the plan

1. Log in to Plexus and open **Network → Software → Upgrades → Campaigns**.
2. Open the campaign for this RFC and confirm the device list contains only the switches in this change.
3. Confirm the image map points at the image(s) named in the RFC and that each has the expected version and MD5.
4. Confirm the options are as intended. Turn on **Hold before commit** to look at each switch before it is committed.
5. Announce the start of the change in the team chat channel.

### Step 1. Prestage (no outage) - skip if already done in Pre-Work

Click **Run prestage**. On each device the tool:

1. Connects and detects the model and running version, then resolves the target image from the image map.
2. Reads the boot mode and shows it in the **Mode** column. A BUNDLE-mode switch fails Prestage here, because install-mode upgrades and ISSU cannot run on it.
3. Reads the boot variables (`show boot`) for every supervisor and stack member. Prestage fails when the BOOT variable is empty or points at a `.bin`, when manual boot is on, or when the configuration register would stop the switch at ROMMON or skip the startup-config. This check cannot be skipped.
4. Runs a pre-flight health check (skippable): CPU, memory, stack members, standby supervisor, module status (`show module`), power supplies and fans. A failed check fails the device and stops it there. A 9400 / 9600 chassis that shows only one supervisor is listed as a warning and does not fail the check; Activate blocks on it unless **Allow a degraded chassis** is on.
5. Backs up `show running-config` (downloadable later from the **Backups** tab, and stored in **Config Backups** for an inventory switch).
6. Saves the config (`write memory`).
7. Frees flash space with `install remove inactive`.

**What you will see, per device:** model and version detected, image resolved, boot variables, health check result, backup saved, config saved, inactive packages removed.

A device whose config could not be backed up or saved, for example because the session dropped, fails Prestage at that point, and nothing is removed from its flash. Only **Skip config backup** lets Prestage finish without a backup; the save has no such option.

**If it fails:** The most common cause is a health-check failure or "No image map match for model". Open the device log for the specific warnings. Do not upgrade an unhealthy switch. Fix the cause, tick the devices that failed and click **Run prestage** again.

### Step 2. Transfer (no outage, slow) - skip if already done in Pre-Work

Click **Run transfer**. On each device the tool:

1. Checks free space on `flash:`. The switch needs room for the image and for the packages `install add` unpacks from it: 2.2 times the image size, or 1.1 times when the image is already on flash.
2. Reads the switch's TCP and SSH receive windows and logs a warning when they will slow the copy (see Appendix B). The transfer continues either way and no configuration is changed.
3. Copies the image via SCP (30 - 60 minutes per device is normal).
4. Verifies the on-device MD5 against the uploaded image (skippable).
5. Runs `install add` to unpack the image, and verifies the unpacked packages. Before `install add` it reads `show install summary` (IOS-XE). If an earlier install is still uncommitted it logs a warning, because Activate will be refused until that install is closed. The transfer itself goes on.

**Dual-sup / StackWise Virtual:** before `install add`, the standby supervisor must be **STANDBY HOT**. If it isn't, the transfer is refused (with **Allow a degraded chassis** enabled it is only a warning; "Skip health check" does not change it). This is because `install add` silently skips syncing packages to a cold or absent standby and the problem would otherwise only surface at Activate time. The tool also reads free space on the standby supervisor's flash and refuses the transfer when the packages would not fit there. Timeouts are automatically widened for redundant chassis.

**What you will see, per device:** flash free space, a live progress bar in the device's Status cell (percent, MB sent, rate, ETA), MD5 verified, `install add` output, packages verified.

**If it fails:** See Appendix E. Use **Retry failed (N)** to re-run only the devices that failed.

**Check status (read-only):** the **Check status** button next to "Upgrade steps" reconnects to each selected device and resets its checkmarks from what is actually on the switch. Nothing is copied, installed or reloaded. Use it when time has passed between Transfer and the reload window, or when checkmarks look wrong.

| What the switch shows | Result |
|---|---|
| Already running the target version | Every step is marked done |
| Running the target version, but it was never committed | Transfer is marked failed with "not committed". Run **Activate**, then **Commit** with a reason (no reload), or run `install commit` on the switch |
| An earlier install is still uncommitted (another version in state U, or a package in state D) | Transfer is marked failed with the same message Activate gives (see Appendix E). With **Commit a pending install before activating** on, when the uncommitted version is the running one, it is only a warning |
| Image on flash, MD5 matches the server copy, `install add` artifacts present | Transfer is marked done, ready to activate |
| Image on flash and complete, but not expanded | Transfer is marked failed. **Retry failed** finishes `install add` without re-copying the image |
| Image on flash but MD5 mismatch (partial/corrupt copy) | Transfer is marked failed. **Retry failed** re-copies it |
| Image not on flash | Transfer is left pending |
| Boot variables would not boot the new release (`show boot`) | Transfer is marked failed with the reason (see Appendix E). Fix the boot variables on the switch, save, and check again |
| A module is not `ok`, two supervisors are installed and none is standby, or a chassis shows only one supervisor (`show module`) | A "Module check" warning in the device log. Check status does not fail on it; Activate will |
| Switch unreachable, or the check errors | The previous checkmark is kept and the error is shown. On NX-OS, an error while the switch checks the image marks Transfer failed |

### Step 3. Activate (OUTAGE - maintenance window only)

Confirm you are inside the approved window before running this step.

Two ways to start it:

- **Activate now (reload)** - starts immediately after confirmation.
- **Schedule…** - pick a future date/time (shown in your local timezone). The reload then runs unattended at that time. Scheduled reloads survive a Plexus server restart. If the server was down when the window arrived, the campaign is marked **"Reload missed - reschedule"** and nothing reloads out-of-window.

On each device the tool will:

1. Re-verify the image on flash, then check the boot-mode gate, the boot variables (`show boot`), the redundancy gate (on redundant chassis) and the modules (`show module`). A non-HOT standby, a module that is not `ok`, a second supervisor that is installed but not acting as standby, or a 9400 / 9600 chassis with only one supervisor blocks activation (**Allow a degraded chassis** turns these into a warning, except with ISSU). The module list read here is what the tool compares against after the reload.
2. Read `show install summary` (IOS-XE install mode). Activate is refused, before any command is sent, when:
   - an earlier install is still open: a version is "Activated & Uncommitted" (U) or a package is "Deactivated & Uncommitted" (D). The message names the version, the auto-abort timer state and, when the timer runs, the time before rollback. With the **Commit a pending install before activating** option on, and when the uncommitted version is the one the switch is running, the tool runs `install commit` first (no reload), re-reads the state and goes on only when nothing is left uncommitted.
   - the target version is not listed at all, so `install add` never ran for it. Run Transfer again.
   If the reply cannot be read or is not recognised, the tool logs a warning and goes on as before. Then, before the activate commands and with nothing changed yet, the tool takes a **state snapshot** of the switch and saves its configuration with it (see [State checks around the upgrade](#state-checks-around-the-upgrade)). If the snapshot cannot be read at all, the device fails here, before any reload, because there would be nothing to compare with.
3. Run `install activate` (with the ISSU verb when the ISSU option is set) and the switch reloads:
   - Normal reload, fixed switch or stack: about 5 - 15 minutes. The tool waits up to 20.
   - Normal reload, 9400 / 9600 chassis: about 15 - 40 minutes. The tool waits up to 40, with one supervisor or two.
   - ISSU: standby reloads first, switchover, then the old active reloads. 20 - 45 minutes, but the chassis keeps forwarding.
4. Wait for the switch to go down and come back, then verify the running version.
5. Wait for the chassis to be whole again, checking every 30 seconds (up to 20 minutes; 30 on a chassis or on a stack with a standby member):
   - the standby supervisor (on a stack, the standby switch) is STANDBY HOT again, when it was before the reload;
   - every module that was present before the reload is back and `ok`;
   - every module runs the target version;
   - on a stack, every member that was Ready is Ready again.
   Each check logs what is still outstanding. If the wait runs out, the tool does **not** commit. The device is marked failed with the list of what is missing and the state of the auto-abort timer, so you know how long you have to decide (see Roll Back / Backout, Scenario 2).
6. Compare the switch's state with the snapshot taken before Activate. While the comparison finds a difference it is read again every 60 seconds, for up to 5 minutes by default (the `state_settle_wait` option, at most 30 minutes, and never more than half of what the auto-abort timer has left), because routing, CDP, LACP, spanning tree and PoE take a few minutes to come back after a reload.
7. Commit, or hold. When the comparison passes and **Hold before commit** is off, run `install commit` to make the new version permanent. For ISSU it first waits for the former active to return as STANDBY HOT, because committing earlier would abort the ISSU. When the comparison still finds a difference, or **Hold before commit** is on, the device waits for **Commit** instead (see [Hold before commit and Commit](#hold-before-commit-and-commit)). After commit it re-reads the version to confirm nothing rolled back. Then it reads `show install summary` once more: the target must be committed (C) and nothing may be left uncommitted.

> **Do not power cycle a switch that is slow to come back.** The first boot on a new release can upgrade ROMMON, CPLD and line card firmware before the switch answers on the network. Removing power in the middle of that can corrupt a supervisor or a line card. A chassis with several line cards takes longer than a fixed switch. If the wait feels too long, look at the console: it shows what the switch is doing. The tool repeats this warning in the device log when it sends the activate.

If the switch already runs the target version, Activate does not reload it. When that version was never committed (IOS-XE), for example after an activate that was interrupted, cancelled or failed after the reload, the tool does not commit it: the device waits for **Commit**, and because its state was not compared the Commit needs a reason. The device also waits for **Commit** when the install state cannot be read or the reply is not recognised, unless the switch booted in BUNDLE mode, which has nothing to commit. Commit reads the install state again and does nothing until it can.

**How the activate reply is read.** The tool keeps the switch's reply to `install activate`:

- If the reply says the activate failed (a `FAILED` line, a `% ` error line, "not allowed", "no inactive package"), the device fails at once with the switch's own text. The tool does not wait for a reload that will not come.
- If the SSH session closes, the reload has started. The log says "SSH session closed (expected during reload)".
- If the prompt does not come back within 2 minutes but the session is still open, the log says the switch has not finished the activate yet. The tool keeps reading the switch's output until a failure line appears (the device fails with that text), the session closes (the reload started) or the prompt returns. This reading time comes out of the budget for the switch to go offline, so the overall wait does not grow. A line "Activate still running on the switch (Ns)..." is logged about once a minute meanwhile; it is progress, not an error.
- A stack runs its package checks on every member before it reloads, with the session still open, so this stage grows with the stack: about 3 minutes a member (11 to 12 minutes was seen on a 4-member 9300 stack). The tool reads a stack for 10 minutes plus 8 minutes a member before it gives up: 26 minutes for 2 members, 42 for 4, 74 for 8. A standalone switch keeps 5 minutes and a chassis 10. A failure line or the session closing still ends the wait at once.

**When the switch did not reload or came back on the wrong version**, the tool reconnects, reads `show install summary` and `show install log`, and adds a short diagnosis to the error. For example: "Version mismatch: 17.x. Switch did not reload. Install state: 17.x (running) activated but not committed, auto-abort timer inactive. Last install operation: install_activate FAILED: ...". Platforms without these commands keep the plain "Version mismatch" message.

Expect no response from the switch for 5 - 15 minutes during step 4, and up to 40 minutes for a 9400 / 9600 chassis. This is normal. Do not cancel the step while a device is mid-reload, and do not power cycle the switch.

If the commit fails or the post-commit version is wrong, the device is marked **failed** and the log will say whether the switch is going to roll back. Act on that before the auto-rollback timer expires (see Roll Back / Backout, Scenario 2).

#### Hold before commit and Commit

The comparison in step 6 decides what happens to the install:

| Result | What the tool does |
|---|---|
| Passed, **Hold before commit** off | Runs `install commit` and the checks after it. The device is verified. |
| Passed, **Hold before commit** on | Stops before `install commit`. The device shows **Waiting for Commit**. |
| Failed, or the state after the reload could not be read | Stops before `install commit`, whatever the option says. The device shows **Waiting for Commit** with the reasons. |

**Hold before commit** works on IOS-XE in install mode and on [IOS-XR](#cisco-ios-xr). On a platform that commits by itself during the activate (NX-OS, for example, which has no commit command) there is nothing to hold: the option is ignored with a log line, and a failed comparison fails the device instead, because nothing is left to hold back. On another platform with a commit step that cannot be held, the option is ignored with a log line, and only a failed comparison holds the device.

While a device waits:

- Its row shows **Waiting for Commit** and the switch's auto-abort timer as a countdown, for example "Rolls back at 14:32 (in 1 h 52 min), read at 12:40". The text turns to the warning colour under 30 minutes. Once the time has passed it says the switch has probably rolled back.
- The rollback time is read from `show install summary` when the device is held and stored, so the wait survives a restart of Plexus. If the switch shows no time, the row shows the timer state read at the hold. Plexus does not guess a timer length.
- **Read timer** on the row reads the timer from the switch again, after someone changed it there or when no time was shown. It changes nothing on the switch. It signs in with the campaign's credential, so only the campaign's creator or an admin can use it.
- **Before / after** on a device whose state was compared shows what differs, and links to the configuration backups taken with the two captures (downloading one needs write access in Config Backups). A device that is not in the inventory has no backup.
- Only **Commit** and **Check status** run on the device. Activate, Verify and the other phases refuse it with "This device is waiting for Commit; use Commit", so nothing reinstalls or commits it past its comparison.
- Editing the campaign cannot remove a waiting device: its checkbox is locked, and it stays in the campaign even if its ad-hoc address is deleted from the list.
- **Cancel** on a waiting device marks it cancelled and logs "Not committed: the switch rolls back when its auto-abort timer runs out". Plexus sends no `install abort`. Running **Activate** on it again while the switch still runs the uncommitted version does not commit it: it waits for **Commit** again, and the Commit needs a reason.

**Commit** on one waiting device, or **Commit all waiting** in the campaign toolbar, opens a confirmation that names the devices. A device whose comparison did not pass lists its reasons, the dialog asks for an override reason of 10 to 500 characters, and the button reads **Commit anyway**. Only the campaign's creator or an admin can commit, with the campaign's credential as Activate uses it. Two clicks cannot commit the same device twice.

On the switch, Commit does this for each device, before it sends anything:

1. Reads `show install summary`. If the install is no longer open, the device fails with "Nothing to commit: the switch already rolled back or was committed outside Plexus", unless the target is already committed, in which case the device is marked verified as committed outside Plexus. The auto-abort timer rolls the switch back by itself when it runs out, so this is what a late Commit reports.
2. Refuses when the running version is not the target, when another release is open, or when the chassis is not healthy now. No override lifts these.
3. Takes a fresh state snapshot and compares it with the one before Activate. A difference, or a state that cannot be read, needs the override reason.

Then it runs `install commit` and the version and install checks, as Activate does. An override is recorded in the audit log with the reason and the reasons it overrode, kept on the device with the user who gave it, and logged in the device log as "Committed over a failed state comparison by <user>: <reason>".

A campaign saved with the old option **Verify upgrade after reboot** off is verified and held before commit, and the first Activate says so. The option is gone from the form: saving the campaign stores **Hold before commit** in its place.

#### State checks around the upgrade

Plexus reads the switch's state twice in each Activate: before the activate commands, and after the reload and the chassis checks. Each reading is kept as a state capture (**Change Management > State Captures**), and each one is saved with the configuration backup taken at the same time (**Config Backups**; a device added by address only, outside the inventory, has none). Cisco IOS, IOS-XE and NX-OS devices are compared on these areas, in addition to the routes, routing neighbors, interfaces, MAC addresses and ARP entries that every device has:

| Area | A loss |
|---|---|
| Spanning tree | The root bridge or root port of a VLAN changed, or a port that was forwarding is now blocking or has left the VLAN |
| Trunks | A trunk is gone or no longer trunking, a VLAN left its forwarding list, or the native VLAN changed |
| Port-channels | A channel that was up is not, or a bundled member is suspended or gone |
| Modules | A module that was healthy is not, or is gone |
| Stack and redundancy | A stack member that was Ready is not, or is gone; the redundancy mode fell from SSO, or the standby is no longer STANDBY HOT |
| Power supplies and fans | A supply or fan that was good is not, or is gone |
| CDP and LLDP neighbors | A neighbor is gone from a port that had one, or a port now reaches another device |
| HSRP and VRRP | A group is gone or in Init, Listen or Speak, or its virtual IP changed |
| VLANs | An active VLAN is suspended or gone |
| PoE | A port that was on is off, faulty or err-disabled |
| Err-disabled ports | A port is err-disabled after the change and was not before |

Timers, costs, watts, uptime and which supervisor or switch is Active are left out of the comparison, so they do not count as a difference.

An Arista EOS switch is read on the same areas, where stack and redundancy means MLAG (state, negotiation, peer link, local interface and each MLAG port), neighbors are LLDP ones and first-hop redundancy is VRRP. The EOS output layouts have not been checked against a switch: an answer the tool does not recognise is reported as not read, never as an empty table.

On Cisco IOS-XR (`cisco_xr`) the areas compared are bundles (as Port-channels: a bundle that was Up is not, or a member that was Active is not), Modules (the nodes of `show platform`: one that was running is not, or is gone), Stack and redundancy (a standby node that was ready is not, or is gone), Power supplies and fans, CDP and LLDP neighbors, and HSRP and VRRP. A router has no MAC table, spanning tree, trunks, VLANs, PoE or err-disabled reading.

Juniper Junos devices are read on the same areas, except err-disabled ports, which Junos has no table for: port-channels are the members of each `ae` interface, the stack is the Virtual Chassis, modules are the FPC slots, neighbors come from LLDP only and first-hop redundancy from VRRP only.

For the upgrade, a routing neighbor or an interface that was up must come back, and the routes may fall by 10 percent at most; a lost default route always fails. The MAC and ARP tables are shown but not judged, because a reload clears them. A reading that was not made before Activate is not judged, and an area that was read before and cannot be read after fails the comparison.

#### Design checks around the upgrade

A campaign can also run the [design checks](design-checks.md) that cover each device before Activate and after its reload. Tick **Run design checks before and after** when you create or edit the campaign (`design_checks` in its options). It applies to devices that are in the inventory; a device added by address only is covered by no check.

Plexus reads the device once more on the session it already holds, before the activate commands and again once the state is back after the reload, and runs the checks each time. The device's **State** view lists what newly failed, what failed before too, what is fixed and what was not read, as described in [the deployments guide](deployments.md#design-checks-before-and-after). A check that already failed before the upgrade is not blamed on it.

With **A new design check failure fails the comparison** (`fail_on_new`), a check that newly fails counts like a loss in the state: the device is read again until the settle time is over, and is then held or failed as for any other difference. Without it, what newly fails is shown and logged only. A check that could not be read never fails the comparison. Each read adds up to a few minutes per device, which counts against the time the switch leaves before its auto-abort timer runs out.

Running Verify again later compares with the same run from before the reload; a new Activate replaces it. **Commit** on a held device reads the device and runs the design checks once more: while a check still newly fails, the commit needs a reason, as for any other difference.

### Step 4. Verify each switch

Click **Verify upgrade** any time after the reload. The tool reconnects to each device and confirms the running version matches the target image. It then reads `show redundancy` and `show module` once and fails the device when:

- a module (line card or supervisor) is not `ok`;
- a module runs a different version from the target;
- two supervisors are installed but none is acting as standby;
- the chassis is redundant and the standby is not STANDBY HOT.

A 9400 / 9600 chassis with only one supervisor is reported as a warning here, not a failure: the Activate gate already decided on it.

On success the log shows a one-line summary of the modules and the standby state. Use it as the final sign-off, or to re-check devices later.

A device that is verified on its target version (by Activate, by Verify, or because it already ran the target) is updated everywhere at once: the tool writes the running version to the device's inventory host, so the **Software** column on the Inventory page, the **Software** page and its vulnerability alerts change with the campaign, and the log shows "Inventory and software alerts updated". No discovery sync is needed. A device added to the campaign by IP address has no inventory host and is skipped.

Then log in to each switch and confirm by hand:

```
show version                 ! Version line shows the target version
show install summary         ! Target packages show state "C" (Activated & Committed)
show boot                    ! BOOT variable is packages.conf, manual boot is no
show module                  ! Chassis: every module "ok" and on the target version
show switch                  ! Stacks only: all members "Ready"
show redundancy              ! Dual-sup / SVL only: standby is STANDBY HOT
show interfaces status       ! Expected ports up
show ip interface brief      ! Uplinks and SVIs up
show log | include -3-|-2-|-1-    ! No new critical errors
```

Ask the site contact or Verifier to confirm users, phones, and Wi-Fi are working.

### Step 4a. Firmware (CPLD) - optional, Catalyst 9400 supervisors

Cisco does not upgrade a Catalyst 9400 supervisor's CPLD (its field-programmable hardware) with the software image: the release notes say to upgrade it by hand after the image. **Firmware (CPLD)** (step 5 in the campaign) does that. It is never needed for the release itself to work; run it when the release notes' "ROMMON and CPLD Versions" table lists a newer CPLD than the supervisor reports. It runs now only (no scheduling), on the devices you select or on all of them. The step, and its column in the device table, appear only when the campaign holds at least one device the step applies to: a device whose stored model is a Catalyst 9400 and whose driver can read the CPLD versions, or, when no model is stored yet, a device whose driver can read them.

It runs on a device only after **Verify upgrade** succeeded on it, and only while the device still runs the target. It reads first and changes nothing until every check passes:

1. `show platform`: the chassis type and the CPLD version of each supervisor. A device that is not a Catalyst 9400 chassis (`C9404R`, `C9407R`, `C9410R`), and a UPS, is marked **Not applicable** and skipped. Line card CPLDs are not touched (Cisco: the command upgrades the supervisors only).
2. Each supervisor's version is compared with the version Cisco's table lists for that supervisor (C9400-SUP-1 / 1XL / 1XL-Y, or C9400X-SUP-2 / 2XL) on the running release. When every supervisor is current the device is marked done and nothing is sent. A release or supervisor the table does not list is refused: check the release notes and upgrade by hand.
3. The same gates as Activate: `show install summary` must show no open install (and must be readable), `show boot` must boot `packages.conf`, a redundant chassis must be SSO with the standby STANDBY HOT (no option lifts this here), and `show module` must be healthy (**Allow a degraded chassis** lifts module problems, including a chassis with only one supervisor). A StackWise Virtual pair is refused: its Cisco procedure differs.
4. `service internal` is configured (Cisco's procedure needs it) and removed again at the end if it was not there before.

Then:

- **Two supervisors:** the tool sends `upgrade hw-programmable cpld filename bootflash: rp standby`. The standby reloads and power cycles (Cisco: about 5 minutes inactive, about 17 to reach SSO HOT) while the active keeps forwarding. The tool waits for STANDBY HOT and a healthy chassis, then reads `show platform` again. If the active supervisor is still behind, the device is marked **Manual**: in a maintenance window run `redundancy force-switchover` on the switch, wait for STANDBY HOT, and run **Firmware (CPLD)** again; the former active is now the standby and is upgraded the same way. The tool does not send the switchover.
- **One supervisor (OUTAGE):** the tool sends `upgrade hw-programmable cpld filename bootflash: rp active`. The supervisor reloads and power cycles: the chassis stops forwarding until it is back. The tool waits for it to go offline and answer SSH again, waits for the modules to settle, and reads `show platform` again.

The device is marked done only when `show platform` shows every supervisor at or above the listed version. Do not power cycle a supervisor while its CPLD is programmed. Confirm by hand with `show platform` (the CPLD Version column).

### Step 5. Review the summary and record results

The **Operation history** table inside the campaign records every phase run with success and failure counts, timestamps, and who requested it. Use it and the per-device logs to fill in the table below and attach the relevant details to the RFC.

| Switch | Result | Version After | Verified By | Time Completed |
|---|---|---|---|---|
| | ☐ Success ☐ Failed | | | |
| | ☐ Success ☐ Failed | | | |
| | ☐ Success ☐ Failed | | | |

### Step 6. Close out

1. Post completion (or partial completion with details) to the team chat channel.
2. Update the RFC with results and the campaign's operation history.
3. If any switch failed, open the Roll Back / Backout section and follow it before closing the window.

### Monitoring, cancelling, retrying

- **Live logs** - the campaign view streams per-device output in real time.
- **Cancel running step** - stops the current phase. Devices already finished stay finished.
- **Cancel scheduled reload** - cancels a pending scheduled Activate before it fires.
- **Cancel selected activate** - during a running or scheduled Activate, cancels only the selected devices. The rest continue.
- **Retry** - re-running a phase with failed or cancelled devices selected clears their state and runs them again.
- **Campaign percentage** - the Campaigns list shows completed devices out of the device count, with the percentage. A device counts as completed once its upgrade succeeded: Verify upgrade completed on it, and Firmware (CPLD) has not failed and is not still running. That includes a device whose Firmware (CPLD) step was skipped.
- A campaign is the team's event: everyone with access to the Upgrades page who can see all of its devices can open it and follow its progress, device status and live logs. Only the campaign's creator and admins can edit, run, cancel or delete it; for everyone else the campaign opens read-only, with its controls disabled. Backups are visible only to the campaign's creator and admins. Backups taken before backup names carried the campaign id are visible to admins only.

---

## Roll Back / Backout

Because install mode keeps the previous software on flash, rollback is a single command and one additional reload. Three scenarios, in order of likelihood:

### Scenario 1. The install was never committed and the switch rolled back on its own

If the tool could not commit (for example the switch came back on the wrong version, or it waited for Commit and nobody committed it), the switch reloads a second time onto the previous version when its auto-rollback timer expires. The device log will say so. Verify with `show version`, then leave the switch on the old version and investigate after the window.

### Scenario 2. The switch came back on the wrong version, or is misbehaving on the new version

This is also where you are when the device failed with "Chassis not healthy ... install commit was NOT sent": the active supervisor runs the new version, but a standby supervisor, line card or stack member did not come back in time. The message lists what is missing and the state of the auto-abort timer. Find out why first (`show module`, `show redundancy`, the console of the failed supervisor). A hardware fault is not fixed by rolling back, and a rollback reloads the chassis again.

Log in and act before the auto-rollback timer expires. If the state is good and you want to keep the new version:

```
show install summary                 ! Note which packages are "C" (committed) vs "U" (uncommitted)
install commit                       ! Makes the new version permanent
```

If you want to go back, the switch will reload again (another 5 - 15 minute outage):

```
install rollback to committed        ! Reverts to the last committed version and reloads
```

If the new version was already committed (state "C") and you need to go back further:

```
show install rollback                ! Lists rollback points
install rollback to id <n>           ! Roll back to a specific point
```

After it reloads, confirm with `show version` that it is on the original version recorded in the Pre-Work table.

### Scenario 3. The switch did not come back online

The tool cannot recover a switch that does not respond to SSH. This requires console access.

**Do not power cycle the switch.** A switch that is silent on the network may still be upgrading ROMMON, CPLD or line card firmware, and removing power during that can corrupt a supervisor or a line card.

1. Wait the full reload window: 20 minutes for a fixed switch or stack, 40 minutes for a 9400 / 9600 chassis. Large stacks and chassis with several line cards can take longer than expected.
2. Connect to the console (on-site or out-of-band) and read what it shows before doing anything else.
3. If the console shows boot or firmware upgrade messages that are still moving, wait. Let it finish.
4. If the switch is at the `switch:` ROMMON prompt, it failed to boot the new image. Boot the old one:

   ```
   switch: dir flash:
   switch: boot flash:packages.conf          ! or the previous .bin / .conf
   ```

5. If one supervisor of a dual-sup chassis is up and the other is not, leave the working one in service. Run **Verify upgrade** to see which modules are missing, and work on the failed supervisor from its own console.
6. If the console shows no output and no progress for a long time, or the switch still fails, escalate per the Escalations table and open a Cisco TAC case before touching power. Have the serial number (`show inventory` from the pre-change backup) and the console output ready.

### Restoring configuration

The reload does not change configuration. If configuration is ever lost, the pre-change backup is on the campaign's **Backups** tab as `backup_<hostname>_<timestamp>_campaign<id>.txt`. Download it and paste it into config mode, or copy it to the switch with SCP and run `configure replace`.

### Backout decision point

If more than ______ switches fail, or the window has less than ______ minutes remaining, stop activating additional switches. Use **Cancel selected activate** or **Cancel scheduled reload** as appropriate. Roll back the failed ones, leave the rest on the current version (their images are staged and can be activated in a future window), and record the decision in the RFC.

---

## Diagrams

None

### Logical Drawings

None

### Physical System Drawings

None

### Detailed Technical Drawings

None

---

## Appendices

### Appendix A. Uploading and verifying the software image

1. Go to **Network → Software → Upgrades → Images**.
2. Upload the IOS-XE `.bin` file. Keep Cisco's original filename (letters, numbers, dot, hyphen, underscore only). The version number is auto-detected from it. For NX-OS images see [Image names](#image-names).
3. After upload, check the row in the Images table:
   - **Version** - auto-detected from the filename (for example `17.15.3`). Verify it.
   - **Model Pattern** - the substring used to match device models (for example `9200`, `9300`). Auto-detected for common images. Edit it if it is blank or wrong.
   - **MD5** - computed on upload and later used to verify the copy on each switch. Compare it against the checksum published on Cisco's download page before proceeding.

Duplicate filenames are rejected. Delete the old image first if you are re-uploading.

### Appendix B. Switch prerequisites

Each switch must have SSH version 2 and the SCP server enabled, and the account used must land at privilege 15. Devices must be running in install mode.

```
ip ssh version 2
ip scp server enable
aaa authorization exec default local
```

Confirm install mode with `show version` (look for "Installation mode is INSTALL").

**Optional, for faster transfers.** An SCP copy can go no faster than the switch's receive window divided by the round-trip time to it. On the default 4128-byte TCP window a switch 50 ms away accepts about 80 KB/s, whatever the link speed. Raising the windows removes that cap:

```
ip tcp window-size 65536
ip ssh bulk-mode
```

The SSH command depends on the release:

- From IOS XE 17.10, SSH bulk mode is on by default and only the TCP window needs raising.
- Some releases accept `ip ssh bulk-mode` only without a size. Use `ip ssh bulk-mode ?` to see what the switch takes.
- Where bulk mode is not available, use `ip ssh window-size 65536` with the TCP window set to the same value.

The switch warns that a larger SSH window can raise CPU load and should be used only for SCP. Try the settings on one switch before rolling them out, and remove them after the upgrade if CPU is a concern. They apply to SSH sessions opened after the change, so set them before starting Transfer. The Transfer phase reports the current values in each device log and warns when either window is small.

### Appendix C. Creating a campaign

1. Go to **Network → Software → Upgrades → Campaigns** and create a new campaign.
2. Fill in:
   - **Campaign Name / Description** - for example `Q2 2026 IOS-XE 17.15 Upgrade`.
   - **Image map** - one row per hardware family: a model pattern (for example `9200`) and the image to install on devices matching it. Longer or more specific patterns win when several match. A device whose model matches no pattern is skipped with a warning.
   - **Credential** - pick your credential, or (admins only) leave "Use default service credential". With no service credential configured, the fallback is the default credential in Settings, and only when it is your own: a default credential that belongs to another user is refused (`403`).
   - **Devices** - tick inventory groups and hosts, and/or paste ad-hoc IPs (one per line). Ad-hoc IPs are for Cisco IOS-XE and classic Cisco IOS devices only; any other device has to be in the inventory.
3. Options (defaults are sensible; change only with a reason):

| Option | Default | Meaning |
|---|---|---|
| Skip config backup | off | Skips saving `show running-config` during Prestage. With it off, a backup that fails fails Prestage |
| Skip image checksum | off | Skips checksum verification after the image copy. On Junos, Transfer still compares a package that is already on the device |
| Skip HTTPS certificate check | off | [Aruba AOS-CX](#aruba-aos-cx) only: upload the image without checking the switch's certificate |
| Skip health check | off | Skips the pre-flight health check in Prestage only. The standby supervisor, module and boot variable checks in Transfer and Activate still apply |
| Allow a degraded chassis | off | Continue when the standby supervisor is not STANDBY HOT (Transfer and Activate) or a module is not `ok` before Activate. They are logged as warnings. A module that was already faulty before the reload is not counted against the upgrade afterwards. ISSU ignores this option. The boot variable check is never lifted |
| Hold before commit | off | After the reload and every check pass, wait for someone to click **Commit** instead of running `install commit`. The switch rolls back on its own if nobody commits before its auto-abort timer runs out. IOS-XE install mode only. A failed state comparison holds a device whatever this option says. A campaign saved with the old option "Verify upgrade after reboot" off is verified and held |
| ISSU | off | In-service upgrade. IOS-XE: dual-sup / StackWise Virtual only, and requires SSO with the standby in STANDBY HOT. NX-OS: see [Steps and commands](#steps-and-commands). Refused on unsupported platforms |
| Skip EPLD upgrade (NX-OS) | off | From 10.5(3) an NX-OS image also upgrades the EPLDs of the switch. This adds `skip-epld` to the install, which leaves them as they are. Other platforms ignore it |
| EPLD images (NX-OS) | none | Shown when the image library holds an EPLD image. Maps model patterns to the EPLD image that [Upgrade EPLD](#upgrade-epld) installs, for releases up to 10.5(2) |
| Commit a pending install before activating | off | IOS-XE install mode. If the switch runs a version that was activated but never committed, run `install commit` before the activate (no reload). Only the running version is committed. Without this option the activate is refused and you close the install by hand |
| Allow non-failsafe component updates | off | [Aruba AOS-CX](#aruba-aos-cx) only: let the reload update parts of the switch that cannot recover when their update is cut off. Without it Activate refuses a switch that needs one |
| Parallel Workers | 4 (max 8) | Devices upgraded concurrently |
| SSH Retries | 2 | Connection retry attempts per device |

A campaign can be edited later (devices, images, options) as long as no phase is currently running.

#### Which devices can be upgraded

Plexus reads what a device type can do from its driver. In the campaign form, a device whose type has no upgrade steps (for example a firewall or an access point) is marked **cannot be upgraded** and cannot be added, and if a campaign already holds one, its Prestage, Transfer, Activate and Verify are refused with "Activate not supported on this platform". A `cisco_ios` entry, and an address typed into the campaign, counts as IOS XE until the device reports otherwise. The image list offers only images for the chosen devices, and a step button is off when no device in the campaign supports the step.

#### Classic Cisco IOS devices

A `cisco_ios` or `cisco_xe` device, or an address typed into the campaign, that reports classic IOS (not IOS XE) boots one image file from flash, so its steps differ from the ones above. See [Cisco IOS](#cisco-ios) for image names, steps, rollback and what is refused.

#### Cisco NX-OS switches

NX-OS switches use the same campaigns with other commands and checks, and have no **Commit**. See [Cisco NX-OS](#cisco-nx-os).

#### Juniper Junos devices

Prestage, Transfer, Check status, Activate and Verify run on Juniper Junos devices (`juniper_junos`), with their own commands, checks and refusals. There is no Commit, and rollback is by hand. See [Juniper Junos](#juniper-junos) before you add one to a campaign.

#### Aruba AOS-CX switches

AOS-CX switches (`aruba_aoscx`) boot one of two image slots, so their steps differ, and they have no **Commit**. A VSX pair is refused. See [Aruba AOS-CX](#aruba-aos-cx).

#### Aruba AOS-Switch switches

Campaigns do not run on ArubaOS-Switch (`aruba_osswitch`, `aruba_procurve`, `hp_procurve`) yet: the platform is refused until its steps are checked on a lab switch. See [Aruba AOS-Switch](#aruba-aos-switch) for the steps as built and what is refused.

#### Shared credentials and confirmed addresses

When a campaign runs with the site-wide service credential or the app-wide default credential, the tool signs in to an inventory device only when the host's address is one an admin set or confirmed. It decides this from the host as stored in inventory when each device's turn comes in a phase: Prestage, Transfer, Activate (also a scheduled one, and one resumed after a server restart), Verify, Check status, and the APC UPS phases. Running the campaign as an admin does not confirm anything.

A device whose host address awaits admin confirmation is not connected to. It is marked failed for that phase with `Not signed in with the shared credential: address awaiting admin confirmation`, and the other devices carry on. An admin confirms the address on the Inventory page (or with `POST /api/admin/hosts/confirm-address`), then you run the phase again for that device. A device whose stored campaign address is no longer its host's address, or whose host was deleted from inventory after it was added to the campaign, is failed the same way; edit the campaign so its devices match the inventory. Ad-hoc IP addresses, which only the campaign's creator or an admin can enter, are not affected, and neither is a campaign that runs with a credential of your own.

### Appendix D. Backups

The **Backups** tab lists every running-config capture taken during Prestage (`backup_<hostname>_<timestamp>_campaign<id>.txt`). Download one to diff or restore a config after an upgrade. Delete old ones as needed.

### Appendix E. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| Device shows "No image map match for model" | The model pattern on the image or in the campaign's image map does not match this device | Add or fix the model pattern on the image (Images tab) or in the campaign's image map |
| "It is not in the inventory, so it was taken as an IOS-XE switch, but it reports ..." (any step) | The address was typed into the campaign, and the switch runs neither IOS XE nor classic Cisco IOS. Nothing was changed on it | Add the switch to the inventory with the device type the message names, then edit the campaign: remove the address and select the switch |
| "... its show version does not say that it runs IOS XE or classic IOS" (any step) | The switch is not in the inventory, or its device type could not be read from there, and `show version` failed or was not recognised | Run the step again. If it stays, select the switch from the inventory with its device type |
| Transfer refused: standby not STANDBY HOT | The standby supervisor is cold, absent, or not synced | Fix the standby sup (reseat, boot, sync) before transferring. Do not bypass unless you accept an unsynced standby. The bypass is **Allow a degraded chassis**, not "Skip health check" |
| "Boot variables would not boot the new release: ..." (Prestage, Check status, Activate) | `show boot` shows a BOOT variable that is empty or points at a `.bin`, manual boot enabled, or a configuration register that stops at ROMMON (boot field 0) or skips the startup-config (0x40). The message names the supervisor or stack member | On the switch: `no boot system`, `boot system flash:packages.conf` (`bootflash:` on a chassis), `no boot manual`, `config-register 0x2102` as needed, then `write memory` and confirm with `show boot`. Re-run the step. No option skips this check |
| "Boot variable check skipped: ... - continuing" (warning) | `show boot` failed or its reply was not recognised | The step went on without the check. Read `show boot` on the switch by hand |
| "Module check failed: ..." (Activate), or the same problems in a failed health check | `show module` lists a line card or supervisor that is not `ok`, two supervisors are installed and none has the standby role, or a 9400 / 9600 chassis shows only one supervisor ("Only one supervisor detected": the second slot is empty or the card is not recognised) | Fix the module first (`show module`, reseat, console of the failed supervisor). To activate with a known fault, turn on **Allow a degraded chassis** |
| "Chassis not healthy N min after the reload: ... install commit was NOT sent" | After the reload the standby supervisor did not return to STANDBY HOT, a module did not come back `ok` or on the target version, or a stack member is not Ready. The active supervisor runs the new version, uncommitted | See Roll Back / Backout, Scenario 2. Check `show module` and `show redundancy`, and the console of whatever is missing. Then `install commit` to keep the new version, or `install abort` to go back. Do not power cycle |
| "Running ..., but the chassis is not healthy: ..." (Verify upgrade) | The version is right but a module is not `ok` or runs another version, or the standby is not STANDBY HOT | Same checks as above. Run **Verify upgrade** again once the chassis is whole |
| "Switch unreachable after reboot: no SSH within N minutes. Do not power cycle it ..." | The switch did not answer SSH in the wait window. It may still be booting or upgrading firmware | Do not power cycle. Check the console (Roll Back / Backout, Scenario 3). When it is back, run **Verify upgrade**, then `install commit` if the tool did not get to it |
| "Insufficient flash space on flash: ..." or "Not enough free space on the standby ..." | Less than 2.2 times the image size is free (1.1 when the image is already there), on the active or on the standby supervisor's flash | Run Prestage (`install remove inactive`) and delete old images. On the standby: `dir stby-bootflash:` and `delete` what is not needed |
| "Not enough free space for /var/tmp/ ..." or "The free space for /var/tmp/ ... could not be read" (Junos) | Less than 2.2 times the package size is free (1.1 when the package is already there) on the device or a Virtual Chassis member | Run Prestage, delete old files in `/var/tmp`, check `show system storage` and run Transfer again |
| "The device did not accept the package: ..." (Junos) | `request system software validate` found a problem; the message is the device's own | Correct the configuration or pick the right image, then run Transfer again. The package is not copied again |
| "The install command ended but the device did not go offline ..." (Activate, Junos) | The device finished the install command without reloading, so it still runs the old release | Read the device's output in the device log, correct what it names and run Activate again |
| "The device runs the target ..., but its state was not compared ..." (Junos) | The upgrade was cut off and no state from before Activate is stored | Check the device by hand. Plexus does not mark it verified |
| "An Activate of this device was cut off and may still be installing ..." (Prestage, Transfer, Check status, Verify, Junos) | Plexus restarted or the run was cancelled, and the device still runs the old release | Wait for the reload and run Verify again, or run Activate, which waits by itself |
| "The switch booted the previous release" (classic IOS) | The device restarted on the old image. The message shows the boot variable as read | Check the console log and the image, then run Activate again |
| "The new image was not set to boot" or "The boot variable is neither the new image nor the recorded one" (classic IOS) | Nothing was reloaded. The message says whether the previous boot variable was put back | If it was not, correct `boot system` before the device restarts. Then run Activate again |
| "Not enough space on flash: ..." or "Free space on flash: could not be read" (classic IOS) | The image does not fit, or `dir` gave no free space figure | Free space on the device, but never delete the running image: it is the way back. See [Cisco IOS](#cisco-ios) |
| Health check FAILED with "Power/fan: ..." | A power supply or fan reports a fault | Fix it before the reload. A supply that is deliberately unplugged also reads as a fault; skip the health check for that device only if you accept it |
| "Small receive window on the switch" warning; transfer runs at tens of KB/s | The switch's TCP or SSH receive window is at its default, which caps SCP speed on a high-latency path | Apply the window settings in Appendix B, then cancel and re-run Transfer. The running copy keeps its old window |
| "Config backup failed, run Prestage again: ..." (Prestage) | The session dropped or timed out while the running configuration was read, the device returned none, or Plexus could not store it. The end of the message gives the reason | Fix the cause, tick the device and click **Run prestage** again. If you already have a copy, **Skip config backup** passes this step |
| "Configuration not saved (write memory), run Prestage again: ..." (Prestage) | The session dropped or `write memory` did not finish within 5 minutes, so it is not known whether the startup-config matches the running-config | Run `write memory` on the switch by hand: it may be waiting for a confirmation. Then tick the device and click **Run prestage** again |
| Health check FAILED | Switch is not healthy enough to upgrade safely | Open the device log for the specific warnings. Fix and re-run Prestage |
| "Device is booted in BUNDLE mode" (Prestage, Transfer, Check status or Activate); **Mode** shows BUNDLE | The switch boots the `.bin` directly, not `packages.conf` | Convert the switch to install mode first, then re-run the step. No image is copied while it is in bundle mode |
| "ISSU not supported on this platform" | The device does not support in-service upgrade | Untick the ISSU option. The device will do a normal reload |
| "Reload missed - reschedule" | The Plexus server was down over the scheduled window | Schedule a new time |
| "An earlier install is still open on the switch: ... is activated but not committed" (Activate, Check status, warning in Transfer) | An earlier upgrade activated a version and never committed it. The install is still open, so the switch refuses a new activate. With the auto-abort timer inactive it stays that way | On the switch run `show install summary`. Then run `install commit` to keep the running version (no reload), or `install abort` to roll back to the last committed version (reloads). Or turn on **Commit a pending install before activating** in the campaign and run Activate again |
| "Target ... is not added on the switch" | `show install summary` does not list the target version, so `install add` did not run or the package was removed | Run Transfer again. It re-runs `install add` without re-copying a good image |
| "Activate failed on the switch: ..." | The switch answered `install activate` with an error. It did not reload | Read the switch's text in the error. Check `show install summary` and `show install log`, fix the cause, then run Activate again |
| Firmware (CPLD): "Skipped - not applicable: ..." | The device is not a Catalyst 9400 chassis, or its driver has no CPLD upgrade | Nothing to do. The step counts it as done |
| Firmware (CPLD): "Firmware (CPLD) runs only after Verify succeeded on this device" or "Not on the target release ..." | Verify has not passed on this device, or it no longer runs the target | Run Activate and **Verify upgrade** first, then run Firmware (CPLD) again |
| Firmware (CPLD): "Cannot read the supervisor CPLD versions ..." | `show platform` failed or its reply has no CPLD table, on a device that may be a 9400 | Read `show platform` on the switch. Nothing was sent. Upgrade by hand if the table is missing |
| Firmware (CPLD): "Cisco's CPLD table lists no version for ... on ...; check the release notes and upgrade it by hand" | The running release, or the supervisor model, is not in the table the tool carries (17.1 to 17.18.5 for SUP-1, 17.7 to 17.18.5 for SUP-2) | Read the release notes' "ROMMON and CPLD Versions" table and upgrade by hand if needed. Nothing was sent |
| Firmware (CPLD): "StackWise Virtual pair: Plexus does not run Cisco's StackWise Virtual CPLD procedure ..." | The chassis is one half of a StackWise Virtual pair | Follow Cisco's StackWise Virtual steps by hand (`... switch standby r0\|r1`, then `redundancy reload peer`). Nothing was sent |
| Firmware (CPLD): "Cannot read the install state ..." or "An earlier install is still open ... The CPLD upgrade was not sent." | `show install summary` did not answer, or an install is still open: a reload could roll the release back | Close the install (`install commit`) and run the step again. No option lifts this |
| Firmware (CPLD): "Redundancy check failed: ... The CPLD upgrade was not sent", "Redundancy mode is ..., not SSO", "Cannot tell which supervisor is the standby ..." | The standby is not STANDBY HOT, the chassis is not in SSO, or `show module` and `show platform` disagree about the supervisors | Fix the standby or redundancy mode first. No option lifts these for the CPLD step |
| Firmware (CPLD): "Cannot read whether 'service internal' is configured" | `show running-config \| include ^service internal` returned an error | Check the account's privilege level. Nothing was sent |
| Firmware (CPLD): "The switch did not accept the CPLD upgrade: ..." or "The switch asked a question Plexus does not answer ..." | The switch answered the upgrade command with an error, or with a question other than Cisco's documented `(y/n)` confirmation | Read the switch's text in the message. A question was left unanswered and the session closed; check `service internal` and remove it if the log says it could not |
| Firmware (CPLD): "The standby supervisor did not reload ...", "... not STANDBY HOT, N min after its CPLD upgrade", "The switch did not go offline ...", "The switch did not answer SSH within N min of the CPLD reload" | The reload did not start, or the supervisor is still programming or did not come back | Do not power cycle. Check the console. Run Firmware (CPLD) again once the supervisor is back: a current CPLD sends nothing |
| Firmware (CPLD): "... CPLD did not change: ..." | The supervisor came back with the old CPLD version | Check the supervisor's console log and `show platform`; upgrade by hand or open a Cisco case |
| Firmware (CPLD): **Manual**, "Standby supervisor CPLD is current; the active still has ..." | The standby was upgraded; Cisco's procedure continues with a switchover the tool does not send | In a window: `redundancy force-switchover`, wait for STANDBY HOT, then run Firmware (CPLD) again |
| "Version mismatch: ... Switch did not reload. Install state: ..." | The activate did not take effect, or the switch rolled back | The diagnosis names the install state and the last install operation. Act on it as above |
| "install commit ran but the switch still lists an open install" | `install commit` did not close the install | Check `show install summary` and `show install log` on the switch |
| Commit failed / switch will roll back | The post-reload version check or `install commit` did not succeed | Connect to the switch and investigate immediately. Run `install commit` manually if the state is good, before the rollback timer expires |
| Image upload fails with a storage error | The image directory is not writable by the application | On Docker deployments: `sudo chown -R 1000:1000 ./software_images`, then restart the container |

Manual recovery commands on the switch:

```
show install summary            ! Current package states
show install log                ! What the install process did
install commit                  ! If packages are in "U" (uncommitted) state
install rollback to committed   ! Revert to last committed version (reloads)
install remove file flash:<filename>
```

### Appendix F. How install mode works

The tool runs the install in separate steps so the reboot can be scheduled apart from the copy:

```
install add file flash:<image>.bin      ! Transfer phase: unpacks packages onto flash, no reload
install activate                        ! Activate phase: switches to the new packages and reloads
install commit                          ! Verify: makes the new packages permanent
```

Until `install commit` runs, the switch keeps a rollback timer and will revert to the previously committed packages on its own if the timer expires. The tool commits automatically after it confirms the running version.

The timer can also be inactive. Then an uncommitted version stays uncommitted and the install stays open. IOS-XE refuses the next `install activate` until it is closed with `install commit` or `install abort`. This is why the tool reads `show install summary` before Activate, in Check status and in Transfer, and refuses to activate while an install is open. `show install summary` marks each package I (Inactive), U (Activated & Uncommitted), C (Activated & Committed) or D (Deactivated & Uncommitted), and shows the auto-abort timer.

The install does not upgrade a Catalyst 9400 supervisor's CPLD: that is a separate, manual step after the image (Cisco release notes, "Upgrading the CPLD Version"), which the optional **Firmware (CPLD)** step runs (Step 4a). It reads `show install summary` first and refuses while an install is open, because the CPLD upgrade reloads a supervisor and a reload with an open install can roll the release back.

These install-state checks cover Cisco IOS-XE in install mode. On [IOS-XR](#cisco-ios-xr) the tool compares `show install active summary` with `show install committed summary` instead. Other platforms have no such check and behave as before.

### Appendix G. Scheduling unattended reloads

Use **Schedule…** on the Activate step and pick a future date and time. The reload runs unattended at that time. For this to work:

- The campaign must use the site-wide **service credential**, or a credential that is available without an interactive session.
- **Hold before commit** is off unless someone will be there to click **Commit** before the auto-abort timer runs out.
- The Plexus server must be running when the window arrives. Scheduled reloads survive a server restart, but if the server is down over the window the campaign is marked "Reload missed - reschedule" and nothing reloads.
- The campaign's credential must still be usable when the window arrives. It is checked when you schedule the reload and again when the reload starts, and the reload signs in with the password stored at that time. If the campaign creator's account has been disabled or deleted since, no longer owns the credential, or is no longer an admin while the campaign runs with the service credential, the reload does not start: the operation is marked failed with the reason, no device is contacted, and an audit entry (`upgrades` / `phase_execute_refused`) is written. Fix the credential and schedule the reload again.

Use **Cancel scheduled reload** to cancel a pending schedule before it fires.

---

## Cisco NX-OS

The same campaigns upgrade Cisco NX-OS switches (device types `cisco_nxos` and `cisco_nxos_ssh`). The buttons, the image library, scheduling, approval, cancel and the live log work as they do for IOS-XE; this section describes what is different. The steps in [Work](#work), the IOS-XE commands there and the scenarios in [Roll Back / Backout](#roll-back--backout) do not apply to NX-OS.

The checks are written from Cisco's Nexus 9000 guides for NX-OS 10.6(x) and tested with invented switch output, not yet on a live switch. Try the upgrade on a lab switch first, and have console access. On another Nexus family Plexus cannot check that the image fits the model, and relies on the switch's own check.

### Before you start

- The SCP server is on: `feature scp-server`. Plexus does not turn it on.
- `bootflash:` has free space for the image and a tenth more, on every supervisor. Plexus deletes nothing. Delete files you no longer need, but keep an earlier image for recovery.
- No configuration session is open, and no install is running.
- Every module, supervisor, power supply and fan is healthy.

### Image names

Upload the image with the name Cisco gave it. Plexus reads the release from the name: `nxos64-cs.10.6.2.F.bin` is 10.6(2), `nxos.9.3.16.bin` is 9.3(16), `nxos.7.0.3.I7.9.bin` is 7.0(3)I7(9). The train letter (`F` or `M`) is not part of the release. The switch must run exactly that release at the end: 10.6(3) is not 10.6(3s).

| Name starts with | Accepted for |
|---|---|
| `nxos64-cs`, `nxos` | Nexus 9200, 9300 and 9500 |
| `nxos64-msll` | Nexus 9500. The chassis model does not say whether it holds -R or -R2 cards, so check yourself which of the three names it takes |
| `nxos64-s1` | Nexus 9800 and N9364E-SG2 |
| `nxos64-s1-dpu` | N9324C-SE1U and N9348Y2C6D-SE1U |
| `nxos64-msx` | N9164E-NS4 |

- The upload refuses an NX-OS file whose name is not an image name: a renamed image or a software maintenance update. An EPLD image is accepted under the name Cisco gave it (`n9000-epld.10.5.2.F.img`). It is never offered as the image of a switch, only under **EPLD images** (see [Upgrade EPLD](#upgrade-epld)). The name and the model are checked again in Transfer and Activate.
- The image library shows the release as the switch writes it (`10.6(2)`), and leaves **Model Pattern** empty. In the campaign's image map, use a part of the model as `show version` names it, for example `C93180YC`. A pattern such as `9300` does not match that model.
- A campaign offers and uses NX-OS images for NX-OS switches only, and IOS-XE images for IOS-XE switches only. Images uploaded before Plexus told the two apart are corrected at the first start of this version.
- The switch has to be in the inventory with one of the two device types above. An address typed into the campaign is taken as an IOS-XE switch: each step first reads `show version`, and stops before it changes anything when the switch does not report IOS XE.

### Steps and commands

| Step | What it does on the switch | Commands |
|---|---|---|
| **Prestage** | Checks modules, supervisors, CPU, memory, power supplies and fans, and that no configuration session is open and no install is running. Backs up the configuration and saves it. | `show version`, `show configuration session summary`, `show install all status`, `show system resources`, `show system redundancy status`, `show module`, `show environment`, `copy running-config startup-config` |
| **Transfer** | Checks the image name, model, release step, free space and SCP server. Copies the image to `bootflash:` with SCP, compares its MD5 with the server's copy, saves the configuration, and asks the switch whether it takes the image. | `dir bootflash:` (and `dir bootflash://sup-standby/`), `show feature`, `show file bootflash:<image> md5sum`, `copy running-config startup-config`, `show incompatibility-all nxos bootflash:<image>`, `show install all impact nxos bootflash:<image>` |
| **Activate** (outage) | Repeats the checks of the switch and the image (not the free space), reads the state, saves the configuration, installs, waits for the reload, then checks and compares. | `install all nxos bootflash:<image>`, with ` non-disruptive` for ISSU |
| **Verify** | Checks the release, the install result, modules and supervisors again. Compares the state again when it has not passed yet. | `show version`, `show install all status`, `show module`, `show system redundancy status`, and the state reads |
| **Check status** | Read only. Marks Transfer done when the image is on the switch, matches and is accepted, or when the switch already runs the target. It never marks Activate or Verify done. When the session drops while the switch checks the image, Transfer is marked failed: run Check status again. | The image checks of Transfer |

| **Upgrade EPLD** (optional, outage) | Upgrades the EPLDs that the release left behind. See [Upgrade EPLD](#upgrade-epld). | `show install all impact epld bootflash:<file>`, `install epld bootflash:<file> module all`, `show version module <slot> epld` |

There is no `install add`, no package cleanup and no **Commit**. **Firmware (CPLD)** does not apply.

**Transfer in detail**

- An image that is already on the switch and matches is not copied again. Each supervisor that already holds it then needs only a tenth of the image size free.
- Plexus copies to the active supervisor only. The switch copies the image to a standby supervisor during the install.
- With **Skip image checksum**, the file size is compared instead.
- The switch's replies to the last two commands are in the device log in full. Anything but a clear yes fails the device. Each may take up to 30 minutes.
- A module that would be disrupted is only a warning here when **ISSU** is on: the image is still good for a normal upgrade. Activate refuses it.

**Activate in order**

1. If the switch already runs the target, nothing is installed. The device goes to the checks in step 7.
2. Repeats the checks of the image, the switch and, for a [vPC pair](#vpc-pairs), the peer. Nothing has been changed so far.
3. Reads the state and saves the configuration with it. If the state cannot be read, or `copy running-config startup-config` does not report `Copy complete`, the install is not sent.
4. Sends `install all nxos`. The switch shows a table of modules and asks whether to continue. Plexus answers `y` once, and only when the table says every module can boot the image (with **ISSU**: and none is disrupted). Otherwise it answers `n`, or nothing where `n` is not a possible answer, and the device fails with "Activate not started, nothing was changed". No question within 30 minutes is a failure too.
5. Reads the install's output for up to 60 minutes. If the install fails, the device shows the reason from `show install all failure-reason` and the release that runs. A late failure can still reload the switch.
6. Waits for the switch to answer again and for its install to end: up to 20 minutes, 40 on a modular chassis or with two supervisors, 60 with **ISSU**. Do not power cycle a switch that is slow to come back; look at the console.
7. Checks the release and `show install all status`, and waits up to 20 minutes (30 on a modular chassis or with two supervisors) for the modules and the standby supervisor. Every module for which `show module` lists a release must run exactly the target: `10.6(3)` is not `10.6(3s)`. Then it compares the state with the one read in step 3, as described in [State checks around the upgrade](#state-checks-around-the-upgrade). The device is verified only when the comparison passes.

If Plexus restarts during the reload, run **Activate** or **Verify** again. The state read before the install is stored, so the comparison is still made and nothing is installed twice. A switch that was upgraded outside Plexus has no such state: it shows **On target, not compared** and is not verified.

**ISSU** adds `non-disruptive` to the command. It is refused when any module would be disrupted, when POAP is on for the next boot (`boot poap enable`), when onePK is on (`feature onep`), when `show boot` or `show feature` does not say whether they are on, and for a downgrade. A fixed switch does not need a standby supervisor for it. After an ISSU to 10.5(3) or later the log warns "Reload still needed": the new BIOS and EPLD take effect only after a reload. Plexus does not reload the switch for that. An ISSU that fails partway makes the switch reload, and traffic stops.

**Skip EPLD upgrade (NX-OS)** adds `skip-epld` to the command.

### Upgrade EPLD

EPLDs are the programmable hardware of the modules. From 10.5(3) `install all` upgrades them with the release. **Upgrade EPLD** is an optional step after **Verify** for the cases it does not cover: the switch came from a release before 10.5(3), **Skip EPLD upgrade (NX-OS)** was on, the release is 10.5(2) or older, or the secure boot fix left the IO FPGA alone. No other step starts it, and it cannot be scheduled. It appears when the campaign holds an NX-OS switch; other devices are marked **Not applicable**.

Which file it installs from:

- From 10.5(3), the NX-OS image itself. Nothing has to be set.
- Up to 10.5(2), a separate EPLD image. Upload it to the image library, then map a part of the model to it under **EPLD images (NX-OS)** in the campaign. Take the EPLD image of the release that the switch runs; another one is only a warning in the log.

What it does on each switch:

1. Checks that **Verify** has passed and the switch still runs the target, that no configuration session is open and no install is running, and that the modules are healthy.
2. Compares the file on `bootflash:` with the server's copy, and copies it when it is missing or differs.
3. Asks the switch which EPLDs need an upgrade (`show install all impact epld`). If none does, the step is done and nothing is sent.
4. Saves the configuration and sends `install epld ... module all`. Plexus answers `y` once, and only when every module that needs an upgrade is `Upgradable`. No question within 30 minutes is a failure.
5. **The switch reloads and stops forwarding.** Do not power cycle it while its EPLDs are programmed. Plexus waits up to 40 minutes for it to answer, then for its modules.
6. Reads `show version module <slot> epld`. The step is done only when every EPLD shows the version from the table in step 3.

If Plexus restarts during the reload, run **Upgrade EPLD** again. It asks the switch first, so nothing is installed twice.

A chassis with two supervisors is refused: its EPLDs are upgraded by hand, the standby first. After an **ISSU**, a step that sends nothing does not replace the reload that the new BIOS and EPLD still need; the log says so again.

**On a vPC pair** the switches go one at a time, the primary first, also when they are in different campaigns, and never while Plexus activates the other one.

- Before a switch is reloaded, vPC must be healthy on it, and on its peer when the campaign holds the peer too.
- The second switch goes only after the first one's versions were checked and the vPCs that were up before are up again. Plexus waits up to 30 minutes for that. After it, the switch shows "Waiting for the vPC pair" with what is missing. Repair the pair and run **Upgrade EPLD** again. Nobody can confirm this wait away.
- If the first switch failed after the install was sent, or a restart cut it off, the second is not touched until **Upgrade EPLD** has passed on the first.
- When the two are in different campaigns, Plexus reads the pair from one side only. Check yourself that every vPC is up again on the first switch before you start the second.

### Hold before commit on NX-OS

NX-OS has no commit: `install all` makes the new release permanent, and no timer rolls it back. **Hold before commit** therefore holds nothing. The upgrade goes on, and the log says "This platform commits during the activate; there is nothing to hold".

A comparison that does not pass fails the device, with the reasons. The switch keeps running the new release. Look at the switch, then run **Verify** (or **Activate**, which installs nothing) to compare again, or roll back. To look at one switch before the next, select the devices of each Activate yourself.

### Rollback on NX-OS

Nothing rolls back by itself, and Plexus sends no command that does. To go back, make a campaign with the earlier image and run the same steps. It is a normal upgrade in the other direction: the switch reloads, ISSU is refused, and the switch checks its configuration against the older release first.

- Going back from 10.5(1), 10.5(2) or 10.5(3) to 10.4(6) or a later 10.4 is refused: go to 10.5(4)M or later first.
- Plexus does not restore the configuration. The backups are on the campaign's **Backups** tab and in **Config Backups**.
- **Cancel** stops Plexus from watching. It sends the switch nothing that stops an install, so an install that has started goes on. Run **Verify** afterwards.
- A switch that does not come back needs the console.

### Two supervisors

NX-OS has no switch stacks. A chassis with two supervisors is upgraded with one `install all`, sent to the active one.

- Both supervisors need free space on their bootflash. If Plexus cannot read whether there is a second supervisor, Transfer is refused.
- The standby must be in HA standby before Activate, and again after it. A standby or module that is missing afterwards fails the device.
- **Allow a degraded chassis** lets Activate go on with a module or standby that is not healthy, but not with **ISSU**. It does not lift the power supply and fan check, nor Prestage's health check.

### vPC pairs

Two switches that form a vPC pair are upgraded one at a time, also when they are in different campaigns. Plexus recognises them from `show feature`, `show vpc brief` and `show vpc role`. Select both in one Activate where you can. Only then are both states read before either switch is touched, and only then does Plexus pick the order: the primary (or operational primary) first, unless the other one already runs the target or its last install did not end well.

1. The first switch is upgraded. While the two run different releases, only its modules, supervisors, power supplies and fans are compared. It then shows **Upgraded, pair check pending**.
2. If the first switch failed, the second is not touched: "Its vPC peer ... did not upgrade cleanly".
3. If the pair is healthy, the second switch goes on by itself. If not, it shows **Waiting for confirmation** with what is wrong, and nothing is changed on it.
   - **Upgrade second peer** goes on. Hosts may lose connectivity when the switch reloads. Only the campaign's creator or an admin can do it, with a reason of 10 to 500 characters that goes to the audit log. It lifts no other check. **Commit all waiting** never includes such a switch.
   - Or repair the pair and run **Activate** on both switches again.
   - **Cancel** leaves the pair on two releases.
4. When both run the target, both are compared in full, and vPC must be healthy: peer adjacency, keep-alive, configuration consistency and peer-link. Each switch that shows a loss fails.

When the two switches are in different campaigns, or only one is in a campaign, run **Verify** on the first one after the other is upgraded. The wait and the order are stored, so they survive a restart of Plexus. A switch whose upgrade was cut off blocks its peer until **Activate** or **Verify** has run on it, also when the peer is in a campaign for another release.

The order also holds when more than one Plexus server runs on the same database. A switch whose pair is being worked on by another campaign or server shows "Waiting: its vPC pair is being upgraded" in the live output and goes on when the other one is done. If Plexus loses the database connection that keeps the pair, a switch that was not touched yet fails with "Plexus could not make sure that nothing else upgrades its vPC peer now". Nothing was sent to it: run the step again.

An earlier upgrade counts only while the switches still run its release. If the pair was moved back outside Plexus, select both switches in one Activate: both are read, and the primary goes first again. With only one of them selected, Activate can stop with "Its vPC peer ... may have been moved back since". Run **Verify** on that peer first. If it runs the old release, Verify reports a version mismatch and the pair starts over. **Verify** on a switch that was not upgraded yet does not change the order either.

### What is refused

The device fails with the reason, before anything is installed.

| Reason | Step |
|---|---|
| `show version` shows no NX-OS release | Prestage, Activate |
| A configuration session is open, an install is running, or the configuration was not saved | Prestage, Activate |
| A module, supervisor, power supply or fan is not healthy, CPU is over 80 percent or memory over 90 percent, or one of these except power and fans cannot be read | Prestage (**Skip health check** lifts it), Activate (see below) |
| The file name is not an NX-OS image name, or does not fit the model | Transfer, Activate |
| 10.5(1) to 10.5(3) going to 10.4(6) or a later 10.4; 10.4(6) going to 10.5(1) to 10.5(3); 10.4(6) or 10.4(7) going straight to 10.6 | Transfer, Activate |
| Not enough free space on a supervisor's bootflash, or it cannot be read | Transfer |
| The SCP server is off and the image has to be copied | Transfer |
| The image on the switch is missing or differs from the server's copy | Activate (Transfer copies it again) |
| The switch reports an incompatible configuration, a module that cannot boot the image, or gives no clear answer | Transfer, Activate |
| **ISSU** is on and not possible | Activate |
| The state before the upgrade cannot be read | Activate |
| The vPC state, domain or role cannot be read, the peer did not upgrade cleanly, or it may have been moved back since an earlier upgrade | Activate |
| More than two devices of a campaign report the same vPC pair | Activate, Upgrade EPLD |
| The database did not answer, so Plexus cannot tell whether something else upgrades the vPC peer | Activate, Upgrade EPLD |
| **Verify** has not passed, or the switch no longer runs the target | Upgrade EPLD |
| The chassis has two supervisors, or a module that needs an EPLD upgrade is not `Upgradable` | Upgrade EPLD |
| The release is 10.5(2) or older and the campaign has no EPLD image for the model | Upgrade EPLD |
| The vPC peer did not pass **Upgrade EPLD**, or was cut off in it | Upgrade EPLD |

In Activate, **Skip health check** lifts only the CPU, memory, power supply and fan checks, and **Allow a degraded chassis** only the module and standby checks. No option lifts the session, install, save, name, release and image checks; **Skip image checksum** replaces the MD5 with the file size.

Plexus knows only the release steps listed above. For every other step the switch decides, so read Cisco's upgrade matrix for your releases first.

### Limits

- A switch in ACI mode is not recognised as one. Do not add it to a campaign.
- Fabric extenders have no step of their own.

## Cisco IOS-XR

The same campaigns upgrade Cisco IOS-XR routers (device type `cisco_xr`). The buttons, scheduling, approval, cancel and the live log work as they do for the other platforms; this section describes what is different. The steps in [Work](#work) and the scenarios in [Roll Back / Backout](#roll-back--backout) do not apply.

The checks follow Cisco's *IOS XR Setup and Upgrade Guide, Cisco 8000* and the install guides for the ASR 9000 and NCS 5500, and are tested with invented router output. Nothing here has run on a router yet. Try the upgrade on a lab router first, with console access, and read each step's log before you run it on a router in service.

### Before you start

- The router is in the inventory with device type `cisco_xr`. Each step reads `show version` first and stops, sending nothing, when it does not report an IOS XR release.
- The image is an ISO or golden ISO whose name passes the rules under *Image names* below, and the router has free space for it (Transfer checks).
- No install is open on the router. Prestage and Activate refuse one unless the campaign option **Commit a pending install before activating** applies (see [What is refused on IOS-XR](#cisco-ios-xr), below).
- The maintenance window covers the whole install. The router reloads when the install is ready, which can be long after the command is sent (see the steps below).

### Image names

Upload the ISO under the name Cisco gave it. Plexus reads the release from the name, and the name must follow these rules:

- It ends in `.iso`, starts with a letter or digit, and uses only letters, digits, dots, underscores and hyphens.
- It holds the release as three numbers, `N.N.N`. The first such number is the release: `8000-x64-24.4.2.iso` is 24.4.2. A release of `7.11.2` is not `7.11.21`: the router must run exactly the release in the name.
- A golden ISO (a name with `golden` or `giso` in it) may carry a label after the release, as in `8000-golden-x86_64-24.4.2-1337.iso`. The router's `Label` line in `show version` must then be `1337` or `24.4.2-1337`. A golden ISO with a new label on the release already running is copied and installed.
- A file that is not a golden ISO gets a log warning, unless it is named `8000-x64-…`: it holds no optional packages, so any the router has are removed.
- The running release must be 6.5.2 or later. An older router is refused and must be upgraded by hand.

The upload does not check an IOS-XR name. Transfer refuses a name that breaks these rules before anything is copied. The campaign's image map picks the file for each model, as on the other platforms; Plexus does not check that the file fits the router's model.

The image goes to `harddisk:`. The campaign's default destination (`flash:`) means `harddisk:` on this platform; any other folder is refused.

### Steps and commands

| Step | What it does on the router | Commands |
|---|---|---|
| **Prestage** | Reads the release and model. Refuses a running install or one left open. Runs the health check (redundancy and nodes; see below). Backs up the running configuration. Changes nothing installed. | `show version`, `show install request`, `show install committed summary`, `show install active summary`, `show redundancy summary`, `show platform`, `show running-config` (backup), `show install upgrade-matrix iso /harddisk:/<file>` (only when the file is already on `harddisk:`; logged, refuses nothing), `show hw-module fpd` (warns only) |
| **Transfer** | Refuses a bad name, checks the free space, copies the image to `harddisk:`, and compares its MD5. | `show media`, the copy, `show md5 file /harddisk:/<file>`. With **Skip image checksum**: `dir harddisk:<file>` and its size instead |
| **Activate** (outage) | Repeats the checks, reads the state, backs up the configuration, starts the install and follows it until the router reloads. Then checks and compares, and holds or commits. | `show install request`, the two install summaries, `show redundancy summary`, `show platform`, `install replace /harddisk:/<file> noprompt`, then `show install request` every 60 seconds |
| **Verify** | Checks the release and label, the nodes, the standby and the firmware, and compares the state. Changes nothing on the router. | `show version`, `show platform`, `show redundancy summary`, `show hw-module fpd`, the two install summaries, `show install request`, `show install history last transaction verbose` (logged only) |
| **Commit** | Sends `install commit` only while the new release is still open, then confirms the result. | The reads of Verify, then `install commit`, then `show version` and the two install summaries again |

- **The reload comes when the install is ready.** `install replace` returns at once. Plexus then asks `show install request` every 60 seconds until the router reloads (the session drops) or the install ends. The wait is the install timeout: 3600 seconds by default. A campaign created through the API can set `xr_install_timeout` in seconds; values outside 60 to 7200 are brought into that range. If the install fails, the device fails with the router's text and Plexus logs `show install log detail`. If the install ends with no reload and the old release still runs, the device fails.
- **After the reload** Plexus waits for SSH, then for an install that `show install request` still lists as in progress, then for every node and the standby, and for any firmware the router is upgrading itself. During **Activate**, the wait for SSH and for the install is first limited by the campaign's `verify_wait` (seconds; 2400 by default on IOS-XR). An install still in progress when that runs out, or found by **Verify**, is waited for up to `chassis_health_wait` (seconds, 1800 by default), which also limits the waits for the nodes and the firmware. It waits while firmware is upgrading, and warns about firmware that is not current. It never upgrades firmware and never reloads for it.
- **Prestage's health check** reads the standby and the nodes. It does not judge CPU or memory on this platform: Plexus has no IOS-XR reading for them. It does not read power supplies or fans either. The comparison after the reload covers the areas listed under [State checks around the upgrade](#state-checks-around-the-upgrade).
- **Install state.** The install is open when the active summary differs from the committed one. Plexus reads both summaries before it starts, and after the reload.

### Hold before commit on IOS-XR

**Hold before commit** works on this platform.

- With it on, a router whose comparison passes stops before `install commit` and waits for **Commit**. A failed comparison also stops there, with its reasons.
- There is no auto-abort timer. The device has no deadline, and its row says what a reload would do. Nothing rolls the router back on a timer; what a reload does depends on the releases (see [Rollback on IOS-XR](#rollback-on-ios-xr)).
- **Commit** with a reason lifts a failed comparison and sends `install commit`. Without a reason a failed comparison refuses it.
- **Cancel** sends nothing to the router. It keeps the new release until a reload.
- **Read timer** finds no timer here: it reads the install state again and updates what the row says a reload would do.
- With it off, a passed comparison goes straight on to `install commit`, and the device is verified.
- If the router has committed the release itself, there is nothing to hold. A passed comparison verifies the device with the warning "The router committed the new release itself; there was nothing to hold". A failed one fails it with "Already committed: go back with a second install replace of the previous image". **Commit** then sends nothing and only confirms.
- **Activate** or **Verify** on a router that already runs the target installs nothing and sends no commit. It compares the state, then waits for **Commit** while the release is uncommitted.
- An install state that cannot be read after the reload holds the device with the verdict `unread`. Plexus does not treat the release as committed when it cannot read the state.

### Upgrades that commit by themselves

On a Cisco 8000, two cases commit the upgrade without `install commit`. Plexus knows both before anything is sent, from the releases:

| Case | With Hold before commit on | With it off |
|---|---|---|
| The change crosses the disk encryption boundary: one release below 25.2.1, the other 25.2.1 or later | Refused, nothing sent | A warning, and the upgrade goes on |
| A downgrade to a release below 25.4.1 | Refused, nothing sent | A warning, and the upgrade goes on |

- A router whose model cannot be read counts as a Cisco 8000. Plexus does not read the ASIC or check disk encryption.
- On an ASR 9000 or NCS router the same cases are not refused. With Hold before commit on, the log says the vendor guide Plexus follows does not cover them.
- Before any upgrade across the boundary on a Cisco 8000, the log warns that a router with disk encryption keeps only up to 1 GB of `harddisk:`, so the previous ISO and anything else needed must be copied off first. A downgrade is always logged with its caveats: the Type 6 master key and the configuration history are lost, and crypto keys and certificates must be made again. A downgrade across the boundary on a Cisco 8000 also erases `harddisk:`.
- For every other upgrade, the state read after the reload decides whether anything is open to commit.

### Rollback on IOS-XR

Plexus sends no rollback command. The text the operator sees (device row and log) depends on the releases, and it is the first row that fits:

| Releases | What a reload before `install commit` does | Text shown |
|---|---|---|
| The upgrade committed itself | Nothing is open | "Already committed: a reload will not undo it" |
| Both below 25.2.1 | Returns to the old release | "A reload returns to the old release" |
| Both 25.4.1 or later | Returns to the old release on a router with disk encryption | "On a router with disk encryption a reload returns to the old release and undoes this upgrade. Do not reload it unless you mean that" |
| Any other pair | May not return to the old release; the router may boot the new one | "A reload may not return the old release; go back with install replace of the previous image" |

- The third row is shown from the releases alone. Plexus does not check disk encryption, so on a router without it, read the text as a warning.
- **A failed or unexpected reload during the install.** Where both releases are below 25.2.1, no console advice is added. Otherwise the failure adds "After this release change it may not recover by itself: check it on the console". Plexus sends nothing more to the router once it has failed the device. If the router comes back on the new release, the checks and the comparison run as after a planned reload, and the result holds or fails the device. If it comes back on the old release, the device fails. If it does not come back within the install timeout, the device fails.
- **Going back** is a new campaign with the previous ISO. Plexus does not keep that ISO for you: copy it off `harddisk:` before you start. A downgrade to a release below 25.4.1 on a Cisco 8000 commits itself, so Hold before commit refuses it (see the table above).
- Plexus does not use `install rollback`, which Cisco's guide says does not change releases from 25.2.1.
- **Cancel** on a held device sends nothing. The router stays on the new release until a reload.

### Stacks and redundant pairs on IOS-XR

IOS-XR has no switch stack. What Plexus checks is the route processor pair and the nodes:

- **Two route processors.** Before Activate, a standby that is present must be ready (`show redundancy summary`). Otherwise Activate refuses with "Redundancy check failed". After the reload the standby must be ready again before the comparison and any Commit. NSR not ready on the standby is a warning. Which route processor is active may change, and that is not a failure.
- **Both route processors reload together.** One `install replace` upgrades the whole router, so traffic stops for the reload. The device log names what reloads: both supervisors and every line card when the router has two route processors. Plexus does not upgrade one route processor, then the other.
- **Nodes.** Activate refuses a node that is not running ("Module check failed"). **Allow a degraded chassis** lets Activate go on with a standby or node that is not ready, not with ISSU.
- **Multi-chassis systems** (nodes in more than one rack in `show platform`) are refused. Upgrade them by hand.
- **Several SDRs** are not checked. Check them by hand before you upgrade the router.
- **Two routers that are a redundant pair** (HSRP, VRRP) are not known as a pair. If two routers of one campaign share an HSRP or VRRP address, the log warns, when one of them activates, that the other is not verified yet. Activate the two in separate runs and check the first before the second.

### What is refused on IOS-XR

Refused means the device fails with the reason and nothing is sent for that step.

| When | Refused with | Step |
|---|---|---|
| The file is not an `.iso`, or has no release in its name | "IOS-XR upgrades need an ISO or golden ISO with the release in its name" | Transfer, Activate |
| The running release is below 6.5.2 | "This release is too old for install replace (...); upgrade it by hand" | Transfer, Activate |
| The destination is not `harddisk:` | "IOS-XR images are installed from harddisk: only" | Transfer, Activate |
| **ISSU** is on | "ISSU not supported on cisco_xr; disable the ISSU option or use a full reload" | Activate |
| A multi-chassis system | "This is a multi-chassis system (racks ...). Upgrade this system by hand" | Activate |
| An install is running | Prestage: "An install is already running on the switch; wait for it to end". Activate: "Another install is running on the router. Activate was NOT sent." | Prestage, Activate |
| An install is open (active differs from committed) | Prestage: "An install is left open on the device (...); commit it or reload first. Nothing was changed". Activate: "An install is left open on the router: ... Commit it on the router ('install commit' keeps the running version) or reload first" | Prestage, Activate |
| Not enough space (`show media`: `rootfs:` above 92 % used, or less free than twice the image; `harddisk:` less free than the image plus 1 GB, or than 1 GB when a matching copy of the image is already there) | "Not enough space: ..." with the figures. Remove old `.iso` and `.tar` files and try again | Transfer |
| The copy's MD5 differs (or, with **Skip image checksum**, its size) | "MD5 mismatch after transfer" or "Image size mismatch: ..." | Transfer |
| A Cisco 8000 upgrade that commits itself, with Hold before commit on | "This upgrade commits itself and cannot be held: ... Nothing was sent" | Activate |
| A standby that is not ready, or a node that is not running | "Redundancy check failed: ..." or "Module check failed: ..." (**Allow a degraded chassis** overrides) | Activate |
| The router is not healthy after the reload | "Chassis not healthy ..." | Commit |
| The router runs another release than the target | "The switch runs ..., not the target ...; nothing was committed" | Commit |
| An install is running, or its state cannot be read | "An install is running on the device; wait for it to end", or "The install state could not be read ..." | Commit |
| Something other than the running release is open | "Something other than the running release is open on the switch ... Close it on the switch first" | Commit |

- An unexpected question from the router during the install is not answered. The session is closed and the device fails with the question's text.
- A failed install command fails the device with the router's text, which Plexus shows in the device log.

### Not done by Plexus on IOS-XR

- No `install add`, `activate`, `commit` of single packages, SMUs or `install remove`. One ISO replaces the software.
- No ISSU. No rollback command. No firmware upgrade, and no reload for firmware.
- No check of the router's model against the file, of whether it is 32-bit or 64-bit, of disk encryption, or of optional packages beyond the warning above.
- No upgrade of several SDRs or of a multi-chassis system.
- No hitless upgrade of a redundant pair.

## Juniper Junos

The same campaigns upgrade Junos devices: EX and QFX switches, standalone or as a Virtual Chassis, MX and other routers with one routing engine, and SRX firewalls that are not in a chassis cluster. The device must be in the inventory with device type `juniper_junos`; an address typed into the campaign is treated as a Cisco switch. Scheduling, approval, cancel and the live log work as they do for Cisco switches.

Prestage, Transfer, **Check status**, Activate and Verify are supported.

The command output Plexus reads comes from vendor documentation and has not been checked on every platform and release. Upgrade one device of each model first. A refusal check, release, free space or MD5 that cannot be read stops the device.

### Junos prerequisites

- An account that can run the `request system` commands below, read the whole configuration, and open a shell: the copy needs one.
- No graceful switchover (GRES), nonstop routing or nonstop bridging in the configuration. Plexus never removes them; take them out before the upgrade and put them back afterwards.
- Nobody else's work open on the device. Plexus cannot see uncommitted configuration edits, a pending `commit confirmed` or a package someone else has added, and a reload can discard or apply them.

### Junos image names

Upload the vendor's `.tgz` file in **Images** with its original name. The upload fills in **Version** from the name, but not **Model Pattern**. The upgrade needs neither: it reads the release from the file name and picks the image from the campaign's image map, where the pattern is part of the model `show version` prints (for example `EX4300`).

| Package name starts with | Accepted for |
|---|---|
| `junos-install` | Every supported family. When the name carries a family (`-ex-`, `-qfx-`, `-mx-`, `-srx-`, `-srxsme-`), it must be the device's; EX4600-series models also take a QFX package |
| `jinstall` | QFX, MX and other routers. EX switches need a name that carries `-ex-`, such as `jinstall-ex-...` |
| `junos-srxsme` | SRX |
| `junos-arm-32` | EX2300 and EX3400 |

The name must hold exactly one whole Junos release, such as `23.4R2.13`, `23.4R2-S4.11` or `15.1X49-D75.5`. For example, `junos-install-ex-x86-64-23.4R2.13.tgz` gives `23.4R2.13`. Releases are compared whole: a device on `23.4R2-S4.11` is not on `23.4R2.13`.

### Junos steps and commands

| Step | What it does | Commands that change the device |
|---|---|---|
| Prestage | Checks what is refused, then CPU, memory, line cards, power supplies, fans and major alarms, and backs up the configuration. Lists the files a storage cleanup would delete (`request system storage cleanup dry-run`, which also rotates logs), writes them in the device log and deletes them | `request system storage cleanup no-confirm` |
| Transfer | Checks what is refused and the free space (`show system storage`), copies the package to `/var/tmp/` with SCP, compares its MD5 (`file checksum md5 /var/tmp/<package>`) with the server copy, and has the device check its configuration against it (`request system software validate /var/tmp/<package>`). Installs nothing | The copy itself |
| Check status | Reads the release and what is refused, and compares the MD5 of the package on the device with the server copy | None |
| Activate (**outage**) | Checks what is refused, the package and its MD5, line cards, power supplies, fans and major alarms. Stores the state and the configuration. Then installs and reloads in one command, waits for SSH, and compares the device with what was there before | `request system software add /var/tmp/<package> reboot` |
| Verify | Reads the release, the members, the chassis and the alarms. When an Activate was cut off or failed after the reload, compares the state as Activate does | None |

**Prestage**

- CPU over 80% or memory over 90% fails the health check. **Skip health check** skips only the health check, never the refusals.
- The cleanup is skipped with a warning when the list cannot be read, when it holds the target package or anything in `/var/sw/pkg` (which a rollback needs), when no image matches the model, and on releases before 17.3R1.
- A campaign created through the API can set the option `copy_to_alternate`. Prestage then copies the running release to the alternate partition of an EX switch with `request system snapshot slice alternate`, over what is there. A copy that fails fails the device. Other families and the EX4650 skip it with a warning, and so does a device that already runs the target release, so the old release stays there. It is off by default and has no control in the campaign form.

**Transfer**

- The campaign's flash destination is not used; packages go to `/var/tmp/` only.
- It needs 2.2 times the package size free, or 1.1 times when the package is already there.
- A package that is already there with the right MD5 is not copied again. One with another MD5, such as a copy that was cut off, is copied again, also with **Skip image checksum** on.

**Check status**

| What the device shows | Result |
|---|---|
| The target release on every member, and no Activate run here is still to be verified | Every step is marked done |
| The target release after an Activate that was not verified | Transfer is marked done. The device is not marked upgraded: run **Verify** |
| The target release, but not on every Virtual Chassis member | Transfer is marked failed and the message names what is missing |
| The old release, and a cut-off Activate may still be installing | The checkmark is kept and the message says so |
| Something that is [refused](#what-is-refused-on-junos) | Transfer is marked failed with the reason |
| The package with the right MD5, after a Transfer that finished | Transfer is marked done, ready to activate |
| The package with the right MD5, but Transfer did not finish | Transfer is left pending. Run it to have the device check its configuration; the package is not copied again |
| The package with another MD5 | Transfer is marked failed. Run it again |
| No package | Transfer is left pending |

Major alarms and bad power supplies, fans or line cards are warnings here. Activate decides on them.

**Activate**

- **Allow a degraded chassis** accepts a bad line card, power supply, fan or major alarm that is there before the reload. It lifts none of the refusals.
- No question the device asks is ever answered. The device fails instead, and the session is closed.
- Plexus waits up to 30 minutes for SSH after the reload, 45 for a Virtual Chassis. Do not power cycle a slow device.
- The device passes when it runs exactly the target release, no line card, supply or fan is newly bad, there is no new major alarm, and its state matches the one from before (see [State checks around the upgrade](#state-checks-around-the-upgrade)). The chassis has 20 minutes to settle, 30 for a Virtual Chassis, and the state 5 more.

**When the configuration check is left out.** The vendor's procedure does not allow it for these moves. Transfer skips `request system software validate`, and Transfer and Activate log a warning.

| Move | Command Activate sends |
|---|---|
| From a release before 21.2R1 to 21.2R1 or later | `request system software add /var/tmp/<package> no-validate reboot` |
| SRX300, SRX320, SRX340, SRX345 or SRX380 to 24.4R1, from 23.4R2-S3 or 24.2R2 with the `junos-install-srxsme` package | `request system software add /var/tmp/<package> no-copy no-validate reboot` |

**When Activate is cut off.** If Plexus restarts or the run is cancelled during Activate, run Activate again:

- On the target release, the device is compared with the state stored before the upgrade. It is not installed again. With no stored state it fails with "its state was not compared", and you check it by hand.
- On the old release, the install may still be running. Plexus waits until 30 minutes after it was sent (45 for a Virtual Chassis, or when no state was stored) before it sends anything.

Until that time has passed, Prestage and Transfer fail with "may still be installing" and change nothing on the device. Running them does not start the wait again.

### Hold before commit on Junos

There is nothing to hold. A Junos device runs the release it booted, so there is no software commit, no auto-abort timer and no **Commit** button. With **Hold before commit** on, Activate logs "This platform commits during the activate; there is nothing to hold" and finishes as usual. The Junos commands `commit` and `commit confirmed` act on the configuration, not on the software.

A failed comparison therefore fails the device. It stays **failed** until **Verify**, or Activate again, finds its state back, or until someone accepts the difference. None of these installs the release a second time.

For a difference that is expected and will stay, such as a port that is meant to stay down, use **Accept state** on the device's row. It asks for a reason of 10 to 500 characters and runs **Verify** again. The release, the members, the chassis and the alarms are checked as usual; only the state comparison is lifted, including any difference that has appeared since the one shown. The device is then verified. The reason and the differences are recorded in the audit log, kept on the device with the user who gave it, and logged in the device log. Only the campaign's creator or an admin can do this. A device with no state stored before Activate cannot be accepted.

### Junos rollback

Plexus never sends a rollback. The failure message gives the steps for the device:

1. `request system software rollback` returns to the package installed before this one. On an EX4200 Virtual Chassis, add `all-members`.
2. `request system reboot` makes it take effect. This is a second outage.
3. If Prestage copied the old release to the alternate partition and the switch cannot run its current one, `request system reboot slice alternate` boots the copy.

SRX300-series firewalls cannot roll back from 24.4R1 or later this way. Install the older package by hand as a downgrade.

### Junos stacks and HA pairs

| Setup | Supported |
|---|---|
| EX or QFX Virtual Chassis | Yes, without GRES, nonstop routing or nonstop bridging. One install is sent to the primary and **every member reloads together**, so the whole stack is off the network |
| Two routing engines | No. Use the vendor's dual-engine procedure |
| SRX chassis cluster | No |
| MX Virtual Chassis, QFabric, Junos Fusion | No |

On a Virtual Chassis, every member must be present before each step and needs the free space on its own. After the reload every member must be present again and show the target release. Prestage cleans the primary member only.

### What is refused on Junos

Prestage, Transfer and Activate check these before they change anything. No campaign option lifts them:

- GRES, nonstop routing or nonstop bridging in the configuration, also inside a configuration group. A deactivated line does not count.
- Two routing engines, an SRX chassis cluster, a Virtual Chassis of anything but EX or QFX, QFabric and Junos Fusion.
- A Virtual Chassis member that is not present.
- Junos OS Evolved, and VM host packages.
- VM host platforms, which need the vendor's own VM host install command:
  - always: ACX5448, MX204, MX301, MX304, MX2008, MX10003, MX10004, MX10008, MX10016, NFX series, PTX1000, PTX10001-20C, PTX10002-60C, PTX10008, PTX10016, QFX10002-60C, SRX1600, SRX2300, SRX4120, SRX4300 and SRX4700.
  - by the routing engine fitted: MX240, MX480, MX960, MX2010, MX2020, EX9204, EX9208, EX9214, PTX3000, PTX5000, SRX5400, SRX5600 and SRX5800. The refusal names the engine, such as `RE-S-2X00x6`. With an older engine, such as `RE-S-1800x4`, the device is accepted.
- The **ISSU** option: in-service upgrades are not supported.
- A downgrade, or two releases Plexus cannot put in order.
- A package that does not fit the model, or whose name gives no single release.
- An SRX300-series firewall going from a release before 24.4R1 to one after it, or to 24.4R1 from anything but 23.4R2-S3 or 24.2R2.
- A device whose model, release, configuration, routing engines, Virtual Chassis or (on SRX) cluster state cannot be read.

For the messages and what to do about them, see [Troubleshooting](#appendix-e-troubleshooting).

## Cisco IOS

Classic Cisco IOS devices (device type `cisco_ios`) are upgraded by the same campaigns, but not by the same steps as IOS-XE. A classic IOS device boots one image file from flash, chosen by its boot variable. There is no install mode, no `install commit` and no automatic rollback.

This section applies when `show version` reports classic IOS. The device decides, not the inventory: a `cisco_ios` device that reports IOS XE gets the IOS-XE steps above, a `cisco_xe` device or an address typed into the campaign that reports classic IOS gets these, and the log says so.

| Device | Image | Supported |
|---|---|---|
| Catalyst 2960-X and 2960-XR, standalone | `.bin` or `.tar` | Yes |
| Catalyst 2960-X and 2960-XR, stacked | `.tar` only | Yes |
| Classic IOS routers | `.bin` only | Yes, when the image is for the platform `show version` names |
| Any other classic IOS switch | - | No: Activate refuses it |

These steps are tested against simulated devices, not yet on real hardware. Try them on a lab device of the same model first.

### Image names on Cisco IOS

Keep Cisco's file name. Plexus reads the platform and the release from it:

| File name | Platform | Release |
|---|---|---|
| `c2960x-universalk9-mz.152-7.E8.bin` | `c2960x` | 15.2(7)E8 |
| `c2960x-universalk9-tar.152-7.E8.tar` | `c2960x` | 15.2(7)E8 |
| `c2900-universalk9-mz.SPA.159-3.M3.bin` | `c2900` | 15.9(3)M3 |

Releases must match exactly: 15.2(7)E is not 15.2(7)E8. The platform must be `c2960x` on a 2960-X, `c2960xr` on a 2960-XR, and on a router the platform of the software it runs now.

In the image library:

- **Version** is read from the file name, for example `15.2(7)E8`. **Model Pattern** stays empty after the upload of a classic image: fill it in yourself. The upgrade reads the release from the file name, not from **Version**.
- The campaign's image map matches the pattern against the model, for example `2960X`. A 2960-XR model also contains `2960X`, so give it its own row with `2960XR`: the longer pattern wins. A router's model is the one in the line of `show version` that gives its memory, for example `CISCO2911/K9`: the pattern `2911` matches it.
- Compare the **MD5** with Cisco's download page. Plexus only proves that the copy on the device equals the copy on the server.

### Before you start on Cisco IOS

- SSH version 2, the SCP server and privilege 15 are needed, as in [Appendix B](#appendix-b-switch-prerequisites). Install mode is not. Plexus does not turn the SCP server on.
- Check in the release notes that the device has enough DRAM. Plexus does not check it.
- Have console access. If the device does not boot, that is the only way in.

### Steps and commands on Cisco IOS

The commands use `flash:`, the default destination. `<new>` is the image file, `<old>` the image the device runs now.

| Step | Commands on the device | What it does |
|---|---|---|
| Prestage | `show version`; `show boot` (router: `show bootvar`); `show switch` (switches); `show processes cpu`; `show running-config`; `write memory` | Logs the running image, the configuration register and the stack members. Checks CPU and the stack, not memory. Backs up and saves the configuration. Deletes no image. |
| Transfer | `dir flash:`; the copy by SCP; `verify /md5 flash:<new>`; `write memory` | Checks the file type (`.bin` or `.tar`) and the space, copies the image and compares its MD5 with the server's. A matching image already on flash is not copied again. |
| Activate | See below | Changes the boot variable, reloads and checks the result. **This is the outage.** |
| Verify | `show` commands only | Repeats the checks and the comparison made after the reload. Never reloads. On a device that was never activated, only Verify is marked failed; Activate keeps its status. |
| Check status | `show`, `dir` and `verify /md5` only | Reports whether the image on flash is the server's copy, compared as Transfer does, or the device already runs the target. A session lost during the check changes no checkmark. |

**Space.** A `.bin` needs its own size plus 10 percent. A `.tar` needs 2.2 times its size (1.2 times when it is already on flash), and 1.2 times its size on the flash of every stack member. The running image is never overwritten, so the new one must fit beside it.

**Skip image checksum** compares the file size instead. That finds a copy that was cut short, not a damaged one.

**Activate** does this, in order:

1. Runs every check under [What is refused](#what-is-refused-on-cisco-ios). Nothing has changed yet.
2. Reads and stores the state of the device, as in [State checks around the upgrade](#state-checks-around-the-upgrade), and records the running image and the boot variable as the way back.
3. Sets the boot variable and saves:

   Router (the old image stays as the second choice, used when the new file cannot be loaded):

   ```
   configure terminal
   no boot system
   boot system flash:<new>.bin
   boot system flash:<old>.bin
   end
   write memory
   ```

   Standalone switch with a `.bin`:

   ```
   configure terminal
   boot system flash:<new>.bin
   end
   write memory
   ```

   Switch or stack with a `.tar` (this unpacks the image and sets the boot variable):

   ```
   archive download-sw /leave-old-sw flash:<new>.tar
   write memory
   ```

4. Reads the boot variable back on every member and checks that the file it names exists. If not, or if the device rejected a command, it puts the recorded boot variable back, fails the device and does not reload.
5. Sends `reload` and confirms only the "Proceed with reload?" question. At any other prompt it stops and fails the device.
6. Waits up to 20 minutes for SSH, then up to 20 minutes more for the stack members to return.
7. Checks that the device runs the exact release from the new file, that every stack member is `Ready` and that the boot variable still names the new image. Then it compares the state with the one from step 2, and reads it again for up to 5 minutes while something is still missing.

Only a device that passes step 7 is marked verified.

**After an interruption** (Plexus restarted, or the session dropped), run Activate again. It reads the device first:

| Found on the device | What Activate does |
|---|---|
| It runs the target release | Only checks and compares. No second reload. |
| The boot variable names the new image | Repeats the checks, saves again and reloads |
| The boot variable is as it was before, or names only the old image (as after the [rollback](#rollback-on-cisco-ios) below) | Starts from the beginning |
| Any other boot variable | Puts the recorded one back, fails the device and asks you to run Activate again |

An interrupted Transfer is run again the same way: a partial copy of the image is replaced.

### Hold before commit on Cisco IOS

**Hold before commit** has no effect here. The new release is permanent once the device has restarted, so there is nothing to commit and no timer that rolls back. With the option on, the log says "This platform commits during the activate; there is nothing to hold", and the device never shows **Waiting for Commit**.

A failed comparison marks the device **failed**, on the new release. No override reason lifts this. Fix what is missing, then run **Verify** or **Activate**: both compare again with the state stored before the upgrade, without a reload. Or go back by hand, as below.

### Rollback on Cisco IOS

Plexus does not roll back classic IOS, and has no button for it. When a device fails after its reload, or does not come back, its log lists these steps with its own file names filled in:

1. Check that the old image is still there: `dir flash:<old>.bin`.
2. Point the boot variable at it and save.
   - Router: `configure terminal`, `no boot system`, `boot system flash:<old>.bin`, `end`, `write memory`.
   - Switch: `configure terminal`, `boot system flash:<old>.bin`, `end`, `write memory`.
   - Stack: the same as a switch, with `boot system flash:<old>.bin switch all`.
3. Check the boot variable of every member: `show boot` (router: `show bootvar`).
4. Restart: `reload`.
5. Check the release with `show version`, and compare with the state before the upgrade.

These steps set only the old image. If the boot variable listed more files, the "Way back" line earlier in the log shows the full list. You do not have to put that list back before the next Activate.

If the device does not boot at all, boot the old image from ROMmon at the console. Plexus cannot do that.

### Stacks and HA pairs on Cisco IOS

- **A stack is one device.** It takes the `.tar`, and all members reload together. The confirmation of **Activate now (reload)** and **Schedule…** names each stack and how many members will reload, as Plexus last read it in Prestage, Transfer, Activate, Verify or **Check status**. For a device that was not read yet it says that the stack size is not known: run **Check status** first. IOS-XE stacks are not counted there. Every member must be `Ready` and have the running image on its own flash before Activate starts. A member that is missing or not `Ready` after the reload fails the device.
- **An HSRP or VRRP pair is two devices.** Activate them in separate runs and check the first before the second. Plexus warns when another device of the campaign shares the virtual IP and is not verified yet. It does not stop you, and it knows the other device's address only once that device has started its own Activate.
- **A chassis with two supervisors** is refused, and so is **ISSU**.

### What is refused on Cisco IOS

Each of these fails the device before Activate changes anything. Only the MD5 check can be relaxed, with **Skip image checksum**. When an interrupted Activate is run again and refused, the boot variable can already name the new image: the message says so, and any restart would then boot it.

| Refused | What to do |
|---|---|
| The release cannot be read from the image name (an IOS XE image, a renamed file) | Use Cisco's original file name |
| The image is for another platform, or the switch is not a 2960-X or 2960-XR | Map the right image. Upgrade other switches by hand |
| A `.bin` on a stack, or a `.tar` on a router | Use the other file type |
| A stack member is not `Ready`, or `show switch` does not list every member | Repair the stack first |
| The ISSU option, or a second supervisor | Turn ISSU off. Upgrade a chassis with two supervisors by hand |
| Manual boot is on, or a router's configuration register is not `0x2102` or `0x102` | Correct it, or the device would not boot the new image by itself |
| The boot variable or the running image cannot be read, or is not a file on local flash | There would be no way back. Boot from a local image first |
| The running image is no longer on flash (on a stack: on any member) | Copy it back first |
| The image is not on flash, is no longer stored on the server, or differs from the server's copy | Upload it if needed, then run Transfer |
| There is not enough free space, or it cannot be read | Free some space, but keep the running image |
| The state before Activate cannot be read | See the device log |

A 2960-X or 2960-XR is also refused in these cases, which come from Cisco's release notes:

| Refused | What to do |
|---|---|
| From a release before 15.2(3)E3 to one after it | Upgrade to 15.2(3)E3 first, then run a second upgrade |
| From a release after 15.2(3)E3 to one before it | This downgrade is not supported |
| To 15.2(7)E3 or later with `tacacs-server` lines in the configuration | Move them to the `tacacs server` form |
| To 15.2(7)E3 or later with `server-private` in a TACACS+ group | Use a public server and `server name` |
| To a release before 15.2(7)E3 with a Type 6 TACACS+ key | Remove the Type 6 encryption from the key |
| The running configuration cannot be read in full | Give the account the privilege to show it |

Plexus does not edit the configuration to lift a refusal.

Earlier steps refuse some of this sooner. Prestage fails on manual boot, on a configuration register that stops at ROMmon or ignores the startup configuration, and, unless **Skip health check** is on, on an unhealthy stack or the ISSU option. It also fails when the configuration cannot be backed up (unless **Skip config backup** is on) or saved. Before it copies anything, Transfer fails on an unreadable image name, a `.bin` for a stack or a `.tar` for a router, an unhealthy stack, too little or unreadable free space, and a copy that would overwrite the running image. Neither checks the platform, the release limits or the TACACS+ configuration: those are first checked in Activate.

A device that already runs the target release is not a refusal. It is marked verified without a reload, unless this campaign started its upgrade and the comparison has not passed.

---

## Arista EOS

`arista_eos` switches are upgraded by the same campaigns and their common steps (Prestage, Transfer, Activate, Verify, Check status). This section lists what the Arista steps check and send. The design and its open points are in `docs/superpowers/specs/2026-12-21-upgrade-arista-eos-design.md`.

None of this has been run on a switch. The output layouts the upgrade reads are not confirmed on hardware, and a reply the tool does not recognise stops the device with a reason. It is not taken as an empty result or as a pass.

### Image names

| File name | Image |
|---|---|
| `EOS-<release>.swi` | Standard hardware image |
| `EOS64-<release>.swi` | 64-bit image |
| `EOS-2GB-<release>.swi` | Small-storage image |
| `vEOS-lab-<release>.swi`, `vEOS64-lab-<release>.swi` | Virtual lab image |

A release looks like `4.33.1F` or `4.32.4.1M`. The campaign reads it from the file name, and an image whose name is not one of these is refused. The release must equal the one the switch reports exactly, ignoring case and any build suffix after `-`. `4.33.1` is not the same release as `4.33.1.1F`.

The running release is read from the `Software image version` line of `show version`.

### Steps and commands

| Step | What Plexus does on a switch | Commands sent |
|---|---|---|
| Prestage | Reads the model, release and serial. Reads the boot image the switch names and checks that it is on flash. Reads CPU and memory use, backs up the configuration and saves it. An MLAG pair or a modular chassis is shown as a warning here. Nothing that decides what the switch boots changes. | `show version`, `show boot-config`, `dir flash:`, `show processes top once`, `show mlag`, `show module`, `copy running-config startup-config` (after the configuration backup) |
| Transfer | Checks free space, copies the image and checks its SHA-512. | `dir flash:`, SCP to `/mnt/flash` (the switch's bash shell), `verify /sha512 flash:<image>` |
| Activate | Repeats the image, release, space and checksum checks and stores the switch state. Records the boot image, then points boot-config at the new image, reads it back, saves and reloads. | `show boot-config`, `verify /sha512` of the recorded image, `configure terminal`, `boot system flash:<image>`, `end`, `show boot-config`, `copy running-config startup-config`, `reload now` |
| Verify | Checks the state after the reload (see below). | `show version`, `show boot-config`, `show mlag`, and the state read |
| Check status | Reads what the switch runs and what boot-config names. | `show version`, `show boot-config`, `show mlag`, `verify /sha512` |

**Prestage** stops when `show boot-config` cannot be read or names an image that `dir flash:` does not list. It also stops when another change is already running on the switch, and on a failed configuration backup or save, unless **Skip config backup** is on.

**Transfer** needs free space for two copies of the image plus 240 MB, because the boot process makes a second copy and the vendor asks for diagnostic room. If the image is already on flash, one copy plus 240 MB is enough. Space that cannot be read stops the device. Plexus deletes nothing: the refusal names the shortfall and the `.swi` files on flash, and the running and recorded previous images are kept. The standby supervisor's flash is not read.

Transfer refuses to copy over a file that boot-config names, and also when boot-config cannot be read: point boot-config at the running image first.

The copy is checked with `verify /sha512`. Right after a copy only the server's own SHA-512 is accepted. A file already on flash is also accepted when its SHA-512 is the server copy's, or the one Plexus recorded while that switch ran the same file. The recorded value is stored only when the running release equals the release in the file name. Any other value copies the file again. With **Skip image checksum** the file size is compared instead.

Plexus does not use the vendor's published checksum for an optimized image: no such file is read yet.

**Activate** stops before it changes boot-config when the image, release, space or checksum checks fail. It also refuses an MLAG pair, a modular chassis and ISSU (see "What is refused").

**Verify** and **Activate** after the reload require the switch to run the exact target release, boot-config to still name the image, and the state to match the one stored before Activate. A failed comparison fails the device, and the message names the previous image for rollback. A switch that accepted the reload but still runs the old release fails with "did not reload", and boot-config is left pointing at the new image.

**Check status** on a switch that runs the target only notes a checksum that differs from the server copy: "The image on flash differs from the server copy. The switch can optimize an image when it reloads, so this alone is not a fault". On another release a checksum that is not accepted fails the device and asks for Transfer.

**Transfer** and **Check status** on a switch that already runs the target copy nothing and do not verify it. A verified switch stays verified, and a failed one stays failed with its reason.

### Hold before commit

EOS has no commit. Once boot-config names the image and the switch reloads, that release stays. So **Hold before commit** has no effect on `arista_eos`: the campaign logs "This platform commits during the activate; there is nothing to hold", no device waits, and **Commit** has nothing to do.

To look before going on, activate one switch, read its comparison, and then activate the next one.

### Rollback

Plexus does not roll back by itself.

- **When Activate stops after boot-config changed and before the reload** (an error line, a failed check or save, a failed reload command, a cancel, a lost session), Plexus sends `configure terminal`, `boot system flash:<previous image>`, `end` to point boot-config back, and reads `show boot-config`. It does not save the configuration first, and whether the command writes boot-config itself is not confirmed on a switch. The device then fails with one of two messages: "Boot image put back to `<previous>`", when boot-config names it, or "boot-config may still name `<image>`: a reload would boot the new release", when it does not or cannot be read.
- **When Plexus restarts during an Activate**, it sends nothing. The device log warns, once, that boot-config may name the new image and gives the command to point back. Check status shows what boot-config names, and Activate can be run again. When the reload had already been sent, the log says instead to run Verify when the switch answers.
- **Another campaign** can target the old image. It is checked like any campaign. When the SHA-512 recorded for that file on that switch matches, nothing is copied. With no record, Transfer copies the server's file over the old one.
- **By hand**, on one switch: `configure terminal`, `boot system flash:<old image>`, `end`, `copy running-config startup-config`, `reload`.

A switch that does not come back is recovered from its console. Plexus sends nothing to it.

### Stacks, MLAG pairs and supervisors

- **Stacks.** Plexus does not read EOS stack members or upgrade a stack as a unit. The steps above are written for one switch.
- **MLAG pairs.** Activate refuses a switch that is in an MLAG pair, because the reload delay on the peer cannot be read. Because Activate refuses the pair, no peer is reloaded by a campaign. Prestage and Check status show the pair as a warning. The vendor's MLAG ISSU procedure is not read by Plexus, so a pair is not upgraded through a campaign.
- **Modular chassis.** Activate refuses every modular chassis, because the number of supervisors is not read. **Allow a degraded chassis** does not lift this refusal.
- **Smart System Upgrade (ISSU).** Not built: the ISSU option is refused for `arista_eos`.

### What is refused

Each refusal happens before any reload, and the message says so. Where boot-config has already been changed, the message also says whether the previous image was put back.

| Refused when | Message or result |
|---|---|
| The image name is not an EOS image | "The release could not be read: the image name is not an EOS image" |
| Free space is short or cannot be read | The shortfall in MB, and the images on flash |
| The image is not on flash or its SHA-512 is not accepted, or cannot be read | Which of these |
| boot-config names the image Transfer would copy over, or cannot be read | "boot-config names this image; point it at the running image first" |
| boot-config cannot be read, or does not name the target after it is set | The line read |
| The configuration save fails | The switch's error |
| The switch is in an MLAG pair | The pair and its health |
| The switch is a modular chassis | "Plexus cannot tell that it has only one supervisor" |
| The ISSU option is on | Refused |
| The switch already runs the target | Not a refusal: nothing is copied or reloaded. It is marked verified only when a comparison of the state before and after its upgrade has passed. Activate and Verify show a switch with no stored state as "On target, not compared" |

Earlier steps refuse some of this sooner. Prestage refuses an unreadable boot-config and a boot image that is not on flash. Transfer refuses space and boot-config problems before anything is copied. The MLAG and chassis refusals are checked again at Activate.

## Aruba AOS-CX

Campaigns run **Prestage**, **Transfer**, **Activate**, **Verify** and **Check status** on AOS-CX switches. The switch has two image slots, `primary` and `secondary`. Transfer writes the one the switch is not booted from, and Activate boots that one. The device has to be in the inventory with device type `aruba_aoscx`. A device added by address only is refused (see [What is refused on AOS-CX](#what-is-refused-on-aos-cx)).

No step here has been tried on a lab switch: try one switch first. What is not confirmed is listed in [the design](superpowers/specs/2026-12-21-upgrade-aruba-aoscx-design.md).

### Before you start

- Turn on the switch's HTTPS server and REST API on the VRF Plexus reaches (`https-server vrf NAME`), with read-write access (`https-server rest access-mode read-write`). Plexus signs in to it with the campaign credential on port 443.
- A switch with a self-signed certificate is refused unless **Skip HTTPS certificate check** is on. With it on, the switch is not authenticated before the credential is sent to it.
- Upload the `.swi` file to the image library, named as described below.
- The image map matches the **Product Name** that `show system` prints.

### Image names

- The release is read from the file name and must be there: `FL_10_13_1000.swi` (platform code, then release) or `ArubaOS-CX_6400-6300_10_13_1000.swi` (family, then release). The release is `10.13.1000`. A file with no release in its name is refused, and so is a name that is not a `.swi` file.
- For the short form, Plexus compares the code with the one in the running release (`FL.10.13.1000` in `show version`). A mismatch means the image is for another series. The long form is compared with the family words in the switch's **Product Name** from `show system`.
- Plexus stores an upload with one of these names as an `aos-cx` image, so it is offered to AOS-CX switches only. The release comes from the file name. The long form fills in the family (`6400-6300`) as the image's model pattern; for the short form, and to match a model such as `6300M` in the image list, fill in the pattern yourself.
- An AOS-CX image uploaded earlier, stored as IOS-XE, is treated as `aos-cx` too. There is no need to upload it again.

### Steps and commands

Each step sends only these commands to the switch, apart from the upload itself, which goes over the REST API (`POST /rest/v10.04/login`, `POST /rest/v10.04/firmware?image=SLOT` and `POST /rest/v10.04/logout`).

| Step | What it does | Commands |
|---|---|---|
| Prestage | Reads CPU and memory use, the product name, the running release and the default slot. Backs up the configuration. | `show system`, `show version`, `show images`, `write memory` |
| Transfer | Checks the target slot, uploads the file and checks the image in it. Logs the update preview for the slot. | `show version`, `show images`, the REST upload, then `show images`, `show images verify` and `show needed-updates next-boot SLOT` (logged, not judged) |
| Activate | Repeats the checks, reads the stack and the parts that need a non-failsafe update, takes the before snapshot, saves the configuration and boots the target slot. | `show system`, `show version`, `show images`, `show vsf`, `show vsx status`, `show vsx brief`, `show needed-updates next-boot SLOT`, the snapshot commands, `write memory`, `boot system SLOT`. With **Allow non-failsafe component updates**, also `configure terminal` and `allow-unsafe-updates 30` first. |
| Verify | After the switch answers again, reads the release and the booted slot, then compares the state with the one before Activate. Changes nothing. | `show version`, the snapshot commands |
| Check status | Reads what is stored and what the switch runs. Changes nothing. | Read only |

Notes on Activate:

1. Repeats the slot and image checks of Transfer, and the health check (**Skip health check** skips the health check).
2. Refuses a member of a VSX pair, and a VSF stack with a member that is not ready (**Allow a degraded chassis** lifts the second).
3. Reads `show needed-updates next-boot`. When it names a part that needs a non-failsafe update, Activate refuses unless **Allow non-failsafe component updates** is on. With it on, Plexus sends `allow-unsafe-updates 30` before the reload. The switch must not lose power then.
4. Stores the switch state and a configuration backup. When nothing can be read, the device fails and is not reloaded.
5. Runs `write memory`, and records the booted slot and its release.
6. Sends `boot system primary` or `boot system secondary`, and answers yes only to the question to save the configuration and to `Continue (y/n)?`. At any other question the device fails with its text.
7. Waits up to 30 minutes for the switch to answer again. A whole VSF stack reloads together.

After the reload, the switch must not still be booted from the slot it ran before Activate, must run the exact target release, and the state must match the one stored in step 4. Only then is the device verified.

**Verify** and **Check status** never send a change to the switch. When Plexus restarted during the reload, or the comparison failed, run **Verify** or **Activate** again: on a switch that already runs the target, both compare with the state stored before the reload. If that state is no longer stored, the device fails with "The reload was not compared". **Check status** and **Transfer** never mark a switch verified. On a switch that runs the target without a passed comparison they log a warning.

### Hold before commit

AOS-CX has no commit. `boot system` makes the slot the default, and no timer rolls it back. So **Hold before commit** has no effect: with the option on, the campaign logs "This platform commits during the activate; there is nothing to hold". The comparison after the reload decides the result, and a passed comparison marks the device verified. **Commit** has nothing to do.

### Rollback

Plexus does not roll back by itself, and there is no roll-back button. When a check after the reload fails, the log gives three steps: run `boot system primary` (or `secondary`) on the switch to boot the slot it ran before, with the release it recorded; keep the configuration backup from Activate, because the older release may not load a configuration saved by the newer one; and do not copy one slot over the other until the new release is accepted. Plexus never sends that copy.

### Stacks and HA pairs

- **VSF stack.** The campaign device is the stack, at the address in the campaign. Transfer uploads the image to that address and checks the slot there only. Plexus does not check the other members' copies. Activate reads `show vsf` and refuses a member that is not ready, unless **Allow a degraded chassis** is on. The reload takes the whole stack down. Verify waits for the members that were ready before Activate to come back.
- **VSX pair.** Activate refuses a switch that answers `show vsx status` as a member of a pair, and Plexus never sends `vsx update-software`. A pair cannot be upgraded with this tool yet, so upgrade it outside Plexus.

### What is refused on AOS-CX

Each refusal stops before anything is changed. None has an override unless it names one.

| Refused | The message says |
|---|---|
| File name with no release, or not a `.swi` file. A renamed `.swi` file that is the only match for the model fails Prestage, which names the file | The image name is not an AOS-CX image name |
| Platform code or family does not match the switch | The image is for another series |
| Running release cannot be read | The current release is unknown |
| Target release is older than the running one | Downgrades are done by hand: the target release is older than the running one |
| ISSU option on | ISSU not supported on this platform |
| Booted slot cannot be told, or the slots cannot be read | The booted slot is unknown; The image slots could not be read (show images) |
| Target slot is the booted one | The switch is booted from the SLOT slot, which is never overwritten |
| Target slot does not hold the target release, its SHA-256 does not match the file, or `show images verify` does not call it signed and compatible | Names the slot and the difference. Run Transfer first |
| REST login or upload refused, or the connection fails | Names the switch's refusal and the HTTPS and REST settings to check |
| A VSF member is not ready | Stack not healthy (**Allow a degraded chassis** lifts it) |
| A VSX pair | VSX pairs cannot be upgraded yet |
| Parts need a non-failsafe update and **Allow non-failsafe component updates** is off | Names the parts and the option |
| Device added by address only | The switch is taken as an IOS-XE switch but reports AOS-CX. Nothing is changed on it. Add it to the inventory with device type `aruba_aoscx` and select it |

### Not done by Plexus on AOS-CX

- No SFTP or TFTP copy: the image goes over the REST API only.
- No ISSU, and no `issu update-software` or confirm.
- No `vsx update-software`, so no VSX pair.
- No reboot back to the earlier slot, and no roll-back button.
- No free-space check before a copy. A copy that runs out of room shows as the upload's error and as a failed image check.

## Aruba AOS-Switch

**Not available in campaigns yet.** The driver (`netcontrol/drivers/aruba.py`) has these steps, but it is switched off (`upgrade_ready = False`), so a campaign refuses these switches before anything changes, with "Upgrades are not available on this platform yet: Aruba AOS-Switch / HP ProCurve". The steps below are what the driver sends once it is switched on. None has been run on a switch. The items the design marks UNCONFIRMED ([the design](superpowers/specs/2026-12-21-upgrade-arubaos-switch-design.md)) need a lab switch first.

This section covers device types `aruba_osswitch`, `aruba_procurve` and `hp_procurve`: ArubaOS-Switch, formerly ProVision, such as the 2530, 2540, 2930F and 2930M, 3810M, 5400R and the older HP ProCurve switches. AOS-CX is in [its own section](#aruba-aos-cx). Instant On is not covered.

The switch has two image slots, `primary` and `secondary`, and boots one of them. Plexus writes only the slot the switch is not booted from, so the running release stays on the switch as the way back. The campaign's destination path does not apply.

### Image names

- The file is named for its branch and release: `WC_16_07_0002.swi` is release `WC.16.07.0002`. The name must match the letters, two digits, two digits and four digits, then `.swi`. A `.swi` file with another name is refused at upload, because it has no release to read.
- An uploaded image is stored with platform `aos-switch` and is offered to these switches only. AOS-CX names (`XX_10_...`) are AOS-CX's.
- The running release comes from `show version`, such as `WC.16.10.0003`. A trailing letter, as in `K.15.18.0013m`, is ignored.
- An image is used only when its branch (the letters before the first dot) is the same as the running branch. The switch model is not checked. An older release than the running one is refused: downgrades are done by hand.

### Steps and commands

Each step sends only these commands to the switch.

| Step | What it does | Commands |
|---|---|---|
| Prestage | Reads CPU and memory use, the running release and the booted slot, and checks both slots. Copies the image to the slot the switch is not booted from, then checks the copy. A slot that already holds the release and passes the check is not copied again. | `show version`, `show modules`, `show flash`, `show system information`, `show running-config` (the backup), then the SFTP copy to `/os/primary` or `/os/secondary`, then `verify signature flash SLOT` |
| Transfer | Runs the same copy and check as Prestage, without the CPU and memory read and the backup. | `show version`, `show modules`, `show flash`, the SFTP copy, `verify signature flash SLOT` |
| Activate | Repeats the checks, takes the before snapshot, saves the configuration, keeps a copy of the active configuration, sets the target slot as the default and boots it. Waits up to 30 minutes for the switch to answer. | `show version`, `show modules`, `show flash`, `verify signature flash SLOT`, the stack commands, the state commands, `show running-config`, `write memory`, `show config files`, `copy config ACTIVE config plexus-pre-upgrade`, `boot set-default flash SLOT`, `show flash`, `boot system flash SLOT` |
| Verify | After the switch answers, reads the release and the booted slot, checks the stack, then takes the after snapshot and compares it with the before one. Changes nothing. | `show version`, `show flash`, the stack commands, the state commands |
| Check status | Reads what is stored and what the switch runs. Changes nothing. | Read only |

Notes on the steps:

1. **The copy needs `ip ssh filetransfer`** on the switch, which also turns TFTP off. Plexus does not turn it on. Without it Prestage stops and says so. Plexus copies by SFTP, one session at a time, and checks the host key that the command session saw.
2. **The copy is refused when `Default Boot` names the target slot**, or when `Default Boot` cannot be read. Nothing is sent. The message names both slots' releases and says to run `boot set-default flash` on the booted slot and run Prestage again. Plexus does not change `Default Boot` itself here.
3. **Check after the copy**: the slot must show the target release, its size must equal the local file's size, and `verify signature flash SLOT` must answer `Signature is valid`. A release without that command gets a warning, not a refusal.
4. **Activate** repeats the release, branch, storage and image checks and the stack check. It takes the before snapshot and runs `write memory`. It copies the active configuration to `plexus-pre-upgrade`, so that the old release has a configuration it can read. The copy is refused when the active configuration is already named `plexus-pre-upgrade`, and Plexus stops before the reload if the copy fails.
5. Activate sets `Default Boot` to the target slot and reads `show flash` again. It refuses if `Default Boot` does not name the target.
6. Activate sends `boot system flash SLOT` and answers the switch's prompts. A `continue (y/n)` prompt is answered yes. Any other yes/no question is answered no, and the device fails with that question. A question about saving the configuration is not answered.
7. Some releases boot twice by themselves, so the driver allows 1800 seconds for the reload and 300 seconds more for a second boot. Power must not be cut during the wait.

The state commands are the ones listed in [the design](superpowers/specs/2026-12-21-upgrade-arubaos-switch-design.md) (routes, OSPF neighbors, interfaces, MAC and ARP, spanning tree, trunks, modules, stack, environment, neighbors, VRRP, VLANs and PoE). Each parser for them is written from output of a switch Plexus has not yet been tried on.

### Hold before commit

AOS-Switch has no commit. The new release is permanent once it is the default, and no timer brings the old one back, so **Hold before commit** has nothing to hold. With the option on, the campaign logs the warning "This platform commits during the activate; there is nothing to hold", and there is no Commit button.

The before and after comparison still runs. A failed or unread comparison fails the device with its reasons. The device keeps the new release and the failure points to rollback. Plexus never rolls back by itself. A device stays failed until a later comparison passes, or an operator uses **Accept state**, which needs a reason. The reason is stored with the device and the difference it accepted, and the device is marked done.

### Rollback

Plexus sends none of these. The old release stays in the other slot until a second upgrade writes over it. To go back:

1. Run `show flash`. The other slot must still hold the old release.
2. Run `boot set-default flash OLD`.
3. Run `boot system flash OLD config plexus-pre-upgrade`. This applies to this boot.
4. For later boots too, run `startup-default OLD config plexus-pre-upgrade`.

Below 16.04 the switch generates new SSH keys, so the host key Plexus stored no longer matches. The release notes, as read in the design (not checked on a switch), also forbid going below 16.01 with more than 16 MSTP instances, with `max-vlans` over 2048, or in a VSF stack. Whether the boot ROM goes back with the software is UNCONFIRMED.

### Stacks and HA pairs

- The campaign device is one management address, so the whole stack or chassis is upgraded together and the whole stack reboots. There is no member-by-member upgrade.
- A single-unit switch is allowed through Activate.
- **A stack, a VSF fabric or a chassis with two management modules is refused at Activate** before the reload, because no command is confirmed to show the image on every member. Prestage still copies to it. A member that is not healthy, such as one Booting, Missing or Failed, also refuses. A second management module that is not present is ignored.
- Verify checks the members again after the reload, and refuses one that is not healthy.
- Two switches that back each other up with VRRP are two campaign devices. Plexus does not detect the pair, so put them in separate batches.

### What is refused

Each refusal stops the device before anything on the switch changes.

| Refused | The message says |
|---|---|
| The platform is not switched on | Upgrades are not available on this platform yet |
| A file name that is not an AOS-Switch name, such as a renamed `.swi` | The image name is not an AOS-Switch image name (WC_16_07_0002.swi); a renamed file is refused |
| Image branch differs from the running branch | The image is for branch X; the switch runs branch Y |
| Target release older than the running one | Downgrades are done by hand |
| The running release, booted slot or the two slots cannot be read | The current release could not be read (show version); The booted slot could not be read (show version); The image slots could not be read (show flash) |
| A copy is needed and `Default Boot` names the target slot or cannot be read | Names the slot, and says to run `boot set-default flash` on the booted slot and Prestage again. Nothing is copied |
| The booted slot is unknown | The booted slot is unknown, so no image is copied |
| The target slot is the booted one | The switch is booted from the slot, which is never overwritten |
| `ip ssh filetransfer` is off, or the SFTP session is refused | The switch refused the SFTP session, and needs `ip ssh filetransfer` configured (which also turns TFTP off) |
| The copy's sign-in is refused | The switch refused the sign-in for the file copy |
| The copy reaches a different SSH host key than the command session | Nothing was sent |
| The slot does not hold the target release, its size is not the file's, or its signature is not valid | Names the slot and the difference |
| `Default Boot` does not name the target after it is set | Default Boot names X, not Y |
| The active configuration cannot be read, or the copy of it fails | Stops before the reload |
| A stack or VSF fabric with more than one member, or two management modules, at Activate | A stack, or a chassis with two management modules, cannot be activated yet |
| A stack member that is not healthy | Stack not healthy |
| ISSU | ISSU not supported on this platform |

### Not done by Plexus on AOS-Switch

- No copy from a file server: the switch is not asked to pull the image by TFTP or SFTP.
- No ISSU, no VSF sequenced reboot, and no member-by-member reboot.
- No change to `ip ssh filetransfer`, to `Default Boot` in Prestage (it refuses instead), or to the boot ROM.
- No automatic rollback and no Rollback button.
- No free-space check. A copy the switch refuses fails with the switch's own message.
- No checksum: no command that prints a flash image's MD5 or hash is confirmed, so the `skip_md5` option has no effect.

### Not confirmed on a switch

Listed in the design: the layouts of `show flash`, `show config files` and the prompts; whether a power cycle boots the primary slot on older releases; how many configuration files a model holds; the free space command; whether the copy's size check holds byte for byte; and the per-member image check for stacks. Settle these on one standalone switch, one stack and one VSF fabric, including one rollback, before the platform is switched on.

## Netgear ProSAFE

Netgear M4250, M4300 and M4350 managed switches (device type `netgear_prosafe`) keep two software images, `image1` and `image2`. One runs and one is the backup. The upgrade writes only the backup, so the running release is never touched.

Upgrade campaigns run Prestage, Transfer, Activate, Verify and **Check status** on these switches. There is no Commit, no ISSU and no roll-back button.

These steps have not been run on a Netgear switch. The commands come from Netgear's CLI manuals and release notes, and several of their prompts and outputs are not printed there. When the switch's reply is not the one Plexus expects, the step stops before the next change.

### Before you start

- The switch is in the inventory as `netgear_prosafe` and answers SSH.
- Nobody else has unsaved changes on the switch. Activate saves the running configuration (`write memory confirm`) before it selects the new image, so unsaved changes are saved with it.
- For a stack, every member must show `OK` before Activate. See [Stacks and HA pairs](#stacks-and-ha-pairs-on-netgear).
- Plexus never deletes `image1` or `image2`, and never sends `delete`.

### Image names

Download the `.zip` from Netgear, and upload the `.stk` file inside it to **Images** under its original name. Plexus reads the release from the name, all four parts.

| Model | File name example | In this section |
|---|---|---|
| M4350 | `M4350-v14.0.9.10.stk` | Supported |
| M4250, 16 ports or fewer | `M4250L-v13.0.7.6.stk` | Supported |
| M4300 | `M4300-v12.0.19.24.stk` | Supported. The switch pulls the image (see Transfer) |
| M4250, 24 ports or more | Not confirmed | Refused |
| M4500, M4100, M5300, M6100, M7100, GSM72xx | Not read | Refused |

The name must be `<family>-v<a.b.c.d>.stk`, at most 31 characters, with four numbers in the release. A name with three numbers, or with another family, is refused. The family must match the model that `show version` reports: `M4350-` for an M4350, and so on. Releases are compared as four numbers, so `14.0.9.10` is later than `14.0.9.9`.

### Steps and commands

| Step | What it does | Commands that change the switch |
|---|---|---|
| Prestage | Reads the model, release, boot images, flash and stack, and backs up the configuration. Nothing on the switch changes | None. Reads: `show version`, `show bootvar`, `dir`, `show switch`, `show running-config` |
| Transfer | Copies the image into the backup slot only, then checks it | M4250 and M4350: if `ip scp server enable` is off, `configure`, `ip scp server enable`, `exit`. Plexus then pushes the file over SCP to `backup`, and sends `no ip scp server enable` afterwards, also when the push fails. M4300: `copy tftp://<server>/<file> image1` (or `image2`), answering `y` to the start prompt. On M4250 and M4350, `image verify <slot>` follows the copy. While the server may still be on, editing the switch out of the campaign or deleting the campaign is refused: run Transfer again first, which turns it off |
| Activate | Selects the new image and reloads the switch. This is the outage | `write memory confirm`, then `boot system image1` (or `image2`), with no unit number so it applies to every member, then `update bootcode` (about three minutes; do not power the switch off), then `reload`, answering `y` |
| Verify | Signs in again after the reload and compares the switch with the state taken before Activate | None |
| Check status | Reads what is on the switch. A switch on the target is marked done only when every unit runs it and no Activate is still to be compared; otherwise the Transfer column shows what the backup slot holds | None. Reads: `show version`, `show bootvar`, `show switch`, and on M4250 and M4350 `image verify <slot>` |

### Campaign options for Netgear

| Option | What it does |
|---|---|
| **Image server (Netgear M4300)** | A `tftp://` address of a server you run, and the folder that holds the image, such as `tftp://192.0.2.20/`. The M4300 copies the image from it. TFTP is not encrypted or authenticated. Plexus runs no TFTP server. Without it, Transfer passes only when you have copied the image to the backup slot by hand |
| **I have checked that sign-in passwords survive this upgrade** | Lets Activate take an M4300 from 12.0.15.7 or earlier to 12.0.17.6 or later. User, line and enable passwords stored as salted MD5, and SNMPv3 MD5 and SHA passwords, are not kept. Have console access; SNMPv3 monitoring may stop until those passwords are set again |

Between the steps Plexus reads `show bootvar` and checks that the switch shows the new release. Transfer checks that the target release is in the backup slot on every unit, and Activate checks that it is selected before it sends `update bootcode`. On M4250 and M4350, `image verify` runs again before `boot system`, so an image left by an interrupted Transfer is not booted without its check. On M4300 the image is checked by its version only.

Plexus signs in to the switch after the reload and waits for SSH with the usual timeout. If sign-in is refused repeatedly, the wait stops and the device fails with a message that the new release may need a new password, to be set on the console. Verify then compares the state.

Verify reads `show version`, `show bootvar` and, on a stack, `show switch`, and compares the state with the snapshot taken before Activate. A device passes only when the release, the boot images, the stack and the state all match. A failed comparison fails the device with the reasons.

### Hold before commit on Netgear

There is nothing to hold. These switches have no commit, no confirm and no automatic rollback timer: once `boot system` has selected an image, every later reload boots it. With **Hold before commit** on, Activate logs "This platform commits during the activate; there is nothing to hold" and carries on. No **Commit** button appears.

A failed state comparison therefore fails the device, and the switch stays on the new release until someone rolls it back by hand.

### Rollback on Netgear

Plexus rolls back on its own only before the reload, and only when a step fails before `update bootcode` has started. In that case it selects the previous slot again and reloads nothing. Once `update bootcode` has begun, the new image stays selected, and the device's message says to run Activate again or gives the commands to point back.

After a reload, Plexus sends no rollback, and there is no roll-back button. The failure message names the slot that holds the previous release. To go back by hand:

1. `show bootvar`, to see which slot holds the previous release.
2. `boot system image1` (or `image2`) for that slot.
3. `update bootcode`, so the boot code matches the selected image.
4. `reload`.

Netgear's release notes warn that:

- M4350 14.0.9.x should not be taken back to 14.0.6.x or earlier. Restoring a configuration backup from before the upgrade needs 14.0.6.x first.
- M4250 13.0.5.x and later no longer take SNTP settings.
- A configuration saved by the newer release may not load fully on the older one. Keep the backup from Prestage.

Plexus does not downgrade. A target release older than the running one is refused, and going back is the manual rollback above.

### Stacks and HA pairs on Netgear

| Setup | Supported |
|---|---|
| M4300 or M4350 stack | Yes, as one campaign device at the stack's management address. The reload restarts **every member at once**, so the whole stack is off the network. There is no rolling upgrade |
| M4250 | Yes, as a standalone switch |
| Two switches in MLAG (`show vpc`) | Yes, but as two separate campaign devices, each with its own Activate run. Upgrade one, let it verify, then the other. Plexus does not detect MLAG |
| Two switches stacked together | Not MLAG. The stack is one device, and it reloads as a whole |

Before each Activate, every stack member must show `OK` in `show switch`. Each member must also hold the target release in the backup slot, and the boot images are read on every unit. Stack firmware synchronization (`boot auto-copy-sw`) is left as configured on the switch; Plexus does not depend on it.

### What is refused on Netgear

Prestage, Transfer and Activate check these before they change anything, unless a row says otherwise:

- A model that is not an M4250, M4300 or M4350, including M4500 and the older lines. A device of another type, such as `netgear_smart` or `netgear_ap`, has no command line to upgrade through.
- An image name that does not match the rules under Image names above, or a family that is not the model's.
- A `show bootvar` the parser cannot read, or units that disagree on the active slot.
- A target release older than the running one. There is no downgrade.
- An M4300 stored with user, line or enable passwords in a form the new release does not keep, when it goes from 12.0.15.7 or earlier to 12.0.17.6 or later. Activate refuses it unless the sign-in password option is set.
- A stack member that is not `OK` in `show switch`.
- An M4300 or M4350 that rejects `show switch`, so that its stack members cannot be read.
- Too little free space in flash, when `dir` shows the free space. Plexus deletes nothing to make room.
- An M4300 that needs a copy when no image server is set. Set the image server, or copy the image to the backup slot by hand.
- A backup slot that does not hold the target release on every unit when Activate runs. Run Transfer first.
- `image verify` that does not report success, on M4250 and M4350, at Transfer and again before Activate selects the image.
- A state snapshot before Activate that cannot be read.
- A target that is not active after `boot system`. The reload is not sent.
- An error from `update bootcode`. The reload is not sent, and the message says the new image is selected and how to set the old one back.
- ISSU. These switches have no in-service upgrade.

Plexus does not send `copy image ... unit` to a stack member, and sends no command that changes SNTP or password settings.

## APC Smart-UPS (Network Management Card)

The same campaigns update APC Smart-UPS firmware through the UPS's Network Management Card (NMC2 or NMC3), following Schneider Electric FAQ000242942 / FA170679. A UPS is an inventory host with device type `apc_ups` (see [APC Smart-UPS](apc-ups.md) for adding it and for monitoring). Scheduling, batches (selected devices), approval, cancel and the live log work as they do for switches.

### Prerequisites

- SSH and SCP enabled on the NMC (Configuration > Network > Console > Access). Plexus logs in to the NMC command line (`apc>` prompt) over SSH and copies the file with SCP, using the legacy SCP protocol (the equivalent of `scp -O`).
- A credential that logs in to the NMC as an administrator: the campaign's credential, or the service credential when the campaign has none.
- NMC application firmware: NMC2 `sumx` v6.4.0 or later, NMC3 `su` v1.0 or later. A Smart-UPS Ultra (UPS ID 1226 or 1227) needs NMC firmware 2.5.4.4 or later.
- The firmware file for the UPS in the image library (**Upgrades > Images > Upload**). Upload the vendor `.enc` file with its original name, `<prefix><UPS ID>UPS_<major>-<minor>.enc` (for example `SRT1025UPS_15-0.enc`), or the vendor `.zip` that holds it; Plexus unpacks the one `.enc` (a zip with several `.enc` files, unsafe paths or an oversize file is refused). The library shows the UPS ID as the model pattern and the version (`15.0`). Plexus never downloads firmware from the vendor.

### Campaigns

A campaign holds either UPS devices or other devices, not both (create and edit refuse a mix, and ad-hoc addresses count as switches). Add the UPS firmware files to the image map; by convention the pattern is the UPS ID. Each UPS takes the mapped file whose UPS ID matches the ID the NMC reports, the newest one when there are several.

| Step | What it does on a UPS |
|---|---|
| Prestage | Pre-checks only: reads `upsabout` (UPS ID, firmware), `about` (NMC generation and application firmware) and `alarmcount`. Nothing changes on the UPS. |
| Transfer | Repeats the pre-checks, copies the file to `/tmp/<file>` on the NMC with SCP and confirms it with `cd /tmp` and `dir`. |
| Activate (**Install now** or scheduled) | Repeats the pre-checks, runs `upsfwupdate -install -file "/tmp/<file>"` (copying the file first if it is no longer in `/tmp`), polls `upsfwupdate -status` every 20 seconds until it reports `No firmware update in progress` (or `... is in progress`, depending on the card firmware), then reads `upsabout` again and requires the new version. The UPS output stays on. |
| Verify | Reads `upsabout` and compares it with the target. |
| Check status | Read only: already on the target (every step done), an update in progress, or whether the file is in `/tmp`. |

There is no commit step for a UPS.

### Pre-checks

A device is stopped with the reason shown in its status when:

- the UPS or NMC has active alarms (`alarmcount` is not 0, or cannot be read);
- the NMC firmware is below the minimum, or the NMC cannot be identified from `about`;
- no image in the campaign is for the UPS's ID (the NMC would refuse it);
- the image is older than the running firmware (Plexus never downgrades). An image at the running version means the UPS is already up to date: every step is marked done and nothing is installed.

### Special UPS IDs

- **1001** updates twice: `SRT1001UPS_02-9.enc` (which changes the UPS ID to 1013), then the newest UPS ID 1013 file (for example `SRT1013UPS_15-0.enc`). Activate runs both back to back when both are in the image library; otherwise the device is stopped naming the missing file.
- **1226 / 1227** (Smart-UPS Ultra, SRTL) need a manual Logic Reset ("brain dead" reset) before the update. Prestage passes them to **Waiting for Logic Reset**; Transfer and Activate wait too. Do the reset, then press **Confirm Logic Reset** on the device in the campaign. The confirmation is recorded with your name in the campaign log and the audit log (`logic_reset_confirm`). Do the reset before Transfer: it can restart the NMC, which empties `/tmp` (Activate copies the file again if it is gone).
- **1225** (Smart-UPS Modular Ultra) needs the extra steps in Schneider FAQ000261838 and is marked **Manual**.

### Manual updates

Plexus never turns the UPS output off. When a model needs its output off for the update (the NMC refuses the install with a message about the output being off, or the UPS ID is listed in `OUTPUT_OFF_REQUIRED_IDS` in `netcontrol/integrations/apc/firmware.py`, which is filled in from Schneider's model table) the device is marked **Manual** with the reason, and a person updates it.

### Timeouts and cancel

An install may take several minutes. Plexus waits up to 30 minutes per UPS, 45 minutes for a Smart-UPS Modular Ultra (SRYL), then fails the device. Cancelling the campaign or the device stops Plexus from watching between two status polls, but an install already started on the UPS cannot be aborted: it continues on its own, and the log says so. Use **Check status** later to see the result.

### Verification

After the install Plexus reads `upsabout` again. When the firmware is unchanged the device fails with "Firmware file was transferred but not installed" (Schneider FAQ000258690); check the NMC event log and that the file was for this UPS ID.

### Gaps

- FTP transfer is not supported: it is cleartext and needs enabling plus an NMC reboot. Use SCP.
- No automated UPS output control (see Manual updates).
- The `OUTPUT_OFF_REQUIRED_IDS` table starts empty; until it is filled, such a model is caught by the NMC's refusal.
- The layout of `upsabout`, `about`, `alarmcount` and `upsfwupdate -status` output has been checked on an embedded NMC3 (application `su` v2.0) in a Smart-UPS SRT, not on every NMC firmware; `upsfwupdate -install` output and an NMC2 have not been seen yet. Plexus reads `Key: value` lines without regard to case and ignores lines it does not know; when a value cannot be read the device is stopped with a reason (for example "Could not read the UPS ID") rather than guessed. If that happens, send a sample of the command output (with serial numbers and addresses removed) so the parser can be extended.

---

## External Documentation
- Plexus Application Code base - https://github.com/RickeyNet/Plexus 
- Cisco Catalyst 9000 Series Software Installation and Upgrade (install mode):
- Cisco Software Download Center: https://software.cisco.com/download/home
- Cisco IOS-XE Release Notes (select the target release for your platform):
- Cisco In-Service Software Upgrade (ISSU) for Catalyst 9400 / 9600:
- Cisco Catalyst 9400 Release Notes, "ROMMON and CPLD Versions" and "Upgrading the CPLD Version" (Step 4a): https://www.cisco.com/c/en/us/support/switches/catalyst-9400-series-switches/products-release-notes-list.html
- Cisco TAC Support:
- Change Control / RFC system: ______________________________
