@{
    RootModule        = 'PlexusServerAgent.psm1'
    ModuleVersion     = '0.2.0'
    GUID              = '6f0c1c1e-6a0b-4a55-9d0e-2a7f1d0c5b11'
    Author            = 'Plexus'
    Description       = 'Read-only, push-only health reporting for Windows Server. Run on the monitored server.'
    PowerShellVersion = '5.1'
    FunctionsToExport = @(
        'ConvertTo-PlexusJson'
        'ConvertTo-PlexusServiceState'
        'Get-PlexusCpuPercent'
        'Get-PlexusFileSecurity'
        'Get-PlexusMemoryPercent'
        'Get-PlexusOperatingSystem'
        'Get-PlexusProtocol'
        'Get-PlexusRelease'
        'Get-PlexusServiceKeyNames'
        'Get-PlexusServiceStates'
        'Get-PlexusUptimeSeconds'
        'Get-PlexusVolumePercents'
        'Invoke-PlexusCim'
        'Invoke-PlexusHttpPost'
        'Invoke-PlexusServerAgent'
        'New-PlexusHealthReport'
        'Protect-PlexusAgentFile'
        'Read-PlexusAgentConfig'
        'Read-PlexusAgentToken'
        'Read-PlexusTokenInput'
        'Send-PlexusAgentReport'
        'Set-PlexusServerAgentToken'
        'Test-PlexusAclEntries'
        'Write-PlexusLog'
    )
    CmdletsToExport   = @()
    VariablesToExport = @()
    AliasesToExport   = @()
    PrivateData       = @{
        # The values of netcontrol/server_agent_protocol.py. tests/test_server_agents.py
        # fails when one differs.
        Protocol = @{
            ReportPath     = '/api/server-agent/v1/report'
            TokenPrefix    = 'plx_srv_'
            HealthInterval = 60
            MaxReportBytes = 4194304
            MaxUnits       = 32
            MaxMounts      = 16
            MaxDisks       = 16
            MaxArrays      = 32
        }
    }
}
