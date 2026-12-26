import sys
from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtGui import QIcon, QPixmap, QPainter, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QWidget, QFrame, QStackedWidget, QButtonGroup,
                               QLineEdit, QSpinBox, QComboBox, QMessageBox, QDialog, QPlainTextEdit, QApplication, QFileDialog)
from src.core.manager import MODES, RISKS, offline_package
from src.core.config import VERSION
from . import pages
from .controller import Controller, Operation
from .widgets import Switch, layout, button, label


def glyph(char):
    pix = QPixmap(48, 48)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    font = QFont('Segoe MDL2 Assets')
    font.setPixelSize(38)
    p.setFont(font)
    p.setPen('#2765cd')
    p.drawText(pix.rect(), Qt.AlignCenter, char)
    p.end()
    return QIcon(pix)


class Window(QWidget):
    def __init__(self, store=None):
        super().__init__()
        self.model = Controller(store)
        self.demo = self.model.session.demo
        self.installed = not self.demo and getattr(sys, 'frozen', False)
        self.job = self.tray = None
        self.exiting = False
        self.fields = {}
        self.loading = True
        self.setObjectName('root')
        self.setWindowTitle('BJTU 校园网自动登录' + (' · 交互预览' if self.demo else ''))
        self.setWindowIcon(glyph('\ue701'))
        self.resize(878, 638)
        root = layout(self, True, gap=0)
        rail = QFrame()
        rail.setObjectName('rail')
        rail.setFixedWidth(198)
        root.addWidget(rail)
        side = layout(rail, margins=(16, 31, 16, 22), gap=7)
        brand = layout(horizontal=True, margins=(12, 0, 0, 0))
        logo = label('')
        logo.setPixmap(self.windowIcon().pixmap(30, 30))
        brand.addWidget(logo)
        brand.addWidget(label('校园网助手', 'brand'), 1)
        side.addLayout(brand)
        side.addSpacing(28)
        content = layout(margins=(30, 25, 30, 18), gap=18)
        root.addLayout(content, 1)
        head = layout(horizontal=True)
        self.title = label('', 'title')
        head.addWidget(self.title, 1)
        self.badge = label('', 'badge')
        head.addWidget(self.badge)
        content.addLayout(head)
        self.stack = QStackedWidget()
        content.addWidget(self.stack, 1)
        self.nav = QButtonGroup(self)
        for index, (name, icon, create) in enumerate([
                ('概览', '\ue80f', pages.overview), ('连接设置', '\ue968', pages.connection),
                ('高级设置', '\ue9e9', pages.advanced), ('服务管理', '\ue713', pages.service)]):
            item = button('  ' + name, lambda i=index: self.navigate(i), 'nav')
            item.setIcon(glyph(icon))
            item.setIconSize(QSize(21, 21))
            item.setCheckable(True)
            self.nav.addButton(item, index)
            side.addWidget(item)
            self.stack.addWidget(create(self))
        side.addStretch()
        side.addWidget(label('   BJTU   /   v' + VERSION, 'muted'))
        foot = layout(horizontal=True)
        self.note = label('', 'muted')
        foot.addWidget(self.note, 1)
        self.undo = button('撤销', self.load)
        self.apply = button('保存更改', self.save, 'primary')
        foot.addWidget(self.undo)
        foot.addWidget(self.apply)
        content.addLayout(foot)
        QShortcut(QKeySequence.Save, self, activated=self.apply.click)
        self.navigate(0)
        self.load()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        if not self.demo:
            self.poll()
            self.timer.start(1500)

    def navigate(self, i):
        self.nav.button(i).setChecked(True)
        self.title.setText(self.nav.button(i).text().strip())
        self.stack.setCurrentIndex(i)

    def toggle(self, card, key, title, hint):
        w = Switch(title)
        self.bind(key, w)
        card.row(title, hint, w)

    def bind(self, key, w):
        self.fields[key] = w
        if isinstance(w, Switch):
            w.toggled.connect(lambda on: self.toggled(key, on))
        elif isinstance(w, QLineEdit):
            w.textChanged.connect(self.sync)
        elif isinstance(w, QSpinBox):
            w.valueChanged.connect(self.sync)
        else:
            w.currentIndexChanged.connect(self.sync)

    def toggled(self, key, on):
        if not self.loading and on and key in RISKS and not self.confirm(RISKS[key]):
            self.fields[key].setChecked(False)
        self.sync()

    def load(self, message=''):
        self.loading = True
        self.model.session.discard()
        self.model.session.refresh_state()
        values = self.model.values
        for key, w in self.fields.items():
            value = values[key]
            if isinstance(w, Switch):
                w.setEnabled(value is not None)
                w.setChecked(bool(value))
            elif isinstance(w, QComboBox):
                w.setCurrentIndex(list(MODES).index(value))
            elif isinstance(w, QSpinBox):
                w.setValue(value)
            else:
                w.setText(', '.join(value) if isinstance(value, list) else value)
        self.loading = False
        self.sync()
        self.note.setText(message)

    def draft(self):
        values = self.model.values
        for key, w in self.fields.items():
            if isinstance(w, Switch):
                value = w.isChecked() if values[key] is not None else None
            elif isinstance(w, QComboBox):
                value = list(MODES)[w.currentIndex()]
            elif isinstance(w, QSpinBox):
                value = w.value()
            elif key == 'wired_prefixes':
                value = [x.strip() for x in w.text().split(',')]
            else:
                value = w.text().strip()
            values[key] = value
        return values

    def sync(self):
        if self.loading or self.job:
            return
        draft = self.draft()
        dirty = self.model.changed(draft)
        self.undo.setEnabled(dirty)
        self.apply.setEnabled(dirty)
        self.note.setText('有未保存的更改' if dirty else '')
        self.refresh_status(draft)

    def refresh_status(self, draft):
        if self.tray:
            self.tray.update_status()
        self.profile.setText(draft['profile'] + '   修改')
        title, info = self.model.status()
        self.banner.title.setText(title)
        self.banner.info.setText(info)
        running = self.model.session.data['running']
        self.state.setText('运行中' if running else '已停止')
        self.badge.setText('交互预览' if self.demo else ('后台运行中' if running else '后台已停止'))
        self.banner.check.setEnabled(running)
        self.fields['prefer_wired'].setEnabled(draft['mode'] == 'auto')
        self.fields['auto_connect_wifi'].setEnabled(draft['mode'] != 'wired')

    def account(self):
        dlg = QDialog(self)
        dlg.setWindowTitle('修改校园网账号')
        box = layout(dlg, margins=(24, 22, 24, 22))
        user, password = QLineEdit(), QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        for name, w in [('测试账号' if self.demo else '学号或工号', user),
                        ('测试密码' if self.demo else '密码', password)]:
            w.setMinimumWidth(300)
            box.addWidget(label(name))
            box.addWidget(w)

        def submit():
            try:
                self.model.session.set_account(user.text(), password.text())
            except ValueError as exc:
                QMessageBox.warning(dlg, '检查账号', str(exc))
                return
            dlg.accept()
            self.sync()

        box.addWidget(button('确定', submit, 'primary'))
        dlg.exec()
        password.clear()
        dlg.deleteLater()

    def confirm(self, message):
        box = QMessageBox(QMessageBox.Question, '确认操作', message, parent=self)
        yes = box.addButton('确认', QMessageBox.AcceptRole)
        cancel = box.addButton('取消', QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() == yes

    def poll(self):
        if self.job or QApplication.activeModalWidget():
            return
        s = self.model.session
        before, draft = self.model.values, self.draft()
        editing = self.model.changed(draft)
        s.poll_startup()
        s.refresh_state(editing=editing)
        after = self.model.values
        if not editing and after != before:
            self.load()
            return
        self.loading = True
        for k in ('running', 'startup'):
            if before[k] != after[k] and draft[k] == before[k]:
                self.fields[k].setChecked(bool(after[k]))
                self.fields[k].setEnabled(after[k] is not None)
        self.loading = False
        self.fields['startup'].setToolTip('自启动状态未知' if after['startup'] is None else '')
        if before != after:
            self.sync()
        else:
            self.refresh_status(draft)

    def execute(self, name, task):
        if self.job:
            return
        self.job = Operation(self, task)
        self.operation = name
        self.stack.setEnabled(False)
        self.apply.setEnabled(False)
        self.undo.setEnabled(False)
        self.note.setText('正在处理…')
        if self.tray:
            self.tray.update_status()
        self.job.finished.connect(self.finish)
        self.job.start()

    def finish(self):
        job, self.job = self.job, None
        job.deleteLater()
        self.stack.setEnabled(True)
        if job.error:
            self.sync()
            self.restore()
            QMessageBox.warning(self, '操作失败', job.error)
        elif not self.demo and self.operation in ('uninstall', 'purge'):
            self.quit_manager()
        else:
            self.load(job.result)

    def save(self):
        draft = self.draft()
        self.execute('save', lambda: self.model.save(draft))

    def action(self, name):
        if self.job:
            return
        if self.model.changed(self.draft()):
            self.note.setText('请先保存或撤销更改')
            return
        prompt = {'purge': '移除服务并删除账号、设置和日志？清除后无法恢复。',
                  'uninstall': '移除服务并保留账号、设置和日志？',
                  'restart': '重启自动登录后台？'}.get(name)
        if self.installed and name in ('uninstall', 'purge'):
            prompt = ('卸载程序并清除账号、设置和日志？清除后无法恢复。' if name == 'purge'
                      else '卸载程序并保留账号、设置和日志？')
        if prompt and not self.confirm(('模拟操作 · ' if self.demo else '') + prompt):
            return
        if name in ('uninstall', 'purge') and self.installed:
            from .deployment import uninstall
            self.execute(name, lambda: uninstall(self.model.session.store, name == 'purge'))
        else:
            self.execute(name, lambda: self.model.session.service_action(name))

    def pick_package(self):
        if self.demo:
            self.note.setText('预览模式，未安装')
            return
        types = '独立版 (*.exe)' if self.installed else '脚本版 (*.zip *.tar.gz)'
        path, _ = QFileDialog.getOpenFileName(self, '选择离线安装包', '', types)
        if not path:
            return
        try:
            offline_package(path, standalone=self.installed)
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        self.note.setText('已选择文件，离线更新尚未启用，未安装')

    def logs(self):
        if self.demo:
            text = '预览模式'
        else:
            from src.bjtu import recent
            try:
                text = '\n'.join(recent(self.model.session.store, 100)) or '暂无日志'
            except OSError:
                text = '无法读取日志'
        dlg = QDialog(self)
        dlg.setWindowTitle('运行日志')
        dlg.resize(680, 420)
        view = QPlainTextEdit(dlg)
        view.setReadOnly(True)
        view.setPlainText(text)
        view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
        layout(dlg).addWidget(view)
        dlg.exec()
        dlg.deleteLater()

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def toggle_running(self):
        if self.job or QApplication.activeModalWidget() or self.model.changed(self.draft()):
            return
        if self.model.session.extra['profile'] == '未设置' and not self.model.session.data['running']:
            self.restore()
            self.account()
            return
        self.fields['running'].toggle()
        self.save()

    def quit_manager(self):
        if not self.job and not QApplication.activeModalWidget():
            self.exiting = True
            self.close()

    def closeEvent(self, event):
        if self.tray and not self.exiting:
            self.hide()
            event.ignore()
            return
        if self.job:
            event.ignore()
            return
        if self.model.changed(self.draft()):
            self.restore()
            if not self.confirm('放弃未保存的更改并退出？'):
                self.exiting = False
                event.ignore()
                return
        self.timer.stop()
        self.model.session.discard()
        if self.tray:
            self.tray.hide()
            QApplication.quit()
        event.accept()
