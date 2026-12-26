"""Minimal VT terminal driver for Windows Console and Linux/SSH."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import sys
import time
import unicodedata

CLASSIC_CONSOLE = ContextVar('classic_console', default=False)
ESC = '\x1b['
RESET = ESC + '0m'
KEYS = {'\r':'enter', '\n':'enter', '\t':'tab', '\x1b':'esc', '\x7f':'back',
        '\b':'back', '\x15':'clear', '\x03':'interrupt', '\x04':'interrupt'}
ARROWS = dict(A='up', B='down', C='right', D='left', H='home', F='end', Z='backtab')
WIN_KEYS = dict(H='up', P='down', M='right', K='left', I='pgup', Q='pgdn',
                G='home', O='end', S='delete', **{'\x0f':'backtab'})


def safe(value):
    return ''.join(c if c.isprintable() else ' ' for c in str(value))


def width(char):
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in 'WF' else 1


def fit(value, size, tail=False):
    """Clip plain text using terminal cells, never cut an ANSI escape."""
    text = safe(value)
    used, chars = 0, []
    for char in (reversed(text) if tail else text):
        n = width(char)
        if used + n > size:
            break
        used += n
        chars.append(char)
    return ''.join(reversed(chars) if tail else chars) + ' ' * (size-used)


def wrap(text, size):
    line, used = [], 0
    for char in safe(text):
        n = width(char)
        if used + n > size:
            yield ''.join(line)
            line, used = [], 0
        used += n
        line.append(char)
    yield ''.join(line)


def win_key(timeout):
    import msvcrt
    end = time.monotonic() + timeout
    while not msvcrt.kbhit():
        if time.monotonic() >= end:
            return None
        time.sleep(.025)
    key = msvcrt.getwch()
    if key in ('\0', '\xe0'):
        return WIN_KEYS.get(msvcrt.getwch())
    return KEYS.get(key, key)


def posix_key(timeout):
    import select
    fd = sys.stdin.fileno()

    def read(wait):
        if not select.select([fd], [], [], wait)[0]:
            return None
        char = os.read(fd, 1)
        if not char:
            raise EOFError
        return char

    first = read(timeout)
    if first is None:
        return None
    if first == b'\x1b':
        prefix = read(.05)
        if prefix not in (b'[', b'O'):
            return 'esc'
        seq = b''
        for _ in range(12):
            byte = read(.05)
            if not byte:
                return 'esc'
            seq += byte
            if 64 <= byte[0] <= 126:
                break
        if seq.endswith(b'~'):
            return {b'5~':'pgup', b'6~':'pgdn', b'3~':'delete',
                    b'1~':'home', b'4~':'end'}.get(seq)
        return ARROWS.get(chr(seq[-1]))
    if first[0] >= 192:
        for _ in range(1 + (first[0] >= 224) + (first[0] >= 240)):
            first += read(.1) or b''
    char = first.decode('utf-8', 'replace')
    return KEYS.get(char, char)


@contextmanager
def terminal():
    if not sys.stdin.isatty() or not sys.stdout.isatty() or (os.name != 'nt' and os.getenv('TERM') == 'dumb'):
        raise ValueError('全屏界面需要交互终端，可使用 bjtu status 或 bjtu logs')
    if os.name == 'nt':
        import ctypes
        import msvcrt
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
        mode = ctypes.c_uint()
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)) or not kernel.SetConsoleMode(handle, mode.value | 5):
            raise ValueError('请使用 Windows Terminal 或运行 bjtu status')
        restore = lambda: kernel.SetConsoleMode(handle, mode.value)
        read = win_key
        # The same shell can be hosted by conhost or by a modern terminal.
        kernel.GetConsoleWindow.restype = ctypes.c_void_p
        window = ctypes.c_void_p(kernel.GetConsoleWindow())
        name = ctypes.create_unicode_buffer(128)
        ctypes.windll.user32.GetClassNameW(window, name, len(name))
        classic = name.value == 'ConsoleWindowClass'
    else:
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)
        read = posix_key
        classic = False
    token = CLASSIC_CONSOLE.set(classic)
    try:
        sys.stdout.write(ESC + '?1049h' + ESC + '?25l' + ESC + '2J')
        sys.stdout.flush()
        yield read
    finally:
        try:
            sys.stdout.write(RESET + ESC + '?25h' + ESC + '?1049l')
            sys.stdout.flush()
        finally:
            CLASSIC_CONSOLE.reset(token)
            restore()
