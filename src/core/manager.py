"""Shared account, configuration and service state for interactive clients."""
from pathlib import Path
import subprocess
import threading
import time
from concurrent.futures import Future

from src.core.config import DEFAULTS, pair, parse_option, validate
from src.core.runtime import status


STATES = dict(stopped='后台已停止', starting='正在启动', stale='状态超时', waiting='等待网络',
              online='已联网', pending='等待联网', rejected='认证未通过', cooldown='等待重试',
              network_error='网络检测失败', unknown='联网状态未确认', invalid_config='请检查设置和账号')
ERRORS = dict(credentials='账号或密码错误，请修改当前账号', account='账号状态受限，稍后重试',
              tls='证书验证失败', temporary='校园网暂时无法登录', probe_failed='网络检查异常')
RISKS = {
    'force_wifi': '切到校园网可能断开家庭 WiFi 或手机热点。允许切换吗？',
    'allow_logout': '遇到 IP 冲突时注销本机无线会话？这可能中断远程连接。',
}
MODES = dict(auto='自动', wired='仅有线', wireless='仅无线')


def offline_package(raw, *, standalone=False):
    """Check a local selection only. Never extract, launch or persist it."""
    name = raw.strip()
    if len(name) >= 2 and name[0] in ("'", '"') and name[0] == name[-1]:
        name = name[1:-1]
    if not name or not name.isprintable() or '://' in name or name.startswith(('\\\\', '//')):
        raise ValueError('请输入本地安装包路径')
    path = Path(name)
    if path.parts and path.parts[0] == '~':
        path = path.expanduser()
    extensions = ('.exe',) if standalone else ('.zip', '.tar.gz')
    if not path.name.lower().endswith(extensions):
        raise ValueError('请选择 ' + ' 或 '.join(extensions) + ' 文件')
    if not path.is_file():
        raise ValueError('未找到安装包文件')
    if not path.stat().st_size:
        raise ValueError('安装包为空')
    return path


class ManagementSession:
    """Stage changes until save. A demo session never receives a live store."""

    def __init__(self, store=None, demo=False):
        if not demo and store is None:
            raise ValueError('需要指定安装目录')
        self.store, self.demo = (None if demo else store), demo
        self.values = DEFAULTS.copy()
        self.base = self.values.copy()
        self.config_error = False
        self.credentials = None
        self.account_changed = False
        self.profile_stamp = None
        self.data = dict(state='online', running=True) if demo else {}
        self.extra = dict(running=demo, startup=True if demo else None,
                          profile='23****18' if demo else '未设置')
        self.saved = self.extra.copy()
        self.startup_query = None
        self.next_query = 0
        self.refresh_state()

    @property
    def dirty(self):
        return bool(self.account_changed or self.values != self.base or self.extra != self.saved)

    def discard(self):
        self.credentials = None
        self.account_changed = False
        self.values = self.base.copy()
        self.extra = self.saved.copy()

    def set_account(self, account, password):
        account, password = pair(account, password)
        if not self.demo:
            self.credentials = (account, password)
        self.account_changed = True
        self.extra['profile'] = self.mask(account)

    def set_fields(self, fields):
        """Validate a whole form before changing the current draft."""
        if self.config_error:
            raise ValueError('请先修正 config.json 格式')
        draft = self.values.copy()
        for key, value in fields.items():
            draft[key] = parse_option(key, value) if isinstance(value, str) else value
        self.values = validate(draft)

    def set_option(self, key, value):
        if key in ('startup', 'running'):
            if type(value) is not bool or self.extra[key] is None:
                raise ValueError('当前状态未知')
            self.extra[key] = value
        else:
            self.set_fields({key: value})

    @staticmethod
    def mask(account):
        return account[:2]+'****'+account[-2:] if len(account)>4 else '****'

    def credential_stamp(self):
        try:
            stat = self.store.credentials.stat()
            return stat.st_mtime_ns, stat.st_size, stat.st_ino
        except FileNotFoundError:
            return None

    def poll_startup(self):
        # PowerShell startup can take seconds. Only the UI thread updates drafts.
        if self.demo:
            return
        if self.startup_query is not None:
            if not self.startup_query.done():
                return
            if self.extra['startup'] == self.saved['startup']:
                self.extra['startup'] = self.saved['startup'] = self.startup_query.result()
            self.startup_query = None
        if time.monotonic() >= self.next_query:
            from src.bjtu import startup_enabled
            self.next_query = time.monotonic()+30
            result = self.startup_query = Future()
            def query():
                result.set_result(startup_enabled(self.store))
            threading.Thread(target=query, daemon=True).start()

    def refresh_state(self, editing=False):
        if self.demo:
            self.data['network'] = 'wireless' if self.base['mode']=='wireless' else 'wired'
            return
        self.data = status(self.store)
        if self.extra['running'] == self.saved['running']:
            self.extra['running'] = self.saved['running'] = self.data['running']
        if not self.credentials and not editing:
            stamp = None
            try:
                stamp = self.credential_stamp()
                if stamp != self.profile_stamp:
                    name = self.mask(self.store.load_credentials()[0]) if stamp else '未设置'
                    self.saved['profile'] = self.extra['profile'] = name
                    self.profile_stamp = stamp
            except (OSError, ValueError):
                self.saved['profile'] = self.extra['profile'] = '读取失败'
                self.profile_stamp = stamp
        if self.values == self.base and not editing:
            try:
                self.values = self.store.settings()
                self.base = self.values.copy()
                self.config_error = False
            except (OSError, ValueError):
                self.config_error = True

    def service_action(self, action):
        if action not in ('check', 'restart', 'uninstall', 'purge'):
            raise ValueError('未知服务操作')
        if self.dirty:
            raise ValueError('请先保存设置')
        if action in ('check', 'restart') and not self.data['running']:
            raise ValueError('请先启用自动登录')
        if self.demo:
            return {'check': '模拟检测通过', 'restart': '模拟服务已重启',
                    'uninstall': '模拟卸载完成', 'purge': '模拟清除完成'}[action]
        from src.bjtu import service, purge, request_check
        if action == 'check':
            request_check(self.store)
            return '已请求重新检测'
        service(self.store, 'uninstall' if action == 'purge' else action, quiet=True)
        if action == 'purge':
            purge(self.store)
        if action in ('purge','uninstall'):
            return '已卸载'
        self.refresh_state()
        return '后台已重启'

    def save(self):
        if not self.dirty:
            return '没有需要保存的更改'
        if self.demo:
            self.account_changed = False
            self.saved = self.extra.copy()
            self.base = self.values.copy()
            self.data['running'] = self.saved['running']
            self.refresh_state()
            return '已保存到本次预览'
        from src.bjtu import service
        # Advance each baseline only after success: retries skip completed steps.
        if self.credentials and self.credential_stamp() != self.profile_stamp:
            raise ValueError('账号已在其他窗口修改，请退出后重试')
        if self.values != self.base:
            self.store.save_settings(self.values, expected=self.base)
            self.base = self.values.copy()
        if self.credentials:
            self.store.save_credentials(*self.credentials)
            self.credentials = None
            self.account_changed = False
            self.saved['profile'] = self.extra['profile']
            self.profile_stamp = self.credential_stamp()
        for field, on, off in [('startup','enable','disable'), ('running','start','stop')]:
            if self.extra[field] != self.saved[field]:
                if field == 'startup':
                    self.startup_query = None
                    self.next_query = 0
                try:
                    service(self.store, on if self.extra[field] else off, quiet=True)
                except (OSError, subprocess.SubprocessError) as exc:
                    label = '自启动' if field == 'startup' else '后台启停'
                    raise ValueError(label+'未完成，请检查安装和权限') from exc
                self.saved[field] = self.extra[field]
        self.refresh_state()
        return '已保存'
