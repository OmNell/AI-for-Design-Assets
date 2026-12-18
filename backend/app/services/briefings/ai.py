"""百炼只选择、组合和排序观察与建议。可外发的每句话均由本地指标及固定文案生成。"""
from __future__ import annotations

import json

from app.services.ai.client import AiCallError, AiClient
from app.services.briefings.stats import METRICS

_LIMIT = {"short": 1, "standard": 2, "detailed": 3}
_ACTIONS = {
    "activity": ("结合成员使用情况核对活跃分布", "对照团队排班了解使用情况"),
    "uploads": ("按上传来源核对文件构成", "结合上传量评估存储空间"),
    "projects": ("按项目分类查看首次入库情况", "对照项目计划核实入库进度"),
    "review": ("核对待审批次的领取和处理进度", "分初审和终审查看处理时长"),
    "quality": ("复核驳回原因并完善提交前检查", "按审核阶段检查重复驳回情况"),
    "search": ("抽查常用检索词的匹配效果", "结合检索回执排查无结果或失败的请求"),
    "downloads": ("按访问来源核对下载需求", "查看下载回执并排查中断原因"),
    "sensitive": ("在站内按日志编号复核操作记录", "核查高关注操作的授权情况"),
    "system": ("按任务类型复核失败记录", "核对模型调用量和用量预算"),
}
_INSTRUCTION = """你负责设计资产工作台运营简报。根据 metrics 中的当前值 value、上期值 previous 和已核实的
observation，选择最值得关注的指标，按紧急性和影响排序。优先考虑逾期、失败、高关注操作或显著变化，
不要把零次异常视为风险。无可比值时不可推断趋势。若同一主题另一个指标能补充说明，可配成一组。
根据主指标的 section 从 actions[section] 中选择最合适的建议，下标从零开始。
只返回 JSON 对象 {"highlights":[{"metric":"主指标key","related":"补充指标key","action":0}]}。
related 可省略。至少一组，至多 limit 组，所有指标不重复。只用给出的 key，不写其他字段、说明或代码块。"""


def _observation(key: str, label: str, unit: str, value: float, previous: float | None) -> str:
    def display(n):
        if unit == "B":
            return f"{n / 1048576:,.2f} MiB"
        return f"{n:,}{unit}"

    if key in {"waiting", "overdue"}:
        return f"{label} {display(value)}"
    if previous is None:
        return f"本期{label} {display(value)}"
    if value == previous:
        return f"{label} {display(value)}，与上期持平"
    change = "升至" if value > previous else "降至"
    return f"{label}从上期的 {display(previous)} {change} {display(value)}"


def _unique(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _render(raw: str, metrics: dict, limit: int) -> str:
    result = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(result, dict) or set(result) != {"highlights"}:
        raise ValueError
    groups = result["highlights"]
    if not isinstance(groups, list) or not 1 <= len(groups) <= limit:
        raise ValueError
    used, lines = set(), []
    for group in groups:
        if not isinstance(group, dict) or set(group) not in ({"metric", "action"}, {"metric", "related", "action"}):
            raise ValueError
        keys = [group["metric"]]
        if group.get("related") is not None:
            keys.append(group["related"])
        for key in keys:
            if not isinstance(key, str) or key not in metrics or key in used:
                raise ValueError
            used.add(key)
        section = metrics[keys[0]]["section"]
        if any(metrics[k]["section"] != section for k in keys):
            raise ValueError
        action = group["action"]
        if type(action) is not int or not 0 <= action < len(_ACTIONS[section]):
            raise ValueError
        if set(keys) == {"waiting", "overdue"}:
            observation = metrics["waiting"]["observation"]
            if metrics["waiting"]["value"]:
                observation += f"，其中 {metrics['overdue']['value']} 批已逾期" if metrics["overdue"]["value"] else "，尚无逾期"
        else:
            observation = "，".join(metrics[k]["observation"] for k in keys)
        lines.append(observation + "。建议" + _ACTIONS[section][action] + "。")
    return "\n".join(lines)


def summarize(client: AiClient, data: dict, depth: str) -> str:
    """忽略原始标签、明细、自由文本与所有非白名单字段。模型不能直接撰写消息正文。"""
    supplied = {m["key"]: m for m in data["metrics"]}
    metrics = {}
    for key, label, unit, section in METRICS:
        if key not in supplied or section not in _ACTIONS:
            continue
        current, previous = supplied[key].get("value"), supplied[key].get("previous")
        if current is None:
            continue
        if any(n is not None and (type(n) not in (float, int) or not 0 <= n <= 1e30) for n in (current, previous)):
            raise AiCallError("简报指标格式不正确")
        metrics[key] = dict(key=key, label=label, unit=unit, section=section, value=current, previous=previous,
                            observation=_observation(key, label, unit, current, previous))
    if not metrics or depth not in _LIMIT:
        raise AiCallError("缺少可用于简报分析的指标或详略设置")
    limit = min(len(metrics), _LIMIT[depth])
    actions = {m["section"]: _ACTIONS[m["section"]] for m in metrics.values()}
    payload = dict(limit=limit, metrics=list(metrics.values()), actions=actions)
    return client.briefing_once(_INSTRUCTION, payload, lambda raw: _render(raw, metrics, limit))
