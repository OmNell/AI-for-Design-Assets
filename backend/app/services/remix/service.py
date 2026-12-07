"""会话写事务只负责受理、合并和提交；NAS 和模型调用始终在事务外。"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from typing import Iterator

from pydantic import ValidationError
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.db.models import (Job, RemixAction, RemixConfirmation, RemixMessage, RemixRun,
                           RemixSession, User, UserSession, utcnow)
from app.errors import AppError
from app.services.ai.client import AiCallError
from app.services.ai.field_catalog import FIXED_FIELDS
from app.services.auth.service import LoginContext, is_expired
from app.services.jobs import JobContext, JobFailure
from app.services.oplog import OplogService
from . import ai
from .plan import Plan, confirmation_problem, merge_plan
from .source import RemixSource

FEATURE = "catalog.remix"
KIND = "remix_prompt"
ACTIVE = ("queued", "generating", "reviewing", "revising")
PHASES = {"checking": "reviewing", "unapproved": "unchecked"}


def conflict(message: str) -> AppError:
    return AppError("remix_conflict", message, 409)


def ensure_revision(room: RemixSession, expected: int) -> None:
    if room.revision != expected:
        raise conflict("方案已在其他窗口更新，请刷新核对后再试")


def request_digest(operation: str, payload: dict) -> str:
    raw = json.dumps([operation, payload], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def summary(room: RemixSession) -> dict:
    return {k: getattr(room, k) for k in ("id", "product_id", "file_id", "revision", "updated_at")}


def run_view(run: RemixRun) -> dict:
    return {k: getattr(run, k) for k in ("id", "revision", "status", "prompt", "issues", "calls", "revisions", "error")}


class RemixService:
    def __init__(self, catalog, ai_service, jobs, redactor_factory=None):
        self.auth, self.db = catalog.auth, catalog.auth.database
        self.source = RemixSource(catalog, redactor_factory=redactor_factory)
        self.ai, self.jobs = ai_service, jobs

    @contextmanager
    def write(self) -> Iterator[Session]:
        # 与 JobQueue 保持相同加锁次序；BEGIN IMMEDIATE 也保护不同连接的幂等键。
        with self.auth.lock, self.db.session() as db:
            db.execute(text("BEGIN IMMEDIATE"))
            yield db

    def access(self, db: Session, login: LoginContext, *, write: bool = False) -> None:
        token = db.get(UserSession, login.session_id)
        user = db.get(User, login.user.id)
        if (not user or not user.enabled or not token or token.user_id != user.id
                or token.revoked_at or is_expired(token.expires_at)):
            raise AppError("session_expired", "登录已失效，请重新登录", 401)
        self.auth.features.require(db, FEATURE, business=True)
        if write and self.auth.config.recovery.read_only:
            raise AppError("recovery_read_only", "恢复只读期间无法修改二创方案", 403)

    def owner(self, db: Session, sid: int, login: LoginContext) -> RemixSession:
        self.access(db, login)
        room = db.get(RemixSession, sid)
        if not room or room.owner_id != login.user.id:
            raise AppError("remix_missing", "二创会话不存在或无权查看", 404)
        return room

    def authorized(self, sid: int, login: LoginContext, host: str) -> RemixSession:
        with self.db.session() as db:
            room = self.owner(db, sid, login)
        self.source.authorize(room.product_id, room.file_id, room.fingerprint, login, host)
        return room

    @staticmethod
    def log(db, login, host, name, sid, state="成功"):
        OplogService(db).write(login.user.id, ",".join(login.user.roles), name, "remix_session",
                               str(sid), None, None, state, host)

    def replay(self, db, login, key, digest):
        action = db.scalar(select(RemixAction).where(RemixAction.owner_id == login.user.id,
                                                     RemixAction.request_key == key))
        if action and action.digest != digest:
            raise conflict("同一请求编号已用于其他内容，请重新操作")
        if action and action.state == "failed":
            raise AppError("remix_attempt_failed", action.error or "上次操作失败，请明确重试", 409)
        return action

    @staticmethod
    def record(db, room, op, key, digest, pending=False, run_id=None):
        item = RemixAction(owner_id=room.owner_id, session_id=room.id, operation=op,
                           request_key=key, digest=digest, state="pending" if pending else "done",
                           result=None if pending else {"revision": room.revision, "run_id": run_id})
        db.add(item)
        db.flush()
        return item

    def create(self, login, host, product_id, file_id, key):
        digest = request_digest("create", {"product_id": product_id, "file_id": file_id})
        with self.db.session() as db:
            self.access(db, login, write=True)
            prior = self.replay(db, login, key, digest)
        if prior:
            return self.detail(prior.session_id, login, host, request_key=key)
        fingerprint, facts = self.source.bind(product_id, file_id, login, host)
        with self.write() as db:
            self.access(db, login, write=True)
            prior = self.replay(db, login, key, digest)
            if prior:
                sid = prior.session_id
            else:
                room = RemixSession(owner_id=login.user.id, product_id=product_id, file_id=file_id,
                                    fingerprint=fingerprint, source=facts, plan=Plan().model_dump())
                db.add(room)
                db.flush()
                sid = room.id
                self.record(db, room, "create", key, digest)
                self.log(db, login, host, "新建二创方向", sid)
        return self.detail(sid, login, host, request_key=key)

    def list(self, login, host, product_id, file_id):
        fingerprint = self.source.current_fingerprint(product_id, file_id, login, host)
        with self.db.session() as db:
            self.access(db, login)
            rooms = list(db.scalars(select(RemixSession).where(RemixSession.owner_id == login.user.id,
                        RemixSession.product_id == product_id, RemixSession.file_id == file_id,
                        RemixSession.fingerprint == fingerprint)
                        .order_by(RemixSession.updated_at.desc(), RemixSession.id.desc())))
        return [summary(room) for room in rooms]

    def detail(self, sid, login, host, *, request_key=None):
        self.authorized(sid, login, host)
        with self.db.session() as db:
            room = self.owner(db, sid, login)
            messages = db.scalars(select(RemixMessage).where(RemixMessage.session_id == sid).order_by(RemixMessage.id))
            runs = db.scalars(select(RemixRun).where(RemixRun.session_id == sid).order_by(RemixRun.id.desc()))
            last = db.scalar(select(RemixAction).where(RemixAction.session_id == sid, RemixAction.operation == "messages")
                             .order_by(RemixAction.id.desc()).limit(1))
            receipt = None
            if request_key is not None:
                action = db.scalars(select(RemixAction).where(RemixAction.owner_id == room.owner_id,
                    RemixAction.session_id == sid, RemixAction.request_key == request_key)).one()
                result = action.result or {}
                receipt = {"request_id": request_key, "operation": action.operation, "state": action.state,
                           "revision": result.get("revision"), "run_id": result.get("run_id")}
            facts = room.source
            tags = [{"label": FIXED_FIELDS.get(key, key), "value": entry["value"], "source": entry["source"]}
                    for key, entry in facts.get("confirmed_tags", {}).items()]
            return {**summary(room), "receipt": receipt, "created_at": room.created_at, "observation": room.observation,
                    "model_mode": self.auth.config.ai_mode, "image_egress_allowed": self.auth.config.remix.allow_images,
                    "plan": room.plan, "sources": room.sources, "confirmed_revision": room.confirmed_revision,
                    "source": {"product_name": facts["product_name"], "file_name": facts["file_name"],
                               "description": facts.get("description", ""), "description_source": facts.get("description_source", ""), "tags": tags},
                    "messages": [{k: getattr(m, k) for k in ("id", "role", "content", "options", "questions")}
                                 for m in messages], "runs": [run_view(r) for r in runs],
                    "pending_message": bool(last and last.state == "pending"), "message_error": last.error if last else None}

    @staticmethod
    def merge(db, room, changes, origin):
        try:
            merged = merge_plan(room.plan, changes)
        except ValidationError:
            raise AppError("invalid_remix_plan", "方案字段或参考方式不正确，请核对后再试", 422) from None
        delta = {k: origin for k in merged if merged[k] != room.plan.get(k)}
        if not delta:
            return
        room.plan = merged
        room.sources = {**room.sources, **delta}
        room.revision += 1
        room.confirmed_revision = None
        db.execute(update(RemixRun).where(RemixRun.session_id == room.id, RemixRun.status != "stale")
                   .values(status="stale"))

    def change(self, sid, login, host, operation, key, expected, changes=None):
        self.authorized(sid, login, host)
        digest = request_digest(operation, {"sid": sid, "revision": expected, "changes": changes})
        with self.write() as db:
            room = self.owner(db, sid, login)
            self.access(db, login, write=True)
            if not self.replay(db, login, key, digest):
                ensure_revision(room, expected)
                run_id = None
                if operation == "plan":
                    self.merge(db, room, changes, "人工编辑")
                else:
                    self.ensure_no_dialogue(db, sid)
                    if operation == "confirm":
                        if problem := confirmation_problem(room.plan):
                            raise AppError("remix_plan_conflict", problem, 409)
                        if room.confirmed_revision != expected:
                            db.add(RemixConfirmation(session_id=sid, revision=expected, actor_id=login.user.id,
                                snapshot={"plan": room.plan, "sources": room.sources, "facts": self.source.model_facts(room.source),
                                          "observation": room.observation, "fingerprint": room.fingerprint}))
                            room.confirmed_revision = expected
                    else:
                        run_id = self.enqueue(db, room, login)
                self.record(db, room, operation, key, digest, run_id=run_id)
                self.log(db, login, host, {"plan":"编辑二创方案", "confirm":"确认二创方案", "runs":"申请生成二创提示词"}[operation], sid)
        return self.detail(sid, login, host, request_key=key)

    @staticmethod
    def ensure_no_dialogue(db, sid):
        if db.scalar(select(RemixAction.id).where(RemixAction.session_id == sid, RemixAction.state == "pending")):
            raise conflict("本轮对话正在处理，请稍后继续")

    def enqueue(self, db, room, login):
        if room.revision != room.confirmed_revision:
            raise conflict("请先确认当前版本的方案")
        last_status = db.scalar(select(RemixRun.status).where(RemixRun.session_id == room.id,
            RemixRun.revision == room.revision).order_by(RemixRun.id.desc()).limit(1))
        if last_status in ACTIVE:
            raise conflict("已有提示词任务正在处理，请查看进度")
        if last_status == "needs_user":
            raise conflict("请先回答评审问题并更新方案，再确认生成")
        fixed = db.scalar(select(RemixConfirmation).where(RemixConfirmation.session_id == room.id,
                                                          RemixConfirmation.revision == room.revision))
        run = RemixRun(session_id=room.id, confirmation_id=fixed.id, revision=room.revision, status="queued")
        db.add(run)
        db.flush()
        self.jobs.enqueue(KIND, {"run_id": run.id}, login.user.id, session=db, run_as_session_id=login.session_id)
        return run.id

    def message(self, sid, login, host, key, expected, message):
        room = self.authorized(sid, login, host)
        digest = request_digest("messages", {"sid": sid, "revision": expected, "text": message})
        with self.write() as db:
            room = self.owner(db, sid, login)
            self.access(db, login, write=True)
            prior = self.replay(db, login, key, digest)
            if not prior:
                ensure_revision(room, expected)
                self.ensure_no_dialogue(db, sid)
                history = [{"role": m.role, "content": m.content, "options": m.options, "questions": m.questions} for m in reversed(list(db.scalars(
                    select(RemixMessage).where(RemixMessage.session_id == sid)
                    .order_by(RemixMessage.id.desc()).limit(16))))]
                action = self.record(db, room, "messages", key, digest, pending=True)
                db.add(RemixMessage(session_id=sid, action_id=action.id, role="user", content=message))
                self.log(db, login, host, "受理二创对话", sid)
        if prior:
            return self.detail(sid, login, host, request_key=key)
        def guard():
            current = self.authorized(sid, login, host)
            ensure_revision(current, expected)
        try:
            image = None
            config = self.auth.config.remix
            if config.allow_images and not room.observation:
                image = self.source.preview(room.product_id, room.file_id, room.fingerprint, login, host)
            payload = {"facts": self.source.model_facts(room.source), "draft": room.plan,
                              "history": history, "message": message, "observation": room.observation}
            reply = ai.dialogue(self.ai.client(), config, **payload, image=image, guard=guard, clean=self.source.clean_for_model)
            guard()
            with self.write() as db:
                room = self.owner(db, sid, login)
                self.access(db, login, write=True)
                ensure_revision(room, expected)
                self.merge(db, room, reply.proposed_changes, "本轮用户要求")
                if image and reply.observation:
                    room.observation = reply.observation
                room.updated_at = utcnow()
                db.add(RemixMessage(session_id=sid, action_id=action.id, role="assistant", content=reply.assistant_message,
                    options=reply.options, questions=reply.questions, changes=reply.proposed_changes))
                completed = db.get(RemixAction, action.id)
                completed.state, completed.result = "done", {"revision": room.revision, "run_id": None}
                self.log(db, login, host, "完成二创对话", sid)
        except Exception as exc:
            error = exc.message if isinstance(exc, (AppError, AiCallError)) else "模型配置或响应异常，本轮未更新方案，请重试"
            with self.write() as db:
                failed = db.get(RemixAction, action.id)
                failed.state, failed.error = "failed", error
                self.log(db, login, host, "二创对话失败", sid, "失败")
            if isinstance(exc, AppError):
                raise
            raise AppError("remix_ai_failed", error, 503) from None
        return self.detail(sid, login, host, request_key=key)

    def recover(self):
        with self.write() as db:
            db.execute(update(RemixAction).where(RemixAction.state == "pending")
                       .values(state="failed", error="服务已重启，本轮对话中断，请重试"))

    @staticmethod
    def job_changed(db: Session, job: Job):
        if job.status == "failed":
            db.execute(update(RemixRun).where(RemixRun.id == job.payload["run_id"], RemixRun.status.in_(ACTIVE))
                       .values(status="failed", error=job.error or "任务中断，请重试"))

    def worker(self, ctx: JobContext):
        rid = ctx.job.payload["run_id"]
        with self.db.session() as db:
            run = db.get(RemixRun, rid)
            if not run or run.status != "queued":
                return
            fixed = db.get(RemixConfirmation, run.confirmation_id)
            login = LoginContext(db.get(User, ctx.job.run_as_user_id), ctx.job.run_as_session_id)
        def checkpoint(step):
            self.authorized(run.session_id, login, "二创任务")
            with self.write() as db:
                room = self.owner(db, run.session_id, login)
                self.access(db, login, write=True)
                current = db.get(RemixRun, rid)
                if room.confirmed_revision != run.revision or current.status not in ACTIVE:
                    raise conflict("方案已修改，本次任务已过期")
                current.status = PHASES.get(step.status, step.status)
                current.prompt, current.issues = step.candidate, step.issues
                current.calls, current.revisions, current.error = step.calls, step.revisions, step.error
                current.provenance = {"model": step.model, "templates": step.templates}
        try:
            self.authorized(run.session_id, login, "二创任务")
            snap = fixed.snapshot
            payload = {"plan": snap["plan"], "facts": snap["facts"], "observation": snap["observation"]}
            outcome = ai.run_loop(self.ai.client(), self.auth.config.remix, **payload, on_step=checkpoint,
                                  clean=self.source.clean_for_model)
            if outcome.status == "failed":
                raise JobFailure(outcome.error or "模型任务失败，可在二创页面重试", retryable=False)
        except AppError as exc:
            raise JobFailure(exc.message, retryable=False) from None

    def result(self, sid, login, host, *, verify_content=False):
        room = self.authorized(sid, login, host)
        if verify_content and self.source.current_fingerprint(room.product_id, room.file_id, login, host) != room.fingerprint:
            raise conflict("所选原图已变更，请重新选择图片并确认方案")
        with self.db.session() as db:
            room = self.owner(db, sid, login)
            run = db.scalar(select(RemixRun).where(RemixRun.session_id == sid).order_by(RemixRun.id.desc()).limit(1))
            if not run or run.status != "ready" or run.revision != room.confirmed_revision or run.revision != room.revision:
                raise conflict("当前版本尚未通过检查或已过期，请确认方案并生成提示词")
            return {"prompt": run.prompt, "revision": run.revision, "run_id": run.id}
