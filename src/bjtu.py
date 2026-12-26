"""Management entry point shared by Windows scripts and /usr/local/bin/bjtu."""
import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __name__ == '__main__' and not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.config import Store, VERSION, parse_option, validate
from src.core.runtime import status


def change_credentials(store, unattended=False):
    if unattended and ('BJTU_USER_ACCOUNT' in os.environ or 'BJTU_USER_PASSWORD' in os.environ):
        store.save_credentials(os.getenv('BJTU_USER_ACCOUNT'), os.getenv('BJTU_USER_PASSWORD'))
        return
    if not sys.stdin.isatty():
        raise ValueError('请使用交互终端输入凭据')
    print('\n校园网账号')
    account = input('  学号或工号 > ')
    password = getpass.getpass('  密码（输入时不显示）> ')
    store.save_credentials(account, password)


def initialize(store):
    values = store.settings()
    if not store.config.exists() and 'BJTU_SSID' in os.environ:
        values = validate(dict(values, ssid=os.environ['BJTU_SSID']))
    if store.credentials.exists():
        store.load_credentials()
        print("沿用已保存的校园网账号")
    else:
        change_credentials(store, unattended=True)
    if not store.config.exists():
        store.save_settings(values)
    store.log.parent.mkdir(mode=0o700, exist_ok=True)


def devices():
    """Read physical interface names without associating, scanning or authenticating."""
    result = {'wired': [], 'wireless': []}
    if os.name == 'nt':
        import src.core.windows
        for item in src.core.windows.adapters():
            result['wireless' if item['media'] else 'wired'].append(item['iface'])
    else:
        for path in Path('/sys/class/net').iterdir():
            if (path / 'device').exists():
                wifi = (path / 'wireless').exists() or (path / 'phy80211').exists()
                result['wireless' if wifi else 'wired'].append(path.name)
    return result


def describe_install(store, timeout=12):
    # Observe the daemon's existing probe. Never call --once or submit a second login.
    deadline = time.monotonic() + timeout
    while True:
        data = status(store)
        state = data.get('state')
        if state == 'invalid_config':
            raise ValueError('后台无法加载配置或凭据')
        ready = data['running'] and data.get('ready') and data.get('version') == VERSION
        if ready and state not in ('starting', 'pending'):
            break
        if time.monotonic() >= deadline:
            if not ready:
                raise ValueError('本目录的后台未就绪，请检查运行权限和其他实例')
            break
        time.sleep(.4)
    if state == 'online':
        result = '已认证，可以上网' if data.get('login_verified') else '可以上网，未重新登录，账号密码尚未验证'
    elif data.get('last_error') == 'credentials':
        result = '账号或密码错误，已暂停登录。请在账号管理中修改'
    elif data.get('last_error') == 'account':
        result = '账号受限，已暂停重试'
    elif state == 'waiting':
        result = '等待校园网连接，获取地址后自动检测'
    else:
        result = '暂未确认能否上网，后台会继续检测'
    print('  网络    ' + result)


def maintenance(store):
    print('''
已安装 BJTU 校园网自动登录

  [1] 更新或修复    保留账号和设置
  [2] 修改账号      重新输入账号和密码
  [3] 打开管理器    调整连接设置或管理后台
  [4] 卸载程序      可选择保留数据

  [0] 退出
''')
    while True:
        choice = input('请选择 0-4 > ').strip()
        if choice == '1':
            return 10  # The calling installer continues only on this explicit choice.
        if choice == '2':
            change_credentials(store)
            print('账号和密码已更新')
        elif choice == '3':
            from src.tui.menu import menu
            menu(store)
        elif choice == '4':
            confirm = input('卸载并保留数据按 y，清除全部数据请输入 PURGE，回车取消 > ')
            if confirm in ('y','PURGE'):
                service(store, 'uninstall')
                if confirm == 'PURGE':
                    purge(store)
        elif choice not in ('0',''):
            continue
        return 0


def startup_enabled(store):
    """Return the persistent trigger state, independent of the running worker."""
    if getattr(sys,'frozen',False):
        from src.gui.portable import startup
        return startup()
    if os.name == 'nt':
        cmd = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
               str(store.home / 'src' / 'windows' / 'install.ps1'), '-Action', 'startup']
    elif store.home == Path('/opt/bjtu-autologin'):
        cmd = ['systemctl', 'is-enabled', 'bjtu-autologin.service']
    else:
        return None
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=10,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return None
    # systemctl returns nonzero for a disabled unit.
    state = result.stdout.strip()
    if state == b'enabled' and result.returncode == 0:
        return True
    if state == b'disabled':
        return False
    return None


def service(store, action, quiet=False):
    if getattr(sys,'frozen',False):
        from src.gui.portable import service as portable_service
        return portable_service(store,action)
    if os.name == 'nt':
        script = store.home / 'src' / 'windows' / 'install.ps1'
        cmd = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
               str(script), '-Action', action]
    else:
        if os.geteuid() != 0 or store.home != Path('/opt/bjtu-autologin'):
            raise ValueError('请使用 sudo bjtu 管理已安装的服务')
        if action == 'uninstall':
            cmd = ['/bin/bash', str(store.home / 'uninstall.sh')]
        else:
            cmd = ['systemctl', action, 'bjtu-autologin.service']
    subprocess.run(cmd, check=True, timeout=90, capture_output=quiet,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if quiet else 0)
    if action in ('start', 'restart'):
        for _ in range(30):
            if status(store)['running']:
                return
            time.sleep(.3)
        raise ValueError('未检测到本目录的后台进程，请查看日志或检查其他安装')


def purge(store):
    if status(store)['running']:
        raise ValueError('请先停止后台')
    files = (store.credentials, store.config, store.lock, store.status, store.request, store.log,
             store.log.with_name(store.log.name + '.old'))
    for file in files:
        if file.parent.resolve() not in (store.home.resolve(), store.home.resolve() / 'logs'):
            raise ValueError('拒绝清理安装目录之外的文件')
        if file.is_symlink() or (file.exists() and not file.is_file()):
            raise ValueError('拒绝清理异常路径 ' + file.name)
    for file in files:
        try:
            file.unlink()
        except FileNotFoundError:
            pass


def recent(store, count=20):
    try:
        with store.log.open(encoding='utf-8', errors='replace') as f:
            from collections import deque
            return [x.rstrip() for x in deque(f, maxlen=count)]
    except FileNotFoundError:
        return []


def request_check(store):
    if not status(store)['running']:
        raise ValueError('后台未运行')
    store.request.touch(mode=0o600, exist_ok=True)


def execute(store, args):
    cmd = args.command
    if cmd == 'init':
        initialize(store)
    elif cmd == 'update':
        from src.core.manager import offline_package
        package = offline_package(args.offline)
        print(f'已选择 {package.name}，离线更新尚未启用，未安装。', file=sys.stderr)
        return 3
    elif cmd == 'verify':
        describe_install(store)
    elif cmd == 'maintenance':
        return maintenance(store)
    elif cmd == 'devices':
        try:
            names = devices()
            for kind, title in [('wired','有线'), ('wireless','无线')]:
                print('  ' + title + '    ' + (', '.join(names[kind]) or '未检测到'))
        except (OSError, ImportError, AttributeError):
            print('[!] 暂时无法枚举网卡，后台会重新检测')
    elif cmd == 'status':
        print(json.dumps(status(store), ensure_ascii=False, indent=2))
    elif cmd == 'config':
        if args.option is None:
            print(json.dumps(store.settings(effective=True), ensure_ascii=False, indent=2))
        else:
            if args.value is None:
                raise ValueError('需要指定配置值')
            base = store.settings()
            values = dict(base)
            values[args.option] = parse_option(args.option, args.value)
            store.save_settings(values, expected=base)
            print('已保存。环境变量优先于文件配置。')
    elif cmd == 'passwd':
        change_credentials(store)
        print('账号和密码已更新')
    elif cmd == 'check':
        request_check(store)
        print('已请求后台重新检测')
    elif cmd == 'logs':
        for line in recent(store, args.lines):
            print(line)
    elif cmd in ('start', 'stop', 'restart', 'enable', 'disable', 'uninstall'):
        service(store, cmd)
        if cmd == 'uninstall' and args.purge:
            purge(store)
            print('已清除本目录中的配置、凭据、状态和日志')
    elif not args.demo and (not sys.stdin.isatty() or not sys.stdout.isatty() or
                            (os.name != 'nt' and os.getenv('TERM') == 'dumb')):
        print(json.dumps(status(store), ensure_ascii=False, indent=2))
    else:
        from src.tui.menu import menu
        menu(store, demo=args.demo)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='bjtu', description='BJTU 校园网自动登录')
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument('--demo', action='store_true', help='打开不访问本机服务和数据的模拟界面')
    commands = parser.add_subparsers(dest='command')
    for command in ('init', 'status', 'start', 'stop', 'restart', 'enable', 'disable',
                    'passwd', 'check', 'menu', 'devices', 'verify', 'maintenance'):
        commands.add_parser(command)
    commands.add_parser('logs').add_argument('-n', '--lines', type=int, default=20)
    commands.add_parser('uninstall').add_argument('--purge', action='store_true')
    update = commands.add_parser('update', help='离线安装包（预留）')
    update.add_argument('--offline', metavar='FILE', required=True,
                        help='仅检查本地 .zip 或 .tar.gz 文件路径，不执行安装')
    config = commands.add_parser('config')
    config.add_argument('option', nargs='?')
    config.add_argument('value', nargs='?')
    args = parser.parse_args(argv)
    if args.demo and args.command not in (None, 'menu'):
        parser.error('--demo 仅适用于交互界面')
    try:
        return execute(Store(), args) or 0
    except (KeyboardInterrupt, EOFError):
        return 130
    except subprocess.SubprocessError:
        print('服务操作失败', file=sys.stderr)
    except (OSError, ValueError) as exc:
        print('操作失败：' + str(exc), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
