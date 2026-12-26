"""Small, read-only process snapshots shared by the service and its clients."""
import ctypes
import os
from pathlib import Path
import time

from src.core.config import VERSION, atomic_json, read_json


def process_stamp(pid):
    """Return process creation time, so PID reuse cannot revive a stale snapshot."""
    if type(pid) is not int or not 0 < pid < 2**31:
        return None
    if os.name == 'nt':
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        h = kernel.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        handle = wintypes.HANDLE(h)
        try:
            # An open handle can keep an exited process queryable after shutdown.
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return str(times[0].value)
        finally:
            kernel.CloseHandle(handle)
        return None
    try:
        info = Path('/proc/%d/stat' % pid).read_bytes().rsplit(b') ', 1)[1].split()
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        if info[0] != b'Z':
            return boot + ':' + info[19].decode('ascii')
    except (OSError, IndexError, UnicodeError):
        pass
    return None


def status(store):
    try:
        data = read_json(store.status)
    except (OSError, ValueError):
        data = {}
    stamp = data.get('started')
    live = bool(stamp and stamp == process_stamp(data.get('pid')))
    updated = data.get('updated')
    if not live:
        return dict(version=VERSION, running=False, state='stopped')
    if not isinstance(updated, (float, int)) or not 0 <= time.time()-updated < 120:
        return dict(version=VERSION, running=True, state='stale', pid=data['pid'])
    data['running'] = True
    return data


class Reporter:
    def __init__(self, store):
        self.store = store
        self.data = dict(version=VERSION, pid=os.getpid(), started=process_stamp(os.getpid()),
                         last_check=None, state='starting')
        self.last_write = 0

    def publish(self, state=None, path=None, error=None, checked=False, next_check=None):
        now = time.time()
        if state is None and 0 <= now-self.last_write < 30:
            return
        if state:
            path = path or {}
            self.data.update(state=state, network=path.get('kind'), interface=path.get('iface'),
                             ip=path.get('ip'), last_error=error, next_check=next_check)
        if checked:
            self.data['last_check'] = now
        self.data['updated'] = now
        try:
            atomic_json(self.store.status, self.data)
            self.last_write = now
        except OSError:
            # A dashboard or antivirus may briefly lock status.json on Windows.
            pass

    def requested(self):
        try:
            self.store.request.unlink()
            return True
        except OSError:
            return False
