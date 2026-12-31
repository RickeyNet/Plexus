<#
.SYNOPSIS
Reads this Windows server's health, security posture or Hyper-V inventory and sends one report to Plexus.

.DESCRIPTION
health reads CPU, memory, the configured volumes, uptime, the configured
services and storage health of the server it runs on. posture reads the
pending updates, whether an update waits for a restart, each firewall
profile's state and default inbound action, and Microsoft Defender.
virtualization reads, on a server with the Hyper-V role, its virtual machines
(state, processors, memory, virtual disks, network adapters), its virtual
switches and its failover cluster; a server without the role says so. Each
report is sent to Plexus over HTTPS. It listens on
nothing, takes nothing back from Plexus and changes nothing on the server. A
value that cannot be read is sent as unknown, never as healthy.

The configuration folder (default %ProgramData%\Plexus\ServerAgent) holds
config.json and token.bin. Both must be owned by Administrators or SYSTEM and
readable only by them and the PlexusServerAgent service. config.json, with invented values:

    {
      "config_version": 1,
      "server": "https://plexus.example.net",
      "services": ["W32Time", "Dnscache"],
      "volumes": ["C:"]
    }

To store the token Plexus shows when the server is enrolled, in an elevated
Windows PowerShell:

    Import-Module .\PlexusServerAgent.psd1
    Protect-PlexusAgentFile -Path "$env:ProgramData\Plexus\ServerAgent\config.json"
    Set-PlexusServerAgentToken

.PARAMETER Kind
health (the default), posture or virtualization.

.PARAMETER ConfigDirectory
The folder of config.json and token.bin.

.PARAMETER PrintOnly
Print the report and send nothing. The token is not read.

.PARAMETER Repeat
Keep running and send one health report a minute, one posture report every
30 minutes or one virtualization report every 5 minutes, until stopped. Without it one report is sent, as the service that
starts the script needs.

.EXAMPLE
powershell.exe -NoProfile -NonInteractive -File Send-PlexusReport.ps1 health -Repeat
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][ValidateSet('health', 'posture', 'virtualization')][string]$Kind = 'health',
    [string]$ConfigDirectory = (Join-Path $env:ProgramData 'Plexus\ServerAgent'),
    [switch]$PrintOnly,
    [switch]$Repeat
)

if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') {
    # Under application control the readers and the token cannot work.
    Write-Warning 'plexus-server-agent: PowerShell is not in Full Language mode here; nothing was read or sent.'
    exit 1
}
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'PlexusServerAgent.psd1') -Force
exit (Invoke-PlexusServerAgent -Kind $Kind -ConfigDirectory $ConfigDirectory -PrintOnly:$PrintOnly -Repeat:$Repeat)
