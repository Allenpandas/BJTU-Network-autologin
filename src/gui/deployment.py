"""Per-user installation of the Qt single-file distribution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import winreg

from src.core.config import VERSION, Store, atomic_json, read_json
from src.gui.portable import startup, stop, wait_ready
from src.core.runtime import status

EXE = 'BJTU-Autologin.exe'
KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\BJTU-Autologin'
MARK = '.bjtu-install.json'
SYSTEM = Path(os.environ['SystemRoot']) / 'System32'
PS = SYSTEM / 'WindowsPowerShell/v1.0/powershell.exe'


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def start(path, *args):
    return subprocess.Popen([str(path), *args], cwd=path.parent,
                            env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT='1'),
                            creationflags=subprocess.CREATE_NO_WINDOW)


def record():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY)
    except FileNotFoundError:
        return None
    with key:
        try:
            return {k: winreg.QueryValueEx(key, k)[0] for k in (
                'InstallLocation', 'DisplayVersion', 'InstallID', 'SHA256')}
        except FileNotFoundError as exc:
            raise ValueError('安装记录不完整，请检查原安装目录') from exc


def register(info):
    exe = Path(info['InstallLocation']) / EXE
    fields = dict(info, DisplayName='BJTU 校园网自动登录', DisplayIcon=str(exe),
                  UninstallString=f'"{exe}" --uninstall', ModifyPath=f'"{exe}" --repair')
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_WRITE) as key:
        for k, v in fields.items():
            winreg.SetValueEx(key, k, 0, winreg.REG_SZ, v)


def checked_home(info):
    path = Path(info['InstallLocation'])
    if not path.is_absolute() or path == path.parent or path.resolve() != path:
        raise ValueError('安装路径异常')
    if read_json(path / MARK).get('id') != info['InstallID']:
        raise ValueError('无法确认安装目录归属')
    exe = path / EXE
    if exe.is_symlink() or exe.resolve() != exe:
        raise ValueError('程序路径异常')
    return path


# Query the named task directly; never execute a script from its working directory.
TASK = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$s = New-Object -ComObject Schedule.Service
$s.Connect()
$root = $s.GetFolder('\')
try { $t = $root.GetTask('BJTU-Autologin') } catch {
    if ($_.Exception.HResult -eq -2147024894 -and $env:BJ_ACTION -eq 'inspect') { exit 0 }
    throw
}
$d = $t.Definition
$a = $d.Actions.Item(1)
$p = $a.WorkingDirectory
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$owner = $d.Principal.UserId
if ($owner -notlike 'S-1-*') {
    $owner = ([Security.Principal.NTAccount]::new($owner)).Translate([Security.Principal.SecurityIdentifier]).Value
}
if (!$p -or $d.Actions.Count -ne 1 -or $d.Principal.RunLevel -ne 0 -or
    $owner -ne $me.User.Value -or
    (Split-Path -Leaf $a.Path) -ne 'pythonw.exe' -or
    $a.Arguments -notin @(('-I -B "' + (Join-Path $p 'src\autologin.py') + '"'),
                          ('-I -B "' + (Join-Path $p 'autologin_v4.py') + '"'))) { throw 'Unknown task' }
if ($env:BJ_ACTION -eq 'inspect') {
    if ($t.Enabled -or $t.State -eq 4) {
        @{home=$p; running=($t.State -eq 4); enabled=$t.Enabled} | ConvertTo-Json -Compress
    }
    exit 0
}
if ($p -ne $env:BJ_HOME) { throw 'Task changed' }
if ($env:BJ_ACTION -eq 'pause') {
    $active = $t.State -eq 4
    $t.Enabled = $false
    if ($active) { $t.Stop(0) }
} elseif ($env:BJ_ACTION -eq 'restore') {
    $t.Enabled = $true
    if ($env:BJ_RUNNING -eq '1' -and $t.State -ne 4) { $null = $t.Run($null) }
    if ($env:BJ_ENABLED -eq '0') { $t.Enabled = $false }
}
"""


def script_task(action='inspect', old=None):
    old = old or {}
    env = dict(os.environ, BJ_ACTION=action, BJ_HOME=old.get('home', ''),
               BJ_RUNNING=str(int(old.get('running', False))), BJ_ENABLED=str(int(old.get('enabled', False))))
    result = subprocess.run([str(PS), '-NoProfile', '-NonInteractive', '-Command', TASK],
                            capture_output=True, env=env, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
    if result.returncode:
        raise ValueError('无法核对脚本版计划任务，请从原安装目录检查')
    if result.stdout.strip():
        return json.loads(result.stdout.decode('utf-8-sig'))


def prepare_wifi(settings):
    ssid = 'web.wlan.bjtu'
    if settings['mode'] == 'wired' or not settings['auto_connect_wifi'] or settings['ssid'] != ssid:
        return True
    def net(*args):
        return subprocess.run([str(SYSTEM / 'netsh.exe'), 'wlan', *args], timeout=10,
                              capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).returncode == 0
    try:
        if net('show', 'profile', 'name=' + ssid):
            return True
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / 'wifi.xml'
            profile.write_text(f"""<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
<name>{ssid}</name><SSIDConfig><SSID><name>{ssid}</name></SSID></SSIDConfig>
<connectionType>ESS</connectionType><connectionMode>manual</connectionMode>
<MSM><security><authEncryption><authentication>open</authentication><encryption>none</encryption>
<useOneX>false</useOneX></authEncryption></security></MSM></WLANProfile>""", encoding='utf8')
            return net('add', 'profile', 'filename=' + str(profile), 'user=current')
    except (OSError, subprocess.TimeoutExpired):
        return False


def destination(folder):
    home = Path(folder)
    if not home.is_absolute() or home == home.parent or str(home).startswith('\\\\'):
        raise ValueError('请选择本机磁盘上的独立文件夹')
    home = home.resolve()
    if home.exists() and any(home.iterdir()):
        if not (home / MARK).is_file() or read_json(home / MARK).get('retained') != EXE:
            raise ValueError('请选择空文件夹或此前保留数据的安装目录')
        if any(p.is_symlink() or p.resolve() != p for p in home.iterdir()):
            raise ValueError('目录包含链接，请换用空文件夹')
    if (home / EXE).exists():
        raise ValueError('目标文件已存在')
    return home


def launch_checked(exe, store, running, timeout=30):
    """Keep the old installation available until both processes answer."""
    from .app import Instance
    instance = Instance(store.home)
    worker = manager = None
    try:
        if running:
            worker = start(exe, '--service')
            wait_ready(store, worker)
        manager = start(exe)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if manager.poll() is not None:
                raise ValueError('管理器启动后提前退出')
            if instance.responsive():
                # Catch immediate crashes after the first event-loop turn.
                time.sleep(.4)
                if manager.poll() is not None:
                    raise ValueError('管理器启动后提前退出')
                if running and (worker.poll() is not None or not status(store).get('ready')):
                    raise ValueError('后台启动后未保持就绪')
                return
            time.sleep(.1)
        raise ValueError('管理器启动超时')
    except Exception:
        try:
            if manager is not None and manager.poll() is None:
                instance.request_exit()
                manager.wait(timeout=10)
        finally:
            if worker is not None and worker.poll() is None:
                stop(store)
                worker.wait(timeout=15)
        raise


def install(source, folder, credentials, autostart, old=None):
    from .controller import other_worker
    if record():
        raise ValueError('已有安装，请重新打开程序')
    home = destination(folder)
    exe = home / EXE
    store = Store(home)
    if startup(executable=exe) is not False:
        raise ValueError('已有独立版注册自启，请先从原目录关闭')
    if script_task() != old:
        raise ValueError('脚本版状态已变化，请重新打开安装程序')
    settings = Store(old['home']).settings() if old else store.settings()
    if not credentials:
        credentials = (Store(old['home']) if old else store).load_credentials()
    home.mkdir(parents=True, exist_ok=True)
    marker = home / MARK
    info = dict(InstallLocation=str(home), DisplayVersion=VERSION, InstallID=uuid.uuid4().hex,
                SHA256=digest(source))
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        stage = Path(tmp) / EXE
        shutil.copyfile(source, stage)
        if digest(stage) != info['SHA256']:
            raise ValueError('程序复制校验失败')
        self_check(stage)
        if old and script_task() != old:
            raise ValueError('原计划任务已变化，请重新安装')
        previous = {}
        log_dir_existed = store.log.parent.exists()
        for p in (marker, store.credentials, store.config, store.lock, store.status, store.request,
                  store.log, store.log.with_name(store.log.name + '.old')):
            if p.is_symlink() or p.resolve() != p:
                raise ValueError('安装目录包含异常路径')
            previous[p] = p.read_bytes() if p.exists() else None
        paused = registered = copied = False
        try:
            if old:
                paused = True
                script_task('pause', old)
                for _ in range(60):
                    if not other_worker(store):
                        break
                    time.sleep(.1)
            if other_worker(store) or status(store)['running']:
                raise ValueError('已有其他后台运行，请先从原入口停止')
            stage.rename(exe)
            copied = True
            store.save_settings(settings)
            store.save_credentials(*credentials)
            atomic_json(marker, {'id': info['InstallID']})
            registered = True
            register(info)
            if autostart:
                startup(True, exe)
            wifi = prepare_wifi(settings)
            launch_checked(exe, store, True)
            return wifi
        except Exception:
            try:
                if copied:
                    # Keep the registration intact if Windows still holds the new EXE.
                    try:
                        exe.unlink()
                    except OSError as exc:
                        raise ValueError('程序仍被占用，安装未完成，请退出管理器后修复') from exc
                if registered:
                    startup(False, exe)
                    try:
                        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY)
                    except FileNotFoundError:
                        pass
                if copied:
                    for p, data in previous.items():
                        if data is None:
                            p.unlink(missing_ok=True)
                        else:
                            p.write_bytes(data)
                    if not log_dir_existed and store.log.parent.is_dir() and not any(store.log.parent.iterdir()):
                        store.log.parent.rmdir()
            finally:
                if paused:
                    script_task('restore', old)
            raise


def self_check(path):
    result = start(path, '--self-test')
    if result.wait(timeout=45):
        raise ValueError('安装包自检失败')


def replace(source, info, before_replace=None):
    home = checked_home(info)
    exe = home / EXE
    store = Store(home)
    if record() != info:
        raise ValueError('安装状态已变化，请重试')
    if source == exe:
        if digest(exe) != info['SHA256']:
            raise ValueError('请从下载的安装包修复')
        register(info)
        return
    if startup(executable=exe) is None:
        raise ValueError('其他安装已注册自启')
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        stage = Path(tmp) / EXE
        backup = home / ('.bjtu-rollback-' + uuid.uuid4().hex + '.exe')
        shutil.copyfile(source, stage)
        sha = digest(stage)
        if sha != digest(source):
            raise ValueError('更新包复制失败')
        self_check(stage)
        if before_replace:
            before_replace(home)
        previous = status(store)['running']
        if previous:
            stop(store)
        replaced = False
        try:
            if exe.exists():
                shutil.copyfile(exe, backup)
                if digest(backup) != digest(exe):
                    raise ValueError('备份校验失败')
            for attempt in range(30):
                try:
                    stage.replace(exe)
                    replaced = True
                    break
                except PermissionError:
                    if attempt == 29:
                        raise ValueError('请从托盘退出管理器后重试')
                    time.sleep(.2)
            register(dict(info, DisplayVersion=VERSION, SHA256=sha))
            launch_checked(exe, store, previous)
        except Exception as error:
            if replaced:
                try:
                    if backup.exists():
                        backup.replace(exe)
                    else:
                        exe.unlink(missing_ok=True)
                    register(info)
                except OSError as exc:
                    raise ValueError(f'回退失败，请退出程序后检查安装目录和备份 {backup.name}') from exc
            else:
                backup.unlink(missing_ok=True)
            if previous and exe.exists() and digest(exe) == info['SHA256']:
                try:
                    wait_ready(store, start(exe, '--service'))
                except (OSError, ValueError) as exc:
                    raise ValueError('已恢复原程序，后台重启失败，请手动启动') from exc
            if replaced and exe.exists():
                reason = str(error) if isinstance(error, ValueError) else '无法启动新版本'
                raise ValueError('更新失败，已恢复原程序。' + reason) from error
            raise
        else:
            backup.unlink(missing_ok=True)


# The bootloader holds the executable open until the GUI exits. The helper
# acknowledges preflight before taking over, then reports late failures itself.
REMOVE = r"""
$ErrorActionPreference = 'Stop'
$key = [Microsoft.Win32.Registry]::CurrentUser
$homeDir = $env:BJ_TARGET
$file = Join-Path $homeDir 'BJTU-Autologin.exe'
$marker = Join-Path $homeDir '.bjtu-install.json'
$logs = Join-Path $homeDir 'logs'
$files = @('config.json','status.json','.config.lock','.recheck','logs\autologin.log.old',
           'logs\autologin.log','credentials.json') | ForEach-Object { Join-Path $homeDir $_ }
function Check-Ownership {
    $k = $key.OpenSubKey($env:BJ_KEY)
    if (!$k) {throw '缺少安装记录'}
    try {
        if ($k.GetValue('InstallID') -ne $env:BJ_ID -or $k.GetValue('InstallLocation') -ne $homeDir) {
            throw '安装记录已变化'
        }
        if ((Get-Content -Raw -LiteralPath $marker | ConvertFrom-Json).id -ne $env:BJ_ID) {
            throw '安装目录已变化'
        }
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $k.GetValue('SHA256')) {
            throw '程序文件已变化'
        }
    } finally { $k.Close() }
}
function Check-Paths {
    foreach ($p in (@($homeDir,$marker,$file,$logs) + $files)) {
        if (Test-Path -LiteralPath $p) {
            $item = Get-Item -LiteralPath $p -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                ($item.PSIsContainer -and $p -notin @($homeDir,$logs))) {throw '安装目录包含异常路径'}
        }
    }
}
$accepted = $false
try {
    Check-Paths
    Check-Ownership
    [Console]::WriteLine('READY')
    if ([Console]::ReadLine() -ne 'GO') {exit 2}
    $accepted = $true
    for ($i=0; $i -lt 120; $i++) {
        Check-Paths
        Check-Ownership
        try { [IO.File]::Delete($file); break } catch [IO.IOException], [UnauthorizedAccessException] {
            Start-Sleep -Milliseconds 250
        }
    }
    if (Test-Path -LiteralPath $file) {throw '程序仍被占用，请退出所有管理窗口后重试'}
    if ($env:BJ_PURGE -eq '1') {
        Check-Paths
        foreach ($p in $files) { if (Test-Path -LiteralPath $p) { [IO.File]::Delete($p) } }
        [IO.File]::Delete($marker)
    } else {
        [IO.File]::WriteAllText($marker,'{"retained":"BJTU-Autologin.exe"}')
    }
    $key.DeleteSubKey($env:BJ_KEY)
    if ($env:BJ_PURGE -eq '1') {
        foreach ($dir in @($logs,$homeDir)) {
            try { [IO.Directory]::Delete($dir, $false) } catch {}
        }
    }
} catch {
    if ($accepted -and $env:BJ_NOTIFY -eq '1') {
        $message = '卸载未完成。请检查目录 ' + $homeDir + [Environment]::NewLine + $_.Exception.Message
        (New-Object -ComObject WScript.Shell).Popup($message, 0, 'BJTU 校园网自动登录', 16) | Out-Null
    }
    exit 6
}
exit 0
"""


def schedule_removal(info, purge):
    from threading import Thread
    from concurrent.futures import Future, TimeoutError
    home = checked_home(info)
    proc = subprocess.Popen([str(PS), '-NoProfile', '-NonInteractive', '-Command', REMOVE],
                            cwd=SYSTEM, env=dict(os.environ, BJ_TARGET=str(home), BJ_KEY=KEY,
                            BJ_ID=info['InstallID'], BJ_PURGE=str(int(purge)),
                            BJ_NOTIFY='1' if getattr(sys, 'frozen', False) else '0'),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    reply = Future()
    def read_reply():
        try:
            reply.set_result(proc.stdout.readline().strip())
        except OSError:
            reply.set_result(b'')
    reader = Thread(target=read_reply, daemon=True)
    reader.start()
    try:
        if reply.result(timeout=12) != b'READY' or proc.poll() is not None:
            raise ValueError('卸载预检失败，请检查程序文件、安装记录及权限')
        proc.stdin.write(b'GO\n')
        proc.stdin.flush()
    except (TimeoutError, OSError, ValueError) as exc:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        raise ValueError('卸载助手未就绪，已保留程序和数据，请检查安装目录及权限') from exc
    finally:
        proc.stdin.close()
        proc.stdout.close()
    return proc


def uninstall(store, purge):
    info = record()
    if not info or checked_home(info) != store.home or digest(store.home / EXE) != info['SHA256']:
        raise ValueError('安装信息异常，请先修复')
    enabled = startup()
    if enabled is None:
        raise ValueError('无法确认自启项归属')
    running = status(store)['running']
    stop(store)
    try:
        startup(False)
        proc = schedule_removal(info, purge)
        try:
            code = proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            # A running manager must now exit so Windows releases the file.
            return '正在卸载'
        if code:
            raise ValueError(f'卸载未完成（错误码 {code}），请检查安装目录')
        return '已卸载'
    except (OSError, ValueError):
        exe = store.home / EXE
        if exe.exists() and digest(exe) == info['SHA256']:
            if enabled:
                startup(True)
            if running:
                wait_ready(store, start(exe, '--service'))
        raise
