# Windows Server monitoring

The Plexus service sends the health of one inventory server every minute and
its security posture every 30 minutes. It makes outbound HTTPS requests only.
It does not accept commands, install updates or change security settings.

## Where it is and what you need

- A Plexus administrator adds the host to **Inventory** and opens **Settings >
  Monitoring > Server agents**, the same page as for [Linux servers](linux-server-monitoring.md).
  A server can send reports even if Plexus does not poll it.
- A local administrator installs the service on Windows Server 2019, 2022 or
  2025. Use elevated **64-bit Windows PowerShell 5.1** in Full Language mode.
  The installer builds the service executable with the installed .NET Framework
  compiler. Application control must allow the executable and signed scripts.
- The server needs an HTTPS address for Plexus with a certificate chain the
  machine trusts. For Server 2019 allow TLS 1.2 at the HTTPS endpoint.

## Prepare the installer

1. Choose **Enroll a server**, select **Inventory host** and set **Operating
   system** to **Windows Server**. This selects the instructions. Plexus
   displays the actual operating system and release once the service reports.
2. Choose **Download Windows installer (ZIP)** and extract it. The ZIP contains
   the five PowerShell files for this release, without a token or configuration.
   If unavailable, use `deploy/windows/server-agent` from the matching trusted
   Plexus release. You can **Cancel** before enrollment to get the files for an update.
3. Have your organization sign all five files (`.ps1`, `.psm1`, `.psd1`) with
   its trusted code-signing certificate. For example, on the signing machine,
   with `$cert` the certificate and `$timestamp` the timestamp server URL:

   ```powershell
   Get-ChildItem -File -Filter '*.ps*1' | ForEach-Object {
       Set-AuthenticodeSignature -FilePath $_.FullName -Certificate $cert -HashAlgorithm SHA256 -TimestampServer $timestamp
   }
   ```

4. Transfer the signed folder to the server. Obtain the signer's 40-character
   thumbprint independently from your administrator. The signing chain must
   already be trusted. The publisher must be in the machine's **Trusted
   Publishers** store; add `-TrustPublisher` to the installer command only if
   you intend to grant that machine-wide trust.

## Enroll and verify

1. Choose **Enroll** once for the selected host. **Copy token** copies a secret
   shown only in this dialog. The service uses it for every report until you
   rotate or revoke it. It cannot read Plexus data or report for another host.
   If another administrator already enrolled this host, use the existing row.
2. Open PowerShell as administrator in the signed folder. **Copy install
   commands** gives you the signature check and installer command. Confirm the
   address is reachable from the server (HTTPS origin only, no path). Adjust
   local volumes and required service **key names** as needed. By default the
   service watches `C:` and requires no services. For example:

   ```powershell
   $pin = Read-Host 'Trusted publisher thumbprint'
   $signature = Get-AuthenticodeSignature .\Install-PlexusServerAgent.ps1
   if ($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Thumbprint -eq $pin) {
       .\Install-PlexusServerAgent.ps1 -PublisherThumbprint $pin -Server https://plexus.example.com -Volumes C:,D: -Services W32Time
   } else {
       throw 'Unexpected installer signature'
   }
   ```

3. Enter the publisher thumbprint first. Paste the **token only at the hidden
   token prompt**, never into the command or a script. Copying commands
   replaces your clipboard, so use **Copy token** again at the prompt.
4. Check that the installer reports an accepted heartbeat (HTTP 204). Close the
   token dialog and choose **Readings**. Select the hostname to see the same
   **Server agent readings** on the device's **Overview**. Both views refresh
   every 30 seconds. Only Plexus administrators can see these reports.

## Read the reports

| State | Meaning and action |
|---|---|
| **Awaiting first report** | No health report yet. The operating system can show **Not reported** until the first report. |
| **Reporting** | A heartbeat arrived within five minutes. Check the individual readings for problems. |
| **Offline** | At least five minutes since enrollment or the last heartbeat. Plexus raises a heartbeat alert. Treat the displayed snapshot as historical. Check `Get-Service PlexusServerAgent`, the Application log (source `PlexusServerAgent`), HTTPS trust and the token. The service retries and starts automatically after reboot. |
| **Security posture report is stale** | The posture report is at least two hours old, even if health is current. It cannot raise or clear posture alerts. Check Application events 205 (accepted) and 2 (failed). |
| **No longer enrolled** | Revocation removes the row and device report. An open Readings dialog loses the old values on refresh. Enroll again for a new token. |

**Health** shows Windows version, CPU, memory, uptime, volume use, required
services and Windows storage health. A volume at least 90% full, a stopped,
paused or missing required service, or degraded or failed storage can raise
an alert. Windows sees only disks, pools and virtual disks exposed by its
storage provider. A controller may hide individual drives. Plexus omits Linux
checks such as systemd, Docker, md, ZFS and SMART.

**Storage health** lists up to 16 physical disks, 32 storage pools and 32
virtual disks, with problems first. For larger systems, update Plexus first,
then [update the Windows service](#update-rotate-or-revoke) to 0.7.2 or later.
It counts healthy items beyond these limits so the alert can clear after a
repair. An unknown reading or a failed check keeps the alert open.

**Security posture** shows the exact build when available, pending updates,
restart needed for updates, Windows Firewall profiles, Microsoft Defender and
[known vulnerabilities of the Windows build](os-cve-feeds.md#windows-server).
Plexus checks the build and installed updates against Microsoft's data. It
does not assess other installed software. Critical and high findings, unsafe
firewall profiles in use and Defender protection problems can raise alerts.
The charts show CPU and memory, critical and high findings and pending updates.

- **Unknown**, **Not assessed** and gaps in the charts do not mean zero or
  healthy. A failed read affects that check only. An older service may omit
  readings. **Not installed** and **Passive** distinguish absent Defender
  from a server using another antivirus product.
- **Automatic updates** shows **Configured** when Windows Update reports
  scheduled installation. **Not configured** means the setting is unset,
  disabled or requires someone to approve the download or installation.
  An unreadable or unrecognized setting shows **Unknown**, as does a service
  [older than 0.8.0](#update-rotate-or-revoke). This reports the setting,
  not whether updates installed successfully.
- Windows Update normally reads the local search results. A search older
  than seven days gives an unknown count. A disabled service shows **Not
  available**. Use `-UpdateSearch online` at first install to query the
  server's configured update source.
- Windows logs are optional and off by default. Configure `events` locally
  in `config.json` and restart the service. For example, add
  `"events": [{"log":"System","ids":[7031]}]`. Readings shows counts for
  the last report. See **Monitoring > Events** for the messages and
  [Windows log events](syslog-rules.md#windows-log-events) for alert rules.
  Reading the Security log needs **Event Log Readers** membership for
  `NT SERVICE\PlexusServerAgent`.
- On a server with the Hyper-V role, **Hyper-V** shows its virtual
  machines (how many, how many running), its virtual disks, its virtual
  switches and its failover cluster with the state of each node. The
  service sends this every 5 minutes; the machines are listed under
  **Assets > Virtualization**. From agent 0.9.0, **Datastores** there also
  lists Cluster Shared Volumes and standalone servers' local VM volumes. See
  [Microsoft Hyper-V servers](virtualization.md#microsoft-hyper-v-servers)
  (also for the uptime, alerts and usage history of the server, its failover
  cluster and its machines, and its Windows version under Software Versions)
  for the rules and for the access the service needs. A server without the
  role shows that it has none.
- Heartbeats do not measure host availability or SLA. Use inventory ICMP
  or synthetic probes for that.

## Update, rotate or revoke

Update Plexus first. Verify the new signed folder and rerun the installer
with `-PublisherThumbprint $pin`. An interrupted install can be rerun. Existing
settings and the machine-encrypted token under `%ProgramData%\Plexus\ServerAgent`
take precedence. Edit `config.json` locally as administrator and restart the
service to change settings.

If the token was lost, including after closing the dialog or interrupting
setup, choose **Rotate token** and confirm. The old token stops working
immediately. For a first install use the new token at the installer prompt.
For an existing service, in the verified signed folder run:

```powershell
Import-Module .\PlexusServerAgent.psd1 -ErrorAction Stop
Set-PlexusServerAgentToken
Restart-Service PlexusServerAgent
```

For removal run `.\Uninstall-PlexusServerAgent.ps1` from the signed package,
then choose **Revoke** and confirm in Plexus. Revoke immediately if the host
is no longer trusted. This stops acceptance of reports, removes the latest
snapshots and resolves agent alerts. It does not uninstall the service.
Metric history and received events follow normal retention.

## API

See [Server agents](api-reference.md#server-agents) for the administrator
operations and the report endpoint.
