from math import sin
from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QLinearGradient, QBrush
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout)

STYLE = """
QWidget {color:#182840;font:14px 'Microsoft YaHei UI'}
QWidget#root {background:#f4f7fb}
QFrame#rail,QFrame#footer {background:white}
QFrame#card {background:white;border:1px solid #e1e8f1;border-radius:14px}
QFrame#line {background:#edf0f6}
QLabel#title {font-size:24px;font-weight:700}
QLabel#brand {font-size:17px;font-weight:700}
QLabel#subtitle {font-size:15px;font-weight:600}
QLabel#muted {color:#66768e;font-size:13px}
QLabel#badge {color:#245ec5;background:#eaf2ff;border-radius:10px;padding:4px 12px;font-size:12px}
QLabel#hero {font-size:28px;font-weight:700;color:white}
QLabel#meta {color:#e5f2ff;font-size:14px}
QPushButton {background:white;border:1px solid #d8e1ef;padding:7px 16px;border-radius:8px}
QPushButton:hover {background:#f0f6ff;color:#195dcf}
QPushButton:disabled {color:#a4b1c4;background:#f0f3f7}
QPushButton#primary:enabled {background:#2365df;color:white;border-color:#2365df}
QPushButton#primary:hover {background:#1554cc}
QPushButton#nav {border:0;text-align:left;padding:12px 16px;color:#53647e;font-size:15px}
QPushButton#nav:checked {background:#eaf2ff;color:#175bd2;font-weight:600}
QPushButton#danger {color:#be3943}
QLineEdit,QComboBox,QSpinBox {background:#fafcff;padding:7px 10px;border:1px solid #dbe4ee;border-radius:7px}
QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QPushButton:focus {border:1px solid #699df3}
QComboBox QAbstractItemView {background:white;selection-background-color:#eaf2ff;selection-color:#195dcf}
QToolTip {background:white;color:#213451}
"""


def label(text, role=''):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(role)
    return w


def button(text, action, role=''):
    b = QPushButton(text)
    b.setObjectName(role)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(lambda: action())
    return b


def layout(parent=None, horizontal=False, margins=(0, 0, 0, 0), gap=10):
    box = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    box.setContentsMargins(*margins)
    box.setSpacing(gap)
    return box


class Switch(QPushButton):
    def __init__(self, name):
        super().__init__()
        self.setCheckable(True)
        self.setAccessibleName(name)
        self.setFixedSize(46, 28)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(.35)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#2166e5' if self.isChecked() else '#acb9cc'))
        p.drawRoundedRect(2, 2, 42, 24, 12, 12)
        p.setBrush(Qt.white)
        p.drawEllipse(23 if self.isChecked() else 5, 5, 18, 18)
        if self.hasFocus():
            p.setPen(QColor('#70a8fa'))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(0, 0, 45, 27, 14, 14)
        p.end()


class Card(QFrame):
    def __init__(self, parent_layout):
        super().__init__()
        self.setObjectName('card')
        self.box = layout(self, margins=(20, 4, 20, 4), gap=0)
        parent_layout.addWidget(self)

    def row(self, title, hint, control):
        if self.box.count():
            line = QFrame()
            line.setObjectName('line')
            line.setFixedHeight(1)
            self.box.addWidget(line)
        row = layout(horizontal=True, margins=(0, 13, 0, 13))
        texts = layout(gap=3)
        texts.addWidget(label(title, 'subtitle'))
        if hint:
            texts.addWidget(label(hint, 'muted'))
        row.addLayout(texts, 1)
        control.setAccessibleName(title)
        row.addWidget(control)
        self.box.addLayout(row)


class Banner(QFrame):
    def __init__(self, check):
        super().__init__()
        self.setFixedHeight(158)
        box = layout(self, margins=(24, 17, 24, 17), gap=5)
        self.title = label('', 'hero')
        self.info = label('', 'meta')
        box.addWidget(self.title)
        box.addWidget(self.info)
        box.addStretch()
        self.check = button('重新检测', check)
        box.addWidget(self.check, 0, Qt.AlignLeft)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        gradient = QLinearGradient(0, h, w, 0)
        gradient.setColorAt(0, QColor('#164ab5'))
        gradient.setColorAt(1, QColor('#388afb'))
        p.setPen(Qt.NoPen)
        p.setBrush(gradient)
        p.drawRoundedRect(self.rect(), 16, 16)
        p.setBrush(Qt.NoBrush)
        for i in range(22):
            path = QPainterPath()
            for j in range(101):
                t = j / 100
                x = w * (.44 + .56*t)
                y = 99 + 23*sin(t*7 - 1.5 + i*.067) + i*2 - t*57
                (path.lineTo if j else path.moveTo)(x, y)
            wave = QLinearGradient(w*.44, 0, w*.65, 0)
            wave.setColorAt(0, QColor(158, 228, 255, 0))
            wave.setColorAt(1, QColor(158, 228, 255, 42 + i*3))
            p.setPen(QPen(QBrush(wave), 1))
            p.drawPath(path)
        p.setPen(Qt.NoPen)
        for x, y in ((.64, 113), (.82, 66), (.92, 46)):
            for r, a in ((11, 32), (6, 70), (3, 240)):
                p.setBrush(QColor(225, 249, 255, a))
                p.drawEllipse(QPointF(x*w, y), r, r)
        p.end()
