"""Interactive setup for the self-contained Windows edition."""
import os
from pathlib import Path
import re
import sys

from PySide6.QtCore import QLockFile, QStandardPaths
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QLineEdit,
                               QMessageBox, QCheckBox)
from src.core.config import VERSION, pair
from . import deployment as dep
from .controller import Operation
from .widgets import STYLE, layout, label, button, Card


def version(text):
    match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-(dev|beta|rc)(?:\.(\d+))?)?', text)
    if not match:
        raise ValueError('无法识别版本号')
    return (*map(int, match.groups()[:3]), ('dev', 'beta', 'rc', None).index(match[4]), int(match[5] or 0))


class Setup(QDialog):
    def __init__(self, source, info=None, demo=False):
        super().__init__()
        self.source, self.info, self.demo = source, info, demo
        self.job = self.old = None
        self.setWindowTitle('BJTU 校园网自动登录')
        self.setObjectName('root')
        self.setMinimumWidth(560)
        box = layout(self, margins=(26, 24, 26, 24), gap=16)
        title = '安装'
        if info:
            title = '更新' if version(VERSION) > version(info['DisplayVersion']) else '修复'
        head = layout(horizontal=True)
        head.addWidget(label(title + '校园网自动登录', 'title'), 1)
        head.addWidget(label('安装预览' if demo else 'v' + VERSION, 'badge'))
        box.addLayout(head)
        self.path = QLineEdit(info['InstallLocation'] if info else str(
            Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'BJTU-Autologin'))
        self.path.setReadOnly(bool(info))
        box.addWidget(label('安装目录', 'subtitle'))
        select = layout(horizontal=True)
        select.addWidget(self.path, 1)
        if not info:
            select.addWidget(button('浏览…', self.pick))
        box.addLayout(select)
        if not info:
            card = Card(box)
            self.user, self.password = QLineEdit(), QLineEdit()
            self.user.setPlaceholderText('学号或工号')
            self.password.setEchoMode(QLineEdit.Password)
            for w in (self.user, self.password):
                w.setMinimumWidth(285)
            card.row('校园网账号', '', self.user)
            card.row('密码', '', self.password)
            self.boot = QCheckBox('登录 Windows 时启动')
            self.boot.setChecked(True)
            box.addWidget(self.boot)
            self.migrate = QCheckBox('迁移脚本版设置并停用原计划任务')
            self.migrate.hide()
            box.addWidget(self.migrate)
        self.note = label('保留账号、配置和日志' if info else '程序、配置和日志保存在安装目录', 'muted')
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        self.go = button(title, self.submit, 'primary')
        actions = layout(horizontal=True)
        actions.addStretch()
        actions.addWidget(button('取消', self.reject))
        actions.addWidget(self.go)
        box.addLayout(actions)
        if not info and not demo:
            self.go.setEnabled(False)
            self.run(dep.script_task, '正在检查已有安装…', self.detected)

    def pick(self):
        folder = QFileDialog.getExistingDirectory(self, '选择安装目录', self.path.text())
        if folder:
            self.path.setText(folder)

    def detected(self, old):
        self.old = old
        self.go.setEnabled(True)
        self.migrate.setVisible(bool(old))
        if old:
            self.note.setText('检测到脚本版。账号和密码留空可沿用原账号。')
        else:
            self.note.setText('程序、配置和日志保存在安装目录')

    def run(self, task, message, callback):
        self.note.setText(message)
        self.setEnabled(False)
        self.callback = callback
        self.job = Operation(self, task)
        self.job.finished.connect(self.finish)
        self.job.start()

    def finish(self):
        job, self.job = self.job, None
        self.setEnabled(True)
        job.deleteLater()
        if job.error:
            self.note.setText(job.error)
        else:
            self.callback(job.result)

    def submit(self):
        if self.demo:
            self.note.setText('模拟安装完成')
            return
        if self.info:
            from .app import Instance
            def replace():
                dep.replace(self.source, self.info, lambda home: Instance(home).request_exit())
            self.run(replace, '正在校验程序…', self.done_setup)
            return
        if self.old and not self.migrate.isChecked():
            self.note.setText('请确认迁移，或取消安装以继续使用脚本版')
            return
        folder = self.path.text().strip()
        boot = self.boot.isChecked()
        try:
            user, password = self.user.text(), self.password.text()
            retained = (Path(folder) / dep.MARK).is_file()
            credentials = None if (self.old or retained) and not (user or password) else pair(user, password)
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        self.run(lambda: dep.install(self.source, folder, credentials, boot, self.old),
                 '正在安装…', self.done_setup)

    def done_setup(self, wifi):
        if self.info and self.source == Path(self.info['InstallLocation']) / dep.EXE:
            QMessageBox.information(self, '修复完成', '已核对程序并恢复安装记录。')
        if wifi is False:
            QMessageBox.information(self, '安装完成', '如需无线认证，请先手动连接校园 WiFi。')
        self.accept()

    def reject(self):
        if self.job is None:
            super().reject()


def dispatch(args):
    from src.gui.portable import main
    if args in (['--service'], ['--self-test'], ['--demo']):
        return main(args)
    if args not in ([], ['--tray'], ['--login'], ['--install'], ['--update'], ['--repair'],
                    ['--uninstall'], ['--first-run'], ['--install-demo']):
        return 2
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    app.setApplicationName('BJTU-Autologin')
    source = Path(sys.executable).resolve()
    if args == ['--install-demo']:
        Setup(source, demo=True).exec()
        return 0
    try:
        info = dep.record()
        if info:
            target = dep.checked_home(info) / dep.EXE
            if target == source:
                if args == ['--first-run']:
                    from src.gui.portable import service
                    from src.core.config import Store
                    try:
                        service(Store(), 'start')
                    except (ValueError, OSError) as exc:
                        QMessageBox.warning(None, '后台未启动', str(exc))
                    return main([])
                if args == ['--uninstall']:
                    from .app import launch
                    return launch(maintenance=True)
                if args in ([], ['--tray'], ['--login']):
                    return main(args)
            elif args == ['--uninstall']:
                if dep.digest(target) != info['SHA256']:
                    raise ValueError('请先修复已安装的程序')
                dep.start(target, '--uninstall')
                return 0
            elif args in ([], ['--tray']) and target.exists() and dep.digest(target) == info['SHA256']:
                if args or version(VERSION) <= version(info['DisplayVersion']):
                    dep.start(target, *args)
                    return 0
            if version(VERSION) < version(info['DisplayVersion']):
                raise ValueError('请使用相同或更新版本的安装包')
        if args in (['--login'], ['--first-run'], ['--tray']):
            return 2
        if not info and args == ['--uninstall']:
            raise ValueError('当前用户未安装独立版')
        if not info and source.name == dep.EXE and (source.parent / dep.MARK).exists():
            raise ValueError('安装信息缺失，请从原安装包重新安装')
        cache = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))
        cache.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(cache / 'setup.lock'))
        if not lock.tryLock(0):
            raise ValueError('已有安装程序正在运行')
        Setup(source, info).exec()
        return 0
    except (ValueError, OSError) as exc:
        if args != ['--login']:
            QMessageBox.warning(None, '校园网自动登录', str(exc))
        return 2