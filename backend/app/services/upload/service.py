"""上传状态机：所有文件操作用上传人的 NasFs，文件内容只经过有界分片。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from weakref import WeakValueDictionary

from sqlalchemy import ColumnElement, event, func, or_, select, true
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.project_category import CATEGORY_FOLDERS
from app.db.models import Batch, BatchFile, BatchProduct, HCodeSequence, PreflightAck, Project, User, UserSession, utcnow
from app.errors import AppError
from app.schemas.auth import Role
from app.schemas.upload import FileCompletion, ThumbnailState, ThumbnailStates, UploadTurn
from app.schemas.upload import AiProgress, Issue, BatchProductResponse, BatchResponse, BatchSummary, CreateBatchRequest, PrecheckRequest, PrecheckResponse, PreDescriptionInput, PreDescriptionProduct, PreDescriptionView, PrefixProof, ResumeRequest, RetryAiInput, UploadFileResponse
from app.services.usage import record_upload
from app.services.admin.company_map import active_company, batch_affiliation, match_company, recommended_path
from app.services.auth.service import AuthService, LoginContext, is_expired, token_hash
from app.services.features.jobs import paused_ai_feature
from app.services.features.registry import FEATURES
from app.services.nas import NasAlreadyExists, NasFs, NasNotFound, NasOffsetMismatch, NasSessionExpired, NasUnavailable, Region
from app.services.nas.factory import create_paths
from app.services.oplog import OplogService
from app.services.preflight import check, ignored
from app.services.project_folder import H_CODE, ProjectFolder, folder_code, parse_folder
from app.services.postops.supplement import active_batch_id, catalog_files, classify_file, project_for_supplement
from .fingerprint import HashState, fingerprint
from .resources import ActiveTransfer, UploadBudget
from .monitor import Monitor
from .summary import batch_summaries
from app.services.thumbs import ThumbService, is_main_image
from app.services.ai.orchestrator import AiService, active_products
from app.services.ai import pre_descriptions as descriptions
from app.services.ai.vision import has_visual_evidence

UPLOADING = "上传中"
INTERRUPTED = "上传中断"
STAGED = "已暂存"
TERMINATED = "已终止"
TERMINATABLE = {UPLOADING, INTERRUPTED, STAGED, "AI 处理中", "AI 处理失败", "待核对", "已驳回", "待初审", "待终审"}
AI = "AI 处理中"
UPLOAD_ROLES = {"uploader", "first_reviewer", "final_reviewer"}


@dataclass(frozen=True)
class ContinuingUpload(LoginContext):
    batch_id: int
    upload_hash: str


@dataclass(frozen=True)
class ChunkDigest:
    offset: int
    digest: HashState
    version: tuple[int, ...] | None


class UploadService:
    def __init__(self, auth: AuthService, thumbs: ThumbService | None = None, ai: AiService | None = None) -> None:
        self.auth = auth
        self.compute = auth.compute
        self.thumbs = thumbs
        self.ai = ai
        self.database = auth.database
        self.lock = auth.lock
        self._batch_locks: WeakValueDictionary[int, threading.Lock] = WeakValueDictionary()
        self._writing: set[int] = set()
        self.chunk_bytes = auth.config.upload.chunk_mb * 1024 * 1024
        self.budget = UploadBudget()
        self.monitor = Monitor(self.budget)
        self._confirmed_bytes = 0
        self.paths = create_paths(auth.config)
        self._hashes: dict[tuple[int, int], ChunkDigest] = {}
        self._active: dict[int, ActiveTransfer] = {}
        self._catalogs: dict[int, dict] = {}
        self._pinned: dict[int, int] = {}
        self._activity: dict[int, float] = {}
        self._stop = threading.Event()
        # 重启只能保留清单/偏移，不能假装仍有浏览器和 NAS 会话。
        with self.database.session() as session:
            for batch in session.scalars(select(Batch).where(Batch.status == UPLOADING)):
                batch.status = INTERRUPTED
                batch.payload = {**batch.payload, "queued": False, "resume_pending": False, "upload_token_hash": None}
                self._log(session, batch, "上传中断", "system", "服务重启")
        self._thread = threading.Thread(target=self._sweep, daemon=True, name="upload-idle-sweeper")
        self._thread.start()

    def _log(self, session: Session, batch: Batch, action: str, role: str, host: str) -> None:
        batch.updated_at = utcnow()
        if batch.status == UPLOADING and not batch.payload.get("queued"):
            self._activity[batch.id] = time.monotonic()
        OplogService(session).write(batch.uploader_id, role, action, "batch", str(batch.id), None,
                                   {"status": batch.status, "queued": bool(batch.payload.get("queued"))}, "成功", host)

    def _batch(self, session: Session, batch_id: int, user: User) -> Batch:
        batch = session.get(Batch, batch_id)
        return self._owned(batch, user.id, session.get(User, user.id))

    @staticmethod
    def _owned(batch: Batch | None, user_id: int, current: User | None) -> Batch:
        if batch is None:
            raise AppError("batch_not_found", "批次不存在", 404)
        if batch.uploader_id != user_id:
            raise AppError("forbidden", "只能操作本人的上传批次", 403)
        if current is None or not current.enabled or not set(current.roles) & UPLOAD_ROLES:
            raise AppError("forbidden", "当前账号没有上传权限", 403)
        return batch

    def authorize_file(self, batch_id: int, token: str | None, cookie: str | None,
                       device: str, host: str) -> LoginContext:
        with self.lock, self.database.session() as session:
            sid = self._pinned.get(batch_id)
            transfer = self._active.get(batch_id)
            result = session.execute(select(UserSession, User, Batch).select_from(UserSession)
                .join(User, User.id == UserSession.user_id).join(Batch, Batch.upload_session_id == UserSession.id)
                .where(UserSession.id == sid, Batch.id == batch_id)).first() if sid and transfer and transfer.received else None
            if result:
                row, user, batch = result
                expected = batch.payload.get("upload_token_hash")
                if (batch and batch.upload_session_id == sid and batch.status == UPLOADING
                        and row.revoked_at is None and (cookie or is_expired(row.expires_at))
                        and time.monotonic() - max(self._activity.get(batch_id, float("-inf")),
                                                   transfer.heartbeat if transfer.reading else float("-inf")) <= 60
                        and not batch.payload.get("queued") and expected and token
                        and secrets.compare_digest(token_hash(token), expected)
                        and device.isascii() and secrets.compare_digest(device, self.auth.upload_device(row.token_hash))
                        and (not cookie or token_hash(cookie) == row.token_hash)):
                    self._owned(batch, user.id, user)
                    return ContinuingUpload(user, row.id, batch_id, expected)
        return self.authorize(batch_id, token, cookie, host)

    def authorize(self, batch_id: int, token: str | None, cookie: str | None, host: str) -> LoginContext:
        login = self.auth.context(cookie, host)
        with self.lock, self.database.session() as session:
            batch = self._batch(session, batch_id, login.user)
            self._check_login(session, login, batch)
            expected = batch.payload.get("upload_token_hash")
            if token is not None and expected is not None and not secrets.compare_digest(expected, token_hash(token)):
                raise AppError("upload_token_invalid", "上传凭据已变更，请重新继续上传", 409)
        return login

    @staticmethod
    def _check_login(session: Session, login: LoginContext, batch: Batch | None = None, *,
                     committing_chunk: bool = False) -> None:
        UploadService._check_session(session.get(UserSession, login.session_id), login, batch, committing_chunk)

    @staticmethod
    def _check_session(row: UserSession | None, login: LoginContext, batch: Batch | None, committing_chunk: bool) -> None:
        can_finish = (isinstance(login, ContinuingUpload) and batch is not None
                      and batch.id == login.batch_id and batch.status == UPLOADING
                      and batch.payload.get("upload_token_hash") == login.upload_hash)
        if row is None or row.user_id != login.user.id or row.revoked_at is not None or (is_expired(row.expires_at) and not (can_finish or committing_chunk)):
            raise AppError("session_expired", "登录已过期，请重新登录", 401)
        if batch is not None and batch.upload_session_id != login.session_id:
            raise AppError("upload_session_mismatch", "上传绑定到其他登录会话，请重新选择文件夹继续上传", 409)
        if batch and batch.status == UPLOADING and isinstance(login, ContinuingUpload) and not can_finish:
            raise AppError("upload_token_invalid", "上传凭据已变更，请重新继续上传", 409)

    def precheck(self, body: PrecheckRequest, resume_id: int | None = None,
                 project: Project | None = None) -> PrecheckResponse:
        parts = parse_folder(body.folder_name) or ProjectFolder("", "", "")
        requested_company = "company_id" in body.model_fields_set
        with self.database.session() as session:
            previous = session.get(Batch, resume_id) if resume_id is not None else None
            if project is None and previous is not None and previous.kind == "supplement":
                project = project_for_supplement(session, previous.project_id)
            if project is None:
                project_id = session.scalar(select(Project.id).where(Project.project_code == parts.code))
                if previous is not None:
                    company = batch_affiliation(session, previous)
                elif requested_company:
                    company = active_company(session, body.company_id)
                    if body.company_id is not None and company is None:
                        raise AppError("company_not_found", "所选归属企业不存在，请重新选择", 422)
                else:
                    company = match_company(session, parts.company)
                company_id = company.id if company else None
                paths = {key: recommended_path(company, key) for key in CATEGORY_FOLDERS}
                exists = project_id is not None
                busy = self._active_ingest(session, parts.code, resume_id)
            else:
                paths = dict.fromkeys(CATEGORY_FOLDERS, project.current_path)
                exists, busy = False, False
                project_id, company_id = project.id, project.company_id
            if requested_company and (project is not None or previous is not None) and body.company_id != company_id:
                raise AppError("company_mismatch", "续传或补充文件须沿用原有企业归属", 409)
        root_name = self.paths.root(Region.TEMP)
        # 浏览器只接收前缀字符数，不接收真实 NAS 路径。
        prefix = len(f"\\\\{self.auth.config.nas.host}\\{self.auth.config.nas.share}\\{root_name}\\B00000000-000000\\")
        check_folder = ("H0000-0000" + body.folder_name[1:]) if parts.code == "H" else body.folder_name
        issues = check(check_folder, body.files, exists, prefix)
        if not exists and project is None and previous is None and parts.code and "_" in body.folder_name:
            # 旧名称的企业或编号可能包含短横线。避免自动转换后悄悄改变归属。
            if parse_folder(parts.name()) != parts:
                issues.append(Issue(rule_code="P01", level="block", path=body.folder_name,
                                    message="旧目录名中的短横线会改变编号或企业，请按「立项编号-企业或分部名称-项目名」重新命名"))
        if project is not None:
            issues = [issue for issue in issues if issue.rule_code not in {"P07", "P08", "P09"}]
            known = {(issue.rule_code, issue.path) for issue in issues}
            issues.extend(issue for issue in check(project.folder_name, body.files, prefix_length=prefix)
                          if issue.level == "block" and issue.rule_code not in {"P07", "P08", "P09"}
                          and (issue.rule_code, issue.path) not in known)
            if parts.code != project.project_code:
                issues.append(Issue(rule_code="project_mismatch", level="block", path=body.folder_name,
                                    message="文件夹中的立项编号与选择的正式项目不一致"))
            if not any(not item.is_dir and not ignored(item) for item in body.files):
                issues.append(Issue(rule_code="empty_supplement", level="block", path=body.folder_name,
                                    message="请选择至少一个要补充的文件"))
            parts = ProjectFolder(project.project_code, parts.company, project.project_name)
        if busy and not exists:
            issues.append(Issue(rule_code="P02", level="block", path=body.folder_name, message="此立项编号已有进行中的首次入库批次"))
        return PrecheckResponse(won_path=paths[True], lost_path=paths[False], paused_path=paths["paused"],
                                self_developed_path=paths["self_developed"], project_code=parts.code, company_name=parts.company,
                                company_id=company_id, project_name=parts.project,
                                code_status="exists" if exists else "need_h_code" if parts.code == "H" else "new",
                                issues=issues, path_prefix_length=prefix, project_id=project_id)

    def log_precheck(self, session: Session, result: PrecheckResponse, user: User, host: str, *,
                     batch_id: int | None = None, acks: set[str] | None = None) -> None:
        rules = {level: sorted({issue.rule_code for issue in result.issues if issue.level == level})
                 for level in ("block", "warn", "ignore")}
        details = {"code_status": result.code_status, "company_id": result.company_id,
                   "rules": rules, "acknowledged": sorted(acks or ())}
        OplogService(session).write(user.id, ",".join(user.roles), "上传预检", "batch" if batch_id else "upload",
            str(batch_id) if batch_id else None, None, details, "拦截" if rules["block"] else "成功", host)

    def checked_preview(self, body: PrecheckRequest, actor: User, host: str,
                        resume_id: int | None = None) -> PrecheckResponse:
        with self.lock, self.database.session() as session:
            if resume_id is not None:
                self._batch(session, resume_id, actor)
            result = self.precheck(body, resume_id)
            if resume_id is None:
                selected = ("postop.supplement" if result.code_status == "exists" else "upload.historical_project"
                            if result.project_code == "H" or H_CODE.fullmatch(result.project_code) else "upload.new_project")
                self.auth.features.require(session, selected, business=True)
            self.log_precheck(session, result, actor, host, batch_id=resume_id)
            return result

    def _validate(self, body: PrecheckRequest, acks: list[str], resume_id: int | None = None,
                  project: Project | None = None) -> PrecheckResponse:
        result = self.precheck(body, resume_id, project)
        if result.code_status == "new" and any(issue.rule_code == "P02" for issue in result.issues):
            raise AppError("project_busy", "此立项编号已有进行中的首次入库批次", 409)
        blocks = [issue.model_dump() for issue in result.issues if issue.level == "block"]
        if blocks:
            raise AppError("preflight_blocked", "预检未通过，请修改后重新拖入", 422, blocks)
        missing = {issue.rule_code for issue in result.issues if issue.level == "warn"} - set(acks)
        if missing:
            raise AppError("acks_required", "请逐类勾选我已知晓", 422, sorted(missing))
        return result

    def _chunk_size(self, batch: Batch) -> int:
        return int(batch.payload.get("chunk_bytes", self.chunk_bytes))

    def body_limit(self, batch_id: int, login: LoginContext) -> int:
        # 已通过本次请求的 authorize_file；只借用冻结的长度限制，写入前仍重新鉴权。
        with self.lock:
            if self._pinned.get(batch_id) == login.session_id and batch_id in self._active:
                return self._active[batch_id].chunk_bytes
        with self.database.session() as session:
            batch = self._batch(session, batch_id, login.user)
            self._check_login(session, login, batch)
            self._require_turn(batch)
            return self._chunk_size(batch)

    async def receive(self, batch_id: int, file_id: int, index: int, stream: AsyncIterator[bytes],
                      login: LoginContext, host: str, size: int | None) -> dict[str, int]:
        from starlette.concurrency import run_in_threadpool

        active = self._active.get(batch_id)
        if active is None or self._pinned.get(batch_id) != login.session_id:
            # 复用原来的状态/权限错误，拒绝读取排队中的请求体。
            await run_in_threadpool(self.body_limit, batch_id, login)
            raise AppError("batch_not_uploading", "请重新核对批次进度", 409)

        def valid() -> bool:
            return not self._stop.is_set() and self._active.get(batch_id) is active

        async with self.budget.receiving(active, valid):
            blocks = self.budget.paced(stream, active, valid, active.chunk_bytes)
            data = await self.read_body(blocks, active.chunk_bytes, size)
            result = await run_in_threadpool(self.chunk, batch_id, file_id, index, data, login, host,
                                             transfer=active)
            result["parallel_files"] = self.budget.parallel(active)
            return result

    def metrics(self) -> dict:
        with self.lock:
            task, waiting = self.compute.summary()
            active = next(iter(self._active.values()), None)
            return {**self.monitor.report(), "task": task, "waiting_uploads": waiting,
                    "files": active.file_count if active else 0,
                    "completed": active.file_count - active.remaining if active else 0,
                    "total_bytes": active.total_bytes if active else 0,
                    "received": active.received if active else 0,
                    "chunk_bytes": active.chunk_bytes if active else None,
                    "parallel": self.budget.parallel(active) if active else None}

    def _turn(self, batch: Batch) -> UploadTurn:
        queued = bool(batch.payload.get("queued"))
        ahead, reason = self.compute.ahead(batch.id) if queued else (0, None)
        return UploadTurn(id=batch.id, status=batch.status, queued=queued, queue_ahead=ahead,
                          queue_reason=reason, resume_pending=queued and bool(batch.payload.get("resume_pending")))

    def _snapshot(self, session: Session, batch: Batch, token: str | None = None,
                  differences: dict[str, list[str]] | None = None) -> BatchResponse:
        session.flush()
        files = list(session.scalars(select(BatchFile).where(BatchFile.batch_id == batch.id).order_by(BatchFile.id)))
        file_by_id = {file.id: file for file in files}
        products = active_products(session, batch.id)
        proven = {product.id for product in products if product.batch_file_id in file_by_id
                  and has_visual_evidence(product, file_by_id[product.batch_file_id])}
        paused = (paused_ai_feature(session, batch.id, self.auth.features.unavailable(session))
                  if batch.status == AI else None)
        return BatchResponse(**self._turn(batch).model_dump(), ai_run=batch.payload.get("ai_run"), batch_no=batch.batch_no, project_code=batch.project_code,
            pause_reason=f"{FEATURES[paused].label}已暂停，批次进度已保留" if paused else None,
            folder_name=str(batch.payload["folder_name"]), original_folder_name=str(batch.payload["original_folder_name"]),
            won=batch.won, updated_at=batch.updated_at,
            terminated_at=batch.terminated_at, termination_reason=batch.termination_reason,
            files=[UploadFileResponse.model_validate(file) for file in files], kind=batch.kind, project_id=batch.project_id,
            company_id=batch.payload.get("upload_company_id"),
            directories=list(batch.payload.get("directories", [])), chunk_bytes=self._chunk_size(batch),
            parallel_files=batch.payload.get("parallel_files", self.auth.config.upload.parallel_files), upload_token=token, differences=differences,
            owner_id=batch.owner_id, uploader_id=batch.uploader_id, recommended_path=batch.recommended_path,
            tag_labels={field["key"]: field["label"] for field in batch.payload.get("ai_fields", [])},
            products=[BatchProductResponse.model_validate(product).model_copy(update={"visual_ai_succeeded":
                product.id in proven}) for product in products],
            ai_progress=AiProgress(items_total=sum(p.kind == "item" for p in products), items_done=sum(p.kind == "item" and p.id in proven for p in products),
                sets_total=sum(p.kind == "set" for p in products), sets_done=sum(p.kind == "set" and p.id in proven for p in products),
                failed=sum(p.ai_status == "failed" for p in products)))

    def thumbnail_status(self, batch_id: int, login: LoginContext) -> ThumbnailStates:
        with self.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            self._check_login(session, login)
            batch = session.get(Batch, batch_id)
            if batch is None:
                raise AppError("batch_not_found", "批次不存在", 404)
            user = session.get(User, login.user.id)
            if user is None or not user.enabled or not (
                "admin" in user.roles or user.id == batch.owner_id
                or "first_reviewer" in user.roles and (user.id == batch.first_reviewer_id or batch.status == "待初审")
                or "final_reviewer" in user.roles and (user.id == batch.final_reviewer_id or batch.status == "待终审")
            ):
                raise AppError("forbidden", "无权查看该批次缩略图", 403)
            rows = session.execute(select(BatchFile.id, BatchFile.thumb_status, BatchFile.thumb_error).where(
                BatchFile.batch_id == batch_id, BatchFile.thumb_status.is_not(None),
                BatchFile.removed.is_(False)).order_by(BatchFile.id))
            return ThumbnailStates(files=[ThumbnailState(id=i, thumb_status=s, thumb_error=e) for i, s, e in rows])

    def view(self, batch_id: int, actor: User) -> BatchResponse:
        with self.lock, self.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            batch = session.get(Batch, batch_id)
            if batch is None:
                raise AppError("batch_not_found", "批次不存在", 404)
            user = session.get(User, actor.id)
            if user is None or not user.enabled or not ("admin" in user.roles or user.id in (batch.owner_id, batch.uploader_id)
                or user.id == batch.first_reviewer_id and "first_reviewer" in user.roles
                or user.id == batch.final_reviewer_id and "final_reviewer" in user.roles):
                raise AppError("forbidden", "无权查看该批次", 403)
            detail = self._snapshot(session, batch)
            summary = batch_summaries(session, Batch.id == batch_id)[0]
            detail.display_status = summary.display_status
            detail.asset_status = summary.asset_status
            return detail

    @staticmethod
    def _description_batch(session: Session, batch_id: int, login: LoginContext) -> tuple[Batch, User]:
        UploadService._check_login(session, login)
        batch = session.get(Batch, batch_id)
        if batch is None:
            raise AppError("batch_not_found", "批次不存在", 404)
        user = session.get(User, login.user.id)
        if user is None or not user.enabled or user.id != batch.owner_id or not set(user.roles) & UPLOAD_ROLES:
            raise AppError("forbidden", "只有当前批次责任人可以填写主图描述", 403)
        if batch.kind not in {"ingest", "supplement"}:
            raise AppError("invalid_operation", "该批次不包含可描述的主图", 409)
        return batch, user

    @staticmethod
    def _description_view(session: Session, batch: Batch) -> PreDescriptionView:
        singles = batch.payload.get("ai_single", {})
        return PreDescriptionView(batch_id=batch.id, ai_run=batch.payload.get("ai_run"), status=batch.status, folder_name=batch.payload["folder_name"],
            kind=batch.kind, editable=descriptions.editable(batch), products=[
                PreDescriptionProduct(id=product.id, batch_file_id=file.id, kind=product.kind,
                    display_name=product.display_name, file_name=file.rel_path.rsplit("/", 1)[-1],
                    thumb_status=file.thumb_status, thumb_error=file.thumb_error, fingerprint=file.fingerprint,
                    description=product.pre_description, version=product.pre_description_version,
                    state=descriptions.state(product, file), ai_status=product.ai_status, ai_error=product.ai_error,
                    visual_ai_succeeded=has_visual_evidence(product, file),
                    ai_in_progress=batch.status == AI or str(product.id) in singles)
                for product, file in descriptions.products_for_batch(session, batch)])

    def pre_descriptions(self, batch_id: int, login: LoginContext) -> PreDescriptionView:
        with self.lock, self.database.session() as session:
            batch, _ = self._description_batch(session, batch_id, login)
            return self._description_view(session, batch)

    def save_pre_description(self, batch_id: int, product_id: int, body: PreDescriptionInput,
                             login: LoginContext, host: str) -> PreDescriptionView:
        text = descriptions.validated_text(body.description)
        with self._transfer(login, host) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            batch, user = self._description_batch(session, batch_id, login)
            self.auth.features.require(session, "ai.pre_description", business=True)
            if batch.status == AI or str(product_id) in batch.payload.get("ai_single", {}):
                raise AppError("ai_in_progress", "这张主图正在识别，识别结束后才能修改预描述", 409)
            if not descriptions.editable(batch):
                raise AppError("invalid_batch_state", "只有未提交的待处理批次可以编辑主图描述", 409)
            product = session.get(BatchProduct, product_id)
            file = session.get(BatchFile, product.batch_file_id) if product and product.batch_id == batch.id else None
            if not file or file.batch_id != batch.id or not descriptions.is_completed_main(file):
                raise AppError("product_not_found", "主图不存在、已移除或尚未完成上传", 404)
            if product.pre_description_version != body.version or file.fingerprint != body.fingerprint:
                raise AppError("pre_description_changed", "描述或主图已变化，请刷新后重新确认", 409)
            if not descriptions.valid_fingerprint(file):
                self._upgrade_fingerprint(session, batch, file, self.auth.pool.get(login.session_id), host,
                                          actor_id=user.id, session_id=login.session_id)
            if descriptions.state(product, file) == "ready" and text == product.pre_description:
                return self._description_view(session, batch)
            before = {"description": product.pre_description, "fingerprint": product.pre_description_fingerprint,
                      "version": product.pre_description_version, "by": product.pre_description_by,
                      "at": product.pre_description_at.isoformat() if product.pre_description_at else None,
                      "confirmation": product.tags_confirmation, "relation_confirm_kind": product.relation_confirm_kind}
            if product.ai_success_at is not None:
                before["vision"] = {"version": product.ai_description_version, "model": product.ai_model,
                    "fingerprint": product.ai_fingerprint, "at": product.ai_success_at.isoformat(),
                    "result": product.ai_raw_result}
            product.pre_description = text
            product.pre_description_by = user.id
            product.pre_description_at = utcnow()
            product.pre_description_fingerprint = file.fingerprint
            product.pre_description_version += 1
            product.ai_status, product.ai_error = descriptions.AWAITING_DESCRIPTION, None
            product.tags_confirmation = {key: {"status": "pending", "previous_value": value.get("previous_value")}
                                         for key, value in product.tags_confirmation.items()}
            if product.kind == "set":
                product.relation_confirmed, product.relation_confirm_kind = False, "pending"
            batch.updated_at = product.pre_description_at
            OplogService(session).write(user.id, ",".join(user.roles), "保存商品主图预描述", "batch_product",
                str(product.id), before, {"description": text, "file_id": file.id, "fingerprint": file.fingerprint,
                    "version": product.pre_description_version, "by": user.id, "at": product.pre_description_at.isoformat()},
                "成功", host)
            return self._description_view(session, batch)

    def retry_ai(self, batch_id: int, login: LoginContext, host: str, body: RetryAiInput | None = None) -> BatchResponse:
        with self._transfer(login, host) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            batch = session.get(Batch, batch_id)
            if batch is None:
                raise AppError("batch_not_found", "批次不存在", 404)
            user = session.get(User, login.user.id)
            if user is None or not user.enabled or not ("admin" in user.roles or user.id == batch.owner_id and set(user.roles) & {"uploader", "first_reviewer", "final_reviewer"}):
                raise AppError("forbidden", "只有上传人或管理员可以重试 AI", 403)
            if batch.kind not in {"ingest", "supplement"} or batch.status not in (AI, "待核对", "AI 处理失败") or self.ai is None:
                raise AppError("invalid_batch_state", "该批次当前不能重试 AI", 409)
            self._check_login(session, login)
            if batch.status == "待核对" and (user.id != batch.owner_id or not set(user.roles) & {"uploader", "first_reviewer", "final_reviewer"}):
                raise AppError("forbidden", "只有当前责任人可以重新识别核对中的批次", 403)
            self.auth.features.require(session, "ai.retry", business=True)
            if body is not None and body.expected_run != batch.payload.get("ai_run"):
                raise AppError("ai_run_changed", "此批次已开始新一轮识别，请查看最新进度", 409)
            self._verify_for_ai(session, batch, login, host)
            if batch.kind == "supplement" and not any(
                is_main_image(file) and not file.removed and file.conflict != "duplicate"
                for file in session.scalars(select(BatchFile).where(BatchFile.batch_id == batch.id))
            ):
                raise AppError("main_image_required", "补充批次没有待识别主图", 409)
            self.ai.start_batch(session, batch, user, host, session_id=login.session_id)
            OplogService(session).write(user.id, ",".join(user.roles), "重试整批 AI", "batch", str(batch.id), None, {"status": AI}, "成功", host)
            return self._snapshot(session, batch)

    def _fs(self, batch: Batch) -> NasFs:
        if batch.upload_session_id is None:
            raise NasSessionExpired("请重新登录后继续上传")
        return self.auth.pool.get(batch.upload_session_id)

    def _root(self, batch: Batch) -> str:
        return self.paths.join(Region.TEMP, batch.batch_no, str(batch.payload["folder_name"]))

    def _file_path(self, batch: Batch, file: BatchFile) -> str:
        return self.paths.join(Region.TEMP, batch.batch_no, str(batch.payload["folder_name"]), file.rel_path)

    def _restore_parent(self, fs: NasFs, file: BatchFile, login: LoginContext, host: str) -> bool:
        """仅在首写打开失败时重新授权。已接收过其他文件的目录不能当空目录补建。"""
        with self._transfer(login, host) as session:
            batch, current, active_fs = self._receiving(session, file.batch_id, login, file.id)
            if active_fs is not fs or current.bytes_received or current.upload_status == "done" or current.rel_path != file.rel_path:
                return False
            root = self._root(batch)
            parents = current.rel_path.split("/")[:-1]
            occupied = [name.casefold() for name in session.scalars(select(BatchFile.rel_path).where(
                BatchFile.batch_id == batch.id, BatchFile.removed.is_(False),
                or_(BatchFile.bytes_received > 0, BatchFile.upload_status == "done")))]
        if not parents or not fs.stat(root).is_dir:
            return False
        restored = False
        for index in range(1, len(parents) + 1):
            relative = "/".join(parents[:index])
            directory = root + "/" + relative
            status = fs.stat_optional(directory)
            if status is None:
                prefix = relative.casefold() + "/"
                if any(name.startswith(prefix) for name in occupied):
                    raise AppError("file_size_mismatch", "已上传文件所在目录已变化，请重新拖入文件夹核对", 409)
                try:
                    fs.mkdir(directory)
                except NasAlreadyExists:
                    pass  # 并发创建时仍须重新核对路径和目录类型。
                status = fs.stat(directory)
                restored = True
            if not status.is_dir:
                return False
        return restored

    def _require_turn(self, batch: Batch) -> None:
        if batch.status != UPLOADING or batch.payload.get("queued") or not self.compute.owns(batch.id):
            raise AppError("batch_not_uploading", "批次当前不在上传中，请等待排队完成或继续上传", 409)

    def _request_turn(self, session: Session, batch: Batch, host: str, *, resume: bool = False) -> bool:
        self._activity[batch.id] = time.monotonic()
        if self.compute.request(batch.id, "项目上传与指纹校验"):
            return True
        if not batch.payload.get("queued") or resume and not batch.payload.get("resume_pending"):
            batch.status = UPLOADING
            batch.payload = {**batch.payload, "queued": True, "resume_pending": resume}
            self._log(session, batch, "排队等待上传", "uploader", host)
        return False

    def _activate(self, session: Session, batch: Batch, host: str) -> None:
        if not self._request_turn(session, batch, host):
            return
        if batch.id not in self._pinned:
            if batch.upload_session_id is None:
                raise NasSessionExpired("请重新登录后继续上传")
            self.auth.pool.pin(batch.upload_session_id)
            self._pinned[batch.id] = batch.upload_session_id
        fs = self._fs(batch)
        root = self._root(batch)
        session.flush()
        # 浏览器有时只提供文件，不提供父目录。每个目标目录仅在激活时准备一次。
        folders = set(batch.payload.get("directories", []))
        rows = session.execute(select(BatchFile.rel_path, BatchFile.size, BatchFile.bytes_received,
                                      BatchFile.upload_status).where(BatchFile.batch_id == batch.id))
        count = total = received = remaining = 0
        for path, size, offset, status in rows:
            if "/" in path:
                folders.add(path.rsplit("/", 1)[0])
            count += 1
            total += size
            received += offset
            remaining += status != "done"
        for directory in sorted(folders or {""}):
            target = root + "/" + directory if directory else root
            if fs.stat_optional(target) is None:
                fs.mkdir(target, recursive=True)
        self._active[batch.id] = ActiveTransfer(self._chunk_size(batch),
            int(batch.payload.get("parallel_files", self.auth.config.upload.parallel_files)),
            count, total, received, remaining)
        if batch.kind == "supplement":
            # 项目操作锁在整批期间保持，续传重新读取，后续冻结和入库仍独立核对。
            self._catalogs[batch.id] = catalog_files(session, batch.project_id)
        batch.status = UPLOADING
        batch.payload = {**batch.payload, "queued": False, "resume_pending": False}
        self._activity[batch.id] = time.monotonic()
        self._log(session, batch, "开始上传", "uploader", host)
        self._finish_if_ready(session, batch, host)

    def _release(self, batch_id: int) -> None:
        self._active.pop(batch_id, None)
        self._catalogs.pop(batch_id, None)
        for key in tuple(self._hashes):
            if key[0] == batch_id:
                self._hashes.pop(key)
        self._activity.pop(batch_id, None)
        if batch_id not in self._writing:
            self.compute.release(batch_id)
        pinned = self._pinned.pop(batch_id, None)
        if pinned is not None:
            self.auth.pool.unpin(pinned)

    def _end_io(self, batch_id: int) -> None:
        # 会话在 NAS 写入/续传核验中途注销时，等正在进行的 I/O 退出后才可放行下一个项目。
        self._writing.discard(batch_id)
        if batch_id not in self._activity:
            self.compute.release(batch_id)

    def _finish_if_ready(self, session: Session, batch: Batch, host: str, *, completing: bool = False) -> None:
        # 计数仅用于略过扫描，最终状态始终由同一事务内的真实明细决定。
        progress = self._active.get(batch.id)
        if progress and progress.remaining > int(completing):
            return
        session.flush()
        unfinished = session.scalar(select(BatchFile.id).where(BatchFile.batch_id == batch.id, BatchFile.upload_status != "done").limit(1))
        if unfinished is None:
            batch.status = STAGED
            descriptions.products_for_batch(session, batch, initialize=True)
            batch.payload = {**batch.payload, "upload_token_hash": None, "queued": False}
            self._log(session, batch, "上传已暂存", "uploader", host)
            # 最后一次提交失败时仍保留批次席位和摘要，允许原请求安全重试。
            event.listen(session, "after_commit", lambda _: self._release(batch.id), once=True)

    @staticmethod
    def _active_ingest(session: Session, code: str, exclude: int | None = None) -> bool:
        query = select(Batch.id).where(Batch.op_lock_key == f"ingest:{code}", Batch.lock_active == true())
        if exclude is not None:
            query = query.where(Batch.id != exclude)
        return session.scalar(query.limit(1)) is not None

    @staticmethod
    def _next_h_code(session: Session, year: int) -> str:
        stmt = insert(HCodeSequence).values(year=year, last_sequence=1)
        number = session.scalar(stmt.on_conflict_do_update(index_elements=[HCodeSequence.year],
                                set_={"last_sequence": HCodeSequence.last_sequence + 1}).returning(HCodeSequence.last_sequence))
        if number is None or number > 9999:
            raise AppError("h_code_exhausted", "该年份历史编号已用完", 409)
        return f"H{year:04d}-{number:04d}"

    @staticmethod
    def _historical_manifest_digest(body: CreateBatchRequest) -> str:
        data = body.model_dump(mode="json", exclude={"files", "acks"})
        data["automatic_company"] = "company_id" not in body.model_fields_set
        data["files"] = sorted((entry.model_dump(mode="json") for entry in body.files), key=lambda entry: entry["rel_path"])
        data["acks"] = sorted(set(body.acks))
        encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def create(self, body: CreateBatchRequest, login: LoginContext, host: str,
               project_id: int | None = None, *, creation_key: str | None = None) -> BatchResponse:
        with self.lock, ExitStack() as on_error:
            with self.database.session() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                user = session.get(User, login.user.id)
                self._check_login(session, login)
                if user is None or not user.enabled or not set(user.roles) & {"uploader", "first_reviewer", "final_reviewer"}:
                    raise AppError("forbidden", "当前账号没有上传权限", 403)
                intent = {}
                if creation_key and project_id is None and folder_code(body.folder_name) == "H":
                    self.auth.features.require(session, "upload.historical_project", business=True)
                    intent = {"creation_key_hash": token_hash(creation_key),
                              "creation_manifest_hash": self._historical_manifest_digest(body)}
                    previous = session.scalar(select(Batch).where(Batch.uploader_id == user.id,
                        Batch.kind == "ingest", Batch.payload["creation_key_hash"].as_string() == intent["creation_key_hash"]))
                    if previous is not None:
                        if previous.payload["creation_manifest_hash"] != intent["creation_manifest_hash"]:
                            raise AppError("upload_intent_changed", "本次历史项目的上传清单或选项已变化，请重新确认创建", 409)
                        OplogService(session).write(user.id, ",".join(user.roles), "重复创建请求定位到原上传批次",
                            "batch", str(previous.id), None, {"project_code": previous.project_code}, "成功", host)
                        # 令牌只在首次返回。原批次继续走同账号的前缀核验和令牌轮换。
                        return self._snapshot(session, previous)
                project = project_for_supplement(session, project_id) if project_id is not None else None
                if project is not None and active_batch_id(session, project.id) is not None:
                    raise AppError("project_busy", "此项目已有未完成的操作批次", 409)
                if project is not None and not self.auth.pool.get(login.session_id).stat(
                        self.paths.join(Region.FORMAL, project.current_path)).is_dir:
                    raise NasNotFound("正式项目目录不存在")
                result = self._validate(body, body.acks, project=project)
                code = result.project_code
                if project is not None:
                    feature = "postop.supplement"
                elif code == "H" or H_CODE.fullmatch(code):
                    feature = "upload.historical_project"
                else:
                    feature = "upload.new_project"
                self.auth.features.require(session, feature, business=True)
                if project is None and code == "H":
                    if body.historical_year is None:
                        raise AppError("historical_year_required", "请选择历史项目实际所属年份", 422)
                    code = self._next_h_code(session, body.historical_year)
                elif project is None and (match := H_CODE.fullmatch(code)):
                    # 用户可能重新提交已经改名的 H 目录，计数器不回退。
                    statement = insert(HCodeSequence).values(year=int(match[1]), last_sequence=int(match[2]))
                    session.execute(statement.on_conflict_do_update(index_elements=[HCodeSequence.year],
                        set_={"last_sequence": func.max(HCodeSequence.last_sequence, statement.excluded.last_sequence)}))
                if project is None and self._active_ingest(session, code):
                    raise AppError("project_busy", "此立项编号已有进行中的首次入库批次", 409)
                if project is None and session.scalar(select(Project.id).where(Project.project_code == code)) is not None:
                    raise AppError("project_exists", "该项目已入库，请从项目页发起补充", 409)
                folder = project.folder_name if project is not None else ProjectFolder(
                    code, result.company_name, result.project_name).name()
                if project is None and any(issue.level == "block" for issue in check(folder, body.files)):
                    raise AppError("preflight_blocked", "新编号后的路径不符合预检要求", 422)
                token = secrets.token_urlsafe(32)
                batch = Batch(batch_no=secrets.token_hex(16), project_code=code, kind="supplement" if project is not None else "ingest", status=UPLOADING,
                    project_id=project_id, owner_id=user.id, uploader_id=user.id,
                    upload_session_id=login.session_id, temp_path="", won=project.won if project is not None else body.won,
                    payload={**intent, "folder_name": folder, "original_folder_name": body.folder_name, "queued": False,
                             "directories": [item.rel_path for item in body.files if item.is_dir], "upload_token_hash": token_hash(token),
                             "historical_year": body.historical_year if result.project_code == "H" else None},
                    recommended_path=result.category_path(project.won if project is not None else body.won))
                if result.company_id is not None or "company_id" in body.model_fields_set:
                    batch.payload["upload_company_id"] = result.company_id
                session.add(batch); session.flush()
                # 数据库提交前的任何失败都要释放队列和 NAS 会话，避免复用批次 ID 时串号。
                on_error.callback(self._release, batch.id)
                batch.batch_no = f"B{utcnow():%Y%m%d}-{batch.id:06d}"
                batch.temp_path = batch.batch_no + "/" + folder
                batch.payload = {**batch.payload, "chunk_bytes": self.chunk_bytes,
                                 "parallel_files": self.auth.config.upload.parallel_files}
                for item in body.files:
                    if not item.is_dir and not ignored(item):
                        session.add(BatchFile(batch_id=batch.id, rel_path=item.rel_path, size=item.size, mtime=item.mtime))
                acks = {issue.rule_code for issue in result.issues if issue.level == "warn"}
                for code_ack in sorted(acks):
                    session.add(PreflightAck(batch_id=batch.id, rule_code=code_ack))
                self.log_precheck(session, result, user, host, batch_id=batch.id, acks=acks)
                self._log(session, batch, "创建上传批次", ",".join(user.roles), host)
                self._activate(session, batch, host)
                response = self._snapshot(session, batch, token if batch.status != STAGED else None)
            on_error.pop_all()
            return response

    def state(self, batch_id: int, login: LoginContext, host: str, *, compact: bool = False) -> BatchResponse | UploadTurn:
        with self._transfer(login, host) as session:
            batch = self._batch(session, batch_id, login.user)
            self._check_login(session, login, batch)
            if batch.payload.get("queued") and not batch.payload.get("resume_pending"):
                self._activate(session, batch, host)
            elif batch.status == UPLOADING and batch.payload.get("queued") and not self.compute.owns(batch.id):
                # 到号后必须继续提交续传证明，只轮询不能一直占用席位。
                self._activity[batch.id] = time.monotonic()
            return self._turn(batch) if compact else self._snapshot(session, batch)

    @staticmethod
    def _list_scope(session: Session, actor: User, role: Role | None = None) -> ColumnElement[bool]:
        user = session.get(User, actor.id)
        if user is None or not user.enabled:
            raise AppError("forbidden", "当前账号没有此操作权限", 403)
        roles = set(user.roles)
        if roles & UPLOAD_ROLES:
            roles.add(Role.UPLOADER)
        selected = role or Role.UPLOADER
        if selected not in roles:
            raise AppError("forbidden", "当前账号没有所选角色", 403)
        return {
            Role.UPLOADER: or_(Batch.uploader_id == user.id, Batch.owner_id == user.id),
            Role.FIRST_REVIEWER: Batch.first_reviewer_id == user.id,
            Role.FINAL_REVIEWER: Batch.final_reviewer_id == user.id,
            Role.ADMIN: true(),
        }[selected]

    def summaries(self, actor: User, role: Role | None = None, status: str | None = None) -> list[BatchSummary]:
        with self.lock, self.database.session() as session:
            scope = self._list_scope(session, actor, role)
            if status:
                scope = scope & (Batch.status == status)
            return batch_summaries(session, scope)

    def list(self, actor: User, role: Role | None = None, status: str | None = None) -> list[BatchResponse]:
        with self.lock, self.database.session() as session:
            scope = self._list_scope(session, actor, role)
            query = select(Batch).where(scope)
            if status is not None:
                query = query.where(Batch.status == status)
            return [self._snapshot(session, batch) for batch in session.scalars(query.order_by(Batch.id.desc()))]

    def _file_context(self, session: Session, batch_id: int, login: LoginContext, file_id: int, *,
                      committing: bool = False) -> tuple[Batch, BatchFile]:
        # 每次读和提交各作一次主键关联查询；NAS I/O 前后不共用权限快照。
        row = session.execute(select(Batch, BatchFile, User, UserSession).select_from(Batch)
            .outerjoin(BatchFile, BatchFile.id == file_id).outerjoin(User, User.id == login.user.id)
            .outerjoin(UserSession, UserSession.id == login.session_id).where(Batch.id == batch_id)).first()
        if not row:
            raise AppError("batch_not_found", "批次不存在", 404)
        batch, file, user, token = row
        self._owned(batch, login.user.id, user)
        self._check_session(token, login, batch, committing)
        if file is None or file.batch_id != batch_id:
            raise AppError("file_not_found", "文件不存在于该批次", 404)
        return batch, file

    def _receiving(self, session: Session, batch_id: int, login: LoginContext, file_id: int) -> tuple[Batch, BatchFile, NasFs]:
        batch, file = self._file_context(session, batch_id, login, file_id)
        self._require_turn(batch)
        if batch.id not in self._pinned:
            if batch.upload_session_id is None:
                raise NasSessionExpired("请重新登录后继续上传")
            self.auth.pool.pin(batch.upload_session_id)
            self._pinned[batch.id] = batch.upload_session_id
        self._activity[batch.id] = time.monotonic()
        return batch, file, self._fs(batch)

    async def read_body(self, stream: AsyncIterator[bytes], limit: int, size: int | None = None) -> bytes | bytearray:
        if size is not None and not 0 <= size <= limit:
            raise AppError("chunk_too_large", "分片超过配置大小", 413)
        data: bytes | bytearray = b""
        received = 0
        async for block in stream:
            if not block:
                continue
            end = received + len(block)
            if end > limit:
                raise AppError("chunk_too_large", "分片超过配置大小", 413)
            if size is not None and end > size:
                raise AppError("invalid_chunk", "分片与声明长度不一致", 422)
            if size is not None and (received or end < size):
                if not received:
                    data = bytearray(size)
                memoryview(data)[received:end] = block
            elif not data:
                data = block
            else:
                if isinstance(data, bytes):
                    data = bytearray(data)
                data.extend(block)
            received = end
        if size is not None and received != size:
            raise AppError("invalid_chunk", "分片接收不完整", 422)
        return data

    def _repair(self, session: Session, batch: Batch, file: BatchFile, fs: NasFs, host: str) -> None:
        path = self._file_path(batch, file)
        entry = fs.stat_optional(path)
        actual = entry.size if entry else 0
        expected = file.bytes_received
        if actual != expected:
            # 短于已确认前缀时无法证明剩余部分仍与原文件相同。保留现场，重新核对清单。
            if actual < expected or file.upload_status == "done":
                raise AppError("file_size_mismatch", "临时文件长度已变化，请重新拖入文件夹核对", 409)
            with fs.open_write(path, append=True) as stream:
                stream.truncate(expected)
            key = (batch.id, file.id)
            cached = self._hashes.get(key)
            if cached and cached.offset == expected:
                # 截尾改变了文件版本。保留浏览器已传字节摘要，以便完成时回读并比对。
                self._hashes[key] = ChunkDigest(expected, cached.digest, None)
            self._log(session, batch, "校正分片偏移", "uploader", host)

    @contextmanager
    def _transfer(self, login: LoginContext, host: str) -> Iterator[Session]:
        with self.lock:
            try:
                with self.database.session() as session:
                    yield session
            except NasSessionExpired:
                # 文件写失败则事务回滚，保留已确认的偏移，由重登录后的续传校正残留分片。
                self.auth.disconnect(login.session_id, host)
                raise

    @contextmanager
    def _batch_transfer(self, batch_id: int) -> Iterator[None]:
        # 只在短临界区取得批次锁。等待同一批次的写入时不占用全局锁。
        with self.lock:
            lock = self._batch_locks.get(batch_id)
            if lock is None:
                lock = threading.Lock()
                self._batch_locks[batch_id] = lock
        with lock:
            yield

    @contextmanager
    def _io(self, batch_id: int, login: LoginContext, host: str) -> Iterator[None]:
        """在准备事务退出前登记清理，提交失败也释放写入标记和会话引用。"""
        self.auth.pool.pin(login.session_id)
        self._writing.add(batch_id)
        try:
            yield
        except NasSessionExpired:
            self.auth.disconnect(login.session_id, host)
            raise
        finally:
            with self.lock:
                self._end_io(batch_id)
                self.auth.pool.unpin(login.session_id)

    def chunk(self, batch_id: int, file_id: int, index: int, data: bytes | bytearray,
              login: LoginContext, host: str, *, transfer: ActiveTransfer | None = None) -> dict[str, int]:
        with self._batch_transfer(batch_id), ExitStack() as cleanup:
            key = (batch_id, file_id)
            with self._transfer(login, host) as session:
                batch, file, fs = self._receiving(session, batch_id, login, file_id)
                if transfer is not None and self._active.get(batch_id) is not transfer:
                    raise AppError("upload_token_invalid", "上传批次已恢复，请重新核对进度", 409)
                chunk_size = self._chunk_size(batch)
                offset = index * chunk_size
                length = min(chunk_size, file.size - offset)
                if index < 0 or length <= 0 or len(data) != length:
                    raise AppError("invalid_chunk", "分片长度或序号不正确", 422)
                path = self._file_path(batch, file)
                if offset != file.bytes_received:
                    self._repair(session, batch, file, fs, host)
                received = file.bytes_received
                cached = self._hashes.get(key)
                cleanup.enter_context(self._io(batch_id, login, host))
            if offset < received and offset + len(data) <= received:
                with fs.open_read(path, offset=offset) as stream:
                    if stream.read(len(data)) == data:
                        return {"bytes_received": received}
                raise AppError("chunk_content_mismatch", "已接收的分片内容不同，请重新拖入文件夹核对", 409)
            if offset != received:
                raise AppError("upload_offset_conflict", "分片偏移不一致", 409, {"bytes_received": received})
            try:
                before, after = fs.append_chunk(path, offset, data,
                    restore_parent=lambda: self._restore_parent(fs, file, login, host))
            except NasOffsetMismatch:
                # 只对写前已确认没有追加的偏移异常校正。写后异常留给下次请求核对。
                with self._transfer(login, host) as session:
                    batch, file, fs = self._receiving(session, batch_id, login, file_id)
                    self._repair(session, batch, file, fs, host)
                    received = file.bytes_received
                    cached = self._hashes.get(key)
                if received != offset:
                    raise AppError("upload_offset_conflict", "分片偏移不一致", 409, {"bytes_received": received})
                before, after = fs.append_chunk(path, offset, data)
            # 保存已接收字节的摘要。文件版本有断层时，完成阶段必须回读并比对。
            digest = hashlib.sha256() if offset == 0 else cached.digest.copy() if cached and cached.offset == offset else None
            trusted = offset == 0 or bool(before and cached and cached.version and before.version == cached.version)
            if digest is not None:
                digest.update(data)
            with self._transfer(login, host) as session:
                batch, file = self._file_context(session, batch_id, login, file_id, committing=True)
                self._require_turn(batch)
                if file.bytes_received != offset:
                    raise AppError("upload_offset_conflict", "上传进度已变化，请重新核对", 409)
                file.bytes_received = offset + len(data)
                file.upload_status = "partial"
                self._log(session, batch, "接收上传分片", "uploader", host)
            # 事务提交后才推进缓存；注销期间不重新创建已释放的状态。
            with self.lock:
                self._confirmed_bytes += len(data)
                if progress := self._active.get(batch_id):
                    progress.received += len(data)
                    if digest is not None:
                        self._hashes[key] = ChunkDigest(file.bytes_received, digest, after.version if trusted else None)
            return {"bytes_received": file.bytes_received}

    def _completion(self, session: Session, batch: Batch, file: BatchFile, compact: bool) -> FileCompletion | BatchResponse:
        if not compact:
            return self._snapshot(session, batch)
        return FileCompletion(batch_id=batch.id, batch_status=batch.status, file=UploadFileResponse.model_validate(file))

    def _verified_digest(self, fs: NasFs, path: str, file: BatchFile, cache: ChunkDigest | None,
                         restore_parent: Callable[[], bool]) -> str:
        if file.bytes_received != file.size:
            raise AppError("file_size_mismatch", "文件尚未完整到达，请继续上传", 409, {"bytes_received": file.bytes_received})
        stat = fs.stat_optional(path)
        if file.size == 0 and stat is None:
            # 追加模式不会截断检查后恰好出现的非空文件。
            fs.append_chunk(path, 0, b"", restore_parent=restore_parent)
            stat = fs.stat(path)
        if stat is None or stat.is_dir or stat.size != file.size:
            raise AppError("file_size_mismatch", "临时文件大小已变化，请重新核对上传", 409, {"bytes_received": file.bytes_received})
        if cache and cache.offset == file.size and cache.version and cache.version == stat.version:
            return cache.digest.hexdigest()
        actual = fingerprint(fs, path, file.size)
        if fs.stat(path) != stat or (cache and cache.offset == file.size and actual != cache.digest.hexdigest()):
            raise AppError("fingerprint_unverified", "临时文件内容已变化，请重新拖入文件夹核对", 409)
        return actual

    def complete(self, batch_id: int, file_id: int, login: LoginContext, host: str, *,
                 compact: bool = False) -> FileCompletion | BatchResponse:
        with self._batch_transfer(batch_id), ExitStack() as cleanup:
            with self._transfer(login, host) as session:
                batch, file = self._file_context(session, batch_id, login, file_id)
                if file.upload_status == "done" and batch.status in (STAGED, UPLOADING):
                    if batch.status == UPLOADING:
                        self._require_turn(batch)
                    if self.thumbs is not None and file.conflict != "duplicate":
                        self.thumbs.enqueue(session, batch, file)
                    return self._completion(session, batch, file, compact)
                self._require_turn(batch)
                fs = self._fs(batch)
                path = self._file_path(batch, file)
                cache = self._hashes.get((batch_id, file_id))
                cleanup.enter_context(self._io(batch_id, login, host))
            digest = self._verified_digest(fs, path, file, cache, lambda: self._restore_parent(fs, file, login, host))
            with self._transfer(login, host) as session:
                batch, file, _ = self._receiving(session, batch_id, login, file_id)
                self._record_fingerprint(batch, file, digest)
                file.upload_status = "done"
                if batch.kind == "supplement":
                    classify_file(file, self._catalogs[batch.id].get(file.rel_path.casefold()))
                record_upload(session, login.user.id, batch.batch_no, file.rel_path, digest, file.size,
                              "extra" if batch.kind == "supplement" else "new",
                              folder_name=str(batch.payload["folder_name"]))
                self._log(session, batch, "文件上传完成", "uploader", host)
                if self.thumbs is not None and file.conflict != "duplicate":
                    self.thumbs.enqueue(session, batch, file)
                self._finish_if_ready(session, batch, host, completing=True)
                result = self._completion(session, batch, file, compact)
            with self.lock:
                if progress := self._active.get(batch_id):
                    progress.remaining = max(0, progress.remaining - 1)
                self._hashes.pop((batch_id, file_id), None)
            return result

    def pause(self, batch_id: int, login: LoginContext, host: str) -> BatchResponse:
        with self._batch_transfer(batch_id), self.lock, self.database.session() as session:
            batch = self._batch(session, batch_id, login.user)
            self._check_login(session, login, batch)
            if batch.status == UPLOADING:
                batch.status = INTERRUPTED
                batch.payload = {**batch.payload, "queued": False, "resume_pending": False, "upload_token_hash": None}
                self._log(session, batch, "暂停上传", "uploader", host)
                self._release(batch.id)
            return self._snapshot(session, batch)

    def terminate(self, batch_id: int, login: LoginContext, reason: str, host: str, *,
                  confirmed: bool = False) -> BatchResponse:
        with self._batch_transfer(batch_id), self.lock, self.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            batch = self._batch(session, batch_id, login.user)
            self._check_login(session, login)
            if batch.status == TERMINATED:
                return self._snapshot(session, batch)
            if batch.kind != "ingest" and not confirmed:
                raise AppError("termination_confirmation_required", "请二次确认终止整个操作批次", 422)
            if batch.status not in TERMINATABLE:
                raise AppError("invalid_batch_state", "该状态不能终止批次", 409)
            before = {"status": batch.status}
            batch.status, batch.terminated_at, batch.termination_reason = TERMINATED, utcnow(), reason
            if self.ai is not None:
                self.ai.cancel_jobs(session, batch, "批次已终止", login.user.id, host)
            batch.payload = {**batch.payload, "upload_token_hash": None, "queued": False}
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "终止批次", "batch", str(batch.id),
                                       before, {"status": TERMINATED, "reason": reason}, "成功", host)
            if self.thumbs is not None:
                self.thumbs.invalidate(batch.id)
            self._release(batch.id)
            return self._snapshot(session, batch)

    @staticmethod
    def _record_fingerprint(batch: Batch, file: BatchFile, digest: str) -> None:
        if file.fingerprint is not None and file.fingerprint_kind != "full":
            previous = dict(batch.payload.get("legacy_fingerprints", {}))
            previous[str(file.id)] = {"value": file.fingerprint, "kind": file.fingerprint_kind or "legacy_unknown"}
            batch.payload = {**batch.payload, "legacy_fingerprints": previous}
        file.fingerprint, file.fingerprint_kind = digest, "full"
        # 新版读取 batch_files.fingerprint_kind；历史批次已有的映射仅在升级旧指纹时订正。
        kinds = batch.payload.get("fingerprint_kinds")
        if isinstance(kinds, dict) and str(file.id) in kinds and kinds[str(file.id)] != "full":
            batch.payload = {**batch.payload, "fingerprint_kinds": {**kinds, str(file.id): "full"}}

    def _upgrade_fingerprint(self, session: Session, batch: Batch, file: BatchFile, fs: NasFs, host: str, *,
                             actor_id: int | None = None, session_id: int | None = None) -> None:
        if descriptions.valid_fingerprint(file):
            return
        path = self._file_path(batch, file)
        if (entry := fs.stat_optional(path)) is None or entry.size != file.size:
            raise AppError("fingerprint_unverified", "临时文件已变化，无法核实完整指纹", 409)
        old_digest = file.fingerprint
        # 续传期间复用本批次席位。旧批次在核对时补算已持有账号锁，不能在锁内阻塞。
        scope = nullcontext() if self.compute.owns(batch.id) else self.compute.foreground("补算文件指纹", timeout=0)
        with scope:
            self._record_fingerprint(batch, file, fingerprint(fs, path, file.size))
        if self.thumbs is not None and old_digest != file.fingerprint:
            file.thumb_status, file.thumb_error, file.thumb_fingerprint = None, None, None
            self.thumbs.enqueue(session, batch, file, actor_id=actor_id, session_id=session_id)
        self._log(session, batch, "补算文件完整 SHA-256", "uploader", host)

    def _verify_for_ai(self, session: Session, batch: Batch, login: LoginContext, host: str) -> None:
        files = list(session.scalars(select(BatchFile).where(BatchFile.batch_id == batch.id)))
        if batch.kind == "ingest" and not any(descriptions.is_completed_main(file) for file in files):
            raise AppError("main_image_required", "首次入库必须保留至少一张主图", 409)
        for file in files:
            if file.removed:
                continue
            if file.upload_status != "done" or file.bytes_received != file.size:
                raise AppError("file_not_completed", "须完成所有文件上传后再确认", 409)
            if is_main_image(file) and file.size == 0:
                raise AppError("invalid_main_image", "主图文件为空", 409, {"file_id": file.id})
            if not descriptions.valid_fingerprint(file):
                if batch.uploader_id != login.user.id:
                    raise AppError("fingerprint_unverified", "历史批次须由上传人补算完整指纹后才能重试 AI", 409)
                batch.upload_session_id = login.session_id
                self._upgrade_fingerprint(session, batch, file, self.auth.pool.get(login.session_id), host)
            if is_main_image(file) and file.thumb_status == "done" and file.thumb_fingerprint != file.fingerprint:
                if batch.uploader_id != login.user.id:
                    raise AppError("thumb_unverified", "旧送审图须由上传人重新核实后才能重试 AI", 409)
                batch.upload_session_id = login.session_id
        self._check_login(session, login)

    def confirm(self, batch_id: int, login: LoginContext, host: str) -> BatchResponse:
        with self._transfer(login, host) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            batch = self._batch(session, batch_id, login.user)
            self._check_login(session, login)
            if batch.status != STAGED:
                raise AppError("invalid_batch_state", "只有已暂存批次可以确认", 409)
            self._verify_for_ai(session, batch, login, host)
            if batch.kind == "supplement":
                current = catalog_files(session, batch.project_id)
                files = list(session.scalars(select(BatchFile).where(BatchFile.batch_id == batch.id)))
                for file in files:
                    classify_file(file, current.get(file.rel_path.casefold()))
                unresolved = [file.id for file in files if file.conflict == "conflict" and file.conflict_choice is None]
                if unresolved:
                    raise AppError("conflict_choice_required", "请明确选择替换或另存冲突文件", 409, {"file_ids": unresolved})
                if not any(is_main_image(file) and not file.removed and file.conflict != "duplicate" for file in files):
                    self.auth.features.require(session, "review.edit", business=True)
                    batch.status = "待核对"
                    self._log(session, batch, "确认补充资料直接核对", "uploader", host)
                    return self._snapshot(session, batch)
            self.auth.features.require(session, "ai.batch_tag", business=True)
            batch.status = AI
            if self.ai is not None:
                self.ai.start_batch(session, batch, login.user, host, session_id=login.session_id)
            self._log(session, batch, "确认开始 AI 处理", "uploader", host)
            return self._snapshot(session, batch)

    def _resumable(self, session: Session, batch_id: int, body: ResumeRequest, login: LoginContext) -> Batch:
        batch = self._batch(session, batch_id, login.user)
        self._check_login(session, login)
        if batch.status not in (UPLOADING, INTERRUPTED):
            raise AppError("invalid_batch_state", "该批次不能继续上传", 409)
        if batch.status == UPLOADING and batch.upload_session_id != login.session_id:
            raise AppError("upload_session_mismatch", "批次正在其他设备上传，请先在原设备暂停", 409)
        if body.folder_name not in (batch.payload["folder_name"], batch.payload["original_folder_name"]):
            raise AppError("folder_mismatch", "请重新拖入同一个项目文件夹", 422)
        return batch

    @staticmethod
    def _read_prefix(fs: NasFs, path: str, length: int) -> HashState | None:
        digest = hashlib.sha256()
        with fs.open_read(path) as stream:
            while length:
                block = stream.read(min(length, 1024 * 1024))
                if not block:
                    return None
                length -= len(block)
                digest.update(block)
        return digest

    def _resume_differences(self, batch_id: int, body: ResumeRequest, login: LoginContext, host: str) -> dict[str, list[str]] | BatchResponse:
        reads: list[tuple[BatchFile, str, PrefixProof]] = []
        changed: list[str] = []
        with self._transfer(login, host) as session:
            batch = self._resumable(session, batch_id, body, login)
            project = project_for_supplement(session, batch.project_id) if batch.kind == "supplement" else None
            preflight = self._validate(body, body.acks, batch.id, project)
            acks = {issue.rule_code for issue in preflight.issues if issue.level == "warn"}
            self.log_precheck(session, preflight, login.user, host, batch_id=batch.id, acks=acks)
            # 续传按本次请求的时间重新入队。未轮到时不读取 NAS，不接受分片；
            # 前端保留清单及前缀证明，轮到后再次提交，状态轮询本身无权跳过核验。
            batch.upload_session_id = login.session_id
            if not self._request_turn(session, batch, host, resume=True):
                return self._snapshot(session, batch)
            self._writing.add(batch_id)
            batch.status = UPLOADING
            batch.payload = {**batch.payload, "queued": True, "resume_pending": True}
            old = {file.rel_path: file for file in session.scalars(select(BatchFile).where(BatchFile.batch_id == batch.id))}
            new = {file.rel_path: file for file in body.files if not file.is_dir and not ignored(file)}
            for path in old.keys() & new.keys():
                file = old[path]
                proof = body.prefixes.get(path)
                if file.size != new[path].size or file.mtime != new[path].mtime:
                    changed.append(path)
                elif file.bytes_received:
                    if proof is None or proof.length != file.bytes_received:
                        changed.append(path)
                    elif file.upload_status == "done" and descriptions.valid_fingerprint(file) and proof.sha256 != file.fingerprint:
                        changed.append(path)
                    else:
                        reads.append((file, self._file_path(batch, file), proof))
            directories = sorted(item.rel_path for item in body.files if item.is_dir)
            differences = {"added": sorted(new.keys() - old.keys()), "missing": sorted(old.keys() - new.keys()),
                           "changed": sorted(changed), "directories": [] if sorted(batch.payload.get("directories", [])) == directories
                           else ["空目录或目录清单变化"]}
            if not reads:
                return differences
            fs = self.auth.pool.pin(login.session_id)
        # 大文件读取只占用计算席位和本批次的锁；其他账号可以继续登录、保存和排队。
        try:
            for file, path, proof in reads:
                entry = fs.stat_optional(path)
                digest = self._read_prefix(fs, path, proof.length) if entry and entry.size >= proof.length else None
                if digest is None or digest.hexdigest() != proof.sha256 or fs.stat(path) != entry:
                    changed.append(file.rel_path)
                elif file.upload_status != "done":
                    with self.lock:
                        self._hashes[(batch_id, file.id)] = ChunkDigest(proof.length, digest, entry.version)
        except NasSessionExpired:
            self.auth.disconnect(login.session_id, host)
            raise
        finally:
            self.auth.pool.unpin(login.session_id)
        differences["changed"] = sorted(changed)
        return differences

    def resume(self, batch_id: int, body: ResumeRequest, login: LoginContext, host: str) -> BatchResponse:
        with self._batch_transfer(batch_id):
            try:
                result = self._resume_differences(batch_id, body, login, host)
                if isinstance(result, BatchResponse):
                    return result
                return self._apply_resume(batch_id, body, login, host, result)
            except Exception:
                with self.lock, self.database.session() as session:
                    if batch_id in self._writing:
                        batch = session.get(Batch, batch_id)
                        if batch is not None and batch.status == UPLOADING:
                            self._interrupt(session, batch, host)
                        else:
                            self._release(batch_id)
                raise
            finally:
                with self.lock:
                    self._end_io(batch_id)

    def _apply_resume(self, batch_id: int, body: ResumeRequest, login: LoginContext, host: str,
                      differences: dict[str, list[str]]) -> BatchResponse:
        with self._transfer(login, host) as session:
            batch = self._resumable(session, batch_id, body, login)
            old = {file.rel_path: file for file in session.scalars(select(BatchFile).where(BatchFile.batch_id == batch.id))}
            new = {file.rel_path: file for file in body.files if not file.is_dir and not ignored(file)}
            fs = self.auth.pool.get(login.session_id)
            confirmation_changed = body.confirmed_differences is not None and body.confirmed_differences != differences
            if any(differences.values()) and (not body.accept_changes or confirmation_changed):
                self._interrupt(session, batch, "等待确认续传清单差异")
                return self._snapshot(session, batch, differences=differences)
            if any(differences.values()):
                missing = set(differences["missing"])
                for path in differences["missing"] + differences["changed"]:
                    target = self._file_path(batch, old[path])
                    if fs.exists(target):
                        fs.delete(target)
                    self._hashes.pop((batch.id, old[path].id), None)
                    if self.thumbs is not None:
                        self.thumbs.invalidate(batch.id, old[path].id)
                    if path in missing:
                        session.delete(old.pop(path))
                    else:
                        old[path].size = new[path].size
                        old[path].mtime = new[path].mtime
                        old[path].bytes_received = 0
                        old[path].upload_status = "pending"
                        old[path].fingerprint = None
                        old[path].fingerprint_kind = None
                        old[path].thumb_fingerprint = None
                        old[path].thumb_status = None
                        old[path].thumb_error = None
                        old[path].conflict = old[path].conflict_choice = None
                for path in differences["added"]:
                    file = BatchFile(batch_id=batch.id, rel_path=path, size=new[path].size, mtime=new[path].mtime)
                    session.add(file)
                    old[path] = file
                directories = [item.rel_path for item in body.files if item.is_dir]
                retained = set(directories)
                retained.update(path[:i] for path in new for i, ch in enumerate(path) if ch == "/")
                for directory in sorted(batch.payload.get("directories", []), key=len, reverse=True):
                    if directory not in retained:
                        target = self._root(batch) + "/" + directory
                        if fs.exists(target):
                            fs.delete(target, recursive=True)
                batch.payload = {**batch.payload, "directories": directories}
            session.flush()
            for file in old.values():
                if file.upload_status != "done":
                    self._repair(session, batch, file, fs, host)
                elif (entry := fs.stat_optional(self._file_path(batch, file))) is None or entry.size != file.size:
                    file.upload_status = "pending"; file.bytes_received = 0; file.fingerprint = None
                    file.fingerprint_kind = None
                    file.thumb_status = None; file.thumb_error = None; file.thumb_fingerprint = None
                    file.conflict = file.conflict_choice = None
                    if self.thumbs is not None:
                        self.thumbs.invalidate(batch.id, file.id)
                else:
                    self._upgrade_fingerprint(session, batch, file, fs, host)
            present_acks = set(session.scalars(select(PreflightAck.rule_code).where(PreflightAck.batch_id == batch.id)))
            for code in set(body.acks) - present_acks:
                if code in {"P08", "P09"}:
                    session.add(PreflightAck(batch_id=batch.id, rule_code=code))
            token = secrets.token_urlsafe(32)
            batch.payload = {**batch.payload, "upload_token_hash": token_hash(token)}
            self._activate(session, batch, host)
            self._log(session, batch, "继续上传", "uploader", host)
            return self._snapshot(session, batch, token if batch.status != STAGED else None, differences)

    def session_closed(self, session_id: int, host: str) -> None:
        with self.lock, self.database.session() as session:
            for batch in session.scalars(select(Batch).where(Batch.upload_session_id == session_id, Batch.status == UPLOADING)):
                self._interrupt(session, batch, host)

    def _interrupt(self, session: Session, batch: Batch, host: str) -> None:
        batch.status = INTERRUPTED
        batch.payload = {**batch.payload, "queued": False, "upload_token_hash": None, "resume_pending": False}
        self._log(session, batch, "上传中断", "system", host)
        self._release(batch.id)

    def _sweep(self) -> None:
        while not self._stop.is_set():
            try:
                self.monitor.tick(self._confirmed_bytes)
                self.expire_idle()
            except Exception:
                logging.getLogger("nas_workbench").warning("上传超时检查未完成，将在下一轮重试")
            self._stop.wait(3)

    def expire_idle(self) -> None:
        with self.lock, self.database.session() as session:
            for batch_id, last in tuple(self._activity.items()):
                if batch_id in self._writing:
                    continue
                batch = session.get(Batch, batch_id)
                if batch is None or batch.status != UPLOADING:
                    self._release(batch_id)
                    continue
                login = session.get(UserSession, batch.upload_session_id) if batch.upload_session_id is not None else None
                if (active := self._active.get(batch_id)) and active.reading:
                    last = max(last, active.heartbeat)
                if login is None or login.revoked_at is not None or time.monotonic() - last > 60:
                    self._interrupt(session, batch, "上传请求或登录超时")

    def shutdown(self) -> None:
        self._stop.set()
        self._thread.join()
        with self.lock:
            with self.database.session() as session:
                for batch in session.scalars(select(Batch).where(Batch.status == UPLOADING)):
                    self._interrupt(session, batch, "服务停止")
            self._hashes.clear()
