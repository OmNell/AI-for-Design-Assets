"""单实例重负载队列。上传跨 HTTP 请求持有席位，后台工作线程只尝试领取，不阻塞。"""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from app.errors import AppError


class ComputeQueue:
    def __init__(self) -> None:
        # dict 保持首次加入顺序。上传用批次 id，后台和短时校验使用私有对象。
        self._turns: dict[object, str] = {}
        self._changed = threading.Condition()
        self._local = threading.local()
        # 同步接口的等待不能耗尽 API 线程池，否则上传分片无法进来。
        self._waiters = threading.BoundedSemaphore(4)

    def request(self, ticket: object, label: str) -> bool:
        with self._changed:
            self._turns[ticket] = label
            return next(iter(self._turns)) == ticket

    def owns(self, ticket: object) -> bool:
        with self._changed:
            return next(iter(self._turns), None) == ticket

    def ahead(self, ticket: object) -> tuple[int, str | None]:
        with self._changed:
            for index, key in enumerate(self._turns):
                if key == ticket and index:
                    return index, next(iter(self._turns.values()))
            return 0, None

    def release(self, ticket: object) -> None:
        with self._changed:
            if self._turns.pop(ticket, None) is not None:
                self._changed.notify_all()

    @contextmanager
    def executing(self, ticket: object) -> Iterator[None]:
        """已领取席位的后台任务内，嵌套的指纹核验复用当前席位。"""
        if not self.owns(ticket):
            raise RuntimeError("未取得计算席位")
        self._local.ticket = ticket
        try:
            yield
        finally:
            del self._local.ticket

    @contextmanager
    def foreground(self, label: str, timeout: float = 15) -> Iterator[None]:
        """只包围短时重计算。持有账号锁、数据库事务或 NAS 连接锁时只能使用 timeout=0。"""
        if hasattr(self._local, "ticket"):
            yield
            return
        ticket = object()
        busy = AppError("compute_busy", "服务器正在处理其他项目，请稍后重试", 409)
        if not self._waiters.acquire(blocking=False):
            raise busy
        try:
            with self._changed:
                if not self.request(ticket, label) and not self._changed.wait_for(lambda: self.owns(ticket), timeout):
                    raise busy
            with self.executing(ticket):
                yield
        finally:
            self.release(ticket)
            self._waiters.release()
