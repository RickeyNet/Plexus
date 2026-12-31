#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
Install or update the Plexus Windows Server health and security posture reporting service.
.DESCRIPTION
Run from a signed package in elevated 64-bit Windows PowerShell. Supply the
expected signing certificate thumbprint independently. -TrustPublisher adds
that publisher to the machine store if missing; its chain must already be
trusted. Only a first install needs -Server and a token (prompt or stdin).
Run the next release's installer to update, or rerun to finish an interrupted
install. Existing settings and tokens take precedence over install options.
.EXAMPLE
.\Install-PlexusServerAgent.ps1 -PublisherThumbprint $pin -Server https://plexus.example.com -Services W32Time -Volumes C:
#>
[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Install')]
    [ValidatePattern('^[0-9a-fA-F]{40}\z')][string]$PublisherThumbprint,
    [Parameter(ParameterSetName = 'Install')][switch]$TrustPublisher,
    [Parameter(ParameterSetName = 'Install')][string]$Server,
    [Parameter(ParameterSetName = 'Install')][string[]]$Services = @(),
    [Parameter(ParameterSetName = 'Install')][string[]]$Volumes = @('C:'),
    [Parameter(ParameterSetName = 'Install')][ValidateSet('offline', 'online')][string]$UpdateSearch = 'offline',
    [Parameter(Mandatory, ParameterSetName = 'Remove')][switch]$Remove,
    [Parameter(ParameterSetName = 'Remove')][switch]$KeepConfig
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage' -or
    $PSVersionTable.PSEdition -ne 'Desktop' -or -not [Environment]::Is64BitProcess) {
    throw 'Use elevated, 64-bit Windows PowerShell 5.1 in Full Language mode.'
}

$name = 'PlexusServerAgent'
$programs = [Environment]::GetFolderPath('ProgramFiles')
$common = [Environment]::GetFolderPath('CommonApplicationData')
$code = Join-Path $programs 'Plexus\ServerAgent'
$data = Join-Path $common 'Plexus\ServerAgent'
$config = Join-Path $data 'config.json'
$token = Join-Path $data 'token.bin'
$state = Join-Path $data 'state'
$stateFiles = 'events.json', 'events.json.new'
$stage = Join-Path $code '.staging'
$sc = Join-Path ([Environment]::SystemDirectory) 'sc.exe'
$compiler = Join-Path ([Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()) 'csc.exe'
$files = 'Install-PlexusServerAgent.ps1', 'Uninstall-PlexusServerAgent.ps1', 'Send-PlexusReport.ps1',
         'PlexusServerAgent.psd1', 'PlexusServerAgent.psm1'
$versionPattern = '\d+\.\d+\.\d+(?:\.\d+)?'
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
# Resolve the well-known SID before the service exists, on any display language.
if (-not [IO.File]::Exists($sc)) { throw "Missing prerequisite: $sc" }
$identity = & $sc showsid $name
if ($LASTEXITCODE -or ($identity -join ' ') -notmatch 'S-1-5-80-(?:\d+-){4}\d+') {
    throw 'Cannot resolve the Windows service identity.'
}
$reader = [Security.Principal.SecurityIdentifier]::new($Matches[0])

function Assert-SafePath([string]$Path) {
    # In particular, don't follow a pre-created junction under ProgramData.
    if ([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing a link at $Path."
    }
    $acl = Get-Acl -LiteralPath $Path
    $sid = [Security.Principal.SecurityIdentifier]
    $raw = [Security.AccessControl.RawSecurityDescriptor]::new($acl.GetSecurityDescriptorBinaryForm(), 0)
    if ($acl.GetOwner($sid) -notin @($admins, $system) -or $null -eq $raw.DiscretionaryAcl) {
        throw "Check the owner and permissions of $Path."
    }
    $read = [int][Security.AccessControl.FileSystemRights]'ReadAndExecute, Synchronize'
    foreach ($rule in $acl.GetAccessRules($true, $true, $sid)) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference -notin @($admins, $system) -and
            -not ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) -and
            ([int]$rule.FileSystemRights -band (-bnot $read))) {
            throw "Only SYSTEM and Administrators may write to $Path."
        }
    }
}

function Initialize-Folder([string]$Path, [switch]$Parent) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($account in $admins, $system, $reader) {
        $rights = if ($account -eq $reader) { 'ReadAndExecute' } else { 'FullControl' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $account, $rights, 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
    }
    # Supply the DACL at creation, before any data is written.
    $null = [IO.Directory]::CreateDirectory($Path, $acl)
    Assert-SafePath $Path
    if (-not $Parent) { [IO.Directory]::SetAccessControl($Path, $acl) }
}

function Initialize-StateFolder {
    # The one folder the service may write to. It holds where each Windows log
    # was read to (record numbers in events.json), no setting and no program.
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($account in $admins, $system, $reader) {
        $rights = if ($account -eq $reader) { 'Modify' } else { 'FullControl' }
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            $account, $rights, 'ContainerInherit, ObjectInherit', 'None', 'Allow'))
    }
    $null = [IO.Directory]::CreateDirectory($state, $acl)
    if ([IO.File]::GetAttributes($state) -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing a link at $state."
    }
    [IO.Directory]::SetAccessControl($state, $acl)
}

function Remove-StateFolder {
    if (-not [IO.Directory]::Exists($state)) { return }
    foreach ($item in Get-ChildItem -LiteralPath $state -Force) {
        if ($item.PSIsContainer -or $item.Name -notin $stateFiles) {
            throw "Unexpected file in $state. Check it before removing the service."
        }
        [IO.File]::Delete($item.FullName)
    }
    [IO.Directory]::Delete($state)
}

function Set-ProgramOwner([string]$Path) {
    # An elevated shell can still create files owned by the individual user.
    $acl = Get-Acl -LiteralPath $Path
    $acl.SetOwner($admins)
    [IO.File]::SetAccessControl($Path, $acl)
    Assert-SafePath $Path
}

function Get-AgentService {
    $service = Get-CimInstance Win32_Service -Filter "Name='$name'"
    if ($service) {
        $expected = '^"' + [regex]::Escape($code) + '\\' + $versionPattern + '\\PlexusServerAgent\.exe"$'
        if ($service.PathName -notmatch $expected -or $service.StartName -ne 'NT AUTHORITY\LocalService') {
            throw "An unrelated service already uses the name $name."
        }
    }
    return $service
}

function Invoke-ServiceControl([string[]]$Arguments) {
    & $sc @Arguments
    if ($LASTEXITCODE) { throw "Service control failed: $($Arguments[0]) ($LASTEXITCODE)." }
}

function Stop-AgentService($Service) {
    # SCM can report Stopped just before the process releases the old image.
    if ($Service.State -eq 'Stopped') { return }
    $process = $null
    if ($Service.ProcessId) { $process = Get-Process -Id $Service.ProcessId -ErrorAction SilentlyContinue }
    try {
        if ($process) { $null = $process.Handle }
        Stop-Service -Name $name
        if ($process -and -not $process.WaitForExit(15000)) { throw 'Service process is still exiting. Retry setup.' }
    } finally {
        if ($process) { $process.Dispose() }
    }
}

function Remove-Version([string]$Path) {
    if (-not [IO.Directory]::Exists($Path)) { return }
    Assert-SafePath $Path
    foreach ($item in Get-ChildItem -LiteralPath $Path -Force) {
        if ($item.PSIsContainer -or $item.Name -notin ($files + @('PlexusServerAgent.exe', 'host.cs'))) {
            throw "Unexpected file in $Path. Check it before removing this version."
        }
        [IO.File]::Delete($item.FullName)
    }
    [IO.Directory]::Delete($Path)
}

function Remove-Agent {
    $service = Get-AgentService
    if ($service) {
        Stop-AgentService $service
        # 1072: a previous run already marked it for deletion.
        & $sc delete $name
        if ($LASTEXITCODE -notin 0, 1072) { throw "Service control failed: delete ($LASTEXITCODE)." }
    }
    # Windows drops a deleted service only when its last open handle closes.
    # Wait for that, so the name is free for a reinstall on return.
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while (Get-Service -Name $name -ErrorAction SilentlyContinue) {
        if ([DateTime]::UtcNow -gt $deadline) {
            throw 'Windows has not finished removing the service. Close Services and Event Viewer, then retry.'
        }
        Start-Sleep -Milliseconds 250
    }
    if ([IO.Directory]::Exists($data)) {
        foreach ($item in Get-ChildItem -LiteralPath $data -Force -File) {
            if ($item.Name -match '^token\.bin(?:\.[a-f0-9]{32})?(?:\.new)?$' -or
                $item.Name -eq 'config.json.new' -or ($item.Name -eq 'config.json' -and -not $KeepConfig)) {
                [IO.File]::Delete($item.FullName)
            }
        }
        # A reinstall reads each chosen log from its newest event on.
        Remove-StateFolder
        if ($KeepConfig -and [IO.File]::Exists($config)) {
            Assert-SafePath $config
            $acl = Get-Acl -LiteralPath $config
            $acl.SetAccessRuleProtection($true, $false)
            $acl.PurgeAccessRules($reader)
            [IO.File]::SetAccessControl($config, $acl)
        } else {
            [IO.Directory]::Delete($data)
        }
    }
    if ([IO.Directory]::Exists($code)) {
        foreach ($item in Get-ChildItem -LiteralPath $code -Force) {
            if ($item.Name -match "^$versionPattern`$" -or $item.Name -eq '.staging') {
                Remove-Version $item.FullName
            } elseif ($item.Name -match '^publisher-([a-f0-9]{40})$') {
                $certPath = "Cert:\LocalMachine\TrustedPublisher\$($Matches[1])"
                if (Test-Path -LiteralPath $certPath) { Remove-Item -LiteralPath $certPath }
                [IO.File]::Delete($item.FullName)
            } elseif ($item.Name -eq 'event-source') {
                if ([Diagnostics.EventLog]::SourceExists($name)) { Remove-EventLog -Source $name }
                [IO.File]::Delete($item.FullName)
            }
        }
        [IO.Directory]::Delete($code)
    }
    foreach ($path in $code, $data) {
        $parent = Split-Path $path
        if ([IO.Directory]::Exists($parent) -and -not [IO.Directory]::GetFileSystemEntries($parent).Length) {
            [IO.Directory]::Delete($parent)
        }
    }
    Write-Host 'Removed the service. Revoke the server token in Plexus.'
}

function New-ServiceHost([int]$Interval, [int]$PostureInterval, [int]$VirtualizationInterval) {
    # Compile only this signed source, with the .NET Framework on the server.
    # SCM needs a ServiceBase entry point; each report still runs in a fresh
    # PowerShell process with the service token, no profile and a hard deadline.
    # Health and security posture run on their own threads, so a slow update
    # search never delays the heartbeat. A refused or failed posture report
    # (one sent too soon after a restart, for example) is tried again after
    # five minutes. The Hyper-V inventory has its own thread too: reading a
    # server with many virtual machines never delays the heartbeat either.
    $source = @'
using System;
using System.Diagnostics;
using System.IO;
using System.ServiceProcess;
using System.Threading;

sealed class Agent : ServiceBase {
    readonly ManualResetEvent stop = new ManualResetEvent(false);
    Thread[] workers;
    public static void Main() { Run(new Agent()); }
    Agent() { ServiceName = "PlexusServerAgent"; AutoLog = false; CanShutdown = true; }
    protected override void OnStart(string[] args) {
        stop.Reset();
        workers = new Thread[] {
            new Thread(() => ReportLoop("health", "Health", INTERVAL * 1000L, INTERVAL * 1000L, 120000, 204, 1)),
            new Thread(() => ReportLoop("posture", "Security posture", POSTURE * 1000L, 300000, 900000, 205, 2)),
            new Thread(() => ReportLoop("virtualization", "Virtualization", HYPERV * 1000L, 300000, 240000, 206, 3))
        };
        foreach (Thread worker in workers) worker.Start();
    }
    protected override void OnShutdown() { OnStop(); }
    protected override void OnStop() { stop.Set(); foreach (Thread worker in workers) worker.Join(); }

    void ReportLoop(string kind, string label, long interval, long retry, long deadline, int acceptedId, int failedId) {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        var command = new ProcessStartInfo {
            FileName = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            Arguments = "-NoProfile -NonInteractive -ExecutionPolicy AllSigned -File \"" +
                        Path.Combine(folder, "Send-PlexusReport.ps1") + "\" " + kind,
            WorkingDirectory = folder, UseShellExecute = false, CreateNoWindow = true
        };
        bool? previous = null;
        long wait;
        var clock = new Stopwatch();
        do {
            clock.Restart();
            bool accepted = false;
            try {
                using (var child = Process.Start(command)) {
                    while (!child.WaitForExit(250)) {
                        if (stop.WaitOne(0) || clock.ElapsedMilliseconds >= deadline) {
                            child.Kill();
                            child.WaitForExit();
                            break;
                        }
                    }
                    accepted = child.ExitCode == 0;
                }
            } catch (System.ComponentModel.Win32Exception) {
            } catch (InvalidOperationException) { }
            if (stop.WaitOne(0)) return;
            if (previous != accepted) {
                try {
                    EventLog.WriteEntry(label + (accepted ? " report accepted (HTTP 204)." : " report failed."),
                        accepted ? EventLogEntryType.Information : EventLogEntryType.Warning, accepted ? acceptedId : failedId);
                } catch (Exception) { /* Logging must not stop reporting. */ }
                previous = accepted;
            }
            wait = (accepted ? interval : retry) - clock.ElapsedMilliseconds;
        } while (!stop.WaitOne((int)Math.Max(1000, wait)));
    }
}
'@
    $cs = Join-Path $stage 'host.cs'
    $exe = Join-Path $stage 'PlexusServerAgent.exe'
    [IO.File]::WriteAllText($cs, $source.Replace('INTERVAL', [string]$Interval).Replace('POSTURE', [string]$PostureInterval).Replace('HYPERV', [string]$VirtualizationInterval))
    & $compiler /nologo /noconfig /target:winexe /reference:System.dll /reference:System.ServiceProcess.dll "/out:$exe" $cs
    if ($LASTEXITCODE) { throw 'Could not build the Windows service host.' }
    [IO.File]::Delete($cs)
    Set-ProgramOwner $exe
}

function Install-Agent {
    $os = Get-CimInstance Win32_OperatingSystem
    if ($os.ProductType -eq 1 -or $os.BuildNumber -notin '17763', '20348', '26100') {
        throw 'Requires Windows Server 2019, 2022 or 2025.'
    }
    Write-Host "Effective execution policy: $(Get-ExecutionPolicy)"
    foreach ($tool in $compiler, (Join-Path $PSHOME 'powershell.exe')) {
        if (-not [IO.File]::Exists($tool)) { throw "Missing prerequisite: $tool" }
    }
    $service = Get-AgentService
    foreach ($path in $code, $data) {
        Initialize-Folder (Split-Path $path) -Parent
        Initialize-Folder $path
    }
    Initialize-StateFolder
    Remove-Version $stage
    Initialize-Folder $stage
    foreach ($file in $files) {
        $copy = Join-Path $stage $file
        [IO.File]::Copy((Join-Path $PSScriptRoot $file), $copy)
        Set-ProgramOwner $copy
        $signature = Get-AuthenticodeSignature -LiteralPath $copy
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Thumbprint -ne $PublisherThumbprint) {
            throw "Missing, invalid or unexpected signature on $file."
        }
    }
    if (-not (Test-Path -LiteralPath "Cert:\LocalMachine\TrustedPublisher\$PublisherThumbprint")) {
        if (-not $TrustPublisher) { throw 'Trust the signing publisher first or specify -TrustPublisher.' }
        # Record ownership before changing a machine store so removal can resume.
        [IO.File]::WriteAllText((Join-Path $code "publisher-$PublisherThumbprint"), '')
        $store = [Security.Cryptography.X509Certificates.X509Store]::new('TrustedPublisher', 'LocalMachine')
        $store.Open('ReadWrite')
        try { $store.Add($signature.SignerCertificate) } finally { $store.Close() }
    }
    $manifest = Join-Path $stage 'PlexusServerAgent.psd1'
    $version = (Import-PowerShellDataFile -LiteralPath $manifest).ModuleVersion
    if ($version -notmatch "^$versionPattern`$") { throw 'Invalid agent version.' }
    $release = Join-Path $code $version
    Import-Module $manifest -Force
    New-ServiceHost (Get-PlexusProtocol).HealthInterval (Get-PlexusProtocol).PostureInterval (Get-PlexusProtocol).VirtualizationInterval

    if (-not [IO.File]::Exists($config)) {
        if ([IO.File]::Exists($token)) { throw 'Restore config.json before reusing an existing token.' }
        if (-not $Server) { throw 'Supply -Server for a new install.' }
        $settings = @{ config_version = 1; server = $Server; services = $Services; volumes = $Volumes; update_search = $UpdateSearch.ToLowerInvariant() }
        $pending = "$config.new"
        [IO.File]::Delete($pending)
        [IO.File]::WriteAllText($pending, (ConvertTo-PlexusJson $settings))
        Protect-PlexusAgentFile $pending
        $null = Read-PlexusAgentConfig $pending
        [IO.File]::Move($pending, $config)
    } else {
        $null = Read-PlexusAgentConfig $config
        Protect-PlexusAgentFile $config
    }
    if ([IO.File]::Exists($token)) {
        $null = Read-PlexusAgentToken $token
        Protect-PlexusAgentFile $token
    } else {
        Set-PlexusServerAgentToken -ConfigDirectory $data
    }
    if (-not [Diagnostics.EventLog]::SourceExists($name)) {
        [IO.File]::WriteAllText((Join-Path $code 'event-source'), '')
        New-EventLog -LogName Application -Source $name
    }

    # Publish a whole directory. An interruption before the SCM switch leaves
    # the old path bootable; afterwards the new path is already complete.
    if ([IO.Directory]::Exists($release)) {
        Assert-SafePath $release
        foreach ($file in $files) {
            $installed = Join-Path $release $file
            Assert-SafePath $installed
            if ((Get-FileHash -LiteralPath $installed).Hash -ne (Get-FileHash -LiteralPath (Join-Path $stage $file)).Hash) {
                throw 'Different files already use this version. Increase ModuleVersion and sign the package again.'
            }
        }
        Remove-Version $stage
    } else {
        [IO.Directory]::Move($stage, $release)
    }
    $exe = Join-Path $release 'PlexusServerAgent.exe'
    Assert-SafePath $exe
    $image = '"' + $exe + '"'
    if (-not $service) {
        $options = @{ Name = $name; DisplayName = 'Plexus Server Agent'; PathName = $image
                      StartName = 'NT AUTHORITY\LocalService'; StartMode = 'Disabled'; ServiceType = [byte]16
                      ErrorControl = [byte]1; DesktopInteract = $false }
        $created = Invoke-CimMethod -ClassName Win32_Service -MethodName Create -Arguments $options
        if ($created.ReturnValue) { throw "Cannot create service ($($created.ReturnValue))." }
        $service = Get-AgentService
    }
    Invoke-ServiceControl @('sidtype', $name, 'unrestricted')
    Invoke-ServiceControl @('privs', $name, 'SeChangeNotifyPrivilege')
    Stop-AgentService $service
    try {
        $changed = Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{ PathName = $image; StartMode = 'Automatic' }
        if ($changed.ReturnValue) { throw "Cannot configure service ($($changed.ReturnValue))." }
        $started = Get-Date
        Start-Service -Name $name
    } catch {
        if ($service.State -eq 'Running' -and $service.PathName -ne $image) {
            $rollback = Invoke-CimMethod -InputObject $service -MethodName Change -Arguments @{ PathName = $service.PathName }
            if (-not $rollback.ReturnValue) { Start-Service -Name $name }
        }
        throw
    }
    foreach ($dir in Get-ChildItem -LiteralPath $code -Directory -Force) {
        if ($dir.Name -match "^$versionPattern`$" -and $dir.Name -ne $version) { Remove-Version $dir.FullName }
    }
    $since = $started.ToUniversalTime().ToString('o')
    $filter = "*[System[Provider[@Name='$name'] and (EventID=204 or EventID=1) and TimeCreated[@SystemTime >= '$since']]]"
    do {
        Start-Sleep -Seconds 1
        $event = Get-WinEvent -LogName Application -FilterXPath $filter -MaxEvents 1 -ErrorAction SilentlyContinue
        if ($event) {
            if ($event.Id -eq 204) { Write-Host 'Plexus accepted the first health report (HTTP 204).' }
            else { Write-Warning 'First health report failed. Check the settings, token and HTTPS trust. The service will retry.' }
            return
        }
    } while ((Get-Date) -lt $started.AddSeconds(125))
    Write-Warning 'Could not confirm HTTP 204. Check the Application log and the last check-in in Plexus.'
}

# One machine-wide lock, including removal. The kernel drops it on process
# exit, so a cancelled prompt or reboot never requires deleting a stale lock.
$lockPath = Join-Path $programs 'PlexusServerAgent.install.lock'
try {
    # Typed values: PowerShell reads the text 'DeleteOnClose' as useAsync = true.
    $lock = [IO.FileStream]::new($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite,
        [IO.FileShare]::None, 1, [IO.FileOptions]::DeleteOnClose)
} catch [IO.IOException] {
    throw 'Another Plexus server agent installer is running.'
}
try {
    foreach ($path in $code, $data) {
        foreach ($part in (Split-Path $path), $path) {
            if (Test-Path -LiteralPath $part) { Assert-SafePath $part }
        }
    }
    if ($Remove) { Remove-Agent } else { Install-Agent }
} finally {
    $lock.Dispose()
}
