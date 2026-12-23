"""Read-only Windows process memory access used by the key scanner.

The functions here deliberately use only ``ctypes`` so the Windows path has
no dependency on psutil/pymem.  Opening a process for ``PROCESS_VM_READ`` is
sufficient; WeChat does not need to be launched under a debugger and no code
is injected into it.
"""
from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wt
import logging
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

IS_WINDOWS = os.name == "nt"
log = logging.getLogger("wxmon.mem")

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MEM_COMMIT = 0x1000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100
MAX_USER_ADDRESS = 0x0000_8000_0000_0000

if IS_WINDOWS:
    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _K32.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    _K32.OpenProcess.restype = wt.HANDLE
    _K32.CloseHandle.argtypes = (wt.HANDLE,)
    _K32.VirtualQueryEx.argtypes = (
        wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t)
    _K32.VirtualQueryEx.restype = ctypes.c_size_t
    _K32.ReadProcessMemory.argtypes = (
        wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t))
    _K32.ReadProcessMemory.restype = wt.BOOL
    _K32.QueryFullProcessImageNameW.argtypes = (
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))
    _K32.QueryFullProcessImageNameW.restype = wt.BOOL
else:  # pragma: no cover - imported for test collection on non-Windows
    _K32 = None


class MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wt.DWORD),
        ("_pad1", wt.DWORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("_pad2", wt.DWORD),
    ]


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    memory_kb: int
    path: str = ""

    @property
    def name(self) -> str:
        return Path(self.path).name if self.path else "Weixin.exe"


@dataclass(frozen=True)
class Region:
    base: int
    size: int
    protect: int


# 进程枚举缓存：全量扫描在 UI 主线程上有可见开销，
# 而 /api/status 每 5 秒轮询一次。
_PROC_CACHE: list | None = None
_PROC_CACHE_AT: float = 0.0
_LAST_SNAPSHOT_TOTAL = 0


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def list_weixin_processes(force: bool = False) -> list[ProcessInfo]:
    """List Weixin.exe processes via tasklist, newest/largest first.

    用 ctypes EnumProcesses 而不是 tasklist —— 中文系统下 tasklist 的
    输出走 mbcs 编码，"Weixin.exe" 在 CSV 里可能因编码错乱而漏行。

    结果缓存 2 秒：/api/status 每 5 秒被前端轮询一次，而全量枚举进程
    在 QtWebEngine 主线程上会顶出可见卡顿。2 秒足够让「微信刚退出」
    在下一轮就反映出来，又不会每次都真扫。force=True 绕过缓存
    （手动「重新连接」按钮用）。
    """
    global _PROC_CACHE_AT, _PROC_CACHE
    now = time.time()
    if not force and _PROC_CACHE is not None and now - _PROC_CACHE_AT < 2.0:
        return list(_PROC_CACHE)

    result = _list_weixin_processes_uncached()
    _PROC_CACHE = list(result)
    _PROC_CACHE_AT = now
    return result


def _list_weixin_processes_uncached() -> list[ProcessInfo]:
    """真正的进程枚举（无缓存）。"""
    if not IS_WINDOWS:
        return []
    processes: list[ProcessInfo] = []

    # 0) 首选 CreateToolhelp32Snapshot：只枚举进程名，不需要 OpenProcess
    #    也不依赖 psapi / 管道。打包版里 EnumProcesses + OpenProcess 组合
    #    曾出现误判为空（界面显示「微信未登录」），快照方式最稳。
    def _via_snapshot() -> list[ProcessInfo]:
        global _LAST_SNAPSHOT_TOTAL
        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wt.DWORD),
                ("cntUsage", wt.DWORD),
                ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = (wt.DWORD, wt.DWORD)
        k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
        k32.Process32FirstW.argtypes = (wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        k32.Process32FirstW.restype = wt.BOOL
        k32.Process32NextW.argtypes = (wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        k32.Process32NextW.restype = wt.BOOL
        k32.CloseHandle.argtypes = (wt.HANDLE,)
        k32.CloseHandle.restype = wt.BOOL
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            log.debug("snapshot handle invalid: %r last_error=%s",
                      snap, ctypes.get_last_error())
            return []
        found: list[ProcessInfo] = []
        total = 0
        sample: list[str] = []
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                total += 1
                if len(sample) < 5:
                    sample.append(entry.szExeFile)
                if entry.szExeFile.lower() == "weixin.exe":
                    pid = int(entry.th32ProcessID)
                    found.append(ProcessInfo(pid, _process_memory_kb(pid)))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        log.debug("snapshot total=%d found=%d sample=%r", total, len(found), sample)
        _LAST_SNAPSHOT_TOTAL = total
        return found

    try:
        snap_procs = _via_snapshot()
        log.debug("toolhelp snapshot weixin processes=%d", len(snap_procs))
        if snap_procs:
            snap_procs.sort(key=lambda item: item.memory_kb, reverse=True)
            return snap_procs
        # 进程视图被限制（例如被沙箱/作业对象过滤，总数只有几十个）时，
        # 后面的 tasklist/WMI 兜底同样看不到高完整性进程，还会每次拖慢
        # 几百毫秒，直接返回空让调用方走数据库活跃度判定。
        if 0 < _LAST_SNAPSHOT_TOTAL < 150:
            log.debug("process view is limited (total=%d) -> skip other fallbacks",
                      _LAST_SNAPSHOT_TOTAL)
            return []
    except Exception as e:
        log.debug("toolhelp snapshot failed: %r", e)

    # 1) 先用 EnumProcesses 拿全量 PID
    try:
        psapi = ctypes.WinDLL("psapi")
        # PROCESS_NAME_USER = 0 返回所有进程名
        buf = (ctypes.c_uint * 2048)()
        size_needed = ctypes.c_uint(0)
        psapi.EnumProcessModulesEx = getattr(psapi, "EnumProcessModulesEx", None)
        # 简化：用 psapi 的 EnumProcesses
        ok = psapi.EnumProcesses(buf, ctypes.sizeof(buf), ctypes.byref(size_needed))
        if not ok:
            raise RuntimeError("EnumProcesses failed")
        else:
            pids = [buf[i] for i in range(size_needed.value // 4)]
            sample_names: list[str] = []
            # 查每个 PID 的名字
            for pid in pids:
                if pid == 0:
                    continue
                name = _process_name_by_pid(pid)
                if name and len(sample_names) < 5:
                    sample_names.append(name)
                if name and name.lower() == "weixin.exe":
                    mem = _process_memory_kb(pid)
                    processes.append(ProcessInfo(pid, mem))
            log.debug("EnumProcesses pids=%d weixin=%d sample_names=%r",
                      len(pids), len(processes), sample_names)
    except Exception as e:
        # EnumProcesses 失败时 fallback 到 tasklist
        log.debug("EnumProcesses failed: %r", e)
        processes = []
    if not processes:
        # 2) 兜底：tasklist 全量列表（不带 /FI，避免本地化过滤差异）
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            result = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, errors="replace",
                encoding="mbcs" if IS_WINDOWS else "utf-8",
                creationflags=creationflags)
            log.debug("tasklist rc=%r outlen=%d head=%r",
                      result.returncode, len(result.stdout or ""),
                      (result.stdout or "")[:160])
            for row in csv.reader(result.stdout.splitlines()):
                if len(row) < 5 or row[0].lower() != "weixin.exe":
                    continue
                try:
                    pid = int(row[1])
                except ValueError:
                    continue
                digits = "".join(ch for ch in row[4] if ch.isdigit())
                memory_kb = int(digits) if digits else 0
                processes.append(ProcessInfo(pid, memory_kb))
            log.debug("tasklist weixin processes=%d", len(processes))
        except Exception as e:
            log.debug("tasklist fallback failed: %r", e)
    if not processes:
        # 3) WMI 兜底：进程以高完整性运行（如微信自动更新后以管理员身份
        #    重启）时，中等完整性的打包版调用快照/tasklist 可能看不到它；
        #    WMI 服务以 SYSTEM 身份查询，不受此限制。
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            ps = ("$ErrorActionPreference='SilentlyContinue';"
                  "Get-CimInstance Win32_Process -Filter \"Name='Weixin.exe'\" "
                  "| ForEach-Object { \"$($_.ProcessId),$($_.WorkingSetSize)\" }")
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, text=True, errors="replace",
                creationflags=creationflags, timeout=8)
            for line in (r.stdout or "").splitlines():
                parts = line.strip().split(",")
                if len(parts) == 2 and parts[0].strip().isdigit():
                    try:
                        mem = int(parts[1].strip() or 0)
                    except ValueError:
                        mem = 0
                    processes.append(ProcessInfo(int(parts[0]), mem // 1024))
            log.debug("WMI weixin processes=%d", len(processes))
        except Exception as e:
            log.debug("WMI fallback failed: %r", e)
    processes.sort(key=lambda item: item.memory_kb, reverse=True)
    return processes


def _process_name_by_pid(pid: int) -> str:
    """查一个 PID 的进程名（用 QueryFullProcessImageNameW）。"""
    try:
        handle = _K32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(260)
            size = wt.DWORD(260)
            if _K32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value.split("\\")[-1]
        finally:
            _K32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def _process_memory_kb(pid: int) -> int:
    """查一个 PID 的内存占用（KB）。"""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = _K32.OpenProcess(
            PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not handle:
            return 0
        try:
            import ctypes.wintypes as wt
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wt.DWORD),
                    ("PageFaults", ctypes.c_ulonglong),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPool", ctypes.c_size_t),
                    ("QuotaPagedPool", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPool", ctypes.c_size_t),
                    ("QuotaNonPagedPool", ctypes.c_size_t),
                    ("PagePool", ctypes.c_size_t),
                    ("CacheWorkingSet", ctypes.c_size_t),
                    ("CachePeak", ctypes.c_size_t),
                ]
            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            # 必须设 argtypes：否则 64 位 HANDLE 会被按 32 位 int 传，
            # GetProcessMemoryInfo 静默失败返回 0（进程排序就失效了）。
            kernel32.GetProcessMemoryInfo.argtypes = (
                wt.HANDLE, ctypes.c_void_p, wt.DWORD)
            kernel32.GetProcessMemoryInfo.restype = wt.BOOL
            if kernel32.GetProcessMemoryInfo(handle, ctypes.byref(pmc), ctypes.sizeof(pmc)):
                return int(pmc.WorkingSetSize // 1024)
        finally:
            _K32.CloseHandle(handle)
    except Exception:
        pass
    return 0


def _visible_window_pids() -> set[int]:
    if not IS_WINDOWS:
        return set()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wt.LPARAM)
    user32.EnumWindows.restype = wt.BOOL
    user32.IsWindowVisible.argtypes = (wt.HWND,)
    user32.IsWindowVisible.restype = wt.BOOL
    user32.GetWindowTextLengthW.argtypes = (wt.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    pids: set[int] = set()

    @callback_type
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            pids.add(pid.value)
        return True

    user32.EnumWindows(callback, 0)
    return pids


def _process_path(pid: int) -> str:
    if not IS_WINDOWS:
        return ""
    handle = _K32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wt.DWORD(len(buffer))
        if _K32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
    finally:
        _K32.CloseHandle(handle)
    return ""


def find_main_weixin_pid() -> ProcessInfo | None:
    """Prefer the process owning a visible window, then the largest one."""
    processes = list_weixin_processes()
    if not processes:
        return None
    visible = _visible_window_pids()
    for item in processes:
        if item.pid in visible:
            return ProcessInfo(item.pid, item.memory_kb, _process_path(item.pid))
    item = processes[0]
    return ProcessInfo(item.pid, item.memory_kb, _process_path(item.pid))


def open_process(pid: int, access: int = PROCESS_QUERY_INFORMATION | PROCESS_VM_READ):
    handle = _K32.OpenProcess(access, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        raise PermissionError(
            f"无法读取微信进程 {pid}（Win32 错误 {error}）。"
            "如遇拒绝访问，请以管理员身份运行本工具。")
    return handle


def close_process(handle) -> None:
    if handle:
        _K32.CloseHandle(handle)


def read_memory(handle, address: int, size: int) -> bytes | None:
    if size <= 0:
        return b""
    buffer = ctypes.create_string_buffer(size)
    read = ctypes.c_size_t(0)
    ok = _K32.ReadProcessMemory(
        handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(read))
    if not ok or read.value == 0:
        return None
    return buffer.raw[:read.value]


def iter_regions(handle) -> list[Region]:
    regions: list[Region] = []
    address = 0
    info = MemoryBasicInformation()
    while address < MAX_USER_ADDRESS:
        length = _K32.VirtualQueryEx(
            handle, ctypes.c_void_p(address), ctypes.byref(info),
            ctypes.sizeof(info))
        if not length:
            break
        base, size = int(info.BaseAddress), int(info.RegionSize)
        if (info.State == MEM_COMMIT and size > 0
                and not (info.Protect & (PAGE_NOACCESS | PAGE_GUARD))):
            regions.append(Region(base, size, int(info.Protect)))
        next_address = base + size
        if next_address <= address:
            break
        address = next_address
    return regions


def iter_chunks(handle, regions: list[Region], *, chunk_size: int = 2 * 1024 * 1024,
                overlap: int = 0):
    """Yield ``(absolute_base, bytes)`` chunks, optionally with a tail overlap."""
    for region in regions:
        offset = 0
        tail = b""
        while offset < region.size:
            size = min(chunk_size, region.size - offset)
            data = read_memory(handle, region.base + offset, size) or b""
            base = region.base + offset - len(tail)
            combined = tail + data
            if combined:
                yield base, combined
            if overlap and len(combined) >= overlap:
                tail = combined[-overlap:]
            else:
                tail = b""
            offset += size


def find_needle_addresses(handle, regions: list[Region], needle: bytes) -> set[int]:
    addresses: set[int] = set()
    for base, data in iter_chunks(handle, regions, overlap=max(0, len(needle) - 1)):
        position = data.find(needle)
        while position >= 0:
            addresses.add(base + position)
            position = data.find(needle, position + 1)
    return addresses


def read_u64(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 8 > len(data):
        return 0
    return int.from_bytes(data[offset:offset + 8], "little")


def start_weixin(executable: Path, timeout: float = 20.0) -> ProcessInfo | None:
    """Start WeChat if it is not already running and wait for its main process."""
    existing = find_main_weixin_pid()
    if existing:
        return existing
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(executable)], cwd=str(executable.parent),
                     creationflags=creationflags)
    deadline = time.time() + timeout
    while time.time() < deadline:
        process = find_main_weixin_pid()
        if process and process.memory_kb > 10_000:
            return process
        time.sleep(0.5)
    return find_main_weixin_pid()
