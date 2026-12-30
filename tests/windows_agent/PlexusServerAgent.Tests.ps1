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
            }
        }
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
            Should -Invoke -ModuleName PlexusServerAgent Write-PlexusLog -Times 1 -Exactly
        }

        It 'watches C: and no service when neither is named' {
            Set-Content -LiteralPath $ConfigPath -Value '{"config_version": 1, "server": "https://plexus.example.net"}'
            $config = Read-PlexusAgentConfig -Path $ConfigPath -SkipAclCheck
            $config.volumes | Should -Be @('C:')
            @($config.services).Count | Should -Be 0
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

    Context 'Token' {
        BeforeEach {
            $Folder = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
            $null = New-Item -ItemType Directory -Path $Folder
            $TokenPath = Join-Path $Folder 'token.bin'
            $global:PlexusTestTokenInput = $Token
            Mock -ModuleName PlexusServerAgent Read-PlexusTokenInput { $global:PlexusTestTokenInput }
            # The real one makes Administrators the owner, which needs an elevated session.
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
            Test-Path -LiteralPath ($TokenPath + '.new') | Should -BeFalse
        }

        It 'is replaced whole by a rotation' {
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            $global:PlexusTestTokenInput = 'plx_srv_' + ('b' * 43)
            Set-PlexusServerAgentToken -ConfigDirectory $Folder
            Read-PlexusAgentToken -Path $TokenPath | Should -BeExactly $global:PlexusTestTokenInput
            Test-Path -LiteralPath ($TokenPath + '.new') | Should -BeFalse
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
            Test-Path -LiteralPath ($TokenPath + '.new') | Should -BeFalse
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

        It 'does not send a posture report yet' {
            $code = Invoke-PlexusServerAgent -Kind posture -ConfigDirectory $TestDrive
            $code | Should -Be 2
            Should -Invoke -ModuleName PlexusServerAgent Invoke-PlexusHttpPost -Times 0 -Exactly
        }
    }
}
