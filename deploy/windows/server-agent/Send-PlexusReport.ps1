<#
.SYNOPSIS
Reads this Windows server's health and sends one report to Plexus.

.DESCRIPTION
Reads CPU, memory, the configured volumes, uptime and the configured services
of the server it runs on, and sends them to Plexus over HTTPS. It listens on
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
health. posture is not part of this version.

.PARAMETER ConfigDirectory
The folder of config.json and token.bin.

.PARAMETER PrintOnly
Print the report and send nothing. The token is not read.

.PARAMETER Repeat
Keep running and send one report a minute, until stopped. Without it one
report is sent, as the service that starts the script each minute needs.

.EXAMPLE
powershell.exe -NoProfile -NonInteractive -File Send-PlexusReport.ps1 health -Repeat
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][ValidateSet('health', 'posture')][string]$Kind = 'health',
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
