"""按对象绑定查询条件。扁平字段只提供召回线索和旧客户端摘要。"""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.search import Conditions, Requirement, SearchGroup, Term
from app.services.ai.field_catalog import FIXED_FIELDS
from .intent import _ATTRIBUTE, _ONLY, _REQUEST, _literal_request, interpret, topical_terms
from .scoring import fallback


class Advice(BaseModel):
    """模型建议仅影响召回与意图模板，不可用作商品事实或数值权重。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    original: str = Field(min_length=1, max_length=250)
    core: str = Field(min_length=1, max_length=250)
    intent: Literal["scene", "audience", "festival", "style", "attribute", "product",
                    "inspiration", "combination", "set", "multiple", "craft", "exclusion"]
    field_priority: list[str] = Field(default_factory=list, max_length=13)

    @field_validator("field_priority")
    @classmethod
    def known_fields(cls, fields: list[str]) -> list[str]:
        if len(set(fields)) != len(fields) or set(fields) - FIXED_FIELDS.keys() - {"display_name", "free_text"}:
            raise ValueError("建议检索字段重复或不存在")
        return fields


class Plan(Conditions):
    advice: Advice | None = None
    groups: list[SearchGroup] = Field(default_factory=list, max_length=8)
    unresolved_spans: list[Term] = Field(default_factory=list, max_length=8)

    @model_validator(mode="before")
    @classmethod
    def ignore_repeated_query_dimensions(cls, data: object) -> object:
        """有些模型会把适配对象等查询维度重复填进召回字段。仅去掉分组已完整表达的副本。"""
        if not isinstance(data, dict) or not isinstance(fields := data.get("fields"), dict):
            return data
        extra = fields.keys() - FIXED_FIELDS.keys()
        groups = data.get("groups")
        if not extra or not isinstance(groups, list) or not 1 <= len(groups) <= 8:
            return data
        rules = [r for raw in groups for r in SearchGroup.model_validate(raw).rules]
        repeated = {key for key in extra if isinstance(fields[key], list) and 1 <= len(fields[key]) <= 6
                    and all(any(r.field == key and r.span == term for r in rules) for term in fields[key])}
        return {**data, "fields": {key: values for key, values in fields.items() if key not in repeated}}

    def summary(self) -> Conditions:
        return Conditions.model_validate(self.model_dump(exclude={"groups", "unresolved_spans", "advice"}))

    def same_requirements(self, other: Plan) -> bool:
        """条件编号可重排。比较各组的原词、语义角色和约束强度。"""
        def signatures(plan: Plan):
            return [sorted((role, r.target, r.field, r.span)
                           for role in ("must", "prefer", "exclude") for r in getattr(g, role))
                    for g in plan.groups]

        return signatures(self) == signatures(other)

    def edited(self, removed: list[str]) -> Plan:
        if not removed:
            return self
        groups = []
        for group in self.groups:
            def keep(rule: Requirement) -> bool:
                return (f"rule:{group.id}:{rule.id}" not in removed
                        and rule.field not in removed
                        and f"keyword:{rule.span}" not in removed
                        and not (rule in group.exclude and f"exclude:{rule.span}" in removed))

            remaining = {key: [r for r in getattr(group, key) if keep(r)] for key in ("must", "prefer", "exclude")}
            if remaining["must"] or remaining["prefer"]:
                groups.append(SearchGroup(id=group.id, **remaining))
        # 不复用原解释的同义词和关键词，以免重新带入用户删除的对象或属性。
        return summarize(groups, Conditions())

    def effective_query(self) -> str:
        def describe(group: SearchGroup) -> str:
            terms = []
            for prefix, rules in (("", group.must), ("优先", group.prefer), ("排除", group.exclude)):
                for rule in rules:
                    target = "成员" + rule.target[6:] if rule.target != "product" else ""
                    terms.append(target + prefix + rule.span)
            return " ".join(terms)
        return " 或 ".join(map(describe, self.groups))


def summarize(groups: list[SearchGroup], recall: Conditions) -> Plan:
    fields = {key: values.copy() for key, values in recall.fields.items()}
    required, keywords, excluded = [], list(recall.keywords), []
    for group in groups:
        for rule in group.must + group.prefer:
            if len(rule.span) > 50:
                continue
            if rule.field in FIXED_FIELDS:
                values = fields.setdefault(rule.field, [])
                if rule.span not in values:
                    values.insert(0, rule.span)
                if rule in group.must and rule.field not in required:
                    required.append(rule.field)
            elif rule.span not in keywords:
                keywords.append(rule.span)
        excluded.extend(r.span for r in group.exclude if len(r.span) <= 50)
    return Plan(groups=groups, fields={k: v[:6] for k, v in fields.items()}, required_fields=required,
                keywords=keywords[:12], exclude=list(dict.fromkeys(excluded))[:8])


def _field(term: str) -> str:
    if term in ("单品", "套装"):
        return "kind"
    match = _ATTRIBUTE.fullmatch(term)
    return match.lastgroup if match else "text"


_RELATED = re.compile(r"的?相关的?(?:设计|产品|商品|方案|案例)$")


def _subject(phrase: str, categories: set[str]) -> tuple[str, str] | None:
    """只拆明确的范围表达。「某某套装」可直接是品类，不据此推断存在成员。"""
    positive = re.split(r"不需要|不要|不含|排除", phrase, maxsplit=1)[0].strip(" ，,。.!！?？")
    head = _REQUEST.sub("", positive).strip()
    if match := re.fullmatch(r"(?:包含|内含|含)有?\s*(.+?)\s*的?套装", head):
        return match[1], "套装"
    if match := _RELATED.search(head):
        return head[:match.start()].strip(), ""
    if head.casefold() not in categories:
        if match := re.fullmatch(rf"(.+?)[，,\s]+(?:{_ONLY})套装", head):
            return match[1], "套装"
        if match := re.fullmatch(rf"(.+?)(?:的|[，,\s]*(?:{_ONLY})?)单品", head):
            return match[1], "单品"
        if re.search(_ONLY, positive) and (match := re.fullmatch(r"单品[，,\s]*(.+)", head)):
            return match[1], "单品"
    return None


def _members(head: str, index: int) -> SearchGroup | None:
    """并列主体只代表不同成员，不能把两条颜色或品类合并成字段值列表。"""
    parts = re.split(r"以及|加上|与|和|、|及|\+", head)
    if not 2 <= len(parts) <= 8:
        return None
    must = [Requirement(id=1, field="kind", span="套装")]
    prefer = []
    for position, part in enumerate(parts, 1):
        fields, required = _literal_request(part.strip(), explicit_subject=True)
        if "category" not in required:
            return None
        for key, terms in fields.items():
            rule = Requirement(id=len(must) + len(prefer) + 1, target=f"member{position}", field=key, span=terms[0])
            (must if key in required else prefer).append(rule)
    return SearchGroup(id=index, must=must, prefer=prefer)


def _literal_group(phrase: str, index: int, categories: set[str]) -> SearchGroup | None:
    """只在能够还原整段条件时用于离线放行，不从分词或模型扩展推断主体。"""
    phrase = phrase.strip(" ，,。.!！?？")
    if match := re.fullmatch(r"((?:不要|不需要|不含|排除)[^，,；;]+)[，,；;](.+)", phrase):
        phrase = match[2].strip() + "，" + match[1]
    scope = _subject(phrase, categories)
    head, kind = scope or (_REQUEST.sub("", phrase).strip(" ，,。.!！?？"), "")
    if scope and not kind:
        head = re.sub(r"^(?:关于|有关)", "", head)
    negative = fallback(phrase).exclude
    if kind == "套装" and negative:
        # 排除项可能约束套装本身，也可能约束其中一个成员，交由模型确定归属。
        return None
    if re.search(r"不需要|不要|不含|排除", phrase) and not negative:
        return None
    if negative and (any(len(t) >= 50 for t in negative) or re.search(
        r"(?:不要|排除|不含|不需要)[^，,；;\s]+[，,；;\s]+(?!不要|排除|不含|不需要)\S", phrase
    )):
        return None
    if kind == "套装" and re.search(r"与|和|及|加上|、|\+", head):
        return _members(head, index)
    if scope and re.search(r"与|及|且|加上", head):
        return None
    known = head.casefold() in categories
    topic = topical_terms(head) if not kind and not known and not negative else {}
    if topic:
        fields, required = topic, list(topic)
    else:
        fields, required = _literal_request(head if scope else phrase, explicit_subject=bool(scope))
    color_prefix = (head[1:].casefold() in categories
                    and re.fullmatch("[红橙黄绿青蓝紫黑白灰棕粉].+", head) is not None)
    if not fields or (fields == {"category": [head]} and not known and color_prefix):
        # 单字色名有歧义。仅在去掉色名前缀后恰为库内已确认品类时拆分。
        if known:
            fields = {"category": [head]}
        elif color_prefix:
            fields = {"color": [head[:1]], "category": [head[1:]]}
        elif _field(head) != "text":
            fields = {_field(head): [head]}
        else:
            return None
        required = list(fields)
    if "category" in fields and fields["category"][0] in ("单品", "套装"):
        if kind:
            return None
        fields["kind"] = fields.pop("category")
        required = ["kind" if key == "category" else key for key in required]
    group: dict[str, list] = {"must": [], "prefer": [], "exclude": []}
    if kind:
        group["must"].append(Requirement(id=1, field="kind", span=kind))
    target = "member1" if kind == "套装" else "product"
    start = len(group["must"]) + 1
    for i, (key, values) in enumerate(fields.items(), start):
        rule = Requirement(id=i, target=target, field=key, span=values[0])
        group["must" if key in required else "prefer"].append(rule)
    for i, term in enumerate(negative, len(fields) + start):
        group["exclude"].append(Requirement(id=i, field=_field(term), span=term))
    return SearchGroup(id=index, **group)


def literal_groups(query: str, categories: set[str]) -> list[SearchGroup]:
    parts = re.split(r"(?:或者|或)", query)
    if len(parts) > 8:
        return []
    if len(parts) > 1 and all(_ATTRIBUTE.fullmatch(part.strip()) for part in parts[:-1]):
        fields, _ = _literal_request(parts[-1])
        if "category" in fields and len(fields) == 2:
            shared = next(key for key in fields if key != "category")
            if all(_field(part.strip()) == shared for part in parts[:-1]):
                parts = [part.strip() + "的" + fields["category"][0] for part in parts[:-1]] + [parts[-1]]
    groups = []
    for index, part in enumerate(parts, 1):
        group = _literal_group(part.strip(), index, categories)
        if group is None:
            return []
        groups.append(group)
    # 「红色或蓝色背包」共享一个主体，不能把第一组当成任意红色商品。
    identities = [any(r.field == "category" for r in g.must) for g in groups]
    return [] if any(identities) and not all(identities) else groups


def _uncovered(query: str, groups: list[SearchGroup]) -> str:
    rest = query
    for text in sorted({r.span for group in groups for r in group.rules}, key=len, reverse=True):
        rest = rest.replace(text, " ")
    rest = _RELATED.sub("", rest.strip(" ，,。.!！?？"))
    if any(rule.target != "product" for group in groups for rule in group.rules):
        rest = re.sub(r"包含|内含", "含", rest)
    if any(rule.field == "compatibility" for group in groups for rule in group.rules):
        rest = re.sub(r"给\s*用的?|适配|专用", "", rest)
    rest = _REQUEST.sub("", rest.strip())
    return re.sub(r"不要|不需要|不含|排除掉?|最好是?|优先|偏好|必须是?|明确要求|希望|只要|"
                  r"寻找|想找|帮我|找一[个件款只套种]|找|有没?有|或者|以及|适合|用于|"
                  r"礼品|商品|产品|设计|参考|灵感|方案|[是为的要也都吗和与或含带有给搭配送及、，,。.!！?？；;\s]", "", rest)


def _from_fields(query: str, recall: Conditions) -> list[SearchGroup]:
    """兼容老格式。未解释的语句保持完整，只能交给末轮判断。"""
    rules = []
    for key, values in recall.fields.items():
        term = next((value for value in values if value in query), None)
        if term:
            rules.append(Requirement(id=len(rules) + 1, span=term, field=key))
    exclude = [Requirement(id=len(rules) + i, span=term, field=_field(term))
               for i, term in enumerate(recall.exclude, 1) if term in query]
    if not rules or _uncovered(query, [SearchGroup(id=1, must=rules, exclude=exclude)]):
        rules = [Requirement(id=1, field="text", span=query)]
        if exclude:
            exclude = [rule.model_copy(update={"id": i}) for i, rule in enumerate(exclude, 2)]
    return [SearchGroup(id=1, must=rules, exclude=exclude)]


def _preserve_head(query: str, groups: list[SearchGroup], categories: set[str]) -> list[SearchGroup]:
    """首句已明确商品时，附加的场景或偏好不能把它变成可选条件。"""
    if len(groups) != 1 or "或" in query or any(r.target != "product" for r in groups[0].rules):
        return groups
    first, *rest = re.split("[，,。；;]", query)
    if not rest:
        return groups
    literal = _literal_group(first, 1, categories)
    if not literal or not any(r.field == "category" for r in literal.must):
        return groups
    group = groups[0]
    must, prefer = list(group.must), list(group.prefer)
    for wanted in literal.must:
        existing = next((r for r in must + prefer if r.span == wanted.span), None)
        if existing and ((existing in prefer and existing.field == wanted.field) or existing.field == "material_name"):
            if existing in prefer:
                prefer.remove(existing)
            else:
                must.remove(existing)
            must.append(existing.model_copy(update={"field": wanted.field}))
    return [SearchGroup(id=group.id, must=must, prefer=prefer, exclude=group.exclude)]


def _split_subject(literal: SearchGroup, parsed: SearchGroup) -> bool:
    """可将「小摆件」拆成尺寸和品类，前提是保留对象、类型、属性与排除项。"""
    head = next((r for r in literal.must if r.field == "category"), None)
    if not head or not any(r.target == head.target and r.field == "category"
                           and r.span != head.span and head.span.endswith(r.span) for r in parsed.must):
        return False
    for expected, actual in ((literal.must, parsed.must), (literal.exclude, parsed.exclude)):
        if not all(any(r.target == h.target and r.span == h.span and h.field in (r.field, "text")
                       for r in actual) for h in expected if h != head):
            return False
    return True


def build_plan(query: str, parsed: Plan | None, categories: set[str]) -> tuple[Plan, bool]:
    """分组优先。完整字面规则可修正丢失的主体、跨组配对和偏好。"""
    literal = literal_groups(query, categories)
    groups = parsed.groups if parsed else []
    advice = parsed.advice if parsed else None
    if advice and (advice.original != query or advice.core not in query or not advice.core.strip()):
        raise ValueError("原话或核心语义不是查询原文")
    if groups:
        if (len({g.id for g in groups}) != len(groups)
                or any(r.span not in query for g in groups for r in g.rules)
                or any(not (g.must or g.prefer) for g in groups)):
            raise ValueError("分组或原文引用无效")
        uncovered = _uncovered(query, groups)
        if (parsed.unresolved_spans or uncovered) and not literal:
            raise ValueError("原话中的部分要求未被解释")
        negative = bool(re.search(r"不需要|不要|不含|排除", query))
        if negative and not any(g.exclude for g in groups) and not literal:
            raise ValueError("排除项丢失")
        # 主题词也能用于查相关设计，例如节日和使用场景，不将它们强制转换为商品名。
        if (_RELATED.search(query.strip(" ，,。.!！?？")) and not uncovered and not parsed.unresolved_spans
                and all(r.field in FIXED_FIELDS and r.field not in ("category", "material_name")
                        and r.span.casefold() not in categories for group in groups for r in group.rules)):
            literal = []
        if literal:
            split_head = (len(groups) == len(literal) == 1 and not uncovered and query.casefold() not in categories
                          and _split_subject(literal[0], groups[0]))
            if not split_head:
                # 本地不认识的排除词可由模型指明维度，但仍限定为原词且不可转成偏好。
                for group in literal:
                    for i, rule in enumerate(group.exclude):
                        if rule.field == "text":
                            typed = next((r for g in groups for r in g.exclude
                                          if r.span == rule.span and r.target == "product"), None)
                            if typed:
                                group.exclude[i] = rule.model_copy(update={"field": typed.field})
                groups = literal
        else:
            groups = _preserve_head(query, groups, categories)
        plan = summarize(groups, parsed.summary())
        plan.advice = advice
        return plan, not parsed.unresolved_spans
    if literal and (len(literal) > 1 or _RELATED.search(query)
                    or any(r.field == "kind" for g in literal for r in g.must)):
        # 已拆出商品和范围，避免旧版解析器再次把「商品名+单品」当作完整品类。
        return summarize(literal, Conditions()), False
    recall = interpret(query, parsed.summary() if parsed else None)
    if literal:
        return summarize(literal, recall), False
    # 降级时仍识别口语名词。明确的模型主题解释优先，未知长句不擅自切成品类。
    if not recall.fields and not recall.exclude:
        head = _REQUEST.sub("", query).strip(" ，,。.!！?？")
        fields, required = _literal_request(head, explicit_subject=True)
        if fields and "category" in fields:
            recall = Conditions(fields=fields, required_fields=required)
    return summarize(_from_fields(query, recall), recall), False
