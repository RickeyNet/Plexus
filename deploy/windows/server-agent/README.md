# Windows Server health service

Use **64-bit Windows PowerShell 5.1 as administrator** on Windows Server 2019,
2022 or 2025. Use the scripts from the release matching your Plexus server.
Update Plexus first. The service sends health once a minute and a security
posture report every 30 minutes. It needs outbound HTTPS to Plexus and a
certificate chain trusted by the machine. Server 2019 needs TLS 1.2 enabled at
the server.

## Install

Until signed packages are available, have your organisation sign all the
`.ps1`, `.psm1` and `.psd1` files in this folder. For example, on the signing
machine, with `$cert` your code signing certificate and `$timestamp` your
timestamp server URL:

```powershell
Get-ChildItem -File -Filter '*.ps*1' | ForEach-Object {
    Set-AuthenticodeSignature -FilePath $_.FullName -Certificate $cert -HashAlgorithm SHA256 -TimestampServer $timestamp
}
```

On the monitored server, set `$pin` to the signer's thumbprint obtained from
your administrator. Verify the installer itself before running it:

```powershell
$signature = Get-AuthenticodeSignature .\Install-PlexusServerAgent.ps1
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $pin) {
    throw 'Unexpected installer signature'
}
.\Install-PlexusServerAgent.ps1 -PublisherThumbprint $pin -Server https://plexus.example.com -Services W32Time,Dnscache -Volumes C:
```

The chain must already be trusted. If the signer isn't in the machine's
Trusted Publishers store, add `-TrustPublisher` only if you want to trust it
machine-wide. The installer checks each file and builds a small service host
from its signed source with the installed .NET Framework compiler. Application
control must allow that executable and the signed scripts in Full Language
mode. The service runs each report with `AllSigned` and no profile.

Enter the per-server token from Plexus at the hidden prompt or supply one line
on standard input. Never put it on the command line. Use service **key names**
and local volumes. Defaults are no required services and `C:`. The installer
reports whether Plexus accepted the first report (HTTP 204). Check the
Application log, source `PlexusServerAgent`, for changes in reporting status.
The service retries after a failed report and starts automatically after reboot.

## Storage health

Each heartbeat includes physical disks, storage pools (excluding the system's
pool of unallocated disks) and virtual disks visible to the service through
the Windows Storage provider. This is independent of the volumes you select.
Windows reports the health of the devices it sees, not individual drives
hidden behind a hardware RAID controller. The service sends names and health,
not serial numbers or raw SMART data.

Open the server's **Readings > Storage health** in **Settings > Monitoring**.
Windows warnings show as **Degraded**; unhealthy devices and explicit failures,
including predictive disk failure, show as **Failed**. Either opens a storage
alert. An unreadable device shows **Unknown**. If a provider query fails, that
group shows **Unknown (collection failed)** and the others still report.
The report lists up to 16 physical disks, 32 pools and 32 virtual disks, with
problems first. When a list is longer, the service counts healthy items across
the whole list. The alert clears only when all three checks succeed and every
item is healthy, including those not listed.

## Windows log events

The service reads no Windows log until an administrator of the server names
events in `config.json`. Each entry names one of the **System**,
**Application** and **Security** logs and 1 to 20 event numbers:

```json
"events": [
  {"log": "System", "ids": [41, 6008, 7031, 7034]},
  {"log": "Security", "ids": [4625, 4740]}
]
```

Edit the file as an administrator and restart the service. Plexus cannot
change this setting. Remove `events` to turn the reading off.

Once a minute, with the health report, the service sends the named events
logged since its last accepted report: the event number, level, provider,
time and up to 1000 characters of its text. A log named for the first time
starts at its newest event; nothing older is sent. The Security log is
readable only after you add the service account
`NT SERVICE\PlexusServerAgent` to the local group **Event Log Readers** and
restart the service.

In Plexus the events are listed under **Monitoring > Events** with the
server's other events, as `WinEvent-<log>[<event number>]: <provider>: <text>`.
To be alerted, add a custom rule under **Monitoring > Configure > Rules**
(Kind **Syslog rules**) that matches that text, for example **contains**
`WinEvent-System[7031]`. See [Syslog rules](../../../docs/syslog-rules.md#windows-log-events).

Limits:

- At most 100 events of one log go into one report, oldest first. The rest of
  what that run read are not sent later. Plexus adds one event that says how
  many were left out (`... chosen event(s) were not sent`), and a rule can
  alert on it. During a burst the service counts up to 1000 such events a
  minute; a longer burst is read over the following minutes.
- The service keeps where it read each log to in
  `%ProgramData%\Plexus\ServerAgent\state\events.json`, the one folder it
  may write to, and moves on only after Plexus accepts the events. After a
  restart, or a report that got no answer, it sends the same events again and
  Plexus stores each once. Events logged while the service was stopped are
  sent when it runs again.
- If Plexus rejects a health report with events (HTTP 422), the service
  retries once without events. Health readings can still arrive while Plexus
  rejects the events. Each run tries the pending events before newer ones.
- Not covered: events that Windows overwrote before the service read them; a
  log that was cleared and then grew past the old place within one minute;
  the events between an unreadable or deleted `events.json` and the next run
  (reading starts again at the newest event). Removing the service deletes
  the folder.
- A log the service cannot read is reported as not read and the others still
  report; its place is kept. If the `state` folder is missing (a service
  installed before this release), no event is read: run this release's
  installer.
- Not yet checked on a production server: the reading under the restricted
  service account, and the Event Log Readers step for the Security log.

## Security posture

Every 30 minutes, and when the service starts, it sends a second report.
Open **Settings > Monitoring > Server agents > Readings** or the device's
**Overview** and look under **Security posture**. The service reads only;
it installs no update and changes no settings.

| Reading | Read from | Shown | Alert |
|---|---|---|---|
| Known vulnerabilities | The exact build of Windows (the version with its update revision, as `winver` shows it, read from `UBR` under `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion`) and the numbers of the installed updates (`Win32_QuickFixEngineering`). The service downloads nothing: Plexus compares them with Microsoft's security update data, which it downloads itself. | The CVEs the build is missing the fix for, each with the update that fixes it, or **Not assessed**. See [Windows Server](../../../docs/os-cve-feeds.md#windows-server). | `server_cves_critical` and `server_cves_high`, as for Linux servers. |
| Automatic updates | The Windows Update Agent's `Microsoft.Update.AutoUpdate` object, `Settings.NotificationLevel` (service 0.8.0 or later). | **Configured** for scheduled installation (4). **Not configured** for unset (0), disabled (1), notify before download (2) or notify before installation (3). **Unknown** for any other value, a failed read or an older service. | None. |
| Pending updates | The Windows Update Agent's own search for software updates that are offered and not installed. By default it reads what the server already knows and contacts nothing. | The count, up to 200 names (the KB number and title) and the time of the last search. | None. History metric `server_updates_pending`. |
| Restart needed | Windows Update's own flag. | **Yes**, **No** or **Unknown**. It covers updates only: a restart pending for another reason is not seen, so **No** is not proof that none is pending. | None. History metric `server_reboot_required`. |
| Windows Firewall | The policy in force (Group Policy and local settings together) for the Domain, Private and Public profiles, and which profiles a connected network uses. | Each profile: **On** or **Off**, default inbound **Block** or **Allow**, and whether it is in use. | `server_firewall` (warning) when a profile in use is off or allows incoming traffic by default. All three profiles are judged when no network is connected or the networks could not be read. History metric `server_firewall_active`. |
| Microsoft Defender | Its own status: running mode, antivirus, real-time protection and the age of the definitions. | Each value, or **Not running**, **Passive** or **Not installed**. | `server_defender` (warning) when Defender is not running. In active mode it also warns if the antivirus or real-time protection is off, or the definitions are more than 7 days old. History metrics `server_defender_protected` and `server_defender_signature_age_days`. |

A reading that cannot be trusted never shows as clean, and never resolves an
alert:

- A read that fails (access denied, a time-out, an error) shows **Unknown**.
  A problem that was read still raises its alert.
- The automatic installation setting is read independently of the search.
  It does not confirm that updates installed successfully. How the reported
  level reflects Group Policy still needs confirmation on Windows Server.
- The update count is sent only when Windows completed a search for updates in
  the last 7 days. Otherwise it shows **Unknown** with the time of the last
  search, and the chart has a gap. An empty list from an old search is not
  proof that nothing is pending.
- Vulnerabilities show **Not assessed**, never none, when the update revision
  or the installed updates could not be read, when Microsoft's data does not
  cover the build, and when Plexus has no data newer than three days.
- A posture report older than two hours is marked stale. It raises nothing and
  resolves nothing until a new one arrives, and adds nothing to the history.
- With the Windows Update service disabled the pending update count shows **Not
  available**. With Microsoft Defender not installed its reading shows **Not
  installed**, and an open Defender alert resolves.
- When the page shows **Running mode unknown**, Plexus neither opens nor
  resolves a Defender alert, even if antivirus or real-time protection shows
  **Off**. Defender may be in passive mode while another antivirus protects
  the server. Plexus records neither Defender history metric for that reading.
- In passive mode another antivirus product protects the server. Plexus shows
  **Passive** and raises no Defender alert; it does not check the other
  product. A third-party firewall that turns Windows Firewall off raises the
  firewall alert: suppress it on that server.

`"update_search": "online"` in `config.json` (or `-UpdateSearch online` at the
first install) lets the search ask the update source the server is already
configured for. On a server managed by an update server the list holds only
what that server offers.

Gaps: only Windows itself is assessed for CVEs, not other installed software
or containers; firewall rules are not audited. Nothing
here has been checked on a production server yet: which of these readings the
restricted service account may make on Windows Server 2019, 2022 and 2025
still needs confirming. A reading it may not make shows **Unknown**,
with the kind of error in the service's output; the others still
report.

In the Application log, source `PlexusServerAgent`, event 205 says a posture
report was accepted and event 2 that one failed. After a failure, or a restart
of the service within 15 minutes of the last accepted report, the service
tries again after five minutes.

## Hyper-V

Every 5 minutes, and when the service starts, it sends a third report about
the server as a Hyper-V server. It reads local volumes (`root\cimv2`),
the Hyper-V provider (`root\virtualization\v2`) and, on a node of a failover cluster, the local
cluster provider (`root\MSCluster`). It connects to no other server, runs no
command, signs in to no guest and changes nothing.

| Read | Sent |
|---|---|
| Virtual machines | The machine's GUID and name, its state (running, off, saved, paused, or in between), its health as Hyper-V gives it (good, degraded, failed or unknown), whether it is being moved, its virtual processors, its memory in MB (the startup memory when memory is dynamic), the number and capacity of its virtual hard disks. Checkpoints and planned copies are not machines |
| What a running machine uses | The mean load of its virtual processors (a whole percentage) and the memory Hyper-V has assigned to it in MB. A machine that does not run sends neither |
| Network adapters | Each adapter's identity, label and MAC address and, when the guest reports them, its addresses and masks |
| Virtual switches | Name and health |
| Failover cluster | The cluster's name and each node's name and state |
| Storage (0.9.0 onward) | Cluster Shared Volumes on a node, or the local fixed volumes holding VM configurations and virtual hard disks on a standalone server. Each has a Windows volume identity, name, state, capacity and free bytes when available |

Update Plexus before the agent. On **Virtualization > Datastores** a shared
volume appears once per cluster. The agent compares current settings and
disk paths to local drive letters, volume device paths and folder mounts
reported by `Win32_Volume`. It does not open files or follow network paths.
It lists at most 256 volumes and marks a cut list incomplete. If adding
storage would put the report over 4 MiB, it sends the report without storage.
This leaves the last reading in place without extending its 15-minute lifetime.
When the cluster gives only a friendly name, the agent looks up the local
volume device ID by that mount. Without a match it marks the list incomplete
instead of reporting the same volume under a second identity.
The `volumes` setting and filesystem alert on the inventory host are separate.

A value Hyper-V does not give is sent as unknown, never as zero: a disk
without a size, memory in a unit that is not megabytes, a processor without
a load, a machine with several memory devices (their sizes are not known to
add up). When the load or the assigned memory cannot be read at all, the
machines are still listed. No file name, no
checkpoint and no guest data beyond the addresses is sent. A report holds at
most 2048 machines; past that it says that its list is incomplete.

In Plexus the machines appear under **Assets > Virtualization**, and the
server, its failover cluster and its machines under **Monitoring >
Availability** with their uptime, outages, usage history and alerts; see
[Microsoft Hyper-V servers](../../../docs/virtualization.md#microsoft-hyper-v-servers).

**A server without the Hyper-V role** has no Hyper-V provider. The report
says so and nothing else happens.

**Access.** The service account (`NT SERVICE\PlexusServerAgent`) cannot read
Hyper-V until an administrator of the server allows it. Grant it **Enable
Account** (read) on `root\virtualization\v2` and, on a cluster node,
`root\MSCluster` (**Computer Management > Services and Applications > WMI
Control > Properties > Security**), then check under **Readings** that the
number of machines is the number the server has. Do not add the service to
**Hyper-V Administrators** or to **Administrators**: either lets it change
virtual machines. Whether read access alone shows every machine on each
Windows Server release is not confirmed (gap); the service guards against
the two failures it can see:

- The provider does not show the server itself: the report says Hyper-V
  could not be read.
- No machine is shown while the hypervisor runs some, or the hypervisor
  cannot be asked: the report says the machines could not be read, never
  that there are none.

In both cases Plexus keeps the server's machines as last reported.

For storage the same restricted account needs **Enable Account** on
`root\cimv2` to read `Win32_Volume` (also used for health) and, on cluster
nodes, read access to `MSCluster_ClusterSharedVolume` in `root\MSCluster`.
No remote access, write rights or cluster management commands are needed.
If the volume list cannot be read, machines still report. If only the space
read fails, the cluster's own state is still available and the sizes stay blank.

Not covered: a list that is shown in part (some machines hidden from the
account) is taken as complete; virtual hard disk usage, files and
checkpoints; the disk and network rates of a machine and the memory its
guest uses; which switch an adapter is connected to; Storage Spaces Direct
internals (the server's own disks and pools are in
[Storage health](#storage-health)). Plexus knows a failover
cluster by its name: two clusters with one name are told apart only by
their nodes not naming each other. The Hyper-V readers were checked
against invented provider data only, and their tests
(`tests/windows_agent`) have not been run on a Windows Server with the role.

A Plexus server older than the agent refuses this report. The Application
log then records **Virtualization report failed** once; health and security
posture keep reporting.

## Update, rotate or remove

Run the next signed package's installer with `-PublisherThumbprint $pin`.
Each distinct package needs its own `ModuleVersion` in the signed manifest.
An interrupted install or update can be rerun. A second installer cannot run
while another holds the lock. New settings on the command line are ignored
when `config.json` exists.

`%ProgramData%\Plexus\ServerAgent` holds `config.json` and the machine-encrypted
`token.bin`. Only the specific service identity has read access besides
SYSTEM and Administrators. The service may write only to the `state` folder
below it, which holds where each Windows log was read to. Do not grant access to the shared Local Service
account. After rotating the token in Plexus, from the matching signed folder:

```powershell
Import-Module .\PlexusServerAgent.psd1
Set-PlexusServerAgentToken
Restart-Service PlexusServerAgent
```

For removal, run `.\Uninstall-PlexusServerAgent.ps1` from the signed package,
then revoke the token in Plexus. Add `-KeepConfig` to retain just the settings
for a reinstall. The token is always removed. The installer removes only
publisher trust it added itself.
