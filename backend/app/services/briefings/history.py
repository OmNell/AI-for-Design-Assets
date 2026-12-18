"""按页读取概要，不在历史列表加载每期明细。"""
from datetime import timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app.db.models import Briefing, BriefingDelivery
from app.errors import AppError
from .settings import load, target_key


def iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def find(session: Session, ident: int) -> Briefing:
    report = session.get(Briefing, ident)
    if report is None:
        raise AppError("briefing_missing", "未找到简报", 404)
    return report


def summary(report, statuses):
    if not statuses:
        delivery = "未投递"
    elif "unknown" in statuses:
        delivery = "受理待核实"
    elif "failed" in statuses:
        delivery = "部分失败" if "sent" in statuses else "投递失败"
    elif "sending" in statuses or "queued" in statuses:
        delivery = "投递中"
    else:
        delivery = "已受理"
    return dict(id=report.id, kind=report.kind, start=report.start, end=report.end, title=report.title,
        source=report.source, status=report.status, mode=report.mode, error=report.error, delivery=delivery,
        created_at=iso(report.created_at), completed_at=iso(report.completed_at))


def listing(session: Session, page: int, page_size: int, kind: str | None):
    query = select(Briefing)
    if kind:
        query = query.where(Briefing.kind == kind)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    reports = session.scalars(query.options(defer(Briefing.data)).order_by(Briefing.id.desc())
                              .offset((page - 1) * page_size).limit(page_size)).all()
    states = {r.id: [] for r in reports}
    for ident, status in session.execute(select(BriefingDelivery.report_id, BriefingDelivery.status)
                                        .where(BriefingDelivery.report_id.in_(states.keys()))):
        states[ident].append(status)
    return dict(page=page, page_size=page_size, total=total, items=[summary(r, states[r.id]) for r in reports])


def detail(session: Session, report: Briefing):
    cfg, _ = load(session)
    index = {target_key(t): i for i, t in enumerate(cfg.targets)}
    rows = session.scalars(select(BriefingDelivery).filter_by(report_id=report.id).order_by(BriefingDelivery.id)).all()
    deliveries = [dict(id=r.id, label=r.label, target_index=index.get(r.target_key), status=r.status,
                       message=r.message, attempts=r.attempts, updated_at=iso(r.updated_at)) for r in rows]
    return dict(**summary(report, [r.status for r in rows]), deliveries=deliveries,
                data=report.data if report.status == "ready" else None)
