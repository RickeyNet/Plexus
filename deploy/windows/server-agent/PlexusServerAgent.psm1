#Requires -Version 5.1
# Read-only, push-only health, security posture and Hyper-V reporting for Windows Server. Run on the monitored
# server. Design: docs/superpowers/specs/2026-12-29-windows-server-agent-design.md.
#
# The rule every reader keeps: a value that could not be read is sent as null
# (a number) or "unknown" (a service), never as a healthy value.

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

try { Add-Type -AssemblyName System.Security } catch { $null = $_ }  # DPAPI on Windows PowerShell

$script:Manifest = Import-PowerShellDataFile -LiteralPath (Join-Path $PSScriptRoot 'PlexusServerAgent.psd1')
$script:Protocol = $script:Manifest.PrivateData.Protocol
$script:SystemSid = 'S-1-5-18'
$script:AdministratorsSid = 'S-1-5-32-544'
# sc.exe showsid PlexusServerAgent. This SID is stable across machines and
# upgrades. Neither LOCAL SERVICE itself nor another service is a reader.
$script:ServiceSid = 'S-1-5-80-245630484-3316466982-323354368-1818919763-2969102675'
$script:ServiceName = '^[A-Za-z0-9_.$-]([A-Za-z0-9_.$ -]{0,198}[A-Za-z0-9_.$-])?\z'
$script:VolumeName = '^[A-Za-z]:(\\[^\\/:*?"<>|\x00-\x1f]+)*\z'
$script:Releases = @{ '17763' = '2019'; '20348' = '2022'; '26100' = '2025' }
$script:MaxUpdates = 200  # update names in one report; the count stays the real one
$script:UpdateSearchDays = 7  # an offline search older than this gives no count
$script:MaxInstalledUpdates = 1000  # installed update numbers in one report; the count stays the real one
$script:EventLogs = 'System', 'Application', 'Security'  # the logs whose events may be chosen
$script:MaxEventIds = 20  # event numbers of one log: a query of the event log takes about that many conditions
$script:MaxEventScan = 1000  # chosen events past MaxEvents one run reads only to count them as dropped
$script:MaxEventText = 1000  # characters of an event's text in a report
$script:HyperVNamespace = 'root\virtualization\v2'  # the Hyper-V provider; read only, on this server only
$script:ClusterNamespace = 'root\MSCluster'  # the failover cluster provider, where the server has one
$script:VmGuid = '^[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\z'  # the Name of a virtual machine

class PlexusAgentError : System.Exception {
    # The agent's own refusals. Their text is safe to log; other errors are logged by type only.
    PlexusAgentError([string]$message) : base($message) {}
}

class PlexusInvalidReport : PlexusAgentError {
    PlexusInvalidReport() : base('Plexus rejected the report (HTTP 422); the server may be older than this agent') {}
}

function New-PlexusError {
    param([Parameter(Mandatory)][string]$Message)
    return [PlexusAgentError]::new($Message)
}

function Get-PlexusProtocol {
    return $script:Protocol
}

function Write-PlexusLog {
    param([Parameter(Mandatory)][string]$Message)
    [Console]::Error.WriteLine('plexus-server-agent: ' + $Message)
}

function Get-PlexusErrorName {
    # The type of the innermost error: never its text, which can hold names from the server.
    param($ErrorRecord)
    $inner = $ErrorRecord.Exception
    while ($null -ne $inner.InnerException) { $inner = $inner.InnerException }
    return $inner.GetType().Name
}

function Write-PlexusFailure {
    param([Parameter(Mandatory)][string]$Reader, $ErrorRecord)
    Write-PlexusLog ('{0} read failed ({1})' -f $Reader, (Get-PlexusErrorName $ErrorRecord))
}

function Invoke-PlexusCim {
    param([Parameter(Mandatory)][string]$ClassName, [string]$Filter, [string[]]$Property, [string]$Namespace)
    $arguments = @{ ClassName = $ClassName; ErrorAction = 'Stop'; OperationTimeoutSec = 20 }
    if ($Namespace) { $arguments.Namespace = $Namespace }
    if ($Filter) { $arguments.Filter = $Filter }
    if ($Property) { $arguments.Property = $Property }
    return @(Get-CimInstance @arguments)
}

function ConvertTo-PlexusCounter {
    param($Value)
    if ($null -eq $Value) { throw (New-PlexusError 'a counter has no value') }
    return [decimal]$Value
}

function Get-PlexusCpuPercent {
    # "% Processor Time" from two raw samples: the counter is idle time in 100 ns units.
    $samples = @()
    foreach ($pass in 1, 2) {
        if ($pass -eq 2) { Start-Sleep -Seconds 1 }
        $rows = @(Invoke-PlexusCim -ClassName 'Win32_PerfRawData_PerfOS_Processor' -Filter "Name='_Total'")
        if ($rows.Count -ne 1) { throw (New-PlexusError 'processor counters not found') }
        $samples += $rows[0]
    }
    $elapsed = (ConvertTo-PlexusCounter $samples[1].Timestamp_Sys100NS) - (ConvertTo-PlexusCounter $samples[0].Timestamp_Sys100NS)
    $idle = (ConvertTo-PlexusCounter $samples[1].PercentProcessorTime) - (ConvertTo-PlexusCounter $samples[0].PercentProcessorTime)
    if ($elapsed -le 0 -or $idle -lt 0) { return $null }
    $busy = [math]::Min(1.0, [math]::Max(0.0, 1.0 - [double]($idle / $elapsed)))
    return [double][math]::Round(100 * $busy, 1)
}

function Get-PlexusOperatingSystem {
    $rows = @(Invoke-PlexusCim -ClassName 'Win32_OperatingSystem')
    if ($rows.Count -ne 1) { throw (New-PlexusError 'operating system not found') }
    return $rows[0]
}

function Get-PlexusMemoryPercent {
    param([Parameter(Mandatory)]$OperatingSystem)
    $total = ConvertTo-PlexusCounter $OperatingSystem.TotalVisibleMemorySize
    $free = ConvertTo-PlexusCounter $OperatingSystem.FreePhysicalMemory
    if ($total -le 0 -or $free -lt 0 -or $free -gt $total) { return $null }
    return [double][math]::Round(100 * ($total - $free) / $total, 1)
}

function Get-PlexusUptimeSeconds {
    param([Parameter(Mandatory)]$OperatingSystem)
    $boot, $now = $OperatingSystem.LastBootUpTime, $OperatingSystem.LocalDateTime
    if ($boot -isnot [datetime] -or $now -isnot [datetime]) { throw (New-PlexusError 'boot time not found') }
    $seconds = [math]::Floor(($now.ToUniversalTime() - $boot.ToUniversalTime()).TotalSeconds)
    if ($seconds -lt 0) { return $null }
    return [long]$seconds
}

function Get-PlexusRelease {
    # From the build number: the product name is localised. An unknown build is its own number.
    param([Parameter(Mandatory)]$OperatingSystem)
    $build = [string]$OperatingSystem.BuildNumber
    if ($script:Releases.ContainsKey($build)) { return $script:Releases[$build] }
    if ($build -notmatch '^\d{1,10}\z') { throw (New-PlexusError 'build number not found') }
    return $build
}

function Get-PlexusVolumePercents {
    # Local disks only. Absent, locked or empty volumes stay null: never 0%.
    param([string[]]$Volumes = @())
    $result = [ordered]@{}
    foreach ($name in $Volumes) { $result[$name] = $null }
    if ($result.Count -eq 0) { return $result }
    try {
        $rows = @(Invoke-PlexusCim -ClassName 'Win32_Volume' -Filter 'DriveType=3')
    } catch {
        Write-PlexusFailure 'volumes' $_
        return $result
    }
    foreach ($name in $Volumes) {
        try {
            $wanted = $name.TrimEnd('\')
            $found = @($rows | Where-Object { ([string]$_.Name).TrimEnd('\') -ieq $wanted })
            if ($found.Count -ne 1 -or $null -eq $found[0].Capacity -or $null -eq $found[0].FreeSpace) { continue }
            $capacity, $free = [decimal]$found[0].Capacity, [decimal]$found[0].FreeSpace
            if ($capacity -le 0 -or $free -lt 0 -or $free -gt $capacity) { continue }
            $result[$name] = [double][math]::Round(100 * ($capacity - $free) / $capacity, 1)
        } catch {
            Write-PlexusFailure 'volume' $_
        }
    }
    return $result
}

function ConvertTo-PlexusServiceState {
    param([string]$State)
    switch ($State) {
        'Running' { return 'active' }
        'Stopped' { return 'inactive' }
        { $_ -in 'Start Pending', 'Stop Pending', 'Continue Pending', 'Pause Pending', 'Paused' } {
            return $State.ToLowerInvariant().Replace(' ', '-')
        }
    }
    return 'unknown'
}

function Get-PlexusServiceKeyNames {
    # Every installed service has a key here, whether or not this account may query it.
    $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\CurrentControlSet\Services')
    if ($null -eq $key) { throw (New-PlexusError 'service list not found') }
    try { return @($key.GetSubKeyNames()) } finally { $key.Dispose() }
}

function Get-PlexusServiceStates {
    # "missing" raises an alert, so it is sent only when the service has no key either.
    param([string[]]$Services = @())
    $result = [ordered]@{}
    $wanted = @()
    foreach ($name in $Services) {
        $result[$name] = 'unknown'
        if ($name -match $script:ServiceName) { $wanted += $name }  # the name goes into a query
    }
    if ($wanted.Count -eq 0) { return $result }
    try {
        $filter = ($wanted | ForEach-Object { "Name='$_'" }) -join ' OR '
        $rows = @(Invoke-PlexusCim -ClassName 'Win32_Service' -Filter $filter -Property 'Name', 'State')
    } catch {
        Write-PlexusFailure 'services' $_
        return $result
    }
    $installed = $null
    foreach ($name in $wanted) {
        try {
            $found = @($rows | Where-Object { [string]$_.Name -ieq $name })
            if ($found.Count -eq 1) {
                $result[$name] = ConvertTo-PlexusServiceState ([string]$found[0].State)
            } elseif ($found.Count -eq 0) {
                if ($null -eq $installed) { $installed = @(Get-PlexusServiceKeyNames) }
                if ($installed -inotcontains $name) { $result[$name] = 'missing' }
            }
        } catch {
            Write-PlexusFailure 'service' $_
        }
    }
    return $result
}

function ConvertTo-PlexusStorageHealth {
    param($Health, $Operational, [string]$ClassName)
    # MSFT_* HealthStatus and OperationalStatus are different enumerations.
    # A predictive failure, failed medium, hardware error or loss of redundancy
    # can be a secondary status even when the first operational status is OK.
    # Compare as strings so null never casts to Healthy (0).
    # Standard CIM codes, the same for every class: 3 Degraded,
    # 5 Predictive Failure, 6 Error, 7 Non-Recoverable Error.
    $failedCodes = @(5, 6, 7)
    $degradedCodes = @(3)
    # Codes from 0x8000 up are numbered per class (Microsoft's Storage
    # provider reference and the Values of storagewmi.mof), so each is read
    # only for its own class.
    switch ($ClassName) {
        'MSFT_PhysicalDisk' {
            $failedCodes += 53252  # 0xD004 Failed Media
            $failedCodes += 53272  # 0xD018 Device Hardware Error
        }
        'MSFT_StoragePool' {
            $failedCodes += 32768    # 0x8000 Majority Disks Unhealthy
            $degradedCodes += 32769  # 0x8001 Minority Disks Unhealthy
            $failedCodes += 53249    # 0xD001 Incomplete: too few disks present for the pool to work
        }
        'MSFT_VirtualDisk' {
            $degradedCodes += 53251  # 0xD003 Incomplete: too little redundancy left to repair its data
            $failedCodes += 53284    # 0xD024 No Redundancy
        }
    }
    $state = switch ([string]$Health) {
        '0' { 'healthy' }
        '1' { 'degraded' }
        '2' { return 'failed' }
        default { 'unknown' }
    }
    foreach ($code in $Operational) {
        if ($code -in $failedCodes) { return 'failed' }
        if ($code -in $degradedCodes) { $state = 'degraded' }
        # Lost communication, maintenance etc. are not proof of good health.
        if ($code -ne 2 -and $state -eq 'healthy') { $state = 'unknown' }
    }
    return $state
}

function Get-PlexusStorageItem {
    param($Row, [string]$ClassName)
    $item = [ordered]@{ name = 'Unnamed'; health = 'unknown' }
    try {
        # Use the underlying CIM numbers even if the Storage module has
        # overlaid display strings on the PowerShell properties.
        $fields = $Row.PSObject.Properties
        if ($Row -is [Microsoft.Management.Infrastructure.CimInstance]) {
            $fields = $Row.psBase.CimInstanceProperties
        }
        $name = ''
        if ($fields['FriendlyName']) { $name = ([string]$fields['FriendlyName'].Value).Trim() }
        if ($ClassName -eq 'MSFT_PhysicalDisk' -and $fields['DeviceId'] -and
            [string]$fields['DeviceId'].Value -match '^\d+$') {
            $name = ("Disk $($fields['DeviceId'].Value) $name").Trim()
        }
        if ($name) { $item.name = $name.Substring(0, [math]::Min(200, $name.Length)) }
        $health, $operational = $null, $null
        if ($fields['HealthStatus']) { $health = $fields['HealthStatus'].Value }
        if ($fields['OperationalStatus']) { $operational = $fields['OperationalStatus'].Value }
        $item.health = ConvertTo-PlexusStorageHealth $health $operational $ClassName
        if ($ClassName -eq 'MSFT_StoragePool' -and $fields['IsReadOnly'] -and $fields['IsReadOnly'].Value -is [bool]) {
            $item.read_only = $fields['IsReadOnly'].Value
        }
    } catch {
        # A property unavailable on this disk must not hide the other disks.
        Write-PlexusFailure $ClassName $_
    }
    return $item
}

function Get-PlexusStorageCheck {
    param([string]$ClassName, [int]$Limit)
    $properties = @('FriendlyName', 'HealthStatus', 'OperationalStatus')
    $filter = ''
    if ($ClassName -eq 'MSFT_PhysicalDisk') { $properties += 'DeviceId' }
    if ($ClassName -eq 'MSFT_StoragePool') {
        $filter = 'IsPrimordial = FALSE'  # exclude the system's set of unallocated disks
        $properties += 'IsReadOnly'
    }
    try {
        $rows = @(Invoke-PlexusCim -Namespace 'root\Microsoft\Windows\Storage' -ClassName $ClassName -Property $properties -Filter $filter)
        $items = @(foreach ($row in $rows) { Get-PlexusStorageItem $row $ClassName })
        # Don't let healthy disks crowd a failure out of the bounded report.
        $rank = @{ failed = 0; degraded = 1; unknown = 2; healthy = 3 }
        $check = [ordered]@{
            status = 'ok'
            total  = $rows.Count
            items  = @($items | Sort-Object { $rank[$_.health] }, { $_.name } | Select-Object -First $Limit)
        }
        if ($rows.Count -gt $Limit) {
            # Count the full read, including devices omitted from the detail list.
            $check.healthy_count = $items.Where({ $_.health -eq 'healthy' }).Count
        }
        return $check
    } catch {
        Write-PlexusFailure $ClassName $_
        return [ordered]@{ status = 'error' }
    }
}

function New-PlexusHealthReport {
    param([Parameter(Mandatory)]$Settings)
    $release, $kernel, $cpu, $memory, $uptime = 'unknown', 'unknown', $null, $null, $null
    $os = $null
    try { $os = Get-PlexusOperatingSystem } catch { Write-PlexusFailure 'operating system' $_ }
    if ($null -ne $os) {
        try { $release = Get-PlexusRelease $os } catch { Write-PlexusFailure 'release' $_ }
        $version = Get-PlexusKernelVersion $os
        if ($version) { $kernel = $version }
        try { $memory = Get-PlexusMemoryPercent $os } catch { Write-PlexusFailure 'memory' $_ }
        try { $uptime = Get-PlexusUptimeSeconds $os } catch { Write-PlexusFailure 'uptime' $_ }
    }
    try { $cpu = Get-PlexusCpuPercent } catch { Write-PlexusFailure 'cpu' $_ }
    $unavailable = { [ordered]@{ status = 'unavailable' } }
    return [ordered]@{
        schema_version = 1
        kind           = 'health'
        distro         = 'windows'
        release        = $release.Substring(0, [math]::Min(200, $release.Length))
        kernel         = $kernel
        cpu_percent    = $cpu
        memory_percent = $memory
        uptime_seconds = $uptime
        mounts         = Get-PlexusVolumePercents -Volumes $Settings.volumes
        services       = Get-PlexusServiceStates -Services $Settings.services
        # Containers on Windows are not read: unavailable neither raises nor clears an alert.
        docker         = & $unavailable
        storage        = [ordered]@{
            md = & $unavailable
            zfs = & $unavailable
            windows = [ordered]@{
                physical_disks = Get-PlexusStorageCheck 'MSFT_PhysicalDisk' $script:Protocol.MaxDisks
                pools          = Get-PlexusStorageCheck 'MSFT_StoragePool' $script:Protocol.MaxArrays
                virtual_disks  = Get-PlexusStorageCheck 'MSFT_VirtualDisk' $script:Protocol.MaxArrays
            }
        }
    }
}

function Get-PlexusField {
    # A property of a CIM or cmdlet row, or null: strict mode throws on a missing one.
    param($Row, [Parameter(Mandatory)][string]$Name)
    if ($null -eq $Row) { return $null }
    $field = $Row.PSObject.Properties[$Name]
    if ($null -eq $field) { return $null }
    return $field.Value
}

function Get-PlexusNow {
    return [DateTime]::UtcNow
}

function Get-PlexusPendingUpdates {
    # The Windows Update Agent's own search. Offline, it reads what the server
    # already knows and contacts nothing; online, it asks the server's configured
    # update source. One row for each update that is offered and not installed.
    param([switch]$Online)
    $session = New-Object -ComObject 'Microsoft.Update.Session'
    $searcher = $session.CreateUpdateSearcher()
    $searcher.Online = [bool]$Online
    $found = $searcher.Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
    # OperationResultCode: 2 succeeded. Anything else is not a full list.
    if ([int]$found.ResultCode -ne 2) { throw (New-PlexusError 'the update search did not complete') }
    $rows = New-Object 'System.Collections.Generic.List[object]'
    foreach ($update in $found.Updates) {
        $articles = @(foreach ($id in $update.KBArticleIDs) { [string]$id })
        $rows.Add([pscustomobject]@{ Title = [string]$update.Title; Articles = $articles })
    }
    return $rows.ToArray()  # callers wrap it in @(): one update or none must stay a list
}

function Get-PlexusAutomaticUpdates {
    return New-Object -ComObject 'Microsoft.Update.AutoUpdate'
}

function Get-PlexusUnattendedCheck {
    # WUA AutomaticUpdatesNotificationLevel: only scheduled installation (4)
    # installs automatically. Do not coerce a missing or invalid level to 0.
    try {
        $automatic = Get-PlexusAutomaticUpdates
        $level = $automatic.Settings.NotificationLevel
        if ($level -isnot [int] -or $level -notin 0, 1, 2, 3, 4) {
            throw (New-PlexusError 'unknown automatic update setting')
        }
        return [ordered]@{ status = 'ok'; configured = ($level -eq 4) }
    } catch {
        Write-PlexusFailure 'automatic updates' $_
        return [ordered]@{ status = 'error' }
    }
}

function Get-PlexusLastUpdateSearch {
    # When Windows last completed a search for updates (UTC), or null when it never has.
    $automatic = Get-PlexusAutomaticUpdates
    $found = $automatic.Results.LastSearchSuccessDate
    if ($found -isnot [datetime] -or $found.Year -lt 2000) { return $null }
    return [datetime]::SpecifyKind($found, [DateTimeKind]::Utc)
}

function Get-PlexusRestartRequired {
    # True when an installed update waits for a restart. Other reasons for a restart are not seen.
    $system = New-Object -ComObject 'Microsoft.Update.SystemInfo'
    $required = $system.RebootRequired
    if ($required -isnot [bool]) { throw (New-PlexusError 'restart state not found') }
    return $required
}

function Get-PlexusUpdateCheck {
    # error: the search failed. unavailable: the Windows Update service is disabled.
    # The count is sent only from a search no older than UpdateSearchDays: a list
    # from an old search is not proof that nothing is pending.
    param($Settings)
    try {
        $service = @(Invoke-PlexusCim -ClassName 'Win32_Service' -Filter "Name='wuauserv'" -Property 'Name', 'StartMode')
        if ($service.Count -eq 1 -and [string]$service[0].StartMode -eq 'Disabled') {
            return [ordered]@{ status = 'unavailable' }
        }
    } catch {
        Write-PlexusFailure 'update service' $_  # the search below decides
    }
    $online = [string](Get-PlexusField $Settings 'update_search') -eq 'online'
    try {
        $rows = @(Get-PlexusPendingUpdates -Online:$online)
    } catch {
        Write-PlexusFailure 'updates' $_
        return [ordered]@{ status = 'error' }
    }
    $check = [ordered]@{ status = 'ok' }
    $now = Get-PlexusNow
    $searched = $null
    if ($online) {
        $searched = $now
    } else {
        try { $searched = Get-PlexusLastUpdateSearch } catch { Write-PlexusFailure 'last update search' $_ }
    }
    if ($searched -is [datetime] -and $searched -le $now.AddDays(1)) {
        if ($searched -ge $now.AddDays(-$script:UpdateSearchDays)) {
            $check.total = [int]$rows.Count
            $check.packages = @(foreach ($row in ($rows | Select-Object -First $script:MaxUpdates)) {
                $title = ([string]$row.Title).Trim()
                if (-not $title) { $title = 'Update' }
                $title = $title.Substring(0, [math]::Min(200, $title.Length))
                $name = $title
                $articles = @($row.Articles | Where-Object { [string]$_ -match '^\d{1,12}\z' })
                if ($articles.Count) { $name = 'KB' + [string]$articles[0] }
                [ordered]@{ name = $name; candidate = $title }
            })
        }
        $check.indexes_refreshed_at = $searched.ToString('yyyy-MM-ddTHH:mm:ssZ', [System.Globalization.CultureInfo]::InvariantCulture)
    }
    try {
        $required = Get-PlexusRestartRequired
        if ($required -is [bool]) { $check.reboot_required = $required }
    } catch {
        Write-PlexusFailure 'restart' $_
    }
    return $check
}

function Get-PlexusFirewallProfileRows {
    # The policy in force: Group Policy and local settings together.
    return @(Get-NetFirewallProfile -PolicyStore ActiveStore -ErrorAction Stop)
}

function Get-PlexusConnectedCategories {
    # The category of every connected network: 0 public, 1 private, 2 domain.
    $rows = @(Invoke-PlexusCim -Namespace 'root\StandardCimv2' -ClassName 'MSFT_NetConnectionProfile' -Property 'NetworkCategory')
    return @(foreach ($row in $rows) { [int]$row.NetworkCategory })
}

function ConvertTo-PlexusFirewallValue {
    # Enabled is True (1) or False (0); DefaultInboundAction is Allow (2) or Block (4).
    # NotConfigured or anything else is unknown, never a guess.
    param($Value, [Parameter(Mandatory)][ValidateSet('enabled', 'inbound')][string]$Kind)
    $text = [string]$Value
    if ($Kind -eq 'enabled') {
        if ($text -in 'True', '1') { return $true }
        if ($text -in 'False', '0') { return $false }
        return $null
    }
    if ($text -in 'Allow', '2') { return 'allow' }
    if ($text -in 'Block', '4') { return 'block' }
    return $null
}

function Get-PlexusFirewallCheck {
    # Each profile's state and default inbound action. Plexus, not the agent, judges them.
    try {
        $rows = @(Get-PlexusFirewallProfileRows)
        if ($rows.Count -eq 0) { throw (New-PlexusError 'no firewall profile found') }
    } catch {
        Write-PlexusFailure 'firewall' $_
        return [ordered]@{ status = 'error' }
    }
    $connected = $null
    try { $connected = @(Get-PlexusConnectedCategories) } catch { Write-PlexusFailure 'networks' $_ }
    $category = @{ domain = 2; private = 1; public = 0 }
    $profiles = foreach ($name in 'domain', 'private', 'public') {
        $item = [ordered]@{ name = $name; enabled = $null; inbound = $null; connected = $null }
        try {
            $found = @($rows | Where-Object { [string](Get-PlexusField $_ 'Name') -ieq $name })
            if ($found.Count -eq 1) {
                $item.enabled = ConvertTo-PlexusFirewallValue (Get-PlexusField $found[0] 'Enabled') 'enabled'
                $item.inbound = ConvertTo-PlexusFirewallValue (Get-PlexusField $found[0] 'DefaultInboundAction') 'inbound'
            }
        } catch {
            Write-PlexusFailure 'firewall profile' $_
        }
        if ($null -ne $connected) { $item.connected = [bool]($connected -contains $category[$name]) }
        $item
    }
    return [ordered]@{ status = 'ok'; backend = 'windows'; profiles = @($profiles) }
}

function Test-PlexusCimAbsent {
    # True when the error says the class or its namespace does not exist on this
    # server. Access denied and every other failure are not proof of absence.
    param($ErrorRecord)
    $inner = $ErrorRecord.Exception
    while ($null -ne $inner) {
        if ($inner -is [Microsoft.Management.Infrastructure.CimException] -and
            [string]$inner.NativeErrorCode -in 'InvalidNamespace', 'InvalidClass') { return $true }
        $inner = $inner.InnerException
    }
    return $false
}

function Get-PlexusDefenderCheck {
    # unavailable: Microsoft Defender is not installed. error: it could not be read.
    try {
        $rows = @(Invoke-PlexusCim -Namespace 'root\Microsoft\Windows\Defender' -ClassName 'MSFT_MpComputerStatus')
    } catch {
        if (Test-PlexusCimAbsent $_) { return [ordered]@{ status = 'unavailable' } }
        Write-PlexusFailure 'defender' $_
        return [ordered]@{ status = 'error' }
    }
    if ($rows.Count -ne 1) {
        Write-PlexusLog 'defender read failed (no status)'
        return [ordered]@{ status = 'error' }
    }
    $check = [ordered]@{ status = 'ok'; mode = $null; antivirus_enabled = $null; realtime_enabled = $null; signature_age_days = $null }
    try {
        switch ([string](Get-PlexusField $rows[0] 'AMRunningMode')) {
            'Normal' { $check.mode = 'active' }
            'Not running' { $check.mode = 'off' }
            { $_ -in 'Passive Mode', 'SxS Passive Mode', 'EDR Block Mode' } { $check.mode = 'passive' }
        }
        $antivirus = Get-PlexusField $rows[0] 'AntivirusEnabled'
        if ($antivirus -is [bool]) { $check.antivirus_enabled = $antivirus }
        $realtime = Get-PlexusField $rows[0] 'RealTimeProtectionEnabled'
        if ($realtime -is [bool]) { $check.realtime_enabled = $realtime }
        # 4294967295 stands for "no definitions": out of range, so unknown.
        $age = Get-PlexusField $rows[0] 'AntivirusSignatureAge'
        if ($null -ne $age -and [decimal]$age -ge 0 -and [decimal]$age -le 100000) { $check.signature_age_days = [int]$age }
    } catch {
        Write-PlexusFailure 'defender status' $_
    }
    return $check
}

function Get-PlexusUpdateRevision {
    # The update revision of the running build: the last number winver shows
    # (20348.2227), which every cumulative update raises.
    # Win32_OperatingSystem.Version does not carry it.
    $key = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    return (Get-ItemProperty -LiteralPath $key -Name 'UBR' -ErrorAction Stop).UBR
}

function Get-PlexusKernelVersion {
    param($OperatingSystem)
    try { $version = [string]$OperatingSystem.Version } catch { Write-PlexusFailure 'version' $_; return $null }
    if (-not $version) { return $null }
    # Keep the base build when the revision cannot be read or validated.
    if ($version -cmatch '^[0-9]+\.[0-9]+\.[0-9]+\z') {
        try {
            $revision = [string](Get-PlexusUpdateRevision)
            if ($revision -cmatch '^[0-9]{1,6}\z') { $version = $version + '.' + $revision }
        } catch { Write-PlexusFailure 'update revision' $_ }
    }
    return $version.Substring(0, [math]::Min(200, $version.Length))
}

function Get-PlexusInstalledUpdateIds {
    # The updates Windows lists as installed, each by its article number (KB5099000).
    return @(Invoke-PlexusCim -ClassName 'Win32_QuickFixEngineering' -Property 'HotFixID' |
            ForEach-Object { [string](Get-PlexusField $_ 'HotFixID') })
}

function Get-PlexusInstalledUpdates {
    # What Plexus judges for known vulnerabilities, with the exact build. A
    # server with no update installed sends an empty list. error: the list could
    # not be read, so Plexus does not judge the server.
    try {
        $ids = @(Get-PlexusInstalledUpdateIds)
    } catch {
        Write-PlexusFailure 'installed updates' $_
        return [ordered]@{ status = 'error' }
    }
    $names = @($ids | ForEach-Object { ([string]$_).Trim().ToUpperInvariant() } |
            Where-Object { $_ -cmatch '^KB[0-9]{4,9}\z' } | Sort-Object -Unique)
    $rows = New-Object 'System.Collections.Generic.List[object]'
    foreach ($name in ($names | Select-Object -First $script:MaxInstalledUpdates)) { $rows.Add([string[]]@($name)) }
    return [ordered]@{ status = 'ok'; manager = 'windows'; total = [int]$names.Count; rows = $rows.ToArray() }
}

function New-PlexusPostureReport {
    # The exact build, installed and pending updates, restart flag, automatic
    # installation setting, firewall profiles and Microsoft Defender.
    param($Settings)
    $report = [ordered]@{ schema_version = 1; kind = 'posture'; distro = 'windows'; source = 'windows' }
    try {
        $os = Get-PlexusOperatingSystem
        try { $report.release = Get-PlexusRelease $os } catch { Write-PlexusFailure 'release' $_ }
        $version = Get-PlexusKernelVersion $os
        if ($version) { $report.kernel = $version }
    } catch {
        Write-PlexusFailure 'operating system' $_
    }
    $report.updates = Get-PlexusUpdateCheck -Settings $Settings
    $report.unattended = Get-PlexusUnattendedCheck
    $report.packages = Get-PlexusInstalledUpdates
    $report.firewall = Get-PlexusFirewallCheck
    $report.defender = Get-PlexusDefenderCheck
    return $report
}

function Get-PlexusEventChoice {
    # The events an administrator chose, per log. Without "events" none is read or sent.
    param([Parameter(Mandatory)]$Config)
    $setting = $Config.PSObject.Properties['events']
    if ($null -eq $setting) { return , @() }
    $entries = $setting.Value
    if ($entries -isnot [array] -or $entries.Count -gt $script:EventLogs.Count) {
        throw (New-PlexusError 'config.json: "events" must be a list with one entry for a log')
    }
    $seen = New-Object 'System.Collections.Generic.HashSet[string]'
    $chosen = New-Object 'System.Collections.Generic.List[object]'
    foreach ($entry in $entries) {
        $log = Get-PlexusField $entry 'log'
        $name = $null
        if ($log -is [string]) { $name = $script:EventLogs | Where-Object { $_ -eq $log } }
        if ($null -eq $name -or -not $seen.Add([string]$name)) {
            throw (New-PlexusError 'config.json: "events" names each of System, Application and Security at most once, and no other log')
        }
        # Read in place: a function's return would turn a list of one number into that number.
        $ids = $null
        if ($null -ne $entry) {
            $field = $entry.PSObject.Properties['ids']
            if ($null -ne $field) { $ids = $field.Value }
        }
        if ($ids -isnot [array] -or $ids.Count -lt 1 -or $ids.Count -gt $script:MaxEventIds) {
            throw (New-PlexusError ('config.json: "ids" must be a list of 1 to {0} event numbers' -f $script:MaxEventIds))
        }
        $numbers = New-Object 'System.Collections.Generic.SortedSet[int]'
        foreach ($id in $ids) {
            if (($id -isnot [int] -and $id -isnot [long]) -or $id -lt 0 -or $id -gt 65535) {
                throw (New-PlexusError 'config.json: "ids" holds a value that is not an event number')
            }
            $null = $numbers.Add([int]$id)
        }
        $chosen.Add([pscustomobject]@{ log = [string]$name; ids = [int[]]@($numbers) })
    }
    return , $chosen.ToArray()
}

function Get-PlexusEventNewest {
    # The record number of the newest event of a log; 0 when the log is empty.
    param([Parameter(Mandatory)][string]$Log)
    $newest = @()
    try {
        $newest = @(Get-WinEvent -LogName $Log -MaxEvents 1 -ErrorAction Stop)
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw }
    }
    if (-not $newest.Count) { return [long]0 }
    return [long]$newest[0].RecordId
}

function Get-PlexusEventRows {
    # The chosen events of a log after one record and up to another, oldest first.
    param(
        [Parameter(Mandatory)][string]$Log, [Parameter(Mandatory)][int[]]$Ids,
        [Parameter(Mandatory)][long]$After, [Parameter(Mandatory)][long]$Through, [Parameter(Mandatory)][int]$Limit
    )
    if ($Through -le $After) { return @() }
    $wanted = ($Ids | ForEach-Object { 'EventID={0}' -f $_ }) -join ' or '
    $filter = '*[System[({0}) and EventRecordID > {1} and EventRecordID <= {2}]]' -f $wanted, $After, $Through
    try {
        return @(Get-WinEvent -LogName $Log -FilterXPath $filter -Oldest -MaxEvents $Limit -ErrorAction Stop)
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw }
        return @()
    }
}

function ConvertTo-PlexusEventLevel {
    # The Security log marks its events with a keyword, not a level.
    param($Level, $Keywords)
    $bits = [long]0
    if ($null -ne $Keywords) { $bits = [long]$Keywords }
    if ($bits -band 0x10000000000000) { return 'audit_failure' }
    if ($bits -band 0x20000000000000) { return 'audit_success' }
    $number = 0
    if ($null -ne $Level) { $number = [int]$Level }
    switch ($number) {
        1 { return 'critical' }
        2 { return 'error' }
        3 { return 'warning' }
        5 { return 'verbose' }
    }
    return 'information'
}

function ConvertTo-PlexusEventText {
    # One line, cut to what a report may carry.
    param($Value, [Parameter(Mandatory)][int]$Limit)
    $text = (([string]$Value) -replace '[\x00-\x1f\x7f]+', ' ').Trim()
    if ($text.Length -gt $Limit) { $text = $text.Substring(0, $Limit).TrimEnd() }
    return $text
}

function ConvertTo-PlexusEvent {
    param([Parameter(Mandatory)]$Row)
    $provider = ConvertTo-PlexusEventText (Get-PlexusField $Row 'ProviderName') 200
    if (-not $provider) { $provider = 'unknown' }
    $time = ([datetime](Get-PlexusField $Row 'TimeCreated')).ToUniversalTime()
    return [ordered]@{
        record   = [long](Get-PlexusField $Row 'RecordId')
        id       = [int](Get-PlexusField $Row 'Id')
        level    = ConvertTo-PlexusEventLevel (Get-PlexusField $Row 'Level') (Get-PlexusField $Row 'Keywords')
        provider = $provider
        time     = $time.ToString('yyyy-MM-ddTHH:mm:ss.ffffff', [System.Globalization.CultureInfo]::InvariantCulture) + 'Z'
        # No text when the provider's message file is missing: the event number still tells what happened.
        message  = ConvertTo-PlexusEventText (Get-PlexusField $Row 'Message') $script:MaxEventText
    }
}

function Get-PlexusEventStatePath {
    param([Parameter(Mandatory)][string]$ConfigDirectory)
    return Join-Path (Join-Path $ConfigDirectory 'state') 'events.json'
}

function Read-PlexusEventState {
    # Per log: sent, the record the last accepted report read to, and through,
    # the record a report read to that Plexus has not accepted yet. No file:
    # no log was read before.
    param([Parameter(Mandatory)][string]$Path)
    $state = @{}
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $state }
    try {
        $stored = ConvertFrom-Json -InputObject ([System.IO.File]::ReadAllText($Path))
        foreach ($log in $script:EventLogs) {
            $entry = Get-PlexusField $stored $log
            $sent = Get-PlexusField $entry 'sent'
            if (($sent -isnot [int] -and $sent -isnot [long]) -or $sent -lt 0) { continue }
            $mark = @{ sent = [long]$sent }
            $through = Get-PlexusField $entry 'through'
            if (($through -is [int] -or $through -is [long]) -and $through -ge $sent) { $mark.through = [long]$through }
            $state[$log] = $mark
        }
    } catch {
        # An unreadable file is no bookmark: reading starts again at the newest event.
        Write-PlexusFailure 'event bookmark' $_
        return @{}
    }
    return $state
}

function Write-PlexusEventState {
    # Written whole under another name, then swapped in: a stop partway leaves the bookmarks as they were.
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][hashtable]$State)
    $pending = $Path + '.new'
    [System.IO.File]::WriteAllText($pending, (ConvertTo-Json -InputObject $State -Depth 3 -Compress))
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        [System.IO.File]::Replace($pending, $Path, [NullString]::Value)
    } else {
        [System.IO.File]::Move($pending, $Path)
    }
}

function Get-PlexusEventCheck {
    # The chosen events of each log since its bookmark, oldest first, and the
    # bookmarks to keep until Plexus answers. At most MaxEvents of a log are
    # sent; the rest of what this run read is counted as dropped and not sent
    # later. A log chosen for the first time starts at its newest event. A log
    # that could not be read is an error and keeps its bookmark.
    param([Parameter(Mandatory)][object[]]$Chosen, [Parameter(Mandatory)][hashtable]$State)
    $limit = [int]$script:Protocol.MaxEvents
    $read = $limit + $script:MaxEventScan
    $logs = New-Object 'System.Collections.Generic.List[object]'
    $pending = @{}
    foreach ($choice in $Chosen) {
        $log = [string]$choice.log
        $mark = $State[$log]
        try {
            $newest = Get-PlexusEventNewest -Log $log
            if ($null -eq $mark) {
                $pending[$log] = @{ sent = $newest }
                $logs.Add([ordered]@{ log = $log; status = 'ok'; last = $newest; dropped = 0; items = @() })
                continue
            }
            $after = [long]$mark.sent
            $through = $newest
            # A batch Plexus has not accepted is built again from the same records, so
            # Plexus can tell it from a new one and nothing in it is counted twice.
            if ($mark.ContainsKey('through')) { $through = [long]$mark.through }
            if ($newest -lt $after -or $newest -lt $through) {
                # The log was cleared and numbers its records again.
                $after = [long]0
                $through = $newest
            }
            $rows = @(Get-PlexusEventRows -Log $log -Ids $choice.ids -After $after -Through $through -Limit $read)
            $last = $through
            # More than one run reads: the next run goes on after the last record read.
            if ($rows.Count -ge $read) { $last = [long](Get-PlexusField $rows[-1] 'RecordId') }
            $items = New-Object 'System.Collections.Generic.List[object]'
            foreach ($row in $rows) {
                if ($items.Count -ge $limit) { break }
                $items.Add((ConvertTo-PlexusEvent $row))
            }
            $pending[$log] = @{ sent = $after; through = $last }
            $logs.Add([ordered]@{
                log = $log; status = 'ok'; last = $last
                dropped = [math]::Max(0, $rows.Count - $limit); items = $items.ToArray()
            })
        } catch {
            Write-PlexusFailure ($log + ' event log') $_
            if ($null -ne $mark) { $pending[$log] = $mark }
            $logs.Add([ordered]@{ log = $log; status = 'error' })
        }
    }
    return @{ check = [ordered]@{ logs = $logs.ToArray() }; pending = $pending }
}

function Get-PlexusEventReport {
    # The events part of a health report. The bookmarks are kept before the
    # report is sent: where that is not possible nothing is read, so no event
    # can be sent and then sent again as new.
    param([Parameter(Mandatory)][object[]]$Chosen, [Parameter(Mandatory)][string]$ConfigDirectory, [switch]$PrintOnly)
    $path = Get-PlexusEventStatePath $ConfigDirectory
    try {
        if (-not (Test-Path -LiteralPath (Split-Path $path) -PathType Container)) {
            throw (New-PlexusError 'the state folder is missing; install this version of the agent again')
        }
        $read = Get-PlexusEventCheck -Chosen $Chosen -State (Read-PlexusEventState -Path $path)
        if (-not $PrintOnly) { Write-PlexusEventState -Path $path -State $read.pending }
        return $read
    } catch {
        if ($_.Exception -is [PlexusAgentError]) {
            Write-PlexusLog ('events were not read: ' + $_.Exception.Message)
        } else {
            Write-PlexusFailure 'event bookmark' $_
        }
        $logs = New-Object 'System.Collections.Generic.List[object]'
        foreach ($choice in $Chosen) { $logs.Add([ordered]@{ log = [string]$choice.log; status = 'error' }) }
        return @{ check = [ordered]@{ logs = $logs.ToArray() }; pending = $null }
    }
}

function Complete-PlexusEventState {
    # Plexus accepted the report: each log's bookmark moves to the record the report read to.
    param([Parameter(Mandatory)][string]$ConfigDirectory, $Pending)
    if ($null -eq $Pending) { return }
    $state = @{}
    foreach ($log in @($Pending.Keys)) {
        $mark = $Pending[$log]
        $sent = [long]$mark.sent
        if ($mark.ContainsKey('through')) { $sent = [long]$mark.through }
        $state[$log] = @{ sent = $sent }
    }
    try {
        Write-PlexusEventState -Path (Get-PlexusEventStatePath $ConfigDirectory) -State $state
    } catch {
        # The next run sends the same events again and Plexus stores none of them twice.
        Write-PlexusFailure 'event bookmark' $_
    }
}

function Get-PlexusCimKey {
    # The InstanceID a CIM reference names. Joins use it whole: it is never split or parsed.
    param($Reference)
    $value = Get-PlexusField $Reference 'InstanceID'
    if ($value -isnot [string] -or -not $value) { return $null }
    return $value
}

function Get-PlexusCimParents {
    # Part InstanceID -> group InstanceID of one association class of the
    # Hyper-V provider. A part two groups claim maps to null: it joins nothing.
    param([Parameter(Mandatory)][string]$ClassName)
    $parents = @{}
    foreach ($row in (Invoke-PlexusCim -Namespace $script:HyperVNamespace -ClassName $ClassName)) {
        $group = Get-PlexusCimKey (Get-PlexusField $row 'GroupComponent')
        $part = Get-PlexusCimKey (Get-PlexusField $row 'PartComponent')
        if ($null -eq $group -or $null -eq $part) { continue }
        if (-not $parents.ContainsKey($part)) { $parents[$part] = $group }
        elseif ($parents[$part] -ne $group) { $parents[$part] = $null }
    }
    return $parents
}

function Group-PlexusCimParts {
    # Group InstanceID -> the rows of one class that are its parts. "orphans"
    # counts the rows that join no group.
    param($Rows, [hashtable]$Parents)
    $groups = @{}
    $orphans = 0
    foreach ($row in $Rows) {
        $key = Get-PlexusCimKey $row
        $group = $null
        if ($null -ne $key -and $Parents.ContainsKey($key)) { $group = $Parents[$key] }
        if ($null -eq $group) { $orphans++; continue }
        if (-not $groups.ContainsKey($group)) { $groups[$group] = New-Object 'System.Collections.Generic.List[object]' }
        $groups[$group].Add($row)
    }
    return [pscustomobject]@{ groups = $groups; orphans = $orphans }
}

function ConvertTo-PlexusWhole {
    # A whole number from 0 to the limit as a long, or null.
    param($Value, [decimal]$Limit = 4611686018427387904)
    if ($null -eq $Value -or $Value -is [bool] -or $Value -is [string]) { return $null }
    try { $number = [decimal]$Value } catch { return $null }
    if ($number -lt 0 -or $number -gt $Limit -or $number -ne [math]::Truncate($number)) { return $null }
    return [long]$number
}

function ConvertTo-PlexusLabel {
    param($Value)
    $text = ([string]$Value).Trim()
    return $text.Substring(0, [math]::Min(200, $text.Length))
}

function ConvertTo-PlexusHealth {
    # A HealthState of the Hyper-V provider: 5 is healthy, 10 and 15 degraded,
    # 20 to 30 a failure. Anything else, a missing value too, is unknown.
    param($HealthState)
    switch ([string]$HealthState) {
        '5' { return 'ok' }
        '10' { return 'degraded' }
        '15' { return 'degraded' }
        '20' { return 'failed' }
        '25' { return 'failed' }
        '30' { return 'failed' }
    }
    return 'unknown'
}

function Get-PlexusVmUsage {
    # What the machines use right now, by machine GUID: "cpu" (the mean load of
    # the machine's virtual processors, a whole percentage) and "memory" (the
    # megabytes Hyper-V has assigned to it). A machine has no value when a
    # processor gives no load, or when it has several memory devices or one
    # without a size: their sizes are not known to add up. A read that fails
    # costs the values, never the list of machines.
    $usage = @{ cpu = @{}; memory = @{} }
    $ns = $script:HyperVNamespace
    try {
        $loads = @{}
        foreach ($row in (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_Processor' -Property 'SystemName', 'LoadPercentage')) {
            $guid = [string](Get-PlexusField $row 'SystemName')
            if (-not $guid) { continue }
            if (-not $loads.ContainsKey($guid)) { $loads[$guid] = New-Object 'System.Collections.Generic.List[object]' }
            $loads[$guid].Add((ConvertTo-PlexusWhole (Get-PlexusField $row 'LoadPercentage') 100))
        }
        foreach ($guid in @($loads.Keys)) {
            $sum, $known = [decimal]0, $true
            foreach ($load in $loads[$guid]) {
                if ($null -eq $load) { $known = $false; break }
                $sum += [decimal]$load
            }
            if ($known) { $usage.cpu[$guid] = [int][math]::Floor($sum / $loads[$guid].Count + [decimal]0.5) }
        }
    } catch {
        Write-PlexusFailure 'virtual processor load' $_
        $usage.cpu = @{}
    }
    try {
        $devices = @{}
        foreach ($row in (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_Memory' -Property 'SystemName', 'BlockSize', 'NumberOfBlocks')) {
            $guid = [string](Get-PlexusField $row 'SystemName')
            if (-not $guid) { continue }
            if ($devices.ContainsKey($guid)) { $devices[$guid] = $null; continue }
            $block = ConvertTo-PlexusWhole (Get-PlexusField $row 'BlockSize')
            $blocks = ConvertTo-PlexusWhole (Get-PlexusField $row 'NumberOfBlocks')
            $devices[$guid] = $null
            if ($null -ne $block -and $block -gt 0 -and $null -ne $blocks) {
                $devices[$guid] = ConvertTo-PlexusWhole ([math]::Floor([decimal]$block * [decimal]$blocks / 1048576))
            }
        }
        foreach ($guid in @($devices.Keys)) {
            if ($null -ne $devices[$guid]) { $usage.memory[$guid] = $devices[$guid] }
        }
    } catch {
        Write-PlexusFailure 'assigned memory' $_
        $usage.memory = @{}
    }
    return $usage
}

function ConvertTo-PlexusVmState {
    # Msvm_ComputerSystem.EnabledState. A machine between two states is "other", never running or off.
    param($EnabledState)
    switch ([string]$EnabledState) {
        '2' { return 'running' }
        '3' { return 'off' }
        '6' { return 'saved' }
        '32769' { return 'saved' }
        '9' { return 'paused' }
        '32768' { return 'paused' }
    }
    return 'other'
}

function Get-PlexusVmDisks {
    # The virtual hard disks of one machine: how many, and their capacity in
    # bytes. The capacity is null when one disk gives no size or no fixed block size.
    param($Rows, $Paths)
    $count, $bytes, $known = 0, [decimal]0, $true
    foreach ($row in $Rows) {
        if ([string](Get-PlexusField $row 'ResourceType') -ne '31' -or
            [string](Get-PlexusField $row 'ResourceSubType') -ne 'Microsoft:Hyper-V:Virtual Hard Disk') { continue }
        $count++
        if ($null -ne $Paths) {
            $resources = @(Get-PlexusField $row 'HostResource')
            if (-not $resources.Count) { $Paths.partial = $true }
            foreach ($path in $resources) { $Paths.files.Add([string]$path) }
        }
        $quantity = ConvertTo-PlexusWhole (Get-PlexusField $row 'VirtualQuantity')
        $block = ConvertTo-PlexusWhole (Get-PlexusField $row 'VirtualResourceBlockSize')
        # A block size of 0 or 1 says the size is unknown or does not apply.
        if ($null -eq $quantity -or $quantity -le 0 -or $null -eq $block -or $block -le 1) { $known = $false; continue }
        $bytes += [decimal]$quantity * [decimal]$block
    }
    $total = $null
    if ($known) { $total = ConvertTo-PlexusWhole $bytes }
    return [pscustomobject]@{ total = $count; bytes = $total }
}

function Get-PlexusVmAddressList {
    # The guest's list as bounded texts, or null when it is not a list of them.
    param($Values)
    if ($null -eq $Values) { return $null }
    $items = @($Values)
    if ($items.Count -gt $script:Protocol.MaxVmAddresses) { return $null }
    foreach ($item in $items) {
        if ($item -isnot [string] -or $item.Length -gt 64) { return $null }
    }
    return , [string[]]$items
}

function Get-PlexusVmAdapters {
    # The network adapters of one machine, each with what its guest reports.
    param($Ports, [hashtable]$Guests)
    $adapters = New-Object 'System.Collections.Generic.List[object]'
    foreach ($port in $Ports) {
        $id = Get-PlexusCimKey $port
        if ($null -eq $id -or $id.Length -gt 200) { return $null }
        $adapter = [ordered]@{ id = $id; name = ConvertTo-PlexusLabel (Get-PlexusField $port 'ElementName'); mac = '' }
        $mac = [string](Get-PlexusField $port 'Address')
        if ($mac -match '^[0-9A-Fa-f]{12}\z') { $adapter.mac = $mac }
        if ($Guests.ContainsKey($id) -and $Guests[$id].Count -eq 1) {
            $addresses = Get-PlexusVmAddressList (Get-PlexusField $Guests[$id][0] 'IPAddresses')
            $subnets = Get-PlexusVmAddressList (Get-PlexusField $Guests[$id][0] 'Subnets')
            if ($null -ne $addresses -and $null -ne $subnets) {
                $adapter.ip_addresses = $addresses
                $adapter.subnets = $subnets
            }
        }
        $adapters.Add($adapter)
    }
    if ($adapters.Count -gt $script:Protocol.MaxVmAdapters) { return $null }
    return , $adapters.ToArray()
}

function Get-PlexusHyperVMachines {
    # The virtual machines of this server from the rows of Msvm_ComputerSystem
    # that are machines. Every class is read once, whole, and joined here by
    # the references of the provider's own associations.
    param($Systems, $Paths)
    $ns = $script:HyperVNamespace
    $current = @{}  # machine GUID -> the InstanceID of its current settings; null when two claim to be
    $roots = @{}
    foreach ($row in (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_VirtualSystemSettingData')) {
        # Only the settings the machine runs with: a checkpoint or a planned copy is not another machine.
        if ([string](Get-PlexusField $row 'VirtualSystemType') -ne 'Microsoft:Hyper-V:System:Realized') { continue }
        $guid = [string](Get-PlexusField $row 'VirtualSystemIdentifier')
        $id = Get-PlexusCimKey $row
        if (-not $guid -or $null -eq $id) { continue }
        if ($current.ContainsKey($guid)) { $current[$guid] = $null } else { $current[$guid] = $id }
        $roots[$guid] = [string](Get-PlexusField $row 'ConfigurationDataRoot')
    }
    $parts = Get-PlexusCimParents 'Msvm_VirtualSystemSettingDataComponent'
    $processors = Group-PlexusCimParts (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_ProcessorSettingData') $parts
    $memories = Group-PlexusCimParts (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_MemorySettingData') $parts
    $storage = Group-PlexusCimParts (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_StorageAllocationSettingData') $parts
    $ports = Group-PlexusCimParts @(
        Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_SyntheticEthernetPortSettingData'
        Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_EmulatedEthernetPortSettingData'
    ) $parts
    $guests = (Group-PlexusCimParts (Invoke-PlexusCim -Namespace $ns -ClassName 'Msvm_GuestNetworkAdapterConfiguration') (
            Get-PlexusCimParents 'Msvm_SettingDataComponent')).groups
    $usage = Get-PlexusVmUsage

    $rows = New-Object 'System.Collections.Generic.List[object]'
    foreach ($system in ($Systems | Sort-Object { [string]$_.Name })) {
        $guid = [string]$system.Name
        $machine = [ordered]@{
            id             = $guid
            name           = ConvertTo-PlexusLabel (Get-PlexusField $system 'ElementName')
            state          = ConvertTo-PlexusVmState (Get-PlexusField $system 'EnabledState')
            # What Hyper-V itself says of the machine's health, whatever its state.
            health         = ConvertTo-PlexusHealth (Get-PlexusField $system 'HealthState')
            # A hint only: it names no destination.
            migrating      = [bool](@(Get-PlexusField $system 'OperationalStatus') -contains 32774)
            vcpus          = $null
            memory_mb      = $null
            dynamic_memory = $null
            # What it uses right now; a machine that does not run uses nothing that is read.
            cpu_percent    = $null
            memory_assigned_mb = $null
            disks          = $null
            disk_bytes     = $null
            adapters       = $null
        }
        if ($machine.state -eq 'running') {
            if ($usage.cpu.ContainsKey($guid)) { $machine.cpu_percent = $usage.cpu[$guid] }
            if ($usage.memory.ContainsKey($guid)) { $machine.memory_assigned_mb = $usage.memory[$guid] }
        }
        $settings = $null
        if ($current.ContainsKey($guid)) { $settings = $current[$guid] }
        if ($null -ne $settings) {
            if ($processors.groups.ContainsKey($settings) -and $processors.groups[$settings].Count -eq 1) {
                $machine.vcpus = ConvertTo-PlexusWhole (Get-PlexusField $processors.groups[$settings][0] 'VirtualQuantity') 65536
            }
            if ($memories.groups.ContainsKey($settings) -and $memories.groups[$settings].Count -eq 1) {
                $memory = $memories.groups[$settings][0]
                # Megabytes only when the provider says so, in either of the two unit fields.
                $units = @((Get-PlexusField $memory 'VirtualQuantityUnits'), (Get-PlexusField $memory 'AllocationUnits')) |
                    ForEach-Object { ([string]$_) -replace '\s', '' }
                if ($units -contains 'byte*2^20') {
                    $machine.memory_mb = ConvertTo-PlexusWhole (Get-PlexusField $memory 'VirtualQuantity')
                    $dynamic = Get-PlexusField $memory 'DynamicMemoryEnabled'
                    if ($dynamic -is [bool]) { $machine.dynamic_memory = $dynamic }
                }
            }
            # A disk that joins no machine could be this one's: then no machine's capacity is known.
            if ($null -ne $Paths) {
                $Paths.files.Add($roots[$guid])
                if ($storage.orphans) { $Paths.partial = $true }
            }
            $disks = Get-PlexusVmDisks $(if ($storage.groups.ContainsKey($settings)) { $storage.groups[$settings] } else { @() }) $Paths
            $machine.disks = [int][math]::Min(1024, $disks.total)
            if ($storage.orphans -eq 0) { $machine.disk_bytes = $disks.bytes }
            if ($ports.orphans -eq 0) {
                $machine.adapters = Get-PlexusVmAdapters $(if ($ports.groups.ContainsKey($settings)) { $ports.groups[$settings] } else { @() }) $guests
            }
        } elseif ($null -ne $Paths) { $Paths.partial = $true }
        $rows.Add($machine)
    }
    return , $rows.ToArray()
}

function Get-PlexusHypervisorPartitions {
    # How many partitions the hypervisor runs, this server's own included; null when it cannot be read.
    try {
        $rows = @(Invoke-PlexusCim -ClassName 'Win32_PerfRawData_HvStats_HyperVHypervisor' -Property 'Partitions')
        if ($rows.Count -ne 1) { return $null }
        return ConvertTo-PlexusWhole (Get-PlexusField $rows[0] 'Partitions')
    } catch {
        Write-PlexusFailure 'hypervisor partitions' $_
        return $null
    }
}

function Get-PlexusHyperVSwitches {
    try {
        $rows = @(Invoke-PlexusCim -Namespace $script:HyperVNamespace -ClassName 'Msvm_VirtualEthernetSwitch' -Property 'Name', 'ElementName', 'HealthState')
        $items = foreach ($row in ($rows | Sort-Object { [string]$_.Name } | Select-Object -First $script:Protocol.MaxVirtualSwitches)) {
            $id = ConvertTo-PlexusLabel (Get-PlexusField $row 'Name')
            if (-not $id) { continue }
            $health = ConvertTo-PlexusHealth (Get-PlexusField $row 'HealthState')
            [ordered]@{ id = $id; name = ConvertTo-PlexusLabel (Get-PlexusField $row 'ElementName'); health = $health }
        }
        return [ordered]@{ status = 'ok'; rows = @($items) }
    } catch {
        Write-PlexusFailure 'virtual switches' $_
        return [ordered]@{ status = 'failed' }
    }
}

function Get-PlexusFailoverCluster {
    # The failover cluster this server is a node of, with its nodes. absent
    # only when the server has no failover cluster provider at all.
    try {
        $clusters = @(Invoke-PlexusCim -Namespace $script:ClusterNamespace -ClassName 'MSCluster_Cluster' -Property 'Name')
    } catch {
        if (Test-PlexusCimAbsent $_) { return [ordered]@{ status = 'absent' } }
        Write-PlexusFailure 'failover cluster' $_
        return [ordered]@{ status = 'failed' }
    }
    try {
        $name = ''
        if ($clusters.Count -eq 1) { $name = ConvertTo-PlexusLabel (Get-PlexusField $clusters[0] 'Name') }
        if (-not $name) { throw (New-PlexusError 'the failover cluster has no name') }
        $nodes = @(Invoke-PlexusCim -Namespace $script:ClusterNamespace -ClassName 'MSCluster_Node' -Property 'Name', 'State')
        if ($nodes.Count -gt $script:Protocol.MaxClusterNodes) { throw (New-PlexusError 'the failover cluster has too many nodes') }
        $items = foreach ($node in ($nodes | Sort-Object { [string]$_.Name })) {
            $label = ConvertTo-PlexusLabel (Get-PlexusField $node 'Name')
            if (-not $label) { continue }
            $state = switch ([string](Get-PlexusField $node 'State')) {
                '0' { 'up' }
                '1' { 'down' }
                '2' { 'paused' }
                '3' { 'joining' }
                default { 'unknown' }
            }
            [ordered]@{ name = $label; state = $state }
        }
        return [ordered]@{ status = 'ok'; name = $name; nodes = @($items) }
    } catch {
        Write-PlexusFailure 'failover cluster' $_
        return [ordered]@{ status = 'failed' }
    }
}

function Get-PlexusHyperVStorage {
    # Only local CIM reads. Paths from realized settings are compared as strings,
    # never opened, resolved over the network or included in the report.
    param($Cluster, $Machines, $Paths)
    $failed = [ordered]@{ status = 'failed' }
    if ($Cluster.status -eq 'failed') { return $failed }
    $shared = $Cluster.status -eq 'ok'
    if (-not $shared -and $Machines.status -eq 'failed') { return $failed }
    try {
        $status = 'ok'
        $volumes = @{}
        $mounts = @{}
        try {
            foreach ($volume in (Invoke-PlexusCim -ClassName 'Win32_Volume' -Filter 'DriveType=3')) {
                $id = ([string](Get-PlexusField $volume 'DeviceID')).TrimEnd('\')
                if (-not $id) { continue }
                $volumes[$id] = $volume
                foreach ($field in 'Name', 'DriveLetter', 'DeviceID') {
                    $mount = ([string](Get-PlexusField $volume $field)).TrimEnd('\')
                    if ($mount) { $mounts[$mount + '\'] = $id }
                }
            }
        } catch {
            if (-not $shared) { throw }
            Write-PlexusFailure 'shared volume space' $_
        }
        $selected = @{}
        if ($shared) {
            foreach ($csv in (Invoke-PlexusCim -Namespace $script:ClusterNamespace -ClassName 'MSCluster_ClusterSharedVolume' -Property 'Name', 'VolumeName', 'FaultState')) {
                $id = ([string](Get-PlexusField $csv 'VolumeName')).TrimEnd('\')
                $name = ([string](Get-PlexusField $csv 'Name')).TrimEnd('\')
                # The friendly path is a lookup key, never a second identity
                # for the same shared volume on a node missing VolumeName.
                if (-not $id) { $id = $mounts[$name + '\'] }
                if (-not $id -or $selected.ContainsKey($id)) { $status = 'partial'; continue }
                $state = switch ([string](Get-PlexusField $csv 'FaultState')) {
                    '0' { 'online' }
                    '1' { 'redirected' }
                    '2' { 'no_access' }
                    '4' { 'maintenance' }
                    default { 'unknown' }
                }
                $volume = $volumes[$id]
                if ($null -eq $volume -and $mounts.ContainsKey($name + '\')) { $volume = $volumes[$mounts[$name + '\']] }
                $selected[$id] = @{ name = $name; state = $state; volume = $volume }
            }
        } else {
            if ($Paths.partial -or $Machines.status -ne 'ok') { $status = 'partial' }
            # A folder mount takes precedence over its drive. A trailing separator
            # keeps a similarly named sibling from matching that mount.
            $prefixes = @($mounts.Keys | Sort-Object Length -Descending)
            foreach ($path in $Paths.files) {
                $id = $null
                $local = $path.TrimEnd('\') + '\'
                foreach ($prefix in $prefixes) {
                    if ($local.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { $id = $mounts[$prefix]; break }
                }
                if (-not $id) { $status = 'partial'; continue }
                $volume = $volumes[$id]
                $name = ([string](Get-PlexusField $volume 'Name')).TrimEnd('\')
                $selected[$id] = @{ name = $name; state = 'unknown'; volume = $volume }
            }
        }
        if ($selected.Count -gt $script:Protocol.MaxHyperVVolumes) { $status = 'partial' }
        $rows = New-Object 'System.Collections.Generic.List[object]'
        foreach ($id in ($selected.Keys | Sort-Object | Select-Object -First $script:Protocol.MaxHyperVVolumes)) {
            if ($id.Length -gt 200) { $status = 'partial'; continue }
            $entry = $selected[$id]
            $capacity = ConvertTo-PlexusWhole (Get-PlexusField $entry.volume 'Capacity')
            $free = ConvertTo-PlexusWhole (Get-PlexusField $entry.volume 'FreeSpace')
            if ($null -ne $capacity -and ($capacity -eq 0 -or $free -gt $capacity)) { $capacity = $null; $free = $null }
            if (-not $shared) {
                $entry.state = switch ([string](Get-PlexusField $entry.volume 'Status')) {
                    'OK' { 'online' }
                    'Degraded' { 'degraded' }
                    'Error' { 'failed' }
                    'NonRecover' { 'failed' }
                    '' { if ($capacity -and $null -ne $free) { 'online' } else { 'unknown' } }
                    default { 'unknown' }
                }
            }
            $label = ConvertTo-PlexusLabel $entry.name
            if (-not $label) { $label = $id }
            $rows.Add([ordered]@{ id = $id; name = $label; state = $entry.state; capacity_bytes = $capacity; free_bytes = $free })
        }
        return [ordered]@{ status = $status; rows = $rows.ToArray() }
    } catch {
        Write-PlexusFailure 'Hyper-V storage' $_
        return $failed
    }
}

function Get-PlexusHyperV {
    # What this server runs as a Hyper-V server. absent: it has no Hyper-V
    # provider (no role). failed: the provider is there and did not answer, or
    # did not show this server itself, so nothing it lists can be trusted.
    try {
        $systems = @(Invoke-PlexusCim -Namespace $script:HyperVNamespace -ClassName 'Msvm_ComputerSystem' -Property 'Name', 'ElementName', 'EnabledState', 'HealthState', 'OperationalStatus')
    } catch {
        if (Test-PlexusCimAbsent $_) { return [ordered]@{ status = 'absent' } }
        Write-PlexusFailure 'Hyper-V' $_
        return [ordered]@{ status = 'failed' }
    }
    # A machine's Name is its GUID; the one other row is this server.
    $guests = @($systems | Where-Object { [string]$_.Name -match $script:VmGuid })
    if ($guests.Count -eq $systems.Count) {
        Write-PlexusLog 'Hyper-V read failed (the provider did not show this server)'
        return [ordered]@{ status = 'failed' }
    }
    $machines = [ordered]@{ status = 'failed' }
    $paths = @{ files = New-Object 'System.Collections.Generic.List[string]'; partial = $false }
    try {
        $status = 'ok'
        if (-not $guests.Count) {
            # No machine shown: true only when the hypervisor runs none either.
            # An account that may not see the machines is shown an empty list too.
            $partitions = Get-PlexusHypervisorPartitions
            if ($null -eq $partitions -or $partitions -gt 1) { throw (New-PlexusError 'no machine is shown and that cannot be confirmed') }
        }
        if ($guests.Count -gt $script:Protocol.MaxVirtualMachines) {
            $guests = @($guests | Sort-Object { [string]$_.Name } | Select-Object -First $script:Protocol.MaxVirtualMachines)
            $status = 'partial'  # the rows are true; a machine past the limit is not gone
        }
        $rows = @()
        if ($guests.Count) { $rows = Get-PlexusHyperVMachines -Systems $guests -Paths $paths }
        $machines = [ordered]@{ status = $status; rows = @($rows) }
    } catch {
        if ($_.Exception -is [PlexusAgentError]) { Write-PlexusLog ('virtual machines read failed: ' + $_.Exception.Message) }
        else { Write-PlexusFailure 'virtual machines' $_ }
    }
    $cluster = Get-PlexusFailoverCluster
    return [ordered]@{
        status   = 'ok'
        machines = $machines
        switches = Get-PlexusHyperVSwitches
        cluster  = $cluster
        storage  = Get-PlexusHyperVStorage $cluster $machines $paths
    }
}

function New-PlexusVirtualizationReport {
    # The virtual machines, virtual switches, virtual disks and failover
    # cluster of this server. A server without the Hyper-V role says so.
    return [ordered]@{ schema_version = 1; kind = 'virtualization'; distro = 'windows'; hyperv = Get-PlexusHyperV }
}

function ConvertTo-PlexusJson {
    param([Parameter(Mandatory)]$Report)
    return ConvertTo-Json -InputObject $Report -Depth 10 -Compress
}

function Test-PlexusAclEntries {
    # True when only SYSTEM and Administrators own or can change the file, and
    # only the Plexus service can also read it.
    param([Parameter(Mandatory)][string]$Owner, [object[]]$Entries = @())
    $trusted = $script:SystemSid, $script:AdministratorsSid
    if ($trusted -notcontains $Owner) { return $false }
    $readOnly = [int][System.Security.AccessControl.FileSystemRights]'Read, Synchronize'
    foreach ($entry in $Entries) {
        if (-not $entry.Allow -or $trusted -contains $entry.Sid) { continue }
        $extra = [int]$entry.Rights -band (-bnot $readOnly)
        if ($entry.Sid -ne $script:ServiceSid -or $extra -ne 0) { return $false }
    }
    return $true
}

function Get-PlexusFileSecurity {
    param([Parameter(Mandatory)][string]$Path)
    $sid = [System.Security.Principal.SecurityIdentifier]
    $acl = Get-Acl -LiteralPath $Path
    # A null DACL would look like an empty rule list but grants everyone access.
    $raw = [System.Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
    if ($null -eq $raw.DiscretionaryAcl -or ([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint)) {
        throw (New-PlexusError 'unsafe file or missing access control list')
    }
    $entries = foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
        [pscustomobject]@{
            Sid    = $rule.IdentityReference.Value
            Rights = [int]$rule.FileSystemRights
            Allow  = ($rule.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Allow)
        }
    }
    return [pscustomobject]@{ Owner = $acl.GetOwner($sid).Value; Entries = @($entries) }
}

function Assert-PlexusFileProtected {
    param([Parameter(Mandatory)][string]$Path)
    $security = Get-PlexusFileSecurity -Path $Path
    if (-not (Test-PlexusAclEntries -Owner $security.Owner -Entries $security.Entries)) {
        throw (New-PlexusError ('{0} must be owned by Administrators or SYSTEM and readable only by them and the Plexus service' -f (Split-Path -Leaf $Path)))
    }
}

function New-PlexusPrivateFileSecurity {
    $security = New-Object System.Security.AccessControl.FileSecurity
    $security.SetOwner((New-Object System.Security.Principal.SecurityIdentifier $script:AdministratorsSid))
    $security.SetAccessRuleProtection($true, $false)
    foreach ($value in $script:SystemSid, $script:AdministratorsSid) {
        $account = New-Object System.Security.Principal.SecurityIdentifier $value
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule $account, 'FullControl', 'Allow'
        $security.AddAccessRule($rule)
    }
    return $security
}

function Protect-PlexusAgentFile {
    param([Parameter(Mandatory)][string]$Path)
    $security = New-PlexusPrivateFileSecurity
    $reader = [System.Security.Principal.SecurityIdentifier]::new($script:ServiceSid)
    $security.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new($reader, 'Read', 'Allow'))
    [System.IO.File]::SetAccessControl($Path, $security)
}

function Get-PlexusNameList {
    param($Config, [string]$Key, [string[]]$Default, [int]$Limit, [string]$Pattern)
    $setting = $Config.PSObject.Properties[$Key]
    if ($null -eq $setting) { return , $Default }
    $values = $setting.Value
    if ($values -isnot [array] -or $values.Count -gt $Limit) {
        throw (New-PlexusError ('config.json: "{0}" must be a list of at most {1} names' -f $Key, $Limit))
    }
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    $names = New-Object 'System.Collections.Generic.List[string]'
    foreach ($value in $values) {
        if ($value -isnot [string] -or $value.Length -gt 200 -or $value -notmatch $Pattern) {
            throw (New-PlexusError ('config.json: "{0}" holds a name that is not allowed' -f $Key))
        }
        if ($seen.Add($value)) { $names.Add($value) }
    }
    return , $names.ToArray()
}

function Read-PlexusAgentConfig {
    param([Parameter(Mandatory)][string]$Path, [switch]$SkipAclCheck)
    if (-not $SkipAclCheck) { Assert-PlexusFileProtected -Path $Path }
    $text = [System.IO.File]::ReadAllText($Path)
    $config = $null
    try { $config = ConvertFrom-Json -InputObject $text } catch { $config = $null }
    if ($config -isnot [System.Management.Automation.PSCustomObject]) {
        throw (New-PlexusError 'config.json is not a JSON object')
    }
    $known = 'config_version', 'server', 'services', 'volumes', 'update_search', 'events'
    $version = $config.PSObject.Properties['config_version']
    if ($null -eq $version -or ($version.Value -isnot [int] -and $version.Value -isnot [long]) -or $version.Value -lt 1) {
        throw (New-PlexusError 'config.json: "config_version" must be a whole number')
    }
    if ($version.Value -gt 1) { throw (New-PlexusError 'config.json was written for a newer agent') }
    if ($null -ne $config.PSObject.Properties['ca_file']) {
        throw (New-PlexusError 'config.json: "ca_file" is not supported yet; add the certificate authority to the trusted roots of this server')
    }
    $unknown = @($config.PSObject.Properties | Where-Object { $known -notcontains $_.Name })
    if ($unknown.Count) { Write-PlexusLog ('config.json: {0} unknown setting(s) ignored' -f $unknown.Count) }
    $server = $config.PSObject.Properties['server']
    $origin = $null
    if (
        $null -eq $server -or $server.Value -isnot [string] -or
        -not [uri]::TryCreate($server.Value, [System.UriKind]::Absolute, [ref]$origin) -or
        $origin.Scheme -ne 'https' -or -not $origin.Host -or $origin.UserInfo -or
        $origin.AbsolutePath -ne '/' -or $origin.Query -or $origin.Fragment
    ) {
        throw (New-PlexusError 'config.json: "server" must be an HTTPS origin')
    }
    $search = $config.PSObject.Properties['update_search']
    if ($null -ne $search -and (@('offline', 'online') -cnotcontains $search.Value)) {
        throw (New-PlexusError 'config.json: "update_search" must be offline or online')
    }
    $mode = 'offline'
    if ($null -ne $search) { $mode = [string]$search.Value }
    return [pscustomobject]@{
        server        = $origin.GetLeftPart([System.UriPartial]::Authority)
        services      = Get-PlexusNameList $config 'services' @() $script:Protocol.MaxUnits $script:ServiceName
        volumes       = Get-PlexusNameList $config 'volumes' @('C:') $script:Protocol.MaxMounts $script:VolumeName
        update_search = $mode
        events        = Get-PlexusEventChoice $config
    }
}

function Test-PlexusToken {
    param([string]$Token)
    return $Token -cmatch ('^' + [regex]::Escape($script:Protocol.TokenPrefix) + '[A-Za-z0-9_-]{43}\z')
}

function Read-PlexusAgentToken {
    # DPAPI at machine scope: a copy of the file that leaves the server holds no usable token.
    param([Parameter(Mandatory)][string]$Path)
    Assert-PlexusFileProtected -Path $Path
    $scope = [System.Security.Cryptography.DataProtectionScope]::LocalMachine
    $plain = [System.Security.Cryptography.ProtectedData]::Unprotect([System.IO.File]::ReadAllBytes($Path), $null, $scope)
    $token = [System.Text.Encoding]::UTF8.GetString($plain)
    if (-not (Test-PlexusToken $token)) { throw (New-PlexusError 'token.bin does not hold a server agent token') }
    return $token
}

function Read-PlexusTokenInput {
    # Never a parameter: a command line is recorded by process auditing and PowerShell's logs.
    if ([Console]::IsInputRedirected) { return [Console]::In.ReadLine() }
    $secure = Read-Host -Prompt 'Plexus server agent token' -AsSecureString
    $pointer = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    } finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    }
}

function New-PlexusTokenStream {
    param([Parameter(Mandatory)][string]$Path)
    # Supply the protected ACL at creation, even when the parent grants broader access.
    return [IO.FileStream]::new($Path, [IO.FileMode]::CreateNew,
        [Security.AccessControl.FileSystemRights]'Write, ReadPermissions', [IO.FileShare]::None,
        4096, [IO.FileOptions]::None, (New-PlexusPrivateFileSecurity))
}

function Set-PlexusServerAgentToken {
    # Written whole under another name, then swapped in: a run during a rotation
    # reads the old token or the new one, never half of one.
    param([string]$ConfigDirectory = (Join-Path $env:ProgramData 'Plexus\ServerAgent'))
    $token = ([string](Read-PlexusTokenInput)).Trim()
    if (-not (Test-PlexusToken $token)) { throw (New-PlexusError 'that is not a server agent token') }
    if (-not (Test-Path -LiteralPath $ConfigDirectory -PathType Container)) {
        throw (New-PlexusError 'the configuration folder does not exist')
    }
    $target = Join-Path $ConfigDirectory 'token.bin'
    $pending = $target + '.' + [guid]::NewGuid().ToString('N') + '.new'
    $scope = [System.Security.Cryptography.DataProtectionScope]::LocalMachine
    $bytes = [System.Security.Cryptography.ProtectedData]::Protect([System.Text.Encoding]::UTF8.GetBytes($token), $null, $scope)
    $stream = New-PlexusTokenStream -Path $pending
    try {
        try {
            $stream.Write($bytes, 0, $bytes.Length)
        } finally {
            $stream.Dispose()
        }
        # Grant the service read access only once the token is complete.
        Protect-PlexusAgentFile -Path $pending
        if (Test-Path -LiteralPath $target -PathType Leaf) {
            Assert-PlexusFileProtected -Path $target
            [System.IO.File]::Replace($pending, $target, [NullString]::Value)
        } else {
            [System.IO.File]::Move($pending, $target)
        }
    } catch {
        # A half-finished rotation leaves the old token in use and no copy of the new one.
        if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force }
        throw
    }
}

function Invoke-PlexusHttpPost {
    # One POST, straight to the server: no redirect, no proxy. Returns the HTTP status.
    param([Parameter(Mandatory)][string]$Url, [Parameter(Mandatory)][string]$Token, [Parameter(Mandatory)][byte[]]$Body)
    $protocols = [System.Net.SecurityProtocolType]::Tls12
    # TLS 1.3 only where Windows has it (Windows Server 2022 and later).
    if ([Environment]::OSVersion.Version.Build -ge 20348 -and [enum]::IsDefined([System.Net.SecurityProtocolType], 'Tls13')) {
        $protocols = $protocols -bor [System.Net.SecurityProtocolType]'Tls13'
    }
    [System.Net.ServicePointManager]::SecurityProtocol = $protocols
    $request = [System.Net.HttpWebRequest][System.Net.WebRequest]::Create($Url)
    $request.Method = 'POST'
    $request.Timeout = 15000
    $request.ReadWriteTimeout = 15000
    $request.AllowAutoRedirect = $false  # never send the token to another origin
    $request.Proxy = New-Object System.Net.WebProxy
    $request.ContentType = 'application/json'
    $request.ContentLength = $Body.Length
    # Set on the request object: PowerShell logs the parameter values of cmdlets.
    $request.Headers.Add('Authorization', 'Bearer ' + $Token)
    $response = $null
    try {
        $stream = $request.GetRequestStream()
        try { $stream.Write($Body, 0, $Body.Length) } finally { $stream.Dispose() }
        $response = $request.GetResponse()
    } catch {
        $failure = $_.Exception
        while ($null -ne $failure -and $failure -isnot [System.Net.WebException]) { $failure = $failure.InnerException }
        if ($null -eq $failure -or $null -eq $failure.Response) { throw }
        $response = $failure.Response
    }
    try { return [int]$response.StatusCode } finally { $response.Close() }
}

function Send-PlexusAgentReport {
    param([Parameter(Mandatory)][string]$Server, [Parameter(Mandatory)][string]$Token, [Parameter(Mandatory)]$Report)
    $body = [System.Text.Encoding]::UTF8.GetBytes((ConvertTo-PlexusJson $Report))
    if ($body.Length -gt $script:Protocol.MaxReportBytes -and $Report.kind -eq 'virtualization' -and $Report.hyperv.Contains('storage')) {
        # Keep a previously fitting machine report inside the existing wire limit.
        $Report.hyperv.Remove('storage')
        $body = [System.Text.Encoding]::UTF8.GetBytes((ConvertTo-PlexusJson $Report))
    }
    if ($body.Length -gt $script:Protocol.MaxReportBytes) { throw (New-PlexusError 'the report is too large') }
    $status = Invoke-PlexusHttpPost -Url ($Server + $script:Protocol.ReportPath) -Token $Token -Body $body
    if ($status -eq 422) { throw [PlexusInvalidReport]::new() }
    if ($status -ne 204) { throw (New-PlexusError ('Plexus did not accept the report (HTTP {0})' -f $status)) }
}

function Invoke-PlexusAgentRun {
    # One report. 0 when Plexus accepted it (or it was printed), 1 otherwise.
    param(
        [Parameter(Mandatory)][string]$ConfigDirectory,
        [switch]$PrintOnly,
        [ValidateSet('health', 'posture', 'virtualization')][string]$Kind = 'health'
    )
    try {
        $settings = Read-PlexusAgentConfig -Path (Join-Path $ConfigDirectory 'config.json') -SkipAclCheck:$PrintOnly
        $events = $null
        if ($Kind -eq 'posture') {
            $report = New-PlexusPostureReport -Settings $settings
        } elseif ($Kind -eq 'virtualization') {
            $report = New-PlexusVirtualizationReport
        } else {
            $report = New-PlexusHealthReport -Settings $settings
            # Events ride in the health report, and only when the configuration names some.
            $chosen = Get-PlexusField $settings 'events'
            if ($null -ne $chosen -and @($chosen).Count) {
                $events = Get-PlexusEventReport -Chosen @($chosen) -ConfigDirectory $ConfigDirectory -PrintOnly:$PrintOnly
                $report['events'] = $events.check
            }
        }
        if ($PrintOnly) {
            [Console]::Out.WriteLine((ConvertTo-PlexusJson $report))
            return 0
        }
        $token = Read-PlexusAgentToken -Path (Join-Path $ConfigDirectory 'token.bin')
        try {
            Send-PlexusAgentReport -Server $settings.server -Token $token -Report $report
        } catch [PlexusInvalidReport] {
            if ($null -eq $events) { throw }
            Write-PlexusLog 'Plexus rejected the health report (HTTP 422); retrying without events'
            $report.Remove('events')
            Send-PlexusAgentReport -Server $settings.server -Token $token -Report $report
            # Only the health readings were accepted. Keep the events pending for the next run.
            return 0
        }
        if ($null -ne $events) { Complete-PlexusEventState -ConfigDirectory $ConfigDirectory -Pending $events.pending }
        return 0
    } catch {
        if ($_.Exception -is [PlexusAgentError]) {
            Write-PlexusLog ($Kind + ' reporting failed: ' + $_.Exception.Message)
        } else {
            Write-PlexusLog ('{0} reporting failed ({1})' -f $Kind, (Get-PlexusErrorName $_))
        }
        return 1
    }
}

function Invoke-PlexusServerAgent {
    # The entry point. Without -Repeat: one report, as the service runs it.
    # With -Repeat: one report every HealthInterval seconds (posture:
    # PostureInterval, virtualization: VirtualizationInterval) until stopped.
    param(
        [ValidateSet('health', 'posture', 'virtualization')][string]$Kind = 'health',
        [string]$ConfigDirectory = (Join-Path $env:ProgramData 'Plexus\ServerAgent'),
        [switch]$PrintOnly,
        [switch]$Repeat,
        [int]$MaxRuns = 0
    )
    $interval = $script:Protocol.HealthInterval
    if ($Kind -eq 'posture') { $interval = $script:Protocol.PostureInterval }
    if ($Kind -eq 'virtualization') { $interval = $script:Protocol.VirtualizationInterval }
    $runs = 0
    while ($true) {
        $started = [DateTime]::UtcNow
        $code = Invoke-PlexusAgentRun -ConfigDirectory $ConfigDirectory -PrintOnly:$PrintOnly -Kind $Kind
        $runs++
        if (-not $Repeat -or ($MaxRuns -gt 0 -and $runs -ge $MaxRuns)) { return $code }
        $rest = $interval - [int]([DateTime]::UtcNow - $started).TotalSeconds
        Start-Sleep -Seconds ([math]::Max(1, $rest))
    }
}
