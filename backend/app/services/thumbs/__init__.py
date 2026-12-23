"""主图三档本地缓存，生成和补建均只读取当前操作人本人的 NAS 会话。"""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.db.models import Batch, BatchFile, Job, User, UserSession
from app.errors import AppError
from app.services.auth.service import AuthService, LoginContext, is_expired
from app.services.jobs import JobContext, JobFailure, JobQueue
from app.services.nas import NasFs, NasNotFound, NasPermissionDenied, NasSessionExpired, NasUnavailable, Region
from app.services.nas.factory import create_paths
from app.services.oplog import OplogService
from app.services.upload.fingerprint import fingerprint as read_fingerprint
from .images import VARIANT_SIZES, DigestReader, ImageDecodeError, cached_variant, render_variants


def is_main_image(file: BatchFile) -> bool:
    return re.fullmatch(r"(?:套装|单品)/[^/]+\.(?:jpg|jpeg|png)", file.rel_path, re.IGNORECASE) is not None


def source_version(file: BatchFile) -> str:
    return hashlib.sha256(f"{file.id}\0{file.rel_path}\0{file.size}\0{file.mtime}\0{file.fingerprint}".encode()).hexdigest()


class ThumbService:
    def __init__(self, auth: AuthService, queue: JobQueue) -> None:
        self.auth = auth
        self.queue = queue
        self.root = auth.config.paths.data_dir / "thumbs" / "batch"
        self.paths = create_paths(auth.config)
        # 仅缺失时进入补建，限制大图同时解码数，同一文件的多档请求共用一次补建。
        self._rebuild_locks = (threading.Lock(), threading.Lock())

    def _directory(self, batch_id: int, file_id: int) -> Path:
        return self.root / str(batch_id) / str(file_id)

    @staticmethod
    def _source(session: Session, job: Job) -> tuple[Batch, BatchFile] | None:
        payload = job.payload if isinstance(job.payload, dict) else {}
        batch = session.get(Batch, payload.get("batch_id"))
        file = session.get(BatchFile, payload.get("batch_file_id"))
        if (batch is None or file is None or file.batch_id != batch.id or batch.status in ("已撤回", "已终止")
            or file.upload_status != "done" or not is_main_image(file)
            or (file.removed or job.run_as_user_id not in (batch.owner_id, batch.uploader_id)) or payload.get("source_version") != source_version(file)):
            return None
        return batch, file

    def enqueue(self, session: Session, batch: Batch, file: BatchFile, *, actor_id: int | None = None,
                session_id: int | None = None, retry: bool = False) -> None:
        if file.removed or not is_main_image(file):
            return
        version = source_version(file)
        key = ("active_thumb_jobs", batch.id)
        if file.thumb_status == "done" and file.fingerprint and file.thumb_fingerprint == file.fingerprint:
            directory = self._directory(batch.id, file.id)
            cached = all((directory / f"{size}.jpg").is_file() for size in VARIANT_SIZES)
            if cached and retry:
                cached = cached_variant(directory, 1024) is not None
            if cached:
                return
        if file.thumb_status in ("running", "pending"):
            # 重试完成和 AI 启动可能遇到排队中的主图。一个事务内只查一次未完成任务。
            if key not in session.info:
                session.info[key] = set(session.scalars(select(Job.payload["source_version"].as_string()).where(
                    Job.kind == "thumb", Job.status.in_(("queued", "running")),
                    Job.payload["batch_id"].as_integer() == batch.id)))
            if version in session.info[key]:
                return
        if file.thumb_status == "failed" and not retry:
            # 新建主图无须读写整批任务索引。异常重试沿用原有引用，兼容历史批次。
            refs = batch.payload.get("thumb_jobs")
            existing_id = refs.get(str(file.id)) if isinstance(refs, dict) else None
            job = session.get(Job, existing_id) if isinstance(existing_id, int) else None
            if (job is not None and isinstance(job.payload, dict) and job.status == "failed"
                    and job.payload.get("source_version") == version):
                return
        file.thumb_status, file.thumb_error, file.thumb_fingerprint = "pending", None, None
        self.queue.enqueue("thumb", {"batch_id": batch.id, "batch_file_id": file.id, "source_version": version},
                           run_as_user_id=actor_id or batch.uploader_id, session=session,
                           run_as_session_id=session_id or batch.upload_session_id)
        if key in session.info:
            session.info[key].add(version)

    def on_job_state(self, session: Session, job: Job) -> None:
        source = self._source(session, job)
        if source is None:
            return
        batch, file = source
        file.thumb_status = "pending" if job.status == "queued" else job.status
        file.thumb_error = job.error if job.status == "failed" else None
        # 仅失败任务需要管理员重试校验。状态与重试指针在同一事务更新。
        if job.status == "failed":
            references = batch.payload.get("thumb_jobs")
            refs = references if isinstance(references, dict) else {}
            if refs.get(str(file.id)) != job.id:
                batch.payload = {**batch.payload, "thumb_jobs": {**refs, str(file.id): job.id}}

    @staticmethod
    def _render(fs: NasFs, path: str, expected_fingerprint: str, stage: Path) -> None:
        try:
            before = fs.stat(path)
            if before.is_dir:
                raise JobFailure("主图已变为目录，请核对主图", retryable=False)
            with fs.open_read(path) as stream:
                reader = DigestReader(stream)
                with io.BufferedReader(reader, buffer_size=256 * 1024) as buffered:
                    render_variants(buffered, stage)
                    if reader.finish() != expected_fingerprint:
                        raise JobFailure("主图内容与完整指纹不一致，请核对主图", retryable=False)
            # 解码时路径可能已被替换，旧句柄仍能读出原指纹。关闭后重新查路径。
            if fs.stat(path) != before:
                raise JobFailure("生成缩略图时主图已变化，请核对主图", retryable=False)
            if not before.version:
                # 缺少可靠版本时，同大小和修改时间无法排除改写。重新打开并流式核对。
                if read_fingerprint(fs, path, before.size) != expected_fingerprint or fs.stat(path) != before:
                    raise JobFailure("主图内容与完整指纹不一致，请核对主图", retryable=False)
        except ImageDecodeError as error:
            raise JobFailure(str(error), retryable=False) from None
        except NasPermissionDenied:
            raise JobFailure("NAS 无权限，无法读取主图", retryable=False) from None

    @staticmethod
    def _publish(stage: Path, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        for size in VARIANT_SIZES:
            os.replace(stage / f"{size}.jpg", directory / f"{size}.jpg")

    def handle(self, context: JobContext) -> None:
        with self.auth.lock, self.auth.database.session() as session:
            source = self._source(session, context.job)
            if source is None:
                raise JobFailure("图片已变更或批次已终止", retryable=False)
            batch, file = source
            path = self.paths.join(Region.TEMP, batch.batch_no, str(batch.payload["folder_name"]), file.rel_path)
            batch_id, file_id = batch.id, file.id
            expected_fingerprint = file.fingerprint if file.fingerprint_kind == "full" else None
            if expected_fingerprint is None:
                raise JobFailure("主图缺少完整指纹，请先补算", retryable=False)
        if context.fs is None:
            raise JobFailure("操作人会话已失效", retryable=False)
        self.root.parent.mkdir(parents=True, exist_ok=True)
        # 只在本地暂存派生 JPEG；NAS 原件始终通过本人流读取，不复制第二份原件。
        with tempfile.TemporaryDirectory(prefix="thumb-", dir=self.root.parent) as stage:
            self._render(context.fs, path, expected_fingerprint, Path(stage))
            with self.auth.lock, self.auth.database.session() as session:
                current = self._source(session, context.job)
                if current is None:
                    raise JobFailure("图片已变更或批次已终止", retryable=False)
                current[1].thumb_fingerprint = expected_fingerprint
                self._publish(Path(stage), self._directory(batch_id, file_id))

    @staticmethod
    def _view_source(session: Session, batch_id: int, file_id: int, size: int, login: LoginContext) -> tuple[Batch, BatchFile]:
        token = session.get(UserSession, login.session_id)
        if not token or token.user_id != login.user.id or token.revoked_at is not None or is_expired(token.expires_at):
            raise AppError("session_expired", "登录已过期，请重新登录", 401)
        current = session.get(User, login.user.id)
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise AppError("batch_not_found", "批次不存在", 404)
        if current is None or not current.enabled or not (
            "admin" in current.roles or current.id == batch.owner_id
            or current.id == batch.first_reviewer_id and "first_reviewer" in current.roles
            or current.id == batch.final_reviewer_id and "final_reviewer" in current.roles
            or batch.status == "待初审" and "first_reviewer" in current.roles
            or batch.status == "待终审" and "final_reviewer" in current.roles):
            raise AppError("forbidden", "无权查看该批次缩略图", 403)
        file = session.get(BatchFile, file_id)
        if batch.status in ("已撤回", "已终止") or file is None or file.batch_id != batch.id or file.removed or not is_main_image(file):
            raise AppError("thumbnail_not_found", "缩略图不存在", 404, {"retryable": False})
        if size not in VARIANT_SIZES:
            raise AppError("invalid_thumbnail_size", "图片尺寸不支持", 422)
        if file.thumb_status == "failed":
            raise AppError("thumbnail_failed", "缩略图生成失败", 404, {"retryable": False, "reason": file.thumb_error})
        if file.upload_status != "done" or file.thumb_status != "done":
            raise AppError("thumbnail_pending", "缩略图尚未生成，请稍后重试", 404, {"retryable": True})
        return batch, file

    def image(self, batch_id: int, file_id: int, size: int, login: LoginContext) -> bytes:
        directory = self._directory(batch_id, file_id)
        with self.auth.lock, self.auth.database.session() as session:
            self._view_source(session, batch_id, file_id, size, login)
            cached = cached_variant(directory, size)
            if cached is not None:
                return cached
        try:
            with self._rebuild_locks[file_id % len(self._rebuild_locks)]:
                return self._rebuild(batch_id, file_id, size, login, directory)
        except (JobFailure, NasNotFound, NasUnavailable, OSError) as error:
            reason = error.message if isinstance(error, JobFailure) else "无法读取主图或保存缩略图，请检查后刷新"
            raise AppError("thumbnail_failed", "缩略图补建失败", 404, {"retryable": False, "reason": reason}) from None

    def _rebuild(self, batch_id: int, file_id: int, size: int, login: LoginContext, directory: Path) -> bytes:
        with self.auth.lock, self.auth.database.session() as session:
            batch, file = self._view_source(session, batch_id, file_id, size, login)
            cached = cached_variant(directory, size)
            if cached is not None:
                return cached
            self.auth.features.require(session, "thumbnail.batch_generate", business=True)
            if batch.status in ("入库中", "入库异常", "已入库"):
                raise JobFailure("批次已开始入库，请从正式项目查看主图", retryable=False)
            if file.fingerprint_kind != "full" or not file.fingerprint or file.thumb_fingerprint != file.fingerprint:
                raise JobFailure("主图缺少已核验的完整指纹，请先核对文件", retryable=False)
            path = self.paths.join(Region.TEMP, batch.batch_no, str(batch.payload["folder_name"]), file.rel_path)
            fs = self.auth.pool.get(login.session_id)
            version, fingerprint, status = source_version(file), file.fingerprint, batch.status
        self.root.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="thumb-", dir=self.root.parent) as stage:
            self._render(fs, path, fingerprint, Path(stage))
            with self.auth.lock, self.auth.database.session() as session:
                batch, file = self._view_source(session, batch_id, file_id, size, login)
                self.auth.features.require(session, "thumbnail.batch_generate", business=True)
                if (batch.status != status or source_version(file) != version or file.thumb_fingerprint != fingerprint
                        or file.fingerprint_kind != "full" or self.auth.pool.get(login.session_id) is not fs):
                    raise JobFailure("主图或审核状态已变化，请刷新后重试", retryable=False)
                self._publish(Path(stage), directory)
                OplogService(session).write(login.user.id, ",".join(login.user.roles), "补建批次缩略图", "batch_file",
                    str(file_id), None, {"batch_id": batch_id, "fingerprint": fingerprint}, "成功", "查看批次缩略图")
                return (directory / f"{size}.jpg").read_bytes()

    def invalidate(self, batch_id: int, file_id: int | None = None) -> None:
        directory = self.root / str(batch_id) if file_id is None else self._directory(batch_id, file_id)
        if directory.exists():
            shutil.rmtree(directory)

    def resume_for_user(self, user_id: int, session_id: int) -> None:
        # 重启后凭据仅能由本人重新登录恢复，不借用管理员或系统 NAS 账号。
        with self.auth.lock, self.auth.database.session() as session:
            candidates = select(Job).where(Job.kind == "thumb", Job.run_as_user_id == user_id, or_(
                Job.status == "queued", and_(Job.status == "failed", Job.error == "操作人会话已失效")))
            for job in session.scalars(candidates):
                if self._source(session, job) is None:
                    continue
                if job.status == "queued" and job.run_as_session_id is not None:
                    old = session.get(UserSession, job.run_as_session_id)
                    if old is not None and old.revoked_at is None and not is_expired(old.expires_at):
                        try:
                            self.auth.pool.get(old.id)
                        except NasSessionExpired:
                            pass
                        else:
                            continue
                before = job.status
                if before == "failed":
                    job.status, job.attempts, job.error = "queued", 0, None
                    job.scheduled_at = job.started_at = job.finished_at = None
                job.run_as_session_id = session_id
                self.on_job_state(session, job)
                OplogService(session).write(user_id, "uploader", "恢复缩略图任务", "job", str(job.id),
                                           {"status": before}, {"status": "queued"}, "成功", "本人重新登录")
        self.queue.wake()
