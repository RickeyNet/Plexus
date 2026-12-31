# Disposable Windows CI runner only. Real SCM, Local Service, Authenticode,
# DPAPI and TLS. No exemptions for test certificates in the shipped client.
#Requires -Version 5.1
#Requires -RunAsAdministrator
$ErrorActionPreference = 'Stop'
$name = 'PlexusServerAgent'
$program = Join-Path $env:ProgramFiles 'Plexus\ServerAgent'
$data = Join-Path $env:ProgramData 'Plexus\ServerAgent'
$lockPath = Join-Path $env:ProgramFiles 'PlexusServerAgent.install.lock'
$source = Join-Path $PSScriptRoot '..\..\deploy\windows\server-agent'
$temp = Join-Path $env:RUNNER_TEMP ([guid]::NewGuid().ToString('N'))
if ($env:GITHUB_ACTIONS -ne 'true' -or (Get-Service $name -ErrorAction SilentlyContinue) -or
    (Test-Path $program) -or (Test-Path $data) -or [Diagnostics.EventLog]::SourceExists($name)) {
    throw 'Requires a clean Windows CI runner.'
}

function New-Package([string]$Version) {
    $dir = [IO.Directory]::CreateDirectory((Join-Path $temp $Version)).FullName
    foreach ($file in Get-ChildItem $source -File -Filter '*.ps*1') {
        $path = Join-Path $dir $file.Name
        $text = [IO.File]::ReadAllText($file.FullName)
        if ($file.Extension -eq '.psd1') {
            $text = $text -replace "ModuleVersion\s*=\s*'[^']+'", "ModuleVersion = '$Version'"
        }
        [IO.File]::WriteAllText($path, $text, [Text.Encoding]::Unicode)
        $signature = Set-AuthenticodeSignature -FilePath $path -Certificate $signer -HashAlgorithm SHA256
        if ($signature.Status -ne 'Valid') { throw "Cannot sign $path ($($signature.Status))." }
    }
    return $dir
}

function Invoke-Install([string]$Package, [string]$InputLine, [string]$ExpectedError) {
    $path = Join-Path $Package 'Install-PlexusServerAgent.ps1'
    $process = [Diagnostics.Process]::new()
    $process.StartInfo.FileName = Join-Path $PSHOME 'powershell.exe'
    $process.StartInfo.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File `"$path`" " +
        "-PublisherThumbprint $pin -TrustPublisher -Server https://localhost:$port -Services W32Time"
    $process.StartInfo.UseShellExecute = $false
    $process.StartInfo.RedirectStandardInput = $true
    $process.StartInfo.RedirectStandardError = $true
    try {
        $null = $process.Start()
        if ($InputLine) { $process.StandardInput.WriteLine($InputLine) }
        $process.StandardInput.Close()
        $errors = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        if ($ExpectedError) {
            if (-not $process.ExitCode -or $errors -notmatch $ExpectedError) { throw "Expected $ExpectedError. $errors" }
        } elseif ($process.ExitCode) { throw "Installation failed: $errors" }
    } finally { $process.Dispose() }
}

function Wait-ForReport([long]$After) {
    $deadline = [DateTime]::UtcNow.AddSeconds(100)
    while ($state.LastReport -le $After) {
        if ($serverTask.IsCompleted) { $server.EndInvoke($serverTask); throw 'HTTPS listener stopped.' }
        if ([DateTime]::UtcNow -gt $deadline) { throw "No authenticated health report. $($state.Error)" }
        Start-Sleep -Milliseconds 250
    }
    Write-Host 'Received an authenticated health report with memory, uptime and service readings.'
}

function Assert-Installation([string]$Version) {
    $svc = Get-CimInstance Win32_Service -Filter "Name='$name'"
    $key = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\$name"
    if ($svc.State -ne 'Running' -or $svc.StartMode -ne 'Auto' -or
        $svc.StartName -ne 'NT AUTHORITY\LocalService' -or $key.ServiceSidType -ne 1 -or
        ($key.RequiredPrivileges -join ',') -ne 'SeChangeNotifyPrivilege' -or
        $svc.PathName -ne "`"$program\$Version\PlexusServerAgent.exe`"" -or
        (Get-Process -Id $svc.ProcessId).Path -ne "$program\$Version\PlexusServerAgent.exe") {
        throw 'Unexpected Windows service settings or running executable.'
    }
    $sid = [Security.Principal.SecurityIdentifier]
    $reader = [Security.Principal.NTAccount]::new('NT SERVICE', $name).Translate($sid).Value
    foreach ($path in "$data\config.json", "$data\token.bin") {
        $acl = Get-Acl -LiteralPath $path
        $rules = $acl.GetAccessRules($true, $true, $sid)
        $serviceRule = @($rules | Where-Object { $_.IdentityReference.Value -eq $reader })
        if (-not $acl.AreAccessRulesProtected -or $acl.GetOwner($sid).Value -ne 'S-1-5-32-544' -or
            $rules.Count -ne 3 -or $serviceRule.Count -ne 1 -or
            $serviceRule[0].FileSystemRights -ne [Security.AccessControl.FileSystemRights]'Read, Synchronize' -or
            ($rules | Where-Object { $_.IdentityReference.Value -notin $reader, 'S-1-5-32-544', 'S-1-5-18' })) {
            throw "Unexpected access to $path."
        }
    }
    return $svc.ProcessId
}

function Assert-Removed([switch]$KeepConfig) {
    # Windows completes a deletion when the last open handle closes, which can
    # trail the uninstaller by a moment. Allow for that, then name what stays.
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    do {
        $left = @(
            if (Get-Service $name -ErrorAction SilentlyContinue) { 'service' }
            if ([Diagnostics.EventLog]::SourceExists($name)) { 'event source' }
            foreach ($path in $program, $lockPath, "$data\token.bin") { if (Test-Path $path) { $path } }
        )
        if (-not $left) { break }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($left) { throw "Incomplete removal: $($left -join ', ')." }
    if ($KeepConfig) {
        if ((Get-ChildItem $data -Force).Name -join ',' -ne 'config.json') { throw 'Expected only config.json.' }
    } elseif (Test-Path $data) { throw 'Data directory left behind.' }
}

# Handle one loopback HTTPS connection at a time on an OS-assigned port.
$listen = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$server = [PowerShell]::Create()
$state = [hashtable]::Synchronized(@{ LastReport = 0L; Error = ''; Posture = ''; Token = 'plx_srv_' + ('a' * 43) })
$receive = {
    param($Listener, $Certificate, $State)
    $ErrorActionPreference = 'Stop'
    while ($true) {
        $client = $Listener.AcceptTcpClient()
        # Date the connection before parsing, so an in-flight request from
        # the previous process can't cross a restart or update checkpoint.
        $connected = [Diagnostics.Stopwatch]::GetTimestamp()
        try {
            $client.ReceiveTimeout = 15000
            $tls = [Net.Security.SslStream]::new($client.GetStream())
            $tls.AuthenticateAsServer($Certificate, $false, [Security.Authentication.SslProtocols]::Tls12, $false)
            $reader = [IO.StreamReader]::new($tls, [Text.Encoding]::ASCII)
            $writer = [IO.StreamWriter]::new($tls, [Text.Encoding]::ASCII)
            $writer.AutoFlush = $true
            if ($reader.ReadLine() -ne 'POST /api/server-agent/v1/report HTTP/1.1') { throw 'Unexpected request.' }
            $headers = @{}
            while ($line = $reader.ReadLine()) {
                $key, $value = $line -split ': ', 2
                $headers[$key] = $value
            }
            if ($headers.Authorization -cne ('Bearer ' + $State.Token)) { throw 'Incorrect credential.' }
            if ($headers.Expect -eq '100-continue') { $writer.Write("HTTP/1.1 100 Continue`r`n`r`n") }
            $length = [int]$headers.'Content-Length'
            if ($length -le 0 -or $length -gt 4194304) { throw 'Invalid length.' }
            $chars = [char[]]::new($length)
            if ($reader.ReadBlock($chars, 0, $length) -ne $length) { throw 'Truncated report.' }
            $report = ConvertFrom-Json -InputObject (-join $chars)
            if ($report.kind -eq 'virtualization') {
                # The Hyper-V report of the same service. The runner need not have the
                # role: the report then says so, and never lists a machine it did not read.
                if ($report.distro -ne 'windows' -or $report.schema_version -ne 1 -or
                    $report.hyperv.status -notin 'ok', 'absent', 'failed' -or
                    ($report.hyperv.status -ne 'ok' -and $null -ne $report.hyperv.PSObject.Properties['machines'])) {
                    throw 'Unexpected virtualization report.'
                }
                $writer.Write("HTTP/1.1 204 No Content`r`nConnection: close`r`n`r`n")
                continue
            }
            if ($report.kind -eq 'posture') {
                # The security posture report of the same service. Every reading says
                # whether it was read; a firewall that was read names its three profiles.
                $states = foreach ($check in 'updates', 'packages', 'firewall', 'defender') {
                    $status = $report.$check.status
                    if ($status -notin 'ok', 'unavailable', 'error') { throw "Unexpected $check reading." }
                    "$check $status"
                }
                if ($report.distro -ne 'windows' -or $report.source -ne 'windows' -or $report.schema_version -ne 1 -or
                    ($report.packages.status -eq 'ok' -and
                     ($report.packages.manager -cne 'windows' -or $report.packages.total -lt @($report.packages.rows).Count -or
                      @($report.packages.rows | Where-Object { $_ -cnotmatch '^KB[0-9]{4,9}\z' }).Count)) -or
                    ($report.firewall.status -eq 'ok' -and
                     (($report.firewall.profiles | ForEach-Object { $_.name }) -join ',') -cne 'domain,private,public')) {
                    throw 'Unexpected posture report.'
                }
                $writer.Write("HTTP/1.1 204 No Content`r`nConnection: close`r`n`r`n")
                $State.Posture = $states -join ', '
                continue
            }
            if ($report.kind -ne 'health' -or $report.distro -ne 'windows' -or
                $report.schema_version -ne 1) { throw 'Unexpected health report.' }
            $memory = $report.memory_percent
            $uptime = $report.uptime_seconds
            # Windows PowerShell reads a JSON number with a fraction as a decimal.
            if (($memory -isnot [decimal] -and $memory -isnot [double] -and $memory -isnot [long] -and $memory -isnot [int]) -or
                -not ($memory -gt 0 -and $memory -le 100)) { throw 'Missing or invalid memory reading.' }
            if (($uptime -isnot [long] -and $uptime -isnot [int]) -or $uptime -le 0) {
                throw 'Missing or invalid uptime reading.'
            }
            # Compare the restricted WMI result with SCM in the runner's context.
            $expected = switch ((Get-Service -Name W32Time).Status) {
                'Running' { 'active' }
                'Stopped' { 'inactive' }
                'Paused'  { 'paused' }
                default   { throw 'W32Time is changing state.' }
            }
            if ($report.services.W32Time -cne $expected) { throw "Expected W32Time to be $expected." }
            $writer.Write("HTTP/1.1 204 No Content`r`nConnection: close`r`n`r`n")
            $State.LastReport = $connected
        } catch {
            $State.Error = $_.Exception.Message
        } finally {
            $client.Dispose()
        }
    }
}

$certs = @()
try {
    $signer = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=Plexus CI $([guid]::NewGuid())" -CertStoreLocation Cert:\LocalMachine\My
    $certs += $signer
    $pin = $signer.Thumbprint
    $publisher = "Cert:\LocalMachine\TrustedPublisher\$pin"
    $https = New-SelfSignedCertificate -DnsName localhost -CertStoreLocation Cert:\LocalMachine\My
    $certs += $https
    foreach ($cert in $certs) {
        $path = Join-Path $env:RUNNER_TEMP "$($cert.Thumbprint).cer"
        $null = Export-Certificate -Cert $cert -FilePath $path
        $null = Import-Certificate -FilePath $path -CertStoreLocation Cert:\LocalMachine\Root
        Remove-Item -LiteralPath $path
    }
    $listen.Start()
    $port = $listen.LocalEndpoint.Port
    $null = $server.AddScript($receive).AddArgument($listen).AddArgument($https).AddArgument($state)
    $serverTask = $server.BeginInvoke()
    $first = New-Package '1.0.0'
    $next = New-Package '1.1.0'
    $lock = [IO.File]::Open($lockPath, 'CreateNew', 'ReadWrite', 'None')
    try { Invoke-Install $first '' 'Another Plexus server agent installer' }
    finally { $lock.Dispose(); [IO.File]::Delete($lockPath) }

    # Simulate cancellation at the token prompt. A retry uses the saved config.
    Invoke-Install $first '' 'not a server agent token'
    $saved = (Get-FileHash "$data\config.json").Hash
    Invoke-Install $first $state.Token
    Wait-ForReport 0
    $initial = Assert-Installation '1.0.0'
    # The service sends its first security posture report at start. The update
    # search can be slow on a fresh runner, so allow it its own time.
    $deadline = [DateTime]::UtcNow.AddMinutes(10)
    while (-not $state.Posture) {
        if ([DateTime]::UtcNow -gt $deadline) { throw "No security posture report. $($state.Error)" }
        Start-Sleep -Milliseconds 500
    }
    Write-Host "Received a security posture report: $($state.Posture)."
    $encrypted = (Get-FileHash "$data\token.bin").Hash
    Restart-Service $name
    $restarted = Assert-Installation '1.0.0'
    if ($restarted -eq $initial) { throw 'The service did not restart.' }
    Wait-ForReport ([Diagnostics.Stopwatch]::GetTimestamp())

    # A failed update must leave the old process in service. The next try
    # has to recover even with a partial staging directory left behind.
    $broken = New-Package '1.0.1'
    [IO.File]::WriteAllText("$broken\Send-PlexusReport.ps1", '# unsigned')
    Invoke-Install $broken '' 'unexpected signature'
    if ((Assert-Installation '1.0.0') -ne $restarted) { throw 'A rejected update interrupted the service.' }
    Invoke-Install $next
    $updated = Assert-Installation '1.1.0'
    if ($updated -eq $restarted) { throw 'Update did not replace the service process.' }
    # The installer can return after a failed first report. Require the new
    # process to deliver a fresh one after its identity has been confirmed.
    Wait-ForReport ([Diagnostics.Stopwatch]::GetTimestamp())
    if ((Assert-Installation '1.1.0') -ne $updated) { throw 'Updated service exited during reporting.' }
    if ((Test-Path "$program\1.0.0") -or (Get-FileHash "$data\config.json").Hash -ne $saved -or
        (Get-FileHash "$data\token.bin").Hash -ne $encrypted) { throw 'Update did not preserve settings and token.' }
    & "$next\Uninstall-PlexusServerAgent.ps1" -KeepConfig
    Assert-Removed -KeepConfig
    if (Test-Path $publisher) { throw 'The installed publisher was not removed.' }

    # An operator's pre-existing publisher must survive removal.
    $store = [Security.Cryptography.X509Certificates.X509Store]::new('TrustedPublisher', 'LocalMachine')
    $store.Open('ReadWrite')
    try { $store.Add($signer) } finally { $store.Close() }
    $before = [Diagnostics.Stopwatch]::GetTimestamp()
    Invoke-Install $next $state.Token
    Wait-ForReport $before
    & "$next\Uninstall-PlexusServerAgent.ps1"
    Assert-Removed
    if (-not (Test-Path $publisher)) { throw 'Removed a pre-existing publisher.' }
} finally {
    $listen.Stop()
    $server.Dispose()
    if ($first -and ((Test-Path $program) -or (Test-Path $data))) {
        & "$first\Uninstall-PlexusServerAgent.ps1" -ErrorAction Continue
    }
    foreach ($cert in $certs) {
        foreach ($store in 'Root', 'TrustedPublisher', 'My') {
            $path = "Cert:\LocalMachine\$store\$($cert.Thumbprint)"
            if (Test-Path $path) { Remove-Item -LiteralPath $path -DeleteKey:($store -eq 'My') }
        }
    }
    if (Test-Path $temp) { Remove-Item -LiteralPath $temp -Recurse -Force }
}
