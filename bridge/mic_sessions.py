"""Which apps are capturing from a microphone right now (Windows only).

Asks the Windows audio engine (Core Audio / WASAPI) for its live capture
sessions, the same source the volume mixer uses. This replaced polling
the privacy bookkeeping in the CapabilityAccessManager ConsentStore
registry key, which Windows silently stopped updating in Nov 2026.

Plain ctypes, so the bridge needs no extra packages.
"""

import ctypes
import uuid
from collections.abc import Callable, Iterable
from ctypes import POINTER, byref, c_int, c_void_p

CLSCTX_ALL = 23
COINIT_MULTITHREADED = 0
E_CAPTURE = 1                   # EDataFlow.eCapture: microphones
DEVICE_STATE_ACTIVE = 1
SESSION_ACTIVE = 1              # AudioSessionStateActive: stream running
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 2
INVALID_HANDLE = c_void_p(-1).value

CLSID_MMDeviceEnumerator = "BCDE0395-E52F-467C-8E3D-C4579291692E"
IID_IMMDeviceEnumerator = "A95664D2-9614-4F35-A746-DE8DB63617E6"
IID_IAudioSessionManager2 = "77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"
IID_IAudioSessionControl2 = "BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"


def match_apps(pids: Iterable[int], parents: dict[int, int],
               family_of: Callable[[int], str | None],
               apps: dict[str, str]) -> list[str]:
    """Names of the apps that own the given processes.

    A process belongs to an app if it, or any ancestor, runs under the
    app's package family: WebView2 helper processes have no package
    identity of their own.
    """
    found = set()
    for pid in pids:
        seen = set()
        while pid and pid not in seen:
            seen.add(pid)
            name = apps.get(family_of(pid) or "")
            if name:
                found.add(name)
                break
            pid = parents.get(pid, 0)
    return sorted(found)


def apps_using_mic(apps: dict[str, str]) -> list[str]:
    """Names from apps (package family -> name) now using a microphone.

    Raises OSError if the audio engine can't be queried.
    """
    pids = _capturing_pids()
    if not pids:
        return []
    return match_apps(pids, _parent_pids(), _package_family, apps)


# ------------------------- Windows plumbing ------------------------

class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", c_void_p),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = c_void_p
    k.OpenProcess.argtypes = [ctypes.c_uint32, c_int, ctypes.c_uint32]
    k.CloseHandle.argtypes = [c_void_p]
    k.GetPackageFamilyName.argtypes = [
        c_void_p, POINTER(ctypes.c_uint32), ctypes.c_wchar_p]
    k.CreateToolhelp32Snapshot.restype = c_void_p
    k.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    k.Process32FirstW.argtypes = [c_void_p, c_void_p]
    k.Process32NextW.argtypes = [c_void_p, c_void_p]
    return k


def _package_family(pid: int) -> str | None:
    k = _kernel32()
    handle = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = ctypes.c_uint32(256)
        buf = ctypes.create_unicode_buffer(size.value)
        # Non-zero: the process has no package identity.
        if k.GetPackageFamilyName(handle, byref(size), buf):
            return None
        return buf.value
    finally:
        k.CloseHandle(handle)


def _parent_pids() -> dict[int, int]:
    k = _kernel32()
    snapshot = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        parents = {}
        more = k.Process32FirstW(snapshot, byref(entry))
        while more:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            more = k.Process32NextW(snapshot, byref(entry))
        return parents
    finally:
        k.CloseHandle(snapshot)


def _guid(text: str):
    return (ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le)


class _Com:
    """Minimal COM pointer: calls methods by vtable slot, releases on exit."""

    def __init__(self):
        self.ptr = c_void_p()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.ptr:
            vtable = ctypes.cast(self.ptr, POINTER(POINTER(c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtable[2])(self.ptr)

    def call(self, slot: int, argtypes: list, *args) -> None:
        """Invoke a method; a failure HRESULT raises OSError."""
        vtable = ctypes.cast(self.ptr, POINTER(POINTER(c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.HRESULT, c_void_p, *argtypes)(
            vtable[slot])(self.ptr, *args)


def _capturing_pids() -> set[int]:
    """Processes with a running capture stream on any active microphone."""
    ole32 = ctypes.OleDLL("ole32")
    ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    try:
        pids = set()
        with _Com() as enumerator, _Com() as devices:
            ole32.CoCreateInstance(
                _guid(CLSID_MMDeviceEnumerator), None, CLSCTX_ALL,
                _guid(IID_IMMDeviceEnumerator), byref(enumerator.ptr))
            # IMMDeviceEnumerator::EnumAudioEndpoints
            enumerator.call(3, [c_int, ctypes.c_uint32, c_void_p],
                            E_CAPTURE, DEVICE_STATE_ACTIVE,
                            byref(devices.ptr))
            count = ctypes.c_uint()
            devices.call(3, [c_void_p], byref(count))  # GetCount
            for i in range(count.value):
                try:
                    pids |= _device_pids(devices, i)
                except OSError:
                    continue  # device unplugged while we were looking
        return pids
    finally:
        ole32.CoUninitialize()


def _device_pids(devices: _Com, index: int) -> set[int]:
    pids = set()
    with _Com() as device, _Com() as manager, _Com() as sessions:
        devices.call(4, [ctypes.c_uint, c_void_p],  # Item
                     index, byref(device.ptr))
        device.call(3, [c_void_p, ctypes.c_uint32, c_void_p, c_void_p],
                    _guid(IID_IAudioSessionManager2), CLSCTX_ALL, None,
                    byref(manager.ptr))  # Activate
        manager.call(5, [c_void_p], byref(sessions.ptr))  # GetSessionEnumerator
        count = c_int()
        sessions.call(3, [c_void_p], byref(count))  # GetCount
        for i in range(count.value):
            with _Com() as control, _Com() as control2:
                sessions.call(4, [c_int, c_void_p],  # GetSession
                              i, byref(control.ptr))
                state = c_int()
                control.call(3, [c_void_p], byref(state))  # GetState
                if state.value != SESSION_ACTIVE:
                    continue
                control.call(0, [c_void_p, c_void_p],  # QueryInterface
                             _guid(IID_IAudioSessionControl2),
                             byref(control2.ptr))
                pid = ctypes.c_uint32()
                control2.call(14, [c_void_p], byref(pid))  # GetProcessId
                pids.add(pid.value)
    return pids
