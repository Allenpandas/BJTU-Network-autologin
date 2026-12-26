from PySide6.QtWidgets import QWidget, QComboBox, QLineEdit, QSpinBox
from src.core.manager import MODES
from .widgets import Banner, Card, button, label, layout


def page():
    pane = QWidget()
    box = layout(pane, gap=16)
    return pane, box


def overview(ui):
    pane, box = page()
    ui.banner = Banner(lambda: ui.action('check'))
    box.addWidget(ui.banner)
    box.addWidget(label('常用设置', 'subtitle'))
    card = Card(box)
    ui.toggle(card, 'running', '自动登录', '掉线后自动重新登录')
    ui.toggle(card, 'startup', '登录时启动', '登录 Windows 时启动后台')
    ui.profile = button('', ui.account)
    card.row('校园网账号', '学号或工号', ui.profile)
    box.addStretch()
    return pane


def connection(ui):
    pane, box = page()
    card = Card(box)
    mode = QComboBox()
    mode.addItems(MODES.values())
    mode.setMinimumWidth(140)
    ui.bind('mode', mode)
    card.row('连接模式', '自动模式优先使用有线网', mode)
    ui.toggle(card, 'auto_connect_wifi', '自动连接校园 WiFi', '关闭后只认证已连接的校园 WiFi')
    ui.toggle(card, 'prefer_wired', '有线恢复后断开 WiFi', '只断开程序自动连接的 WiFi')
    seconds = QSpinBox()
    seconds.setRange(5, 3600)
    seconds.setSuffix(' 秒')
    seconds.setMinimumWidth(140)
    ui.bind('probe_interval', seconds)
    card.row('外网检测间隔', '5 至 3600 秒', seconds)
    box.addStretch()
    return pane


def advanced(ui):
    pane, box = page()
    card = Card(box)
    for key, title, hint in [
        ('wired_iface', '有线网卡', '自动选择'),
        ('wlan_iface', '无线网卡', '自动选择'),
        ('ssid', '校园 WiFi 名称', 'web.wlan.bjtu'),
        ('wired_prefixes', '有线 IPv4 前缀', '172.,10.20.')]:
        field = QLineEdit()
        field.setPlaceholderText(hint)
        field.setFixedWidth(213)
        ui.bind(key, field)
        card.row(title, '多个前缀用英文逗号分隔' if key == 'wired_prefixes' else '', field)
    card = Card(box)
    ui.toggle(card, 'force_wifi', '从其他 WiFi 切换到校园网', '')
    ui.toggle(card, 'allow_logout', 'IP 冲突时注销本机无线会话', '')
    box.addStretch()
    return pane


def service(ui):
    pane, box = page()
    card = Card(box)
    ui.state = label('', 'badge')
    card.row('后台状态', '', ui.state)
    card.row('重启服务', '重新加载当前设置', button('重启', lambda: ui.action('restart')))
    card.row('运行日志', '最近 100 条记录', button('查看', ui.logs))
    card.row('离线安装包', '预留入口，仅检查文件路径', button('选择文件', ui.pick_package))
    box.addWidget(label('卸载程序' if ui.installed else '移除服务', 'subtitle'))
    card = Card(box)
    card.row('保留数据', '保留账号、设置和日志', button('模拟卸载' if ui.demo else ('卸载' if ui.installed else '移除服务'), lambda: ui.action('uninstall')))
    card.row('清除数据', '删除账号、设置和日志', button('模拟清除' if ui.demo else '彻底清除', lambda: ui.action('purge'), 'danger'))
    box.addStretch()
    return pane