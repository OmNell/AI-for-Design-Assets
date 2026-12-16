"""一次性 ZIP 下载。只在当前应用进程保存短时任务，始终以发起人的 NAS 身份读取。"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import PurePosixPath
import secrets
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING, BinaryIO, Callable, Iterator
from unicodedata import normalize
from zipfile import ZIP64_LIMIT, ZIP_STORED, ZipFile

from sqlalchemy import select

from app.db.models import CatalogFile
from app.errors import AppError
from app.schemas.download_bundle import BundleProgress, BundleRequest, NasBundle, ProjectBundle, SelectedBundle
from app.services.auth.service import LoginContext
from app.services.nas import safe_join
from app.services.nas.errors import NasError
from app.services.oplog import OplogService
from app.services.preflight import PROCESS_FOLDER, standard_folders, system_path_problem
from .media import public_error, read_chunks

if TYPE_CHECKING:
    from app.services.nas_browser import NasBrowser
    from . import CatalogService


class _Output:
    """不可寻址的写端，zipfile 自动使用数据描述符，按块交给 ASGI。"""
    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, part: bytes) -> int:
        self.data.extend(part)
        return len(part)

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        result = bytes(self.data)
        self.data.clear()
        return result


@dataclass(frozen=True)
class _Member:
    path: str
    file_id: int | None = None
    digest: str | None = None


@dataclass
class _Task:
    owner: int
    progress: BundleProgress
    members: list[_Member]
    folders: list[str]
    name: str
    project_root: str | None
    project_id: int | None = None
    expires: float = field(default_factory=lambda: monotonic() + 120)
    file_ids: list[int] = field(default_factory=list)
    nas_deliveries: list[Callable[[bool], None]] = field(default_factory=list)


class DownloadBundles:
    def __init__(self, catalog: CatalogService) -> None:
        self.catalog = catalog
        self._lock = Lock()
        self._tasks: dict[str, _Task] = {}

    def _cleanup(self) -> None:
        now = monotonic()
        for token, task in list(self._tasks.items()):
            if task.expires <= now:
                del self._tasks[token]

    def _project(self, body: ProjectBundle | SelectedBundle, login: LoginContext, host: str) -> _Task:
        with self.catalog.auth.database.session() as session:
            self.catalog.media._check_login(session, login)
            project = self.catalog.load_project(session, body.project_id)
        roots = self.catalog.authorize_project(project, login, host)
        selected = set(body.file_ids) if isinstance(body, SelectedBundle) else None
        folder = safe_join(project.folder_name)
        members = []
        # 旧项目可能已登记与新增标准目录同名的文件，导出时保留该文件。
        folders = standard_folders(roots) if selected is None else []
        with self.catalog.auth.database.session() as session:
            query = select(CatalogFile.id, CatalogFile.rel_path, CatalogFile.fingerprint).where(
                CatalogFile.project_id == project.id, CatalogFile.status == "active").order_by(CatalogFile.rel_path)
            for file_id, relative, digest in session.execute(query):
                if selected is not None and file_id not in selected:
                    continue
                path = safe_join(relative)
                if path == PROCESS_FOLDER:
                    folders = [name for name in folders if name != path]
                elif system_path_problem(path, is_dir=False):
                    raise AppError("invalid_member", "项目含非正式文件，请刷新项目清单", 409)
                members.append(_Member(safe_join(folder, path), file_id, digest))
        if selected is not None and len(members) != len(selected):
            raise AppError("asset_changed", "所选文件不属于当前项目或已变更，请刷新重选", 409)
        if not members:
            raise AppError("empty_bundle", "项目暂无可下载的正式文件", 409)
        folders = [safe_join(folder, sub) for sub in folders]
        name = folder + ("-所选文件" if selected is not None else "") + ".zip"
        progress = BundleProgress(token=secrets.token_urlsafe(24), total=len(members))
        return _Task(login.session_id, progress, members, folders, name, project.current_path, project.id)

    def create(self, body: BundleRequest, login: LoginContext, host: str, browser: NasBrowser) -> BundleProgress:
        """申请操作单独记录，不把凭据、工作目录路径或未验证的项目编号写入项目日志。"""
        try:
            progress = self._prepare(body, login, host, browser)
        except (AppError, NasError) as error:
            with self.catalog.auth.database.session() as session:
                OplogService(session).write(login.user.id, ",".join(login.user.roles), "申请打包下载", "download_bundle",
                    None, None, {"kind": body.kind, "outcome": public_error(error)[0]}, "失败", host)
            raise
        project = None if isinstance(body, NasBundle) else str(body.project_id)
        with self.catalog.auth.database.session() as session:
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "申请打包下载",
                "project" if project else "download_bundle", project, None,
                {"kind": body.kind, "files": progress.total}, "已受理", host)
        return progress

    def _prepare(self, body: BundleRequest, login: LoginContext, host: str, browser: NasBrowser) -> BundleProgress:
        if isinstance(body, NasBundle):
            root = browser.root(login)
            members = [_Member(root.checked(path)) for path in dict.fromkeys(body.paths)]
            progress = BundleProgress(token=secrets.token_urlsafe(24), total=len(members))
            task = _Task(login.session_id, progress, members, [], "NAS-所选文件.zip", None)
        else:
            task = self._project(body, login, host)

        # ZIP 中的路径在不区分大小写的 Windows 文件系统上也不能互相覆盖。
        paths = {normalize("NFC", item.path).casefold() for item in task.members}
        if len(paths) != len(task.members) or any(
            str(parent) in paths for path in paths for parent in PurePosixPath(path).parents
        ):
            raise AppError("duplicate_path", "存在同路径重名文件，请分开下载", 409)
        with self._lock:
            self._cleanup()
            for token, active in list(self._tasks.items()):
                if active.owner != login.session_id:
                    continue
                if active.progress.status == "sending":
                    raise AppError("bundle_busy", "本次登录已有 ZIP 正在下载，请等待完成", 409)
                if active.progress.status == "pending":
                    del self._tasks[token]
            if sum(bool(t.members) for t in self._tasks.values()) >= 128:
                raise AppError("bundle_busy", "正在打包的任务较多，请稍后重试", 503)
            self._tasks[task.progress.token] = task
            return task.progress.model_copy()

    def _lookup(self, token: str, login: LoginContext) -> _Task:
        self._cleanup()
        task = self._tasks.get(token)
        if not task or task.owner != login.session_id:
            raise AppError("bundle_not_found", "下载任务不存在或已过期，请重新发起下载", 404)
        return task

    def status(self, token: str, login: LoginContext) -> BundleProgress:
        with self._lock:
            return self._lookup(token, login).progress.model_copy()

    def claim(self, token: str, login: LoginContext) -> _Task:
        with self._lock:
            task = self._lookup(token, login)
            if task.progress.status != "pending":
                raise AppError("bundle_used", "下载地址已使用，请重新发起下载", 409)
            task.progress.status = "sending"
            task.expires = float("inf")
            return task

    def finish(self, task: _Task, sent: bool, message: str | None = None) -> None:
        with self._lock:
            task.expires = monotonic() + 300
            task.members.clear()
            task.folders.clear()
            progress = task.progress
            if not sent:
                progress.status = "failed"
                progress.message = message or progress.message or "ZIP 下载已中断，请重新下载"
            elif progress.failed:
                progress.status = "partial"
                progress.message = f"{progress.failed} 个文件未打包，请查看 ZIP 根目录中的下载未完成说明"
            else:
                progress.status = "sent"
        # 直到 ZIP 中央目录发出才能认定文件可用。连接中断则全部按中断记录。
        if task.file_ids:
            self.catalog.media.bundle_delivered(task.owner, task.file_ids, progress.token, sent)
            task.file_ids.clear()
        with ExitStack() as delivery:
            for record in task.nas_deliveries:
                delivery.callback(record, sent)
            task.nas_deliveries.clear()

    def _open(self, stack: ExitStack, task: _Task, member: _Member, login: LoginContext, host: str,
              browser: NasBrowser) -> tuple[BinaryIO, int]:
        token = task.progress.token
        file_id = member.file_id
        try:
            if file_id is None:
                item, stream = stack.enter_context(browser.open(login, member.path))
                with self.catalog.auth.database.session() as session:
                    self.catalog.auth.features.require(session, "nas.browse", business=True)
                record_id = browser.audit.start(login, item, host, token, resume=False)
                task.nas_deliveries.append(lambda sent: browser.audit.delivered(
                    record_id, item.size, 0, item.size if sent else 0, sent))
                return stream, item.size
            media = self.catalog.media
            asset = stack.enter_context(media.open(file_id, login, host, feature="catalog.download", bundle=True))
            ref = asset.reference
            if asset.warning:
                raise AppError("content_changed", "内容与入库指纹不符，请在文件页单独核对", 409)
            if (ref.project.current_path != task.project_root or asset.digest != member.digest or
                    safe_join(ref.project.folder_name, ref.file.rel_path) != member.path):
                raise AppError("asset_changed", "项目内容已更新，请刷新重试", 409)
            media.record(login, "download", file_id, host, "allowed", token)
            task.file_ids.append(file_id)
            return asset.stream, asset.size
        except (NasError, AppError) as error:
            reason = public_error(error)[0]
            if file_id is None:
                browser.audit.record(login, "nas_download", host, None, reason, token)
            else:
                self.catalog.media.record(login, "download", file_id, host, reason, token)
            raise

    def stream(self, task: _Task, login: LoginContext, host: str, browser: NasBrowser) -> Iterator[bytes]:
        if task.project_id is not None:
            with self.catalog.auth.database.session() as session:
                project = self.catalog.load_project(session, task.project_id)
            if project.current_path != task.project_root:
                raise AppError("asset_changed", "项目位置已更新，请刷新重试", 409)
            self.catalog.authorize_project(project, login, host)
        output = _Output()
        skipped: list[str] = []
        with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=True) as archive:
            for member in task.members:
                with ExitStack() as stack:
                    try:
                        stream, size = self._open(stack, task, member, login, host, browser)
                    except (NasError, AppError) as error:
                        code, message = public_error(error)
                        if code not in {"file_missing", "file_deleted", "file_not_found", "file_overwritten",
                                        "asset_changed", "content_changed", "nas_permission_denied", "file_unstable"}:
                            with self._lock:
                                task.progress.message = message
                            if task.file_ids or task.nas_deliveries:
                                raise OSError("无法继续打包") from None
                            raise
                        skipped.append(f"{member.path}    {message}")
                        with self._lock:
                            task.progress.failed += 1
                            task.progress.processed += 1
                        if task.progress.failed == task.progress.total:
                            raise
                        continue
                    # 未通过校验的文件连 ZIP 文件头也不写。写入开始后读失败则终止 HTTP 流，
                    # 不能写出带有“成功”中央目录的截断文件。
                    with archive.open(member.path, "w", force_zip64=size >= ZIP64_LIMIT) as dest:
                        yield output.drain()
                        try:
                            digest = sha256() if member.digest is not None else None
                            for part in read_chunks(stream, size):
                                if digest is not None:
                                    digest.update(part)
                                dest.write(part)
                                yield output.drain()
                            if stream.read(1) or (digest is not None and digest.hexdigest() != member.digest):
                                with self._lock:
                                    task.progress.message = "文件在传输时发生变化，ZIP 已中止，请刷新后重试"
                                raise OSError("文件在传输时发生变化")
                        except NasError:
                            raise OSError("NAS 传输中断") from None
                with self._lock:
                    task.progress.processed += 1
                yield output.drain()
            for folder in task.folders:
                archive.writestr(folder + "/", b"")
            if skipped:
                name = "下载未完成说明.txt"
                existing = {m.path.casefold() for m in task.members}
                while name.casefold() in existing:
                    name = "_" + name
                archive.writestr(name, ("以下文件未能打包：\r\n" + "\r\n".join(skipped)).encode("utf-8-sig"))
        yield output.drain()
