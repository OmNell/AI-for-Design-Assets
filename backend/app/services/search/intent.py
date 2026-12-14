"""自然语言检索的明确条件。模型不可用时仍能识别简单的「属性 + 商品」请求。"""
from __future__ import annotations

import re

from app.schemas.search import Conditions
from .scoring import fallback

# 离线规则只识别常见属性的完整表述。品类直接取自原句，不依赖商品目录词表。
_COLOR = r"(?:(?:天|海|湖|宝|藏|深|浅|淡|亮|墨|米|粉|酒)?[红橙黄绿青蓝紫黑白灰棕金银粉咖]色|(?:深|浅|淡|亮|墨|宝)[红橙黄绿青蓝紫黑白灰棕粉]色?|藏青色?|透明无色)"
# 仅对能判断为互斥的材质大类做本地冲突判断，复合材质或未知标签留作证据不足。
MATERIAL_FAMILIES = {
    "金属": ("金属", "不锈钢", "铝合金", "黄铜"),
    "陶瓷": ("陶瓷", "瓷器"), "玻璃": ("玻璃",), "硅胶": ("硅胶",),
    "塑料": ("塑料", "塑胶", "亚克力"),
    "纺织": ("纯棉", "全棉", "棉麻", "尼龙", "涤纶", "羊毛"),
    "皮革": ("皮革", "真皮"), "木质": ("实木", "木质"), "竹制": ("竹制",),
}
MATERIALS = {word: family for family, terms in MATERIAL_FAMILIES.items() for word in terms}
_MATERIAL = "|".join(sorted(MATERIALS, key=len, reverse=True))
PAPER_SIZE = re.compile(r"[AaBbCc](?:10|[0-9])(?![A-Za-z0-9_-])")
QUANTITY = re.compile(r"\d+(?:\.\d+)?\s*(?i:ml|l|cm|mm|kg|g|毫升|升|厘米|毫米|千克|克|件|只|个|支|条)(?![A-Za-z])")
_ATTRIBUTE = re.compile(rf"(?P<color>{_COLOR})|(?P<material>{_MATERIAL})|(?P<size>{PAPER_SIZE.pattern}|{QUANTITY.pattern})")
_ONLY = r"只要|只看|仅看|仅限|仅要"
STRICT_SCOPE = re.compile(rf"{_ONLY}|精确")
_REQUEST = re.compile(rf"^(?:请问|请)?(?:帮我|给我)?(?:我)?(?:{_ONLY}|精确(?:查找|搜索|搜)|"
                      r"有没有|想要找|想找|想买|需要|寻找|查找|想要|推荐|搜索|搜|找|要|有(?=一[个款条只把件]))(?:一下)?\s*"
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
    elif re.match(r"^一[个款条只把件套种张支]", phrase) and _ATTRIBUTE.match(phrase, 2):
        phrase = phrase[2:]
    phrase = re.sub(rf"^(?:只要)?(?:尺寸|容量|数量)(?:为|是)?\s*(?={PAPER_SIZE.pattern}|{QUANTITY.pattern})", "", phrase)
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
        if key == "material":
            phrase = phrase.removeprefix("材质").strip()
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


# 只取原句中有明确语义角色的片段。没有场景标记的普通名词不在这里套用模板。
_GENERAL = r"(?:产品|商品|礼品|礼物|赠品|东西|案例|设计|设计灵感|设计参考|设计案例|灵感|创意|方案)"
_STYLE = r"高端|简约|中式|精致|轻奢|复古|典雅|时尚|国潮|可爱|现代|商务"
_PEOPLE = r".{0,32}?(?:客户|用户|人群|群体|爱好者|人士|家人|长辈|朋友|孩子|儿童|老人|学生|员工|同事|上班族|青年|女性|男性)"
_NEGATION = re.compile(r"不含|不要|不需要|不带|排除|优先|最好|必须|倾向|偏好|[,，。；;、]")
_SCENE = r"活动|运动|出行|场景|会议|出游|通勤|旅游|办公|健身|庆典|纪念|送礼|赠礼"
# 同一节日的规范称呼及常用简称。宽泛的“新年”也可能指元旦，单独作为关联语义。
CALENDAR = ({"春节", "农历新年", "过年", "新春", "过春节"}, {"元旦", "公历新年"},
            {"元宵节", "元宵"}, {"中秋", "中秋节"}, {"七夕", "七夕节"}, {"圣诞", "圣诞节"},
            {"国庆", "国庆节"}, {"端午", "端午节"}, {"重阳", "重阳节"}, {"清明", "清明节"})
FESTIVALS = {"新年"}.union(*CALENDAR)


def topical_terms(head: str) -> dict[str, list[str]]:
    if _NEGATION.search(head):
        return {}
    if match := re.fullmatch(r"(?:已确认|已审核|已入库)?的?([\u3400-\u9fffA-Za-z]{1,18})类(?:的)?(?:商品|产品|设计)?", head):
        return {"category": [match[1]]}
    # “某物包装”可以直接是检索主体。含属性和复合修饰时继续按完整条件解析。
    package = re.fullmatch(r"(.{1,16}?)(包装(?:盒|袋)?)(?:设计)?", head)
    if (package and not _COMPLEX_HEAD.search(package[1]) and not _ATTRIBUTE.search(package[1])
            and package[1] not in FESTIVALS and not re.search(_STYLE, package[1])):
        return {"category": [package[1] + package[2]]}
    if re.fullmatch(rf".{{0,24}}(?:{_SCENE})", head):
        return {"usage_scene": [head]}
    if head in FESTIVALS or re.fullmatch(r".{1,20}节", head):
        return {"festival": [head]}
    if re.fullmatch(_PEOPLE, head):
        return {"audience": [head]}
    if re.fullmatch(_STYLE, head):
        return {"style": [head]}
    qualified = re.fullmatch(rf"(.{{1,32}})的({_ATTRIBUTE.pattern})({_GENERAL})", head)
    if qualified:
        context = topical_terms(qualified[1] + "的产品")
        if context:
            return {**context, _ATTRIBUTE.fullmatch(qualified[2]).lastgroup: [qualified[2]]}
    explicit = re.fullmatch(
        rf"(?:具有|带有|带|有|采用|使用)?(.{{1,30}}?)(风格|材质|工艺|结构|主色)(?:的)?(包装)?(?:{_GENERAL})?", head)
    if explicit:
        key = {"风格": "style", "材质": "material", "工艺": "craft", "结构": "structure", "主色": "color"}[explicit[2]]
        return {key: [explicit[1]], **({"category": ["包装"]} if explicit[3] else {})}
    topic = re.fullmatch(
        rf"(?:(有关|关于|适合|适用于|面向|用于|与|针对|送给|给))?(.{{1,60}}?)(?:相关)?的?({_STYLE})?({_GENERAL})", head)
    if not topic:
        return {}
    marker, phrase, style, _ = topic.groups()
    result = {"style": [style]} if style else {}
    gift = re.fullmatch(rf"(.{{1,20}}?(?:节|节日|新年|元旦|七夕|中秋|圣诞))?(?:送给?|赠送|赠给|馈赠)({_PEOPLE})", phrase)
    if gift:
        result["audience"] = [gift[2]]
        if gift[1]:
            result["festival"] = [gift[1]]
    elif re.fullmatch(_PEOPLE, phrase) or marker in ("面向", "送给", "给"):
        result["audience"] = [phrase]
    elif phrase in FESTIVALS or re.fullmatch(r".{1,20}?(?:节|节日)", phrase):
        result["festival"] = [phrase]
    elif re.fullmatch(_STYLE, phrase):
        result["style"] = [phrase]
    elif match := _ATTRIBUTE.fullmatch(phrase):
        result[match.lastgroup] = [phrase]
    elif "的" not in phrase and (marker or re.search(_SCENE, phrase)):
        result["usage_scene"] = [phrase]
    else:
        return {}
    return result
