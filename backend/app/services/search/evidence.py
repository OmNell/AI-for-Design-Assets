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
from .intent import PAPER_SIZE, STRICT_SCOPE
from .scoring import Candidate, KNOWN_COLORS, _confirmed_match, category_terms, color_values, spoken_category

LABELS = {**FIXED_FIELDS, "name": "名称", "kind": "类型", "description": "描述"}
IDENTITY = {"category", "name", "material_name"}
DETAIL = {"description", "name", "structure", "style", "craft"}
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
        values = color_values(value)
        return term.removesuffix("色") in KNOWN_COLORS and bool(values) and values <= KNOWN_COLORS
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
    decision: Literal["pass", "related", "conflict", "unknown"]
    relation: Literal["component", "packaging", "accessory"] | None = None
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


@dataclass(frozen=True)
class CategoryQuestion:
    subject: str
    category: str
    name: str
    group_id: int
    reason: str


class CategoryCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    index: int = Field(ge=1, le=10)
    relation: Literal["same", "subtype", "different", "unknown"]


class CategoryVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    checks: list[CategoryCheck] = Field(max_length=10)


@dataclass
class Review:
    reasons: dict[int, str] = field(default_factory=dict)
    groups: dict[int, int] = field(default_factory=dict)
    outcomes: dict[int, str] = field(default_factory=dict)
    status: VerificationStatus = "verified"
    disputed: list[int] = field(default_factory=list)
    questions: dict[int, CategoryQuestion] = field(default_factory=dict)
    intent_issue: bool = False

    @property
    def counts(self) -> Counter:
        return Counter(self.outcomes.values())

    def apply_categories(self, batch: list[int], raw: str) -> None:
        checks = CategoryVerdict.model_validate_json(raw).checks
        if sorted(c.index for c in checks) != list(range(1, len(batch) + 1)):
            raise ValueError("补判品类的序号不完整或重复")
        decisions = {c.index: c.relation for c in checks}
        for index, pid in enumerate(batch, 1):
            question = self.questions.pop(pid)
            relation = decisions[index]
            if relation in ("same", "subtype"):
                self.reasons[pid] = question.reason
                self.groups[pid] = question.group_id
                self.outcomes[pid] = "pass"
            else:
                self.outcomes[pid] = "unknown" if relation == "unknown" else "conflict"
        self.disputed = [pid for pid in self.disputed if pid not in batch]
        if not self.counts["unreviewed"]:
            self.status = "uncertain" if self.counts["unknown"] and not self.reasons else "verified"


def expandable(group: SearchGroup) -> bool:
    """只有完整命中的商品主体可以沿正式关系带出套装。"""
    return (not group.exclude and all(r.target == "product" and r.field != "kind" for r in group.rules)
            and any(r.field == "category" for r in group.must))


def related_group(groups: list[SearchGroup], query: str) -> int | None:
    """仅开放无附加要求的品类浏览，严格查询与复合属性不接受配套设计。"""
    if len(groups) != 1 or STRICT_SCOPE.search(query):
        return None
    group = groups[0]
    return group.id if expandable(group) and len(group.rules) == 1 else None


_RELATIONS = {"component": "核心部件", "packaging": "专用包装", "accessory": "专用配件"}
_INCIDENTAL = re.compile(r"不含|不带|不适用|不包括|不提供|仅供|除外|附赠|赠品|背景|图案|印花|说明书|说明卡|吊牌|保养卡|标签")
_ACCESSORY = re.compile(r"包装|配件|附件|保护|收纳|专用|[套盖架座垫托盒袋罩壳]$")


def related_refs(rule: Requirement, rows: list[list]) -> list[int]:
    """仅提供本件商品上能直接说明关联的证据行号，不能引用描述里的偶然提及。"""
    return [i for i, (owner, key, value) in enumerate(rows, 1)
            if not owner and key in ("category", "name") and rule.span.casefold() in value.casefold()
            and not _INCIDENTAL.search(value) and not exact("category", rule.span, value)]


def _related_proof(check: Check, group: SearchGroup, rows: list[list]) -> str | None:
    """模型判断关系，后端要求商品自身的名称或品类能定位到原词。"""
    rule = group.must[0]
    if (check.failed is not None or check.ref is not None or check.missing
            or check.equivalent not in ([], [rule.id])
            or len(check.support) != 1 or len(check.support[0]) != 2):
        return None
    condition, ref = check.support[0]
    if condition != rule.id or ref not in related_refs(rule, rows):
        return None
    _, key, value = rows[ref - 1]
    if check.decision == "related" and check.relation:
        return f"{_RELATIONS[check.relation]} · {LABELS[key]}「{value}」"
    # 模型认可该品类但未确认等价。只接受以主体为词根的复合品类，降为相关，不能带出套装。
    if (check.decision == "pass" and not check.relation and key == "category"
            and any(label.startswith(rule.span.casefold()) for label in category_terms(value))):
        return f"相关品类「{value}」"
    return None


def _category_identity(term: str, value: str, facts: dict[str, str], equivalent: bool) -> bool:
    if exact("category", term, value):
        return True
    # 对每个品类分别核对角色。不能因标签顺序、其他别名或共有前缀否决整行。
    subject = term.casefold()
    terms = category_terms(value)
    if facts.get("kind") == "套装" and subject + "套装" in terms:
        return True
    # 项目中的品类会省略修饰语与商品名的重字。只在独立名称也证实完整主体时合并。
    name = facts.get("name", "").casefold()
    if len(name) >= 2 and subject.endswith(name) and len(subject) >= len(name) + 2:
        prefix = subject[:-len(name)]
        if prefix[-1] == name[0] and prefix + name[1:] in terms:
            return True
    if not equivalent:
        return False
    if subject.endswith("子") and len(subject) > 1:
        stem = subject[:-1]
        # 不能让「杯子」匹配「水杯包装盒」，也不能仅凭词根在词中就否决「篮子」与「竹编篮筐」。
        if any(stem in t and (_INCIDENTAL.search(t) or _ACCESSORY.search(t.partition(stem)[2])) for t in terms):
            return False
    for label in terms:
        before, sep, after = label.partition(subject)
        # 主体后面还有另一个品名时只能按关联证据核验，不可冒充单品带出上级。
        if sep and (after or _INCIDENTAL.search(before) or re.search(r"适配|适用|用于|搭配|附带", before)):
            return False
    return True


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
    if (check.decision != "pass" or check.relation or check.group != group.id or any(len(pair) != 2 for pair in check.support)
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
        if rule.field == "category" and not excluded and not _category_identity(
                rule.span, value, facts, rule.id in check.equivalent):
            return None
        if rule.field == "kind" and not excluded and rule.span != value:
            return None
        prefix = f"成员{owner} " if owner else ""
        reasons.append(f"{prefix}{LABELS[key]}「{value}」")
    # 聚合品类与聚合属性无法证明是同一件商品。成员查询必须提供成员证据。
    product_rules = [r for r in group.must if r.target == "product" and r.field != "kind"]
    subject = next((r.span for r in product_rules if r.field == "category"), "")
    root = {k: v for source, k, v in rows if not source}
    if (root["kind"] == "套装" and subject and len(product_rules) > 1 and len(bindings) == 1
            and not subject.endswith("套装") and not any(r.field == "kind" for r in group.must)
            and (len(split_terms(root.get("category", ""))) > 1
                 or any(label.endswith("套装") for label in category_terms(root.get("category", ""))))):
        return None
    return " · ".join(dict.fromkeys(reasons))


def _missing_category(check: Check, group: SearchGroup, rows: list[list]) -> CategoryQuestion | None:
    """仅当补齐一个品类声明就能通过原有整组核验时，才允许进一步判别。"""
    if check.decision != "pass" or any(len(pair) != 2 for pair in check.support):
        return None
    subjects = [r for r in group.must if r.field == "category" and r.id not in check.equivalent]
    if len(subjects) != 1:
        return None
    rule = subjects[0]
    ref = dict(check.support).get(rule.id, 0)
    if not 1 <= ref <= len(rows):
        return None
    owner, key, value = rows[ref - 1]
    if key != "category" or _INCIDENTAL.search(value) or re.search(r"适配|适用|用于|搭配|附带", value):
        return None
    proposed = check.model_copy(update={"equivalent": [*check.equivalent, rule.id]})
    reason = proof(proposed, group, rows)
    name = next((v for source, k, v in rows if source == owner and k == "name"), "")
    return CategoryQuestion(rule.span, value, name, group.id, reason) if reason else None


def evaluate(raw: str, payload: list[dict], groups: list[SearchGroup], compact: bool,
             batch: list[int] | None = None, allow_related: int | None = None,
             category_hints: tuple[str, ...] = ()) -> Review:
    verdict = Verdict.model_validate_json(raw)
    result = Review()
    ids = batch if batch is not None else list(range(1, len(payload) + 1))
    if verdict.intent_issue:
        result.status, result.intent_issue = "uncertain", True
        result.outcomes = dict.fromkeys(ids, "unreviewed")
        return result
    checks = {c.index: c for c in verdict.checks}
    if (len(checks) != len(verdict.checks) or len(set(verdict.order)) != len(verdict.order)
            or any(i > len(payload) for i in checks)
            or set(verdict.order) != {i for i, c in checks.items() if c.decision in ("pass", "related")}):
        raise ValueError("候选序号或通过名单无效")
    by_id = {group.id: group for group in groups}
    if len(groups) != 1 or sum(r.field == "category" for r in groups[0].rules) != 1:
        category_hints = ()
    result.outcomes = {pid: checks[i].decision if i in checks else "not_selected" if compact else "unreviewed"
                       for i, pid in enumerate(ids, 1)}
    for index in verdict.order:
        pid = ids[index-1]
        check = checks[index]
        group = by_id.get(check.group)
        rows = list(payload[index-1]["evidence"].values())
        reason = None
        if group and check.decision == "pass":
            reason = proof(check, group, rows)
        if not reason and group and group.id == allow_related and related_group(groups, "") == group.id:
            reason = _related_proof(check, group, rows)
            if reason:
                result.outcomes[pid] = "related"
        if not reason and group and (question := _missing_category(check, group, rows)):
            # 首轮扩展不传给核验模型。只有它独立判为 pass、逐项引用正确且
            # 原品类完整命中唯一主体的扩展词，或该行有相互印证的口语词尾，才补认。
            if (any(len(term) >= 2 and exact("category", term, question.category) for term in category_hints)
                    or spoken_category(question.subject, question.category, question.name)):
                reason = question.reason
            else:
                result.questions[pid] = question
        if reason:
            result.reasons[pid] = reason
            result.groups[pid] = group.id
        else:
            result.disputed.append(pid)
            result.outcomes[pid] = "unreviewed"
    if result.counts["unreviewed"]:
        result.status = "partial"
    elif result.counts["unknown"] and not result.reasons:
        result.status = "uncertain"
    return result


def direct_check(index: int, rows: list[list], groups: list[SearchGroup],
                 synonyms: dict[str, list[str]] | None = None) -> Check:
    """本地只认逐项明确的原词。仅开发假模型可注入固定的模拟同义词。"""
    owners = {owner for owner, _, _ in rows if owner}
    for group in groups:
        targets = {r.target for r in group.rules if r.target != "product"}
        if len(targets) > 1:
            # 多成员组合需要模型完成独立绑定。
            continue
        for member in sorted(owners) if targets else [0]:
            support = []
            for rule in group.must + group.exclude + group.prefer:
                owner = member if rule.target != "product" else 0
                facts = {k: v for source, k, v in rows if source == owner}
                terms = [rule.span, *(synonyms or {}).get(rule.span, [])]
                key = rule.field
                ref = next((i for i, (source, k, v) in enumerate(rows, 1)
                            if source == owner and (k == key or (key == "text" and k in IDENTITY))
                            and any(_category_identity(term, v, facts, False) if k == key == "category"
                                    else exact(k, term, v) for term in terms)), None)
                if rule in group.exclude:
                    if ref or key not in ("kind", "color", "size", "category", "material") or key not in facts:
                        break
                    if key in ("color", "size") and not conflict(rule, facts, False):
                        break
                    ref = next(i for i, (source, k, _) in enumerate(rows, 1) if source == owner and k == key)
                if ref:
                    support.append([rule.id, ref])
                elif rule not in group.prefer:
                    break
            else:
                check = Check(index=index, group=group.id, decision="pass", support=support)
                if proof(check, group, rows):
                    return check
    return Check(index=index, decision="unknown")
