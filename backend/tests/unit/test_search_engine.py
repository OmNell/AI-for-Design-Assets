"""V2.1 的离线解析、字段权重、证据强度、角色边界与成员绑定回归。"""
from __future__ import annotations

import pytest

from app.schemas.search import FocusField
from app.services.search import engine, policy
from app.services.search.plan import Advice, Plan, build_plan
from app.services.search.scoring import Candidate


def item(category="", color="", *, name="", description="", pid=1, **tags):
    return Candidate(pid, name or category, description, {"category": category, "color": color, **tags}, {})


def profile(query, *focus, parsed=None):
    return engine.prepare(query, build_plan(query, parsed, set())[0], list(focus))


def search(query, product, *focus, kind="item", members=(), vectors=None, parsed=None):
    return engine.score(profile(query, *focus, parsed=parsed), product, kind, list(members), vectors or {})


@pytest.mark.parametrize(("query", "fields"), [
    ("给我找一些有关户外运动的产品", {"usage_scene": "户外运动"}),
    ("适合春节送客户的礼品", {"festival": "春节", "audience": "客户"}),
    ("适合银行高净值客户的高端礼品", {"audience": "银行高净值客户", "style": "高端"}),
    ("具有国潮风格的商品", {"style": "国潮"}),
    ("不锈钢材质的产品", {"material": "不锈钢"}),
    ("带有烫金工艺的包装设计", {"craft": "烫金", "category": "包装"}),
    ("适合海边活动的蓝色礼品", {"usage_scene": "海边活动", "color": "蓝色"}),
    ("找一款0.5L的绿色玻璃冷水壶", {"size": "0.5L", "color": "绿色", "material": "玻璃", "category": "冷水壶"}),
    ("风衣，最好是深蓝色", {"color": "深蓝色", "category": "风衣"}),
])
def test_offline_intent_extracts_only_requested_fields(query, fields):
    p = profile(query)
    assert p.inferred == fields
    assert sum(p.weights.values()) == pytest.approx(100)


def test_advice_must_quote_original_cannot_change_schema_or_regenerate_edited_conditions():
    question = "适合野营的礼品"
    data = {"intent": "scene", "core": "野营", "original": question, "field_priority": ["usage_scene", "style"]}
    parsed = Plan.model_validate({"groups": [{"id": 1, "must": [{"id": 1, "span": "野营", "field": "usage_scene"}]}],
                                  "advice": data, "fields": {"usage_scene": ["野营", "徒步"]}})
    actual = build_plan(question, parsed, set())[0]
    assert actual.advice.model_dump() == data
    assert "advice" not in actual.summary().model_dump()
    assert actual.edited(["usage_scene"]).advice is None
    assert actual.edited(["usage_scene"]).fields == {}
    with pytest.raises(ValueError):
        build_plan("适合旅行的产品", parsed, set())
    for change in ({"field_priority": ["path"]}, {"field_priority": ["color", "color"]},
                   {"intent": "random"}, {"original": "x" * 251}, {"weights": {"style": 1.}}):
        with pytest.raises(ValueError):
            Advice.model_validate({**data, **change})


def test_deterministic_focus_boost_always_restarts_from_original_and_does_not_invent_values():
    q = "有关户外运动的产品"
    auto = profile(q)
    assert auto.core == "户外运动" and auto.intent == "scene"
    assert auto.weights == {"usage_scene": 50, "audience": 20, "category": 15, "free_text": 10, "style": 5}
    assert list(profile(q, FocusField(field="usage_scene")).weights.values()) == [75, 10, 7.5, 5, 2.5]
    assert list(profile(q, FocusField(field="audience")).weights.values()) == [25, 60, 7.5, 5, 2.5]
    manual = profile(q, FocusField(field="audience"), FocusField(field="usage_scene"))
    assert list(manual.weights.values()) == [57.5, 27.5, 7.5, 5, 2.5]
    assert manual.inferred == {"usage_scene": "户外运动"}
    assert profile(q, *[FocusField(field=key) for key in auto.weights]).weights == auto.weights
    assert profile(q).weights == auto.weights
    assert profile(q, FocusField(field="material", value="纯棉")).weights["material"] == 50
    blank = profile(q, FocusField(field="material"))
    assert blank.warnings and blank.weights == auto.weights and "material" not in blank.inferred
    with pytest.raises(ValueError, match="必须满足"):
        profile(q, FocusField(field="style", required=True))
    assert profile("适合春节送客户的礼品").weights == policy.TEMPLATES["festival"]


def test_cup_subject_is_confirmed_with_two_independent_labels_and_title_not_raw_cosine():
    cup = item("运动水杯、保温杯", "蓝色、白色、灰色", name="800ML喷塑运动水杯")
    q = "蓝色的杯子"
    match = search(q, cup, vectors={1: {"combined": .15, "category": .23}})
    assert match.score == 99 and "运动水杯" in match.reason
    assert profile(q).weights == {"category": 65, "color": 35}
    assert search("蓝色的水杯", item("水杯", "蓝色")).score == 100
    assert search(q, item("运动水杯", "蓝色")).score < 99
    assert search(q, item("杯子", "蓝色", style="新中式", audience="学生")).score == 100
    assert not search("红色的杯子", cup)
    assert search("蓝色的毛巾", item("运动毛巾、浴巾", "深蓝色（品牌蓝）")).score == 99
    assert not search("浅蓝色的毛巾", item("运动毛巾、浴巾", "深蓝色（品牌蓝）"))


@pytest.mark.parametrize("subject", ["折叠伞", "磁吸支架", "文件夹", "围巾", "画框", "羽毛球拍", "折叠风扇", "便签本"])
def test_foreign_subject_never_promoted_by_color_or_cosine(subject):
    q = "蓝色的" + subject
    manual = FocusField(field="color", value="蓝色")
    vectors = {1: {"category": 1., "combined": 1., "color": 1.}}
    assert search(q, item(subject, "蓝色"), manual, vectors=vectors).score == 100
    for bad in (item("登山鞋", "蓝色", description=f"适配{subject}，背景有相同的{subject}"),
                item(subject + "包装盒", "蓝色"), item(subject + "挂件", "蓝色"),
                item("赠品说明卡", "蓝色", name=subject + "说明卡"), item("图案" + subject, "蓝色")):
        assert not search(q, bad, manual, vectors=vectors)


def test_extensions_recall_only_cannot_manufacture_a_hard_fact():
    parsed = Plan(fields={"category": ["音响", "音箱", "铅笔", "音响支架"]})
    q = "蓝色的音响"
    related = search(q, item("蓝牙音箱、音箱", "蓝色"), parsed=parsed)
    assert related.score <= 49 and related.caps
    assert not search(q, item("铅笔", "蓝色"), parsed=parsed)
    assert not search(q, item("音响支架", "蓝色"), parsed=parsed)
    assert not search(q, item("音箱", "蓝色"), FocusField(field="category", required=True), parsed=parsed)


def test_scene_theme_outweighs_packaging_without_category_name_hacks():
    q = "有关户外运动的产品"
    good = item("运动水杯、保温杯", name="800ML喷塑运动水杯",
                usage_scene="运动健身、日常通勤、车载放置、户外出行、日常饮水", audience="运动爱好者、通勤人群、户外出行者")
    box = item("天地盖礼盒、水杯包装盒、礼品外盒", name="运动水杯小天地盖包装",
               usage_scene="运动水杯包装、保温杯包装、礼品包装、商务馈赠、产品外盒包装", audience="运动水杯消费者")
    assert search(q, good).score >= 70
    approx = search(q, box, vectors={1: {"combined": .9, "category": .99, "usage_scene": .89}})
    assert not approx or approx.score < 50
    assert search(q, item("风衣", usage_scene="户外运动")).score == 100
    assert not search(q, item("风衣"))
    assert search("具有国潮风格的商品", item("台历", style="国潮")).score == 100
    assert search("带有烫金工艺的包装设计", item("烫金外盒", craft="烫金")).score == 99
    assert search("不锈钢材质的产品", item("便当盒", material="304不锈钢")).score == 99


def test_optional_preferences_use_tiebreakers_and_strict_manual_fields_need_evidence():
    q = "帮我找一个水杯，最好是蓝色的"
    preferred = search(q, item("水杯", "蓝色"))
    secondary = search(q, item("水杯", "红色"))
    assert preferred.score == secondary.score == 100 and preferred.tie > secondary.tie
    strict = FocusField(field="color", required=True)
    assert search(q, item("水杯", "蓝色"), strict)
    assert not search(q, item("水杯", "红色"), strict)
    assert not search(q, item("水杯"), strict)
    assert search(q, item("水杯", "红色"), FocusField(field="color", value="红色", required=True))
    assert search("红色水杯", item("水杯")).score == 65  # 缺失字段不能重新归一化。
    assert not search("红色水杯", item("水杯", "蓝色"))
    with pytest.raises(ValueError, match="冲突"):
        profile("红色水杯", FocusField(field="color", value="蓝色"))
    with pytest.raises(ValueError, match="冲突"):
        profile("水杯不要红色", FocusField(field="color", value="红色"))
    assert search("水杯不要红色", item("水杯", "蓝色"))
    assert not search("水杯不要红色", item("水杯", "中国红"))
    assert not search("水杯不要红色", item("水杯"))


def test_manual_new_field_accepts_alternatives_without_inflating_weight():
    q = "适合春节送客户的礼品"
    manual = (FocusField(field="audience", value="银行高净值客户", required=True),
              FocusField(field="style", value="高端、中式、简约", required=True))
    good = item("办公用品", festival="春节", audience="银行高净值客户", style="简约")
    match = search(q, good, *manual)
    assert match.score == 99 and sum(d["weight"] for d in match.details) == pytest.approx(100)
    assert not search(q, item("礼品", festival="春节", audience="公司客户", style="中式"), *manual)
    assert not search(q, item("礼品", festival="春节", audience="银行高净值客户"), *manual)


def test_multi_product_and_alternatives_never_cross_match_attributes():
    q = "红色的杯子或者蓝色的毛巾"
    assert search(q, item("杯子", "红色")).group_id == 1
    assert search(q, item("毛巾", "蓝色")).group_id == 2
    for bad in (item("杯子", "蓝色"), item("毛巾", "红色")):
        assert not search(q, bad)
    assert search("红色或蓝色的雨伞", item("雨伞", "红色")).score == 100
    assert not search("红色或蓝色的雨伞", item("外套", "红色"))


def test_set_member_requirements_bind_onto_distinct_members_with_correct_attributes():
    collection = item("生活用品套装", "红色、蓝色", pid=10)
    cup, towel = item("杯子", "红色", pid=3), item("毛巾", "蓝色", pid=5)
    q = "包含红色杯子和蓝色毛巾的套装"
    match = search(q, collection, kind="set", members=[towel, cup])
    assert match.score == 99 and match.member_ids == [3, 5]
    assert sum(d["weight"] for d in match.details) == pytest.approx(100)
    combined = item("杯子、毛巾", "红色、蓝色", pid=7)
    assert not search(q, collection, kind="set", members=[combined, combined])
    assert not search(q, collection, kind="set", members=[item("杯子", "蓝色"), item("毛巾", "红色", pid=2)])
    assert not search("包含蓝色杯子的套装", collection, kind="set", members=[cup, towel])
    assert search("包含蓝色杯子的套装", collection, kind="set", members=[combined]).member_ids == [7]
    assert not search("蓝色的杯子，不要套装", item("杯子套装", "蓝色"), kind="set")
    assert not search("蓝色的杯子", item("杯子套装", "蓝色"), kind="set", members=[cup, towel])
    assert search("只要套装", collection, kind="set").score == 100
    assert not search("只要单品", collection, kind="set")


def test_set_can_reassign_a_valid_member_for_global_optimum():
    common = item("画本、徽章", "白色", pid=2)
    specific = item("画本", "白色", pid=3)
    q = "包含白色画本和白色徽章的套装"
    actual = search(q, item("文化套装"), kind="set", members=[common, specific])
    assert actual.member_ids == [3, 2]


@pytest.mark.parametrize("category", ["围棋子、棋具", "围棋盘、折叠棋盘", "围棋罐", "围棋包装盒", "围棋专用收纳袋"])
def test_only_plain_category_browsing_allows_labeled_related_components(category):
    related = search("围棋", item(category))
    assert related.match_type == "related" and 30 <= related.score < 75
    assert not search("只要围棋", item(category))
    assert not search("蓝色围棋", item(category, "蓝色"))
    assert search("围棋", item("围棋套装、棋具礼盒"), kind="set").score == 99


def test_repeated_chars_units_and_versions_are_supported_without_single_case_exceptions():
    assert search("乒乓球球拍", item("训练用具、乒乓球拍", name="球拍")).score == 99
    assert search("0.5L的冷水壶", item("冷水壶", size="500ml")).score == 99
    assert not search("0.5L的冷水壶", item("冷水壶", size="300ml"))
    assert engine.VERSION and policy.calibrate("color", .5) != policy.calibrate("usage_scene", .5)
    for field in policy.CURVES:
        values = [policy.calibrate(field, x / 100) for x in range(-100, 101)]
        assert values == sorted(values) and max(values) < 90
        assert not policy.calibrate(field, float("nan"))


def test_open_theme_distinguishes_registered_set_and_packaging():
    query = "有关城市骑行的产品"
    design = search(query, item("通用礼盒包装", usage_scene="城市骑行"))
    collection = search(query, item("骑行礼盒套装", usage_scene="城市骑行"), kind="set")
    assert design.match_type == "related" and design.score <= 49
    assert collection.match_type == "direct" and collection.score == 100


def test_open_scene_does_not_inherit_the_use_of_the_packaged_product():
    query = "有关城市骑行的产品"
    box = item("头盔包装", usage_scene="骑行头盔包装、赠品包装", audience="骑行爱好者", style="复古")
    assert search(query, box, vectors={"usage_scene": 1., "style": 1., "combined": 1.}) is None
    assert search(query, box, FocusField(field="style", value="复古")) is None
    assert search("头盔包装", box).score == 100
