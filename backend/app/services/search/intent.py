"""自然语言检索的明确条件。模型不可用时仍能识别简单的「属性 + 商品」请求。"""
from __future__ import annotations

import re

from app.schemas.search import Conditions
from .scoring import fallback

# 离线规则只识别常见属性的完整表述。品类直接取自原句，不依赖商品目录词表。
_COLOR = r"(?:(?:天|海|湖|宝|藏|深|浅|淡|亮|墨|米|粉|酒)?[红橙黄绿青蓝紫黑白灰棕金银粉咖]色|(?:深|浅|淡|亮|墨|宝)[红橙黄绿青蓝紫黑白灰棕粉]色?|藏青色?|透明无色)"
_MATERIAL = r"不锈钢|铝合金|陶瓷|玻璃|硅胶|亚克力|纯棉|全棉|真皮|实木|黄铜|尼龙|涤纶"
PAPER_SIZE = re.compile(r"[AaBbCc](?:10|[0-9])(?![A-Za-z0-9_-])")
_ATTRIBUTE = re.compile(rf"(?P<color>{_COLOR})|(?P<material>{_MATERIAL})|(?P<size>{PAPER_SIZE.pattern})")
_ONLY = r"只要|只看|仅看|仅限|仅要"
STRICT_SCOPE = re.compile(rf"{_ONLY}|精确")
_REQUEST = re.compile(rf"^(?:请问|请)?(?:帮我|给我)?(?:我)?(?:{_ONLY}|精确(?:查找|搜索|搜)|"
                      r"有没有|想要找|想找|想买|需要|寻找|查找|想要|推荐|搜索|搜|找|要)\s*"
                      r"(?:一(?:个|款|条|只|把|件|套|些|种|张|支)|几(?:个|款|条|件|种)|些)?")
_PREFERENCE = r"(?:最好|优先|倾向于|偏好|更喜欢)(?:选|是|用)?"
_GENERIC = {"礼品", "赠品", "礼物", "商品", "产品", "东西", "设计", "灵感", "创意", "方案", "案例", "素材"}
# 遇到比较、用途、并列或修饰从句等复杂表达，交由模型处理。
_COMPLEX_HEAD = re.compile(r"的|最好|优先|适合|用于|带有|带着|搭配|以及|或者|还是|和|或|不要|都可|不限|风格|为主|灵感|背景|设计|参考|思路|方案|案例|创意|素材|活动|送礼|赠礼|推荐|造型|外形|图案|包装|适配|包含|必须|不能|不带|不含|排除")


def _literal_request(query: str, *, explicit_subject: bool = False) -> tuple[dict[str, list[str]], list[str]]:
    parts = re.split(r"不需要|不要|不含|排除", query.strip(), maxsplit=1)
    phrase = parts[0].strip(" ，,。.!！?？")
    if phrase.endswith("吗"):
        phrase = phrase[:-1].strip()
        if phrase.startswith("有") and _ATTRIBUTE.match(phrase, 1):
            phrase = phrase[1:]
    request = _REQUEST.match(phrase)
    if request:
        phrase = phrase[request.end():].strip()
    phrase = re.sub(rf"^(?:只要)?尺寸(?:为|是)?\s*(?={PAPER_SIZE.pattern})", "", phrase)
    attributes: dict[str, list[str]] = {}
    preferred: set[str] = set()
    # 词序不改变条件的归属。「品类，要某属性」与「某属性的品类」同义。
    suffix = re.fullmatch(rf"(?P<head>.+?)(?:[，,\s]+(?:明确要求|必须是|要)?|必须是|要求|要|主色为)\s*"
                          rf"(?P<value>{_ATTRIBUTE.pattern})的?", phrase)
    if suffix and not re.search(_PREFERENCE, suffix["head"]):
        key = next(key for key in _ATTRIBUTE.groupindex if suffix[key])
        attributes[key] = [suffix["value"]]
        phrase = suffix["head"].strip()
    # 「毛巾，最好是蓝色」「冰桶优先不锈钢」只将品类设为必需。
    preference = re.fullmatch(rf"(?P<head>.+?)[，,\s]*{_PREFERENCE}(?P<value>{_ATTRIBUTE.pattern})(?:的)?", phrase)
    if not preference:
        preference = re.fullmatch(rf"(?P<head>.+?)[，,\s]*(?P<value>{_ATTRIBUTE.pattern})优先", phrase)
    if preference:
        key = next(key for key in _ATTRIBUTE.groupindex if preference[key])
        attributes[key] = [preference["value"]]
        preferred.add(key)
        phrase = preference["head"]
    # 「最好是蓝色的毛巾」将前缀偏好限定在紧随其后的属性。
    preferred_prefix = re.match(rf"{_PREFERENCE}(?={_ATTRIBUTE.pattern})", phrase)
    if preferred_prefix:
        phrase = phrase[preferred_prefix.end():]
    while match := _ATTRIBUTE.match(phrase):
        key = next(key for key in _ATTRIBUTE.groupindex if match[key])
        if key in attributes:
            return {}, []
        attributes[key] = [match[0]]
        if preferred_prefix:
            preferred.add(key)
            preferred_prefix = None
        phrase = phrase[match.end():].strip()
        if key == "size":
            phrase = phrase.removeprefix("尺寸").removeprefix("大小").strip()
        phrase = phrase.removeprefix("的").strip()
    if not attributes and not request and len(parts) == 1 and not explicit_subject:
        return {}, []
    if not phrase and (explicit_subject or "color" in attributes or "size" in attributes):
        return attributes, [key for key in attributes if key not in preferred]
    if not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9\-]{1,20}", phrase) or _COMPLEX_HEAD.search(phrase):
        return {}, []
    if phrase not in _GENERIC:
        attributes["category"] = [phrase]
    return attributes, [key for key in attributes if key not in preferred]


def interpret(query: str, parsed: Conditions | None) -> Conditions:
    """保留模型对复杂意图的判断；简单字面需求也可在无模型时执行。"""
    literal, required = _literal_request(query)
    local = fallback(query)
    if parsed is None:
        if literal:
            return Conditions(fields=literal, required_fields=required, exclude=local.exclude)
        return local

    fields = dict(parsed.fields)
    required_keys = list(parsed.required_fields)
    for key, terms in literal.items():
        if key == "category" and key not in fields and terms[0] in fields.get("material_name", []):
            # 不允许模型把明确的商品主体降为可选的物料名称。
            fields.pop("material_name")
            required_keys = [k for k in required_keys if k != "material_name"]
        alternatives = fields.get(key, [])
        if key == "category":
            # “毛巾架”含有“毛巾”，但是“架”才是其商品主体。模型扩展同样要守住这个边界。
            alternatives = [value for value in alternatives if value not in _GENERIC
                            and (terms[0] not in value or value.endswith(terms[0]))]
        if key in ("color", "size") and key in required:
            # 保留用户明确指定的色调、纸张尺寸，避免模型把“藏青”放宽为任意蓝色或把 A4 扩展成 A5。
            alternatives = []
        fields[key] = list(dict.fromkeys([*terms, *alternatives]))[:6]
        if key in required and key not in required_keys:
            required_keys.append(key)
        elif key not in required and key in required_keys:
            required_keys.remove(key)
    if query.strip() in fields.get("category", []) and "category" not in required_keys:
        required_keys.append("category")
    if fields.get("category") and all(term in _GENERIC for term in fields["category"]):
        fields.pop("category")
        required_keys = [key for key in required_keys if key != "category"]
    # 去掉已由字段表达的词，保留品牌、联名等独立检索线索。
    field_terms = {term for values in (*fields.values(), *parsed.fields.values()) for term in values}
    if literal:
        field_terms.add(query.strip())
    keywords = [term for term in parsed.keywords if term not in field_terms]
    return Conditions(fields=fields, required_fields=required_keys, keywords=keywords,
                      exclude=list(dict.fromkeys([*parsed.exclude, *local.exclude]))[:8])
