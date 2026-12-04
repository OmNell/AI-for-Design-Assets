"""个人可确认的提醒。每次读取、确认都按当前来源记录和账号权限计算。"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, SQLColumnExpression, String, cast, func, literal, or_, select
from sqlalchemy.orm import Session

from app.db.models import Batch, InspectionRun, Job, Project, TodoAcknowledgement, User
from app.errors import AppError
from app.schemas.audit import NoticeKind, TodoBatch, TodoEvent, TodoItem


def _unread(user_id: int, token: ColumnElement[str]) -> ColumnElement[bool]:
    return ~select(TodoAcknowledgement.user_id).where(
        TodoAcknowledgement.user_id == user_id, TodoAcknowledgement.event_token == token
    ).correlate_except(TodoAcknowledgement).exists()


def _token(key: NoticeKind, source_id: SQLColumnExpression[int],
           revision: SQLColumnExpression[datetime] | None = None) -> ColumnElement[str]:
    token = literal(key + ":") + cast(source_id, String)
    return token if revision is None else token + ":" + cast(revision, String)


def unread_notices(session: Session, user: User, key: NoticeKind) -> TodoItem | None:
    events: list[TodoEvent] = []
    batches: list[TodoBatch] = []
    if key == "ingested":
        recipients = [Batch.uploader_id == user.id]
        if set(user.roles) & {"first_reviewer", "admin"}:
            recipients.append(Batch.first_reviewer_id == user.id)
        if set(user.roles) & {"final_reviewer", "admin"}:
            recipients.append(Batch.final_reviewer_id == user.id)
        token = _token(key, Batch.id)
        completed = select(Batch.id, Batch.batch_no, Batch.payload["folder_name"].as_string(), token).join(
            Project, Project.id == Batch.project_id).where(
            Batch.status == "已入库", Batch.kind.in_(("ingest", "supplement")), Project.status == "active",
            or_(*recipients), _unread(user.id, token)).order_by(Batch.updated_at.desc(), Batch.id.desc())
        for batch_id, batch_no, folder_name, identity in session.execute(completed):
            entry = TodoBatch(id=batch_id, label=folder_name or batch_no, link=f"/batches/{batch_id}")
            batches.append(entry)
            events.append(TodoEvent(token=identity, label=f"{entry.label} · {batch_no}", link=entry.link))
        label = "入库完成"
        link = batches[0].link if len(batches) == 1 else "/todos"
    elif "admin" not in user.roles:
        raise AppError("forbidden", "只有管理员可确认运维提醒", 403)
    elif key == "inspection_report":
        link = "/admin/maintenance?tab=inspection"
        revision = func.coalesce(InspectionRun.finished_at, InspectionRun.updated_at)
        latest = select(InspectionRun.id).where(InspectionRun.status == "done").order_by(
            revision.desc(), InspectionRun.id.desc()).limit(1).correlate(None).scalar_subquery()
        token = _token(key, InspectionRun.id, revision)
        row = session.execute(select(InspectionRun, token).where(
            InspectionRun.id == latest, _unread(user.id, token))).first()
        if row is None:
            return None
        run, identity = row
        label = f"最近巡检报告 · {run.summary.get('count', 0)} 项异常"
        events.append(TodoEvent(token=identity, label=f"巡检报告 #{run.id} · {run.summary.get('count', 0)} 项异常", link=link))
    else:
        label = "巡检或备份任务异常"
        link = "/admin/maintenance?tab=errors"
        # 同一任务重试会重复使用 ID；以本次失败结束时间区分再次失败。
        revision = func.coalesce(Job.finished_at, Job.updated_at)
        token = _token(key, Job.id, revision)
        failures = select(Job.id, Job.kind, revision, token).where(
            Job.kind.in_(("inspection", "backup")), Job.status == "failed", _unread(user.id, token)
        ).order_by(revision.desc(), Job.id.desc())
        for job_id, kind, stamp, identity in session.execute(failures):
            local = stamp.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=8)))
            job_name = "巡检" if kind == "inspection" else "备份"
            events.append(TodoEvent(token=identity, label=f"{job_name}任务 #{job_id} · {local:%Y-%m-%d %H:%M} 失败", link=link))
    if not events:
        return None
    return TodoItem(key=key, label=label, count=len(events), link=link, batches=batches, events=events)
