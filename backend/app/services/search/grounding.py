"""只接受本件可见商品的资料。区分主体、附属角色、明确冲突、缺失与语义线索。"""
from __future__ import annotations

from dataclasses import dataclass
import re

from app.tag_values import concrete_value
from .evidence import _category_identity, _quantity, exact
from .intent import CALENDAR, MATERIALS, PAPER_SIZE, QUANTITY
from .policy import EVIDENCE, calibrate
from .profile import Demand, LABELS
from .scoring import Candidate, KNOWN_COLORS, _FIELD_SEPARATOR, category_terms, color_values

# 按角色和语法划分，不维护具体商品名表。只有品类或名称的直接关系可以形成关联设计。
_AUX = re.compile(r"说明(?:书|卡|单)|辅助物料|吊牌|标牌|标签|插卡|保养卡|宣传页|合格证|辅料|保修卡")
_INCIDENTAL = re.compile(r"不含|不带|不包括|仅供|除外|附赠|赠品|背景|图案|造型|印花|适配|适用|用于|示意|搭配|赠送")
_NEGATIVE = re.compile(r"非|不含|不带|不适用|不支持|不包括|除外|禁止|无此|仅供")
_PACKAGE = re.compile(r"包装|礼盒|外盒|彩盒|外箱|纸盒|内衬|内托|盒套|封套|天地盖|外袋")
_ACCESSORY = re.compile(r"配件|附件|挂件|适配器|防护|保护|收纳|专用|[套盖架座垫托盒袋罩壳杆]$")
_SET = re.compile(r"(?:套装|套组|组合装)$")
_UNKNOWN = {"", "无", "未知", "不详", "无法识别", "不确定", "不适用", "未标注", "暂无", "未提供", "无需填写", "-", "null", "n/a"}


def _words(text: str) -> set[str]:
    return {s.strip().casefold() for s in _FIELD_SEPARATOR.split(text) if s.strip()}


def _clean(value: str) -> str:
    value = concrete_value(value).strip()
    return "" if value.casefold() in _UNKNOWN else value


@dataclass(frozen=True, slots=True)
class Finding:
    points: float = 0.
    evidence: str = "资料不足"
    status: str = "missing"

    @property
    def confirmed(self) -> bool:
        return self.status in {"direct", "confirmed"}


def _found(level: str, key: str, value: str) -> Finding:
    status = level if level in {"direct", "confirmed"} else "partial"
    if level in {"packaging", "component", "accessory"}:
        status = "related"
    if level == "expansion":
        status = "semantic"
    prefix = {"packaging": "专用包装 · ", "component": "相关部件 · ", "accessory": "配套设计 · ",
              "expansion": "扩展词关联 · "}.get(level, "")
    return Finding(EVIDENCE[level], f"{prefix}{LABELS[key]}「{value[:120]}」", status)


def _mismatch(key: str, value: str) -> Finding:
    return Finding(0., f"{LABELS[key]}「{value[:120]}」不符", "conflict")


def _semantic(key: str, similarities: dict[str, float], *, combined: bool = False) -> Finding:
    fields = (key, "core", "combined") if combined else (key,)
    points, source = max((calibrate(k, similarities.get(k, 0.)), k) for k in fields)
    if not points:
        return Finding()
    label = {"combined": "综合", "core": "核心语义"}.get(source, LABELS.get(source, source))
    return Finding(points, f"{label}向量关联，未确认", "semantic")


def _role(text: str) -> str:
    if _AUX.search(text):
        return "auxiliary"
    if _INCIDENTAL.search(text):
        return "incidental"
    if _PACKAGE.search(text):
        return "packaging"
    if _ACCESSORY.search(text):
        return "accessory"
    return ""


def _quantity_key(term: str) -> tuple | None:
    q = _quantity(term)
    if q:
        return q
    if match := re.fullmatch(r"(\d+)\s*([件只个支条])", term):
        return match[2], int(match[1])
    if PAPER_SIZE.fullmatch(term):
        return "paper", term.casefold()
    return None


def _size(term: str, value: str) -> Finding | None:
    key = _quantity_key(term)
    if not key:
        return None
    if key[0] == "paper":
        parts = PAPER_SIZE.findall(value)
    else:
        parts = QUANTITY.findall(value)
    keys = {_quantity_key(item) for item in parts}
    if key in keys and not re.search(r"[±~～至<>≤≥]|以上|以下|(?:\d|\w)-\d", value):
        return _found("confirmed", "size", value)
    plain = re.sub(r"^(?:容量|尺寸|数量|净重|重量|长度|宽度|高度)\s*[:：为]?\s*", "", value)
    if key not in keys and len(parts) == 1 and plain.strip() == parts[0] and any(
        other and key[0] == other[0] for other in keys
    ):
        return _mismatch("size", value)
    return None


def _material(term: str, value: str) -> Finding | None:
    labels = _words(value)
    if term in MATERIALS and labels and labels <= MATERIALS.keys():
        families = {MATERIALS[label] for label in labels}
        if MATERIALS[term] not in families:
            return _mismatch("material", value)
        if (term in families or any(term in aliases and aliases & labels
                                    for aliases in ({"纯棉", "全棉"}, {"塑胶", "塑料"}))):
            return _found("confirmed", "material", value)
        if term == "瓷器" and "陶瓷" in labels:
            return _found("contains", "material", value)
    return None


def _theme(term: str, value: str) -> str | None:
    """词组覆盖以标签边界为依据。只允许完整的两个互补片段，不能滑动拆成任意双字。"""
    labels = _words(value)
    if any(term in word and not _NEGATIVE.search(word) for word in labels):
        return "contains"
    if len(term) < 4:
        return None
    edges = {word for word in labels if len(word) >= 2 and not _NEGATIVE.search(word)}
    partial = False
    for i in range(2, len(term) - 1):
        start, end = term[:i], term[i:]
        left = {word for word in edges if word.startswith(start) or word.endswith(start)}
        right = {word for word in edges if word.startswith(end) or word.endswith(end)}
        if left and right and len(left | right) > 1:
            return "compounds"
        if left or right:
            partial = True
    return "theme" if partial else None


@dataclass(slots=True)
class Facts:
    values: dict[str, str]
    similarities: dict[str, float]
    role: str

    @classmethod
    def of(cls, candidate: Candidate, kind: str, similarities: dict[str, float]) -> Facts:
        values = {k: _clean(v) for k, v in candidate.tags.items() if v}
        values.update(display_name=_clean(candidate.name or ""), free_text=_clean(candidate.description or ""),
                      kind="套装" if kind == "set" else "单品")
        identity = values.get("category") or values.get("material_name") or values["display_name"]
        return cls(values, similarities, _role(identity) or _role(values["display_name"]))

    def subject(self, d: Demand, allow_related: bool) -> Finding:
        term = d.term.casefold()
        value = self.values.get("category", "")
        name = self.values["display_name"]
        labels = _words(value)
        terms = category_terms(value)
        requested_role = _role(term)
        is_set = self.values["kind"] == "套装"
        # 套装可用自身明确品类匹配，不能仅因名称中提到一件商品把整套当作它。
        if is_set and (term in labels or term + "套装" in terms):
            return _found("direct" if term in labels else "confirmed", "category", value)
        if term == "包装" and self.role == "packaging":
            return _found("confirmed", "category" if value else "display_name", value or name)
        ambiguous = self.role and not requested_role
        if not ambiguous:
            if term in labels:
                return _found("direct", "category", value)
            facts = {"kind": self.values["kind"], "name": name}
            if _category_identity(term, value, facts, False):
                return _found("confirmed", "category", value)
            for key in ("display_name", "material_name"):
                identity = self.values.get(key, "")
                if term in _words(identity) and (not value or any(label in term for label in labels)):
                    return _found("direct", key, identity)
            # 口语后缀单独出现只能作为弱线索。两个独立完整品类词及名称彼此印证时才接受等价。
            if term.endswith("子") and len(term) > 1:
                stem = term[:-1]
                support = {word for word in labels if word.endswith(stem) and not _role(word)}
                named = any(name.casefold().endswith(word) for word in support)
                distinct = {word for word in support if not any(word != s and word.endswith(s) for s in support)}
                if named and len(distinct) > 1:
                    return _found("confirmed", "category", value)
                if named or len(distinct) > 1:
                    return _found("subtype", "category", value)
                if support:
                    return _found("prefix", "category", value)
            if (len(term) >= 2 or name.casefold().endswith(term)) and any(
                word.endswith(term) and not _INCIDENTAL.search(word) for word in labels
            ):
                return _found("subtype", "category", value)
            if not value and name.casefold().endswith(term):
                return _found("contains", "display_name", name)
            if not value and exact("category", term, self.values.get("structure", "")):
                return _found("prefix", "structure", self.values["structure"])
            # 模型建议的别名要有独立词根支持，不能仅凭建议把两个全无关联的品类认成同物。
            if any(word.casefold() in terms and term not in word and set(word.casefold()) & set(term)
                   for word in d.alternatives):
                return _found("expansion", "category", value)
        if allow_related and not requested_role and self.role not in ("incidental", "auxiliary"):
            for key, text in (("category", value), ("display_name", name)):
                if any(term in word and not word.endswith(term) and not _INCIDENTAL.search(word)
                       for word in category_terms(text)):
                    return _found(self.role or "component", key, text)
        if value:
            # 不允许把高向量或同色当作品类正确。只有扩展词本身也不能据此给满分。
            return _mismatch("category", value)
        return Finding()

    def check(self, d: Demand, allow_related: bool = False) -> Finding:
        primary = self._primary(d, allow_related)
        if primary.confirmed or primary.status in {"conflict", "related"} or d.required or d.manual or d.role == "context":
            return primary
        # 商品名与说明只能为原词补充旁证。与本字段合并取最佳依据，不能重复加分或覆盖冲突。
        if d.field not in {"usage_scene", "style", "festival", "audience", "material", "color", "craft", "structure"}:
            return primary
        if len(d.term) < 2 or self.role in {"auxiliary", "incidental"}:
            return primary
        for key, level in (("display_name", "contains"), ("free_text", "prefix")):
            text = self.values[key]
            if d.term.casefold() not in text.casefold() or _NEGATIVE.search(text) or _INCIDENTAL.search(text):
                continue
            if d.field in {"color", "material"} and _PACKAGE.search(text):
                continue
            return max(primary, _found(level, key, text), key=lambda hit: hit.points)
        return primary

    def _primary(self, d: Demand, allow_related: bool) -> Finding:
        if d.field == "category" and d.role != "context":
            return self.subject(d, allow_related)
        key, term = d.dimension, d.term.casefold()
        value = self.values.get(key, "")
        raw = value.casefold()
        if key == "kind":
            return _found("direct", key, value) if term == value else _mismatch(key, value)
        if not value:
            # 旧索引可能只有综合向量。只在一个维度使用，不用一条综合向量填满整张权重表。
            return _semantic(key, self.similarities, combined=True) if key == "free_text" else Finding()
        if term in _words(value):
            return _found("direct", key, value)
        if key == "color":
            if exact(key, term, value):
                return _found("confirmed", key, value)
            colors = color_values(value)
            if term.removesuffix("色") in KNOWN_COLORS and colors and colors <= KNOWN_COLORS:
                return _mismatch(key, value)
            return Finding()
        if key == "size":
            if not _quantity_key(term) and term in raw and not _NEGATIVE.search(raw):
                return _found("contains", key, value)
            return _size(term, value) or Finding()
        if key == "material" and (material := _material(term, value)):
            return material
        if key == "festival":
            labels = _words(value)
            for names in CALENDAR:
                if term in names and labels & names:
                    return _found("confirmed", key, value)
                if ("元旦" in names or "春节" in names) and (
                    (term == "新年" and labels & names) or (term in names and "新年" in labels)
                ):
                    return _found("contains", key, value)
        if key in {"display_name", "free_text"}:
            # 自由描述中的否定或偶然提及不能作为属性、主体的直接证据。
            if term in raw and not _NEGATIVE.search(raw):
                return _found("contains" if d.field in {"text", "appearance", "background", "compatibility", "packaging"}
                              else "direct", key, value)
        elif not _NEGATIVE.search(raw) and term in raw:
            if key == "audience" and any(word.endswith(term) for word in _words(value)):
                return _found("confirmed", key, value)
            if key == "material" and any(word.endswith(term) for word in _words(value)):
                return _found("confirmed", key, value)
            return _found("contains", key, value)
        clue = Finding()
        if key in {"usage_scene", "festival", "audience", "style"} or d.role == "context":
            if level := _theme(term, value):
                clue = _found(level, key, value)
        if not clue.points and any(word.casefold() in _words(value) for word in d.alternatives):
            clue = _found("expansion", key, value)
        semantic = _semantic(key, self.similarities, combined=key == "free_text")
        return max(clue, semantic, key=lambda hit: hit.points)
