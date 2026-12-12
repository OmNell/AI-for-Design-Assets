"""标签中的独立未知词不作为已确认属性，原始 AI 响应另行保留。"""
import re

UNKNOWN = frozenset(("无法判断", "无法确定"))
SEPARATOR = re.compile(r"[、，,；;/\s]+")


def split_terms(value: str) -> list[str]:
    return list(dict.fromkeys(term for term in SEPARATOR.split(value.strip()) if term and term not in UNKNOWN))


def concrete_value(value: str) -> str:
    if not any(word in value for word in UNKNOWN):
        return value
    parts = SEPARATOR.split(value.strip())
    if UNKNOWN.isdisjoint(parts):
        return value
    # 只移除独立未知词，保留正常的多词属性及文字中的原有空格。
    chunks = re.split(r"[、，,；;/]+", value)
    cleaned = [" ".join(word for word in chunk.split() if word not in UNKNOWN) for chunk in chunks]
    return "、".join(filter(None, cleaned))


def catalog_tag(tag: dict) -> dict:
    """兼容升级前已冻结的混合标签，原始建议与审核快照保持原样。"""
    text = concrete_value(tag["value"])
    if tag["confirmation_status"] == "confirmed_value" and text != tag["value"] and text:
        return {**tag, "value": text, "terms": split_terms(text)}
    return tag
