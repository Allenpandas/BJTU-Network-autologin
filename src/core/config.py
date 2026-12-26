"""Local settings and per-user credentials, independent of the UI and daemon."""
import base64
import ctypes
import json
import os
from pathlib import Path
import re
import sys
import tempfile

VERSION = '4.3.0'
HOME = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2]
DEFAULTS = dict(mode='auto', wired_iface='', wlan_iface='', ssid='web.wlan.bjtu',
                auto_connect_wifi=True, prefer_wired=True, force_wifi=False,
                allow_logout=False, probe_interval=60, wired_prefixes=['172.'])


def atomic_json(path, data):
    payload = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
    fd, name = tempfile.mkstemp(dir=str(path.parent), prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as tmp:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(name, str(path))
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


def read_json(path):
    result = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(result, dict):
        raise ValueError('JSON 顶层应为对象')
    return result


def validate(values):
    if set(values) - DEFAULTS.keys():
        raise ValueError('配置中包含未知选项')
    result = dict(DEFAULTS, **values)
    for key, val in result.items():
        if type(val) is not type(DEFAULTS[key]):
            raise ValueError(key + ' 类型错误')
        if isinstance(val, str) and (not val.isprintable() or val != val.strip() or len(val) > 128):
            raise ValueError(key + ' 格式错误')
    prefixes = result['wired_prefixes']
    if not prefixes or len(prefixes) > 16:
        raise ValueError('请指定 1 至 16 个有线 IPv4 前缀')
    for prefix in prefixes:
        if (not isinstance(prefix, str) or not re.fullmatch(r'(?:(?:0|[1-9][0-9]{0,2})\.){1,3}', prefix)
                or any(int(part) > 255 for part in prefix[:-1].split('.'))):
            raise ValueError('有线前缀示例 172. 或 10.20.，多个前缀以英文逗号分隔')
    result['wired_prefixes'] = list(dict.fromkeys(prefixes))
    if result['mode'] not in ('auto', 'wired', 'wireless'):
        raise ValueError('mode 应为 auto、wired 或 wireless')
    if not 1 <= len(result['ssid'].encode('utf8')) <= 32:
        raise ValueError('SSID 长度应为 1 至 32 字节')
    if not 5 <= result['probe_interval'] <= 3600:
        raise ValueError('外网检测间隔应为 5 至 3600 秒')
    return result


def parse_option(key, raw):
    if key not in DEFAULTS:
        raise ValueError('未知配置项')
    value = raw.strip()
    if key == 'wired_prefixes':
        return [part.strip() for part in value.split(',')]
    if type(DEFAULTS[key]) is bool:
        value = value.lower()
        if value not in ('true', '1', 'yes', 'on', 'false', '0', 'no', 'off'):
            raise ValueError(key + ' 应为 true 或 false')
        return value in ('true', '1', 'yes', 'on')
    if key == 'probe_interval':
        if not re.fullmatch('[0-9]{1,4}', value):
            raise ValueError('外网检测间隔应为整数秒')
        return int(value)
    return value.lower() if key == 'mode' else value


def dpapi(payload, decrypt=False):
    """Use current-user Windows DPAPI; never fall back to cleartext."""
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]

    lib = ctypes.WinDLL('crypt32', use_last_error=True)
    func = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    func.argtypes = [ctypes.POINTER(Blob)] + [ctypes.c_void_p] * 4 + [
        wintypes.DWORD, ctypes.POINTER(Blob)]
    func.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(payload)
    source, target = Blob(len(payload), ctypes.addressof(buf)), Blob()
    if not func(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError('无法处理 Windows 凭据，请在当前用户下重新设置账号')
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(target.data))


def pair(account, password):
    if not all(isinstance(x, str) and x and x.isprintable() for x in (account, password)):
        raise ValueError('账号或密码为空或包含控制字符')
    if not account.strip():
        raise ValueError('账号不能为空')
    return account.strip(), password


class Store:
    def __init__(self, home=HOME):
        self.home = Path(home)
        self.config = self.home / 'config.json'
        self.lock = self.home / '.config.lock'
        self.credentials = self.home / 'credentials.json'
        self.status = self.home / 'status.json'
        self.log = self.home / 'logs' / 'autologin.log'
        self.request = self.home / '.recheck'

    def settings(self, effective=False):
        values = validate(read_json(self.config) if self.config.exists() else {})
        if effective:
            for key in DEFAULTS:
                env = 'BJTU_' + key.upper()
                if env in os.environ:
                    values[key] = parse_option(key, os.environ[env])
        return validate(values)

    def save_settings(self, values, expected=None):
        data = validate(values)
        # Lock a stable file, since replacing config.json changes its inode.
        with self.lock.open('a+b') as lock:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            # Closing the descriptor releases either OS lock, including on errors.
            if expected is not None and self.settings() != expected:
                raise ValueError('配置已在其他终端变更，请重新读取后再保存')
            atomic_json(self.config, data)

    def save_credentials(self, account, password):
        account, password = pair(account, password)
        data = dict(user_account=account, user_password=password)
        if os.name == 'nt':
            encrypted = dpapi(json.dumps(data).encode('utf8'))
            data = dict(dpapi=base64.b64encode(encrypted).decode('ascii'))
        atomic_json(self.credentials, data)

    def load_credentials(self, effective=False):
        if effective and ('BJTU_USER_ACCOUNT' in os.environ or 'BJTU_USER_PASSWORD' in os.environ):
            return pair(os.getenv('BJTU_USER_ACCOUNT'), os.getenv('BJTU_USER_PASSWORD'))
        if os.name != 'nt' and self.credentials.stat().st_mode & 0o077:
            raise ValueError('credentials.json 权限过宽，请设置为 600')
        data = read_json(self.credentials)
        if os.name == 'nt':
            token = data.get('dpapi')
            if not isinstance(token, str):
                raise ValueError('请在当前 Windows 用户下重新设置账号')
            data = json.loads(dpapi(base64.b64decode(token, validate=True), True))
        if not isinstance(data, dict):
            raise ValueError('凭据格式错误')
        return pair(data.get('user_account'), data.get('user_password'))
