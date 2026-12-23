"""运行参数及每日调度，共用持久任务队列。"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Literal
from zipfile import BadZipFile, ZipFile

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import BackupRecord, Batch, Job, Project, Setting, User, utcnow
from app.errors import AppError
from app.schemas.maintenance import BackupSchedule
from app.services.auth.service import AuthService
from app.services.jobs import JobQueue
from app.services.features.jobs import maintenance_feature, runnable
from app.services.oplog import OplogService
from app.services.upload.service import UploadService
from app.services.upload.resources import UploadPolicy

SYSTEM_KEY = "system_runtime"
UPLOAD_POLICY_KEY = "upload_resources"
ASSET_RECOVERY_CONFIRMED = "asset_recovery_confirmed"
PUBLICATION_BACKUP_PENDING = "publication_backup_pending"
PUBLISHED_STATES = ("active", "voided", "deleted")
# 当前部署约定为中国标准时间。固定偏移可在缺少 IANA 数据的 Windows 上运行。
CST = timezone(timedelta(hours=8), "Asia/Shanghai")
SystemJob = Literal["inspection", "backup"]


class SystemParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_hours: int = Field(ge=1, le=168)
    chunk_mb: int = Field(ge=1, le=128)
    parallel_files: int = Field(ge=1, le=32)
    upload_policy: UploadPolicy = Field(default_factory=UploadPolicy)
    overdue_days: int = Field(ge=1, le=365)
    cooling_days: int = Field(ge=30, le=3650)
    inspection_time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    backup_time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    timezone: Literal["Asia/Shanghai"] = "Asia/Shanghai"


def daily_time(value: str) -> str:
    match = re.fullmatch(r"(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*", value)
    if match is None:
        raise ValueError("调度配置必须是每日固定时分的 cron 表达式")
    minute, hour = map(int, match.groups())
    return f"{hour:02}:{minute:02}"


def backup_allowed(session: Session, config: Settings) -> bool:
    return backup_blocked_reason(session, config) is None


def backup_blocked_reason(session: Session, config: Settings) -> str | None:
    if config.recovery.read_only:
        return "当前实例为恢复只读模式，已停止写入 NAS 备份区。"
    if config.mode == "dev":
        return None
    published = session.scalar(select(func.count(Project.id)).where(
        Project.ingested_at.is_not(None), Project.status.in_(PUBLISHED_STATES)))
    if not published:
        return "本地没有已发布资产，暂不能创建生产备份。"
    confirmation = session.scalar(select(Setting).where(Setting.key == ASSET_RECOVERY_CONFIRMED))
    verified = confirmation.value is True if confirmation is not None else _has_local_archive(session, config, published)
    if verified:
        return None
    return "正式资产尚未核验一致，请在资产恢复与索引管理中处理差异并重新扫描。"


def _has_local_archive(session: Session, config: Settings, published: int) -> bool:
    from app.services.backup.format import BACKUP_NAME, read_manifest

    receipts = session.scalars(select(BackupRecord).where(BackupRecord.verified_at.is_not(None),
        BackupRecord.local_retained.is_(True), BackupRecord.fingerprint.is_not(None))
        .order_by(BackupRecord.id.desc()).limit(7))
    for receipt in receipts:
        if not BACKUP_NAME.fullmatch(receipt.name):
            continue
        filename = config.paths.data_dir / "backup-stage" / receipt.name
        try:
            if filename.is_symlink() or filename.stat().st_size != receipt.size:
                continue
            with ZipFile(filename) as archive:
                original = read_manifest(archive)["identities"].get("projects", {}).get("count")
            if type(original) is int and 0 < original <= published:
                return True
        except (OSError, ValueError, BadZipFile, AttributeError, NotImplementedError):
            continue
    return False


class SystemService:
    def __init__(self, auth: AuthService, queue: JobQueue) -> None:
        self.auth, self.queue = auth, queue
        self.upload: UploadService | None = None
        config = auth.config
        with auth.database.session() as session:
            row = session.scalar(select(Setting).where(Setting.key == SYSTEM_KEY))
            data = SystemParameters.model_validate(row.value) if row else SystemParameters(
                session_hours=config.server.session_hours, chunk_mb=config.upload.chunk_mb,
                parallel_files=config.upload.parallel_files, overdue_days=config.review.overdue_days,
                cooling_days=config.purge.cooling_days, inspection_time=daily_time(config.schedule.inspection),
                backup_time=daily_time(config.schedule.backup))
            if row is None:
                session.add(Setting(key=SYSTEM_KEY, value=data.model_dump(exclude={"upload_policy"}), encrypted=False))
            policy = session.scalar(select(Setting).where(Setting.key == UPLOAD_POLICY_KEY))
            if policy:
                data.upload_policy = UploadPolicy.model_validate(policy.value)
            elif (data.chunk_mb, data.parallel_files) == (16, 2):
                data.upload_policy = UploadPolicy(mode="balanced")
        self.scheduler = BackgroundScheduler(timezone=CST)
        self._apply(data)

    def _apply(self, data: SystemParameters) -> None:
        config = self.auth.config
        config.server.session_hours = data.session_hours
        config.upload.chunk_mb = data.chunk_mb
        if self.upload is not None:
            self.upload.chunk_bytes = data.chunk_mb * 1024 * 1024
            self.upload.budget.configure(data.upload_policy)
        config.upload.parallel_files = data.parallel_files
        config.review.overdue_days = data.overdue_days
        config.purge.cooling_days = data.cooling_days
        self.parameters = data
        for kind, value in (("inspection", data.inspection_time), ("backup", data.backup_time)):
            hour, minute = map(int, value.split(":"))
            self.scheduler.add_job(self._scheduled, CronTrigger(hour=hour, minute=minute, timezone=CST),
                                   args=[kind], id=kind, replace_existing=True,
                                   coalesce=True, max_instances=1, misfire_grace_time=45)

    def resources(self, actor: User) -> dict:
        with self.auth.database.session() as session:
            self.queue._require_admin(session, actor)
            queued = session.scalar(select(func.count(Job.id)).where(Job.status == "queued"))
            running = list(session.scalars(select(Job.kind).where(Job.status == "running")))
        if self.upload is None:
            raise AppError("upload_unavailable", "上传服务未启动", 503)
        return {**self.upload.metrics(), "waiting_jobs": queued, "running": running}

    def save(self, body: SystemParameters, actor: User, host: str) -> SystemParameters:
        with self.auth.lock:
            with self.auth.database.session() as session:
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                self.queue._require_admin(session, actor)
                self.auth.features.require(session, "ops.system_settings_edit")
                row = session.scalar(select(Setting).where(Setting.key == SYSTEM_KEY))
                before = row.value
                if (before["chunk_mb"], before["parallel_files"]) != (body.chunk_mb, body.parallel_files):
                    for batch in session.scalars(select(Batch).where(Batch.lock_active.is_(True), Batch.temp_path != "")):
                        if "chunk_bytes" not in batch.payload:
                            batch.payload = {**batch.payload, "chunk_bytes": before["chunk_mb"] * 1024 * 1024,
                                             "parallel_files": before["parallel_files"]}
                # 旧客户端保存普通参数时保留已有策略。旧程序也能读取原 system_runtime。
                if "upload_policy" not in body.model_fields_set:
                    body.upload_policy = self.parameters.upload_policy
                preset = {"eco": (16, 1), "balanced": (16, 2), "performance": (16, 3)}.get(body.upload_policy.mode)
                if preset and preset != (body.chunk_mb, body.parallel_files):
                    body.upload_policy = body.upload_policy.model_copy(update={"mode": "custom"})
                policy = session.scalar(select(Setting).where(Setting.key == UPLOAD_POLICY_KEY))
                if policy is None:
                    policy = Setting(key=UPLOAD_POLICY_KEY, encrypted=False)
                    session.add(policy)
                policy.value = body.upload_policy.model_dump()
                row.value = body.model_dump(exclude={"upload_policy"})
                OplogService(session).write(actor.id, "admin", "更新系统参数", "settings", SYSTEM_KEY,
                                            self.parameters.model_dump(), body.model_dump(), "成功", host)
            self._apply(body)
        return body

    def trigger(self, kind: SystemJob, actor: User | None = None, host: str = "定时调度",
                slot: str | None = None) -> Job | None:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if actor is not None:
                self.queue._require_admin(session, actor)
            feature = maintenance_feature(kind, scheduled=actor is None)
            blocked = self.auth.features.unavailable(session)
            if feature in blocked:
                if actor is not None:
                    raise self.auth.features.disabled_error(feature)
                return None
            if kind == "backup" and not self.backup_allowed(session):
                if actor is not None:
                    raise AppError("backup_unconfirmed", "资产库尚未完成核验、没有已发布资产或处于只读模式，不能写入 NAS 备份区", 409)
                return None
            if slot:
                key = f"schedule_last_{kind}"
                last = session.scalar(select(Setting).where(Setting.key == key))
                if last and last.value == slot:
                    return None
                if last:
                    last.value = slot
                else:
                    session.add(Setting(key=key, value=slot, encrypted=False))
            existing = session.scalar(select(Job).where(Job.kind == kind,
                or_(Job.status == "running", and_(Job.status == "queued", runnable(blocked)))).limit(1))
            if existing:
                if actor:
                    raise AppError("maintenance_busy", "此任务已在等待或执行", 409)
                return None
            job = self.queue.enqueue(kind, {"requested_by": actor.id if actor else None, "slot": slot, "exclusive": True}, session=session)
            if actor:
                OplogService(session).write(actor.id, "admin", "手动触发维护", "job", str(job.id), None,
                                            {"kind": kind}, "成功", host)
            return job

    def backup_allowed(self, session: Session) -> bool:
        return backup_allowed(session, self.auth.config)

    def next_backup_at(self) -> datetime:
        trigger = self.scheduler.get_job("backup").trigger
        return trigger.get_next_fire_time(None, datetime.now(CST))

    def backup_schedule(self) -> BackupSchedule:
        with self.auth.lock, self.auth.database.session() as session:
            last_verified = session.scalar(select(func.max(BackupRecord.verified_at)).join(Job)
                                           .where(Job.status == "done"))
            reason = backup_blocked_reason(session, self.auth.config)
            return BackupSchedule(last_success_at=last_verified, next_scheduled_at=self.next_backup_at(),
                paused=bool(reason) or "ops.backup_schedule" in self.auth.features.unavailable(session),
                write_blocked_reason=reason)

    def schedule_after_publication(self, session: Session) -> None:
        if (not self.auth.config.recovery.backup_on_publication or not self.backup_allowed(session)
                or "ops.backup_on_publication" in self.auth.features.unavailable(session)):
            return
        active = self._active_backup(session)
        if active == "queued":
            return
        pending = session.scalar(select(Setting).where(Setting.key == PUBLICATION_BACKUP_PENDING))
        if pending is None:
            pending = Setting(key=PUBLICATION_BACKUP_PENDING, value=True, encrypted=False)
            session.add(pending)
        if active is None:
            self._enqueue_publication_backup(session, pending)

    def _active_backup(self, session: Session) -> str | None:
        eligible = runnable(self.auth.features.unavailable(session))
        return session.scalar(select(Job.status).where(Job.kind == "backup",
            or_(Job.status == "running", and_(Job.status == "queued", eligible))).limit(1))

    def _enqueue_publication_backup(self, session: Session, pending: Setting) -> None:
        try:
            with session.begin_nested():
                delay = self.auth.config.recovery.backup_delay_minutes
                self.queue.enqueue("backup", {"requested_by": None, "slot": None, "exclusive": True, "source": "publication"},
                    scheduled_at=utcnow() + timedelta(minutes=delay), session=session)
                session.delete(pending)
        except AppError as exc:
            logging.getLogger("nas_workbench").warning("正式发布后的备份未入队（%s）", exc.code)

    def flush_publication_backup(self, session: Session) -> None:
        pending = session.scalar(select(Setting).where(Setting.key == PUBLICATION_BACKUP_PENDING))
        if (pending is not None and self.auth.config.recovery.backup_on_publication
                and "ops.backup_on_publication" not in self.auth.features.unavailable(session)
                and self._active_backup(session) is None and self.backup_allowed(session)):
            self._enqueue_publication_backup(session, pending)

    def backup_job_changed(self, session: Session, job: Job) -> None:
        if job.status in ("done", "failed"):
            self.flush_publication_backup(session)

    def tick(self, when: datetime) -> None:
        now = when.astimezone(CST)
        minute = now.strftime("%H:%M")
        slot = now.strftime("%Y-%m-%d %H:%M")
        data = self.parameters
        if minute == data.inspection_time:
            self.trigger("inspection", slot=slot)
        if minute == data.backup_time:
            self.trigger("backup", slot=slot)

    def _scheduled(self, kind: SystemJob) -> None:
        try:
            now = datetime.now(CST)
            if now.strftime("%H:%M") == getattr(self.parameters, f"{kind}_time"):
                self.trigger(kind, slot=now.strftime("%Y-%m-%d %H:%M"))
        except Exception as exc:
            logging.getLogger("nas_workbench").error("维护调度失败，类型：%s", type(exc).__name__)

    def start(self) -> None:
        self.scheduler.start()
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            self.flush_publication_backup(session)
        # 服务在调度分钟内重启时，由持久时隙防止重复启动。
        for kind in ("inspection", "backup"):
            self._scheduled(kind)

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)
