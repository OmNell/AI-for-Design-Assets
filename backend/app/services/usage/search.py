"""管理员 AI 检索分析。按主动搜索计数，另累计其中实际发生的所有调用。"""
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.db.models import SearchLog, User
from app.schemas.search import SEARCH_FIELDS
from . import CST


def statistics(session, period, excluded):
    def instant(day):
        return datetime.combine(day, datetime.min.time(), CST).astimezone(timezone.utc)

    # 不回显旧版未采用本轮脱敏规范的原话，页码、点击、展开均不产生另一行 SearchLog。
    query = select(SearchLog).where(SearchLog.mode == "semantic", SearchLog.ts >= instant(period.start),
        SearchLog.ts < instant(period.end + timedelta(days=1)),
        SearchLog.user_id.not_in(select(User.id).where(User.username.in_(excluded))),
        SearchLog.parsed["v21"]["intent_id"].as_string().is_not(None)).order_by(SearchLog.id)
    intents = {}
    cost = Counter()
    for row in session.scalars(query.execution_options(yield_per=200)):
        info = row.parsed["v21"]
        key = row.user_id, info["intent_id"]
        item = intents.setdefault(key, {"fields": set(), "degraded": False})
        item["query"] = row.query.strip()
        item["fields"].update(f["field"] for f in info["focus"] if f["field"] in SEARCH_FIELDS)
        item["degraded"] |= info["degraded"]
        item["threshold"] = info["threshold"] if info["candidates"] else None
        item["empty"] = not row.result_count
        cost["ms"] += row.duration_ms
        cost["calls"] += len(row.ai_usage)
        for call in row.ai_usage:
            for name in ("input_tokens", "output_tokens"):
                cost[name] += call[name]
    popular, zero, low, fields = Counter(), Counter(), Counter(), Counter()
    for row in intents.values():
        fields.update(row["fields"])
        term = row["query"]
        if not term or "[已省略]" in term:
            continue
        popular[term] += 1
        if row["empty"]:
            zero[term] += 1
        elif row["threshold"] and row["threshold"] < 70:
            low[term] += 1

    def top(counts):
        return [dict(name=k, count=v) for k, v in counts.most_common(10)]

    return dict(searches=len(intents), manual=sum(bool(i["fields"]) for i in intents.values()),
        degraded=sum(i["degraded"] for i in intents.values()), avg_ms=round(cost["ms"] / max(1, len(intents))),
        popular=top(popular), zero=top(zero), low=top(low), fields=top(fields),
        **{k: cost[k] for k in ("calls", "input_tokens", "output_tokens")})
