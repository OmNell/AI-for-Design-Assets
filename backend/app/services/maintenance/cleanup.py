"""以管理员个人 NAS 会话预览和确认临时区清理。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta
from itertools import chain
import hashlib
from typing import Iterator

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Batch, BatchFile, CleanupPlan, Job, Oplog, PostopPlan, User, utcnow
from app.errors import AppError
from app.services.auth.service import AuthService, LoginContext
from app.services.inspection import walk
from app.services.nas import NasFs, Region, safe_join
from app.services.nas.errors import (NasDirectoryNotEmpty, NasError, NasNotFound, NasPathTypeMismatch,
                                     NasPermissionDenied, NasSessionExpired)
from app.services.nas.factory import create_paths
from app.services.oplog import OplogService
from app.services.upload.fingerprint import fingerprint
from app.services.upload.service import UploadService

TERMINAL = {"已入库", "已终止", "已撤回"}


@dataclass
class CleanupResult:
    deleted_files: int = 0
    deleted_directories: int = 0
    root_removed: bool | None = None
    verified_absent: bool = False
    remaining_files: int | None = None
    remaining_directories: int | None = None


class CleanupService:
    def __init__(self, auth: AuthService) -> None:
        self.auth, self.paths = auth, create_paths(auth.config)

    def _actor(self, session: Session, login: LoginContext) -> NasFs:
        UploadService._check_login(session, login)
        user = session.get(User, login.user.id)
        if user is None or not user.enabled or "admin" not in user.roles:
            raise AppError("forbidden", "只有管理员可以清理临时区", 403)
        return self.auth.pool.get(login.session_id)

    @staticmethod
    def _busy(session: Session, target: str, batch: Batch | None) -> bool:
        if batch is not None:
            if batch.status not in TERMINAL or batch.lock_active:
                return True
            if session.scalar(select(Job.id).where(Job.status.in_(("queued", "running")),
                    func.json_extract(Job.payload, "$.batch_id") == batch.id).limit(1)) is not None:
                return True
        for plan, owner in session.execute(select(PostopPlan, Batch).join(Batch)):
            if batch is not None and owner.status in TERMINAL and not owner.lock_active:
                continue
            if any(ref["region"] == "temp" and (ref["path"] == target or ref["path"].startswith(target + "/"))
                   for ref in plan.sources.values()):
                return True
        return False

    @staticmethod
    def _key(path: str) -> str:
        return hashlib.sha256(path.encode()).hexdigest()

    @staticmethod
    def _batches(session: Session) -> dict[str, Batch]:
        return {row.batch_no.casefold(): row for row in session.scalars(select(Batch).where(Batch.temp_path != ""))}

    def _targets(self, session: Session, fs: NasFs) -> Iterator[tuple[str, Batch | None]]:
        roots = self._batches(session)
        base = self.paths.root(Region.TEMP)
        for name in fs.list(base):
            relative = safe_join(name)
            batch = roots.get(relative.casefold())
            if batch and relative == batch.batch_no:
                yield relative, batch
            elif batch is None:
                # 未登记目录中的每个文件也须单独核对，目录本身不做递归清理。
                try:
                    info = fs.stat(self.paths.join(Region.TEMP, relative))
                except NasNotFound:
                    continue
                if info.is_dir:
                    for path, info in walk(fs, base, relative):
                        if not info.is_dir:
                            yield path, None
                else:
                    yield relative, None

    def _entries(self, fs: NasFs, session: Session, target: str, batch: Batch | None, *, digest: bool) -> list[dict]:
        root = self.paths.root(Region.TEMP)
        absolute = self.paths.join(Region.TEMP, target)
        stat = fs.stat(absolute)
        if batch is None:
            if stat.is_dir:
                raise AppError("cleanup_unproven", "未知目录无法证明无活动引用", 409)
            records = [(target, stat)]
            registered = {target}
        else:
            folder = safe_join(batch.temp_path)
            if folder.split("/")[0] != target or not stat.is_dir:
                raise AppError("cleanup_unproven", "临时位置与批次登记不一致", 409)
            registered = {safe_join(folder, row) for row in session.scalars(select(BatchFile.rel_path).where(BatchFile.batch_id == batch.id))}
            records = chain([(target, stat)], walk(fs, root, target))
        manifest = []
        for path, stat in records:
            if digest and not stat.is_dir and path not in registered:
                raise AppError("cleanup_unproven", "存在未登记的临时文件，已停止清理", 409)
            sha = fingerprint(fs, self.paths.join(Region.TEMP, path), stat.size) if digest and not stat.is_dir else ""
            manifest.append({"path": path, "kind": "directory" if stat.is_dir else "file",
                             "size": 0 if stat.is_dir else stat.size, "mtime": stat.mtime, "fingerprint": sha})
        return sorted(manifest, key=lambda entry: entry["path"])

    def listing(self, login: LoginContext) -> list[dict]:
        with self.auth.database.session() as session:
            fs = self._actor(session, login)
            logged_target = func.json_extract(Oplog.after, "$.target")
            last_cleanup = dict(session.execute(select(logged_target, func.max(Oplog.ts)).where(
                Oplog.object_type == "cleanup", Oplog.action.in_(("完成临时区清理", "临时区清理中断"))
            ).group_by(logged_target)).all())
            entries = []
            for target, batch in self._targets(session, fs):
                try:
                    manifest = self._entries(fs, session, target, batch, digest=False)
                except NasNotFound:
                    continue  # 其他管理员可能已经完成了本项目的清理。
                files = [entry for entry in manifest if entry["kind"] == "file"]
                owner = session.get(User, batch.owner_id) if batch else None
                entries.append({"key": self._key(target), "label": target, "batch_id": batch.id if batch else None,
                    "project_code": batch.project_code if batch else None, "kind": batch.kind if batch else "orphan",
                    "status": batch.status if batch else "待确认孤儿文件", "owner": (owner.display_name or owner.username) if owner else None,
                    "created_at": batch.created_at if batch else None, "updated_at": batch.updated_at if batch else None,
                    "eligible": not self._busy(session, target, batch), "files": len(files),
                    "directories": len(manifest) - len(files) - int(batch is not None),
                    "last_cleanup_at": last_cleanup.get(target),
                    "size": sum(row["size"] for row in files)})
            return entries

    def _eligible_target(self, session: Session, target: str, batch_id: int | None) -> Batch | None:
        batch = self._batches(session).get(target.split("/", 1)[0].casefold())
        if (batch.id if batch else None) != batch_id or self._busy(session, target, batch):
            raise AppError("cleanup_active", "当前状态或文件归属已变化，禁止清理", 409)
        return batch

    def preview(self, key: str, login: LoginContext, host: str) -> CleanupPlan:
        with self.auth.compute.foreground("清理前指纹校验"), self.auth.database.session() as session:
            fs = self._actor(session, login)
            candidate = next(((path, batch) for path, batch in self._targets(session, fs) if self._key(path) == key), None)
            if candidate is None:
                raise AppError("cleanup_not_found", "临时文件或批次不存在", 404)
            target, batch = candidate
            if self._busy(session, target, batch):
                raise AppError("cleanup_active", "活动或异常待恢复批次禁止清理", 409)
            batch_id = batch.id if batch else None
            entries = self._entries(fs, session, target, batch, digest=True)
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            self._actor(session, login)
            self._eligible_target(session, target, batch_id)
            row = CleanupPlan(user_id=login.user.id, session_id=login.session_id,
                              batch_id=batch_id, target=target, entries=entries)
            session.add(row)
            session.flush()
            self._log(session, login, "登记临时区清理清单", row, "成功", host)
            return row

    @staticmethod
    def _log(session: Session, login: LoginContext, action: str, plan: CleanupPlan, result: str, host: str,
             details: dict | None = None) -> None:
        OplogService(session).write(login.user.id, "admin", action, "cleanup", str(plan.id), None,
            {"batch_id": plan.batch_id, "target": plan.target, "entries": plan.entries, **(details or {})}, result, host)

    def _remove(self, fs: NasFs, plan: CleanupPlan, result: CleanupResult) -> None:
        directories = []
        for entry in plan.entries:
            path = self.paths.join(Region.TEMP, entry["path"])
            if entry["kind"] == "directory":
                directories.append(entry["path"])
                continue
            info = fs.stat(path)
            if info.is_dir or (info.size, info.mtime) != (entry["size"], entry["mtime"]) or (
                    fingerprint(fs, path, info.size) != entry["fingerprint"]):
                raise AppError("cleanup_stale", "文件已变化，已停止删除", 409)
            fs.unlink(path)
            result.deleted_files += 1
        for relative in sorted(directories, key=lambda path: path.count("/"), reverse=True):
            # NAS 的 rmdir 只接受空目录；新增文件或类型替换均会令操作失败。
            fs.rmdir(self.paths.join(Region.TEMP, relative))
            if relative != plan.target:
                result.deleted_directories += 1
        if fs.exists(self.paths.join(Region.TEMP, plan.target)):
            raise AppError("cleanup_incomplete", "复查时目标仍在临时区", 409)
        result.verified_absent = True
        result.root_removed = True if plan.batch_id is not None else None
        result.remaining_directories = result.remaining_files = 0

    def _inspect_remainder(self, fs: NasFs, plan: CleanupPlan, result: CleanupResult) -> None:
        base = self.paths.root(Region.TEMP)
        try:
            info = fs.stat(self.paths.join(Region.TEMP, plan.target))
        except NasNotFound:
            result.verified_absent = True
            result.root_removed = True if plan.batch_id is not None else None
            result.remaining_directories = result.remaining_files = 0
            return
        result.root_removed = False if plan.batch_id is not None else None
        if not info.is_dir:
            result.remaining_files, result.remaining_directories = 1, 0
            return
        files = directories = 0
        for _, child in walk(fs, base, plan.target):
            if child.is_dir:
                directories += 1
            else:
                files += 1
        result.remaining_files, result.remaining_directories = files, directories

    @staticmethod
    def _failure(error: Exception, result: CleanupResult) -> AppError:
        if isinstance(error, AppError):
            status, code, reason = error.status_code, error.code, error.message
        elif isinstance(error, NasDirectoryNotEmpty):
            status, code, reason = 409, "cleanup_stale", "目录出现额外内容，请重新核对"
        elif isinstance(error, NasPermissionDenied):
            status, code, reason = 403, "nas_permission_denied", "当前 NAS 账号没有操作权限"
        elif isinstance(error, NasSessionExpired):
            status, code, reason = 401, "nas_session_expired", "NAS 会话已过期，请重新登录"
        elif isinstance(error, (NasNotFound, NasPathTypeMismatch)):
            status, code, reason = 409, "cleanup_stale", "确认清单中的路径已变化，请重新核对"
        elif isinstance(error, NasError):
            status, code, reason = 503, "nas_unavailable", "NAS 操作失败，请检查连接后重新核对"
        else:
            status, code, reason = 500, "cleanup_interrupted", "清理执行中断，请重新核对"
        message = f"{reason}。已删除 {result.deleted_files} 个文件、{result.deleted_directories} 个子目录。"
        if result.remaining_files is None:
            message += "剩余内容待复查。"
        else:
            message += f"剩余 {result.remaining_files} 个文件、{result.remaining_directories} 个子目录。"
            if result.root_removed is False:
                message += "批次目录仍在。"
        return AppError(code, message, status, {**asdict(result), "reason": reason})

    def _checked_plan(self, session: Session, plan_id: int, confirmation: str, login: LoginContext) -> CleanupPlan:
        self._actor(session, login)
        row = session.get(CleanupPlan, plan_id)
        if row is None or (row.user_id, row.session_id) != (login.user.id, login.session_id):
            raise AppError("cleanup_not_found", "本设备没有该清理清单", 404)
        self.auth.features.require(session, "ops.cleanup_execute")
        if row.confirmed_at is not None or utcnow() - timedelta(minutes=15) > row.created_at.replace(tzinfo=utcnow().tzinfo):
            raise AppError("cleanup_stale", "清理清单已使用或过期，请重新预览", 409)
        if confirmation != row.target:
            raise AppError("cleanup_confirmation_required", "输入的名称与清单不一致", 422)
        self._eligible_target(session, row.target, row.batch_id)
        return row

    def execute(self, plan_id: int, confirmation: str, login: LoginContext, host: str) -> CleanupPlan:
        # 先拒绝无效和重复确认；排队超时不消耗清单，拿到席位后再在写事务内复核。
        with self.auth.database.session() as session:
            self._checked_plan(session, plan_id, confirmation, login)
        with self.auth.compute.foreground("临时区清理与校验"):
            return self._execute(plan_id, confirmation, login, host)

    def _execute(self, plan_id: int, confirmation: str, login: LoginContext, host: str) -> CleanupPlan:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = self._checked_plan(session, plan_id, confirmation, login)
            row.confirmed_at = utcnow()
            self._log(session, login, "确认临时区清理", row, "成功", host)

        actor = None
        result = CleanupResult()
        try:
            with self.auth.database.session() as session:
                actor = self._actor(session, login)
                batch = self._eligible_target(session, row.target, row.batch_id)
                if self._entries(actor, session, row.target, batch, digest=True) != row.entries:
                    raise AppError("cleanup_stale", "实际文件或目录与确认清单不一致，请重新预览", 409)
            # 物理删除前再次检查会话、功能开关和引用，删除期间阻止批次被重新占用。
            with self.auth.lock, self.auth.database.session() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                actor = self._actor(session, login)
                self.auth.features.require(session, "ops.cleanup_execute")
                self._eligible_target(session, row.target, row.batch_id)
                self._remove(actor, row, result)
                self._log(session, login, "完成临时区清理", row, "成功", host, asdict(result))
        except Exception as error:
            if actor is not None:
                try:
                    self._inspect_remainder(actor, row, result)
                except NasError:
                    pass  # 连接或权限不足时，保留未知的剩余数量。
            failure = self._failure(error, result)
            with self.auth.database.session() as session:
                self._log(session, login, "临时区清理中断", row, "失败", host, failure.detail)
            raise failure from error
        return row
