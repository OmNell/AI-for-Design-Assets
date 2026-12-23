"""单进程内共享的上传流量预算。异步等待不持有数据库、NAS 或认证锁。"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.errors import AppError

MIB = 1024 * 1024


class UploadPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["eco", "balanced", "performance", "custom"] = "custom"
    limit_mib: int = Field(default=0, ge=0, le=10240, strict=True)
    adaptive: bool = False
    recover: int = Field(default=50, ge=5, le=85)
    busy: int = Field(default=70, ge=20, le=90)
    high: int = Field(default=85, ge=30, le=95)
    critical: int = Field(default=95, ge=40, le=100)

    @model_validator(mode="after")
    def validate_levels(self) -> UploadPolicy:
        if not self.recover < self.busy < self.high < self.critical:
            raise ValueError("恢复、降速、高负载、保护阈值须依次递增")
        return self


@dataclass
class ActiveTransfer:
    chunk_bytes: int
    parallel_files: int
    file_count: int
    total_bytes: int
    received: int
    remaining: int
    reading: int = 0
    heartbeat: float = 0.0


class UploadBudget:
    def __init__(self) -> None:
        self.policy = UploadPolicy()
        self._lock = threading.Lock()
        self._next = 0.0
        self.level = 0

    def configure(self, policy: UploadPolicy) -> None:
        with self._lock:
            if policy != self.policy:
                self.policy = policy
                self.level = 0
                self._next = 0.0

    @property
    def limit(self) -> float:
        configured = self.policy.limit_mib
        if not self.level:
            return configured
        return min((configured or 80) * (0.75, 0.4, 0.15)[self.level-1], (60, 30, 10)[self.level-1])

    def parallel(self, transfer: ActiveTransfer) -> int:
        return max(1, min(transfer.parallel_files - self.level, (128 * MIB) // transfer.chunk_bytes))

    def reserve(self, size: int, now: float) -> float:
        with self._lock:
            rate = self.limit
            if not rate:
                return 0
            self._next = max(now, self._next) + size / (rate * MIB)
            return self._next - now

    @asynccontextmanager
    async def receiving(self, transfer: ActiveTransfer, valid: Callable[[], bool]) -> AsyncIterator[None]:
        while True:
            if not valid():
                raise AppError("batch_not_uploading", "上传已经暂停或结束", 409)
            with self._lock:
                if transfer.reading < self.parallel(transfer):
                    transfer.reading += 1
                    break
            await asyncio.sleep(0.2)
        try:
            yield
        finally:
            with self._lock:
                transfer.reading -= 1

    async def paced(self, blocks: AsyncIterator[bytes], transfer: ActiveTransfer, valid: Callable[[], bool],
                    maximum: int) -> AsyncIterator[bytes]:
        pending = total = 0
        async for block in blocks:
            total += len(block)
            if total > maximum:
                raise AppError("chunk_too_large", "分片超过配置大小", 413)
            if not valid():
                raise AppError("batch_not_uploading", "上传已经暂停或结束", 409)
            if block:
                transfer.heartbeat = time.monotonic()
            if self.limit:
                pending += len(block)
                # 以约 50 毫秒为粒度合并小块，限制单次预约，设置变更和取消能迅速生效。
                while pending and (not block or pending >= self.limit * MIB / 20):
                    size = min(pending, max(1, int(self.limit * MIB / 20)))
                    delay = self.reserve(size, time.monotonic())
                    pending -= size
                    if not delay:
                        pending = 0
                        break
                    end = time.monotonic() + delay
                    while delay > 0:
                        transfer.heartbeat = time.monotonic()
                        await asyncio.sleep(min(delay, 0.25))
                        if not valid():
                            raise AppError("batch_not_uploading", "上传已经暂停或结束", 409)
                        delay = end - time.monotonic()
            yield block
        if pending:
            # 兼容没有尾部空块的 ASGI 流。
            await asyncio.sleep(self.reserve(pending, time.monotonic()))
