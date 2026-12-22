"""逐目标投递。发送前提交 sending，进程中断时按受理状态未知处理。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Briefing, BriefingDelivery, Job
from app.errors import AppError
from app.schemas.briefings import Preferences, Target
from app.services.oplog import OplogService

from . import dingtalk
from .presentation import dashboard_link
from .settings import authorize, load, target_key


def recipient(cfg: Preferences, index: int) -> Target:
    if not 0 <= index < len(cfg.targets) or not cfg.robot_code:
        raise AppError("missing_target", "请先保存机器人编码和接收目标", 422)
    return cfg.targets[index]


def eligible(target: Target, report: Briefing) -> bool:
    return target.alerts if report.kind == "alert" else target.reports


def audit(session, delivery):
    OplogService(session).write(delivery.actor_id, "system" if delivery.automatic else "admin",
        "投递运营简报", "briefing", str(delivery.report_id), None,
        {"delivery": delivery.id, "status": delivery.status, "attempts": delivery.attempts},
        "成功" if delivery.status == "sent" else "失败", "后台任务")


def failed(session, delivery, message):
    unknown = delivery.status == "sending"
    delivery.status = "unknown" if unknown else "failed"
    delivery.message = "发送中断，受理状态未知，请先核对钉钉会话" if unknown else message
    audit(session, delivery)


class Outbox:
    def __init__(self, service):
        self.service = service

    def enqueue(self, session: Session, report: Briefing, cfg: Preferences, target: Target,
                actor: int, *, automatic: bool = False, retry: bool = False) -> None:
        if not cfg.ding_enabled or not self.service.config.allow_external or not eligible(target, report):
            raise AppError("ding_disabled", "钉钉或该接收目标未启用此类消息", 403)
        if report.status != "ready" or report.data["coverage"] == "unavailable":
            raise AppError("not_ready", "简报尚未完成或该时段无采集数据", 409)
        if report.data.get("ding_people") and report.data.get("people"):
            if not cfg.ding_people or not set(report.options["sections"]).issubset(cfg.sections):
                raise AppError("briefing_changed", "成员操作推送已关闭或栏目已减少，请按当前设置重新生成简报", 409)
        key = target_key(target)
        row = session.scalar(select(BriefingDelivery).filter_by(report_id=report.id, target_key=key))
        if row is not None:
            if not retry or row.status != "failed":
                raise AppError("already_sent", "该目标已有投递记录，仅明确失败后允许重试", 409)
        elif retry:
            raise AppError("nothing_to_retry", "该目标没有失败记录", 409)
        else:
            row = BriefingDelivery(report_id=report.id, target_key=key)
            session.add(row)
        row.actor_id, row.revision, row.label = actor, cfg.revision, target.label
        row.status, row.message, row.automatic = "queued", "等待投递", automatic
        session.flush()
        self.service.jobs.enqueue("briefing_send", {"delivery_id": row.id}, session=session)

    def automatic(self, session: Session, report: Briefing):
        if report.source == "manual" or report.data["coverage"] == "unavailable":
            return
        cfg, saved = load(session)
        enabled = cfg.alerts_enabled if report.kind == "alert" else cfg.auto_send
        if cfg.revision == report.revision and cfg.ding_enabled and enabled and self.service.config.allow_external:
            for target in cfg.targets:
                if eligible(target, report):
                    self.enqueue(session, report, cfg, target, saved["owner"], automatic=True)

    @staticmethod
    def changed(session: Session, job: Job):
        if job.status not in ("queued", "failed"):
            return
        row = session.get(BriefingDelivery, job.payload["delivery_id"])
        if row and (row.status == "sending" or (job.status == "failed" and row.status == "queued")):
            failed(session, row, "投递任务失败，请检查环境后重试")

    def prepare(self, session, row):
        svc = self.service
        authorize(svc.auth, session, row.actor_id)
        cfg, saved = load(session, row.revision)
        report = session.get(Briefing, row.report_id)
        target = next((t for t in cfg.targets if target_key(t) == row.target_key), None)
        if not cfg.ding_enabled or not target or not eligible(target, report):
            raise AppError("ding_disabled", "接收目标已停用", 409)
        if row.automatic and not (cfg.alerts_enabled if report.kind == "alert" else cfg.auto_send):
            raise AppError("auto_disabled", "自动投递已暂停", 409)
        text = report.data["preview"]
        link = dashboard_link(svc.auth, session, report.id)
        if "](" in text and (not link or not text.endswith(f"]({link})")):
            raise AppError("old_link", "工作台链接设置已变更，请重新生成简报", 409)
        return dict(**svc.config.credentials(cfg, saved), robot_code=cfg.robot_code, target_type=target.type,
                    target_id=target.id, title=report.title, text=text)

    def handle(self, context):
        ident = context.job.payload["delivery_id"]
        with self.service.write() as session:
            row = session.get(BriefingDelivery, ident)
            if not row or row.status != "queued":
                return
            try:
                kwargs = self.prepare(session, row)
            except AppError as exc:
                failed(session, row, exc.message)
                return
            row.status, row.message = "sending", "等待钉钉确认"
            row.attempts += 1
        try:
            dingtalk.send(**kwargs)
            status, message = "sent", "钉钉已受理，不代表已读"
        except dingtalk.DingTalkError as exc:
            status, message = ("unknown" if exc.unknown else "failed"), str(exc)
        except Exception:
            status, message = "unknown", "无法确认是否受理，请先核对钉钉会话"
        with self.service.write() as session:
            row = session.get(BriefingDelivery, ident)
            if row.status == "sending":
                row.status, row.message = status, message
                audit(session, row)
