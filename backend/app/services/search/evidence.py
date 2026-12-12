"""只根据本次送审的片段生成理由。全局编号、模型自由文本不进入结果。"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.search import Requirement, SearchGroup, VerificationStatus
from app.services.ai.field_catalog import FIXED_FIELDS
from app.tag_values import split_terms
from .intent import PAPER_SIZE
from .scoring import Candidate, _COLOR_SHADES, _confirmed_match

LABELS = {**FIXED_FIELDS, "name": "名称", "kind": "类型", "description": "描述"}
IDENTITY = {"category", "name", "material_name"}
DETAIL = {"description", "name", "structure", "style", "craft"}
SHADES = set("红橙黄绿青蓝紫黑白灰棕金银粉咖") | {v for group in _COLOR_SHADES.values() for v in group}
UNITS = {"l": ("volume", 1000), "升": ("volume", 1000), "ml": ("volume", 1), "毫升": ("volume", 1),
         "cm": ("length", 10), "厘米": ("length", 10), "mm": ("length", 1), "毫米": ("length", 1),
         "kg": ("mass", 1000), "千克": ("mass", 1000), "g": ("mass", 1), "克": ("mass", 1)}


def _quantity(text: str) -> tuple[str, Decimal] | None:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([a-zA-Z]+|[\u3400-\u9fff]+)", text.strip())
    if match and (unit := UNITS.get(match[2].lower())):
        return unit[0], Decimal(match[1]) * unit[1]
    return None


def exact(key: str, term: str, value: str) -> bool:
    if key == "size" and (quantity := _quantity(term)):
        return _quantity(value) == quantity
    return _confirmed_match(key, [term], value)


def conflict(rule: Requirement, facts: dict[str, str], excluded: bool) -> bool:
    """只对明确、可比较的事实行使否决权。其他差异留给语义核验。"""
    key, term = rule.field, rule.span
    value = facts.get(key, "")
    if not value:
        return False
    if exact(key, term, value):
        return excluded
    if excluded:
        return False
    if key == "kind":
        return term in ("套装", "单品")
    if key == "size":
        if quantity := _quantity(term):
            other = _quantity(value)
            return bool(other and other[0] == quantity[0])
        return bool(PAPER_SIZE.fullmatch(term) and PAPER_SIZE.fullmatch(value))
    if key == "color":
        values = split_terms(value)
        return (term.removesuffix("色") in SHADES and bool(values)
                and all(item.removesuffix("色") in SHADES for item in values))
    return False


def evidence(candidate: Candidate, kind: str, clean: Callable[[str], str], member: int = 0) -> list[list]:
    # 每条证据独立完整。超长字段不截断否定语境，不将已脱敏的残句当作事实。
    rows = [[member, "kind", "单品" if kind == "item" else "套装"]]

    def add(key: str, raw: str, limit: int) -> None:
        text = clean(raw).strip()
        if text and len(text) <= limit and "[已省略]" not in text:
            rows.append([member, key, text])

    add("name", candidate.name, 120)
    for key in FIXED_FIELDS:
        if key in candidate.tags:
            add(key, candidate.tags[key], 100)
    description = clean(candidate.description)
    if len(description) <= 300:
        add("description", description, 300)
    else:
        remaining = 300
        for sentence in re.split(r"(?<=[。！？\n])", description):
            if 0 < len(sentence) <= remaining:
                add("description", sentence, remaining)
                remaining -= len(sentence)
    return rows


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    index: int = Field(gt=0)
    group: int | None = None
    decision: Literal["pass", "conflict", "unknown"]
    support: list[list[int]] = Field(default_factory=list, max_length=32)
    equivalent: list[int] = Field(default_factory=list, max_length=16)
    failed: int | None = None
    ref: int | None = None
    missing: list[int] = Field(default_factory=list, max_length=32)


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    intent_issue: str | None = Field(default=None, max_length=250)
    checks: list[Check] = Field(max_length=60)
    order: list[int] = Field(max_length=10)


@dataclass
class Review:
    reasons: dict[int, str] = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)
    status: VerificationStatus = "verified"
    disputed: list[int] = field(default_factory=list)
    intent_issue: bool = False


def _valid_source(rule: Requirement, key: str, facts: dict[str, str]) -> bool:
    if rule.field == "kind":
        return key == "kind"
    if rule.field == "category":
        return key == "category" if "category" in facts else key in IDENTITY
    if rule.field in ("appearance", "packaging", "background", "compatibility"):
        return key in DETAIL | {"usage_scene", "material_name"}
    if rule.field == "text":
        # 首轮无法拆解整句时，孤立的颜色、场景等标签不足以证明整句。
        return key in IDENTITY | {"description", "structure"} or exact(key, rule.span, facts.get(key, ""))
    if rule.field in facts:
        return key == rule.field
    return key in ("name", "description", "material_name", "structure")


def proof(check: Check, group: SearchGroup, rows: list[list]) -> str | None:
    """资料序号从 1 开始。一个成员的所有条件必须指向同一件可见商品。"""
    if (check.decision != "pass" or check.group != group.id or any(len(pair) != 2 for pair in check.support)
            or check.failed is not None or check.ref is not None or check.missing):
        return None
    refs = dict(check.support)
    required = {r.id for r in group.must + group.exclude}
    if (len(refs) != len(check.support) or not required.issubset(refs)
            or not refs.keys() <= {r.id for r in group.rules}
            or len(set(check.equivalent)) != len(check.equivalent) or not set(check.equivalent) <= refs.keys()
            or not refs.keys() & {r.id for r in group.must + group.prefer}):
        return None
    bindings = {"product": 0}
    reasons = []
    for rule in group.rules:
        if rule.id not in refs:
            continue
        ref = refs[rule.id]
        if not 1 <= ref <= len(rows):
            return None
        owner, key, value = rows[ref - 1]
        if bindings.setdefault(rule.target, owner) != owner or len(set(bindings.values())) != len(bindings):
            return None
        facts = {k: v for source, k, v in rows if source == owner}
        excluded = rule in group.exclude
        if not _valid_source(rule, key, facts) or conflict(rule, facts, excluded):
            return None
        if excluded and rule.field in ("material", "size", "color") and key != rule.field:
            if key != "description" or rule.span not in value or not re.search(r"不含|不带|无|非|不使用", value):
                return None
        if rule.field == "color" and key != "color" and rule.span.removesuffix("色") not in value:
            return None
        if rule.field == "category" and not excluded and not exact("category", rule.span, value):
            # 音响和音箱可以是同义词，配件和图案不能靠包含主体词通过。
            if rule.id not in check.equivalent:
                return None
            if key == "category" and value.startswith(rule.span) and not value.endswith(rule.span):
                return None
        if rule.field == "kind" and not excluded and rule.span != value:
            return None
        prefix = f"成员{owner} " if owner else ""
        reasons.append(f"{prefix}{LABELS[key]}「{value}」")
    # 聚合品类与聚合属性无法证明是同一件商品。成员查询必须提供成员证据。
    product_rules = [r.field for r in group.must if r.target == "product"]
    root = {k: v for source, k, v in rows if not source}
    if (root["kind"] == "套装" and "category" in product_rules and len(product_rules) > 1
            and len(split_terms(root.get("category", ""))) > 1 and len(bindings) == 1):
        return None
    return " · ".join(dict.fromkeys(reasons))


def evaluate(raw: str, payload: list[dict], groups: list[SearchGroup], compact: bool) -> Review:
    verdict = Verdict.model_validate_json(raw)
    result = Review()
    if verdict.intent_issue:
        result.status, result.intent_issue = "uncertain", True
        result.counts["unreviewed"] = len(payload)
        return result
    checks = {c.index: c for c in verdict.checks}
    if (len(checks) != len(verdict.checks) or len(set(verdict.order)) != len(verdict.order)
            or any(i > len(payload) for i in checks)
            or set(verdict.order) != {i for i, c in checks.items() if c.decision == "pass"}):
        raise ValueError("候选序号或通过名单无效")
    by_id = {group.id: group for group in groups}
    for index in verdict.order:
        check = checks[index]
        group = by_id.get(check.group)
        if group and (reason := proof(check, group, list(payload[index-1]["evidence"].values()))):
            result.reasons[index] = reason
        else:
            result.disputed.append(index)
    result.counts.update(c.decision for c in checks.values() if c.decision != "pass")
    result.counts["pass"] = len(result.reasons)
    result.counts["unreviewed"] = len(result.disputed)
    missing = len(payload) - len(checks)
    result.counts["not_selected" if compact else "unreviewed"] += missing
    if result.counts["unreviewed"]:
        result.status = "partial"
    elif result.counts["unknown"] and not result.reasons:
        result.status = "uncertain"
    return result


def direct_check(index: int, rows: list[list], groups: list[SearchGroup],
                 synonyms: dict[str, list[str]] | None = None) -> Check:
    """本地只认逐项明确的原词。仅开发假模型可注入固定的模拟同义词。"""
    facts = {k: v for source, k, v in rows if not source}
    for group in groups:
        support = []
        for rule in group.must + group.exclude + group.prefer:
            if rule.target != "product":
                break
            terms = [rule.span, *(synonyms or {}).get(rule.span, [])]
            key = rule.field
            ref = next((i for i, (source, k, v) in enumerate(rows, 1)
                        if not source and (k == key or (key == "text" and k in IDENTITY))
                        and any(exact(k, term, v) for term in terms)), None)
            if rule in group.exclude:
                if ref or key not in ("kind", "color", "size", "category", "material") or key not in facts:
                    break
                if key in ("color", "size") and not conflict(rule, facts, False):
                    break
                ref = next(i for i, (owner, k, _) in enumerate(rows, 1) if not owner and k == key)
            if ref:
                support.append([rule.id, ref])
            elif rule not in group.prefer:
                break
        else:
            check = Check(index=index, group=group.id, decision="pass", support=support)
            if proof(check, group, rows):
                return check
    return Check(index=index, decision="unknown")
