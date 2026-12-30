# Windows Server health service

Use **64-bit Windows PowerShell 5.1 as administrator** on Windows Server 2019,
2022 or 2025. Use the scripts from the release matching your Plexus server.
Update Plexus first. The service sends health once a minute, not a posture
report. It needs outbound HTTPS to Plexus and a certificate chain trusted by
the machine. Server 2019 needs TLS 1.2 enabled at the server.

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
problems first. Only a complete healthy report clears the alert.

## Update, rotate or remove

Run the next signed package's installer with `-PublisherThumbprint $pin`.
Each distinct package needs its own `ModuleVersion` in the signed manifest.
An interrupted install or update can be rerun. A second installer cannot run
while another holds the lock. New settings on the command line are ignored
when `config.json` exists.

`%ProgramData%\Plexus\ServerAgent` holds `config.json` and the machine-encrypted
`token.bin`. Only the specific service identity has read access besides
SYSTEM and Administrators. Do not grant access to the shared Local Service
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
