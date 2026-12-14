"""关键词、排除词及确定性排序融合。"""
from __future__ import annotations

from dataclasses import dataclass
import re

from app.schemas.search import Conditions


@dataclass
class Candidate:
    id: int
    name: str
    description: str
    tags: dict[str, str]
    terms: dict[str, list[str]]


def _normalized(text: str) -> str:
    return text.casefold().strip()


def _has(terms: list[str], text: str) -> bool:
    text = _normalized(text)
    return any(_normalized(term) in text for term in terms if term.strip())


# 保留完整颜色词。仅在查询指向一个色系时，允许较具体的色调命中。
_COLOR_SHADES = {
    "蓝": ("浅蓝", "深蓝", "淡蓝", "天蓝", "海蓝", "宝蓝", "靛蓝", "藏蓝", "藏青", "湖蓝", "雾霾蓝", "海军蓝"),
    "红": ("中国红", "大红", "深红", "浅红", "酒红", "朱红", "正红", "枣红"),
    "绿": ("浅绿", "深绿", "墨绿", "草绿", "翠绿", "军绿", "薄荷绿"),
    "黄": ("浅黄", "淡黄", "明黄", "鹅黄", "柠檬黄"),
    "紫": ("浅紫", "深紫", "淡紫", "香芋紫"),
    "橙": ("橘", "橘黄", "亮橙", "深橙"),
    "粉": ("粉红", "浅粉", "淡粉", "樱花粉"),
    "棕": ("深棕", "浅棕", "咖啡", "栗棕"),
    "黑": ("哑光黑", "曜石黑", "炭黑"),
    "灰": ("浅灰", "深灰", "银灰", "炭灰"),
    "白": ("纯白", "米白", "乳白", "象牙白"),
}
_COLOR_FAMILIES = {shade: hue for hue, shades in _COLOR_SHADES.items() for shade in shades}
KNOWN_COLORS = set("红橙黄绿青蓝紫黑白灰棕金银粉咖") | _COLOR_FAMILIES.keys()
_COLOR_ALIAS = re.compile(r"([\u3400-\u9fff]+)\s*\(\s*([\u3400-\u9fff]+)\s*\)")
_COLOR_CONTEXT = re.compile(r"非|不|仅|除外|包装|外盒|背景|图案|印花|配件|点缀")
# 使用已有字段中的完整词值。分隔英文短语会把 towel rack 错当成 towel。
_FIELD_SEPARATOR = re.compile(r"[、，,；;/\n]+|(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")


def _annotated_color(part: str) -> str:
    match = _COLOR_ALIAS.fullmatch(part)
    if not match:
        return part
    base, alias = (word.removesuffix("色") for word in match.groups())
    hue = _COLOR_FAMILIES.get(base, base)
    if base not in KNOWN_COLORS or _COLOR_FAMILIES.get(alias, alias[-1:]) != hue:
        return part
    # 「蓝色（深蓝）」可细化；「浅蓝（深蓝）」的色调矛盾，交给语义核验。
    if alias in _COLOR_FAMILIES and alias != base:
        return alias if base == hue else part
    return base


def color_values(value: str) -> set[str]:
    """只归一明确的同色系别名，保留原始标签供展示和核验取证。"""
    text = _normalized(value).replace("（", "(").replace("）", ")")
    colors = set()
    for part in re.split(r"[、，,；;/\n]+", text):
        part = part.strip()
        if not part:
            continue
        # 括号内的列表不能被拆成独立的主色。含语境的片段保留原文，不能据此排除颜色。
        if part.count("(") != part.count(")"):
            return {text}
        if _COLOR_CONTEXT.search(part):
            colors.add(part)
        elif "(" in part:
            colors.add(_annotated_color(part))
        else:
            colors.update(word.removesuffix("色") for word in _FIELD_SEPARATOR.split(part))
    return colors


_CATEGORY_MODIFIER = re.compile(r"运动|户外|旅行|便携|家用|家居|商务|酒店|儿童|纯棉|全棉|不锈钢|陶瓷|玻璃")


def category_terms(value: str) -> set[str]:
    """解析与核验共用品类词。仅逐层剥离已知修饰语，保留英文短语和商品主体。"""
    terms = set()
    for part in _FIELD_SEPARATOR.split(value):
        item = _normalized(part)
        while item:
            terms.add(item)
            prefix = _CATEGORY_MODIFIER.match(item)
            if not prefix:
                break
            item = item[prefix.end():]
    return terms


def spoken_category(term: str, value: str, name: str) -> bool:
    """口语名词的词尾线索。只认独立品类词，不把拆掉修饰语的同一个词重复计数。"""
    if not re.fullmatch(r"[\u3400-\u9fff]+子", term):
        return False
    head = term[:-1]
    labels = {part.strip() for part in _FIELD_SEPARATOR.split(value)
              if len(part.strip()) >= 2 and part.strip().endswith(head)}
    return len(labels) >= 2 or any(name.strip().endswith(label) for label in labels)


def _confirmed_match(key: str, terms: list[str], value: str) -> bool:
    if key == "color":
        colors = color_values(value)
        for term in terms:
            hue = _normalized(term).removesuffix("色")
            if hue in colors or not colors.isdisjoint(_COLOR_SHADES.get(hue, ())):
                return True
        return False
    if key == "category":
        return not category_terms(value).isdisjoint(map(_normalized, terms))
    values = {_normalized(part) for part in _FIELD_SEPARATOR.split(value) if part.strip()}
    return not values.isdisjoint(map(_normalized, terms))


def lexical(candidate: Candidate, conditions: Conditions) -> tuple[float, list[str], float] | None:
    fields = {key: " ".join([value, *candidate.terms.get(key, [])]) for key, value in candidate.tags.items()}
    corpus = " ".join([candidate.name, candidate.description, *fields.values()])
    if _has(conditions.exclude, corpus):
        return None
    matches = []
    for key, terms in conditions.fields.items():
        if key in conditions.required_fields:
            if not _confirmed_match(key, terms, candidate.tags.get(key, "")):
                return None
            matches.append(key)
        elif _has(terms, fields.get(key, "")) or (
            key == "color" and _confirmed_match(key, terms, candidate.tags.get(key, ""))
        ):
            matches.append(key)
    score = sum(4 if key in ("category", "material_name", "material", "usage_scene") else 3 for key in matches)
    general = [term for term in conditions.keywords if _has([term], corpus)]
    score += sum(3 if _has([term], candidate.name) else 1 for term in general)
    relaxed = sum(1 for key, terms in conditions.fields.items() if key not in matches and _has(terms, corpus))
    return float(score), matches, float(relaxed)


def fallback(query: str) -> Conditions:
    negated = re.findall(r"(?:不需要|不要|不含|排除掉|排除)\s*([^，,。；;\s]+)", query)
    positive = re.split(r"不要|不含|排除|不需要", query, maxsplit=1)[0]
    terms = [word for word in re.split(r"[\s，,。；;、：:/]+", positive) if word]
    # 保留整词。中文长句的相邻双字提供保守的关键词降级。
    expanded = [word[:50] for word in terms[:12]]
    for term in terms:
        if len(term) >= 5 and re.fullmatch(r"[\u3400-\u9fff]+", term):
            expanded.extend(term[index:index + 2] for index in range(0, len(term) - 1))
    return Conditions(keywords=list(dict.fromkeys(expanded))[:12], exclude=[term[:50] for term in negated[:8]])


def fuse(lexical_ids: list[int], vector_ids: list[int], limit: int = 60) -> list[int]:
    # 倒数排名融合消除了字段分与余弦值的尺度差异。
    points: dict[int, float] = {}
    first_rank = {pid: i for i, pid in enumerate(lexical_ids)}
    for lane in (lexical_ids, vector_ids):
        for position, pid in enumerate(lane, 1):
            points[pid] = points.get(pid, 0.0) + 1 / (60 + position)
    return sorted(points, key=lambda pid: (-points[pid], first_rank.get(pid, 1000), pid))[:limit]
