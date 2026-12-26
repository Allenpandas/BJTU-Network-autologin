"""Read-only IP Helper and Native WiFi queries for Windows (ctypes only)."""
import ctypes as C
from contextlib import contextmanager
from functools import lru_cache
import socket


U8, U16, U32, U64 = C.c_uint8, C.c_uint16, C.c_uint32, C.c_uint64
PTR = C.c_void_p
GUID = U32 * 4


# Table rows must include the unused fields: Windows returns contiguous arrays.
# Layouts follow netioapi.h (MIB_IF_ROW2, MIB_UNICASTIPADDRESS_ROW,
# MIB_IPFORWARD_ROW2). A SOCKADDR_INET occupies 28 bytes, aligned to 4.
class _Interface(C.Structure):
    _fields_ = [
        ('luid', U64), ('index', U32), ('guid', GUID),
        ('alias', C.c_wchar * 257), ('description', C.c_wchar * 257),
        ('address_length', U32), ('physical_addresses', U8 * 64),
        ('mtu', U32), ('if_type', U32), ('tunnel', U32), ('media', U32),
        ('physical_medium', U32), ('access', U32), ('direction', U32),
        ('flags', U8), ('status', U32), ('admin', U32), ('connection', U32),
        ('network', GUID), ('connection_type', U32), ('speeds_and_counters', U64 * 20),
    ]


class _Address(C.Structure):
    _fields_ = [
        ('address', U32 * 7), ('luid', U64), ('index', U32), ('origin', U32),
        ('suffix', U32), ('lifetimes', U32 * 2), ('prefix', U8), ('skip', U8),
        ('dad', U32), ('scope', U32), ('created', U64),
    ]


class _Route(C.Structure):
    _fields_ = [
        ('luid', U64), ('index', U32), ('destination', U32 * 7), ('prefix', U8),
        ('next_hop', U32 * 7), ('site_prefix', U8), ('lifetimes', U32 * 2),
        ('metric', U32), ('protocol', U32), ('flags', U8 * 4), ('age', U32), ('origin', U32),
    ]


def _function(lib, name, *args, result=U32):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def _check(code):
    if code:
        raise C.WinError(code)


_ip = C.WinDLL('iphlpapi.dll')
_interfaces = _function(_ip, 'GetIfTable2', C.POINTER(PTR))
_addresses = _function(_ip, 'GetUnicastIpAddressTable', U16, C.POINTER(PTR))
_routes = _function(_ip, 'GetIpForwardTable2', U16, C.POINTER(PTR))
_free = _function(_ip, 'FreeMibTable', PTR, result=None)
_alias_luid = _function(_ip, 'ConvertInterfaceAliasToLuid', C.c_wchar_p, C.POINTER(U64))
_luid_guid = _function(_ip, 'ConvertInterfaceLuidToGuid', C.POINTER(U64), C.POINTER(GUID))


@lru_cache(maxsize=1)
def _clocks():
    kernel = C.WinDLL('kernel32.dll')
    return (_function(kernel, 'GetTickCount64', result=U64),
            _function(kernel, 'QueryUnbiasedInterruptTime', C.POINTER(U64)))


def suspended_seconds():
    """Time spent suspended since boot, independent of wall-clock corrections."""
    ticks, working_time = _clocks()
    active = U64()
    if working_time(C.byref(active)):
        return ticks() / 1000 - active.value / 10_000_000
    return None


class PowerEvents:
    """Keep the callback alive for exactly the worker lifetime."""
    def __init__(self):
        self.suspended = False
        self.resumes = 0
        callback = C.WINFUNCTYPE(U32, PTR, U32, PTR)

        class Subscription(C.Structure):
            _fields_ = [('callback', callback), ('context', PTR)]

        power = C.WinDLL('powrprof.dll')
        register = _function(power, 'PowerRegisterSuspendResumeNotification',
                             U32, C.POINTER(Subscription), C.POINTER(PTR))
        self.unregister = _function(power, 'PowerUnregisterSuspendResumeNotification', PTR)
        self.subscription = Subscription(callback(self.receive), None)
        self.handle = PTR()
        _check(register(2, C.byref(self.subscription), C.byref(self.handle)))  # DEVICE_NOTIFY_CALLBACK

    def receive(self, context, event, setting):
        # No I/O or adapter queries from the Windows power callback.
        if event == 4:  # PBT_APMSUSPEND
            self.suspended = True
        elif event == 18 or (event == 7 and self.suspended):  # automatic / interactive resume
            self.resumes += 1
            self.suspended = False
        return 0

    def close(self):
        if self.handle:
            _check(self.unregister(self.handle))
            self.handle = None


def _rows(query, row, *args):
    table = PTR()
    _check(query(*args, C.byref(table)))
    try:
        if not table.value:
            raise OSError('missing IP Helper table')
        count = U32.from_address(table.value).value
        # DWORD NumEntries followed by padding to the alignment of the first row.
        return (row * count).from_buffer_copy(C.string_at(
            table.value + C.alignment(row), C.sizeof(row) * count))
    finally:
        _free(table)


def adapters():
    if tuple(map(C.sizeof, (_Interface, _Address, _Route))) != (1352, 80, 104):
        raise OSError('unsupported Windows table layout')
    gateways = {r.index for r in _rows(_routes, _Route, socket.AF_INET) if r.prefix == 0}
    manual = {}
    for addr in _rows(_addresses, _Address, socket.AF_INET):
        if addr.origin == 1:  # IpPrefixOriginManual
            manual.setdefault(addr.index, []).append(socket.inet_ntoa(bytes(addr.address)[4:8]))
    result = []
    for row in _rows(_interfaces, _Interface):
        if not row.flags & 1 or row.flags & 2 or not row.alias:  # HardwareInterface, FilterInterface
            continue
        wifi = row.if_type == 71 or row.physical_medium in (1, 9)
        result.append(dict(iface=row.alias, ifindex=row.index, description=row.description,
                           status='Up' if row.status == 1 else 'Disconnected',
                           media='802.11' if wifi else '', gateway=row.index in gateways,
                           manual=manual.get(row.index, [])))
    return result


class _Connection(C.Structure):
    # Prefix of WLAN_CONNECTION_ATTRIBUTES up to and including DOT11_SSID.
    _fields_ = [('state', U32), ('mode', U32), ('profile', C.c_wchar * 256),
                ('length', U32), ('ssid', U8 * 32)]


class _Wifi:
    def __init__(self):
        dll = C.WinDLL('wlanapi.dll')
        self.open = _function(dll, 'WlanOpenHandle', U32, PTR, C.POINTER(U32), C.POINTER(PTR))
        self.close = _function(dll, 'WlanCloseHandle', PTR, PTR)
        self.query = _function(dll, 'WlanQueryInterface', PTR, C.POINTER(GUID), U32, PTR,
                               C.POINTER(U32), C.POINTER(PTR), PTR)
        self.free = _function(dll, 'WlanFreeMemory', PTR, result=None)

    @contextmanager
    def session(self):
        handle = PTR()
        version = U32()
        _check(self.open(2, None, C.byref(version), C.byref(handle)))
        try:
            yield handle
        finally:
            self.close(handle, None)

    def read(self, handle, guid, opcode):
        size, ptr = U32(), PTR()
        _check(self.query(handle, C.byref(guid), opcode, None, C.byref(size), C.byref(ptr), None))
        try:
            if not ptr.value or not size.value:
                raise OSError('empty WLAN response')
            return C.string_at(ptr, size.value)
        finally:
            self.free(ptr)


def _ssid(read):
    state = U32.from_buffer_copy(read(6)).value  # wlan_intf_opcode_interface_state
    if state == 1:  # connected
        current = _Connection.from_buffer_copy(read(7))
        if current.state != 1 or not 0 < current.length <= 32:
            return None
        return bytes(current.ssid[:current.length]).decode('utf-8', 'replace')
    if state != 4:  # connecting, disconnecting or not ready
        return None
    # Disconnected does not imply that the radio is enabled. Each PHY has an
    # index, software radio state and hardware radio state (1 means on).
    raw = read(4)
    count = U32.from_buffer_copy(raw).value
    if not 0 < count <= 64 or len(raw) < 4 + count * 12:
        return None
    for i in range(count):
        _, software, hardware = (U32 * 3).from_buffer_copy(raw, 4 + i * 12)
        if software == hardware == 1:
            return ''
    return None


@lru_cache(maxsize=1)
def _wifi_api():
    # Cache function bindings, never the service handle or the interface GUID.
    return _Wifi()


def current_ssid(iface):
    luid, guid = U64(), GUID()
    _check(_alias_luid(iface, C.byref(luid)))
    _check(_luid_guid(C.byref(luid), C.byref(guid)))
    wifi = _wifi_api()
    with wifi.session() as handle:
        return _ssid(lambda opcode: wifi.read(handle, guid, opcode))
