"""把用户原话、对象分组与人工重点编译为本轮固定的评分条件。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import re

from app.schemas.search import FocusField, SearchGroup
from app.services.ai.field_catalog import FIXED_FIELDS
from . import policy
from .evidence import exact, related_group
from .plan import Plan
from .scoring import _FIELD_SEPARATOR, category_terms

LABELS = {**FIXED_FIELDS, "display_name": "商品名称", "free_text": "商品描述", "kind": "类型",
          "appearance": "造型", "packaging": "包装", "background": "背景", "compatibility": "适配对象", "text": "描述"}
_DIMENSIONS = {"text": "free_text", "appearance": "free_text", "background": "free_text",
               "packaging": "free_text", "compatibility": "free_text"}
_TOPIC_FIELDS = {"usage_scene": "scene", "festival": "festival", "audience": "audience", "style": "style"}


@dataclass(frozen=True, slots=True)
class Demand:
    field: str
    term: str
    target: str = "product"
    role: str = "must"
    manual: bool = False
    required: bool = False
    alternatives: tuple[str, ...] = ()
    weight: float = 0.

    @property
    def dimension(self) -> str:
        return _DIMENSIONS.get(self.field, self.field)


@dataclass(slots=True)
class Branch:
    group_id: int
    targets: dict[str, list[Demand]]
    related: bool


@dataclass(slots=True)
class Profile:
    intent: str
    core: str
    base_weights: dict[str, float]
    weights: dict[str, float]
    terms: dict[str, str]
    warnings: list[str]
    inferred: dict[str, str]
    branches: list[Branch]


def _intent(group: SearchGroup, plan: Plan) -> str:
    if any(r.target != "product" or r.field == "kind" and r.span == "套装" for r in group.must):
        return "set"
    keys = {r.field for r in group.must or group.prefer}
    if "category" in keys:
        if len(keys - {"category", "kind"}) > 1:
            return "combination"
        return "attribute" if keys - {"category", "kind"} else "product"
    # 仅采纳在原文条件中确有根据的建议，避免模型遗漏主体后加宽为跨品类检索。
    if "festival" in keys:
        return "festival"
    if plan.advice:
        for key in plan.advice.field_priority:
            if key in keys and key in _TOPIC_FIELDS and plan.advice.intent == _TOPIC_FIELDS[key]:
                return plan.advice.intent
    for key, intent in _TOPIC_FIELDS.items():
        if key in keys:
            return intent
    if keys & {"craft", "material"}:
        return "craft"
    return "inspiration" if "text" in keys else "attribute"


def _contains(field: str, original: str, other: str) -> bool:
    if exact(field, original, other):
        return True
    if field == "category":
        return (original in category_terms(other) or other.endswith(original)
                or original.endswith("子") and other.endswith(original[:-1]))
    return field not in {"size", "color", "kind"} and original.casefold() in other.casefold()


def _conflict(demand: Demand, choices: list[str]) -> bool:
    if demand.role == "exclude":
        return any(_contains(demand.field, demand.term, word) for word in choices)
    if demand.role != "must":
        return False
    return not any(_contains(demand.field, demand.term, word) or _contains(demand.field, word, demand.term)
                   for word in choices)


def _manual(demands: list[Demand], entry: FocusField, inferred: str) -> list[Demand]:
    key = entry.field
    original = [d for d in demands if d.dimension == key and d.role != "exclude"]
    choices = [s.strip() for s in _FIELD_SEPARATOR.split(entry.value) if s.strip()]
    specified = bool(choices) and entry.value != inferred
    if specified and any(_conflict(d, choices) for d in demands if d.dimension == key):
        raise ValueError(f"人工指定的{LABELS[key]}「{entry.value}」与原话的必要条件或排除条件冲突，请修改后重试")
    if not specified and original:
        return [replace(d, manual=True, required=entry.required) if d in original else d for d in demands]
    # 有明确人工内容时替代模型偏好和辅助语义。必要原词保留，不能通过输入一个更宽泛的词将其抹去。
    keep = [d for d in demands if d.dimension != key or d.role in ("must", "exclude")]
    targets = sorted({d.target for d in original if d.role != "context"}) or ["product"]
    for target in targets:
        keep.append(Demand(key, entry.value or inferred, target, "manual", True, entry.required))
    return keep


def _collect(group: SearchGroup, plan: Plan, spans: dict[str, list[str]]) -> list[Demand]:
    demands = []
    for role in ("must", "prefer", "exclude"):
        for rule in getattr(group, role):
            aliases = ()
            if role != "exclude" and len(spans.get(rule.field, [])) == 1:
                # 同一字段有多个对象时，平铺的扩展词无法可靠归属到某一对象。
                aliases = tuple(word for word in plan.fields.get(rule.field, []) if word != rule.span)
            d = Demand(rule.field, rule.span, rule.target, role, alternatives=aliases)
            if d not in demands:
                demands.append(d)
    return demands


def _join(spans: dict[str, list[str]]) -> dict[str, str]:
    return {key: "、".join(dict.fromkeys(items)) for key, items in spans.items() if items}


def prepare(query: str, plan: Plan, focus: list[FocusField]) -> Profile:
    spans: dict[str, list[str]] = {}
    for g in plan.groups:
        for r in g.must + g.prefer:
            if r.field in FIXED_FIELDS:
                spans.setdefault(r.field, []).append(r.span)
    inferred = _join(spans)
    warnings, branches, cores, intents = [], [], [], []
    base, weights = Counter(), Counter()
    terms: dict[str, list[str]] = {}
    related_id = related_group(plan.groups, query) if not focus else None
    for group in plan.groups:
        intent = _intent(group, plan)
        intents.append(intent)
        demands = _collect(group, plan, spans)
        positive = [d for d in demands if d.role != "exclude" and d.field != "kind"]
        core = " ".join(dict.fromkeys(d.term for d in positive)) or group.rules[0].span
        if intent in _TOPIC_FIELDS.values() and len(positive) == 1:
            core = positive[0].term
        elif plan.advice and len(plan.groups) == 1 and intent == "inspiration":
            core = plan.advice.core
        cores.append(core)
        fields = {d.dimension for d in positive}
        preferred = fields - {d.dimension for d in positive if d.role == "must"}
        # 纯节日词没有赠礼、人群或商品要求；复合节庆场景才启用完整的五字段模板。
        template = "attribute" if fields == {"festival"} and not re.search(r"送|赠|礼品|礼物", query) else intent
        auto = policy.base_weights(template, fields or {"kind"}, preferred)
        for key in auto:
            if key in fields or key == "kind":
                continue
            # 辅助字段只用主题向量和标签加权，不能冒充用户已提出的限制或用于自动填值。
            term = "送礼" if key == "usage_scene" and re.search(r"送|赠|礼品|礼物", query) else core
            demands.append(Demand(key, term, role="context"))
        active = set()
        for entry in focus:
            key = entry.field
            if not entry.value and key not in inferred and (entry.required or key not in auto):
                warning = f"原话未明确{LABELS[key]}，请指定内容"
                if entry.required:
                    raise ValueError(warning + "后再设为必须满足")
                warnings.append(warning + "后再加权")
                continue
            if entry.value and not any(s.strip() for s in _FIELD_SEPARATOR.split(entry.value)):
                raise ValueError(f"请指定有效的{LABELS[key]}")
            demands = _manual(demands, entry, inferred.get(key, ""))
            active.add(key)
        final = policy.boost(auto, active)
        counts = Counter(d.dimension for d in demands if d.role != "exclude")
        targets: dict[str, list[Demand]] = {"product": []}
        for d in demands:
            if d.role != "exclude":
                d = replace(d, weight=final.get(d.dimension, 0.) / counts[d.dimension])
                if d.dimension != "kind":
                    terms.setdefault(d.dimension, []).append(d.term)
            targets.setdefault(d.target, []).append(d)
        branches.append(Branch(group.id, targets, related_id == group.id))
        base.update(auto)
        weights.update(final)
    intent = "multiple" if len(intents) > 1 else next(iter(intents), "inspiration")
    # 不同“或”组互不借分。页面概览展示各组权重的均值，逐件详情保留实际命中组。
    return Profile(intent, " 或 ".join(cores)[:250], policy.normalized(base), policy.normalized(weights),
                   _join(terms), list(dict.fromkeys(warnings)), inferred, branches)
