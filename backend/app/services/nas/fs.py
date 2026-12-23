"""NAS 接口、流式文件句柄及会话生命周期。"""
from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, replace
from typing import BinaryIO, Callable, Mapping, Protocol, TypeVar

from .errors import NasNotFound, NasOffsetMismatch, NasPermissionDenied, NasUnavailable, translate
from .paths import Access, NasPaths, Region

T = TypeVar("T")


@dataclass(frozen=True)
class NasStat:
    size: int
    is_dir: bool
    mtime: float
    # 文件身份和高精度时间仅用于判断是否可继续累计 SHA-256。无可靠标识时回读。
    version: tuple[int, ...] | None = None


class NasFs(Protocol):
    def list(self, path: str) -> list[str]: ...
    def stat(self, path: str) -> NasStat: ...
    def stat_optional(self, path: str) -> NasStat | None: ...
    def append_chunk(self, path: str, offset: int, data: bytes | bytearray, *,
                     restore_parent: Callable[[], bool] | None = None) -> tuple[NasStat | None, NasStat]: ...
    def exists(self, path: str) -> bool: ...
    def open_read(self, path: str, offset: int = 0) -> BinaryIO: ...
    def open_write(self, path: str, append: bool = False) -> BinaryIO: ...
    def mkdir(self, path: str, recursive: bool = False) -> None: ...
    def rename(self, source: str, target: str) -> None: ...
    def check_write_directory(self, path: str) -> None: ...
    def replace(self, source: str, target: str) -> None: ...
    def unlink(self, path: str) -> None: ...
    def rmdir(self, path: str) -> None: ...
    def delete(self, path: str, recursive: bool = False) -> None: ...
    def close(self) -> None: ...


class NasStream(io.BufferedIOBase):
    """流操作也统一异常；不重试已开始的写入，避免重复追加。"""
    def __init__(self, owner: BaseFs, stream: BinaryIO) -> None:
        self.owner = owner
        self.stream = stream
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def read(self, size: int = -1) -> bytes:
        return self.owner._run(lambda: self.stream.read(size))

    def write(self, data: bytes) -> int:
        return self.owner._run(lambda: self.stream.write(data))

    def seek(self, offset: int, whence: int = 0) -> int:
        return self.owner._run(lambda: self.stream.seek(offset, whence))

    def truncate(self, size: int | None = None) -> int:
        return self.owner._run(lambda: self.stream.truncate(size))

    def tell(self) -> int:
        return self.owner._run(self.stream.tell)

    def flush(self) -> None:
        if not self._closed:
            self.owner._run(self.stream.flush)

    def readable(self) -> bool:
        return self.stream.readable()

    def writable(self) -> bool:
        return self.stream.writable()

    def seekable(self) -> bool:
        return self.stream.seekable()

    def close(self) -> None:
        with self.owner._lock:
            if self._closed:
                return
            try:
                self.stream.close()
            except Exception as error:
                raise translate(error) from None
            finally:
                self._closed = True
                self.owner._streams.discard(self)
                self.owner._last_used = time.monotonic()


class BaseFs:
    def __init__(self, paths: NasPaths, permissions: Mapping[Region, Access] | None = None) -> None:
        self.paths = paths
        self.permissions = {Region(region): Access(access) for region, access in permissions.items()} if permissions is not None else None
        self._lock = threading.RLock()
        self._closed = False
        self._streams: set[NasStream] = set()
        self._last_used = time.monotonic()

    def _run(self, action: Callable[[], T]) -> T:
        with self._lock:
            if self._closed:
                raise NasUnavailable("NAS 会话已关闭，请重新登录")
            self._last_used = time.monotonic()
            try:
                return action()
            except Exception as error:
                raise translate(error) from None
            finally:
                self._last_used = time.monotonic()

    def touch(self) -> None:
        self._run(lambda: None)

    def expire(self, idle_seconds: float) -> bool:
        with self._lock:
            if self._closed:
                return True
            if not self._streams and time.monotonic() - self._last_used > idle_seconds:
                self.close()
                return True
            return False

    def _check(self, path: str, write: bool = False, destructive: bool = False) -> str:
        path = self.paths.check(path, self.permissions, write)
        if destructive and path == self.paths.root(self.paths.region(path)):
            raise NasPermissionDenied("禁止删除或改名区域根目录")
        return path

    def _call(self, action: Callable[[], T], retry: bool = False) -> T:
        return action()

    def list(self, path: str) -> list[str]:
        return self._run(lambda: self._call(lambda: sorted(self._list(self._check(path))), retry=True))

    def stat(self, path: str) -> NasStat:
        return self._run(lambda: self._call(lambda: self._stat(self._check(path)), retry=True))

    def stat_optional(self, path: str) -> NasStat | None:
        try:
            return self.stat(path)
        except NasNotFound:
            return None

    def exists(self, path: str) -> bool:
        return self.stat_optional(path) is not None

    @staticmethod
    def _validate_offset(before: NasStat | None, offset: int) -> None:
        if (before and before.is_dir) or (before.size if before else 0) != offset:
            raise NasOffsetMismatch("NAS 文件偏移已变化，请重新核对上传进度")

    def _open_for_append(self, path: str, offset: int) -> tuple[NasStat | None, BinaryIO]:
        before = self.stat_optional(path)
        self._validate_offset(before, offset)
        return before, self.open_write(path, append=True)

    def _written_stat(self, stream: BinaryIO) -> NasStat | None:
        """从当前写句柄获取版本。无法核对时不复用增量指纹。"""
        return None

    def append_chunk(self, path: str, offset: int, data: bytes | bytearray, *,
                     restore_parent: Callable[[], bool] | None = None) -> tuple[NasStat | None, NasStat]:
        """单次追加。文件句柄限于当前分片，发生异常不自动重放写请求。"""
        try:
            before, target = self._open_for_append(path, offset)
        except NasNotFound:
            if offset != 0 or restore_parent is None or not restore_parent():
                raise
            before, target = self._open_for_append(path, offset)
        with target:
            # 再核对一次打开文件时的实际尾部，防止检查后文件被截断或替换。
            if target.tell() != offset:
                raise NasOffsetMismatch("打开文件时 NAS 偏移已变化")
            if data and target.write(data) != len(data):
                raise NasUnavailable("NAS 分片写入不完整，请按偏移重试")
            written = None
            if data and isinstance(target, NasStream):
                target.flush()
                written = self._run(lambda: self._written_stat(target.stream))
        # 关闭句柄后重新校验完整路径，确认实际落盘长度和版本。
        after = self.stat(path)
        if after.is_dir or after.size != offset + len(data):
            raise NasUnavailable("追加后 NAS 文件长度异常，请重新核对上传进度")
        if before and before.version and after.version and before.version[:2] != after.version[:2]:
            raise NasUnavailable("追加期间 NAS 文件已被替换")
        # 不能把关闭后路径指向的新文件版本与本次写入的摘要绑定。
        if not written or not written.version or written.version != after.version or written.size != after.size:
            after = replace(after, version=None)
        return before, after

    def _open(self, path: str, mode: str, offset: int = 0) -> BinaryIO:
        def action() -> BinaryIO:
            checked = self._check(path, write=mode != "rb")
            # 仅建立句柄前可做重连；seek/读写失败不能自动重放。
            raw = self._call(lambda: self._open_raw(checked, mode), retry=mode == "rb")
            try:
                if offset:
                    raw.seek(offset)
                result = NasStream(self, raw)
                self._streams.add(result)
                return result
            except Exception:
                raw.close()
                raise
        return self._run(action)

    def open_read(self, path: str, offset: int = 0) -> BinaryIO:
        if offset < 0:
            raise ValueError("读取偏移不能小于零")
        return self._open(path, "rb", offset)

    def open_write(self, path: str, append: bool = False) -> BinaryIO:
        return self._open(path, "ab" if append else "wb")

    def mkdir(self, path: str, recursive: bool = False) -> None:
        self._run(lambda: self._call(lambda: self._mkdir(self._check(path, True), recursive)))

    def rename(self, source: str, target: str) -> None:
        def action() -> None:
            src = self._check(source, True, True)
            dst = self._check(target, True, True)
            self._call(lambda: self._rename(src, dst))
        self._run(action)

    def check_write_directory(self, path: str) -> None:
        self._run(lambda: self._call(lambda: self._check_write_directory(self._check(path, True))))

    def replace(self, source: str, target: str) -> None:
        def action() -> None:
            src = self._check(source, True, True)
            dst = self._check(target, True, True)
            self._call(lambda: self._replace(src, dst))
        self._run(action)

    def _check_write_directory(self, path: str) -> None:
        if not self._stat(path).is_dir:
            raise NasPermissionDenied("正式目录位置不是目录")

    def _replace(self, source: str, target: str) -> None:
        raise NotImplementedError

    def unlink(self, path: str) -> None:
        self._run(lambda: self._call(lambda: self._unlink(self._check(path, True, True))))

    def rmdir(self, path: str) -> None:
        self._run(lambda: self._call(lambda: self._rmdir(self._check(path, True, True))))

    def delete(self, path: str, recursive: bool = False) -> None:
        # 删除与 rename 不自动重放；服务端是否已提交可能不确定。
        self._run(lambda: self._call(lambda: self._delete(self._check(path, True, True), recursive)))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            failed = False
            try:
                for stream in tuple(self._streams):
                    try:
                        stream.close()
                    except Exception:
                        failed = True
                self._close_backend()
            except Exception:
                failed = True
            finally:
                self._closed = True
            if failed:
                raise NasUnavailable("NAS 会话清理失败，连接已作废")

    def _list(self, path: str) -> list[str]:
        raise NotImplementedError

    def _stat(self, path: str) -> NasStat:
        raise NotImplementedError

    def _open_raw(self, path: str, mode: str) -> BinaryIO:
        raise NotImplementedError

    def _mkdir(self, path: str, recursive: bool) -> None:
        raise NotImplementedError

    def _rename(self, source: str, target: str) -> None:
        raise NotImplementedError

    def _unlink(self, path: str) -> None:
        raise NotImplementedError

    def _rmdir(self, path: str) -> None:
        raise NotImplementedError

    def _delete(self, path: str, recursive: bool) -> None:
        raise NotImplementedError

    def _close_backend(self) -> None:
        pass
