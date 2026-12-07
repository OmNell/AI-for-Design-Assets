"""二创方案的数据契约。模型仅能提交列入方案的字段。"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

Text = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=1800)]
Reference = Literal["", "edit", "inspire"]


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    goal: Text = ""
    scene: Text = ""
    audience: Text = ""
    reference_mode: Reference = ""
    keep: Text = ""
    change: Text = ""
    avoid: Text = ""
    visual: Text = ""
    output: Text = ""
    color: Text = ""
    questions: Text = ""


def merge_plan(draft: dict, changes: dict) -> dict[str, str]:
    return Plan.model_validate({**draft, **changes}).model_dump()


def confirmation_problem(draft: dict) -> str | None:
    plan = Plan.model_validate(draft)
    if plan.questions:
        return "请先解决方案中的待澄清问题：" + plan.questions
    if not plan.reference_mode:
        return "请选择原图参考方式。"
    if not plan.goal:
        return "请说明这次二创的目标。"
    # 显式矛盾可在确认前即时提示；开放式语义冲突由对话和独立评审检查。
    shape = r"(?:轮廓|外形|形状)"
    keep_shape = r"(?:保留|保持|维持)"
    def affirmative(text: str) -> str:
        # “不保留原轮廓”不能作为保形要求。
        return re.sub(r"(?:不必|不要求|不用|无需|不再|不要|不想|不)" + keep_shape + r"[^，、。；]{0,6}?" + shape, "", text)
    preserved_shape = re.search(shape, affirmative(plan.keep)) or re.search(
        keep_shape + r".{0,8}" + shape + "|" + shape + r".{0,4}(?:不变|保持)", affirmative(plan.goal))
    shape_change = re.search(r"(方[形型]|圆[形型]|长方形|椭圆形|三角形).{0,2}(?:改|变|换).{0,2}"
                             r"(方[形型]|圆[形型]|长方形|椭圆形|三角形)", plan.change + plan.goal)
    if preserved_shape and ((shape_change and shape_change[1] != shape_change[2]) or
                            re.search(r"(?:重做|重塑|重新设计).{0,3}(?:外形|轮廓)", plan.change + plan.goal)):
        return "原轮廓要保持不变，还是按新形状重新设计？请统一保留项与修改项。"
    # 两个字段以同一明确项为对象时，不让“禁用”和“必须保留/使用”同时生效。
    for item in re.split(r"[，、；;。\n]+", plan.avoid):
        forbidden = re.sub(r"^(?:明确)?(?:禁止|不要|不用|不使用|不得(?:使用)?|取消|去掉|移除)?", "", item.strip()).strip()
        if len(forbidden) < 2:
            continue
        for wanted in (plan.keep, plan.color):
            for term in re.split(r"[，、与和；;。\n]+", wanted):
                required = re.sub(r"^(?:必须)?(?:保留|保持|采用|使用|搭配)?", "", term.strip()).strip()
                if required == forbidden:
                    return f"「{required}」同时列为保留或使用项和禁止项，请明确选择。"
    return None
