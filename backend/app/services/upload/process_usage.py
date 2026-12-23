"""无 psutil 时按需读取资源快照。已有巡检线程持有一个实例，进程 CPU 以单核为 100%。"""
from __future__ import annotations

import ctypes as ct
import os
import time
from contextlib import suppress
from pathlib import Path
from sys import platform

_PROC = Path("/proc")


class _ProcessCounters(ct.Structure):
    # PROCESS_MEMORY_COUNTERS。两个 DWORD 后面是八个随平台位数变化的 SIZE_T。
    _fields_ = [
        ("cb", ct.c_uint32), ("PageFaultCount", ct.c_uint32),
        ("PeakWorkingSetSize", ct.c_size_t), ("WorkingSetSize", ct.c_size_t),
        ("other", ct.c_size_t * 6),
    ]


class _MemoryStatus(ct.Structure):
    _fields_ = [("dwLength", ct.c_uint32), ("dwMemoryLoad", ct.c_uint32), ("other", ct.c_uint64 * 7)]


class ProcessUsage:
    def __init__(self) -> None:
        self._process: tuple[float, float] | None = None
        self._system: tuple[int, int] | None = None
        self._kernel = self._psapi = None
        if platform == "win32":
            with suppress(OSError, AttributeError):
                self._kernel = ct.WinDLL("kernel32")
                self._kernel.GetCurrentProcess.restype = ct.c_void_p
                self._psapi = ct.WinDLL("psapi")

    def _rss(self) -> int | None:
        if platform == "linux":
            pages = int((_PROC / "self/statm").read_text().split()[1])
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages >= 0 and page_size > 0:
                return pages * page_size
        elif self._psapi is not None:
            counters = _ProcessCounters(ct.sizeof(_ProcessCounters))
            handle = ct.c_void_p(self._kernel.GetCurrentProcess())
            if self._psapi.GetProcessMemoryInfo(handle, ct.byref(counters), counters.cb):
                return counters.WorkingSetSize
        return None

    def _ticks(self) -> tuple[int, int] | None:
        if platform == "linux":
            with (_PROC / "stat").open() as stream:
                fields = stream.readline().split()
            # guest 和 guest_nice 已包含在 user、nice 中，iowait 算作空闲。
            if len(fields) >= 5 and fields[0] == "cpu":
                ticks = list(map(int, fields[1:9]))
                if min(ticks) >= 0:
                    return sum(ticks), sum(ticks[3:5])
        elif self._kernel is not None:
            idle, kernel, user = ct.c_uint64(), ct.c_uint64(), ct.c_uint64()
            if self._kernel.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user)):
                # Windows 的内核时间已包含空闲时间。
                return kernel.value + user.value, idle.value
        return None

    def _memory(self) -> float | None:
        if platform == "linux":
            lines = (_PROC / "meminfo").read_text().splitlines()
            values = {k: int(v.split()[0]) for k, _, v in (line.partition(":") for line in lines)
                      if k in {"MemTotal", "MemAvailable"}}
            total, available = values["MemTotal"], values["MemAvailable"]
            if total > 0 and 0 <= available <= total:
                return round((total - available) * 100 / total, 1)
        elif self._kernel is not None:
            status = _MemoryStatus(ct.sizeof(_MemoryStatus))
            if self._kernel.GlobalMemoryStatusEx(ct.byref(status)) and status.dwMemoryLoad <= 100:
                return float(status.dwMemoryLoad)
        return None

    def read(self, now: float, *, system: bool) -> tuple[float | None, float | None, float | None, int | None]:
        cpu = memory = process = rss = None
        previous, self._process = self._process, None
        with suppress(OSError):
            used = time.process_time()
            self._process = (now, used)
            if previous and now > previous[0] and used >= previous[1]:
                process = round((used - previous[1]) * 100 / (now - previous[0]), 1)
        with suppress(OSError, AttributeError, ValueError, IndexError):
            rss = self._rss()

        old, self._system = self._system, None
        if system:
            with suppress(OSError, AttributeError, ValueError):
                self._system = self._ticks()
                if old and self._system:
                    total = self._system[0] - old[0]
                    idle = self._system[1] - old[1]
                    if total > 0 and 0 <= idle <= total:
                        cpu = round((total - idle) * 100 / total, 1)
            with suppress(OSError, AttributeError, ValueError, KeyError, IndexError):
                memory = self._memory()
        return cpu, memory, process, rss
