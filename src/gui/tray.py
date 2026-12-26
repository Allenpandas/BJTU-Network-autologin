from PySide6.QtWidgets import QSystemTrayIcon, QMenu
from src.core.manager import ERRORS, STATES


def describe(data, config_error=False):
    state = data.get('state', 'unknown')
    error = data.get('last_error')
    network = {'wireless': '无线校园网', 'wired': '有线校园网'}.get(data.get('network'))
    text = STATES.get(state, '状态未知')
    alert = ''
    if config_error or state == 'invalid_config':
        text = alert = '请检查设置和账号'
    elif not data['running']:
        return 'off', '自动登录已停止', ''
    elif error in ERRORS:
        text = ERRORS[error]
        if error in ('credentials', 'account'):
            alert = text
    elif network:
        text = network + ' · ' + text
    color = 'error' if alert or state == 'rejected' else 'online' if state == 'online' else 'waiting'
    return color, text, alert


class Tray(QSystemTrayIcon):
    def __init__(self, window):
        super().__init__(window.windowIcon(), window)
        self.window = window
        self.menu = QMenu(window)
        self.menu.addAction('打开管理器', window.restore)
        self.check = self.menu.addAction('重新检测', lambda: window.action('check'))
        self.toggle = self.menu.addAction('启用自动登录', window.toggle_running)
        self.menu.addSeparator()
        self.exit_action = self.menu.addAction('退出管理器', window.quit_manager)
        self.setContextMenu(self.menu)
        self.activated.connect(self.activate)
        self.alert = ''
        self.show()
        self.update_status()

    def activate(self, reason):
        if reason in (self.ActivationReason.Trigger, self.ActivationReason.DoubleClick):
            self.window.restore()

    def update_status(self):
        w = self.window
        self.exit_action.setEnabled(not w.job)
        if w.job:
            self.toggle.setEnabled(False)
            self.check.setEnabled(False)
            return
        session = w.model.session
        _, text, alert = describe(session.data, session.config_error)
        self.setToolTip('BJTU · ' + text)
        running = session.data['running']
        clean = not w.model.changed(w.draft())
        self.toggle.setText('暂停自动登录' if running else '启用自动登录')
        self.toggle.setEnabled(clean)
        self.check.setEnabled(clean and running)
        if alert and alert != self.alert and self.isVisible() and not w.isVisible():
            self.showMessage('校园网自动登录', alert)
        self.alert = alert