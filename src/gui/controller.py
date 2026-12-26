import sys

from PySide6.QtCore import QThread
from src.core.manager import ManagementSession, STATES, ERRORS


def other_worker(store):
    # Read the same kernel object used by AutoLogin.singleton, without taking it.
    import ctypes
    from ctypes import wintypes
    from src.core.runtime import status

    if status(store)['running']:
        return False
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenMutexW.restype = wintypes.HANDLE
    handle = kernel.OpenMutexW(0x00100000, False, r'Global\BJTU_AUTOLOGIN_V4')
    if not handle:
        return ctypes.get_last_error() != 2  # Only ERROR_FILE_NOT_FOUND is clear.
    kernel.CloseHandle(wintypes.HANDLE(handle))
    return True


class Operation(QThread):
    """Only one operation owns the session while the form is locked."""
    def __init__(self, parent, task):
        super().__init__(parent)
        self.task = task
        self.error = None
        self.result = ''

    def run(self):
        try:
            self.result = self.task()
        except ValueError as exc:
            self.error = str(exc)
        except Exception:
            self.error = '操作失败，请检查安装目录和权限'


class Controller:
    def __init__(self, store=None):
        self.session = ManagementSession(store, demo=store is None)

    @property
    def values(self):
        return {**self.session.values, **self.session.extra}

    def changed(self, draft):
        return self.session.dirty or draft != self.values

    def save(self, draft):
        s = self.session
        enabling = any(draft[k] and not s.saved[k] for k in ('running', 'startup'))
        if enabling and not s.demo and getattr(sys, 'frozen', False) and other_worker(s.store):
            raise ValueError('其他版本的后台正在运行，请先从原入口停止')
        if not s.demo and enabling and not (
                s.credentials or s.store.credentials.is_file()):
            raise ValueError('请先设置校园网账号和密码')
        s.set_fields({k: draft[k] for k in s.values})
        for key in ('running', 'startup'):
            if draft[key] is not None:
                s.set_option(key, draft[key])
        return s.save()

    def status(self):
        s = self.session
        data = s.data
        if s.config_error:
            return '配置异常', '请检查 config.json'
        if not data['running']:
            if s.extra['profile'] == '未设置':
                return '尚未配置', '设置校园网账号后开启自动登录'
            return '自动登录已暂停', '后台已停止'
        error = ERRORS.get(data.get('last_error'))
        title = STATES.get(data.get('state'), '正在检测')
        network = {'wired': '有线校园网', 'wireless': '校园 WiFi'}.get(data.get('network'))
        iface = data.get('interface')
        if s.demo:
            iface = s.base['ssid'] if data['network'] == 'wireless' else s.base['wired_iface'] or '以太网'
        return title, error or '   /   '.join(filter(None, (network, iface, data.get('ip')))) or '后台运行中'