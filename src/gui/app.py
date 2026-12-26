import hashlib
import os
import sys
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon
from src.core.config import Store
from .window import Window
from .widgets import STYLE
from .tray import Tray


class Instance:
    """One manager per user and installation. Only accept a request to show it."""
    def __init__(self, home):
        cache = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))
        cache.mkdir(parents=True, exist_ok=True)
        scope = os.path.normcase(str(cache) + '|' + str(home.resolve()))
        self.name = 'bjtu-qt-' + hashlib.sha256(scope.encode()).hexdigest()[:24]
        self.lock = QLockFile(str(cache / (self.name + '.lock')))
        self.server = QLocalServer()
        self.server.setSocketOptions(QLocalServer.UserAccessOption)

    def acquire(self, hidden, maintenance=False):
        if self.lock.tryLock(0):
            if not self.server.listen(self.name):
                self.lock.unlock()
                raise OSError(self.server.errorString())
            return True
        if not hidden:
            socket = QLocalSocket()
            socket.connectToServer(self.name)
            if not socket.waitForConnected(1500):
                raise OSError('管理器正在启动，请稍后重试')
            socket.write(b'maintenance' if maintenance else b'show')
            socket.flush()
            socket.disconnectFromServer()
        return False

    def responsive(self):
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if not socket.waitForConnected(200):
            return False
        socket.write(b'ping')
        socket.flush()
        if not socket.bytesAvailable() and not socket.waitForReadyRead(500):
            return False
        return bytes(socket.readAll()) == b'ready'

    def request_exit(self):
        if not self.lock.tryLock(0):
            socket = QLocalSocket()
            socket.connectToServer(self.name)
            if not socket.waitForConnected(1500):
                raise ValueError('无法连接管理器，请从托盘退出后重试')
            socket.write(b'prepare-update')
            socket.flush()
            socket.disconnectFromServer()
            if not self.lock.tryLock(3500):
                raise ValueError('请保存设置并从托盘退出管理器后重试')
        self.lock.unlock()

    def attach(self, window):
        def wake():
            while self.server.hasPendingConnections():
                socket = self.server.nextPendingConnection()
                command = b''
                if socket.bytesAvailable() or socket.waitForReadyRead(150):
                    command = bytes(socket.read(16))
                socket.deleteLater()
                if command == b'ping':
                    socket.write(b'ready')
                    socket.flush()
                    socket.disconnectFromServer()
                    continue
                if command == b'prepare-update' and not window.job and not window.model.changed(window.draft()):
                    window.quit_manager()
                    continue
                if command == b'maintenance':
                    window.navigate(3)
                window.restore()
        self.server.newConnection.connect(wake)
        wake()

    def close(self):
        self.server.close()
        self.lock.unlock()


def launch(demo=False, hidden=False, test=False, maintenance=False):
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName('BJTU-Autologin')
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    store = None if demo or test else Store()
    instance = None
    if store:
        try:
            instance = Instance(store.home)
            if not instance.acquire(hidden, maintenance):
                return 0
        except OSError:
            if not hidden:
                QMessageBox.warning(None, '校园网自动登录', '无法连接管理器，请稍后重试')
            return 2
    try:
        window = Window(store)
        if maintenance:
            window.navigate(3)
        if test:
            for i in range(window.stack.count()):
                window.navigate(i)
                window.grab()
            window.close()
            return 0
        if instance:
            instance.attach(window)
        if not hidden:
            window.show()
        if instance and QSystemTrayIcon.isSystemTrayAvailable():
            window.tray = Tray(window)
        elif hidden:
            window.show()
        return app.exec()
    finally:
        if instance:
            instance.close()