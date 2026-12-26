#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BJTU campus network auto-login V4.3 (Windows / Linux, Python 3.7+, stdlib only).

Network policy:
  1. Prefer a wired connection to the BJTU campus "web" network when a physical
     Ethernet adapter is up and the campus portal is reachable through it.
  2. Otherwise make sure Wi-Fi SSID web.wlan.bjtu is connected (auto-connect
     when possible) and authenticate through the wireless eportal flow.

Ethernet follows the original Dr.COM portal title and /drcom/login flow.
Wi-Fi requires the matching IP/MAC/AC context for eportal authentication.
Both transports bind to the selected adapter and verify external access.

Installers: install.sh / uninstall.sh (Linux), install.bat / uninstall.bat
(Windows).  Credentials come from credentials.json in the installation directory or the
BJTU_USER_ACCOUNT / BJTU_USER_PASSWORD environment variables.
"""

import ast
import html
from html.parser import HTMLParser
from enum import Enum, auto
from functools import lru_cache
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit

# -I excludes the script directory. Load only the installed sibling modules.
if __name__ == '__main__' and not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.config import Store, VERSION
from src.core.runtime import Reporter

IS_WINDOWS = os.name == 'nt'
windows_native = None
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes
    try:
        import src.core.windows as windows_native
    except (ImportError, OSError, AttributeError):
        pass  # Older standalone copies and systems without IP Helper use the CLI.
else:
    import fcntl

STORE = Store()
PORTALS = ('10.10.42.3', '10.10.43.3')
CAMPUS_DNS = ('202.112.144.246', '202.112.144.236')
PORTAL_MARKERS = ('Dr.COM', 'drcom', 'login.bjtu.edu.cn', 'eportal')
TARGET_SSID = os.environ.get('BJTU_SSID', 'web.wlan.bjtu')
LOG = Path(os.environ.get('BJTU_LOG', str(STORE.log)))
LOCK_PATH = os.environ.get('BJTU_LOCK', '/run/bjtu-autologin.lock')
WLAN_IFACE_ENV = os.environ.get('BJTU_WLAN_IFACE', '').strip()
WIRED_IFACE_ENV = os.environ.get('BJTU_WIRED_IFACE', '').strip()
LINUX_BIN_DIRS = ('/sbin', '/usr/sbin', '/usr/bin', '/bin', '/usr/local/sbin', '/usr/local/bin')

CHECK_INTERVAL = 5
WIRED_ADDRESS_WAIT = 20
ERROR_INTERVAL = 15
HEARTBEAT_INTERVAL = 1800
PROBE_INTERVAL = 60
PROBE_RETRY_INTERVAL = 30
VERIFY_DELAYS = (5, 10, 20, 30)
RETRY_DELAYS = (30, 60, 120, 300, 600)
ACCOUNT_COOLDOWN = 1800


class State(Enum):
    ONLINE = auto()
    PENDING = auto()
    COOLDOWN = auto()
    REJECTED = auto()
    NETWORK_ERROR = auto()
    UNKNOWN = auto()
    CAPTIVE = auto()


WIFI_CONNECT_COOLDOWN = 20
HTTP_TIMEOUT = 8
DNS_TIMEOUT = 3
MAX_BODY = 65536

_LOCK_HANDLE = None


USER_ACCOUNT = USER_PASSWORD = ''
OPTIONS = {}


def apply_settings(values):
    global TARGET_SSID, WLAN_IFACE_ENV, WIRED_IFACE_ENV, PROBE_INTERVAL
    TARGET_SSID = values['ssid']
    WLAN_IFACE_ENV = values['wlan_iface']
    WIRED_IFACE_ENV = values['wired_iface']
    PROBE_INTERVAL = values['probe_interval']
    OPTIONS.update(values)


def flag(name, default=False):
    value = os.getenv('BJTU_' + name.upper())
    if value is not None:
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return OPTIONS.get(name, default)


def log(message):
    # Keep each event on one line, including on non-UTF8 consoles and in journald.
    message = ' '.join(mask_text(message).split())[:512]
    try:
        LOG.parent.mkdir(mode=0o700, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 1024 * 1024:
            LOG.replace(LOG.with_name(LOG.name + '.old'))
        with LOG.open('a', encoding='utf-8', errors='replace') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')
    except (OSError, ValueError):
        pass
    if not IS_WINDOWS and os.getenv('JOURNAL_STREAM') and sys.stdout is not None:
        try:
            print(message, flush=True)
        except (OSError, ValueError):
            pass


def run_command(args, timeout=8, *, success_only=False):
    try:
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                              creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    if success_only:
        return proc.returncode == 0
    data = proc.stdout
    for encoding in ('utf-8', 'mbcs', 'gbk'):
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode('utf-8', 'replace')


def find_exe(name, dirs=()):
    path = shutil.which(name)
    if path:
        return path
    for directory in dirs:
        candidate = os.path.join(directory, name)
        if os.path.exists(candidate):
            return candidate
    return ''


def singleton():
    global _LOCK_HANDLE
    if IS_WINDOWS:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel.CreateMutexW(None, False, 'Global\\BJTU_AUTOLOGIN_V4')
        if not handle or ctypes.get_last_error() == 183:
            return False
        _LOCK_HANDLE = handle
        return True
    handle = None
    for path in (LOCK_PATH, '/tmp/bjtu-autologin.lock'):
        try:
            handle = open(path, 'a+')
            break
        except OSError:
            handle = None
    if handle is None:
        return False
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
    except OSError:
        pass
    _LOCK_HANDLE = handle
    return True


class AuthRejected(Exception):
    pass


class PortalUnavailable(AuthRejected):
    pass


class NetError(Exception):
    pass


def apply_bind(sock, path):
    if not path:
        return
    if IS_WINDOWS:
        if not path.get('ifindex'):
            raise OSError('missing interface index')
        sock.setsockopt(socket.IPPROTO_IP, 31, struct.pack('!I', int(path['ifindex'])))
    elif os.geteuid() == 0:
        if not path.get('iface') or not hasattr(socket, 'SO_BINDTODEVICE'):
            raise OSError('interface binding unavailable')
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, path['iface'].encode() + b'\0')
    elif not path.get('ip'):
        raise OSError('missing source IP')
    if path.get('ip'):
        sock.bind((path['ip'], 0))


@lru_cache(maxsize=1)
def portal_tls():
    ctx = ssl.create_default_context()
    # The gateways omit the issuing intermediate. Require a trusted root.
    ctx.verify_flags &= ~getattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN', 0)
    ctx.load_verify_locations(cafile=str(Path(__file__).parent / 'assets' / 'bjtu-intermediate.pem'))
    return ctx


class BoundHTTPConnection(http.client.HTTPConnection):
    bind = None

    def connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(self.timeout)
            apply_bind(sock, self.bind)
            sock.connect((self.host, self.port))
        except Exception:
            sock.close()
            raise
        self.sock = sock


class BoundHTTPSConnection(http.client.HTTPSConnection):
    bind = None

    def connect(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if self.timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(self.timeout)
            apply_bind(sock, self.bind)
            sock.connect((self.host, self.port))
            self.sock = self._context.wrap_socket(sock, server_hostname='login.bjtu.edu.cn' if self.host in PORTALS else self.host)
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise


class Response:
    def __init__(self, status_code, headers, data):
        self.status_code = status_code
        self.headers = headers
        self.text = decode_body(data, headers)


def decode_body(data, headers):
    content_type = headers.get('Content-Type', '') if headers else ''
    match = re.search(r'charset=([A-Za-z0-9_\-]+)', content_type)
    encodings = []
    if match:
        encodings.append(match.group(1))
    encodings.extend(['utf-8', 'gbk', 'latin-1'])
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode('utf-8', 'replace')


def http_request(method, url, path=None, headers=None, timeout=HTTP_TIMEOUT, max_body=MAX_BODY):
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname
    port = parts.port or (443 if scheme == 'https' else 80)
    target = parts.path or '/'
    if parts.query:
        target += '?' + parts.query
    conn = None
    try:
        if scheme == 'https':
            conn = BoundHTTPSConnection(host, port, timeout=timeout,
                                        context=portal_tls())
        else:
            conn = BoundHTTPConnection(host, port, timeout=timeout)
        conn.bind = path
        request_headers = {'Connection': 'close', 'Accept-Encoding': 'identity',
                           'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
        if headers:
            request_headers.update(headers)
        conn.request(method, target, headers=request_headers)
        response = conn.getresponse()
        data = response.read(max_body)
        return Response(response.status, response.headers, data)
    except ssl.SSLCertVerificationError:
        raise
    except NetError:
        raise
    except Exception as exc:
        raise NetError(type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def skip_name(packet, offset):
    while True:
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            return offset + 2
        offset += 1
        if length == 0:
            return offset
        offset += length


def resolve_host(hostname, path=None):
    transaction = os.urandom(2)
    name = b''.join(bytes([len(label)]) + label.encode('ascii') for label in hostname.split('.')) + b'\0'
    query = transaction + struct.pack('!5H', 0x100, 1, 0, 0, 0) + name + struct.pack('!HH', 1, 1)
    for server in CAMPUS_DNS:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.settimeout(DNS_TIMEOUT)
                apply_bind(sock, path)
                sock.connect((server, 53))
                sock.send(query)
                packet = sock.recv(4096)
            finally:
                sock.close()
            ident, flags, questions, answers, _, _ = struct.unpack('!6H', packet[:12])
            if packet[:2] != transaction or not flags & 0x8000 or flags & 0xF:
                continue
            offset = 12
            for _ in range(questions):
                offset = skip_name(packet, offset) + 4
            for _ in range(answers):
                offset = skip_name(packet, offset)
                kind, klass, ttl, length = struct.unpack('!HHIH', packet[offset:offset + 10])
                offset += 10
                if kind == 1 and klass == 1 and length == 4:
                    address = socket.inet_ntoa(packet[offset:offset + 4])
                    if not address.startswith(('198.18.', '198.19.', '10.', '127.', '0.')):
                        return address
                offset += length
        except (OSError, IndexError, struct.error):
            continue
    raise NetError('campus DNS query failed')


def parse_result(response):
    if response.status_code != 200:
        raise AuthRejected('HTTP ' + str(response.status_code))
    match = re.search(r'\((\{.*\})\)', response.text, re.S)
    text = match.group(1) if match else response.text
    try:
        value = json.loads(text)
    except ValueError:
        value = ast.literal_eval(text)
    if not isinstance(value, dict) or 'result' not in value:
        raise AuthRejected('invalid portal response')
    return value


def mask_text(text):
    text = str(text)
    for secret in (USER_ACCOUNT, USER_PASSWORD):
        if secret:
            text = text.replace(secret, '[REDACTED]')
    return text


class PortalRedirects(HTMLParser):
    """Read refresh URLs as data. Never execute scripts or follow the supplied host."""
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag != 'meta':
            return
        attrs = dict(attrs)
        if (attrs.get('http-equiv') or '').strip().lower() == 'refresh':
            match = re.match(r'\s*[0-9.]+\s*;\s*url\s*=\s*(.+)', attrs.get('content') or '', re.I)
            if match:
                self.urls.append(match.group(1).strip().strip("'\""))


def captive_context(response, own_ip):
    text = response.text
    candidates = [response.headers.get('Location', '')]
    candidates.extend(re.findall(r"""(?:location\.href\s*=\s*|href\s*=\s*)["']([^"']+)""", text, re.I))
    candidates.extend(re.findall(r"""\blocation\.replace\s*\(\s*["']([^"']+)["']\s*\)""", text, re.I))
    if '<meta' in text.lower():
        redirects = PortalRedirects()
        try:
            redirects.feed(text)
        except (AssertionError, ValueError):
            pass
        candidates.extend(redirects.urls)
    if text.strip().startswith(('http://', 'https://')) and not re.search(r'\s', text.strip()):
        candidates.append(text.strip())
    captive = False
    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = urlsplit(html.unescape(candidate))
        except ValueError:
            continue
        if parsed.scheme not in ('http', 'https', '') or parsed.username is not None:
            continue
        if parsed.hostname not in ('login.bjtu.edu.cn',) + PORTALS:
            continue
        query = parse_qs(parsed.query)
        if parsed.hostname in PORTALS and not (
                parsed.path.endswith('/a79.htm') or 'userip' in query or 'wlanuserip' in query):
            continue
        captive = True
        ip = query.get('userip', query.get('wlanuserip', ['']))[0]
        ac = query.get('nas-ip', query.get('wlanacip', ['']))[0]
        mac = query.get('usermac', [''])[0].replace('-', '').replace(':', '')
        if ip and ip != own_ip:
            raise NetError('portal IP does not match selected interface')
        if ip == own_ip and ac and re.fullmatch(r'[0-9a-fA-F]{12}', mac):
            try:
                socket.inet_aton(ac)
            except OSError:
                continue
            return {'captive': True, 'context': {'ip': ip, 'ac': ac, 'mac': mac, 'query': parsed.query}}
    return {'captive': captive, 'context': None}


def rejection_type(message):
    # BJTU WLAN: result=0, ret_code=1. Do not classify by ret_code alone.
    text = re.sub(r'\s+', ' ', message.strip()).rstrip('!！。.')
    if re.fullmatch(
            r'(?:(?:(?:账[号户]|帐号|用户名|用户)(?:或|和|与|/))?密码(?:错误|不正确|有误)|'
            r'(?:账[号户]|帐号|用户名|用户)(?:不存在|错误|不正确|有误))'
            r'(?:[，,]\s*请(?:重新输入|检查(?:账号和密码)?|重试))?|'
            r'bad password|invalid credentials|incorrect password|invalid username or password|'
            r'user(?:name)? (?:not found|does not exist)', text, re.I):
        return 'credentials'
    if re.search(r'欠费|已冻结|已锁定|已停用|达到.{0,6}上限|设备数超限', text):
        return 'account'
    return 'temporary'


def accepted(result):
    if result.get('result') in (1, '1', 'ok'):
        return True
    raise AuthRejected(str(result.get('msg', '')))


def clear_wireless_conflict(path, portal):
    """Only clear the current user's verified WLAN session on explicit opt-in."""
    if (not flag('allow_logout') or path['kind'] != 'wireless'
            or portal not in PORTALS or not USER_ACCOUNT or not path.get('ip')):
        return False
    host = 'login.bjtu.edu.cn'
    try:
        page = http_request('GET', 'https://' + portal + '/', path=path,
                            headers={'Host': host}, timeout=5)
        # The portal exposes uid and v4ip as quoted JS assignments.
        # The same line includes a commented example with a second v4ip.
        assignments = '\n'.join(line.partition('//')[0] for line in page.text.splitlines())

        def matches(field, value):
            return re.findall(r"\b" + field + r"""\s*=\s*['"]([^'"]+)['"]""", assignments) == [value]

        endpoint = '/eportal/?c=ACSetting&a=Logout&ver=1.0'
        if (page.status_code != 200 or not re.search(r'<title>\s*注销页\s*</title>', page.text, re.I)
                or not matches('uid', USER_ACCOUNT) or not matches('v4ip', path['ip'])
                or not matches('authlogoutpath', endpoint)
                or not matches('authlogoutparam', 'url=drappall')
                or not re.search(r'\bauthlogoutport\s*=\s*801\s*;', assignments)):
            log('无线认证 IP 冲突，无法确认本机会话，跳过注销')
            return False
        # Port 801 receives no credentials, cookies or arbitrary redirect URL.
        http_request('GET', 'http://' + portal + ':801' + endpoint + '&url=drappall',
                     path=path, headers={'Host': host + ':801'}, timeout=5)
        log('已请求注销本机无线会话，稍后重新探测')
        return True
    except NetError:
        log('无线会话清理请求失败')
        return False


def login_wireless(path, context):
    if path['kind'] != 'wireless' or not context or context['ip'] != path['ip']:
        raise ValueError('Missing matching WLAN context')
    params = {'callback': 'jsonpReturn', 'login_method': 1,
              'user_account': USER_ACCOUNT, 'user_password': USER_PASSWORD,
              'wlan_user_ip': context['ip'], 'wlan_user_ipv6': '',
              'wlan_user_mac': context['mac'], 'wlan_ac_ip': context['ac'],
              'wlan_ac_name': '', 'jsVersion': '4.1.3',
              'terminal_type': 1, 'lang': 'zh-cn'}
    headers = {'Host': 'login.bjtu.edu.cn',
               'Referer': 'https://login.bjtu.edu.cn/a79.htm?' + context['query']}
    for portal in PORTALS:
        api = 'https://' + portal + ':802/eportal/portal/login?' + urlencode(params)
        try:
            response = http_request('GET', api, path=path, headers=headers, timeout=6)
            # Only transport and server failures may try the other fixed portal.
            if 500 <= response.status_code < 600:
                log('无线门户暂不可用 HTTP %s' % response.status_code)
                continue
            result = parse_result(response)
            if (flag('allow_logout') and context['ip'] == path['ip']
                    and 'IP conflict' in str(result.get('msg', ''))):
                if not clear_wireless_conflict(path, portal):
                    raise AuthRejected('IP conflict')
                # Re-probe on the next cycle instead of reusing a stale AC/MAC.
                raise AuthRejected('wireless session cleared')
            return accepted(result)
        except (AuthRejected, ssl.SSLCertVerificationError):
            raise
        except NetError as exc:
            log('无线认证接口连接异常 %s' % type(exc.__cause__ or exc).__name__)
        except (ValueError, SyntaxError) as exc:
            raise AuthRejected('invalid portal response') from exc
    raise AuthRejected('portal unavailable')


def login_wired(path, portal):
    if path['kind'] != 'wired' or portal not in PORTALS:
        raise ValueError('Invalid wired gateway')
    stamp = str(int(time.time() * 1000))
    params = {'callback': 'dr' + stamp, 'DDDDD': USER_ACCOUNT, 'upass': USER_PASSWORD,
              '0MKKey': '123456', 'R1': '0', 'R3': '0', 'R6': '0', 'para': '00',
              'v6ip': '', '_': stamp}
    # Keep the original Dr.COM form, but never send passwords over cleartext HTTP.
    url = 'https://' + portal + '/drcom/login?' + urlencode(params)
    try:
        response = http_request('GET', url, path=path, timeout=6)
        if 500 <= response.status_code < 600:
            raise PortalUnavailable('Dr.COM server unavailable')
        result = parse_result(response)
    except (NetError, SyntaxError, ValueError) as exc:
        raise AuthRejected('Dr.COM response unavailable') from exc
    accepted(result)


def linux_addresses(iface):
    ip_bin = find_exe('ip', LINUX_BIN_DIRS)
    if not ip_bin:
        return []
    out = run_command([ip_bin, '-4', '-o', 'addr', 'show', 'dev', iface], timeout=4)
    return [addr for addr in re.findall(r'\binet (\d+\.\d+\.\d+\.\d+)/', out)
            if valid_ipv4(addr)]


def linux_iface_ipv4(iface):
    return next(iter(linux_addresses(iface)), '')


def linux_route_dev(target):
    ip_bin = find_exe('ip', LINUX_BIN_DIRS)
    if not ip_bin:
        return ''
    out = run_command([ip_bin, 'route', 'get', target], timeout=4)
    match = re.search(r'\bdev\s+(\S+)', out)
    return match.group(1) if match else ''


def valid_ipv4(address):
    return bool(address) and address != '0.0.0.0' and not address.startswith('169.254.')


def source_ip_for_path(path):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(3)
        apply_bind(sock, path)
        sock.connect((PORTALS[0], 80))
        address = sock.getsockname()[0]
        # During DHCP Linux may choose an address from a different device
        # even on a UDP socket using SO_BINDTODEVICE.
        if not IS_WINDOWS and address not in linux_addresses(path['iface']):
            return ''
        return address if valid_ipv4(address) else ''
    except OSError:
        return ''
    finally:
        sock.close()


def path_key(path):
    return (path['kind'], path['iface'], path['ip'])


def suspended_seconds():
    try:
        if IS_WINDOWS:
            return windows_native.suspended_seconds() if windows_native is not None else None
        if hasattr(time, 'CLOCK_BOOTTIME'):
            return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    except (OSError, AttributeError, ValueError):
        pass
    return None


class AutoLogin:
    def __init__(self):
        self.route_policy = None
        self.wired_prefixes = tuple(OPTIONS.get('wired_prefixes', ['172.']))
        self.mode = os.getenv('BJTU_MODE', OPTIONS.get('mode', 'auto')).strip().lower()
        self.auto_wifi = flag('auto_connect_wifi', True)
        self.prefer_wired = flag('prefer_wired', True)
        self.wifi_request = None
        self.managed_wifi = None
        self.return_key = None
        self.return_check = 0.0
        self.return_started = None
        self.next_login = {}
        self.next_probe = 0.0
        self.next_wifi_attempt = 0.0
        self.dhcp_wait = 0.0
        self.heartbeat = {}
        self.dns_cache = {}
        self.current_key = None
        self.last_state = None
        self.notice_times = {}
        self.adapters_cache = (0.0, None)
        self.native_wifi_retry = 0.0
        self.last_suspend = None
        self.power = None
        self.resume_count = 0
        self.last_link = None
        self.lan_present = False
        self.other_wifi_present = False
        self.settle_until = 0.0
        self.address_deadline = None
        self.fast_probe_until = 0.0
        self.wired_cache = {}
        self.failed_portal = {}
        self.failures = {}
        self.wired_retry = {}
        self.auth_pause = 0
        self.auth_error = None
        self.rejections = {}
        self.pending = {}
        self.release_deadline = 0.0
        self.login_verified = False
        self.unknown = {}
        self.preferred = None
        self.static_warnings = set()
        self.has_other_gateway = False
        self.can_bind = IS_WINDOWS or os.geteuid() == 0

    def set_state(self, state):
        if state != self.last_state:
            log(state)
            self.last_state = state

    def notice(self, event, message):
        # Limit recurring operational warnings without suppressing state transitions.
        now = time.monotonic()
        if now >= self.notice_times.get(event, 0):
            log(message)
            self.notice_times[event] = now + 300

    def power_transition(self):
        return self.power is not None and (
            self.power.suspended or self.power.resumes != self.resume_count)

    def check_resume(self, startup=False):
        previous = self.last_suspend
        current = suspended_seconds()
        if current is not None:
            self.last_suspend = current
        # A slow request or an NTP adjustment must not look like a wake.
        slept = current - previous if previous is not None and current is not None else 0
        if slept >= 1 and self.power and self.power.suspended:
            # The sleep clock advanced even if the resume callback was lost.
            self.power.suspended = False
        count = self.power.resumes if self.power else 0
        resumed = count != self.resume_count
        self.resume_count = count
        if not startup and not resumed and slept < 1:
            return
        now = time.monotonic()
        if IS_WINDOWS:
            delay = CHECK_INTERVAL if self.mode == 'auto' else 0
            if not startup:
                if self.last_link in ('wired', 'other'):
                    delay = WIRED_ADDRESS_WAIT
                elif self.last_link == 'wireless':
                    delay = 0
            self.settle_until = now + delay
            self.lan_present = False
        self.fast_probe_until = now + WIRED_ADDRESS_WAIT
        if startup:
            return
        log('系统已唤醒，重新检查网卡和联网状态')
        self.adapters_cache = (0.0, None)
        self.native_wifi_retry = 0.0
        self.address_deadline = None
        self.next_probe = self.next_wifi_attempt = self.dhcp_wait = 0.0
        self.current_key = self.return_key = None
        # Only carry an accepted request across sleep for its remaining active
        # lifetime. Never infer ownership from the SSID alone.
        if self.wifi_request and IS_WINDOWS:
            iface, deadline = self.wifi_request
            remaining = min(WIFI_CONNECT_COOLDOWN, deadline - now + max(0, slept))
            self.wifi_request = (iface, now + remaining) if remaining > 0 else None
        else:
            self.wifi_request = None
        self.wired_cache.clear()
        self.dns_cache.clear()
        self.heartbeat.clear()
        self.wired_retry.clear()
        self.failures.clear()
        self.unknown.clear()
        # Preserve pending gateway verification, credential blocks and login backoff.

    def windows_adapters(self):
        now = time.monotonic()
        expires, adapters = self.adapters_cache
        if adapters is not None and now < expires:
            return adapters
        if windows_native is not None:
            try:
                adapters = windows_native.adapters()
            except (OSError, ValueError, AttributeError) as exc:
                self.notice('adapters', '网卡查询失败，改用 PowerShell (%s)' % type(exc).__name__)
            else:
                # Share one snapshot within a pass, refresh before the next 5 s poll.
                self.adapters_cache = (now + 1, adapters)
                return adapters
        adapters = self.powershell_adapters()
        self.adapters_cache = (time.monotonic() + 15, adapters)
        return adapters

    @staticmethod
    def powershell_adapters():
        command = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "$ips=Get-NetIPAddress -AddressFamily IPv4;"
            "$gw=@((Get-NetRoute -DestinationPrefix '0.0.0.0/0').InterfaceIndex);"
            "Get-NetAdapter -Physical | ForEach-Object {"
            "$idx=$_.ifIndex;"
            "[pscustomobject]@{ifIndex=$_.ifIndex;Name=$_.Name;"
            "Gateway=($gw -contains $idx);"
            "Manual=@($ips | Where-Object { $_.InterfaceIndex -eq $idx -and "
            "$_.PrefixOrigin -eq 'Manual' } | ForEach-Object { $_.IPAddress });"
            "Description=$_.InterfaceDescription;Status=[string]$_.Status;"
            "MediaType=[string]$_.PhysicalMediaType}} | ConvertTo-Json -Compress"
        )
        out = run_command(['powershell', '-NoProfile', '-NonInteractive', '-Command', command], timeout=15)
        parsed_adapters = []
        try:
            data = json.loads(out) if out.strip() else []
            if isinstance(data, dict):
                data = [data]
            for item in data:
                parsed_adapters.append({
                    'iface': str(item.get('Name', '')),
                    'ifindex': item.get('ifIndex'),
                    'description': str(item.get('Description', '')),
                    'status': str(item.get('Status', '')),
                    'media': str(item.get('MediaType', '')),
                    'gateway': bool(item.get('Gateway')),
                    'manual': item.get('Manual') or [],
                })
        except ValueError:
            parsed_adapters = []
        return parsed_adapters

    @staticmethod
    def is_wireless_adapter(adapter):
        text = ' '.join((adapter.get('media', ''), adapter.get('description', ''),
                         adapter.get('iface', ''))).lower()
        return any(key in text for key in ('802.11', 'wireless', 'wi-fi', 'wlan', '无线'))

    def consider_wired(self, path, candidates, adapter=None):
        # A local management address must not suppress Wi-Fi recovery.
        # A non-campus default gateway, however, should be left alone.
        address = path['ip']
        if not address.startswith(self.wired_prefixes):
            if adapter is not None:
                gateway = adapter.get('gateway', False)
            else:
                ip = find_exe('ip', LINUX_BIN_DIRS)
                gateway = ip and run_command(
                    [ip, '-4', 'route', 'show', 'default', 'dev', path['iface']], timeout=4).strip()
            if gateway:
                self.has_other_gateway = True
            return
        key = path_key(path)
        if key not in self.static_warnings:
            if adapter is not None:
                manual = address in adapter.get('manual', [])
            else:
                ip = find_exe('ip', LINUX_BIN_DIRS)
                out = run_command([ip, '-4', '-o', 'addr', 'show', 'dev', path['iface']], timeout=4) if ip else ''
                manual = any('inet ' + address + '/' in line and 'valid_lft forever' in line
                             and ' dynamic ' not in line for line in out.splitlines())
            if manual:
                log('警告：%s 使用疑似静态有线地址，仍须核验校园门户' % path['iface'])
                self.static_warnings.add(key)
        candidates.append(path)

    def wired_candidates(self):
        self.has_other_gateway = False
        candidates = []
        if self.mode not in ('auto', 'wired'):
            return candidates
        if IS_WINDOWS:
            waiting_for_address = False
            for adapter in self.windows_adapters():
                if not adapter.get('iface') or adapter.get('status', '').lower() != 'up':
                    continue
                if WIRED_IFACE_ENV and adapter['iface'].casefold() != WIRED_IFACE_ENV.casefold():
                    continue
                if self.is_wireless_adapter(adapter):
                    continue
                text = (adapter.get('description', '') + ' ' + adapter.get('iface', '')).lower()
                if any(key in text for key in ('virtual', 'tailscale', 'hyper-v', 'wsl', 'tap', 'tun',
                                               'loopback', 'bluetooth', 'wan miniport')):
                    continue
                path = {'kind': 'wired', 'iface': adapter['iface'],
                        'ifindex': adapter.get('ifindex'), 'ip': ''}
                address = source_ip_for_path(path)
                if not valid_ipv4(address):
                    waiting_for_address = True
                    continue
                path['ip'] = address
                self.consider_wired(path, candidates, adapter)
            if not waiting_for_address or candidates:
                self.address_deadline = None
            elif self.address_deadline is None:
                self.address_deadline = time.monotonic() + WIRED_ADDRESS_WAIT
            return candidates
        base = '/sys/class/net'
        try:
            names = sorted(os.listdir(base))
        except OSError:
            return candidates
        for name in names:
            if WIRED_IFACE_ENV and name != WIRED_IFACE_ENV:
                continue
            if name.startswith(('lo', 'wlan', 'tailscale', 'tun', 'tap', 'docker', 'veth', 'br-', 'virbr',
                                'wg', 'zt', 'mihomo', 'clash', 'meta')):
                continue
            iface_dir = os.path.join(base, name)
            if (name == WLAN_IFACE_ENV or name.startswith('wl') or
                    os.path.isdir(os.path.join(iface_dir, 'wireless')) or
                    os.path.exists(os.path.join(iface_dir, 'phy80211'))):
                continue
            if not os.path.isdir(iface_dir):
                continue
            if not (os.path.exists(os.path.join(iface_dir, 'device')) or name.startswith(('eth', 'en'))):
                continue
            try:
                with open(os.path.join(iface_dir, 'operstate')) as stream:
                    state = stream.read().strip()
            except OSError:
                continue
            if state != 'up':
                continue
            path = {'kind': 'wired', 'iface': name, 'ifindex': None, 'ip': ''}
            if self.can_bind:
                path['ip'] = source_ip_for_path(path)
            else:
                path['ip'] = linux_iface_ipv4(name)
                if path['ip'] and linux_route_dev(PORTALS[0]) != name:
                    continue
            if path['ip']:
                self.consider_wired(path, candidates)
        return candidates

    def wired_portal(self, path, refresh=False):
        key = path_key(path)
        now = time.monotonic()
        cached = self.wired_cache.get(key)
        if not refresh and cached:
            ttl = CHECK_INTERVAL if cached[0] is None and cached[1] < self.fast_probe_until else 60
            if now - cached[1] < ttl:
                return cached[0]
        result = None
        # Revalidate the other wired portal after backoff before sending credentials.
        failed = self.failed_portal.get(key)
        for portal in sorted(PORTALS, key=lambda host: host == failed):
            try:
                response = http_request('GET', 'http://' + portal + '/', path=path, timeout=4)
            except NetError:
                continue
            if response.status_code != 200:
                continue
            title = re.search(r'<title\b[^>]*>\s*(注销页|上网登录页)\s*</title>', response.text, re.I)
            if title and any(marker in response.text for marker in PORTAL_MARKERS + ('DDDDD',)):
                result = (portal, title.group(1) == '注销页')
                break
        self.wired_cache[key] = (result, now)
        return result

    def wireless_iface(self):
        if IS_WINDOWS:
            for adapter in self.windows_adapters():
                if WLAN_IFACE_ENV and adapter.get('iface', '').casefold() != WLAN_IFACE_ENV.casefold():
                    continue
                if adapter.get('iface') and self.is_wireless_adapter(adapter):
                    return {'iface': adapter['iface'], 'ifindex': adapter.get('ifindex')}
            return None
        try:
            names = sorted(name for name in os.listdir('/sys/class/net') if name.startswith('wl') or
                           os.path.isdir('/sys/class/net/' + name + '/wireless') or
                           os.path.exists('/sys/class/net/' + name + '/phy80211'))
        except OSError:
            names = []
        if WLAN_IFACE_ENV:
            names = [name for name in names if name == WLAN_IFACE_ENV]
        return {'iface': names[0], 'ifindex': None} if names else None

    def current_ssid(self, iface):
        if IS_WINDOWS:
            if windows_native is not None and time.monotonic() >= self.native_wifi_retry:
                try:
                    return windows_native.current_ssid(iface)
                except (OSError, ValueError, AttributeError) as exc:
                    self.notice('ssid', '无线状态查询失败，改用 netsh (%s)' % type(exc).__name__)
                    self.native_wifi_retry = time.monotonic() + 30
            out = run_command(['netsh', 'wlan', 'show', 'interfaces'], timeout=8)
            blocks = re.split(r'\r?\n\s*\r?\n', out)
            block = next((b for b in blocks if re.search(
                r'^[^:\n]+:\s*' + re.escape(iface) + r'\s*$', b, re.M)), '')
            match = re.search(r'^\s*SSID\s*:\s*(.+?)\s*$', block, re.M)
            if match:
                return match.group(1).strip()
            if (re.search(r'(?im)^\s*(?:State|状态)\s*[:：]\s*(?:disconnected|已断开连接|已断开)\s*$', block)
                    and not re.search(r'(?i)(?:hardware|software)\s+off|(?:硬件|软件)\s*关(?:闭)?', block)):
                return ''
            return None
        for path in ('/sbin/iwgetid', '/usr/sbin/iwgetid', '/usr/bin/iwgetid'):
            if os.path.exists(path):
                out = run_command([path, iface, '-r'], timeout=6).strip()
                if out:
                    return out.splitlines()[0].strip()
        for path in ('/sbin/iw', '/usr/sbin/iw', '/usr/bin/iw'):
            if os.path.exists(path):
                out = run_command([path, 'dev', iface, 'link'], timeout=6)
                if 'Not connected' in out:
                    return ''
                match = re.search(r'^\s*SSID:\s*(.+)$', out, re.M)
                if match:
                    return match.group(1).strip()
        for path in ('/sbin/wpa_cli', '/usr/sbin/wpa_cli', '/usr/bin/wpa_cli'):
            if os.path.exists(path):
                out = run_command([path, '-i', iface, 'status'], timeout=6)
                match = re.search(r'^ssid=(.*)$', out, re.M)
                if match and match.group(1).strip():
                    return match.group(1).strip()
                if 'wpa_state=DISCONNECTED' in out or 'wpa_state=INACTIVE' in out:
                    return ''
        nmcli = find_exe('nmcli', LINUX_BIN_DIRS)
        if nmcli:
            out = run_command([nmcli, '-t', '-f', 'ACTIVE,SSID', 'dev', 'wifi', 'list',
                               'ifname', iface, '--rescan', 'no'])
            for line in out.splitlines():
                if line.startswith('yes:'):
                    return line[4:] or None
            state = run_command([nmcli, '-g', 'GENERAL.STATE', 'dev', 'show', iface])
            if state.startswith('30 '):
                return ''
        return None

    def connect_wifi(self, iface):
        if not self.auto_wifi or self.mode not in ('auto', 'wireless'):
            return
        if IS_WINDOWS:
            if self.power_transition():
                return False
            return run_command(['netsh', 'wlan', 'connect', 'name=' + TARGET_SSID,
                                'interface=' + iface], timeout=12, success_only=True)
        if os.geteuid() != 0:
            return
        # IFF_UP is the administrative switch. A disconnected radio can still be UP.
        try:
            flags = (Path('/sys/class/net') / iface / 'flags').read_text()
            if not int(flags.strip(), 0) & 1:
                return
        except (OSError, ValueError):
            return
        nmcli = find_exe('nmcli', LINUX_BIN_DIRS)
        if nmcli and run_command([nmcli, '-t', '-f', 'RUNNING', 'general']).strip() == 'running':
            return run_command([nmcli, '--wait', '8', 'device', 'wifi', 'connect', TARGET_SSID,
                                'ifname', iface], timeout=10, success_only=True)
        requested = False
        wpa_cli = find_exe('wpa_cli', LINUX_BIN_DIRS)
        if wpa_cli:
            # reconfigure alone leaves wpa_supplicant in DISCONNECTED after
            # a control-interface disconnect. Resume only with a saved profile.
            base = [wpa_cli, '-i', iface]
            profiles = run_command(base + ['list_networks'], timeout=6)
            if not any(row.split('\t')[1:2] == [TARGET_SSID] for row in profiles.splitlines()):
                run_command(base + ['reconfigure'], timeout=8)
                profiles = run_command(base + ['list_networks'], timeout=6)
            if any(row.split('\t')[1:2] == [TARGET_SSID] for row in profiles.splitlines()):
                requested = 'OK' in run_command(base + ['reconnect'], timeout=6).splitlines()
        dhcpcd_bin = find_exe('dhcpcd', LINUX_BIN_DIRS)
        if dhcpcd_bin:
            run_command([dhcpcd_bin, iface], timeout=10)
        return requested

    def release_wifi(self, iface):
        if IS_WINDOWS:
            cmd = ['netsh', 'wlan', 'disconnect', 'interface=' + iface]
        else:
            nmcli = find_exe('nmcli', LINUX_BIN_DIRS)
            if nmcli and run_command([nmcli, '-t', '-f', 'RUNNING', 'general']).strip() == 'running':
                cmd = [nmcli, '--wait', '5', 'device', 'disconnect', iface]
            else:
                wpa = find_exe('wpa_cli', LINUX_BIN_DIRS)
                if not wpa:
                    return False
                cmd = [wpa, '-i', iface, 'disconnect']
        if self.current_ssid(iface) != TARGET_SSID or self.power_transition():
            return False
        if not run_command(cmd, success_only=True):
            return False
        # The OS may acknowledge the request before reporting disassociation.
        deadline = time.monotonic() + 3
        for delay in (0, 0.25, 0.5, 1):
            if delay:
                if time.monotonic() + delay > deadline:
                    break
                time.sleep(delay)
            ssid = self.current_ssid(iface)
            if ssid == '':
                return True
            if ssid not in (None, TARGET_SSID):
                break
        return False

    def verified_wired(self, path):
        # Never authenticate or trust an HTTP redirect to decide whether to drop Wi-Fi.
        status = self.wired_portal(path, refresh=True)
        if not status or not status[1]:
            return False
        try:
            page = http_request('GET', 'https://' + status[0] + '/', path=path, timeout=4)
            return (page.status_code == 200 and
                    bool(re.search(r'<title\b[^>]*>\s*注销页\s*</title>', page.text, re.I)) and
                    any(marker in page.text for marker in PORTAL_MARKERS) and
                    self.external_access(path)[0] == State.ONLINE)
        except (NetError, ssl.SSLCertVerificationError):
            return False

    def wired_return(self, candidates):
        if self.mode != 'auto' or not self.auto_wifi or not self.prefer_wired:
            return None
        if not (self.wifi_request or self.managed_wifi):
            return None
        now = time.monotonic()
        if self.wifi_request:
            iface, deadline = self.wifi_request
            if now > deadline:
                self.wifi_request = None
            else:
                ssid = self.current_ssid(iface)
                if ssid == '':
                    return None
                self.wifi_request = None
                if ssid == TARGET_SSID:
                    self.managed_wifi = iface
        iface = self.managed_wifi
        if not iface:
            return None
        if self.current_ssid(iface) != TARGET_SSID:
            self.managed_wifi = self.return_key = None
            return None
        if not candidates or any(now - t < VERIFY_DELAYS[-1] for t in self.pending.values()):
            self.return_key = None
            return None
        path = candidates[0]
        key = path_key(path)
        if key != self.return_key:
            self.return_key = key
            self.return_check = 0
            self.return_started = None
        if now < self.return_check:
            return None
        if not path['ip'].startswith(self.wired_prefixes) or not self.verified_wired(path):
            self.return_started = None
            self.return_check = time.monotonic() + PROBE_INTERVAL
            return None
        now = time.monotonic()
        if self.return_started is None or now - self.return_started > 45:
            self.return_started = now
            self.return_check = now + 20
            return None
        if self.power_transition():
            return None
        self.managed_wifi = self.return_key = None
        if self.release_wifi(iface):
            log('校园有线两次验证通过，已断开自动连接的校园无线 ' + iface)
        else:
            log('校园有线已恢复，未确认无线断开，停止尝试')
        self.wired_retry.pop(key, None)
        self.preferred = None
        self.next_probe = 0
        return path

    def choose_path(self):
        if self.power_transition():
            return None
        candidates = self.wired_candidates()
        if IS_WINDOWS and self.mode == 'auto':
            # A driver may disappear just before Windows reports suspend.
            present = bool(candidates or self.has_other_gateway)
            if present:
                self.last_link = 'wired'
            elif self.lan_present:
                self.settle_until = max(self.settle_until, time.monotonic() + CHECK_INTERVAL)
            self.lan_present = present
        if candidates:
            self.settle_until = 0.0
        elif self.mode == 'auto':
            # Discard stale portal and switch decisions even if DHCP reuses the IP.
            self.wired_cache.clear()
            self.return_key = None
        restored = self.wired_return(candidates)
        if restored:
            return restored
        # During the release window do not bring a second interface online.
        for key, started in self.pending.items():
            if time.monotonic() - started >= VERIFY_DELAYS[-1]:
                continue
            if key[0] == 'wireless':
                existing = self.wifi_path(connect=False)
                return existing if existing and path_key(existing) == key else None
            return next((item for item in candidates if path_key(item) == key), None)
        if self.preferred:
            for active in candidates:
                if path_key(active) == self.preferred:
                    return active
            # Keep an already-online fallback until it fails or disappears.
            if self.preferred[0] == 'wireless':
                existing = self.wifi_path(connect=False)
                if existing and path_key(existing) == self.preferred:
                    return existing
            self.preferred = None
        for candidate in candidates:
            key = path_key(candidate)
            if self.wired_retry.get(key, 0) > time.monotonic():
                continue
            if self.wired_portal(candidate):
                return candidate
        allow_wifi = not candidates or any(
            self.wired_retry.get(path_key(c), 0) > time.monotonic() for c in candidates)
        connect = allow_wifi and not self.has_other_gateway
        if connect and self.mode == 'auto' and self.auto_wifi:
            now = time.monotonic()
            if self.address_deadline is not None and now < self.address_deadline:
                self.set_state('有线已连接，等待获取 IPv4 地址')
                connect = False
            elif now < self.settle_until:
                connect = False
        return self.wifi_path(connect=connect)

    def wifi_path(self, connect):
        if self.mode not in ('auto', 'wireless'):
            return None
        connect = connect and self.auto_wifi
        wlan = self.wireless_iface()
        if not wlan:
            self.set_state('等待网络：未检测到有线校园网或无线网卡')
            return None
        iface = wlan.get('iface')
        ssid = self.current_ssid(iface)
        if IS_WINDOWS and not self.power_transition():
            if ssid:
                self.last_link = 'wireless' if ssid == TARGET_SSID else 'other'
                self.other_wifi_present = ssid != TARGET_SSID
            elif self.other_wifi_present and ssid == '':
                self.other_wifi_present = False
                self.settle_until = max(self.settle_until, time.monotonic() + CHECK_INTERVAL)
        if ssid != TARGET_SSID:
            self.dhcp_wait = 0.0
        if ssid is None or (not connect and ssid != TARGET_SSID):
            return None
        if ssid and ssid != TARGET_SSID and not flag('force_wifi'):
            self.set_state('保留当前无线网络')
            return None
        if ssid != TARGET_SSID:
            now = time.monotonic()
            if self.power_transition():
                return None
            if IS_WINDOWS and self.last_link == 'other' and now < self.settle_until:
                return None
            if now >= self.next_wifi_attempt:
                self.next_wifi_attempt = now + WIFI_CONNECT_COOLDOWN
                self.notice('wifi', '尝试自动连接校园无线 ' + iface)
                if self.connect_wifi(iface) and self.mode == 'auto' and self.prefer_wired:
                    self.wifi_request = (iface, time.monotonic() + WIFI_CONNECT_COOLDOWN)
                self.next_probe = 0.0
            self.set_state('等待校园无线连接 ' + iface)
            return None
        path = {'kind': 'wireless', 'iface': iface, 'ifindex': wlan.get('ifindex'), 'ip': ''}
        if self.can_bind:
            path['ip'] = source_ip_for_path(path)
        else:
            if linux_route_dev(PORTALS[0]) != iface:
                self.set_state('默认路由不在 %s；请用 root 运行以绑定无线网卡' % iface)
                return None
            path['ip'] = linux_iface_ipv4(iface)
        if not path['ip']:
            self.set_state('已连接校园无线，等待获取 IPv4 地址 ' + iface)
            # Do not restart association while DHCP is still negotiating.
            if connect and not IS_WINDOWS:
                now = time.monotonic()
                if not self.dhcp_wait:
                    self.dhcp_wait = now + 30
                elif now >= self.dhcp_wait:
                    self.dhcp_wait = now + 60
                    self.connect_wifi(iface)
            return None
        self.dhcp_wait = 0.0
        return path

    def failed_probe(self, path):
        key = path_key(path)
        self.failures[key] = self.failures.get(key, 0) + 1
        if self.failures[key] >= 3:
            self.failures.pop(key)
            self.preferred = None
            if path['kind'] == 'wired':
                self.wired_retry[key] = time.monotonic() + 300
                self.wired_cache.clear()
                self.next_probe = 0
                log('有线连续三次探测失败，五分钟后重新评估')

    def check_access(self, path):
        key = path_key(path)
        if path['kind'] == 'wired':
            status = self.wired_portal(path, refresh=key in self.pending)
            if not status:
                return State.UNKNOWN, None
            portal, logged_in = status
            if not logged_in:
                return State.CAPTIVE, portal
        return self.external_access(path)

    def external_access(self, path):
        key = path_key(path)
        received = False
        for host, resource in [('www.baidu.com', '/'), ('www.msftconnecttest.com', '/connecttest.txt')]:
            try:
                cache_key = (key, host)
                addr, stamp = self.dns_cache.get(cache_key, ('', 0))
                if not addr or time.monotonic() - stamp >= 300:
                    addr = resolve_host(host, path)
                    self.dns_cache[cache_key] = (addr, time.monotonic())
                response = http_request('GET', 'http://' + addr + resource, path=path,
                                        headers={'Host': host}, timeout=HTTP_TIMEOUT, max_body=8192)
            except NetError:
                self.dns_cache.pop(cache_key, None)
                continue
            received = True
            if path['kind'] == 'wireless':
                info = captive_context(response, path['ip'])
                if info['captive']:
                    if not info['context']:
                        return State.UNKNOWN, None
                    return State.CAPTIVE, info['context']
            if host == 'www.baidu.com':
                loc = urlsplit(response.headers.get('Location', ''))
                if (response.status_code in (301, 302, 303, 307, 308)
                        and loc.scheme in ('http', 'https')
                        and loc.hostname in ('www.baidu.com', 'baidu.com', 'm.baidu.com')):
                    return State.ONLINE, None
                if (response.status_code == 200 and re.search(
                        r'<title[^>]*>\s*百度一下[，,]你就知道\s*</title>', response.text, re.I)):
                    return State.ONLINE, None
            elif response.status_code == 200 and response.text.strip() == 'Microsoft Connect Test':
                return State.ONLINE, None
        return (State.UNKNOWN if received else State.NETWORK_ERROR), None

    def defer_login(self, key, reason):
        count = self.rejections.get(key, 0)
        delay = RETRY_DELAYS[min(count, len(RETRY_DELAYS) - 1)]
        self.rejections[key] = count + 1
        self.next_login[key] = time.monotonic() + delay
        log('%s %s，%s 秒后允许重试' % (key[1], reason, delay))

    def other_online(self, path):
        # Read-only check, never connect, disconnect or submit on the alternate.
        if path['kind'] == 'wired':
            alternate = self.wifi_path(connect=False)
            candidates = [alternate] if alternate else []
        else:
            candidates = []
        candidates.extend(c for c in self.wired_candidates() if c['iface'] != path['iface'])
        for other in candidates:
            try:
                state, _ = self.check_access(other)
            except NetError:
                continue
            if state == State.ONLINE:
                return other
        return None

    def probe_and_auth(self, path):
        key = path_key(path)
        try:
            state, context = self.check_access(path)
        except NetError:
            state, context = State.UNKNOWN, None
        now = time.monotonic()
        if state == State.ONLINE:
            if key in self.pending:
                self.login_verified = now - self.pending[key] <= VERIFY_DELAYS[-1] + CHECK_INTERVAL
            self.pending.clear()
            self.next_login.pop(key, None)
            self.rejections.pop(key, None)
            self.unknown.pop(key, None)
            self.on_healthy(path, now)
            return state
        self.login_verified = False
        if key in self.pending:
            elapsed = now - self.pending[key]
            remaining = next((t for t in VERIFY_DELAYS if t > elapsed), None)
            if remaining is not None:
                self.next_probe = self.pending[key] + remaining
                return State.PENDING
            self.pending.pop(key)
            self.defer_login(key, '等待放行超时')
            self.next_probe = now + PROBE_RETRY_INTERVAL
            self.failed_probe(path)
            return State.NETWORK_ERROR
        self.next_probe = now + PROBE_RETRY_INTERVAL
        self.wired_cache.pop(key, None)
        if state != State.CAPTIVE:
            self.unknown[key] = self.unknown.get(key, 0) + 1
            if state == State.NETWORK_ERROR or self.unknown[key] >= 3:
                self.failed_probe(path)
            self.set_state('外网探测未确认联网，保留会话 ' + path['iface'])
            return state
        self.unknown.pop(key, None)
        if now < self.release_deadline:
            self.next_probe = min(self.release_deadline, now + CHECK_INTERVAL)
            return State.COOLDOWN
        if now < max(self.next_login.get(key, 0), self.auth_pause):
            return State.COOLDOWN
        if any(k != key and now < started + VERIFY_DELAYS[-1]
               for k, started in self.pending.items()):
            self.next_probe = now + CHECK_INTERVAL
            return State.COOLDOWN
        alternate = self.other_online(path)
        if alternate:
            self.preferred = path_key(alternate)
            self.wired_retry.pop(self.preferred, None)
            self.next_probe = 0
            self.set_state('保留已联网接口，跳过第二次认证 ' + alternate['iface'])
            return State.COOLDOWN
        try:
            if path['kind'] == 'wired':
                login_wired(path, context)
            else:
                login_wireless(path, context)
        except (AuthRejected, ssl.SSLCertVerificationError) as exc:
            category = rejection_type(str(exc)) if isinstance(exc, AuthRejected) else 'tls'
            if isinstance(exc, PortalUnavailable):
                self.failed_portal[key] = context
                self.wired_cache.pop(key, None)
            self.auth_error = category
            if category == 'credentials':
                self.auth_pause = float('inf')
                log('账号或密码错误，暂停认证直至更新凭据')
            elif category == 'account':
                self.auth_pause = time.monotonic() + ACCOUNT_COOLDOWN
                log('账号状态受限，暂停认证 30 分钟')
            else:
                self.defer_login(key, '证书验证失败' if category == 'tls' else '认证暂未成功')
                self.failed_probe(path)
            return State.REJECTED
        self.wired_cache.pop(key, None)
        self.auth_error = None
        self.pending[key] = time.monotonic()
        self.next_probe = self.pending[key] + VERIFY_DELAYS[0]
        log('认证已受理，等待网关放行 ' + path['iface'])
        return State.PENDING

    def on_healthy(self, path, now):
        key = path_key(path)
        self.failures.pop(key, None)
        self.failed_portal.pop(key, None)
        if path['kind'] == 'wireless':
            self.notice_times.pop('wifi', None)
            self.preferred = key
        if key not in self.heartbeat or now - self.heartbeat[key] >= HEARTBEAT_INTERVAL:
            log('外网直连验证通过 %s iface=%s ip=%s' %
                ('有线' if path['kind'] == 'wired' else '无线', path['iface'], path['ip']))
            self.heartbeat[key] = now
        self.next_probe = time.monotonic() + PROBE_INTERVAL

    @staticmethod
    def path_allowed(key, values):
        # Called before apply_settings, while TARGET_SSID still identifies the old WLAN.
        kind, iface, ip = key
        if values['mode'] not in ('auto', kind):
            return False
        if kind == 'wired':
            return (values['wired_iface'] in ('', iface) and
                    ip.startswith(tuple(values['wired_prefixes'])))
        return (kind == 'wireless' and values['wlan_iface'] in ('', iface) and
                values['ssid'] == TARGET_SSID)

    def refresh(self, store):
        global USER_ACCOUNT, USER_PASSWORD
        values = store.settings(effective=True)
        credentials = store.load_credentials(effective=True)
        changed = credentials != (USER_ACCOUNT, USER_PASSWORD)
        policy = tuple(values[key] for key in (
            'mode', 'wired_iface', 'wlan_iface', 'ssid', 'wired_prefixes',
            'auto_connect_wifi', 'prefer_wired', 'force_wifi'))
        reroute = self.route_policy != policy
        if changed:
            USER_ACCOUNT, USER_PASSWORD = credentials
            self.auth_pause = 0
            self.auth_error = None
        if changed or reroute:
            # Keep the original timestamp only for a still-eligible path. choose_path
            # rechecks the exact interface and IP before following a pending login.
            for key, started in list(self.pending.items()):
                if changed or not self.path_allowed(key, values):
                    del self.pending[key]
                    self.release_deadline = max(self.release_deadline, started + VERIFY_DELAYS[-1])
            if changed or not self.current_key or not self.path_allowed(self.current_key, values):
                self.login_verified = False
                self.current_key = None
            for cache in (self.next_login, self.rejections, self.failures, self.wired_retry,
                          self.unknown, self.heartbeat, self.failed_portal):
                cache.clear()
            self.preferred = self.return_key = self.return_started = None
            self.return_check = 0
            self.last_state = None
        if reroute:
            self.last_link = None
            self.lan_present = self.other_wifi_present = False
            # A previous policy never grants permission to drop the old interface.
            self.managed_wifi = self.wifi_request = self.address_deadline = None
            self.next_wifi_attempt = self.dhcp_wait = self.native_wifi_retry = 0
            self.has_other_gateway = False
            self.static_warnings.clear()
            self.route_policy = policy
            self.wired_prefixes = tuple(values['wired_prefixes'])
            self.check_resume(startup=True)
        apply_settings(values)
        self.mode = values['mode']
        self.auto_wifi = values['auto_connect_wifi']
        self.prefer_wired = values['prefer_wired']
        self.adapters_cache = (0.0, None)
        self.wired_cache.clear()
        self.dns_cache.clear()
        self.next_probe = 0

    def run(self, store=None, stop_wait=None):
        if not singleton():
            log('统一认证脚本已有实例，本次退出')
            return 2
        if IS_WINDOWS and windows_native is not None:
            try:
                self.power = windows_native.PowerEvents()
            except (AttributeError, OSError):
                log('无法订阅电源事件，使用休眠时钟检测唤醒')
        try:
            return self._run(store, stop_wait)
        finally:
            if self.power:
                self.power.close()
                self.power = None

    def _run(self, store, stop_wait):
        reporter = Reporter(store) if store else None
        if reporter:
            reporter.publish('starting')
        if not reporter and (not USER_ACCOUNT or not USER_PASSWORD):
            log('未配置账号密码：请设置环境变量 BJTU_USER_ACCOUNT/BJTU_USER_PASSWORD 或创建 credentials.json')
            return 2
        once = '--once' in sys.argv
        if self.mode not in ('auto', 'wired', 'wireless'):
            log('BJTU_MODE 无效，暂停认证；请设置 auto、wired 或 wireless 后重启')
            if once:
                return 2
        log('BJTU 自动登录 V%s 启动 PID=%s os=%s' %
            (VERSION, os.getpid(), 'windows' if IS_WINDOWS else 'linux'))
        revision = None
        starting = not once

        def pause(seconds):
            if stop_wait is not None:
                return stop_wait(seconds)
            time.sleep(seconds)
            return False

        while True:
            try:
                if reporter:
                    try:
                        current_revision = tuple(p.stat().st_mtime_ns if p.exists() else None
                                                 for p in (store.config, store.credentials))
                        if revision != current_revision:
                            self.refresh(store)
                            reporter.data.update(mode=self.mode, ready=True, login_verified=False)
                            reporter.publish('starting')
                            revision = current_revision
                            log('已加载配置及凭据')
                    except (ValueError, OSError, TypeError):
                        revision = None
                        reporter.data.update(ready=False, login_verified=False)
                        if reporter.data['state'] != 'invalid_config':
                            reporter.publish('invalid_config', error='config_or_credentials')
                        else:
                            reporter.publish()
                        self.notice('config', '配置或凭据不可用，暂停认证，修正后自动恢复')
                        if once:
                            return 2
                        if pause(CHECK_INTERVAL):
                            return 0
                        continue
                    if reporter.requested():
                        self.next_probe = 0
                        self.wired_cache.clear()
                        self.dns_cache.clear()
                self.check_resume(startup=starting)
                starting = False
                path = self.choose_path()
                if self.power_transition():
                    if pause(1):
                        return 0
                    continue
                if not path:
                    self.login_verified = False
                    if reporter:
                        reporter.data['login_verified'] = False
                        reporter.publish('waiting' if reporter.data['state'] != 'waiting' else None)
                    self.current_key = None
                    if once:
                        return 3
                    if pause(CHECK_INTERVAL):
                        return 0
                    continue
                key = path_key(path)
                if key != self.current_key:
                    self.login_verified = False
                    self.dns_cache.clear()
                    self.current_key = key
                    self.next_probe = 0.0
                    self.last_state = None
                    if path['kind'] == 'wired':
                        log('优先使用有线校园网 iface=%s ip=%s' % (path['iface'], path['ip']))
                    else:
                        log('检测到无线网页认证网络 ip=' + path['ip'])
                current = time.monotonic()
                if current < self.next_probe:
                    if reporter:
                        reporter.publish()
                    if once:
                        return 3
                    if pause(CHECK_INTERVAL):
                        return 0
                    continue
                status = self.probe_and_auth(path)
                if reporter:
                    error = self.auth_error if status in (State.REJECTED, State.COOLDOWN) else None
                    reporter.data['login_verified'] = self.login_verified
                    reporter.publish(status.name.lower(), path, error, checked=True,
                                     next_check=time.time()+max(0, self.next_probe-time.monotonic()))
                if status != State.ONLINE:
                    self.heartbeat.pop(key, None)
                if once:
                    return 0 if status == State.ONLINE else 4
                if pause(CHECK_INTERVAL):
                    return 0
            except Exception as exc:
                if reporter:
                    reporter.data['login_verified'] = False
                    reporter.publish('network_error', error='probe_failed')
                self.notice('loop', '网络检测异常 %s，稍后重试' % type(exc).__name__)
                self.dns_cache = {}
                self.current_key = None
                if once:
                    raise
                if pause(ERROR_INTERVAL):
                    return 0


if __name__ == '__main__':
    sys.exit(AutoLogin().run(STORE))



