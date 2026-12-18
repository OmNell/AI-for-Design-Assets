"""按操作流水增量识别规则事件。内容只在站内保存，向外仅提供分类计数。"""
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AccessLog, AiCall, Oplog
from app.services.usage import CST, _local
from app.services.usage.sensitive import EVENTS

from .stats import waiting_batches

WATCH = {action for action, event in EVENTS.items() if event.high} | {"入库异常"}


def scan(session: Session, state: dict, now: datetime, threshold: int, review) -> tuple[dict, dict | None]:
    old = state["op"]
    cursor = session.scalar(select(Oplog.id).order_by(Oplog.id.desc()).limit(1)) or 0
    counts = Counter()
    rows = []

    def record(category, item, when):
        counts[category] += 1
        if len(rows) < 100:
            rows.append([when.strftime("%Y-%m-%d %H:%M"), category, item])

    entries = session.execute(select(Oplog.id, Oplog.ts, Oplog.action, Oplog.after).where(
        Oplog.id > old, Oplog.id <= cursor, Oplog.action.in_(WATCH)).order_by(Oplog.id))
    for ident, ts, action, after in entries:
        if action == "任务执行失败":
            if not isinstance(after, dict) or after.get("kind") not in ("backup", "asset_recovery", "asset_recovery_apply"):
                continue
            action = "备份或恢复任务失败"
        record(action, f"日志 #{ident}", _local(ts))

    # 只在一次滑动窗口内首次达到阈值时提示，持续超限不会每分钟重发。
    downloads = dict(session.execute(select(AccessLog.user_id, func.count()).where(
        AccessLog.kind.in_(("download", "nas_download")), AccessLog.outcome.in_(("allowed", "warning")),
        AccessLog.ts >= max(now - timedelta(minutes=10), datetime.fromisoformat(state["since"])),
        AccessLog.ts <= now).group_by(AccessLog.user_id).having(func.count() >= threshold)).all())
    hot = list(downloads)
    for uid in set(hot) - set(state.get("hot", [])):
        record("十分钟内下载放行达到阈值", f"用户 #{uid}，放行 {downloads[uid]} 次", now.astimezone(CST))

    last, failures = state["ai"], state.get("failures", 0)
    for last, ok, ts in session.execute(select(AiCall.id, AiCall.success, AiCall.created_at)
                                        .where(AiCall.id > last).order_by(AiCall.id)):
        failures = 0 if ok else failures + 1
        if failures == 3:
            record("连续三次模型调用失败", f"调用 #{last}", _local(ts))

    overdue = []
    already = set(state.get("overdue", []))
    for ident, number, status, since, late in waiting_batches(session, now, review):
        if late:
            key = f"{ident}/{status}/{since.isoformat()}"
            overdue.append(key)
            if key not in already:
                record("审核逾期", f"{number} · {status}", now.astimezone(CST))
    current = dict(op=cursor, ai=last, failures=failures, hot=hot, overdue=overdue, since=state["since"])
    if not counts:
        return current, None
    return current, dict(coverage="complete", notes=["按规则提示需要核查的事件，下载放行不代表已保存。"],
        metrics=[dict(key=f"alert_{i}", label=k, value=v, previous=None, unit="项", section="sensitive")
                 for i, (k, v) in enumerate(counts.items())],
        sections=[dict(key="sensitive", title="预警明细", columns=["北京时间", "触发规则", "核查线索"],
                       rows=rows, note="最多显示前 100 项，完整记录可在工作台核查。")],
        summary=f"共发现 {sum(counts.values())} 项需要核查的事件，请在工作台查看明细。")
