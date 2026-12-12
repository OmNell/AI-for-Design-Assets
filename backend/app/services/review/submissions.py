"""送审回执使用已有 jobs 表。每个请求单独写批次日志，核验使用原发起人的会话。"""
from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Batch, Job, Oplog, Project, ReviewSnapshot, User, UserSession
from app.errors import AppError
from app.schemas.postops import OperationBody
from app.schemas.review import ReviewResponse, SubmissionReceipt
from app.services.ai.orchestrator import REVIEWING
from app.services.auth.service import LoginContext, is_expired
from app.services.jobs import JobContext, JobFailure, JobQueue
from app.services.nas import NasNotFound, NasPermissionDenied, NasSessionExpired, NasUnavailable
from app.services.oplog import OplogService
from app.services.upload.service import UploadService

if TYPE_CHECKING:
    from app.services.postops.drafts import DraftService
    from app.services.review import ReviewService

KIND = "review_submit"
ACTIVE = ("queued", "running")
REQUEST_LOGS = ("受理送审请求", "合并重复送审请求")
NOTE_MAX = 2000


class ReviewSubmissions:
    def __init__(self, review: ReviewService, jobs: JobQueue) -> None:
        self.review = review
        self.auth = review.auth
        self.jobs = jobs
        self.operations: DraftService | None = None
        jobs.register(KIND, self._execute, concurrency=2, retries=0, recoverable=False, state_callback=self._changed)

    @staticmethod
    def _query(batch_id: int):
        return select(Job).where(Job.kind == KIND, Job.payload["batch_id"].as_integer() == batch_id)

    @staticmethod
    def _round(batch: Batch) -> int:
        return batch.round + int(batch.status == "已驳回")

    @staticmethod
    def _receipt(job: Job) -> SubmissionReceipt:
        p = job.payload
        status = "succeeded" if p.get("committed") else job.status
        error = p.get("error_code")
        if status == "failed" and error == "submission_interrupted":
            status = "interrupted"
        messages = {"queued": "提交已受理，正在排队", "running": "正在核验送审资料", "succeeded": "已提交初审"}
        return SubmissionReceipt(id=job.id, batch_id=p["batch_id"], round=p["round"], status=status,
            requests=p["requests"], files_total=p["files_total"], files_checked=p["files_checked"],
            message=messages.get(status) or p.get("failure") or job.error or "送审中断，请重试", error_code=error)

    def latest(self, batch_id: int, actor: User) -> SubmissionReceipt | None:
        with self.auth.database.session() as session:
            batch, _ = self.review._readable(session, batch_id, actor)
            job = session.scalar(self._query(batch.id).where(Job.payload["round"].as_integer() == self._round(batch))
                                 .order_by(Job.id.desc()).limit(1))
            return self._receipt(job) if job else None

    def _operation_version(self, session: Session, batch: Batch) -> str:
        project = session.get(Project, batch.project_id)
        return self.review._digest({
            "round": batch.round, "state": batch.status, "owner": batch.owner_id, "kind": batch.kind,
            "updated_at": batch.updated_at.isoformat(), "operation": batch.payload.get("operation", {}),
            "project_id": batch.project_id,
            "project": {"updated_at": project.updated_at.isoformat(), "current_path": project.current_path,
                        "status": project.status} if project else None,
        })

    def check_operation(self, session: Session, batch: Batch, login: LoginContext, expected_version: str) -> None:
        UploadService._check_login(session, login)
        if self._operation_version(session, batch) != expected_version:
            raise AppError("review_changed", "操作草稿或项目已变更，请刷新后重新提交", 409)

    def accept(self, batch_id: int, note: str, login: LoginContext, host: str,
               params: dict | None = None, key: str | None = None,
               expected_revision: str | None = None) -> SubmissionReceipt:
        note = note.strip()
        key_hash = hashlib.sha256(key.encode()).hexdigest() if key else None
        try:
            with self.auth.lock, self.auth.database.session() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                batch, user = self.review._readable(session, batch_id, login.user)
                UploadService._check_login(session, login)
                self.review._require_owner(batch, user)
                self.auth.features.require(session, "review.submit", business=True)
                round_no = self._round(batch)
                ingest = batch.kind in ("ingest", "supplement")
                if ingest != (params is None):
                    raise AppError("invalid_operation", "请从本批次对应的核对页提交审核", 409)
                if not ingest:
                    if self.operations is None:
                        raise AppError("operation_unavailable", "入库后操作送审服务暂不可用", 503)
                    params = self.operations.prepare_submission_params(batch, params)
                request_data = {"note": note, "params": params}
                if expected_revision is not None:
                    request_data["expected_revision"] = expected_revision
                input_hash = self.review._digest(request_data)
                if len(note) > NOTE_MAX:
                    raise AppError("value_too_long", f"备注最多 {NOTE_MAX} 字", 422)
                job = None
                if key_hash:
                    previous = session.scalar(select(Oplog).where(Oplog.user_id == user.id,
                        Oplog.object_type == "batch", Oplog.object_id == str(batch.id), Oplog.action.in_(REQUEST_LOGS),
                        Oplog.after["key_hash"].as_string() == key_hash).order_by(Oplog.id.desc()).limit(1))
                    if previous:
                        job = session.get(Job, previous.after["receipt_id"])
                        if job is None or job.payload["input_hash"] != input_hash or job.payload["round"] != round_no:
                            raise AppError("submission_key_conflict", "这次请求的内容或审核轮次已变化，请重新发起", 409,
                                           {"receipt_id": previous.after["receipt_id"]})
                # 两个请求也可能前后抵达，第二次检查状态时第一次刚好完成。
                if job is None and batch.status == "待初审" and batch.review_snapshot_hash:
                    job = session.scalar(self._query(batch_id).where(
                        Job.run_as_user_id == user.id,
                        Job.payload["round"].as_integer() == round_no,
                        Job.payload["published_digest"].as_string() == batch.review_snapshot_hash,
                        Job.payload["input_hash"].as_string() == input_hash,
                    ).order_by(Job.id.desc()).limit(1))
                if job is None:
                    if batch.status not in REVIEWING:
                        raise AppError("invalid_batch_state", "批次不在待核对或已驳回状态，不能提交", 409)
                    active = session.scalar(self._query(batch_id).where(Job.status.in_(ACTIVE)).order_by(Job.id.desc()).limit(1))
                    if batch.kind == "supplement" and expected_revision:
                        project = session.get(Project, batch.project_id)
                        if not project or not self.operations or expected_revision != self.operations.supplement_revision(session, batch, project):
                            raise AppError("supplement_changed", "补充文件、商品身份或关系已更改，请重新核对后再提交", 409)
                    if ingest:
                        content = self.review._submission(session, batch, user, note)
                        version = self.review._digest(content)
                        files = len(content["files"])
                    else:
                        version = self._operation_version(session, batch)
                        files = 0
                    if active is not None:
                        if (active.payload["version"] != version or active.payload["input_hash"] != input_hash or
                                active.run_as_user_id != user.id or active.payload["round"] != round_no):
                            raise AppError("submission_busy", "该批次已有送审请求正在核验，请等待原请求结束后再提交修改", 409,
                                           {"receipt_id": active.id})
                        job = active
                new = job is None
                if new:
                    job = self.jobs.enqueue(KIND, {"batch_id": batch_id, "round": round_no, "version": version,
                        "input_hash": input_hash, "note": note, "params": params, "host": host,
                        "requests": 1, "files_total": files, "files_checked": 0}, user.id,
                        session=session, run_as_session_id=login.session_id)
                else:
                    job.payload = {**job.payload, "requests": job.payload["requests"] + 1}
                detail = {"receipt_id": job.id, "round": round_no}
                if key_hash:
                    detail["key_hash"] = key_hash
                OplogService(session).write(user.id, ",".join(user.roles), REQUEST_LOGS[0 if new else 1],
                    "batch", str(batch_id), None, detail, "成功", host)
                return self._receipt(job)
        except AppError as exc:
            self.refused(batch_id, login.user, host, exc)
            raise

    def refused(self, batch_id: int | None, user: User | None, host: str, error: AppError) -> None:
        detail = {"code": error.code, "reason": error.message}
        if error.code in {"submission_busy", "submission_key_conflict"} and isinstance(error.detail, dict):
            detail["receipt_id"] = error.detail.get("receipt_id")
        with self.auth.database.session() as session:
            OplogService(session).write(user.id if user else None, ",".join(user.roles) if user else "anonymous",
                "送审请求未受理", "batch", str(batch_id) if batch_id is not None else None,
                None, detail, "失败", host)

    def submit_sync(self, batch_id: int, note: str, login: LoginContext, host: str,
                    params: dict | None = None, key: str | None = None,
                    expected_revision: str | None = None) -> ReviewResponse:
        """兼容旧客户端的同步响应；旧、新入口共用一份核验任务。"""
        receipt = self.accept(batch_id, note, login, host, params, key, expected_revision)
        while True:
            with self.auth.database.session() as session:
                job = session.get(Job, receipt.id)
                result = self._receipt(job)
                if result.status == "succeeded":
                    snapshot = session.scalar(select(ReviewSnapshot).where(ReviewSnapshot.batch_id == batch_id,
                                                                           ReviewSnapshot.round == result.round))
                    view = ReviewResponse.model_validate(snapshot.content["review"])
                    view.batch.review_snapshot_hash = snapshot.digest
                    return view
                if result.status not in ACTIVE:
                    raise AppError(result.error_code or "submission_failed", result.message,
                                   job.payload.get("http_status", 409), job.payload.get("error_detail"))
            time.sleep(0.06)

    def progress(self, job_id: int, checked: int, login: LoginContext) -> None:
        with self.auth.lock, self.auth.database.session() as session:
            UploadService._check_login(session, login)
            job = session.get(Job, job_id)
            job.payload = {**job.payload, "files_checked": checked}

    @staticmethod
    def committed(session: Session, job_id: int) -> None:
        # 服务若在批次提交后、队列更新前重启，持久标记仍能给出正确结果。
        job = session.get(Job, job_id)
        batch = session.get(Batch, job.payload["batch_id"])
        job.payload = {**job.payload, "committed": True, "published_digest": batch.review_snapshot_hash,
                       "files_checked": job.payload["files_total"]}

    def _execute(self, context: JobContext) -> None:
        job = context.job
        p = job.payload
        with self.auth.database.session() as session:
            login = LoginContext(session.get(User, job.run_as_user_id), job.run_as_session_id)
        try:
            if p["params"] is None:
                self.review.execute_submission(p["batch_id"], p["note"], login, p["host"], job.id, p["version"])
            elif self.operations is None:
                raise AppError("operation_unavailable", "入库后操作送审服务暂不可用", 503)
            else:
                self.operations.execute_submission(p["batch_id"], OperationBody(params=p["params"], note=p["note"]),
                                                   login, p["host"], job.id, p["version"])
        except (AppError, NasNotFound, NasPermissionDenied, NasSessionExpired, NasUnavailable) as exc:
            with self.auth.lock, self.auth.database.session() as session:
                token = session.get(UserSession, login.session_id)
                if not token or token.revoked_at is not None or is_expired(token.expires_at) or isinstance(exc, NasSessionExpired):
                    error = AppError("submission_interrupted", "发起人已退出或登录会话已失效，请重新登录后送审", 409)
                elif isinstance(exc, AppError):
                    error = exc
                elif isinstance(exc, NasNotFound):
                    error = AppError("nas_not_found", "待审的 NAS 文件或目录不存在", 404)
                elif isinstance(exc, NasPermissionDenied):
                    error = AppError("nas_permission_denied", "发起人的 NAS 账号无权读取待审文件", 403)
                else:
                    error = AppError("nas_unavailable", "NAS 暂时不可用，请检查连接后重试", 503)
                message = error.message
                if error.code == "review_file_changed" and isinstance(error.detail, dict):
                    path = error.detail.get("rel_path") or error.detail.get("directory") or "项目根目录"
                    message = f"{message}（{path}）"
                current = session.get(Job, job.id)
                current.payload = {**current.payload, "failure": message, "error_code": error.code,
                                   "error_detail": error.detail, "http_status": error.status_code}
            raise JobFailure(message, retryable=False) from None

    @staticmethod
    def _changed(session: Session, job: Job) -> None:
        if job.status != "failed":
            return
        p = job.payload
        if p.get("committed"):
            job.status, job.error = "done", None
            return
        if "error_code" not in p:
            interrupted = "会话" in (job.error or "") or "重启" in (job.error or "")
            job.payload = {**p, "error_code": "submission_interrupted" if interrupted else "submission_failed"}
        status = "送审已中断" if job.payload["error_code"] == "submission_interrupted" else "送审核验失败"
        OplogService(session).write(job.run_as_user_id, "system", status, "batch", str(p["batch_id"]), None,
            {"receipt_id": job.id, "round": p["round"], "code": job.payload["error_code"],
             "reason": job.error}, "失败", p["host"])
