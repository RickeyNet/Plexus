# Windows server agent

Status: design only. No application code is changed by this document. The
choices below were made by the assistant and are not yet reviewed by the owner.
Nothing here was run on a Windows Server: every statement marked **[confirm]**
must be checked on a real server before the code that rests on it is written
(the list is collected in [Needs a real server](#needs-a-real-server)).

## Scope

An agent for Windows Server with the same reach as the Linux server agent
(`docs/linux-server-monitoring.md`, `netcontrol/server_health_agent.py`):

- It reads only the server it runs on.
- It pushes to Plexus over HTTPS, to the existing report route
  (`server_agent_protocol.REPORT_PATH`), with the existing per-host token.
- It listens on nothing. It adds no firewall rule, turns on no remote
  management (no WinRM, no remote WMI, no remote registry) and opens no pipe.
- It takes no commands, settings, files or credentials from Plexus. The reply
  it accepts is an empty `204`.
- It changes nothing on the server: it installs no update, starts or stops no
  service, changes no firewall setting, and downloads nothing.

Out of scope: Windows client editions, Nano Server, failover clusters and
Storage Spaces Direct as a cluster, role health (Active Directory, IIS, SQL
Server, Hyper-V guests), installing updates, a self-update of the agent.

Added after this design: the agent can send chosen events of the System,
Application and Security logs, off until its configuration names them. For
that alone it keeps state between runs (where each log was read to, in a
`state` folder the service may write). See "Windows log events" in
`deploy/windows/server-agent/README.md`.

## Windows Server versions

Dates and builds from Microsoft's Windows Server release information (S1).

| Version | Build | Extended support ends | In this design |
|---|---|---|---|
| Windows Server 2025 | 26100 | 2034-11-14 | Supported |
| Windows Server 2022 | 20348 | 2031-10-14 | Supported |
| Windows Server 2019 (1809) | 17763 | 2029-01-09 | Supported |
| Windows Server 2016 (1607) | 14393 | 2027-01-12 | Not supported: it leaves extended support two weeks after this design is written, before the agent can ship. Nothing in the design is known to fail there, and nothing was checked there. |
| Windows Server 2012 R2 and earlier | | ended | Not supported |
| Annual Channel (version 23H2) | | | Not targeted |

Both installation options, Server Core and Server with Desktop Experience, are
in scope: the agent uses no graphical component. **[confirm]** on Server Core
that every module and COM class named below is present.

The agent tells the version from the build number
(`Win32_OperatingSystem.BuildNumber`), never from the product name, which is
localised. A build it does not know (a later release) still reports health;
`release` is then the build number.

Differences between the supported versions that the design depends on:

- TLS 1.3 is supported from Windows Server 2022; Windows Server 2019 has
  TLS 1.2 at most (S2). Plexus's shipped nginx allows both
  (`deploy/nginx.conf`, `ssl_protocols TLSv1.2 TLSv1.3`), so 2019 agents
  connect. A deployment that turns TLS 1.2 off loses its 2019 agents: the user
  guide must say so.
- Windows PowerShell 5.1 is part of all three (S20, not fetched).

## Form of the agent

**Windows PowerShell 5.1 scripts run by two scheduled tasks**, the direct
counterpart of the Linux agent's oneshot service and two timers.

- `Send-PlexusReport.ps1 health` once a minute, `Send-PlexusReport.ps1 posture`
  every 30 minutes, the intervals of `server_agent_protocol.HEALTH_INTERVAL`
  and of the Linux posture timer. One minute is the smallest repetition
  interval Task Scheduler allows (S3).
- Each run starts, reads, sends one report and exits. Nothing stays in memory,
  and no state from an earlier run is needed (the CPU reading takes its two
  samples inside one run, as `cpu_percent` does on Linux).

Why not the alternatives:

| Alternative | Why not |
|---|---|
| The Linux agent's Python on Windows | Windows Server ships no Python. A bundled interpreter is one more thing to sign, patch and trust, and the readings would still shell out to PowerShell or need a COM/WMI binding the standard library does not have. |
| A compiled service | A new compiler toolchain in CI and a binary nobody can read on the server. The Linux agent's value to a cautious operator is that it is three readable files. |
| PowerShell 7 | Not installed by default: a prerequisite the operator must add and patch. |
| A Windows service host | Windows PowerShell cannot be a service without a wrapper binary. A service would give a per-service account, but the task's own SID (below) gives the same separation. |

Cost: starting `powershell.exe` and one CIM session a minute. **[confirm]** the
CPU time of a health run on a small server. If it is too high, the fallback is
one task that starts at boot and loops with a 60 second sleep; the readers and
the report are the same.

The shared constants (`REPORT_PATH`, `TOKEN_PREFIX`, the limits) exist in
Python only. The PowerShell module repeats them; a Python test reads the
`.psd1` data file and fails when a value differs from
`netcontrol/server_agent_protocol.py`, so the two cannot drift unseen.

## Readings

One row for every reading of `docs/linux-server-monitoring.md`. "Field" is the
report field the server already has, or the change it needs
([Server changes](#server-changes)). Class and cmdlet names are Microsoft's;
none is localised, unlike performance counter paths, which the agent therefore
does not use.

### Health, once a minute

| Linux reading | Windows source | Field | Gap or note |
|---|---|---|---|
| CPU utilization (`/proc/stat`, two samples) | `Win32_PerfRawData_PerfOS_Processor` where `Name='_Total'`, two reads one second apart: `100 * (1 - (PercentProcessorTime2 - PercentProcessorTime1) / (Timestamp_Sys100NS2 - Timestamp_Sys100NS1))`, the inverse 100 ns timer formula (S4, formula page not fetched) | `cpu_percent` | **[confirm]** the formula against Performance Monitor on a real server, and that LOCAL SERVICE can read the class. This is "% Processor Time"; Task Manager shows a different counter ("% Processor Utility") and can read higher. |
| Memory in use (`MemTotal`, `MemAvailable`) | `Win32_OperatingSystem`: `100 * (TotalVisibleMemorySize - FreePhysicalMemory) / TotalVisibleMemorySize`, both in kilobytes (S5, not fetched) | `memory_percent` | **[confirm]** that `FreePhysicalMemory` is the "Available" figure of Task Manager (the counterpart of `MemAvailable`), not the smaller "Free" figure. |
| Configured mount usage | `Win32_Volume` where `DriveType = 3` (local disk), matched on `Name`: `100 * (Capacity - FreeSpace) / Capacity` (S6, not fetched) | `mounts`, keyed by the configured name (`C:`, or a mounted folder path) | A configured volume that is absent, locked (BitLocker) or of zero size is `null`, never 0%. Network drives and removable media are not read. |
| Required systemd service state | `Win32_Service` by its service name (the key name, not the display name) (S7, not fetched) | `services`: `Running` is `active`, `Stopped` is `inactive`, no such service is `missing`, the other states (`Start Pending`, `Stop Pending`, `Continue Pending`, `Pause Pending`, `Paused`) are sent lower-cased with a hyphen | `missing` raises an alert, so "not installed" must be told from "not readable": a service whose key exists under `HKLM\SYSTEM\CurrentControlSet\Services` but that the query does not return is `unknown`. **[confirm]** which services LOCAL SERVICE cannot query. A service that is stopped by design (trigger start, manual) must not be listed. |
| Container state, health check, restarts (rootful Docker) | Docker Engine on Windows, over its named pipe | `docker` | **Gap in the first version**: always `{"status": "unavailable"}`, which neither raises nor clears a container alert (`container_condition`). By default only Administrators can use the pipe (S8); reading it would need the agent to run as an administrator or a group to be granted what amounts to control of the Docker host. Left to a later step with its own decision. |
| Linux software RAID (md) | none | `storage.md`: `unavailable` | Not applicable. See Storage Spaces below. |
| ZFS pool health | none | `storage.zfs`: `unavailable` | Not applicable. OpenZFS on Windows is not read. |
| (no Linux counterpart) Storage Spaces | `Get-StoragePool -IsPrimordial $false` and `Get-VirtualDisk`: `HealthStatus`, `OperationalStatus`, and for pools `IsReadOnly` (S9) | new `storage.spaces` | A pool or virtual disk whose `HealthStatus` is not `Healthy` is a problem. Per S9: `Warning` is reduced resilience (`Degraded`, `Incomplete`, `In service`), `Unhealthy` is data not accessible (`No redundancy`), `Unknown` is detached or read-only. Up to 32 of each (`MAX_ARRAYS`). No pool at all is `ok` with a total of 0. **[confirm]** that LOCAL SERVICE can read both. |
| (no Linux counterpart) dynamic disk mirrors and RAID-5 volumes | none found in the Storage module | | **Gap**: not read. |
| (no Linux counterpart) hardware RAID controller | none | | **Gap**, as on Linux: the controller's own tool is not read. |

### Posture, every 30 minutes

| Linux reading | Windows source | Field | Gap or note |
|---|---|---|---|
| SMART overall health (`smartctl --health`) | `Get-PhysicalDisk`: `HealthStatus` and `OperationalStatus`, up to 16 disks (`MAX_DISKS`) (S9, S10 not fetched) | `smart.disks`, the name being the disk number and `FriendlyName`, no serial number | `failing` when the operational status is `Predictive Failure` ("the drive reported that it's close to failing"), `Failed Media` or `Device Hardware Failure` (S9). `passed` when `HealthStatus` is `Healthy`. Every other state (`Lost Communication`, `IO Error`, maintenance mode, `Unknown`) is `unknown`. This is Windows' verdict on the disk, not a raw SMART read: attributes and self-tests are not read, as on Linux. **[confirm]** the exact status values (use the numeric codes of `MSFT_PhysicalDisk`, not the display text), that a failing disk outside a storage pool shows `Predictive Failure`, that the read does not wake a sleeping disk, and that LOCAL SERVICE can make it. A disk behind a hardware RAID controller appears as one logical disk and its members are not seen. |
| Pending updates | Windows Update Agent, `Microsoft.Update.Session`, `CreateUpdateSearcher()`, `Search("IsInstalled=0 and IsHidden=0 and Type='Software'")` (S11) with `Online = $false` (S12) | `updates.total`, `updates.packages` (up to 200: the KB number and the title) | The offline search is the counterpart of "DNF and APT use their existing metadata and do not refresh it". On a server managed by an update server the result holds only what that server offers. **[confirm]** what an offline search returns from an old or empty cache, how long it takes, and that LOCAL SERVICE may search. Optional `"update_search": "online"` lets the search contact the server's own configured update source, as `checkupdates` contacts the mirrors on Arch. Update service disabled: `unavailable`. |
| APT index age (`indexes_refreshed_at`) | `Microsoft.Update.AutoUpdate`, `Results.LastSearchSuccessDate` (S13, not fetched) | `updates.indexes_refreshed_at` | |
| Reboot flag (`/run/reboot-required`) | `Microsoft.Update.SystemInfo`, `RebootRequired`: "a system restart is required to complete the installation or uninstallation of one or more updates" (S14) | `updates.reboot_required` | It covers updates only. A restart pending for another reason (a role or feature change, a pending file rename) is not seen, so `false` is not proof that no restart is pending, the same caveat the guide gives for Debian. |
| Unattended-upgrade configuration | `Microsoft.Update.AutoUpdate`, `Settings.NotificationLevel` (S15) | `unattended.configured`: true only for level 4, "automatically installs updates according to the schedule" | Levels 0 to 3 (not configured, disabled, notify before download, notify before installation) are false. **[confirm]** that the value follows Group Policy on 2019 to 2025. |
| Package CVEs | The pending updates above that are security updates: each one's `CveIDs` (S16) rated by its `MsrcSeverity` (S17): Critical is `critical`, Important is `high`, Moderate is `medium`, Low is `low` | `cves` with `source: "windows"`, the path DNF hosts use: findings, counts, `advisories` (the KB numbers), `advisory_total` | A pending security update that lists no CVE is one finding under its KB number at its own severity, so a missing CVE list cannot read as clean. **[confirm]** whether `CveIDs` is filled for cumulative updates, and how a security update is told apart when `MsrcSeverity` is empty (the update classification). `unavailable` (unknown, never clears an alert) when no search has succeeded or the last one is older than 3 days: an empty list from stale data is not proof of a patched server. **Gap**: this covers only fixes Windows Update offers this server, for Windows and, where the server is opted in, other Microsoft products. A CVE with no update, third-party software and anything installed by hand are not assessed. |
| Installed packages (dpkg, pacman) | none sent | `packages` omitted | **Gap by design** in the first version. Plexus has no feed to match a Windows inventory against. `Win32_QuickFixEngineering` lists only component-servicing updates, not those from Windows Installer or the update site (S18), so it is not a full inventory either. See step 8. |
| Firewall (UFW, firewalld, nftables) | `Get-NetFirewallProfile -PolicyStore ActiveStore`, the resulting policy of Group Policy and local settings (S19); the profiles in use from `Get-NetConnectionProfile` (S21, not fetched) | `firewall` with `backend: "windows"`: `active` is true when every profile in use is enabled; `incoming` is `allow` when a profile in use has `DefaultInboundAction` `Allow`, otherwise `deny`; `active_zones` holds the profiles in use | With no connected network all three profiles are judged. A value that still reads `NotConfigured` is `error`, never a guess. A third-party firewall that turns Windows Firewall off reads as inactive: the operator suppresses that alert. Not a rules audit. **[confirm]** the `ActiveStore` values and that LOCAL SERVICE can read them. |
| Docker image CVEs (Trivy) | none | `image_cves` omitted | **Gap**: follows the container gap above. |
| Distribution, release, kernel | `Win32_OperatingSystem` | `distro: "windows"`, `release` (`2019`, `2022`, `2025` from the build), `kernel` (`Version`, for example `10.0.20348`) | The update revision of the build is not in `Version`. **[confirm]** a documented source for it before adding it. |

### What the readings do not need

No reading above uses a privilege, a remote call or a write. That is the claim
the first step has to prove on a real server; the design's answer when it
fails is in [Least rights](#least-rights).

## What a missing reading means

The agent keeps the Linux agent's rule (`ubuntu_host_monitor.check`) and the
server's reading of it. The words are part of the protocol, so the Windows
agent must produce exactly these:

| Sent | Meaning | Effect on the server |
|---|---|---|
| `ok` | The read completed. An empty list is a real result. | Raises or clears. |
| `unavailable` | The thing is not there: the update service is disabled, the first-version container reading. | Nothing to watch. For storage and the firewall it clears; for containers and CVEs it neither raises nor clears. |
| `error` | The read was tried and failed: access denied, a timeout, a COM or CIM error, a value the agent does not recognise. | Unknown. It never clears an open alert. |
| `unsupported` | Not assessed on this system. | Shown as "Not assessed", neither failure nor clean. |
| `null` (a number) | The value could not be read. | A gap in the chart, never a zero; a `null` volume keeps the disk alert as it was. |
| a service state other than `active`, `inactive`, `missing`, `paused` | Not running, not stopped (pending, unknown). | Neither raises nor clears. `paused` counts as stopped and raises. |

Two Windows traps the code must avoid:

- **Access denied is `error`, not `unavailable`.** On Linux a missing tool is
  the common case. On Windows the tool is nearly always there and a refusal is
  the common case; reporting it as `unavailable` would clear a real storage or
  firewall alert.
- **An empty CIM result is not proof of absence** when the account may be
  barred from seeing the object (the service rule above).

The agent logs the reader's name and the error type only, never command
output, update titles or error text, as the Linux agent does.

No check-in at all is the server's five minute heartbeat alert, unchanged. A
posture report older than two hours is stale, unchanged.

## Least rights

The Linux unit runs as root, cut down to six capabilities. Windows lets the
agent start lower.

**Account.** Both tasks run as `NT AUTHORITY\LOCAL SERVICE`, which "has
minimum privileges on the local computer and presents anonymous credentials on
the network" (S22). No password is stored. The agent needs no network identity:
it authenticates to Plexus with its token only.

**Task hardening** (S23), set in the task definition:

- `ProcessTokenSidType` `unrestricted`: Task Scheduler adds a SID derived from
  the task's path to the process token (`NT TASK\Plexus-ServerAgentHealth`).
  Files can be granted to that SID alone, so no other LOCAL SERVICE process can
  read the agent's token. `schtasks /showsid /tn <path>` prints the SID.
- `RequiredPrivileges`: only `SeChangeNotifyPrivilege`. Every other privilege
  LOCAL SERVICE holds is removed from the token. **[confirm]** that
  `powershell.exe` and the readers start with that list.
- Run level least privilege, no interactive session, `MultipleInstances`
  `IgnoreNew` (a slow run is never doubled), an execution limit of 2 minutes
  for health and 20 minutes for posture (the Linux `TimeoutStartSec`).

**WMI.** LOCAL SERVICE has read access (Enable Account) to WMI namespaces by
default (S24). No namespace permission is changed.

**When a reading does not work as LOCAL SERVICE.** Decided per reading, in this
order, after the real-server check:

1. Use another documented source that needs no more rights.
2. Report the reading as a stated gap (`unsupported`).
3. Only if the owner chooses it: run the posture task alone as `SYSTEM`, with
   `RequiredPrivileges` still cut to the list the readers need. The health
   task stays LOCAL SERVICE.

The agent is never added to the Administrators group, and no namespace, service
or pipe permission is widened by the installer.

**Outbound.** The agent makes one kind of connection: HTTPS to the configured
Plexus origin (and, with `"update_search": "online"`, Windows Update Agent
makes its own to the server's update source). The installer adds no firewall
rule. An operator who blocks outbound traffic by default adds their own allow
rule; the counterpart of the Linux `IPAddressAllow=` pinning is a Windows
Firewall outbound rule limited to the Plexus address. **[confirm]** whether a
rule can be tied to the task's SID.

## Token protection

The token is the per-host credential of the Linux agent (`plx_srv_` and 43
characters): it can submit for one host, read nothing, and is rotated or
revoked in Plexus.

**At rest.** Two files in `%ProgramData%\Plexus\ServerAgent`:

- `config.json`: the server, services, volumes and options. No secret.
- `token.bin`: the token encrypted with DPAPI at machine scope
  (`ProtectedData.Protect`, `DataProtectionScope.LocalMachine`).

Access is by the files' ACL, not by the encryption: inheritance is off (what
`%ProgramData%` hands down to a new folder is not relied on), the
owner is Administrators, and the entries are SYSTEM and Administrators with
full control and the two task SIDs with read. Microsoft states that with
`LocalMachine` "any process running on the computer can unprotect data" (S25),
so the design does not claim the encryption stops a local process. What it
adds: a copy of the file that leaves the server (a backup, a disk image without
the machine's keys, a support bundle) does not hold a usable token. User scope
was rejected: the key would belong to LOCAL SERVICE, which every other LOCAL
SERVICE process shares, and an administrator could not write the file without
first running code as that account.

**The run-time check**, the counterpart of "config must be mode 0600": the
agent refuses to run when `config.json` or `token.bin` has an owner other than
Administrators or SYSTEM, or an access entry for anyone but SYSTEM,
Administrators and the two task SIDs.

**Entering it.** `Set-PlexusServerAgentToken` reads the token from a prompt
(`Read-Host -AsSecureString`) or from standard input. It is never a parameter:
a command line is recorded by process auditing and by PowerShell's own logs.
The file is written whole to a temporary name and then swapped in, so a task
that runs during a rotation reads the old token or the new one, never half.

**In use.** The token is decrypted for one request and sent in the
`Authorization` header. It is set through the .NET request object, not passed
to a cmdlet: PowerShell module logging records the parameter values of cmdlets
(S26, not fetched). **[confirm]** with module logging, script block logging
and transcription all on that the token appears in none of them.

**The connection**, matching `submit` in the Linux agent:

- `System.Net.HttpWebRequest`, `POST`, 15 second timeout, body at most
  `MAX_REPORT_BYTES`, only `204` is success.
- `AllowAutoRedirect = $false`: the token is never sent to another origin.
- An empty `WebProxy`: no system or environment proxy is used.
- The server must be an `https` origin with no user, path, query or fragment.
- The certificate is checked by Windows against the machine's trusted roots,
  host name included. A private CA is either installed in the machine's root
  store by the operator, or named as `ca_file`; the agent then accepts only a
  chain that ends in that certificate. **[confirm]** the chain check with
  .NET Framework 4.7.2, which has no custom root trust mode.
- TLS 1.2, and TLS 1.3 where Windows supports it (S2), set for the agent's own
  process. Microsoft's advice is to leave the choice to the operating system
  (S27); the agent sets it because the default depends on how
  `powershell.exe` was built, which the agent does not control.
  **[confirm]** the default on each version; if it is already TLS 1.2 or
  better everywhere, drop the setting.

## Packaging and signing

**Package.** One archive per Plexus release,
`plexus-server-agent-windows-<version>.zip`, built by CI from
`deploy/windows/server-agent/`, with its SHA-256 published beside it:

```
PlexusServerAgent.psd1     manifest and the protocol constants
PlexusServerAgent.psm1     config, token, readers, report, submit
Send-PlexusReport.ps1      the task's entry point: health | posture
Install-PlexusServerAgent.ps1
Uninstall-PlexusServerAgent.ps1
tasks\ServerAgentHealth.xml, tasks\ServerAgentPosture.xml
VERSION
```

As on Linux, the agent and the Plexus server come from the same release, and
Plexus is updated first. The server's report schema forbids unknown fields, so
a Windows agent newer than the server gets `422`; the agent logs that as "the
Plexus server is older than this agent".

**Signing.** Every `.ps1`, `.psm1` and `.psd1` carries an Authenticode
signature (SHA-256, with a timestamp so it stays valid after the certificate
expires) (S28, not fetched).

- The tasks run `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy
  AllSigned -File ...`, so a changed or unsigned script does not run.
- Microsoft does not call the execution policy a security boundary, and a
  Group Policy setting overrides the command-line one (S29, not fetched). The
  protection against tampering is the ACL of `%ProgramFiles%` (only
  administrators can write); the signature shows where the files came from.
- `AllSigned` without a prompt needs the signer in the machine's Trusted
  Publishers store. The installer adds it only when run with
  `-TrustPublisher`: a machine-wide trust change is the administrator's choice.
  **[confirm]** that a task fails cleanly, not hangs, when the publisher is
  not trusted.
- Under application control (App Control for Business, AppLocker) a script
  whose signer the policy does not allow runs in Constrained Language mode,
  where COM objects and .NET calls are blocked (S30, not fetched). The agent
  checks the language mode first and exits with one clear log line.

**Who signs is the owner's decision**, and the build step cannot be finished
without it:

1. The project signs releases with a publicly trusted code-signing
   certificate. This needs a purchase and a place to keep the key.
2. Releases ship unsigned, and each operator signs with their own
   organisation's certificate (`Set-AuthenticodeSignature`) before installing.

The installer supports both: it verifies every file
(`Get-AuthenticodeSignature`, status `Valid`) and compares the signer's
thumbprint with the one the operator passes. Until the decision, only the
second path exists.

## Install, update, remove

All three are run by an administrator on the server, from an elevated prompt or
a configuration management tool. Plexus cannot trigger them.

**Install** (`Install-PlexusServerAgent.ps1`). Each step first checks whether
it is already done, so a run that was interrupted (a closed session, a restart)
is finished by running it again:

1. Check the build is supported, the language mode is Full, and report the
   effective execution policy.
2. Verify the signatures.
3. Copy the files to `%ProgramFiles%\Plexus\ServerAgent\<version>\` and check
   that only SYSTEM and Administrators can write there.
4. Create `%ProgramData%\Plexus\ServerAgent\` with the ACL above. Write
   `config.json` from the parameters if there is none.
5. Register the event log source `PlexusServerAgent` in the Application log.
   **[confirm]** that LOCAL SERVICE can write to it.
6. Register `\Plexus\ServerAgentHealth` and `\Plexus\ServerAgentPosture` from
   the XML, pointing at the versioned folder. Read the two task SIDs and grant
   them read on the two files.
7. Ask for the token if `token.bin` is missing.
8. Run the health task once and print whether Plexus answered `204`.

`config.json`, with invented values:

```json
{
  "config_version": 1,
  "server": "https://plexus.example.net",
  "services": ["W32Time", "Dnscache"],
  "volumes": ["C:"],
  "update_search": "offline"
}
```

Up to 32 services and 16 volumes (`MAX_UNITS`, `MAX_MOUNTS`). A service name is
checked against a fixed pattern before it is used in a query. Unknown keys are
ignored with a warning; a `config_version` newer than the agent stops it.

**Update.** Run the new release's installer. It copies the new version beside
the old one, re-registers each task to point at it, then deletes the old
folder. Each task is registered over the existing one, so an interruption
leaves a task on the old version or the new one, both complete.
`config.json` and `token.bin` are not touched. The task path is unchanged, so
the task SIDs and the ACL stay valid. A second installer started at the same
time stops at a lock file.

**Remove** (`Uninstall-PlexusServerAgent.ps1`): end and unregister the two
tasks, delete both folders (the token with them), remove the event source, and
remove the publisher certificate only if this installer added it. Then revoke
the agent in Plexus, which clears its alerts as today. `-KeepConfig` leaves
`config.json` for a reinstall; the token is always deleted.

**Turning reporting off** without removing: disable the two tasks.

## Server changes

Listed here because the design is not done until the server can take the
report; none is made by this document. All additions are optional fields, so
Linux agents of this and earlier releases are unaffected.

| Where | Change |
|---|---|
| `netcontrol/routes/server_agents.py` `PostureReport.source` | add `"windows"` |
| `Firewall.backend` | add `"windows"`; `active`, `incoming` and `active_zones` are reused, and `firewall_condition` then judges it with no change |
| `Storage` | optional `spaces`: a check with `total`, up to 32 pools and 32 virtual disks, each a name, a health of `Healthy`, `Warning`, `Unhealthy` or `Unknown`, and for pools `read_only` |
| `_storage` | count a pool or virtual disk that is not `Healthy`; `spaces` joins the "all reads known" rule only when present, so Linux reports still clear |
| `conditions` | the texts "No Linux agent heartbeat" and "required systemd service(s)" become neutral; `paused` joins the stopped states |
| `agent_cves` | it already hands the report's own `cves` on when there are no `packages` (the DNF path). **Check before coding** that `cve_check` in `netcontrol/routes/host_monitor.py` and the Readings page treat that the same whatever the `source` |
| `cve_conditions` text | "package CVE(s)" also covers a pending security update |
| The agent list and Readings page | show Windows and its version; hide md, ZFS, packages and Docker rows that do not apply instead of showing them as failed; the section title "Linux server agents" becomes "Server agents" |
| Docs | a new `docs/windows-server-monitoring.md` and its entry in `netcontrol/docs_catalog.py`; `docs/api-reference.md`; `docs/vendor-monitoring-coverage.md`; `CHANGELOG.md` |

As built, the posture report differs from the table in three ways. The agent
sends the three firewall `profiles` (name, `enabled`, `inbound`, `connected`)
and no `active` or `incoming` of its own: Plexus judges the profiles in use,
so a value the agent could not read cannot clear an alert. Microsoft Defender
is a reading the table did not have (`defender`: `mode`, `antivirus_enabled`,
`realtime_enabled`, `signature_age_days`, alert `server_defender`). CVEs from
pending security updates and the automatic update setting are not sent yet.

Enrolment, rotation, revocation, the token format, the rate limit, the five
minute heartbeat and the metric names stay as they are. `mounts` keys and
service names are free text of up to 200 characters already, so `C:` and
`W32Time` need no schema change.

## Steps

Each step is one piece of work that can be reviewed alone. Steps 2 to 6 do not
start before step 1 has answered the **[confirm]** items they rest on.

1. **Real-server check.** A read-only probe script (not shipped) that runs each
   reading as LOCAL SERVICE with the hardened task settings on Windows Server
   2019, 2022 and 2025, Server Core and Desktop Experience, and writes down
   for each: worked or the error, the values and their exact spelling, the
   run time. Needs servers only the owner can supply. Its result is written
   into this file in place of each **[confirm]**.
2. **Server.** The schema, evaluation and wording changes above, with sample
   Windows reports (invented data) as test fixtures checked against the
   report models, and a Linux report of the current release still accepted
   and judged as before.
3. **Agent core and health.** The module, config and ACL check, token read,
   submit, the health readers, and the entry script. Tests with Pester on
   mocked readers that the built report equals the step 2 fixtures (types
   included: Windows PowerShell's JSON conversion unrolls one-element lists
   and writes whole numbers as decimals unless the code is typed). A new CI
   job on a Windows runner with the script analyzer and Pester, and the
   constants-match test on the Python side; `ci.yml` and
   `agent-index/testing-and-ci.md` in the same change.
4. **Posture readers.** Updates, reboot flag, automatic updates, CVEs from
   pending security updates, firewall, disk health.
5. **Install, update, remove.** The three scripts, the task XML, the ACLs and
   the token command, with the interrupted-run and second-installer cases
   tested.
6. **Package and signing.** The archive and its checksum in the release
   workflow; signing once the owner has decided who signs. `deploy/` guides
   and the air-gap bundle list the new archive.
7. **User interface and guide.** The page changes above and
   `docs/windows-server-monitoring.md`, which states every gap of this file
   in the user's words.
8. **Later, each its own design.** Containers on Windows; a CVE assessment
   made by Plexus from the build and Microsoft's security update data, which
   would close the "only what Windows Update offers" gap; dynamic disk
   volumes; Windows Server 2016 if the owner wants it under extended security
   updates.

## Needs a real server

Every **[confirm]** above, in one list for step 1:

1. Server Core has every module and COM class used.
2. The CPU formula matches Performance Monitor; the cost of a one-minute run.
3. `FreePhysicalMemory` is the "Available" figure.
4. Which services, classes and cmdlets LOCAL SERVICE cannot read: the
   processor class, `Win32_Service`, storage pools, virtual disks, physical
   disks, firewall profiles, connection profiles, the update search, the
   reboot flag, the automatic update settings.
5. `powershell.exe` and the readers start with only `SeChangeNotifyPrivilege`.
6. Physical disk status values and codes; a failing disk outside a pool shows
   `Predictive Failure`; the read does not wake a sleeping disk.
7. The offline update search: result from an old or empty cache, duration.
8. `NotificationLevel` follows Group Policy on 2019 to 2025.
9. `CveIDs` and `MsrcSeverity` on current cumulative updates; how to tell a
   security update when the severity is empty.
10. `ActiveStore` never returns `NotConfigured`; the values of
    `DefaultInboundAction`.
11. A documented source for the build's update revision.
12. The token appears in no PowerShell log or transcript.
13. The private CA chain check on .NET Framework 4.7.2.
14. The default TLS versions of `powershell.exe` on each version.
15. A task whose publisher is not trusted fails and does not hang.
16. LOCAL SERVICE can write to the registered event source.
17. A firewall rule can be tied to the task's SID.

## Sources

Microsoft documentation. "Fetched" means the page was read on 2026-12-29 and
the statement taken from it. The others are cited from the assistant's
knowledge of the page: their address and content must be re-read before the
code that rests on them is written.

| | Page | Fetched |
|---|---|---|
| S1 | Windows Server release information, `https://learn.microsoft.com/en-us/windows/release-health/windows-server-release-info` | yes |
| S2 | Protocols in TLS/SSL (Schannel SSP), `https://learn.microsoft.com/en-us/windows/win32/secauthn/protocols-in-tls-ssl--schannel-ssp-` | yes |
| S3 | Interval (repetitionType) element, `https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-interval-repetitiontype-element` | yes |
| S4 | WMI performance counter types, `https://learn.microsoft.com/en-us/windows/win32/wmisdk/wmi-performance-counter-types` (index fetched; the timer algorithm page with the formula was not) | partly |
| S5 | Win32_OperatingSystem class, `https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-operatingsystem` | no |
| S6 | Win32_Volume class, `https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-volume` | no |
| S7 | Win32_Service class, `https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-service` | no |
| S8 | Configure Docker in Windows, "Set Docker security group", `https://learn.microsoft.com/en-us/virtualization/windowscontainers/manage-docker/configure-docker-daemon` | yes |
| S9 | Storage Spaces and Storage Spaces Direct health and operational states, `https://learn.microsoft.com/en-us/windows-server/storage/storage-spaces/storage-spaces-states` | yes |
| S10 | Get-PhysicalDisk, `https://learn.microsoft.com/en-us/powershell/module/storage/get-physicaldisk` | no |
| S11 | IUpdateSearcher::Search, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdatesearcher-search` | yes |
| S12 | IUpdateSearcher::get_Online, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdatesearcher-get_online` | yes |
| S13 | IAutomaticUpdatesResults, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nn-wuapi-iautomaticupdatesresults` | no |
| S14 | ISystemInformation::get_RebootRequired, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-isysteminformation-get_rebootrequired` | yes |
| S15 | AutomaticUpdatesNotificationLevel, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/ne-wuapi-automaticupdatesnotificationlevel` | yes |
| S16 | IUpdate2::get_CveIDs, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdate2-get_cveids` | yes |
| S17 | IUpdate::get_MsrcSeverity, `https://learn.microsoft.com/en-us/windows/win32/api/wuapi/nf-wuapi-iupdate-get_msrcseverity` | yes |
| S18 | Win32_QuickFixEngineering class, `https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-quickfixengineering` | yes |
| S19 | Get-NetFirewallProfile, `https://learn.microsoft.com/en-us/powershell/module/netsecurity/get-netfirewallprofile` | yes |
| S20 | Installing Windows PowerShell, `https://learn.microsoft.com/en-us/powershell/scripting/windows-powershell/install/installing-windows-powershell` | no |
| S21 | Get-NetConnectionProfile, `https://learn.microsoft.com/en-us/powershell/module/netconnection/get-netconnectionprofile` | no |
| S22 | LocalService account, `https://learn.microsoft.com/en-us/windows/win32/services/localservice-account` | yes |
| S23 | Task security hardening, `https://learn.microsoft.com/en-us/windows/win32/taskschd/task-security-hardening` | yes |
| S24 | Access to WMI namespaces, `https://learn.microsoft.com/en-us/windows/win32/wmisdk/access-to-wmi-namespaces` | yes |
| S25 | DataProtectionScope enum, `https://learn.microsoft.com/en-us/dotnet/api/system.security.cryptography.dataprotectionscope` | yes |
| S26 | about_Logging_Windows, `https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_logging_windows` | no |
| S27 | Transport Layer Security (TLS) best practices with .NET Framework, `https://learn.microsoft.com/en-us/dotnet/framework/network-programming/tls` | yes |
| S28 | about_Signing, `https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_signing` | no |
| S29 | about_Execution_Policies, `https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies` | no |
| S30 | about_Language_Modes, `https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_language_modes` | no |
