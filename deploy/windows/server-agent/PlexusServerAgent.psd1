@{
    RootModule        = 'PlexusServerAgent.psm1'
    ModuleVersion     = '0.9.0'
    GUID              = '6f0c1c1e-6a0b-4a55-9d0e-2a7f1d0c5b11'
    Author            = 'Plexus'
    Description       = 'Read-only, push-only health and security posture reporting for Windows Server. Run on the monitored server.'
    PowerShellVersion = '5.1'
    FunctionsToExport = @(
        'Complete-PlexusEventState'
        'ConvertTo-PlexusEvent'
        'ConvertTo-PlexusEventLevel'
        'ConvertTo-PlexusFirewallValue'
        'ConvertTo-PlexusJson'
        'ConvertTo-PlexusServiceState'
        'Get-PlexusConnectedCategories'
        'Get-PlexusCpuPercent'
        'Get-PlexusDefenderCheck'
        'Get-PlexusEventCheck'
        'Get-PlexusEventNewest'
        'Get-PlexusEventReport'
        'Get-PlexusEventRows'
        'Get-PlexusEventStatePath'
        'Get-PlexusFileSecurity'
        'Get-PlexusFirewallCheck'
        'Get-PlexusFirewallProfileRows'
        'Get-PlexusHyperV'
        'Get-PlexusInstalledUpdateIds'
        'Get-PlexusInstalledUpdates'
        'Get-PlexusLastUpdateSearch'
        'Get-PlexusMemoryPercent'
        'Get-PlexusNow'
        'Get-PlexusOperatingSystem'
        'Get-PlexusPendingUpdates'
        'Get-PlexusProtocol'
        'Get-PlexusRelease'
        'Get-PlexusRestartRequired'
        'Get-PlexusServiceKeyNames'
        'Get-PlexusServiceStates'
        'Get-PlexusUpdateCheck'
        'Get-PlexusUpdateRevision'
        'Get-PlexusUptimeSeconds'
        'Get-PlexusVolumePercents'
        'Invoke-PlexusCim'
        'Invoke-PlexusHttpPost'
        'Invoke-PlexusServerAgent'
        'New-PlexusHealthReport'
        'New-PlexusPostureReport'
        'New-PlexusVirtualizationReport'
        'Protect-PlexusAgentFile'
        'Read-PlexusAgentConfig'
        'Read-PlexusAgentToken'
        'Read-PlexusEventState'
        'Read-PlexusTokenInput'
        'Send-PlexusAgentReport'
        'Set-PlexusServerAgentToken'
        'Test-PlexusAclEntries'
        'Test-PlexusCimAbsent'
        'Write-PlexusEventState'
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
            PostureInterval = 1800
            MaxReportBytes = 4194304
            MaxUnits       = 32
            MaxMounts      = 16
            MaxDisks       = 16
            MaxArrays      = 32
            MaxEvents      = 100
            VirtualizationInterval = 300
            MaxVirtualMachines = 2048
            MaxVmAdapters  = 12
            MaxVmAddresses = 16
            MaxVirtualSwitches = 64
            MaxClusterNodes = 64
            MaxHyperVVolumes = 256
        }
    }
}
