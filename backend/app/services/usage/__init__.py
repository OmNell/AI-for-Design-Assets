"""按上海自然日汇总业务事实。写入方持有事务，本模块不提交。"""
from __future__ import annotations

from collections.abc import Sequence
from hashlib import sha256
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from sqlalchemy import ColumnElement, CompoundSelect, func, literal, select, union_all, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.db.models import UsageActivity, UsageCoverage, UsageProject, UsageSearch, UsageUpload, User, utcnow
from app.errors import AppError

CST = timezone(timedelta(hours=8), "Asia/Shanghai")
UploadKind = Literal["new", "extra", "main"]
SearchMode = Literal["quick", "semantic"]
SearchOutcome = Literal["pending", "results", "zero", "failed"]
METRICS = ("active", "files", "bytes", "projects", "searches", "new_files", "extra_files", "main_files",
           "quick", "semantic", "zero", "failed", "pending")


def _local(instant: datetime) -> datetime:
    # SQLite 的 DATETIME 取出后没有 tzinfo，库内写入时间统一为 UTC。
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(CST)


def record_activity(session: Session, user_id: int, *, now: datetime | None = None) -> None:
    session.execute(insert(UsageActivity).values(day=_local(now or utcnow()).date(), user_id=user_id)
                    .on_conflict_do_nothing(index_elements=["day", "user_id"]))


def record_upload(session: Session, user_id: int, batch_no: str, rel_path: str, fingerprint: str, size: int,
                  category: UploadKind, *, folder_name: str | None = None, now: datetime | None = None) -> None:
    instant = _local(now or utcnow())
    # 文件清单恢复时可删除再创建，SQLite 行号会复用。以批次内逻辑路径标识文件。
    file_key = sha256((batch_no + "\0" + rel_path.casefold()).encode("utf-8")).hexdigest()
    inserted = session.execute(insert(UsageUpload).values(
        file_key=file_key, fingerprint=fingerprint, day=instant.date(), user_id=user_id,
        uploaded_at=instant.astimezone(timezone.utc), batch_no=batch_no, rel_path=rel_path, folder_name=folder_name,
        size=size, category=category).on_conflict_do_nothing(index_elements=["file_key", "fingerprint"]))
    if inserted.rowcount:
        record_activity(session, user_id, now=instant)


def record_search(session: Session, user_id: int, intent_id: str, mode: SearchMode, outcome: SearchOutcome,
                  *, now: datetime | None = None) -> None:
    """同一主动查询的日期固定在首次受理，重试成功可结束此前的失败或待回执状态。"""
    instant = now or utcnow()
    inserted = session.execute(insert(UsageSearch).values(user_id=user_id, intent_id=intent_id, mode=mode,
        outcome=outcome, day=_local(instant).date()).on_conflict_do_nothing(index_elements=["user_id", "intent_id"]))
    if inserted.rowcount:
        record_activity(session, user_id, now=instant)
    elif outcome != "pending":
        replaceable = ("pending",) if outcome == "failed" else ("pending", "failed")
        session.execute(update(UsageSearch).where(UsageSearch.user_id == user_id, UsageSearch.intent_id == intent_id,
            UsageSearch.mode == mode, UsageSearch.outcome.in_(replaceable)).values(outcome=outcome))


def recover_searches(session: Session) -> int:
    """单工作进程开始接收请求之前结算遗留检索；同一意图重试成功可更正结果。"""
    result = session.execute(update(UsageSearch).where(UsageSearch.outcome == "pending").values(outcome="failed"))
    return result.rowcount


def record_project(session: Session, user_id: int, project_id: int, *, now: datetime | None = None) -> None:
    session.execute(insert(UsageProject).values(day=_local(now or utcnow()).date(), user_id=user_id,
                    project_id=project_id).on_conflict_do_nothing(index_elements=["project_id"]))


def _daily_totals(start: date, end: date, excluded: Sequence[str]) -> CompoundSelect:
    # 单次查询读取同一个 SQLite 快照。每张表按各自的 day 索引在库内聚合。
    def window(model: type[UsageActivity | UsageUpload | UsageSearch | UsageProject]) -> list[ColumnElement[bool]]:
        filters = [model.day.between(start, end)]
        if excluded:
            filters.append(model.user_id.not_in(select(User.id).where(User.username.in_(excluded))))
        return filters

    empty = literal("")
    count = func.count()
    zero = literal(0)
    activity = select(UsageActivity.day, literal("active"), empty, empty, count, zero).where(
        *window(UsageActivity)).group_by(UsageActivity.day)
    uploads = select(UsageUpload.day, literal("files"), UsageUpload.category, empty, count, func.sum(UsageUpload.size)
        ).where(*window(UsageUpload)).group_by(UsageUpload.day, UsageUpload.category)
    searches = select(UsageSearch.day, literal("searches"), UsageSearch.mode, UsageSearch.outcome, count, zero
        ).where(*window(UsageSearch)).group_by(UsageSearch.day, UsageSearch.mode, UsageSearch.outcome)
    projects = select(UsageProject.day, literal("projects"), empty, empty, count, zero).where(
        *window(UsageProject)).group_by(UsageProject.day)
    return union_all(activity, uploads, searches, projects)


def read_dashboard(session: Session, selected_date: date | None = None, days: int = 7, *,
                   excluded_usernames: Sequence[str] = (), now: datetime | None = None) -> dict:
    local_now = _local(now or utcnow())
    today = local_now.date()
    selected = selected_date or today
    if selected > today or days not in (7, 30):
        raise AppError("invalid_usage_range", "请选择今天或更早的日期，趋势范围可选近 7 天或 30 天", 422)
    coverage = session.get(UsageCoverage, 1)
    if coverage is None:
        raise AppError("usage_coverage_missing", "未找到使用统计的采集起点", 503)
    started = _local(coverage.started_at)
    first_date = date.fromordinal(max(1, selected.toordinal() - days + 1))
    rows = {}
    for ordinal in range(first_date.toordinal(), selected.toordinal() + 1):
        day = date.fromordinal(ordinal)
        status = "live" if day == today else "complete"
        if day < started.date():
            status = "unavailable"
        elif day == started.date() and started.time() != time.min:
            status = "partial"
        rows[day] = {"date": day.isoformat(), "status": status,
                     **dict.fromkeys(METRICS, None if status == "unavailable" else 0)}
    if selected >= started.date():
        query = _daily_totals(max(first_date, started.date()), selected, excluded_usernames)
        for day, metric, category, outcome, count, size in session.execute(query):
            row = rows[day]
            row[metric] += count
            if metric == "files":
                row[category + "_files"] += count
                row["bytes"] += size
            elif metric == "searches":
                row[category] += count
                if outcome != "results":
                    row[outcome] += count
    return {"today": today.isoformat(), "selected_date": selected.isoformat(), "as_of": local_now.isoformat(),
            "timezone": "Asia/Shanghai", "coverage_start": started.date().isoformat(),
            "coverage_started_at": started.isoformat(), "days": list(rows.values())}
