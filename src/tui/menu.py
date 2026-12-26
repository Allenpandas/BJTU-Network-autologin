"""Interactive full-screen manager. No daemon or network activity on import."""
import os
import subprocess
import sys
import time
from src.core.config import VERSION, DEFAULTS
from src.core.manager import ManagementSession, MODES, RISKS, STATES, ERRORS, offline_package
from src.tui.terminal import CLASSIC_CONSOLE, ESC, RESET, fit, safe, terminal, wrap, width as cell_width

BUTTONS = dict(confirm='确认', cancel='取消', ok='确定', open='进入', edit='修改',
               save='保存', back='返回', quit='退出')
BASIC = [('mode', '连接模式'), ('auto_connect_wifi', '自动连接校园 WiFi'),
         ('prefer_wired', '有线恢复后断开 WiFi'), ('probe_interval', '检测间隔'),
         ('advanced', '高级设置')]
ADVANCED = [('wired_iface', '有线网卡'), ('wlan_iface', '无线网卡'),
            ('ssid', '校园 WiFi 名称'), ('wired_prefixes', '有线 IPv4 前缀'),
            ('force_wifi', '从其他 WiFi 切到校园网'), ('allow_logout', '冲突时注销本机无线会话')]
BG, PAPER, INK, ACCENT, SELECT, WARN = 17, 253, 235, 24, 25, 125


# Explicit ANSI colors avoid conhost approximating the 256-color palette.
CONSOLE_COLORS = {BG:34, PAPER:37, INK:30, ACCENT:34, SELECT:34, WARN:31,
                  231:97, 232:30, 247:90, 222:93, 153:96}


CONSOLE_GLYPHS = str.maketrans({'·':'-', '▾':'v', '↑':'^', '↓':'v', '×':'x', '…':'.'})


def paint(value, size, fg=231, bg=BG, bold=False):
    if CLASSIC_CONSOLE.get():
        fg, bg = CONSOLE_COLORS[fg], CONSOLE_COLORS[bg]+10
        return ESC + '%d;%dm' % (fg,bg) + fit(value,size).translate(CONSOLE_GLYPHS) + RESET
    return ESC + ('1;' if bold else '') + '38;5;%d;48;5;%dm' % (fg, bg) + fit(value, size) + RESET


def display(key, value):
    if isinstance(value, bool):
        return '开启' if value else '关闭'
    if key == 'mode':
        return MODES[value]
    if key == 'wired_prefixes':
        return ','.join(value)
    return str(value) or '自动选择'


class Manager(ManagementSession):
    fields = [
        ('profile', '当前账号'), ('running', '启用自动登录'),
        ('startup', '登录时自动启动' if os.name == 'nt' else '开机时自动启动'),
        BASIC[1], BASIC[2], BASIC[0], BASIC[3], BASIC[4], ('services', '服务管理'),
    ]
    hints = {
        'profile': '修改校园网账号和密码',
        'mode': '自动模式优先有线，断开后切换到 WiFi',
        'probe_interval': '外网检测间隔，5 至 3600 秒',
        'advanced': '指定网卡、WiFi 名称和有线网段',
        'services': '检测网络、重启或卸载服务',
        'wired_iface': '留空自动选择，例如 以太网 / eth0',
        'wlan_iface': '留空自动选择，例如 WLAN / wlan0',
        'ssid': '默认 web.wlan.bjtu',
        'wired_prefixes': '多个前缀用英文逗号分隔',
        'check': '立即检测网络，必要时重新登录',
        'restart': '重新启动自动登录后台',
        'offline': '预留入口，仅检查本地安装包路径',
        'uninstall': '移除服务，保留账号、设置和日志',
        'purge': '移除服务，删除账号、设置和日志',
    }
    # Each pair describes the next action for unchecked and checked states.
    switches = {
        'running': ('按空格开启自动登录', '按空格暂停自动登录'),
        'startup': ('下次登录系统时自动启动' if os.name == 'nt' else '下次开机时自动启动', '关闭后需手动启动'),
        'auto_connect_wifi': ('开启后自动连接校园 WiFi', '关闭后只认证已连接的校园 WiFi'),
        'prefer_wired': ('只断开程序自动连接的 WiFi', '关闭后保留 WiFi 连接'),
        'force_wifi': ('开启后优先连接校园 WiFi', '关闭后保留当前 WiFi'),
        'allow_logout': ('开启后注销本机无线会话并重新登录', '关闭后手动处理 IP 冲突'),
    }
    services = [('check', '重新检测'), ('restart', '重启服务'), ('offline', '离线安装包'),
                ('uninstall', '卸载并保留账号和设置'),
                ('purge', '卸载并清除账号、设置和日志')]


    def __init__(self, store, demo=False):
        super().__init__(store, demo)
        self.page = self.home_cursor = 0
        self.mode_cursor = None
        self.buffer, self.edit, self.pending = '', None, None
        self.account = ''
        self.notice, self.until = '', 0
        self.done = False
        self.cursor, self.button = 1, -1

    def tell(self, line):
        self.notice, self.until = line, time.monotonic()+5

    def refresh(self):
        self.refresh_state(editing=bool(self.edit or self.pending or self.mode_cursor is not None))

    def perform(self, action):
        if action.startswith('allow:'):
            self.set_option(action[6:], True)
        elif action == 'quit':
            self.done = True
        else:
            self.tell(self.service_action(action))
            if action in ('purge', 'uninstall'):
                self.done = True

    def save(self):
        self.tell(super().save())

    def confirm(self, action, label):
        self.pending = (action, label)
        self.button = 1

    @property
    def options(self):
        return self.fields if self.page == 0 else ADVANCED

    def buttons(self):
        if self.pending:
            return ['confirm','cancel']
        if self.edit or self.mode_cursor is not None:
            return ['ok','cancel']
        if self.page == 0:
            return ['save','quit']
        return ['edit','save','back'] if self.page == 1 else ['ok','back']

    def edit_option(self):
        if self.config_error:
            raise ValueError('请先修正 config.json 格式')
        key, _ = self.options[self.cursor]
        self.until = 0
        current = self.values[key]
        if isinstance(current, bool):
            if key in RISKS and not current:
                self.confirm('allow:'+key, RISKS[key])
                return
            self.set_option(key, not current)
        elif key == 'mode':
            self.mode_cursor = list(MODES).index(current)
            self.until = 0
        else:
            self.edit, self.buffer = key, (','.join(current) if isinstance(current,list) else str(current))
            self.until = 0

    def input_key(self, key):
        if key == 'esc':
            self.edit, self.buffer, self.account = None, '', ''
        elif key == 'back':
            self.buffer = self.buffer[:-1]
        elif key == 'clear':
            self.buffer = ''
        elif key == 'enter':
            if self.edit == 'account':
                if not self.buffer.strip():
                    raise ValueError('账号不能为空')
                self.account, self.buffer, self.edit = self.buffer.strip(), '', 'password'
                return
            if self.edit == 'offline':
                if not self.demo:
                    offline_package(self.buffer)
                self.tell('离线更新尚未启用，未安装')
            elif self.edit == 'password':
                if not self.buffer:
                    raise ValueError('密码不能为空')
                self.set_account(self.account, self.buffer)
                self.account = ''
                self.tell('账号已修改，按 S 保存')
            else:
                self.set_option(self.edit, self.buffer)
                self.until = 0
            self.edit, self.buffer = None, ''
        elif len(key) == 1 and key.isprintable() and len(self.buffer) < 512:
            self.buffer += key

    def modal_key(self, key):
        if key == 'interrupt':
            self.done = True
            return
        if key in ('tab', 'backtab', 'left', 'right'):
            step = -1 if key in ('backtab','left') else 1
            self.button = (self.button+step) % len(self.buttons())
            return
        if self.pending:
            if key.lower() in ('y','n','esc','enter',' '):
                action, _ = self.pending
                yes = key.lower() == 'y' or (key in ('enter',' ') and self.button == 0)
                self.pending, self.button = None, 0
                if yes:
                    self.perform(action)
            return
        if self.edit or self.mode_cursor is not None:
            if (key == 'enter' or (key == ' ' and self.mode_cursor is not None)) and self.button == 1:
                key = 'esc'
            if self.edit:
                self.input_key(key)
            elif key == 'esc':
                self.mode_cursor = None
            elif key in ('up','down'):
                self.mode_cursor = (self.mode_cursor + (1 if key=='down' else -1)) % len(MODES)
            elif key in ('enter',' '):
                self.set_option('mode', list(MODES)[self.mode_cursor])
                self.mode_cursor = None
            self.button = 0
            return

    def key(self, key):
        try:
            self.handle(key)
        finally:
            if self.done:
                self.discard()
                self.buffer = self.account = ''
            if self.page == 0 and not (self.pending or self.edit or self.mode_cursor is not None):
                if key not in ('tab','backtab','left','right'):
                    self.button = -1

    def handle(self, key):
        if self.pending or self.edit or self.mode_cursor is not None or key == 'interrupt':
            return self.modal_key(key)
        key = key.lower()
        self.until = 0
        if key == 's':
            return self.save()
        if key == 'q' or (key == 'esc' and not self.page):
            if self.dirty:
                self.confirm('quit', '放弃未保存的更改并退出？')
            else:
                self.done = True
            return
        if key == 'esc' or (key == 'a' and self.page == 1):
            self.page, self.cursor = 0, self.home_cursor
            return
        if self.page == 1 and key == 'd' and not self.config_error:
            field = self.options[self.cursor][0]
            self.set_option(field, DEFAULTS[field])
            self.button = 0
            return
        if key in ('tab','backtab','left','right'):
            step = -1 if key in ('backtab','left') else 1
            self.button = (self.button+step+1)%3-1 if not self.page else (self.button+step)%len(self.buttons())
            return
        items = self.services if self.page == 3 else self.options
        if key in ('up','down','home','end','pgup','pgdn'):
            self.button = 0
            self.cursor = (self.cursor + (-1 if key == 'up' else 1)) % len(items)
            if key in ('home','pgup','end','pgdn'):
                self.cursor = 0 if key in ('home','pgup') else len(items)-1
            return
        if key not in ('enter',' '):
            return
        action, label = items[self.cursor]
        if self.page == 1:
            if self.button == 2:
                return self.handle('esc')
            if self.button == 1:
                self.button = 0
                return self.save()
            return self.edit_option()
        if self.page == 3:
            if self.button == 1:
                return self.handle('esc')
            if action == 'offline':
                self.edit, self.buffer = 'offline', ''
            elif self.dirty:
                self.tell('请先按 S 保存设置')
            elif action in ('uninstall','purge'):
                if self.demo:
                    self.confirm('quit', '模拟卸载并退出预览？')
                else:
                    self.confirm(action, label+'？' + ('清除后无法恢复。' if action == 'purge' else ''))
            elif not self.data['running']:
                self.tell('请先启用自动登录')
            elif action == 'restart' and not self.demo:
                self.confirm(action, '重启后台服务？')
            else:
                self.perform(action)
        elif self.button >= 0:
            self.handle('s' if self.button == 0 else 'q')
        elif action in ('advanced','services'):
            self.home_cursor, self.cursor, self.button = self.cursor, 0, 0
            self.page = 1 if action == 'advanced' else 3
        elif action == 'profile':
            self.edit, self.button = 'account', 0
        elif action == 'startup' and self.extra[action] is None:
            self.next_query = 0
            self.tell('正在重新查询自启动状态')
        elif action in self.extra:
            self.set_option(action, not self.extra[action])
        else:
            self.edit_option()
            self.button = 0

    def hint(self):
        if self.page == 0 and self.button >= 0:
            if self.button == 0:
                return '保存所有更改' if self.dirty else '暂无更改'
            return '退出前确认是否放弃更改' if self.dirty else '退出管理器'
        if self.page and self.buttons()[self.button] == 'back':
            return '返回首页'
        if self.page == 3:
            action = self.services[self.cursor][0]
            if action == 'offline':
                return self.hints[action]
            if self.dirty:
                return '请先按 S 保存更改'
            if action not in ('uninstall','purge') and not self.saved['running']:
                return '请先在首页启用自动登录'
            return self.hints[action]
        if self.page and self.button == 1:
            return '保存所有更改' if self.dirty else '暂无更改'
        key = self.options[self.cursor][0]
        if key == 'prefer_wired' and self.values['mode'] != 'auto':
            return '请先将连接模式改为自动'
        if key == 'auto_connect_wifi' and self.values['mode'] == 'wired':
            return '仅有线模式下，此项不生效'
        current, saved = (self.extra, self.saved) if key in self.extra else (self.values, self.base)
        if key == 'profile' and self.account_changed:
            return '按 S 保存账号和密码'
        if key in current and current[key] != saved[key]:
            if key in self.switches:
                return 'S 保存，空格撤销'
            return 'S 保存，Enter 继续修改'
        if key == 'startup' and current[key] is None:
            return '自启动状态未知，按 Enter 重新查询'
        if not self.demo and key in DEFAULTS and 'BJTU_'+key.upper() in os.environ:
            return '环境变量优先于此设置'
        if key in self.switches:
            return self.switches[key][current[key]]
        return self.hints[key]

    def form(self, add, inner, available):
        data = self.data
        network = {'wired':'有线校园网','wireless':'无线校园网'}.get(data.get('network'))
        info = ERRORS.get(data.get('last_error')) or ' · '.join(filter(None, (
            network, STATES.get(data.get('state'),'未知'), data.get('interface'))))
        add('当前网络    '+info, WARN if data.get('last_error') else ACCENT)
        grouped = available >= len(self.fields)+3
        room = available-1
        first = max(0, min(self.cursor-room//2, len(self.fields)-room))
        values = dict(self.values, **self.extra)
        for i in range(first, min(len(self.fields),first+room)):
            key, label = self.fields[i]
            if grouped and i in (1,7):
                add(('基本设置' if i == 1 else '其他设置')+' '+'─'*(inner-14), ACCENT)
            value = values.get(key)
            if key == 'startup' and value is None:
                line = '[?] '+label
            elif isinstance(value, bool):
                line = ('[*] ' if value else '[ ] ')+label
            else:
                if key == 'profile':
                    label += '    '+value
                    right = '< 修改 >'
                elif key == 'mode':
                    right = '< '+MODES[value]+' ▾ >'
                elif key == 'probe_interval':
                    right = '< %d 秒 >' % value
                else:
                    right = '>'
                line = fit(label, inner-5-sum(map(cell_width,right)))+right
            add(line, INK, self.button < 0 and self.cursor == i)
        return self.hint(), '↑↓ 选择  Enter 操作  空格 开关  Tab 按钮  S 保存  Esc 退出'


    def render(self, width, height):
        w = width-1
        if w < 44 or height < 15:
            return [paint('请放大窗口至 45 × 15 以上，Q 退出', max(1,w), 231, BG)]
        data = self.data
        modal = self.pending or self.edit or self.mode_cursor is not None
        title = '高级设置'
        if self.page == 1 and self.dirty:
            count = sum(self.values[k] != self.base[k] for k in DEFAULTS)
            count += sum(self.extra[k] != self.saved[k] for k in ('running','startup'))
            count += int(self.account_changed)
            title += '  ·  %d 项未保存' % count
        box = min(w-2, 66)
        inner = box-4
        available = min(height-9, 13)
        lines = []
        tip = '↑↓ 选择   Enter 确定   Tab 切换按钮   Esc 返回'
        msg = ''
        def add(label='', fg=INK, active=False):
            lines.append(paint((' > ' if active else '   ')+label, inner,
                               231 if active else fg, SELECT if active else PAPER))
        def paragraph(value):
            for part in wrap(value, inner-4):
                add(part)
        def choices(items, selected):
            room = max(1, available-len(lines))
            first = max(0, selected-room+1)
            for idx in range(first, min(len(items),first+room)):
                add(items[idx], INK, idx==selected)

        if self.pending:
            tip = 'Tab 切换按钮   Enter 确定   Esc 取消'
            title = '确认操作'
            add()
            paragraph(self.pending[1])
            add('Y 确认，N 或 Esc 取消', ACCENT)
            add()
        elif self.mode_cursor is not None:
            title = '选择连接模式'
            choices([('(*) ' if key==self.values['mode'] else '( ) ')+value
                     for key,value in MODES.items()],self.mode_cursor)
            msg = ('优先使用有线网，断开后切换到 WiFi',
                       '只通过有线网登录', '只通过校园 WiFi 登录')[self.mode_cursor]
        elif self.edit:
            title = dict(BASIC + ADVANCED, account='新账号', password='新密码', offline='离线安装包')[self.edit]
            label = {'offline':'输入 .zip 或 .tar.gz 路径（预留）',
                     'account':'输入学号或工号', 'password':'输入校园网密码',
                     'wired_prefixes':'例如 172.,10.20.  多项用英文逗号分隔',
                     'ssid':'校园 WiFi 名称，最多 32 字节', 'probe_interval':'请输入 5 至 3600 之间的整数'}
            if self.demo:
                label.update(account='输入测试账号', password='输入测试密码')
            paragraph(label.get(self.edit, '输入网卡名称，留空自动选择'))
            add()
            content = '*'*len(self.buffer) if self.edit in ('account','password') else self.buffer
            add(fit(content,inner-6,tail=True).rstrip()+'_',active=True)
            if self.edit in DEFAULTS:
                add('默认值  '+display(self.edit,DEFAULTS[self.edit]),ACCENT)
            else:
                add()
            tip = 'Enter 确定   Ctrl+U 清空   Esc 取消'
        elif self.page == 0:
            title = '校园网自动登录' + (' · 未保存' if self.dirty else '')
            msg, tip = self.form(add, inner, available)
        elif self.page == 3:
            title = '服务管理'
            choices([name for _,name in self.services], self.cursor)
            msg = self.hint()
        elif self.page == 1:
            selected = self.options[self.cursor][0]
            grouped = available >= len(self.options)+2
            for idx,(key,label) in enumerate(self.options):
                if grouped and idx in (0,4):
                    heading = '网卡与校园网' if idx == 0 else '连接策略'
                    rule = '─' * (inner-6-sum(map(cell_width,heading)))
                    add(heading+' '+rule, WARN if idx == 4 else ACCENT)
                val = self.values[key]
                changed = val != self.base[key]
                override = not self.demo and 'BJTU_'+key.upper() in os.environ
                suffix = (' [环境]' if override else '') + (' +' if changed else '')
                room = inner-3-sum(map(cell_width,suffix))
                if isinstance(val, bool):
                    line = ('[*] ' if val else '[ ] ')+label
                else:
                    value = display(key,val)+(' 秒' if key == 'probe_interval' else '')
                    col = min(24, max(15, room//2))
                    if sum(map(cell_width, value)) > room-col:
                        value = fit(value,room-col-3).rstrip()+'...'
                    line = fit(label,col)+value
                line = fit(line,room)+suffix
                add(line, WARN if key in RISKS and self.values[key] else INK, idx == self.cursor)
            msg = self.hint()
            if selected in ('force_wifi','allow_logout','wlan_iface','ssid') and self.values['mode']=='wired':
                msg = '仅有线模式下不使用无线设置。'
            elif selected in ('wired_iface','wired_prefixes') and self.values['mode']=='wireless':
                msg = '仅无线模式下不使用有线设置。'
            if self.button != 0:
                msg = self.hint()
            if not self.demo and 'BJTU_'+selected.upper() in os.environ:
                msg = '环境变量优先于此设置'
            tip = '↑↓ 选择  Enter 修改  D 单项默认  S 保存  Esc 返回'
        if not modal and self.page == 0 and w < 68:
            tip = '↑↓选项 Enter操作 Tab按钮 S保存 Esc退出'
        if self.config_error and not modal:
            msg = '配置读取失败，请检查 config.json'
        if not self.pending and time.monotonic()<self.until:
            msg = self.notice
        left = (w-box-2)//2
        empty = paint('',w,INK,BG)
        heading = '模拟预览' if self.demo else ('后台运行中' if data['running'] else '后台已停')
        rows = [paint(' BJTU   v'+VERSION, w-12, 231, BG, True)+paint(' '+heading,12,INK,222 if self.demo else 153)]
        def panel(body, shadow=True):
            right = paint('',2,232,232) if shadow else paint('',2,INK,BG)
            rows.append(paint('',left,INK,BG)+body+right+paint('',w-left-box-2,INK,BG))
        def side(body):
            panel(paint('│ ',2,ACCENT,PAPER)+body+paint(' │',2,ACCENT,PAPER))
        top = '╭─ '+title+' '
        room = height-4
        padding = min(2,max(0,(room-len(lines)-5)//2))
        used = len(lines)+5+padding*2
        rows.extend([empty]*max(0,(room-used)//2))
        panel(paint(top+'─'*(box-1-sum(map(cell_width,top)))+'╮',box,ACCENT,PAPER,True), shadow=False)
        blank = paint('',inner,INK,PAPER)
        for _ in range(padding):
            side(blank)
        for body in lines:
            side(body)
        for _ in range(padding):
            side(blank)
        side(paint(' '+msg,inner,WARN if self.pending or self.config_error else ACCENT,PAPER))
        side(paint('─'*inner,inner,247,PAPER))
        labels = self.buttons()
        margin = (inner-12*len(labels))//2
        buttons = paint('',margin,INK,PAPER)
        for i,name in enumerate(labels):
            buttons += paint('  ',2,INK,PAPER)
            buttons += paint('< '+BUTTONS[name]+' >',8,231 if i==self.button else INK,
                             125 if i==self.button else PAPER, i==self.button)
            buttons += paint('',2,INK,PAPER)
        side(buttons+paint('',inner-margin-12*len(labels),INK,PAPER))
        panel(paint('╰'+'─'*(box-2)+'╯',box,ACCENT,PAPER))
        panel(paint('',2,INK,BG)+paint('',box-2,232,232))
        rows.extend([empty]*max(0,height-2-len(rows)))
        if self.page == 1 and not modal:
            if w < 62:
                tip = 'Enter 修改  D 默认  S 保存  Esc 返回'
            tip = tip.replace('Esc 返回', 'Esc 上级')
        elif w < 56 and not self.pending and (self.page or modal):
            tip = '↑↓ 选择   Enter 确定   Esc 返回' if not self.edit else 'Enter 确定   Ctrl+U 清空   Esc 取消'
        if self.page and not modal and sum(map(cell_width,tip))+10 <= w:
            tip += '   Q 退出'
        if CLASSIC_CONSOLE.get():
            tip = tip.replace('↑↓', '上下')
        rows.append(paint(' '+tip,w,153,BG))
        return rows


def menu(store, demo=False):
    app = Manager(store, demo)
    with terminal() as read:
        previous, size = [], None
        due = repair = settle = 0
        while not app.done:
            now = time.monotonic()
            if now >= due:
                app.refresh()
                due = now+1
            app.poll_startup()
            try:
                new = os.get_terminal_size(sys.stdout.fileno())
            except OSError:
                new = size or os.terminal_size((80,24))
            if min(new) <= 0:
                previous = []
                time.sleep(.05)
                continue
            resized = size != new
            if resized:
                size, settle = new, now+.2
            # A drag can end at the old dimensions between polls. The console
            # may still have reflowed its buffer, invalidating the row cache.
            full = resized or not previous or (settle and now >= settle)
            if full or (os.name == 'nt' and now >= repair):
                previous = []
                repair = now+1
                if not resized:
                    settle = 0
            rows = app.render(*size)
            output = []
            clear_bg = ESC+('44m' if CLASSIC_CONSOLE.get() else '48;5;%dm' % BG)
            if not previous:
                output.append(ESC+'?25l'+ESC+'H')
            for index, row in enumerate(rows):
                if index >= len(previous) or row != previous[index]:
                    output.append(ESC+'%d;1H' % (index+1)+row+clear_bg+ESC+'K'+RESET)
            if not previous and len(rows) < size.lines:
                output.append(ESC+'%d;1H' % (len(rows)+1)+clear_bg+ESC+'J'+RESET)
            if output:
                sys.stdout.write(''.join(output))
                sys.stdout.flush()
            previous = rows
            key = read(.08 if settle else .2)
            if not key:
                continue
            if size.columns < 45 or size.lines < 15:
                if key in ('q', 'Q', 'interrupt'):
                    break
                continue
            confirming = app.pending and (key.lower() == 'y' or (key in ('enter',' ') and app.button == 0))
            saving = not (app.pending or app.edit or app.mode_cursor is not None) and app.dirty and (
                key.lower() == 's' or (key in ('enter',' ') and app.button >= 0 and app.buttons()[app.button] == 'save'))
            if confirming or saving:
                sys.stdout.write(ESC+'%d;1H' % (len(rows)-1)+paint('  正在处理…', min(114, size.columns-1), 231))
                sys.stdout.flush()
            try:
                app.key(key)
            except subprocess.SubprocessError:
                app.tell('服务操作失败，请检查安装和权限')
            except (ValueError, OSError) as exc:
                app.tell('操作失败  '+safe(exc))
            if confirming or saving:
                previous = []
