"""周期和外发文案。预览与实际投递共用同一份不可编辑的快照。"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta

from app.db.models import Briefing
from app.errors import AppError
from app.services.usage import CST
from .dingtalk import MESSAGE_BYTES

TITLES = {"daily": "运营日报", "weekly": "运营周报", "monthly": "运营月报", "alert": "运营预警"}
DAY = timedelta(days=1)
_MARKDOWN = str.maketrans("*_`~|#", "＊＿｀～｜＃")


def period(kind: str, selected: date, today: date) -> tuple[date, date]:
    if selected > today:
        raise AppError("future_date", "简报日期不能晚于今天", 422)
    if kind == "weekly":
        start = selected - timedelta(days=selected.weekday())
        return start, min(today, start + 6 * DAY)
    if kind == "monthly":
        return selected.replace(day=1), min(today, selected.replace(day=monthrange(selected.year, selected.month)[1]))
    return selected, selected


def due(kind: str, at: str, now: datetime) -> datetime:
    """只补最近一个已到点的自然周期，避免长时间停机后集中推送。"""
    moment = datetime.combine(now.astimezone(CST).date(), time.fromisoformat(at), CST)
    if moment > now:
        moment -= DAY
    if kind == "weekly":
        return moment - timedelta(days=moment.weekday())
    if kind == "monthly":
        return moment.replace(day=1)
    return moment


def dashboard_link(auth, session, report_id: int) -> str:
    server = auth.config.server
    if server.share_permanent_links and "catalog.permanent_links" not in auth.features.unavailable(session):
        return f"{server.public_base_url.rstrip('/')}/admin/briefings?report={report_id}"
    return ""


def local_summary(metrics: list[dict]) -> str:
    values = {m["key"]: m for m in metrics if m["value"] is not None}
    if not values:
        return "本期没有可统计的记录，请检查所选日期和看板采集范围。"
    watch = {"overdue": "核对待审批次的处理进度", "jobs_failed": "检查后台任务记录",
             "high": "按日志编号复核高关注操作", "ai_failed": "检查模型调用情况",
             "repeated_rejections": "复核重复驳回的原因", "zero": "检查检索词和资产覆盖范围",
             "interrupted": "核对下载回执"}
    lines = []
    for key, action in watch.items():
        item = values.get(key)
        if item and item["value"]:
            lines.append(f"{item['label']} {item['value']}{item['unit']}，建议{action}。")
    if lines:
        return "\n".join(lines[:3])
    changes = []
    for item in values.values():
        if item["previous"] is None or item["value"] == item["previous"] or item["unit"] == "B":
            continue
        diff = round(item["value"] - item["previous"], 2)
        unit = " 个百分点" if item["unit"] == "%" else item["unit"]
        changes.append(f"{item['label']}较上期{'增加' if diff > 0 else '减少'} {abs(diff)}{unit}。")
    if changes:
        return "".join(changes[:3])
    return "本期" + "，".join(f"{m['label']} {m['value']}{m['unit']}" for m in list(values.values())[:3]) + "。"


def _people_lines(people: list[dict], budget: int) -> str:
    """先尽量装下全部人员和操作次数，余量优先补充项目、文件和检索词。只按完整条目截取。"""
    title = f"#### 成员操作 · {len(people)} 人（北京时间，明细节选）"
    budget -= len(title.encode())
    items, examples = [], []
    footer = ""
    priority = {"uploads": 0, "search": 1, "activity": 2, "review": 3}
    for i, member in enumerate(people):
        actions = member["actions"]
        parts = [a["text"].replace(" ", "") for a in actions]
        head = f'\n- **{member["name"].translate(_MARKDOWN)}** · '
        cost = len((head + "，".join(parts)).encode())
        left = len(people) - i - 1
        notice = f"\n\n另有 {left} 人，请在工作台查看。" if left else ""
        if cost + len(notice.encode()) > budget:
            if not items:
                return title + f"\n\n共 {len(people)} 人，请在工作台查看。"
            break
        footer = notice
        budget -= cost
        items.append((head, parts))
        for j, action in enumerate(actions):
            for k, detail in enumerate(action["details"][:3]):
                examples.append((k, priority.get(action["section"], 4), i, j, detail))
    budget -= len(footer.encode())
    for _, _, i, j, detail in sorted(examples):
        extra = f"（{detail.translate(_MARKDOWN)}）"
        cost = len(extra.encode())
        if cost <= budget:
            items[i][1][j] += extra
            budget -= cost
    return title + "".join(head + "，".join(parts) for head, parts in items) + footer


def preview(report: Briefing, data: dict, link: str) -> str:
    """明细只取显式开启的受控成员摘要，不读取站内表格、备注或日志原文。"""
    lines = [f"### 设计资产工作台 · {report.title}"]
    if data["coverage"] == "partial":
        lines.append("本期数据尚不完整，仅统计已采集部分。")
    if report.mode == "fallback":
        lines.append("AI 暂不可用，以下为本地统计。")
    lines.append(data["summary"].replace("\n", "  \n"))
    if report.kind == "alert":
        bullets = [f"- {m['label']} {m['value']}{m['unit']}" for m in data["metrics"]]
    else:
        # 每个主题合并为一行，异常数有值时才突出。站内保留全部数字和对比区间。
        groups = (
            ("active", "logins", "uploaders", "files", "projects"),
            ("approved", "rejected", "reject_rate", "overdue", "repeated_rejections"),
            ("searches", "zero", "failed", "low"),
            ("previews", "downloads", "interrupted"),
            ("sensitive", "high", "sensitive_failed"),
            ("ai_calls", "ai_failed", "jobs_failed"),
        )
        values = {m["key"]: m for m in data["metrics"] if m["value"] is not None}
        essential = {"active", "files", "projects", "approved", "rejected", "searches", "downloads",
                     "sensitive", "ai_calls", "reject_rate"}
        bullets = []
        for group in groups:
            items = [values[k] for k in group if k in values and (values[k]["value"] or k in essential)]
            if items:
                bullets.append("- " + " · ".join(f"{m['label']} {m['value']}{m['unit']}" for m in items))
    if bullets:
        lines.append("\n".join(bullets))
    links = [f"[在工作台查看详情（管理员）]({link})"] if link else []
    if report.kind != "alert" and data.get("ding_people") and data.get("people"):
        remaining = MESSAGE_BYTES - len("\n\n".join(lines + links).encode()) - 2
        lines.append(_people_lines(data["people"], remaining))
    lines.extend(links)
    text = "\n\n".join(lines)
    if len(text.encode()) > MESSAGE_BYTES:
        raise ValueError("简报超过机器人消息长度上限")
    return text
