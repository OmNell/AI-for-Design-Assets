"""按实际操作者汇总。只用已核实的业务事实，姓名和对象由本地拼装，绝不送给模型。"""
from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import TYPE_CHECKING

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.db.models import (AccessLog, Batch, Oplog, Project, ReviewRound, ReviewSnapshot, SearchLog, UsageProject,
                           UsageSearch, UsageUpload, User)
from app.services.project_folder import parse_folder
from app.services.search.privacy import Redactor
from app.services.usage import _local
from app.services.usage.uploads import _relative

if TYPE_CHECKING:
    from .stats import _Period


# 检查完整原值后再截短。禁止 Markdown 链接、提及、换行、路径及常见凭据。
_REDACTOR = Redactor(())
_UNSAFE = re.compile(r"[/\\@<>\[\]]|www\.|(?:token|secret|密钥|口令|密码|令牌|身份证)\s*[=:：]|\d{14,}", re.I)


def _name(value: str | None, limit: int = 32) -> str:
    if not isinstance(value, str) or not value.isprintable() or _UNSAFE.search(value) or _REDACTOR.clean(value) != value:
        return ""
    value = value.strip()
    return value if len(value) <= limit else value[:limit] + "…"


def _when(stamp, day=None):
    return _local(stamp).strftime("%m-%d %H:%M") if stamp else day.strftime("%m-%d")


def login_events(period: _Period):
    # 失败时记录的是被尝试的账号，禁止归到本人。
    return and_(period.events(Oplog.ts), Oplog.user_id.is_not(None), period.includes(Oplog.user_id),
                Oplog.action == "登录", Oplog.result == "成功", Oplog.object_type == "user")


def _logins(session, period):
    query = (select(Oplog.user_id, Oplog.ts).where(login_events(period))
             .order_by(Oplog.ts.desc(), Oplog.id.desc()))
    for uid, ts in session.execute(query.execution_options(yield_per=256)):
        yield uid, "login", 1, _when(ts)


def _uploads(session, period):
    u = UsageUpload
    # 同一批次内按来源汇总，只展示文件名示例，避免把完整路径和客户目录带入群聊。
    group = (u.user_id, u.day, u.folder_name, u.batch_no, u.category)
    query = (select(*group, func.max(u.uploaded_at), func.count(), func.min(u.rel_path), func.max(u.rel_path))
             .where(period.facts(u)).group_by(*group)
             .order_by(u.day.desc(), func.max(u.uploaded_at).desc(), *group))
    labels = {"new": "新项目", "extra": "补充资料", "main": "追加主图"}
    for uid, day, folder, _, source, ts, n, first, last in session.execute(query.execution_options(yield_per=256)):
        project = parse_folder(_relative(folder, single=True) or "")
        title = _name(project.project) if project else ""
        examples = []
        for path in (first, last):
            leaf = _name((_relative(path) or "").rsplit("/", 1)[-1])
            if leaf and leaf not in examples:
                examples.append(leaf)
        subject = labels.get(source, "文件") + (f"「{title}」" if title else "")
        if examples:
            subject += " " + "、".join(examples) + ("等" if n > len(examples) else "")
        yield uid, "upload", n, f"{_when(ts, day)} {subject} 共 {n} 个"


def _searches(session, period):
    u, log = UsageSearch, SearchLog
    # 只关联同账号、同模式、同意图的期内末条日志。旧快捷日志没有关联键，不按时间猜测。
    intent = case((log.mode == "semantic", log.parsed["v21"]["intent_id"].as_string()),
                  else_=log.parsed["intent_id"].as_string())
    last = (select(log.user_id, log.mode, intent.label("intent"), func.max(log.id).label("log_id"))
            .where(period.events(log.ts), period.includes(log.user_id), intent.is_not(None))
            .group_by(log.user_id, log.mode, intent).subquery())
    match = and_(u.user_id == last.c.user_id, u.mode == last.c.mode, u.intent_id == last.c.intent)
    query = (select(u.user_id, u.day, u.mode, u.outcome, log.ts, log.query, log.result_count)
             .select_from(u).outerjoin(last, match).outerjoin(log, log.id == last.c.log_id)
             .where(period.facts(u)).order_by(u.day.desc(), log.ts.desc(), log.id.desc(), u.intent_id))
    outcomes = {"results": "有结果", "zero": "零结果", "failed": "失败", "pending": "待回执"}
    for uid, day, mode, outcome, ts, query_text, hits in session.execute(query.execution_options(yield_per=256)):
        result = outcomes.get(outcome, "未确认")
        if outcome in ("results", "zero") and hits is not None:
            # 复用意图的后续搜索可能改变结果，不能把首次回执的结果套给最新检索词。
            last_result = f"首屏返回 {hits} 项结果" if hits else "零结果"
            result = last_result if (outcome == "zero") == (hits == 0) else f"首次{result}，最近{last_result}"
        term = _name(query_text)
        label = "快捷" if mode == "quick" else "AI"
        subject = f"「{term}」" if term else "（词未记录或已隐藏）"
        yield uid, "search", 1, f"{_when(ts, day)} {label}{subject} · {result}"


def _projects(session, period):
    u = UsageProject
    query = (select(u.user_id, u.day, Project.project_name)
             .outerjoin(Project, Project.id == u.project_id).where(period.facts(u))
             .order_by(u.day.desc(), u.project_id.desc()))
    for uid, day, title in session.execute(query.execution_options(yield_per=256)):
        yield uid, "project", 1, f"{day:%m-%d} {_name(title) or '项目名未记录或已隐藏'}"


def _reviews(session, period):
    r = ReviewRound
    title = ReviewSnapshot.content["review"]["batch"]["project_name"].as_string()
    query = (select(r.reviewer_id, r.decided_at, r.stage, r.decision, r.round, r.batch_id, Batch.batch_no, title)
             .join(Batch, Batch.id == r.batch_id).join(ReviewSnapshot, ReviewSnapshot.id == r.snapshot_id)
             .where(period.events(r.decided_at), period.includes(r.reviewer_id), r.decision.in_(("pass", "reject")))
             .order_by(r.decided_at.desc(), r.id.desc()))
    for uid, ts, stage, decision, round_no, batch_id, number, project in session.execute(query.execution_options(yield_per=256)):
        action = ("初审" if stage == "first" else "终审") + ("通过" if decision == "pass" else "驳回")
        subject = _name(project) or _name(number) or f"批次 {batch_id}"
        yield uid, "review", 1, f"{_when(ts)} {action}「{subject}」第 {round_no} 轮"


def _access(session, period):
    a = AccessLog
    query = (select(a.user_id, a.kind, func.max(a.ts), func.count())
             .where(period.events(a.ts), period.includes(a.user_id), a.outcome.in_(("allowed", "warning")),
                    a.kind.in_(("preview", "nas_preview", "download", "nas_download")))
             .group_by(a.user_id, a.kind).order_by(func.max(a.ts).desc(), a.kind))
    for uid, kind, ts, n in session.execute(query):
        origin = "NAS 浏览" if kind.startswith("nas_") else "正式库"
        yield uid, kind.removeprefix("nas_"), n, f"{origin} {n} 次，最近 {_when(ts)}"


_READERS = {"activity": _logins, "uploads": _uploads, "search": _searches, "projects": _projects,
            "review": _reviews, "downloads": _access}
_LABELS = {"login": "登录", "upload": "上传", "search": "检索", "project": "原上传项目入库",
           "review": "审核", "preview": "放行预览", "download": "放行下载"}
_UNITS = {"upload": "个文件", "project": "个"}
_EXAMPLES = 12


def collect_people(session: Session, period: _Period, sections: set[str]) -> list[dict]:
    """有操作的成员全部保留，分项总量不限，例子按最近时间取，SQL 次数与人员数无关。"""
    members = defaultdict(dict)
    for section, reader in _READERS.items():
        if section not in sections:
            continue
        for uid, kind, n, detail in reader(session, period):
            action = members[uid].setdefault(kind, dict(section=section, count=0, details=[]))
            action["count"] += n
            if len(action["details"]) < _EXAMPLES:
                action["details"].append(detail)
    users = select(User.id, User.display_name, User.username).where(User.username.not_in(period.excluded))
    names = {uid: _name(display, 24) or _name(account, 24) or f"成员 {uid}"
             for uid, display, account in session.execute(users) if uid in members}
    repeats = Counter(names.values())
    result = []
    for uid in sorted(names, key=lambda user: (-sum(a["count"] for a in members[user].values()), user)):
        name = names[uid]
        if repeats[name] > 1:
            name += f"（成员 {uid}）"
        actions = members[uid]
        for kind, action in actions.items():
            action["text"] = f"{_LABELS[kind]} {action['count']} {_UNITS.get(kind, '次')}"
        result.append(dict(name=name, actions=list(actions.values())))
    return result
