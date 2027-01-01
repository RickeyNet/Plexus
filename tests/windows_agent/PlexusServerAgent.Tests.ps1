# Pester 5 tests of the Windows server agent (deploy/windows/server-agent).
# Every reader is mocked at Invoke-PlexusCim: nothing here reads the computer
# the tests run on beyond a DPAPI round trip in the Pester temp drive, and
# nothing is sent or installed. All data is invented.
#
# The mocks read their data from $global:PlexusTest* variables, which a mock
# body can see whatever scope Pester runs it in. AfterAll removes them.

BeforeAll {
    $repo = Resolve-Path (Join-Path $PSScriptRoot '..\..')
    Import-Module (Join-Path $repo 'deploy\windows\server-agent\PlexusServerAgent.psd1') -Force
    $FixturePath = Join-Path $PSScriptRoot 'health-report.json'
    $PostureFixturePath = Join-Path $PSScriptRoot 'posture-report.json'
    $VirtualizationFixturePath = Join-Path $PSScriptRoot 'virtualization-report.json'
    $Settings = [pscustomobject]@{
        server   = 'https://plexus.example.net'
        services = @('W32Time', 'Dnscache', 'Spooler', 'Ghost', 'Hidden')
        volumes  = @('C:', 'D:\Data', 'E:')
    }
    $Token = 'plx_srv_' + ('a' * 43)
}

AfterAll {
    Remove-Variable -Scope Global -Name 'PlexusTest*' -ErrorAction SilentlyContinue
    Remove-Module PlexusServerAgent -ErrorAction SilentlyContinue
}

Describe 'Windows server agent' {
    BeforeEach {
        $global:PlexusTestFail = @()
        $global:PlexusTestCpuRead = 0
        $global:PlexusTestCpu = @(
            [pscustomobject]@{ PercentProcessorTime = [uint64]0; Timestamp_Sys100NS = [uint64]1000000000 }
            [pscustomobject]@{ PercentProcessorTime = [uint64]5750000; Timestamp_Sys100NS = [uint64]1010000000 }
        )
        $global:PlexusTestOs = [pscustomobject]@{
            BuildNumber            = '20348'
            Version                = '10.0.20348'
            TotalVisibleMemorySize = [uint64]16000000
            FreePhysicalMemory     = [uint64]6192000
            LastBootUpTime         = [datetime]::new(2026, 1, 1, 0, 0, 0, [DateTimeKind]::Utc)
            LocalDateTime          = [datetime]::new(2026, 1, 3, 12, 0, 0, [DateTimeKind]::Utc)
        }
        $global:PlexusTestVolumes = @(
            [pscustomobject]@{ Name = 'C:\'; Capacity = [uint64]1000; FreeSpace = [uint64]455 }
            [pscustomobject]@{ Name = 'D:\Data\'; Capacity = [uint64]2000; FreeSpace = [uint64]250 }
            [pscustomobject]@{ Name = 'F:\'; Capacity = $null; FreeSpace = $null }
            [pscustomobject]@{ Name = 'G:\'; Capacity = [uint64]0; FreeSpace = [uint64]0 }
        )
        $global:PlexusTestServices = @(
            [pscustomobject]@{ Name = 'W32Time'; State = 'Running' }
            [pscustomobject]@{ Name = 'DNSCACHE'; State = 'Stopped' }
            [pscustomobject]@{ Name = 'Spooler'; State = 'Paused' }
        )
        $global:PlexusTestKeys = @('W32Time', 'Dnscache', 'Spooler', 'hidden')
        $global:PlexusTestStorage = @{
            MSFT_PhysicalDisk = @([pscustomobject]@{ DeviceId = '0'; FriendlyName = 'Example'; HealthStatus = $null; OperationalStatus = @(2) })
            MSFT_StoragePool = @([pscustomobject]@{ FriendlyName = 'Pool A'; HealthStatus = 0; OperationalStatus = @(2); IsReadOnly = $false })
            MSFT_VirtualDisk = @([pscustomobject]@{ FriendlyName = 'Data'; HealthStatus = 0; OperationalStatus = @(2) })
        }
        $global:PlexusTestStatus = 204
        $global:PlexusTestNow = [datetime]::new(2026, 1, 3, 12, 0, 0, [DateTimeKind]::Utc)
        $global:PlexusTestSearched = [datetime]::new(2026, 1, 3, 11, 0, 0, [DateTimeKind]::Utc)
        $global:PlexusTestUpdates = @(
            [pscustomobject]@{ Title = '2026-01 Cumulative Update for Windows Server (KB5099001)'; Articles = @('5099001') }
            [pscustomobject]@{ Title = 'Example Driver Update'; Articles = @() }
        )
        $global:PlexusTestRestart = $true
        $global:PlexusTestNotificationLevel = 4
        $global:PlexusTestFirewall = @(
            [pscustomobject]@{ Name = 'Domain'; Enabled = 'True'; DefaultInboundAction = 'Block' }
            [pscustomobject]@{ Name = 'Private'; Enabled = 1; DefaultInboundAction = 4 }
            [pscustomobject]@{ Name = 'Public'; Enabled = 'False'; DefaultInboundAction = 'Allow' }
        )
        $global:PlexusTestNetworks = @([pscustomobject]@{ NetworkCategory = [uint32]2 })
        $global:PlexusTestDefender = @([pscustomobject]@{
            AMRunningMode = 'Normal'; AntivirusEnabled = $true; RealTimeProtectionEnabled = $true
            AntivirusSignatureAge = [uint32]1
        })
        $global:PlexusTestAbsent = $false
        $global:PlexusTestHyperV = @{}
        $global:PlexusTestRevision = [int]2227
        $global:PlexusTestHotfixes = @(
            [pscustomobject]@{ HotFixID = 'KB5099002' }
            [pscustomobject]@{ HotFixID = 'kb5099000 ' }
            [pscustomobject]@{ HotFixID = 'KB5099002' }
            [pscustomobject]@{ HotFixID = 'File 1' }
        )

        Mock -ModuleName PlexusServerAgent Write-PlexusLog {}
        Mock -ModuleName PlexusServerAgent Start-Sleep {}
        Mock -ModuleName PlexusServerAgent Invoke-PlexusCim {
            if ($global:PlexusTestFail -contains $ClassName) {
                throw (New-Object System.UnauthorizedAccessException 'secret detail')
            }
            switch ($ClassName) {
                'Win32_PerfRawData_PerfOS_Processor' {
                    $global:PlexusTestCpu[[math]::Min(1, $global:PlexusTestCpuRead)]
                    $global:PlexusTestCpuRead++
                }
                'Win32_OperatingSystem' { $global:PlexusTestOs }
                'Win32_Volume' { $global:PlexusTestVolumes }
                'Win32_Service' { $global:PlexusTestServices }
                'MSFT_PhysicalDisk' { $global:PlexusTestStorage.MSFT_PhysicalDisk }
                'MSFT_StoragePool' { $global:PlexusTestStorage.MSFT_StoragePool }
                'MSFT_VirtualDisk' { $global:PlexusTestStorage.MSFT_VirtualDisk }
                'MSFT_NetConnectionProfile' { $global:PlexusTestNetworks }
                'MSFT_MpComputerStatus' { $global:PlexusTestDefender }
                'Win32_QuickFixEngineering' { $global:PlexusTestHotfixes }
                default { if ($global:PlexusTestHyperV.ContainsKey($ClassName)) { $global:PlexusTestHyperV[$ClassName] } }
            }
        }
        Mock -ModuleName PlexusServerAgent Get-PlexusUpdateRevision {
            if ($global:PlexusTestFail -contains 'Revision') { throw (New-Object System.Security.SecurityException 'secret detail') }
            $global:PlexusTestRevision
        }
        Mock -ModuleName PlexusServerAgent Get-PlexusNow { $global:PlexusTestNow }
        Mock -ModuleName PlexusServerAgent Get-PlexusPendingUpdates {
            if ($global:PlexusTestFail -contains 'Updates') { throw (New-Object System.UnauthorizedAccessException 'secret detail') }
            $global:PlexusTestUpdates
        }
        Mock -ModuleName PlexusServerAgent Get-PlexusLastUpdateSearch {
            if ($global:PlexusTestFail -contains 'LastSearch') { throw (New-Object System.UnauthorizedAccessException 'secret detail') }
            $global:PlexusTestSearched
        }
        Mock -ModuleName PlexusServerAgent Get-PlexusAutomaticUpdates {
            if ($global:PlexusTestFail -contains 'AutomaticUpdates') { throw (New-Object System.UnauthorizedAccessException 'secret detail') }
            [pscustomobject]@{ Settings = [pscustomobject]@{ NotificationLevel = $global:PlexusTestNotificationLevel } }
        }
        Mock -ModuleName PlexusServerAgent Get-PlexusRestartRequired {
            if ($global:PlexusTestFail -contains 'Restart') { throw (New-Object System.UnauthorizedAccessException 'secret detail') }
            $global:PlexusTestRestart
        }
        Mock -ModuleName PlexusServerAgent Get-PlexusFirewallProfileRows {
            if ($global:PlexusTestFail -contains 'Firewall') { throw (New-Object System.UnauthorizedAccessException 'secret detail') }
            $global:PlexusTestFirewall
        }
        Mock -ModuleName PlexusServerAgent Test-PlexusCimAbsent { $global:PlexusTestAbsent }
        Mock -ModuleName PlexusServerAgent Get-PlexusServiceKeyNames {
            if ($global:PlexusTestFail -contains 'Registry') {
                throw (New-Object System.Security.SecurityException 'secret detail')
            }
            $global:PlexusTestKeys
        }
        Mock -ModuleName PlexusServerAgent Invoke-PlexusHttpPost { $global:PlexusTestStatus }
    }

    Context 'CPU' {
        It 'is the busy share between two samples one second apart' {
            Get-PlexusCpuPercent | Should -Be 42.5
            Should -Invoke -ModuleName PlexusServerAgent Start-Sleep -Times 1 -Exactly
        }

        It 'is unknown when the clock did not advance between the samples' {
            $global:PlexusTestCpu[1].Timestamp_Sys100NS = [uint64]1000000000
            $value = Get-PlexusCpuPercent
            $value | Should -Be $null
        }

        It 'is unknown when a sample has no value' {
            $global:PlexusTestCpu[1].PercentProcessorTime = $null
            { Get-PlexusCpuPercent } | Should -Throw
        }
    }

    Context 'Memory' {
        It 'is the share of physical memory that is not available' {
            Get-PlexusMemoryPercent $global:PlexusTestOs | Should -Be 61.3
        }

        It 'is unknown when the counters contradict each other' {
            $global:PlexusTestOs.FreePhysicalMemory = [uint64]16000001
            $value = Get-PlexusMemoryPercent $global:PlexusTestOs
            $value | Should -Be $null
        }
    }

    Context 'Uptime' {
        It 'is the whole seconds since the last start' {
            $value = Get-PlexusUptimeSeconds $global:PlexusTestOs
            $value | Should -Be 216000
            $value | Should -BeOfType [long]
        }

        It 'is unknown when the start time is later than now' {
            $global:PlexusTestOs.LastBootUpTime = [datetime]::new(2026, 1, 4, 0, 0, 0, [DateTimeKind]::Utc)
            $value = Get-PlexusUptimeSeconds $global:PlexusTestOs
            $value | Should -Be $null
        }

        It 'is unknown when Windows gives no start time' {
            $global:PlexusTestOs.LastBootUpTime = $null
            { Get-PlexusUptimeSeconds $global:PlexusTestOs } | Should -Throw
        }
    }

    Context 'Version' {
        It 'reads build <Build> as <Release>' -ForEach @(
            @{ Build = '17763'; Release = '2019' }
            @{ Build = '20348'; Release = '2022' }
            @{ Build = '26100'; Release = '2025' }
            @{ Build = '30000'; Release = '30000' }
        ) {
            $global:PlexusTestOs.BuildNumber = $Build
            Get-PlexusRelease $global:PlexusTestOs | Should -BeExactly $Release
        }

        It 'sends <Expected> in health and posture when the revision is <Why>' -ForEach @(
            @{ Why = 'available'; Fail = @(); Revision = [int]2227; Expected = '10.0.20348.2227' }
            @{ Why = 'unreadable'; Fail = @('Revision'); Revision = [int]2227; Expected = '10.0.20348' }
            @{ Why = 'missing'; Fail = @(); Revision = $null; Expected = '10.0.20348' }
            @{ Why = 'not a number'; Fail = @(); Revision = 'x'; Expected = '10.0.20348' }
        ) {
            $global:PlexusTestFail = $Fail
            $global:PlexusTestRevision = $Revision
            (New-PlexusHealthReport -Settings $Settings).kernel | Should -BeExactly $Expected
            $report = New-PlexusPostureReport -Settings $Settings
            $report.kernel | Should -BeExactly $Expected
            $report.packages.status | Should -BeExactly 'ok'
        }
    }

    Context 'Volumes' {
        It 'reports each configured local volume under its configured name' {
            $mounts = Get-PlexusVolumePercents -Volumes 'c:', 'D:\Data'
            $mounts['c:'] | Should -Be 54.5
            $mounts['D:\Data'] | Should -Be 87.5
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusCim -ParameterFilter {
                $ClassName -eq 'Win32_Volume' -and $Filter -eq 'DriveType=3'
            }
        }

        It 'sends <Name> as unknown, never as 0 percent: <Why>' -ForEach @(
            @{ Name = 'E:'; Why = 'absent' }
            @{ Name = 'F:'; Why = 'locked' }
            @{ Name = 'G:'; Why = 'no size' }
        ) {
            $mounts = Get-PlexusVolumePercents -Volumes $Name
            $mounts.Contains($Name) | Should -BeTrue
            $mounts[$Name] | Should -Be $null
        }

        It 'sends every volume as unknown when the read fails' {
            $global:PlexusTestFail = @('Win32_Volume')
            $mounts = Get-PlexusVolumePercents -Volumes 'C:', 'D:\Data'
            $mounts.Count | Should -Be 2
            $mounts['C:'] | Should -Be $null
            $mounts['D:\Data'] | Should -Be $null
        }
    }

    Context 'Services' {
        It 'turns <State> into <Sent>' -ForEach @(
            @{ State = 'Running'; Sent = 'active' }
            @{ State = 'Stopped'; Sent = 'inactive' }
            @{ State = 'Start Pending'; Sent = 'start-pending' }
            @{ State = 'Stop Pending'; Sent = 'stop-pending' }
            @{ State = 'Continue Pending'; Sent = 'continue-pending' }
            @{ State = 'Pause Pending'; Sent = 'pause-pending' }
            @{ State = 'Paused'; Sent = 'paused' }
            @{ State = 'Unknown'; Sent = 'unknown' }
            @{ State = 'Something new'; Sent = 'unknown' }
            @{ State = ''; Sent = 'unknown' }
        ) {
            ConvertTo-PlexusServiceState $State | Should -BeExactly $Sent
        }

        It 'reads the named services and tells not installed from not readable' {
            $states = Get-PlexusServiceStates -Services $Settings.services
            $states['W32Time'] | Should -BeExactly 'active'
            $states['Dnscache'] | Should -BeExactly 'inactive'
            $states['Spooler'] | Should -BeExactly 'paused'
            $states['Ghost'] | Should -BeExactly 'missing'
            $states['Hidden'] | Should -BeExactly 'unknown'
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusCim -Times 1 -Exactly -ParameterFilter {
                $ClassName -eq 'Win32_Service' -and
                $Filter -eq "Name='W32Time' OR Name='Dnscache' OR Name='Spooler' OR Name='Ghost' OR Name='Hidden'"
            }
        }

        It 'sends every service as unknown when the read fails' {
            $global:PlexusTestFail = @('Win32_Service')
            $states = Get-PlexusServiceStates -Services 'W32Time', 'Ghost'
            $states['W32Time'] | Should -BeExactly 'unknown'
            $states['Ghost'] | Should -BeExactly 'unknown'
        }

        It 'does not call a service missing when the list of installed services cannot be read' {
            $global:PlexusTestFail = @('Registry')
            $states = Get-PlexusServiceStates -Services 'W32Time', 'Ghost'
            $states['W32Time'] | Should -BeExactly 'active'
            $states['Ghost'] | Should -BeExactly 'unknown'
        }

        It 'keeps a name that could change the query out of it' {
            $states = Get-PlexusServiceStates -Services "W32Time' OR Name LIKE '%"
            $states[0] | Should -BeExactly 'unknown'
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusCim -Times 0 -Exactly
        }
    }

    Context 'Windows storage' {
        It 'reports <Expected> for physical disks, pools and virtual disks' -ForEach @(
            @{ Health = 0; Expected = 'healthy' }
            @{ Health = 1; Expected = 'degraded' }
            @{ Health = 2; Expected = 'failed' }
            @{ Health = 5; Expected = 'unknown' }
            @{ Health = $null; Expected = 'unknown' }
            @{ Health = 99; Expected = 'unknown' }
        ) {
            foreach ($rows in $global:PlexusTestStorage.Values) { $rows[0].HealthStatus = $Health }
            $storage = (New-PlexusHealthReport -Settings $Settings).storage.windows
            foreach ($kind in 'physical_disks', 'pools', 'virtual_disks') {
                $storage[$kind].items[0].health | Should -BeExactly $Expected
            }
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusCim -ParameterFilter {
                $Namespace -eq 'root\Microsoft\Windows\Storage' -and $ClassName -eq 'MSFT_StoragePool' -and
                $Filter -eq 'IsPrimordial = FALSE'
            }
        }

        It 'uses all operational codes and keeps a disk with no health field' {
            $global:PlexusTestStorage.MSFT_PhysicalDisk = @(
                [pscustomobject]@{ FriendlyName = 'A'; OperationalStatus = @(2); SerialNumber = 'not-sent' }
                [pscustomobject]@{ FriendlyName = 'B'; HealthStatus = 0; OperationalStatus = @(2, 5) }
                [pscustomobject]@{ FriendlyName = 'C'; HealthStatus = 0; OperationalStatus = @(13) }
                [pscustomobject]@{ FriendlyName = 'D'; HealthStatus = 5; OperationalStatus = @(53252) }
                [pscustomobject]@{ FriendlyName = 'E'; HealthStatus = 1; OperationalStatus = @(3, 53272) }
            )
            $global:PlexusTestStorage.MSFT_StoragePool[0].OperationalStatus = @(2, 3)
            $global:PlexusTestStorage.MSFT_StoragePool[0].IsReadOnly = $true
            $global:PlexusTestStorage.MSFT_VirtualDisk[0].OperationalStatus = @(53284)
            $storage = (New-PlexusHealthReport -Settings $Settings).storage.windows
            $storage.physical_disks.items.name | Should -Be @('B', 'D', 'E', 'A', 'C')
            $storage.physical_disks.items.health | Should -Be @('failed', 'failed', 'failed', 'unknown', 'unknown')
            $storage.pools.items[0].health | Should -BeExactly 'degraded'
            $storage.pools.items[0].read_only | Should -BeTrue
            $storage.virtual_disks.items[0].health | Should -BeExactly 'failed'
            ConvertTo-PlexusJson $storage | Should -Not -Match 'not-sent'
        }

        It 'reads a vendor operational code only for the kind that documents it' {
            # 53252 Failed Media (physical disk), 53249 Incomplete (pool),
            # 53251 Incomplete and 53284 No Redundancy (virtual disk).
            $global:PlexusTestStorage.MSFT_PhysicalDisk = @(
                [pscustomobject]@{ FriendlyName = 'A'; HealthStatus = 0; OperationalStatus = @(2, 53252) }
                [pscustomobject]@{ FriendlyName = 'B'; HealthStatus = 1; OperationalStatus = @(53284) }
                [pscustomobject]@{ FriendlyName = 'C'; HealthStatus = 0; OperationalStatus = @(2, 53251) }
            )
            $global:PlexusTestStorage.MSFT_StoragePool = @(
                [pscustomobject]@{ FriendlyName = 'A'; HealthStatus = 0; OperationalStatus = @(2, 53249) }
                [pscustomobject]@{ FriendlyName = 'B'; HealthStatus = 0; OperationalStatus = @(2, 32769) }
                [pscustomobject]@{ FriendlyName = 'C'; HealthStatus = 1; OperationalStatus = @(53252) }
            )
            $global:PlexusTestStorage.MSFT_VirtualDisk = @(
                [pscustomobject]@{ FriendlyName = 'A'; HealthStatus = 0; OperationalStatus = @(2, 53284) }
                [pscustomobject]@{ FriendlyName = 'B'; HealthStatus = 0; OperationalStatus = @(2, 53251) }
                [pscustomobject]@{ FriendlyName = 'C'; HealthStatus = 1; OperationalStatus = @(53272) }
            )
            $storage = (New-PlexusHealthReport -Settings $Settings).storage.windows
            $health = @{}
            foreach ($kind in 'physical_disks', 'pools', 'virtual_disks') {
                foreach ($item in $storage[$kind].items) { $health["$kind $($item.name)"] = $item.health }
                $health["$kind A"] | Should -BeExactly 'failed' -Because "$kind A has its own kind's failure code"
            }
            # Another kind's code changes nothing: the health field decides.
            $health['physical_disks B'] | Should -BeExactly 'degraded'
            $health['physical_disks C'] | Should -BeExactly 'unknown'
            $health['pools B'] | Should -BeExactly 'degraded'
            $health['pools C'] | Should -BeExactly 'degraded'
            $health['virtual_disks B'] | Should -BeExactly 'degraded'
            $health['virtual_disks C'] | Should -BeExactly 'degraded'
        }

        It 'distinguishes an inaccessible check from an empty one and keeps the other readings' {
            $global:PlexusTestFail = @('MSFT_StoragePool')
            $global:PlexusTestStorage.MSFT_PhysicalDisk[0].HealthStatus = 2
            $global:PlexusTestStorage.MSFT_VirtualDisk = @()
            $report = New-PlexusHealthReport -Settings $Settings
            $report.storage.windows.physical_disks.items[0].health | Should -BeExactly 'failed'
            $report.storage.windows.pools.status | Should -BeExactly 'error'
            (ConvertTo-PlexusJson $report.storage.windows.virtual_disks) | Should -BeExactly '{"status":"ok","total":0,"items":[]}'
            $report.memory_percent | Should -Be 61.3
        }

        It 'prioritises faults beyond each detail limit and bounds the name' {
            foreach ($class in @($global:PlexusTestStorage.Keys)) {
                $global:PlexusTestStorage[$class] = @([pscustomobject]@{ FriendlyName = 'Good'; HealthStatus = 0 }) * 32
                $global:PlexusTestStorage[$class] += [pscustomobject]@{ FriendlyName = 'x' * 210; HealthStatus = 2 }
            }
            $storage = (New-PlexusHealthReport -Settings $Settings).storage.windows
            $storage.physical_disks.items.Count | Should -Be 16
            $storage.pools.items.Count | Should -Be 32
            $storage.virtual_disks.items.Count | Should -Be 32
            foreach ($check in $storage.Values) {
                $check.total | Should -Be 33
                $check.items[0].health | Should -BeExactly 'failed'
                $check.items[0].name.Length | Should -Be 200
            }
        }
    }

    Context 'Hyper-V report' {
        BeforeEach {
            $web = '11111111-AAAA-4BBB-8CCC-000000000001'
            $files = '11111111-AAAA-4BBB-8CCC-000000000003'
            $part = {
                param($Group, $Part)
                [pscustomobject]@{
                    GroupComponent = [pscustomobject]@{ InstanceID = $Group }
                    PartComponent  = [pscustomobject]@{ InstanceID = $Part }
                }
            }
            $disk = 'Microsoft:Hyper-V:Virtual Hard Disk'
            # One node of a failover cluster: itself, a running machine with a
            # checkpoint and a machine that is switched off.
            $csv = '\\?\Volume{44444444-aaaa-4bbb-8ccc-000000000001}\'
            $global:PlexusTestVolumes += [pscustomobject]@{
                DeviceID = $csv; Name = 'C:\ClusterStorage\Blue\'; Capacity = [uint64]1000000000000; FreeSpace = [uint64]250000000000
            }
            $global:PlexusTestHyperV = @{
                Msvm_ComputerSystem = @(
                    [pscustomobject]@{ Name = 'HV-NODE-01'; ElementName = 'HV-NODE-01'; EnabledState = [uint16]2; HealthState = [uint16]5; OperationalStatus = @([uint16]2) }
                    [pscustomobject]@{ Name = $files; ElementName = 'files-01'; EnabledState = [uint16]3; HealthState = [uint16]5; OperationalStatus = @([uint16]2) }
                    [pscustomobject]@{ Name = $web; ElementName = 'web-01'; EnabledState = [uint16]2; HealthState = [uint16]5; OperationalStatus = @([uint16]2) }
                )
                # What the running machine uses: four virtual processors (a mean
                # load of 25%) and 8192 blocks of 1 MiB of assigned memory.
                Msvm_Processor = @(
                    [pscustomobject]@{ SystemName = $web; LoadPercentage = [uint16]10 }
                    [pscustomobject]@{ SystemName = $web; LoadPercentage = [uint16]20 }
                    [pscustomobject]@{ SystemName = $web; LoadPercentage = [uint16]30 }
                    [pscustomobject]@{ SystemName = $web; LoadPercentage = [uint16]40 }
                )
                Msvm_Memory = @(
                    [pscustomobject]@{ SystemName = $web; BlockSize = [uint64]1048576; NumberOfBlocks = [uint64]8192 }
                )
                Msvm_VirtualSystemSettingData = @(
                    [pscustomobject]@{ InstanceID = 'set-web'; VirtualSystemIdentifier = $web; VirtualSystemType = 'Microsoft:Hyper-V:System:Realized' }
                    [pscustomobject]@{ InstanceID = 'set-web-checkpoint'; VirtualSystemIdentifier = $web; VirtualSystemType = 'Microsoft:Hyper-V:Snapshot:Realized' }
                    [pscustomobject]@{ InstanceID = 'set-files'; VirtualSystemIdentifier = $files; VirtualSystemType = 'Microsoft:Hyper-V:System:Realized' }
                )
                Msvm_VirtualSystemSettingDataComponent = @(
                    (& $part 'set-web' 'cpu-web'), (& $part 'set-web' 'mem-web'), (& $part 'set-web' 'disk-web'),
                    (& $part 'set-web' 'dvd-web'), (& $part 'set-web' 'nic-web-1'),
                    # The checkpoint has its own copies: they are not the machine's.
                    (& $part 'set-web-checkpoint' 'cpu-web-checkpoint'), (& $part 'set-web-checkpoint' 'disk-web-checkpoint'),
                    (& $part 'set-files' 'cpu-files'), (& $part 'set-files' 'mem-files'), (& $part 'set-files' 'disk-files'),
                    (& $part 'set-files' 'nic-files-1')
                )
                Msvm_ProcessorSettingData = @(
                    [pscustomobject]@{ InstanceID = 'cpu-web'; VirtualQuantity = [uint64]4 }
                    [pscustomobject]@{ InstanceID = 'cpu-web-checkpoint'; VirtualQuantity = [uint64]8 }
                    [pscustomobject]@{ InstanceID = 'cpu-files'; VirtualQuantity = [uint64]2 }
                )
                Msvm_MemorySettingData = @(
                    [pscustomobject]@{ InstanceID = 'mem-web'; VirtualQuantity = [uint64]8192; AllocationUnits = 'byte * 2^20'; DynamicMemoryEnabled = $false }
                    [pscustomobject]@{ InstanceID = 'mem-files'; VirtualQuantity = [uint64]4096; AllocationUnits = 'byte * 2^20'; DynamicMemoryEnabled = $true }
                )
                Msvm_StorageAllocationSettingData = @(
                    # 167772160 blocks of 512 bytes are 80 GiB.
                    [pscustomobject]@{ InstanceID = 'disk-web'; ResourceType = [uint16]31; ResourceSubType = $disk; VirtualQuantity = [uint64]167772160; VirtualResourceBlockSize = [uint64]512 }
                    [pscustomobject]@{ InstanceID = 'disk-web-checkpoint'; ResourceType = [uint16]31; ResourceSubType = $disk; VirtualQuantity = [uint64]167772160; VirtualResourceBlockSize = [uint64]512 }
                    [pscustomobject]@{ InstanceID = 'dvd-web'; ResourceType = [uint16]16; ResourceSubType = 'Microsoft:Hyper-V:Virtual CD/DVD Disk'; VirtualQuantity = $null; VirtualResourceBlockSize = $null }
                    # A block size of 1: the provider does not give this disk's size.
                    [pscustomobject]@{ InstanceID = 'disk-files'; ResourceType = [uint16]31; ResourceSubType = $disk; VirtualQuantity = [uint64]1; VirtualResourceBlockSize = [uint64]1 }
                )
                Msvm_SyntheticEthernetPortSettingData = @(
                    [pscustomobject]@{ InstanceID = 'nic-web-1'; ElementName = 'Network Adapter'; Address = '00155D000101' }
                    [pscustomobject]@{ InstanceID = 'nic-files-1'; ElementName = 'Network Adapter'; Address = $null }
                )
                Msvm_EmulatedEthernetPortSettingData = @()
                Msvm_SettingDataComponent = @((& $part 'nic-web-1' 'guest-web-1'))
                Msvm_GuestNetworkAdapterConfiguration = @(
                    [pscustomobject]@{ InstanceID = 'guest-web-1'; IPAddresses = @('192.0.2.121', '2001:db8:20::121'); Subnets = @('255.255.255.0', '/64') }
                )
                Msvm_VirtualEthernetSwitch = @(
                    [pscustomobject]@{ Name = '33333333-AAAA-4BBB-8CCC-000000000001'; ElementName = 'External'; HealthState = [uint16]5 }
                )
                MSCluster_Cluster = @([pscustomobject]@{ Name = 'hv-prod' })
                MSCluster_ClusterSharedVolume = @([pscustomobject]@{
                    Name = 'C:\ClusterStorage\Blue'; VolumeName = $csv; FaultState = [uint32]0
                })
                MSCluster_Node = @(
                    [pscustomobject]@{ Name = 'HV-NODE-02'; State = [uint32]1 }
                    [pscustomobject]@{ Name = 'HV-NODE-01'; State = [uint32]0 }
                )
                Win32_PerfRawData_HvStats_HyperVHypervisor = @([pscustomobject]@{ Partitions = [uint64]1 })
            }
        }

        It 'is the report the Plexus server accepts (tests/test_hyperv_virtualization.py reads the same file)' {
            $expected = Get-Content -LiteralPath $VirtualizationFixturePath -Raw | ConvertFrom-Json | ConvertTo-Json -Depth 10 -Compress
            ConvertTo-PlexusJson (New-PlexusVirtualizationReport) | Should -BeExactly $expected
        }

        It 'reads the provider of this server only, and never a remote one' {
            $null = New-PlexusVirtualizationReport
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusCim -Times 0 -Exactly -ParameterFilter {
                $Namespace -and $Namespace -notin 'root\virtualization\v2', 'root\MSCluster'
            }
        }

        It 'lists a machine once whatever checkpoints it has, with its own settings' {
            $rows = (Get-PlexusHyperV).machines.rows
            @($rows | ForEach-Object { $_.name }) | Should -Be @('web-01', 'files-01')
            $rows[0].vcpus | Should -Be 4
            $rows[0].disks | Should -Be 1
        }

        It 'lists a server on its own without a failover cluster' {
            $global:PlexusTestFail = @('MSCluster_Cluster')
            $global:PlexusTestAbsent = $true
            $hyperv = Get-PlexusHyperV
            $hyperv.status | Should -BeExactly 'ok'
            $hyperv.cluster.status | Should -BeExactly 'absent'
            $hyperv.machines.rows.Count | Should -Be 2
        }

        It 'reports only local volumes holding current VM settings or virtual disks, preferring folder mounts' {
            $global:PlexusTestFail = @('MSCluster_Cluster')
            $global:PlexusTestAbsent = $true
            $global:PlexusTestVolumes = @(
                [pscustomobject]@{ Name = 'C:\'; DeviceID = 'boot'; Capacity = 500; FreeSpace = 200 }
                [pscustomobject]@{ Name = 'C:\Guests\'; DeviceID = 'guests'; Capacity = 500; FreeSpace = 0 }
                [pscustomobject]@{ Name = 'D:\'; DeviceID = 'images'; Capacity = 1000; FreeSpace = $null }
                [pscustomobject]@{ Name = 'E:\'; DeviceID = 'unused'; Capacity = 500; FreeSpace = 200 }
            )
            $hv = $global:PlexusTestHyperV
            foreach ($settings in $hv.Msvm_VirtualSystemSettingData) {
                $settings | Add-Member NoteProperty ConfigurationDataRoot 'c:\guests\settings'
            }
            $hv.Msvm_StorageAllocationSettingData[0] | Add-Member NoteProperty HostResource @('D:\VM\example.vhdx')
            $hv.Msvm_StorageAllocationSettingData[1] | Add-Member NoteProperty HostResource @('E:\snapshot.avhdx')
            $hv.Msvm_StorageAllocationSettingData[3] | Add-Member NoteProperty HostResource @('\\files.example.com\vm\files.vhdx')
            $storage = (Get-PlexusHyperV).storage
            $storage.rows.id | Should -Be @('guests', 'images')
            $storage.rows[0].free_bytes | Should -Be 0
            $storage.rows[1].free_bytes | Should -BeNullOrEmpty
            $storage.rows[1].state | Should -BeExactly 'unknown'
            ConvertTo-PlexusJson $storage | Should -Not -Match 'vhdx|avhdx|example.com'
        }

        It 'uses the same shared volume identity with only a mount match and skips an unidentified volume' {
            $original = (Get-PlexusHyperV).storage.rows[0]
            $global:PlexusTestHyperV.MSCluster_ClusterSharedVolume[0].VolumeName = $null
            $matched = (Get-PlexusHyperV).storage
            $matched.rows[0].id | Should -BeExactly $original.id
            $matched.rows[0].free_bytes | Should -Be $original.free_bytes
            $global:PlexusTestFail = @('Win32_Volume')
            $unidentified = (Get-PlexusHyperV).storage
            $unidentified.status | Should -BeExactly 'partial'
            $unidentified.rows.Count | Should -Be 0
        }

        It 'keeps shared volume state when space cannot be read and keeps machines when the volume list fails' {
            $global:PlexusTestFail = @('Win32_Volume')
            $global:PlexusTestHyperV.MSCluster_ClusterSharedVolume[0].FaultState = [uint32]1
            $volume = (Get-PlexusHyperV).storage.rows[0]
            $volume.state | Should -BeExactly 'redirected'
            $volume.capacity_bytes | Should -BeNullOrEmpty
            $volume.free_bytes | Should -BeNullOrEmpty
            $global:PlexusTestFail = @('MSCluster_ClusterSharedVolume')
            $report = Get-PlexusHyperV
            $report.storage.status | Should -BeExactly 'failed'
            $report.machines.rows.Count | Should -Be 2
            $report.cluster.status | Should -BeExactly 'ok'
        }

        It 'says the failover cluster was not read, never that there is none, when its read is refused' {
            $global:PlexusTestFail = @('MSCluster_Node')
            $hyperv = Get-PlexusHyperV
            $hyperv.cluster.status | Should -BeExactly 'failed'
            $hyperv.cluster.Contains('name') | Should -BeFalse
            $hyperv.machines.status | Should -BeExactly 'ok'
        }

        It 'tells a machine that <Why> as <State>' -ForEach @(
            @{ Why = 'runs'; Code = 2; State = 'running' }
            @{ Why = 'is off'; Code = 3; State = 'off' }
            @{ Why = 'is saved'; Code = 6; State = 'saved' }
            @{ Why = 'is paused'; Code = 9; State = 'paused' }
            @{ Why = 'is starting'; Code = 10; State = 'other' }
            @{ Why = 'is shutting down'; Code = 4; State = 'other' }
            @{ Why = 'has no state'; Code = $null; State = 'other' }
        ) {
            $global:PlexusTestHyperV.Msvm_ComputerSystem[2].EnabledState = $Code
            (Get-PlexusHyperV).machines.rows[0].state | Should -BeExactly $State
        }

        It 'tells a machine whose health is <Why> as <Health>' -ForEach @(
            @{ Why = 'good'; Code = 5; Health = 'ok' }
            @{ Why = 'degraded'; Code = 10; Health = 'degraded' }
            @{ Why = 'a major failure'; Code = 20; Health = 'failed' }
            @{ Why = 'a critical failure'; Code = 25; Health = 'failed' }
            @{ Why = 'not given'; Code = $null; Health = 'unknown' }
            @{ Why = 'a value the provider does not document'; Code = 99; Health = 'unknown' }
        ) {
            $global:PlexusTestHyperV.Msvm_ComputerSystem[2].HealthState = $Code
            (Get-PlexusHyperV).machines.rows[0].health | Should -BeExactly $Health
        }

        It 'sends what a running machine uses, and nothing for one that does not run' {
            $rows = (Get-PlexusHyperV).machines.rows
            $rows[0].cpu_percent | Should -Be 25
            $rows[0].memory_assigned_mb | Should -Be 8192
            $rows[1].cpu_percent | Should -BeNullOrEmpty
            $rows[1].memory_assigned_mb | Should -BeNullOrEmpty
            # Hyper-V still lists the devices of a machine that was switched off a moment ago.
            $global:PlexusTestHyperV.Msvm_ComputerSystem[2].EnabledState = [uint16]3
            $rows = (Get-PlexusHyperV).machines.rows
            $rows[0].cpu_percent | Should -BeNullOrEmpty
            $rows[0].memory_assigned_mb | Should -BeNullOrEmpty
        }

        It 'sends a use it cannot read as unknown, never as zero, and still lists the machines' {
            # A processor without a load, and two memory devices whose sizes are not known to add up.
            $global:PlexusTestHyperV.Msvm_Processor[1].LoadPercentage = $null
            $global:PlexusTestHyperV.Msvm_Memory += [pscustomobject]@{
                SystemName = $global:PlexusTestHyperV.Msvm_Memory[0].SystemName; BlockSize = [uint64]1048576; NumberOfBlocks = [uint64]1024
            }
            $rows = (Get-PlexusHyperV).machines.rows
            $rows[0].cpu_percent | Should -BeNullOrEmpty
            $rows[0].memory_assigned_mb | Should -BeNullOrEmpty
            $rows[0].state | Should -BeExactly 'running'
        }

        It 'keeps the machines and their health when the use cannot be read at all' {
            $global:PlexusTestFail = @('Msvm_Processor', 'Msvm_Memory')
            $hyperv = Get-PlexusHyperV
            $hyperv.machines.status | Should -BeExactly 'ok'
            $hyperv.machines.rows[0].health | Should -BeExactly 'ok'
            $hyperv.machines.rows[0].cpu_percent | Should -BeNullOrEmpty
            $hyperv.machines.rows[0].memory_assigned_mb | Should -BeNullOrEmpty
        }

        It 'marks a machine that is being moved and names no destination' {
            $global:PlexusTestHyperV.Msvm_ComputerSystem[2].OperationalStatus = @([uint16]2, [uint16]32774)
            $rows = (Get-PlexusHyperV).machines.rows
            $rows[0].migrating | Should -BeTrue
            $rows[1].migrating | Should -BeFalse
        }

        It 'says a server without the Hyper-V role has none, and sends no section' {
            $global:PlexusTestFail = @('Msvm_ComputerSystem')
            $global:PlexusTestAbsent = $true
            ConvertTo-PlexusJson (New-PlexusVirtualizationReport) |
                Should -BeExactly '{"schema_version":1,"kind":"virtualization","distro":"windows","hyperv":{"status":"absent"}}'
        }

        It 'says the role was not read, never that it is absent or empty, when the read is refused' {
            $global:PlexusTestFail = @('Msvm_ComputerSystem')
            ConvertTo-PlexusJson (New-PlexusVirtualizationReport) |
                Should -BeExactly '{"schema_version":1,"kind":"virtualization","distro":"windows","hyperv":{"status":"failed"}}'
        }

        It 'trusts nothing from a provider that does not show the server itself' {
            $global:PlexusTestHyperV.Msvm_ComputerSystem = @($global:PlexusTestHyperV.Msvm_ComputerSystem | Select-Object -Skip 1)
            (Get-PlexusHyperV).status | Should -BeExactly 'failed'
        }

        It 'lists no machine as a true answer only when the hypervisor runs none' {
            $global:PlexusTestHyperV.Msvm_ComputerSystem = @($global:PlexusTestHyperV.Msvm_ComputerSystem[0])
            $empty = Get-PlexusHyperV
            $empty.machines.status | Should -BeExactly 'ok'
            (ConvertTo-PlexusJson $empty) | Should -BeLike '*"machines":{"status":"ok","rows":`[`]}*'

            # Machines run that this account is not shown: the empty list is not the truth.
            $global:PlexusTestHyperV.Win32_PerfRawData_HvStats_HyperVHypervisor[0].Partitions = [uint64]3
            $hidden = Get-PlexusHyperV
            $hidden.machines.status | Should -BeExactly 'failed'
            $hidden.machines.Contains('rows') | Should -BeFalse

            $global:PlexusTestFail = @('Win32_PerfRawData_HvStats_HyperVHypervisor')
            (Get-PlexusHyperV).machines.status | Should -BeExactly 'failed'
        }

        It 'lists no machine at all when a part of the read fails, and still reads the rest' {
            $global:PlexusTestFail = @('Msvm_VirtualSystemSettingDataComponent')
            $hyperv = Get-PlexusHyperV
            $hyperv.status | Should -BeExactly 'ok'
            $hyperv.machines.status | Should -BeExactly 'failed'
            $hyperv.switches.rows.Count | Should -Be 1
            $hyperv.cluster.name | Should -BeExactly 'hv-prod'
        }

        It 'sends a size it cannot join to one machine as unknown, never as a guess' {
            # A disk no settings claim could be any machine's: no capacity is known then.
            $global:PlexusTestHyperV.Msvm_StorageAllocationSettingData += [pscustomobject]@{
                InstanceID = 'disk-stray'; ResourceType = [uint16]31; ResourceSubType = 'Microsoft:Hyper-V:Virtual Hard Disk'
                VirtualQuantity = [uint64]10; VirtualResourceBlockSize = [uint64]512
            }
            # Memory in a unit that is not megabytes, and two processor settings for one machine.
            $global:PlexusTestHyperV.Msvm_MemorySettingData[0].AllocationUnits = 'byte'
            $global:PlexusTestHyperV.Msvm_ProcessorSettingData += [pscustomobject]@{ InstanceID = 'cpu-files-2'; VirtualQuantity = [uint64]4 }
            $global:PlexusTestHyperV.Msvm_VirtualSystemSettingDataComponent += [pscustomobject]@{
                GroupComponent = [pscustomobject]@{ InstanceID = 'set-files' }; PartComponent = [pscustomobject]@{ InstanceID = 'cpu-files-2' }
            }
            $rows = (Get-PlexusHyperV).machines.rows
            $rows[0].disk_bytes | Should -BeNullOrEmpty
            $rows[0].memory_mb | Should -BeNullOrEmpty
            $rows[0].vcpus | Should -Be 4
            $rows[1].vcpus | Should -BeNullOrEmpty
        }

        It 'sends guest addresses only as the guest lists them, and none it cannot bound' {
            $global:PlexusTestHyperV.Msvm_GuestNetworkAdapterConfiguration[0].IPAddresses = @(1..17 | ForEach-Object { "192.0.2.$_" })
            $adapter = (Get-PlexusHyperV).machines.rows[0].adapters[0]
            $adapter.Contains('ip_addresses') | Should -BeFalse
            $adapter.mac | Should -BeExactly '00155D000101'
        }

        It 'reports a switch by the health the provider gives it' {
            $global:PlexusTestHyperV.Msvm_VirtualEthernetSwitch += [pscustomobject]@{ Name = '33333333-AAAA-4BBB-8CCC-000000000002'; ElementName = 'Internal'; HealthState = [uint16]25 }
            $global:PlexusTestHyperV.Msvm_VirtualEthernetSwitch += [pscustomobject]@{ Name = '33333333-AAAA-4BBB-8CCC-000000000003'; ElementName = 'Lab'; HealthState = $null }
            @((Get-PlexusHyperV).switches.rows | ForEach-Object { $_.health }) | Should -Be @('ok', 'failed', 'unknown')

            $global:PlexusTestFail = @('Msvm_VirtualEthernetSwitch')
            (Get-PlexusHyperV).switches.status | Should -BeExactly 'failed'
        }

        It 'logs the kind of error and never its text' {
            $global:PlexusTestFail = @('Msvm_ComputerSystem')
            $null = Get-PlexusHyperV
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 1 -Exactly -ParameterFilter {
                $Message -eq 'Hyper-V read failed (UnauthorizedAccessException)'
            }
        }

        Context 'sent by the service' {
            BeforeEach {
                Mock -ModuleName PlexusServerAgent Read-PlexusAgentConfig {
                    [pscustomobject]@{ server = 'https://plexus.example.net'; services = @('W32Time'); volumes = @('C:') }
                }
                Mock -ModuleName PlexusServerAgent Read-PlexusAgentToken { 'plx_srv_' + ('a' * 43) }
            }

            It 'sends one virtualization report when asked for one' {
                Invoke-PlexusServerAgent -Kind virtualization -ConfigDirectory $TestDrive | Should -Be 0
                Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 1 -Exactly -ParameterFilter {
                    [System.Text.Encoding]::UTF8.GetString($Body) -like '{"schema_version":1,"kind":"virtualization","distro":"windows","hyperv":{"status":"ok",*'
                }
            }

            It 'ends with 1 when the Plexus server is older than the agent and refuses the report' {
                $global:PlexusTestStatus = 422
                Invoke-PlexusServerAgent -Kind virtualization -ConfigDirectory $TestDrive | Should -Be 1
            }

            It 'sends a virtualization report every 5 minutes when asked to keep running' {
                $code = Invoke-PlexusServerAgent -Kind virtualization -ConfigDirectory $TestDrive -Repeat -MaxRuns 2
                $code | Should -Be 0
                Should -Invoke -ModuleName PlexusServerAgent Start-Sleep -Times 1 -Exactly -ParameterFilter {
                    $Seconds -ge 290 -and $Seconds -le 300
                }
            }

            It 'puts no machine into a health or a posture report' {
                (ConvertTo-PlexusJson (New-PlexusHealthReport -Settings $Settings)) | Should -Not -BeLike '*hyperv*'
                (ConvertTo-PlexusJson (New-PlexusPostureReport -Settings $Settings)) | Should -Not -BeLike '*hyperv*'
            }
        }
    }

    Context 'Health report' {
        It 'is the report the Plexus server accepts (tests/test_server_agents.py posts the same file)' {
            $expected = Get-Content -LiteralPath $FixturePath -Raw | ConvertFrom-Json | ConvertTo-Json -Depth 8 -Compress
            ConvertTo-PlexusJson (New-PlexusHealthReport -Settings $Settings) | Should -BeExactly $expected
        }

        It 'keeps empty lists as objects' {
            $empty = [pscustomobject]@{ server = $Settings.server; services = @(); volumes = @() }
            $json = ConvertTo-PlexusJson (New-PlexusHealthReport -Settings $empty)
            $json | Should -BeLike '*"mounts":{}*'
            $json | Should -BeLike '*"services":{}*'
        }

        It 'sends cpu as unknown when the processor read fails, and still sends the rest' {
            $global:PlexusTestFail = @('Win32_PerfRawData_PerfOS_Processor')
            $report = New-PlexusHealthReport -Settings $Settings
            $report.cpu_percent | Should -Be $null
            $report.memory_percent | Should -Be 61.3
            $report.uptime_seconds | Should -Be 216000
            $report.mounts['C:'] | Should -Be 54.5
            $report.services['W32Time'] | Should -BeExactly 'active'
            (ConvertTo-PlexusJson $report) | Should -BeLike '*"cpu_percent":null*'
        }

        It 'sends memory, uptime and the version as unknown when the system read fails' {
            $global:PlexusTestFail = @('Win32_OperatingSystem')
            $report = New-PlexusHealthReport -Settings $Settings
            $report.memory_percent | Should -Be $null
            $report.uptime_seconds | Should -Be $null
            $report.release | Should -BeExactly 'unknown'
            $report.kernel | Should -BeExactly 'unknown'
            $report.cpu_percent | Should -Be 42.5
        }

        It 'sends nothing as healthy when every read fails' {
            $global:PlexusTestFail = @(
                'Win32_PerfRawData_PerfOS_Processor', 'Win32_OperatingSystem', 'Win32_Volume', 'Win32_Service', 'Registry',
                'MSFT_PhysicalDisk', 'MSFT_StoragePool', 'MSFT_VirtualDisk'
            )
            $report = New-PlexusHealthReport -Settings $Settings
            $report.cpu_percent | Should -Be $null
            $report.memory_percent | Should -Be $null
            $report.uptime_seconds | Should -Be $null
            @($report.mounts.Values | Where-Object { $null -ne $_ }).Count | Should -Be 0
            @($report.services.Values | Where-Object { $_ -ne 'unknown' }).Count | Should -Be 0
            foreach ($check in $report.storage.windows.Values) { $check.status | Should -BeExactly 'error' }
        }

        It 'logs the kind of error and never its text' {
            $global:PlexusTestFail = @('Win32_Volume')
            $null = New-PlexusHealthReport -Settings $Settings
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 1 -Exactly -ParameterFilter {
                $Message -like '*UnauthorizedAccessException*'
            }
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 0 -Exactly -ParameterFilter {
                $Message -like '*secret detail*'
            }
        }
    }

    Context 'Security posture' {
        It 'is the report the Plexus server accepts (tests/test_server_agents.py posts the same file)' {
            $expected = (Get-Content -LiteralPath $PostureFixturePath -Raw).Trim()
            ConvertTo-PlexusJson (New-PlexusPostureReport -Settings $Settings) | Should -BeExactly $expected
        }

        It 'reports automatic installation as <Configured> for notification level <Level> even if the search fails' -ForEach @(
            @{ Level = 0; Configured = $false }
            @{ Level = 1; Configured = $false }
            @{ Level = 2; Configured = $false }
            @{ Level = 3; Configured = $false }
            @{ Level = 4; Configured = $true }
        ) {
            $global:PlexusTestNotificationLevel = $Level
            $global:PlexusTestFail = @('Updates')
            $report = New-PlexusPostureReport -Settings $Settings
            $report.updates.status | Should -BeExactly 'error'
            $report.unattended.status | Should -BeExactly 'ok'
            $report.unattended.configured | Should -BeOfType [bool]
            $report.unattended.configured | Should -Be $Configured
        }

        It 'leaves automatic installation unknown for <Why> without losing pending updates' -ForEach @(
            @{ Why = 'a missing level'; Level = $null }
            @{ Why = 'a negative level'; Level = -1 }
            @{ Why = 'a new level'; Level = 5 }
            @{ Why = 'a string'; Level = '4' }
            @{ Why = 'a boolean'; Level = $false }
            @{ Why = 'a fractional number'; Level = 3.9 }
        ) {
            $global:PlexusTestNotificationLevel = $Level
            $report = New-PlexusPostureReport -Settings $Settings
            $report.unattended.status | Should -BeExactly 'error'
            $report.unattended.Contains('configured') | Should -Be $false
            $report.updates.total | Should -Be 2
        }

        It 'counts the pending updates and names each by its article number' {
            $check = Get-PlexusUpdateCheck -Settings $Settings
            $check.status | Should -BeExactly 'ok'
            $check.total | Should -Be 2
            $check.packages[0].name | Should -BeExactly 'KB5099001'
            $check.packages[1].name | Should -BeExactly 'Example Driver Update'
            $check.indexes_refreshed_at | Should -BeExactly '2026-01-03T11:00:00Z'
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusPendingUpdates -Times 1 -Exactly -ParameterFilter { -not $Online }
        }

        It 'keeps no update and one update as lists, and the real count past the limit' {
            $global:PlexusTestUpdates = @()
            (ConvertTo-PlexusJson (Get-PlexusUpdateCheck -Settings $Settings)) | Should -BeLike '*"total":0,"packages":`[`],*'
            $global:PlexusTestUpdates = @([pscustomobject]@{ Title = 'Only Update'; Articles = @() })
            (ConvertTo-PlexusJson (Get-PlexusUpdateCheck -Settings $Settings)) | Should -BeLike '*"total":1,"packages":`[{*'
            $global:PlexusTestUpdates = @(1..205 | ForEach-Object { [pscustomobject]@{ Title = "Update $_"; Articles = @() } })
            $check = Get-PlexusUpdateCheck -Settings $Settings
            $check.total | Should -Be 205
            $check.packages.Count | Should -Be 200
        }

        It 'reads a needed restart as <Value>' -ForEach @(
            @{ Value = $true }
            @{ Value = $false }
        ) {
            $global:PlexusTestRestart = $Value
            (Get-PlexusUpdateCheck -Settings $Settings).reboot_required | Should -Be $Value
        }

        It 'leaves the restart unknown, never false, when it cannot be read' {
            $global:PlexusTestFail = @('Restart')
            $check = Get-PlexusUpdateCheck -Settings $Settings
            $check.status | Should -BeExactly 'ok'
            $check.Contains('reboot_required') | Should -Be $false
            $check.total | Should -Be 2
        }

        It 'sends no count from a search that is <Why>' -ForEach @(
            @{ Why = 'eight days old'; Searched = [datetime]::new(2025, 12, 26, 11, 0, 0, [DateTimeKind]::Utc); Sent = $true }
            @{ Why = 'dated in the future'; Searched = [datetime]::new(2026, 2, 1, 0, 0, 0, [DateTimeKind]::Utc); Sent = $false }
            @{ Why = 'not known to have ever succeeded'; Searched = $null; Sent = $false }
        ) {
            $global:PlexusTestSearched = $Searched
            $global:PlexusTestUpdates = @()  # an empty list from old data must not read as "none pending"
            $check = Get-PlexusUpdateCheck -Settings $Settings
            $check.status | Should -BeExactly 'ok'
            $check.Contains('total') | Should -Be $false
            $check.Contains('packages') | Should -Be $false
            $check.Contains('indexes_refreshed_at') | Should -Be $Sent
            $check.reboot_required | Should -Be $true
        }

        It 'sends no count when the time of the last search cannot be read' {
            $global:PlexusTestFail = @('LastSearch')
            (Get-PlexusUpdateCheck -Settings $Settings).Contains('total') | Should -Be $false
        }

        It 'asks the update source only when the configuration says online, and dates that search now' {
            $online = [pscustomobject]@{ update_search = 'online' }
            $check = Get-PlexusUpdateCheck -Settings $online
            $check.total | Should -Be 2
            $check.indexes_refreshed_at | Should -BeExactly '2026-01-03T12:00:00Z'
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusPendingUpdates -Times 1 -Exactly -ParameterFilter { $Online }
        }

        It 'reports a failed update search as failed, not as nothing pending' {
            $global:PlexusTestFail = @('Updates')
            $check = Get-PlexusUpdateCheck -Settings $Settings
            $check.status | Should -BeExactly 'error'
            $check.Count | Should -Be 1
        }

        It 'reports a disabled Windows Update service as unavailable' {
            $global:PlexusTestServices = @([pscustomobject]@{ Name = 'wuauserv'; StartMode = 'Disabled' })
            (Get-PlexusUpdateCheck -Settings $Settings).status | Should -BeExactly 'unavailable'
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusPendingUpdates -Times 0 -Exactly
        }

        It 'still searches when the state of the update service cannot be read' {
            $global:PlexusTestFail = @('Win32_Service')
            (Get-PlexusUpdateCheck -Settings $Settings).total | Should -Be 2
        }

        It 'turns the firewall value <Value> into <Sent>' -ForEach @(
            @{ Kind = 'enabled'; Value = 'True'; Sent = $true }
            @{ Kind = 'enabled'; Value = 1; Sent = $true }
            @{ Kind = 'enabled'; Value = $true; Sent = $true }
            @{ Kind = 'enabled'; Value = 'False'; Sent = $false }
            @{ Kind = 'enabled'; Value = 0; Sent = $false }
            @{ Kind = 'enabled'; Value = 'NotConfigured'; Sent = $null }
            @{ Kind = 'enabled'; Value = 2; Sent = $null }
            @{ Kind = 'enabled'; Value = $null; Sent = $null }
            @{ Kind = 'inbound'; Value = 'Block'; Sent = 'block' }
            @{ Kind = 'inbound'; Value = 4; Sent = 'block' }
            @{ Kind = 'inbound'; Value = 'Allow'; Sent = 'allow' }
            @{ Kind = 'inbound'; Value = 2; Sent = 'allow' }
            @{ Kind = 'inbound'; Value = 'NotConfigured'; Sent = $null }
            @{ Kind = 'inbound'; Value = 0; Sent = $null }
            @{ Kind = 'inbound'; Value = $null; Sent = $null }
        ) {
            ConvertTo-PlexusFirewallValue $Value $Kind | Should -Be $Sent
        }

        It 'reports the state and default inbound action of each profile and the profiles in use' {
            $check = Get-PlexusFirewallCheck
            $check.status | Should -BeExactly 'ok'
            $check.backend | Should -BeExactly 'windows'
            ($check.profiles | ForEach-Object { $_.name }) -join ',' | Should -BeExactly 'domain,private,public'
            ($check.profiles | ForEach-Object { $_.enabled }) -join ',' | Should -BeExactly 'True,True,False'
            ($check.profiles | ForEach-Object { $_.inbound }) -join ',' | Should -BeExactly 'block,block,allow'
            ($check.profiles | ForEach-Object { $_.connected }) -join ',' | Should -BeExactly 'True,False,False'
        }

        It 'sends a profile value it does not recognise, and a profile that is not listed, as unknown' {
            $global:PlexusTestFirewall = @(
                [pscustomobject]@{ Name = 'Domain'; Enabled = 'NotConfigured'; DefaultInboundAction = 'NotConfigured' }
                [pscustomobject]@{ Name = 'Private'; Enabled = 'True' }
            )
            $check = Get-PlexusFirewallCheck
            $check.status | Should -BeExactly 'ok'
            $check.profiles.Count | Should -Be 3
            foreach ($item in $check.profiles) { $item.inbound | Should -Be $null }
            $check.profiles[0].enabled | Should -Be $null
            $check.profiles[1].enabled | Should -Be $true
            $check.profiles[2].enabled | Should -Be $null
            (ConvertTo-PlexusJson $check) | Should -BeLike '*"name":"public","enabled":null,"inbound":null,*'
        }

        It 'leaves the profiles in use unknown when the networks cannot be read' {
            $global:PlexusTestFail = @('MSFT_NetConnectionProfile')
            $check = Get-PlexusFirewallCheck
            $check.status | Should -BeExactly 'ok'
            foreach ($item in $check.profiles) { $item.connected | Should -Be $null }
            $check.profiles[2].enabled | Should -Be $false
        }

        It 'marks no profile as in use when no network is connected' {
            $global:PlexusTestNetworks = @()
            foreach ($item in (Get-PlexusFirewallCheck).profiles) { $item.connected | Should -Be $false }
        }

        It 'reports a firewall that <Why> as failed' -ForEach @(
            @{ Why = 'cannot be read'; Fail = @('Firewall'); Rows = $null }
            @{ Why = 'lists no profile'; Fail = @(); Rows = @() }
        ) {
            $global:PlexusTestFail = $Fail
            if ($null -ne $Rows) { $global:PlexusTestFirewall = $Rows }
            $check = Get-PlexusFirewallCheck
            $check.status | Should -BeExactly 'error'
            $check.Count | Should -Be 1
        }

        It 'reads Microsoft Defender running as <Running> as <Mode>' -ForEach @(
            @{ Running = 'Normal'; Mode = 'active' }
            @{ Running = 'Passive Mode'; Mode = 'passive' }
            @{ Running = 'SxS Passive Mode'; Mode = 'passive' }
            @{ Running = 'EDR Block Mode'; Mode = 'passive' }
            @{ Running = 'Not running'; Mode = 'off' }
            @{ Running = 'Something New'; Mode = $null }
        ) {
            $global:PlexusTestDefender = @([pscustomobject]@{
                AMRunningMode = $Running; AntivirusEnabled = $false; RealTimeProtectionEnabled = $false
                AntivirusSignatureAge = [uint32]12
            })
            $check = Get-PlexusDefenderCheck
            $check.status | Should -BeExactly 'ok'
            $check.mode | Should -Be $Mode
            $check.antivirus_enabled | Should -Be $false
            $check.realtime_enabled | Should -Be $false
            $check.signature_age_days | Should -Be 12
        }

        It 'sends Microsoft Defender values it cannot read as unknown, never as on or current' {
            $global:PlexusTestDefender = @([pscustomobject]@{ AMRunningMode = 'Normal'; AntivirusSignatureAge = [uint32]4294967295 })
            $check = Get-PlexusDefenderCheck
            $check.status | Should -BeExactly 'ok'
            $check.mode | Should -BeExactly 'active'
            $check.antivirus_enabled | Should -Be $null
            $check.realtime_enabled | Should -Be $null
            $check.signature_age_days | Should -Be $null
            (ConvertTo-PlexusJson $check) | Should -BeLike '*"antivirus_enabled":null,"realtime_enabled":null,"signature_age_days":null*'
        }

        It 'tells Microsoft Defender not installed from not readable' {
            $global:PlexusTestFail = @('MSFT_MpComputerStatus')
            (Get-PlexusDefenderCheck).status | Should -BeExactly 'error'
            $global:PlexusTestAbsent = $true
            (Get-PlexusDefenderCheck).status | Should -BeExactly 'unavailable'
            $global:PlexusTestFail = @()
            $global:PlexusTestDefender = @()
            (Get-PlexusDefenderCheck).status | Should -BeExactly 'error'
        }

        It 'sends the exact build and each installed update once, by its number' {
            $report = New-PlexusPostureReport -Settings $Settings
            $report.kernel | Should -BeExactly '10.0.20348.2227'
            $report.packages.status | Should -BeExactly 'ok'
            $report.packages.manager | Should -BeExactly 'windows'
            $report.packages.total | Should -Be 2
            (ConvertTo-PlexusJson $report.packages) | Should -BeLike '*"rows":`[`["KB5099000"`],`["KB5099002"`]`]*'
        }

        It 'keeps no installed update and one as lists, and the real count past the limit' {
            $global:PlexusTestHotfixes = @()
            (ConvertTo-PlexusJson (Get-PlexusInstalledUpdates)) | Should -BeLike '*"total":0,"rows":`[`]*'
            $global:PlexusTestHotfixes = @([pscustomobject]@{ HotFixID = 'KB5099000' })
            (ConvertTo-PlexusJson (Get-PlexusInstalledUpdates)) | Should -BeLike '*"total":1,"rows":`[`["KB5099000"`]`]*'
            $global:PlexusTestHotfixes = @(1..1005 | ForEach-Object { [pscustomobject]@{ HotFixID = 'KB' + (5100000 + $_) } })
            $check = Get-PlexusInstalledUpdates
            $check.total | Should -Be 1005
            $check.rows.Count | Should -Be 1000
        }

        It 'reports installed updates it cannot read as failed, not as none installed' {
            $global:PlexusTestFail = @('Win32_QuickFixEngineering')
            $check = Get-PlexusInstalledUpdates
            $check.status | Should -BeExactly 'error'
            $check.Count | Should -Be 1
        }

        It 'sends nothing as clean when every read fails' {
            $global:PlexusTestFail = @(
                'Win32_OperatingSystem', 'Win32_Service', 'Updates', 'LastSearch', 'Restart', 'AutomaticUpdates', 'Firewall',
                'MSFT_NetConnectionProfile', 'MSFT_MpComputerStatus', 'Win32_QuickFixEngineering', 'Revision'
            )
            $report = New-PlexusPostureReport -Settings $Settings
            $report.kind | Should -BeExactly 'posture'
            $report.Contains('release') | Should -Be $false
            $report.Contains('kernel') | Should -Be $false
            foreach ($name in 'updates', 'unattended', 'packages', 'firewall', 'defender') {
                $report[$name].status | Should -BeExactly 'error'
                $report[$name].Count | Should -Be 1
            }
        }

        It 'logs the kind of error and never its text or an update title' {
            $global:PlexusTestFail = @('Updates', 'AutomaticUpdates', 'Firewall', 'MSFT_MpComputerStatus')
            $null = New-PlexusPostureReport -Settings $Settings
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 4 -Exactly
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 0 -Exactly -ParameterFilter {
                $Message -like '*secret detail*' -or $Message -like '*Cumulative*'
            }
        }
    }

    Context 'Configuration' {
        BeforeEach {
            $ConfigPath = Join-Path $TestDrive 'config.json'
        }

        It 'reads the server, the services and the volumes' {
            Set-Content -LiteralPath $ConfigPath -Encoding UTF8 -Value @'
{"config_version": 1, "server": "https://plexus.example.net/", "services": ["W32Time", "w32time", "Dnscache"],
 "volumes": ["C:", "D:\\Data"], "update_search": "offline", "later": true}
'@
            $config = Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck
            $config.server | Should -BeExactly 'https://plexus.example.net'
            $config.services | Should -Be @('W32Time', 'Dnscache')
            $config.volumes | Should -Be @('C:', 'D:\Data')
            $config.update_search | Should -BeExactly 'offline'
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 1 -Exactly
        }

        It 'watches C: and no service when neither is named' {
            Set-Content -LiteralPath $ConfigPath -Value '{"config_version": 1, "server": "https://plexus.example.net"}'
            $config = Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck
            $config.volumes | Should -Be @('C:')
            @($config.services).Count | Should -Be 0
            $config.update_search | Should -BeExactly 'offline'  # a configuration written before the setting existed
        }

        It 'searches the update source only when the configuration asks for it' {
            Set-Content -LiteralPath $ConfigPath -Value '{"config_version": 1, "server": "https://plexus.example.net", "update_search": "online"}'
            (Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck).update_search | Should -BeExactly 'online'
        }

        It 'refuses <Why>' -ForEach @(
            @{ Why = 'a server without TLS'; Json = '{"config_version": 1, "server": "http://plexus.example.net"}' }
            @{ Why = 'a server with a path'; Json = '{"config_version": 1, "server": "https://plexus.example.net/api"}' }
            @{ Why = 'a server with a user'; Json = '{"config_version": 1, "server": "https://user@plexus.example.net"}' }
            @{ Why = 'a server with a query'; Json = '{"config_version": 1, "server": "https://plexus.example.net/?a=1"}' }
            @{ Why = 'no server'; Json = '{"config_version": 1}' }
            @{ Why = 'no version'; Json = '{"server": "https://plexus.example.net"}' }
            @{ Why = 'a newer version'; Json = '{"config_version": 2, "server": "https://plexus.example.net"}' }
            @{ Why = 'a quote in a service name'; Json = '{"config_version": 1, "server": "https://plexus.example.net", "services": ["a'' OR ''1''=''1"]}' }
            @{ Why = 'a service that is not text'; Json = '{"config_version": 1, "server": "https://plexus.example.net", "services": [7]}' }
            @{ Why = 'services that are not a list'; Json = '{"config_version": 1, "server": "https://plexus.example.net", "services": "W32Time"}' }
            @{ Why = 'a network path as a volume'; Json = '{"config_version": 1, "server": "https://plexus.example.net", "volumes": ["\\\\files\\share"]}' }
            @{ Why = 'a certificate file setting'; Json = '{"config_version": 1, "server": "https://plexus.example.net", "ca_file": "C:\\ca.pem"}' }
            @{ Why = 'an unknown update search'; Json = '{"config_version": 1, "server": "https://plexus.example.net", "update_search": "always"}' }
            @{ Why = 'text that is not JSON'; Json = 'server=https://plexus.example.net' }
        ) {
            Set-Content -LiteralPath $ConfigPath -Value $Json
            { Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck } | Should -Throw
        }

        It 'refuses more services or volumes than a report may carry' {
            $services = (1..33 | ForEach-Object { '"svc{0}"' -f $_ }) -join ','
            Set-Content -LiteralPath $ConfigPath -Value ('{"config_version": 1, "server": "https://plexus.example.net", "services": [' + $services + ']}')
            { Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck } | Should -Throw
            $volumes = (1..17 | ForEach-Object { '"C:\\m{0}"' -f $_ }) -join ','
            Set-Content -LiteralPath $ConfigPath -Value ('{"config_version": 1, "server": "https://plexus.example.net", "volumes": [' + $volumes + ']}')
            { Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck } | Should -Throw
        }

        It 'refuses a file another account owns' {
            Set-Content -LiteralPath $ConfigPath -Value '{"config_version": 1, "server": "https://plexus.example.net"}'
            Mock -ModuleName PlexusServerAgent Get-PlexusFileSecurity {
                [pscustomobject]@{ Owner = 'S-1-5-21-1-2-3-1001'; Entries = @() }
            }
            { Read-PlexusAgentConfig -Path $ConfigPath } | Should -Throw -ExpectedMessage '*owned by Administrators or SYSTEM*'
        }
    }

    Context 'Windows log events' {
        BeforeAll {
            function New-TestEvent {
                param([long]$Record, [int]$Id = 7031, [string]$Log = 'System', $Level = 2, [long]$Keywords = 0x80000000000000)
                [pscustomobject]@{
                    Log = $Log; RecordId = $Record; Id = $Id; Level = $Level; Keywords = $Keywords
                    ProviderName = 'Service Control Manager'
                    TimeCreated = [datetime]::new(2026, 1, 3, 11, 0, 0, [DateTimeKind]::Utc).AddSeconds($Record)
                    Message = "The Example service terminated unexpectedly.`r`n`tIt has done this $Record time(s)."
                }
            }
            function Get-TestState { Get-Content -Raw -LiteralPath $StatePath | ConvertFrom-Json }
            function Set-TestConfig {
                # The agent's configuration with these events chosen ('' for none).
                param([string]$Events)
                $chosen = ''
                if ($Events) { $chosen = ', "events": ' + $Events }
                Set-Content -LiteralPath (Join-Path $Agent 'config.json') -Value (
                    '{"config_version": 1, "server": "https://plexus.example.net", "services": ["W32Time"], "volumes": ["C:"]' + $chosen + '}')
            }
            function Get-TestSent { @($global:PlexusTestBodies | ForEach-Object { ConvertFrom-Json $_ }) }
        }

        BeforeEach {
            $Agent = Join-Path $TestDrive ('agent-' + [guid]::NewGuid().ToString('N'))
            $null = New-Item -ItemType Directory -Path (Join-Path $Agent 'state')
            $StatePath = Get-PlexusEventStatePath $Agent
            $Chosen = @([pscustomobject]@{ log = 'System'; ids = [int[]]@(41, 7031) })
            $global:PlexusTestEvents = @()
            $global:PlexusTestEventReads = @()
            $global:PlexusTestBodies = @()
            Set-TestConfig '[{"log": "System", "ids": [41, 7031]}]'
            Mock -ModuleName PlexusServerAgent Get-PlexusEventNewest {
                if ($global:PlexusTestFail -contains "Log:$Log") { throw (New-Object System.UnauthorizedAccessException 'secret detail') }
                $newest = [long]0
                foreach ($row in $global:PlexusTestEvents) { if ($row.Log -eq $Log -and $row.RecordId -gt $newest) { $newest = $row.RecordId } }
                $newest
            }
            Mock -ModuleName PlexusServerAgent Get-PlexusEventRows {
                $global:PlexusTestEventReads += '{0}:{1}-{2}' -f $Log, $After, $Through
                @($global:PlexusTestEvents | Where-Object {
                    $_.Log -eq $Log -and $Ids -contains $_.Id -and $_.RecordId -gt $After -and $_.RecordId -le $Through
                } | Sort-Object RecordId | Select-Object -First $Limit)
            }
            Mock -ModuleName PlexusServerAgent Assert-PlexusFileProtected {}
            Mock -ModuleName PlexusServerAgent Read-PlexusAgentToken { 'plx_srv_' + ('a' * 43) }
            Mock -ModuleName PlexusServerAgent Invoke-PlexusHttpPost {
                $json = [System.Text.Encoding]::UTF8.GetString($Body)
                $global:PlexusTestBodies += $json
                if ($global:PlexusTestFail -contains 'RejectEvents' -and $json -match '"events":') { return 422 }
                $global:PlexusTestStatus
            }
        }

        It 'reads and sends no event until the configuration names some' {
            Set-TestConfig ''
            @((Read-PlexusAgentConfig -Path (Join-Path $Agent 'config.json')).events).Count | Should -Be 0
            $global:PlexusTestEvents = @((New-TestEvent 1), (New-TestEvent 2))
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $global:PlexusTestBodies[0] | Should -Not -Match '"events"'
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusEventNewest -Times 0 -Exactly
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusEventRows -Times 0 -Exactly
            Test-Path -LiteralPath $StatePath | Should -BeFalse
        }

        It 'reads the chosen events of each log from the configuration' {
            $ConfigPath = Join-Path $TestDrive 'config.json'
            Set-Content -LiteralPath $ConfigPath -Value @'
{"config_version": 1, "server": "https://plexus.example.net",
 "events": [{"log": "system", "ids": [7031, 41, 7031]}, {"log": "Security", "ids": [4625]}]}
'@
            $events = @((Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck).events)
            $events.Count | Should -Be 2
            $events[0].log | Should -BeExactly 'System'
            $events[0].ids | Should -Be @(41, 7031)
            $events[1].log | Should -BeExactly 'Security'
            $events[1].ids | Should -Be @(4625)
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 0 -Exactly
        }

        It 'refuses <Why>' -ForEach @(
            @{ Why = 'events that are not a list'; Events = '{"log": "System", "ids": [1]}' }
            @{ Why = 'a log that cannot be chosen'; Events = '[{"log": "Setup", "ids": [1]}]' }
            @{ Why = 'a log named twice'; Events = '[{"log": "System", "ids": [1]}, {"log": "SYSTEM", "ids": [2]}]' }
            @{ Why = 'a log with no event number'; Events = '[{"log": "System", "ids": []}]' }
            @{ Why = 'a log without its numbers'; Events = '[{"log": "System"}]' }
            @{ Why = 'an event number that is text'; Events = '[{"log": "System", "ids": ["7031"]}]' }
            @{ Why = 'an event number out of range'; Events = '[{"log": "System", "ids": [65536]}]' }
            @{ Why = 'a query in place of a number'; Events = '[{"log": "System", "ids": ["1 or EventID=2"]}]' }
            @{ Why = 'more numbers than one query takes'; Events = '[{"log": "System", "ids": [' + ((1..21) -join ',') + ']}]' }
        ) {
            $ConfigPath = Join-Path $TestDrive 'config.json'
            Set-Content -LiteralPath $ConfigPath -Value ('{"config_version": 1, "server": "https://plexus.example.net", "events": ' + $Events + '}')
            { Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck } | Should -Throw
        }

        It 'starts a newly chosen log at its newest event and sends nothing older' {
            $global:PlexusTestEvents = @((New-TestEvent 7), (New-TestEvent 8))
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $log = @((Get-TestSent)[0].events.logs)[0]
            $log.status | Should -BeExactly 'ok'
            $log.last | Should -Be 8
            $log.dropped | Should -Be 0
            @($log.items).Count | Should -Be 0
            (Get-TestState).System.sent | Should -Be 8
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusEventRows -Times 0 -Exactly
        }

        It 'sends a chosen event once, oldest first, and no event that was not chosen' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @(
                (New-TestEvent 8), (New-TestEvent 10), (New-TestEvent 9 -Id 41 -Level 1), (New-TestEvent 11 -Id 7036),
                (New-TestEvent 3 -Log 'Application')
            )
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $sent = (Get-TestSent)[0]
            $sent.kind | Should -BeExactly 'health'
            @($sent.events.logs).Count | Should -Be 1
            $log = @($sent.events.logs)[0]
            $log.log | Should -BeExactly 'System'
            $log.last | Should -Be 11
            $log.dropped | Should -Be 0
            $items = @($log.items)
            $items.record | Should -Be @(9, 10)
            $items.id | Should -Be @(41, 7031)
            $items.level | Should -Be @('critical', 'error')
            $items[1].provider | Should -BeExactly 'Service Control Manager'
            $items[1].time | Should -BeExactly '2026-01-03T11:00:10.000000Z'
            $items[1].message | Should -BeExactly 'The Example service terminated unexpectedly. It has done this 10 time(s).'
            (Get-TestState).System.sent | Should -Be 11
            # Nothing new the next minute: nothing is sent again.
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            @(@((Get-TestSent)[1].events.logs)[0].items).Count | Should -Be 0
        }

        It 'tells the level of <Level> with keywords <Keywords> as <Expected>' -ForEach @(
            @{ Level = 1; Keywords = 0x80000000000000; Expected = 'critical' }
            @{ Level = 2; Keywords = 0x80000000000000; Expected = 'error' }
            @{ Level = 3; Keywords = 0; Expected = 'warning' }
            @{ Level = 4; Keywords = 0; Expected = 'information' }
            @{ Level = 5; Keywords = 0; Expected = 'verbose' }
            @{ Level = 0; Keywords = 0x8020000000000000; Expected = 'audit_success' }
            @{ Level = 0; Keywords = 0x8010000000000000; Expected = 'audit_failure' }
            @{ Level = $null; Keywords = $null; Expected = 'information' }
        ) {
            ConvertTo-PlexusEventLevel $Level $Keywords | Should -BeExactly $Expected
        }

        It 'cuts a long text and sends an event without text or provider as such' {
            $row = New-TestEvent 1
            $row.Message = 'x' * 5000
            (ConvertTo-PlexusEvent $row).message.Length | Should -Be 1000
            $row.Message = $null
            $row.ProviderName = $null
            $bare = ConvertTo-PlexusEvent $row
            $bare.message | Should -BeExactly ''
            $bare.provider | Should -BeExactly 'unknown'
        }

        It 'sends at most the limit of one log and says how many it left out' {
            $limit = (Get-PlexusProtocol).MaxEvents
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]0 } }
            $global:PlexusTestEvents = @(1..($limit + 30) | ForEach-Object { New-TestEvent $_ })
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $log = @((Get-TestSent)[0].events.logs)[0]
            @($log.items).Count | Should -Be $limit
            @($log.items)[0].record | Should -Be 1
            @($log.items)[-1].record | Should -Be $limit
            $log.dropped | Should -Be 30
            $log.last | Should -Be ($limit + 30)
            # The events left out are not sent later.
            (Get-TestState).System.sent | Should -Be ($limit + 30)
            $global:PlexusTestEvents += New-TestEvent ($limit + 31)
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $next = @((Get-TestSent)[1].events.logs)[0]
            @($next.items).record | Should -Be @($limit + 31)
            $next.dropped | Should -Be 0
        }

        It 'reads a burst past what one run counts in more than one run' {
            $limit = (Get-PlexusProtocol).MaxEvents
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]0 } }
            $global:PlexusTestEvents = @(1..($limit + 1500) | ForEach-Object { New-TestEvent $_ })
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $log = @((Get-TestSent)[0].events.logs)[0]
            $log.dropped | Should -Be 1000
            $log.last | Should -Be ($limit + 1000)
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $next = @((Get-TestSent)[1].events.logs)[0]
            @($next.items)[0].record | Should -Be ($limit + 1001)
            $next.dropped | Should -Be 400
            $next.last | Should -Be ($limit + 1500)
        }

        It 'sends the same events again after a restart and loses none that came meanwhile' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @((New-TestEvent 9), (New-TestEvent 10))
            # The report is sent and the run ends before Plexus answers: the place is not moved.
            $global:PlexusTestStatus = 500
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 1
            $state = Get-TestState
            $state.System.sent | Should -Be 8
            $state.System.through | Should -Be 10
            # More events arrive while the agent is down. The next run sends the same report again.
            $global:PlexusTestEvents += (New-TestEvent 11), (New-TestEvent 12)
            $global:PlexusTestStatus = 204
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $global:PlexusTestBodies[1].Substring($global:PlexusTestBodies[1].IndexOf('"events"')) |
                Should -BeExactly $global:PlexusTestBodies[0].Substring($global:PlexusTestBodies[0].IndexOf('"events"'))
            @(@((Get-TestSent)[1].events.logs)[0].items).record | Should -Be @(9, 10)
            (Get-TestState).System.sent | Should -Be 10
            (Get-TestState).System.PSObject.Properties['through'] | Should -BeNullOrEmpty
            # The run after it sends what came meanwhile, once.
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            @(@((Get-TestSent)[2].events.logs)[0].items).record | Should -Be @(11, 12)
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            @(@((Get-TestSent)[3].events.logs)[0].items).Count | Should -Be 0
            $global:PlexusTestEventReads | Should -Be @('System:8-10', 'System:8-10', 'System:10-12', 'System:12-12')
        }

        It 'keeps reporting health across runs when Plexus rejects events with HTTP 422' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @(New-TestEvent 9)
            $global:PlexusTestFail = @('RejectEvents')
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $global:PlexusTestEvents += New-TestEvent 10
            $global:PlexusTestCpuRead = 0
            $global:PlexusTestCpu[1].PercentProcessorTime = [uint64]2500000
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0

            $sent = @(Get-TestSent)
            $sent.Count | Should -Be 4
            foreach ($i in 0, 2) {
                @($sent[$i].events.logs[0].items).record | Should -Be @(9)
                $sent[$i + 1].PSObject.Properties['events'] | Should -BeNullOrEmpty
                $sent[$i + 1].kind | Should -BeExactly 'health'
            }
            $sent[1].cpu_percent | Should -Be 42.5
            $sent[3].cpu_percent | Should -Be 75
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 2 -Exactly -ParameterFilter {
                $Message -like '*HTTP 422*without events*'
            }
            (Get-TestState).System.sent | Should -Be 8
            (Get-TestState).System.through | Should -Be 9

            # Once events are accepted, finish the pending batch before reading newer records.
            $global:PlexusTestFail = @()
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            (Get-TestState).System.sent | Should -Be 9
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            @((Get-TestSent)[5].events.logs[0].items).record | Should -Be @(10)
        }

        It 'fails after one retry if Plexus also rejects the health readings without events' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @(New-TestEvent 9)
            $global:PlexusTestStatus = 422
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 1
            $global:PlexusTestBodies.Count | Should -Be 2
            $global:PlexusTestBodies[1] | Should -Not -Match '"events"'
            (Get-TestState).System.sent | Should -Be 8
            (Get-TestState).System.through | Should -Be 9
        }

        It 'sends the same events again when Plexus accepted the report and the place could not be kept' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @(New-TestEvent 9)
            Mock -ModuleName PlexusServerAgent Complete-PlexusEventState {}
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $global:PlexusTestEvents += New-TestEvent 10
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            # Plexus stores no event of the second report: it reads to the same record as the first.
            @(@((Get-TestSent)[1].events.logs)[0].items).record | Should -Be @(9)
            @((Get-TestSent)[1].events.logs)[0].last | Should -Be 9
        }

        It 'reads a cleared log from its start' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]5000 } }
            $global:PlexusTestEvents = @((New-TestEvent 1), (New-TestEvent 2))
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $log = @((Get-TestSent)[0].events.logs)[0]
            @($log.items).record | Should -Be @(1, 2)
            $log.last | Should -Be 2
            (Get-TestState).System.sent | Should -Be 2
        }

        It 'reports a log it cannot read as not read and keeps its place' {
            Set-TestConfig '[{"log": "System", "ids": [7031]}, {"log": "Security", "ids": [4625]}]'
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 }; Security = @{ sent = [long]3 } }
            $global:PlexusTestEvents = @((New-TestEvent 9), (New-TestEvent 4 -Id 4625 -Log 'Security' -Level 0 -Keywords 0x8010000000000000))
            $global:PlexusTestFail = @('Log:Security')
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $logs = @((Get-TestSent)[0].events.logs)
            $logs[0].status | Should -BeExactly 'ok'
            @($logs[0].items).record | Should -Be @(9)
            $logs[1].log | Should -BeExactly 'Security'
            $logs[1].status | Should -BeExactly 'error'
            $logs[1].PSObject.Properties['items'] | Should -BeNullOrEmpty
            (Get-TestState).Security.sent | Should -Be 3
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 1 -Exactly -ParameterFilter {
                $Message -notmatch 'secret detail'
            }
            # Readable again: the event logged meanwhile is sent.
            $global:PlexusTestFail = @()
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $again = @((Get-TestSent)[1].events.logs)[1]
            @($again.items).record | Should -Be @(4)
            @($again.items)[0].level | Should -BeExactly 'audit_failure'
        }

        It 'reads no event where it cannot keep its place, and still sends the health report' {
            Remove-Item -LiteralPath (Join-Path $Agent 'state') -Recurse -Force
            $global:PlexusTestEvents = @(New-TestEvent 9)
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            $sent = (Get-TestSent)[0]
            $sent.cpu_percent | Should -Be 42.5
            @($sent.events.logs)[0].status | Should -BeExactly 'error'
            Should -Invoke -ModuleName PlexusServerAgent Get-PlexusEventNewest -Times 0 -Exactly
        }

        It 'starts again at the newest event when the kept place cannot be read' {
            Set-Content -LiteralPath $StatePath -Value 'not json'
            $global:PlexusTestEvents = @(New-TestEvent 9)
            Invoke-PlexusServerAgent -Kind health -ConfigDirectory $Agent | Should -Be 0
            @(@((Get-TestSent)[0].events.logs)[0].items).Count | Should -Be 0
            (Get-TestState).System.sent | Should -Be 9
        }

        It 'prints the events and keeps no place when asked to print only' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @(New-TestEvent 9)
            $read = Get-PlexusEventReport -Chosen $Chosen -ConfigDirectory $Agent -PrintOnly
            @($read.check.logs[0].items).Count | Should -Be 1
            (Get-TestState).System.sent | Should -Be 8
            (Get-TestState).System.PSObject.Properties['through'] | Should -BeNullOrEmpty
        }

        It 'sends no event with a posture report' {
            Write-PlexusEventState -Path $StatePath -State @{ System = @{ sent = [long]8 } }
            $global:PlexusTestEvents = @(New-TestEvent 9)
            Invoke-PlexusServerAgent -Kind posture -ConfigDirectory $Agent | Should -Be 0
            $global:PlexusTestBodies[0] | Should -Not -Match '"events"'
            (Get-TestState).System.sent | Should -Be 8
        }
    }

    Context 'File protection' {
        BeforeAll {
            $Full = [int][System.Security.AccessControl.FileSystemRights]::FullControl
            $Read = [int][System.Security.AccessControl.FileSystemRights]'Read, Synchronize'
            $Modify = [int][System.Security.AccessControl.FileSystemRights]'Modify, Synchronize'
            $System = [pscustomobject]@{ Sid = 'S-1-5-18'; Rights = $Full; Allow = $true }
            $Admins = [pscustomobject]@{ Sid = 'S-1-5-32-544'; Rights = $Full; Allow = $true }
        }

        It 'accepts SYSTEM, Administrators and the Plexus service with read access' {
            $service = [pscustomobject]@{ Sid = 'S-1-5-80-245630484-3316466982-323354368-1818919763-2969102675'; Rights = $Read; Allow = $true }
            Test-PlexusAclEntries -Owner 'S-1-5-32-544' -Entries $System, $Admins, $service | Should -BeTrue
            Test-PlexusAclEntries -Owner 'S-1-5-18' -Entries $System, $Admins | Should -BeTrue
        }

        It 'refuses <Why>' -ForEach @(
            @{ Why = 'another owner'; Owner = 'S-1-5-21-1-2-3-1001'; Sid = 'S-1-5-18'; Rights = 'Read' }
            @{ Why = 'Users reading'; Owner = 'S-1-5-32-544'; Sid = 'S-1-5-32-545'; Rights = 'Read' }
            @{ Why = 'the shared LOCAL SERVICE account reading'; Owner = 'S-1-5-32-544'; Sid = 'S-1-5-19'; Rights = 'Read' }
            @{ Why = 'a scheduled task reading'; Owner = 'S-1-5-32-544'; Sid = 'S-1-5-87-1-2-3-4-5'; Rights = 'Read' }
            @{ Why = 'another service reading'; Owner = 'S-1-5-32-544'; Sid = 'S-1-5-80-1-2-3-4-5'; Rights = 'Read' }
            @{ Why = 'the Plexus service writing'; Owner = 'S-1-5-32-544'; Sid = 'S-1-5-80-245630484-3316466982-323354368-1818919763-2969102675'; Rights = 'Modify' }
        ) {
            $mask = if ($Rights -eq 'Read') { $Read } else { $Modify }
            $entry = [pscustomobject]@{ Sid = $Sid; Rights = $mask; Allow = $true }
            Test-PlexusAclEntries -Owner $Owner -Entries $System, $Admins, $entry | Should -BeFalse
        }
    }

    It 'creates the empty rotation file for SYSTEM and Administrators only before writing the token' {
        # Like installation, assigning the real Administrators owner requires elevation.
        $folder = Join-Path $TestDrive 'rotation'
        $null = New-Item -ItemType Directory -Path $folder
        $global:PlexusTestTokenInput = $Token
        Mock -ModuleName PlexusServerAgent Read-PlexusTokenInput { $global:PlexusTestTokenInput }
        Set-PlexusServerAgentToken -ConfigDirectory $folder

        # Inspect the real exclusive handle before the writer receives it.
        $global:PlexusTestOpenToken = & (Get-Module PlexusServerAgent) { ${function:New-PlexusTokenStream} }
        $global:PlexusTestPending = $null
        Mock -ModuleName PlexusServerAgent New-PlexusTokenStream {
            $stream = & $global:PlexusTestOpenToken -Path $Path
            try {
                $global:PlexusTestPending = [pscustomobject]@{
                    Name = $stream.Name
                    Length = $stream.Length
                    Acl = $stream.GetAccessControl()
                }
                return $stream
            } catch {
                $stream.Dispose()
                throw
            }
        }
        $global:PlexusTestTokenInput = 'plx_srv_' + ('b' * 43)
        Set-PlexusServerAgentToken -ConfigDirectory $folder

        $pending = $global:PlexusTestPending
        (Split-Path -Leaf $pending.Name) | Should -Match '^token\.bin\.[0-9a-f]{32}\.new$'
        $pending.Length | Should -Be 0
        $sid = [Security.Principal.SecurityIdentifier]
        $pending.Acl.AreAccessRulesProtected | Should -BeTrue
        $pending.Acl.GetOwner($sid).Value | Should -Be 'S-1-5-32-544'
        $rules = $pending.Acl.GetAccessRules($true, $true, $sid)
        $rules.Count | Should -Be 2
        foreach ($account in 'S-1-5-18', 'S-1-5-32-544') {
            $rule = @($rules | Where-Object { $_.IdentityReference.Value -eq $account })
            $rule.Count | Should -Be 1
            $rule[0].AccessControlType | Should -Be 'Allow'
            $rule[0].FileSystemRights | Should -Be 'FullControl'
            $rule[0].IsInherited | Should -BeFalse
        }
        Read-PlexusAgentToken -Path (Join-Path $folder 'token.bin') | Should -BeExactly $global:PlexusTestTokenInput
    }

    Context 'Token' {
        BeforeEach {
            $Folder = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
            $null = New-Item -ItemType Directory -Path $Folder
            $TokenPath = Join-Path $Folder 'token.bin'
            $global:PlexusTestTokenInput = $Token
            Mock -ModuleName PlexusServerAgent Read-PlexusTokenInput { $global:PlexusTestTokenInput }
            # Keep these round trips independent of permission to set the owner.
            Mock -ModuleName PlexusServerAgent New-PlexusTokenStream {
                [IO.File]::Open($Path, 'CreateNew', 'Write', 'None')
            }
            Mock -ModuleName PlexusServerAgent Protect-PlexusAgentFile {}
            Mock -ModuleName PlexusServerAgent Get-PlexusFileSecurity {
                [pscustomobject]@{ Owner = 'S-1-5-32-544'; Entries = @() }
            }
        }

        It 'is stored encrypted and protected, and read back' {
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            Should -Invoke -ModuleName PlexusServerAgent Protect-PlexusAgentFile -Times 1 -Exactly
            $stored = [System.Text.Encoding]::UTF8.GetString([System.IO.File]::ReadAllBytes($TokenPath))
            $stored | Should -Not -BeLike '*plx_srv_*'
            Read-PlexusAgentToken -Path $TokenPath | Should -BeExactly $Token
            Test-Path -Path ($TokenPath + '.*.new') | Should -BeFalse
        }

        It 'is replaced whole by a rotation' {
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            $global:PlexusTestTokenInput = 'plx_srv_' + ('b' * 43)
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            Read-PlexusAgentToken -Path $TokenPath | Should -BeExactly $global:PlexusTestTokenInput
            Test-Path -Path ($TokenPath + '.*.new') | Should -BeFalse
        }

        It 'keeps the old token when the new one is not a server agent token' {
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            $global:PlexusTestTokenInput = 'not-a-token'
            { Set-PlexusServerAgentToken -ConfigDirectory $Folder } | Should -Throw
            Read-PlexusAgentToken -Path $TokenPath | Should -BeExactly $Token
        }

        It 'keeps the old token and no copy of the new one when the rotation stops halfway' {
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            $global:PlexusTestTokenInput = 'plx_srv_' + ('b' * 43)
            Mock -ModuleName PlexusServerAgent Protect-PlexusAgentFile { throw (New-Object System.UnauthorizedAccessException) }
            { Set-PlexusServerAgentToken -ConfigDirectory $Folder } | Should -Throw
            Read-PlexusAgentToken -Path $TokenPath | Should -BeExactly $Token
            Test-Path -Path ($TokenPath + '.*.new') | Should -BeFalse
        }

        It 'is not read from a file another account can read' {
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            Mock -ModuleName PlexusServerAgent Get-PlexusFileSecurity {
                $users = [pscustomobject]@{ Sid = 'S-1-5-32-545'; Rights = 131209; Allow = $true }
                [pscustomobject]@{ Owner = 'S-1-5-32-544'; Entries = @($users) }
            }
            { Read-PlexusAgentToken -Path $TokenPath } | Should -Throw
        }
    }

    Context 'Sending' {
        BeforeEach {
            $Report = New-PlexusHealthReport -Settings $Settings
        }

        It 'posts the report to the report path of the server' {
            Send-PlexusAgentReport -Server $Settings.server -Token $Token -Report $Report
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 1 -Exactly -ParameterFilter {
                $Url -ceq 'https://plexus.example.net/api/server-agent/v1/report' -and
                $Token -ceq ('plx_srv_' + ('a' * 43)) -and
                [System.Text.Encoding]::UTF8.GetString($Body) -like '{"schema_version":1,"kind":"health",*'
            }
        }

        It 'fails on HTTP <Status>' -ForEach @(
            @{ Status = 200 }, @{ Status = 302 }, @{ Status = 401 }, @{ Status = 422 }, @{ Status = 429 }, @{ Status = 500 }
        ) {
            $global:PlexusTestStatus = $Status
            { Send-PlexusAgentReport -Server $Settings.server -Token $Token -Report $Report } | Should -Throw
        }

        It 'does not send a report over the size limit' {
            $Report['kernel'] = 'x' * ((Get-PlexusProtocol).MaxReportBytes + 1)
            { Send-PlexusAgentReport -Server $Settings.server -Token $Token -Report $Report } | Should -Throw
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 0 -Exactly
        }
    }

    Context 'A run' {
        BeforeEach {
            Mock -ModuleName PlexusServerAgent Read-PlexusAgentConfig {
                [pscustomobject]@{ server = 'https://plexus.example.net'; services = @('W32Time'); volumes = @('C:') }
            }
            Mock -ModuleName PlexusServerAgent Read-PlexusAgentToken { 'plx_srv_' + ('a' * 43) }
        }

        It 'sends one report and ends with 0 when Plexus accepts it' {
            $code = Invoke-PlexusServerAgent -Kind health -ConfigDirectory $TestDrive
            $code | Should -Be 0
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 1 -Exactly
        }

        It 'ends with 1 when Plexus refuses the report' {
            $global:PlexusTestStatus = 401
            $code = Invoke-PlexusServerAgent -Kind health -ConfigDirectory $TestDrive
            $code | Should -Be 1
        }

        It 'sends nothing when the token cannot be read' {
            Mock -ModuleName PlexusServerAgent Read-PlexusAgentToken { throw (New-Object System.IO.FileNotFoundException) }
            $code = Invoke-PlexusServerAgent -Kind health -ConfigDirectory $TestDrive
            $code | Should -Be 1
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 0 -Exactly
        }

        It 'sends nothing when the configuration is refused' {
            Mock -ModuleName PlexusServerAgent Read-PlexusAgentConfig { throw (New-Object System.IO.FileNotFoundException) }
            $code = Invoke-PlexusServerAgent -Kind health -ConfigDirectory $TestDrive
            $code | Should -Be 1
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 0 -Exactly
        }

        It 'sends a report each minute when asked to keep running, also after a refused one' {
            $global:PlexusTestStatus = 500
            $code = Invoke-PlexusServerAgent -Kind health -ConfigDirectory $TestDrive -Repeat -MaxRuns 3
            $code | Should -Be 1
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 3 -Exactly
            Should -Invoke -ModuleName PlexusServerAgent Start-Sleep -Times 2 -Exactly -ParameterFilter {
                $Seconds -ge 50 -and $Seconds -le 60
            }
        }

        It 'sends one posture report when asked for one' {
            $code = Invoke-PlexusServerAgent -Kind posture -ConfigDirectory $TestDrive
            $code | Should -Be 0
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 1 -Exactly -ParameterFilter {
                [System.Text.Encoding]::UTF8.GetString($Body) -like '{"schema_version":1,"kind":"posture",*"defender":{*'
            }
        }

        It 'ends with 1 when Plexus refuses a posture report, as it does one sent too soon' {
            $global:PlexusTestStatus = 429
            Invoke-PlexusServerAgent -Kind posture -ConfigDirectory $TestDrive | Should -Be 1
        }

        It 'sends a posture report every 30 minutes when asked to keep running' {
            $code = Invoke-PlexusServerAgent -Kind posture -ConfigDirectory $TestDrive -Repeat -MaxRuns 2
            $code | Should -Be 0
            Should -Invoke -ModuleName PlexusServerAgent Start-Sleep -Times 1 -Exactly -ParameterFilter {
                $Seconds -ge 1790 -and $Seconds -le 1800
            }
        }
    }
}
