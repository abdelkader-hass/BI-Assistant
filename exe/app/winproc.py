"""Small Windows helpers (ctypes): processes, command lines, window titles, and who owns a local TCP connection."""
import ctypes
import os
import socket
from ctypes import wintypes

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
_user32 = ctypes.WinDLL("user32")
_iphlp = ctypes.WinDLL("iphlpapi")

_TH32CS_SNAPPROCESS = 0x2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ProcessCommandLineInformation = 60
_AF_INET = 2
_TCP_TABLE_OWNER_PID_ALL = 5
_INVALID_HANDLE = wintypes.HANDLE(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]


class _TCPROW(ctypes.Structure):
    _fields_ = [("dwState", wintypes.DWORD), ("dwLocalAddr", wintypes.DWORD), ("dwLocalPort", wintypes.DWORD),
                ("dwRemoteAddr", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD), ("dwOwningPid", wintypes.DWORD)]


_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_ntdll.NtQueryInformationProcess.restype = ctypes.c_long
_ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                             ctypes.POINTER(ctypes.c_ulong)]
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_iphlp.GetExtendedTcpTable.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                       wintypes.ULONG, ctypes.c_int, wintypes.ULONG]


def processes() -> dict[int, tuple[int, str]]:
    """{pid: (parent pid, exe name)} of every running process."""
    snap = _k32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return {}
    out = {}
    try:
        e = _PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile)
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def command_line(pid: int) -> str:
    h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = ctypes.c_ulong(0)
        _ntdll.NtQueryInformationProcess(h, _ProcessCommandLineInformation, None, 0, ctypes.byref(size))
        if not size.value:
            return ""
        buf = ctypes.create_string_buffer(size.value)
        if _ntdll.NtQueryInformationProcess(h, _ProcessCommandLineInformation, buf, size, ctypes.byref(size)) != 0:
            return ""
        us = _UNICODE_STRING.from_buffer(buf)
        return ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
    finally:
        _k32.CloseHandle(h)


def window_titles(pids: set[int]) -> dict[int, list[str]]:
    """Titles of the visible top-level windows of these processes."""
    out: dict[int, list[str]] = {}

    def cb(hwnd, _):
        if _user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                n = _user32.GetWindowTextLengthW(hwnd)
                if n:
                    b = ctypes.create_unicode_buffer(n + 1)
                    _user32.GetWindowTextW(hwnd, b, n + 1)
                    if b.value.strip():
                        out.setdefault(pid.value, []).append(b.value)
        return True

    _user32.EnumWindows(_WNDENUMPROC(cb), 0)
    return out


def session_id(pid: int) -> int:
    s = wintypes.DWORD()
    return s.value if _k32.ProcessIdToSessionId(pid, ctypes.byref(s)) else -1


def tcp_owner(local_port: int, remote_port: int) -> int:
    """PID of the process owning the IPv4 TCP connection local_port -> remote_port (0 if not found)."""
    size = wintypes.DWORD(0)
    for _ in range(4):
        buf = ctypes.create_string_buffer(max(size.value, 4) + 8192)
        size = wintypes.DWORD(len(buf))
        res = _iphlp.GetExtendedTcpTable(buf, ctypes.byref(size), False, _AF_INET, _TCP_TABLE_OWNER_PID_ALL, 0)
        if res == 0:
            n = wintypes.DWORD.from_buffer(buf).value
            rows = (_TCPROW * n).from_buffer(buf, ctypes.sizeof(wintypes.DWORD))
            for r in rows:
                if (socket.ntohs(r.dwLocalPort & 0xFFFF) == local_port
                        and socket.ntohs(r.dwRemotePort & 0xFFFF) == remote_port):
                    return r.dwOwningPid
            return 0
        if res != 122:  # ERROR_INSUFFICIENT_BUFFER: retry with the size returned
            return 0
    return 0


def caller_in_power_bi(client_port: int, server_port: int) -> tuple[bool, str]:
    """Is the program on the other end of this local connection Power BI Desktop (or one of its child processes,
    e.g. the WebView2 that runs report visuals) in the same Windows session as this app?
    Returns (allowed, name of the calling program)."""
    pid = tcp_owner(client_port, server_port)
    if not pid:
        return False, "unknown program"
    procs = processes()
    name = procs.get(pid, (0, "unknown program"))[1]
    if session_id(pid) != session_id(os.getpid()):
        return False, f"{name} (another Windows session)"
    p, seen = pid, set()
    for _ in range(8):
        if p not in procs or p in seen:
            break
        seen.add(p)
        parent, exe = procs[p]
        if exe.lower() == "pbidesktop.exe":
            return True, name
        p = parent
    return False, name
