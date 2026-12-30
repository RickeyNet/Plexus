#Requires -Version 5.1
# Read-only, push-only health reporting for Windows Server. Run on the monitored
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

class PlexusAgentError : System.Exception {
    # The agent's own refusals. Their text is safe to log; other errors are logged by type only.
    PlexusAgentError([string]$message) : base($message) {}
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
    param($Health, $Operational)
    # MSFT_* HealthStatus and OperationalStatus are different enumerations.
    # A predictive failure, failed medium, hardware error or loss of redundancy
    # can be a secondary status even when the first operational status is OK.
    # Compare as strings so null never casts to Healthy (0).
    $state = switch ([string]$Health) {
        '0' { 'healthy' }
        '1' { 'degraded' }
        '2' { return 'failed' }
        default { 'unknown' }
    }
    foreach ($code in $Operational) {
        if ($code -in 5, 6, 7, 53252, 53272, 53284) { return 'failed' }
        if ($code -in 3, 53251) { $state = 'degraded' }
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
        $item.health = ConvertTo-PlexusStorageHealth $health $operational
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
        return [ordered]@{
            status = 'ok'
            total  = $rows.Count
            items  = @($items | Sort-Object { $rank[$_.health] }, { $_.name } | Select-Object -First $Limit)
        }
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
        try { if ([string]$os.Version) { $kernel = ([string]$os.Version) } } catch { Write-PlexusFailure 'version' $_ }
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
        kernel         = $kernel.Substring(0, [math]::Min(200, $kernel.Length))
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

function ConvertTo-PlexusJson {
    param([Parameter(Mandatory)]$Report)
    return ConvertTo-Json -InputObject $Report -Depth 8 -Compress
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

function Protect-PlexusAgentFile {
    param([Parameter(Mandatory)][string]$Path)
    $security = New-Object System.Security.AccessControl.FileSecurity
    $security.SetOwner((New-Object System.Security.Principal.SecurityIdentifier $script:AdministratorsSid))
    $security.SetAccessRuleProtection($true, $false)
    foreach ($value in $script:SystemSid, $script:AdministratorsSid) {
        $account = New-Object System.Security.Principal.SecurityIdentifier $value
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule $account, 'FullControl', 'Allow'
        $security.AddAccessRule($rule)
    }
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
    $known = 'config_version', 'server', 'services', 'volumes', 'update_search'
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
    return [pscustomobject]@{
        server   = $origin.GetLeftPart([System.UriPartial]::Authority)
        services = Get-PlexusNameList $config 'services' @() $script:Protocol.MaxUnits $script:ServiceName
        volumes  = Get-PlexusNameList $config 'volumes' @('C:') $script:Protocol.MaxMounts $script:VolumeName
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
    try {
        $stream = [IO.File]::Open($pending, 'CreateNew', 'Write', 'None')
        $stream.Dispose()
        Protect-PlexusAgentFile -Path $pending
        [System.IO.File]::WriteAllBytes($pending, $bytes)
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
    if ($body.Length -gt $script:Protocol.MaxReportBytes) { throw (New-PlexusError 'the report is too large') }
    $status = Invoke-PlexusHttpPost -Url ($Server + $script:Protocol.ReportPath) -Token $Token -Body $body
    if ($status -eq 422) { throw (New-PlexusError 'the Plexus server is older than this agent (HTTP 422)') }
    if ($status -ne 204) { throw (New-PlexusError ('Plexus did not accept the report (HTTP {0})' -f $status)) }
}

function Invoke-PlexusAgentRun {
    # One report. 0 when Plexus accepted it (or it was printed), 1 otherwise.
    param([Parameter(Mandatory)][string]$ConfigDirectory, [switch]$PrintOnly)
    try {
        $settings = Read-PlexusAgentConfig -Path (Join-Path $ConfigDirectory 'config.json') -SkipAclCheck:$PrintOnly
        $report = New-PlexusHealthReport -Settings $settings
        if ($PrintOnly) {
            [Console]::Out.WriteLine((ConvertTo-PlexusJson $report))
            return 0
        }
        $token = Read-PlexusAgentToken -Path (Join-Path $ConfigDirectory 'token.bin')
        Send-PlexusAgentReport -Server $settings.server -Token $token -Report $report
        return 0
    } catch {
        if ($_.Exception -is [PlexusAgentError]) {
            Write-PlexusLog ('health reporting failed: ' + $_.Exception.Message)
        } else {
            Write-PlexusLog ('health reporting failed ({0})' -f (Get-PlexusErrorName $_))
        }
        return 1
    }
}

function Invoke-PlexusServerAgent {
    # The entry point. Without -Repeat: one report, as the service runs it.
    # With -Repeat: one report every HealthInterval seconds until stopped.
    param(
        [ValidateSet('health', 'posture')][string]$Kind = 'health',
        [string]$ConfigDirectory = (Join-Path $env:ProgramData 'Plexus\ServerAgent'),
        [switch]$PrintOnly,
        [switch]$Repeat,
        [int]$MaxRuns = 0
    )
    if ($Kind -ne 'health') {
        Write-PlexusLog 'posture reports are not part of this version'
        return 2
    }
    $runs = 0
    while ($true) {
        $started = [DateTime]::UtcNow
        $code = Invoke-PlexusAgentRun -ConfigDirectory $ConfigDirectory -PrintOnly:$PrintOnly
        $runs++
        if (-not $Repeat -or ($MaxRuns -gt 0 -and $runs -ge $MaxRuns)) { return $code }
        $rest = $script:Protocol.HealthInterval - [int]([DateTime]::UtcNow - $started).TotalSeconds
        Start-Sleep -Seconds ([math]::Max(1, $rest))
    }
}
