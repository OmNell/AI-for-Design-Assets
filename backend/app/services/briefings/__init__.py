"""运营简报。统计占用后台计算席位，模型分析和钉钉请求在席位释放后独立执行。"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Briefing, Job, utcnow
from app.errors import AppError
from app.schemas.briefings import Preferences
from app.services.jobs import JobContext
from app.services.oplog import OplogService
from app.services.usage import CST

from . import ai, alerts, stats
from .delivery import Outbox
from .presentation import DAY, TITLES, dashboard_link, due, local_summary, period, preview
from .settings import PERIODS, Configuration, authorize, load, read, store

logger = logging.getLogger("nas_workbench")


class BriefingService:
    def __init__(self, auth, jobs, ai_service, cipher):
        self.auth, self.jobs = auth, jobs
        self.config = Configuration(auth, ai_service, cipher)
        self.outbox = Outbox(self)
        for name, handler, callback in (
            ("briefing_collect", self.collect, self.changed),
            ("briefing_analyze", self.analyze, self.changed),
            ("briefing_send", self.outbox.handle, self.outbox.changed),
        ):
            jobs.register(name, handler, concurrency=1, retries=0, recoverable=True, state_callback=callback)

    @contextmanager
    def write(self):
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session

    @staticmethod
    def changed(session: Session, job: Job):
        report = session.get(Briefing, job.payload["report_id"])
        if report is None or report.status in ("ready", "failed"):
            return
        if job.status == "running":
            report.status = "running"
        elif job.status == "failed":
            report.status, report.completed_at = "failed", utcnow()
            report.error = "生成失败，请检查管理员权限、看板开关和任务记录后重新生成。"
            report.data = None

    def enqueue(self, session: Session, cfg: Preferences, actor: int, kind: str,
                selected: date, now: datetime, host: str, *, scheduled=False) -> Briefing:
        start, end = period(kind, selected, now.astimezone(CST).date())
        span = str(start) if start == end else f"{start} 至 {end}"
        report = Briefing(kind=kind, start=start, end=end, title=f"{TITLES[kind]} · {span}",
            slot=f"{kind}/{start}" if scheduled else None, source="scheduled" if scheduled else "manual",
            status="queued", requested_by=actor, revision=cfg.revision,
            options=cfg.model_dump(include={"sections", "ai_enabled", "depth"}))
        session.add(report)
        session.flush()
        self.jobs.enqueue("briefing_collect", {"report_id": report.id}, session=session)
        OplogService(session).write(actor, "system" if scheduled else "admin", "生成运营简报", "briefing",
            str(report.id), None, {"kind": kind, "source": report.source}, "成功", host)
        return report

    def collect(self, context: JobContext):
        ident = context.job.payload["report_id"]
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            report = session.get(Briefing, ident)
            if report.status != "running" or report.data is not None:
                return
            authorize(self.auth, session, report.requested_by)
            settings = self.auth.config
            data = stats.collect(session, report.start, report.end,
                [*settings.usage.excluded_usernames, settings.nas.system_user], now=utcnow(), review=settings.review)
            sections = report.options["sections"]
            data["metrics"] = [m for m in data["metrics"] if m["section"] in sections]
            data["sections"] = [s for s in data["sections"] if s["key"] in sections]
        with self.write() as session:
            report = session.get(Briefing, ident)
            authorize(self.auth, session, report.requested_by)
            report.data = data
            if report.options["ai_enabled"] and any(m["value"] is not None for m in data["metrics"]):
                self.jobs.enqueue("briefing_analyze", {"report_id": ident}, session=session)
            else:
                self.complete(session, report, "local", local_summary(data["metrics"]))

    def analyze(self, context: JobContext):
        ident = context.job.payload["report_id"]
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            report = session.get(Briefing, ident)
            if report.status != "running":
                return
            authorize(self.auth, session, report.requested_by)
            cfg, _ = load(session)
            model, ready, _ = self.config.model(session)
            metrics = [m for m in report.data["metrics"] if m["value"] is not None]
        mode, summary = "fallback", local_summary(metrics)
        if ready and cfg.ai_enabled and cfg.revision == report.revision:
            try:
                client = self.config.ai.client(model)
                summary = ai.summarize(client, {"metrics": metrics}, report.options["depth"])
                mode = "ai"
            except Exception as exc:
                logger.warning("运营简报已切换为本地摘要，原因类型 %s", type(exc).__name__)
        with self.write() as session:
            report = session.get(Briefing, ident)
            authorize(self.auth, session, report.requested_by)
            self.complete(session, report, mode, summary)

    def complete(self, session: Session, report: Briefing, mode: str, summary: str):
        report.status, report.completed_at, report.mode = "ready", utcnow(), mode
        data = {**report.data, "summary": summary}
        if mode == "fallback":
            data["notes"] = [*data["notes"], "模型未配置、调用失败或设置已更新，已保留本地统计摘要。"]
        data["preview"] = preview(report, data, dashboard_link(self.auth, session, report.id))
        report.data = data
        self.outbox.automatic(session, report)

    def tick(self, now: datetime | None = None):
        """读快照扫描，提交前复核设置和游标，避免扫描占用写锁。"""
        now = now or utcnow()
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            cfg, saved = load(session)
            if not (cfg.alerts_enabled or any(getattr(cfg, k).enabled for k in PERIODS)):
                return
            actor = saved["owner"]
            authorize(self.auth, session, actor)
            clock = read(session, "briefing_clock")
            pending = []
            for kind in PERIODS:
                schedule = getattr(cfg, kind)
                if not schedule.enabled:
                    continue
                moment = due(kind, schedule.time, now)
                if moment < datetime.fromisoformat(clock[kind]):
                    continue
                selected = moment.date() - DAY
                start, _ = period(kind, selected, moment.date())
                if not session.scalar(select(Briefing.id).filter_by(slot=f"{kind}/{start}")):
                    pending.append((kind, selected))
            updated, alert = clock.copy(), None
            if cfg.alerts_enabled:
                updated["alerts"], alert = alerts.scan(session, clock["alerts"], now, cfg.download_limit,
                                                       self.auth.config.review)
            if not pending and not alert and clock == updated:
                return

        with self.write() as session:
            authorize(self.auth, session, actor)
            load(session, cfg.revision)
            if read(session, "briefing_clock") != clock:
                return
            for kind, selected in pending:
                start, _ = period(kind, selected, now.astimezone(CST).date())
                if not session.scalar(select(Briefing.id).filter_by(slot=f"{kind}/{start}")):
                    self.enqueue(session, cfg, actor, kind, selected, now, "定时任务", scheduled=True)
            if alert:
                local = now.astimezone(CST)
                report = Briefing(kind="alert", start=local.date(), end=local.date(),
                    title=f"运营预警 · {local:%Y-%m-%d %H:%M}", source="alert", status="running",
                    requested_by=actor, revision=cfg.revision, options={}, data=alert)
                session.add(report)
                session.flush()
                self.complete(session, report, "rule", alert["summary"])
            if updated != clock:
                store(session, "briefing_clock", updated)

    def scheduled(self):
        try:
            self.tick()
        except AppError as exc:
            logger.info("运营简报计划本次暂停，原因 %s", exc.code)
        except Exception as exc:
            logger.error("运营简报调度失败，类型 %s", type(exc).__name__)
