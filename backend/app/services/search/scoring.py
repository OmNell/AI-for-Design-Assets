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
# 使用已有字段中的完整词值。分隔英文短语会把 towel rack 错当成 towel。
_FIELD_SEPARATOR = re.compile(r"[、，,；;/\n]+|(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")
_CATEGORY_MODIFIERS = re.compile(r"(?:运动|户外|旅行|便携|家用|家居|商务|酒店|儿童|纯棉|全棉|不锈钢|陶瓷|玻璃)+")


def _confirmed_match(key: str, terms: list[str], value: str) -> bool:
    values = {_normalized(part) for part in _FIELD_SEPARATOR.split(value) if part.strip()}
    for term in map(_normalized, terms):
        if term in values:
            return True
        if key == "color":
            hue = term.removesuffix("色")
            accepted = {hue, *_COLOR_SHADES.get(hue, ())}
            if any(shade.removesuffix("色") in accepted for shade in values):
                return True
        if key == "category":
            # 可识别限定名词的常用前缀；“毛巾架”或“礼盒附赠毛巾”都不构成毛巾品类。
            if any(item.endswith(term) and _CATEGORY_MODIFIERS.fullmatch(item.removesuffix(term)) for item in values):
                return True
    return False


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
