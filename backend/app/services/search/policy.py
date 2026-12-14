"""AI 检索评分策略。第一版是保守的初始参数，尚未通过足量人工标注做概率校准。

新增版本时保留旧版配置与评测结果，切换 VERSION 使搜索快照失效。
字段曲线只影响有语义关联的候选，不能覆盖明确冲突或生成确认证据。
"""
from __future__ import annotations

import math

VERSION = "2.1-initial-1"
MIN_SCORE = 30
CAP = {"conflict": 29, "subject_missing": 49, "attribute_missing": 69, "semantic": 89,
       "partial": 98, "related": 74, "incidental": 49, "excluded": 0}
# 字段值完全匹配和结构化等价是两个独立证据等级。以下参数用于部分匹配，不可授予等价。
EVIDENCE = {"direct": 100, "confirmed": 99, "compounds": 95, "subtype": 91, "contains": 82,
            "prefix": 66, "theme": 59, "keyword": 45, "expansion": 46,
            "packaging": 55, "component": 72, "accessory": 58}
REDUCTION = .5
TEMPLATES = {
    "scene": {"usage_scene": 50, "audience": 20, "category": 15, "free_text": 10, "style": 5},
    "festival": {"festival": 30, "audience": 20, "usage_scene": 25, "category": 15, "style": 10},
    "audience": {"audience": 55, "usage_scene": 20, "style": 15, "category": 10},
    "style": {"style": 65, "craft": 15, "free_text": 15, "category": 5},
    "inspiration": {"free_text": 40, "style": 20, "category": 15, "usage_scene": 15, "display_name": 10},
}
# 组合条件按有效字段归一化。只含明确品类与颜色时占比为 65 : 35。
PRIORITY = {"category": 65, "display_name": 50, "color": 35, "usage_scene": 45,
            "audience": 40, "festival": 40, "material": 35, "size": 35, "craft": 35}
DEFAULT_PRIORITY = 30
PREFERENCE_FACTOR = .5
# 不同字段各自持有独立的分段线性曲线。原始余弦值小于 0.45 仍能参与加权。
CURVES = {
    "combined": ((0.15, 0), (0.4, 34), (0.6, 53), (1., 68)),
    "core": ((0.16, 0), (0.4, 38), (0.6, 58), (1., 70)),
    "display_name": ((0.2, 0), (0.45, 40), (0.72, 66), (1., 80)),
    "category": ((0.23, 0), (0.45, 38), (0.65, 55), (1., 76)),
    "usage_scene": ((0.18, 0), (0.4, 42), (0.65, 70), (1., 85)),
    "audience": ((0.2, 0), (0.43, 45), (0.68, 70), (1., 83)),
    "style": ((0.2, 0), (0.45, 45), (0.72, 70), (1., 81)),
    "festival": ((0.2, 0), (0.45, 40), (0.72, 68), (1., 80)),
    "free_text": ((0.16, 0), (0.42, 41), (0.68, 64), (1., 77)),
    "material": ((0.3, 0), (0.55, 42), (0.8, 63), (1., 72)),
    "material_name": ((0.24, 0), (0.5, 41), (0.74, 65), (1., 78)),
    "structure": ((0.23, 0), (0.47, 43), (0.75, 68), (1., 78)),
    "craft": ((0.24, 0), (0.48, 41), (0.72, 64), (1., 79)),
    "size": ((0.55, 0), (0.85, 19), (1., 35)),
    "color": ((0.48, 0), (0.8, 20), (1., 40)),
}


def calibrate(field: str, cosine: float) -> float:
    points = CURVES.get(field)
    if not points or not math.isfinite(cosine) or cosine <= points[0][0]:
        return 0.
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if cosine <= x1:
            return round(y0 + (y1 - y0) * (cosine - x0) / (x1 - x0), 3)
    return float(points[-1][1])


def normalized(weights: dict[str, float]) -> dict[str, float]:
    total = sum(weights.values())
    return {key: value * 100. / total for key, value in weights.items() if value > 0}


def base_weights(intent: str, fields: set[str], preferred: set[str]) -> dict[str, float]:
    template = dict(TEMPLATES.get(intent, {}))
    for key in sorted(fields):
        if key not in template:
            factor = PREFERENCE_FACTOR if key in preferred else 1.
            template[key] = PRIORITY.get(key, DEFAULT_PRIORITY) * factor
    return normalized(template)


def boost(base: dict[str, float], selected: set[str], reduction: float = REDUCTION) -> dict[str, float]:
    """每次从原权重计算；有明确内容的新增维度参与释放权重的平分。"""
    if not selected:
        return dict(base)
    released = sum(value * reduction for key, value in base.items() if key not in selected)
    out = {key: value if key in selected else value * (1 - reduction) for key, value in base.items()}
    new = selected - base.keys()
    if not released and new:
        # 所有旧字段都被选中，仍需为新字段留权；原有字段保持相对比例。
        out = {key: value * (1 - reduction) for key, value in base.items()}
        selected, released = new, 100 * reduction
    for key in sorted(selected):
        out[key] = out.get(key, 0.) + released / len(selected)
    return out

# 反查套装要求成员已有较强证据。关联展示不继承单品满分。
RELATION_MIN = 75
RELATION_SCORE = 90
