param(
    [ValidateSet('install','start','stop','restart','enable','disable','uninstall','startup')]
    [string]$Action = 'install',
    [switch]$Repair
)
$ErrorActionPreference = 'Stop'
$AppDir = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$TaskName = 'BJTU-Autologin'
$Script = Join-Path $AppDir 'src\autologin.py'
$Manager = Join-Path $AppDir 'src\bjtu.py'
$LegacyArgs = '-I -B "' + (Join-Path $AppDir 'autologin_v4.py') + '"'
$TaskArgs = '-I -B "' + $Script + '"'
$userId = [Security.Principal.WindowsIdentity]::GetCurrent().Name

# Keep the unexpanded PATH and its registry type (e.g. %USERPROFILE%).
$BinDir = Join-Path $PSScriptRoot 'bin'
$PathReceipt = Join-Path $PSScriptRoot '.bjtu-path'

function Read-UserPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    try {
        if ($key) {
            $value = $key.GetValue('Path', $null, 'DoNotExpandEnvironmentNames')
            if ($null -ne $value) {
                $script:PathKind = $key.GetValueKind('Path')
                return [string]$value
            }
        }
        $script:PathKind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        return ''
    } finally { if ($key) { $key.Dispose() } }
}

function Write-UserPath([string]$Value) {
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try {
        if ($Value) { $key.SetValue('Path', $Value, $script:PathKind) }
        else { $key.DeleteValue('Path', $false) }
    } finally { $key.Dispose() }
    try {
        if (!('BjtuEnvironment' -as [type])) {
            Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class BjtuEnvironment {
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint msg, UIntPtr w,
        string data, uint flags, uint timeout, out UIntPtr result);
}
"@
        }
        $result = [UIntPtr]::Zero
        [void][BjtuEnvironment]::SendMessageTimeout([IntPtr]65535, 26, [UIntPtr]::Zero, 'Environment', 2, 1000, [ref]$result)
    } catch { Write-Warning '请重新登录以刷新终端环境变量。' }
}

function Register-BjtuCommand {
    if ($BinDir -match '[;%]') { throw '安装路径包含分号或百分号，无法安全注册命令。' }
    $entry = Join-Path $BinDir 'bjtu.cmd'
    if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw '缺少 src\windows\bin\bjtu.cmd' }
    & $entry --version | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'bjtu 命令无法启动，请检查 py.exe 或 python.exe 是否在 PATH 中。' }
    $other = Get-Command bjtu -All -ErrorAction SilentlyContinue | Where-Object {
        $_.Source -ne $entry
    }
    if ($other) { throw '已有其他同名 bjtu 命令，未修改 PATH。' }
    $raw = Read-UserPath
    foreach ($part in ($raw -split ';')) {
        if ([Environment]::ExpandEnvironmentVariables($part.Trim().Trim('"')).TrimEnd('\') -eq $BinDir) { return }
    }
    $updated = if ($raw) { "$raw;$BinDir" } else { $BinDir }
    if ($updated.Length -ge 32767) { throw '用户 PATH 长度超限。' }
    $hadReceipt = Test-Path -LiteralPath $PathReceipt
    if (!$hadReceipt) { [IO.File]::WriteAllText($PathReceipt, $BinDir) }
    elseif ([IO.File]::ReadAllText($PathReceipt) -ne $BinDir) { throw '命令注册记录与安装目录不符。' }
    try { Write-UserPath $updated }
    catch {
        if (!$hadReceipt) { Remove-Item -LiteralPath $PathReceipt }
        throw
    }
}

function Unregister-BjtuCommand {
    if (!(Test-Path -LiteralPath $PathReceipt -PathType Leaf)) { return }
    if ([IO.File]::ReadAllText($PathReceipt) -ne $BinDir) { throw '命令注册记录不匹配，保留 PATH。' }
    $raw = Read-UserPath
    $parts = [Collections.Generic.List[string]]::new()
    foreach ($part in ($raw -split ';')) { $parts.Add($part) }
    for ($i = $parts.Count - 1; $i -ge 0; $i--) {
        if ($parts[$i] -eq $BinDir) {
            $parts.RemoveAt($i)
            Write-UserPath ($parts -join ';')
            break
        }
    }
    Remove-Item -LiteralPath $PathReceipt
}

function Get-BjtuTask {
    $existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
    if ($existing -and (@($existing.Actions).Count -ne 1 -or
        $existing.Actions[0].Arguments -notin @($TaskArgs, $LegacyArgs) -or
        $existing.Actions[0].WorkingDirectory -ne $AppDir -or
        $existing.Principal.RunLevel -ne 'Limited')) {
        throw '已存在其他目录或版本的 BJTU 任务，请先使用原安装目录管理该任务。'
    }
    return $existing
}

function Test-BjtuWorker {
    # Task Scheduler can report Ready while pythonw still holds the singleton mutex.
    $workers = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction Stop
    foreach ($worker in $workers) {
        if ($worker.CommandLine -and ($worker.CommandLine.EndsWith(" $TaskArgs", [StringComparison]::OrdinalIgnoreCase) -or
            $worker.CommandLine.EndsWith(" $LegacyArgs", [StringComparison]::OrdinalIgnoreCase))) {
            return $true
        }
    }
    return $false
}

function Stop-BjtuTask {
    if ((Get-BjtuTask).State -eq 'Running') {
        Stop-ScheduledTask -TaskName $TaskName -TaskPath '\'
    }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        if ((Get-BjtuTask).State -notin 'Running','Queued' -and !(Test-BjtuWorker)) { return }
        Start-Sleep -Milliseconds 250
    } while ($timer.Elapsed.TotalSeconds -lt 30)
    throw '当前目录的后台未正常停止，已取消后续操作。'
}

function Add-BjtuWirelessProfile {
    $config = (Get-Content -Raw -LiteralPath (Join-Path $AppDir 'config.json') -Encoding UTF8 | ConvertFrom-Json)
    if ($config.mode -eq "wired" -or !$config.auto_connect_wifi -or $env:BJTU_KEEP_NETWORK -eq "1") { return }
    $Ssid = $config.ssid
    if ($Ssid -ne 'web.wlan.bjtu') { return }
    $null = & netsh.exe wlan show profile "name=$Ssid" 2>&1
    if ($LASTEXITCODE -eq 0) { return }
$profileXml = @'
<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>web.wlan.bjtu</name>
    <SSIDConfig>
        <SSID>
            <name>web.wlan.bjtu</name>
        </SSID>
    </SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>manual</connectionMode>
    <MSM>
        <security>
            <authEncryption>
                <authentication>open</authentication>
                <encryption>none</encryption>
                <useOneX>false</useOneX>
            </authEncryption>
        </security>
    </MSM>
</WLANProfile>
'@
$profilePath = [IO.Path]::GetTempFileName()
try {
    [System.IO.File]::WriteAllText($profilePath, $profileXml, (New-Object System.Text.UTF8Encoding($false)))
    $null = & netsh wlan add profile filename="$profilePath" user=current 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host '未能添加 WiFi 配置，需要时请手动连接校园 WiFi。'
    }
} catch {
    Write-Host '未能添加 WiFi 配置，需要时请手动连接校园 WiFi。'
} finally {
    Remove-Item -LiteralPath $profilePath -ErrorAction SilentlyContinue
}

}

function Find-Pythonw {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:BJTU_PYTHONW) { $candidates.Add($env:BJTU_PYTHONW) }
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $candidates.Add($cmd.Source) }
    try {
        $exe = & py -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) {
            $exePath = ([string]($exe | Select-Object -First 1)).Trim()
            if ($exePath) {
                $candidates.Add((Join-Path (Split-Path -Parent $exePath) 'pythonw.exe'))
            }
        }
    } catch { }
    foreach ($root in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore', 'HKLM:\Software\WOW6432Node\Python\PythonCore')) {
        if (Test-Path $root) {
            Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
                $installPath = Join-Path $_.PSPath 'InstallPath'
                if (Test-Path $installPath) {
                    $props = Get-ItemProperty $installPath -ErrorAction SilentlyContinue
                    if ($props.WindowedExecutablePath) { $candidates.Add([string]$props.WindowedExecutablePath) }
                    if ($props.ExecutablePath) {
                        $candidates.Add((Join-Path (Split-Path -Parent ([string]$props.ExecutablePath)) 'pythonw.exe'))
                    }
                }
            }
        }
    }
    $patterns = @('C:\Python3*\pythonw.exe',
                  (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\pythonw.exe'),
                  (Join-Path $env:ProgramFiles 'Python3*\pythonw.exe'))
    foreach ($pattern in $patterns) {
        Get-ChildItem $pattern -ErrorAction SilentlyContinue | ForEach-Object { $candidates.Add($_.FullName) }
    }
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        if (-not (Test-Path -LiteralPath $candidate)) { continue }
        $py = Join-Path (Split-Path -Parent $candidate) 'python.exe'
        if (-not (Test-Path -LiteralPath $py)) { continue }
        try {
            $ver = & $py -c "import sys; print(sys.version_info[0] * 100 + sys.version_info[1])" 2>$null
            if ($LASTEXITCODE -eq 0 -and [int]($ver | Select-Object -First 1) -ge 307) {
                return $candidate
            }
        } catch { }
    }
    return $null
}


$task = Get-BjtuTask
if ($Action -eq 'startup') {
    if (!$task -or $task.State -eq 'Disabled' -or @($task.Triggers).Count -ne 1) { exit 1 }
    if ($task.Triggers[0].Enabled) { 'enabled' } else { 'disabled' }
    exit 0
}
if ($Action -eq 'install') {
    Write-Host 'BJTU 校园网自动登录  /  Windows 安装'
    $Pythonw = Find-Pythonw
    if (!$Pythonw) { throw '请先安装 Python 3.7 或更高版本' }
    $Python = Join-Path (Split-Path -Parent $Pythonw) 'python.exe'
    foreach ($file in 'src\windows\bin\bjtu.cmd','src\bjtu.py','src\autologin.py','src\__init__.py',
                      'src\core\config.py','src\core\runtime.py','src\core\windows.py','src\core\manager.py',
                      'src\tui\menu.py','src\tui\terminal.py','src\assets\bjtu-intermediate.pem') {
        if (!(Test-Path -LiteralPath (Join-Path $AppDir $file) -PathType Leaf)) { throw "缺少 $file" }
    }
    if ($task -and !$Repair -and ![Console]::IsInputRedirected) {
        & $Python -I -B $Manager maintenance
        if ($LASTEXITCODE -ne 10) { exit $LASTEXITCODE }
    }
    & $Python -I -B $Manager init
    if ($LASTEXITCODE -ne 0) { throw '初始化失败' }
    Write-Host '正在启动后台并检查网络…'
    $wasRunning = $task -and $task.State -eq 'Running'
    $created = $false
    $replaced = $false
    $job = New-ScheduledTaskAction -Execute $Pythonw -Argument $TaskArgs -WorkingDirectory $AppDir
    if ($task) { Stop-BjtuTask }
    try {
        if ($task) {
            if ($task.Actions[0].Execute -ne $Pythonw -or $task.Actions[0].Arguments -ne $TaskArgs) {
                Set-ScheduledTask -TaskName $TaskName -TaskPath '\' -Action $job | Out-Null
                $replaced = $true
            }
        } else {
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
            $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
            $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
            Register-ScheduledTask -TaskName $TaskName -Action $job -Trigger $trigger -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
            $created = $true
        }
        Start-ScheduledTask -TaskName $TaskName -TaskPath '\'
        & $Python -I -B $Manager verify
        if ($LASTEXITCODE -ne 0 -or (Get-BjtuTask).State -ne 'Running') {
            throw '后台未就绪，请检查 logs 目录及其他实例'
        }
        Register-BjtuCommand
    } catch {
        $failure = $_
        Write-Warning '安装失败，正在恢复任务状态。当前目录中的配置和凭据已保留。'
        if ($created -or $task) {
            Stop-BjtuTask
            if ($created) {
                Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
            } elseif ($replaced) {
                Set-ScheduledTask -TaskName $TaskName -TaskPath '\' -Action $task.Actions | Out-Null
            }
            if ($wasRunning) { Start-ScheduledTask -TaskName $TaskName -TaskPath '\' }
        }
        throw $failure
    }
    try { Add-BjtuWirelessProfile } catch { Write-Warning '无线配置不可用，请按需手动连接。' }
    Write-Host "`n安装完成，后台已启动"
    Write-Host "  请保留安装目录  $AppDir"
    Write-Host "  打开管理器      新开 CMD 或 PowerShell，输入 bjtu"
    exit 0
}
if (!$task) {
    if ($Action -eq 'uninstall') { Unregister-BjtuCommand; exit 0 }
    throw '当前目录尚未安装，请先运行 install.bat'
}
if ($Action -in 'stop','restart','uninstall') { Stop-BjtuTask }
if ($Action -in 'start','restart') { Start-ScheduledTask -TaskName $TaskName -TaskPath '\' }
if ($Action -in 'enable','disable') {
    $trigger = $task.Triggers[0]
    $trigger.Enabled = ($Action -eq 'enable')
    Set-ScheduledTask -TaskName $TaskName -TaskPath '\' -Trigger $trigger | Out-Null
}
if ($Action -eq 'uninstall') {
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
    Unregister-BjtuCommand
    Write-Host '[OK] 已移除登录任务和命令注册，已打开的终端需重启后生效。'
}
