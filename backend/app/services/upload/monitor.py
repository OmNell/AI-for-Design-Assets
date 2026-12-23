"""复用上传巡检线程采样。容器仅报告 cgroup 的用量，不推断 Windows 宿主机负载。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
import os
from pathlib import Path
import sys
import time

from .process_usage import ProcessUsage
from .resources import UploadBudget

try:
    import psutil
except (ImportError, OSError):
    psutil = None


@dataclass(frozen=True)
class Sample:
    cpu: float | None = None
    memory: float | None = None
    process_cpu: float | None = None
    process_rss: int | None = None


class Sampler:
    def __init__(self, root: Path = Path("/sys/fs/cgroup")) -> None:
        self.root = root
        self.container = sys.platform == "linux" and (
            Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()
            or bool(os.getenv("container") or os.getenv("KUBERNETES_SERVICE_HOST")))
        self.previous: tuple[float, int, float] | None = None
        self.process = None
        self.native = ProcessUsage() if psutil is None else None

    def cgroup(self, now: float) -> tuple[float | None, float | None]:
        # 没有可读上限的内存及没有可信 CPU 分母的环境仅显示进程指标。
        cpu = memory = None
        try:
            cap = int((self.root / "memory.max").read_text())
            memory = round(int((self.root / "memory.current").read_text()) * 100 / cap, 1)
        except (OSError, ValueError, ZeroDivisionError):
            pass
        try:
            usage = int(dict(line.split() for line in (self.root / "cpu.stat").read_text().splitlines())["usage_usec"])
            quota, period = (self.root / "cpu.max").read_text().split()
            cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
            if quota != "max":
                capacity = int(quota) / int(period)
                cores = min(capacity, cores) if cores else capacity
            old = self.previous
            if cores and cores > 0:
                self.previous = (now, usage, cores)
                if old and old[2] == cores and now > old[0] and usage >= old[1]:
                    cpu = min(100., round((usage - old[1]) / (now - old[0]) / cores / 10000, 1))
        except (OSError, ValueError, KeyError, ZeroDivisionError):
            self.previous = None
        return cpu, memory

    def read(self, now: float) -> Sample:
        if self.native is not None:
            cpu, memory, usage, rss = self.native.read(now, system=not self.container)
            if self.container:
                cpu, memory = self.cgroup(now)
            return Sample(cpu, memory, usage, rss)
        first = self.process is None
        if first:
            self.process = psutil.Process()
        if self.container:
            cpu, memory = self.cgroup(now)
        else:
            cpu, memory = psutil.cpu_percent(), psutil.virtual_memory().percent
            if first:
                cpu = None
        process_cpu = self.process.cpu_percent()
        return Sample(cpu, memory, None if first else process_cpu, self.process.memory_info().rss)


class Monitor:
    def __init__(self, budget: UploadBudget) -> None:
        self.budget = budget
        self.sampler = Sampler()
        self.last = Sample()
        self.sampled_at = 0.0
        self.last_adjustment = 0.0
        self.policy = budget.policy
        self.history: list[float] = []
        self._bytes = 0
        self.bytes_per_second = 0

    def tick(self, confirmed: int) -> None:
        now = time.monotonic()
        elapsed = now - self.sampled_at
        if self.sampled_at and elapsed > 0:
            self.bytes_per_second = max(0, round((confirmed - self._bytes) / elapsed))
        self.sampled_at, self._bytes = now, confirmed
        try:
            self.last = self.sampler.read(now)
        except Exception:
            # 采样失败不可阻塞上传，也不可延续过期保护等级。
            self.last = Sample()
            self.sampler.previous = None
            self.sampler.process = None
        self.adjust(self.last.cpu, now)

    def adjust(self, cpu: float | None, now: float) -> None:
        with self.budget._lock:
            policy = self.budget.policy
            if self.policy != policy:
                self.history.clear()
                self.policy = policy
            if not policy.adaptive or cpu is None or not math.isfinite(cpu) or not 0 <= cpu <= 100:
                self.history.clear()
                self.budget.level = 0
                return
            self.history = [*self.history[-2:], cpu]
            if len(self.history) < 3 or now - self.last_adjustment < 9:
                return
            current = self.budget.level
            target = sum(min(self.history) >= limit for limit in (policy.busy, policy.high, policy.critical))
            if target > current:
                self.budget.level = target
            elif current and max(self.history) < policy.recover:
                self.budget.level -= 1
            else:
                return
            self.last_adjustment = now

    def report(self) -> dict:
        return {**asdict(self.last), "scope": "container" if self.sampler.container else "system",
                "level": self.budget.level, "limit_mib": self.budget.limit, "mode": self.budget.policy.mode,
                "adaptive": self.budget.policy.adaptive, "bytes_per_second": self.bytes_per_second}
