"""Self-contained Windows entry point and worker lifecycle."""
import os
import subprocess
import sys
import time


from src.core.config import Store
from src.core.runtime import status

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'BJTU-Autologin'


def startup(change=None, executable=None):
    import winreg
    command = '"%s" --login' % (executable or sys.executable)
    access = winreg.KEY_QUERY_VALUE | (winreg.KEY_SET_VALUE if change is not None else 0)
    try:
        opener = winreg.CreateKeyEx if change else winreg.OpenKey
        with opener(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, access) as key:
            try:
                current = winreg.QueryValueEx(key, RUN_NAME)[0]
            except FileNotFoundError:
                current = None
            if current is not None and (not isinstance(current,str) or current.casefold() != command.casefold()):
                if change is None:
                    return None
                raise ValueError('其他安装已注册自启，请先在原目录关闭')
            if change is None:
                return current is not None
            if change:
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
            elif current is not None:
                winreg.DeleteValue(key, RUN_NAME)
    except FileNotFoundError:
        if change:
            raise
        return False
    except OSError:
        if change is not None:
            raise
        return None


def event_name(pid):
    return 'Local\\BJTU.Autologin.Stop.%d' % pid


def worker():
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL('kernel32',use_last_error=True)
    kernel.CreateEventW.restype = w.HANDLE
    kernel.CreateEventW.argtypes = [c.c_void_p,w.BOOL,w.BOOL,w.LPCWSTR]
    from src.autologin import AutoLogin
    store = Store()
    store.load_credentials()
    store.settings()
    event = w.HANDLE(kernel.CreateEventW(None, True, False, event_name(os.getpid())))
    if not event:
        raise c.WinError(c.get_last_error())
    try:
        def wait(seconds):
            return kernel.WaitForSingleObject(event, int(seconds*1000)) == 0
        return AutoLogin().run(store,stop_wait=wait)
    finally:
        kernel.CloseHandle(event)


def stop(store):
    import ctypes as c
    from ctypes import wintypes as w
    data = status(store)
    if not data['running']:
        return
    kernel = c.WinDLL('kernel32',use_last_error=True)
    kernel.OpenEventW.restype = w.HANDLE
    kernel.OpenEventW.argtypes = [w.DWORD,w.BOOL,w.LPCWSTR]
    event = kernel.OpenEventW(2,False,event_name(data['pid']))
    if not event:
        raise ValueError('此后台不属于独立版，请从原入口停止')
    try:
        if not kernel.SetEvent(w.HANDLE(event)):
            raise ValueError('未能通知后台退出')
    finally:
        kernel.CloseHandle(w.HANDLE(event))
    for _ in range(300):
        if status(store).get('pid') != data['pid']:
            return
        time.sleep(.1)
    raise ValueError('后台仍在处理网络请求，请稍后重试')


def spawn(store):
    store.settings()
    if not store.credentials.is_file():
        raise ValueError('请先设置校园网账号和密码')
    store.load_credentials()
    # The worker must retain its own temporary runtime after the GUI exits.
    return subprocess.Popen([sys.executable,'--service'],cwd=store.home,
                            env=dict(os.environ,PYINSTALLER_RESET_ENVIRONMENT='1'),
                            creationflags=subprocess.CREATE_NO_WINDOW)


def service(store, action):
    if action in ('enable','disable'):
        return startup(action=='enable')
    if action in ('stop','restart','uninstall'):
        stop(store)
        if action == 'uninstall':
            startup(False)
    if action in ('start','restart') and not status(store)['running']:
        proc = spawn(store)
        wait_ready(store, proc)


def wait_ready(store, proc, timeout=30):
    """An initialized worker may still be waiting for a physical connection."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = status(store)
        if proc.poll() is not None:
            raise ValueError('后台提前退出，请检查账号配置或其他正在运行的版本')
        if data.get('running') and data.get('ready') is True:
            return
        if data.get('state') == 'invalid_config':
            raise ValueError('后台未能加载配置或凭据')
        time.sleep(.1)
    raise ValueError('后台启动超时，请检查运行日志')


def main(args):
    if not getattr(sys, 'frozen', False):
        raise SystemExit('Use python -m src.gui when running from source')
    if args == ['--self-test']:
        from src.autologin import portal_tls
        from src.gui.app import launch
        portal_tls()
        return launch(test=True)
    if args == ['--service']:
        try:
            return worker()
        except (ValueError,OSError):
            return 2
    if args not in ([],['--tray'],['--login'],['--demo']):
        return 2
    from src.gui.app import launch
    if args == ['--login']:
        store = Store()
        if startup() and not status(store)['running']:
            try:
                spawn(store)
            except (ValueError,OSError):
                pass  # Keep the management window accessible via the tray.
    return launch(demo=args==['--demo'],hidden=args in (['--login'],['--tray'])) or 0
