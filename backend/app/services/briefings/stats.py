"""只读简报快照。模型只接收固定指标，站内明细与受控的成员摘要分开生成。"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.config import ReviewConfig
from app.db.models import (AccessLog, AiCall, Batch, Job, Project, ReviewRound, SearchLog,
                           UsageCoverage, UsageProject, UsageSearch, UsageUpload, User)
from app.project_category import CATEGORY_LABELS
from app.services.jobs import HEAVY_JOBS
from app.services.notify import review_overdue
from app.services.project_folder import parse_folder
from app.services.search.privacy import Redactor
from app.services.usage import CST, _local
from app.services.usage.members import read_members
from app.services.usage.sensitive import read_sensitive
from app.services.usage.uploads import _relative
from .people import collect_people, login_events

_LIMIT = 12
_DAY = timedelta(days=1)
# 白名单同时限定可传给摘要模型的字段，不能以日志中的字段名或文本作指标标签。
METRICS = (
    ("active", "活跃人数", "人", "activity"),
    ("files", "上传文件", "个", "uploads"),
    ("projects", "新增入库项目", "个", "projects"),
    ("searches", "主动检索", "次", "search"),
    ("logins", "成功登录", "次", "activity"),
    ("uploaders", "上传人数", "人", "uploads"),
    ("bytes", "上传数据量", "B", "uploads"),
    ("new_files", "新项目上传", "个", "uploads"),
    ("extra_files", "补充上传", "个", "uploads"),
    ("main_files", "追加主图", "个", "uploads"),
    ("won_projects", "中标项目入库", "个", "projects"),
    ("lost_projects", "未中标项目入库", "个", "projects"),
    ("paused_projects", "暂停项目入库", "个", "projects"),
    ("self_projects", "自研项目入库", "个", "projects"),
    ("first_reviews", "初审决定", "次", "review"),
    ("final_reviews", "终审决定", "次", "review"),
    ("approved", "审核通过", "次", "review"),
    ("rejected", "审核驳回", "次", "review"),
    ("review_hours", "领取至决定平均耗时", "小时", "review"),
    ("waiting", "生成时待审", "批", "review"),
    ("overdue", "生成时逾期待审", "批", "review"),
    ("reject_rate", "审核驳回率", "%", "quality"),
    ("repeated_rejections", "期内多次驳回", "批", "quality"),
    ("quick", "快捷检索", "次", "search"),
    ("semantic", "AI 检索", "次", "search"),
    ("zero", "零结果检索", "次", "search"),
    ("failed", "检索失败", "次", "search"),
    ("pending", "检索待回执", "次", "search"),
    ("low", "低匹配 AI 检索", "次", "search"),
    ("previews", "放行预览", "次", "downloads"),
    ("downloads", "放行下载", "次", "downloads"),
    ("interrupted", "下载中断或失败", "次", "downloads"),
    ("sensitive", "敏感操作", "次", "sensitive"),
    ("high", "高关注操作", "次", "sensitive"),
    ("sensitive_failed", "敏感操作失败", "次", "sensitive"),
    ("ai_calls", "AI 调用", "次", "system"),
    ("ai_failed", "AI 调用失败", "次", "system"),
    ("tokens", "AI 用量", "Token", "system"),
    ("jobs_failed", "后台任务失败", "次", "system"),
)

_SECTIONS = {
    "activity": ("成员使用情况", ["成员", "活跃天数", "上传文件", "新增入库", "检索"],
                 "按上传量列前 12 人。活跃人数按整期去重，自动入库不增加活跃人数。"),
    "uploads": ("上传明细", ["上传人", "项目编号与名称", "批次", "来源", "文件数", "文件示例"],
                "按上传人、项目、批次和来源汇总，列文件数前 12 组。相同批次、路径和指纹只计一次。"),
    "projects": ("首次入库", ["当前分类", "新增项目", "上传人数"],
                 "每个项目仅统计首次入库，归属原上传人。分类取生成时状态，已无法关联的项目单列。"),
    "review": ("审核与积压", ["审核人", "阶段", "通过", "驳回", "平均耗时（小时）"],
               "按作出决定的时间统计，列决定数前 12 组。待审和逾期为生成时全站快照，按公司工作日计算，不做对比。"),
    "quality": ("驳回原因", ["原因分类", "初审驳回", "终审驳回", "涉及批次"],
                "驳回率按全部审核决定计算。按意见关键词归为一个主要原因，仅供排查。多次驳回指期内同批至少驳回两次。"),
    "search": ("AI 检索词", ["类别", "检索词", "次数"],
               "总量按首次受理的意图去重。词榜各列前 5 名，限期内已脱敏的新版 AI 日志，同一意图取最后一次。低匹配指有结果且展示档位低于 70%。"),
    "downloads": ("访问与下载", ["来源", "放行预览", "放行下载", "中断或失败", "下载人数"],
                  "按文件访问日志统计，合并同一逻辑请求的分段传输。下载放行不代表接收端已保存。"),
    "sensitive": ("敏感操作", ["时间", "操作人", "动作", "级别", "结果", "日志编号"],
                  "按看板敏感操作口径列全站最近 12 条，保留排除账号的记录。与下载等专题可能重叠。"),
    "system": ("AI 与后台任务", ["类型", "任务", "调用或结束次数", "失败", "Token"],
               "全站 AI 调用和已结束任务各列失败数优先的前 12 类。用量取已记录的 Token，不含本次简报生成。"),
}


@dataclass(frozen=True)
class _Period:
    start: date
    end: date
    excluded: list[str]
    since: datetime | None = None
    through: datetime | None = None

    def includes(self, column):
        return column.not_in(select(User.id).where(User.username.in_(self.excluded)))

    def facts(self, model):
        return model.day.between(self.start, self.end) & self.includes(model.user_id)

    def events(self, column):
        def utc(day):
            return datetime.combine(day, time.min, CST).astimezone(timezone.utc)

        events = (column >= utc(self.start)) & (column < utc(self.end + _DAY))
        if self.since:
            events &= column >= self.since.astimezone(timezone.utc)
        if self.through:
            events &= column <= self.through.astimezone(timezone.utc)
        return events


def _label(value: str | None) -> str | None:
    """历史记录可能含路径。明细只保留短名称，不回显路径、网址或多行文本。"""
    if not value or any(char in value for char in "/\\\n\r\x00"):
        return None
    return value[:48]


def _usage(session, period, stats, tables):
    members = read_members(session, period.start, period.end, q="", order="files", page=1,
                           page_size=_LIMIT if tables is not None else 1, excluded_usernames=period.excluded)
    stats.update({key: members[key] for key in ("active", "files", "projects", "searches", "uploaders", "bytes")})
    u = UsageUpload
    sources = {"new": "新项目", "extra": "补充", "main": "追加主图"}
    by_source = dict(session.execute(select(u.category, func.count()).where(period.facts(u))
                                     .group_by(u.category)).all())
    stats.update({key + "_files": by_source.get(key, 0) for key in sources})
    p = UsageProject
    categories = session.execute(select(Project.won, func.count(), func.count(func.distinct(p.user_id)))
                                 .select_from(p).outerjoin(Project, Project.id == p.project_id)
                                 .where(period.facts(p)).group_by(Project.won).order_by(Project.won)).all()
    counts = {category: n for category, n, _ in categories}
    for category, key in ((True, "won"), (False, "lost"), ("paused", "paused"), ("self_developed", "self")):
        stats[key + "_projects"] = counts.get(category, 0)
    s = UsageSearch
    stats.update(session.execute(select(
        *(func.count().filter(s.mode == key).label(key) for key in ("quick", "semantic")),
        *(func.count().filter(s.outcome == key).label(key) for key in ("zero", "pending", "failed")),
    ).where(period.facts(s))).mappings().one())
    if tables is None:
        return
    tables["activity"] = [[_label(row.display_name or row.username), row.active_days, row.files, row.projects,
                           row.searches] for row in members["items"]]
    tables["projects"] = [[CATEGORY_LABELS.get(category, "未关联"), n, users] for category, n, users in categories]
    grouping = (u.user_id, u.folder_name, u.batch_no, u.category)
    uploads = (select(func.coalesce(User.display_name, User.username), u.folder_name, u.batch_no, u.category,
                      func.count(), func.min(u.rel_path))
               .join(User, User.id == u.user_id)
               .where(u.day.between(period.start, period.end), User.username.not_in(period.excluded))
               .group_by(*grouping).order_by(func.count().desc(), *grouping).limit(_LIMIT))
    tables["uploads"] = []
    for person, folder, batch, source, n, example in session.execute(uploads):
        project = parse_folder(_relative(folder, single=True) or "")
        path = _relative(example)
        tables["uploads"].append([_label(person), _label(f"{project.code} · {project.project}") if project else None,
                                  _label(_relative(batch, single=True)), sources.get(source), n,
                                  _label(path.rsplit("/", 1)[-1]) if path else None])


_REASONS = {
    "目录与命名": ("文件夹", "目录", "命名", "文件名", "编号", "路径"),
    "主图与画面": ("主图", "图片", "分辨率", "画面", "模糊", "清晰度", "像素"),
    "商品与标签": ("标签", "描述", "品类", "颜色", "材质", "属性", "套装"),
    "文件缺失或格式": ("缺失", "缺少", "漏传", "补传", "格式", "源文件", "损坏"),
    "项目归属": ("企业", "行业", "归属", "中标", "自研"),
}


def _reviews(session, period, stats, tables):
    r = ReviewRound
    where = (period.events(r.decided_at) & period.includes(r.reviewer_id)
             & r.decision.in_(("pass", "reject")))
    first, final = r.stage == "first", r.stage == "final"
    passed, rejected = r.decision == "pass", r.decision == "reject"
    elapsed = (func.julianday(r.decided_at) - func.julianday(r.claimed_at)) * 24
    hours = func.round(func.avg(elapsed).filter(r.decided_at >= r.claimed_at), 2)
    totals = (func.count().filter(passed).label("approved"), func.count().filter(rejected).label("rejected"),
              hours.label("review_hours"))
    stats.update(session.execute(select(func.count().filter(first).label("first_reviews"),
                                        func.count().filter(final).label("final_reviews"), *totals)
                                 .where(where)).mappings().one())
    decisions = stats["approved"] + stats["rejected"]
    stats["reject_rate"] = round(100 * stats["rejected"] / decisions, 1) if decisions else None
    repeated = select(r.batch_id).where(where, rejected).group_by(r.batch_id).having(func.count() >= 2)
    stats["repeated_rejections"] = session.scalar(select(func.count()).select_from(repeated.subquery()))
    if tables is None:
        return
    people = (select(func.coalesce(User.display_name, User.username), r.stage, *totals)
              .join(User, User.id == r.reviewer_id).where(where).group_by(r.reviewer_id, r.stage)
              .order_by(func.count().desc(), r.reviewer_id, r.stage).limit(_LIMIT))
    tables["review"] = [[_label(name), "初审" if stage == "first" else "终审", yes, no, avg]
                        for name, stage, yes, no, avg in session.execute(people)]
    reason = case(*((or_(*(r.comment.contains(word) for word in words)), name)
                    for name, words in _REASONS.items()), else_="其他或未注明").label("reason")
    groups = (select(reason, func.count().filter(first), func.count().filter(final), func.count(func.distinct(r.batch_id)))
              .where(where, rejected).group_by(reason).order_by(func.count().desc(), reason))
    tables["quality"] = [list(row) for row in session.execute(groups)]


def waiting_batches(session, now, review):
    """告警与报表使用同一阶段时间和工作日规则，不加载完整批次资料。"""
    batches = select(Batch.id, Batch.batch_no, Batch.status, Batch.payload["stage_since"].as_string(),
                     Batch.updated_at).where(Batch.status.in_(("待初审", "待终审"))).order_by(Batch.id)
    for ident, number, status, raw, updated in session.execute(batches.execution_options(yield_per=100)):
        try:
            since = datetime.fromisoformat(raw) if isinstance(raw, str) else updated
        except ValueError:
            since = updated
        late = review_overdue(since, now, review.overdue_days, review.calendar_overrides)
        yield ident, number, status, since, late


def _waiting(session, now, review):
    waiting = overdue = 0
    for *_, late in waiting_batches(session, now, review):
        waiting += 1
        overdue += int(late)
    return {"waiting": waiting, "overdue": overdue}


def _search(session, period, stats, tables):
    """遵循看板的 V2.1 日志口径，去重、分组、取排名均在数据库内完成。"""
    s = SearchLog
    info = s.parsed["v21"]
    intent = info["intent_id"].as_string()
    latest = (select(func.max(s.id)).where(period.events(s.ts), period.includes(s.user_id),
                                           s.mode == "semantic", intent.is_not(None))
              .group_by(s.user_id, intent))
    low = ((s.result_count > 0) & (info["candidates"].as_integer() > 0)
           & info["threshold"].as_integer().between(1, 69))
    where = s.id.in_(latest)
    stats["low"] = session.scalar(select(func.count()).select_from(s).where(where, low))
    if tables is None:
        return
    term = func.trim(s.query)
    counts = (select(term.label("term"), func.count().label("popular"),
                     func.count().filter(s.result_count == 0).label("zero"), func.count().filter(low).label("low"))
              .where(where, func.length(term).between(1, 48), ~term.contains("[已省略]"))
              .group_by(term).subquery())
    ranking = {"popular": "热搜", "zero": "零结果", "low": "低匹配"}
    ranks = [func.row_number().over(order_by=(counts.c[key].desc(), counts.c.term)).label(key + "_rank")
             for key in ranking]
    ranked = select(counts, *ranks).subquery()
    query = select(ranked).where(or_(*(ranked.c[key + "_rank"] <= 5 for key in ranking)))
    rows = session.execute(query).mappings().all()
    redactor = Redactor(())
    tables["search"] = []
    for key, category in ranking.items():
        for row in sorted(rows, key=lambda item: item[key + "_rank"]):
            word = _label(row["term"])
            if word and row[key + "_rank"] <= 5 and row[key] and redactor.clean(word) == word:
                tables["search"].append([category, word, row[key]])


def _access(session, period, stats, tables):
    a = AccessLog
    previews, downloads = ("preview", "nas_preview"), ("download", "nas_download")
    source = case((a.kind.in_(("nas_preview", "nas_download")), "NAS 浏览"), else_="正式库")
    allowed = a.outcome.in_(("allowed", "warning"))
    download = a.kind.in_(downloads) & allowed
    interrupted = a.kind.in_(downloads) & a.delivery.in_(("interrupted", "failed"))
    query = (select(source, func.count().filter(a.kind.in_(previews) & allowed), func.count().filter(download),
                    func.count().filter(interrupted), func.count(func.distinct(a.user_id)).filter(download))
             .where(period.events(a.ts), period.includes(a.user_id), a.kind.in_(previews + downloads))
             .group_by(source).order_by(source))
    rows = session.execute(query).all()
    stats.update(previews=sum(row[1] for row in rows), downloads=sum(row[2] for row in rows),
                 interrupted=sum(row[3] for row in rows))
    if tables is not None:
        tables["downloads"] = [list(row) for row in rows]


_TASK_LABELS = {
    **HEAVY_JOBS, "briefing_analyze": "简报分析", "briefing_send": "简报投递",
    "item": "单品识别", "set": "套装识别", "embed": "向量化", "search_rerank": "搜索重排",
    "briefing": "简报生成", "ai_tag_batch": "批次打标", "ai_tag_product": "商品打标",
}


def _system(session, period, stats, tables):
    ai, job = AiCall, Job
    calls = period.events(ai.created_at)
    jobs = period.events(job.finished_at)
    totals = (func.count().label("ai_calls"), func.count().filter(~ai.success).label("ai_failed"),
              func.coalesce(func.sum(ai.total_tokens), 0).label("tokens"))
    stats.update(session.execute(select(*totals).where(calls)).mappings().one())
    stats["jobs_failed"] = session.scalar(select(func.count()).select_from(job).where(jobs, job.status == "failed"))
    if tables is None:
        return
    details = (select(ai.kind, *totals).where(calls).group_by(ai.kind)
               .order_by(totals[1].desc(), totals[0].desc(), ai.kind).limit(_LIMIT))
    failures = func.count().filter(job.status == "failed")
    ended = (select(job.kind, func.count(), failures).where(jobs).group_by(job.kind)
             .order_by(failures.desc(), func.count().desc(), job.kind).limit(_LIMIT))
    tables["system"] = [
        *[["AI", _TASK_LABELS.get(kind, _label(kind)), n, failed, tokens]
          for kind, n, failed, tokens in session.execute(details)],
        *[["后台", _TASK_LABELS.get(kind, _label(kind)), n, failed, None]
          for kind, n, failed in session.execute(ended)],
    ]


def _aggregate(session: Session, period: _Period, tables: dict | None = None) -> dict:
    stats = {}
    stats["logins"] = session.scalar(select(func.count()).where(login_events(period)))
    _usage(session, period, stats, tables)
    _reviews(session, period, stats, tables)
    _search(session, period, stats, tables)
    _access(session, period, stats, tables)
    _system(session, period, stats, tables)
    # 敏感事件沿用看板白名单、去重和匿名登录规则，不随常规报表排除账号。
    events = read_sensitive(session, period.start, period.end, page_size=_LIMIT if tables is not None else 1)
    stats.update(sensitive=events["total"], high=events["high"], sensitive_failed=events["failed"])
    if tables is not None:
        tables["sensitive"] = [[item["ts"].strftime("%m-%d %H:%M"), _label(item["display_name"] or item["username"]),
                                item["action"], "高关注" if item["level"] == "high" else "一般",
                                item["result_label"], item["id"]] for item in events["items"]]
    return stats


def _previous_start(start: date, end: date) -> date | None:
    if start.day == 1 and start.replace(day=calendar.monthrange(start.year, start.month)[1]) == end:
        return (start - _DAY).replace(day=1) if start > date.min else None
    days = (end - start).days + 1
    return start - timedelta(days=days) if start.toordinal() > days else None


def collect(session: Session, start: date, end: date, excluded: list[str], *,
            now: datetime, review: ReviewConfig, sections: list[str] | None = None) -> dict[str, Any]:
    """按北京时间自然日汇总。未采集不填零，未结束、覆盖不完整时不做环比。"""
    today = _local(now).date()
    if start > end or end > today:
        raise ValueError("简报日期应为今天或之前的连续日期")
    coverage = session.get(UsageCoverage, 1)
    started = _local(coverage.started_at) if coverage else None
    stats, previous, tables = {}, {}, {}
    selected = set(_SECTIONS if sections is None else sections)
    people = []
    notes = []
    if started is None or started.date() > end or started > _local(now):
        status = "unavailable"
        notes.append("本期无可用的看板采集记录，未统计的指标留空。")
    else:
        partial = started.date() > start or (started.date() == start and started.time() != time.min)
        if partial:
            notes.append(f"看板从北京时间 {started:%Y-%m-%d %H:%M:%S} 开始采集，本期仅统计已覆盖的日期。")
        if end == today:
            notes.append(f"本期尚未结束，数据截至北京时间 {_local(now):%Y-%m-%d %H:%M}。")
        status = "partial" if partial or end == today else "complete"
        period = _Period(max(start, started.date()), end, excluded, since=started, through=_local(now))
        stats = _aggregate(session, period, tables)
        people = collect_people(session, period, selected)
        stats.update(_waiting(session, now, review))
        earlier = _previous_start(start, end)
        if status == "partial":
            notes.append("本期数据不完整，未做上期对比。")
        elif earlier is None or started > datetime.combine(earlier, time.min, CST):
            notes.append("上期采集不完整，未做对比。")
        else:
            previous = _aggregate(session, _Period(earlier, start - _DAY, excluded))
            notes.append(f"对比区间为 {earlier} 至 {start - _DAY}，按北京时间统计。")
    if excluded:
        notes.append("已应用看板排除账号设置。全站待审、敏感操作和系统任务保留全部账号。")
    metrics = [dict(key=key, label=label, unit=unit, section=section, value=stats.get(key), previous=previous.get(key))
               for key, label, unit, section in METRICS if section in selected]
    breakdown = []
    for key, (title, columns, note) in _SECTIONS.items():
        if key not in selected:
            continue
        rows = tables.get(key, [])
        if key == "activity":
            # 人员表也不能带出未选择的业务栏目。
            keep = [i for i, topic in enumerate(("activity", "activity", "uploads", "projects", "search"))
                    if topic in selected]
            columns = [columns[i] for i in keep]
            rows = [[row[i] for i in keep] for row in rows]
        breakdown.append(dict(key=key, title=title, columns=columns, rows=rows, note=note))
    return dict(coverage=status, notes=notes, metrics=metrics, sections=breakdown, people=people)
